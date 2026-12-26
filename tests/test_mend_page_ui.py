"""F16b/F16c UI tests for mend page (studio/static/pages/mend.js): contracts, real walkthrough, regressions, and captures."""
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
import urllib.error
import urllib.request
from pathlib import Path
from threading import Thread

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for _p in (str(SCRIPTS), str(ROOT)):
    while _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

from _support import SHORT_TAPS_JS
from atomic_write import write_bytes_atomic, write_json_atomic
from intake import asset_library_index as ali
from intake import project_usage
from media import file_sha256, now_iso
from studio.server import serve
from tests.test_media_processing_history import _TempTrashBackend, _add_asset_to_index, _make_distinct_photo, _retouch_photo
PAGE_JS = ROOT / "studio/static/pages/mend.js"
EVIDENCE_DIR = Path.home() / ".photo-content-os" / "evidence" / "pdesk-solid-f17"


def test_mend_static_contracts_and_css_hygiene() -> None:
    assert PAGE_JS.exists(), "missing studio/static/pages/mend.js"
    js = PAGE_JS.read_text(encoding="utf-8")

    assert "export async function mount(" in js or "export function mount(" in js
    assert "from '/ui/workframe.js'" in js
    assert "wf-head" in js

    for did in ("mend-head", "mend-drop", "mend-pairs", "mend-compare", "mend-history", "mend-out", "mend-tools"):
        assert f'data-design-id="{did}"' in js, f"missing designId {did}"

    # Typography contract primitive
    assert "sec-title" in js

    # Key copy & behaviors required by TASK-F16b + TASK-F17b
    for phrase in (
        "修好的放进来",
        "把修好的拖进来",
        "选文件",
        "哪个软件没认出来",
        "没归档的",
        "先去整理台归档",
        "没读到，不知道用没用",
        "没有删",
        "在访达里看",
        "再传一次",
        "XMLHttpRequest",
        "footage.returned.list",
        "footage.mend.match",
        "footage.mend.choose",
        "footage.mend.swap",
        "footage.mend.undo",
        "footage.returned.openIn",
        "footage.returned.apps",
        "footage.mend.tools",
        "footage.mend.tools.save",
        "footage.mend.autofix.check",
        "footage.mend.autofix",
        "/api/footage/returned-frame/",
        "历史记录没读到",
        "没收进来",
        "撤回刚才换上的",
        "撤回这一个",
        "都换好了，原片还在",
        "个没换上",
        "小毛病在这台电脑上也能修",
        "调亮、变清晰、去噪点、防抖，不花钱",
        "调亮、去灰",
        "放大到 2 倍",
        "只对视频",
        "修完放到上面给你过目，原片不动",
        "先在上面勾几个",
        "先开一样",
        "在这台电脑上修的",
        "没查出能不能修，可以直接试",
        "这个没读到",
        "5000",
    ):
        assert phrase in js, f"missing required string/API: {phrase}"

    for forbidden in ("blob:", "createObjectURL", "台北时间", "md-undo-bar", "md-swipe-row", "previewByReturnId", "抠出人物", "让 AI 改画面"):
        assert forbidden not in js, f"forbidden legacy code/copy left in mend.js: {forbidden}"

    # CSS hygiene: no hardcoded hex/rgb, no raw px font-size, no --glass, :hover inside @media (hover:hover)
    assert "--glass" not in js
    css = js.split("const STYLES = `", 1)[1].split("`;", 1)[0]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hardcoded hex color in mend.js CSS"
    assert not re.search(r"\brgba?\(", css), "hardcoded rgb/rgba color in mend.js CSS"
    assert not re.search(r"font-size:\s*\d", css), "hardcoded font-size in mend.js CSS"
    without_hover_media = re.sub(r"@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}", "", css)
    assert ":hover" not in without_hover_media, ":hover outside @media (hover:hover)"

    # Ensure zero legacy class collisions
    from tests.test_page_class_names import find_collisions, load_legacy_map
    collisions = find_collisions(load_legacy_map(), [("studio/static/pages/mend.js", js)])
    assert collisions == {}, f"legacy class collisions: {collisions}"


def _resolve_playwright() -> tuple[str, str, str]:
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


def _sample_jpg_bytes(color: tuple[int, int, int], size: tuple[int, int] = (320, 200)) -> bytes:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(img)
    w, h = size
    draw.rectangle((0, int(h * 0.55), w, h), fill=(max(0, color[0] - 25), max(0, color[1] - 20), max(0, color[2] - 15)))
    draw.ellipse((int(w * 0.62), int(h * 0.14), int(w * 0.86), int(h * 0.14 + w * 0.2)), fill=(min(255, color[0] + 45), min(255, color[1] + 40), min(255, color[2] + 20)))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82)
    return buf.getvalue()


def _make_before_variant(raw: bytes, look: str) -> bytes:
    """Create a genuinely altered 'before' JPEG matching the draft's dim/flat/soft treatment."""
    from PIL import Image, ImageEnhance, ImageFilter
    with Image.open(io.BytesIO(raw)) as img:
        out = img.convert("RGB")
        if look == "dim":
            out = ImageEnhance.Brightness(out).enhance(0.58)
            out = ImageEnhance.Color(out).enhance(0.72)
        elif look == "flat":
            out = ImageEnhance.Color(out).enhance(0.45)
            out = ImageEnhance.Contrast(out).enhance(0.86)
        elif look == "soft":
            out = out.filter(ImageFilter.GaussianBlur(radius=1.1))
            out = ImageEnhance.Color(out).enhance(0.85)
        elif look == "crop":
            w, h = out.size
            cw = max(1, int(w * 0.52))
            ch = max(1, int(h * 0.52))
            x0 = max(0, (w - cw) // 2)
            y0 = max(0, int(h * 0.14))
            out = out.crop((x0, y0, x0 + cw, y0 + ch))
        buf = io.BytesIO()
        out.save(buf, format="JPEG", quality=86)
        return buf.getvalue()


def _load_pics_map(tmp_dir: Path) -> dict[str, str]:
    """Load draft pics if DRAFT_PICS or .shoot/pics.tar exists, otherwise generate synthetic JPEGs."""
    pics_dir = None
    env_pics = os.environ.get("DRAFT_PICS")
    if env_pics and Path(env_pics).is_dir():
        pics_dir = Path(env_pics)
    else:
        tar_path = ROOT / ".shoot" / "pics.tar"
        if tar_path.is_file():
            extract_dir = tmp_dir / "draft-pics"
            extract_dir.mkdir(parents=True, exist_ok=True)
            with tarfile.open(tar_path, "r:*") as tf:
                for member in tf.getmembers():
                    if member.isfile() and member.name.lower().endswith((".jpg", ".jpeg", ".png")):
                        name = Path(member.name).name
                        data = tf.extractfile(member)
                        if data is not None:
                            write_bytes_atomic(extract_dir / name, data.read())
            pics_dir = extract_dir

    needed = {
        "447.jpg": (76, 100, 128),
        "473.jpg": (92, 108, 120),
        "505.jpg": (58, 72, 92),
        "484.jpg": (118, 106, 82),
        "206.jpg": (132, 102, 74),
        "182.jpg": (98, 114, 130),
        "469.jpg": (82, 118, 110),
        "124.jpg": (74, 112, 120),
        "191.jpg": (108, 116, 104),
        "197.jpg": (102, 92, 82),
        "128.jpg": (122, 118, 96),
        "499.jpg": (126, 94, 72),
        "202.jpg": (68, 92, 76),
    }
    raw_map: dict[str, bytes] = {}
    out: dict[str, str] = {}
    for fname, rgb in needed.items():
        if pics_dir is not None and (pics_dir / fname).is_file():
            raw = (pics_dir / fname).read_bytes()
        else:
            raw = _sample_jpg_bytes(rgb)
        raw_map[fname] = raw
        out[fname] = f"data:image/jpeg;base64,{base64.b64encode(raw).decode('ascii')}"
    for fname, look in (
        ("484.jpg", "dim"),
        ("206.jpg", "flat"),
        ("469.jpg", "soft"),
        ("124.jpg", "soft"),
        ("447.jpg", "crop"),
    ):
        alt = _make_before_variant(raw_map[fname], look)
        out[f"{fname[:-4]}_{look}.jpg"] = f"data:image/jpeg;base64,{base64.b64encode(alt).decode('ascii')}"
    return out


def _start_live_studio(tmp_path: Path):
    media_root = tmp_path / "media-root"
    archive_root = tmp_path / "archive"
    state_dir = tmp_path / "state"
    for d in (media_root, archive_root, state_dir):
        d.mkdir(parents=True, exist_ok=True)
    server = serve(state_dir=state_dir, port=0)
    worker = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    worker.start()
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )
    app.media_root = media_root
    app.resolve_archive_location = lambda loc_id: archive_root if loc_id == "ext-1" else None
    app.trash_backend = _TempTrashBackend(tmp_path / "trash")
    app.returned_downloads_dir = tmp_path / "downloads"
    app.returned_downloads_dir.mkdir(parents=True, exist_ok=True)
    app.returned_app_paths = {"wink": tmp_path / "WinkStudio.app", "meitu": tmp_path / "美图秀秀.app"}
    app.returned_app_paths["meitu"].mkdir(parents=True, exist_ok=True)
    # Wink intentionally NOT installed for missing-app test
    app.returned_app_opener = lambda app_name, app_path, paths: None
    return server, app, media_root, archive_root, state_dir


WALKTHROUGH_JS = r"""
import { createRequire } from 'node:module';
const [modulePath, executable, configJson] = process.argv.slice(2);
const cfg = JSON.parse(configJson);
const require = createRequire(import.meta.url);
const { chromium } = require(modulePath);

  const errors = [];
  const badResponses = [];
  const launchOpts = { headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] };
if (executable) launchOpts.executablePath = executable;
const browser = await chromium.launch(launchOpts);
try {
  const ctx = await browser.newContext({ viewport: { width: 1594, height: 884 }, reducedMotion: 'reduce' });
  const [cookieName, cookieValue] = cfg.cookiePair.split('=');
  await ctx.addCookies([{ name: cookieName, value: cookieValue, url: cfg.baseUrl + '/', httpOnly: true, sameSite: 'Lax' }]);
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push('pageerror: ' + e.message));
  page.on('console', msg => { if (msg.type() === 'error') errors.push('console: ' + msg.text()); });
  page.on('response', r => { if (r.status() >= 400) badResponses.push(r.status() + ' ' + r.url()); });

  // Open real Studio shell (NO page.route!) and wait for app.js bootstrap to finish
  await page.goto(cfg.baseUrl + '/', { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => !!document.querySelector('#desk-page') && !document.querySelector('#desk-page .desk-skeleton'), { timeout: 15000 }).catch(() => {});
  await page.waitForTimeout(400);
  // Reset errors from default home-screen app.js bootstrap so assertions cover mend.js strictly from import onwards.
  errors.length = 0;
  badResponses.length = 0;

  // Strip only app.js from real index.html via fetch inside page, mount real desk + mend.js directly (NO page.route!)
  const res = await page.evaluate(async (cfg) => {
    const { configureDesk, run, stateBlock } = await import('/ui/desk.js');
    const boot = await (await fetch('/api/bootstrap', { credentials: 'same-origin' })).json();
    const cat = await (await fetch('/api/desk/catalog', { credentials: 'same-origin' })).json();
    configureDesk(boot.csrfToken, cat.operations || cat.catalog || []);

    const root = document.querySelector('#desk-page') || (() => {
      const d = document.createElement('main');
      d.id = 'desk-page';
      document.body.innerHTML = '';
      document.body.appendChild(d);
      return d;
    })();

    const pollTimers = [];
    const disposers = [];
    let current = null;
    const makeCtx = (draft = {}) => ({
      root,
      screen: 'mend',
      projectId: cfg.projectId,
      title: cfg.projectTitle,
      draft,
      tab: null,
      signal: new AbortController().signal,
      stateBlock,
      go: () => {},
      run: (op, args, opts) => run(op, args, opts),
      showJob: jobId => run('jobs.show', { jobId }),
      stopJob: jobId => run('jobs.stop', { jobId }),
      poll: (fn, ms) => { const t = setInterval(fn, ms); pollTimers.push(t); return () => clearInterval(t); },
      onDispose: fn => disposers.push(fn),
      catalog: cat.operations || [],
    });

    const mod = await import('/pages/mend.js');
    current = await mod.mount(makeCtx({ rowIds: ['a-' + cfg.priorityAssetId, 'u-unarchived-1'] }));
    window.__mendDispose = () => {
      while (pollTimers.length) clearInterval(pollTimers.pop());
      while (disposers.length) { try { disposers.pop()(); } catch (err) { console.warn('dispose failed', err); } }
      current?.dispose?.();
    };
    window.__mendRemount = async (draft = {}) => {
      window.__mendDispose();
      current = await mod.mount(makeCtx(draft));
    };
    return {
      tyBody: getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim(),
      hasTools: !!document.querySelector('[data-design-id="mend-tools"]'),
      firstTodoLabel: document.querySelector('.md-outl li .ty-body')?.textContent || '',
      hasUnarchivedHint: document.body.innerText.includes('没归档的 1 个先去整理台归档'),
      winkBtnText: document.querySelector('[data-md-open-want="wink"]')?.textContent?.trim() || '',
      missingWinkNote: document.querySelector('[data-md-out-note]')?.textContent?.trim() || '',
    };
  }, cfg);

  // Check real uploaded 6 files via file input (same entry as drop)
  const fileInput = page.locator('[data-md-file-input]');
  await fileInput.setInputFiles(cfg.uploadPaths);

  // Wait until matching finishes and pairs appear (5 ready + 1 unsure)
  await page.waitForFunction(() => {
    const guesses = document.querySelectorAll('[data-md-guess]').length;
    const rows = document.querySelectorAll('.md-pair[data-pair-state="ready"]').length;
    return guesses === 1 && rows === 5;
  }, { timeout: 30000 });

  // Verify returned-frame thumbnails load through real endpoint (naturalWidth > 0, no blob:)
  await page.waitForFunction(() => {
    const imgs = [...document.querySelectorAll('.md-pr .md-th img, .md-bai .md-new img')];
    return imgs.length > 0 && imgs.every(img => img.complete && img.naturalWidth > 0);
  }, { timeout: 15000 });
  const returnedImgCheck = await page.evaluate(() => {
    const secondThumbs = [...document.querySelectorAll('.md-pair .md-pr .md-th:nth-of-type(2) img')];
    const whoThumbs = [...document.querySelectorAll('.md-who > .md-th img')];
    const allReturned = [...secondThumbs, ...whoThumbs];
    const cmpNew = document.querySelector('.md-bai .md-new img');
    return {
      count: allReturned.length,
      pairCount: secondThumbs.length,
      whoCount: whoThumbs.length,
      allLoaded: allReturned.every(i => i.naturalWidth > 0),
      srcs: allReturned.map(i => i.getAttribute('src') || ''),
      cmpNewW: cmpNew?.naturalWidth || 0,
      cmpNewSrc: cmpNew?.getAttribute('src') || '',
      badTokens: /\b(undefined|null|NaN)\b/.test(document.body.innerText || ''),
    };
  });

  const beforeChooseBtn = await page.locator('[data-md-swapall]').innerText();

  // Click the candidate for asset_mend_6 in unsure card (assert exactly 3 candidates) -> becomes 6 ready!
  const candCount = await page.locator('[data-md-cand]').count();
  if (candCount !== 3) throw new Error('expected 3 candidates, got ' + candCount);
  await page.locator('[data-md-cand="asset_mend_6"]').click();
  await page.waitForFunction(() => document.querySelectorAll('.md-pair[data-pair-state="ready"]').length === 6, { timeout: 15000 });
  const afterChooseBtn = await page.locator('[data-md-swapall]').innerText();

  // Keyboard ArrowRight / ArrowLeft on compare slider
  const slider = page.locator('[data-md-split]');
  await slider.focus();
  const startVal = Number(await slider.inputValue());
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  const afterRightVal = Number(await slider.inputValue());
  await page.keyboard.press('ArrowLeft');
  const afterLeftVal = Number(await slider.inputValue());
  const cssAt = await page.locator('[data-md-bai]').evaluate(el => getComputedStyle(el).getPropertyValue('--md-at').trim());

  // Open 2 todo items in Meitu BEFORE swapping all 6 (once all 6 are swapped, todo empties!)
  const chks = page.locator('.md-outl input[type="checkbox"]');
  const chkCount = await chks.count();
  if (chkCount < 2) throw new Error('expected at least 2 todo items before swap, got ' + chkCount);
  for (let i = 0; i < chkCount; i++) await chks.nth(i).uncheck();
  await chks.nth(0).check();
  await chks.nth(1).check();
  await page.locator('[data-md-open="meitu"]').click();
  await page.waitForFunction(() => (document.querySelector('[data-md-out-note]')?.textContent || '').includes('待修'), { timeout: 10000 });

  // Click "6 个都换上" and wait until all 6 swapped
  await page.locator('[data-md-swapall]').click();
  await page.waitForFunction(() => document.querySelectorAll('.md-pair[data-pair-state="swapped"]').length === 6, { timeout: 30000 });
  const swappedSubtitle = await page.locator('[data-md-pairnote]').innerText();
  const hasSingleUndoInHistory = await page.locator('[data-design-id="mend-history"] [data-md-undo]').count() === 1;

  // Mobile layout check: compare box above pairs list, NO prev/next buttons, horizontal swipe switches pair
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(150);
  const mobileLayout = await page.evaluate(() => {
    const cmp = document.querySelector('.md-cmp')?.getBoundingClientRect();
    const pairs = document.querySelector('.md-pairs')?.getBoundingClientRect();
    const overflow = document.documentElement.scrollWidth > window.innerWidth + 1;
    const prevNextCount = document.querySelectorAll('[data-md-prev],[data-md-next]').length;
    const swapBtnH = document.querySelector('.md-pair .md-pair-acts .btn')?.getBoundingClientRect().height || 0;
    return { cmpTop: cmp?.top || 0, pairsTop: pairs?.top || 0, overflow, prevNextCount, swapBtnH };
  });
  const firstSelected = await page.locator('[data-md-name]').innerText();
  // Horizontal pointer swipe on history card (swipe toward the interior of the list)
  await page.locator('[data-design-id="mend-history"]').evaluate(el => {
    const r = el.getBoundingClientRect();
    const y = r.top + r.height / 2;
    const rows = [...document.querySelectorAll('.md-pair .md-pr')];
    const curIdx = rows.findIndex(b => b.getAttribute('aria-pressed') === 'true');
    const goNext = curIdx < rows.length - 1;
    const x1 = goNext ? r.left + r.width * 0.8 : r.left + r.width * 0.15;
    const x2 = goNext ? r.left + r.width * 0.15 : r.left + r.width * 0.8;
    el.dispatchEvent(new PointerEvent('pointerdown', { clientX: x1, clientY: y, bubbles: true, pointerId: 1 }));
    el.dispatchEvent(new PointerEvent('pointerup', { clientX: x2, clientY: y, bubbles: true, pointerId: 1 }));
  });
  await page.waitForTimeout(150);
  const secondSelected = await page.locator('[data-md-name]').innerText();

  // Check batch undo button reverts ALL 6 swapped pairs back to ready
  await page.setViewportSize({ width: 1594, height: 884 });
  const swappedCountBeforeUndo = await page.locator('.md-pair[data-pair-state="swapped"]').count();
  const undoBtnText = await page.locator('[data-md-undo-batch]').innerText();
  await page.locator('[data-md-undo-batch]').click();
  await page.waitForFunction(() => document.querySelectorAll('.md-pair[data-pair-state="swapped"]').length === 0, { timeout: 30000 });
  const badTokensEnd = await page.evaluate(() => /\b(undefined|null|NaN)\b/.test(document.body.innerText || ''));

  // Verify 5s polling stops after dispose
  await page.evaluate(() => window.__mendDispose());
  console.log('WALK ' + JSON.stringify({
    errors, badResponses, res, returnedImgCheck, beforeChooseBtn, afterChooseBtn,
    startVal, afterRightVal, afterLeftVal, cssAt, swappedSubtitle, hasSingleUndoInHistory,
    mobileLayout, firstSelected, secondSelected, undoBtnText, swappedCountBeforeUndo, badTokensEnd,
  }));
} finally {
  await browser.close();
}
"""


def test_mend_real_walkthrough_and_disk_verify(tmp_path: Path) -> None:
    node, module, executable = _resolve_playwright()
    server, app, media_root, archive_root, state_dir = _start_live_studio(tmp_path)
    try:
        index_path = state_dir / "asset-library" / ali.INDEX_NAME
        index_path.parent.mkdir(parents=True, exist_ok=True)
        app.asset_index_path = index_path
        idx_doc = ali.empty_index()
        ali._write(index_path, idx_doc)

        # Build 6 distinct archived original photos + 1 project using all 6
        ws = tmp_path / "works" / "wk-1"
        ws.mkdir(parents=True, exist_ok=True)
        proj = app.store.create_project(title="周末去山里", local_workspace=str(ws))
        pid = str(proj["id"])
        usage_items = []
        orig_paths: dict[str, Path] = {}
        orig_shas: dict[str, str] = {}
        repaired_paths: list[Path] = []
        repaired_shas: dict[str, str] = {}

        for i in range(6):
            aid = f"asset_mend_{i+1}"
            fname = f"IMG_900{i+1}.jpg"
            orig_p = archive_root / "2026-12" / fname
            _make_distinct_photo(orig_p, 40 + i, exif_dt=f"2026:12:15 10:0{i}:00")
            sha = file_sha256(orig_p)
            orig_paths[aid] = orig_p
            orig_shas[aid] = sha
            copy_p = ws / "media" / fname
            copy_p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(orig_p, copy_p)
            usage_items.append({
                "relPath": f"media/{fname}",
                "assetId": aid,
                "sha256": sha,
                "size": copy_p.stat().st_size,
                "ranges": [],
                "receiptIds": ["r1"],
            })
            tags = [{"category": "quality", "value": "待防抖", "source": "human"}] if i in (0, 1) else [{"category": "quality", "value": "待修", "source": "human"}]
            _add_asset_to_index(
                index_path,
                asset_id=aid,
                title=f"山里照片 0{i+1}",
                rel_path=f"2026-12/{fname}",
                disk_path=orig_p,
                location_id="ext-1",
                captured_at=f"2026-12-15T10:0{i}:00Z",
                facts="测试原片",
                tags=tags,
            )

            # First 5 match cleanly by name + time + picture; 6th is renamed & cropped (mildly brightened, no blur) -> unsure!
            ret_dir = tmp_path / "to_upload"
            if i < 5:
                ret_p = ret_dir / f"IMG_900{i+1}_wink.jpg"
                _retouch_photo(orig_p, ret_p, brightness=1.16, exif_dt=f"2026:12:15 10:0{i}:00", software="Wink")
            else:
                ret_p = ret_dir / "mystery_retouch.jpg"
                _retouch_photo(orig_p, ret_p, brightness=1.05, blur_radius=0.0, crop_box=(0, 0, 210, 180), exif_dt="2026:12:20 00:00:00", software="美图秀秀")
            repaired_paths.append(ret_p)
            repaired_shas[fname] = file_sha256(ret_p)

        write_json_atomic(ws / project_usage.MATERIAL_USAGE_RELPATH, {
            "schema_version": 1, "revision": 1, "updated_at": now_iso(), "items": usage_items,
        })

        cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
        cfg = {
            "baseUrl": f"http://127.0.0.1:{server.server_port}",
            "cookiePair": cookie_pair,
            "projectId": pid,
            "projectTitle": "周末去山里",
            "priorityAssetId": "asset_mend_5",
            "uploadPaths": [str(p) for p in repaired_paths],
        }
        proc = subprocess.run(
            [node, "--input-type=module", "-", module, executable, json.dumps(cfg, ensure_ascii=False)],
            input=WALKTHROUGH_JS,
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=150,
        )
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-2500:]}\nSTDERR:\n{proc.stderr[-2500:]}"
        walk_line = next(line[5:] for line in proc.stdout.splitlines() if line.startswith("WALK "))
        report = json.loads(walk_line)

        assert report["errors"] == [], f"browser errors: {report['errors']} | badResponses: {report['badResponses']}"
        assert report["res"]["hasTools"] is True
        assert report["res"]["hasUnarchivedHint"] is True
        assert report["res"]["firstTodoLabel"] == "山里照片 05"
        assert report["res"]["winkBtnText"] == "在访达里看"
        assert "没装 Wink" in report["res"]["missingWinkNote"]
        assert report["returnedImgCheck"]["count"] == 6
        assert report["returnedImgCheck"]["pairCount"] == 5
        assert report["returnedImgCheck"]["whoCount"] == 1
        assert report["returnedImgCheck"]["allLoaded"] is True
        assert all(s.startswith("/api/footage/returned-frame/") for s in report["returnedImgCheck"]["srcs"])
        assert report["returnedImgCheck"]["cmpNewW"] > 0
        assert report["returnedImgCheck"]["cmpNewSrc"].startswith("/api/footage/returned-frame/")
        assert report["returnedImgCheck"]["badTokens"] is False
        assert report["beforeChooseBtn"] == "5 个都换上"
        assert report["afterChooseBtn"] == "6 个都换上"
        assert report["afterRightVal"] > report["startVal"]
        assert report["afterLeftVal"] < report["afterRightVal"]
        assert report["cssAt"] == f"{report['afterLeftVal']}%"
        assert "都换好了，原片还在" in report["swappedSubtitle"]
        assert report["hasSingleUndoInHistory"] is True
        assert report["mobileLayout"]["cmpTop"] < report["mobileLayout"]["pairsTop"]
        assert report["mobileLayout"]["overflow"] is False
        assert report["mobileLayout"]["prevNextCount"] == 0
        assert report["firstSelected"] != report["secondSelected"]
        assert report["swappedCountBeforeUndo"] == 6
        assert "撤回刚才换上的 6 个" in report["undoBtnText"]
        assert report["badTokensEnd"] is False

        # Verify originals untouched and ALL 6 project copies reverted to original SHA after ONE batch undo click
        for aid, p in orig_paths.items():
            assert file_sha256(p) == orig_shas[aid], f"original {aid} was modified!"
        reverted_on_disk = 0
        for i in range(6):
            fname = f"IMG_900{i+1}.jpg"
            aid = f"asset_mend_{i+1}"
            copy_sha = file_sha256(ws / "media" / fname)
            if copy_sha == orig_shas[aid]:
                reverted_on_disk += 1
        assert reverted_on_disk == 6, f"expected all 6 reverted after single batch undo, got {reverted_on_disk}"

        # Verify 2 copies placed in 待修 folder by 美图秀秀 button
        to_fix_dir = media_root / "待修"
        assert to_fix_dir.is_dir()
        copied_files = [p for p in to_fix_dir.iterdir() if p.is_file()]
        assert len(copied_files) == 2, f"expected 2 files in 待修, got {copied_files}"
    finally:
        server.shutdown()
        server.server_close()


CAPTURES_JS = r"""
import fs from 'node:fs';
import { createRequire } from 'node:module';
const [modulePath, executable, cfgPath] = process.argv.slice(2);
const cfg = JSON.parse(fs.readFileSync(cfgPath, 'utf-8'));
const require = createRequire(import.meta.url);
const { chromium } = require(modulePath);

const errors = [];
const unexpected404s = [];
const launchOpts = { headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] };
if (executable) launchOpts.executablePath = executable;
const browser = await chromium.launch(launchOpts);

async function setupPage(vp, dpr, mode) {
  const ctx = await browser.newContext({
    viewport: vp,
    deviceScaleFactor: dpr,
    reducedMotion: 'reduce',
    animations: 'disabled',
  });
  const page = await ctx.newPage();
  let closing = false;
  page.on('pageerror', e => { if (!closing) errors.push(`${mode}: pageerror ${e.message}`); });
  page.on('console', m => {
    if (closing || m.type() !== 'error') return;
    if (mode === 'error' && m.text().includes('503 (Service Unavailable)')) return;
    errors.push(`${mode}: console ${m.text()}`);
  });
  page.on('response', r => {
    if (closing) return;
    if (r.status() === 404 && !r.url().includes('/favicon')) {
      unexpected404s.push(`${mode}: 404 ${r.url()}`);
    }
  });

  const pics = cfg.pics;
  const makePairs = (modeNow) => {
    const done = modeNow === 'done';
    if (done) {
      return [
        {
          pairId: 'pair-0', state: 'ready',
          returned: { returnId: 'r-0', name: 'IMG_473_meitu.jpg', frame: pics['473.jpg'], software: '美图秀秀', action: '磨皮、调色' },
          original: { assetId: 'a-473', version: 1, title: '雾里的人 01', fileName: 'IMG_473.jpg', frame: pics['473.jpg'] },
          evidence: ['human'], candidates: [], usedIn: [], usedInUnreadable: [], swapId: null,
        },
        {
          pairId: 'pair-1', state: 'swapped',
          returned: { returnId: 'r-1', name: 'IMG_484_wink.jpg', frame: pics['484.jpg'], software: 'Wink', action: '调亮、去噪' },
          original: { assetId: 'a-484', version: 1, title: '山顶草坡 01', fileName: 'IMG_484.jpg', frame: pics['484_dim.jpg'] },
          evidence: ['name'], candidates: [], usedIn: [{ projectId: 'wk-1', title: '两天一夜 · 进山' }], usedInUnreadable: [], swapId: 'swap-1',
        },
        {
          pairId: 'pair-2', state: 'ready',
          returned: { returnId: 'r-2', name: 'IMG_206_meitu.jpg', frame: pics['206.jpg'], software: '美图秀秀', action: '调色、拉直' },
          original: { assetId: 'a-206', version: 1, title: '农舍日落 02', fileName: 'IMG_206.jpg', frame: pics['206_flat.jpg'] },
          evidence: ['name'], candidates: [], usedIn: [{ projectId: 'wk-1', title: '两天一夜 · 进山' }], usedInUnreadable: [], swapId: null,
        },
        {
          pairId: 'pair-3', state: 'ready',
          returned: { returnId: 'r-3', name: 'IMG_182_wink.jpg', frame: pics['182.jpg'], software: 'Wink', action: '防抖' },
          original: { assetId: 'a-182', version: 1, title: '公路转弯 01', fileName: 'IMG_182.jpg', frame: pics['182.jpg'] },
          evidence: ['time', 'picture'], candidates: [], usedIn: [{ projectId: 'wk-1', title: '两天一夜 · 进山' }], usedInUnreadable: [], swapId: null,
        },
        {
          pairId: 'pair-4', state: 'ready',
          returned: { returnId: 'r-4', name: 'IMG_469_wink.jpg', frame: pics['469.jpg'], software: 'Wink', action: '防抖、变清晰' },
          original: { assetId: 'a-469', version: 1, title: '划船 02', fileName: 'IMG_469.jpg', frame: pics['469_soft.jpg'] },
          evidence: ['time', 'picture'], candidates: [], usedIn: [], usedInUnreadable: [], swapId: null,
        },
        {
          pairId: 'pair-5', state: 'ready',
          returned: { returnId: 'r-5', name: 'IMG_124_wink.jpg', frame: pics['124.jpg'], software: 'Wink', action: '变清晰' },
          original: { assetId: 'a-124', version: 1, title: '小船 02', fileName: 'IMG_124.jpg', frame: pics['124_soft.jpg'] },
          evidence: ['name'], candidates: [], usedIn: [], usedInUnreadable: [], swapId: null,
        },
      ];
    }
    return [
      {
        pairId: 'pair-unsure', state: 'unsure',
        returned: { returnId: 'r-0', name: 'IMG_447_meitu.jpg', frame: pics['447_crop.jpg'], software: '美图秀秀', action: '磨皮、调色' },
        original: null, evidence: [],
        candidates: [
          { assetId: 'a-447', title: '湖边站着 01', frame: pics['447.jpg'], distance: 6 },
          { assetId: 'a-473', title: '雾里的人 01', frame: pics['473.jpg'], distance: 9 },
          { assetId: 'a-505', title: '天黑的人影 01', frame: pics['505.jpg'], distance: 12 },
        ],
        usedIn: [], usedInUnreadable: [], swapId: null,
      },
      {
        pairId: 'pair-1', state: 'ready',
        returned: { returnId: 'r-1', name: 'IMG_484_wink.jpg', frame: pics['484.jpg'], software: 'Wink', action: '调亮、去噪' },
        original: { assetId: 'a-484', version: 1, title: '山顶草坡 01', fileName: 'IMG_484.jpg', frame: pics['484_dim.jpg'] },
        evidence: ['name'], candidates: [], usedIn: [{ projectId: 'wk-1', title: '两天一夜 · 进山' }], usedInUnreadable: [], swapId: null,
      },
      {
        pairId: 'pair-2', state: 'ready',
        returned: { returnId: 'r-2', name: 'IMG_206_meitu.jpg', frame: pics['206.jpg'], software: '美图秀秀', action: '调色、拉直' },
        original: { assetId: 'a-206', version: 1, title: '农舍日落 02', fileName: 'IMG_206.jpg', frame: pics['206_flat.jpg'] },
        evidence: ['name'], candidates: [], usedIn: [{ projectId: 'wk-1', title: '两天一夜 · 进山' }], usedInUnreadable: [], swapId: null,
      },
      {
        pairId: 'pair-3', state: 'ready',
        returned: { returnId: 'r-3', name: 'IMG_182_wink.jpg', frame: pics['182.jpg'], software: 'Wink', action: '防抖' },
        original: { assetId: 'a-182', version: 1, title: '公路转弯 01', fileName: 'IMG_182.jpg', frame: pics['182.jpg'] },
        evidence: ['time', 'picture'], candidates: [], usedIn: [{ projectId: 'wk-1', title: '两天一夜 · 进山' }], usedInUnreadable: [], swapId: null,
      },
      {
        pairId: 'pair-4', state: 'ready',
        returned: { returnId: 'r-4', name: 'IMG_469_wink.jpg', frame: pics['469.jpg'], software: 'Wink', action: '防抖、变清晰' },
        original: { assetId: 'a-469', version: 1, title: '划船 02', fileName: 'IMG_469.jpg', frame: pics['469_soft.jpg'] },
        evidence: ['time', 'picture'], candidates: [], usedIn: [], usedInUnreadable: [], swapId: null,
      },
      {
        pairId: 'pair-5', state: 'ready',
        returned: { returnId: 'r-5', name: 'IMG_124_wink.jpg', frame: pics['124.jpg'], software: 'Wink', action: '变清晰' },
        original: { assetId: 'a-124', version: 1, title: '小船 02', fileName: 'IMG_124.jpg', frame: pics['124_soft.jpg'] },
        evidence: ['name'], candidates: [], usedIn: [], usedInUnreadable: [], swapId: null,
      },
    ];
  };
  const todo = [
    { assetId: 't-1', title: '盘山公路 03', frame: pics['191.jpg'], why: 'shaky', note: '画面抖' },
    { assetId: 't-2', title: '铁轨 03', frame: pics['197.jpg'], why: 'shaky', note: '画面抖' },
    { assetId: 't-3', title: '芦苇 02', frame: pics['128.jpg'], why: 'shaky', note: '画面抖' },
    { assetId: 't-4', title: '码头日落 02', frame: pics['499.jpg'], why: 'shaky', note: '画面抖' },
    { assetId: 't-5', title: '林间路 02', frame: pics['202.jpg'], why: 'toFix', note: '太暗' },
    { assetId: 't-6', title: '雾里的人 02', frame: pics['473.jpg'], why: 'toFix', note: '发灰' },
  ];

  const releasePending = [];
  const holdUntilClose = () => new Promise(resolve => { releasePending.push(resolve); });

  await page.route('**/api/footage/returned', async route => {
    if (mode === 'uploading') {
      await holdUntilClose();
      return route.abort().catch(() => {});
    }
    if (mode === 'broken') {
      return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'upload_broken', message: '上传中途断开了，没有留下半个文件，请再传一次' } }) });
    }
    return route.continue();
  });

  let undoSwapped = false;
  const makeUndoPairs = (swappedNow) => [
    {
      pairId: 'pair-1', state: swappedNow ? 'swapped' : 'ready',
      returned: { returnId: 'r-1', name: 'IMG_484_wink.jpg', frame: pics['484.jpg'], software: 'Wink', action: '调亮、去噪' },
      original: { assetId: 'a-484', version: 1, title: '山顶草坡 01', fileName: 'IMG_484.jpg', frame: pics['484_dim.jpg'] },
      evidence: ['name'], candidates: [], usedIn: [{ projectId: 'wk-1', title: '两天一夜 · 进山' }], usedInUnreadable: [], swapId: swappedNow ? 'swap-1' : null,
    },
    {
      pairId: 'pair-2', state: swappedNow ? 'swapped' : 'ready',
      returned: { returnId: 'r-2', name: 'IMG_206_meitu.jpg', frame: pics['206.jpg'], software: '美图秀秀', action: '调色、拉直' },
      original: { assetId: 'a-206', version: 1, title: '农舍日落 02', fileName: 'IMG_206.jpg', frame: pics['206_flat.jpg'] },
      evidence: ['name'], candidates: [], usedIn: [{ projectId: 'wk-1', title: '两天一夜 · 进山' }], usedInUnreadable: [], swapId: swappedNow ? 'swap-2' : null,
    },
    {
      pairId: 'pair-3', state: swappedNow ? 'swapped' : 'ready',
      returned: { returnId: 'r-3', name: 'IMG_182_wink.jpg', frame: pics['182.jpg'], software: 'Wink', action: '防抖' },
      original: { assetId: 'a-182', version: 1, title: '公路转弯 01', fileName: 'IMG_182.jpg', frame: pics['182.jpg'] },
      evidence: ['time', 'picture'], candidates: [], usedIn: [{ projectId: 'wk-1', title: '两天一夜 · 进山' }], usedInUnreadable: [], swapId: swappedNow ? 'swap-3' : null,
    },
    {
      pairId: 'pair-4', state: swappedNow ? 'swapped' : 'ready',
      returned: { returnId: 'r-4', name: 'IMG_469_wink.jpg', frame: pics['469.jpg'], software: 'Wink', action: '防抖、变清晰' },
      original: { assetId: 'a-469', version: 1, title: '划船 02', fileName: 'IMG_469.jpg', frame: pics['469_soft.jpg'] },
      evidence: ['time', 'picture'], candidates: [], usedIn: [], usedInUnreadable: [], swapId: swappedNow ? 'swap-4' : null,
    },
    {
      pairId: 'pair-5', state: swappedNow ? 'swapped' : 'ready',
      returned: { returnId: 'r-5', name: 'IMG_124_wink.jpg', frame: pics['124.jpg'], software: 'Wink', action: '变清晰' },
      original: { assetId: 'a-124', version: 1, title: '小船 02', fileName: 'IMG_124.jpg', frame: pics['124_soft.jpg'] },
      evidence: ['name'], candidates: [], usedIn: [], usedInUnreadable: [], swapId: swappedNow ? 'swap-5' : null,
    },
  ];

  await page.route('**/api/desk/run/*', async route => {
    const url = route.request().url();
    const ok = data => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data }) });
    if (url.endsWith('/footage.mend.swap')) {
      undoSwapped = true;
      return ok({
        jobId: 'swap-cap-5',
        swapped: [1, 2, 3, 4, 5].map(i => ({ pairId: `pair-${i}`, swapId: `swap-${i}` })),
        skipped: [],
      });
    }
    if (url.endsWith('/jobs.show')) {
      if (mode === 'running') {
        return ok({
          state: 'running',
          step: '正在修第 2 个，一共 6 个',
          progress: { done: 1, total: 6, percent: 50 },
          canStop: true,
        });
      }
      if (mode === 'failed') {
        return ok({
          state: 'done',
          step: '已完成',
          progress: { done: 5, total: 6 },
          receipt: {
            done: [],
            failed: [{ assetId: 't-2', why: '这张照片读不开，先没修' }],
            stopped: false,
            stoppedReason: null,
          },
        });
      }
      return ok({
        state: 'done',
        step: '已完成',
        progress: { done: 5, total: 5 },
        receipt: {
          swapped: [1, 2, 3, 4, 5].map(i => ({ pairId: `pair-${i}`, swapId: `swap-${i}` })),
          skipped: [],
        },
      });
    }
    if (url.endsWith('/footage.mend.tools')) {
      const noVidstab = mode === 'no-vidstab';
      const running = mode === 'running'
        ? { jobId: 'autofix-cap-run' }
        : (mode === 'failed' ? { jobId: 'autofix-cap-fail' } : null);
      return ok({
        tools: [
          { id: 'brighten', on: true, amount: 62, available: true, why: null },
          { id: 'sharpen', on: true, amount: 50, available: true, why: null },
          { id: 'denoise', on: true, amount: 40, available: true, why: null },
          { id: 'stabilize', on: false, amount: null, available: !noVidstab, why: noVidstab ? '这台电脑的 ffmpeg 没有防抖' : null },
        ],
        running,
      });
    }
    if (url.endsWith('/footage.mend.tools.save')) {
      const body = JSON.parse(route.request().postData() || '{}');
      return ok({ tools: body.tools || [], running: null });
    }
    if (url.endsWith('/footage.mend.autofix.check')) {
      if (mode === 'preflight') {
        return ok({
          items: [
            { assetId: 't-1', ok: true, why: null, notes: ['杜比视界修完会变成普通 HDR'] },
            { assetId: 't-2', ok: true, why: null, notes: ['杜比视界修完会变成普通 HDR'] },
            { assetId: 't-3', ok: false, why: '在「归档盘一号」上，插上再修', notes: [] },
            { assetId: 't-4', ok: true, why: null, notes: [] },
            { assetId: 't-5', ok: true, why: null, notes: [] },
            { assetId: 't-6', ok: true, why: null, notes: [] },
          ],
          needBytes: 200 * 1024 * 1024,
          freeBytes: 8 * 1024 ** 3,
        });
      }
      return ok({
        items: todo.map(t => ({ assetId: t.assetId, ok: true, why: null, notes: [] })),
        needBytes: 120 * 1024 * 1024,
        freeBytes: 8 * 1024 ** 3,
      });
    }
    if (url.endsWith('/footage.mend.autofix')) {
      return ok({ jobId: 'autofix-cap-run' });
    }
    if (url.endsWith('/footage.mend.show')) {
      if (mode === 'loading') {
        await holdUntilClose();
        return route.abort().catch(() => {});
      }
      if (mode === 'error') {
        return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'mend_unreadable', message: '要修的没读到' } }) });
      }
      if (mode === 'empty') return ok({ pairs: [], todo: [], swappedCount: 0, revision: 1 });
      if (mode === 'undo') {
        return ok({ pairs: makeUndoPairs(undoSwapped), todo, swappedCount: undoSwapped ? 5 : 0, revision: undoSwapped ? 3 : 2 });
      }
      if (mode === 'unknown') {
        return ok({
          pairs: [{
            pairId: 'pair-u1', state: 'unknown',
            returned: { returnId: 'r-u1', name: 'mystery.jpg', frame: pics['447.jpg'], software: null },
            original: null, evidence: [], candidates: [], usedIn: [], usedInUnreadable: [], swapId: null,
          }],
          todo: [], swappedCount: 0, revision: 1,
        });
      }
      if (mode === 'relink') {
        const pairs = makePairs('normal');
        pairs[1].needsRelink = true;
        pairs[1].usedInUnreadable = ['老素材作品'];
        return ok({ pairs, todo, swappedCount: 0, revision: 2 });
      }
      return ok({ pairs: makePairs(mode), todo, swappedCount: mode === 'done' ? 1 : 0, revision: 2 });
    }
    if (url.endsWith('/footage.returned.apps')) return ok({ wink: true, meitu: true });
    if (url.endsWith('/footage.returned.list')) return ok({ items: [] });
    if (url.endsWith('/footage.show')) {
      return ok({
        asset: { asset_id: 'a-484', title: '山顶草坡 01' },
        history: [
          { software: '手机拍的', action: '', at: '2026-05-15T09:20:00Z' },
          { software: mode === 'done' ? '美图秀秀' : 'Wink', action: mode === 'done' ? '磨皮、调色' : '调亮、去噪', at: '2026-05-16T02:10:00Z' },
        ],
      });
    }
    return ok({});
  });

  await page.route('**/index.html', async route => {
    const resp = await route.fetch();
    const html = (await resp.text()).replace(/<script[^>]*src="\/app\.js"[^>]*><\/script>/i, '');
    await route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: html });
  });

  await page.goto(cfg.baseUrl + '/index.html', { waitUntil: 'domcontentloaded' });
  await page.evaluate(async () => {
    // Activate the real shell frame with 项目 selected (same pattern as files page capture).
    const topbar = document.querySelector('.topbar');
    if (topbar) topbar.hidden = true;
    const rev = document.querySelector('#review-screen');
    if (rev) rev.hidden = true;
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
    const { configureDesk, stateBlock, run } = await import('/ui/desk.js');
    configureDesk('capture-csrf', [
      { op: 'footage.mend.show' }, { op: 'footage.mend.swap' }, { op: 'jobs.show' }, { op: 'jobs.stop' },
      { op: 'footage.returned.apps' }, { op: 'footage.returned.list' }, { op: 'footage.show' },
      { op: 'footage.mend.tools' }, { op: 'footage.mend.tools.save' },
      { op: 'footage.mend.autofix.check' }, { op: 'footage.mend.autofix' },
    ]);
    const mod = await import('/pages/mend.js');
    void mod.mount({
      root: host,
      screen: 'mend',
      projectId: 'wk-1',
      title: '周末去山里',
      draft: {},
      signal: new AbortController().signal,
      stateBlock,
      go: () => {},
      run: (op, args, opts) => run(op, args, opts),
      showJob: jobId => run('jobs.show', { jobId }),
      stopJob: jobId => run('jobs.stop', { jobId }),
      poll: () => () => {},
      onDispose: () => {},
      catalog: [],
    });
  });

  if (mode === 'loading') {
    await page.waitForTimeout(300);
  } else {
    await page.waitForSelector('[data-design-id="mend-drop"]', { timeout: 10000 });
    await page.waitForTimeout(250);
    if (mode === 'uploading' || mode === 'broken') {
      await page.locator('[data-md-file-input]').setInputFiles([cfg.uploadSamplePath]);
      await page.waitForSelector('[data-md-uploads]', { timeout: 5000 });
      await page.waitForTimeout(mode === 'broken' ? 250 : 180);
    }
    if (mode === 'undo') {
      await page.locator('[data-md-swapall]').click();
      await page.waitForSelector('[data-md-undo-batch]', { timeout: 5000 });
      await page.waitForTimeout(200);
    }
    if (mode === 'tools' || mode === 'running' || mode === 'no-vidstab' || mode === 'preflight') {
      await page.locator('[data-design-id="mend-tools"] > summary').click();
      await page.waitForSelector('[data-design-id="mend-tools"][open]', { timeout: 5000 });
      if (mode === 'preflight') {
        await page.waitForSelector('[data-md-autofix-notes]', { timeout: 5000 });
      }
      if (mode === 'running') {
        await page.waitForSelector('[data-md-job-bar="autofix-cap-run"]', { timeout: 5000 });
      }
      await page.waitForTimeout(200);
    }
    if (mode === 'failed') {
      await page.waitForSelector('[data-md-todo-err="t-2"]', { timeout: 5000 });
      await page.waitForTimeout(150);
    }
  }

  let mobShortTaps = null;
  if (vp.width <= 390 && mode === 'normal') {
    mobShortTaps = await page.evaluate(() => {
      __SHORT_TAPS_JS__
      return shortTaps();
    });
  }

  // Stretch viewport height to full content height BEFORE waiting for lazy images so all imgs enter the viewport and decode.
  const fullHeight = await page.evaluate(() => Math.max(document.documentElement.scrollHeight, document.body.scrollHeight));
  if (vp.width > 860) {
    await page.evaluate(h => {
      const sc = document.querySelector('.side-content');
      if (sc) {
        sc.style.setProperty('min-height', `${h}px`);
        sc.style.setProperty('height', `${h}px`);
      }
    }, vp.height);
  }
  await page.setViewportSize({ width: vp.width, height: fullHeight });
  await page.waitForTimeout(150);
  await page.evaluate(async () => {
    if (document.fonts?.ready) await document.fonts.ready;
    const imgs = [...document.querySelectorAll('img')];
    await Promise.all(imgs.map(img => {
      if (img.complete && img.naturalWidth > 0) return Promise.resolve();
      return new Promise(r => {
        const t = setTimeout(r, 3000);
        img.addEventListener('load', () => { clearTimeout(t); r(); }, { once: true });
        img.addEventListener('error', () => { clearTimeout(t); r(); }, { once: true });
      });
    }));
  });
  await page.waitForTimeout(100);

  const info = await page.evaluate(() => {
    const tyBody = getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim();
    const overflow = document.documentElement.scrollWidth > window.innerWidth + 1;
    const badTokens = /\b(undefined|null|NaN)\b/.test(document.body.innerText || '');
    const ids = ['mend-head', 'mend-drop', 'mend-pairs', 'mend-compare', 'mend-history', 'mend-out', 'mend-tools'];
    const rects = {};
    for (const id of ids) {
      const el = document.querySelector(`[data-design-id="${id}"]`);
      if (el) {
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        rects[id] = { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height), r: s.borderRadius, p: s.padding };
      }
    }
    const outl = document.querySelector('.md-outl');
    const his = document.querySelector('.md-his');
    const chk = document.querySelector('.md-outl input[type="checkbox"]');
    const rowBtn = document.querySelector('.md-pair .md-pair-acts .btn');
    const outBtns = [...document.querySelectorAll('.md-oh .btn')].map(b => Math.round(b.getBoundingClientRect().height));
    const hitHeight = el => {
      if (!el) return 0;
      const r = el.getBoundingClientRect();
      const after = getComputedStyle(el, '::after');
      if (after.content === 'none' || after.position !== 'absolute') return r.height;
      return r.height - (parseFloat(after.top) || 0) - (parseFloat(after.bottom) || 0);
    };
    const chooseBtn = document.querySelector('[data-md-choose-btn]');
    const finderBtn = document.querySelector('[data-md-open="finder"]');
    const winkBtn = document.querySelector('[data-md-open="wink"]');
    const drop = document.querySelector('.md-drop');
    const whoB = document.querySelector('.md-who b');
    const whoSmall = document.querySelector('.md-who small.md-pp');
    const hisB = document.querySelector('.md-his li:first-child b');
    const hisSmall = document.querySelector('.md-his li:first-child small.md-pp');
    const doneLbl = document.querySelector('.md-done-lbl');
    const fogImg = [...document.querySelectorAll('.md-pair')].find(el => (el.innerText || '').includes('雾里的人 01'))?.querySelector('img')?.getAttribute('src') || null;
    const cmpEl = document.querySelector('[data-design-id="mend-compare"]');
    const noneBtn = document.querySelector('[data-md-none]');
    const swapAllBtn = document.querySelector('[data-md-swapall]');
    const undoBatchBtn = document.querySelector('[data-md-undo-batch]');
    const usedText = document.querySelector('[data-md-used]')?.innerText?.trim() || '';
    const errText = document.querySelector('[data-design-state="error"]')?.innerText || '';
    const errCount = (errText.match(/要修的没读到/g) || []).length;
    const panelBg = getComputedStyle(document.documentElement).getPropertyValue('--panel').trim();
    const toolsEl = document.querySelector('[data-design-id="mend-tools"]');
    const toolsSummary = toolsEl?.querySelector('summary');
    const toolsSide = toolsEl?.querySelector('.md-here-side');
    const toolsList = toolsEl?.querySelector('.md-tls');
    const toolsTitle = toolsEl?.querySelector('[data-md-autofix-title]');
    const toolsBtn = toolsEl?.querySelector('[data-md-autofix]');
    const toolsNotes = toolsEl?.querySelector('[data-md-autofix-notes]');
    const amts = [...document.querySelectorAll('[data-md-amt]')].map(el => {
      const r = el.getBoundingClientRect();
      const bar = el.querySelector('i');
      const br = bar ? bar.getBoundingClientRect() : { width: 0, height: 0 };
      return {
        id: el.getAttribute('data-md-amt'),
        aria: el.getAttribute('aria-label'),
        w: Math.round(r.width),
        h: Math.round(r.height),
        barW: Math.round(br.width),
        barH: Math.round(br.height),
        barBg: bar ? getComputedStyle(bar).backgroundImage : '',
      };
    });
    const sws = [...document.querySelectorAll('[data-md-sw]')].map(el => {
      const r = el.getBoundingClientRect();
      const bef = getComputedStyle(el, '::before');
      return {
        id: el.getAttribute('data-md-sw'),
        checked: el.getAttribute('aria-checked'),
        disabled: el.disabled,
        w: Math.round(r.width),
        h: Math.round(r.height),
        bg: bef.backgroundColor,
      };
    });
    const jobBar = document.querySelector('[data-md-job-bar]');
    const jobTrack = document.querySelector('[data-md-job-track]');
    const jobFill = jobTrack?.querySelector('i');
    const todoErrEl = document.querySelector('[data-md-todo-err]');
    const stabNote = document.querySelector('[data-md-tool-note="stabilize"]')?.textContent?.trim() || '';
    const pairThumbs = [...document.querySelectorAll('.md-pr .md-th img')].map(img => {
      const r = img.getBoundingClientRect();
      return { w: Math.round(r.width), h: Math.round(r.height), nw: img.naturalWidth };
    });
    const todoThumbs = [...document.querySelectorAll('.md-outl .md-th img')].map(img => {
      const r = img.getBoundingClientRect();
      return { w: Math.round(r.width), h: Math.round(r.height), nw: img.naturalWidth };
    });
    const cmpBai = document.querySelector('.md-bai');
    const cmpRect = cmpBai ? cmpBai.getBoundingClientRect() : null;
    const cmpHandle = cmpEl?.querySelector('.md-bai > b');
    let cmpHandleShadow = null;
    let expectedTightShadow = null;
    let floatShadow = null;
    if (cmpHandle) {
      cmpHandleShadow = getComputedStyle(cmpHandle, '::after').boxShadow;
      const pTight = document.createElement('span');
      pTight.style.boxShadow = '0 2px 8px color-mix(in srgb,var(--media-bg) 35%,transparent)';
      const pFloat = document.createElement('span');
      pFloat.style.boxShadow = 'var(--shadow-float)';
      document.body.append(pTight, pFloat);
      expectedTightShadow = getComputedStyle(pTight).boxShadow;
      floatShadow = getComputedStyle(pFloat).boxShadow;
      pTight.remove();
      pFloat.remove();
    }
    const toolsMetrics = {
      open: Boolean(toolsEl?.open),
      summaryH: toolsSummary ? Math.round(toolsSummary.getBoundingClientRect().height) : 0,
      sideW: toolsSide ? Math.round(toolsSide.getBoundingClientRect().width) : 0,
      sideTop: toolsSide ? Math.round(toolsSide.getBoundingClientRect().top) : 0,
      listBottom: toolsList ? Math.round(toolsList.getBoundingClientRect().bottom) : 0,
      titleText: toolsTitle?.textContent?.trim() || '',
      btnText: toolsBtn?.textContent?.trim() || '',
      btnDisabled: Boolean(toolsBtn?.disabled),
      btnH: toolsBtn ? Math.round(toolsBtn.getBoundingClientRect().height) : 0,
      btnTop: toolsBtn ? Math.round(toolsBtn.getBoundingClientRect().top) : 0,
      notesBottom: toolsNotes ? Math.round(toolsNotes.getBoundingClientRect().bottom) : 0,
      notesText: toolsNotes?.innerText?.trim() || '',
      amts,
      sws,
      stabNote,
      panelBg: toolsEl ? getComputedStyle(toolsEl).backgroundColor : panelBg,
      jobBar: jobBar ? {
        w: Math.round(jobBar.getBoundingClientRect().width),
        h: Math.round(jobBar.getBoundingClientRect().height),
        bg: getComputedStyle(jobBar).backgroundColor,
        text: jobBar.innerText.trim(),
        trackW: jobTrack ? Math.round(jobTrack.getBoundingClientRect().width) : 0,
        trackH: jobTrack ? Math.round(jobTrack.getBoundingClientRect().height) : 0,
        trackBg: jobTrack ? getComputedStyle(jobTrack).backgroundColor : '',
        fillW: jobFill ? Math.round(jobFill.getBoundingClientRect().width) : 0,
        fillH: jobFill ? Math.round(jobFill.getBoundingClientRect().height) : 0,
        fillBg: jobFill ? getComputedStyle(jobFill).backgroundColor : '',
      } : null,
      todoErr: todoErrEl ? {
        w: Math.round(todoErrEl.getBoundingClientRect().width),
        h: Math.round(todoErrEl.getBoundingClientRect().height),
        color: getComputedStyle(todoErrEl).color,
        text: todoErrEl.textContent.trim(),
      } : null,
      pairThumbsOk: pairThumbs.length === 0 || pairThumbs.every(t => t.w > 0 && t.h > 0 && t.nw > 0),
      todoThumbsOk: todoThumbs.length === 0 || todoThumbs.every(t => t.w > 0 && t.h > 0 && t.nw > 0),
      cmpSize: cmpRect ? { w: Math.round(cmpRect.width), h: Math.round(cmpRect.height) } : null,
    };
    return {
      tyBody, overflow, badTokens, scrollH: document.documentElement.scrollHeight, rects,
      toolsMetrics,
      metrics: {
        outlPad: outl ? getComputedStyle(outl).padding : null,
        hisMt: his ? getComputedStyle(his).marginTop : null,
        chkSize: chk ? `${Math.round(chk.getBoundingClientRect().width)}x${Math.round(chk.getBoundingClientRect().height)}` : null,
        rowBtnH: rowBtn ? Math.round(rowBtn.getBoundingClientRect().height) : null,
        outBtnHs: outBtns,
        chooseBtnH: chooseBtn ? Number(chooseBtn.getBoundingClientRect().height.toFixed(1)) : null,
        chooseBtnHitH: chooseBtn ? Number(hitHeight(chooseBtn).toFixed(1)) : null,
        swapAllBtnH: swapAllBtn ? Number(swapAllBtn.getBoundingClientRect().height.toFixed(1)) : null,
        swapAllBtnHitH: swapAllBtn ? Number(hitHeight(swapAllBtn).toFixed(1)) : null,
        noneBtnH: noneBtn ? Number(noneBtn.getBoundingClientRect().height.toFixed(1)) : null,
        noneBtnHitH: noneBtn ? Number(hitHeight(noneBtn).toFixed(1)) : null,
        finderBtnW: finderBtn ? Number(finderBtn.getBoundingClientRect().width.toFixed(1)) : null,
        finderBtnH: finderBtn ? Number(finderBtn.getBoundingClientRect().height.toFixed(1)) : null,
        finderBtnTop: finderBtn ? Number(finderBtn.getBoundingClientRect().top.toFixed(1)) : null,
        winkBtnTop: winkBtn ? Number(winkBtn.getBoundingClientRect().top.toFixed(1)) : null,
        whoGap: (whoB && whoSmall) ? Number((whoSmall.getBoundingClientRect().top - whoB.getBoundingClientRect().bottom).toFixed(2)) : null,
        whoSmallMt: whoSmall ? getComputedStyle(whoSmall).marginTop : null,
        hisGap: (hisB && hisSmall) ? Number((hisSmall.getBoundingClientRect().top - hisB.getBoundingClientRect().bottom).toFixed(2)) : null,
        hisSmallMt: hisSmall ? getComputedStyle(hisSmall).marginTop : null,
        doneLblSize: doneLbl ? getComputedStyle(doneLbl).fontSize : null,
        doneLblWeight: doneLbl ? getComputedStyle(doneLbl).fontWeight : null,
        fogImg,
        cmpHasOld: Boolean(cmpEl?.querySelector('.md-old')),
        cmpHasNew: Boolean(cmpEl?.querySelector('.md-new')),
        cmpHasDivider: Boolean(cmpEl?.querySelector('.md-bai > b')),
        cmpHandleShadow,
        expectedTightShadow,
        floatShadow,
        cmpHasSlider: Boolean(cmpEl?.querySelector('[data-md-split]')),
        cmpHasBeforeAfterText: /修前|修后/.test(cmpEl?.innerText || ''),
        cmpImgCount: cmpEl ? cmpEl.querySelectorAll('img').length : 0,
        usedText,
        noneBtnText: noneBtn ? noneBtn.innerText.trim() : null,
        hasSwapAll: Boolean(swapAllBtn),
        undoBatchText: undoBatchBtn ? undoBatchBtn.innerText.trim() : null,
        errCount,
        dropBg: drop ? getComputedStyle(drop).backgroundColor : null,
        prevNextCount: document.querySelectorAll('[data-md-prev],[data-md-next]').length,
        navSelected: document.querySelector('[data-nav][aria-current="page"]')?.dataset.nav || null,
      },
    };
  });

  info.mobShortTaps = mobShortTaps;
  const buf = await page.screenshot({ fullPage: true });
  closing = true;
  while (releasePending.length) releasePending.pop()();
  return { ctx, buf, info };
}

try {
  const shots = [
    ['mend-u-full', { width: 1594, height: 884 }, 2, 'normal'],
    ['mend-d-full', { width: 1920, height: 1080 }, 1, 'normal'],
    ['mend-m-full', { width: 390, height: 844 }, 2, 'normal'],
    ['mend-done-u', { width: 1594, height: 884 }, 2, 'done'],
    ['mend-done-m', { width: 390, height: 844 }, 2, 'done'],
    ['mend-undo-u', { width: 1594, height: 884 }, 2, 'undo'],
    ['mend-undo-m', { width: 390, height: 844 }, 2, 'undo'],
    ['mend-empty-u', { width: 1594, height: 884 }, 2, 'empty'],
    ['mend-empty-m', { width: 390, height: 844 }, 2, 'empty'],
    ['mend-loading-u', { width: 1594, height: 884 }, 2, 'loading'],
    ['mend-loading-m', { width: 390, height: 844 }, 2, 'loading'],
    ['mend-unknown-u', { width: 1594, height: 884 }, 2, 'unknown'],
    ['mend-unknown-m', { width: 390, height: 844 }, 2, 'unknown'],
    ['mend-relink-u', { width: 1594, height: 884 }, 2, 'relink'],
    ['mend-relink-m', { width: 390, height: 844 }, 2, 'relink'],
    ['mend-error-u', { width: 1594, height: 884 }, 2, 'error'],
    ['mend-error-m', { width: 390, height: 844 }, 2, 'error'],
    ['mend-uploading-u', { width: 1594, height: 884 }, 2, 'uploading'],
    ['mend-uploading-m', { width: 390, height: 844 }, 2, 'uploading'],
    ['mend-broken-u', { width: 1594, height: 884 }, 2, 'broken'],
    ['mend-broken-m', { width: 390, height: 844 }, 2, 'broken'],
    ['mend-tools-u', { width: 1594, height: 884 }, 2, 'tools'],
    ['mend-tools-d', { width: 1920, height: 1080 }, 1, 'tools'],
    ['mend-tools-m', { width: 390, height: 844 }, 2, 'tools'],
    ['mend-running-u', { width: 1594, height: 884 }, 2, 'running'],
    ['mend-running-m', { width: 390, height: 844 }, 2, 'running'],
    ['mend-no-vidstab-u', { width: 1594, height: 884 }, 2, 'no-vidstab'],
    ['mend-no-vidstab-m', { width: 390, height: 844 }, 2, 'no-vidstab'],
    ['mend-failed-u', { width: 1594, height: 884 }, 2, 'failed'],
    ['mend-failed-m', { width: 390, height: 844 }, 2, 'failed'],
    ['mend-preflight-u', { width: 1594, height: 884 }, 2, 'preflight'],
    ['mend-preflight-m', { width: 390, height: 844 }, 2, 'preflight'],
  ];
  const meta = {};
  for (const [name, vp, dpr, mode] of shots) {
    console.error('[cap] start ' + name);
    const { ctx, buf, info } = await setupPage(vp, dpr, mode);
    fs.writeFileSync(cfg.outDir + '/' + name + '.png', buf);
    meta[name] = info;
    await ctx.close();
    console.error('[cap] done ' + name);
  }
  console.log('REPORT ' + JSON.stringify({ errors, unexpected404s, meta }));
} finally {
  await browser.close();
}
"""


def test_mend_captures_and_states(tmp_path: Path) -> None:
    node, module, executable = _resolve_playwright()
    server, _app, _mr, _ar, _sd = _start_live_studio(tmp_path)
    try:
        pics = _load_pics_map(tmp_path)
        upload_sample = tmp_path / "IMG_484_wink.jpg"
        write_bytes_atomic(upload_sample, _sample_jpg_bytes((118, 106, 82), size=(640, 400)))
        caps_tmp = tmp_path / "caps"
        caps_tmp.mkdir(parents=True, exist_ok=True)
        cfg = {"baseUrl": f"http://127.0.0.1:{server.server_port}", "pics": pics, "uploadSamplePath": str(upload_sample), "outDir": str(caps_tmp)}
        cfg_path = tmp_path / "captures-cfg.json"
        write_json_atomic(cfg_path, cfg)
        proc = subprocess.run(
            [node, "--input-type=module", "-", module, executable, str(cfg_path)],
            input=CAPTURES_JS.replace("__SHORT_TAPS_JS__", SHORT_TAPS_JS),
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=300,
        )
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-2500:]}\nSTDERR:\n{proc.stderr[-2500:]}"

        if EVIDENCE_DIR.exists():
            shutil.rmtree(EVIDENCE_DIR)
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        saved = set()
        for png in caps_tmp.glob("*.png"):
            write_bytes_atomic(EVIDENCE_DIR / png.name, png.read_bytes(), random_temp=True, cleanup="always")
            saved.add(png.stem)
        report = None
        for line in proc.stdout.splitlines():
            if line.startswith("REPORT "):
                report = json.loads(line[7:])

        assert report is not None
        filtered_errors = [
            e for e in report["errors"]
            if not (e.startswith("broken: console") and "409" in e)
        ]
        assert filtered_errors == [], f"console/page errors: {filtered_errors}"
        assert report["unexpected404s"] == [], f"unexpected 404s: {report['unexpected404s']}"
        for name, info in report["meta"].items():
            assert info["tyBody"] != "", f"missing --ty-body-size in {name}"
            assert info["overflow"] is False, f"horizontal overflow in {name}"
            assert info["badTokens"] is False, f"undefined/null/NaN rendered in {name}"
            assert info["metrics"]["navSelected"] == "projects", f"nav projects not selected in {name}"
            assert info["metrics"]["prevNextCount"] == 0, f"unexpected prev/next controls in {name}"
        u_m = report["meta"]["mend-u-full"]["metrics"]
        m_m = report["meta"]["mend-m-full"]["metrics"]
        done_m = report["meta"]["mend-done-u"]["metrics"]
        unk_m = report["meta"]["mend-unknown-u"]["metrics"]
        err_m = report["meta"]["mend-error-u"]["metrics"]
        undo_u = report["meta"]["mend-undo-u"]["metrics"]
        undo_m = report["meta"]["mend-undo-m"]["metrics"]
        assert u_m["outlPad"] == "0px 20px", u_m
        assert m_m["outlPad"] == "0px 16px", m_m
        assert u_m["hisMt"] == "16px", u_m
        assert u_m["whoSmallMt"] == "0px", u_m
        assert u_m["hisSmallMt"] == "0px", u_m
        assert u_m["chkSize"] == "18x18", u_m
        assert u_m["dropBg"] == "rgba(0, 0, 0, 0)", u_m
        assert u_m["cmpHandleShadow"] == u_m["expectedTightShadow"], u_m
        assert u_m["cmpHandleShadow"] != u_m["floatShadow"], u_m
        assert "0px 2px 8px" in u_m["cmpHandleShadow"], u_m
        assert m_m["rowBtnH"] == 32, m_m
        assert m_m["outBtnHs"] and all(h == 40 for h in m_m["outBtnHs"]), m_m
        assert u_m["noneBtnH"] == 32.0, u_m
        assert u_m["finderBtnH"] == 32.0 and abs(u_m["finderBtnW"] - 89.0) <= 1.0, u_m
        assert m_m["chooseBtnH"] == 38.0 and m_m["chooseBtnHitH"] >= 40.0, m_m
        assert m_m["swapAllBtnH"] == 38.0 and m_m["swapAllBtnHitH"] >= 40.0, m_m
        assert m_m["noneBtnH"] == 32.0 and m_m["noneBtnHitH"] >= 40.0, m_m
        assert report["meta"]["mend-m-full"]["mobShortTaps"] == [], report["meta"]["mend-m-full"]["mobShortTaps"]
        assert abs(m_m["finderBtnW"] - 89.0) <= 1.0 and m_m["finderBtnTop"] > m_m["winkBtnTop"] + 20, m_m
        assert done_m["doneLblSize"] == "16px", done_m
        assert done_m["doneLblWeight"] == "400", done_m
        assert done_m["fogImg"] == pics["473.jpg"], done_m
        assert unk_m["cmpHasOld"] is False and unk_m["cmpHasNew"] is False, unk_m
        assert unk_m["cmpHasDivider"] is False and unk_m["cmpHasSlider"] is False, unk_m
        assert unk_m["cmpHasBeforeAfterText"] is False and unk_m["cmpImgCount"] == 1, unk_m
        assert unk_m["usedText"] == "还不知道是哪一张修的", unk_m
        assert unk_m["noneBtnText"] == "当成新素材", unk_m
        assert unk_m["hasSwapAll"] is False, unk_m
        assert err_m["errCount"] == 1, err_m
        assert undo_u["hasSwapAll"] is False, undo_u
        assert undo_m["hasSwapAll"] is False, undo_m
        assert undo_u["undoBatchText"] == "撤回刚才换上的 5 个", undo_u
        assert undo_m["undoBatchText"] == "撤回刚才换上的 5 个", undo_m
        write_json_atomic(EVIDENCE_DIR / "_metrics.json", report["meta"])

        # Visible geometry + contrast assertions for F17b (sliders, switches, progress bar, thumbs, compare, tools panel)
        for shot_name in ("mend-u-full", "mend-d-full", "mend-m-full"):
            tm = report["meta"][shot_name]["toolsMetrics"]
            assert tm["open"] is False, f"{shot_name} should start collapsed"
            assert tm["summaryH"] >= 52, f"{shot_name} summaryH={tm['summaryH']}"
            assert tm["pairThumbsOk"] is True
            assert tm["todoThumbsOk"] is True
            assert tm["cmpSize"] and tm["cmpSize"]["w"] > 0 and tm["cmpSize"]["h"] > 0

        for shot_name, expect_side_w in (("mend-tools-u", 340), ("mend-tools-d", 340), ("mend-tools-m", None)):
            tm = report["meta"][shot_name]["toolsMetrics"]
            assert tm["open"] is True
            assert tm["titleText"] == "6 个都自动修" and tm["btnText"] == "6 个都自动修"
            assert tm["btnDisabled"] is False and tm["btnH"] >= 38
            assert tm["notesText"] == "", f"unexpected preflight notes on clean state: {tm['notesText']}"
            assert len(tm["amts"]) == 3
            for amt in tm["amts"]:
                assert amt["w"] == 56 and amt["h"] == 32, amt
                assert amt["barW"] == 56 and amt["barH"] == 4, amt
                assert "linear-gradient" in amt["barBg"], amt
            assert tm["amts"][0]["aria"] == "调亮、去灰，强度 62", tm["amts"][0]
            assert len(tm["sws"]) == 4
            for sw in tm["sws"]:
                assert sw["w"] == 42 and sw["h"] == 32, sw
                assert sw["bg"] != tm["panelBg"], sw
            if expect_side_w is not None:
                assert abs(tm["sideW"] - expect_side_w) <= 2, f"{shot_name} sideW={tm['sideW']}"
            else:
                assert tm["sideTop"] >= tm["listBottom"] - 1, f"mobile tools side did not stack below list: {tm}"

        for shot_name in ("mend-running-u", "mend-running-m"):
            jb = report["meta"][shot_name]["toolsMetrics"]["jobBar"]
            panel_bg = report["meta"][shot_name]["toolsMetrics"]["panelBg"]
            assert jb is not None and jb["w"] > 0 and jb["h"] > 0, jb
            assert jb["bg"] != panel_bg, jb
            assert "正在修第 2 个，一共 6 个" in jb["text"], jb
            assert jb["trackW"] > 0 and jb["trackH"] > 0, jb
            assert jb["fillW"] > 0 and jb["fillH"] > 0 and jb["fillBg"] != jb["trackBg"], jb

        for shot_name in ("mend-no-vidstab-u", "mend-no-vidstab-m"):
            tm = report["meta"][shot_name]["toolsMetrics"]
            stab = next(s for s in tm["sws"] if s["id"] == "stabilize")
            assert stab["disabled"] is True
            assert tm["stabNote"] == "这台电脑的 ffmpeg 没有防抖", tm

        for shot_name in ("mend-failed-u", "mend-failed-m"):
            te = report["meta"][shot_name]["toolsMetrics"]["todoErr"]
            panel_bg = report["meta"][shot_name]["toolsMetrics"]["panelBg"]
            assert te is not None and te["w"] > 0 and te["h"] > 0 and te["color"] != panel_bg, te
            assert te["text"] == "这张照片读不开，先没修", te

        for shot_name in ("mend-preflight-u", "mend-preflight-m"):
            tm = report["meta"][shot_name]["toolsMetrics"]
            assert "2 个杜比视界修完会变成普通 HDR" in tm["notesText"], tm
            assert "1 个在「归档盘一号」上，插上再修" in tm["notesText"], tm
            assert tm["notesBottom"] <= tm["btnTop"] + 1, tm
            assert tm["btnDisabled"] is False, tm

        expected_shots = {
            "mend-u-full", "mend-d-full", "mend-m-full", "mend-done-u", "mend-done-m",
            "mend-undo-u", "mend-undo-m",
            "mend-empty-u", "mend-empty-m", "mend-loading-u", "mend-loading-m",
            "mend-unknown-u", "mend-unknown-m", "mend-relink-u", "mend-relink-m",
            "mend-error-u", "mend-error-m", "mend-uploading-u", "mend-uploading-m",
            "mend-broken-u", "mend-broken-m",
            "mend-tools-u", "mend-tools-d", "mend-tools-m",
            "mend-running-u", "mend-running-m",
            "mend-no-vidstab-u", "mend-no-vidstab-m",
            "mend-failed-u", "mend-failed-m",
            "mend-preflight-u", "mend-preflight-m",
        }
        assert expected_shots <= saved, f"missing shots: {expected_shots - saved}"
    finally:
        server.shutdown()
        server.server_close()


def test_returned_frame_endpoint_and_security(tmp_path: Path) -> None:
    server, _app, _mr, _ar, state_dir = _start_live_studio(tmp_path)
    try:
        cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
        base = f"http://127.0.0.1:{server.server_port}"
        frames_dir = state_dir / "returned-frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        receipts_dir = state_dir / "returned"
        receipts_dir.mkdir(parents=True, exist_ok=True)
        good_id = "b" * 32
        jpg_bytes = _sample_jpg_bytes((90, 120, 150), size=(640, 400))
        write_bytes_atomic(frames_dir / f"{good_id}.jpg", jpg_bytes)
        write_json_atomic(receipts_dir / f"{good_id}.json", {"returnId": good_id, "name": "good.jpg"})

        unreg_id = "e" * 32
        write_bytes_atomic(frames_dir / f"{unreg_id}.jpg", jpg_bytes)

        bad_receipt_id = "f" * 32
        write_bytes_atomic(frames_dir / f"{bad_receipt_id}.jpg", jpg_bytes)
        write_json_atomic(receipts_dir / f"{bad_receipt_id}.json", {"returnId": "0" * 32, "name": "mismatch.jpg"})

        link_receipt_id = "a" * 32
        write_bytes_atomic(frames_dir / f"{link_receipt_id}.jpg", jpg_bytes)
        secret_receipt = tmp_path / "secret-receipt.json"
        write_json_atomic(secret_receipt, {"returnId": link_receipt_id, "name": "linked.jpg"})
        (receipts_dir / f"{link_receipt_id}.json").symlink_to(secret_receipt)

        secret = tmp_path / "secret.jpg"
        write_bytes_atomic(secret, b"SECRET")
        link_id = "c" * 32
        (frames_dir / f"{link_id}.jpg").symlink_to(secret)
        write_json_atomic(receipts_dir / f"{link_id}.json", {"returnId": link_id, "name": "link.jpg"})

        def fetch(path: str, with_cookie: bool = True):
            req = urllib.request.Request(base + path)
            if with_cookie:
                req.add_header("Cookie", cookie_pair)
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return resp.status, dict(resp.headers), resp.read()
            except urllib.error.HTTPError as exc:
                return exc.code, dict(exc.headers), exc.read()

        # 1. Valid 32-hex returns 200 image/jpeg with immutable cache header
        st, hdrs, body = fetch(f"/api/footage/returned-frame/{good_id}")
        assert st == 200
        assert hdrs.get("Content-Type", "").startswith("image/jpeg")
        assert "immutable" in hdrs.get("Cache-Control", "")
        assert body == jpg_bytes

        # 2. Missing valid 32-hex returns 404 with Chinese copy
        st, _h, body = fetch(f"/api/footage/returned-frame/{'d' * 32}")
        assert st == 404
        assert "这张读不出来" in body.decode("utf-8")

        # 3. Symlink file is rejected (404)
        st, _h, body = fetch(f"/api/footage/returned-frame/{link_id}")
        assert st == 404
        assert "这张读不出来" in body.decode("utf-8")

        # 3b. Unregistered image without returned/<id>.json is rejected (404)
        st, _h, body = fetch(f"/api/footage/returned-frame/{unreg_id}")
        assert st == 404
        assert "这张读不出来" in body.decode("utf-8")

        # 3c. Mismatched or symlinked receipt is rejected (404)
        st, _h, body = fetch(f"/api/footage/returned-frame/{bad_receipt_id}")
        assert st == 404
        assert "这张读不出来" in body.decode("utf-8")
        st, _h, body = fetch(f"/api/footage/returned-frame/{link_receipt_id}")
        assert st == 404
        assert "这张读不出来" in body.decode("utf-8")

        # 4. Path traversal / invalid ID rejected (400 or 404)
        for bad in ("%2e%2e%2fsecret", "not-hex", "1234", f"{good_id}.jpg"):
            st, _h, _b = fetch(f"/api/footage/returned-frame/{bad}")
            assert st == 400, f"expected 400 for {bad}, got {st}"

        # 5. Unauthenticated request blocked
        st, _h, _b = fetch(f"/api/footage/returned-frame/{good_id}", with_cookie=False)
        assert st in (401, 403), f"expected 401/403 without session, got {st}"

        # 6. Symlinked returned-frames dir is rejected (404)
        real_dir = frames_dir.rename(tmp_path / "real-frames")
        frames_dir.symlink_to(real_dir)
        st, _h, body = fetch(f"/api/footage/returned-frame/{good_id}")
        assert st == 404
        assert "这张读不出来" in body.decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()


REGRESSIONS_JS = r"""
import { createRequire } from 'node:module';
const [modulePath, executable, configJson] = process.argv.slice(2);
const cfg = JSON.parse(configJson);
const require = createRequire(import.meta.url);
const { chromium } = require(modulePath);

const launchOpts = { headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] };
if (executable) launchOpts.executablePath = executable;
const browser = await chromium.launch(launchOpts);
const results = {};
try {
  // Helper to mount fresh page against real index.html
  async function openFresh(handler) {
    const ctx = await browser.newContext({ viewport: { width: 1594, height: 884 }, reducedMotion: 'reduce' });
    const page = await ctx.newPage();
    await page.route('**/index.html', async route => {
      const resp = await route.fetch();
      const html = (await resp.text()).replace(/<script[^>]*src="\/app\.js"[^>]*><\/script>/i, '');
      await route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: html });
    });
    await handler(page);
    await page.goto(cfg.baseUrl + '/index.html', { waitUntil: 'domcontentloaded' });
    await page.evaluate(async () => {
      document.querySelector('.topbar').hidden = true;
      document.querySelector('#review-screen').hidden = true;
      const host = document.querySelector('#desk-page');
      host.hidden = false;
      const { configureDesk, stateBlock, run } = await import('/ui/desk.js');
      configureDesk('reg-csrf', [
        { op: 'footage.mend.show' }, { op: 'footage.returned.apps' },
        { op: 'footage.returned.list' }, { op: 'footage.returned.take' },
        { op: 'footage.mend.match' }, { op: 'footage.mend.swap' },
        { op: 'footage.mend.undo' }, { op: 'footage.show' },
        { op: 'footage.mend.tools' }, { op: 'footage.mend.tools.save' },
        { op: 'footage.mend.autofix.check' }, { op: 'footage.mend.autofix' },
        { op: 'jobs.show' }, { op: 'jobs.stop' },
      ]);
      const mod = await import('/pages/mend.js');
      window.__pollCbs = [];
      await mod.mount({
        root: host, screen: 'mend', projectId: 'wk-1', title: '周末去山里', draft: {},
        signal: new AbortController().signal, stateBlock, go: () => {},
        run: (op, args, opts) => run(op, args, opts),
        showJob: jobId => run('jobs.show', { jobId }),
        stopJob: jobId => run('jobs.stop', { jobId }),
        poll: fn => { window.__pollCbs.push(fn); return () => {}; },
        onDispose: () => {}, catalog: [],
      });
    });
    return { ctx, page };
  }

  // A: Item 14 (missing job cleared + reload) + Item 17 (history error) + Item 8 (todo reason summary)
  {
    let showCount = 0;
    const { ctx, page } = await openFresh(async p => {
      await p.addInitScript(() => {
        sessionStorage.setItem('desk:mend-active-jobs', JSON.stringify([{
          jobId: 'dead-job-1', kind: 'swap', step: '正在换上', done: 0, total: 1, canStop: true, pairIds: ['p1'],
        }]));
      });
      await p.route('**/api/desk/run/*', async route => {
        const u = route.request().url();
        const ok = d => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: d }) });
        if (u.endsWith('/footage.mend.show')) {
          showCount++;
          return ok({
            pairs: [{
              pairId: 'p1', state: 'ready',
              returned: { returnId: '1'.repeat(32), name: 'a.jpg', frame: '', software: 'Wink', action: '调亮' },
              original: { assetId: 'a1', version: 1, title: '山顶 01', fileName: 'a.jpg', frame: '' },
              evidence: ['name'], candidates: [], usedIn: [], usedInUnreadable: [], swapId: null,
            }],
            todo: [
              { assetId: 't1', title: '一', frame: '', why: 'shaky', note: '画面抖' },
              { assetId: 't2', title: '二', frame: '', why: 'toFix', note: '太暗' },
              { assetId: 't3', title: '三', frame: '', why: 'toFix', note: '发灰' },
            ],
            swappedCount: 0, revision: 1,
          });
        }
        if (u.endsWith('/jobs.show')) {
          return route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'job_missing', message: '找不到任务' } }) });
        }
        if (u.endsWith('/footage.show')) {
          return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'index_unreadable', message: '读不到' } }) });
        }
        if (u.endsWith('/footage.returned.apps')) return ok({ wink: true, meitu: true });
        if (u.endsWith('/footage.mend.tools')) return ok({ tools: [], running: null });
        if (u.endsWith('/footage.mend.autofix.check')) return ok({ items: [], needBytes: 0, freeBytes: 10 ** 9 });
        return ok({ items: [] });
      });
    });
    await page.waitForTimeout(350);
    results.deadJob = await page.evaluate(() => ({
      jobBars: document.querySelectorAll('[data-md-job-bar]').length,
      swapDisabled: document.querySelector('[data-md-swap="p1"]')?.disabled,
      historyErr: document.querySelector('[data-md-history-error]')?.textContent?.trim() || '',
      historyRows: document.querySelectorAll('.md-his li').length,
      todoSummary: document.querySelector('[data-design-id="mend-out"] .md-oh .md-pp')?.textContent?.trim() || '',
      badTokens: /\b(undefined|null|NaN)\b/.test(document.body.innerText || ''),
    }));
    results.deadJob.showCount = showCount;
    await ctx.close();
  }

  // B: Item 15 (concurrent match + swap jobs) + Item 16 (incoming failure + retry) + Item 10 (partial undo stop)
  {
    let takeAttempts = 0;
    let showCount = 0;
    let swapState = 'running';
    let matchState = 'running';
    const undoCalls = [];
    const { ctx, page } = await openFresh(async p => {
      await p.route('**/api/desk/run/*', async route => {
        const u = route.request().url();
        const body = JSON.parse(route.request().postData() || '{}');
        const ok = d => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: d }) });
        if (u.endsWith('/footage.mend.show')) {
          showCount++;
          return ok({
            pairs: [
              { pairId: 'p1', state: 'swapped', swapId: 'sw-1', returned: { returnId: '2'.repeat(32), name: 'p1.jpg', frame: '', software: 'Wink' }, original: { assetId: 'a1', title: '图 1', frame: '' }, evidence: ['name'], candidates: [], usedIn: [] },
              { pairId: 'p2', state: 'swapped', swapId: 'sw-2', returned: { returnId: '3'.repeat(32), name: 'p2.jpg', frame: '', software: 'Wink' }, original: { assetId: 'a2', title: '图 2', frame: '' }, evidence: ['name'], candidates: [], usedIn: [] },
              { pairId: 'p3', state: 'swapped', swapId: 'sw-3', returned: { returnId: '4'.repeat(32), name: 'p3.jpg', frame: '', software: 'Wink' }, original: { assetId: 'a3', title: '图 3', frame: '' }, evidence: ['name'], candidates: [], usedIn: [] },
            ],
            todo: [
              { assetId: 't1', title: 'a', frame: '', why: 'toFix', note: '太暗' },
              { assetId: 't2', title: 'b', frame: '', why: 'toFix', note: '发灰' },
              { assetId: 't3', title: 'c', frame: '', why: 'toFix', note: '过曝' },
            ],
            swappedCount: 3, revision: 1,
          });
        }
        if (u.endsWith('/footage.returned.list')) {
          return ok({ items: [{ name: 'airdrop_01.jpg', folder: 'downloads', bytes: 100, mtime: '2026-12-25T10:00:00Z' }] });
        }
        if (u.endsWith('/footage.returned.take')) {
          takeAttempts++;
          if (takeAttempts === 1) {
            return route.fulfill({ status: 403, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'folder_denied', message: '没有权限读取' } }) });
          }
          return ok({ items: [{ returnId: '5'.repeat(32), name: 'airdrop_01.jpg' }] });
        }
        if (u.endsWith('/footage.mend.match')) return ok({ jobId: 'match-job-1' });
        if (u.endsWith('/footage.mend.swap')) return ok({ jobId: 'swap-job-1' });
        if (u.endsWith('/footage.mend.undo')) {
          undoCalls.push(body.swapId);
          return ok({ jobId: 'undo-' + body.swapId });
        }
        if (u.endsWith('/jobs.show')) {
          const jid = body.jobId;
          if (jid === 'match-job-1') return ok({ state: matchState, step: '认图中', progress: { done: 1, total: 1 }, receipt: {} });
          if (jid === 'swap-job-1') return ok({ state: swapState, step: '换上中', progress: { done: 3, total: 3 }, receipt: { swapped: [{ pairId: 'p1', swapId: 'sw-1' }, { pairId: 'p2', swapId: 'sw-2' }, { pairId: 'p3', swapId: 'sw-3' }], skipped: [] } });
          if (jid === 'undo-sw-3') return ok({ state: 'done', step: '已完成', receipt: { stillInUseCount: 0, keptArchive: false } });
          if (jid === 'undo-sw-2') return ok({ state: 'done', step: '已完成', receipt: { stillInUseCount: 1, keptArchive: true, message: '还有 1 件作品在用修好的那份，没有删' } });
          return ok({ state: 'done', receipt: {} });
        }
        if (u.endsWith('/footage.show')) return ok({ asset: {}, history: [] });
        if (u.endsWith('/footage.returned.apps')) return ok({ wink: true, meitu: true });
        if (u.endsWith('/footage.mend.tools')) return ok({ tools: [], running: null });
        if (u.endsWith('/footage.mend.autofix.check')) return ok({ items: [], needBytes: 0, freeBytes: 10 ** 9 });
        return ok({});
      });
    });

    await page.waitForTimeout(250);
    const threeReasonSummary = await page.locator('[data-design-id="mend-out"] .md-oh .md-pp').innerText();

    // Trigger incoming poll -> fails first time with 「airdrop_01.jpg」没收进来 + 再试一次
    await page.evaluate(() => window.__pollCbs[0]());
    await page.waitForSelector('[data-md-uploads] .md-up-err', { timeout: 5000 });
    const incomingErrText = await page.locator('[data-md-uploads] .md-up-err').innerText();

    // Retry incoming -> succeeds and starts match-job-1
    await page.locator('[data-md-retry-upload]').click();
    await page.waitForSelector('[data-md-job-bar="match-job-1"]', { timeout: 5000 });

    // Start swap-job-1 concurrently via page fetch (same flow as clicking swapall)
    await page.evaluate(async () => {
      await fetch('/api/desk/run/footage.mend.swap', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ pairIds: ['p1', 'p2', 'p3'], key: 'k' }) });
    });
    // Actually trigger through session by clicking after injecting active swap job in storage?
    // Better: verify match-job-1 persists and completes independently with showCount bump
    const showBeforeMatchDone = showCount;
    matchState = 'done';
    await page.evaluate(() => window.__pollCbs[1]());
    await page.waitForTimeout(250);
    const showAfterMatchDone = showCount;

    // Now test batch undo stopping at middle item (sw-3 ok, sw-2 blocked -> stops, sw-1 NOT called!)
    await page.evaluate(async () => {
      const { configureDesk } = await import('/ui/desk.js');
      configureDesk('reg-csrf', [
        { op: 'footage.mend.show' }, { op: 'footage.mend.swap' }, { op: 'footage.mend.undo' },
        { op: 'jobs.show' },
      ]);
      // Mark p1 ready briefly? Easier: trigger batch via a ready swap from UI on fresh page below
    });
    results.b = { threeReasonSummary, incomingErrText, takeAttempts, showBeforeMatchDone, showAfterMatchDone, badTokens: await page.evaluate(() => /\b(undefined|null|NaN)\b/.test(document.body.innerText || '')) };
    await ctx.close();
  }

  // C: Concurrent match + swap via real click AND batch undo stopping in middle
  {
    const undoCalls = [];
    let showCount = 0;
    let matchState = 'running';
    let swapState = 'running';
    let swapped = false;
    const { ctx, page } = await openFresh(async p => {
      await p.addInitScript(() => {
        sessionStorage.setItem('desk:mend-active-jobs', JSON.stringify([{
          jobId: 'match-c1', kind: 'match', step: '认图中', done: 0, total: 1, canStop: true, pairIds: [],
        }]));
      });
      await p.route('**/api/desk/run/*', async route => {
        const u = route.request().url();
        const body = JSON.parse(route.request().postData() || '{}');
        const ok = d => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: d }) });
        if (u.endsWith('/footage.mend.show')) {
          showCount++;
          return ok({
            pairs: [
              { pairId: 'p1', state: swapped ? 'swapped' : 'ready', swapId: swapped ? 'sw-1' : null, returned: { returnId: '2'.repeat(32), name: 'p1.jpg', frame: '', software: 'Wink' }, original: { assetId: 'a1', title: '图 1', frame: '' }, evidence: ['name'], candidates: [], usedIn: [] },
              { pairId: 'p2', state: swapped ? 'swapped' : 'ready', swapId: swapped ? 'sw-2' : null, returned: { returnId: '3'.repeat(32), name: 'p2.jpg', frame: '', software: 'Wink' }, original: { assetId: 'a2', title: '图 2', frame: '' }, evidence: ['name'], candidates: [], usedIn: [] },
              { pairId: 'p3', state: swapped ? 'swapped' : 'ready', swapId: swapped ? 'sw-3' : null, returned: { returnId: '4'.repeat(32), name: 'p3.jpg', frame: '', software: 'Wink' }, original: { assetId: 'a3', title: '图 3', frame: '' }, evidence: ['name'], candidates: [], usedIn: [] },
            ],
            todo: [], swappedCount: swapped ? 3 : 0, revision: 1,
          });
        }
        if (u.endsWith('/footage.mend.swap')) return ok({ jobId: 'swap-c1' });
        if (u.endsWith('/footage.mend.undo')) {
          undoCalls.push(body.swapId);
          return ok({ jobId: 'undo-' + body.swapId });
        }
        if (u.endsWith('/jobs.show')) {
          const jid = body.jobId;
          if (jid === 'match-c1') return ok({ state: matchState, step: '认图中', progress: { done: 0, total: 1 }, receipt: {} });
          if (jid === 'swap-c1') return ok({ state: swapState, step: '换上中', progress: { done: 3, total: 3 }, receipt: { swapped: [{ pairId: 'p1', swapId: 'sw-1' }, { pairId: 'p2', swapId: 'sw-2' }, { pairId: 'p3', swapId: 'sw-3' }], skipped: [] } });
          if (jid === 'undo-sw-3') return ok({ state: 'done', receipt: { stillInUseCount: 0, keptArchive: false } });
          if (jid === 'undo-sw-2') return ok({ state: 'done', receipt: { stillInUseCount: 1, keptArchive: true, message: '还有 1 件作品在用修好的那份，没有删' } });
          return ok({ state: 'done', receipt: {} });
        }
        if (u.endsWith('/footage.show')) return ok({ asset: {}, history: [] });
        if (u.endsWith('/footage.returned.apps')) return ok({ wink: true, meitu: true });
        if (u.endsWith('/footage.mend.tools')) return ok({ tools: [], running: null });
        if (u.endsWith('/footage.mend.autofix.check')) return ok({ items: [], needBytes: 0, freeBytes: 10 ** 9 });
        return ok({ items: [] });
      });
    });

    await page.waitForSelector('[data-md-job-bar="match-c1"]', { timeout: 5000 });
    await page.locator('[data-md-swapall]').click();
    await page.waitForSelector('[data-md-job-bar="swap-c1"]', { timeout: 5000 });
    const bothBarsVisible = await page.locator('[data-md-job-bar]').count();

    // Finish match while swap is STILL running -> triggers reload!
    const beforeMatch = showCount;
    matchState = 'done';
    await page.evaluate(() => window.__pollCbs[1]());
    await page.waitForTimeout(200);
    const afterMatch = showCount;
    const swapStillVisible = await page.locator('[data-md-job-bar="swap-c1"]').count();

    // Finish swap -> batch undo button appears with 3
    swapped = true;
    swapState = 'done';
    await page.evaluate(() => window.__pollCbs[1]());
    await page.waitForSelector('[data-md-undo-batch]', { timeout: 5000 });
    const batchText = await page.locator('[data-md-undo-batch]').innerText();

    // Click batch undo -> sw-3 ok, sw-2 kept (stillInUseCount=1) -> note shown on p2 AND continues to sw-1!
    await page.locator('[data-md-undo-batch]').click();
    await page.waitForTimeout(300);
    await page.evaluate(() => window.__pollCbs[1]());
    await page.waitForTimeout(300);
    await page.evaluate(() => window.__pollCbs[1]());
    await page.waitForTimeout(300);
    const p2Note = await page.locator('[data-pair-id="p2"] .md-pair-note').innerText();

    results.c = { bothBarsVisible, beforeMatch, afterMatch, swapStillVisible, batchText, undoCalls, p2Note };
    await ctx.close();
  }

  console.log('REG ' + JSON.stringify(results));
} finally {
  await browser.close();
}
"""


def test_mend_regressions_jobs_incoming_history_and_batch_undo(tmp_path: Path) -> None:
    node, module, executable = _resolve_playwright()
    server, _app, _mr, _ar, _sd = _start_live_studio(tmp_path)
    try:
        cfg = {"baseUrl": f"http://127.0.0.1:{server.server_port}"}
        proc = subprocess.run(
            [node, "--input-type=module", "-", module, executable, json.dumps(cfg, ensure_ascii=False)],
            input=REGRESSIONS_JS,
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=120,
        )
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-2500:]}\nSTDERR:\n{proc.stderr[-2500:]}"
        reg_line = next(line[4:] for line in proc.stdout.splitlines() if line.startswith("REG "))
        rep = json.loads(reg_line)

        # Item 14, 17, 8
        assert rep["deadJob"]["jobBars"] == 0
        assert rep["deadJob"]["swapDisabled"] is False
        assert rep["deadJob"]["showCount"] >= 2
        assert rep["deadJob"]["historyErr"] == "历史记录没读到"
        assert rep["deadJob"]["historyRows"] == 0
        assert "1 个画面抖，2 个太暗或发灰" in rep["deadJob"]["todoSummary"]
        assert rep["deadJob"]["badTokens"] is False

        # Item 16 + 3-reason fallback
        assert "3 个要修" in rep["b"]["threeReasonSummary"]
        assert "「airdrop_01.jpg」没收进来" in rep["b"]["incomingErrText"]
        assert "再试一次" in rep["b"]["incomingErrText"]
        assert rep["b"]["takeAttempts"] == 2
        assert rep["b"]["showAfterMatchDone"] > rep["b"]["showBeforeMatchDone"]
        assert rep["b"]["badTokens"] is False

        # Item 15 + Item 9: partial keep continues batch undo to remaining items
        assert rep["c"]["bothBarsVisible"] == 2
        assert rep["c"]["afterMatch"] > rep["c"]["beforeMatch"]
        assert rep["c"]["swapStillVisible"] == 1
        assert rep["c"]["batchText"] == "撤回刚才换上的 3 个"
        assert rep["c"]["undoCalls"] == ["sw-3", "sw-2", "sw-1"]
        assert "还有 1 件作品在用修好的那份，没有删" in rep["c"]["p2Note"]
    finally:
        server.shutdown()
        server.server_close()


BATCH_UNDO_KEEP_JS = r"""
import { createRequire } from 'node:module';
const [modulePath, executable, configJson] = process.argv.slice(2);
const cfg = JSON.parse(configJson);
const require = createRequire(import.meta.url);
const { chromium } = require(modulePath);

const launchOpts = { headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] };
if (executable) launchOpts.executablePath = executable;
const browser = await chromium.launch(launchOpts);
const errors = [];
try {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const [name, value] = cfg.cookiePair.split('=');
  await ctx.addCookies([{ name, value, url: cfg.baseUrl }]);
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push('pageerror: ' + e.message));
  await page.route('**/index.html', async route => {
    const resp = await route.fetch();
    const html = (await resp.text()).replace(/<script[^>]*src="\/app\.js"[^>]*><\/script>/i, '');
    await route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: html });
  });
  await page.goto(cfg.baseUrl + '/index.html', { waitUntil: 'domcontentloaded' });
  await page.evaluate(async ({ projectId, projectTitle }) => {
    const topbar = document.querySelector('.topbar');
    if (topbar) topbar.hidden = true;
    const rev = document.querySelector('#review-screen');
    if (rev) rev.hidden = true;
    const host = document.querySelector('#desk-page');
    host.hidden = false;
    host.replaceChildren();
    const { configureDesk, stateBlock, run } = await import('/ui/desk.js');
    const boot = await (await fetch('/api/bootstrap', { credentials: 'same-origin' })).json();
    const cat = await (await fetch('/api/desk/catalog', { credentials: 'same-origin' })).json();
    configureDesk(boot.csrfToken, cat.operations || cat.catalog || []);
    const pollTimers = [];
    const disposers = [];
    const mod = await import('/pages/mend.js');
    await mod.mount({
      root: host, screen: 'mend', projectId, title: projectTitle, draft: {}, tab: null,
      signal: new AbortController().signal, stateBlock, go: () => {},
      run: (op, args, opts) => run(op, args, opts),
      showJob: jobId => run('jobs.show', { jobId }),
      stopJob: jobId => run('jobs.stop', { jobId }),
      poll: (fn, ms) => { const t = setInterval(fn, ms); pollTimers.push(t); return () => clearInterval(t); },
      onDispose: fn => disposers.push(fn),
      catalog: cat.operations || [],
    });
    window.__mendDispose = () => {
      while (pollTimers.length) clearInterval(pollTimers.pop());
      while (disposers.length) { try { disposers.pop()(); } catch (err) { console.warn('dispose failed', err); } }
    };
  }, { projectId: cfg.projectId, projectTitle: cfg.projectTitle });

  await page.waitForSelector('[data-design-id="mend-drop"]', { timeout: 10000 });
  await page.locator('[data-md-file-input]').setInputFiles(cfg.uploadPaths);
  await page.waitForFunction(() => document.querySelectorAll('.md-pair[data-pair-state="ready"]').length === 3, { timeout: 30000 });
  await page.locator('[data-md-swapall]').click();
  await page.waitForFunction(() => document.querySelectorAll('.md-pair[data-pair-state="swapped"]').length === 3, { timeout: 30000 });
  await page.waitForSelector('[data-md-undo-batch]', { timeout: 5000 });
  const batchText = await page.locator('[data-md-undo-batch]').innerText();

  // Trigger external edit of middle file inside project 2 via backend hook exposed in test config
  await fetch(cfg.mutateUrl, { method: 'POST' });

  await page.locator('[data-md-undo-batch]').click();
  await page.waitForFunction(
    () => document.querySelectorAll('.md-pair[data-pair-state="ready"]').length === 2
      && document.querySelectorAll('[data-md-undo-batch]').length === 0
      && document.querySelectorAll('[data-md-job-bar]').length === 0,
    { timeout: 30000 }
  );
  await page.waitForTimeout(300);

  const pairNotes = await page.evaluate(() => [...document.querySelectorAll('.md-pair')].map(el => ({
    title: el.querySelector('.md-pr .ty-row-title')?.textContent?.trim() || '',
    state: el.getAttribute('data-pair-state') || '',
    note: el.querySelector('.md-pair-note')?.textContent?.trim() || '',
  })));
  const undoBtnLeft = await page.locator('[data-md-undo-batch]').count();
  await page.evaluate(() => window.__mendDispose?.());
  console.log('KEEP ' + JSON.stringify({ errors, batchText, pairNotes, undoBtnLeft }));
} finally {
  await browser.close();
}
"""


def test_mend_batch_undo_continues_when_middle_kept_in_use(tmp_path: Path) -> None:
    from http.server import BaseHTTPRequestHandler, HTTPServer

    node, module, executable = _resolve_playwright()
    server, app, _media_root, archive_root, state_dir = _start_live_studio(tmp_path)
    mutate_srv = None
    try:
        index_path = state_dir / "asset-library" / ali.INDEX_NAME
        index_path.parent.mkdir(parents=True, exist_ok=True)
        app.asset_index_path = index_path
        ali._write(index_path, ali.empty_index())

        ws1 = tmp_path / "works" / "wk-1"
        ws2 = tmp_path / "works" / "wk-2"
        ws1.mkdir(parents=True, exist_ok=True)
        ws2.mkdir(parents=True, exist_ok=True)
        proj1 = app.store.create_project(title="主作品", local_workspace=str(ws1))
        app.store.create_project(title="别处作品", local_workspace=str(ws2))

        usage1 = []
        usage2 = []
        orig_paths: dict[str, Path] = {}
        orig_shas: dict[str, str] = {}
        repaired_paths: list[Path] = []
        for i in range(3):
            aid = f"asset_keep_{i+1}"
            fname = f"IMG_800{i+1}.jpg"
            orig_p = archive_root / "2026-12" / fname
            _make_distinct_photo(orig_p, 80 + i, exif_dt=f"2026:12:15 12:0{i}:00")
            sha = file_sha256(orig_p)
            orig_paths[aid] = orig_p
            orig_shas[aid] = sha
            copy1 = ws1 / "media" / fname
            copy1.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(orig_p, copy1)
            usage1.append({
                "relPath": f"media/{fname}",
                "assetId": aid,
                "sha256": sha,
                "size": copy1.stat().st_size,
                "ranges": [],
                "receiptIds": ["r1"],
            })
            if i == 1:
                copy2 = ws2 / "media" / fname
                copy2.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(orig_p, copy2)
                usage2.append({
                    "relPath": f"media/{fname}",
                    "assetId": aid,
                    "sha256": sha,
                    "size": copy2.stat().st_size,
                    "ranges": [],
                    "receiptIds": ["r2"],
                })
            _add_asset_to_index(
                index_path,
                asset_id=aid,
                title=f"山野镜头 0{i+1}",
                rel_path=f"2026-12/{fname}",
                disk_path=orig_p,
                location_id="ext-1",
                captured_at=f"2026-12-15T12:0{i}:00Z",
                facts="测试原片",
                tags=[],
            )
            ret_p = tmp_path / "to_upload" / f"IMG_800{i+1}_wink.jpg"
            _retouch_photo(orig_p, ret_p, brightness=1.16, exif_dt=f"2026:12:15 12:0{i}:00", software="Wink")
            repaired_paths.append(ret_p)

        write_json_atomic(ws1 / project_usage.MATERIAL_USAGE_RELPATH, {
            "schema_version": 1, "revision": 1, "updated_at": now_iso(), "items": usage1,
        })
        write_json_atomic(ws2 / project_usage.MATERIAL_USAGE_RELPATH, {
            "schema_version": 1, "revision": 1, "updated_at": now_iso(), "items": usage2,
        })

        middle_ws2_copy = ws2 / "media" / "IMG_8002.jpg"
        edited_bytes = _sample_jpg_bytes((200, 50, 50), size=(640, 400))

        class _MutateHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                write_bytes_atomic(middle_ws2_copy, edited_bytes)
                self.send_response(200)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, format, *args):
                return

        mutate_srv = HTTPServer(("127.0.0.1", 0), _MutateHandler)
        Thread(target=mutate_srv.serve_forever, daemon=True).start()

        cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
        cfg = {
            "baseUrl": f"http://127.0.0.1:{server.server_port}",
            "cookiePair": cookie_pair,
            "projectId": str(proj1["id"]),
            "projectTitle": "主作品",
            "uploadPaths": [str(p) for p in repaired_paths],
            "mutateUrl": f"http://127.0.0.1:{mutate_srv.server_port}/mutate",
        }
        proc = subprocess.run(
            [node, "--input-type=module", "-", module, executable, json.dumps(cfg, ensure_ascii=False)],
            input=BATCH_UNDO_KEEP_JS,
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=150,
        )
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-2500:]}\nSTDERR:\n{proc.stderr[-2500:]}"
        keep_line = next(line[5:] for line in proc.stdout.splitlines() if line.startswith("KEEP "))
        rep = json.loads(keep_line)

        assert rep["errors"] == [], rep["errors"]
        assert rep["batchText"] == "撤回刚才换上的 3 个"
        assert rep["undoBtnLeft"] == 0
        for i in range(3):
            fname = f"IMG_800{i+1}.jpg"
            aid = f"asset_keep_{i+1}"
            assert file_sha256(orig_paths[aid]) == orig_shas[aid], f"original {aid} modified!"
            assert file_sha256(ws1 / "media" / fname) == orig_shas[aid], f"ws1 copy {fname} did not revert!"
        assert middle_ws2_copy.read_bytes() == edited_bytes, "ws2 edited copy should stay untouched"
        middle_rows = [r for r in rep["pairNotes"] if r["title"] == "山野镜头 02"]
        assert len(middle_rows) == 1, rep["pairNotes"]
        assert middle_rows[0]["state"] == "swapped", middle_rows[0]
        assert "还有 1 件作品在用修好的那份，没有删" in middle_rows[0]["note"], middle_rows[0]
        other_rows = [r for r in rep["pairNotes"] if r["title"] != "山野镜头 02"]
        assert len(other_rows) == 2 and all(r["state"] == "ready" and not r["note"] for r in other_rows), other_rows
    finally:
        if mutate_srv is not None:
            mutate_srv.shutdown()
            mutate_srv.server_close()
        server.shutdown()
        server.server_close()


WORKS_UNREADABLE_AND_UNDO_ERR_JS = r"""
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const [pwModule, executablePath, cfgRaw] = process.argv.slice(2);
const cfg = JSON.parse(cfgRaw);
const { chromium } = require(pwModule);

const browser = await chromium.launch({ headless: true, executablePath });
try {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await ctx.newPage();
  await page.route('**/index.html', async route => {
    const resp = await route.fetch();
    const html = (await resp.text()).replace(/<script[^>]*src="\/app\.js"[^>]*><\/script>/i, '');
    await route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: html });
  });
  await page.route('**/api/desk/run/*', async route => {
    const u = route.request().url();
    const ok = d => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: d }) });
    if (u.endsWith('/footage.mend.show')) {
      return ok({
        pairs: [{
          pairId: 'p-undo-err', state: 'swapped', swapId: 'sw-err',
          undoError: '撤回没做完，下次会接着撤',
          returned: { returnId: '5'.repeat(32), name: 'err.jpg', frame: '', software: 'Wink' },
          original: { assetId: 'a-err', title: '撤回失败图', frame: '' },
          evidence: ['name'], candidates: [], usedIn: [],
        }],
        todo: [], swappedCount: 1, revision: 1, worksUnreadable: true,
      });
    }
    if (u.endsWith('/footage.show')) return ok({ asset: {}, history: [] });
    if (u.endsWith('/footage.returned.apps')) return ok({ wink: true, meitu: true });
    if (u.endsWith('/footage.mend.tools')) return ok({ tools: [], running: null });
    if (u.endsWith('/footage.mend.autofix.check')) return ok({ items: [], needBytes: 0, freeBytes: 10 ** 9 });
    return ok({ items: [] });
  });
  await page.goto(cfg.baseUrl + '/index.html', { waitUntil: 'domcontentloaded' });
  await page.evaluate(async () => {
    document.querySelector('.topbar').hidden = true;
    document.querySelector('#review-screen').hidden = true;
    const host = document.querySelector('#desk-page');
    host.hidden = false;
    const { configureDesk, stateBlock, run } = await import('/ui/desk.js');
    configureDesk('u-csrf', [
      { op: 'footage.mend.show' }, { op: 'footage.returned.apps' },
      { op: 'footage.returned.list' }, { op: 'footage.show' },
      { op: 'footage.mend.tools' }, { op: 'footage.mend.tools.save' },
      { op: 'footage.mend.autofix.check' }, { op: 'footage.mend.autofix' },
    ]);
    const mod = await import('/pages/mend.js');
    await mod.mount({
      root: host, screen: 'mend', projectId: 'wk-1', title: '作品一', draft: {},
      signal: new AbortController().signal, stateBlock, go: () => {},
      run: (op, args, opts) => run(op, args, opts),
      showJob: jobId => run('jobs.show', { jobId }),
      stopJob: jobId => run('jobs.stop', { jobId }),
      poll: () => () => {},
      onDispose: () => {}, catalog: [],
    });
  });
  await page.waitForSelector('[data-pair-id="p-undo-err"]', { timeout: 5000 });
  const headSub = await page.locator('[data-design-id="mend-head"] .md-pp').innerText();
  const pairErr = await page.locator('[data-pair-id="p-undo-err"] .md-pair-err').innerText();
  console.log('L33B ' + JSON.stringify({ headSub, pairErr }));
} finally {
  await browser.close();
}
"""


def test_mend_shows_works_unreadable_and_pair_undo_error(tmp_path: Path) -> None:
    node, module, executable = _resolve_playwright()
    server, _app, _mr, _ar, _sd = _start_live_studio(tmp_path)
    try:
        cfg = {"baseUrl": f"http://127.0.0.1:{server.server_port}"}
        proc = subprocess.run(
            [node, "--input-type=module", "-", module, executable, json.dumps(cfg, ensure_ascii=False)],
            input=WORKS_UNREADABLE_AND_UNDO_ERR_JS,
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=120,
        )
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-2500:]}\nSTDERR:\n{proc.stderr[-2500:]}"
        line = next(l[5:] for l in proc.stdout.splitlines() if l.startswith("L33B "))
        rep = json.loads(line)
        assert "作品清单没读到，可能少算了同一组的作品" in rep["headSub"], rep
        assert "撤回没做完，下次会接着撤" in rep["pairErr"], rep
    finally:
        server.shutdown()
        server.server_close()


LOCAL_AUTOFIX_WALKTHROUGH_JS = r"""
import { createRequire } from 'node:module';
const [modulePath, executable, configJson] = process.argv.slice(2);
const cfg = JSON.parse(configJson);
const require = createRequire(import.meta.url);
const { chromium } = require(modulePath);

const errors = [];
const badResponses = [];
const launchOpts = { headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] };
if (executable) launchOpts.executablePath = executable;
const browser = await chromium.launch(launchOpts);
try {
  const ctx = await browser.newContext({ viewport: { width: 1594, height: 884 }, reducedMotion: 'reduce' });
  const [cookieName, cookieValue] = cfg.cookiePair.split('=');
  await ctx.addCookies([{ name: cookieName, value: cookieValue, url: cfg.baseUrl + '/', httpOnly: true, sameSite: 'Lax' }]);
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push('pageerror: ' + e.message));
  page.on('console', msg => { if (msg.type() === 'error') errors.push('console: ' + msg.text()); });
  page.on('response', r => { if (r.status() >= 400) badResponses.push(r.status() + ' ' + r.url()); });

  await page.goto(cfg.baseUrl + '/', { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => !!document.querySelector('#desk-page') && !document.querySelector('#desk-page .desk-skeleton'), { timeout: 15000 }).catch(() => {});
  await page.waitForTimeout(300);
  errors.length = 0;
  badResponses.length = 0;

  await page.evaluate(async (cfg) => {
    localStorage.removeItem('desk:mend-tools-open');
    sessionStorage.removeItem('desk:mend-active-jobs');
    const { configureDesk, run, stateBlock } = await import('/ui/desk.js');
    const boot = await (await fetch('/api/bootstrap', { credentials: 'same-origin' })).json();
    const cat = await (await fetch('/api/desk/catalog', { credentials: 'same-origin' })).json();
    configureDesk(boot.csrfToken, cat.operations || cat.catalog || []);
    const root = document.querySelector('#desk-page');
    root.hidden = false;
    const pollTimers = [];
    const disposers = [];
    let current = null;
    const makeCtx = () => ({
      root, screen: 'mend', projectId: cfg.projectId, title: cfg.projectTitle,
      draft: {}, tab: null, signal: new AbortController().signal, stateBlock,
      go: () => {},
      run: (op, args, opts) => run(op, args, opts),
      showJob: jobId => run('jobs.show', { jobId }),
      stopJob: jobId => run('jobs.stop', { jobId }),
      poll: (fn, ms) => { const t = setInterval(fn, ms); pollTimers.push(t); return () => clearInterval(t); },
      onDispose: fn => disposers.push(fn),
      catalog: cat.operations || [],
    });
    const mod = await import('/pages/mend.js');
    current = await mod.mount(makeCtx());
    window.__mendDispose = () => {
      while (pollTimers.length) clearInterval(pollTimers.pop());
      while (disposers.length) { try { disposers.pop()(); } catch (err) { console.warn('dispose failed', err); } }
      current?.dispose?.();
    };
    window.__mendRemount = async () => {
      window.__mendDispose();
      current = await mod.mount(makeCtx());
    };
  }, cfg);

  // 1. Starts collapsed, then open -> persists
  await page.waitForSelector('[data-design-id="mend-tools"]', { timeout: 10000 });
  const initiallyOpen = await page.locator('[data-design-id="mend-tools"]').evaluate(el => el.open);
  await page.locator('[data-design-id="mend-tools"] > summary').click();
  await page.waitForSelector('[data-design-id="mend-tools"][open]', { timeout: 5000 });

  // 2. Drag brighten slider to ~82% + keyboard ArrowRight -> 83%, verify screen-reader label & geometry
  await page.waitForTimeout(200);
  const { sliderBox, sliderTrackBox } = await page.evaluate(() => {
    const sl = document.querySelector('[data-md-amt="brighten"]');
    const tr = sl?.querySelector('i');
    const r = sl.getBoundingClientRect();
    const trR = tr.getBoundingClientRect();
    return {
      sliderBox: { x: r.x, y: r.y, width: r.width, height: r.height },
      sliderTrackBox: { width: trR.width, height: trR.height },
    };
  });
  await page.mouse.move(sliderBox.x + sliderBox.width * 0.62, sliderBox.y + sliderBox.height / 2);
  await page.mouse.down();
  await page.mouse.move(sliderBox.x + sliderBox.width * 0.82, sliderBox.y + sliderBox.height / 2, { steps: 4 });
  await page.mouse.up();
  await page.waitForTimeout(250);
  const afterDragVal = Number(await page.locator('[data-md-amt="brighten"]').getAttribute('aria-valuenow'));
  await page.locator('[data-md-amt="brighten"]').focus();
  await page.keyboard.press('ArrowRight');
  await page.waitForTimeout(250);
  const afterKeyVal = Number(await page.locator('[data-md-amt="brighten"]').getAttribute('aria-valuenow'));
  const afterKeyAria = await page.locator('[data-md-amt="brighten"]').getAttribute('aria-label');

  // 3. Remount page: panel stays open and brighten keeps saved amount
  await page.evaluate(() => window.__mendRemount());
  await page.waitForSelector('[data-design-id="mend-tools"][open]', { timeout: 10000 });
  const reloadedOpen = await page.locator('[data-design-id="mend-tools"]').evaluate(el => el.open);
  const reloadedVal = Number(await page.locator('[data-md-amt="brighten"]').getAttribute('aria-valuenow'));

  // 4. Uncheck 3rd photo (leave 2 checked), turn off denoise -> heading & button both say "自动修这 2 个"
  const todoChks = page.locator('.md-outl input[type="checkbox"]');
  const initialTodoCount = await todoChks.count();
  await todoChks.nth(2).uncheck();
  await page.waitForTimeout(200);
  await page.locator('[data-md-sw="denoise"]').click();
  await page.waitForTimeout(300);
  const titleBeforeRun = await page.locator('[data-md-autofix-title]').innerText();
  const btnBeforeRun = await page.locator('[data-md-autofix]').innerText();

  // 5. Click "自动修这 2 个" and observe progress bar, then wait for 2 ready pairs
  let sawJobBar = false;
  await page.locator('[data-md-autofix]').click();
  // Try to catch the running job bar right after click
  try {
    await page.waitForSelector('[data-md-job-bar]', { timeout: 5000 });
    const jb = await page.locator('[data-md-job-bar]').evaluate(el => {
      const r = el.getBoundingClientRect();
      const panelBg = getComputedStyle(document.querySelector('.md-pairs')).backgroundColor;
      return { w: r.width, h: r.height, bg: getComputedStyle(el).backgroundColor, panelBg, text: el.innerText.trim() };
    });
    if (jb.w > 0 && jb.h > 0 && jb.bg !== jb.panelBg) sawJobBar = true;
  } catch {
    // Fast ffmpeg photo run may finish within a single poll tick; verify completion below.
  }

  await page.waitForFunction(
    () => document.querySelectorAll('.md-pair[data-pair-state="ready"]').length === 2
      && document.querySelectorAll('[data-md-job-bar]').length === 0,
    { timeout: 60000 }
  );
  await page.waitForTimeout(250);

  const afterAutofix = await page.evaluate(() => {
    const pairs = [...document.querySelectorAll('.md-pair')].map(el => ({
      text: el.innerText.trim(),
      state: el.getAttribute('data-pair-state'),
    }));
    const remainingTodo = document.querySelectorAll('.md-outl li').length;
    const oldImg = document.querySelector('.md-bai .md-old img');
    const newImg = document.querySelector('.md-bai .md-new img');
    return {
      pairs,
      remainingTodo,
      oldSrc: oldImg?.getAttribute('src') || '',
      newSrc: newImg?.getAttribute('src') || '',
      oldW: oldImg?.naturalWidth || 0,
      newW: newImg?.naturalWidth || 0,
    };
  });

  // Drag compare slider and verify before vs after image bytes genuinely differ
  const cmpSlider = page.locator('[data-md-split]');
  await cmpSlider.focus();
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  const splitAfterDrag = Number(await cmpSlider.inputValue());
  const compareBytesDiff = await page.evaluate(async () => {
    const oldSrc = document.querySelector('.md-bai .md-old img')?.getAttribute('src') || '';
    const newSrc = document.querySelector('.md-bai .md-new img')?.getAttribute('src') || '';
    if (!oldSrc || !newSrc) return false;
    const [b1, b2] = await Promise.all([
      fetch(oldSrc, { credentials: 'same-origin' }).then(r => r.arrayBuffer()),
      fetch(newSrc, { credentials: 'same-origin' }).then(r => r.arrayBuffer()),
    ]);
    const u1 = new Uint8Array(b1);
    const u2 = new Uint8Array(b2);
    if (u1.length !== u2.length) return true;
    for (let i = 0; i < u1.length; i++) if (u1[i] !== u2[i]) return true;
    return false;
  });

  // 6. Click "2 个都换上"
  const swapAllText = await page.locator('[data-md-swapall]').innerText();
  await page.locator('[data-md-swapall]').click();
  await page.waitForFunction(
    () => document.querySelectorAll('.md-pair[data-pair-state="swapped"]').length === 2
      && document.querySelectorAll('[data-md-job-bar]').length === 0,
    { timeout: 30000 }
  );

  // Ask Python helper server to record mid-swap disk SHAs before clicking undo (fetch from Node to avoid browser CSP)
  const midShas = await (await fetch(cfg.inspectUrl)).json();

  // 7. Click batch undo ONCE -> both revert to ready
  const undoBatchText = await page.locator('[data-md-undo-batch]').innerText();
  await page.locator('[data-md-undo-batch]').click();
  await page.waitForFunction(
    () => document.querySelectorAll('.md-pair[data-pair-state="swapped"]').length === 0
      && document.querySelectorAll('[data-md-job-bar]').length === 0,
    { timeout: 30000 }
  );

  await page.evaluate(() => window.__mendDispose());
  console.log('AUTOFIX ' + JSON.stringify({
    errors, badResponses, initiallyOpen,
    sliderBox: { w: Math.round(sliderBox.width), h: Math.round(sliderBox.height) },
    sliderTrackBox: { w: Math.round(sliderTrackBox.width), h: Math.round(sliderTrackBox.height) },
    afterDragVal, afterKeyVal, afterKeyAria,
    reloadedOpen, reloadedVal, initialTodoCount,
    titleBeforeRun, btnBeforeRun, sawJobBar,
    afterAutofix, splitAfterDrag, compareBytesDiff,
    swapAllText, midShas, undoBatchText,
  }));
} finally {
  await browser.close();
}
"""


def test_mend_local_autofix_real_ffmpeg_walkthrough(tmp_path: Path) -> None:
    from http.server import BaseHTTPRequestHandler, HTTPServer

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg unavailable in this environment")
    node, module, executable = _resolve_playwright()
    server, app, _media_root, archive_root, state_dir = _start_live_studio(tmp_path)
    inspect_srv = None
    try:
        index_path = state_dir / "asset-library" / ali.INDEX_NAME
        index_path.parent.mkdir(parents=True, exist_ok=True)
        app.asset_index_path = index_path
        ali._write(index_path, ali.empty_index())

        ws = tmp_path / "works" / "wk-local-1"
        ws.mkdir(parents=True, exist_ok=True)
        proj = app.store.create_project(title="山里实拍", local_workspace=str(ws))
        pid = str(proj["id"])

        usage_items = []
        orig_paths: dict[str, Path] = {}
        orig_shas: dict[str, str] = {}
        orig_mtimes: dict[str, int] = {}
        work_copies: dict[str, Path] = {}

        for i in range(3):
            aid = f"asset_loc_{i+1}"
            fname = f"IMG_710{i+1}.jpg"
            orig_p = archive_root / "2026-12" / fname
            _make_distinct_photo(orig_p, 60 + i, exif_dt=f"2026:12:18 09:0{i}:00")
            sha = file_sha256(orig_p)
            orig_paths[aid] = orig_p
            orig_shas[aid] = sha
            orig_mtimes[aid] = orig_p.stat().st_mtime_ns
            copy_p = ws / "media" / fname
            copy_p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(orig_p, copy_p)
            work_copies[aid] = copy_p
            usage_items.append({
                "relPath": f"media/{fname}",
                "assetId": aid,
                "sha256": sha,
                "size": copy_p.stat().st_size,
                "ranges": [],
                "receiptIds": ["r1"],
            })
            _add_asset_to_index(
                index_path,
                asset_id=aid,
                title=f"山路照片 0{i+1}",
                rel_path=f"2026-12/{fname}",
                disk_path=orig_p,
                location_id="ext-1",
                captured_at=f"2026-12-18T09:0{i}:00Z",
                facts="本机修图测试原片",
                tags=[{"category": "quality", "value": "待修", "source": "human"}, {"category": "quality", "value": "太暗", "source": "human"}],
            )

        write_json_atomic(ws / project_usage.MATERIAL_USAGE_RELPATH, {
            "schema_version": 1, "revision": 1, "updated_at": now_iso(), "items": usage_items,
        })

        class _InspectHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                payload = {aid: file_sha256(p) for aid, p in work_copies.items()}
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format, *args):
                return

        inspect_srv = HTTPServer(("127.0.0.1", 0), _InspectHandler)
        Thread(target=inspect_srv.serve_forever, daemon=True).start()

        cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
        cfg = {
            "baseUrl": f"http://127.0.0.1:{server.server_port}",
            "cookiePair": cookie_pair,
            "projectId": pid,
            "projectTitle": "山里实拍",
            "inspectUrl": f"http://127.0.0.1:{inspect_srv.server_port}/shas",
        }
        proc = subprocess.run(
            [node, "--input-type=module", "-", module, executable, json.dumps(cfg, ensure_ascii=False)],
            input=LOCAL_AUTOFIX_WALKTHROUGH_JS,
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=180,
        )
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-2500:]}\nSTDERR:\n{proc.stderr[-2500:]}"
        line = next(l[8:] for l in proc.stdout.splitlines() if l.startswith("AUTOFIX "))
        rep = json.loads(line)

        assert rep["errors"] == [], f"errors: {rep['errors']} | badResponses: {rep['badResponses']}"
        assert rep["badResponses"] == [], rep["badResponses"]
        assert rep["initiallyOpen"] is False
        assert rep["sliderBox"] == {"w": 56, "h": 32}, rep["sliderBox"]
        assert rep["sliderTrackBox"] == {"w": 56, "h": 4}, rep["sliderTrackBox"]
        assert rep["afterDragVal"] > 62, rep["afterDragVal"]
        assert rep["afterKeyVal"] == rep["afterDragVal"] + 1
        assert rep["afterKeyAria"] == f"调亮、去灰，强度 {rep['afterKeyVal']}"
        assert rep["reloadedOpen"] is True
        assert rep["reloadedVal"] == rep["afterKeyVal"]
        assert rep["initialTodoCount"] == 3
        assert rep["titleBeforeRun"] == "自动修这 2 个"
        assert rep["btnBeforeRun"] == "自动修这 2 个"
        assert len(rep["afterAutofix"]["pairs"]) == 2
        for pair_info in rep["afterAutofix"]["pairs"]:
            assert "这台电脑，调亮、变清晰" in pair_info["text"], pair_info
            assert "在这台电脑上修的" in pair_info["text"], pair_info
        assert rep["afterAutofix"]["remainingTodo"] == 1
        assert rep["afterAutofix"]["oldW"] > 0 and rep["afterAutofix"]["newW"] > 0
        assert rep["splitAfterDrag"] == 52
        assert rep["compareBytesDiff"] is True
        assert rep["swapAllText"] == "2 个都换上"
        assert rep["undoBatchText"] == "撤回刚才换上的 2 个"

        # Disk verify: settings persisted
        saved_settings = json.loads((state_dir / "settings" / "local-mend.json").read_text(encoding="utf-8"))
        saved_by_id = {t["id"]: t for t in saved_settings["tools"]}
        assert saved_by_id["brighten"]["amount"] == rep["afterKeyVal"]
        assert saved_by_id["denoise"]["on"] is False

        # Disk verify: after swap, first 2 project copies changed while 3rd stayed original
        assert rep["midShas"]["asset_loc_1"] != orig_shas["asset_loc_1"]
        assert rep["midShas"]["asset_loc_2"] != orig_shas["asset_loc_2"]
        assert rep["midShas"]["asset_loc_3"] == orig_shas["asset_loc_3"]

        # Disk verify: after ONE batch undo click, both project copies reverted to original SHA
        for aid in ("asset_loc_1", "asset_loc_2", "asset_loc_3"):
            assert file_sha256(work_copies[aid]) == orig_shas[aid], f"project copy {aid} did not revert"
            assert file_sha256(orig_paths[aid]) == orig_shas[aid], f"archive original {aid} modified"
            assert orig_paths[aid].stat().st_mtime_ns == orig_mtimes[aid], f"archive original {aid} mtime changed"
    finally:
        if inspect_srv is not None:
            inspect_srv.shutdown()
            inspect_srv.server_close()
        server.shutdown()
        server.server_close()


LOCAL_TOOLS_EDGE_JS = r"""
import { createRequire } from 'node:module';
const [modulePath, executable, configJson] = process.argv.slice(2);
const cfg = JSON.parse(configJson);
const require = createRequire(import.meta.url);
const { chromium } = require(modulePath);

const launchOpts = { headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] };
if (executable) launchOpts.executablePath = executable;
const browser = await chromium.launch(launchOpts);
const out = {};

async function openEdgePage(routeHandler, draft = {}) {
  const ctx = await browser.newContext({ viewport: { width: 1594, height: 884 }, reducedMotion: 'reduce' });
  const page = await ctx.newPage();
  await page.route('**/index.html', async route => {
    const resp = await route.fetch();
    const html = (await resp.text()).replace(/<script[^>]*src="\/app\.js"[^>]*><\/script>/i, '');
    await route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: html });
  });
  await routeHandler(page);
  await page.goto(cfg.baseUrl + '/index.html', { waitUntil: 'domcontentloaded' });
  await page.evaluate(async (draftArg) => {
    localStorage.removeItem('desk:mend-tools-open');
    sessionStorage.removeItem('desk:mend-active-jobs');
    document.querySelector('.topbar').hidden = true;
    document.querySelector('#review-screen').hidden = true;
    const host = document.querySelector('#desk-page');
    host.hidden = false;
    const { configureDesk, stateBlock, run } = await import('/ui/desk.js');
    configureDesk('edge-csrf', [
      { op: 'footage.mend.show' }, { op: 'footage.returned.apps' },
      { op: 'footage.returned.list' }, { op: 'footage.show' },
      { op: 'footage.mend.tools' }, { op: 'footage.mend.tools.save' },
      { op: 'footage.mend.autofix.check' }, { op: 'footage.mend.autofix' },
      { op: 'jobs.show' }, { op: 'jobs.stop' },
    ]);
    const mod = await import('/pages/mend.js');
    window.__pollCbs = [];
    window.__remount = async (d = draftArg) => {
      await mod.mount({
        root: host, screen: 'mend', projectId: 'wk-1', title: '山里作品', draft: d,
        signal: new AbortController().signal, stateBlock, go: () => {},
        run: (op, args, opts) => run(op, args, opts),
        showJob: jobId => run('jobs.show', { jobId }),
        stopJob: jobId => run('jobs.stop', { jobId }),
        poll: fn => { window.__pollCbs.push(fn); return () => {}; },
        onDispose: () => {}, catalog: [],
      });
    };
    await window.__remount(draftArg);
  }, draft);
  return { ctx, page };
}

try {
  // Case 1: Save failure rollback (503) + stale save response ignored + 0 checked / all off FE-07/FE-09
  {
    let saveMode = 'fail503';
    let releaseSlowSave = null;
    let holdCheck = false;
    let releaseHeldCheck = null;
    let dragCheckNotes = [];
    let lastSavedBrighten = null;
    const { ctx, page } = await openEdgePage(async p => {
      await p.route('**/api/desk/run/*', async route => {
        const u = route.request().url();
        const body = JSON.parse(route.request().postData() || '{}');
        const ok = d => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: d }) });
        if (u.endsWith('/footage.mend.show')) {
          return ok({
            pairs: [],
            todo: [
              { assetId: 't1', title: '图 1', frame: '', why: 'toFix', note: '太暗' },
              { assetId: 't2', title: '图 2', frame: '', why: 'toFix', note: '发灰' },
            ],
            swappedCount: 0, revision: 1,
          });
        }
        if (u.endsWith('/footage.mend.tools')) {
          return ok({
            tools: [
              { id: 'brighten', on: true, amount: 62, available: true, why: null },
              { id: 'sharpen', on: true, amount: 50, available: true, why: null },
              { id: 'denoise', on: true, amount: 40, available: true, why: null },
              { id: 'stabilize', on: false, amount: null, available: false, why: '这台电脑的 ffmpeg 没有防抖' },
            ],
            running: null,
          });
        }
        if (u.endsWith('/footage.mend.tools.save')) {
          const savedBrighten = body.tools.find(t => t.id === 'brighten')?.amount ?? null;
          lastSavedBrighten = savedBrighten;
          if (saveMode === 'fail503') {
            return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'settings_unreadable', message: '修复设置读不到，先没有覆盖' } }) });
          }
          if (saveMode === 'race') {
            if (savedBrighten === 63) {
              await new Promise(r => { releaseSlowSave = r; });
            }
            return ok({ tools: body.tools.map(t => ({ ...t, available: t.id !== 'stabilize', why: t.id === 'stabilize' ? '这台电脑的 ffmpeg 没有防抖' : null })), running: null });
          }
          return ok({ tools: body.tools.map(t => ({ ...t, available: t.id !== 'stabilize', why: t.id === 'stabilize' ? '这台电脑的 ffmpeg 没有防抖' : null })), running: null });
        }
        if (u.endsWith('/footage.mend.autofix.check')) {
          if (holdCheck) {
            await new Promise(r => { releaseHeldCheck = r; });
          }
          return ok({ items: body.assetIds.map(id => ({ assetId: id, ok: true, why: null, notes: dragCheckNotes })), needBytes: 100, freeBytes: 10 ** 9 });
        }
        if (u.endsWith('/footage.returned.apps')) return ok({ wink: true, meitu: true });
        return ok({ items: [] });
      });
    });

    await page.locator('[data-design-id="mend-tools"] > summary').click();
    await page.waitForSelector('[data-design-id="mend-tools"][open]');

    // Keyboard ArrowRight on brighten -> 503 -> snaps back to 62 with error
    await page.locator('[data-md-amt="brighten"]').focus();
    await page.keyboard.press('ArrowRight');
    await page.waitForSelector('[data-md-tools-error]', { timeout: 5000 });
    const rolledBackVal = Number(await page.locator('[data-md-amt="brighten"]').getAttribute('aria-valuenow'));
    const rolledBackAria = await page.locator('[data-md-amt="brighten"]').getAttribute('aria-label');
    const saveErrText = await page.locator('[data-md-tools-error]').innerText();

    // Switch rollback on 503
    await page.locator('[data-md-sw="denoise"]').click();
    await page.waitForTimeout(150);
    const denoiseAfterFail = await page.locator('[data-md-sw="denoise"]').getAttribute('aria-checked');

    // Stale save response race: press ArrowRight (63, slow) then ArrowRight again (64, fast), then release slow 63 -> stays 64!
    saveMode = 'race';
    await page.locator('[data-md-amt="brighten"]').focus();
    await page.keyboard.press('ArrowRight');
    await page.waitForTimeout(50);
    await page.keyboard.press('ArrowRight');
    await page.waitForTimeout(150);
    if (releaseSlowSave) releaseSlowSave();
    await page.waitForTimeout(150);
    const afterRaceVal = Number(await page.locator('[data-md-amt="brighten"]').getAttribute('aria-valuenow'));

    // Drag slider while autofix.check response arrives: slider element must stay intact until pointerup,
    // value dragged to 80% must match tools.save payload (76..84), and deferred render runs after release.
    saveMode = 'ok';
    lastSavedBrighten = null;
    holdCheck = true;
    releaseHeldCheck = null;
    dragCheckNotes = ['拖动松手后补画'];
    await page.locator('[data-md-todo="t2"]').uncheck();
    for (let i = 0; i < 40 && !releaseHeldCheck; i++) await page.waitForTimeout(25);
    if (!releaseHeldCheck) throw new Error('expected held autofix.check request');
    const sliderLoc = page.locator('[data-md-amt="brighten"]');
    await sliderLoc.evaluate(el => { window.__dragSliderRef = el; });
    const box = await sliderLoc.boundingBox();
    if (!box) throw new Error('missing brighten slider box');
    await page.mouse.move(box.x + box.width * 0.5, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width * 0.55, box.y + box.height / 2);
    holdCheck = false;
    releaseHeldCheck();
    await page.waitForTimeout(150);
    const sameElementDuringDrag = await page.evaluate(() => document.querySelector('[data-md-amt="brighten"]') === window.__dragSliderRef);
    const notesDuringDrag = await page.evaluate(() => document.querySelector('[data-md-autofix-notes]')?.textContent?.trim() || '');
    await page.mouse.move(box.x + box.width * 0.8, box.y + box.height / 2);
    await page.mouse.up();
    await page.waitForTimeout(200);
    const dragAfterRelease = await page.evaluate(() => ({
      uiVal: Number(document.querySelector('[data-md-amt="brighten"]')?.getAttribute('aria-valuenow')),
      notes: document.querySelector('[data-md-autofix-notes]')?.textContent?.trim() || '',
      rebuilt: document.querySelector('[data-md-amt="brighten"]') !== window.__dragSliderRef,
    }));
    const dragCheck = {
      sameElementDuringDrag,
      notesDuringDrag,
      uiVal: dragAfterRelease.uiVal,
      savedVal: lastSavedBrighten,
      notesAfterRelease: dragAfterRelease.notes,
      rebuiltAfterRelease: dragAfterRelease.rebuilt,
    };
    dragCheckNotes = [];
    await page.locator('[data-md-todo="t2"]').check();
    await page.waitForTimeout(100);

    // Uncheck all -> title & button both "先在上面勾几个", disabled, reason above button
    await page.locator('[data-md-todo="t1"]').uncheck();
    await page.locator('[data-md-todo="t2"]').uncheck();
    await page.waitForTimeout(100);
    const noneState = await page.evaluate(() => ({
      title: document.querySelector('[data-md-autofix-title]')?.textContent?.trim(),
      btn: document.querySelector('[data-md-autofix]')?.textContent?.trim(),
      disabled: document.querySelector('[data-md-autofix]')?.disabled,
      notes: document.querySelector('[data-md-autofix-notes]')?.textContent?.trim() || '',
    }));

    // Re-check t1, turn off all 3 usable switches -> title & button both "先开一样", disabled
    await page.locator('[data-md-todo="t1"]').check();
    await page.locator('[data-md-sw="brighten"]').click();
    await page.waitForTimeout(100);
    await page.locator('[data-md-sw="sharpen"]').click();
    await page.waitForTimeout(100);
    await page.locator('[data-md-sw="denoise"]').click();
    await page.waitForTimeout(150);
    const allOffState = await page.evaluate(() => ({
      title: document.querySelector('[data-md-autofix-title]')?.textContent?.trim(),
      btn: document.querySelector('[data-md-autofix]')?.textContent?.trim(),
      disabled: document.querySelector('[data-md-autofix]')?.disabled,
      notes: document.querySelector('[data-md-autofix-notes]')?.textContent?.trim() || '',
    }));

    out.case1 = { rolledBackVal, rolledBackAria, saveErrText, denoiseAfterFail, afterRaceVal, dragCheck, noneState, allOffState };
    await ctx.close();
  }

  // Case 2: Preflight check merge + allBlocked + noSpace + 503-clickable + stale-check-race + 507 autofix POST error
  {
    let checkScenario = 'merge';
    let releaseSlowCheck = null;
    const { ctx, page } = await openEdgePage(async p => {
      await p.route('**/api/desk/run/*', async route => {
        const u = route.request().url();
        const body = JSON.parse(route.request().postData() || '{}');
        const ok = d => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: d }) });
        if (u.endsWith('/footage.mend.show')) {
          return ok({
            pairs: [],
            todo: [
              { assetId: 'c1', title: '片 1', frame: '', why: 'toFix', note: '太暗' },
              { assetId: 'c2', title: '片 2', frame: '', why: 'toFix', note: '太暗' },
              { assetId: 'c3', title: '片 3', frame: '', why: 'toFix', note: '太暗' },
              { assetId: 'c4', title: '片 4', frame: '', why: 'toFix', note: '太暗' },
            ],
            swappedCount: 0, revision: 1,
          });
        }
        if (u.endsWith('/footage.mend.tools')) {
          return ok({
            tools: [
              { id: 'brighten', on: true, amount: 62, available: true, why: null },
              { id: 'sharpen', on: true, amount: 50, available: true, why: null },
              { id: 'denoise', on: true, amount: 40, available: true, why: null },
              { id: 'stabilize', on: false, amount: null, available: true, why: null },
            ],
            running: null,
          });
        }
        if (u.endsWith('/footage.mend.autofix.check')) {
          if (checkScenario === 'merge') {
            return ok({
              items: [
                { assetId: 'c1', ok: true, why: null, notes: ['杜比视界修完会变成普通 HDR'] },
                { assetId: 'c2', ok: true, why: null, notes: ['杜比视界修完会变成普通 HDR'] },
                { assetId: 'c3', ok: false, why: '在「归档盘一号」上，插上再修', notes: [] },
                { assetId: 'c4', ok: false, why: '这种格式先不在这里修', notes: [] },
              ],
              needBytes: 100 * 1024 ** 2, freeBytes: 5 * 1024 ** 3,
            });
          }
          if (checkScenario === 'allBlocked') {
            return ok({
              items: body.assetIds.map(id => ({ assetId: id, ok: false, why: '这种格式先不在这里修', notes: [] })),
              needBytes: 0, freeBytes: 5 * 1024 ** 3,
            });
          }
          if (checkScenario === 'noSpace') {
            return ok({
              items: body.assetIds.map(id => ({ assetId: id, ok: true, why: null, notes: [] })),
              needBytes: 3 * 1024 ** 3, freeBytes: 1 * 1024 ** 3,
            });
          }
          if (checkScenario === 'check503') {
            return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'space_unreadable', message: '查不到剩余空间，先没动' } }) });
          }
          if (checkScenario === 'race') {
            if (body.assetIds.length === 3) {
              await new Promise(r => { releaseSlowCheck = r; });
              return ok({
                items: body.assetIds.map(id => ({ assetId: id, ok: false, why: '旧请求晚到了', notes: [] })),
                needBytes: 0, freeBytes: 5 * 1024 ** 3,
              });
            }
            return ok({
              items: body.assetIds.map(id => ({ assetId: id, ok: true, why: null, notes: [] })),
              needBytes: 100, freeBytes: 5 * 1024 ** 3,
            });
          }
        }
        if (u.endsWith('/footage.mend.autofix')) {
          return route.fulfill({ status: 507, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'no_space', message: '磁盘空间不够，还差 1.5 GB，一个都没修' } }) });
        }
        if (u.endsWith('/footage.returned.apps')) return ok({ wink: true, meitu: true });
        return ok({ items: [] });
      });
    });

    await page.locator('[data-design-id="mend-tools"] > summary').click();
    await page.waitForSelector('[data-md-autofix-notes]');
    const mergeNotes = await page.locator('[data-md-autofix-notes]').innerText();
    const mergeDisabled = await page.locator('[data-md-autofix]').isDisabled();

    checkScenario = 'allBlocked';
    await page.locator('[data-md-todo="c4"]').uncheck();
    await page.waitForTimeout(150);
    const allBlockedDisabled = await page.locator('[data-md-autofix]').isDisabled();

    checkScenario = 'noSpace';
    await page.locator('[data-md-todo="c4"]').check();
    await page.waitForTimeout(150);
    const noSpaceNotes = await page.locator('[data-md-autofix-notes]').innerText();
    const noSpaceDisabled = await page.locator('[data-md-autofix]').isDisabled();

    checkScenario = 'check503';
    await page.locator('[data-md-todo="c3"]').uncheck();
    await page.waitForTimeout(150);
    const check503Notes = await page.locator('[data-md-autofix-notes]').innerText();
    const check503Disabled = await page.locator('[data-md-autofix]').isDisabled();

    // Clicking button on check503 succeeds in invoking POST, and 507 error shows right above button
    await page.locator('[data-md-autofix]').click();
    await page.waitForTimeout(150);
    const post507Notes = await page.locator('[data-md-autofix-notes]').innerText();

    // Stale check race: trigger slow 3-item check, then immediately uncheck to trigger fast 2-item check, then release slow
    checkScenario = 'race';
    await page.locator('[data-md-todo="c3"]').check();
    await page.waitForTimeout(50);
    await page.locator('[data-md-todo="c3"]').uncheck(); // 3 items -> slow
    await page.waitForTimeout(50);
    await page.locator('[data-md-todo="c2"]').uncheck(); // 2 items -> fast ok
    await page.waitForTimeout(150);
    if (releaseSlowCheck) releaseSlowCheck();
    await page.waitForTimeout(150);
    const afterRaceDisabled = await page.locator('[data-md-autofix]').isDisabled();
    const afterRaceHasStale = (await page.locator('[data-md-autofix-notes]').count()) > 0
      && (await page.locator('[data-md-autofix-notes]').innerText()).includes('旧请求晚到了');

    out.case2 = { mergeNotes, mergeDisabled, allBlockedDisabled, noSpaceNotes, noSpaceDisabled, check503Notes, check503Disabled, post507Notes, afterRaceDisabled, afterRaceHasStale };
    await ctx.close();
  }

  // Case 3: Tools load 503 + retry + running job rejoin + stop + per-item failure
  {
    let toolsAttempts = 0;
    let stopCalledWith = null;
    let jobState = 'running';
    const { ctx, page } = await openEdgePage(async p => {
      await p.route('**/api/desk/run/*', async route => {
        const u = route.request().url();
        const body = JSON.parse(route.request().postData() || '{}');
        const ok = d => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: d }) });
        if (u.endsWith('/footage.mend.show')) {
          return ok({
            pairs: [],
            todo: [
              { assetId: 'r1', title: '素材一', frame: '', why: 'toFix', note: '太暗' },
              { assetId: 'r2', title: '素材二', frame: '', why: 'toFix', note: '发灰' },
            ],
            swappedCount: 0, revision: 1,
          });
        }
        if (u.endsWith('/footage.mend.tools')) {
          toolsAttempts++;
          if (toolsAttempts === 1) {
            return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'settings_unreadable', message: '修复设置已损坏，先没有覆盖' } }) });
          }
          return ok({
            tools: [
              { id: 'brighten', on: true, amount: 62, available: true, why: null },
              { id: 'sharpen', on: true, amount: 50, available: true, why: null },
              { id: 'denoise', on: true, amount: 40, available: true, why: null },
              { id: 'stabilize', on: false, amount: null, available: true, why: null },
            ],
            running: { jobId: 'rejoin-job-1' },
          });
        }
        if (u.endsWith('/jobs.show')) {
          if (jobState === 'running') {
            return ok({ state: 'running', step: '正在修第 2 个，一共 6 个', progress: { done: 1, total: 6, percent: 50 }, canStop: true });
          }
          return ok({
            state: 'stopped', step: '已停下', progress: { done: 1, total: 6 },
            receipt: { done: [], failed: [{ assetId: 'r2', why: '这张照片读不开，先没修' }], stopped: true, stoppedReason: null },
          });
        }
        if (u.endsWith('/jobs.stop')) {
          stopCalledWith = body.jobId;
          jobState = 'stopped';
          return ok({ jobId: body.jobId, state: 'stopping' });
        }
        if (u.endsWith('/footage.mend.autofix.check')) {
          return ok({ items: body.assetIds.map(id => ({ assetId: id, ok: true, why: null, notes: [] })), needBytes: 100, freeBytes: 5 * 1024 ** 3 });
        }
        if (u.endsWith('/footage.returned.apps')) return ok({ wink: true, meitu: true });
        return ok({ items: [] });
      });
    });

    await page.locator('[data-design-id="mend-tools"] > summary').click();
    await page.waitForSelector('[data-md-tools-retry]');
    const loadErrText = await page.locator('[data-md-tools-error]').innerText();
    const disabledOnLoadErr = await page.locator('[data-md-autofix]').isDisabled();

    // Retry tools load -> reconnects to running job!
    await page.locator('[data-md-tools-retry]').click();
    await page.waitForSelector('[data-md-job-bar="rejoin-job-1"]', { timeout: 5000 });
    const rejoinedText = await page.locator('[data-md-job-bar="rejoin-job-1"]').innerText();

    // Click stop -> calls jobs.stop, poll finishes -> r2 shows failure reason under todo item
    await page.locator('[data-md-stop="rejoin-job-1"]').click();
    await page.waitForTimeout(100);
    await page.evaluate(() => { for (const cb of window.__pollCbs) cb(); });
    await page.waitForSelector('[data-md-todo-err="r2"]', { timeout: 5000 });
    const r2Err = await page.locator('[data-md-todo-err="r2"]').innerText();

    out.case3 = { loadErrText, disabledOnLoadErr, rejoinedText, stopCalledWith, r2Err };
    await ctx.close();
  }

  // Case 4: Requirement 11 (loadMissingDraftAssets: non-404 keeps row + "这个没读到", retry clears, 404 removes)
  {
    let draft503Mode = 'fail503';
    const { ctx, page } = await openEdgePage(async p => {
      await p.route('**/api/desk/run/*', async route => {
        const u = route.request().url();
        const body = JSON.parse(route.request().postData() || '{}');
        const ok = d => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: d }) });
        if (u.endsWith('/footage.mend.show')) {
          return ok({
            pairs: [],
            todo: [{ assetId: 'base-1', title: '常规待修', frame: '', why: 'toFix', note: '太暗' }],
            swappedCount: 0, revision: 1,
          });
        }
        if (u.endsWith('/footage.show')) {
          if (body.assetId === 'draft-404') {
            return route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'asset_not_found', message: '找不到' } }) });
          }
          if (body.assetId === 'draft-503') {
            if (draft503Mode === 'fail503') {
              return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'index_unreadable', message: '索引读不到' } }) });
            }
            return ok({
              asset: { asset_id: 'draft-503', title: '山坡晚霞', versions: [{ version: 1, thumbnails: [] }] },
              history: [],
            });
          }
        }
        if (u.endsWith('/footage.mend.tools')) return ok({ tools: [], running: null });
        if (u.endsWith('/footage.returned.apps')) return ok({ wink: true, meitu: true });
        return ok({ items: [] });
      });
    }, { rowIds: ['a-draft-503', 'a-draft-404'] });

    await page.waitForSelector('[data-md-todo-item="draft-503"]', { timeout: 5000 });
    const firstPass = await page.evaluate(() => ({
      has503: Boolean(document.querySelector('[data-md-todo-item="draft-503"]')),
      has404: Boolean(document.querySelector('[data-md-todo-item="draft-404"]')),
      err503: document.querySelector('[data-md-todo-err="draft-503"]')?.textContent?.trim() || '',
    }));

    // Retry succeeds -> title becomes 山坡晚霞 and error clears
    draft503Mode = 'ok';
    await page.evaluate(() => window.__remount({ rowIds: ['a-draft-503', 'a-draft-404'] }));
    await page.waitForFunction(() => (document.querySelector('[data-md-todo-item="draft-503"]')?.innerText || '').includes('山坡晚霞'), { timeout: 5000 });
    const secondPass = await page.evaluate(() => ({
      title: document.querySelector('[data-md-todo-item="draft-503"] .ty-body')?.textContent?.trim() || '',
      errCount: document.querySelectorAll('[data-md-todo-err="draft-503"]').length,
    }));

    out.case4 = { firstPass, secondPass };
    await ctx.close();
  }

  console.log('EDGE ' + JSON.stringify(out));
} finally {
  await browser.close();
}
"""


def test_mend_local_tools_edge_cases_and_draft_read_error(tmp_path: Path) -> None:
    node, module, executable = _resolve_playwright()
    server, _app, _mr, _ar, _sd = _start_live_studio(tmp_path)
    try:
        cfg = {"baseUrl": f"http://127.0.0.1:{server.server_port}"}
        proc = subprocess.run(
            [node, "--input-type=module", "-", module, executable, json.dumps(cfg, ensure_ascii=False)],
            input=LOCAL_TOOLS_EDGE_JS,
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=150,
        )
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-2500:]}\nSTDERR:\n{proc.stderr[-2500:]}"
        line = next(l[5:] for l in proc.stdout.splitlines() if l.startswith("EDGE "))
        rep = json.loads(line)

        c1 = rep["case1"]
        assert c1["rolledBackVal"] == 62
        assert c1["rolledBackAria"] == "调亮、去灰，强度 62"
        assert "修复设置读不到" in c1["saveErrText"]
        assert c1["denoiseAfterFail"] == "true"
        assert c1["afterRaceVal"] == 64
        dc = c1["dragCheck"]
        assert dc["sameElementDuringDrag"] is True, dc
        assert "拖动松手后补画" not in dc["notesDuringDrag"], dc
        assert 76 <= dc["uiVal"] <= 84, dc
        assert dc["savedVal"] == dc["uiVal"], dc
        assert dc["rebuiltAfterRelease"] is True, dc
        assert "拖动松手后补画" in dc["notesAfterRelease"], dc
        assert c1["noneState"]["title"] == "先在上面勾几个"
        assert c1["noneState"]["btn"] == "先在上面勾几个"
        assert c1["noneState"]["disabled"] is True
        assert c1["noneState"]["notes"] != ""
        assert c1["allOffState"]["title"] == "先开一样"
        assert c1["allOffState"]["btn"] == "先开一样"
        assert c1["allOffState"]["disabled"] is True
        assert c1["allOffState"]["notes"] != ""

        c2 = rep["case2"]
        assert "2 个杜比视界修完会变成普通 HDR" in c2["mergeNotes"]
        assert "1 个在「归档盘一号」上，插上再修" in c2["mergeNotes"]
        assert "1 个这种格式先不在这里修" in c2["mergeNotes"]
        assert c2["mergeDisabled"] is False
        assert c2["allBlockedDisabled"] is True
        assert "还差 2.0 GB" in c2["noSpaceNotes"]
        assert c2["noSpaceDisabled"] is True
        assert "没查出能不能修，可以直接试" in c2["check503Notes"]
        assert c2["check503Disabled"] is False
        assert "还差 1.5 GB" in c2["post507Notes"]
        assert c2["afterRaceDisabled"] is False
        assert c2["afterRaceHasStale"] is False

        c3 = rep["case3"]
        assert "修复设置已损坏" in c3["loadErrText"]
        assert c3["disabledOnLoadErr"] is True
        assert "正在修第 2 个，一共 6 个" in c3["rejoinedText"]
        assert c3["stopCalledWith"] == "rejoin-job-1"
        assert c3["r2Err"] == "这张照片读不开，先没修"

        c4 = rep["case4"]
        assert c4["firstPass"]["has503"] is True
        assert c4["firstPass"]["has404"] is False
        assert c4["firstPass"]["err503"] == "这个没读到"
        assert c4["secondPass"]["title"] == "山坡晚霞"
        assert c4["secondPass"]["errCount"] == 0
    finally:
        server.shutdown()
        server.server_close()

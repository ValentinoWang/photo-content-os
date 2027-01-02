"""F32 tests for sorting desk inner page 2 (inbox-put.js): contracts, interactions, and 12 draft-aligned captures."""
from __future__ import annotations

import base64
import io
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from _support import TAP_HEIGHT_JS
from scripts.atomic_write import write_bytes_atomic

ROOT = Path(__file__).resolve().parents[1]
PAGE_JS = ROOT / "studio/static/pages/inbox-put.js"
LEGACY_INBOX_JS = ROOT / "studio/static/pages/inbox.js"


def test_inbox_put_static_contracts_and_css_hygiene():
    assert PAGE_JS.exists(), "missing studio/static/pages/inbox-put.js"
    js = PAGE_JS.read_text(encoding="utf-8")

    # Module exports and shared dependencies
    assert "export function mount(" in js
    assert "from '/ui/sayline.js'" in js
    assert "from '/ui/clipview.js'" not in js

    # Owned design IDs
    for did in (
        "inbox-title-put",
        "inbox-say-put",
        "inbox-told",
        "inbox-album-",
        "inbox-long",
        "inbox-topic",
        "inbox-bar-put",
        "inbox-bar-put-done",
    ):
        assert did in js, f"missing designId {did}"

    # Typography contract primitives
    assert "splitForm:" in js
    # Frontend must NOT assemble filenames locally from sampleParts and must share naming-fields.js
    assert "sampleParts" not in js, "inbox-put.js must get preview name from backend instead of assembling sampleParts"
    assert "footage.desk.preview" in js, "inbox-put.js must request backend preview"
    assert "from '/ui/naming-fields.js'" in js, "inbox-put.js must import shared naming-fields.js"
    for dup_fn in ("function formatIsoDate", "function validateDateInput", "function validateTimeInput", "function validateSeqInput"):
        assert dup_fn not in js, f"duplicate helper left in inbox-put.js: {dup_fn}"
    peek_js = (PAGE_JS.parent / "inbox-peek.js").read_text(encoding="utf-8")
    assert "from '/ui/naming-fields.js'" in peek_js, "inbox-peek.js must import shared naming-fields.js"
    for dup_fn in ("function formatIsoDate", "function validateDateInput", "function validateTimeInput", "function validateSeqInput"):
        assert dup_fn not in peek_js, f"duplicate helper left in inbox-peek.js: {dup_fn}"
    assert "从几号排起" in js and "拍摄日期" in js and "拍摄时间" in js
    assert "YYYY-MM-DD" not in js and "YYYY-MM-DD" not in peek_js
    naming_js = (PAGE_JS.parents[1] / "ui/naming-fields.js").read_text(encoding="utf-8")
    assert "YYYY-MM-DD" not in naming_js and "HH:MM" not in naming_js
    assert "field-label" in (PAGE_JS.parents[1] / "ui/sayline.js").read_text()
    assert "data-typo-role" in js
    assert "sec-title" in js

    # Required copy & 5 states for states-inbox-long
    for phrase in (
        "这张读不出来",
        "两本都没勾，勾上一本才能入库",
        "入库，不改名",
        "整批撤回",
        "去看素材",
        "下一步，看建议删的",
        "AI 正在看懂这条",
        "没有要切的长视频",
        "没看懂在哪切",
        "切好的放不进外接盘",
        "切法还在，制作台重新打开就能切",
    ):
        assert phrase in js, f"missing required copy: {phrase}"

    # Empty slots collapse & dock sticks directly in .inbox-put grid
    assert ".inbox-put>:empty{display:none}" in js
    assert ".inbox-put .dock-slot{display:contents}" in js
    assert ".inbox-put .arow .nm2 b{color:var(--ac-soft)}" in js

    # No fabricated sample defaults left behind (F13b)
    for bad in ("42 分钟", "1 分 52 秒", "素材一号", "lv?.parts || 26", "hint.topicId ?? '0'"):
        assert bad not in js, f"fabricated fallback leaked in inbox-put.js: {bad}"
    assert "AI 正在看懂这条，先别关" not in js
    assert ": '先别关';" in js
    assert "这一批没有长到要切的" in js
    assert "外接盘没插。插上再切，或者先整条归档" in js
    assert "ctx.go?.('library', {tab: 'topics', draft: {topicId}})" in js

    # Legacy inbox.js must remain untouched without data-slot="put"
    legacy = LEGACY_INBOX_JS.read_text(encoding="utf-8")
    assert 'data-slot="put"' not in legacy

    # CSS hygiene: no hardcoded hex/rgb colors, no raw px font-size, no --glass, hover inside @media (hover:hover)
    assert "--glass" not in js
    css = js.split("const STYLES = `", 1)[1].split("`;", 1)[0]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hardcoded hex color in inbox-put CSS"
    assert not re.search(r"\brgba?\(", css), "hardcoded rgb/rgba color in inbox-put CSS"
    assert not re.search(r"font-size:\s*\d", css), "hardcoded font-size in inbox-put CSS"
    without_hover_media = re.sub(r"@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}", "", css)
    assert ":hover" not in without_hover_media, "found :hover outside @media (hover:hover)"

    # Radius nesting: outer 16 = padding 12 + inner 4
    assert "border-radius:16px" in css
    assert "padding:12px 16px 12px 12px" in css
    assert "border-radius:4px" in css


def _make_sample_jpeg(color: tuple[int, int, int], size: tuple[int, int] = (320, 200)) -> str:
    try:
        from PIL import Image, ImageDraw
        img = Image.new("RGB", size, color)
        draw = ImageDraw.Draw(img)
        w, h = size
        draw.rectangle((0, int(h * 0.58), w, h), fill=(max(0, color[0] - 28), max(0, color[1] - 24), max(0, color[2] - 18)))
        draw.ellipse((int(w * 0.65), int(h * 0.14), int(w * 0.85), int(h * 0.14 + w * 0.2)), fill=(min(255, color[0] + 45), min(255, color[1] + 38), min(255, color[2] + 20)))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=82)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AVN//2Q=="


def test_inbox_put_browser_interactions_and_captures():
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

    images_b64 = {
        "road_cover": _make_sample_jpeg((96, 118, 92), (640, 360)),
        "lake_cover": _make_sample_jpeg((70, 108, 126), (640, 360)),
        "road_1": _make_sample_jpeg((112, 124, 88)),
        "road_2": _make_sample_jpeg((84, 112, 120)),
        "road_3": _make_sample_jpeg((120, 122, 126)),
        "road_4": _make_sample_jpeg((136, 114, 84)),
        "rail_1": _make_sample_jpeg((106, 98, 86)),
        "rail_2": _make_sample_jpeg((94, 108, 118)),
        "ppl_1": _make_sample_jpeg((110, 96, 90)),
        "lake_1": _make_sample_jpeg((66, 98, 118)),
        "lake_2": _make_sample_jpeg((78, 116, 100)),
        "lake_3": _make_sample_jpeg((60, 110, 122)),
        "lake_4": _make_sample_jpeg((88, 128, 134)),
        "ppl_2": _make_sample_jpeg((64, 84, 106)),
        "ppl_3": _make_sample_jpeg((82, 92, 108)),
    }

    payload_json = json.dumps({"images": images_b64}, ensure_ascii=False)
    result = subprocess.run(
        [node, "--input-type=module", "-", module, executable, payload_json],
        input=BROWSER_SCRIPT.replace("__TAP_HEIGHT_JS__", TAP_HEIGHT_JS),
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=150,
    )
    assert result.returncode == 0, f"STDOUT:\n{result.stdout[-2000:]}\nSTDERR:\n{result.stderr[-3000:]}"

    out_dir = Path.home() / ".photo-content-os/evidence/pdesk-r7-f32"
    out_dir.mkdir(parents=True, exist_ok=True)
    f44b_dir = Path.home() / ".photo-content-os/evidence/pdesk-solid-f44b"
    f44b_dir.mkdir(parents=True, exist_ok=True)
    saved = set()
    f44b_saved = set()
    put_geom = None
    report = None
    for line in result.stdout.splitlines():
        if line.startswith("PNG "):
            _, name, b64 = line.split(" ", 2)
            write_bytes_atomic(out_dir / f"{name}.png", base64.b64decode(b64), random_temp=True, cleanup="always")
            saved.add(name)
        elif line.startswith("FPNG "):
            _, name, b64 = line.split(" ", 2)
            write_bytes_atomic(f44b_dir / f"{name}.png", base64.b64decode(b64), random_temp=True, cleanup="always")
            f44b_saved.add(name)
        elif line.startswith("PUT_GEOM "):
            put_geom = json.loads(line[9:])
        elif line.startswith("REPORT "):
            report = json.loads(line[7:])

    assert report is not None, "missing REPORT from browser test"
    assert put_geom is not None, "missing PUT_GEOM from browser test"
    assert {"inbox-put-u-full", "inbox-put-d-full", "inbox-put-m-full"}.issubset(f44b_saved), f"missing f44b put shots: {f44b_saved}"
    s1920 = put_geom["d"]["b2Scenes"]
    assert s1920["equalThumbWidths"] is True, f"1920 b2 scene thumbs not equal width: {s1920}"
    assert s1920["bestTagNoWrap"] is True, f"1920 特别好 wrapped: {s1920}"
    assert s1920["restNotClipped"] is True, f"1920 还有 N 个 clipped: {s1920}"
    assert report["errors"] == [], f"console/page errors: {report['errors']}"
    assert report["unexpected404s"] == [], f"unexpected 404s: {report['unexpected404s']}"
    assert report["tyBodySize"] != "", "missing --ty-body-size CSS token"
    assert report["coverWidthsOK"] is True, "cover images must request w=1280"
    assert report["cellWidthsOK"] is True, "cell & told images must request w=320"
    assert report["brokenTextShown"] is True, "404 image must show 这张读不出来"
    assert report["overflow"]["1440"] <= 1, f"1440 overflow: {report['overflow']}"
    assert report["overflow"]["1710"] <= 1, f"1710 overflow: {report['overflow']}"
    assert report["overflow"]["390"] <= 1, f"390 overflow: {report['overflow']}"
    assert report["mobileCols"] == 3, f"390px scene grid must have 3 columns, got {report['mobileCols']}"
    assert report["minMobileBtnHeight"] >= 40, f"mobile btn height < 40: {report['minMobileBtnHeight']}"

    # Gaps match draft .bp gap=14px within +/-4px
    assert abs(report["gaps"]["headToSay"] - 20) <= 4, f"headToSay gap out of range: {report['gaps']}"
    assert abs(report["gaps"]["sayToAlbums"] - 14) <= 4, f"sayToAlbums gap out of range: {report['gaps']}"

    # Sticky dock fully visible at top, middle, and bottom on both 1440x900 and 390x844
    for pos in ("top", "mid", "bottom"):
        pc_box = report["dockPositions"]["pc"][pos]
        assert pc_box["top"] >= 0 and pc_box["bottom"] <= 900, f"PC dock out of view at {pos}: {pc_box}"
        m_box = report["dockPositions"]["mobile"][pos]
        assert m_box["top"] >= 0 and m_box["bottom"] <= 844, f"mobile dock out of view at {pos}: {m_box}"
        assert m_box["bottom"] <= report["mobileNavTop"], f"mobile dock covered by nav at {pos}: {m_box} vs navTop={report['mobileNavTop']}"

    # Sample rename place highlight color matches --ac-soft and differs from .nm2
    assert report["placeHighlight"]["text"] == "山路"
    assert report["placeHighlight"]["color"] != report["placeHighlight"]["parentColor"]
    assert report["placeHighlight"]["color"] == report["placeHighlight"]["acSoft"]

    import sys as _sys
    _sys.__stdout__.write(
        f"\nDOCK_PC={json.dumps(report['dockPositions']['pc'])} "
        f"DOCK_M={json.dumps(report['dockPositions']['mobile'])} "
        f"NAV_TOP={report['mobileNavTop']} "
        f"GAPS={json.dumps(report['gaps'])} "
        f"PLACE={json.dumps(report['placeHighlight'], ensure_ascii=False)} "
        f"PUT_GEOM={json.dumps(put_geom, ensure_ascii=False)}\n"
    )
    _sys.__stdout__.flush()

    required_shots = {
        "inbox-put-pc",
        "inbox-put-m",
        "inbox-put-said-pc",
        "inbox-put-said-m",
        "inbox-apart-pc",
        "inbox-apart-m",
        "inbox-rules-pc",
        "inbox-rules-m",
        "inbox-long-pc",
        "inbox-long-m",
        "inbox-long-yes-pc",
        "inbox-long-in-pc",
    }
    assert required_shots.issubset(saved), f"missing shots: {required_shots - saved}"


BROWSER_SCRIPT = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [module, executable, dataJson] = process.argv.slice(2);
const {images} = JSON.parse(dataJson);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const origin = 'http://127.0.0.1:8765';
const root = process.cwd();
const DRAFT_PICS = process.env.DRAFT_PICS || '';
const DRAFT_PIC_MAP = {
  road_cover: '177.jpg',
  lake_cover: '203.jpg',
  road_1: '177.jpg',
  road_2: '482.jpg',
  road_3: '191.jpg',
  road_4: '484.jpg',
  rail_1: '197.jpg',
  rail_2: '155.jpg',
  ppl_1: '454.jpg',
  lake_1: '203.jpg',
  lake_2: '128.jpg',
  lake_3: '469.jpg',
  lake_4: '124.jpg',
  ppl_2: '447.jpg',
  ppl_3: '473.jpg',
};

const MIME = {
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
};

// Explicit allowlist of intentionally failing routes (never blanket-ignore 404s)
const ALLOWED_404_PATHS = new Set([
  '/api/footage/frame/scan-demo/broken_404',
]);

const requestedFrameUrls = [];
const unexpected404s = [];

function makeInitialDesk() {
  const mkFrame = key => `/api/footage/frame/scan-demo/${key}`;
  return {
    scanId: 'scan-demo',
    planId: 'plan-demo',
    revision: 1,
    cutMode: 'trash',
    lanes: {ask: 'todo', put: 'todo', cut: 'todo'},
    counts: {
      total: 148,
      already: 0,
      ask: 31,
      put: 109,
      cut: 8,
      ready: 109,
      said: 0,
      putDone: 0,
      gone: 0,
      kept: 0,
      works: 2,
      cutBytes: 1288490188,
      cleanCount: 6,
      cleanBytes: 1932735283,
      goneRecentCount: 1,
      unreadable: 0,
      incomplete: false,
    },
    toldGroups: [
      {questionNo: 5, label: '5 月 9 日', summary: '老城区', count: 8, frames: [mkFrame('lake_1'), mkFrame('lake_2'), mkFrame('lake_3')]},
      {questionNo: 6, label: '5 月 11 日', summary: '毕业典礼', count: 6, frames: [mkFrame('road_1'), mkFrame('road_2'), mkFrame('road_3')]},
      {questionNo: 7, label: '5 月 16 日', summary: '水乡', count: 5, frames: [mkFrame('lake_4'), mkFrame('lake_2'), mkFrame('ppl_3')]},
      {questionNo: 8, label: '没日期的', summary: '5 月 16 日', count: 8, frames: [mkFrame('rail_1'), mkFrame('rail_2'), mkFrame('ppl_1')]},
    ],
    albums: [
      {
        id: 'b2', event: '徒步',
        date: '20260515',
        dayLabel: '5 月 15 日',
        place: '山路',
        checked: true,
        toWork: {id: 'w-road', title: '两天一夜 · 进山'},
        toOptions: [
          {id: 'w-road', title: '周末去山里 / 两天一夜 · 进山'},
          {id: 'w-lake', title: '周末去山里 / 湖边骑行 · 第一视角'},
        ],
        count: 66,
        videoCount: 54,
        photoCount: 12,
        bestCount: 7,
        memo: '',
        sampleParts: {date: '20260515', place: '山路', event: '徒步', picture: '山脊背影', number: '02', extension: '.mov'},
        sampleName: '20260515_山路_山脊背影_02.mov',
        archiveDir: '2026 / 20260515_山路',
        coverFrame: mkFrame('road_cover'),
        longVideos: [],
        scenes: [
          {
            key: 'road',
            name: '02 山路',
            count: 45,
            restCount: 41,
            items: [
              {assetId: 'r1', title: '山脊背影 02', what: '山脊背影', fileName: '20260515_山路_山脊背影_02.mov', best: true, ext: 'mov', scene: '02 山路', tags: ['人物', '逆光'], frame: mkFrame('road_1'), clipUrl: ''},
              {assetId: 'r2', title: '山谷和河 02', what: '山谷和河', fileName: '20260515_山路_山谷和河_02.mov', best: true, ext: 'mov', scene: '02 山路', tags: ['空镜'], frame: mkFrame('road_2'), clipUrl: ''},
              {assetId: 'r3', title: '盘山公路 02', what: '盘山公路', fileName: '20260515_山路_盘山公路_02.mov', best: false, ext: 'mov', scene: '02 山路', tags: ['公路'], frame: mkFrame('road_3'), clipUrl: ''},
              {assetId: 'r4', title: '山顶草坡 02', what: '山顶草坡', fileName: '20260515_山路_山顶草坡_02.mov', best: false, ext: 'mov', scene: '02 山路', tags: ['山'], frame: mkFrame('road_4'), clipUrl: ''},
              {assetId: 'r5', title: '松树林 03', what: '松树林', fileName: '20260515_山路_松树林_03.mov', best: false, ext: 'mov', scene: '02 山路', tags: ['树林'], frame: mkFrame('road_1'), clipUrl: ''},
            ],
          },
          {
            key: 'rail',
            name: '04 铁路',
            count: 15,
            restCount: 13,
            items: [
              {assetId: 't1', title: '铁轨 02', what: '铁轨', fileName: '20260515_山路_铁轨_02.mov', best: false, ext: 'mov', scene: '04 铁路', tags: ['铁路'], frame: mkFrame('rail_1'), clipUrl: ''},
              {assetId: 't2', title: '海边铁轨 02', what: '海边铁轨', fileName: '20260515_山路_海边铁轨_02.mov', best: false, ext: 'mov', scene: '04 铁路', tags: ['铁路'], frame: mkFrame('rail_2'), clipUrl: ''},
            ],
          },
          {
            key: 'ppl2',
            name: '人像',
            count: 6,
            restCount: 5,
            items: [
              {assetId: 'p1', title: '拿着相机 01', what: '拿着相机', fileName: '20260515_山路_拿着相机_01.jpg', best: false, ext: 'jpg', scene: '人像', tags: ['人像'], frame: mkFrame('ppl_1'), clipUrl: ''},
            ],
          },
        ],
      },
      {
        id: 'b1',
        date: '20260514',
        dayLabel: '5 月 14 日',
        place: '湖边',
        checked: true,
        toWork: {id: 'w-lake', title: '湖边骑行 · 第一视角'},
        toOptions: [
          {id: 'w-lake', title: '周末去山里 / 湖边骑行 · 第一视角'},
          {id: 'w-road', title: '周末去山里 / 两天一夜 · 进山'},
        ],
        count: 43,
        videoCount: 31,
        photoCount: 12,
        bestCount: 0,
        memo: '推车的是表弟，正脸先别公开',
        sampleName: '20260514_湖边_推车走_02.mov',
        archiveDir: '2026 / 20260514_湖边',
        coverFrame: mkFrame('lake_cover'),
        longVideos: [
          {
            assetId: 'lv1',
            title: '骑车全程 01',
            durationText: '42:16',
            parts: 26,
            mode: 'cut',
            state: 'default',
            blockedReason: null,
            ranges: [],
            frame: mkFrame('lake_1'),
          },
        ],
        scenes: [
          {
            key: 'lake',
            name: '03 湖边',
            count: 35,
            restCount: 31,
            items: [
              {assetId: 'l1', title: '推车走 02', what: '推车走', fileName: '20260514_湖边_推车走_02.mov', best: false, ext: 'mov', scene: '03 湖边', tags: ['湖'], frame: mkFrame('lake_1'), clipUrl: ''},
              {assetId: 'l2', title: '芦苇 02', what: '芦苇', fileName: '20260514_湖边_芦苇_02.mov', best: false, ext: 'mov', scene: '03 湖边', tags: ['湖'], frame: mkFrame('lake_2'), clipUrl: ''},
              {assetId: 'l3', title: '划船 02', what: '划船', fileName: '20260514_湖边_划船_02.mov', best: false, ext: 'mov', scene: '03 湖边', tags: ['船'], frame: mkFrame('lake_3'), clipUrl: ''},
              {assetId: 'l4', title: '小船 02', what: '小船', fileName: '20260514_湖边_小船_02.mov', best: false, ext: 'mov', scene: '03 湖边', tags: ['船'], frame: mkFrame('lake_4'), clipUrl: ''},
            ],
          },
          {
            key: 'ppl1',
            name: '人像',
            count: 8,
            restCount: 6,
            items: [
              {assetId: 'p2', title: '水边留影 01', what: '水边留影', fileName: '20260514_湖边_水边留影_01.jpg', best: false, ext: 'jpg', scene: '人像', tags: ['人像'], frame: mkFrame('ppl_2'), clipUrl: ''},
              {assetId: 'p3', title: '雾里留影 01', what: '雾里留影', fileName: '20260514_湖边_雾里留影_01.jpg', best: false, ext: 'jpg', scene: '人像', tags: ['人像'], frame: mkFrame('ppl_3'), clipUrl: ''},
            ],
          },
        ],
      },
    ],
    topicHint: {topicId: 't0', title: '周末去山里躲两天', count: 4},
  };
}

const errors = [];
try {
  const context = await browser.newContext({reducedMotion: 'reduce', deviceScaleFactor: 1});
  const page = await context.newPage();
  page.on('pageerror', e => errors.push(`pageerror: ${e.message}`));
  page.on('response', resp => {
    if (resp.status() === 404) {
      const pathname = new URL(resp.url()).pathname;
      if (!ALLOWED_404_PATHS.has(pathname)) {
        unexpected404s.push(pathname);
      }
    }
  });
  page.on('console', msg => {
    if (msg.type() === 'error') {
      const txt = msg.text();
      const locUrl = msg.location()?.url || '';
      const isAllowed404 = txt.includes('404') && locUrl && ALLOWED_404_PATHS.has(new URL(locUrl).pathname);
      if (!isAllowed404) errors.push(`console.error: ${txt} (${locUrl})`);
    }
  });
  page.setDefaultTimeout(8000);

  // Serve real index.html (only strip app.js script tag), typography-tokens.css from design/generated, rest from studio/static
  const rawIndexHtml = fs.readFileSync(path.join(root, 'studio/static/index.html'), 'utf-8');
  const shellHtml = rawIndexHtml.replace(/<script\s+type="module"\s+src="\/app\.js"><\/script>\s*/, '');

  await page.route(`${origin}/**`, async route => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    if (p === '/favicon.ico') {
      return route.fulfill({status: 204, body: ''});
    }
    if (p.startsWith('/api/footage/frame/')) {
      requestedFrameUrls.push(p + url.search);
      const key = p.split('/').pop();
      if (key === 'broken_404') {
        return route.fulfill({status: 404, body: 'missing'});
      }
      if (DRAFT_PICS && DRAFT_PIC_MAP[key]) {
        const picPath = path.join(DRAFT_PICS, DRAFT_PIC_MAP[key]);
        if (fs.existsSync(picPath)) {
          return route.fulfill({status: 200, contentType: 'image/jpeg', body: fs.readFileSync(picPath)});
        }
      }
      const b64 = images[key] || images.road_1;
      return route.fulfill({status: 200, contentType: 'image/jpeg', body: Buffer.from(b64, 'base64')});
    }
    if (p === '/') {
      return route.fulfill({
        status: 200,
        contentType: MIME['.html'],
        body: shellHtml,
      });
    }
    const target = p === '/typography-tokens.css'
      ? path.join(root, 'design/generated/typography-tokens.css')
      : path.join(root, 'studio/static', p.replace(/^\//, ''));
    if (!fs.existsSync(target)) {
      return route.fulfill({status: 404, body: 'not found'});
    }
    const ext = path.extname(target);
    return route.fulfill({status: 200, contentType: MIME[ext] || 'application/octet-stream', body: fs.readFileSync(target)});
  });

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(`${origin}/`);

  // Mirror app.js shell activation
  await page.evaluate(() => {
    const topbar = document.querySelector('.topbar');
    const reviewScreen = document.getElementById('review-screen');
    const deskPage = document.getElementById('desk-page');
    if (topbar) topbar.hidden = true;
    if (reviewScreen) reviewScreen.hidden = true;
    deskPage.hidden = false;
    for (const btn of document.querySelectorAll('[data-nav]')) {
      btn.setAttribute('aria-current', btn.dataset.nav === 'inbox' ? 'page' : 'false');
    }
  });

  // Verify typography tokens actually loaded from design/generated/typography-tokens.css
  const tyBodySize = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim());
  assert.ok(tyBodySize, '--ty-body-size must not be empty');

  const mountFresh = async (deskData) => {
    await page.evaluate(async d => {
      window.__handle?.dispose?.();
      window.scrollTo(0, 0);
      const {mount} = await import('/pages/inbox-put.js');
      window.__desk = structuredClone(d);
      window.__calls = [];
      window.__topicClicked = null;
      const host = document.getElementById('desk-page');
      window.__handle = mount({
        root: host,
        desk: window.__desk,
        onTopic: h => { window.__topicClicked = h; },
        onLane: k => { window.__calls.push({op: 'lane', k}); },
        onHub: () => { window.__calls.push({op: 'hub'}); },
        onGo: s => { window.__calls.push({op: 'go', s}); },
        go: (s, p) => { window.__calls.push({op: 'go', s, p}); },
        openPeek: ({assetId}) => { window.__calls.push({op: 'peek', assetId}); return {close: () => {}}; },
        onEditRules: () => { window.__calls.push({op: 'editRules'}); },
        run: async (op, args) => {
          window.__calls.push({op, args: structuredClone(args)});
          if (op === 'footage.desk') return {data: structuredClone(window.__desk)};
          if (op === 'footage.desk.album') {
            const alb = window.__desk.albums.find(a => a.id === args.albumId);
            if (alb) {
              if ('checked' in args) alb.checked = args.checked;
              if ('place' in args) {
                alb.place = args.place;
                alb.sampleName = `${alb.date}_${args.place}_推车走_02.mov`;
                alb.archiveDir = `2026 / ${alb.date}_${args.place}`;
              }
              if ('event' in args) {
                alb.event = args.event;
                alb.missingEvent = !args.event;
                alb.missingEventCount = args.event ? 0 : alb.count;
              }
              if ('memo' in args) alb.memo = args.memo;
              if ('toWork' in args) {
                if (args.toWork === null) alb.toWork = null;
                else if (args.toWork.newTitle) alb.toWork = {id: 'w-new', title: args.toWork.newTitle};
                else {
                  const opt = alb.toOptions.find(o => o.id === args.toWork.id);
                  alb.toWork = {id: args.toWork.id, title: opt ? opt.title.split(' / ').pop() : args.toWork.id};
                }
              }
              if (args.longVideo) {
                const lv = alb.longVideos.find(v => v.assetId === args.longVideo.assetId);
                if (lv) lv.mode = args.longVideo.mode;
              }
            }
            window.__desk.revision += 1;
            return {data: structuredClone(window.__desk)};
          }
          if (op === 'footage.desk.preview') {
            if (window.__previewMode === 'fail') {
              throw new Error('backend preview failed');
            }
            if (window.__previewMode === 'offline') {
              const err = new Error('offline');
              err.state = 'offline';
              throw err;
            }
            if (window.__previewMode === 'abort') {
              const err = new Error('aborted');
              err.name = 'AbortError';
              throw err;
            }
            const alb = window.__desk.albums.find(a => a.id === args.albumId);
            const f = args.fields || {};
            const p = alb?.sampleParts || {date: '20260515', picture: '山脊背影', number: '02', extension: '.mov'};
            const dt = (f.date ? String(f.date).replace(/-/g, '') : p.date);
            const pl = (f.place || '').trim() || '？';
            const ev = (f.event || '').trim() || '？';
            const seqNum = f.seq != null ? String(f.seq).padStart(2, '0') : p.number;
            const seqNotices = f.seq === 2 ? [{assetId: 'r1', message: '02 已经有了，排到 03'}] : [];
            const effSeq = f.seq === 2 ? '03' : seqNum;
            return {data: {name: `${dt}_${pl}_${ev}_${p.picture}_${effSeq}${p.extension}`, names: [], seqNotices}};
          }
          if (op === 'footage.tell' && args.targetRef.endsWith('/b2')) {
            return {data: {fields: [{key: 'b2:place', to: '北山'}]}};
          }
          if (op === 'footage.tell' && args.targetRef.endsWith('/b1')) {
            return {data: {fields: [{key: 'b1:place', to: '湖边'}]}};
          }
          if (op === 'footage.tell') {
            return {
              data: {
                fields: [
                  {key: 'b1.place', label: '湖边那批 · 地点', from: '湖边', to: '东湖'},
                  {key: 'b1.memo', label: '湖边那批 · 备注', from: '推车的是表弟，正脸先别公开', to: '推车的是表弟，正脸先别公开，还有我表妹', memo: true},
                ],
                unheard: [],
                revision: window.__desk.revision,
              },
            };
          }
          if (op === 'footage.tell.apply' && args.targetRef.endsWith('/b2')) {
            return {data: {revision: ++window.__desk.revision}};
          }
          if (op === 'footage.tell.apply') {
            const b1 = window.__desk.albums.find(a => a.id === 'b1');
            for (const f of args.fields) {
              if (f.key === 'b1.place') {
                b1.place = f.to;
                b1.sampleName = `20260514_${f.to}_推车走_02.mov`;
                b1.archiveDir = `2026 / 20260514_${f.to}`;
              }
              if (f.key === 'b1.memo') b1.memo = f.to;
            }
            window.__desk.revision += 1;
            return {data: {applied: args.fields.length, revision: window.__desk.revision, undoToken: 'a'.repeat(32)}};
          }
          if (op === 'footage.tell.undo') {
            const b1 = window.__desk.albums.find(a => a.id === 'b1');
            b1.place = '湖边';
            b1.sampleName = '20260514_湖边_推车走_02.mov';
            b1.archiveDir = '2026 / 20260514_湖边';
            window.__desk.revision += 1;
            return {data: {undone: 2, revision: window.__desk.revision}};
          }
          if (op === 'footage.desk.commit') {
            if (args.action === 'commit') {
              window.__desk.lanes.put = 'done';
              window.__desk.counts.putDone = 109;
              window.__desk.revision += 1;
              return {data: {commitId: 'c-1', archivedCount: 109, notSplit: [], notTaken: [], desk: structuredClone(window.__desk)}};
            }
            if (args.action === 'undo') {
              window.__desk.lanes.put = 'todo';
              window.__desk.counts.putDone = 0;
              window.__desk.revision += 1;
              return {data: {commitId: 'c-1', archivedCount: 0, notSplit: [], notTaken: [], desk: structuredClone(window.__desk)}};
            }
          }
          throw new Error(`unexpected op: ${op}`);
        },
      });
    }, deskData);
    await page.waitForTimeout(200);
  };

  const shot = async (name, fullPage = false) => {
    const buf = await page.screenshot({fullPage, animations: 'disabled'});
    console.log(`PNG ${name} ${buf.toString('base64')}`);
  };
  const checkOverflow = async () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const measureDockAt = async () => {
    const maxScroll = await page.evaluate(() => Math.max(0, document.documentElement.scrollHeight - window.innerHeight));
    const result = {};
    for (const [label, y] of [['top', 0], ['mid', Math.round(maxScroll / 2)], ['bottom', maxScroll]]) {
      await page.evaluate(pos => window.scrollTo(0, pos), y);
      await page.waitForTimeout(50);
      result[label] = await page.evaluate(() => {
        const r = document.querySelector('.inbox-put .dock').getBoundingClientRect();
        return {top: Math.round(r.top), bottom: Math.round(r.bottom)};
      });
    }
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.waitForTimeout(50);
    return result;
  };

  const initialDesk = makeInitialDesk();

  // 1. Default view PC (1440x900): fresh mount
  await page.setViewportSize({width: 1440, height: 900});
  await mountFresh(initialDesk);
  assert.equal(await page.locator('[data-design-id="inbox-told"]').count(), 0, 'inbox-told must be hidden before ask done');
  const overflow1440 = await checkOverflow();

  // Measure gaps (header -> sayline, sayline -> albums)
  const gaps = await page.evaluate(() => {
    const head = document.querySelector('[data-design-id="inbox-title-put"]').getBoundingClientRect();
    const say = document.querySelector('[data-design-id="inbox-say-put"]').getBoundingClientRect();
    const albums = document.querySelector('.inbox-put .albums').getBoundingClientRect();
    return {
      headToSay: Math.round((say.top - head.bottom) * 10) / 10,
      sayToAlbums: Math.round((albums.top - say.bottom) * 10) / 10,
    };
  });

  // Measure cyan place highlight in sample rename line
  const placeHighlight = await page.evaluate(() => {
    const nm2 = document.querySelector('[data-album="b2"] .nm2');
    const b = nm2.querySelector('b[data-archive]');
    const probe = document.createElement('span');
    probe.style.color = 'var(--ac-soft)';
    document.body.append(probe);
    const acSoft = getComputedStyle(probe).color;
    probe.remove();
    return {
      text: b ? b.textContent : '',
      color: b ? getComputedStyle(b).color : '',
      parentColor: getComputedStyle(nm2).color,
      acSoft,
    };
  });

  // Sticky dock check at top, mid, bottom on PC 1440x900
  const dockPC = await measureDockAt();
  await shot('inbox-put-pc');
  await shot('inbox-long-pc');

  // Wide 1710x1050 overflow check
  await page.setViewportSize({width: 1710, height: 1050});
  await page.waitForTimeout(100);
  const overflow1710 = await checkOverflow();

  // Mobile 390x844: fresh mount
  await page.setViewportSize({width: 390, height: 844});
  await mountFresh(initialDesk);
  const overflow390 = await checkOverflow();
  const mobileMetrics = await page.evaluate(() => {
    __TAP_HEIGHT_JS__
    const cells = document.querySelector('.inbox-put .cells');
    const cols = cells ? getComputedStyle(cells).gridTemplateColumns.split(/\s+/).filter(Boolean).length : 0;
    const btns = [...document.querySelectorAll('.inbox-put .lsw button, .inbox-put .dock button, .inbox-put .long .acts button')]
      .filter(b => b.getBoundingClientRect().height > 0);
    const minH = Math.min(...btns.map(tapHeight));
    const nav = document.querySelector('#app > .side');
    const navTop = nav ? Math.round(nav.getBoundingClientRect().top) : 844;
    return {cols, minH, navTop};
  });
  const dockMobile = await measureDockAt();
  await shot('inbox-put-m');
  await shot('inbox-long-m');

  // 2. Verify w=1280 for covers and w=320 for scene cells
  await page.setViewportSize({width: 1440, height: 900});
  await page.waitForTimeout(100);
  const coverWidthsOK = requestedFrameUrls.some(u => u.includes('road_cover') && u.includes('w=1280'))
    && requestedFrameUrls.some(u => u.includes('lake_cover') && u.includes('w=1280'));
  const cellWidthsOK = requestedFrameUrls.some(u => u.includes('road_1') && u.includes('w=320'))
    && requestedFrameUrls.some(u => u.includes('lake_1') && u.includes('w=320'));

  // 3. Test 404 image fallback + inbox-told visibility when ask done
  await mountFresh((() => {
    const d = structuredClone(initialDesk);
    d.lanes.ask = 'done';
    d.albums[0].scenes[0].items[3].frame = '/api/footage/frame/scan-demo/broken_404';
    return d;
  })());
  await page.waitForTimeout(150);
  assert.equal(await page.locator('[data-design-id="inbox-told"]').count(), 1, 'inbox-told must show when ask done');
  const brokenTextShown = await page.locator('.inbox-put .img-err', {hasText: '这张读不出来'}).count() > 0;

  // 4. Scene peek delegates to unified openPeek({assetId})
  await mountFresh(initialDesk);
  await page.locator('[data-album="b2"] [data-peek]').first().click();
  await page.waitForTimeout(80);
  assert.equal(await page.evaluate(() => window.__calls.filter(c => c.op === 'peek').length), 1, 'scene click must delegate to openPeek');
  assert.equal(await page.evaluate(() => Boolean(window.__calls.find(c => c.op === 'peek')?.assetId)), true);

  const missingDesk = {...initialDesk, albums: initialDesk.albums.map(a => ({
    ...a, missingEvent: true, missingEventCount: 3,
    ...(a.id === 'b2' ? {missingPlace: true, missingPlaceCount: 1} : {}),
  }))};
  await mountFresh(missingDesk);
  assert.equal(await page.locator('[data-putin="name"]').isDisabled(), true);
  const b1 = page.locator('[data-album="b1"]');
  const b2 = page.locator('[data-album="b2"]');
  const visibleHint = card => card.locator('.ab > .missing-name-hint:visible');
  for (const [width, height, suffix] of [[1440, 900, 'pc'], [390, 844, 'm']]) {
    await page.setViewportSize({width, height});
    assert.equal(await b1.locator('[data-sepbox]').isHidden(), true);
    assert.equal(await b2.locator('[data-sepbox]').isHidden(), true);
    assert.equal(await visibleHint(b1).innerText(), '还差事件（3 张）');
    assert.equal(await visibleHint(b2).innerText(), '还差地点（1 张）、还差事件（3 张）');
    await shot(`inbox-put-missing-${suffix}`, true);
  }
  await page.setViewportSize({width: 1440, height: 900});
  const partialDesk = {...initialDesk, albums: initialDesk.albums.map(a => a.id === 'b2'
    ? {...a, event: '', missingEvent: true, missingEventCount: 1}
    : {...a, eventMixed: true, event: ''})};
  await mountFresh(partialDesk);
  assert.equal(await page.locator('[data-putin="name"]').isDisabled(), false);
  const dock = page.locator('.inbox-put .dock');
  const dockHint = dock.getByText('有 1 本还差事件，这次先不入库', {exact: true});
  for (const [width, height, suffix] of [[1440, 900, 'pc'], [390, 844, 'm']]) {
    await page.setViewportSize({width, height});
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    const countBox = await dock.locator('[data-putline]').boundingBox();
    const noteBox = await dock.getByText(/不动画质，整批能撤回/).boundingBox();
    const hintBox = await dockHint.boundingBox();
    const lastBox = await page.locator('.inbox-put [data-album]').last().boundingBox();
    const dockBox = await dock.boundingBox();
    assert.ok(Math.abs(countBox.x - hintBox.x) <= 1, `${width}px: dock hint must align with count`);
    assert.ok(noteBox.y + noteBox.height <= hintBox.y + 1, `${width}px: dock hint must be below note`);
    assert.ok(lastBox.y + lastBox.height <= dockBox.y + 1, `${width}px: dock covers the last album`);
    await shot(`inbox-put-partial-${suffix}-bottom`);
    await shot(`inbox-put-partial-${suffix}-full`, true);
  }
  await page.setViewportSize({width: 1440, height: 900});
  assert.equal(await visibleHint(b1).count(), 0);
  assert.equal(await visibleHint(b2).innerText(), '还差事件（1 张）');
  await b1.locator('[data-sep]').click();
  await b1.locator('[data-saytext]').fill('是湖边');
  await b1.locator('[data-saygo]').click();
  assert.equal(await b1.locator('[data-key="event"] input').getAttribute('placeholder'),
    '这本里有几件不同的事，填了就整本改成一样');

  // 5. Uncheck both albums -> disable commit buttons
  await mountFresh(initialDesk);
  await page.locator('[data-album="b2"] [data-albumck]').uncheck();
  await page.locator('[data-album="b1"] [data-albumck]').uncheck();
  await page.waitForTimeout(80);
  assert.equal(await page.locator('[data-putin="name"]').isDisabled(), true);
  assert.equal(await page.locator('[data-putin="keep"]').isDisabled(), true);
  assert.match(await page.locator('[data-putnone]').textContent(), /两本都没勾/);

  // 6. 分开改 (apart) PC & Mobile: fresh mounts + server naming refresh
  await mountFresh(partialDesk);
  await page.locator('[data-album="b2"] [data-sep]').click();
  await page.waitForTimeout(100);
  const split = b2.locator('[data-sepbox]');
  assert.equal(await split.locator('[data-saygo]').isDisabled(), true);
  assert.equal(await split.locator('[data-aiform]').isHidden(), true);
  await split.locator('[data-saytext]').fill('地点是北山');
  await split.locator('[data-saygo]').click();
  assert.equal(await split.locator('[data-key="place"] input').inputValue(), '北山');
  assert.equal(await split.locator('[data-key="date"] input').inputValue(), '2026-05-15');
  const albumDatePh = await split.locator('[data-key="date"] input').getAttribute('placeholder');
  assert.ok(albumDatePh && !albumDatePh.includes('YYYY'), `date placeholder must not contain YYYY, got ${albumDatePh}`);
  assert.equal(await split.locator('[data-key="time"] input').getAttribute('placeholder'), '可以不填');
  assert.equal(await split.locator('[data-key="seq"] input').getAttribute('placeholder'), '不填就按顺序排，这组从 01 起');
  assert.equal(await split.locator('[data-aiyes]').isDisabled(), true);
  assert.ok(await split.getByText('还差事件，补上才能入库').isVisible());
  await page.waitForFunction(() => document.querySelector('[data-album="b2"] [data-sepbox]')?.innerText.includes('20260515_北山_？_山脊背影_02.mov'));
  await split.locator('[data-key="event"] input').fill('登山');
  await page.waitForFunction(() => document.querySelector('[data-album="b2"] [data-sepbox]')?.innerText.includes('20260515_北山_登山_山脊背影_02.mov'));
  // Fill three fields: date, time, seq (and test shift notice + validation)
  await split.locator('[data-key="date"] input').fill('2026-06-01');
  await split.locator('[data-key="time"] input').fill('06:30');
  await split.locator('[data-key="seq"] input').fill('2');
  await page.waitForFunction(() => document.querySelector('[data-album="b2"] [data-sepbox]')?.innerText.includes('20260601_北山_登山_山脊背影_03.mov'));
  assert.ok(await split.getByText('02 已经有了，排到 03').isVisible());
  // Clear three fields back to auto
  await split.locator('[data-key="seq"] input').fill('');
  await split.locator('[data-key="time"] input').fill('');
  await split.locator('[data-key="date"] input').fill('2026-05-15');
  await page.waitForFunction(() => document.querySelector('[data-album="b2"] [data-sepbox]')?.innerText.includes('20260515_北山_登山_山脊背影_02.mov'));
  assert.equal(await split.locator('[data-aiyes]').isEnabled(), true);
  assert.equal(await page.evaluate(() => window.__calls.some(c => c.op === 'footage.tell.apply')), false);
  for (const [width, height, suffix] of [[1440, 900, 'pc'], [390, 844, 'm']]) {
    await page.setViewportSize({width, height});
    assert.ok(await checkOverflow() <= 1);
    await split.evaluate(host => {
      const title = host.querySelector('[data-ainote]');
      const rows = host.querySelector('.airs');
      const choice = rows.querySelector('[data-key="to"] input');
      const preview = host.querySelector('.name-preview');
      const gap = (a, b) => b.getBoundingClientRect().top - a.getBoundingClientRect().bottom;
      if (getComputedStyle(title).color !== getComputedStyle(choice).color ||
          !title.classList.contains('ty-card-title') || gap(title, rows) !== 12)
        throw Error('Unexpected split title style or gap');
      if (!choice.list?.options.length || getComputedStyle(choice).backgroundImage === 'none')
        throw Error('Missing editable dropdown arrow');
      if (gap(rows, preview) !== 12 || gap(preview, preview.nextElementSibling) !== 12 ||
          getComputedStyle(preview).backgroundColor === 'rgba(0, 0, 0, 0)' ||
          Number(getComputedStyle(preview.lastElementChild).fontWeight) < 500)
        throw Error('Unexpected name preview spacing or emphasis');
    });
    await split.evaluate(host => {
      const count = document.querySelector('.inbox-put [data-putline]');
      const form = host.querySelector('[data-aiform]');
      const center = node => {
        const box = node.getBoundingClientRect();
        return box.y + box.height / 2;
      };
      window.scrollBy(0, center(form) - center(count));
    });
    await page.waitForTimeout(50);
    assert.ok(await split.evaluate(host => {
      const count = document.querySelector('.inbox-put [data-putline]').getBoundingClientRect();
      const form = host.querySelector('[data-aiform]').getBoundingClientRect();
      const x = Math.max(count.left, form.left) + 4;
      const y = count.top + count.height / 2;
      return x < Math.min(count.right, form.right) && y > form.top && y < form.bottom &&
        !!document.elementFromPoint(x, y)?.closest('.dock');
    }), `${width}px: dock must win over the expanded album`);
    await shot(`inbox-apart-${suffix}-overlap`);
    await page.evaluate(() => window.scrollTo(0, 0));
    await shot(`inbox-apart-${suffix}`, true);
    if (width === 390) {
      const halfGeom = await split.evaluate(host => {
        const dRow = host.querySelector('[data-key="date"]');
        const tRow = host.querySelector('[data-key="time"]');
        const dRect = dRow.getBoundingClientRect();
        const tRect = tRow.getBoundingClientRect();
        return {
          topDiff: Math.abs(dRect.top - tRect.top),
          widthDiff: Math.abs(dRect.width - tRect.width),
          dOverflow: dRow.scrollWidth - dRow.clientWidth,
          tOverflow: tRow.scrollWidth - tRow.clientWidth,
          dPlaceholder: dRow.querySelector('input').getAttribute('placeholder') || '',
        };
      });
      assert.ok(halfGeom.topDiff <= 1, `390px album date/time top diff > 1px: ${JSON.stringify(halfGeom)}`);
      assert.ok(halfGeom.widthDiff <= 1, `390px album date/time width diff > 1px: ${JSON.stringify(halfGeom)}`);
      assert.ok(halfGeom.dOverflow <= 1 && halfGeom.tOverflow <= 1, `390px album date/time overflow: ${JSON.stringify(halfGeom)}`);
      assert.ok(halfGeom.dPlaceholder && !halfGeom.dPlaceholder.includes('YYYY'), `390px album date placeholder must not contain YYYY: ${halfGeom.dPlaceholder}`);

      const dateInput = split.locator('[data-key="date"] input');
      await dateInput.fill('2026/05/15');
      const errCheck = await split.evaluate(host => {
        const dRow = host.querySelector('[data-key="date"]');
        const input = dRow.querySelector('input');
        const note = dRow.querySelector('.airn');
        const desc = note.querySelector('[data-air-desc]');
        const inputRect = input.getBoundingClientRect();
        const noteRect = note.getBoundingClientRect();
        const rowRect = dRow.getBoundingClientRect();
        const cs = getComputedStyle(note);
        return {
          hidden: note.hidden,
          text: desc.textContent.trim(),
          noteTop: noteRect.top,
          inputBottom: inputRect.bottom,
          noteWidth: noteRect.width,
          noteHeight: noteRect.height,
          clippedX: note.scrollWidth > note.clientWidth + 1,
          clippedY: note.scrollHeight > note.clientHeight + 1,
          textOverflow: cs.textOverflow,
          insideRow: noteRect.right <= rowRect.right + 1,
        };
      });
      assert.equal(errCheck.hidden, false, `390px album date error must be visible: ${JSON.stringify(errCheck)}`);
      assert.equal(errCheck.text, '写成 2026-05-15 这样');
      assert.ok(errCheck.noteTop >= errCheck.inputBottom - 1, `390px album date error must sit below input: ${JSON.stringify(errCheck)}`);
      assert.ok(errCheck.noteWidth > 0 && errCheck.noteHeight > 0 && !errCheck.clippedX && !errCheck.clippedY && errCheck.insideRow && errCheck.textOverflow !== 'ellipsis',
        `390px album date error must not be truncated: ${JSON.stringify(errCheck)}`);
      await dateInput.fill('2026-05-15');
      assert.equal(await split.locator('[data-aiyes]').isEnabled(), true);
    }
  }
  await split.locator('[data-aiyes]').click();
  await page.waitForFunction(() => window.__calls.some(c => c.op === 'footage.desk.commit'));
  const saved = await page.evaluate(() => window.__calls.filter(c => c.op.startsWith('footage.') && c.op !== 'footage.desk.preview'));
  assert.deepEqual(saved.map(c => c.op), ['footage.tell', 'footage.tell.apply', 'footage.desk.commit']);
  assert.ok(await page.evaluate(() => window.__calls.some(c => c.op === 'footage.desk.preview')));
  assert.equal(saved[0].args.allowModel, true);
  assert.equal(saved[2].args.albumId, 'b2');
  assert.ok(saved[1].args.fields.some(f => f.key === 'b2:event' && f.to === '登山'));
  assert.ok(saved[1].args.fields.some(f => f.key === 'b2:place' && f.to === '北山'));

  // 6b. Debounce (8 fast chars <= 2 preview calls), timer cleared on collapse, preview error vs abort vs offline
  await mountFresh(partialDesk);
  await page.evaluate(() => { window.__previewMode = null; });
  await page.locator('[data-album="b2"] [data-sep]').click();
  const split2 = b2.locator('[data-sepbox]');
  await split2.locator('[data-saytext]').fill('地点是北山');
  await split2.locator('[data-saygo]').click();
  await page.waitForFunction(() => document.querySelector('[data-album="b2"] [data-sepbox]')?.innerText.includes('20260515_北山_？_山脊背影_02.mov'));
  const beforeTypeCount = await page.evaluate(() => window.__calls.filter(c => c.op === 'footage.desk.preview').length);
  const eventInput2 = split2.locator('[data-key="event"] input');
  await eventInput2.click();
  for (const ch of '一二三四五六七八') {
    await page.keyboard.type(ch, {delay: 15});
  }
  await page.waitForTimeout(350);
  const afterTypeCount = await page.evaluate(() => window.__calls.filter(c => c.op === 'footage.desk.preview').length);
  assert.ok(afterTypeCount - beforeTypeCount >= 1 && afterTypeCount - beforeTypeCount <= 2,
    `expected <= 2 debounced preview calls for 8 chars, got ${afterTypeCount - beforeTypeCount}`);
  assert.ok((await split2.innerText()).includes('20260515_北山_一二三四五六七八_山脊背影_02.mov'));

  // Preview failure shows honest error message instead of stale sampleName, and does NOT block save
  await page.evaluate(() => { window.__previewMode = 'fail'; });
  await eventInput2.fill('改失败测试');
  await page.waitForTimeout(350);
  const failPreviewText = await split2.locator('.name-preview').innerText();
  assert.ok(failPreviewText.includes('名字没算出来，再改一下试试'), `expected preview error, got ${failPreviewText}`);
  assert.ok(!failPreviewText.includes('20260515_山路_山脊背影_02.mov'), 'must not silently show stale sampleName on failure');
  assert.equal(await split2.locator('[data-aiyes]').isEnabled(), true, 'preview error must not block saving');

  // Recover on next edit, then verify AbortError does NOT show failure text
  await page.evaluate(() => { window.__previewMode = null; });
  await eventInput2.fill('登山');
  await page.waitForTimeout(350);
  assert.ok((await split2.locator('.name-preview').innerText()).includes('20260515_北山_登山_山脊背影_02.mov'));
  await page.evaluate(() => { window.__previewMode = 'abort'; });
  await eventInput2.fill('取消不算错');
  await page.waitForTimeout(350);
  assert.ok(!(await split2.locator('.name-preview').innerText()).includes('名字没算出来，再改一下试试'),
    'aborted preview request must not be treated as error');

  // Collapsing clears pending debounce timer so no extra preview fires
  await page.evaluate(() => { window.__previewMode = null; });
  const beforeCollapseCount = await page.evaluate(() => window.__calls.filter(c => c.op === 'footage.desk.preview').length);
  await eventInput2.fill('收起前未发');
  await b2.locator('[data-sep]').click();
  await page.waitForTimeout(350);
  const afterCollapseCount = await page.evaluate(() => window.__calls.filter(c => c.op === 'footage.desk.preview').length);
  assert.equal(afterCollapseCount, beforeCollapseCount, 'collapsing editor must cancel pending preview timer');

  // Offline keeps existing fallback behavior (sampleName, not preview error text)
  await mountFresh(partialDesk);
  await page.evaluate(() => { window.__previewMode = 'offline'; });
  await page.locator('[data-album="b2"] [data-sep]').click();
  const splitOff = b2.locator('[data-sepbox]');
  await splitOff.locator('[data-saytext]').fill('地点是北山');
  await splitOff.locator('[data-saygo]').click();
  await page.waitForFunction(() => document.querySelector('[data-album="b2"] [data-sepbox] .name-preview')?.innerText.includes('20260515_山路_山脊背影_02.mov'));
  assert.ok(!(await splitOff.locator('.name-preview').innerText()).includes('名字没算出来，再改一下试试'),
    'offline preview must keep existing sampleName behavior');
  await page.evaluate(() => { window.__previewMode = null; });

  // 7. 起名规则 (rules) PC & Mobile: fresh mounts
  await page.setViewportSize({width: 1440, height: 900});
  await mountFresh(initialDesk);
  await page.locator('[data-album="b2"] .rulem summary').click();
  await page.waitForTimeout(100);
  await shot('inbox-rules-pc');

  await page.setViewportSize({width: 390, height: 844});
  await mountFresh(initialDesk);
  await page.locator('[data-album="b2"] .rulem summary').click();
  await page.waitForTimeout(100);
  await shot('inbox-rules-m');

  // 8. 说一句 (sayline) locks dock PC & Mobile, then apply unlocks dock, undo restores
  await page.setViewportSize({width: 1440, height: 900});
  await mountFresh(initialDesk);
  await page.locator('[data-sayline="put"] [data-saytext]').fill('湖边那批在东湖拍的，还有我表妹');
  await page.locator('[data-sayline="put"] [data-saygo]').click();
  await page.waitForTimeout(150);
  assert.equal(await page.locator('[data-putin="name"]').isDisabled(), true, 'sayline form must lock dock');
  assert.match(await page.locator('.dock [data-sayline-wait]').textContent(), /先确认上面这 2 处/);
  await shot('inbox-put-said-pc');
  await page.locator('[data-sayline="put"] [data-aiyes]').click();
  await page.waitForTimeout(200);
  assert.equal(await page.locator('[data-putin="name"]').isDisabled(), false, 'dock must unlock after apply');
  assert.match(await page.locator('[data-album="b1"] .nm2').textContent(), /东湖/);
  await page.locator('[data-sayline="put"] [data-sayback]').click();
  await page.waitForTimeout(150);

  await page.setViewportSize({width: 390, height: 844});
  await mountFresh(initialDesk);
  await page.locator('[data-sayline="put"] [data-saytext]').fill('湖边那批在东湖拍的，还有我表妹');
  await page.locator('[data-sayline="put"] [data-saygo]').click();
  await page.waitForTimeout(150);
  await shot('inbox-put-said-m');

  // 9. inbox-long: fresh mount (sayline box must be empty!), 不切 -> 撤回, 确认切开 -> inbox-long-yes-pc
  await page.setViewportSize({width: 1440, height: 900});
  await mountFresh(initialDesk);
  assert.equal(await page.locator('[data-sayline="put"] [data-saytext]').inputValue(), '', 'sayline must be empty on fresh mount');
  await page.locator('[data-cutskip]').click();
  await page.waitForTimeout(100);
  assert.match(await page.locator('[data-design-id="inbox-long"] [data-longtitle]').textContent(), /不切了/);
  await page.locator('[data-cutundo]').click();
  await page.waitForTimeout(100);
  await page.locator('[data-cutgo]').click();
  await page.waitForTimeout(100);
  assert.match(await page.locator('[data-design-id="inbox-long"] [data-longnote]').textContent(), /点「入库」时一起切/);
  await shot('inbox-long-yes-pc');

  // 10. Test 5 states of inbox-long (error does NOT block commit!)
  for (const [st, expected] of [
    ['loading', 'AI 正在看懂这条'],
    ['empty', '没有要切的长视频'],
    ['error', '没看懂在哪切'],
    ['denied', '切好的放不进外接盘'],
    ['offline', '切法还在，制作台重新打开就能切'],
  ]) {
    await page.evaluate(s => window.__handle.setLongState('b1', 'lv1', s), st);
    await page.waitForTimeout(60);
    assert.match(await page.locator('[data-design-id="inbox-long"]').textContent(), new RegExp(expected));
    if (st === 'error' || st === 'denied') {
      assert.equal(await page.locator('[data-putin="name"]').isDisabled(), false, `${st} on long video must not block commit`);
    }
  }
  await page.evaluate(() => window.__handle.setLongState('b1', 'lv1', null));

  // 10b. Long-video loading card: without durationText repeats title only once; with durationText keeps original copy.
  await mountFresh((() => {
    const d = structuredClone(initialDesk);
    d.albums[1].longVideos[0].durationText = '';
    return d;
  })());
  await page.evaluate(() => window.__handle.setLongState('b1', 'lv1', 'loading'));
  await page.waitForTimeout(60);
  {
    const cardTxt = await page.locator('[data-design-id="inbox-long"]').textContent();
    const hits = cardTxt.split('AI 正在看懂这条').length - 1;
    assert.equal(hits, 1, `expected title exactly once without duration, got ${hits}: ${cardTxt}`);
    assert.match(cardTxt, /先别关/);
    assert.doesNotMatch(cardTxt, /AI 正在看懂这条，先别关/);
  }
  await mountFresh((() => {
    const d = structuredClone(initialDesk);
    d.albums[1].longVideos[0].durationText = '4 分 12 秒';
    return d;
  })());
  await page.evaluate(() => window.__handle.setLongState('b1', 'lv1', 'loading'));
  await page.waitForTimeout(60);
  {
    const cardTxt = await page.locator('[data-design-id="inbox-long"]').textContent();
    assert.match(cardTxt, /4 分 12 秒的视频，约 1 分钟看完。先别关/);
  }

  // 11. Test blocked long video does not show 确认切开 and does not block commit
  await mountFresh((() => {
    const d = structuredClone(initialDesk);
    d.albums[1].longVideos[0].state = 'blocked';
    d.albums[1].longVideos[0].mode = 'whole';
    d.albums[1].longVideos[0].blockedReason = '有作品正在使用';
    return d;
  })());
  assert.equal(await page.locator('[data-cutgo]').count(), 0);
  assert.match(await page.locator('[data-design-id="inbox-long"]').textContent(), /有作品正在使用/);
  assert.equal(await page.locator('[data-putin="name"]').isDisabled(), false);

  // 12. Commit -> inbox-long-in-pc & inbox-bar-put-done -> 整批撤回 (fresh mount!)
  await mountFresh(initialDesk);
  assert.equal(await page.locator('[data-sayline="put"] [data-saytext]').inputValue(), '', 'sayline must be empty on commit capture');
  await page.locator('[data-putin="name"]').click();
  await page.waitForTimeout(150);
  assert.equal(await page.locator('[data-design-id="inbox-bar-put-done"]').count(), 1);
  assert.match(await page.locator('[data-design-id="inbox-long"] [data-longtitle]').textContent(), /正在切 26 段/);
  await shot('inbox-long-in-pc');
  await page.locator('[data-putundo]').click();
  await page.waitForTimeout(150);
  assert.equal(await page.locator('[data-design-id="inbox-bar-put"]').count(), 1);

  // 12b. notTaken renders badge and yellow bar inside each affected album card
  await page.evaluate(() => {
    const d = structuredClone(window.__desk);
    d.lanes = {...d.lanes, put: 'done'};
    window.__handle.setLastCommit({
      commitId: 'c-nt',
      archivedCount: 109,
      notSplit: [],
      notTaken: [{albumId: d.albums[1].id, title: '湖边骑行', why: '作品所在的硬盘没插上'}],
    });
    window.__handle.update(d);
  });
  assert.equal(await page.locator('.inbox-put .album.nottaken').count(), 1);
  assert.equal(await page.locator('.inbox-put .album.nottaken .amk').innerText(), '入库了，没放进作品');
  assert.equal(await page.locator('.inbox-put .album.nottaken .amiss').count(), 1);
  assert.equal(await page.locator('.inbox-put .commit-notes .commit-note-row').count(), 0);
  await page.evaluate(() => {
    const d = structuredClone(window.__desk);
    d.lanes = {...d.lanes, put: 'done'};
    window.__handle.setLastCommit({
      commitId: 'c-nt2',
      archivedCount: 109,
      notSplit: [],
      notTaken: [
        {albumId: d.albums[0].id, title: '两天一夜', why: '目标盘未连接'},
        {albumId: d.albums[1].id, title: '湖边骑行', why: '目标盘未连接'},
      ],
    });
    window.__handle.update(d);
  });
  assert.equal(await page.locator('.inbox-put .album.nottaken').count(), 2);
  assert.equal(await page.locator('.inbox-put .album .amiss').count(), 2);
  assert.equal(await page.locator('.inbox-put .commit-notes .commit-note-row').count(), 0);
  await page.evaluate(() => {
    window.__handle.setLastCommit(null);
    window.__handle.update(structuredClone(window.__desk));
  });

  // 12c. F44 #3: simultaneous cutting + unchecked album on the same page, then cutting transitions to 切好了.
  const simDesk = structuredClone(initialDesk);
  simDesk.albums[0].checked = false;
  simDesk.albums[0].longVideos = [{
    assetId: 'lv-unchecked',
    title: '山谷航拍',
    durationText: '12:00',
    parts: 6,
    mode: 'cut',
    state: 'default',
    frame: simDesk.albums[1].longVideos[0].frame,
  }];
  simDesk.albums[1].checked = true;
  await mountFresh(simDesk);
  await page.locator('[data-putin="name"]').click();
  await page.waitForTimeout(150);
  assert.match(await page.locator('[data-album="b1"] [data-longtitle]').textContent(), /正在切 26 段/);
  const uncheckedTitle = await page.locator('[data-album="b2"] [data-longtitle]').textContent();
  assert.doesNotMatch(uncheckedTitle, /正在切/, 'unchecked album must NEVER say 正在切');
  assert.match(uncheckedTitle, /切成 6 段/);
  await page.evaluate(() => {
    const d = structuredClone(window.__desk);
    d.albums[0].checked = false;
    d.albums[0].longVideos = [{
      assetId: 'lv-unchecked',
      title: '山谷航拍',
      durationText: '12:00',
      parts: 6,
      mode: 'cut',
      state: 'default',
      frame: window.__desk.albums[1].longVideos[0].frame,
    }];
    d.albums[1].checked = true;
    d.albums[1].longVideos[0] = {...d.albums[1].longVideos[0], state: 'done'};
    window.__handle.update(d);
  });
  await page.waitForTimeout(80);
  assert.match(await page.locator('[data-album="b1"] [data-longtitle]').textContent(), /切好了 26 段/);
  assert.doesNotMatch(await page.locator('[data-album="b2"] [data-longtitle]').textContent(), /正在切/);

  // 12d. F44 #5: multi-batch commit dock copy shows 「这一趟 X 个，一共 Y 个入库了」 without yellow summary banner.
  await mountFresh(structuredClone(initialDesk));
  await page.evaluate(() => {
    const d = structuredClone(window.__desk);
    d.lanes = {...d.lanes, put: 'done'};
    d.albums = [];
    d.counts = {...d.counts, put: 0, putDone: 13};
    window.__handle.setLastCommit({commitId: 'c-multi', archivedCount: 5, notSplit: [], notTaken: []});
    window.__handle.update(d);
  });
  await page.waitForTimeout(80);
  assert.equal(await page.locator('.inbox-put .commit-notes .commit-note').count(), 0);
  assert.match(await page.locator('[data-design-id="inbox-bar-put-done"]').innerText(), /这一趟 5 个，一共 13 个入库了/);
  const subOccurrences = (await page.evaluate(() => document.body.innerText)).match(/在项目素材里能用了，整批能撤回/g) || [];
  assert.equal(subOccurrences.length, 1);

  // 13. Test topic hint callback and missing topicId hiding 去看 button (F13b)
  await page.locator('[data-topicgo]').click();
  assert.equal(await page.evaluate(() => window.__topicClicked?.title), '周末去山里躲两天');

  // 14. F13b: missing backend fields never show fabricated duration/parts/disk name/topicId
  const noFakeDesk = structuredClone(initialDesk);
  noFakeDesk.topicHint = { title: '海边日落', count: 2 };
  noFakeDesk.albums[1].longVideos[0] = { assetId: 'lv-nofake', title: '无时长视频', mode: 'cut', state: 'default' };
  await mountFresh(noFakeDesk);
  assert.equal(await page.locator('[data-topicgo]').count(), 0, 'missing topicId must hide 去看 button');
  await page.evaluate(() => window.__handle.setLongState('b1', 'lv-nofake', 'loading'));
  await page.waitForTimeout(40);
  const loadingText = await page.locator('[data-design-id="inbox-long"]').innerText();
  assert.equal(loadingText.split('AI 正在看懂这条').length - 1, 1);
  assert.match(loadingText, /先别关/);
  assert.doesNotMatch(loadingText, /AI 正在看懂这条，先别关/);
  assert.doesNotMatch(loadingText, /42 分钟/);
  await page.evaluate(() => window.__handle.setLongState('b1', 'lv-nofake', 'empty'));
  await page.waitForTimeout(40);
  const emptyText = await page.locator('[data-design-id="inbox-long"]').innerText();
  assert.match(emptyText, /这一批没有长到要切的/);
  assert.doesNotMatch(emptyText, /1 分 52/);
  await page.evaluate(() => window.__handle.setLongState('b1', 'lv-nofake', 'denied'));
  await page.waitForTimeout(40);
  const deniedText = await page.locator('[data-design-id="inbox-long"]').innerText();
  assert.match(deniedText, /外接盘没插/);
  assert.doesNotMatch(deniedText, /素材一号/);
  await page.evaluate(() => window.__handle.setLongState('b1', 'lv-nofake', 'offline'));
  await page.waitForTimeout(40);
  const offlineNoParts = await page.locator('[data-design-id="inbox-long"]').innerText();
  assert.match(offlineNoParts, /切法还在，制作台重新打开就能切/);
  assert.doesNotMatch(offlineNoParts, /26/);
  assert.doesNotMatch(offlineNoParts, /42 分钟/);

  // offline with parts but no durationText -> 「这条切成 N 段」
  const partsOnlyDesk = structuredClone(noFakeDesk);
  partsOnlyDesk.albums[1].longVideos[0] = { assetId: 'lv-partsonly', title: '有段数无时长', parts: 9, mode: 'cut', state: 'default' };
  await mountFresh(partsOnlyDesk);
  await page.evaluate(() => window.__handle.setLongState('b1', 'lv-partsonly', 'offline'));
  await page.waitForTimeout(40);
  const offlinePartsOnly = await page.locator('[data-design-id="inbox-long"]').innerText();
  assert.match(offlinePartsOnly, /这条切成 9 段/);
  assert.doesNotMatch(offlinePartsOnly, /42 分钟/);

  // empty with real maxDurationText -> shows real duration
  const realMaxDesk = structuredClone(noFakeDesk);
  realMaxDesk.albums[1].longVideos[0] = { assetId: 'lv-maxdur', title: '短片', maxDurationText: '2 分 10 秒', mode: 'cut', state: 'default' };
  await mountFresh(realMaxDesk);
  await page.evaluate(() => window.__handle.setLongState('b1', 'lv-maxdur', 'empty'));
  await page.waitForTimeout(40);
  assert.match(await page.locator('[data-design-id="inbox-long"]').innerText(), /这一批最长的一条 2 分 10 秒，不用切/);

  // go() receives {tab: 'topics', draft: {topicId}} when onTopic is not provided
  const goCalls = await page.evaluate(async () => {
    const calls = [];
    const { mount } = await import('/pages/inbox-put.js');
    const host = document.createElement('div');
    document.body.append(host);
    const desk = structuredClone(window.__desk);
    desk.topicHint = { title: '山谷风声', topicId: 'tp_abc123', count: 3 };
    const h = mount({
      root: host,
      desk,
      run: async () => ({ data: desk }),
      go: (screen, params) => calls.push({ screen, params }),
    });
    host.querySelector('[data-topicgo]')?.click();
    h.dispose?.();
    host.remove();
    return calls;
  });
  assert.deepEqual(goCalls, [{ screen: 'library', params: { tab: 'topics', draft: { topicId: 'tp_abc123' } } }]);

  // 15. Full-page captures & 1920 b2 scene measurements (F44b)
  async function capturePutFull(name, width, height, scale) {
    const ctx2 = await browser.newContext({viewport: {width, height}, deviceScaleFactor: scale, reducedMotion: 'reduce'});
    const p2 = await ctx2.newPage();
    await p2.route(`${origin}/**`, async route => {
      const url = new URL(route.request().url());
      const p = url.pathname;
      if (p === '/favicon.ico') return route.fulfill({status: 204, body: ''});
      if (p.startsWith('/api/footage/frame/')) {
        const key = p.split('/').pop();
        if (DRAFT_PICS && DRAFT_PIC_MAP[key]) {
          const picPath = path.join(DRAFT_PICS, DRAFT_PIC_MAP[key]);
          if (fs.existsSync(picPath)) return route.fulfill({status: 200, contentType: 'image/jpeg', body: fs.readFileSync(picPath)});
        }
        const b64 = images[key] || images.road_1;
        return route.fulfill({status: 200, contentType: 'image/jpeg', body: Buffer.from(b64, 'base64')});
      }
      if (p === '/') return route.fulfill({status: 200, contentType: MIME['.html'], body: shellHtml});
      const target = p === '/typography-tokens.css'
        ? path.join(root, 'design/generated/typography-tokens.css')
        : path.join(root, 'studio/static', p.replace(/^\//, ''));
      if (!fs.existsSync(target)) return route.fulfill({status: 404, body: 'not found'});
      const ext = path.extname(target);
      return route.fulfill({status: 200, contentType: MIME[ext] || 'application/octet-stream', body: fs.readFileSync(target)});
    });
    try {
      await p2.goto(`${origin}/`);
      await p2.evaluate(async d => {
        const topbar = document.querySelector('.topbar');
        const reviewScreen = document.getElementById('review-screen');
        const deskPage = document.getElementById('desk-page');
        if (topbar) topbar.hidden = true;
        if (reviewScreen) reviewScreen.hidden = true;
        deskPage.hidden = false;
        for (const btn of document.querySelectorAll('[data-nav]')) {
          btn.setAttribute('aria-current', btn.dataset.nav === 'inbox' ? 'page' : 'false');
        }
        const {mount} = await import('/pages/inbox-put.js');
        mount({
          root: deskPage,
          desk: structuredClone(d),
          onTopic: () => {}, onLane: () => {}, onHub: () => {}, onGo: () => {}, go: () => {},
          openPeek: () => ({close: () => {}}), onEditRules: () => {},
          run: async () => ({data: structuredClone(d)}),
        });
        await document.fonts?.ready;
        const imgs = [...deskPage.querySelectorAll('img')];
        await Promise.all(imgs.map(img => img.complete ? null : new Promise(r => { img.addEventListener('load', r, {once: true}); img.addEventListener('error', r, {once: true}); })));
        await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
      }, initialDesk);
      const geom = await p2.evaluate(() => {
        const pick = sel => {
          const el = document.querySelector(sel);
          if (!el) return null;
          const r = el.getBoundingClientRect();
          const cs = getComputedStyle(el);
          return {
            left: Math.round(r.left * 10) / 10,
            top: Math.round(r.top * 10) / 10,
            right: Math.round(r.right * 10) / 10,
            width: Math.round(r.width * 10) / 10,
            height: Math.round(r.height * 10) / 10,
            fontSize: cs.fontSize,
            lineHeight: cs.lineHeight,
          };
        };
        const b2 = document.querySelector('[data-album="b2"]');
        const groups = b2 ? [...b2.querySelectorAll('.sg')].map(sg => ({
          key: sg.dataset.k,
          title: sg.querySelector('.sn b')?.textContent?.trim(),
          thumbWidths: [...sg.querySelectorAll('.cells .cv')].map(cv => Math.round(cv.getBoundingClientRect().width * 10) / 10),
        })) : [];
        const allWidths = groups.flatMap(g => g.thumbWidths);
        const minW = allWidths.length ? Math.min(...allWidths) : 0;
        const maxW = allWidths.length ? Math.max(...allWidths) : 0;
        const bestTags = b2 ? [...b2.querySelectorAll('.tag.ok')].map(tag => {
          const r = tag.getBoundingClientRect();
          const cs = getComputedStyle(tag);
          const lh = parseFloat(cs.lineHeight) || 16;
          return {text: tag.textContent?.trim(), h: Math.round(r.height * 10) / 10, lh, wrapped: r.height > lh * 1.6 + 6};
        }) : [];
        const restTiles = b2 ? [...b2.querySelectorAll('.cv.rest')].map(tile => ({
          text: tile.textContent?.trim(),
          sw: tile.scrollWidth,
          cw: tile.clientWidth,
          sh: tile.scrollHeight,
          ch: tile.clientHeight,
          clipped: tile.scrollWidth > tile.clientWidth + 1 || tile.scrollHeight > tile.clientHeight + 1,
        })) : [];
        return {
          head: pick('[data-design-id="inbox-title-put"]'),
          say: pick('[data-design-id="inbox-say-put"]'),
          b2: pick('[data-album="b2"]'),
          b1: pick('[data-album="b1"]'),
          dock: pick('[data-design-id="inbox-bar-put"]'),
          b2Scenes: {
            groups,
            minW,
            maxW,
            equalThumbWidths: allWidths.length > 0 && (maxW - minW) <= 1.5,
            bestTags,
            bestTagNoWrap: bestTags.length > 0 && bestTags.every(t => !t.wrapped),
            restTiles,
            restNotClipped: restTiles.length > 0 && restTiles.every(t => !t.clipped),
          },
          scrollH: Math.ceil(document.documentElement.scrollHeight),
          overflow: document.documentElement.scrollWidth > window.innerWidth,
        };
      });
      const fullH = Math.max(height, geom.scrollH);
      if (fullH > height) {
        await p2.setViewportSize({width, height: fullH});
        await p2.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
      }
      let buf = null;
      let lastErr = null;
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          buf = await p2.screenshot({animations: 'disabled', fullPage: true});
          break;
        } catch (err) {
          lastErr = err;
        }
      }
      if (fullH > height) await p2.setViewportSize({width, height});
      if (!buf) throw lastErr;
      console.log(`FPNG ${name} ${buf.toString('base64')}`);
      return geom;
    } finally {
      await ctx2.close();
    }
  }
  const putGeomU = await capturePutFull('inbox-put-u-full', 1594, 884, 2);
  const putGeomD = await capturePutFull('inbox-put-d-full', 1920, 1080, 1);
  const putGeomM = await capturePutFull('inbox-put-m-full', 390, 844, 2);
  console.log('PUT_GEOM ' + JSON.stringify({u: putGeomU, d: putGeomD, m: putGeomM}));

  console.log('REPORT ' + JSON.stringify({
    errors,
    unexpected404s,
    tyBodySize,
    coverWidthsOK,
    cellWidthsOK,
    brokenTextShown,
    gaps,
    dockPositions: {pc: dockPC, mobile: dockMobile},
    mobileNavTop: mobileMetrics.navTop,
    placeHighlight,
    overflow: {'1440': overflow1440, '1710': overflow1710, '390': overflow390},
    mobileCols: mobileMetrics.cols,
    minMobileBtnHeight: mobileMetrics.minH,
  }));
} finally {
  await browser.close();
}
"""

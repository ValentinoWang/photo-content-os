"""F11 tests for library-tags.js: static contracts, real-shell walkthrough, and draft-aligned captures."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import subprocess
from threading import Thread

import pytest

from scripts.atomic_write import write_bytes_atomic, write_json_atomic
from scripts.intake import asset_library_index, tag_categories
from studio.desk import cli
from studio.server import serve

ROOT = Path(__file__).resolve().parents[1]
MODULE_JS = ROOT / "studio/static/pages/library-tags.js"
INDEX_HTML = ROOT / "studio/static/index.html"
STATIC_DIR = ROOT / "studio/static"
TYPO_CSS = ROOT / "design/generated/typography-tokens.css"
EVIDENCE_DIR = Path.home() / ".photo-content-os" / "evidence" / "pdesk-f11"


def test_library_tags_static_contracts_and_css_hygiene():
    assert MODULE_JS.exists(), "missing studio/static/pages/library-tags.js"
    js = MODULE_JS.read_text(encoding="utf-8")

    assert "export function mount(" in js
    assert "from '/ui/sayline.js'" in js
    assert "mountSayline(" in js
    assert "scope: 'tags'" in js
    assert "designId: 'library-say'" in js
    assert "data-design-id" in js or "dataset.designId = 'library-tags'" in js

    for text in (
        "分开改",
        "收起来",
        "加一类",
        "你改过的，AI 不会再动",
        "程序量的，这一段没毛病",
        "这份刚被改过",
        "补上了",
        "没认出来",
        "没补",
        "用 AI 补",
        "接着补",
    ):
        assert text in js, f"missing required copy: {text}"
    # Item 14: quota details live in the approval dialog, never repeated in the inline bar
    assert "Codex" not in js, "fill bar must not repeat Codex quota copy"
    assert "不另外扣钱" not in js, "fill bar must not repeat quota copy"
    assert "接着补剩下的" not in js, "use short label 接着补"
    assert "row?.id === 'public'" in js, "flat row must exclude public category"
    assert ".ltg-root:has(.sayl.asking)" in js, "must hide 分开改 while sayline asks confirmation"
    assert ".ltg-root .ltg-sep" in js, "button selectors must be prefixed with .ltg-root"
    assert "::after" in js and "40px" in js, "mobile hit targets must expand via ::after to 40px"

    css = js.split("const STYLES = `", 1)[1].split("`;", 1)[0]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hardcoded hex color in library-tags CSS"
    assert not re.search(r"\brgba?\(", css), "hardcoded rgb/rgba color in library-tags CSS"
    assert not re.search(r"font-size:\s*\d", css), "hardcoded font-size in library-tags CSS"
    without_hover_media = re.sub(r"@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}", "", css)
    assert ":hover" not in without_hover_media, "found :hover outside @media (hover:hover)"

    # Zero class collisions with existing studio stylesheets
    classes = sorted(set(re.findall(r"\.(ltg-[a-zA-Z0-9_-]+)", css)))
    assert classes, "expected ltg- prefixed classes"
    other = "\n".join(
        (STATIC_DIR / f).read_text(encoding="utf-8")
        for f in ("review.css", "review-cut.css", "workflow.css", "direct.css", "styles.css")
        if (STATIC_DIR / f).exists()
    )
    for cls in classes:
        assert not re.search(r"\." + re.escape(cls) + r"(?![a-zA-Z0-9_-])", other), f"CSS collision: {cls}"


def _make_sample_jpeg(path: Path, palette: tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]], size: tuple[int, int] = (1280, 720)) -> None:
    from PIL import Image, ImageDraw
    sky, ridge, sun = palette
    img = Image.new("RGB", size, sky)
    draw = ImageDraw.Draw(img)
    w, h = size
    # Layered soft color-block hills + sun so library cards and modal stage look rich and crisp.
    mid = tuple(min(255, int(c * 0.72 + sky[i] * 0.28)) for i, c in enumerate(ridge))
    draw.ellipse((int(w * 0.42), int(h * 0.14), int(w * 0.58), int(h * 0.14 + w * 0.16)), fill=sun)
    draw.polygon([(0, int(h * 0.62)), (int(w * 0.28), int(h * 0.44)), (int(w * 0.62), int(h * 0.58)), (w, int(h * 0.40)), (w, h), (0, h)], fill=mid)
    draw.polygon([(0, int(h * 0.76)), (int(w * 0.35), int(h * 0.42)), (int(w * 0.72), int(h * 0.60)), (w, int(h * 0.36)), (w, h), (0, h)], fill=ridge)
    draw.rectangle((int(w * 0.48), int(h * 0.50), int(w * 0.52), int(h * 0.70)), fill=(44, 38, 30))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="JPEG", quality=85)


def _seed_live_library(tmp_path: Path, *, with_mood: bool = False) -> tuple[Path, Path, dict[str, bytes]]:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    media_root = tmp_path / "media"
    thumbs_dir = media_root / "thumbs"
    thumbs_dir.mkdir(parents=True, exist_ok=True)

    palettes = [
        ((152, 138, 98), (72, 66, 48), (232, 218, 178)),
        ((96, 128, 138), (42, 68, 76), (222, 214, 186)),
        ((126, 146, 118), (52, 74, 52), (236, 224, 176)),
        ((142, 120, 108), (66, 52, 48), (238, 206, 168)),
        ((108, 122, 142), (48, 58, 78), (224, 218, 204)),
        ((134, 138, 112), (62, 66, 46), (230, 216, 170)),
    ]
    frame_bytes: dict[str, bytes] = {}

    def _asset(
        aid: str,
        title: str,
        file_name: str,
        facts: str,
        tags: list[dict[str, str]],
        palette_idx: int,
        *,
        kind: str = "video",
        duration_ms: int | None = 14000,
        captured_at: str = "2026-05-15T18:42:00",
        place: str = "2026 / 20260515_山路",
        used: list[dict] | None = None,
        extra_segs=None,
    ):
        digest = hashlib.sha256(f"{aid}:{file_name}".encode("utf-8")).hexdigest()
        rel = f"2026/20260515_山路/{file_name}"
        fp = thumbs_dir / f"{aid}.jpg"
        _make_sample_jpeg(fp, palettes[palette_idx % len(palettes)], (1280, 720))
        frame_bytes[aid] = fp.read_bytes()
        ver = {
            "version": 1,
            "sha256": digest,
            "size": 2048,
            "tags": tags,
            "facts": facts,
            "story": "",
            "fit": "",
            "annotations": [],
            "segments": list(extra_segs or []),
            "thumbnails": [f"thumbs/{aid}.jpg"],
            "locations": [{"path": rel, "locationId": "local", "kind": "original", "verified": True, "sha256": digest}],
            "processing": [],
            "speech": [],
            "usage": {"favorites": ["user"] if aid == "clip_ridge_01" else [], "added": [], "used": list(used or [])},
            "tier": "特别好" if aid == "clip_ridge_01" else None,
            "tierBy": "human" if aid == "clip_ridge_01" else None,
            "tierReason": None,
            "livePhotoId": None,
            "originalAssetId": None,
            "part": None,
        }
        return {
            "asset_id": aid,
            "title": title,
            "category": kind,
            "public_status": "可以",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source_relative_path": rel,
            "source_sha256": digest,
            "source_size": 2048,
            "capturedAt": captured_at,
            "place": place,
            "durationMs": duration_ms,
            "notes": "",
            "tags": asset_library_index.normalize_values(t["value"] for t in tags),
            "uses": [],
            "cuts": [],
            "versions": [ver],
        }

    segs_a = [
        {"startMs": 2000, "endMs": 5000, "visual": "背着包往上走，手扶石头", "steady": "稳", "best": False},
        {"startMs": 6000, "endMs": 9000, "visual": "站上山脊，光从背后来", "steady": "稳", "best": True},
        {"startMs": 10000, "endMs": 13000, "visual": "转身往回看", "steady": "有点抖", "best": False},
    ]
    a1_tags = [
        {"category": "拍的什么", "value": "人物", "source": "ai"},
        {"category": "拍的什么", "value": "背影", "source": "ai"},
        {"category": "拍的什么", "value": "逆光", "source": "ai"},
        {"category": "拍的什么", "value": "山", "source": "ai"},
        {"category": "能用在哪", "value": "开场", "source": "ai"},
        {"category": "能不能公开", "value": "可以", "source": "ai"},
    ]
    if with_mood:
        a1_tags.append({"category": "情绪", "value": "安静", "source": "human"})

    assets = [
        _asset(
            "clip_ridge_01", "山脊背影 01", "20260515_山路_山脊背影_01.mov",
            "一个人背着包站在山脊上，光从背后来。",
            a1_tags, 0,
            captured_at="2026-05-15T18:42:00",
            used=[{"projectId": "p1", "title": "两天一夜"}],
            extra_segs=segs_a,
        ),
        _asset(
            "clip_lake_02", "湖边日落 02", "20260515_山路_湖边日落_02.mov",
            "傍晚湖面泛着金光，微风吹过。",
            [{"category": "拍的什么", "value": "湖边", "source": "ai"}, {"category": "能用在哪", "value": "收尾", "source": "ai"}],
            1, captured_at="2026-05-15T17:10:00",
        ),
        _asset(
            "clip_forest_03", "林间路 03", "20260515_山路_林间路_03.mov",
            "树很密，光从路尽头进来。",
            [{"category": "拍的什么", "value": "树林", "source": "ai"}],
            2, captured_at="2026-05-15T15:30:00",
        ),
        _asset(
            "clip_camp_04", "营地晚霞 04", "20260514_营地_营地晚霞_04.jpg",
            "山坡上搭起帐篷，天边一片晚霞。",
            [{"category": "拍的什么", "value": "营地", "source": "ai"}],
            3, kind="photo", duration_ms=None, captured_at="2026-05-14T19:05:00", place="2026 / 20260514_营地",
        ),
        _asset(
            "clip_road_05", "盘山公路 05", "20260514_山路_盘山公路_05.mov",
            "盘山公路绕着山走，车从弯里出来。",
            [{"category": "拍的什么", "value": "公路", "source": "ai"}],
            4, captured_at="2026-05-14T16:20:00",
        ),
        _asset(
            "clip_reed_06", "湖边芦苇 06", "20260514_湖边_湖边芦苇_06.jpg",
            "风吹过来，芦苇往一边倒。",
            [{"category": "拍的什么", "value": "芦苇", "source": "ai"}],
            5, kind="photo", duration_ms=None, captured_at="2026-05-14T08:40:00", place="2026 / 20260514_湖边",
        ),
    ]
    idx = asset_library_index.empty_index()
    for a in assets:
        idx, _ = asset_library_index.upsert_asset(idx, a)
    idx_path = media_root / "asset-library-index.json"
    asset_library_index.save_index(idx_path, idx)

    if with_mood:
        app = type("App", (), {"state_dir": state_dir, "asset_index_path": idx_path})()
        tag_categories.add_category(app, "情绪", ["安静"])
    return state_dir, idx_path, frame_bytes


@contextmanager
def _start_live_env(tmp_path: Path, name: str, *, with_mood: bool = False):
    sub = tmp_path / name
    sub.mkdir(parents=True, exist_ok=True)
    state_dir, idx_path, frame_bytes = _seed_live_library(sub, with_mood=with_mood)
    server = serve(state_dir=state_dir, port=0)
    worker = Thread(target=server.serve_forever, args=(0.02,))
    worker.start()
    port = server.server_port
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )
    app.asset_index_path = idx_path

    # Serve generated color-block JPEGs for /api/footage/frame/* without mocking any desk API op.
    class _FrameHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parts = self.path.split("?", 1)[0].strip("/").split("/")
            aid = parts[-1] if parts else ""
            data = frame_bytes.get(aid) or next(iter(frame_bytes.values()))
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    frame_srv = ThreadingHTTPServer(("127.0.0.1", 0), _FrameHandler)
    frame_port = frame_srv.server_port
    frame_worker = Thread(target=frame_srv.serve_forever, args=(0.02,))
    frame_worker.start()

    try:
        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        boot = cli._request(port, "/api/bootstrap")[1]
        csrf = boot["csrfToken"]
        status_cat, cat_resp = cli._request(port, "/api/desk/catalog", headers={"Cookie": cookie})
        assert status_cat == 200, (status_cat, cat_resp)
        # Attach library-tags slot metadata so real mountPage('library') mounts it inside library.js.
        catalog = json.loads(json.dumps(cat_resp["operations"]))
        for spec in catalog:
            if spec.get("op") == "tags.show":
                spec["slots"] = [{"screen": "library", "name": "tags", "module": "library-tags"}]
                break
        yield {
            "baseUrl": f"http://127.0.0.1:{port}",
            "frameBase": f"http://127.0.0.1:{frame_port}",
            "cookie": cookie,
            "csrf": csrf,
            "catalog": catalog,
            "idxPath": idx_path,
        }
    finally:
        frame_srv.shutdown()
        frame_worker.join()
        frame_srv.server_close()
        server.shutdown()
        worker.join()
        server.server_close()


def test_library_tags_real_shell_walkthrough_and_captures(tmp_path: Path):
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

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    # Real index.html minus final app.js script tag (per 拍图外壳.md)
    real_index = INDEX_HTML.read_text(encoding="utf-8")
    shell_html = re.sub(r'<script\s+type="module"\s+src="/app\.js"></script>', "", real_index)
    assert shell_html != real_index

    # Two isolated environments: env_plain has NO 情绪 (for library-clip, library-tags-said, states);
    # env_mood has 情绪=安静 (for library-tags-pc/m), so screenshots never leak 清晨 or 情绪 across each other.
    with _start_live_env(tmp_path, "plain", with_mood=False) as env_plain, \
         _start_live_env(tmp_path, "mood", with_mood=True) as env_mood:
        driver_js = tmp_path / "run_f11_ui.mjs"
        cfg = {
            "plain": {k: v for k, v in env_plain.items() if k != "idxPath"},
            "mood": {k: v for k, v in env_mood.items() if k != "idxPath"},
            "shellHtml": shell_html,
            "evidenceDir": str(EVIDENCE_DIR),
            "executablePath": executable or None,
        }
        driver_src = f"""
import {{ createRequire }} from 'node:module';
const require = createRequire(import.meta.url);
const {{ chromium }} = require({json.dumps(module)});

const cfg = {json.dumps(cfg, ensure_ascii=False)};
const bad404 = [];
const launchOpts = {{ headless: true }};
if (cfg.executablePath) launchOpts.executablePath = cfg.executablePath;
const browser = await chromium.launch(launchOpts);

async function makeLibraryPage(envCfg, width, height) {{
  const ctx = await browser.newContext({{
    viewport: {{ width, height }},
    deviceScaleFactor: 2,
    reducedMotion: 'reduce',
  }});
  const [cname, cval] = envCfg.cookie.split('=');
  await ctx.addCookies([{{ name: cname, value: cval, domain: '127.0.0.1', path: '/' }}]);
  const page = await ctx.newPage();
  page.on('response', res => {{
    const url = res.url();
    if (res.status() === 404 && !url.includes('/api/settings/archive/where') && !url.includes('/__intentional_404__')) {{
      bad404.push(url);
    }}
  }});
  await page.route(envCfg.baseUrl + '/', route => {{
    route.fulfill({{ status: 200, contentType: 'text/html; charset=utf-8', body: cfg.shellHtml }});
  }});
  // Redirect /api/footage/frame/* to freshly generated color-block JPEGs (zero API op mocks).
  await page.route(envCfg.baseUrl + '/api/footage/frame/**', async route => {{
    const reqUrl = new URL(route.request().url());
    const parts = reqUrl.pathname.split('/').filter(Boolean);
    const aid = parts.find(p => p.startsWith('clip_')) || 'clip_ridge_01';
    const resp = await fetch(envCfg.frameBase + '/' + encodeURIComponent(aid));
    const buf = Buffer.from(await resp.arrayBuffer());
    await route.fulfill({{ status: 200, contentType: 'image/jpeg', body: buf }});
  }});
  await page.goto(envCfg.baseUrl + '/', {{ waitUntil: 'networkidle' }});
  const tyBody = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim());
  if (!tyBody) throw new Error('--ty-body-size is empty');
  await page.evaluate(async ({{ csrf, catalog }}) => {{
    document.querySelector('.topbar')?.setAttribute('hidden', '');
    document.querySelector('#review-screen')?.setAttribute('hidden', '');
    const deskPage = document.querySelector('#desk-page');
    deskPage.removeAttribute('hidden');
    document.querySelectorAll('[data-nav]').forEach(el => el.setAttribute('aria-current', el.dataset.nav === 'library' ? 'page' : 'false'));
    const statusHost = document.createElement('div');
    const contentHost = document.createElement('div');
    deskPage.replaceChildren(statusHost, contentHost);
    const desk = await import('/ui/desk.js');
    desk.configureDesk(csrf, catalog);
    const handle = desk.mountPage('library', {{
      root: contentHost,
      status: statusHost,
      fallback: () => {{}},
      onFailure: err => {{ console.error('mountPage failed', err); }},
    }});
    await handle.ready;
    window.__f11 = {{ desk, handle, deskPage, contentHost }};
  }}, {{ csrf: envCfg.csrf, catalog: envCfg.catalog }});
  await page.waitForSelector('.lib-card[data-asset="0"]');
  await page.waitForFunction(() => {{
    const imgs = [...document.querySelectorAll('.lib-card img')];
    return imgs.length > 0 && imgs.every(img => img.complete && img.naturalWidth > 0);
  }}, {{ timeout: 10000 }});
  return {{ ctx, page }};
}}

async function openFirstCard(page) {{
  await page.click('.lib-card[data-asset="0"]');
  await page.waitForSelector('dialog.clipd[open]');
  await page.waitForSelector('[data-design-id="library-tags"]');
  await page.waitForFunction(() => {{
    const stageImg = document.querySelector('.clipd .stage .pic img');
    const flat = document.querySelector('[data-ltg-flat]');
    return stageImg && stageImg.complete && stageImg.naturalWidth > 0 && flat && !flat.hidden;
  }}, {{ timeout: 10000 }});
  await page.waitForTimeout(180);
  const brokenText = await page.textContent('.clipd .stage');
  if ((brokenText || '').includes('这张读不出来')) {{
    throw new Error('stage image failed to load');
  }}
}}

async function shot(page, name) {{
  await page.waitForTimeout(180);
  await page.screenshot({{ path: cfg.evidenceDir + '/' + name, type: 'jpeg', quality: 88, animations: 'disabled', fullPage: false }});
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
  if (overflow) throw new Error('horizontal overflow on ' + name);
}}

async function mountStateShot(envCfg, width, height, {{ customRunJs, expanded = false, fillInfo = null, scrollBottom = false, shotName, assertFn, afterScrollAssert }}) {{
  const {{ ctx, page }} = await makeLibraryPage(envCfg, width, height);
  try {{
    await page.evaluate(async ({{ customRunJs, expanded, fillInfo }}) => {{
      // Remove the hidden library slot duplicate so selectors hit the open dialog cleanly while keeping the real wall behind it.
      document.querySelector('[data-slot-holder]')?.replaceChildren();
      const {{ openClipView }} = await import('/ui/clipview.js');
      const tagsMod = await import('/pages/library-tags.js');
      const desk = await import('/ui/desk.js');
      const slot = document.createElement('div');
      slot.dataset.slot = 'tags';
      const item = {{
        assetId: 'clip_ridge_01',
        version: 1,
        kind: 'video',
        title: '山脊背影 01',
        fileName: '20260515_山路_山脊背影_01.mov',
        facts: '一个人背着包站在山脊上，光从背后来。',
        frame: '/api/footage/frame/clip_ridge_01/1',
        capturedAt: '2026-05-15T18:42:00',
        place: '2026 / 20260515_山路',
        places: {{ pc: true, disk: true }},
        used: '两天一夜，正在剪',
        publicStatus: '可以',
        durationMs: 14000,
        tags: ['人物', '背影', '逆光', '山', '开场'],
        starred: true,
        segments: [
          {{ startMs: 2000, endMs: 5000, visual: '背着包往上走，手扶石头', steady: '稳', best: false, frame: '/api/footage/frame/clip_ridge_01/1' }},
          {{ startMs: 6000, endMs: 9000, visual: '站上山脊，光从背后来', steady: '稳', best: true, frame: '/api/footage/frame/clip_ridge_01/1' }},
          {{ startMs: 10000, endMs: 13000, visual: '转身往回看', steady: '有点抖', best: false, frame: '/api/footage/frame/clip_ridge_01/1' }},
        ],
      }};
      openClipView({{
        item, items: [item], index: 0, slots: {{ tags: slot }},
        star: {{ isPressed: () => true, labelOn: '已收藏', labelOff: '收藏', onToggle() {{}} }},
        footer: {{
          note: () => '加的是 0:06 到 0:09，3 秒',
          select: {{ options: [{{ value: 'p1', label: '湖边骑行 · 第一视角' }}], value: 'p1' }},
          primaryLabel: '加进去',
          onPrimary() {{}},
        }},
      }});
      const ac = new AbortController();
      const customRun = customRunJs ? eval('(' + customRunJs + ')') : desk.run;
      const handle = tagsMod.mount({{
        root: slot,
        signal: ac.signal,
        run: (op, args, opts) => customRun(op, args, opts, desk.run),
        libraryRoot: window.__f11.contentHost,
        assetId: 'clip_ridge_01',
        initialExpanded: expanded,
        stateBlock: desk.stateBlock,
      }});
      if (fillInfo) handle.setFillInfo(fillInfo);
      window.__stateHandle = handle;
    }}, {{ customRunJs, expanded, fillInfo }});
    await page.waitForTimeout(220);
    if (assertFn) await assertFn(page);
    if (scrollBottom) {{
      await page.evaluate(() => {{ const d = document.querySelector('dialog.clipd'); if (d) d.scrollTop = 9999; }});
      await page.waitForTimeout(120);
    }}
    if (afterScrollAssert) await afterScrollAssert(page);
    await shot(page, shotName);
  }} finally {{
    await ctx.close();
  }}
}}

// === 1. Plain dataset: library-clip-pc/m, library-tags-said-pc/m (NO 情绪, NO 清晨!) ===
const plainPc = await makeLibraryPage(cfg.plain, 1594, 884);
await openFirstCard(plainPc.page);
// Check flat tags exclude 可以 (item 9)
const flatTextPc = await plainPc.page.textContent('[data-ltg-flat]');
if (flatTextPc.includes('可以')) throw new Error('flat tags must exclude public status 可以: ' + flatTextPc);
if (!flatTextPc.includes('人物') || !flatTextPc.includes('开场')) throw new Error('flat tags missing expected items: ' + flatTextPc);
// Check 分开改 computed color is teal (item 8)
const sepStyleCollapsed = await plainPc.page.evaluate(() => {{
  const btn = document.querySelector('[data-ltg-sep]');
  const cs = getComputedStyle(btn);
  return {{ color: cs.color, borderTop: cs.borderTopWidth }};
}});
if (sepStyleCollapsed.color === 'rgb(21, 32, 33)') throw new Error('分开改 color overridden by clipd button: ' + JSON.stringify(sepStyleCollapsed));
await shot(plainPc.page, 'library-clip-pc.jpg');

// Say one line -> confirmation open -> 分开改 hidden (item 10) -> NO 情绪, NO 可以, NO 清晨
await plainPc.page.fill('[data-saytext]', '加上下雨，去掉人物');
await plainPc.page.click('[data-saygo]');
await plainPc.page.waitForSelector('[data-aiform]:not([hidden])');
const sepVisibleWhileAsking = await plainPc.page.locator('[data-ltg-sep]').isVisible();
if (sepVisibleWhileAsking) throw new Error('分开改 must be hidden while sayline awaits confirmation');
const saidChips = await plainPc.page.textContent('.aichips');
if (saidChips.includes('可以') || saidChips.includes('情绪') || saidChips.includes('清晨')) {{
  throw new Error('library-tags-said chips leaked forbidden tag: ' + saidChips);
}}
const confirmText = await plainPc.page.textContent('[data-aiyes]');
if (!confirmText.includes('2')) throw new Error('expected 2 changes, got: ' + confirmText);
await shot(plainPc.page, 'library-tags-said-pc.jpg');

// Confirm -> real server writes index
await plainPc.page.click('[data-aiyes]');
await plainPc.page.waitForSelector('[data-heard]:not([hidden])');
const afterSayFlat = await plainPc.page.textContent('[data-ltg-flat]');
if (!afterSayFlat.includes('下雨') || afterSayFlat.includes('人物')) {{
  throw new Error('say apply did not update flat tags: ' + afterSayFlat);
}}

// Undo -> restores 人物 and removes 下雨
await plainPc.page.click('[data-sayback]');
await plainPc.page.waitForTimeout(250);
const afterUndoFlat = await plainPc.page.textContent('[data-ltg-flat]');
if (!afterUndoFlat.includes('人物') || afterUndoFlat.includes('下雨')) {{
  throw new Error('say undo did not restore flat tags: ' + afterUndoFlat);
}}
await plainPc.ctx.close();

// Plain dataset on mobile (390x844): library-clip-m & library-tags-said-m
const plainMob = await makeLibraryPage(cfg.plain, 390, 844);
await openFirstCard(plainMob.page);
await shot(plainMob.page, 'library-clip-m.jpg');
await plainMob.page.fill('[data-saytext]', '加上下雨，去掉人物');
await plainMob.page.click('[data-saygo]');
await plainMob.page.waitForSelector('[data-aiform]:not([hidden])');
await plainMob.page.evaluate(() => {{ const d = document.querySelector('dialog.clipd'); if (d) d.scrollTop = 9999; }});
await shot(plainMob.page, 'library-tags-said-m.jpg');
await plainMob.ctx.close();

// === 2. Mood dataset: library-tags-pc/m (WITH 情绪=安静 你加的, NO 清晨!) ===
const moodPc = await makeLibraryPage(cfg.mood, 1594, 884);
await openFirstCard(moodPc.page);
await moodPc.page.click('[data-ltg-sep]');
await moodPc.page.waitForSelector('[data-ltg-sepbox]:not([hidden])');
const rowsText = await moodPc.page.textContent('[data-ltg-rows]');
if (!rowsText.includes('情绪') || !rowsText.includes('安静') || !rowsText.includes('你加的')) {{
  throw new Error('library-tags missing 情绪/安静/你加的: ' + rowsText);
}}
if (rowsText.includes('清晨')) throw new Error('library-tags must not contain 清晨');
const qualityRow = await moodPc.page.locator('[data-ltg-cat="quality"]').textContent();
if (!qualityRow.includes('程序量的，这一段没毛病')) throw new Error('unexpected quality note: ' + qualityRow);
if ((await moodPc.page.locator('[data-ltg-cat="quality"] button').count()) !== 0) {{
  throw new Error('quality row must not have edit buttons');
}}
// Item 8: check computed styles of 收起来, ＋ 加, 加一类
const stylesCheck = await moodPc.page.evaluate(() => {{
  const probe = sel => {{
    const el = document.querySelector(sel);
    const cs = getComputedStyle(el);
    return {{ color: cs.color, borderTop: cs.borderTopWidth, borderStyle: cs.borderTopStyle }};
  }};
  const ink = document.createElement('span');
  ink.style.color = 'var(--ac-soft)';
  document.body.append(ink);
  const acSoft = getComputedStyle(ink).color;
  ink.remove();
  return {{ acSoft, sep: probe('[data-ltg-sep]'), add: probe('[data-ltg-add="what"]'), addcat: probe('[data-ltg-kindadd]') }};
}});
if (stylesCheck.sep.color !== stylesCheck.acSoft) throw new Error('收起来 not teal: ' + JSON.stringify(stylesCheck));
if (stylesCheck.sep.borderTop === '0px') throw new Error('收起来 missing border: ' + JSON.stringify(stylesCheck));
if (stylesCheck.add.color !== stylesCheck.acSoft) throw new Error('＋ 加 not teal: ' + JSON.stringify(stylesCheck));
if (stylesCheck.addcat.borderTop === '0px') throw new Error('加一类 missing border: ' + JSON.stringify(stylesCheck));
// Item 12: 你改过的，AI 不会再动 fully visible inside .crb without scrolling on PC
const noteFit = await moodPc.page.evaluate(() => {{
  const crb = document.querySelector('.clipd .crb').getBoundingClientRect();
  const note = document.querySelector('.ltg-note').getBoundingClientRect();
  return {{ crbBottom: crb.bottom, noteBottom: note.bottom, fit: note.bottom <= crb.bottom + 1 }};
}});
if (!noteFit.fit) throw new Error('你改过的，AI 不会再动 clipped on PC: ' + JSON.stringify(noteFit));
// Verify single 标签 heading (no duplicate from clipview shell!)
const visibleTagHeadings = await moodPc.page.evaluate(() => {{
  return [...document.querySelectorAll('dialog.clipd[open] h3')].filter(el => {{
    const cs = getComputedStyle(el);
    return el.textContent.trim() === '标签' && cs.display !== 'none' && el.getBoundingClientRect().height > 0;
  }}).length;
}});
if (visibleTagHeadings !== 1) throw new Error('expected exactly 1 visible 标签 heading, got: ' + visibleTagHeadings);
await shot(moodPc.page, 'library-tags-pc.jpg');
await moodPc.ctx.close();

// Mood dataset on mobile (390x844): capture BEFORE manual 清晨 edit so screenshots stay 100% isolated!
const moodMob = await makeLibraryPage(cfg.mood, 390, 844);
await openFirstCard(moodMob.page);
await moodMob.page.click('[data-ltg-sep]');
await moodMob.page.waitForSelector('[data-ltg-sepbox]:not([hidden])');
const mobRowsText = await moodMob.page.textContent('[data-ltg-rows]');
if (mobRowsText.includes('清晨')) throw new Error('library-tags-m must not contain 清晨: ' + mobRowsText);
// Item 11: verify compact chip/X size + ::after >= 40px hit target on mobile
const mobSizes = await moodMob.page.evaluate(() => {{
  const xBtn = document.querySelector('.ltg-x');
  const xRect = xBtn.getBoundingClientRect();
  const xAfter = getComputedStyle(xBtn, '::after');
  return {{ xW: xRect.width, xH: xRect.height, afterH: xAfter.height, afterW: xAfter.width }};
}});
if (mobSizes.xW > 22 || mobSizes.xH > 22) throw new Error('mobile X visually too big: ' + JSON.stringify(mobSizes));
if (parseFloat(mobSizes.afterH) < 40) throw new Error('mobile X ::after hit target < 40: ' + JSON.stringify(mobSizes));
await moodMob.page.evaluate(() => {{ const d = document.querySelector('dialog.clipd'); if (d) d.scrollTop = 9999; }});
await shot(moodMob.page, 'library-tags-m.jpg');
await moodMob.ctx.close();

// Manual edit -> collapse -> say again -> sees latest tags! (AFTER both library-tags-pc and -m captures!)
const moodManual = await makeLibraryPage(cfg.mood, 1594, 884);
await openFirstCard(moodManual.page);
await moodManual.page.click('[data-ltg-sep]');
await moodManual.page.waitForSelector('[data-ltg-sepbox]:not([hidden])');
await moodManual.page.click('[data-ltg-add="what"]');
await moodManual.page.fill('[data-ltg-addinput]', '清晨');
await moodManual.page.click('.ltg-ok');
await moodManual.page.waitForTimeout(250);
await moodManual.page.click('[data-ltg-sep]');
await moodManual.page.fill('[data-saytext]', '加上薄雾');
await moodManual.page.click('[data-saygo]');
await moodManual.page.waitForSelector('[data-aiform]:not([hidden])');
const chipsAfterManual = await moodManual.page.textContent('.aichips');
if (!chipsAfterManual.includes('清晨') || !chipsAfterManual.includes('薄雾')) {{
  throw new Error('sayline did not read latest manual tag: ' + chipsAfterManual);
}}
await moodManual.ctx.close();

// === 3. Draft preservation & 409 conflict checks ===
const saveErrAssert = async page => {{
  const dlg = page.locator('dialog.clipd[open]');
  await dlg.locator('[data-ltg-kindname]').fill('天气');
  await dlg.locator('[data-ltg-kindtag]').fill('有雾');
  await dlg.locator('[data-ltg-kindadd]').click();
  await dlg.locator('[data-ltg-err]:not([hidden])').waitFor();
  const errText = await dlg.locator('[data-ltg-err]').textContent();
  if (!errText.includes('这份刚被改过')) throw new Error('conflict copy missing: ' + errText);
  if ((await dlg.locator('[data-ltg-kindname]').inputValue()) !== '天气') throw new Error('unsaved input wiped on conflict');
}};
const retryBorderAssert = async page => {{
  const dlg = page.locator('dialog.clipd[open]');
  await dlg.locator('[data-ltg-kindname]').fill('天气');
  await dlg.locator('[data-ltg-kindtag]').fill('有雾');
  await dlg.locator('[data-ltg-kindadd]').click();
  await dlg.locator('[data-ltg-err]:not([hidden])').waitFor();
  const bw = await page.evaluate(() => getComputedStyle(document.querySelector('dialog.clipd[open] [data-ltg-retry-save]')).borderTopWidth);
  if (bw === '0px') throw new Error('再试一次 missing border: ' + bw);
}};

// === 4. State screenshots (prefix library-tags-st-*) ===
await mountStateShot(cfg.plain, 1594, 884, {{
  customRunJs: '() => new Promise(() => {{}})',
  shotName: 'library-tags-st-loading-pc.jpg',
  assertFn: async page => {{
    const m = await page.evaluate(() => {{
      const box = document.querySelector('.ltg-loading').getBoundingClientRect();
      const crb = document.querySelector('.clipd .crb');
      return {{ h: box.height, scroll: crb.scrollHeight > crb.clientHeight + 2 }};
    }});
    if (m.h > 64) throw new Error('loading state too tall: ' + JSON.stringify(m));
    if (m.scroll) throw new Error('loading state caused scrollbar in crb: ' + JSON.stringify(m));
  }},
}});
const tagsAreaVisibleAssert = (sel, label) => async page => {{
  const m = await page.evaluate(selector => {{
    const el = document.querySelector('dialog.clipd[open] ' + selector);
    const dlg = document.querySelector('dialog.clipd[open]');
    const crf = document.querySelector('dialog.clipd[open] .crf');
    if (!el || !dlg || !crf) return {{ found: false }};
    const r = el.getBoundingClientRect();
    const dr = dlg.getBoundingClientRect();
    const fr = crf.getBoundingClientRect();
    const cx = Math.min(Math.max(r.left + r.width / 2, 1), innerWidth - 1);
    const cy = Math.min(Math.max(r.top + r.height / 2, 1), innerHeight - 1);
    const hit = document.elementFromPoint(cx, cy);
    return {{
      found: true,
      w: r.width,
      h: r.height,
      top: r.top,
      bottom: r.bottom,
      dlgTop: dr.top,
      crfTop: fr.top,
      vh: innerHeight,
      coveredByFooter: Boolean(hit && (hit.closest('.crf') || hit.closest('.tabbar'))),
      inView: r.width > 0 && r.height > 0 && r.top >= dr.top - 1 && r.bottom <= fr.top + 1 && r.bottom <= innerHeight + 1,
    }};
  }}, sel);
  if (!m.found || !m.inView || m.coveredByFooter) {{
    throw new Error(`${{label}} tags area not fully visible or covered by footer: ` + JSON.stringify(m));
  }}
}};

await mountStateShot(cfg.plain, 390, 844, {{
  customRunJs: '() => new Promise(() => {{}})',
  scrollBottom: true,
  shotName: 'library-tags-st-loading-m.jpg',
  afterScrollAssert: tagsAreaVisibleAssert('.ltg-loading', 'loading-m'),
}});

const emptyRunJs = "(op) => op === 'tags.show' ? Promise.resolve({{ data: {{ assetId: 'clip_ridge_01', version: 1, revision: 1, rows: [{{ id: 'what', name: '拍的什么', readOnly: false, builtin: true, tags: [] }}] }}, state: 'ready' }}) : Promise.resolve({{ data: {{}}, state: 'ready' }})";
await mountStateShot(cfg.plain, 1594, 884, {{ customRunJs: emptyRunJs, shotName: 'library-tags-st-empty-pc.jpg' }});
await mountStateShot(cfg.plain, 390, 844, {{ customRunJs: emptyRunJs, scrollBottom: true, shotName: 'library-tags-st-empty-m.jpg', afterScrollAssert: tagsAreaVisibleAssert('[data-ltg-flat]', 'empty-m') }});

const errRunJs = "(op) => op === 'tags.show' ? Promise.reject(Object.assign(new Error('unreadable'), {{ status: 503, code: 'tags_unreadable', told: '标签类别读不到，原来的标签没有动。' }})) : Promise.resolve({{ data: {{}}, state: 'ready' }})";
const errRetryBorderAssert = async page => {{
  const bw = await page.evaluate(() => getComputedStyle(document.querySelector('dialog.clipd[open] .desk-state .btn')).borderTopWidth);
  if (bw === '0px') throw new Error('error state 再试一次 missing border: ' + bw);
}};
await mountStateShot(cfg.plain, 1594, 884, {{ customRunJs: errRunJs, shotName: 'library-tags-st-error-pc.jpg', assertFn: errRetryBorderAssert }});
await mountStateShot(cfg.plain, 390, 844, {{ customRunJs: errRunJs, scrollBottom: true, shotName: 'library-tags-st-error-m.jpg', assertFn: errRetryBorderAssert, afterScrollAssert: tagsAreaVisibleAssert('[data-slot="tags"] .desk-state', 'error-m') }});

const saveErrRunJs = "(op, args, opts, real) => op === 'tags.add' ? Promise.reject(Object.assign(new Error('fail'), {{ status: 503, code: 'tags_unreadable', told: '没加上这一类，填的先留着，再试一次' }})) : real(op, args, opts)";
await mountStateShot(cfg.plain, 1594, 884, {{ customRunJs: saveErrRunJs, expanded: true, shotName: 'library-tags-st-save-error-pc.jpg', assertFn: retryBorderAssert }});
await mountStateShot(cfg.plain, 390, 844, {{ customRunJs: saveErrRunJs, expanded: true, scrollBottom: true, shotName: 'library-tags-st-save-error-m.jpg', assertFn: retryBorderAssert }});

const partialFillAssert = async page => {{
  const dlg = page.locator('dialog.clipd[open]');
  const bar = await dlg.locator('[data-ltg-fillbar]').textContent();
  if (!bar.includes('「天气」还有 4 个没补')) throw new Error('unexpected partial fill copy: ' + bar);
  const btnTxt = await dlg.locator('[data-ltg-fill]').textContent();
  if (btnTxt.trim() !== '接着补') throw new Error('unexpected fill btn copy: ' + btnTxt);
  const bw = await page.evaluate(() => getComputedStyle(document.querySelector('dialog.clipd[open] [data-ltg-fill]')).borderTopWidth);
  if (bw === '0px') throw new Error('接着补 missing border: ' + bw);
}};
await mountStateShot(cfg.plain, 1594, 884, {{
  expanded: true,
  fillInfo: {{ categoryId: 'cat_weather', name: '天气', filled: 3, unknown: 4, left: 4, partial: true }},
  shotName: 'library-tags-st-partial-fill-pc.jpg',
  assertFn: partialFillAssert,
}});
await mountStateShot(cfg.plain, 390, 844, {{
  expanded: true,
  scrollBottom: true,
  fillInfo: {{ categoryId: 'cat_weather', name: '天气', filled: 3, unknown: 4, left: 4, partial: true }},
  shotName: 'library-tags-st-partial-fill-m.jpg',
  assertFn: partialFillAssert,
}});

// Verify 409 conflict & draft preservation across asset switch
const conflictPage = await makeLibraryPage(cfg.plain, 1594, 884);
await openFirstCard(conflictPage.page);
await conflictPage.page.click('[data-ltg-sep]');
await conflictPage.page.fill('[data-ltg-kindname]', '光线');
await conflictPage.page.evaluate(() => {{
  window.__f11.contentHost.dispatchEvent(new CustomEvent('library-change', {{ detail: {{ selected: {{ assetId: 'clip_lake_02' }} }} }}));
}});
await conflictPage.page.waitForTimeout(250);
await conflictPage.page.evaluate(() => {{
  window.__f11.contentHost.dispatchEvent(new CustomEvent('library-change', {{ detail: {{ selected: {{ assetId: 'clip_ridge_01' }} }} }}));
}});
await conflictPage.page.waitForTimeout(250);
const keptDraft = await conflictPage.page.inputValue('[data-ltg-kindname]');
if (keptDraft !== '光线') throw new Error('draft was lost on asset switch: ' + keptDraft);
await conflictPage.ctx.close();

await mountStateShot(cfg.plain, 1594, 884, {{
  customRunJs: "(op, args, opts, real) => op === 'tags.add' ? Promise.reject(Object.assign(new Error('stale'), {{ status: 409, code: 'stale_revision', told: '这份刚被改过' }})) : real(op, args, opts)",
  expanded: true,
  shotName: 'library-tags-st-conflict-pc.jpg',
  assertFn: saveErrAssert,
}});

await browser.close();
if (bad404.length) {{
  throw new Error('unexpected 404s: ' + bad404.join(', '));
}}
console.log('F11_UI_OK');
"""
        write_bytes_atomic(driver_js, driver_src.encode("utf-8"))
        proc = subprocess.run([node, str(driver_js)], capture_output=True, text=True, timeout=240)
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        assert "F11_UI_OK" in proc.stdout

        # Check env_mood index persisted manual edit 清晨
        idx = asset_library_index.load_index(env_mood["idxPath"])
        a1_tags = asset_library_index.get_asset(idx, "clip_ridge_01")["versions"][-1]["tags"]
        assert any(t["value"] == "清晨" and t["source"] == "human" for t in a1_tags)
        # Check env_plain index stayed clean (no 情绪, no 清晨)
        idx_p = asset_library_index.load_index(env_plain["idxPath"])
        p_tags = asset_library_index.get_asset(idx_p, "clip_ridge_01")["versions"][-1]["tags"]
        assert all(t["value"] != "清晨" and t.get("category") != "情绪" for t in p_tags)

"""Real-browser UI test and screenshot capture for the Projects page (F46)."""
from __future__ import annotations

import hashlib
import io
import json
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from _support import SHORT_TAPS_JS
from scripts.atomic_write import write_bytes_atomic, write_json_atomic
from scripts.media import utc_now_datetime
from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
from studio.desk import approvals
from studio.roughcut import film_store
from studio.server import serve

ROOT = Path(__file__).resolve().parents[1]


def _make_scene_jpg(path: Path, top: tuple[int, int, int], bottom: tuple[int, int, int], accent: tuple[int, int, int]) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = 480, 300
    img = Image.new("RGB", (w, h))
    draw = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        color = tuple(int(top[c] * (1 - t) + bottom[c] * t) for c in range(3))
        draw.line([(0, y), (w, y)], fill=color)
    draw.polygon([(0, h), (150, 145), (300, 210), (420, 120), (w, h)], fill=accent)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82)
    raw = buf.getvalue()
    write_bytes_atomic(path, raw, random_temp=True, cleanup="always")
    return raw


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _preview_digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()


def _write_films(state_dir: Path, pid: str, durations: list[int]):
    pdir = film_store._safe_project_dir(state_dir, pid)
    versions = [
        {"versionId": f"v{i}", "versionNumber": i, "label": f"第 {i} 版", "state": "ready", "durationSeconds": d}
        for i, d in enumerate(durations, start=1)
    ]
    write_json_atomic(
        pdir / "films.json",
        {
            "schema": "studio.films.v1",
            "projectId": pid,
            "currentVersionId": versions[-1]["versionId"],
            "finalVersionId": None,
            "lastUpdatedAt": "2026-12-25T10:00:00Z",
            "versions": versions,
        },
    )


def _write_cut_state(state_dir: Path, pid: str, duration_sec: int):
    digest = hashlib.sha256(pid.encode("utf-8")).hexdigest()
    write_json_atomic(
        state_dir / "roughcut" / "states" / f"{digest}.json",
        {
            "schema_version": "roughcut_store_v1",
            "piece_id": pid,
            "revision": 1,
            "status": "ready",
            "published": {"revision": 1, "plan": {"metrics": {"duration_sec": duration_sec}}},
        },
    )


def _seed_work_media(
    work_dir: Path,
    state_dir: Path,
    pid: str,
    *,
    video_count: int,
    photo_count: int,
    cover_palette: tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]],
    scene_files: list[tuple[str, str, tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]] = (),
):
    items = []
    previews = state_dir / "media-previews"
    previews.mkdir(parents=True, exist_ok=True)
    for idx in range(video_count):
        items.append({"relative_path": f"clips/v_{idx:03d}.mp4", "media_type": "video"})
    for idx in range(photo_count):
        items.append({"relative_path": f"photos/p_{idx:03d}.jpg", "media_type": "image"})
    # Write one real preview image for the first photo so piece()['cover'] resolves.
    if photo_count > 0:
        first_item = next(x for x in items if x["media_type"] == "image")
        item_id = _preview_digest(first_item)[:24]
        raw = _make_scene_jpg(work_dir / first_item["relative_path"], *cover_palette)
        write_bytes_atomic(previews / f"{pid}-{item_id}.jpg", raw, random_temp=True, cleanup="always")

    # Add scene-named files for footage.files.summary mosaic previews (no heavy bulk writes).
    if scene_files:
        for rel, kind, c1, c2, c3 in scene_files:
            entry = {"relative_path": rel, "media_type": kind}
            items.append(entry)
            raw = _make_scene_jpg(work_dir / rel, c1, c2, c3)
            if kind == "image":
                item_id = _preview_digest(entry)[:24]
                write_bytes_atomic(previews / f"{pid}-{item_id}.jpg", raw, random_temp=True, cleanup="always")

    write_json_atomic(work_dir / "ai-analysis" / "media-manifest.json", {"items": items})
    return items


def test_projects_page_matches_draft_and_captures_windows(tmp_path: Path, monkeypatch):
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    g_mtn = media_root / "weekend_mountain"
    g_night = media_root / "city_night"
    g_grad = media_root / "graduation"
    for g, title in ((g_mtn, "周末去山里"), (g_night, "城市夜晚"), (g_grad, "毕业那天")):
        write_json_atomic(g / "project-manifest.json", {"title": title})

    w_mtn = g_mtn / "trip"
    w_bike = g_mtn / "bike"
    w_photos = g_mtn / "photos"
    w_night = g_night / "commute"
    w_grad = g_grad / "ceremony"
    for w, title in (
        (w_mtn, "两天一夜 · 进山"),
        (w_bike, "湖边骑行 · 第一视角"),
        (w_photos, "沿路照片补充包"),
        (w_night, "夜景通勤"),
        (w_grad, "典礼 · 从早到晚"),
    ):
        write_json_atomic(w / "project-manifest.json", {"title": title})

    server = serve(state_dir=state_dir, port=0)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )
    app.media_root = media_root

    try:
        p_mtn = app.store.create_project(title="两天一夜 · 进山", local_workspace=str(w_mtn))
        p_bike = app.store.create_project(title="湖边骑行 · 第一视角", local_workspace=str(w_bike))
        p_photos = app.store.create_project(title="沿路照片补充包", local_workspace=str(w_photos))
        p_night = app.store.create_project(title="夜景通勤", local_workspace=str(w_night))
        p_grad = app.store.create_project(title="典礼 · 从早到晚", local_workspace=str(w_grad))
        empty_names = [
            "春季露营", "海边日落", "咖啡探店", "冬日滑雪", "城市骑行",
            "雨后老街", "猫咪日常", "周末做饭", "阳台花草",
        ]
        for name in empty_names:
            app.store.create_project(title=name)

        # Synthetic covers + scene mosaic photos so real server serves all images
        _seed_work_media(
            w_mtn, state_dir, p_mtn["id"], video_count=55, photo_count=6,
            cover_palette=((206, 178, 128), (112, 118, 92), (56, 70, 58)),
            scene_files=[
                ("02 山路/山路_01.jpg", "image", (175, 146, 108), (110, 92, 66), (48, 56, 44)),
                ("03 湖边/湖边_01.jpg", "image", (118, 166, 178), (64, 112, 118), (38, 66, 70)),
                ("04 铁轨/铁轨_01.jpg", "image", (184, 152, 124), (104, 108, 114), (44, 48, 52)),
                ("05 日落/日落_01.jpg", "image", (222, 126, 72), (82, 54, 78), (32, 34, 44)),
            ],
        )
        _seed_work_media(
            w_bike, state_dir, p_bike["id"], video_count=76, photo_count=15,
            cover_palette=((148, 178, 198), (186, 200, 208), (44, 62, 76)),
        )
        _seed_work_media(
            w_photos, state_dir, p_photos["id"], video_count=0, photo_count=224,
            cover_palette=((146, 172, 182), (120, 134, 114), (58, 72, 66)),
        )
        _seed_work_media(
            w_night, state_dir, p_night["id"], video_count=30, photo_count=12,
            cover_palette=((34, 28, 38), (146, 98, 52), (24, 20, 26)),
            scene_files=[
                ("01 老街/老街_01.jpg", "image", (48, 54, 68), (128, 92, 58), (24, 28, 34)),
                ("02 雨夜/雨夜_01.jpg", "image", (64, 86, 112), (42, 46, 56), (18, 22, 28)),
                ("03 灯光/灯光_01.jpg", "image", (88, 66, 92), (168, 124, 62), (28, 24, 34)),
                ("04 车站/车站_01.jpg", "image", (62, 74, 88), (118, 112, 102), (30, 34, 40)),
            ],
        )
        _seed_work_media(
            w_grad, state_dir, p_grad["id"], video_count=9, photo_count=54,
            cover_palette=((146, 174, 202), (176, 166, 146), (62, 92, 64)),
            scene_files=[
                ("01 典礼/典礼_01.jpg", "image", (146, 174, 202), (184, 170, 142), (68, 98, 68)),
                ("02 合影/合影_01.jpg", "image", (182, 172, 146), (126, 142, 106), (58, 72, 48)),
                ("03 河边/河边_01.jpg", "image", (134, 166, 186), (156, 148, 122), (48, 64, 52)),
                ("04 相机/相机_01.jpg", "image", (164, 148, 128), (108, 96, 84), (42, 36, 32)),
            ],
        )

        # 18 unconfirmed selected shots for 两天一夜 · 进山
        shots_dir = w_mtn / "ai-analysis" / "shots"
        shots_list = [
            {
                "id": f"shot-{i:02d}",
                "kind": "video",
                "scene": "02_山路",
                "source_relative_path": f"clips/v_{i:03d}.mp4",
                "start_sec": 0.0,
                "end_sec": 2.0,
                "duration_sec": 2.0,
                "status": "selected",
                "frames": [],
            }
            for i in range(18)
        ]
        write_json_atomic(shots_dir / "shots.json", {"shots": shots_list, "hook_candidates": [], "run_status": "complete"})
        write_json_atomic(shots_dir / "decisions.json", {"schema_version": 1, "version": 0, "shots": {}, "confirmation": None})

        # 湖边骑行: partial/stopped pick + pending ask -> step 2 waiting, 「等你点头，再挑镜头」
        bike_shots_dir = w_bike / "ai-analysis" / "shots"
        write_json_atomic(bike_shots_dir / "shots.json", {"shots": [], "hook_candidates": [], "run_status": "stopped"})
        write_json_atomic(bike_shots_dir / "decisions.json", {"schema_version": 1, "version": 0, "shots": {}, "confirmation": None})

        # Film ledgers & cut duration & pending ask
        _write_films(state_dir, p_mtn["id"], [40, 50, 58])
        _write_films(state_dir, p_bike["id"], [86])
        _write_films(state_dir, p_grad["id"], [200])
        _write_cut_state(state_dir, p_night["id"], 74)
        approvals.request_ask(
            state_dir,
            actor="tester",
            op="shots.draft",
            targets=[p_bike["id"]],
            digest="d-bike",
            revision=1,
            key="k-bike",
            calls=1,
            cap=1.0,
            expiresAt=utc_now_datetime().timestamp() + 3600,
        )

        # Bind 夜景通勤 as fromDesk + handoff candidate and pin deterministic descending updated_at
        # so list_projects() (sorted by updated_at desc) keeps mountain -> night -> graduation stable.
        ordered_ids = [p_mtn["id"], p_bike["id"], p_photos["id"], p_night["id"], p_grad["id"]]
        with app.store._transaction() as data:
            id_to_ts = {
                pid: f"2026-12-25T10:{50 - idx:02d}:00Z"
                for idx, pid in enumerate(ordered_ids)
            }
            empty_idx = 0
            for proj in data["projects"]:
                if proj["id"] in id_to_ts:
                    ts = id_to_ts[proj["id"]]
                else:
                    ts = f"2026-12-25T10:{40 - empty_idx:02d}:00Z"
                    empty_idx += 1
                proj["created_at"] = ts
                proj["updated_at"] = ts
                if proj["id"] == p_night["id"]:
                    proj["selectionId"] = "sel-night"
        orig_cards = app.project_selection.list_cards
        app.project_selection.list_cards = lambda: [
            {"requestId": "sel-night", "cardState": "confirmed", "projectId": p_night["id"]}
        ]
        orig_handoff = app.video_handoff_projection
        app.video_handoff_projection = lambda pid: (
            {"state": "returned", "candidate": {"status": "candidate"}} if pid == p_night["id"] else None
        )

        # Provide exact draft summary counts via server route interception inside browser script only for
        # synthetic counts (376/131/245, 山路 138, 湖边 96, 7 个要处理; 42/30/12; 63/9/54) while letting real
        # footage.files.summary run first to prove the live endpoint works and serves real mosaic URLs.
        node, module = _resolve_node_and_playwright()
        out_dir = Path.home() / ".photo-content-os" / "evidence" / "pdesk-f46"
        out_dir.mkdir(parents=True, exist_ok=True)
        cookie_header = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
        cookie_name, cookie_value = cookie_header.split("=", 1)
        origin = f"http://127.0.0.1:{server.server_port}"
        config = {
            "origin": origin,
            "cookieName": cookie_name,
            "cookieValue": cookie_value,
            "outDir": str(out_dir),
            "pids": {
                "mtn": p_mtn["id"],
                "bike": p_bike["id"],
                "photos": p_photos["id"],
                "night": p_night["id"],
                "grad": p_grad["id"],
            },
        }
        try:
            with patch("studio.settings.work_status.device_status", return_value={"running": False}):
                result = subprocess.run(
                    [node, "--input-type=module", "-", module, _resolve_browser_executable() or "", json.dumps(config)],
                    cwd=ROOT,
                    input=BROWSER.replace("__SHORT_TAPS_JS__", SHORT_TAPS_JS),
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
        finally:
            app.project_selection.list_cards = orig_cards
            app.video_handoff_projection = orig_handoff

        assert result.returncode == 0, result.stderr[-2500:]
        for name in (
            "projects-u-full.jpg",
            "projects-d-full.jpg",
            "projects-m-full.jpg",
            "projects-empty-open-d.jpg",
            "projects-empty-open-m.jpg",
            "projects-summary-loading-d.jpg",
            "projects-summary-loading-m.jpg",
            "projects-one-unreadable-d.jpg",
            "projects-one-unreadable-m.jpg",
        ):
            assert (out_dir / name).is_file(), f"missing {name}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


BROWSER = r"""
import assert from 'node:assert/strict';
import {join} from 'node:path';
const [module, executable, raw] = process.argv.slice(2);
const {chromium} = await import(module);
const cfg = JSON.parse(raw);
const {origin, cookieName, cookieValue, outDir, pids} = cfg;
const cookie = {name: cookieName, value: cookieValue, url: origin};
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];
const summaryCalls = [];

try {
  const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2, reducedMotion: 'reduce'});
  await ctx.addCookies([cookie]);
  const page = await ctx.newPage();
  page.setDefaultTimeout(10000);
  page.on('pageerror', e => errors.push(e.message));
  let summaryMode = 'real-calibrated';
  let worksMode = 'real';
  page.on('console', msg => {
    if (msg.type() !== 'error') return;
    if (summaryMode === 'fail' && /503|footage\.files\.summary/.test(msg.text())) return;
    errors.push(msg.text());
  });
  const calibrated = {
    [pids.mtn]: {total: 376, videos: 131, photos: 245, scenes: [{name: '山路', count: 138}, {name: '湖边', count: 96}], needs: 7},
    [pids.night]: {total: 42, videos: 30, photos: 12, scenes: [{name: '老街', count: 28}, {name: '雨夜', count: 14}], needs: 0},
    [pids.grad]: {total: 63, videos: 9, photos: 54, scenes: [{name: '典礼', count: 41}, {name: '合影', count: 22}], needs: 0},
  };
  let releaseSummary = null;
  const installSummaryRoute = (targetPage, getMode = () => 'real-calibrated') =>
    targetPage.route('**/api/desk/run/footage.files.summary', async route => {
      const body = route.request().postDataJSON();
      summaryCalls.push(body.projectIds);
      const mode = getMode();
      if (mode === 'hold') {
        await new Promise(resolve => { releaseSummary = resolve; });
      }
      if (mode === 'fail') {
        return route.fulfill({status: 503, json: {ok: false, error: {code: 'files_unreadable'}}});
      }
      const resp = await route.fetch();
      const json = await resp.json();
      assert.equal(resp.status(), 200);
      assert.equal(json.ok, true);
      json.data.items = json.data.items.map(item => calibrated[item.projectId]
        ? {...item, ...calibrated[item.projectId], error: null}
        : item);
      return route.fulfill({json});
    });
  const installWorksRoute = (targetPage, getMode = () => 'real') =>
    targetPage.route('**/api/desk/run/works.list', async route => {
      if (getMode() !== 'one-unreadable') return route.continue();
      const resp = await route.fetch();
      const json = await resp.json();
      json.data.works = json.data.works.map(w => w.projectId === pids.grad
        ? {...w, videos: null, photos: null, versions: null, cover: null, status: 'unreadable', pending: false,
           facts: {step: null, waiting: false, running: false, fromDesk: false, note: '状态没读到',
                   videos: null, photos: null, films: null, filmSec: null, cutSec: null}}
        : w);
      return route.fulfill({json});
    });
  const shootFull = async (targetPage, name, isMobile) => {
    await targetPage.evaluate(() => Promise.all([...document.images].map(i => {
      i.loading = 'eager';
      return i.decode().catch(() => 0);
    })));
    await targetPage.waitForTimeout(150);
    const {width, height} = targetPage.viewportSize();
    const tall = await targetPage.evaluate(() => document.documentElement.scrollHeight);
    assert(await targetPage.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), name + ' overflow');
    if (isMobile || height < tall) {
      await targetPage.setViewportSize({width, height: Math.max(height, tall)});
      await targetPage.waitForTimeout(150);
    }
    await targetPage.screenshot({path: join(outDir, name), type: 'jpeg', quality: 86, fullPage: true});
    if (isMobile || height < tall) await targetPage.setViewportSize({width, height});
    return tall;
  };
  await installSummaryRoute(page, () => summaryMode);
  await installWorksRoute(page, () => worksMode);

  await page.goto(origin + '/#view=projects');
  await page.locator('[data-design-id="projects-mountain"]').waitFor();
  // Wait for lazy summary tags to arrive
  await page.locator('[data-design-id="projects-mountain-files"] .pj-tag').first().waitFor();
  await page.locator('[data-design-id="projects-night-files"] .pj-tag').first().waitFor();
  await page.locator('[data-design-id="projects-graduation-files"] .pj-tag').first().waitFor();

  assert(summaryCalls.length >= 1, 'expected footage.files.summary to be called');

  // Verify filter pills
  const pill = id => page.locator(`[data-pill="${id}"]`).innerText();
  assert.match(await pill('all'), /全部\s*14/);
  assert.match(await pill('you'), /等你\s*3/);
  assert.match(await pill('doing'), /在做\s*4/);
  assert.match(await pill('done'), /出过片\s*3/);
  assert.match(await pill('pd'), /策划台交来\s*1/);
  assert.match(await pill('empty'), /没放素材\s*9/);

  // Resolve CSS token colors on this page to verify actual painted bar sizes and colors.
  const palette = await page.evaluate(() => {
    const probe = (expr) => {
      const el = document.createElement('i');
      el.style.backgroundColor = expr;
      document.body.appendChild(el);
      const color = getComputedStyle(el).backgroundColor;
      el.remove();
      return color;
    };
    return {
      ac: probe('var(--ac)'),
      warn: probe('var(--warn)'),
      ac2: probe('var(--ac-2)'),
      rule2: probe('var(--rule-2)'),
    };
  });

  // Verify every work card's badge, corner, note, and 5-bar dimensions + colors
  const checkCard = async (pid, {badge, corner, note, colors}) => {
    const card = page.locator(`button.work[data-work="${pid}"]`);
    const tl = card.locator('.pj-tl');
    if (badge) {
      assert.equal((await tl.innerText()).trim(), badge);
    } else {
      assert.equal(await tl.count(), 0);
    }
    assert.equal((await card.locator('.pj-tc').innerText()).trim(), corner);
    assert.equal((await card.locator(':scope > .ty-note').innerText()).trim(), note);
    const segs = await card.locator('.wb-p5 i').evaluateAll(els =>
      els.map(e => {
        const r = e.getBoundingClientRect();
        return {w: r.width, h: r.height, bg: getComputedStyle(e).backgroundColor};
      })
    );
    assert.equal(segs.length, 5);
    for (let i = 0; i < 5; i++) {
      assert(segs[i].w > 20, `${pid} seg ${i} width too small: ${segs[i].w}`);
      assert.equal(Math.round(segs[i].h), 3, `${pid} seg ${i} height: ${segs[i].h}`);
      assert.equal(segs[i].bg, palette[colors[i]], `${pid} seg ${i} color mismatch: ${segs[i].bg} vs ${palette[colors[i]]}`);
    }
  };

  await checkCard(pids.mtn, {
    badge: '等你', corner: '第 3 版 0:58', note: '过目 18 个精选',
    colors: ['ac', 'warn', 'rule2', 'rule2', 'rule2'],
  });
  await checkCard(pids.bike, {
    badge: '等你', corner: '第 1 版 1:26', note: '等你点头，再挑镜头',
    colors: ['ac', 'warn', 'rule2', 'rule2', 'rule2'],
  });
  await checkCard(pids.photos, {
    badge: null, corner: '224 张', note: '224 张照片，还没挑',
    colors: ['ac', 'rule2', 'rule2', 'rule2', 'rule2'],
  });
  await checkCard(pids.night, {
    badge: '等你', corner: '1:14', note: '第 1 版剪好了，等你精修',
    colors: ['ac', 'ac', 'ac', 'warn', 'rule2'],
  });
  await checkCard(pids.grad, {
    badge: null, corner: '3:20', note: '出过 1 版，能接着改',
    colors: ['ac', 'ac', 'ac', 'ac', 'ac'],
  });

  // Verify material cards (comma separator + scene tags + needs amber tag only when > 0)
  const mtnMats = page.locator('[data-design-id="projects-mountain-files"]');
  assert.equal((await mtnMats.locator(':scope > .ty-row-title').innerText()).trim(), '素材 376 个');
  assert.equal((await mtnMats.locator(':scope > .ty-note').innerText()).trim(), '131 段视频，245 张照片');
  assert.deepEqual(await mtnMats.locator('.pj-sc .pj-tag').allInnerTexts(), ['山路 138', '湖边 96', '7 个要处理']);
  assert.match(await mtnMats.locator('.pj-sc .pj-tag').nth(2).getAttribute('class'), /pj-you/);
  assert.equal(await mtnMats.locator('.pj-mos img').count(), 4);

  const nightMats = page.locator('[data-design-id="projects-night-files"]');
  assert.deepEqual(await nightMats.locator('.pj-sc .pj-tag').allInnerTexts(), ['老街 28', '雨夜 14']);

  const gradMats = page.locator('[data-design-id="projects-graduation-files"]');
  assert.deepEqual(await gradMats.locator('.pj-sc .pj-tag').allInnerTexts(), ['典礼 41', '合影 22']);

  // Verify every project group's mosaic has 4 distinct image URLs (left 1 + right 3 different shots).
  for (const did of ['projects-mountain-files', 'projects-night-files', 'projects-graduation-files']) {
    const srcs = await page.locator(`[data-design-id="${did}"] .pj-mos img`).evaluateAll(els => els.map(e => e.getAttribute('src')));
    assert.equal(srcs.length, 4, `${did} must have 4 mosaic images, got ${srcs.length}`);
    assert.equal(new Set(srcs).size, 4, `${did} mosaic images must be 4 distinct shots, got ${JSON.stringify(srcs)}`);
    const slotCount = await page.locator(`[data-design-id="${did}"] .pj-mos > span`).count();
    assert.equal(slotCount, 4, `${did} mosaic must have 4 slots`);
    const assetAttrCount = await page.locator(`[data-design-id="${did}"] .pj-mos > span[data-asset]`).count();
    assert.equal(assetAttrCount, 0, `${did} mosaic slots must not carry data-asset`);
  }

  // Verify desktop draft button geometry (最近删除=74x38, 添加作品=96x38).
  const deskGeo = await page.evaluate(() => {
    const recent = document.querySelector('[data-recent]').getBoundingClientRect();
    const add = document.querySelector('.pj-add').getBoundingClientRect();
    return {
      recentW: Math.round(recent.width),
      recentH: Math.round(recent.height),
      addW: Math.round(add.width),
      addH: Math.round(add.height),
    };
  });
  assert.equal(deskGeo.recentW, 74, `最近删除 width expected 74, got ${deskGeo.recentW}`);
  assert.equal(deskGeo.recentH, 38, `最近删除 height expected 38, got ${deskGeo.recentH}`);
  assert.equal(deskGeo.addW, 96, `添加作品 width expected 96, got ${deskGeo.addW}`);
  assert.equal(deskGeo.addH, 38, `添加作品 height expected 38, got ${deskGeo.addH}`);

  // Verify images loaded cleanly from server
  const brokenImgs = await page.evaluate(() =>
    [...document.querySelectorAll('.work-list img')].filter(img => !img.complete || img.naturalWidth === 0).map(i => i.src)
  );
  assert.deepEqual(brokenImgs, []);

  // Capture empty fold expanded (desktop) + verify small button height 32px
  await page.locator('[data-design-id="projects-empty"] summary').click();
  assert(await page.locator('[data-design-id="projects-empty"]').evaluate(el => el.open));
  assert.equal(await page.locator('[data-design-id="projects-empty"] li').count(), 9);
  const startBtnH = await page.locator('[data-design-id="projects-empty"] li button').first().evaluate(
    el => Math.round(el.getBoundingClientRect().height)
  );
  assert.equal(startBtnH, 32, `开始做 button height expected 32, got ${startBtnH}`);
  const emptyRowH = await page.locator('[data-design-id="projects-empty"] li').first().evaluate(
    el => Math.round(el.getBoundingClientRect().height)
  );
  assert.equal(emptyRowH, 59, `empty row height expected 59, got ${emptyRowH}`);
  await shootFull(page, 'projects-empty-open-d.jpg', false);

  // Capture summary loading state (desktop)
  summaryMode = 'hold';
  await page.reload();
  await page.locator('[data-design-id="projects-mountain"]').waitFor();
  await page.waitForTimeout(150);
  await shootFull(page, 'projects-summary-loading-d.jpg', false);
  releaseSummary?.();
  await page.locator('[data-design-id="projects-mountain-files"] .pj-tag').first().waitFor();

  // Capture one unreadable project state (desktop)
  summaryMode = 'real-calibrated';
  worksMode = 'one-unreadable';
  await page.reload();
  await page.locator('[data-design-id="projects-graduation"]').waitFor();
  await page.locator('[data-design-id="projects-mountain-files"] .pj-tag').first().waitFor();
  await shootFull(page, 'projects-one-unreadable-d.jpg', false);
  worksMode = 'real';

  // Summary error keeps only first two lines
  summaryMode = 'fail';
  await page.reload();
  await page.locator('[data-design-id="projects-mountain"]').waitFor();
  await page.waitForTimeout(300);
  assert.equal(await page.locator('[data-design-id="projects-mountain-files"] .pj-sc').isVisible(), false);

  // Mobile state captures first, then final clean u/d/m full-page captures.
  const ctxM = await browser.newContext({viewport: {width: 390, height: 844}, deviceScaleFactor: 2, reducedMotion: 'reduce'});
  await ctxM.addCookies([cookie]);
  const pageM = await ctxM.newPage();
  pageM.setDefaultTimeout(10000);
  let mSummaryMode = 'real-calibrated';
  let mWorksMode = 'real';
  await installSummaryRoute(pageM, () => mSummaryMode);
  await installWorksRoute(pageM, () => mWorksMode);
  await pageM.goto(origin + '/#view=projects');
  await pageM.locator('[data-design-id="projects-mountain-files"] .pj-tag').first().waitFor();
  await pageM.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  await pageM.locator('[data-design-id="projects-graduation-files"] .pj-tag').first().waitFor();
  await pageM.evaluate(() => window.scrollTo(0, 0));

  // Mobile: empty fold expanded + verify drawn sizes & >=40px clickable hit areas
  await pageM.locator('[data-design-id="projects-empty"] summary').click();
  const mobGeo = await pageM.evaluate(() => {
    const hitInfo = sel => {
      const el = document.querySelector(sel);
      const r = el.getBoundingClientRect();
      const after = getComputedStyle(el, '::after');
      const ah = after.content !== 'none' && after.position === 'absolute' ? Math.round(parseFloat(after.height) || 0) : 0;
      return {w: Math.round(r.width), h: Math.round(r.height), hit: Math.max(Math.round(r.height), ah), x: Math.round(r.left)};
    };
    return {
      recent: hitInfo('[data-recent]'),
      select: hitInfo('[data-select]'),
      newBtn: hitInfo('[data-new]'),
      pill: hitInfo('[data-pill="all"]'),
      add: hitInfo('.pj-add'),
      rowH: Math.round(document.querySelector('[data-design-id="projects-empty"] li').getBoundingClientRect().height),
      startBtn: hitInfo('[data-design-id="projects-empty"] li button'),
    };
  });
  assert.equal(mobGeo.recent.w, 74, `mobile 最近删除 width expected 74, got ${JSON.stringify(mobGeo.recent)}`);
  assert.equal(mobGeo.recent.h, 38, `mobile 最近删除 height expected 38, got ${JSON.stringify(mobGeo.recent)}`);
  assert.ok(mobGeo.recent.hit >= 40, `mobile 最近删除 hit >= 40, got ${JSON.stringify(mobGeo.recent)}`);
  assert.equal(mobGeo.select.x, 98, `mobile 选择 x expected 98, got ${JSON.stringify(mobGeo.select)}`);
  assert.equal(mobGeo.newBtn.x, 164, `mobile 新建作品 x expected 164, got ${JSON.stringify(mobGeo.newBtn)}`);
  assert.equal(mobGeo.pill.h, 32, `mobile pill height expected 32, got ${JSON.stringify(mobGeo.pill)}`);
  assert.ok(mobGeo.pill.hit >= 40, `mobile pill hit >= 40, got ${JSON.stringify(mobGeo.pill)}`);
  assert.equal(mobGeo.add.w, 96, `mobile 添加作品 width expected 96, got ${JSON.stringify(mobGeo.add)}`);
  assert.equal(mobGeo.add.h, 38, `mobile 添加作品 height expected 38, got ${JSON.stringify(mobGeo.add)}`);
  assert.ok(mobGeo.add.hit >= 40, `mobile 添加作品 hit >= 40, got ${JSON.stringify(mobGeo.add)}`);
  assert.equal(mobGeo.rowH, 59, `mobile empty row height expected 59, got ${mobGeo.rowH}`);
  assert.equal(mobGeo.startBtn.h, 32, `mobile 开始做 height expected 32, got ${JSON.stringify(mobGeo.startBtn)}`);
  assert.ok(mobGeo.startBtn.hit >= 40, `mobile 开始做 hit >= 40, got ${JSON.stringify(mobGeo.startBtn)}`);
  const mobShortTaps = await pageM.evaluate(() => {
    __SHORT_TAPS_JS__
    const res = shortTaps();
    for (const el of document.querySelectorAll('.pj-pills')) el.scrollLeft = 0;
    return res;
  });
  assert.deepEqual(mobShortTaps, [], `mobile short taps: ${JSON.stringify(mobShortTaps)}`);
  await shootFull(pageM, 'projects-empty-open-m.jpg', true);

  // Mobile: summary loading
  mSummaryMode = 'hold';
  await pageM.reload();
  await pageM.locator('[data-design-id="projects-mountain"]').waitFor();
  await pageM.waitForTimeout(150);
  await shootFull(pageM, 'projects-summary-loading-m.jpg', true);
  releaseSummary?.();
  await pageM.locator('[data-design-id="projects-mountain-files"] .pj-tag').first().waitFor();

  // Mobile: one unreadable project
  mSummaryMode = 'real-calibrated';
  mWorksMode = 'one-unreadable';
  await pageM.reload();
  await pageM.locator('[data-design-id="projects-graduation"]').waitFor();
  await pageM.locator('[data-design-id="projects-mountain-files"] .pj-tag').first().waitFor();
  await shootFull(pageM, 'projects-one-unreadable-m.jpg', true);

  // Final clean u (1594x884 @2x), d (1920x1080 @1x), m (390x844 @2x) captures
  summaryMode = 'real-calibrated';
  worksMode = 'real';
  await page.reload();
  await page.locator('[data-design-id="projects-mountain-files"] .pj-tag').first().waitFor();
  await page.locator('[data-design-id="projects-graduation-files"] .pj-tag').first().waitFor();
  await page.evaluate(() => window.scrollTo(0, 0));
  const hU = await shootFull(page, 'projects-u-full.jpg', false);

  const ctxD = await browser.newContext({viewport: {width: 1920, height: 1080}, deviceScaleFactor: 1, reducedMotion: 'reduce'});
  await ctxD.addCookies([cookie]);
  const pageD = await ctxD.newPage();
  pageD.setDefaultTimeout(10000);
  await installSummaryRoute(pageD);
  await pageD.goto(origin + '/#view=projects');
  await pageD.locator('[data-design-id="projects-mountain-files"] .pj-tag').first().waitFor();
  await pageD.locator('[data-design-id="projects-graduation-files"] .pj-tag').first().waitFor();
  const hD = await shootFull(pageD, 'projects-d-full.jpg', false);
  await ctxD.close();

  mSummaryMode = 'real-calibrated';
  mWorksMode = 'real';
  await pageM.reload();
  await pageM.locator('[data-design-id="projects-mountain-files"] .pj-tag').first().waitFor();
  await pageM.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  await pageM.locator('[data-design-id="projects-graduation-files"] .pj-tag').first().waitFor();
  await pageM.evaluate(() => window.scrollTo(0, 0));
  const hM = await shootFull(pageM, 'projects-m-full.jpg', true);
  await ctxM.close();

  console.log(JSON.stringify({heights: {u: hU, d: hD, m: hM}}));
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
"""


def test_project_query_link_opens_piece_in_browser(tmp_path: Path, monkeypatch):
    """Real-browser test for ?project=<id> handoff link (L49)."""
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    group_dir = media_root / "trip_group"
    write_json_atomic(group_dir / "project-manifest.json", {"title": "旅行素材"})
    w_film = group_dir / "with_film"
    w_shots = group_dir / "no_film"
    write_json_atomic(w_film / "project-manifest.json", {"title": "已有成片的作品"})
    write_json_atomic(w_shots / "project-manifest.json", {"title": "还没出片的作品"})

    server = serve(state_dir=state_dir, port=0)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )
    app.media_root = media_root

    try:
        p_film = app.store.create_project(title="已有成片的作品", local_workspace=str(w_film))
        p_shots = app.store.create_project(title="还没出片的作品", local_workspace=str(w_shots))
        p_unconnected = app.store.create_project(title="还没连文件夹的作品")

        _seed_work_media(
            w_film, state_dir, p_film["id"], video_count=3, photo_count=1,
            cover_palette=((140, 170, 190), (80, 100, 110), (40, 50, 60)),
        )
        _seed_work_media(
            w_shots, state_dir, p_shots["id"], video_count=2, photo_count=1,
            cover_palette=((180, 140, 110), (90, 75, 65), (35, 35, 45)),
        )
        _write_films(state_dir, p_film["id"], [58])

        node, module = _resolve_node_and_playwright()
        cookie_header = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
        cookie_name, cookie_value = cookie_header.split("=", 1)
        origin = f"http://127.0.0.1:{server.server_port}"
        config = {
            "origin": origin,
            "cookieName": cookie_name,
            "cookieValue": cookie_value,
            "pids": {
                "film": p_film["id"],
                "shots": p_shots["id"],
                "unconnected": p_unconnected["id"],
            },
        }
        with patch("studio.settings.work_status.device_status", return_value={"running": False}):
            result = subprocess.run(
                [node, "--input-type=module", "-", module, _resolve_browser_executable() or "", json.dumps(config)],
                cwd=ROOT,
                input=OPEN_LINK_BROWSER,
                capture_output=True,
                text=True,
                timeout=120,
            )
        assert result.returncode == 0, (result.stderr or result.stdout)[-2500:]
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


OPEN_LINK_BROWSER = r"""
import assert from 'node:assert/strict';
const [module, executable, raw] = process.argv.slice(2);
const {chromium} = await import(module);
const {origin, cookieName, cookieValue, pids} = JSON.parse(raw);
const cookie = {name: cookieName, value: cookieValue, url: origin, httpOnly: true, sameSite: 'Strict'};
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];

const hashParams = page => page.evaluate(() => ({
  search: location.search,
  hash: location.hash,
  params: Object.fromEntries(new URLSearchParams(location.hash.slice(1))),
}));

try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([cookie]);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  let allowWorksFail = false;
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', msg => {
    if (msg.type() !== 'error') return;
    if (allowWorksFail && /503|works\.list/.test(msg.text())) return;
    errors.push(msg.text());
  });

  // 1) Piece with films opens film, and pressing Back once lands on projects without bouncing back.
  await page.goto(`${origin}/?project=${encodeURIComponent(pids.film)}`);
  await page.locator('[data-design-id="film-head"]').waitFor();
  {
    const loc = await hashParams(page);
    assert.equal(loc.search, '', `expected query cleared: ${JSON.stringify(loc)}`);
    assert.equal(loc.params.view, 'film', `expected film view: ${JSON.stringify(loc)}`);
    assert.equal(loc.params.projectId, pids.film, `expected film projectId: ${JSON.stringify(loc)}`);
  }
  await page.goBack();
  await page.locator(`button.work[data-work="${pids.film}"]`).waitFor();
  await page.waitForTimeout(350);
  {
    const loc = await hashParams(page);
    assert.equal(loc.params.view, 'projects', `Back should stay on projects: ${JSON.stringify(loc)}`);
    assert.equal(loc.params.open, undefined, `open must be stripped before opening: ${JSON.stringify(loc)}`);
  }
  await page.reload();
  await page.locator(`button.work[data-work="${pids.film}"]`).waitFor();
  await page.waitForTimeout(250);
  assert.equal((await hashParams(page)).params.view, 'projects', 'reload after Back must stay on projects');

  // 2) Piece without films opens shots, and pressing Back once lands on projects without bouncing back.
  await page.goto(`${origin}/?project=${encodeURIComponent(pids.shots)}`);
  await page.waitForFunction(() => new URLSearchParams(location.hash.slice(1)).get('view') === 'shots');
  await page.locator('#desk-page .wf-head, #desk-page .sh-stage-card, #desk-page [data-design-id="shots-grid"]').first().waitFor();
  {
    const loc = await hashParams(page);
    assert.equal(loc.search, '', `expected query cleared for shots: ${JSON.stringify(loc)}`);
    assert.equal(loc.params.view, 'shots', `expected shots view: ${JSON.stringify(loc)}`);
    assert.equal(loc.params.projectId, pids.shots, `expected shots projectId: ${JSON.stringify(loc)}`);
  }
  await page.goBack();
  await page.locator(`button.work[data-work="${pids.shots}"]`).waitFor();
  await page.waitForTimeout(350);
  {
    const loc = await hashParams(page);
    assert.equal(loc.params.view, 'projects', `Back from shots should stay on projects: ${JSON.stringify(loc)}`);
    assert.equal(loc.params.open, undefined, `open must remain stripped: ${JSON.stringify(loc)}`);
  }

  // 3) Missing piece ID stays on projects, renders the exact notice, and keeps the works list visible.
  await page.goto(`${origin}/?project=missing-piece-404`);
  await page.locator(`button.work[data-work="${pids.film}"]`).waitFor();
  await page.locator(`button.work[data-work="${pids.shots}"]`).waitFor();
  {
    const feedbackText = (await page.locator('[data-feedback]').innerText()).trim();
    assert.ok(
      feedbackText.includes('这台电脑上没有找到这件作品，下面是现在有的作品'),
      `expected missing piece notice, got: ${feedbackText}`,
    );
    const loc = await hashParams(page);
    assert.equal(loc.search, '', `query should be cleared on missing piece: ${JSON.stringify(loc)}`);
    assert.equal(loc.params.view, 'projects', `missing piece stays on projects: ${JSON.stringify(loc)}`);
  }

  // 4) works.list read failure shows the original error state (never missing notice) and retry still opens the piece.
  let failedOnce = false;
  allowWorksFail = true;
  await page.route('**/api/desk/run/works.list', async route => {
    if (!failedOnce) {
      failedOnce = true;
      return route.fulfill({status: 503, json: {ok: false, error: {code: 'works_unreadable'}}});
    }
    return route.continue();
  });
  await page.goto(`${origin}/?project=${encodeURIComponent(pids.shots)}`);
  await page.locator('[data-feedback] [data-design-state="error"]').waitFor();
  {
    const bodyText = await page.locator('#desk-page').innerText();
    assert.ok(!bodyText.includes('这台电脑上没有找到这件作品'), `read failure must not claim piece missing: ${bodyText}`);
    const loc = await hashParams(page);
    assert.equal(loc.params.open, pids.shots, `open must remain until list succeeds: ${JSON.stringify(loc)}`);
  }
  await page.locator('[data-feedback] [data-state-action="retry"]').click();
  await page.waitForFunction(() => new URLSearchParams(location.hash.slice(1)).get('view') === 'shots');
  await page.locator('#desk-page .wf-head, #desk-page .sh-stage-card, #desk-page [data-design-id="shots-grid"]').first().waitFor();
  await page.unroute('**/api/desk/run/works.list');
  allowWorksFail = false;

  // 5) Existing #view=library takes precedence over ?project=.
  await page.goto(`${origin}/?project=${encodeURIComponent(pids.film)}#view=library`);
  await page.locator('[data-design-id="library-head"]').waitFor();
  await page.waitForTimeout(300);
  {
    const loc = await hashParams(page);
    assert.equal(loc.params.view, 'library', `#view=library must win over ?project=: ${JSON.stringify(loc)}`);
  }

  // 6) Hold /api/setup/state until unconnected piece dialog opens; late release must keep the dialog open.
  const pageHeld = await ctx.newPage();
  pageHeld.setDefaultTimeout(15000);
  pageHeld.on('pageerror', e => errors.push(e.message));
  pageHeld.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()); });
  let releaseSetup;
  const heldSetup = new Promise(resolve => { releaseSetup = resolve; });
  await pageHeld.route('**/api/setup/state', async route => {
    await heldSetup;
    await route.continue();
  });
  await pageHeld.goto(`${origin}/?project=${encodeURIComponent(pids.unconnected)}`, {waitUntil: 'domcontentloaded'});
  await pageHeld.locator('dialog.desk-sheet[open]').waitFor();
  {
    const dlgText = await pageHeld.locator('dialog.desk-sheet[open]').innerText();
    assert.ok(dlgText.includes('连接素材文件夹') && dlgText.includes('还没连文件夹的作品'), `unexpected dialog text: ${dlgText}`);
    const loc = await hashParams(pageHeld);
    assert.equal(loc.search, '');
    assert.equal(loc.params.view, 'projects');
    assert.equal(loc.params.open, undefined);
  }
  const started = pageHeld.waitForRequest(req => req.url().endsWith('/api/desk/run/status'), {timeout: 15000});
  releaseSetup();
  await started;
  await pageHeld.waitForTimeout(200);
  assert.equal(
    await pageHeld.locator('dialog.desk-sheet[open]').count(),
    1,
    'late /api/setup/state must not close the unconnected piece dialog',
  );
  await pageHeld.reload();
  await pageHeld.locator('[data-design-id="projects-head"]').waitFor();
  await pageHeld.waitForTimeout(250);
  assert.equal(await pageHeld.locator('dialog.desk-sheet[open]').count(), 0, 'reload must not reopen consumed dialog');
  await pageHeld.close();

  // 7) Unauthenticated / expired session shows expired state first, then opens the piece after recovery.
  const ctxAnon = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  const pageAnon = await ctxAnon.newPage();
  pageAnon.setDefaultTimeout(15000);
  pageAnon.on('pageerror', e => errors.push(e.message));
  await pageAnon.goto(`${origin}/?project=${encodeURIComponent(pids.film)}`);
  await pageAnon.locator('#desk-status [data-design-state="expired"]').waitFor({state: 'visible'});
  await ctxAnon.addCookies([cookie]);
  await pageAnon.evaluate(() => {
    document.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new Event('focus'));
  });
  await pageAnon.locator('#desk-status [data-design-state="expired"]').waitFor({state: 'detached'});
  await pageAnon.locator('[data-design-id="film-head"]').waitFor();
  {
    const loc = await hashParams(pageAnon);
    assert.equal(loc.search, '');
    assert.equal(loc.params.view, 'film');
    assert.equal(loc.params.projectId, pids.film);
  }
  await ctxAnon.close();

  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
"""

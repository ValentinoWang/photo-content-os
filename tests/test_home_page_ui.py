"""F47: Real-server browser tests and visual captures for the refined Studio home page."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
from threading import Thread
from unittest.mock import Mock
import zlib

from _support import TAP_HEIGHT_JS
from scripts.atomic_write import atomic_write_bytes, atomic_write_text, write_json_atomic
from studio.desk import approvals
from studio.roughcut import film_store
from studio.server import serve
from studio.settings import work_status

ROOT = Path(__file__).resolve().parents[1]
TAIPEI = timezone(timedelta(hours=8))

EMPTY_TITLES = [
    "预览联测",
    "为什么我不再追热点",
    "新手剪口播的三个坑",
    "断更一个月的复盘",
    "路演前的 24 小时",
    "一个人怎么拍两个机位",
    "把五分半剪成 74 秒",
    "周报里不该写的三件事",
    "租房改造第一周",
]

SHOT_DURATIONS = [
    3.8, 3.2, 4.9, 3.1, 4.0, 3.4, 2.8, 3.6, 3.2,
    3.9, 2.5, 3.1, 4.3, 3.0, 3.7, 3.3, 3.0, 3.0,
]


def _make_png(width: int, height: int, sky_top: tuple[int, int, int],
              sky_bot: tuple[int, int, int], ridge: tuple[int, int, int],
              water: tuple[int, int, int] | None = None,
              sun: tuple[float, float, float] | None = None) -> bytes:
    """Create a bright synthetic landscape PNG without external imaging libraries."""
    import math

    rows = bytearray()
    for y in range(height):
        rows.append(0)
        ty = y / max(1, height - 1)
        for x in range(width):
            tx = x / max(1, width - 1)
            # Smooth bright sky gradient.
            r = sky_top[0] + (sky_bot[0] - sky_top[0]) * ty
            g = sky_top[1] + (sky_bot[1] - sky_top[1]) * ty
            b = sky_top[2] + (sky_bot[2] - sky_top[2]) * ty
            if sun is not None:
                sx, sy, sr = sun
                dist = math.hypot((tx - sx) * 1.6, ty - sy)
                if dist < sr * 2.2:
                    glow = max(0.0, 1.0 - dist / (sr * 2.2)) ** 2
                    r += (255 - r) * glow * 0.78
                    g += (246 - g) * glow * 0.72
                    b += (214 - b) * glow * 0.55
            # Distant sunlit hill ridge.
            far_y = 0.50 - 0.14 * math.sin(tx * 3.1 + 0.5) - 0.05 * math.cos(tx * 7.2)
            # Closer foreground ridge / shoreline.
            near_y = 0.66 - 0.11 * math.sin(tx * 2.6 + 2.1) - 0.03 * math.sin(tx * 9.0)
            if ty > far_y and ty <= near_y:
                shade = 0.88 + 0.12 * (1.0 - (ty - far_y) / max(0.01, near_y - far_y))
                r = (ridge[0] * 0.75 + sky_bot[0] * 0.25) * shade
                g = (ridge[1] * 0.75 + sky_bot[1] * 0.25) * shade
                b = (ridge[2] * 0.75 + sky_bot[2] * 0.25) * shade
            elif ty > near_y:
                if water is not None and ty > 0.74:
                    wt = (ty - 0.74) / 0.26
                    shimmer = 0.06 * math.sin(tx * 28.0 + ty * 45.0)
                    r = water[0] * (1.0 - wt * 0.16) + 255 * max(0.0, shimmer)
                    g = water[1] * (1.0 - wt * 0.12) + 255 * max(0.0, shimmer)
                    b = water[2] * (1.0 - wt * 0.08) + 255 * max(0.0, shimmer)
                else:
                    shade = 0.74 + 0.22 * (1.0 - (ty - near_y) / max(0.01, 1.0 - near_y))
                    r = ridge[0] * shade
                    g = ridge[1] * shade
                    b = ridge[2] * shade
            rows.extend((
                max(0, min(255, int(r))),
                max(0, min(255, int(g))),
                max(0, min(255, int(b))),
            ))

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(rows))) + chunk(b"IEND", b"")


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


def _write_films(state_dir: Path, pid: str, duration_sec: int):
    project_dir = film_store._safe_project_dir(state_dir, pid)
    write_json_atomic(
        project_dir / "films.json",
        {
            "schema": "studio.films.v1",
            "projectId": pid,
            "currentVersionId": "v1",
            "finalVersionId": None,
            "lastUpdatedAt": "2026-12-25T10:00:00Z",
            "versions": [
                {
                    "versionId": "v1",
                    "versionNumber": 1,
                    "label": "第 1 版",
                    "state": "ready",
                    "durationSeconds": duration_sec,
                }
            ],
        },
    )


def _write_cut_state(state_dir: Path, pid: str, duration_sec: float):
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


def _seed_home_fixture(app, state_dir: Path, media_root: Path):
    """Seed the exact draft scenario with synthetic media and real state files."""
    specs = [
        ("mountain", "两天一夜 · 进山", 55, 6, "review", 0, True),
        ("bike", "湖边骑行 · 第一视角", 76, 0, "not_started", 0, False),
        ("night", "夜景通勤", 24, 6, "not_started", 0, True),
        ("grad", "典礼 · 从早到晚", 9, 54, "not_started", 1, False),
        ("photos", "沿路照片补充包", 0, 224, "not_started", 0, False),
    ]
    created: dict[str, dict] = {}
    for slug, title, _v, _p, _st, _ver, _desk in specs:
        ws = media_root / slug
        ws.mkdir(parents=True, exist_ok=True)
        proj = app.store.create_project(title=title, local_workspace=str(ws))
        created[slug] = proj
    # Mark 夜景通勤 as fromDesk
    with app.store._transaction() as data:
        for proj in data["projects"]:
            if proj["id"] == created["night"]["id"]:
                proj["selectionId"] = "sel-night-card"

    for title in EMPTY_TITLES:
        ws = media_root / f"empty_{abs(hash(title)) % 100000}"
        ws.mkdir(parents=True, exist_ok=True)
        app.store.create_project(title=title, local_workspace=str(ws))

    _write_cut_state(state_dir, created["night"]["id"], 74.0)
    _write_films(state_dir, created["grad"]["id"], 200)

    # Real pending ask (1.2 元) targeting 湖边骑行
    now_ts = datetime.now(timezone.utc).timestamp()
    approvals.request_ask(
        state_dir,
        actor="claude-code",
        op="shots.draft",
        targets=[{"projectId": created["bike"]["id"]}],
        digest="d-bike-1",
        revision=1,
        key="k-bike-1",
        calls=24,
        cap=1.2,
        expiresAt=now_ts + 3600,
    )

    # Yesterday 21:00 Asia/Taipei -> "昨晚"
    yesterday_21 = (datetime.now(TAIPEI) - timedelta(days=1)).replace(hour=21, minute=0, second=0, microsecond=0)
    finished_iso = yesterday_21.astimezone(timezone.utc).isoformat()

    pieces = [
        dict(
            id=created["mountain"]["id"],
            title="两天一夜 · 进山",
            videos=55,
            photos=6,
            versions=0,
            pending=True,
            status="review",
            cover=f"/api/review/pieces/{created['mountain']['id']}/media/photo/cover",
            group_id="g-main",
            group_title="在做的作品",
        ),
        dict(
            id=created["bike"]["id"],
            title="湖边骑行 · 第一视角",
            videos=76,
            photos=0,
            versions=0,
            pending=False,
            status="not_started",
            cover=f"/api/review/pieces/{created['bike']['id']}/media/photo/cover",
            group_id="g-main",
            group_title="在做的作品",
        ),
        dict(
            id=created["night"]["id"],
            title="夜景通勤",
            videos=24,
            photos=6,
            versions=0,
            pending=False,
            status="not_started",
            cover=f"/api/review/pieces/{created['night']['id']}/media/photo/cover",
            group_id="g-main",
            group_title="在做的作品",
        ),
        dict(
            id=created["grad"]["id"],
            title="典礼 · 从早到晚",
            videos=9,
            photos=54,
            versions=1,
            pending=False,
            status="not_started",
            cover=f"/api/review/pieces/{created['grad']['id']}/media/photo/cover",
            group_id="g-main",
            group_title="在做的作品",
        ),
        dict(
            id=created["photos"]["id"],
            title="沿路照片补充包",
            videos=0,
            photos=224,
            versions=0,
            pending=False,
            status="not_started",
            cover=f"/api/review/pieces/{created['photos']['id']}/media/photo/cover",
            group_id="g-main",
            group_title="在做的作品",
        ),
    ]
    empty_by_title = {p["title"]: p for p in app.store.list_projects() if p["title"] in EMPTY_TITLES}
    for title in EMPTY_TITLES:
        p = empty_by_title[title]
        pieces.append(
            dict(
                id=p["id"],
                title=p["title"],
                videos=0,
                photos=0,
                versions=0,
                pending=False,
                status="not_started",
                cover=None,
                group_id="g-empty",
                group_title="空作品",
            )
        )

    shots_payload = {
        "confirmed": False,
        "partial": False,
        "duration": round(sum(SHOT_DURATIONS), 3),
        "progress": {"status": "complete", "finished_at": finished_iso},
        "selected": [f"s{i}" for i in range(18)],
        "shots": [
            {
                "id": f"s{i}",
                "status": "selected",
                "duration": SHOT_DURATIONS[i],
                "frames": [f"/api/review/pieces/{created['mountain']['id']}/media/frame/s{i}-0"],
            }
            for i in range(18)
        ],
    }

    cards = [
        {
            "requestId": "sel-night-card",
            "cardState": "pending",
            "projectId": created["night"]["id"],
            "title": "夜景通勤",
            "defaultTitle": "夜景通勤",
            "note": "策划台改了 2 句稿子",
            "workRevision": 3,
            "expiresAt": now_ts + 86400,
            "cover": f"/api/review/pieces/{created['night']['id']}/media/photo/cover",
        },
        {
            "requestId": "sel-night-bound",
            "cardState": "confirmed",
            "projectId": created["night"]["id"],
        },
    ]

    app.review_catalog_projection = Mock(return_value={"pieces": pieces})
    app.media_review.shots = Mock(return_value=shots_payload)
    app.project_selection.list_cards = Mock(return_value=cards)
    app.project_selection.list_pending = Mock(return_value=[cards[0]])
    app.video_handoff_projection = Mock(
        side_effect=lambda pid: {"state": "returned", "candidate": {"status": "candidate"}}
        if pid == created["night"]["id"]
        else None
    )
    return created


def test_home_page_ui_real_server_and_captures(tmp_path: Path, monkeypatch, capsys):
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    state_dir.mkdir()
    media_root.mkdir()
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setattr(work_status, "device_status", lambda root: {"running": True})

    cover_pngs = {
        "mountain": _make_png(320, 200, (124, 158, 134), (218, 206, 172), (82, 102, 74), sun=(0.74, 0.24, 0.22)),
        "bike": _make_png(320, 200, (128, 184, 224), (222, 238, 246), (92, 128, 118), water=(102, 168, 206), sun=(0.28, 0.28, 0.18)),
        "night": _make_png(320, 200, (54, 62, 86), (176, 128, 92), (56, 48, 62), water=(116, 86, 78), sun=(0.56, 0.42, 0.20)),
        "grad": _make_png(320, 200, (132, 176, 214), (224, 232, 238), (94, 146, 98), sun=(0.80, 0.22, 0.18)),
        "photos": _make_png(320, 200, (142, 182, 210), (226, 230, 222), (108, 136, 104), water=(122, 168, 190), sun=(0.66, 0.26, 0.16)),
    }
    encoded_pngs = {k: base64.b64encode(v).decode("ascii") for k, v in cover_pngs.items()}

    with _live_server(state_dir, media_root) as (_server, app, port, auth):
        created = _seed_home_fixture(app, state_dir, media_root)
        # Ensure real ask response includes work title & cover via home-asks lookup or direct payload.
        cfg = {
            "origin": f"http://127.0.0.1:{port}",
            "cookieName": auth["cookieName"],
            "cookieValue": auth["cookieValue"],
            "ids": {k: v["id"] for k, v in created.items()},
            "emptyTitles": EMPTY_TITLES,
            "shotDurations": SHOT_DURATIONS,
            "pngs": encoded_pngs,
        }
        node, module = _resolve_node_and_playwright()
        result = subprocess.run(
            [node, "--input-type=module", "-", module, _resolve_browser_executable() or "", json.dumps(cfg)],
            input=BROWSER.replace("__TAP_HEIGHT_JS__", TAP_HEIGHT_JS),
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=150,
        )
        assert result.returncode == 0, f"STDOUT:\n{result.stdout[-1200:]}\nSTDERR:\n{result.stderr[-2000:]}"

        out_dir = Path.home() / ".photo-content-os" / "evidence" / "pdesk-f47"
        out_dir.mkdir(parents=True, exist_ok=True)
        heights = {}
        png_lines = []
        for line in result.stdout.splitlines():
            if line.startswith("HEIGHT "):
                _, name, val = line.split(" ", 2)
                heights[name] = int(val)
            elif line.startswith("PNG "):
                _, name, b64 = line.split(" ", 2)
                atomic_write_bytes(out_dir / f"{name}.png", base64.b64decode(b64))
                png_lines.append(f"{name} {b64}")

        assert set(heights) == {"home-u-full", "home-d-full", "home-m-full"}, heights
        # Draft target heights (CSS px): u=1138 (±8), d=1163 (±24), m=1406 (±12).
        targets = {"home-u-full": (1138, 8), "home-d-full": (1163, 24), "home-m-full": (1406, 12)}
        diffs = {k: heights[k] - t for k, (t, _tol) in targets.items()}
        for name, (target, tol) in targets.items():
            assert abs(heights[name] - target) <= tol, (
                f"{name}: got {heights[name]}px vs draft {target}px (diff {diffs[name]}px, max ±{tol}px)"
            )

        if os.getenv("STUDIO_HOME_CAPTURE") == "1":
            with capsys.disabled():
                print("\nF47-HEIGHTS " + json.dumps({"actual": heights, "draft": {k: t for k, (t, _) in targets.items()}, "diff": diffs}), flush=True)
                print("F47-PNG " + "|".join(png_lines), flush=True)


def test_library_sidebar_badge_matches_home_count(tmp_path: Path, monkeypatch):
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    inbox_dir = media_root / ".inbox"
    state_dir.mkdir()
    media_root.mkdir()
    inbox_dir.mkdir()
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setattr(work_status, "device_status", lambda root: {"running": True})

    scan_id = "b" * 64
    scan_path = inbox_dir / f"{scan_id}.json"
    write_json_atomic(scan_path, {
        "manifest_version": 2,
        "items": [
            {"assetId": "a1", "media_type": "video", "sha256": "1" * 64},
            {"assetId": "a2", "media_type": "photo", "sha256": "2" * 64},
        ],
    })

    with _live_server(state_dir, media_root) as (_server, app, port, auth):
        _seed_home_fixture(app, state_dir, media_root)
        cfg = {
            "origin": f"http://127.0.0.1:{port}",
            "cookieName": auth["cookieName"],
            "cookieValue": auth["cookieValue"],
        }
        script = r"""
import assert from 'node:assert/strict';
const [module, executable, raw] = process.argv.slice(2);
const cfg = JSON.parse(raw);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const mode = process.env.BADGE_MODE || 'with-inbox';
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cfg.cookieName, value: cfg.cookieValue, url: cfg.origin + '/'}]);
  const page = await ctx.newPage();
  let statusCalls = 0;
  let lastStatus = null;
  await page.route('**/*', async r => {
    const url = new URL(r.request().url());
    if (url.origin !== cfg.origin) return r.abort();
    if (url.pathname === '/api/desk/run/status') {
      statusCalls += 1;
      const resp = await r.fetch();
      const body = await resp.json();
      lastStatus = body.data;
      return r.fulfill({status: resp.status(), json: body});
    }
    if (url.pathname === '/pages/library.js') {
      return r.fulfill({contentType: 'text/javascript', body: 'export function mount(ctx){ctx.root.innerHTML="<div id=lib-probe>素材库</div>";}'});
    }
    return r.continue();
  });
  await page.goto(cfg.origin + '/#view=library');
  await page.locator('#lib-probe').waitFor();
  await page.waitForFunction(() => {
    const el = document.querySelector('#home-count');
    return el && !el.hidden && el.textContent.trim() !== '';
  }, null, {timeout: 5000});
  const badge = (await page.locator('#home-count').textContent()).trim();
  const expected = mode === 'with-inbox' ? '3' : '2';
  assert.equal(badge, expected, `mode=${mode} badge=${badge} expected=${expected}`);
  assert.equal(statusCalls, 1, 'non-home page fetches status once on idle');
  if (mode === 'unreadable') {
    assert.equal(lastStatus?.inboxUnreadable, true, 'unreadable inbox must flag inboxUnreadable');
  } else {
    assert.equal(lastStatus?.inboxUnreadable ?? false, false);
  }
  await ctx.close();
} finally {
  await browser.close();
}
"""
        node, module = _resolve_node_and_playwright()
        exe = _resolve_browser_executable() or ""

        def run_case(mode: str):
            env = dict(os.environ, BADGE_MODE=mode)
            res = subprocess.run(
                [node, "--input-type=module", "-", module, exe, json.dumps(cfg)],
                input=script, text=True, capture_output=True, cwd=ROOT, timeout=60, env=env,
            )
            assert res.returncode == 0, f"mode={mode}\nSTDOUT:\n{res.stdout[-800:]}\nSTDERR:\n{res.stderr[-1200:]}"

        # 1) With new inbox items -> badge == 3 (ask + selection + inbox).
        run_case("with-inbox")
        # 2) Empty inbox -> badge == 2 (ask + selection).
        write_json_atomic(scan_path, {"manifest_version": 2, "items": []})
        run_case("empty-inbox")
        # 3) Unreadable inbox -> badge == 2 and inboxUnreadable == True.
        import time as _time
        _time.sleep(0.01)
        atomic_write_text(scan_path, "{corrupt")
        run_case("unreadable")


def _run_home_real_script(cfg: dict[str, object], script: str) -> None:
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    node, module = _resolve_node_and_playwright()
    exe = _resolve_browser_executable() or ""
    res = subprocess.run(
        [node, "--input-type=module", "-", module, exe, json.dumps(cfg)],
        input=script,
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=90,
    )
    assert res.returncode == 0, f"STDOUT:\n{res.stdout[-1200:]}\nSTDERR:\n{res.stderr[-2000:]}"


def test_home_fresh_state_batch_missing_and_new_scan_matches_status(tmp_path: Path, monkeypatch):
    """L36 #1a: fresh state dir -> batch_missing hides inbox row (no 没读到, count 0 == status.askCount);
    after scanning a batch, inbox row appears with count 1 == status.askCount."""
    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    state_dir.mkdir()
    media_root.mkdir()
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setattr(work_status, "device_status", lambda root: {"running": True})

    with _live_server(state_dir, media_root) as (_server, _app, port, auth):
        cfg = {
            "origin": f"http://127.0.0.1:{port}",
            "cookieName": auth["cookieName"],
            "cookieValue": auth["cookieValue"],
        }
        empty_script = r"""
import assert from 'node:assert/strict';
const [module, executable, raw] = process.argv.slice(2);
const cfg = JSON.parse(raw);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cfg.cookieName, value: cfg.cookieValue, url: cfg.origin + '/'}]);
  const page = await ctx.newPage();
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  let statusData = null;
  let deskResponses = [];
  page.on('response', async res => {
    const u = new URL(res.url());
    if (u.pathname === '/api/desk/run/status') {
      statusData = (await res.json()).data;
    } else if (u.pathname === '/api/desk/run/footage.desk') {
      deskResponses.push({status: res.status(), body: await res.json()});
    }
  });
  await page.goto(cfg.origin + '/#view=home', {waitUntil: 'networkidle'});
  await page.locator('[data-slot="asks"][data-mounted]').waitFor({state: 'attached', timeout: 10000});
  await page.waitForTimeout(150);

  assert.equal(deskResponses.length, 1, `expected 1 footage.desk call, got ${JSON.stringify(deskResponses)}`);
  assert.equal(deskResponses[0].status, 404);
  assert.equal(deskResponses[0].body?.error?.code, 'batch_missing');
  assert.equal(statusData?.askCount, 0, `real status.askCount must be 0: ${JSON.stringify(statusData)}`);
  assert.equal(await page.locator('li[data-ask-kind="inbox"]').count(), 0);
  assert.equal(await page.locator('[data-design-id="home-asks"]').count(), 0);
  assert.equal((await page.locator('#desk-page').innerText()).includes('没读到'), false);
  const badgeHidden = await page.locator('#home-count').evaluate(el => el.hidden);
  assert.equal(badgeHidden, true, 'sidebar badge must be hidden when status.askCount === 0');
  assert.deepEqual(pageErrors, []);
  await ctx.close();
} finally {
  await browser.close();
}
"""
        _run_home_real_script(cfg, empty_script)

        # Now place a scanned batch on disk and verify real server + home row + status.askCount == 1.
        inbox_dir = media_root / ".inbox"
        inbox_dir.mkdir(parents=True, exist_ok=True)
        scan_id = "c" * 64
        write_json_atomic(inbox_dir / f"{scan_id}.json", {
            "manifest_version": 2,
            "items": [
                {"assetId": "a1", "media_type": "video", "sha256": "1" * 64, "filename": "a1.mp4", "relative_path": "a1.mp4"},
                {"assetId": "a2", "media_type": "photo", "sha256": "2" * 64, "filename": "a2.jpg", "relative_path": "a2.jpg"},
            ],
        })

        with_scan_script = r"""
import assert from 'node:assert/strict';
const [module, executable, raw] = process.argv.slice(2);
const cfg = JSON.parse(raw);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cfg.cookieName, value: cfg.cookieValue, url: cfg.origin + '/'}]);
  const page = await ctx.newPage();
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  let statusData = null;
  page.on('response', async res => {
    const u = new URL(res.url());
    if (u.pathname === '/api/desk/run/status') {
      statusData = (await res.json()).data;
    }
  });
  await page.goto(cfg.origin + '/#view=home', {waitUntil: 'networkidle'});
  const row = page.locator('li[data-ask-kind="inbox"]');
  await row.waitFor({state: 'visible', timeout: 10000});
  const rect = await row.evaluate(el => {
    const r = el.getBoundingClientRect();
    return {w: r.width, h: r.height};
  });
  assert.ok(rect.w > 0 && rect.h > 0, `inbox row must have positive rect: ${JSON.stringify(rect)}`);
  const rowText = await row.innerText();
  assert.ok(rowText.includes('2 个新素材'), `unexpected inbox row text: ${rowText}`);
  assert.equal(statusData?.askCount, 1, `real status.askCount must be 1: ${JSON.stringify(statusData)}`);
  assert.equal(await page.locator('[data-design-id="home-asks"] > header small').textContent(), '1 件');
  assert.equal(await page.locator('#home-count').textContent(), '1');
  assert.deepEqual(pageErrors, []);
  await ctx.close();
} finally {
  await browser.close();
}
"""
        _run_home_real_script(cfg, with_scan_script)


def test_home_stale_inbox_ref_retries_once_and_matches_status(tmp_path: Path, monkeypatch):
    """L36 #1b: stale desk:inbox:ref (scan_missing / job_missing) clears storage and retries once;
    matches real status.askCount both when no batch exists and when a newer batch exists."""
    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    state_dir.mkdir()
    media_root.mkdir()
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setattr(work_status, "device_status", lambda root: {"running": True})

    with _live_server(state_dir, media_root) as (_server, _app, port, auth):
        cfg = {
            "origin": f"http://127.0.0.1:{port}",
            "cookieName": auth["cookieName"],
            "cookieValue": auth["cookieValue"],
        }
        stale_empty_script = r"""
import assert from 'node:assert/strict';
const [module, executable, raw] = process.argv.slice(2);
const cfg = JSON.parse(raw);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cfg.cookieName, value: cfg.cookieValue, url: cfg.origin + '/'}]);
  const page = await ctx.newPage();
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  await page.addInitScript(() => {
    if (!sessionStorage.getItem('__l36_seeded')) {
      sessionStorage.setItem('__l36_seeded', '1');
      sessionStorage.setItem('desk:inbox:ref', JSON.stringify({scanId: 'f'.repeat(64)}));
    }
  });
  let statusData = null;
  const deskCalls = [];
  page.on('response', async res => {
    const u = new URL(res.url());
    if (u.pathname === '/api/desk/run/status') {
      statusData = (await res.json()).data;
    } else if (u.pathname === '/api/desk/run/footage.desk') {
      deskCalls.push({
        req: res.request().postDataJSON?.() || {},
        status: res.status(),
        code: (await res.json())?.error?.code || null,
      });
    }
  });
  await page.goto(cfg.origin + '/#view=home', {waitUntil: 'networkidle'});
  await page.locator('[data-slot="asks"][data-mounted]').waitFor({state: 'attached', timeout: 10000});
  await page.waitForTimeout(150);

  assert.equal(deskCalls.length, 2, `must retry exactly once: ${JSON.stringify(deskCalls)}`);
  assert.equal(deskCalls[0].req.scanId, 'f'.repeat(64));
  assert.equal(deskCalls[0].code, 'scan_missing');
  assert.equal(deskCalls[1].req.scanId, undefined);
  assert.equal(deskCalls[1].code, 'batch_missing');
  assert.equal(await page.evaluate(() => sessionStorage.getItem('desk:inbox:ref')), null);
  assert.equal(statusData?.askCount, 0);
  assert.equal(await page.locator('li[data-ask-kind="inbox"]').count(), 0);
  assert.equal((await page.locator('#desk-page').innerText()).includes('没读到'), false);
  assert.equal(await page.locator('#home-count').evaluate(el => el.hidden), true);
  assert.deepEqual(pageErrors, []);
  await ctx.close();
} finally {
  await browser.close();
}
"""
        _run_home_real_script(cfg, stale_empty_script)

        # Now add a real batch on disk and set a stale jobId -> real 404 job_missing -> clears & loads latest batch.
        inbox_dir = media_root / ".inbox"
        inbox_dir.mkdir(parents=True, exist_ok=True)
        scan_id = "d" * 64
        write_json_atomic(inbox_dir / f"{scan_id}.json", {
            "manifest_version": 2,
            "items": [
                {"assetId": "a1", "media_type": "video", "sha256": "3" * 64, "filename": "v1.mp4", "relative_path": "v1.mp4"},
                {"assetId": "a2", "media_type": "photo", "sha256": "4" * 64, "filename": "p1.jpg", "relative_path": "p1.jpg"},
            ],
        })

        stale_recover_script = r"""
import assert from 'node:assert/strict';
const [module, executable, raw] = process.argv.slice(2);
const cfg = JSON.parse(raw);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cfg.cookieName, value: cfg.cookieValue, url: cfg.origin + '/'}]);
  const page = await ctx.newPage();
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  await page.addInitScript(() => {
    if (!sessionStorage.getItem('__l36_seeded2')) {
      sessionStorage.setItem('__l36_seeded2', '1');
      sessionStorage.setItem('desk:inbox:ref', JSON.stringify({jobId: 'job-stale-l36'}));
    }
  });
  let statusData = null;
  const deskCalls = [];
  page.on('response', async res => {
    const u = new URL(res.url());
    if (u.pathname === '/api/desk/run/status') {
      statusData = (await res.json()).data;
    } else if (u.pathname === '/api/desk/run/footage.desk') {
      deskCalls.push({
        req: res.request().postDataJSON?.() || {},
        status: res.status(),
        code: (await res.json())?.error?.code || null,
      });
    }
  });
  await page.goto(cfg.origin + '/#view=home', {waitUntil: 'networkidle'});
  const row = page.locator('li[data-ask-kind="inbox"]');
  await row.waitFor({state: 'visible', timeout: 10000});
  const rect = await row.evaluate(el => {
    const r = el.getBoundingClientRect();
    return {w: r.width, h: r.height};
  });
  assert.ok(rect.w > 0 && rect.h > 0, `recovered inbox row must be visible: ${JSON.stringify(rect)}`);
  assert.equal(deskCalls.length, 2, `must retry exactly once: ${JSON.stringify(deskCalls)}`);
  assert.equal(deskCalls[0].req.jobId, 'job-stale-l36');
  assert.equal(deskCalls[0].code, 'job_missing');
  assert.equal(deskCalls[1].req.jobId, undefined);
  assert.equal(deskCalls[1].status, 200);
  assert.equal(await page.evaluate(() => sessionStorage.getItem('desk:inbox:ref')), null);
  assert.ok((await row.innerText()).includes('2 个新素材'));
  assert.equal(statusData?.askCount, 1);
  assert.equal(await page.locator('[data-design-id="home-asks"] > header small').textContent(), '1 件');
  assert.equal(await page.locator('#home-count').textContent(), '1');
  assert.deepEqual(pageErrors, []);
  await ctx.close();
} finally {
  await browser.close();
}
"""
        _run_home_real_script(cfg, stale_recover_script)


def test_home_inbox_unreadable_shows_retry_and_matches_status_count(tmp_path: Path, monkeypatch):
    """L36 #1c: real unreadable scan JSON -> shows 新素材没读到 + 再试一次, and home count + sidebar
    badge match real status.askCount (unreadable inbox does NOT inflate askCount)."""
    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    inbox_dir = media_root / ".inbox"
    state_dir.mkdir()
    inbox_dir.mkdir(parents=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setattr(work_status, "device_status", lambda root: {"running": True})

    scan_id = "e" * 64
    atomic_write_text(inbox_dir / f"{scan_id}.json", "{corrupt")

    with _live_server(state_dir, media_root) as (_server, _app, port, auth):
        cfg = {
            "origin": f"http://127.0.0.1:{port}",
            "cookieName": auth["cookieName"],
            "cookieValue": auth["cookieValue"],
        }
        unreadable_zero_script = r"""
import assert from 'node:assert/strict';
const [module, executable, raw] = process.argv.slice(2);
const cfg = JSON.parse(raw);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cfg.cookieName, value: cfg.cookieValue, url: cfg.origin + '/'}]);
  const page = await ctx.newPage();
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  let statusData = null;
  page.on('response', async res => {
    const u = new URL(res.url());
    if (u.pathname === '/api/desk/run/status') {
      statusData = (await res.json()).data;
    }
  });
  await page.goto(cfg.origin + '/#view=home', {waitUntil: 'networkidle'});
  const row = page.locator('li[data-ask-kind="inbox"]');
  await row.waitFor({state: 'visible', timeout: 10000});
  const rect = await row.evaluate(el => {
    const r = el.getBoundingClientRect();
    return {w: r.width, h: r.height};
  });
  assert.ok(rect.w > 0 && rect.h > 0, `unreadable inbox row must be visible: ${JSON.stringify(rect)}`);
  const rowText = await row.innerText();
  assert.ok(rowText.includes('新素材没读到') && rowText.includes('再试一次'), rowText);
  assert.equal(statusData?.askCount, 0, `real status.askCount must stay 0 when inbox is unreadable: ${JSON.stringify(statusData)}`);
  assert.equal(statusData?.inboxUnreadable, true);
  assert.equal(await page.locator('#home-count').evaluate(el => el.hidden), true, 'sidebar badge must stay hidden when askCount is 0');
  assert.equal(await page.locator('[data-design-id="home-asks"] > header small').textContent(), '没读到');
  assert.deepEqual(pageErrors, []);
  await ctx.close();
} finally {
  await browser.close();
}
"""
        _run_home_real_script(cfg, unreadable_zero_script)

        # Add 1 real pending ask -> real status.askCount == 1, home count == '1 件', sidebar == '1'.
        now_ts = datetime.now(timezone.utc).timestamp()
        approvals.request_ask(
            state_dir,
            actor="claude-code",
            op="shots.draft",
            targets=[{"projectId": "p-l36-1"}],
            digest="d-l36-1",
            revision=1,
            key="k-l36-1",
            calls=10,
            cap=1.0,
            expiresAt=now_ts + 3600,
        )

        unreadable_with_ask_script = r"""
import assert from 'node:assert/strict';
const [module, executable, raw] = process.argv.slice(2);
const cfg = JSON.parse(raw);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cfg.cookieName, value: cfg.cookieValue, url: cfg.origin + '/'}]);
  const page = await ctx.newPage();
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  let statusData = null;
  page.on('response', async res => {
    const u = new URL(res.url());
    if (u.pathname === '/api/desk/run/status') {
      statusData = (await res.json()).data;
    }
  });
  await page.goto(cfg.origin + '/#view=home', {waitUntil: 'networkidle'});
  await page.locator('li[data-ask-kind="inbox"]').waitFor({state: 'visible', timeout: 10000});
  assert.equal(statusData?.askCount, 1);
  assert.equal(await page.locator('[data-design-id="home-asks"] > header small').textContent(), '1 件');
  assert.equal(await page.locator('#home-count').textContent(), '1');
  assert.deepEqual(pageErrors, []);
  await ctx.close();
} finally {
  await browser.close();
}
"""
        _run_home_real_script(cfg, unreadable_with_ask_script)


BROWSER = r"""
import assert from 'node:assert/strict';
const [module, executable, raw] = process.argv.slice(2);
const cfg = JSON.parse(raw);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});

const origin = cfg.origin;
const idToKey = Object.fromEntries(Object.entries(cfg.ids).map(([k, v]) => [v, k]));
const pngBufs = Object.fromEntries(Object.entries(cfg.pngs).map(([k, b64]) => [k, Buffer.from(b64, 'base64')]));
const paletteKeys = ['mountain', 'bike', 'night', 'grad', 'photos'];

async function openPage(width, height, dpr = 1, mode = 'normal') {
  const ctx = await browser.newContext({viewport: {width, height}, deviceScaleFactor: dpr, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cfg.cookieName, value: cfg.cookieValue, url: origin + '/'}]);
  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.setDefaultTimeout(8000);

  await page.route('**/*', async r => {
    const url = new URL(r.request().url());
    const p = url.pathname;
    if (url.origin !== origin) { errors.push('external:' + url.href); return r.abort(); }

    // Provide synthetic PNGs for preview/frame endpoints so images load crisp at 2x DPR.
    if (p.startsWith('/api/review/pieces/')) {
      const m = p.match(/^\/api\/review\/pieces\/([^/]+)\/media\/(photo|frame)\/([^/]+)/);
      const key = m && idToKey[m[1]];
      if (m && m[2] === 'frame') {
        const idx = Number((m[3].match(/(\d+)/) || [0, 0])[1]) % paletteKeys.length;
        return r.fulfill({contentType: 'image/png', body: pngBufs[paletteKeys[idx]]});
      }
      return r.fulfill({contentType: 'image/png', body: pngBufs[key || 'mountain']});
    }
    if (p.startsWith('/api/footage/frame/')) {
      const idx = Number((p.match(/(\d+)/) || [0, 0])[1]) % paletteKeys.length;
      return r.fulfill({contentType: 'image/png', body: pngBufs[paletteKeys[idx]]});
    }

    // Intercept catalog only to ensure footage.desk op is declared alongside real server ops.
    if (p === '/api/desk/catalog') {
      const resp = await r.fetch();
      const body = await resp.json();
      if (Array.isArray(body.operations) && !body.operations.some(op => op.op === 'footage.desk')) {
        body.operations.push({op: 'footage.desk'});
      }
      return r.fulfill({status: resp.status(), json: body});
    }

    // Stub footage.desk for deterministic 148-item inbox fixture or error mode.
    if (p === '/api/desk/run/footage.desk') {
      if (mode === 'inbox-err') return r.fulfill({status: 503, json: {ok: false, error: {code: 'desk_unreadable'}}});
      if (mode === 'inbox-empty') return r.fulfill({json: {ok: true, data: {counts: {total: 0, ask: 0}, pile: []}}});
      if (mode === 'inbox-ready') return r.fulfill({json: {ok: true, data: {
        counts: {total: 148, ask: 0},
        pile: [0, 1, 2, 3].map(i => ({assetId: 'a' + i, frame: '/api/footage/frame/' + i})),
      }}});
      return r.fulfill({json: {ok: true, data: {
        counts: {total: 148, ask: 31},
        pile: [0, 1, 2, 3].map(i => ({assetId: 'a' + i, frame: '/api/footage/frame/' + i})),
      }}});
    }

    // Enrich asks.list with realistic title/cover for bike ask, or fail for isolation test.
    if (p === '/api/desk/run/asks.list') {
      if (mode === 'asks-err') return r.fulfill({status: 503, json: {ok: false, error: {code: 'asks_unreadable'}}});
      return r.fulfill({json: {ok: true, data: {items: [{
        askId: 'ask-bike-1',
        state: 'pending',
        op: 'shots.draft',
        actor: 'claude-code',
        title: '湖边骑行',
        note: '挑镜头要花 1.2 元',
        cap: 1.2,
        calls: 24,
        targets: [{projectId: cfg.ids.bike}],
        cover: '/api/review/pieces/' + cfg.ids.bike + '/media/photo/cover',
        expiresAt: Math.floor(Date.now() / 1000) + 3600,
      }]}}});
    }

    // Enrich inbox.list or fail for isolation test.
    if (p === '/api/desk/run/inbox.list') {
      if (mode === 'cards-err') return r.fulfill({status: 503, json: {ok: false, error: {code: 'cards_unreadable'}}});
      return r.fulfill({json: {ok: true, data: {items: [{
        requestId: 'sel-night-card',
        cardState: 'pending',
        projectId: cfg.ids.night,
        title: '夜景通勤',
        defaultTitle: '夜景通勤',
        note: '策划台改了 2 句稿子',
        workRevision: 3,
        cover: '/api/review/pieces/' + cfg.ids.night + '/media/photo/cover',
        expiresAt: Math.floor(Date.now() / 1000) + 86400,
      }]}}});
    }

    // Stub navigation target pages only when checking route params.
    if (mode === 'nav-check' && ['/pages/shots.js', '/pages/script.js', '/pages/direct.js', '/pages/inbox.js'].includes(p)) {
      return r.fulfill({contentType: 'text/javascript', body: `export function mount(ctx){
        window.__lastRoute = {screen: ctx.screen, projectId: ctx.projectId || null, tab: ctx.tab || null, hash: location.hash};
        ctx.root.innerHTML = '<output id="nav-probe">' + JSON.stringify(window.__lastRoute) + '</output>';
      }`});
    }

    // Stub status for hero edge cases (short duration < 60s + 2-shot reel full width).
    if (p === '/api/desk/run/status' && mode === 'short-hero') {
      const resp = await r.fetch();
      const body = await resp.json();
      const heroW = body.data.groups[0].works[0];
      heroW.frames = heroW.frames.slice(0, 2);
      heroW.frameDurations = [2.0, 2.0];
      heroW.selectedDurationSec = 42;
      heroW.pickFinishedAt = null;
      return r.fulfill({status: resp.status(), json: body});
    }

    // Let every other request (including /api/desk/run/status, /api/desk/run/works.list, static assets) hit the REAL server.
    return r.continue();
  });

  await page.goto(origin + '/#view=home');
  await page.locator('[data-design-id="home-next"]').waitFor();
  await page.locator('[data-design-id="home-asks"] .nods > li').first().waitFor();
  await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
  return {ctx, page, errors};
}

try {
  // 1) Main capture & deep assertions at 1594x884 (2x)
  {
    const {ctx, page, errors} = await openPage(1594, 884, 2, 'normal');
    // No legacy inbox strip outside home-asks
    assert.equal(await page.locator('[data-inbox-strip]').count(), 0, 'data-inbox-strip must be removed');
    // Header runtime hidden when agentRunning === true
    assert.equal((await page.locator('[data-runtime]').textContent()).trim(), '');
    const runtimeBox = await page.locator('[data-runtime]').boundingBox();
    assert.equal(runtimeBox, null, 'runtime note should collapse when agent is running');
    // New work button uses plus icon SVG, not full-width ＋
    const newBtn = page.locator('[data-new]');
    assert(!(await newBtn.innerText()).includes('＋'), 'must not use full-width plus char');
    assert((await newBtn.locator('svg.home-ic').count()) === 1, 'new button must use SVG icon');
    const brandLetterSpacing = await page.locator('#studio-brand-title').evaluate(el => getComputedStyle(el).letterSpacing);
    assert.equal(brandLetterSpacing, 'normal', `#studio-brand-title letterSpacing must be normal, got ${brandLetterSpacing}`);

    // 等你点头 at 1594px: 3 rows spread out, 72x72 rounded(12) thumbs, no vertical dividers,
    // buttons sit right next to text with body ink color.
    const asksRadius = await page.locator('[data-design-id="home-asks"]').evaluate(el => getComputedStyle(el).borderTopLeftRadius);
    assert.equal(asksRadius, '16px', `home-asks card radius expected 16px got ${asksRadius}`);
    const items = page.locator('[data-design-id="home-asks"] .nods > li');
    assert.equal(await items.count(), 3);
    assert.equal(await page.locator('[data-design-id="home-asks"] > header small').textContent(), '3 件');
    assert.equal(await page.locator('#home-count').textContent(), '3');
    const kinds = await items.evaluateAll(els => els.map(el => el.dataset.askKind));
    assert.deepEqual(kinds, ['ask', 'inbox', 'selection']);
    const askText = await items.nth(0).innerText();
    assert(askText.includes('湖边骑行') && askText.includes('1.2 元'));
    const inboxText = await items.nth(1).innerText();
    assert(inboxText.includes('148 个新素材') && inboxText.includes('31 个要你说几句') && inboxText.includes('去看'));
    const selText = await items.nth(2).innerText();
    assert(selText.includes('夜景通勤') && selText.includes('策划台改了 2 句稿子'));
    // Measured thumb sizes, border radius & single first photo for inbox row at 1594px
    const thumbRects = await items.locator('.th').evaluateAll(els => els.map(e => {
      const r = e.getBoundingClientRect();
      return {w: Math.round(r.width), h: Math.round(r.height), radius: getComputedStyle(e).borderTopLeftRadius};
    }));
    for (const tr of thumbRects) {
      assert.equal(tr.w, 72, `wide thumb width expected 72 got ${tr.w}`);
      assert.equal(tr.h, 72, `wide thumb height expected 72 got ${tr.h}`);
      assert.equal(tr.radius, '12px', `wide thumb radius expected 12px got ${tr.radius}`);
    }
    assert.equal(await items.nth(1).locator('.home-asks-th2').count(), 0, 'inbox row must not use 4-tile mosaic');
    const inboxImgs = items.nth(1).locator('.th img');
    assert.equal(await inboxImgs.count(), 1, 'inbox row must render single first photo');
    const inboxImgRect = await inboxImgs.first().evaluate(e => {
      const r = e.getBoundingClientRect();
      return {w: Math.round(r.width), h: Math.round(r.height)};
    });
    assert.equal(inboxImgRect.w, 72, `wide inbox thumb img width expected 72 got ${inboxImgRect.w}`);
    assert.equal(inboxImgRect.h, 72, `wide inbox thumb img height expected 72 got ${inboxImgRect.h}`);
    // Wide desktop: single row, no vertical divider lines, buttons tight next to text, body ink color
    const rowTops = await items.evaluateAll(els => els.map(e => Math.round(e.getBoundingClientRect().top)));
    assert.equal(new Set(rowTops).size, 1, 'desktop asks must sit on one row');
    const leftBorders = await items.evaluateAll(els => els.map(e => getComputedStyle(e).borderLeftWidth));
    assert.deepEqual(leftBorders, ['0px', '0px', '0px'], 'wide asks must have no vertical dividers');
    const {ink2Color, onAcColor} = await page.evaluate(() => {
      const probe = document.createElement('span');
      probe.style.display = 'none';
      probe.style.color = 'var(--ink-2)';
      probe.style.backgroundColor = 'var(--on-ac)';
      document.body.appendChild(probe);
      const cs = getComputedStyle(probe);
      const out = {ink2Color: cs.color, onAcColor: cs.backgroundColor};
      probe.remove();
      return out;
    });
    const btnMetrics = await items.evaluateAll(els => els.map(li => {
      const tx = li.querySelector('.tx').getBoundingClientRect();
      const btn = li.querySelector('button.btn');
      const br = btn.getBoundingClientRect();
      return {gap: Math.round(br.left - tx.right), h: br.height, color: getComputedStyle(btn).color};
    }));
    for (const bm of btnMetrics) {
      assert(bm.gap >= 8 && bm.gap <= 20, `wide ask button should sit tight next to text, gap=${bm.gap}`);
      assert(Math.abs(bm.h - 32) <= 1, `wide ask button height expected 32 got ${bm.h}`);
      assert.equal(bm.color, ink2Color, `ask button color ${bm.color} must match --ink-2 ${ink2Color}`);
    }

    // Hero card
    const hero = page.locator('[data-design-id="home-next"]');
    const heroText = await hero.innerText();
    assert(heroText.includes('两天一夜 · 进山，第 2 步，共 5 步'), heroText);
    assert(heroText.includes('过目这 18 个精选，就能配乐'), heroText);
    assert(heroText.includes('挑镜头昨晚跑完了，看一遍大约 1 分钟'), heroText);
    const heroSubColor = await hero.locator('.home-sub').evaluate(el => getComputedStyle(el).color);
    assert.equal(heroSubColor, onAcColor, `hero .home-sub color ${heroSubColor} must match --on-ac ${onAcColor}`);
    const bareHeight = await page.locator('.desk-home .bare').evaluate(el => el.getBoundingClientRect().height);
    assert(Math.abs(bareHeight - 38) <= 1, `看全部 button height expected 38 got ${bareHeight}`);
    assert(await hero.getByRole('button', {name: '去过目'}).isVisible());
    assert(await hero.getByRole('button', {name: '先播一遍'}).isVisible());
    // Reel: 18 proportional frames, height ~44px
    const reelSpans = hero.locator('.reel > span');
    assert.equal(await reelSpans.count(), 18);
    const reelMetrics = await reelSpans.evaluateAll(els => els.map(e => {
      const r = e.getBoundingClientRect(); return {w: r.width, h: r.height};
    }));
    assert(reelMetrics[0].h >= 42 && reelMetrics[0].h <= 46, `reel height ${reelMetrics[0].h}`);
    // Shot 2 (dur 4.1) MUST be noticeably wider than shot 10 (dur 2.2)
    assert(reelMetrics[2].w > reelMetrics[10].w * 1.3, `reel widths not proportional: ${reelMetrics[2].w} vs ${reelMetrics[10].w}`);

    // Work wall: 4 cards, exact badges, notes, corner text, progress bar colors
    const wall = page.locator('[data-design-id="home-works"]');
    assert((await wall.locator('header').innerText()).includes('看全部 14 件'));
    const cards = wall.locator('.wall > .work');
    assert.equal(await cards.count(), 4);
    const cardData = await cards.evaluateAll(els => els.map(el => ({
      title: el.querySelector('.ty-row-title')?.textContent?.trim(),
      note: el.querySelector('.ty-note')?.textContent?.trim(),
      tl: el.querySelector('.home-tl')?.textContent?.trim() || '',
      tc: el.querySelector('.home-tc')?.textContent?.trim() || '',
      bars: [...el.querySelectorAll('.wb-p5 i')].map(i => {
        const r = i.getBoundingClientRect();
        return {cls: i.className, bg: getComputedStyle(i).backgroundColor, h: r.height, w: r.width, top: Math.round(r.top)};
      }),
    })));
    assert.deepEqual(
      cardData.map(c => c.title),
      ['湖边骑行 · 第一视角', '夜景通勤', '典礼 · 从早到晚', '沿路照片补充包'],
    );
    const byTitle = Object.fromEntries(cardData.map(c => [c.title, c]));
    assert.equal(byTitle['湖边骑行 · 第一视角'].tl, '等你');
    assert.equal(byTitle['湖边骑行 · 第一视角'].tc, '76 段');
    assert.equal(byTitle['湖边骑行 · 第一视角'].note, '等你点头，再挑镜头');
    assert.equal(byTitle['夜景通勤'].tl, '策划台');
    assert.equal(byTitle['夜景通勤'].tc, '1:14');
    assert.equal(byTitle['夜景通勤'].note, '第 1 版剪好了，等你精修');
    assert.equal(byTitle['典礼 · 从早到晚'].tl, '');
    assert.equal(byTitle['典礼 · 从早到晚'].tc, '3:20');
    assert.equal(byTitle['典礼 · 从早到晚'].note, '出过 1 版，能接着改');
    assert.equal(byTitle['沿路照片补充包'].tl, '');
    assert.equal(byTitle['沿路照片补充包'].tc, '224 张');
    assert.equal(byTitle['沿路照片补充包'].note, '224 张照片，还没挑');
    // Verify distinct cyan / amber / gray colors and real rendered dimensions
    const cyan = byTitle['典礼 · 从早到晚'].bars[0].bg;
    const amber = byTitle['湖边骑行 · 第一视角'].bars[1].bg;
    const gray = byTitle['湖边骑行 · 第一视角'].bars[2].bg;
    assert(cyan !== amber && cyan !== gray && amber !== gray, `bar colors not distinct: ${cyan} / ${amber} / ${gray}`);
    // F47b: pending ask shots.draft advances base step 1 -> step 2 (segment 1 cyan, segment 2 amber).
    assert.deepEqual(byTitle['湖边骑行 · 第一视角'].bars.map(b => b.cls), ['wb-d', 'wb-c', '', '', '']);
    assert.deepEqual(byTitle['夜景通勤'].bars.map(b => b.cls), ['wb-d', 'wb-d', 'wb-d', 'wb-c', '']);
    assert.deepEqual(byTitle['典礼 · 从早到晚'].bars.map(b => b.cls), ['wb-d', 'wb-d', 'wb-d', 'wb-d', 'wb-d']);
    assert.deepEqual(byTitle['沿路照片补充包'].bars.map(b => b.cls), ['wb-d', '', '', '', '']);
    for (const c of cardData) {
      assert.equal(new Set(c.bars.map(b => b.top)).size, 1, `progress bars must sit on one horizontal row: ${c.title}`);
      for (const b of c.bars) assert(b.w > 10 && b.w < 120 && b.h >= 2.5 && b.h <= 4, `unexpected bar size: ${b.w}x${b.h}`);
    }

    // Empty fold (collapsed for screenshot to match draft!)
    const fold = page.locator('[data-design-id="home-empty"]');
    assert.equal((await fold.locator('summary').innerText()).trim(), '9 件还没放素材');
    assert.equal(await fold.locator('summary svg.home-ic').count(), 1);
    assert.equal(await fold.evaluate(el => el.open), false);

    // Capture full-page screenshot & height
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'no horizontal overflow at 1594');
    const h = await page.evaluate(() => document.documentElement.scrollHeight);
    let hFinal = h;
    if (h > 884) {
      await page.setViewportSize({width: 1594, height: h});
      await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
      hFinal = await page.evaluate(() => document.documentElement.scrollHeight);
      if (hFinal > h) {
        await page.setViewportSize({width: 1594, height: hFinal});
        await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
        hFinal = await page.evaluate(() => document.documentElement.scrollHeight);
      }
      const acct = await page.evaluate(() => {
        const el = document.querySelector('details.acct');
        if (!el || el.hidden) return null;
        const r = el.getBoundingClientRect();
        return r.height > 0 ? {bottom: r.bottom, scrollH: document.documentElement.scrollHeight} : null;
      });
      assert(acct, 'sidebar .acct card must be visible on home-u-full');
      assert(acct.scrollH - acct.bottom <= 40, `sidebar .acct bottom gap too large on home-u-full: ${acct.scrollH - acct.bottom}px`);
    }
    console.log('HEIGHT home-u-full ' + hFinal);
    const png = await page.screenshot({fullPage: true});
    console.log('PNG home-u-full ' + png.toString('base64'));
    if (hFinal > 884) await page.setViewportSize({width: 1594, height: 884});
    assert.deepEqual(errors, []);
    await ctx.close();
  }

  // 2) Capture 1920x1080 (1x)
  {
    const {ctx, page, errors} = await openPage(1920, 1080, 1, 'normal');
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'no horizontal overflow at 1920');
    const h = await page.evaluate(() => document.documentElement.scrollHeight);
    let hFinal = h;
    if (h > 1080) {
      await page.setViewportSize({width: 1920, height: h});
      await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
      hFinal = await page.evaluate(() => document.documentElement.scrollHeight);
      if (hFinal > h) {
        await page.setViewportSize({width: 1920, height: hFinal});
        await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
        hFinal = await page.evaluate(() => document.documentElement.scrollHeight);
      }
      const acct = await page.evaluate(() => {
        const el = document.querySelector('details.acct');
        if (!el || el.hidden) return null;
        const r = el.getBoundingClientRect();
        return r.height > 0 ? {bottom: r.bottom, scrollH: document.documentElement.scrollHeight} : null;
      });
      assert(acct, 'sidebar .acct card must be visible on home-d-full');
      assert(acct.scrollH - acct.bottom <= 40, `sidebar .acct bottom gap too large on home-d-full: ${acct.scrollH - acct.bottom}px`);
    }
    console.log('HEIGHT home-d-full ' + hFinal);
    const png = await page.screenshot({fullPage: true});
    console.log('PNG home-d-full ' + png.toString('base64'));
    if (hFinal > 1080) await page.setViewportSize({width: 1920, height: 1080});
    assert.deepEqual(errors, []);
    await ctx.close();
  }

  // 2b) Layout assertions at 1280px (761~1440: 52x52 thumbs, vertical dividers, equal thirds)
  // and 900px (761~960: vertical stack with top borders)
  {
    const {ctx, page, errors} = await openPage(1280, 800, 1, 'normal');
    const items = page.locator('[data-design-id="home-asks"] .nods > li');
    const rects = await items.locator('.th').evaluateAll(els => els.map(e => {
      const r = e.getBoundingClientRect();
      return {w: Math.round(r.width), h: Math.round(r.height)};
    }));
    for (const tr of rects) {
      assert.equal(tr.w, 52, `1280 thumb width expected 52 got ${tr.w}`);
      assert.equal(tr.h, 52, `1280 thumb height expected 52 got ${tr.h}`);
    }
    const leftBorders = await items.evaluateAll(els => els.map(e => getComputedStyle(e).borderLeftWidth));
    assert.deepEqual(leftBorders, ['0px', '1px', '1px'], '1280 asks must show vertical dividers on items 2 & 3');
    const itemWidths = await items.evaluateAll(els => els.map(e => Math.round(e.getBoundingClientRect().width)));
    assert(Math.abs(itemWidths[0] - itemWidths[1]) <= 40 && Math.abs(itemWidths[1] - itemWidths[2]) <= 40,
      `1280 asks must be ~equal thirds: ${itemWidths}`);
    const ink2Color = await page.evaluate(() => {
      const probe = document.createElement('span');
      probe.style.display = 'none';
      probe.style.color = 'var(--ink-2)';
      document.body.appendChild(probe);
      const c = getComputedStyle(probe).color;
      probe.remove();
      return c;
    });
    const btns1280 = await items.locator('button.btn').evaluateAll(els => els.map(b => ({
      h: b.getBoundingClientRect().height,
      c: getComputedStyle(b).color,
    })));
    for (const b of btns1280) {
      assert(Math.abs(b.h - 32) <= 1, `1280 ask button height expected 32 got ${b.h}`);
      assert.equal(b.c, ink2Color, `1280 ask button color ${b.c} != --ink-2 ${ink2Color}`);
    }
    assert.deepEqual(errors, []);
    await ctx.close();
  }
  {
    const {ctx, page, errors} = await openPage(900, 800, 1, 'normal');
    const items = page.locator('[data-design-id="home-asks"] .nods > li');
    const tops = await items.evaluateAll(els => els.map(e => Math.round(e.getBoundingClientRect().top)));
    assert.equal(new Set(tops).size, 3, '900px asks must stack vertically');
    const topBorders = await items.evaluateAll(els => els.map(e => getComputedStyle(e).borderTopWidth));
    assert.deepEqual(topBorders, ['0px', '1px', '1px'], '900px stacked asks must have top borders on items 2 & 3');
    assert.deepEqual(errors, []);
    await ctx.close();
  }

  // 3) Capture 390x844 (2x) + mobile layout assertions (resize viewport to scrollHeight so fixed bottom nav sits at footer)
  {
    const {ctx, page, errors} = await openPage(390, 844, 2, 'normal');
    const items = page.locator('[data-design-id="home-asks"] .nods > li');
    const tops = await items.evaluateAll(els => els.map(e => Math.round(e.getBoundingClientRect().top)));
    assert.equal(new Set(tops).size, 3, 'mobile asks must stack vertically');
    const visibleReel = await page.locator('[data-design-id="home-next"] .reel > span').evaluateAll(
      els => els.filter(e => getComputedStyle(e).display !== 'none').length
    );
    assert.equal(visibleReel, 10, 'mobile reel caps at 10 visible frames');
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'no horizontal overflow at 390');
    const mobileMetrics = await page.evaluate(() => {
      __TAP_HEIGHT_JS__
      const measureBtn = el => ({h: el.getBoundingClientRect().height, hitH: tapHeight(el)});
      const probe = document.createElement('span');
      probe.style.display = 'none';
      probe.style.color = 'var(--ink-2)';
      probe.style.backgroundColor = 'var(--on-ac)';
      document.body.appendChild(probe);
      const pcs = getComputedStyle(probe);
      const ink2 = pcs.color;
      const onAc = pcs.backgroundColor;
      probe.remove();
      const asksBox = document.querySelector('[data-design-id="home-asks"]').getBoundingClientRect();
      const askBtns = [...document.querySelectorAll('[data-design-id="home-asks"] .nods .btn')].map(b => ({
        ...measureBtn(b),
        color: getComputedStyle(b).color,
      }));
      const newBtn = measureBtn(document.querySelector('.desk-home > header [data-new]'));
      const bareBtn = measureBtn(document.querySelector('.desk-home .bare'));
      const subColor = getComputedStyle(document.querySelector('[data-design-id="home-next"] .home-sub')).color;
      return {asksTop: asksBox.top, asksH: asksBox.height, askBtns, newBtn, bareBtn, subColor, ink2, onAc};
    });
    assert(Math.abs(mobileMetrics.asksTop - 72) <= 1, `mobile asks top expected 72 got ${mobileMetrics.asksTop}`);
    assert(Math.abs(mobileMetrics.asksH - 267.6) <= 2, `mobile asks height expected 267.6 got ${mobileMetrics.asksH}`);
    assert.equal(mobileMetrics.subColor, mobileMetrics.onAc, `mobile hero .home-sub color ${mobileMetrics.subColor} != --on-ac`);
    for (const b of mobileMetrics.askBtns) {
      assert(Math.abs(b.h - 40) <= 1, `mobile ask button height expected 40 got ${b.h}`);
      assert.equal(b.color, mobileMetrics.ink2, `mobile ask button color ${b.color} != --ink-2`);
    }
    assert(Math.abs(mobileMetrics.newBtn.h - 38) <= 1 && mobileMetrics.newBtn.hitH >= 40, `mobile new btn size/hit: ${JSON.stringify(mobileMetrics.newBtn)}`);
    assert(Math.abs(mobileMetrics.bareBtn.h - 38) <= 1 && mobileMetrics.bareBtn.hitH >= 40, `mobile bare btn size/hit: ${JSON.stringify(mobileMetrics.bareBtn)}`);
    const h = await page.evaluate(() => document.documentElement.scrollHeight);
    await page.setViewportSize({width: 390, height: h});
    await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
    const hFinal = await page.evaluate(() => document.documentElement.scrollHeight);
    assert(Math.abs(hFinal - 1406) <= 2, `mobile home height expected 1406 got ${hFinal}`);
    console.log('HEIGHT home-m-full ' + hFinal);
    const png = await page.screenshot({fullPage: true});
    console.log('PNG home-m-full ' + png.toString('base64'));
    // Open empty fold after capture to verify row pitch (92px) and small button drawn=32px / hit>=40px
    await page.locator('[data-design-id="home-empty"] summary').click();
    const foldMetrics = await page.evaluate(() => {
      __TAP_HEIGHT_JS__
      const lis = [...document.querySelectorAll('[data-design-id="home-empty"] .home-lines > li')];
      const pitch = lis.length >= 2 ? lis[1].getBoundingClientRect().top - lis[0].getBoundingClientRect().top : 0;
      const smBtns = [...document.querySelectorAll('[data-design-id="home-empty"] .home-lines .btn.home-sm')].slice(0, 3).map(el => ({
        text: (el.textContent || '').trim(),
        h: el.getBoundingClientRect().height,
        hitH: tapHeight(el),
      }));
      return {pitch, smBtns};
    });
    assert(Math.abs(foldMetrics.pitch - 92) <= 1, `mobile fold row pitch expected 92 got ${foldMetrics.pitch}`);
    for (const b of foldMetrics.smBtns) {
      assert(Math.abs(b.h - 32) <= 1 && b.hitH >= 40, `mobile fold sm btn size/hit: ${JSON.stringify(b)}`);
    }
    assert.deepEqual(errors, []);
    await ctx.close();
  }

  // 4) Interactive checks: empty fold arrow rotation + 3 buttons + play=all + inbox 去看
  {
    const {ctx, page, errors} = await openPage(1594, 884, 1, 'nav-check');
    const fold = page.locator('[data-design-id="home-empty"]');
    const beforeT = await fold.locator('summary svg.home-ic').evaluate(el => getComputedStyle(el).transform);
    await fold.locator('summary').click();
    const afterT = await fold.locator('summary svg.home-ic').evaluate(el => getComputedStyle(el).transform);
    assert(beforeT !== afterT, 'chevron must rotate when opened');
    const rowTitles = await fold.locator('.home-lines b').allTextContents();
    assert.deepEqual(rowTitles, cfg.emptyTitles);

    // Check 3 buttons on first empty row
    const firstRow = fold.locator('.home-lines > li').first();
    for (const [label, expectedScreen] of [['选文件夹', 'shots'], ['写脚本', 'script'], ['粘贴分镜', 'direct']]) {
      await firstRow.getByRole('button', {name: label}).click();
      await page.locator('#nav-probe').waitFor();
      const nav = JSON.parse(await page.locator('#nav-probe').textContent());
      assert.equal(nav.screen, expectedScreen, `${label} should route to ${expectedScreen}`);
      assert(nav.projectId, `${label} should carry projectId`);
      await page.goto(origin + '/#view=home');
      await page.locator('[data-design-id="home-empty"] summary').click();
    }

    // Play-all button carries play=all parameter
    await page.locator('[data-design-id="home-next"]').getByRole('button', {name: '先播一遍'}).click();
    await page.locator('#nav-probe').waitFor();
    const playNav = JSON.parse(await page.locator('#nav-probe').textContent());
    assert.equal(playNav.screen, 'shots');
    assert.equal(playNav.projectId, cfg.ids.mountain);
    assert.equal(playNav.tab, 'selected');
    assert(playNav.hash.includes('play=all'), `expected play=all in hash: ${playNav.hash}`);

    // Inbox 去看 navigates to inbox
    await page.goto(origin + '/#view=home');
    await page.locator('[data-design-id="home-asks"]').getByRole('button', {name: '去看'}).click();
    await page.locator('#nav-probe').waitFor();
    assert.equal(JSON.parse(await page.locator('#nav-probe').textContent()).screen, 'inbox');
    assert.deepEqual(errors, []);
    await ctx.close();
  }

  // 5) Three independent unreadable isolation tests + inbox empty/ready copy
  for (const [mode, check] of [
    ['inbox-err', async page => {
      const txt = await page.locator('[data-design-id="home-asks"]').innerText();
      assert(txt.includes('湖边骑行'), 'ask survives inbox error');
      assert(txt.includes('夜景通勤'), 'card survives inbox error');
      assert(txt.includes('新素材没读到') && txt.includes('再试一次'), txt);
      assert(!txt.includes('0 个新素材'), 'must not display 0');
      assert.equal(await page.locator('[data-design-id="home-asks"] > header small').textContent(), '2 件');
      assert.equal(await page.locator('#home-count').textContent(), '2');
    }],
    ['asks-err', async page => {
      const txt = await page.locator('[data-design-id="home-asks"]').innerText();
      assert(txt.includes('148 个新素材'), 'inbox survives asks error');
      assert(txt.includes('夜景通勤'), 'card survives asks error');
      assert(txt.includes('花钱的单子没读到'), txt);
    }],
    ['cards-err', async page => {
      const txt = await page.locator('[data-design-id="home-asks"]').innerText();
      assert(txt.includes('湖边骑行'), 'ask survives cards error');
      assert(txt.includes('148 个新素材'), 'inbox survives cards error');
      assert(txt.includes('策划台交来的稿子没读到'), txt);
    }],
    ['inbox-empty', async page => {
      assert.equal(await page.locator('[data-ask-kind="inbox"]').count(), 0);
      assert.equal(await page.locator('[data-design-id="home-asks"] .nods > li').count(), 2);
      assert.equal(await page.locator('#home-count').textContent(), '2');
    }],
    ['inbox-ready', async page => {
      const txt = await page.locator('[data-ask-kind="inbox"]').innerText();
      assert(txt.includes('148 个新素材') && txt.includes('名字都起好了，看一眼就入库'), txt);
    }],
    ['short-hero', async page => {
      const hero = page.locator('[data-design-id="home-next"]');
      const txt = await hero.innerText();
      assert(txt.includes('看一遍不到 1 分钟'), `expected short duration copy: ${txt}`);
      assert(!txt.includes('挑镜头'), `missing pickFinishedAt must omit time phrase: ${txt}`);
      const reelW = await hero.locator('.reel').evaluate(el => el.getBoundingClientRect().width);
      const spanWidths = await hero.locator('.reel > span').evaluateAll(els => els.map(e => e.getBoundingClientRect().width));
      assert.equal(spanWidths.length, 2);
      assert(spanWidths[0] > reelW * 0.45 && spanWidths[1] > reelW * 0.45, `2-shot reel must fill full width: ${spanWidths} of ${reelW}`);
    }],
  ]) {
    const {ctx, page, errors} = await openPage(1594, 884, 1, mode);
    await check(page);
    assert.deepEqual(errors, []);
    await ctx.close();
  }
} finally {
  await browser.close();
}
"""

"""UI and real-Studio Playwright tests for the footage text review subpage (U3)."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from scripts.intake import asset_library_index as ali  # noqa: E402
from scripts.intake import trip_text  # noqa: E402
from studio.desk.sessions import agent_token, issue_session  # noqa: E402
from studio.project_store import ProjectStore  # noqa: E402
from studio.script_sheet import desk_port as dp  # noqa: E402
from studio.server import StudioApplication  # noqa: E402
from tests.test_desk_runtime import _raw_http  # noqa: E402
from tests.test_trip_text_send import (  # noqa: E402
    make_fake_footage_cli,
    read_fake_cli_state,
    update_fake_cli_state,
)


def _make_mp4(dest: Path, *, color: str = "#3e5c56", size: str = "320x180", duration_s: float = 12.0) -> bool:
    if not shutil.which("ffmpeg"):
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            "ffmpeg", "-y", "-nostdin", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}:d={duration_s}:r=8",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            "-an", str(dest),
        ],
        capture_output=True,
        timeout=30,
    )
    return proc.returncode == 0 and dest.exists()


def _sha_and_size(path: Path) -> tuple[str, int]:
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_size


def _make_asset(
    *,
    asset_id: str,
    rel_path: str,
    title: str,
    file_sha: str,
    file_size: int,
    category: str = "video",
    public_status: str = "可以",
    captured_at: str = "2026-12-20T09:00:00Z",
    place: str = "",
    orientation: str = "横屏",
    duration_ms: int = 12000,
    segments: list[dict] | None = None,
    speech: list[dict] | None = None,
) -> dict:
    return {
        "asset_id": asset_id,
        "title": title,
        "category": category,
        "public_status": public_status,
        "card_path": f"cards/{asset_id}.asset.md",
        "icloud_copy": None,
        "source_project": "trip-src",
        "source": "trip-src",
        "source_relative_path": rel_path,
        "source_sha256": file_sha,
        "source_size": file_size,
        "notes": "",
        "tags": [],
        "uses": [],
        "cuts": [],
        "capturedAt": captured_at,
        "place": place,
        "orientation": orientation,
        "durationMs": duration_ms,
        "segments": list(segments or []),
        "speech": list(speech or []),
        "locations": [{"path": rel_path, "locationId": "local", "kind": "original"}],
        "usage": {"favorites": [], "added": [], "used": []},
    }


def _attach_fake_cli(app: StudioApplication, root: Path, *, supported: bool) -> dict:
    """Wire app.planning_command to a fake mediapilot CLI for real trip_text.{link,send,withdraw}."""
    dp.clear_footage_caches()
    cli_dir = root / ("fake_cli_ok" if supported else "fake_cli_old")
    overrides = {} if supported else {"versionMode": "no_cap"}
    cmd, state_path, script_path = make_fake_footage_cli(cli_dir, **overrides)
    app.planning_command = cmd
    return {"cli_state": state_path, "cli_script": script_path, "cmd": cmd}


class LibraryTextStaticTests(unittest.TestCase):
    def test_contract_and_no_css_collisions(self):
        page_js = (SYSTEM / "studio/static/pages/library-text.js").read_text(encoding="utf-8")
        lib_js = (SYSTEM / "studio/static/pages/library.js").read_text(encoding="utf-8")
        draft_ftr = (SYSTEM / "docs/design-drafts/page-library--footage-text-to-planning--2026-12-26/ftr.js").read_text(encoding="utf-8")
        draft_spec = (SYSTEM / "docs/design-drafts/page-library--footage-text-to-planning--2026-12-26/spec.html").read_text(encoding="utf-8")

        self.assertIn("ctx.tab === 'text'", lib_js)
        self.assertIn("trip_text.send", lib_js)
        self.assertIn("trip_text.link", lib_js)
        self.assertIn("export async function requestAssetsLook", lib_js)

        self.assertIn("from '/ui/workframe.js'", page_js)
        self.assertIn("from '/ui/approval.js'", page_js)
        self.assertIn("from '/ui/clipview.js'", page_js)
        self.assertIn("from '/pages/library.js'", page_js)
        self.assertIn("desk_refused", page_js)
        self.assertIn("send_unsure", page_js)
        self.assertIn("ftr-ic", page_js)
        self.assertIn("ftr-skbar", page_js)
        self.assertIn("isComposing", page_js)
        self.assertIn("keyCode === 229", page_js)
        self.assertIn("策划台里还有", page_js)
        self.assertIn("这一版的画面找不到了", page_js)
        self.assertIn("画面暂时取不到", page_js)
        self.assertNotIn("全部勾上", page_js)

        # Draft sync checks.
        self.assertIn("策划台里还有", draft_ftr)
        self.assertNotIn("docs/tasks/footage-text-review/odw/design-spec.md", draft_spec)

        # No hardcoded hex colors in library-text.js stylesheet.
        css_match = re.search(r"const STYLES = `(.*?)`;", page_js, re.S)
        self.assertIsNotNone(css_match)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", css_match.group(1)), [])

        # No CSS class collisions with shared sheets.
        shared = "\n".join(
            (SYSTEM / "studio/static" / name).read_text(encoding="utf-8")
            for name in ("styles.css", "review.css", "review-cut.css", "workflow.css", "direct.css")
            if (SYSTEM / "studio/static" / name).is_file()
        )
        shared_classes = set(re.findall(r"\.([a-zA-Z][a-zA-Z0-9_-]*)", shared))
        defined = set(re.findall(r"\.(ftr[a-zA-Z0-9_-]*)", css_match.group(1)))
        self.assertEqual(sorted(defined & shared_classes), [])


@unittest.skipUnless(os.environ.get("PLAYWRIGHT_MODULE"), "需要开发机浏览器")
class LibraryTextBrowserTests(unittest.TestCase):
    def _run_pw(self, script: str, cfg: dict) -> dict:
        pw_mod = os.environ["PLAYWRIGHT_MODULE"]
        browser_bin = os.environ.get("VIDEO_RENDER_BROWSER") or os.environ.get("VIDEO_RENDER_TEST_BROWSER") or ""
        node_script = f"""
const cfg = {json.dumps(cfg, ensure_ascii=False)};
const pw = await import({json.dumps(pw_mod)});
const launchOpts = {json.dumps({"executablePath": browser_bin} if browser_bin else {})};
const browser = await pw.chromium.launch(launchOpts);
try {{
{script}
}} finally {{
  await browser.close();
}}
"""
        proc = subprocess.run(
            ["node", "--input-type=module"],
            cwd=SYSTEM,
            input=node_script,
            text=True,
            capture_output=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        lines = [line for line in proc.stdout.splitlines() if line.startswith("RESULT_JSON:")]
        self.assertTrue(lines, f"missing RESULT_JSON in stdout:\n{proc.stdout}")
        return json.loads(lines[-1].split("RESULT_JSON:", 1)[1])

    def _start_studio(self, root: Path, entries: list[dict], *, install_send: bool = False, media_root: Path | None = None):
        state_dir = root / "state"
        media_root = media_root or (root / "media")
        state_dir.mkdir(parents=True, exist_ok=True)
        media_root.mkdir(parents=True, exist_ok=True)
        index = ali.empty_index()
        for entry in entries:
            index, _ = ali.upsert_asset(index, entry)
        index_path = state_dir / "asset-library" / ali.INDEX_NAME
        index_path.parent.mkdir(parents=True, exist_ok=True)
        ali.save_index(index_path, index)

        store = ProjectStore(state_dir)
        app = StudioApplication(store)
        app.asset_index_path = index_path
        app.media_root = media_root
        harness = _attach_fake_cli(app, root, supported=install_send)

        server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        app.video_workflow.origin = base
        app.server = server
        server.desk_sessions = issue_session(state_dir, base + "/")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        sessions = server.desk_sessions
        cookie_pair = sessions.exchange(sessions.link.split("#")[1]).split(";")[0]
        cookie_name, cookie_value = cookie_pair.split("=", 1)
        _bs, bs_body = _raw_http(port, "GET", "/api/bootstrap")
        csrf = bs_body["csrfToken"]
        return server, app, port, base, cookie_name, cookie_value, csrf, state_dir, index_path, harness

    def test_full_interaction_without_and_with_send_ops(self):
        with tempfile.TemporaryDirectory(prefix="ftr-ui-") as tmp:
            root = Path(tmp).resolve()
            media_root = root / "media"
            trip_dir = media_root / "archive" / "2026-12-20_山路"
            trip_dir.mkdir(parents=True, exist_ok=True)

            v1 = trip_dir / "clip_ridge.mp4"
            v2 = trip_dir / "clip_harbor.mp4"
            v3 = trip_dir / "clip_unseen.mp4"
            v4 = trip_dir / "clip_gone.mp4"
            self.assertTrue(_make_mp4(v1, color="#2e564c", duration_s=14.0))
            self.assertTrue(_make_mp4(v2, color="#69483b", duration_s=12.0))
            self.assertTrue(_make_mp4(v3, color="#3a4c5e", duration_s=8.0))
            self.assertTrue(_make_mp4(v4, color="#524e5b", duration_s=9.0))

            s1, z1 = _sha_and_size(v1)
            s2, z2 = _sha_and_size(v2)
            s3, z3 = _sha_and_size(v3)
            s4, z4 = _sha_and_size(v4)
            # Remove v4 file so frame endpoint returns an error (non-version_not_found).
            v4.unlink()

            rel1 = "archive/2026-12-20_山路/clip_ridge.mp4"
            rel2 = "archive/2026-12-20_山路/clip_harbor.mp4"
            rel3 = "archive/2026-12-20_山路/clip_unseen.mp4"
            rel4 = "archive/2026-12-20_山路/clip_gone.mp4"

            id1 = ali.stable_asset_id("trip-src", rel1)
            id2 = ali.stable_asset_id("trip-src", rel2)
            id3 = ali.stable_asset_id("trip-src", rel3)
            id4 = ali.stable_asset_id("trip-src", rel4)

            entries = [
                _make_asset(
                    asset_id=id1,
                    rel_path=rel1,
                    title="2026-12-20_沿山脊往上走",
                    file_sha=s1,
                    file_size=z1,
                    captured_at="2026-12-20T09:00:00Z",
                    duration_ms=14000,
                    segments=[
                        {"startMs": 0, "endMs": 5000, "visual": "背着包沿山脊往上走", "shot": "远景", "bestMs": 3000, "people": True, "by": "ai"},
                        {"startMs": 6000, "endMs": 10000, "visual": "手扶着石头一步一步往上挪", "shot": "中景", "bestMs": 8000, "people": True, "by": "ai"},
                    ],
                    speech=[
                        {"startMs": 6000, "endMs": 8000, "text": "前面那段坡有点陡", "source": "local"},
                    ],
                ),
                _make_asset(
                    asset_id=id2,
                    rel_path=rel2,
                    title="2026-12-20_码头日落",
                    file_sha=s2,
                    file_size=z2,
                    captured_at="2026-12-20T10:00:00Z",
                    duration_ms=12000,
                    segments=[
                        {"startMs": 0, "endMs": 6000, "visual": "太阳快落到水面了", "shot": "远景", "bestMs": 4000, "people": False, "by": "ai"},
                        {"startMs": 6000, "endMs": 12000, "visual": "天边最后一点橙色", "shot": "近景", "bestMs": 9000, "people": False, "by": "ai"},
                    ],
                    speech=[
                        {"startMs": 3000, "endMs": 6000, "text": "你看小朋友在码头那头跑来跑去", "source": "local"},
                    ],
                ),
                _make_asset(
                    asset_id=id3,
                    rel_path=rel3,
                    title="IMG_0099",
                    file_sha=s3,
                    file_size=z3,
                    captured_at="2026-12-20T11:00:00Z",
                    duration_ms=8000,
                    segments=[],
                    speech=[],
                ),
                _make_asset(
                    asset_id=id4,
                    rel_path=rel4,
                    title="2026-12-20_云从山口过",
                    file_sha=s4,
                    file_size=z4,
                    captured_at="2026-12-20T12:00:00Z",
                    duration_ms=9000,
                    segments=[
                        {"startMs": 0, "endMs": 9000, "visual": "云从山口飘过", "shot": "远景", "bestMs": 4000, "people": False, "by": "ai"},
                    ],
                    speech=[],
                ),
                _make_asset(
                    asset_id=ali.stable_asset_id("trip-src", "archive/2026-12-20_山路/priv.mp4"),
                    rel_path="archive/2026-12-20_山路/priv.mp4",
                    title="私密片段",
                    file_sha=s1,
                    file_size=z1,
                    public_status="先别公开",
                    segments=[{"startMs": 0, "endMs": 2000, "visual": "不应显示"}],
                ),
                _make_asset(
                    asset_id=ali.stable_asset_id("trip-src", "archive/2026-12-20_山路/p1.jpg"),
                    rel_path="archive/2026-12-20_山路/p1.jpg",
                    title="山路照片",
                    file_sha=s1,
                    file_size=z1,
                    category="photo",
                ),
            ]

            with mock.patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(media_root)}):
                # Part 1: Without trip_text.send registered -> no entry button on Library, send disabled on subpage,
                # and agent cannot call trip_text.mark (403 browser_required).
                server, app, port, base, cname, cval, csrf, state_dir, _idx, _ = self._start_studio(
                    root / "no-send", entries, install_send=False, media_root=media_root
                )
                try:
                    # Verify agent cannot mark rows.
                    tok = agent_token(state_dir, "helper-bot")
                    agent_hdr = {"X-Desk-Agent": "helper-bot", "Authorization": f"Bearer {tok}", "X-Content-OS-CSRF": csrf}
                    trip_id = hashlib.sha256("archive/2026-12-20_山路".encode("utf-8")).hexdigest()[:16]
                    r1_id = hashlib.sha256(f"{s1}:0:5000:visual".encode("utf-8")).hexdigest()[:32]
                    st_list, list_body = _raw_http(
                        port,
                        "POST",
                        "/api/desk/run/trip_text.show",
                        body={"tripId": trip_id},
                        headers=agent_hdr,
                    )
                    self.assertEqual(st_list, 200, list_body)
                    r1_digest = list_body["data"]["clips"][0]["rows"][0]["digest"]
                    st_mark, mark_body = _raw_http(
                        port,
                        "POST",
                        "/api/desk/run/trip_text.mark",
                        body={"tripId": trip_id, "rows": [{"rowId": r1_id, "digest": r1_digest}], "on": True},
                        headers=agent_hdr,
                    )
                    self.assertEqual(st_mark, 403, mark_body)
                    self.assertEqual(mark_body["error"]["code"], "denied")

                    res1 = self._run_pw(
                        """
const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
const linkDone = p.waitForResponse(r => r.url().includes('/api/desk/run/trip_text.link'));
await p.goto(cfg.base + '/#view=library');
await p.waitForSelector('.lib10 .lib-head');
await linkDone;
await p.waitForTimeout(80);
const hasEntry = await p.locator('[data-design-id="library-ftr-entry"]').count();

await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-card]');
await p.waitForFunction(() => document.querySelector('.ftr-why')?.textContent?.includes('策划台还收不了'));
const checkedCount = await p.locator('[data-ck]:checked').count();
const sendDisabled = await p.locator('[data-send]').isDisabled();
const whyText = (await p.locator('.ftr-why').textContent()).trim();
const unseenCardCount = await p.locator('[data-design-id="ftr-unseen"]').count();
const cardCount = await p.locator('[data-card]').count();
// Scroll v4 card into view so lazy frame img loads and triggers broken-frame diagnosis ("画面暂时取不到").
await p.locator('[data-card]').last().scrollIntoViewIfNeeded();
await p.waitForFunction(() => [...document.querySelectorAll('[data-design-id="ftr-frame-gone"]')].length >= 1);
const goneTexts = await p.locator('[data-design-id="ftr-frame-gone"]').allTextContents();

// Also simulate 404 version_not_found on one frame URL to verify the second copy.
await p.route(/\\/api\\/footage\\/frame\\/.*/, async route => {
  const u = route.request().url();
  if (u.includes(cfg.id1)) {
    await route.fulfill({status: 404, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'version_not_found', message: 'not found'}})});
    return;
  }
  await route.continue();
});
await p.reload();
await p.waitForFunction(() => [...document.querySelectorAll('[data-design-id="ftr-frame-gone"]')].some(el => el.textContent.includes('这一版的画面找不到了')));
const goneTexts2 = await p.locator('[data-design-id="ftr-frame-gone"]').allTextContents();

console.log('RESULT_JSON:' + JSON.stringify({hasEntry, checkedCount, sendDisabled, whyText, unseenCardCount, cardCount, goneTexts, goneTexts2}));
await ctx.close();
""",
                        {"base": base, "cname": cname, "cval": cval, "id1": id1},
                    )
                    self.assertEqual(res1["hasEntry"], 0)
                    self.assertEqual(res1["checkedCount"], 0)
                    self.assertTrue(res1["sendDisabled"])
                    self.assertEqual(res1["whyText"], "策划台还收不了，勾好的都在")
                    self.assertEqual(res1["unseenCardCount"], 1)
                    # v3 has 0 rows -> must NOT draw a card (only v1, v2, v4 draw cards).
                    self.assertEqual(res1["cardCount"], 3)
                    self.assertTrue(any("画面暂时取不到" in t for t in res1["goneTexts"]), res1["goneTexts"])
                    self.assertTrue(any("这一版的画面找不到了" in t for t in res1["goneTexts2"]), res1["goneTexts2"])
                finally:
                    server.shutdown()
                    server.server_close()

                # Part 2: With fake trip_text.{link,send,withdraw} -> full walkthrough + narrow 390 + send states.
                server2, app2, _port2, base2, cname2, cval2, _csrf2, _sd2, _idx2, harness = self._start_studio(
                    root / "with-send", entries, install_send=True, media_root=media_root
                )
                try:
                    # Control endpoint for toggling fake link/send/withdraw states during Playwright test.
                    control = {"harness": harness}
                    orig_post = app2.handler()

                    res2 = self._run_pw(
                        """
const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
const errs = [];
p.on('pageerror', e => errs.push(String(e)));

// Entry button visible on Library page when trip_text.send is registered.
await p.goto(cfg.base + '/#view=library');
await p.waitForSelector('[data-design-id="library-ftr-entry"]');
await p.click('[data-design-id="library-ftr-entry"]');
await p.waitForSelector('[data-card]');

// 1. Default 0 checked, right paper empty.
const initChecked = await p.locator('[data-ck]:checked').count();
const initEmpty = await p.locator('[data-design-id="ftr-out-empty"]').isVisible();

// 2. Check first row -> appears verbatim in right paper.
const firstRowId = await p.locator('.ftr-row').first().getAttribute('data-row');
await p.click(`[data-ck="${firstRowId}"]`);
await p.waitForSelector(`[data-line="${firstRowId}"]`);
const rightLineText = (await p.locator(`[data-line="${firstRowId}"] .ftr-lb`).textContent()).trim();

// 3. Whole-card check on 码头日落 skips flagged row ("提到孩子").
const harborCard = p.locator('[data-card]').filter({hasText: '码头日落'});
await harborCard.locator('[data-all]').click();
await p.waitForSelector('[data-design-id="ftr-card-skip"]');
const skipNote = (await harborCard.locator('[data-design-id="ftr-card-skip"]').textContent()).trim();
const harborPickedCount = await harborCard.locator('[data-ck]:checked').count();

// 4. IME composition Enter does NOT save; Escape does NOT save; Enter saves; Undo reverts and unchecks.
await p.click(`[data-text="${firstRowId}"]`);
const ta = p.locator(`[data-edit="${firstRowId}"]`);
await ta.waitFor();
await ta.fill('正在拼音输入');
await ta.dispatchEvent('keydown', {key: 'Enter', isComposing: true, keyCode: 229, bubbles: true});
const stillEditingAfterIme = await p.locator(`[data-edit="${firstRowId}"]`).count();
await ta.press('Escape');
const afterEscText = (await p.locator(`[data-text="${firstRowId}"]`).textContent()).trim();

await p.click(`[data-text="${firstRowId}"]`);
await p.locator(`[data-edit="${firstRowId}"]`).fill('背着包沿山脊慢慢往上走');
await p.locator(`[data-edit="${firstRowId}"]`).press('Enter');
await p.waitForSelector(`[data-undo="${firstRowId}"]`);
const editedText = (await p.locator(`[data-text="${firstRowId}"]`).textContent()).trim();
const editedRight = (await p.locator(`[data-line="${firstRowId}"] .ftr-lb`).textContent()).trim();

// Undo edit -> restores original text and unchecks per server.
await p.click(`[data-undo="${firstRowId}"]`);
await p.waitForFunction(id => !document.querySelector(`[data-undo="${id}"]`), firstRowId);
const undoneText = (await p.locator(`[data-text="${firstRowId}"]`).textContent()).trim();
const undoneChecked = await p.locator(`[data-ck="${firstRowId}"]`).isChecked();

// Re-check firstRowId for sending.
await p.click(`[data-ck="${firstRowId}"]`);
await p.waitForSelector(`[data-line="${firstRowId}"]`);

// 5. Who selection ("我") updates card, right paper, and filter count.
const nowhoBefore = (await p.locator('[data-filter="nowho"] i').textContent()).trim();
await p.locator('[data-who][data-val="我"]').first().click();
await p.waitForSelector('[data-design-id="ftr-who-set"]');
const nowhoAfter = (await p.locator('[data-filter="nowho"] i').textContent()).trim();
const rightHasWho = (await p.locator('[data-paper]').textContent()).includes('画面里的人：我');

// 6. Filter switches and reflects counts.
await p.click('[data-filter="talk"]');
const talkCards = await p.locator('[data-card]').count();
await p.click('[data-filter="all"]');

// 7. Click time opens clipview without "加进作品" footer.
await p.locator('.ftr-t').first().click();
await p.waitForSelector('dialog.clipd[open]');
const footerHidden = await p.locator('dialog.clipd [data-footer]').isHidden();
await p.locator('dialog.clipd [data-close]').click();

// 8. Send to planning desk -> verify payload matches right paper verbatim.
const rightRowsBeforeSend = await p.locator('[data-paper] [data-line]').evaluateAll(els =>
  els.map(el => ({id: el.dataset.line, body: el.querySelector('.ftr-lb')?.textContent || ''}))
);
await p.click('[data-send]');
await p.waitForSelector('[data-design-id="ftr-sent"]');
const sentBanner = (await p.locator('[data-design-id="ftr-sent"]').textContent()).trim();
const sendBtnAfterSent = await p.locator('[data-send]').count();

// 9. Edit a picked row after send -> "改过，还没重传" + "更新到策划台" -> update send.
await p.click(`[data-text="${firstRowId}"]`);
await p.locator(`[data-edit="${firstRowId}"]`).fill('背着包沿山脊往上走一段');
await p.locator(`[data-edit="${firstRowId}"]`).press('Enter');
await p.waitForSelector('[data-design-id="ftr-diff"]');
const diffCopy = (await p.locator('[data-design-id="ftr-diff"]').textContent()).trim();
const updateBtnText = (await p.locator('[data-send]').textContent()).trim();
await p.click('[data-send]');
await p.waitForFunction(() => !document.querySelector('[data-design-id="ftr-diff"]'));

// 10. Withdraw flow -> dialog default focus on "先不", confirm clears sent while keeping picks.
await p.click('[data-withdraw]');
await p.waitForSelector('dialog[data-design-id="ftr-withdraw"][open]');
const defaultFocused = await p.evaluate(() => document.activeElement?.textContent?.trim() || '');
await p.click('[data-wd-yes]');
await p.waitForFunction(() => !document.querySelector('[data-design-id="ftr-sent"]'));
const pickedAfterWithdraw = await p.locator('[data-ck]:checked').count();

// 11. 390px narrow viewport -> no horizontal scroll, sheet expands and collapses.
await p.setViewportSize({width: 390, height: 844});
await p.waitForTimeout(150);
const h390 = await p.evaluate(() => ({sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth}));
await p.click('[data-sheet]');
const sheetExpandedLabel = (await p.locator('[data-sheet]').textContent()).trim();
const h390Open = await p.evaluate(() => ({sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth}));

console.log('RESULT_JSON:' + JSON.stringify({
  errs, initChecked, initEmpty, rightLineText, skipNote, harborPickedCount,
  stillEditingAfterIme, afterEscText, editedText, editedRight, undoneText, undoneChecked,
  nowhoBefore, nowhoAfter, rightHasWho, talkCards, footerHidden, rightRowsBeforeSend,
  sentBanner, sendBtnAfterSent, diffCopy, updateBtnText, defaultFocused, pickedAfterWithdraw,
  h390, sheetExpandedLabel, h390Open,
}));
await ctx.close();
""",
                        {"base": base2, "cname": cname2, "cval": cval2},
                    )

                    self.assertEqual(res2["errs"], [])
                    self.assertEqual(res2["initChecked"], 0)
                    self.assertTrue(res2["initEmpty"])
                    self.assertEqual(res2["rightLineText"], "背着包沿山脊往上走")
                    self.assertEqual(res2["skipNote"], "有 1 行提到孩子，没替你勾")
                    self.assertEqual(res2["harborPickedCount"], 2)
                    self.assertEqual(res2["stillEditingAfterIme"], 1)
                    self.assertEqual(res2["afterEscText"], "背着包沿山脊往上走")
                    self.assertEqual(res2["editedText"], "背着包沿山脊慢慢往上走")
                    self.assertEqual(res2["editedRight"], "背着包沿山脊慢慢往上走")
                    self.assertEqual(res2["undoneText"], "背着包沿山脊往上走")
                    self.assertFalse(res2["undoneChecked"])
                    self.assertEqual(res2["nowhoBefore"], "1")
                    self.assertEqual(res2["nowhoAfter"], "0")
                    self.assertTrue(res2["rightHasWho"])
                    self.assertEqual(res2["talkCards"], 2)
                    self.assertTrue(res2["footerHidden"])
                    self.assertIn("已传 3 行", res2["sentBanner"])
                    self.assertEqual(res2["sendBtnAfterSent"], 0)
                    self.assertIn("和策划台里的不一样：改了 1 行", res2["diffCopy"])
                    self.assertEqual(res2["updateBtnText"], "更新到策划台")
                    self.assertEqual(res2["defaultFocused"], "先不")
                    self.assertEqual(res2["pickedAfterWithdraw"], 3)
                    self.assertLessEqual(res2["h390"]["sw"], res2["h390"]["cw"])
                    self.assertEqual(res2["sheetExpandedLabel"], "收起")
                    self.assertLessEqual(res2["h390Open"]["sw"], res2["h390Open"]["cw"])

                    # Verify first send payload matches right paper row IDs and default name verbatim.
                    cli_calls = read_fake_cli_state(harness["cli_state"])["calls"]
                    send_calls = [c for c in cli_calls if c["argv"][:2] == ["footage", "send"]]
                    withdraw_calls = [c for c in cli_calls if c["argv"][:2] == ["footage", "withdraw"]]
                    self.assertGreaterEqual(len(send_calls), 2)
                    first_send = send_calls[0]["payload"]
                    self.assertEqual(first_send["title"], "12 月 20 日那趟")
                    sent_row_ids = [line["lineId"] for c in first_send["clips"] for line in c["lines"]]
                    right_row_ids = [r["id"] for r in res2["rightRowsBeforeSend"]]
                    self.assertEqual(sent_row_ids, right_row_ids)
                    self.assertEqual(first_send["clips"][0]["people"], "我")
                    self.assertEqual(len(withdraw_calls), 1)

                    # Part 3: Verify failed send (502), desk_refused (409), offline, unlinked, non-blocking entry, and private -> gone.
                    update_fake_cli_state(harness["cli_state"], sendMode="server_error")
                    res_fail = self._run_pw(
                        """
const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-send]');
await p.click('[data-send]');
await p.waitForSelector('[data-design-id="ftr-fail"]');
const failText = (await p.locator('[data-design-id="ftr-fail"]').textContent()).trim();
const retryBtn = (await p.locator('[data-send]').textContent()).trim();
console.log('RESULT_JSON:' + JSON.stringify({failText, retryBtn}));
await ctx.close();
""",
                        {"base": base2, "cname": cname2, "cval": cval2},
                    )
                    self.assertEqual(res_fail["failText"], "没传完，策划台里还没有")
                    self.assertEqual(res_fail["retryBtn"], "再传一次")

                    # desk_refused displays Planning Desk's Chinese reason verbatim.
                    update_fake_cli_state(harness["cli_state"], sendMode="refused_other_computer")
                    res_refused = self._run_pw(
                        """
const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-send]');
await p.click('[data-send]');
await p.waitForSelector('[data-design-id="ftr-fail"]');
const failText = (await p.locator('[data-design-id="ftr-fail"]').textContent()).trim();
console.log('RESULT_JSON:' + JSON.stringify({failText}));
await ctx.close();
""",
                        {"base": base2, "cname": cname2, "cval": cval2},
                    )
                    self.assertEqual(res_refused["failText"], "这一趟已在另一台电脑传过，请先在策划台确认")

                    # send_unsure displays uncertain message verbatim with retry button "再传一次".
                    update_fake_cli_state(harness["cli_state"], sendMode="bad_json")
                    res_unsure = self._run_pw(
                        """
const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-send]');
await p.click('[data-send]');
await p.waitForSelector('[data-design-id="ftr-fail"]');
const failText = (await p.locator('[data-design-id="ftr-fail"]').textContent()).trim();
const retryBtn = (await p.locator('[data-send]').textContent()).trim();
console.log('RESULT_JSON:' + JSON.stringify({failText, retryBtn}));
await ctx.close();
""",
                        {"base": base2, "cname": cname2, "cval": cval2},
                    )
                    self.assertEqual(res_unsure["failText"], "不确定传完没有，再传一次不会重复。")
                    self.assertEqual(res_unsure["retryBtn"], "再传一次")

                    # Send cleanly, then mark clip 2 as 先别公开 -> page shows "少了 2 行" and "更新到策划台".
                    update_fake_cli_state(harness["cli_state"], sendMode="ok")
                    res_sent_again = self._run_pw(
                        """
const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-send]');
await p.click('[data-send]');
await p.waitForSelector('[data-design-id="ftr-sent"]');
console.log('RESULT_JSON:' + JSON.stringify({ok: true}));
await ctx.close();
""",
                        {"base": base2, "cname": cname2, "cval": cval2},
                    )
                    self.assertTrue(res_sent_again["ok"])

                    idx2 = ali.load_index(_idx2)
                    target2 = next(a for a in idx2["assets"] if a["asset_id"] == id2)
                    updated2 = {**target2, "public_status": "先别公开"}
                    if isinstance(updated2.get("versions"), list):
                        updated2["versions"] = [{**v, "public_status": "先别公开"} for v in updated2["versions"]]
                    idx2, _ = ali.upsert_asset(idx2, updated2)
                    ali.save_index(_idx2, idx2)
                    res_gone = self._run_pw(
                        """
const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-design-id="ftr-diff"]');
const diffText = (await p.locator('[data-design-id="ftr-diff"]').textContent()).trim();
const sendLabel = (await p.locator('[data-send]').textContent()).trim();
console.log('RESULT_JSON:' + JSON.stringify({diffText, sendLabel}));
await ctx.close();
""",
                        {"base": base2, "cname": cname2, "cval": cval2},
                    )
                    self.assertIn("少了 2 行", res_gone["diffText"])
                    self.assertEqual(res_gone["sendLabel"], "更新到策划台")

                    # Offline: entry button still appears on Library (since state != unsupported),
                    # and page renders without waiting for a slow trip_text.link.
                    update_fake_cli_state(harness["cli_state"], sendMode="ok", listMode="offline", listDelay=0.4)
                    dp.clear_footage_caches()
                    res_off = self._run_pw(
                        """
const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
await p.goto(cfg.base + '/#view=library');
await p.waitForSelector('.lib10 .lib-head');
const entryBeforeLink = await p.locator('[data-design-id="library-ftr-entry"]').count();
await p.waitForSelector('[data-design-id="library-ftr-entry"]');
const entryAfterLink = await p.locator('[data-design-id="library-ftr-entry"]').count();
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForFunction(() => document.querySelector('.ftr-why')?.textContent?.includes('连不上'));
const why = (await p.locator('.ftr-why').textContent()).trim();
const disabled = await p.locator('[data-send]').isDisabled();
console.log('RESULT_JSON:' + JSON.stringify({entryBeforeLink, entryAfterLink, why, disabled}));
await ctx.close();
""",
                        {"base": base2, "cname": cname2, "cval": cval2},
                    )
                    self.assertEqual(res_off["entryBeforeLink"], 0)
                    self.assertEqual(res_off["entryAfterLink"], 1)
                    self.assertEqual(res_off["why"], "策划台连不上，勾好的都在，连上再传")
                    self.assertTrue(res_off["disabled"])

                    update_fake_cli_state(harness["cli_state"], listMode="unlinked", listDelay=0.0)
                    dp.clear_footage_caches()
                    res_unlinked = self._run_pw(
                        """
const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-link]');
const why = (await p.locator('.ftr-why').textContent()).trim();
const btn = (await p.locator('[data-link]').textContent()).trim();
console.log('RESULT_JSON:' + JSON.stringify({why, btn}));
await ctx.close();
""",
                        {"base": base2, "cname": cname2, "cval": cval2},
                    )
                    self.assertEqual(res_unlinked["why"], "还没连策划台，勾好的都在")
                    self.assertEqual(res_unlinked["btn"], "去连接")
                finally:
                    server2.shutdown()
                    server2.server_close()

    def test_empty_unreadable_and_denied_states(self):
        """BE-11 & TEST-04: empty vs unreadable vs denied must render distinctly."""
        with tempfile.TemporaryDirectory(prefix="ftr-states-") as tmp:
            root = Path(tmp).resolve()
            with mock.patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(root / "media")}):
                # 1. Empty index -> empty state (no trip select).
                server, app, _port, base, cname, cval, _csrf, _sd, index_path, _ = self._start_studio(
                    root / "empty", [], install_send=False
                )
                try:
                    res = self._run_pw(
                        """
const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-design-state="empty"]');
const title = (await p.locator('.desk-state strong').textContent()).trim();
const hasSelect = await p.locator('[data-trip-select]').count();
console.log('RESULT_JSON:' + JSON.stringify({title, hasSelect}));
await ctx.close();
""",
                        {"base": base, "cname": cname, "cval": cval},
                    )
                    self.assertEqual(res["title"], "还没有逐段看过的视频")
                    self.assertEqual(res["hasSelect"], 0)

                    # 2. Corrupt index -> unreadable error state (NEVER empty).
                    index_path.write_text("{corrupt json", encoding="utf-8")
                    res_err = self._run_pw(
                        """
const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-design-state="error"]');
const title = (await p.locator('.desk-state strong').textContent()).trim();
const btn = (await p.locator('.desk-state [data-state-action]').textContent()).trim();
console.log('RESULT_JSON:' + JSON.stringify({title, btn}));
await ctx.close();
""",
                        {"base": base, "cname": cname, "cval": cval},
                    )
                    self.assertEqual(res_err["title"], "素材清单读不出来")
                    self.assertEqual(res_err["btn"], "再读一次")

                    # 3. Denied (403 folder_denied) -> denied state.
                    orig_cmd = app.registry._commands["trip_text.list"]

                    def deny_handler(ctx_req, op, val):
                        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "没有文件夹权限"}}

                    app.registry._commands["trip_text.list"] = dataclasses.replace(orig_cmd, handler=deny_handler)
                    try:
                        res_den = self._run_pw(
                            """
const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-design-state="denied"]');
const action = await p.locator('.desk-state [data-state-action]').getAttribute('data-state-action');
console.log('RESULT_JSON:' + JSON.stringify({action}));
await ctx.close();
""",
                            {"base": base, "cname": cname, "cval": cval},
                        )
                        self.assertEqual(res_den["action"], "settings")
                    finally:
                        app.registry._commands["trip_text.list"] = orig_cmd
                finally:
                    server.shutdown()
                    server.server_close()

    def test_review_regressions_red_green(self):
        """Item 18: 8 regressions (slow label + immediate pick, switch trip, leave to library,
        double-click send, fix failure keeps typed text, row_changed retry succeeds, IME Esc,
        cancel approval does not leave look-running notice)."""
        with tempfile.TemporaryDirectory(prefix="ftr-reg-") as tmp:
            root = Path(tmp).resolve()
            media_root = root / "media"
            trip_a = media_root / "archive" / "2026-12-20_山路"
            trip_b = media_root / "archive" / "2026-12-10_海边"
            trip_a.mkdir(parents=True, exist_ok=True)
            trip_b.mkdir(parents=True, exist_ok=True)

            va1 = trip_a / "a1.mp4"
            va2 = trip_a / "a2_unseen.mp4"
            vb1 = trip_b / "b1.mp4"
            self.assertTrue(_make_mp4(va1, color="#2e564c", duration_s=12.0))
            self.assertTrue(_make_mp4(va2, color="#3a4c5e", duration_s=8.0))
            self.assertTrue(_make_mp4(vb1, color="#69483b", duration_s=10.0))

            sa1, za1 = _sha_and_size(va1)
            sa2, za2 = _sha_and_size(va2)
            sb1, zb1 = _sha_and_size(vb1)

            rela1 = "archive/2026-12-20_山路/a1.mp4"
            rela2 = "archive/2026-12-20_山路/a2_unseen.mp4"
            relb1 = "archive/2026-12-10_海边/b1.mp4"

            ida1 = ali.stable_asset_id("trip-src", rela1)
            ida2 = ali.stable_asset_id("trip-src", rela2)
            idb1 = ali.stable_asset_id("trip-src", relb1)

            entries = [
                _make_asset(
                    asset_id=ida1,
                    rel_path=rela1,
                    title="2026-12-20_山脊路",
                    file_sha=sa1,
                    file_size=za1,
                    captured_at="2026-12-20T09:00:00Z",
                    duration_ms=12000,
                    segments=[
                        {"startMs": 0, "endMs": 4000, "visual": "第一段山脊画面", "shot": "远景", "bestMs": 2000, "people": True, "by": "ai"},
                        {"startMs": 4000, "endMs": 8000, "visual": "第二段石头坡", "shot": "中景", "bestMs": 6000, "people": True, "by": "ai"},
                        {"startMs": 8000, "endMs": 12000, "visual": "第三段回头看", "shot": "远景", "bestMs": 10000, "people": False, "by": "ai"},
                    ],
                ),
                _make_asset(
                    asset_id=ida2,
                    rel_path=rela2,
                    title="IMG_200",
                    file_sha=sa2,
                    file_size=za2,
                    captured_at="2026-12-20T09:30:00Z",
                    duration_ms=8000,
                    segments=[],
                ),
                _make_asset(
                    asset_id=idb1,
                    rel_path=relb1,
                    title="2026-12-10_海浪",
                    file_sha=sb1,
                    file_size=zb1,
                    captured_at="2026-12-10T15:00:00Z",
                    duration_ms=10000,
                    segments=[
                        {"startMs": 0, "endMs": 5000, "visual": "浪花拍打沙滩", "shot": "远景", "bestMs": 2000, "people": False, "by": "ai"},
                    ],
                ),
            ]

            with mock.patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(media_root)}):
                server, app, _port, base, cname, cval, _csrf, _sd, index_path, harness = self._start_studio(
                    root / "reg", entries, install_send=True, media_root=media_root
                )
                ctrl = {
                    "label_delay": 0.0,
                    "mark_delay": 0.0,
                    "fix_delay": 0.0,
                    "show_delay": 0.0,
                    "fix_fail": False,
                    "fix_conflict_once": False,
                    "send_delay": 0.0,
                }

                # Wrap label, mark, fix, show, send to inject deterministic timings/errors.
                orig_label = app.registry._commands["trip_text.label"]
                orig_mark = app.registry._commands["trip_text.mark"]
                orig_fix = app.registry._commands["trip_text.fix"]
                orig_show = app.registry._commands["trip_text.show"]
                orig_send = app.registry._commands["trip_text.send"]

                def label_wrap(ctx_req, op, val):
                    if ctrl["label_delay"] > 0:
                        time.sleep(ctrl["label_delay"])
                    return orig_label.handler(ctx_req, op, val)

                def mark_wrap(ctx_req, op, val):
                    if ctrl["mark_delay"] > 0:
                        time.sleep(ctrl["mark_delay"])
                    return orig_mark.handler(ctx_req, op, val)

                def fix_wrap(ctx_req, op, val):
                    if ctrl["fix_delay"] > 0:
                        time.sleep(ctrl["fix_delay"])
                    if ctrl["fix_fail"]:
                        return 503, {"ok": False, "error": {"code": "index_unreadable", "message": "暂时写不进去"}}
                    if ctrl["fix_conflict_once"]:
                        ctrl["fix_conflict_once"] = False
                        # Mutate index text behind the page's back so reload sees the new text + new digest.
                        trip_text.fix_row(app, val["tripId"], val["rowId"], val["digest"], "服务端已更新的句子", is_agent=True)
                        return 409, {"ok": False, "error": {"code": "row_changed", "message": "这一行文字刚刚变过了"}}
                    return orig_fix.handler(ctx_req, op, val)

                def show_wrap(ctx_req, op, val):
                    if ctrl["show_delay"] > 0:
                        time.sleep(ctrl["show_delay"])
                    return orig_show.handler(ctx_req, op, val)

                def send_wrap(ctx_req, op, val):
                    if ctrl["send_delay"] > 0:
                        time.sleep(ctrl["send_delay"])
                    return orig_send.handler(ctx_req, op, val)

                app.registry._commands["trip_text.label"] = dataclasses.replace(orig_label, handler=label_wrap)
                app.registry._commands["trip_text.mark"] = dataclasses.replace(orig_mark, handler=mark_wrap)
                app.registry._commands["trip_text.fix"] = dataclasses.replace(orig_fix, handler=fix_wrap)
                app.registry._commands["trip_text.show"] = dataclasses.replace(orig_show, handler=show_wrap)
                app.registry._commands["trip_text.send"] = dataclasses.replace(orig_send, handler=send_wrap)

                # Provide fake vision so assets.look triggers real 428 approval modal.
                class FakeVision:
                    via = "Codex"
                    billing = "quota"

                    def __call__(self, *args, **kwargs):
                        return '{"segments":[]}'

                app.footage_vision = FakeVision()

                from http.server import BaseHTTPRequestHandler

                class CtrlH(BaseHTTPRequestHandler):
                    def log_message(self, *args):
                        pass

                    def do_POST(self):
                        n = int(self.headers.get("Content-Length") or "0")
                        body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                        ctrl.update(body)
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(b'{"ok":true}')

                ctrl_srv = ThreadingHTTPServer(("127.0.0.1", 0), CtrlH)
                ctrl_base = f"http://127.0.0.1:{ctrl_srv.server_address[1]}"
                threading.Thread(target=ctrl_srv.serve_forever, daemon=True).start()

                try:
                    res = self._run_pw(
                        """
const setCtrl = async patch => {
  await fetch(cfg.ctrl, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(patch)});
};
const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();

await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-card]');
const rowIds = await p.locator('.ftr-row').evaluateAll(els => els.map(e => e.dataset.row));
const [r0, r1, r2] = rowIds;

// (1) Slow label (500ms) + immediate check -> stays checked, in right panel, and persists after reload.
await setCtrl({label_delay: 0.5});
await p.locator('[data-who][data-val="我"]').first().click();
await p.locator(`[data-ck="${r0}"]`).click();
await p.waitForTimeout(1000);
const r0CheckedAfterLabel = await p.locator(`[data-ck="${r0}"]`).isChecked();
const r0InRightAfterLabel = (await p.locator(`[data-line="${r0}"]`).count()) === 1;
await setCtrl({label_delay: 0});
await p.reload();
await p.waitForSelector(`[data-ck="${r0}"]`);
const r0CheckedAfterReload = await p.locator(`[data-ck="${r0}"]`).isChecked();

// (2) Check r1 then immediately switch trip and switch back -> r1 stays checked.
await setCtrl({mark_delay: 0.25});
await p.locator(`[data-ck="${r1}"]`).click();
const opts = await p.locator('[data-trip-select] option').evaluateAll(els => els.map(o => o.value));
await p.selectOption('[data-trip-select]', opts[1]);
await p.waitForFunction(() => document.querySelector('.ftr-card')?.textContent?.includes('海浪'));
await p.waitForTimeout(350);
await p.selectOption('[data-trip-select]', opts[0]);
await p.waitForSelector(`[data-ck="${r1}"]`);
const r1CheckedAfterSwitch = await p.locator(`[data-ck="${r1}"]`).isChecked();

// (3) Check r2 then immediately click breadcrumb back to Library, then return -> r2 stays checked.
await p.locator(`[data-ck="${r2}"]`).click();
await p.click('[data-go="library"]');
await p.waitForSelector('.lib10 .lib-head');
await p.waitForTimeout(350);
await setCtrl({mark_delay: 0});
await p.click('[data-design-id="library-ftr-entry"]');
await p.waitForSelector(`[data-ck="${r2}"]`);
const r2CheckedAfterLeave = await p.locator(`[data-ck="${r2}"]`).isChecked();

// (4) Double-click "传到策划台" sends only ONCE.
await setCtrl({send_delay: 0.25});
await p.evaluate(() => {
  const b = document.querySelector('[data-send]');
  b.click();
  b.click();
});
await p.waitForSelector('[data-design-id="ftr-sent"]');
await setCtrl({send_delay: 0});

// (5) Fix failure keeps textarea open with user's typed text.
await setCtrl({fix_fail: true});
await p.click(`[data-text="${r0}"]`);
await p.locator(`[data-edit="${r0}"]`).fill('用户新打的一句话');
await p.locator(`[data-edit="${r0}"]`).press('Enter');
await p.waitForSelector('.ftr-row-err');
const failEditOpen = (await p.locator(`[data-edit="${r0}"]`).count()) === 1;
const failEditValue = failEditOpen ? await p.locator(`[data-edit="${r0}"]`).inputValue() : '';
await p.keyboard.press('Escape');
await setCtrl({fix_fail: false});

// (6) row_changed reloads fresh digest & shows server text, then pressing Enter again succeeds!
await setCtrl({fix_conflict_once: true});
await p.click(`[data-text="${r1}"]`);
await p.locator(`[data-edit="${r1}"]`).fill('我要改成的句子');
await p.locator(`[data-edit="${r1}"]`).press('Enter');
let conflictMsg = '';
let r1AfterRetry = '';
try {
  await p.waitForFunction(() => document.querySelector('.ftr-row-err')?.textContent?.includes('再按一次回车'), null, {timeout: 3000});
  conflictMsg = (await p.locator('.ftr-row-err').textContent()).trim();
  await p.locator(`[data-edit="${r1}"]`).press('Enter');
  await p.waitForFunction(id => !document.querySelector(`[data-edit="${id}"]`), r1, {timeout: 3000});
  r1AfterRetry = (await p.locator(`[data-text="${r1}"]`).textContent()).trim();
} catch {
  conflictMsg = (await p.locator('.ftr-row-err').allTextContents()).join(' ').trim();
  if (await p.locator(`[data-edit="${r1}"]`).count()) await p.keyboard.press('Escape');
  r1AfterRetry = (await p.locator(`[data-text="${r1}"]`).textContent()).trim();
}

// (7) IME composition active + Escape does NOT cancel editing.
await p.click(`[data-text="${r2}"]`);
const ta2 = p.locator(`[data-edit="${r2}"]`);
await ta2.fill('拼音候选中');
await ta2.dispatchEvent('keydown', {key: 'Escape', isComposing: true, keyCode: 229, bubbles: true});
const imeEscStillOpen = (await p.locator(`[data-edit="${r2}"]`).count()) === 1;
const imeEscVal = imeEscStillOpen ? await p.locator(`[data-edit="${r2}"]`).inputValue() : '';
if (imeEscStillOpen) await ta2.press('Escape');

// (8) AI look approval modal -> clicking "先不" does NOT show "正在逐段看一遍".
await p.click('[data-ai]');
await p.waitForSelector('dialog.desk-signoff[open]', {timeout: 5000});
await p.click('dialog.desk-signoff [data-cancel]');
await p.waitForFunction(() => !document.querySelector('dialog.desk-signoff[open]'), null, {timeout: 5000});
await p.waitForTimeout(150);
const lookNoteAfterCancel = (await p.locator('.ftr-ai-note').allTextContents()).join(' ').trim();

// (9) Slow trip_text.fix (r1) + slow quiet trip_text.show while user is editing r2 in the same card:
// r2's textarea DOM node, typed text, caret selection, and active IME composition must survive untouched
// without firing focusout/commit for r2, while r1 still reflects its saved state.
await setCtrl({fix_delay: 0.35, show_delay: 0.25});
const step9FixRows = [];
let step9ShowDone = 0;
let step9FixR1Done = 0;
const onReq = req => {
  if (req.url().includes('/api/desk/run/trip_text.fix')) {
    try { step9FixRows.push(JSON.parse(req.postData() || '{}').rowId || ''); } catch { step9FixRows.push('?'); }
  }
};
const onResp = resp => {
  if (resp.url().includes('/api/desk/run/trip_text.fix') && resp.status() === 200) step9FixR1Done += 1;
  if (resp.url().includes('/api/desk/run/trip_text.show') && resp.status() === 200) step9ShowDone += 1;
};
p.on('request', onReq);
p.on('response', onResp);

await p.click(`[data-text="${r1}"]`);
await p.locator(`[data-edit="${r1}"]`).fill('第一行慢保存的新句子');
await p.locator(`[data-edit="${r1}"]`).press('Enter');

// Immediately click r2 while r1's trip_text.fix is still in flight.
await p.click(`[data-text="${r2}"]`);
const step9Ta2 = p.locator(`[data-edit="${r2}"]`);
await step9Ta2.waitFor();
await step9Ta2.fill('正在打的半句话');
await p.evaluate(id => {
  const ta = document.querySelector(`[data-edit="${id}"]`);
  window.__step9Ta2 = ta;
  window.__step9Events = [];
  ta.setSelectionRange(3, 5);
  ta.addEventListener('blur', () => window.__step9Events.push('blur'));
  ta.addEventListener('focusout', () => window.__step9Events.push('focusout'));
  ta.addEventListener('compositionstart', () => window.__step9Events.push('compositionstart'));
  ta.addEventListener('compositionend', () => window.__step9Events.push('compositionend'));
}, r2);
const cdp = await ctx.newCDPSession(p);
await cdp.send('Input.imeSetComposition', {text: 'pingyin', selectionStart: 7, selectionEnd: 7});

// Wait for BOTH r1's trip_text.fix AND the subsequent quiet trip_text.show to complete.
const step9Deadline = Date.now() + 5000;
while ((step9FixR1Done < 1 || step9ShowDone < 1) && Date.now() < step9Deadline) {
  await p.waitForTimeout(30);
}
await p.waitForTimeout(150);

const step9After = await p.evaluate(id => {
  const live = document.querySelector(`[data-edit="${id}"]`);
  return {
    stillOpen: Boolean(live),
    sameNode: live === window.__step9Ta2,
    connected: Boolean(window.__step9Ta2?.isConnected),
    activeIsSame: document.activeElement === window.__step9Ta2,
    value: live ? live.value : '',
    selStart: live ? live.selectionStart : -1,
    selEnd: live ? live.selectionEnd : -1,
    events: window.__step9Events || [],
    r1UndoVisible: Boolean(document.querySelector('[data-undo]')),
  };
}, r2);

// Finish IME composition cleanly and verify Escape still exits edit without saving r2.
await cdp.send('Input.imeSetComposition', {text: '', selectionStart: 0, selectionEnd: 0});
if (step9After.stillOpen) await p.locator(`[data-edit="${r2}"]`).press('Escape');
await cdp.detach();
const step9SuccessFixRows = [...step9FixRows];

// Also verify: slow failing trip_text.fix on r1 while editing r2 stashes r1's draft & error
// without closing or disturbing r2's live textarea, and clicking r1 afterward restores its draft for retry.
await setCtrl({fix_delay: 0.25, show_delay: 0, fix_fail: true});
let step9FailDone = 0;
const onFailResp = resp => {
  if (resp.url().includes('/api/desk/run/trip_text.fix') && resp.status() === 503) step9FailDone += 1;
};
p.on('response', onFailResp);
await p.click(`[data-text="${r1}"]`);
await p.locator(`[data-edit="${r1}"]`).fill('失败后要留住的草稿');
await p.locator(`[data-edit="${r1}"]`).press('Enter');
await p.click(`[data-text="${r2}"]`);
await p.locator(`[data-edit="${r2}"]`).waitFor();
await p.locator(`[data-edit="${r2}"]`).fill('第二行照常打字');
await p.evaluate(id => {
  const ta = document.querySelector(`[data-edit="${id}"]`);
  window.__step9FailTa2 = ta;
  ta.setSelectionRange(2, 4);
}, r2);
const failDeadline = Date.now() + 4000;
while (step9FailDone < 1 && Date.now() < failDeadline) await p.waitForTimeout(30);
await p.waitForTimeout(120);
const step9FailAfter = await p.evaluate(({id1, id2}) => {
  const live = document.querySelector(`[data-edit="${id2}"]`);
  const r1Err = document.querySelector(`[data-row="${id1}"] .ftr-row-err`)?.textContent?.trim() || '';
  return {
    sameNode: live === window.__step9FailTa2,
    activeIsSame: document.activeElement === window.__step9FailTa2,
    value: live ? live.value : '',
    selStart: live ? live.selectionStart : -1,
    selEnd: live ? live.selectionEnd : -1,
    r1Err,
  };
}, {id1: r1, id2: r2});
if (step9FailAfter.sameNode) await p.locator(`[data-edit="${r2}"]`).press('Escape');
await setCtrl({fix_delay: 0, fix_fail: false});
await p.click(`[data-text="${r1}"]`);
const r1StashedDraft = await p.locator(`[data-edit="${r1}"]`).inputValue();
await p.locator(`[data-edit="${r1}"]`).press('Enter');
await p.waitForFunction(id => !document.querySelector(`[data-edit="${id}"]`), r1, {timeout: 3000});
p.off('response', onFailResp);
p.off('request', onReq);
p.off('response', onResp);

console.log('RESULT_JSON:' + JSON.stringify({
  r0CheckedAfterLabel, r0InRightAfterLabel, r0CheckedAfterReload,
  r1CheckedAfterSwitch, r2CheckedAfterLeave,
  failEditOpen, failEditValue,
  conflictMsg, r1AfterRetry,
  imeEscStillOpen, imeEscVal,
  lookNoteAfterCancel,
  r1, step9After, step9SuccessFixRows, step9FixRows, step9FixR1Done, step9ShowDone,
  step9FailAfter, r1StashedDraft,
}));
await ctx.close();
""",
                        {"base": base, "ctrl": ctrl_base, "cname": cname, "cval": cval},
                    )
                    failures = []
                    if not (res["r0CheckedAfterLabel"] and res["r0InRightAfterLabel"] and res["r0CheckedAfterReload"]):
                        failures.append(f"1_slow_label_pick={res['r0CheckedAfterLabel']},{res['r0InRightAfterLabel']},{res['r0CheckedAfterReload']}")
                    if not res["r1CheckedAfterSwitch"]:
                        failures.append("2_switch_trip_lost_pick")
                    if not res["r2CheckedAfterLeave"]:
                        failures.append("3_leave_library_lost_pick")
                    reg_send_calls = [
                        c for c in read_fake_cli_state(harness["cli_state"])["calls"]
                        if c["argv"][:2] == ["footage", "send"]
                    ]
                    if len(reg_send_calls) != 1:
                        failures.append(f"4_double_send_count={len(reg_send_calls)}")
                    if not (res["failEditOpen"] and res["failEditValue"] == "用户新打的一句话"):
                        failures.append(f"5_fix_fail_lost_text={res['failEditOpen']},{res['failEditValue']!r}")
                    if not ("服务端已更新的句子" in res["conflictMsg"] and res["r1AfterRetry"] == "我要改成的句子"):
                        failures.append(f"6_row_changed_retry={res['conflictMsg']!r},{res['r1AfterRetry']!r}")
                    if not (res["imeEscStillOpen"] and res["imeEscVal"] == "拼音候选中"):
                        failures.append(f"7_ime_esc_cancelled={res['imeEscStillOpen']},{res['imeEscVal']!r}")
                    if "正在逐段看一遍" in res["lookNoteAfterCancel"]:
                        failures.append(f"8_cancel_look_left_note={res['lookNoteAfterCancel']!r}")
                    s9 = res["step9After"]
                    s9_fix_rows = res["step9SuccessFixRows"]
                    s9_all_fix_rows = res["step9FixRows"]
                    s9_fail = res["step9FailAfter"]
                    if not (
                        res["step9FixR1Done"] >= 1
                        and res["step9ShowDone"] >= 1
                        and s9["stillOpen"]
                        and s9["sameNode"]
                        and s9["connected"]
                        and s9["activeIsSame"]
                        and s9["value"] == "正在打pingyin句话"
                        and s9["selStart"] == 10
                        and s9["selEnd"] == 10
                        and "blur" not in s9["events"]
                        and "focusout" not in s9["events"]
                        and "compositionend" not in s9["events"]
                        and s9["r1UndoVisible"]
                        and s9_fix_rows == [res["r1"]]
                        and all(rid == res["r1"] for rid in s9_all_fix_rows)
                    ):
                        failures.append(
                            f"9_slow_fix_show_broke_edit={s9!r},fix_rows={s9_fix_rows!r},"
                            f"fix_done={res['step9FixR1Done']},show_done={res['step9ShowDone']}"
                        )
                    if not (
                        s9_fail["sameNode"]
                        and s9_fail["activeIsSame"]
                        and s9_fail["value"] == "第二行照常打字"
                        and s9_fail["selStart"] == 2
                        and s9_fail["selEnd"] == 4
                        and "没存上" in s9_fail["r1Err"]
                        and res["r1StashedDraft"] == "失败后要留住的草稿"
                    ):
                        failures.append(f"9b_slow_fix_fail_broke_edit={s9_fail!r},draft={res['r1StashedDraft']!r}")
                    self.assertEqual(failures, [], f"Regressions failed: {failures}")
                finally:
                    server.shutdown()
                    server.server_close()
                    ctrl_srv.shutdown()
                    ctrl_srv.server_close()

    def test_focus_preserved_and_unchanged_nodes_reused_on_quiet_reload(self):
        """U3c-1: Quiet reload keeps focus on card2's row, reuses unchanged DOM nodes,
        and falls back control -> row -> card name when the focused control disappears."""
        with tempfile.TemporaryDirectory(prefix="ftr-focus-") as tmp:
            root = Path(tmp).resolve()
            media_root = root / "media"
            trip_dir = media_root / "archive" / "2026-12-20_山路"
            trip_dir.mkdir(parents=True, exist_ok=True)

            v1 = trip_dir / "c1.mp4"
            v2 = trip_dir / "c2.mp4"
            self.assertTrue(_make_mp4(v1, color="#2e564c", duration_s=10.0))
            self.assertTrue(_make_mp4(v2, color="#69483b", duration_s=12.0))
            s1, z1 = _sha_and_size(v1)
            s2, z2 = _sha_and_size(v2)
            rel1 = "archive/2026-12-20_山路/c1.mp4"
            rel2 = "archive/2026-12-20_山路/c2.mp4"

            entries = [
                _make_asset(
                    asset_id=ali.stable_asset_id("trip-src", rel1),
                    rel_path=rel1,
                    title="2026-12-20_第一张卡",
                    file_sha=s1,
                    file_size=z1,
                    captured_at="2026-12-20T09:00:00Z",
                    duration_ms=10000,
                    segments=[
                        {"startMs": 0, "endMs": 5000, "visual": "第一张卡画面一", "shot": "远景", "bestMs": 2000, "people": True, "by": "ai"},
                    ],
                ),
                _make_asset(
                    asset_id=ali.stable_asset_id("trip-src", rel2),
                    rel_path=rel2,
                    title="2026-12-20_第二张卡",
                    file_sha=s2,
                    file_size=z2,
                    captured_at="2026-12-20T09:05:00Z",
                    duration_ms=12000,
                    segments=[
                        {"startMs": 0, "endMs": 6000, "visual": "第二张卡画面一", "shot": "远景", "bestMs": 3000, "people": False, "by": "ai"},
                        {"startMs": 6000, "endMs": 12000, "visual": "第二张卡画面二", "shot": "中景", "bestMs": 9000, "people": False, "by": "ai"},
                    ],
                ),
            ]

            with mock.patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(media_root)}):
                server, app, _port, base, cname, cval, _csrf, _sd, _idx, _ = self._start_studio(
                    root / "focus", entries, install_send=True, media_root=media_root
                )
                orig_label = app.registry._commands["trip_text.label"]
                orig_show = app.registry._commands["trip_text.show"]
                counts = {"show": 0}

                def slow_label(ctx_req, op, val):
                    time.sleep(0.35)
                    return orig_label.handler(ctx_req, op, val)

                def counting_show(ctx_req, op, val):
                    res = orig_show.handler(ctx_req, op, val)
                    counts["show"] += 1
                    return res

                app.registry._commands["trip_text.label"] = dataclasses.replace(orig_label, handler=slow_label)
                app.registry._commands["trip_text.show"] = dataclasses.replace(orig_show, handler=counting_show)

                try:
                    res = self._run_pw(
                        """
const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();

let showDone = 0;
p.on('response', r => {
  if (r.url().includes('/api/desk/run/trip_text.show') && r.status() === 200) showDone += 1;
});

await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-card]');
const showsBefore = showDone;

// Pin DOM node identities for card2, paper sheet, and foot send button.
const card2RowId = await p.evaluate(() => {
  const cards = document.querySelectorAll('[data-card]');
  window.__card2 = cards[1];
  window.__paperSheet = document.querySelector('[data-paper] .ftr-sheet');
  window.__sendBtn = document.querySelector('[data-send]');
  const row = cards[1].querySelector('.ftr-row');
  return row.dataset.row;
});

// Trigger card1 "是谁" change (slow label), then immediately move focus to card2's row before quiet reload completes.
await p.locator('[data-card]').first().locator('[data-who][data-val="我"]').click();
await p.locator(`[data-row="${card2RowId}"]`).focus();

// Wait for the quiet reload after label completes.
const deadline = Date.now() + 5000;
while (showDone <= showsBefore && Date.now() < deadline) {
  await p.waitForTimeout(50);
}
await p.waitForTimeout(150);

const afterQuiet = await p.evaluate(() => ({
  activeRow: document.activeElement?.dataset?.row || '',
  sameCard2Node: document.querySelectorAll('[data-card]')[1] === window.__card2,
  samePaperNode: document.querySelector('[data-paper] .ftr-sheet') === window.__paperSheet,
  sameSendBtnNode: document.querySelector('[data-send]') === window.__sendBtn,
  card1WhoSet: Boolean(document.querySelectorAll('[data-card]')[0].querySelector('[data-design-id="ftr-who-set"]')),
}));

// Verify fallback 1: focused control disappears inside a row -> focus moves to that row.
const card1RowId = await p.locator('[data-card]').first().locator('.ftr-row').first().getAttribute('data-row');
await p.click(`[data-text="${card1RowId}"]`);
await p.locator(`[data-edit="${card1RowId}"]`).fill('第一张卡改过的画面');
await p.locator(`[data-edit="${card1RowId}"]`).press('Enter');
await p.waitForSelector(`[data-undo="${card1RowId}"]`);
await p.locator(`[data-undo="${card1RowId}"]`).focus();
await p.locator(`[data-undo="${card1RowId}"]`).click();
await p.waitForFunction(id => !document.querySelector(`[data-undo="${id}"]`), card1RowId);
const afterUndoActiveRow = await p.evaluate(() => document.activeElement?.dataset?.row || '');

// Verify fallback 2: focused control outside rows disappears -> focus moves to card name.
await p.locator('[data-card]').first().locator('[data-who-reset]').click();
await p.waitForSelector('[data-who][data-val="朋友"]');
await p.locator('[data-who][data-val="朋友"]').first().focus();
await p.locator('[data-who][data-val="朋友"]').first().click();
await p.waitForSelector('[data-design-id="ftr-who-set"]');
const afterWhoActiveName = await p.evaluate(() => Boolean(document.activeElement?.matches?.('[data-name]')));

console.log('RESULT_JSON:' + JSON.stringify({
  showDone, showsBefore, card2RowId, afterQuiet, card1RowId, afterUndoActiveRow, afterWhoActiveName,
}));
await ctx.close();
""",
                        {"base": base, "cname": cname, "cval": cval},
                    )
                    self.assertGreater(res["showDone"], res["showsBefore"])
                    self.assertEqual(res["afterQuiet"]["activeRow"], res["card2RowId"])
                    self.assertTrue(res["afterQuiet"]["sameCard2Node"])
                    self.assertTrue(res["afterQuiet"]["samePaperNode"])
                    self.assertTrue(res["afterQuiet"]["sameSendBtnNode"])
                    self.assertTrue(res["afterQuiet"]["card1WhoSet"])
                    self.assertEqual(res["afterUndoActiveRow"], res["card1RowId"])
                    self.assertTrue(res["afterWhoActiveName"])
                finally:
                    server.shutdown()
                    server.server_close()

    def test_write_offline_and_expired_trigger_page_on_failure(self):
        """U3c-2: Write failures with expired or offline show row error AND invoke ctx.onFailure."""
        with tempfile.TemporaryDirectory(prefix="ftr-auth-") as tmp:
            root = Path(tmp).resolve()
            media_root = root / "media"
            trip_dir = media_root / "archive" / "2026-12-20_山路"
            trip_dir.mkdir(parents=True, exist_ok=True)
            v1 = trip_dir / "c1.mp4"
            self.assertTrue(_make_mp4(v1, color="#2e564c", duration_s=8.0))
            s1, z1 = _sha_and_size(v1)
            rel1 = "archive/2026-12-20_山路/c1.mp4"
            entries = [
                _make_asset(
                    asset_id=ali.stable_asset_id("trip-src", rel1),
                    rel_path=rel1,
                    title="2026-12-20_测试卡",
                    file_sha=s1,
                    file_size=z1,
                    captured_at="2026-12-20T09:00:00Z",
                    duration_ms=8000,
                    segments=[
                        {"startMs": 0, "endMs": 4000, "visual": "山路画面", "shot": "远景", "bestMs": 2000, "people": False, "by": "ai"},
                    ],
                ),
            ]

            with mock.patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(media_root)}):
                server, app, _port, base, cname, cval, _csrf, _sd, _idx, _ = self._start_studio(
                    root / "auth", entries, install_send=True, media_root=media_root
                )
                try:
                    res = self._run_pw(
                        """
// Case A: expired (403 browser_required) on trip_text.mark
let expRes;
{
  const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
  await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
  const p = await ctx.newPage();
  await p.goto(cfg.base + '/#view=library&tab=text');
  await p.waitForSelector('[data-ck]');
  await p.route('**/api/desk/run/trip_text.mark', async route => {
    await route.fulfill({
      status: 403,
      contentType: 'application/json',
      body: JSON.stringify({ok: false, error: {code: 'browser_required', message: '请重新打开制作台'}}),
    });
  });
  await p.locator('[data-ck]').first().click();
  await p.waitForSelector('[data-design-state="expired"]');
  expRes = await p.evaluate(() => ({
    expiredVisible: Boolean(document.querySelector('[data-design-state="expired"]')),
    rowErr: (document.querySelector('#desk-page .ftr-row-err')?.textContent || '').trim(),
    checked: Boolean(document.querySelector('#desk-page [data-ck]')?.checked),
  }));
  await ctx.close();
}

// Case B: offline (network failure) on trip_text.mark
let offRes;
{
  const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
  await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
  const p = await ctx.newPage();
  await p.goto(cfg.base + '/#view=library&tab=text');
  await p.waitForSelector('[data-ck]');
  await p.route('**/api/desk/run/trip_text.mark', async route => {
    await route.abort('failed');
  });
  await p.locator('[data-ck]').first().click();
  await p.waitForFunction(() => {
    const b = document.querySelector('#offline');
    return b && !b.hidden;
  });
  offRes = await p.evaluate(() => ({
    offlineShown: !document.querySelector('#offline')?.hidden,
    offlineText: (document.querySelector('#offline')?.textContent || '').trim(),
    rowErr: (document.querySelector('#desk-page .ftr-row-err')?.textContent || '').trim(),
    checked: Boolean(document.querySelector('#desk-page [data-ck]')?.checked),
  }));
  await ctx.close();
}

console.log('RESULT_JSON:' + JSON.stringify({expRes, offRes}));
""",
                        {"base": base, "cname": cname, "cval": cval},
                    )
                    self.assertTrue(res["expRes"]["expiredVisible"])
                    self.assertIn("没存上", res["expRes"]["rowErr"])
                    self.assertFalse(res["expRes"]["checked"])
                    self.assertTrue(res["offRes"]["offlineShown"])
                    self.assertIn("制作台停了", res["offRes"]["offlineText"])
                    self.assertIn("没存上", res["offRes"]["rowErr"])
                    self.assertFalse(res["offRes"]["checked"])
                finally:
                    server.shutdown()
                    server.server_close()


if __name__ == "__main__":
    unittest.main()

"""S06b UI & integration tests for studio/static/pages/direct-film.js (direct-bar slot)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from scripts.atomic_write import write_json_atomic
from studio.desk.sessions import issue_session
from studio.direct.film import script_bindings as direct_film_bindings
from studio.project_store import ProjectStore
from studio.roughcut.film_store import list_films, receive_film, show_film
from studio.server import StudioApplication
from test_direct_music_choice import _make_track
from test_direct_page_ui import (
    SHOT_SPECS,
    _FakeModel,
    _RealMediaFake,
    _make_mp4,
    _make_poster_jpg,
    _resolve_playwright,
    _seed_seven_shot_job,
    _studio_server,
)

BAR_JS = ROOT / "studio/static/pages/direct-film.js"
FORBIDDEN_BARE_CLASSES = (
    "steps", "player", "wave", "two", "dock", "port", "mini", "lines", "hd", "tag", "stage",
)

# Draft CSS baseline for direct-bar from studio.css (lines 678-682, 1190-1192) & type.css
# measured at 1594x884 (u), 1920x1080 (d), and 390x844 (m).
DRAFT_BAR_METRICS = {
    "desktop": {
        "paddingTop": 10.0,
        "paddingRight": 12.0,
        "paddingBottom": 10.0,
        "paddingLeft": 20.0,
        "borderRadius": 16.0,
        "height": 62.0,  # max(15->21 + 1 + 18.85 = 40.85, btn 42) + 20 = 62
        "headFontSize": 15.0,
        "headLineHeight": 21.0,
        "noteFontSize": 13.0,
        "noteLineHeight": 18.85,
        "btnFontSize": 15.0,
        "btnMinHeight": 42.0,
    },
    "mobile": {
        "paddingTop": 10.0,
        "paddingRight": 10.0,
        "paddingBottom": 10.0,
        "paddingLeft": 10.0,
        "borderRadius": 20.0,
        "headFontSize": 15.0,
        "noteFontSize": 13.0,
        "btnFontSize": 15.0,
        "btnMinHeight": 42.0,
    },
}


class _RecordingPlannerHandler(BaseHTTPRequestHandler):
    requests_log: list[str] = []

    def _record(self):
        length = int(self.headers.get("Content-Length") or "0")
        if length:
            _ = self.rfile.read(length)
        self.requests_log.append(f"{self.command} {self.path}")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        body = b'{"ok":true}'
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        self._record()

    def do_POST(self):  # noqa: N802
        self._record()

    def do_PUT(self):  # noqa: N802
        self._record()

    def log_message(self, format, *args):  # noqa: A002
        return


@contextmanager
def _fake_planner_server():
    _RecordingPlannerHandler.requests_log = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RecordingPlannerHandler)
    t = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", _RecordingPlannerHandler.requests_log
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=2)


def _seed_silent_job(app: StudioApplication, project_id: str) -> dict:
    job = _seed_seven_shot_job(app, project_id, composed=False)
    gen = app.direct_video.generator
    root = gen.path(project_id, job["jobId"])
    loaded = gen.read(project_id, job["jobId"])
    loaded["narration"] = {"status": "none", "durationSeconds": None}
    for shot in loaded["shots"]:
        shot["timingSource"] = "estimated"
    _make_mp4(root / "output.mp4", duration=42.0, with_audio=False)
    loaded["status"] = "done"
    loaded["output"] = {
        "status": "ready",
        "composedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "kind": "silent",
        "durationSeconds": 42.0,
        "frames": 1260,
        "revision": 1,
        "checks": {"playable": "pass", "avOffsetSeconds": None, "blackFrames": "pass"},
    }
    gen.save(root, loaded)
    return gen.read(project_id, job["jobId"])


def _seed_promo_job(app: StudioApplication, project_id: str, media_root: Path) -> dict:
    from direct_video import recipe_library
    rid = recipe_library.load_index()[0]["id"]
    track = _make_track(media_root, title="夜航电音", freq=440.0, bpm=120, bars=32)
    gen = app.direct_video.generator
    job = gen.create(
        project_id,
        {
            "kind": "promo",
            "style": "清晰克制",
            "promo": {
                "brief": "夜航电音宣传片",
                "trackId": track["id"],
                "startBar": 1,
                "fadeOutSeconds": 1,
                "shots": [
                    {"visual": "开场产品亮相", "text": "亮相", "bars": 2, "recipeId": rid},
                    {"visual": "核心卖点演示", "text": "卖点", "bars": 2, "recipeId": rid},
                ],
            },
        },
        background=False,
    )
    gen.generate(project_id, job["jobId"])
    root = gen.path(project_id, job["jobId"])
    loaded = gen.read(project_id, job["jobId"])
    end_dt = datetime.now(timezone.utc)
    for shot in loaded["shots"]:
        shot["status"] = "rendered"
        shot["posterRevision"] = max(1, shot.get("posterRevision") or 0)
        shot["writtenAt"] = end_dt.isoformat().replace("+00:00", "Z")
        shot["renderedAt"] = end_dt.isoformat().replace("+00:00", "Z")
        shot["checks"] = {"errors": [], "warnings": []}
        vdir = gen.version_dir(root, shot["shotId"], shot["currentVersion"]) if shot.get("currentVersion") else (root / "posters")
        vdir.mkdir(parents=True, exist_ok=True)
        _make_poster_jpg(vdir / ("poster.jpg" if shot.get("currentVersion") else f"{shot['shotId']}.jpg"), color="#17474C", size="480x270")
    _make_mp4(root / "output.mp4", duration=8.0, size="480x270", with_audio=True)
    loaded["status"] = "done"
    loaded["output"] = {
        "status": "ready",
        "composedAt": end_dt.isoformat().replace("+00:00", "Z"),
        "kind": "music",
        "durationSeconds": 8.0,
        "frames": 240,
        "revision": 1,
        "checks": {"playable": "pass", "avOffsetSeconds": None, "barsAligned": {"aligned": 2, "total": 2}, "peakDb": -1.2, "blackFrames": "pass"},
    }
    gen.save(root, loaded)
    return gen.read(project_id, job["jobId"])


def _seed_handoff_context(state_dir: Path, project: dict, planner_url: str) -> None:
    """Write a minimal bound handoff record pointing at our fake planner server so deliver_state sees it."""
    # Direct handoff lives under <state_dir>/projects/<pid>/direct/handoff.json or selection store;
    # here we test via StudioApplication's real handoff reader and mock the deliver payload only where needed.
    handoff_dir = state_dir / "projects" / project["id"] / "direct"
    handoff_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        handoff_dir / "handoff.json",
        {
            "jobId": f"job_hand_{project['id']}",
            "revision": project["revision"],
            "title": project["title"],
            "plannerUrl": planner_url,
            "handedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        },
    )


def test_direct_film_static_contract():
    assert BAR_JS.is_file(), f"missing {BAR_JS}"
    text = BAR_JS.read_text(encoding="utf-8")
    assert "export function mount(" in text
    assert "data-design-id=\"direct-bar\"" in text
    assert "校运会" not in text
    assert "film.submit" not in text, "direct-bar must never deliver directly"
    # Verify write ops use deskRun without passing page signal
    assert "deskRun(" in text
    for match in re.finditer(r"deskRun\((.*?)\);", text, re.DOTALL):
        assert "signal" not in match.group(1), f"write op must not pass page signal: {match.group(0)}"
    # Verify no forbidden bare classes used inside HTML/CSS
    for cls in FORBIDDEN_BARE_CLASSES:
        assert not re.search(rf"\.{cls}(?=[\s:{{,.\[]|$)", text), f"forbidden bare CSS class .{cls}"
        assert not re.search(rf'class="[^"]*\b{cls}\b[^"]*"', text), f"forbidden bare HTML class {cls}"
    # Verify slot binding is active once direct-film.js exists
    bindings = dict((spec["op"], spec) for spec, _fn in direct_film_bindings())
    assert "direct.film.save" in bindings
    slots = bindings["direct.film.save"].get("slots", [])
    assert {"screen": "direct", "name": "bar", "module": "direct-film"} in slots


def test_direct_film_field_shapes(tmp_path: Path):
    """Compare real backend direct.show / direct.film.save / film.list field shapes strictly."""
    state_dir = tmp_path / "state"
    with _studio_server(state_dir) as (app, origin, cookie_name, cookie_value):
        proj = app.store.create_project(title="平均速度")
        job = _seed_seven_shot_job(app, proj["id"], composed=True)
        bindings = {spec["op"]: fn for spec, fn in direct_film_bindings()}

        class _Ctx:
            def __init__(self, a):
                self.app = a

        # 1) direct.show (composed)
        status, body = bindings["direct.show"](_Ctx(app), "direct.show", {"projectId": proj["id"]})
        assert status == 200 and body["ok"] is True
        assert set(body["data"].keys()) == {"job", "form", "film"}
        assert set(body["data"]["film"].keys()) == {"saved", "versionId", "outputDigest"}
        digest = body["data"]["film"]["outputDigest"]
        assert body["data"]["film"]["saved"] is False
        assert isinstance(digest, str) and len(digest) == 64

        # 2) direct.film.save (first save -> again: False; second save -> again: True)
        status, saved1 = bindings["direct.film.save"](
            _Ctx(app), "direct.film.save",
            {"projectId": proj["id"], "jobId": job["jobId"], "outputDigest": digest},
        )
        assert status == 200 and saved1["ok"] is True
        assert set(saved1["data"].keys()) == {"versionId", "again"}
        assert saved1["data"]["again"] is False

        status, saved2 = bindings["direct.film.save"](
            _Ctx(app), "direct.film.save",
            {"projectId": proj["id"], "jobId": job["jobId"], "outputDigest": digest},
        )
        assert status == 200 and saved2["ok"] is True
        assert saved2["data"]["versionId"] == saved1["data"]["versionId"]
        assert saved2["data"]["again"] is True

        # 3) film.list deliver shape via real edit route handler
        from studio.routes.edit import _handle as edit_handle
        status, flist = edit_handle(_Ctx(app), "film.list", {"projectId": proj["id"]})
        assert status == 200 and flist["ok"] is True
        deliver = flist["data"]["deliver"]
        for field in ("available", "reread", "rehandoff", "state", "versionId", "at", "message"):
            assert field in deliver, f"missing deliver.{field}"
        assert isinstance(deliver["reread"], bool)
        assert isinstance(deliver["rehandoff"], bool)

        # 4) output.mp4 moved away -> missing: True
        out_path = app.direct_video.artifact(proj["id"], job["jobId"], "output.mp4")
        moved = tmp_path / "output-moved.mp4"
        out_path.rename(moved)
        status, missing_body = bindings["direct.show"](_Ctx(app), "direct.show", {"projectId": proj["id"]})
        assert status == 200
        assert missing_body["data"]["film"] == {
            "saved": False, "versionId": None, "outputDigest": None, "missing": True,
        }


def test_direct_film_walkthrough_and_states(tmp_path: Path, monkeypatch):
    node, pw_module, pw_exec = _resolve_playwright()
    evidence_dir = Path.home() / ".photo-content-os" / "evidence" / "pdesk-s06b"
    if evidence_dir.exists():
        shutil.rmtree(evidence_dir)
    evidence_dir.mkdir(parents=True, exist_ok=True)

    media_root = tmp_path / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    state_dir = tmp_path / "state"
    with _fake_planner_server() as (planner_url, planner_log):
        with _studio_server(state_dir) as (app, origin, cookie_name, cookie_value):
            # 1) Narrated talk project (composed, unsaved)
            talk = app.store.create_project(title="平均速度")
            talk_job = _seed_seven_shot_job(app, talk["id"], composed=True)
            talk_out = app.direct_video.artifact(talk["id"], talk_job["jobId"], "output.mp4")
            talk_sha = hashlib.sha256(talk_out.read_bytes()).hexdigest()

            # 2) Music-only promo project (composed, unsaved)
            promo = app.store.create_project(title="夜航电音宣传片")
            promo_job = _seed_promo_job(app, promo["id"], media_root)
            promo_out = app.direct_video.artifact(promo["id"], promo_job["jobId"], "output.mp4")
            promo_sha = hashlib.sha256(promo_out.read_bytes()).hexdigest()

            # 3) Silent project (no voice, no music, composed, unsaved)
            silent = app.store.create_project(title="静音演示例子")
            silent_job = _seed_silent_job(app, silent["id"])
            silent_out = app.direct_video.artifact(silent["id"], silent_job["jobId"], "output.mp4")
            silent_sha = hashlib.sha256(silent_out.read_bytes()).hexdigest()

            # 4) Missing output project
            missing_proj = app.store.create_project(title="文件丢了的作品")
            missing_job = _seed_seven_shot_job(app, missing_proj["id"], composed=True)
            missing_out = app.direct_video.artifact(missing_proj["id"], missing_job["jobId"], "output.mp4")
            missing_out.rename(tmp_path / "missing-output.mp4")

            # 5) Output-changed project (we will swap output.mp4 after browser loads)
            changed_proj = app.store.create_project(title="成片换过的作品")
            changed_job = _seed_seven_shot_job(app, changed_proj["id"], composed=True)
            changed_out = app.direct_video.artifact(changed_proj["id"], changed_job["jobId"], "output.mp4")

            # 6) Stale edited shot project
            stale_proj = app.store.create_project(title="改过镜头的作品")
            stale_job = _seed_seven_shot_job(app, stale_proj["id"], composed=True)
            gen = app.direct_video.generator
            sroot = gen.path(stale_proj["id"], stale_job["jobId"])
            sloaded = gen.read(stale_proj["id"], stale_job["jobId"])
            later = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
            sloaded["shots"][5]["renderedAt"] = later
            gen.save(sroot, sloaded)

            # 7) Leave-page mid-save project
            leave_proj = app.store.create_project(title="切页保存的作品")
            leave_job = _seed_seven_shot_job(app, leave_proj["id"], composed=True)
            leave_out = app.direct_video.artifact(leave_proj["id"], leave_job["jobId"], "output.mp4")
            leave_sha = hashlib.sha256(leave_out.read_bytes()).hexdigest()

            # Pre-seed v1 on talk so saving talk creates 第 2 版 (matching task card example).
            dummy_v1 = tmp_path / "dummy-v1.mp4"
            _make_mp4(dummy_v1, duration=1.0, size="270x480", with_audio=False)
            receive_film(
                state_dir,
                project_id=talk["id"],
                revision=talk["revision"],
                source_kind="manual",
                export_id="seed-v1",
                local_ref=dummy_v1,
                sha256=hashlib.sha256(dummy_v1.read_bytes()).hexdigest(),
            )

            # Local HTTP helper endpoint isn't needed; we swap changed_out from node via an auxiliary file flag?
            # Easier: write a tiny trigger file or pre-generate replacement mp4 and have python swap it via a tiny local server.
            replacement_mp4 = tmp_path / "replacement.mp4"
            _make_mp4(replacement_mp4, duration=43.0, size="270x480", with_audio=True)

            class _ControlHandler(BaseHTTPRequestHandler):
                def do_POST(self):  # noqa: N802
                    if self.path == "/swap-changed":
                        shutil.copyfile(replacement_mp4, changed_out)
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(b"ok")
                        return
                    self.send_response(404)
                    self.end_headers()

                def log_message(self, format, *args):  # noqa: A002
                    return

            ctrl_srv = ThreadingHTTPServer(("127.0.0.1", 0), _ControlHandler)
            ctrl_thread = threading.Thread(target=ctrl_srv.serve_forever, args=(0.02,), daemon=True)
            ctrl_thread.start()
            ctrl_url = f"http://127.0.0.1:{ctrl_srv.server_port}"

            # Also seed planner url on talk? No, keep talk local; test handoff deliver states via film.list mock on separate check.
            script_path = tmp_path / "s06b_walkthrough.mjs"
            script_path.write_text(
                r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {createRequire} from 'node:module';

const require = createRequire(import.meta.url);
const {chromium} = require(process.env.PW_MODULE);

const {
  ORIGIN, COOKIE_NAME, COOKIE_VALUE, EVIDENCE_DIR, CTRL_URL,
  TALK_PID, PROMO_PID, SILENT_PID, MISSING_PID, CHANGED_PID, STALE_PID, LEAVE_PID,
  DRAFT_METRICS_JSON,
} = process.env;
const DRAFT = JSON.parse(DRAFT_METRICS_JSON);

async function waitFor(fn, label, timeoutMs = 15000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    if (await fn()) return;
    await new Promise(r => setTimeout(r, 80));
  }
  throw new Error(`timeout waiting for: ${label}`);
}

async function captureFullPage(page, fname, width, height) {
  await page.setViewportSize({width, height});
  await page.waitForTimeout(200);
  const totalHeight = await page.evaluate(() => Math.max(document.documentElement.scrollHeight, window.innerHeight));
  await page.setViewportSize({width, height: totalHeight});
  if (width > 860) {
    await page.evaluate(origH => {
      const inner = document.querySelector('.side-content');
      if (inner) inner.style.minHeight = `${origH}px`;
    }, height);
  }
  await page.waitForTimeout(180);
  await page.screenshot({path: path.join(EVIDENCE_DIR, fname), fullPage: true});
  if (width > 860) {
    await page.evaluate(() => {
      const inner = document.querySelector('.side-content');
      if (inner) inner.style.minHeight = '';
    });
  }
  await page.setViewportSize({width, height});
}

async function measureBar(page) {
  return page.evaluate(() => {
    const bar = document.querySelector('[data-design-id="direct-bar"]');
    const head = bar?.querySelector('.dr-bar-head');
    const note = bar?.querySelector('.dr-bar-note');
    const btn = bar?.querySelector('button');
    const notesBox = document.querySelector('[data-design-id="direct-notes"]');
    const nav = document.querySelector('.bnav, nav.mobile-nav, .tabbar');
    if (!bar) return null;
    const r = bar.getBoundingClientRect();
    const cs = getComputedStyle(bar);
    const hcs = head ? getComputedStyle(head) : null;
    const ncs = note ? getComputedStyle(note) : null;
    const bcs = btn ? getComputedStyle(btn) : null;
    const nr = notesBox ? notesBox.getBoundingClientRect() : null;
    const vr = nav ? nav.getBoundingClientRect() : null;
    return {
      left: r.left, top: r.top, right: r.right, bottom: r.bottom,
      width: r.width, height: r.height,
      paddingTop: parseFloat(cs.paddingTop), paddingRight: parseFloat(cs.paddingRight),
      paddingBottom: parseFloat(cs.paddingBottom), paddingLeft: parseFloat(cs.paddingLeft),
      borderRadius: parseFloat(cs.borderTopLeftRadius),
      headFontSize: hcs ? parseFloat(hcs.fontSize) : null,
      headLineHeight: hcs ? parseFloat(hcs.lineHeight) : null,
      noteFontSize: ncs ? parseFloat(ncs.fontSize) : null,
      noteLineHeight: ncs ? parseFloat(ncs.lineHeight) : null,
      btnFontSize: bcs ? parseFloat(bcs.fontSize) : null,
      btnMinHeight: bcs ? parseFloat(bcs.minHeight) : null,
      notesBottom: nr ? nr.bottom : null,
      navTop: vr && vr.height > 0 ? vr.top : null,
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
      viewportHeight: window.innerHeight,
    };
  });
}

function checkClose(actual, expected, tol, label) {
  assert.ok(Math.abs(actual - expected) <= tol, `${label}: actual=${actual} expected=${expected} tol=${tol}`);
}

const browser = await chromium.launch({executablePath: process.env.PW_EXEC || undefined});
const report = {measurements: {}};

try {
  const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
  const url = new URL(ORIGIN);
  await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: url.hostname, path: '/'}]);
  const page = await ctx.newPage();

  // ---- A) Real walkthrough: narrated talk project (no page.route!) ----
  await page.goto(`${ORIGIN}/#view=direct&projectId=${TALK_PID}`);
  await waitFor(() => page.locator('[data-design-id="direct-bar"] button[data-df-save]').isVisible(), 'talk save bar');

  const barText = await page.locator('[data-design-id="direct-bar"]').textContent();
  assert.match(barText, /成片 0:42/);
  assert.match(barText, /存下来以后，随时能找回这一版/);
  assert.equal((await page.locator('[data-design-id="direct-bar"] button[data-df-save]').textContent()).trim(), '存成一版');
  assert.equal(await page.locator('[data-design-id="direct-sub"] .pri, [data-design-id="direct-sub"] .btn--pri').count(), 0);
  assert.equal(await page.locator('[data-design-id="direct-bar"] .pri').count(), 1);

  // Measure & capture draft parity: u (1594x884 2x), d (1920x1080 1x), m (390x844 2x)
  await captureFullPage(page, 'direct-u-full.png', 1594, 884);
  const mU = await measureBar(page);
  report.measurements.u = mU;
  checkClose(mU.paddingTop, DRAFT.desktop.paddingTop, 2, 'u.paddingTop');
  checkClose(mU.paddingRight, DRAFT.desktop.paddingRight, 2, 'u.paddingRight');
  checkClose(mU.paddingBottom, DRAFT.desktop.paddingBottom, 2, 'u.paddingBottom');
  checkClose(mU.paddingLeft, DRAFT.desktop.paddingLeft, 2, 'u.paddingLeft');
  checkClose(mU.borderRadius, DRAFT.desktop.borderRadius, 2, 'u.borderRadius');
  checkClose(mU.height, DRAFT.desktop.height, 2, 'u.height');
  checkClose(mU.headFontSize, DRAFT.desktop.headFontSize, 0.5, 'u.headFontSize');
  checkClose(mU.headLineHeight, DRAFT.desktop.headLineHeight, 1, 'u.headLineHeight');
  checkClose(mU.noteFontSize, DRAFT.desktop.noteFontSize, 0.5, 'u.noteFontSize');
  checkClose(mU.btnFontSize, DRAFT.desktop.btnFontSize, 0.5, 'u.btnFontSize');
  checkClose(mU.btnMinHeight, DRAFT.desktop.btnMinHeight, 2, 'u.btnMinHeight');

  await captureFullPage(page, 'direct-d-full.png', 1920, 1080);
  const mD = await measureBar(page);
  report.measurements.d = mD;
  checkClose(mD.height, DRAFT.desktop.height, 2, 'd.height');

  await captureFullPage(page, 'direct-m-full.png', 390, 844);
  await page.setViewportSize({width: 390, height: 844});
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  await page.waitForTimeout(150);
  const mM = await measureBar(page);
  report.measurements.m = mM;
  checkClose(mM.paddingTop, DRAFT.mobile.paddingTop, 2, 'm.paddingTop');
  checkClose(mM.borderRadius, DRAFT.mobile.borderRadius, 2, 'm.borderRadius');
  checkClose(mM.headFontSize, DRAFT.mobile.headFontSize, 0.5, 'm.headFontSize');
  checkClose(mM.noteFontSize, DRAFT.mobile.noteFontSize, 0.5, 'm.noteFontSize');
  assert.ok(mM.scrollWidth <= mM.innerWidth + 1, `mobile horizontal overflow: ${mM.scrollWidth} > ${mM.innerWidth}`);
  if (mM.notesBottom != null) {
    assert.ok(mM.top >= mM.notesBottom - 1, `mobile bar overlaps direct-notes: bar.top=${mM.top} notes.bottom=${mM.notesBottom}`);
  }
  await page.setViewportSize({width: 1594, height: 884});

  // Triple click save rapidly -> only 1 POST sent, saved as 第 2 版, local copy has NO 交回
  let saveCalls = 0;
  page.on('request', req => {
    if (req.url().includes('/api/desk/run/direct.film.save')) saveCalls += 1;
  });
  const saveBtn = page.locator('[data-design-id="direct-bar"] button[data-df-save]');
  await saveBtn.evaluate(btn => { btn.click(); btn.click(); btn.click(); });
  await waitFor(async () => /存成第 2 版了/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'saved v2');
  assert.equal(saveCalls, 1, `triple click must send only 1 save request, got ${saveCalls}`);
  const savedTxt = await page.locator('[data-design-id="direct-bar"]').textContent();
  assert.ok(!savedTxt.includes('交回'), `local project must not mention 交回: ${savedTxt}`);
  assert.match(savedTxt, /随时能找回这一版/);
  assert.ok(!savedTxt.includes('存下来以后，随时能找回这一版'), `saved bar must not say 存下来以后: ${savedTxt}`);
  assert.equal((await page.locator('[data-design-id="direct-bar"] button[data-df-view-film]').textContent()).trim(), '看成片');
  await captureFullPage(page, 'direct-saved-u.png', 1594, 884);
  await captureFullPage(page, 'direct-saved-m.png', 390, 844);

  // Verify direct-film.js duration does not fall back to plan seconds when output.durationSeconds is missing/null/0
  // Use a fresh reload with a held video gate AND a different ?v= cache-buster via revision so the browser cache cannot satisfy metadata early.
  let releaseBarVideo = null;
  const barVideoGate = new Promise(resolve => { releaseBarVideo = resolve; });
  await page.route(`**/api/projects/${TALK_PID}/direct/jobs/**`, async route => {
    const urlPath = new URL(route.request().url()).pathname;
    if (urlPath.endsWith('/output.mp4')) {
      await barVideoGate;
      await route.continue();
      return;
    }
    if (!/\/direct\/jobs\/[^/]+$/.test(urlPath)) {
      await route.continue();
      return;
    }
    const res = await route.fetch();
    const json = await res.json();
    json.job.output.durationSeconds = null;
    json.job.output.revision = 99;
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });
  await page.reload();
  await waitFor(() => page.locator('[data-design-id="direct-bar"]').isVisible(), 'nodur film bar');
  await waitFor(async () => /时长没读到/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'bar says 时长没读到 before metadata');
  releaseBarVideo();
  await waitFor(async () => /成片 0:42/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'bar updates to real video duration after metadata');
  await page.unroute(`**/api/projects/${TALK_PID}/direct/jobs/**`);
  await page.reload();
  await waitFor(() => page.locator('[data-design-id="direct-bar"] button[data-df-view-film]').isVisible(), 'saved film bar before view-film click');

  // Click 看成片 -> lands on film screen with 第 2 版 selected
  await page.locator('[data-design-id="direct-bar"] button[data-df-view-film]').click();
  await waitFor(() => page.locator('[data-design-id="film-bar"]').isVisible(), 'film screen');
  assert.match((await page.locator('[data-design-id="film-bar"]').textContent()) || '', /第 2 版/);

  // ---- B) Real walkthrough: music-only promo project ----
  await page.goto(`${ORIGIN}/#view=direct&projectId=${PROMO_PID}`);
  await waitFor(() => page.locator('[data-design-id="direct-bar"] button[data-df-save]').isVisible(), 'promo save bar');
  await page.locator('[data-design-id="direct-bar"] button[data-df-save]').click();
  await waitFor(async () => /存成第 1 版了/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'promo saved');
  assert.ok(!(await page.locator('[data-design-id="direct-bar"]').textContent()).includes('交回'));

  // ---- C) Real walkthrough: silent project ----
  await page.goto(`${ORIGIN}/#view=direct&projectId=${SILENT_PID}`);
  await waitFor(() => page.locator('[data-design-id="direct-bar"] button[data-df-save]').isVisible(), 'silent save bar');
  assert.match((await page.locator('[data-design-id="direct-bar"]').textContent()) || '', /没有声音/);
  await captureFullPage(page, 'direct-silent-u.png', 1594, 884);
  await captureFullPage(page, 'direct-silent-m.png', 390, 844);
  await page.locator('[data-design-id="direct-bar"] button[data-df-save]').click();
  await waitFor(async () => /存成第 1 版了/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'silent saved');

  // ---- D) Missing output.mp4 on disk ----
  await page.goto(`${ORIGIN}/#view=direct&projectId=${MISSING_PID}`);
  await waitFor(async () => /成片文件不见了/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'missing output message');
  const missTxt = await page.locator('[data-design-id="direct-bar"]').textContent();
  assert.ok(!missTxt.includes('还没存过'), `missing output must not say 还没存过: ${missTxt}`);
  assert.equal((await page.locator('[data-design-id="direct-bar"] button[data-df-compose]').textContent()).trim(), '重新合成');

  // ---- E) output_changed (swap file on disk before clicking save) ----
  await page.goto(`${ORIGIN}/#view=direct&projectId=${CHANGED_PID}`);
  await waitFor(() => page.locator('[data-design-id="direct-bar"] button[data-df-save]').isVisible(), 'changed save bar');
  const swapRes = await fetch(`${CTRL_URL}/swap-changed`, {method: 'POST'});
  assert.equal(swapRes.status, 200);
  await page.locator('[data-design-id="direct-bar"] button[data-df-save]').click();
  await waitFor(async () => /成片刚换过，看一眼再存/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'output_changed copy');
  await waitFor(() => page.locator('[data-design-id="direct-bar"] button[data-df-save]:not([disabled])').isVisible(), 're-enabled save after reload');

  // ---- F) Stale edited shot ----
  await page.goto(`${ORIGIN}/#view=direct&projectId=${STALE_PID}`);
  await waitFor(async () => /第 6 镜改过了，成片还是旧的/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'stale shot copy');
  assert.equal((await page.locator('[data-design-id="direct-bar"] button[data-df-compose]').textContent()).trim(), '重新合成');
  await captureFullPage(page, 'direct-stale-u.png', 1594, 884);
  await captureFullPage(page, 'direct-stale-m.png', 390, 844);

  // ---- G) Handoff deliver button + deliver failure branches (reread / rehandoff / both false) ----
  const routeFilmList = async (deliver) => {
    await page.unroute('**/api/desk/run/film.list');
    await page.route('**/api/desk/run/film.list', async route => {
      const res = await route.fetch();
      const json = await res.json();
      json.data.deliver = deliver;
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
    });
  };
  await routeFilmList({available: true, reread: false, rehandoff: false, state: 'ready', versionId: null, at: null, message: '可以交回策划台'});
  await page.goto(`${ORIGIN}/#view=direct&projectId=${TALK_PID}`);
  await waitFor(async () => (await page.locator('[data-design-id="direct-bar"] button[data-df-view-film]').textContent() || '').trim() === '看成片，交回', 'handoff button');

  await routeFilmList({available: false, reread: true, rehandoff: false, state: 'failed', versionId: null, at: null, message: '交回记录没读到'});
  await page.reload();
  await waitFor(async () => /再读一次/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'reread branch');
  assert.ok(!(await page.locator('[data-design-id="direct-bar"]').textContent()).includes('看看交过来没有'));

  await routeFilmList({available: false, reread: false, rehandoff: true, state: 'failed', versionId: null, at: null, message: '请到策划台重新交过来'});
  await page.reload();
  await waitFor(async () => /看看交过来没有/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'rehandoff branch');
  assert.equal(await page.locator('[data-design-id="direct-bar"] .pri').count(), 0);

  await routeFilmList({available: false, reread: false, rehandoff: false, state: 'failed', versionId: null, at: null, message: '小样太大'});
  await page.reload();
  await waitFor(async () => /回去再改/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'both-false branch');
  const bfTxt = await page.locator('[data-design-id="direct-bar"]').textContent();
  assert.ok(!bfTxt.includes('看看交过来没有'));
  assert.ok(!bfTxt.includes('再读一次'));
  assert.equal(await page.locator('[data-design-id="direct-bar"] .pri').count(), 0);
  await page.unroute('**/api/desk/run/film.list');

  // ---- H) Duplicate save (again: true) & network drop retry ----
  // Real network drop on first click -> shows 没连上制作台, click 再试一次 -> saves once cleanly
  let dropOnce = true;
  await page.route('**/api/desk/run/direct.film.save', async route => {
    if (dropOnce) {
      dropOnce = false;
      await route.abort('failed');
      return;
    }
    const res = await route.fetch();
    await route.fulfill({response: res});
  });
  await page.goto(`${ORIGIN}/#view=direct&projectId=${PROMO_PID}`);
  await waitFor(() => page.locator('[data-design-id="direct-bar"]').isVisible(), 'promo bar reload');
  await page.unroute('**/api/desk/run/direct.film.save');

  // Simulate duplicate save directly via talk: force direct.show saved=false once,
  // drop first save request (network error), retry -> server returns again=true, still 1 version!
  let showOnce = true;
  let dropTalkOnce = true;
  await page.route('**/api/desk/run/direct.show', async route => {
    const res = await route.fetch();
    const json = await res.json();
    if (showOnce) {
      showOnce = false;
      json.data.film.saved = false;
      json.data.film.versionId = null;
    }
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });
  await page.route('**/api/desk/run/direct.film.save', async route => {
    if (dropTalkOnce) {
      dropTalkOnce = false;
      await route.abort('failed');
      return;
    }
    const res = await route.fetch();
    await route.fulfill({response: res});
  });
  await page.goto(`${ORIGIN}/#view=direct&projectId=${TALK_PID}`);
  await waitFor(() => page.locator('[data-design-id="direct-bar"] button[data-df-save]').isVisible(), 'dup save button');
  await page.locator('[data-design-id="direct-bar"] button[data-df-save]').click();
  await waitFor(async () => /没连上制作台/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'network drop copy');
  await page.locator('[data-design-id="direct-bar"] button[data-df-save]').click();
  await waitFor(async () => /这一版存过了，是第 2 版/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'again=true copy after network retry');
  await page.unroute('**/api/desk/run/direct.film.save');
  await page.unroute('**/api/desk/run/direct.show');

  // ---- I) Uncomposed / Composing / Compose failed / Missing 2 shots / ready with empty outputDigest ----
  const routeJob = async (mutator) => {
    await page.unroute(`**/api/projects/${SILENT_PID}/direct/jobs/latest`);
    await page.route(`**/api/projects/${SILENT_PID}/direct/jobs/latest`, async route => {
      const res = await route.fetch();
      const json = await res.json();
      mutator(json.job);
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
    });
  };

  await routeJob(j => { j.status = 'ready'; j.output = {status: 'none', composedAt: null, kind: 'silent', durationSeconds: null, frames: null, revision: 0, checks: {}}; });
  await page.goto(`${ORIGIN}/#view=direct&projectId=${SILENT_PID}`);
  await waitFor(async () => /画面都写好了，合成一下就能看/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'uncomposed copy');
  assert.equal((await page.locator('[data-design-id="direct-bar"] button[data-df-compose]').textContent()).trim(), '合成成片');

  await routeJob(j => { j.status = 'composing'; j.output = {status: 'composing', composedAt: null, kind: 'narrated', durationSeconds: null, frames: null, revision: 0, checks: {}}; j.updatedAt = new Date(Date.now() - 12000).toISOString(); });
  await page.reload();
  await waitFor(async () => /正在合成，已用/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'composing copy');
  assert.equal(await page.locator('[data-design-id="direct-bar"] .pri').count(), 0);

  await routeJob(j => { j.status = 'failed'; j.failureCode = 'render_failed'; j.output = {status: 'failed', composedAt: null, kind: 'narrated', durationSeconds: null, frames: null, revision: 0, checks: {}}; });
  await page.reload();
  await waitFor(async () => /没合成成/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'compose failed copy');
  assert.equal((await page.locator('[data-design-id="direct-bar"] button[data-df-compose]').textContent()).trim(), '重新合成');

  await routeJob(j => { j.shots[5].status = 'queued'; j.shots[6].status = 'writing'; j.output = {status: 'none', composedAt: null, kind: 'silent', durationSeconds: null, frames: null, revision: 0, checks: {}}; });
  await page.reload();
  await waitFor(async () => /还差 2 镜/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'missing 2 shots copy');
  assert.equal(await page.locator('[data-design-id="direct-bar"] .pri').count(), 0);
  await page.unroute(`**/api/projects/${SILENT_PID}/direct/jobs/latest`);

  // ready + empty outputDigest without missing flag
  await page.route('**/api/desk/run/direct.show', async route => {
    const res = await route.fetch();
    const json = await res.json();
    json.data.film = {saved: false, versionId: null, outputDigest: null};
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });
  await page.goto(`${ORIGIN}/#view=direct&projectId=${PROMO_PID}`);
  await waitFor(async () => /成片文件不见了/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'empty digest treated as missing');
  await page.unroute('**/api/desk/run/direct.show');

  // ---- J) Save failures: disk_full / denied / film_unreadable + capture direct-savefail ----
  const routeSaveFail = async (status, code, message) => {
    await page.unroute('**/api/desk/run/direct.film.save');
    await page.route('**/api/desk/run/direct.film.save', route =>
      route.fulfill({status, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code, message}})})
    );
  };
  let leaveShowOnce = true;
  await page.route('**/api/desk/run/direct.show', async route => {
    const res = await route.fetch();
    const json = await res.json();
    if (leaveShowOnce) { json.data.film.saved = false; json.data.film.versionId = null; }
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });

  await routeSaveFail(507, 'disk_full', '硬盘空间不足');
  await page.goto(`${ORIGIN}/#view=direct&projectId=${LEAVE_PID}`);
  await waitFor(() => page.locator('[data-design-id="direct-bar"] button[data-df-save]').isVisible(), 'savefail bar');
  await page.locator('[data-design-id="direct-bar"] button[data-df-save]').click();
  await waitFor(async () => /硬盘满了/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'disk_full copy');
  assert.match((await page.locator('[data-design-id="direct-bar"]').textContent()) || '', /成片还在，不用重新合成/);
  await captureFullPage(page, 'direct-savefail-u.png', 1594, 884);
  await captureFullPage(page, 'direct-savefail-m.png', 390, 844);

  await routeSaveFail(403, 'denied', '没有权限');
  await page.locator('[data-design-id="direct-bar"] button[data-df-save]').click();
  await waitFor(async () => /没有写入权限/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'denied copy');

  await routeSaveFail(503, 'film_unreadable', '成片文件读不到');
  await page.locator('[data-design-id="direct-bar"] button[data-df-save]').click();
  await waitFor(async () => /成片文件读不到/.test((await page.locator('[data-design-id="direct-bar"]').textContent()) || ''), 'unreadable copy');

  await page.unroute('**/api/desk/run/direct.show');
  await page.unroute('**/api/desk/run/direct.film.save');

  // ---- K) Leave page mid-save: write must NOT be aborted ----
  let delayedDone = false;
  await page.route('**/api/desk/run/direct.film.save', async route => {
    await new Promise(r => setTimeout(r, 400));
    const res = await route.fetch();
    await route.fulfill({response: res});
    delayedDone = true;
  });
  await page.goto(`${ORIGIN}/#view=direct&projectId=${LEAVE_PID}`);
  await waitFor(() => page.locator('[data-design-id="direct-bar"] button[data-df-save]').isVisible(), 'leave-save bar');
  await page.locator('[data-design-id="direct-bar"] button[data-df-save]').click();
  await waitFor(async () => (await page.locator('[data-design-id="direct-bar"] button[data-df-save]').textContent() || '').trim() === '在存', 'saving button copy');
  await page.goto(`${ORIGIN}/#view=projects`);
  await waitFor(() => delayedDone, 'save completes after leaving page', 10000);
  await page.unroute('**/api/desk/run/direct.film.save');

  fs.writeFileSync(path.join(EVIDENCE_DIR, 'metrics.json'), JSON.stringify(report, null, 2));
  await ctx.close();
} finally {
  await browser.close();
}
""",
                encoding="utf-8",
            )

            env = {
                **os.environ,
                "PW_MODULE": pw_module,
                "PW_EXEC": pw_exec,
                "ORIGIN": origin,
                "COOKIE_NAME": cookie_name,
                "COOKIE_VALUE": cookie_value,
                "EVIDENCE_DIR": str(evidence_dir),
                "CTRL_URL": ctrl_url,
                "TALK_PID": talk["id"],
                "PROMO_PID": promo["id"],
                "SILENT_PID": silent["id"],
                "MISSING_PID": missing_proj["id"],
                "CHANGED_PID": changed_proj["id"],
                "STALE_PID": stale_proj["id"],
                "LEAVE_PID": leave_proj["id"],
                "DRAFT_METRICS_JSON": json.dumps(DRAFT_BAR_METRICS),
            }
            try:
                proc = subprocess.run([node, str(script_path)], env=env, capture_output=True, text=True, timeout=240)
            finally:
                ctrl_srv.shutdown()
                ctrl_srv.server_close()
                ctrl_thread.join(timeout=2)

            assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-2500:]}\nSTDERR:\n{proc.stderr[-2500:]}"

            # Disk & film.list verification for all 3 saved films (list_films returns newest first)
            for proj, expected_sha, expected_count in (
                (talk, talk_sha, 2),
                (promo, promo_sha, 1),
                (silent, silent_sha, 1),
                (leave_proj, leave_sha, 1),
            ):
                films = list_films(state_dir, project_id=proj["id"])
                versions = films["versions"]
                assert len(versions) == expected_count, f"{proj['id']} expected {expected_count} versions, got {len(versions)}"
                newest = versions[0]
                assert newest["sha256"] == expected_sha
                stored = show_film(state_dir, project_id=proj["id"], version_id=newest["versionId"], include_stored_path=True)
                disk_sha = hashlib.sha256(Path(stored["storedPath"]).read_bytes()).hexdigest()
                assert disk_sha == expected_sha, f"{proj['id']} disk sha mismatch"

            # output_changed must NOT have auto-saved
            changed_films = list_films(state_dir, project_id=changed_proj["id"])
            assert len(changed_films["versions"]) == 0, "output_changed must not auto-save"

            # Fake planner server must have received zero requests across entire save flow
            assert planner_log == [], f"planner must receive 0 requests, got {planner_log}"

            # Verify all required screenshots exist
            for fname in (
                "direct-u-full.png",
                "direct-d-full.png",
                "direct-m-full.png",
                "direct-saved-u.png",
                "direct-saved-m.png",
                "direct-stale-u.png",
                "direct-stale-m.png",
                "direct-savefail-u.png",
                "direct-savefail-m.png",
                "direct-silent-u.png",
                "direct-silent-m.png",
                "metrics.json",
            ):
                assert (evidence_dir / fname).is_file(), f"missing capture {fname}"

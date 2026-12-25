"""Static hygiene, XSS, responsive layout, thumbs fallback and real-browser video seek tests for /ui/workframe.js."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from scripts.atomic_write import write_json_atomic
from studio.project_store import ProjectStore
from studio.roughcut import film_store
from studio.server import StudioApplication

ROOT = Path(__file__).resolve().parents[1]
WORKFRAME_JS = ROOT / "studio/static/ui/workframe.js"
LEGACY_CSS_FILES = [
    ROOT / "studio/static/review.css",
    ROOT / "studio/static/review-cut.css",
    ROOT / "studio/static/workflow.css",
    ROOT / "studio/static/direct.css",
    ROOT / "studio/static/styles.css",
]

BROWSER_SCRIPT = r"""
import assert from 'node:assert/strict';

const [modulePath, executable, dataJson] = process.argv.slice(2);
const {baseUrl, pidA, vidA, vidB} = JSON.parse(dataJson);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});

try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  const page = await ctx.newPage();
  const pageErrors = [];
  const filmStatuses = [];
  const unexpected404s = [];
  const allowed404s = new Set([
    `/api/review/pieces/${pidA}/media/film/${vidB}`,
    '/api/review/pieces/missing-thumb-404',
  ]);

  page.on('pageerror', err => pageErrors.push(String(err)));
  page.on('response', resp => {
    const url = new URL(resp.url());
    if (url.pathname === `/api/review/pieces/${pidA}/media/film/${vidA}`) {
      filmStatuses.push(resp.status());
    }
    if (resp.status() === 404 && !allowed404s.has(url.pathname)) {
      unexpected404s.push(url.pathname);
    }
  });

  await page.goto(`${baseUrl}/`, {waitUntil: 'load'});
  const bodySize = await page.evaluate(() =>
    getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim()
  );
  assert.ok(bodySize, '--ty-body-size missing');

  await page.evaluate(() => {
    document.querySelector('.topbar')?.setAttribute('hidden', '');
    document.querySelector('#review-screen')?.setAttribute('hidden', '');
    document.querySelector('#desk-page')?.removeAttribute('hidden');
  });

  // 1. XSS escaping, no film button when filmLabel is null, FE-01 head without steps, dock caps & disabled reason
  const xssTitle = '<img src=x onerror="window.__xss=1">';
  const first = await page.evaluate(async ({xssTitle, pidA}) => {
    const wf = await import('/ui/workframe.js');
    const root = document.querySelector('#desk-page');
    const navCalls = [];
    const actionCalls = [];
    const deskNoFilm = {
      projectId: pidA,
      title: xssTitle,
      workspaceLabel: '<img src=x onerror="window.__xss=2">',
      sourceMode: 'workspace',
      filmLabel: null,
      steps: [],
    };
    root.innerHTML = wf.workHead(deskNoFilm, {screen: 'shots'}) +
      wf.workSteps(deskNoFilm, {screen: 'shots'}) +
      wf.workDock({
        title: '<img src=x onerror="window.__xss=3">',
        note: '左右键换镜头，1、2、3 改结论',
        notePhone: '点小图换镜头',
        secondary: [
          {label: '次一', action: 's1'},
          {label: '次二', action: 's2'},
          {label: '次三', action: 's3'},
        ],
        primary: {label: '确认精选，去配乐', action: 'confirm', disabled: true, reason: '先看完全部镜头'},
      });
    const unbind = wf.bindWorkframe(
      root,
      {go: (s, c) => navCalls.push([s, c])},
      deskNoFilm,
      {s1: () => actionCalls.push('s1'), confirm: () => actionCalls.push('confirm')}
    );
    const noFilmBtn = !root.querySelector('.wf-vw');
    const xssImgCount = root.querySelectorAll('img[src="x"]').length;
    const h1Text = root.querySelector('h1')?.textContent;
    const secCount = root.querySelectorAll('.wf-dock-acts .wf-btn:not(.wf-pri)').length;
    const reasonText = root.querySelector('.wf-reason')?.textContent;
    const priDisabled = root.querySelector('.wf-pri')?.disabled;
    const skelCount = root.querySelectorAll('.wf-steps .wf-skel').length;
    root.querySelector('.wf-seg3 button[data-go="script"]').click();
    root.querySelector('.wf-seg3 button[data-go="direct"]').click();
    root.querySelector('[data-wf-action="s1"]').click();
    root.querySelector('.wf-pri').click();
    unbind();
    root.querySelector('.wf-seg3 button[data-go="shots"]').click();
    return {
      xss: window.__xss ?? null,
      noFilmBtn, xssImgCount, h1Text, secCount, reasonText, priDisabled, skelCount,
      navCalls, actionCalls,
    };
  }, {xssTitle, pidA});

  assert.equal(first.xss, null);
  assert.equal(first.xssImgCount, 0);
  assert.equal(first.h1Text, xssTitle);
  assert.equal(first.noFilmBtn, true);
  assert.equal(first.secCount, 2);
  assert.equal(first.priDisabled, true);
  assert.equal(first.reasonText, '先看完全部镜头');
  assert.equal(first.skelCount, 5);
  assert.deepEqual(first.navCalls, [['script', {projectId: pidA}], ['direct', {projectId: pidA}]]);
  assert.deepEqual(first.actionCalls, ['s1']);

  // 2. Round-2 film/cut/doneNote/thumb rules + broken thumb fallback (no broken img left)
  const rulesCheck = await page.evaluate(async ({pidA, vidA}) => {
    const wf = await import('/ui/workframe.js');
    const root = document.querySelector('#desk-page');
    const desk = {
      projectId: pidA,
      title: '两天一夜 · 进山',
      workspaceLabel: '周末去山里',
      sourceMode: 'workspace',
      filmLabel: '第 4 版',
      steps: [
        {id: 'assets', title: '素材', note: '55 段视频，6 张照片', state: 'done', thumb: '/api/review/pieces/missing-thumb-404'},
        {id: 'shots', title: '挑镜头', note: '18 个，已确认', state: 'done', thumb: `/api/review/pieces/${pidA}/media/filmposter/${vidA}`},
        {id: 'cut', title: '配乐卡点', note: '按拍子排好了', doneNote: '夏夜公路', state: 'done'},
        {id: 'edit', title: '精修', note: '21:36 导出', state: 'todo', thumb: `/api/review/pieces/${pidA}/media/filmposter/${vidA}`},
        {id: 'film', title: '成片', note: '第 4 版等你看', state: 'now', thumb: `/api/review/pieces/${pidA}/media/filmposter/${vidA}`},
      ],
    };
    root.innerHTML = wf.workHead(desk, {screen: 'film'}) + wf.workSteps(desk, {screen: 'film'});
    const unbind = wf.bindWorkframe(root, {go: () => {}}, desk);
    await new Promise(resolve => setTimeout(resolve, 250));
    const filmBtnOnFilmScreen = Boolean(root.querySelector('.wf-vw'));
    const cutTextOnFilm = root.querySelector('.wf-steps button[data-go="cut"] .wf-tx .ty-note')?.textContent;
    const editIsNumber = root.querySelector('.wf-steps button[data-go="edit"] .wf-im')?.classList.contains('wf-num');
    const editHasImg = Boolean(root.querySelector('.wf-steps button[data-go="edit"] img'));
    const assetsFallbackNum = root.querySelector('.wf-steps button[data-go="files"] .wf-im')?.textContent?.trim();
    const assetsHasImg = Boolean(root.querySelector('.wf-steps button[data-go="files"] img'));
    const assetsHasNumClass = root.querySelector('.wf-steps button[data-go="files"] .wf-im')?.classList.contains('wf-num');
    unbind();

    // On cut screen (current step), cut shows note instead of doneNote
    root.innerHTML = wf.workHead(desk, {screen: 'cut'}) + wf.workSteps(desk, {screen: 'cut'});
    const cutTextOnCut = root.querySelector('.wf-steps button[data-go="cut"] .wf-tx .ty-note')?.textContent;
    const filmBtnOnCut = root.querySelector('.wf-vw')?.textContent?.trim();
    const barHeights = [...root.querySelectorAll('.wf-bars i')].map(el => el.getBoundingClientRect().height);
    return {
      filmBtnOnFilmScreen, cutTextOnFilm, cutTextOnCut, filmBtnOnCut, barHeights,
      editIsNumber, editHasImg, assetsFallbackNum, assetsHasImg, assetsHasNumClass,
    };
  }, {pidA, vidA});

  assert.equal(rulesCheck.filmBtnOnFilmScreen, false, 'film screen must not draw 看第 N 版 button');
  assert.equal(rulesCheck.cutTextOnFilm, '夏夜公路');
  assert.equal(rulesCheck.cutTextOnCut, '按拍子排好了');
  assert.equal(rulesCheck.barHeights.length, 8);
  assert.ok(rulesCheck.barHeights.every(h => h > 0), `equalizer bars collapsed under CSP: ${JSON.stringify(rulesCheck.barHeights)}`);
  assert.ok(rulesCheck.filmBtnOnCut.includes('看第 4 版'));
  const wfBtnCheck = await page.evaluate(() => {
    const root = document.querySelector('#desk-page');
    const vw = root.querySelector('.wf-vw');
    const svg = vw?.querySelector('svg');
    return {
      vwHasBtn: vw?.classList.contains('btn') ?? false,
      svgFill: svg ? getComputedStyle(svg).fill : '',
      svgStroke: svg ? getComputedStyle(svg).stroke : '',
    };
  });
  assert.equal(wfBtnCheck.vwHasBtn, true, 'header film button must reuse .btn');
  assert.equal(wfBtnCheck.svgFill, 'none', `play triangle must be hollow stroke, got fill=${wfBtnCheck.svgFill}`);
  assert.equal(rulesCheck.editIsNumber, true, 'todo step must draw number instead of thumbnail');
  assert.equal(rulesCheck.editHasImg, false);
  assert.equal(rulesCheck.assetsHasImg, false, 'broken thumbnail must fall back to number');
  assert.equal(rulesCheck.assetsHasNumClass, true);
  assert.equal(rulesCheck.assetsFallbackNum, '1');

  // 3. Full 5 steps + film button + real video seek (206) + cross-project 404
  const seekInfo = await page.evaluate(async ({pidA, vidA, vidB}) => {
    const wf = await import('/ui/workframe.js');
    const root = document.querySelector('#desk-page');
    const desk = {
      projectId: pidA,
      title: '两天一夜 · 进山',
      workspaceLabel: '周末去山里',
      sourceMode: 'workspace',
      filmLabel: '第 3 版',
      steps: [
        {id: 'assets', title: '素材', note: '55 段视频，6 张照片', state: 'done', thumb: `/api/review/pieces/${pidA}/media/filmposter/${vidA}`},
        {id: 'shots', title: '挑镜头', note: '18 个等你过目', state: 'now', thumb: `/api/review/pieces/${pidA}/media/filmposter/${vidA}`},
        {id: 'cut', title: '配乐卡点', note: '还没选歌', state: 'todo'},
        {id: 'edit', title: '精修', note: '还没开始', state: 'todo'},
        {id: 'film', title: '成片', note: '已出 3 版', state: 'todo'},
      ],
    };
    const fillerSheet = new CSSStyleSheet();
    fillerSheet.replaceSync('.wf-test-row{height:56px;margin-bottom:8px;padding:12px;background:var(--panel);border-radius:var(--r-md)}');
    if (!document.adoptedStyleSheets.includes(fillerSheet)) {
      document.adoptedStyleSheets = [...document.adoptedStyleSheets, fillerSheet];
    }
    const filler = Array.from({length: 24}, (_, i) =>
      `<div class="wf-test-row" data-last="${i === 23 ? '1' : '0'}">镜头行 ${i + 1}</div>`
    ).join('');
    root.innerHTML = wf.workHead(desk, {screen: 'shots'}) +
      wf.workSteps(desk, {screen: 'shots'}) +
      `<div class="dv-out--wide"><div class="dv-player"><div class="dv-stage">` +
      `<video id="t-film" width="320" height="180" controls preload="auto" poster="/api/review/pieces/${pidA}/media/filmposter/${vidA}" src="/api/review/pieces/${pidA}/media/film/${vidA}"></video>` +
      `</div></div></div>` +
      filler +
      wf.workDock({
        title: '18 个精选，0:52',
        note: '左右键换镜头，1、2、3 改结论',
        notePhone: '点小图换镜头',
        secondary: [{label: '从头播一遍', action: 'replay'}],
        primary: {label: '确认精选，去配乐', go: 'cut'},
      });
    const video = document.querySelector('#t-film');
    await new Promise((resolve, reject) => {
      if (video.readyState >= 1) return resolve();
      video.addEventListener('loadedmetadata', resolve, {once: true});
      video.addEventListener('error', () => reject(new Error('video load failed')), {once: true});
    });
    video.currentTime = video.duration / 2;
    await new Promise(resolve => {
      video.addEventListener('seeked', resolve, {once: true});
      setTimeout(resolve, 4000);
    });
    const crossResp = await fetch(`/api/review/pieces/${pidA}/media/film/${vidB}`);
    const posterResp = await fetch(`/api/review/pieces/${pidA}/media/filmposter/${vidA}`);
    const currentBtns = [...root.querySelectorAll('.wf-steps button[aria-current="step"]')].map(b => b.dataset.go);
    const stepCount = root.querySelectorAll('.wf-steps button').length;
    const width1440 = root.querySelector('.wf-steps').getBoundingClientRect().width;
    const overflow1440 = document.documentElement.scrollWidth > document.documentElement.clientWidth;
    return {
      seekedTime: video.currentTime,
      duration: video.duration,
      videoError: video.error ? video.error.message : null,
      crossStatus: crossResp.status,
      posterStatus: posterResp.status,
      hasFilmBtn: Boolean(root.querySelector('.wf-vw')),
      filmBtnText: root.querySelector('.wf-vw')?.textContent?.trim(),
      currentBtns,
      stepCount,
      width1440,
      overflow1440,
    };
  }, {pidA, vidA, vidB});

  assert.equal(seekInfo.videoError, null);
  assert.ok(seekInfo.seekedTime > 1.0, `seekedTime too small: ${seekInfo.seekedTime}`);
  assert.ok(filmStatuses.includes(206), `expected HTTP 206 when seeking film, saw ${JSON.stringify(filmStatuses)}`);
  assert.equal(seekInfo.crossStatus, 404);
  assert.equal(seekInfo.posterStatus, 200);
  assert.equal(seekInfo.hasFilmBtn, true);
  assert.ok(seekInfo.filmBtnText.includes('看第 3 版'));
  assert.deepEqual(seekInfo.currentBtns, ['shots']);
  assert.equal(seekInfo.stepCount, 5);
  assert.equal(seekInfo.overflow1440, false);

  // 4. 1710x1069 grows wider than 1440x900
  await page.setViewportSize({width: 1710, height: 1069});
  const wide = await page.evaluate(() => ({
    w: document.querySelector('.wf-steps').getBoundingClientRect().width,
    overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
  }));
  assert.equal(wide.overflow, false);
  assert.ok(wide.w > seekInfo.width1440, `expected 1710 width (${wide.w}) > 1440 width (${seekInfo.width1440})`);

  // 5. 390x844 mobile: no horizontal overflow, sticky dock above tabbar, last row not covered
  await page.setViewportSize({width: 390, height: 844});
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  const mobile = await page.evaluate(() => {
    const dock = document.querySelector('.wf-dock').getBoundingClientRect();
    const last = document.querySelector('[data-last="1"]').getBoundingClientRect();
    const side = document.querySelector('#app > .side').getBoundingClientRect();
    const overflowing = [...document.querySelectorAll('*')]
      .filter(el => el.getBoundingClientRect().right > document.documentElement.clientWidth + 1)
      .slice(0, 8)
      .map(el => ({tag: el.tagName, id: el.id, cls: el.className, right: Math.round(el.getBoundingClientRect().right)}));
    return {
      overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
      dockBottom: dock.bottom,
      dockTop: dock.top,
      lastBottom: last.bottom,
      sideTop: side.top,
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
      overflowing,
    };
  });
  assert.equal(mobile.overflow, false, `mobile horizontal overflow: ${JSON.stringify(mobile)}`);
  assert.ok(mobile.dockBottom <= mobile.sideTop + 2, `dock overlapped tabbar: ${JSON.stringify(mobile)}`);
  assert.ok(mobile.lastBottom <= mobile.dockTop + 1, `dock covered last row: ${JSON.stringify(mobile)}`);

  // L15 Item 4 & 5: verify dock primary button uses .btn.pri (--ac-soft) and CSP-safe dynamic styles render non-zero widths/heights
  const priCheck = await page.evaluate(() => {
    const pri = document.querySelector('.wf-dock .wf-pri');
    return {
      hasBtn: pri?.classList.contains('btn') ?? false,
      hasPri: pri?.classList.contains('pri') ?? false,
      bg: pri ? getComputedStyle(pri).backgroundColor : '',
    };
  });
  assert.equal(priCheck.hasBtn, true, 'dock primary button must use .btn');
  assert.equal(priCheck.hasPri, true, 'dock primary button must use .pri');
  assert.equal(priCheck.bg, 'rgb(24, 114, 122)', `dock primary button must match --ac-soft (#18727A), got ${priCheck.bg}`);

  const cspStyleCheck = await page.evaluate(async () => {
    // a) settings-places.js progress fill bar
    const spHost = document.createElement('div');
    spHost.className = 'desk-set';
    document.body.append(spHost);
    const origFetch = window.fetch.bind(window);
    window.fetch = async (url, opts) => {
      const s = String(url);
      if (s.includes('/api/settings/archive/second-copy')) {
        return new Response(JSON.stringify({
          ok: true, revision: 1, totalCount: 100, localCount: 100, hasSecondCopyCount: 60, missingSecondCopyCount: 40,
          local: {inUseCount: 10, availableBytes: 5e10, online: true},
          primaryExternal: {id: 'loc1', label: '盘1', online: true, storedCount: 60, availableBytes: 5e10, readbackState: 'ok', volumeChanged: false},
          locations: [{id: 'loc1', label: '盘1', online: true, storedCount: 60, availableBytes: 5e10, readbackState: 'ok', volumeChanged: false}],
          verifyJob: {jobId: 'j1', state: 'running', totalCount: 100, checkedCount: 45, verifiedCount: 45, mismatches: [], missing: [], unreadable: [], offlineVolumes: [], volumeChangedVolumes: []},
        }), {status: 200, headers: {'Content-Type': 'application/json'}});
      }
      return origFetch(url, opts);
    };
    const sp = await import('/pages/settings-places.js');
    const spHandle = sp.mount({root: spHost, signal: new AbortController().signal, go: () => {}, onDispose: () => {}});
    await new Promise(r => setTimeout(r, 80));
    const fillRect = spHost.querySelector('.setplc-fill')?.getBoundingClientRect();
    const trackRect = spHost.querySelector('.setplc-track')?.getBoundingClientRect();
    spHandle.dispose();
    spHost.remove();

    // b) clipview.js segment timeline bar
    const cv = await import('/ui/clipview.js');
    const cvHandle = cv.openClipView({
      item: {
        assetId: 'a1', version: 1, title: '测试视频', kind: 'video', durationMs: 10000,
        frame: 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
        segments: [
          {startMs: 0, endMs: 4000, visual: '第一段'},
          {startMs: 4000, endMs: 10000, visual: '第二段'},
        ],
      },
      items: [],
      index: 0,
    });
    await new Promise(r => setTimeout(r, 50));
    const tlbWidths = [...cvHandle.dialog.querySelectorAll('.tlb i')].map(el => el.getBoundingClientRect().width);
    cvHandle.close();

    // c) film.js equalizer bars & scrub button flex-grow
    const filmHost = document.createElement('div');
    document.body.append(filmHost);
    const filmMod = await import('/pages/film.js');
    const fc = new AbortController();
    const filmCleanup = [];
    filmMod.mount({
      root: filmHost, projectId: 'p-csp', revision: 1, draft: {}, signal: fc.signal,
      go: () => {}, onDispose: fn => filmCleanup.push(fn),
      stateBlock: () => '',
      read: async (_fb, loader, done) => { done(await loader(fc.signal)); },
      run: async () => ({data: {
        projectTitle: '测试成片', workspaceLabel: '工作区', sourceMode: 'workspace', currentVersionId: 'v1',
        desk: {
          projectId: 'p-csp', title: '测试成片', workspaceLabel: '工作区', sourceMode: 'workspace', filmLabel: '第 1 版',
          steps: [
            {id: 'assets', title: '素材', note: '2 段视频，1 张照片', state: 'done'},
            {id: 'shots', title: '挑镜头', note: '2 个，已确认', state: 'done'},
            {id: 'cut', title: '配乐卡点', note: '夏夜公路', state: 'done'},
            {id: 'edit', title: '精修', note: '已导出', state: 'done'},
            {id: 'film', title: '成片', note: '第 1 版等你看', state: 'now'},
          ],
        },
        versions: [{versionId: 'v1', versionNumber: 1, label: '第 1 版', durationSeconds: 30, shotStarts: [0, 8, 22], checks: []}],
      }}),
    });
    await new Promise(r => setTimeout(r, 80));
    const filmBarHeights = [...filmHost.querySelectorAll('.wf-bars i')].map(el => el.getBoundingClientRect().height);
    const filmScrubGrow = [...filmHost.querySelectorAll('.scrub [data-w]')].map(el => Number(getComputedStyle(el).flexGrow));
    fc.abort();
    filmCleanup.forEach(fn => fn?.());
    filmHost.remove();
    window.fetch = origFetch;
    return {
      fillW: fillRect?.width ?? 0,
      trackW: trackRect?.width ?? 0,
      tlbWidths,
      filmBarHeights,
      filmScrubGrow,
    };
  });
  assert.ok(cspStyleCheck.fillW > 0 && cspStyleCheck.fillW < cspStyleCheck.trackW, `settings-places fill bar collapsed under CSP: ${JSON.stringify(cspStyleCheck)}`);
  assert.ok(cspStyleCheck.tlbWidths.length === 2 && cspStyleCheck.tlbWidths.every(w => w > 0), `clipview timeline collapsed under CSP: ${JSON.stringify(cspStyleCheck)}`);
  assert.ok(cspStyleCheck.filmBarHeights.length === 8 && cspStyleCheck.filmBarHeights.every(h => h > 0) && new Set(cspStyleCheck.filmBarHeights.map(h => h.toFixed(1))).size > 1, `film equalizer bars collapsed under CSP: ${JSON.stringify(cspStyleCheck)}`);
  assert.ok(cspStyleCheck.filmScrubGrow.length > 0 && cspStyleCheck.filmScrubGrow.some(g => g > 1), `film scrub --w collapsed under CSP: ${JSON.stringify(cspStyleCheck)}`);

  assert.deepEqual(unexpected404s, [], `unexpected 404s: ${JSON.stringify(unexpected404s)}`);
  assert.deepEqual(pageErrors, [], `browser errors: ${JSON.stringify(pageErrors)}`);
  console.log('WORKFRAME_OK', JSON.stringify({filmStatuses, width1440: seekInfo.width1440, width1710: wide.w, mobile}));
} finally {
  await browser.close();
}
"""


def _make_mp4(path: Path, duration: float = 4.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc=size=640x360:rate=24:duration={duration}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-movflags", "+faststart", str(path),
        ],
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    return path


def _pass_checks(_video, **_kwargs):
    return {
        "state": "ready",
        "checks": [{"id": "picture", "title": "画面", "status": "pass", "detail": "正常", "errorCodes": []}],
        "errorCodes": [],
        "summary": {"ok": True},
        "meta": {"durationSeconds": 4.0, "width": 640, "height": 360, "fps": 24.0, "frameCount": 96},
    }


def test_workframe_static_hygiene_and_no_class_collisions():
    assert WORKFRAME_JS.exists(), "missing studio/static/ui/workframe.js"
    js = WORKFRAME_JS.read_text(encoding="utf-8")

    for name in ("workHead", "workSteps", "workDock", "bindWorkframe"):
        assert f"export function {name}(" in js, f"missing export {name}"
    assert "onerror=" not in js.lower(), "inline onerror forbidden in workframe.js"
    assert "style=" not in js.lower(), "inline style forbidden in workframe.js under style-src 'self'"

    css = js.split("const STYLES = `", 1)[1].split("`;", 1)[0]
    assert not re.search(r"(^|[}\n,])\.wf-btn\s*\{", css), "workframe.js must reuse styles.css .btn instead of redefining .wf-btn"
    assert not re.search(r"(^|[}\n,])\.wf-btn\.wf-pri\s*\{", css), "workframe.js must reuse styles.css .btn.pri instead of redefining .wf-btn.wf-pri"
    assert re.search(r"\.wf-vw\s+\.wf-ic\{[^}]*fill:none", css), "play icon must use hollow stroke"
    styles_css = (ROOT / "studio/static/styles.css").read_text(encoding="utf-8")
    assert ".btn.pri{border-color:var(--ac-soft);background:var(--ac-soft)}" in styles_css
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hardcoded hex color in workframe CSS"
    assert not re.search(r"\brgba?\(", css), "hardcoded rgb/rgba color in workframe CSS"
    assert not re.search(r"font-size:\s*\d", css), "hardcoded pixel font-size in workframe CSS"

    without_hover_media = re.sub(r"@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}", "", css)
    assert ":hover" not in without_hover_media, "found :hover outside @media (hover:hover)"

    wf_classes = {
        cls for cls in re.findall(r"(?<![0-9])\.([A-Za-z_][A-Za-z0-9_-]*)", css)
        if not cls.startswith("ty-")
    }
    assert wf_classes, "expected CSS classes in workframe.js"
    assert all(cls.startswith("wf-") for cls in wf_classes), f"non-wf- classes found: {wf_classes}"

    legacy_classes: set[str] = set()
    for css_file in LEGACY_CSS_FILES:
        if css_file.exists():
            legacy_classes.update(re.findall(r"\.([A-Za-z_][A-Za-z0-9_-]*)", css_file.read_text(encoding="utf-8")))
    collisions = wf_classes & legacy_classes
    assert not collisions, f"CSS class collisions with legacy stylesheets: {sorted(collisions)}"


def _start_shell_server(app: StudioApplication) -> tuple[ThreadingHTTPServer, threading.Thread, str]:
    base_handler = app.handler()
    index_html = (ROOT / "studio/static/index.html").read_text(encoding="utf-8")
    shell_html = re.sub(
        r'<script\s+type="module"\s+src="/app\.js"></script>\s*',
        "",
        index_html,
    ).encode("utf-8")

    class ShellHandler(base_handler):
        def do_GET(self):
            if self.path == "/" or self.path == "/__workframe__":
                self._send(200, shell_html, "text/html; charset=utf-8")
                return
            super().do_GET()

    server = ThreadingHTTPServer(("127.0.0.1", 0), ShellHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, thread, f"http://{host}:{port}"


def test_workframe_browser_xss_responsive_bindings_and_video_206(tmp_path, monkeypatch):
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

    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    workspace = media_root / "projects/trip/work"
    workspace.mkdir(parents=True)
    write_json_atomic(workspace.parent / "project-manifest.json", {"title": "周末去山里"})
    write_json_atomic(workspace / "ai-analysis/media-manifest.json", {"items": [{"type": "video"}]})

    store = ProjectStore(tmp_path / "state")
    proj_a = store.create_project(title="两天一夜", local_workspace=str(workspace))
    proj_b = store.create_project(title="另一作品")
    pid_a, pid_b = proj_a["id"], proj_b["id"]

    film_a = _make_mp4(tmp_path / "film_a.mp4", duration=4.0)
    film_b = _make_mp4(tmp_path / "film_b.mp4", duration=2.0)
    rec_a = film_store.receive_film(
        store.state_dir,
        project_id=pid_a,
        revision=proj_a["revision"],
        source_kind="manual",
        export_id="exp-a",
        local_ref=film_a,
        sha256=hashlib.sha256(film_a.read_bytes()).hexdigest(),
        check_runner=_pass_checks,
    )
    rec_b = film_store.receive_film(
        store.state_dir,
        project_id=pid_b,
        revision=proj_b["revision"],
        source_kind="manual",
        export_id="exp-b",
        local_ref=film_b,
        sha256=hashlib.sha256(film_b.read_bytes()).hexdigest(),
        check_runner=_pass_checks,
    )
    vid_a, vid_b = rec_a["versionId"], rec_b["versionId"]

    app = StudioApplication(store)
    server, thread, base_url = _start_shell_server(app)
    try:
        payload = json.dumps({"baseUrl": base_url, "pidA": pid_a, "vidA": vid_a, "vidB": vid_b})
        result = subprocess.run(
            [node, "--input-type=module", "-", module, executable, payload],
            input=BROWSER_SCRIPT,
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=120,
        )
        assert result.returncode == 0, f"STDOUT:\n{result.stdout[-2000:]}\nSTDERR:\n{result.stderr[-3000:]}"
        assert "WORKFRAME_OK" in result.stdout
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

"""F43 real-browser & real-disk tests for inbox reading status bar and resume flows.

Uses real index.html, real Studio server, real files, and zero page.route / module stubs.
Only faked boundaries mirror tests/test_inbox_walkthrough.py:
- OS folder chooser dialog (studio.settings.folders._choose_directory)
- Fake codex CLI on PATH for the AI-look-while-stopped test
- Temporary trash directory (app.trash_backend)
"""
from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from media_ops import scan_media_manifest as scanner  # noqa: E402
from scripts.atomic_write import write_text_atomic  # noqa: E402
from scripts.media import file_sha256  # noqa: E402
from studio.desk import cli  # noqa: E402
from studio.inbox_manifest import load_scan  # noqa: E402
from studio.settings import folders as studio_folders  # noqa: E402
from tests.test_inbox_browser_walk import _make_cookie_spec  # noqa: E402
from tests.test_inbox_walkthrough import (  # noqa: E402
    _TempTrashBackend,
    _approve_and_run,
    _archived_files,
    _install_fake_codex,
    _live_server,
    _make_jpeg,
    _post_op,
    _run_scan,
    _wait_job,
    _write_codex_responses,
)

EVIDENCE_DIR = Path.home() / ".photo-content-os" / "evidence" / "pdesk-solid-f43"


def _make_photo_set(folder: Path, count: int, *, date_str: str = "2026:05:10", prefix: str = "p") -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for idx in range(count):
        hour = 9 + (idx // 60)
        minute = idx % 60
        color = ((idx * 37) % 256, (idx * 73 + 40) % 256, (idx * 113 + 80) % 256)
        p = folder / f"{prefix}_{idx:02d}.jpg"
        _make_jpeg(p, color, f"{date_str} {hour:02d}:{minute:02d}:00", seed=idx + 100)
        paths.append(p)
    return paths


def _issue_cookie_spec(server) -> dict[str, object]:
    session = server.desk_sessions
    pair = session.exchange(session._issue()).split(";")[0]
    return _make_cookie_spec(pair, session.origin)


def _run_node(node: str, js_source: str, config: dict) -> dict:
    proc = subprocess.run(
        [node, "--input-type=module", "-e", js_source, config["module"], config["exe"], json.dumps(config)],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"node failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    assert lines, f"no JSON output from node:\nSTDERR:\n{proc.stderr}"
    return json.loads(lines[-1])


def _browser_env():
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    node, module = _resolve_node_and_playwright()
    exe = _resolve_browser_executable()
    if not module or not exe:
        pytest.skip("需要开发机浏览器")
    return node, module, exe


def _make_ctl_server(handlers: dict):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class _Ctl(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            name = self.path.lstrip("/")
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            fn = handlers.get(name)
            if fn is None:
                self.send_response(404)
                self.end_headers()
                return
            try:
                result = fn(body)
                payload = json.dumps(result, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except Exception as exc:
                payload = json.dumps({"error": repr(exc)}, ensure_ascii=False).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Ctl)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, t, f"http://127.0.0.1:{srv.server_port}"


def _disk_media_count(scan_id: str) -> int:
    doc = load_scan(scan_id)
    assert isinstance(doc, dict), f"missing scan manifest {scan_id}"
    return sum(1 for row in (doc.get("items") or []) if isinstance(row, dict) and row.get("media_type") != "metadata")


def _spawn_kill9_scan(media_root: Path, raw_dir: Path, state_dir: Path, ready_file: Path, pause_file: Path, stop_at: int = 5) -> dict:
    child_code = f"""
import os, sys, threading, time
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(SCRIPTS)!r})
os.environ["LOCAL_MEDIA_ROOT"] = {str(media_root)!r}
from media_ops import scan_media_manifest as scanner
from studio.server import serve
from scripts.atomic_write import write_json_atomic
from studio.inbox_manifest import _source, _launch

state_dir = Path({str(state_dir)!r})
raw_dir = Path({str(raw_dir)!r})
server = serve(state_dir=state_dir, port=0)
t = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
t.start()
app = next(
    cell.cell_contents
    for cell in server.RequestHandlerClass._write_request.__closure__
    if hasattr(cell.cell_contents, "direct_video")
)
orig = scanner.media_identity
seen = []
def gated(path, source, **kw):
    seen.append(path.name)
    if len(seen) == {stop_at}:
        write_json_atomic(Path({str(pause_file)!r}), {{"seen": seen, "pid": os.getpid()}}, random_temp=True)
        time.sleep(30)
    return orig(path, source, **kw)
scanner.media_identity = gated
scan_id = _source(raw_dir)
job = _launch(app, raw_dir, scan_id)
write_json_atomic(Path({str(ready_file)!r}), {{"port": server.server_port, "jobId": job["jobId"], "scanId": scan_id, "pid": os.getpid()}}, random_temp=True)
time.sleep(40)
"""
    proc = subprocess.Popen([sys.executable, "-c", child_code])
    try:
        deadline = time.monotonic() + 30
        while not pause_file.exists():
            assert proc.poll() is None, f"child exited early: {proc.returncode}"
            assert time.monotonic() < deadline, "child never reached pause file"
            time.sleep(0.05)
        ready = json.loads(ready_file.read_text(encoding="utf-8"))
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
    return ready


def _browser_helpers_js() -> str:
    return r"""
async function openInbox(browser, {viewport, cookie, origin, onPage = null}) {
  const ctx = await browser.newContext({viewport});
  await ctx.addCookies([cookie]);
  const page = await ctx.newPage();
  if (onPage) onPage(page);
  const bootPromise = page.waitForResponse(
    res => res.url().startsWith(`${origin}/api/bootstrap`) && res.status() === 200,
    {timeout: 15000},
  );
  await page.goto(`${origin}/#view=inbox`, {waitUntil: 'domcontentloaded'});
  await bootPromise;
  return {ctx, page};
}

async function measureReadingBar(page, label) {
  const bar = page.locator('.hub-readingbar');
  await bar.waitFor({state: 'visible', timeout: 15000});
  const info = await page.evaluate(() => {
    const el = document.querySelector('.hub-readingbar');
    if (!el) return null;
    const status = el.querySelector('[role=status]');
    const btn = el.querySelector('button');
    const sRect = status.getBoundingClientRect();
    const bRect = btn.getBoundingClientRect();
    const countLines = (node) => {
      const range = document.createRange();
      range.selectNodeContents(node);
      const rects = [...range.getClientRects()].filter(r => r.width > 1 && r.height > 1);
      const tops = [];
      for (const r of rects) {
        if (!tops.some(t => Math.abs(t - r.top) < 6)) tops.push(r.top);
      }
      return tops.length;
    };
    const barRect = el.getBoundingClientRect();
    return {
      text: status.textContent.trim(),
      btnText: btn.textContent.trim(),
      state: el.dataset.readingState || '',
      lineCount: countLines(status),
      btnLineCount: countLines(btn),
      statusClipped: status.scrollWidth > status.clientWidth + 1,
      btnHeight: bRect.height,
      btnWidth: bRect.width,
      btnInsideBar: bRect.right <= barRect.right + 1 && bRect.left >= barRect.left - 1,
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
      statusRect: {w: sRect.width, h: sRect.height},
    };
  });
  assert.ok(info, `${label}: .hub-readingbar missing`);
  assert.ok(info.lineCount <= 2, `${label}: status wrapped to ${info.lineCount} lines: "${info.text}"`);
  assert.equal(info.statusClipped, false, `${label}: status text clipped: "${info.text}"`);
  assert.ok(info.btnLineCount <= 1, `${label}: button wrapped to ${info.btnLineCount} lines: "${info.btnText}"`);
  assert.ok(info.btnHeight >= 30 && info.btnInsideBar, `${label}: button not cleanly clickable: ${JSON.stringify(info)}`);
  assert.ok(info.scrollWidth <= info.innerWidth + 1, `${label}: horizontal overflow ${info.scrollWidth} > ${info.innerWidth}`);
  return info;
}

async function resumeAndWaitComplete(page, btnText, label) {
  const deskDone = page.waitForResponse(
    async res => {
      if (!res.url().endsWith('/api/desk/run/footage.desk') || res.status() !== 200) return false;
      try {
        const body = await res.json();
        return body?.data?.reading === null;
      } catch {
        return false;
      }
    },
    {timeout: 30000},
  );
  await page.locator(`.hub-readingbar button:has-text("${btnText}")`).click();
  const res = await deskDone;
  const body = await res.json();
  assert.equal(body?.data?.reading, null, `${label}: expected reading=null after resume`);
  await page.locator('.hub-readingbar').waitFor({state: 'hidden', timeout: 10000});
  return body.data;
}
"""


def test_reading_stopped_cross_browser_and_resume(tmp_path, monkeypatch):
    """Stop partway on ~24 photos: bar matches disk, survives refresh & fresh 390px browser, hides on inner lanes, resumes without rereading."""
    node, module, exe = _browser_env()
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    media_root = tmp_path / "media"
    raw_dir = tmp_path / "raw-stopped"
    state_dir = tmp_path / "state"
    for d in (media_root, raw_dir, state_dir):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    _make_photo_set(raw_dir, 24)
    monkeypatch.setattr(studio_folders, "_choose_directory", lambda: raw_dir)

    seen_reads: list[str] = []
    seen_lock = threading.Lock()
    pause_gate = threading.Event()
    reached_stop_point = threading.Event()
    original_identity = scanner.media_identity

    def paced_identity(path, source, **kwargs):
        with seen_lock:
            seen_reads.append(path.name)
            n = len(seen_reads)
        if n == 6 and not pause_gate.is_set():
            reached_stop_point.set()
            pause_gate.wait(10)
            if callable(kwargs.get("progress")):
                kwargs["progress"](5)
        return original_identity(path, source, **kwargs)

    monkeypatch.setattr(scanner, "media_identity", paced_identity)
    trash = _TempTrashBackend(tmp_path / "trash")

    with _live_server(state_dir, trash) as (server, app, port, headers):
        def wait_pause(_body):
            assert reached_stop_point.wait(20), "scan did not reach photo #6"
            return {"ok": True}

        def release_pause(_body):
            pause_gate.set()
            return {"ok": True}

        def disk_state(_body):
            from studio.inbox_manifest import latest_scan_id
            sid = latest_scan_id()
            doc = load_scan(sid) if sid else None
            completed = sorted(
                Path(row["absolute_path"]).name
                for row in ((doc or {}).get("items") or [])
                if isinstance(row, dict) and row.get("media_type") != "metadata" and row.get("absolute_path")
            )
            with seen_lock:
                reads = list(seen_reads)
            return {
                "scanId": sid,
                "diskCount": len(completed),
                "completedNames": completed,
                "reads": reads,
            }

        def clear_reads(_body):
            with seen_lock:
                seen_reads.clear()
            return {"ok": True}

        def new_cookie(_body):
            return {"cookie": _issue_cookie_spec(server)}

        ctl_srv, _ctl_t, ctl_origin = _make_ctl_server({
            "wait_pause": wait_pause,
            "release_pause": release_pause,
            "disk_state": disk_state,
            "clear_reads": clear_reads,
            "new_cookie": new_cookie,
        })
        try:
            js = r"""
import assert from 'node:assert/strict';
import path from 'node:path';
const [modPath, exePath, cfgJson] = process.argv.slice(1);
const cfg = JSON.parse(cfgJson);
const {chromium} = await import(modPath);
const ctl = async (name) => {
  const r = await fetch(`${cfg.ctl}/${name}`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'});
  assert.equal(r.ok, true, `ctl ${name} failed`);
  return r.json();
};
""" + _browser_helpers_js() + r"""
const browser = await chromium.launch({executablePath: exePath, headless: true});
const errors = [];
try {
  const {page} = await openInbox(browser, {
    viewport: {width: 1440, height: 900},
    cookie: cfg.cookie,
    origin: cfg.origin,
    onPage: p => p.on('pageerror', e => errors.push(`d-pageerror: ${e.message}`)),
  });
  await page.locator('[data-state-action="pick"], [data-import], button:has-text("选文件夹")').first().click();
  await ctl('wait_pause');
  await page.locator('.hub-scanbar').waitFor({state: 'visible', timeout: 10000});
  const stopSent = page.waitForResponse(
    res => res.url().endsWith('/api/desk/run/footage.job') && res.request().postData()?.includes('"stop"'),
    {timeout: 10000},
  );
  await page.locator('.hub-scanbar button:has-text("停下")').click();
  await stopSent;
  await ctl('release_pause');

  const d1 = await measureReadingBar(page, 'stopped-desktop');
  const ds1 = await ctl('disk_state');
  assert.ok(ds1.diskCount > 0 && ds1.diskCount < 24, `expected partial scan, got ${ds1.diskCount}`);
  assert.equal(d1.text, `还没读完，先看已经读到的 ${ds1.diskCount} 个`);
  assert.equal(d1.btnText, '接着读');
  await page.screenshot({path: path.join(cfg.evidenceDir, 'stopped-desktop.png'), animations: 'disabled'});

  // Inner lanes must NOT show reading bar.
  for (const lane of ['ask', 'put', 'cut']) {
    await page.goto(`${cfg.origin}/#view=inbox&tab=${lane}`, {waitUntil: 'domcontentloaded'});
    await page.waitForTimeout(250);
    assert.equal(await page.locator('.hub-readingbar').isVisible(), false, `reading bar leaked on tab=${lane}`);
  }
  await page.goto(`${cfg.origin}/#view=inbox`, {waitUntil: 'domcontentloaded'});
  await measureReadingBar(page, 'stopped-after-lanes');

  // Refresh keeps reading bar.
  await page.reload({waitUntil: 'domcontentloaded'});
  const dReload = await measureReadingBar(page, 'stopped-reload');
  assert.equal(dReload.text, d1.text);

  // Fresh 390x844 browser context (brand new session, empty localStorage).
  const mCookie = (await ctl('new_cookie')).cookie;
  const {page: mPage} = await openInbox(browser, {
    viewport: {width: 390, height: 844},
    cookie: mCookie,
    origin: cfg.origin,
    onPage: p => p.on('pageerror', e => errors.push(`m-pageerror: ${e.message}`)),
  });
  const m1 = await measureReadingBar(mPage, 'stopped-mobile');
  assert.equal(m1.text, d1.text);
  assert.equal(m1.btnText, '接着读');
  await mPage.screenshot({path: path.join(cfg.evidenceDir, 'stopped-mobile.png'), animations: 'disabled'});

  // Record actually-completed files on disk before resume, clear log, then resume.
  const beforeCompleted = ds1.completedNames;
  await ctl('clear_reads');
  await resumeAndWaitComplete(page, '接着读', 'stopped-resume');
  const ds2 = await ctl('disk_state');
  assert.equal(ds2.diskCount, 24, `expected 24 files after resume, got ${ds2.diskCount}`);
  const reread = ds2.reads.filter(n => beforeCompleted.includes(n));
  assert.equal(reread.length, 0, `already-read files were reread: ${JSON.stringify(reread)}`);
  assert.equal(errors.length, 0, errors.join('; '));
  console.log(JSON.stringify({ok: true, stoppedCount: ds1.diskCount, finalCount: ds2.diskCount, reread, mobileLines: m1.lineCount}));
} finally {
  await browser.close();
}
"""
            res = _run_node(node, js, {
                "module": module,
                "exe": exe,
                "origin": server.desk_sessions.origin,
                "cookie": _issue_cookie_spec(server),
                "ctl": ctl_origin,
                "evidenceDir": str(EVIDENCE_DIR),
            })
            assert res["ok"] is True
        finally:
            ctl_srv.shutdown()
            ctl_srv.server_close()


def test_reading_kill9_and_resume(tmp_path, monkeypatch):
    """Kill -9 Studio server mid-scan, restart, open fresh index.html: reading bar appears and resumes from checkpoints."""
    node, module, exe = _browser_env()
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    media_root = tmp_path / "media"
    raw_dir = tmp_path / "raw-kill9"
    state_dir = tmp_path / "state"
    for d in (media_root, raw_dir, state_dir):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    _make_photo_set(raw_dir, 16, prefix="k")

    ready = _spawn_kill9_scan(media_root, raw_dir, state_dir, tmp_path / "ready.json", tmp_path / "paused.json", stop_at=5)

    from media_ops.scan_media_manifest import staging_root
    parts_dir = staging_root() / f"{ready['scanId']}.parts"
    part_count = len(list(parts_dir.glob("*.json")))
    assert part_count >= 4, f"expected >=4 checkpoint files in {parts_dir}, got {part_count}"

    # Record original SHAs before opening partial scan page.
    orig_shas = {p.name: file_sha256(p) for p in raw_dir.iterdir() if p.is_file()}
    first_part = json.loads(sorted(parts_dir.glob("*.json"))[0].read_text(encoding="utf-8"))
    first_row = next(r for r in first_part["items"] if r.get("media_type") != "metadata")
    first_sha = first_row["sha256"]
    first_asset_id = first_row["assetId"]
    first_file = Path(first_row["absolute_path"])
    # Ensure width 320 frame is NOT pre-cached so we prove render_frame creates it on demand.
    frame_320 = staging_root() / "frames" / f"{first_sha}_320.jpg"
    frame_1280 = staging_root() / "frames" / f"{first_sha}_1280.jpg"
    frame_320.unlink(missing_ok=True)
    frame_1280.unlink(missing_ok=True)

    resumed_reads: list[str] = []
    orig_id = scanner.media_identity

    def record_id(path, source, **kwargs):
        resumed_reads.append(path.name)
        return orig_id(path, source, **kwargs)

    monkeypatch.setattr(scanner, "media_identity", record_id)
    trash = _TempTrashBackend(tmp_path / "trash")
    with _live_server(state_dir, trash) as (server, app, port, headers):
        s, body = _post_op(port, headers, "footage.desk", {})
        assert s == 200, (s, body)
        reading = body["data"]["reading"]
        assert reading is not None and reading["state"] == "stopped", reading
        assert reading["canResume"] is True and reading["jobId"] == ready["jobId"], reading
        assert reading["read"] == part_count, (reading, part_count)

        js = r"""
import assert from 'node:assert/strict';
import path from 'node:path';
const [modPath, exePath, cfgJson] = process.argv.slice(1);
const cfg = JSON.parse(cfgJson);
const {chromium} = await import(modPath);
""" + _browser_helpers_js() + r"""
const browser = await chromium.launch({executablePath: exePath, headless: true});
try {
  const {page} = await openInbox(browser, {
    viewport: {width: 1440, height: 900},
    cookie: cfg.cookieD,
    origin: cfg.origin,
  });
  const d1 = await measureReadingBar(page, 'kill9-desktop');
  assert.equal(d1.text, `还没读完，先看已经读到的 ${cfg.partCount} 个`);
  assert.equal(d1.btnText, '接着读');
  // F44 #6: partial-scan thumbnails must render on demand (never 「这张读不出来」 while originals exist).
  await page.waitForFunction(() => {
    const imgs = [...document.querySelectorAll('.inbox-hub img')];
    return imgs.length > 0 && imgs.every(img => img.complete && img.naturalWidth > 0);
  }, {timeout: 15000});
  const brokenCount = await page.locator('.inbox-hub .snap-err, .inbox-hub .img-err, .inbox-hub .qimg-err, .inbox-hub .th-err').count();
  assert.equal(brokenCount, 0, 'partial scan with live originals must not show 这张读不出来');
  await page.screenshot({path: path.join(cfg.evidenceDir, 'kill9-desktop.png'), animations: 'disabled'});

  const {page: mPage} = await openInbox(browser, {
    viewport: {width: 390, height: 844},
    cookie: cfg.cookieM,
    origin: cfg.origin,
  });
  const m1 = await measureReadingBar(mPage, 'kill9-mobile');
  assert.equal(m1.text, d1.text);
  await mPage.screenshot({path: path.join(cfg.evidenceDir, 'kill9-mobile.png'), animations: 'disabled'});

  await resumeAndWaitComplete(page, '接着读', 'resume-and-wait');
  console.log(JSON.stringify({ok: true}));
} finally {
  await browser.close();
}
"""
        _run_node(node, js, {
            "module": module,
            "exe": exe,
            "origin": server.desk_sessions.origin,
            "cookieD": _issue_cookie_spec(server),
            "cookieM": _issue_cookie_spec(server),
            "partCount": part_count,
            "evidenceDir": str(EVIDENCE_DIR),
        })
        # F44 #6: verify cache file created on demand and original SHA unchanged.
        assert frame_320.is_file() and frame_320.read_bytes().startswith(b"\xff\xd8"), f"expected fresh frame at {frame_320}"
        for fname, exp_sha in orig_shas.items():
            assert file_sha256(raw_dir / fname) == exp_sha, f"original changed: {fname}"
        assert _disk_media_count(ready["scanId"]) == 16
        assert len(resumed_reads) == 16 - part_count, (len(resumed_reads), part_count, resumed_reads)

    # F44 #6: moving an uncached original away must yield 404 「这张读不出来」.
    missing_dir = tmp_path / "raw-missing"
    missing_dir.mkdir(parents=True, exist_ok=True)
    _make_photo_set(missing_dir, 6, date_str="2026:05:25", prefix="mv")
    ready_mv = _spawn_kill9_scan(media_root, missing_dir, state_dir, tmp_path / "ready_mv.json", tmp_path / "paused_mv.json", stop_at=4)
    mv_parts = staging_root() / f"{ready_mv['scanId']}.parts"
    mv_part = json.loads(sorted(mv_parts.glob("*.json"))[0].read_text(encoding="utf-8"))
    mv_row = next(r for r in mv_part["items"] if r.get("media_type") != "metadata")
    mv_frame_1280 = staging_root() / "frames" / f"{mv_row['sha256']}_1280.jpg"
    mv_frame_1280.unlink(missing_ok=True)
    moved_away = tmp_path / "moved-away.jpg"
    Path(mv_row["absolute_path"]).rename(moved_away)
    with _live_server(state_dir, _TempTrashBackend(tmp_path / "trash-mv")) as (srv_mv, _app_mv, port_mv, hdr_mv):
        status_mv, body_mv = cli._request(
            port_mv,
            f"/api/footage/frame/{ready_mv['scanId']}/{mv_row['assetId']}?w=1280",
            headers=hdr_mv,
        )
        assert status_mv == 404, (status_mv, body_mv)
        assert body_mv.get("error", {}).get("message") == "这张读不出来", body_mv


def test_reading_newer_partial_beats_older_complete(tmp_path, monkeypatch):
    """Complete folder A first, then kill -9 mid-scan of folder B: reopening without IDs shows folder B and '接着读'."""
    node, module, exe = _browser_env()
    media_root = tmp_path / "media"
    dir_a = tmp_path / "raw-complete-a"
    dir_b = tmp_path / "raw-partial-b"
    state_dir = tmp_path / "state"
    for d in (media_root, dir_a, dir_b, state_dir):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    _make_photo_set(dir_a, 3, date_str="2026:05:01", prefix="old")
    _make_photo_set(dir_b, 10, date_str="2026:05:20", prefix="new")

    # Step 1: completely scan folder A so A.json exists on disk.
    trash = _TempTrashBackend(tmp_path / "trash")
    with _live_server(state_dir, trash) as (server, app, port, headers):
        ref_a = studio_folders.pick_folder(app, str(dir_a))["folderRef"]
        plan_a = _run_scan(port, headers, ref_a)
        scan_a = plan_a["scanId"]
    assert _disk_media_count(scan_a) == 3

    # Ensure strictly newer mtime for folder B.
    time.sleep(0.05)

    # Step 2: start scanning folder B and kill -9 halfway.
    ready_b = _spawn_kill9_scan(media_root, dir_b, state_dir, tmp_path / "ready_b.json", tmp_path / "paused_b.json", stop_at=5)
    assert ready_b["scanId"] != scan_a
    from media_ops.scan_media_manifest import staging_root
    part_count_b = len(list((staging_root() / f"{ready_b['scanId']}.parts").glob("*.json")))
    assert part_count_b >= 4

    # Step 3: reopen without any scanId/jobId/planId -> must show folder B and '接着读'.
    with _live_server(state_dir, trash) as (server, app, port, headers):
        s, body = _post_op(port, headers, "footage.desk", {})
        assert s == 200, (s, body)
        desk = body["data"]
        assert desk["scanId"] == ready_b["scanId"], (desk["scanId"], scan_a, ready_b["scanId"])
        assert desk["reading"] is not None
        assert desk["reading"]["state"] == "stopped"
        assert desk["reading"]["canResume"] is True
        assert desk["reading"]["jobId"] == ready_b["jobId"]
        assert desk["reading"]["read"] == part_count_b

        js = r"""
import assert from 'node:assert/strict';
const [modPath, exePath, cfgJson] = process.argv.slice(1);
const cfg = JSON.parse(cfgJson);
const {chromium} = await import(modPath);
""" + _browser_helpers_js() + r"""
const browser = await chromium.launch({executablePath: exePath, headless: true});
try {
  const {page} = await openInbox(browser, {
    viewport: {width: 1440, height: 900},
    cookie: cfg.cookie,
    origin: cfg.origin,
  });
  const d1 = await measureReadingBar(page, 'newer-partial-desktop');
  assert.equal(d1.text, `还没读完，先看已经读到的 ${cfg.partCount} 个`);
  assert.equal(d1.btnText, '接着读');
  await resumeAndWaitComplete(page, '接着读', 'resume-and-wait');
  console.log(JSON.stringify({ok: true}));
} finally {
  await browser.close();
}
"""
        _run_node(node, js, {
            "module": module,
            "exe": exe,
            "origin": server.desk_sessions.origin,
            "cookie": _issue_cookie_spec(server),
            "partCount": part_count_b,
        })
        assert _disk_media_count(ready_b["scanId"]) == 10


def test_reading_disconnected_move_away_and_back(tmp_path, monkeypatch):
    """Move folder away mid-scan: shows '盘没插', clicking while missing stays in place with '还是没读到那块盘', moving back finishes."""
    node, module, exe = _browser_env()
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    media_root = tmp_path / "media"
    # Note: studio/settings/folders.py protects Path('/dev'), so we build under tmp_path instead of /dev/shm.
    raw_dir = tmp_path / "disk-vol"
    moved_dir = tmp_path / "disk-vol-unplugged"
    state_dir = tmp_path / "state"
    for d in (media_root, raw_dir, state_dir):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    _make_photo_set(raw_dir, 14, prefix="d")
    monkeypatch.setattr(studio_folders, "_choose_directory", lambda: raw_dir)

    moved_once = threading.Event()
    orig_id = scanner.media_identity
    read_count = 0

    def unplug_midway(path, source, **kwargs):
        nonlocal read_count
        read_count += 1
        result = orig_id(path, source, **kwargs)
        if read_count == 4 and not moved_once.is_set():
            moved_once.set()
            os.rename(raw_dir, moved_dir)
        return result

    monkeypatch.setattr(scanner, "media_identity", unplug_midway)
    trash = _TempTrashBackend(tmp_path / "trash")
    with _live_server(state_dir, trash) as (server, app, port, headers):
        def plug_back(_body):
            os.rename(moved_dir, raw_dir)
            return {"ok": True}

        def disk_state(_body):
            from studio.inbox_manifest import latest_scan_id
            sid = latest_scan_id()
            return {"scanId": sid, "diskCount": _disk_media_count(sid) if sid else 0}

        ctl_srv, _t, ctl_origin = _make_ctl_server({"plug_back": plug_back, "disk_state": disk_state})
        try:
            js = r"""
import assert from 'node:assert/strict';
import path from 'node:path';
const [modPath, exePath, cfgJson] = process.argv.slice(1);
const cfg = JSON.parse(cfgJson);
const {chromium} = await import(modPath);
const ctl = async (name) => (await fetch(`${cfg.ctl}/${name}`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'})).json();
""" + _browser_helpers_js() + r"""
const browser = await chromium.launch({executablePath: exePath, headless: true});
try {
  const {page} = await openInbox(browser, {
    viewport: {width: 1440, height: 900},
    cookie: cfg.cookieD,
    origin: cfg.origin,
  });
  await page.locator('[data-state-action="pick"], [data-import], button:has-text("选文件夹")').first().click();

  const d1 = await measureReadingBar(page, 'disconnected-desktop');
  const ds1 = await ctl('disk_state');
  assert.equal(d1.state, 'disconnected');
  assert.equal(d1.text, `盘没插，已经读到的 ${ds1.diskCount} 个还在`);
  assert.equal(d1.btnText, '插好了，接着读');
  await page.screenshot({path: path.join(cfg.evidenceDir, 'disconnected-desktop.png'), animations: 'disabled'});

  const {page: mPage} = await openInbox(browser, {
    viewport: {width: 390, height: 844},
    cookie: cfg.cookieM,
    origin: cfg.origin,
  });
  const m1 = await measureReadingBar(mPage, 'disconnected-mobile');
  assert.equal(m1.text, d1.text);
  await mPage.screenshot({path: path.join(cfg.evidenceDir, 'disconnected-mobile.png'), animations: 'disabled'});

  // Clicking while STILL unplugged stays in place and says '还是没读到那块盘'.
  await page.locator('.hub-readingbar button:has-text("插好了，接着读")').click();
  await page.waitForFunction(() => {
    const el = document.querySelector('.hub-readingbar [role=status]');
    return el && el.textContent.includes('还是没读到那块盘');
  }, {timeout: 10000});
  assert.equal(await page.locator('.inbox-hub .gate').isVisible(), true, 'hub gate must stay visible');

  // Plug folder back in and resume to completion.
  await ctl('plug_back');
  await resumeAndWaitComplete(page, '插好了，接着读', 'disconnected-resume');
  const ds2 = await ctl('disk_state');
  assert.equal(ds2.diskCount, 14);
  console.log(JSON.stringify({ok: true, before: ds1.diskCount, after: ds2.diskCount}));
} finally {
  await browser.close();
}
"""
            _run_node(node, js, {
                "module": module,
                "exe": exe,
                "origin": server.desk_sessions.origin,
                "cookieD": _issue_cookie_spec(server),
                "cookieM": _issue_cookie_spec(server),
                "ctl": ctl_origin,
                "evidenceDir": str(EVIDENCE_DIR),
            })
        finally:
            ctl_srv.shutdown()
            ctl_srv.server_close()


def test_reading_placeholders_and_download(tmp_path, monkeypatch):
    """5 real photos + 3 .icloud placeholders: shows '有 3 个还没下载到这台电脑', replaces with real files and resumes."""
    node, module, exe = _browser_env()
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    media_root = tmp_path / "media"
    raw_dir = tmp_path / "raw-icloud"
    state_dir = tmp_path / "state"
    for d in (media_root, raw_dir, state_dir):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    _make_photo_set(raw_dir, 5, prefix="real")
    placeholders = [raw_dir / f".dl_{i}.jpg.icloud" for i in range(3)]
    for ph in placeholders:
        write_text_atomic(ph, "icloud-placeholder")
    monkeypatch.setattr(studio_folders, "_choose_directory", lambda: raw_dir)

    trash = _TempTrashBackend(tmp_path / "trash")
    with _live_server(state_dir, trash) as (server, app, port, headers):
        def finish_downloads(_body):
            for idx, ph in enumerate(placeholders):
                ph.unlink()
                _make_jpeg(raw_dir / f"dl_{idx}.jpg", (20 + idx * 50, 140, 200), f"2026:05:11 10:0{idx}:00", seed=500 + idx)
            return {"ok": True}

        def disk_state(_body):
            from studio.inbox_manifest import latest_scan_id
            sid = latest_scan_id()
            doc = load_scan(sid) if sid else {}
            return {
                "scanId": sid,
                "diskCount": _disk_media_count(sid) if sid else 0,
                "placeholders": int((doc or {}).get("placeholders") or 0),
            }

        ctl_srv, _t, ctl_origin = _make_ctl_server({"finish_downloads": finish_downloads, "disk_state": disk_state})
        try:
            js = r"""
import assert from 'node:assert/strict';
import path from 'node:path';
const [modPath, exePath, cfgJson] = process.argv.slice(1);
const cfg = JSON.parse(cfgJson);
const {chromium} = await import(modPath);
const ctl = async (name) => (await fetch(`${cfg.ctl}/${name}`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'})).json();
""" + _browser_helpers_js() + r"""
const browser = await chromium.launch({executablePath: exePath, headless: true});
try {
  const {page} = await openInbox(browser, {
    viewport: {width: 1440, height: 900},
    cookie: cfg.cookieD,
    origin: cfg.origin,
  });
  await page.locator('[data-state-action="pick"], [data-import], button:has-text("选文件夹")').first().click();

  const d1 = await measureReadingBar(page, 'placeholders-desktop');
  assert.equal(d1.state, 'placeholders');
  assert.equal(d1.text, '有 3 个还没下载到这台电脑');
  assert.equal(d1.btnText, '下好了，再读一遍');
  await page.screenshot({path: path.join(cfg.evidenceDir, 'placeholders-desktop.png'), animations: 'disabled'});

  const {page: mPage} = await openInbox(browser, {
    viewport: {width: 390, height: 844},
    cookie: cfg.cookieM,
    origin: cfg.origin,
  });
  const m1 = await measureReadingBar(mPage, 'placeholders-mobile');
  assert.equal(m1.text, d1.text);
  await mPage.screenshot({path: path.join(cfg.evidenceDir, 'placeholders-mobile.png'), animations: 'disabled'});

  await ctl('finish_downloads');
  await resumeAndWaitComplete(page, '下好了，再读一遍', 'placeholders-resume');
  const ds2 = await ctl('disk_state');
  assert.equal(ds2.diskCount, 8);
  assert.equal(ds2.placeholders, 0);
  console.log(JSON.stringify({ok: true}));
} finally {
  await browser.close();
}
"""
            _run_node(node, js, {
                "module": module,
                "exe": exe,
                "origin": server.desk_sessions.origin,
                "cookieD": _issue_cookie_spec(server),
                "cookieM": _issue_cookie_spec(server),
                "ctl": ctl_origin,
                "evidenceDir": str(EVIDENCE_DIR),
            })
        finally:
            ctl_srv.shutdown()
            ctl_srv.server_close()


def test_reading_stopped_ai_look_archive_then_resume(tmp_path, monkeypatch):
    """While stopped: AI look, answer a question, archive 1 batch all succeed; resuming hides bar, keeps answer, doesn't duplicate archived items."""
    media_root = tmp_path / "media"
    raw_dir = tmp_path / "raw-partial-work"
    state_dir = tmp_path / "state"
    bin_dir = tmp_path / "fake-bin"
    responses_path = tmp_path / "codex-responses.json"
    for d in (media_root, raw_dir, state_dir):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    _install_fake_codex(bin_dir, responses_path, monkeypatch)

    # First 4 photos on 2026-05-01 (batch 1), 1 undated photo (ask), last 5 photos on 2026-05-03 (batch 2).
    _make_photo_set(raw_dir, 4, date_str="2026:05:01", prefix="a")
    _make_jpeg(raw_dir / "b_nodate.jpg", (90, 90, 190), None, seed=777)
    _make_photo_set(raw_dir, 5, date_str="2026:05:03", prefix="c")

    # Stop right after the 5th file.
    orig_id = scanner.media_identity
    stopped_flag = threading.Event()
    pause_gate = threading.Event()
    seen = []

    def stop_at_five(path, source, **kwargs):
        seen.append(path.name)
        if len(seen) == 6 and not pause_gate.is_set():
            stopped_flag.set()
            pause_gate.wait(10)
            if callable(kwargs.get("progress")):
                kwargs["progress"](5)
        return orig_id(path, source, **kwargs)

    monkeypatch.setattr(scanner, "media_identity", stop_at_five)
    trash = _TempTrashBackend(tmp_path / "trash")
    with _live_server(state_dir, trash) as (server, app, port, headers):
        ref = studio_folders.pick_folder(app, str(raw_dir))["folderRef"]
        s, start = _post_op(port, headers, "footage.add", {"folderRef": ref})
        assert s == 202, (s, start)
        job_id = start["data"]["jobId"]
        assert stopped_flag.wait(20)
        s_stop, _ = _post_op(port, headers, "footage.job", {"jobId": job_id, "action": "stop"})
        assert s_stop == 200
        pause_gate.set()
        _wait_stop = time.monotonic() + 20
        while time.monotonic() < _wait_stop:
            sj, bj = _post_op(port, headers, "footage.job", {"jobId": job_id, "action": "show"})
            if bj["data"]["state"] == "stopped":
                break
            time.sleep(0.05)

        s_desk, b_desk = _post_op(port, headers, "footage.desk", {})
        assert s_desk == 200, (s_desk, b_desk)
        desk = b_desk["data"]
        scan_id = desk["scanId"]
        assert desk["reading"]["state"] == "stopped"
        assert desk["reading"]["read"] == 5

        # Seed place on the 4 dated photos so they form an archivable album while b_nodate.jpg stays in questions.
        by_name = _write_codex_responses(scan_id, responses_path)
        manual_places = [
            {"assetId": aid, "event": "郊游", "place": "海边"}
            for fname, aid in by_name.items()
            if fname.startswith("a_")
        ]
        s_seed, b_seed = _post_op(port, headers, "footage.draft", {
            "scanId": scan_id,
            "manual": manual_places,
        })
        assert s_seed == 200, (s_seed, b_seed)

        # Run AI look on the 5 already-read items (428 approval flow).
        s_428, b_428 = _post_op(port, headers, "footage.draft", {"scanId": scan_id, "look": True})
        assert s_428 == 428, (s_428, b_428)
        ask_id = b_428["askId"]
        s_ok, b_ok = _post_op(port, headers, "asks.decide", {"askId": ask_id, "decision": "approve"})
        assert s_ok == 200, (s_ok, b_ok)
        decided_receipt = (b_ok.get("data") or {}).get("receipt") or {}
        look_job_id = decided_receipt.get("jobId") if isinstance(decided_receipt, dict) else None
        look_job = None
        if look_job_id:
            look_job = _wait_job(port, headers, look_job_id, timeout_s=60.0)
        else:
            s_job, b_job = _post_op(port, headers, "footage.draft", {
                "scanId": scan_id,
                "look": True,
                "quote": {"action": "approve", "askId": ask_id},
            })
            assert s_job == 200, (s_job, b_job)
            if "jobId" in b_job["data"]:
                look_job = _wait_job(port, headers, b_job["data"]["jobId"], timeout_s=60.0)
        if look_job is not None:
            assert look_job.get("state") == "done", json.dumps(look_job, ensure_ascii=False)

        s_d2, b_d2 = _post_op(port, headers, "footage.desk", {"scanId": scan_id})
        assert s_d2 == 200, (s_d2, b_d2)
        d2 = b_d2["data"]
        assert d2["reading"]["state"] == "stopped"
        diag = {
            "naming": d2.get("naming"),
            "counts": d2.get("counts"),
            "lanes": d2.get("lanes"),
            "recovery": d2.get("reviewRecovery"),
            "albums": len(d2.get("albums") or []),
            "cuts": len(d2.get("cutItems") or []),
            "questions": d2.get("questions"),
            "lookJob": look_job,
        }
        assert len(d2["questions"]) >= 1, json.dumps(diag, ensure_ascii=False)
        q = d2["questions"][0]
        q_id = q["id"]

        # Answer the question while stopped.
        s_ans, b_ans = _post_op(port, headers, "footage.desk.answer", {
            "scanId": scan_id,
            "planId": d2["planId"],
            "expectedRevision": d2["revision"],
            "action": "set",
            "answers": {q_id: "海边"},
        })
        assert s_ans == 200, (s_ans, b_ans)
        rev_after_ans = b_ans["data"]["revision"]

        # Keep only batch 1 (the 4 dated photos) checked so we archive ONE batch ("入库其中一批")
        # and leave b_nodate.jpg unarchived to verify its answer survives resume.
        assert len(d2["albums"]) >= 1, json.dumps(diag, ensure_ascii=False)
        alb = next(a for a in d2["albums"] if len(a["memberIds"]) == 4)
        cur_rev = rev_after_ans
        s_d3, b_d3 = _post_op(port, headers, "footage.desk", {"scanId": scan_id})
        assert s_d3 == 200, (s_d3, b_d3)
        for other in b_d3["data"]["albums"]:
            if other["id"] != alb["id"] and other.get("checked", True):
                s_un, b_un = _post_op(port, headers, "footage.desk.album", {
                    "scanId": scan_id,
                    "planId": b_d3["data"]["planId"],
                    "albumId": other["id"],
                    "checked": False,
                    "expectedRevision": cur_rev,
                })
                assert s_un == 200, (s_un, b_un)
                cur_rev = b_un["data"]["revision"]

        commit_res = _approve_and_run(port, headers, "footage.desk.commit", {
            "scanId": scan_id,
            "planId": d2["planId"],
            "expectedRevision": cur_rev,
            "action": "commit",
            "mode": "name",
            "key": "commit-partial-1",
        })
        assert commit_res["desk"]["counts"]["already"] == 4
        archived_media = [
            p for p in _archived_files(media_root)
            if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".mp4", ".mov"}
        ]
        archived_before = len(archived_media)
        assert archived_before == len(alb["memberIds"]) == 4

        # Resume reading the remaining 5 files.
        s_res, b_res = _post_op(port, headers, "footage.job", {"jobId": job_id, "action": "resume"})
        assert s_res == 200, (s_res, b_res)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            sj, bj = _post_op(port, headers, "footage.job", {"jobId": job_id, "action": "show"})
            if bj["data"]["state"] == "done":
                break
            time.sleep(0.05)

        s_final, b_final = _post_op(port, headers, "footage.desk", {"scanId": scan_id})
        assert s_final == 200, (s_final, b_final)
        final_desk = b_final["data"]
        assert final_desk["reading"] is None
        assert final_desk["counts"]["already"] == archived_before
        assert final_desk["counts"]["total"] + final_desk["counts"]["already"] == 10
        kept_q = [item for item in final_desk["questions"] if item["id"] == q_id]
        assert kept_q and kept_q[0]["answer"] == "海边", final_desk["questions"]


def test_reading_corrupt_job_record_logs_and_disables_resume(tmp_path, monkeypatch, caplog):
    """Corrupt desk-jobs record: logs warning, still returns reading (not null!), canResume=False, UI shows '重新选文件夹'."""
    node, module, exe = _browser_env()
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    media_root = tmp_path / "media"
    raw_dir = tmp_path / "raw-corrupt"
    state_dir = tmp_path / "state"
    for d in (media_root, raw_dir, state_dir):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    _make_photo_set(raw_dir, 8, prefix="u")

    orig_id = scanner.media_identity
    pause_gate = threading.Event()
    reached = threading.Event()
    seen = []

    def stop_at_three(path, source, **kwargs):
        seen.append(path.name)
        if len(seen) == 4 and not pause_gate.is_set():
            reached.set()
            pause_gate.wait(10)
            if callable(kwargs.get("progress")):
                kwargs["progress"](5)
        return orig_id(path, source, **kwargs)

    monkeypatch.setattr(scanner, "media_identity", stop_at_three)
    trash = _TempTrashBackend(tmp_path / "trash")
    with _live_server(state_dir, trash) as (server, app, port, headers):
        ref = studio_folders.pick_folder(app, str(raw_dir))["folderRef"]
        s, start = _post_op(port, headers, "footage.add", {"folderRef": ref})
        assert s == 202
        job_id = start["data"]["jobId"]
        assert reached.wait(20)
        _post_op(port, headers, "footage.job", {"jobId": job_id, "action": "stop"})
        pause_gate.set()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            _, bj = _post_op(port, headers, "footage.job", {"jobId": job_id, "action": "show"})
            if bj["data"]["state"] == "stopped":
                break
            time.sleep(0.05)

        job_file = state_dir / "desk-jobs" / f"{job_id}.json"
        write_text_atomic(job_file, "{corrupt json")

        with caplog.at_level(logging.WARNING):
            s_desk, b_desk = _post_op(port, headers, "footage.desk", {})
        assert s_desk == 200, (s_desk, b_desk)
        reading = b_desk["data"]["reading"]
        assert reading is not None, "must NEVER claim complete when job record is corrupt"
        assert reading["state"] == "stopped"
        assert reading["canResume"] is False
        assert reading["jobId"] is None
        assert reading["read"] == 3
        assert any(rec.levelno >= logging.WARNING for rec in caplog.records), "must log corrupt job record"

        js = r"""
import assert from 'node:assert/strict';
import path from 'node:path';
const [modPath, exePath, cfgJson] = process.argv.slice(1);
const cfg = JSON.parse(cfgJson);
const {chromium} = await import(modPath);
""" + _browser_helpers_js() + r"""
const browser = await chromium.launch({executablePath: exePath, headless: true});
try {
  const {page} = await openInbox(browser, {
    viewport: {width: 1440, height: 900},
    cookie: cfg.cookieD,
    origin: cfg.origin,
  });
  const d1 = await measureReadingBar(page, 'unresumable-desktop');
  assert.equal(d1.text, '还没读完，先看已经读到的 3 个');
  assert.equal(d1.btnText, '重新选文件夹');
  await page.screenshot({path: path.join(cfg.evidenceDir, 'unresumable-desktop.png'), animations: 'disabled'});

  const {page: mPage} = await openInbox(browser, {
    viewport: {width: 390, height: 844},
    cookie: cfg.cookieM,
    origin: cfg.origin,
  });
  const m1 = await measureReadingBar(mPage, 'unresumable-mobile');
  assert.equal(m1.text, d1.text);
  assert.equal(m1.btnText, '重新选文件夹');
  await mPage.screenshot({path: path.join(cfg.evidenceDir, 'unresumable-mobile.png'), animations: 'disabled'});
  console.log(JSON.stringify({ok: true}));
} finally {
  await browser.close();
}
"""
        _run_node(node, js, {
            "module": module,
            "exe": exe,
            "origin": server.desk_sessions.origin,
            "cookieD": _issue_cookie_spec(server),
            "cookieM": _issue_cookie_spec(server),
            "evidenceDir": str(EVIDENCE_DIR),
        })

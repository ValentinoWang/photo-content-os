"""L10 tests: sliding 24h browser session, expired UI state, reopen, recovery, folder_denied."""
from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

import pytest

from scripts import launch_studio
from scripts.atomic_write import atomic_write_bytes
from studio.desk import sessions as sessions_mod
from studio.desk.sessions import DeskError, issue_session
from studio.server import serve

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "studio" / "static"


def test_browser_session_slides_on_use_and_expires_after_idle(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(sessions_mod, "monotonic", lambda: clock[0])

    desk = issue_session(tmp_path, "http://127.0.0.1:8765/")
    cookie = desk.exchange(urlsplit(desk.link).fragment).split(";")[0]
    headers = {"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765", "Cookie": cookie}

    # Slide forward 23h, touch, slide another 23h (46h total) -> still valid.
    clock[0] += 23 * 3600
    actor = desk.browser(headers)
    clock[0] += 23 * 3600
    assert desk.browser(headers) is actor
    desk.require_browser(actor)

    # Idle for a full 24h -> expired with 403 browser_required.
    clock[0] += 24 * 3600
    with pytest.raises(DeskError) as caught:
        desk.browser(headers)
    assert (caught.value.status, caught.value.code) == (403, "browser_required")
    with pytest.raises(DeskError) as caught_actor:
        desk.require_browser(actor)
    assert (caught_actor.value.status, caught_actor.value.code) == (403, "browser_required")

    # Max 4 in-memory grants, nothing written to disk, origin/host still enforced.
    cookies, opened = [], []
    for _ in range(5):
        clock[0] += 2
        desk.open_browser(opened.append)
        cookies.append(desk.exchange(urlsplit(opened[-1]).fragment).split(";")[0])
    assert len(desk._grants) == 4
    with pytest.raises(DeskError):
        desk.browser({**headers, "Cookie": cookies[0]})
    latest = {**headers, "Cookie": cookies[-1]}
    assert desk.browser(latest) is not None
    with pytest.raises(DeskError):
        desk.browser({**latest, "Origin": "http://127.0.0.1:9999"})
    with pytest.raises(DeskError):
        desk.browser({**latest, "Host": "localhost:8765"})
    assert list(tmp_path.rglob("*")) == []


def test_single_reopen_endpoint_helper():
    hits = []
    for path in sorted(STATIC.rglob("*.js")):
        text = path.read_text(encoding="utf-8")
        if "/_studio/open" in text:
            hits.append(str(path.relative_to(ROOT)))
    assert hits == ["studio/static/ui/approval.js"]


def test_session_expiry_browser_real_studio(tmp_path, monkeypatch):
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    opened_links: list[str] = []
    open_behavior = {"fail": False}

    def fake_open_local(link: str) -> None:
        opened_links.append(link)
        if open_behavior["fail"]:
            raise RuntimeError("模拟打不开浏览器")

    monkeypatch.setattr(launch_studio, "_open_local", fake_open_local)

    holder: dict[str, object] = {}

    def on_ready(url: str) -> None:
        holder["url"] = url.rstrip("/")
        holder["sessions"] = issue_session(tmp_path, url)

    server = serve(state_dir=tmp_path, host="127.0.0.1", port=0, on_ready=on_ready, prepare_caches=False)
    sessions = holder["sessions"]
    origin = str(holder["url"])
    server.desk_sessions = sessions
    server.RequestHandlerClass = launch_studio._session_handler(server.RequestHandlerClass, sessions)

    # Control endpoint in the same test server to toggle open failure / clear grants.
    base_cls = server.RequestHandlerClass

    class TestHandler(base_cls):
        def do_POST(self):  # noqa: N802
            if self.path == "/__test__/control":
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                action = body.get("action")
                if action == "fail_open":
                    open_behavior["fail"] = bool(body.get("value"))
                    result = {"ok": True}
                elif action == "expire_all":
                    with sessions._lock:
                        sessions._grants.clear()
                        sessions._last_open = None
                    result = {"ok": True}
                elif action == "reset_open":
                    opened_links.clear()
                    open_behavior["fail"] = False
                    with sessions._lock:
                        sessions._last_open = None
                    result = {"ok": True}
                elif action == "state":
                    result = {"ok": True, "openedCount": len(opened_links), "lastLink": opened_links[-1] if opened_links else ""}
                elif action == "fresh_link":
                    with sessions._lock:
                        sessions._last_open = None
                    result = {"ok": True, "link": origin + "/_studio/session#" + sessions._issue()}
                else:
                    result = {"ok": False}
                raw = json.dumps(result).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            return super().do_POST()

    server.RequestHandlerClass = TestHandler
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()

    try:
        node, module = _resolve_node_and_playwright()
        result = subprocess.run(
            [node, "--input-type=module", "-", module, _resolve_browser_executable() or "", origin],
            input=BROWSER,
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=120,
        )
        assert result.returncode == 0, (result.stdout + "\n" + result.stderr)[-3000:]
        out = Path.home() / ".photo-content-os/evidence/pdesk-solid-l10"
        out.mkdir(parents=True, exist_ok=True)
        for line in result.stdout.splitlines():
            if line.startswith("PNG "):
                _, name, png = line.split(" ", 2)
                atomic_write_bytes(out / f"{name}.png", base64.b64decode(png))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


BROWSER = r"""
import assert from 'node:assert/strict';
const [module, executable, origin] = process.argv.slice(2);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});

const control = async (payload) => {
  const res = await fetch(origin + '/__test__/control', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload),
  });
  return res.json();
};

try {
  const context = await browser.newContext({reducedMotion: 'reduce'});
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', e => { console.error('PAGEERROR:', e.message); errors.push(e.message); });
  page.setDefaultTimeout(10000);

  const capture = async name => {
    const {width} = page.viewportSize();
    const noOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
    assert.equal(noOverflow, true, `horizontal overflow at ${width} ${name}`);
    const png = await page.screenshot({fullPage: true});
    console.log('PNG', `${width}-${name}`, png.toString('base64'));
  };

  // ② No session cookie: all 6 pages show expired block + bottom-left card, no blank/one-line page, no duplicate toast.
  await page.setViewportSize({width: 1440, height: 900});
  for (const view of ['home', 'inbox', 'projects', 'library', 'music', 'settings']) {
    await page.goto(`${origin}/?no_session=${view}#view=${view}`);
    const block = page.locator('#desk-status [data-design-state="expired"]');
    await block.waitFor({state: 'visible'});
    const blockText = (await block.innerText()).trim();
    assert(blockText.includes('这一页放太久了'), `${view}: missing expired title, got: ${blockText}`);
    assert(blockText.includes('重新打开就能接着用，填过的都还在'), `${view}: missing expired detail, got: ${blockText}`);
    assert(blockText.includes('重新打开'), `${view}: missing reopen button, got: ${blockText}`);
    assert.equal(await block.locator('svg.ic').count(), 1, `${view}: expected lock icon`);
    const acctText = (await page.locator('.acct').innerText()).trim();
    assert(acctText.includes('这一页放太久了'), `${view}: bottom-left card missing expired copy: ${acctText}`);
    assert(acctText.includes('重新打开'), `${view}: bottom-left card missing reopen label: ${acctText}`);
    const toastShown = await page.locator('#toast.show').evaluateAll(els => els.map(e => e.textContent).filter(t => t.includes('这一页放太久了')));
    assert.deepEqual(toastShown, [], `${view}: duplicate bottom-right toast must not appear`);
    const noOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
    assert.equal(noOverflow, true, `${view}: horizontal overflow at 1440`);
  }

  // Screenshots at 1440 (expired + clicked) and 390 (expired + clicked)
  await control({action: 'reset_open'});
  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(`${origin}/?shot=1440#view=home`);
  await page.locator('#desk-status [data-design-state="expired"]').waitFor({state: 'visible'});
  await capture('expired');
  await page.locator('#desk-status [data-state-action="reopen"]').click();
  await page.locator('#desk-status [data-state-action="continue"]').waitFor({state: 'visible'});
  const openedText = await page.locator('#desk-status [data-design-state="expired"]').innerText();
  assert(openedText.includes('已经在新标签页打开，这一页也能接着用'), `unexpected opened copy: ${openedText}`);
  assert(openedText.includes('接着用'), `unexpected opened button: ${openedText}`);
  await capture('opened');
  const openState = await control({action: 'state'});
  assert.equal(openState.openedCount, 1, 'reopen click must send one POST /_studio/open');
  assert(openState.lastLink.includes('/_studio/session#'), 'reopen must generate session link');

  await control({action: 'reset_open'});
  await page.setViewportSize({width: 390, height: 844});
  await page.goto(`${origin}/?shot=390#view=home`);
  await page.locator('#desk-status [data-design-state="expired"]').waitFor({state: 'visible'});
  await capture('expired');
  await page.locator('#desk-status [data-state-action="reopen"]').click();
  await page.locator('#desk-status [data-state-action="continue"]').waitFor({state: 'visible'});
  await capture('opened');

  // Failed open path
  await control({action: 'reset_open'});
  await control({action: 'fail_open', value: true});
  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(`${origin}/?shot=fail#view=home`);
  await page.locator('#desk-status [data-design-state="expired"]').waitFor({state: 'visible'});
  await page.locator('#desk-status [data-state-action="reopen"]').click();
  await page.waitForFunction(() => document.querySelector('#desk-status')?.innerText.includes('没能打开'));
  const failText = await page.locator('#desk-status [data-design-state="expired"]').innerText();
  assert(failText.includes('请从电脑上的制作台图标重新进'), `unexpected fail detail: ${failText}`);
  assert(failText.includes('再试一次'), `unexpected fail button: ${failText}`);
  await control({action: 'reset_open'});

  // ③a Cold-start cross-tab recovery on #view=home (real server 403 -> real POST /_studio/open -> real /_studio/session cookie -> auto resume).
  await control({action: 'reset_open'});
  await page.goto(`${origin}/?recover=home#view=home`);
  await page.locator('#desk-status [data-design-state="expired"]').waitFor({state: 'visible'});
  await page.locator('#desk-status [data-state-action="reopen"]').click();
  await page.locator('#desk-status [data-state-action="continue"]').waitFor({state: 'visible'});
  const coldOpenState = await control({action: 'state'});
  assert.equal(coldOpenState.openedCount, 1);

  // Still expired when tab regains focus: keep button, no toast.
  await page.evaluate(() => { window.dispatchEvent(new Event('focus')); });
  await page.waitForTimeout(200);
  assert.equal(await page.locator('#desk-status [data-state-action="continue"]').isVisible(), true);
  assert.equal(await page.locator('#toast.show').count(), 0);

  const tab2 = await context.newPage();
  await tab2.goto(coldOpenState.lastLink);
  await tab2.waitForFunction(() => document.querySelector('#desk-status')?.innerText.trim() === '');
  await page.bringToFront();
  await page.evaluate(() => {
    document.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new Event('focus'));
  });
  await page.locator('#desk-status [data-design-state="expired"]').waitFor({state: 'detached'});
  await page.locator('#desk-page').waitFor({state: 'visible'});

  // ③b In-place input preservation on #view=library when session expires mid-session.
  await page.goto(`${origin}/#view=library`);
  const searchInput = page.locator('#desk-page input[type="search"], #desk-page input').first();
  await searchInput.waitFor({state: 'visible'});
  await searchInput.fill('保留这段文字');
  assert.equal(await searchInput.inputValue(), '保留这段文字');

  await control({action: 'reset_open'});
  await control({action: 'expire_all'});
  await page.route('**/api/desk/run/assets.list', r => r.fulfill({status: 403, json: {ok: false, error: {code: 'browser_required'}}}));
  await searchInput.press('Enter');
  await page.locator('#desk-status [data-design-state="expired"]').waitFor({state: 'visible'});
  assert.equal(await page.locator('#desk-page').isVisible(), false, 'old page hidden during expiry');
  await page.locator('#desk-status [data-state-action="reopen"]').click();
  await page.locator('#desk-status [data-state-action="continue"]').waitFor({state: 'visible'});
  const secondState = await control({action: 'state'});
  assert.equal(secondState.openedCount, 1);

  await page.unroute('**/api/desk/run/assets.list');
  await tab2.goto(secondState.lastLink);
  await tab2.waitForFunction(() => document.querySelector('#desk-status')?.innerText.trim() === '');
  await page.bringToFront();
  await page.evaluate(() => {
    document.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new Event('focus'));
  });
  await page.locator('#desk-status [data-design-state="expired"]').waitFor({state: 'detached'});
  await page.locator('#desk-page').waitFor({state: 'visible'});
  assert.equal(await page.locator('#desk-page input[type="search"], #desk-page input').first().inputValue(), '保留这段文字');
  await tab2.close();

  // ④ folder_denied remains state='denied' with original copy & button.
  await page.route('**/api/desk/run/status', r => r.fulfill({status: 403, json: {ok: false, error: {code: 'folder_denied', message: '没有读取文件夹的权限'}}}));
  await page.goto(`${origin}/?folder_denied=1#view=home`);
  const deniedBlock = page.locator('[data-design-state="denied"]');
  await deniedBlock.waitFor({state: 'visible'});
  const deniedText = await deniedBlock.innerText();
  assert(deniedText.includes('请先在这台电脑上允许访问'), `folder_denied copy changed: ${deniedText}`);
  assert(deniedText.includes('设置与诊断'), `folder_denied button changed: ${deniedText}`);
  await page.unroute('**/api/desk/run/status');

  // ⑤ outside_allowed maps to state='error' with server message in told (never 'denied' or 'expired').
  await page.route('**/api/desk/run/status', r => r.fulfill({
    status: 403,
    json: {ok: false, error: {code: 'outside_allowed', message: '不能打开素材目录外面的文件'}},
  }));
  const outsideResult = await page.evaluate(async () => {
    const desk = await import('/ui/desk.js');
    try {
      await desk.request('/api/desk/run/status', {method: 'POST', body: {}, skipApproval: true});
      return {ok: true};
    } catch (err) {
      return {ok: false, state: err.state, status: err.status, code: err.code, told: err.told};
    }
  });
  assert.deepEqual(outsideResult, {
    ok: false,
    state: 'error',
    status: 403,
    code: 'outside_allowed',
    told: '不能打开素材目录外面的文件',
  });
  await page.goto(`${origin}/?outside_allowed=1#view=home`);
  const outsideBlock = page.locator('[data-design-state="error"]');
  await outsideBlock.waitFor({state: 'visible'});
  const outsideText = await outsideBlock.innerText();
  assert(outsideText.includes('不能打开素材目录外面的文件'), `outside_allowed missing server message: ${outsideText}`);
  assert(!outsideText.includes('请先在这台电脑上允许访问'), `outside_allowed showed denied copy: ${outsideText}`);
  assert(!outsideText.includes('这一页放太久了'), `outside_allowed showed expired copy: ${outsideText}`);
  assert.equal(await page.locator('[data-design-state="denied"]').count(), 0);
  assert.equal(await page.locator('[data-design-state="expired"]').count(), 0);
  await page.unroute('**/api/desk/run/status');

  assert.deepEqual(errors, [], `unexpected page errors: ${errors.join('; ')}`);
} finally {
  await browser.close();
}
"""


def test_library_unreadable_index_shows_folder_denied_real_studio(tmp_path, monkeypatch):
    """Real Studio + real Chromium: unreadable library index shows folder_denied (not expired)."""
    import os
    import stat
    from intake import asset_library_index
    from scripts.atomic_write import write_json_atomic
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    state_dir = tmp_path / "state"
    index_path = state_dir / "library" / "asset-library-index.json"
    write_json_atomic(index_path, asset_library_index.empty_index())
    os.chmod(index_path, 0o000)

    # Non-root OS enforces chmod(0o000) directly; if tests run as root, honor the real mode bits.
    kernel_enforces = False
    try:
        with index_path.open("rb"):
            kernel_enforces = False
    except PermissionError:
        kernel_enforces = True

    if not kernel_enforces:
        orig_read = asset_library_index._read

        def _honor_mode_read(path: Path):
            try:
                mode = stat.S_IMODE(Path(path).stat().st_mode)
            except FileNotFoundError:
                return orig_read(path)
            if (mode & 0o444) == 0:
                try:
                    raise PermissionError(f"Permission denied: {path}")
                except PermissionError as exc:
                    raise asset_library_index.AssetIndexError(
                        "unreadable index", message="无法读取素材索引，请检查访问权限。"
                    ) from exc
            return orig_read(path)

        monkeypatch.setattr(asset_library_index, "_read", _honor_mode_read)

    holder: dict[str, object] = {}

    def on_ready(url: str) -> None:
        holder["url"] = url.rstrip("/")
        holder["sessions"] = issue_session(tmp_path / "sessions", url)

    server = serve(
        state_dir=state_dir,
        asset_index_path=index_path,
        host="127.0.0.1",
        port=0,
        on_ready=on_ready,
        prepare_caches=False,
    )
    sessions = holder["sessions"]
    origin = str(holder["url"])
    session_link = sessions.link
    server.desk_sessions = sessions
    server.RequestHandlerClass = launch_studio._session_handler(server.RequestHandlerClass, sessions)

    base_cls = server.RequestHandlerClass

    class ModeHandler(base_cls):
        def do_POST(self):  # noqa: N802
            if self.path == "/__test__/restore-index-perm":
                os.chmod(index_path, 0o600)
                raw = json.dumps({"ok": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            return super().do_POST()

    server.RequestHandlerClass = ModeHandler
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()

    try:
        node, module = _resolve_node_and_playwright()
        result = subprocess.run(
            [node, "--input-type=module", "-", module, _resolve_browser_executable() or "", origin, session_link],
            input=LIBRARY_FOLDER_DENIED_BROWSER,
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=120,
        )
        assert result.returncode == 0, (result.stdout + "\n" + result.stderr)[-3000:]
        out = Path.home() / ".photo-content-os/evidence/pdesk-l34b"
        out.mkdir(parents=True, exist_ok=True)
        written = []
        for line in result.stdout.splitlines():
            if line.startswith("PNG "):
                _, name, png = line.split(" ", 2)
                dest = out / f"{name}.png"
                atomic_write_bytes(dest, base64.b64decode(png))
                written.append(dest.name)
        assert set(written) == {"1594-library-folder-denied.png", "390-library-folder-denied.png"}
    finally:
        try:
            os.chmod(index_path, 0o600)
        except OSError:
            pass
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


LIBRARY_FOLDER_DENIED_BROWSER = r"""
import assert from 'node:assert/strict';
const [module, executable, origin, sessionLink] = process.argv.slice(2);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});

try {
  const context = await browser.newContext({reducedMotion: 'reduce'});
  const page = await context.newPage();
  const errors = [];
  const assetListResponses = [];
  page.on('pageerror', e => { console.error('PAGEERROR:', e.message); errors.push(e.message); });
  page.on('response', async res => {
    if (res.url().includes('/api/desk/run/assets.list')) {
      try {
        assetListResponses.push({status: res.status(), body: await res.json()});
      } catch {
        assetListResponses.push({status: res.status(), body: null});
      }
    }
  });
  page.setDefaultTimeout(10000);

  // Establish a real browser session cookie first so 403 is purely from unreadable index.
  await page.setViewportSize({width: 1594, height: 884});
  await page.goto(sessionLink);
  await page.waitForFunction(() => !document.querySelector('#desk-status [data-design-state="expired"]'));

  const checkAndCapture = async (width, height, name) => {
    assetListResponses.length = 0;
    await page.setViewportSize({width, height});
    await page.goto(`${origin}/?lib_denied=${width}#view=library`);
    const deniedBlock = page.locator('#desk-page [data-design-state="denied"]');
    await deniedBlock.waitFor({state: 'visible'});
    const deniedText = (await deniedBlock.innerText()).trim();
    assert(deniedText.includes('素材库所在的文件夹不让读'), `${width}: expected folder_denied copy, got: ${deniedText}`);
    assert(!deniedText.includes('这一页放太久了') && !deniedText.includes('这一页过期了'), `${width}: must not show expired copy: ${deniedText}`);
    assert.equal(await page.locator('[data-design-state="expired"]').count(), 0, `${width}: expired block must not appear`);
    const resp = assetListResponses.find(r => r.status === 403);
    assert(resp && resp.body?.error?.code === 'folder_denied', `${width}: expected 403 folder_denied from assets.list, got: ${JSON.stringify(assetListResponses)}`);
    const noOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
    assert.equal(noOverflow, true, `horizontal overflow at ${width}`);
    const png = await page.screenshot({fullPage: true});
    console.log('PNG', `${width}-${name}`, png.toString('base64'));
  };

  await checkAndCapture(1594, 884, 'library-folder-denied');
  await checkAndCapture(390, 844, 'library-folder-denied');

  // Restore permission and reload: library recovers from folder_denied to empty state cleanly.
  await fetch(`${origin}/__test__/restore-index-perm`, {method: 'POST'});
  await page.setViewportSize({width: 1594, height: 884});
  await page.goto(`${origin}/?lib_recovered=1#view=library`);
  await page.locator('#desk-page [data-design-state="empty"]').waitFor({state: 'visible'});
  assert.equal(await page.locator('#desk-page [data-design-state="denied"]').count(), 0);

  assert.deepEqual(errors, [], `unexpected page errors: ${errors.join('; ')}`);
} finally {
  await browser.close();
}
"""

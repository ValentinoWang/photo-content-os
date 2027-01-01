"""H09 UI tests for settings-places.js and library-where.js with real shell and real desk.js request."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from _support import SHORT_TAPS_JS
from scripts.atomic_write import write_bytes_atomic, write_json_atomic
from scripts.intake import archive_batch, asset_library_index, take_assets

ROOT = Path(__file__).resolve().parents[1]
PLACES_JS = ROOT / 'studio/static/pages/settings-places.js'
WHERE_JS = ROOT / 'studio/static/pages/library-where.js'
SETTINGS_JS = ROOT / 'studio/static/pages/settings.js'


def test_h09_static_hygiene_and_no_css_collisions():
    old_classes: set[str] = set()
    for name in ('review.css', 'review-cut.css', 'workflow.css', 'direct.css', 'styles.css'):
        text = (ROOT / 'studio/static' / name).read_text(encoding='utf-8')
        old_classes.update(re.findall(r'\.([a-zA-Z_][a-zA-Z0-9_-]*)', text))

    for js_path in (PLACES_JS, WHERE_JS):
        text = js_path.read_text(encoding='utf-8')
        assert 'export function mount(' in text
        assert '插上以后点『再核对』' not in text, f'misleading verify copy in {js_path.name}'
        assert '重新确认' not in text, f'dead confirm copy in {js_path.name}'
        m = re.search(r'const CSS = `(.*?)`;', text, re.S)
        assert m, f'missing CSS in {js_path.name}'
        css = m.group(1)
        assert not re.search(r'#[0-9a-fA-F]{3,8}\b', css), f'hex color in {js_path.name}'
        assert not re.search(r'\brgba?\(', css), f'rgb color in {js_path.name}'
        assert not re.search(r'font-size:\s*\d', css), f'hardcoded font-size in {js_path.name}'
        without_hover = re.sub(r'@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}', '', css)
        assert ':hover' not in without_hover, f':hover outside media hover in {js_path.name}'
        mine = set(re.findall(r'\.([a-zA-Z_][a-zA-Z0-9_-]*)', css))
        overlap = sorted((mine & old_classes) - {'btn', 'desk-set'})
        assert not overlap, f'CSS class collision in {js_path.name}: {overlap}'

    assert '已登记 ${locations.length} 个位置' not in SETTINGS_JS.read_text(encoding='utf-8')
    assert '系统不让读外接盘' in WHERE_JS.read_text(encoding='utf-8')


def test_h09_browser_states_and_real_shell_captures():
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    node, module = _resolve_node_and_playwright()
    result = subprocess.run(
        [node, '--input-type=module', '-', module, _resolve_browser_executable() or ''],
        input=BROWSER,
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=120,
    )
    assert result.returncode == 0, f'STDOUT:\n{result.stdout[-1500:]}\nSTDERR:\n{result.stderr[-2500:]}'

    out = Path.home() / '.photo-content-os/evidence/pdesk-h09'
    out.mkdir(parents=True, exist_ok=True)
    saved = []
    report = None
    for line in result.stdout.splitlines():
        if line.startswith('PNG '):
            _, name, png = line.split(' ', 2)
            write_bytes_atomic(out / f'{name}.png', base64.b64decode(png))
            saved.append(name)
        elif line.startswith('REPORT '):
            report = json.loads(line[7:])

    assert report is not None, 'missing REPORT line'
    assert report['errors'] == [], report['errors']
    assert report['unexpected404'] == [], report['unexpected404']
    assert report['tyBodySize'], 'missing --ty-body-size'
    expected = {
        'set-places-pc',
        'set-places-m',
        'set-places-card-pc',
        'set-places-unplugged-pc',
        'set-places-issues-pc',
        'set-places-empty-pc',
        'set-places-error-pc',
        'set-places-offline-pc',
        'library-where-pc',
        'library-where-m',
        'library-where-empty-pc',
        'library-where-error-pc',
        'library-where-denied-pc',
        'library-where-offline-pc',
    }
    assert expected.issubset(set(saved)), f'missing shots: {expected - set(saved)}'


def test_h09_real_server_end_to_end():
    """Real StudioApplication + real HTTP + browser registration, counts, corrupt detection, unplug, archive & take."""
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
    from studio.desk.sessions import issue_session
    from studio.project_store import ProjectStore
    from studio.server import StudioApplication

    with tempfile.TemporaryDirectory(prefix='h09-real-') as tmp:
        root = Path(tmp).resolve()
        state_dir = root / 'state'
        local_root = root / 'media'
        ext_root = root / 'ext-disk' / 'archive'
        ext_gone = root / 'ext-disk-unplugged'
        work_dir = local_root / 'work-alpha'
        for d in (state_dir, local_root, local_root / 'archive', ext_root, work_dir):
            d.mkdir(parents=True, exist_ok=True)

        # Build 12 synthetic assets: 9 on both local + ext, 3 on local only.
        idx = asset_library_index.empty_index()
        disk_ext_count = 0
        disk_local_only = 0
        asset_bytes: dict[str, bytes] = {}
        for i in range(12):
            data = f'synthetic-media-payload-{i:02d}'.encode('utf-8') * 16
            digest = hashlib.sha256(data).hexdigest()
            rel = f'archive/clip_{i:02d}.mov'
            (local_root / rel).write_bytes(data)
            locs = [{'path': rel, 'locationId': 'local', 'verified': True, 'sha256': digest, 'kind': 'original'}]
            if i < 9:
                (ext_root / rel).parent.mkdir(parents=True, exist_ok=True)
                (ext_root / rel).write_bytes(data)
                disk_ext_count += 1
            else:
                disk_local_only += 1
            asset_bytes[f'clip_{i:02d}.mov'] = data
            aid = f'asset_{i:02d}'
            idx, _ = asset_library_index.upsert_asset(idx, {
                'asset_id': aid,
                'title': f'clip_{i:02d}.mov',
                'category': 'video',
                'public_status': 'internal',
                'card_path': f'cards/{aid}.asset.md',
                'icloud_copy': None,
                'source_project': None,
                'source': 'batch:e2e',
                'source_relative_path': rel,
                'source_sha256': digest,
                'source_size': len(data),
                'notes': '',
                'tags': [],
                'uses': [],
                'cuts': [],
                'locations': locs,
            })
        assert disk_ext_count == 9 and disk_local_only == 3

        def probe(p: Path):
            try:
                rp = p.resolve()
            except OSError:
                return None
            if not rp.exists():
                return None
            if rp == local_root.resolve() or local_root.resolve() in rp.parents:
                return {'volumeId': 'uuid:LOCAL-E2E-0001', 'availableBytes': 188 * 1024**3}
            if rp == ext_root.resolve() or ext_root.resolve() in rp.parents:
                return {'volumeId': 'uuid:EXT-E2E-0001', 'availableBytes': 510 * 1024**3}
            return None

        with mock.patch.dict(os.environ, {'LOCAL_MEDIA_ROOT': str(local_root)}):
            from scripts.intake import archive_replica

            store = ProjectStore(state_dir)
            project = store.create_project(title='实测成片', local_workspace=str(work_dir))
            app = StudioApplication(store)
            archive_replica.stop_replicas(app)
            app.media_root = local_root
            app.archive_volume_probe = probe

            server = ThreadingHTTPServer(('127.0.0.1', 0), app.handler())
            port = server.server_address[1]
            base = f'http://127.0.0.1:{port}'
            app.video_workflow.origin = base
            app.server = server
            server.desk_sessions = issue_session(state_dir, base + '/')
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split('#')[1]).split(';')[0]
                cookie_name, cookie_value = cookie_pair.split('=', 1)
                node, module = _resolve_node_and_playwright()
                cfg = {
                    'base': base,
                    'csrf': app.csrf_token,
                    'cookieName': cookie_name,
                    'cookieValue': cookie_value,
                    'module': module,
                    'executable': _resolve_browser_executable() or '',
                }

                # Only the native OS folder chooser is stubbed to return our temp directory.
                with mock.patch('studio.settings.folders._choose_directory', return_value=ext_root):
                    # Step 1: Register location through the real UI page!
                    proc1 = subprocess.run(
                        [node, '--input-type=module', '-', json.dumps({**cfg, 'phase': 'register'})],
                        input=E2E_BROWSER,
                        text=True,
                        capture_output=True,
                        cwd=ROOT,
                        timeout=60,
                    )
                    assert proc1.returncode == 0, f'register failed:\n{proc1.stdout[-1000:]}\n{proc1.stderr[-1500:]}'

                locs = app.archive_location_store.load().locations
                assert len(locs) == 1
                ext_loc_id = locs[0].location_id
                assert app.resolve_archive_location(ext_loc_id) == ext_root.resolve()

                # Attach the 9 external copies to the real registered location ID so counts match disk.
                for i in range(9):
                    aid = f'asset_{i:02d}'
                    rel = f'archive/clip_{i:02d}.mov'
                    digest = hashlib.sha256(asset_bytes[f'clip_{i:02d}.mov']).hexdigest()
                    for item in idx['assets']:
                        if item['asset_id'] == aid:
                            item['versions'][-1]['locations'].append({
                                'path': rel,
                                'locationId': ext_loc_id,
                                'verified': True,
                                'sha256': digest,
                                'kind': 'original',
                            })
                asset_library_index.save_index(app.asset_index_path, idx)

                # Step 2: Check page displays real 9 / 3 counts, run verify to completion -> all clean.
                proc2 = subprocess.run(
                    [node, '--input-type=module', '-', json.dumps({**cfg, 'phase': 'verify_clean'})],
                    input=E2E_BROWSER,
                    text=True,
                    capture_output=True,
                    cwd=ROOT,
                    timeout=60,
                )
                assert proc2.returncode == 0, f'verify_clean failed:\n{proc2.stdout[-1000:]}\n{proc2.stderr[-1500:]}'

                # Step 3: Corrupt clip_05.mov on external disk -> verify pinpoints clip_05.mov!
                (ext_root / 'archive' / 'clip_05.mov').write_bytes(b'CORRUPTED-E2E-BYTES')
                proc3 = subprocess.run(
                    [node, '--input-type=module', '-', json.dumps({**cfg, 'phase': 'verify_corrupt'})],
                    input=E2E_BROWSER,
                    text=True,
                    capture_output=True,
                    cwd=ROOT,
                    timeout=60,
                )
                assert proc3.returncode == 0, f'verify_corrupt failed:\n{proc3.stdout[-1000:]}\n{proc3.stderr[-1500:]}'

                # Restore clip_05.mov, then test mid-run stop + resume via real second_copy engine!
                (ext_root / 'archive' / 'clip_05.mov').write_bytes(asset_bytes['clip_05.mov'])
                from studio.settings.second_copy import stop_verify, verify_second_copy
                stopped = verify_second_copy(
                    app,
                    location_id=ext_loc_id,
                    resume=False,
                    background=False,
                    per_item_hook=lambda idx_n, _t: stop_verify(app) if idx_n == 2 else None,
                )
                assert stopped['job']['state'] == 'stopped'
                assert stopped['job']['checkedCount'] == 3

                resumed = verify_second_copy(app, location_id=ext_loc_id, resume=True, background=False)
                assert resumed['resumed'] is True
                assert resumed['job']['state'] == 'done'
                assert resumed['job']['result'] == 'verified'
                assert resumed['job']['verifiedCount'] == 9

                # Step 4: Unplug (move directory away) mid-verify -> says "盘拔掉了"!
                def move_away(idx_n, _t):
                    if idx_n == 1:
                        shutil.move(str(ext_root), str(ext_gone))

                unplugged = verify_second_copy(
                    app,
                    location_id=ext_loc_id,
                    resume=False,
                    background=False,
                    per_item_hook=move_away,
                )
                assert unplugged['job']['state'] == 'stopped'
                assert unplugged['job']['stopReason'] == 'disk_unplugged'
                assert unplugged['job']['checkedCount'] == 2
                proc4 = subprocess.run(
                    [node, '--input-type=module', '-', json.dumps({**cfg, 'phase': 'check_unplugged'})],
                    input=E2E_BROWSER,
                    text=True,
                    capture_output=True,
                    cwd=ROOT,
                    timeout=60,
                )
                assert proc4.returncode == 0, f'check_unplugged failed:\n{proc4.stdout[-1000:]}\n{proc4.stderr[-1500:]}'

                # Restore external disk, verify footage.archive (no target_root!) + take_assets work end-to-end!
                shutil.move(str(ext_gone), str(ext_root))
                src_dir = local_root / '.inbox-src'
                src_dir.mkdir(parents=True, exist_ok=True)
                new_file = src_dir / 'batch_new.mov'
                new_bytes = b'real-archive-and-take-bytes' * 32
                new_file.write_bytes(new_bytes)
                new_sha = hashlib.sha256(new_bytes).hexdigest()
                scan_id = 'a' * 64
                plan_id = 'b' * 64
                plans = {
                    plan_id: {
                        'planId': plan_id,
                        'scanId': scan_id,
                        'revision': 1,
                        'members': ['e2e_new_01'],
                        'names': [{
                            'assetId': 'e2e_new_01',
                            'original': new_file.name,
                            'name': '20261225_实测_01.mov',
                            'directory': '2026/20261225_实测',
                            'directoryOnly': False,
                            'date': '2026-12-25',
                            'place': '实测',
                            'scene': '01 开场',
                            'sha256': new_sha,
                            'tier': '精选',
                            'tierReason': '清楚',
                            'tags': ['实测'],
                            'note': '',
                        }],
                        'place': '实测',
                        'scene': '01 开场',
                        'note': '实测批次',
                        'facts': {'e2e_new_01': '实测素材'},
                        'story': {'e2e_new_01': '实测'},
                        'fit': {'e2e_new_01': '合适'},
                    }
                }
                scans = {
                    scan_id: {
                        'manifest_version': 1,
                        'items': [{
                            'assetId': 'e2e_new_01',
                            'filename': new_file.name,
                            'relative_path': new_file.name,
                            'absolute_path': str(new_file),
                            'media_type': 'video',
                            'sha256': new_sha,
                            'size': len(new_bytes),
                            'captured_local': '2026-12-25T10:00:00',
                        }],
                    }
                }
                app.plan_loader = plans.get
                app.scan_loader = scans.get

                arch_res = archive_batch.archive_batch(
                    plan_id=plan_id,
                    batch_revision=1,
                    members=['e2e_new_01'],
                    app=app,
                    location_id=ext_loc_id,
                    local_root=local_root,
                    key='e2e-arch-1',
                    _thumb_generator=lambda *a, **k: False,
                )
                assert arch_res['verified'] == ['e2e_new_01']
                assert arch_res['missingCopies'] == []

                take_res = take_assets.take_assets(
                    app,
                    project['id'],
                    [{'assetId': 'e2e_new_01', 'ranges': []}],
                    key='e2e-take-1',
                )
                assert len(take_res['copies']) == 1
                assert take_res['skipped'] == []
                ws = store.local_workspace_path(project['id'])
                copied_files = [p for p in ws.rglob('*.mov') if p.is_file()]
                assert len(copied_files) == 1
                assert copied_files[0].read_bytes() == new_bytes
            finally:
                server.shutdown()
                app.review_jobs.close()
                try:
                    app.video_workflow.close()
                finally:
                    server.server_close()
                thread.join(timeout=5)


BROWSER = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [module, executable] = process.argv.slice(2);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const origin = 'http://127.0.0.1:8765';
const root = process.cwd();

const MIME = {
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.svg': 'image/svg+xml; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
};

const errors = [];
const unexpected404 = [];
let allowNetworkConsoleError = false;

const READY_COPY = {
  ok: true,
  state: 'ready',
  counted: true,
  totalCount: 3231,
  localCount: 418,
  hasSecondCopyCount: 3189,
  missingSecondCopyCount: 42,
  unreadableReceiptsCount: 0,
  revision: 2,
  lifecycle: 'active',
  autoCopy: {
    state: 'waiting',
    label: '素材一号',
    done: 3189,
    total: 3231,
    shortBytes: 0,
  },
  primaryExternal: {
    id: 'loc-disk1',
    volumeId: 'vol-ext-1',
    label: '素材一号',
    storedCount: 3189,
    online: false,
    volumeChanged: false,
    availableBytes: 510 * 1024 ** 3,
    readbackState: 'verified',
    readbackAt: '2026-12-25T02:00:00Z',
  },
  locations: [{
    id: 'loc-disk1',
    volumeId: 'vol-ext-1',
    label: '素材一号',
    storedCount: 3189,
    online: false,
    volumeChanged: false,
    availableBytes: 510 * 1024 ** 3,
    readbackState: 'verified',
  }],
  local: {label: '这台电脑', inUseCount: 418, online: true, availableBytes: 188 * 1024 ** 3},
  verifyJob: null,
};

async function createCtx(width, height) {
  const ctx = await browser.newContext({viewport: {width, height}, reducedMotion: 'reduce'});
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push(`pageerror: ${e.message}`));
  page.on('console', m => {
    if (m.type() !== 'error') return;
    const text = m.text();
    if (allowNetworkConsoleError && /Failed to load resource/i.test(text)) return;
    errors.push(`console: ${text}`);
  });
  await page.route('**/*', async route => {
    const reqUrl = new URL(route.request().url());
    if (reqUrl.origin !== origin) return route.abort();
    const p = reqUrl.pathname;
    if (p === '/' || p === '/index.html') {
      const html = fs.readFileSync(path.join(root, 'studio/static/index.html'), 'utf-8')
        .replace('<script type="module" src="/app.js"></script>', '');
      return route.fulfill({status: 200, contentType: MIME['.html'], body: html});
    }
    if (p === '/typography-tokens.css') {
      return route.fulfill({
        status: 200,
        contentType: MIME['.css'],
        body: fs.readFileSync(path.join(root, 'design/generated/typography-tokens.css')),
      });
    }
    if (p.startsWith('/api/')) {
      return route.fulfill({status: 200, contentType: MIME['.json'], body: JSON.stringify({ok: true})});
    }
    const target = path.join(root, 'studio/static', p.replace(/^\/+/, ''));
    if (fs.existsSync(target) && fs.statSync(target).isFile()) {
      return route.fulfill({
        status: 200,
        contentType: MIME[path.extname(target)] || 'application/octet-stream',
        body: fs.readFileSync(target),
      });
    }
    unexpected404.push(p);
    return route.fulfill({status: 404, body: 'not found'});
  });
  return {ctx, page};
}

async function prepShell(page, navKey) {
  await page.goto(origin + '/');
  const tyBodySize = await page.evaluate(n => {
    document.querySelector('.topbar')?.setAttribute('hidden', '');
    document.querySelector('#review-screen')?.setAttribute('hidden', '');
    const desk = document.querySelector('#desk-page');
    desk.removeAttribute('hidden');
    for (const btn of document.querySelectorAll('[data-nav]')) {
      btn.setAttribute('aria-current', btn.dataset.nav === n ? 'page' : 'false');
    }
    return getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim();
  }, navKey);
  assert.ok(tyBodySize, '--ty-body-size must be defined');
  return tyBodySize;
}

async function snap(page, name) {
  const vp = page.viewportSize() || {width: 1440, height: 900};
  await page.mouse.move(vp.width - 8, vp.height - 8);
  await page.waitForTimeout(40);
  const buf = await page.screenshot({animations: 'disabled', fullPage: false});
  console.log('PNG ' + name + ' ' + buf.toString('base64'));
}

async function mountPlacesScenario(page, payload, status = 200, openDrawer = true) {
  let verifyPostCount = 0;
  page.__getVerifyPostCount = () => verifyPostCount;
  await page.route('**/api/desk/run/footage.replica.show', route => {
    const ac = payload?.autoCopy;
    if (!ac) {
      return route.fulfill({status: 503, contentType: MIME['.json'], body: JSON.stringify({ok: false, error: {code: 'replica_unreadable'}})});
    }
    return route.fulfill({
      status: 200,
      contentType: MIME['.json'],
      body: JSON.stringify({
        ok: true,
        data: {
          state: ac.state,
          disk: ac.label ? {id: 'loc-disk1', label: ac.label, online: false, volumeChanged: false} : null,
          done: ac.done,
          total: ac.total,
          bytesDone: 0,
          bytesTotal: 0,
          currentTitle: null,
          failed: [],
          shortBytes: ac.shortBytes || 0,
          checkedAt: '2026-12-25T03:00:00Z',
        },
      }),
    });
  });
  await page.route('**/api/settings/archive/second-copy/verify', route => {
    if (route.request().method() === 'POST') verifyPostCount += 1;
    return route.fulfill({status: 409, contentType: MIME['.json'], body: JSON.stringify({ok: false, error: {code: 'disk_offline', message: '先插上「素材一号」，再点再核对'}})});
  });
  await page.route('**/api/settings/archive/second-copy', route => {
    if (status === 0) return route.abort('failed');
    return route.fulfill({status, contentType: MIME['.json'], body: JSON.stringify(payload)});
  });
  await page.route('**/api/settings', route => route.fulfill({
    status: 200,
    contentType: MIME['.json'],
    body: JSON.stringify({
      ok: true,
      settings: {
        model_providers: [],
        active_model: {},
        archive: {
          lifecycle: 'active',
          locations: (payload?.locations || []).map(l => ({
            label: l.label,
            online: l.online,
            status: l.volumeChanged ? '盘换了' : (l.online ? '已插上' : '现在没插上'),
          })),
        },
        upstream: {},
        chatcut: {},
      },
    }),
  }));
  await page.route('**/api/diagnostics', route => route.fulfill({
    status: 200,
    contentType: MIME['.json'],
    body: JSON.stringify({ok: true, diagnostics: {checks: [], checked_at: '2026-12-25T03:00:00Z'}}),
  }));
  await page.route('**/api/settings/analysis-budget', route => route.fulfill({
    status: 200,
    contentType: MIME['.json'],
    body: JSON.stringify({ok: true, analysisBudget: {maxClips: 60}}),
  }));
  await page.route('**/api/settings/active-model', route => route.fulfill({
    status: 200,
    contentType: MIME['.json'],
    body: JSON.stringify({ok: true, activeModel: null, models: []}),
  }));
  await page.route('**/api/review/music-settings', route => route.fulfill({
    status: 200,
    contentType: MIME['.json'],
    body: JSON.stringify({ok: true, egress: {state: 'configured'}, account: {state: 'absent'}}),
  }));
  await page.evaluate(async shouldOpen => {
    const desk = await import('/ui/desk.js');
    desk.configureDesk('test-csrf', [
      {op: 'shell.context', parameters: {}, responses: {'200': {}}},
      {op: 'footage.replica.show', parameters: {}, responses: {'200': {}}},
    ]);
    const host = document.querySelector('#desk-page');
    const setMod = await import('/pages/settings.js');
    const ac = new AbortController();
    const setHandle = setMod.mount({
      root: host,
      signal: ac.signal,
      stateBlock: desk.stateBlock,
      go: desk.go,
      run: desk.run,
      onDispose() {},
      onFailure() {},
    });
    await setHandle.ready;
    if (shouldOpen) {
      setHandle.openSheet('places');
      let slot = host.querySelector('[data-slot="places"]');
      for (let i = 0; !slot && i < 100; i += 1) {
        await new Promise(r => setTimeout(r, 10));
        slot = host.querySelector('[data-slot="places"]');
      }
      if (!slot) throw new Error('places slot missing after openSheet');
      const mod = await import('/pages/settings-places.js');
      mod.mount({root: slot, signal: ac.signal, stateBlock: desk.stateBlock, run: desk.run});
    }
  }, openDrawer);
  await page.waitForTimeout(240);
  return () => verifyPostCount;
}

let tyBodySize = '';

// A fast POST can finish before the first poll.
{
  const {ctx, page} = await createCtx(1440, 900);
  await prepShell(page, 'settings');
  const disk = {...READY_COPY.primaryExternal, online: true, readbackState: null, readbackAt: null};
  const payload = {...READY_COPY, primaryExternal: disk, locations: [disk]};
  await mountPlacesScenario(page, payload);
  const slot = page.locator('[data-slot="places"]');
  assert.ok((await slot.innerText()).includes('已插上'));
  let verifyPosts = 0;
  await page.route('**/api/settings/archive/second-copy/verify', route => {
    assert.equal(route.request().method(), 'POST');
    verifyPosts += 1;
    const job = {
      jobId: 'vfy-fast', locationId: disk.id, state: 'done', result: 'verified',
      totalCount: 3189, checkedCount: 3189, verifiedCount: 3189,
      mismatches: [], missing: [], unreadable: [], offlineVolumes: [], volumeChangedVolumes: [],
    };
    payload.verifyJob = job;
    disk.readbackState = 'verified';
    disk.readbackAt = '2026-12-25T03:00:00Z';
    return route.fulfill({json: {ok: true, job}});
  });
  await slot.locator('[data-setplc-verify]').click();
  await slot.getByText('已核对一致', {exact: false}).first().waitFor({timeout: 10000});
  const verify = slot.locator('[data-setplc-verify]');
  assert.equal(await verify.isDisabled(), false, '再核对应可再次点击');
  assert.equal(verifyPosts, 1);
  await Promise.all([
    page.waitForRequest(req => req.method() === 'POST' && req.url().endsWith('/second-copy/verify')),
    verify.click(),
  ]);
  assert.equal(verifyPosts, 2);
  await ctx.close();
}

// 0. Settings card (set-places-card-pc) reads the same second-copy numbers in orange
{
  const {ctx, page} = await createCtx(1440, 900);
  tyBodySize = await prepShell(page, 'settings');
  await mountPlacesScenario(page, READY_COPY, 200, false);
  const card = page.locator('[data-sheetopen="places"]').locator('..');
  const cardTxt = await card.innerText();
  assert.ok(cardTxt.includes('42 个还差一份'), `card missing count: ${cardTxt}`);
  assert.ok(cardTxt.includes('插上外接盘「素材一号」就自动存'), `card auto-copy copy: ${cardTxt}`);
  assert.ok(!cardTxt.includes('已登记'), `card must not say 已登记: ${cardTxt}`);
  const isWarn = await card.evaluate(el => el.classList.contains('warn'));
  assert.equal(isWarn, true, 'places card must be orange warn when missing copies exist');
  await snap(page, 'set-places-card-pc');
  await ctx.close();
}

// 1. set-places desktop + mobile + unplugged + issues + empty + error + offline
for (const [label, w, h, payload, status, textAssert] of [
  ['set-places-pc', 1440, 900, READY_COPY, 200, '42 个还差一份'],
  ['set-places-m', 390, 844, READY_COPY, 200, '现在只在这台电脑上'],
  ['set-places-unplugged-pc', 1440, 900, {
    ...READY_COPY,
    verifyJob: {
      jobId: 'vfy-unplug', state: 'stopped', stopReason: 'disk_unplugged', result: null,
      locationId: 'loc-disk1', totalCount: 3189, checkedCount: 120, verifiedCount: 120,
      mismatches: [], missing: [], unreadable: [],
      offlineVolumes: [{locationId: 'loc-disk1', label: '素材一号'}], volumeChangedVolumes: [],
    },
  }, 200, '盘拔掉了，比到第 120 个，插上再接着比'],
  ['set-places-issues-pc', 1440, 900, {
    ...READY_COPY,
    primaryExternal: {...READY_COPY.primaryExternal, online: true, readbackState: 'failed'},
    verifyJob: {
      jobId: 'vfy-1', state: 'done', result: 'issues', totalCount: 3189, checkedCount: 3189, verifiedCount: 3188,
      mismatches: [{assetId: 'a1', title: '山路背影 02', locationId: 'loc-disk1', reason: 'checksum_mismatch'}],
      missing: [], unreadable: [], offlineVolumes: [], volumeChangedVolumes: [],
    },
  }, 200, '山路背影 02'],
  ['set-places-empty-pc', 1440, 900, {
    ...READY_COPY, totalCount: 0, localCount: 0, hasSecondCopyCount: 0, missingSecondCopyCount: 0,
    primaryExternal: null, locations: [], autoCopy: {state: 'no_disk', label: null, done: 0, total: 0, shortBytes: 0},
  }, 200, '还没登记外接盘'],
  ['set-places-error-pc', 1440, 900, {ok: false, error: {code: 'second_copy_unreadable'}}, 503, '存放状态没读到'],
  ['set-places-offline-pc', 1440, 900, {}, 0, '制作台停了'],
]) {
  allowNetworkConsoleError = status !== 200;
  const {ctx, page} = await createCtx(w, h);
  tyBodySize = await prepShell(page, 'settings');
  const getVerifyPosts = await mountPlacesScenario(page, payload, status, true);
  allowNetworkConsoleError = false;

  const sheetTxt = await page.locator('[data-sheet="places"]').innerText();
  const txt = await page.locator('[data-slot="places"]').innerText();
  assert.ok(txt.includes(textAssert), `${label}: expected "${textAssert}" in "${txt}"`);
  assert.ok(!sheetTxt.includes('插上以后点『再核对』'), `${label}: forbidden misleading verify copy`);
  assert.ok(!sheetTxt.includes('重新确认'), `${label}: forbidden dead confirm copy`);
  if (label === 'set-places-pc' || label === 'set-places-m') {
    assert.ok(txt.includes('现在只在这台电脑上。插上「素材一号」就自动存，逐个比对'), `${label}: missing auto-copy copy: ${txt}`);
  }
  if (label === 'set-places-empty-pc') {
    assert.ok(!sheetTxt.includes('自动存'), `${label}: no-disk must not mention 自动存: ${sheetTxt}`);
    const cardTxt = await page.locator('[data-sheetopen="places"]').locator('..').innerText();
    assert.ok(!cardTxt.includes('自动存'), `${label}: no-disk card must not mention 自动存: ${cardTxt}`);
  }
  assert.ok(!sheetTxt.includes('还剩多少没读到'), `${label}: offline disk must not show 还剩多少没读到`);
  assert.equal(await page.locator('[data-sheet="places"] [data-places-body]').isVisible(), false, `${label}: duplicate [data-places-body] must be hidden`);
  assert.equal(await page.locator('[data-sheet="places"] summary').count(), status === 200 ? 1 : 0, `${label}: duplicate 更多 summary`);
  if (label === 'set-places-unplugged-pc') {
    const barInfo = await page.evaluate(() => {
      const fill = document.querySelector('[data-slot="places"] .setplc-fill');
      const track = document.querySelector('[data-slot="places"] .setplc-track');
      return {fillW: fill?.getBoundingClientRect().width ?? 0, trackW: track?.getBoundingClientRect().width ?? 0};
    });
    assert.ok(barInfo.fillW > 0 && barInfo.fillW < barInfo.trackW, `progress bar fill must render non-zero width: ${JSON.stringify(barInfo)}`);
  }
  if (label === 'set-places-pc') {
    const focusInfo = await page.evaluate(() => ({
      tag: document.activeElement?.tagName,
      outline: document.activeElement ? getComputedStyle(document.activeElement).outlineStyle : '',
      labelMatches: document.activeElement?.textContent?.trim(),
    }));
    assert.equal(focusInfo.tag, 'H2', `sheet open must focus H2 title, got ${JSON.stringify(focusInfo)}`);
    assert.equal(focusInfo.outline, 'none', `focused H2 must not show outline, got ${JSON.stringify(focusInfo)}`);
    assert.equal((sheetTxt.match(/素材一号/g) || []).length, 2, `unexpected 素材一号 count in sheet: ${sheetTxt}`);
    // Offline verify button must NOT POST to server.
    await page.locator('[data-setplc-verify]').click();
    await page.waitForTimeout(80);
    assert.equal(getVerifyPosts(), 0, 'offline verify must not send POST request');
    const noticeTxt = await page.locator('.setplc-notice').innerText();
    assert.ok(noticeTxt.includes('先插上「素材一号」，再点再核对'), `unexpected offline notice: ${noticeTxt}`);
    // Re-render cleanly before screenshot
    await page.reload();
    await prepShell(page, 'settings');
    await mountPlacesScenario(page, payload, status, true);
  }
  if (label === 'set-places-empty-pc') {
    assert.equal((sheetTxt.match(/还没登记外接盘/g) || []).length, 1, `duplicate empty state: ${sheetTxt}`);
  }
  if (label === 'set-places-pc' || label === 'set-places-m') {
    const margins = await page.evaluate(() => {
      const sheet = document.querySelector('[data-sheet="places"]');
      const sRect = sheet.getBoundingClientRect();
      const dots = [...sheet.querySelectorAll('.setplc-dot')].filter(el => el.getClientRects().length > 0);
      const btns = [...sheet.querySelectorAll('.setplc-acts .btn')].filter(el => el.getClientRects().length > 0);
      return {
        dotLefts: dots.map(el => Math.round(el.getBoundingClientRect().left - sRect.left)),
        btnRights: btns.map(el => Math.round(sRect.right - el.getBoundingClientRect().right)),
      };
    });
    assert.ok(margins.dotLefts.length > 0, `${label}: expected visible dots`);
    assert.ok(margins.btnRights.length > 0, `${label}: expected visible action buttons`);
    for (const d of margins.dotLefts) {
      assert.ok(d >= 18, `${label}: dot too close to left edge (${d}px): ${JSON.stringify(margins)}`);
    }
    for (const b of margins.btnRights) {
      assert.ok(b >= 18, `${label}: button too close to right edge (${b}px): ${JSON.stringify(margins)}`);
    }
  }
  await snap(page, label);
  await ctx.close();
}

// 2. library-where inside real clipview modal
async function mountWhereScenario(page, payload, status = 200) {
  await page.route('**/api/settings/archive/where*', route => {
    if (status === 0) return route.abort('failed');
    return route.fulfill({status, contentType: MIME['.json'], body: JSON.stringify(payload)});
  });
  await page.evaluate(async () => {
    const desk = await import('/ui/desk.js');
    desk.configureDesk('test-csrf', [
      {op: 'shell.context', parameters: {}, responses: {'200': {}}},
      {op: 'footage.replica.show', parameters: {}, responses: {'200': {}}},
    ]);
    const {openClipView} = await import('/ui/clipview.js');
    const host = document.querySelector('#desk-page');
    const slotWrap = document.createElement('div');
    slotWrap.className = 'lib10';
    const whereSlot = document.createElement('div');
    whereSlot.dataset.slot = 'where';
    slotWrap.append(whereSlot);
    host.append(slotWrap);
    const mod = await import('/pages/library-where.js');
    const item = {
      assetId: 'asset-demo-1', version: 1, title: '山路背影', place: '归档盘', capturedAt: '2026-05-15',
      durationMs: 18000, tags: ['山路'], places: {pc: true, disk: true},
    };
    mod.mount({root: whereSlot, signal: new AbortController().signal, assetId: item.assetId, libraryRoot: host});
    openClipView({item, items: [item], index: 0, slots: {where: whereSlot}, ariaLabel: '看一个素材'});
  });
  await page.waitForTimeout(180);
}

for (const [label, w, h, payload, status, textAssert] of [
  ['library-where-pc', 1440, 900, {
    ok: true, assetId: 'a1', title: '山路背影', status: 'both_offline',
    pc: {present: true, online: true}, disk: {registered: true, present: true, online: false, label: '素材一号'},
  }, 200, '外接盘 有，没插'],
  ['library-where-m', 390, 844, {
    ok: true, assetId: 'a1', title: '山路背影', status: 'both_offline',
    pc: {present: true, online: true}, disk: {registered: true, present: true, online: false, label: '素材一号'},
  }, 200, '外接盘没插，小样照样能看'],
  ['library-where-empty-pc', 1440, 900, {
    ok: true, assetId: 'a1', title: '山路背影', status: 'pc_only',
    pc: {present: true, online: true}, disk: {registered: true, present: false, online: false, label: '素材一号'},
    autoCopy: {state: 'waiting', label: '素材一号', done: 10, total: 42, shortBytes: 0},
  }, 200, '插上外接盘「素材一号」就自动存，逐个比对'],
  ['library-where-error-pc', 1440, 900, {ok: false, error: {code: 'where_unreadable'}}, 503, '外接盘里有没有，没读到'],
  ['library-where-denied-pc', 1440, 900, {ok: false, error: {code: 'folder_denied', message: '没有读取权限'}}, 403, '系统不让读外接盘'],
  ['library-where-offline-pc', 1440, 900, {}, 0, '制作台停了'],
]) {
  allowNetworkConsoleError = status !== 200;
  const {ctx, page} = await createCtx(w, h);
  await prepShell(page, 'library');
  await mountWhereScenario(page, payload, status);
  allowNetworkConsoleError = false;
  const txt = await page.locator('[data-slot="where"]').innerText();
  assert.ok(txt.includes(textAssert), `${label}: expected "${textAssert}" in "${txt}"`);
  if (label === 'library-where-empty-pc') {
    assert.ok(!txt.includes('再核对'), `${label}: registered pc_only must not mention 再核对: ${txt}`);
  }
  if (label === 'library-where-denied-pc') {
    assert.ok(!txt.includes('外接盘没插'), `${label}: 403 must not claim 外接盘没插: ${txt}`);
  }
  if (label === 'library-where-pc') {
    assert.equal(await page.locator('[data-archive-row]').isVisible(), false, '归档在 row must hide when where slot has content');
  }
  await snap(page, label);
  await ctx.close();
}

// 3. F05b states: copying, no_space, no_disk, unreadable autoCopy across settings card / drawer / library-where
const SHORT_BYTES = 8_100_000_000;
for (const [label, ac, cardExpect, drawerExpect, whereExpect, noDisk] of [
  ['copying', {state: 'copying', label: '素材一号', done: 12, total: 42, shortBytes: 0},
    '正在存，12/42', '正在存，12/42，读回来比对过才算', '正在存第二份', false],
  ['no_space', {state: 'no_space', label: '素材一号', done: 12, total: 42, shortBytes: SHORT_BYTES},
    '「素材一号」放不下了，还差 8.1 GB', '「素材一号」放不下了，还差 8.1 GB', '「素材一号」放不下了，还差 8.1 GB', false],
  ['unreadable', null, '现在只在这台电脑上', '自动存进度没读到', null, false],
  ['no_disk', {state: 'no_disk', label: null, done: 0, total: 42, shortBytes: 0},
    null, null, null, true],
]) {
  const {ctx, page} = await createCtx(1440, 900);
  await prepShell(page, 'settings');
  const payload = noDisk
    ? {...READY_COPY, primaryExternal: null, locations: [], autoCopy: ac}
    : {...READY_COPY, autoCopy: ac};
  await mountPlacesScenario(page, payload, 200, true);
  const cardTxt = await page.locator('[data-sheetopen="places"]').locator('..').innerText();
  const drawerTxt = await page.locator('[data-slot="places"]').innerText();
  if (noDisk) {
    assert.ok(!cardTxt.includes('自动存'), `${label} card must not say 自动存: ${cardTxt}`);
    assert.ok(!drawerTxt.includes('自动存'), `${label} drawer must not say 自动存: ${drawerTxt}`);
  } else {
    assert.ok(cardTxt.includes(cardExpect), `${label} card expected "${cardExpect}" in "${cardTxt}"`);
    assert.ok(drawerTxt.includes(drawerExpect), `${label} drawer expected "${drawerExpect}" in "${drawerTxt}"`);
    if (label === 'unreadable') {
      assert.ok(!drawerTxt.includes('都在外接盘留了一份'), `unreadable must not fake done: ${drawerTxt}`);
    }
  }
  await ctx.close();

  const wCtx = await createCtx(1440, 900);
  await prepShell(wCtx.page, 'library');
  await mountWhereScenario(wCtx.page, {
    ok: true, assetId: 'a1', title: '山路背影', status: 'pc_only',
    pc: {present: true, online: true},
    disk: noDisk ? {registered: false, present: false, online: false, label: null} : {registered: true, present: false, online: false, label: '素材一号'},
    autoCopy: ac,
  }, 200);
  const whereTxt = await wCtx.page.locator('[data-slot="where"]').innerText();
  if (noDisk) {
    assert.ok(!whereTxt.includes('自动存'), `${label} where must not say 自动存: ${whereTxt}`);
  } else if (whereExpect) {
    assert.ok(whereTxt.includes(whereExpect), `${label} where expected "${whereExpect}" in "${whereTxt}"`);
  } else {
    assert.ok(!whereTxt.includes('自动存'), `${label} where unreadable must not claim 自动存: ${whereTxt}`);
  }
  await wCtx.ctx.close();
}

// 4. F05b adaptive polling: 15s when done or unplugged, 2s when copying, paused when document.hidden
{
  const {ctx, page} = await createCtx(1440, 900);
  await page.addInitScript(() => {
    window.__f05bDelays = [];
    const origSetTimeout = window.setTimeout.bind(window);
    window.setTimeout = (fn, ms, ...args) => {
      if (ms === 2000 || ms === 15000) window.__f05bDelays.push(ms);
      return origSetTimeout(fn, ms, ...args);
    };
  });
  await prepShell(page, 'settings');
  await mountPlacesScenario(page, {...READY_COPY, autoCopy: {state: 'waiting', label: '素材一号', done: 3189, total: 3231, shortBytes: 0}}, 200, true);
  let delays = await page.evaluate(() => [...window.__f05bDelays]);
  assert.ok(delays.includes(15000), `offline disk must poll at 15000ms, got ${JSON.stringify(delays)}`);
  await ctx.close();

  const c2 = await createCtx(1440, 900);
  await c2.page.addInitScript(() => {
    window.__f05bDelays = [];
    const origSetTimeout = window.setTimeout.bind(window);
    window.setTimeout = (fn, ms, ...args) => {
      if (ms === 2000 || ms === 15000) window.__f05bDelays.push(ms);
      return origSetTimeout(fn, ms, ...args);
    };
  });
  await prepShell(c2.page, 'settings');
  await mountPlacesScenario(c2.page, {
    ...READY_COPY,
    primaryExternal: {...READY_COPY.primaryExternal, online: true},
    locations: [{...READY_COPY.locations[0], online: true}],
    autoCopy: {state: 'copying', label: '素材一号', done: 12, total: 42, shortBytes: 0},
  }, 200, true);
  delays = await c2.page.evaluate(() => [...window.__f05bDelays]);
  assert.ok(delays.includes(2000), `copying state must poll at 2000ms, got ${JSON.stringify(delays)}`);
  // Simulate background tab -> must not poll while hidden
  let bgCalls = 0;
  await c2.page.route('**/api/desk/run/footage.replica.show', route => {
    bgCalls += 1;
    return route.fulfill({status: 200, contentType: MIME['.json'], body: JSON.stringify({ok: true, data: {state: 'copying', disk: {id: 'loc-disk1', label: '素材一号', online: true, volumeChanged: false}, done: 13, total: 42, bytesDone: 0, bytesTotal: 0, currentTitle: null, failed: [], shortBytes: 0, checkedAt: '2026-12-25T03:00:00Z'}})});
  });
  await c2.page.evaluate(() => {
    Object.defineProperty(document, 'hidden', {configurable: true, get: () => true});
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await c2.page.waitForTimeout(2300);
  assert.equal(bgCalls, 0, `hidden tab must not poll, got ${bgCalls} calls`);
  await c2.ctx.close();

  const c3 = await createCtx(1440, 900);
  await c3.page.addInitScript(() => {
    window.__f05bDelays = [];
    const origSetTimeout = window.setTimeout.bind(window);
    window.setTimeout = (fn, ms, ...args) => {
      if (ms === 2000 || ms === 15000) window.__f05bDelays.push(ms);
      return origSetTimeout(fn, ms, ...args);
    };
  });
  await prepShell(c3.page, 'settings');
  await mountPlacesScenario(c3.page, {
    ...READY_COPY,
    hasSecondCopyCount: 3231,
    missingSecondCopyCount: 0,
    primaryExternal: {...READY_COPY.primaryExternal, online: true, storedCount: 3231},
    locations: [{...READY_COPY.locations[0], online: true, storedCount: 3231}],
    autoCopy: {state: 'done', label: '素材一号', done: 3231, total: 3231, shortBytes: 0},
  }, 200, true);
  delays = await c3.page.evaluate(() => [...window.__f05bDelays]);
  assert.ok(delays.includes(15000), `done state must poll at 15000ms, got ${JSON.stringify(delays)}`);
  await c3.ctx.close();
}

await browser.close();
console.log('REPORT ' + JSON.stringify({errors, unexpected404, tyBodySize}));
"""


E2E_BROWSER = r"""
import assert from 'node:assert/strict';

const cfg = JSON.parse(process.argv[2]);
const {chromium} = await import(cfg.module);
const browser = await chromium.launch({executablePath: cfg.executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cfg.cookieName, value: cfg.cookieValue, url: cfg.base}]);
  const page = await ctx.newPage();
  page.setDefaultTimeout(10000);
  await page.goto(`${cfg.base}/#view=settings`);
  await page.locator('[data-sheetopen="places"]').waitFor({state: 'visible', timeout: 10000});
  await page.locator('[data-sheetopen="places"]').click();

  const slot = page.locator('[data-slot="places"]');
  await slot.waitFor({state: 'visible', timeout: 10000});
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-slot="places"] [data-setplc-state]');
    return el && el.getAttribute('data-setplc-state') !== 'loading';
  }, {timeout: 10000});

  if (cfg.phase === 'register') {
    await slot.locator('[data-setplc-add]').first().click();
    await page.waitForFunction(() => document.querySelector('[data-slot="places"]')?.innerText.includes('已经记下这个位置'));
  } else if (cfg.phase === 'verify_clean') {
    const txt = await slot.innerText();
    assert.ok(txt.includes('已存 9 个'), `expected 9 on disk, got: ${txt}`);
    assert.ok(txt.includes('3 个还差一份'), `expected 3 missing, got: ${txt}`);
    const cardTxt = await page.locator('[data-sheetopen="places"]').innerText();
    assert.ok(cardTxt.includes('3 个还差一份'), `expected card count 3, got: ${cardTxt}`);
    await slot.locator('[data-setplc-verify]').click();
    await page.waitForFunction(() => document.querySelector('[data-slot="places"]')?.innerText.includes('已核对一致'));
  } else if (cfg.phase === 'verify_corrupt') {
    await slot.locator('[data-setplc-verify]').click();
    await page.waitForFunction(() => document.querySelector('[data-setplc-issues]') !== null);
    const issueTxt = await slot.locator('[data-setplc-issues]').innerText();
    assert.ok(issueTxt.includes('clip_05.mov'), `expected clip_05.mov flagged, got: ${issueTxt}`);
  } else if (cfg.phase === 'check_unplugged') {
    const txt = await slot.innerText();
    assert.ok(txt.includes('盘拔掉了'), `expected unplugged text, got: ${txt}`);
  }
} finally {
  await browser.close();
}
"""


def test_f18d_settings_draft_parity_and_captures():
    """F18d: settings page sample built from real server response shapes + full-page & online-disk captures."""
    import copy
    import urllib.request
    from datetime import datetime
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
    from studio.desk.sessions import issue_session
    from studio.project_store import ProjectStore
    from studio.server import StudioApplication
    from studio.settings.desk_device import list_agents, normalize_agent_state

    with tempfile.TemporaryDirectory(prefix='f18d-settings-') as tmp:
        root = Path(tmp).resolve()
        state_dir = root / 'state'
        local_root = root / 'media'
        for d in (state_dir, state_dir / 'asset-library', state_dir / 'agents', local_root):
            d.mkdir(parents=True, exist_ok=True)
        write_json_atomic(state_dir / 'asset-library' / asset_library_index.INDEX_NAME, asset_library_index.empty_index())
        # Create two active agents using real desk_device.list_agents contract.
        for agent_id, tok in (('claude-code', 'a' * 43), ('codex', 'b' * 43)):
            tp = state_dir / 'agents' / f'{agent_id}.token'
            write_bytes_atomic(tp, tok.encode('ascii'))
            os.chmod(tp, 0o600)

        with mock.patch.dict(os.environ, {'LOCAL_MEDIA_ROOT': str(local_root)}):
            from scripts.intake import archive_replica

            store = ProjectStore(state_dir)
            app = StudioApplication(store)
            archive_replica.stop_replicas(app)
            app.media_root = local_root
            server = ThreadingHTTPServer(('127.0.0.1', 0), app.handler())
            port = server.server_address[1]
            base = f'http://127.0.0.1:{port}'
            app.video_workflow.origin = base
            app.server = server
            server.desk_sessions = issue_session(state_dir, base + '/')
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split('#')[1]).split(';')[0]

                def get_real_json(api_path: str) -> dict:
                    req = urllib.request.Request(f'{base}{api_path}', headers={'Cookie': cookie_pair})
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        return json.loads(resp.read().decode('utf-8'))

                from scripts.intake import local_speech
                real_settings = get_real_json('/api/settings')
                real_music = get_real_json('/api/review/music-settings')
                real_budget = get_real_json('/api/settings/analysis-budget')
                real_active_model = get_real_json('/api/settings/active-model')
                real_second_copy = get_real_json('/api/settings/archive/second-copy')
                real_diag = get_real_json('/api/diagnostics')
                real_speech = local_speech.speech_state(app)
                real_agents = list_agents(state_dir)
                real_agent_state = normalize_agent_state({
                    'online': True,
                    'enabled': True,
                    'running': True,
                    'destination': 'https://mediapilot.cloud',
                })

                # Assert real response shapes before substituting draft values.
                assert 'settings' in real_settings and 'upstream' in real_settings['settings']
                assert 'egress' in real_music and 'account' in real_music
                assert 'analysisBudget' in real_budget and 'budget' in real_budget['analysisBudget']
                assert 'activeModel' in real_active_model and 'options' in real_active_model
                for key in ('counted', 'totalCount', 'missingSecondCopyCount', 'locations', 'autoCopy', 'primaryExternal', 'local'):
                    assert key in real_second_copy, f'missing real second-copy key: {key}'
                for key in ('state', 'modelBytes', 'freeBytes', 'downloadedBytes', 'done', 'pending', 'noVoice', 'failed', 'current', 'shortBytes'):
                    assert key in real_speech, f'missing real speech key: {key}'
                assert 'diagnostics' in real_diag and 'checks' in real_diag['diagnostics']
                assert [a['label'] for a in real_agents if a['status'] == 'active'] == ['Claude Code', 'Codex']

                speech_payload = copy.deepcopy(real_speech)
                speech_payload.update({
                    'state': 'ready',
                    'modelBytes': 574041195,
                    'freeBytes': 510 * 1000 ** 3,
                    'downloadedBytes': 574041195,
                    'done': 186,
                    'pending': 26,
                    'noVoice': 12,
                    'failed': 0,
                    'current': None,
                    'shortBytes': 0,
                })

                # Substitute values only on top of real server shapes.
                music_payload = copy.deepcopy(real_music)
                music_payload['egress'] = {'state': 'absent'}
                music_payload['account'] = {'state': 'absent'}

                settings_payload = copy.deepcopy(real_settings)
                settings_payload['settings']['upstream'] = {
                    **settings_payload['settings'].get('upstream', {}),
                    'upstream_features_available': True,
                    'destination': 'https://mediapilot.cloud',
                    'accountLabel': '山野的装备柜',
                }

                budget_payload = copy.deepcopy(real_budget)
                budget_payload['analysisBudget']['budget']['max_preview_assets'] = 60

                today_22 = datetime.now().astimezone().replace(hour=22, minute=0, second=0, microsecond=0).isoformat()
                diag_payload = copy.deepcopy(real_diag)
                diag_ids = [
                    ('project_store', 'core', '项目存储可读写'),
                    ('asset_library', 'core', '结构化素材索引已就绪'),
                    ('creative_model', 'core', '创意模型已配置'),
                    ('upstream_identity', 'core', '策划台已连接'),
                    ('concat', 'editor', '内置剪辑 · 已就绪'),
                    ('kdenlive', 'editor', 'Kdenlive · 已就绪'),
                    ('chatcut_mcp', 'editor', 'ChatCut · 已就绪'),
                    ('jianying', 'editor', '剪映 · 已就绪'),
                    ('local_material_match', 'runner', '素材匹配已就绪'),
                    ('generate_edit_handoff_pack', 'runner', '交接包已就绪'),
                    ('generate_otio_kdenlive_timeline', 'runner', '时间线已就绪'),
                    ('revise_local_edit_artifacts', 'runner', '修改工具已就绪'),
                ]
                diag_payload['diagnostics']['checked_at'] = today_22
                diag_payload['diagnostics']['checking'] = False
                diag_payload['diagnostics']['error'] = None
                diag_payload['diagnostics']['checks'] = [
                    {'id': cid, 'status': 'ready', 'summary': summary, 'repair': None, 'group': group}
                    for cid, group, summary in diag_ids
                ]

                second_copy_offline = copy.deepcopy(real_second_copy)
                ext_loc = {
                    'id': 'loc-disk1',
                    'volumeId': 'vol-ext-1',
                    'label': '素材一号',
                    'storedCount': 3189,
                    'online': False,
                    'volumeChanged': False,
                    'availableBytes': 510 * 1000 ** 3,
                    'readbackState': 'verified',
                    'readbackAt': '2026-12-25T02:00:00Z',
                }
                second_copy_offline.update({
                    'state': 'ready',
                    'counted': True,
                    'totalCount': 3231,
                    'localCount': 418,
                    'hasSecondCopyCount': 3189,
                    'missingSecondCopyCount': 42,
                    'unreadableReceiptsCount': 0,
                    'revision': 2,
                    'lifecycle': 'active',
                    'autoCopy': {'state': 'waiting', 'label': '素材一号', 'done': 3189, 'total': 3231, 'shortBytes': 0},
                    'primaryExternal': ext_loc,
                    'locations': [ext_loc],
                    'local': {'label': '这台电脑', 'inUseCount': 418, 'online': True, 'availableBytes': 188 * 1024 ** 3},
                    'verifyJob': None,
                })

                second_copy_online = copy.deepcopy(second_copy_offline)
                ext_online = {**ext_loc, 'online': True, 'availableBytes': 510 * 1000 ** 3}
                second_copy_online['primaryExternal'] = ext_online
                second_copy_online['locations'] = [ext_online]

                fixture = {
                    'settings': settings_payload,
                    'music': music_payload,
                    'budget': budget_payload,
                    'activeModel': real_active_model,
                    'diagnostics': diag_payload,
                    'secondCopyOffline': second_copy_offline,
                    'secondCopyOnline': second_copy_online,
                    'speech': speech_payload,
                    'agentState': real_agent_state,
                    'agents': {'items': real_agents},
                }
            finally:
                server.shutdown()
                server.server_close()

        node, module = _resolve_node_and_playwright()
        result = subprocess.run(
            [node, '--input-type=module', '-', module, _resolve_browser_executable() or '', json.dumps(fixture, ensure_ascii=False)],
            input=F18D_BROWSER.replace('__SHORT_TAPS_JS__', SHORT_TAPS_JS),
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=120,
        )
        assert result.returncode == 0, f'STDOUT:\n{result.stdout[-2000:]}\nSTDERR:\n{result.stderr[-2500:]}'

        out = Path.home() / '.photo-content-os/evidence/pdesk-f18d'
        out.mkdir(parents=True, exist_ok=True)
        saved = []
        report = None
        for line in result.stdout.splitlines():
            if line.startswith('PNG '):
                _, name, png = line.split(' ', 2)
                write_bytes_atomic(out / f'{name}.png', base64.b64decode(png))
                saved.append(name)
            elif line.startswith('REPORT '):
                report = json.loads(line[7:])
        assert report is not None, 'missing REPORT line'
        assert report['errors'] == [], report['errors']
        assert report['unexpected404'] == [], report['unexpected404']
        for name in ('settings-u-full', 'settings-d-full', 'settings-m-full', 'settings-asr-pc', 'settings-asr-m'):
            assert name in saved, f'missing capture: {name}'
        write_json_atomic(out / 'report.json', report)
        print('F18D_REPORT', json.dumps(report, ensure_ascii=False))


F18D_BROWSER = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [module, executable, fixtureRaw] = process.argv.slice(2);
const F = JSON.parse(fixtureRaw);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const origin = 'http://127.0.0.1:8765';
const root = process.cwd();
const errors = [];
const unexpected404 = [];
const heights = {};

const MIME = {
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.svg': 'image/svg+xml; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
};

async function openSettings(width, height, deviceScaleFactor, secondCopyPayload, openPlaces = false) {
  const ctx = await browser.newContext({viewport: {width, height}, deviceScaleFactor, reducedMotion: 'reduce'});
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push(`pageerror: ${e.message}`));
  page.on('console', m => {
    if (m.type() === 'error') errors.push(`console: ${m.text()}`);
  });
  await page.route('**/*', async route => {
    const reqUrl = new URL(route.request().url());
    if (reqUrl.origin !== origin) return route.abort();
    const p = reqUrl.pathname;
    if (p === '/' || p === '/index.html') {
      const html = fs.readFileSync(path.join(root, 'studio/static/index.html'), 'utf-8')
        .replace('<script type="module" src="/app.js"></script>', '');
      return route.fulfill({status: 200, contentType: MIME['.html'], body: html});
    }
    if (p === '/typography-tokens.css') {
      return route.fulfill({status: 200, contentType: MIME['.css'], body: fs.readFileSync(path.join(root, 'design/generated/typography-tokens.css'))});
    }
    if (p === '/api/settings') return route.fulfill({status: 200, contentType: MIME['.json'], body: JSON.stringify(F.settings)});
    if (p === '/api/review/music-settings') return route.fulfill({status: 200, contentType: MIME['.json'], body: JSON.stringify(F.music)});
    if (p === '/api/settings/analysis-budget') return route.fulfill({status: 200, contentType: MIME['.json'], body: JSON.stringify(F.budget)});
    if (p === '/api/settings/active-model') return route.fulfill({status: 200, contentType: MIME['.json'], body: JSON.stringify(F.activeModel)});
    if (p === '/api/diagnostics') return route.fulfill({status: 200, contentType: MIME['.json'], body: JSON.stringify(F.diagnostics)});
    if (p === '/api/settings/archive/second-copy') return route.fulfill({status: 200, contentType: MIME['.json'], body: JSON.stringify(secondCopyPayload)});
    if (p === '/api/desk/run/settings.device.agents') return route.fulfill({status: 200, contentType: MIME['.json'], body: JSON.stringify({ok: true, data: F.agents})});
    if (p === '/api/desk/run/agent.show') return route.fulfill({status: 200, contentType: MIME['.json'], body: JSON.stringify({ok: true, data: F.agentState})});
    if (p === '/api/desk/run/footage.replica.show') return route.fulfill({status: 200, contentType: MIME['.json'], body: JSON.stringify({ok: true, data: {state: 'waiting', disk: {id: 'loc-disk1', label: '素材一号', online: secondCopyPayload.primaryExternal.online, volumeChanged: false}, done: 3189, total: 3231, bytesDone: 0, bytesTotal: 0, currentTitle: null, failed: [], shortBytes: 0, checkedAt: '2026-12-25T03:00:00Z'}})});
    if (p === '/api/desk/run/footage.speech.show') return route.fulfill({status: 200, contentType: MIME['.json'], body: JSON.stringify({ok: true, data: F.speech})});
    if (p.startsWith('/api/')) return route.fulfill({status: 200, contentType: MIME['.json'], body: JSON.stringify({ok: true})});
    const target = path.join(root, 'studio/static', p.replace(/^\/+/, ''));
    if (fs.existsSync(target) && fs.statSync(target).isFile()) {
      return route.fulfill({status: 200, contentType: MIME[path.extname(target)] || 'application/octet-stream', body: fs.readFileSync(target)});
    }
    unexpected404.push(p);
    return route.fulfill({status: 404, body: 'not found'});
  });
  await page.goto(origin + '/');
  await page.evaluate(async ({agentState, shouldOpen}) => {
    document.querySelector('.topbar')?.setAttribute('hidden', '');
    document.querySelector('#review-screen')?.setAttribute('hidden', '');
    const desk = document.querySelector('#desk-page');
    desk.removeAttribute('hidden');
    for (const btn of document.querySelectorAll('[data-nav]')) {
      btn.setAttribute('aria-current', btn.dataset.nav === 'settings' ? 'page' : 'false');
    }
    // Mirror real app.js frame update
    const askBadge = document.querySelector('#home-count');
    if (askBadge) { askBadge.textContent = '3'; askBadge.hidden = false; }
    const acct = document.querySelector('.acct');
    if (acct) {
      acct.hidden = false;
      acct.classList.remove('off');
      acct.dataset.designId = 'frame-desk';
      acct.querySelector('[data-deskstate]').textContent = '策划台已连上';
      acct.querySelector('[data-deskline]').textContent = '在等新稿';
      acct.querySelector('[data-account]').textContent = '山野的装备柜';
      acct.querySelector('.av').textContent = '野';
    }
    const todo = document.querySelector('#desk-todo');
    if (todo) todo.hidden = false;

    const deskMod = await import('/ui/desk.js');
    deskMod.configureDesk('test-csrf', [
      {op: 'shell.context', parameters: {}, responses: {'200': {}}},
      {op: 'settings.device.agents', parameters: {}, responses: {'200': {}}},
      {op: 'agent.show', parameters: {}, responses: {'200': {}}},
      {op: 'footage.replica.show', parameters: {}, responses: {'200': {}}},
      {op: 'footage.speech.show', parameters: {}, responses: {'200': {}}},
    ]);
    const setMod = await import('/pages/settings.js');
    const ac = new AbortController();
    const handle = setMod.mount({
      root: desk,
      signal: ac.signal,
      stateBlock: deskMod.stateBlock,
      go: deskMod.go,
      run: deskMod.run,
      onDispose() {},
      onFailure() {},
    });
    document.dispatchEvent(new CustomEvent('studio:agent-updated', {detail: agentState}));
    await handle.ready;
    if (shouldOpen) {
      handle.openSheet('places');
      let slot = desk.querySelector('[data-slot="places"]');
      for (let i = 0; !slot && i < 100; i += 1) {
        await new Promise(r => setTimeout(r, 10));
        slot = desk.querySelector('[data-slot="places"]');
      }
      const placesMod = await import('/pages/settings-places.js');
      placesMod.mount({root: slot, signal: ac.signal, stateBlock: deskMod.stateBlock, run: deskMod.run});
      const speechSlot = desk.querySelector('[data-slot="speech"]');
      if (speechSlot) {
        const speechMod = await import('/pages/settings-speech.js');
        speechMod.mount({root: speechSlot, signal: ac.signal, stateBlock: deskMod.stateBlock, run: deskMod.run});
      }
    }
  }, {agentState: F.agentState, shouldOpen: openPlaces});
  await page.waitForTimeout(260);
  return {ctx, page};
}

function assertVisibleUncovered(check, label) {
  assert.ok(check.w > 0 && check.h > 0, `${label} must have positive box: ${JSON.stringify(check)}`);
  assert.ok(check.inViewport, `${label} must be in viewport: ${JSON.stringify(check)}`);
  assert.equal(check.uncovered, true, `${label} is covered by another element: ${JSON.stringify(check)}`);
}

// Check 6 cards + assistant line + full-page captures at u/d/m viewports.
const expectedCards = [
  {id: 'music', name: '音乐下载', headline: '还没配好', note: '不影响剪辑，只是贴链接下不了歌', warn: true, cta: '帮我配好'},
  {id: 'places', name: '素材存放', headline: '42 个还差一份', note: '插上外接盘「素材一号」就自动存', warn: true, cta: ''},
  {id: 'editor', name: '剪辑软件', headline: '在制作台里剪', note: '内置剪辑和 Kdenlive 都装好了', warn: false, cta: ''},
  {id: 'desk', name: '策划台', headline: '已连上，在等新稿', note: 'mediapilot.cloud', warn: false, cta: ''},
  {id: 'model', name: '模型和上限', headline: '一次最多看 60 段', note: '到了上限会停下来问你', warn: false, cta: ''},
  {id: 'doctor', name: '诊断', headline: '12 项正常', note: '今天 22:00 查过', warn: false, cta: ''},
];

for (const [label, w, h, dpr] of [
  ['settings-u-full', 1594, 884, 2],
  ['settings-d-full', 1920, 1080, 1],
  ['settings-m-full', 390, 844, 2],
]) {
  const {ctx, page} = await openSettings(w, h, dpr, F.secondCopyOffline, false);
  if (label === 'settings-m-full') {
    const mobShortTaps = await page.evaluate(() => {
      __SHORT_TAPS_JS__
      return shortTaps();
    });
    assert.deepEqual(mobShortTaps, [], `settings-m short taps: ${JSON.stringify(mobShortTaps)}`);
  }
  const fullH = await page.evaluate(() => Math.ceil(document.documentElement.scrollHeight));
  if (fullH > h) {
    await page.setViewportSize({width: w, height: fullH});
    await page.waitForTimeout(80);
  }
  const checkData = await page.evaluate(exp => {
    const inspect = el => {
      const r = el.getBoundingClientRect();
      const cx = Math.max(1, Math.min(window.innerWidth - 1, r.left + r.width / 2));
      const cy = Math.max(1, Math.min(window.innerHeight - 1, r.top + r.height / 2));
      const top = document.elementFromPoint(cx, cy);
      return {
        w: r.width,
        h: r.height,
        inViewport: r.left >= -1 && r.top >= -1 && r.right <= window.innerWidth + 1 && r.bottom <= window.innerHeight + 1,
        uncovered: Boolean(top && (el.contains(top) || top.contains(el))),
        topTag: top ? `${top.tagName}.${top.className}` : null,
      };
    };
    const cards = exp.map(c => {
      const li = document.querySelector(`[data-card="${c.id}"]`);
      const mainBtn = li?.querySelector(':scope > button:first-child');
      const ctaBtn = li?.querySelector(':scope > .btn');
      return {
        id: c.id,
        exists: Boolean(li),
        isWarn: li?.classList.contains('warn') ?? false,
        text: li?.innerText || '',
        box: li ? inspect(li) : null,
        mainBtnBox: mainBtn ? inspect(mainBtn) : null,
        ctaText: ctaBtn?.innerText.trim() || '',
        ctaBox: ctaBtn ? inspect(ctaBtn) : null,
      };
    });
    const agentBtn = document.querySelector('[data-agent-summary]');
    const copyBtn = document.querySelector('[data-copy-prompt]');
    const headNote = document.querySelector('[data-head-note]')?.textContent?.trim() || '';
    const h1 = document.querySelector('.desk-set .hd h1');
    const hd = document.querySelector('.desk-set .hd');
    const quote = document.querySelector('.desk-set .quote');
    const card0 = document.querySelector('[data-card="music"]');
    const cta0 = card0?.querySelector(':scope > .btn');
    const hitHeight = el => {
      if (!el) return 0;
      const r = el.getBoundingClientRect();
      const after = getComputedStyle(el, '::after');
      if (after.content === 'none' || after.position !== 'absolute') return r.height;
      const t = parseFloat(after.top) || 0;
      const b = parseFloat(after.bottom) || 0;
      return r.height - t - b;
    };
    const rTop = el => (el ? Math.round(el.getBoundingClientRect().top * 10) / 10 : null);
    const geom = {
      h1Top: rTop(h1),
      hdMb: hd ? parseFloat(getComputedStyle(hd).marginBottom) : null,
      card0Top: rTop(card0),
      card0H: card0 ? Math.round(card0.getBoundingClientRect().height * 10) / 10 : null,
      card1Top: rTop(document.querySelector('[data-card="places"]')),
      card5Top: rTop(document.querySelector('[data-card="doctor"]')),
      icoTop: rTop(card0?.querySelector('.ico')),
      sc1Top: rTop(card0?.querySelector('.sc1')),
      sc2Top: rTop(card0?.querySelector('.sc2')),
      sc3Top: rTop(card0?.querySelector('.sc3')),
      ctaH: cta0 ? Math.round(cta0.getBoundingClientRect().height * 10) / 10 : null,
      ctaHitH: Math.round(hitHeight(cta0) * 10) / 10,
      agentLeft: agentBtn ? Math.round(agentBtn.getBoundingClientRect().left * 10) / 10 : null,
      agentH: agentBtn ? Math.round(agentBtn.getBoundingClientRect().height * 10) / 10 : null,
      agentHitH: Math.round(hitHeight(agentBtn) * 10) / 10,
      agentIcW: agentBtn?.querySelector('.ic') ? Math.round(agentBtn.querySelector('.ic').getBoundingClientRect().width * 10) / 10 : null,
      avText: document.querySelector('.acct .av')?.textContent?.trim() || '',
      agentToQuote: agentBtn && quote ? Math.round((quote.getBoundingClientRect().top - agentBtn.getBoundingClientRect().bottom) * 10) / 10 : null,
      quoteRadius: quote ? parseFloat(getComputedStyle(quote).borderTopLeftRadius) : null,
      quotePad: quote ? [
        parseFloat(getComputedStyle(quote).paddingTop),
        parseFloat(getComputedStyle(quote).paddingRight),
        parseFloat(getComputedStyle(quote).paddingBottom),
        parseFloat(getComputedStyle(quote).paddingLeft),
      ] : null,
      onelineH: document.querySelector('.desk-set .oneline') ? Math.round(document.querySelector('.desk-set .oneline').getBoundingClientRect().height * 10) / 10 : null,
    };
    return {
      headNote,
      cards,
      geom,
      agentText: agentBtn?.textContent?.trim() || '',
      agentBox: agentBtn ? inspect(agentBtn) : null,
      copyBox: copyBtn ? inspect(copyBtn) : null,
      scrollH: Math.ceil(document.documentElement.scrollHeight),
      innerH: window.innerHeight,
      overflowX: document.documentElement.scrollWidth > window.innerWidth,
    };
  }, expectedCards);

  assert.equal(checkData.overflowX, false, `${label}: horizontal overflow`);
  assert.equal(checkData.headNote, '2 件要你处理，其他都正常', `${label}: unexpected head note`);
  assert.equal(checkData.agentText, 'Claude Code、Codex 已连上', `${label}: unexpected agent summary`);
  assertVisibleUncovered(checkData.agentBox, `${label} agent summary`);
  assertVisibleUncovered(checkData.copyBox, `${label} copy button`);
  assert.ok(Math.abs(checkData.geom.ctaH - 32) <= 1, `${label}: 帮我配好 visible height must be 32±1px, got ${JSON.stringify(checkData.geom)}`);
  assert.ok(Math.abs(checkData.geom.agentH - 32) <= 1, `${label}: agent summary visible height must be 32±1px, got ${JSON.stringify(checkData.geom)}`);
  assert.equal(checkData.geom.quoteRadius, 12, `${label}: .quote border-radius must be 12px, got ${JSON.stringify(checkData.geom)}`);
  if (label === 'settings-m-full') {
    assert.ok(Math.abs(checkData.geom.ctaHitH) >= 44, `${label}: 帮我配好 touch target must be >=44px, got ${checkData.geom.ctaHitH}`);
    assert.ok(checkData.geom.agentHitH >= 44, `${label}: agent summary touch target must be >=44px, got ${checkData.geom.agentHitH}`);
    assert.equal(checkData.geom.hdMb, 16, `${label}: mobile .hd margin-bottom must be 16px, got ${checkData.geom.hdMb}`);
    assert.deepEqual(checkData.geom.quotePad, [13, 15, 13, 15], `${label}: mobile .quote padding must be 13 15 13 15`);
    assert.ok(Math.abs(checkData.scrollH - 1101) <= 4, `${label}: mobile full height must be 1101±4px, got ${checkData.scrollH}`);
  } else {
    assert.ok(Math.abs(checkData.geom.card0H - 112) <= 1, `${label}: desktop card height must be 112±1px, got ${checkData.geom.card0H}`);
    assert.ok(Math.abs(checkData.geom.sc1Top - 121) <= 1, `${label}: desktop sc1 top must be 121±1px, got ${checkData.geom.sc1Top}`);
    assert.ok(Math.abs(checkData.geom.sc2Top - 144.5) <= 1, `${label}: desktop sc2 top must be 144.5±1px, got ${checkData.geom.sc2Top}`);
    assert.ok(Math.abs(checkData.geom.sc3Top - 173.3) <= 1, `${label}: desktop sc3 top must be 173.3±1px, got ${checkData.geom.sc3Top}`);
    assert.equal(checkData.geom.agentIcW, 16, `${label}: agent summary icon width must be 16px, got ${checkData.geom.agentIcW}`);
    assert.equal(checkData.geom.avText, '野', `${label}: sample avatar must be 野, got ${checkData.geom.avText}`);
    assert.deepEqual(checkData.geom.quotePad, [7, 8, 7, 16], `${label}: desktop .quote padding must be 7 8 7 16`);
  }
  for (let i = 0; i < expectedCards.length; i += 1) {
    const exp = expectedCards[i];
    const got = checkData.cards[i];
    assert.equal(got.exists, true, `${label}: missing card ${exp.id}`);
    assert.equal(got.isWarn, exp.warn, `${label}: card ${exp.id} warn mismatch`);
    assert.ok(got.text.includes(exp.name), `${label}: card ${exp.id} missing name`);
    assert.ok(got.text.includes(exp.headline), `${label}: card ${exp.id} missing headline ${exp.headline}: ${got.text}`);
    assert.ok(got.text.includes(exp.note), `${label}: card ${exp.id} missing note ${exp.note}: ${got.text}`);
    assertVisibleUncovered(got.box, `${label} card ${exp.id}`);
    if (exp.cta) {
      assert.equal(got.ctaText, exp.cta, `${label}: card ${exp.id} cta mismatch`);
      assertVisibleUncovered(got.ctaBox, `${label} card ${exp.id} cta`);
    } else {
      assert.equal(got.ctaText, '', `${label}: card ${exp.id} should not have cta`);
    }
  }
  const buf = await page.screenshot({animations: 'disabled', fullPage: true});
  heights[label] = {scrollH: checkData.scrollH, innerH: checkData.innerH, dpr, geom: checkData.geom};
  console.log('PNG ' + label + ' ' + buf.toString('base64'));
  await ctx.close();
}

// External disk plugged-in drawer captures (settings-asr-pc 1440x900, settings-asr-m 390x844 @2x)
for (const [label, w, h, dpr] of [
  ['settings-asr-pc', 1440, 900, 1],
  ['settings-asr-m', 390, 844, 2],
]) {
  const {ctx, page} = await openSettings(w, h, dpr, F.secondCopyOnline, true);
  const sheetInfo = await page.evaluate(() => {
    const sheet = document.querySelector('[data-sheet="places"]');
    const row = sheet.querySelector('[data-design-id="set-copy2"]');
    const asr = sheet.querySelector('[data-design-id="set-asr"]');
    const missing = sheet.querySelector('[data-setplc-missing]');
    const more = sheet.querySelector('.setplc-more');
    const dot = row?.querySelector('.setplc-dot');
    const asrDot = asr?.querySelector('.ssp-dot');
    const verifyBtn = row?.querySelector('[data-setplc-verify]');
    const inspect = el => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const cx = Math.max(1, Math.min(window.innerWidth - 1, r.left + r.width / 2));
      const cy = Math.max(1, Math.min(window.innerHeight - 1, r.top + r.height / 2));
      const top = document.elementFromPoint(cx, cy);
      return {w: r.width, h: r.height, top: r.top, uncovered: Boolean(top && (el.contains(top) || top.contains(el)))};
    };
    const after = verifyBtn ? getComputedStyle(verifyBtn, '::after') : null;
    const vRect = verifyBtn?.getBoundingClientRect();
    const vHitH = after && after.content !== 'none' && after.position === 'absolute'
      ? vRect.height - (parseFloat(after.top) || 0) - (parseFloat(after.bottom) || 0)
      : (vRect?.height || 0);
    const asrRow = asr?.querySelector('.ssp-row') || asr;
    return {
      sheetText: sheet?.innerText || '',
      rowText: row?.innerText || '',
      asrText: asr?.innerText || '',
      dotOk: dot?.classList.contains('is-ok') ?? false,
      asrDotOk: asrDot?.classList.contains('is-ok') ?? false,
      rowBox: inspect(row),
      asrBox: inspect(asr),
      missingBox: inspect(missing),
      moreTop: more?.getBoundingClientRect().top ?? 0,
      rowPadL: row ? parseFloat(getComputedStyle(row).paddingLeft) : null,
      rowPadR: row ? parseFloat(getComputedStyle(row).paddingRight) : null,
      asrPadL: asrRow ? parseFloat(getComputedStyle(asrRow).paddingLeft) : null,
      asrPadR: asrRow ? parseFloat(getComputedStyle(asrRow).paddingRight) : null,
      verifyH: vRect ? Math.round(vRect.height * 10) / 10 : null,
      verifyHitH: Math.round(vHitH * 10) / 10,
    };
  });
  assert.ok(sheetInfo.rowText.includes('还剩 510 GB'), `${label}: expected 还剩 510 GB in ${sheetInfo.rowText}`);
  assert.equal(sheetInfo.dotOk, true, `${label}: plugged-in disk dot must be green is-ok: ${JSON.stringify(sheetInfo)}`);
  assert.ok(sheetInfo.asrText.includes('把说的话转成文字'), `${label}: missing speech row: ${sheetInfo.asrText}`);
  assert.ok(sheetInfo.asrText.includes('装好了。转了 186 段，还剩 26 段在后台转，没人说话的不转'), `${label}: speech copy mismatch: ${sheetInfo.asrText}`);
  assert.equal(sheetInfo.asrDotOk, true, `${label}: speech dot must be green is-ok: ${JSON.stringify(sheetInfo)}`);
  assert.ok(sheetInfo.rowBox.top < sheetInfo.asrBox.top && sheetInfo.asrBox.top < sheetInfo.missingBox.top && sheetInfo.missingBox.top < sheetInfo.moreTop,
    `${label}: sheet row order mismatch: ${JSON.stringify(sheetInfo)}`);
  for (const [bname, b] of [['copy2', sheetInfo.rowBox], ['asr', sheetInfo.asrBox], ['missing', sheetInfo.missingBox]]) {
    assert.ok(b && b.w > 0 && b.h > 0 && b.uncovered, `${label}: ${bname} must be visible and uncovered: ${JSON.stringify(b)}`);
  }
  assert.equal(sheetInfo.rowPadL, 24, `${label}: copy2 left padding must be 24px`);
  assert.equal(sheetInfo.rowPadR, 24, `${label}: copy2 right padding must be 24px`);
  assert.equal(sheetInfo.asrPadL, 24, `${label}: asr left padding must be 24px`);
  assert.equal(sheetInfo.asrPadR, 24, `${label}: asr right padding must be 24px`);
  assert.ok(Math.abs(sheetInfo.verifyH - 32) <= 1, `${label}: 再核对 visible height must be 32±1px, got ${sheetInfo.verifyH}`);
  if (label === 'settings-asr-m') {
    assert.ok(sheetInfo.verifyHitH >= 44, `${label}: 再核对 mobile hit target must be >=44px, got ${sheetInfo.verifyHitH}`);
  }
  heights[label] = {rowPad: [sheetInfo.rowPadL, sheetInfo.rowPadR], verifyH: sheetInfo.verifyH, verifyHitH: sheetInfo.verifyHitH};
  const buf = await page.screenshot({animations: 'disabled', fullPage: false});
  console.log('PNG ' + label + ' ' + buf.toString('base64'));
  await ctx.close();
}

await browser.close();
console.log('REPORT ' + JSON.stringify({errors, unexpected404, heights}));
"""

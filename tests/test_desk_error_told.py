"""L19 tests for request()/run() preserving safe server error.message as error.told."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

ROUTE_JS = r"""
import assert from 'node:assert/strict';

const cfg = JSON.parse(process.argv[2]);
const {chromium} = await import(cfg.module);
const browser = await chromium.launch({executablePath: cfg.executable || undefined});

try {
  const ctx = await browser.newContext({viewport: {width: 1280, height: 800}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cfg.cookieName, value: cfg.cookieValue, url: cfg.base}]);
  const page = await ctx.newPage();
  page.setDefaultTimeout(10000);
  page.on('pageerror', err => console.error('PAGEERROR:', err.message));
  page.on('console', msg => { if (msg.type() === 'error') console.error('CONSOLE:', msg.text()); });

  let flakyCount = 0;
  let retry422Count = 0;
  let retry500Count = 0;

  await page.route('**/api/desk/run/asks.decide', async route => {
    const body = JSON.parse(route.request().postData() || '{}');
    const state = body.decision === 'reject' ? 'rejected' : 'approved';
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ok: true, data: {state}}),
    });
  });

  await page.route('**/api/l19/**', async route => {
    const url = new URL(route.request().url());
    const name = url.pathname.split('/').pop();
    const replyJson = (status, body) => route.fulfill({
      status,
      contentType: 'application/json',
      body: JSON.stringify(body),
    });

    if (name === 's404') return replyJson(404, {ok: false, error: {code: 'track_missing', message: '这首歌不在音乐库里了，请重新选一首。'}});
    if (name === 's409') return replyJson(409, {ok: false, error: {code: 'job_running', runId: 'run-l19-1', phase: 'running', message: '上一个任务还在跑，先等它结束。'}});
    if (name === 's413') return replyJson(413, {ok: false, error: {code: 'too_large', message: '文件太大了，一次少放几个。'}});
    if (name === 's422') return replyJson(422, {ok: false, error: {code: 'no_space', message: '作品所在盘空间不够了'}});
    if (name === 's500') return replyJson(500, {ok: false, error: {code: 'internal_error', message: '保存没成功，请稍后再试。'}});
    if (name === 's503_offline') return replyJson(503, {ok: false, error: {code: 'offline', message: '归档盘已拔出，插回后再试。'}});
    if (name === 's503_other') return replyJson(503, {ok: false, error: {code: 'status_unreadable', message: '作品状态暂时读不到，请稍后再试。'}});
    if (name === 's503_upstream') return replyJson(503, {ok: false, error: {code: 'upstream_unavailable', message: '策划台暂时连不上。'}});
    if (name === 's403_folder') return replyJson(403, {ok: false, error: {code: 'folder_denied', pathHint: '素材盘', message: '系统不让读这个文件夹。'}});
    if (name === 's403_expired') return replyJson(403, {ok: false, error: {code: 'browser_required', message: '请在本机制作台打开后再操作。'}});

    if (name === 's428_cancel') {
      return replyJson(428, {
        ok: false,
        askId: 'ask-l19-cancel',
        ask: {op: 'shots.draft', cap: 0.5, calls: 1},
        error: {code: 'approval_required', message: '请在本机工作台确认这次操作。'},
      });
    }
    if (name === 's428_retry422') {
      retry422Count += 1;
      if (retry422Count === 1) {
        return replyJson(428, {
          ok: false,
          askId: 'ask-l19-retry422',
          ask: {op: 'shots.draft', cap: 0.5, calls: 1},
          error: {code: 'approval_required', message: '请在本机工作台确认这次操作。'},
        });
      }
      return replyJson(422, {ok: false, error: {code: 'no_space', message: '作品所在盘空间不够了'}});
    }
    if (name === 's428_retry500') {
      retry500Count += 1;
      if (retry500Count === 1) {
        return replyJson(428, {
          ok: false,
          askId: 'ask-l19-retry500',
          ask: {op: 'shots.draft', cap: 0.5, calls: 1},
          error: {code: 'approval_required', message: '请在本机工作台确认这次操作。'},
        });
      }
      return replyJson(500, {ok: false, error: {code: 'internal_error', message: '保存没成功，请稍后再试。'}});
    }

    if (name === 'bad_en') return replyJson(422, {ok: false, error: {code: 'bad', message: 'Disk is disconnected'}});
    if (name === 'bad_abs_users') return replyJson(500, {ok: false, error: {code: 'bad', message: '打不开 /Users/alice/video.mov'}});
    if (name === 'bad_abs_inline') return replyJson(500, {ok: false, error: {code: 'bad', message: '打不开/tmp/a.mov'}});
    if (name === 'bad_abs_root') return replyJson(500, {ok: false, error: {code: 'bad', message: '请检查 /Volumes 目录'}});
    if (name === 'bad_abs_general') return replyJson(500, {ok: false, error: {code: 'bad', message: '找不到 /data/media/clip.mov'}});
    if (name === 'bad_tilde') return replyJson(500, {ok: false, error: {code: 'bad', message: '读不到 ~/Desktop/a.mov'}});
    if (name === 'bad_backslash') return replyJson(500, {ok: false, error: {code: 'bad', message: '读不到 C:\\media\\a.mov'}});
    if (name === 'bad_win_slash') return replyJson(500, {ok: false, error: {code: 'bad', message: '读不到 C:/media/a.mov'}});
    if (name === 'bad_traceback') return replyJson(500, {ok: false, error: {code: 'bad', message: '失败 Traceback (most recent call last)'}});
    if (name === 'bad_error') return replyJson(500, {ok: false, error: {code: 'bad', message: '失败 ValueError：参数不对'}});
    if (name === 'bad_exception') return replyJson(500, {ok: false, error: {code: 'bad', message: '失败 RuntimeException'}});
    if (name === 'bad_lower_error') return replyJson(500, {ok: false, error: {code: 'bad', message: '失败 error'}});
    if (name === 'bad_snake') return replyJson(422, {ok: false, error: {code: 'bad', message: '出错 video_source_unavailable'}});
    if (name === 'bad_snake_num') return replyJson(422, {ok: false, error: {code: 'bad', message: '找不到 clip_01'}});
    if (name === 'bad_over120') return replyJson(422, {ok: false, error: {code: 'bad', message: '盘'.repeat(121)}});
    if (name === 'bad_no_error') return replyJson(500, {ok: false});
    if (name === 'bad_html') return route.fulfill({status: 502, contentType: 'text/html', body: '<!doctype html><html><body>502 Bad Gateway</body></html>'});
    if (name === 'bad_num') return replyJson(422, {ok: false, error: {code: 'bad', message: 123}});
    if (name === 'bad_null') return replyJson(422, {ok: false, error: {code: 'bad', message: null}});
    if (name === 'bad_array') return replyJson(422, {ok: false, error: {code: 'bad', message: ['盘满了']}});
    if (name === 'bad_object') return replyJson(422, {ok: false, error: {code: 'bad', message: {text: '盘满了'}}});
    if (name === 'bad_whitespace') return replyJson(422, {ok: false, error: {code: 'bad', message: '   '}});
    if (name === 'ok_120') return replyJson(422, {ok: false, error: {code: 'ok', message: '盘'.repeat(120)}});
    if (name === 'ok_slash') return replyJson(422, {ok: false, error: {code: 'ok', message: '请先选好 1/2 段素材再试'}});
    if (name === 'html_200') return route.fulfill({status: 200, contentType: 'text/html', body: '<!doctype html><html><body>index</body></html>'});
    if (name === 'missing_ok_200') return replyJson(200, {data: {}});

    if (name === 'net_abort') return route.abort('failed');
    if (name === 'slow') {
      await new Promise(r => setTimeout(r, 300));
      return replyJson(200, {ok: true, data: {}}).catch(() => {});
    }
    if (name === 'flaky') {
      flakyCount += 1;
      if (flakyCount === 1) return replyJson(503, {ok: false, error: {code: 'disk_busy', message: '归档盘已拔出，插回后再试。'}});
      return replyJson(200, {ok: true, data: {done: true}});
    }
    if (name === 'stale_slow') {
      await new Promise(r => setTimeout(r, 150));
      return replyJson(404, {ok: false, error: {code: 'stale', message: '旧请求失败了。'}});
    }
    if (name === 'fresh_fast') return replyJson(200, {ok: true, data: {fresh: true}});

    return route.continue();
  });

  await page.goto(`${cfg.base}/`);
  await page.waitForFunction(() => document.readyState === 'complete');

  const out = await page.evaluate(async () => {
    const desk = await import('/ui/desk.js');
    const [session, catalog] = await Promise.all([
      desk.request('/api/bootstrap'),
      desk.request('/api/desk/catalog'),
    ]);
    desk.configureDesk(session.csrfToken, catalog.operations);

    const pick = error => ({
      message: error?.message,
      state: error?.state,
      status: error?.status,
      code: error?.code,
      folder: error?.folder,
      runId: error?.runId,
      phase: error?.phase,
      told: error?.told,
      hasTold: error != null && Object.prototype.hasOwnProperty.call(error, 'told'),
      toldType: typeof error?.told,
    });

    const capture = async fn => {
      try {
        const value = await fn();
        return {ok: true, value};
      } catch (error) {
        return {ok: false, error: pick(error)};
      }
    };

    const rawResp = await fetch('/api/desk/run/shots.show', {
      method: 'POST',
      mode: 'same-origin',
      credentials: 'same-origin',
      headers: {
        'Accept': 'application/json',
        'Content-Type': 'application/json',
        'X-Content-OS-CSRF': session.csrfToken,
        'Idempotency-Key': crypto.randomUUID(),
      },
      body: JSON.stringify({projectId: 'missing-project-l19'}),
    });
    const rawPayload = await rawResp.json();
    const realRun = await capture(() => desk.run('shots.show', {projectId: 'missing-project-l19'}));
    const unknownOp = await capture(() => desk.run('no.such.op', {}));

    const statusResults = {};
    for (const name of [
      's404',
      's409',
      's413',
      's422',
      's500',
      's503_offline',
      's503_other',
      's503_upstream',
      's403_folder',
      's403_expired',
    ]) {
      statusResults[name] = await capture(() => desk.request(`/api/l19/${name}`));
    }

    const waitFor = async (selector, timeoutMs = 2000) => {
      const deadline = Date.now() + timeoutMs;
      while (Date.now() < deadline) {
        const el = document.querySelector(selector);
        if (el && !el.disabled) return el;
        await new Promise(r => setTimeout(r, 20));
      }
      throw new Error(`timeout waiting for ${selector}`);
    };
    const waitForClosed = async (timeoutMs = 2000) => {
      const deadline = Date.now() + timeoutMs;
      while (Date.now() < deadline) {
        if (!document.querySelector('dialog.home-askd')) return;
        await new Promise(r => setTimeout(r, 20));
      }
      throw new Error('timeout waiting for approval dialog to close');
    };
    const withTimeout = (promise, label, timeoutMs = 4000) => Promise.race([
      promise,
      new Promise((_, reject) => setTimeout(() => reject(new Error(`timeout in ${label}`)), timeoutMs)),
    ]);

    const cancel428Promise = capture(() => desk.request('/api/l19/s428_cancel', {
      method: 'POST',
      body: {projectId: 'p1'},
    }));
    const cancelBtn = await waitFor('dialog.home-askd[open] [data-cancel]');
    const sawCancelDialog = Boolean(cancelBtn);
    cancelBtn.click();
    const s428Cancel = await withTimeout(cancel428Promise, 's428_cancel');
    await waitForClosed();

    const retry422Promise = capture(() => desk.request('/api/l19/s428_retry422', {
      method: 'POST',
      body: {projectId: 'p1'},
    }));
    const startBtn = await waitFor('dialog.home-askd[open] [data-start]');
    startBtn.click();
    const s428Retry422 = await withTimeout(retry422Promise, 's428_retry422');
    await waitForClosed();

    const unknownPromise = capture(() => desk.request('/api/l19/s428_retry500', {
      method: 'POST',
      body: {projectId: 'p1'},
    }));
    const startBtn2 = await waitFor('dialog.home-askd[open] [data-start]');
    startBtn2.click();
    const reloadBtn = await waitFor('dialog.home-askd[open] [data-reload]');
    const unknownCancelBtn = reloadBtn ? document.querySelector('dialog.home-askd[open] [data-cancel]') : null;
    if (!unknownCancelBtn) throw new Error('missing unknown cancel btn');
    unknownCancelBtn.click();
    const s428Unknown = await withTimeout(unknownPromise, 's428_retry500');
    await waitForClosed();

    const badNames = [
      'bad_en',
      'bad_abs_users',
      'bad_abs_inline',
      'bad_abs_root',
      'bad_abs_general',
      'bad_tilde',
      'bad_backslash',
      'bad_win_slash',
      'bad_traceback',
      'bad_error',
      'bad_exception',
      'bad_lower_error',
      'bad_snake',
      'bad_snake_num',
      'bad_over120',
      'bad_no_error',
      'bad_html',
      'bad_num',
      'bad_null',
      'bad_array',
      'bad_object',
      'bad_whitespace',
      'ok_120',
      'ok_slash',
      'html_200',
      'missing_ok_200',
    ];
    const badResults = {};
    for (const name of badNames) {
      badResults[name] = await capture(() => desk.request(`/api/l19/${name}`));
    }

    const offline = await capture(() => desk.request('/api/l19/net_abort'));
    const timeout = await capture(() => desk.request('/api/l19/slow', {timeout: 60}));

    const firstRetryFail = await capture(() => desk.request('/api/l19/flaky'));
    const secondRetryOk = await capture(() => desk.request('/api/l19/flaky'));

    const staleReq = capture(() => desk.request('/api/l19/stale_slow'));
    const freshReq = await capture(() => desk.request('/api/l19/fresh_fast'));
    const staleRes = await staleReq;

    const hasToldOr = typeof desk.toldOr === 'function';
    const toldOrResults = hasToldOr ? {
      present: desk.toldOr({told: '归档盘已拔出，插回后再试。'}, '兜底'),
      empty: desk.toldOr({told: ''}, '兜底'),
      spaces: desk.toldOr({told: '   '}, '兜底'),
      missing: desk.toldOr({}, '兜底'),
      undef: desk.toldOr({told: undefined}, '兜底'),
      nil: desk.toldOr(null, '兜底'),
    } : null;

    return {
      rawStatus: rawResp.status,
      rawPayload,
      realRun,
      unknownOp,
      statusResults,
      sawCancelDialog,
      s428Cancel,
      s428Retry422,
      s428Unknown,
      badResults,
      offline,
      timeout,
      firstRetryFail,
      secondRetryOk,
      freshReq,
      staleRes,
      hasToldOr,
      toldOrResults,
    };
  });

  console.log('RESULT ' + JSON.stringify(out));
} finally {
  await browser.close();
}
"""


def test_desk_error_told_end_to_end():
    from scripts.intake import archive_replica
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
    from studio.desk.sessions import issue_session
    from studio.project_store import ProjectStore
    from studio.server import StudioApplication

    with tempfile.TemporaryDirectory(prefix='l19-told-') as tmp:
        root = Path(tmp).resolve()
        state_dir = root / 'state'
        local_root = root / 'media'
        state_dir.mkdir(parents=True, exist_ok=True)
        local_root.mkdir(parents=True, exist_ok=True)

        with mock.patch.dict(os.environ, {'LOCAL_MEDIA_ROOT': str(local_root)}):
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
                cookie_name, cookie_value = cookie_pair.split('=', 1)
                node, module = _resolve_node_and_playwright()
                cfg = {
                    'base': base,
                    'cookieName': cookie_name,
                    'cookieValue': cookie_value,
                    'module': module,
                    'executable': _resolve_browser_executable() or '',
                }
                proc = subprocess.run(
                    [node, '--input-type=module', '-', json.dumps(cfg)],
                    input=ROUTE_JS,
                    text=True,
                    capture_output=True,
                    cwd=ROOT,
                    timeout=60,
                )
                assert proc.returncode == 0, f'STDOUT:\n{proc.stdout[-1500:]}\nSTDERR:\n{proc.stderr[-1500:]}'
                result_line = next((line for line in proc.stdout.splitlines() if line.startswith('RESULT ')), None)
                assert result_line is not None, f'missing RESULT line:\n{proc.stdout[-1500:]}'
                res = json.loads(result_line[7:])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    # 1. Real StudioApplication run() failure matches server error.message verbatim
    assert res['rawStatus'] == 404
    server_msg = res['rawPayload']['error']['message']
    assert server_msg, 'expected real server Chinese error.message'
    assert res['realRun']['ok'] is False
    real_err = res['realRun']['error']
    assert real_err['status'] == 404
    assert real_err['code'] == 'project_not_found'
    assert real_err['state'] == 'error'
    assert real_err['message'] == '这次没读到，请再试一次'
    assert real_err['told'] == server_msg
    assert real_err['hasTold'] is True and real_err['toldType'] == 'string'

    # Unregistered op
    u_err = res['unknownOp']['error']
    assert u_err['state'] == 'denied' and u_err['status'] == 403 and u_err['told'] == ''

    # 2. Status matrix: told matches and original fields are unchanged
    sr = res['statusResults']
    assert sr['s404']['error'] == {
        'message': '这次没读到，请再试一次', 'state': 'error', 'status': 404,
        'code': 'track_missing', 'told': '这首歌不在音乐库里了，请重新选一首。',
        'hasTold': True, 'toldType': 'string',
    }
    assert sr['s409']['error'] == {
        'message': '内容有变化，请重新读取后再试', 'state': 'conflict', 'status': 409,
        'code': 'job_running', 'runId': 'run-l19-1', 'phase': 'running',
        'told': '上一个任务还在跑，先等它结束。', 'hasTold': True, 'toldType': 'string',
    }
    assert sr['s413']['error'] == {
        'message': '这次没读到，请再试一次', 'state': 'error', 'status': 413,
        'code': 'too_large', 'told': '文件太大了，一次少放几个。',
        'hasTold': True, 'toldType': 'string',
    }
    assert sr['s422']['error'] == {
        'message': '这次没读到，请再试一次', 'state': 'error', 'status': 422,
        'code': 'no_space', 'told': '作品所在盘空间不够了',
        'hasTold': True, 'toldType': 'string',
    }
    assert sr['s500']['error'] == {
        'message': '这次没读到，请再试一次', 'state': 'error', 'status': 500,
        'code': 'internal_error', 'told': '保存没成功，请稍后再试。',
        'hasTold': True, 'toldType': 'string',
    }
    assert sr['s503_offline']['error'] == {
        'message': '制作台停了。填过的都还在，重新打开就接着用。', 'state': 'offline', 'status': 503,
        'code': 'offline', 'told': '归档盘已拔出，插回后再试。',
        'hasTold': True, 'toldType': 'string',
    }
    assert sr['s503_other']['error'] == {
        'message': '这次没读到，请再试一次', 'state': 'error', 'status': 503,
        'code': 'status_unreadable', 'told': '作品状态暂时读不到，请稍后再试。',
        'hasTold': True, 'toldType': 'string',
    }
    assert sr['s503_upstream']['error'] == {
        'message': '策划台连不上，这台电脑上的功能照常', 'state': 'upstream', 'status': 503,
        'code': 'upstream_unavailable', 'told': '策划台暂时连不上。',
        'hasTold': True, 'toldType': 'string',
    }
    assert sr['s403_folder']['error']['state'] == 'denied'
    assert sr['s403_folder']['error']['folder'] == {
        'code': 'folder_denied', 'pathHint': '素材盘', 'message': '系统不让读这个文件夹。',
    }
    assert sr['s403_folder']['error']['told'] == '系统不让读这个文件夹。'
    assert sr['s403_expired']['error']['state'] == 'expired'
    assert sr['s403_expired']['error']['told'] == '请在本机制作台打开后再操作。'

    # 3. 428 click 「先不」 -> cancelled, told === ''
    assert res['sawCancelDialog'] is True
    assert res['s428Cancel']['ok'] is False
    c_err = res['s428Cancel']['error']
    assert c_err['state'] == 'cancelled'
    assert c_err['code'] == 'cancelled'
    assert c_err['message'] == '已取消'
    assert c_err['told'] == ''
    assert c_err['hasTold'] is True and c_err['toldType'] == 'string'

    # 4. 428 approved -> retry fails with 422 -> told preserved
    r422_err = res['s428Retry422']['error']
    assert r422_err['status'] == 422
    assert r422_err['code'] == 'no_space'
    assert r422_err['state'] == 'error'
    assert r422_err['told'] == '作品所在盘空间不够了'

    # 5. 428 approved -> retry 500 -> unknown charge -> told === '' (not undefined)
    unk_err = res['s428Unknown']['error']
    assert unk_err['state'] == 'error'
    assert unk_err['code'] == 'charge_unknown'
    assert unk_err['told'] == ''
    assert unk_err['hasTold'] is True and unk_err['toldType'] == 'string'

    # 6. Bad messages filtered to '' without crashing; safe messages preserved
    br = res['badResults']
    for bad_key in [
        'bad_en', 'bad_abs_users', 'bad_abs_inline', 'bad_abs_root', 'bad_abs_general',
        'bad_tilde', 'bad_backslash', 'bad_win_slash', 'bad_traceback', 'bad_error',
        'bad_exception', 'bad_lower_error', 'bad_snake', 'bad_snake_num', 'bad_over120',
        'bad_no_error', 'bad_html', 'bad_num', 'bad_null', 'bad_array', 'bad_object',
        'bad_whitespace', 'html_200', 'missing_ok_200',
    ]:
        assert br[bad_key]['ok'] is False, bad_key
        err = br[bad_key]['error']
        assert err['told'] == '', (bad_key, err)
        assert err['hasTold'] is True and err['toldType'] == 'string', (bad_key, err)

    assert br['ok_120']['error']['told'] == '盘' * 120
    assert br['ok_slash']['error']['told'] == '请先选好 1/2 段素材再试'
    assert br['html_200']['error']['state'] == 'invalid'
    assert br['missing_ok_200']['error']['state'] == 'invalid'

    # 7. Network abort and timeout -> told === '' (not undefined)
    for key, expected_state in [('offline', 'offline'), ('timeout', 'timeout')]:
        assert res[key]['ok'] is False, key
        err = res[key]['error']
        assert err['state'] == expected_state, (key, err)
        assert err['told'] == '', (key, err)
        assert err['hasTold'] is True and err['toldType'] == 'string', (key, err)

    # 8. Retry after failure & stale earlier request
    assert res['firstRetryFail']['ok'] is False
    assert res['firstRetryFail']['error']['told'] == '归档盘已拔出，插回后再试。'
    assert res['secondRetryOk'] == {'ok': True, 'value': {'ok': True, 'data': {'done': True}}}
    assert res['freshReq'] == {'ok': True, 'value': {'ok': True, 'data': {'fresh': True}}}
    assert res['staleRes']['ok'] is False
    assert res['staleRes']['error']['told'] == '旧请求失败了。'

    # 9. toldOr helper
    assert res['hasToldOr'] is True
    assert res['toldOrResults'] == {
        'present': '归档盘已拔出，插回后再试。',
        'empty': '兜底',
        'spaces': '兜底',
        'missing': '兜底',
        'undef': '兜底',
        'nil': '兜底',
    }

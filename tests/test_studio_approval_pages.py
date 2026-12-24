"""L07 browser and static tests for shared 428 withApproval handling across Studio pages."""
from __future__ import annotations

import base64
from pathlib import Path
import re
import subprocess

from scripts.atomic_write import atomic_write_bytes

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / 'studio' / 'static'


def _extract_glyph_keys() -> set[str]:
    source = (STATIC / 'review-common.js').read_text(encoding='utf-8')
    match = re.search(r'export const glyphs = \{(.*?)\n\};', source, re.S)
    assert match, 'review-common.js must export glyphs map'
    return set(re.findall(r'\b([a-z][a-z0-9_-]*)\s*:', match.group(1)))


def test_all_studio_glyph_names_exist():
    defined = _extract_glyph_keys()
    used: dict[str, set[str]] = {}

    def record(name: str, where: str) -> None:
        used.setdefault(name, set()).add(where)

    for path in sorted(STATIC.rglob('*.js')):
        text = path.read_text(encoding='utf-8')
        rel = str(path.relative_to(ROOT))
        for m in re.finditer(r"""\bglyph\(\s*['"]([a-z][a-z0-9_-]*)['"]\s*\)""", text):
            record(m.group(1), rel)
        for m in re.finditer(r"""\bicon\s*:\s*['"]([a-z][a-z0-9_-]*)['"]""", text):
            record(m.group(1), rel)
        for m in re.finditer(r"""thumbMarkup\([^,\n]+,\s*['"]([a-z][a-z0-9_-]*)['"]""", text):
            record(m.group(1), rel)
        for m in re.finditer(r"""factStrip\(\s*\[(.*?)\]\s*\)""", text, re.S):
            for item in re.finditer(r"""\[\s*['"]([a-z][a-z0-9_-]*)['"]\s*,""", m.group(1)):
                record(item.group(1), rel)
        for m in re.finditer(r"""stepEmpty\([^,]+,\s*\[((?:\[[^[\]]+\]\s*,?\s*)+)\]""", text, re.S):
            for item in re.finditer(r"""\[\s*['"]([a-z][a-z0-9_-]*)['"]\s*,""", m.group(1)):
                record(item.group(1), rel)
        if 'stepEmpty(' in text or 'factStrip(' in text:
            for m in re.finditer(r"""\bconst (?:steps|facts)\s*=[^;]+;""", text):
                for item in re.finditer(r"""\[\s*['"]([a-z][a-z0-9_-]*)['"]\s*,""", m.group(0)):
                    record(item.group(1), rel)

    # Dynamic icon map in desk.js stateBlock
    desk_js = (STATIC / 'ui' / 'desk.js').read_text(encoding='utf-8')
    icon_map = re.search(r'const icon = \{(.*?)\}', desk_js)
    if icon_map:
        for val in re.findall(r":\s*'([a-z][a-z0-9_-]*)'", icon_map.group(1)):
            record(val, 'studio/static/ui/desk.js')
        record('alert', 'studio/static/ui/desk.js')

    missing = {name: sorted(locs) for name, locs in sorted(used.items()) if name not in defined}
    assert not missing, f'missing glyph definitions in review-common.js: {missing}'
    assert 'bot' in defined and 'file' in defined


def test_approval_pages_browser():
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
    assert result.returncode == 0, result.stderr[-2500:]
    out = Path.home() / '.photo-content-os/evidence/pdesk-solid-l07'
    out.mkdir(parents=True, exist_ok=True)
    for line in result.stdout.splitlines():
        if line.startswith('PNG '):
            _, name, png = line.split(' ', 2)
            atomic_write_bytes(out / f'{name}.png', base64.b64decode(png))


BROWSER = r"""
import assert from 'node:assert/strict';
const [module, executable] = process.argv.slice(2);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const origin = 'http://127.0.0.1:8765';

try {
  const page = await browser.newPage({reducedMotion: 'reduce'});
  const errors = [];
  page.on('pageerror', e => { console.error('PAGEERROR:', e.message); errors.push(e.message); });
  page.setDefaultTimeout(7000);

  const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 400"><rect width="800" height="400" fill="#527b88"/><circle cx="580" cy="140" r="74" fill="#f6dc9c"/><path d="M0 400L260 160L500 340L800 210V400Z" fill="#305d59"/></svg>';
  const nowIso = new Date().toISOString();
  const futureIso = new Date(Date.now() + 2 * 3600_000).toISOString();
  const pastIso = new Date(Date.now() - 3600_000).toISOString();

  const sampleDesign = {
    palette: {background: '#f5f6f4', primary: '#173029', accent: '#1f8d96', neutral: '#5f6e6f'},
    typeScale: ['48', '24'],
    motionSummary: '稳步进场',
    bannedShort: ['无花哨闪烁'],
  };

  const state = {
    directPosts: [],
    shotPosts: [],
    cutPosts: [],
    decided: [],
    reopened: 0,
    latestReads: 0,
    workflowPosts: [],
    narrationPosts: [],
    uploadPosts: [],
    jobs: [],
    directMode: 'ok_after_approve',
    decideMode: 'ok',
    approvedKeys: new Set(),
    activeAskId: 'ask-l07-1',
    nextAskId: 'ask-l07-2',
    staleSent: false,
    secondFailed: false,
    stripOnlyThree: false,
  };

  const reset = () => {
    state.directPosts = [];
    state.shotPosts = [];
    state.cutPosts = [];
    state.decided = [];
    state.reopened = 0;
    state.latestReads = 0;
    state.workflowPosts = [];
    state.narrationPosts = [];
    state.uploadPosts = [];
    state.jobs = [];
    state.directMode = 'ok_after_approve';
    state.decideMode = 'ok';
    state.approvedKeys = new Set();
    state.activeAskId = 'ask-l07-1';
    state.nextAskId = 'ask-l07-2';
    state.staleSent = false;
    state.secondFailed = false;
  };

  const makeJob = (id = 'job-1') => ({
    jobId: id,
    status: 'writing',
    kind: 'talk',
    createdAt: nowIso,
    design: {status: 'done', ...sampleDesign},
    narration: {status: 'none'},
    output: {status: 'none', kind: 'silent', durationSeconds: 0, revision: 1},
    shots: [{
      shotId: 's1',
      status: 'written',
      dialogue: '第一句测试口播',
      measuredSeconds: 4,
      currentVersion: 1,
      posterRevision: 1,
      codeChars: 120,
      attempts: 1,
      checks: {errors: [], warnings: []},
      versions: [{version: 1, baseVersion: 0}],
    }],
  });

  const homeSlots = ['asks', 'selection'].map(name => ({screen: 'home', name, module: 'home-asks'}));
  const homeAsks = [
    {
      askId: 'a'.repeat(64),
      actor: 'claude-code',
      op: 'shots.draft',
      targets: [{projectId: 'proj-lake'}],
      revision: 2,
      calls: 24,
      cap: 1.2,
      state: 'pending',
      expiresAt: futureIso,
      title: '给「湖边骑行」挑镜头',
      cover: '/api/review/pieces/proj-lake/media/photo/cover',
    },
    {
      askId: 'b'.repeat(64),
      actor: 'agent',
      op: 'archive.rename',
      targets: [{assetId: 'clip-1'}],
      revision: 1,
      calls: 0,
      cap: 0,
      state: 'pending',
      expiresAt: futureIso,
      title: '整批改名 4 个片段',
    },
    {
      askId: 'c'.repeat(64),
      actor: 'assistant',
      op: 'shots.draft',
      targets: [],
      revision: 1,
      calls: 2,
      cap: 0.4,
      state: 'unreadable',
      expiresAt: futureIso,
    },
  ];
  const homeCards = [
    {
      requestId: 'req-new-1',
      selectionRevision: 1,
      workRevision: 3,
      cardState: 'pending',
      expiresAt: futureIso,
      defaultTitle: '试拍新口播',
      cover: '/api/review/pieces/proj-night/media/photo/cover',
    },
    {
      requestId: 'req-update-1',
      selectionRevision: 2,
      workRevision: 4,
      cardState: 'pending',
      projectId: 'proj-night',
      expectedBinding: {bindingId: 'bind-old-001', bindingGeneration: 2},
      expiresAt: futureIso,
      defaultTitle: '夜景通勤',
    },
    {
      requestId: 'req-expired-1',
      selectionRevision: 1,
      workRevision: 1,
      cardState: 'expired',
      expiresAt: pastIso,
      defaultTitle: '已过期稿子',
    },
  ];

  await page.route('**/*', async r => {
    const url = new URL(r.request().url());
    const {origin: host, pathname: path} = url;
    if (host === 'http://127.0.0.1:9999' && path === '/api/projects/p1/video-workflow') {
      state.workflowPosts.push(r.request().postData());
      return r.fulfill({
        status: 428,
        headers: {'Access-Control-Allow-Origin': origin, 'Access-Control-Allow-Headers': '*'},
        json: {
          ok: false,
          askId: 'ask-wf-1',
          state: 'pending',
          ask: {op: 'runShotSelection', calls: 12, cap: 0.12, expiresAt: Date.now() / 1000 + 600},
          error: {code: 'approval_required', message: 'approval required'},
        },
      });
    }
    if (host === 'http://127.0.0.1:9999' && path === '/api/projects/p1/video-return') {
      state.uploadPosts.push(r.request().postData());
      return r.fulfill({
        headers: {'Access-Control-Allow-Origin': origin, 'Access-Control-Allow-Headers': '*'},
        json: {ok: true, videoHandoff: {uploaded: true}},
      });
    }
    if (host !== origin) {
      errors.push('外部请求: ' + url.href);
      return r.abort();
    }
    if (path === '/_studio/open' && r.request().method() === 'POST') {
      state.reopened += 1;
      return r.fulfill({json: {ok: true}});
    }
    if (path === '/api/bootstrap') {
      return r.fulfill({json: {ok: true, csrfToken: 'test-csrf', projects: []}});
    }
    if (path === '/api/desk/catalog') {
      return r.fulfill({json: {ok: true, operations: [
        {op: 'status', slots: homeSlots},
        {op: 'asks.list'},
        {op: 'asks.decide'},
        {op: 'inbox.list'},
        {op: 'inbox.submit'},
        {op: 'works.list'},
        {op: 'shots.draft'},
      ]}});
    }
    if (path === '/api/desk/run/status') {
      return r.fulfill({json: {
        ok: true,
        data: {
          groups: [
            {id: 'waiting', works: [{
              projectId: 'proj-lake', title: '湖边骑行', videos: 4, photos: 0, versions: 0,
              cover: '/api/review/pieces/proj-lake/media/photo/cover',
              frames: ['/api/review/pieces/proj-lake/media/frame/1'],
              step: 2, next: {screen: 'shots', projectId: 'proj-lake', action: '确认 2 个精选', count: 2},
            }]},
            {id: 'active', works: [{
              projectId: 'proj-night', title: '夜景通勤', videos: 2, photos: 0, versions: 1,
              cover: '/api/review/pieces/proj-night/media/photo/cover',
              step: 5, next: {screen: 'film', projectId: 'proj-night', action: '看成片', count: 0},
            }]},
          ],
          next: {screen: 'shots', projectId: 'proj-lake', action: '确认 2 个精选', count: 2},
          askCount: 4,
          studioRunning: true,
          agentRunning: false,
        },
      }});
    }
    if (path === '/api/desk/run/asks.list') {
      return r.fulfill({json: {ok: true, data: {items: homeAsks}}});
    }
    if (path === '/api/desk/run/inbox.list') {
      return r.fulfill({json: {ok: true, data: {items: state.stripOnlyThree ? [] : homeCards}}});
    }
    if (path === '/api/desk/run/works.list') {
      return r.fulfill({json: {ok: true, data: {works: [
        {projectId: 'proj-lake', revision: 2, title: '湖边骑行', editor: 'concat', connected: true, videos: 4},
        {projectId: 'proj-night', revision: 3, title: '夜景通勤', editor: 'concat', connected: true, videos: 2},
      ]}}});
    }
    if (path === '/api/desk/run/asks.decide' && r.request().method() === 'POST') {
      const body = JSON.parse(r.request().postData() || '{}');
      state.decided.push(body);
      await new Promise(resolve => setTimeout(resolve, 40));
      if (state.decideMode === '403') {
        return r.fulfill({status: 403, json: {ok: false, error: {code: 'browser_required'}}});
      }
      if (state.decideMode === '409_once' && !state.staleSent) {
        state.staleSent = true;
        state.activeAskId = state.nextAskId;
        return r.fulfill({
          status: 409,
          json: {
            ok: false,
            askId: state.nextAskId,
            state: 'pending',
            ask: {op: 'createDirectJob', calls: 12, cap: 2.4, expiresAt: Date.now() / 1000 + 600},
            error: {code: 'ask_changed', message: 'quote changed'},
          },
        });
      }
      if (body.decision === 'approve') {
        state.approvedKeys.add(body.askId);
        return r.fulfill({json: {ok: true, data: {askId: body.askId, state: 'completed'}}});
      }
      return r.fulfill({json: {ok: true, data: {askId: body.askId, state: 'rejected'}}});
    }
    if (path === '/api/projects/p1/direct/jobs/latest') {
      state.latestReads += 1;
      return r.fulfill({json: {ok: true, job: state.jobs[0] || null}});
    }
    if (path === '/api/projects/p1/direct/jobs/job-1') {
      return r.fulfill({json: {ok: true, job: state.jobs[0] || makeJob('job-1')}});
    }
    if (path === '/api/projects/p1/direct/jobs' && r.request().method() === 'POST') {
      const idemKey = r.request().headers()['idempotency-key'] || '';
      const body = r.request().postData() || '';
      state.directPosts.push({idemKey, body});
      await new Promise(resolve => setTimeout(resolve, 40));
      if (!state.approvedKeys.has(state.activeAskId)) {
        return r.fulfill({
          status: 428,
          json: {
            ok: false,
            askId: state.activeAskId,
            state: 'pending',
            ask: {op: 'createDirectJob', calls: null, cap: null, expiresAt: Date.now() / 1000 + 600},
            error: {code: 'approval_required', message: 'need approval'},
          },
        });
      }
      if (state.directMode === 'disconnect_second' && !state.secondFailed) {
        state.secondFailed = true;
        return r.abort('failed');
      }
      const job = makeJob('job-1');
      if (!state.jobs.some(j => j.jobId === job.jobId)) state.jobs.push(job);
      return r.fulfill({json: {ok: true, job}});
    }
    if (path === '/api/projects/p1/direct/jobs/job-1/narration' && r.request().method() === 'POST') {
      state.narrationPosts.push(r.request().headers()['content-type']);
      return r.fulfill({json: {ok: true, job: makeJob('job-1')}});
    }
    if (path === '/api/projects/p1/direct/jobs/job-1/shots/s1/rewrite' && r.request().method() === 'POST') {
      const idemKey = r.request().headers()['idempotency-key'] || '';
      state.shotPosts.push({idemKey, body: r.request().postData()});
      if (!state.approvedKeys.has('ask-shot-1')) {
        return r.fulfill({
          status: 428,
          json: {
            ok: false,
            askId: 'ask-shot-1',
            state: 'pending',
            ask: {op: 'rewriteDirectShot', calls: 1, cap: 0.25, expiresAt: Date.now() / 1000 + 600},
            error: {code: 'approval_required', message: 'need approval'},
          },
        });
      }
      return r.fulfill({json: {ok: true, job: makeJob('job-1')}});
    }
    if (path === '/api/review/pieces/p1/roughcut/transcribe' && r.request().method() === 'POST') {
      const idemKey = r.request().headers()['idempotency-key'] || '';
      state.cutPosts.push({idemKey, body: r.request().postData()});
      return r.fulfill({
        status: 428,
        json: {
          ok: false,
          askId: 'ask-cut-1',
          state: 'pending',
          ask: {op: 'transcribeRoughcutShots', calls: 4, cap: 0.4, expiresAt: Date.now() / 1000 + 600},
          error: {code: 'approval_required', message: 'need approval'},
        },
      });
    }
    if (path === '/api/desk/run/shots.draft' && r.request().method() === 'POST') {
      const idemKey = r.request().headers()['idempotency-key'] || '';
      state.cutPosts.push({idemKey, path, body: r.request().postData()});
      if (!state.approvedKeys.has('ask-desk-1')) {
        return r.fulfill({
          status: 428,
          json: {
            ok: false,
            askId: 'ask-desk-1',
            state: 'pending',
            ask: {op: 'runShotSelection', calls: 148, cap: 1.48, expiresAt: Date.now() / 1000 + 600},
            error: {code: 'approval_required', message: 'need approval'},
          },
        });
      }
      return r.fulfill({json: {ok: true, data: {started: true}}});
    }
    if (path.startsWith('/api/review/pieces/') && path.includes('/media/')) {
      return r.fulfill({contentType: 'image/svg+xml', body: svg});
    }
    if (path.endsWith('/poster.jpg')) {
      return r.fulfill({contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" fill="#527b88"/></svg>'});
    }
    if (path.startsWith('/api/')) {
      return r.fulfill({json: {
        ok: true, csrfToken: 'test-csrf', projects: [],
        settings: {upstream: {upstream_features_available: false}},
        diagnostics: {checks: []}, tasks: [], egress: {state: 'missing'},
      }});
    }
    if (path === '/__harness__') {
      return r.fulfill({
        contentType: 'text/html',
        body: `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
          <link rel="stylesheet" href="/typography-tokens.css"><link rel="stylesheet" href="/styles.css">
          <link rel="stylesheet" href="/direct.css"><link rel="stylesheet" href="/direct-shot-detail.css"></head>
          <body><main class="main" id="main"><header class="topbar"><div><div id="crumb"></div></div><div id="top-actions"></div></header><section id="root"></section></main></body></html>`,
      });
    }
    if (path === '/typography-tokens.css') {
      return r.fulfill({path: 'design/generated/typography-tokens.css'});
    }
    return r.fulfill({path: 'studio/static' + (path === '/' ? '/index.html' : path)});
  });

  const capture = async name => {
    const {width} = page.viewportSize();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `horizontal overflow at ${width} ${name}`);
    const png = await page.screenshot({fullPage: true});
    console.log('PNG', `${width}-${name}`, png.toString('base64'));
  };

  const mountDirectPage = async () => {
    await page.goto(origin + '/__harness__');
    await page.evaluate(async design => {
      const {createDirectView} = await import('/direct-view.js');
      const root = document.querySelector('#root');
      const api = async p => {
        if (p === '/api/bootstrap') return {ok: true, csrfToken: 'test-csrf'};
        if (p === '/api/direct/styles') return {
          ok: true,
          styles: [{projectId: 'p0', jobId: 'j0', title: '样例风格', createdAt: new Date().toISOString(), design}],
          library: [],
        };
        if (p.endsWith('/direct/handoff')) return {ok: true, handoff: null};
        if (p.endsWith('/direct/jobs/latest')) {
          const r = await fetch(p);
          return r.json();
        }
        if (p.includes('/direct/jobs/')) {
          const r = await fetch(p);
          return r.json();
        }
        return {ok: true};
      };
      const view = createDirectView({api, root: () => root, active: () => true, mark: () => {}, go: () => {}});
      window.__directView = view;
      await view.render({id: 'p1', title: '测试作品'}, '<div class="R208-PIECE-tabs"></div>');
    }, sampleDesign);
    const emptyTa = page.locator('textarea[data-empty]');
    await emptyTa.fill('第一句测试口播');
    await page.locator('[data-generate]:not([disabled])').waitFor();
  };

  const dialog = page.locator('dialog[data-design-id="home-approve-desk"]');

  // 0) Home strip screenshots at 1440 and 390 + badge count + glyph checks + 4th card peek & scroll-more button
  for (const width of [1440, 390]) {
    await page.setViewportSize({width, height: width === 390 ? 844 : 900});
    await page.goto(origin + '/?home=' + width + '#view=home');
    await page.locator('[data-design-id="home-asks"] .nods > li').first().waitFor();
    assert.equal(await page.locator('[data-design-id="home-asks"] .nods > li').count(), 6);
    assert.equal(await page.locator('#home-count').textContent(), '6');
    const allIconsOk = await page.locator('[data-design-id="home-asks"] .nods > li svg.ic').evaluateAll(els => els.every(el => el.children.length > 0));
    assert.equal(allIconsOk, true, 'every strip glyph must render SVG paths');
    await capture('home-strip');
    if (width === 1440) {
      const peek = await page.evaluate(() => {
        const list = document.querySelector('[data-design-id="home-asks"] .nods');
        const li4 = list.children[3];
        return Math.round(list.getBoundingClientRect().right - li4.getBoundingClientRect().left);
      });
      assert(peek >= 20 && peek <= 80, `4th card should peek ~40px on right at 1440, got ${peek}px`);
      const moreBtn = page.locator('[data-design-id="home-asks"] [data-scroll-more]');
      await moreBtn.waitFor({state: 'visible'});
      assert.equal((await moreBtn.innerText()).trim(), '往右还有 3 件', 'scroll-more button shows remaining count');
      await moreBtn.click();
      await page.waitForFunction(() => document.querySelector('[data-design-id="home-asks"] .nods').scrollLeft > 0);
      await page.evaluate(() => {
        const list = document.querySelector('[data-design-id="home-asks"] .nods');
        const btn = document.querySelector('[data-design-id="home-asks"] [data-scroll-more]');
        for (let i = 0; i < 4 && !btn.hidden; i++) {
          list.scrollLeft = list.scrollWidth;
          list.dispatchEvent(new Event('scroll'));
        }
      });
      await moreBtn.waitFor({state: 'hidden'});
      assert.equal(await moreBtn.isVisible(), false, 'scroll-more button hides at end');
      // Home dialog padding click must NOT close dialog
      await page.evaluate(() => { document.querySelector('[data-design-id="home-asks"] .nods').scrollLeft = 0; });
      await page.locator('[data-open-ask="ask:' + 'a'.repeat(64) + '"]').click();
      const homeAskDlg = page.locator('dialog[data-design-id="home-approve"]');
      await homeAskDlg.waitFor();
      const hBox = await homeAskDlg.boundingBox();
      await page.mouse.click(hBox.x + 8, hBox.y + 8);
      assert.equal(await homeAskDlg.isVisible(), true, 'clicking home dialog padding must keep dialog open');
      await page.keyboard.press('Escape');
      await homeAskDlg.waitFor({state: 'detached'});
      // With <= 3 cards, scroll-more button must not appear
      state.stripOnlyThree = true;
      await page.goto(origin + '/?home=3cards#view=home');
      await page.locator('[data-design-id="home-asks"] .nods > li').first().waitFor();
      assert.equal(await page.locator('[data-design-id="home-asks"] .nods > li').count(), 3);
      assert.equal(await page.locator('[data-design-id="home-asks"] [data-scroll-more]').isVisible(), false, '<=3 cards must hide scroll-more button');
      state.stripOnlyThree = false;
    } else {
      assert.equal(await page.locator('[data-design-id="home-asks"] [data-scroll-more]').isVisible(), false, 'mobile must hide scroll-more button');
    }
  }

  // 1) Direct page: click [data-generate] -> dialog opens (cap=null, calls=null) -> 1440 & 390 screenshots -> double click [data-start] -> single job created with same Idempotency-Key
  reset();
  await page.setViewportSize({width: 1440, height: 900});
  await mountDirectPage();
  await page.locator('[data-generate]').click();
  await dialog.waitFor();
  const directText = await dialog.innerText();
  assert(directText.includes('开始之前，先跟你说一声'), 'self-triggered modal shows user-facing eyebrow');
  assert(!directText.includes('本机助手想做这件事'), 'self-triggered modal must not blame 本机助手');
  assert(directText.includes('直出'), 'direct title shown');
  assert(directText.includes('会花钱，多少现在算不出来'), 'null cap must not say 不花钱');
  assert(!directText.includes('不花钱'), 'null cap must not say 不花钱');
  assert(directText.includes('直出，请模型写每一镜'), 'null calls copy for direct');
  const botSvgAttrs = await dialog.locator('.by svg').evaluate(el => ({
    fill: el.getAttribute('fill'),
    stroke: el.getAttribute('stroke'),
    strokeWidth: el.getAttribute('stroke-width'),
    strokeLinecap: el.getAttribute('stroke-linecap'),
    strokeLinejoin: el.getAttribute('stroke-linejoin'),
  }));
  assert.deepEqual(botSvgAttrs, {
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: '2',
    strokeLinecap: 'round',
    strokeLinejoin: 'round',
  }, 'BOT_ICON svg must carry inline stroke attributes');
  // Clicking padding inside the approval dialog must NOT close it or send reject
  const dBox = await dialog.boundingBox();
  await page.mouse.click(dBox.x + 8, dBox.y + 8);
  assert.equal(await dialog.isVisible(), true, 'clicking approval dialog padding must keep dialog open');
  assert.equal(state.decided.length, 0, 'clicking approval dialog padding must not send reject');
  await capture('approval-dialog');

  await page.setViewportSize({width: 390, height: 844});
  await capture('approval-dialog');

  await page.setViewportSize({width: 1440, height: 900});
  await dialog.locator('[data-start]').evaluate(b => { b.click(); b.click(); });
  await dialog.waitFor({state: 'detached'});
  assert.equal(state.jobs.length, 1, 'only one direct job created');
  assert.equal(state.decided.length, 1, 'double click start must decide once');
  assert.equal(state.decided[0].decision, 'approve');
  assert.equal(state.directPosts.length, 2, 'initial 428 + single retry');
  assert.ok(state.directPosts[0].idemKey, 'Idempotency-Key required');
  assert.equal(state.directPosts[0].idemKey, state.directPosts[1].idemKey, 'retry must reuse exact Idempotency-Key');

  // 2) Direct page: click [data-generate] -> click [data-cancel] (先不) -> reject sent, no job created, no error shown on page
  reset();
  await mountDirectPage();
  await page.locator('[data-generate]').click();
  await dialog.waitFor();
  await dialog.locator('[data-cancel]').click();
  await dialog.waitFor({state: 'detached'});
  assert.equal(state.jobs.length, 0, 'cancel must not create job');
  assert.equal(state.decided.length, 1);
  assert.equal(state.decided[0].decision, 'reject');
  assert.equal(state.directPosts.length, 1, 'cancel must not retry');
  assert.equal(await page.locator('[data-message]').innerText().then(t => t.trim()), '', 'cancel must not show page error');

  // 3) Double click [data-generate] on Direct page -> only ONE dialog, ONE decide, ONE job
  reset();
  await mountDirectPage();
  await page.locator('[data-generate]').evaluate(b => { b.click(); b.click(); });
  await dialog.waitFor();
  assert.equal(await page.locator('dialog[data-design-id="home-approve-desk"]').count(), 1, 'double click must open only one dialog');
  await dialog.locator('[data-start]').click();
  await dialog.waitFor({state: 'detached'});
  assert.equal(state.jobs.length, 1, 'double click must create only one job');
  assert.equal(state.decided.length, 1, 'double click must decide only once');

  // 4) 409 quote changed on Direct page -> stay open, show 内容或价钱变了 + updated quote, require second click
  reset();
  state.decideMode = '409_once';
  await mountDirectPage();
  await page.locator('[data-generate]').click();
  await dialog.waitFor();
  await dialog.locator('[data-start]').click();
  await dialog.locator('.notice.is-warn').waitFor();
  const staleText = await dialog.innerText();
  assert(staleText.includes('内容或价钱变了'), '409 notice shown');
  assert(staleText.includes('2.4 元'), 'updated cap shown');
  assert(staleText.includes('12 次调用'), 'updated calls shown');
  assert.equal(state.directPosts.length, 1, '409 must not auto-retry');
  assert.equal(state.decided.length, 1, '409 must not auto-approve new quote');
  await dialog.locator('[data-start]').click();
  await dialog.waitFor({state: 'detached'});
  assert.equal(state.jobs.length, 1);
  assert.equal(state.decided[1].askId, 'ask-l07-2');
  assert.equal(state.directPosts.length, 2);
  assert.equal(state.directPosts[0].idemKey, state.directPosts[1].idemKey);

  // 5) 403 decide on Direct page -> 要从制作台打开的页面里点 + 重新打开 POST /_studio/open
  reset();
  state.decideMode = '403';
  await mountDirectPage();
  await page.locator('[data-generate]').click();
  await dialog.waitFor();
  await dialog.locator('[data-start]').click();
  await dialog.locator('[data-reopen]').waitFor();
  assert((await dialog.innerText()).includes('要从制作台打开的页面里点'));
  await dialog.locator('[data-reopen]').click();
  await page.waitForFunction(() => document.querySelector('dialog .notice.is-ok') !== null);
  assert.equal(state.reopened, 1, 'reopen button must POST /_studio/open');
  await dialog.locator('[data-cancel]').click();
  await dialog.waitFor({state: 'detached'});
  assert.equal(state.jobs.length, 0);

  // 6) Second request disconnects on Direct page -> 不知道做没做成，先看看 + 重新读取, NO auto-retry
  reset();
  state.directMode = 'disconnect_second';
  await mountDirectPage();
  const readsBefore = state.latestReads;
  await page.locator('[data-generate]').click();
  await dialog.waitFor();
  await dialog.locator('[data-start]').click();
  await dialog.locator('[data-reload]').waitFor();
  assert((await dialog.innerText()).includes('不知道做没做成，先看看'));
  assert.equal(state.directPosts.length, 2, 'must not auto-retry after second request disconnects');
  await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname === '/api/projects/p1/direct/jobs/latest'),
    dialog.locator('[data-reload]').click(),
  ]);
  await dialog.waitFor({state: 'detached'});
  assert(state.latestReads > readsBefore, 'reload button must trigger reread');

  // 7) desk.js request() numeric quote check (shots.draft, 148 calls, 1.48 cap)
  reset();
  await page.goto(origin + '/__harness__');
  await page.evaluate(async () => {
    const {configureDesk, request} = await import('/ui/desk.js');
    configureDesk('test-csrf', [{op: 'asks.decide'}, {op: 'shots.draft'}]);
    window.__deskPromise = request('/api/desk/run/shots.draft', {method: 'POST', body: {projectId: 'p1'}});
  });
  await dialog.waitFor();
  const dText = await dialog.innerText();
  assert(dText.includes('挑镜头'));
  assert(dText.includes('最多 1.48 元，到上限会停下来再问你'));
  assert(dText.includes('挑镜头，约 148 次调用'));
  assert(dText.includes('只写挑选建议，原片和你选过的都不动'));
  await dialog.locator('[data-start]').click();
  await dialog.waitFor({state: 'detached'});
  const deskResult = await page.evaluate(() => window.__deskPromise);
  assert.equal(deskResult.ok, true);
  assert.equal(state.cutPosts.length, 2);
  assert.equal(state.cutPosts[0].idemKey, state.cutPosts[1].idemKey);

  // 8) video-actions.js cross-origin editor port -> throws 请回制作台确认; upload skips approval
  reset();
  const wfRes = await page.evaluate(async () => {
    const {videoActions} = await import('/video-actions.js');
    const data = {identity: 'id-1', projectRevision: 1};
    const actions = videoActions({projectId: 'p1', csrf: 'test-csrf', photoOrigin: 'http://127.0.0.1:9999', getData: () => data});
    let err = null;
    try { await actions.command('open'); } catch (e) { err = {message: e.message, code: e.code}; }
    await actions.upload(new Blob(['video'], {type: 'video/mp4'}));
    return {err, uploaded: data.uploaded};
  });
  assert.equal(wfRes.err?.message, '请回制作台确认');
  assert.equal(wfRes.err?.code, 'approval_required');
  assert.equal(wfRes.uploaded, true);
  assert.equal(state.uploadPosts.length, 1);

  // 9) direct-shot-detail.js mutate uses withApproval via real click on [data-revise]
  reset();
  await page.evaluate(async () => {
    const {renderShotDetail} = await import('/direct-shot-detail.js');
    const host = document.querySelector('#root');
    host.innerHTML = '';
    const job = {
      jobId: 'job-1', status: 'ready', kind: 'talk',
      design: {status: 'done', palette: []},
      output: {status: 'none', kind: 'silent', durationSeconds: 0, revision: 1},
      shots: [{shotId: 's1', status: 'failed', dialogue: '一句', measuredSeconds: 3, currentVersion: 1, posterRevision: 1, codeChars: 10, attempts: 1, versions: [{version: 1, baseVersion: 0}]}],
    };
    renderShotDetail(host, {
      job, shot: job.shots[0], projectId: 'p1',
      api: async p => p === '/api/bootstrap' ? {ok: true, csrfToken: 'test-csrf'} : {ok: true},
      onRewrite: () => {}, loadPromo: async () => ({}), pickerHost: host,
    });
    host.querySelector('[data-revise]').click();
  });
  await dialog.waitFor();
  assert((await dialog.innerText()).includes('重写这一镜'));
  await dialog.locator('[data-start]').click();
  await dialog.waitFor({state: 'detached'});
  assert.equal(state.shotPosts.length, 2);
  assert.equal(state.shotPosts[0].idemKey, state.shotPosts[1].idemKey);

  // 10) review-cut.js exports & roughcut transcribe cancel path
  reset();
  await page.evaluate(async () => {
    const {createCutView} = await import('/review-cut.js');
    const host = document.querySelector('#root');
    host.innerHTML = '';
    window.__cutErrors = [];
    window.__cutView = createCutView({
      root: () => host,
      state: {csrf: 'test-csrf'},
      active: () => true,
      mark: () => {},
      notice: (m, bad) => { if (bad) window.__cutErrors.push(m); },
      go: () => {},
    });
    const {withApproval} = await import('/ui/approval.js');
    window.__cutReq = withApproval(
      key => fetch('/api/review/pieces/p1/roughcut/transcribe', {
        method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-Content-OS-CSRF': 'test-csrf', 'Idempotency-Key': key},
        body: '{}',
      }),
      {csrf: 'test-csrf'},
    ).then(() => null, e => ({code: e.code}));
  });
  await dialog.waitFor();
  assert((await dialog.innerText()).includes('取声并转写'));
  await dialog.locator('[data-cancel]').click();
  await dialog.waitFor({state: 'detached'});
  const cutRes = await page.evaluate(async () => ({res: await window.__cutReq, errors: window.__cutErrors}));
  assert.equal(cutRes.res.code, 'cancelled');
  assert.deepEqual(cutRes.errors, []);

  assert.deepEqual(errors, [], 'no page errors or external requests');
} finally {
  await browser.close();
}
"""

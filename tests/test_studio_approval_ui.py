"""H05 browser tests for home-asks strip, approval dialogs, B10 missing media, and states."""
import base64
import json
import os
from pathlib import Path
import subprocess

from scripts.atomic_write import atomic_write_bytes


def test_home_asks_and_approval_browser(capsys):
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    node, module = _resolve_node_and_playwright()
    result = subprocess.run(
        [node, '--input-type=module', '-', module, _resolve_browser_executable() or ''],
        input=BROWSER,
        text=True,
        capture_output=True,
        cwd=Path(__file__).resolve().parents[1],
        timeout=120,
    )
    assert result.returncode == 0, result.stderr[-2500:]
    out = Path.home() / '.photo-content-os/evidence/pdesk-solid-h05'
    l26_out = Path.home() / '.photo-content-os/evidence/pdesk-l26'
    out.mkdir(parents=True, exist_ok=True)
    l26_out.mkdir(parents=True, exist_ok=True)
    for line in result.stdout.splitlines():
        if line.startswith('PNG '):
            _, name, png = line.split(' ', 2)
            target = l26_out if name.startswith('l26-') else out
            atomic_write_bytes(target / f'{name}.png', base64.b64decode(png))
    if os.getenv('STUDIO_HOME_CAPTURE') == '1':
        with capsys.disabled():
            print('\nH05-PNG ' + result.stdout.replace('\n', '|'), flush=True)


BROWSER = r"""
import assert from 'node:assert/strict';
const [module, executable] = process.argv.slice(2);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const origin = 'http://127.0.0.1:8765';

try {
  const page = await browser.newPage({reducedMotion: 'reduce'});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.setDefaultTimeout(7000);

  const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 400"><rect width="800" height="400" fill="#527b88"/><circle cx="580" cy="140" r="74" fill="#f6dc9c"/><path d="M0 400L260 160L500 340L800 210V400Z" fill="#305d59"/></svg>';
  const future = new Date(Date.now() + 2 * 3600_000).toISOString();
  const past = new Date(Date.now() - 3600_000).toISOString();

  const state = {
    asksMode: 'ok',
    inboxMode: 'ok',
    releaseDelay: null,
    require428: false,
    mediaReadyForNew: false,
    submitReturn: null,
    createdProjects: [],
    submitted: [],
    decided: [],
    asks: [],
    cards: [],
    works: [],
    pendingApprovalAskId: null,
  };

  const resetBase = () => {
    state.asksMode = 'ok';
    state.inboxMode = 'ok';
    state.releaseDelay = null;
    state.require428 = false;
    state.mediaReadyForNew = false;
    state.submitReturn = null;
    state.createdProjects = [];
    state.submitted = [];
    state.decided = [];
    state.pendingApprovalAskId = null;
    state.works = [
      {projectId: 'proj-lake', revision: 2, title: '湖边骑行', editor: 'concat', sourceMode: 'workspace', connected: true, videos: 4},
      {projectId: 'proj-night', revision: 3, title: '夜景通勤', editor: 'concat', sourceMode: 'workspace', connected: true, videos: 2},
    ];
    state.asks = [
      {
        askId: 'a'.repeat(64),
        actor: 'claude-code',
        op: 'shots.draft',
        targets: [{projectId: 'proj-lake'}],
        revision: 2,
        calls: 24,
        cap: 1.2,
        state: 'pending',
        expiresAt: future,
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
        expiresAt: future,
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
        expiresAt: future,
      },
    ];
    state.cards = [
      {
        requestId: 'req-new-1',
        selectionRevision: 1,
        workRevision: 3,
        cardState: 'pending',
        expiresAt: future,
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
        expiresAt: future,
        defaultTitle: '夜景通勤',
      },
      {
        requestId: 'req-expired-1',
        selectionRevision: 1,
        workRevision: 1,
        cardState: 'expired',
        expiresAt: past,
        defaultTitle: '已过期稿子',
      },
    ];
  };

  const slots = ['asks', 'selection'].map(name => ({screen: 'home', name, module: 'home-asks'}));
  const statusPayload = () => ({
    ok: true,
    data: {
      groups: [
        {
          id: 'waiting',
          works: [{
            projectId: 'proj-lake',
            title: '湖边骑行',
            videos: 4,
            photos: 0,
            versions: 0,
            cover: '/api/review/pieces/proj-lake/media/photo/cover',
            frames: ['/api/review/pieces/proj-lake/media/frame/1'],
            step: 2,
            next: {screen: 'shots', projectId: 'proj-lake', action: '确认 2 个精选', count: 2},
          }],
        },
        {
          id: 'active',
          works: [{
            projectId: 'proj-night',
            title: '夜景通勤',
            videos: 2,
            photos: 0,
            versions: 1,
            cover: '/api/review/pieces/proj-night/media/photo/cover',
            step: 5,
            next: {screen: 'film', projectId: 'proj-night', action: '看成片', count: 0},
          }],
        },
      ],
      next: {screen: 'shots', projectId: 'proj-lake', action: '确认 2 个精选', count: 2},
      askCount: 4,
      studioRunning: true,
      agentRunning: false,
    },
  });

  await page.route('**/*', async r => {
    const {origin: host, pathname: path} = new URL(r.request().url());
    if (host !== origin) {
      errors.push('外部请求: ' + path);
      return r.abort();
    }
    if (path === '/api/desk/catalog') {
      return r.fulfill({
        json: {
          ok: true,
          operations: [
            {op: 'status', slots},
            {op: 'asks.list'},
            {op: 'asks.decide'},
            {op: 'inbox.list'},
            {op: 'inbox.submit'},
            {op: 'works.list'},
          ],
        },
      });
    }
    if (path === '/api/desk/run/status') {
      return r.fulfill({json: statusPayload()});
    }
    if (path === '/api/desk/run/asks.list') {
      if (state.asksMode === 'wait') await new Promise(resolve => { state.releaseDelay = resolve; });
      if (state.asksMode === 'error') return r.fulfill({status: 503, json: {ok: false, error: {code: 'ask_unreadable'}}});
      if (state.asksMode === 'denied') return r.fulfill({status: 403, json: {ok: false, error: {code: 'folder_denied'}}});
      if (state.asksMode === 'offline') return r.abort();
      if (state.asksMode === 'empty') return r.fulfill({json: {ok: true, data: {items: []}}});
      return r.fulfill({json: {ok: true, data: {items: state.asks}}});
    }
    if (path === '/api/desk/run/inbox.list') {
      if (state.inboxMode === 'error') return r.fulfill({status: 503, json: {ok: false, error: {code: 'selection_unreadable'}}});
      if (state.inboxMode === 'denied') return r.fulfill({status: 403, json: {ok: false, error: {code: 'folder_denied'}}});
      if (state.inboxMode === 'offline') return r.abort();
      if (state.inboxMode === 'empty') return r.fulfill({json: {ok: true, data: {items: []}}});
      return r.fulfill({json: {ok: true, data: {items: state.cards}}});
    }
    if (path === '/api/desk/run/works.list') {
      return r.fulfill({json: {ok: true, data: {works: state.works, defaultTitle: null}}});
    }
    if (path === '/api/desk/run/asks.decide') {
      const body = JSON.parse(r.request().postData() || '{}');
      state.decided.push(body);
      await new Promise(resolve => setTimeout(resolve, 60));
      if (body.askId === state.pendingApprovalAskId && body.decision === 'approve') {
        state.asks = state.asks.map(a => a.askId === body.askId ? {...a, state: 'completed'} : a);
        const card = state.cards.find(c => c.requestId === 'req-update-1');
        if (card) card.cardState = 'awaitingAck';
        return r.fulfill({json: {ok: true, data: {askId: body.askId, state: 'completed', executionId: 'exec-1'}}});
      }
      const nextState = body.decision === 'reject' ? 'rejected' : 'completed';
      state.asks = state.asks.map(a => a.askId === body.askId ? {...a, state: nextState} : a);
      return r.fulfill({json: {ok: true, data: {askId: body.askId, state: nextState}}});
    }
    if (path === '/api/desk/run/inbox.submit') {
      const body = JSON.parse(r.request().postData() || '{}');
      const idemKey = r.request().headers()['idempotency-key'];
      state.submitted.push({body, idemKey});
      await new Promise(resolve => setTimeout(resolve, 50));
      if (state.submitReturn) {
        const res = state.submitReturn;
        state.submitReturn = null;
        return r.fulfill(res);
      }
      if (state.require428 && body.requestId === 'req-update-1') {
        const askId = 'd'.repeat(64);
        state.pendingApprovalAskId = askId;
        if (!state.asks.some(a => a.askId === askId)) {
          state.asks.push({
            askId,
            actor: 'browser',
            op: 'inbox.submit',
            targets: ['req-update-1'],
            revision: body.selectionRevision,
            calls: 0,
            cap: 0,
            state: 'pending',
            expiresAt: future,
          });
        }
        return r.fulfill({status: 428, json: {ok: false, askId, state: 'pending', error: {code: 'approval_required'}}});
      }
      if (!body.projectId && !state.mediaReadyForNew) {
        return r.fulfill({status: 422, json: {ok: false, error: {code: 'video_source_unavailable'}}});
      }
      if (!body.projectId && state.mediaReadyForNew) {
        if (!state.createdProjects.includes(body.requestId)) {
          state.createdProjects.push(body.requestId);
        }
      }
      const card = state.cards.find(c => c.requestId === body.requestId);
      if (card) {
        card.cardState = 'awaitingAck';
        if (body.projectId) card.projectId = body.projectId;
      }
      return r.fulfill({json: {ok: true, data: {requestId: body.requestId, cardState: 'awaitingAck'}}});
    }
    if (path.startsWith('/api/review/pieces/')) {
      return r.fulfill({contentType: 'image/svg+xml', body: svg});
    }
    if (path.startsWith('/api/')) {
      return r.fulfill({json: {ok: true, csrfToken: 'test-csrf', projects: [],
        settings: {upstream: {upstream_features_available: false}}, diagnostics: {checks: []}, tasks: [], egress: {state: 'missing'}}});
    }
    if (path === '/pages/inbox.js') {
      return r.fulfill({contentType: 'text/javascript', body: `export function mount(ctx){ ctx.root.innerHTML='<output data-inbox-mounted>'+JSON.stringify({screen:ctx.screen,projectId:ctx.projectId})+'</output>'; }`});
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

  // 1) Layout check across 1440 / 1710 / 390 with 6 cards (>3 horizontally scrollable, no wrap on desktop, stacked on mobile)
  resetBase();
  for (const width of [1440, 1710, 390]) {
    await page.setViewportSize({width, height: width === 390 ? 844 : 900});
    await page.goto(origin + '/?w=' + width + '#view=home');
    await page.locator('[data-design-id="home-asks"] .nods > li').first().waitFor();
    assert.equal(await page.locator('[data-slot="selection"] .home-asks').count(), 0, 'selection slot must not duplicate strip');
    // No inline approve/reject buttons in the strip!
    const stripText = await page.locator('[data-design-id="home-asks"]').innerText();
    assert(!stripText.includes('可以'), 'no inline approve button in strip');
    assert(!stripText.includes('不行'), 'no inline reject button in strip');
    assert.equal(await page.locator('[data-design-id="home-asks"] .nods > li').count(), 6);
    assert.equal(await page.locator('#home-count').textContent(), '6', 'sidebar badge must match strip card count');
    const allStripIconsHavePaths = await page.locator('[data-design-id="home-asks"] .nods > li svg.ic').evaluateAll(els => els.every(el => el.children.length > 0));
    assert.equal(allStripIconsHavePaths, true, 'every strip glyph icon must render non-empty SVG paths');
    assert.equal(stripText.includes('一条确认记录读不到'), true, 'unreadable card title updated');
    assert.equal(stripText.includes('没有执行，点开看看'), true, 'unreadable card note updated');
    if (width >= 1440) {
      const scrollInfo = await page.locator('[data-design-id="home-asks"] .nods').evaluate(el => {
        const tops = [...el.children].map(li => Math.round(li.getBoundingClientRect().top));
        return {scrollWidth: el.scrollWidth, clientWidth: el.clientWidth, uniqueTops: new Set(tops).size};
      });
      assert.equal(scrollInfo.uniqueTops, 1, `desktop items must stay on one row at ${width}`);
      assert(scrollInfo.scrollWidth > scrollInfo.clientWidth, `>3 items must scroll horizontally at ${width}`);
    } else {
      const tops = await page.locator('[data-design-id="home-asks"] .nods > li').evaluateAll(els => els.map(el => Math.round(el.getBoundingClientRect().top)));
      assert(new Set(tops).size === 6, 'mobile items must stack vertically');
    }
    await capture('strip');
  }

  // 2) Single-use ask: approve double-click sends only ONE request; reject sends zero execution
  await page.setViewportSize({width: 1440, height: 900});
  resetBase();
  await page.goto(origin + '/?case=asks#view=home');
  await page.locator('[data-open-ask="ask:' + 'a'.repeat(64) + '"]').click();
  const askDialog = page.locator('dialog[data-design-id="home-approve"]');
  await askDialog.waitFor();
  const dialogText = await askDialog.innerText();
  assert(dialogText.includes('Claude Code 想做这件事'), 'actor label has space before 想做这件事');
  assert(dialogText.includes('1.2 元'), 'cost cap shown');
  assert(dialogText.includes('24 次'), 'call count shown');
  assert(dialogText.includes('原片和你选过的都不动'), 'scope shown');
  assert(await askDialog.locator('.by svg.ic > *').count() > 0, 'bot glyph rendered in dialog');
  await capture('approve-dialog');
  // Double click approve quickly
  await askDialog.locator('[data-approve]').evaluate(btn => { btn.click(); btn.click(); });
  await askDialog.waitFor({state: 'detached'});
  assert.equal(state.decided.length, 1, 'double click must only submit once');
  assert.equal(state.decided[0].decision, 'approve');

  // Reject second ask
  await page.locator('[data-open-ask="ask:' + 'b'.repeat(64) + '"]').click();
  await askDialog.waitFor();
  await askDialog.locator('[data-reject]').click();
  await askDialog.waitFor({state: 'detached'});
  assert.equal(state.decided.length, 2);
  assert.equal(state.decided[1].decision, 'reject');
  assert.equal(await page.locator('[data-ask-id="' + 'a'.repeat(64) + '"]').count(), 0, 'completed ask leaves home-asks');
  assert.equal(await page.locator('[data-ask-id="' + 'b'.repeat(64) + '"]').count(), 0, 'rejected ask leaves home-asks');
  assert.equal(await page.locator('[data-design-id="home-asks"] .nods > li').count(), 4);
  assert.equal(await page.locator('#home-count').textContent(), '4', 'badge drops after approve and reject');

  // Unreadable ask (BE-11)
  await page.locator('[data-open-ask="ask:' + 'c'.repeat(64) + '"]').click();
  await askDialog.waitFor();
  assert.equal(await askDialog.locator('[data-approve]').count(), 0, 'unreadable ask must not allow approve');
  assert((await askDialog.innerText()).includes('读不到'));
  await page.keyboard.press('Escape');
  await askDialog.waitFor({state: 'detached'});

  // 2b) cap=null shows unknown cost (never 不花钱), while cap=0 shows 不花钱
  resetBase();
  state.asks = [
    {askId: 'e'.repeat(64), actor: 'claude-code', op: 'createDirectJob', targets: [], revision: 1, calls: null, cap: null, state: 'pending', expiresAt: future},
    {askId: 'f'.repeat(64), actor: 'agent', op: 'archive.rename', targets: [], revision: 1, calls: 0, cap: 0, state: 'pending', expiresAt: future},
  ];
  state.cards = [];
  await page.goto(origin + '/?case=cap-null#view=home');
  await page.locator('[data-open-ask="ask:' + 'e'.repeat(64) + '"]').click();
  await askDialog.waitFor();
  const nullCapText = await askDialog.innerText();
  assert(nullCapText.includes('会花钱，多少现在算不出来'), 'cap=null must say unknown cost');
  assert(!nullCapText.includes('不花钱'), 'cap=null must not say 不花钱');
  assert(nullCapText.includes('直出，请模型写每一镜'), 'calls=null shows direct work text');
  await page.keyboard.press('Escape');
  await askDialog.waitFor({state: 'detached'});

  await page.locator('[data-open-ask="ask:' + 'f'.repeat(64) + '"]').click();
  await askDialog.waitFor();
  assert((await askDialog.innerText()).includes('不花钱'), 'cap=0 explicitly says 不花钱');
  await page.keyboard.press('Escape');
  await askDialog.waitFor({state: 'detached'});

  // 3) B10 Test 1: New work without media -> do NOT create work, card stays, shows 先放素材 + 去整理台
  resetBase();
  state.mediaReadyForNew = false;
  await page.goto(origin + '/?case=b10-missing#view=home');
  await page.locator('[data-open-ask="selection:req-new-1"]').click();
  const deskDialog = page.locator('dialog[data-design-id="home-approve-desk"]');
  await deskDialog.waitFor();
  await deskDialog.locator('[data-target]').selectOption('__new__');
  await deskDialog.locator('[data-title]').fill('合成新口播');
  const deskDialogText = await deskDialog.innerText();
  assert(!deskDialogText.includes('剪辑\n') && !deskDialogText.includes('素材\n'), 'selection dialog drops vague 剪辑/素材 rows');
  assert(await deskDialog.locator('.by svg.ic > *').count() > 0, 'file glyph rendered in selection dialog');
  const labelStyle = await deskDialog.evaluate(() => {
    const label = document.querySelector('dialog[data-design-id="home-approve-desk"] label[data-field]');
    const input = document.querySelector('dialog[data-design-id="home-approve-desk"] input[data-title]');
    const gap = Math.round(input.getBoundingClientRect().top - label.getBoundingClientRect().bottom);
    return {gap, weight: getComputedStyle(input).fontWeight};
  });
  assert(labelStyle.gap >= 8, `title label must sit at least 8px above input, got ${labelStyle.gap}`);
  assert.equal(labelStyle.weight, '400', 'title input text must not be bold');
  await capture('approve-desk-dialog');
  await deskDialog.locator('[data-confirm]').click();
  await deskDialog.locator('[data-go-inbox]').waitFor();
  assert((await deskDialog.innerText()).includes('先放素材'));
  assert.equal(state.createdProjects.length, 0, 'must not create project when media missing');
  assert.equal(await page.locator('[data-ask-id="req-new-1"]').count(), 1, 'card must stay after missing media');
  await deskDialog.locator('[data-go-inbox]').click();
  await page.locator('[data-inbox-mounted]').waitFor();

  // 4) B10 Test 2: After media is placed, same card confirms and creates ONLY ONE work (double click safe)
  state.submitted = [];
  state.mediaReadyForNew = true;
  await page.goto(origin + '/?case=b10-ready#view=home');
  await page.locator('[data-open-ask="selection:req-new-1"]').click();
  await deskDialog.waitFor();
  await deskDialog.locator('[data-target]').selectOption('__new__');
  await deskDialog.locator('[data-title]').fill('合成新口播');
  await deskDialog.locator('[data-confirm]').evaluate(btn => { btn.click(); btn.click(); });
  await deskDialog.waitFor({state: 'detached'});
  assert.equal(state.createdProjects.length, 1, 'must create exactly one project');
  assert.equal(state.submitted.length, 1, 'double click must send only one submit');
  const cardTextAfter = await page.locator('[data-ask-id="req-new-1"]').innerText();
  assert(cardTextAfter.includes('等待回执'), 'must show awaitingAck, not confirmed before receipt');
  assert(!cardTextAfter.includes('放好了'));

  // 5) Offline / reload preserves awaitingAck; receipt transitions to 放好了
  await page.goto(origin + '/?case=reload-ack#view=home');
  await page.locator('[data-ask-id="req-new-1"]').waitFor();
  assert((await page.locator('[data-ask-id="req-new-1"]').innerText()).includes('等待回执'));
  const targetCard = state.cards.find(c => c.requestId === 'req-new-1');
  targetCard.cardState = 'confirmed';
  targetCard.bindingId = 'bind-new-001';
  targetCard.bindingGeneration = 1;
  await page.goto(origin + '/?case=confirmed#view=home');
  await page.locator('[data-design-id="home-asks"] .nods > li').first().waitFor();
  assert.equal(await page.locator('[data-ask-id="req-new-1"]').count(), 0, 'confirmed card leaves home-asks');
  assert.equal(await page.locator('[data-design-id="home-asks"] .nods > li').count(), 5);
  assert.equal(await page.locator('#home-count').textContent(), '5', 'badge drops after card is confirmed');

  // 6) Existing binding update sends expectedBinding + 428 approval_required handshake
  resetBase();
  state.require428 = true;
  await page.goto(origin + '/?case=update428#view=home');
  await page.locator('[data-open-ask="selection:req-update-1"]').click();
  await deskDialog.waitFor();
  assert((await deskDialog.innerText()).includes('更新已有绑定'));
  await deskDialog.locator('[data-confirm]').click();
  await deskDialog.waitFor({state: 'detached'});
  assert.equal(state.submitted[0].body.expectedBinding.bindingId, 'bind-old-001');
  assert.equal(state.submitted[0].body.expectedBinding.bindingGeneration, 2);
  assert.equal(state.decided.length, 1, '428 must trigger single-use asks.decide');
  assert((await page.locator('[data-ask-id="req-update-1"]').innerText()).includes('等待回执'));

  // 7) 409 video_identity_stale keeps card visible without leaking English error codes
  resetBase();
  state.submitReturn = {status: 409, json: {ok: false, error: {code: 'video_identity_stale'}}};
  await page.goto(origin + '/?case=stale#view=home');
  await page.locator('[data-open-ask="selection:req-update-1"]').click();
  await deskDialog.waitFor();
  await deskDialog.locator('[data-confirm]').click();
  await deskDialog.locator('.notice.is-warn').waitFor();
  const staleText = await deskDialog.innerText();
  assert(staleText.includes('内容或绑定已经变化'));
  assert(!staleText.includes('video_identity_stale'), 'must not leak error code');
  await page.keyboard.press('Escape');

  // 8) Expired card stays visible and has 重新要一张
  await page.locator('[data-open-ask="selection:req-expired-1"]').click();
  await deskDialog.waitFor();
  assert(await deskDialog.locator('[data-rerequest]').isVisible());
  await deskDialog.locator('[data-rerequest]').click();
  await deskDialog.locator('.notice.is-warn').waitFor();
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('[data-ask-id="req-expired-1"]').count(), 1, 'expired card must not disappear');

  // 9) Five states: empty, error (unreadable + partial), denied, offline
  state.asksMode = 'empty';
  state.inboxMode = 'empty';
  await page.goto(origin + '/?case=empty#view=home');
  await page.locator('[data-design-id="home-next"]').waitFor();
  assert.equal(await page.locator('[data-design-id="home-asks"]').count(), 0, 'empty strip hides cleanly');

  state.asksMode = 'error';
  state.inboxMode = 'error';
  await page.goto(origin + '/?case=err#view=home');
  await page.locator('[data-design-id="home-asks"] [data-design-state="error"]').waitFor();
  assert((await page.locator('[data-design-id="home-asks"]').innerText()).includes('作品照常能打开'));
  await capture('state-error');

  state.asksMode = 'ok';
  state.inboxMode = 'error';
  await page.goto(origin + '/?case=partial#view=home');
  await page.locator('[data-design-id="home-asks"] .partial-note').waitFor();
  assert((await page.locator('[data-design-id="home-asks"]').innerText()).includes('给「湖边骑行」挑镜头'));

  state.asksMode = 'denied';
  state.inboxMode = 'denied';
  await page.goto(origin + '/?case=denied#view=home');
  await page.locator('[data-design-id="home-asks"] [data-design-state="denied"]').waitFor();

  state.asksMode = 'offline';
  state.inboxMode = 'offline';
  await page.goto(origin + '/?case=offline#view=home');
  await page.locator('#offline').waitFor();

  // 10) L26: direct no-video option in selection dialog + 3 states x 2 viewports (2x DPR)
  for (const [w, h] of [[1594, 884], [390, 844]]) {
    resetBase();
    state.works.push({projectId: 'proj-empty', revision: 1, title: '空文件夹作品', editor: 'concat', sourceMode: 'workspace', connected: true, videos: 0});
    const ctx2x = await browser.newContext({viewport: {width: w, height: h}, deviceScaleFactor: 2, reducedMotion: 'reduce'});
    const p2 = await ctx2x.newPage();
    p2.on('pageerror', e => errors.push(e.message));
    await p2.route('http://127.0.0.1:8765/**', async r => {
      const url = new URL(r.request().url());
      const path = url.pathname;
      if (path === '/api/desk/catalog') {
        return r.fulfill({json: {ok: true, operations: [
          {op: 'status', slots},
          {op: 'asks.list'},
          {op: 'asks.decide'},
          {op: 'inbox.list'},
          {op: 'inbox.submit'},
          {op: 'works.list'},
        ]}});
      }
      if (path === '/api/desk/run/status') return r.fulfill({json: statusPayload()});
      if (path === '/api/desk/run/asks.list') return r.fulfill({json: {ok: true, data: {items: state.asks}}});
      if (path === '/api/desk/run/inbox.list') return r.fulfill({json: {ok: true, data: {items: state.cards}}});
      if (path === '/api/desk/run/works.list') return r.fulfill({json: {ok: true, data: {works: state.works, defaultTitle: null}}});
      if (path === '/api/desk/run/inbox.submit') {
        const body = JSON.parse(r.request().postData() || '{}');
        state.submitted.push({body, idemKey: r.request().headers()['idempotency-key']});
        return r.fulfill({json: {ok: true, data: {requestId: body.requestId, cardState: 'awaitingAck'}}});
      }
      if (path.startsWith('/api/review/pieces/')) return r.fulfill({contentType: 'image/svg+xml', body: svg});
      if (path.startsWith('/api/')) return r.fulfill({json: {ok: true, csrfToken: 'test-csrf', projects: [], settings: {upstream: {upstream_features_available: false}}, diagnostics: {checks: []}, tasks: [], egress: {state: 'missing'}}});
      if (path === '/typography-tokens.css') return r.fulfill({path: 'design/generated/typography-tokens.css'});
      return r.fulfill({path: 'studio/static' + (path === '/' ? '/index.html' : path)});
    });
    const shoot = async tag => {
      assert(await p2.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `overflow at ${w} ${tag}`);
      const png = await p2.screenshot({fullPage: false});
      console.log('PNG', `l26-${tag}-${w}`, png.toString('base64'));
    };
    await p2.goto(origin + `/?case=l26-${w}#view=home`);
    await p2.locator('[data-open-ask="selection:req-new-1"]').click();
    const dlg = p2.locator('dialog[data-design-id="home-approve-desk"]');
    await dlg.waitFor();

    // State 1: has video (default unchecked, no hint)
    await dlg.locator('[data-target]').selectOption('proj-lake');
    const cb = dlg.locator('[data-no-video]');
    assert.equal(await cb.isChecked(), false, 'no-video checkbox must default unchecked');
    assert.equal(await dlg.locator('[data-no-video-hint]').count(), 0, 'no empty hint when work has videos');
    assert((await dlg.innerText()).includes('脚本直出，不用录像'));
    await shoot('has-video');

    // State 2: no video (shows hint + checkbox + go-inbox)
    await dlg.locator('[data-target]').selectOption('proj-empty');
    assert.equal(await dlg.locator('[data-no-video-hint]').isVisible(), true);
    assert((await dlg.locator('[data-no-video-hint]').innerText()).includes('这件作品里还没有录像'));
    assert.equal(await dlg.locator('[data-no-video]').isChecked(), false);
    assert.equal(await dlg.locator('[data-go-inbox]').isVisible(), true);
    await shoot('no-video');

    // State 3: checked no-video (switches button to 放进去)
    await dlg.locator('[data-no-video]').check();
    assert.equal(await dlg.locator('[data-no-video]').isChecked(), true);
    assert.equal(await dlg.locator('[data-confirm]').isVisible(), true);
    assert.equal(await dlg.locator('[data-no-video-hint]').isVisible(), true);
    await shoot('checked-no-video');

    // Switching target resets checkbox back to unchecked
    await dlg.locator('[data-target]').selectOption('proj-lake');
    assert.equal(await dlg.locator('[data-no-video]').isChecked(), false, 'switching work must reset no-video checkbox');

    if (w === 1594) {
      // Submitting with no-video checked sends takes: []
      state.submitted = [];
      await dlg.locator('[data-target]').selectOption('proj-empty');
      await dlg.locator('[data-no-video]').check();
      await dlg.locator('[data-confirm]').click();
      await dlg.waitFor({state: 'detached'});
      assert.equal(state.submitted.length, 1);
      assert.deepEqual(state.submitted[0].body.takes, [], 'checked no-video must submit takes: []');
    }
    await ctx2x.close();
  }

  assert.deepEqual(errors, [], 'no page errors or external requests');
} finally {
  await browser.close();
}
"""

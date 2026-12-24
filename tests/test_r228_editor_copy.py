"""R228 editor preference projection and frontend regression gate."""
import hashlib
import http.client
import json
from pathlib import Path
import shutil
import subprocess
import threading
from http.server import ThreadingHTTPServer

import pytest

from studio.project_store import ProjectStore
from studio.server import StudioApplication


def test_editor_copy_frontend():
    subprocess.run([shutil.which('node'), str(Path(__file__).with_suffix('.mjs'))], check=True)


@pytest.fixture
def application(tmp_path):
    app = StudioApplication(ProjectStore(tmp_path / 'state'))
    project = app.store.create_project(title='校园')
    yield app, project['id']
    app.review_jobs.close()


def choice_path(app, identity):
    return app.settings_dir / 'video-editors' / (hashlib.sha256(identity.encode()).hexdigest() + '.json')


def test_catalog_choice_projection_and_live_update(application):
    app, identity = application
    def choice():
        return app.review_catalog_projection()['pieces'][0]['editorChoice']
    assert choice() == {'editor': 'otio_kdenlive', 'method': 'external', 'revision': 1}
    app.video_editor_choice(identity, {'editor': 'chatcut', 'revision': 1})
    assert choice()['editor'] == 'chatcut'
    assert str(app.settings_dir) not in json.dumps(app.review_catalog_projection())
    app.video_editor_choice(identity, {'editor': 'openfilm', 'revision': 2})
    assert choice()['editor'] == 'openfilm'


@pytest.mark.parametrize('raw', ['{', '[]', '{}', 'null', '{"editor":"other","revision":1}', '{"editor":"chatcut","revision":true}', '{"editor":"chatcut","revision":1,"method":"other"}'])
def test_unreadable_choice_not_default(application, raw):
    app, identity = application
    path = choice_path(app, identity)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw)
    item = app.review_catalog_projection()['pieces'][0]
    assert item['editorChoice'] == {'error': {'code': 'editor_choice_unreadable', 'message': '无法读取本机记录'}}
    assert item['title'] == '校园'
    assert str(path) not in json.dumps(item)


def test_catalog_does_not_reload_store_per_choice(application, monkeypatch):
    app, _ = application
    app.store.create_project(title='另一件作品')
    def unexpected(*args):
        pytest.fail('catalog choices must reuse the validated project list')
    monkeypatch.setattr(app.store, 'get_project', unexpected)
    assert len(app.review_catalog_projection()['pieces']) == 2


def test_choice_projection_excludes_private_extra_keys(application):
    app, identity = application
    path = choice_path(app, identity)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'editor': 'chatcut', 'revision': 1, 'localPath': str(app.settings_dir)}))
    assert app.review_catalog_projection()['pieces'][0]['editorChoice'] == {'editor': 'chatcut', 'method': 'external', 'revision': 1}


def test_unreadable_choice_directory_and_broken_link(application):
    app, identity = application
    path = choice_path(app, identity)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.mkdir()
    assert 'error' in app.review_catalog_projection()['pieces'][0]['editorChoice']
    path.rmdir()
    path.symlink_to(path.parent / 'absent')
    assert 'error' in app.review_catalog_projection()['pieces'][0]['editorChoice']


def test_catalog_http_exposes_choice(application):
    app, identity = application
    app.video_editor_choice(identity, {'editor': 'chatcut', 'revision': 1})
    server = ThreadingHTTPServer(('127.0.0.1', 0), app.handler())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection(*server.server_address)
        conn.request('GET', '/api/review/catalog')
        response = conn.getresponse()
        data = json.loads(response.read())
        conn.close()
        assert response.status == 200
        assert data['pieces'][0]['editorChoice']['editor'] == 'chatcut'
        assert str(app.settings_dir) not in json.dumps(data)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_h02_legacy_copy_and_h01_formatter_contract():
    static_dir = Path(__file__).resolve().parents[1] / 'studio/static'
    script = r'''
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const staticDir = process.argv[1];
const read = name => fs.readFileSync(path.join(staticDir, name), 'utf8');
const moduleUrl = code => 'data:text/javascript;base64,' + Buffer.from(code).toString('base64');

const legacyNames = ['review-common.js', 'handoff.js', 'review-view.js', 'review-music.js'];
for (const name of legacyNames) {
  const src = read(name);
  for (const forbidden of ['MediaClaw', 'Photo Studio', '上游中台', '上游账号', '网页中台', '在 Studio 里', '回到 Studio', 'Studio 会检查', 'zh-TW', 'hour12:false', 'hour12: false']) {
    assert.ok(!src.includes(forbidden), `${name} still contains ${forbidden}`);
  }
}
assert.ok(read('review-view.js').includes('formatTime'));
assert.ok(read('review-music.js').includes('formatTime'));
assert.ok(!read('review-music.js').includes('${esc(code)}'));
assert.ok(!read('review-music.js').includes('D(m.platform)'));
assert.ok(read('handoff.js').includes('data.mediaUrl'));
assert.ok(read('handoff.js').includes('data.photoOrigin'));
assert.ok(read('handoff.js').includes('data.agent?.lastSeenAt'));
assert.ok(read('review-view.js').includes('state.planningSource'));

const sharedCommonUrl = moduleUrl(read('review-common.js'));
const common = await import(sharedCommonUrl);
for (const name of ['review-common.js', 'handoff.js', 'review-music.js']) {
  const src = read(name);
  assert.ok(!src.includes('defaultFormatTime'), `${name} still defines defaultFormatTime`);
  assert.ok(!src.includes('agentSeenTime'), `${name} still defines agentSeenTime`);
}
assert.ok(read('review-common.js').includes('export const isBlank'));
assert.ok(read('review-common.js').includes('export function formatTime'));
assert.ok(read('review-common.js').includes('export function checkedTime'));
assert.ok(!read('handoff.js').includes('const isBlank'));
assert.ok(!read('review-music.js').includes('const isBlank'));
assert.ok(!/^\s*import\b/m.test(read('review-common.js')), 'review-common.js must stay leaf module with no imports');
assert.ok(read('ui/desk.js').includes("from '/review-common.js'"));
assert.ok(read('ui/desk.js').includes('export {formatTime}'));
assert.ok(!read('ui/desk.js').includes('export function formatTime'));
assert.ok(read('handoff.js').includes("import {checkedTime, formatTime} from './review-common.js'"));
assert.ok(read('review-music.js').includes("import {isBlank} from '/review-common.js'"));
assert.equal(common.isBlank(null), true);
assert.equal(common.isBlank('   '), true);
assert.equal(common.isBlank('ok'), false);
const formatterCalls = [];
const h01FormatTime = (value, options = {}) => {
  formatterCalls.push([value, options]);
  const d = new Date(value);
  if (value == null || value === '' || Number.isNaN(d.valueOf())) return '时间未知';
  return d.toLocaleString('zh-CN', {hourCycle: 'h23', ...options});
};

const now = new Date(2026, 11, 24, 18, 0, 0);
const fmt = iso => common.checkedTime(iso, now, h01FormatTime);
assert.equal(fmt(null), '');
assert.equal(fmt(undefined), '');
assert.equal(fmt(''), '');
assert.equal(fmt('   '), '');
for (const bad of ['invalid_date', 'not-a-date', '2026-99-99', true, false, {}, [], new Date(NaN)]) {
  assert.equal(fmt(bad), '时间未知', `expected 时间未知 for ${String(bad)}`);
}
const todayMidnight = fmt(new Date(2026, 11, 24, 0, 5, 0).toISOString());
assert.equal(todayMidnight, '今天 00:05');
const crossDay = fmt(new Date(2026, 11, 23, 9, 5, 0).toISOString());
assert.equal(crossDay, '12月23日 09:05');
const crossYear = fmt(new Date(2025, 11, 31, 23, 59, 0).toISOString());
assert.equal(crossYear, '2025年12月31日 23:59');
assert.ok(formatterCalls.length >= 3);

assert.equal(common.deliveryLabel(null), '暂无记录');
assert.equal(common.deliveryLabel(undefined), '暂无记录');
assert.equal(common.deliveryLabel(''), '暂无记录');
assert.equal(common.deliveryLabel('   '), '暂无记录');
const warnings = [];
assert.equal(common.deliveryLabel('not_started', m => warnings.push(m)), '还没开始');
assert.equal(warnings.length, 0);
assert.equal(common.deliveryLabel('weird_state', m => warnings.push(m)), '状态未知');
assert.equal(warnings.length, 1);
assert.equal(common.mediaSummary(null), '还没有素材');

const {renderHandoff} = await import(moduleUrl(read('handoff.js').replace("'./review-common.js'", JSON.stringify(sharedCommonUrl))));
globalThis.location = {origin: 'http://127.0.0.1:8765'};
globalThis.window = {addEventListener() {}, removeEventListener() {}};
const makeTarget = () => {
  const nodes = new Map();
  return {
    innerHTML: '',
    querySelector(sel) {
      if (sel === '.interaction-note') {
        if (!nodes.has(sel)) nodes.set(sel, {textContent: ''});
        return nodes.get(sel);
      }
      if (sel === '[data-method]') return null;
      return null;
    },
    querySelectorAll(sel) {
      if (!nodes.has(sel)) nodes.set(sel, []);
      return nodes.get(sel);
    },
  };
};
const handoffCalls = [];
const handoffFormatTime = (v, o) => {
  handoffCalls.push(v);
  return h01FormatTime(v, o);
};
const baseData = {
  state: 'ready',
  title: 'MediaClaw 评测标题保留',
  sourceDuration: 60,
  mediaUrl: 'http://127.0.0.1:9000/works/1',
  choice: {method: 'external', editor: 'otio_kdenlive'},
  editors: [{id: 'otio_kdenlive', display_name: 'Kdenlive', capabilities: {read_back: true}, probe: {installed: true, runnable: true, version: '1.0'}}],
  tools: {chatcut: {}},
  agent: {name: '本机', lastSeenAt: new Date(2026, 11, 23, 9, 5, 0).toISOString()},
  suggestions: [],
  animations: [],
  materials: [],
  shots: [],
  scriptAlignment: {mode: 'script', script_version: 2, alignment_rate: null},
};
const target = makeTarget();
const actions = {photoOrigin: 'http://127.0.0.1:8765', now, formatTime: handoffFormatTime};
renderHandoff(target, structuredClone(baseData), {photoOrigin: 'http://127.0.0.1:8765', now});
assert.ok(target.innerHTML.includes('12月23日 09:05'));
renderHandoff(target, structuredClone(baseData), actions);
assert.ok(target.innerHTML.includes('MediaClaw 评测标题保留'));
assert.ok(target.innerHTML.includes('来自 策划台'));
assert.ok(target.innerHTML.includes('回到策划台作品'));
assert.ok(target.innerHTML.includes('<b>制作台</b>'));
assert.ok(!target.innerHTML.includes('Photo Studio'));
assert.ok(!target.innerHTML.includes('NaN%'));
assert.ok(target.innerHTML.includes('12月23日'));
assert.ok(handoffCalls.length >= 1);

const badAgent = structuredClone(baseData);
badAgent.agent = {name: '', lastSeenAt: 'not-a-date'};
renderHandoff(target, badAgent, actions);
assert.ok(target.innerHTML.includes('data-design-data="device.name/lastSeenAt">时间未知</span>'));
assert.ok(!target.innerHTML.includes('> · 时间未知<'));

const emptyAgent = structuredClone(baseData);
emptyAgent.agent = {name: '', lastSeenAt: ''};
renderHandoff(target, emptyAgent, actions);
assert.ok(target.innerHTML.includes('data-design-data="device.name/lastSeenAt"></span>'));

const unknownMethod = structuredClone(baseData);
unknownMethod.choice = {method: 'legacy_unknown', editor: 'otio_kdenlive'};
renderHandoff(target, unknownMethod, actions);
assert.ok(target.innerHTML.includes('来自 策划台'));

const guideData = structuredClone(baseData);
guideData.choice = {method: 'guide', editor: 'otio_kdenlive'};
renderHandoff(target, guideData, actions);
assert.ok(target.innerHTML.includes('来自 策划台'));
assert.ok(target.innerHTML.includes('回到策划台作品'));

const returnedData = structuredClone(baseData);
returnedData.state = 'returned';
returnedData.candidate = {status: 'candidate', durationSeconds: 60, frameCount: 1800};
renderHandoff(target, returnedData, actions);
assert.ok(target.innerHTML.includes('在策划台看候选'));

const invalidDateNotice = structuredClone(baseData);
const noticeEl = {textContent: ''};
const saveBtn = {dataset: {op: 'save'}, onclick: null};
const failTarget = {
  innerHTML: '',
  querySelector(sel) { return sel === '.interaction-note' ? noticeEl : null; },
  querySelectorAll(sel) {
    if (sel === '[data-op]') return [saveBtn];
    return [];
  },
};
renderHandoff(failTarget, invalidDateNotice, {
  ...actions,
  command: async () => { throw Object.assign(new Error('invalid_date'), {code: 'invalid_date'}); },
});
saveBtn.onclick();
await new Promise(r => setImmediate(r));
assert.ok(!noticeEl.textContent.includes('invalid_date'));
assert.ok(noticeEl.textContent.includes('时间'));

const stubComponentsUrl = moduleUrl(`
  export const stepEmpty = () => '';
  export const factStrip = () => '';
  export const statusBadge = label => label;
  export const statTiles = () => '';
  export const stageTrack = () => '';
  export const mediaMeta = () => '';
  export const formatRepairNote = raw => raw ? 'REPAIRED:' + raw : '';
  export const formatTime = (value, options = {}) => {
    globalThis.__h01MusicCalls.push([value, options]);
    const d = new Date(value);
    if (value == null || value === '' || Number.isNaN(d.valueOf())) return '时间未知';
    return d.toLocaleString('zh-CN', {hourCycle: 'h23', ...options});
  };
`);
const stubBeatMapUrl = moduleUrl(`
  export const mountBeatMap = () => ({setTime(){}, destroy(){}});
  export const waveHeights = () => [];
  export const beatMetrics = () => ({bpm: 120, meter: 4});
  export const sectionAt = () => null;
  export const barAt = () => 0;
  export const formatBeatTime = () => '0:00';
`);
globalThis.__h01MusicCalls = [];
const musicSrc = read('review-music.js')
  .replace("'/components.js'", JSON.stringify(stubComponentsUrl))
  .replace("'/review-common.js'", JSON.stringify(sharedCommonUrl))
  .replace("'/beat-map.js'", JSON.stringify(stubBeatMapUrl));
const {createMusicView} = await import(moduleUrl(musicSrc));
const musicRoot = {innerHTML: '', classList: {add(){}}};
const musicElements = new Map();
const musicPlayer = {dataset: {}, paused: true, pause(){ this.paused = true; }, currentTime: 0};
const makeMusicEl = () => {
  const attrs = new Map();
  return {
    textContent: '',
    value: '',
    addEventListener(){},
    insertBefore(){},
    querySelector: () => null,
    setAttribute(k, v){ attrs.set(k, String(v)); },
    getAttribute(k){ return attrs.get(k); },
  };
};
globalThis.requestAnimationFrame = () => 1;
globalThis.cancelAnimationFrame = () => {};
globalThis.document = {
  createElement: () => ({className: '', innerHTML: ''}),
  querySelector: sel => {
    if (sel === '#music-player') return musicPlayer;
    if (!musicElements.has(sel)) musicElements.set(sel, makeMusicEl());
    return musicElements.get(sel);
  },
  querySelectorAll: () => [],
};
const musicView = createMusicView({
  api: async () => ({
    tracks: [
      {file_sha256: 't1', title: '曲目一', artist: '', platform: 'unknown_vendor', duration_seconds: 120, imported_at: '2026-12-24T00:05:00+08:00', beat: {status: 'failed', failure: {code: 'raw_secret_code'}}, tags: {status: 'done'}},
      {file_sha256: 't2', title: '曲目二', artist: '', platform: '', duration_seconds: 60, imported_at: '', beat: {status: 'done', beats: [0,0.5], downbeats: [0]}, tags: {status: 'done'}},
      {file_sha256: 't3', title: '曲目三', artist: '', platform: 'qishui', duration_seconds: 60, imported_at: 'not-a-date', beat: {status: 'done', beats: [0,0.5], downbeats: [0]}, tags: {status: 'done'}},
    ],
    taxonomy: {sections: [], tag_categories: [], display: {filter_order: [], panel_order: [], row: [], panel_title: ''}},
  }),
  notice(){}, root: () => musicRoot, top(){}, mark(){},
  D: v => String(v ?? ''), esc: v => String(v ?? ''), button: () => '', active: () => true,
});
await musicView.render();
const musicToggle = musicElements.get('[data-toggle-music]');
assert.equal(musicToggle.getAttribute('aria-label'), '播放');
assert.equal(musicToggle.textContent, '▶');
musicPlayer.dataset.id = 't1';
musicPlayer.paused = false;
musicPlayer.onplay();
assert.equal(musicToggle.getAttribute('aria-label'), '暂停');
assert.equal(musicToggle.textContent, '❚❚');
musicPlayer.paused = true;
musicPlayer.onpause();
assert.equal(musicToggle.getAttribute('aria-label'), '播放');
assert.equal(musicToggle.textContent, '▶');
musicView.stopPolling();
assert.ok(musicRoot.innerHTML.includes('未知来源'));
assert.ok(!musicRoot.innerHTML.includes('unknown_vendor'));
assert.ok(!musicRoot.innerHTML.includes('undefined'));
assert.ok(musicRoot.innerHTML.includes('暂无记录'));
assert.ok(musicRoot.innerHTML.includes('时间未知'));
assert.ok(!musicRoot.innerHTML.includes('raw_secret_code'));
assert.ok(globalThis.__h01MusicCalls.length >= 2);
assert.ok(globalThis.__h01MusicCalls.some(([, opts]) => opts.hour === '2-digit' && !('hour12' in opts)));

const emptyModuleUrl = moduleUrl(`
  export const createWorkDeleteView = () => ({picking: () => false, leave(){}, card: () => '', projects: async () => {}, project(){}, recent: async () => {}});
  export const createShotView = () => ({stop(){}, render: async () => {}});
  export const seconds = n => String(n);
  export const createDirectView = () => ({stop(){}, render: async () => {}});
  export const createCutView = () => ({stop(){}, render: async () => {}});
  export const createMusicView = () => ({stopPolling(){}, render: async () => {}});
`);
const commonUrl = moduleUrl(read('review-common.js'));
const viewSrc = read('review-view.js')
  .replace("'/review-delete.js'", JSON.stringify(emptyModuleUrl))
  .replace("'/review-shots.js'", JSON.stringify(emptyModuleUrl))
  .replace("'/direct-view.js'", JSON.stringify(emptyModuleUrl))
  .replace("'/review-cut.js'", JSON.stringify(emptyModuleUrl))
  .replace("'/review-music.js'", JSON.stringify(emptyModuleUrl))
  .replace("'/components.js'", JSON.stringify(stubComponentsUrl))
  .replace("'/review-common.js'", JSON.stringify(commonUrl));
const {createStudio} = await import(moduleUrl(viewSrc));
const dom = new Map();
const getEl = sel => {
  if (!dom.has(sel)) dom.set(sel, {innerHTML: '', textContent: '', hidden: false, dataset: {}, classList: {add(){}, remove(){}, toggle(){}}, style: {setProperty(){}}, parentElement: {dataset: {}}, querySelector: () => null, querySelectorAll: () => [], addEventListener(){}, click(){}, pause(){}});
  return dom.get(sel);
};
globalThis.document = {querySelector: getEl, querySelectorAll: () => [], addEventListener(){}};
globalThis.location = {hash: '#view=settings&tab=account', pathname: '/app/settings'};
globalThis.window = {addEventListener(){}};
const studioState = {
  settings: {upstream: {upstream_features_available: false}},
  settingsError: '',
  diagnostics: {checked_at: '', checks: [{id: 'concat', status: 'ready', summary: 'Concat', repair: 'concat_app_unavailable'}]},
};
let planningSourcePayload = {workRevision: 3};
const studio = createStudio({
  state: studioState,
  api: async path => {
    if (path.startsWith('/api/review/catalog')) return {groups: [{id: 'g1', title: '测试组', count: 1, pieces: []}], pieces: [{id: 'p1', title: '测试作品', group_id: 'g1', outputs: [], videos: 0, photos: 0}]};
    if (path.startsWith('/api/diagnostics')) return {diagnostics: studioState.diagnostics};
    if (path.startsWith('/api/review/music-settings')) return {egress: {state: 'absent'}};
    if (path.startsWith('/api/projects/')) return {project: {id: 'p1', revision: 1}, planningSource: planningSourcePayload};
    return {};
  },
  notice(){}, openProjectDialog(){}, openSurface(){}, renderProject(){}, renderInbox(){},
  loadLibrary: async () => {}, loadInboxPlan: async () => {}, loadDeleteRecommendations: async () => {},
  mountProjectSelections: () => () => {},
});
await studio.start();
await new Promise(r => setTimeout(r, 20));
assert.equal(getEl('#upstream-state').textContent, '策划台未连接');
assert.ok(getEl('#review-screen').innerHTML.includes('策划台账号'));
assert.ok(getEl('#review-screen').innerHTML.includes('打开策划台'));
assert.ok(!getEl('#review-screen').innerHTML.includes('上游中台'));
assert.ok(!getEl('#review-screen').innerHTML.includes('网页中台'));

globalThis.location.hash = '#view=settings&tab=doctor';
studio.go({view: 'settings', tab: 'doctor'});
await new Promise(r => setTimeout(r, 20));
assert.ok(getEl('#review-screen').innerHTML.includes('暂无检查时间'));
assert.ok(getEl('#review-screen').innerHTML.includes('REPAIRED:concat_app_unavailable'));

const prevCalls = globalThis.__h01MusicCalls.length;
studioState.diagnostics.checked_at = new Date().toISOString();
studio.go({view: 'settings', tab: 'doctor'});
await new Promise(r => setTimeout(r, 20));
assert.ok(getEl('#review-screen').innerHTML.includes('今天 '));
assert.ok(globalThis.__h01MusicCalls.length > prevCalls);

studioState.diagnostics.checked_at = 'invalid_date';
studio.go({view: 'settings', tab: 'doctor'});
await new Promise(r => setTimeout(r, 20));
const plain = html => html.replace(/<[^>]*>/g, '');
assert.ok(plain(getEl('#review-screen').innerHTML).includes('时间未知 检查'));
assert.ok(!getEl('#review-screen').innerHTML.includes('NaN'));

studioState.settings.upstream = null;
studio.go({view: 'settings', tab: 'doctor'});
await new Promise(r => setTimeout(r, 20));
assert.equal(getEl('#upstream-state').textContent, '无法读取本机记录');

studioState.settings.upstream = {upstream_features_available: true};
studio.go({view: 'settings', tab: 'doctor'});
await new Promise(r => setTimeout(r, 20));
assert.equal(getEl('#upstream-state').textContent, '策划台已连接');

globalThis.location.hash = '#view=piece&piece=p1&ptab=script';
studio.go({view: 'piece', piece: 'p1', ptab: 'script'});
await new Promise(r => setTimeout(r, 20));
assert.ok(getEl('#screen-sub').innerHTML.includes('来自策划台 · 第 3 版'));

globalThis.location.hash = '#view=piece&piece=p1&ptab=direct';
studio.go({view: 'piece', piece: 'p1', ptab: 'direct'});
await new Promise(r => setTimeout(r, 20));
assert.ok(getEl('#screen-sub').innerHTML.includes('来自策划台 · 第 3 版'));

planningSourcePayload = {};
studio.go({view: 'piece', piece: 'p1', ptab: 'direct'});
await new Promise(r => setTimeout(r, 20));
assert.ok(getEl('#screen-sub').innerHTML.includes('来自策划台'));

console.log('PASS H02 legacy copy, aliases, dates, and H01 formatter');
'''
    result = subprocess.run([shutil.which('node'), '--input-type=module', '-e', script, str(static_dir)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr + result.stdout


"""H04 status projection and the home page mounted in H01's real shell."""
import base64
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.atomic_write import atomic_write_bytes, atomic_write_text
from studio.desk.approvals import request_ask
from studio.desk.cli import command_spec
from studio.desk.registry import Registry
from studio.settings import work_status as home


def piece(pid, videos=0, status='not_started', **fields):
    return dict(id=pid, title='试拍 ' + pid, photos=0, videos=videos, versions=0,
                pending=status == 'review', status=status, **fields)


@pytest.fixture
def desk(tmp_path, monkeypatch):
    registry = Registry()
    home.register(registry)
    assert command_spec(registry.catalog()['operations'][0])['command'] == 'status'
    app = Mock(store=SimpleNamespace(state_dir=tmp_path))
    app.review_catalog_projection.return_value = {'pieces': []}
    app.project_selection.list_cards.return_value = []
    monkeypatch.setattr(home, 'device_status', lambda root: {'running': False})
    return app, lambda: registry.dispatch(SimpleNamespace(app=app), 'status', {})


def test_status_uses_current_work_and_only_one_step_per_project(desk):
    app, read = desk
    pieces = [piece('甲'), piece('乙', 3), piece('丙', 4, 'review'), piece('丁', 2, 'running'),
              piece('戊'), piece('己'), piece('庚', 2, 'confirmed')]
    pieces[1]['versions'] = 2
    app.review_catalog_projection.return_value = {'pieces': pieces}
    app.project_selection.list_cards.return_value = [dict(requestId='draft', cardState='confirmed', projectId='己')]
    app.video_handoff_projection.return_value = dict(state='returned', candidate={'status': 'candidate'})
    app.media_review.shots.side_effect = lambda pid: dict(
        progress={'status': 'running'} if pid == '丁' else None, confirmed=False, partial=False,
        selected=['one', 'one', 'two'], shots=[dict(id='one', status='selected',
            frames=['/api/review/pieces/sample/media/frame/one-0'])])
    status, body = read()
    assert status == 200, body
    data = body['data']
    assert data['studioRunning'] and not data['agentRunning']
    assert [g['id'] for g in data['groups']] == ['waiting', 'active', 'empty']
    works = [work for group in data['groups'] for work in group['works']]
    assert [w['projectId'] for w in works] == list('丙己乙丁庚甲戊')
    assert [w['next']['screen'] for w in works] == ['shots', 'edit', 'film', 'shots', 'cut', 'shots', 'shots']
    assert data['next'] == works[0]['next']
    assert data['next']['count'] == 2
    assert works[0]['cover'] == works[0]['frames'][0]
    assert works[3]['next']['count'] == 0
    assert app.media_review.shots.call_count == 2
    app.video_handoff_projection.assert_called_once_with('己')


def test_pending_union_uses_the_frozen_request_and_refuses_unreadable_files(desk, tmp_path):
    app, read = desk
    request_ask(tmp_path, actor='test', op='shots.draft', targets=[{'requestId': 'first'}],
                digest='digest', revision=1, key='one', calls=1, cap=2)
    app.project_selection.list_cards.return_value = [
        dict(requestId='first', cardState='pending'), dict(requestId='second', cardState='pending')]
    assert read()[1]['data']['askCount'] == 2
    atomic_write_text(tmp_path / 'asks' / 'broken.json', '{')
    assert read() == (503, {'ok': False, 'error': {'code': 'status_unreadable'}})


def test_status_distinguishes_empty_denied_and_broken_data(desk):
    app, read = desk
    assert read()[1]['data']['groups'] == []
    app.review_catalog_projection.return_value = {'pieces': [piece('甲')]}
    assert read()[1]['data']['next'] is None
    app.review_catalog_projection.side_effect = PermissionError('private')
    assert read() == (403, {'ok': False, 'error': {'code': 'folder_denied'}})
    app.review_catalog_projection.side_effect = None
    app.review_catalog_projection.return_value = {'pieces': [piece('甲', 1, 'review')]}
    app.media_review.shots.return_value = dict(confirmed=False, selected=None, partial=False, progress=None)
    assert read() == (503, {'ok': False, 'error': {'code': 'status_unreadable'}})
    app.review_catalog_projection.return_value = {'pieces': None}
    assert read() == (503, {'ok': False, 'error': {'code': 'status_unreadable'}})


def test_home_browser(desk, capsys):
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    app, read = desk
    waiting = piece('选集-7', 4, 'review')
    work = [piece(str(i), i, cover=f'/api/review/pieces/{i}/media/photo/cover') for i in range(1, 9)]
    work[0]['versions'] = 1
    work[1]['title'] = '练习作品' * 15
    app.review_catalog_projection.return_value = {'pieces': [piece('空'), *work, waiting]}
    app.media_review.shots.return_value = dict(confirmed=False, partial=False, progress=None,
        selected=['a', 'b', 'b'], shots=[dict(id=k, status='selected',
            frames=[f'/api/review/pieces/sample/media/frame/{k}-0']) for k in ('a', 'b')])
    app.project_selection.list_cards.return_value = [dict(requestId='test', cardState='pending')]
    status, payload = read()
    assert status == 200
    node, module = _resolve_node_and_playwright()
    result = subprocess.run([node, '--input-type=module', '-', module, _resolve_browser_executable() or '',
                             json.dumps(payload)], input=BROWSER, text=True, capture_output=True,
                            cwd=Path(__file__).resolve().parents[1], timeout=120)
    assert result.returncode == 0, result.stderr[-1800:]
    out = Path.home() / '.photo-content-os/evidence/pdesk-solid-h04'
    out.mkdir(parents=True, exist_ok=True)
    for line in result.stdout.splitlines():
        name, png = line.split(' ', 1)
        atomic_write_bytes(out / f'{name}.png', base64.b64decode(png))
    # A temporary test host may be released immediately. Return only the synthetic
    # tiles to the operator on explicit request, without any network uploads.
    if os.getenv('STUDIO_HOME_CAPTURE') == '1':
        with capsys.disabled():
            print('\nH04-PNG ' + result.stdout.replace('\n', '|'), flush=True)


BROWSER = r"""
import assert from 'node:assert/strict';
const [module, executable, raw] = process.argv.slice(2);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath:executable || undefined});
const payload = JSON.parse(raw);
const origin = 'http://127.0.0.1:8765';
try {
 const page = await browser.newPage({reducedMotion:'reduce'});
 const errors = [];
 page.on('pageerror', e => errors.push(e.message));
 page.setDefaultTimeout(6500);
 let mode, release;
 const slots = ['asks','selection'].map(name => ({screen:'home',name,module:'home-asks'}));
 await page.route('**/*', async r => {
   const {origin:host,pathname:path} = new URL(r.request().url());
   if(host !== origin) {errors.push('外部请求'); return r.abort()}
   if(path === '/api/desk/catalog') return r.fulfill({json:{ok:true,operations:[{op:'status',slots}]}});
   if(path === '/api/desk/run/status') {
     if(mode === 'wait') await new Promise(resolve=>{release=resolve});
     if(mode === 'denied') return r.fulfill({status:403,json:{ok:false,error:{code:'folder_denied'}}});
     if(mode === 'offline') return r.abort();
     if(mode === 'bad') return r.fulfill({json:{ok:true,data:{...payload.data,groups:null}}});
     if(mode === 'empty') return r.fulfill({json:{ok:true,data:{...payload.data,groups:[],next:null,askCount:0}}});
     if(mode === 'filtered') return r.fulfill({json:{ok:true,data:{...payload.data,
       groups:payload.data.groups.filter(g=>g.id==='empty'),next:null,askCount:0}}});
     return r.fulfill({json:payload});
   }
   if(path.startsWith('/api/review/pieces/')) return r.fulfill({contentType:'image/svg+xml',
     body:'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 400"><rect width="800" height="400" fill="#527b88"/><circle cx="580" cy="140" r="74" fill="#f6dc9c"/><path d="M0 400L260 160L500 340L800 210V400Z" fill="#305d59"/></svg>'});
   if(path.startsWith('/api/')) return r.fulfill({json:{ok:true,csrfToken:'test',projects:[],
     settings:{upstream:{upstream_features_available:false}},diagnostics:{checks:[]},tasks:[],egress:{state:'missing'}}});
   if(path === '/pages/home-asks.js') return r.fulfill({contentType:'text/javascript',body:`
     import {asklist} from '/components.js';
     export async function mount({root,slot,home}){
       await home.ready;
       if(slot==='asks' && home.data?.askCount) root.innerHTML=asklist([{title:'试拍',note:'挑镜头',askId:'test'}]);
       root.dataset.mounted=slot;
     }`});
   if(['/pages/shots.js','/pages/film.js','/pages/inbox.js'].includes(path))
     return r.fulfill({contentType:'text/javascript',body:`export function mount(ctx){
       ctx.root.innerHTML='<output></output>';
       ctx.root.firstChild.textContent=JSON.stringify([ctx.screen,ctx.projectId,ctx.tab]);
     }`});
   if(path === '/typography-tokens.css') return r.fulfill({path:'design/generated/typography-tokens.css'});
   return r.fulfill({path:'studio/static'+(path==='/'?'/index.html':path)});
 });
 const root = page.locator('#desk-page');
 const state = name => root.locator('[data-design-state="'+name+'"]');
 const hero = root.locator('[data-design-id="home-next"]');
 const reload = () => page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
 const capture = async name => {
   const {width,height} = page.viewportSize();
   assert(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
   const total = await page.evaluate(()=>document.documentElement.scrollHeight);
   for(let y=0; y<total; y+=height-90) {
     await page.evaluate(top=>window.scrollTo(0,top),y);
     const png = await page.screenshot();
     console.log(width+'-'+name+'-'+y, png.toString('base64'));
     if(await page.evaluate(()=>scrollY+innerHeight>=document.documentElement.scrollHeight)) break;
   }
   await page.evaluate(()=>window.scrollTo(0,0));
 };
 for(const width of [1440,390,1710]) {
   await page.setViewportSize({width,height:width===390?844:900});
   mode='wait';
   await page.goto(origin+'/?width='+width+'#view=home');
   await state('loading').waitFor();
   await capture('loading');
   mode='ready'; release();
   await hero.waitFor();
   await root.locator('[data-mounted="selection"]').waitFor({state:'attached'});
   assert(await root.locator('.desk-asks').isVisible());
   assert.equal(await root.locator('button[data-project-id]').count(),10);
   assert.equal(await root.locator('button[data-project-id="选集-7"]').count(),1);
   assert.equal(await root.locator('[data-slot][data-mounted][data-project-id="选集-7"]').count(),2);
   assert.equal(await page.locator('#home-count').textContent(),'1');
   assert.match(await root.locator('[data-runtime]').innerText(),/后台接稿已停止/);
   assert.equal(await root.locator('details').evaluate(el=>el.open),false);
   assert(await hero.evaluate(el=>el.clientWidth === el.parentElement.clientWidth));
   assert(await root.locator('.desk-asks').evaluate(el =>
     el.getBoundingClientRect().bottom <= document.querySelector('[data-design-id="home-next"]').getBoundingClientRect().top));
   await capture('ready');
   await root.locator('[data-new]').click();
   await page.locator('#project-dialog [data-cancel-project]').first().click();
   await root.locator('summary').click();
   mode='bad'; await reload();
   await state('error').waitFor();
   assert.match(await state('error').innerText(),/这是 .* 读到的/);
   assert(await hero.isVisible());
   assert(await root.locator('details').evaluate(el=>el.open));
   await capture('unreadable');
   mode='ready'; await state('error').getByRole('button').click();
   await state('error').waitFor({state:'detached'});
   await hero.getByRole('button',{name:'确认 2 个精选'}).click();
   await root.locator('output').waitFor();
   assert.deepEqual(JSON.parse(await root.innerText()),['shots','选集-7','selected']);
   mode='empty'; await page.goto(origin+'/?empty='+width);
   await state('empty').waitFor();
   await capture('empty');
   await state('empty').getByRole('button').click();
   await root.locator('output').waitFor();
   assert.equal(JSON.parse(await root.innerText())[0],'inbox');
   await page.evaluate(()=>sessionStorage.setItem(JSON.stringify(['desk','home',null,null,null]),
     JSON.stringify({draft:{filter:'waiting'}})));
   mode='filtered'; await page.goto(origin+'/?filtered='+width);
   await state('filtered').waitFor();
   await capture('filtered');
   await state('filtered').getByRole('button').click();
   await root.locator('summary').waitFor();
   mode='denied'; await reload();
   await state('denied').waitFor();
   await capture('denied');
   mode='offline'; await reload();
   await page.locator('#offline').waitFor();
   assert(await root.locator('[data-new]').isDisabled());
   assert(await root.locator('summary').isVisible());
   await capture('offline');
 }
 assert.deepEqual(errors,[]);
} finally { await browser.close(); }
"""

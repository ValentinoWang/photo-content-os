from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import tempfile
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from _support import load_script


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
MODULE = load_script("intake/ensure_project_structure.py", "project_structure")


class ProjectStructureV2Tests(unittest.TestCase):
    def test_new_project_creates_edit_handoff_not_legacy_editor_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            project = Path(temp_dir) / "project"
            project.mkdir()
            MODULE.ensure_structure(project)
            self.assertTrue((project / "draft-project" / "edit-handoff" / "README.md").is_file())
            self.assertFalse((project / "draft-project" / "jianying").exists())
            note = (project / "draft-project" / "project-notes.md").read_text(encoding="utf-8")
            self.assertIn("标准剪辑交接包", note)
            self.assertIn("可编辑时间线", note)


class WorkConnectionTests(unittest.TestCase):
    def setUp(self):
        from studio.project_store import ProjectStore
        from studio.routes import DeskHooks, RequestContext
        from studio.server import StudioApplication
        from studio.settings import works

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.media = root / 'media'
        self.media.mkdir()
        env = patch.dict(os.environ, LOCAL_MEDIA_ROOT=str(self.media), MUSIC_LIBRARY_ROOT=str(root / 'music'))
        env.start()
        self.addCleanup(env.stop)
        self.store = ProjectStore(root / 'state')
        self.app = StudioApplication(self.store, desk_hooks=DeskHooks(approval_session=lambda ctx: Mock()))
        self.addCleanup(self.app.review_jobs.close)
        self.addCleanup(self.app.video_workflow.close)
        works.register(self.app.registry)
        self.ctx = RequestContext(self.app, {}, 'POST', '', {}, '')

    def run_op(self, op, expected=200, **args):
        status, result = self.app.registry.dispatch(self.ctx, op, args)
        self.assertEqual(status, expected, result)
        self.assertNotIn(str(self.media), json.dumps(result, ensure_ascii=False))
        return result['data'] if expected == 200 else result['error']['code']

    def test_cancel_expiry_replaced_folder_and_invalid_path_cannot_leave_a_work(self):
        source = self.media / '临时来源'
        source.mkdir()
        before = self.store.path.read_bytes()
        self.assertEqual(self.run_op('folders.pick', 403, droppedPath=str(self.media.parent)), 'folder_denied')
        with patch.object(self.ctx.app, 'desk_hooks', Mock(approval_session=None)):
            self.assertEqual(self.run_op('folders.pick', 403, droppedPath=str(source)), 'denied')
        with patch('studio.settings.folders._choose_directory', return_value=None):
            self.assertTrue(self.run_op('folders.pick')['cancelled'])
        self.run_op('works.add', 400, title='试写', path=str(source))
        self.assertEqual(self.run_op('works.add', 403, folderRef=str(source)), 'folder_denied')
        with patch('studio.settings.folders.monotonic', return_value=0):
            expired = self.run_op('folders.pick', droppedPath=str(source))
        with patch('studio.settings.folders.monotonic', return_value=301):
            self.assertEqual(self.run_op('works.add', 403, folderRef=expired['folderRef']), 'folder_denied')
        picked = self.run_op('folders.pick', droppedPath=str(source))
        source.rename(self.media / '移走')
        source.mkdir()
        self.assertEqual(self.run_op('works.add', 403, folderRef=picked['folderRef']), 'folder_denied')
        (source / 'project-manifest.json').write_text('{')
        self.assertEqual(self.run_op('folders.pick', 403, droppedPath=str(source)), 'folder_denied')
        self.assertEqual(self.store.path.read_bytes(), before)

    def folder_error(self, op, message, **args):
        status, result = self.app.registry.dispatch(self.ctx, op, args)
        self.assertEqual(status, 403, result)
        error = result['error']
        self.assertEqual(error['code'], 'folder_denied')
        self.assertIn(message, error['message'])
        self.assertNotIn(str(self.media.parent), str(error))
        if '权限' not in message:
            self.assertNotIn('权限', error['message'])
            self.assertNotIn('action', error)
        return error

    def test_card_is_read_only_and_never_becomes_a_workspace(self):
        from studio.settings.folders import _resolve, resolve_folder

        card = self.media.parent / '存储卡'
        card.mkdir()
        clip = card / '原片.mov'
        clip.write_bytes(b'camera original')
        before = (clip.read_bytes(), clip.stat().st_mtime_ns, card.stat().st_mtime_ns)
        with patch('studio.settings.folders._choose_directory', return_value=card):
            picked = self.run_op('folders.pick')
        ref = picked['folderRef']
        self.assertTrue(_resolve(self.app, ref).external)
        self.assertEqual(picked['sourceMode'], 'selection')
        work = self.run_op('works.add', folderRef=ref)
        self.assertEqual(work['sourceMode'], 'selection')
        self.assertEqual(work['editor'], 'concat')
        self.assertFalse(work['connected'])
        self.assertEqual(resolve_folder(self.app, ref), card)
        shown = self.run_op('works.show', projectId=work['projectId'])
        self.assertFalse(shown['connected'])
        self.assertNotIn('folderRef', shown)
        dropped = self.run_op('folders.pick', droppedPath=str(card))
        self.run_op('works.add', projectId=work['projectId'], revision=work['revision'],
                    folderRef=dropped['folderRef'])
        self.assertFalse(self.store.get_project(work['projectId'])['local_workspace']['connected'])
        connected = self.media / '已连接'
        connected.mkdir()
        (connected / 'project-manifest.json').write_text('{"title":"旧工程"}')
        old = self.store.create_project(title='旧工程', local_workspace=str(connected))
        args = dict(projectId=old['id'], folderRef=ref)
        self.assertEqual(self.run_op('works.add', 409, revision=0, **args), 'version_changed')
        self.assertEqual(self.run_op('works.add', revision=old['revision'], **args)['sourceMode'], 'selection')
        self.assertEqual(self.store.local_workspace_path(old['id']), connected)
        self.assertEqual(self.run_op('works.show', projectId=old['id'])['sourceMode'], 'workspace')
        self.assertNotIn(str(card), str(json.loads(self.store.path.read_text())))
        self.assertEqual(list(card.iterdir()), [clip])
        self.assertEqual((clip.read_bytes(), clip.stat().st_mtime_ns, card.stat().st_mtime_ns), before)

    def test_external_workspace_scope_and_permission_have_distinct_recovery(self):
        card = self.media.parent / '存储卡'
        card.mkdir()
        (card / 'project-manifest.json').write_text('{"title":"工程"}')
        self.folder_error('folders.pick', '这个工程文件夹不在「照片筛选」里，先搬进去再连接。',
                          droppedPath=str(card))
        for path in (Path('/'), Path.home(), Path('/usr'), self.store.state_dir):
            with self.subTest(path=path):
                self.folder_error('folders.pick', '这个范围太大，选里面的一个文件夹', droppedPath=str(path))
        with patch.object(Path, 'is_mount', return_value=True):
            self.folder_error('folders.pick', '这个范围太大', droppedPath=str(card))
        with patch('studio.settings.folders.os.scandir', side_effect=PermissionError):
            error = self.folder_error('folders.pick', '权限', droppedPath=str(card))
            self.assertEqual(error['action'], 'open_system_settings')
        self.assertEqual(self.store.list_projects(), [])

    def test_card_removed_before_or_during_creation_leaves_no_work(self):
        from studio.settings import folders

        card = self.media.parent / '存储卡'
        card.mkdir()
        ref = self.run_op('folders.pick', droppedPath=str(card))['folderRef']
        before = self.store.path.read_bytes()
        inspect = folders._inspect

        def unplug_after_inspection(*args, **kwargs):
            folder = inspect(*args, **kwargs)
            card.rename(card.with_name('已拔掉'))
            return folder

        with patch.object(folders, '_inspect', side_effect=unplug_after_inspection):
            self.folder_error('works.add', '读不到，盘可能拔掉了', folderRef=ref)
        self.folder_error('works.add', '读不到，盘可能拔掉了', folderRef=ref)
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.run_op('works.list')['works'], [])

    def test_same_name_connect_by_id_revision_and_restart(self):
        from studio.project_store import ProjectStore

        old = self.store.create_project(title='同名练习')
        self.app.video_editor_choice(old['id'], {'editor': 'chatcut', 'revision': 1})
        source = self.media / '练习片段'
        source.mkdir()
        with patch('studio.settings.folders._choose_directory', return_value=source):
            picked = self.run_op('folders.pick')
        new = self.run_op('works.add', title=old['title'], folderRef=picked['folderRef'])
        self.assertNotEqual(old['id'], new['projectId'])
        self.assertEqual(new['editor'], 'concat')
        self.assertEqual(new['sourceMode'], 'selection')
        self.assertEqual(list(source.iterdir()), [])
        other = self.media / '旧文件夹'
        other.mkdir()
        (other / 'project-manifest.json').write_text('{"title":"已有工程"}')
        ref = self.run_op('folders.pick', droppedPath=str(other))['folderRef']
        args = dict(projectId=old['id'], revision=old['revision'], folderRef=ref)
        self.assertEqual(self.run_op('works.add', 409, **dict(args, revision=8)), 'version_changed')
        self.assertFalse(self.store.get_project(old['id'])['local_workspace']['connected'])
        linked = self.run_op('works.add', **args)
        self.assertEqual(linked['sourceMode'], 'workspace')
        self.assertEqual(linked['editor'], 'chatcut')
        self.assertEqual(linked['workspaceLabel'], '已有工程')
        self.assertEqual(linked['revision'], 2)
        before = self.store.path.read_bytes()
        with patch.object(self.app, '_video_editor_choice', side_effect=OSError('unavailable')):
            self.run_op('works.add', 503, projectId=old['id'], revision=2, folderRef=picked['folderRef'])
        self.assertEqual(before, self.store.path.read_bytes())
        self.app.store = ProjectStore(self.store.state_dir)
        self.assertEqual(self.app.store.local_workspace_path(old['id']), other)
        self.assertEqual(self.app.store.local_workspace_path(new['projectId']), source)
        self.assertEqual(self.run_op('works.show', projectId=old['id'])['editor'], 'chatcut')
        fresh = self.run_op('works.show', projectId=new['projectId'])
        self.assertEqual(fresh['editor'], 'concat')
        self.assertNotEqual(fresh['folderRef'], picked['folderRef'])
        from studio.settings.folders import resolve_folder
        self.assertEqual(resolve_folder(self.app, fresh['folderRef']), source)
        self.assertEqual(len(self.run_op('works.list')['works']), 2)

    def test_script_and_handoff_title_without_approval_or_broken_preference_fallback(self):
        self.app.project_selection = Mock()
        self.app.project_selection.list_pending.return_value = [
            {'requestId': 'incoming', 'defaultTitle': '交来的一稿'}]
        self.assertEqual(self.run_op('works.list', selectionId='incoming')['defaultTitle'], '交来的一稿')
        self.assertEqual(self.run_op('works.add', 409, selectionId='gone'), 'version_changed')
        with patch.object(self.app, '_video_editor_choice', side_effect=OSError('unavailable')):
            self.run_op('works.add', 503, title='试写')
        self.assertEqual(self.store.list_projects(), [])
        work = self.run_op('works.add', selectionId='incoming')
        self.assertEqual(self.store.get_project(work['projectId'])['title'], '交来的一稿')
        self.assertFalse(work['connected'])
        self.app.project_selection.submit.assert_not_called()
        self.assertEqual(self.app.video_editor_choice(work['projectId'])['editor'], 'concat')

    def test_projects_browser(self):
        from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

        node, module = _resolve_node_and_playwright()
        card = self.media.parent / '存储卡'
        card.mkdir()
        source = self.media / '试用来源'
        source.mkdir()
        with ThreadingHTTPServer(('127.0.0.1', 0), self.app.handler()) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch('studio.settings.folders._choose_directory', side_effect=[None, source]):
                    result = subprocess.run(
                        [node, '--input-type=module', '-', module, _resolve_browser_executable() or '',
                         f'http://127.0.0.1:{server.server_port}', self.app.csrf_token, card.as_uri()],
                        cwd=ROOT, input=BROWSER, capture_output=True, text=True, timeout=100)
                self.assertEqual(result.returncode, 0, result.stderr[-1800:])
                works = {item['title']: item for item in self.store.list_projects()}
                self.assertEqual(set(works), {'保留草稿', '存储卡'})
                work, external = works['保留草稿'], works['存储卡']
                self.assertFalse(external['local_workspace']['connected'])
                self.assertEqual(external['sourceMode'], 'selection')
                self.assertEqual(work['title'], '保留草稿')
                self.assertEqual(self.store.local_workspace_path(work['id']), source)
                self.assertEqual(self.app.video_editor_choice(work['id'])['editor'], 'concat')
            finally:
                server.shutdown()
                thread.join(3)


BROWSER = r"""
import assert from 'node:assert/strict';
import {mkdir} from 'node:fs/promises';
import {join} from 'node:path';
import {homedir} from 'node:os';
const [module, executable, origin, csrfToken, card] = process.argv.slice(2);
const {chromium} = await import(module);
const out = join(homedir(), '.photo-content-os/evidence/pdesk-solid-h03');
await mkdir(out, {recursive:true});
const browser = await chromium.launch({executablePath:executable || undefined});
try {
 const page = await browser.newPage();
 page.setDefaultTimeout(6500);
 const errors = [];
 page.on('pageerror', e => errors.push(e.message));
 let mode = 'real', release;
 const works = Array.from({length:6}, (_, i) => ({
   projectId:'demo-'+i, revision:1, title:'片段 '+(i+1), groupId:String(Math.max(0,i-2)),
   groupTitle:'练习组 '+Math.max(1,i-1), connected:i<5, videos:i+1, photos:2,
   sourceMode:'workspace', versions:0, pending:i===1, status:'not_started', editor:'concat'
 }));
 await page.route('**/*', async r => {
   const {origin:host,pathname:path} = new URL(r.request().url());
   if(host!==origin) {errors.push('外部请求');return r.abort()}
   if(path==='/pages/inbox.js') return r.fulfill({contentType:'text/javascript',body:
     'export function mount(ctx){ctx.root.textContent=JSON.stringify([ctx.projectId,ctx.draft])}'});
   if(path==='/api/desk/run/works.list' && mode!=='real'){
     if(mode==='wait') await new Promise(resolve=>{release=resolve});
     if(mode==='bad') return r.fulfill({json:{ok:true,data:{works:null}}});
     if(mode==='denied') return r.fulfill({status:403,json:{ok:false}});
     return r.fulfill({json:{ok:true,data:{works}}});
   }
   if(path.endsWith('/folders.pick') && mode==='permission') return r.fulfill({status:403,
     json:{ok:false,error:{code:'folder_denied',message:'没有读取权限。',action:'open_system_settings'}}});
   if(path.endsWith('/folders.pick') && mode==='offline') return r.abort();
   if(path.startsWith('/api/') && !path.startsWith('/api/desk/'))
     return r.fulfill({json:{ok:true,csrfToken,projects:[],settings:{upstream:{upstream_features_available:false}},
       diagnostics:{checks:[]},tasks:[],egress:{state:'missing'}}});
   return r.continue();
 });
 const root = page.locator('#desk-page');
 const state = name => root.locator('[data-design-state="'+name+'"]');
 const button = (where,name) => where.getByRole('button',{name,exact:true});
 const shot = async name => {
   assert(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
   const height = await page.evaluate(()=>document.documentElement.scrollHeight);
   const step = await page.evaluate(()=>innerHeight - 90);
   for(let y=0; y<height; y+=step) {
     await page.evaluate(top=>window.scrollTo(0,top),y);
     await page.screenshot({path:join(out,name+'-'+y+'.png')});
     if(await page.evaluate(()=>scrollY+innerHeight>=document.documentElement.scrollHeight)) break;
   }
   await page.evaluate(()=>window.scrollTo(0,0));
 };
 const dialog = page.getByRole('dialog');
 const title = dialog.getByLabel('作品名称');
 const pick = button(dialog,'选文件夹');
 const drop = uri => dialog.locator('.drop').evaluate((el,uri)=>{
   const dataTransfer=new DataTransfer();
   dataTransfer.setData('text/uri-list',uri);
   el.dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer}));
 },uri);
 for(const width of [1440,1710,390]){
   await page.setViewportSize({width,height:width===390?844:900});
   mode='real';
   await page.goto(origin+'/?width='+width+'#view=projects');
   await state('empty').waitFor();
   await shot(width+'-empty');
   mode='wait';
   await page.reload();
   await state('loading').first().waitFor();
   await shot(width+'-loading');
   release();
   await root.locator('[data-design-id="projects-graduation-files"]').waitFor();
   await shot(width+'-ready');
   await root.locator('[data-pill="done"]').click();
   await state('filtered').waitFor();
   await shot(width+'-filtered');
   await button(root,'清掉条件').click();
   mode='bad';
   await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
   await state('error').waitFor();
   assert.match(await state('error').textContent(),/这是 .* 读到的/);
   assert.equal(await state('empty').count(),0);
   assert.equal(await root.locator('[data-work]').count(),6);
   await shot(width+'-error');
   mode='denied';
   await button(root,'再试一次').click();
   await state('denied').waitFor();
   await shot(width+'-denied');
   mode='real';
   await page.reload();
   await button(state('empty'),'新建作品').click();
   await title.fill('保留草稿');
   mode='permission';
   await pick.click();
   const settings = dialog.getByRole('link',{name:'去系统设置打开'});
   await settings.waitFor();
   assert.match(await settings.getAttribute('href'),/^x-apple\.systempreferences:/);
   await shot(width+'-permission');
   mode='real';
   await drop('file:///');
   await dialog.getByText(/这个范围太大/).waitFor();
   assert.equal(await settings.count(),0);
   assert.equal(await title.inputValue(),'保留草稿');
   await shot(width+'-scope');
   mode='offline';
   await pick.click();
   await dialog.getByText(/制作台停了/).waitFor();
   assert(await pick.isDisabled());
   assert.equal(await title.inputValue(),'保留草稿');
   await shot(width+'-offline');
 }
 mode='real';
 await page.reload();
 await button(state('empty'),'新建作品').click();
 assert.equal(await title.inputValue(),'保留草稿');
 const cancelled = page.waitForResponse(r=>r.url().endsWith('/folders.pick'));
 await pick.click();
 assert((await (await cancelled).json()).data.cancelled);
 assert.equal(await title.inputValue(),'保留草稿');
 await pick.click();
 await dialog.getByText('试用来源',{exact:true}).waitFor();
 const added = page.waitForResponse(r=>r.url().endsWith('/works.add'));
 await button(dialog,'创建作品').click();
 const {data} = await (await added).json();
 await page.waitForURL(/view=inbox/);
 await page.waitForFunction(()=>document.querySelector('#desk-page').textContent.startsWith('['));
 const [id,draft] = JSON.parse(await root.textContent());
 assert.equal(id,data.projectId);
 assert.equal(draft.projectId,id);
 assert(draft.folderRef);
 assert.deepEqual(draft.items,[]);
 await page.goto(origin+'/?readback#view=projects');
 await root.getByText('保留草稿',{exact:true}).waitFor();
 assert.equal(await root.locator('[data-work]').count(),1);
 await button(root,'新建作品').click();
 const picked = page.waitForResponse(r=>r.url().endsWith('/folders.pick'));
 await drop(card);
 const external = (await (await picked).json()).data;
 await dialog.getByText('存储卡',{exact:true}).waitFor();
 await button(dialog,'创建作品').click();
 await page.waitForURL(/view=inbox/);
 await page.waitForFunction(()=>document.querySelector('#desk-page').textContent.startsWith('['));
 assert.equal(JSON.parse(await root.textContent())[1].folderRef,external.folderRef);
 assert.deepEqual(errors,[]);
} finally {await browser.close()}
"""


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import os
import re
import subprocess
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "studio" / "static"


class FrontendContractTests(unittest.TestCase):
    def test_ordinary_user_information_architecture(self):
        static_files = sorted(
            path for path in STATIC.rglob("*")
            if path.is_file() and path.suffix in {".html", ".js", ".css", ".json"}
        )
        text = "\n".join(path.read_text(encoding="utf-8") for path in static_files)
        index_html = (STATIC / "index.html").read_text(encoding="utf-8")
        nav_match = re.search(r"<nav\b[^>]*>(.*?)</nav>", index_html, re.S)
        self.assertIsNotNone(nav_match, "missing <nav> in index.html")
        nav_buttons = re.findall(r'<button\b[^>]*data-nav="([^"]+)"[^>]*>(.*?)</button>', nav_match.group(1), re.S)
        nav_items = [
            (key, re.sub(r"<[^>]+>", "", re.sub(r'<b class="short-label">.*?</b>', "", inner, flags=re.S)).strip())
            for key, inner in nav_buttons
        ]
        self.assertEqual(
            nav_items,
            [
                ("home", "工作台"),
                ("inbox", "整理台"),
                ("projects", "项目"),
                ("library", "素材库"),
                ("music", "音乐库"),
                ("settings", "设置与诊断"),
            ],
        )
        for label in ["素材", "挑镜头", "配乐卡点", "精修", "成片"]:
            self.assertIn(label, text)
        for label in ["口播稿", "分镜", "剪辑方案"]:
            self.assertIn(label, text)
        for commitment in [
            "只更新刚才确认的名字和标签，原片不动",
            "只按你说的话生成改动建议，确认前不动原片",
            "30 天内能放回来",
            "删除、花钱、定稿都要你先点头",
            "原片不出这台电脑",
            "退回会存成新的一版，锁住的段不动",
        ]:
            self.assertIn(commitment, text)
        for removed in [
            "研究与参考",
            "发布与复盘",
            "AI 只可修改你选中的未锁定内容",
            "版本与回滚",
            "失效传播",
            "Brief 与脚本",
            "data-preserved-k",
        ]:
            self.assertNotIn(removed, text)
        for removed_button in ["锁定范围", "版本与回滚", "失效传播", "参考资料", "发布与复盘", "Brief 与脚本"]:
            self.assertNotRegex(text, rf"<button\b[^>]*>\s*{re.escape(removed_button)}\s*</button>")
        # Exclude only ui/desk.js's UNSAFE_TOLD sanitizer regex so real leaks anywhere in STATIC still fail.
        forbidden_text = "\n".join(
            re.sub(r"(?m)^const UNSAFE_TOLD = .*$", "", path.read_text(encoding="utf-8"))
            if path == STATIC / "ui" / "desk.js"
            else path.read_text(encoding="utf-8")
            for path in static_files
        )
        for forbidden in ["/Users/", "/home/ubuntu", "Traceback", "OPENAI_API_KEY="]:
            self.assertNotIn(forbidden, forbidden_text)

    def test_shell_uses_local_fonts_and_shared_typography(self):
        css = (STATIC / "styles.css").read_text()
        self.assertNotIn("https://", css)
        self.assertIn("--stage-on:", css)
        tokens = (STATIC.parents[1] / "design/generated/typography-tokens.css").read_text()
        self.assertIn("--ty-reading-body-height: 1.75", tokens)
        self.assertNotIn("zh-TW", (STATIC / "app.js").read_text())

    def test_no_build_dependency(self):
        self.assertTrue((STATIC / "index.html").is_file())
        self.assertTrue((STATIC / "app.js").is_file())
        self.assertTrue((STATIC / "styles.css").is_file())
        self.assertFalse((STATIC.parent / "package.json").exists())

    def test_desk_navigation_and_recovery_in_chromium(self):
        # The dev box supplies the same browser and module used by Studio captures.
        if not os.environ.get("PLAYWRIGHT_MODULE"):
            self.skipTest("需要开发机上的 Playwright")
        result = subprocess.run(["node", "--input-type=module"], input=BROWSER_CASE,
                                text=True, capture_output=True, cwd=STATIC, timeout=90)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_single_loading_block_while_slots_load_in_chromium(self):
        if not os.environ.get("PLAYWRIGHT_MODULE"):
            self.skipTest("需要开发机上的 Playwright")
        result = subprocess.run(["node", "--input-type=module"], input=SINGLE_LOADING_CASE,
                                text=True, capture_output=True, cwd=STATIC, timeout=90)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])


SINGLE_LOADING_CASE = r"""
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
const {chromium} = await import(process.env.PLAYWRIGHT_MODULE.replace(/index\.js$/, 'index.mjs'));
const browser = await chromium.launch({executablePath:process.env.VIDEO_RENDER_BROWSER || undefined});
try {
 const page = await browser.newPage({reducedMotion:'reduce'});
 page.setDefaultTimeout(5000);
 const origin = 'http://127.0.0.1:8765';
 const errors = [];
 page.on('pageerror', e => errors.push(e.message));
 let releaseSlot;
 let blockSlot = true;
 const fixture = `
   export function mount(ctx) {
     const {root} = ctx;
     root.innerHTML = '<h1 class="ty-page-title">工作台</h1><div data-feedback></div><div data-slot="asks"></div>';
     const feedback = root.querySelector('[data-feedback]');
     const ready = ctx.read(feedback, () => new Promise(resolve => {
       window.__finishRead = () => resolve({ok:true});
     }), () => {
       root.dataset.readDone = '1';
     }, {stoppable:true});
     return {ready, dispose(){ window.__pageDisposed = true; }};
   }`;
 const slotModule = `
   export function mount({root}) {
     root.dataset.mounted = 'asks';
     return () => { window.__slotDisposed = true; };
   }`;
 await page.route('**/*', async r => {
   const u = new URL(r.request().url()), path = u.pathname;
   if (u.origin !== origin) { errors.push('external'); return r.abort(); }
   if (path === '/pages/home.js') return r.fulfill({contentType:'text/javascript', body:fixture});
   if (path === '/pages/projects.js') return r.fulfill({contentType:'text/javascript', body:"export function mount(ctx){ctx.root.innerHTML='<h1>项目</h1>';}"});
   if (path === '/pages/home-asks.js') {
     if (blockSlot) await new Promise(resolve => { releaseSlot = resolve; });
     return r.fulfill({contentType:'text/javascript', body:slotModule});
   }
   if (path.startsWith('/pages/')) return r.fulfill({status:404, body:''});
   if (path.startsWith('/api/')) {
     return r.fulfill({json:{ok:true,csrfToken:'local',projects:[{id:'p',revision:1}],
       settings:{upstream:{upstream_features_available:true}},diagnostics:{checks:[]},
       operations:[{op:'status',slots:[{screen:'home',name:'asks',module:'home-asks'}]}],
       assets:[],groups:[],pieces:[],tasks:[],requests:[],items:[],egress:{state:'missing'},data:{}}});
   }
   const file = path==='/'?'index.html':path==='/typography-tokens.css'?'../../design/generated/typography-tokens.css':path.slice(1);
   return r.fulfill({body:await readFile(file), contentType:file.endsWith('.css')?'text/css':file.endsWith('.js')?'text/javascript':'text/html'});
 });
 await page.goto(origin + '/#view=home&projectId=p');
 await page.locator('#desk-page [data-design-state="loading"]').waitFor();
 // Wait past both shell and page 300ms delayedLoading thresholds while slot is still blocked.
 await page.waitForTimeout(250);
 assert.equal(await page.locator('[data-design-state="loading"]').count(), 1);
 assert.equal(await page.locator('#desk-status [data-design-state="loading"]').count(), 0);
 assert.equal(await page.locator('#desk-page [data-design-state="loading"] [data-state-action="stop"]').count(), 1);
 blockSlot = false;
 releaseSlot();
 await page.locator('[data-slot="asks"][data-mounted="asks"]').waitFor({state:'attached'});
 await page.evaluate(() => window.__finishRead());
 await page.waitForFunction(() => document.querySelector('#desk-page').dataset.readDone === '1');
 assert.equal(await page.locator('[data-design-state="loading"]').count(), 0);
 // Dispose while a slot is still pending must not leave any shell or page loading block behind.
 blockSlot = true;
 releaseSlot = null;
 await page.reload();
 await page.locator('#desk-page [data-design-state="loading"]').waitFor();
 await page.locator('[data-nav="projects"]').click();
 await page.getByRole('heading', {name:'项目'}).waitFor();
 await page.waitForTimeout(450);
 assert.equal(await page.locator('[data-design-state="loading"]').count(), 0);
 assert.equal(await page.evaluate(() => window.__pageDisposed), true);
 blockSlot = false;
 releaseSlot?.();
 await page.waitForTimeout(100);
 assert.equal(await page.locator('[data-slot="asks"]').count(), 0);
 assert.equal(await page.evaluate(() => window.__slotDisposed), undefined);
 assert.deepEqual(errors, []);
} finally { await browser.close(); }
"""


BROWSER_CASE = r"""
import assert from 'node:assert/strict';
import {readFile, mkdir} from 'node:fs/promises';
import {homedir} from 'node:os';
import {join} from 'node:path';
const {chromium} = await import(process.env.PLAYWRIGHT_MODULE.replace(/index\.js$/, 'index.mjs'));
const out = join(homedir(), '.photo-content-os/evidence/pdesk-solid-h01');
await mkdir(out, {recursive:true});
const browser = await chromium.launch({executablePath:process.env.VIDEO_RENDER_BROWSER || undefined});
try {
 const page = await browser.newPage();
 page.setDefaultTimeout(5000);
 const origin = 'http://127.0.0.1:8765';
 const errors = [], writes = [];
 page.on('pageerror', e => errors.push(e.message));
 let connected = true;
 const fixture = `
   export function mount(ctx) {
     const {root, draft, projectId, go} = ctx;
     root.innerHTML = '<h1 class="ty-page-title">工作台</h1><input name="title"><button>项目</button><div data-slot="asks"></div>';
     root.dataset.project = projectId;
     const status = root.appendChild(document.createElement('div'));
     const last = root.appendChild(document.createElement('output'));
     let attempts = 0;
     window.refreshResult = () => ctx.read(status,async () => {
       if (++attempts === 2) throw new Error('broken');
       return attempts;
     },value => last.textContent = String(value));
     const field = root.querySelector('input');
     field.value = draft.title || '';
     field.oninput = () => draft.title = field.value;
     root.querySelector('button').onclick = () => go('projects');
     return {dispose(){window.left = true}};
   }`;
 await page.route('**/*', async r => {
   const u = new URL(r.request().url()), path = u.pathname;
   if(u.origin !== origin) {errors.push('external'); return r.abort()}
   if(path === '/pages/home.js') return r.fulfill({contentType:'text/javascript',body:fixture});
   if(path === '/pages/home-asks.js') return r.fulfill({contentType:'text/javascript',body:`
     import {asklist} from '/ui/desk.js';
     export function mount({root}) {
       root.innerHTML = asklist([
         {title:'片段一',note:'等你确认'},
         {title:'新素材',note:'有四个名字拿不准'},
         {title:'片段三',note:'策划台改了两句，请确认修改后的内容'}
       ].map((item,askId)=>({...item,askId,cover:'/cover.svg'})));
     }`});
   if(path === '/cover.svg') return r.fulfill({contentType:'image/svg+xml',
     body:'<svg xmlns="http://www.w3.org/2000/svg" width="72" height="72"><circle cx="36" cy="36" r="32" fill="teal"/></svg>'});
   if(path.startsWith('/pages/')) return r.fulfill({status:404,body:''});
   if(path.startsWith('/api/')) {
     if(path.endsWith('/broken')) return r.fulfill({body:'{'});
     if(path.endsWith('/slow')) {await new Promise(resolve => setTimeout(resolve, 200));return r.abort()}
     if(path.endsWith('/denied')) return r.fulfill({status:403,json:{ok:false}});
     if(path.endsWith('/offline')) return r.fulfill({status:503,json:{ok:false,error:{code:'offline'}}});
     if(path.endsWith('/run/status')) writes.push([r.request().headers(), r.request().postDataJSON()]);
     return r.fulfill({json:{ok:true,csrfToken:'local',projects:[{id:'p',revision:7}],
       settings:{upstream:{upstream_features_available:connected}},diagnostics:{checks:[]},
       operations:[{op:'status',slots:[{screen:'home',name:'asks',module:'home-asks'}]}],
       assets:[],groups:[{id:"g",title:"临时项目",count:0,pieces:[]}],pieces:[],tasks:[],requests:[],items:[],egress:{state:'missing'},data:{count:2}}});
   }
   const file = path==='/'?'index.html':path==='/typography-tokens.css'?'../../design/generated/typography-tokens.css':path.slice(1);
   return r.fulfill({body:await readFile(file), contentType:file.endsWith('.css')?'text/css':file.endsWith('.js')?'text/javascript':'text/html'});
 });
 const capture = async name => {
   assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
   await page.screenshot({path:join(out,name+'.png'),fullPage:true});
 };
 let desktopGaps;
 for(const [width,height] of [[1440,900],[1710,900],[390,844]]) {
   await page.setViewportSize({width,height});
   await page.goto(origin+'/#view=home&projectId=p');
   await page.reload();
   await page.getByRole('heading',{name:/等你点头/}).waitFor();
   const mobile = width === 390;
   const layout = await page.locator('#desk-page').evaluate(root => {
     const style = getComputedStyle(root);
     const items = [...root.querySelectorAll('.desk-asks article')].map(item => {
       const {left,right,top,width} = item.getBoundingClientRect();
       const img = item.querySelector('img').getBoundingClientRect();
       const text = document.createRange();
       const textRight = Math.max(...[...item.querySelectorAll('strong,p')].map(line => {
         text.selectNodeContents(line);
         return text.getBoundingClientRect().right;
       }));
       const gap = item.querySelector('button').getBoundingClientRect().left - textRight;
       return {left,right,top,width,gap,cover:[img.width,img.height]};
     });
     return {max:style.maxWidth,width:root.clientWidth,available:root.parentElement.clientWidth,
       padding:[style.paddingLeft,style.paddingRight],items};
   });
   assert.equal(layout.max,'1592px');
   assert.equal(layout.width,Math.min(layout.available,1592));
   assert.deepEqual(layout.padding,mobile ? ['16px','16px'] : ['36px','36px']);
   assert.equal(layout.items.length,3);
   for(const [i,item] of layout.items.entries()) {
     assert.deepEqual(item.cover,mobile ? [48,48] : [72,72]);
     if(mobile) {
       if(i) assert.ok(item.top > layout.items[i-1].top);
     } else {
       assert.equal(item.top,layout.items[0].top);
       assert.ok(item.width <= 380 && item.gap >= 0 && item.gap <= 90,JSON.stringify(item));
     }
   }
   if(!mobile) {
     const gaps = layout.items.slice(1).map((item,i)=>item.left - layout.items[i].right);
     assert.ok(gaps.every((gap,i)=>gap > (desktopGaps?.[i] ?? 0)),JSON.stringify(gaps));
     desktopGaps = gaps;
   }
   const field = page.locator('#desk-page input');
   await field.fill('未交的稿');
   await page.evaluate(()=>window.refreshResult());
   await page.evaluate(()=>window.refreshResult());
   assert.equal(await page.locator('#desk-page output').textContent(),'1');
   assert.match(await page.locator('#desk-page .desk-state').textContent(),/这是 .* 读到的/);
   await page.locator('[data-state-action=retry]').click();
   await page.waitForFunction(()=>document.querySelector('#desk-page output').textContent==='3');
   await capture('frame-'+width);
   assert.ok(await page.locator('#desk-todo').isVisible());
   await page.evaluate(async () => {
     const {stateBlock} = await import('/ui/desk.js');
     const cases = [['loading',{seconds:5}],['empty',{title:'没有新素材',label:'选文件夹'}],
        ['filtered',{filter:'雨天'}],['invalid',{lastSuccess:'10:05'}],['denied',{}],['offline',{}],
        ['error',{screen:'library',lastSuccess:'10:05'}]];
     const list = document.createElement('div');
     list.id = 'cases';
     list.innerHTML = cases.map(args=>stateBlock(...args)).join('');
     document.querySelector('#desk-page').append(list);
   });
   await page.locator('#cases .desk-state').last().scrollIntoViewIfNeeded();
   const libraryError = page.locator('#cases [data-design-state="error"]');
   assert.equal(await libraryError.locator('strong').textContent(),'素材没读到，归档的原片没有动。硬盘没插也能搜');
   assert.match(await libraryError.textContent(),/这是 10:05 读到的/);
   assert.ok(await libraryError.locator('[data-state-action=retry]').isVisible());
   await capture('states-'+width);
   await page.evaluate(()=>{document.querySelector('#cases').remove(); window.scrollTo(0,0)});
   assert.equal(await field.inputValue(),'未交的稿');
   if(width===1440) {
     await page.locator('[data-design-id="frame-desk"] summary').click();
     await page.getByText('打开策划台',{exact:true}).waitFor();
     await page.keyboard.press('Escape');
   }
   await page.locator('[data-nav="projects"]').click();
   await page.getByText('临时项目',{exact:true}).waitFor();
   assert.equal(await page.evaluate(()=>window.left),true);
   await page.goBack();
   await field.waitFor();
   assert.equal(await field.inputValue(),'未交的稿');
   await page.reload();
   await field.waitFor();
   assert.equal(await field.inputValue(),'未交的稿');
   assert.equal(await page.locator('#desk-page').getAttribute('data-project'),'p');
   assert.equal(await page.locator('[data-nav="home"]').evaluate(b=>getComputedStyle(b).backgroundColor),'rgba(234, 247, 240, 0.14)');
 }
 await page.setViewportSize({width:1440,height:900});
 connected=false;
 await page.reload();
 await page.locator('[data-design-id="frame-desk-off"]').waitFor();
 await page.locator('#desk-page input').waitFor();
 await capture('disconnected');
 await page.getByText('点这里重连').click();
 await page.locator('#pair-form').waitFor();
 await page.locator('#pair-form [data-close-surface]').click();
 for(const kind of ['sheet','signoff']) {
   await page.locator('#desk-page > button').focus();
   await page.evaluate(async kind => (await import('/ui/desk.js'))[kind]({title:'设置与诊断'}).open,kind);
   assert.equal(await page.evaluate(()=>!!document.activeElement.closest('dialog')),true);
   await page.keyboard.press('Escape');
   await page.waitForFunction(()=>document.activeElement===document.querySelector('#desk-page > button'));
 }
 const result = await page.evaluate(async () => {
   const {request,run,stateBlock} = await import('/ui/desk.js');
   const states=[];
   for(const name of ['broken','slow','denied','offline']){
     try {await request('/api/'+name,{timeout:name==='slow'?30:2000})} catch(e){states.push(e.state)}
   }
   const {data} = await run('status',{projectId:'p',revision:7});
   return [states,data.count,stateBlock('filtered',{filter:'雨天'}),stateBlock('error',{lastSuccess:'10:05'})];
 });
 assert.deepEqual(result[0],['invalid','timeout','denied','offline']);
 assert.equal(result[1],2);
 assert.match(result[2],/雨天.*清掉条件/s);
 assert.match(result[3],/10:05/);
 assert.equal(writes[0][0]['x-content-os-csrf'],'local');
 assert.equal(writes[0][1].revision,7);
 assert.ok(writes[0][1].key);
 assert.deepEqual(errors,[]);
} finally {await browser.close()}
"""


if __name__ == "__main__":
    unittest.main()

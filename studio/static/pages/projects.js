import {glyph, sheet, statusBadge} from '/components.js';
import {mediaSummary} from '/review-common.js';
import {esc} from '/review-view.js';

const filters = {
  all:['全部', () => true],
  you:['等你', w => w.pending],
  doing:['在做', w => w.status === 'running'],
  done:['出过片', w => w.versions > 0],
  pd:['策划台交来', w => w.fromDesk],
  empty:['没放素材', w => !w.connected],
};

const styles = `
.work-list :is(h1,h2,p){margin:0;overflow-wrap:anywhere}
.work-list header,.work-list summary,.work-list li{display:flex;align-items:center;justify-content:space-between;gap:12px}
.work-list header>div:first-child{min-width:0}
.work-list .btn{flex:none}
.work-list .bare{border:none;background:transparent;box-shadow:none;padding-inline:8px}
.work-list .pills{display:flex;gap:6px;overflow-x:auto;padding:3px;margin:16px 0 22px}
.work-list .pills button{flex:none;min-height:32px;padding:6px 12px;border:1px solid var(--rule);background:var(--panel);font-family:inherit}
.work-list .pills button[aria-pressed=true]{background:var(--ac-bg);border-color:var(--ac-2);color:var(--ac-soft)}
.work-list .pills i{font-style:normal;margin-left:5px}
.work-list .groups{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:34px 16px}
.work-list .grp{--cols:4;grid-column:span var(--cols);min-width:0}
.work-list .grp[data-cols="2"]{--cols:2}
.work-list .grp[data-cols="3"]{--cols:3}
.work-list .wall{display:grid;grid-template-columns:repeat(var(--cols),minmax(0,1fr));gap:22px 16px;margin-top:12px}
.work-list :is(.work,.mats){width:100%;align-self:start;padding:0;border:0;background:none;text-align:left;overflow-wrap:anywhere}
.work-list .cv{display:grid;place-items:center;aspect-ratio:16/10;border-radius:var(--r-md);overflow:hidden;background:var(--raise);color:var(--ink-3)}
.work-list .cv img{width:100%;height:100%;object-fit:cover;min-height:0}
.work-list .cv .ic{width:32px;height:32px}
.work-list .mos{background:var(--ac-bg);color:var(--ac-soft)}
.work-list .mos.multi{grid-template-columns:1.6fr 1fr;gap:3px}
.work-list .mos[data-rows="2"]{grid-template-rows:repeat(2,1fr)}
.work-list .mos[data-rows="3"]{grid-template-rows:repeat(3,1fr)}
.work-list .mos.multi img:first-child{grid-row:1/-1}
.work-list :is(.work,.mats)>.ty-row-title{display:block;margin:10px 0 2px}
.work-list .ty-note,.work-form .ty-note{color:var(--ink-3)}
.work-list .fold{margin-top:24px;padding:16px;background:var(--panel);border-radius:var(--r-lg)}
.work-list summary{cursor:pointer}
.work-list ul{padding:0;margin:0}
.work-list li{border-top:1px solid var(--rule);margin-top:12px;padding-top:12px;overflow-wrap:anywhere}
dialog:has(.work-form){background:var(--panel);color:var(--ink)}
.work-form{display:grid;gap:16px;overflow-wrap:anywhere}
.work-form input{display:block;width:100%;padding:12px;margin-top:6px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--bg);color:var(--ink)}
.work-form .drop{display:grid;justify-items:center;gap:10px;padding:24px 12px;border:1px dashed var(--ac);border-radius:var(--r-lg);background:var(--ac-bg)}
.work-form [role=alert]{color:var(--warn)}
@media(max-width:860px){
  .work-list>header{flex-wrap:wrap}
  .work-list .desk-actions{gap:6px}
  .work-list .groups{display:block}
  .work-list .grp+.grp{margin-top:30px}
  .work-list .wall{grid-template-columns:repeat(2,minmax(0,1fr));gap:20px 12px}
}
`;

function cover(work) {
  return work.cover?.startsWith('/api/review/pieces/')
    ? `<img src="${esc(work.cover)}" loading="lazy" alt="">` : '';
}

function workcard(work) {
  const note = work.sourceMode === 'selection' ? '去整理台选素材' :
    work.pending ? '等你挑镜头' : work.status === 'running' ? '正在挑镜头' :
    work.versions ? `已出 ${work.versions} 版` : mediaSummary(work);
  return `<button type="button" class="work" data-work="${esc(work.projectId)}">
    <span class="cv">${cover(work) || glyph('video')}</span>
    <span class="ty-row-title">${esc(work.title)}</span>
    ${work.pending ? statusBadge(note,'warn') : `<span class="ty-note">${esc(note)}</span>`}</button>`;
}

function groupRows(works) {
  const groups = new Map();
  for (const work of works) {
    if (!work.connected) continue;
    const key = work.groupId || work.projectId;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(work);
  }
  return [...groups.values()];
}

function groupBlock(works, index) {
  const first = works[0];
  const id = ['projects-mountain','projects-night','projects-graduation'][index] || `projects-group-${index}`;
  const images = works.map(cover).filter(Boolean).slice(0,4);
  const total = field => works.reduce((n,w) => n + (w[field] ?? 0),0);
  const videos = total('videos'), photos = total('photos');
  const source = first.sourceMode === 'selection';
  return `<section class="grp" data-cols="${Math.min(4,works.length+1)}">
    <header data-design-id="${id}-head" data-design-component="screen-head">
      <div><h2 class="sec-title ty-secondary-page-title">${esc(first.groupTitle || first.workspaceLabel)}</h2>
      <small class="ty-note">${works.length} 件作品</small></div>
      <button class="btn bare" data-new="${esc(first.projectId)}">＋ 添加作品</button></header>
    <div class="wall" data-design-id="${id}" data-design-component="workcard">
      <button class="mats" data-design-id="${id}-files" data-design-component="card" data-files="${esc(first.projectId)}">
        <span class="cv mos ${images.length>1?'multi':''}" data-rows="${images.length-1}">${images.join('') || glyph('photo')}</span>
        <span class="ty-row-title">${source?'选择素材':`素材 ${videos+photos} 个`}</span>
        <span class="ty-note">${source?'去整理台':mediaSummary({videos,photos})}</span></button>
      ${works.map(workcard).join('')}
    </div></section>`;
}

function dropPath(transfer) {
  const path = transfer.files[0]?.path;
  if (path) return path;
  const url = transfer.getData('text/uri-list').split(/\r?\n/).find(line => line.startsWith('file:///'));
  if (url) {
    try { return decodeURIComponent(new URL(url).pathname); }
    catch { return undefined; }
  }
  // Plain browsers hide native paths. Ask the local chooser instead of guessing from a filename.
}

function openWork(ctx, work, defaultTitle, trigger, transfer) {
  const {draft, signal} = ctx;
  const body = document.createElement('div');
  body.className = 'work-form';
  body.innerHTML = `${work ? `<strong class="ty-row-title">${esc(work.title)}</strong>` :
    '<label class="field-label ty-field-label" data-field>作品名称<input type="text" maxlength="120" autocomplete="off"></label>'}
    <div class="drop"><span class="ty-note">把素材文件夹拖到这里</span>
      <button class="btn" data-pick>选文件夹</button><strong class="ty-row-title"></strong></div>
    <div role="alert" hidden></div>
    <button class="btn btn--pri" data-save disabled>${work?'连接文件夹':'创建作品'}</button>
    <button class="btn" data-script>先写脚本</button>`;
  const input = body.querySelector('input'), pick = body.querySelector('[data-pick]');
  const save = body.querySelector('[data-save]'), script = body.querySelector('[data-script]');
  const error = body.querySelector('[role=alert]');
  const dialog = sheet({title:work?'连接素材文件夹':'新建作品',body,trigger});
  ctx.onDispose(() => dialog.close());
  dialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });
  if (input) {
    input.value = draft.title ?? defaultTitle ?? '';
    input.oninput = () => { draft.title = input.value; };
  }
  let folder, busy = false;
  function lock(value) {
    busy = value;
    const close = dialog.querySelector('header button');
    if (!close.hasAttribute('data-offline')) close.disabled = value;
    for (const button of [pick,save,script]) {
      if (!button.hasAttribute('data-offline')) button.disabled = value || (button === save && !folder);
    }
    if (input) input.readOnly = value;
  }
  async function perform(action) {
    if (busy || signal.aborted) return;
    error.hidden = true;
    lock(true);
    try {
      await action();
    } catch (e) {
      if (signal.aborted || !dialog.open) return;
      if (e.state==='offline') {
        for (const button of [pick,script,save]) {
          if (button !== save || folder) button.dataset.offline = '';
        }
      }
      if (e.state==='denied') {
        folder = null;
        body.querySelector('.drop strong').textContent = '';
      }
      error.hidden = false;
      error.textContent = e.state==='offline' ? e.message :
        e.state==='denied' ? e.folder?.message || '请在本机制作台重新选择文件夹。' :
        e.state==='conflict' ? '作品有变化，请关闭窗口，重新读取后再连接。' :
        '这次没能完成，填过的内容还在，请再试一次。';
      if (e.folder?.action==='open_system_settings') {
        const settings = document.createElement('a');
        settings.className = 'btn';
        settings.href = 'x-apple.systempreferences:com.apple.preference.security?Privacy_FilesAndFolders';
        settings.textContent = '去系统设置打开';
        error.append(' ',settings);
      }
    } finally { lock(false); }
  }
  const choose = droppedPath => perform(async () => {
    const {data} = await ctx.run('folders.pick',{droppedPath},{timeout:125000});
    if (!dialog.open || data.cancelled) return;
    if (!data.folderRef || !data.workspaceLabel) throw new Error();
    folder = data;
    body.querySelector('.drop strong').textContent = data.workspaceLabel;
    if (input && !input.value.trim()) input.value = draft.title = data.workspaceLabel.slice(0,120);
  });
  pick.onclick = () => choose();
  if (transfer) choose(dropPath(transfer));
  body.ondragover = event => event.preventDefault();
  body.ondrop = event => {
    event.preventDefault();
    if (!pick.disabled) choose(dropPath(event.dataTransfer));
  };
  const submit = writing => perform(async () => {
    const title = input?.value.trim();
    if (writing && work) {
      dialog.close();
      ctx.go('script',{projectId:work.projectId});
      return;
    }
    if (writing && !title) {
      error.textContent = '先给作品起个名字。';
      error.hidden = false;
      input.focus();
      return;
    }
    const folderRef = writing ? undefined : folder.folderRef;
    const {data} = await ctx.run('works.add',{title:title || undefined,folderRef,
      projectId:work?.projectId, revision:work?.revision ?? 0, selectionId:draft.selectionId});
    if (!data.projectId || !Number.isInteger(data.revision)) throw new Error();
    if (signal.aborted) return;
    delete draft.title;
    const selectionId = draft.selectionId;
    delete draft.selectionId;
    dialog.close();
    const params = {projectId:data.projectId,returnTo:ctx.returnTo};
    if (selectionId) params.draft = {selectionId};
    if (data.sourceMode==='selection') {
      params.draft = {selectionId,projectId:data.projectId,revision:data.revision,folderRef,items:[]};
      ctx.go('inbox',params);
    } else ctx.go(writing?'script':'files',params);
  });
  save.onclick = () => submit(false);
  script.onclick = () => submit(true);
}

export function mount(ctx) {
  const {root,draft} = ctx;
  const css = new CSSStyleSheet();
  css.replaceSync(styles);
  document.adoptedStyleSheets.push(css);
  ctx.onDispose(() => {
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(item => item !== css);
  });
  root.innerHTML = `<div class="work-list">
    <header data-design-id="projects-head" data-design-component="screen-head">
      <div><h1 class="ty-page-title">项目</h1><small class="ty-note"></small></div>
      <div class="desk-actions"><button class="btn bare" data-recent>最近删除</button>
        <button class="btn" data-select>选择</button>
        <button class="btn btn--pri" data-new>新建作品</button></div>
    </header>
    <div data-design-id="projects-filter" data-design-component="chip">
      <div class="pills" role="group" aria-label="只看"></div></div>
    <div data-feedback></div><div data-results></div></div>`;
  const feedback = root.querySelector('[data-feedback]'), results = root.querySelector('[data-results]');
  const select = root.querySelector('[data-select]');
  let works, defaultTitle, choosing = false;
  function readSource(work) {
    return ctx.read(feedback, async signal => {
      const {data} = await ctx.run('works.show',{projectId:work.projectId},{signal});
      if (data.revision !== work.revision || !data.folderRef) throw new Error();
      return data;
    }, ({projectId,revision,folderRef}) => {
      ctx.go('inbox',{projectId,draft:{projectId,revision,folderRef,items:[]}});
    }, {allow:() => openWork(ctx,work,null,select),label:'选文件夹'});
  }
  let filter = Object.hasOwn(filters,draft.filter) ? draft.filter : 'all';
  const pills = root.querySelector('.pills');
  pills.innerHTML = Object.entries(filters).map(([key,[text]]) =>
    `<button type="button" class="chip ty-note" data-pill="${key}">${text}<i></i></button>`).join('');
  function paint() {
    for (const chip of pills.children) {
      const key = chip.dataset.pill;
      chip.setAttribute('aria-pressed',String(key===filter));
      chip.querySelector('i').textContent = works ? works.filter(filters[key][1]).length : '';
    }
    select.disabled = !works?.length;
    if (!works) return;
    const visible = works.filter(filters[filter][1]);
    const empty = visible.filter(w=>!w.connected);
    root.querySelector('header small').textContent = choosing ? '选择要连接文件夹的作品' : `${groupRows(works).length} 个项目，${works.length} 件作品`;
    if (!works.length) results.innerHTML = ctx.stateBlock('empty',{action:'new'});
    else if (!visible.length) results.innerHTML = ctx.stateBlock('filtered',{filter:filters[filter][0]});
    else results.innerHTML = `<div class="groups">${groupRows(visible).map(groupBlock).join('')}</div>
      ${empty.length ? `<details class="fold" data-design-id="projects-empty" data-design-component="empty" ${filter==='empty'||choosing?'open':''}>
        <summary class="ty-row-title">${empty.length} 件还没放素材 ${glyph('down')}</summary>
        <ul>${empty.map(w=>`<li><b class="ty-row-title">${esc(w.title)}</b>
          <button class="btn" data-work="${esc(w.projectId)}">开始做</button></li>`).join('')}</ul></details>` : ''}`;
  }
  function load() {
    return ctx.read(feedback, async signal => {
      const {data} = await ctx.run('works.list',{selectionId:draft.selectionId},{signal});
      if (!Array.isArray(data.works) || data.works.some(w =>
        typeof w?.projectId !== 'string' || !w.projectId || typeof w.title!=='string' ||
        !Number.isInteger(w.revision) || typeof w.connected!=='boolean' ||
        (w.cover != null && typeof w.cover !== 'string') ||
        (w.connected && w.sourceMode==='workspace' &&
          ![w.videos,w.photos,w.versions].every(n=>Number.isInteger(n) && n>=0)))) throw new Error();
      return data;
    }, data => {
      ({works,defaultTitle} = data);
      paint();
    }, {stoppable:true, detail:'已打开的作品还能继续使用。'});
  }
  root.addEventListener('dragover', event => event.preventDefault(), {signal:ctx.signal});
  root.addEventListener('drop', event => {
    event.preventDefault();
    const trigger = root.querySelector('header [data-new]');
    if (!trigger.disabled) openWork(ctx,null,defaultTitle,trigger,event.dataTransfer);
  }, {signal:ctx.signal});
  root.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    const d = button.dataset;
    if (d.pill || d.stateAction==='clear') {
      draft.filter = filter = d.pill || 'all';
      paint();
    } else if ('new' in d || d.stateAction==='new') {
      openWork(ctx,null,defaultTitle,button);
    } else if ('recent' in d) {
      location.hash = 'view=recent';
    } else if ('select' in d) {
      choosing = !choosing;
      select.textContent = choosing ? '取消选择' : '选择';
      select.setAttribute('aria-pressed',String(choosing));
      paint();
    } else if (d.work || d.files) {
      const work = works.find(w => w.projectId === (d.work || d.files));
      if (!work.connected || choosing) openWork(ctx,work,null,button);
      else if (work.sourceMode==='selection') readSource(work);
      else ctx.go(d.files?'files':work.versions?'film':'shots',{projectId:work.projectId});
    }
  }, {signal:ctx.signal});
  paint();
  load();
  window.addEventListener('pageshow', event => { if (event.persisted) load(); },{signal:ctx.signal});
  return {get data(){ return works; }};
}

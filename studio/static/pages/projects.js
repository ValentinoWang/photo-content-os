import {glyph, sheet} from '/components.js';
import {esc} from '/review-view.js';
import {progressBar} from '/ui/workbar.js';

const plusIcon = '<svg class="pj-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>';
const rightIcon = '<svg class="pj-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>';

function mediaCounts(w) {
  const videos = w.facts ? w.facts.videos : w.videos;
  const photos = w.facts ? w.facts.photos : w.photos;
  return {videos, photos};
}

function filmCount(w) {
  if (w.facts && (w.facts.films === null || Number.isInteger(w.facts.films))) return w.facts.films;
  return Number.isInteger(w.versions) ? w.versions : null;
}

function hasMedia(w) {
  const {videos, photos} = mediaCounts(w);
  return (videos ?? 0) > 0 || (photos ?? 0) > 0;
}

function commaSummary(videos, photos) {
  const parts = [];
  if (videos > 0) parts.push(`${videos} 段视频`);
  if (photos > 0) parts.push(`${photos} 张照片`);
  if (parts.length) return parts.join('，');
  if (videos === null || photos === null) return '状态没读到';
  return '还没有素材';
}

function fmtDuration(sec) {
  if (sec == null || !Number.isFinite(sec) || sec <= 0) return null;
  const total = Math.round(sec);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
}

function cornerText(work) {
  const f = work.facts;
  const films = filmCount(work);
  if (films != null && films > 0) {
    const dur = fmtDuration(f?.filmSec);
    const done = f?.step === 5 && !f?.waiting && !f?.running;
    if (done) return dur || `第 ${films} 版`;
    return dur ? `第 ${films} 版 ${dur}` : `第 ${films} 版`;
  }
  const cutDur = fmtDuration(f?.cutSec);
  if (cutDur) return cutDur;
  const {videos, photos} = mediaCounts(work);
  if (videos != null && videos > 0) return `${videos} 段`;
  if (photos != null && photos > 0) return `${photos} 张`;
  return '';
}

function workNote(work) {
  if (work.facts?.note) return work.facts.note;
  if (work.sourceMode === 'selection') return '去整理台选素材';
  if (work.status === 'unreadable') return '状态没读到';
  if (work.pending) return '等你挑镜头';
  if (work.status === 'running') return '正在挑镜头';
  if ((work.versions ?? 0) > 0) return `出过 ${work.versions} 版，能接着改`;
  return commaSummary(work.videos, work.photos);
}

function isDoing(w) {
  if (!w.connected || !hasMedia(w)) return false;
  if (w.facts) return Number.isInteger(w.facts.step) && w.facts.step < 5;
  return (w.versions ?? 0) === 0 || Boolean(w.pending) || w.status === 'running';
}

const filters = {
  all:['全部', () => true],
  you:['等你', w => Boolean(w.facts ? w.facts.waiting : w.pending)],
  doing:['在做', isDoing],
  done:['出过片', w => (filmCount(w) ?? 0) > 0],
  pd:['策划台交来', w => Boolean(w.facts ? w.facts.fromDesk : w.fromDesk)],
  empty:['没放素材', w => !w.connected],
};

const styles = `
.work-list{--pj-glass:rgba(13,19,20,.66)}
.work-list :is(h1,h2,p){margin:0;overflow-wrap:anywhere}
.work-list .pj-hd{display:flex;align-items:flex-end;justify-content:space-between;gap:12px 16px;margin-bottom:20px}
.work-list .pj-hd>div:first-child{min-width:0}
.work-list .pj-hd .ty-note{margin-top:4px;color:var(--ink-3)}
.work-list .pj-acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px;flex:0 0 auto}
.work-list .pj-acts .btn{flex:none;min-height:38px;padding:7px 14px;border-radius:10px}
.work-list .pj-acts .btn.pj-bare,.work-list .pj-bare{border-color:transparent;background:none;box-shadow:none;color:var(--ac-soft);padding:7px 8px}
@media (hover:hover){
  .work-list .pj-bare:not(:disabled):hover{border-color:transparent;background:none;color:var(--ac-hover)}
}
.work-list .pj-acts .btn.pri{background:var(--ac-soft);border-color:var(--ac-soft);color:var(--on-ac)}
@media (hover:hover){
  .work-list .pj-acts .btn.pri:not(:disabled):hover{background:var(--ac-hover);border-color:var(--ac-hover);color:var(--on-ac)}
}
.work-list .pj-pills{display:flex;gap:6px;overflow-x:auto;scrollbar-width:none;padding:1px}
.work-list .pj-pills::-webkit-scrollbar{display:none}
.work-list .pj-pills button{flex:0 0 auto;min-height:32px;padding:6px 12px;border:0;border-radius:99px;color:var(--ink-3);background:var(--panel);box-shadow:inset 0 0 0 1px var(--rule);font-family:inherit}
.work-list .pj-pills i{font-style:normal;margin-left:5px}
.work-list .pj-pills button[aria-pressed=true]{background:var(--ac-bg);color:var(--ac-soft);box-shadow:var(--inset-ac)}
.work-list .pj-groups{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:34px 16px;margin-top:24px}
.work-list .pj-grp{--pj-n:4;grid-column:span var(--pj-n);min-width:0}
.work-list .pj-grp[data-cols="2"]{--pj-n:2}
.work-list .pj-grp[data-cols="3"]{--pj-n:3}
.work-list .pj-grp>header{display:flex;align-items:flex-end;justify-content:space-between;gap:12px;margin-bottom:12px}
.work-list .pj-grp>header>div:first-child{min-width:0}
.work-list .pj-grp>header .ty-note{margin-top:3px;color:var(--ink-3)}
.work-list .pj-grp>header>.pj-bare{margin-right:-8px;display:inline-flex;align-items:center;gap:6px;min-height:38px;padding:7px 8px;border-radius:10px;flex:none}
.work-list .pj-grp>header>.pj-bare .pj-ic{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.work-list .pj-wall{display:grid;grid-template-columns:repeat(var(--pj-n),minmax(0,1fr));gap:22px 16px}
.work-list :is(.work,.mats){display:block;width:100%;min-width:0;align-self:start;padding:0;border:0;background:none;text-align:left;overflow-wrap:anywhere}
.work-list .work>span:not(.pj-cv):not(.wb-p5),.work-list .mats>span:not(.pj-mos):not(.pj-sc){display:block}
.work-list .pj-cv{position:relative;display:grid;place-items:center;aspect-ratio:16/10;border-radius:12px;overflow:hidden;background:var(--raise);color:var(--ink-3)}
.work-list .pj-cv:after{content:"";position:absolute;inset:0;border-radius:inherit;box-shadow:inset 0 0 0 1px rgba(21,32,33,.08);pointer-events:none}
.work-list .pj-cv img{width:100%;height:100%;object-fit:cover;display:block;min-height:0;transition:transform .3s}
@media (hover:hover){.work-list .work:hover .pj-cv img{transform:scale(1.03)}}
.work-list .pj-cv .ic{width:32px;height:32px}
.work-list .pj-tl{position:absolute;left:8px;top:8px;z-index:1}
.work-list .pj-tc{position:absolute;right:8px;bottom:8px;z-index:1;width:max-content;padding:3px 7px;border-radius:6px;background:var(--pj-glass);color:#fff}
.work-list .pj-tag{display:inline-flex;align-items:center;padding:3px 8px;border-radius:99px;background:var(--raise);color:var(--ink-3);white-space:nowrap}
.work-list .pj-tag.pj-you{background:var(--warn-bg);color:var(--warn-ink)}
.work-list .pj-tag.pj-ac{background:var(--ac-bg);color:var(--ac-soft)}
.work-list :is(.work,.mats)>.ty-row-title{margin-top:10px;display:block;color:var(--ink)}
.work-list .work>.ty-note{margin-top:2px;color:var(--ink-3);display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;overflow:hidden;word-break:break-all}
.work-list .pj-mos{position:relative;display:grid;grid-template-columns:1.6fr 1fr;grid-template-rows:1fr 1fr 1fr;gap:3px;aspect-ratio:16/10;border-radius:12px;overflow:hidden;background:var(--bg)}
.work-list .pj-mos>span{display:grid;place-items:center;overflow:hidden;min-height:0;background:var(--raise);color:var(--ink-3)}
.work-list .pj-mos>span:first-child{grid-row:1/4}
.work-list .pj-mos img{width:100%;height:100%;object-fit:cover;display:block;min-height:0}
.work-list .pj-mos .ic{width:24px;height:24px}
.work-list .pj-mos.pj-single{display:grid;grid-template-columns:1fr;grid-template-rows:1fr}
.work-list .pj-mos.pj-single>span:first-child{grid-row:auto}
.work-list .mats>.ty-note{margin-top:2px;color:var(--ink-3)}
.work-list .pj-sc{display:flex;flex-wrap:wrap;gap:4px;margin-top:7px;min-height:22px}
.work-list .pj-sc[hidden]{display:none}
.work-list .pj-sc:empty{visibility:hidden}
.work-list .pj-fold{margin-top:32px;border-radius:14px;background:var(--panel);box-shadow:var(--shadow-card)}
.work-list .pj-fold summary{display:flex;align-items:center;gap:10px;min-height:52px;padding:12px 18px;cursor:pointer;list-style:none}
.work-list .pj-fold summary::-webkit-details-marker{display:none}
.work-list .pj-fold summary .pj-ic{width:18px;height:18px;margin-left:auto;color:var(--ink-4);transition:transform .2s;flex:none;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.work-list .pj-fold[open] summary .pj-ic{transform:rotate(90deg)}
.work-list .pj-lines{list-style:none;padding:0;margin:0}
.work-list .pj-lines li{display:flex;align-items:center;justify-content:space-between;gap:12px;min-height:59px;padding:13px 18px;border-top:1px solid var(--rule);overflow-wrap:anywhere}
.work-list .pj-lines li .btn.sm{flex:none;min-height:32px;padding:5px 11px;border-radius:10px;color:var(--ink-2)}
.work-list .ty-note,.work-form .ty-note{color:var(--ink-3)}
dialog:has(.work-form){background:var(--panel);color:var(--ink)}
.work-form{display:grid;gap:16px;overflow-wrap:anywhere}
.work-form input{display:block;width:100%;padding:12px;margin-top:6px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--bg);color:var(--ink)}
.work-form .drop{display:grid;justify-items:center;gap:10px;padding:24px 12px;border:1px dashed var(--ac);border-radius:var(--r-lg);background:var(--ac-bg)}
.work-form [role=alert]{color:var(--warn)}
@media(max-width:1180px){
  .work-list .pj-groups{grid-template-columns:repeat(2,minmax(0,1fr))}
  .work-list .pj-grp{grid-column:1/-1}
  .work-list .pj-grp>.pj-wall{grid-template-columns:repeat(3,minmax(0,1fr))}
}
@media(max-width:860px){
  .work-list .pj-hd{flex-wrap:wrap;align-items:flex-start;margin-bottom:16px}
  .work-list .pj-hd>div:first-child{flex:1 1 100%}
  .work-list .pj-acts{flex:1 1 100%;justify-content:flex-start;gap:8px}
  /* Small buttons keep the drawn height; the invisible edge around them takes the finger. */
  .work-list .pj-acts .btn,.work-list .pj-pills button,.work-list .pj-grp>header>.pj-bare,.work-list .pj-lines li .btn.sm{position:relative}
  .work-list .pj-acts .btn::after,.work-list .pj-grp>header>.pj-bare::after{content:"";position:absolute;inset:-4px 0}
  .work-list .pj-pills button::after{content:"";position:absolute;inset:-5px 0}
  .work-list .pj-lines li .btn.sm::after{content:"";position:absolute;inset:-6px 0}
  .work-list .pj-pills{margin:-4px -16px;padding:5px 16px}
  .work-list .pj-groups{display:block;margin-top:18px}
  .work-list .pj-grp+.pj-grp{margin-top:30px}
  .work-list .pj-grp>.pj-wall{grid-template-columns:repeat(2,minmax(0,1fr));gap:20px 12px}
  .work-list .pj-fold{margin-top:28px}
}
`;

function safeImgSrc(src) {
  return typeof src === 'string' && (src.startsWith('/api/review/pieces/') || src.startsWith('/api/footage/frame/'))
    ? src : null;
}

function coverImg(src) {
  const safe = safeImgSrc(src);
  return safe ? `<img src="${esc(safe)}" loading="lazy" alt="">` : '';
}

function workcard(work) {
  const f = work.facts;
  const waiting = Boolean(f ? f.waiting : work.pending);
  const fromDesk = Boolean(f ? f.fromDesk : work.fromDesk);
  const badge = waiting
    ? '<span class="pj-tl pj-tag pj-you ty-label">等你</span>'
    : fromDesk
      ? '<span class="pj-tl pj-tag pj-ac ty-label">策划台</span>'
      : '';
  const corner = cornerText(work);
  const note = workNote(work);
  return `<button type="button" class="work" data-work="${esc(work.projectId)}">
    <span class="pj-cv">${coverImg(work.cover) || glyph('video')}${badge}${corner ? `<span class="pj-tc ty-label">${esc(corner)}</span>` : ''}</span>
    <span class="ty-row-title">${esc(work.title)}</span>
    <span class="ty-note">${esc(note)}</span>
    ${progressBar(f)}</button>`;
}

function mosaicHtml(urls) {
  const list = [...new Set(urls.filter(u => safeImgSrc(u)))].slice(0, 4);
  if (!list.length) {
    return `<span class="pj-mos pj-single"><span>${glyph('photo')}</span></span>`;
  }
  const slots = [0, 1, 2, 3].map(i => `<span>${list[i] ? coverImg(list[i]) : ''}</span>`).join('');
  return `<span class="pj-mos">${slots}</span>`;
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

function groupBlock(works, index, summaries, hasSummaryOp) {
  const first = works[0];
  const id = ['projects-mountain','projects-night','projects-graduation'][index] || `projects-group-${index}`;
  const summary = summaries.get(first.projectId);
  const hasGoodSummary = summary && !summary.error;
  const fallbackImages = works.map(w => safeImgSrc(w.cover)).filter(Boolean).slice(0, 4);
  const images = hasGoodSummary && Array.isArray(summary.mosaic) && summary.mosaic.length
    ? summary.mosaic : fallbackImages;
  const source = first.sourceMode === 'selection';
  let titleText = '选择素材';
  let noteText = '去整理台';
  if (!source) {
    if (hasSummaryOp) {
      if (!summary) {
        titleText = '素材';
        noteText = '正在数';
      } else if (summary.error) {
        titleText = '素材';
        noteText = '素材数量没读到';
      } else {
        titleText = Number.isInteger(summary.total) ? `素材 ${summary.total} 个` : '素材';
        noteText = Number.isInteger(summary.videos) && Number.isInteger(summary.photos)
          ? commaSummary(summary.videos, summary.photos)
          : '素材数量没读到';
      }
    } else {
      const sumField = field => works.reduce((n, w) => n + (w[field] ?? 0), 0);
      const allCountsUnreadable = works.every(w => w.videos === null && w.photos === null);
      const videos = allCountsUnreadable ? null : sumField('videos');
      const photos = allCountsUnreadable ? null : sumField('photos');
      const totalCount = allCountsUnreadable ? null : (videos + photos);
      titleText = totalCount === null ? '素材没读到' : `素材 ${totalCount} 个`;
      noteText = commaSummary(videos, photos);
    }
  }
  const tagsHtml = hasGoodSummary ? summaryTags(summary) : '';
  const scHidden = source || !tagsHtml ? ' hidden' : '';
  return `<section class="pj-grp" data-cols="${Math.min(4, works.length + 1)}" data-summary-pid="${source ? '' : esc(first.projectId)}">
    <header data-design-id="${id}-head" data-design-component="screen-head">
      <div><h2 class="sec-title ty-secondary-page-title">${esc(first.groupTitle || first.workspaceLabel)}</h2>
      <small class="ty-note">${works.length} 件作品</small></div>
      <button type="button" class="btn ty-body pj-bare pj-add" data-new="${esc(first.projectId)}">${plusIcon}添加作品</button></header>
    <div class="pj-wall" data-design-id="${id}" data-design-component="workcard">
      <button type="button" class="mats" data-design-id="${id}-files" data-design-component="card" data-files="${esc(first.projectId)}">
        ${mosaicHtml(images)}
        <span class="ty-row-title">${esc(titleText)}</span>
        <span class="ty-note">${esc(noteText)}</span>
        <span class="pj-sc"${scHidden}>${tagsHtml}</span></button>
      ${works.map(workcard).join('')}
    </div></section>`;
}

function summaryTags(summary) {
  const parts = [];
  for (const scene of summary.scenes || []) {
    if (scene && typeof scene.name === 'string' && Number.isInteger(scene.count)) {
      parts.push(`<span class="pj-tag ty-label">${esc(scene.name)} ${scene.count}</span>`);
    }
  }
  if (Number.isInteger(summary.needs) && summary.needs > 0) {
    parts.push(`<span class="pj-tag pj-you ty-label">${summary.needs} 个要处理</span>`);
  }
  return parts.join('');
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
    const {data} = await ctx.run('folders.pick',droppedPath ? {droppedPath} : {},{timeout:125000});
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
  const {root,draft,signal} = ctx;
  const css = new CSSStyleSheet();
  css.replaceSync(styles);
  document.adoptedStyleSheets.push(css);
  ctx.onDispose(() => {
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(item => item !== css);
  });
  root.innerHTML = `<div class="work-list">
    <header class="pj-hd" data-design-id="projects-head" data-design-component="screen-head">
      <div><h1 class="ty-page-title">项目</h1><small class="ty-note"></small></div>
      <div class="pj-acts"><button type="button" class="btn ty-body pj-bare" data-recent>最近删除</button>
        <button type="button" class="btn ty-body" data-select>选择</button>
        <button type="button" class="btn ty-row-title pri" data-new>新建作品</button></div>
    </header>
    <div data-design-id="projects-filter" data-design-component="chip">
      <div class="pj-pills" role="group" aria-label="只看"></div></div>
    <div data-feedback></div><div data-results></div></div>`;
  const feedback = root.querySelector('[data-feedback]'), results = root.querySelector('[data-results]');
  const select = root.querySelector('[data-select]');
  let works, defaultTitle, choosing = false, paintGen = 0, loadGen = 0;
  let pendingOpen = typeof ctx.open === 'string' ? ctx.open.trim() : '';
  let observer = null;
  const summaries = new Map();
  const inFlight = new Set();
  const queued = new Set();
  let flushTimer = null;

  function canSummarize() {
    return Array.isArray(ctx.catalog) && ctx.catalog.some(op => op.op === 'footage.files.summary');
  }

  function applySummaryToCard(pid, item) {
    const grp = results.querySelector(`.pj-grp[data-summary-pid="${CSS.escape(pid)}"]`);
    if (!grp) return;
    const card = grp.querySelector('.mats');
    if (!card) return;
    const sc = card.querySelector('.pj-sc');
    const titleEl = card.querySelector(':scope > .ty-row-title');
    const noteEl = card.querySelector(':scope > .ty-note');
    if (!item || item.error) {
      if (titleEl) titleEl.textContent = '素材';
      if (noteEl) noteEl.textContent = '素材数量没读到';
      if (sc) {
        sc.innerHTML = '';
        sc.hidden = true;
      }
      return;
    }
    if (Array.isArray(item.mosaic) && item.mosaic.length) {
      const oldMos = card.querySelector('.pj-mos');
      if (oldMos) {
        const temp = document.createElement('div');
        temp.innerHTML = mosaicHtml(item.mosaic);
        oldMos.replaceWith(temp.firstElementChild);
      }
    }
    if (titleEl) {
      titleEl.textContent = Number.isInteger(item.total) ? `素材 ${item.total} 个` : '素材';
    }
    if (noteEl) {
      noteEl.textContent = Number.isInteger(item.videos) && Number.isInteger(item.photos)
        ? commaSummary(item.videos, item.photos)
        : '素材数量没读到';
    }
    if (sc) {
      const html = summaryTags(item);
      sc.innerHTML = html;
      sc.hidden = !html;
    }
  }

  async function flushSummaries() {
    flushTimer = null;
    if (signal.aborted || !queued.size) return;
    const batch = [];
    for (const pid of queued) {
      if (batch.length >= 12) break;
      queued.delete(pid);
      if (!summaries.has(pid) && !inFlight.has(pid)) {
        batch.push(pid);
        inFlight.add(pid);
      }
    }
    if (!batch.length) return;
    const gen = paintGen;
    const reqLoadGen = loadGen;
    try {
      const {data} = await ctx.run('footage.files.summary', {projectIds: batch}, {signal});
      if (signal.aborted || reqLoadGen !== loadGen) return;
      const items = Array.isArray(data?.items) ? data.items : [];
      const seen = new Set();
      for (const item of items) {
        if (!item || typeof item.projectId !== 'string') continue;
        seen.add(item.projectId);
        summaries.set(item.projectId, item);
        if (gen === paintGen) applySummaryToCard(item.projectId, item);
      }
      for (const pid of batch) {
        if (!seen.has(pid)) {
          const errItem = {projectId: pid, error: 'files_unreadable'};
          summaries.set(pid, errItem);
          if (gen === paintGen) applySummaryToCard(pid, errItem);
        }
      }
    } catch {
      if (signal.aborted || reqLoadGen !== loadGen) return;
      for (const pid of batch) {
        const errItem = {projectId: pid, error: 'files_unreadable'};
        summaries.set(pid, errItem);
        if (gen === paintGen) applySummaryToCard(pid, errItem);
      }
    } finally {
      for (const pid of batch) inFlight.delete(pid);
      if (queued.size && !signal.aborted) flushTimer = setTimeout(flushSummaries, 0);
    }
  }

  function scheduleSummary(pid) {
    if (!pid || summaries.has(pid) || inFlight.has(pid) || queued.has(pid)) return;
    queued.add(pid);
    if (!flushTimer) flushTimer = setTimeout(flushSummaries, 0);
  }

  function observeGroups() {
    observer?.disconnect();
    observer = null;
    if (!canSummarize()) return;
    const nodes = [...results.querySelectorAll('.pj-grp[data-summary-pid]')].filter(el => el.dataset.summaryPid);
    if (!nodes.length) return;
    if (typeof IntersectionObserver !== 'function') {
      for (const el of nodes) scheduleSummary(el.dataset.summaryPid);
      return;
    }
    observer = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        const pid = entry.target.dataset.summaryPid;
        observer?.unobserve(entry.target);
        scheduleSummary(pid);
      }
    }, {rootMargin: '120px 0px'});
    for (const el of nodes) {
      const pid = el.dataset.summaryPid;
      if (summaries.has(pid)) {
        applySummaryToCard(pid, summaries.get(pid));
      } else {
        observer.observe(el);
      }
    }
  }

  ctx.onDispose(() => {
    observer?.disconnect();
    observer = null;
    if (flushTimer) {
      clearTimeout(flushTimer);
      flushTimer = null;
    }
  });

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
  const pills = root.querySelector('.pj-pills');
  pills.innerHTML = Object.entries(filters).map(([key,[text]]) =>
    `<button type="button" class="ty-note" data-pill="${key}">${text}<i></i></button>`).join('');
  function paint() {
    paintGen += 1;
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
    else results.innerHTML = `<div class="pj-groups">${groupRows(visible).map((g, i) => groupBlock(g, i, summaries, canSummarize())).join('')}</div>
      ${empty.length ? `<details class="pj-fold" data-design-id="projects-empty" data-design-component="empty" ${filter==='empty'||choosing?'open':''}>
        <summary class="ty-row-title">${empty.length} 件还没放素材 ${rightIcon}</summary>
        <ul class="pj-lines">${empty.map(w=>`<li><b class="ty-row-title">${esc(w.title)}</b>
          <button type="button" class="btn sm ty-note" data-work="${esc(w.projectId)}">开始做</button></li>`).join('')}</ul></details>` : ''}`;
    observeGroups();
  }
  function stripOpenFromUrl() {
    const params = new URLSearchParams(location.hash.slice(1));
    if (params.get('view') !== 'projects' || !params.has('open')) return;
    params.delete('open');
    const nextHash = params.toString();
    history.replaceState(null, '', `${location.pathname}${location.search}${nextHash ? '#' + nextHash : ''}`);
  }
  function activateWork(work, {files = false, trigger = null} = {}) {
    if (!work) return;
    if (!work.connected || choosing) openWork(ctx, work, null, trigger);
    else if (work.sourceMode === 'selection') readSource(work);
    else ctx.go(files ? 'files' : ((filmCount(work) ?? 0) > 0 ? 'film' : 'shots'), {projectId: work.projectId});
  }
  function validCount(v) {
    return v === null || (Number.isInteger(v) && v >= 0);
  }
  function load() {
    return ctx.read(feedback, async signal => {
      const {data} = await ctx.run('works.list',{selectionId:draft.selectionId},{signal});
      if (!Array.isArray(data.works) || data.works.some(w =>
        typeof w?.projectId !== 'string' || !w.projectId || typeof w.title!=='string' ||
        !Number.isInteger(w.revision) || typeof w.connected!=='boolean' ||
        (w.cover != null && typeof w.cover !== 'string') ||
        (w.connected && w.sourceMode==='workspace' &&
          ![w.videos,w.photos,w.versions].every(validCount)))) throw new Error();
      return data;
    }, data => {
      ({works,defaultTitle} = data);
      loadGen += 1;
      summaries.clear();
      queued.clear();
      inFlight.clear();
      paint();
      if (pendingOpen) {
        const targetId = pendingOpen;
        pendingOpen = '';
        stripOpenFromUrl();
        const work = works.find(w => w.projectId === targetId);
        if (work) activateWork(work);
        else feedback.innerHTML = `<div class="desk-state" role="status">${glyph('alert')}<strong class="ty-body">这台电脑上没有找到这件作品，下面是现在有的作品</strong></div>`;
      }
    }, {stoppable:true, detail:'已打开的作品还能继续使用。'});
  }
  root.addEventListener('dragover', event => event.preventDefault(), {signal});
  root.addEventListener('drop', event => {
    event.preventDefault();
    const trigger = root.querySelector('header [data-new]');
    if (!trigger.disabled) openWork(ctx,null,defaultTitle,trigger,event.dataTransfer);
  }, {signal});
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
      activateWork(work, {files: Boolean(d.files), trigger: button});
    }
  }, {signal});
  paint();
  load();
  window.addEventListener('pageshow', event => { if (event.persisted) load(); },{signal});
  return {get data(){ return works; }};
}

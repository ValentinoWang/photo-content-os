import {mediaSummary} from '/review-common.js';
import {esc} from '/review-view.js';

const sheet = new CSSStyleSheet();
sheet.replaceSync(`
.inbox-batches{container-type:inline-size;color:var(--ink);overflow-wrap:anywhere}
.inbox-batches :is(h1,h2,p){margin:0}
.inbox-batches [hidden],.inbox-batches [data-slot]:empty{display:none}
.inbox-batches .ty-note{color:var(--ink-3);max-width:44em}
.inbox-batches .head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:20px}
.inbox-batches .desk-actions{flex:none;gap:8px}
.inbox-batches [data-progress],.inbox-batches [data-partial] .desk-actions{
 justify-content:center;max-width:420px;margin:0 auto 20px;text-align:center;font-variant-numeric:tabular-nums}
.inbox-batches [data-feedback]:has([data-design-state=loading]) .desk-state{margin-bottom:0}
.inbox-batches .layout{display:grid;grid-template-columns:276px minmax(0,1fr);align-items:start;gap:24px}
.inbox-batches .list{display:grid;gap:8px;position:sticky;top:20px}
.inbox-batches .card{display:grid;grid-template-columns:62px minmax(0,1fr);align-items:center;gap:12px;padding:10px;
 text-align:left;border:0;border-radius:var(--r-lg);background:var(--panel);color:inherit;box-shadow:inset 0 0 0 1px var(--rule)}
@media(hover:hover){.inbox-batches .card:hover{box-shadow:inset 0 0 0 1px var(--ac-2)}}
.inbox-batches .card[aria-pressed=true]{background:var(--ac-bg);box-shadow:inset 0 0 0 1.5px var(--ac)}
.inbox-batches .card strong{display:block}
.inbox-batches .thumbs{display:grid;grid-template-columns:repeat(2,1fr);grid-auto-rows:1fr;gap:2px;
 height:62px;border-radius:var(--r-sm);overflow:hidden;background:var(--panel-2)}
.inbox-batches .thumbs img{width:100%;height:100%;min-height:0;min-width:0;object-fit:cover}
.inbox-batches .thumbs img:only-child{grid-column:1/-1}
.inbox-batches .warn{color:var(--warn-ink,var(--warn))}
.inbox-batches .batchform{display:grid;align-items:center;grid-template-columns:88px minmax(0,380px) minmax(0,1fr);
 gap:10px 16px;margin:14px 0;padding:16px 18px;background:var(--panel);border-radius:var(--r-lg);border:1px solid var(--rule)}
.inbox-batches .batchform label{display:contents}
.inbox-batches .naming{display:grid;gap:4px;font-variant-numeric:tabular-nums}
.inbox-batches summary{cursor:pointer;color:var(--ac-soft)}
.inbox-batches details p{margin-top:6px}
.inbox-batches [data-date]{display:flex;align-items:center;gap:12px;margin-top:12px}
.inbox-batches [data-date] input{max-width:200px}
.inbox-batches :is(input,select){width:100%;min-width:0;min-height:40px;padding:8px 10px;border:1px solid var(--rule);
 background:var(--panel);color:inherit;border-radius:var(--r-md)}
.inbox-batches [data-slot]:not(:empty){margin-top:14px}
@container(max-width:1060px){
 .inbox-batches .layout{grid-template-columns:minmax(0,1fr);gap:16px}
 .inbox-batches .list{position:static;display:flex;flex-direction:row;overflow-x:auto;padding:3px}
 .inbox-batches .card{flex:0 0 226px}
}
@container(max-width:700px){
 .inbox-batches .batchform{grid-template-columns:minmax(0,1fr);gap:6px;padding:14px}
 .inbox-batches .batchform small:not(:last-child){margin-bottom:8px}
 .inbox-batches .head{align-items:flex-start;flex-wrap:wrap}
 .inbox-batches .head .btn{padding-inline:10px}
}
`);

function dropPath(transfer) {
  if (transfer.files[0]?.path) return transfer.files[0].path;
  const url = transfer.getData('text/uri-list').split(/\r?\n/).find(line=>line.startsWith('file:///'));
  if (url) {
    try { return decodeURIComponent(new URL(url).pathname); }
    catch { return undefined; }
  }
}

function title(batch) {
  if (!batch.start) return '没有日期';
  const [,month,day] = batch.start.slice(0,10).split('-');
  return `${Number(month)} 月 ${Number(day)} 日 · ${batch.place || '没有地点'}`;
}

function card(batch, selected) {
  const warning = batch.groups.find(g=>g.warning)?.warning ||
    (!batch.start?'先填日期':!batch.place?'先填地点':'');
  const images = batch.thumbnails.filter(src=>/^data:image\/jpeg;base64,[\w+/=]+$/.test(src));
  return `<button type="button" class="card ty-body" data-batch="${esc(batch.id)}" aria-pressed="${selected}">
    <span class="thumbs">${images.map(src=>`<img alt="" src="${src}">`).join('')}</span>
    <span><strong class="ty-row-title">${esc(title(batch))}</strong>
    <span class="ty-note">${batch.groups.length} 个</span> <span class="ty-note warn">${esc(warning)}</span></span></button>`;
}

function validate(data) {
  if (!data?.scanId || !Number.isInteger(data.counts?.total) || !Array.isArray(data.batches) ||
      !Array.isArray(data.pending) || !Array.isArray(data.places) ||
      [...data.batches,...data.pending].some(b=>!b?.id || !Array.isArray(b.members) ||
        !Array.isArray(b.groups) || !Array.isArray(b.thumbnails) || typeof b.place!=='string' ||
        typeof b.note!=='string' || (b.start && typeof b.start!=='string'))) throw new Error();
  return data;
}

export function mount(ctx) {
  const {root,draft,signal} = ctx;
  document.adoptedStyleSheets.push(sheet);
  ctx.onDispose(()=>{ document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s=>s!==sheet); });
  root.innerHTML = `<div class="inbox-batches">
    <header class="head" data-design-id="inbox-head" data-design-component="screen-head">
      <div><h1 class="ty-page-title">整理台</h1><small class="ty-note" data-count></small></div>
      <div class="desk-actions"><button class="btn" data-refresh disabled>重新分批</button>
        <button class="btn" data-import>导入</button></div>
    </header>
    <div data-feedback></div>
    <div data-progress hidden class="desk-actions"><span class="ty-body" role="status"></span>
      <button class="btn">停下</button></div>
    <div data-saving></div><div data-empty></div><div data-partial></div>
    <div class="layout" hidden>
      <nav class="list" aria-label="这次的几批" data-design-id="inbox-batches" data-design-component="batchlist"></nav>
      <section>
        <header data-title data-design-component="screen-head">
          <h2 class="sec-title ty-secondary-page-title"></h2><small class="ty-note"></small>
          <label data-field data-date hidden><span class="field-label ty-field-label">补拍摄日期</span>
            <input type="date" class="ty-body"></label>
        </header>
        <div class="batchform" data-design-component="batchform">
          <label data-field><span class="field-label ty-field-label">放进</span><select class="ty-body" data-to></select></label>
          <small class="ty-note" data-work-note></small>
          <label data-field><span class="field-label ty-field-label">地点或活动</span>
            <input class="ty-body" data-batchplace maxlength="120" list="inbox-places"></label>
          <div class="ty-note naming" data-design-component="namebar"><span data-example></span><span data-directory></span>
            <details><summary>起名规则</summary>
              <p>按日期、地点或活动、画面、序号起名。没有日期就从地点写起，修过的加「已修」。</p>
              <p>待防抖、太暗记在标签里，名字不跟着变。</p>
              <p>同名接着编号。连拍共用名字，写成 G01-01、G01-02。实况照片和小视频同名。</p>
            </details></div>
          <label data-field><span class="field-label ty-field-label">记一句</span>
            <input class="ty-body" data-memo maxlength="1000" placeholder="谁入镜了、哪几条必须留"></label>
          <small class="ty-note">可以不写。AI 看不出来的才写，以后找它用得上</small>
        </div>
        <datalist id="inbox-places"></datalist>
        <div data-slot="target"></div><div data-slot="names"></div><div data-slot="long"></div>
        <div data-slot="rename"></div><div data-slot="copies"></div><div data-slot="archive"></div>
        <div data-slot="tiers"></div>
      </section>
    </div></div>`;
  const $ = selector=>root.querySelector(selector);
  const feedback = $('[data-feedback]'), empty = $('[data-empty]'), refresh = $('[data-refresh]');
  const place = $('[data-batchplace]'), memo = $('[data-memo]'), target = $('[data-to]');
  const edits = draft.batchEdits ??= {};
  let busy=false, scan, selected, works = [], failedWorks = false;
  const inbox = ctx.inbox = {save, refresh:()=>load(draft.folderRef)};
  function example() {
    const day = selected.start?.slice(0,10).replaceAll('-','');
    const parts = [day,place.value.trim()].filter(Boolean);
    $('[data-example]').textContent = '改名后 ' + [...parts,'画面','01'].join('_');
    $('[data-work-note]').textContent = failedWorks ? '作品没读到，已填的内容还在' : '';
    $('[data-directory]').textContent = parts.length ?
      '原片归到 ' + (day ? day.slice(0,4)+' / ' : '') + parts.join('_') : '还没说日期和地点';
    if (inbox.batch===selected) inbox.previewNames?.();
  }
  function controls() {
    refresh.disabled = busy || !draft.folderRef;
    $('[data-import]').disabled = busy;
    const resume = $('[data-partial] button');
    if (resume) resume.disabled = busy;
  }
  function render() {
    const all = scan ? [...scan.batches,...scan.pending] : [];
    const rows = draft.filter ? all.filter(b=>title(b).includes(draft.filter)) : all;
    const counts = scan?.counts;
    $('[data-count]').textContent = counts ? `${counts.total} 个新素材，分成 ${counts.batches} 批` +
      (counts.pending ? `，${counts.pending} 个没有日期` : '') : '';
    $('[data-partial]').innerHTML = counts?.disconnected ? ctx.stateBlock('error',{
      title:'盘没插，已读到的素材还在',detail:'插回原来的盘，再试一次'}) :
      counts?.incomplete ? '<div class="desk-actions"><span class="ty-body">还没读完，已读到的批次可以看</span><button class="btn">接着读</button></div>' :
      counts?.placeholders ? `<p class="ty-note warn">${Number(counts.placeholders)} 个还没下载，下载后再重新分批</p>` : '';
    controls();
    $('.layout').hidden = !rows.length;
    empty.innerHTML = rows.length || counts?.incomplete || counts?.disconnected ? '' : all.length ?
      ctx.stateBlock('filtered',{filter:draft.filter}) : ctx.stateBlock('empty',{action:'pick'});
    if (!rows.length) {
      selected = null;
      Object.assign(inbox,{scan,batch:null});
      return;
    }
    selected = rows.find(b=>b.id===draft.batchId) || rows[0];
    const batch = selected;
    draft.batchId = batch.id;
    const local = edits[batch.id] || {};
    const first = all.indexOf(batch) === 0;
    const titleId = !batch.start ? 'inbox-title-b4' : !batch.place ? 'inbox-title-b3' :
      first ? 'inbox-title-b2' : 'inbox-title-b1';
    $('[data-title]').dataset.designId = titleId;
    $('.batchform').dataset.designId = first?'inbox-to-road':'inbox-to-lake';
    $('.list').innerHTML = rows.map(b=>card(b,b===batch)).join('');
    $('h2').textContent = title(batch);
    const photos = batch.groups.filter(g=>g.kind==='image').length;
    const videos = batch.groups.filter(g=>g.kind==='video').length;
    $('[data-date]').hidden = !!batch.start || ctx.catalog.some(op=>op.slots?.some(slot=>slot.module==='inbox-names'));
    $('[data-date] input').value = local.capturedDate ?? '';
    const start = batch.start?.slice(11,16), end = batch.end?.slice(11,16);
    const range = start && end && !batch.dateOnly ? '，' + (start===end ? start : start+' 到 '+end) + ' 拍的' : '';
    $('[data-title] small').textContent = `来自${scan.sourceLabel} · ${mediaSummary({photos,videos})}${range}`;
    place.value = local.placeOrEvent ?? batch.place;
    memo.value = local.note ?? batch.note;
    $('datalist').replaceChildren(...scan.places.map(name=>new Option(name,name)));
    target.replaceChildren(...works.map(w=>new Option(w.title,w.projectId)),
      new Option('新建一件作品','new'),new Option('只归档，不放进作品',''));
    target.value = local.target ?? ctx.projectId ?? '';
    if (target.selectedIndex<0) target.value = '';
    example();
    Object.assign(inbox,{scan,batch,target:target.value});
    root.dispatchEvent(new CustomEvent('inbox:batch',{detail:inbox}));
  }

  async function follow(job, signal) {
    const progress = $('[data-progress]');
    const stop = progress.querySelector('button');
    const detail = progress.querySelector('span');
    let requested = false;
    const delay = setTimeout(()=>{ progress.hidden=false; },300);
    stop.disabled = false;
    stop.onclick = ()=>{ requested=true; stop.disabled=true; };
    try {
      while (['queued','running','stopping'].includes(job.state)) {
        if (typeof job.step!=='string') throw new Error();
        detail.textContent = job.step;
        stop.disabled = requested || job.state==='stopping';
        await new Promise(resolve=>setTimeout(resolve,400));
        signal.throwIfAborted();
        const action = requested ? 'stop' : 'show';
        requested = false;
        const {data} = await ctx.run('footage.job',{jobId:job.jobId,action},{signal});
        if (data?.jobId!==job.jobId) throw new Error();
        job=data;
      }
      if (!['done','stopped','interrupted','failed'].includes(job.state)) throw new Error();
      return job;
    } finally {
      clearTimeout(delay);
      progress.hidden=true;
      stop.onclick=null;
    }
  }

  function load(ref, droppedPath, jobId, action='show') {
    const options = {allow:()=>load(),label:'重新选择文件夹'};
    if (!scan) empty.replaceChildren();
    return ctx.read(feedback,async signal=>{
      busy=true;
      controls();
      try {
        if (!ref && !jobId) {
          const {data} = await ctx.run('folders.pick',{droppedPath},{signal,timeout:125000});
          if (data.cancelled) return null;
          if (!data.folderRef) throw new Error();
          ref = data.folderRef;
        }
        const {data} = jobId ? await ctx.run('footage.job',{jobId,action},{signal}) :
          await ctx.run('footage.add',{folderRef:ref},{signal});
        if (!data?.jobId || (jobId && jobId!==data.jobId)) throw new Error();
        jobId = draft.reading = data.jobId;
        draft.sourceRef = ref;
        action='show';
        const job = await follow(data,signal);
        if (job.state==='failed') action='resume';
        const result = await ctx.run('footage.list',{jobId},{signal});
        if (job.state==='failed') throw new Error();
        return validate(result.data);
      } catch (error) {
        if (error.code==='placeholder') options.title='素材还没下载。请先下载到电脑，再试一次';
        if (error.code==='folder_denied') options.title=error.folder?.message || '没有读取文件夹的权限';
        if (error.code==='stale_batch' && jobId) {
          options.title='上次还没读完，再试一次就能接着读';
          action='resume';
        }
        throw error;
      } finally {
        if (!signal.aborted) {
          busy=false;
          controls();
        }
      }
    },data=>{
      if (data) {
        draft.folderRef=ref;
        draft.jobId=jobId;
        delete draft.reading;
        delete draft.sourceRef;
        scan = data;
      }
      render();
    },options);
  }

  function save(changes={}, batchId=selected?.id) {
    if (!selected) return;
    const {placeOrEvent,note,capturedDate} = edits[batchId] || {};
    const updates = {placeOrEvent,note,capturedDate,...changes};
    const source = draft.jobId ? {jobId:draft.jobId} : {folderRef:draft.folderRef};
    return ctx.read($('[data-saving]'),async signal=>{
      const {data} = await ctx.run('footage.add',{...source,batchId,...updates},{signal});
      return validate(data);
    },data=>{
      const edit = edits[batchId];
      if (edit) for (const k of ['placeOrEvent','note','capturedDate']) if (edit[k]===updates[k]) delete edit[k];
      if (scan?.scanId!==data.scanId) return;
      scan=data;
      render();
    });
  }

  root.addEventListener('dragover',event=>event.preventDefault(),{signal});
  root.addEventListener('drop',event=>{
    event.preventDefault();
    if (!busy) load(null,dropPath(event.dataTransfer));
  },{signal});
  $('[data-import]').onclick=()=>load();
  refresh.onclick=inbox.refresh;
  $('[data-partial]').onclick=event=>{ if (event.target.closest('button')) load(draft.folderRef,null,draft.jobId,'resume'); };
  empty.onclick=event=>{
    const action = event.target.closest('button')?.dataset.stateAction;
    if (action==='clear') { delete draft.filter; render(); }
    if (action==='pick') load();
  };
  $('.list').onclick=event=>{
    const button = event.target.closest('[data-batch]');
    if (button) {
      draft.batchId = button.dataset.batch;
      render();
      $('.list [aria-pressed=true]').focus({preventScroll:true});
    }
  };
  place.oninput=memo.oninput=()=>{
    Object.assign(edits[selected.id] ??= {},{placeOrEvent:place.value,note:memo.value});
    example();
  };
  place.onchange=memo.onchange=()=>save();
  $('[data-date] input').onchange=event=>{
    if (!event.target.value) return;
    (edits[selected.id] ??= {}).capturedDate = event.target.value;
    save();
  };
  target.onchange=()=>{
    (edits[selected.id] ??= {}).target = inbox.target = target.value;
    root.dispatchEvent(new CustomEvent('inbox:batch',{detail:inbox}));
  };
  if (draft.reading) load(draft.sourceRef,null,draft.reading);
  else if (draft.folderRef) load(draft.folderRef,null,draft.jobId);
  else render();
  ctx.run('works.list',{}).then(({data})=>{
    if (!Array.isArray(data.works)) throw new Error();
    works=data.works;
  }).catch(()=>{ failedWorks=true; }).finally(()=>{ if (!signal.aborted && scan) render(); });
}

import {esc} from '/review-view.js';
import {actionbar, sheet} from '/ui/desk.js';

const SCENE_PREVIEW_LIMIT = 5;

const style = new CSSStyleSheet();
style.replaceSync(`
.inbox-names,.name-peek{display:grid;gap:16px;min-width:0;overflow-wrap:anywhere}
.inbox-names :empty:is([data-results],[data-missing],[data-offer],[data-status],[data-slot]){display:none}
.inbox-names :is(.namehead,.where-row){display:flex;align-items:center;gap:12px;justify-content:space-between}
.inbox-names .namehead{flex-wrap:nowrap;align-items:center;margin-bottom:12px}
.inbox-names .namehead>div{flex:1;min-width:0}
.inbox-names .namehead>.btn{flex:none;white-space:nowrap}
.inbox-names .namehead .ty-note{margin-top:3px;color:var(--ink-3)}
.inbox-names .fixcard,.inbox-names .scenecard{background:var(--panel);border-radius:16px;padding:16px 18px;box-shadow:var(--shadow-card)}
.inbox-names .fixcard{box-shadow:var(--shadow-card),inset 0 0 0 1px var(--warn-line)}
.inbox-names .fixcard [data-all]{border-color:transparent;background:transparent;box-shadow:none;color:var(--ac-soft);padding-inline:8px}
@media(hover:hover){.inbox-names .fixcard [data-all]:hover{background:var(--ac-bg)}}
.inbox-names .fixes{display:grid;margin:0 -18px -16px}
.inbox-names .fixrow{display:grid;grid-template-columns:84px minmax(0,1fr) auto;gap:14px;align-items:center;
 border-top:1px solid var(--rule);padding:11px 18px}
.inbox-names .fix-thumb{position:relative;display:block;width:84px;height:54px;border:0;padding:0;border-radius:7px;
 overflow:hidden;background:var(--raise)}
.inbox-names .fix-thumb img,.inbox-names .fix-thumb .thumb{width:100%;height:100%;aspect-ratio:auto;border-radius:0;object-fit:cover;display:block}
.inbox-names .idn{position:absolute;left:5px;top:5px;display:grid;place-items:center;min-width:20px;height:20px;padding:0 5px;
 border-radius:999px;background:var(--panel);color:var(--ink);font-weight:600;line-height:1;box-shadow:0 1px 2px rgba(21,32,33,.16)}
.inbox-names .rowtext{min-width:0}
.inbox-names .rowtext .ty-note{margin-top:3px;color:var(--ink-3);overflow-wrap:anywhere}
.inbox-names .old{text-decoration:line-through;text-decoration-color:var(--ink-5);color:var(--ink-3)}
.inbox-names .res{color:var(--ink-2)}
.inbox-names .fixrow>.btn{flex:none;white-space:nowrap}
.inbox-names .where-row{border-top:1px solid var(--rule);padding:12px 0}
.inbox-names .plain{display:grid;gap:5px;border:0;background:none;padding:0;color:inherit;text-align:left;min-width:0}
.inbox-names .thumb,.inbox-names img{display:grid;place-items:center;width:100%;aspect-ratio:16/10;object-fit:cover;
 border-radius:8px;background:var(--raise);color:var(--ink-2)}
.inbox-names .scn{display:grid;gap:16px;margin-top:4px}
.inbox-names .scenegroup{display:grid;grid-template-columns:92px minmax(0,1fr);gap:14px;align-items:start}
.inbox-names .scenegroup+.scenegroup{padding-top:16px;border-top:1px solid var(--rule)}
.inbox-names .scn-head .ty-note{margin-top:2px;color:var(--ink-3)}
.inbox-names .scenegrid{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:10px;align-items:start}
.inbox-names .scene-cell{width:100%}
.inbox-names .scene-cell span.ty-body{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;overflow:hidden;word-break:break-all}
@media(hover:hover){.inbox-names .scene-cell:hover img,.inbox-names .scene-cell:hover .thumb{outline:2px solid var(--ac-2);outline-offset:1px}}
.inbox-names .scene-more{display:grid;place-items:center;width:100%;aspect-ratio:16/10;border:1px solid var(--rule);
 border-radius:8px;background:var(--panel-2);color:var(--ac-soft);padding:6px;text-align:center}
@media(hover:hover){.inbox-names .scene-more:hover{border-color:var(--ac-2);background:var(--ac-bg)}}
.inbox-names .allgood{color:var(--ok,var(--ac-soft));margin:0}
.inbox-names .where-row input{max-width:220px}
.inbox-names [data-results]{display:grid;gap:16px}
dialog.desk-sheet:has(.name-peek){background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal)}
.name-peek [data-slot]:empty{display:none}
.name-peek img{width:100%;max-height:36dvh;object-fit:contain;background:var(--panel-2);border-radius:var(--r-md)}
.name-peek label{display:grid;gap:6px;margin:10px 0}
.name-peek input{border:1px solid var(--rule);border-radius:var(--r-md);background:var(--panel);color:inherit;padding:10px;width:100%}
.name-peek summary{cursor:pointer;color:var(--ac-soft)}
.name-peek p{margin:0;max-width:44em}
@container(max-width:580px){
 .inbox-names .fixcard,.inbox-names .scenecard{padding:14px}
 .inbox-names .fixes{margin:0 -14px -14px}
 .inbox-names .fixrow{grid-template-columns:76px minmax(0,1fr) auto;gap:10px;padding:11px 14px}
 .inbox-names .fix-thumb{width:76px;height:52px}
 .inbox-names .fixrow>.btn{padding-inline:10px}
 .inbox-names .where-row{flex-wrap:wrap}
 .inbox-names .scenegroup{grid-template-columns:minmax(0,1fr);gap:10px}
 .inbox-names .scn-head{display:flex;align-items:baseline;gap:8px}
 .inbox-names .scenegrid{grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}
}
`);

function thumb(row) {
  return /^data:image\/jpeg;base64,[\w+/=]+$/.test(row.thumbnail) ?
    `<img alt="" loading="lazy" src="${row.thumbnail}">` : '<span class="thumb ty-note">暂无小图</span>';
}

function shortName(row) {
  if (row.directoryOnly) return row.original;
  const match = /_(G\d+-\d+|\d+)(?:_已修)?(?:\.[^.]+)?$/.exec(row.name || '');
  const label = row.picture || row.original;
  return match ? `${label} ${match[1]}` : label;
}

function checked(data) {
  if (!data?.planId || !Number.isInteger(data.revision) || !Array.isArray(data.names) ||
      !Array.isArray(data.uncertain) || data.names.some(n=>!n.assetId || !n.name || !Array.isArray(n.tags) ||
        ['original','picture','scene','place','date','reason'].some(k=>typeof n[k]!=='string'))) throw new Error();
  return data;
}

function sentence(row) {
  const place = row.place ? '在'+row.place+'拍的' : '';
  const scene = row.scene ? '，放在「'+row.scene+'」' : '';
  const tags = row.tags.length ? '搜'+row.tags.join('、')+'都能找到它。' : '';
  return place+(row.picture || '画面还没填')+scene+'。'+tags;
}

function missingRows(host, scan, batch, edits, save, place) {
  host.replaceChildren();
  for (const date of [false,true]) {
    if (date ? batch.start : batch.place) continue;
    const id = date ? 'inbox-when' : 'inbox-where';
    const key = date ? 'capturedDate' : 'placeOrEvent';
    const rows = date ? scan.pending : [...scan.batches,...scan.pending].filter(b=>!b.place);
    const block = document.createElement('section');
    block.dataset.designId = id;
    block.innerHTML = `<div class="namehead"><div><h2 class="sec-title ty-section-title">${date?'哪天拍的？':'在哪拍的，或者是什么活动？'}</h2>
      <p class="ty-note">${date?'不拿导入时间当拍摄时间':'说过的地点会记住，下次不用再说'}</p></div>
      <button type="button" class="btn" aria-expanded="false">分开填</button></div>`;
    for (const [index,b] of rows.entries()) {
      const value = edits[b.id]?.[key] ?? '';
      const title = b.start ? b.start.slice(0,10) : '第 '+(index+1)+' 组';
      const line = document.createElement('div');
      line.className='where-row ty-body';
      line.innerHTML=`<span>${esc(title)}，${b.groups.length} 个</span><strong>${esc(value || '还没说')}</strong>
        <label data-field hidden><span class="field-label ty-field-label">${date?'拍摄日期':'地点或活动'}</span>
        <input type="${date?'date':'text'}" class="ty-body" maxlength="120" value="${esc(value)}" ${date?'':'list="inbox-places"'}></label>`;
      const field = line.querySelector('input');
      field.oninput=()=>{
        (edits[b.id] ??= {})[key]=field.value;
        line.querySelector('strong').textContent=field.value || '还没说';
        if (!date && batch.id===b.id) {
          place.value=field.value;
          place.dispatchEvent(new Event('input'));
        }
      };
      field.onchange=()=>{ if (field.value) save({[key]:field.value}, b.id); };
      block.append(line);
    }
    const toggle = block.querySelector('button');
    toggle.onclick=()=>{
      const show = toggle.getAttribute('aria-expanded')!=='true';
      toggle.setAttribute('aria-expanded',String(show));
      toggle.textContent=show?'收起':'分开填';
      for (const label of block.querySelectorAll('label')) label.hidden=!show;
    };
    host.append(block);
  }
}

function byScene(rows, lake, remaining, expanded) {
  const groups = new Map();
  for (const row of rows) {
    const label = row.scene || row.place || '还没分场景';
    if (!groups.has(label)) groups.set(label,[]);
    groups.get(label).push(row);
  }
  if (!rows.length) return '';
  return `<section class="scenecard" data-design-id="${lake?'inbox-scenes-lake':'inbox-scenes'}" data-design-component="scenegroup">
    <header class="namehead"><div><h2 class="sec-title ty-card-title">${remaining?'其余 ':''}${rows.length} 个，按场景放好了</h2>
      <p class="ty-note">名字不对就点那张图，放大看、当场改</p></div></header>
    <div class="scn">${[...groups].map(([scene,items])=>{
      const open = expanded.has(scene);
      const hiddenCount = !open && items.length > SCENE_PREVIEW_LIMIT ? items.length - SCENE_PREVIEW_LIMIT : 0;
      const shown = hiddenCount ? items.slice(0, SCENE_PREVIEW_LIMIT) : items;
      const more = hiddenCount ? `<button type="button" class="scene-more ty-note" data-more="${esc(scene)}">还有 ${hiddenCount} 个</button>` :
        open && items.length > SCENE_PREVIEW_LIMIT ? `<button type="button" class="scene-more ty-note" data-more="${esc(scene)}">收起</button>` : '';
      return `<div class="scenegroup"><div class="scn-head"><strong class="ty-row-title">${esc(scene)}</strong>
        <small class="ty-note">${items.length} 个</small></div>
        <div class="scenegrid">${shown.map(row=>`<button type="button" class="plain scene-cell ty-body" data-open="${esc(row.assetId)}" data-full-name="${esc(row.assetId)}" title="${esc(row.name)}">
          ${thumb(row)}<span class="ty-body">${esc(shortName(row))}</span>
        </button>`).join('')}${more}</div></div>`;
    }).join('')}</div></section>`;
}

function fixes(rows) {
  return `<section class="fixcard" data-design-id="inbox-fix" data-design-component="fixrow">
    <header class="namehead"><div><h2 class="sec-title ty-card-title">先看这 ${rows.length} 个，名字拿不准</h2>
      <p class="ty-note">不对的说号码就行，比如「1 是隧道口」。点小图能放大、能播放</p></div>
      <button type="button" class="btn ty-note" data-all>都对</button></header>
    <div class="fixes">${rows.map((row,i)=>`<div class="fixrow">
      <button type="button" class="fix-thumb" aria-label="查看第 ${i+1} 个" data-open="${esc(row.assetId)}">${thumb(row)}<span class="idn ty-label">${i+1}</span></button>
      <div class="rowtext"><strong class="ty-body">${esc(row.reason)}</strong>
        <p class="ty-note"><span class="old">${esc(row.original)}</span> 改成 <span class="res" data-name="${esc(row.assetId)}">${esc(row.name)}</span></p></div>
      <button type="button" class="btn ty-note" data-confirm="${esc(row.assetId)}">就这样</button></div>`).join('')}</div></section>`;
}

export function mount(ctx) {
  const {root,inbox,signal,draft}=ctx;
  const parent = root.closest('.inbox-batches');
  const place = parent.querySelector('[data-batchplace]');
  const memo = parent.querySelector('[data-memo]');
  const pending = draft.nameEdits ??= {};
  document.adoptedStyleSheets.push(style);
  root.innerHTML = `<div class="inbox-names"><div data-slot="say"></div><div data-missing></div>
    <div data-status></div><div data-offer></div><div data-results></div></div>`;
  const $ = selector=>root.querySelector(selector);
  const results=$('[data-results]'), offer=$('[data-offer]');
  let rows=[], plan, batchKey, dialog, feedback=$('[data-status]');
  const expandedScenes = new Set();

  const clean=value=>value.replace(/[^\p{L}\p{N} ._-]+/gu,'_').replace(/^[ ._]+|[ ._]+$/g,'').slice(0,28);
  function preview() {
    if (!plan || plan.batchId!==inbox.batch?.id) return;
    const names = new Map();
    for (const row of rows) {
      const next = clean(place.value);
      const prefix = [row.date,clean(row.place)].filter(Boolean).join('_');
      const name = row.directoryOnly || row.placeBy==='manual' || row.place!==plan.place ? row.name :
        [[row.date,next].filter(Boolean).join('_'),row.name.slice(prefix ? prefix.length+1 : 0)].filter(Boolean).join('_');
      names.set(row.assetId,name);
    }
    for (const node of results.querySelectorAll('[data-name]')) node.textContent=names.get(node.dataset.name);
    for (const node of results.querySelectorAll('[data-full-name]')) node.title=names.get(node.dataset.fullName) || '';
    if (rows.length) parent.querySelector('[data-example]').textContent='改名后 '+names.get(rows[0].assetId);
  }
  inbox.previewNames=preview;

  function paint() {
    const unsure = rows.filter(r=>r.uncertain);
    const rest = rows.filter(r=>!r.uncertain);
    const lake = inbox.scan.batches.indexOf(inbox.batch)>0;
    const good = `<p class="allgood ty-body" data-design-id="inbox-good">${rows.length} 个名字都起好了，没有拿不准的</p>`;
    results.innerHTML=rows.length ? (unsure.length ? fixes(unsure) : good)+byScene(rest,lake,unsure.length,expandedScenes) :
      ctx.stateBlock('empty',{action:'pick'});
    preview();
  }

  function refresh(quote) {
    if (!inbox.batch) return;
    const key=batchKey;
    const edits = pending[key] ??= {};
    const manual=Object.values(edits);
    const args={scanId:inbox.scan.scanId,batchId:inbox.batch.id,place:place.value.trim(),note:memo.value,manual,quote};
    if (plan && (manual.length || quote)) args.planRevision=plan.revision;
    const options={allow:()=>parent.querySelector('[data-import]').click(),label:'重新选择文件夹'};
    return ctx.read(feedback,async requestSignal=>{
      try {
        const {data}=await ctx.run('footage.draft',args,{signal:requestSignal,timeout:quote?120000:15000});
        return checked(data);
      } catch (error) {
        options.title=({name_collision:'有两个名字相同，请核对这一组',folder_denied:'没有读取文件夹的权限',
          approval_required:'看图范围或费用变了，请重新确认',charge_unknown:'上一次看图还没有结果，请先核对',
          stale_revision:'名字有变化，请重新读取',vision_unavailable:'暂时不能看图，仍可手填'})[error.code];
        throw error;
      }
    },data=>{
      if (key!==batchKey || data.batchId!==inbox.batch?.id) return;
      for (const item of manual) if (edits[item.assetId]===item) delete edits[item.assetId];
      inbox.plan=plan=data;
      rows=data.names.filter(n=>n.representative===n.assetId);
      offer.innerHTML=data.quote ? `<p class="ty-note">看 ${Number(data.quote.frames)} 张图，调用一次，最多 ${Number(data.quote.cap)} 元。名字和标签一起写。</p>`+
        actionbar([{action:'approve',label:'同意看图',primary:true}]) :
        data.canReview ? actionbar([{action:'request',label:'看起名报价'}]) : '';
      paint();
      parent.dispatchEvent(new CustomEvent('inbox:plan',{detail:inbox,bubbles:true}));
    },options);
  }

  function update(changes) {
    const edits=pending[batchKey] ??= {};
    for (const change of changes) edits[change.assetId]={...edits[change.assetId],...change};
    return refresh();
  }

  function peek(row) {
    const body=document.createElement('div');
    body.className='name-peek';
    body.dataset.designId='inbox-peek';
    body.dataset.designComponent='peek';
    const fields={place:'地点或活动',picture:'画面是什么',scene:'放进哪个场景',tags:'标签，以后找它用'};
    const edit={...row,...pending[batchKey]?.[row.assetId]};
    body.innerHTML=`${thumb(row)}<p class="ty-note">${esc(row.name)}</p><p class="ty-body" data-sentence>${esc(sentence(edit))}</p>
      <div data-slot="say"></div><details><summary class="ty-body">分开改</summary>
      ${Object.entries(fields).map(([key,label])=>`<label data-field><span class="field-label ty-field-label">${label}</span>
        <input class="ty-body" maxlength="120" name="${key}" value="${esc(key==='tags'?edit.tags.join('、'):edit[key])}"></label>`).join('')}</details>
      ${actionbar([{action:'cancel',label:'关掉'},{action:'save',label:'就这样',primary:true}])}`;
    dialog=sheet({title:row.picture || row.original,body,onClose:()=>{dialog=null;}});
    const changes={assetId:row.assetId,confirmed:true};
    body.oninput=event=>{
      const {name,value}=event.target;
      changes[name]=name==='tags' ? value.split(/[、,，\s]+/).filter(Boolean) : value.trim();
      body.querySelector('[data-sentence]').textContent=sentence({...edit,...changes});
    };
    body.onclick=event=>{
      const action=event.target.closest('button')?.dataset.action;
      if (action==='save') {
        if (!row.directoryOnly && !(changes.picture ?? edit.picture)) {
          body.querySelector('details').open=true;
          body.querySelector('[name=picture]').focus();
          return;
        }
        update([changes]);
      }
      if (action) dialog.close();
    };
  }

  results.onclick=event=>{
    const button=event.target.closest('button');
    if (!button) return;
    const {open,confirm,stateAction,more}=button.dataset;
    if (stateAction==='pick') parent.querySelector('[data-import]').click();
    if (more) {
      if (expandedScenes.has(more)) expandedScenes.delete(more);
      else expandedScenes.add(more);
      paint();
      return;
    }
    if (open) peek(rows.find(r=>r.assetId===open));
    if (confirm || button.hasAttribute('data-all')) {
      const chosen=rows.filter(r=>r.uncertain && (!confirm || r.assetId===confirm));
      const missing=chosen.find(r=>!r.picture);
      if (missing) peek(missing);
      else update(chosen.map(r=>({assetId:r.assetId,confirmed:true})));
    }
  };
  offer.onclick=event=>{
    const button=event.target.closest('button');
    if (!button) return;
    button.disabled=true;
    refresh({action:button.dataset.action,askId:plan.quote?.askId}).finally(()=>{button.disabled=false;});
  };
  function batch() {
    if (!inbox.batch) return;
    const key=inbox.scan.scanId+':'+inbox.batch.id;
    if (key!==batchKey) {
      batchKey=key;
      dialog?.close();
      expandedScenes.clear();
      rows=[];
      inbox.plan=plan=null;
      results.replaceChildren();
      offer.replaceChildren();
      const host=document.createElement('div');
      host.dataset.status='';
      feedback.replaceWith(host);
      feedback=host;
    }
    missingRows($('[data-missing]'),inbox.scan,inbox.batch,draft.batchEdits,inbox.save,place);
    refresh();
  }
  inbox.refreshNames=refresh;
  parent.parentElement.addEventListener('inbox:batch',batch,{signal});
  batch();
  return ()=>{
    dialog?.close();
    document.adoptedStyleSheets=document.adoptedStyleSheets.filter(s=>s!==style);
  };
}

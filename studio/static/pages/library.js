// H01 mounts this module once per visit. Slot roots stay mounted across searches.
const styles = new CSSStyleSheet();
styles.replaceSync(`
.lib10{container-type:inline-size;overflow-wrap:anywhere;color:var(--ink)}
.lib10 [hidden]{display:none!important}
.lib10 :is(h1,h2,p){margin:0}
.lib10 :is(p,dd){max-width:44em}
.lib10 .ty-note{color:var(--ink-3)}
.lib10 :is(.lib-head,.lib-fine,.lib-recent,.lib-meta,.lib-links){display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.lib10 .lib-head{justify-content:space-between;margin-bottom:20px}
.lib10 .lib-head p{margin-top:5px}
.lib10 .findbar{display:grid;grid-template-columns:minmax(0,1fr) 184px;gap:10px}
.lib10 :is(input,select){background:var(--panel);border:1px solid var(--rule-2);border-radius:var(--r-md);padding:10px 12px;min-height:44px;min-width:0;width:100%;color:var(--ink)}
.lib10 .findbar label{display:flex;position:relative}
.lib10 .findbar input{padding-left:42px}
.lib10 .findbar svg{position:absolute;left:14px;top:13px;color:var(--ink-3)}
.lib10 :focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.lib10 .lib-recent{margin-top:6px}
.lib10 .lib-recent button,.lib10 .lib-chip{border:0;background:var(--raise);border-radius:var(--r-pill);padding:5px 10px;color:var(--ink-2)}
.lib10 .lib-body{display:grid;grid-template-columns:minmax(0,1fr) 332px;gap:20px;margin-top:18px;align-items:start}
.lib10 .lib-fine{justify-content:space-between;margin-bottom:14px}
.lib10 .lib-fine label{flex:1 1 200px;max-width:390px;min-width:0}
.lib10 .lib-fine .btn{min-height:44px}
.lib10 .lib-wall{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:20px 14px}
.lib10 .lib-card{display:grid;align-self:start;gap:5px;min-width:0;text-align:left;border:0;background:none;padding:0}
.lib10 .lib-pic{position:relative;display:grid;place-items:center;background:var(--raise);color:var(--ink-2);border-radius:var(--r-md);overflow:hidden;aspect-ratio:16/10;margin-bottom:5px;width:100%}
.lib10 .lib-pic img{position:absolute;width:100%;height:100%;object-fit:cover}
.lib10 .lib-card[aria-pressed=true] .lib-pic{outline:3px solid var(--ac);outline-offset:1px}
.lib10 .lib-pic small{position:absolute;bottom:8px;right:8px;background:var(--media-bg);color:var(--media-ink);border-radius:var(--r-sm);padding:3px 6px}
.lib10 .lib-pic b{position:absolute;top:8px;left:8px;background:var(--ok-bg);color:var(--ok);padding:4px 8px;border-radius:var(--r-pill)}
.lib10 .lib-side{min-width:0;border-radius:var(--r-lg);background:var(--panel);box-shadow:var(--shadow-card);border:1px solid var(--rule);overflow:hidden}
.lib10 .lib-side .lib-pic{aspect-ratio:21/10;border-radius:0;margin:0}
.lib10 .lib-pad{display:grid;gap:12px;padding:18px}
.lib10 .lib-pad>[data-summary],.lib10 [data-fields]{display:contents}
.lib10 .lib-pad>[data-slot]:empty,.lib10 [data-slot="said"]:not(:empty)+[data-spoken],.lib10 .lib-links:empty{display:none}
.lib10 .lib-meta{border-top:1px solid var(--rule);padding-top:10px;align-items:start}
.lib10 .lib-meta strong{flex:0 0 60px}
.lib10 .lib-meta div{flex:1;min-width:0}
.lib10 .lib-chip{display:inline-block;margin:0 4px 4px 0}
.lib10 .lib-picks:not(:empty){display:grid;gap:6px;margin-bottom:16px}
.lib10 .lib-picks button{display:grid;gap:4px;padding:12px;text-align:left;border:1px solid var(--rule);background:var(--panel);border-radius:var(--r-md)}
.lib10 .lib-picks button[aria-pressed=true]{background:var(--ac-bg);border-color:var(--ac)}
.lib10 .lib-warning{background:var(--warn-bg);color:var(--warn);border-radius:var(--r-md);padding:10px}
.lib10 [data-more]{display:block;margin:18px auto}
.lib10 [data-close]{display:none}
.lib10 dialog{color:var(--ink);padding:0;border:0;border-radius:var(--r-lg);width:min(380px,100%);max-height:90dvh;overscroll-behavior:contain;background:var(--panel);box-shadow:var(--shadow-modal)}
.lib10 dialog[open]{position:fixed;inset:auto 0 0 auto;margin:0}
.lib10 dialog[open] [data-close]{display:block;position:absolute;right:12px;top:12px;min-width:42px;min-height:42px}
@container (min-width:1320px){.lib10 .lib-wall{grid-template-columns:repeat(5,minmax(0,1fr))}}
@media(max-width:1180px){
 .lib10 .lib-body{grid-template-columns:minmax(0,1fr)}
 .lib10 .lib-wall{grid-template-columns:repeat(3,minmax(0,1fr))}
 .lib10 .lib-card[aria-pressed=true] .lib-pic{outline:0}
}
@media(max-width:680px){
 .lib10 .lib-wall{grid-template-columns:repeat(2,minmax(0,1fr));gap:20px 12px}
 .lib10 .findbar{grid-template-columns:minmax(0,1fr);gap:8px}
 .lib10 .lib-fine p{flex-basis:100%}
 .lib10 :is(input,select){font-size:var(--ty-card-title-size)}
 .lib10 dialog[open]{width:100%;max-width:100%;border-radius:var(--r-lg) var(--r-lg) 0 0}
}
`);

const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ref = ({assetId,version}) => ({assetId,version});
const same = (a,b) => a?.assetId === b?.assetId && a?.version === b?.version;
function clock(ms) {
  const fraction = String(ms%1000).padStart(3,'0').replace(/0+$/,'');
  return Math.floor(ms/60000)+':'+String(Math.floor(ms/1000)%60).padStart(2,'0')+(fraction?'.'+fraction:'');
}
const range = item => item.需补看 ? '还没细看' : clock(item.startMs)+' 到 '+clock(item.endMs);
const projectName = item => item.projectName || (item.projectId ? '已关联项目' : '单独归档');
function picture(item) {
  const label = item.best ? '特别好' : item.starred ? '已收藏' : '';
  return `<span class="lib-pic ty-note"><span data-thumb>${item.hasThumbnail?'正在读小图':'还没有小图'}</span>
    ${label?`<b class="ty-label">${label}</b>`:''}
    ${item.durationMs?`<small class="ty-label">${clock(item.durationMs)}</small>`:''}</span>`;
}

function card(item, index) {
  return `<button type="button" class="lib-card" data-asset="${index}" aria-pressed="false">
    ${picture(item)}<span class="ty-row-title">${esc(item.title)}</span>
    <span class="ty-note">${esc(projectName(item))}，${item.useCount?'用过 '+item.useCount+' 次':'没用过'}
    ${item.original?' · 已修版，有原片':''}</span>
    ${item.missingDescription?'<span class="ty-note">还没写描述</span>':''}
    ${item.speech?`<span class="ty-note">${clock(item.speech.startMs)}「${esc(item.speech.text)}」</span>`:''}
    ${item.chapter?`<span class="ty-note">${range(item.chapter)} ${esc(item.chapter.text)}</span>`:''}
    ${item.partNo?`<span class="ty-note">${esc(item.sourceTitle || '原片')} · 第 ${Number(item.partNo)} 段</span>`:''}
  </button>`;
}

function detail(side, item, segment) {
  const field = (name, html) => html ? `<div class="lib-meta"><strong class="ty-note">${name}</strong><div>${html}</div></div>` : '';
  const tags = item.tags.map(t=>`<span class="lib-chip ty-note" data-design-component="chip">${esc(t)}</span>`).join('');
  side.querySelector('[data-detail]').innerHTML = `<div class="player">${picture(item)}</div>
    <button type="button" class="btn" data-close aria-label="关掉">×</button>`;
  side.querySelector('[data-summary]').innerHTML = `<h2 class="sec-title ty-section-title">${esc(item.title)}</h2>
    <p>${esc(item.facts || '还没写描述')}</p>
    ${segment?field('选中的段',range(segment)+'<br>'+esc(segment.reason)):''}
    ${item.chapter?field('大段目录',range(item.chapter)+' '+esc(item.chapter.text)):''}
    ${field('哪天拍',esc(item.capturedAt?.slice(0,10)))}${field('在哪拍',esc(item.place))}
    ${field('项目',esc(projectName(item)))}`;
  const spoken = side.querySelector('[data-spoken]');
  spoken.hidden = !item.speech;
  spoken.innerHTML = item.speech ? field('说的话',clock(item.speech.startMs)+'「'+esc(item.speech.text)+'」') : '';
  side.querySelector('[data-fields]').innerHTML = `
    ${item.original?`<div class="lib-meta" data-design-id="library-orig" data-design-component="saidline">
      <strong class="ty-note">原片</strong><div><span data-origword>这是已修版，原片也留着，没改名</span>
      <button type="button" class="btn ty-note bare sm" data-original>看原片</button></div></div>`:''}
    ${field('标签',tags)}${field('能公开',esc(item.publicStatus))}
    ${item.partNo?field('来自',esc(item.sourceTitle || '原片')+'，第 '+Number(item.partNo)+' 段，'+
       clock(item.sourceStartMs)+' 到 '+clock(item.sourceEndMs)):''}
    <div class="lib-links">${(item.adjacent||[]).map((a,i)=>`<button type="button" class="btn" data-neighbor="${i}">${a.partNo<item.partNo?'上一段':'下一段'} · 第 ${Number(a.partNo)} 段</button>`).join('')}</div>`;
}

export function mount(ctx) {
  const {root, draft, signal, run, stateBlock} = ctx;
  document.adoptedStyleSheets = [...document.adoptedStyleSheets,styles];
  root.innerHTML = `<div class="lib10 ty-body">
    <header class="lib-head" data-design-id="library-head" data-design-component="screen-head">
      <div><h1 class="ty-page-title">素材库</h1><p class="ty-note" data-count></p></div>
      <button type="button" class="btn" data-add>＋ 添加素材</button>
    </header>
    <form class="findbar" data-design-id="library-find" data-design-component="findbar">
      <label data-field><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/></svg>
      <input type="search" data-poolfind maxlength="500" aria-label="在所有项目里找" placeholder="画面、地点、哪年哪月都行，几个词用空格隔开"></label>
      <select aria-label="在哪个项目里找" data-poolproject><option value="">所有项目</option></select>
    </form><div class="lib-recent ty-note"></div>
    <div data-slot="filter"></div><div data-slot="topics"></div>
    <div class="lib-body"><section data-design-id="library-wall" data-design-component="clipcard">
      <form class="lib-fine"><p class="ty-note">特别好的在前，再看收藏</p>
        <label data-field><input data-finefind maxlength="500" aria-label="从找到的里面，想要什么样的" placeholder="想要什么样的？比如收尾用，安静一点"></label>
        <button class="btn" type="submit" data-finego>细找</button>
      </form>
      <div data-feedback aria-live="polite"></div><div data-empty></div>
      <div data-picks class="lib-picks"></div><div data-slot="segments"></div>
      <div data-pool class="lib-wall"></div><button type="button" class="btn" data-more hidden>再看一些</button>
    </section>
    <aside class="lib-side" data-assetside data-design-id="library-detail" data-design-component="player" hidden>
      <div data-detail></div>
      <div class="lib-pad">
        <div data-summary></div>
        <div data-slot="where"></div><div data-slot="said"></div>
        <div data-spoken hidden></div><div data-fields></div>
      </div>
      <div data-slot="tags"></div>
    </aside></div><dialog aria-label="素材详情"></dialog></div>`;
  const $ = selector => root.querySelector(selector);
  const search = $('[data-poolfind]'), project = $('[data-poolproject]'), fine = $('[data-finefind]');
  const wall = $('[data-pool]'), side = $('[data-assetside]'), dialog = $('dialog'), picks = $('[data-picks]');
  const feedback = $('[data-feedback]'), empty = $('[data-empty]'), more = $('[data-more]');
  const narrow = matchMedia('(max-width:1180px)');
  const data = {hits:[],segments:[],selected:null,segment:null};
  let pending, timer, lastSuccess, cursor, fineActive = false;
  const thumbs = new Map();
  search.value = draft.query || '';
  fine.value = draft.fine || '';
  draft.projectId ??= ctx.projectId || '';
  draft.filters ??= {};
  draft.recent ??= [];
  function projects(items) {
    const names = new Map(items.map((p,i)=>[p.projectId,p.name || '项目 '+(i+1)]));
    if (ctx.projectId) names.set(ctx.projectId,ctx.project?.title || '当前项目');
    if (draft.projectId && !names.has(draft.projectId)) names.set(draft.projectId,'选中的项目');
    project.replaceChildren(new Option('所有项目',''),...[...names].map(([key,v])=>new Option(v,key)));
    project.value = draft.projectId;
  }
  projects([]);
  function emit() { root.dispatchEvent(new CustomEvent('library-change',{detail:data})); }
  function paintThumb(host,item) {
    const target = host.querySelector('[data-thumb]');
    const image = thumbs.get(JSON.stringify(ref(item)));
    if (!target || !image) return;
    if (image.state !== 'ready' || !/^data:image\/(jpeg|png|webp);base64,/.test(image.src)) {
      target.textContent = image.state==='missing'?'还没有小图':'小图没读到';
      return;
    }
    const img = new Image();
    img.alt = '';
    img.onerror = () => { target.textContent = '小图没读到'; };
    img.src = image.src;
    target.replaceWith(img);
  }
  async function loadThumbs(items) {
    const refs = items.filter(h=>h.hasThumbnail && !thumbs.has(JSON.stringify(ref(h)))).map(ref);
    if (!refs.length) return;
    try {
      const {data:result} = await run('assets.thumbnail',{assetVersions:refs});
      for (const img of result.images) thumbs.set(JSON.stringify(ref(img)),img);
    } catch {
      if (signal.aborted) return;
      for (const key of refs) thumbs.set(JSON.stringify(key),{state:'unreadable'});
    }
    wall.querySelectorAll('[data-asset]').forEach((el,i)=>paintThumb(el,data.hits[i]));
    if (data.selected) paintThumb(side,data.selected);
  }
  function placeSide() {
    dialog.close();
    if (narrow.matches) dialog.append(side);
    else $('.lib-body').append(side);
  }
  placeSide();
  narrow.addEventListener('change',placeSide,{signal});
  function select(item,segment=null,open=true) {
    data.selected = item;
    data.segment = segment;
    wall.querySelectorAll('[data-asset]').forEach((el,i)=>el.setAttribute('aria-pressed',same(data.hits[i],item)));
    picks.querySelectorAll('[data-pick]').forEach((el,i)=>el.setAttribute('aria-pressed',data.segments[i]===segment));
    side.hidden = !item;
    if (item) {
      detail(side,item,segment);
      paintThumb(side,item);
      if (open && narrow.matches && !dialog.open) dialog.showModal();
    } else dialog.close();
    emit();
  }
  function list(result,append) {
    if (!Array.isArray(result?.hits) || !Array.isArray(result.projects) ||
        result.hits.some(h=>!h?.assetId || !Number.isInteger(h.version) || !Array.isArray(h.tags))) throw Error();
    data.hits = append ? data.hits.concat(result.hits) : result.hits;
    data.revision = result.revision;
    data.segments = [];
    fineActive = false;
    cursor = result.cursor;
    more.hidden = !cursor;
    picks.replaceChildren();
    projects(result.projects);
    const filter = [draft.query, draft.projectId && project.selectedOptions[0].text,
      draft.filters.place, draft.filters.orientation, draft.filters.capturedAt,
      ...(draft.filters.tags || []),draft.filters.starred && '收藏',draft.filters.unused && '没用过'].filter(Boolean).join(' ');
    $('[data-count]').textContent = filter?'找到 '+result.total+' 个':'一共 '+result.total+' 个原片，都归档在一处';
    empty.innerHTML = data.hits.length ? '' : filter?stateBlock('filtered',{filter}):
      stateBlock('empty',{title:'还没有归档的素材',detail:'新拍的先放进整理台，归档好了就能在这里找',label:'去整理台'});
    $('.lib-fine p').textContent = data.hits.length>50 && !draft.projectId ?
      '细找只看前 50 个，缩小范围能找得更准' : '特别好的在前，再看收藏';
    if (draft.query && data.hits.length) draft.recent = [draft.query,...draft.recent.filter(q=>q!==draft.query)].slice(0,3);
    $('.lib-recent').innerHTML = draft.recent.length?'最近找过'+draft.recent.map((q,i)=>
      `<button type="button" data-recent="${i}">${esc(q)}</button>`).join(''):'';
    if (!append) thumbs.clear();
    wall.innerHTML = data.hits.map(card).join('');
    wall.querySelectorAll('[data-asset]').forEach((el,i)=>paintThumb(el,data.hits[i]));
    select(append?data.selected:data.hits[0] || null,null,false);
    loadThumbs(result.hits);
  }
  function showPicks(result) {
    if (!Array.isArray(result?.segments) || result.segments.some(s=>!s?.assetId || typeof s.reason!=='string' ||
        (s.需补看 ? s.startMs!==null || s.endMs!==null : !(s.endMs>s.startMs && s.startMs>=0)))) throw Error();
    data.segments = result.segments;
    fineActive = true;
    const review = result.reviewCount && ctx.library.requestReview ?
      '<button type="button" class="btn" data-review>先看一遍</button>' : '';
    const note = result.reviewCount?`<p class="lib-warning">有 ${Number(result.reviewCount)} 段要先看一遍，约 ${Number(result.estimateCny)} 元</p>${review}`:'';
    picks.innerHTML = note + (data.segments.length?data.segments.map((s,i)=>
      `<button type="button" data-pick="${i}" aria-pressed="false"><strong class="ty-row-title">${esc(s.title)} · ${range(s)}</strong>
      <span class="ty-note">${esc(s.reason)}</span></button>`).join(''):'<p>这几个里没有合适的一段，换个说法再试试</p>');
    emit();
  }
  async function read(op,args,paint) {
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    const request = AbortSignal.any([signal,controller.signal]);
    if (request.aborted) return;
    feedback.replaceChildren();
    const start = performance.now();
    const loading = () => {
      feedback.innerHTML = stateBlock('loading',{seconds:Math.floor((performance.now()-start)/1000),stoppable:true});
    };
    const delay = setTimeout(loading,300);
    const interval = setInterval(()=>{if(performance.now()-start>=4000) loading();},1000);
    function stop() { clearTimeout(delay); clearInterval(interval); }
    request.addEventListener('abort',stop,{once:true});
    try {
      const {data:result} = await run(op,args,{signal:request});
      if (request.aborted) return;
      feedback.replaceChildren();
      paint(result);
      lastSuccess = new Date().toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
    } catch (error) {
      if (request.aborted) return;
      if (error.state === 'expired') {
        ctx.onFailure?.(error);
        return;
      }
      const state = ['denied','offline'].includes(error.state)?error.state:'error';
      const options = {lastSuccess};
      if (state==='denied') Object.assign(options,{title:'素材库所在的文件夹不让读',detail:'请在系统设置里允许制作台访问文件和文件夹'});
      if (state==='error' && op==='assets.segments') options.title='细找没做成，搜出来的素材照样能看';
      feedback.innerHTML = stateBlock(state,options);
      const retry = feedback.querySelector('[data-state-action=retry]');
      if (retry) retry.onclick = ()=>read(op,args,paint);
    } finally {
      stop();
      request.removeEventListener('abort',stop);
      if (pending===controller) pending=null;
    }
  }
  function refresh(append=false) {
    clearTimeout(timer);
    timer = null;
    draft.query = search.value.trim();
    draft.projectId = project.value;
    return read('assets.list',{query:draft.query,projectId:draft.projectId || undefined,filters:draft.filters,
      limit:50,cursor:append?cursor:undefined},result=>list(result,append));
  }
  function refine() {
    clearTimeout(timer);
    draft.fine = fine.value;
    const direct = draft.projectId && !draft.query && !Object.keys(draft.filters).length;
    const args = {query:fine.value,projectId:draft.projectId || undefined,filters:draft.filters};
    if (!direct) args.assetVersions = data.hits.slice(0,50).map(ref);
    return read('assets.segments',args,showPicks);
  }
  function inspect(item,segment=null) {
    const match = data.hits.find(h=>same(h,item));
    if (match) return select(match,segment);
    return read('assets.show',ref(item),result=>{
      select(result.asset,segment);
      loadThumbs([result.asset]);
    });
  }
  // Slots share this object via H01. F12 installs requestReview(refs, onWritten)
  // to obtain approval and only calls onWritten after the new text is persisted.
  ctx.library = {data,refresh,refine,showPicks,select,
    filter(filters){draft.filters=filters;return refresh();},
    reviewed(){return fineActive?refine():refresh();}};
  $('.findbar').onsubmit = e=>{e.preventDefault();refresh();};
  $('.lib-fine').onsubmit = async e=>{
    e.preventDefault();
    if (timer || pending) {
      await refresh();
      if (feedback.childElementCount) return;
    }
    if (!signal.aborted) refine();
  };
  search.oninput = e=>{
    pending?.abort();
    feedback.replaceChildren();
    more.hidden=true;
    draft.query=search.value;
    clearTimeout(timer);
    if (!e.isComposing) timer=setTimeout(()=>refresh(),350);
  };
  fine.oninput = ()=>{draft.fine=fine.value;};
  project.onchange = ()=>refresh();
  more.onclick = ()=>refresh(true);
  $('[data-add]').onclick = ()=>ctx.go('inbox');
  root.addEventListener('click',e=>{
    const button=e.target.closest('button');
    if (!button || button.closest('[data-slot]')) return;
    const d=button.dataset;
    if ('review' in d && ctx.library.requestReview) {
      const unseen = data.segments.filter(s=>s.需补看).map(ref);
      ctx.library.requestReview(unseen,ctx.library.reviewed);
    }
    if ('asset' in d) select(data.hits[d.asset]);
    if ('pick' in d) {const segment=data.segments[d.pick];inspect(segment,segment);}
    if ('neighbor' in d) inspect(data.selected.adjacent[d.neighbor]);
    if ('original' in d) inspect(data.selected.original);
    if ('close' in d) dialog.close();
    if ('recent' in d) {search.value=draft.recent[d.recent];refresh();}
    if (d.stateAction==='clear') {search.value='';project.value='';draft.filters={};refresh();}
    if (d.stateAction==='continue') ctx.go('inbox');
    if (d.stateAction==='settings') ctx.go('settings');
    if (d.stateAction==='stop') {pending?.abort();pending=null;feedback.replaceChildren();}
  },{signal});
  refresh();
  return {data,dispose(){
    clearTimeout(timer);
    pending?.abort();
    dialog.close();
    document.adoptedStyleSheets=document.adoptedStyleSheets.filter(s=>s!==styles);
  }};
}

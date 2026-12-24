import {glyph, openDialog, statusBadge} from '/components.js';
import {esc} from '/review-view.js';

const styles = `
.desk-home :is(h1,h2,p,ul){margin:0;padding:0}
.desk-home :is(header,li,summary){display:flex;align-items:center;justify-content:space-between;gap:12px}
.desk-home>header{align-items:flex-end;gap:12px 16px}
.desk-home>header .btn{min-height:38px;padding:7px 14px}
.desk-home .btn{flex:none}
.desk-home [data-runtime],.desk-home .ty-note{color:var(--ink-3)}
.desk-home [data-runtime]{margin-top:4px}
.desk-home [data-slot]:not(:empty){margin-top:20px}
.desk-home .resume{position:relative;isolation:isolate;overflow:hidden;border-radius:18px;
  display:flex;flex-direction:column;justify-content:flex-end;margin-top:20px;min-height:372px;
  background:var(--media-bg);color:var(--on-ac)}
.desk-home [data-slot="asks"]:not(:empty)~[data-results] .resume{margin-top:16px}
.desk-home :is(.resume,.cv) img{display:block;width:100%;height:100%;object-fit:cover}
.desk-home .resume>img{position:absolute;inset:0;z-index:-2;object-position:50% 72%}
.desk-home .resume:before{content:"";position:absolute;inset:0;z-index:-1;
  background:linear-gradient(90deg,rgba(13,19,20,.84),rgba(13,19,20,.6) 34%,rgba(13,19,20,.08) 62%,rgba(13,19,20,0))}
.desk-home .resume .on{margin:auto 0;padding:28px 32px;width:min(46%,44em);overflow-wrap:anywhere}
.desk-home .resume h2{margin:8px 0 20px;color:inherit;text-wrap:balance}
.desk-home .resume .btn{background:var(--ac-soft);color:var(--on-ac);border:none;min-height:46px;padding:10px 22px;border-radius:var(--r-md)}
.desk-home .reel{display:flex;gap:2px;padding:0 2px 2px}
.desk-home .reel img{flex:1;min-width:0;max-width:25%;height:44px;opacity:.92}
.desk-home .reel img:first-child{border-bottom-left-radius:16px}
.desk-home .reel img:last-child{border-bottom-right-radius:16px}
.desk-home .works,.desk-home details{margin-top:32px}
.desk-home .works header{margin-bottom:14px;flex-wrap:wrap;gap:10px 12px}
.desk-home .bare{background:none;box-shadow:none;border:none;color:var(--ac-soft);padding:7px 8px;margin-right:-8px}
.desk-home .wall{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:22px 16px}
.desk-home .work{min-width:0;align-self:start;border:0;background:none;padding:0;text-align:left;overflow-wrap:anywhere}
.desk-home .work>span{display:block}
.desk-home .work .cv{display:grid;place-items:center;position:relative;aspect-ratio:16/10;overflow:hidden;
  border-radius:12px;background:var(--raise);color:var(--ink-3)}
.desk-home .work .cv:after{content:"";position:absolute;inset:0;border-radius:inherit;
  box-shadow:inset 0 0 0 1px rgba(21,32,33,.08);pointer-events:none}
.desk-home .cv img{position:absolute;inset:0}
.desk-home .cv .ic{width:32px;height:32px}
.desk-home .cv .sbadge{position:absolute;top:8px;left:8px}
.desk-home .work .ty-row-title{margin:10px 0 2px}
.desk-home .work>.ty-note{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;overflow:hidden;word-break:break-all}
.desk-home .work .steps{display:grid;grid-template-columns:repeat(5,1fr);gap:3px;margin-top:9px}
.desk-home .steps i{height:3px;border-radius:var(--r-xs);background:var(--rule-2)}
.desk-home .steps .done{background:var(--ac)}
.desk-home .steps .current{background:var(--warn)}
.desk-home details{border-radius:var(--r-lg);background:var(--panel);box-shadow:var(--shadow-card)}
.desk-home summary{cursor:pointer;min-height:52px;padding:12px 18px}
.desk-home summary span{color:var(--ink-4);transition:transform .2s}
.desk-home details[open] summary span{transform:rotate(90deg)}
.desk-home details ul{padding:0 18px 14px}
.desk-home li{border-top:1px solid var(--rule);margin-top:12px;padding-top:12px;overflow-wrap:anywhere}
.desk-home li:first-child{margin-top:0}
@media(min-width:1441px){
  .desk-home .resume{min-height:clamp(372px,calc((100vw - 296px) * .325),460px)}
}
@media(min-width:1696px){
  .desk-home .wall{grid-template-columns:repeat(5,minmax(0,1fr))}
}
@media(max-width:860px){
  .desk-home>header{flex-wrap:wrap;align-items:flex-start}
  .desk-home .works,.desk-home details{margin-top:28px}
  .desk-home .wall{grid-template-columns:repeat(2,minmax(0,1fr));gap:20px 12px}
  .desk-home .resume{min-height:320px;border-radius:16px}
  .desk-home .resume:has(>img){min-height:430px}
  .desk-home .resume>img{bottom:auto;height:352px;object-position:50% 100%}
  .desk-home .resume .on{margin:auto 0 0;padding:18px 18px 16px;width:100%}
  .desk-home .resume:before{background:linear-gradient(180deg,rgba(13,19,20,0) 22%,rgba(13,19,20,.62) 46%,rgba(13,19,20,.97) 74%)}
  .desk-home .reel img{height:34px}
  .desk-home .reel img:nth-child(n+11){display:none}
  .desk-home .reel img:nth-child(10){border-bottom-right-radius:14px}
}
`;

const groups = {waiting:'等你', active:'进行中', empty:'还没素材'};
const count = n => Number.isSafeInteger(n) && n >= 0;
const text = s => typeof s === 'string' && !!s.trim();
const media = s => typeof s === 'string' && s.startsWith('/api/review/pieces/');

function checkStatus(data) {
  if (!Array.isArray(data?.groups) || !count(data.askCount) || data.studioRunning !== true ||
      ![true,false,null].includes(data.agentRunning)) throw new Error();
  const ids = new Set();
  let first = null;
  for (const group of data.groups) {
    if (!Object.hasOwn(groups,group.id) || !Array.isArray(group.works)) throw new Error();
    for (const work of group.works) {
      const {projectId,title,step,next,frames=[],cover} = work;
      if (!text(projectId) || ids.has(projectId) || !text(title) || !count(step) || step < 1 || step > 5 ||
          !count(next.count) || !text(next.action) || next.projectId !== projectId ||
          !['shots','cut','edit','film','relay','direct'].includes(next.screen) ||
          (cover != null && !media(cover)) || !Array.isArray(frames) || !frames.every(media)) throw new Error();
      ids.add(projectId);
      if (group.id !== 'empty') first ??= next;
    }
  }
  if (first ? ['projectId','action','screen','count'].some(k => first[k] !== data.next?.[k]) :
      data.next !== null) throw new Error();
  return data;
}

const target = w => `data-project-id="${esc(w.projectId)}" data-go="${esc(w.next.screen)}"`;
const image = src => `<img src="${esc(src)}" alt="" loading="lazy">`;

function hero(work) {
  const {title,cover,frames=[],step,next} = work;
  const heading = next.count ? `过目这 ${next.count} 个精选，就能配乐` : title;
  return `<section class="resume" aria-label="接着做" data-design-id="home-next" data-design-component="herocard">
    ${cover ? image(cover) : ''}
    <div class="on"><p class="ty-body">${next.count ? esc(title)+'，' : ''}第 ${step} 步，共 5 步</p>
      <h2 class="sec-title ty-page-title">${esc(heading)}</h2>
      <button type="button" class="btn btn--pri ty-row-title" ${target(work)}>${esc(next.action)}</button></div>
    ${frames.length ? `<div class="reel" aria-hidden="true">${frames.map(image).join('')}</div>` : ''}
  </section>`;
}

function workcard(work, waiting) {
  const steps = [1,2,3,4,5].map(n =>
    `<i class="${n < work.step || work.step === 5 ? 'done' : n === work.step ? 'current' : ''}"></i>`);
  return `<button type="button" class="work" ${target(work)}>
    <span class="cv">${work.cover ? image(work.cover) : glyph('video')}${waiting ? statusBadge('等你','warn') : ''}</span>
    <span class="ty-row-title">${esc(work.title)}</span><span class="ty-note">${esc(work.next.action)}</span>
    <span class="steps" aria-label="第 ${work.step} 步，共 5 步">${steps.join('')}</span></button>`;
}

export function renderHome(ctx) {
  const {root,draft,signal} = ctx;
  const css = new CSSStyleSheet();
  css.replaceSync(styles);
  document.adoptedStyleSheets.push(css);
  ctx.onDispose(() => {
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(item => item !== css);
  });
  root.innerHTML = `<div class="desk-home">
    <header data-design-id="home-head" data-design-component="screen-head">
      <div><h1 class="ty-page-title">工作台</h1><small class="ty-note" data-runtime></small></div>
      <button type="button" class="btn" data-new>＋ 新建作品</button></header>
    <div data-feedback></div><div data-slot="asks"></div><div data-slot="selection"></div>
    <div data-results></div></div>`;
  const results = root.querySelector('[data-results]');
  const feedback = root.querySelector('[data-feedback]');
  let data;
  function paint() {
    const all = data.groups.flatMap(g => g.works);
    const filter = Object.hasOwn(groups,draft.filter) ? draft.filter : 'all';
    const visible = data.groups.filter(g => filter === 'all' || g.id === filter);
    const active = visible.filter(g => g.id !== 'empty').flatMap(g => g.works);
    const empty = visible.find(g => g.id === 'empty')?.works || [];
    const waiting = new Set(visible.find(g => g.id === 'waiting')?.works);
    const [first,...rest] = active;
    const wasOpen = results.querySelector('details')?.open;
    if (!all.length) {
      results.innerHTML = data.askCount ? '' : ctx.stateBlock('empty',{action:'inbox'});
    } else if (!first && !empty.length) {
      results.innerHTML = ctx.stateBlock('filtered',{filter:groups[filter]});
    } else {
      results.innerHTML = `${first ? hero(first) : ''}
        ${rest.length ? `<section class="works" data-design-id="home-works" data-design-component="workcard">
          <header><h2 class="sec-title ty-secondary-page-title">在做的作品</h2>
          <button type="button" class="btn bare" data-go="projects">看全部 ${all.length} 件</button></header>
          <div class="wall">${rest.map(w => workcard(w,waiting.has(w))).join('')}</div></section>` : ''}
        ${empty.length ? `<details data-design-id="home-empty" data-design-component="empty" ${wasOpen?'open':''}>
          <summary class="ty-row-title">${empty.length} 件还没放素材<span aria-hidden="true">›</span></summary>
          <ul>${empty.map(w => `<li><b class="ty-row-title">${esc(w.title)}</b>
            <button type="button" class="btn" ${target(w)}>${esc(w.next.action)}</button></li>`).join('')}</ul>
          </details>` : ''}`;
    }
  }
  function refresh() {
    let denied;
    return ctx.read(feedback, async signal => {
      try {
        const response = await ctx.run('status',{},{signal});
        return checkStatus(response.data);
      } catch (error) {
        denied = error.code === 'folder_denied';
        throw error;
      }
    }, value => {
      data = value;
      const agent = data.agentRunning === null ? '后台接稿状态没读到' :
        data.agentRunning ? '后台接稿在运行' : '后台接稿已停止';
      root.querySelector('[data-runtime]').textContent = `制作台在运行，${agent}`;
      for (const slot of root.querySelectorAll('[data-slot]')) {
        slot.dataset.projectId = ctx.projectId ?? data.next?.projectId ?? '';
      }
      ctx.updateFrame({askCount:data.askCount});
      paint();
    }, {stoppable:true, get detail(){return denied ? '请连接素材硬盘，并允许制作台读取作品文件夹。' : undefined;} });
  }
  ctx.home = {refresh, get data(){return data;}, get projectId(){return ctx.projectId ?? data?.next?.projectId;}};
  root.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button || button.closest('[data-slot]')) return;
    const {go,projectId,stateAction} = button.dataset;
    if ('new' in button.dataset) openDialog(document.querySelector('#project-dialog'),button);
    else if (stateAction === 'inbox') ctx.go('inbox');
    else if (stateAction === 'clear') {
      delete draft.filter;
      paint();
    } else if (go === 'projects') ctx.go('projects');
    else if (projectId) {
      const work = data.groups.flatMap(g => g.works).find(w => w.projectId === projectId);
      if (work) ctx.go(work.next.screen,{projectId,...(work.next.count ? {tab:'selected'} : {})});
    }
  }, {signal});
  window.addEventListener('pageshow', e => { if (e.persisted) refresh(); },{signal});
  ctx.home.ready = refresh();
  return ctx.home;
}

export {renderHome as mount};

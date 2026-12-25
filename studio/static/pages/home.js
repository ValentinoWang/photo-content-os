import {glyph, openDialog} from '/components.js';
import {esc} from '/review-view.js';
import {progressBar} from '/ui/workbar.js';

const plusIcon = '<svg class="home-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14M12 5v14"/></svg>';
const playIcon = '<svg class="home-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>';
const rightIcon = '<svg class="home-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>';

const styles = `
.desk-home{--home-glass:rgba(13,19,20,.66)}
.desk-home :is(h1,h2,p,ul){margin:0;padding:0}
.desk-home :is(header,summary){display:flex;align-items:center;justify-content:space-between;gap:12px}
.desk-home>header{align-items:flex-end;gap:12px 16px;margin-bottom:20px}
.desk-home>header .btn{min-height:38px;padding:7px 14px;border-radius:10px}
.desk-home .btn{flex:none}
.desk-home .btn .home-ic{width:16px;height:16px;flex:none;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.desk-home [data-runtime],.desk-home .ty-note{color:var(--ink-3)}
.desk-home [data-runtime]{margin-top:4px}
.desk-home [data-runtime]:empty{display:none}
.desk-home [data-slot="asks"]:not(:empty){margin-bottom:16px}
.desk-home .resume{position:relative;isolation:isolate;overflow:hidden;border-radius:18px;
  display:flex;flex-direction:column;justify-content:flex-end;min-height:372px;
  background:var(--media-bg);color:#fff}
.desk-home :is(.resume,.cv) img{display:block;width:100%;height:100%;object-fit:cover}
.desk-home .resume>img{position:absolute;inset:0;z-index:-2;object-position:50% 72%}
.desk-home .resume:before{content:"";position:absolute;inset:0;z-index:-1;
  background:linear-gradient(90deg,rgba(13,19,20,.84),rgba(13,19,20,.6) 34%,rgba(13,19,20,.08) 62%,rgba(13,19,20,0))}
.desk-home .resume .on{margin:auto 0;padding:28px 32px;width:min(54%,44em);overflow-wrap:anywhere}
.desk-home .resume h2{margin:8px 0 6px;color:inherit;text-wrap:balance}
.desk-home .resume .home-sub{color:var(--on-ac)}
.desk-home .home-acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.desk-home .resume .home-acts{margin-top:20px}
.desk-home .resume .btn.home-lg{min-height:46px;padding:10px 22px;border-radius:10px;width:max-content;white-space:normal}
.desk-home .resume .btn--pri{background:var(--ac-soft);color:var(--on-ac);border-color:var(--ac-soft)}
.desk-home .resume .btn.home-glass{border-color:rgba(255,255,255,.3);background:var(--home-glass);color:#fff}
@media(hover:hover){
  .desk-home .resume .btn--pri:not(:disabled):hover{background:var(--ac-hover);border-color:var(--ac-hover);color:var(--on-ac)}
  .desk-home .resume .btn.home-glass:not(:disabled):hover{border-color:rgba(255,255,255,.6);color:#fff}
}
.desk-home .reel{display:flex;gap:2px;padding:0 2px 2px}
.desk-home .reel>span{flex:var(--w,1) 1 0;height:44px;min-width:0;overflow:hidden;opacity:.92}
.desk-home .reel>span:first-child{border-bottom-left-radius:16px}
.desk-home .reel>span:last-child{border-bottom-right-radius:16px}
.desk-home .reel img{display:block;width:100%;height:100%;object-fit:cover}
.desk-home .works,.desk-home .home-fold{margin-top:32px}
.desk-home .works header{margin-bottom:14px;flex-wrap:wrap;gap:10px 12px}
.desk-home .bare{min-height:38px;background:none;box-shadow:none;border-color:transparent;color:var(--ac-soft);padding:7px 8px;margin-right:-8px}
.desk-home .wall{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:22px 16px}
.desk-home .wall .home-wx{display:none}
.desk-home .work{display:block;width:100%;min-width:0;align-self:start;border:0;background:none;padding:0;text-align:left;overflow-wrap:anywhere}
.desk-home .work>span:not(.cv):not(.wb-p5){display:block}
.desk-home .work .cv{display:grid;place-items:center;position:relative;aspect-ratio:16/10;overflow:hidden;
  border-radius:12px;background:var(--raise);color:var(--ink-3)}
.desk-home .work .cv:after{content:"";position:absolute;inset:0;border-radius:inherit;
  box-shadow:inset 0 0 0 1px rgba(21,32,33,.08);pointer-events:none}
.desk-home .cv img{position:absolute;inset:0;transition:transform .3s}
@media(hover:hover){.desk-home .work:hover .cv img{transform:scale(1.03)}}
.desk-home .cv .ic{width:32px;height:32px}
.desk-home .home-tl{position:absolute;left:8px;top:8px;z-index:1}
.desk-home .home-tc{position:absolute;right:8px;bottom:8px;z-index:1;width:max-content;padding:3px 7px;border-radius:6px;background:var(--home-glass);color:#fff}
.desk-home .home-tag{display:inline-flex;align-items:center;padding:3px 8px;border-radius:99px;background:var(--raise);color:var(--ink-3);white-space:nowrap}
.desk-home .home-tag--you{background:var(--warn-bg);color:var(--warn-ink)}
.desk-home .home-tag--ac{background:var(--ac-bg);color:var(--ac-soft)}
.desk-home .work>.ty-row-title{margin-top:10px}
.desk-home .work>.ty-note{margin-top:2px;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;overflow:hidden;word-break:break-all}
.desk-home .home-fold{border-radius:14px;background:var(--panel);box-shadow:var(--shadow-card)}
.desk-home .home-fold summary{cursor:pointer;min-height:52px;padding:12px 18px;gap:10px;list-style:none}
.desk-home .home-fold summary::-webkit-details-marker{display:none}
.desk-home .home-fold summary .home-ic{width:18px;height:18px;margin-left:auto;color:var(--ink-4);flex:none;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;transition:transform .2s}
.desk-home .home-fold[open] summary .home-ic{transform:rotate(90deg)}
.desk-home .home-lines{list-style:none;margin:0;padding:0}
.desk-home .home-lines li{display:flex;align-items:center;gap:12px;padding:12px 18px;border-top:1px solid var(--rule);overflow-wrap:anywhere}
.desk-home .home-lines li>div:not(.home-acts){flex:1;min-width:0}
.desk-home .home-lines .btn.home-sm{min-height:32px;padding:5px 11px;border-radius:10px;color:var(--ink-2)}
@media(min-width:1441px){
  .desk-home .resume{min-height:clamp(372px,calc((100vw - 296px) * .325),460px)}
}
@media(min-width:1696px){
  .desk-home .wall{grid-template-columns:repeat(5,minmax(0,1fr))}
  .desk-home .wall .home-wx{display:block}
}
@media(max-width:1180px){
  .desk-home .wall{grid-template-columns:repeat(3,minmax(0,1fr))}
}
@media(max-width:860px){
  .desk-home>header{flex-wrap:wrap;align-items:flex-start;margin-bottom:16px}
  .desk-home>header .btn,.desk-home .bare,.desk-home .home-lines .btn.home-sm{position:relative}
  .desk-home>header .btn::after,.desk-home .bare::after{content:"";position:absolute;inset:-4px 0}
  .desk-home .home-lines .btn.home-sm::after{content:"";position:absolute;inset:-5px 0}
  .desk-home .works,.desk-home .home-fold{margin-top:28px}
  .desk-home .wall{grid-template-columns:repeat(2,minmax(0,1fr));gap:20px 12px}
  .desk-home .resume{min-height:320px;border-radius:16px}
  .desk-home .resume:has(>img){min-height:430px}
  .desk-home .resume>img{bottom:auto;height:352px;object-position:50% 100%}
  .desk-home .resume .on{margin:auto 0 0;padding:18px 18px 16px;width:100%}
  .desk-home .resume:before{background:linear-gradient(180deg,rgba(13,19,20,0) 22%,rgba(13,19,20,.62) 46%,rgba(13,19,20,.97) 74%)}
  .desk-home .reel>span{height:34px}
  .desk-home .reel>span:nth-child(n+11){display:none}
  .desk-home .reel>span:nth-child(10){border-bottom-right-radius:14px}
  .desk-home .home-lines li{flex-wrap:wrap}
  .desk-home .home-lines li>div:not(.home-acts){flex:1 1 150px;min-height:23px;display:flex;align-items:center}
}
`;

const groups = {waiting:'等你', active:'进行中', empty:'还没素材'};
const count = n => Number.isSafeInteger(n) && n >= 0;
const text = s => typeof s === 'string' && !!s.trim();
const media = s => typeof s === 'string' && s.startsWith('/api/review/pieces/');
const posNum = n => typeof n === 'number' && Number.isFinite(n) && n > 0;

function checkStatus(data) {
  if (!Array.isArray(data?.groups) || !count(data.askCount) || data.studioRunning !== true ||
      ![true,false,null].includes(data.agentRunning) ||
      (data.inboxUnreadable !== undefined && typeof data.inboxUnreadable !== 'boolean')) throw new Error();
  const ids = new Set();
  let first = null;
  for (const group of data.groups) {
    if (!Object.hasOwn(groups,group.id) || !Array.isArray(group.works)) throw new Error();
    for (const work of group.works) {
      const {projectId,title,step,next,frames=[],cover,frameDurations,selectedDurationSec,pickFinishedAt} = work;
      if (!text(projectId) || ids.has(projectId) || !text(title) || !count(step) || step < 1 || step > 5 ||
          !count(next.count) || !text(next.action) || next.projectId !== projectId ||
          !['shots','cut','edit','film','relay','direct'].includes(next.screen) ||
          (cover != null && !media(cover)) || !Array.isArray(frames) || !frames.every(media) ||
          (frameDurations !== undefined && (!Array.isArray(frameDurations) || frameDurations.length !== frames.length ||
            !frameDurations.every(d => d === null || posNum(d)))) ||
          (selectedDurationSec != null && !posNum(selectedDurationSec)) ||
          (pickFinishedAt != null && !text(pickFinishedAt))) throw new Error();
      ids.add(projectId);
      if (group.id !== 'empty') first ??= next;
    }
  }
  if (first ? ['projectId','action','screen','count'].some(k => first[k] !== data.next?.[k]) :
      data.next !== null) throw new Error();
  return data;
}

const target = (w, screen = w.next.screen) => `data-project-id="${esc(w.projectId)}" data-go="${esc(screen)}"`;
const image = src => `<img src="${esc(src)}" alt="" loading="lazy">`;

function fmtDuration(sec) {
  if (sec == null || !Number.isFinite(sec) || sec <= 0) return null;
  const total = Math.round(sec);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
}

function taipeiParts(ts) {
  const fmt = new Intl.DateTimeFormat('en-US', {
    timeZone: 'Asia/Taipei',
    year: 'numeric',
    month: 'numeric',
    day: 'numeric',
    hour: 'numeric',
    hourCycle: 'h23',
  });
  const map = {};
  for (const part of fmt.formatToParts(new Date(ts))) {
    if (part.type !== 'literal') map[part.type] = Number(part.value);
  }
  return map;
}

function formatPickTime(raw) {
  if (!text(raw)) return null;
  const ts = Date.parse(raw);
  if (!Number.isFinite(ts)) return null;
  const now = Date.now();
  const diff = now - ts;
  if (diff >= 0 && diff < 10 * 60 * 1000) return '刚刚';
  const cur = taipeiParts(now);
  const tgt = taipeiParts(ts);
  const curDay = Date.UTC(cur.year, cur.month - 1, cur.day);
  const tgtDay = Date.UTC(tgt.year, tgt.month - 1, tgt.day);
  const daysAgo = Math.round((curDay - tgtDay) / 86400000);
  if (daysAgo === 0) {
    if (tgt.hour < 12) return '今天上午';
    if (tgt.hour < 18) return '今天下午';
    return '今天晚上';
  }
  if (daysAgo === 1) {
    return tgt.hour >= 18 ? '昨晚' : '昨天';
  }
  return `${tgt.month} 月 ${tgt.day} 日`;
}

function formatHeroSub(work) {
  const {next, facts, selectedDurationSec, pickFinishedAt} = work;
  if (next.count > 0) {
    const durText = selectedDurationSec == null
      ? '大约 1 分钟'
      : selectedDurationSec < 60
      ? '不到 1 分钟'
      : `大约 ${Math.max(1, Math.round(selectedDurationSec / 60))} 分钟`;
    const when = formatPickTime(pickFinishedAt);
    return when ? `挑镜头${when}跑完了，看一遍${durText}` : `看一遍${durText}`;
  }
  return text(facts?.note) ? facts.note : '';
}

function cornerText(work) {
  const f = work.facts;
  const step = f?.step ?? work.step;
  if (step <= 2) {
    const videos = f ? f.videos : work.videos;
    const photos = f ? f.photos : work.photos;
    if (Number.isInteger(videos) && videos > 0) return `${videos} 段`;
    if (Number.isInteger(photos) && photos > 0) return `${photos} 张`;
    return '';
  }
  return fmtDuration(f?.filmSec) || fmtDuration(f?.cutSec) || '';
}

function hero(work) {
  const {title,cover,frames=[],frameDurations=[],step,next} = work;
  const isReview = next.count > 0;
  const heading = isReview ? `过目这 ${next.count} 个精选，就能配乐` : title;
  const sub = formatHeroSub(work);
  const primaryLabel = isReview ? '去过目' : next.action;
  const reelFrames = frames.slice(0, 18);
  const reelHtml = reelFrames.length
    ? `<div class="reel" aria-hidden="true">${reelFrames.map((src, i) => {
        const w = posNum(frameDurations[i]) ? frameDurations[i] : 1;
        return `<span data-dur="${esc(w)}">${image(src)}</span>`;
      }).join('')}</div>`
    : '';
  return `<section class="resume" aria-label="接着做" data-design-id="home-next" data-design-component="herocard">
    ${cover ? image(cover) : ''}
    <div class="on"><p class="ty-body">${isReview ? esc(title)+'，' : ''}第 ${step} 步，共 5 步</p>
      <h2 class="sec-title ty-page-title">${esc(heading)}</h2>
      ${sub ? `<p class="ty-body home-sub">${esc(sub)}</p>` : ''}
      <div class="home-acts">
        <button type="button" class="btn btn--pri home-lg ty-row-title" ${target(work)}>${esc(primaryLabel)}</button>
        ${isReview ? `<button type="button" class="btn home-glass home-lg ty-body" ${target(work, 'shots')} data-play="all">${playIcon}先播一遍</button>` : ''}
      </div></div>
    ${reelHtml}
  </section>`;
}

function workcard(work, waitingGroup, extra = false) {
  const f = work.facts;
  const step = f?.step ?? work.step;
  const isWaiting = Boolean(f ? f.waiting : waitingGroup);
  const fromDesk = Boolean(f?.fromDesk);
  const badge = fromDesk
    ? '<span class="home-tl"><span class="home-tag home-tag--ac ty-label">策划台</span></span>'
    : isWaiting
    ? '<span class="home-tl"><span class="home-tag home-tag--you ty-label">等你</span></span>'
    : '';
  const corner = cornerText(work);
  const note = text(f?.note) ? f.note : work.next.action;
  const barFacts = f || {step: work.step, waiting: isWaiting, running: false};
  return `<button type="button" class="work${extra ? ' home-wx' : ''}" ${target(work)}>
    <span class="cv">${work.cover ? image(work.cover) : glyph('video')}${badge}${corner ? `<span class="home-tc ty-label">${esc(corner)}</span>` : ''}</span>
    <span class="ty-row-title">${esc(work.title)}</span><span class="ty-note">${esc(note)}</span>
    ${progressBar(barFacts)}</button>`;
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
      <button type="button" class="btn ty-body" data-new>${plusIcon}新建作品</button></header>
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
    const shown = rest.slice(0, 10);
    const wasOpen = results.querySelector('details')?.open;
    if (!all.length) {
      results.innerHTML = data.askCount ? '' : ctx.stateBlock('empty',{action:'inbox'});
    } else if (!first && !empty.length) {
      results.innerHTML = ctx.stateBlock('filtered',{filter:groups[filter]});
    } else {
      results.innerHTML = `${first ? hero(first) : ''}
        ${shown.length ? `<section class="works" data-design-id="home-works" data-design-component="workcard">
          <header><h2 class="sec-title ty-secondary-page-title">在做的作品</h2>
          <button type="button" class="btn ty-body bare" data-go="projects">看全部 ${all.length} 件</button></header>
          <div class="wall">${shown.map((w, i) => workcard(w, waiting.has(w), i >= 8)).join('')}</div></section>` : ''}
        ${empty.length ? `<details class="home-fold" data-design-id="home-empty" data-design-component="empty" ${wasOpen?'open':''}>
          <summary><span class="ty-row-title">${empty.length} 件还没放素材</span>${rightIcon}</summary>
          <ul class="home-lines">${empty.map(w => `<li><div><b class="ty-row-title">${esc(w.title)}</b></div>
            <div class="home-acts">
              <button type="button" class="btn ty-note home-sm" ${target(w)}>选文件夹</button>
              <button type="button" class="btn ty-note home-sm" ${target(w, 'script')}>写脚本</button>
              <button type="button" class="btn ty-note home-sm" ${target(w, 'direct')}>粘贴分镜</button>
            </div></li>`).join('')}</ul>
          </details>` : ''}`;
      for (const span of results.querySelectorAll('.reel>span[data-dur]')) {
        const w = Number(span.dataset.dur);
        span.style.setProperty('--w', String(Number.isFinite(w) && w > 0 ? w : 1));
      }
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
      const runtimeEl = root.querySelector('[data-runtime]');
      runtimeEl.textContent = data.agentRunning === null ? '后台接稿状态没读到' :
        data.agentRunning ? '' : '后台接稿已停止';
      for (const slot of root.querySelectorAll('[data-slot]')) {
        slot.dataset.projectId = ctx.projectId ?? data.next?.projectId ?? '';
      }
      if (!ctx.home?.asksOwnsBadge) {
        ctx.updateFrame({askCount:data.askCount});
      }
      paint();
    }, {stoppable:true, get detail(){return denied ? '请连接素材硬盘，并允许制作台读取作品文件夹。' : undefined;} });
  }
  ctx.home = {refresh, asksOwnsBadge: false, get data(){return data;}, get projectId(){return ctx.projectId ?? data?.next?.projectId;}};
  root.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button || button.closest('[data-slot]')) return;
    const {go,projectId,stateAction,play} = button.dataset;
    if ('new' in button.dataset) openDialog(document.querySelector('#project-dialog'),button);
    else if (stateAction === 'inbox') ctx.go('inbox');
    else if (stateAction === 'clear') {
      delete draft.filter;
      paint();
    } else if (go === 'projects') ctx.go('projects');
    else if (go === 'inbox') ctx.go('inbox');
    else if (projectId) {
      const work = data.groups.flatMap(g => g.works).find(w => w.projectId === projectId);
      if (!work) return;
      if (play === 'all') {
        ctx.go('shots', {projectId, tab: 'selected', play: 'all'});
      } else if (go === 'script' || go === 'direct') {
        ctx.go(go, {projectId});
      } else {
        ctx.go(work.next.screen,{projectId,...(work.next.count ? {tab:'selected'} : {})});
      }
    }
  }, {signal});
  window.addEventListener('pageshow', e => { if (e.persisted) refresh(); },{signal});
  ctx.home.ready = refresh();
  return ctx.home;
}

export {renderHome as mount};

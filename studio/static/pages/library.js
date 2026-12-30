// H01 mounts this module once per visit. Slot roots stay mounted across searches and modal opens.
import {frameUrlFor, openClipView} from '/ui/clipview.js';

const PLUS_SVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14M12 5v14"/></svg>';
const CLIP_LOCATE_ERRORS = {
  clip_not_sent: '这条没从这台电脑传过，或者已经撤回了',
  version_not_found: '这一版的画面找不到了',
  drive_offline: '外接盘没插，插上再看',
  index_unreadable: '素材清单读不出来',
};
const ZERO_SCAN_ID = '0'.repeat(64);

function parseClipLinkTarget(ctx) {
  const clip = typeof ctx?.clip === 'string' ? ctx.clip : '';
  const fromRaw = typeof ctx?.from === 'string' ? ctx.from : '';
  const toRaw = typeof ctx?.to === 'string' ? ctx.to : '';
  if (!/^[0-9a-f]{64}$/.test(clip) || !/^\d+$/.test(fromRaw) || !/^\d+$/.test(toRaw)) return null;
  const startMs = Number(fromRaw);
  const endMs = Number(toRaw);
  if (!Number.isSafeInteger(startMs) || !Number.isSafeInteger(endMs) || startMs < 0 || startMs >= endMs) return null;
  return {fingerprint: clip, startMs, endMs};
}
const SEND_SVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 12h12"/><path d="m12 6 6 6-6 6"/><path d="M20 4v16"/></svg>';
const PLAY_OUTLINE_SVG = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>';
const SPARK_SVG = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9.94 15.5A2 2 0 0 0 8.5 14.06l-6.14-1.58a.5.5 0 0 1 0-.96L8.5 9.94A2 2 0 0 0 9.94 8.5l1.58-6.14a.5.5 0 0 1 .96 0l1.58 6.14a2 2 0 0 0 1.44 1.44l6.14 1.58a.5.5 0 0 1 0 .96l-6.14 1.58a2 2 0 0 0-1.44 1.44l-1.58 6.14a.5.5 0 0 1-.96 0z"/><path d="M20 3v4M22 5h-4M4 17v2M5 18H3"/></svg>';
const STAR_SVG = '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 2.8 2.85 5.77 6.37.93-4.61 4.49 1.09 6.34L12 17.34l-5.7 2.99 1.09-6.34L2.78 9.5l6.37-.93z"/></svg>';
const STAR_OUTLINE_SVG = '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linejoin="round" aria-hidden="true"><path d="m12 2.8 2.85 5.77 6.37.93-4.61 4.49 1.09 6.34L12 17.34l-5.7 2.99 1.09-6.34L2.78 9.5l6.37-.93z"/></svg>';

const styles = new CSSStyleSheet();
styles.replaceSync(`
.lib10{container-type:inline-size;overflow-wrap:anywhere;color:var(--ink)}
.lib10 [hidden]{display:none!important}
.lib10 :is(h1,h2,p){margin:0}
.lib10 :is(p,dd){max-width:44em}
.lib10 .ty-note{color:var(--ink-3)}
.lib10 .lib-head{display:flex;align-items:flex-end;justify-content:space-between;gap:12px 16px;flex-wrap:wrap;margin-bottom:20px}
.lib10 .lib-head p{margin-top:4px}
.lib10 .lib-head-acts{display:flex;gap:10px;flex-wrap:wrap}
.lib10 .lib-add{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:38px;padding:7px 14px;border-radius:10px;border:1px solid var(--rule-2);background:var(--panel);color:var(--ink-2);white-space:nowrap}
.lib10 .lib-add svg{width:16px;height:16px;flex:none}
.lib10 .lib-findbar{display:grid;grid-template-columns:minmax(0,1fr) 184px;gap:2px 10px}
#app .lib10 :is(input,select),.lib10 :is(input,select){background:var(--panel);border:1px solid var(--rule-2);border-radius:12px;padding:6px 12px;min-height:46px;min-width:0;width:100%;color:var(--ink);font-size:var(--ty-body-size);font-weight:var(--ty-body-weight);line-height:var(--ty-body-lh)}
#app .lib10 select,.lib10 select{appearance:none;-webkit-appearance:none;padding:6px 32px 6px 12px;background:linear-gradient(45deg,transparent 50%,var(--ink-3) 50%) calc(100% - 17px) 55%/5px 5px no-repeat,linear-gradient(135deg,var(--ink-3) 50%,transparent 50%) calc(100% - 12px) 55%/5px 5px no-repeat,var(--panel);max-width:100%;text-overflow:ellipsis}
.lib10 .lib-findbar label{display:flex;position:relative}
#app .lib10 .lib-findbar input,.lib10 .lib-findbar input{padding-left:42px}
.lib10 input::placeholder{color:var(--ink-4)}
.lib10 .lib-findbar svg{position:absolute;left:14px;top:14px;color:var(--ink-4)}
.lib10 :focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.lib10 .lib-meta{display:flex;align-items:center;justify-content:space-between;gap:0 16px;flex-wrap:wrap;margin-top:2px;padding-left:4px}
.lib10 .lib-recent{display:flex;align-items:center;gap:0 2px;flex-wrap:wrap}
.lib10 .lib-recent button{border:1px solid transparent;background:none;border-radius:10px;padding:5px 8px;min-height:32px;color:var(--ac-soft);cursor:pointer;font:inherit}
.lib10 .lib-copies{display:inline-flex;align-items:center;gap:8px;margin-left:auto;color:var(--ink-3)}
.lib10 .lib-dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--warn);flex:none}
.lib10 .lib-link{position:relative;border:1px solid transparent;border-radius:10px;background:none;min-height:32px;padding:5px 8px;color:var(--ac-soft);cursor:pointer}
.lib10 .lib-wants{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:8px;padding:1px;overflow-x:auto;scrollbar-width:none}
.lib10 .lib-wants::-webkit-scrollbar{display:none}
.lib10 .lib-wants button{position:relative;flex:0 0 auto;min-height:32px;padding:6px 12px;border:0;border-radius:var(--r-pill);color:var(--ink-3);background:var(--panel);box-shadow:inset 0 0 0 1px var(--rule);cursor:pointer;white-space:nowrap}
.lib10 .lib-wants button i{font-style:normal;margin-left:5px}
.lib10 .lib-wants button[aria-pressed=true]{background:var(--ac-bg);color:var(--ac-soft);box-shadow:var(--inset-ac)}
.lib10 .lib-cut{flex:0 0 1px;align-self:center;height:18px;margin:0 5px;background:var(--rule-2)}
.lib10 .lib-body{margin-top:18px}
.lib10 .lib-poolhead{display:flex;align-items:center;justify-content:space-between;gap:8px 16px;margin-bottom:10px}
.lib10 .lib-poolhead>.ty-note{flex:0 0 auto;white-space:nowrap}
.lib10 .lib-fine{display:flex;flex:0 1 440px;min-width:0}
.lib10 .lib-fine-box{
  display:flex;align-items:center;gap:8px;flex:1 1 auto;min-width:0;
  padding:4px 4px 4px 10px;border:2px solid transparent;border-radius:16px;
  background:linear-gradient(var(--panel),var(--panel)) padding-box,linear-gradient(105deg,var(--ai-violet),var(--ai-rose) 52%,var(--ai-indigo)) border-box;
}
.lib10 .lib-fine-box:focus-within{box-shadow:0 0 0 4px color-mix(in srgb,var(--ai-lilac) 50%,transparent)}
.lib10 .lib-aimk{
  flex:0 0 22px;display:grid;place-items:center;width:22px;height:22px;border-radius:7px;
  color:var(--ai-violet);
  background:linear-gradient(135deg,var(--ai-lilac),var(--ai-pink) 50%,var(--ai-blue));
}
.lib10 .lib-fine-box label{flex:1 1 auto;min-width:0;display:flex}
#app .lib10 .lib-fine-box input,.lib10 .lib-fine-box input{border:0;background:none;min-height:36px;padding:6px 4px;border-radius:0}
.lib10 .lib-fine-box input:focus-visible{outline:0}
.lib10 .lib-aib{flex:0 0 auto;display:inline-flex;align-items:center;gap:6px;white-space:nowrap;min-height:38px;color:var(--ink)}
.lib10 .lib-aib svg{color:var(--ai-violet)}
.lib10 .lib-wall{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:20px 14px}
.lib10 .lib-card{display:grid;align-self:start;gap:0;min-width:0;text-align:left;border:0;background:none;padding:0;cursor:pointer}
.lib10 .lib-card>.ty-row-title{display:block;margin-top:10px}
.lib10 .lib-card>.ty-note:not(.lib-pic){display:block;margin-top:2px}
.lib10 .lib-pic{
  position:relative;display:grid;place-items:center;
  background:var(--raise);color:var(--ink-2);
  border-radius:12px;overflow:hidden;aspect-ratio:16/10;width:100%;
}
.lib10 .lib-pic:after{content:"";position:absolute;inset:0;border-radius:inherit;box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--ink) 8%,transparent);pointer-events:none}
.lib10 .lib-pic img{position:absolute;width:100%;height:100%;object-fit:cover;transition:transform .3s}
.lib10 .lib-pic.is-tall{background:var(--media-bg)}
.lib10 .lib-pic.is-tall img{position:absolute;inset:0;margin:auto;width:auto;height:100%;max-width:100%;max-height:100%;object-fit:contain}
.lib10 .lib-card[aria-pressed=true] .lib-pic{outline:3px solid var(--ac);outline-offset:1px}
.lib10 .lib-cvtl{position:absolute;left:8px;top:8px;right:8px;z-index:1;display:flex;flex-wrap:wrap;align-items:center;gap:6px;pointer-events:none}
.lib10 .lib-fav{display:grid;place-items:center;width:24px;height:24px;border-radius:50%;background:var(--media-scrim);color:var(--on-ac)}
.lib10 .lib-pic b{display:inline-flex;align-items:center;gap:3px;background:var(--ok-bg);color:var(--ok-ink);padding:3px 8px;border-radius:var(--r-pill)}
.lib10 .lib-pic small{position:absolute;bottom:8px;right:8px;background:var(--media-scrim);color:var(--on-ac);border-radius:6px;padding:3px 7px}
.lib10 .lib-said{display:flex;gap:6px;align-items:flex-start;margin-top:6px;padding:6px 8px;border-radius:8px;background:var(--ac-bg);color:var(--ac-soft)}
.lib10 .lib-said svg{flex:0 0 12px;width:12px;height:12px;margin-top:3px}
.lib10 .lib-picks:not(:empty){display:grid;gap:6px;margin-bottom:16px}
.lib10 .lib-picks button{display:grid;gap:4px;padding:12px;text-align:left;border:1px solid var(--rule);background:var(--panel);border-radius:var(--r-md)}
.lib10 .lib-picks button[aria-pressed=true]{background:var(--ac-bg);border-color:var(--ac)}
.lib10 .lib-warning{background:var(--warn-bg);color:var(--warn);border-radius:var(--r-md);padding:10px}
.lib10 .lib-more{margin:18px 0 0;color:var(--ink-3)}
.lib10 .lib-more-retry{border:0;background:none;padding:4px 0;color:var(--ac-soft);cursor:pointer;text-decoration:underline;text-underline-offset:3px}
.lib10 [data-slot-holder]{display:none}
.lib10 [data-topicbox-host]:has(>:not([hidden])){margin-bottom:14px}
.clipd .crf .lib-detail-err{color:var(--warn);margin-bottom:4px}
.clipd .crf [data-addpart].lib-addpart-err{color:var(--warn)}
.clipd .crf [data-addpart].lib-addpart-ok{color:var(--ok)}
.clipd .crf .lib-undo{flex:none;white-space:nowrap;min-height:42px;padding:8px 14px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--panel);color:var(--ink)}
.clipd .crf .lib-works-retry{margin-left:6px;border:0;background:none;padding:0;color:var(--ac-soft);cursor:pointer;font:inherit;text-decoration:underline}
.clipd .crf .btn.pri.lib-take-ok{background:var(--ok-bg);border-color:var(--ok-line);color:var(--ok)}
@media (hover:hover){
  .lib10 .lib-card:hover .lib-pic img{transform:scale(1.03)}
  .lib10 .lib-add:hover{border-color:var(--ac-2);color:var(--ink)}
  .lib10 .lib-recent button:hover{color:var(--ac-hover);text-decoration:underline}
  .lib10 .lib-link:hover{color:var(--ac-hover);text-decoration:underline}
  .lib10 .lib-more-retry:hover{color:var(--ac-hover)}
  .lib10 .lib-aib:hover{border-color:color-mix(in srgb,var(--ai-violet) 40%,var(--rule-2));background:color-mix(in srgb,var(--ai-lilac) 22%,var(--panel))}
}
@media(min-width:1181px){.lib10 .lib-wall{grid-template-columns:repeat(6,minmax(0,1fr))}}
@container (min-width:1320px){.lib10 .lib-wall{grid-template-columns:repeat(6,minmax(0,1fr))}}
@media(max-width:1180px){
  .lib10 .lib-wall{grid-template-columns:repeat(3,minmax(0,1fr))}
  .lib10 .lib-card[aria-pressed=true] .lib-pic{outline:0}
}
@media(max-width:760px){
  .lib10 .lib-head{align-items:flex-start;margin-bottom:16px}
  .lib10 .lib-add{position:relative}
  .lib10 .lib-add::after{content:"";position:absolute;inset:-3px 0}
  .lib10 .lib-findbar{grid-template-columns:minmax(0,1fr);gap:8px}
  .lib10 .lib-meta{margin:4px 0 -4px;gap:0 2px}
  .lib10 .lib-recent button{position:relative;z-index:1}
  .lib10 .lib-recent button::after{content:"";position:absolute;inset:-5px 0 -6px 0}
  .lib10 .lib-wants{flex-wrap:nowrap;margin:8px -16px -4px;padding:5px 16px}
  .lib10 .lib-wants button::after{content:"";position:absolute;inset:-5px 0}
  .lib10 .lib-copies{flex:1 1 100%;margin-left:0}
  .lib10 .lib-poolhead{flex-wrap:wrap}
  .lib10 .lib-poolhead>.ty-note{flex:1 1 100%;white-space:normal}
  .lib10 .lib-fine{flex:1 1 100%}
  .lib10 .lib-aib{min-height:40px}
  .lib10 .lib-link{z-index:1;padding:5px 8px}
  .lib10 .lib-link::after{content:"";position:absolute;inset:-6px -4px}
  .clipd .crf .lib-undo{min-height:44px}
}
@media(max-width:680px){
  .lib10 .lib-wall{grid-template-columns:repeat(2,minmax(0,1fr));gap:20px 12px}
}
@media (forced-colors:active){
  .lib10 .lib-fine-box{border-color:CanvasText}
}
`);

const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ref = ({assetId, version}) => ({assetId, version});
const same = (a, b) => a?.assetId === b?.assetId && a?.version === b?.version;
const takeKey = (item, seg) => JSON.stringify([
  item?.assetId || '',
  item?.version || 1,
  seg && !seg.需补看 && seg.startMs != null ? seg.startMs : null,
  seg && !seg.需补看 && seg.endMs != null ? seg.endMs : null,
]);

function clock(ms) {
  const value = Math.max(0, Number(ms) || 0);
  const totalSec = Math.floor(value / 1000);
  return Math.floor(totalSec / 60) + ':' + String(totalSec % 60).padStart(2, '0');
}
const secondsLabel = ms => {
  const s = Math.max(0, Math.round((Number(ms) || 0) / 1000));
  return `${s} 秒`;
};
const isTallItem = item => {
  const o = String(item?.orientation || '').trim().toLowerCase();
  return o === '竖屏' || o === 'portrait' || o === 'vertical' || item?.tall === true;
};
function speechMatchesQuery(speech, query) {
  const q = String(query || '').trim().toLowerCase();
  const text = String(speech?.text || '').toLowerCase();
  if (!q || !text) return false;
  const terms = q.split(/\s+/).filter(Boolean);
  return terms.some(t => text.includes(t));
}
const range = item => item.需补看 ? '还没细看' : clock(item.startMs) + ' 到 ' + clock(item.endMs);
const projectName = item => item.projectName || (item.projectId ? '已关联项目' : '单独归档');
const isVideoItem = item => {
  if (!item) return false;
  if (item.kind === 'photo') return false;
  if (item.kind === 'video') return true;
  return Boolean(item.durationMs || item.clipUrl);
};

function hasFilters(filters) {
  if (!filters || typeof filters !== 'object') return false;
  return Boolean(
    filters.inWork || filters.starred || filters.unused ||
    filters.place || filters.orientation || filters.capturedAt ||
    (Array.isArray(filters.tags) && filters.tags.length)
  );
}

function picture(item) {
  const badges = [];
  if (item.starred) badges.push(`<span class="lib-fav" aria-hidden="true">${STAR_SVG}</span>`);
  if (item.best) badges.push(`<b class="ty-label">${STAR_OUTLINE_SVG}特别好</b>`);
  const corner = item.durationMs ? clock(item.durationMs) : (item.kind === 'photo' ? '照片' : '');
  const tall = isTallItem(item);
  return `<span class="lib-pic${tall ? ' is-tall' : ''} ty-note"><span data-thumb>${item.hasThumbnail || item.frame ? '正在读小图' : '还没有小图'}</span>
    ${badges.length ? `<span class="lib-cvtl">${badges.join('')}</span>` : ''}
    ${corner ? `<small class="ty-label">${esc(corner)}</small>` : ''}</span>`;
}

function card(item, index, query = '') {
  const meta = item.original
    ? `${esc(projectName(item))}，已修，有原片`
    : `${esc(projectName(item))}，${item.useCount ? '用过 ' + item.useCount + ' 次' : '没用过'}${item.inWork && !item.useCount ? '，正在剪' : ''}`;
  const showSpeech = speechMatchesQuery(item.speech, query);
  return `<button type="button" class="lib-card" data-asset="${index}" aria-pressed="false" aria-haspopup="dialog">
    ${picture(item)}<span class="ty-row-title">${esc(item.title)}</span>
    <span class="ty-note">${meta}</span>
    ${item.missingDescription ? '<span class="ty-note">还没写描述</span>' : ''}
    ${showSpeech ? `<span class="lib-said ty-note">${PLAY_OUTLINE_SVG}<span>${clock(item.speech.startMs)}「${esc(item.speech.text)}」</span></span>` : ''}
    ${item.chapter ? `<span class="ty-note">${range(item.chapter)} ${esc(item.chapter.text)}</span>` : ''}
    ${item.partNo ? `<span class="ty-note">${esc(item.sourceTitle || '原片')} · 第 ${Number(item.partNo)} 段</span>` : ''}
  </button>`;
}

export function waitDeskJob(ctx, jobId, {onDone, onFailed, onStopped} = {}) {
  let timer = null;
  let stopped = false;
  const cancel = () => {
    stopped = true;
    clearTimeout(timer);
  };
  ctx.signal?.addEventListener('abort', cancel, {once: true});
  const poll = async () => {
    if (stopped || ctx.signal?.aborted) return;
    try {
      const res = await ctx.showJob?.(jobId);
      if (stopped || ctx.signal?.aborted) return;
      const info = res?.data ?? res;
      const state = info?.state || info?.stepReceipt?.state;
      if (state === 'done') {
        await onDone?.(info);
        return;
      }
      if (state === 'failed' || state === 'stopped') {
        if (state === 'stopped') onStopped?.(info);
        else onFailed?.(info);
        return;
      }
      timer = setTimeout(poll, 800);
    } catch {
      if (stopped || ctx.signal?.aborted) return;
      timer = setTimeout(poll, 1200);
    }
  };
  timer = setTimeout(poll, 500);
  return cancel;
}

export async function requestAssetsLook(ctx, refs, {onQueued, onDone, onFailed, onStopped, onError, onCancelled} = {}) {
  if (!Array.isArray(refs) || !refs.length) return null;
  const clean = refs
    .map(item => ({assetId: item?.assetId, version: item?.version}))
    .filter(item => item.assetId && Number.isInteger(item.version));
  if (!clean.length) return null;
  try {
    const {data: res} = await ctx.run('assets.look', {items: clean, key: crypto.randomUUID()});
    const jobId = res?.jobId || res?.receipt?.jobId;
    if (jobId && ctx.showJob) {
      onQueued?.(jobId, clean);
      return waitDeskJob(ctx, jobId, {onDone, onFailed, onStopped});
    }
    await onDone?.(res);
    return null;
  } catch (error) {
    if (error?.code === 'cancelled') {
      onCancelled?.();
      return null;
    }
    onError?.(error, clean);
    return null;
  }
}

export function mount(ctx) {
  if (ctx.tab === 'text') {
    return import('/pages/library-text.js').then(m => m.mount(ctx));
  }
  const {root, draft, signal, run, stateBlock} = ctx;
  const canSendText = Array.isArray(ctx.catalog) && ctx.catalog.some(item => item?.op === 'trip_text.deliver' || item?.op === 'trip_text.send');
  const hasLinkOp = Array.isArray(ctx.catalog) && ctx.catalog.some(item => item?.op === 'trip_text.link');
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, styles];
  root.innerHTML = `<div class="lib10 ty-body">
    <header class="lib-head" data-design-id="library-head" data-design-component="screen-head">
      <div><h1 class="ty-page-title">素材库</h1><p class="ty-note" data-count></p></div>
      <div class="lib-head-acts"><button type="button" class="btn ty-body lib-add" data-add>${PLUS_SVG}<span>添加素材</span></button></div>
    </header>
    <form class="lib-findbar" data-design-id="library-find" data-design-component="findbar">
      <label data-field><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>
      <input type="search" data-poolfind maxlength="500" aria-label="在所有项目里找" placeholder="画面、地点、哪年哪月都行，几个词用空格隔开"></label>
      <select aria-label="在哪个项目里找" data-poolproject><option value="">所有项目</option></select>
    </form>
    <div class="lib-meta">
      <div class="lib-recent ty-note"></div>
      <small class="lib-copies ty-note" data-copies hidden></small>
    </div>
    <div class="lib-wants" role="group" aria-label="按标签找，可以选几个" data-design-id="library-filter" data-design-component="chip" data-filter hidden></div>
    <div data-slot="topics"></div>
    <div class="lib-body"><section data-design-id="library-wall" data-design-component="clipcard">
      <div class="lib-poolhead">
        <p class="ty-note" data-poolnote>特别好的在前，再按拍摄时间从近到远</p>
        <form class="lib-fine" hidden>
          <div class="lib-fine-box">
            <span class="lib-aimk" aria-hidden="true">${SPARK_SVG}</span>
            <label data-field><input data-finefind maxlength="500" aria-label="从找到的里面，想要什么样的" placeholder="想要什么样的？比如：收尾用，安静一点"></label>
            <button class="btn lib-aib" type="submit" data-finego>${SPARK_SVG}<span>AI 一键细找</span></button>
          </div>
        </form>
      </div>
      <div data-topicbox-host></div>
      <div data-feedback aria-live="polite"></div><div data-empty></div>
      <div data-picks class="lib-picks"></div><div data-slot="segments"></div>
      <div data-pool class="lib-wall"></div><p class="lib-more ty-note" data-poolmore hidden></p>
    </section></div>
    <div data-slot-holder hidden>
      <div data-slot="where"></div>
      <div data-slot="said"></div>
      <div data-slot="tags"></div>
    </div></div>`;

  const $ = selector => root.querySelector(selector);
  const search = $('[data-poolfind]'), project = $('[data-poolproject]'), fine = $('[data-finefind]');
  const filterBar = $('[data-filter]');
  const copiesEl = $('[data-copies]');
  const poolHead = $('.lib-poolhead'), poolNote = $('[data-poolnote]'), fineForm = $('.lib-fine');
  const topicBoxHost = $('[data-topicbox-host]');
  const wall = $('[data-pool]'), picks = $('[data-picks]');
  const feedback = $('[data-feedback]'), empty = $('[data-empty]'), more = $('[data-poolmore]');
  const slotNodes = {
    where: $('[data-slot="where"]'),
    said: $('[data-slot="said"]'),
    tags: $('[data-slot="tags"]'),
  };
  const data = {hits: [], segments: [], selected: null, segment: null, facets: null, topicId: draft.topicId ?? null};
  let pending, timer, lastSuccess, cursor, fineActive = false, modal = null;
  let clipLinkModal = null, clipLocatePending = null, clipLocateSeq = 0;
  let detailPending = null, detailSeq = 0;
  let wherePending = null, whereSeq = 0;
  let worksState = {status: 'idle', items: [], error: ''};
  let whereByAsset = new Map();
  let detailCache = new Map();
  let detailErrorByAsset = new Map();
  let takenByKey = new Map();
  let takeNoteByKey = new Map();
  let assetNoteById = new Map();
  let takeBusyKeys = new Set();
  let undoBusyKeys = new Set();
  let moreLoading = false;
  let moreFailed = false;
  let hasScrolled = false;
  let moreObserver = null;
  let stopLookJob = null;
  const thumbs = new Map();

  search.value = draft.query || '';
  fine.value = draft.fine || '';
  draft.projectId ??= '';
  draft.filters ??= {};
  draft.recent ??= [];

  function projects(items) {
    const names = new Map(items.map((p, i) => [p.projectId, p.name || '项目 ' + (i + 1)]));
    if (ctx.projectId && !names.has(ctx.projectId)) names.set(ctx.projectId, ctx.project?.title || '当前项目');
    if (draft.projectId && !names.has(draft.projectId)) names.set(draft.projectId, '选中的项目');
    project.replaceChildren(new Option('所有项目', ''), ...[...names].map(([key, v]) => new Option(v, key)));
    project.value = draft.projectId;
  }
  projects([]);

  function emit() { root.dispatchEvent(new CustomEvent('library-change', {detail: data})); }

  function renderFilterBar(facets) {
    if (!facets || typeof facets !== 'object') {
      filterBar.hidden = true;
      filterBar.replaceChildren();
      return;
    }
    const active = hasFilters(draft.filters);
    if (Number(facets.total) === 0 && !active) {
      filterBar.hidden = true;
      filterBar.replaceChildren();
      return;
    }
    const selectedTags = new Set(Array.isArray(draft.filters.tags) ? draft.filters.tags : []);
    const tagList = Array.isArray(facets.tags) ? facets.tags : [];
    const whatTags = tagList.filter(t => t.category !== '能用在哪');
    const useTags = tagList.filter(t => t.category === '能用在哪');
    const orients = Array.isArray(facets.orientation) ? facets.orientation : [];

    const pill = (label, count, pressed, attrs) =>
      `<button class="ty-note" type="button" aria-pressed="${pressed ? 'true' : 'false'}" ${attrs}>${esc(label)}<i>${Number(count) || 0}</i></button>`;
    const parts = [pill('全部', facets.total, !active, 'data-want="all"')];
    const quickVisible = [
      ['inWork', '正在剪的', facets.inWork],
      ['starred', '收藏', facets.starred],
      ['unused', '没用过', facets.unused],
    ].filter(([key, , n]) => Number(n) > 0 || Boolean(draft.filters[key]));
    if (quickVisible.length) {
      parts.push('<span class="lib-cut" aria-hidden="true"></span>');
      for (const [key, label, n] of quickVisible) {
        parts.push(pill(label, n, Boolean(draft.filters[key]), `data-want="${key}"`));
      }
    }
    if (whatTags.length) {
      parts.push('<span class="lib-cut" aria-hidden="true"></span>');
      for (const t of whatTags) {
        parts.push(pill(t.value, t.count, selectedTags.has(t.value), `data-want-tag="${esc(t.value)}"`));
      }
    }
    if (useTags.length) {
      parts.push('<span class="lib-cut" aria-hidden="true"></span>');
      for (const t of useTags) {
        parts.push(pill(t.value, t.count, selectedTags.has(t.value), `data-want-tag="${esc(t.value)}"`));
      }
    }
    if (orients.length) {
      parts.push('<span class="lib-cut" aria-hidden="true"></span>');
      for (const o of orients) {
        parts.push(pill(o.value, o.count, draft.filters.orientation === o.value, `data-want-orient="${esc(o.value)}"`));
      }
    }
    filterBar.innerHTML = parts.join('');
    filterBar.hidden = false;
  }

  async function loadSecondCopy() {
    try {
      const resp = await fetch('/api/settings/archive/second-copy', {
        mode: 'same-origin',
        credentials: 'same-origin',
        headers: {Accept: 'application/json'},
        signal,
      });
      if (!resp.ok || signal.aborted) return;
      const sc = await resp.json().catch(() => null);
      if (signal.aborted) return;
      const missing = Number(sc?.missingSecondCopyCount);
      const hasDisk = Boolean(sc?.primaryExternal) || (Array.isArray(sc?.locations) && sc.locations.length > 0);
      if (!sc || sc.state !== 'ready' || !sc.counted || !hasDisk || !Number.isFinite(missing) || missing <= 0) {
        copiesEl.hidden = true;
        copiesEl.replaceChildren();
        return;
      }
      const text = sc.autoCopy ? `${missing} 个还差一份，插上外接盘就自动存` : `${missing} 个还差一份`;
      copiesEl.innerHTML = `<i class="lib-dot" aria-hidden="true"></i><span>${esc(text)}</span><button type="button" class="lib-link ty-note" data-copies-detail>详情</button>`;
      copiesEl.hidden = false;
    } catch {
      if (!signal.aborted) {
        copiesEl.hidden = true;
        copiesEl.replaceChildren();
      }
    }
  }

  function enrichItem(item) {
    if (!item) return item;
    const cached = detailCache.get(JSON.stringify(ref(item)));
    let merged = cached
      ? {
          ...cached,
          ...item,
          segments: (Array.isArray(cached.segments) && cached.segments.length ? cached.segments : item.segments),
          speechRows: cached.speechRows ?? item.speechRows,
          tagRows: cached.tagRows ?? item.tagRows,
          original: cached.original ?? item.original,
          places: cached.places ?? item.places,
        }
      : item;
    if (!merged.frame) {
      const image = thumbs.get(JSON.stringify(ref(merged)));
      if (image?.state === 'ready' && /^data:image\/(jpeg|png|webp);base64,/.test(image.src)) {
        merged = {...merged, thumbSrc: image.src};
      }
    }
    return merged;
  }

  function isDiskOffline(item) {
    if (!item) return false;
    const w = whereByAsset.get(item.assetId);
    if (w && w.status) return w.status === 'disk_only_offline';
    return item.places?.pc === false;
  }

  const assetKey = item => JSON.stringify(ref(item || {}));

  function getActiveNote(cur, seg) {
    if (!cur) return null;
    return takeNoteByKey.get(takeKey(cur, seg)) || assetNoteById.get(assetKey(cur)) || null;
  }

  function getFooterNote(cur, seg) {
    const activeNote = getActiveNote(cur, seg);
    if (activeNote?.text) return activeNote.text;
    if (isDiskOffline(cur)) return '原片在外接盘，插上再取';
    if (worksState.status === 'error') return worksState.error || '作品列表没读到，稍后再试一次';
    const video = isVideoItem(cur);
    if (!video) return '加的是整张照片';
    if (seg && !seg.需补看 && seg.startMs != null && seg.endMs != null) {
      return `加的是 ${range(seg)}，${secondsLabel(seg.endMs - seg.startMs)}`;
    }
    return cur?.durationMs ? `加的是整条，${clock(cur.durationMs)}` : '加的是整条';
  }

  function modalFooterConfig() {
    return {
      select: worksState.items.length
        ? {
            label: '加进哪件作品',
            value: draft.takeProjectId || worksState.items[0].projectId,
            options: worksState.items.map(w => ({value: w.projectId, label: w.title || w.projectId})),
          }
        : undefined,
      primaryLabel: '加进去',
      primaryDisabled: false,
      note: (cur, seg) => getFooterNote(cur, seg),
      onPrimary: handleTake,
    };
  }

  function syncModalFooter() {
    if (!modal?.dialog?.isConnected) return;
    const crf = modal.dialog.querySelector('.crf');
    if (!crf) return;
    const cur = modal.item;
    const seg = modal.segment;
    const key = takeKey(cur, seg);
    const aKey = assetKey(cur);
    const addPart = crf.querySelector('[data-addpart]');
    const addSelect = crf.querySelector('[data-addto]');
    const addBtn = crf.querySelector('[data-added]');
    const addtoRow = crf.querySelector('.addto');
    if (!addBtn || !addPart || !addtoRow) return;

    let detailErrEl = crf.querySelector('[data-detail-err]');
    if (!detailErrEl) {
      detailErrEl = document.createElement('p');
      detailErrEl.className = 'ty-note lib-detail-err';
      detailErrEl.dataset.detailErr = '';
      detailErrEl.hidden = true;
      crf.prepend(detailErrEl);
    }
    if (cur && detailErrorByAsset.has(aKey)) {
      detailErrEl.hidden = false;
      detailErrEl.replaceChildren('这份的详细没读到 ');
      const retryDetail = document.createElement('button');
      retryDetail.type = 'button';
      retryDetail.className = 'lib-works-retry';
      retryDetail.dataset.detailRetry = '';
      retryDetail.textContent = '再试一次';
      retryDetail.onclick = () => loadDetail(cur, modal?.segment ?? null);
      detailErrEl.append(retryDetail);
    } else {
      detailErrEl.hidden = true;
      detailErrEl.replaceChildren();
    }

    let undoBtn = addtoRow.querySelector('[data-take-undo]');
    if (!undoBtn) {
      undoBtn = document.createElement('button');
      undoBtn.type = 'button';
      undoBtn.className = 'btn ty-body lib-undo';
      undoBtn.dataset.takeUndo = '';
      undoBtn.textContent = '撤回';
      undoBtn.hidden = true;
      undoBtn.onclick = () => handleUndo();
      addtoRow.append(undoBtn);
    }

    if (worksState.items.length) {
      const prevVal = addSelect.value || draft.takeProjectId || (ctx.projectId || '');
      const validPrev = worksState.items.some(w => w.projectId === prevVal)
        ? prevVal
        : worksState.items[0].projectId;
      draft.takeProjectId = validPrev;
      const sigNow = [...addSelect.options].map(o => `${o.value}:${o.textContent}`).join('|');
      const sigNext = worksState.items.map(w => `${w.projectId}:${w.title || w.projectId}`).join('|');
      if (sigNow !== sigNext) {
        addSelect.replaceChildren(...worksState.items.map(w => new Option(w.title || w.projectId, w.projectId)));
      }
      addSelect.value = validPrev;
      addSelect.hidden = false;
      addSelect.onchange = () => {
        draft.takeProjectId = addSelect.value;
        takeNoteByKey.delete(key);
        syncModalFooter();
      };
    } else {
      addSelect.hidden = true;
    }

    const taken = takenByKey.get(key);
    const offline = isDiskOffline(cur);
    const isTaking = takeBusyKeys.has(key);
    const isUndoing = undoBusyKeys.has(key);
    addBtn.classList.toggle('lib-take-ok', Boolean(taken));
    if (offline) {
      addBtn.textContent = '插上外接盘再取';
      addBtn.disabled = true;
      undoBtn.hidden = true;
    } else if (taken) {
      addBtn.textContent = '加好了';
      addBtn.disabled = true;
      undoBtn.hidden = false;
      undoBtn.disabled = isUndoing;
    } else if (isTaking) {
      addBtn.textContent = '正在加…';
      addBtn.disabled = true;
      undoBtn.hidden = true;
    } else {
      addBtn.textContent = '加进去';
      addBtn.disabled = worksState.status === 'loading' || (worksState.status === 'error' && !worksState.items.length);
      undoBtn.hidden = true;
    }

    const activeNote = getActiveNote(cur, seg);
    const noteText = getFooterNote(cur, seg);
    addPart.textContent = noteText;
    const isErr = activeNote?.tone === 'error' || (!activeNote && worksState.status === 'error') || (!activeNote && offline);
    const isOk = activeNote?.tone === 'ok' || Boolean(taken && !activeNote);
    addPart.classList.toggle('lib-addpart-err', isErr);
    addPart.classList.toggle('lib-addpart-ok', !isErr && isOk);
    if (worksState.status === 'error' && !worksState.items.length && !offline) {
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.className = 'lib-works-retry';
      retry.textContent = '再试一次';
      retry.onclick = () => { takeNoteByKey.delete(key); loadWorks(true); };
      addPart.append(' ', retry);
    }
  }

  async function loadWorks(force = false) {
    if (worksState.status === 'loading') return;
    if (!force && worksState.status === 'ready') return;
    worksState = {...worksState, status: 'loading', error: ''};
    syncModalFooter();
    try {
      const {data: res} = await run('works.list', {}, {signal});
      const items = Array.isArray(res?.works) ? res.works : [];
      worksState = {status: 'ready', items, error: ''};
      if (items.length && !items.some(w => w.projectId === draft.takeProjectId)) {
        const preferred = ctx.projectId && items.some(w => w.projectId === ctx.projectId)
          ? ctx.projectId
          : items[0].projectId;
        draft.takeProjectId = preferred;
      }
    } catch (error) {
      if (signal.aborted) return;
      worksState = {
        status: 'error',
        items: worksState.items,
        error: error?.told || '作品列表没读到，稍后再试一次',
      };
    }
    syncModalFooter();
  }

  async function handleTake(cur, seg, {target}) {
    const key = takeKey(cur, seg);
    if (!cur || takeBusyKeys.has(key)) return;
    if (isDiskOffline(cur)) {
      takeNoteByKey.set(key, {tone: 'error', text: '原片在外接盘，插上再取'});
      syncModalFooter();
      return;
    }
    const projectId = target || draft.takeProjectId || modal?.dialog?.querySelector('[data-addto]')?.value;
    if (!projectId) {
      takeNoteByKey.set(key, {tone: 'error', text: worksState.error || '先选一件作品再加'});
      syncModalFooter();
      return;
    }
    takeBusyKeys.add(key);
    takeNoteByKey.delete(key);
    syncModalFooter();
    const itemPayload = {assetId: cur.assetId};
    if (seg && !seg.需补看 && seg.startMs != null && seg.endMs != null) {
      itemPayload.ranges = [{startMs: seg.startMs, endMs: seg.endMs}];
    }
    try {
      // Save request intentionally omits page signal so it completes even if user navigates away.
      const {data: res} = await run('footage.take', {
        projectId,
        items: [itemPayload],
        key: crypto.randomUUID(),
      });
      if (!res?.receiptId) throw Object.assign(new Error('invalid'), {told: '没拿到回执，请先核对作品里有没有'});
      takenByKey.set(key, {receiptId: res.receiptId, projectId, title: res.title || ''});
      takeNoteByKey.set(key, {tone: 'ok', text: '加好了，原片没动'});
      refresh({silent: true});
    } catch (error) {
      takeNoteByKey.set(key, {tone: 'error', text: error?.told || '没加进去，再试一次'});
    } finally {
      takeBusyKeys.delete(key);
      syncModalFooter();
    }
  }

  async function handleUndo() {
    if (!modal) return;
    const cur = modal.item;
    const seg = modal.segment;
    const key = takeKey(cur, seg);
    if (undoBusyKeys.has(key)) return;
    const rec = takenByKey.get(key);
    if (!rec?.receiptId) return;
    undoBusyKeys.add(key);
    takeNoteByKey.delete(key);
    syncModalFooter();
    try {
      // Undo write intentionally omits page signal.
      await run('footage.take.undo', {receiptId: rec.receiptId, key: crypto.randomUUID()});
      takenByKey.delete(key);
      takeNoteByKey.set(key, {tone: 'ok', text: '已撤回，作品里的文件已去掉'});
      refresh({silent: true});
    } catch (error) {
      takeNoteByKey.set(key, {tone: 'error', text: error?.told || '撤回没做成，再试一次'});
    } finally {
      undoBusyKeys.delete(key);
      syncModalFooter();
    }
  }

  function applyStarState(cur, starred, favorites) {
    const k = JSON.stringify(ref(cur));
    const prev = detailCache.get(k);
    if (prev) detailCache.set(k, {...prev, starred, ...(Array.isArray(favorites) ? {favorites} : {})});
    cur.starred = starred;
    if (Array.isArray(favorites)) cur.favorites = favorites;
    for (const h of data.hits) {
      if (same(h, cur)) {
        h.starred = starred;
        if (Array.isArray(favorites)) h.favorites = favorites;
      }
    }
  }

  async function loadDetail(item, preferredSegment = null) {
    if (!item?.assetId || !modal) return;
    detailPending?.abort();
    const controller = new AbortController();
    detailPending = controller;
    const seq = ++detailSeq;
    const aKey = assetKey(item);
    const reqSignal = AbortSignal.any([signal, controller.signal]);
    try {
      const {data: res} = await run('assets.show', ref(item), {signal: reqSignal});
      if (reqSignal.aborted || seq !== detailSeq || !modal || !same(data.selected, item)) return;
      if (res?.asset && same(res.asset, item)) {
        detailErrorByAsset.delete(aKey);
        const merged = {
          ...item,
          ...res.asset,
          places: res.asset.places ?? item.places,
          segments: Array.isArray(res.asset.segments) && res.asset.segments.length
            ? res.asset.segments
            : (Array.isArray(item.segments) && item.segments.length ? item.segments : (Array.isArray(res.segments) ? res.segments : [])),
        };
        detailCache.set(aKey, merged);
        modal.update({item: enrichItem(merged)});
        data.segment = modal.segment;
        syncModalFooter();
      } else {
        detailErrorByAsset.set(aKey, true);
        syncModalFooter();
      }
    } catch {
      if (reqSignal.aborted || seq !== detailSeq || !modal || !same(data.selected, item)) return;
      detailErrorByAsset.set(aKey, true);
      syncModalFooter();
    } finally {
      if (detailPending === controller) detailPending = null;
    }
  }

  async function loadWhere(item) {
    if (!item?.assetId || !modal) return;
    wherePending?.abort();
    const controller = new AbortController();
    wherePending = controller;
    const seq = ++whereSeq;
    const reqSignal = AbortSignal.any([signal, controller.signal]);
    try {
      const resp = await fetch(`/api/settings/archive/where?assetId=${encodeURIComponent(item.assetId)}`, {
        mode: 'same-origin',
        credentials: 'same-origin',
        headers: {Accept: 'application/json'},
        signal: reqSignal,
      });
      if (!resp.ok || reqSignal.aborted || seq !== whereSeq || !modal || !same(data.selected, item)) return;
      const w = await resp.json().catch(() => null);
      if (!w || reqSignal.aborted || seq !== whereSeq || !modal || !same(data.selected, item)) return;
      whereByAsset.set(item.assetId, w);
      syncModalFooter();
    } catch {
      // Ignore; item.places fallback still works.
    } finally {
      if (wherePending === controller) wherePending = null;
    }
  }

  async function requestLook(refs, onWritten) {
    if (!Array.isArray(refs) || !refs.length) return;
    const clean = refs.map(ref).filter(r => r.assetId && Number.isInteger(r.version));
    if (!clean.length) return;
    const targetKeys = clean.map(assetKey);
    stopLookJob?.();
    stopLookJob = await requestAssetsLook(ctx, clean, {
      onQueued() {
        for (const k of targetKeys) {
          assetNoteById.set(k, {tone: 'ok', text: '正在逐段看一遍，看完自动更新'});
        }
        syncModalFooter();
      },
      async onDone() {
        detailCache.clear();
        await onWritten?.();
        if (modal && data.selected) await loadDetail(data.selected);
        refresh({silent: true});
      },
      onFailed() {
        if (data.selected) {
          assetNoteById.set(assetKey(data.selected), {tone: 'error', text: '没看成，先没动原来的'});
        }
        syncModalFooter();
      },
      onStopped() {
        if (data.selected) {
          assetNoteById.set(assetKey(data.selected), {tone: 'error', text: '已经停下了，看过的留着'});
        }
        syncModalFooter();
      },
      onError(error) {
        if (modal) {
          for (const k of targetKeys) {
            assetNoteById.set(k, {tone: 'error', text: error?.told || '这次没看成，再试一次'});
          }
          syncModalFooter();
        } else {
          feedback.innerHTML = stateBlock('error', {title: error?.told || '这次没看成，再试一次'});
        }
      },
    });
  }

  function paintThumb(host, item) {
    const target = host.querySelector('[data-thumb]');
    if (!target) return;
    if (item.frame) {
      const img = new Image();
      img.alt = '';
      img.loading = 'lazy';
      img.onerror = () => {
        const err = document.createElement('span');
        err.dataset.thumb = '';
        err.textContent = '这张读不出来';
        img.replaceWith(err);
      };
      img.src = frameUrlFor(item.frame, 320);
      target.replaceWith(img);
      return;
    }
    const image = thumbs.get(JSON.stringify(ref(item)));
    if (!image) return;
    if (image.state !== 'ready' || !/^data:image\/(jpeg|png|webp);base64,/.test(image.src)) {
      target.textContent = image.state === 'missing' ? '还没有小图' : '这张读不出来';
      return;
    }
    const img = new Image();
    img.alt = '';
    img.onerror = () => { target.textContent = '这张读不出来'; };
    img.src = image.src;
    target.replaceWith(img);
  }

  async function loadThumbs(items) {
    const refs = items.filter(h => !h.frame && h.hasThumbnail && !thumbs.has(JSON.stringify(ref(h)))).map(ref);
    if (!refs.length) return;
    try {
      const {data: result} = await run('assets.thumbnail', {assetVersions: refs});
      for (const img of result.images) thumbs.set(JSON.stringify(ref(img)), img);
    } catch {
      if (signal.aborted) return;
      for (const key of refs) thumbs.set(JSON.stringify(key), {state: 'unreadable'});
    }
    wall.querySelectorAll('[data-asset]').forEach((el, i) => paintThumb(el, data.hits[i]));
    if (modal && data.selected) modal.update({item: enrichItem(data.selected)});
  }

  function syncPressed() {
    wall.querySelectorAll('[data-asset]').forEach((el, i) =>
      el.setAttribute('aria-pressed', String(same(data.hits[i], data.selected))));
    picks.querySelectorAll('[data-pick]').forEach((el, i) =>
      el.setAttribute('aria-pressed', String(data.segments[i] === data.segment)));
  }

  function closeClipLinkModal() {
    clipLocatePending?.abort();
    clipLocatePending = null;
    clipLocateSeq += 1;
    clipLinkModal?.dispose();
    clipLinkModal = null;
  }

  function stripClipFromUrl() {
    const params = new URLSearchParams(location.hash.slice(1));
    if (params.get('view') !== 'library') return;
    if (!params.has('clip') && !params.has('from') && !params.has('to')) return;
    params.delete('clip');
    params.delete('from');
    params.delete('to');
    const nextHash = params.toString();
    history.replaceState(null, '', `${location.pathname}${location.search}${nextHash ? '#' + nextHash : ''}`);
  }

  async function runClipLocate(target) {
    if (!clipLinkModal) return;
    clipLocatePending?.abort();
    const controller = new AbortController();
    clipLocatePending = controller;
    const seq = ++clipLocateSeq;
    const reqSignal = AbortSignal.any([signal, controller.signal]);
    clipLinkModal.update({
      item: {assetId: '', version: 1, title: '正在找那几秒', facts: '正在找那几秒', kind: 'photo'},
      items: [],
      index: -1,
      stageState: {kind: 'loading', message: '正在找那几秒'},
      parts: [],
      rangeBadge: '',
      endMs: null,
    });
    try {
      const {data: res} = await run('trip_text.locate', {
        fingerprint: target.fingerprint,
        startMs: target.startMs,
        endMs: target.endMs,
      }, {signal: reqSignal});
      if (reqSignal.aborted || seq !== clipLocateSeq || !clipLinkModal) return;
      const rawParts = Array.isArray(res?.parts) ? res.parts : [];
      if (!rawParts.length) throw Object.assign(new Error('missing'), {code: 'version_not_found'});
      const mappedParts = rawParts.map(p => ({
        ...p,
        clipUrl: `/api/footage/clip/${ZERO_SCAN_ID}/${encodeURIComponent(p.assetId)}?v=${encodeURIComponent(p.version)}`,
      }));
      const first = mappedParts[0];
      const badge = (!res.moved && mappedParts.length === 1)
        ? `${clock(first.startMs)}–${clock(first.endMs)}`
        : `${clock(target.startMs)}–${clock(target.endMs)}`;
      clipLinkModal.update({
        stageState: null,
        item: {
          assetId: first.assetId,
          version: first.version,
          title: res.title || '未命名素材',
          facts: res.moved ? `原片已切成小段，连着放 ${badge}` : `停在 ${badge}`,
          kind: 'video',
          frame: first.frame || '',
          clipUrl: first.clipUrl,
          segments: [],
        },
        items: [],
        index: -1,
        parts: mappedParts,
        startMs: first.startMs,
        endMs: first.endMs,
        rangeBadge: badge,
      });
    } catch (error) {
      if (reqSignal.aborted || seq !== clipLocateSeq || !clipLinkModal) return;
      if (error?.state === 'expired' || error?.state === 'offline') {
        closeClipLinkModal();
        ctx.onFailure?.(error);
        return;
      }
      const code = error?.code || '';
      const msg = CLIP_LOCATE_ERRORS[code] || error?.told || '发送记录读不到，先打不开';
      const canRetry = code === 'drive_offline';
      clipLinkModal.update({
        item: {assetId: '', version: 1, title: '打不开这一段', facts: msg, kind: 'photo'},
        items: [],
        index: -1,
        stageState: {
          kind: 'error',
          message: msg,
          ...(canRetry ? {retryLabel: '再试一次', onRetry: () => runClipLocate(target)} : {}),
        },
        parts: [],
        rangeBadge: '',
        endMs: null,
      });
    } finally {
      if (clipLocatePending === controller) clipLocatePending = null;
    }
  }

  function openClipLink(target) {
    if (modal) modal.close();
    closeClipLinkModal();
    clipLinkModal = openClipView({
      item: {assetId: '', version: 1, title: '正在找那几秒', facts: '正在找那几秒', kind: 'photo'},
      items: [],
      index: -1,
      ariaLabel: '看一个素材',
      hideProject: true,
      hideSegments: true,
      stageState: {kind: 'loading', message: '正在找那几秒'},
      onClose() {
        clipLocatePending?.abort();
        clipLocatePending = null;
        clipLocateSeq += 1;
        clipLinkModal = null;
      },
    });
    runClipLocate(target);
  }

  function openModal(item, segment = null) {
    closeClipLinkModal();
    const enriched = enrichItem(item);
    const enrichedHits = data.hits.map(enrichItem);
    const index = enrichedHits.findIndex(h => same(h, item));
    if (modal) {
      modal.update({item: enriched, items: enrichedHits, index, segment, slots: slotNodes});
      syncModalFooter();
      loadWorks();
      loadDetail(item, segment);
      loadWhere(item);
      return;
    }
    modal = openClipView({
      item: enriched,
      items: enrichedHits,
      index,
      segment,
      slots: slotNodes,
      ariaLabel: '看一个素材',
      hideProject: true,
      defaultToFirstSegment: true,
      showUnusedUsedRow: true,
      segments: cur => Array.isArray(cur?.segments) ? cur.segments : [],
      frameUrl: cur => cur?.frame || cur?.thumbSrc || '',
      clipUrl: cur => cur?.clipUrl || '',
      star: {
        isPressed: cur => Boolean(cur?.starred),
        labelOff: '收藏',
        labelOn: '已收藏',
        async onToggle(cur, btn, syncStar) {
          if (btn.disabled) return;
          btn.disabled = true;
          const aKey = assetKey(cur);
          const nextAction = cur.starred ? 'unstar' : 'star';
          try {
            const {data: res} = await run('assets.add', {
              assetId: cur.assetId,
              version: cur.version,
              action: nextAction,
              key: crypto.randomUUID(),
            });
            applyStarState(cur, Boolean(res?.starred), res?.favorites);
            syncStar();
            assetNoteById.set(aKey, {tone: 'ok', text: res?.starred ? '已收藏，下次排在前面' : '已取消收藏'});
            syncModalFooter();
            refresh({silent: true});
          } catch (error) {
            if (error?.code !== 'cancelled') {
              assetNoteById.set(aKey, {tone: 'error', text: error?.told || '收藏没存成，再试一次'});
              syncModalFooter();
            }
          } finally {
            btn.disabled = false;
          }
        },
      },
      footer: modalFooterConfig(),
      onLookOne(cur) {
        requestLook([ref(cur)], async () => {
          await loadDetail(cur);
        });
      },
      onNavigate(next) {
        data.selected = data.hits.find(h => same(h, next)) || next;
        data.segment = null;
        syncPressed();
        emit();
        syncModalFooter();
        loadDetail(data.selected);
        loadWhere(data.selected);
      },
      onSelectSegment(seg) {
        data.segment = seg;
        syncPressed();
        emit();
        syncModalFooter();
      },
      onOriginal(cur) {
        if (cur?.original) inspect(cur.original);
      },
      onNeighbor(adj) {
        inspect(adj);
      },
      onClose() {
        detailPending?.abort();
        wherePending?.abort();
        data.selected = null;
        data.segment = null;
        modal = null;
        syncPressed();
        emit();
      },
    });
    syncModalFooter();
    loadWorks();
    loadDetail(item, segment);
    loadWhere(item);
  }

  function select(item, segment = null, open = true) {
    data.selected = item;
    data.segment = segment;
    syncPressed();
    if (item && open) {
      openModal(item, segment);
    } else if (!item && modal) {
      modal.close();
    }
    emit();
  }

  function renderMore() {
    if (!cursor) {
      more.hidden = true;
      more.replaceChildren();
      return;
    }
    more.hidden = false;
    if (moreFailed) {
      more.innerHTML = '<button type="button" class="lib-more-retry ty-note" data-more-retry>没读到后面的，再试一次</button>';
      return;
    }
    if (moreLoading) {
      more.textContent = '正在读后面的…';
      return;
    }
    more.textContent = `先放 ${data.hits.length} 个，往下滚接着看`;
  }

  function list(result, append, silent = false) {
    if (!Array.isArray(result?.hits) || !Array.isArray(result.projects) ||
        result.hits.some(h => !h?.assetId || !Number.isInteger(h.version) || !Array.isArray(h.tags))) throw Error();
    const prevCursor = cursor;
    data.hits = append ? data.hits.concat(result.hits) : result.hits;
    data.revision = result.revision;
    data.facets = result.facets ?? null;
    if (!silent) {
      data.segments = [];
      fineActive = false;
      picks.replaceChildren();
      if (!append) ctx.library.clearFine?.();
    }
    moreLoading = false;
    moreFailed = false;
    cursor = append && (!result.hits.length || result.cursor === prevCursor) ? null : result.cursor;
    renderMore();
    projects(result.projects);
    renderFilterBar(result.facets);
    const otherFilter = [draft.query,
      draft.filters.place, draft.filters.orientation, draft.filters.capturedAt,
      ...(draft.filters.tags || []), draft.filters.inWork && '正在剪的',
      draft.filters.starred && '收藏', draft.filters.unused && '没用过'].filter(Boolean).join(' ');
    const filter = [draft.query, draft.projectId && project.selectedOptions[0].text,
      draft.filters.place, draft.filters.orientation, draft.filters.capturedAt,
      ...(draft.filters.tags || []), draft.filters.inWork && '正在剪的',
      draft.filters.starred && '收藏', draft.filters.unused && '没用过'].filter(Boolean).join(' ');
    const isSearching = Boolean(filter);
    if (result.libraryTotal != null) data.libraryTotal = result.libraryTotal;
    else if (!draft.projectId && result.facets?.total != null) data.libraryTotal = result.facets.total;
    const totalAll = result.libraryTotal ?? (draft.projectId ? data.libraryTotal : null) ?? result.facets?.total ?? result.total;
    $('[data-count]').textContent = '一共 ' + totalAll + ' 个原片，都归档在一处';
    poolHead.hidden = data.hits.length === 0;
    fineForm.hidden = !isSearching || data.hits.length === 0;
    poolNote.textContent = isSearching ? '找到 ' + result.total + ' 个' : '特别好的在前，再按拍摄时间从近到远';
    const emptyProjectOnly = Boolean(draft.projectId && !otherFilter);
    empty.innerHTML = data.hits.length ? ''
      : emptyProjectOnly ? stateBlock('empty', {title: '这个项目里还没有素材', action: 'allProjects', label: '看所有项目'})
      : filter ? stateBlock('filtered', {filter})
      : stateBlock('empty', {title: '还没有归档的素材', detail: '新拍的先放进整理台，归档好了就能在这里找', label: '去整理台'});
    if (draft.query && data.hits.length) draft.recent = [draft.query, ...draft.recent.filter(q => q !== draft.query)].slice(0, 3);
    $('.lib-recent').innerHTML = draft.recent.length ? '<span>最近找过</span>' + draft.recent.map((q, i) =>
      `<button type="button" data-recent="${i}">${esc(q)}</button>`).join('') : '';
    if (!append && !silent) thumbs.clear();
    wall.innerHTML = data.hits.map((item, idx) => card(item, idx, draft.query)).join('');
    wall.querySelectorAll('[data-asset]').forEach((el, i) => paintThumb(el, data.hits[i]));
    if (silent && modal && data.selected) {
      syncPressed();
    } else {
      select(append ? data.selected : null, null, false);
    }
    loadThumbs(result.hits);
  }

  function showPicks(result) {
    if (!Array.isArray(result?.segments) || result.segments.some(s => !s?.assetId || typeof s.reason !== 'string' ||
        (s.需补看 ? s.startMs !== null || s.endMs !== null : !(s.endMs > s.startMs && s.startMs >= 0)))) throw Error();
    data.segments = result.segments;
    fineActive = true;
    const review = result.reviewCount && ctx.library.requestReview ?
      '<button type="button" class="btn" data-review>先看一遍</button>' : '';
    const note = result.reviewCount ? `<p class="lib-warning">有 ${Number(result.reviewCount)} 段要先看一遍，用 Codex 额度</p>${review}` : '';
    picks.innerHTML = note + (data.segments.length ? data.segments.map((s, i) =>
      `<button type="button" data-pick="${i}" aria-pressed="false"><strong class="ty-row-title">${esc(s.title)} · ${range(s)}</strong>
      <span class="ty-note">${esc(s.reason)}</span></button>`).join('') : '<p>这几个里没有合适的一段，换个说法再试试</p>');
    emit();
  }

  async function read(op, args, paint, {silent = false, append = false} = {}) {
    if (!silent && !append) pending?.abort();
    const controller = new AbortController();
    if (!silent) pending = controller;
    const request = AbortSignal.any([signal, controller.signal]);
    if (request.aborted) return;
    if (append) {
      moreLoading = true;
      moreFailed = false;
      renderMore();
    } else if (!silent) {
      feedback.replaceChildren();
    }
    const start = performance.now();
    const loading = () => {
      if (silent || append) return;
      feedback.innerHTML = stateBlock('loading', {seconds: Math.floor((performance.now() - start) / 1000), stoppable: true});
    };
    const delay = silent || append ? null : setTimeout(loading, 300);
    const interval = silent || append ? null : setInterval(() => { if (performance.now() - start >= 4000) loading(); }, 1000);
    function stop() { if (delay) clearTimeout(delay); if (interval) clearInterval(interval); }
    request.addEventListener('abort', stop, {once: true});
    try {
      const {data: result} = await run(op, args, {signal: request});
      if (request.aborted) return;
      if (!silent && !append) feedback.replaceChildren();
      paint(result);
      lastSuccess = new Date().toLocaleTimeString('zh-CN', {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
    } catch (error) {
      if (request.aborted || silent) return;
      if (append) {
        moreLoading = false;
        moreFailed = true;
        renderMore();
        return;
      }
      if (error.state === 'expired') {
        ctx.onFailure?.(error);
        return;
      }
      const state = ['denied', 'offline'].includes(error.state) ? error.state : 'error';
      const options = {lastSuccess};
      if (state === 'denied') Object.assign(options, {title: '素材库所在的文件夹不让读', detail: '请在系统设置里允许制作台访问文件和文件夹'});
      if (state === 'error' && op === 'assets.segments') options.title = '细找没做成，搜出来的素材照样能看';
      feedback.innerHTML = stateBlock(state, options);
      const retry = feedback.querySelector('[data-state-action=retry]');
      if (retry) retry.onclick = () => read(op, args, paint);
    } finally {
      stop();
      request.removeEventListener('abort', stop);
      if (pending === controller) pending = null;
    }
  }

  function refresh(opts = false) {
    const append = typeof opts === 'boolean' ? opts : Boolean(opts?.append);
    const silent = typeof opts === 'object' && Boolean(opts?.silent);
    if (append && (!cursor || moreLoading)) return;
    clearTimeout(timer);
    timer = null;
    draft.query = search.value.trim();
    draft.projectId = project.value;
    if (!append && !silent) {
      moreLoading = false;
      moreFailed = false;
      hasScrolled = false;
    }
    return read('assets.list', {
      query: draft.query, projectId: draft.projectId || undefined, filters: draft.filters,
      limit: 50, cursor: append ? cursor : undefined,
    }, result => list(result, append, silent), {silent, append});
  }

  function refine() {
    clearTimeout(timer);
    draft.fine = fine.value;
    const direct = draft.projectId && !draft.query && !hasFilters(draft.filters);
    const args = {query: fine.value, projectId: draft.projectId || undefined, filters: draft.filters};
    if (!direct) args.assetVersions = data.hits.slice(0, 50).map(ref);
    return read('assets.segments', args, showPicks);
  }

  function inspect(item, segment = null) {
    const match = data.hits.find(h => same(h, item));
    if (match) return select(match, segment, true);
    return read('assets.show', ref(item), result => {
      const asset = result.asset;
      if (asset) detailCache.set(JSON.stringify(ref(asset)), asset);
      select(asset, segment, true);
      loadThumbs([asset]);
    });
  }

  function toggleFilter(button) {
    const next = {...draft.filters};
    if (Array.isArray(next.tags)) next.tags = [...next.tags];
    const d = button.dataset;
    if (d.want === 'all') {
      draft.filters = {};
      refresh();
      return;
    }
    if (d.want === 'inWork' || d.want === 'starred' || d.want === 'unused') {
      if (next[d.want]) delete next[d.want];
      else next[d.want] = true;
    } else if ('wantTag' in d) {
      const tag = d.wantTag;
      const listNow = Array.isArray(next.tags) ? next.tags : [];
      if (listNow.includes(tag)) {
        const rest = listNow.filter(t => t !== tag);
        if (rest.length) next.tags = rest;
        else delete next.tags;
      } else {
        next.tags = [...listNow, tag];
      }
    } else if ('wantOrient' in d) {
      if (next.orientation === d.wantOrient) delete next.orientation;
      else next.orientation = d.wantOrient;
    }
    draft.filters = next;
    refresh();
  }

  // Slots share this object via H01. library-segments overrides refine/clearFine,
  // library-topics reads topicId and topicBoxHost.
  ctx.library = {
    data,
    refresh,
    refine,
    showPicks,
    select,
    inspect,
    requestReview: requestLook,
    topicId: draft.topicId ?? null,
    topicBoxHost,
    clearFine: null,
    setFineActive(active) { fineActive = Boolean(active); },
    filter(filters) { draft.filters = filters; return refresh(); },
    reviewed() { return fineActive ? ctx.library.refine() : refresh(); },
  };
  $('.lib-findbar').onsubmit = e => { e.preventDefault(); refresh(); };
  fineForm.onsubmit = async e => {
    e.preventDefault();
    if (timer || pending || search.value.trim() !== draft.query) {
      await refresh();
      if (feedback.childElementCount) return;
    }
    if (!signal.aborted) ctx.library.refine();
  };
  search.oninput = e => {
    pending?.abort();
    feedback.replaceChildren();
    more.hidden = true;
    draft.query = search.value;
    clearTimeout(timer);
    if (!e.isComposing) timer = setTimeout(() => refresh(), 350);
  };
  fine.oninput = () => { draft.fine = fine.value; };
  project.onchange = () => refresh();
  async function loadTextEntry() {
    if (!canSendText || !hasLinkOp) return;
    try {
      const {data: res} = await run('trip_text.link', {}, {signal});
      if (signal.aborted || !res?.state || res.state === 'unsupported') return;
      const acts = $('.lib-head-acts');
      if (!acts || acts.querySelector('[data-ftr-entry]')) return;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn ty-body lib-add';
      btn.dataset.ftrEntry = '';
      btn.dataset.designId = 'library-ftr-entry';
      btn.innerHTML = `${SEND_SVG}<span>传到策划台</span>`;
      btn.onclick = () => ctx.go('library', {tab: 'text'});
      acts.prepend(btn);
    } catch {
      // Never block or fail the Library page when checking text-send link state.
    }
  }

  $('[data-add]').onclick = () => ctx.go('inbox');
  const maybeLoadMore = () => {
    if (!hasScrolled || !cursor || moreLoading || moreFailed || pending || more.hidden) return;
    const rect = more.getBoundingClientRect();
    if (rect.top <= window.innerHeight + 120) refresh(true);
  };
  window.addEventListener('scroll', () => {
    if (window.scrollY > 0) {
      hasScrolled = true;
      maybeLoadMore();
    }
  }, {passive: true, signal});
  window.addEventListener('wheel', e => {
    if (e.deltaY > 0) {
      hasScrolled = true;
      maybeLoadMore();
    }
  }, {passive: true, signal});
  if (typeof IntersectionObserver !== 'undefined') {
    moreObserver = new IntersectionObserver(entries => {
      if (entries.some(e => e.isIntersecting)) maybeLoadMore();
    }, {rootMargin: '0px 0px 120px 0px'});
    moreObserver.observe(more);
  }
  root.addEventListener('click', e => {
    const button = e.target.closest('button');
    if (!button || button.closest('[data-slot]')) return;
    const d = button.dataset;
    if ('moreRetry' in d) { refresh(true); return; }
    if ('copiesDetail' in d) { ctx.go('settings'); return; }
    if ('want' in d || 'wantTag' in d || 'wantOrient' in d) { toggleFilter(button); return; }
    if ('review' in d && ctx.library.requestReview) {
      const unseen = data.segments.filter(s => s.需补看).map(ref);
      ctx.library.requestReview(unseen, ctx.library.reviewed);
      return;
    }
    if ('asset' in d) select(data.hits[d.asset], null, true);
    if ('pick' in d) { const segment = data.segments[d.pick]; inspect(segment, segment); }
    if ('recent' in d) { search.value = draft.recent[d.recent]; refresh(); }
    if (d.stateAction === 'allProjects') { project.value = ''; draft.projectId = ''; refresh(); }
    if (d.stateAction === 'clear') { search.value = ''; project.value = ''; draft.filters = {}; refresh(); }
    if (d.stateAction === 'continue') ctx.go('inbox');
    if (d.stateAction === 'settings') ctx.go('settings');
    if (d.stateAction === 'stop') { pending?.abort(); pending = null; feedback.replaceChildren(); }
  }, {signal});

  refresh();
  loadSecondCopy();
  loadTextEntry();
  const initialClipTarget = parseClipLinkTarget(ctx);
  stripClipFromUrl();
  if (initialClipTarget) openClipLink(initialClipTarget);
  return {
    data,
    dispose() {
      clearTimeout(timer);
      stopLookJob?.();
      stopLookJob = null;
      moreObserver?.disconnect();
      moreObserver = null;
      pending?.abort();
      detailPending?.abort();
      wherePending?.abort();
      closeClipLinkModal();
      modal?.dispose();
      modal = null;
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== styles);
    },
  };
}

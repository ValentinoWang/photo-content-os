// F32: Sorting desk inner page 2 ("看一眼就入库").
import {mountSayline} from '/ui/sayline.js';
import {ensureStyles as ensureHeadStyles} from '/ui/workframe.js';
import {
  PREVIEW_FAILED_TEXT,
  formatAppliedFieldValue,
  formatIsoDate,
  isAbortedError,
  validateDateInput,
  validateSeqInput,
  validateTimeInput,
} from '/ui/naming-fields.js';

const ICONS = {
  check: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>',
  spark: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M9.94 15.5A2 2 0 0 0 8.5 14.06l-6.14-1.58a.5.5 0 0 1 0-.96L8.5 9.94A2 2 0 0 0 9.94 8.5l1.58-6.14a.5.5 0 0 1 .96 0l1.58 6.14a2 2 0 0 0 1.44 1.44l6.14 1.58a.5.5 0 0 1 0 .96l-6.14 1.58a2 2 0 0 0-1.44 1.44l-1.58 6.14a.5.5 0 0 1-.96 0z"/><path d="M20 3v4M22 5h-4M4 17v2M5 18H3"/></svg>',
  star: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m12 2.8 2.85 5.77 6.37.93-4.61 4.49 1.09 6.34L12 17.34l-5.7 2.99 1.09-6.34L2.78 9.5l6.37-.93z"/></svg>',
  fire: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.07-2.14-.22-4.05 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.15.43-2.29 1-3a2.5 2.5 0 0 0 2.5 2.5z"/></svg>',
  inbox: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.5 5.1 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.5-6.9A2 2 0 0 0 16.8 4H7.2a2 2 0 0 0-1.7 1.1z"/></svg>',
  search: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>',
  lock: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><rect width="18" height="11" x="3" y="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>',
  pulse: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M22 12h-4l-3 9L9 3l-3 9H2"/></svg>',
};

const NAMING_RULES = [
  '写成「日期_地点_事件_画面_序号」，修过的最后加「已修」。没有日期，就从地点写起',
  '待防抖、太暗这些会变的，记在标签里，名字不跟着变',
  '同名的接着编号。连拍共用一个名字，写成 G01-01、G01-02。实况照片和它的小视频同名',
];

const DEFAULT_SCENE_PREVIEW = 4;

const STYLES = `
.inbox-put{display:grid;gap:14px;width:100%;min-width:0;color:var(--ink);font-family:var(--f-ui);overflow-wrap:anywhere}
.inbox-put [hidden]{display:none!important}
.inbox-put>:empty{display:none}
.inbox-put .dock-slot{display:contents}
.inbox-put :is(h1,h2,h3,p,ul,li){margin:0}
.inbox-put ul{list-style:none;padding:0}
.inbox-put button,.inbox-put select,.inbox-put input{font-family:inherit}
.inbox-put button{color:inherit;background:none;border:0;padding:0;cursor:pointer}
.inbox-put button:disabled{cursor:not-allowed}
.inbox-put :focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.inbox-put .ic{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;flex:none}
.inbox-put .nb{white-space:nowrap}
.inbox-put .pp,.inbox-put .ty-note{color:var(--ink-3)}
.inbox-put .btn{
  display:inline-flex;align-items:center;justify-content:center;gap:6px;
  min-height:36px;padding:7px 14px;border-radius:var(--r-md);
  border:1px solid var(--rule-2);background:var(--panel);color:var(--ink-2);
  font-weight:var(--ty-body-weight);
  box-shadow:var(--shadow-btn);white-space:nowrap;line-height:1;
  transition:border-color .15s,background-color .15s,color .15s,transform .1s;
}
.inbox-put .btn:active{transform:scale(.97)}
.inbox-put .btn.pri{
  border-color:var(--ac-soft);background:var(--ac-soft);color:var(--on-ac);
  font-weight:var(--ty-row-title-weight);
}
.inbox-put .btn.bare{
  border-color:transparent;background:none;box-shadow:none;
  color:var(--ac-soft);padding:6px 8px;min-height:32px;
}
.inbox-put .btn.sm{min-height:32px;padding:5px 10px}
.inbox-put .btn:disabled,.inbox-put .btn.pri:disabled{
  opacity:1;background:var(--panel-2);border-color:var(--rule);color:var(--ink-3);
  box-shadow:none;transform:none;
}
@media (hover:hover){
  .inbox-put .btn:not(:disabled):hover{border-color:var(--ac-2);background:var(--panel-2);color:var(--ink)}
  .inbox-put .btn.pri:not(:disabled):hover{border-color:var(--ac-hover);background:var(--ac-hover);color:var(--on-ac)}
  .inbox-put .btn.bare:not(:disabled):hover{border-color:transparent;background:var(--raise);color:var(--ac-soft)}
}

/* Header & lane switcher */
.inbox-put .wf-head{margin:0 0 6px}

/* Offline & page status banners */
.inbox-put .ip-banner{
  display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;
  padding:10px 14px;border-radius:12px;background:var(--warn-bg);color:var(--ink-2);
  border:1px solid var(--warn-line);
}
.inbox-put .ip-banner.is-ok{background:var(--ok-bg);border-color:var(--ok-line);color:var(--ok-ink)}
.inbox-put .ip-banner.is-err{background:var(--warn-bg);border-color:var(--warn-line);color:var(--warn-ink)}

/* Said-only summary strip */
.inbox-put .told27{padding:16px 18px;border-radius:20px;background:var(--panel);box-shadow:var(--shadow-card)}
.inbox-put .told27>header{display:grid;gap:2px}
.inbox-put .told27>header [data-typo-role=heading]{color:var(--ink)}
.inbox-put .told27 ul{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-top:12px}
.inbox-put .told27 li{
  display:flex;align-items:center;gap:12px;min-width:0;
  padding:8px 10px 8px 8px;border-radius:12px;background:var(--panel-2);
}
.inbox-put .told27 .tx{display:grid;min-width:0}
.inbox-put .told27 .tx>.ty-row-title{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.inbox-put .stk{display:flex;flex:0 0 auto;padding-left:12px}
.inbox-put .stk>span{
  position:relative;display:grid;place-items:center;width:36px;height:36px;
  margin-left:-12px;border:2px solid var(--panel);border-radius:8px;overflow:hidden;background:var(--raise);
}
.inbox-put .stk img{width:100%;height:100%;object-fit:cover;display:block}
.inbox-put .stk .img-err{font-size:var(--ty-label-size);color:var(--ink-3);line-height:1}

/* Albums grid */
.inbox-put .albums{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:16px;align-items:start}
.inbox-put .album{
  display:flex;flex-direction:column;min-width:0;border-radius:20px;
  background:var(--panel);box-shadow:var(--shadow-card);overflow:hidden;
}
.inbox-put .album.off .cvi,.inbox-put .album.off .ab{opacity:.42}
.inbox-put .acv{position:relative;height:clamp(180px,22vh,240px);background:var(--raise)}
.inbox-put .acv .cvi{position:absolute;inset:0;display:grid;place-items:center;overflow:hidden;background:var(--raise)}
.inbox-put .acv .cvi img{width:100%;height:100%;object-fit:cover;display:block}
.inbox-put .acv .cvi.is-broken{background:var(--raise)}
.inbox-put .acv .cvi .img-err{color:var(--ink-3);padding:8px 12px;text-align:center}
.inbox-put .acv .on{
  position:absolute;left:0;right:0;bottom:0;display:grid;gap:2px;
  padding:40px 18px 14px;background:linear-gradient(transparent,var(--media-scrim) 58%);
  pointer-events:none;
}
.inbox-put .acv .on>*,.inbox-put .acv .on b{color:var(--media-ink)}
.inbox-put .acv .cvi.is-broken+.on{
  background:linear-gradient(transparent,var(--media-scrim) 88%);
}
.inbox-put .ack{
  position:absolute;left:12px;top:12px;z-index:2;
  display:inline-flex;align-items:center;gap:6px;min-height:32px;
  padding:4px 12px 4px 10px;border-radius:var(--r-pill);
  background:var(--media-scrim);color:var(--media-ink);cursor:pointer;
}
.inbox-put .ack input{width:16px;height:16px;margin:0;accent-color:var(--hi)}
.inbox-put .amk{
  position:absolute;left:12px;top:12px;z-index:2;
  display:none;align-items:center;min-height:32px;
  padding:4px 12px;border-radius:var(--r-pill);
  background:var(--media-scrim);color:var(--media-ink);
}
.inbox-put .amiss{
  display:none;align-items:center;justify-content:space-between;gap:12px;
  margin:0;padding:10px 12px 10px 18px;
  background:var(--warn-bg);color:var(--warn-ink);
}
.inbox-put .amiss .btn{flex:none;color:var(--ink-2)}
.inbox-put .album.nottaken .ack{display:none}
.inbox-put .album.nottaken .on [data-tell=to]{display:none}
.inbox-put .album.nottaken .amk{display:inline-flex}
.inbox-put .album.nottaken .amiss{display:flex}
.inbox-put .ab{display:grid;gap:12px;padding:14px 18px 18px}
.inbox-put .arow{display:flex;align-items:center;gap:8px;min-width:0}
.inbox-put .arow .nm2{flex:1;min-width:0;color:var(--ink-2);word-break:break-all}
.inbox-put .arow .nm2 b{color:var(--ac-soft)}
.inbox-put .missing-name-hint{color:var(--warn-ink)}
.inbox-put .asep{flex:none}

/* Rules popover menu */
.inbox-put .menu{position:relative}
.inbox-put .menu summary{list-style:none;cursor:pointer}
.inbox-put .menu summary::-webkit-details-marker{display:none}
.inbox-put .rulem{margin-left:auto;flex:none}
.inbox-put .mn{
  position:absolute;right:0;top:calc(100% + 6px);z-index:20;
  display:grid;gap:2px;width:min(340px,calc(100vw - 32px));padding:14px 16px 12px;
  border-radius:14px;background:var(--panel);
  box-shadow:var(--shadow-modal),inset 0 0 0 1px var(--rule);
}
.inbox-put .menu:not([open]) .mn{display:none}
.inbox-put .rulem .mn ul{display:grid;gap:10px}
.inbox-put .rulem .mn .btn{justify-self:start;min-height:34px;margin:6px 0 0 -8px;padding:5px 8px}

/* Long video cards (outer 16, padding 12, inner thumb 4 => 16 = 4 + 12) */
.inbox-put .longs{display:grid;gap:10px}
.inbox-put .long{
  display:flex;align-items:center;gap:12px 16px;padding:12px 16px 12px 12px;
  border-radius:16px;
}
.inbox-put .long.cut,.inbox-put .long.whole,.inbox-put .long.cutting,.inbox-put .long.blocked,.inbox-put .long.state-card{
  border:1px solid var(--rule);background:var(--panel);box-shadow:var(--shadow-card);
}
.inbox-put .long .th{
  position:relative;flex:0 0 112px;width:112px;height:70px;
  display:grid;place-items:center;border-radius:4px;overflow:hidden;background:var(--raise);
}
.inbox-put .long .th img{width:100%;height:100%;object-fit:cover;display:block}
.inbox-put .long .th .img-err{color:var(--ink-3);padding:4px;text-align:center}
.inbox-put .long .tc{
  position:absolute;right:5px;bottom:5px;z-index:1;width:max-content;
  padding:1px 5px;border-radius:6px;background:var(--media-scrim);color:var(--media-ink);
}
.inbox-put .long .lt{flex:1;display:grid;justify-items:start;gap:3px;min-width:0}
.inbox-put .long.cut [data-longnote]{color:var(--ok-ink)}
.inbox-put .long .acts{display:flex;align-items:center;gap:8px;flex:0 0 auto}
.inbox-put .long .aiw{display:inline-flex;align-items:center;gap:8px;max-width:100%}
.inbox-put .long .aimk{
  flex:0 0 22px;display:grid;place-items:center;width:22px;height:22px;
  border:1px solid transparent;border-radius:7px;color:var(--ai-violet);
  background:linear-gradient(135deg,var(--ai-lilac),var(--ai-pink) 50%,var(--ai-blue)) padding-box,linear-gradient(120deg,var(--ai-violet),var(--ai-rose),var(--ai-indigo)) border-box;
}
.inbox-put .long .aimk .ic{width:13px;height:13px}
.inbox-put .long .aiw .aig{
  color:var(--ai-violet);
  background:linear-gradient(105deg,var(--ai-violet) 8%,var(--ai-rose) 48%,var(--ai-indigo) 78%,var(--ai-violet));
  -webkit-background-clip:text;background-clip:text;-webkit-text-fill-color:transparent;
}
.inbox-put .long.state-card{
  display:grid;justify-items:center;gap:6px;padding:16px;text-align:center;
}
.inbox-put .long.state-card .stc-ic{width:20px;height:20px;color:var(--ink-3)}
.inbox-put .long.state-card.is-warn .stc-ic,.inbox-put .long.state-card.is-warn .ty-row-title{color:var(--warn-ink)}
.inbox-put .long.state-card .bones{display:grid;gap:6px;width:min(320px,100%);margin:2px 0}
.inbox-put .long.state-card .bones i{display:block;height:10px;border-radius:var(--r-sm);background:var(--raise)}
.inbox-put .long.state-card .bones i.b1{width:92%}
.inbox-put .long.state-card .bones i.b2{width:70%}
.inbox-put .long.state-card .acts{justify-content:center;margin-top:4px}
.inbox-put .more-long>summary{list-style:none;display:inline-flex;align-items:center}
.inbox-put .more-long>summary::-webkit-details-marker{display:none}
.inbox-put .more-long[open]>.longs{margin-top:8px}

/* Scene grid */
.inbox-put .scn{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:16px 10px}
.inbox-put .sg{grid-column:span var(--n,5);min-width:0}
.inbox-put .sn{display:flex;align-items:baseline;gap:8px;margin-bottom:8px}
.inbox-put .cells{display:grid;grid-template-columns:repeat(var(--n,5),minmax(0,1fr));gap:10px}
.inbox-put .cells.is-expanded{grid-template-columns:repeat(5,minmax(0,1fr))}
.inbox-put .cells button{display:block;width:100%;text-align:left}
.inbox-put .cells .cv{
  position:relative;display:grid;place-items:center;width:100%;aspect-ratio:16/10;
  border-radius:8px;overflow:hidden;background:var(--raise);
}
.inbox-put .cells .cv img{width:100%;height:100%;object-fit:cover;display:block}
.inbox-put .cells .cv.is-broken{background:var(--raise)}
.inbox-put .cells .cv .img-err{color:var(--ink-3);padding:4px;text-align:center;line-height:1.25}
.inbox-put .cells .rest{
  display:grid;place-items:center;text-align:center;color:var(--ac-soft);
  border:1px solid var(--rule);background:var(--panel-2);
}
.inbox-put .cells button>.ty-body{
  margin-top:5px;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;
  overflow:hidden;word-break:break-all;color:var(--ink);
}
.inbox-put .cvtl{position:absolute;left:6px;top:6px;z-index:1;pointer-events:none}
.inbox-put .tag{
  display:inline-flex;align-items:center;gap:3px;padding:2px 8px;border-radius:var(--r-pill);
  background:var(--raise);color:var(--ink-3);white-space:nowrap;
}
.inbox-put .tag .ic{width:11px;height:11px}
.inbox-put .tag.ok{background:var(--ok-bg);color:var(--ok)}
@media (hover:hover){
  .inbox-put .cells button[data-peek]:hover .cv{outline:2px solid var(--ac-2);outline-offset:1px}
  .inbox-put .cells button.rest:hover{border-color:var(--ac-2);background:var(--ac-bg)}
}

/* Topic hint */
.inbox-put .inbox-topic-slot:empty{display:none}
.inbox-put .hint{
  display:flex;align-items:center;gap:8px;padding:7px 8px 7px 16px;
  border-radius:12px;background:var(--ac-bg);color:var(--ac-soft);
}
.inbox-put .hint .btn{margin-left:auto}

/* Commit notices inside done state */
.inbox-put .commit-notes{display:grid;gap:8px}
.inbox-put .commit-note{
  padding:10px 14px;border-radius:12px;background:var(--warn-bg);
  border:1px solid var(--warn-line);color:var(--ink-2);
}
.inbox-put .commit-note summary{cursor:pointer;color:var(--warn-ink)}
.inbox-put .commit-note ul{margin-top:6px;display:grid;gap:4px}
.inbox-put .commit-note-row{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}

/* Sticky bottom dock */
.inbox-put [data-sayline=album]{z-index:auto}
.inbox-put .dock{
  position:sticky;bottom:14px;z-index:5;
  display:flex;align-items:center;gap:8px;margin-top:6px;
  padding:10px 12px 10px 20px;border-radius:16px;
  background:var(--panel);box-shadow:var(--shadow-float),inset 0 0 0 1px var(--rule);
}
.inbox-put .dock>div{flex:1;min-width:0}
.inbox-put .dock .ty-note{margin-top:1px}
.inbox-put .dock .btn{min-height:42px}
.inbox-put .dock .btn.pri{min-height:42px;padding:9px 20px}
.inbox-put .dock .waitn{color:var(--ink-3)}

/* Tablet */
@media (max-width:1180px){
  .inbox-put .albums{grid-template-columns:minmax(0,1fr)}
  .inbox-put .told27 ul{grid-template-columns:repeat(2,minmax(0,1fr))}
}

/* Mobile (390) */
@media (max-width:760px){
  .inbox-put .wf-head{margin-bottom:2px}
  .inbox-put .acv{height:180px}
  .inbox-put .amiss{flex-wrap:wrap;padding:10px 12px 10px 16px}
  .inbox-put .ab{padding:14px 16px 16px}
  .inbox-put .scn{grid-template-columns:minmax(0,1fr)}
  .inbox-put .sg{grid-column:1/-1}
  .inbox-put .cells,.inbox-put .cells.is-expanded{grid-template-columns:repeat(3,minmax(0,1fr))}
  .inbox-put .told27 ul{grid-template-columns:minmax(0,1fr)}
  .inbox-put .arow{flex-wrap:wrap;row-gap:2px}
  .inbox-put .arow .nm2{flex:1 1 100%}
  .inbox-put .arow .rulem{margin-left:-8px}
  .inbox-put .rulem .mn{right:auto;left:0}
  .inbox-put .long{flex-wrap:wrap;padding:12px}
  .inbox-put .long .th{flex-basis:84px;width:84px;height:56px}
  .inbox-put .long .acts{flex:1 1 100%}
  .inbox-put .long .acts .btn{flex:1;min-height:44px}
  .inbox-put .btn,.inbox-put .btn.sm,.inbox-put .btn.bare{min-height:40px}
  .inbox-put .dock{
    flex-wrap:wrap;bottom:66px;gap:8px;padding:10px;border-radius:20px;
  }
  .inbox-put .dock>div{flex:1 1 100%;padding:0 4px}
  .inbox-put .dock .btn{flex:1;padding:8px 10px}
}
@media (forced-colors:active){
  .inbox-put .long .aiw .aig{background:none;color:CanvasText;-webkit-text-fill-color:currentColor}
}
`;

let sharedSheet = null;
let styleUsers = 0;

function acquireStyles() {
  if (!sharedSheet) {
    sharedSheet = new CSSStyleSheet();
    sharedSheet.replaceSync(STYLES);
  }
  if (styleUsers === 0 && !document.adoptedStyleSheets.includes(sharedSheet)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sharedSheet];
  }
  styleUsers += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    styleUsers = Math.max(0, styleUsers - 1);
    if (styleUsers === 0 && sharedSheet) {
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== sharedSheet);
    }
  };
}

function el(tag, cls = '', text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function frameUrl(raw, width) {
  if (typeof raw !== 'string' || !raw) return '';
  if (/^data:image\//.test(raw)) return raw;
  if (/[?&]w=\d+/.test(raw)) return raw.replace(/([?&]w=)\d+/, `$1${width}`);
  return `${raw}${raw.includes('?') ? '&' : '?'}w=${width}`;
}

function mountImage(box, rawUrl, width, alt = '', fallbackText = '这张读不出来') {
  const url = frameUrl(rawUrl, width);
  if (!url) {
    box.classList.add('is-broken');
    const err = el('span', 'img-err ty-label', fallbackText);
    box.append(err);
    return;
  }
  const img = new Image();
  img.alt = alt;
  img.loading = 'lazy';
  img.decoding = 'async';
  img.addEventListener('error', () => {
    box.classList.add('is-broken');
    img.replaceWith(el('span', 'img-err ty-label', fallbackText));
  }, {once: true});
  img.src = url;
  box.append(img);
}

function missingNameHint(label, count) {
  return count ? `还差${label}（${count} 张）` : '';
}

function normalizeToOptions(album) {
  const raw = Array.isArray(album?.toOptions) ? album.toOptions : [];
  return raw.map(opt => {
    if (opt && typeof opt === 'object') {
      return {id: String(opt.id ?? ''), title: String(opt.title ?? opt.id ?? ''), isObject: true};
    }
    const text = String(opt ?? '').trim();
    return {id: text, title: text, isObject: false};
  }).filter(opt => opt.title && opt.title !== '新建一件作品' && opt.title !== '只入库，不放进作品');
}

function normalizeToWork(album) {
  const raw = album?.toWork;
  if (raw == null || raw === '') return null;
  if (typeof raw === 'object') {
    const title = String(raw.title ?? '').trim();
    const id = String(raw.id ?? '').trim();
    if (!title && !id) return null;
    return {id: id || title, title: title || id, isObject: true};
  }
  const text = String(raw).trim();
  if (!text || text === '只入库，不放进作品' || text === '只归档，不放进作品') return null;
  return {id: text, title: text, isObject: false};
}

function normalizeLongVideos(album) {
  if (Array.isArray(album?.longVideos)) {
    return {list: album.longVideos.filter(Boolean), legacySingle: false};
  }
  if (album?.longVideo && typeof album.longVideo === 'object') {
    return {list: [album.longVideo], legacySingle: true};
  }
  return {list: [], legacySingle: false};
}

function sceneItemToClip(item, album) {
  return {
    assetId: item.assetId,
    version: item.version ?? 1,
    title: item.title || item.what || item.assetId,
    fileName: item.fileName || '',
    kind: ['jpg', 'jpeg', 'png', 'heic', 'webp'].includes(String(item.ext || '').toLowerCase()) ? 'photo' : 'video',
    place: item.place || album.place || '',
    event: item.event || '',
    what: item.what || item.title || '',
    scene: item.scene || '',
    tags: Array.isArray(item.tags) ? item.tags : [],
    best: Boolean(item.best),
    frame: item.frame || '',
    clipUrl: item.clipUrl || '',
    date: album.date || '',
    dayLabel: album.dayLabel || '',
    ext: item.ext || '',
    projectName: normalizeToWork(album)?.title || '只入库，不放进作品',
  };
}

function safeCount(value) {
  const n = Number(value);
  return Number.isFinite(n) && n >= 0 ? n : 0;
}

function mapTellFields(data) {
  const rawFields = Array.isArray(data?.fields) ? data.fields : [];
  const rawUnheard = Array.isArray(data?.unheard) ? data.unheard : [];
  const fields = rawFields.map(f => ({
    key: String(f.key ?? ''),
    name: String(f.label ?? f.name ?? f.key ?? ''),
    was: f.from ?? f.was ?? '',
    value: f.to ?? f.value ?? '',
    options: Array.isArray(f.options) ? f.options : undefined,
    memo: Boolean(f.memo || /memo$/i.test(String(f.key ?? ''))),
    origin: typeof f.origin === 'string' ? f.origin : undefined,
    kind: f.kind,
    count: f.count,
    show: Boolean(f.show),
  }));
  const miss = rawUnheard.map(u => {
    if (typeof u === 'string') return u;
    if (u && typeof u === 'object') return u.reason || u.text || '';
    return '';
  }).filter(Boolean);
  let note = typeof data?.note === 'string' ? data.note : '';
  if (!note && fields.length === 0 && miss.length > 0) {
    note = `${miss.join('；')}。没改任何东西`;
  }
  return {fields, miss, note};
}

function appendSampleName(container, sampleName, place) {
  const text = String(sampleName || '');
  const target = String(place || '').trim();
  if (!target || !text.includes(target)) {
    container.append(el('span', '', text));
    return;
  }
  const datePrefix = text.match(/^\d{8}_/);
  const searchFrom = datePrefix ? datePrefix[0].length : 0;
  const idx = text.indexOf(target, searchFrom);
  if (idx < 0) {
    container.append(el('span', '', text));
    return;
  }
  if (idx > 0) container.append(document.createTextNode(text.slice(0, idx)));
  const bold = el('b', 'ty-note', text.slice(idx, idx + target.length));
  bold.dataset.archive = '';
  container.append(bold);
  if (idx + target.length < text.length) {
    container.append(document.createTextNode(text.slice(idx + target.length)));
  }
}

export function mount(ctx = {}) {
  const root = ctx.root;
  if (!root) throw new TypeError('inbox-put mount requires ctx.root');
  const releaseStyles = acquireStyles();
  ensureHeadStyles();
  const signal = ctx.signal;
  const run = ctx.run;

  const openSepIds = new Set();
  const albumEditors = new Map();
  const expandedSceneKeys = new Set();
  const openExtraLongIds = new Set();
  const confirmedCutKeys = new Set();
  const longOverrides = new Map(); // key `${albumId}:${assetId}` -> {state, title?, detail?}
  const committedCuttingKeys = new Set();
  const splitDoneKeys = new Set();
  let splitPollTimer = null;

  let desk = ctx.desk || null;
  let dirtyPendingCommit = false;
  let lastCommit = ctx.lastCommit || null;
  let offline = Boolean(ctx.offline);
  let busy = false;
  let applyingTell = false;
  let pageState = 'ready'; // ready | loading | empty | error | denied
  let pageErrorMsg = '';
  let banner = null; // {tone: 'ok'|'err', text: string}
  let sayline = null;
  let activeModal = null;
  let disposed = false;

  const wrap = el('section', 'bp inbox-put');
  wrap.dataset.panel = 'put';
  wrap.dataset.of = 'put';

  const headerSlot = el('div');
  const bannerSlot = el('div');
  const saylineHost = el('div');
  const stateHost = el('div');
  const toldSlot = el('div');
  const albumsSlot = el('div', 'albums');
  const topicSlot = el('div', 'inbox-topic-slot');
  topicSlot.dataset.slot = 'topic';
  topicSlot.dataset.designId = 'inbox-topic';
  topicSlot.dataset.designComponent = 'row';
  const commitNotesSlot = el('div', 'commit-notes');
  const dockSlot = el('div', 'dock-slot');

  wrap.append(
    headerSlot,
    bannerSlot,
    saylineHost,
    stateHost,
    toldSlot,
    albumsSlot,
    topicSlot,
    commitNotesSlot,
    dockSlot,
  );
  root.replaceChildren(wrap);

  function announce(text) {
    if (!text) return;
    if (typeof ctx.onNotice === 'function') ctx.onNotice(text);
  }

  function showBanner(text, tone = 'err') {
    banner = text ? {text, tone} : null;
    paintBanner();
  }

  function syncDesk(nextDesk) {
    if (!nextDesk) return;
    desk = nextDesk;
    pageState = 'ready';
    ctx.onDesk?.(nextDesk);
  }

  function deskRef() {
    return {
      planId: desk?.planId || ctx.planId || undefined,
      scanId: desk?.scanId || ctx.scanId || undefined,
      jobId: desk?.jobId || ctx.jobId || undefined,
    };
  }

  async function refreshDesk({preserveBanner = false} = {}) {
    if (typeof run !== 'function') return desk;
    const ref = deskRef();
    const args = {};
    if (ref.planId) args.planId = ref.planId;
    if (ref.scanId) args.scanId = ref.scanId;
    if (!args.planId && !args.scanId && ref.jobId) args.jobId = ref.jobId;
    if (!args.planId && !args.scanId && !args.jobId) {
      pageState = 'empty';
      paint();
      return null;
    }
    try {
      const res = await run('footage.desk', args, {signal});
      if (disposed || signal?.aborted) return null;
      const next = res?.data || res;
      if (next && typeof next === 'object') {
        syncDesk(next);
        if (!preserveBanner) banner = null;
        paint();
        return next;
      }
      throw new Error('invalid');
    } catch (error) {
      if (disposed || signal?.aborted) return null;
      if (error?.state === 'offline') {
        offline = true;
        sayline?.setState('offline');
        paint();
        return null;
      }
      if (!desk) {
        pageState = error?.state === 'denied' ? 'denied' : 'error';
        pageErrorMsg = error?.message || '素材没读到，原来的文件没有动';
        paint();
      } else {
        showBanner('内容没刷新成功，你填的都还在');
      }
      return null;
    }
  }

  function isStaleRevision(error) {
    return error?.status === 409 || error?.code === 'stale_revision' || error?.state === 'conflict';
  }

  async function handleMutationError(error, fallbackMsg) {
    if (disposed || signal?.aborted || error?.code === 'cancelled' || error?.state === 'cancelled') return;
    if (error?.state === 'offline') {
      offline = true;
      sayline?.setState('offline');
      paint();
      return;
    }
    if (isStaleRevision(error)) {
      await refreshDesk({preserveBanner: true});
      showBanner('内容有变化，已刷新，你填的都还在');
      return;
    }
    showBanner(error?.message && !/[a-zA-Z]{4,}/.test(error.message) ? error.message : fallbackMsg);
  }

  function ensureSayline() {
    if (sayline) return;
    sayline = mountSayline(saylineHost, {
      scope: 'put',
      designId: 'inbox-say-put',
      title: '哪里不对，说一句，AI 一键改好',
      placeholder: '比如：湖边那批在东湖拍的，还有我表妹',
      buttonLabel: '一键改好',
      sticky: false,
      dockSelector: '.dock',
      onNotice: announce,
      onTell: async (text, info) => {
        if (typeof ctx.onTell === 'function') {
          return ctx.onTell(text, info);
        }
        if (typeof run !== 'function') {
          return {fields: [], miss: ['还没接上制作台'], note: '制作台重新打开后就能填'};
        }
        const res = await run('footage.tell', {
          scope: 'put',
          targetRef: String(desk?.planId || ctx.planId || ''),
          text,
        }, {signal: info.signal});
        return mapTellFields(res?.data || res);
      },
      onApply: async (changes, info) => {
        applyingTell = true;
        try {
          let out;
          if (typeof ctx.onTellApply === 'function') {
            out = await ctx.onTellApply(changes, info);
          } else {
            const payload = {
              scope: 'put',
              targetRef: String(desk?.planId || ctx.planId || ''),
              fields: changes.map(c => {
                const subKey = String(c.key || '').split(':').pop();
                return {key: c.key, to: formatAppliedFieldValue(subKey, c.value), by: c.own ? 'human' : 'ai'};
              }),
              expectedRevision: safeCount(desk?.revision),
            };
            const res = await run('footage.tell.apply', payload, {signal});
            const data = res?.data || res;
            await refreshDesk({preserveBanner: true});
            out = {
              undoToken: data?.undoToken || null,
              summary: changes.map(c => c.summary).join('；'),
            };
          }
          // sayline calls fold(true) after awaiting onApply; repaint in a macrotask once unlocked.
          setTimeout(() => {
            applyingTell = false;
            if (!disposed) paintDock();
          }, 0);
          return out;
        } catch (error) {
          applyingTell = false;
          throw error;
        }
      },
      onUndo: async (undoToken, info) => {
        if (typeof ctx.onTellUndo === 'function') {
          return ctx.onTellUndo(undoToken, info);
        }
        if (!undoToken) return;
        await run('footage.tell.undo', {undoToken}, {signal});
        await refreshDesk({preserveBanner: true});
      },
      onConflict: async () => {
        await refreshDesk({preserveBanner: true});
      },
    });
    if (offline) sayline.setState('offline');
  }

  function paintBanner() {
    bannerSlot.replaceChildren();
    if (offline) {
      const bar = el('div', 'ip-banner ty-note');
      bar.setAttribute('role', 'status');
      bar.textContent = '制作台停了。填过的都还在，重新打开就接着用。';
      bannerSlot.append(bar);
      return;
    }
    if (banner?.text) {
      const bar = el('div', `ip-banner ty-note ${banner.tone === 'ok' ? 'is-ok' : 'is-err'}`);
      bar.setAttribute('role', 'status');
      bar.textContent = banner.text;
      bannerSlot.append(bar);
    }
  }

  function paintHeader() {
    const counts = desk?.counts || {};
    const cutLabel = desk?.cutMode === 'skip' ? '不拷的' : '建议删';
    const header = el('header', 'wf-head');
    header.dataset.designId = 'inbox-title-put';
    header.dataset.designComponent = 'screen-head';

    const left = el('div');
    const crumb = el('small', 'wf-crumb ty-note');
    const back = el('button', 'ty-note');
    back.type = 'button';
    back.dataset.hub = '';
    back.textContent = '整理台';
    back.addEventListener('click', () => {
      if (typeof ctx.onHub === 'function') ctx.onHub();
      else ctx.go?.('inbox');
    });
    crumb.append(back);

    const albums = Array.isArray(desk?.albums) ? desk.albums : [];
    const allCommitted = desk?.lanes?.put === 'done' && albums.length === 0 && !dirtyPendingCommit;
    const h1 = el('h1', 'ty-page-title');
    if (allCommitted) {
      h1.textContent = '都入库了';
    } else {
      const nPut = el('span', '', String(safeCount(counts.put)));
      nPut.dataset.n = 'put';
      h1.append(nPut, ' 个看一眼就入库');
    }

    left.append(crumb, h1);

    const acts = el('div', 'wf-acts');
    const seg = el('div', 'wf-seg3 lsw');
    seg.setAttribute('role', 'group');
    seg.setAttribute('aria-label', '换一条');

    const tabs = [
      ['ask', '说几句', safeCount(counts.ask)],
      ['put', '入库', safeCount(counts.put)],
      ['cut', cutLabel, safeCount(counts.cut)],
    ];
    for (const [key, label, count] of tabs) {
      const btn = el('button', 'ty-body');
      btn.type = 'button';
      btn.dataset.lane = key;
      btn.setAttribute('aria-pressed', String(key === 'put'));
      const countSpan = el('span', '', String(count));
      countSpan.dataset.n = key;
      btn.append(`${label} `, countSpan);
      btn.addEventListener('click', () => {
        if (key === 'put') return;
        ctx.onLane?.(key);
      });
      seg.append(btn);
    }

    acts.append(seg);
    header.append(left, acts);
    headerSlot.replaceChildren(header);
  }

  function paintTold() {
    toldSlot.replaceChildren();
    const groups = Array.isArray(desk?.toldGroups) ? desk.toldGroups : [];
    const show = desk?.lanes?.ask === 'done' && groups.length > 0;
    if (!show) return;

    const total = groups.reduce((s, g) => s + safeCount(g.count), 0);
    const sec = el('section', 'told27');
    sec.dataset.designId = 'inbox-told';
    sec.dataset.designComponent = 'album';
    sec.dataset.saidonly = '';

    const hd = el('header');
    const h = el('h3', 'sec-title ty-card-title', `刚说好的 ${total} 个`);
    h.setAttribute('data-typo-role', 'heading');
    hd.append(h, el('small', 'pp ty-note', '只入库，不放进作品。名字按你说的起'));

    const ul = el('ul');
    for (const g of groups) {
      const li = el('li');
      if (g.questionNo != null) li.dataset.told = String(g.questionNo);
      const stk = el('span', 'stk');
      stk.setAttribute('aria-hidden', 'true');
      const frames = Array.isArray(g.frames) ? g.frames.slice(0, 3) : [];
      if (frames.length === 0) {
        const sp = el('span');
        mountImage(sp, '', 320, '', '');
        stk.append(sp);
      } else {
        for (const f of frames) {
          const sp = el('span');
          mountImage(sp, f, 320, '', '');
          stk.append(sp);
        }
      }
      const tx = el('span', 'tx');
      tx.append(
        el('b', 'ty-row-title', String(g.label || '已回答')),
        el('span', 'ty-note', `${g.summary ? g.summary + '，' : ''}共 ${safeCount(g.count)} 个`),
      );
      li.append(stk, tx);
      ul.append(li);
    }

    sec.append(hd, ul);
    toldSlot.append(sec);
  }

  async function mutateAlbum(albumId, patch) {
    if (offline || typeof run !== 'function') return false;
    const args = {
      ...deskRef(),
      albumId,
      expectedRevision: safeCount(desk?.revision),
      ...patch,
    };
    delete args.jobId;
    try {
      const res = await run('footage.desk.album', args, {signal});
      if (disposed || signal?.aborted) return false;
      const next = res?.data || res;
      if (next && typeof next === 'object') {
        syncDesk(next);
        banner = null;
        paint();
        return true;
      }
      return false;
    } catch (error) {
      await handleMutationError(error, '没存上，你填的内容还在');
      return false;
    }
  }

  function buildLongStateCard(stateName, album, lv, legacySingle) {
    const card = el('section', 'long state-card');
    card.dataset.designId = 'inbox-long';
    card.dataset.designComponent = 'stateblock';
    card.dataset.longState = stateName;
    const key = `${album.id}:${lv?.assetId || 'none'}`;

    const setCard = (iconKey, title, detail, buttons, isWarn = false) => {
      if (isWarn) card.classList.add('is-warn');
      if (iconKey === 'bones') {
        const bones = el('span', 'bones');
        bones.setAttribute('aria-hidden', 'true');
        bones.append(el('i', 'b1'), el('i', 'b2'));
        card.append(bones);
      } else if (iconKey && ICONS[iconKey]) {
        const ic = el('span', 'stc-ic');
        ic.innerHTML = ICONS[iconKey];
        card.append(ic);
      }
      card.append(el('b', 'ty-row-title', title));
      if (detail) card.append(el('small', 'pp ty-note', detail));
      if (buttons.length) {
        const acts = el('div', 'acts');
        for (const b of buttons) acts.append(b);
        card.append(acts);
      }
    };

    if (stateName === 'loading') {
      const stopBtn = el('button', 'btn ty-note sm', '停下');
      stopBtn.type = 'button';
      stopBtn.addEventListener('click', () => {
        longOverrides.delete(key);
        paint();
        announce('停下了，这条先整条放着');
      });
      const loadDetail = lv?.durationText
        ? `${lv.durationText}的视频，约 1 分钟看完。先别关`
        : '先别关';
      setCard('bones', 'AI 正在看懂这条', loadDetail, [stopBtn]);
    } else if (stateName === 'empty') {
      const nextBtn = el('button', 'btn ty-note sm', '接着起名');
      nextBtn.type = 'button';
      nextBtn.addEventListener('click', () => ctx.onLane?.('ask'));
      const maxDur = lv?.maxDurationText || lv?.longestDurationText;
      const emptyDetail = maxDur
        ? `这一批最长的一条 ${maxDur}，不用切`
        : '这一批没有长到要切的';
      setCard('inbox', '没有要切的长视频', emptyDetail, [nextBtn]);
    } else if (stateName === 'error') {
      const retryBtn = el('button', 'btn ty-note sm', '再试一次');
      retryBtn.type = 'button';
      retryBtn.addEventListener('click', () => {
        longOverrides.delete(key);
        paint();
      });
      const wholeBtn = el('button', 'btn bare ty-note sm', '整条归档');
      wholeBtn.type = 'button';
      wholeBtn.addEventListener('click', async () => {
        longOverrides.delete(key);
        await mutateLongMode(album, lv, 'whole', legacySingle);
      });
      setCard('search', '没看懂在哪切', '这条照样能整条归档，以后再切', [retryBtn, wholeBtn], true);
    } else if (stateName === 'denied') {
      const plugBtn = el('button', 'btn ty-note sm', '插上了');
      plugBtn.type = 'button';
      plugBtn.addEventListener('click', () => {
        longOverrides.delete(key);
        refreshDesk({preserveBanner: true});
      });
      setCard('lock', '切好的放不进外接盘', '外接盘没插。插上再切，或者先整条归档', [plugBtn]);
    } else if (stateName === 'offline') {
      const disBtn = el('button', 'btn ty-note sm', '确认切开');
      disBtn.type = 'button';
      disBtn.disabled = true;
      const hasDur = Boolean(lv?.durationText && String(lv.durationText).trim());
      const partsNum = Number(lv?.parts);
      const hasParts = Number.isFinite(partsNum) && partsNum > 0;
      if (!hasParts) {
        setCard('pulse', '切法还在，制作台重新打开就能切', '', [disBtn]);
      } else if (!hasDur) {
        setCard('pulse', `这条切成 ${safeCount(partsNum)} 段`, '切法还在，制作台重新打开就能切', [disBtn]);
      } else {
        setCard('pulse', `这条 ${lv.durationText}，切成 ${safeCount(partsNum)} 段`, '切法还在，制作台重新打开就能切', [disBtn]);
      }
    }
    return card;
  }

  async function mutateLongMode(album, lv, mode, legacySingle, {confirm = mode === 'cut'} = {}) {
    const key = `${album.id}:${lv.assetId}`;
    const patch = legacySingle
      ? {longMode: mode}
      : {longVideo: {assetId: lv.assetId, mode}};
    const prevConfirmed = confirmedCutKeys.has(key);
    if (confirm) confirmedCutKeys.add(key);
    else confirmedCutKeys.delete(key);
    const ok = await mutateAlbum(album.id, patch);
    if (!ok) {
      if (prevConfirmed) confirmedCutKeys.add(key);
      else confirmedCutKeys.delete(key);
      if (!disposed) paint();
    }
  }

  function buildLongCard(album, lv, legacySingle) {
    const key = `${album.id}:${lv.assetId}`;
    const override = longOverrides.get(key);
    if (override && ['loading', 'empty', 'error', 'denied', 'offline'].includes(override)) {
      return buildLongStateCard(override, album, lv, legacySingle);
    }
    if (offline) {
      return buildLongStateCard('offline', album, lv, legacySingle);
    }

    const isBlocked = lv.state === 'blocked' || lv.state === 'no_cuts';
    const isUnchecked = album.checked === false;
    const isSplitDone = !isBlocked && (
      override === 'done'
      || override === 'split'
      || lv.state === 'done'
      || lv.state === 'split'
      || lv.splitDone === true
      || splitDoneKeys.has(key)
    );
    const isCutting = !isBlocked && !isSplitDone && !isUnchecked && (
      override === 'cutting'
      || lv.state === 'cutting'
      || committedCuttingKeys.has(key)
    );
    const isWhole = !isBlocked && !isSplitDone && lv.mode === 'whole';
    const isConfirmedCut = !isBlocked && !isSplitDone && !isCutting && lv.mode === 'cut' && confirmedCutKeys.has(key);

    const card = el('section', 'long');
    card.dataset.designId = 'inbox-long';
    card.dataset.designComponent = 'longcut';
    card.dataset.longAsset = String(lv.assetId);

    if (isSplitDone) card.classList.add('cut');
    else if (isCutting) card.classList.add('cutting');
    else if (isBlocked) card.classList.add('blocked');
    else if (isConfirmedCut) card.classList.add('cut');
    else if (isWhole) card.classList.add('whole');
    else card.classList.add('aibox');

    const th = el('span', 'th');
    const thumbRaw = lv.frame || album.coverFrame || '';
    mountImage(th, thumbRaw, 320, lv.title || '长视频封面');
    if (lv.durationText) {
      th.append(el('span', 'tc ty-label', String(lv.durationText)));
    }

    const lt = el('div', 'lt');
    if (!isSplitDone && !isCutting && !isBlocked && !isConfirmedCut && !isWhole) {
      const aiw = el('span', 'aiw');
      const aimk = el('span', 'aimk');
      aimk.setAttribute('aria-hidden', 'true');
      aimk.innerHTML = ICONS.spark;
      aiw.append(aimk, el('span', 'ty-note aig', 'AI 一键切开'));
      lt.append(aiw);
    }

    const parts = safeCount(lv.parts);
    const titleEl = el('p', 'ty-row-title');
    titleEl.dataset.longtitle = '';
    if (isSplitDone) {
      titleEl.textContent = `${lv.title}，切好了 ${parts} 段`;
    } else if (isCutting) {
      titleEl.textContent = `${lv.title}，正在切 ${parts} 段`;
    } else if (isBlocked) {
      titleEl.textContent = `${lv.title}，先整段入库`;
    } else if (isWhole) {
      titleEl.textContent = `${lv.title}，不切了`;
    } else {
      titleEl.textContent = `${lv.title}，切成 ${parts} 段`;
    }

    const noteEl = el('p', 'ty-note');
    noteEl.dataset.longnote = '';
    if (isSplitDone) {
      noteEl.textContent = '每段都有名字、能搜到';
    } else if (isCutting) {
      noteEl.textContent = '不用等，切完每段都有名字、能搜到';
    } else if (isBlocked) {
      noteEl.textContent = lv.blockedReason || '这条先整段入库，以后也能切';
    } else if (isConfirmedCut) {
      noteEl.textContent = '说好了，点「入库」时一起切，切完每段都能搜到';
    } else if (isWhole) {
      noteEl.textContent = '整段入库，以后也能切';
    } else {
      noteEl.textContent = '一段只讲一件事，最长 2 分钟，每段都有名字、能搜到';
    }
    lt.append(titleEl, noteEl);

    const acts = el('div', 'acts');
    if (!isSplitDone && !isCutting && !isBlocked) {
      if (isConfirmedCut || isWhole) {
        const undoBtn = el('button', 'btn ty-body', '撤回');
        undoBtn.type = 'button';
        undoBtn.dataset.cutundo = '';
        undoBtn.addEventListener('click', () => {
          if (isConfirmedCut) {
            confirmedCutKeys.delete(key);
            paint();
          } else {
            mutateLongMode(album, lv, 'cut', legacySingle, {confirm: false});
          }
        });
        acts.append(undoBtn);
      } else {
        const skipBtn = el('button', 'btn bare ty-body', '不切');
        skipBtn.type = 'button';
        skipBtn.dataset.cutskip = '';
        skipBtn.addEventListener('click', () => mutateLongMode(album, lv, 'whole', legacySingle));

        const goBtn = el('button', 'btn ty-body', '确认切开');
        goBtn.type = 'button';
        goBtn.dataset.cutgo = '';
        goBtn.addEventListener('click', () => mutateLongMode(album, lv, 'cut', legacySingle));
        acts.append(skipBtn, goBtn);
      }
    }

    card.append(th, lt);
    if (acts.childNodes.length) card.append(acts);
    return card;
  }

  function buildLongSection(album) {
    const {list, legacySingle} = normalizeLongVideos(album);
    if (!list.length) return null;

    const wrapEl = el('div', 'longs');
    const primary = list.slice(0, 2);
    const extra = list.slice(2);
    for (const lv of primary) {
      wrapEl.append(buildLongCard(album, lv, legacySingle));
    }
    if (extra.length) {
      const det = el('details', 'more-long');
      if (openExtraLongIds.has(album.id)) det.open = true;
      det.addEventListener('toggle', () => {
        if (det.open) openExtraLongIds.add(album.id);
        else openExtraLongIds.delete(album.id);
      });
      const sum = el('summary', 'btn bare sm ty-note', `还有 ${extra.length} 条长视频`);
      const inner = el('div', 'longs');
      for (const lv of extra) {
        inner.append(buildLongCard(album, lv, legacySingle));
      }
      det.append(sum, inner);
      wrapEl.append(det);
    }
    return wrapEl;
  }

  function openScenePeek(item) {
    const assetId = item?.assetId;
    if (!assetId || typeof ctx.openPeek !== 'function') return;
    activeModal?.close?.();
    activeModal = ctx.openPeek({assetId}) || null;
  }

  function buildScenes(album) {
    const scenes = Array.isArray(album?.scenes) ? album.scenes : [];
    if (!scenes.length) return null;
    const ul = el('ul', 'scn');
    const allAlbumItems = scenes.flatMap(s => Array.isArray(s.items) ? s.items : []);

    for (const s of scenes) {
      const items = Array.isArray(s.items) ? s.items : [];
      const total = safeCount(s.count || items.length);
      const isExpanded = expandedSceneKeys.has(s.key);
      const shown = isExpanded ? items : items.slice(0, DEFAULT_SCENE_PREVIEW);
      const rest = Math.max(0, isExpanded ? 0 : (s.restCount != null ? safeCount(s.restCount) : total - shown.length));
      const hasRestTile = rest > 0;
      const cols = isExpanded
        ? Math.min(5, Math.max(2, shown.length))
        : Math.min(5, Math.max(2, shown.length + (hasRestTile ? 1 : 0)));

      const sg = el('li', 'sg');
      sg.style.setProperty('--n', String(cols));
      sg.dataset.k = String(s.key || s.name || '');

      const sn = el('div', 'sn');
      sn.append(el('b', 'ty-row-title', String(s.name || '未分组')));
      const sCount = el('span', 'ty-note');
      sCount.textContent = `${total} 个`;
      sn.append(sCount);

      const cells = el('ul', `cells${isExpanded ? ' is-expanded' : ''}`);
      for (const item of shown) {
        const li = el('li');
        const btn = el('button');
        btn.type = 'button';
        btn.dataset.peek = '';
        btn.setAttribute('aria-label', `放大看${item.title || item.what || item.assetId}`);
        const cv = el('span', 'cv');
        mountImage(cv, item.frame, 320, '', '这张读不出来');
        if (item.best) {
          const cvtl = el('span', 'cvtl');
          const tag = el('span', 'tag ok top ty-label');
          tag.innerHTML = ICONS.star;
          tag.append('特别好');
          cvtl.append(tag);
          cv.append(cvtl);
        }
        btn.append(cv, el('span', 'ty-body', String(item.title || item.what || item.assetId)));
        btn.addEventListener('click', () => openScenePeek(item, album, allAlbumItems));
        li.append(btn);
        cells.append(li);
      }

      if (hasRestTile) {
        const li = el('li');
        const canExpand = items.length > shown.length;
        if (canExpand) {
          const restBtn = el('button', 'cv rest ty-body');
          restBtn.type = 'button';
          const sp = el('span');
          sp.append('还有 ', el('span', 'nb', `${rest} 个`));
          restBtn.append(sp);
          restBtn.addEventListener('click', () => {
            expandedSceneKeys.add(s.key);
            paint();
          });
          li.append(restBtn);
        } else {
          const restBox = el('span', 'cv rest ty-body');
          const sp = el('span');
          sp.append('还有 ', el('span', 'nb', `${rest} 个`));
          restBox.append(sp);
          li.append(restBox);
        }
        cells.append(li);
      }

      sg.append(sn, cells);
      ul.append(sg);
    }
    return ul;
  }

  function activeNotTakenList() {
    if (desk?.lanes?.put !== 'done') return [];
    return Array.isArray(lastCommit?.notTaken) ? lastCommit.notTaken : [];
  }

  function matchesAlbumNotTaken(item, album, toWork) {
    if (!item || !album) return false;
    if (item.albumId != null && String(item.albumId) !== '') {
      return String(item.albumId) === String(album.id);
    }
    return Boolean(toWork?.title && item.title && String(item.title) === String(toWork.title));
  }

  function buildAlbumCard(album) {
    const toWork = normalizeToWork(album);
    const albumNotTaken = activeNotTakenList().filter(item => matchesAlbumNotTaken(item, album, toWork));
    const isNotTaken = albumNotTaken.length > 0;
    const card = el('section', `album${album.checked === false ? ' off' : ''}${isNotTaken ? ' nottaken' : ''}`);
    card.dataset.album = String(album.id);
    card.dataset.designId = `inbox-album-${album.id}`;
    card.dataset.designComponent = 'album';
    const toOptions = normalizeToOptions(album);

    // Cover
    const acv = el('div', 'acv');
    const cvi = el('span', 'cvi');
    mountImage(cvi, album.coverFrame, 1280, `${album.place || ''}封面`, '这张读不出来');

    const on = el('span', 'on');
    const headLine = el('span', 'ty-row-title');
    const placeBold = el('b', 'ty-row-title', String(album.place || '未写地点'));
    placeBold.dataset.tell = 'place';
    const countSpan = el('span', '', String(safeCount(album.count)));
    countSpan.dataset.n = String(album.id);
    headLine.append(
      album.dayLabel ? `${album.dayLabel}在` : '',
      placeBold,
      '拍的 ',
      countSpan,
      ' 个',
    );
    const toLine = el('span', 'ty-body', toWork ? `放进「${toWork.title}」` : '只入库，不放进作品');
    toLine.dataset.tell = 'to';
    on.append(headLine, toLine);

    const ack = el('label', 'ack ty-note');
    const ck = el('input');
    ck.type = 'checkbox';
    ck.checked = album.checked !== false;
    ck.disabled = offline;
    ck.dataset.albumck = '';
    ck.setAttribute('aria-label', `${album.dayLabel || album.place || '这本'}入库`);
    ck.addEventListener('change', () => {
      if (!album.committed) dirtyPendingCommit = true;
      mutateAlbum(album.id, {checked: ck.checked});
    });
    ack.append(ck, '入库');

    acv.append(cvi, on, ack);
    if (isNotTaken) {
      acv.append(el('span', 'amk ty-note', '入库了，没放进作品'));
    }

    // Body
    const ab = el('div', 'ab');
    const kindsParts = [
      `${safeCount(album.videoCount)} 段视频`,
      `${safeCount(album.photoCount)} 张照片`,
    ];
    let kindsText = kindsParts.join('，');
    if (safeCount(album.bestCount) > 0) {
      kindsText += `。${safeCount(album.bestCount)} 个特别好，电脑也留一份`;
    }
    const metaP = el('p', 'ty-note');
    metaP.append(kindsText);
    if (album.memo) {
      const memoSpan = el('span', '', `，${album.memo}`);
      memoSpan.dataset.tell = 'memo';
      metaP.append(memoSpan);
    }

    const arow = el('div', 'arow');
    const nm2 = el('p', 'ty-note nm2');
    nm2.append('改名后 ');
    appendSampleName(nm2, album.sampleName, album.place);
    if (album.archiveDir) {
      nm2.append('，归到 ');
      const dirSpan = el('span', '', String(album.archiveDir));
      dirSpan.dataset.archive = '';
      nm2.append(dirSpan);
    }

    const rulem = el('details', 'menu rulem');
    const ruleSum = el('summary', 'btn ty-note bare sm', '起名规则');
    const mn = el('div', 'mn');
    const rul = el('ul');
    for (const r of NAMING_RULES) {
      const li = el('li');
      li.append(el('p', 'ty-note', r));
      rul.append(li);
    }
    mn.append(rul);
    if (typeof ctx.onEditRules === 'function') {
      const editBtn = el('button', 'btn bare sm ty-note', '改规则');
      editBtn.type = 'button';
      editBtn.addEventListener('click', () => ctx.onEditRules());
      mn.append(editBtn);
    }
    rulem.append(ruleSum, mn);

    const sepOpen = openSepIds.has(album.id);
    const sepBtn = el('button', 'btn bare sm asep ty-note', sepOpen ? '收起来' : '分开改');
    sepBtn.type = 'button';
    sepBtn.dataset.sep = '';
    sepBtn.addEventListener('click', () => {
      if (openSepIds.has(album.id)) {
        openSepIds.delete(album.id);
        albumEditors.get(album.id)?.destroy();
        albumEditors.delete(album.id);
      } else {
        openSepIds.add(album.id);
        mountAlbumEditor();
      }
      host.hidden = !openSepIds.has(album.id);
      sepBtn.textContent = host.hidden ? '分开改' : '收起来';
    });

    arow.append(nm2, rulem, sepBtn);
    ab.append(metaP, arow);

    const placeMissing = missingNameHint('地点', album.missingPlaceCount);
    const eventMissing = missingNameHint('事件', album.missingEventCount);
    const missing = [placeMissing, eventMissing].filter(Boolean).join('、');
    if (missing) ab.append(el('p', 'ty-note missing-name-hint', missing));

    const host = el('div');
    host.dataset.sepbox = '';
    host.hidden = !sepOpen;
    ab.append(host);
    if (sepOpen) mountAlbumEditor();

    function mountAlbumEditor() {
      const targetRef = `${desk.planId}/${album.id}`;
      const autoDate = formatIsoDate(album.autoDate || '');
      const defaultDate = formatIsoDate(album.date || album.autoDate || '');
      const autoSeqStart = String(album.autoSeqStart || '01');
      const fields = [
        {key: 'place', name: '地点', was: album.place || '', required: true},
        {key: 'event', name: '事件', was: album.event || '', required: true,
          hint: album.eventMixed ? '这本里有几件不同的事，填了就整本改成一样' : '正式活动写全名，其他写做了什么'},
        {key: 'date', name: '拍摄日期', was: defaultDate, half: true,
          hint: autoDate ? `自动 ${autoDate}` : '例如 2026-05-15',
          validate: validateDateInput},
        {key: 'time', name: '拍摄时间', was: album.time || '', half: true, hint: '可以不填', validate: validateTimeInput},
        {key: 'seq', name: '从几号排起',
          was: album.seqStart != null && album.seqStart !== '' ? String(album.seqStart) : '',
          hint: `不填就按顺序排，这组从 ${autoSeqStart} 起`,
          validate: validateSeqInput},
        {key: 'to', name: '放进', was: toWork?.title || '', choices: toOptions.map(o => o.title),
          hint: '选已有作品，或写新作品名，留空只入库'},
        {key: 'memo', name: '记一句', was: album.memo || ''},
      ];
      let revision = desk.revision;
      const editor = mountSayline(host, {
        scope: 'put', designId: `inbox-say-put-${album.id}`, sticky: false, title: '说一句，AI 帮你拆',
        placeholder: '比如：在湖边村村口帮朋友修车坐垫，放进骑行周记',
        splitForm: {
          fields,
          preview: async (values, {signal: previewSignal} = {}) => {
            if (typeof run !== 'function' || offline) return album.sampleName || '';
            const draftFields = {
              place: String(values.place ?? '').trim(),
              event: String(values.event ?? '').trim(),
              date: formatAppliedFieldValue('date', values.date),
              time: formatAppliedFieldValue('time', values.time),
              seq: formatAppliedFieldValue('seq', values.seq),
            };
            try {
              const res = await run('footage.desk.preview', {
                ...deskRef(),
                albumId: album.id,
                fields: draftFields,
              }, {signal: previewSignal});
              const data = res?.data || res;
              if (!data?.name) return {name: PREVIEW_FAILED_TEXT, seqNotice: ''};
              return {
                name: data.name,
                seqNotice: data?.seqNotices?.[0]?.message || '',
              };
            } catch (err) {
              if (isAbortedError(err, previewSignal)) return null;
              if (err?.state === 'offline') return album.sampleName || '';
              return {name: PREVIEW_FAILED_TEXT, seqNotice: ''};
            }
          },
          action: `入库 ${album.count} 张`,
        },
        onTell: async (text, info) => {
          const res = await run('footage.tell', {scope: 'put', targetRef, text, revision, allowModel: true}, {signal: info.signal});
          const data = res?.data || res;
          const prefix = `${album.id}:`;
          return {...data, fields: data.fields.filter(f => f.key.startsWith(prefix))
            .map(f => ({...f, key: f.key.slice(prefix.length)}))};
        },
        onApply: async changes => {
          if (busy || offline) throw new Error('制作台正忙，请稍后再试');
          if (changes.length) {
            const res = await run('footage.tell.apply', {
              scope: 'put', targetRef, expectedRevision: revision,
              fields: changes.map(c => ({
                key: `${album.id}:${c.key}`,
                to: formatAppliedFieldValue(c.key, c.value),
                by: 'human',
              })),
            }, {signal});
            revision = (res?.data || res).revision;
            desk.revision = revision;
          }
          await runCommit('name', album.id);
        },
        onConflict: () => refreshDesk(),
      });
      albumEditors.set(album.id, editor);

    }

    // Long videos directly above scenes
    const longSec = buildLongSection(album);
    if (longSec) ab.append(longSec);

    // Scenes grid
    const scnSec = buildScenes(album);
    if (scnSec) ab.append(scnSec);

    card.append(acv);
    for (const item of albumNotTaken) {
      const bar = el('div', 'amiss');
      bar.append(el('span', 'ty-body', `没放进「${item.title || toWork?.title || '作品'}」：${item.why || '暂时放不进去'}`));
      const retryBtn = el('button', 'btn sm ty-note', '再放一次');
      retryBtn.type = 'button';
      retryBtn.dataset.reput = '';
      retryBtn.disabled = offline || busy;
      retryBtn.addEventListener('click', () => runTakeAgain(item));
      bar.append(retryBtn);
      card.append(bar);
    }
    card.append(ab);
    return card;
  }

  function clearAlbumEditors() {
    for (const editor of albumEditors.values()) editor.destroy();
    albumEditors.clear();
  }

  function paintAlbums() {
    clearAlbumEditors();
    albumsSlot.replaceChildren();
    const albums = Array.isArray(desk?.albums) ? desk.albums : [];
    for (const album of albums) {
      albumsSlot.append(buildAlbumCard(album));
    }
  }

  function paintTopic() {
    topicSlot.replaceChildren();
    const hint = desk?.topicHint;
    if (!hint || !hint.title) return;
    const p = el('p', 'hint ty-body');
    p.innerHTML = ICONS.fire;
    const countPart = hint.count != null ? `，${safeCount(hint.count)} 段` : '';
    p.append(el('span', 'ty-body', `能用在热榜主题「${hint.title}」${countPart}`));
    const topicId = hint.topicId != null && String(hint.topicId).trim() !== '' ? String(hint.topicId).trim() : '';
    if (topicId) {
      const btn = el('button', 'btn bare sm ty-note', '去看');
      btn.type = 'button';
      btn.dataset.topicgo = topicId;
      btn.addEventListener('click', () => {
        if (typeof ctx.onTopic === 'function') ctx.onTopic(hint);
        else ctx.go?.('library', {tab: 'topics', draft: {topicId}});
      });
      p.append(btn);
    }
    topicSlot.append(p);
  }

  function paintCommitNotes() {
    commitNotesSlot.replaceChildren();
    if (desk?.lanes?.put !== 'done') return;

    const albums = Array.isArray(desk?.albums) ? desk.albums : [];
    const notSplit = Array.isArray(lastCommit?.notSplit) ? lastCommit.notSplit : [];
    if (notSplit.length > 0) {
      const det = el('details', 'commit-note');
      det.append(el('summary', 'ty-note', `${notSplit.length} 条长视频先整段入库了`));
      const ul = el('ul');
      for (const item of notSplit) {
        ul.append(el('li', 'ty-note', item.why || '暂时没法切开，已整段入库'));
      }
      det.append(ul);
      commitNotesSlot.append(det);
    }

    const unmatchedNotTaken = activeNotTakenList().filter(
      item => !albums.some(album => matchesAlbumNotTaken(item, album, normalizeToWork(album))),
    );
    for (const item of unmatchedNotTaken) {
      const box = el('div', 'commit-note commit-note-row');
      box.append(el('span', 'ty-note', `没放进「${item.title || '作品'}」：${item.why || '暂时放不进去'}`));
      const retryBtn = el('button', 'btn sm ty-note', '再放一次');
      retryBtn.type = 'button';
      retryBtn.dataset.reput = '';
      retryBtn.disabled = offline || busy;
      retryBtn.addEventListener('click', () => runTakeAgain(item));
      box.append(retryBtn);
      commitNotesSlot.append(box);
    }
  }

  async function runCommit(mode, albumId) {
    if (busy || offline || typeof run !== 'function') return;
    busy = true;
    paintDock();
    try {
      const args = {
        ...deskRef(),
        action: 'commit',
        ...(albumId ? {albumId} : {}),
        mode,
        expectedRevision: safeCount(desk?.revision),
      };
      delete args.jobId;
      const res = await run('footage.desk.commit', args, {signal});
      if (disposed || signal?.aborted) return;
      const data = res?.data || res;
      lastCommit = {
        commitId: data?.commitId || null,
        archivedCount: safeCount(data?.archivedCount),
        notSplit: Array.isArray(data?.notSplit) ? data.notSplit : [],
        notTaken: Array.isArray(data?.notTaken) ? data.notTaken : [],
      };
      dirtyPendingCommit = false;
      // Mark active cut-mode long videos on checked albums as cutting (or done if server already split them).
      const splitDoneIds = new Set(
        (Array.isArray(data?.splitReceipts) ? data.splitReceipts : [])
          .map(sr => String(sr?.assetId || ''))
          .filter(Boolean),
      );
      const notSplitIds = new Set(
        lastCommit.notSplit.map(ns => String(ns?.assetId || '')).filter(Boolean),
      );
      for (const album of (desk?.albums || [])) {
        if (albumId ? album.id !== albumId : album.checked === false) continue;
        const {list} = normalizeLongVideos(album);
        for (const lv of list) {
          const k = `${album.id}:${lv.assetId}`;
          if (splitDoneIds.has(String(lv.assetId))) {
            committedCuttingKeys.delete(k);
            splitDoneKeys.add(k);
          } else if (notSplitIds.has(String(lv.assetId))) {
            committedCuttingKeys.delete(k);
          } else if (lv.state === 'default' && lv.mode === 'cut') {
            committedCuttingKeys.add(k);
          }
        }
      }
      if (data?.desk) syncDesk(data.desk);
      else await refreshDesk({preserveBanner: true});
      banner = null;
      announce(`${lastCommit.archivedCount} 个入库了`);
      if (albumId && desk?.albums?.length) return;
      const nextCutTodo = desk?.lanes?.cut !== 'done'
        && (safeCount(desk?.counts?.cut) > 0 || (Array.isArray(desk?.cutItems) && desk.cutItems.length > 0));
      const allDone = desk?.lanes?.ask === 'done' && desk?.lanes?.put === 'done' && desk?.lanes?.cut === 'done';
      if (allDone && typeof ctx.onHub === 'function') {
        ctx.onHub({fresh: true});
        return;
      }
      if (!nextCutTodo && desk?.lanes?.ask === 'done' && typeof ctx.onHub === 'function') {
        ctx.onHub({fresh: false});
        return;
      }
    } catch (error) {
      await handleMutationError(error, '这次没入库成，原来的文件没有动');
    } finally {
      busy = false;
      if (!disposed) paint();
    }
  }

  async function runUndo() {
    if (busy || offline || typeof run !== 'function') return;
    busy = true;
    paintDock();
    try {
      const args = {
        ...deskRef(),
        action: 'undo',
        expectedRevision: safeCount(desk?.revision),
      };
      delete args.jobId;
      if (lastCommit?.commitId) args.commitId = lastCommit.commitId;
      const res = await run('footage.desk.commit', args, {signal});
      if (disposed || signal?.aborted) return;
      const data = res?.data || res;
      committedCuttingKeys.clear();
      splitDoneKeys.clear();
      stopSplitPoll();
      lastCommit = null;
      if (data?.desk) syncDesk(data.desk);
      else await refreshDesk({preserveBanner: true});
      banner = null;
      announce('整批撤回了');
    } catch (error) {
      await handleMutationError(error, '没撤回成，已入库的都还在');
    } finally {
      busy = false;
      if (!disposed) paint();
    }
  }

  async function runTakeAgain(item) {
    if (busy || offline || typeof run !== 'function') return;
    busy = true;
    paintDock();
    paintCommitNotes();
    try {
      const args = {
        ...deskRef(),
        action: 'take',
        expectedRevision: safeCount(desk?.revision),
      };
      delete args.jobId;
      const commitId = item?.commitId || lastCommit?.commitId;
      if (commitId) args.commitId = commitId;
      const res = await run('footage.desk.commit', args, {signal});
      if (disposed || signal?.aborted) return;
      const data = res?.data || res;
      if (lastCommit) {
        lastCommit = {...lastCommit, notTaken: Array.isArray(data?.notTaken) ? data.notTaken : []};
      }
      if (data?.desk) syncDesk(data.desk);
      else await refreshDesk({preserveBanner: true});
      announce('已再放一次');
    } catch (error) {
      await handleMutationError(error, '还没放进去，素材已经安全归档');
    } finally {
      busy = false;
      if (!disposed) paint();
    }
  }

  function paintDock() {
    dockSlot.replaceChildren();
    if (!desk || pageState !== 'ready') return;

    const albums = Array.isArray(desk?.albums) ? desk.albums : [];
    const hasUnchecked = albums.some(a => a && a.checked === false);
    const done = desk?.lanes?.put === 'done' && !hasUnchecked && !dirtyPendingCommit;

    const dock = el('div', 'dock');
    dock.dataset.designId = done ? 'inbox-bar-put-done' : 'inbox-bar-put';
    dock.dataset.designComponent = 'dock';
    if (done) dock.dataset.done = '';
    else dock.dataset.todo = '';

    const textWrap = el('div');
    if (!done) {
      const checkedAlbums = albums.filter(a => a.checked !== false);
      const readyAlbums = checkedAlbums.filter(a => !a.missingPlace && !a.missingEvent);
      const checkedCount = readyAlbums.reduce((s, a) => s + safeCount(a.count), 0);
      const worksCount = new Set(readyAlbums.map(a => normalizeToWork(a)?.id).filter(Boolean)).size;
      const totalParts = readyAlbums.reduce((sum, a) => {
        const {list} = normalizeLongVideos(a);
        return sum + list
          .filter(lv => lv.state === 'default' && lv.mode === 'cut')
          .reduce((ps, lv) => ps + safeCount(lv.parts), 0);
      }, 0);

      const mainLine = el('p', 'ty-row-title');
      if (checkedAlbums.length === 0) {
        mainLine.dataset.putnone = '';
        mainLine.textContent = albums.length === 1
          ? '这本没勾，勾上才能入库'
          : albums.length === 2
          ? '两本都没勾，勾上一本才能入库'
          : `${albums.length} 本都没勾，勾上一本才能入库`;
      } else {
        mainLine.dataset.putline = '';
        mainLine.textContent = worksCount > 0
          ? `${checkedCount} 个入库，放进 ${worksCount} 件作品`
          : `${checkedCount} 个入库，只入库`;
      }

      const subLine = el('p', 'ty-note');
      const partsText = totalParts > 0 ? `长视频切成 ${totalParts} 段；` : '';
      subLine.textContent = `${partsText}不动画质，整批能撤回`;
      textWrap.append(mainLine, subLine);
      for (const [key, label] of [['missingPlace', '地点'], ['missingEvent', '事件']]) {
        const count = checkedAlbums.filter(a => a[key]).length;
        if (count) {
          const hint = el('p', 'ty-note missing-name-hint', `有 ${count} 本还差${label}，这次先不入库`);
          textWrap.append(hint);
        }
      }

      const keepBtn = el('button', 'btn ty-body', '入库，不改名');
      keepBtn.type = 'button';
      keepBtn.dataset.putin = 'keep';
      keepBtn.addEventListener('click', () => runCommit('keep'));

      const putBtn = el('button', 'btn pri ty-body', '入库');
      putBtn.type = 'button';
      putBtn.dataset.putin = 'name';
      keepBtn.disabled = putBtn.disabled = offline || busy || readyAlbums.length === 0;
      putBtn.addEventListener('click', () => runCommit('name'));

      dock.append(textWrap, keepBtn, putBtn);
    } else {
      const putDoneTotal = safeCount(desk?.counts?.putDone) || safeCount(lastCommit?.archivedCount) || safeCount(desk?.counts?.put);
      const lastBatchCount = safeCount(lastCommit?.archivedCount);
      const cutDone = desk?.lanes?.cut === 'done';
      const doneHeadline = lastBatchCount > 0 && putDoneTotal > 0 && lastBatchCount !== putDoneTotal
        ? `这一趟 ${lastBatchCount} 个，一共 ${putDoneTotal} 个入库了`
        : `${putDoneTotal} 个入库了`;

      textWrap.append(el('p', 'ty-row-title', doneHeadline));
      textWrap.append(el('p', 'ty-note', '在项目素材里能用了，整批能撤回'));

      const undoBtn = el('button', 'btn ty-body', '整批撤回');
      undoBtn.type = 'button';
      undoBtn.dataset.putundo = '';
      undoBtn.disabled = offline || busy;
      undoBtn.addEventListener('click', runUndo);

      const filesBtn = el('button', `btn ty-body${cutDone ? ' pri' : ' see'}`, '去看素材');
      filesBtn.type = 'button';
      filesBtn.dataset.go = 'files';
      filesBtn.addEventListener('click', () => ctx.go?.('files'));

      dock.append(textWrap, undoBtn, filesBtn);

      if (!cutDone) {
        const nextBtn = el('button', 'btn pri ty-body nextcut', '下一步，看建议删的');
        nextBtn.type = 'button';
        nextBtn.dataset.lane = 'cut';
        nextBtn.addEventListener('click', () => ctx.onLane?.('cut'));
        dock.append(nextBtn);
      }
    }

    dockSlot.append(dock);
    // Keep dock locked if sayline confirmation form is open (except during final apply repaint)
    const aiForm = sayline?.el?.querySelector('[data-aiform]');
    if (applyingTell) {
      for (const b of dock.querySelectorAll('button')) b.disabled = true;
    } else if (aiForm && !aiForm.hidden) {
      const countEl = sayline.el.querySelector('[data-ain]');
      const n = Number(countEl?.textContent || 0);
      dock.classList.add('sayl-locked');
      const prev = textWrap.firstElementChild;
      if (prev) prev.hidden = true;
      const wait = el('p', 'ty-note waitn', n ? `先确认上面这 ${n} 处` : '先确认上面的表单');
      wait.dataset.saylineWait = '';
      textWrap.append(wait);
      for (const b of dock.querySelectorAll('button')) b.disabled = true;
    }
  }

  function paintPageState() {
    stateHost.replaceChildren();
    if (pageState === 'ready') return;
    if (typeof ctx.stateBlock === 'function') {
      stateHost.innerHTML = ctx.stateBlock(pageState, {
        screen: 'inbox',
        title: pageErrorMsg || undefined,
      });
      const btn = stateHost.querySelector('[data-state-action]');
      if (btn) {
        btn.addEventListener('click', () => refreshDesk());
      }
      return;
    }
    const msg = pageState === 'empty'
      ? '这一批没有要直接入库的素材'
      : pageState === 'denied'
      ? '这个文件夹不让读'
      : pageErrorMsg || '素材没读到，原来的文件没有动';
    stateHost.append(el('p', 'ip-banner ty-note', msg));
  }

  function stopSplitPoll() {
    if (splitPollTimer != null) {
      clearTimeout(splitPollTimer);
      splitPollTimer = null;
    }
  }

  function hasCuttingLongVideo() {
    if (disposed || offline || !desk) return false;
    for (const album of (desk.albums || [])) {
      if (album.checked === false) continue;
      const {list} = normalizeLongVideos(album);
      for (const lv of list) {
        if (lv.state === 'done' || lv.state === 'split' || lv.splitDone === true) {
          const k = `${album.id}:${lv.assetId}`;
          committedCuttingKeys.delete(k);
          splitDoneKeys.add(k);
          continue;
        }
        if (lv.state === 'cutting') return true;
      }
    }
    return false;
  }

  function syncSplitPoll() {
    if (!hasCuttingLongVideo()) {
      stopSplitPoll();
      return;
    }
    if (splitPollTimer != null) return;
    splitPollTimer = setTimeout(async () => {
      splitPollTimer = null;
      if (disposed || offline) return;
      await refreshDesk({preserveBanner: true});
    }, 2000);
  }

  function paint() {
    if (disposed) return;
    paintHeader();
    paintBanner();
    const ready = pageState === 'ready' && Boolean(desk);
    const albums = Array.isArray(desk?.albums) ? desk.albums : [];
    const allCommitted = desk?.lanes?.put === 'done' && albums.length === 0 && !dirtyPendingCommit;
    saylineHost.hidden = !ready || allCommitted;
    toldSlot.hidden = !ready;
    albumsSlot.hidden = !ready;
    topicSlot.hidden = !ready;
    commitNotesSlot.hidden = !ready;
    dockSlot.hidden = !ready;

    paintPageState();
    if (!ready) {
      stopSplitPoll();
      return;
    }

    ensureSayline();
    paintTold();
    paintAlbums();
    paintTopic();
    paintCommitNotes();
    paintDock();
    syncSplitPoll();
  }

  if (desk) {
    paint();
  } else {
    pageState = 'loading';
    paint();
    refreshDesk();
  }

  const dispose = () => {
    if (disposed) return;
    disposed = true;
    stopSplitPoll();
    activeModal?.close?.();
    activeModal = null;
    clearAlbumEditors();
    sayline?.destroy?.();
    sayline = null;
    releaseStyles();
  };
  ctx.onDispose?.(dispose);

  return {
    dispose,
    update(nextDesk) {
      if (nextDesk) {
        syncDesk(nextDesk);
        paint();
      }
    },
    getDesk() {
      return desk;
    },
    setLongState(albumId, assetId, stateName) {
      const key = `${albumId}:${assetId}`;
      if (!stateName) longOverrides.delete(key);
      else longOverrides.set(key, stateName);
      paint();
    },
    setOffline(nextOffline) {
      offline = Boolean(nextOffline);
      sayline?.setState(offline ? 'offline' : 'idle');
      paint();
    },
    setLastCommit(commit) {
      lastCommit = commit || null;
      paint();
    },
  };
}

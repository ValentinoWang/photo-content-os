// Hot-topic strip, expanded match box, and picker modal for Library (F13b).
import {frameUrlFor} from '/ui/clipview.js';
import {formatTime, openDialog, stateBlock as defaultStateBlock} from '/ui/desk.js';

const FLAME_SVG = '<svg class="ltp-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.4-.5-2-1-3-1.1-2.1-.2-4 2-6 .5 2.5 2 4.9 4 6.5s3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.2.4-2.3 1-3a2.5 2.5 0 0 0 2.5 2.5z"/></svg>';

const BOARDS = [
  {id: 'douyin', label: '抖音'},
  {id: 'weibo', label: '微博'},
  {id: 'bilibili', label: 'B 站'},
  {id: 'zhihu', label: '知乎'},
  {id: 'baidu', label: '百度'},
  {id: 'toutiao', label: '头条'},
];

const DAY_OPTIONS = [3, 7, 30];
const BOARD_TIMEOUT_MS = 25000;
const VISIBLE_SEG_LIMIT = 4;

const STYLES = `
.ltp-wrap{margin-top:16px;color:var(--ink);font-family:var(--f-ui)}
.ltp-wrap [hidden]{display:none!important}
.ltp-wrap :is(h2,h3,p,ul,ol,li){margin:0;padding:0}
.ltp-wrap :is(ul,ol){list-style:none}
.ltp-wrap button{font-family:inherit;cursor:pointer}
.ltp-wrap button:disabled{cursor:not-allowed;opacity:.55}
.ltp-wrap :focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.ltp-ic{width:18px;height:18px;flex:none;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}

.ltp-tops{display:grid;grid-template-columns:84px minmax(0,1fr);gap:14px;align-items:center;margin-top:18px}
.ltp-toph{display:grid;justify-items:start}
.ltp-toph .sec-title{color:var(--ink);white-space:nowrap}
.ltp-wrap .ltp-exp-btn{
  min-height:28px;margin:1px 0 0 -8px;padding:3px 8px;border:1px solid transparent;border-radius:10px;
  background:none;color:var(--ac-soft);white-space:nowrap;
}
.ltp-wrap .ltp-exp-btn[aria-expanded="true"]{background:var(--ac-bg)}
.ltp-topl{display:grid;grid-template-columns:repeat(3,minmax(0,1fr)) 132px;gap:10px;min-width:0}
.ltp-topl.is-many{grid-template-columns:repeat(auto-fill,minmax(250px,1fr))}
.ltp-card{
  display:grid;grid-template-columns:62px minmax(0,1fr) auto;gap:3px 11px;align-items:center;align-content:center;
  min-width:0;min-height:68px;padding:9px 14px 9px 10px;border:0;border-radius:14px;
  background:var(--panel);color:var(--ink);box-shadow:var(--shadow-card);text-align:left;
}
.ltp-card[aria-pressed="true"]{background:var(--ac-bg);box-shadow:var(--inset-ac)}
.ltp-th{
  grid-row:1/3;display:block;width:62px;height:48px;border-radius:8px;overflow:hidden;
  background:var(--raise);flex:none;
}
.ltp-th img{display:block;width:100%;height:100%;object-fit:cover}
.ltp-th-empty{background:var(--raise)}
.ltp-tx{display:contents}
.ltp-title{grid-column:2;grid-row:1;align-self:end;min-width:0;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;color:var(--ink)}
.ltp-stat{grid-column:2/4;grid-row:2;align-self:start;display:flex;gap:10px;min-width:0;overflow:hidden;white-space:nowrap;color:var(--ink-3)}
.ltp-wrap .ltp-has{color:var(--ok-ink)}
.ltp-wrap .ltp-mind{color:var(--warn-ink)}
.ltp-wrap .ltp-left{grid-column:3;grid-row:1;align-self:end;color:var(--ink-3);white-space:nowrap}
.ltp-card.ltp-add{
  display:flex;align-items:center;justify-content:center;gap:7px;padding:9px;
  border:1.5px dashed var(--rule-2);background:none;box-shadow:none;color:var(--ac-soft);
  white-space:nowrap;
}

.ltp-strip-state{
  display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;
  min-height:68px;padding:12px 16px;border:1px solid var(--rule);border-radius:14px;
  background:var(--panel);color:var(--ink-2);
}
.ltp-strip-state.is-warn{background:var(--warn-bg);border-color:var(--warn-line);color:var(--warn-ink)}
.ltp-strip-state p{margin:0;flex:1 1 220px;min-width:0;max-width:none}
.ltp-strip-acts{display:flex;align-items:center;gap:8px;flex:none}
.ltp-strip-skel{display:flex;align-items:center;gap:10px;color:var(--ink-3)}
.ltp-strip-skel i{display:block;width:120px;height:14px;border-radius:var(--r-pill);background:var(--raise)}

.ltp-exp{
  margin-top:10px;border:1px solid var(--rule);border-radius:14px;background:var(--panel);
  overflow:hidden;box-shadow:var(--shadow-card);
}
.ltp-exp-hd{
  display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 16px;
  border-bottom:1px solid var(--rule);background:var(--panel-2);color:var(--ink-2);
}
.ltp-exp-list li{
  display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;
  padding:11px 16px;border-top:1px solid var(--rule);
}
.ltp-exp-list li:first-child{border-top:0}
.ltp-exp-tx{flex:1 1 200px;min-width:0;display:grid;gap:2px}
.ltp-exp-tx b{color:var(--ink)}
.ltp-exp-tx small{color:var(--ink-3)}
.ltp-exp-acts{display:flex;align-items:center;gap:8px;flex:none}
.ltp-del-txt{color:var(--cut)}
.ltp-exp-err{margin:0;padding:8px 16px;border-top:1px solid var(--rule);background:var(--warn-bg);color:var(--warn-ink)}
.ltp-refresh-err{margin:8px 0 0;padding:8px 12px;border-radius:var(--r-md);background:var(--warn-bg);color:var(--warn-ink)}

.ltp-box{
  margin-bottom:20px;border:0;border-radius:16px;background:var(--panel);
  color:var(--ink);overflow:hidden;box-shadow:var(--shadow-card);font-family:var(--f-ui);
}
.ltp-box [hidden]{display:none!important}
.ltp-box :is(h2,h3,p,ul,li){margin:0;padding:0;max-width:none}
.ltp-box ul{list-style:none}
.ltp-box button{font-family:inherit;cursor:pointer}
.ltp-box button:disabled{cursor:not-allowed;opacity:.55}
.ltp-box :focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.ltp-box-hd{
  display:flex;align-items:flex-start;justify-content:space-between;flex-wrap:wrap;gap:8px 14px;
  padding:16px 18px 12px;
}
.ltp-box-hd .sec-title{color:var(--ink)}
.ltp-box-sub{display:block;margin-top:3px;color:var(--ink-3)}
.ltp-box-acts{display:flex;align-items:center;gap:8px;flex:none}
.ltp-box .ltp-box-msg{margin:0 18px 10px;padding:7px 11px;border-radius:var(--r-md);background:var(--panel-2);color:var(--ink-2)}
.ltp-box .ltp-box-msg.is-warn{background:var(--warn-bg);color:var(--warn-ink)}
.ltp-box .ltp-box-msg.is-ok{background:var(--ok-bg);color:var(--ok-ink)}
.ltp-box-state{
  display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;
  padding:16px 18px;border-top:1px solid var(--rule);color:var(--ink-2);
}
.ltp-box-state.is-warn{background:var(--warn-bg);color:var(--warn-ink)}
.ltp-lines li{
  display:flex;align-items:center;gap:12px;padding:12px 18px;border-top:1px solid var(--rule);
}
.ltp-lth{
  position:relative;flex:0 0 72px;width:72px;height:46px;padding:0;border:0;
  border-radius:7px;overflow:hidden;background:var(--raise);cursor:zoom-in;
}
.ltp-lth img{display:block;width:100%;height:100%;object-fit:cover}
.ltp-ltx{flex:1;min-width:0;display:grid;gap:2px}
.ltp-ltx b{display:block;color:var(--ink)}
.ltp-ltx small{display:block;color:var(--ink-3)}
.ltp-ltx .ltp-row-msg{display:block;margin-top:2px;color:var(--warn-ink)}
.ltp-ltx .ltp-row-msg.is-ok{color:var(--ok-ink)}
.ltp-lact{flex:none;display:grid;justify-items:end;gap:4px}
:is(.ltp-box,.ltp-hot,.ltp-askd,.ltp-exp) .btn{min-height:38px;padding:7px 14px;color:var(--ink-2);box-shadow:none}
:is(.ltp-box,.ltp-hot,.ltp-askd,.ltp-exp) .btn.sm{min-height:32px;padding:5px 11px;color:var(--ink-2);box-shadow:none}
:is(.ltp-box,.ltp-hot,.ltp-askd,.ltp-exp) .btn.pri{color:var(--on-ac)}
:is(.ltp-box,.ltp-hot,.ltp-askd,.ltp-exp) .btn.bare{border:0;background:transparent;box-shadow:none;color:var(--ac-soft);padding:7px 8px}
:is(.ltp-box,.ltp-hot,.ltp-askd,.ltp-exp) .btn.bare.sm{padding:5px 8px;min-height:32px}
.ltp-addbtn{white-space:nowrap}
:is(.ltp-box,.ltp-hot,.ltp-askd,.ltp-exp) .ltp-addbtn.is-done{background:var(--ok-bg);border-color:var(--ok-line);color:var(--ok-ink)}
.ltp-box .ltp-more-row{margin:0;padding:4px 7px 8px;border-top:1px solid var(--rule)}
.ltp-box .btn.bare.ltp-more{margin:0;padding:5px 11px;min-height:32px;color:var(--ac-soft)}
.ltp-box .ltp-empty-seg{padding:16px 18px;border-top:1px solid var(--rule);color:var(--ink-3)}

.ltp-lacks{
  display:grid;grid-template-columns:auto minmax(0,1fr);gap:4px 16px;
  padding:12px 18px 14px;border-radius:0 0 16px 16px;background:var(--warn-bg);
}
.ltp-box .ltp-lack-lbl{padding-top:9px;color:var(--warn-ink);white-space:nowrap}
.ltp-lack-list li{
  display:flex;flex-wrap:wrap;align-items:center;gap:2px 12px;min-height:38px;color:var(--ink);
}
.ltp-lack-list li .ltp-lack-tx{flex:1 1 180px;min-width:0}
.ltp-lack-list li .ltp-reshoot{margin-left:auto;white-space:nowrap}
:is(.ltp-box,.ltp-hot,.ltp-askd,.ltp-exp) .ltp-reshoot[aria-pressed="true"]{background:var(--ac-bg);border-color:var(--ac-2);color:var(--ac-soft)}

.ltp-hot,.ltp-askd{
  width:min(520px,calc(100vw - 32px));max-height:calc(100vh - 32px);padding:0;border:0;
  border-radius:18px;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal);
  overscroll-behavior:contain;font-family:var(--f-ui);overflow:hidden;
}
.ltp-hot{max-width:calc(100% - 38px)}
.ltp-askd{width:min(440px,calc(100vw - 32px))}
.ltp-hot::backdrop,.ltp-askd::backdrop{background:var(--scrim)}
.ltp-hot[open],.ltp-askd[open]{display:flex;flex-direction:column}
.ltp-hot :is(h2,p,ol,li,small),.ltp-askd :is(h2,p,small){margin:0;padding:0;max-width:none}
.ltp-hot ol,.ltp-askd ol{list-style:none}
.ltp-hot button,.ltp-askd button{font-family:inherit;cursor:pointer}
.ltp-hot button:disabled,.ltp-askd button:disabled{cursor:not-allowed;opacity:.55}
.ltp-hot :focus-visible,.ltp-askd :focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.ltp-dbody{flex:1 1 auto;min-height:0;overflow-y:auto;padding:24px 26px 0}
.ltp-dsub{display:block;margin-top:4px;color:var(--ink-3)}
.ltp-hot .ltp-dnotice{margin-top:10px;padding:8px 12px;border-radius:var(--r-md);background:var(--warn-bg);color:var(--warn-ink)}
.ltp-pills{display:flex;gap:6px;overflow-x:auto;scrollbar-width:none;margin:16px 0 8px;padding:1px}
.ltp-pills::-webkit-scrollbar{display:none}
.ltp-pill{
  flex:0 0 auto;min-height:32px;padding:6px 12px;border:1px solid var(--rule);
  border-radius:var(--r-pill);background:var(--panel);color:var(--ink-3);white-space:nowrap;
}
.ltp-pill[aria-pressed="true"]{background:var(--ac-bg);border-color:var(--ac-2);color:var(--ac-soft)}
.ltp-hotl li{
  display:flex;align-items:center;gap:14px;min-height:50px;padding:0;border-top:1px solid var(--rule);
}
.ltp-hotl li:first-child{border-top:0}
.ltp-hotl li>span{flex:0 0 16px;color:var(--ink-3);text-align:center}
.ltp-hotl li>p{flex:1;min-width:0;color:var(--ink)}
.ltp-hot-wait{
  display:grid;justify-items:center;gap:8px;padding:28px 16px;text-align:center;color:var(--ink-2);
}
.ltp-hot-skel{display:grid;gap:8px;width:100%;max-width:260px}
.ltp-hot-skel i{display:block;height:14px;border-radius:var(--r-pill);background:var(--raise)}
.ltp-hotf{display:grid;gap:16px;margin:18px 0 14px}
.ltp-hotf label,.ltp-days{display:grid;gap:7px;justify-items:stretch}
.ltp-in{
  width:100%;min-width:0;min-height:38px;padding:8px 12px;border:1px solid var(--rule-2);
  border-radius:var(--r-md);background:var(--panel);color:var(--ink);font-family:inherit;
}
textarea.ltp-in{min-height:100px;resize:vertical;line-height:var(--ty-body-lh)}
.ltp-in:focus{outline:0;border-color:var(--ac);box-shadow:var(--ring-ac)}
.ltp-dayrow{display:flex;flex-wrap:wrap;gap:8px}
.ltp-dftr{
  flex:0 0 auto;position:sticky;bottom:0;display:grid;gap:8px;
  padding:16px 26px 22px;background:var(--panel);
}
:is(.ltp-hot,.ltp-askd) .ltp-save-err{margin:0;padding:8px 12px;border-radius:var(--r-md);background:var(--warn-bg);color:var(--warn-ink)}
.ltp-dacts{display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-wrap:wrap}
.ltp-dacts .ltp-back{margin-right:auto}
:is(.ltp-box,.ltp-hot,.ltp-askd,.ltp-exp) .ltp-del-btn{border-color:var(--cut-line);color:var(--cut);background:var(--panel)}
:is(.ltp-box,.ltp-hot,.ltp-askd,.ltp-exp) .ltp-del-btn:not(:disabled){background:var(--cut-bg)}

@media (hover:hover){
  .ltp-card:not([aria-pressed="true"]):hover{box-shadow:var(--shadow-hover)}
  .ltp-card.ltp-add:hover{background:var(--ac-bg);border-color:var(--ac-2)}
  .ltp-exp-btn:hover{background:var(--raise)}
  .ltp-lth:hover img{transform:scale(1.03)}
  .ltp-pill:not([aria-pressed="true"]):hover{border-color:var(--ac-2);color:var(--ink)}
  .ltp-del-btn:not(:disabled):hover{border-color:var(--cut)}
}
@media (max-width:1180px){
  .ltp-tops{grid-template-columns:minmax(0,1fr);gap:8px}
  .ltp-toph{display:flex;align-items:baseline;gap:8px}
  .ltp-topl{display:flex;overflow-x:auto;margin:0 -36px;padding:2px 36px 6px;scrollbar-width:none}
  .ltp-topl::-webkit-scrollbar{display:none}
  .ltp-card{flex:0 0 280px}
  .ltp-card.ltp-add{flex:0 0 132px}
}
@media (max-width:760px){
  .ltp-topl{margin:0 -16px;padding:2px 16px 6px}
  .ltp-card{flex-basis:284px}
  .ltp-card.ltp-add{flex-basis:132px;min-height:68px}
  .ltp-exp-btn,.ltp-addbtn,.ltp-reshoot,.ltp-pill,.ltp-hot .btn,.ltp-askd .btn,.ltp-box .btn,.ltp-exp .btn{position:relative}
  .ltp-exp-btn::after{content:"";position:absolute;inset:-9px -4px}
  .ltp-addbtn::after,.ltp-reshoot::after,.ltp-pill::after,.ltp-box .btn.sm::after,.ltp-exp .btn.sm::after,.ltp-hot .btn.sm::after,.ltp-askd .btn.sm::after{content:"";position:absolute;inset:-7px -1px}
  .ltp-hot .btn:not(.sm)::after,.ltp-askd .btn:not(.sm)::after{content:"";position:absolute;inset:-4px -1px}
  .ltp-lines li{flex-wrap:nowrap;align-items:center;gap:12px;padding:12px 18px}
  .ltp-lacks{grid-template-columns:minmax(0,1fr);gap:8px;padding:12px 18px 14px}
  .ltp-lack-lbl{padding-top:0}
}
`;

let sharedSheet = null;
let sheetUsers = 0;

function acquireStyles() {
  if (!sharedSheet) {
    sharedSheet = new CSSStyleSheet();
    sharedSheet.replaceSync(STYLES);
  }
  if (sheetUsers === 0 && !document.adoptedStyleSheets.includes(sharedSheet)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sharedSheet];
  }
  sheetUsers += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    sheetUsers = Math.max(0, sheetUsers - 1);
    if (sheetUsers === 0 && sharedSheet) {
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== sharedSheet);
    }
  };
}

const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function clock(ms) {
  const n = Number(ms);
  if (!Number.isFinite(n) || n < 0) return '';
  const totalSec = Math.floor(n / 1000);
  return `${Math.floor(totalSec / 60)}:${String(totalSec % 60).padStart(2, '0')}`;
}

function segmentRangeText(seg) {
  const hasStart = seg?.startMs != null && Number.isFinite(Number(seg.startMs));
  const hasEnd = seg?.endMs != null && Number.isFinite(Number(seg.endMs));
  if (hasStart && hasEnd && Number(seg.endMs) > Number(seg.startMs)) {
    return `，${clock(seg.startMs)} 到 ${clock(seg.endMs)}`;
  }
  return '';
}

function daysText(daysLeft) {
  const n = Number(daysLeft);
  if (!Number.isFinite(n)) return '';
  if (n < 0) return '已过期';
  if (n === 0) return '今天过期';
  return `还有 ${n} 天`;
}

function daysSubText(daysLeft) {
  const n = Number(daysLeft);
  if (!Number.isFinite(n)) return '';
  if (n < 0) return '已过期';
  if (n === 0) return '今天过期';
  return `还有 ${n} 天过期`;
}

function relativeFetchedText(fetchedAt) {
  if (!fetchedAt) return '刚从策划台取的';
  const ts = Date.parse(fetchedAt);
  if (!Number.isFinite(ts)) return '刚从策划台取的';
  const diffMin = Math.floor((Date.now() - ts) / 60000);
  if (diffMin < 1) return '刚刚从策划台取的';
  if (diffMin < 60) return `${diffMin} 分钟前从策划台取的`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr} 小时前从策划台取的`;
  const formatted = formatTime(ts, {timeZone: 'Asia/Taipei', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'});
  return `${formatted}（台北时间）从策划台取的`;
}

function boardLabel(platform) {
  return BOARDS.find(b => b.id === platform)?.label || platform || '热榜';
}

function isRadarOfflineError(error) {
  if (!error) return false;
  return error.code === 'radar_offline' || error.code === 'radar_missing'
    || error.state === 'upstream' || error.state === 'offline' || error.state === 'timeout';
}

function setThumbContent(container, rawFrame, width = 320, sig = null) {
  container.replaceChildren();
  const src = rawFrame ? frameUrlFor(rawFrame, width) : '';
  if (!src) {
    container.classList.add('ltp-th-empty');
    return;
  }
  container.classList.remove('ltp-th-empty');
  const img = document.createElement('img');
  img.src = src;
  img.alt = '';
  img.loading = 'lazy';
  const onErr = () => {
    container.classList.add('ltp-th-empty');
    img.remove();
  };
  if (sig) img.addEventListener('error', onErr, {once: true, signal: sig});
  else img.addEventListener('error', onErr, {once: true});
  container.append(img);
}

function makeEl(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

export function mount(ctx) {
  const {root, signal, run} = ctx;
  // Topic ops have their own per-topic revision; never let desk.js scopedRun leak project revision into them.
  const runTopic = (op, args = {}, options = {}) => run(op, args, {...options, revision: undefined});
  const lib = ctx.library || null;
  const stateBlock = ctx.stateBlock || defaultStateBlock;
  const releaseStyles = acquireStyles();

  const wrap = makeEl('div', 'ltp-wrap');
  root.replaceChildren(wrap);

  // Place expanded detail box inside [data-topicbox-host] when available; otherwise right under the strip.
  const externalBoxHost = lib?.topicBoxHost || null;
  const boxEl = makeEl('section', 'ltp-box');
  boxEl.hidden = true;
  if (externalBoxHost) {
    externalBoxHost.append(boxEl);
  }

  let disposed = false;
  let hasLoadedList = false;
  let listState = 'pending'; // 'pending' | 'loading' | 'ready' | 'error'
  let listError = '';
  let listRefreshError = '';
  let listLoadingTimer = null;
  let listSeq = 0;
  let activeTopics = [];
  let expiredTopics = [];
  let expiredOpen = false;
  let expiredError = '';
  let busyTopicIds = new Set();

  let selectedId = null;
  let detailState = 'idle'; // 'idle' | 'pending' | 'loading' | 'ready' | 'error'
  let detailError = '';
  let detailData = null;
  let detailBoxMsg = null; // {tone: 'ok'|'warn'|'', text}
  let detailLoadingTimer = null;
  let showAllSegs = false;
  let detailPending = null;
  let detailSeq = 0;

  let takenSegKeys = new Map(); // attemptKey -> {projectId, workTitle, receiptId, marked: boolean, error: string, okText: string, markKey: string}
  let pendingTakeKeys = new Map(); // attemptKey -> idempotency key (dropped only after footage.take succeeds)
  let busySegKeys = new Set();
  let busyReshootLines = new Set();
  let cachedWorks = null;
  let targetWork = null; // {projectId, title}
  let worksInflight = null;

  let activeHotDialog = null;
  let activeDelDialog = null;
  let initialTopicOpened = false;

  const normMs = value => {
    if (value == null || value === '') return null;
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  };

  const segKeyOf = (topicId, seg, projectId = '') => JSON.stringify([
    topicId || '',
    seg?.assetId || '',
    normMs(seg?.startMs),
    normMs(seg?.endMs),
    projectId || '',
  ]);

  const currentTargetProjectId = () => {
    if (targetWork?.projectId) return String(targetWork.projectId);
    if (ctx.draft?.takeProjectId) return String(ctx.draft.takeProjectId);
    if (ctx.projectId) return String(ctx.projectId);
    return '';
  };

  const currentTargetWorkTitle = () => {
    const pid = currentTargetProjectId();
    if (targetWork && String(targetWork.projectId) === pid && targetWork.title) {
      return targetWork.title;
    }
    if (Array.isArray(cachedWorks) && pid) {
      const found = cachedWorks.find(w => String(w.projectId) === pid);
      if (found?.title) return String(found.title).trim();
    }
    return '';
  };

  const isTakenInServer = (takes, seg, projectId) => {
    if (!Array.isArray(takes) || !projectId || !seg?.assetId) return false;
    const wantAsset = String(seg.assetId);
    const wantStart = normMs(seg.startMs);
    const wantEnd = normMs(seg.endMs);
    const wantPid = String(projectId);
    return takes.some(t =>
      t
      && String(t.assetId || '') === wantAsset
      && normMs(t.startMs) === wantStart
      && normMs(t.endMs) === wantEnd
      && String(t.projectId || '') === wantPid
    );
  };

  const takenSuccessMsg = workTitle => workTitle
    ? `加进「${workTitle}」了，归档里的原片不动`
    : '加进去了，归档里的原片不动';

  const takenRowMsg = workTitle => workTitle
    ? `已加进「${workTitle}」`
    : '已加进去，归档里的原片不动';

  const clearListTimer = () => {
    if (listLoadingTimer != null) {
      clearTimeout(listLoadingTimer);
      listLoadingTimer = null;
    }
  };

  const clearDetailTimer = () => {
    if (detailLoadingTimer != null) {
      clearTimeout(detailLoadingTimer);
      detailLoadingTimer = null;
    }
  };

  function getCardIndex(topicId) {
    const idx = activeTopics.findIndex(t => t.topicId === topicId);
    return idx >= 0 ? idx : 0;
  }

  function syncCardPressed() {
    wrap.querySelectorAll('.ltp-card[data-topic-id]').forEach(btn => {
      btn.setAttribute('aria-pressed', btn.dataset.topicId === selectedId ? 'true' : 'false');
    });
  }

  function renderStrip() {
    wrap.replaceChildren();
    const section = makeEl('section', 'ltp-tops');
    section.dataset.designId = 'library-topics';
    section.dataset.designComponent = 'topiccard';
    section.setAttribute('aria-label', '热榜主题');

    const head = makeEl('div', 'ltp-toph');
    const title = makeEl('h2', 'sec-title ty-card-title', '热榜主题');
    head.append(title);

    if (listState === 'ready' && expiredTopics.length > 0) {
      const expBtn = makeEl('button', 'ltp-exp-btn ty-note', `过期的 ${expiredTopics.length} 个`);
      expBtn.type = 'button';
      expBtn.dataset.ltpExpiredToggle = '';
      expBtn.setAttribute('aria-expanded', expiredOpen ? 'true' : 'false');
      expBtn.addEventListener('click', () => {
        expiredOpen = !expiredOpen;
        renderStrip();
      });
      head.append(expBtn);
    }
    section.append(head);

    if (listState === 'pending') {
      const stripState = makeEl('div', 'ltp-strip-state');
      stripState.dataset.ltpState = 'pending';
      stripState.setAttribute('aria-hidden', 'true');
      section.append(stripState);
    } else if (listState === 'loading') {
      const stripState = makeEl('div', 'ltp-strip-state');
      stripState.dataset.ltpState = 'loading';
      const skel = makeEl('div', 'ltp-strip-skel');
      const bar = makeEl('i');
      bar.setAttribute('aria-hidden', 'true');
      skel.append(bar, makeEl('span', 'ty-note', '正在读热榜主题'));
      stripState.append(skel);
      section.append(stripState);
    } else if (listState === 'error') {
      const stripState = makeEl('div', 'ltp-strip-state is-warn');
      stripState.dataset.ltpState = 'error';
      stripState.append(makeEl('p', 'ty-body', listError || '热榜主题没读到'));
      const acts = makeEl('div', 'ltp-strip-acts');
      const retry = makeEl('button', 'btn ty-note sm', '再试一次');
      retry.type = 'button';
      retry.dataset.ltpRetryList = '';
      retry.addEventListener('click', () => loadList());
      const addBtn = makeEl('button', 'btn ty-note sm', '挑一个热榜');
      addBtn.type = 'button';
      addBtn.dataset.ltpHotOpen = '';
      addBtn.addEventListener('click', e => openHotDialog(e.currentTarget));
      acts.append(retry, addBtn);
      stripState.append(acts);
      section.append(stripState);
    } else if (activeTopics.length === 0 && expiredTopics.length === 0) {
      const stripState = makeEl('div', 'ltp-strip-state');
      stripState.dataset.ltpState = 'empty';
      stripState.append(makeEl('p', 'ty-body', '还没有主题。从热榜挑一个，看看手上有哪些素材能用'));
      const acts = makeEl('div', 'ltp-strip-acts');
      const addBtn = makeEl('button', 'btn ty-note sm', '挑一个热榜');
      addBtn.type = 'button';
      addBtn.dataset.ltpHotOpen = '';
      addBtn.addEventListener('click', e => openHotDialog(e.currentTarget));
      acts.append(addBtn);
      stripState.append(acts);
      section.append(stripState);
    } else {
      const list = makeEl('div', `ltp-topl${activeTopics.length > 3 ? ' is-many' : ''}`);
      for (const topic of activeTopics) {
        const card = makeEl('button', 'ltp-card');
        card.type = 'button';
        card.dataset.topicId = topic.topicId;
        card.setAttribute('aria-pressed', topic.topicId === selectedId ? 'true' : 'false');

        const th = makeEl('span', 'ltp-th');
        setThumbContent(th, topic.frame, 320, signal);

        const tx = makeEl('span', 'ltp-tx');
        tx.append(makeEl('span', 'ty-row-title ltp-title', topic.title));
        const stat = makeEl('span', 'ty-note ltp-stat');
        stat.append(makeEl('span', 'ltp-has', `能用 ${Number(topic.usable) || 0} 段`));
        const missingCount = Number(topic.missing) || 0;
        if (missingCount > 0) {
          stat.append(makeEl('span', 'ltp-mind', `还缺 ${missingCount} 个镜头`));
        }
        tx.append(stat);

        const left = makeEl('span', 'ty-label ltp-left', daysText(topic.daysLeft));
        card.append(th, tx, left);
        card.addEventListener('click', () => {
          if (selectedId === topic.topicId && !boxEl.hidden) {
            closeBox();
          } else {
            openTopic(topic.topicId);
          }
        });
        list.append(card);
      }

      const addCard = makeEl('button', 'ltp-card ltp-add');
      addCard.type = 'button';
      addCard.dataset.ltpHotOpen = '';
      addCard.innerHTML = `${FLAME_SVG}<span class="ty-body">挑一个热榜</span>`;
      addCard.addEventListener('click', e => openHotDialog(e.currentTarget));
      list.append(addCard);
      section.append(list);
    }

    wrap.append(section);

    if (listState === 'ready' && listRefreshError) {
      const rErr = makeEl('p', 'ltp-refresh-err ty-note', listRefreshError);
      rErr.setAttribute('role', 'alert');
      wrap.append(rErr);
    }

    if (listState === 'ready' && expiredOpen && expiredTopics.length > 0) {
      wrap.append(buildExpiredPanel());
    }

    if (!externalBoxHost && !boxEl.hidden) {
      wrap.append(boxEl);
    }
  }

  function buildExpiredPanel() {
    const panel = makeEl('section', 'ltp-exp');
    panel.dataset.ltpExpiredPanel = '';
    const hd = makeEl('div', 'ltp-exp-hd');
    hd.append(makeEl('span', 'ty-note', `过期的 ${expiredTopics.length} 个主题，点开能延长、能删，素材不受影响`));
    panel.append(hd);

    const ul = makeEl('ul', 'ltp-exp-list');
    for (const topic of expiredTopics) {
      const li = makeEl('li');
      li.dataset.ltpExpiredId = topic.topicId;
      const tx = makeEl('div', 'ltp-exp-tx');
      tx.append(makeEl('b', 'ty-row-title', topic.title));
      const meta = [topic.label || '自己写的', '已过期', `能用 ${Number(topic.usable) || 0} 段`].join('，');
      tx.append(makeEl('small', 'ty-note', meta));

      const acts = makeEl('div', 'ltp-exp-acts');
      const openBtn = makeEl('button', 'btn bare ty-note sm', '查看');
      openBtn.type = 'button';
      openBtn.addEventListener('click', () => openTopic(topic.topicId));

      const busy = busyTopicIds.has(topic.topicId);
      const extBtn = makeEl('button', 'btn ty-note sm', '延长 3 天');
      extBtn.type = 'button';
      extBtn.dataset.ltpExtendExpired = topic.topicId;
      extBtn.disabled = busy;
      extBtn.addEventListener('click', () => extendTopic(topic.topicId, 3, {fromExpired: true}));

      const delBtn = makeEl('button', 'btn ty-note sm ltp-del-btn', '删掉');
      delBtn.type = 'button';
      delBtn.dataset.ltpRemove = topic.topicId;
      delBtn.disabled = busy;
      delBtn.addEventListener('click', e => openDeleteDialog(topic, e.currentTarget));

      acts.append(openBtn, extBtn, delBtn);
      li.append(tx, acts);
      ul.append(li);
    }
    panel.append(ul);

    if (expiredError) {
      panel.append(makeEl('p', 'ltp-exp-err ty-note', expiredError));
    }
    return panel;
  }

  function renderBox() {
    if (!selectedId) {
      boxEl.hidden = true;
      boxEl.replaceChildren();
      return;
    }

    boxEl.hidden = false;
    boxEl.replaceChildren();
    const designIdx = getCardIndex(selectedId);
    boxEl.dataset.topicbox = selectedId;
    boxEl.dataset.designId = `library-topic-${designIdx}`;
    boxEl.dataset.designComponent = 'topicbox';

    const fallbackCard = activeTopics.find(t => t.topicId === selectedId)
      || expiredTopics.find(t => t.topicId === selectedId)
      || null;
    const titleText = detailData?.title || fallbackCard?.title || '热榜主题';

    const hd = makeEl('header', 'ltp-box-hd');
    const hdLeft = makeEl('div');
    hdLeft.append(makeEl('h2', 'sec-title ty-card-title', titleText));
    const subParts = [];
    const lbl = detailData?.label ?? fallbackCard?.label;
    const daysLeft = detailData?.daysLeft ?? fallbackCard?.daysLeft;
    if (lbl) subParts.push(lbl);
    const dSub = daysSubText(daysLeft);
    if (dSub) subParts.push(dSub);
    const subLine = subParts.length
      ? `${subParts.join('，')}。只读了存好的文字，没花钱`
      : '只读了存好的文字，没花钱';
    hdLeft.append(makeEl('small', 'ty-note ltp-box-sub', subLine));

    const hdActs = makeEl('div', 'ltp-box-acts');
    const extBtn = makeEl('button', 'btn ty-note sm', '延长 3 天');
    extBtn.type = 'button';
    extBtn.dataset.ltpExtend = selectedId;
    extBtn.disabled = busyTopicIds.has(selectedId) || detailState === 'loading';
    extBtn.addEventListener('click', () => extendTopic(selectedId, 3));

    const closeBtn = makeEl('button', 'btn bare ty-note sm', '收起');
    closeBtn.type = 'button';
    closeBtn.dataset.ltpShut = '';
    closeBtn.addEventListener('click', () => closeBox());

    hdActs.append(extBtn, closeBtn);
    hd.append(hdLeft, hdActs);
    boxEl.append(hd);

    if (detailBoxMsg?.text) {
      const msg = makeEl('p', `ltp-box-msg ty-note${detailBoxMsg.tone ? ` is-${detailBoxMsg.tone}` : ''}`, detailBoxMsg.text);
      msg.setAttribute('role', detailBoxMsg.tone === 'warn' ? 'alert' : 'status');
      boxEl.append(msg);
    }

    if (detailState === 'pending') {
      const st = makeEl('div', 'ltp-box-state');
      st.dataset.ltpBoxState = 'pending';
      st.setAttribute('aria-hidden', 'true');
      boxEl.append(st);
    } else if (detailState === 'loading') {
      const st = makeEl('div', 'ltp-box-state');
      st.dataset.ltpBoxState = 'loading';
      st.append(makeEl('span', 'ty-note', '正在读这个主题配到的段'));
      boxEl.append(st);
    } else if (detailState === 'error') {
      const st = makeEl('div', 'ltp-box-state is-warn');
      st.dataset.ltpBoxState = 'error';
      st.append(makeEl('span', 'ty-body', detailError || '这个主题没读到'));
      const retry = makeEl('button', 'btn ty-note sm', '再试一次');
      retry.type = 'button';
      retry.addEventListener('click', () => openTopic(selectedId, {keepShowAll: showAllSegs}));
      st.append(retry);
      boxEl.append(st);
    } else if (detailData) {
      const segments = Array.isArray(detailData.segments) ? detailData.segments : [];
      if (segments.length === 0) {
        boxEl.append(makeEl('p', 'ltp-empty-seg ty-note', '现在没有配上的段。补了新素材会自动算进来'));
      } else {
        const shown = showAllSegs ? segments : segments.slice(0, VISIBLE_SEG_LIMIT);
        const ul = makeEl('ul', 'ltp-lines');
        const targetPid = currentTargetProjectId();
        const targetTitle = currentTargetWorkTitle();
        shown.forEach((seg, idx) => {
          const sk = segKeyOf(detailData.topicId, seg, targetPid);
          const rec = takenSegKeys.get(sk);
          const alreadyInServer = isTakenInServer(detailData.takes, seg, targetPid);
          const isDone = Boolean(rec?.marked || alreadyInServer);
          const isBusy = busySegKeys.has(sk);

          const li = makeEl('li');
          li.dataset.ltpSeg = String(idx);

          const thBtn = makeEl('button', 'ltp-lth');
          thBtn.type = 'button';
          thBtn.setAttribute('aria-label', `放大看${seg.title || '这段素材'}`);
          setThumbContent(thBtn, seg.frame, 320, signal);
          thBtn.addEventListener('click', () => {
            if (lib?.inspect) lib.inspect(seg, seg);
          });

          const tx = makeEl('div', 'ltp-ltx');
          const segTitle = `${seg.title || '素材'}${segmentRangeText(seg)}`;
          tx.append(makeEl('b', 'ty-row-title', segTitle));
          if (seg.text) {
            tx.append(makeEl('small', 'ty-note', seg.text));
          }
          if (rec?.error) {
            tx.append(makeEl('small', 'ty-note ltp-row-msg', rec.error));
          } else if (rec?.marked) {
            tx.append(makeEl('small', 'ty-note ltp-row-msg is-ok', rec.okText || takenRowMsg(rec.workTitle || targetTitle)));
          } else if (alreadyInServer) {
            tx.append(makeEl('small', 'ty-note ltp-row-msg is-ok', takenRowMsg(targetTitle)));
          }

          const actWrap = makeEl('div', 'ltp-lact');
          const addBtn = makeEl('button', `btn ty-note sm ltp-addbtn${isDone ? ' is-done' : ''}`);
          addBtn.type = 'button';
          addBtn.dataset.ltpTake = String(idx);
          if (isBusy) {
            addBtn.textContent = '加进去中';
            addBtn.disabled = true;
          } else if (rec && rec.receiptId && !rec.marked) {
            addBtn.textContent = '补记一次';
            addBtn.addEventListener('click', () => retryMarkOnly(detailData.topicId, seg, sk, rec));
          } else if (isDone) {
            addBtn.textContent = '已加进去';
            addBtn.disabled = true;
          } else {
            addBtn.textContent = '加进去';
            addBtn.addEventListener('click', () => takeSegment(detailData.topicId, seg));
          }
          actWrap.append(addBtn);

          li.append(thBtn, tx, actWrap);
          ul.append(li);
        });
        boxEl.append(ul);

        if (segments.length > VISIBLE_SEG_LIMIT && !showAllSegs) {
          const moreRow = makeEl('p', 'ltp-more-row');
          const moreBtn = makeEl('button', 'btn bare ty-note sm ltp-more', `再看 ${segments.length - VISIBLE_SEG_LIMIT} 段`);
          moreBtn.type = 'button';
          moreBtn.dataset.ltpShowMore = '';
          moreBtn.addEventListener('click', () => {
            showAllSegs = true;
            renderBox();
          });
          moreRow.append(moreBtn);
          boxEl.append(moreRow);
        }
      }

      const lacking = Array.isArray(detailData.lacking) ? detailData.lacking.filter(x => typeof x === 'string' && x.trim()) : [];
      if (lacking.length > 0) {
        const reshootSet = new Set(Array.isArray(detailData.reshoot) ? detailData.reshoot : []);
        const lacksDiv = makeEl('div', 'ltp-lacks');
        lacksDiv.append(makeEl('small', 'ty-note ltp-lack-lbl', '还缺'));
        const lul = makeEl('ul', 'ltp-lack-list');
        for (const line of lacking) {
          const li = makeEl('li');
          li.append(makeEl('span', 'ty-body ltp-lack-tx', line));
          const isOn = reshootSet.has(line);
          const rk = `${detailData.topicId}:${line}`;
          const btn = makeEl('button', 'btn ty-note sm ltp-reshoot', isOn ? '已记到补拍' : '记到补拍');
          btn.type = 'button';
          btn.dataset.ltpReshoot = line;
          btn.setAttribute('aria-pressed', isOn ? 'true' : 'false');
          btn.disabled = busyReshootLines.has(rk);
          btn.addEventListener('click', () => toggleReshoot(detailData.topicId, line, !isOn));
          li.append(btn);
          lul.append(li);
        }
        lacksDiv.append(lul);
        boxEl.append(lacksDiv);
      }
    }

    if (!externalBoxHost && !boxEl.isConnected) {
      wrap.append(boxEl);
    }
  }

  function closeBox() {
    clearDetailTimer();
    detailPending?.abort();
    detailPending = null;
    selectedId = null;
    detailState = 'idle';
    detailData = null;
    detailError = '';
    detailBoxMsg = null;
    showAllSegs = false;
    syncCardPressed();
    renderBox();
  }

  async function loadList({openId = null} = {}) {
    clearListTimer();
    const seq = ++listSeq;
    listError = '';
    listRefreshError = '';
    expiredError = '';
    if (!hasLoadedList) {
      listState = 'pending';
      renderStrip();
      listLoadingTimer = setTimeout(() => {
        listLoadingTimer = null;
        if (!disposed && !signal.aborted && seq === listSeq && !hasLoadedList) {
          listState = 'loading';
          renderStrip();
        }
      }, 300);
    }
    try {
      const {data} = await runTopic('topics.list', {}, {signal});
      if (signal.aborted || disposed || seq !== listSeq) return;
      clearListTimer();
      if (!data || !Array.isArray(data.active) || !Array.isArray(data.expired)) {
        throw Object.assign(new Error('invalid'), {told: '热榜主题回来的格式读不到'});
      }
      activeTopics = data.active;
      expiredTopics = data.expired;
      hasLoadedList = true;
      listState = 'ready';

      const targetId = openId || (!initialTopicOpened ? lib?.topicId : null);
      if (!initialTopicOpened) initialTopicOpened = true;
      if (targetId) {
        const inExpired = expiredTopics.some(t => t.topicId === targetId);
        if (inExpired) expiredOpen = true;
        renderStrip();
        await openTopic(targetId);
        return;
      }
      if (selectedId && !activeTopics.some(t => t.topicId === selectedId) && !expiredTopics.some(t => t.topicId === selectedId)) {
        closeBox();
      }
      renderStrip();
    } catch (error) {
      if (signal.aborted || disposed || seq !== listSeq) return;
      clearListTimer();
      const msg = error?.told || '热榜主题没读到，稍后再试一次';
      if (hasLoadedList) {
        listRefreshError = msg;
        renderStrip();
      } else {
        listState = 'error';
        listError = msg;
        renderStrip();
      }
    }
  }

  async function openTopic(topicId, {keepShowAll = false} = {}) {
    if (!topicId) return;
    clearDetailTimer();
    detailPending?.abort();
    const controller = new AbortController();
    detailPending = controller;
    const seq = ++detailSeq;
    const reqSignal = AbortSignal.any([signal, controller.signal]);

    const keepingExisting = detailData?.topicId === topicId && detailState === 'ready';
    selectedId = topicId;
    detailError = '';
    if (!keepingExisting) {
      detailData = null;
      detailBoxMsg = null;
      detailState = 'pending';
      if (!keepShowAll) showAllSegs = false;
      detailLoadingTimer = setTimeout(() => {
        detailLoadingTimer = null;
        if (!reqSignal.aborted && !disposed && seq === detailSeq && detailState === 'pending') {
          detailState = 'loading';
          renderBox();
        }
      }, 300);
    }
    syncCardPressed();
    renderBox();

    // Pre-resolve the active target work so `takes` matching and work name reflect current works.list.
    resolveTargetWork().then(work => {
      if (!disposed && !signal.aborted && work && selectedId === topicId && detailState === 'ready') {
        renderBox();
      }
    }).catch(() => {});

    try {
      const {data} = await runTopic('topics.show', {topicId}, {signal: reqSignal});
      if (reqSignal.aborted || disposed || seq !== detailSeq) return;
      clearDetailTimer();
      if (!data || !data.topicId) {
        throw Object.assign(new Error('invalid'), {told: '这个主题回来的格式读不到'});
      }
      detailData = data;
      detailState = 'ready';
      renderBox();
    } catch (error) {
      if (reqSignal.aborted || disposed || seq !== detailSeq) return;
      clearDetailTimer();
      if (keepingExisting) {
        detailBoxMsg = {tone: 'warn', text: error?.told || '这个主题没刷到最新，先留着旧的'};
      } else {
        detailState = 'error';
        detailError = error?.told || '这个主题没读到，请再试一次';
      }
      renderBox();
    } finally {
      if (detailPending === controller) detailPending = null;
    }
  }

  function pickTargetWork(works) {
    if (!Array.isArray(works) || works.length === 0) return null;
    const preferredIds = [];
    if (ctx.draft?.takeProjectId) preferredIds.push(String(ctx.draft.takeProjectId));
    if (ctx.projectId) preferredIds.push(String(ctx.projectId));
    let chosen = null;
    for (const pid of preferredIds) {
      const hit = works.find(w => w?.projectId && String(w.projectId) === pid);
      if (hit) {
        chosen = hit;
        break;
      }
    }
    if (!chosen) chosen = works.find(w => w?.projectId) || null;
    if (!chosen) return null;
    if (ctx.draft) ctx.draft.takeProjectId = chosen.projectId;
    return {projectId: String(chosen.projectId), title: String(chosen.title || '').trim()};
  }

  async function resolveTargetWork({force = false} = {}) {
    if (!Array.isArray(cachedWorks) || force) {
      if (!worksInflight || force) {
        worksInflight = run('works.list', {}, {signal})
          .then(({data}) => {
            cachedWorks = Array.isArray(data?.works) ? data.works : [];
            return cachedWorks;
          })
          .finally(() => {
            worksInflight = null;
          });
      }
      const works = await worksInflight;
      targetWork = pickTargetWork(works);
      return targetWork;
    }
    // If draft.takeProjectId was updated to a work not yet in cache, refresh once before falling back.
    if (ctx.draft?.takeProjectId && !cachedWorks.some(w => String(w?.projectId) === String(ctx.draft.takeProjectId))) {
      return resolveTargetWork({force: true});
    }
    targetWork = pickTargetWork(cachedWorks);
    return targetWork;
  }

  async function takeSegment(topicId, seg) {
    let work = null;
    try {
      work = await resolveTargetWork();
    } catch (error) {
      if (disposed) return;
      const errSk = segKeyOf(topicId, seg, currentTargetProjectId());
      takenSegKeys.set(errSk, {
        projectId: currentTargetProjectId(),
        workTitle: currentTargetWorkTitle(),
        receiptId: '',
        marked: false,
        okText: '',
        error: error?.told || '作品列表没读到，没法加进去',
      });
      renderBox();
      return;
    }
    if (!work?.projectId) {
      if (disposed) return;
      const errSk = segKeyOf(topicId, seg, '');
      takenSegKeys.set(errSk, {
        projectId: '',
        workTitle: '',
        receiptId: '',
        marked: false,
        okText: '',
        error: '先建一件作品，再把素材加进去',
      });
      renderBox();
      return;
    }

    const {projectId, title: workTitle} = work;
    const sk = segKeyOf(topicId, seg, projectId);
    if (busySegKeys.has(sk)) return;
    busySegKeys.add(sk);
    detailBoxMsg = null;
    renderBox();

    const itemPayload = {assetId: seg.assetId};
    const hasRange = seg.startMs != null && seg.endMs != null && Number(seg.endMs) > Number(seg.startMs);
    if (hasRange) {
      itemPayload.ranges = [{startMs: Number(seg.startMs), endMs: Number(seg.endMs)}];
    }

    // Reuse the same idempotency key for the same (topic, segment, work) until footage.take succeeds.
    let takeKey = pendingTakeKeys.get(sk);
    if (!takeKey) {
      takeKey = crypto.randomUUID();
      pendingTakeKeys.set(sk, takeKey);
    }

    let receiptId = '';
    try {
      // Omit page signal so the write completes even if the user navigates away.
      const {data: takeRes} = await run('footage.take', {
        projectId,
        items: [itemPayload],
        key: takeKey,
      }, {key: takeKey});
      receiptId = takeRes?.receiptId || '';
      if (!receiptId) {
        throw Object.assign(new Error('invalid'), {told: '没拿到回执，请先核对作品里有没有'});
      }
      pendingTakeKeys.delete(sk);
    } catch (error) {
      busySegKeys.delete(sk);
      if (disposed) return;
      takenSegKeys.set(sk, {
        projectId,
        workTitle,
        receiptId: '',
        marked: false,
        okText: '',
        error: error?.told || '没加进去，请再试一次',
      });
      renderBox();
      return;
    }

    const rec = {
      projectId,
      workTitle,
      receiptId,
      marked: false,
      error: '',
      okText: '',
      markKey: crypto.randomUUID(),
    };
    takenSegKeys.set(sk, rec);
    await finishMarkTake(topicId, seg, sk, rec);
  }

  async function retryMarkOnly(topicId, seg, sk, rec) {
    if (busySegKeys.has(sk)) return;
    busySegKeys.add(sk);
    renderBox();
    await finishMarkTake(topicId, seg, sk, rec);
  }

  async function finishMarkTake(topicId, seg, sk, rec) {
    try {
      const takeEntry = {
        assetId: seg.assetId,
        startMs: seg.startMs != null ? Number(seg.startMs) : null,
        endMs: seg.endMs != null ? Number(seg.endMs) : null,
        projectId: rec.projectId,
        receiptId: rec.receiptId,
      };
      // Omit page signal and reuse rec.markKey on retry.
      const {data: markRes} = await runTopic('topics.mark', {
        topicId,
        take: takeEntry,
        key: rec.markKey,
      }, {key: rec.markKey});
      rec.marked = true;
      rec.error = '';
      const okMsg = takenSuccessMsg(rec.workTitle || currentTargetWorkTitle());
      rec.okText = takenRowMsg(rec.workTitle || currentTargetWorkTitle());
      if (!disposed && detailData?.topicId === topicId) {
        if (Array.isArray(markRes?.takes)) {
          detailData.takes = markRes.takes;
        } else {
          const prev = Array.isArray(detailData.takes) ? detailData.takes : [];
          detailData.takes = [...prev, takeEntry];
        }
        detailBoxMsg = {tone: 'ok', text: okMsg};
      }
    } catch (error) {
      rec.error = `已放进作品，但主题里没记上：${error?.told || '请再试一次'}`;
    } finally {
      busySegKeys.delete(sk);
      if (!disposed) {
        renderBox();
        lib?.refresh?.({silent: true});
      }
    }
  }

  async function toggleReshoot(topicId, line, on) {
    const rk = `${topicId}:${line}`;
    if (busyReshootLines.has(rk)) return;
    busyReshootLines.add(rk);
    detailBoxMsg = null;
    renderBox();
    try {
      // Omit page signal so write persists even if user leaves.
      const {data} = await runTopic('topics.mark', {
        topicId,
        line,
        on,
        key: crypto.randomUUID(),
      });
      if (disposed) return;
      if (detailData?.topicId === topicId) {
        detailData.reshoot = Array.isArray(data?.reshoot) ? data.reshoot : (on
          ? [...new Set([...(detailData.reshoot || []), line])]
          : (detailData.reshoot || []).filter(x => x !== line));
        detailBoxMsg = {tone: 'ok', text: on ? '记到补拍了，拍的时候看补拍清单' : '已从补拍里去掉'};
      }
    } catch (error) {
      if (disposed) return;
      if (detailData?.topicId === topicId) {
        detailBoxMsg = {tone: 'warn', text: error?.told || '没记上，请再试一次'};
      }
    } finally {
      busyReshootLines.delete(rk);
      if (!disposed) renderBox();
    }
  }

  async function extendTopic(topicId, days = 3, {fromExpired = false} = {}) {
    if (busyTopicIds.has(topicId)) return;
    busyTopicIds.add(topicId);
    if (fromExpired) expiredError = '';
    else detailBoxMsg = null;
    renderStrip();
    renderBox();
    try {
      // Omit page signal.
      await runTopic('topics.extend', {topicId, days, key: crypto.randomUUID()});
      if (disposed) return;
      await loadList({openId: selectedId === topicId ? topicId : null});
      if (disposed) return;
      if (!fromExpired && detailData?.topicId === topicId) {
        detailBoxMsg = {tone: 'ok', text: '延长了，过期以后只收起主题，素材不受影响'};
        renderBox();
      }
    } catch (error) {
      if (disposed) return;
      const msg = error?.told || '没延长成，请再试一次';
      if (fromExpired) {
        expiredError = msg;
        renderStrip();
      } else {
        detailBoxMsg = {tone: 'warn', text: msg};
        renderBox();
      }
    } finally {
      busyTopicIds.delete(topicId);
      if (!disposed) {
        renderStrip();
        renderBox();
      }
    }
  }

  function openDeleteDialog(topic, trigger) {
    activeDelDialog?.close();
    const dlg = makeEl('dialog', 'ltp-askd');
    dlg.setAttribute('aria-label', `删掉主题「${topic.title}」`);
    dlg.dataset.ltpDelDialog = topic.topicId;

    const body = makeEl('div', 'ltp-dbody');
    const heading = makeEl('h2', 'sec-title ty-secondary-page-title', `确定删掉「${topic.title}」？`);
    const note = makeEl('small', 'ty-note ltp-dsub', '删掉以后归档里的素材不受影响。');
    body.append(heading, note);

    const footer = makeEl('footer', 'ltp-dftr');
    const errLine = makeEl('p', 'ltp-save-err ty-note');
    errLine.hidden = true;
    errLine.setAttribute('role', 'alert');

    const acts = makeEl('div', 'ltp-dacts');
    const cancelBtn = makeEl('button', 'btn bare ty-note sm', '取消');
    cancelBtn.type = 'button';
    const confirmBtn = makeEl('button', 'btn ty-note sm ltp-del-btn', '删掉');
    confirmBtn.type = 'button';
    confirmBtn.dataset.ltpConfirmRemove = topic.topicId;

    let deleting = false;
    cancelBtn.addEventListener('click', () => {
      if (!deleting) dlg.close();
    });
    confirmBtn.addEventListener('click', async () => {
      if (deleting) return;
      deleting = true;
      confirmBtn.disabled = true;
      cancelBtn.disabled = true;
      errLine.hidden = true;
      errLine.textContent = '';
      try {
        // Omit page signal. 428 approvals are handled automatically by desk.js withApproval.
        await runTopic('topics.remove', {topicId: topic.topicId, key: crypto.randomUUID()});
        if (selectedId === topic.topicId) closeBox();
        deleting = false;
        dlg.close();
        if (!disposed) await loadList();
      } catch (error) {
        deleting = false;
        if (error?.code === 'cancelled' || error?.state === 'cancelled') {
          confirmBtn.disabled = false;
          cancelBtn.disabled = false;
          return;
        }
        errLine.textContent = error?.told || '没删掉，请再试一次';
        errLine.hidden = false;
        confirmBtn.disabled = false;
        cancelBtn.disabled = false;
      }
    });

    acts.append(cancelBtn, confirmBtn);
    footer.append(errLine, acts);
    dlg.append(body, footer);
    document.body.append(dlg);

    dlg.addEventListener('cancel', event => {
      if (deleting) event.preventDefault();
    });
    dlg.addEventListener('close', () => {
      if (activeDelDialog === dlg) activeDelDialog = null;
      dlg.remove();
    }, {once: true});

    activeDelDialog = dlg;
    openDialog(dlg, trigger);
  }

  function openHotDialog(trigger) {
    activeHotDialog?.close();

    const dlg = makeEl('dialog', 'ltp-hot');
    dlg.setAttribute('aria-label', '从热榜挑一个');
    dlg.dataset.designId = 'library-hot';
    dlg.dataset.designComponent = 'topicpick';

    const body = makeEl('div', 'ltp-dbody');
    const footer = makeEl('footer', 'ltp-dftr');
    dlg.append(body, footer);
    document.body.append(dlg);

    let step = 1; // 1 = pick from board, 2 = form
    let platform = 'douyin';
    let boardState = 'loading'; // 'loading' | 'ready' | 'empty'
    let boardData = null;
    let boardPending = null;
    let boardSeq = 0;

    let offlineNotice = '';
    let fromBoard = false;
    let pickedSource = null;
    let formTitle = '';
    let formWanted = '';
    let formDays = 3;
    let saveError = '';
    let saving = false;
    // Keep one idempotency key per form draft so retrying after timeout reuses the exact same key.
    let saveKey = crypto.randomUUID();
    let dlgClosed = false;

    const resetSaveKey = () => {
      saveKey = crypto.randomUUID();
    };

    const stopBoard = () => {
      boardPending?.abort();
      boardPending = null;
    };

    const switchToStep2 = ({source = null, notice = '', manual = false} = {}) => {
      stopBoard();
      step = 2;
      fromBoard = !manual && Boolean(source);
      pickedSource = source;
      offlineNotice = notice;
      saveError = '';
      if (source?.title) {
        formTitle = source.title;
      } else if (manual) {
        formTitle = formTitle || '';
      }
      resetSaveKey();
      renderDialog();
    };

    async function fetchBoard(nextPlatform) {
      stopBoard();
      platform = nextPlatform;
      boardState = 'loading';
      boardData = null;
      const controller = new AbortController();
      boardPending = controller;
      const seq = ++boardSeq;
      renderDialog();

      try {
        const {data} = await runTopic('topics.board', {platform}, {
          timeout: BOARD_TIMEOUT_MS,
          signal: controller.signal,
        });
        if (dlgClosed || controller.signal.aborted || seq !== boardSeq) return;
        const items = Array.isArray(data?.items) ? data.items : [];
        boardData = data;
        boardState = items.length > 0 ? 'ready' : 'empty';
        renderDialog();
      } catch (error) {
        if (dlgClosed || controller.signal.aborted || seq !== boardSeq) return;
        if (isRadarOfflineError(error)) {
          switchToStep2({
            manual: true,
            notice: error?.told || '策划台连不上，可以直接自己写一个主题',
          });
          return;
        }
        switchToStep2({
          manual: true,
          notice: error?.told || '热榜暂时读不到，可以直接自己写一个主题',
        });
      } finally {
        if (boardPending === controller) boardPending = null;
      }
    }

    function syncFormLocked() {
      const titleInput = body.querySelector('[data-ltp-title-input]');
      const wantedInput = body.querySelector('[data-ltp-wanted-input]');
      if (titleInput) titleInput.readOnly = saving;
      if (wantedInput) wantedInput.readOnly = saving;
      body.querySelectorAll('[data-ltp-day]').forEach(el => {
        el.disabled = saving;
      });
    }

    async function submitForm() {
      if (saving) return;
      const cleanTitle = formTitle.trim();
      if (!cleanTitle) {
        saveError = '请先写个主题名。';
        renderFooterOnly();
        body.querySelector('[data-ltp-title-input]')?.focus();
        return;
      }
      const wantedLines = formWanted.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
      saving = true;
      saveError = '';
      syncFormLocked();
      renderFooterOnly();

      const payload = {
        title: cleanTitle,
        wanted: wantedLines,
        days: formDays,
        key: saveKey,
        ...(pickedSource ? {source: pickedSource} : {source: null}),
      };

      try {
        // Omit page signal so the save completes even if the user navigates away.
        const {data: added} = await runTopic('topics.add', payload, {key: saveKey});
        saving = false;
        if (dlgClosed) return;
        dlg.close();
        if (!disposed) {
          await loadList({openId: added?.topicId || null});
        }
      } catch (error) {
        saving = false;
        syncFormLocked();
        if (dlgClosed) return;
        saveError = error?.told || '主题没存上，请再试一次';
        renderFooterOnly();
      }
    }

    function renderFooterOnly() {
      footer.replaceChildren();
      if (step === 1) {
        const acts = makeEl('div', 'ltp-dacts');
        const manualBtn = makeEl('button', 'btn ty-body', '自己写一个主题');
        manualBtn.type = 'button';
        manualBtn.dataset.ltpManual = '';
        manualBtn.addEventListener('click', () => switchToStep2({manual: true, notice: ''}));

        const closeBtn = makeEl('button', 'btn bare ty-body', '关掉');
        closeBtn.type = 'button';
        closeBtn.addEventListener('click', () => dlg.close());

        acts.append(manualBtn, closeBtn);
        footer.append(acts);
        return;
      }

      if (saveError) {
        const err = makeEl('p', 'ltp-save-err ty-note', saveError);
        err.setAttribute('role', 'alert');
        err.dataset.ltpSaveErr = '';
        footer.append(err);
      }
      const acts = makeEl('div', 'ltp-dacts');
      if (fromBoard) {
        const backBtn = makeEl('button', 'btn bare ty-note sm ltp-back', '返回选榜');
        backBtn.type = 'button';
        backBtn.disabled = saving;
        backBtn.addEventListener('click', () => {
          step = 1;
          saveError = '';
          if (boardData) renderDialog();
          else fetchBoard(platform);
        });
        acts.append(backBtn);
      }
      const closeBtn = makeEl('button', 'btn bare ty-note sm', '关掉');
      closeBtn.type = 'button';
      closeBtn.disabled = saving;
      closeBtn.addEventListener('click', () => dlg.close());

      const saveBtn = makeEl('button', 'btn pri ty-body', saving ? '正在存' : '存下来');
      saveBtn.type = 'button';
      saveBtn.dataset.ltpSave = '';
      saveBtn.disabled = saving;
      saveBtn.addEventListener('click', submitForm);

      acts.append(closeBtn, saveBtn);
      footer.append(acts);
    }

    function renderDialog() {
      body.replaceChildren();
      if (step === 1) {
        body.dataset.hotstep = '1';
        body.append(makeEl('h2', 'sec-title ty-secondary-page-title', '从热榜挑一个'));
        const subText = boardState === 'loading'
          ? '正在取热榜'
          : `${relativeFetchedText(boardData?.fetchedAt)}，六个榜${boardData?.stale ? '（上次取的）' : ''}`;
        body.append(makeEl('small', 'ty-note ltp-dsub', subText));

        const pills = makeEl('div', 'ltp-pills');
        pills.setAttribute('role', 'group');
        pills.setAttribute('aria-label', '哪个榜');
        for (const b of BOARDS) {
          const pill = makeEl('button', 'ltp-pill ty-note', b.label);
          pill.type = 'button';
          pill.dataset.hotlist = b.id;
          pill.setAttribute('aria-pressed', platform === b.id ? 'true' : 'false');
          pill.addEventListener('click', () => {
            if (platform !== b.id || boardState !== 'loading') {
              fetchBoard(b.id);
            }
          });
          pills.append(pill);
        }
        body.append(pills);

        if (boardState === 'loading') {
          const wait = makeEl('div', 'ltp-hot-wait');
          wait.dataset.ltpBoardState = 'loading';
          const skel = makeEl('div', 'ltp-hot-skel');
          skel.setAttribute('aria-hidden', 'true');
          skel.append(makeEl('i'), makeEl('i'), makeEl('i'));
          wait.append(skel, makeEl('p', 'ty-body', '正在取热榜'));
          body.append(wait);
        } else if (boardState === 'empty') {
          const empty = makeEl('div', 'ltp-hot-wait');
          empty.dataset.ltpBoardState = 'empty';
          empty.append(makeEl('p', 'ty-body', '这个榜现在没有条目，换个榜看看，或者自己写一个'));
          body.append(empty);
        } else {
          const ol = makeEl('ol', 'ltp-hotl');
          ol.dataset.hotof = platform;
          for (const item of boardData.items) {
            const li = makeEl('li');
            li.append(makeEl('span', 'ty-row-title', String(item.rank)));
            li.append(makeEl('p', 'ty-body', item.title));
            const pickBtn = makeEl('button', 'btn ty-note sm', '挑这个');
            pickBtn.type = 'button';
            pickBtn.dataset.hotpick = String(item.rank);
            pickBtn.addEventListener('click', () => {
              const source = {
                platform: boardData.platform || platform,
                label: boardData.label || boardLabel(platform),
                rank: item.rank ?? null,
                title: item.title,
                heat: item.heat ?? null,
                url: item.url ?? null,
                fetchedAt: boardData.fetchedAt ?? null,
              };
              switchToStep2({source, notice: ''});
            });
            li.append(pickBtn);
            ol.append(li);
          }
          body.append(ol);
        }
      } else {
        body.dataset.hotstep = '2';
        body.append(makeEl('h2', 'sec-title ty-secondary-page-title', fromBoard ? '定下这个主题' : '自己写一个主题'));
        if (fromBoard && pickedSource) {
          body.append(makeEl('small', 'ty-note ltp-dsub', `从${pickedSource.label || boardLabel(pickedSource.platform)}热榜第 ${pickedSource.rank} 名挑的，存下来以后榜单变了也不受影响`));
        } else if (offlineNotice) {
          const notice = makeEl('p', 'ltp-dnotice ty-note', offlineNotice);
          notice.setAttribute('role', 'status');
          body.append(notice);
        } else {
          body.append(makeEl('small', 'ty-note ltp-dsub', '写好以后，会按你存好的文字配素材'));
        }

        const form = makeEl('div', 'ltp-hotf');

        const titleLbl = makeEl('label', 'field-label', '主题');
        titleLbl.dataset.field = '';
        const titleInput = makeEl('input', 'ltp-in ty-body');
        titleInput.type = 'text';
        titleInput.maxLength = 80;
        titleInput.dataset.ltpTitleInput = '';
        titleInput.placeholder = '比如：周末去山里躲两天';
        titleInput.value = formTitle;
        titleInput.addEventListener('input', () => {
          formTitle = titleInput.value;
          resetSaveKey();
        });
        titleLbl.append(titleInput);

        const wantedLbl = makeEl('label', 'field-label', '想要什么样的画面');
        wantedLbl.dataset.field = '';
        const wantedInput = makeEl('textarea', 'ltp-in ty-body');
        wantedInput.rows = 4;
        wantedInput.dataset.ltpWantedInput = '';
        wantedInput.placeholder = '一行一个镜头，比如：\n山脊背影\n帐篷里往外看';
        wantedInput.value = formWanted;
        wantedInput.addEventListener('input', () => {
          formWanted = wantedInput.value;
          resetSaveKey();
        });
        wantedLbl.append(wantedInput);

        const daysBox = makeEl('div', 'ltp-days');
        const daysLabel = makeEl('span', 'field-label', '几天后过期');
        const dayRow = makeEl('div', 'ltp-dayrow');
        dayRow.setAttribute('role', 'group');
        dayRow.setAttribute('aria-label', '几天后过期');
        for (const d of DAY_OPTIONS) {
          const btn = makeEl('button', 'ltp-pill ty-note', `${d} 天`);
          btn.type = 'button';
          btn.dataset.ltpDay = String(d);
          btn.setAttribute('aria-pressed', formDays === d ? 'true' : 'false');
          btn.addEventListener('click', () => {
            formDays = d;
            resetSaveKey();
            dayRow.querySelectorAll('[data-ltp-day]').forEach(el => {
              el.setAttribute('aria-pressed', Number(el.dataset.ltpDay) === d ? 'true' : 'false');
            });
          });
          dayRow.append(btn);
        }
        daysBox.append(daysLabel, dayRow);

        form.append(titleLbl, wantedLbl, daysBox);
        body.append(form);
      }

      renderFooterOnly();
    }

    dlg.addEventListener('cancel', event => {
      if (saving) event.preventDefault();
    });
    dlg.addEventListener('close', () => {
      dlgClosed = true;
      stopBoard();
      if (activeHotDialog === dlg) activeHotDialog = null;
      dlg.remove();
    }, {once: true});

    activeHotDialog = dlg;
    openDialog(dlg, trigger);
    fetchBoard(platform);
  }

  loadList();

  return {
    dispose() {
      disposed = true;
      clearListTimer();
      clearDetailTimer();
      detailPending?.abort();
      detailPending = null;
      activeHotDialog?.close();
      activeDelDialog?.close();
      boxEl.remove();
      wrap.remove();
      releaseStyles();
    },
  };
}

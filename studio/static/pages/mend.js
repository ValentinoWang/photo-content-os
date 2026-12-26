import {ensureStyles as ensureHeadStyles} from '/ui/workframe.js';
import {go as deskGo, request, stateBlock, toldOr, withFrameWidth} from '/ui/desk.js';

const ACTIVE_JOBS_KEY = 'desk:mend-active-jobs';
const TOOLS_OPEN_KEY = 'desk:mend-tools-open';
const POLL_LIST_MS = 5000;
const POLL_JOB_MS = 900;
const ACCEPT_EXTS = '.jpg,.jpeg,.png,.heic,.tif,.tiff,.mov,.mp4';
const RETURN_ID_RE = /^[0-9a-f]{32}$/;
const LOCAL_TOOL_META = [
  {id: 'brighten', label: '调亮、去灰', note: '', hasAmount: true, defaultOn: true, defaultAmount: 62},
  {id: 'sharpen', label: '变清晰', note: '放大到 2 倍', hasAmount: true, defaultOn: true, defaultAmount: 50},
  {id: 'denoise', label: '去噪点', note: '', hasAmount: true, defaultOn: true, defaultAmount: 40},
  {id: 'stabilize', label: '防抖', note: '只对视频', hasAmount: false, defaultOn: false, defaultAmount: null},
];

const STYLES = `
.md-page{color:var(--ink);font-family:var(--f-ui);overflow-wrap:anywhere}
.md-page [hidden]{display:none!important}
.md-page :where(h1,h2,h3,p,ol,ul){margin:0}
.md-page :where(ol,ul){list-style:none;padding:0}
.md-pp{display:block;color:var(--ink-3);margin-top:4px}
.md-sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
.md-ic{width:20px;height:20px;flex:none;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.md-box{background:var(--panel);border-radius:16px;box-shadow:var(--shadow-card)}
.md-pad{padding:18px 20px 20px}
.md-drop{display:flex;align-items:center;gap:14px;margin-bottom:16px;padding:14px 18px;border:1.5px dashed var(--rule-2);border-radius:16px;background:transparent;transition:border-color .15s,background-color .15s}
.md-drop.md-over{border-color:var(--ac);background:var(--ac-bg)}
.md-drop>.md-ic{width:22px;height:22px;color:var(--ac-soft)}
.md-drop>div{flex:1;min-width:0}
.md-drop .md-pp{margin-top:0}
.md-drop .btn{flex:none;min-height:38px;padding:7px 14px;border-radius:10px}
.md-uploads{display:grid;gap:8px;margin:-4px 0 16px}
.md-up{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;padding:10px 14px;border-radius:12px;background:var(--panel);box-shadow:var(--shadow-card);border:1px solid var(--rule)}
.md-up.md-up-err{background:var(--warn-bg);border-color:var(--warn-line)}
.md-up-name{flex:1 1 180px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.md-up-bar{flex:0 0 160px;height:6px;border-radius:var(--r-pill);background:var(--raise);overflow:hidden}
.md-up-bar>i{display:block;height:100%;width:var(--md-pct,0%);background:var(--ac);transition:width .12s}
.md-up-stat{color:var(--ink-3);white-space:nowrap}
.md-up-err .md-up-stat{color:var(--warn);white-space:normal;flex:1 1 100%;order:3}
.md-note-bar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px 12px;margin:0 0 14px;padding:10px 16px;border-radius:12px;background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--warn)}
.md-note-bar.md-ok{background:var(--ac-bg);border-color:var(--ac-2);color:var(--ac-soft)}
.md-note-bar p{flex:1 1 200px;min-width:0}
.md-grid{display:grid;grid-template-columns:minmax(0,1fr) 408px;gap:20px;align-items:start}
.md-pairs>header,.md-oh{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px 16px;padding:18px 20px 14px}
.md-pairs>header .md-pp,.md-oh .ty-note{margin-top:3px}
.md-pairs>header .btn{min-height:38px;padding:7px 14px;border-radius:10px}
.md-head-act{display:flex;flex-direction:column;align-items:flex-end;gap:4px}
.md-head-act .md-reason{color:var(--warn);text-align:right;max-width:280px}
.md-job{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px 12px;padding:10px 20px;border-top:1px solid var(--rule);background:var(--ac-bg);color:var(--ac-soft)}
.md-job-main{display:flex;align-items:center;gap:10px;flex:1 1 200px;min-width:0}
.md-job-track{flex:0 0 96px;height:4px;border-radius:2px;background:var(--rule-2);overflow:hidden}
.md-job-track>i{display:block;height:100%;width:var(--md-pct,0%);background:var(--ac);transition:width .15s}
.md-undo-inline{display:inline;border:0;background:none;padding:0;margin-left:8px;color:var(--ac-soft);font:inherit;line-height:inherit;cursor:pointer;white-space:nowrap}
.md-undo-inline:disabled{color:var(--ink-3);cursor:default}
.md-who{display:flex;flex-wrap:wrap;align-items:center;gap:12px;padding:14px 20px;background:var(--warn-bg)}
.md-who>div:not(.md-cand){flex:1 1 170px;min-width:0}
.md-who .md-pp{margin-top:0}
.md-page .md-who .btn,.md-page .md-who .btn.sm{padding:5px 8px}
.md-who>.md-th{overflow:hidden;flex:0 0 72px;width:72px;height:46px;border-radius:7px}
.md-who>.md-th img{width:100%;height:100%;object-fit:cover;display:block}
.md-who-err{flex:1 1 100%;color:var(--cut)}
.md-cand{display:flex;gap:8px}
.md-page .md-cand button{width:100px;border:0;background:none;padding:0;text-align:left;cursor:pointer}
.md-cand .md-th{display:block;width:100px;height:62px;border-radius:8px;overflow:hidden;background:var(--raise)}
.md-cand .md-th img{width:100%;height:100%;object-fit:cover;display:block}
.md-cand .ty-body{display:block;margin-top:4px;text-align:center;white-space:nowrap;color:var(--ink)}
.md-pair{display:flex;flex-wrap:wrap;align-items:center;gap:4px 12px;padding-right:20px;border-top:1px solid var(--rule)}
.md-pr{flex:1;display:grid;grid-template-columns:84px 16px 84px minmax(0,1.1fr) minmax(0,1fr);gap:12px;align-items:center;min-width:0;padding:11px 0 11px 20px;border:0;background:none;text-align:left;cursor:pointer;color:var(--ink)}
.md-th{display:grid;place-items:center;overflow:hidden;background:var(--raise);color:var(--ink-4)}
.md-th img{width:100%;height:100%;object-fit:cover;display:block}
.md-th .md-ic{width:18px;height:18px}
.md-pr .md-th{flex:none;width:84px;height:54px;border-radius:8px}
.md-pr .md-to{width:16px;height:16px;color:var(--ink-4)}
.md-tx{min-width:0}
.md-tx>span{display:block;overflow-wrap:anywhere}
.md-tx .ty-note{color:var(--ink-3)}
.md-tx .md-warn-txt{color:var(--warn)}
.md-pair:has(.md-pr[aria-pressed=true]){background:var(--ac-bg)}
.md-pair:last-child{border-radius:0 0 16px 16px}
.md-done-lbl{color:var(--ok-ink);font-size:var(--ty-card-title-size);font-weight:400;line-height:var(--ty-card-title-lh);white-space:nowrap}
.md-new-lbl{color:var(--ink-3);white-space:nowrap}
.md-pair-acts{display:flex;align-items:center;gap:6px;flex:none}
.md-pair-err{flex:1 1 100%;padding:0 20px 10px 20px;color:var(--cut)}
.md-pair-note{flex:1 1 100%;padding:0 20px 10px 20px;color:var(--warn)}
.md-cmp{overflow:hidden}
.md-ba{background:var(--media-bg)}
.md-bai{--md-at:50%;position:relative;aspect-ratio:16/10;overflow:hidden;touch-action:pan-y;user-select:none;cursor:ew-resize}
.md-bai>span:not(.md-tc){position:absolute;inset:0;display:grid;place-items:center;background:var(--media-bg);color:var(--media-muted)}
.md-bai>span:not(.md-tc) img{width:100%;height:100%;object-fit:cover;display:block;pointer-events:none}
.md-bai .md-new{clip-path:inset(0 0 0 var(--md-at))}
.md-bai>b{position:absolute;top:0;bottom:0;left:var(--md-at);width:2px;margin-left:-1px;background:var(--on-ac);pointer-events:none}
.md-bai>b:after{content:"";position:absolute;left:-15px;top:50%;width:32px;height:32px;margin-top:-16px;border-radius:50%;background:var(--on-ac);box-shadow:0 2px 8px color-mix(in srgb,var(--media-bg) 35%,transparent)}
.md-tc{position:absolute;top:12px;bottom:auto;right:12px;z-index:1;width:max-content;padding:3px 7px;border-radius:6px;background:var(--media-scrim);color:var(--on-ac)}
.md-tc.md-l{right:auto;left:12px}
.md-bai.md-single{cursor:default}
.md-bai.md-single .md-single-img{position:absolute;inset:0;display:grid;place-items:center;background:var(--media-bg);color:var(--media-muted)}
.md-bai.md-single .md-single-img img{width:100%;height:100%;object-fit:cover;display:block;pointer-events:none}
.md-bar{display:block;padding:10px 14px 12px}
.md-bar input{display:block;width:100%;height:24px;margin:0;accent-color:var(--hi);cursor:pointer}
.md-cmp .md-pad>.md-pp{margin-top:3px}
.md-his{display:grid;gap:14px;margin-top:16px}
.md-his li{position:relative;padding-left:22px}
.md-his li:before{content:"";position:absolute;left:0;top:6px;width:9px;height:9px;border-radius:50%;background:var(--ac)}
.md-his li:not(:last-child):after{content:"";position:absolute;left:4px;top:20px;bottom:-16px;width:1px;background:var(--rule-2)}
.md-his .md-pp{margin-top:0}
.md-his-err{margin-top:12px;color:var(--warn)}
.md-his-undo{margin-top:10px;padding-left:0!important}
.md-outs{margin-top:16px;padding-bottom:18px}
.md-oh-right{display:flex;flex-direction:column;align-items:flex-end;gap:4px}
.md-acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.md-oh-note{color:var(--warn);text-align:right}
.md-oh-ok{color:var(--ok-ink);text-align:right}
.md-all-fixed{color:var(--ok-ink)}
.md-outl{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:12px;padding:0 20px}
.md-outl label{position:relative;display:block;cursor:pointer;min-width:0}
.md-outl .md-th{display:grid;place-items:center;width:100%;height:auto;aspect-ratio:16/10;border-radius:9px}
.md-outl input{position:absolute;left:8px;top:8px;z-index:1;width:18px;height:18px;margin:0;accent-color:var(--ac-soft);cursor:pointer}
.md-outl label>span:not(.md-th){display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.md-outl .ty-body{margin-top:6px;color:var(--ink)}
.md-outl .ty-note{color:var(--ink-3)}
.md-outl label .md-todo-err{white-space:normal;overflow:visible;text-overflow:clip;color:var(--cut);margin-top:2px}
.md-here{margin-top:16px;border-radius:14px;background:var(--panel);box-shadow:var(--shadow-card)}
.md-here>summary{display:flex;align-items:center;gap:10px;min-height:52px;padding:12px 18px;cursor:pointer;list-style:none}
.md-here>summary::-webkit-details-marker{display:none}
.md-here>summary>span{min-width:0}
.md-here>summary>span>span{display:block;color:var(--ink)}
.md-here>summary .ty-note{color:var(--ink-3)}
.md-here>summary .md-ic{width:18px;height:18px;margin-left:auto;color:var(--ink-4);transition:transform .2s}
.md-here[open]>summary .md-ic{transform:rotate(90deg)}
.md-hereb{display:grid;grid-template-columns:minmax(0,1fr) 340px;border-top:1px solid var(--rule)}
.md-tls li{display:flex;align-items:center;gap:12px;padding:10px 18px;border-top:1px solid var(--rule)}
.md-tls li:first-child{border-top:0}
.md-tls li>div:not(.md-amt){flex:1;min-width:0}
.md-tls li .ty-body{display:block;color:var(--ink)}
.md-tls li .ty-note{margin-top:2px;color:var(--ink-3)}
.md-tls li>.md-amt,.md-amt{flex:0 0 56px;width:56px;height:32px;display:flex;align-items:center;cursor:ew-resize;touch-action:none;user-select:none;border-radius:4px}
.md-amt>i{display:block;width:100%;height:4px;border-radius:2px;background:linear-gradient(90deg,var(--ac) var(--md-v,50%),var(--rule-2) var(--md-v,50%))}
.md-amt[aria-disabled=true]{cursor:default;opacity:.45}
.md-sw{position:relative;flex:0 0 auto;width:42px;height:32px;border:0;background:none;padding:0;cursor:pointer}
.md-sw:before{content:"";position:absolute;left:4px;top:6px;width:34px;height:20px;border-radius:99px;background:var(--rule-2);transition:background-color .15s}
.md-sw:after{content:"";position:absolute;left:6px;top:8px;width:16px;height:16px;border-radius:50%;background:var(--on-ac);transition:transform .15s}
.md-sw[aria-checked=true]:before{background:var(--ac)}
.md-sw[aria-checked=true]:after{transform:translateX(14px)}
.md-sw:disabled{cursor:default;opacity:.45}
.md-sw:disabled:before{background:var(--rule-2)}
.md-tools-err{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;padding:10px 18px;border-top:1px solid var(--rule);color:var(--cut)}
.md-here-side{display:flex;flex-direction:column;padding:16px 18px 12px;border-left:1px solid var(--rule);min-width:0}
.md-here-side>.ty-note{margin-top:3px;color:var(--ink-3)}
.md-here-end{margin-top:auto;padding-top:20px;display:flex;flex-direction:column;align-items:flex-end;gap:8px}
.md-here-end .btn{min-height:38px;padding:7px 14px;border-radius:10px}
.md-here-notes{width:100%;display:grid;gap:4px;text-align:right}
.md-here-note{color:var(--warn)}
.md-here-err{color:var(--cut)}
.md-page .btn.bare{border-color:transparent;background:none;box-shadow:none;color:var(--ac-soft);padding:7px 8px}
.md-page .btn.sm{min-height:32px;padding:5px 11px;border-radius:10px}
.md-page .btn.sm.bare{color:var(--ac-soft)}
.md-page .btn.pri{background:var(--ac-soft);border-color:var(--ac-soft);color:var(--on-ac)}
.md-page .btn:disabled,.md-page .btn.pri:disabled{background:var(--panel-2);border-color:var(--rule);color:var(--ink-3);cursor:default;opacity:1}
.md-empty-wrap{padding:12px 20px 24px}
.md-pair-empty{padding:20px;border-top:1px solid var(--rule);color:var(--ink-3);text-align:center}
@media (hover:hover){
  .md-cand button:hover .md-th{outline:2px solid var(--ac);outline-offset:2px}
  .md-pair:not(:has(.md-pr[aria-pressed=true])):hover{background:var(--panel-2)}
  .md-drop:hover{border-color:var(--ac-2)}
  .md-undo-inline:hover:not(:disabled){text-decoration:underline;text-underline-offset:3px}
  .md-page .btn.bare:hover{text-decoration:underline;text-underline-offset:3px}
}
@media (min-width:1696px){
  .md-grid{grid-template-columns:minmax(0,1fr) 480px}
}
@media (max-width:1180px){
  .md-grid{grid-template-columns:minmax(0,1fr)}
  .md-outl{grid-template-columns:repeat(3,minmax(0,1fr))}
}
@media (max-width:760px){
  .md-drop{flex-wrap:wrap;padding:14px 16px}
  .md-drop .btn{position:relative;flex:1 1 100%;min-height:38px}
  .md-pairs>header .btn{position:relative;flex:1 1 100%;min-height:38px}
  .md-head-act{width:100%;align-items:stretch}
  .md-head-act .md-reason{text-align:left;max-width:none}
  .md-who{padding:14px 16px}
  .md-who>.md-th{display:none}
  .md-who .btn{position:relative}
  .md-drop .btn::after,.md-pairs>header .btn::after{content:"";position:absolute;inset:-4px 0}
  .md-who .btn::after,.md-pair-acts .btn::after{content:"";position:absolute;inset:-6px 0}
  .md-pair-acts .btn{position:relative}
  .md-cand{flex:1 1 100%}
  .md-page .md-cand button{flex:1;width:auto;min-width:0}
  .md-cand .md-th{width:100%}
  .md-pair{padding-right:14px}
  .md-pr{grid-template-columns:62px 14px 62px minmax(0,1fr);gap:2px 8px;padding:11px 0 11px 14px}
  .md-pr .md-th{width:62px;height:44px;grid-row:1/3}
  .md-pr .md-to{width:14px;grid-row:1/3}
  .md-pr .md-tx{grid-column:4;grid-row:1/3}
  .md-pr .md-how{display:none}
  .md-pair-err,.md-pair-note{padding:0 14px 10px 14px}
  .md-cmp{order:-1}
  .md-outl{grid-template-columns:repeat(2,minmax(0,1fr));padding:0 16px}
  .md-oh-right{width:100%;align-items:stretch}
  .md-oh-note,.md-oh-ok{text-align:left}
  .md-page .md-oh .btn,.md-page .md-oh .btn.sm{position:relative;min-height:40px}
  .md-page .md-oh .btn::after{content:"";position:absolute;inset:-2px 0}
  .md-tls li{flex-wrap:wrap}
  .md-tls li>div:not(.md-amt){flex:1 1 150px}
  .md-hereb{grid-template-columns:minmax(0,1fr)}
  .md-here-side{border-left:0;border-top:1px solid var(--rule);padding-bottom:18px}
  .md-here-notes{text-align:left}
}
`;

// Persistent window-scoped state so uploads and running jobs survive switching screens.
const session = {
  uploads: [],           // {id, returnId, name, bytes, loaded, status:'uploading'|'matching'|'done'|'error', file, folder, incoming, projectId, error}
  seenIncoming: new Set(),
  listSince: null,
  csrfToken: '',
  csrfPromise: null,
  jobs: [],              // [{jobId, kind:'match'|'swap'|'undo', step, done, total, canStop, pairIds, swapId, label}]
  jobsLoaded: false,
  lastSwapBatch: [],     // [{swapId, pairId}] from the most recent swap action
  undoQueue: [],         // remaining [{swapId, pairId}] while undoing lastSwapBatch from back to front
  listeners: new Set(),
};

function loadSavedJobs() {
  if (session.jobsLoaded) return session.jobs;
  session.jobsLoaded = true;
  try {
    const raw = sessionStorage.getItem(ACTIVE_JOBS_KEY);
    if (!raw) return session.jobs;
    const parsed = JSON.parse(raw);
    if (Array.isArray(parsed)) {
      session.jobs = parsed.filter(j => j && typeof j.jobId === 'string' && j.jobId);
    } else if (parsed && typeof parsed.jobId === 'string' && parsed.jobId) {
      session.jobs = [parsed];
    }
  } catch {
    // ignore storage errors
  }
  return session.jobs;
}

function persistJobs() {
  try {
    if (session.jobs.length) sessionStorage.setItem(ACTIVE_JOBS_KEY, JSON.stringify(session.jobs));
    else sessionStorage.removeItem(ACTIVE_JOBS_KEY);
  } catch {
    // ignore storage errors
  }
}

function upsertJob(job) {
  if (!job?.jobId) return;
  loadSavedJobs();
  const idx = session.jobs.findIndex(j => j.jobId === job.jobId);
  if (idx >= 0) session.jobs[idx] = {...session.jobs[idx], ...job};
  else session.jobs.push(job);
  persistJobs();
}

function removeJob(jobId) {
  if (!jobId) return;
  loadSavedJobs();
  const next = session.jobs.filter(j => j.jobId !== jobId);
  if (next.length !== session.jobs.length) {
    session.jobs = next;
    persistJobs();
  }
}

function hasJobKind(kind) {
  return loadSavedJobs().some(j => j.kind === kind);
}

function notifySession(reason = 'full') {
  for (const fn of session.listeners) {
    try { fn(reason); } catch { /* ignore */ }
  }
}

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, ch =>
    ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));
}

function randomHex32() {
  const buf = new Uint8Array(16);
  crypto.getRandomValues(buf);
  return [...buf].map(b => b.toString(16).padStart(2, '0')).join('');
}

function safeFrameUrl(raw, width = 320) {
  const text = String(raw || '').trim();
  if (!text) return '';
  const retMatch = text.match(/^returned-frames\/([0-9a-f]{32})\.jpg$/);
  if (retMatch) return `/api/footage/returned-frame/${retMatch[1]}`;
  if (text.startsWith('/api/footage/returned-frame/')) return text;
  if (text.startsWith('/api/footage/frame/')) return withFrameWidth(text, width);
  if (/^\/(?![\\/])/.test(text) || /^https?:\/\//i.test(text) || /^data:image\//i.test(text)) {
    return text;
  }
  return '';
}

function returnedFrameUrl(raw, returnId = '') {
  const text = String(raw || '').trim();
  const safe = safeFrameUrl(text, 960);
  if (safe) return safe;
  const rid = String(returnId || '').trim();
  if (RETURN_ID_RE.test(rid)) return `/api/footage/returned-frame/${rid}`;
  return '';
}

function iconSvg(name, cls = 'md-ic') {
  if (name === 'download') {
    return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5M12 15V3"/></svg>`;
  }
  if (name === 'arrow') {
    return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg>`;
  }
  if (name === 'chevron') {
    return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>`;
  }
  return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8.5" cy="9.5" r="1.5"/><path d="m21 16-5-5-11 9"/></svg>`;
}

function defaultLocalTools() {
  return LOCAL_TOOL_META.map(m => ({
    id: m.id,
    on: m.defaultOn,
    amount: m.defaultAmount,
    available: true,
    why: null,
  }));
}

function cloneLocalTools(list) {
  return (Array.isArray(list) ? list : []).map(item => ({...item}));
}

function normalizeLocalTools(raw) {
  const byId = new Map();
  for (const item of Array.isArray(raw) ? raw : []) {
    if (item && typeof item.id === 'string') byId.set(item.id, item);
  }
  return LOCAL_TOOL_META.map(m => {
    const found = byId.get(m.id);
    if (!found) {
      return {id: m.id, on: m.defaultOn, amount: m.defaultAmount, available: true, why: null};
    }
    const amt = m.hasAmount
      ? Math.max(0, Math.min(100, Math.round(Number.isFinite(Number(found.amount)) ? Number(found.amount) : m.defaultAmount)))
      : null;
    return {
      id: m.id,
      on: Boolean(found.on),
      amount: amt,
      available: found.available !== false,
      why: typeof found.why === 'string' && found.why.trim() ? found.why.trim() : null,
    };
  });
}

function formatBytesShort(numBytes) {
  const n = Math.max(0, Number(numBytes) || 0);
  if (n >= 1024 ** 3) return `${(n / (1024 ** 3)).toFixed(1)} GB`;
  if (n >= 1024 ** 2) return `${(n / (1024 ** 2)).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${Math.round(n)} 字节`;
}

function loadToolsOpenPref() {
  try {
    return localStorage.getItem(TOOLS_OPEN_KEY) === '1';
  } catch (err) {
    console.warn('mend-tools-open read failed', err);
    return false;
  }
}

function saveToolsOpenPref(open) {
  try {
    localStorage.setItem(TOOLS_OPEN_KEY, open ? '1' : '0');
  } catch (err) {
    console.warn('mend-tools-open write failed', err);
  }
}

function buildAutofixCheckLines(checkData) {
  if (!checkData || typeof checkData !== 'object') {
    return {lines: [], allBlocked: false, noSpace: false};
  }
  const items = Array.isArray(checkData.items) ? checkData.items : [];
  const whyCounts = new Map();
  const noteCounts = new Map();
  for (const it of items) {
    if (!it || typeof it !== 'object') continue;
    if (!it.ok && typeof it.why === 'string' && it.why.trim()) {
      const w = it.why.trim();
      whyCounts.set(w, (whyCounts.get(w) || 0) + 1);
    }
    const seenNotes = new Set();
    for (const rawNote of Array.isArray(it.notes) ? it.notes : []) {
      const text = typeof rawNote === 'string' ? rawNote.trim() : '';
      if (!text || seenNotes.has(text)) continue;
      seenNotes.add(text);
      noteCounts.set(text, (noteCounts.get(text) || 0) + 1);
    }
  }
  const lines = [];
  for (const [note, count] of noteCounts.entries()) {
    lines.push({text: `${count} 个${note}`, tone: 'warn'});
  }
  for (const [why, count] of whyCounts.entries()) {
    lines.push({text: `${count} 个${why}`, tone: 'warn'});
  }
  const needBytes = Number(checkData.needBytes);
  const freeBytes = Number(checkData.freeBytes);
  const noSpace = Number.isFinite(needBytes) && Number.isFinite(freeBytes) && needBytes > 0 && freeBytes < needBytes;
  if (noSpace) {
    lines.push({text: `磁盘空间不够，还差 ${formatBytesShort(needBytes - freeBytes)}`, tone: 'err'});
  }
  const allBlocked = items.length > 0 && items.every(it => !it?.ok);
  return {lines, allBlocked, noSpace};
}

function softwareText(returned) {
  const sw = typeof returned?.software === 'string' && returned.software.trim() ? returned.software.trim() : '';
  const act = typeof returned?.action === 'string' && returned.action.trim() ? returned.action.trim() : '';
  if (!sw) return '哪个软件没认出来';
  return act ? `${sw}，${act}` : sw;
}

function evidenceText(evidence) {
  const list = Array.isArray(evidence) ? evidence : [];
  if (list.includes('human')) return '你选的';
  if (list.includes('local')) return '在这台电脑上修的';
  const hasName = list.includes('name');
  const hasTime = list.includes('time');
  const hasPic = list.includes('picture');
  if (hasName && hasTime && hasPic) return '名字、时间和画面都对得上';
  if (hasName && hasTime) return '名字和时间都对得上';
  if (hasName && hasPic) return '名字和画面都对得上';
  if (hasTime && hasPic) return '时间和画面都对得上';
  if (hasName) return '名字一样';
  if (hasTime) return '时间对得上';
  if (hasPic) return '画面对得上';
  return '';
}

function usageShortText(pair) {
  const used = Array.isArray(pair?.usedIn) ? pair.usedIn : [];
  const unreadable = Array.isArray(pair?.usedInUnreadable) ? pair.usedInUnreadable : [];
  let base = '还没用过';
  if (used.length === 1) base = `用在「${used[0].title || '这件作品'}」`;
  else if (used.length > 1) base = `用在「${used[0].title || '这件作品'}」等 ${used.length} 件`;
  if (unreadable.length > 0) {
    const first = unreadable[0];
    const extra = unreadable.length > 1 ? `等 ${unreadable.length} 件` : '';
    base += ` · 「${first}」${extra}没读到，不知道用没用`;
  }
  return base;
}

function usageDetailText(pair) {
  const used = Array.isArray(pair?.usedIn) ? pair.usedIn : [];
  const unreadable = Array.isArray(pair?.usedInUnreadable) ? pair.usedInUnreadable : [];
  const swapped = pair?.state === 'swapped';
  let text = used.length === 0
    ? (swapped ? '还没用在作品里，找素材先出这一张' : '还没用在作品里，换上以后找素材先出这一张')
    : used.length === 1
      ? `「${used[0].title || '这件作品'}」用着它，${swapped ? '已经跟着变了' : '换上以后跟着变'}`
      : `「${used[0].title || '这件作品'}」等 ${used.length} 件作品用着它，${swapped ? '已经跟着变了' : '换上以后跟着变'}`;
  if (unreadable.length > 0) {
    text += `；「${unreadable[0]}」没读到，不知道用没用`;
  }
  if (pair?.needsRelink) {
    text += '；格式不一样，要在剪辑软件里换一下';
  }
  return text;
}

function pairDisplayTitle(pair) {
  return pair?.original?.title || pair?.original?.fileName || pair?.returned?.name || '修好的文件';
}

function pairSortRank(pair) {
  const st = pair?.state;
  return (st === 'unsure' || st === 'unknown') ? 0 : 1;
}

function formatHistoryTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const parts = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Taipei',
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).formatToParts(d);
  const pick = type => parts.find(p => p.type === type)?.value || '';
  return `${pick('month')} 月 ${pick('day')} 日 ${pick('hour')}:${pick('minute')}`;
}

async function ensureCsrfToken() {
  if (session.csrfToken) return session.csrfToken;
  if (!session.csrfPromise) {
    session.csrfPromise = fetch('/api/bootstrap', {
      mode: 'same-origin',
      credentials: 'same-origin',
      headers: {Accept: 'application/json'},
    })
      .then(res => res.json().catch(() => null))
      .then(data => {
        const tok = data?.csrfToken || '';
        if (tok) session.csrfToken = tok;
        return tok;
      })
      .catch(() => '')
      .finally(() => { session.csrfPromise = null; });
  }
  return session.csrfPromise;
}

// Run a non-abortable match call so uploads finishing after leaving the screen still get matched.
async function triggerMatchPersistent(returnIds) {
  const ids = [...new Set((returnIds || []).filter(Boolean))];
  if (!ids.length) return null;
  const res = await request('/api/desk/run/footage.mend.match', {
    method: 'POST',
    body: {returnIds: ids},
  });
  const jobId = res?.data?.jobId || '';
  if (jobId) {
    upsertJob({
      jobId,
      kind: 'match',
      step: `正在认图（一共 ${ids.length} 个）`,
      done: 0,
      total: ids.length,
      canStop: true,
      pairIds: [],
      swapId: '',
      label: `正在认 ${ids.length} 个修好的文件`,
    });
    notifySession();
  }
  return res?.data || null;
}

async function startUpload(entry) {
  entry.status = 'uploading';
  entry.error = '';
  entry.loaded = 0;
  entry.returnId = entry.returnId || randomHex32();
  notifySession();

  const csrfToken = await ensureCsrfToken();
  const xhr = new XMLHttpRequest();
  xhr.open('POST', '/api/footage/returned', true);
  xhr.setRequestHeader('Accept', 'application/json');
  xhr.setRequestHeader('Content-Type', 'application/octet-stream');
  xhr.setRequestHeader('X-File-Name', encodeURIComponent(entry.name));
  xhr.setRequestHeader('X-Return-Id', entry.returnId);
  if (entry.projectId) xhr.setRequestHeader('X-Project-Id', entry.projectId);
  if (csrfToken) xhr.setRequestHeader('X-Content-OS-CSRF', csrfToken);

  xhr.upload.onprogress = evt => {
    if (evt.lengthComputable) {
      entry.loaded = evt.loaded;
      entry.bytes = evt.total;
      notifySession('upload-progress');
    }
  };

  const fail = msg => {
    entry.status = 'error';
    entry.error = msg || '没传完，再传一次';
    notifySession();
  };

  xhr.onerror = () => fail('没传完，再传一次');
  xhr.onabort = () => fail('没传完，再传一次');
  xhr.onload = async () => {
    let payload = null;
    try { payload = JSON.parse(xhr.responseText || 'null'); } catch { payload = null; }
    if (xhr.status < 200 || xhr.status >= 300 || payload?.ok === false) {
      const msg = typeof payload?.error?.message === 'string' && payload.error.message.trim()
        ? payload.error.message.trim()
        : '没传完，再传一次';
      fail(msg);
      return;
    }
    const rid = payload?.data?.returnId || entry.returnId;
    entry.returnId = rid;
    entry.loaded = entry.bytes || entry.loaded;
    entry.status = 'matching';
    notifySession();
    try {
      await triggerMatchPersistent([rid]);
      entry.status = 'done';
      notifySession();
    } catch (err) {
      entry.status = 'error';
      entry.error = toldOr(err, '传好了，但没开始认图，点再传一次试试');
      notifySession();
    }
  };

  xhr.send(entry.file);
}

function enqueueFiles(fileList, projectId) {
  const files = [...(fileList || [])].filter(f => f && typeof f.name === 'string');
  for (const file of files) {
    const entry = {
      id: randomHex32(),
      returnId: randomHex32(),
      name: file.name,
      bytes: file.size || 0,
      loaded: 0,
      status: 'uploading',
      file,
      folder: '',
      incoming: false,
      projectId: projectId || null,
      error: '',
    };
    session.uploads.push(entry);
    void startUpload(entry);
  }
  notifySession();
}

function parseDraftRowIds(draft) {
  const raw = Array.isArray(draft?.rowIds) ? draft.rowIds : [];
  const assetIds = [];
  const unarchivedIds = [];
  for (const item of raw) {
    const id = String(item || '').trim();
    if (!id) continue;
    if (id.startsWith('a-')) {
      const aid = id.slice(2);
      if (aid && !assetIds.includes(aid)) assetIds.push(aid);
    } else if (id.startsWith('u-')) {
      unarchivedIds.push(id);
    }
  }
  return {assetIds, unarchivedIds};
}

function thumbHtml(rawUrl, alt = '', cls = 'md-th') {
  const src = safeFrameUrl(rawUrl, 320);
  if (src) return `<span class="${cls}"><img src="${esc(src)}" alt="${esc(alt)}" loading="lazy"></span>`;
  return `<span class="${cls}">${iconSvg('image')}</span>`;
}

function projectTitleFromContext(ctx) {
  const fromDesk = ctx?.title || ctx?.projectTitle || ctx?.workspaceLabel || '';
  if (fromDesk && fromDesk !== '项目') return String(fromDesk);
  return '';
}

function renderJobBars(jobs, stoppingIds) {
  if (!jobs.length) return '';
  return jobs.map(job => {
    const done = Number.isFinite(job.done) ? job.done : null;
    const total = Number.isFinite(job.total) && job.total > 0 ? job.total : null;
    const label = job.step || job.label || '正在处理';
    const hasCountInLabel = job.kind === 'autofix' && label.includes('一共');
    const countText = !hasCountInLabel && done != null && total != null ? `（${done} / ${total}）` : '';
    const stopping = stoppingIds.has(job.jobId);
    const subPct = Number.isFinite(job.percent) ? Math.max(0, Math.min(100, job.percent)) : 0;
    const pct = total != null
      ? Math.max(job.kind === 'autofix' ? 6 : 0, Math.min(100, Math.round((((done || 0) + (subPct / 100)) / total) * 100)))
      : 0;
    return `<div class="md-job" role="status" data-md-job-bar="${esc(job.jobId)}" data-md-job-kind="${esc(job.kind || '')}">
      <span class="md-job-main">
        <span class="ty-note">${esc(label)}${esc(countText)}</span>
        ${total != null ? `<span class="md-job-track" data-md-job-track><i data-md-pct="${pct}"></i></span>` : ''}
      </span>
      ${job.canStop ? `<button class="btn ty-note sm" type="button" data-md-stop="${esc(job.jobId)}"${stopping ? ' disabled' : ''}>${stopping ? '正在停下' : '停下'}</button>` : ''}
    </div>`;
  }).join('');
}

export async function mount(ctx) {
  ensureHeadStyles();
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(STYLES);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];

  const root = ctx.root;
  const projectId = ctx.projectId || null;
  const {assetIds: draftAssetIds, unarchivedIds: draftUnarchivedIds} = parseDraftRowIds(ctx.draft);
  const projectTitle = projectTitleFromContext(ctx);
  if (!session.listSince) session.listSince = new Date(Date.now() - 60000).toISOString();

  let disposed = false;
  let loadSeq = 0;
  let historySeq = 0;
  let toolsLoadSeq = 0;
  let toolsSaveSeq = 0;
  let checkSeq = 0;
  let listInFlight = false;
  const jobPollInFlightIds = new Set();
  const stoppingJobIds = new Set();

  const state = {
    loading: true,
    loadError: '',
    worksUnreadable: false,
    pairs: [],
    todo: [],
    extraDraftAssets: new Map(), // assetId -> {assetId, title, frame, why, note, readError}
    skippedFixedDraftIds: new Set(),
    fixedDraftOriginalMap: new Map(), // repairedAssetId -> originalAssetId
    removedDraftIds: new Set(),
    swappedCount: 0,
    revision: 0,
    selectedPairId: '',
    splitPct: 50,
    historyByAsset: new Map(),
    historyErrorByAsset: new Map(),
    apps: {wink: true, meitu: true},
    appsLoaded: false,
    appsNotice: '',
    outNotice: '',
    outNoticeTone: 'ok',
    checkedTodo: new Set(draftAssetIds),
    checkedInitialized: false,
    pairErrors: new Map(), // pairId -> string
    pairNotes: new Map(),  // pairId -> string
    headerError: '',
    busyPairs: new Set(),
    busyOpen: false,
    tools: defaultLocalTools(),
    committedTools: defaultLocalTools(),
    toolsLoaded: false,
    toolsLoadError: '',
    toolsSaveError: '',
    toolsOpen: loadToolsOpenPref(),
    checkResult: null,
    checkError: '',
    autofixError: '',
    autofixStarting: false,
    todoFailedWhy: new Map(), // assetId -> string
  };

  function orderedPairs() {
    return [...state.pairs].sort((a, b) => pairSortRank(a) - pairSortRank(b));
  }

  function currentPair() {
    const list = orderedPairs();
    if (!list.length) return null;
    const found = list.find(p => p.pairId === state.selectedPairId);
    if (found) return found;
    const preferred = list.find(p => p.state === 'ready') || list[0];
    state.selectedPairId = preferred.pairId;
    return preferred;
  }

  function swappedOriginalAssetIds() {
    const ids = new Set();
    for (const p of state.pairs) {
      if (p?.state === 'swapped' && p.original?.assetId) ids.add(String(p.original.assetId));
    }
    return ids;
  }

  function swappedRepairedAssetIds() {
    const ids = new Set();
    for (const p of state.pairs) {
      if (p?.state === 'swapped' && p.repairedAssetId) ids.add(String(p.repairedAssetId));
    }
    return ids;
  }

  function localFixedAssetIds() {
    const ids = new Set();
    for (const p of state.pairs) {
      if (
        (p?.state === 'ready' || p?.state === 'swapped')
        && Array.isArray(p.evidence)
        && p.evidence.includes('local')
        && p.original?.assetId
      ) {
        ids.add(String(p.original.assetId));
      }
    }
    return ids;
  }

  function isRepairedAssetRecord(asset) {
    if (!asset || typeof asset !== 'object') return false;
    const latest = (Array.isArray(asset.versions) && asset.versions.length ? asset.versions[asset.versions.length - 1] : null) || {};
    const origRef = latest.originalAssetId || asset.originalAssetId;
    const partRef = latest.part ?? asset.part;
    if (origRef && partRef == null) return true;
    const locs = Array.isArray(latest.locations) ? latest.locations : (Array.isArray(asset.locations) ? asset.locations : []);
    return locs.some(l => l && l.kind === 'repaired') && partRef == null;
  }

  function pruneDraftAssets() {
    const existing = new Set(state.todo.map(t => t.assetId));
    const swappedOrig = swappedOriginalAssetIds();
    const swappedRep = swappedRepairedAssetIds();
    const localFixed = localFixedAssetIds();
    for (const aid of [...state.extraDraftAssets.keys()]) {
      if (
        existing.has(aid)
        || swappedOrig.has(aid)
        || swappedRep.has(aid)
        || localFixed.has(aid)
        || state.skippedFixedDraftIds.has(aid)
        || state.removedDraftIds.has(aid)
      ) {
        state.extraDraftAssets.delete(aid);
      }
    }
    for (const aid of [...state.skippedFixedDraftIds]) {
      const origRef = state.fixedDraftOriginalMap.get(aid);
      if (existing.has(aid) || (origRef && existing.has(origRef))) {
        state.skippedFixedDraftIds.delete(aid);
        state.fixedDraftOriginalMap.delete(aid);
        if (!existing.has(aid)) state.removedDraftIds.add(aid);
      }
    }
  }

  function allSelectedDraftsFixed() {
    if (!draftAssetIds.length) return false;
    const existing = new Set(state.todo.map(t => t.assetId));
    if (draftAssetIds.some(aid => existing.has(aid) || state.extraDraftAssets.has(aid))) return false;
    return draftAssetIds.every(aid => state.skippedFixedDraftIds.has(aid));
  }

  function orderedTodo() {
    const byId = new Map();
    const localFixed = localFixedAssetIds();
    for (const item of state.todo) {
      if (!localFixed.has(item.assetId)) byId.set(item.assetId, item);
    }
    const swappedOrig = swappedOriginalAssetIds();
    const swappedRep = swappedRepairedAssetIds();
    const front = [];
    for (const aid of draftAssetIds) {
      if (byId.has(aid)) {
        front.push(byId.get(aid));
        byId.delete(aid);
      } else if (
        state.extraDraftAssets.has(aid)
        && !swappedOrig.has(aid)
        && !swappedRep.has(aid)
        && !localFixed.has(aid)
        && !state.skippedFixedDraftIds.has(aid)
      ) {
        front.push(state.extraDraftAssets.get(aid));
      }
    }
    return [...front, ...byId.values()];
  }

  function selectedTodoIds() {
    const todo = orderedTodo();
    return todo.filter(t => state.checkedTodo.has(t.assetId)).map(t => t.assetId);
  }

  function anyUsableToolOn() {
    return state.tools.some(t => t.on && t.available !== false);
  }

  function returnedPreviewUrl(pair) {
    return returnedFrameUrl(pair?.returned?.frame, pair?.returned?.returnId);
  }

  function activeBatchUndoItems() {
    const swappedByPair = new Map(
      state.pairs.filter(p => p.state === 'swapped' && p.swapId).map(p => [p.pairId, p])
    );
    return session.lastSwapBatch
      .filter(item => item?.pairId && item?.swapId && swappedByPair.get(item.pairId)?.swapId === item.swapId);
  }

  function visibleUploads() {
    return session.uploads.filter(u => u.status === 'uploading' || u.status === 'matching' || u.status === 'error');
  }

  function renderUploadsSection() {
    const items = visibleUploads();
    if (!items.length) return '';
    return `<div class="md-uploads" data-md-uploads>${items.map(u => {
      const pct = u.bytes > 0 ? Math.min(100, Math.round((u.loaded / u.bytes) * 100)) : 0;
      const isErr = u.status === 'error';
      const isIncoming = Boolean(u.incoming);
      const nameText = isIncoming && isErr ? `「${u.name}」没收进来` : u.name;
      const stat = isErr
        ? esc(u.error || (isIncoming ? '没收进来，再试一次' : '没传完，再传一次'))
        : u.status === 'matching'
          ? (isIncoming ? '收好了，正在认图' : '传好了，正在认图')
          : `传到 ${pct}%`;
      const btnText = isIncoming ? '再试一次' : '再传一次';
      return `<div class="md-up${isErr ? ' md-up-err' : ''}" data-md-upload-id="${esc(u.id)}">
        <span class="md-up-name ty-body">${esc(nameText)}</span>
        ${isErr ? '' : `<span class="md-up-bar" data-md-pct="${pct}"><i></i></span>`}
        <span class="md-up-stat ty-note">${stat}</span>
        ${isErr ? `<button class="btn ty-note sm" type="button" data-md-retry-upload="${esc(u.id)}">${btnText}</button>` : ''}
      </div>`;
    }).join('')}</div>`;
  }

  function renderWhoCard(pair) {
    const isUnknown = pair.state === 'unknown';
    const sw = typeof pair.returned?.software === 'string' && pair.returned.software.trim()
      ? `${pair.returned.software.trim()}存的`
      : '哪个软件没认出来';
    const desc = isUnknown
      ? `${sw}，没找到相近的原片`
      : `${sw}，名字和时间也变了`;
    const cands = isUnknown ? [] : (Array.isArray(pair.candidates) ? pair.candidates.slice(0, 3) : []);
    const busy = state.busyPairs.has(pair.pairId);
    const errMsg = state.pairErrors.get(pair.pairId) || pair.undoError || '';
    const retImg = returnedPreviewUrl(pair);
    return `<div class="md-who" data-md-guess="${esc(pair.pairId)}" data-pair-state="${esc(pair.state)}">
      ${thumbHtml(retImg, pair.returned?.name || '修好的文件')}
      <div>
        <b class="ty-row-title">${isUnknown ? '没认出是哪一张修的' : '这张是哪一张修的？'}</b>
        <small class="md-pp ty-note">${esc(desc)}</small>
      </div>
      ${cands.length ? `<div class="md-cand" role="group" aria-label="像这几张里的哪一张">${cands.map(c =>
        `<button type="button" data-md-cand="${esc(c.assetId)}" data-md-pair="${esc(pair.pairId)}"${busy ? ' disabled' : ''}>
          ${thumbHtml(c.frame, c.title || '')}
          <span class="ty-body">${esc(c.title || c.assetId)}</span>
        </button>`).join('')}</div>` : ''}
      <button class="btn ty-note bare sm" type="button" data-md-none="${esc(pair.pairId)}"${busy ? ' disabled' : ''}>${cands.length ? '都不是' : '当成新素材'}</button>
      ${errMsg ? `<p class="md-who-err ty-note" role="alert">${esc(errMsg)}</p>` : ''}
    </div>`;
  }

  function renderPairRow(pair, selectedId) {
    const isSwapped = pair.state === 'swapped';
    const isNew = pair.state === 'new';
    const isReady = pair.state === 'ready';
    const isSelected = pair.pairId === selectedId;
    const busy = state.busyPairs.has(pair.pairId) || hasJobKind('swap');
    const title = pairDisplayTitle(pair);
    const origThumb = pair.original?.frame || '';
    const retThumb = returnedPreviewUrl(pair);
    const ev = evidenceText(pair.evidence);
    const useTxt = usageShortText(pair);
    const errMsg = state.pairErrors.get(pair.pairId) || pair.undoError || '';
    const noteMsg = state.pairNotes.get(pair.pairId) || (pair.needsRelink ? '格式不一样，要在剪辑软件里换一下' : '');
    const rightHtml = isReady
      ? `<button class="btn ty-note sm" type="button" data-md-swap="${esc(pair.pairId)}"${busy ? ' disabled' : ''}>换上</button>`
      : isSwapped
        ? `<span class="md-done-lbl">换好了</span>`
        : isNew
          ? `<span class="md-new-lbl ty-note">当成新素材</span>`
          : '';
    return `<li class="md-pair${isSwapped ? ' md-done' : ''}" data-pair-id="${esc(pair.pairId)}" data-pair-state="${esc(pair.state)}">
      <button type="button" class="md-pr" aria-pressed="${isSelected ? 'true' : 'false'}" data-md-select="${esc(pair.pairId)}">
        ${thumbHtml(origThumb || retThumb, '')}
        ${iconSvg('arrow', 'md-ic md-to')}
        ${thumbHtml(retThumb || origThumb, '')}
        <span class="md-tx">
          <span class="ty-row-title">${esc(title)}</span>
          <span class="ty-note">${esc(softwareText(pair.returned))}</span>
        </span>
        <span class="md-tx md-how">
          ${ev ? `<span class="ty-note">${esc(ev)}</span>` : ''}
          <span class="ty-note${pair.usedInUnreadable?.length ? ' md-warn-txt' : ''}">${esc(useTxt)}</span>
        </span>
      </button>
      <div class="md-pair-acts">${rightHtml}</div>
      ${noteMsg ? `<p class="md-pair-note ty-note">${esc(noteMsg)}</p>` : ''}
      ${errMsg ? `<p class="md-pair-err ty-note" role="alert">${esc(errMsg)}</p>` : ''}
    </li>`;
  }

  function renderCompareAside(pair) {
    if (!pair) return '';
    const origUrl = safeFrameUrl(pair.original?.frame, 960);
    const retUrl = returnedPreviewUrl(pair);
    const hasOriginal = Boolean(pair.original?.assetId || origUrl);
    const beforeImg = origUrl || retUrl;
    const afterImg = retUrl || origUrl;
    const title = pairDisplayTitle(pair);
    const assetId = pair.original?.assetId || '';
    const histErr = assetId ? state.historyErrorByAsset.get(assetId) || '' : '';
    const hist = assetId ? state.historyByAsset.get(assetId) : null;
    const undoBusy = hasJobKind('undo');
    let historyHtml = '';
    if (histErr) {
      historyHtml = `<p class="md-pp ty-note md-his-err" role="alert" data-md-history-error>${esc(histErr)}</p>`;
    } else if (Array.isArray(hist) && hist.length) {
      const historyItems = hist.map(h => {
        const act = typeof h.action === 'string' ? h.action.trim() : '';
        const note = act && act !== '外部修图' ? act : formatHistoryTime(h.at);
        return {
          title: h.software || '拍下来的原片',
          note,
        };
      });
      historyHtml = `<ol class="md-his">${historyItems.map(h =>
        `<li><b class="ty-row-title">${esc(h.title)}</b>${h.note ? `<small class="md-pp ty-note">${esc(h.note)}</small>` : ''}</li>`
      ).join('')}</ol>`;
    }
    const singleUndoHtml = pair.state === 'swapped' && pair.swapId
      ? `<button class="btn ty-note bare sm md-his-undo" type="button" data-md-undo="${esc(pair.swapId)}" data-md-undo-pair="${esc(pair.pairId)}"${undoBusy ? ' disabled' : ''}>撤回这一个</button>`
      : '';
    const mediaHtml = hasOriginal
      ? `<section class="md-ba" data-design-id="mend-compare">
        <div class="md-bai" data-md-bai data-md-at="${state.splitPct}">
          <span class="md-old">${beforeImg ? `<img src="${esc(beforeImg)}" alt="修前">` : iconSvg('image')}</span>
          <span class="md-new">${afterImg ? `<img src="${esc(afterImg)}" alt="修后">` : iconSvg('image')}</span>
          <b aria-hidden="true"></b>
          <small class="md-tc md-l ty-label">修前</small>
          <small class="md-tc ty-label">修后</small>
        </div>
        <label class="md-bar">
          <span class="md-sr ty-note">拖动比较修前修后</span>
          <input type="range" min="0" max="100" value="${state.splitPct}" data-md-split aria-label="拖动比较修前修后">
        </label>
      </section>`
      : `<section class="md-ba" data-design-id="mend-compare">
        <div class="md-bai md-single">
          <span class="md-single-img">${afterImg ? `<img src="${esc(afterImg)}" alt="修好的图">` : iconSvg('image')}</span>
        </div>
      </section>`;
    const detailLine = hasOriginal ? usageDetailText(pair) : '还不知道是哪一张修的';
    return `<aside class="md-box md-cmp">
      ${mediaHtml}
      <div class="md-pad" data-design-id="mend-history">
        <h3 class="ty-card-title" data-md-name>${esc(title)}</h3>
        <small class="md-pp ty-note" data-md-used>${esc(detailLine)}</small>
        ${historyHtml}
        ${singleUndoHtml}
      </div>
    </aside>`;
  }

  function renderTodoSection() {
    const todo = orderedTodo();
    if (!todo.length && !draftUnarchivedIds.length) return '';
    const shakyCount = todo.filter(t => t.why === 'shaky').length;
    const otherItems = todo.filter(t => t.why !== 'shaky');
    const summaryParts = [];
    if (shakyCount) summaryParts.push(`${shakyCount} 个画面抖`);
    if (otherItems.length) {
      const reasons = [...new Set(otherItems.map(t => (typeof t.note === 'string' ? t.note.trim() : '')).filter(Boolean))];
      if (reasons.length > 0 && reasons.length <= 2 && !reasons.includes('要修')) {
        summaryParts.push(`${otherItems.length} 个${reasons.join('或')}`);
      } else {
        summaryParts.push(`${otherItems.length} 个要修`);
      }
    }
    const summary = summaryParts.length
      ? `${summaryParts.join('，')}。选好打开，修完存回来会自动接上`
      : '没有待修的归档素材';

    const missingApps = [];
    if (state.appsLoaded && !state.apps.wink) missingApps.push('Wink');
    if (state.appsLoaded && !state.apps.meitu) missingApps.push('美图秀秀');
    const missingLine = missingApps.length
      ? `没装 ${missingApps.join('、')}，点「在访达里看」找副本`
      : '';
    const winkLabel = state.appsLoaded && !state.apps.wink ? '在访达里看' : '用 Wink 打开';
    const meituLabel = state.appsLoaded && !state.apps.meitu ? '在访达里看' : '用美图秀秀打开';
    const winkTarget = state.appsLoaded && !state.apps.wink ? 'finder' : 'wink';
    const meituTarget = state.appsLoaded && !state.apps.meitu ? 'finder' : 'meitu';
    const showSeparateFinder = !(winkTarget === 'finder' && meituTarget === 'finder');
    const selectedCount = [...state.checkedTodo].filter(id => todo.some(t => t.assetId === id)).length;
    const openDisabled = state.busyOpen || selectedCount === 0;
    const noteText = state.outNotice || state.appsNotice || missingLine;
    const noteCls = state.outNotice && state.outNoticeTone === 'ok' ? 'md-oh-ok' : 'md-oh-note';
    const allFixed = allSelectedDraftsFixed();

    return `<section class="md-box md-outs" data-design-id="mend-out">
      <div class="md-oh">
        <div>
          <h3 class="ty-card-title">还没修的 ${todo.length} 个</h3>
          <small class="md-pp ty-note">${esc(summary)}</small>
          ${allFixed ? '<small class="md-pp md-all-fixed ty-note" data-md-all-fixed>选的都修好了</small>' : ''}
          ${draftUnarchivedIds.length ? `<small class="md-pp ty-note">没归档的 ${draftUnarchivedIds.length} 个先去整理台归档 <button class="btn ty-note bare sm" type="button" data-md-go="inbox">去整理台</button></small>` : ''}
        </div>
        <div class="md-oh-right">
          ${noteText ? `<small class="${noteCls} ty-note" data-md-out-note>${esc(noteText)}</small>` : ''}
          <div class="md-acts">
            <button class="btn ty-note sm" type="button" data-md-open="${winkTarget}" data-md-open-want="wink"${openDisabled ? ' disabled' : ''}>${esc(winkLabel)}</button>
            ${!(winkTarget === 'finder' && meituTarget === 'finder')
              ? `<button class="btn ty-note sm" type="button" data-md-open="${meituTarget}" data-md-open-want="meitu"${openDisabled ? ' disabled' : ''}>${esc(meituLabel)}</button>`
              : ''}
            ${showSeparateFinder && winkTarget !== 'finder' && meituTarget !== 'finder'
              ? `<button class="btn ty-note bare sm" type="button" data-md-open="finder" data-md-open-want="finder"${openDisabled ? ' disabled' : ''}>在访达里看</button>`
              : ''}
          </div>
        </div>
      </div>
      ${todo.length ? `<ul class="md-outl">${todo.map(item => {
        const checked = state.checkedTodo.has(item.assetId);
        const whyLabel = item.why === 'shaky' ? '画面抖' : (item.note || '要修');
        const itemErr = state.todoFailedWhy.get(item.assetId) || item.readError || '';
        return `<li data-md-todo-item="${esc(item.assetId)}"><label>
          ${thumbHtml(item.frame, '')}
          <input type="checkbox" data-md-todo="${esc(item.assetId)}"${checked ? ' checked' : ''} aria-label="选中：${esc(item.title)}">
          <span class="ty-body">${esc(item.title)}</span>
          <span class="ty-note">${esc(whyLabel)}</span>
          ${itemErr ? `<span class="md-todo-err ty-note" role="alert" data-md-todo-err="${esc(item.assetId)}">${esc(itemErr)}</span>` : ''}
        </label></li>`;
      }).join('')}</ul>` : ''}
    </section>`;
  }

  function renderLocalToolsSection() {
    const todo = orderedTodo();
    const selectedIds = selectedTodoIds();
    const selectedCount = selectedIds.length;
    const totalTodo = todo.length;
    const anyOn = anyUsableToolOn();
    const autofixRunning = hasJobKind('autofix');
    const checkSummary = buildAutofixCheckLines(state.checkResult);

    let actionLabel = '先在上面勾几个';
    if (selectedCount === 0) {
      actionLabel = '先在上面勾几个';
    } else if (!anyOn) {
      actionLabel = '先开一样';
    } else if (selectedCount === totalTodo && totalTodo > 1) {
      actionLabel = `${selectedCount} 个都自动修`;
    } else {
      actionLabel = `自动修这 ${selectedCount} 个`;
    }

    const buttonDisabled = Boolean(state.toolsLoadError)
      || state.autofixStarting
      || autofixRunning
      || selectedCount === 0
      || !anyOn
      || checkSummary.allBlocked
      || checkSummary.noSpace;

    const noteLines = [];
    if (state.toolsLoadError) {
      noteLines.push({text: state.toolsLoadError, tone: 'err'});
    } else {
      if (state.autofixError) {
        noteLines.push({text: state.autofixError, tone: 'err'});
      }
      if (state.checkError) {
        noteLines.push({text: state.checkError, tone: 'warn'});
      } else {
        for (const ln of checkSummary.lines) noteLines.push(ln);
      }
      if (autofixRunning && !noteLines.length) {
        noteLines.push({text: '正在修，等这一批修完或停下再试', tone: 'warn'});
      } else if (selectedCount === 0 && !noteLines.length) {
        noteLines.push({text: '在上面「还没修的」里勾几个就能修', tone: 'warn'});
      } else if (!anyOn && !noteLines.length) {
        noteLines.push({text: '在左边先打开至少一样修复项', tone: 'warn'});
      }
    }

    const toolsById = new Map(state.tools.map(t => [t.id, t]));
    const rowsHtml = LOCAL_TOOL_META.map(meta => {
      const tool = toolsById.get(meta.id) || {
        id: meta.id, on: meta.defaultOn, amount: meta.defaultAmount, available: true, why: null,
      };
      const unavailable = tool.available === false;
      const disabled = unavailable || Boolean(state.toolsLoadError);
      const noteText = unavailable ? (tool.why || meta.note) : meta.note;
      const amt = meta.hasAmount ? Math.max(0, Math.min(100, Math.round(Number(tool.amount) || 0))) : null;
      const checked = !unavailable && Boolean(tool.on);
      const sliderHtml = meta.hasAmount
        ? `<div class="md-amt" role="slider" tabindex="${disabled ? '-1' : '0'}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${amt}" aria-label="${esc(`${meta.label}，强度 ${amt}`)}"${disabled ? ' aria-disabled="true"' : ''} data-md-amt="${esc(meta.id)}" data-md-amt-label="${esc(meta.label)}"><i data-md-v="${amt}"></i></div>`
        : '';
      return `<li data-md-tool="${esc(meta.id)}">
        <div>
          <span class="ty-body">${esc(meta.label)}</span>
          ${noteText ? `<small class="ty-note" data-md-tool-note="${esc(meta.id)}">${esc(noteText)}</small>` : ''}
        </div>
        ${sliderHtml}
        <button class="md-sw" type="button" role="switch" aria-checked="${checked ? 'true' : 'false'}" aria-label="${esc(meta.label)}" data-md-sw="${esc(meta.id)}"${disabled ? ' disabled' : ''}></button>
      </li>`;
    }).join('');

    const toolsErrHtml = state.toolsLoadError
      ? `<div class="md-tools-err ty-note" role="alert" data-md-tools-error>
          <span>${esc(state.toolsLoadError)}</span>
          <button class="btn ty-note sm" type="button" data-md-tools-retry>再试一次</button>
        </div>`
      : (state.toolsSaveError
        ? `<div class="md-tools-err ty-note" role="alert" data-md-tools-error><span>${esc(state.toolsSaveError)}</span></div>`
        : '');

    const notesHtml = noteLines.length
      ? `<div class="md-here-notes" data-md-autofix-notes>${noteLines.map(ln =>
        `<span class="${ln.tone === 'err' ? 'md-here-err' : 'md-here-note'} ty-note"${ln.tone === 'err' ? ' role="alert"' : ''}>${esc(ln.text)}</span>`
      ).join('')}</div>`
      : '';

    return `<details class="md-here" data-design-id="mend-tools"${state.toolsOpen ? ' open' : ''}>
      <summary>
        <span>
          <span class="ty-row-title">小毛病在这台电脑上也能修</span>
          <small class="ty-note">调亮、变清晰、去噪点、防抖，不花钱</small>
        </span>
        ${iconSvg('chevron')}
      </summary>
      <div class="md-hereb">
        <div>
          <ul class="md-tls">${rowsHtml}</ul>
          ${toolsErrHtml}
        </div>
        <div class="md-here-side">
          <h3 class="ty-card-title" data-md-autofix-title>${esc(actionLabel)}</h3>
          <small class="ty-note">修完放到上面给你过目，原片不动</small>
          <div class="md-here-end">
            ${notesHtml}
            <button class="btn ty-body" type="button" data-md-autofix${buttonDisabled ? ' disabled' : ''}>${esc(actionLabel)}</button>
          </div>
        </div>
      </div>
    </details>`;
  }

  function applyDynamicStyles(scope = root) {
    scope.querySelectorAll('[data-md-pct]').forEach(el => {
      el.style.setProperty('--md-pct', `${el.getAttribute('data-md-pct') || '0'}%`);
    });
    scope.querySelectorAll('[data-md-at]').forEach(el => {
      el.style.setProperty('--md-at', `${el.getAttribute('data-md-at') || '50'}%`);
    });
    scope.querySelectorAll('[data-md-v]').forEach(el => {
      el.style.setProperty('--md-v', `${el.getAttribute('data-md-v') || '0'}%`);
    });
  }

  function updateUploadsDom() {
    const existing = root.querySelector('[data-md-uploads]');
    const html = renderUploadsSection();
    if (!existing) return;
    if (!html) {
      existing.remove();
      return;
    }
    const tpl = document.createElement('template');
    tpl.innerHTML = html;
    const next = tpl.content.firstElementChild;
    if (next) {
      existing.replaceWith(next);
      applyDynamicStyles(next);
    }
    root.querySelectorAll('[data-md-retry-upload]').forEach(btn => {
      btn.onclick = () => {
        const uid = btn.getAttribute('data-md-retry-upload');
        const entry = session.uploads.find(u => u.id === uid);
        if (!entry) return;
        if (entry.incoming) void retryIncomingUpload(entry);
        else if (entry.file) void startUpload(entry);
      };
    });
  }

  // 手按着条子拖的时候先不重画：重画会把条子换成新的，拖到一半就断，拖到的数也存不上。松手再补画。
  let dragHeld = false;
  let renderAfterDrag = false;
  function holdRenderWhileDragging() {
    if (dragHeld) return;
    dragHeld = true;
    const events = ['pointerup', 'pointercancel', 'blur'];
    const release = () => {
      events.forEach(name => window.removeEventListener(name, release));
      dragHeld = false;
      if (!renderAfterDrag) return;
      renderAfterDrag = false;
      render();
    };
    events.forEach(name => window.addEventListener(name, release));
  }

  function render(reason = 'full') {
    if (disposed) return;
    const hasUploads = Boolean(root.querySelector('[data-md-uploads]'));
    const nextUploads = visibleUploads().length > 0;
    if (reason === 'upload-progress' && hasUploads === nextUploads) {
      updateUploadsDom();
      return;
    }
    if (dragHeld) {
      renderAfterDrag = true;
      return;
    }
    const activeEl = document.activeElement;
    const keepFocusRange = activeEl?.hasAttribute?.('data-md-split');
    const keepFocusDrop = activeEl?.hasAttribute?.('data-md-choose-btn');
    const keepFocusAmt = activeEl?.getAttribute?.('data-md-amt') || '';
    const keepFocusSw = activeEl?.getAttribute?.('data-md-sw') || '';
    const keepFocusTodo = activeEl?.getAttribute?.('data-md-todo') || '';
    const keepFocusAutofix = activeEl?.hasAttribute?.('data-md-autofix');

    const crumb = projectTitle
      ? `<button class="ty-note" type="button" data-md-go="projects">项目</button><span aria-hidden="true">/</span><button class="ty-note" type="button" data-md-go="files">${esc(projectTitle)}</button>`
      : `<button class="ty-note" type="button" data-md-go="projects">项目</button>`;

    const headSub = state.worksUnreadable
      ? '在 Wink、美图秀秀里修好，放回来就行。原片一直留着。作品清单没读到，可能少算了同一组的作品'
      : '在 Wink、美图秀秀里修好，放回来就行。原片一直留着';

    const headHtml = `<header class="wf-head" data-design-id="mend-head">
      <div>
        <small class="wf-crumb ty-note">${crumb}</small>
        <h1 class="ty-page-title">修好的放进来</h1>
        <small class="md-pp ty-note">${esc(headSub)}</small>
      </div>
    </header>`;

    const dropHtml = `<section class="md-drop" data-design-id="mend-drop" data-md-dropzone>
      ${iconSvg('download')}
      <div>
        <b class="ty-row-title">把修好的拖进来</b>
        <small class="md-pp ty-note">手机上修的，隔空投送到这台电脑就行，会自己出现在下面</small>
      </div>
      <input type="file" multiple accept="${ACCEPT_EXTS}" hidden data-md-file-input>
      <button class="btn ty-body" type="button" data-md-choose-btn>选文件</button>
    </section>`;

    let bodyHtml = '';
    if (state.loading) {
      bodyHtml = stateBlock('loading', {screen: 'mend'});
    } else if (state.loadError) {
      const errDetail = state.loadError === '要修的没读到' ? '' : state.loadError;
      bodyHtml = `<section class="md-box md-empty-wrap">${stateBlock('error', {screen: 'mend', detail: errDetail})}</section>`;
    } else {
      const list = orderedPairs();
      const todo = orderedTodo();
      if (!list.length && !todo.length && !draftUnarchivedIds.length) {
        const allFixedHtml = allSelectedDraftsFixed()
          ? '<p class="md-pp md-all-fixed ty-note" data-md-all-fixed>选的都修好了</p>'
          : '';
        bodyHtml = `<section class="md-box md-empty-wrap">${allFixedHtml}${stateBlock('empty', {screen: 'mend'})}</section>`;
      } else {
        const readyPairs = list.filter(p => p.state === 'ready');
        const unsurePairs = list.filter(p => p.state === 'unsure' || p.state === 'unknown');
        const normalPairs = list.filter(p => p.state !== 'unsure' && p.state !== 'unknown');
        const swappedPairs = list.filter(p => p.state === 'swapped');
        const selected = currentPair();
        const swapJobRunning = hasJobKind('swap');
        const undoJobRunning = hasJobKind('undo');
        const primaryDisabled = readyPairs.length === 0 || swapJobRunning;
        const primaryLabel = readyPairs.length === 1 ? '换上' : `${readyPairs.length} 个都换上`;
        const batchUndoItems = activeBatchUndoItems();

        let summaryLine = '还没有刚放进来的文件';
        if (list.length) {
          if (swappedPairs.length && !readyPairs.length && !unsurePairs.length) {
            summaryLine = '都换好了，原片还在';
          } else if (swappedPairs.length && readyPairs.length && !unsurePairs.length) {
            summaryLine = `都认出来了，还有 ${readyPairs.length} 个没换上`;
          } else {
            const parts = [];
            if (readyPairs.length) parts.push(`认出 ${readyPairs.length} 个是哪张修的`);
            if (unsurePairs.length) parts.push(`${unsurePairs.length} 个要你选`);
            if (swappedPairs.length) parts.push(`${swappedPairs.length} 个已换上`);
            summaryLine = parts.length ? parts.join('，') : '都认出来了';
          }
        }
        const batchUndoBtn = batchUndoItems.length
          ? `<button class="md-undo-inline ty-note" type="button" data-md-undo-batch${undoJobRunning ? ' disabled' : ''}>撤回刚才换上的 ${batchUndoItems.length} 个</button>`
          : '';

        const headerReason = state.headerError || '';
        const pairsSection = `<section class="md-box md-pairs" data-design-id="mend-pairs">
          <header>
            <div>
              <h2 class="ty-secondary-page-title sec-title"><span data-md-pairsleft>${list.length}</span> 个刚放进来</h2>
              <small class="md-pp ty-note" data-md-pairnote>${esc(summaryLine)}${batchUndoBtn}</small>
            </div>
            ${(headerReason || readyPairs.length > 0) ? `<div class="md-head-act">
              ${headerReason ? `<small class="md-reason ty-note" role="alert">${esc(headerReason)}</small>` : ''}
              ${readyPairs.length > 0 ? `<button class="btn ty-row-title pri" type="button" data-md-swapall${primaryDisabled ? ' disabled' : ''}>${esc(primaryLabel)}</button>` : ''}
            </div>` : ''}
          </header>
          ${renderJobBars(loadSavedJobs(), stoppingJobIds)}
          ${unsurePairs.map(renderWhoCard).join('')}
          ${normalPairs.length ? `<ul>${normalPairs.map(p => renderPairRow(p, selected?.pairId || '')).join('')}</ul>` : (!unsurePairs.length ? '<p class="md-pair-empty ty-note">把修好的拖到上面，认出来就排在这里</p>' : '')}
        </section>`;

        bodyHtml = `<div class="md-grid">${pairsSection}${renderCompareAside(selected)}</div>${renderTodoSection()}${renderLocalToolsSection()}`;
      }
    }

    root.innerHTML = `<div class="md-page" data-design-screen="mend">
      ${headHtml}
      ${dropHtml}
      ${renderUploadsSection()}
      ${bodyHtml}
    </div>`;

    applyDynamicStyles(root);
    bindEvents();
    if (keepFocusRange) root.querySelector('[data-md-split]')?.focus({preventScroll: true});
    if (keepFocusDrop) root.querySelector('[data-md-choose-btn]')?.focus({preventScroll: true});
    if (keepFocusAmt) root.querySelector(`[data-md-amt="${CSS.escape(keepFocusAmt)}"]`)?.focus({preventScroll: true});
    if (keepFocusSw) root.querySelector(`[data-md-sw="${CSS.escape(keepFocusSw)}"]`)?.focus({preventScroll: true});
    if (keepFocusTodo) root.querySelector(`[data-md-todo="${CSS.escape(keepFocusTodo)}"]`)?.focus({preventScroll: true});
    if (keepFocusAutofix) root.querySelector('[data-md-autofix]')?.focus({preventScroll: true});
  }

  function updateSplit(pct) {
    const clamped = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
    state.splitPct = clamped;
    const bai = root.querySelector('[data-md-bai]');
    if (bai) bai.style.setProperty('--md-at', `${clamped}%`);
    const input = root.querySelector('[data-md-split]');
    if (input && Number(input.value) !== clamped) input.value = String(clamped);
  }

  function selectPair(pairId) {
    if (!pairId || pairId === state.selectedPairId) return;
    state.selectedPairId = pairId;
    render();
    const pair = currentPair();
    if (pair?.original?.assetId) void loadHistory(pair.original.assetId);
  }

  function stepPair(delta) {
    const list = orderedPairs();
    if (list.length <= 1) return;
    const cur = currentPair();
    const idx = Math.max(0, list.findIndex(p => p.pairId === cur?.pairId));
    const nextIdx = Math.max(0, Math.min(list.length - 1, idx + delta));
    if (nextIdx !== idx) selectPair(list[nextIdx].pairId);
  }

  function bindEvents() {
    root.querySelectorAll('[data-md-go]').forEach(btn => {
      btn.addEventListener('click', () => {
        const target = btn.getAttribute('data-md-go');
        if (target === 'files') ctx.go('files', {projectId});
        else if (target === 'inbox') ctx.go('inbox');
        else deskGo(target || 'projects');
      });
    });

    const stateBtn = root.querySelector('[data-state-action]');
    if (stateBtn) {
      stateBtn.addEventListener('click', () => {
        const action = stateBtn.getAttribute('data-state-action');
        if (action === 'retry') void loadMend();
        else if (action === 'continue') deskGo('library');
      });
    }

    const fileInput = root.querySelector('[data-md-file-input]');
    const chooseBtn = root.querySelector('[data-md-choose-btn]');
    if (chooseBtn && fileInput) {
      chooseBtn.addEventListener('click', () => fileInput.click());
      fileInput.addEventListener('change', () => {
        if (fileInput.files?.length) enqueueFiles(fileInput.files, projectId);
        fileInput.value = '';
      });
    }

    const dropzone = root.querySelector('[data-md-dropzone]');
    if (dropzone) {
      dropzone.addEventListener('dragenter', evt => {
        evt.preventDefault();
        dropzone.classList.add('md-over');
      });
      dropzone.addEventListener('dragover', evt => {
        evt.preventDefault();
        dropzone.classList.add('md-over');
      });
      dropzone.addEventListener('dragleave', evt => {
        if (!dropzone.contains(evt.relatedTarget)) dropzone.classList.remove('md-over');
      });
      dropzone.addEventListener('drop', evt => {
        evt.preventDefault();
        dropzone.classList.remove('md-over');
        if (evt.dataTransfer?.files?.length) enqueueFiles(evt.dataTransfer.files, projectId);
      });
    }

    root.querySelectorAll('[data-md-retry-upload]').forEach(btn => {
      btn.addEventListener('click', () => {
        const uid = btn.getAttribute('data-md-retry-upload');
        const entry = session.uploads.find(u => u.id === uid);
        if (!entry) return;
        if (entry.incoming) void retryIncomingUpload(entry);
        else if (entry.file) void startUpload(entry);
      });
    });

    root.querySelectorAll('[data-md-select]').forEach(btn => {
      btn.addEventListener('click', () => selectPair(btn.getAttribute('data-md-select')));
    });

    root.querySelectorAll('[data-md-cand]').forEach(btn => {
      btn.addEventListener('click', () => {
        const pairId = btn.getAttribute('data-md-pair');
        const assetId = btn.getAttribute('data-md-cand');
        void choosePair(pairId, assetId);
      });
    });

    root.querySelectorAll('[data-md-none]').forEach(btn => {
      btn.addEventListener('click', () => void choosePair(btn.getAttribute('data-md-none'), null));
    });

    root.querySelectorAll('[data-md-swap]').forEach(btn => {
      btn.addEventListener('click', () => void startSwap([btn.getAttribute('data-md-swap')]));
    });

    const swapAllBtn = root.querySelector('[data-md-swapall]');
    if (swapAllBtn) {
      swapAllBtn.addEventListener('click', () => {
        const ids = orderedPairs().filter(p => p.state === 'ready').map(p => p.pairId);
        if (ids.length) void startSwap(ids);
      });
    }

    root.querySelectorAll('[data-md-stop]').forEach(btn => {
      btn.addEventListener('click', () => void stopActiveJob(btn.getAttribute('data-md-stop')));
    });

    root.querySelector('[data-md-undo-batch]')?.addEventListener('click', () => {
      void startUndoBatch();
    });

    root.querySelectorAll('[data-md-undo]').forEach(btn => {
      btn.addEventListener('click', () => {
        session.undoQueue = [];
        void startUndo(btn.getAttribute('data-md-undo'), btn.getAttribute('data-md-undo-pair'), false);
      });
    });

    root.querySelectorAll('[data-md-amt], [data-md-split], [data-md-bai]').forEach(el => {
      el.addEventListener('pointerdown', holdRenderWhileDragging);
    });

    const splitInput = root.querySelector('[data-md-split]');
    if (splitInput) {
      splitInput.addEventListener('input', () => updateSplit(splitInput.value));
    }

    const bai = root.querySelector('[data-md-bai]');
    if (bai) {
      let dragging = false;
      const moveAt = clientX => {
        const rect = bai.getBoundingClientRect();
        if (!rect.width) return;
        updateSplit(((clientX - rect.left) / rect.width) * 100);
      };
      bai.addEventListener('pointerdown', evt => {
        dragging = true;
        bai.setPointerCapture?.(evt.pointerId);
        moveAt(evt.clientX);
      });
      bai.addEventListener('pointermove', evt => {
        if (dragging) moveAt(evt.clientX);
      });
      bai.addEventListener('pointerup', () => { dragging = false; });
      bai.addEventListener('pointercancel', () => { dragging = false; });
    }

    // Horizontal swipe on the history card below the compare image moves to prev/next pair on mobile.
    const histCard = root.querySelector('[data-design-id="mend-history"]');
    if (histCard) {
      let sx = 0;
      let sy = 0;
      histCard.addEventListener('pointerdown', evt => {
        sx = evt.clientX;
        sy = evt.clientY;
      });
      histCard.addEventListener('pointerup', evt => {
        const dx = evt.clientX - sx;
        const dy = evt.clientY - sy;
        if (Math.abs(dx) > 48 && Math.abs(dx) > Math.abs(dy) * 1.4) {
          stepPair(dx < 0 ? 1 : -1);
        }
      });
    }

    root.querySelector('[data-md-prev]')?.addEventListener('click', () => stepPair(-1));
    root.querySelector('[data-md-next]')?.addEventListener('click', () => stepPair(1));

    root.querySelectorAll('[data-md-todo]').forEach(chk => {
      chk.addEventListener('change', () => {
        const aid = chk.getAttribute('data-md-todo');
        if (chk.checked) state.checkedTodo.add(aid);
        else state.checkedTodo.delete(aid);
        state.autofixError = '';
        state.checkResult = null;
        state.checkError = '';
        render();
        if (state.toolsOpen) void checkAutofix();
      });
    });

    root.querySelectorAll('[data-md-open]').forEach(btn => {
      btn.addEventListener('click', () => {
        const appName = btn.getAttribute('data-md-open');
        const want = btn.getAttribute('data-md-open-want');
        void openSelectedIn(appName, want);
      });
    });

    const toolsDetails = root.querySelector('[data-design-id="mend-tools"]');
    if (toolsDetails) {
      toolsDetails.addEventListener('toggle', () => {
        const nextOpen = Boolean(toolsDetails.open);
        if (nextOpen === state.toolsOpen) return;
        state.toolsOpen = nextOpen;
        saveToolsOpenPref(nextOpen);
        if (nextOpen) void checkAutofix();
      });
    }

    root.querySelector('[data-md-tools-retry]')?.addEventListener('click', () => {
      void loadTools();
    });

    root.querySelectorAll('[data-md-sw]').forEach(btn => {
      btn.addEventListener('click', () => {
        if (btn.disabled) return;
        const tid = btn.getAttribute('data-md-sw');
        const nextTools = cloneLocalTools(state.tools);
        const item = nextTools.find(t => t.id === tid);
        if (!item || item.available === false) return;
        item.on = !item.on;
        void saveTools(nextTools);
      });
    });

    root.querySelectorAll('[data-md-amt]').forEach(slider => {
      if (slider.getAttribute('aria-disabled') === 'true') return;
      const tid = slider.getAttribute('data-md-amt');
      const label = slider.getAttribute('data-md-amt-label') || '';
      const track = slider.querySelector('[data-md-v]');
      let dragging = false;
      let startAmt = Number(slider.getAttribute('aria-valuenow')) || 0;
      let latestAmt = startAmt;

      const setVisual = val => {
        const clamped = Math.max(0, Math.min(100, Math.round(Number(val) || 0)));
        latestAmt = clamped;
        slider.setAttribute('aria-valuenow', String(clamped));
        slider.setAttribute('aria-label', `${label}，强度 ${clamped}`);
        if (track) {
          track.setAttribute('data-md-v', String(clamped));
          track.style.setProperty('--md-v', `${clamped}%`);
        }
        const cur = state.tools.find(t => t.id === tid);
        if (cur) cur.amount = clamped;
      };

      const pctFromClientX = clientX => {
        const rect = slider.getBoundingClientRect();
        if (!rect.width) return latestAmt;
        return Math.max(0, Math.min(100, Math.round(((clientX - rect.left) / rect.width) * 100)));
      };

      slider.addEventListener('pointerdown', evt => {
        if (evt.button !== 0 && evt.pointerType === 'mouse') return;
        dragging = true;
        startAmt = Number(slider.getAttribute('aria-valuenow')) || 0;
        slider.setPointerCapture?.(evt.pointerId);
        slider.focus({preventScroll: true});
        setVisual(pctFromClientX(evt.clientX));
      });
      slider.addEventListener('pointermove', evt => {
        if (dragging) setVisual(pctFromClientX(evt.clientX));
      });
      slider.addEventListener('pointerup', evt => {
        if (!dragging) return;
        dragging = false;
        setVisual(pctFromClientX(evt.clientX));
        if (latestAmt !== startAmt) {
          void saveTools(cloneLocalTools(state.tools));
        }
      });
      slider.addEventListener('pointercancel', () => {
        if (!dragging) return;
        dragging = false;
        setVisual(startAmt);
      });
      slider.addEventListener('keydown', evt => {
        const step = evt.shiftKey ? 10 : 1;
        const cur = Number(slider.getAttribute('aria-valuenow')) || 0;
        let next = null;
        if (evt.key === 'ArrowLeft' || evt.key === 'ArrowDown') next = cur - step;
        else if (evt.key === 'ArrowRight' || evt.key === 'ArrowUp') next = cur + step;
        else if (evt.key === 'PageDown') next = cur - 10;
        else if (evt.key === 'PageUp') next = cur + 10;
        else if (evt.key === 'Home') next = 0;
        else if (evt.key === 'End') next = 100;
        if (next === null) return;
        evt.preventDefault();
        const clamped = Math.max(0, Math.min(100, Math.round(next)));
        if (clamped === cur) return;
        setVisual(clamped);
        void saveTools(cloneLocalTools(state.tools));
      });
    });

    root.querySelector('[data-md-autofix]')?.addEventListener('click', () => {
      void startAutofix();
    });
  }

  async function loadMend() {
    const seq = ++loadSeq;
    try {
      const res = await ctx.run('footage.mend.show', {projectId});
      if (disposed || seq !== loadSeq) return;
      const data = res?.data || {};
      state.pairs = Array.isArray(data.pairs) ? data.pairs : [];
      state.todo = Array.isArray(data.todo) ? data.todo : [];
      state.swappedCount = Number(data.swappedCount) || 0;
      state.revision = Number(data.revision) || 0;
      state.worksUnreadable = Boolean(data.worksUnreadable);
      state.loadError = '';
      state.loading = false;
      pruneDraftAssets();
      if (!state.checkedInitialized) {
        state.checkedInitialized = true;
        if (!draftAssetIds.length) {
          for (const item of state.todo) state.checkedTodo.add(item.assetId);
        }
      }
      render();
      const sel = currentPair();
      if (sel?.original?.assetId) void loadHistory(sel.original.assetId);
      void loadMissingDraftAssets(seq);
    } catch (err) {
      if (disposed || seq !== loadSeq) return;
      state.loading = false;
      state.loadError = toldOr(err, '要修的没读到');
      render();
    }
  }

  async function loadMissingDraftAssets(seq = loadSeq) {
    if (!draftAssetIds.length) return;
    const existing = new Set(state.todo.map(t => t.assetId));
    const swappedOrig = swappedOriginalAssetIds();
    const swappedRep = swappedRepairedAssetIds();
    let changed = false;
    for (const aid of draftAssetIds) {
      if (existing.has(aid)) {
        if (state.extraDraftAssets.delete(aid)) changed = true;
        if (state.skippedFixedDraftIds.delete(aid)) changed = true;
        state.fixedDraftOriginalMap.delete(aid);
        state.removedDraftIds.delete(aid);
        continue;
      }
      if (state.removedDraftIds.has(aid) || state.skippedFixedDraftIds.has(aid)) {
        if (state.extraDraftAssets.delete(aid)) changed = true;
        continue;
      }
      if (swappedOrig.has(aid) || swappedRep.has(aid)) {
        if (state.extraDraftAssets.delete(aid)) changed = true;
        if (!state.skippedFixedDraftIds.has(aid)) {
          state.skippedFixedDraftIds.add(aid);
          changed = true;
        }
        continue;
      }
      try {
        const res = await ctx.run('footage.show', {assetId: aid});
        if (disposed || seq !== loadSeq) return;
        const asset = res?.data?.asset;
        if (!asset) {
          if (state.extraDraftAssets.delete(aid)) changed = true;
          if (state.skippedFixedDraftIds.delete(aid)) changed = true;
          state.fixedDraftOriginalMap.delete(aid);
          state.removedDraftIds.add(aid);
          continue;
        }
        if (isRepairedAssetRecord(asset)) {
          const latestRec = (Array.isArray(asset.versions) && asset.versions.length ? asset.versions[asset.versions.length - 1] : null) || {};
          const origRef = latestRec.originalAssetId || asset.originalAssetId;
          if (origRef) state.fixedDraftOriginalMap.set(aid, String(origRef));
          if (state.extraDraftAssets.delete(aid)) changed = true;
          if (!state.skippedFixedDraftIds.has(aid)) {
            state.skippedFixedDraftIds.add(aid);
            changed = true;
          }
          continue;
        }
        const latest = (asset.versions || [{}]).at(-1) || {};
        const thumbs = latest.thumbnails || [];
        const first = thumbs[0];
        const version = Number(latest.version || asset.version || 1);
        const frame = (typeof first === 'string' ? first : first?.path) || `/api/footage/frame/${'0'.repeat(64)}/${aid}?v=${version}&w=640`;
        const nextItem = {
          assetId: aid,
          title: asset.title || asset.originalFilename || aid,
          frame,
          why: 'toFix',
          note: '要修',
          readError: '',
        };
        const prevItem = state.extraDraftAssets.get(aid);
        if (
          !prevItem
          || prevItem.title !== nextItem.title
          || prevItem.frame !== nextItem.frame
          || prevItem.readError !== nextItem.readError
        ) {
          state.extraDraftAssets.set(aid, nextItem);
          changed = true;
        }
        if (state.skippedFixedDraftIds.delete(aid)) changed = true;
        state.fixedDraftOriginalMap.delete(aid);
      } catch (err) {
        if (disposed || seq !== loadSeq) return;
        if (err?.status === 404 || err?.code === 'asset_not_found') {
          if (state.extraDraftAssets.delete(aid)) changed = true;
          if (state.skippedFixedDraftIds.delete(aid)) changed = true;
          state.fixedDraftOriginalMap.delete(aid);
          state.removedDraftIds.add(aid);
        } else {
          const prevItem = state.extraDraftAssets.get(aid);
          const nextItem = prevItem
            ? {...prevItem, readError: '这个没读到'}
            : {
              assetId: aid,
              title: '带过来的素材',
              frame: '',
              why: 'toFix',
              note: '要修',
              readError: '这个没读到',
            };
          if (!prevItem || prevItem.readError !== '这个没读到') {
            state.extraDraftAssets.set(aid, nextItem);
            changed = true;
          }
        }
      }
    }
    if (changed && !disposed && seq === loadSeq) render();
  }

  async function loadTools() {
    const seq = ++toolsLoadSeq;
    try {
      const res = await ctx.run('footage.mend.tools', {});
      if (disposed || seq !== toolsLoadSeq) return;
      const normalized = normalizeLocalTools(res?.data?.tools);
      state.tools = cloneLocalTools(normalized);
      state.committedTools = cloneLocalTools(normalized);
      state.toolsLoaded = true;
      state.toolsLoadError = '';
      state.toolsSaveError = '';
      const running = res?.data?.running;
      if (running && typeof running.jobId === 'string' && running.jobId) {
        const exists = loadSavedJobs().some(j => j.jobId === running.jobId);
        if (!exists) {
          upsertJob({
            jobId: running.jobId,
            kind: 'autofix',
            step: '正在修',
            done: 0,
            total: 0,
            percent: 0,
            canStop: true,
            assetIds: [],
            lastLoadedDone: 0,
            label: '正在修',
          });
        }
      }
      render();
      if (loadSavedJobs().length) void pollActiveJobs();
      if (state.toolsOpen) void checkAutofix();
    } catch (err) {
      if (disposed || seq !== toolsLoadSeq) return;
      state.toolsLoaded = true;
      state.toolsLoadError = toldOr(err, '本机修复设置没读到');
      render();
    }
  }

  async function saveTools(nextTools) {
    const seq = ++toolsSaveSeq;
    const normalized = normalizeLocalTools(nextTools);
    const prevOnKey = state.tools.map(t => `${t.id}:${t.on ? 1 : 0}`).join(',');
    const nextOnKey = normalized.map(t => `${t.id}:${t.on ? 1 : 0}`).join(',');
    state.tools = cloneLocalTools(normalized);
    state.toolsSaveError = '';
    state.autofixError = '';
    if (prevOnKey !== nextOnKey) {
      state.checkResult = null;
      state.checkError = '';
    }
    render();
    try {
      const payload = normalized.map(t => ({
        id: t.id,
        on: Boolean(t.on),
        amount: t.id === 'stabilize' ? null : Number(t.amount),
      }));
      const res = await ctx.run('footage.mend.tools.save', {tools: payload});
      if (disposed || seq !== toolsSaveSeq) return;
      const saved = normalizeLocalTools(res?.data?.tools || normalized);
      state.committedTools = cloneLocalTools(saved);
      state.tools = cloneLocalTools(saved);
      state.toolsSaveError = '';
      render();
      if (state.toolsOpen) void checkAutofix();
    } catch (err) {
      if (disposed || seq !== toolsSaveSeq) return;
      state.tools = cloneLocalTools(state.committedTools);
      state.toolsSaveError = toldOr(err, '设置没存上，已回到原来的位置');
      render();
    }
  }

  async function checkAutofix() {
    const ids = selectedTodoIds();
    if (!state.toolsOpen || !ids.length || !anyUsableToolOn() || state.toolsLoadError) {
      checkSeq++;
      const had = Boolean(state.checkResult || state.checkError);
      state.checkResult = null;
      state.checkError = '';
      if (had) render();
      return;
    }
    const seq = ++checkSeq;
    try {
      const res = await ctx.run('footage.mend.autofix.check', {assetIds: ids});
      if (disposed || seq !== checkSeq) return;
      state.checkResult = res?.data || {items: [], needBytes: 0, freeBytes: 0};
      state.checkError = '';
      render();
    } catch (err) {
      if (disposed || seq !== checkSeq) return;
      state.checkResult = null;
      state.checkError = '没查出能不能修，可以直接试';
      console.warn('autofix.check failed', err);
      render();
    }
  }

  async function startAutofix() {
    const ids = selectedTodoIds();
    if (!ids.length || !anyUsableToolOn() || state.toolsLoadError || state.autofixStarting || hasJobKind('autofix')) return;
    state.autofixStarting = true;
    state.autofixError = '';
    for (const aid of ids) state.todoFailedWhy.delete(aid);
    render();
    try {
      const res = await ctx.run('footage.mend.autofix', {
        assetIds: ids,
        projectId: projectId || null,
        key: randomHex32(),
      });
      if (disposed) return;
      const jobId = res?.data?.jobId || '';
      if (jobId) {
        stoppingJobIds.delete(jobId);
        upsertJob({
          jobId,
          kind: 'autofix',
          step: `正在修第 1 个，一共 ${ids.length} 个`,
          done: 0,
          total: ids.length,
          percent: 0,
          canStop: true,
          assetIds: ids,
          lastLoadedDone: 0,
          label: `正在修第 1 个，一共 ${ids.length} 个`,
        });
        notifySession();
        render();
        void pollActiveJobs();
      } else {
        await loadMend();
      }
    } catch (err) {
      if (disposed) return;
      state.autofixError = toldOr(err, '这次没开始修，原片没有动');
      render();
    } finally {
      state.autofixStarting = false;
      if (!disposed) render();
    }
  }

  async function loadApps() {
    try {
      const res = await ctx.run('footage.returned.apps', {});
      if (disposed) return;
      state.apps = {
        wink: Boolean(res?.data?.wink),
        meitu: Boolean(res?.data?.meitu),
      };
      state.appsLoaded = true;
      render();
    } catch {
      // keep default labels without noisy error
    }
  }

  async function loadHistory(assetId) {
    if (!assetId) return;
    const seq = ++historySeq;
    try {
      const res = await ctx.run('footage.show', {assetId});
      if (disposed || seq !== historySeq) return;
      const history = Array.isArray(res?.data?.history) ? res.data.history : [];
      state.historyErrorByAsset.delete(assetId);
      state.historyByAsset.set(assetId, history);
      if (currentPair()?.original?.assetId === assetId) render();
    } catch {
      if (disposed || seq !== historySeq) return;
      state.historyByAsset.delete(assetId);
      state.historyErrorByAsset.set(assetId, '历史记录没读到');
      if (currentPair()?.original?.assetId === assetId) render();
    }
  }

  async function choosePair(pairId, assetId) {
    if (!pairId || state.busyPairs.has(pairId)) return;
    state.busyPairs.add(pairId);
    state.pairErrors.delete(pairId);
    render();
    try {
      const res = await ctx.run('footage.mend.choose', {pairId, assetId});
      if (disposed) return;
      const updated = res?.data;
      if (updated) {
        const idx = state.pairs.findIndex(p => p.pairId === pairId);
        if (idx >= 0) state.pairs[idx] = {...state.pairs[idx], ...updated};
      }
      state.selectedPairId = pairId;
      await loadMend();
    } catch (err) {
      if (disposed) return;
      state.pairErrors.set(pairId, toldOr(err, '这次没选上，请再试一次'));
      render();
    } finally {
      state.busyPairs.delete(pairId);
      if (!disposed) render();
    }
  }

  async function startSwap(pairIds) {
    const ids = [...new Set((pairIds || []).filter(Boolean))];
    if (!ids.length) return;
    state.headerError = '';
    for (const pid of ids) {
      state.pairErrors.delete(pid);
      state.pairNotes.delete(pid);
    }
    try {
      const res = await request('/api/desk/run/footage.mend.swap', {
        method: 'POST',
        body: {pairIds: ids, key: randomHex32()},
      });
      const jobId = res?.data?.jobId || '';
      if (jobId) {
        stoppingJobIds.delete(jobId);
        upsertJob({
          jobId,
          kind: 'swap',
          step: `准备换上（一共 ${ids.length} 个）`,
          done: 0,
          total: ids.length,
          canStop: true,
          pairIds: ids,
          swapId: '',
          label: `正在换上 ${ids.length} 个`,
        });
        notifySession();
        render();
        void pollActiveJobs();
      } else {
        const swappedList = Array.isArray(res?.data?.swapped) ? res.data.swapped : [];
        if (swappedList.length) {
          session.lastSwapBatch = swappedList
            .filter(s => s?.swapId && s?.pairId)
            .map(s => ({swapId: s.swapId, pairId: s.pairId}));
        }
        await loadMend();
      }
    } catch (err) {
      if (disposed) return;
      const msg = toldOr(err, '这次没换上，原来的文件没有动');
      if (ids.length === 1) state.pairErrors.set(ids[0], msg);
      else state.headerError = msg;
      render();
    }
  }

  async function startUndoBatch() {
    if (hasJobKind('undo')) return;
    const items = [...activeBatchUndoItems()].reverse();
    if (!items.length) return;
    const [first, ...rest] = items;
    session.undoQueue = rest;
    await startUndo(first.swapId, first.pairId, true);
  }

  async function startUndo(swapId, pairId, fromBatch = false) {
    if (!swapId) return;
    state.headerError = '';
    if (pairId) {
      state.pairErrors.delete(pairId);
      state.pairNotes.delete(pairId);
    }
    try {
      const res = await request('/api/desk/run/footage.mend.undo', {
        method: 'POST',
        body: {swapId},
      });
      const jobId = res?.data?.jobId || '';
      if (jobId) {
        stoppingJobIds.delete(jobId);
        upsertJob({
          jobId,
          kind: 'undo',
          step: fromBatch ? `准备撤回（还剩 ${session.undoQueue.length + 1} 个）` : '准备撤回',
          done: 0,
          total: 1,
          canStop: true,
          pairIds: pairId ? [pairId] : [],
          swapId,
          fromBatch,
          label: '正在撤回',
        });
        notifySession();
        render();
        void pollActiveJobs();
      } else {
        session.lastSwapBatch = session.lastSwapBatch.filter(i => i.swapId !== swapId);
        await loadMend();
      }
    } catch (err) {
      if (disposed) return;
      session.undoQueue = [];
      const msg = toldOr(err, '这次没撤回，请再试一次');
      if (pairId) state.pairErrors.set(pairId, msg);
      else state.headerError = msg;
      render();
    }
  }

  async function stopActiveJob(jobId) {
    const targetId = jobId || loadSavedJobs()[0]?.jobId;
    if (!targetId || stoppingJobIds.has(targetId)) return;
    stoppingJobIds.add(targetId);
    render();
    try {
      await ctx.stopJob(targetId);
    } catch (err) {
      stoppingJobIds.delete(targetId);
      state.headerError = toldOr(err, '没停下来，请再点一次');
      render();
    }
  }

  async function pollOneJob(job) {
    if (!job?.jobId || jobPollInFlightIds.has(job.jobId) || disposed) return;
    jobPollInFlightIds.add(job.jobId);
    try {
      const res = await ctx.showJob(job.jobId);
      if (disposed) return;
      const view = res?.data || {};
      const status = view.state || 'running';
      const stepText = view.step || job.step;
      const prog = view.progress || {};
      if (status === 'running' || status === 'stopping') {
        const nextDone = Number.isFinite(prog.done) ? prog.done : job.done;
        const prevLoadedDone = Number.isFinite(job.lastLoadedDone) ? job.lastLoadedDone : 0;
        const shouldReloadNow = job.kind === 'autofix' && Number.isFinite(nextDone) && nextDone > prevLoadedDone;
        upsertJob({
          ...job,
          step: stepText,
          done: nextDone,
          total: Number.isFinite(prog.total) ? prog.total : job.total,
          percent: Number.isFinite(prog.percent) ? prog.percent : job.percent,
          canStop: status !== 'stopping',
          lastLoadedDone: shouldReloadNow ? nextDone : prevLoadedDone,
        });
        render();
        if (shouldReloadNow) void loadMend();
        return;
      }

      // Terminal state: res.data.receipt is the backend result dict directly.
      const result = view.receipt || {};
      const kind = job.kind;
      removeJob(job.jobId);
      stoppingJobIds.delete(job.jobId);

      if (kind === 'autofix') {
        const doneList = Array.isArray(result.done) ? result.done : [];
        const failedList = Array.isArray(result.failed) ? result.failed : [];
        for (const d of doneList) {
          if (d?.assetId) {
            state.todoFailedWhy.delete(d.assetId);
            state.checkedTodo.delete(d.assetId);
          }
        }
        const diskIssues = [];
        for (const f of failedList) {
          if (f?.assetId && f?.why) {
            state.todoFailedWhy.set(f.assetId, f.why);
            if (f.why.includes('空间不够') || f.why.includes('插上')) {
              if (!diskIssues.includes(f.why)) diskIssues.push(f.why);
            }
          }
        }
        if (result.stoppedReason) {
          state.autofixError = result.stoppedReason;
        } else if (diskIssues.length) {
          state.autofixError = diskIssues.join('；');
        } else if ((status === 'failed' || status === 'interrupted') && !failedList.length) {
          state.autofixError = result.message || stepText || '这次没修完，原片没有动';
        }
        state.historyByAsset.clear();
        state.historyErrorByAsset.clear();
        await loadMend();
        if (!disposed && state.toolsOpen) void checkAutofix();
        return;
      }

      if (status === 'failed' || status === 'interrupted') {
        const msg = result.message || stepText || '这次没完成，原来的文件没有动';
        if (kind === 'undo') session.undoQueue = [];
        if (job.pairIds?.length === 1) state.pairErrors.set(job.pairIds[0], msg);
        else state.headerError = msg;
      } else if (kind === 'swap') {
        const issueList = [
          ...(Array.isArray(result.skipped) ? result.skipped : []),
          ...(Array.isArray(result.failed) ? result.failed : []),
        ];
        for (const f of issueList) {
          if (f?.pairId) state.pairErrors.set(f.pairId, f.message || '这一对没换上');
        }
        const swappedList = Array.isArray(result.swapped) ? result.swapped : [];
        if (swappedList.length) {
          session.lastSwapBatch = swappedList
            .filter(sw => sw?.swapId && sw?.pairId)
            .map(sw => ({swapId: sw.swapId, pairId: sw.pairId}));
        }
        for (const sw of swappedList) {
          if (sw?.pairId && sw?.needsRelink) {
            state.pairNotes.set(sw.pairId, '格式不一样，要在剪辑软件里换一下');
          }
          if (sw?.pairId && Array.isArray(sw.skippedProjects) && sw.skippedProjects.length) {
            state.pairNotes.set(sw.pairId, sw.skippedProjects[0].message || '有一件作品没替换');
          }
        }
        if (result.stoppedAt) {
          state.headerError = '连续 3 对失败，后面的先停下了';
        }
      } else if (kind === 'undo' && status === 'done') {
        const stillInUse = Number(result.stillInUseCount) || 0;
        if (stillInUse > 0 || result.keptArchive) {
          const msg = result.message || `还有 ${stillInUse || 1} 件作品在用修好的那份，没有删`;
          if (job.pairIds?.length === 1) state.pairNotes.set(job.pairIds[0], msg);
          else state.headerError = msg;
        }
        session.lastSwapBatch = session.lastSwapBatch.filter(item => item.swapId !== job.swapId);
        const nextUndo = session.undoQueue.shift();
        if (nextUndo) {
          await loadMend();
          if (!disposed) void startUndo(nextUndo.swapId, nextUndo.pairId, true);
          return;
        }
      }
      state.historyByAsset.clear();
      state.historyErrorByAsset.clear();
      await loadMend();
    } catch (err) {
      if (disposed) return;
      const missing = err?.status === 404
        || err?.code === 'job_missing'
        || err?.code === 'job_not_found'
        || err?.code === 'not_found';
      if (missing) {
        removeJob(job.jobId);
        stoppingJobIds.delete(job.jobId);
        if (job.kind === 'undo') session.undoQueue = [];
        await loadMend();
      }
      // Transient polling error; keep job in session.jobs for next tick.
    } finally {
      jobPollInFlightIds.delete(job.jobId);
    }
  }

  async function pollActiveJobs() {
    const jobs = [...loadSavedJobs()];
    if (!jobs.length || disposed) return;
    await Promise.all(jobs.map(job => pollOneJob(job)));
  }

  async function retryIncomingUpload(entry) {
    entry.status = 'matching';
    entry.error = '';
    notifySession();
    try {
      const takeRes = await request('/api/desk/run/footage.returned.take', {
        method: 'POST',
        body: {names: [entry.name], folder: entry.folder, projectId: entry.projectId, key: randomHex32()},
      });
      const taken = Array.isArray(takeRes?.data?.items) ? takeRes.data.items : [];
      const rid = taken.find(rec => rec?.returnId)?.returnId || '';
      entry.status = 'done';
      notifySession();
      if (rid) {
        await triggerMatchPersistent([rid]);
        if (!disposed) {
          render();
          void pollActiveJobs();
        }
      }
    } catch (err) {
      entry.status = 'error';
      entry.error = toldOr(err, '没收进来，再试一次');
      notifySession();
    }
  }

  async function pollIncomingReturned() {
    if (listInFlight || disposed) return;
    listInFlight = true;
    try {
      const res = await ctx.run('footage.returned.list', {since: session.listSince});
      if (disposed) return;
      const items = Array.isArray(res?.data?.items) ? res.data.items : [];
      const newReturnIds = [];
      for (const item of items) {
        const key = `${item.folder}:${item.name}:${item.bytes}:${item.mtime}`;
        if (session.seenIncoming.has(key)) continue;
        session.seenIncoming.add(key);
        try {
          const takeRes = await request('/api/desk/run/footage.returned.take', {
            method: 'POST',
            body: {names: [item.name], folder: item.folder, projectId, key: randomHex32()},
          });
          const taken = Array.isArray(takeRes?.data?.items) ? takeRes.data.items : [];
          for (const rec of taken) {
            if (rec?.returnId) newReturnIds.push(rec.returnId);
          }
        } catch (err) {
          session.uploads.push({
            id: randomHex32(),
            returnId: '',
            name: item.name,
            bytes: item.bytes || 0,
            loaded: 0,
            status: 'error',
            file: null,
            folder: item.folder,
            incoming: true,
            projectId: projectId || null,
            error: toldOr(err, '没收进来，再试一次'),
          });
          notifySession();
        }
      }
      if (newReturnIds.length) {
        await triggerMatchPersistent(newReturnIds);
        if (!disposed) {
          render();
          void pollActiveJobs();
        }
      }
    } catch {
      // 403 folder_denied or transient list error does not break drag-and-drop.
    } finally {
      listInFlight = false;
    }
  }

  async function openSelectedIn(appName, wantApp) {
    const todo = orderedTodo();
    const assetIds = todo.filter(t => state.checkedTodo.has(t.assetId)).map(t => t.assetId);
    if (!assetIds.length || state.busyOpen) return;
    state.busyOpen = true;
    state.outNotice = '';
    render();
    try {
      const res = await ctx.run('footage.returned.openIn', {assetIds, app: appName, key: randomHex32()});
      if (disposed) return;
      const count = Array.isArray(res?.data?.copies) ? res.data.copies.length : assetIds.length;
      state.outNoticeTone = 'ok';
      state.outNotice = appName === 'finder'
        ? `已在访达里选中这 ${count} 份副本`
        : `已把 ${count} 份副本放进「待修」并打开`;
    } catch (err) {
      if (disposed) return;
      if (err?.code === 'app_missing') {
        const missing = wantApp || appName;
        if (missing === 'wink' || missing === 'meitu') {
          state.apps[missing] = false;
          state.appsLoaded = true;
          const label = missing === 'wink' ? 'Wink' : '美图秀秀';
          state.outNoticeTone = 'warn';
          state.outNotice = `这台电脑没装 ${label}，副本已放进「待修」，点「在访达里看」找副本`;
        } else {
          state.outNoticeTone = 'warn';
          state.outNotice = toldOr(err, '没能打开，副本还在「待修」里');
        }
      } else {
        state.outNoticeTone = 'warn';
        state.outNotice = toldOr(err, '没能打开，请再试一次');
      }
    } finally {
      state.busyOpen = false;
      if (!disposed) render();
    }
  }

  const onSessionChange = reason => {
    if (disposed) return;
    render(reason || 'full');
    if (reason !== 'upload-progress' && loadSavedJobs().length) void pollActiveJobs();
  };
  session.listeners.add(onSessionChange);

  ctx.onDispose(() => {
    disposed = true;
    session.listeners.delete(onSessionChange);
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== sheet);
  });

  render();
  loadSavedJobs();
  await Promise.all([loadMend(), loadApps(), loadTools()]);
  if (loadSavedJobs().length) void pollActiveJobs();
  if (state.toolsOpen) void checkAutofix();

  // Poll incoming files every 5s only while this screen is open (ctx.poll clears on dispose).
  ctx.poll(() => { void pollIncomingReturned(); }, POLL_LIST_MS);
  // Poll active background job progress while mounted.
  ctx.poll(() => {
    if (loadSavedJobs().length) void pollActiveJobs();
  }, POLL_JOB_MS);

  return {
    state: 'ready',
    dispose() {
      disposed = true;
      session.listeners.delete(onSessionChange);
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== sheet);
    },
  };
}

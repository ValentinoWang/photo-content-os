// Footage text review subpage ("传文字到策划台") under Library (#view=library&tab=text).
import {ensureSignoffSheet, isOutsideDialog} from '/ui/approval.js';
import {frameUrlFor, openClipView} from '/ui/clipview.js';
import {run as deskRun, toldOr} from '/ui/desk.js';
import {ensureStyles as ensureHeadStyles} from '/ui/workframe.js';
import {requestAssetsLook} from '/pages/library.js';

const ICON = {
  shot: '<svg class="ftr-ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="6" width="13" height="12" rx="2"/><path d="m16 10 5-3v10l-5-3"/></svg>',
  talk: '<svg class="ftr-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1.1-4.6A8 8 0 1 1 21 12z"/></svg>',
  gone: '<svg class="ftr-ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="m3 3 18 18"/><circle cx="9" cy="9" r="1.5"/></svg>',
  spark: '<svg class="ftr-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l1.6 5.4L19 10l-5.4 1.6L12 17l-1.6-5.4L5 10l5.4-1.6z"/></svg>',
};
const FLAG_LABELS = {child: '提到孩子', looks: '写了长相', place: '写了地点'};
const FILTER_LABELS = {all: '全部', talk: '有人说话', nowho: '没写是谁', flag: '要留意', picked: '已勾'};

const STYLES = `
.ftr{color:var(--ink);font-family:var(--f-ui);overflow-wrap:anywhere}
.ftr [hidden]{display:none!important}
.ftr .ftr-ic{width:16px;height:16px;flex:none;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.ftr :is(input:not([type=checkbox]):not([type=radio]),select){background:var(--panel);border:1px solid var(--rule-2);border-radius:12px;padding:6px 12px;min-height:46px;min-width:0;width:100%;color:var(--ink);font-size:var(--ty-body-size);font-weight:var(--ty-body-weight);line-height:var(--ty-body-lh);font-family:var(--f-ui)}
.ftr select{appearance:none;-webkit-appearance:none;padding:6px 32px 6px 12px;background:linear-gradient(45deg,transparent 50%,var(--ink-3) 50%) calc(100% - 17px) 55%/5px 5px no-repeat,linear-gradient(135deg,var(--ink-3) 50%,transparent 50%) calc(100% - 12px) 55%/5px 5px no-repeat,var(--panel);text-overflow:ellipsis}
.ftr .lib-wants{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:8px;padding:1px;overflow-x:auto;scrollbar-width:none}
.ftr .lib-wants::-webkit-scrollbar{display:none}
.ftr .lib-wants button{position:relative;flex:0 0 auto;min-height:32px;padding:6px 12px;border:0;border-radius:var(--r-pill);color:var(--ink-3);background:var(--panel);box-shadow:inset 0 0 0 1px var(--rule);cursor:pointer;white-space:nowrap}
.ftr .lib-wants button i{font-style:normal;margin-left:5px}
.ftr .lib-wants button[aria-pressed=true]{background:var(--ac-bg);color:var(--ac-soft);box-shadow:var(--inset-ac)}
.ftr .ck{display:grid;place-items:center;flex:0 0 40px;width:40px;height:40px;cursor:pointer}
.ftr .ck input{width:18px;height:18px;margin:0;accent-color:var(--ac-soft);cursor:pointer}
.ftr .ftr-trip{width:300px;max-width:100%}
.ftr .ftr-sub{margin-top:4px;color:var(--ink-3)}
.ftr-bar{display:flex;align-items:center;justify-content:space-between;gap:8px 16px;flex-wrap:wrap;margin-bottom:14px}
.ftr-bar .lib-wants{margin-top:0}
.ftr-keys{color:var(--ink-4)}
.ftr-grid{display:grid;grid-template-columns:minmax(0,1fr) 400px;gap:20px;align-items:start}
.ftr-list{display:grid;gap:12px;min-width:0}
.ftr-end{display:grid;gap:2px;padding:6px 4px 0;color:var(--ink-3)}
.ftr-inline-err{color:var(--warn-ink)}

.ftr-card{display:grid;grid-template-columns:208px minmax(0,1fr);gap:16px;padding:16px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-card),inset 0 0 0 1px var(--rule)}
.ftr-frame{position:sticky;top:16px;align-self:start;aspect-ratio:16/9;border-radius:var(--r-md);overflow:hidden;background:var(--media-bg)}
.ftr-frame img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:block}
.ftr-tc{position:absolute;right:6px;bottom:6px;padding:2px 7px;border-radius:var(--r-sm);background:var(--media-scrim);color:var(--on-ac);font-variant-numeric:tabular-nums}
.ftr-frame.is-gone{display:grid;place-items:center;align-content:center;gap:6px;padding:12px;background:var(--raise);color:var(--ink-3);text-align:center}
.ftr-frame.is-gone .ftr-ic{width:22px;height:22px}
.ftr-body{min-width:0;display:grid;align-content:start}
.ftr-chead{display:flex;align-items:center;gap:4px 12px;min-height:40px;flex-wrap:wrap}
.ftr-name{min-width:0;padding:4px 6px;margin:0 -6px;border:0;background:none;border-radius:var(--r-sm);color:var(--ink);text-align:left;cursor:text}
.ftr-name:hover{background:var(--panel-2)}
.ftr .ftr-name-input{width:min(260px,100%);min-height:30px;padding:2px 6px;margin:0 -6px;border:0;border-radius:var(--r-sm);background:var(--panel);color:var(--ink);box-shadow:0 0 0 2px var(--ac),var(--ring-ac);outline:0;font-size:var(--ty-row-title-size);font-weight:var(--ty-row-title-weight);line-height:var(--ty-row-title-lh)}
.ftr-meta{color:var(--ink-3);white-space:nowrap}
.ftr-sentn{color:var(--ok);white-space:nowrap}
.ftr-all{margin-left:auto;min-height:40px;padding:0 4px;border:0;background:none;color:var(--ac-soft);white-space:nowrap;cursor:pointer}
@media (hover:hover){.ftr-all:hover{text-decoration:underline;text-underline-offset:3px}}

.ftr-who{display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-height:40px;margin:4px 0 6px;padding:4px 4px 4px 12px;border-radius:var(--r-md);background:var(--panel-2);box-shadow:inset 0 0 0 1px var(--rule)}
.ftr-who>span{margin-right:6px;color:var(--ink-2)}
.ftr-who .lib-wants{margin:0;padding:0}
.ftr-who input{width:140px;min-height:32px;padding:4px 10px;border-radius:var(--r-pill)}
.ftr-who.is-set{background:none;box-shadow:none;padding-left:0}
.ftr-link{min-height:32px;padding:0 6px;border:0;background:none;color:var(--ac-soft);cursor:pointer}
@media (hover:hover){.ftr-link:hover{text-decoration:underline;text-underline-offset:3px}}

.ftr-foot-note{display:flex;align-items:center;gap:8px;margin-top:8px;padding-top:10px;border-top:1px solid var(--rule);color:var(--warn-ink)}
.ftr-dot{width:7px;height:7px;border-radius:50%;background:var(--warn);flex:none}

.ftr-rows{list-style:none;margin:0;padding:0;display:grid}
.ftr-row{display:grid;grid-template-columns:40px 88px 18px minmax(0,1fr);column-gap:6px;align-items:start;min-height:40px;border-radius:var(--r-md);outline:0;transition:background .12s}
.ftr-row:hover{background:var(--panel-2)}
.ftr-row:focus-visible,.ftr-row.is-focus{box-shadow:var(--ring-sel)}
.ftr-t{min-height:40px;padding:0 4px;border:0;background:none;color:var(--ink-3);font-variant-numeric:tabular-nums;text-align:left;white-space:nowrap;cursor:pointer;border-radius:var(--r-sm)}
@media (hover:hover){.ftr-t:hover{color:var(--ac-soft);text-decoration:underline;text-underline-offset:3px}}
.ftr-kind{display:grid;place-items:center;height:40px;color:var(--ink-4)}
.ftr-row[data-kind=t] .ftr-kind{color:var(--ac-soft)}
.ftr-tx{display:grid;grid-template-columns:auto minmax(0,1fr);column-gap:6px;padding:9.5px 8px 9.5px 0;min-width:0;color:var(--ink)}
.ftr-tx.is-noscale{grid-template-columns:minmax(0,1fr);column-gap:0}
.ftr-scale{color:var(--ink-3)}
.ftr-row[data-kind=t] .ftr-tx{column-gap:0}
.ftr-main{min-width:0}
.ftr-text{border-radius:var(--r-xs);cursor:text;outline:0}
.ftr-row[data-kind=s] .ftr-text:not(:last-child),.ftr-qe:not(:last-child){margin-right:8px}
.ftr-edit{display:block;width:calc(100% + 6px);min-height:calc(var(--ty-body-lh) + 4px);padding:2px 6px;margin:-2px -6px 4px 0;border:0;border-radius:var(--r-xs);resize:none;overflow:hidden;background:var(--panel);color:var(--ink);font-family:var(--f-ui);font-size:var(--ty-body-size);font-weight:var(--ty-body-weight);line-height:var(--ty-body-lh);box-shadow:0 0 0 2px var(--ac),var(--ring-ac);outline:0}
.ftr-row.is-editing .ftr-qe{display:none}
.ftr-row.is-editing{background:var(--ac-bg)}
.ftr-best{color:var(--ink-4);white-space:nowrap}
.ftr-best:not(:last-child){margin-right:8px}
.ftr-tags{display:inline-flex;flex-wrap:wrap;gap:6px;vertical-align:1px}
.ftr-pill{display:inline-flex;align-items:center;padding:1px 8px;border-radius:var(--r-pill);white-space:nowrap}
.ftr-pill.is-warn{background:var(--warn-bg);color:var(--warn);box-shadow:inset 0 0 0 1px var(--warn-line)}
.ftr-pill.is-ok{background:var(--ok-bg);color:var(--ok);box-shadow:inset 0 0 0 1px var(--ok-line)}
.ftr-pill.is-quiet{background:var(--raise);color:var(--ink-3)}
.ftr-undo{border:0;background:none;padding:0 2px;color:var(--ac-soft);cursor:pointer}
@media (hover:hover){.ftr-undo:hover{text-decoration:underline;text-underline-offset:3px}}
.ftr-row-err{grid-column:4;margin:0 8px 6px 0;color:var(--warn-ink)}

.ftr-unseen .ftr-thumbs{display:grid;grid-template-columns:1fr 1fr;gap:3px;aspect-ratio:16/9;border-radius:var(--r-md);overflow:hidden;background:var(--raise)}
.ftr-unseen .ftr-thumbs.is-one{grid-template-columns:1fr}
.ftr-unseen .ftr-thumbs img{width:100%;height:100%;object-fit:cover;display:block;filter:saturate(.7)}
.ftr-unseen .ftr-body{align-content:center;gap:10px;justify-items:start}
.ftr-unseen .ftr-ai-row{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.ftr-ai{display:inline-flex;align-items:center;gap:6px;min-height:40px;padding:6px 14px;border:2px solid transparent;border-radius:12px;background:linear-gradient(var(--panel),var(--panel)) padding-box,linear-gradient(105deg,var(--ai-violet),var(--ai-rose) 52%,var(--ai-indigo)) border-box;color:var(--ink);cursor:pointer;white-space:nowrap}
.ftr-ai .ftr-ic{color:var(--ai-violet)}
.ftr-quota,.ftr-ai-note{color:var(--ink-3)}
.ftr-ai-note.is-warn{color:var(--warn-ink)}

.ftr-out{position:sticky;top:16px;display:flex;flex-direction:column;height:var(--ftr-out-h,calc(100vh - 32px));border-radius:16px;background:var(--raise);box-shadow:inset 0 0 0 1px var(--rule)}
.ftr-ohead{display:grid;gap:8px;padding:18px 18px 12px}
.ftr-ohead label[data-field]{display:grid;gap:6px;color:var(--ink-2)}
.ftr-ohead small{color:var(--ink-3);font-size:var(--ty-note-size);line-height:var(--ty-note-lh)}
.ftr-ohead input{min-height:40px}
.ftr-ohead input::placeholder{color:var(--ink-4)}
.ftr-paper{flex:1 1 auto;min-height:120px;overflow:auto;margin:0 18px;padding:16px 18px;border-radius:var(--r-md);background:var(--panel);box-shadow:var(--shadow-btn),inset 0 0 0 1px var(--rule);overscroll-behavior:contain}
.ftr-paper:focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.ftr-empty{color:var(--ink-3)}
.ftr-g+.ftr-g{margin-top:16px;padding-top:14px;border-top:1px dashed var(--rule-2)}
.ftr-g h3{margin:0 0 4px;color:var(--ink)}
.ftr-g h3 .ftr-dur{margin-left:1em;color:var(--ink-3);font-weight:var(--ty-body-weight)}
.ftr-sheet{display:grid;grid-template-columns:max-content minmax(0,1fr);column-gap:1em}
.ftr-sheet>*,.ftr-g>*{grid-column:1/-1}
.ftr-g,.ftr-l{display:grid;grid-template-columns:subgrid}
.ftr-l{margin:0;padding:1px 0;border-radius:var(--r-xs);color:var(--ink-2)}
.ftr-l .ftr-lt{grid-column:1;color:var(--ink-3);font-variant-numeric:tabular-nums;white-space:nowrap}
.ftr-l .ftr-lb,.ftr-l .ftr-ls{grid-column:2;min-width:0}
.ftr-l .ftr-ls{color:var(--ink-3)}
.ftr-l.ftr-lw{display:block}
.ftr-l.is-new{animation:ftrFlash 150ms ease-out}
.ftr-l.is-changed{background:var(--warn-bg);box-shadow:-6px 0 0 var(--warn-bg),6px 0 0 var(--warn-bg)}
@keyframes ftrFlash{from{background:var(--ac-bg)}to{background:transparent}}
@media (prefers-reduced-motion:reduce){.ftr-l.is-new{animation:none}}
.ftr-foot{display:grid;gap:10px;padding:14px 18px 18px}
.ftr-sum{display:grid;gap:2px}
.ftr-sum small{display:block;color:var(--ink-3);font-size:var(--ty-note-size);line-height:var(--ty-note-lh);font-weight:var(--ty-note-weight)}
.ftr-go{width:100%;min-height:44px}
.ftr-go.btn--pri{background:var(--ac-soft);border-color:var(--ac-soft);color:var(--on-ac)}
.ftr-why{color:var(--ink-3);text-align:center}
.ftr-why.is-warn,.ftr-why.is-diff{color:var(--warn-ink)}
.ftr-sent{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 8px 8px 12px;border-radius:var(--r-md);background:var(--ok-bg);color:var(--ok-ink);box-shadow:inset 0 0 0 1px var(--ok-line)}
.ftr-sent .ftr-link{color:var(--ink-2)}
.ftr-fail{padding:10px 12px;border-radius:var(--r-md);background:var(--warn-bg);color:var(--warn-ink);box-shadow:inset 0 0 0 1px var(--warn-line)}
.ftr-sheet-tog{display:none}
.home-askd.ftr-askd .acts .btn.btn--pri{background:var(--cut);border-color:var(--cut);color:var(--on-ac)}
@media (hover:hover){.home-askd.ftr-askd .acts .btn.btn--pri:not(:disabled):hover{background:color-mix(in srgb,var(--cut) 88%,var(--ink));border-color:color-mix(in srgb,var(--cut) 88%,var(--ink));color:var(--on-ac)}}
.ftr-askd p{margin:12px 0 16px;color:var(--ink-2)}
.ftr-askd .notice.is-cut{margin-top:0}
.ftr-skel i{display:block;border-radius:var(--r-md);background:var(--raise)}
.ftr-skel .ftr-frame{background:var(--raise)}
.ftr-skel .ftr-skbar{height:14px;margin:13px 0;border-radius:var(--r-sm)}
.ftr-skel .ftr-skbar.w40{width:40%}
.ftr-skel .ftr-skbar.w50{width:50%}
.ftr-skel .ftr-skbar.w76{width:76%}
.ftr-skel .ftr-skbar.w84{width:84%}
.ftr-skel .ftr-skbar.w90{width:90%}
.ftr-skel .ftr-skbar.w100{width:100%}
.ftr-skel .ftr-skbar.h40{height:40px}
.ftr-skel .ftr-skbar.h180{height:180px}
.ftr-skel .ftr-skbar.h44{height:44px}
.ftr-skel .skel-pill{width:420px;max-width:100%;height:32px;border-radius:var(--r-pill)}
.ftr-out.ftr-skel{padding:18px}
.ftr.is-sending .ftr-list{pointer-events:none;opacity:.68}

@media (max-width:1279px){
  .ftr-grid{grid-template-columns:minmax(0,1fr) 340px}
  .ftr-card{grid-template-columns:160px minmax(0,1fr)}
}
@media (max-width:860px){
  .ftr{padding-bottom:calc(150px + env(safe-area-inset-bottom))}
  .ftr .ftr-trip{width:100%}
  .ftr-keys{display:none}
  .ftr .wf-head{flex-wrap:wrap;align-items:flex-start}
  .ftr .wf-head .wf-acts{flex:1 1 100%}
  .ftr-grid{grid-template-columns:minmax(0,1fr)}
  .ftr-card{grid-template-columns:minmax(0,1fr);gap:10px;padding:12px}
  .ftr-frame{position:relative;top:auto}
  .ftr-row{grid-template-columns:40px 84px 16px minmax(0,1fr);column-gap:4px}
  .ftr-out{position:fixed;left:8px;right:8px;top:auto;bottom:calc(66px + env(safe-area-inset-bottom));z-index:29;height:auto;max-height:none;box-shadow:var(--shadow-float),inset 0 0 0 1px var(--rule)}
  .ftr-out:not(.is-open) .ftr-ohead,.ftr-out:not(.is-open) .ftr-paper{display:none}
  .ftr-out.is-open{max-height:calc(100dvh - 66px - 24px)}
  .ftr-foot{grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:8px 10px;padding:10px 12px}
  .ftr-foot .ftr-sent,.ftr-foot .ftr-fail,.ftr-foot .ftr-why,.ftr-foot .ftr-go{grid-column:1/-1}
  .ftr-sum small{display:none}
  .ftr-out.is-open .ftr-sum small{display:block}
  .ftr-sheet-tog{display:inline-flex;min-height:40px}
}
`;

let styleSheet = null;
let styleUsers = 0;
// Module-level per-trip write queues outlive page navigation and trip switches so queued saves never drop.
const tripWriteChains = new Map();

function acquireStyles() {
  if (!styleSheet) { styleSheet = new CSSStyleSheet(); styleSheet.replaceSync(STYLES); }
  if (styleUsers === 0 && !document.adoptedStyleSheets.includes(styleSheet)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, styleSheet];
  }
  styleUsers += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    styleUsers = Math.max(0, styleUsers - 1);
    if (styleUsers === 0 && styleSheet) {
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== styleSheet);
    }
  };
}

const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const clipKey = clip => `${clip.assetId}:${clip.version}`;
const clockMs = ms => { const s = Math.max(0, Math.floor((Number(ms) || 0) / 1000)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; };
const rangeMs = row => `${clockMs(row.startMs)}–${clockMs(row.endMs)}`;
const fmtMonthDay = d => { const m = String(d || '').match(/^\d{4}-(\d{2})-(\d{2})$/); return m ? `${Number(m[1])} 月 ${Number(m[2])} 日` : ''; };
const tripOptionLabel = t => { const md = fmtMonthDay(t?.date), l = t?.label || '没分趟的', n = Number(t?.clips) || 0; return md ? `${l}，${md}，${n} 条` : `${l}，${n} 条`; };
const defaultTripTitle = t => { const md = fmtMonthDay(t?.date); return md ? `${md}那趟` : '没写日期的一趟'; };

function formatSentAt(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const now = new Date(), hh = String(d.getHours()).padStart(2, '0'), mm = String(d.getMinutes()).padStart(2, '0');
  if (d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate()) return `今天 ${hh}:${mm}`;
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日 ${hh}:${mm}`;
}

function targetMsForRow(row) {
  if (!row) return 0;
  if (row.kind === 'visual') return Number.isInteger(row.bestMs) ? row.bestMs : Math.floor(((Number(row.startMs) || 0) + (Number(row.endMs) || 0)) / 2);
  return Number(row.startMs) || 0;
}

function withMs(base, ms) {
  if (typeof base !== 'string' || !base.trim()) return '';
  const trimmed = base.trim();
  if (/^data:image\//.test(trimmed)) return trimmed;
  try { const u = new URL(trimmed, location.origin); u.searchParams.set('ms', String(Math.max(0, Math.round(ms)))); return u.pathname + u.search; }
  catch { return trimmed; }
}

function clipMeta(clip) {
  const sec = Math.max(0, Math.round((Number(clip.durationMs) || 0) / 1000));
  const shots = clip.rows.filter(r => r.kind === 'visual').length;
  const talks = clip.rows.filter(r => r.kind === 'speech').length;
  return [`${sec} 秒`, shots ? `${shots} 段画面` : '', talks ? `${talks} 句话` : ''].filter(Boolean).join('，');
}

function outLineFor(row) {
  if (row.kind === 'visual') {
    const sub = [row.shot || '', Number.isInteger(row.bestMs) ? `最清楚 ${clockMs(row.bestMs)}` : ''].filter(Boolean).join('，');
    return {t: rangeMs(row), body: row.text, sub};
  }
  return {t: rangeMs(row), body: `说：${row.text}`, sub: ''};
}

function skipNoteText(flagged) {
  if (!flagged.length) return '';
  const kinds = new Set();
  for (const r of flagged) for (const f of (r.flags || [])) kinds.add(f);
  const label = kinds.size === 1 ? (FLAG_LABELS[[...kinds][0]] || '要留意') : '要留意';
  return `有 ${flagged.length} 行${label}，没替你勾`;
}

function buildRightModel(st) {
  const groups = [];
  let rowCount = 0, charCount = 0;
  for (const clip of st.clips) {
    const picked = clip.rows.filter(r => r.picked);
    if (!picked.length) continue;
    const sec = Math.max(0, Math.round((Number(clip.durationMs) || 0) / 1000));
    const sendTitle = clip.sendTitle || clip.title || '', who = clip.who || '';
    charCount += `${sendTitle}${sec}秒`.replace(/\s/g, '').length;
    if (who) charCount += `画面里的人：${who}`.replace(/\s/g, '').length;
    const lines = picked.map(row => {
      const o = outLineFor(row);
      charCount += `${o.t}${o.body}${o.sub}`.replace(/\s/g, '').length;
      rowCount += 1;
      return {row, ...o};
    });
    groups.push({clip, sec, sendTitle, who, lines, rows: picked});
  }
  return {groups, rowCount, chars: rowCount ? Math.max(10, Math.round(charCount / 10) * 10) : 0, sendName: (st.name || '').trim() || defaultTripTitle(st.trip)};
}

const rightSnapshot = right => JSON.stringify({
  name: right.sendName,
  clips: right.groups.map(g => [g.clip.assetId, g.clip.version, g.sendTitle, g.who, g.rows.map(r => [r.rowId, r.digest, r.text])]),
});

function computeDiff(st) {
  const d = {edited: 0, added: 0, removed: 0, labelsChanged: false};
  if (!st.sent) return d;
  for (const clip of st.clips) {
    for (const r of clip.rows) {
      if (r.picked && r.sent === 'changed') d.edited += 1;
      else if (r.picked && (!r.sent || r.sent === 'no')) d.added += 1;
      else if (!r.picked && r.sent && r.sent !== 'no') d.removed += 1;
    }
  }
  d.removed += Math.max(0, Number(st.sent.gone) || 0);
  d.labelsChanged = Boolean(st.sent.labelsChanged);
  return d;
}

function diffText(d) {
  const parts = [d.edited && `改了 ${d.edited} 行`, d.added && `新勾 ${d.added} 行`, d.removed && `少了 ${d.removed} 行`, d.labelsChanged && '改了名字'].filter(Boolean);
  return parts.length ? `和策划台里的不一样：${parts.join('，')}` : '';
}

function designStateFor(st, right, hasSendOp) {
  if (st.view !== 'list') return st.view;
  if (!hasSendOp || st.linkState === 'unsupported') return 'unsupported';
  if (st.linkState === 'unlinked' || st.linkState === 'offline') return st.linkState;
  if (st.sendError) return 'failed';
  if (st.sent) { const d = computeDiff(st); return (d.edited || d.added || d.removed || d.labelsChanged) ? 'changed' : 'sent'; }
  return right.rowCount > 0 ? 'picking' : 'start';
}

function autosizeTextarea(el) {
  if (!el) return;
  el.style.height = 'auto';
  el.style.height = `${Math.max(el.scrollHeight, 25)}px`;
}

const TRANSIENT_CLASSES = new Set(['is-focus', 'is-new']);
const normClass = val => String(val || '').trim().split(/\s+/).filter(c => c && !TRANSIENT_CLASSES.has(c)).sort().join(' ');

function sameDom(a, b) {
  if (!a || !b || a.nodeType !== b.nodeType) return false;
  if (a.nodeType === 3) return a.nodeValue === b.nodeValue;
  if (a.nodeType !== 1) return true;
  if (a.tagName !== b.tagName) return false;
  if (a.tagName === 'INPUT') {
    if (a.type === 'checkbox' || a.type === 'radio') { if (a.checked !== b.checked) return false; }
    else if (a.value !== b.value) return false;
  } else if (a.tagName === 'TEXTAREA' && a.value !== b.value) return false;
  const attrsA = new Map(), attrsB = new Map();
  for (const {name, value} of a.attributes) {
    const v = name === 'class' ? normClass(value) : value;
    if (name === 'class' && !v) continue;
    attrsA.set(name, v);
  }
  for (const {name, value} of b.attributes) {
    const v = name === 'class' ? normClass(value) : value;
    if (name === 'class' && !v) continue;
    attrsB.set(name, v);
  }
  if (attrsA.size !== attrsB.size) return false;
  for (const [k, v] of attrsA) if (attrsB.get(k) !== v) return false;
  if (a.childNodes.length !== b.childNodes.length) return false;
  for (let i = 0; i < a.childNodes.length; i += 1) {
    if (!sameDom(a.childNodes[i], b.childNodes[i])) return false;
  }
  return true;
}

function sameChildren(a, b) {
  if (!a || !b || a.childNodes.length !== b.childNodes.length) return false;
  for (let i = 0; i < a.childNodes.length; i += 1) {
    if (!sameDom(a.childNodes[i], b.childNodes[i])) return false;
  }
  return true;
}

function focusSelectorFor(el) {
  if (!el || el.nodeType !== 1) return '';
  if (el.dataset.ck) return `[data-ck="${CSS.escape(el.dataset.ck)}"]`;
  if (el.dataset.play) return `[data-play="${CSS.escape(el.dataset.play)}"]`;
  if (el.dataset.undo) return `[data-undo="${CSS.escape(el.dataset.undo)}"]`;
  if (el.dataset.edit) return `[data-edit="${CSS.escape(el.dataset.edit)}"]`;
  if (el.dataset.name) return `[data-name="${CSS.escape(el.dataset.name)}"]`;
  if (el.dataset.nameInput) return `[data-name-input="${CSS.escape(el.dataset.nameInput)}"]`;
  if (el.dataset.all) return `[data-all="${CSS.escape(el.dataset.all)}"]`;
  if (el.dataset.who) return `[data-who="${CSS.escape(el.dataset.who)}"][data-val="${CSS.escape(el.dataset.val || '')}"]`;
  if (el.dataset.whoInput) return `[data-who-input="${CSS.escape(el.dataset.whoInput)}"]`;
  if (el.dataset.whoReset) return `[data-who-reset="${CSS.escape(el.dataset.whoReset)}"]`;
  if (el.dataset.row) return `[data-row="${CSS.escape(el.dataset.row)}"]`;
  if (el.dataset.filter) return `[data-filter="${CSS.escape(el.dataset.filter)}"]`;
  if (el.dataset.go) return `[data-go="${CSS.escape(el.dataset.go)}"]`;
  if (el.dataset.stateAction) return `[data-state-action="${CSS.escape(el.dataset.stateAction)}"]`;
  for (const attr of ['send', 'link', 'withdraw', 'sheet', 'ai', 'paper', 'title', 'tripSelect']) {
    if (attr in el.dataset) return `[data-${attr.replace(/[A-Z]/g, m => '-' + m.toLowerCase())}]`;
  }
  return '';
}

function captureFocus(scope, fallbackCardKey = '') {
  const active = document.activeElement;
  if (!active || active === document.body || !scope || !scope.contains(active)) return null;
  const isTextInput = active.matches?.('textarea,input:not([type=checkbox]):not([type=radio])');
  return {
    selector: focusSelectorFor(active),
    rowId: active.closest?.('[data-row]')?.dataset?.row || '',
    cardKey: active.closest?.('[data-card]')?.dataset?.card || fallbackCardKey || '',
    selStart: isTextInput ? active.selectionStart : null,
    selEnd: isTextInput ? active.selectionEnd : null,
  };
}

function restoreFocus(container, saved) {
  if (!saved || !container) return;
  const focusable = el => Boolean(el && !el.disabled && el.isConnected);
  let target = saved.selector ? container.querySelector(saved.selector) : null;
  if (!focusable(target) && saved.rowId) {
    target = container.querySelector(`[data-row="${CSS.escape(saved.rowId)}"]`);
  }
  if (!focusable(target) && saved.cardKey) {
    const card = container.querySelector(`[data-card="${CSS.escape(saved.cardKey)}"]`);
    target = card?.querySelector('[data-name],[data-name-input]') || null;
  }
  if (!focusable(target)) return;
  target.focus({preventScroll: true});
  if (saved.selStart != null && typeof target.setSelectionRange === 'function') {
    try { target.setSelectionRange(saved.selStart, saved.selEnd ?? saved.selStart); } catch { /* ignore */ }
  }
}

const isPageFailure = error => error?.state === 'offline' || error?.state === 'expired';

export function mount(ctx) {
  ensureHeadStyles();
  const releaseStyles = acquireStyles();
  const {root, draft, signal, run, stateBlock} = ctx;

  const hasSendOp = Array.isArray(ctx.catalog) && ctx.catalog.some(i => i?.op === 'trip_text.send');
  const hasLinkOp = Array.isArray(ctx.catalog) && ctx.catalog.some(i => i?.op === 'trip_text.link');
  const hasWithdrawOp = Array.isArray(ctx.catalog) && ctx.catalog.some(i => i?.op === 'trip_text.withdraw');

  const st = {
    view: 'loading', trips: [], tripId: '', trip: null, name: '', clips: [],
    counts: {clips: 0, withSpeech: 0, asksWho: 0, flagged: 0, pickedRows: 0, pickedClips: 0, unreadable: 0},
    hidden: {private: 0, photos: 0}, unseen: {count: 0, assetVersions: []},
    sent: null, linkState: hasSendOp ? 'ready' : 'unsupported',
    filter: 'all', open: false, sending: false, sendError: '', topBanner: '',
    activeRowId: '', activeCardKey: '',
    editingRowId: '', editingDraftText: '', editingNameKey: '', editingWhoKey: '',
    lookBusy: false, lookStatus: '', lookTone: '', titleError: '',
  };

  const rowErrors = new Map(), failedRowDrafts = new Map(), nameErrors = new Map(), whoErrors = new Map();
  const skippedClips = new Set(), frameState = new Map(), activeFrameRow = new Map(), frameSeq = new Map();
  let frameTimer = null, focusReloadTimer = null, linkPollTimer = null;
  let stopLookJob = null, clipModal = null, withdrawDialog = null, openingPlayRow = '';
  let writeChain = Promise.resolve(), writeDepth = 0, writeGen = 0, needReload = false, reloadRunning = false;
  let loadSeq = 0, linkChecked = false, disposed = false;

  // All writes use deskRun (no page abort signal) so switching trips or leaving never drops a save.
  function enqueueWrite(tripId, fn) {
    writeDepth += 1;
    writeGen += 1;
    const prevTrip = tripWriteChains.get(tripId) || Promise.resolve();
    const runTask = async () => {
      try { await fn(); }
      finally {
        writeDepth = Math.max(0, writeDepth - 1);
        if (writeDepth === 0 && needReload && !disposed) drainReload();
      }
    };
    const next = Promise.all([writeChain.catch(() => {}), prevTrip.catch(() => {})]).then(runTask);
    const settled = next.catch(() => {});
    writeChain = settled;
    if (tripId) {
      tripWriteChains.set(tripId, settled);
      settled.then(() => { if (tripWriteChains.get(tripId) === settled) tripWriteChains.delete(tripId); });
    }
    return next;
  }

  function requestQuietReload() {
    needReload = true;
    if (writeDepth === 0 && !reloadRunning && !disposed) drainReload();
  }

  async function drainReload() {
    if (disposed || writeDepth > 0 || !needReload || reloadRunning || !st.tripId || st.view !== 'list') return;
    needReload = false;
    reloadRunning = true;
    const gen = writeGen, reqTrip = st.tripId;
    try {
      const {data} = await run('trip_text.show', {tripId: reqTrip}, {signal});
      if (disposed || signal.aborted || st.tripId !== reqTrip) return;
      if (writeDepth > 0 || writeGen !== gen) { needReload = true; return; }
      applyShowAndPatch(data);
    } catch { /* keep current view on silent reload failure */ }
    finally {
      reloadRunning = false;
      if (!disposed && writeDepth === 0 && needReload) drainReload();
    }
  }

  const wrap = document.createElement('div');
  wrap.className = 'ftr ty-body';
  wrap.dataset.designState = 'loading';
  root.replaceChildren(wrap);

  const fitOut = () => {
    if (disposed) return;
    const grid = wrap.querySelector('.ftr-grid');
    if (grid) wrap.style.setProperty('--ftr-out-h', `${Math.max(320, window.innerHeight - Math.max(16, grid.getBoundingClientRect().top) - 16)}px`);
  };
  window.addEventListener('scroll', fitOut, {passive: true, capture: true, signal});
  window.addEventListener('resize', fitOut, {signal});

  const findRow = rowId => { for (const clip of st.clips) for (const row of clip.rows) if (row.rowId === rowId) return {clip, row}; return null; };
  const findClip = key => st.clips.find(c => clipKey(c) === key) || null;
  const visibleClips = () => {
    let list = st.clips.filter(c => c.rows.length > 0);
    if (st.filter === 'talk') list = list.filter(c => c.rows.some(r => r.kind === 'speech'));
    else if (st.filter === 'nowho') list = list.filter(c => c.asksWho);
    else if (st.filter === 'flag') list = list.filter(c => c.rows.some(r => r.flags?.length));
    else if (st.filter === 'picked') list = list.filter(c => c.rows.some(r => r.picked));
    return list;
  };
  const filterCounts = () => ({
    all: st.clips.length,
    talk: st.clips.filter(c => c.rows.some(r => r.kind === 'speech')).length,
    nowho: st.clips.filter(c => c.asksWho).length,
    flag: st.clips.filter(c => c.rows.some(r => r.flags?.length)).length,
    picked: st.clips.filter(c => c.rows.some(r => r.picked)).length,
  });

  function ensureActiveFocusTargets(vis) {
    const allIds = [];
    for (const c of vis) for (const r of c.rows) allIds.push(r.rowId);
    if (!allIds.length) { st.activeRowId = ''; st.activeCardKey = vis[0] ? clipKey(vis[0]) : ''; return; }
    if (!st.activeRowId || !allIds.includes(st.activeRowId)) st.activeRowId = allIds[0];
    const owner = findRow(st.activeRowId);
    if (!st.activeCardKey || !vis.some(c => clipKey(c) === st.activeCardKey)) {
      st.activeCardKey = owner ? clipKey(owner.clip) : clipKey(vis[0]);
    }
  }

  function setActiveCard(key) {
    if (!key || st.activeCardKey === key) return;
    const prevKey = st.activeCardKey;
    st.activeCardKey = key;
    const toggle = (k, val) => {
      const card = k && wrap.querySelector(`[data-card="${CSS.escape(k)}"]`);
      if (!card) return;
      card.querySelectorAll('[data-card-tab]').forEach(el => { el.tabIndex = val; });
    };
    toggle(prevKey, -1);
    toggle(key, 0);
  }

  function headHtml() {
    const showSelect = st.view !== 'empty' && st.trips.length > 0;
    const opts = st.trips.map(t => `<option value="${esc(t.tripId)}"${t.tripId === st.tripId ? ' selected' : ''} data-design-data>${esc(tripOptionLabel(t))}</option>`).join('');
    return `<header class="wf-head" data-design-id="ftr-head">
      <div><small class="wf-crumb ty-note"><button class="ty-note" type="button" data-go="library">素材库</button></small>
        <h1 class="ty-page-title">传文字到策划台</h1>
        <p class="ftr-sub ty-note">画面和声音留在这台电脑，只传你勾的字。</p></div>
      ${showSelect ? `<div class="wf-acts"><select class="ftr-trip" aria-label="选一趟" data-design-id="ftr-trip" data-trip-select${st.sending ? ' disabled' : ''}>${opts}</select></div>` : ''}
    </header>`;
  }

  function filterHtml() {
    const c = filterCounts();
    const b = (k, n) => `<button type="button" class="ty-body" data-filter="${k}" aria-pressed="${st.filter === k}">${FILTER_LABELS[k]}<i data-design-data>${n}</i></button>`;
    return `<div class="ftr-bar"><div class="lib-wants" role="group" aria-label="筛选" data-design-id="ftr-filter">${b('all', c.all)}${b('talk', c.talk)}${b('nowho', c.nowho)}${b('flag', c.flag)}${b('picked', c.picked)}</div><small class="ftr-keys ty-note" data-design-id="ftr-keys">上下键换行，空格勾选，回车改字</small></div>`;
  }

  function frameHtml(clip) {
    const key = clipKey(clip), fs = frameState.get(key);
    if (fs?.gone) return `<div class="ftr-frame is-gone" data-design-id="ftr-frame-gone" data-frame="${esc(key)}">${ICON.gone}<span class="ty-note">${esc(fs.msg)}</span></div>`;
    const row = activeFrameRow.get(key) || clip.rows[0], ms = targetMsForRow(row);
    const src = withMs((row && row.frame) || clip.frame, ms);
    if (!src) return `<div class="ftr-frame is-gone" data-design-id="ftr-frame-gone" data-frame="${esc(key)}">${ICON.gone}<span class="ty-note">画面暂时取不到</span></div>`;
    return `<div class="ftr-frame" data-design-id="ftr-frame" data-frame="${esc(key)}"><img src="${esc(src)}" alt="" loading="lazy" data-frame-img="${esc(key)}"><span class="ftr-tc ty-label" data-design-data>${clockMs(ms)}</span></div>`;
  }

  function whoHtml(clip, cardTab) {
    const key = clipKey(clip);
    const err = whoErrors.get(key);
    const errHtml = err ? `<span class="ftr-inline-err ty-note" role="alert">${esc(err)}</span>` : '';
    if (st.editingWhoKey === key) {
      return `<div class="ftr-who" data-design-id="ftr-who"><span class="ty-body">画面里的人是谁？</span><input class="ty-body" data-who-input="${esc(key)}" aria-label="写别的" maxlength="12" value="${esc(clip.who || '')}">${errHtml}</div>`;
    }
    if (clip.who) {
      return `<div class="ftr-who is-set" data-design-id="ftr-who-set"><span class="ty-body">画面里的人：<span data-design-data>${esc(clip.who)}</span></span><button type="button" class="ftr-link ty-body" data-card-tab tabindex="${cardTab}" data-who-reset="${esc(key)}">改</button>${errHtml}</div>`;
    }
    if (!clip.asksWho) return '';
    const chips = ['我', '朋友', '家人'].map(w => `<button type="button" class="ty-body" data-card-tab tabindex="${cardTab}" aria-pressed="false" data-who="${esc(key)}" data-val="${w}">${w}</button>`).join('');
    return `<div class="ftr-who" role="group" aria-label="画面里的人是谁？" data-design-id="ftr-who"><span class="ty-body">画面里的人是谁？</span><div class="lib-wants">${chips}<button type="button" class="ty-body" data-card-tab tabindex="${cardTab}" aria-pressed="false" data-who="${esc(key)}" data-val="__other">写别的</button></div>${errHtml}</div>`;
  }

  function rowHtml(row, cardTab) {
    const on = Boolean(row.picked), editing = st.editingRowId === row.rowId, isActive = st.activeRowId === row.rowId;
    const marks = [];
    for (const f of (row.flags || [])) if (FLAG_LABELS[f]) marks.push(`<span class="ftr-pill is-warn ty-label">${FLAG_LABELS[f]}</span>`);
    if (st.sent) {
      if (on && row.sent === 'changed') marks.push('<span class="ftr-pill is-warn ty-label">改过，还没重传</span>');
      else if (on && (!row.sent || row.sent === 'no')) marks.push('<span class="ftr-pill is-warn ty-label">还没传</span>');
      else if (!on && row.sent && row.sent !== 'no') marks.push('<span class="ftr-pill is-quiet ty-label">策划台里还有</span>');
    }
    if (row.edited && !(st.sent && row.sent === 'yes')) {
      if (!st.sent || !row.sent || row.sent === 'no') marks.push('<span class="ftr-pill is-quiet ty-label">你改过</span>');
      marks.push(`<button type="button" class="ftr-undo ty-note" data-card-tab tabindex="${cardTab}" data-undo="${esc(row.rowId)}">撤回</button>`);
    }
    const tags = marks.length ? `<span class="ftr-tags">${marks.join('')}</span>` : '';
    const textPart = editing
      ? `<textarea class="ftr-edit ty-body" rows="1" maxlength="2000" data-edit="${esc(row.rowId)}" aria-label="改这一行文字">${esc(st.editingDraftText)}</textarea>`
      : `<span class="ftr-text" data-text="${esc(row.rowId)}">${esc(row.text)}</span>`;
    const isVisual = row.kind === 'visual', hasScale = isVisual && Boolean(row.shot);
    const bestPart = isVisual && Number.isInteger(row.bestMs) ? `<span class="ftr-best ty-note">最清楚 ${clockMs(row.bestMs)}</span>` : '';
    const body = isVisual
      ? `${hasScale ? `<span class="ftr-scale">${esc(row.shot)}</span>` : ''}<span class="ftr-main">${textPart}${bestPart}${tags}</span>`
      : `<span class="ftr-q">「</span><span class="ftr-main">${textPart}<span class="ftr-qe">」</span>${tags}</span>`;
    const err = rowErrors.get(row.rowId);
    return `<li class="ftr-row${on ? ' is-on' : ''}${editing ? ' is-editing' : ''}" data-row="${esc(row.rowId)}" data-kind="${isVisual ? 's' : 't'}" tabindex="${isActive ? '0' : '-1'}" data-design-id="ftr-row-${isVisual ? 'shot' : 'talk'}">
      <label class="ck"><input type="checkbox" tabindex="-1" data-ck="${esc(row.rowId)}"${on ? ' checked' : ''}${st.sending ? ' disabled' : ''} aria-labelledby="tx-${esc(row.rowId)}"></label>
      <button type="button" class="ftr-t ty-body" data-card-tab tabindex="${cardTab}" data-play="${esc(row.rowId)}">${rangeMs(row)}</button>
      <span class="ftr-kind">${isVisual ? ICON.shot : ICON.talk}</span>
      <div class="ftr-tx ty-body${isVisual && !hasScale ? ' is-noscale' : ''}" id="tx-${esc(row.rowId)}">${body}</div>
      ${err ? `<p class="ftr-row-err ty-note" role="alert">${esc(err)}</p>` : ''}
    </li>`;
  }

  function cardHtml(clip) {
    const key = clipKey(clip), cardTab = key === st.activeCardKey ? '0' : '-1';
    const pickable = clip.rows.filter(r => !r.flags?.length);
    const allOn = pickable.length > 0 && pickable.every(r => r.picked);
    const skipMsg = skippedClips.has(key) ? skipNoteText(clip.rows.filter(r => r.flags?.length && !r.picked)) : '';
    const sentN = st.sent ? clip.rows.filter(r => r.sent && r.sent !== 'no').length : 0;
    const nameErr = nameErrors.get(key);
    const nameHtml = st.editingNameKey === key
      ? `<input class="ftr-name-input ty-row-title" maxlength="30" data-name-input="${esc(key)}" aria-label="视频名字" value="${esc(clip.sendTitle || '')}">`
      : `<button type="button" class="ftr-name ty-row-title" data-name="${esc(key)}" data-card-tab tabindex="${cardTab}" data-design-data>${esc(clip.sendTitle || clip.title || '')}</button>`;
    const allBtn = pickable.length ? `<button type="button" class="ftr-all ty-body" data-card-tab tabindex="${cardTab}" data-all="${esc(key)}"${st.sending ? ' disabled' : ''}>${allOn ? '整条取消' : '整条勾上'}</button>` : '';
    return `<article class="ftr-card" data-card="${esc(key)}" data-design-id="ftr-card">
      ${frameHtml(clip)}
      <div class="ftr-body">
        <div class="ftr-chead">
          ${nameHtml}${nameErr ? `<span class="ftr-inline-err ty-note" role="alert">${esc(nameErr)}</span>` : ''}
          <span class="ftr-meta ty-note">${clipMeta(clip)}</span>
          ${sentN ? `<span class="ftr-sentn ty-note" data-design-id="ftr-card-sent">已传 <span data-design-data>${sentN}</span> 行</span>` : ''}
          ${allBtn}
        </div>
        ${whoHtml(clip, cardTab)}
        <ol class="ftr-rows">${clip.rows.map(r => rowHtml(r, cardTab)).join('')}</ol>
        ${skipMsg ? `<p class="ftr-foot-note ty-note" data-design-id="ftr-card-skip"><span class="ftr-dot" aria-hidden="true"></span>${esc(skipMsg)}</p>` : ''}
      </div>
    </article>`;
  }

  function unseenHtml() {
    if (!st.unseen?.count || st.filter !== 'all') return '';
    const thumbs = [];
    for (const ref of (st.unseen.assetVersions || [])) {
      const clip = st.clips.find(c => c.assetId === ref.assetId && c.version === ref.version);
      if (clip?.frame) thumbs.push(frameUrlFor(clip.frame, 320));
      if (thumbs.length >= 4) break;
    }
    const thumbsHtml = thumbs.length
      ? `<div class="ftr-thumbs${thumbs.length === 1 ? ' is-one' : ''}" aria-hidden="true">${thumbs.map(src => `<img src="${esc(src)}" alt="" loading="lazy">`).join('')}</div>`
      : `<div class="ftr-frame is-gone" aria-hidden="true">${ICON.shot}</div>`;
    return `<article class="ftr-card ftr-unseen" data-design-id="ftr-unseen">
      ${thumbsHtml}
      <div class="ftr-body">
        <h3 class="ty-row-title"><span data-design-data>${st.unseen.count}</span> 条还没逐段看过</h3>
        <div class="ftr-ai-row"><button type="button" class="ftr-ai ty-body" data-ai${st.sending || st.lookBusy ? ' disabled' : ''}>${ICON.spark}<span>AI 一键看图</span></button><span class="ftr-quota ty-note">用 Codex 额度</span></div>
        ${st.lookStatus ? `<p class="ftr-ai-note ty-note${st.lookTone === 'warn' ? ' is-warn' : ''}" role="${st.lookTone === 'warn' ? 'alert' : 'status'}">${esc(st.lookStatus)}</p>` : ''}
      </div>
    </article>`;
  }

  function endsHtml() {
    const lines = [
      st.hidden?.private > 0 && `<span>${st.hidden.private} 条标了「先别公开」，没列出来</span>`,
      st.hidden?.photos > 0 && `<span>${st.hidden.photos} 张照片没列出来，这一页只管视频</span>`,
      st.counts?.unreadable > 0 && `<span>有 ${st.counts.unreadable} 行格式坏了，没列出来</span>`,
    ].filter(Boolean);
    return lines.length ? `<div class="ftr-end ty-note" data-design-id="ftr-list-end">${lines.join('')}</div>` : '';
  }

  function listHtml() {
    const vis = visibleClips();
    ensureActiveFocusTargets(vis);
    const banner = st.topBanner ? `<p class="ftr-fail ty-body" role="alert" data-top-banner>${esc(st.topBanner)}</p>` : '';
    if (!vis.length && st.filter !== 'all') return banner + stateBlock('filtered', {filter: FILTER_LABELS[st.filter] || ''});
    return banner + vis.map(c => cardHtml(c)).join('') + unseenHtml() + endsHtml();
  }

  function paperHtml(right) {
    const groupsHtml = right.groups.map(g => {
      const who = g.who ? `<p class="ftr-l ftr-lw ty-body">画面里的人：${esc(g.who)}</p>` : '';
      const lines = g.lines.map(item => {
        const ch = Boolean(st.sent) && (item.row.sent === 'changed' || !item.row.sent || item.row.sent === 'no');
        return `<p class="ftr-l ty-body${ch ? ' is-changed' : ''}" data-line="${esc(item.row.rowId)}"><span class="ftr-lt">${item.t}</span><span class="ftr-lb">${esc(item.body)}</span>${item.sub ? `<span class="ftr-ls ty-note">${esc(item.sub)}</span>` : ''}</p>`;
      }).join('');
      return `<section class="ftr-g" data-design-id="ftr-out-group"><h3 class="ty-row-title">${esc(g.sendTitle)}<span class="ftr-dur ty-note">${g.sec} 秒</span></h3>${who}${lines}</section>`;
    }).join('');
    return `<div class="ftr-sheet">${groupsHtml || '<p class="ftr-empty ty-body" data-design-id="ftr-out-empty">还没勾。勾了哪行，哪行就出现在这里。</p>'}</div>`;
  }

  function footHtml(right) {
    const diffMsg = diffText(computeDiff(st));
    let status = '', why = '', btn = '';
    if (st.sendError) status = `<div class="ftr-fail ty-body" role="alert" data-design-id="ftr-fail">${esc(st.sendError)}</div>`;
    else if (st.sent) {
      const when = formatSentAt(st.sent.at);
      status = `<div class="ftr-sent" data-design-id="ftr-sent"><span class="ty-body">已传 <span data-design-data>${st.sent.rows}</span> 行${when ? `，<span data-design-data>${esc(when)}</span>` : ''}</span><button type="button" class="ftr-link ty-note" data-withdraw${st.sending || !hasWithdrawOp ? ' disabled' : ''}>撤回这一趟</button></div>`;
    }
    const pri = (label, attrs = '') => `<button type="button" class="btn btn--pri ftr-go ty-body" data-send ${attrs}>${label}</button>`;
    if (st.sending) btn = pri('正在传', 'disabled');
    else if (!hasSendOp || st.linkState === 'unsupported') { why = '<p class="ftr-why is-warn ty-note">策划台还收不了，勾好的都在</p>'; btn = pri('传到策划台', 'disabled'); }
    else if (st.linkState === 'unlinked') { why = '<p class="ftr-why is-warn ty-note">还没连策划台，勾好的都在</p>'; btn = '<button type="button" class="btn btn--pri ftr-go ty-body" data-link>去连接</button>'; }
    else if (st.linkState === 'offline') { why = '<p class="ftr-why is-warn ty-note">策划台连不上，勾好的都在，连上再传</p>'; btn = pri('传到策划台', 'disabled'); }
    else if (st.sendError) btn = pri('再传一次');
    else if (st.sent && diffMsg) { why = `<p class="ftr-why is-diff ty-note" data-design-id="ftr-diff">${esc(diffMsg)}</p>`; btn = pri('更新到策划台'); }
    else if (st.sent) btn = '';
    else if (!right.rowCount) { why = '<p class="ftr-why ty-note">先勾要传的</p>'; btn = pri('传到策划台', 'disabled'); }
    else btn = pri('传到策划台');
    const sum = right.rowCount ? `<b class="ty-row-title"><span data-design-data>${right.rowCount}</span> 行，约 <span data-design-data>${right.chars}</span> 字</b>` : '';
    return `${status}<div class="ftr-sum" data-design-id="ftr-sum">${sum}<small>只有你看得到</small><small>不传画面、声音、文件名和存放位置</small></div>
      <button type="button" class="btn ftr-sheet-tog ty-body" data-sheet aria-expanded="${st.open}">${st.open ? '收起' : '看原文'}</button>${why}${btn}`;
  }

  function outHtml(right) {
    return `<aside class="ftr-out${st.open ? ' is-open' : ''}" aria-label="策划台会收到" data-design-id="ftr-out">
      <div class="ftr-ohead">
        <h2 class="sec-title ty-section-title">策划台会收到</h2>
        <label data-field class="ty-field-label">这一趟叫<input class="ty-body" data-title value="${esc(st.name)}" placeholder="${esc(defaultTripTitle(st.trip))}" maxlength="30"${st.sending ? ' disabled' : ''}></label>
        ${st.titleError ? `<p class="ftr-inline-err ty-note" role="alert" data-title-err>${esc(st.titleError)}</p>` : ''}
        <small>只在策划台显示，不想传的地名别写进来</small>
      </div>
      <div class="ftr-paper" tabindex="0" aria-live="polite" data-paper>${paperHtml(right)}</div>
      <div class="ftr-foot" data-foot>${footHtml(right)}</div>
    </aside>`;
  }

  function renderAll() {
    if (disposed) return;
    wrap.classList.toggle('is-sending', st.sending);
    if (st.view === 'loading') {
      const card = '<div class="ftr-card ftr-skel"><i class="ftr-frame"></i><div><i class="ftr-skbar w40"></i><i class="ftr-skbar w90"></i><i class="ftr-skbar w76"></i><i class="ftr-skbar w84"></i></div></div>';
      wrap.dataset.designState = 'loading';
      wrap.innerHTML = headHtml() + `<div class="ftr-bar ftr-skel"><i class="skel-pill"></i></div><div class="ftr-grid" aria-busy="true"><div class="ftr-list">${card}${card}${card}</div><div class="ftr-out ftr-skel"><i class="ftr-skbar w50"></i><i class="ftr-skbar w100 h40"></i><i class="ftr-skbar w100 h180"></i><i class="ftr-skbar w100 h44"></i></div></div>`;
      return;
    }
    if (st.view === 'empty') { wrap.dataset.designState = 'empty'; wrap.innerHTML = headHtml() + stateBlock('empty', {title: '还没有逐段看过的视频', detail: '先在整理台收一趟，再让 AI 看一遍', label: '去整理台', action: 'inbox'}); return; }
    if (st.view === 'denied') { wrap.dataset.designState = 'denied'; wrap.innerHTML = headHtml() + stateBlock('denied'); return; }
    if (st.view === 'error') { wrap.dataset.designState = 'error'; wrap.innerHTML = headHtml() + stateBlock('error', {title: '素材清单读不出来', detail: '素材都在，没有改动', label: '再读一次'}); return; }
    const right = buildRightModel(st);
    wrap.dataset.designState = designStateFor(st, right, hasSendOp);
    wrap.innerHTML = headHtml() + filterHtml() + `<div class="ftr-grid"><div class="ftr-list" data-list>${listHtml()}</div>${outHtml(right)}</div>`;
    bindFrameListeners(wrap);
    requestAnimationFrame(fitOut);
  }

  const notifyPageFailure = error => {
    if (!disposed && isPageFailure(error)) ctx.onFailure?.(error);
  };

  function refreshRight(flashIds = []) {
    if (disposed || st.view !== 'list') return;
    const paper = wrap.querySelector('[data-paper]'), foot = wrap.querySelector('[data-foot]');
    if (!paper || !foot) return;
    const right = buildRightModel(st);
    wrap.dataset.designState = designStateFor(st, right, hasSendOp);

    const tmpPaper = document.createElement('div');
    tmpPaper.innerHTML = paperHtml(right);
    const freshSheet = tmpPaper.firstElementChild;
    const curSheet = paper.firstElementChild;
    if (!curSheet || !freshSheet || !sameDom(curSheet, freshSheet)) {
      const savedPaper = captureFocus(paper);
      const keepScroll = paper.scrollTop;
      if (freshSheet) paper.replaceChildren(freshSheet);
      else paper.innerHTML = paperHtml(right);
      paper.scrollTop = keepScroll;
      restoreFocus(paper, savedPaper);
    }

    const tmpFoot = document.createElement('div');
    tmpFoot.innerHTML = footHtml(right);
    if (!sameChildren(foot, tmpFoot)) {
      const savedFoot = captureFocus(foot);
      foot.replaceChildren(...tmpFoot.childNodes);
      restoreFocus(foot, savedFoot);
    }

    const titleErr = wrap.querySelector('[data-title-err]');
    if (st.titleError && !titleErr) {
      wrap.querySelector('.ftr-ohead label[data-field]')?.insertAdjacentHTML('afterend', `<p class="ftr-inline-err ty-note" role="alert" data-title-err>${esc(st.titleError)}</p>`);
    } else if (st.titleError && titleErr) {
      if (titleErr.textContent !== st.titleError) titleErr.textContent = st.titleError;
    } else if (!st.titleError && titleErr) {
      titleErr.remove();
    }
    let scrolled = false;
    for (const id of flashIds) {
      const el = paper.querySelector(`[data-line="${CSS.escape(id)}"]`);
      if (el) {
        el.classList.remove('is-new');
        void el.offsetWidth;
        el.classList.add('is-new');
        if (!scrolled) {
          const b = paper.getBoundingClientRect(), e = el.getBoundingClientRect();
          if (e.top < b.top || e.bottom > b.bottom) paper.scrollTop += e.top - b.top - 24;
          scrolled = true;
        }
      }
    }
    const bar = wrap.querySelector('.ftr-bar');
    if (bar) {
      const tmpBar = document.createElement('div');
      tmpBar.innerHTML = filterHtml();
      const freshBar = tmpBar.firstElementChild;
      if (freshBar && !sameDom(bar, freshBar)) {
        const savedBar = captureFocus(bar);
        bar.replaceWith(freshBar);
        restoreFocus(freshBar, savedBar);
      }
    }
  }

  function sameSiblingsAfter(nodeA, nodeB) {
    let a = nodeA?.nextSibling || null;
    let b = nodeB?.nextSibling || null;
    while (a && b) {
      if (!sameDom(a, b)) return false;
      a = a.nextSibling;
      b = b.nextSibling;
    }
    return !a && !b;
  }

  function syncSiblingsAfter(nodeA, nodeB, focusScope, cardKey) {
    if (sameSiblingsAfter(nodeA, nodeB)) return;
    const active = document.activeElement;
    const saved = active && active !== nodeA && focusScope?.contains(active) ? captureFocus(focusScope, cardKey) : null;
    while (nodeA.nextSibling) nodeA.nextSibling.remove();
    const frag = document.createDocumentFragment();
    while (nodeB.nextSibling) frag.append(nodeB.nextSibling);
    nodeA.parentNode.append(frag);
    if (saved) restoreFocus(wrap, saved);
  }

  function patchEditingRow(oldRow, freshRow, key) {
    oldRow.classList.toggle('is-on', freshRow.classList.contains('is-on'));
    oldRow.classList.toggle('is-editing', freshRow.classList.contains('is-editing'));
    const nextTab = freshRow.getAttribute('tabindex');
    if (oldRow.getAttribute('tabindex') !== nextTab) oldRow.setAttribute('tabindex', nextTab);
    const oldCk = oldRow.querySelector('[data-ck]'), freshCk = freshRow.querySelector('[data-ck]');
    if (oldCk && freshCk) {
      if (oldCk.checked !== freshCk.checked) oldCk.checked = freshCk.checked;
      if (oldCk.disabled !== freshCk.disabled) oldCk.disabled = freshCk.disabled;
    }
    const oldT = oldRow.querySelector('.ftr-t'), freshT = freshRow.querySelector('.ftr-t');
    if (oldT && freshT) {
      if (oldT.textContent !== freshT.textContent) oldT.textContent = freshT.textContent;
      if (oldT.tabIndex !== freshT.tabIndex) oldT.tabIndex = freshT.tabIndex;
    }
    const oldTx = oldRow.querySelector('.ftr-tx'), freshTx = freshRow.querySelector('.ftr-tx');
    if (oldTx && freshTx) {
      oldTx.classList.toggle('is-noscale', freshTx.classList.contains('is-noscale'));
      const oldScale = oldTx.querySelector('.ftr-scale'), freshScale = freshTx.querySelector('.ftr-scale');
      if (oldScale && freshScale) {
        if (oldScale.textContent !== freshScale.textContent) oldScale.textContent = freshScale.textContent;
      } else if (oldScale && !freshScale) {
        oldScale.remove();
      } else if (!oldScale && freshScale) {
        oldTx.insertBefore(freshScale, oldTx.firstChild);
      }
      const oldTa = oldTx.querySelector('[data-edit]'), freshTa = freshTx.querySelector('[data-edit]');
      if (oldTa && freshTa) syncSiblingsAfter(oldTa, freshTa, oldTx, key);
    }
    const oldErr = oldRow.querySelector('.ftr-row-err'), freshErr = freshRow.querySelector('.ftr-row-err');
    if (oldErr && freshErr) {
      if (oldErr.textContent !== freshErr.textContent) oldErr.textContent = freshErr.textContent;
    } else if (oldErr && !freshErr) {
      oldErr.remove();
    } else if (!oldErr && freshErr) {
      oldRow.append(freshErr);
    }
  }

  function syncRowsInPlace(oldRowsEl, freshRowsEl, key) {
    const oldRowMap = new Map();
    for (const el of oldRowsEl.children) {
      if (el.dataset?.row) oldRowMap.set(el.dataset.row, el);
    }
    const freshRows = [...freshRowsEl.children];
    const freshIds = new Set(freshRows.map(el => el.dataset.row));
    let saved = null;
    for (const [rid, oldRow] of oldRowMap) {
      if (!freshIds.has(rid)) {
        if (!saved && oldRow.contains(document.activeElement)) saved = captureFocus(oldRow, key);
        oldRow.remove();
      }
    }
    const editRowCandidate = st.editingRowId && freshIds.has(st.editingRowId) ? oldRowMap.get(st.editingRowId) : null;
    const editLi = editRowCandidate?.querySelector('[data-edit]') ? editRowCandidate : null;
    let prevNode = null;
    for (let i = 0; i < freshRows.length; i += 1) {
      const freshRow = freshRows[i];
      const rid = freshRow.dataset.row;
      const oldRow = oldRowMap.get(rid);
      let liveNode;
      if (oldRow && oldRow === editLi) {
        patchEditingRow(oldRow, freshRow, key);
        liveNode = oldRow;
      } else if (oldRow) {
        if (!sameDom(oldRow, freshRow)) {
          if (!saved && oldRow.contains(document.activeElement)) saved = captureFocus(oldRow, key);
          oldRow.replaceWith(freshRow);
          liveNode = freshRow;
        } else {
          liveNode = oldRow;
        }
      } else {
        liveNode = freshRow;
      }
      if (liveNode !== editLi) {
        if (i === 0) {
          if (oldRowsEl.firstElementChild !== liveNode) oldRowsEl.insertBefore(liveNode, oldRowsEl.firstElementChild);
        } else if (prevNode && prevNode.nextElementSibling !== liveNode) {
          prevNode.after(liveNode);
        }
      }
      prevNode = liveNode;
    }
    if (saved) restoreFocus(wrap, saved);
  }

  function patchCardBody(oldBody, freshBody, key) {
    const oldHead = oldBody.querySelector('.ftr-chead');
    const freshHead = freshBody.querySelector('.ftr-chead');
    if (oldHead && freshHead) {
      const oldNameInp = st.editingNameKey === key ? oldHead.querySelector('[data-name-input]') : null;
      const freshNameInp = freshHead.querySelector('[data-name-input]');
      if (oldNameInp && freshNameInp) {
        syncSiblingsAfter(oldNameInp, freshNameInp, oldHead, key);
      } else if (!sameDom(oldHead, freshHead)) {
        const saved = captureFocus(oldHead, key);
        oldHead.replaceWith(freshHead);
        restoreFocus(wrap, saved);
      }
    }

    const oldWho = oldBody.querySelector('.ftr-who');
    const freshWho = freshBody.querySelector('.ftr-who');
    if (oldWho && freshWho) {
      const oldWhoInp = st.editingWhoKey === key ? oldWho.querySelector('[data-who-input]') : null;
      const freshWhoInp = freshWho.querySelector('[data-who-input]');
      if (oldWhoInp && freshWhoInp) {
        syncSiblingsAfter(oldWhoInp, freshWhoInp, oldWho, key);
      } else if (!sameDom(oldWho, freshWho)) {
        const saved = captureFocus(oldWho, key);
        oldWho.replaceWith(freshWho);
        restoreFocus(wrap, saved);
      }
    } else if (oldWho && !freshWho) {
      const saved = captureFocus(oldWho, key);
      oldWho.remove();
      restoreFocus(wrap, saved);
    } else if (!oldWho && freshWho) {
      const liveHead = oldBody.querySelector('.ftr-chead');
      if (liveHead) liveHead.after(freshWho);
      else oldBody.prepend(freshWho);
    }

    const oldRowsEl = oldBody.querySelector('.ftr-rows');
    const freshRowsEl = freshBody.querySelector('.ftr-rows');
    if (oldRowsEl && freshRowsEl) syncRowsInPlace(oldRowsEl, freshRowsEl, key);

    const oldFoot = oldBody.querySelector('.ftr-foot-note');
    const freshFoot = freshBody.querySelector('.ftr-foot-note');
    if (oldFoot && freshFoot) {
      if (!sameDom(oldFoot, freshFoot)) oldFoot.replaceWith(freshFoot);
    } else if (oldFoot && !freshFoot) {
      oldFoot.remove();
    } else if (!oldFoot && freshFoot) {
      oldBody.append(freshFoot);
    }
  }

  function refreshCard(key, {keepFrame = true} = {}) {
    if (disposed || st.view !== 'list') return;
    const clip = findClip(key), old = wrap.querySelector(`[data-card="${CSS.escape(key)}"]`);
    if (!clip || !old) return;
    const oldFrame = old.querySelector('.ftr-frame');
    const oldBody = old.querySelector('.ftr-body');
    const tmp = document.createElement('div');
    tmp.innerHTML = cardHtml(clip);
    const fresh = tmp.firstElementChild;
    const freshFrame = fresh.querySelector('.ftr-frame');
    const freshBody = fresh.querySelector('.ftr-body');
    const fs = frameState.get(key);
    const reuseOldFrame = Boolean(keepFrame && oldFrame && !fs?.gone && !oldFrame.classList.contains('is-gone'));
    const frameSame = reuseOldFrame || Boolean(oldFrame && freshFrame && sameDom(oldFrame, freshFrame));
    if (!frameSame && oldFrame && freshFrame) {
      oldFrame.replaceWith(freshFrame);
      bindFrameListeners(old);
    }
    if (oldBody && freshBody) patchCardBody(oldBody, freshBody, key);
  }

  function findEditingCardKey() {
    if (st.editingNameKey) return st.editingNameKey;
    if (st.editingWhoKey) return st.editingWhoKey;
    if (st.editingRowId) {
      const found = findRow(st.editingRowId);
      if (found) return clipKey(found.clip);
    }
    return '';
  }

  function refreshListQuiet() {
    if (disposed || st.view !== 'list') return;
    const listEl = wrap.querySelector('[data-list]');
    if (!listEl) return;
    const vis = visibleClips();
    ensureActiveFocusTargets(vis);
    const curBanner = listEl.querySelector('[data-top-banner]');
    if (st.topBanner && !curBanner) listEl.insertAdjacentHTML('afterbegin', `<p class="ftr-fail ty-body" role="alert" data-top-banner>${esc(st.topBanner)}</p>`);
    else if (st.topBanner && curBanner) { if (curBanner.textContent !== st.topBanner) curBanner.textContent = st.topBanner; }
    else if (!st.topBanner && curBanner) curBanner.remove();

    const filteredEmpty = !vis.length && st.filter !== 'all';
    if (filteredEmpty || listEl.querySelector('.desk-state')) {
      const saved = captureFocus(listEl);
      const y = window.scrollY;
      listEl.innerHTML = listHtml();
      bindFrameListeners(listEl);
      window.scrollTo(0, y);
      restoreFocus(listEl, saved);
      return;
    }

    const existingCards = new Map();
    for (const el of listEl.querySelectorAll(':scope > [data-card]')) {
      existingCards.set(el.dataset.card, el);
    }
    const nextKeys = vis.map(c => clipKey(c));
    const nextSet = new Set(nextKeys);
    let saved = null;
    for (const [k, cardEl] of existingCards) {
      if (!nextSet.has(k)) {
        if (!saved && cardEl.contains(document.activeElement)) saved = captureFocus(cardEl, k);
        cardEl.remove();
      }
    }
    const editCardKey = findEditingCardKey();
    const editCardEl = editCardKey && nextSet.has(editCardKey) ? existingCards.get(editCardKey) || null : null;
    const topBannerEl = listEl.querySelector(':scope > [data-top-banner]');
    let prevNode = topBannerEl || null;
    for (let i = 0; i < vis.length; i += 1) {
      const clip = vis[i];
      const key = nextKeys[i];
      let cardEl = existingCards.get(key);
      let isNew = false;
      if (cardEl) {
        refreshCard(key, {keepFrame: true});
      } else {
        const t = document.createElement('div');
        t.innerHTML = cardHtml(clip);
        cardEl = t.firstElementChild;
        isNew = true;
      }
      if (cardEl !== editCardEl) {
        if (!prevNode) {
          if (listEl.firstElementChild !== cardEl) listEl.insertBefore(cardEl, listEl.firstElementChild);
        } else if (prevNode.nextElementSibling !== cardEl) {
          prevNode.after(cardEl);
        }
      }
      if (isNew) bindFrameListeners(cardEl);
      prevNode = cardEl;
    }
    if (saved) restoreFocus(wrap, saved);

    const syncTail = (sel, markup, beforeSel) => {
      const old = listEl.querySelector(sel);
      if (old && markup) {
        const t = document.createElement('div');
        t.innerHTML = markup;
        const fresh = t.firstElementChild;
        if (fresh && !sameDom(old, fresh)) {
          const tailSaved = captureFocus(old);
          old.replaceWith(fresh);
          restoreFocus(fresh, tailSaved);
        }
      } else if (old && !markup) old.remove();
      else if (!old && markup) { const ref = beforeSel && listEl.querySelector(beforeSel); if (ref) ref.insertAdjacentHTML('beforebegin', markup); else listEl.insertAdjacentHTML('beforeend', markup); }
    };
    syncTail('[data-design-id="ftr-unseen"]', unseenHtml(), '[data-design-id="ftr-list-end"]');
    syncTail('[data-design-id="ftr-list-end"]', endsHtml(), null);
  }

  async function diagnoseFrameError(src) {
    try {
      const res = await fetch(src, {mode: 'same-origin', credentials: 'same-origin', headers: {Accept: 'application/json'}, signal});
      const body = await res.json().catch(() => null);
      const code = body?.error?.code || body?.code || '';
      if (res.status === 404 && code === 'version_not_found') return {permanent: true, msg: '这一版的画面找不到了'};
    } catch { /* fall back */ }
    return {permanent: false, msg: '画面暂时取不到'};
  }

  function paintFrameGone(key, msg) {
    const el = wrap.querySelector(`[data-frame="${CSS.escape(key)}"]`);
    if (!el) return;
    const t = document.createElement('div');
    t.innerHTML = `<div class="ftr-frame is-gone" data-design-id="ftr-frame-gone" data-frame="${esc(key)}">${ICON.gone}<span class="ty-note">${esc(msg)}</span></div>`;
    el.replaceWith(t.firstElementChild);
  }

  function bindFrameListeners(scope) {
    for (const img of scope.querySelectorAll('img[data-frame-img]')) {
      const key = img.dataset.frameImg;
      const markOk = () => { frameState.set(key, {hasImg: true, gone: false, permanent: false, msg: ''}); };
      const onErr = async () => {
        if (disposed || frameState.get(key)?.permanent) return;
        const diag = await diagnoseFrameError(img.getAttribute('src') || '');
        if (disposed) return;
        const prev = frameState.get(key);
        if (diag.permanent) { frameState.set(key, {hasImg: false, gone: true, permanent: true, msg: diag.msg}); paintFrameGone(key, diag.msg); }
        else if (!prev?.hasImg) { frameState.set(key, {hasImg: false, gone: true, permanent: false, msg: diag.msg}); paintFrameGone(key, diag.msg); }
      };
      img.addEventListener('load', markOk, {once: true, signal});
      img.addEventListener('error', onErr, {once: true, signal});
      if (img.complete) { if (img.naturalWidth > 0) markOk(); else onErr(); }
    }
  }

  function switchCardFrame(clip, row) {
    const key = clipKey(clip), fs = frameState.get(key);
    if (fs?.permanent) return;
    const ms = targetMsForRow(row), src = withMs(row.frame || clip.frame, ms);
    if (!src) return;
    const frameEl = wrap.querySelector(`[data-frame="${CSS.escape(key)}"]`);
    if (!frameEl) return;
    const curImg = frameEl.querySelector('img');
    if (curImg && curImg.getAttribute('src') === src && !frameEl.classList.contains('is-gone')) {
      const tc = frameEl.querySelector('.ftr-tc');
      if (tc) tc.textContent = clockMs(ms);
      activeFrameRow.set(key, row);
      return;
    }
    const seq = (frameSeq.get(key) || 0) + 1;
    frameSeq.set(key, seq);
    const probe = new Image();
    probe.onload = () => {
      if (disposed || frameSeq.get(key) !== seq) return;
      activeFrameRow.set(key, row);
      frameState.set(key, {hasImg: true, gone: false, permanent: false, msg: ''});
      const live = wrap.querySelector(`[data-frame="${CSS.escape(key)}"]`);
      if (!live) return;
      if (live.classList.contains('is-gone')) {
        const t = document.createElement('div');
        t.innerHTML = `<div class="ftr-frame" data-design-id="ftr-frame" data-frame="${esc(key)}"><img src="${esc(src)}" alt="" data-frame-img="${esc(key)}"><span class="ftr-tc ty-label" data-design-data>${clockMs(ms)}</span></div>`;
        live.replaceWith(t.firstElementChild);
      } else {
        const liveImg = live.querySelector('img');
        if (liveImg) liveImg.src = src;
        const tc = live.querySelector('.ftr-tc');
        if (tc) tc.textContent = clockMs(ms);
      }
    };
    probe.onerror = async () => {
      if (disposed || frameSeq.get(key) !== seq) return;
      const diag = await diagnoseFrameError(src);
      if (disposed || frameSeq.get(key) !== seq) return;
      const cur = frameState.get(key);
      if (diag.permanent) { frameState.set(key, {hasImg: false, gone: true, permanent: true, msg: diag.msg}); paintFrameGone(key, diag.msg); }
      else if (!cur?.hasImg) { frameState.set(key, {hasImg: false, gone: true, permanent: false, msg: diag.msg}); paintFrameGone(key, diag.msg); }
      // Otherwise keep the existing image visible!
    };
    probe.src = src;
  }

  function scheduleFrameSwitch(rowId) {
    clearTimeout(frameTimer);
    frameTimer = setTimeout(() => {
      if (disposed) return;
      const found = findRow(rowId);
      if (found) switchCardFrame(found.clip, found.row);
    }, 120);
  }

  function applyShowData(data, {preserveLocalSent = false} = {}) {
    const liveEditTa = st.editingRowId ? wrap.querySelector(`[data-edit="${CSS.escape(st.editingRowId)}"]`) : null;
    st.trip = data.trip || null;
    st.tripId = data.trip?.tripId || st.tripId;
    st.name = typeof data.name === 'string' ? data.name : '';
    st.clips = Array.isArray(data.clips) ? data.clips : [];
    st.counts = data.counts || st.counts;
    st.hidden = data.hidden || {private: 0, photos: 0};
    st.unseen = data.unseen || {count: 0, assetVersions: []};
    if ('sent' in data) st.sent = data.sent ?? null;
    else if (!preserveLocalSent) st.sent = null;
    if (st.editingRowId && !findRow(st.editingRowId)) {
      const lost = (liveEditTa ? liveEditTa.value : st.editingDraftText).replace(/\s*\r?\n\s*/g, ' ').trim();
      st.editingRowId = ''; st.editingDraftText = '';
      if (lost) st.topBanner = `刚改的那一行不在了，你写的是「${lost}」`;
    }
    if (st.editingNameKey && !findClip(st.editingNameKey)) st.editingNameKey = '';
    if (st.editingWhoKey && !findClip(st.editingWhoKey)) st.editingWhoKey = '';
    const idx = st.trips.findIndex(t => t.tripId === st.tripId);
    if (idx >= 0 && st.trip) st.trips[idx] = st.trip;
    if (st.tripId) draft.tripTextTripId = st.tripId;
  }

  function applyShowAndPatch(data, opts) {
    const activeEl = document.activeElement;
    applyShowData(data, opts);
    const sel = wrap.querySelector('[data-trip-select]');
    if (sel && activeEl !== sel && st.trip) {
      const opt = [...sel.options].find(o => o.value === st.tripId);
      if (opt) opt.textContent = tripOptionLabel(st.trip);
    }
    const titleInp = wrap.querySelector('[data-title]');
    if (titleInp && activeEl !== titleInp) {
      titleInp.value = st.name;
      titleInp.placeholder = defaultTripTitle(st.trip);
    }
    refreshListQuiet();
    refreshRight();
  }

  async function checkLink() {
    clearTimeout(linkPollTimer);
    if (!hasSendOp) { st.linkState = 'unsupported'; return; }
    if (!hasLinkOp) { st.linkState = 'ready'; return; }
    linkChecked = true;
    try {
      const {data} = await run('trip_text.link', {}, {signal});
      if (disposed || signal.aborted) return;
      st.linkState = data?.state || 'ready';
    } catch (error) {
      if (disposed || signal.aborted) return;
      st.linkState = error?.code === 'desk_unlinked' ? 'unlinked' : error?.code === 'desk_unsupported' ? 'unsupported' : 'offline';
    }
    refreshRight();
    if (!disposed && st.linkState === 'offline') {
      linkPollTimer = setTimeout(() => checkLink(), 30000);
    }
  }

  async function loadTrip(preferredTripId = '') {
    const seq = ++loadSeq;
    st.view = 'loading'; st.sendError = ''; st.topBanner = ''; st.titleError = '';
    st.lookStatus = ''; st.lookTone = ''; st.lookBusy = false;
    st.editingRowId = ''; st.editingDraftText = ''; st.editingNameKey = ''; st.editingWhoKey = '';
    rowErrors.clear(); failedRowDrafts.clear(); nameErrors.clear(); whoErrors.clear();
    skippedClips.clear(); frameState.clear(); activeFrameRow.clear();
    renderAll();

    try {
      const {data: listData} = await run('trip_text.list', {}, {signal});
      if (disposed || signal.aborted || seq !== loadSeq) return;
      st.trips = Array.isArray(listData?.trips) ? listData.trips : [];
      if (!st.trips.length) { st.tripId = ''; st.trip = null; st.clips = []; st.view = 'empty'; renderAll(); return; }
      const candidate = preferredTripId || draft.tripTextTripId || listData.latest || st.trips[0].tripId;
      const targetId = st.trips.some(t => t.tripId === candidate) ? candidate : (listData.latest || st.trips[0].tripId);
      // Wait for any in-flight write targeting this trip before reading it so recent saves are never missed.
      const inflight = tripWriteChains.get(targetId);
      if (inflight) await inflight;
      if (disposed || signal.aborted || seq !== loadSeq) return;
      const {data: showData} = await run('trip_text.show', {tripId: targetId}, {signal});
      if (disposed || signal.aborted || seq !== loadSeq) return;
      st.tripId = targetId;
      applyShowData(showData);
      st.view = 'list';
      renderAll();
      if (!linkChecked) checkLink();
    } catch (error) {
      if (disposed || signal.aborted || seq !== loadSeq) return;
      if (error?.state === 'offline' || error?.state === 'expired') return;
      st.view = (error?.state === 'denied' || error?.code === 'folder_denied') ? 'denied' : 'error';
      renderAll();
    }
  }

  function setActiveRow(rowId, {focus = false} = {}) {
    if (!rowId) return;
    const prevId = st.activeRowId;
    st.activeRowId = rowId;
    if (prevId && prevId !== rowId) {
      const prevEl = wrap.querySelector(`[data-row="${CSS.escape(prevId)}"]`);
      if (prevEl) { prevEl.tabIndex = -1; prevEl.classList.remove('is-focus'); }
    }
    const found = findRow(rowId);
    if (found) setActiveCard(clipKey(found.clip));
    const nextEl = wrap.querySelector(`[data-row="${CSS.escape(rowId)}"]`);
    if (nextEl) {
      nextEl.tabIndex = 0;
      if (focus) { nextEl.classList.add('is-focus'); nextEl.focus({preventScroll: false}); }
    }
    scheduleFrameSwitch(rowId);
  }

  // Unified handler for both single-row check and whole-card check (Item 6).
  function markRows(clip, targets, turnOn, {skipFlagNote = false, clearSkipNote = false, refocusRowId = '', refocusCkId = ''} = {}) {
    if (!clip || st.sending) return;
    const key = clipKey(clip);
    if (!targets.length) {
      if (clearSkipNote) { skippedClips.delete(key); refreshCard(key); }
      return;
    }
    const prevMap = new Map(targets.map(r => [r.rowId, Boolean(r.picked)]));
    const payloadRows = targets.map(r => ({rowId: r.rowId, digest: r.digest}));
    for (const r of targets) { rowErrors.delete(r.rowId); r.picked = turnOn; }
    if (skipFlagNote) skippedClips.add(key);
    if (clearSkipNote) skippedClips.delete(key);
    if (refocusRowId || refocusCkId) { st.activeRowId = refocusRowId || refocusCkId; setActiveCard(key); }
    refreshCard(key);
    refreshRight(turnOn ? targets.map(r => r.rowId) : []);
    if (refocusRowId) setActiveRow(refocusRowId, {focus: true});
    else if (refocusCkId) wrap.querySelector(`[data-ck="${CSS.escape(refocusCkId)}"]`)?.focus({preventScroll: true});

    const reqTrip = st.tripId;
    enqueueWrite(reqTrip, async () => {
      try {
        const {data} = await deskRun('trip_text.mark', {tripId: reqTrip, rows: payloadRows, on: turnOn}, {keepalive: true});
        if (disposed || st.tripId !== reqTrip) return;
        const stale = new Set(Array.isArray(data?.stale) ? data.stale : []);
        if (stale.size) {
          for (const r of targets) {
            if (stale.has(r.rowId)) { r.picked = prevMap.get(r.rowId); rowErrors.set(r.rowId, '这一行刚变过，看一眼再勾'); }
          }
          refreshCard(key);
          refreshRight();
          requestQuietReload();
        }
      } catch (error) {
        if (disposed) return;
        if (st.tripId === reqTrip) {
          for (const r of targets) { r.picked = prevMap.get(r.rowId); rowErrors.set(r.rowId, '没存上，再试一次'); }
          refreshCard(key);
          refreshRight();
        }
        notifyPageFailure(error);
      }
    });
  }

  function startRowEdit(rowId) {
    if (st.sending) return;
    const found = findRow(rowId);
    if (!found) return;
    if (st.editingRowId && st.editingRowId !== rowId) {
      const curTa = wrap.querySelector(`[data-edit="${CSS.escape(st.editingRowId)}"]`);
      if (curTa) commitRowEdit(st.editingRowId, curTa);
    }
    st.editingRowId = rowId;
    st.editingDraftText = failedRowDrafts.has(rowId) ? failedRowDrafts.get(rowId) : found.row.text;
    failedRowDrafts.delete(rowId);
    st.activeRowId = rowId;
    setActiveCard(clipKey(found.clip));
    rowErrors.delete(rowId);
    refreshCard(clipKey(found.clip));
    const ta = wrap.querySelector(`[data-edit="${CSS.escape(rowId)}"]`);
    if (ta) { autosizeTextarea(ta); ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }
  }

  function cancelRowEdit(rowId) {
    const found = findRow(rowId);
    st.editingRowId = ''; st.editingDraftText = '';
    rowErrors.delete(rowId);
    if (found) { refreshCard(clipKey(found.clip)); setActiveRow(rowId, {focus: true}); }
  }

  function commitRowEdit(rowId, ta, {refocusRow = false} = {}) {
    if (st.editingRowId !== rowId) return;
    const found = findRow(rowId);
    if (!found) { st.editingRowId = ''; return; }
    const {clip, row} = found, key = clipKey(clip);
    const raw = ta.value, cleaned = raw.replace(/\s*\r?\n\s*/g, ' ').trim();
    if (!cleaned) {
      st.editingDraftText = raw;
      rowErrors.set(rowId, '写点什么，或者把这一行的勾去掉');
      refreshCard(key);
      const nextTa = wrap.querySelector(`[data-edit="${CSS.escape(rowId)}"]`);
      if (nextTa) { autosizeTextarea(nextTa); nextTa.focus(); }
      return;
    }
    if (cleaned === row.text) {
      st.editingRowId = ''; st.editingDraftText = '';
      rowErrors.delete(rowId);
      refreshCard(key);
      if (refocusRow) setActiveRow(rowId, {focus: true});
      return;
    }

    const digest = row.digest, reqTrip = st.tripId, prevRow = {...row};
    st.editingRowId = ''; st.editingDraftText = '';
    rowErrors.delete(rowId);
    row.text = cleaned; row.edited = true;
    refreshCard(key);
    refreshRight(row.picked ? [rowId] : []);
    if (refocusRow) setActiveRow(rowId, {focus: true});

    enqueueWrite(reqTrip, async () => {
      try {
        const {data} = await deskRun('trip_text.fix', {tripId: reqTrip, rowId, digest, text: cleaned}, {keepalive: true});
        if (disposed || st.tripId !== reqTrip) return;
        if (data?.row) {
          const live = findRow(rowId);
          if (live) { const idx = live.clip.rows.findIndex(r => r.rowId === rowId); if (idx >= 0) live.clip.rows[idx] = data.row; }
        }
        refreshCard(key);
        refreshRight(row.picked ? [rowId] : []);
        if (st.sent) requestQuietReload();
      } catch (error) {
        if (disposed) return;
        if (st.tripId !== reqTrip) { notifyPageFailure(error); return; }
        const reopenOrStash = (msg) => {
          if (!st.editingRowId && !st.editingNameKey && !st.editingWhoKey) {
            st.editingRowId = rowId;
            st.editingDraftText = cleaned;
            rowErrors.set(rowId, msg);
            refreshCard(key);
            refreshRight();
            const nextTa = wrap.querySelector(`[data-edit="${CSS.escape(rowId)}"]`);
            if (nextTa) { autosizeTextarea(nextTa); nextTa.focus(); nextTa.setSelectionRange(nextTa.value.length, nextTa.value.length); }
          } else {
            failedRowDrafts.set(rowId, cleaned);
            rowErrors.set(rowId, '没存上，点一下接着改');
            refreshCard(key);
            refreshRight();
          }
        };
        if (error?.code === 'row_changed') {
          try {
            const {data: fresh} = await deskRun('trip_text.show', {tripId: reqTrip});
            if (disposed || st.tripId !== reqTrip) return;
            applyShowData(fresh, {preserveLocalSent: true});
            const freshFound = findRow(rowId);
            if (!freshFound) {
              st.topBanner = `刚改的那一行不在了，你写的是「${cleaned}」`;
              refreshListQuiet();
              refreshRight();
              return;
            }
            refreshListQuiet();
            reopenOrStash(`这一行刚变过，现在是「${freshFound.row.text}」。要用你写的就再按一次回车`);
            return;
          } catch (reloadErr) {
            if (isPageFailure(reloadErr)) {
              const live = findRow(rowId);
              if (live) { const idx = live.clip.rows.findIndex(r => r.rowId === rowId); if (idx >= 0) live.clip.rows[idx] = prevRow; }
              reopenOrStash('没存上，再试一次');
              notifyPageFailure(reloadErr);
              return;
            }
          }
        }
        const live = findRow(rowId);
        if (live) { const idx = live.clip.rows.findIndex(r => r.rowId === rowId); if (idx >= 0) live.clip.rows[idx] = prevRow; }
        reopenOrStash(isPageFailure(error) ? '没存上，再试一次' : toldOr(error, '没存上，再试一次'));
        notifyPageFailure(error);
      }
    });
  }

  function unfixRow(rowId) {
    if (st.sending) return;
    const found = findRow(rowId);
    if (!found) return;
    const key = clipKey(found.clip), reqTrip = st.tripId;
    rowErrors.delete(rowId);
    enqueueWrite(reqTrip, async () => {
      try {
        const {data} = await deskRun('trip_text.unfix', {tripId: reqTrip, rowId}, {keepalive: true});
        if (disposed || st.tripId !== reqTrip) return;
        if (data?.row) {
          const live = findRow(rowId);
          if (live) { const idx = live.clip.rows.findIndex(r => r.rowId === rowId); if (idx >= 0) live.clip.rows[idx] = data.row; }
        }
        refreshCard(key);
        refreshRight();
        if (st.sent) requestQuietReload();
      } catch (error) {
        if (disposed) return;
        if (st.tripId === reqTrip) {
          rowErrors.set(rowId, isPageFailure(error) ? '没存上，再试一次' : toldOr(error, '没存上，再试一次'));
          refreshCard(key);
        }
        notifyPageFailure(error);
      }
    });
  }

  function commitNameEdit(key, inp) {
    if (st.editingNameKey !== key) return;
    const clip = findClip(key);
    st.editingNameKey = '';
    if (!clip) return;
    const nextVal = inp.value.trim().slice(0, 30);
    nameErrors.delete(key);
    if (nextVal === (clip.sendTitle || '')) { refreshCard(key); return; }
    const prevTitle = clip.sendTitle, reqTrip = st.tripId;
    if (nextVal) clip.sendTitle = nextVal;
    refreshCard(key); refreshRight();
    enqueueWrite(reqTrip, async () => {
      try {
        await deskRun('trip_text.label', {tripId: reqTrip, assetId: clip.assetId, version: clip.version, title: nextVal}, {keepalive: true});
        if (!disposed && st.tripId === reqTrip) requestQuietReload();
      } catch (error) {
        if (disposed) return;
        if (st.tripId === reqTrip) {
          clip.sendTitle = prevTitle;
          nameErrors.set(key, '没存上，再试一次');
          refreshCard(key); refreshRight();
        }
        notifyPageFailure(error);
      }
    });
  }

  function saveWho(key, val) {
    const clip = findClip(key);
    if (!clip || st.sending) return;
    const cleaned = String(val || '').trim().slice(0, 12);
    st.editingWhoKey = '';
    whoErrors.delete(key);
    const prevWho = clip.who, prevAsks = clip.asksWho, reqTrip = st.tripId;
    clip.who = cleaned;
    clip.asksWho = !cleaned;
    refreshCard(key); refreshRight();
    enqueueWrite(reqTrip, async () => {
      try {
        await deskRun('trip_text.label', {tripId: reqTrip, assetId: clip.assetId, version: clip.version, who: cleaned}, {keepalive: true});
        if (!disposed && st.tripId === reqTrip) requestQuietReload();
      } catch (error) {
        if (disposed) return;
        if (st.tripId === reqTrip) {
          clip.who = prevWho; clip.asksWho = prevAsks;
          whoErrors.set(key, '没存上，再试一次');
          refreshCard(key); refreshRight();
        }
        notifyPageFailure(error);
      }
    });
  }

  function saveTripName(inp) {
    if (st.sending || !st.tripId) return;
    const nextVal = inp.value.trim().slice(0, 30);
    st.titleError = '';
    if (nextVal === st.name) return;
    const prevName = st.name, reqTrip = st.tripId;
    st.name = nextVal;
    enqueueWrite(reqTrip, async () => {
      try {
        await deskRun('trip_text.label', {tripId: reqTrip, name: nextVal}, {keepalive: true});
        if (!disposed && st.tripId === reqTrip) requestQuietReload();
      } catch (error) {
        if (disposed) return;
        if (st.tripId === reqTrip) {
          st.name = prevName;
          st.titleError = '没存上，再试一次';
          const live = wrap.querySelector('[data-title]');
          if (live && document.activeElement !== live) live.value = prevName;
          refreshRight();
        }
        notifyPageFailure(error);
      }
    });
  }

  async function openRowPlayer(rowId) {
    if (openingPlayRow === rowId) return;
    const found = findRow(rowId);
    if (!found) return;
    const {clip, row} = found, key = clipKey(clip);
    openingPlayRow = rowId;
    if (rowErrors.get(rowId) === '这条暂时打不开') { rowErrors.delete(rowId); refreshCard(key); }
    try {
      const {data} = await run('assets.show', {assetId: clip.assetId, version: clip.version}, {signal});
      if (disposed || signal.aborted) return;
      if (!data?.asset) throw new Error('missing');
      const ms = targetMsForRow(row), seg = {startMs: row.startMs, endMs: row.endMs};
      const item = {
        assetId: clip.assetId, version: clip.version, title: clip.sendTitle || clip.title,
        durationMs: clip.durationMs, capturedAt: clip.capturedAt, orientation: clip.orientation,
        frame: clip.frame, kind: 'video', ...data.asset,
        segments: Array.isArray(data.asset.segments) ? data.asset.segments : (Array.isArray(data.segments) ? data.segments : []),
      };
      clipModal?.dispose();
      const modal = openClipView({
        item, items: [item], index: 0, segment: seg, startMs: row.startMs,
        ariaLabel: '看一个素材', hideProject: true,
        frameUrl: cur => withMs(row.frame || cur?.frame || clip.frame, ms),
        clipUrl: cur => cur?.clipUrl || '',
        segments: cur => Array.isArray(cur?.segments) ? cur.segments : [],
        onClose() { if (clipModal === modal) clipModal = null; },
      });
      clipModal = modal;
    } catch {
      if (disposed || signal.aborted) return;
      rowErrors.set(rowId, '这条暂时打不开');
      refreshCard(key);
    } finally {
      if (openingPlayRow === rowId) openingPlayRow = '';
    }
  }

  async function doSend() {
    if (st.sending || !hasSendOp || !st.tripId) return;
    const titleInp = wrap.querySelector('[data-title]'), sel = wrap.querySelector('[data-trip-select]');
    if (titleInp) saveTripName(titleInp);
    // Lock synchronously BEFORE awaiting write queue so double-clicking cannot fire twice (Item 3).
    st.sending = true;
    st.sendError = '';
    wrap.classList.add('is-sending');
    if (titleInp) titleInp.disabled = true;
    if (sel) sel.disabled = true;
    const snapBefore = rightSnapshot(buildRightModel(st));
    refreshRight();

    const unlock = () => {
      st.sending = false;
      wrap.classList.remove('is-sending');
      if (titleInp) titleInp.disabled = false;
      if (sel) sel.disabled = false;
    };

    await writeChain;
    if (needReload) await drainReload();
    if (disposed) return;

    const right = buildRightModel(st);
    if (rightSnapshot(right) !== snapBefore) {
      unlock();
      st.sendError = '内容刚变过，看一眼右边再传';
      refreshRight();
      return;
    }
    if (st.sent && right.rowCount === 0) { unlock(); refreshRight(); openWithdrawDialog(); return; }
    if (!right.rowCount) { unlock(); refreshRight(); return; }

    const payload = {
      tripId: st.tripId, name: right.sendName,
      clips: right.groups.map(g => ({assetId: g.clip.assetId, version: g.clip.version, sendTitle: g.sendTitle, who: g.who, rows: g.rows.map(r => ({rowId: r.rowId, digest: r.digest}))})),
    };
    try {
      const {data} = await deskRun('trip_text.send', payload, {timeout: 120000});
      if (disposed) return;
      unlock();
      st.sendError = '';
      if (data?.sent) st.sent = data.sent;
      for (const clip of st.clips) for (const r of clip.rows) r.sent = r.picked ? 'yes' : 'no';
      refreshListQuiet(); refreshRight();
      requestQuietReload();
    } catch (error) {
      if (disposed) return;
      unlock();
      if (error?.code === 'content_changed') { st.sendError = '内容刚变过，看一眼右边再传'; requestQuietReload(); }
      else if (error?.code === 'upstream_unavailable' || error?.state === 'upstream') { st.linkState = 'offline'; checkLink(); }
      else if (error?.code === 'desk_unlinked') st.linkState = 'unlinked';
      else if (error?.code === 'desk_unsupported') st.linkState = 'unsupported';
      else if (error?.code === 'desk_refused' || error?.code === 'send_unsure') st.sendError = toldOr(error, st.sent ? '没传完，策划台里还是上一次的' : '没传完，策划台里还没有');
      else if (error?.code === 'trip_text_unreadable' && error?.told) st.sendError = error.told;
      else st.sendError = st.sent ? '没传完，策划台里还是上一次的' : '没传完，策划台里还没有';
      refreshRight();
      notifyPageFailure(error);
    }
  }

  function openWithdrawDialog() {
    if (!hasWithdrawOp || !st.tripId) return;
    ensureSignoffSheet();
    withdrawDialog?.close();
    const trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const dialog = document.createElement('dialog');
    dialog.className = 'home-askd ftr-askd';
    dialog.setAttribute('aria-labelledby', 'ftr-wd-t');
    dialog.dataset.designId = 'ftr-withdraw';
    dialog.innerHTML = `<h2 class="sec-title ty-secondary-page-title" id="ftr-wd-t">撤回这一趟？</h2>
      <p class="ty-body">策划台里这份文字，和写稿时留的底，会一起抹掉。</p>
      <div class="notice is-warn ty-body">已经写进稿子的句子、已经发给 AI 的，收不回来。</div>
      <p class="notice is-cut ty-note" role="alert" data-wd-err hidden></p>
      <div class="acts"><button type="button" class="btn ty-body" data-wd-no autofocus>先不</button><button type="button" class="btn btn--pri ty-body" data-wd-yes>撤回</button></div>`;
    let busy = false;
    const errEl = dialog.querySelector('[data-wd-err]'), noBtn = dialog.querySelector('[data-wd-no]'), yesBtn = dialog.querySelector('[data-wd-yes]');
    noBtn.onclick = () => { if (!busy) dialog.close(); };
    yesBtn.onclick = async () => {
      if (busy) return;
      busy = true; noBtn.disabled = true; yesBtn.disabled = true; errEl.hidden = true;
      try {
        await deskRun('trip_text.withdraw', {tripId: st.tripId}, {timeout: 120000});
        if (disposed) return;
        st.sent = null; st.sendError = '';
        for (const clip of st.clips) for (const r of clip.rows) r.sent = 'no';
        dialog.close();
        refreshListQuiet(); refreshRight();
        requestQuietReload();
      } catch (error) {
        if (disposed) return;
        busy = false; noBtn.disabled = false; yesBtn.disabled = false;
        errEl.textContent = toldOr(error, '没撤回，再试一次');
        errEl.hidden = false;
        notifyPageFailure(error);
      }
    };
    dialog.addEventListener('cancel', e => { if (busy) e.preventDefault(); });
    dialog.addEventListener('click', e => { if (!busy && isOutsideDialog(dialog, e)) dialog.close(); });
    dialog.addEventListener('close', () => { dialog.remove(); if (withdrawDialog === dialog) withdrawDialog = null; if (trigger?.isConnected) trigger.focus({preventScroll: true}); }, {once: true});
    document.body.append(dialog);
    withdrawDialog = dialog;
    dialog.showModal();
    noBtn.focus();
  }

  async function startUnseenLook() {
    if (st.lookBusy || st.sending) return;
    const refs = (st.unseen?.assetVersions || []).slice(0, 50);
    if (!refs.length) return;
    stopLookJob?.();
    st.lookBusy = true;
    st.lookTone = '';
    refreshListQuiet();
    stopLookJob = await requestAssetsLook(ctx, refs, {
      onQueued() { st.lookBusy = true; st.lookStatus = '正在逐段看一遍，看完自动更新'; st.lookTone = ''; refreshListQuiet(); },
      onCancelled() { st.lookBusy = false; st.lookStatus = ''; st.lookTone = ''; refreshListQuiet(); },
      onDone() { st.lookBusy = false; st.lookStatus = ''; st.lookTone = ''; requestQuietReload(); },
      onFailed() { st.lookBusy = false; st.lookStatus = '这次没看成，再试一次'; st.lookTone = 'warn'; refreshListQuiet(); },
      onStopped() { st.lookBusy = false; st.lookStatus = '这次没看成，再试一次'; st.lookTone = 'warn'; refreshListQuiet(); },
      onError(error) { st.lookBusy = false; st.lookStatus = toldOr(error, '这次没看成，再试一次'); st.lookTone = 'warn'; refreshListQuiet(); },
    });
  }

  wrap.addEventListener('change', e => {
    const ck = e.target.closest?.('[data-ck]');
    if (ck) {
      const found = findRow(ck.dataset.ck);
      if (found) markRows(found.clip, [found.row], ck.checked, {refocusCkId: ck.dataset.ck});
      return;
    }
    const sel = e.target.closest?.('[data-trip-select]');
    if (sel && sel.value && sel.value !== st.tripId) { st.filter = 'all'; loadTrip(sel.value); }
  }, {signal});

  wrap.addEventListener('input', e => {
    if (e.target.matches?.('[data-title]')) { if (st.titleError) { st.titleError = ''; refreshRight(); } return; }
    if (e.target.matches?.('[data-edit]')) { st.editingDraftText = e.target.value; autosizeTextarea(e.target); }
  }, {signal});

  wrap.addEventListener('click', e => {
    const t = e.target;
    const cardEl = t.closest?.('[data-card]');
    if (cardEl) setActiveCard(cardEl.dataset.card);
    const goBtn = t.closest?.('[data-go]');
    if (goBtn) { ctx.go(goBtn.dataset.go); return; }
    const stateBtn = t.closest?.('[data-state-action]');
    if (stateBtn) {
      const a = stateBtn.dataset.stateAction;
      if (a === 'inbox' || a === 'continue') ctx.go('inbox');
      else if (a === 'settings') ctx.go('settings');
      else if (a === 'clear') { st.filter = 'all'; renderAll(); }
      else if (a === 'retry') loadTrip(st.tripId);
      return;
    }
    const filterBtn = t.closest?.('[data-filter]');
    if (filterBtn) { st.filter = filterBtn.dataset.filter; renderAll(); return; }
    const allBtn = t.closest?.('[data-all]');
    if (allBtn) {
      const clip = findClip(allBtn.dataset.all);
      if (!clip) return;
      const pickable = clip.rows.filter(r => !r.flags?.length);
      if (!pickable.length) return;
      const turnOn = !pickable.every(r => r.picked);
      const targets = pickable.filter(r => Boolean(r.picked) !== turnOn);
      markRows(clip, targets, turnOn, {skipFlagNote: turnOn && clip.rows.some(r => r.flags?.length && !r.picked), clearSkipNote: !turnOn});
      return;
    }
    const whoBtn = t.closest?.('[data-who]');
    if (whoBtn) {
      const key = whoBtn.dataset.who, val = whoBtn.dataset.val;
      if (val === '__other') { st.editingWhoKey = key; refreshCard(key); wrap.querySelector(`[data-who-input="${CSS.escape(key)}"]`)?.focus(); }
      else saveWho(key, val);
      return;
    }
    const whoReset = t.closest?.('[data-who-reset]');
    if (whoReset) { saveWho(whoReset.dataset.whoReset, ''); return; }
    const undoBtn = t.closest?.('[data-undo]');
    if (undoBtn) { unfixRow(undoBtn.dataset.undo); return; }
    const textSpan = t.closest?.('[data-text]');
    if (textSpan) { startRowEdit(textSpan.dataset.text); return; }
    const nameBtn = t.closest?.('[data-name]');
    if (nameBtn && !st.sending) {
      const key = nameBtn.dataset.name;
      st.editingNameKey = key;
      refreshCard(key);
      const inp = wrap.querySelector(`[data-name-input="${CSS.escape(key)}"]`);
      if (inp) { inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length); }
      return;
    }
    const playBtn = t.closest?.('[data-play]');
    if (playBtn) { openRowPlayer(playBtn.dataset.play); return; }
    if (t.closest?.('[data-send]')) { doSend(); return; }
    if (t.closest?.('[data-link]')) { ctx.go('settings'); return; }
    if (t.closest?.('[data-withdraw]')) { openWithdrawDialog(); return; }
    if (t.closest?.('[data-ai]')) { startUnseenLook(); return; }
    const sheetBtn = t.closest?.('[data-sheet]');
    if (sheetBtn) {
      st.open = !st.open;
      wrap.querySelector('.ftr-out')?.classList.toggle('is-open', st.open);
      sheetBtn.setAttribute('aria-expanded', String(st.open));
      sheetBtn.textContent = st.open ? '收起' : '看原文';
    }
  }, {signal});

  wrap.addEventListener('keydown', e => {
    const isIme = Boolean(e.isComposing) || e.keyCode === 229;

    const editTa = e.target.closest?.('[data-edit]');
    if (editTa) {
      if (isIme) return;
      if (e.key === 'Escape') { e.preventDefault(); cancelRowEdit(editTa.dataset.edit); return; }
      if (e.key === 'Enter') {
        e.preventDefault();
        if (e.shiftKey) {
          const s = editTa.selectionStart ?? editTa.value.length;
          editTa.setRangeText(' ', s, editTa.selectionEnd ?? s, 'end');
          st.editingDraftText = editTa.value;
          autosizeTextarea(editTa);
        } else commitRowEdit(editTa.dataset.edit, editTa, {refocusRow: true});
      }
      return;
    }

    const nameInp = e.target.closest?.('[data-name-input]');
    if (nameInp) {
      if (isIme) return;
      if (e.key === 'Escape') { e.preventDefault(); const k = nameInp.dataset.nameInput; st.editingNameKey = ''; refreshCard(k); return; }
      if (e.key === 'Enter') { e.preventDefault(); commitNameEdit(nameInp.dataset.nameInput, nameInp); }
      return;
    }

    const whoInp = e.target.closest?.('[data-who-input]');
    if (whoInp) {
      if (isIme) return;
      if (e.key === 'Escape') { e.preventDefault(); const k = whoInp.dataset.whoInput; st.editingWhoKey = ''; refreshCard(k); return; }
      if (e.key === 'Enter') { e.preventDefault(); const v = whoInp.value.trim(); if (v) saveWho(whoInp.dataset.whoInput, v); }
      return;
    }

    const titleInp = e.target.closest?.('[data-title]');
    if (titleInp) {
      if (isIme) return;
      if (e.key === 'Enter') { e.preventDefault(); titleInp.blur(); }
      return;
    }

    if (e.target.matches?.('input:not([data-ck]),select,textarea')) return;
    const rowEl = e.target.closest?.('.ftr-row');
    if (!rowEl) return;
    const rows = [...wrap.querySelectorAll('.ftr-row')], idx = rows.indexOf(rowEl);
    if (e.key === 'ArrowDown') { e.preventDefault(); const next = rows[Math.min(rows.length - 1, idx + 1)]; if (next) setActiveRow(next.dataset.row, {focus: true}); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); const prev = rows[Math.max(0, idx - 1)]; if (prev) setActiveRow(prev.dataset.row, {focus: true}); }
    else if (e.key === ' ' && !e.target.matches?.('[data-ck],button')) {
      e.preventDefault();
      const found = findRow(rowEl.dataset.row);
      if (found) markRows(found.clip, [found.row], !found.row.picked, {refocusRowId: found.row.rowId});
    } else if (e.key === 'Enter' && !e.target.matches?.('button')) {
      e.preventDefault();
      startRowEdit(rowEl.dataset.row);
    }
  }, {signal});

  wrap.addEventListener('focusout', e => {
    const editTa = e.target.closest?.('[data-edit]');
    if (editTa) { const id = editTa.dataset.edit; setTimeout(() => { if (!disposed && st.editingRowId === id && document.activeElement !== editTa) commitRowEdit(id, editTa); }, 0); return; }
    const nameInp = e.target.closest?.('[data-name-input]');
    if (nameInp) { const k = nameInp.dataset.nameInput; setTimeout(() => { if (!disposed && st.editingNameKey === k && document.activeElement !== nameInp) commitNameEdit(k, nameInp); }, 0); return; }
    const whoInp = e.target.closest?.('[data-who-input]');
    if (whoInp) {
      const k = whoInp.dataset.whoInput;
      setTimeout(() => {
        if (!disposed && st.editingWhoKey === k && document.activeElement !== whoInp) {
          const v = whoInp.value.trim();
          if (v) saveWho(k, v); else { st.editingWhoKey = ''; refreshCard(k); }
        }
      }, 0);
      return;
    }
    const titleInp = e.target.closest?.('[data-title]');
    if (titleInp) { saveTripName(titleInp); return; }
    const rowEl = e.target.closest?.('.ftr-row');
    if (rowEl && (!e.relatedTarget || !rowEl.contains(e.relatedTarget))) rowEl.classList.remove('is-focus');
  }, {signal});

  wrap.addEventListener('pointerover', e => {
    const rowEl = e.target.closest?.('.ftr-row');
    if (!rowEl || (e.relatedTarget && rowEl.contains(e.relatedTarget))) return;
    scheduleFrameSwitch(rowEl.dataset.row);
  }, {signal});

  wrap.addEventListener('pointerout', e => {
    const rowEl = e.target.closest?.('.ftr-row');
    if (!rowEl || (e.relatedTarget && rowEl.contains(e.relatedTarget))) return;
    clearTimeout(frameTimer);
  }, {signal});

  wrap.addEventListener('focusin', e => {
    const cardEl = e.target.closest?.('[data-card]');
    if (cardEl) setActiveCard(cardEl.dataset.card);
    const rowEl = e.target.closest?.('.ftr-row');
    if (!rowEl) return;
    if (rowEl.dataset.row) {
      if (st.activeRowId !== rowEl.dataset.row) setActiveRow(rowEl.dataset.row, {focus: false});
      else scheduleFrameSwitch(rowEl.dataset.row);
      rowEl.classList.add('is-focus');
    }
  }, {signal});

  const scheduleFocusReload = () => {
    if (disposed || document.visibilityState === 'hidden') return;
    if (st.view !== 'list' || st.sending || st.editingRowId || st.editingNameKey || st.editingWhoKey) return;
    clearTimeout(focusReloadTimer);
    focusReloadTimer = setTimeout(() => {
      if (disposed || st.view !== 'list' || st.sending || st.editingRowId || st.editingNameKey || st.editingWhoKey) return;
      requestQuietReload();
      if (hasSendOp && hasLinkOp && (st.linkState === 'offline' || st.linkState === 'unlinked')) checkLink();
    }, 250);
  };
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') scheduleFocusReload(); }, {signal});
  window.addEventListener('focus', scheduleFocusReload, {signal});

  loadTrip();
  return {
    dispose() {
      disposed = true;
      clearTimeout(frameTimer);
      clearTimeout(focusReloadTimer);
      clearTimeout(linkPollTimer);
      stopLookJob?.();
      stopLookJob = null;
      clipModal?.dispose();
      clipModal = null;
      withdrawDialog?.close();
      withdrawDialog = null;
      releaseStyles();
    },
  };
}

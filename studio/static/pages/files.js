// F08b: Project group footage screen (files-head, files-tree, files-list, files-bar).
import {openClipView} from '/ui/clipview.js';
import {stateBlock as defaultStateBlock, toldOr, withFrameWidth} from '/ui/desk.js';
import {workHead} from '/ui/workframe.js';

const NAMING_RULES = [
  '写成「日期_地点或活动_画面_序号」，修过的最后加「已修」。没有日期，就从地点写起',
  '待防抖、太暗这些会变的，记在标签里，名字不跟着变',
  '同名的接着编号。连拍共用一个名字，写成 G01-01、G01-02。实况照片和它的小视频同名',
];

const STATE_LABELS = {
  shaky: '待防抖',
  toFix: '待修',
  fixed: '修过的',
  raw360: '全景原片',
  unnamed: '还没起名',
};

const ICONS = {
  folderPlus: '<svg class="fl-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.7-.9l-.8-1.2A2 2 0 0 0 7.9 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2z"/><path d="M12 10v6M9 13h6"/></svg>',
  search: '<svg class="fl-ic" viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>',
  list: '<svg class="fl-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/></svg>',
  grid: '<svg class="fl-ic" viewBox="0 0 24 24" aria-hidden="true"><rect width="7" height="7" x="3" y="3" rx="1"/><rect width="7" height="7" x="14" y="3" rx="1"/><rect width="7" height="7" x="14" y="14" rx="1"/><rect width="7" height="7" x="3" y="14" rx="1"/></svg>',
  star: '<svg class="fl-ic fl-star" viewBox="0 0 24 24" aria-hidden="true"><path d="m12 2.8 2.85 5.77 6.37.93-4.61 4.49 1.09 6.34L12 17.34l-5.7 2.99 1.09-6.34L2.78 9.5l6.37-.93z"/></svg>',
  down: '<svg class="fl-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>',
  video: '<svg class="fl-ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="6" width="14" height="12" rx="2"/><path d="m17 10 4-2.5v9L17 14"/></svg>',
  photo: '<svg class="fl-ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="8.5" cy="10" r="1.5"/><path d="m21 15-4.5-4.5L7 19"/></svg>',
  warn: '<svg class="fl-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 9v4M12 17h.01"/><path d="m10.3 3.9-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.7-3l-8-14a2 2 0 0 0-3.4 0Z"/></svg>',
};

const STYLES = new CSSStyleSheet();
STYLES.replaceSync(`
.fl-page{color:var(--ink);font-family:var(--f-ui);font-variant-numeric:tabular-nums;overflow-wrap:anywhere;min-width:0}
.fl-page [hidden]{display:none!important}
.fl-page :where(h1,h2,h3,p,ul,li){margin:0;padding:0}
.fl-page :where(ul){list-style:none}
.fl-page :where(button,input,select){font-family:inherit;color:inherit;letter-spacing:inherit}
.fl-page :where(button:not(.btn)){cursor:pointer;background:none;border:0;padding:0;text-align:left}
.fl-page :where(button:disabled){cursor:not-allowed;opacity:1;background:var(--panel-2);border-color:var(--rule);color:var(--ink-3)}
.fl-page img{display:block;width:100%;height:100%;object-fit:cover}
.fl-page :focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.fl-page :where(.ty-note,.ty-label){color:var(--ink-3)}
.fl-page .fl-pp{display:block}
.fl-page .fl-sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
.fl-page .fl-ic{width:18px;height:18px;flex:0 0 auto;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}

/* Header subtitle (frame layout comes from workframe.js .wf-head) */
.fl-page .wf-head .fl-sub{margin-top:4px}

/* Buttons, segmented controls, tags, menus */
.fl-page .fl-btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:38px;padding:7px 14px;border-radius:10px;border:1px solid var(--rule-2);background:var(--panel);color:var(--ink-2);white-space:nowrap;transition:border-color .15s,background-color .15s,transform .1s}
.fl-page .fl-btn:active:not(:disabled){transform:scale(.96)}
.fl-page .fl-btn.fl-pri{background:var(--ac-soft);border-color:var(--ac-soft);color:var(--on-ac)}
.fl-page .fl-btn.fl-sm{min-height:34px;padding:5px 11px}
.fl-page .fl-btn .fl-ic{width:16px;height:16px}
@media (hover:hover){
  .fl-page .fl-btn:not(:disabled):hover{border-color:var(--ac-2);color:var(--ink)}
  .fl-page .fl-btn.fl-pri:not(:disabled):hover{background:var(--ac-hover);border-color:var(--ac-hover);color:var(--on-ac)}
}
.fl-page .fl-seg{display:inline-flex;gap:2px;padding:3px;border-radius:12px;background:var(--raise)}
.fl-page .fl-seg button{min-height:32px;padding:5px 12px;border-radius:9px;color:var(--ink-3);white-space:nowrap;text-align:center}
.fl-page .fl-seg button[aria-pressed=true]{background:var(--panel);color:var(--ink);box-shadow:var(--shadow-btn)}
.fl-page .fl-seg.fl-ico button{padding:5px 9px;display:grid;place-items:center}
.fl-page .fl-tag{display:inline-flex;align-items:center;padding:3px 8px;border-radius:var(--r-pill);background:var(--raise);color:var(--ink-3);white-space:nowrap}
.fl-page .fl-tag.fl-you{background:var(--warn-bg);color:var(--warn-ink)}
.fl-page .fl-tag.fl-ok{background:var(--ok-bg);color:var(--ok-ink)}

/* Two-column layout */
.fl-page .fl-layout{display:grid;grid-template-columns:204px minmax(0,1fr);gap:20px;align-items:start}
.fl-page .fl-layout.fl-no-tree{grid-template-columns:minmax(0,1fr)}
.fl-page .fl-box{background:var(--panel);border-radius:16px;box-shadow:var(--shadow-card)}
.fl-page .fl-stack{display:grid;grid-template-columns:minmax(0,1fr);gap:16px;min-width:0;align-content:start}

/* Scene tree */
.fl-page .fl-tree{position:sticky;top:20px;display:grid;gap:1px;padding:8px}
.fl-page .fl-tree-skel{display:grid;gap:6px;padding:4px 2px}
.fl-page .fl-tree-skel i{display:block;height:32px;border-radius:8px;background:var(--raise)}
.fl-page .fl-nd{display:flex;align-items:center;justify-content:space-between;gap:8px;min-height:36px;padding:7px 10px;border-radius:8px;color:var(--ink-2)}
@media (hover:hover){.fl-page .fl-nd:hover{background:var(--panel-2)}}
.fl-page .fl-nd[aria-pressed=true]{background:var(--ac-bg);color:var(--ac-soft)}
.fl-page .fl-nd.fl-warn>span{color:var(--warn-ink)}
.fl-page .fl-ndh{padding:8px 10px 4px}
.fl-page .fl-tree hr{width:calc(100% - 20px);height:1px;margin:6px 10px;border:0;background:var(--rule)}

/* File table header & search */
.fl-page .fl-flh{display:flex;align-items:center;gap:12px;padding:16px 18px 14px}
.fl-page .fl-flh>div:first-child{flex:1;min-width:0}
.fl-page .fl-flh .ty-note{margin-top:3px}
.fl-page .fl-find{position:relative;flex:0 1 230px;display:block;min-width:0}
.fl-page .fl-find .fl-ic{position:absolute;left:11px;top:10px;color:var(--ink-4);pointer-events:none}
.fl-page .fl-find input{width:100%;min-width:0;min-height:38px;padding:6px 12px 6px 36px;border:1px solid var(--rule-2);border-radius:10px;background:var(--panel)}
.fl-page .fl-find input:focus{outline:0;border-color:var(--ac);box-shadow:var(--ring-ac)}
.fl-page .fl-find input::placeholder{color:var(--ink-4)}

/* Unreadable / error banner */
.fl-page .fl-banner{display:flex;align-items:center;gap:10px;margin:0 18px 12px;padding:10px 14px;border-radius:12px;background:var(--warn-bg);color:var(--warn-ink)}
.fl-page .fl-banner .fl-ic{color:var(--warn-ink)}
.fl-page .fl-banner span{flex:1;min-width:0}
.fl-page .fl-banner .fl-btn{flex:0 0 auto;min-height:34px;padding:4px 10px}

/* Table columns & rows */
.fl-page .fl-flt,.fl-page .fl-row{display:grid;grid-template-columns:18px 72px minmax(0,1fr) 48px 44px 150px 122px;gap:14px;align-items:center;padding:9px 18px}
.fl-page .fl-flt{padding:8px 18px;background:var(--panel-2);border-top:1px solid var(--rule)}
.fl-page .fl-row{border-top:1px solid var(--rule);cursor:pointer}
@media (hover:hover){.fl-page .fl-row:hover{background:var(--panel-2)}}
.fl-page .fl-row:has(input:checked){background:var(--ac-bg)}
.fl-page .fl-ck{display:grid;place-items:center;flex:0 0 36px;width:36px;height:36px;margin:-9px;cursor:pointer}
.fl-page .fl-ck input[type=checkbox]{width:18px;height:18px;margin:0;accent-color:var(--ac-soft);flex:0 0 auto}
.fl-page .fl-th{display:grid;place-items:center;flex:0 0 72px;width:72px;height:46px;border-radius:7px;overflow:hidden;background:var(--raise);color:var(--ink-3)}
.fl-page .fl-th .fl-ic{width:20px;height:20px}
.fl-page .fl-nm{min-width:0}
.fl-page .fl-nm .fl-title{display:inline;color:var(--ink)}
.fl-page .fl-nm .fl-star{width:14px;height:14px;margin:-2px 0 0 6px;vertical-align:middle;fill:currentColor;color:var(--warn)}
.fl-page .fl-nm .ty-note{margin-top:2px;overflow-wrap:anywhere}
.fl-page .fl-sta{display:flex;flex-wrap:wrap;align-items:center;gap:3px 6px}
.fl-page .fl-grid-note{display:none}
.fl-page .fl-use{min-width:0}

/* Big grid mode */
.fl-page .fl-list.fl-big{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px 12px;padding:4px 18px 18px}
.fl-page .fl-list.fl-big .fl-row{position:relative;display:block;padding:0;border:0;background:none}
.fl-page .fl-list.fl-big .fl-row>.fl-ck{position:absolute;left:8px;top:8px;z-index:1;margin:-6px}
.fl-page .fl-list.fl-big .fl-th{display:grid;width:100%;height:auto;aspect-ratio:16/10;border-radius:10px}
.fl-page .fl-list.fl-big .fl-nm{margin-top:8px}
.fl-page .fl-list.fl-big .fl-at,.fl-page .fl-list.fl-big .fl-du,.fl-page .fl-list.fl-big .fl-use,.fl-page .fl-list.fl-big .fl-sta-note{display:none}
.fl-page .fl-list.fl-big .fl-grid-note{display:block;margin-top:2px}
.fl-page .fl-list.fl-big .fl-sta{position:absolute;right:6px;top:6px}
.fl-page .fl-list.fl-big .fl-sta:empty{display:none}
.fl-page .fl-grid-on .fl-flt{display:none}

/* Footer / state */
.fl-page .fl-more{padding:12px 18px;border-top:1px solid var(--rule)}
.fl-page .fl-state{padding:24px 18px;border-top:1px solid var(--rule)}
.fl-page .fl-skel{display:grid;gap:10px;padding:12px 18px;border-top:1px solid var(--rule)}
.fl-page .fl-skel i{display:block;height:46px;border-radius:10px;background:var(--raise)}
.fl-page .fl-sentinel{height:1px;margin-top:-1px;pointer-events:none}

/* Action dock */
.fl-page .fl-dock{position:sticky;bottom:14px;z-index:5;display:flex;align-items:center;gap:8px;margin-top:20px;padding:10px 12px 10px 20px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-float),inset 0 0 0 1px var(--rule)}
.fl-page .fl-dock>div{flex:1;min-width:0}
.fl-page .fl-dock .ty-note{margin-top:1px}
.fl-page .fl-dock .fl-btn.fl-pri{min-height:42px;padding:9px 20px}
.fl-page .fl-dock .fl-btn:not(.fl-pri){min-height:42px}
.fl-page .fl-dock .fl-menu{position:relative}
.fl-page .fl-menu summary{list-style:none;cursor:pointer}
.fl-page .fl-menu summary::-webkit-details-marker{display:none}
.fl-page .fl-menu summary .fl-ic{width:15px;height:15px;margin-right:-3px;transition:transform .15s}
.fl-page .fl-menu[open] summary .fl-ic{transform:rotate(180deg)}
.fl-page .fl-mn{position:absolute;right:0;top:calc(100% + 6px);z-index:20;display:grid;gap:2px;width:272px;padding:6px;border-radius:14px;background:var(--panel);box-shadow:var(--shadow-modal),inset 0 0 0 1px var(--rule)}
.fl-page .fl-menu:not([open]) .fl-mn{display:none}
.fl-page .fl-menu.fl-up .fl-mn{top:auto;bottom:calc(100% + 6px)}
.fl-page .fl-mn button{display:block;width:100%;min-height:40px;padding:9px 12px;border-radius:9px;color:var(--ink)}
@media (hover:hover){.fl-page .fl-mn button:hover{background:var(--panel-2)}}
.fl-page .fl-mn button span{display:block}
.fl-page .fl-mn [data-slot="storage"]:empty{display:none}

/* Inline feedback strip above dock & dock error note */
.fl-page .fl-feedback{padding:10px 14px;border-radius:12px;background:var(--panel);box-shadow:var(--shadow-card),inset 0 0 0 1px var(--rule);color:var(--ink-2)}
.fl-page .fl-feedback.fl-err{background:var(--warn-bg);box-shadow:inset 0 0 0 1px var(--warn-line);color:var(--warn-ink)}
.fl-page .fl-dock .fl-err-note{color:var(--warn-ink)}
#toast.fl-toast-up{bottom:var(--fl-toast-bottom,92px)}

/* Dialogs */
.fl-dlg{width:min(460px,calc(100vw - 32px));padding:24px 26px 22px;border:0;border-radius:18px;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal);overscroll-behavior:contain;font-family:var(--f-ui)}
.fl-dlg::backdrop{background:var(--scrim)}
.fl-dlg :is(h2,p,ul,li){margin:0;padding:0}
.fl-dlg ul{list-style:none}
.fl-dlg button,.fl-dlg input,.fl-dlg select{font-family:inherit;color:inherit}
.fl-dlg .fl-dlg-rules{display:grid;gap:12px;margin:16px 0 20px}
.fl-dlg .fl-dlg-note{margin-top:6px}
.fl-dlg .fl-dlg-rules li{padding:10px 12px;border-radius:10px;background:var(--panel-2)}
.fl-dlg .fl-dlg-field{display:grid;gap:6px;margin:16px 0 12px}
.fl-dlg .fl-dlg-field input,.fl-dlg .fl-dlg-field select{min-height:40px;padding:6px 12px;border:1px solid var(--rule-2);border-radius:10px;background:var(--panel);width:100%}
.fl-dlg .fl-dlg-chips{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:12px}
.fl-dlg .fl-dlg-chips button{min-height:34px;padding:5px 12px;border-radius:99px;background:var(--raise);color:var(--ink-2);cursor:pointer;border:0}
.fl-dlg .fl-dlg-chips button[aria-pressed=true]{background:var(--ac-bg);color:var(--ac-soft);box-shadow:var(--inset-ac)}
.fl-dlg .fl-dlg-err{margin:8px 0 12px;padding:8px 12px;border-radius:10px;background:var(--warn-bg);color:var(--warn-ink)}
.fl-dlg .fl-dlg-acts{display:flex;justify-content:flex-end;gap:8px;margin-top:16px}
.fl-dlg .fl-dlg-btn{display:inline-flex;align-items:center;justify-content:center;min-height:40px;padding:7px 16px;border-radius:10px;border:1px solid var(--rule-2);background:var(--panel);color:var(--ink-2);cursor:pointer}
.fl-dlg .fl-dlg-btn.fl-pri{background:var(--ac-soft);border-color:var(--ac-soft);color:var(--on-ac)}

/* Wide screens */
@media (min-width:1696px){
  .fl-page .fl-list.fl-big{grid-template-columns:repeat(5,minmax(0,1fr))}
}

/* Tablet */
@media (max-width:1180px){
  .fl-page .fl-layout{grid-template-columns:minmax(0,1fr)}
  .fl-page .fl-tree{position:static}
}

/* Mobile */
@media (max-width:760px){
  .fl-page .fl-btn{min-height:40px}
  .fl-page .wf-acts>.fl-btn{position:relative;min-height:38px}
  .fl-page .wf-acts>.fl-btn::after{content:"";position:absolute;inset:-3px 0}
  .fl-page .fl-seg button{position:relative}
  .fl-page .fl-seg button::after{content:"";position:absolute;inset:-5px 0}
  .fl-page .fl-ck{width:40px;height:42px;margin:-12px -11px}
  .fl-page .fl-list.fl-big .fl-row>.fl-ck{margin:-6px}
  .fl-page .fl-tree{display:flex;gap:6px;overflow-x:auto;margin:-2px -16px;padding:4px 16px;background:none;box-shadow:none;border-radius:0;scrollbar-width:none}
  .fl-page .fl-tree::-webkit-scrollbar{display:none}
  .fl-page .fl-tree hr,.fl-page .fl-ndh{display:none}
  .fl-page .fl-tree-skel{display:flex;gap:6px;padding:2px 0}
  .fl-page .fl-tree-skel i{flex:0 0 76px;height:40px;border-radius:99px}
  .fl-page .fl-nd{position:relative;flex:0 0 auto;min-height:36px;padding:6px 12px;border-radius:99px;background:var(--panel);box-shadow:inset 0 0 0 1px var(--rule)}
  .fl-page .fl-nd::after{content:"";position:absolute;inset:-4px 0}
  .fl-page .fl-nd[aria-pressed=true]{box-shadow:var(--inset-ac)}
  .fl-page .fl-flh{flex-wrap:wrap;padding:14px 16px}
  .fl-page .fl-flh>div:first-child{flex:1 1 200px}
  .fl-page .fl-find{order:3;flex:1 1 100%}
  .fl-page .fl-find::after{content:"";position:absolute;inset:-2px 0}
  .fl-page .fl-find input{min-height:38px}
  .fl-page .fl-flt{display:none}
  .fl-page .fl-row{grid-template-columns:18px 72px minmax(0,1fr) auto;gap:4px 12px;padding:11px 16px}
  .fl-page .fl-row .fl-nm{grid-row:1/3;grid-column:3}
  .fl-page .fl-row>.fl-ck,.fl-page .fl-row>.fl-th{grid-row:1/3}
  .fl-page .fl-row .fl-at{grid-column:4;grid-row:1;text-align:right}
  .fl-page .fl-row .fl-sta{grid-column:4;grid-row:2;flex-direction:column;align-items:flex-end}
  .fl-page .fl-row .fl-du,.fl-page .fl-row .fl-use{display:none}
  .fl-page .fl-list.fl-big{grid-template-columns:repeat(2,minmax(0,1fr));padding:4px 16px 16px}
  .fl-page .fl-dock{flex-wrap:wrap;bottom:66px;gap:8px;padding:10px;border-radius:20px}
  .fl-page .fl-dock>div{flex:1 1 100%;padding:0 4px}
  .fl-page .fl-dock .fl-btn{flex:1;min-height:42px;padding:8px 10px}
  .fl-page .fl-dock .fl-menu{flex:1;display:flex}
  .fl-page .fl-dock .fl-menu>summary{flex:1}
  .fl-page .fl-dock .fl-mn{right:auto;left:0}
}
`);

const esc = v => String(v ?? '').replace(/[&<>"']/g, c =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

function withWbr(name) {
  return esc(name).replace(/_/g, '_<wbr>');
}

function formatClock(ms) {
  if (!Number.isFinite(ms) || ms <= 0) return '';
  const totalSec = Math.round(ms / 1000);
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

function parseCaptured(raw) {
  if (!raw) return null;
  const s = String(raw).trim();
  let m = s.match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/);
  if (m) return {month: Number(m[2]), day: Number(m[3]), hm: `${m[4]}:${m[5]}`, hasTime: true, dateKey: `${m[1]}-${m[2]}-${m[3]}`};
  m = s.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (m) return {month: Number(m[2]), day: Number(m[3]), hm: `${Number(m[2])}/${Number(m[3])}`, hasTime: false, dateKey: s};
  m = s.match(/^(\d{4})(\d{2})(\d{2})$/);
  if (m) return {month: Number(m[2]), day: Number(m[3]), hm: `${Number(m[2])}/${Number(m[3])}`, hasTime: false, dateKey: `${m[1]}-${m[2]}-${m[3]}`};
  return {month: 0, day: 0, hm: s, hasTime: false, dateKey: s};
}

function formatSpan(shown, span) {
  const count = `${shown} 个`;
  if (!span || !span.from || !span.to) return count;
  const a = parseCaptured(span.from);
  const b = parseCaptured(span.to);
  if (!a || !b) return count;
  if (a.dateKey === b.dateKey && a.hasTime && b.hasTime) {
    if (a.hm === b.hm) return `${count}，${a.month} 月 ${a.day} 日 ${a.hm}`;
    return `${count}，${a.month} 月 ${a.day} 日 ${a.hm} 到 ${b.hm}`;
  }
  if (a.dateKey === b.dateKey && a.month && a.day) {
    return `${count}，${a.month} 月 ${a.day} 日`;
  }
  if (a.month && b.month) {
    const start = a.hasTime ? `${a.month} 月 ${a.day} 日 ${a.hm}` : `${a.month} 月 ${a.day} 日`;
    const end = b.hasTime ? `${b.month} 月 ${b.day} 日 ${b.hm}` : `${b.month} 月 ${b.day} 日`;
    return `${count}，${start} 到 ${end}`;
  }
  return count;
}

function formatSelectionNote(selectedMap) {
  const counts = new Map();
  let plain = 0;
  for (const meta of selectedMap.values()) {
    const note = (meta.fixNote || '').trim();
    if (note) counts.set(note, (counts.get(note) || 0) + 1);
    else plain += 1;
  }
  const parts = [...counts.entries()].map(([k, n]) => `${n} 个${k}`);
  if (!parts.length) return plain ? `${plain} 个已选` : '';
  return parts.join('，');
}

function formatUseIn(row) {
  const list = Array.isArray(row.useIn) ? row.useIn : [];
  if (!list.length) return '没用过';
  return list.map(u => {
    const stage = u.stage || '';
    return stage ? `${u.title}，${stage}` : u.title;
  }).join('、');
}

function stateHtml(row) {
  const noteText = row.stateNote || '原片';
  const note = `<small class="ty-note fl-sta-note">${esc(noteText)}</small>`;
  if (row.state === 'fixed') return `<span class="fl-tag ty-label fl-ok">已修</span>${row.stateNote ? note : ''}`;
  if (row.state === 'shaky') return `<span class="fl-tag ty-label fl-you">待防抖</span>${note}`;
  if (row.state === 'toFix') return `<span class="fl-tag ty-label fl-you">待修</span>${row.stateNote ? note : ''}`;
  return note;
}

export function mount(ctx) {
  const {root, draft = {}, run, go, signal, onDispose} = ctx;
  const catalog = Array.isArray(ctx.catalog) ? ctx.catalog : [];
  const hasRename = catalog.some(spec => spec && spec.op === 'footage.rename.plan');
  const stateBlock = ctx.stateBlock || defaultStateBlock;

  // Adopt shared .wf-head stylesheet from workframe.js without duplicating its rules.
  workHead({}, {screen: 'files'});
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, STYLES];

  // Page state persisted softly in draft for switches
  const filter = {
    node: draft.node || 'all', // 'all' | 'scene:<name>' | 'state:<key>' | 'work:<id>' | 'unused'
    query: draft.query || '',
    view: draft.view === 'grid' ? 'grid' : 'list',
  };
  const selected = new Map(); // rowId -> {rowId, fixNote, starred, registered, title, fileName, assetId, version, frame}
  const changeListeners = new Set();
  let lastData = null;
  let loadedRows = [];
  let cursor = null;
  let loading = false;
  let loadingMore = false;
  let reqSeq = 0;
  let readAbort = null;
  let searchTimer = null;
  let toastTimer = null;
  let dockError = '';
  let activeDialog = null;
  let clipModal = null;
  let disposed = false;

  root.innerHTML = `<div class="fl-page ty-body">
    <header class="wf-head" data-design-id="files-head" data-design-component="screen-head">
      <div>
        <small class="wf-crumb ty-note"><button type="button" class="ty-note" data-go-projects>项目</button></small>
        <h1 class="ty-page-title" data-group-title>素材</h1>
        <small class="fl-pp fl-sub ty-note" data-group-sub></small>
      </div>
      <div class="wf-acts">
        <div class="wf-seg3" role="group" aria-label="看什么">
          <button type="button" class="ty-body" aria-pressed="false" data-go-projects data-works-btn>作品</button>
          <button type="button" class="ty-body" aria-pressed="true" data-files-btn>素材</button>
        </div>
        <button type="button" class="btn wf-btn fl-btn ty-body" data-rules>起名规则</button>
        <button type="button" class="btn wf-btn fl-btn ty-body" data-go-inbox>${ICONS.folderPlus}导入</button>
      </div>
    </header>
    <div class="fl-layout" data-layout>
      <nav class="fl-box fl-tree" aria-label="按场景看" data-design-id="files-tree" data-design-component="scenetree" data-tree></nav>
      <div class="fl-stack">
        <div class="fl-feedback ty-note" data-feedback role="status" aria-live="polite" hidden></div>
        <section class="fl-box" data-design-id="files-list" data-design-component="filetable" data-list-box>
          <header class="fl-flh">
            <div>
              <h2 class="sec-title ty-secondary-page-title" data-typo-role="heading" data-listname>全部</h2>
              <small class="fl-pp ty-note" data-listnote></small>
            </div>
            <label class="fl-find" data-field>
              ${ICONS.search}
              <span class="fl-sr field-label ty-note">找素材</span>
              <input class="ty-body" type="search" placeholder="找画面、标签、时间" value="${esc(filter.query)}" data-find>
            </label>
            <div class="fl-seg fl-ico" role="group" aria-label="怎么排">
              <button type="button" aria-pressed="${filter.view === 'list'}" aria-label="列表" data-view="list">${ICONS.list}</button>
              <button type="button" aria-pressed="${filter.view === 'grid'}" aria-label="大图" data-view="grid">${ICONS.grid}</button>
            </div>
          </header>
          <div class="fl-banner ty-note" data-unreadable hidden></div>
          <div class="fl-flt" aria-hidden="true">
            <span></span><span></span>
            <small class="ty-label">名字</small>
            <small class="ty-label">几点拍</small>
            <small class="ty-label">多长</small>
            <small class="ty-label">修过没有</small>
            <small class="ty-label">用在哪</small>
          </div>
          <div class="fl-skel" data-skel hidden><i></i><i></i><i></i><i></i></div>
          <div class="fl-state" data-state hidden></div>
          <ul class="fl-list" data-files></ul>
          <small class="fl-pp fl-more ty-note" data-more hidden></small>
          <div class="fl-sentinel" data-sentinel></div>
        </section>
        <div class="fl-dock" data-design-id="files-bar" data-design-component="actionbar" data-dock hidden>
          <div>
            <b class="ty-row-title" data-picked-label></b>
            <small class="fl-pp ty-note" data-picked-note></small>
          </div>
          <details class="fl-menu fl-up" data-more-menu>
            <summary class="fl-btn ty-body">更多${ICONS.down}</summary>
            <div class="fl-mn">
              <button type="button" data-act="star"><span class="ty-body" data-star-label>收藏</span><span class="ty-note">以后在素材库里排在最前</span></button>
              ${hasRename ? '<button type="button" data-act="rename-restore"><span class="ty-body">改回原名</span><span class="ty-note">改回拍下来时的名字</span></button>' : ''}
              <button type="button" data-act="move-scene"><span class="ty-body">移到别的场景</span></button>
              <button type="button" data-act="reveal"><span class="ty-body">在访达里打开</span></button>
              <div data-slot="storage"></div>
            </div>
          </details>
          ${hasRename ? '<button type="button" class="fl-btn ty-body" data-act="rename-plan">批量改名</button>' : ''}
          <button type="button" class="fl-btn ty-row-title fl-pri" data-act="mend">去修</button>
        </div>
      </div>
    </div>
  </div>`;

  const $ = sel => root.querySelector(sel);
  const titleEl = $('[data-group-title]');
  const subEl = $('[data-group-sub]');
  const worksBtn = $('[data-works-btn]');
  const filesBtn = $('[data-files-btn]');
  const layoutEl = $('[data-layout]');
  const treeEl = $('[data-tree]');
  const listBox = $('[data-list-box]');
  const listNameEl = $('[data-listname]');
  const listNoteEl = $('[data-listnote]');
  const findInput = $('[data-find]');
  const unreadableEl = $('[data-unreadable]');
  const skelEl = $('[data-skel]');
  const stateEl = $('[data-state]');
  const listEl = $('[data-files]');
  const moreEl = $('[data-more]');
  const sentinelEl = $('[data-sentinel]');
  const dockEl = $('[data-dock]');
  const pickedLabel = $('[data-picked-label]');
  const pickedNote = $('[data-picked-note]');
  const moreMenu = $('[data-more-menu]');
  const starLabel = $('[data-star-label]');
  const feedbackEl = $('[data-feedback]');

  function notifySelection() {
    const ids = [...selected.keys()];
    for (const fn of changeListeners) {
      try { fn(ids); } catch { /* slot listener error must not break files page */ }
    }
  }

  function clearToast() {
    clearTimeout(toastTimer);
    toastTimer = null;
    const toast = document.querySelector('#toast');
    if (toast) {
      toast.classList.remove('show', 'error', 'fl-toast-up');
      toast.style.removeProperty('--fl-toast-bottom');
    }
  }

  function showToast(message) {
    const toast = document.querySelector('#toast');
    if (!toast) {
      showFeedback(message, false);
      return;
    }
    clearTimeout(toastTimer);
    let bottomPx = 18;
    if (!dockEl.hidden) {
      const rect = dockEl.getBoundingClientRect();
      const gap = Math.max(0, window.innerHeight - rect.top);
      bottomPx = Math.max(92, Math.round(gap + 12));
    }
    toast.style.setProperty('--fl-toast-bottom', `${bottomPx}px`);
    toast.textContent = String(message);
    toast.classList.remove('error');
    toast.classList.add('show', 'fl-toast-up');
    toastTimer = setTimeout(() => {
      toast.classList.remove('show', 'fl-toast-up');
      toast.style.removeProperty('--fl-toast-bottom');
    }, 2600);
  }

  function showDockError(message) {
    if (!dockEl.hidden) {
      dockError = String(message || '');
      pickedNote.textContent = dockError;
      pickedNote.classList.add('fl-err-note');
      pickedNote.setAttribute('role', 'alert');
      feedbackEl.hidden = true;
      return;
    }
    showFeedback(message, true);
  }

  function clearDockError() {
    if (!dockError) return;
    dockError = '';
    pickedNote.classList.remove('fl-err-note');
    pickedNote.removeAttribute('role');
    if (selected.size) pickedNote.textContent = formatSelectionNote(selected);
  }

  function showFeedback(message, isError = false) {
    if (!message) {
      feedbackEl.hidden = true;
      feedbackEl.textContent = '';
      feedbackEl.classList.remove('fl-err');
      return;
    }
    feedbackEl.hidden = false;
    feedbackEl.textContent = message;
    feedbackEl.classList.toggle('fl-err', isError);
  }

  function closeDialog() {
    if (activeDialog) {
      const dlg = activeDialog;
      activeDialog = null;
      try { dlg.close(); } catch { /* already closed */ }
      dlg.remove();
    }
  }

  function activeNodeTitle() {
    const n = filter.node;
    if (n === 'all') return '全部';
    if (n === 'unused') return '没用过';
    if (n.startsWith('scene:')) return n.slice(6);
    if (n.startsWith('state:')) return STATE_LABELS[n.slice(6)] || n.slice(6);
    if (n.startsWith('work:')) {
      const id = n.slice(5);
      const w = (lastData?.works || []).find(item => item.projectId === id);
      return w ? w.title : '按作品';
    }
    return '全部';
  }

  function activeFilterConditions() {
    const parts = [];
    if (filter.query.trim()) parts.push(`搜「${filter.query.trim()}」`);
    if (filter.node !== 'all') parts.push(`「${activeNodeTitle()}」`);
    return parts;
  }

  function buildRequestParams(nextCursor = null) {
    const params = {projectId: ctx.projectId};
    if (filter.node.startsWith('scene:')) params.scene = filter.node.slice(6);
    else if (filter.node.startsWith('state:')) params.state = filter.node.slice(6);
    else if (filter.node === 'unused') params.work = 'unused';
    else if (filter.node.startsWith('work:')) params.work = filter.node.slice(5);
    if (filter.query.trim()) params.query = filter.query.trim();
    if (nextCursor) params.cursor = nextCursor;
    return params;
  }

  function syncDraft() {
    draft.node = filter.node;
    draft.query = filter.query;
    draft.view = filter.view;
  }

  function renderHeader(data) {
    titleEl.textContent = data.groupTitle || '素材';
    const sceneCount = (data.scenes || []).length;
    subEl.textContent = `${data.total} 个素材，分在 ${sceneCount} 个场景`;
    worksBtn.textContent = `作品 ${data.workCount}`;
    filesBtn.textContent = `素材 ${data.total}`;
  }

  function renderTree(data) {
    const nodes = [];
    const btn = (nodeKey, label, count, warn = false) =>
      `<button class="fl-nd ty-body${warn ? ' fl-warn' : ''}" type="button" aria-pressed="${filter.node === nodeKey}" data-node="${esc(nodeKey)}"><span>${esc(label)}</span><span class="ty-note">${Number(count) || 0}</span></button>`;

    nodes.push(btn('all', '全部', data.total));
    for (const s of data.scenes || []) {
      nodes.push(btn(`scene:${s.name}`, s.name, s.count));
    }
    nodes.push('<hr>');
    const st = data.states || {};
    nodes.push(btn('state:shaky', '待防抖', st.shaky, true));
    nodes.push(btn('state:toFix', '待修', st.toFix, true));
    nodes.push(btn('state:fixed', '修过的', st.fixed));
    nodes.push(btn('state:raw360', '全景原片', st.raw360));
    nodes.push(btn('state:unnamed', '还没起名', st.unnamed, true));
    nodes.push('<hr>');
    nodes.push('<p class="fl-ndh ty-label">按作品看</p>');
    for (const w of data.works || []) {
      nodes.push(btn(`work:${w.projectId}`, w.title, w.count));
    }
    nodes.push(btn('unused', '没用过', data.unusedCount));
    treeEl.innerHTML = nodes.join('');
  }

  function renderUnreadable(data) {
    const list = Array.isArray(data?.unreadable) ? data.unreadable : [];
    if (!list.length) {
      unreadableEl.hidden = true;
      unreadableEl.replaceChildren();
      return;
    }
    const names = list.map(u => u.title || '一件作品').join('、');
    unreadableEl.hidden = false;
    unreadableEl.innerHTML = `${ICONS.warn}<span>${esc(names)}的清单没读到，别的照列。</span><button type="button" class="fl-btn ty-note" data-retry>再试一次</button>`;
  }

  function syncViewMode() {
    const isGrid = filter.view === 'grid';
    listBox.classList.toggle('fl-grid-on', isGrid);
    listEl.classList.toggle('fl-big', isGrid);
    root.querySelectorAll('[data-view]').forEach(btn => {
      btn.setAttribute('aria-pressed', String(btn.dataset.view === filter.view));
    });
  }

  function syncDock() {
    const count = selected.size;
    dockEl.hidden = count === 0;
    if (!count) {
      moreMenu.open = false;
      dockError = '';
      pickedNote.classList.remove('fl-err-note');
      pickedNote.removeAttribute('role');
      return;
    }
    pickedLabel.textContent = `选了 ${count} 个`;
    if (dockError) {
      pickedNote.textContent = dockError;
      pickedNote.classList.add('fl-err-note');
      pickedNote.setAttribute('role', 'alert');
    } else {
      pickedNote.textContent = formatSelectionNote(selected);
      pickedNote.classList.remove('fl-err-note');
      pickedNote.removeAttribute('role');
    }
    const allStarred = [...selected.values()].every(m => m.starred);
    starLabel.textContent = allStarred ? '取消收藏' : '收藏';
    const starBtn = dockEl.querySelector('[data-act="star"]');
    if (starBtn) {
      const anyRegistered = [...selected.values()].some(m => m.registered);
      starBtn.disabled = !anyRegistered;
    }
  }

  function buildThumb(row) {
    if (!row.frame) {
      return row.kind === 'video' ? ICONS.video : ICONS.photo;
    }
    const src = withFrameWidth(row.frame, 320);
    return `<img src="${esc(src)}" alt="" loading="lazy" data-kind="${esc(row.kind)}">`;
  }

  function rowHtml(row) {
    const checked = selected.has(row.rowId);
    const parsedTime = parseCaptured(row.capturedAt);
    const atText = parsedTime ? parsedTime.hm : '';
    const durText = row.kind === 'photo' ? '照片' : (formatClock(row.durationMs) || '视频');
    const star = row.starred ? ICONS.star : '';
    const gridNote = esc(row.stateNote || '原片');
    return `<li class="fl-row" data-row-id="${esc(row.rowId)}">
      <label class="fl-ck"><input type="checkbox" aria-label="选中 ${esc(row.title)}" data-pick="${esc(row.rowId)}"${checked ? ' checked' : ''}></label>
      <button class="fl-th" type="button" aria-label="放大看${esc(row.title)}" data-look="${esc(row.rowId)}">${buildThumb(row)}</button>
      <div class="fl-nm">
        <p class="ty-row-title"><span class="fl-title">${esc(row.title)}</span>${star}</p>
        <small class="fl-pp ty-note">${withWbr(row.fileName)}</small>
        <small class="fl-pp ty-note fl-grid-note">${gridNote}</small>
      </div>
      <span class="ty-body fl-at">${esc(atText)}</span>
      <span class="ty-body fl-du">${esc(durText)}</span>
      <span class="fl-sta">${stateHtml(row)}</span>
      <small class="ty-note fl-use">${esc(formatUseIn(row))}</small>
    </li>`;
  }

  function bindBrokenImages() {
    listEl.querySelectorAll('.fl-th img').forEach(img => {
      img.addEventListener('error', () => {
        const icon = img.dataset.kind === 'video' ? ICONS.video : ICONS.photo;
        const wrap = document.createElement('span');
        wrap.innerHTML = icon;
        img.replaceWith(wrap.firstElementChild);
      }, {once: true, signal});
    });
  }

  function renderMore(data) {
    if (!loadedRows.length) {
      moreEl.hidden = true;
      return;
    }
    moreEl.hidden = false;
    if (cursor !== null) {
      moreEl.textContent = `前 ${loadedRows.length} 个，往下滚接着看`;
    } else {
      moreEl.textContent = `一共 ${loadedRows.length} 个`;
    }
  }

  function renderRows(data) {
    syncViewMode();
    listNameEl.textContent = activeNodeTitle();
    listNoteEl.textContent = formatSpan(data.shown, data.span);
    stateEl.hidden = true;
    stateEl.replaceChildren();
    skelEl.hidden = true;

    if (data.total === 0 && !data.unreadable?.length) {
      listEl.replaceChildren();
      moreEl.hidden = true;
      stateEl.hidden = false;
      stateEl.innerHTML = stateBlock('empty', {screen: 'files'});
      const act = stateEl.querySelector('[data-state-action]');
      if (act) act.onclick = () => go('inbox');
      return;
    }
    if (!loadedRows.length && activeFilterConditions().length) {
      listEl.replaceChildren();
      moreEl.hidden = true;
      const conds = activeFilterConditions().join('、');
      stateEl.hidden = false;
      stateEl.innerHTML = stateBlock('filtered', {
        screen: 'files',
        filter: conds,
      });
      const strong = stateEl.querySelector('[data-design-state="filtered"] strong');
      if (strong) strong.textContent = `${conds}没有找到`;
      const act = stateEl.querySelector('[data-state-action]');
      if (act) {
        act.onclick = () => {
          filter.node = 'all';
          filter.query = '';
          findInput.value = '';
          syncDraft();
          void load({reset: true});
        };
      }
      return;
    }
    listEl.innerHTML = loadedRows.map(rowHtml).join('');
    bindBrokenImages();
    renderMore(data);
  }

  function syncSelectionMetaFromRows(rows) {
    let changed = false;
    for (const r of rows) {
      if (selected.has(r.rowId)) {
        selected.set(r.rowId, {
          rowId: r.rowId,
          fixNote: r.fixNote || '',
          starred: Boolean(r.starred),
          registered: Boolean(r.registered),
          title: r.title,
          fileName: r.fileName,
          assetId: r.assetId,
          version: r.version,
          frame: r.frame || '',
        });
        changed = true;
      }
    }
    if (changed) syncDock();
  }

  function renderTreeSkeleton() {
    layoutEl.classList.remove('fl-no-tree');
    treeEl.hidden = false;
    treeEl.innerHTML = `<div class="fl-tree-skel" aria-hidden="true">${'<i></i>'.repeat(6)}</div>`;
  }

  async function load({reset = false} = {}) {
    if (disposed) return;
    if (!reset && (loading || loadingMore || cursor === null)) return;
    if (reset) {
      readAbort?.abort();
      readAbort = new AbortController();
      loading = true;
      loadingMore = false;
      cursor = null;
      if (!lastData) {
        renderTreeSkeleton();
        skelEl.hidden = false;
        stateEl.hidden = true;
        listEl.replaceChildren();
        moreEl.hidden = true;
      }
    } else {
      loadingMore = true;
    }
    const mySeq = ++reqSeq;
    const reqSignal = reset ? AbortSignal.any([signal, readAbort.signal]) : signal;
    try {
      const {data} = await run('footage.files.show', buildRequestParams(reset ? null : cursor), {signal: reqSignal});
      if (disposed || reqSignal.aborted || mySeq !== reqSeq) return;
      lastData = data;
      cursor = data.cursor ?? null;
      if (reset) {
        loadedRows = Array.isArray(data.rows) ? data.rows.slice() : [];
      } else {
        const seen = new Set(loadedRows.map(r => r.rowId));
        for (const r of data.rows || []) {
          if (!seen.has(r.rowId)) {
            seen.add(r.rowId);
            loadedRows.push(r);
          }
        }
      }
      layoutEl.classList.remove('fl-no-tree');
      treeEl.hidden = false;
      renderHeader(data);
      renderTree(data);
      renderUnreadable(data);
      renderRows(data);
      syncSelectionMetaFromRows(loadedRows);
      syncDock();
    } catch (error) {
      if (disposed || reqSignal.aborted || mySeq !== reqSeq) return;
      skelEl.hidden = true;
      if (reset && !lastData) {
        treeEl.hidden = true;
        treeEl.replaceChildren();
        layoutEl.classList.add('fl-no-tree');
        stateEl.hidden = false;
        stateEl.innerHTML = stateBlock(error.state === 'denied' ? 'denied' : 'error', {
          screen: 'files',
          note: toldOr(error, '素材没读到，归档里的原片没有动'),
        });
        const act = stateEl.querySelector('[data-state-action]');
        if (act) act.onclick = () => void load({reset: true});
      } else {
        showDockError(toldOr(error, '素材没读到，归档里的原片没有动'));
      }
    } finally {
      if (mySeq === reqSeq) {
        loading = false;
        loadingMore = false;
      }
    }
  }

  function openRulesDialog() {
    closeDialog();
    const dlg = document.createElement('dialog');
    dlg.className = 'fl-dlg';
    dlg.setAttribute('aria-label', '起名规则');
    dlg.innerHTML = `<h2 class="sec-title ty-secondary-page-title" data-typo-role="heading">怎么给素材起名</h2>
      <ul class="fl-dlg-rules">${NAMING_RULES.map(r => `<li><p class="ty-body">${esc(r)}</p></li>`).join('')}</ul>
      <div class="fl-dlg-acts"><button type="button" class="fl-dlg-btn fl-pri ty-body" data-close>知道了</button></div>`;
    dlg.addEventListener('click', e => {
      if (e.target === dlg || e.target.closest('[data-close]')) closeDialog();
    });
    dlg.addEventListener('cancel', e => { e.preventDefault(); closeDialog(); });
    document.body.append(dlg);
    activeDialog = dlg;
    dlg.showModal();
  }

  function openMoveSceneDialog() {
    if (!selected.size) return;
    closeDialog();
    const rowIds = [...selected.keys()];
    const existingScenes = (lastData?.scenes || []).map(s => s.name);
    const dlg = document.createElement('dialog');
    dlg.className = 'fl-dlg';
    dlg.setAttribute('aria-label', '移到别的场景');
    dlg.innerHTML = `<h2 class="sec-title ty-secondary-page-title" data-typo-role="heading">移到哪个场景</h2>
      <p class="ty-note fl-dlg-note">只换分组，归档里的文件不动</p>
      <div class="fl-dlg-field">
        <label class="field-label ty-note" data-field for="fl-scene-input">场景名</label>
        <input id="fl-scene-input" type="text" maxlength="64" placeholder="选下面已有的，或者输入新场景" value="${esc(existingScenes[0] || '')}">
      </div>
      <div class="fl-dlg-chips">${existingScenes.map(name => `<button type="button" class="ty-note" aria-pressed="false" data-scene-chip="${esc(name)}">${esc(name)}</button>`).join('')}</div>
      <div class="fl-dlg-err ty-note" data-dlg-err role="alert" hidden></div>
      <div class="fl-dlg-acts">
        <button type="button" class="fl-dlg-btn ty-body" data-close>先不</button>
        <button type="button" class="fl-dlg-btn fl-pri ty-body" data-submit>移动 ${rowIds.length} 个</button>
      </div>`;
    const input = dlg.querySelector('#fl-scene-input');
    const errBox = dlg.querySelector('[data-dlg-err]');
    const submitBtn = dlg.querySelector('[data-submit]');

    dlg.addEventListener('click', async e => {
      if (e.target === dlg || e.target.closest('[data-close]')) { closeDialog(); return; }
      const chip = e.target.closest('[data-scene-chip]');
      if (chip) {
        input.value = chip.dataset.sceneChip;
        dlg.querySelectorAll('[data-scene-chip]').forEach(c => c.setAttribute('aria-pressed', String(c === chip)));
        return;
      }
      if (e.target.closest('[data-submit]')) {
        const scene = input.value.trim();
        if (!scene) {
          errBox.hidden = false;
          errBox.textContent = '先写一个场景名';
          return;
        }
        errBox.hidden = true;
        submitBtn.disabled = true;
        try {
          // Do not pass page signal: writes must finish even if the user navigates away.
          await run('footage.files.scene', {projectId: ctx.projectId, rowIds, scene});
          closeDialog();
          clearDockError();
          showToast(`已移到「${scene}」，文件没有动`);
          await load({reset: true});
        } catch (error) {
          submitBtn.disabled = false;
          errBox.hidden = false;
          errBox.textContent = toldOr(error, '没能移到这个场景，可以再试一次');
        }
      }
    });
    dlg.addEventListener('cancel', e => { e.preventDefault(); closeDialog(); });
    document.body.append(dlg);
    activeDialog = dlg;
    dlg.showModal();
  }

  async function toggleStarSelected() {
    const metas = [...selected.values()].filter(m => m.registered);
    if (!metas.length) {
      showDockError('没登记的旧素材不能收藏');
      return;
    }
    const allStarred = metas.every(m => m.starred);
    const action = allStarred ? 'unstar' : 'star';
    const rowIds = metas.map(m => m.rowId);
    try {
      await run('footage.files.mark', {projectId: ctx.projectId, rowIds, action});
      for (const m of metas) m.starred = action === 'star';
      clearDockError();
      syncDock();
      showToast(action === 'star' ? '收藏了，素材库里排在最前' : '取消收藏了');
      await load({reset: true});
    } catch (error) {
      showDockError(toldOr(error, '没存上收藏状态，可以再试一次'));
    }
  }

  async function revealSelected() {
    const rowIds = [...selected.keys()];
    if (!rowIds.length) return;
    if (rowIds.length > 20) {
      showDockError('一次最多 20 个');
      return;
    }
    try {
      await run('footage.files.reveal', {projectId: ctx.projectId, rowIds});
      clearDockError();
      showToast(rowIds.length > 1 ? `已在访达里选中 ${rowIds.length} 个` : '已在访达里选中');
    } catch (error) {
      showDockError(toldOr(error, '没能打开访达'));
    }
  }

  async function openRenameDialog(mode) {
    const all = [...selected.values()];
    const registered = all.filter(m => m.registered && m.assetId);
    const unregisteredCount = all.length - registered.length;
    if (!registered.length) {
      showDockError(`没归档的 ${unregisteredCount || all.length} 个改不了名`);
      return;
    }
    try {
      const mod = await import('/ui/renamesheet.js');
      const fn = mod?.openRename;
      if (typeof fn !== 'function') {
        showDockError('改名窗口没打开，再试一次');
        return;
      }
      if (unregisteredCount > 0) {
        showDockError(`没归档的 ${unregisteredCount} 个改不了名`);
      } else {
        clearDockError();
      }
      const items = registered.map(m => ({
        assetId: m.assetId,
        title: m.title,
        fileName: m.fileName,
        frame: m.frame || '',
      }));
      await fn({
        run,
        items,
        mode,
        onDone: () => {
          clearDockError();
          void load({reset: true});
        },
      });
    } catch (error) {
      showDockError(toldOr(error, '改名窗口没打开，再试一次'));
    }
  }

  function rowToClipItem(row) {
    const isRegisteredVideo = Boolean(row.registered && row.assetId && row.kind === 'video');
    return {
      assetId: row.registered ? row.assetId : null,
      version: row.version || 1,
      kind: row.kind,
      title: row.title,
      fileName: row.fileName,
      frame: row.frame || '',
      clipUrl: isRegisteredVideo
        ? `/api/footage/clip/${'0'.repeat(64)}/${encodeURIComponent(row.assetId)}`
        : '',
      capturedAt: row.capturedAt || '',
      durationMs: row.durationMs || 0,
      tags: row.tags || [],
      starred: Boolean(row.starred),
      useCount: row.usedCount || 0,
      used: formatUseIn(row),
      place: row.scene || '',
      _row: row,
    };
  }

  function openRowClipView(rowId) {
    const index = loadedRows.findIndex(r => r.rowId === rowId);
    if (index < 0) return;
    const clipItems = loadedRows.map(rowToClipItem);
    const current = clipItems[index];
    clipModal?.dispose?.();
    clipModal = openClipView({
      item: current,
      items: clipItems,
      index,
      ariaLabel: '看一个素材',
      isVideo: item => Boolean(item?.clipUrl),
      star: current._row.registered ? {
        isPressed: item => Boolean(item?._row?.starred),
        labelOn: '已收藏',
        labelOff: '收藏',
        onToggle: async (item, btn, refreshStar) => {
          const r = item?._row;
          if (!r || !r.registered) return;
          const action = r.starred ? 'unstar' : 'star';
          btn.disabled = true;
          try {
            await run('footage.files.mark', {projectId: ctx.projectId, rowIds: [r.rowId], action});
            r.starred = action === 'star';
            if (selected.has(r.rowId)) selected.get(r.rowId).starred = r.starred;
            refreshStar?.();
            clearDockError();
            syncDock();
            showToast(action === 'star' ? '收藏了，素材库里排在最前' : '取消收藏了');
            await load({reset: true});
          } catch (error) {
            showDockError(toldOr(error, '没存上收藏状态，可以再试一次'));
          } finally {
            btn.disabled = false;
          }
        },
      } : undefined,
      onClose() { clipModal = null; },
    });
  }

  // Expose ctx.files BEFORE returning so mountSlots('storage') can bind synchronously.
  ctx.files = {
    selected: () => [...selected.keys()],
    onChange(fn) {
      if (typeof fn !== 'function') return () => {};
      changeListeners.add(fn);
      return () => changeListeners.delete(fn);
    },
    reload: () => load({reset: true}),
  };

  // Event wiring
  root.addEventListener('click', e => {
    const target = e.target;
    if (target.closest('[data-go-projects]')) { go('projects'); return; }
    if (target.closest('[data-go-inbox]')) { go('inbox'); return; }
    if (target.closest('[data-rules]')) { openRulesDialog(); return; }
    if (target.closest('[data-retry]')) { showFeedback(''); void load({reset: true}); return; }

    const nodeBtn = target.closest('[data-node]');
    if (nodeBtn) {
      const next = nodeBtn.dataset.node || 'all';
      if (next !== filter.node) {
        filter.node = next;
        syncDraft();
        void load({reset: true});
      }
      return;
    }

    const viewBtn = target.closest('[data-view]');
    if (viewBtn) {
      filter.view = viewBtn.dataset.view === 'grid' ? 'grid' : 'list';
      syncDraft();
      syncViewMode();
      return;
    }

    const actBtn = target.closest('[data-act]');
    if (actBtn) {
      const act = actBtn.dataset.act;
      moreMenu.open = false;
      if (act === 'mend') {
        go('mend', {projectId: ctx.projectId, draft: {rowIds: [...selected.keys()]}});
      } else if (act === 'star') {
        void toggleStarSelected();
      } else if (act === 'move-scene') {
        openMoveSceneDialog();
      } else if (act === 'reveal') {
        void revealSelected();
      } else if (act === 'rename-plan') {
        void openRenameDialog('names');
      } else if (act === 'rename-restore') {
        void openRenameDialog('original');
      }
      return;
    }

    const lookBtn = target.closest('[data-look]');
    if (lookBtn) {
      openRowClipView(lookBtn.dataset.look);
      return;
    }

    const rowEl = target.closest('.fl-row');
    if (rowEl && !target.closest('.fl-ck') && !target.closest('input')) {
      openRowClipView(rowEl.dataset.rowId);
    }
  }, {signal});

  listEl.addEventListener('change', e => {
    const cb = e.target.closest('[data-pick]');
    if (!cb) return;
    const rowId = cb.dataset.pick;
    const row = loadedRows.find(r => r.rowId === rowId);
    if (cb.checked) {
      selected.set(rowId, {
        rowId,
        fixNote: row?.fixNote || '',
        starred: Boolean(row?.starred),
        registered: Boolean(row?.registered),
        title: row?.title || '',
        fileName: row?.fileName || '',
        assetId: row?.assetId || null,
        version: row?.version || 0,
        frame: row?.frame || '',
      });
    } else {
      selected.delete(rowId);
    }
    clearDockError();
    syncDock();
    notifySelection();
  }, {signal});

  findInput.addEventListener('input', e => {
    filter.query = findInput.value;
    syncDraft();
    clearTimeout(searchTimer);
    if (!e.isComposing) {
      searchTimer = setTimeout(() => void load({reset: true}), 250);
    }
  }, {signal});

  findInput.addEventListener('compositionend', () => {
    filter.query = findInput.value;
    syncDraft();
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => void load({reset: true}), 200);
  }, {signal});

  findInput.addEventListener('search', () => {
    filter.query = findInput.value;
    syncDraft();
    clearTimeout(searchTimer);
    void load({reset: true});
  }, {signal});

  let observer = null;
  if (typeof IntersectionObserver === 'function') {
    observer = new IntersectionObserver(entries => {
      if (entries.some(en => en.isIntersecting) && cursor !== null && !loading && !loadingMore) {
        void load({reset: false});
      }
    }, {rootMargin: '200px'});
    observer.observe(sentinelEl);
  }

  // Initial load
  void load({reset: true});

  const dispose = () => {
    if (disposed) return;
    disposed = true;
    clearTimeout(searchTimer);
    clearToast();
    readAbort?.abort();
    observer?.disconnect();
    closeDialog();
    clipModal?.dispose?.();
    clipModal = null;
    changeListeners.clear();
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== STYLES);
  };
  onDispose?.(dispose);
  return {dispose, data: () => lastData};
}

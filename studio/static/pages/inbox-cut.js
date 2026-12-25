// Inbox desk lane 3: suggested cuts, per-item library cleanup, recent trash restore (F33, 7th draft).
import {openClipView} from '/ui/clipview.js';
import {formatBytes} from '/ui/bytes.js';
import {ensureStyles as ensureHeadStyles} from '/ui/workframe.js';

const CSS = `
.inbox-cut{container-type:inline-size;color:var(--ink);display:grid;gap:14px;min-width:0;overflow-wrap:anywhere;padding-bottom:24px}
.inbox-cut [hidden]{display:none!important}
.inbox-cut :is(h1,h2,h3,p,ul){margin:0}
.inbox-cut ul{list-style:none;padding:0}
.inbox-cut button{font:inherit;color:inherit;cursor:pointer}
.inbox-cut button:disabled{cursor:not-allowed;opacity:.48}
.inbox-cut :focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.inbox-cut .ty-note{color:var(--ink-3)}
.inbox-cut .ic{width:16px;height:16px;flex:none;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}

/* Top header */
.inbox-cut .wf-head{margin:0 0 6px}

/* Inline warnings / notices */
.inbox-cut .cut-banner{display:flex;align-items:center;justify-content:space-between;gap:10px 14px;flex-wrap:wrap;padding:10px 14px;border-radius:12px;background:var(--ac-bg);color:var(--ac-soft);border:1px solid var(--ac-2)}
.inbox-cut .cut-banner.is-warn{background:var(--warn-bg);color:var(--warn-ink);border-color:var(--warn-line)}
.inbox-cut .cut-banner.is-offline{background:var(--warn-bg);color:var(--ink-2);border-color:var(--warn-line)}
.inbox-cut .cut-banner>div{flex:1 1 220px;min-width:0;display:grid;gap:2px}
.inbox-cut .cut-banner .acts{display:flex;align-items:center;gap:8px;flex:none}

/* Buttons matching draft */
.inbox-cut .btn.sm{min-height:32px;padding:5px 10px;border-radius:9px;background:var(--panel);color:var(--ink-2);border:1px solid var(--rule-2);box-shadow:var(--shadow-btn);white-space:nowrap}
.inbox-cut .btn.pri{border-color:var(--ac-soft);background:var(--ac-soft);color:var(--on-ac)}
@media (hover:hover){
  .inbox-cut .btn.sm:not(:disabled):hover{border-color:var(--ac-2);background:var(--panel-2);color:var(--ink)}
  .inbox-cut .btn.pri:not(:disabled):hover{border-color:var(--ac-hover);background:var(--ac-hover);color:var(--on-ac)}
}

/* Suggested cuts grid */
.inbox-cut .tg3{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px 14px}
.inbox-cut .tc3{display:grid;grid-template-rows:auto 1fr auto;gap:4px;align-content:start;min-width:0}
.inbox-cut .tc3>.th{position:relative;display:grid;place-items:center;width:100%;height:auto;aspect-ratio:16/10;margin-bottom:4px;padding:0;border:0;border-radius:9px;overflow:hidden;background:var(--raise);cursor:zoom-in;text-align:center}
.inbox-cut .tc3>.th img{width:100%;height:100%;object-fit:cover;display:block}
.inbox-cut .tc3>.th.soft img{filter:blur(1.1px) saturate(.85)}
.inbox-cut .tc3>.th.dim img{filter:brightness(.58) saturate(.72)}
.inbox-cut .tc3.kept>.th img{filter:none}
.inbox-cut .tc3>.th.is-broken{cursor:zoom-in;background:var(--raise)}
@media (hover:hover){.inbox-cut .tc3>.th:hover{outline:2px solid var(--ac-2);outline-offset:1px}}
.inbox-cut .th-err{padding:6px 10px;color:var(--ink-3);text-align:center}
.inbox-cut .th-empty{color:var(--ink-4);display:grid;place-items:center;width:100%;height:100%}
.inbox-cut .tc3 .tc3-title{color:var(--ink)}
.inbox-cut .tc3.kept .tc3-title{color:var(--ok-ink)}
.inbox-cut .tc3 .ty-note{overflow-wrap:anywhere;margin-top:1px}
.inbox-cut .tc3>.btn{justify-self:start;margin-top:4px}

/* Loading skeleton matching cut grid shape */
.inbox-cut .cut-skel{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px 14px}
.inbox-cut .cut-skel i{display:block;aspect-ratio:16/10;border-radius:9px;background:var(--raise)}
@media (prefers-reduced-motion:no-preference){
  .inbox-cut .cut-skel i{animation:inbox-cut-pulse 1.4s ease-in-out infinite}
  @keyframes inbox-cut-pulse{0%,100%{opacity:1}50%{opacity:.55}}
}

/* Bottom side-by-side blocks: cleanbox + gonebox */
.inbox-cut .cutfoot{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:16px;align-items:start;margin-top:4px}
.inbox-cut .blk{padding:16px 18px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-card);min-width:0}
.inbox-cut .blk>header{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;margin-bottom:12px}
.inbox-cut .blk>header .ty-note{margin-top:3px}
.inbox-cut .blk>.lines{margin:0 -18px -16px}
.inbox-cut .blk[data-cleanbox].has-cf>.lines{margin-bottom:0}
.inbox-cut .lines li{display:flex;align-items:center;gap:12px;padding:12px 18px;border-top:1px solid var(--rule);min-width:0}
.inbox-cut .lines li>div{flex:1;min-width:0}
.inbox-cut .lines li .ty-note{margin-top:2px;overflow-wrap:anywhere}
.inbox-cut .lines li .blocked-reason{color:var(--warn-ink)}
.inbox-cut .lines li.is-blocked{background:var(--panel-2);opacity:.78}
.inbox-cut .lines li.row-empty{color:var(--ink-3);padding:16px 18px}
.inbox-cut .lines li.row-error{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:16px 18px;color:var(--warn-ink)}
.inbox-cut .lines li.row-error>div{flex:1;min-width:0}
.inbox-cut .lines li.row-error .btn{flex:none;color:var(--ink-2)}
.inbox-cut .lines li>.th{flex:0 0 72px;width:72px;height:46px;border-radius:7px;overflow:hidden;background:var(--raise);display:grid;place-items:center}
.inbox-cut .lines li>.th img{width:100%;height:100%;object-fit:cover;display:block}
.inbox-cut .lines li>.th .th-empty{color:var(--ink-3)}
.inbox-cut .lines li>.th .th-empty .ic{width:18px;height:18px}
.inbox-cut .lines li>.th .th-err{padding:2px 4px;line-height:1.2}
.inbox-cut .lines li>.btn{flex:none}
.inbox-cut .ck{display:grid;place-items:center;flex:0 0 40px;width:40px;height:40px;margin:-8px;cursor:pointer}
.inbox-cut .ck input{width:18px;height:18px;margin:0;accent-color:var(--ac-soft);cursor:pointer}
.inbox-cut .ck input:disabled{cursor:not-allowed}
.inbox-cut .cf{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:0 -18px -16px;padding:10px 12px 10px 18px;border-top:1px solid var(--rule)}
.inbox-cut .cf>p{flex:1 1 120px;min-width:0}
.inbox-cut .cf .btn{flex:none}

/* Empty/error card host */
.inbox-cut .cut-state{padding:12px 0}
.inbox-cut .cut-state .desk-state{margin:12px auto}

/* Sticky bottom dock */
.inbox-cut .dock{position:sticky;bottom:14px;z-index:5;display:flex;align-items:center;gap:8px;margin-top:6px;padding:10px 10px 10px 20px;border-radius:20px;background:var(--panel);box-shadow:var(--shadow-float),inset 0 0 0 1px var(--rule)}
.inbox-cut .dock>div{flex:1;min-width:0}
.inbox-cut .dock .ty-note{margin-top:1px;color:var(--ink-3)}
.inbox-cut .dock .acts{display:flex;align-items:center;gap:8px;flex:none}
.inbox-cut .dock .btn{min-height:42px;border-radius:10px;padding:9px 16px;white-space:nowrap}
.inbox-cut .dock .btn.pri{padding:9px 20px}

@media (min-width:1696px){
  .inbox-cut .tg3{grid-template-columns:repeat(5,minmax(0,1fr))}
  .inbox-cut .cut-skel{grid-template-columns:repeat(5,minmax(0,1fr))}
}
@media (max-width:760px){
  .inbox-cut{padding-bottom:16px}
  .inbox-cut .wf-head{margin-bottom:2px}
  .inbox-cut .wf-head.is-card h1{letter-spacing:-.02em}
  .inbox-cut .tg3{grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 10px}
  .inbox-cut .cut-skel{grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 10px}
  .inbox-cut .tc3{grid-template-rows:auto 1fr auto}
  .inbox-cut .cutfoot{grid-template-columns:minmax(0,1fr)}
  .inbox-cut .blk{padding:14px 14px 16px}
  .inbox-cut .blk>.lines{margin:0 -14px -16px}
  .inbox-cut .blk[data-cleanbox].has-cf>.lines{margin-bottom:0}
  .inbox-cut .lines li{padding:12px 14px;flex-wrap:wrap}
  .inbox-cut .lines li.row-error{padding:14px}
  .inbox-cut .lines li>.th{flex:0 0 64px;width:64px;height:42px}
  .inbox-cut .lines li>.btn{min-height:40px}
  .inbox-cut .cf{margin:0 -14px -16px;padding:10px 14px}
  .inbox-cut .cf>p{flex:1 1 100%}
  .inbox-cut .cf .btn{flex:1;min-height:40px}
  .inbox-cut .dock{flex-wrap:wrap;bottom:68px;gap:8px;padding:10px;border-radius:20px}
  .inbox-cut .dock>div{flex:1 1 100%;padding:0 4px}
  .inbox-cut .dock .acts{width:100%;display:flex;gap:8px}
  .inbox-cut .dock .btn{flex:1;padding:8px 10px;min-height:42px}
}
`;

let styleSheet = null;
let styleUsers = 0;

function acquireStyles() {
  if (!styleSheet) {
    styleSheet = new CSSStyleSheet();
    styleSheet.replaceSync(CSS);
  }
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

const ICONS = {
  file: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></svg>',
};

const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

const unwrap = res => (res && typeof res === 'object' && 'data' in res ? res.data : res);

function frameUrlFor(raw, width = 320) {
  if (!raw || typeof raw !== 'string') return '';
  const trimmed = raw.trim();
  if (!trimmed) return '';
  if (/^data:image\/(jpeg|png|webp);base64,/i.test(trimmed)) return trimmed;
  if (!/^\/(?!\/)/.test(trimmed)) return '';
  const url = new URL(trimmed, 'http://local.invalid');
  if (width) url.searchParams.set('w', String(width));
  return url.pathname + url.search;
}

function bytesText(bytes) {
  return formatBytes(Math.max(0, Number(bytes) || 0));
}

function spaceText(bytes) {
  const n = Math.max(0, Number(bytes) || 0);
  if (n >= 100_000_000) return `${(n / 1_000_000_000).toFixed(1)} GB`;
  return bytesText(n);
}

function clockTime() {
  const d = new Date();
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

function defaultStateBlock(state, opts = {}) {
  const title = opts.title || (state === 'empty' ? '没有建议删的' : state === 'offline' ? '制作台停了。填过的都还在，重新打开就接着用。' : '建议删的内容没读到，原来的文件没有动');
  const detail = opts.detail || '';
  const btn = state === 'empty' ? `<button type="button" class="btn sm" data-state-action="${esc(opts.action || 'hub')}">${esc(opts.label || '回整理台')}</button>`
    : state === 'denied' ? `<button type="button" class="btn sm" data-state-action="settings">${esc(opts.label || '设置与诊断')}</button>`
    : state === 'error' ? `<button type="button" class="btn sm" data-state-action="retry">${esc(opts.label || '再试一次')}</button>`
    : '';
  return `<div class="desk-state" data-design-state="${esc(state)}" role="${state === 'error' ? 'alert' : 'status'}">
    <strong class="ty-body">${esc(title)}</strong>
    ${detail ? `<p class="ty-note">${esc(detail)}</p>` : ''}
    ${opts.lastSuccess ? `<p class="ty-note">这是 ${esc(opts.lastSuccess)} 读到的</p>` : ''}
    ${btn}
  </div>`;
}

function thumbHtml(rawFrame, alt = '') {
  const src = frameUrlFor(rawFrame, 320);
  if (!src) {
    return '<span class="th-err ty-label">这张读不出来</span>';
  }
  return `<img src="${esc(src)}" alt="${esc(alt)}" loading="lazy" data-frame-img>`;
}

function cleanThumbHtml(group) {
  if (group.frame) {
    return thumbHtml(group.frame, '');
  }
  return `<span class="th-empty" aria-hidden="true">${ICONS.file}</span>`;
}

function normalizeCleanGroups(cleanBox) {
  const groups = Array.isArray(cleanBox?.groups) ? cleanBox.groups : [];
  const rows = [];
  for (const group of groups) {
    if (!group || typeof group !== 'object') continue;
    const rawItems = Array.isArray(group.items) ? group.items : [];
    const items = [];
    for (const item of rawItems) {
      if (!item || typeof item !== 'object') continue;
      const rawBytes = item.bytes ?? item.sizeBytes;
      const hasBytes = rawBytes !== undefined && rawBytes !== null && Number.isFinite(Number(rawBytes));
      const frame = typeof item.frame === 'string' ? item.frame.trim() : '';
      items.push({
        assetId: String(item.assetId || ''),
        title: String(item.title || item.assetId || ''),
        hasBytes,
        bytes: hasBytes ? Math.max(0, Number(rawBytes)) : 0,
        canClean: item.canClean !== false,
        blockedReason: item.blockedReason ? String(item.blockedReason).trim() : '',
        defaultChecked: item.canClean !== false && item.checked !== false,
        frame,
      });
    }
    const cleanableItems = items.filter(it => it.canClean);
    const blockedItems = items.filter(it => !it.canClean);
    const rawGroupBytes = group.bytes;
    const hasGroupBytes = rawGroupBytes !== undefined && rawGroupBytes !== null && Number.isFinite(Number(rawGroupBytes));
    const hasBytes = hasGroupBytes || items.some(it => it.hasBytes);
    const bytes = hasGroupBytes
      ? Math.max(0, Number(rawGroupBytes))
      : items.reduce((sum, it) => sum + it.bytes, 0);
    const rawCount = group.count;
    const count = Number.isInteger(rawCount) && rawCount >= 0 ? rawCount : items.length;
    const frame = items.find(it => it.frame)?.frame || '';
    const blockedReason = blockedItems.find(it => it.blockedReason)?.blockedReason
      || (group.blockedReason ? String(group.blockedReason).trim() : '');
    const allBlocked = items.length > 0 && cleanableItems.length === 0;
    const partiallyBlocked = cleanableItems.length > 0 && blockedItems.length > 0;
    rows.push({
      index: rows.length,
      key: String(group.key || ''),
      title: String(group.title || group.key || ''),
      note: String(group.note || '').trim(),
      count,
      hasBytes,
      bytes,
      frame,
      items,
      cleanableItems,
      blockedItems,
      cleanableCount: cleanableItems.length,
      blockedCount: blockedItems.length,
      allBlocked,
      partiallyBlocked,
      blockedReason,
    });
  }
  return rows;
}

function cleanGroupSubText(group) {
  if (group.note) return group.note;
  if (group.hasBytes) return `${group.count} 项，${bytesText(group.bytes)}`;
  return `${group.count} 项`;
}

function cutReasonClass(item) {
  const look = String(item?.look || '');
  if (look === 'soft' || look === 'dim') return look;
  const code = String(item?.reasonCode || '');
  if (code === 'blur') return 'soft';
  if (code === 'black' || code === 'dark') return 'dim';
  return '';
}

export function mount(ctx = {}) {
  const root = ctx.root;
  if (!root) throw new Error('inbox-cut requires root element');
  const releaseStyles = acquireStyles();
  ensureHeadStyles();
  const abort = new AbortController();
  const signal = ctx.signal ? AbortSignal.any([ctx.signal, abort.signal]) : abort.signal;
  const run = typeof ctx.run === 'function' ? ctx.run : null;
  const makeStateBlock = typeof ctx.stateBlock === 'function' ? ctx.stateBlock : defaultStateBlock;

  let desk = ctx.desk || null;
  let deskKey = desk ? `${desk.scanId || ''}:${desk.planId || ''}` : '';
  let viewState = desk ? 'ready' : 'loading';
  let errorInfo = null;
  let lastSuccessTime = desk ? clockTime() : '';
  let notice = null; // {text, warn}
  let busy = false;
  let modal = null;
  let lastTrashResult = null;
  let lastCutSnapshot = [];
  let disposed = false;

  // Preserve kept items in grid order after the server moves them out of desk.cutItems.
  const keptRecords = new Map();
  const originalOrder = [];
  // Track per-item user checkbox toggles so rereads keep selections intact.
  const cleanOverrides = new Map();

  function rememberItems(items) {
    if (!Array.isArray(items)) return;
    for (const item of items) {
      const id = String(item?.assetId || '');
      if (!id) continue;
      if (!originalOrder.includes(id)) originalOrder.push(id);
      if (item.kept) {
        keptRecords.set(id, {...item, kept: true});
      } else {
        keptRecords.delete(id);
      }
    }
  }

  function applyDesk(nextDesk, {resetKept = false} = {}) {
    if (!nextDesk || typeof nextDesk !== 'object') return;
    const nextKey = `${nextDesk.scanId || ''}:${nextDesk.planId || ''}`;
    if (resetKept || (deskKey && nextKey && nextKey !== deskKey)) {
      keptRecords.clear();
      originalOrder.length = 0;
      cleanOverrides.clear();
      lastTrashResult = null;
      lastCutSnapshot = [];
      notice = null;
    }
    desk = nextDesk;
    deskKey = nextKey;
    viewState = 'ready';
    errorInfo = null;
    lastSuccessTime = clockTime();
    rememberItems(desk.cutItems);
    if (desk.lanes?.cut !== 'done') {
      lastTrashResult = null;
      if (Array.isArray(desk.cutItems) && desk.cutItems.length) {
        lastCutSnapshot = desk.cutItems.slice();
      }
    }
  }

  if (desk) {
    rememberItems(desk.cutItems);
    if (Array.isArray(desk.cutItems)) lastCutSnapshot = desk.cutItems.slice();
  }

  const host = document.createElement('section');
  host.className = 'inbox-cut bp';
  host.dataset.panel = 'cut';
  host.dataset.of = 'cut';
  host.setAttribute('aria-label', '建议删');
  root.replaceChildren(host);

  function cutMode() {
    const mode = desk?.cutMode ?? ctx.cutMode;
    return mode === 'skip' ? 'skip' : 'trash';
  }

  function isDone() {
    return Boolean(desk?.lanes?.cut === 'done' || lastTrashResult);
  }

  function displayCutCards() {
    const serverItems = Array.isArray(desk?.cutItems) ? desk.cutItems : [];
    const byId = new Map();
    for (const item of serverItems) {
      const id = String(item?.assetId || '');
      if (!id) continue;
      byId.set(id, item);
    }
    if (isDone() && byId.size === 0 && keptRecords.size === 0 && lastCutSnapshot.length > 0) {
      for (const item of lastCutSnapshot) {
        const id = String(item?.assetId || '');
        if (id) byId.set(id, item);
      }
    }
    for (const [id, item] of keptRecords.entries()) {
      if (!byId.has(id)) byId.set(id, {...item, kept: true});
    }
    const ordered = [];
    for (const id of originalOrder) {
      if (byId.has(id)) {
        ordered.push(byId.get(id));
        byId.delete(id);
      }
    }
    for (const item of byId.values()) ordered.push(item);
    return ordered;
  }

  function isCleanItemChecked(item) {
    if (!item.canClean) return false;
    if (cleanOverrides.has(item.assetId)) return Boolean(cleanOverrides.get(item.assetId));
    return item.defaultChecked;
  }

  function getCleanGroups() {
    return normalizeCleanGroups(desk?.cleanBox);
  }

  function selectedCleanItems(groups) {
    const out = [];
    for (const g of groups) {
      for (const it of g.cleanableItems) {
        if (it.assetId && isCleanItemChecked(it)) out.push(it);
      }
    }
    return out;
  }

  function syncCleanIndeterminate(groups) {
    for (const g of groups) {
      const ck = host.querySelector(`[data-clean-group-ck="${g.index}"]`);
      if (!ck) continue;
      const cleanable = g.cleanableItems.filter(it => it.assetId);
      const checkedCount = cleanable.filter(isCleanItemChecked).length;
      ck.checked = cleanable.length > 0 && checkedCount === cleanable.length;
      ck.indeterminate = checkedCount > 0 && checkedCount < cleanable.length;
    }
  }

  function syncCleanFooter() {
    const groups = getCleanGroups();
    syncCleanIndeterminate(groups);
    const selected = selectedCleanItems(groups);
    const totalBytes = selected.reduce((sum, it) => sum + it.bytes, 0);
    const countEl = host.querySelector('[data-trashn]');
    const sizeEl = host.querySelector('[data-trashmb]');
    const evictBtn = host.querySelector('[data-cleango]');
    const allBtn = host.querySelector('[data-cleanall]');
    const cleanableCount = groups.reduce((sum, g) => sum + g.cleanableItems.filter(it => it.assetId).length, 0);
    if (countEl) countEl.textContent = String(selected.length);
    if (sizeEl) sizeEl.textContent = bytesText(totalBytes);
    if (evictBtn) evictBtn.disabled = busy || viewState === 'loading' || viewState === 'offline' || selected.length === 0;
    if (allBtn) allBtn.disabled = busy || viewState === 'loading' || viewState === 'offline' || cleanableCount === 0;
  }

  function wireBrokenImages(scope) {
    scope.querySelectorAll('img[data-frame-img]').forEach(img => {
      const handleError = () => {
        const err = document.createElement('span');
        err.className = 'th-err ty-label';
        err.textContent = '这张读不出来';
        const wrap = img.closest('.th');
        if (wrap) wrap.classList.add('is-broken');
        img.replaceWith(err);
      };
      img.addEventListener('error', handleError, {once: true, signal});
      if (img.complete && img.naturalWidth === 0) handleError();
    });
  }

  function renderBanner() {
    const parts = [];
    if (viewState === 'offline') {
      parts.push(`<div class="cut-banner is-offline" role="alert"><div>
        <strong class="ty-row-title">制作台停了。填过的都还在，重新打开就接着用。</strong>
        <span class="ty-note">当前按钮暂不可点，重新连上后自动恢复</span>
      </div></div>`);
    } else if (viewState === 'error' && desk) {
      parts.push(`<div class="cut-banner is-warn" role="alert"><div>
        <strong class="ty-row-title">${esc(errorInfo?.title || '没读到最新结果，原来的文件没有动')}</strong>
        <span class="ty-note">${lastSuccessTime ? `这是 ${esc(lastSuccessTime)} 读到的` : '可以先看上一次的内容'}</span>
      </div><div class="acts"><button type="button" class="btn sm" data-state-action="retry">再试一次</button></div></div>`);
    }
    const unreadable = Number(desk?.counts?.unreadable || 0);
    if (unreadable > 0) {
      const total = Number(desk?.counts?.total || 0);
      const rest = Math.max(0, total - unreadable);
      parts.push(`<div class="cut-banner is-warn" role="status"><div>
        <strong class="ty-row-title">这张卡有 ${unreadable} 个文件读不出来</strong>
        <span class="ty-note">别的 ${rest} 个照常整理，原件没有动</span>
      </div><div class="acts">
        <button type="button" class="btn sm" data-state-action="retry">再试一次</button>
        <button type="button" class="btn sm" data-copy-report>复制报告</button>
      </div></div>`);
    }
    if (notice?.text) {
      parts.push(`<div class="cut-banner${notice.warn ? ' is-warn' : ''}" data-notice role="status">
        <div><span class="ty-body">${esc(notice.text)}</span></div>
      </div>`);
    }
    return parts.join('');
  }

  function render() {
    if (disposed) return;
    const mode = cutMode();
    const isSkip = mode === 'skip';
    const disabled = busy || viewState === 'loading' || viewState === 'offline';
    const counts = desk?.counts || {};
    const askCount = Number(counts.ask || 0);
    const putCount = Number(counts.put || 0);
    const cutCount = Number(counts.cut ?? (Array.isArray(desk?.cutItems) ? desk.cutItems.filter(it => !it.kept).length : 0));
    const totalCount = Number(counts.total || 0);
    const cutBytes = Number(counts.cutBytes ?? (Array.isArray(desk?.cutItems) ? desk.cutItems.filter(it => !it.kept).reduce((s, it) => s + (Number(it.bytes) || 0), 0) : 0));
    const done = isDone();

    const headTitle = !desk
      ? (isSkip ? '不拷的' : '建议删')
      : cutCount === 0
        ? (isSkip ? '没有建议不拷进来的' : '没有建议删的')
        : isSkip
          ? `${cutCount} 个建议不拷进来，能省 ${spaceText(cutBytes)}`
          : `${cutCount} 个建议删`;
    const askTabLabel = desk ? `说几句 ${askCount}` : '说几句';
    const putTabLabel = desk ? `入库 ${putCount}` : '入库';
    const cutTabLabel = desk
      ? (isSkip ? `不拷的 ${cutCount}` : `建议删 ${cutCount}`)
      : (isSkip ? '不拷的' : '建议删');

    const topBar = `<header class="wf-head${isSkip && cutCount > 0 ? ' is-card' : ''}" data-design-id="inbox-title-cut" data-design-component="screen-head">
      <div>
        <small class="wf-crumb ty-note"><button class="ty-note" type="button" data-hub>整理台</button></small>
        <h1 class="ty-page-title">${esc(headTitle)}</h1>
      </div>
      <div class="wf-acts"><div class="wf-seg3 lsw" role="group" aria-label="换一条">
        <button class="ty-body" type="button" aria-pressed="false" data-lane="ask">${esc(askTabLabel)}</button>
        <button class="ty-body" type="button" aria-pressed="false" data-lane="put">${esc(putTabLabel)}</button>
        <button class="ty-body" type="button" aria-pressed="true" data-lane="cut">${esc(cutTabLabel)}</button>
      </div></div>
    </header>`;

    let mainBody = '';
    let dockHtml = '';

    if (viewState === 'loading' && !desk) {
      mainBody = `<div class="cut-skel" data-design-state="loading" aria-label="读取中">
        <i></i><i></i><i></i><i></i>
      </div>`;
      dockHtml = `<footer class="dock" data-design-id="inbox-bar-cut" data-todo>
        <div><p class="ty-body">正在读取建议删的素材</p><p class="ty-note">${isSkip ? '卡上的原件不动' : '移到最近删除，30 天内能找回'}</p></div>
        <div class="acts"><button type="button" class="btn pri" disabled>${isSkip ? '不要这些' : '删掉'}</button></div>
      </footer>`;
    } else if ((viewState === 'error' || viewState === 'denied') && !desk) {
      const stateOpts = viewState === 'denied'
        ? {title: errorInfo?.title || '这个文件夹不让读', detail: errorInfo?.detail || '允许访问后再回来整理，原件没有动', label: '设置与诊断'}
        : {title: errorInfo?.title || '建议删的内容没读到，原来的文件没有动', detail: errorInfo?.detail || '', label: '再试一次'};
      mainBody = `<div class="cut-state">${makeStateBlock(viewState, {screen: 'inbox', ...stateOpts})}</div>`;
    } else if (viewState === 'offline' && !desk) {
      mainBody = `<div class="cut-state">${makeStateBlock('offline', {screen: 'inbox'})}</div>`;
    } else {
      const cards = displayCutCards();
      let gridHtml = '';
      if (!cards.length && !done) {
        gridHtml = `<div class="cut-state" data-design-id="inbox-cut" data-design-component="scenegroup">${makeStateBlock('empty', {
          screen: 'inbox',
          title: '没有建议删的',
          detail: `${totalCount} 个都能用`,
          action: 'hub',
          label: '回整理台',
        })}</div>`;
      } else {
        gridHtml = `<ul class="tg3" data-design-id="inbox-cut" data-design-component="scenegroup">${cards.map(item => {
          const aid = String(item.assetId || '');
          const kept = Boolean(item.kept);
          const look = cutReasonClass(item);
          const title = kept ? '留下了，跟着入库' : String(item.reasonLabel || '建议删');
          const detail = String(item.detail || item.title || '');
          const btnLabel = kept ? '还是删' : '留下';
          const shortTarget = detail.split('，')[0] || title;
          return `<li class="tc3${kept ? ' kept' : ''}" data-asset-id="${esc(aid)}">
            <button class="th${look ? ` ${look}` : ''}" type="button" data-peek="${esc(aid)}" aria-label="放大看：${esc(shortTarget)}">
              ${thumbHtml(item.frame, '')}
            </button>
            <div>
              <p class="ty-row-title tc3-title">${esc(title)}</p>
              <p class="ty-note">${esc(detail)}</p>
            </div>
            <button class="btn ty-note sm" type="button" data-keepcut="${esc(aid)}"${disabled || done ? ' disabled' : ''} aria-label="${esc(btnLabel)}：${esc(shortTarget)}">${esc(btnLabel)}</button>
          </li>`;
        }).join('')}</ul>`;
      }

      const cleanBox = desk?.cleanBox || {totalCount: 0, totalBytes: 0, groups: []};
      const cleanError = cleanBox.error ? String(cleanBox.error).trim() : '';
      const cleanGroups = cleanError ? [] : getCleanGroups();
      const selectedItems = selectedCleanItems(cleanGroups);
      const selectedBytes = selectedItems.reduce((s, it) => s + it.bytes, 0);
      const cleanableCount = cleanGroups.reduce((s, g) => s + g.cleanableItems.filter(it => it.assetId).length, 0);
      const cleanTotal = Number(cleanBox.totalCount ?? cleanGroups.reduce((s, g) => s + g.count, 0));
      const cleanBytes = Number(cleanBox.totalBytes ?? cleanGroups.reduce((s, g) => s + g.bytes, 0));
      const cleanHeading = cleanError
        ? '库里多余的没读到'
        : cleanTotal > 0 ? `库里还有 ${cleanTotal} 个多余的，${bytesText(cleanBytes)}` : '库里没有多余的';
      const cleanListHtml = cleanError
        ? `<li class="row-error" role="alert">
            <div><p class="ty-body">${esc(cleanError)}</p></div>
            <button type="button" class="btn sm" data-state-action="retry"${disabled ? ' disabled' : ''}>再试一次</button>
          </li>`
        : cleanGroups.length ? cleanGroups.map(group => {
            const cleanable = group.cleanableItems.filter(it => it.assetId);
            const checkedCount = cleanable.filter(isCleanItemChecked).length;
            const checked = cleanable.length > 0 && checkedCount === cleanable.length;
            const sub = cleanGroupSubText(group);
            const blockedLine = group.partiallyBlocked
              ? `<p class="ty-note blocked-reason">${esc(`其中 ${group.blockedCount} 个作品在用，先留着`)}</p>`
              : (group.allBlocked && group.blockedReason
                ? `<p class="ty-note blocked-reason">${esc(group.blockedReason)}</p>`
                : '');
            const ckDisabled = group.allBlocked || cleanable.length === 0 || disabled;
            return `<li class="${group.allBlocked ? 'is-blocked' : ''}" data-clean-group="${esc(group.key)}" data-clean-idx="${group.index}">
              <span class="th">${cleanThumbHtml(group)}</span>
              <div>
                <p class="ty-row-title">${esc(group.title)}</p>
                <p class="ty-note">${esc(sub)}</p>
                ${blockedLine}
              </div>
              <label class="ck">
                <input type="checkbox" data-clean-group-ck="${group.index}"${checked ? ' checked' : ''}${ckDisabled ? ' disabled' : ''} aria-label="选中：${esc(group.title)}">
              </label>
            </li>`;
          }).join('')
        : '<li class="row-empty ty-note">现在没有查出多余的文件</li>';

      const cleanFooterHtml = cleanError ? '' : `<footer class="cf">
          <p class="ty-body">选了 <span data-trashn>${selectedItems.length}</span> 个，<span data-trashmb>${esc(bytesText(selectedBytes))}</span></p>
          <button type="button" class="btn sm" data-cleanall${disabled || cleanableCount === 0 ? ' disabled' : ''}>全选</button>
          <button type="button" class="btn sm" data-cleango${disabled || selectedItems.length === 0 ? ' disabled' : ''}>移到废纸篓</button>
        </footer>`;

      const cleanHtml = `<section class="blk${cleanError ? '' : ' has-cf'}" data-cleanbox data-design-id="inbox-clean" data-design-component="row">
        <header>
          <div>
            <h2 class="sec-title ty-section-title">${esc(cleanHeading)}</h2>
            <p class="ty-note">只列机器能证明的：完全相同、太短、有高清原件</p>
          </div>
        </header>
        <ul class="lines">
          ${cleanListHtml}
        </ul>
        ${cleanFooterHtml}
      </section>`;

      const goneError = desk?.goneError ? String(desk.goneError).trim() : '';
      const goneItems = goneError ? [] : (Array.isArray(desk?.goneItems) ? desk.goneItems : []);
      const goneListHtml = goneError
        ? `<li class="row-error" role="alert">
            <div><p class="ty-body">${esc(goneError)}</p></div>
            <button type="button" class="btn sm" data-state-action="retry"${disabled ? ' disabled' : ''}>再试一次</button>
          </li>`
        : goneItems.length ? goneItems.map(item => {
            const rid = String(item.receiptId || '');
            const canRestore = item.restorable !== false && Boolean(rid);
            return `<li data-gone-item="${esc(rid)}">
              <span class="th">${thumbHtml(item.frame, '')}</span>
              <div>
                <p class="ty-row-title">${esc(item.title || item.assetId || '已移走素材')}</p>
                <p class="ty-note">${esc(item.note || '最近移走的')}</p>
              </div>
              <button type="button" class="btn sm" data-restore="${esc(rid)}"${disabled || !canRestore ? ' disabled' : ''}>放回来</button>
            </li>`;
          }).join('')
        : '<li class="row-empty ty-note">最近 30 天没有移走的</li>';
      const goneHtml = `<section class="blk" data-gonebox data-design-id="inbox-gone" data-design-component="row">
        <header>
          <div>
            <h2 class="sec-title ty-section-title">最近移走的</h2>
            <p class="ty-note">30 天内都能放回原来的位置</p>
          </div>
        </header>
        <ul class="lines">
          ${goneListHtml}
        </ul>
      </section>`;

      mainBody = `${gridHtml}<div class="cutfoot">${cleanHtml}${goneHtml}</div>`;

      if (done) {
        const doneMode = lastTrashResult?.cutMode ?? desk?.doneSummary?.cutMode ?? mode;
        const doneSkip = doneMode === 'skip';
        const doneCount = Number(lastTrashResult?.trashedCount ?? desk?.doneSummary?.gone?.count ?? counts.gone ?? 0);
        const doneBytes = Number(lastTrashResult?.freedBytes ?? desk?.doneSummary?.freedBytes ?? cutBytes);
        dockHtml = `<footer class="dock" data-design-id="inbox-bar-cut-done" data-done>
          <div>
            <p class="ty-row-title">${esc(doneSkip ? `${doneCount} 个没拷进来，省了 ${spaceText(doneBytes)}` : `${doneCount} 个删掉了，腾出 ${spaceText(doneBytes)}`)}</p>
            <p class="ty-note">${esc(doneSkip ? '卡上的原件不动，以后想要再从卡上拷' : '在最近删除里，30 天内能找回')}</p>
          </div>
          <div class="acts">
            <button type="button" class="btn" data-delundo${disabled ? ' disabled' : ''}>撤回</button>
            <button type="button" class="btn pri" data-hub>回整理台</button>
          </div>
        </footer>`;
      } else {
        const dockTitle = cutCount === 0
          ? (isSkip ? '没有建议不拷进来的' : '没有建议删的')
          : (isSkip ? `这 ${cutCount} 个不拷进来，能省 ${spaceText(cutBytes)}` : `删掉这 ${cutCount} 个，能腾出 ${spaceText(cutBytes)}`);
        dockHtml = `<footer class="dock" data-design-id="inbox-bar-cut" data-todo>
          <div>
            <p class="ty-row-title">${esc(dockTitle)}</p>
            <p class="ty-note">${esc(isSkip ? '卡上的原件不动' : '移到最近删除，30 天内能找回')}</p>
          </div>
          <div class="acts">
            <button type="button" class="btn pri" data-delgo${disabled || cutCount === 0 ? ' disabled' : ''}>${esc(isSkip ? `不要这 ${cutCount} 个` : `删掉这 ${cutCount} 个`)}</button>
          </div>
        </footer>`;
      }
    }

    host.innerHTML = `${topBar}${renderBanner()}${mainBody}${dockHtml}`;
    if (desk && !desk?.cleanBox?.error) syncCleanIndeterminate(getCleanGroups());
    wireBrokenImages(host);
  }

  function toClipItem(cutItem) {
    const kept = Boolean(cutItem?.kept);
    const title = kept ? '留下了，跟着入库' : String(cutItem?.reasonLabel || '建议删');
    const detail = String(cutItem?.detail || cutItem?.title || '');
    return {
      assetId: String(cutItem?.assetId || ''),
      version: 1,
      title: detail.split('，')[0] || title,
      fileName: cutItem?.fileName || '',
      facts: kept ? `已留下，跟着入库。${detail}` : `${title}。${detail}`,
      frame: cutItem?.frame || '',
      clipUrl: cutItem?.clipUrl || '',
      kind: cutItem?.kind || (/\.(jpe?g|png|heic|webp)$/i.test(String(cutItem?.fileName || '')) ? 'photo' : undefined),
      durationMs: cutItem?.durationMs ?? null,
      tags: Array.isArray(cutItem?.tags) ? cutItem.tags : [],
    };
  }

  function openPreview(assetId, trigger) {
    const cards = displayCutCards();
    const index = cards.findIndex(it => String(it.assetId) === String(assetId));
    if (index < 0) return;
    const raw = cards[index];
    const items = cards.map(toClipItem);
    const done = isDone();
    if (modal) {
      modal.dispose();
      modal = null;
    }
    modal = openClipView({
      mode: 'peek',
      item: items[index],
      items,
      index,
      returnFocusTo: trigger,
      ariaLabel: '放大看建议删的素材',
      footer: done ? undefined : {
        primaryLabel: raw.kept ? '还是删' : '留下',
        primaryDisabled: busy || viewState === 'offline',
        note: cur => {
          const matched = displayCutCards().find(c => String(c.assetId) === String(cur?.assetId));
          return matched?.kept ? '现在跟着入库，点一下改回建议删' : '点「留下」就救回来，跟着入库';
        },
        onPrimary: async (cur, _seg, api) => {
          const matched = displayCutCards().find(c => String(c.assetId) === String(cur?.assetId));
          if (!matched) return;
          const ok = await toggleKeep(matched.assetId, !matched.kept);
          if (ok) api.close();
        },
      },
      onClose() {
        modal = null;
      },
    });
  }

  async function refresh() {
    if (!run || disposed) return null;
    const refArgs = {};
    if (desk?.scanId || ctx.scanId) refArgs.scanId = desk?.scanId || ctx.scanId;
    if (desk?.planId || ctx.planId) refArgs.planId = desk?.planId || ctx.planId;
    if (!refArgs.scanId && !refArgs.planId && ctx.jobId) refArgs.jobId = ctx.jobId;
    if (!refArgs.scanId && !refArgs.planId && !refArgs.jobId) return desk;

    viewState = 'loading';
    notice = null;
    render();
    try {
      const next = unwrap(await run('footage.desk', refArgs, {signal}));
      if (signal.aborted || disposed) return null;
      applyDesk(next);
      ctx.onDesk?.(desk);
      render();
      return desk;
    } catch (error) {
      if (signal.aborted || disposed) return null;
      handleError(error, {isLoad: true});
      render();
      return null;
    }
  }

  function handleError(error, {isLoad = false} = {}) {
    if (error?.state === 'cancelled' || error?.code === 'cancelled') return;
    if (error?.state === 'offline') {
      viewState = 'offline';
      errorInfo = {title: '制作台停了。填过的都还在，重新打开就接着用。'};
      return;
    }
    if (error?.state === 'denied') {
      if (isLoad || !desk) {
        viewState = 'denied';
        errorInfo = {title: '这个文件夹不让读', detail: '允许访问后再回来整理，原件没有动'};
      } else {
        notice = {text: '没有权限做这一步，原件没有动', warn: true};
      }
      return;
    }
    if (error?.state === 'conflict' || error?.status === 409) {
      notice = {text: '内容有变化，已刷新到最新状态', warn: true};
      if (!isLoad && run && (desk?.scanId || desk?.planId)) {
        void refresh();
      }
      return;
    }
    if (isLoad || !desk) {
      viewState = 'error';
      errorInfo = {title: '建议删的内容没读到，原来的文件没有动', detail: ''};
    } else {
      notice = {text: error?.message || '这次没办成，原来的文件没有动', warn: true};
    }
  }

  async function toggleKeep(assetId, nextKept) {
    if (!run || busy || !desk || isDone()) return false;
    const id = String(assetId);
    const cards = displayCutCards();
    const target = cards.find(it => String(it.assetId) === id);
    let ok = false;
    busy = true;
    notice = null;
    render();
    try {
      const payload = {
        scanId: desk.scanId,
        planId: desk.planId,
        assetId: id,
        kept: Boolean(nextKept),
        expectedRevision: desk.revision,
      };
      const res = unwrap(await run('footage.desk.keep', payload, {signal}));
      if (signal.aborted || disposed) return false;
      if (nextKept && target) {
        keptRecords.set(id, {...target, kept: true});
      } else if (!nextKept) {
        keptRecords.delete(id);
      }
      if (res && typeof res === 'object' && ('counts' in res || 'cutItems' in res)) {
        applyDesk({...desk, ...res});
      }
      ctx.onDesk?.(desk);
      ok = true;
    } catch (error) {
      if (signal.aborted || disposed) return false;
      handleError(error);
    } finally {
      busy = false;
      if (!disposed) render();
    }
    return ok;
  }

  async function runTrash() {
    if (!run || busy || !desk) return;
    const currentCut = Number(desk.counts?.cut ?? 0);
    if (currentCut === 0) return;
    lastCutSnapshot = displayCutCards();
    busy = true;
    notice = null;
    render();
    try {
      const res = unwrap(await run('footage.desk.trash', {
        scanId: desk.scanId,
        planId: desk.planId,
        action: 'trash',
        expectedRevision: desk.revision,
      }, {signal}));
      if (signal.aborted || disposed) return;
      lastTrashResult = {
        receiptId: res?.receiptId ?? null,
        trashedCount: Number(res?.trashedCount ?? currentCut),
        freedBytes: Number(res?.freedBytes ?? desk.counts?.cutBytes ?? 0),
        cutMode: res?.cutMode ?? cutMode(),
      };
      if (res?.desk) {
        applyDesk(res.desk);
      } else {
        applyDesk({...desk, lanes: {...(desk.lanes || {}), cut: 'done'}});
      }
      ctx.onDesk?.(desk);
    } catch (error) {
      if (signal.aborted || disposed) return;
      handleError(error);
    } finally {
      busy = false;
      if (!disposed) render();
    }
  }

  async function undoTrash() {
    if (!run || busy || !desk) return;
    busy = true;
    notice = null;
    render();
    try {
      const payload = {
        scanId: desk.scanId,
        planId: desk.planId,
        action: 'undo',
        expectedRevision: desk.revision,
      };
      if (lastTrashResult?.receiptId) payload.receiptId = lastTrashResult.receiptId;
      const res = unwrap(await run('footage.desk.trash', payload, {signal}));
      if (signal.aborted || disposed) return;
      lastTrashResult = null;
      if (res?.desk) {
        applyDesk(res.desk);
      } else {
        applyDesk({...desk, lanes: {...(desk.lanes || {}), cut: 'todo'}});
      }
      ctx.onDesk?.(desk);
    } catch (error) {
      if (signal.aborted || disposed) return;
      handleError(error);
    } finally {
      busy = false;
      if (!disposed) render();
    }
  }

  async function evictSelected() {
    if (!run || busy || !desk) return;
    const selected = selectedCleanItems(getCleanGroups());
    if (!selected.length) return;
    busy = true;
    notice = null;
    render();
    try {
      const assetIds = selected.map(r => r.assetId);
      const res = unwrap(await run('footage.clean.evict', {assetIds}, {signal}));
      if (signal.aborted || disposed) return;
      const evictedIds = new Set(assetIds);
      const blocked = Array.isArray(res?.blocked) ? res.blocked : [];
      for (const b of blocked) {
        if (b?.assetId) evictedIds.delete(String(b.assetId));
      }
      for (const id of evictedIds) cleanOverrides.delete(id);
      if (blocked.length) {
        const firstReason = blocked[0]?.blockedReason || '部分文件现在不能移走';
        notice = {text: `还有 ${blocked.length} 个没移走：${firstReason}`, warn: true};
      } else {
        notice = {text: `已把 ${evictedIds.size} 个移到最近删除，30 天内能找回`, warn: false};
      }
      if (desk?.scanId || desk?.planId) {
        const next = unwrap(await run('footage.desk', {scanId: desk.scanId, planId: desk.planId}, {signal}));
        if (!signal.aborted && !disposed && next) {
          applyDesk(next);
          ctx.onDesk?.(desk);
        }
      }
    } catch (error) {
      if (signal.aborted || disposed) return;
      handleError(error);
    } finally {
      busy = false;
      if (!disposed) render();
    }
  }

  async function restoreItem(receiptId) {
    if (!run || busy || !receiptId) return;
    busy = true;
    notice = null;
    render();
    try {
      await run('footage.trash.restore', {receiptId: String(receiptId)}, {signal});
      if (signal.aborted || disposed) return;
      notice = {text: '已放回原来的位置', warn: false};
      if (desk?.scanId || desk?.planId) {
        const next = unwrap(await run('footage.desk', {scanId: desk.scanId, planId: desk.planId}, {signal}));
        if (!signal.aborted && !disposed && next) {
          lastTrashResult = null;
          applyDesk(next);
          ctx.onDesk?.(desk);
        }
      }
    } catch (error) {
      if (signal.aborted || disposed) return;
      handleError(error);
    } finally {
      busy = false;
      if (!disposed) render();
    }
  }

  async function copyReport() {
    const summary = {
      screen: 'inbox-cut',
      scanId: desk?.scanId || null,
      unreadable: Number(desk?.counts?.unreadable || 0),
      total: Number(desk?.counts?.total || 0),
      time: clockTime(),
    };
    const text = JSON.stringify(summary);
    try {
      await navigator.clipboard.writeText(text);
      notice = {text: '已复制报告', warn: false};
    } catch {
      notice = {text: '没法复制，可以截图反馈', warn: true};
    }
    render();
  }

  host.addEventListener('change', event => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement)) return;
    if ('cleanGroupCk' in target.dataset) {
      const idx = Number(target.dataset.cleanGroupCk);
      const group = getCleanGroups()[idx];
      if (group && !group.allBlocked && !target.disabled) {
        for (const it of group.cleanableItems) {
          if (it.assetId) cleanOverrides.set(it.assetId, target.checked);
        }
        target.indeterminate = false;
        if (notice) {
          notice = null;
          host.querySelector('.cut-banner[data-notice]')?.remove();
        }
        syncCleanFooter();
      }
    }
  }, {signal});

  host.addEventListener('click', event => {
    const target = event.target instanceof HTMLElement ? event.target.closest('button') : null;
    if (!target || target.disabled) return;
    const d = target.dataset;
    if ('hub' in d) {
      if (notice) {
        notice = null;
        host.querySelector('.cut-banner[data-notice]')?.remove();
      }
      const allDone = desk?.lanes?.ask === 'done' && desk?.lanes?.put === 'done' && desk?.lanes?.cut === 'done';
      ctx.onHub?.(allDone && lastTrashResult ? {fresh: true} : undefined);
      return;
    }
    if ('lane' in d) {
      if (d.lane !== 'cut') {
        if (notice) {
          notice = null;
          host.querySelector('.cut-banner[data-notice]')?.remove();
        }
        ctx.onLane?.(d.lane);
      }
      return;
    }
    if ('peek' in d) {
      openPreview(d.peek, target);
      return;
    }
    if ('keepcut' in d) {
      const card = displayCutCards().find(it => String(it.assetId) === String(d.keepcut));
      if (card) void toggleKeep(card.assetId, !card.kept);
      return;
    }
    if ('delgo' in d) {
      void runTrash();
      return;
    }
    if ('delundo' in d) {
      void undoTrash();
      return;
    }
    if ('cleanall' in d) {
      notice = null;
      const cleanable = getCleanGroups().flatMap(g => g.cleanableItems).filter(it => it.assetId);
      const allChecked = cleanable.length > 0 && cleanable.every(isCleanItemChecked);
      for (const it of cleanable) cleanOverrides.set(it.assetId, !allChecked);
      render();
      return;
    }
    if ('cleango' in d) {
      void evictSelected();
      return;
    }
    if ('restore' in d) {
      void restoreItem(d.restore);
      return;
    }
    if ('copyReport' in d) {
      void copyReport();
      return;
    }
    if ('stateAction' in d) {
      const act = d.stateAction;
      if (act === 'retry') void refresh();
      else if (act === 'hub') ctx.onHub?.();
      else if (act === 'settings') ctx.go?.('settings');
    }
  }, {signal});

  render();
  if (ctx.focus === 'clean') {
    queueMicrotask(() => host.querySelector('[data-cleanbox]')?.scrollIntoView?.({block: 'center'}));
  } else if (ctx.focus === 'gone') {
    queueMicrotask(() => host.querySelector('[data-gonebox]')?.scrollIntoView?.({block: 'center'}));
  }

  if (!desk && run && (ctx.scanId || ctx.planId || ctx.jobId)) {
    void refresh();
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    abort.abort();
    if (modal) {
      modal.dispose();
      modal = null;
    }
    releaseStyles();
    host.remove();
  }

  ctx.onDispose?.(dispose);

  return {
    el: host,
    update(nextDesk, opts) {
      applyDesk(nextDesk, opts);
      render();
    },
    setState(nextState, info = null) {
      viewState = nextState;
      errorInfo = info;
      render();
    },
    refresh,
    dispose,
  };
}

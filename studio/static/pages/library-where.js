import {formatTime, request} from '/components.js';
import {formatBytes} from '/ui/bytes.js';
import {esc} from '/review-view.js';

const CSS = `
.lwh-row{display:grid;grid-template-columns:56px minmax(0,1fr);gap:8px 12px;align-items:baseline;padding-bottom:9px;color:var(--ink);overflow-wrap:anywhere}
.lwh-label{color:var(--ink-3);white-space:nowrap}
.lwh-body{min-width:0;display:grid;gap:4px}
.lwh-line{display:flex;align-items:center;flex-wrap:wrap;gap:6px 8px}
.lwh-title{color:var(--ink)}
.lwh-title.is-warn{color:var(--warn)}
.lwh-note{color:var(--ink-3)}
.lwh-note.is-warn{color:var(--warn)}
.lwh-tag{display:inline-flex;align-items:center;padding:2px 8px;border-radius:var(--r-pill);background:var(--raise);color:var(--ink-2);white-space:nowrap}
.lwh-tag.is-ok{background:var(--ok-bg);color:var(--ok)}
.lwh-tag.is-warn{background:var(--warn-bg);color:var(--warn)}
.lwh-act{border:0;background:none;padding:2px 4px;color:var(--ac-soft);cursor:pointer;font-weight:500}
.lwh-off{color:var(--warn);background:var(--warn-bg);padding:4px 8px;border-radius:var(--r-md)}
.lwh-skel{display:inline-flex;gap:6px;align-items:center}
.lwh-skel i{display:inline-block;width:64px;height:18px;border-radius:var(--r-pill);background:var(--raise)}
@media (hover:hover){
  .lwh-act:hover{color:var(--ac-hover);text-decoration:underline}
}
@media (max-width:680px){
  .lwh-row{grid-template-columns:48px minmax(0,1fr);gap:6px 10px}
}
`;

const styles = new CSSStyleSheet();
styles.replaceSync(CSS);

function nowClock() {
  return formatTime(Date.now(), {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
}

function summarizeWhere(data) {
  if (!data) return '';
  const pc = data.pc?.present ? '电脑有' : '电脑没有';
  const disk = data.disk?.present
    ? (data.disk.online ? '外接盘有' : '外接盘有，没插')
    : '外接盘还没存';
  return `${pc}，${disk}`;
}

export function mount(ctx) {
  const {root, signal} = ctx;
  if (!document.adoptedStyleSheets.includes(styles)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, styles];
  }

  // Capture library host before clipview moves the slot node into its dialog.
  const libraryHost = root.closest('.lib10')?.parentElement || ctx.libraryRoot || null;
  const cache = new Map();
  let activeAssetId = null;
  let pending = null;
  let slowTimer = null;
  let disposed = false;

  function clearSlow() {
    if (slowTimer) {
      clearTimeout(slowTimer);
      slowTimer = null;
    }
  }

  function renderLoading() {
    root.innerHTML = `<div class="lwh-row" data-lwh-state="loading">
      <small class="ty-note lwh-label">在哪</small>
      <div class="lwh-body">
        <div class="lwh-line">
          <span class="lwh-skel" aria-hidden="true"><i></i><i></i></span>
          <b class="ty-row-title lwh-title">正在看外接盘里有没有</b>
        </div>
        <small class="ty-note lwh-note">电脑上的先能用</small>
      </div>
    </div>`;
  }

  function renderData(data) {
    const diskLabel = data.disk?.label ? `「${data.disk.label}」` : '';
    const status = data.status;

const SWAPPED_VOLUME_TEXT = '插着的是另一块同名的盘，不是登记的那块。插回原来那块，或者把这块另外添加进来';

    if (status === 'volume_changed') {
      root.innerHTML = `<div class="lwh-row" data-lwh-state="volume_changed">
        <small class="ty-note lwh-label">在哪</small>
        <div class="lwh-body">
          <div class="lwh-line">
            <b class="ty-row-title lwh-title is-warn">外接盘换了</b>
            <button type="button" class="lwh-act ty-note" data-lwh-retry>再试一次</button>
          </div>
          <small class="ty-note lwh-note">${SWAPPED_VOLUME_TEXT}。电脑上的照样能用</small>
        </div>
      </div>`;
      return;
    }

    if (status === 'pc_only') {
      const ac = data.autoCopy;
      const diskLabel = String(ac?.label || data.disk?.label || '').trim();
      const registered = Boolean(data.disk?.registered) && ac?.state !== 'no_disk';
      let hintText = '';
      if (!registered) {
        hintText = '还没登记外接盘，可以在设置里添一个';
      } else if (ac?.state === 'no_space' && diskLabel) {
        const shortTxt = Number(ac.shortBytes) > 0 ? formatBytes(ac.shortBytes) : '';
        hintText = shortTxt ? `「${diskLabel}」放不下了，还差 ${shortTxt}` : `「${diskLabel}」放不下了`;
      } else if (ac?.state === 'copying') {
        hintText = '正在存第二份';
      } else if (ac && diskLabel) {
        hintText = `插上外接盘「${diskLabel}」就自动存，逐个比对`;
      }
      const hint = hintText
        ? `<small class="ty-note lwh-note">${esc(hintText)}</small>`
        : '';
      root.innerHTML = `<div class="lwh-row" data-lwh-state="empty">
        <small class="ty-note lwh-label">在哪</small>
        <div class="lwh-body">
          <b class="ty-row-title lwh-title">只在电脑上，还没存第二份</b>
          ${hint}
        </div>
      </div>`;
      return;
    }

    if (status === 'disk_only_offline') {
      root.innerHTML = `<div class="lwh-row" data-lwh-state="denied">
        <small class="ty-note lwh-label">在哪</small>
        <div class="lwh-body">
          <div class="lwh-line">
            <b class="ty-row-title lwh-title is-warn">外接盘没插</b>
            <button type="button" class="lwh-act ty-note" data-lwh-retry>插上了</button>
          </div>
          <small class="ty-note lwh-note">原片在外接盘${esc(diskLabel)}，插上再取。小样照样能看</small>
        </div>
      </div>`;
      return;
    }

    if (status === 'both_online' || status === 'both_offline' || status === 'disk_only_online') {
      const pcPresent = Boolean(data.pc?.present);
      const diskOnline = Boolean(data.disk?.online);
      const note = !diskOnline ? '外接盘没插，小样照样能看' : '';
      root.innerHTML = `<div class="lwh-row" data-lwh-state="ready">
        <small class="ty-note lwh-label">在哪</small>
        <div class="lwh-body">
          <div class="lwh-line">
            <span class="lwh-tag ty-label ${pcPresent ? 'is-ok' : ''}">电脑 ${pcPresent ? '有' : '没有'}</span>
            <span class="lwh-tag ty-label ${diskOnline ? 'is-ok' : 'is-warn'}">${diskOnline ? '外接盘 有' : '外接盘 有，没插'}</span>
          </div>
          ${note ? `<small class="ty-note lwh-note">${esc(note)}</small>` : ''}
        </div>
      </div>`;
      return;
    }

    root.innerHTML = `<div class="lwh-row" data-lwh-state="error">
      <small class="ty-note lwh-label">在哪</small>
      <div class="lwh-body">
        <div class="lwh-line">
          <b class="ty-row-title lwh-title is-warn">外接盘里有没有，没读到</b>
          <button type="button" class="lwh-act ty-note" data-lwh-retry>再试一次</button>
        </div>
        <small class="ty-note lwh-note">电脑上的照样能用</small>
      </div>
    </div>`;
  }

  function renderError(error, cached) {
    if (error?.state === 'offline') {
      const summary = cached?.data ? summarizeWhere(cached.data) : '电脑有，外接盘状态没读到';
      root.innerHTML = `<div class="lwh-row" data-lwh-state="offline">
        <small class="ty-note lwh-label">在哪</small>
        <div class="lwh-body">
          <small class="ty-note lwh-off">制作台停了。填过的都还在，重新打开就接着用。</small>
          <b class="ty-row-title lwh-title">${esc(summary)}</b>
          <small class="ty-note lwh-note">取原片要等制作台重新打开</small>
        </div>
      </div>`;
      return;
    }
    if (error?.state === 'denied' || error?.status === 403) {
      root.innerHTML = `<div class="lwh-row" data-lwh-state="denied">
        <small class="ty-note lwh-label">在哪</small>
        <div class="lwh-body">
          <div class="lwh-line">
            <b class="ty-row-title lwh-title is-warn">系统不让读外接盘</b>
            <button type="button" class="lwh-act ty-note" data-lwh-retry>再试一次</button>
          </div>
          <small class="ty-note lwh-note">请在系统设置里允许制作台访问文件夹。电脑上的照样能用</small>
        </div>
      </div>`;
      return;
    }
    const prevNote = cached?.time && cached?.data
      ? `这是 ${esc(cached.time)} 读到的：${esc(summarizeWhere(cached.data))}。电脑上的照样能用`
      : '电脑上的照样能用';
    root.innerHTML = `<div class="lwh-row" data-lwh-state="error">
      <small class="ty-note lwh-label">在哪</small>
      <div class="lwh-body">
        <div class="lwh-line">
          <b class="ty-row-title lwh-title is-warn">外接盘里有没有，没读到</b>
          <button type="button" class="lwh-act ty-note" data-lwh-retry>再试一次</button>
        </div>
        <small class="ty-note lwh-note">${prevNote}</small>
      </div>
    </div>`;
  }

  async function loadAsset(assetId) {
    if (!assetId || disposed || signal.aborted) {
      root.replaceChildren();
      return;
    }
    activeAssetId = assetId;
    pending?.abort();
    clearSlow();
    const controller = new AbortController();
    pending = controller;
    const reqSignal = AbortSignal.any([signal, controller.signal]);
    const cached = cache.get(assetId) || null;
    if (cached?.data) renderData(cached.data);
    else slowTimer = setTimeout(() => { if (!reqSignal.aborted && !disposed) renderLoading(); }, 300);

    try {
      const payload = await request(`/api/settings/archive/where?assetId=${encodeURIComponent(assetId)}`, {signal: reqSignal});
      if (reqSignal.aborted || disposed || activeAssetId !== assetId) return;
      clearSlow();
      cache.set(assetId, {data: payload, time: nowClock()});
      renderData(payload);
    } catch (error) {
      if (reqSignal.aborted || disposed || activeAssetId !== assetId) return;
      clearSlow();
      renderError(error, cached);
    } finally {
      if (pending === controller) pending = null;
    }
  }

  function onLibraryChange(event) {
    const selected = event?.detail?.selected ?? ctx.library?.data?.selected;
    const nextId = selected?.assetId || null;
    if (!nextId) {
      activeAssetId = null;
      pending?.abort();
      clearSlow();
      root.replaceChildren();
      return;
    }
    if (nextId !== activeAssetId) loadAsset(nextId);
  }

  root.addEventListener('click', event => {
    if (event.target.closest('[data-lwh-retry]')) {
      if (activeAssetId) loadAsset(activeAssetId);
    }
  }, {signal});

  if (libraryHost) {
    libraryHost.addEventListener('library-change', onLibraryChange, {signal});
  }

  const initial = ctx.library?.data?.selected?.assetId || ctx.assetId || null;
  if (initial) loadAsset(initial);

  return {
    refresh(assetId) {
      loadAsset(assetId || activeAssetId);
    },
    dispose() {
      disposed = true;
      pending?.abort();
      clearSlow();
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== styles);
    },
  };
}

import {formatTime} from '/components.js';
import {esc} from '/review-view.js';

const CSS = `
.clipd:has(.lsd-root) [data-spoken-wrap]{display:none}
.clipd [data-slot="said"]:has(.lsd-root),.clipd [data-slot-mount="said"]:has(.lsd-root){margin-top:0}
.clipd .lsd-root{color:var(--ink);overflow-wrap:anywhere}
.clipd .lsd-root [hidden]{display:none!important}
.clipd .lsd-root .lsd-row{
  display:grid;grid-template-columns:44px minmax(0,1fr);gap:12px;align-items:baseline;
  padding:9px 0;border-top:1px solid var(--rule);color:var(--ink);
}
.clipd .lsd-root .lsd-label{color:var(--ink-3);white-space:nowrap}
.clipd .lsd-root .lsd-body{min-width:0;display:grid;gap:6px}
.clipd .lsd-root .lsd-line{
  display:flex;align-items:flex-start;justify-content:space-between;gap:6px 10px;
}
.clipd .lsd-root .lsd-text{min-width:0;flex:1 1 auto;color:var(--ink)}
.clipd .lsd-root .lsd-muted{color:var(--ink-3)}
.clipd .lsd-root .lsd-warn{color:var(--warn)}
.clipd .lsd-root .lsd-off{
  color:var(--warn);background:var(--warn-bg);padding:4px 8px;border-radius:var(--r-md);
}
.clipd .lsd-root .lsd-play{
  display:inline-flex;align-items:center;gap:4px;flex:none;white-space:nowrap;
  min-height:28px;margin:-3px -6px -3px 0;padding:0 6px;
  border:0;border-radius:var(--r-sm);background:none;box-shadow:none;
  color:var(--ac-soft);cursor:pointer;font-weight:500;
}
.clipd .lsd-root .lsd-play svg{width:16px;height:16px;flex:none}
.clipd .lsd-root .lsd-act{
  display:inline-flex;align-items:center;gap:4px;flex:none;white-space:nowrap;
  min-height:28px;margin:-3px 0;padding:0 4px;justify-self:start;
  border:0;border-radius:var(--r-sm);background:none;box-shadow:none;
  color:var(--ac-soft);cursor:pointer;font-weight:500;
}
.clipd .lsd-root .lsd-more{
  display:grid;gap:6px;padding-top:4px;border-top:1px dashed var(--rule);
}
.clipd .lsd-root .lsd-skel{
  display:inline-block;width:72%;height:16px;border-radius:var(--r-sm);background:var(--raise);
}
@media (hover:hover){
  .clipd .lsd-root .lsd-play:hover,.clipd .lsd-root .lsd-act:hover{
    color:var(--ac-hover);text-decoration:underline;
  }
}
@media (max-width:760px){
  .clipd .lsd-root .lsd-row{grid-template-columns:44px minmax(0,1fr);gap:12px}
  .clipd .lsd-root .lsd-play{position:relative;min-height:24px;margin:-2px -8px -2px 0;padding:0 8px}
  .clipd .lsd-root .lsd-play::after{content:"";position:absolute;inset:-10px -4px}
  .clipd .lsd-root .lsd-act{position:relative;min-height:24px;margin:-2px 0;padding:0 4px}
  .clipd .lsd-root .lsd-act::after{content:"";position:absolute;inset:-10px -4px}
}
`;

const styles = new CSSStyleSheet();
styles.replaceSync(CSS);

// Hollow outline play triangle matching library-said-pc.jpg.
const PLAY_HOLLOW = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>';

function clock(ms) {
  const totalSec = Math.max(0, Math.floor((Number(ms) || 0) / 1000));
  return `${Math.floor(totalSec / 60)}:${String(totalSec % 60).padStart(2, '0')}`;
}

function nowClock() {
  return formatTime(Date.now(), {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
}

function quoteText(raw) {
  const s = String(raw ?? '').trim();
  if (!s) return '';
  if (s.startsWith('「') && s.endsWith('」')) return s;
  return `「${s}」`;
}

function isPhoto(item) {
  return item?.kind === 'photo';
}

export function mount(ctx) {
  const {root, signal, run} = ctx;
  if (!document.adoptedStyleSheets.includes(styles)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, styles];
  }

  // Capture library host before clipview moves the slot node into its dialog.
  const libraryHost = root.closest('.lib10')?.parentElement || ctx.libraryRoot || null;
  const cache = new Map();
  let activeAssetId = null;
  let activeItem = null;
  let expanded = false;
  let rerunBusy = false;
  let rerunNote = '';
  let lastRenderKey = '';
  let pending = null;
  let slowTimer = null;
  let pollTimer = null;
  let disposed = false;

  function clearTimers() {
    if (slowTimer) {
      clearTimeout(slowTimer);
      slowTimer = null;
    }
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function wrap(stateName, bodyHtml) {
    return `<div class="lsd-root" data-lsd-state="${esc(stateName)}" data-design-id="library-said" data-design-component="saidline">
      <div class="lsd-row">
        <small class="ty-note lsd-label">说的话</small>
        <div class="lsd-body">${bodyHtml}</div>
      </div>
    </div>`;
  }

  function rowMarkup(row) {
    const startMs = Math.max(0, Number(row.startMs) || 0);
    const at = clock(startMs);
    return `<div class="lsd-line">
      <span class="ty-body lsd-text">${esc(quoteText(row.text))}</span>
      <button type="button" class="lsd-play ty-note" data-lsd-play="${startMs}">${PLAY_HOLLOW}<span>从 ${esc(at)} 放</span></button>
    </div>`;
  }

  function commitHtml(renderKey, html) {
    if (renderKey === lastRenderKey) return;
    lastRenderKey = renderKey;
    root.innerHTML = html;
    const dlg = root.closest('dialog.clipd');
    if (dlg && root.querySelector('.lsd-root')) {
      dlg.querySelector('[data-spoken-wrap]')?.remove();
    }
  }

  function renderLoading() {
    commitHtml(
      `loading:${activeAssetId || ''}`,
      wrap('loading', '<span class="lsd-skel" aria-label="正在读说的话"></span>'),
    );
  }

  function renderData(data) {
    const st = data?.state;
    const rows = Array.isArray(data?.rows) ? data.rows.filter(r => r && String(r.text || '').trim()) : [];
    const key = JSON.stringify({
      assetId: activeAssetId,
      kind: 'data',
      state: st,
      rows: rows.map(r => [Number(r.startMs) || 0, Number(r.endMs) || 0, String(r.text || '').trim()]),
      expanded,
      rerunBusy,
      rerunNote,
    });
    if (key === lastRenderKey) return;

    if (st === 'done' && rows.length) {
      const first = rowMarkup(rows[0]);
      if (rows.length === 1) {
        commitHtml(key, wrap('done', first));
        return;
      }
      const rest = rows.slice(1);
      const toggleLabel = expanded ? '收起' : `展开其余 ${rest.length} 句`;
      const extra = expanded ? `<div class="lsd-more">${rest.map(rowMarkup).join('')}</div>` : '';
      commitHtml(
        key,
        wrap(
          'done',
          `${first}${extra}<button type="button" class="lsd-act ty-note" data-lsd-toggle aria-expanded="${expanded}">${esc(toggleLabel)}</button>`,
        ),
      );
      return;
    }

    if (st === 'no_voice') {
      commitHtml(key, wrap('no_voice', '<span class="ty-body lsd-muted">没人说话</span>'));
      return;
    }

    if (st === 'off') {
      commitHtml(key, wrap('off', '<span class="ty-body lsd-muted">还没转文字</span>'));
      return;
    }

    if (st === 'pending') {
      commitHtml(key, wrap('pending', '<span class="ty-body lsd-muted">正在后台转文字，转好了会自己出现</span>'));
      return;
    }

    if (st === 'failed') {
      const note = rerunNote ? `<small class="ty-note lsd-warn">${esc(rerunNote)}</small>` : '';
      commitHtml(
        key,
        wrap(
          'failed',
          `<div class="lsd-line">
            <span class="ty-body lsd-warn">这段没转成文字</span>
            <button type="button" class="lsd-act ty-note" data-lsd-rerun ${rerunBusy ? 'disabled' : ''}>再试一次</button>
          </div>${note}`,
        ),
      );
      return;
    }

    if (st === 'done') {
      commitHtml(key, wrap('no_voice', '<span class="ty-body lsd-muted">没人说话</span>'));
      return;
    }

    commitHtml(
      key,
      wrap(
        'error',
        `<div class="lsd-line">
          <span class="ty-body lsd-warn">说的话没读到</span>
          <button type="button" class="lsd-act ty-note" data-lsd-retry>再试一次</button>
        </div>`,
      ),
    );
  }

  function renderError(error, cached) {
    const firstRow = cached?.data?.rows?.[0] || null;
    const msg = error?.state === 'offline' ? 'offline' : (error?.told || '说的话没读到');
    const key = JSON.stringify({
      assetId: activeAssetId,
      kind: 'error',
      state: error?.state || 'error',
      msg,
      time: cached?.time || '',
      first: firstRow ? [Number(firstRow.startMs) || 0, String(firstRow.text || '').trim()] : null,
    });
    if (key === lastRenderKey) return;
    if (error?.state === 'offline') {
      const prev = firstRow ? rowMarkup(firstRow) : '';
      commitHtml(
        key,
        wrap(
          'offline',
          `<small class="ty-note lsd-off">制作台停了。重新打开就能接着看。</small>${prev}`,
        ),
      );
      return;
    }
    const prev = cached?.time && firstRow
      ? `<small class="ty-note lsd-muted">这是 ${esc(cached.time)} 读到的</small>${rowMarkup(firstRow)}`
      : '';
    commitHtml(
      key,
      wrap(
        'error',
        `<div class="lsd-line">
          <span class="ty-body lsd-warn">${esc(msg)}</span>
          <button type="button" class="lsd-act ty-note" data-lsd-retry>再试一次</button>
        </div>${prev}`,
      ),
    );
  }

  function seekAndPlay(startMs) {
    const sec = Math.max(0, (Number(startMs) || 0) / 1000);
    const dialog = root.closest('dialog.clipd') || document.querySelector('dialog.clipd[open]');
    if (!dialog) return;

    const applySeek = video => {
      if (!video) return;
      const setNow = () => {
        try {
          video.currentTime = sec;
        } catch {}
        video.play?.().catch(() => {});
      };
      if (video.readyState >= 1) {
        setNow();
      } else {
        video.addEventListener('loadedmetadata', setNow, {once: true, signal});
        try { video.currentTime = sec; } catch {}
        video.play?.().catch(() => {});
      }
    };

    let video = dialog.querySelector('video');
    if (video) {
      applySeek(video);
      return;
    }
    const playBtn = dialog.querySelector('[data-play]');
    if (playBtn) {
      playBtn.click();
      video = dialog.querySelector('video');
      if (video) applySeek(video);
    }
  }

  function schedulePoll(assetId) {
    if (pollTimer || disposed || signal.aborted || activeAssetId !== assetId) return;
    pollTimer = setTimeout(() => {
      pollTimer = null;
      if (!disposed && !signal.aborted && activeAssetId === assetId) {
        loadAsset(assetId, {silent: true});
      }
    }, 2000);
  }

  async function rerunAsset(assetId) {
    if (!assetId || rerunBusy || disposed || signal.aborted) return;
    rerunBusy = true;
    rerunNote = '';
    const current = cache.get(assetId)?.data || {state: 'failed', rows: []};
    renderData(current);
    try {
      // Do not attach page signal to write actions so rerun starts even if user switches pages.
      await run('footage.speech.run', {assetIds: [assetId]});
      if (disposed || activeAssetId !== assetId) return;
      const nextData = {state: 'pending', rows: []};
      cache.set(assetId, {data: nextData, time: nowClock()});
      rerunBusy = false;
      rerunNote = '';
      renderData(nextData);
      schedulePoll(assetId);
    } catch (error) {
      if (disposed || activeAssetId !== assetId) return;
      rerunBusy = false;
      rerunNote = error?.told || '没能重新开始转文字，请再试一次';
      renderData(current);
    }
  }

  async function loadAsset(assetId, {silent = false} = {}) {
    if (!assetId || disposed || signal.aborted || isPhoto(activeItem)) {
      clearTimers();
      pending?.abort();
      pending = null;
      lastRenderKey = '';
      root.replaceChildren();
      return;
    }
    activeAssetId = assetId;
    pending?.abort();
    clearTimers();
    const controller = new AbortController();
    pending = controller;
    const reqSignal = AbortSignal.any([signal, controller.signal]);
    const cached = cache.get(assetId) || null;
    if (cached?.data && !silent) {
      renderData(cached.data);
    } else if (!silent) {
      slowTimer = setTimeout(() => {
        if (!reqSignal.aborted && !disposed && activeAssetId === assetId) renderLoading();
      }, 300);
    }

    try {
      const {data: payload} = await run('footage.speech.of', {assetId}, {signal: reqSignal});
      if (reqSignal.aborted || disposed || activeAssetId !== assetId) return;
      clearTimers();
      const prevTime = cache.get(assetId)?.time || '';
      const unchanged = silent && cached?.data && JSON.stringify(cached.data) === JSON.stringify(payload);
      cache.set(assetId, {data: payload, time: unchanged && prevTime ? prevTime : nowClock()});
      renderData(payload);
      if (payload?.state === 'pending') schedulePoll(assetId);
    } catch (error) {
      if (reqSignal.aborted || disposed || activeAssetId !== assetId) return;
      clearTimers();
      renderError(error, cached);
    } finally {
      if (pending === controller) pending = null;
    }
  }

  function onLibraryChange(event) {
    const selected = event?.detail?.selected ?? ctx.library?.data?.selected ?? null;
    const nextId = selected?.assetId || null;
    if (!nextId) {
      activeAssetId = null;
      activeItem = null;
      expanded = false;
      rerunBusy = false;
      rerunNote = '';
      lastRenderKey = '';
      clearTimers();
      pending?.abort();
      root.replaceChildren();
      return;
    }
    if (nextId !== activeAssetId || selected?.kind !== activeItem?.kind) {
      expanded = false;
      rerunBusy = false;
      rerunNote = '';
      lastRenderKey = '';
      activeItem = selected;
      loadAsset(nextId);
    }
  }

  root.addEventListener('click', event => {
    const playBtn = event.target.closest('[data-lsd-play]');
    if (playBtn) {
      seekAndPlay(Number(playBtn.dataset.lsdPlay) || 0);
      return;
    }
    if (event.target.closest('[data-lsd-toggle]')) {
      expanded = !expanded;
      const cached = cache.get(activeAssetId);
      if (cached?.data) renderData(cached.data);
      return;
    }
    if (event.target.closest('[data-lsd-rerun]')) {
      if (activeAssetId) rerunAsset(activeAssetId);
      return;
    }
    if (event.target.closest('[data-lsd-retry]')) {
      if (activeAssetId) loadAsset(activeAssetId);
    }
  }, {signal});

  if (libraryHost) {
    libraryHost.addEventListener('library-change', onLibraryChange, {signal});
  }

  const initial = ctx.library?.data?.selected || (ctx.assetId ? {assetId: ctx.assetId} : null);
  if (initial?.assetId) {
    activeItem = initial;
    loadAsset(initial.assetId);
  }

  return {
    refresh(assetId) {
      loadAsset(assetId || activeAssetId);
    },
    dispose() {
      disposed = true;
      pending?.abort();
      clearTimers();
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== styles);
    },
  };
}

import {formatTime} from '/components.js';
import {formatBytes} from '/ui/bytes.js';
import {esc} from '/review-view.js';

const CSS = `
.desk-set .ssp-wrap{color:var(--ink);overflow-wrap:anywhere}
.desk-set .ssp-wrap [hidden]{display:none!important}
.desk-set .ssp-row{
  display:flex;align-items:center;flex-wrap:wrap;gap:10px 12px;
  padding:14px 24px;border-top:1px solid var(--rule);
}
.desk-set .ssp-dot{width:7px;height:7px;border-radius:50%;background:var(--ink-4);flex:0 0 7px}
.desk-set .ssp-dot.is-ok{background:var(--ok)}
.desk-set .ssp-dot.is-warn{background:var(--warn)}
.desk-set .ssp-main{flex:1 1 190px;min-width:0}
.desk-set .ssp-title{display:block;color:var(--ink)}
.desk-set .ssp-note{display:block;margin-top:2px;color:var(--ink-3)}
.desk-set .ssp-note.is-warn{color:var(--warn)}
.desk-set .ssp-note.is-ok{color:var(--ok)}
.desk-set .ssp-acts{display:flex;align-items:center;gap:8px;flex:none;flex-wrap:wrap}
.desk-set .ssp-acts .btn{position:relative;min-height:32px;padding:5px 11px;white-space:nowrap}
.desk-set .ssp-prog{margin-top:6px;display:grid;gap:4px}
.desk-set .ssp-track{height:4px;border-radius:var(--r-pill);background:var(--raise);overflow:hidden}
.desk-set .ssp-fill{display:block;height:100%;border-radius:var(--r-pill);background:var(--ac);transition:width .2s}
.desk-set .ssp-off{
  margin:0;padding:8px 24px;border-top:1px solid var(--rule);
  background:var(--warn-bg);color:var(--warn);
}
.desk-set .ssp-skel{display:inline-block;width:62%;height:16px;border-radius:var(--r-sm);background:var(--raise)}
@media (hover:hover){
  .desk-set .ssp-acts .btn:not(:disabled):hover{border-color:var(--ac-2);background:var(--panel-2)}
}
@media (max-width:860px){
  .desk-set .ssp-row{padding:14px 24px}
  .desk-set .ssp-off{padding:8px 24px}
  .desk-set .ssp-acts .btn{min-height:32px;padding:5px 11px}
  .desk-set .ssp-acts .btn::after{content:"";position:absolute;inset:-6px -4px}
}
@media (prefers-reduced-motion:reduce){
  .desk-set .ssp-wrap *{transition:none!important}
}
`;

const styles = new CSSStyleSheet();
styles.replaceSync(CSS);

function nowClock() {
  return formatTime(Date.now(), {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
}

function modelSizeText(bytes) {
  return formatBytes(bytes) || '574 MB';
}

function shortText(bytes) {
  return formatBytes(bytes) || '一些';
}

export function mount(ctx) {
  const {root, signal, run} = ctx;
  if (!document.adoptedStyleSheets.includes(styles)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, styles];
  }
  root.dataset.mounted = '1';

  const state = {
    data: null,
    lastSuccess: '',
    error: null,
    notice: null,
    offline: false,
    busy: false,
    loading: false,
  };
  let disposed = false;
  let pollTimer = null;
  let slowTimer = null;
  let readController = null;

  function clearPoll() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function clearSlow() {
    if (slowTimer) {
      clearTimeout(slowTimer);
      slowTimer = null;
    }
  }

  function describe(data) {
    const size = modelSizeText(data.modelBytes);
    const done = Number(data.done) || 0;
    const pending = Number(data.pending) || 0;
    const failed = Number(data.failed) || 0;
    const dl = Number(data.downloadedBytes) || 0;
    const needed = Number(data.modelBytes) > 0 ? Number(data.modelBytes) * 2 : 0;
    const shortBytes = Number(data.shortBytes) > 0 ? Number(data.shortBytes) : Math.max(0, needed - (Number(data.freeBytes) || 0));
    const st = data.state;

    if (st === 'ready') {
      const parts = [`装好了。转了 ${done} 段`];
      if (pending > 0) parts.push(`还剩 ${pending} 段在后台转`);
      if (failed > 0) parts.push(`${failed} 段没转成`);
      parts.push('没人说话的不转');
      return {
        dot: failed > 0 ? 'is-warn' : 'is-ok',
        note: parts.join('，'),
        noteClass: '',
        prog: null,
        act: '',
      };
    }

    if (st === 'downloading') {
      const pct = Number(data.modelBytes) > 0 ? Math.min(100, Math.round((dl * 100) / Number(data.modelBytes))) : 0;
      const dlText = formatBytes(dl) || '0 B';
      return {
        dot: 'is-warn',
        note: `正在下载（${dlText} / ${size}），声音不出这台电脑`,
        noteClass: '',
        prog: pct,
        act: `<button type="button" class="btn ty-note sm" data-ssp-stop ${state.busy || state.offline ? 'disabled' : ''}>停下</button>`,
      };
    }

    if (st === 'no_space') {
      return {
        dot: 'is-warn',
        note: `放不下，要留 ${shortText(needed)} 地方，还差 ${shortText(shortBytes)}。腾出地方再来`,
        noteClass: 'is-warn',
        prog: null,
        act: `<button type="button" class="btn ty-note sm" data-ssp-retry ${state.busy || state.offline ? 'disabled' : ''}>再试一次</button>`,
      };
    }

    if (st === 'download_failed') {
      const dlHint = dl > 0 ? `已下 ${formatBytes(dl)}，` : '';
      const msg = data.message || `下载断了，${dlHint}点一下接着下`;
      return {
        dot: 'is-warn',
        note: msg,
        noteClass: 'is-warn',
        prog: null,
        act: `<button type="button" class="btn ty-note sm" data-ssp-install ${state.busy || state.offline ? 'disabled' : ''}>${dl > 0 ? '接着下' : '装上'}</button>`,
      };
    }

    if (st === 'tool_missing') {
      return {
        dot: 'is-warn',
        note: '这台电脑还没装转文字程序，装好以后就能在后台转文字，声音不出这台电脑',
        noteClass: 'is-warn',
        prog: null,
        act: `<button type="button" class="btn ty-note sm" data-ssp-retry ${state.busy || state.offline ? 'disabled' : ''}>再查一次</button>`,
      };
    }

    return {
      dot: 'is-warn',
      note: `还没装，要 ${size} 地方。装好以后，归档的视频在后台转，声音不出这台电脑`,
      noteClass: '',
      prog: null,
      act: `<button type="button" class="btn ty-note sm" data-ssp-install ${state.busy || state.offline ? 'disabled' : ''}>装上</button>`,
    };
  }

  function render() {
    if (disposed) return;
    const offBar = state.offline
      ? '<p class="ty-note ssp-off">制作台停了。重新打开就接着用。</p>'
      : '';

    if (state.error && !state.data) {
      root.innerHTML = `<div class="ssp-wrap" data-ssp-state="error" data-design-id="set-asr" data-design-component="setrow">
        ${offBar}
        <div class="ssp-row">
          <i class="ssp-dot is-warn" aria-hidden="true"></i>
          <div class="ssp-main">
            <b class="ty-row-title ssp-title">把说的话转成文字</b>
            <small class="ty-note ssp-note is-warn">${esc(state.error.told || '这一项没读到，别的设置照常能改')}</small>
          </div>
          <div class="ssp-acts">
            <button type="button" class="btn ty-note sm" data-ssp-retry ${state.offline ? 'disabled' : ''}>再试一次</button>
          </div>
        </div>
      </div>`;
      return;
    }

    if (!state.data) {
      if (!state.loading) {
        root.replaceChildren();
        return;
      }
      root.innerHTML = `<div class="ssp-wrap" data-ssp-state="loading" data-design-id="set-asr" data-design-component="setrow">
        <div class="ssp-row">
          <i class="ssp-dot" aria-hidden="true"></i>
          <div class="ssp-main">
            <b class="ty-row-title ssp-title">把说的话转成文字</b>
            <span class="ssp-skel" aria-label="读取中"></span>
          </div>
        </div>
      </div>`;
      return;
    }

    const view = describe(state.data);
    const noticeHtml = state.notice
      ? `<small class="ty-note ssp-note ${state.notice.ok ? 'is-ok' : 'is-warn'}" role="status">${esc(state.notice.text)}</small>`
      : '';
    const staleHtml = state.error && state.lastSuccess
      ? `<small class="ty-note ssp-note is-warn">没能重新读取，这是 ${esc(state.lastSuccess)} 读到的</small>`
      : '';
    const progHtml = view.prog === null
      ? ''
      : `<div class="ssp-prog"><div class="ssp-track"><span class="ssp-fill" data-ssp-fill></span></div></div>`;

    root.innerHTML = `<div class="ssp-wrap" data-ssp-state="${esc(state.data.state)}" data-design-id="set-asr" data-design-component="setrow">
      ${offBar}
      <div class="ssp-row">
        <i class="ssp-dot ${view.dot}" aria-hidden="true"></i>
        <div class="ssp-main">
          <b class="ty-row-title ssp-title">把说的话转成文字</b>
          <small class="ty-note ssp-note ${view.noteClass}">${esc(view.note)}</small>
          ${progHtml}
          ${noticeHtml}
          ${staleHtml}
        </div>
        ${view.act ? `<div class="ssp-acts">${view.act}</div>` : ''}
      </div>
    </div>`;

    if (view.prog !== null) {
      const fill = root.querySelector('[data-ssp-fill]');
      if (fill) fill.style.width = `${view.prog}%`;
    }
  }

  function schedulePoll() {
    clearPoll();
    if (disposed || signal.aborted || !state.data) return;
    if (state.data.state === 'downloading' || (state.data.state === 'ready' && Number(state.data.pending) > 0)) {
      pollTimer = setTimeout(() => {
        pollTimer = null;
        if (!disposed && !signal.aborted) loadStatus({silent: true});
      }, 2000);
    }
  }

  async function loadStatus({silent = false} = {}) {
    if (disposed || signal.aborted) return;
    readController?.abort();
    clearSlow();
    const controller = new AbortController();
    readController = controller;
    const reqSignal = AbortSignal.any([signal, controller.signal]);
    if (!silent && !state.data) {
      slowTimer = setTimeout(() => {
        if (!disposed && !reqSignal.aborted && !state.data) {
          state.loading = true;
          render();
        }
      }, 300);
    }

    try {
      const {data} = await run('footage.speech.show', {}, {signal: reqSignal});
      if (disposed || reqSignal.aborted) return;
      clearSlow();
      state.loading = false;
      state.data = data;
      state.error = null;
      state.offline = false;
      state.lastSuccess = nowClock();
      render();
      schedulePoll();
    } catch (error) {
      if (disposed || reqSignal.aborted) return;
      clearSlow();
      state.loading = false;
      state.error = error;
      state.offline = error?.state === 'offline';
      render();
      schedulePoll();
    } finally {
      if (readController === controller) readController = null;
    }
  }

  async function startInstall() {
    if (state.busy || disposed) return;
    state.busy = true;
    state.notice = null;
    render();
    try {
      // Do not attach page signal to write actions so install continues if user navigates away.
      const {data} = await run('footage.speech.install', {});
      if (disposed) return;
      state.data = data;
      state.error = null;
      state.offline = false;
      state.lastSuccess = nowClock();
      render();
      schedulePoll();
    } catch (error) {
      if (disposed) return;
      if (error?.state === 'offline') state.offline = true;
      const fallback = error?.code === 'no_space'
        ? '地方不够了，腾出地方再装'
        : error?.code === 'tool_missing'
          ? '这台电脑还没装转文字程序'
          : error?.code === 'job_running'
            ? '正在下载，等这一轮停下再试'
            : '没能开始下载，请再试一次';
      state.notice = {ok: false, text: error?.told || fallback};
      render();
    } finally {
      state.busy = false;
      if (!disposed) render();
    }
  }

  async function stopInstall() {
    if (state.busy || disposed) return;
    state.busy = true;
    state.notice = null;
    render();
    try {
      const {data} = await run('footage.speech.stop', {});
      if (disposed) return;
      state.data = data;
      state.error = null;
      state.offline = false;
      state.lastSuccess = nowClock();
      render();
      schedulePoll();
    } catch (error) {
      if (disposed) return;
      if (error?.state === 'offline') state.offline = true;
      state.notice = {ok: false, text: error?.told || '没能停下，请再试一次'};
      render();
    } finally {
      state.busy = false;
      if (!disposed) render();
    }
  }

  root.addEventListener('click', event => {
    if (event.target.closest('[data-ssp-install]')) {
      startInstall();
      return;
    }
    if (event.target.closest('[data-ssp-stop]')) {
      stopInstall();
      return;
    }
    if (event.target.closest('[data-ssp-retry]')) {
      state.notice = null;
      loadStatus();
    }
  }, {signal});

  loadStatus();

  return {
    refresh: () => loadStatus({silent: false}),
    dispose() {
      disposed = true;
      readController?.abort();
      clearPoll();
      clearSlow();
      delete root.dataset.mounted;
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== styles);
    },
  };
}

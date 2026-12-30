// Shared Planning Desk Studio connection dialog (reused by library-text and future storyboard).
import {ensureSignoffSheet, isOutsideDialog} from '/ui/approval.js';
import {run as deskRun, toldOr} from '/ui/desk.js';

const POLL_INTERVAL_MS = 5000;
// phone_desk.connect: version (10s) + login (30s) + 5s for process and HTTP overhead.
const CONNECT_TIMEOUT_MS = 45000;
const MAX_BUSY_RETRIES = 9;

const CONNECT_CSS = `
.dconn{max-width:calc(100vw - 32px);overflow-wrap:anywhere}
.dconn .dconn-p{line-height:var(--ty-body-lh);min-height:3.2em;margin:0 0 14px;color:var(--ink-2)}
.dconn .dconn-code{display:grid;grid-template-columns:repeat(3,1fr) 14px repeat(3,1fr);gap:8px;
  margin:18px 0 14px;font-family:var(--f-mo);font-variant-numeric:tabular-nums;user-select:all}
.dconn-code b{display:grid;place-items:center;height:60px;border-radius:var(--r-md);background:var(--panel-2);box-shadow:inset 0 0 0 1px var(--rule)}
.dconn-code i{align-self:center;height:3px;background:var(--rule)}
.dconn[data-design-state=expired] b{background:none;color:var(--ink-3);text-decoration:line-through}
.dconn[data-design-state=error] b{background:none;box-shadow:none;border:1.5px dashed var(--ink-3);opacity:.7}
.dconn:is([data-design-state=expired],[data-design-state=error]) .dconn-p{color:var(--warn-ink)}
@keyframes dconnWait{to{opacity:.45}}
@media (prefers-reduced-motion:no-preference){
  .dconn[data-design-state=loading] b{animation:dconnWait 1.1s ease-in-out infinite alternate}
}
.dconn .acts .btn{min-height:44px}
`;

const HAS_HAN = /[\u4e00-\u9fff]/;
const UNSAFE_REASON = /phone_desk\.py|traceback|\b[a-z]+_[a-z0-9_]+\b|(?<![A-Za-z0-9._-])\/[A-Za-z0-9._-]+\//i;

let connectSheet = null;
let activeDialog = null;

function ensureConnectSheet() {
  ensureSignoffSheet();
  if (typeof document === 'undefined' || !document.adoptedStyleSheets) return null;
  if (!connectSheet) {
    connectSheet = new CSSStyleSheet();
    connectSheet.replaceSync(CONNECT_CSS);
  }
  if (!document.adoptedStyleSheets.includes(connectSheet)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, connectSheet];
  }
  return connectSheet;
}

const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

function safeHttpUrl(raw) {
  if (typeof raw !== 'string') return '';
  const text = raw.trim();
  if (!text || /\s/.test(text)) return '';
  if (!/^https?:\/\//.test(text)) return '';
  return text;
}

function formatUserCode(raw) {
  if (typeof raw !== 'string') return '';
  const compact = raw.trim().replace(/[\s-]+/g, '');
  if (!/^[0-9]{6}$/.test(compact)) return '';
  return `${compact.slice(0, 3)} ${compact.slice(3)}`;
}

function cleanReason(raw) {
  if (typeof raw !== 'string') return '';
  const text = raw.replace(/\s+/g, ' ').trim();
  if (!text || text.length > 120 || !HAS_HAN.test(text) || UNSAFE_REASON.test(text)) return '';
  return text;
}

function buildErrorLine(rawReason) {
  return cleanReason(rawReason) || '暂时连不上策划台，等一会儿再试。';
}

export function openDeskConnect({
  run = deskRun,
  signal,
  trigger = document.activeElement,
  pollIntervalMs = POLL_INTERVAL_MS,
  onConnected,
  onNotPaired,
  onFailure,
  onClose,
} = {}) {
  if (activeDialog && !activeDialog.isClosed()) {
    return activeDialog;
  }

  ensureConnectSheet();
  const returnFocusTo = trigger instanceof HTMLElement ? trigger : null;
  const dialog = document.createElement('dialog');
  dialog.className = 'home-askd dconn';
  dialog.setAttribute('aria-labelledby', 'dconn-t');
  dialog.dataset.deskConnect = 'true';

  const closeController = new AbortController();
  let mode = 'loading'; // loading | waiting | expired | error
  let url = '';
  let userCode = '';
  let errorText = '';
  let closed = false;
  let inFlight = false;
  let reqGen = 0;
  let pollTimer = null;
  let pausedByHidden = false;
  let lastRenderKey = '';

  function clearPoll() {
    clearTimeout(pollTimer);
    pollTimer = null;
  }

  function closeDialog({restoreFocus = true} = {}) {
    if (closed) return;
    closed = true;
    clearPoll();
    closeController.abort();
    document.removeEventListener('visibilitychange', onVisibilityChange);
    signal?.removeEventListener('abort', onParentAbort);
    if (activeDialog === handle) activeDialog = null;
    if (dialog.open) dialog.close();
    dialog.remove();
    if (restoreFocus && returnFocusTo?.isConnected) {
      returnFocusTo.focus({preventScroll: true});
    }
    onClose?.();
  }

  function paint() {
    if (closed) return;
    const renderKey = `${mode}|${userCode}|${errorText}`;
    if (renderKey === lastRenderKey) return;
    lastRenderKey = renderKey;
    dialog.dataset.designState = mode;

    const message = {
      loading: '正在取六位数字',
      waiting: '网页里也有六位数字，和这里一样就点「允许」。',
      expired: userCode ? '过了时间，这组数字不能用了。' : '没取到数字，点「换一组」。',
      error: errorText,
    }[mode];
    const digits = userCode.replace(' ', '').padEnd(6);
    const cells = [...digits].map((digit, index) =>
      (index === 3 ? '<i></i>' : '') + '<b>' + esc(digit.trim()) + '</b>');
    const codeLabel = userCode ? digits.split('').join(' ') : '空';
    let actionsHtml = '<button type="button" class="btn ty-body" data-dconn-close>先不连</button>';
    if (mode === 'waiting') {
      actionsHtml += '<button type="button" class="btn btn--pri ty-body" data-dconn-open>打开网页</button>';
    } else if (mode !== 'loading') {
      actionsHtml += `<button type="button" class="btn btn--pri ty-body" data-dconn-retry>${mode === 'expired' ? '换一组' : '再试一次'}</button>`;
    }

    if (!dialog.firstChild) {
      dialog.innerHTML = `<h2 class="sec-title ty-secondary-page-title" id="dconn-t">连上策划台</h2>
        <div role="status" aria-atomic="true"></div><div class="acts"></div>`;
    }
    dialog.querySelector('[role=status]').innerHTML = `
      <div class="dconn-code ty-page-title" data-dconn-code role="img" aria-label="六位数字 ${esc(codeLabel)}">${cells.join('')}</div>
      <p class="dconn-p ty-body">${esc(message)}</p>`;
    dialog.querySelector('.acts').innerHTML = actionsHtml;

    const closeBtn = dialog.querySelector('[data-dconn-close]');
    if (closeBtn) closeBtn.onclick = () => closeDialog();

    const openBtn = dialog.querySelector('[data-dconn-open]');
    if (openBtn) {
      openBtn.onclick = () => {
        if (url) window.open(url, '_blank', 'noopener,noreferrer');
      };
    }

    const retryBtn = dialog.querySelector('[data-dconn-retry]');
    if (retryBtn) {
      retryBtn.onclick = () => {
        if (!closed && !inFlight) requestConnect({isPoll: false});
      };
    }

    (openBtn || retryBtn || closeBtn).focus({preventScroll: true});
  }

  function schedulePoll() {
    clearPoll();
    if (closed || mode !== 'waiting' || inFlight) return;
    if (document.visibilityState === 'hidden') {
      pausedByHidden = true;
      return;
    }
    pausedByHidden = false;
    pollTimer = setTimeout(() => {
      pollTimer = null;
      if (closed || mode !== 'waiting' || inFlight) return;
      if (document.visibilityState === 'hidden') {
        pausedByHidden = true;
        return;
      }
      requestConnect({isPoll: true});
    }, pollIntervalMs);
  }

  function onVisibilityChange() {
    if (closed) return;
    if (document.visibilityState === 'hidden') {
      if (pollTimer && mode === 'waiting') {
        clearPoll();
        pausedByHidden = true;
      }
      return;
    }
    if (mode === 'waiting' && pausedByHidden && !inFlight) {
      pausedByHidden = false;
      requestConnect({isPoll: true});
    }
  }

  function onParentAbort() {
    closeDialog({restoreFocus: false});
  }

  async function requestConnect({isPoll = false, busyRetries = 0} = {}) {
    if (closed || inFlight) return;
    clearPoll();
    inFlight = true;
    const myGen = ++reqGen;

    if (!isPoll) {
      mode = 'loading';
      url = '';
      userCode = '';
      errorText = '';
      pausedByHidden = false;
      paint();
    }

    const reqSignal = signal
      ? AbortSignal.any([closeController.signal, signal])
      : closeController.signal;

    try {
      const res = await run('desk.connect', {}, {timeout: CONNECT_TIMEOUT_MS, signal: reqSignal});
      inFlight = false;
      if (closed || myGen !== reqGen || reqSignal.aborted) return;

      const data = res?.data || {};
      const state = data.state;

      if (state === 'connected') {
        closeDialog({restoreFocus: false});
        onConnected?.(data);
        return;
      }
      if (state === 'not_paired') {
        closeDialog({restoreFocus: false});
        onNotPaired?.(data);
        return;
      }
      if (state === 'waiting') {
        const nextUrl = safeHttpUrl(data.url);
        const nextCode = formatUserCode(data.userCode);
        if (!nextUrl || !nextCode) {
          mode = 'error';
          url = '';
          userCode = '';
          errorText = buildErrorLine('策划台返回的数据读不懂，先停下来了。');
          paint();
          return;
        }
        mode = 'waiting';
        url = nextUrl;
        userCode = nextCode;
        errorText = '';
        paint();
        schedulePoll();
        return;
      }
      if (state === 'expired') {
        mode = 'expired';
        url = '';
        errorText = '';
        paint();
        return;
      }

      mode = 'error';
      url = '';
      userCode = '';
      errorText = buildErrorLine(data.message);
      paint();
    } catch (error) {
      inFlight = false;
      if (closed || myGen !== reqGen || reqSignal.aborted) return;
      if (error?.code === 'connect_in_progress' && !isPoll && busyRetries < MAX_BUSY_RETRIES) {
        pollTimer = setTimeout(() => requestConnect({busyRetries: busyRetries + 1}), pollIntervalMs);
        return;
      }
      if (error?.code === 'connect_in_progress' && isPoll && mode === 'waiting') {
        schedulePoll();
        return;
      }
      if (error?.state === 'offline' || error?.state === 'expired') {
        closeDialog({restoreFocus: false});
        onFailure?.(error);
        return;
      }
      mode = 'error';
      url = '';
      userCode = '';
      errorText = error?.state === 'timeout'
        ? '等太久没回应，等一会儿再试。'
        : buildErrorLine(toldOr(error, ''));
      paint();
    }
  }

  dialog.addEventListener('cancel', event => {
    event.preventDefault();
    closeDialog();
  });
  dialog.addEventListener('click', event => {
    if (isOutsideDialog(dialog, event)) closeDialog();
  });
  dialog.addEventListener('close', () => {
    if (!closed) closeDialog();
  }, {once: true});

  document.addEventListener('visibilitychange', onVisibilityChange);
  if (signal) {
    if (signal.aborted) {
      closed = true;
      return {close() {}, isClosed: () => true, dialog};
    }
    signal.addEventListener('abort', onParentAbort, {once: true});
  }

  const handle = {
    dialog,
    close: () => closeDialog({restoreFocus: false}),
    isClosed: () => closed,
  };
  activeDialog = handle;

  document.body.append(dialog);
  paint();
  dialog.showModal();
  requestConnect({isPoll: false});
  return handle;
}

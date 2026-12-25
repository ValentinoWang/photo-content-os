/* Spoken-relay right column (S03c): listen list, cut batching, twice/all sheets, and script-change panel. */
import {sheet} from '/ui/desk.js';

const DEBOUNCE_MS = 1500;
const COLLAPSE_THRESHOLD = 4;

const ACTION_LABELS = {
  cut: '去掉',
  keep: '留着',
  longer: '放长一点',
  twice: '听两遍',
};

const KIND_LABELS = {
  pause: '停顿',
  retake: '重说',
  filler: '口水词',
};

const READONLY_STATES = new Set(['refining', 'expired']);
const VISIBLE_STATES = new Set(['ready', 'refining', 'expired', 'building', 'failed', 'stopped', 'interrupted']);

const STYLES = `
.rl-root .rlf-card{background:var(--panel);border-radius:16px;box-shadow:var(--shadow-card);overflow:hidden;min-width:0}
.rl-root .rlf-head{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:16px 18px 12px}
.rl-root .rlf-head h2{margin:0;color:var(--ink)}
.rl-root .rlf-readonly-note{margin:0;padding:0 18px 12px;color:var(--ink-3)}
.rl-root .rlf-status{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:10px 18px;border-top:1px solid var(--rule);background:var(--warn-bg);color:var(--warn)}
.rl-root .rlf-status[data-tone="cut"]{background:var(--cut-bg);color:var(--cut)}
.rl-root .rlf-status[data-tone="ok"]{background:var(--ok-bg);color:var(--ok)}
.rl-root .rlf-status-text{flex:1 1 160px;min-width:0;margin:0}
.rl-root .rlf-list{list-style:none;margin:0;padding:0}
.rl-root .rlf-row{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:12px 18px;border-top:1px solid var(--rule);background:var(--panel)}
.rl-root button.rlf-seek{flex:1 1 auto;min-width:0;display:grid;gap:2px;padding:0;border:0;background:none;text-align:left;color:var(--ink);cursor:pointer;font-family:var(--f-ui)}
.rl-root button.rlf-seek:hover .rlf-row-title{color:var(--ac-soft)}
.rl-root button.rlf-seek:focus-visible{outline:2px solid var(--ac);outline-offset:2px;border-radius:var(--r-xs)}
.rl-root .rlf-row-title{display:block;color:var(--ink);font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.rl-root .rlf-row-why{display:block;color:var(--ink-3);overflow-wrap:anywhere}
.rl-root .rlf-row-static{flex:1 1 auto;min-width:0;display:grid;gap:2px}
.rl-root .rlf-row-acts{display:flex;align-items:center;gap:8px;flex:0 0 auto;flex-wrap:wrap;justify-content:flex-end}
.rl-root button.rlf-btn{display:inline-flex;align-items:center;justify-content:center;min-height:32px;padding:5px 11px;border-radius:var(--r-md);border:1px solid var(--rule-2);background:var(--panel);color:var(--ink-2);font-family:var(--f-ui);font-size:var(--ty-note-size);font-weight:var(--ty-note-weight);line-height:var(--ty-note-lh);white-space:nowrap;box-shadow:none;cursor:pointer}
.rl-root button.rlf-btn:hover:not(:disabled){border-color:var(--ac-2);background:var(--panel-2)}
.rl-root button.rlf-btn[aria-pressed="true"],.rl-root button.rlf-btn.is-active{border-color:var(--ac);background:var(--ac-bg);color:var(--ac-soft);font-weight:600}
.rl-root button.rlf-btn:disabled{opacity:.5;cursor:not-allowed}
.rl-root .rlf-empty{margin:0;padding:4px 18px 16px;color:var(--ink-3)}
.rl-root .rlf-changed{margin-top:16px;padding:18px 20px 20px;display:grid;gap:4px}
.rl-root .rlf-changed h2{margin:0;color:var(--ink)}
.rl-root .rlf-changed-note{margin:0;color:var(--ink-3)}
.rl-root .rlf-changed-note.ty-body{color:var(--ink)}
.rl-root .rlf-diff-list{list-style:none;margin:6px 0 0;padding:0;display:grid;gap:8px}
.rl-root .rlf-diff-item{padding:9px 11px;border-radius:var(--r-md);background:var(--panel-2);border:1px solid var(--rule);display:grid;gap:4px;min-width:0}
.rl-root .rlf-diff-meta{display:flex;align-items:center;gap:6px}
.rl-root .rlf-diff-no{color:var(--ink-4);font-variant-numeric:tabular-nums}
.rl-root .rlf-diff-tag{display:inline-flex;align-items:center;padding:1px 7px;border-radius:var(--r-pill);background:var(--raise);color:var(--ink-2)}
.rl-root .rlf-diff-tag.is-add{background:var(--ok-bg);color:var(--ok)}
.rl-root .rlf-diff-tag.is-drop{background:var(--cut-bg);color:var(--cut)}
.rl-root .rlf-del{color:var(--ink-3);text-decoration:line-through;overflow-wrap:anywhere}
.rl-root .rlf-now{color:var(--ink);overflow-wrap:anywhere}
.rl-root .rlf-changed-acts{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:6px}
.rl-root .rlf-changed-err{margin:6px 0 0;padding:8px 10px;border-radius:var(--r-md);background:var(--cut-bg);color:var(--cut);display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
dialog.desk-sheet:has(.rlf-sheet-body){inset:0;margin:auto;width:min(460px,calc(100vw - 32px));max-width:none;height:fit-content;max-height:calc(100dvh - 32px);border:0;border-radius:16px;padding:20px 22px;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal);overflow:hidden}
dialog.desk-sheet[open]:has(.rlf-sheet-body){display:flex;flex-direction:column}
dialog.desk-sheet:has(.rlf-sheet-body)>header{flex:0 0 auto;margin-bottom:14px}
dialog.desk-sheet:has(.rlf-sheet-body)>header h2{margin:0}
dialog.desk-sheet:has(.rlf-sheet-body)>header .icon-button{min-width:34px;min-height:34px;border:0;border-radius:var(--r-md);background:none;color:var(--ink-2);font-size:20px;line-height:1;cursor:pointer}
dialog.desk-sheet:has(.rlf-sheet-body)>div{flex:1 1 auto;min-height:0;display:flex;flex-direction:column;overflow:hidden}
dialog.desk-sheet:has(.rlf-all-body){width:min(620px,calc(100vw - 32px));height:min(82dvh,680px);max-height:calc(100dvh - 32px)}
dialog.desk-sheet .rlf-sheet-body{display:flex;flex-direction:column;gap:12px;min-height:0;flex:1 1 auto;overflow:hidden}
dialog.desk-sheet .rlf-pass-card{border:1px solid var(--rule);border-radius:12px;padding:12px 14px;background:var(--panel-2);display:grid;gap:8px}
dialog.desk-sheet .rlf-pass-card.is-current{border-color:var(--ac-2);background:var(--ac-bg)}
dialog.desk-sheet .rlf-pass-head{display:flex;align-items:center;justify-content:space-between;gap:8px}
dialog.desk-sheet .rlf-pass-badge{padding:2px 8px;border-radius:var(--r-pill);background:var(--panel);color:var(--ac-soft);border:1px solid var(--ac-2)}
dialog.desk-sheet .rlf-pass-text{margin:0;color:var(--ink);overflow-wrap:anywhere}
dialog.desk-sheet .rlf-pass-foot{display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap;padding-top:4px}
dialog.desk-sheet .rlf-sheet-note{margin:0;color:var(--ink-3)}
dialog.desk-sheet .rlf-filter-bar{display:flex;align-items:center;gap:6px;flex-wrap:wrap;flex:0 0 auto}
dialog.desk-sheet button.rlf-filter-btn{min-height:32px;padding:4px 11px;border-radius:999px;border:1px solid var(--rule-2);background:var(--panel);color:var(--ink-2);cursor:pointer;font-family:var(--f-ui);white-space:nowrap}
dialog.desk-sheet button.rlf-filter-btn[aria-pressed="true"]{border-color:var(--ac);background:var(--ac-bg);color:var(--ac-soft);font-weight:600}
dialog.desk-sheet .rlf-all-list{list-style:none;margin:0;padding:0;flex:1 1 auto;min-height:0;overflow-y:auto;overscroll-behavior:contain;border:1px solid var(--rule);border-radius:12px;background:var(--panel)}
dialog.desk-sheet .rlf-all-row{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 12px;border-top:1px solid var(--rule)}
dialog.desk-sheet .rlf-all-row:first-child{border-top:0}
dialog.desk-sheet .rlf-all-main{flex:1 1 auto;min-width:0;display:grid;gap:2px}
dialog.desk-sheet .rlf-all-top{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
dialog.desk-sheet .rlf-kind{padding:1px 7px;border-radius:var(--r-pill);background:var(--raise);color:var(--ink-2);white-space:nowrap}
dialog.desk-sheet .rlf-all-time{color:var(--ink-3);font-variant-numeric:tabular-nums}
dialog.desk-sheet .rlf-all-text{color:var(--ink);overflow-wrap:anywhere}
dialog.desk-sheet .rlf-all-state{color:var(--ink-3)}
dialog.desk-sheet .rlf-all-acts{display:flex;align-items:center;gap:5px;flex:0 0 auto;flex-wrap:wrap;justify-content:flex-end}
dialog.desk-sheet button.rlf-btn{min-height:30px;padding:4px 9px;border-radius:9px;border:1px solid var(--rule-2);background:var(--panel);color:var(--ink);font-family:var(--f-ui);font-size:var(--ty-note-size);font-weight:500;line-height:1.25;white-space:nowrap;box-shadow:none;cursor:pointer}
dialog.desk-sheet button.rlf-btn[aria-pressed="true"],dialog.desk-sheet button.rlf-btn.is-active{border-color:var(--ac);background:var(--ac-bg);color:var(--ac-soft);font-weight:600}
dialog.desk-sheet .rlf-all-empty{margin:0;padding:24px 12px;text-align:center;color:var(--ink-3)}
@media (max-width:860px){
  .rl-root .rl-listen-slot{display:contents}
  .rl-root [data-design-id="relay-listen"]{order:2}
  .rl-root [data-design-id="relay-changed"]{order:4;margin-top:0}
  .rl-root .rlf-readonly-note{padding:0 18px 10px}
  .rl-root .rlf-row{flex-wrap:wrap;gap:8px 12px}
  /* Keep draft 32px drawn height while expanding mobile tap area above 40px. */
  .rl-root button.rlf-btn{position:relative}
  .rl-root button.rlf-btn::after{content:"";position:absolute;inset:-6px 0}
  dialog.desk-sheet:has(.rlf-sheet-body){width:calc(100vw - 16px);padding:16px;border-radius:16px;max-height:calc(100dvh - 24px)}
  dialog.desk-sheet:has(.rlf-all-body){width:100vw;height:90dvh;max-height:90dvh;inset:auto 0 0 0;border-radius:16px 16px 0 0}
  dialog.desk-sheet .rlf-all-row{flex-wrap:wrap}
  dialog.desk-sheet .rlf-all-acts{flex:1 1 100%;justify-content:flex-end}
  dialog.desk-sheet button.rlf-btn{min-height:34px;padding:5px 11px}
}
`;

let styleSheet = null;
function ensureStyles() {
  if (typeof document === 'undefined' || !('adoptedStyleSheets' in document)) return;
  if (!styleSheet) {
    styleSheet = new CSSStyleSheet();
    styleSheet.replaceSync(STYLES);
  }
  if (!document.adoptedStyleSheets.includes(styleSheet)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, styleSheet];
  }
}

const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, ch =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));

function formatClock(rawSeconds) {
  const sec = Math.max(0, Math.round(Number(rawSeconds) || 0));
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, '0')}`;
}

function safeHttpsUrl(value) {
  if (typeof value !== 'string' || !value.startsWith('https://')) return '';
  try {
    const parsed = new URL(value);
    return parsed.protocol === 'https:' ? parsed.href : '';
  } catch {
    return '';
  }
}

function errorText(error) {
  const code = error?.code;
  switch (code) {
    case 'already_refining':
      return '已经打开精修了，剪点在 Concat 里改';
    case 'desk_must_resend':
      return '已经打开精修了。要按新稿剪，请在策划台再交一次';
    case 'stale_binding':
    case 'identity_stale':
      return '策划台又交了一次，请重新打开这一页';
    case 'version_changed':
      return '版次已经变了，已重新读取，点再试一次';
    case 'already_running':
      return '上一轮还在重剪，等剪完再试一次';
    case 'cut_unknown':
      return '找不到这一处剪点，请刷新后再试';
    case 'offline':
      return '制作台连不上了，选的还在';
    case 'timeout':
      return '等了太久没收到回话，选的还在';
    default: {
      const told = typeof error?.told === 'string' ? error.told.trim() : '';
      return told || '没发成，选的还在，再试一次';
    }
  }
}

function formatListenHeadline(item) {
  const kind = item?.kind || '';
  const raw = String(item?.text ?? '').trim();
  const time = formatClock(item?.firstAt ?? item?.at ?? 0);
  if (kind === 'filler') {
    if (!raw) return `${time} 口水词`;
    const label = raw.startsWith('「') ? raw : `「${raw}」`;
    return `${time}${label}`;
  }
  if (kind === 'tail') return `${time} ${raw || '句尾有点急'}`;
  if (kind === 'retake') return `${time} ${raw || '讲错了重说'}`;
  if (kind === 'fast') return `${time} ${raw || '语速有点快'}`;
  if (kind === 'choppy') return `${time} ${raw || '切得有点碎'}`;
  if (kind === 'missed') return raw ? `${raw}` : '稿子和说的对不上';
  return `${time} ${raw || KIND_LABELS[kind] || '需要听一下'}`;
}

function cutDisplayText(cut) {
  const raw = String(cut?.text ?? '').trim();
  if (raw) return raw;
  if (cut?.kind === 'pause') {
    const dur = Math.max(0, Number(cut.end) - Number(cut.start));
    return dur > 0 ? `停顿 ${dur.toFixed(1)} 秒` : '停顿';
  }
  return KIND_LABELS[cut?.kind] || '剪点';
}

function cutStateLabel(cut, decision) {
  if (decision === 'longer') return '放长 0.2 秒';
  if (decision === 'cut') return '已去掉';
  if (decision === 'keep') return '留着';
  return cut?.state === 'cut' ? '已去掉' : '留着';
}

export async function mount(ctx) {
  ensureStyles();
  const host = ctx.root;
  const relay = ctx.relay;
  if (!relay || typeof relay.data !== 'function') {
    return () => {};
  }

  let disposed = false;
  let currentData = relay.data();
  let debounceTimer = null;
  let flushing = false;
  let flushedOnLeave = false;
  let diffExpanded = false;

  // Choice layers (highest priority first): pending -> failed -> inFlight -> submitted -> server item.chosen
  const pendingChoices = new Map();
  const failedChoices = new Map();
  let inFlight = null; // {items: Map, version, count}
  let submitted = null; // {items: Map, version, count}
  let cutsError = '';
  let recutBusy = false;
  let recutError = '';
  let listenSig = '';
  let changedSig = '';
  let openAllRefresh = null;

  const listenCard = document.createElement('section');
  listenCard.className = 'rlf-card';
  listenCard.dataset.designId = 'relay-listen';
  listenCard.hidden = true;

  const changedCard = document.createElement('section');
  changedCard.className = 'rlf-card rlf-changed';
  changedCard.dataset.designId = 'relay-changed';
  changedCard.hidden = true;

  host.replaceChildren(listenCard, changedCard);

  const isReadonly = data => Boolean(data && READONLY_STATES.has(data.state));

  const shouldShowCards = data => {
    if (!data || !VISIBLE_STATES.has(data.state)) return false;
    return Boolean(
      data.first
      || (Array.isArray(data.listen) && data.listen.length > 0)
      || (Array.isArray(data.cuts) && data.cuts.length > 0)
      || data.script?.changed
      || ['ready', 'refining', 'expired'].includes(data.state),
    );
  };

  const effectiveDecision = (id, serverChosen = null) => {
    if (pendingChoices.has(id)) return pendingChoices.get(id);
    if (failedChoices.has(id)) return failedChoices.get(id);
    if (inFlight?.items.has(id)) return inFlight.items.get(id);
    if (submitted?.items.has(id)) return submitted.items.get(id);
    return serverChosen ?? null;
  };

  const retakePassKeeping = item => {
    const dec = effectiveDecision(item.id, item.chosen);
    if (dec === 'keep') return 1;
    if (dec === 'cut') return 2;
    return item.state === 'kept' ? 1 : 2;
  };

  const playTimeline = (sec, {video = false, end = null} = {}) => {
    if (video) {
      const target = Math.max(0, (Number(sec) || 0) - 1);
      relay.player?.seek?.(target);
      const vid = document.querySelector('[data-rl-player] video');
      if (vid && vid.getAttribute('src') && vid.paused) {
        vid.play().catch(() => {});
      }
      return;
    }
    relay.player?.playSound?.(Math.max(0, Number(sec) || 0), end != null ? Number(end) : null);
  };

  const clearDebounce = () => {
    if (debounceTimer != null) {
      clearTimeout(debounceTimer);
      debounceTimer = null;
    }
  };

  const scheduleFlush = () => {
    clearDebounce();
    if (disposed || pendingChoices.size === 0) return;
    debounceTimer = setTimeout(() => {
      debounceTimer = null;
      flushCuts();
    }, DEBOUNCE_MS);
  };

  const queueDecision = (itemId, action, serverChosen = null) => {
    if (!currentData || isReadonly(currentData)) return;
    if (serverChosen != null && action === serverChosen && !failedChoices.has(itemId) && !inFlight?.items.has(itemId) && !submitted?.items.has(itemId)) {
      pendingChoices.delete(itemId);
    } else {
      pendingChoices.set(itemId, action);
    }
    // Keep failed choices intact until retry succeeds, except overwrite if user picks a new choice for same id.
    if (failedChoices.has(itemId)) {
      failedChoices.delete(itemId);
    }
    renderListen(currentData);
    openAllRefresh?.();
    if (pendingChoices.size > 0 && !flushing && currentData.state !== 'building') {
      scheduleFlush();
    } else if (pendingChoices.size === 0 && failedChoices.size === 0) {
      clearDebounce();
    }
  };

  const flushCuts = async ({keepalive = false, forceRetry = false} = {}) => {
    clearDebounce();
    if (!currentData?.runId || isReadonly(currentData)) return;
    if (flushing && !keepalive) return;

    const batchMap = new Map();
    if (forceRetry) {
      for (const [k, v] of failedChoices) batchMap.set(k, v);
    }
    for (const [k, v] of pendingChoices) batchMap.set(k, v);
    if (batchMap.size === 0) return;

    if (keepalive && flushedOnLeave && !forceRetry) return;
    if (keepalive) flushedOnLeave = true;

    for (const k of batchMap.keys()) {
      pendingChoices.delete(k);
      failedChoices.delete(k);
    }
    const items = [...batchMap.entries()].map(([id, doVal]) => ({id, do: doVal}));
    const sendVersion = Number(currentData.version) || 1;
    inFlight = {items: batchMap, version: sendVersion, count: items.length};
    cutsError = '';
    flushing = true;
    if (!disposed) renderListen(currentData);
    openAllRefresh?.();

    try {
      const res = await relay.act(
        'speech.cuts',
        {projectId: ctx.projectId, runId: currentData.runId, version: sendVersion, items},
        keepalive ? {keepalive: true} : undefined,
      );
      const nextData = res?.data ?? res;
      submitted = {
        items: new Map(batchMap),
        version: sendVersion,
        count: items.length,
      };
      inFlight = null;
      flushing = false;
      if (!disposed) {
        if (nextData && typeof nextData === 'object' && (Number(nextData.version) || 0) >= (Number(currentData?.version) || 0)) {
          currentData = nextData;
        }
        renderListen(currentData);
        renderChanged(currentData);
        openAllRefresh?.();
        relay.reload?.();
      }
    } catch (error) {
      for (const [k, v] of batchMap) {
        if (!pendingChoices.has(k)) failedChoices.set(k, v);
      }
      inFlight = null;
      flushing = false;
      cutsError = errorText(error);
      if (!disposed) {
        renderListen(currentData);
        openAllRefresh?.();
        if (error?.code === 'version_changed') {
          relay.reload?.();
        }
      }
    }
  };

  const openTwiceSheet = (item, trigger) => {
    const body = document.createElement('div');
    body.className = 'rlf-sheet-body';
    const readonly = isReadonly(currentData);
    const keeping = retakePassKeeping(item);
    const firstDur = Math.max(0.2, (Number(item.end) || 0) - (Number(item.start) || 0));
    const again = item.again || {at: item.at, start: item.start, end: item.end, takeNo: item.takeNo};
    const secondDur = Math.max(0.2, (Number(again.end) || 0) - (Number(again.start) || 0));
    const passText = item.text ? escapeHtml(item.text) : '重说的这一句';

    body.innerHTML =
      `<div class="rlf-pass-card${keeping === 1 ? ' is-current' : ''}">` +
      `<div class="rlf-pass-head"><strong class="ty-row-title">第一遍 · ${escapeHtml(formatClock(item.at))}</strong>` +
      `${keeping === 1 ? '<span class="rlf-pass-badge ty-label">当前留着</span>' : ''}</div>` +
      `<p class="rlf-pass-text ty-body">${passText}</p>` +
      `<div><button type="button" class="rlf-btn" data-rlf-play="1">播放第一遍</button></div></div>` +
      `<div class="rlf-pass-card${keeping === 2 ? ' is-current' : ''}">` +
      `<div class="rlf-pass-head"><strong class="ty-row-title">第二遍 · ${escapeHtml(formatClock(again.at))}</strong>` +
      `${keeping === 2 ? '<span class="rlf-pass-badge ty-label">当前留着</span>' : ''}</div>` +
      `<p class="rlf-pass-text ty-body">${passText}</p>` +
      `<div><button type="button" class="rlf-btn" data-rlf-play="2">播放第二遍</button></div></div>` +
      (readonly
        ? `<p class="rlf-sheet-note ty-note">剪点在 Concat 里改</p>`
        : `<div class="rlf-pass-foot">` +
          `<button type="button" class="rlf-btn${keeping === 1 ? ' is-active' : ''}" data-rlf-pick="keep" aria-pressed="${keeping === 1}">用第一遍</button>` +
          `<button type="button" class="rlf-btn${keeping === 2 ? ' is-active' : ''}" data-rlf-pick="cut" aria-pressed="${keeping === 2}">用第二遍</button>` +
          `</div>`);

    const dlg = sheet({title: '听两遍', body, trigger});
    body.querySelector('[data-rlf-play="1"]').onclick = () => playTimeline(item.at, {end: (Number(item.at) || 0) + firstDur});
    body.querySelector('[data-rlf-play="2"]').onclick = () => playTimeline(again.at, {end: (Number(again.at) || 0) + secondDur});
    if (!readonly) {
      body.querySelector('[data-rlf-pick="keep"]').onclick = () => {
        queueDecision(item.id, 'keep', item.chosen);
        dlg.close();
      };
      body.querySelector('[data-rlf-pick="cut"]').onclick = () => {
        queueDecision(item.id, 'cut', item.chosen);
        dlg.close();
      };
    }
  };

  const openAllSheet = trigger => {
    const body = document.createElement('div');
    body.className = 'rlf-sheet-body rlf-all-body';
    let filter = 'all';

    const filterBar = document.createElement('div');
    filterBar.className = 'rlf-filter-bar';
    const readonlyNote = document.createElement('p');
    readonlyNote.className = 'rlf-sheet-note ty-note';
    readonlyNote.textContent = '剪点在 Concat 里改';
    const listEl = document.createElement('ul');
    listEl.className = 'rlf-all-list';
    body.append(filterBar, readonlyNote, listEl);

    const renderList = () => {
      const data = currentData || {};
      const cuts = Array.isArray(data.cuts) ? data.cuts : [];
      const readonly = isReadonly(data);
      readonlyNote.hidden = !readonly;

      const counts = {all: cuts.length, pause: 0, retake: 0, filler: 0};
      for (const c of cuts) {
        if (c.kind === 'pause' || c.kind === 'retake' || c.kind === 'filler') counts[c.kind]++;
      }
      const tabs = [
        ['all', '全部', counts.all],
        ['pause', '停顿', counts.pause],
        ['retake', '重说', counts.retake],
        ['filler', '口水词', counts.filler],
      ];
      filterBar.innerHTML = tabs
        .map(([key, label, n]) => `<button type="button" class="rlf-filter-btn ty-note" data-rlf-filter="${key}" aria-pressed="${filter === key}">${label} ${n}</button>`)
        .join('');

      const shown = filter === 'all' ? cuts : cuts.filter(c => c.kind === filter);
      if (!shown.length) {
        listEl.innerHTML = `<li class="rlf-all-empty ty-note">这一类没有剪点</li>`;
        return;
      }
      const htmlParts = new Array(shown.length);
      for (let i = 0; i < shown.length; i++) {
        const c = shown[i];
        const dec = effectiveDecision(c.id, null);
        const effCut = dec === 'cut' || (dec == null && c.state === 'cut');
        const effKeep = dec === 'keep' || (dec == null && c.state === 'kept');
        const effLonger = dec === 'longer';
        const kindLabel = KIND_LABELS[c.kind] || '剪点';
        const longerBtn = !readonly && c.kind === 'pause'
          ? `<button type="button" class="rlf-btn${effLonger ? ' is-active' : ''}" data-rlf-do="longer" data-id="${escapeHtml(c.id)}" aria-pressed="${effLonger}">放长一点</button>`
          : '';
        const mutBtns = readonly ? '' :
          `<button type="button" class="rlf-btn${effCut ? ' is-active' : ''}" data-rlf-do="cut" data-id="${escapeHtml(c.id)}" aria-pressed="${effCut}">去掉</button>` +
          `<button type="button" class="rlf-btn${effKeep ? ' is-active' : ''}" data-rlf-do="keep" data-id="${escapeHtml(c.id)}" aria-pressed="${effKeep}">留着</button>` +
          longerBtn;
        htmlParts[i] =
          `<li class="rlf-all-row">` +
          `<div class="rlf-all-main">` +
          `<div class="rlf-all-top">` +
          `<span class="rlf-kind ty-label">${escapeHtml(kindLabel)}</span>` +
          `<span class="rlf-all-time ty-note">${escapeHtml(formatClock(c.at))}</span>` +
          `<span class="rlf-all-state ty-note">${escapeHtml(cutStateLabel(c, dec))}</span>` +
          `</div>` +
          `<span class="rlf-all-text ty-body">${escapeHtml(cutDisplayText(c))}</span>` +
          `</div>` +
          `<div class="rlf-all-acts">` +
          `<button type="button" class="rlf-btn" data-rlf-audition="${escapeHtml(c.id)}">试听</button>` +
          mutBtns +
          `</div></li>`;
      }
      listEl.innerHTML = htmlParts.join('');
    };

    filterBar.addEventListener('click', ev => {
      const btn = ev.target?.closest?.('[data-rlf-filter]');
      if (!btn) return;
      filter = btn.dataset.rlfFilter;
      renderList();
    });

    listEl.addEventListener('click', ev => {
      const audBtn = ev.target?.closest?.('[data-rlf-audition]');
      if (audBtn) {
        const cut = (currentData?.cuts || []).find(c => c.id === audBtn.dataset.rlfAudition);
        if (cut) {
          const start = Math.max(0, (Number(cut.at) || 0) - 0.3);
          const dur = Math.max(0.4, (Number(cut.end) || 0) - (Number(cut.start) || 0));
          playTimeline(start, {end: (Number(cut.at) || 0) + dur + 0.3});
        }
        return;
      }
      const doBtn = ev.target?.closest?.('[data-rlf-do]');
      if (doBtn) {
        queueDecision(doBtn.dataset.id, doBtn.dataset.rlfDo, null);
      }
    });

    renderList();
    openAllRefresh = renderList;
    sheet({
      title: '全部剪点',
      body,
      trigger,
      onClose: () => {
        openAllRefresh = null;
        if (trigger?.isConnected) trigger.focus({preventScroll: true});
      },
    });
  };

  const renderListen = data => {
    if (!shouldShowCards(data)) {
      listenCard.hidden = true;
      listenSig = '';
      return;
    }
    listenCard.hidden = false;
    const listen = Array.isArray(data.listen) ? data.listen : [];
    const cuts = Array.isArray(data.cuts) ? data.cuts : [];
    const handledCount = Number(data.handledCount) || 0;
    const readonly = isReadonly(data);
    const title = listen.length > 0 ? `要你听一下的 ${listen.length} 处` : '没有要你听的';

    // Determine status banner.
    let statusTone = '';
    let statusText = '';
    let statusRetry = false;
    if (cutsError && failedChoices.size > 0) {
      statusTone = 'cut';
      statusText = cutsError;
      statusRetry = true;
    } else if (flushing && inFlight) {
      statusTone = '';
      statusText = `你改了 ${inFlight.count} 处，正在重剪`;
    } else if (data.state === 'building') {
      const cnt = submitted?.count || Number(data.pendingCount) || 0;
      statusTone = '';
      statusText = cnt > 0 ? `你改了 ${cnt} 处，正在重剪` : '正在重剪';
    } else if (pendingChoices.size > 0) {
      statusTone = '';
      statusText = `已选 ${pendingChoices.size} 处，马上重剪`;
    }

    const rowStates = listen.map(item => [
      item.id, item.kind, item.firstAt, item.at, item.text, item.why,
      item.state, item.chosen, effectiveDecision(item.id, item.chosen),
      Array.isArray(item.actions) ? item.actions.join(',') : '',
    ]);
    const sig = JSON.stringify({
      title, readonly, handledCount, cutsLen: cuts.length,
      statusTone, statusText, statusRetry, rowStates,
    });
    if (sig === listenSig) return;
    listenSig = sig;

    const showHandledRow = handledCount > 0 || cuts.length > 0;
    const handledN = handledCount > 0 ? handledCount : cuts.length;

    const rowsHtml = listen.map(item => {
      const headline = formatListenHeadline(item);
      const dec = effectiveDecision(item.id, item.chosen);
      const actions = readonly ? [] : (Array.isArray(item.actions) ? item.actions.filter(a => a in ACTION_LABELS) : []);
      const actsHtml = actions.length
        ? `<div class="rlf-row-acts">${actions.map(act => {
          const isActive = act === 'twice' ? false : dec === act;
          const pressedAttr = act === 'twice' ? '' : ` aria-pressed="${isActive}"`;
          return `<button type="button" class="rlf-btn${isActive ? ' is-active' : ''}" data-rlf-act="${act}" data-id="${escapeHtml(item.id)}"${pressedAttr}>${ACTION_LABELS[act]}</button>`;
        }).join('')}</div>`
        : '';
      return `<li class="rlf-row">` +
        `<button type="button" class="rlf-seek" data-rlf-seek="${escapeHtml(item.id)}">` +
        `<span class="rlf-row-title ty-row-title">${escapeHtml(headline)}</span>` +
        `<span class="rlf-row-why ty-note">${escapeHtml(item.why || '')}</span>` +
        `</button>${actsHtml}</li>`;
    }).join('');

    const handledHtml = showHandledRow
      ? `<li class="rlf-row">` +
        `<div class="rlf-row-static">` +
        `<span class="rlf-row-title ty-row-title">其余 ${handledN} 处已处理</span>` +
        `<span class="rlf-row-why ty-note">能逐处试听、留着或去掉</span>` +
        `</div>` +
        `<div class="rlf-row-acts"><button type="button" class="rlf-btn" data-rlf-all="open">看全部</button></div>` +
        `</li>`
      : '';

    const statusHtml = statusText
      ? `<div class="rlf-status" data-tone="${statusTone}" role="${statusTone === 'cut' ? 'alert' : 'status'}">` +
        `<p class="rlf-status-text ty-note">${escapeHtml(statusText)}</p>` +
        (statusRetry ? `<button type="button" class="rlf-btn" data-rlf-retry="cuts">再试一次</button>` : '') +
        `</div>`
      : '';

    const readonlyHtml = readonly
      ? `<p class="rlf-readonly-note ty-note">剪点在 Concat 里改</p>`
      : '';

    const listBody = (rowsHtml || handledHtml)
      ? `<ul class="rlf-list">${rowsHtml}${handledHtml}</ul>`
      : `<p class="rlf-empty ty-note">每一处都处理好了</p>`;

    listenCard.innerHTML =
      `<div class="rlf-head"><h2 class="sec-title ty-section-title">${escapeHtml(title)}</h2></div>` +
      readonlyHtml +
      listBody +
      statusHtml;
  };

  listenCard.addEventListener('click', ev => {
    const seekBtn = ev.target?.closest?.('[data-rlf-seek]');
    if (seekBtn) {
      const item = (currentData?.listen || []).find(r => r.id === seekBtn.dataset.rlfSeek);
      if (item) playTimeline(item.firstAt ?? item.at ?? 0, {video: true});
      return;
    }
    const actBtn = ev.target?.closest?.('[data-rlf-act]');
    if (actBtn) {
      const item = (currentData?.listen || []).find(r => r.id === actBtn.dataset.id);
      if (!item) return;
      const action = actBtn.dataset.rlfAct;
      if (action === 'twice') {
        openTwiceSheet(item, actBtn);
      } else {
        queueDecision(item.id, action, item.chosen);
      }
      return;
    }
    const allBtn = ev.target?.closest?.('[data-rlf-all]');
    if (allBtn) {
      openAllSheet(allBtn);
      return;
    }
    const retryBtn = ev.target?.closest?.('[data-rlf-retry]');
    if (retryBtn) {
      flushCuts({forceRetry: true});
    }
  });

  const doRecut = async () => {
    if (recutBusy || !currentData?.runId) return;
    recutBusy = true;
    recutError = '';
    renderChanged(currentData);
    try {
      const res = await relay.act('speech.recut', {projectId: ctx.projectId, runId: currentData.runId});
      const nextData = res?.data ?? res;
      if (nextData && typeof nextData === 'object' && (Number(nextData.version) || 0) >= (Number(currentData?.version) || 0)) {
        currentData = nextData;
      }
      recutBusy = false;
      renderListen(currentData);
      renderChanged(currentData);
      relay.reload?.();
    } catch (error) {
      recutBusy = false;
      recutError = errorText(error);
      renderChanged(currentData);
    }
  };

  const renderChanged = data => {
    if (!shouldShowCards(data)) {
      changedCard.hidden = true;
      changedSig = '';
      return;
    }
    changedCard.hidden = false;
    const isDesk = data.line === 'desk';
    const changed = data.script?.changed || null;
    const readonly = isReadonly(data);
    const sig = JSON.stringify({isDesk, changed, readonly, diffExpanded, recutBusy, recutError, openUrl: data.desk?.openUrl || ''});
    if (sig === changedSig) return;
    changedSig = sig;

    if (!changed) {
      changedCard.innerHTML =
        `<h2 class="sec-title ty-section-title">策划台又改稿了怎么办</h2>` +
        `<p class="rlf-changed-note ty-body">会列出改了哪几句，你的精修还在。</p>`;
      return;
    }

    const toVer = Number(changed.toVersion) || Number(data.script?.version) || 1;
    const lines = Array.isArray(changed.lines) ? changed.lines : [];
    const canRecut = Boolean(changed.canRecut) && !readonly;
    const heading = lines.length > 0
      ? `稿子到第 ${toVer} 版了，改了 ${lines.length} 句`
      : (isDesk ? `稿子到第 ${toVer} 版了` : '稿子改了');

    const visibleLines = diffExpanded || lines.length <= COLLAPSE_THRESHOLD
      ? lines
      : lines.slice(0, COLLAPSE_THRESHOLD);

    const diffHtml = visibleLines.length
      ? `<ul class="rlf-diff-list">${visibleLines.map(ln => {
        const no = ln.no != null ? `<span class="rlf-diff-no ty-label">第 ${escapeHtml(ln.no)} 句</span>` : '';
        if (ln.kind === 'add') {
          return `<li class="rlf-diff-item"><div class="rlf-diff-meta">${no}<span class="rlf-diff-tag is-add ty-label">多了一句</span></div>` +
            `<span class="rlf-now ty-body">${escapeHtml(ln.now || '')}</span></li>`;
        }
        if (ln.kind === 'drop') {
          return `<li class="rlf-diff-item"><div class="rlf-diff-meta">${no}<span class="rlf-diff-tag is-drop ty-label">删了一句</span></div>` +
            `<del class="rlf-del ty-note">${escapeHtml(ln.was || '')}</del></li>`;
        }
        return `<li class="rlf-diff-item"><div class="rlf-diff-meta">${no}</div>` +
          `<del class="rlf-del ty-note">${escapeHtml(ln.was || '')}</del>` +
          `<span class="rlf-now ty-body">${escapeHtml(ln.now || '')}</span></li>`;
      }).join('')}</ul>`
      : '';

    const moreBtn = lines.length > COLLAPSE_THRESHOLD
      ? `<button type="button" class="rlf-btn" data-rlf-diff-toggle="1">${diffExpanded ? '收起' : `展开其余 ${lines.length - COLLAPSE_THRESHOLD} 句`}</button>`
      : '';

    let hintHtml = '';
    let actionBtn = '';
    if (canRecut) {
      actionBtn = `<button type="button" class="rlf-btn" data-rlf-recut="1"${recutBusy ? ' disabled' : ''}>${recutBusy ? '正在提交…' : '按新稿重剪'}</button>`;
    } else if (isDesk) {
      hintHtml = `<p class="rlf-changed-note ty-note">请在策划台再交一次，现在的精修不会丢</p>`;
      actionBtn = `<button type="button" class="rlf-btn" data-rlf-desk="1">去策划台</button>`;
    } else {
      hintHtml = `<p class="rlf-changed-note ty-note">稿子改了</p>`;
    }

    const errHtml = recutError
      ? `<div class="rlf-changed-err" role="alert"><span class="ty-note">${escapeHtml(recutError)}</span>` +
        `<button type="button" class="rlf-btn" data-rlf-recut="1">再试一次</button></div>`
      : '';

    changedCard.innerHTML =
      `<h2 class="sec-title ty-section-title">${escapeHtml(heading)}</h2>` +
      diffHtml +
      hintHtml +
      ((moreBtn || actionBtn) ? `<div class="rlf-changed-acts">${actionBtn}${moreBtn}</div>` : '') +
      errHtml;
  };

  changedCard.addEventListener('click', ev => {
    const toggle = ev.target?.closest?.('[data-rlf-diff-toggle]');
    if (toggle) {
      diffExpanded = !diffExpanded;
      renderChanged(currentData);
      return;
    }
    const recutBtn = ev.target?.closest?.('[data-rlf-recut]');
    if (recutBtn) {
      doRecut();
      return;
    }
    const deskBtn = ev.target?.closest?.('[data-rlf-desk]');
    if (deskBtn) {
      const url = safeHttpsUrl(currentData?.desk?.openUrl);
      if (url && typeof window !== 'undefined' && typeof window.open === 'function') {
        window.open(url, '_blank', 'noopener,noreferrer');
      } else {
        ctx.go?.('settings');
      }
    }
  });

  const handleData = next => {
    if (!next || typeof next !== 'object' || disposed) return;
    const nextVer = Number(next.version) || 0;
    const curVer = Number(currentData?.version) || 0;
    if (curVer > 0 && nextVer < curVer) return;
    // Ignore stale ready polls at or below submitted.version while server rebuilds next version.
    if (submitted && next.state === 'ready' && nextVer <= submitted.version) {
      return;
    }
    currentData = next;
    if (submitted && (nextVer > submitted.version || ['failed', 'stopped', 'interrupted', 'refining', 'expired'].includes(next.state))) {
      submitted = null;
    }
    // If user queued follow-up edits while server was busy, flush once server leaves building.
    if (pendingChoices.size > 0 && !flushing && next.state !== 'building' && debounceTimer == null) {
      scheduleFlush();
    }
    renderListen(next);
    renderChanged(next);
    openAllRefresh?.();
  };

  const onPageHide = () => {
    if (pendingChoices.size > 0) flushCuts({keepalive: true});
  };
  if (typeof window !== 'undefined') {
    window.addEventListener('pagehide', onPageHide);
  }

  const unsub = relay.on(handleData);
  if (currentData) handleData(currentData);

  return () => {
    if (pendingChoices.size > 0) {
      flushCuts({keepalive: true});
    }
    disposed = true;
    clearDebounce();
    if (typeof window !== 'undefined') {
      window.removeEventListener('pagehide', onPageHide);
    }
    unsub?.();
  };
}

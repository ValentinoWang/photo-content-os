/* Spoken-relay page (S03b): header, steps, subheading, player, 170-bar waveform, and persistent slots. */
import {decideAsk} from '/ui/approval.js';
import {formatTime, run as deskRun, stateBlock as deskStateBlock} from '/ui/desk.js';
import {ensureStyles as ensureWorkframeStyles} from '/ui/workframe.js';

const ACTIVE_STATES = new Set(['sound', 'words', 'building', 'asking']);
const RECEIVING_POLL_MS = 1500;
const ACTIVE_POLL_MS = 2000;
const IDLE_POLL_MS = 20000;
const START_TIMEOUT_MS = 180000;
const BAR_COUNT = 170;
const SVG_NS = 'http://www.w3.org/2000/svg';

const DESK_STEP_TITLES = {
  sent: '交稿',
  received: '收稿',
  first: '出初版',
  refine: '精修',
  return: '交回',
  watch: '看片',
};

const LOCAL_STEP_TITLES = {
  script: '稿子',
  takes: '放原片',
  first: '出初版',
  refine: '精修',
  film: '成片',
};

const TAKE_STATE_LABELS = {
  todo: '还没轮到',
  sound: '在取',
  submitted: '在转',
  done: '取好了',
  unknown: '没收到回话',
  failed: '没取成',
};

const PLAY_SVG = '<svg class="rl-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>';
const PAUSE_SVG = '<svg class="rl-ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/></svg>';
const BARS_MINI_HTML = '<span class="wf-bars" aria-hidden="true">' + '<i></i>'.repeat(8) + '</span>';

const STYLES = `
#desk-page.rl-root{min-height:100dvh}
.rl-root{display:flex;flex-direction:column;width:100%;max-width:100%;min-width:0;color:var(--ink);font-family:var(--f-ui);overflow-wrap:anywhere}
.rl-root [hidden]{display:none!important}
.rl-root [data-slot]:empty{display:none;padding:0;margin:0;border:0;background:transparent;box-shadow:none}
.rl-root .rl-head{margin-bottom:20px}
.rl-root .rl-head .wf-crumb{margin:0 0 4px}
.rl-root .rl-head .wf-crumb>span.ty-note{color:var(--ink-3)}
.rl-root .rl-script-tag{display:inline-flex;align-items:center;padding:3px 8px;border:0;border-radius:99px;background:var(--ac-bg);color:var(--ac-soft);white-space:nowrap;cursor:pointer;font-family:var(--f-ui)}
.rl-root .rl-script-tag:hover{box-shadow:inset 0 0 0 1px var(--ac-2)}
.rl-root .rl-steps{margin-bottom:22px}
.rl-root .rl-banner{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin:0 0 14px;padding:10px 14px;border-radius:var(--r-md);border:1px solid var(--warn-line);background:var(--warn-bg);color:var(--warn)}
.rl-root .rl-banner[data-tone="cut"]{border-color:var(--cut-line);background:var(--cut-bg);color:var(--cut)}
.rl-root .rl-banner-copy{min-width:0;flex:1 1 200px}
.rl-root .rl-sub{display:flex;align-items:flex-end;justify-content:space-between;gap:12px 16px;flex-wrap:wrap;margin:0 0 20px}
.rl-root .rl-sub-copy{min-width:0;flex:1 1 260px;display:grid;gap:4px}
.rl-root .rl-sub-title{margin:0;color:var(--ink);font-size:var(--ty-secondary-page-title-size);font-weight:var(--ty-secondary-page-title-weight);line-height:var(--ty-secondary-page-title-lh)}
.rl-root .rl-sub-note{margin:0;color:var(--ink-3)}
.rl-root .rl-sub-note[data-tone="warn"]{color:var(--warn)}
.rl-root .rl-sub-note[data-tone="cut"]{color:var(--cut)}
.rl-root .rl-queue{display:inline-flex;align-items:center;justify-self:start;margin-top:4px;padding:2px 9px;border-radius:var(--r-pill);background:var(--ac-bg);color:var(--ac-soft)}
.rl-root .rl-sub-acts{display:flex;align-items:center;gap:8px;flex-wrap:wrap;flex:0 0 auto}
.rl-root .rl-sub-acts:empty{display:none}
.rl-root .rl-sub-sum{color:var(--ink-3);white-space:nowrap}
.rl-root .rl-sub-err{flex:1 1 100%;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-top:6px;padding:9px 12px;border-radius:var(--r-md);border:1px solid var(--cut-line);background:var(--cut-bg);color:var(--cut)}
.rl-root .rl-two-col{display:grid;grid-template-columns:minmax(0,1fr) 332px;gap:20px;align-items:start}
.rl-root .rl-media-col{display:grid;gap:16px;min-width:0}
.rl-root .rl-listen-slot{min-width:0}
.rl-root .rl-vid-card{position:relative;aspect-ratio:21/10;width:100%;border-radius:16px;overflow:hidden;background:var(--media-bg)}
.rl-root .rl-vid-card>video{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:block;background:var(--media-bg)}
.rl-root .rl-vid-card[data-playing="true"]>video{object-fit:contain}
.rl-root .rl-vid-badges{position:absolute;left:14px;top:14px;z-index:2;display:flex;align-items:center;gap:8px;flex-wrap:wrap;pointer-events:none}
.rl-root .rl-vid-pill{padding:3px 7px;border-radius:var(--r-sm);background:var(--media-scrim);color:var(--on-ac);font-variant-numeric:tabular-nums}
.rl-root .rl-vid-pill.is-busy{background:var(--warn-bg);color:var(--warn)}
.rl-root .rl-play-btn{position:absolute;inset:0;margin:auto;z-index:2;width:60px;height:60px;border:0;border-radius:50%;display:grid;place-items:center;background:color-mix(in srgb,var(--panel) 94%,transparent);color:var(--media-bg);cursor:pointer;transition:transform .15s,opacity .15s}
.rl-root .rl-play-btn .rl-ic{width:24px;height:24px;fill:currentColor;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;margin-left:4px}
.rl-root .rl-play-btn[data-playing="true"] .rl-ic{margin-left:0}
.rl-root .rl-play-btn[data-playing="true"]{opacity:0}
.rl-root .rl-vid-card:hover .rl-play-btn[data-playing="true"],.rl-root .rl-play-btn[data-playing="true"]:focus-visible{opacity:.92}
.rl-root .rl-vid-empty{position:absolute;inset:0;display:grid;place-items:center;color:var(--media-muted);padding:16px;text-align:center}
.rl-root .rl-vid-err{position:absolute;inset:0;z-index:3;display:grid;align-content:center;justify-items:center;gap:10px;padding:16px;text-align:center;background:var(--media-scrim);color:var(--on-ac)}
.rl-root .rl-vid-err .btn{color:var(--ink)}
.rl-root .rl-sound-card{width:100%;min-width:0;padding:14px 16px 12px;border-radius:16px;background:var(--media-bg);color:var(--media-muted)}
.rl-root .rl-bars-row{position:relative;display:flex;align-items:stretch;width:100%;height:72px;min-width:0}
.rl-root .rl-bars-svg{position:absolute;inset:0;width:100%;height:100%;display:block;pointer-events:none;overflow:visible}
.rl-root .rl-bars-svg rect{fill:var(--hi);transition:opacity .12s}
.rl-root .rl-bars-svg rect[data-cut="true"]{fill:#D9705C}
.rl-root .rl-bars-row[data-playing="true"] .rl-bars-svg rect[data-current="true"]{stroke:var(--on-ac);stroke-width:1.5;vector-effect:non-scaling-stroke}
.rl-root button.rl-bar{position:relative;z-index:1;flex:1 1 0;min-width:0;height:100%;padding:0;border:0;background:transparent;cursor:pointer;border-radius:2px}
.rl-root button.rl-bar:focus-visible{outline:2px solid var(--hi);outline-offset:1px;z-index:2}
.rl-root .rl-sound-foot{display:flex;align-items:center;justify-content:space-between;gap:8px 16px;flex-wrap:wrap;margin-top:8px}
.rl-root .rl-legend{display:flex;align-items:center;gap:16px;flex-wrap:wrap}
.rl-root .rl-leg{display:inline-flex;align-items:center;gap:6px;color:var(--media-muted)}
.rl-root .rl-sw{display:inline-block;width:12px;height:7px;border-radius:2px;background:var(--hi)}
.rl-root .rl-sw.is-cut{background:#D9705C}
.rl-root .rl-sound-hint{color:var(--media-muted)}
.rl-root .rl-sound-err{margin-top:8px;color:var(--warn-line)}
.rl-root .rl-card{background:var(--panel);border:1px solid var(--rule);border-radius:16px;box-shadow:var(--shadow-card);overflow:hidden}
.rl-root .rl-card-head{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:14px 18px;border-bottom:1px solid var(--rule)}
.rl-root .rl-card-head h2{margin:0}
.rl-root .rl-list{list-style:none;margin:0;padding:0}
.rl-root .rl-row{display:flex;align-items:center;gap:12px;padding:12px 18px;border-top:1px solid var(--rule);background:var(--panel)}
.rl-root .rl-row:first-child{border-top:0}
.rl-root .rl-row.is-bad{background:var(--cut-bg)}
.rl-root .rl-row.is-dragging{opacity:.55}
.rl-root .rl-row.is-over{box-shadow:inset 0 2px 0 var(--ac)}
.rl-root .rl-take-no{flex:0 0 28px;height:28px;border-radius:50%;display:grid;place-items:center;background:var(--raise);color:var(--ink-2)}
.rl-root .rl-row.is-bad .rl-take-no{background:var(--panel);color:var(--cut);border:1px solid var(--cut-line)}
.rl-root .rl-pick-check{width:18px;height:18px;flex:0 0 18px;accent-color:var(--ac);cursor:pointer}
.rl-root .rl-pick-thumb{width:56px;height:36px;flex:0 0 56px;border-radius:var(--r-sm);overflow:hidden;background:var(--raise);display:grid;place-items:center;color:var(--ink-3)}
.rl-root .rl-pick-thumb img{width:100%;height:100%;object-fit:cover;display:block}
.rl-root .rl-row-main{flex:1 1 auto;min-width:0;display:grid;gap:2px}
.rl-root .rl-row-name{color:var(--ink);overflow-wrap:anywhere}
.rl-root .rl-row-meta{color:var(--ink-3)}
.rl-root .rl-row-err{color:var(--cut)}
.rl-root .rl-row-state{flex:0 0 auto;padding:3px 9px;border-radius:var(--r-pill);background:var(--raise);color:var(--ink-3);white-space:nowrap}
.rl-root .rl-row-state[data-tone="ok"]{background:var(--ok-bg);color:var(--ok)}
.rl-root .rl-row-state[data-tone="ac"]{background:var(--ac-bg);color:var(--ac-soft)}
.rl-root .rl-row-state[data-tone="warn"]{background:var(--warn-bg);color:var(--warn)}
.rl-root .rl-row-state[data-tone="cut"]{background:var(--cut-bg);color:var(--cut)}
.rl-root .rl-move-acts{display:flex;align-items:center;gap:6px;flex:0 0 auto}
.rl-root .rl-drag-grip{cursor:grab;color:var(--ink-4);padding:2px 4px;user-select:none}
.rl-root .rl-empty-acts{display:flex;align-items:center;justify-content:center;gap:10px;flex-wrap:wrap;margin-top:0}
.rl-root .rl-empty-wrap{display:grid;justify-items:center;gap:8px;padding:12px 0}
.rl-root .rl-empty-wrap>.desk-state{padding-bottom:8px;margin-bottom:0;min-height:0}
.rl-root .rl-empty-wrap>.state{padding-bottom:8px;min-height:0}
.rl-root .rl-empty-wrap>[data-design-state]{padding-bottom:8px;min-height:0}
.rl-root .rl-bar-slot{margin-top:auto;padding-top:20px}
.rl-root .rl-bar-slot:has(.wf-dock){position:sticky;bottom:14px;z-index:5;min-height:0}
.rl-root .rl-bar-slot>.wf-dock{position:static;margin-top:0}
.rl-root .wf-dock-acts:empty{display:none}
dialog.rl-dialog{width:min(440px,calc(100vw - 32px));padding:22px 24px;border:0;border-radius:16px;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal)}
dialog.rl-dialog::backdrop{background:var(--scrim)}
dialog.rl-dialog h2{margin:0 0 8px}
dialog.rl-dialog p{margin:0 0 18px;color:var(--ink-2)}
dialog.rl-dialog .rl-nowrap{white-space:nowrap}
dialog.rl-dialog .rl-dialog-acts{display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap}
@media (hover:hover){
  .rl-root .rl-play-btn:hover{transform:scale(1.05)}
  .rl-root .rl-bars-svg rect[data-hover="true"]{opacity:.82}
}
@media (max-width:860px){
  #desk-page.rl-root{min-height:calc(100dvh - 68px - env(safe-area-inset-bottom))}
  .rl-root .rl-head{margin-bottom:16px}
  .rl-root .rl-script-tag{position:relative}
  .rl-root .rl-script-tag::after{content:"";position:absolute;left:0;right:0;top:50%;height:42px;transform:translateY(-50%)}
  .rl-root .rl-head .wf-acts{flex:0 0 auto}
  .rl-root .rl-steps{margin-bottom:22px}
  .rl-root .rl-sub{margin-bottom:16px}
  .rl-root .rl-two-col{display:flex;flex-direction:column;align-items:stretch;gap:20px}
  .rl-root .rl-media-col{display:contents}
  .rl-root .rl-vid-card{order:1}
  .rl-root .rl-listen-slot{order:2}
  .rl-root .rl-sound-card{order:3;padding:14px 16px 12px}
  .rl-root .rl-bars-row{height:72px}
  .rl-root .rl-sound-foot{flex-direction:column;align-items:flex-start;gap:6px;margin-top:8px}
  .rl-root .rl-sub-acts{width:100%;justify-content:flex-start}
  .rl-root .rl-sub-acts .btn{min-height:40px}
  .rl-root .rl-row{flex-wrap:wrap;padding:12px 14px;gap:8px 10px}
  .rl-root .rl-drag-grip{display:none}
  .rl-root .rl-move-acts{flex:0 0 100%;justify-content:flex-end}
  .rl-root .rl-move-acts .btn{min-height:36px;padding:6px 10px}
  .rl-root .rl-bar-slot{margin-top:auto;padding-top:20px}
  .rl-root .rl-bar-slot:has(.wf-dock){bottom:calc(66px + env(safe-area-inset-bottom))}
  .rl-root .wf-dock-acts:has(.wf-btn:nth-child(3)) .wf-pri{flex:1 0 100%}
}
`;

let styleSheet = null;
function ensureStyles() {
  ensureWorkframeStyles();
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

const safeLocalUrl = value => (typeof value === 'string' && /^\/(?![\\/])/.test(value) ? value : '');

function safeHttpsUrl(value) {
  if (typeof value !== 'string' || !value.startsWith('https://')) return '';
  try {
    const parsed = new URL(value);
    return parsed.protocol === 'https:' ? parsed.href : '';
  } catch {
    return '';
  }
}

function goPlanningDesk(ctx, data) {
  const url = safeHttpsUrl(data?.desk?.openUrl);
  if (url && typeof window !== 'undefined' && typeof window.open === 'function') {
    window.open(url, '_blank', 'noopener,noreferrer');
    return;
  }
  ctx.go?.('settings');
}

function formatClock(rawSeconds) {
  const sec = Math.max(0, Math.round(Number(rawSeconds) || 0));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

function formatYuan(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n < 0) return '0.00';
  return n.toFixed(2);
}

function errorMessage(code, {takeNo = null, count = null, detail = '', told = ''} = {}) {
  const n = takeNo != null && Number(takeNo) >= 1 ? String(takeNo) : '';
  const withTake = (tmpl, fallback) => (n ? tmpl.replace('{n}', n) : fallback);
  switch (code) {
    case 'source_changed':
      return withTake('第 {n} 段原片换过了，请重新交稿', '原片换过了，请重新交稿');
    case 'source_missing':
      return withTake('第 {n} 段原片找不到了，插上那块盘再试', '原片找不到了，插上那块盘再试');
    case 'audio_missing':
      return withTake('第 {n} 段没有声音，换一段再交', '这一段没有声音，换一段再交');
    case 'take_too_long':
      return withTake('第 {n} 段超过 80 分钟，先在素材库切开', '有录像超过 80 分钟，先在素材库切开');
    case 'key_missing':
      return '还没有百炼的密钥，去设置里填。声音还没发出去，没花钱';
    case 'charge_unknown':
      return withTake('第 {n} 段发出去没收到回话，可能已经扣过钱', '有段录像发出去没收到回话，可能已经扣过钱');
    case 'transcribe_failed':
      return withTake('第 {n} 段没转成，对方没有收钱', '没转成，对方没有收钱');
    case 'word_timing_missing':
    case 'asr_word_timing_required':
      return withTake('第 {n} 段转过一次，不能用，再转一次可能多花钱', '转出来没有逐字的时间，剪不准，这一段要重转');
    case 'frame_rate_unreadable':
      return withTake('第 {n} 段没读到帧率，检查文件后再试一次', '第 1 段没读到帧率，检查文件后再试一次');
    case 'stale_binding':
    case 'identity_stale':
      return '策划台又交了一次，请重新打开这一页';
    case 'desk_must_resend':
      return '已经打开精修了。要按新稿剪，请在策划台再交一次';
    case 'already_refining':
      return '已经打开精修了，剪点在 Concat 里改';
    case 'first_not_ready':
      return '第一版还没剪好';
    case 'editor_unavailable':
      return '没找到 Concat，去设置里看看';
    case 'missing_media':
      return count ? `有 ${count} 段原片找不到，插上那块盘再打开` : '有原片找不到，插上那块盘再打开';
    case 'ambiguous_source':
      return '找到两份一样的原片';
    case 'already_running':
      return '上一个文件还在收';
    case 'folder_denied':
      return (typeof told === 'string' && told.trim()) ? told.trim() : '成片文件不让读，请检查文件夹权限';
    case 'candidate_failed':
      return detail ? `这个文件没收下：${detail}` : '这个文件没收下';
    case 'file_missing':
      return '没找到这个文件';
    case 'editor_one_take_only':
      return '有好几段录像，只有 Concat 能接起来剪。去设置里把剪辑软件换成 Concat';
    case 'no_takes':
      return '先挑至少一段录好的视频';
    case 'no_script':
      return '先把口播稿写出来';
    case 'speech_unreadable':
      return '交来的稿子没读到，策划台那边不受影响';
    default:
      return (typeof told === 'string' && told.trim()) ? told.trim() : '没做成，再试一次。原片没有动';
  }
}

function takeStateMeta(state, {pageState = '', failStep = ''} = {}) {
  const isAsking = pageState === 'asking';
  const isSoundPhase = pageState === 'sound';
  if (isAsking && state === 'done') return {label: '转过了，不再花钱', tone: 'ok'};
  if (state === 'done') return {label: isSoundPhase ? '取好了' : '转好了', tone: 'ok'};
  if (state === 'sound' || state === 'submitted') return {label: TAKE_STATE_LABELS[state], tone: 'ac'};
  if (state === 'unknown') return {label: TAKE_STATE_LABELS.unknown, tone: 'warn'};
  if (state === 'failed') {
    const failedLabel = failStep === 'words' || (!failStep && pageState === 'words') ? '没转成' : '没取成';
    return {label: failedLabel, tone: 'cut'};
  }
  return {label: TAKE_STATE_LABELS.todo, tone: 'quiet'};
}

function normalizeBars(rawBars) {
  if (!Array.isArray(rawBars) || rawBars.length === 0) return [];
  if (rawBars.length === BAR_COUNT) {
    return rawBars.map(b => ({h: Math.max(0.04, Math.min(1, Number(b?.h) || 0.15)), cut: Boolean(b?.cut)}));
  }
  const out = [];
  for (let i = 0; i < BAR_COUNT; i++) {
    const srcIdx = Math.min(rawBars.length - 1, Math.floor((i / BAR_COUNT) * rawBars.length));
    const b = rawBars[srcIdx];
    out.push({h: Math.max(0.04, Math.min(1, Number(b?.h) || 0.15)), cut: Boolean(b?.cut)});
  }
  return out;
}

function syncPickDraft(draft, candidates) {
  const names = candidates.map(c => c.name);
  const nameSet = new Set(names);
  const savedOrder = Array.isArray(draft.pickOrder) ? draft.pickOrder.filter(n => nameSet.has(n)) : [];
  for (const n of names) {
    if (!savedOrder.includes(n)) savedOrder.push(n);
  }
  const savedSelected = Array.isArray(draft.pickSelected)
    ? draft.pickSelected.filter(n => nameSet.has(n))
    : [];
  draft.pickOrder = savedOrder;
  draft.pickSelected = savedSelected;
  const byName = new Map(candidates.map(c => [c.name, c]));
  return {
    ordered: savedOrder.map(n => byName.get(n)).filter(Boolean),
    selected: new Set(savedSelected),
  };
}

function openUnknownDialog(data, trigger) {
  const dc = data?.doubleCharge;
  const fallbackNos = (data?.takes || []).filter(t => t?.state === 'unknown').map(t => t.no).filter(n => n != null);
  const takeNos = Array.isArray(dc?.takeNos) && dc.takeNos.length > 0 ? dc.takeNos : fallbackNos;
  const segText = takeNos.length ? `第 ${takeNos.map(escapeHtml).join('、')} 段` : '这几段';
  const hasCap = dc && dc.cap != null && Number.isFinite(Number(dc.cap)) && Number(dc.cap) >= 0;
  const costText = hasCap ? `再转一次可能多花 <span class="rl-nowrap">${escapeHtml(formatYuan(dc.cap))} 元</span>` : '再转一次可能多花钱';
  return new Promise(resolve => {
    const dialog = document.createElement('dialog');
    dialog.className = 'rl-dialog';
    dialog.setAttribute('aria-label', '确认再转一次');
    dialog.innerHTML =
      `<h2 class="sec-title ty-section-title">确认再转一次</h2>` +
      `<p class="ty-body">${segText}可能已经扣过钱，${costText}</p>` +
      `<div class="rl-dialog-acts">` +
      `<button type="button" class="btn ty-body" data-rl-dlg="cancel">先不转</button>` +
      `<button type="button" class="btn pri ty-row-title" data-rl-dlg="confirm">再转一次</button>` +
      `</div>`;
    let settled = false;
    const finish = val => {
      if (settled) return;
      settled = true;
      dialog.close();
    };
    dialog.querySelector('[data-rl-dlg="cancel"]').onclick = () => { dialog.returnValue = 'cancel'; finish(false); };
    dialog.querySelector('[data-rl-dlg="confirm"]').onclick = () => { dialog.returnValue = 'confirm'; finish(true); };
    dialog.addEventListener('close', () => {
      const ok = dialog.returnValue === 'confirm';
      dialog.remove();
      if (trigger?.isConnected) trigger.focus({preventScroll: true});
      resolve(ok);
    }, {once: true});
    document.body.append(dialog);
    dialog.showModal();
  });
}

function filmSubheadingSpec(films) {
  if (!films || typeof films !== 'object') return null;
  if (films.unreadable || films.count === null) {
    return {title: '成片没读到', note: '文件还在作品里', tone: 'warn'};
  }
  const cnt = Number(films.count) || 0;
  if (cnt <= 0) return null;
  if (films.lastState === 'failed' || films.lastState === 'check_failed') {
    const no = Number(films.lastNumber) >= 1 ? Number(films.lastNumber) : cnt;
    const reason = typeof films.lastFailReason === 'string' && films.lastFailReason.trim()
      ? films.lastFailReason.trim()
      : '检查没通过';
    return {title: `第 ${no} 版没通过检查`, note: reason, tone: 'cut'};
  }
  const secs = Number(films.seconds);
  const durPart = Number.isFinite(secs) && secs > 0 ? `，${formatClock(secs)}` : '';
  return {title: `成片回来了${durPart}，一共 ${cnt} 版`, note: '', tone: ''};
}

function subheadingSpec(data) {
  const state = data.state;
  const progress = data.progress || {};
  const takes = Array.isArray(data.takes) ? data.takes : [];
  const total = Number(progress.total) || takes.length || 0;
  const doneRaw = Number(progress.done) || 0;
  const curTake = total > 0 ? Math.min(total, doneRaw + 1) : 1;
  const first = data.first;
  const ask = data.ask;

  switch (state) {
    case 'empty':
      return {title: '策划台还没交稿过来', note: '', tone: ''};
    case 'pick':
      return {title: '挑录好的视频', note: '按说的顺序排，能拖', tone: ''};
    case 'idle':
      return {
        title: '稿子和原片都到了，还没开始剪',
        note: ask?.state === 'declined' ? '上次选择了先不转' : '',
        tone: ask?.state === 'declined' ? 'warn' : '',
      };
    case 'sound':
      return {
        title: total > 0 ? `在取声音，第 ${curTake} 段，共 ${total} 段` : '在取声音',
        note: '',
        tone: '',
      };
    case 'asking': {
      const count = ask?.takes ?? takes.filter(t => t.state !== 'done').length;
      const minutes = ask?.minutes ?? 0;
      const cap = formatYuan(ask?.cap ?? 0);
      const via = ask?.via || '百炼';
      return {
        title: '转写要花钱，等你点头',
        note: `${count} 段，共 ${minutes} 分钟，最多 ${cap} 元，走${via}`,
        tone: '',
      };
    }
    case 'words': {
      const secs = Math.max(0, Math.round(Number(progress.seconds) || 0));
      return {
        title: total > 0
          ? `在转成文字，第 ${curTake} 段，共 ${total} 段，已经 ${secs} 秒`
          : `在转成文字，已经 ${secs} 秒`,
        note: '可以离开，做好会接着剪',
        tone: '',
      };
    }
    case 'building': {
      const ver = first?.no ? first.no + 1 : (Number(data.version) >= 1 ? Number(data.version) : 1);
      return {title: `在剪第 ${ver} 版`, note: '', tone: ''};
    }
    case 'ready': {
      const fSub = filmSubheadingSpec(data.films);
      if (fSub) return fSub;
      const no = first?.no ?? (Number(data.version) || 1);
      const dur = formatClock(first?.seconds ?? 0);
      const srcDur = formatClock(first?.sourceSeconds ?? 0);
      const pauses = Number(first?.removed?.pauses) || 0;
      const retakes = Number(first?.removed?.retakes) || 0;
      return {
        title: `第 ${no} 版剪好了，${dur}，等你精修`,
        note: `原片 ${srcDur}，去掉了 ${pauses} 处停顿和 ${retakes} 处重说`,
        tone: '',
      };
    }
    case 'refining': {
      const fSub = filmSubheadingSpec(data.films);
      if (fSub) return fSub;
      return {
        title: '在精修',
        note: '剪点只看不改，在 Concat 里精修',
        tone: '',
      };
    }
    case 'failed': {
      const fail = data.fail || {};
      const reason = typeof fail.reason === 'string' && fail.reason.trim()
        ? fail.reason.trim()
        : errorMessage(fail.code, {takeNo: fail.takeNo, told: data.reason || ''});
      const next = typeof fail.next === 'string' && fail.next.trim() ? fail.next.trim() : '';
      return {
        title: '没剪成',
        note: next ? `${reason}。${next}` : reason,
        tone: 'cut',
      };
    }
    case 'stopped': {
      const doneCount = takes.filter(t => t?.state === 'done').length;
      return {title: '停下了', note: `转好的 ${doneCount} 段都留着`, tone: 'warn'};
    }
    case 'interrupted':
      return {title: '上次做到一半断了', note: '', tone: 'warn'};
    case 'expired':
      return {
        title: '策划台那边等过时了',
        note: '请在策划台再交一次。这里做好的都留着，不会重新花钱',
        tone: 'warn',
      };
    default:
      return {title: '口播', note: '', tone: ''};
  }
}

export async function mount(ctx) {
  ensureStyles();
  const root = ctx.root;
  root.classList.add('rl-root');
  if (!ctx.draft || typeof ctx.draft !== 'object') ctx.draft = {};

  const renderEmptyNoProject = () => {
    const html = typeof ctx.stateBlock === 'function'
      ? ctx.stateBlock('empty', {title: '策划台还没交稿过来', action: 'settings', label: '去策划台'})
      : deskStateBlock('empty', {screen: 'relay', title: '策划台还没交稿过来', action: 'settings', label: '去策划台'});
    root.innerHTML =
      `<div class="rl-empty-wrap">${html}` +
      `<div class="rl-empty-acts">` +
      `<button type="button" class="btn ty-body" data-rl-go="script">自己写一篇</button>` +
      `</div></div>` +
      `<div class="rl-listen-slot" data-slot="listen"></div>` +
      `<div class="rl-bar-slot" data-slot="bar"></div>`;
    const actsRow = root.querySelector('.rl-empty-acts');
    const goDesk = root.querySelector('[data-state-action]');
    const goScript = root.querySelector('[data-rl-go="script"]');
    if (actsRow && goDesk && goScript) actsRow.insertBefore(goDesk, goScript);
    if (goDesk) goDesk.onclick = () => goPlanningDesk(ctx, null);
    if (goScript) goScript.onclick = () => ctx.go?.('script');
  };

  let currentData = null;
  let lastReadClock = '';
  let pollTimer = null;
  let pollSeq = 0;
  let disposed = false;
  let writeBusy = false;
  let startingCheck = false;
  let writeError = '';
  let readError = '';
  let activeBarIdx = 0;
  let barsSignature = '';
  let barRects = [];
  let hoveredBarIdx = -1;
  let soundRangeEnd = null;
  let pendingSoundSeek = null;
  let videoStarted = false;
  let dragSourceName = null;
  let pickListSignature = '';
  let pendingPickRender = null;
  const listeners = new Set();

  // Persistent write runner detached from page abort signal so navigation doesn't cancel writes.
  const writeRun = (op, args = {}, options = {}) => {
    const runFn = deskRun;
    return runFn(op, args, {revision: ctx.revision, ...options, signal: undefined});
  };

  // Wrapper context passed to decideAsk so approval calls go directly without aborting on navigate.
  const askCtx = {
    ...ctx,
    signal: undefined,
    run: (op, args, options) => writeRun(op, args, options),
  };

  // Build stable shell once; persistent [data-slot="listen"] and [data-slot="bar"] NEVER move or get replaced.
  root.innerHTML =
    `<div class="rl-banner" data-rl-read-banner hidden>` +
    `<span class="rl-banner-copy ty-note" data-rl-read-banner-text></span>` +
    `<button type="button" class="btn ty-body" data-rl-retry-read>再试一次</button>` +
    `</div>` +
    `<div class="rl-banner" data-rl-unreadable-banner hidden>` +
    `<span class="rl-banner-copy ty-note" data-rl-unreadable-banner-text></span>` +
    `</div>` +
    `<div data-rl-head-host></div>` +
    `<div data-rl-steps-host></div>` +
    `<section class="rl-sub" data-design-id="relay-sub">` +
    `<div class="rl-sub-copy">` +
    `<h2 class="sec-title rl-sub-title" data-rl-sub-title></h2>` +
    `<p class="rl-sub-note ty-note" data-rl-sub-note hidden></p>` +
    `<span class="rl-queue ty-label" data-rl-queue hidden></span>` +
    `</div>` +
    `<div class="rl-sub-acts" data-rl-inline-acts></div>` +
    `<div class="rl-sub-err" data-rl-write-err role="alert" hidden>` +
    `<span class="ty-note" data-rl-write-err-text></span>` +
    `<button type="button" class="btn ty-body" data-rl-clear-err>知道了</button>` +
    `</div>` +
    `</section>` +
    `<div class="rl-empty-host" data-rl-empty-host hidden></div>` +
    `<div class="rl-two-col" data-rl-two-col hidden>` +
    `<div class="rl-media-col">` +
    `<div class="rl-vid-card" data-design-id="relay-player" data-rl-player>` +
    `<video playsinline preload="metadata" data-rl-video hidden></video>` +
    `<div class="rl-vid-empty ty-note" data-rl-vid-empty hidden>第一版画面还没出来</div>` +
    `<div class="rl-vid-badges">` +
    `<span class="rl-vid-pill ty-label" data-rl-vid-pill hidden></span>` +
    `<span class="rl-vid-pill is-busy ty-label" data-rl-vid-busy hidden></span>` +
    `</div>` +
    `<button type="button" class="rl-play-btn" data-rl-play-btn aria-label="播放第一版" data-playing="false" hidden>${PLAY_SVG}</button>` +
    `<div class="rl-vid-err" data-rl-vid-err hidden>` +
    `<span class="ty-body">这一版放不出来，再试一次</span>` +
    `<button type="button" class="btn ty-body" data-rl-vid-retry>再试一次</button>` +
    `</div>` +
    `</div>` +
    `<div class="rl-sound-card" data-design-id="relay-sound" data-rl-sound>` +
    `<audio preload="metadata" data-rl-audio></audio>` +
    `<div class="rl-bars-row" role="group" aria-label="原声声音条" data-rl-bars></div>` +
    `<div class="rl-sound-foot">` +
    `<div class="rl-legend">` +
    `<span class="rl-leg ty-note"><i class="rl-sw" aria-hidden="true"></i>留下的</span>` +
    `<span class="rl-leg ty-note"><i class="rl-sw is-cut" aria-hidden="true"></i>去掉的</span>` +
    `</div>` +
    `<span class="rl-sound-hint ty-note">点哪里就从哪里听</span>` +
    `</div>` +
    `<p class="rl-sound-err ty-note" data-rl-sound-err hidden></p>` +
    `</div>` +
    `</div>` +
    `<div class="rl-listen-slot" data-slot="listen"></div>` +
    `</div>` +
    `<div class="rl-list-host" data-rl-list-host hidden></div>` +
    `<div class="rl-bar-slot" data-slot="bar"></div>`;

  const readBanner = root.querySelector('[data-rl-read-banner]');
  const readBannerText = root.querySelector('[data-rl-read-banner-text]');
  const retryReadBtn = root.querySelector('[data-rl-retry-read]');
  const unreadableBanner = root.querySelector('[data-rl-unreadable-banner]');
  const unreadableBannerText = root.querySelector('[data-rl-unreadable-banner-text]');
  const headHost = root.querySelector('[data-rl-head-host]');
  const stepsHost = root.querySelector('[data-rl-steps-host]');
  const subSection = root.querySelector('[data-design-id="relay-sub"]');
  const subTitle = root.querySelector('[data-rl-sub-title]');
  const subNote = root.querySelector('[data-rl-sub-note]');
  const queueBadge = root.querySelector('[data-rl-queue]');
  const inlineActs = root.querySelector('[data-rl-inline-acts]');
  const writeErrBox = root.querySelector('[data-rl-write-err]');
  const writeErrText = root.querySelector('[data-rl-write-err-text]');
  const clearErrBtn = root.querySelector('[data-rl-clear-err]');
  const emptyHost = root.querySelector('[data-rl-empty-host]');
  const twoCol = root.querySelector('[data-rl-two-col]');
  const playerCard = root.querySelector('[data-rl-player]');
  const videoEl = root.querySelector('[data-rl-video]');
  const vidEmpty = root.querySelector('[data-rl-vid-empty]');
  const vidPill = root.querySelector('[data-rl-vid-pill]');
  const vidBusy = root.querySelector('[data-rl-vid-busy]');
  const playBtn = root.querySelector('[data-rl-play-btn]');
  const vidErr = root.querySelector('[data-rl-vid-err]');
  const vidRetry = root.querySelector('[data-rl-vid-retry]');
  const soundCard = root.querySelector('[data-rl-sound]');
  const audioEl = root.querySelector('[data-rl-audio]');
  const barsRow = root.querySelector('[data-rl-bars]');
  const soundErr = root.querySelector('[data-rl-sound-err]');
  const listHost = root.querySelector('[data-rl-list-host]');
  const listenSlot = root.querySelector('[data-slot="listen"]');
  const barSlot = root.querySelector('[data-slot="bar"]');

  const notifyListeners = data => {
    for (const fn of listeners) {
      try { fn(data); } catch {}
    }
  };

  const hasBarSlotContent = () => barSlot.childElementCount > 0;

  const soundDuration = () => {
    if (Number.isFinite(audioEl.duration) && audioEl.duration > 0) return audioEl.duration;
    return Math.max(0, Number(currentData?.sound?.seconds) || 0);
  };

  const updatePlayBtnUI = () => {
    const playing = !videoEl.paused && !videoEl.ended;
    playerCard.dataset.playing = playing ? 'true' : 'false';
    playBtn.dataset.playing = playing ? 'true' : 'false';
    playBtn.setAttribute('aria-label', playing ? '暂停第一版' : '播放第一版');
    playBtn.innerHTML = playing ? PAUSE_SVG : PLAY_SVG;
  };

  const setHoveredBar = idx => {
    if (hoveredBarIdx === idx) return;
    if (hoveredBarIdx >= 0 && barRects[hoveredBarIdx]) {
      delete barRects[hoveredBarIdx].dataset.hover;
    }
    hoveredBarIdx = idx;
    if (idx >= 0 && barRects[idx]) {
      barRects[idx].dataset.hover = 'true';
    }
  };

  const setActiveBar = (idx, {focus = false} = {}) => {
    const buttons = barsRow.querySelectorAll('button.rl-bar');
    if (!buttons.length) return;
    const clamped = Math.max(0, Math.min(buttons.length - 1, idx));
    const prev = buttons[activeBarIdx];
    if (prev && prev !== buttons[clamped]) {
      prev.setAttribute('tabindex', '-1');
      prev.removeAttribute('aria-current');
    }
    const prevRect = barRects[activeBarIdx];
    if (prevRect && prevRect !== barRects[clamped]) {
      delete prevRect.dataset.current;
    }
    activeBarIdx = clamped;
    const cur = buttons[clamped];
    cur.setAttribute('tabindex', '0');
    cur.setAttribute('aria-current', 'true');
    const curRect = barRects[clamped];
    if (curRect) curRect.dataset.current = 'true';
    if (focus) cur.focus({preventScroll: true});
  };

  const seekSoundToTime = (sec, {play = true, end = null, barIdx = null} = {}) => {
    if (!videoEl.paused) videoEl.pause();
    soundRangeEnd = end != null && Number.isFinite(end) ? Number(end) : null;
    soundErr.hidden = true;
    const hasSrc = Boolean(audioEl.getAttribute('src'));
    const totalDur = soundDuration();
    const clamped = totalDur > 0 ? Math.max(0, Math.min(totalDur, Number(sec) || 0)) : Math.max(0, Number(sec) || 0);
    if (!hasSrc) {
      barsRow.dataset.playing = 'false';
      soundErr.textContent = '原声文件还没准备好';
      soundErr.hidden = false;
      return;
    }
    const applySeek = () => {
      try {
        audioEl.currentTime = clamped;
      } catch {}
      if (play) {
        audioEl.play().catch(() => {
          barsRow.dataset.playing = 'false';
          soundErr.textContent = '原声放不出来，再试一次';
          soundErr.hidden = false;
        });
      }
    };
    if (audioEl.readyState >= 1) {
      pendingSoundSeek = null;
      applySeek();
    } else {
      pendingSoundSeek = {time: clamped, play, barIdx};
      audioEl.load();
    }
  };

  const playSoundRange = (start, end) => {
    seekSoundToTime(Number(start) || 0, {play: true, end: end != null ? Number(end) : null});
  };

  const seekVideo = sec => {
    if (!audioEl.paused) audioEl.pause();
    if (!videoEl.getAttribute('src')) return;
    const target = Math.max(0, Number(sec) || 0);
    if (videoEl.readyState >= 1) {
      try { videoEl.currentTime = target; } catch {}
    } else {
      videoEl.addEventListener('loadedmetadata', () => {
        try { videoEl.currentTime = target; } catch {}
      }, {once: true});
    }
  };

  audioEl.addEventListener('loadedmetadata', () => {
    if (pendingSoundSeek) {
      const {time, play, barIdx} = pendingSoundSeek;
      pendingSoundSeek = null;
      const targetTime = (barIdx != null && Number.isFinite(audioEl.duration) && audioEl.duration > 0)
        ? (barIdx / BAR_COUNT) * audioEl.duration
        : time;
      try { audioEl.currentTime = Math.max(0, Math.min(audioEl.duration || targetTime, targetTime)); } catch {}
      if (play) {
        audioEl.play().catch(() => {
          barsRow.dataset.playing = 'false';
          soundErr.textContent = '原声放不出来，再试一次';
          soundErr.hidden = false;
        });
      }
    }
  });
  audioEl.addEventListener('play', () => {
    if (!videoEl.paused) videoEl.pause();
    barsRow.dataset.playing = 'true';
  });
  audioEl.addEventListener('pause', () => {
    barsRow.dataset.playing = 'false';
  });
  audioEl.addEventListener('ended', () => {
    barsRow.dataset.playing = 'false';
  });
  audioEl.addEventListener('timeupdate', () => {
    if (soundRangeEnd != null && audioEl.currentTime >= soundRangeEnd) {
      soundRangeEnd = null;
      audioEl.pause();
    }
    const dur = soundDuration();
    if (dur > 0) {
      const idx = Math.min(BAR_COUNT - 1, Math.floor(((audioEl.currentTime / dur) * BAR_COUNT) + 1e-4));
      if (idx !== activeBarIdx && idx >= 0 && idx < BAR_COUNT) {
        setActiveBar(idx, {focus: false});
      }
    }
  });
  audioEl.addEventListener('error', () => {
    if (!audioEl.getAttribute('src')) return;
    barsRow.dataset.playing = 'false';
    soundErr.textContent = '原声放不出来，再试一次';
    soundErr.hidden = false;
  });

  videoEl.addEventListener('play', () => {
    videoStarted = true;
    if (!audioEl.paused) audioEl.pause();
    soundRangeEnd = null;
    updatePlayBtnUI();
  });
  videoEl.addEventListener('pause', updatePlayBtnUI);
  videoEl.addEventListener('ended', updatePlayBtnUI);
  videoEl.addEventListener('error', () => {
    if (!videoEl.getAttribute('src')) return;
    vidErr.hidden = false;
    playBtn.hidden = true;
  });

  const toggleVideo = () => {
    if (!videoEl.getAttribute('src')) return;
    vidErr.hidden = true;
    if (videoEl.paused || videoEl.ended) {
      if (!audioEl.paused) audioEl.pause();
      soundRangeEnd = null;
      videoEl.play().catch(() => {
        vidErr.hidden = false;
        playBtn.hidden = true;
      });
    } else {
      videoEl.pause();
    }
  };
  playBtn.onclick = toggleVideo;
  videoEl.onclick = toggleVideo;
  vidRetry.onclick = () => {
    vidErr.hidden = true;
    const src = videoEl.getAttribute('src');
    if (src) {
      videoEl.load();
      playBtn.hidden = false;
      videoEl.play().catch(() => { vidErr.hidden = false; });
    }
  };

  clearErrBtn.onclick = () => {
    writeError = '';
    writeErrBox.hidden = true;
  };
  retryReadBtn.onclick = () => {
    readError = '';
    readBanner.hidden = true;
    loadOnce({force: true});
  };

  const renderHead = data => {
    const group = typeof data.group === 'string' ? data.group.trim() : '';
    const scriptVer = Number(data.script?.version) || 1;
    const crumbParts = ['<button type="button" class="ty-note" data-rl-go="projects">项目</button>'];
    if (group && group !== '项目') {
      crumbParts.push(`<span aria-hidden="true">/</span><button type="button" class="ty-note" data-rl-go="files">${escapeHtml(group)}</button>`);
    }
    const html =
      `<header class="wf-head rl-head" data-design-id="relay-head">` +
      `<div><small class="wf-crumb ty-note">${crumbParts.join('')}</small>` +
      `<h1 class="ty-page-title">${escapeHtml(data.title || '未命名作品')}</h1></div>` +
      `<div class="wf-acts">` +
      `<button type="button" class="rl-script-tag ty-label" data-rl-go="script">稿子第 ${escapeHtml(scriptVer)} 版</button>` +
      `</div></header>`;
    if (headHost.dataset.lastHtml !== html) {
      headHost.innerHTML = html;
      headHost.dataset.lastHtml = html;
      headHost.querySelectorAll('[data-rl-go]').forEach(btn => {
        btn.onclick = () => ctx.go?.(btn.dataset.rlGo);
      });
    }
  };

  const renderSteps = data => {
    const line = data.line === 'desk' ? 'desk' : 'local';
    const titleMap = line === 'desk' ? DESK_STEP_TITLES : LOCAL_STEP_TITLES;
    const steps = Array.isArray(data.steps) ? data.steps : [];
    const hasNow = steps.some(s => s?.state === 'now');
    const items = steps.map((step, idx) => {
      const key = String(step?.key || '');
      const rawState = ['done', 'now', 'todo', 'unreadable'].includes(step?.state) ? step.state : 'todo';
      const isReadyRefine = data.state === 'ready' && !hasNow && rawState !== 'done' && key === 'refine';
      const isCur = rawState === 'now' || isReadyRefine;
      const classes = [`wf-${rawState === 'now' ? 'cur' : rawState}`];
      if (isCur && !classes.includes('wf-cur')) classes.push('wf-cur');
      const showVisual = rawState === 'done' || isCur;
      const imgUrl = showVisual ? safeLocalUrl(step?.image) : '';
      const symbol = rawState === 'unreadable' ? '!' : String(idx + 1);
      let media;
      if (imgUrl) {
        media = `<span class="wf-im"><img src="${escapeHtml(imgUrl)}" alt="" loading="lazy" data-rl-step-fallback="${symbol}"></span>`;
      } else if (key === 'first' && showVisual) {
        media = `<span class="wf-im">${BARS_MINI_HTML}</span>`;
      } else {
        media = `<span class="wf-im wf-num"><span class="ty-label">${symbol}</span></span>`;
      }
      const label = titleMap[key] || key;
      const note = isReadyRefine && (!step?.note || step.note === '还没打开') ? '在等你' : String(step?.note ?? '');
      const curAttr = isCur ? ' aria-current="step"' : '';
      return `<li class="${classes.join(' ')}"><button type="button"${curAttr}>` +
        `${media}<span class="wf-tx"><span class="${isCur ? 'ty-row-title' : 'ty-body'}">${escapeHtml(label)}</span>` +
        `<span class="ty-note">${escapeHtml(note)}</span></span></button></li>`;
    }).join('');
    const html = `<ol class="wf-steps rl-steps" data-design-id="relay-steps" aria-label="做到哪一步">${items}</ol>`;
    if (stepsHost.dataset.lastHtml !== html) {
      stepsHost.innerHTML = html;
      stepsHost.dataset.lastHtml = html;
      stepsHost.querySelectorAll('img[data-rl-step-fallback]').forEach(img => {
        img.onerror = () => {
          const im = img.closest('.wf-im');
          if (!im) return;
          im.classList.add('wf-num');
          im.innerHTML = `<span class="ty-label">${escapeHtml(img.dataset.rlStepFallback || '')}</span>`;
        };
      });
    }
  };

  const showWriteError = text => {
    writeError = text;
    writeErrText.textContent = text;
    writeErrBox.hidden = false;
  };

  const doStart = async (trigger, {ackDoubleCharge = false, takes = null} = {}) => {
    if (writeBusy || !currentData) return;
    if (!ackDoubleCharge && currentData.state !== 'pick') {
      const hasUnknown = Boolean(
        (Array.isArray(currentData.doubleCharge?.takeNos) && currentData.doubleCharge.takeNos.length > 0)
        || (currentData.takes || []).some(t => t?.state === 'unknown')
      );
      if (hasUnknown) {
        const ok = await openUnknownDialog(currentData, trigger);
        if (!ok) return;
        ackDoubleCharge = true;
      }
    }
    writeBusy = true;
    startingCheck = true;
    writeError = '';
    writeErrBox.hidden = true;
    renderInlineActs(currentData);
    notifyListeners(currentData);
    try {
      const args = {projectId: ctx.projectId};
      if (currentData.runId) args.runId = currentData.runId;
      if (ackDoubleCharge) args.ackDoubleCharge = true;
      if (Array.isArray(takes)) args.takes = takes;
      await writeRun('speech.start', args, {timeout: START_TIMEOUT_MS});
      await loadOnce({force: true});
    } catch (error) {
      if (error?.state !== 'cancelled') {
        showWriteError(errorMessage(error?.code, {told: error?.told}));
      }
    } finally {
      writeBusy = false;
      startingCheck = false;
      if (currentData) {
        renderInlineActs(currentData);
        notifyListeners(currentData);
      }
    }
  };

  const doStop = async () => {
    if (writeBusy || !currentData?.runId) return;
    writeBusy = true;
    writeError = '';
    writeErrBox.hidden = true;
    renderInlineActs(currentData);
    notifyListeners(currentData);
    try {
      await writeRun('speech.stop', {projectId: ctx.projectId, runId: currentData.runId});
      await loadOnce({force: true});
    } catch (error) {
      showWriteError(errorMessage(error?.code, {told: error?.told}));
    } finally {
      writeBusy = false;
      if (currentData) {
        renderInlineActs(currentData);
        notifyListeners(currentData);
      }
    }
  };

  const doAskDecision = async decision => {
    const askId = currentData?.ask?.askId;
    if (writeBusy || !askId) return;
    writeBusy = true;
    writeError = '';
    writeErrBox.hidden = true;
    renderInlineActs(currentData);
    notifyListeners(currentData);
    try {
      const res = await decideAsk(askCtx, askId, decision);
      if (res && !['completed', 'rejected', 'charge_unknown', 'approved', 'running'].includes(res.status)) {
        if (res.message) showWriteError(res.message);
      }
      await loadOnce({force: true});
    } catch (error) {
      showWriteError(errorMessage(error?.code, {told: error?.told}));
    } finally {
      writeBusy = false;
      if (currentData) {
        renderInlineActs(currentData);
        notifyListeners(currentData);
      }
    }
  };

  const renderInlineActs = data => {
    if (!data || hasBarSlotContent()) {
      inlineActs.innerHTML = '';
      inlineActs.dataset.lastKey = '';
      return;
    }
    const state = data.state;
    const candidates = Array.isArray(data.candidates) ? data.candidates : [];
    const pickState = state === 'pick' ? syncPickDraft(ctx.draft, candidates) : null;
    const selCount = pickState ? pickState.selected.size : 0;
    const selSeconds = pickState
      ? pickState.ordered.filter(c => pickState.selected.has(c.name)).reduce((s, c) => s + (Number(c.seconds) || 0), 0)
      : 0;

    let key = `${state}|${writeBusy}|${startingCheck}|${selCount}|${Math.round(selSeconds)}|${data.ask?.askId || ''}|${data.desk?.openUrl || ''}`;
    if (inlineActs.dataset.lastKey === key) return;
    inlineActs.dataset.lastKey = key;
    inlineActs.replaceChildren();

    const makeBtn = (label, {primary = false, disabled = false, onClick}) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `btn${primary ? ' pri ty-row-title' : ' ty-body'}`;
      btn.textContent = label;
      btn.disabled = disabled || writeBusy;
      btn.onclick = () => onClick(btn);
      return btn;
    };

    if (state === 'pick') {
      const sum = document.createElement('span');
      sum.className = 'rl-sub-sum ty-note';
      sum.textContent = `选了 ${selCount} 段，共 ${formatClock(selSeconds)}`;
      inlineActs.append(sum);
      inlineActs.append(makeBtn(startingCheck ? '正在核对录像' : '开始剪', {
        primary: true,
        disabled: selCount === 0,
        onClick: btn => {
          const cur = syncPickDraft(ctx.draft, data.candidates || []);
          const takes = cur.ordered
            .filter(c => cur.selected.has(c.name))
            .map(c => (c.assetId && c.version ? {assetId: c.assetId, version: c.version} : {name: c.name}));
          doStart(btn, {takes});
        },
      }));
    } else if (state === 'idle') {
      inlineActs.append(makeBtn(startingCheck ? '正在核对录像' : '开始剪', {
        primary: true,
        onClick: btn => doStart(btn),
      }));
    } else if (state === 'sound' || state === 'words' || state === 'building') {
      inlineActs.append(makeBtn('停下', {onClick: doStop}));
    } else if (state === 'asking' && data.ask?.askId) {
      inlineActs.append(makeBtn('先不转', {onClick: () => doAskDecision('reject')}));
      inlineActs.append(makeBtn('同意，开始转', {primary: true, onClick: () => doAskDecision('approve')}));
    } else if (state === 'failed') {
      inlineActs.append(makeBtn(startingCheck ? '正在核对录像' : '再试一次', {
        primary: true,
        onClick: btn => doStart(btn),
      }));
    } else if (state === 'stopped' || state === 'interrupted') {
      inlineActs.append(makeBtn(startingCheck ? '正在核对录像' : '接着做', {
        primary: true,
        onClick: btn => doStart(btn),
      }));
    } else if (state === 'expired') {
      inlineActs.append(makeBtn('去策划台', {onClick: () => goPlanningDesk(ctx, currentData || data)}));
    }
  };

  const renderBars = data => {
    const bars = normalizeBars(data.sound?.bars);
    if (!bars.length) {
      soundCard.hidden = true;
      return;
    }
    soundCard.hidden = false;
    const dur = Math.max(0, Number(data.sound?.seconds) || 0);
    const sig = `${Math.round(dur)}:${bars.map(b => `${b.h.toFixed(2)}${b.cut ? 1 : 0}`).join(',')}`;
    if (sig !== barsSignature) {
      barsSignature = sig;
      activeBarIdx = Math.max(0, Math.min(bars.length - 1, activeBarIdx));
      hoveredBarIdx = -1;
      const svg = document.createElementNS(SVG_NS, 'svg');
      svg.setAttribute('class', 'rl-bars-svg');
      svg.setAttribute('viewBox', `0 0 ${bars.length * 4} 76`);
      svg.setAttribute('preserveAspectRatio', 'none');
      svg.setAttribute('aria-hidden', 'true');
      const nextRects = [];
      const frag = document.createDocumentFragment();
      bars.forEach((bar, idx) => {
        const h = Math.max(3, bar.h * 76);
        const y = (76 - h) / 2;
        const rect = document.createElementNS(SVG_NS, 'rect');
        rect.setAttribute('x', String(idx * 4));
        rect.setAttribute('y', y.toFixed(1));
        rect.setAttribute('width', '2.4');
        rect.setAttribute('height', h.toFixed(1));
        rect.setAttribute('rx', '1');
        rect.dataset.barRect = String(idx);
        if (bar.cut) rect.dataset.cut = 'true';
        if (idx === activeBarIdx) rect.dataset.current = 'true';
        svg.append(rect);
        nextRects.push(rect);

        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'rl-bar';
        btn.dataset.barIndex = String(idx);
        btn.dataset.cut = bar.cut ? 'true' : 'false';
        const sec = dur > 0 ? (idx / bars.length) * dur : 0;
        btn.setAttribute('aria-label', `第 ${formatClock(sec)}，${bar.cut ? '去掉的' : '留下的'}`);
        btn.setAttribute('tabindex', idx === activeBarIdx ? '0' : '-1');
        if (idx === activeBarIdx) btn.setAttribute('aria-current', 'true');
        frag.append(btn);
      });
      barRects = nextRects;
      barsRow.replaceChildren(svg, frag);
    }
    const nextAudioUrl = safeLocalUrl(data.sound?.url);
    if (nextAudioUrl && audioEl.getAttribute('src') !== nextAudioUrl) {
      audioEl.setAttribute('src', nextAudioUrl);
    }
  };

  barsRow.addEventListener('pointerover', event => {
    if (event.pointerType === 'touch') return;
    const btn = event.target?.closest?.('button.rl-bar');
    if (!btn || !barsRow.contains(btn)) return;
    const idx = Number(btn.dataset.barIndex);
    if (Number.isFinite(idx)) setHoveredBar(idx);
  });

  barsRow.addEventListener('pointerleave', () => {
    setHoveredBar(-1);
  });

  barsRow.addEventListener('click', event => {
    const btn = event.target?.closest?.('button.rl-bar');
    if (!btn || !barsRow.contains(btn)) return;
    const idx = Number(btn.dataset.barIndex);
    if (!Number.isFinite(idx)) return;
    barsRow.dataset.playing = 'true';
    setActiveBar(idx, {focus: false});
    const dur = soundDuration();
    seekSoundToTime((idx / BAR_COUNT) * dur, {play: true, barIdx: idx});
  });

  barsRow.addEventListener('keydown', event => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    const btn = event.target?.closest?.('button.rl-bar');
    if (!btn || !barsRow.contains(btn)) return;
    event.preventDefault();
    const cur = Number(btn.dataset.barIndex) || 0;
    const next = Math.max(0, Math.min(BAR_COUNT - 1, cur + (event.key === 'ArrowRight' ? 1 : -1)));
    setActiveBar(next, {focus: true});
    const dur = soundDuration();
    seekSoundToTime((next / BAR_COUNT) * dur, {play: true});
  });

  const renderMediaCol = data => {
    const first = data.first;
    const hasFirst = Boolean(first && (first.previewUrl || Number(first.seconds) > 0));
    const hasBars = Array.isArray(data.sound?.bars) && data.sound.bars.length > 0;
    const showTwoCol = ['ready', 'refining', 'expired'].includes(data.state)
      || (['building', 'failed', 'stopped', 'interrupted'].includes(data.state) && (hasFirst || hasBars));

    twoCol.hidden = !showTwoCol;
    if (!showTwoCol) {
      return;
    }

    const previewUrl = safeLocalUrl(first?.previewUrl);
    const posterUrl = safeLocalUrl(first?.posterUrl);
    if (previewUrl) {
      if (videoEl.getAttribute('src') !== previewUrl) {
        videoEl.setAttribute('src', previewUrl);
        videoStarted = false;
        vidErr.hidden = true;
      }
      if (!videoStarted && posterUrl && videoEl.getAttribute('poster') !== posterUrl) {
        videoEl.setAttribute('poster', posterUrl);
      }
      videoEl.hidden = false;
      vidEmpty.hidden = true;
      playBtn.hidden = !vidErr.hidden;
      updatePlayBtnUI();
    } else {
      videoEl.hidden = true;
      playBtn.hidden = true;
      vidEmpty.hidden = false;
      vidErr.hidden = true;
    }

    if (first) {
      const no = first.no ?? (Number(data.version) || 1);
      vidPill.textContent = `第 ${no} 版，${formatClock(first.seconds ?? 0)}`;
      vidPill.hidden = false;
    } else {
      vidPill.hidden = true;
    }

    if (data.state === 'building' && hasFirst) {
      const edited = Number(data.pendingCount) || 0;
      vidBusy.textContent = edited > 0 ? `你改了 ${edited} 处，正在重剪` : '正在重剪';
      vidBusy.hidden = false;
    } else {
      vidBusy.hidden = true;
    }

    renderBars(data);
  };

  const computePickSignature = (ordered, selected) => JSON.stringify({
    order: ordered.map(c => c.name),
    selected: [...selected].sort(),
    items: ordered.map(c => [c.name, c.seconds, Boolean(c.durationUnreadable), c.sizeMb, c.thumb, c.reason]),
  });

  const renderPickList = (data, {force = false} = {}) => {
    if (dragSourceName != null) {
      pendingPickRender = data;
      return;
    }
    const candidates = Array.isArray(data.candidates) ? data.candidates : [];
    const {ordered, selected} = syncPickDraft(ctx.draft, candidates);
    const sig = computePickSignature(ordered, selected);
    if (!force && listHost.dataset.mode === 'pick' && !listHost.hidden && pickListSignature === sig) {
      return;
    }
    pickListSignature = sig;
    listHost.dataset.mode = 'pick';
    listHost.dataset.lastHtml = '';
    const rows = ordered.map((c, idx) => {
      const checked = selected.has(c.name);
      const durText = c.durationUnreadable || c.seconds == null ? '时长没读到' : formatClock(c.seconds);
      const sizeText = c.sizeMb != null ? `${c.sizeMb} MB` : '';
      const meta = [durText, sizeText].filter(Boolean).join(' · ');
      const thumb = safeLocalUrl(c.thumb);
      const thumbHtml = thumb
        ? `<img src="${escapeHtml(thumb)}" alt="" loading="lazy">`
        : `<span class="ty-label">${idx + 1}</span>`;
      return `<li class="rl-row" draggable="true" data-pick-name="${escapeHtml(c.name)}">` +
        `<span class="rl-drag-grip ty-label" aria-hidden="true">⋮⋮</span>` +
        `<input class="rl-pick-check" type="checkbox" ${checked ? 'checked' : ''} aria-label="选择 ${escapeHtml(c.name)}">` +
        `<span class="rl-pick-thumb">${thumbHtml}</span>` +
        `<div class="rl-row-main"><span class="rl-row-name ty-row-title">${escapeHtml(c.name)}</span>` +
        `<span class="rl-row-meta ty-note">${escapeHtml(meta)}${c.reason ? ` · ${escapeHtml(c.reason)}` : ''}</span></div>` +
        `<div class="rl-move-acts">` +
        `<button type="button" class="btn ty-note" data-move="up"${idx === 0 ? ' disabled' : ''}>上移</button>` +
        `<button type="button" class="btn ty-note" data-move="down"${idx === ordered.length - 1 ? ' disabled' : ''}>下移</button>` +
        `</div></li>`;
    }).join('');
    listHost.innerHTML =
      `<section class="rl-card" aria-label="录好的视频">` +
      `<div class="rl-card-head"><h2 class="sec-title ty-section-title">录好的视频</h2>` +
      `<span class="ty-note">${ordered.length} 段</span></div>` +
      `<ol class="rl-list">${rows}</ol></section>`;
    listHost.hidden = false;

    const focusMovedButton = (movedName, dir) => {
      if (!movedName || !dir) return;
      const targetRow = [...listHost.querySelectorAll('[data-pick-name]')].find(el => el.dataset.pickName === movedName);
      if (!targetRow) return;
      let btn = targetRow.querySelector(`[data-move="${dir}"]`);
      if (!btn || btn.disabled) {
        const other = dir === 'up' ? 'down' : 'up';
        btn = targetRow.querySelector(`[data-move="${other}"]`);
      }
      if (btn && !btn.disabled) btn.focus({preventScroll: true});
    };

    const moveItem = (fromIdx, toIdx, {movedName = null, dir = null} = {}) => {
      if (fromIdx < 0 || toIdx < 0 || fromIdx >= ctx.draft.pickOrder.length || toIdx >= ctx.draft.pickOrder.length) return;
      if (fromIdx === toIdx) return;
      const order = [...ctx.draft.pickOrder];
      const [moved] = order.splice(fromIdx, 1);
      order.splice(toIdx, 0, moved);
      ctx.draft.pickOrder = order;
      renderPickList(data, {force: true});
      renderInlineActs(data);
      focusMovedButton(movedName || moved, dir);
    };

    listHost.querySelectorAll('[data-pick-name]').forEach(row => {
      const name = row.dataset.pickName;
      row.querySelector('input[type="checkbox"]').onchange = ev => {
        const sel = new Set(ctx.draft.pickSelected || []);
        if (ev.target.checked) sel.add(name);
        else sel.delete(name);
        ctx.draft.pickSelected = [...sel];
        const latest = syncPickDraft(ctx.draft, data.candidates || []);
        pickListSignature = computePickSignature(latest.ordered, latest.selected);
        renderInlineActs(data);
        notifyListeners(currentData);
      };
      row.querySelector('[data-move="up"]').onclick = () => {
        const idx = ctx.draft.pickOrder.indexOf(name);
        moveItem(idx, idx - 1, {movedName: name, dir: 'up'});
      };
      row.querySelector('[data-move="down"]').onclick = () => {
        const idx = ctx.draft.pickOrder.indexOf(name);
        moveItem(idx, idx + 1, {movedName: name, dir: 'down'});
      };
      row.addEventListener('dragstart', ev => {
        dragSourceName = name;
        row.classList.add('is-dragging');
        ev.dataTransfer?.setData?.('text/plain', name);
      });
      row.addEventListener('dragend', () => {
        dragSourceName = null;
        row.classList.remove('is-dragging');
        listHost.querySelectorAll('.is-over').forEach(el => el.classList.remove('is-over'));
        if (pendingPickRender) {
          const next = pendingPickRender;
          pendingPickRender = null;
          renderPickList(next);
        }
      });
      row.addEventListener('dragover', ev => {
        ev.preventDefault();
        row.classList.add('is-over');
      });
      row.addEventListener('dragleave', () => row.classList.remove('is-over'));
      row.addEventListener('drop', ev => {
        ev.preventDefault();
        row.classList.remove('is-over');
        const src = dragSourceName || ev.dataTransfer?.getData?.('text/plain');
        dragSourceName = null;
        if (!src || src === name) return;
        moveItem(ctx.draft.pickOrder.indexOf(src), ctx.draft.pickOrder.indexOf(name));
      });
    });
  };

  const renderTakesList = data => {
    pickListSignature = '';
    pendingPickRender = null;
    const takes = Array.isArray(data.takes) ? data.takes : [];
    const showTakes = ['idle', 'sound', 'asking', 'words', 'failed', 'stopped', 'interrupted'].includes(data.state)
      || (data.state === 'building' && !data.first);
    if (!showTakes || !takes.length) {
      listHost.hidden = true;
      listHost.dataset.mode = '';
      listHost.dataset.lastHtml = '';
      return;
    }
    listHost.dataset.mode = 'takes';
    const failTakeNo = data.state === 'failed' ? data.fail?.takeNo : null;
    const failStep = data.fail?.step || '';
    const rows = takes.map(t => {
      const isBad = failTakeNo != null && Number(t.no) === Number(failTakeNo);
      const meta = takeStateMeta(t.state, {pageState: data.state, failStep});
      const dur = t.seconds != null ? formatClock(t.seconds) : '时长没读到';
      const errHtml = isBad && data.fail?.reason
        ? `<span class="rl-row-err ty-note">${escapeHtml(data.fail.reason)}</span>`
        : '';
      return `<li class="rl-row${isBad ? ' is-bad' : ''}">` +
        `<span class="rl-take-no ty-label">${escapeHtml(t.no)}</span>` +
        `<div class="rl-row-main"><span class="rl-row-name ty-row-title">${escapeHtml(t.name)}</span>` +
        `<span class="rl-row-meta ty-note">${escapeHtml(dur)}</span>${errHtml}</div>` +
        `<span class="rl-row-state ty-label" data-tone="${meta.tone}">${escapeHtml(meta.label)}</span></li>`;
    }).join('');
    const html =
      `<section class="rl-card" aria-label="每段录像">` +
      `<div class="rl-card-head"><h2 class="sec-title ty-section-title">每段录像</h2>` +
      `<span class="ty-note">${takes.length} 段</span></div>` +
      `<ol class="rl-list">${rows}</ol></section>`;
    listHost.hidden = false;
    if (listHost.dataset.lastHtml !== html) {
      listHost.innerHTML = html;
      listHost.dataset.lastHtml = html;
    }
  };

  const renderEmptyState = data => {
    if (data.state !== 'empty') {
      emptyHost.hidden = true;
      emptyHost.dataset.last = '';
      return;
    }
    emptyHost.hidden = false;
    if (emptyHost.dataset.last === 'empty') return;
    emptyHost.dataset.last = 'empty';
    const html = typeof ctx.stateBlock === 'function'
      ? ctx.stateBlock('empty', {title: '策划台还没交稿过来', action: 'settings', label: '去策划台'})
      : deskStateBlock('empty', {screen: 'relay', title: '策划台还没交稿过来', action: 'settings', label: '去策划台'});
    emptyHost.innerHTML =
      `<div class="rl-empty-wrap">${html}` +
      `<div class="rl-empty-acts">` +
      `<button type="button" class="btn ty-body" data-rl-go="script">自己写一篇</button>` +
      `</div></div>`;
    const actsRow = emptyHost.querySelector('.rl-empty-acts');
    const primary = emptyHost.querySelector('[data-state-action]');
    const secondary = emptyHost.querySelector('[data-rl-go="script"]');
    if (actsRow && primary && secondary) actsRow.insertBefore(primary, secondary);
    if (primary) primary.onclick = () => goPlanningDesk(ctx, currentData || data);
    if (secondary) secondary.onclick = () => ctx.go?.('script');
  };

  const applyData = data => {
    currentData = data;
    lastReadClock = formatTime(Date.now(), {hour: '2-digit', minute: '2-digit'});
    readError = '';
    readBanner.hidden = true;
    const badRuns = Number(data.unreadableRuns) || 0;
    if (badRuns > 0) {
      unreadableBannerText.textContent = badRuns === 1 ? '有一次记录没读到' : `有 ${badRuns} 次记录没读到`;
      unreadableBanner.hidden = false;
    } else {
      unreadableBanner.hidden = true;
      unreadableBannerText.textContent = '';
    }
    subSection.hidden = data.state === 'empty';

    renderHead(data);
    renderSteps(data);

    const sub = subheadingSpec(data);
    if (subTitle.textContent !== sub.title) subTitle.textContent = sub.title;
    if (sub.note) {
      if (subNote.textContent !== sub.note) subNote.textContent = sub.note;
      subNote.dataset.tone = sub.tone;
      subNote.hidden = false;
    } else {
      subNote.hidden = true;
      subNote.textContent = '';
    }
    const ahead = Number(data.queue?.ahead);
    if (data.queue && Number.isFinite(ahead) && ahead > 0) {
      queueBadge.textContent = `前面还有 ${ahead} 件`;
      queueBadge.hidden = false;
    } else {
      queueBadge.hidden = true;
      queueBadge.textContent = '';
    }

    renderInlineActs(data);
    renderEmptyState(data);
    renderMediaCol(data);
    if (data.state === 'pick') {
      renderPickList(data);
    } else {
      renderTakesList(data);
    }
    notifyListeners(data);
    schedulePoll();
  };

  const schedulePoll = () => {
    if (disposed) return;
    if (pollTimer) clearTimeout(pollTimer);
    const ms = currentData?.receiving
      ? RECEIVING_POLL_MS
      : (currentData && ACTIVE_STATES.has(currentData.state) ? ACTIVE_POLL_MS : IDLE_POLL_MS);
    pollTimer = setTimeout(() => loadOnce({force: false}), ms);
  };

  const loadOnce = async ({force = false} = {}) => {
    if (disposed) return null;
    const seq = ++pollSeq;
    try {
      const res = await ctx.run('speech.show', {projectId: ctx.projectId}, {signal: ctx.signal});
      if (disposed || (!force && seq !== pollSeq)) return null;
      const data = res?.data ?? res;
      if (data && typeof data === 'object') applyData(data);
      return data;
    } catch (error) {
      if (disposed || ctx.signal?.aborted) return null;
      if (currentData) {
        // Keep last good content visible and surface a non-destructive warning banner.
        readError = errorMessage(error?.code, {told: error?.told});
        readBannerText.textContent = `${readError}（显示的是 ${lastReadClock || '上一次'} 读到的）`;
        readBanner.hidden = false;
        schedulePoll();
        return null;
      }
      if (error?.state === 'offline' || error?.state === 'expired') throw error;
      const msg = errorMessage(error?.code, {told: error?.told});
      const st = error?.state === 'denied' ? 'denied' : 'error';
      emptyHost.hidden = false;
      twoCol.hidden = true;
      listHost.hidden = true;
      subSection.hidden = true;
      emptyHost.innerHTML = typeof ctx.stateBlock === 'function'
        ? ctx.stateBlock(st, {title: msg})
        : deskStateBlock(st, {screen: 'relay', title: msg});
      const retry = emptyHost.querySelector('[data-state-action]');
      if (retry) {
        retry.onclick = st === 'denied' ? () => ctx.go?.('settings') : () => loadOnce({force: true});
      }
      return null;
    }
  };

  // Watch bar slot so inline fallback actions disappear as soon as S04 mounts into it.
  const barObserver = typeof MutationObserver === 'function'
    ? new MutationObserver(() => {
      if (currentData) {
        inlineActs.dataset.lastKey = '';
        renderInlineActs(currentData);
      }
    })
    : null;
  if (barObserver) barObserver.observe(barSlot, {childList: true});

  const dispose = () => {
    disposed = true;
    if (pollTimer) clearTimeout(pollTimer);
    if (barObserver) barObserver.disconnect();
    listeners.clear();
  };
  ctx.onDispose?.(dispose);

  // Attach ctx.relay contract before mount() returns (接口-S.md §6).
  ctx.relay = {
    data: () => currentData,
    on(fn) {
      if (typeof fn !== 'function') return () => {};
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    reload: () => loadOnce({force: true}),
    act: (op, args, options) => writeRun(op, args, options),
    actions: {
      start(trigger) {
        if (!currentData) return;
        if (currentData.state === 'pick') {
          const cur = syncPickDraft(ctx.draft, currentData.candidates || []);
          const takes = cur.ordered
            .filter(c => cur.selected.has(c.name))
            .map(c => (c.assetId && c.version ? {assetId: c.assetId, version: c.version} : {name: c.name}));
          return doStart(trigger, {takes});
        }
        return doStart(trigger);
      },
      stop: () => doStop(),
      ask: decision => doAskDecision(decision),
      desk: () => goPlanningDesk(ctx, currentData),
      pickSummary() {
        const candidates = Array.isArray(currentData?.candidates) ? currentData.candidates : [];
        const pickState = currentData?.state === 'pick' ? syncPickDraft(ctx.draft, candidates) : null;
        if (!pickState) return {count: 0, seconds: 0};
        return {
          count: pickState.selected.size,
          seconds: pickState.ordered.filter(c => pickState.selected.has(c.name)).reduce((s, c) => s + (Number(c.seconds) || 0), 0),
        };
      },
      state: () => ({writeBusy, startingCheck}),
    },
    player: {
      seek: seekVideo,
      playSound: playSoundRange,
    },
  };

  if (!ctx.projectId) {
    renderEmptyNoProject();
    return {state: 'empty', data: null, dispose};
  }

  const initial = await loadOnce({force: true});
  return {state: initial?.state || 'ready', data: initial, dispose};
}

import {mountBeatMap, beatMetrics, sectionAt, barAt, formatBeatTime as mmss} from '/beat-map.js';
import {glyph, openDialog} from '/components.js';
import {isBlank} from '/review-common.js';
import {bindExpired, delayedLoading, go, request, run, stateBlock} from '/ui/desk.js';

const PICKER_KEY = 'desk:music-picker-active';
const PICKER_RESULT_PREFIX = 'desk:music-picker-result:';
const ALLOWED_SOURCES = new Set(['cut', 'direct', 'plan']);
const SOURCE_LABELS = {qishui: '汽水', netease: '网易云', netease_client: '网易云', local: '本机文件'};
const SOURCE_LONG = {qishui: '汽水音乐', netease: '网易云音乐', netease_client: '网易云音乐', local: '本机文件'};
const SAFE_ID_RE = /^[A-Za-z0-9_.:-]{1,160}$/;

const sheet = new CSSStyleSheet();
sheet.replaceSync(`
.mus{color:var(--ink);overflow-wrap:anywhere}
.mus [hidden]{display:none!important}
.mus :where(h1,h2,h3,p,dl,dd,dt){margin:0}
.mus .mus-pick-bar{position:static;transform:none;display:flex;align-items:center;justify-content:space-between;gap:12px;margin:0 0 14px;padding:10px 14px;border-radius:var(--r-lg);background:var(--ac-bg);border:1px solid var(--ac-2);color:var(--ink)}
.mus .mus-pick-bar strong{display:flex;align-items:center;gap:8px;min-width:0}
.mus .mus-pick-bar svg{width:16px;height:16px;color:var(--ac-soft);flex:none}
.mus .mus-pick-bar .btn{flex:none;background:var(--panel);border:1px solid var(--rule-2);color:var(--ink);border-radius:var(--r-md);padding:7px 14px;min-height:36px}
.mus .hd{display:flex;align-items:flex-end;justify-content:space-between;gap:12px 16px;margin-bottom:20px}
.mus .pp{display:block;color:var(--ink-3);margin-top:4px}
.mus .note-bar{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:0 0 12px;padding:10px 14px;border-radius:var(--r-md);background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--warn)}
.mus .note-bar.ok{background:var(--ac-bg);border-color:var(--ac-2);color:var(--ac-soft)}
.mus .note-bar p{margin:0}
.mus .note-bar .btn{flex:none;min-height:34px;padding:5px 12px;border-radius:var(--r-sm)}
.mus .offline-bar{display:flex;align-items:center;gap:8px;margin:0 0 12px;padding:10px 14px;border-radius:var(--r-md);background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--warn)}
.mus .offline-bar svg{width:16px;height:16px;flex:none}
.mus .mus-ic{width:18px;height:18px;flex:0 0 auto;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.mus .drop{display:flex;align-items:center;gap:8px;margin:0 0 16px;padding:8px 8px 8px 6px;border-radius:18px;background:var(--panel);border:0;box-shadow:var(--shadow-card)}
.mus .drop input{flex:1;min-width:0;border:1px solid transparent;border-radius:10px;background:var(--panel);color:var(--ink);padding:6px 12px;min-height:38px;font-size:var(--ty-body-size);line-height:var(--ty-body-lh);box-shadow:none;outline-offset:0}
.mus .drop input::placeholder{color:var(--ink-4)}
.mus .drop .btn{flex:none;display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:38px;padding:7px 14px;border:1px solid var(--rule-2);border-radius:10px;background:var(--panel);color:var(--ink-2);box-shadow:none;white-space:nowrap}
.mus .drop .btn .mus-ic{width:16px;height:16px;flex:none;color:var(--ink-2)}
.mus .under{display:flex;align-items:center;gap:8px;margin:-6px 0 14px;padding:0 4px;color:var(--ink-3)}
.mus .under>span{min-width:0}
.mus .dot{width:7px;height:7px;border-radius:50%;background:var(--ink-4);flex:none}
.mus .dot.warn{background:var(--warn)}
.mus .dot.ok{background:var(--ok)}
.mus .bare{flex:none;min-height:32px;padding:5px 11px;border:1px solid transparent;border-radius:10px;background:none;box-shadow:none;color:var(--ac-soft);white-space:nowrap}
.mus .two{display:grid;grid-template-columns:minmax(0,1fr) 332px;gap:20px;align-items:start}
.mus .stack{display:grid;grid-template-columns:minmax(0,1fr);gap:16px;min-width:0;align-content:start}
.mus .np{padding:18px 20px 16px;border-radius:16px;background:var(--media-bg);color:var(--media-ink)}
.mus .np header{display:flex;align-items:center;gap:14px;margin-bottom:16px}
.mus .np header>div{flex:1;min-width:0}
.mus .np header h2{color:var(--media-ink);overflow-wrap:anywhere}
.mus .np header .pp{color:var(--media-muted);margin-top:0}
.mus .np .play-big{display:grid;place-items:center;flex:none;width:46px;height:46px;border:0;border-radius:50%;background:rgba(255,255,255,.94);color:var(--media-bg);padding:0;box-shadow:none}
.mus .np .play-big .mus-ic{width:18px;height:18px;fill:currentColor;stroke:currentColor;stroke-width:1.4}
.mus .np .play-big .mus-ic.play-tri{margin-left:3px}
.mus .np .btn.pri{flex:none;background:var(--hi);border:1px solid var(--hi);color:var(--media-bg);border-radius:10px;padding:7px 14px;min-height:38px;box-shadow:none;white-space:nowrap}
.mus .np .bm-overview{position:relative;height:84px;padding-bottom:0;cursor:pointer;outline-offset:4px}
.mus .np .bm-overview .bars{position:relative;width:100%;height:84px;overflow:hidden}
.mus .np .bm-overview .bars svg.w{display:block;width:100%;height:84px}
.mus .np .bm-band,.mus .np .bm-cuts{display:none}
.mus .np .bm-head{position:absolute;top:0;bottom:0;width:2px;background:#fff;border-radius:1px;z-index:2;pointer-events:none}
.mus .np .mus-wv-empty{display:grid;place-items:center;width:100%;height:84px;border-radius:8px;background:rgba(255,255,255,.04);color:var(--media-muted)}
.mus .np .secs{display:flex;gap:0;margin-top:10px}
.mus .np .secs i{height:6px;border-radius:2px;min-width:0;box-sizing:border-box}
.mus .np .secs i:not(:first-child){border-left:1px solid var(--media-bg)}
.mus .np .secs i:not(:last-child){border-right:1px solid var(--media-bg)}
.mus .np .secs i.quiet,.mus .np .secs i.q{background:#40585B}
.mus .np .secs i.build,.mus .np .secs i.b{background:#4B9AA1}
.mus .np .secs i.peak,.mus .np .secs i.k{background:var(--hi)}
.mus .np .lg{display:flex;align-items:center;gap:6px;margin-top:8px;color:var(--media-muted)}
.mus .np .lg i{display:inline-block;width:12px;height:7px;border-radius:2px;flex:none;background:#40585B}
.mus .np .lg i:not(:first-child){margin-left:10px}
.mus .np .lg i.quiet,.mus .np .lg i.q{background:#40585B}
.mus .np .lg i.build,.mus .np .lg i.b{background:#4B9AA1}
.mus .np .lg i.peak,.mus .np .lg i.k{background:var(--hi)}
.mus .np .lg .mus-bm-time{margin-left:auto;white-space:nowrap;color:var(--media-muted)}
.mus .np .beats{display:flex;align-items:flex-end;gap:4px;height:44px;margin:14px 0 8px;border-bottom:1px solid rgba(255,255,255,.1)}
.mus .np .beats i{flex:1;min-width:0;border-radius:2px 2px 0 0;background:#40585B}
.mus .np .beats i.hd1{background:var(--hi)}
.mus .np .lane-cap{display:block;color:var(--media-muted);margin-top:0}
.mus .np .bm-state-box{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:12px 14px;border-radius:var(--r-md);background:color-mix(in srgb,var(--media-ink) 8%,var(--media-bg));color:var(--media-ink);margin-top:10px}
.mus .np .bm-state-box p{color:var(--media-muted);margin-top:2px}
.mus .np .bm-state-box .btn{flex:none;background:var(--panel);color:var(--ink);border:0;border-radius:var(--r-sm);padding:6px 12px;box-shadow:none}
.mus .np .mus-bm-attn{color:var(--media-ink);background:color-mix(in srgb,var(--warn) 22%,var(--media-bg));border:1px solid color-mix(in srgb,var(--warn-line) 45%,transparent)}
.mus .np .mus-bm-attn p{color:var(--media-ink)}
.mus .sift{display:grid;grid-template-columns:1fr 1fr;gap:8px 20px;align-items:center}
.mus .sift>div{display:grid;grid-template-columns:auto minmax(0,1fr);align-items:center;gap:10px;min-width:0}
.mus .sift small{color:var(--ink-3);white-space:nowrap}
.mus .pills{display:flex;gap:6px;overflow-x:auto;scrollbar-width:none;padding:5px 1px;margin:-4px 0;min-width:0}
.mus .pills::-webkit-scrollbar{display:none}
.mus .pills button{position:relative;flex:none;min-height:32px;padding:6px 12px;border:0;border-radius:99px;color:var(--ink-3);background:var(--panel);box-shadow:inset 0 0 0 1px var(--rule);white-space:nowrap}
.mus .pills button::after{content:"";position:absolute;inset:-4px 0}
.mus .pills i{font-style:normal;margin-left:5px;color:inherit}
.mus .pills button[aria-pressed=true]{background:var(--ac-bg);color:var(--ac-soft);box-shadow:var(--inset-ac)}
.mus .box{background:var(--panel);border-radius:16px;border:0;box-shadow:var(--shadow-card);overflow:hidden;min-width:0}
.mus .trk{display:grid;grid-template-columns:40px minmax(112px,148px) minmax(0,1fr) auto auto;align-items:center;gap:16px;padding:13px 18px;border-top:1px solid var(--rule);cursor:pointer}
.mus .trk:first-child{border-top:0}
.mus .trk.on{background:var(--ac-bg)}
.mus .trk.on:first-child{border-radius:16px 16px 0 0}
.mus .trk.on:last-child{border-radius:0 0 16px 16px}
.mus .trk.on:only-child{border-radius:16px}
.mus .trk .mus-pl{display:grid;place-items:center;width:40px;height:40px;border:0;border-radius:50%;background:var(--raise);color:var(--ink);padding:0;box-shadow:none;flex:none}
.mus .trk.on .mus-pl{background:var(--ac-soft);color:#fff}
.mus .trk .mus-pl .mus-ic{width:15px;height:15px;fill:currentColor;stroke:currentColor;stroke-width:1.75}
.mus .trk .mus-pl .mus-ic.play-tri{margin-left:2px}
.mus .trk .meta-col{min-width:0}
.mus .trk .meta-col b{display:block;color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mus .trk .meta-col .pp{margin-top:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mus .trk svg.w{width:100%;height:40px;display:block}
.mus .trk .mus-wv-empty-sm{display:grid;place-items:center;width:100%;height:40px;border-radius:6px;background:var(--panel-2);color:var(--ink-4)}
.mus .trk .mt2{white-space:nowrap;color:var(--ink-3)}
.mus .trk .pick-btn{flex:none;min-height:32px;padding:5px 11px;border:1px solid var(--rule-2);border-radius:10px;background:var(--panel);color:var(--ink-2);box-shadow:none;white-space:nowrap}
.mus .trk.on .pick-btn{background:var(--panel);color:var(--ink-2)}
.mus .pad2{padding:16px 18px 12px}
.mus .pad2 .pp{margin-top:3px}
.mus .fx{padding:0 18px}
.mus .fx>div{display:grid;grid-template-columns:44px minmax(0,1fr);gap:12px;align-items:baseline;padding:10px 0;border-top:1px solid var(--rule)}
.mus .fx dt small{color:var(--ink-3)}
.mus .fx dd{color:var(--ink);overflow-wrap:anywhere}
.mus .fx dd em{font-style:normal;color:var(--ink-3)}
.mus .fx dd .mus-link{display:inline;padding:6px 0;margin:-6px 0 -6px 10px;color:var(--ac-soft);font-size:var(--ty-body-size);line-height:var(--ty-body-lh);text-decoration:underline;text-underline-offset:3px}
.mus .fx-state{padding:12px 18px;border-top:1px solid var(--rule);color:var(--ink-3)}
.mus .fx-warn{margin:0 18px 12px;padding:10px 12px;border-radius:var(--r-md);background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--warn)}
.mus .fx-warn p{margin-top:3px;color:var(--ink-2)}
.mus .pad2.acts{display:flex;align-items:center;flex-wrap:wrap;gap:8px;padding:19px 18px 12px;border-top:0}
.mus .pad2.acts .btn{min-height:32px;padding:5px 11px;border:1px solid var(--rule-2);border-radius:10px;background:var(--panel);color:var(--ink-2);box-shadow:none}
.mus .state-wrap{padding:36px 20px;display:grid;place-items:center}
.mus .skel-now{height:238px;border-radius:16px;background:var(--media-bg);opacity:.9}
.mus .skel-row{height:66px;border-top:1px solid var(--rule);background:var(--raise)}
.mus .skel-row:first-child{border-top:0}
.mus .skel-side{height:340px;border-radius:var(--r-lg);background:var(--raise)}
.mus .sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
dialog.mus-works{width:min(420px,calc(100vw - 32px));background:var(--panel);color:var(--ink);border:1px solid var(--rule-2);border-radius:var(--r-lg);padding:0;box-shadow:var(--shadow-modal)}
dialog.mus-works header{display:flex;align-items:center;justify-content:space-between;padding:16px 18px;border-bottom:1px solid var(--rule)}
dialog.mus-works .wk-list{display:grid;gap:8px;padding:14px 18px 18px;max-height:60dvh;overflow:auto}
dialog.mus-works .wk-item{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:12px;border:1px solid var(--rule);border-radius:var(--r-md);background:var(--panel);text-align:left;width:100%}
dialog.mus-works .wk-item small{color:var(--ink-3)}
@media (hover:hover){
  .mus .trk:hover:not(.on){background:var(--panel-2)}
  .mus .pills button:hover:not([aria-pressed=true]){background:var(--panel-2);color:var(--ink)}
  .mus .drop .btn:hover:not(:disabled),.mus .trk .pick-btn:hover:not(:disabled),.mus .pad2.acts .btn:hover:not(:disabled){background:var(--panel-2);border-color:var(--ac-2);color:var(--ink)}
  .mus .np .btn.pri:hover:not(:disabled){opacity:.92}
  .mus .bare:hover{text-decoration:underline;text-underline-offset:2px}
  dialog.mus-works .wk-item:hover{background:var(--ac-bg);border-color:var(--ac-2)}
}
@media (max-width:960px){
  .mus .two{grid-template-columns:minmax(0,1fr)}
}
@media (max-width:860px){
  .mus .hd{margin-bottom:16px}
  .mus .mus-pick-bar{flex-wrap:wrap}
  .mus .drop{flex-wrap:wrap;padding:7px 8px 7px 6px}
  .mus .drop input{flex:1 1 100%;min-height:40px;font-size:var(--ty-body-size);line-height:var(--ty-body-lh)}
  .mus .drop .btn{flex:1;min-height:38px}
  .mus .under{flex-wrap:nowrap;align-items:center}
  .mus .under .bare{flex:none;min-height:32px;white-space:nowrap}
  .mus .np header{flex-wrap:wrap}
  .mus .np header .pp{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .mus .np header .btn.pri{flex:1 1 100%;min-height:38px}
  .mus .np .lg{flex-wrap:nowrap}
  .mus .np .lg .mus-bm-time{display:none!important}
  .mus .sift{grid-template-columns:minmax(0,1fr);gap:8px}
  .mus .pills button{min-height:32px;padding:6px 12px}
  .mus .trk{grid-template-columns:40px minmax(0,1fr) auto;gap:8px 12px;padding:14px 16px}
  .mus .trk svg.w,.mus .trk .mus-wv-empty-sm{grid-column:1/-1;grid-row:2}
  .mus .trk .mt2{display:none}
  .mus .trk .pick-btn{min-height:32px;padding:5px 11px}
  .mus .pad2.acts .btn{min-height:32px;padding:5px 11px}
  .mus .drop .btn,.mus .np header .btn.pri{position:relative}
  .mus .drop .btn::after,.mus .np header .btn.pri::after{content:"";position:absolute;inset:-2px 0}
  .mus .under .bare,.mus .trk .pick-btn,.mus .pad2.acts .btn{position:relative}
  .mus .under .bare::after,.mus .trk .pick-btn::after,.mus .pad2.acts .btn::after{content:"";position:absolute;inset:-5px 0}
  .mus .fx dd .mus-link{position:relative;display:inline-block;padding:0;margin:0 0 0 10px}
  .mus .fx dd .mus-link::after{content:"";position:absolute;inset:-10px 0}
  .mus .mus-pick-bar .btn,.mus .note-bar .btn,.mus .np .bm-state-box .btn{min-height:40px}
}
@media (prefers-reduced-motion:reduce){
  .mus *{transition:none!important;animation:none!important}
}
`);

const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const playIcon = playing => playing
  ? '<svg class="mus-ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>'
  : '<svg class="mus-ic play-tri" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>';
const folderPlusIcon = '<svg class="mus-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.7-.9l-.8-1.2A2 2 0 0 0 7.9 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2z"/><path d="M12 10v6M9 13h6"/></svg>';

function ensureStyles() {
  if (!document.adoptedStyleSheets.includes(sheet)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  }
}

export function validatePickerReturn(returnTo) {
  if (!returnTo || typeof returnTo !== 'object') return null;
  const {screen, projectId, jobId, draftKey} = returnTo;
  if (!ALLOWED_SOURCES.has(screen)) return null;
  if (typeof projectId !== 'string' || !SAFE_ID_RE.test(projectId)) return null;
  if (jobId != null && jobId !== '' && (typeof jobId !== 'string' || !SAFE_ID_RE.test(jobId))) return null;
  if (draftKey != null && draftKey !== '' && (typeof draftKey !== 'string' || !SAFE_ID_RE.test(draftKey))) return null;
  const normalized = {screen, projectId};
  if (jobId) normalized.jobId = jobId;
  if (draftKey) normalized.draftKey = draftKey;
  return normalized;
}

function readStoredToken() {
  try {
    const raw = sessionStorage.getItem(PICKER_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    const returnTo = validatePickerReturn(parsed?.returnTo);
    if (!parsed?.token || !returnTo) {
      sessionStorage.removeItem(PICKER_KEY);
      return null;
    }
    return {...parsed, returnTo};
  } catch {
    return null;
  }
}

export function clearMusicPickerToken() {
  try { sessionStorage.removeItem(PICKER_KEY); } catch { /* ignore storage restrictions */ }
}

function storePickerResult(token, result) {
  if (!token) return;
  try {
    sessionStorage.setItem(PICKER_RESULT_PREFIX + token, JSON.stringify(result));
  } catch { /* ignore */ }
}

export function readMusicPickerResult(token) {
  if (!token) return null;
  try {
    const raw = sessionStorage.getItem(PICKER_RESULT_PREFIX + token);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

/**
 * Open the shared music page to pick a track for cut or direct.
 * Switching projects clears any previous picker token so works never bleed together.
 */
export function chooseTrack(options = {}) {
  const returnTo = validatePickerReturn(options.returnTo);
  if (!returnTo) {
    throw Object.assign(new Error('只支持从配乐卡点、脚本直出或剪辑方案进来选歌'), {state: 'error', code: 'invalid_return_to'});
  }
  const previous = readStoredToken();
  if (previous) clearMusicPickerToken();
  const token = globalThis.crypto?.randomUUID?.() || `mp-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  const record = {
    token,
    returnTo,
    projectTitle: typeof options.projectTitle === 'string' && options.projectTitle.trim() ? options.projectTitle.trim() : null,
    currentTrackId: options.trackId ?? null,
    revision: options.revision ?? null,
    draft: options.draft && typeof options.draft === 'object' ? {...options.draft} : {},
    createdAt: Date.now(),
  };
  try {
    sessionStorage.setItem(PICKER_KEY, JSON.stringify(record));
  } catch { /* ignore */ }
  if (options.navigate !== false) {
    go('music', {
      projectId: returnTo.projectId,
      jobId: returnTo.jobId,
      draftKey: returnTo.draftKey,
      returnTo,
      draft: {musicPickerToken: token, ...record.draft},
    });
  }
  return record;
}

function formatDurationClock(value) {
  return mmss(value);
}

function speedText(track) {
  if (track.beat?.status === 'done' && Array.isArray(track.beat.beats) && track.beat.beats.length > 1) {
    return `每分钟 ${beatMetrics(track.beat).bpm} 拍`;
  }
  return {queued: '排队找拍子', analyzing: '正在找拍子', failed: '拍子没找出来'}[track.beat?.status] || '还没找拍子';
}

function rowHint(track) {
  if (typeof track.subtitle === 'string' && track.subtitle.trim()) return track.subtitle.trim();
  const sections = track.beat?.status === 'done' ? track.beat.sections : null;
  if (Array.isArray(sections) && sections.length) {
    const firstPeak = sections.find(s => s.kind === 'peak');
    if (firstPeak && firstPeak.start > 0) return `副歌 ${formatDurationClock(firstPeak.start)} 进来`;
    if (sections[0].kind === 'quiet' && sections.some(s => s.kind !== 'quiet')) return '开头安静，慢慢起来';
    if (sections.every(s => s.kind === 'build')) return '一直很稳，适合垫口播';
  }
  return track.artist || SOURCE_LONG[track.platform] || '本机音频';
}

function normalizePeaks(track) {
  if (!Array.isArray(track?.peaks) || !track.peaks.length) return [];
  const raw = track.peaks.map(Number);
  if (raw.some(v => !Number.isFinite(v))) return [];
  const clamped = raw.map(v => Math.max(0, v));
  const maxVal = Math.max(...clamped);
  if (maxVal <= 0) return clamped.map(() => 0);
  return clamped.map(v => v / maxVal);
}

function draftWaveSvg(track, bars, h, brightColor, quietColor, emptyClass) {
  const peaks = normalizePeaks(track);
  if (!peaks.length) {
    return `<div class="${emptyClass}" role="status">波形没读到</div>`;
  }
  const step = peaks.length / bars;
  const w = 4;
  const rects = [];
  for (let i = 0; i < bars; i++) {
    const start = Math.floor(i * step);
    const end = Math.max(start + 1, Math.floor((i + 1) * step));
    let v = 0;
    for (let j = start; j < end && j < peaks.length; j++) {
      if (peaks[j] > v) v = peaks[j];
    }
    const bh = Math.max(2, Math.round(v * h * 10) / 10);
    const y = Math.round(((h - bh) / 2) * 10) / 10;
    const fill = v > 0.62 ? brightColor : quietColor;
    rects.push(`<rect x="${i * w}" y="${y}" width="2.4" height="${bh}" rx="1" fill="${fill}"/>`);
  }
  return `<svg class="w" viewBox="0 0 ${bars * w} ${h}" preserveAspectRatio="none" aria-hidden="true">${rects.join('')}</svg>`;
}

function miniWaveSvg(track) {
  return draftWaveSvg(track, 150, 40, 'var(--sec-peak)', 'var(--sec-quiet)', 'mus-wv-empty-sm ty-note');
}

function hasValidBeatEnergy(beat) {
  return Array.isArray(beat?.beats) && beat.beats.length > 0 &&
    Array.isArray(beat?.beat_energy) &&
    beat.beat_energy.length === beat.beats.length &&
    beat.beat_energy.every(v => typeof v === 'number' && Number.isFinite(v));
}

function isDownbeat(beatTime, downbeats) {
  return downbeats.some(d => Math.abs(d - beatTime) < 1e-4);
}

function resolveBeatWindow(beat, t, barCount, prevWindow) {
  const downbeats = Array.isArray(beat?.downbeats) ? beat.downbeats : [];
  const totalBars = downbeats.length;
  if (!totalBars) return null;
  const size = Math.min(totalBars, barCount);
  if (t <= 0) {
    const firstPeak = (beat.sections || []).find(s => s.kind === 'peak' && s.start > 0);
    if (firstPeak) {
      const peakBar = Math.max(1, Math.min(totalBars, downbeats.filter(d => d <= firstPeak.start + 0.05).length || 1));
      const endBar = Math.min(totalBars, Math.max(size, peakBar));
      const startBar = Math.max(1, endBar - size + 1);
      return {startBar, endBar};
    }
    return {startBar: 1, endBar: size};
  }
  const curBar = Math.max(1, Math.min(totalBars, barAt(beat, t) || 1));
  if (prevWindow && curBar >= prevWindow.startBar && curBar <= prevWindow.endBar &&
      (prevWindow.endBar - prevWindow.startBar + 1) === size) {
    return prevWindow;
  }
  let startBar;
  if (prevWindow && curBar > prevWindow.endBar && curBar <= prevWindow.endBar + size) {
    startBar = prevWindow.endBar + 1;
  } else {
    startBar = Math.floor((curBar - 1) / size) * size + 1;
  }
  if (startBar + size - 1 > totalBars) {
    startBar = Math.max(1, totalBars - size + 1);
  }
  return {startBar, endBar: Math.min(totalBars, startBar + size - 1)};
}

function laneCaption(track, win, hasEnergy) {
  if (track.beat?.status !== 'done' || !Array.isArray(track.beat.downbeats) || !track.beat.downbeats.length) {
    return '分析好以后会标出每一小节的拍子';
  }
  if (!hasEnergy) {
    return win ? `第 ${win.startBar} 到 ${win.endBar} 小节，这首没测到每拍的强弱` : '这首没测到每拍的强弱';
  }
  if (!win) return '换镜头会优先落在高的那几拍';
  return `第 ${win.startBar} 到 ${win.endBar} 小节，换镜头会优先落在高的那几拍`;
}

function sectionBarsHtml(beat, duration) {
  const sections = Array.isArray(beat?.sections) ? beat.sections : [];
  if (!sections.length) return '';
  const items = sections.map(s => {
    const span = Math.max(0, (Number(s.end) || 0) - (Number(s.start) || 0));
    const kind = s.kind === 'peak' ? 'peak' : (s.kind === 'build' ? 'build' : 'quiet');
    return `<i class="${kind}" data-flex="${span}"></i>`;
  }).join('');
  return `<div class="secs" aria-hidden="true">${items}</div>`;
}

function metaText(m, t, showClock, narrow) {
  const dur = formatDurationClock(m.duration_seconds);
  const timePart = (narrow && showClock) ? `${mmss(t)} / ${dur}` : dur;
  return [m.artist, timePart, speedText(m)].filter(Boolean).join('，');
}

function sourceKey(track) {
  return track.platform === 'netease_client' ? 'netease' : (track.platform || 'local');
}

function summarizeHead(tracks) {
  if (!tracks.length) return '还没有歌';
  const done = tracks.filter(t => t.beat?.status === 'done').length;
  const busy = tracks.filter(t => ['queued', 'analyzing'].includes(t.beat?.status)).length;
  const failed = tracks.filter(t => t.beat?.status === 'failed').length;
  if (done === tracks.length) return `${tracks.length} 首，都标好了拍子和高潮位置`;
  const parts = [`${tracks.length} 首`];
  if (done) parts.push(`${done} 首已标好拍子`);
  if (busy) parts.push(`${busy} 首在分析`);
  if (failed) parts.push(`${failed} 首没标出来`);
  return parts.join('，');
}

function safeUrl(value) {
  if (typeof value !== 'string') return null;
  return /^https?:\/\//i.test(value) ? value : null;
}

function formatClockTime(date = new Date()) {
  const hh = String(date.getHours()).padStart(2, '0');
  const mm = String(date.getMinutes()).padStart(2, '0');
  return `${hh}:${mm}`;
}

export function mount(ctx) {
  ensureStyles();
  const {root, signal, onDispose, draft = {}} = ctx;
  const player = document.getElementById('music-player');
  const folderDialog = document.getElementById('folder-dialog');
  const folderForm = document.getElementById('folder-form');

  // Resolve picker context and strictly clear stale tokens when switching works.
  let activeToken = readStoredToken();
  let pickerAlert = null;
  let pickerContext = null;

  const incomingReturn = ctx.returnTo !== undefined ? validatePickerReturn(ctx.returnTo) : null;
  if (ctx.returnTo !== undefined && !incomingReturn) {
    clearMusicPickerToken();
    activeToken = null;
    pickerAlert = {tone: 'warn', text: '来源信息不对，已按普通浏览打开音乐库。'};
  } else if (incomingReturn) {
    if (activeToken && activeToken.returnTo.projectId !== incomingReturn.projectId) {
      clearMusicPickerToken();
      activeToken = null;
    }
    if (!activeToken || activeToken.returnTo.screen !== incomingReturn.screen ||
        activeToken.returnTo.projectId !== incomingReturn.projectId) {
      pickerContext = {
        token: null,
        returnTo: incomingReturn,
        projectTitle: ctx.project?.title || null,
        revision: ctx.revision ?? null,
        draft: draft.musicPickerToken ? {} : {...draft},
      };
    } else {
      pickerContext = activeToken;
    }
  } else if (activeToken) {
    if (ctx.projectId && activeToken.returnTo.projectId !== ctx.projectId) {
      clearMusicPickerToken();
      activeToken = null;
    } else if (draft.musicPickerToken && draft.musicPickerToken === activeToken.token) {
      pickerContext = activeToken;
    } else {
      // Normal navigation from the sidebar clears any leftover picker token.
      clearMusicPickerToken();
      activeToken = null;
    }
  }

  let tracks = [];
  let taxonomy = {sections: [], tag_categories: [], display: {filter_order: [], panel_order: [], panel_title: '这首歌的标签'}};
  let settings = {egress: {state: 'configured'}, account: {state: 'configured'}};
  let selectedId = pickerContext?.currentTrackId || null;
  let filterSource = 'all';
  const selectedTags = new Set();
  let paste = typeof draft.musicLink === 'string' ? draft.musicLink : '';
  let importJob = null;
  let importBanner = null;
  let loadState = 'loading';
  let loadDetail = '';
  let lastSuccessTime = null;
  let pollTimer = null;
  let rafId = null;
  let beatMap = null;
  let beatWindow = null;
  let renderedBeatKey = null;
  let lastPlayingId = null;
  let loadAbort = null;
  let disposed = false;
  const narrowMedia = window.matchMedia('(max-width: 860px)');
  const optimistic = new Map();

  root.innerHTML = `<div class="mus ty-body" data-screen-owner="music">
    <div data-picker-host></div>
    <div data-offline-host></div>
    <header class="hd" data-design-id="music-head" data-design-component="screen-head">
      <div><h1 class="ty-page-title">音乐库</h1><small class="pp ty-note" data-head-sub>正在读取曲目</small></div>
    </header>
    <form class="drop" data-design-id="music-link" data-design-component="linkbox" id="music-link-form">
      <label class="sr-only field-label" data-field for="mlink">分享链接</label>
      <input class="ty-body" id="mlink" type="text" placeholder="粘贴网易云音乐或汽水音乐的分享链接" value="${esc(paste)}">
      <button class="btn ty-body" type="submit" data-import-btn>导入</button>
      <button class="btn ty-body" type="button" data-from-folder>${folderPlusIcon}<span>从文件夹选</span></button>
    </form>
    <small class="pp under ty-note" data-design-id="music-hint" data-design-component="row" hidden></small>
    <div data-alert-host aria-live="polite"></div>
    <div data-body-host></div>
  </div>`;

  const $ = sel => root.querySelector(sel);
  const $$ = sel => [...root.querySelectorAll(sel)];

  const categories = () => Object.fromEntries((taxonomy.tag_categories || []).map(c => [c.id, c]));
  const tagNames = () => Object.fromEntries((taxonomy.tag_categories || []).flatMap(c => (c.tags || []).map(t => [t.id, t.name])));
  const filterOrder = () => (taxonomy.display?.filter_order || []).filter(g => categories()[g]);
  const panelOrder = () => (taxonomy.display?.panel_order || []).filter(g => categories()[g]);
  const tagIds = (m, g) => (m?.tags?.status === 'done' && Array.isArray(m.tags[g]) ? m.tags[g] : []);
  const srcOK = m => filterSource === 'all' || sourceKey(m) === filterSource;
  const groupOK = (m, g) => {
    const ids = [...selectedTags].filter(id => id.split('.')[0] === g);
    return !ids.length || ids.some(id => tagIds(m, g).includes(id));
  };
  const visible = m => srcOK(m) && filterOrder().every(g => groupOK(m, g));
  const current = () => tracks.find(t => t.file_sha256 === selectedId) || tracks.filter(visible)[0] || tracks[0] || null;
  const busy = () => tracks.some(t => ['beat', 'tags'].some(part => ['queued', 'analyzing'].includes(t[part]?.status)));

  function stopMedia() {
    cancelAnimationFrame(rafId);
    rafId = null;
    beatMap?.destroy();
    beatMap = null;
    beatWindow = null;
    renderedBeatKey = null;
    lastPlayingId = null;
  }

  function applyOptimistic(list) {
    return list.map(item => {
      const override = optimistic.get(item.file_sha256);
      return override ? {...item, ...override} : item;
    });
  }

  function clearAllFilters() {
    filterSource = 'all';
    selectedTags.clear();
    paint();
  }

  function activeFilterSummary() {
    const names = tagNames();
    const parts = [];
    if (filterSource !== 'all') parts.push(SOURCE_LABELS[filterSource] || filterSource);
    for (const id of selectedTags) parts.push(names[id] || id);
    return parts.join('、') || '当前条件';
  }

  function schedulePoll() {
    clearTimeout(pollTimer);
    if (disposed || signal.aborted) return;
    if (busy() || importJob?.state === 'importing') {
      pollTimer = setTimeout(() => {
        if (disposed || signal.aborted) return;
        refreshSilently();
      }, 1000);
    }
  }

  async function refreshSilently() {
    try {
      if (importJob?.state === 'importing') {
        const res = await request(`/api/review/imports/${encodeURIComponent(importJob.id)}`, {signal});
        if (disposed || signal.aborted) return;
        importJob = res.job;
        if (importJob?.state === 'duplicate') {
          importBanner = {tone: 'ok', text: `《${importJob.title || '这首歌'}》已经在库里了，没有重新下载。`};
        } else if (importJob?.state === 'member') {
          importBanner = {tone: 'warn', text: `《${importJob.title || '这首歌'}》需要网易云会员才能下载，库里没有新增。`};
        } else if (importJob?.state === 'error') {
          importBanner = {tone: 'warn', text: importJob.reason || '没导入成功，请检查链接后再试。'};
        } else if (importJob?.state === 'complete') {
          importBanner = {tone: 'ok', text: '导入完成，已加入音乐库。'};
        }
      }
      const res = await run('music.list', pickerContext ? {returnTo: pickerContext.returnTo} : {}, {signal});
      if (disposed || signal.aborted) return;
      applyListPayload(res.data);
      paint();
      schedulePoll();
    } catch (error) {
      if (disposed || signal.aborted) return;
      if (error?.state === 'offline') {
        loadState = 'offline';
        paint();
      } else {
        pickerAlert = {tone: 'warn', text: error?.message || '刷新失败，刚才的歌还在。'};
        paintAlerts();
        schedulePoll();
      }
    }
  }

  function applyListPayload(data) {
    if (!Array.isArray(data?.tracks)) {
      throw Object.assign(new Error('音乐没读到，收过的歌还在'), {state: 'error'});
    }
    tracks = applyOptimistic(data.tracks);
    if (data.taxonomy) taxonomy = data.taxonomy;
    if (data.settings) settings = data.settings;
    if (data.returnContext && pickerContext) {
      pickerContext = {
        ...pickerContext,
        returnTo: data.returnContext.returnTo,
        projectTitle: data.returnContext.projectTitle || pickerContext.projectTitle,
        revision: data.returnContext.revision ?? pickerContext.revision,
      };
    }
    if (!selectedId || !tracks.some(t => t.file_sha256 === selectedId)) {
      selectedId = tracks[0]?.file_sha256 || null;
    }
    lastSuccessTime = formatClockTime();
    loadState = 'ready';
    loadDetail = '';
  }

  async function loadTracks() {
    loadAbort?.abort();
    loadAbort = new AbortController();
    const combined = AbortSignal.any([signal, loadAbort.signal]);
    const bodyHost = $('[data-body-host]');
    if (!tracks.length) {
      loadState = 'loading';
      bodyHost.innerHTML = `<div class="two"><div class="stack"><div class="skel-now" aria-hidden="true"></div><div class="box"><div class="skel-row"></div><div class="skel-row"></div><div class="skel-row"></div></div></div><div class="skel-side" aria-hidden="true"></div></div>`;
    }
    const stopLoading = delayedLoading(bodyHost, combined, () => loadAbort?.abort());
    try {
      const payload = pickerContext ? {returnTo: pickerContext.returnTo} : {};
      const res = await run('music.list', payload, {signal: combined});
      if (combined.aborted || disposed) return;
      stopLoading();
      applyListPayload(res.data);
      paint();
      schedulePoll();
    } catch (error) {
      if (combined.aborted || disposed) return;
      stopLoading();
      if (error?.code === 'context_changed' && pickerContext) {
        clearMusicPickerToken();
        pickerContext = null;
        pickerAlert = {tone: 'warn', text: '作品或草稿已经换了，已退出选歌模式。'};
        return loadTracks();
      }
      if (error?.code === 'invalid_return_to' && pickerContext) {
        clearMusicPickerToken();
        pickerContext = null;
        pickerAlert = {tone: 'warn', text: '来源信息不对，已按普通浏览打开音乐库。'};
        return loadTracks();
      }
      loadState = error?.state || 'error';
      loadDetail = typeof error?.told === 'string' ? error.told.trim() : '';
      paint();
    }
  }

  function paintPickerBar() {
    const host = $('[data-picker-host]');
    if (!pickerContext) {
      host.innerHTML = '';
      return;
    }
    const title = pickerContext.projectTitle || ctx.project?.title || '当前作品';
    host.innerHTML = `<div class="mus-pick-bar" role="region" aria-label="选歌返回" data-music-picker-bar>
      <strong class="ty-row-title" data-typo-role="heading">${glyph('music')}<span>给《${esc(title)}》选歌</span></strong>
      <button class="btn ty-body" type="button" data-cancel-pick>不选了，回去</button>
    </div>`;
    host.querySelector('[data-cancel-pick]').onclick = handleCancelPick;
  }

  function paintOffline() {
    const host = $('[data-offline-host]');
    const isOffline = loadState === 'offline';
    host.innerHTML = isOffline
      ? `<div class="offline-bar ty-body" role="alert">${glyph('link')}<span>制作台停了。填过的都还在，重新打开就接着用。</span></div>`
      : '';
    const importBtn = $('[data-import-btn]');
    const folderBtn = $('[data-from-folder]');
    if (importBtn) importBtn.disabled = isOffline || importJob?.state === 'importing';
    if (folderBtn) folderBtn.disabled = isOffline;
  }

  function paintHint() {
    const hint = $('[data-design-id="music-hint"]');
    const egress = settings?.egress?.state;
    if (!hint) return;
    if (egress === 'configured') {
      hint.hidden = true;
      hint.innerHTML = '';
      return;
    }
    hint.hidden = false;
    const isUnreadable = egress === 'unreadable' || egress === 'denied';
    const text = isUnreadable
      ? '音乐下载设置读不出来，粘贴链接先用不了；文件夹里的歌照常能收'
      : '音乐下载还没配好，粘贴链接先用不了；文件夹里的歌照常能收';
    const actionText = isUnreadable ? '去看看' : '去配好';
    hint.innerHTML = `<i class="dot warn" aria-hidden="true"></i><span>${text}</span><button class="btn ty-note bare sm" type="button" data-go-settings>${actionText}</button>`;
    hint.querySelector('[data-go-settings]').onclick = () => go('settings');
  }

  function paintAlerts() {
    const host = $('[data-alert-host]');
    const bars = [];
    if (pickerAlert) {
      bars.push(`<div class="note-bar ${pickerAlert.tone === 'ok' ? 'ok' : ''}" role="${pickerAlert.tone === 'ok' ? 'status' : 'alert'}"><p>${esc(pickerAlert.text)}</p></div>`);
    }
    if (importBanner) {
      bars.push(`<div class="note-bar ${importBanner.tone === 'ok' ? 'ok' : ''}" role="${importBanner.tone === 'ok' ? 'status' : 'alert'}"><p>${esc(importBanner.text)}</p></div>`);
    }
    if (loadState !== 'ready' && loadState !== 'loading' && tracks.length) {
      const msg = loadState === 'denied'
        ? '音乐库所在的文件夹不让读，刚才的歌还在'
        : loadState === 'expired'
          ? '网页配对已过期，刚才的歌还在'
          : `音乐没读到，收过的歌还在${lastSuccessTime ? `（这是 ${esc(lastSuccessTime)} 读到的）` : ''}`;
      bars.push(`<div class="note-bar" role="alert"><p>${msg}</p><button class="btn ty-note" type="button" data-retry-load>再试一次</button></div>`);
    }
    host.innerHTML = bars.join('');
    host.querySelector('[data-retry-load]')?.addEventListener('click', () => loadTracks());
  }

  function filterHtml() {
    const cats = categories();
    const names = tagNames();
    const srcCounts = [
      ['all', '全部', tracks.length],
      ['qishui', '汽水', tracks.filter(t => sourceKey(t) === 'qishui').length],
      ['netease', '网易云', tracks.filter(t => sourceKey(t) === 'netease').length],
      ['local', '本机文件', tracks.filter(t => sourceKey(t) === 'local').length],
    ].filter(([k, , n]) => k === 'all' || n > 0 || filterSource === k);

    const groups = [`<div><small class="ty-note">来源</small><div class="pills" role="group" aria-label="来源">${
      srcCounts.map(([k, label, n]) =>
        `<button class="ty-note" type="button" data-src="${esc(k)}" aria-pressed="${filterSource === k}">${esc(label)}<i>${n}</i></button>`
      ).join('')
    }</div></div>`];

    for (const g of filterOrder()) {
      const cat = cats[g];
      if (!cat) continue;
      const base = tracks.filter(m => srcOK(m) && filterOrder().every(other => other === g || groupOK(m, other)));
      const keys = (cat.tags || [])
        .filter(t => t.status === 'active')
        .map(t => ({id: t.id, n: base.filter(m => tagIds(m, g).includes(t.id)).length}))
        .filter(({id, n}) => n > 0 || selectedTags.has(id));
      if (!keys.length) continue;
      const hasSelected = [...selectedTags].some(id => id.split('.')[0] === g);
      groups.push(`<div><small class="ty-note">${esc(cat.name)}</small><div class="pills" role="group" aria-label="${esc(cat.name)}"><button class="ty-note" type="button" data-clear-group="${esc(g)}" aria-pressed="${!hasSelected}">全部<i>${base.length}</i></button>${
        keys.map(({id, n}) =>
          `<button class="ty-note" type="button" data-tag="${esc(id)}" aria-pressed="${selectedTags.has(id)}">${esc(names[id] || id)}<i>${n}</i></button>`
        ).join('')
      }</div></div>`);
    }
    return `<div class="sift" data-design-id="music-filter" data-design-component="chip">${groups.join('')}</div>`;
  }

  function beatFailureHtml(beat) {
    const unreadable = beat?.failure?.code === 'audio_unreadable';
    const text = unreadable
      ? '这首的音频文件读不出来，换一个文件再收进来试试。'
      : '分析到一半出错了，可以再试一次。';
    return `<div class="bm-state-box mus-bm-attn" role="alert"><div><strong class="ty-row-title">节拍没分析出来</strong><p class="ty-note">${text}</p></div>${
      unreadable ? '' : '<button class="btn ty-note" type="button" data-retry-part="beat">重新找拍子</button>'
    }</div>`;
  }

  function nowPlayingHtml(m) {
    const playing = Boolean(player && player.dataset.id === m.file_sha256 && !player.paused);
    const meta = metaText(m, 0, false, narrowMedia.matches);
    const actionLabel = pickerContext ? '用在这件作品里' : '用在作品里';
    const done = m.beat?.status === 'done' && Array.isArray(m.beat.beats) && m.beat.beats.length > 0;
    const win = done ? resolveBeatWindow(m.beat, 0, narrowMedia.matches ? 4 : 8, null) : null;
    const hasEnergy = done && hasValidBeatEnergy(m.beat);
    return `<section class="np" data-design-id="music-now" data-design-component="nowplaying">
      <header>
        <button class="play-big" type="button" data-toggle-music aria-label="${playing ? '暂停' : '播放'}${esc(m.title)}">${playIcon(playing)}</button>
        <div><h2 class="sec-title ty-secondary-page-title">${esc(m.title)}</h2><small class="pp ty-note" data-np-meta>${esc(meta)}</small></div>
        <button class="btn ty-row-title pri" type="button" data-use-track="${esc(m.file_sha256)}"${loadState === 'offline' ? ' disabled' : ''}>${actionLabel}</button>
      </header>
      <div class="bm-host"></div>
      <div class="beats" data-beats-lane aria-hidden="true"${done ? '' : ' hidden'}></div>
      <small class="pp ty-note lane-cap" data-lane-cap${done ? '' : ' hidden'}>${esc(laneCaption(m, win, hasEnergy))}</small>
    </section>`;
  }

  function listHtml(shown, currentTrack) {
    const actionLabel = pickerContext ? '选这首' : '用在作品里';
    const rows = shown.map(track => {
      const active = currentTrack?.file_sha256 === track.file_sha256;
      const playing = Boolean(player && player.dataset.id === track.file_sha256 && !player.paused);
      return `<div class="trk${active ? ' on' : ''}" data-track="${esc(track.file_sha256)}" data-selected="${active}">
        <button class="mus-pl" type="button" data-play="${esc(track.file_sha256)}" aria-label="${playing ? '暂停' : '试听'}${esc(track.title)}">${playIcon(playing)}</button>
        <div class="meta-col"><b class="ty-row-title">${esc(track.title)}</b><small class="pp ty-note">${esc(rowHint(track))}</small></div>
        ${miniWaveSvg(track)}
        <small class="mt2 ty-note">${esc(formatDurationClock(track.duration_seconds))}，${esc(speedText(track))}</small>
        <button class="btn ty-note sm pick-btn" type="button" data-use-track="${esc(track.file_sha256)}"${loadState === 'offline' ? ' disabled' : ''}>${actionLabel}</button>
      </div>`;
    }).join('');
    return `<section class="box" data-design-id="music-list" data-design-component="songlist">${rows}</section>`;
  }

  function factsHtml(m) {
    const cats = categories();
    const names = tagNames();
    const order = panelOrder();
    let body = '';
    if (m.tags?.status === 'failed') {
      const unreadable = m.tags.failure?.code === 'audio_unreadable';
      body = `<div class="fx-warn" role="alert"><strong class="ty-row-title">标签没标出来</strong><p class="ty-note">${
        unreadable ? '这首音频读不出来，换一个文件再收进来试试。' : '分析到一半出错了，可以点下面重新标注。'
      }</p></div>`;
    } else if (['queued', 'analyzing'].includes(m.tags?.status)) {
      body = `<div class="fx-state ty-note">正在听这首歌，马上标出风格和情绪</div>`;
    } else {
      const items = order.map(g => {
        const cat = cats[g];
        if (!cat) return '';
        let value = '';
        if (g === 'voice' && m.tags?.voice_uncertain) {
          value = `<em>${esc(cat.uncertain_text || '拿不准')}</em>`;
        } else {
          const ids = tagIds(m, g);
          if (ids.length) {
            const labels = ids.map(id => names[id] || id).join(g === 'instrument' ? '、' : '，');
            const styleSuffix = g === 'genre' && m.tags?.style ? `，${m.tags.style}` : '';
            value = esc(labels + styleSuffix);
          } else {
            value = `<em>${esc(cat.empty_text || '暂无记录')}</em>`;
          }
        }
        return `<div><dt><small class="ty-note">${esc(cat.name)}</small></dt><dd class="ty-body">${value}</dd></div>`;
      }).join('');
      const origin = safeUrl(m.original_url);
      const sourceRow = `<div><dt><small class="ty-note">来源</small></dt><dd class="ty-body">${esc(SOURCE_LONG[m.platform] || '本机文件')}${
        origin ? `<a class="mus-link ty-body" href="${esc(origin)}" target="_blank" rel="noopener noreferrer">打开原页面</a>` : ''
      }</dd></div>`;
      body = `<dl class="fx">${items}${sourceRow}</dl>`;
    }
    const busyBeat = ['queued', 'analyzing'].includes(m.beat?.status);
    const busyTags = ['queued', 'analyzing'].includes(m.tags?.status);
    const off = loadState === 'offline';
    return `<aside class="box" data-design-id="music-facts" data-design-component="card">
      <div class="pad2"><h2 class="sec-title ty-card-title">${esc(taxonomy.display?.panel_title || '这首歌的标签')}</h2><small class="pp ty-note">AI 听过以后写的</small></div>
      ${body}
      <div class="pad2 acts">
        <button class="btn ty-note sm" type="button" data-retry-part="beat"${busyBeat || off ? ' disabled' : ''}>${busyBeat ? '正在找拍子' : '重新找拍子'}</button>
        <button class="btn ty-note sm" type="button" data-retry-part="tags"${busyTags || off ? ' disabled' : ''}>${busyTags ? '正在标注' : '重新标注'}</button>
      </div>
    </aside>`;
  }

  function renderBeatLane(m, t) {
    const laneEl = $('[data-beats-lane]');
    const cap = $('[data-lane-cap]');
    if (!laneEl || !m) return;
    const done = m.beat?.status === 'done' && Array.isArray(m.beat.beats) && m.beat.beats.length > 0;
    if (!done) {
      laneEl.hidden = true;
      if (cap) cap.hidden = true;
      renderedBeatKey = null;
      beatWindow = null;
      return;
    }
    laneEl.hidden = false;
    if (cap) cap.hidden = false;
    const barCount = narrowMedia.matches ? 4 : 8;
    const hasEnergy = hasValidBeatEnergy(m.beat);
    const downbeats = Array.isArray(m.beat.downbeats) ? m.beat.downbeats : [];
    const nextWin = resolveBeatWindow(m.beat, t, barCount, beatWindow);
    const nextKey = nextWin
      ? `${m.file_sha256}|${barCount}|${nextWin.startBar}-${nextWin.endBar}|${hasEnergy ? 1 : 0}`
      : `${m.file_sha256}|${barCount}|nobar|${hasEnergy ? 1 : 0}`;
    if (nextKey === renderedBeatKey) return;
    beatWindow = nextWin;
    renderedBeatKey = nextKey;
    laneEl.dataset.beatWindow = nextWin ? `${nextWin.startBar}-${nextWin.endBar}` : '';
    laneEl.dataset.energyMissing = hasEnergy ? '0' : '1';

    let indices = [];
    if (nextWin && downbeats.length) {
      const startTime = downbeats[nextWin.startBar - 1];
      const endTime = nextWin.endBar < downbeats.length ? downbeats[nextWin.endBar] : Infinity;
      m.beat.beats.forEach((b, i) => {
        if (b >= startTime - 1e-4 && b < endTime - 1e-4) indices.push(i);
      });
    } else {
      indices = m.beat.beats.slice(0, barCount * 4).map((_, i) => i);
    }

    laneEl.innerHTML = indices.map(i => {
      const b = m.beat.beats[i];
      const energy = hasEnergy ? Math.max(0, Math.min(1, m.beat.beat_energy[i])) : null;
      const pct = energy === null ? 50 : Math.round((28 + 72 * energy) * 10) / 10;
      const cls = isDownbeat(b, downbeats) ? ' class="hd1"' : '';
      const eAttr = energy === null ? '' : ` data-energy="${energy.toFixed(4)}"`;
      return `<i${cls} data-beat-index="${i}"${eAttr} data-height="${pct}"></i>`;
    }).join('');
    laneEl.querySelectorAll('[data-height]').forEach(el => {
      el.style.height = `${el.dataset.height}%`;
    });
    if (cap) cap.textContent = laneCaption(m, nextWin, hasEnergy);
  }

  function paintProgress() {
    const m = current();
    if (!m || disposed) return;
    const isCurrent = Boolean(player && player.dataset.id === m.file_sha256);
    const t = isCurrent ? (Number(player.currentTime) || 0) : 0;
    const playing = Boolean(isCurrent && !player.paused);
    const showClock = t > 0 || playing;
    const narrow = narrowMedia.matches;
    beatMap?.setTime(t);
    const timeEl = $('[data-bm-time]');
    if (timeEl) {
      if (showClock && !narrow) {
        const section = m.beat?.status === 'done' ? sectionAt(m.beat, t) : null;
        const bar = m.beat?.status === 'done' ? barAt(m.beat, t) : 0;
        const label = (taxonomy.sections || []).find(s => s.id === section?.kind)?.name || '';
        timeEl.textContent = `${mmss(t)} / ${mmss(m.duration_seconds)}${bar ? ` · 第 ${bar} 小节` : ''}${label ? ` · ${label}` : ''}`;
        timeEl.hidden = false;
      } else {
        timeEl.hidden = true;
        timeEl.textContent = '';
      }
    }
    const metaEl = $('[data-np-meta]');
    if (metaEl) {
      const nextMeta = metaText(m, t, showClock, narrow);
      if (metaEl.textContent !== nextMeta) metaEl.textContent = nextMeta;
    }
    renderBeatLane(m, t);
    const nextPlayingId = playing ? m.file_sha256 : null;
    if (nextPlayingId !== lastPlayingId) {
      lastPlayingId = nextPlayingId;
      const toggle = $('[data-toggle-music]');
      if (toggle) {
        toggle.innerHTML = playIcon(playing);
        toggle.setAttribute('aria-label', `${playing ? '暂停' : '播放'}${m.title}`);
      }
      $$('[data-play]').forEach(btn => {
        const isThis = Boolean(player && player.dataset.id === btn.dataset.play && !player.paused);
        btn.innerHTML = playIcon(isThis);
        btn.setAttribute('aria-label', `${isThis ? '暂停' : '试听'}`);
      });
    }
  }

  function tick() {
    paintProgress();
    if (!disposed && player && !player.paused) {
      rafId = requestAnimationFrame(tick);
    }
  }

  function readyAudio(m) {
    if (!player) return null;
    if (player.dataset.id !== m.file_sha256) {
      player.src = m.audio;
      player.dataset.id = m.file_sha256;
    }
    return player;
  }

  function seek(t) {
    const m = current();
    const p = m ? readyAudio(m) : null;
    if (!p) return;
    const id = m.file_sha256;
    const apply = () => {
      if (p.dataset.id !== id) return;
      p.currentTime = t;
      paintProgress();
    };
    if (Number.isFinite(p.duration)) apply();
    else {
      p.addEventListener('loadedmetadata', apply, {once: true});
      p.load();
    }
  }

  function playTrack(m) {
    const p = readyAudio(m);
    if (!p) return;
    if (p.paused) {
      p.play().catch(err => {
        pickerAlert = {tone: 'warn', text: err?.message || '这首歌暂时播不出来。'};
        paintAlerts();
      });
    } else {
      p.pause();
    }
  }

  function mountCurrentBeatMap(m) {
    const host = $('.bm-host');
    if (!host || !m) return;
    const done = m.beat?.status === 'done' && Array.isArray(m.beat.beats) && m.beat.beats.length > 0;
    const duration = Math.max(Number(m.duration_seconds) || 0, 1);
    const firstPeak = done ? (m.beat.sections || []).find(s => s.kind === 'peak' && s.start > 0) : null;
    beatMap = mountBeatMap(host, {
      duration,
      songs: [{
        id: m.file_sha256,
        title: m.title,
        start: 0,
        end: duration,
        offset: 0,
        beatMap: {duration_seconds: duration, beats: [], downbeats: [], beat_energy: [], sections: []},
        peaks: [],
      }],
      lane: false,
      taxonomy,
      onSeek: seek,
    });
    const barsEl = host.querySelector('.bm-overview .bars');
    if (barsEl) {
      barsEl.innerHTML = draftWaveSvg(m, 190, 84, 'var(--hi)', '#40585B', 'mus-wv-empty ty-note');
    }

    if (done) {
      const secsMarkup = sectionBarsHtml(m.beat, duration);
      if (secsMarkup) {
        const secsWrap = document.createElement('div');
        secsWrap.innerHTML = secsMarkup;
        const secsEl = secsWrap.firstElementChild;
        secsEl.querySelectorAll('[data-flex]').forEach(el => {
          el.style.flex = el.dataset.flex;
        });
        host.append(secsEl);
      }
      const legendItems = (taxonomy.sections || []).map(s => {
        const extra = s.id === 'peak' && firstPeak ? `，${formatDurationClock(firstPeak.start)} 第一次进来` : '';
        return `<i class="${esc(s.id)}"></i>${esc(s.name)}${esc(extra)}`;
      }).join('');
      const lg = document.createElement('small');
      lg.className = 'pp lg ty-note';
      lg.innerHTML = `${legendItems}<span class="mus-bm-time" data-bm-time hidden></span>`;
      host.append(lg);
    } else if (m.beat?.status === 'queued') {
      const box = document.createElement('div');
      box.innerHTML = `<div class="bm-state-box"><div><strong class="ty-row-title">排队等分析</strong><p class="ty-note">前面还有歌在算拍子，算好会自动出现。</p></div></div>`;
      host.append(box.firstElementChild);
    } else if (m.beat?.status === 'analyzing') {
      const box = document.createElement('div');
      box.innerHTML = `<div class="bm-state-box"><div><strong class="ty-row-title">正在找拍子和高潮</strong><p class="ty-note">大约 20 秒，算好会自动更新。</p></div></div>`;
      host.append(box.firstElementChild);
    } else {
      const box = document.createElement('div');
      box.innerHTML = beatFailureHtml(m.beat);
      host.append(box.firstElementChild);
    }
    paintProgress();
  }

  function paint() {
    stopMedia();
    paintPickerBar();
    paintOffline();
    paintHint();
    paintAlerts();

    const bodyHost = $('[data-body-host]');
    const headSub = $('[data-head-sub]');

    if (loadState === 'loading' && !tracks.length) {
      headSub.textContent = '正在读取曲目';
      bodyHost.innerHTML = `<div class="two"><div class="stack"><div class="skel-now" aria-hidden="true"></div><div class="box"><div class="skel-row"></div><div class="skel-row"></div><div class="skel-row"></div></div></div><div class="skel-side" aria-hidden="true"></div></div>`;
      return;
    }

    if (loadState === 'denied' && !tracks.length) {
      headSub.textContent = '需要允许读取音乐库';
      const title = '请先在这台电脑上允许访问';
      const detail = loadDetail && loadDetail !== title ? loadDetail : '';
      bodyHost.innerHTML = `<div class="state-wrap">${stateBlock('denied', {screen: 'music', title, detail})}</div>`;
      bodyHost.querySelector('[data-state-action]')?.addEventListener('click', () => go('settings'));
      return;
    }

    if (loadState === 'expired' && !tracks.length) {
      headSub.textContent = '网页配对已过期';
      const wrap = document.createElement('div');
      wrap.className = 'state-wrap';
      bodyHost.replaceChildren(wrap);
      bindExpired(wrap, () => loadTracks());
      return;
    }

    if (loadState === 'offline' && !tracks.length) {
      headSub.textContent = '制作台停了';
      bodyHost.innerHTML = `<div class="state-wrap">${stateBlock('offline', {screen: 'music'})}</div>`;
      return;
    }

    if (loadState !== 'ready' && !tracks.length) {
      headSub.textContent = '曲目没读到';
      bodyHost.innerHTML = `<div class="state-wrap">${stateBlock('error', {screen: 'music', lastSuccess: lastSuccessTime})}</div>`;
      bodyHost.querySelector('[data-state-action]')?.addEventListener('click', () => loadTracks());
      return;
    }

    headSub.textContent = summarizeHead(tracks);
    if (!tracks.length) {
      bodyHost.innerHTML = `<div class="state-wrap">${stateBlock('empty', {screen: 'music', label: '粘贴链接'})}</div>`;
      bodyHost.querySelector('[data-state-action]')?.addEventListener('click', () => $('#mlink')?.focus());
      return;
    }

    const shown = tracks.filter(visible);
    if (shown.length && !shown.some(t => t.file_sha256 === selectedId)) {
      selectedId = shown[0].file_sha256;
    }
    const activeTrack = current();
    if (!shown.length) {
      const cond = activeFilterSummary();
      bodyHost.innerHTML = `<div class="stack">${filterHtml()}<div class="box state-wrap">${stateBlock('filtered', {screen: 'music', filter: cond})}</div></div>`;
      bodyHost.querySelector('[data-state-action]')?.addEventListener('click', clearAllFilters);
      bindFilters();
      return;
    }

    bodyHost.innerHTML = `<div class="two">
      <div class="stack">
        ${nowPlayingHtml(activeTrack)}
        ${filterHtml()}
        ${listHtml(shown, activeTrack)}
      </div>
      ${factsHtml(activeTrack)}
    </div>`;
    mountCurrentBeatMap(activeTrack);
    bindBody();
  }

  function bindFilters() {
    $$('[data-src]').forEach(btn => {
      btn.onclick = () => {
        filterSource = btn.dataset.src;
        paint();
      };
    });
    $$('[data-clear-group]').forEach(btn => {
      btn.onclick = () => {
        const g = btn.dataset.clearGroup;
        for (const id of [...selectedTags]) {
          if (id.split('.')[0] === g) selectedTags.delete(id);
        }
        paint();
      };
    });
    $$('[data-tag]').forEach(btn => {
      btn.onclick = () => {
        const id = btn.dataset.tag;
        if (selectedTags.has(id)) selectedTags.delete(id);
        else selectedTags.add(id);
        paint();
      };
    });
  }

  function bindBody() {
    bindFilters();
    $$('[data-track]').forEach(row => {
      const pick = e => {
        if (e.target.closest('[data-use-track]')) return;
        const target = tracks.find(t => t.file_sha256 === row.dataset.track);
        if (!target) return;
        const playClicked = Boolean(e.target.closest('[data-play]'));
        if (selectedId !== target.file_sha256) {
          player?.pause();
          selectedId = target.file_sha256;
        }
        paint();
        if (playClicked) playTrack(target);
      };
      row.onclick = pick;
      row.onkeydown = e => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          pick(e);
        }
      };
    });
    $('[data-toggle-music]')?.addEventListener('click', () => {
      const m = current();
      if (m) playTrack(m);
    });
    $$('[data-use-track]').forEach(btn => {
      btn.onclick = e => {
        e.stopPropagation();
        handleUseTrack(btn.dataset.useTrack, btn);
      };
    });
    $$('[data-retry-part]').forEach(btn => {
      btn.onclick = () => handleReanalyze(btn.dataset.retryPart);
    });
  }

  async function handleImport(body) {
    if (loadState === 'offline' || importJob?.state === 'importing') return;
    importBanner = null;
    try {
      const res = await request('/api/review/music/import', {method: 'POST', body, signal});
      importJob = res.job;
      if (importJob?.state === 'importing') {
        importBanner = {tone: 'ok', text: '正在导入，完成后会自动出现在列表里。'};
      }
      paintAlerts();
      await refreshSilently();
    } catch (error) {
      if (disposed || signal.aborted || error?.state === 'cancelled') return;
      importBanner = {tone: 'warn', text: error?.message || '导入失败，请再试一次。'};
      paintAlerts();
    }
  }

  async function handleReanalyze(part) {
    const m = current();
    if (!m || loadState === 'offline') return;
    const id = m.file_sha256;
    const oldPart = structuredClone(m[part]);
    optimistic.set(id, {...(optimistic.get(id) || {}), [part]: {status: 'analyzing'}});
    tracks = applyOptimistic(tracks);
    paint();
    try {
      await request(`/api/review/music/${encodeURIComponent(id)}/reanalyze`, {
        method: 'POST',
        body: {part},
        signal,
      });
      const currentOpt = optimistic.get(id);
      if (currentOpt) {
        delete currentOpt[part];
        if (!Object.keys(currentOpt).length) optimistic.delete(id);
      }
      await refreshSilently();
    } catch (error) {
      const currentOpt = optimistic.get(id);
      if (currentOpt) {
        delete currentOpt[part];
        if (!Object.keys(currentOpt).length) optimistic.delete(id);
      }
      const target = tracks.find(t => t.file_sha256 === id);
      if (target) target[part] = oldPart;
      if (disposed || signal.aborted) return;
      if (error?.state !== 'cancelled') {
        pickerAlert = {tone: 'warn', text: error?.message || '重新分析没发起成功，请再试一次。'};
      }
      paint();
      schedulePoll();
    }
  }

  async function handleCancelPick() {
    if (!pickerContext) return;
    const {returnTo, token, draft: savedDraft = {}, currentTrackId, revision} = pickerContext;
    clearMusicPickerToken();
    const result = {trackId: null, returnTo, cancelled: true, token};
    storePickerResult(token, result);
    try {
      await run('music.choose', {
        returnTo,
        cancelled: true,
        expectedContext: returnTo,
        ...(revision != null ? {expectedRevision: revision} : {}),
      }, {signal});
    } catch {
      // Cancelling always leaves the caller's draft and original track intact.
    }
    go(returnTo.screen, {
      ...returnTo,
      draft: {...savedDraft, ...(currentTrackId != null ? {trackId: currentTrackId} : {}), musicPickerResult: result},
    });
  }

  async function handleUseTrack(trackId, trigger) {
    if (!pickerContext) {
      return openWorkChooser(trackId, trigger);
    }
    const {returnTo, token, draft: savedDraft = {}, revision} = pickerContext;
    try {
      const res = await run('music.choose', {
        returnTo,
        trackId,
        cancelled: false,
        expectedContext: returnTo,
        ...(revision != null ? {expectedRevision: revision} : {}),
      }, {signal});
      clearMusicPickerToken();
      const result = {...res.data, token};
      storePickerResult(token, result);
      go(returnTo.screen, {
        ...returnTo,
        draft: {...savedDraft, trackId: res.data.trackId, musicPickerResult: result},
      });
    } catch (error) {
      if (disposed || signal.aborted || error?.state === 'cancelled') return;
      if (error?.code === 'track_missing') {
        pickerAlert = {tone: 'warn', text: '这首歌不在音乐库里了，请重新选一首。'};
        await loadTracks();
        return;
      }
      if (error?.code === 'context_changed') {
        clearMusicPickerToken();
        pickerContext = null;
        pickerAlert = {tone: 'warn', text: '作品或草稿已经换了，请回到刚才那处重新选歌。'};
        paint();
        return;
      }
      pickerAlert = {tone: 'warn', text: error?.message || '没选成功，请再试一次。'};
      paintAlerts();
    }
  }

  async function openWorkChooser(trackId, trigger) {
    const dialog = document.createElement('dialog');
    dialog.className = 'mus-works';
    dialog.setAttribute('aria-label', '选一件作品');
    dialog.innerHTML = `<header><h2 class="sec-title ty-section-title">选一件作品</h2><button type="button" class="icon-button" data-close aria-label="关闭">×</button></header><div class="wk-list" data-wk-list><div class="ty-note">正在读取作品…</div></div>`;
    dialog.querySelector('[data-close]').onclick = () => dialog.close();
    document.body.append(dialog);
    dialog.addEventListener('close', () => dialog.remove(), {once: true});
    openDialog(dialog, trigger);
    const listEl = dialog.querySelector('[data-wk-list]');
    try {
      const res = await run('works.list', {}, {signal});
      const works = Array.isArray(res.data?.works) ? res.data.works : (Array.isArray(res.data?.items) ? res.data.items : []);
      if (!works.length) {
        listEl.innerHTML = `<div class="ty-note">还没有作品，先去新建一件再配乐。</div>`;
        return;
      }
      listEl.innerHTML = works.map(w => `<button type="button" class="wk-item" data-pick-work="${esc(w.projectId || w.id)}"><strong class="ty-row-title">${esc(w.title || '未命名作品')}</strong><small class="ty-note">去配乐卡点</small></button>`).join('');
      listEl.querySelectorAll('[data-pick-work]').forEach(btn => {
        btn.onclick = () => {
          dialog.close();
          go('cut', {projectId: btn.dataset.pickWork, draft: {trackId}});
        };
      });
    } catch {
      listEl.innerHTML = `<div class="ty-note">作品没读到，请稍后再试。</div>`;
    }
  }

  // Wire static controls once.
  $('#mlink').oninput = e => {
    paste = e.target.value;
    draft.musicLink = paste;
  };
  $('#music-link-form').onsubmit = e => {
    e.preventDefault();
    const text = paste.trim();
    if (!text) {
      $('#mlink').focus();
      return;
    }
    handleImport({text});
  };
  $('[data-from-folder]').onclick = () => {
    if (folderDialog && typeof folderDialog.showModal === 'function') {
      folderDialog.showModal();
    }
  };
  const onFolderSubmit = e => {
    e.preventDefault();
    const folder = new FormData(folderForm).get('folder');
    folderDialog.close();
    if (folder) handleImport({folder: String(folder).trim()});
  };
  const onCloseFolder = () => folderDialog?.close();
  folderForm?.addEventListener('submit', onFolderSubmit);
  folderDialog?.querySelector('[data-close-folder]')?.addEventListener('click', onCloseFolder);

  const onPlay = () => { cancelAnimationFrame(rafId); tick(); };
  const onPause = () => { cancelAnimationFrame(rafId); paintProgress(); };
  const onTimeUpdate = () => paintProgress();
  const onNarrowChange = () => paintProgress();
  if (player) {
    player.addEventListener('play', onPlay);
    player.addEventListener('pause', onPause);
    player.addEventListener('ended', onPause);
    player.addEventListener('timeupdate', onTimeUpdate);
  }
  narrowMedia.addEventListener?.('change', onNarrowChange);

  const dispose = () => {
    disposed = true;
    loadAbort?.abort();
    clearTimeout(pollTimer);
    stopMedia();
    folderForm?.removeEventListener('submit', onFolderSubmit);
    folderDialog?.querySelector('[data-close-folder]')?.removeEventListener('click', onCloseFolder);
    narrowMedia.removeEventListener?.('change', onNarrowChange);
    if (player) {
      player.removeEventListener('play', onPlay);
      player.removeEventListener('pause', onPause);
      player.removeEventListener('ended', onPause);
      player.removeEventListener('timeupdate', onTimeUpdate);
    }
  };
  onDispose(dispose);

  loadTracks();
  return {dispose};
}

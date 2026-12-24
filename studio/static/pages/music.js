import {mountBeatMap, beatMetrics, sectionAt, barAt, laneStart, formatBeatTime as mmss} from '/beat-map.js';
import {waveHeights} from '/review-music.js';
import {glyph, openDialog} from '/components.js';
import {isBlank} from '/review-common.js';
import {delayedLoading, go, request, run, stateBlock} from '/ui/desk.js';

const PICKER_KEY = 'desk:music-picker-active';
const PICKER_RESULT_PREFIX = 'desk:music-picker-result:';
const ALLOWED_SOURCES = new Set(['cut', 'direct']);
const SOURCE_LABELS = {qishui: '汽水', netease: '网易云', netease_client: '网易云', local: '本机文件'};
const SOURCE_LONG = {qishui: '汽水音乐', netease: '网易云音乐', netease_client: '网易云音乐', local: '本机文件'};
const SAFE_ID_RE = /^[A-Za-z0-9_.:-]{1,160}$/;

const sheet = new CSSStyleSheet();
sheet.replaceSync(`
.mus{color:var(--ink);overflow-wrap:anywhere}
.mus [hidden]{display:none!important}
.mus :is(h1,h2,h3,p,dl,dd,dt){margin:0}
.mus .mus-pick-bar{position:static;transform:none;display:flex;align-items:center;justify-content:space-between;gap:12px;margin:0 0 14px;padding:10px 14px;border-radius:var(--r-lg);background:var(--ac-bg);border:1px solid var(--ac-2);color:var(--ink)}
.mus .mus-pick-bar strong{display:flex;align-items:center;gap:8px;min-width:0}
.mus .mus-pick-bar .ic{width:16px;height:16px;color:var(--ac-soft);flex:none}
.mus .mus-pick-bar .btn{flex:none;background:var(--panel);border:1px solid var(--rule-2);color:var(--ink);border-radius:var(--r-md);padding:7px 14px;min-height:36px}
.mus .hd{display:flex;align-items:flex-end;justify-content:space-between;gap:12px;margin-bottom:16px}
.mus .pp{display:block;color:var(--ink-3);margin-top:3px}
.mus .note-bar{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:0 0 12px;padding:10px 14px;border-radius:var(--r-md);background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--warn)}
.mus .note-bar.ok{background:var(--ac-bg);border-color:var(--ac-2);color:var(--ac-soft)}
.mus .note-bar p{margin:0}
.mus .note-bar .btn{flex:none;min-height:34px;padding:5px 12px;border-radius:var(--r-sm)}
.mus .offline-bar{display:flex;align-items:center;gap:8px;margin:0 0 12px;padding:10px 14px;border-radius:var(--r-md);background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--warn)}
.mus .offline-bar .ic{width:16px;height:16px;flex:none}
.mus .drop{display:flex;align-items:center;gap:8px;margin:0 0 12px;padding:8px;border-radius:18px;background:var(--panel);box-shadow:var(--shadow-card);border:1px solid var(--rule)}
.mus .drop input{flex:1;min-width:0;border:0;border-radius:var(--r-md);background:transparent;color:var(--ink);padding:9px 12px;min-height:40px;outline-offset:0}
.mus .drop input::placeholder{color:var(--ink-4)}
.mus .drop .btn{flex:none;display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:40px;padding:0 14px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--panel);color:var(--ink);box-shadow:none;white-space:nowrap}
.mus .drop .btn .ic{width:16px;height:16px;flex:none;color:var(--ink-2)}
.mus .under{display:flex;align-items:center;gap:8px;margin:-4px 0 16px;padding:0 4px;color:var(--ink-3)}
.mus .dot{width:7px;height:7px;border-radius:50%;background:var(--ink-4);flex:none}
.mus .dot.warn{background:var(--warn)}
.mus .dot.ok{background:var(--ok)}
.mus .bare{background:none;border:0;box-shadow:none;color:var(--ac-soft);padding:2px 6px;border-radius:var(--r-sm)}
.mus .two{display:grid;grid-template-columns:minmax(0,1fr) 332px;gap:20px;align-items:start}
.mus .stack{display:grid;grid-template-columns:minmax(0,1fr);gap:16px;min-width:0;align-content:start}
.mus .np{padding:18px 20px 16px;border-radius:16px;background:var(--media-bg);color:var(--media-ink)}
.mus .np header{display:flex;align-items:center;gap:14px;margin-bottom:16px}
.mus .np header>div{flex:1;min-width:0}
.mus .np header h2{color:var(--media-ink);overflow-wrap:anywhere}
.mus .np header .pp{color:var(--media-muted);margin-top:2px}
.mus .np .play-big{display:grid;place-items:center;flex:none;width:46px;height:46px;border:0;border-radius:50%;background:var(--on-ac);color:var(--media-bg);padding:0}
.mus .np .play-big .ic{width:18px;height:18px;fill:currentColor;stroke:currentColor;stroke-width:1.4}
.mus .np .play-big .ic.play-tri{margin-left:3px}
.mus .np .btn.pri{flex:none;background:var(--hi);border:1px solid var(--hi);color:var(--media-bg);border-radius:var(--r-md);padding:9px 16px;min-height:38px;box-shadow:none;white-space:nowrap}
.mus .np .bm-overview{position:relative;height:100px;padding-bottom:16px;cursor:pointer;outline-offset:4px}
.mus .np .bm-overview .bars{position:relative;width:100%;height:84px;overflow:hidden}
.mus .np .bm-overview .bars i{position:absolute;top:50%;transform:translateY(-50%);border-radius:1px;background:color-mix(in srgb,var(--hi) 38%,var(--media-bg))}
.mus .np .bm-overview .bars i.on,.mus .np .bm-overview .bars i.peak{background:var(--hi)}
.mus .np .bm-band{position:absolute;left:0;right:0;bottom:0;height:6px;pointer-events:none}
.mus .np .bm-band i{position:absolute;top:0;height:6px;border-radius:2px;background:color-mix(in srgb,var(--hi) 34%,var(--media-bg))}
.mus .np .bm-band i.build{background:color-mix(in srgb,var(--hi) 58%,var(--media-bg))}
.mus .np .bm-band i.peak{background:var(--hi)}
.mus .np .bm-cuts,.mus .np .bm-head{position:absolute;top:0;bottom:16px;pointer-events:none}
.mus .np .bm-head{width:2px;background:var(--on-ac);border-radius:1px;z-index:2}
.mus .np .bm-bar-line{position:absolute;top:0;bottom:0;width:1px;background:color-mix(in srgb,var(--media-ink) 12%,transparent)}
.mus .np .bm-details{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-top:10px;color:var(--media-muted)}
.mus .np .bm-legend{display:flex;align-items:center;flex-wrap:wrap;gap:6px 16px;color:var(--media-muted)}
.mus .np .bm-legend span{display:inline-flex;align-items:center;gap:6px}
.mus .np .sw{display:inline-block;width:12px;height:7px;border-radius:2px;background:color-mix(in srgb,var(--hi) 34%,var(--media-bg))}
.mus .np .sw--build{background:color-mix(in srgb,var(--hi) 58%,var(--media-bg))}
.mus .np .sw--peak{background:var(--hi)}
.mus .np .bm-time{white-space:nowrap;color:var(--media-muted)}
.mus .np .bm-lane{position:relative;height:48px;margin:14px 0 8px;border-top:0;border-bottom:1px solid color-mix(in srgb,var(--media-ink) 18%,transparent);overflow:hidden}
.mus .np .bm-lane .bl{position:absolute;top:0;bottom:0;width:1px;background:color-mix(in srgb,var(--media-ink) 12%,transparent)}
.mus .np .bm-lane .bn{position:absolute;top:0;margin-left:0;transform:translateX(4px);color:var(--media-muted);font-family:var(--f-ui);font-size:var(--ty-label-size);line-height:var(--ty-label-lh)}
.mus .np .bm-lane .bc{position:absolute;bottom:0;width:calc((100% / 32) - 4px);min-width:6px;max-width:22px;margin-left:0;transform:translateX(-50%);border-radius:2px 2px 0 0;background:color-mix(in srgb,var(--hi) 38%,var(--media-bg))}
.mus .np .bm-lane .bc.down,.mus .np .bm-lane .bc.hit{width:calc((100% / 32) - 4px);min-width:6px;max-width:22px;margin-left:0;background:var(--hi)}
.mus .np .bm-lane .ph{position:absolute;top:0;bottom:0;width:2px;margin-left:0;background:var(--on-ac);opacity:.85}
.mus .np .bm-lane .ph[hidden]{display:none}
.mus .np .bm-lane .none{position:absolute;inset:0;display:grid;place-items:center;color:var(--media-muted);font-size:var(--ty-note-size)}
.mus .np .lane-cap{color:var(--media-muted)}
.mus .np .bm-state-box{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:12px 14px;border-radius:var(--r-md);background:color-mix(in srgb,var(--media-ink) 8%,var(--media-bg));color:var(--media-ink);margin-top:8px}
.mus .np .bm-state-box p{color:var(--media-muted);margin-top:2px}
.mus .np .bm-state-box .btn{flex:none;background:var(--panel);color:var(--ink);border:0;border-radius:var(--r-sm);padding:6px 12px}
.mus .np .bm-attn{color:var(--media-ink);background:color-mix(in srgb,var(--warn) 22%,var(--media-bg));border:1px solid color-mix(in srgb,var(--warn-line) 45%,transparent)}
.mus .np .bm-attn p{color:var(--media-ink)}
.mus .sift{display:grid;grid-template-columns:1fr 1fr;gap:8px 20px;align-items:center}
.mus .sift>div{display:grid;grid-template-columns:auto minmax(0,1fr);align-items:center;gap:10px;min-width:0}
.mus .sift small{color:var(--ink-3);white-space:nowrap}
.mus .pills{display:flex;gap:6px;overflow-x:auto;scrollbar-width:none;padding:2px 1px;min-width:0}
.mus .pills::-webkit-scrollbar{display:none}
.mus .pills button{flex:none;min-height:32px;padding:5px 12px;border:0;border-radius:var(--r-pill);color:var(--ink-3);background:var(--panel);box-shadow:inset 0 0 0 1px var(--rule);white-space:nowrap}
.mus .pills i{font-style:normal;margin-left:5px;color:var(--ink-4)}
.mus .pills button[aria-pressed=true]{background:var(--ac-bg);color:var(--ac-soft);box-shadow:var(--inset-ac)}
.mus .pills button[aria-pressed=true] i{color:var(--ac-soft)}
.mus .box{background:var(--panel);border-radius:var(--r-lg);border:1px solid var(--rule);box-shadow:var(--shadow-card);overflow:hidden;min-width:0}
.mus .trk{display:grid;grid-template-columns:40px minmax(112px,156px) minmax(0,1fr) auto auto;align-items:center;gap:16px;padding:13px 18px;border-top:1px solid var(--rule);cursor:pointer}
.mus .trk:first-child{border-top:0}
.mus .trk.on{background:var(--ac-bg)}
.mus .trk .pl{display:grid;place-items:center;width:40px;height:40px;border:0;border-radius:50%;background:var(--raise);color:var(--ink-2);padding:0;flex:none}
.mus .trk.on .pl{background:var(--ac-soft);color:var(--on-ac)}
.mus .trk .pl .ic{width:15px;height:15px;fill:currentColor;stroke:currentColor;stroke-width:1.4}
.mus .trk .pl .ic.play-tri{margin-left:2px}
.mus .trk .meta-col{min-width:0}
.mus .trk .meta-col b{display:block;color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mus .trk .meta-col .pp{margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mus .trk svg.w{width:100%;height:40px;display:block}
.mus .trk .mt2{white-space:nowrap;color:var(--ink-3)}
.mus .trk .pick-btn{flex:none;min-height:34px;padding:5px 12px;border:1px solid var(--rule-2);border-radius:var(--r-sm);background:var(--panel);color:var(--ink-2);white-space:nowrap}
.mus .trk.on .pick-btn{background:var(--panel);color:var(--ink)}
.mus .pad2{padding:16px 18px 12px}
.mus .pad2 .pp{margin-top:3px}
.mus .fx{padding:0 18px}
.mus .fx>div{display:grid;grid-template-columns:44px minmax(0,1fr);gap:12px;align-items:baseline;padding:10px 0;border-top:1px solid var(--rule)}
.mus .fx dt small{color:var(--ink-4)}
.mus .fx dd{color:var(--ink);overflow-wrap:anywhere}
.mus .fx dd em{font-style:normal;color:var(--ink-3)}
.mus .fx dd .link{display:inline;margin-left:8px;color:var(--ac-soft);text-decoration:underline;text-underline-offset:2px}
.mus .fx-state{padding:12px 18px;border-top:1px solid var(--rule);color:var(--ink-3)}
.mus .fx-warn{margin:0 18px 12px;padding:10px 12px;border-radius:var(--r-md);background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--warn)}
.mus .fx-warn p{margin-top:3px;color:var(--ink-2)}
.mus .pad2.acts{display:flex;align-items:center;flex-wrap:wrap;gap:8px;padding:14px 18px 18px;border-top:1px solid var(--rule)}
.mus .pad2.acts .btn{min-height:34px;padding:5px 12px;border:1px solid var(--rule-2);border-radius:var(--r-sm);background:var(--panel);color:var(--ink-2)}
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
  .mus .drop .btn:hover:not(:disabled),.mus .trk .pick-btn:hover:not(:disabled),.mus .pad2.acts .btn:hover:not(:disabled){background:var(--panel-2)}
  .mus .np .btn.pri:hover:not(:disabled){opacity:.92}
  .mus .bare:hover{text-decoration:underline;text-underline-offset:2px}
  dialog.mus-works .wk-item:hover{background:var(--ac-bg);border-color:var(--ac-2)}
}
@media (max-width:960px){
  .mus .two{grid-template-columns:minmax(0,1fr)}
}
@media (max-width:860px){
  .mus .mus-pick-bar{flex-wrap:wrap}
  .mus .drop{flex-wrap:wrap}
  .mus .drop input{flex:1 1 100%;font-size:var(--ty-card-title-size)}
  .mus .drop .btn{flex:1 1 calc(50% - 4px);min-height:42px}
  .mus .under{flex-wrap:nowrap;align-items:center}
  .mus .under .bare{flex:none;min-height:40px;white-space:nowrap}
  .mus .np header{flex-wrap:wrap}
  .mus .np header .btn.pri{flex:1 1 100%;min-height:42px}
  .mus .np .bm-details{flex-direction:column;align-items:flex-start;gap:4px}
  .mus .np .bm-lane .bc{width:calc((100% / 32) - 2px);min-width:4px}
  .mus .np .bm-lane .bc.down,.mus .np .bm-lane .bc.hit{width:calc((100% / 32) - 2px);min-width:4px}
  .mus .sift{grid-template-columns:minmax(0,1fr)}
  .mus .pills button{min-height:40px;padding:6px 14px}
  .mus .trk{grid-template-columns:40px minmax(0,1fr) auto;gap:10px 12px;padding:14px 16px}
  .mus .trk svg.w{grid-column:1/-1;grid-row:2}
  .mus .trk .mt2{display:none}
  .mus .trk .pick-btn{min-height:40px;padding:6px 12px}
  .mus .pad2.acts .btn{min-height:40px;padding:6px 14px}
  .mus .mus-pick-bar .btn,.mus .note-bar .btn,.mus .np .bm-state-box .btn{min-height:40px}
}
@media (prefers-reduced-motion:reduce){
  .mus *{transition:none!important;animation:none!important}
}
`);

const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const playIcon = playing => playing
  ? '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>'
  : '<svg class="ic play-tri" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>';
const folderPlusIcon = '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.7-.9l-.8-1.2A2 2 0 0 0 7.9 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2z"/><path d="M12 10v6M9 13h6"/></svg>';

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
    throw Object.assign(new Error('只支持从配乐卡点或脚本直出进来选歌'), {state: 'error', code: 'invalid_return_to'});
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

function miniWaveSvg(track, active) {
  const raw = Array.isArray(track.peaks) && track.peaks.length ? track.peaks : [];
  const heights = raw.length ? waveHeights(raw) : [];
  const bars = 88;
  const width = 440;
  const step = width / bars;
  const peakSet = new Set();
  const duration = Number(track.duration_seconds) || 0;
  const sections = track.beat?.status === 'done' && Array.isArray(track.beat.sections) ? track.beat.sections : [];
  const rects = [];
  for (let i = 0; i < bars; i++) {
    const ratio = i / bars;
    const sample = heights.length ? heights[Math.min(heights.length - 1, Math.floor(ratio * heights.length))] : 24 + Math.round(Math.abs(Math.sin(i * 0.43)) * 56);
    const h = Math.max(4, Math.round(sample * 0.36));
    const y = ((40 - h) / 2).toFixed(1);
    const t = ratio * duration;
    const inPeak = sections.some(s => s.kind === 'peak' && t >= s.start && t < s.end);
    if (inPeak) peakSet.add(i);
    const color = active
      ? (inPeak ? 'var(--ac)' : 'color-mix(in srgb,var(--ac) 65%,var(--bg))')
      : (inPeak ? 'color-mix(in srgb,var(--ac) 85%,var(--bg))' : 'color-mix(in srgb,var(--ac) 52%,var(--bg))');
    rects.push(`<rect x="${(i * step).toFixed(1)}" y="${y}" width="${(step * 0.62).toFixed(1)}" height="${h}" rx="1" fill="${color}"/>`);
  }
  return `<svg class="w" viewBox="0 0 ${width} 40" preserveAspectRatio="none" aria-hidden="true">${rects.join('')}</svg>`;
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

function laneCaption(track, t = 0) {
  if (track.beat?.status !== 'done' || !Array.isArray(track.beat.downbeats) || !track.beat.downbeats.length) {
    return '分析好以后会标出每一小节的拍子';
  }
  const start = laneStart(t, track.duration_seconds || 0);
  const end = start + 8;
  const nums = [];
  track.beat.downbeats.forEach((b, i) => {
    if (b >= start - 0.05 && b <= end + 0.05) nums.push(i + 1);
  });
  if (!nums.length) return '换镜头会优先落在高的那几拍';
  return `第 ${nums[0]} 到 ${nums[nums.length - 1]} 小节，换镜头会优先落在高的那几拍`;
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
  let loadAbort = null;
  let disposed = false;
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
      loadDetail = error?.message || '';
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
    hint.innerHTML = `<i class="dot warn" aria-hidden="true"></i><span>${text}</span><button class="btn ty-note bare" type="button" data-go-settings>${actionText}</button>`;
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
    if (loadState === 'error' && tracks.length) {
      bars.push(`<div class="note-bar" role="alert"><p>音乐没读到，收过的歌还在${lastSuccessTime ? `（这是 ${esc(lastSuccessTime)} 读到的）` : ''}</p><button class="btn ty-note" type="button" data-retry-load>再试一次</button></div>`);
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
        .filter(({id, n}) => n > 0 || selectedTags.has(id))
        .sort((a, b) => b.n - a.n);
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
    return `<div class="bm-state-box bm-attn" role="alert"><div><strong class="ty-row-title">节拍没分析出来</strong><p class="ty-note">${text}</p></div>${
      unreadable ? '' : '<button class="btn ty-note" type="button" data-retry-part="beat">重新找拍子</button>'
    }</div>`;
  }

  function nowPlayingHtml(m) {
    const playing = Boolean(player && player.dataset.id === m.file_sha256 && !player.paused);
    const meta = [m.artist, formatDurationClock(m.duration_seconds), speedText(m)].filter(Boolean).join('，');
    const actionLabel = pickerContext ? '用在这件作品里' : '用在作品里';
    return `<section class="np" data-design-id="music-now" data-design-component="nowplaying">
      <header>
        <button class="play-big" type="button" data-toggle-music aria-label="${playing ? '暂停' : '播放'}${esc(m.title)}">${playIcon(playing)}</button>
        <div><h2 class="sec-title ty-secondary-page-title">${esc(m.title)}</h2><small class="pp ty-note">${esc(meta)}</small></div>
        <button class="btn ty-row-title pri" type="button" data-use-track="${esc(m.file_sha256)}"${loadState === 'offline' ? ' disabled' : ''}>${actionLabel}</button>
      </header>
      <div class="bm-host"></div>
      <small class="pp ty-note lane-cap" data-lane-cap>${esc(laneCaption(m, 0))}</small>
    </section>`;
  }

  function listHtml(shown, currentTrack) {
    const actionLabel = pickerContext ? '选这首' : '用在作品里';
    const rows = shown.map(track => {
      const active = currentTrack?.file_sha256 === track.file_sha256;
      const playing = Boolean(player && player.dataset.id === track.file_sha256 && !player.paused);
      return `<div class="trk${active ? ' on' : ''}" data-track="${esc(track.file_sha256)}" data-selected="${active}">
        <button class="pl" type="button" data-play="${esc(track.file_sha256)}" aria-label="${playing ? '暂停' : '试听'}${esc(track.title)}">${playIcon(playing)}</button>
        <div class="meta-col"><b class="ty-row-title">${esc(track.title)}</b><small class="pp ty-note">${esc(rowHint(track))}</small></div>
        ${miniWaveSvg(track, active)}
        <small class="mt2 ty-note">${esc(formatDurationClock(track.duration_seconds))}，${esc(speedText(track))}</small>
        <button class="btn ty-note pick-btn" type="button" data-use-track="${esc(track.file_sha256)}"${loadState === 'offline' ? ' disabled' : ''}>${actionLabel}</button>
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
            const labels = ids.map(id => names[id] || id).join('，');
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
        origin ? `<a class="link ty-body" href="${esc(origin)}" target="_blank" rel="noopener noreferrer">打开原页面</a>` : ''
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
        <button class="btn ty-note" type="button" data-retry-part="beat"${busyBeat || off ? ' disabled' : ''}>${busyBeat ? '正在找拍子' : '重新找拍子'}</button>
        <button class="btn ty-note" type="button" data-retry-part="tags"${busyTags || off ? ' disabled' : ''}>${busyTags ? '正在标注' : '重新标注'}</button>
      </div>
    </aside>`;
  }

  function paintProgress() {
    const m = current();
    if (!m || disposed) return;
    const t = player && player.dataset.id === m.file_sha256 ? player.currentTime : 0;
    beatMap?.setTime(t);
    const ph = $('.bm-lane .ph');
    if (ph) ph.hidden = t === 0;
    const timeEl = $('[data-bm-time]');
    if (timeEl) {
      const section = m.beat?.status === 'done' ? sectionAt(m.beat, t) : null;
      const bar = m.beat?.status === 'done' ? barAt(m.beat, t) : 0;
      const label = (taxonomy.sections || []).find(s => s.id === section?.kind)?.name || '';
      timeEl.textContent = `${mmss(t)} / ${mmss(m.duration_seconds)}${bar ? ` · 第 ${bar} 小节` : ''}${label ? ` · ${label}` : ''}`;
    }
    const cap = $('[data-lane-cap]');
    if (cap) cap.textContent = laneCaption(m, t);
    const playing = Boolean(player && player.dataset.id === m.file_sha256 && !player.paused);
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
    const duration = Number(m.duration_seconds) || 0;
    const firstPeak = done ? (m.beat.sections || []).find(s => s.kind === 'peak' && s.start > 0) : null;
    beatMap = mountBeatMap(host, {
      duration: Math.max(duration, 1),
      songs: [{
        id: m.file_sha256,
        title: m.title,
        start: 0,
        end: Math.max(duration, 1),
        offset: 0,
        beatMap: {duration_seconds: Math.max(duration, 1), ...(m.beat || {})},
        peaks: Array.isArray(m.peaks) ? m.peaks : [],
      }],
      lane: done,
      taxonomy,
      onSeek: seek,
    });
    if (done && Array.isArray(m.beat.sections)) {
      const peaks = m.beat.sections.filter(s => s.kind === 'peak');
      host.querySelectorAll('.bm-overview .bars i').forEach(node => {
        const t = Number(node.dataset.t);
        if (peaks.some(s => t >= s.start && t < s.end)) node.classList.add('peak');
      });
    }

    const details = document.createElement('div');
    details.className = 'bm-details ty-note';
    if (done) {
      const legendItems = (taxonomy.sections || []).map(s => {
        const extra = s.id === 'peak' && firstPeak ? `，${formatDurationClock(firstPeak.start)} 第一次进来` : '';
        return `<span><i class="sw sw--${esc(s.id)}"></i>${esc(s.name)}${esc(extra)}</span>`;
      }).join('');
      details.innerHTML = `<div class="bm-legend">${legendItems}</div><span class="bm-time" data-bm-time></span>`;
      host.insertBefore(details, host.querySelector('.bm-lane'));
    } else if (m.beat?.status === 'queued') {
      details.innerHTML = `<div class="bm-state-box"><div><strong class="ty-row-title">排队等分析</strong><p class="ty-note">前面还有歌在算拍子，算好会自动出现。</p></div></div>`;
      host.append(details);
    } else if (m.beat?.status === 'analyzing') {
      details.innerHTML = `<div class="bm-state-box"><div><strong class="ty-row-title">正在找拍子和高潮</strong><p class="ty-note">大约 20 秒，算好会自动更新。</p></div></div>`;
      host.append(details);
    } else {
      details.innerHTML = beatFailureHtml(m.beat);
      host.append(details);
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

    if (loadState === 'denied' && !tracks.length) {
      headSub.textContent = '需要允许读取音乐库';
      bodyHost.innerHTML = `<div class="state-wrap">${stateBlock('denied', {screen: 'music', detail: loadDetail})}</div>`;
      bodyHost.querySelector('[data-state-action]')?.addEventListener('click', () => go('settings'));
      return;
    }

    if (loadState === 'error' && !tracks.length) {
      headSub.textContent = '曲目没读到';
      bodyHost.innerHTML = `<div class="state-wrap">${stateBlock('error', {screen: 'music', lastSuccess: lastSuccessTime})}</div>`;
      bodyHost.querySelector('[data-state-action]')?.addEventListener('click', () => loadTracks());
      return;
    }

    if (loadState === 'offline' && !tracks.length) {
      headSub.textContent = '制作台停了';
      bodyHost.innerHTML = `<div class="state-wrap">${stateBlock('offline', {screen: 'music'})}</div>`;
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
  if (player) {
    player.addEventListener('play', onPlay);
    player.addEventListener('pause', onPause);
    player.addEventListener('ended', onPause);
    player.addEventListener('timeupdate', onTimeUpdate);
  }

  const dispose = () => {
    disposed = true;
    loadAbort?.abort();
    clearTimeout(pollTimer);
    stopMedia();
    folderForm?.removeEventListener('submit', onFolderSubmit);
    folderDialog?.querySelector('[data-close-folder]')?.removeEventListener('click', onCloseFolder);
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

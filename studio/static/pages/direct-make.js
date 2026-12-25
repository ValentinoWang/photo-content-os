/* Script-direct steps 1 & 2: storyboard/promo/style setup, draft persistence, and shot writing progress (S05c). */
import {
  kindSeg,
  openRecipePicker,
  promoMissing,
  promoPayload,
  promoShotTiming,
  promoTotals,
  renderMusic,
  renderPromoTable,
  splitRows,
} from '/direct-promo.js';
import {
  handoffRows,
  normalizeRows,
  renderStoryboard,
  rowSummary,
  storyboard,
} from '/direct-storyboard.js';
import {
  applySwatches,
  canDraft,
  canGenerate,
  designLines,
  draftBusy,
  generationText,
  howFirst,
  renderStyle,
  sourceText,
  stylePayload,
  styleTime,
  swatches,
} from '/direct-style.js';
import {
  FAILURE_COPY,
  elapsed,
  failureMessage,
  jobUrl,
  mmss,
  newPromoDraft,
  posterUrl,
  promoDraftAfter,
  safeText,
  shotSeconds,
  shouldPoll,
  writingSeconds,
  writtenCount,
  writtenLabel,
} from '/direct-view.js';
import {anyOver} from '/input-limit.js';
import {chooseTrack, readMusicPickerResult} from '/pages/music.js';
import {withApproval} from '/ui/approval.js';
import {request, run as deskRun, stateBlock, toldOr} from '/ui/desk.js';

const SAVE_DEBOUNCE_MS = 1000;
const DRAFT_POLL_MS = 2000;
const KEEPALIVE_MAX_BYTES = 60 * 1024;
const VOICE_DB_NAME = 'production-desk-direct';
const VOICE_DB_STORE = 'voices';
const MUSIC_HANDLED_PREFIX = 'desk:direct-make-music-handled:';
const PALETTE_KEYS = ['background', 'primary', 'accent', 'neutral'];

const STYLES = `
.dr-make{display:grid;gap:16px;min-width:0;color:var(--ink);font-family:var(--f-ui);overflow-wrap:anywhere}
.dr-make :where(h1,h2,h3,h4,p,ul,ol){margin:0;padding:0;list-style:none}
.dr-make [hidden]{display:none}
.dr-make>[data-dm-notice]:empty,.dr-make>[data-dm-conflict]:empty{display:none}
.dr-m-head{display:flex;align-items:flex-end;justify-content:space-between;flex-wrap:wrap;gap:12px 16px}
.dr-m-head>div:first-child{min-width:0;flex:1 1 280px}
.dr-m-head h2{margin:0;color:var(--ink)}
.dr-m-head .ty-note{margin-top:4px;color:var(--ink-3)}
.dr-m-acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px;flex:0 0 auto}
.dr-m-banner{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px 14px;padding:12px 16px;border-radius:14px;border:1px solid var(--warn-line);background:var(--warn-bg);color:var(--ink)}
.dr-m-banner--bad{border-color:var(--cut-line);background:var(--cut-bg)}
.dr-m-banner--info{border-color:var(--ac-2);background:var(--ac-bg)}
.dr-m-banner>div:first-child{flex:1 1 240px;min-width:0}
.dr-m-banner strong{display:block;color:var(--ink)}
.dr-m-banner p{margin-top:3px;color:var(--ink-2)}
.dr-m-conflict-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;width:100%;margin-top:8px}
.dr-m-conflict-card{padding:10px 12px;border-radius:10px;background:var(--panel);border:1px solid var(--rule)}
.dr-m-conflict-card b{display:block;color:var(--ink);margin-bottom:3px}
.dr-m-conflict-card small{display:block;color:var(--ink-3)}
.dr-m-save-state{color:var(--ink-3);white-space:nowrap}
.dr-m-save-state[data-tone="bad"]{color:var(--cut)}
.dr-m-save-state[data-tone="ok"]{color:var(--ok-ink)}
.dr-m-toprow{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px 16px;background:var(--panel);border-radius:16px;box-shadow:var(--shadow-card);padding:10px 16px}
.dr-m-toprow .dv-kind{flex:1 1 320px;flex-wrap:wrap;gap:10px 14px}
.dr-m-toprow .dv-kind .seg{width:auto;min-width:260px;max-width:420px;border-radius:12px;background:var(--raise);border:0;padding:3px}
.dr-m-toprow .dv-kind .seg button{border-radius:9px;border:0;background:none;color:var(--ink-3)}
.dr-m-toprow .dv-kind .seg button[aria-pressed=true]{background:var(--panel);color:var(--ink);box-shadow:var(--shadow-btn)}
.dr-m-topmeta{display:flex;align-items:center;gap:10px;flex:0 0 auto}
.dr-m-setup{display:grid;gap:16px;min-width:0}
.dr-m-card{background:var(--panel);border-radius:16px;box-shadow:var(--shadow-card);min-width:0;overflow:hidden}
.dr-m-card .dv-form,.dr-m-card .dv-style-wide,.dr-m-card .dv-opt{border:0;border-radius:0;background:transparent;box-shadow:none}
.dr-m-card .dv-form header,.dr-m-card .dv-sw-head{padding:14px 18px;border-bottom:1px solid var(--rule)}
.dr-m-card .dv-form footer{padding:12px 18px}
.dr-m-card .dv-sw-head .seg{width:auto;min-width:220px;border-radius:12px;background:var(--raise);border:0;padding:3px}
.dr-m-card .dv-sw-head .seg button{border-radius:9px;border:0;background:none;color:var(--ink-3)}
.dr-m-card .dv-sw-head .seg button[aria-pressed=true]{background:var(--panel);color:var(--ink);box-shadow:var(--shadow-btn)}
.dr-m-card .dv-sb-wrap{overflow-x:auto}
/* Hide empty "还没有画面" placeholder box on this page only without changing renderStoryboard */
.dr-m-card .dv-sb .sb-pic.sb-none{display:none}
.dr-m-card .dv-sb .sb-v:has(.sb-none){grid-template-columns:minmax(0,1fr);padding-left:0}
.dr-m-card .dv-sb td{padding:8px 6px}
.dr-m-card .dv-sb td.sb-t{padding:10px 10px}
.dr-m-card .dv-sb .sb-v:has(.sb-none) textarea{min-height:36px}
.dr-m-extra-row{display:none}
.dr-m-opts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;align-items:start}
.dr-m-opt{background:var(--panel);border-radius:16px;box-shadow:var(--shadow-card);padding:16px 18px;min-width:0}
.dr-m-opt .dv-opt{border:0;padding:0;background:transparent}
.dr-m-voice-head{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px}
.dr-m-voice-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:10px}
.dr-m-voice-meta{color:var(--ink-2)}
.dr-m-voice-warn{margin-top:8px;color:var(--cut)}
.dr-m-music-foot{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:10px;padding-top:10px;border-top:1px solid var(--rule)}
.dr-m-genbar{position:sticky;bottom:14px;z-index:4;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px 16px;padding:12px 18px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-float,var(--shadow-card));border:1px solid var(--rule)}
.dr-m-genbar p{margin:0;color:var(--ink);flex:1 1 260px;min-width:0}
.dr-m-genbar p[data-need="true"]{color:var(--warn-ink,var(--warn))}
.dr-m-progress{display:flex;align-items:center;flex-wrap:wrap;gap:10px 14px;padding:14px 18px;background:var(--panel);border-radius:16px;box-shadow:var(--shadow-card)}
.dr-m-meter{flex:1 1 180px;max-width:420px;height:8px;border:0;border-radius:99px;background:var(--raise);accent-color:var(--ac);overflow:hidden}
.dr-m-meter::-webkit-progress-bar{background:var(--raise);border-radius:99px}
.dr-m-meter::-webkit-progress-value{background:var(--ac);border-radius:99px}
.dr-m-how{list-style:none;margin:8px 0 0;padding:0;display:flex;flex-direction:column;gap:8px}
.dr-m-how li{display:grid;grid-template-columns:20px minmax(0,1fr);gap:8px;color:var(--ink-2)}
.dr-m-how li b{width:20px;height:20px;border-radius:50%;display:grid;place-items:center;background:var(--ac-bg);color:var(--ac-soft);font:600 var(--ty-label-size) var(--f-mo)}
.dr-m-how li small{display:block;font-size:var(--ty-label-size);color:var(--ink-3);margin-top:1px}
.dr-m-sb-src{margin:0;padding:10px 16px;border-bottom:1px solid var(--rule);background:var(--ac-bg);color:var(--ink-2);display:flex;gap:12px;align-items:baseline;flex-wrap:wrap}
.dr-m-design-inner{display:flex;align-items:center;gap:10px 18px;flex-wrap:wrap;width:100%}
.dr-m-design-inner .dv-sw i{background:var(--swatch)}
.dr-m-design-src{color:var(--ink-3)}
.dr-m-design{background:var(--panel);border-radius:16px;box-shadow:var(--shadow-card);padding:14px 18px;display:flex;align-items:center;gap:10px 18px;flex-wrap:wrap}
.dr-m-shots{display:grid;grid-template-columns:repeat(auto-fill,minmax(158px,1fr));gap:10px;min-width:0}
.dr-m-shots--wide{grid-template-columns:repeat(4,minmax(0,1fr))}
.dr-m-shot{background:var(--panel);border-radius:14px;box-shadow:var(--shadow-card);border:1px solid transparent;overflow:hidden;display:flex;flex-direction:column;min-width:0}
.dr-m-shot[data-state="failed"]{border-color:var(--cut-line)}
.dr-m-shot[data-state="writing"]{border-color:var(--ac-2)}
.dr-m-shot[data-state="interrupted"]{border-color:var(--warn-line)}
.dr-m-poster{position:relative;aspect-ratio:9/16;background:var(--media-bg);overflow:hidden}
.dr-m-shots--wide .dr-m-poster{aspect-ratio:16/9}
.dr-m-poster img{width:100%;height:100%;object-fit:contain;display:block;background:var(--media-bg)}
.dr-m-veil{position:absolute;inset:0;display:grid;place-items:center;align-content:center;gap:6px;padding:10px;text-align:center;color:var(--media-ink);background:color-mix(in srgb,var(--media-bg) 82%,transparent)}
.dr-m-veil--writing{background:color-mix(in srgb,var(--ac-bg) 90%,transparent);color:var(--ac-soft)}
.dr-m-veil--fail{background:var(--cut-bg);color:var(--cut)}
.dr-m-veil--wait{background:var(--panel-2);color:var(--ink-3)}
.dr-m-shot-body{padding:9px 10px 10px;display:flex;flex-direction:column;gap:5px;min-width:0;flex:1}
.dr-m-shot-head{display:flex;align-items:baseline;justify-content:space-between;gap:6px}
.dr-m-shot-head span{color:var(--ink-3);font-variant-numeric:tabular-nums;white-space:nowrap}
.dr-m-shot-text{color:var(--ink-2);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.dr-m-badges{display:flex;flex-wrap:wrap;gap:4px}
.dr-m-tag{display:inline-flex;align-items:center;padding:2px 7px;border-radius:99px;background:var(--ok-bg);color:var(--ok-ink);white-space:nowrap}
.dr-m-tag--run{background:var(--ac-bg);color:var(--ac-soft)}
.dr-m-tag--warn{background:var(--warn-bg);color:var(--warn-ink)}
.dr-m-tag--bad{background:var(--cut-bg);color:var(--cut)}
.dr-m-tag--off{background:var(--raise);color:var(--ink-3)}
.dr-m-fail-note{color:var(--cut)}
.dr-m-shot-acts{display:flex;flex-wrap:wrap;gap:6px;margin-top:auto;padding:4px 10px 10px}
.dr-m-retry-form{display:grid;gap:6px;margin-top:4px;padding:0 10px 10px}
.dr-m-retry-form .dr-m-shot-acts{padding:4px 0 0}
.dr-m-retry-form textarea{width:100%;box-sizing:border-box;min-height:58px;resize:vertical;border:1px solid var(--rule-2);border-radius:8px;padding:7px 9px;background:var(--panel-2);color:var(--ink);font:inherit}
.dr-m-hidden-input{display:none}
@media (max-width:1180px){
  .dr-m-shots--wide{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media (max-width:860px){
  .dr-m-opts,.dr-m-conflict-grid{grid-template-columns:minmax(0,1fr)}
  .dr-m-toprow .dv-kind .seg{width:100%;min-width:0;max-width:none}
  .dr-m-topmeta{width:100%;justify-content:space-between}
  .dr-m-card .dv-sw-body{grid-template-columns:minmax(0,1fr)}
  .dr-m-card .dv-sw-edit{border-right:0;border-bottom:1px solid var(--rule)}
  .dr-m-card .dv-sw-head .seg{width:100%;min-width:0}
  .dr-m-card .dv-sw-preview{grid-template-columns:minmax(0,1fr)}
  .dr-m-card .dv-sw-preview .dv-poster,.dr-m-card .dv-sw-empty{width:100%;max-width:220px;margin:0 auto;height:auto}
  .dr-m-card .dv-sb-wrap,.dr-m-card .dv-sb-wrap *{max-width:100%;box-sizing:border-box}
  .dr-m-card .dv-sb-wrap{overflow-x:visible;border-bottom:0;padding:10px}
  .dr-m-card .dv-sb,.dr-m-card .dv-pt{display:block;width:100%;min-width:0}
  .dr-m-card .dv-sb colgroup,.dr-m-card .dv-sb thead,.dr-m-card .dv-pt colgroup,.dr-m-card .dv-pt thead{display:none}
  .dr-m-card .dv-sb tbody,.dr-m-card .dv-pt tbody{display:grid;gap:12px}
  .dr-m-card .dv-sb tbody tr,.dr-m-card .dv-pt tbody tr{display:grid;gap:6px;padding:12px;border:1px solid var(--rule);border-radius:12px;background:var(--panel-2)}
  .dr-m-card .dv-sb tbody tr+tr td,.dr-m-card .dv-pt tbody tr+tr td{border-top:0}
  .dr-m-card .dv-sb td,.dr-m-card .dv-pt td{display:block;width:100%;border:0;padding:3px 0}
  .dr-m-card .dv-sb td.sb-t,.dr-m-card .dv-pt td.sb-t{display:flex;align-items:baseline;justify-content:space-between;padding:0 0 6px;border-bottom:1px solid var(--rule);order:1}
  .dr-m-card .dv-sb td:nth-child(3){order:2}
  .dr-m-card .dv-sb td:nth-child(2){order:3}
  .dr-m-extra-row{display:block;order:4}
  .dr-m-card .dv-sb td:nth-child(4),.dr-m-card .dv-sb td:nth-child(5),.dr-m-card .dv-sb td:nth-child(6){order:5}
  .dr-m-card .dv-sb tr[data-dm-extra="closed"] td:nth-child(4),
  .dr-m-card .dv-sb tr[data-dm-extra="closed"] td:nth-child(5),
  .dr-m-card .dv-sb tr[data-dm-extra="closed"] td:nth-child(6){display:none}
  .dr-m-card .dv-sb td:nth-child(2)::before{content:"画面";display:block;color:var(--ink-3);font-size:var(--ty-label-size);margin-bottom:2px}
  .dr-m-card .dv-sb td:nth-child(3)::before{content:"台词";display:block;color:var(--ink-3);font-size:var(--ty-label-size);margin-bottom:2px}
  .dr-m-card .dv-sb td:nth-child(4)::before{content:"字幕 / 花字";display:block;color:var(--ink-3);font-size:var(--ty-label-size);margin-bottom:2px}
  .dr-m-card .dv-sb td:nth-child(5)::before{content:"景别 · 运镜";display:block;color:var(--ink-3);font-size:var(--ty-label-size);margin-bottom:2px}
  .dr-m-card .dv-sb td:nth-child(6)::before{content:"音乐 / 音效";display:block;color:var(--ink-3);font-size:var(--ty-label-size);margin-bottom:2px}
  .dr-m-card .dv-pt td:nth-child(2)::before{content:"要表现什么";display:block;color:var(--ink-3);font-size:var(--ty-label-size);margin-bottom:2px}
  .dr-m-card .dv-pt td:nth-child(3)::before{content:"屏幕上的字";display:block;color:var(--ink-3);font-size:var(--ty-label-size);margin-bottom:2px}
  .dr-m-card .dv-pt td:nth-child(4)::before{content:"镜头配方";display:block;color:var(--ink-3);font-size:var(--ty-label-size);margin-bottom:2px}
  .dr-m-card .dv-pt td:nth-child(5)::before{content:"小节";display:block;color:var(--ink-3);font-size:var(--ty-label-size);margin-bottom:2px}
  .dr-m-card .dv-sb .sb-v{grid-template-columns:64px minmax(0,1fr);padding-left:0}
  .dr-m-card .dv-sb .sb-pic{width:64px}
  .dr-m-card .dv-sb textarea,.dr-m-card .dv-pt textarea{background:var(--panel);border-color:var(--rule)}
  .dr-m-card .dv-brief{grid-template-columns:minmax(0,1fr);gap:6px}
  .dr-m-shots,.dr-m-shots--wide{grid-template-columns:minmax(0,1fr);gap:10px}
  .dr-m-shot{display:grid;grid-template-columns:72px minmax(0,1fr);gap:10px;padding:10px;align-items:start}
  .dr-m-poster{width:72px;border-radius:10px}
  .dr-m-shots--wide .dr-m-poster{width:72px;aspect-ratio:16/9}
  .dr-m-shot-body{padding:0;gap:4px}
  .dr-m-shot-acts,.dr-m-retry-form{grid-column:1 / -1;padding:0}
  .dr-m-shot-acts{padding-top:4px}
  .dr-m-shot-acts .btn{flex:1 1 auto}
  .dr-m-genbar{bottom:calc(66px + env(safe-area-inset-bottom))}
  .dr-m-genbar .dr-m-acts,.dr-m-genbar .dr-m-acts .btn{width:100%}
}
`;

const esc = value => String(value ?? '').replace(/[&<>"']/g, ch =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));

function safeFileName(name) {
  const base = String(name ?? '').split(/[\\/]/).pop() || '配音.wav';
  return base.trim() || '配音.wav';
}

function shotNum(shot, index) {
  const num = Number(shot?.shotId);
  return Number.isFinite(num) && num > 0 ? String(num) : String(index + 1);
}

function utf8Bytes(value) {
  const text = JSON.stringify(value);
  return new TextEncoder().encode(text).byteLength;
}

function hasValidPalette(design) {
  const palette = design?.palette;
  if (!palette || typeof palette !== 'object') return false;
  return PALETTE_KEYS.some(key => /^#[0-9a-f]{6}$/i.test(String(palette[key] || '')));
}

function allShotsRendered(job) {
  const shots = job?.shots || [];
  return shots.length > 0 && shots.every(s => s.status === 'rendered');
}

function isJobBusy(job) {
  if (!job) return false;
  return (shouldPoll(job) && !['failed', 'stopped', 'interrupted', 'ready', 'done'].includes(job.status))
    || Boolean((job.shots || []).some(s => ['writing', 'rendering'].includes(s.status)))
    || job.output?.status === 'composing';
}

function isJobInterrupted(job) {
  if (!job) return false;
  return job.failureCode === 'process_interrupted'
    || job.status === 'interrupted'
    || job.status === 'stopped'
    || (job.shots || []).some(s => s.status === 'interrupted')
    || (job.status === 'failed' && (job.shots || []).some(s => s.status === 'queued'));
}

function errorCopy(error, fallback = '没做成，再试一次') {
  if (error?.code === 'form_unreadable') return '没读到上次没存的稿子，请重试。';
  if (error?.code === 'form_too_large') return '稿子太大了，超过 1 MB 上限，精简一点再存。';
  if (error?.code === 'handoff_changed') return '策划台又交了新版本，请先确认用哪一版。';
  if (error?.code === 'style_base_not_found') return '选的那个风格找不到了，重新选一个再试。';
  if (error?.code === 'beat_map_unavailable') return FAILURE_COPY.beat_map_unavailable;
  if (error?.code === 'narration_invalid') return FAILURE_COPY.narration_invalid;
  if (error?.code === 'claude_cli_unavailable') return FAILURE_COPY.claude_cli_unavailable;
  return toldOr(error, error?.code ? failureMessage(error.code) : fallback);
}

function isMusicHandled(token) {
  try { return Boolean(token && sessionStorage.getItem(MUSIC_HANDLED_PREFIX + token) === '1'); } catch { return false; }
}

function markMusicHandled(token) {
  try { if (token) sessionStorage.setItem(MUSIC_HANDLED_PREFIX + token, '1'); } catch { /* ignore */ }
}

/* ---------- WAV duration reader (no network/decoder needed) ---------- */
function parseWavSeconds(buffer) {
  if (!(buffer instanceof ArrayBuffer) || buffer.byteLength < 44) return null;
  const view = new DataView(buffer);
  const tag = offset => String.fromCharCode(
    view.getUint8(offset), view.getUint8(offset + 1), view.getUint8(offset + 2), view.getUint8(offset + 3),
  );
  if (tag(0) !== 'RIFF' || tag(8) !== 'WAVE') return null;
  let offset = 12;
  let byteRate = 0;
  let dataSize = 0;
  while (offset + 8 <= view.byteLength) {
    const id = tag(offset);
    const size = view.getUint32(offset + 4, true);
    const body = offset + 8;
    if (body > view.byteLength) break;
    if (id === 'fmt ' && size >= 16 && body + 12 <= view.byteLength) {
      byteRate = view.getUint32(body + 8, true);
    } else if (id === 'data') {
      dataSize = Math.min(size, view.byteLength - body);
      break;
    }
    offset = body + size + (size % 2);
  }
  if (!byteRate || !dataSize) return null;
  const seconds = dataSize / byteRate;
  return Number.isFinite(seconds) && seconds > 0 ? Math.round(seconds * 100) / 100 : null;
}

/* ---------- IndexedDB helpers for direct-voice:<projectId> ---------- */
function voiceStorageKey(projectId) {
  return `direct-voice:${projectId}`;
}

function openVoiceDb() {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === 'undefined') {
      reject(new Error('indexeddb_unavailable'));
      return;
    }
    const req = indexedDB.open(VOICE_DB_NAME, 1);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(VOICE_DB_STORE)) {
        db.createObjectStore(VOICE_DB_STORE);
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error('indexeddb_open_failed'));
  });
}

async function idbGetVoice(projectId) {
  const db = await openVoiceDb();
  try {
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(VOICE_DB_STORE, 'readonly');
      const req = tx.objectStore(VOICE_DB_STORE).get(voiceStorageKey(projectId));
      req.onsuccess = () => resolve(req.result ?? null);
      req.onerror = () => reject(req.error || new Error('indexeddb_get_failed'));
    });
  } finally {
    db.close();
  }
}

async function idbPutVoice(projectId, record) {
  const db = await openVoiceDb();
  try {
    await new Promise((resolve, reject) => {
      const tx = db.transaction(VOICE_DB_STORE, 'readwrite');
      const req = tx.objectStore(VOICE_DB_STORE).put(record, voiceStorageKey(projectId));
      req.onsuccess = () => resolve();
      req.onerror = () => reject(req.error || new Error('indexeddb_put_failed'));
    });
  } finally {
    db.close();
  }
}

async function idbDeleteVoice(projectId) {
  const db = await openVoiceDb();
  try {
    await new Promise((resolve, reject) => {
      const tx = db.transaction(VOICE_DB_STORE, 'readwrite');
      const req = tx.objectStore(VOICE_DB_STORE).delete(voiceStorageKey(projectId));
      req.onsuccess = () => resolve();
      req.onerror = () => reject(req.error || new Error('indexeddb_delete_failed'));
    });
  } finally {
    db.close();
  }
}

function summarizeFormCopy(form) {
  if (!form || typeof form !== 'object') return {count: 0, sample: '还没有内容'};
  const shots = Array.isArray(form.shots) ? form.shots : [];
  const count = shots.filter(s => {
    if (typeof s === 'string') return s.trim().length > 0;
    return String(s?.dialogue || s?.visual || '').trim().length > 0;
  }).length;
  const first = shots[0];
  const raw = typeof first === 'string' ? first : (first?.dialogue || first?.visual || form.product || '');
  const sample = safeText(raw).trim().slice(0, 36) || '还没有台词';
  return {count, sample};
}

function parseTextStoryboard(text) {
  return String(text || '')
    .split(/\r?\n/)
    .map(line => line.trim())
    .filter(Boolean)
    .map(dialogue => ({dialogue}));
}

function isNewerHandoff(currentHandoff, refHandoff, job) {
  if (!currentHandoff) return false;
  if (job?.handoffNewer) return true;
  if (!refHandoff) return false;
  if (currentHandoff.jobId !== refHandoff.jobId) return true;
  const curRev = Number(currentHandoff.revision);
  const oldRev = Number(refHandoff.revision);
  return Number.isFinite(curRev) && Number.isFinite(oldRev) && curRev > oldRev;
}

function contentSignature(payload) {
  return JSON.stringify({
    kind: payload.kind,
    shots: payload.shots,
    talkShots: payload.talkShots,
    promoShots: payload.promoShots,
    product: payload.product,
    style: payload.style,
    recipe: payload.recipe,
    bars: payload.bars,
    trackId: payload.trackId,
    startBar: payload.startBar,
    voice: payload.voice,
    styleState: payload.styleState,
    handoff: payload.handoff,
    handoffBackup: payload.handoffBackup,
    measured: payload.measured,
  });
}

function jobMatchesDraft(j, formState) {
  if (!j) return false;
  const jKind = j.kind || 'talk';
  if (formState.kind !== jKind) return false;
  if (jKind === 'promo') {
    const draftShots = (formState.promo.shots || []).filter(s => String(s.visual || '').trim());
    const jobShots = j.shots || [];
    if (draftShots.length !== jobShots.length) return false;
    return draftShots.every((d, i) => String(d.visual || '').trim() === String(jobShots[i]?.visual || '').trim()
      && String(d.text || '').trim() === String(jobShots[i]?.text || '').trim());
  }
  const draftShots = (formState.rows || []).filter(r => String(r.dialogue || '').trim());
  const jobShots = j.shots || [];
  if (draftShots.length !== jobShots.length) return false;
  return draftShots.every((d, i) => String(d.dialogue || '').trim() === String(jobShots[i]?.dialogue || '').trim());
}

function hasActiveDraftShots(formState) {
  if (formState.kind === 'promo') {
    return (formState.promo.shots || []).some(s => String(s.visual || '').trim());
  }
  return (formState.rows || []).some(r => String(r.dialogue || '').trim());
}

export async function mount(ctx) {
  const {root, signal, projectId, project, onStep, reload} = ctx;
  const css = new CSSStyleSheet();
  css.replaceSync(STYLES);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, css];

  let disposed = false;
  let step = ctx.step === 2 ? 2 : 1;
  let job = ctx.job || null;
  let initialLoading = true;
  let draftReadError = null;
  let localEditedDuringReadError = false;
  let saveState = ''; // '' | 'saving' | 'saved' | 'error' | 'conflict'
  let saveError = '';
  let actionAlert = null; // {tone: 'bad'|'warn'|'info', title, detail, action?}
  let baseVersion = 0;
  let lastSavedSignature = '';
  let conflict = null; // {serverForm, serverVersion, serverSavedAt, readFailed}
  let saveTimer = null;
  let saveInFlight = false;
  let savePending = false;
  let pendingKeepalive = false;
  let pendingForceSave = false;
  let draftPollTimer = null;
  let draftPollFailCount = 0;
  let clockTimer = null;
  let editingNew = !job;
  let busyGenerate = false;
  let busyStop = false;
  let busyResume = false;
  let busyVoiceRetry = false;
  let busyShotIds = new Set();
  let openRetryShotId = null;
  let retryDraftText = new Map();
  let promoAudio = null;
  let disposeEditor = null;
  let disposeStyle = null;
  let disposeUnsub = null;
  let recipePickerClose = null;
  let currentHandoff = null;
  let handoffLoadError = false;
  let stylesList = [];
  let styleLibrary = [];
  let stylesLoadError = false;
  let promoData = null; // {recipes, categories, tracks}
  let promoLoadError = false;
  let pendingPickedTrack = null; // {trackId, startBar} preserved when music list failed to load on return
  let voiceRecord = null; // {blob, name, seconds, savedAt, jobId}
  let voiceMissing = false;
  let voiceUploadFailedJobId = null;
  let voiceError = '';
  let pendingRestoreFocus = null;
  let restoringFocus = false;
  let pendingRescriptOfferJob = null; // job whose shots differ from unsaved draft on "改分镜"
  let expandedMobileExtras = new Set();

  const form = {
    kind: job?.kind || 'talk',
    rows: [],
    promo: newPromoDraft(),
    handoff: null,
    handoffBackup: null,
    measured: false,
    mode: 'base',
    base: null,
    adjust: '',
    text: '',
    revise: '',
    draft: null,
    accepted: false,
    revising: false,
    focus: {screen: 'direct', shotId: null, field: null},
    cursor: null,
    voice: null, // {name, seconds}
  };

  root.innerHTML = `<div class="dr-make" data-dr-make>
    <div data-dm-notice></div>
    <div data-dm-conflict></div>
    <div data-dm-body></div>
    <input class="dr-m-hidden-input" type="file" accept=".wav,audio/wav" data-dm-voice-input>
    <input class="dr-m-hidden-input" type="file" accept=".json,.txt,application/json,text/plain" data-dm-import-input>
  </div>`;

  const noticeEl = root.querySelector('[data-dm-notice]');
  const conflictEl = root.querySelector('[data-dm-conflict]');
  const bodyEl = root.querySelector('[data-dm-body]');
  const voiceInput = root.querySelector('[data-dm-voice-input]');
  const importInput = root.querySelector('[data-dm-import-input]');

  const directApi = path => request(path, {signal});

  async function sendPost(path, body, {binary = false, skipApproval = false, detached = false} = {}) {
    // When `detached` is true (e.g. narration upload after job creation), do not tie fetch to page `signal`.
    const bootstrap = await request('/api/bootstrap', detached ? {} : {signal});
    const csrf = bootstrap.csrfToken;
    const headers = {
      'X-Content-OS-CSRF': csrf,
      'Content-Type': binary ? 'audio/wav' : 'application/json',
    };
    const send = key => fetch(path, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {...headers, ...(key ? {'Idempotency-Key': key} : {})},
      body: binary ? body : JSON.stringify(body),
    });
    const response = skipApproval ? await send(crypto.randomUUID()) : await withApproval(send, {csrf});
    const payload = await response.json().catch(() => null);
    if (!response.ok || !payload?.ok) {
      const err = new Error(payload?.error?.message || 'request failed');
      err.code = payload?.error?.code;
      err.status = response.status;
      err.told = typeof payload?.error?.message === 'string' ? payload.error.message : '';
      throw err;
    }
    return payload;
  }

  function serializeTalkRows(rows) {
    return (rows || []).map(r => ({
      dialogue: String(r?.dialogue ?? ''),
      visual: String(r?.visual ?? ''),
      subtitle: String(r?.subtitle ?? ''),
      camera: String(r?.camera ?? ''),
      audio: String(r?.audio ?? ''),
    }));
  }

  function serializePromoShots(shots) {
    return (shots || []).map(s => ({
      visual: String(s?.visual ?? ''),
      text: String(s?.text ?? ''),
      recipeId: s?.recipeId || null,
      bars: s?.bars === 'auto' || s?.bars == null ? 'auto' : Number(s.bars) || 'auto',
    }));
  }

  function serializeForm() {
    const isPromo = form.kind === 'promo';
    const talkShots = serializeTalkRows(form.rows);
    const promoShots = serializePromoShots(form.promo.shots);
    const styleText = form.mode === 'base'
      ? (form.adjust.trim() || form.base?.name || form.base?.title || '')
      : (form.text.trim() || '');
    return {
      kind: form.kind,
      shots: isPromo ? promoShots : talkShots,
      talkShots,
      promoShots,
      product: String(form.promo.brief ?? ''),
      style: styleText,
      recipe: null,
      bars: null,
      trackId: form.promo.track?.file_sha256 || form.promo.trackId || null,
      startBar: Math.max(1, Number(form.promo.startBar) || 1),
      focus: {
        screen: 'direct',
        shotId: form.focus?.shotId ?? null,
        field: form.focus?.field ?? null,
      },
      voice: form.voice ? {
        name: form.voice.name || null,
        seconds: Number.isFinite(form.voice.seconds) ? form.voice.seconds : null,
      } : null,
      cursor: form.cursor ? {
        rowIndex: Number(form.cursor.rowIndex) || 0,
        field: String(form.cursor.field || ''),
        start: Number(form.cursor.start) || 0,
        end: Number(form.cursor.end) || 0,
      } : null,
      styleState: {
        mode: form.mode,
        base: form.base ? {
          kind: form.base.kind || null,
          id: form.base.id || null,
          projectId: form.base.projectId || null,
          jobId: form.base.jobId || null,
          title: form.base.title || null,
          name: form.base.name || null,
          createdAt: form.base.createdAt || null,
          posterUrl: form.base.posterUrl || null,
          clipUrl: form.base.clipUrl || null,
          design: form.base.design || null,
        } : null,
        adjust: form.adjust,
        text: form.text,
        revise: form.revise,
        draft: form.draft,
        accepted: Boolean(form.accepted),
      },
      handoff: form.handoff ? {
        jobId: form.handoff.jobId,
        revision: form.handoff.revision ?? null,
        title: form.handoff.title || null,
        handedAt: form.handoff.handedAt || null,
        narration: form.handoff.narration || null,
      } : null,
      handoffBackup: form.handoffBackup || null,
      measured: Boolean(form.measured),
    };
  }

  function applyServerForm(saved) {
    if (!saved || typeof saved !== 'object') return;
    form.kind = saved.kind === 'promo' ? 'promo' : 'talk';

    const talkSource = Array.isArray(saved.talkShots)
      ? saved.talkShots
      : (saved.kind !== 'promo' && Array.isArray(saved.shots) ? saved.shots : []);
    form.rows = normalizeRows(talkSource.map(s => (typeof s === 'string' ? {dialogue: s} : s)));

    const promoSource = Array.isArray(saved.promoShots)
      ? saved.promoShots
      : (saved.kind === 'promo' && Array.isArray(saved.shots) ? saved.shots : []);
    form.promo = newPromoDraft();
    form.promo.brief = typeof saved.product === 'string' ? saved.product : '';
    form.promo.shots = promoSource.map(s => ({
      visual: typeof s === 'string' ? s : String(s?.visual ?? ''),
      text: String(s?.text ?? ''),
      recipeId: s?.recipeId || null,
      bars: s?.bars === 'auto' || s?.bars == null ? 'auto' : Number(s.bars) || 'auto',
    }));
    form.promo.startBar = Math.max(1, Number(saved.startBar) || 1);
    form.promo.trackId = typeof saved.trackId === 'string' ? saved.trackId : null;
    form.promo.track = promoData?.tracks?.find(t => t.file_sha256 === form.promo.trackId) || null;

    if (saved.styleState && typeof saved.styleState === 'object') {
      const ss = saved.styleState;
      form.mode = ss.mode === 'new' ? 'new' : 'base';
      form.base = ss.base || null;
      form.adjust = String(ss.adjust ?? '');
      form.text = String(ss.text ?? '');
      form.revise = String(ss.revise ?? '');
      form.draft = ss.draft || null;
      form.accepted = Boolean(ss.accepted);
    } else if (typeof saved.style === 'string' && saved.style.trim()) {
      form.adjust = saved.style.trim();
    }
    form.focus = saved.focus && typeof saved.focus === 'object'
      ? {screen: 'direct', shotId: saved.focus.shotId ?? null, field: saved.focus.field ?? null}
      : {screen: 'direct', shotId: null, field: null};
    form.cursor = saved.cursor && typeof saved.cursor === 'object'
      ? {
        rowIndex: Number(saved.cursor.rowIndex) || 0,
        field: String(saved.cursor.field || ''),
        start: Number(saved.cursor.start) || 0,
        end: Number(saved.cursor.end) || 0,
      }
      : null;
    form.voice = saved.voice && typeof saved.voice === 'object' && saved.voice.name
      ? {name: String(saved.voice.name), seconds: Number.isFinite(saved.voice.seconds) ? saved.voice.seconds : null}
      : null;
    form.handoff = saved.handoff || null;
    form.handoffBackup = saved.handoffBackup || null;
    form.measured = Boolean(saved.measured);
  }

  function reconcileStyleBase() {
    if (form.base?.kind === 'library') {
      const match = styleLibrary.find(x => x.id === form.base.id);
      if (match) form.base = {...match, kind: 'library'};
    } else if (form.base?.jobId && form.base?.projectId) {
      const match = stylesList.find(x => x.projectId === form.base.projectId && x.jobId === form.base.jobId);
      if (match) form.base = match;
    } else if (!form.base) {
      if (form.kind === 'promo') {
        const uiStyle = styleLibrary.find(x => x.id === 'ui') || styleLibrary[0];
        if (uiStyle) form.base = {...uiStyle, kind: 'library'};
      } else if (stylesList.length) {
        form.base = stylesList[0];
      } else if (styleLibrary.length) {
        form.base = {...styleLibrary[0], kind: 'library'};
      }
    }
  }

  function updateSaveStatusEl() {
    const el = root.querySelector('[data-dm-save-state]');
    if (!el) return;
    if (draftReadError) {
      el.dataset.tone = 'bad';
      el.textContent = localEditedDuringReadError ? '现在写的还没存' : '没读到上次的稿子';
    } else if (saveState === 'saving') {
      el.dataset.tone = '';
      el.textContent = '正在存…';
    } else if (saveState === 'saved') {
      el.dataset.tone = 'ok';
      el.textContent = '已自动存好';
    } else if (saveState === 'conflict') {
      el.dataset.tone = 'bad';
      el.textContent = '另一个页面也改过';
    } else if (saveState === 'error') {
      el.dataset.tone = 'bad';
      el.textContent = '没存上';
    } else {
      el.dataset.tone = '';
      el.textContent = '';
    }
  }

  function scheduleSave() {
    if (draftReadError) {
      localEditedDuringReadError = true;
      updateSaveStatusEl();
      renderNotice();
      return;
    }
    if (conflict) return;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => { void flushSave({keepalive: false}); }, SAVE_DEBOUNCE_MS);
  }

  async function flushSave({keepalive = false, force = false, isUnload = false} = {}) {
    if (draftReadError || conflict) return false;
    const payload = serializeForm();
    const sig = contentSignature(payload);
    if (!force && sig === lastSavedSignature) {
      clearTimeout(saveTimer);
      saveTimer = null;
      return true;
    }
    const byteSize = utf8Bytes(payload);
    const overKeepalive = byteSize > KEEPALIVE_MAX_BYTES;
    if (isUnload && keepalive && overKeepalive) {
      // Browser keepalive caps at 64 KB; keep any pending saveTimer so returning saves it.
      return false;
    }
    const effectiveKeepalive = keepalive && !overKeepalive;

    clearTimeout(saveTimer);
    saveTimer = null;
    if (saveInFlight) {
      savePending = true;
      pendingKeepalive = effectiveKeepalive;
      pendingForceSave = pendingForceSave || force;
      return false;
    }
    saveInFlight = true;
    saveState = 'saving';
    saveError = '';
    if (!disposed) updateSaveStatusEl();
    try {
      // Use raw `deskRun` (not `ctx.run`) so leaving the screen never aborts the save via page `signal`.
      const res = await deskRun('direct.form.save', {
        projectId,
        form: payload,
        baseVersion,
      }, effectiveKeepalive ? {keepalive: true} : {});
      if (res?.data && Number.isInteger(res.data.version)) {
        baseVersion = res.data.version;
      }
      lastSavedSignature = sig;
      saveState = 'saved';
      saveError = '';
      if (!disposed) {
        updateSaveStatusEl();
        renderNotice();
      }
      return true;
    } catch (error) {
      if (error?.status === 409 && error?.code === 'form_changed') {
        saveState = 'conflict';
        await loadConflictServerCopy();
        if (!disposed) {
          updateSaveStatusEl();
          renderConflict();
        }
        return false;
      }
      saveState = 'error';
      saveError = errorCopy(error, '没存上，你填的还留在这里');
      if (!disposed) {
        updateSaveStatusEl();
        renderNotice();
      }
      return false;
    } finally {
      saveInFlight = false;
      // Flush any trailing edit even after `dispose()` so the last keystroke is never lost.
      if (savePending && !conflict && !draftReadError) {
        const nextKeepalive = pendingKeepalive;
        const nextForce = pendingForceSave;
        savePending = false;
        pendingKeepalive = false;
        pendingForceSave = false;
        await flushSave({keepalive: nextKeepalive, force: nextForce});
      } else {
        savePending = false;
        pendingKeepalive = false;
        pendingForceSave = false;
      }
    }
  }

  async function loadConflictServerCopy() {
    try {
      const latest = await deskRun('direct.form.show', {projectId});
      const data = latest?.data;
      if (!data || !Number.isInteger(data.version)) {
        throw new Error('invalid_conflict_response');
      }
      conflict = {
        serverForm: data.form || null,
        serverVersion: data.version,
        serverSavedAt: data.savedAt || null,
        readFailed: false,
      };
    } catch {
      conflict = {
        serverForm: null,
        serverVersion: null,
        serverSavedAt: null,
        readFailed: true,
      };
    }
  }

  function captureFocus(target) {
    if (!target || restoringFocus) return;
    if (target.matches?.('textarea[data-f]')) {
      const rowIndex = Number(target.dataset.row);
      const field = String(target.dataset.f || '');
      form.focus = {screen: 'direct', shotId: String(rowIndex + 1).padStart(2, '0'), field};
      form.cursor = {
        rowIndex,
        field,
        start: Number(target.selectionStart) || 0,
        end: Number(target.selectionEnd) || 0,
      };
    } else if (target.matches?.('tr[data-index] [data-field]')) {
      const tr = target.closest('tr[data-index]');
      const rowIndex = Number(tr?.dataset.index || 0);
      const field = String(target.dataset.field || '');
      form.focus = {screen: 'direct', shotId: String(rowIndex + 1).padStart(2, '0'), field};
      form.cursor = {
        rowIndex,
        field,
        start: Number(target.selectionStart) || 0,
        end: Number(target.selectionEnd) || 0,
      };
    }
  }

  function restorePendingFocus() {
    if (!pendingRestoreFocus) return;
    const c = pendingRestoreFocus;
    const sel = form.kind === 'promo'
      ? `tr[data-index="${c.rowIndex}"] [data-field="${c.field}"]`
      : `textarea[data-row="${c.rowIndex}"][data-f="${c.field}"]`;
    const el = bodyEl.querySelector(sel);
    if (!el) return;
    pendingRestoreFocus = null;
    restoringFocus = true;
    try {
      el.focus({preventScroll: true});
      if (typeof el.setSelectionRange === 'function') {
        const len = String(el.value || '').length;
        const start = Math.max(0, Math.min(c.start ?? len, len));
        const end = Math.max(start, Math.min(c.end ?? start, len));
        el.setSelectionRange(start, end);
      }
    } finally {
      restoringFocus = false;
    }
  }

  function enhanceMobileStoryboardCards(scopeEl) {
    const rows = scopeEl.querySelectorAll('table.dv-sb tbody tr');
    rows.forEach((tr, i) => {
      const rowData = form.rows[i] || {};
      const hasContent = ['subtitle', 'camera', 'audio'].some(f => String(rowData[f] || '').trim().length > 0);
      const isOpen = hasContent || expandedMobileExtras.has(i);
      tr.dataset.dmExtra = isOpen ? 'open' : 'closed';
      if (!hasContent && !tr.querySelector('.dr-m-extra-row')) {
        const td = document.createElement('td');
        td.className = 'dr-m-extra-row';
        td.innerHTML = `<button type="button" class="btn sm" data-dm-toggle-extra="${i}" aria-expanded="${String(isOpen)}">字幕、景别、音效</button>`;
        const btn = td.querySelector('button');
        btn.onclick = () => {
          if (expandedMobileExtras.has(i)) expandedMobileExtras.delete(i);
          else expandedMobileExtras.add(i);
          const nextOpen = expandedMobileExtras.has(i);
          tr.dataset.dmExtra = nextOpen ? 'open' : 'closed';
          btn.setAttribute('aria-expanded', String(nextOpen));
        };
        tr.append(td);
      }
    });
  }

  function cleanupEditors() {
    recipePickerClose?.();
    recipePickerClose = null;
    if (typeof disposeEditor === 'function') disposeEditor();
    else disposeEditor?.dispose?.();
    disposeEditor = null;
    if (typeof disposeStyle === 'function') disposeStyle();
    else disposeStyle?.dispose?.();
    disposeStyle = null;
  }

  function goToOutputStep() {
    if (typeof document !== 'undefined') {
      const btn = document.querySelector('[data-dr-step="3"]');
      if (btn) {
        btn.click();
        return;
      }
    }
    onStep?.(3);
  }

  function needsVoiceRetryBanner() {
    if (editingNew) return false;
    if (!voiceRecord?.blob || !job?.jobId || job.kind === 'promo') return false;
    if (['ready', 'aligning'].includes(job.narration?.status)) return false;
    if (voiceUploadFailedJobId && job.jobId === voiceUploadFailedJobId) return true;
    return Boolean(voiceRecord.jobId && voiceRecord.jobId === job.jobId);
  }

  function renderNotice() {
    const blocks = [];
    if (draftReadError) {
      const title = localEditedDuringReadError ? '现在写的还没存' : '没读到上次没存的稿子';
      const detail = localEditedDuringReadError
        ? `上次的稿子还没读到（${draftReadError}）。重试读到后若两份不一样，会让你选留哪一份。`
        : draftReadError;
      blocks.push(`<div class="dr-m-banner dr-m-banner--bad" role="alert" data-dm-draft-read-error>
        <div>
          <strong class="ty-row-title">${esc(title)}</strong>
          <p class="ty-note">${esc(detail)}</p>
        </div>
        <div class="dr-m-acts">
          <button type="button" class="btn sm" data-dm-reload-draft>重试</button>
        </div>
      </div>`);
    }
    if (saveState === 'error' && !conflict) {
      blocks.push(`<div class="dr-m-banner dr-m-banner--bad" role="alert">
        <div>
          <strong class="ty-row-title">刚才的修改没存上</strong>
          <p class="ty-note">${esc(saveError || '你填的还留在这里，点重试再存一次。')}</p>
        </div>
        <div class="dr-m-acts">
          <button type="button" class="btn sm" data-dm-retry-save>重试</button>
        </div>
      </div>`);
    }
    if (needsVoiceRetryBanner()) {
      const name = safeFileName(voiceRecord?.name || form.voice?.name || '配音.wav');
      const sec = Number.isFinite(voiceRecord?.seconds) ? ` · ${mmss(voiceRecord.seconds)}` : '';
      blocks.push(`<div class="dr-m-banner dr-m-banner--bad" role="alert" data-dm-voice-retry-banner>
        <div>
          <strong class="ty-row-title">配音还没传上去</strong>
          <p class="ty-note">${esc(name)}${esc(sec)} 还留在浏览器里，点「再传一次」传上去，传成了才删。</p>
        </div>
        <div class="dr-m-acts">
          <button type="button" class="btn sm pri" data-dm-voice-retry${busyVoiceRetry ? ' disabled' : ''}>再传一次</button>
        </div>
      </div>`);
    }
    if (pendingRescriptOfferJob && step === 1) {
      blocks.push(`<div class="dr-m-banner dr-m-banner--info" role="status" data-dm-rescript-offer>
        <div>
          <strong class="ty-row-title">你还有一份没用上的草稿</strong>
          <p class="ty-note">这里保留的是你上次写好的草稿。要改成现在这件任务的分镜，点右边的按钮。</p>
        </div>
        <div class="dr-m-acts">
          <button type="button" class="btn sm pri" data-dm-apply-job-shots>换成这一版的分镜</button>
          <button type="button" class="btn sm" data-dm-dismiss-rescript-offer>留着草稿</button>
        </div>
      </div>`);
    }
    if (stylesLoadError && step === 1) {
      blocks.push(`<div class="dr-m-banner" role="alert" data-dm-styles-error>
        <div>
          <strong class="ty-row-title">风格列表没读到</strong>
          <p class="ty-note">没有把风格列表当成空的，点再读一次。</p>
        </div>
        <div class="dr-m-acts">
          <button type="button" class="btn sm" data-dm-reload-styles>再读一次</button>
        </div>
      </div>`);
    }
    if (handoffLoadError && step === 1) {
      blocks.push(`<div class="dr-m-banner" role="alert" data-dm-handoff-error>
        <div>
          <strong class="ty-row-title">策划台分镜没读到</strong>
          <p class="ty-note">不知道策划台有没有交新分镜，点再读一次。</p>
        </div>
        <div class="dr-m-acts">
          <button type="button" class="btn sm" data-dm-reload-handoff>再读一次</button>
        </div>
      </div>`);
    }
    if (pendingPickedTrack && promoLoadError && step === 1) {
      blocks.push(`<div class="dr-m-banner" role="alert" data-dm-picked-track-error>
        <div>
          <strong class="ty-row-title">歌单没读到，刚才选的那首已先记下</strong>
          <p class="ty-note">点再读一次，读到后自动帮你选中。</p>
        </div>
        <div class="dr-m-acts">
          <button type="button" class="btn sm" data-dm-reload-promo>再读一次</button>
        </div>
      </div>`);
    }
    if (actionAlert) {
      const cls = actionAlert.tone === 'bad' ? 'dr-m-banner--bad' : actionAlert.tone === 'info' ? 'dr-m-banner--info' : '';
      const actions = [];
      if (actionAlert.action === 'beat-map') {
        actions.push('<button type="button" class="btn sm" data-dm-reread-beat>再读一次</button>');
        actions.push('<button type="button" class="btn sm" data-dm-beat-music>去音乐库</button>');
      } else if (actionAlert.action === 'settings') {
        actions.push('<button type="button" class="btn sm" data-dm-go-settings>去设置看看</button>');
        actions.push('<button type="button" class="btn sm" data-dm-refresh-job>重试</button>');
      }
      blocks.push(`<div class="dr-m-banner ${cls}" role="${actionAlert.tone === 'bad' ? 'alert' : 'status'}">
        <div>
          <strong class="ty-row-title">${esc(actionAlert.title)}</strong>
          ${actionAlert.detail ? `<p class="ty-note">${esc(actionAlert.detail)}</p>` : ''}
        </div>
        ${actions.length ? `<div class="dr-m-acts">${actions.join('')}</div>` : ''}
      </div>`);
    }
    if (step === 1 && isNewerHandoff(currentHandoff, form.handoff, job)) {
      const rev = currentHandoff.revision != null ? `第 ${currentHandoff.revision} 版` : '最新版';
      blocks.push(`<div class="dr-m-banner dr-m-banner--info" role="status" data-dm-handoff-newer>
        <div>
          <strong class="ty-row-title">策划台又交了一版</strong>
          <p class="ty-note">${esc(currentHandoff.title || '新分镜')}（${esc(rev)}）。你改过的会先留一份，随时能换回来。</p>
        </div>
        <div class="dr-m-acts">
          <button type="button" class="btn sm pri" data-dm-take-handoff>用新的</button>
        </div>
      </div>`);
    } else if (step === 1 && form.handoffBackup) {
      blocks.push(`<div class="dr-m-banner dr-m-banner--info" role="status" data-dm-handoff-backup>
        <div>
          <strong class="ty-row-title">已换成策划台的新分镜</strong>
          <p class="ty-note">你之前改过的那份还留着。</p>
        </div>
        <div class="dr-m-acts">
          <button type="button" class="btn sm" data-dm-restore-backup>换回来</button>
        </div>
      </div>`);
    }
    noticeEl.innerHTML = blocks.join('');
    noticeEl.querySelector('[data-dm-reload-draft]')?.addEventListener('click', () => retryLoadDraft());
    noticeEl.querySelector('[data-dm-retry-save]')?.addEventListener('click', () => flushSave({keepalive: false}));
    noticeEl.querySelector('[data-dm-voice-retry]')?.addEventListener('click', () => retryVoiceUpload());
    noticeEl.querySelector('[data-dm-apply-job-shots]')?.addEventListener('click', () => {
      if (pendingRescriptOfferJob) applyJobIntoForm(pendingRescriptOfferJob);
      pendingRescriptOfferJob = null;
      scheduleSave();
      paint();
    });
    noticeEl.querySelector('[data-dm-dismiss-rescript-offer]')?.addEventListener('click', () => {
      pendingRescriptOfferJob = null;
      renderNotice();
    });
    noticeEl.querySelector('[data-dm-reload-styles]')?.addEventListener('click', async () => {
      await loadStyles();
      paint();
    });
    noticeEl.querySelector('[data-dm-reload-handoff]')?.addEventListener('click', async () => {
      await loadHandoff();
      paint();
    });
    noticeEl.querySelector('[data-dm-reload-promo]')?.addEventListener('click', () => retryPromoLoad());
    noticeEl.querySelector('[data-dm-take-handoff]')?.addEventListener('click', takeNewHandoff);
    noticeEl.querySelector('[data-dm-restore-backup]')?.addEventListener('click', restoreHandoffBackup);
    noticeEl.querySelector('[data-dm-reread-beat]')?.addEventListener('click', () => rereadBeatMap());
    noticeEl.querySelector('[data-dm-beat-music]')?.addEventListener('click', () => openMusicLibrary());
    noticeEl.querySelector('[data-dm-go-settings]')?.addEventListener('click', () => ctx.go?.('settings', {tab: 'models'}));
    noticeEl.querySelector('[data-dm-refresh-job]')?.addEventListener('click', () => {
      actionAlert = null;
      renderNotice();
      reload?.();
    });
  }

  function renderConflict() {
    if (!conflict) {
      conflictEl.replaceChildren();
      return;
    }
    const mine = summarizeFormCopy(serializeForm());
    const readFailed = Boolean(conflict.readFailed || !Number.isInteger(conflict.serverVersion));
    const theirs = readFailed ? null : summarizeFormCopy(conflict.serverForm);
    const savedAt = conflict.serverSavedAt && Number.isFinite(Date.parse(conflict.serverSavedAt))
      ? styleTime(conflict.serverSavedAt)
      : '刚才';
    const theirsCardHtml = readFailed
      ? `<div class="dr-m-conflict-card" data-dm-conflict-theirs>
          <b class="ty-row-title">那边那一份没读到</b>
          <small class="ty-note">点「再读一次」看清两边再选。</small>
        </div>`
      : `<div class="dr-m-conflict-card" data-dm-conflict-theirs>
          <b class="ty-row-title">那边那一份（${esc(savedAt)}）</b>
          <small class="ty-note">${theirs.count} 镜 · ${esc(theirs.sample)}</small>
        </div>`;
    const actsHtml = readFailed
      ? `<button type="button" class="btn sm pri" data-dm-conflict-reread>再读一次</button>
        <button type="button" class="btn sm" data-dm-use-mine disabled>用这边的</button>
        <button type="button" class="btn sm" data-dm-use-theirs disabled>用那边的</button>`
      : `<button type="button" class="btn sm pri" data-dm-use-mine>用这边的</button>
        <button type="button" class="btn sm" data-dm-use-theirs${conflict.serverForm ? '' : ' disabled'}>用那边的</button>`;
    conflictEl.innerHTML = `<div class="dr-m-banner dr-m-banner--bad" role="alert" data-dm-conflict-box>
      <div>
        <strong class="ty-row-title">另一个页面也改过</strong>
        <p class="ty-note">两份都留着，先选一份继续用。</p>
        <div class="dr-m-conflict-grid">
          <div class="dr-m-conflict-card" data-dm-conflict-mine>
            <b class="ty-row-title">这边这一份</b>
            <small class="ty-note">${mine.count} 镜 · ${esc(mine.sample)}</small>
          </div>
          ${theirsCardHtml}
        </div>
      </div>
      <div class="dr-m-acts">${actsHtml}</div>
    </div>`;
    conflictEl.querySelector('[data-dm-conflict-reread]')?.addEventListener('click', async () => {
      await loadConflictServerCopy();
      renderConflict();
    });
    conflictEl.querySelector('[data-dm-use-mine]')?.addEventListener('click', async () => {
      if (conflict.readFailed || !Number.isInteger(conflict.serverVersion)) return;
      const targetVersion = conflict.serverVersion;
      conflict = null;
      baseVersion = targetVersion;
      conflictEl.replaceChildren();
      await flushSave({keepalive: false, force: true});
      paint();
    });
    conflictEl.querySelector('[data-dm-use-theirs]')?.addEventListener('click', () => {
      if (conflict.readFailed || !conflict.serverForm || !Number.isInteger(conflict.serverVersion)) return;
      const serverForm = conflict.serverForm;
      const targetVersion = conflict.serverVersion;
      conflict = null;
      baseVersion = targetVersion;
      applyServerForm(serverForm);
      reconcileStyleBase();
      lastSavedSignature = contentSignature(serializeForm());
      saveState = 'saved';
      conflictEl.replaceChildren();
      paint();
    });
  }

  function takeNewHandoff() {
    if (!currentHandoff) return;
    form.handoffBackup = {
      kind: form.kind,
      rows: form.rows.map(r => ({...r})),
      promo: {
        brief: form.promo.brief,
        shots: serializePromoShots(form.promo.shots),
        trackId: form.promo.track?.file_sha256 || form.promo.trackId || null,
        startBar: Math.max(1, Number(form.promo.startBar) || 1),
      },
      measured: form.measured,
      handoff: form.handoff ? {...form.handoff} : null,
    };
    form.handoff = structuredClone(currentHandoff);
    form.kind = 'talk';
    form.rows = handoffRows(form.handoff);
    form.measured = true;
    scheduleSave();
    paint();
  }

  function restoreHandoffBackup() {
    if (!form.handoffBackup) return;
    const backup = form.handoffBackup;
    form.kind = backup.kind === 'promo' ? 'promo' : 'talk';
    form.rows = normalizeRows(backup.rows || []);
    if (backup.promo && typeof backup.promo === 'object') {
      form.promo = newPromoDraft();
      form.promo.brief = String(backup.promo.brief ?? '');
      form.promo.shots = serializePromoShots(backup.promo.shots);
      form.promo.trackId = backup.promo.trackId || null;
      form.promo.track = promoData?.tracks?.find(t => t.file_sha256 === form.promo.trackId) || null;
      form.promo.startBar = Math.max(1, Number(backup.promo.startBar) || 1);
    }
    form.measured = Boolean(backup.measured);
    form.handoff = backup.handoff || null;
    form.handoffBackup = null;
    scheduleSave();
    if (form.kind === 'promo' && !promoData) {
      void retryPromoLoad();
      return;
    }
    paint();
  }

  function applyJobIntoForm(j) {
    form.kind = j.kind || 'talk';
    if (form.kind === 'promo') {
      form.promo = newPromoDraft();
      form.promo.brief = j.promo?.brief || '';
      form.promo.shots = (j.shots || []).map(s => ({
        visual: s.visual || s.dialogue || '',
        text: s.text || '',
        recipeId: s.recipe?.id || null,
        bars: s.bars || 'auto',
      }));
      form.promo.trackId = j.promo?.trackId || null;
      form.promo.track = promoData?.tracks?.find(t => t.file_sha256 === form.promo.trackId) || null;
      form.promo.startBar = j.promo?.startBar || 1;
    } else {
      form.rows = normalizeRows(j.shots || []);
    }
  }

  function preGenSummary() {
    if (form.kind === 'promo') {
      const validRows = form.promo.shots.filter(s => String(s.visual || '').trim());
      const bpm = form.promo.track?.promoBeat?.bpm || 120;
      const recipes = promoData?.recipes || [];
      const totals = promoTotals(validRows, bpm, recipes);
      const missing = promoMissing({
        shots: validRows,
        track: form.promo.track,
        startBar: form.promo.startBar,
        style: form.base,
        recipes,
      });
      if (missing) {
        const shortMsg = form.promo.track
          ? `《${form.promo.track.title}》从第 ${form.promo.startBar} 小节起只剩 ${Math.max(0, form.promo.track.promoBeat.bars - form.promo.startBar + 1)} 小节，这 ${validRows.length} 镜至少要 ${totals.bars} 小节`
          : '';
        const text = ({
          shots: '镜头表还空着：先写第一镜要表现什么',
          track: '还没选配乐：在右边选一首',
          short: shortMsg,
          style: '先选好风格，才能开始写画面',
        })[missing];
        return {text, need: true, disabled: true};
      }
      return {
        text: `${validRows.length} 镜，第 ${form.promo.startBar}–${form.promo.startBar + totals.bars - 1} 小节，约 ${mmss(totals.seconds)}，用你的 Claude 额度，不另外扣钱`,
        need: false,
        disabled: false,
      };
    }
    const summary = rowSummary(form.rows, form.measured);
    if (!summary.count) {
      return {text: '分镜还空着：先粘贴台词或导入分镜文件', need: true, disabled: true};
    }
    const [, styleNeed] = generationText(form.rows, form);
    if (styleNeed) {
      const [styleMsg] = generationText(form.rows, form);
      return {text: styleMsg, need: true, disabled: true};
    }
    const approx = form.measured ? '' : '约 ';
    return {
      text: `${summary.count} 镜，${approx}${mmss(summary.seconds)}，用你的 Claude 额度，不另外扣钱`,
      need: false,
      disabled: false,
    };
  }

  function updateGenBar() {
    const textEl = bodyEl.querySelector('[data-dm-gen-text]');
    const btnEl = bodyEl.querySelector('[data-dm-start]');
    if (!textEl || !btnEl) return;
    const {text, need, disabled} = preGenSummary();
    textEl.textContent = text;
    textEl.dataset.need = String(need);
    const overLimit = anyOver(bodyEl);
    btnEl.disabled = disabled || busyGenerate || overLimit || (form.kind === 'talk' && !canGenerate(form.rows, form, false, busyGenerate));
    const howFirstEl = bodyEl.querySelector('[data-dm-how-first]');
    if (howFirstEl) {
      const first = howFirst(form);
      howFirstEl.innerHTML = `${esc(first[0])}<small>${esc(first[1])}</small>`;
    }
  }

  async function openMusicLibrary() {
    captureFocus(document.activeElement);
    // Always flush before navigating to music library so cursor/focus is preserved.
    await flushSave({keepalive: true, force: true});
    try {
      chooseTrack({
        returnTo: {screen: 'direct', projectId, ...(job?.jobId ? {jobId: job.jobId} : {})},
        projectTitle: project?.title,
        trackId: form.promo.track?.file_sha256 || form.promo.trackId || null,
        revision: ctx.revision ?? null,
        draft: {
          step,
          musicPickerOrigin: 'make',
          focus: form.focus,
        },
      });
    } catch (error) {
      actionAlert = {tone: 'bad', title: '没打开音乐库', detail: errorCopy(error)};
      renderNotice();
    }
  }

  function applyPendingPickedTrack() {
    if (!pendingPickedTrack || !promoData?.tracks) return false;
    const found = promoData.tracks.find(t => t.file_sha256 === pendingPickedTrack.trackId || t.id === pendingPickedTrack.trackId) || null;
    if (!found) {
      pendingPickedTrack = null;
      actionAlert = {tone: 'bad', title: '没找到刚才选的那首歌', detail: '原来的歌还在，可以再试一次。'};
      return false;
    }
    form.promo.track = found;
    form.promo.trackId = found.file_sha256;
    if (Number.isInteger(pendingPickedTrack.startBar) && pendingPickedTrack.startBar >= 1) {
      form.promo.startBar = pendingPickedTrack.startBar;
    } else if (found.promoBeat?.firstBuildBar) {
      form.promo.startBar = found.promoBeat.firstBuildBar;
    }
    pendingPickedTrack = null;
    if (form.cursor) pendingRestoreFocus = {...form.cursor};
    return true;
  }

  async function applyReturnedMusicChoice() {
    const token = ctx.draft?.musicPickerResult?.token || ctx.draft?.musicPickerToken;
    if (!token || isMusicHandled(token)) return false;
    const result = readMusicPickerResult(token);
    if (!result) return false;
    markMusicHandled(token);
    if (ctx.draft) {
      delete ctx.draft.musicPickerResult;
      delete ctx.draft.musicPickerToken;
      delete ctx.draft.musicPickerOrigin;
    }
    if (result.cancelled || !result.trackId) {
      if (form.cursor) pendingRestoreFocus = {...form.cursor};
      return false;
    }
    pendingPickedTrack = {
      trackId: result.trackId,
      startBar: Number.isInteger(result.startBar) && result.startBar >= 1 ? result.startBar : null,
    };
    form.promo.trackId = result.trackId;
    if (!promoData) {
      try {
        await loadPromoData();
      } catch {
        promoLoadError = true;
        return false;
      }
    }
    const applied = applyPendingPickedTrack();
    if (applied) {
      await flushSave({keepalive: false, force: true});
    }
    return applied;
  }

  async function retryPromoLoad() {
    promoLoadError = false;
    try {
      await loadPromoData();
      if (applyPendingPickedTrack()) {
        await flushSave({keepalive: false, force: true});
      }
    } catch {
      promoLoadError = true;
    }
    paint();
  }

  async function rereadBeatMap() {
    promoData = null;
    promoLoadError = false;
    actionAlert = null;
    renderNotice();
    try {
      await loadPromoData();
      applyPendingPickedTrack();
      if (form.promo.trackId) {
        form.promo.track = promoData?.tracks?.find(t => t.file_sha256 === form.promo.trackId) || null;
      }
      if (form.promo.track?.promoBeat?.status !== 'ready') {
        actionAlert = {
          tone: 'bad',
          title: '这首歌的节拍图还是读不到',
          detail: FAILURE_COPY.beat_map_unavailable,
          action: 'beat-map',
        };
      }
    } catch (error) {
      promoLoadError = true;
      actionAlert = {
        tone: 'bad',
        title: '节拍图没读到',
        detail: errorCopy(error, FAILURE_COPY.beat_map_unavailable),
        action: 'beat-map',
      };
    }
    paint();
  }

  async function loadPromoData() {
    promoLoadError = false;
    const [r, m] = await Promise.all([
      directApi('/api/direct/recipes'),
      directApi('/api/review/music'),
    ]);
    if (!Array.isArray(r.recipes) || !Array.isArray(r.categories) || !Array.isArray(m.tracks)) {
      promoLoadError = true;
      throw new Error('invalid promo data');
    }
    promoData = {
      recipes: r.recipes,
      categories: r.categories,
      tracks: m.tracks.map(t => ({...t, id: t.id || t.file_sha256})),
    };
    if (form.promo.trackId) {
      form.promo.track = promoData.tracks.find(t => t.file_sha256 === form.promo.trackId) || null;
    }
    return promoData;
  }

  async function loadStyles() {
    try {
      const result = await directApi('/api/direct/styles');
      if (!Array.isArray(result.styles) || !Array.isArray(result.library)) {
        throw new Error('invalid styles');
      }
      stylesList = result.styles;
      styleLibrary = result.library;
      stylesLoadError = false;
      reconcileStyleBase();
    } catch {
      stylesLoadError = true;
    }
  }

  async function loadHandoff() {
    try {
      const result = await directApi(`/api/projects/${encodeURIComponent(projectId)}/direct/handoff`);
      currentHandoff = result.handoff || null;
      handoffLoadError = false;
      if (!job && !form.rows.length && form.kind === 'talk' && currentHandoff) {
        form.handoff = structuredClone(currentHandoff);
        form.rows = handoffRows(form.handoff);
        form.measured = true;
      }
    } catch {
      handoffLoadError = true;
    }
  }

  async function loadStoredVoice() {
    voiceRecord = null;
    voiceMissing = false;
    voiceError = '';
    try {
      const rec = await idbGetVoice(projectId);
      if (rec && rec.blob) {
        voiceRecord = rec;
        form.voice = {
          name: rec.name || rec.blob.name || '配音.wav',
          seconds: Number.isFinite(rec.seconds) ? rec.seconds : null,
        };
      } else if (form.voice) {
        voiceMissing = true;
      }
    } catch {
      if (form.voice) voiceMissing = true;
    }
  }

  async function handleVoicePicked(file) {
    if (!file) return;
    voiceError = '';
    try {
      const buf = await file.arrayBuffer();
      const seconds = parseWavSeconds(buf);
      if (seconds == null) {
        voiceError = FAILURE_COPY.narration_invalid;
        paintVoiceCard();
        return;
      }
      const detached = new Blob([buf], {type: file.type || 'audio/wav'});
      const record = {
        blob: detached,
        name: file.name || '配音.wav',
        seconds,
        savedAt: new Date().toISOString(),
        jobId: null,
      };
      await idbPutVoice(projectId, record);
      voiceRecord = record;
      voiceMissing = false;
      voiceUploadFailedJobId = null;
      form.voice = {name: record.name, seconds: record.seconds};
      scheduleSave();
      paintVoiceCard();
      renderNotice();
    } catch {
      voiceError = '配音没存进浏览器，请重新选一次';
      paintVoiceCard();
    } finally {
      voiceInput.value = '';
    }
  }

  async function uploadStoredVoiceToJob(targetJobId, {detached = false} = {}) {
    if (!voiceRecord?.blob || !targetJobId) return false;
    if (voiceRecord.jobId && voiceRecord.jobId !== targetJobId) return false;
    try {
      const uploadRes = await sendPost(
        `${jobUrl(projectId, targetJobId)}/narration`,
        voiceRecord.blob,
        {binary: true, skipApproval: true, detached},
      );
      if (uploadRes?.job) job = uploadRes.job;
      try { await idbDeleteVoice(projectId); } catch { /* ignore */ }
      voiceRecord = null;
      voiceMissing = false;
      voiceUploadFailedJobId = null;
      form.voice = null;
      return true;
    } catch (uploadError) {
      voiceUploadFailedJobId = targetJobId;
      actionAlert = {
        tone: 'bad',
        title: '配音还没传上去',
        detail: `${errorCopy(uploadError, FAILURE_COPY.narration_invalid)}（文件还留在浏览器里）`,
      };
      return false;
    }
  }

  async function retryVoiceUpload() {
    if (editingNew || !job?.jobId || !voiceRecord?.blob || busyVoiceRetry) return;
    if (voiceRecord.jobId !== job.jobId) return;
    busyVoiceRetry = true;
    renderNotice();
    try {
      const ok = await uploadStoredVoiceToJob(job.jobId, {detached: true});
      if (ok) {
        actionAlert = {tone: 'info', title: '配音传上去了', detail: '已从浏览器里清掉临时副本。'};
        await flushSave({keepalive: false});
        await reload?.();
      }
    } finally {
      busyVoiceRetry = false;
      if (!disposed) paint();
    }
  }

  async function handleImportFile(file) {
    if (!file) return;
    try {
      const raw = await file.text();
      let parsed = null;
      const isJson = file.name.toLowerCase().endsWith('.json') || raw.trim().startsWith('{') || raw.trim().startsWith('[');
      if (isJson) {
        parsed = JSON.parse(raw);
      }
      if (form.kind === 'promo') {
        if (parsed && Array.isArray(parsed.shots)) {
          form.promo.shots = parsed.shots.map(s => ({
            visual: typeof s === 'string' ? s : String(s?.visual ?? s?.dialogue ?? ''),
            text: String(s?.text ?? s?.subtitle ?? ''),
            recipeId: s?.recipeId || null,
            bars: s?.bars === 'auto' || s?.bars == null ? 'auto' : Number(s.bars) || 'auto',
          }));
        } else {
          form.promo.shots = splitRows(raw);
        }
      } else {
        if (parsed && Array.isArray(parsed.shots)) {
          if (parsed.shots.some(s => typeof s.dialogue !== 'string' || ['visual', 'subtitle', 'camera', 'audio'].some(f => s[f] != null && typeof s[f] !== 'string'))) {
            throw new Error('invalid_storyboard');
          }
          form.rows = normalizeRows(parsed.shots);
        } else if (Array.isArray(parsed)) {
          form.rows = normalizeRows(parsed.map(s => (typeof s === 'string' ? {dialogue: s} : s)));
        } else {
          form.rows = normalizeRows(parseTextStoryboard(raw));
        }
        form.handoff = null;
        form.measured = false;
      }
      actionAlert = null;
      scheduleSave();
      paint();
    } catch {
      actionAlert = {tone: 'bad', title: '分镜文件没读出来', detail: '请选 JSON 或一行一镜的文本文件。'};
      renderNotice();
    } finally {
      importInput.value = '';
    }
  }

  function paintVoiceCard() {
    const slot = bodyEl.querySelector('[data-dm-voice-card]');
    if (!slot) return;
    const handoffVoice = form.handoff?.narration;
    const hasLocal = Boolean(voiceRecord?.blob && form.voice);
    const title = handoffVoice && !hasLocal ? '配音（从策划台带过来）' : '配音（可以先选好）';
    const desc = hasLocal
      ? `已选好：${esc(safeFileName(form.voice.name))}${Number.isFinite(form.voice.seconds) ? ` · ${mmss(form.voice.seconds)}` : ''}。点「开始写画面」后自动传上去。`
      : handoffVoice
        ? `${esc(safeText(handoffVoice.voice || '配音'))} · ${mmss(handoffVoice.durationSeconds)}。生成时按这条配音实测时长。`
        : '现在选好 WAV，点「开始写画面」后自动传上去；也可以之后再传。';
    const warn = voiceMissing
      ? '<p class="dr-m-voice-warn ty-note" role="alert">配音要重新选一次</p>'
      : voiceError
        ? `<p class="dr-m-voice-warn ty-note" role="alert">${esc(voiceError)}</p>`
        : '';
    slot.innerHTML = `<div class="dr-m-voice-head"><h4 class="field-label">${title}</h4></div>
      <p class="dr-m-voice-meta ty-note">${desc}</p>
      ${warn}
      <div class="dr-m-voice-row">
        <button type="button" class="btn sm" data-dm-pick-voice>${hasLocal || handoffVoice ? '换一个配音…' : '选配音（WAV）…'}</button>
        ${hasLocal ? '<button type="button" class="btn sm" data-dm-clear-voice>去掉</button>' : ''}
      </div>`;
    slot.querySelector('[data-dm-pick-voice]')?.addEventListener('click', () => voiceInput.click());
    slot.querySelector('[data-dm-clear-voice]')?.addEventListener('click', async () => {
      try { await idbDeleteVoice(projectId); } catch { /* ignore */ }
      voiceRecord = null;
      voiceMissing = false;
      voiceUploadFailedJobId = null;
      voiceError = '';
      form.voice = null;
      scheduleSave();
      paintVoiceCard();
      renderNotice();
    });
  }

  function paintStyleSection() {
    if (typeof disposeStyle === 'function') disposeStyle();
    else disposeStyle?.dispose?.();
    disposeStyle = null;
    const slot = bodyEl.querySelector('[data-dm-style-slot]');
    if (!slot) return;
    disposeStyle = renderStyle(slot, {
      state: form,
      styles: stylesList,
      library: styleLibrary,
      rows: form.kind === 'promo' ? form.promo.shots.map(s => ({dialogue: s.visual})) : form.rows,
      projectId,
      jobId: job?.jobId || null,
      unavailable: job?.failureCode === 'claude_cli_unavailable',
      busy: busyGenerate,
      mmss,
      elapsed,
      failureMessage,
      onChange: redraw => {
        scheduleSave();
        if (redraw) paintStyleSection();
        updateGenBar();
      },
      onDraft: () => writeStyleDraft(false),
      onRevise: () => writeStyleDraft(true),
      onRedo: () => {
        clearTimeout(draftPollTimer);
        draftPollFailCount = 0;
        form.draft = null;
        form.accepted = false;
        form.revising = false;
        form.revise = '';
        scheduleSave();
        paintStyleSection();
        updateGenBar();
      },
    });
    if (draftBusy(form.draft)) scheduleDraftPoll();
  }

  function draftUrl() {
    return `/api/projects/${encodeURIComponent(projectId)}/direct/style-drafts`;
  }

  async function writeStyleDraft(revise) {
    if (anyOver(bodyEl)) return;
    const styleRows = form.kind === 'promo' ? form.promo.shots.map(s => ({dialogue: s.visual})) : form.rows;
    if (revise ? (!form.revise.trim() || draftBusy(form.draft) || busyGenerate) : !canDraft(styleRows, form, false, busyGenerate)) return;
    const previous = form.draft;
    draftPollFailCount = 0;
    form.accepted = false;
    form.revising = revise;
    form.draft = {...previous, status: 'designing', startedAt: new Date().toISOString()};
    paintStyleSection();
    updateGenBar();
    try {
      const result = await sendPost(
        draftUrl() + (revise ? '/' + encodeURIComponent(previous.draftId) + '/revise' : ''),
        revise ? {instruction: form.revise.trim()} : {text: form.text.trim(), shot: storyboard(styleRows).shots[0]},
      );
      if (disposed || signal.aborted) return;
      form.draft = result.draft;
      if (!draftBusy(form.draft)) form.revising = false;
      scheduleSave();
      paintStyleSection();
      updateGenBar();
      scheduleDraftPoll();
    } catch (error) {
      if (disposed || signal.aborted || error?.code === 'cancelled') return;
      form.draft = {...form.draft, status: 'failed', failureCode: error?.code || null};
      form.revising = false;
      paintStyleSection();
      updateGenBar();
    }
  }

  function scheduleDraftPoll() {
    clearTimeout(draftPollTimer);
    if (disposed || signal.aborted || !draftBusy(form.draft)) return;
    draftPollTimer = setTimeout(pollStyleDraft, DRAFT_POLL_MS);
  }

  async function pollStyleDraft() {
    if (!form.draft?.draftId || disposed || signal.aborted) return;
    try {
      const result = await directApi(draftUrl() + '/' + encodeURIComponent(form.draft.draftId));
      if (disposed || signal.aborted) return;
      draftPollFailCount = 0;
      if (actionAlert?.action === 'draft-poll') {
        actionAlert = null;
        renderNotice();
      }
      const old = JSON.stringify(form.draft);
      form.draft = result.draft;
      if (old !== JSON.stringify(form.draft)) {
        if (!draftBusy(form.draft)) form.revising = false;
        scheduleSave();
        paintStyleSection();
        updateGenBar();
      } else {
        const clk = bodyEl.querySelector('[data-draft-clock]');
        if (clk) clk.textContent = '已用 ' + mmss(elapsed(form.draft.startedAt));
      }
      scheduleDraftPoll();
    } catch {
      if (disposed || signal.aborted) return;
      // Do NOT mark draft failed or stop polling on transient read failures.
      draftPollFailCount += 1;
      if (draftPollFailCount >= 3) {
        actionAlert = {
          tone: 'warn',
          title: '没读到，正在再试',
          detail: '风格稿的进度暂时没读到，页面会继续自动再试。',
          action: 'draft-poll',
        };
        renderNotice();
      }
      scheduleDraftPoll();
    }
  }

  async function startGenerate() {
    if (busyGenerate || anyOver(bodyEl)) return;
    const {disabled} = preGenSummary();
    if (disabled) return;
    busyGenerate = true;
    updateGenBar();
    actionAlert = null;
    renderNotice();
    try {
      const payload = form.kind === 'promo'
        ? {...promoPayload(form.promo), ...stylePayload(form, projectId)}
        : {
          storyboard: storyboard(form.rows),
          ...stylePayload(form, projectId),
          ...(form.handoff ? {handoff: {jobId: form.handoff.jobId, revision: form.handoff.revision}} : {}),
        };
      const result = await sendPost(jobUrl(projectId), payload, {detached: true});
      job = result.job;
      editingNew = false;

      // Always continue narration upload even if user already navigated away!
      if (job.kind !== 'promo' && voiceRecord?.blob) {
        const bound = {...voiceRecord, jobId: job.jobId};
        voiceRecord = bound;
        try {
          await idbPutVoice(projectId, bound);
        } catch { /* keep in-memory jobId so retry banner still targets the right job */ }
        await uploadStoredVoiceToJob(job.jobId, {detached: true});
      }

      if (form.kind === 'promo') {
        form.promo = promoDraftAfter(form.promo, 'generated');
      }
      await flushSave({keepalive: false});
      if (disposed || signal.aborted) return;
      step = 2;
      await reload?.();
      if (!disposed) {
        if (onStep) {
          onStep(2);
        } else {
          paint();
          startClock();
        }
      }
    } catch (error) {
      if (disposed || signal.aborted || error?.code === 'cancelled') return;
      if (error?.code === 'beat_map_unavailable') {
        actionAlert = {tone: 'bad', title: '配乐的节拍图读不到', detail: FAILURE_COPY.beat_map_unavailable, action: 'beat-map'};
      } else if (error?.code === 'claude_cli_unavailable') {
        actionAlert = {tone: 'bad', title: FAILURE_COPY.claude_cli_unavailable, detail: '在终端里确认 Claude 能用，再回来点重试。', action: 'settings'};
      } else {
        actionAlert = {tone: 'bad', title: '没开始写画面', detail: errorCopy(error)};
      }
      renderNotice();
    } finally {
      busyGenerate = false;
      if (!disposed && step === 1) updateGenBar();
    }
  }

  function renderStep1() {
    cleanupEditors();
    const locked = Boolean(job && !editingNew);
    const isPromo = form.kind === 'promo';
    const {text, need, disabled} = preGenSummary();
    const firstHow = howFirst(form);
    const sideHtml = isPromo
      ? `<div class="dr-m-opt" data-dm-music-card></div>`
      : `<div class="dr-m-opt" data-dm-voice-card></div>`;
    const metaActions = [
      '<span class="dr-m-save-state ty-note" data-dm-save-state></span>',
      job && editingNew ? '<button type="button" class="btn sm" data-dm-back-job>回到当前任务</button>' : '',
    ].filter(Boolean).join('');

    bodyEl.innerHTML = `<div class="dr-m-setup">
      <div class="dr-m-toprow" data-design-id="direct-make-head">
        ${kindSeg(form.kind, locked)}
        <div class="dr-m-topmeta">${metaActions}</div>
      </div>
      <div class="dr-m-card" data-dm-script-slot></div>
      <div class="dr-m-opts">
        <div class="dr-m-opt">
          <h4 class="field-label">点「开始写画面」以后</h4>
          <ol class="dr-m-how ty-note">
            <li><b>1</b><span data-dm-how-first>${esc(firstHow[0])}<small>${esc(firstHow[1])}</small></span></li>
            <li><b>2</b><span>每一镜写一段动画代码，三镜同时写；自查不过的自动重写一次<small>每镜约 1–3 分钟</small></span></li>
            <li><b>3</b><span>写好一镜就逐帧渲染一镜<small>可以离开这一页，回来接着看</small></span></li>
          </ol>
        </div>
        ${sideHtml}
      </div>
      <div class="dr-m-card" data-dm-style-slot></div>
      <div class="dr-m-genbar" data-design-id="direct-make-bar">
        <p class="ty-body" data-dm-gen-text data-need="${String(need)}">${esc(text)}</p>
        <div class="dr-m-acts">
          <button type="button" class="btn sm pri" data-dm-start${disabled || busyGenerate ? ' disabled' : ''}>开始写画面</button>
        </div>
      </div>
    </div>`;

    updateSaveStatusEl();
    bodyEl.querySelector('[data-dm-back-job]')?.addEventListener('click', () => {
      editingNew = false;
      pendingRescriptOfferJob = null;
      step = allShotsRendered(job) ? 3 : 2;
      if (step === 3) goToOutputStep();
      else paint();
    });
    bodyEl.querySelectorAll('[data-kind]').forEach(btn => {
      btn.onclick = async () => {
        if (locked) return;
        const nextKind = btn.dataset.kind;
        if (nextKind === form.kind) return;
        form.kind = nextKind;
        if (nextKind === 'promo' && !promoData) {
          paint();
          try { await loadPromoData(); } catch { promoLoadError = true; }
          if (disposed || signal.aborted || form.kind !== 'promo') return;
        }
        reconcileStyleBase();
        scheduleSave();
        paint();
      };
    });
    bodyEl.querySelector('[data-dm-start]')?.addEventListener('click', startGenerate);

    const scriptSlot = bodyEl.querySelector('[data-dm-script-slot]');
    if (isPromo) {
      if (!promoData) {
        scriptSlot.innerHTML = promoLoadError
          ? stateBlock('error', {screen: 'direct', title: '配方和配乐没读到', detail: '点再读一次试试'})
          : stateBlock('loading', {screen: 'direct'});
        scriptSlot.querySelector('[data-state-action]')?.addEventListener('click', () => retryPromoLoad());
      } else {
        const redrawPromo = () => {
          scheduleSave();
          paintPromoSlots();
          updateGenBar();
        };
        const paintPromoSlots = () => {
          if (typeof disposeEditor === 'function') disposeEditor();
          else disposeEditor?.dispose?.();
          disposeEditor = renderPromoTable(scriptSlot, {
            state: form.promo,
            recipes: promoData.recipes,
            bpm: form.promo.track?.promoBeat?.bpm,
            onChange: changed => {
              scheduleSave();
              if (changed) paintPromoSlots();
              updateGenBar();
            },
            onRecipe: i => {
              recipePickerClose?.();
              recipePickerClose = openRecipePicker(root, {
                ...promoData,
                selected: form.promo.shots[i]?.recipeId || null,
                index: i,
                onChoose: id => {
                  if (form.promo.shots[i]) form.promo.shots[i].recipeId = id;
                  redrawPromo();
                },
              });
            },
            onImport: () => importInput.click(),
          });
          bindFocusTracking(scriptSlot);
          const musicSlot = bodyEl.querySelector('[data-dm-music-card]');
          if (musicSlot) {
            renderMusic(musicSlot, {
              tracks: promoData.tracks,
              track: form.promo.track,
              startBar: form.promo.startBar,
              shots: form.promo.shots,
              recipes: promoData.recipes,
              onSelect: t => {
                form.promo.track = t;
                form.promo.trackId = t.file_sha256;
                form.promo.startBar = t.promoBeat?.firstBuildBar || 1;
                if (t.promoBeat?.status !== 'ready') {
                  actionAlert = {
                    tone: 'bad',
                    title: '这首歌的节拍图读不到',
                    detail: FAILURE_COPY.beat_map_unavailable,
                    action: 'beat-map',
                  };
                  renderNotice();
                } else if (actionAlert?.action === 'beat-map') {
                  actionAlert = null;
                  renderNotice();
                }
                redrawPromo();
              },
              onStart: n => {
                form.promo.startBar = n;
                redrawPromo();
              },
              onLibrary: () => openMusicLibrary(),
              onPlay: t => {
                if (!promoAudio) promoAudio = new Audio();
                const abs = new URL(t.audio, location.href).href;
                if (promoAudio.src !== abs) {
                  promoAudio.pause();
                  promoAudio.src = abs;
                }
                if (promoAudio.paused) promoAudio.play().catch(() => {});
                else promoAudio.pause();
              },
            });
            if (promoData.tracks.length) {
              const foot = document.createElement('div');
              foot.className = 'dr-m-music-foot';
              foot.innerHTML = `<button type="button" class="btn sm" data-dm-go-music>去音乐库</button>`;
              if (form.promo.track && form.promo.track.promoBeat?.status !== 'ready') {
                foot.innerHTML += `<button type="button" class="btn sm" data-dm-reread-beat-inline>再读一次</button>`;
              }
              musicSlot.querySelector('.dv-opt')?.append(foot);
              foot.querySelector('[data-dm-go-music]')?.addEventListener('click', () => openMusicLibrary());
              foot.querySelector('[data-dm-reread-beat-inline]')?.addEventListener('click', () => rereadBeatMap());
            }
          }
          restorePendingFocus();
        };
        paintPromoSlots();
      }
    } else {
      const sourceNote = form.handoff
        ? `<p class="dr-m-sb-src ty-note"><span>从策划台交过来：「${esc(safeText(form.handoff.title || ''))}」${form.handoff.revision != null ? `第 ${form.handoff.revision} 版` : ''}${form.handoff.narration ? ` · 带配音（${esc(safeText(form.handoff.narration.voice || ''))} · ${mmss(form.handoff.narration.durationSeconds)}）` : ''}。在这里改只存本机。</span></p>`
        : '';
      disposeEditor = renderStoryboard(scriptSlot, {
        rows: form.rows,
        source: sourceNote,
        measured: form.measured,
        hasNarration: Boolean(form.handoff?.narration || voiceRecord?.blob),
        onTakeHandoff: takeNewHandoff,
        onImport: () => importInput.click(),
        onChange: (rows, measured) => {
          form.rows = rows;
          form.measured = measured;
          scheduleSave();
          updateGenBar();
          enhanceMobileStoryboardCards(scriptSlot);
        },
      });
      enhanceMobileStoryboardCards(scriptSlot);
      bindFocusTracking(scriptSlot);
      paintVoiceCard();
      restorePendingFocus();
    }
    paintStyleSection();
    updateGenBar();
  }

  function bindFocusTracking(scopeEl) {
    if (!scopeEl || scopeEl.dataset.dmFocusBound === '1') return;
    scopeEl.dataset.dmFocusBound = '1';
    const onFocusOrSel = e => captureFocus(e.target);
    scopeEl.addEventListener('focusin', onFocusOrSel);
    scopeEl.addEventListener('input', onFocusOrSel);
    scopeEl.addEventListener('keyup', onFocusOrSel);
    scopeEl.addEventListener('mouseup', onFocusOrSel);
  }

  function step2Subhead(j) {
    const shots = j.shots || [];
    const total = shots.length;
    const done = writtenCount(shots);
    const writing = shots.filter(s => s.status === 'writing');
    const failed = shots.find(s => s.status === 'failed');
    const interrupted = shots.find(s => s.status === 'interrupted')
      || (j.failureCode === 'process_interrupted' ? shots.find(s => s.status !== 'rendered') : null);
    const autoRetrying = writing.filter(s => !s.lastInstruction && (s.attempts || 0) > 1);

    if (j.design?.status === 'writing' || j.status === 'designing') {
      return {
        title: '正在定全片设计',
        lede: `定好后 ${total} 镜会开始写，可以离开，回来接着看。`,
      };
    }
    if (writing.length) {
      const nums = writing.map((s, idx) => shotNum(s, shots.indexOf(s) >= 0 ? shots.indexOf(s) : idx)).join('、');
      const retryNote = autoRetrying.length
        ? `第 ${autoRetrying.map(s => shotNum(s, shots.indexOf(s))).join('、')} 镜自动重写过 · `
        : '';
      return {
        title: `正在写第 ${nums} 镜`,
        lede: `${retryNote}已写好 ${done} / ${total} 镜，可以离开，回来接着看`,
      };
    }
    if (interrupted || j.status === 'stopped') {
      const where = interrupted ? shotNum(interrupted, shots.indexOf(interrupted)) : String(Math.min(total, done + 1));
      return {
        title: j.status === 'stopped' ? `停在第 ${where} 镜` : `写到第 ${where} 镜断了`,
        lede: `前面写好的 ${done} 镜都留着，点「接着写」不会重写已经写好的镜头。`,
      };
    }
    if (failed) {
      const num = shotNum(failed, shots.indexOf(failed));
      return {
        title: `第 ${num} 镜没写成`,
        lede: `其余 ${done} 镜已经写好。给这一镜写一句再试，或者直接再试。`,
      };
    }
    if (allShotsRendered(j)) {
      return {
        title: `${total} 镜都写好了`,
        lede: '可以去看成片或继续合成。',
      };
    }
    return {
      title: `正在准备（${done} / ${total} 镜）`,
      lede: '可以离开这一页，回来接着看。',
    };
  }

  function shotCardHtml(j, s, index) {
    const num = shotNum(s, index);
    const isPromo = j.kind === 'promo';
    const isWriting = s.status === 'writing';
    const isFailed = s.status === 'failed';
    const isInterrupted = s.status === 'interrupted';
    const isDone = ['written', 'rendering', 'rendered'].includes(s.status);
    const autoRewritten = (s.attempts || 0) > 1 && !s.lastInstruction;
    const wSec = isWriting ? writingSeconds(s) : null;
    const dur = isPromo && j.promo?.bpm ? promoShotTiming(s, j.promo.bpm) : `${shotSeconds(s).toFixed(1)} 秒`;
    const labelText = isDone
      ? writtenLabel(s)
      : isWriting
        ? (autoRewritten ? '正在自动重写' : '正在写')
        : isFailed
          ? '没写成'
          : isInterrupted
            ? '断了'
            : '等着写';
    const tagCls = isDone ? '' : isWriting ? 'dr-m-tag--run' : isFailed ? 'dr-m-tag--bad' : isInterrupted ? 'dr-m-tag--warn' : 'dr-m-tag--off';
    const media = s.posterRevision && !isWriting
      ? `<img src="${esc(posterUrl(projectId, j, s))}" alt="第 ${esc(num)} 镜画面">`
      : `<div class="dr-m-veil ${isFailed ? 'dr-m-veil--fail' : isWriting ? 'dr-m-veil--writing' : 'dr-m-veil--wait'}">
          <strong class="ty-row-title">${esc(labelText)}</strong>
          ${isWriting && wSec != null ? `<span class="ty-label" data-dm-shot-clock="${esc(s.shotId)}">已写 ${mmss(wSec)}</span>` : ''}
        </div>`;
    const errText = isFailed
      ? ((s.checks?.errors || []).map(e => safeText(e.message)).filter(Boolean).join('；') || failureMessage(s.failureCode) || '这一镜没写成，可以再试。')
      : '';
    const retryOpen = openRetryShotId === s.shotId;
    const draftVal = retryDraftText.get(s.shotId) || '';
    const busy = busyShotIds.has(s.shotId);
    const acts = isFailed
      ? `<div class="dr-m-shot-acts">
          <button type="button" class="btn sm pri" data-dm-open-retry="${esc(s.shotId)}"${busy ? ' disabled' : ''}>写一句再试</button>
          <button type="button" class="btn sm" data-dm-direct-retry="${esc(s.shotId)}"${busy ? ' disabled' : ''}>直接再试</button>
        </div>`
      : '';
    const retryForm = isFailed && retryOpen
      ? `<form class="dr-m-retry-form" data-dm-retry-form="${esc(s.shotId)}">
          <textarea maxlength="200" placeholder="说说这一镜想怎么改（最多 200 字）" aria-label="第 ${esc(num)} 镜重写说明">${esc(draftVal)}</textarea>
          <div class="dr-m-shot-acts">
            <button type="submit" class="btn sm pri"${busy ? ' disabled' : ''}>开始重写</button>
            <button type="button" class="btn sm" data-dm-cancel-retry>收起</button>
          </div>
        </form>`
      : '';
    return `<article class="dr-m-shot" data-dm-shot="${esc(s.shotId)}" data-state="${esc(s.status)}">
      <div class="dr-m-poster">${media}</div>
      <div class="dr-m-shot-body">
        <div class="dr-m-shot-head">
          <strong class="ty-row-title">第 ${esc(num)} 镜</strong>
          <span class="ty-label">${esc(dur)}</span>
        </div>
        <p class="dr-m-shot-text ty-note">${esc(safeText(isPromo ? s.visual : s.dialogue))}</p>
        <div class="dr-m-badges">
          <span class="dr-m-tag ${tagCls} ty-label">${esc(labelText)}</span>
          ${autoRewritten ? '<span class="dr-m-tag dr-m-tag--warn ty-label">自动重写过</span>' : ''}
        </div>
        ${errText ? `<p class="dr-m-fail-note ty-note">${esc(errText)}</p>` : ''}
      </div>
      ${acts}
      ${retryForm}
    </article>`;
  }

  function renderStep2() {
    cleanupEditors();
    if (!job) {
      bodyEl.innerHTML = stateBlock('empty', {screen: 'direct', title: '还没有分镜', label: '写分镜'});
      bodyEl.querySelector('[data-state-action]')?.addEventListener('click', () => {
        step = 1;
        editingNew = true;
        paint();
      });
      return;
    }
    const shots = job.shots || [];
    const total = shots.length;
    const done = writtenCount(shots);
    const busy = isJobBusy(job);
    const interrupted = !busy && isJobInterrupted(job);
    const {title, lede} = step2Subhead(job);
    const headActions = [];
    if (busy) {
      headActions.push(`<button type="button" class="btn sm" data-dm-stop${busyStop ? ' disabled' : ''}>停下</button>`);
    } else if (interrupted) {
      headActions.push(`<button type="button" class="btn sm pri" data-dm-resume${busyResume ? ' disabled' : ''}>接着写</button>`);
    } else if (allShotsRendered(job)) {
      headActions.push(`<button type="button" class="btn sm${needsVoiceRetryBanner() ? '' : ' pri'}" data-dm-go-output>去看成片</button>`);
    }
    if (!busy) {
      headActions.push('<button type="button" class="btn sm" data-dm-rescript>改分镜</button>');
    }
    const designHtml = job.design?.status === 'done'
      ? `<div class="dr-m-design"><div class="dr-m-design-inner"><b class="ty-note">全片设计</b><span class="dr-m-design-src ty-label">${esc(sourceText(job.design.source))}</span>${hasValidPalette(job.design) ? swatches(job.design) : ''}${designLines(job.design)}</div></div>`
      : '';
    const progressNote = busy
      ? `已用 ${mmss(elapsed(job.createdAt))} · 三镜同时写`
      : `已用 ${mmss(elapsed(job.createdAt))}`;

    bodyEl.innerHTML = `<div class="dr-m-setup">
      <div class="dr-m-head" data-design-id="direct-write-head">
        <div>
          <h2 class="sec-title ty-section-title">${esc(title)}</h2>
          <p class="ty-note" data-dm-write-lede>${esc(lede)}</p>
        </div>
        <div class="dr-m-acts">${headActions.join('')}</div>
      </div>
      <div class="dr-m-progress" data-design-id="direct-write-progress">
        <strong class="ty-row-title">${done} / ${total} 镜写好</strong>
        <progress class="dr-m-meter" value="${done}" max="${Math.max(1, total)}" aria-label="写画面进度"></progress>
        <span class="ty-note" data-dm-elapsed>${esc(progressNote)}</span>
      </div>
      ${designHtml}
      <div class="dr-m-shots${job.kind === 'promo' ? ' dr-m-shots--wide' : ''}" data-design-id="direct-write-shots">
        ${shots.map((s, i) => shotCardHtml(job, s, i)).join('')}
      </div>
    </div>`;
    applySwatches(bodyEl);

    bodyEl.querySelector('[data-dm-stop]')?.addEventListener('click', handleStopJob);
    bodyEl.querySelector('[data-dm-resume]')?.addEventListener('click', handleResumeJob);
    bodyEl.querySelector('[data-dm-go-output]')?.addEventListener('click', goToOutputStep);
    bodyEl.querySelector('[data-dm-rescript]')?.addEventListener('click', () => {
      if (hasActiveDraftShots(form) && !jobMatchesDraft(job, form)) {
        pendingRescriptOfferJob = job;
      } else {
        pendingRescriptOfferJob = null;
        applyJobIntoForm(job);
        scheduleSave();
      }
      editingNew = true;
      step = 1;
      paint();
    });
    bodyEl.querySelectorAll('[data-dm-open-retry]').forEach(btn => {
      btn.onclick = () => {
        openRetryShotId = btn.dataset.dmOpenRetry;
        paint();
        bodyEl.querySelector(`[data-dm-retry-form="${openRetryShotId}"] textarea`)?.focus();
      };
    });
    bodyEl.querySelectorAll('[data-dm-direct-retry]').forEach(btn => {
      btn.onclick = () => retryShot(btn.dataset.dmDirectRetry, '');
    });
    bodyEl.querySelector('[data-dm-cancel-retry]')?.addEventListener('click', () => {
      openRetryShotId = null;
      paint();
    });
    bodyEl.querySelectorAll('[data-dm-retry-form]').forEach(formEl => {
      const sid = formEl.dataset.dmRetryForm;
      const ta = formEl.querySelector('textarea');
      if (ta) {
        ta.oninput = () => { retryDraftText.set(sid, ta.value); };
      }
      formEl.onsubmit = e => {
        e.preventDefault();
        retryShot(sid, (ta?.value || '').trim());
      };
    });
  }

  async function handleStopJob() {
    if (!job || busyStop) return;
    busyStop = true;
    paint();
    try {
      await ctx.run('jobs.stop', {jobId: job.jobId});
      actionAlert = {tone: 'info', title: '已停下', detail: '已经写好的镜头都留着，随时点「接着写」。'};
      renderNotice();
      await reload?.();
    } catch (error) {
      actionAlert = {tone: 'bad', title: '没停下来', detail: errorCopy(error)};
      renderNotice();
    } finally {
      busyStop = false;
      if (!disposed) paint();
    }
  }

  async function handleResumeJob() {
    if (!job || busyResume) return;
    busyResume = true;
    paint();
    try {
      await ctx.run('jobs.resume', {jobId: job.jobId});
      actionAlert = null;
      renderNotice();
      await reload?.();
      startClock();
    } catch (error) {
      if (error?.code !== 'cancelled' && error?.state !== 'cancelled') {
        actionAlert = {tone: 'bad', title: '没接着写', detail: errorCopy(error)};
        renderNotice();
      }
    } finally {
      busyResume = false;
      if (!disposed) paint();
    }
  }

  async function retryShot(sid, instruction) {
    if (!job || busyShotIds.has(sid)) return;
    busyShotIds.add(sid);
    paint();
    try {
      const res = await sendPost(
        `${jobUrl(projectId, job.jobId)}/shots/${encodeURIComponent(sid)}/rewrite`,
        instruction ? {instruction} : {},
      );
      if (disposed || signal.aborted) return;
      if (res?.job) job = res.job;
      openRetryShotId = null;
      retryDraftText.delete(sid);
      actionAlert = null;
      renderNotice();
      await reload?.();
      startClock();
    } catch (error) {
      if (disposed || signal.aborted || error?.code === 'cancelled') return;
      actionAlert = {tone: 'bad', title: `第 ${shotNum({shotId: sid}, 0)} 镜没发起重试`, detail: errorCopy(error)};
      renderNotice();
    } finally {
      busyShotIds.delete(sid);
      if (!disposed) paint();
    }
  }

  function startClock() {
    clearInterval(clockTimer);
    if (disposed || signal.aborted || step !== 2 || !isJobBusy(job)) return;
    clockTimer = setInterval(() => {
      if (disposed || step !== 2 || !job) {
        clearInterval(clockTimer);
        return;
      }
      const el = bodyEl.querySelector('[data-dm-elapsed]');
      if (el) el.textContent = `已用 ${mmss(elapsed(job.createdAt))} · 三镜同时写`;
      for (const s of job.shots || []) {
        if (s.status === 'writing') {
          const clk = bodyEl.querySelector(`[data-dm-shot-clock="${s.shotId}"]`);
          const wSec = writingSeconds(s);
          if (clk && wSec != null) clk.textContent = `已写 ${mmss(wSec)}`;
        }
      }
    }, 1000);
  }

  function paint() {
    if (disposed || signal.aborted) return;
    renderNotice();
    renderConflict();
    if (initialLoading) {
      bodyEl.innerHTML = stateBlock('loading', {screen: 'direct'});
      return;
    }
    if (step === 2) {
      renderStep2();
      startClock();
    } else {
      clearInterval(clockTimer);
      renderStep1();
    }
  }

  async function loadInitialDraft() {
    draftReadError = null;
    try {
      const res = await ctx.run('direct.form.show', {projectId});
      if (disposed || signal.aborted) return;
      const data = res?.data || {};
      baseVersion = Number.isInteger(data.version) ? data.version : 0;
      if (data.form) {
        applyServerForm(data.form);
      }
      lastSavedSignature = contentSignature(serializeForm());
    } catch (error) {
      if (disposed || signal.aborted) return;
      draftReadError = errorCopy(error, '没读到上次没存的稿子，请重试。');
    }
  }

  async function retryLoadDraft() {
    try {
      const res = await ctx.run('direct.form.show', {projectId});
      if (disposed || signal.aborted) return;
      const data = res?.data || {};
      const nextVersion = Number.isInteger(data.version) ? data.version : 0;
      draftReadError = null;
      if (localEditedDuringReadError && data.form) {
        // User already typed while unreadable: show both copies for explicit choice.
        localEditedDuringReadError = false;
        saveState = 'conflict';
        conflict = {
          serverForm: data.form,
          serverVersion: nextVersion,
          serverSavedAt: data.savedAt || null,
          readFailed: false,
        };
        paint();
        return;
      }
      baseVersion = nextVersion;
      if (data.form) {
        applyServerForm(data.form);
        reconcileStyleBase();
        await loadStoredVoice();
      }
      if (localEditedDuringReadError) {
        localEditedDuringReadError = false;
        lastSavedSignature = '';
        await flushSave({keepalive: false, force: true});
      } else {
        lastSavedSignature = contentSignature(serializeForm());
      }
      paint();
    } catch (error) {
      if (disposed || signal.aborted) return;
      draftReadError = errorCopy(error, '没读到上次没存的稿子，请重试。');
      paint();
    }
  }

  voiceInput.onchange = () => {
    const file = voiceInput.files?.[0];
    if (file) void handleVoicePicked(file);
  };
  importInput.onchange = () => {
    const file = importInput.files?.[0];
    if (file) void handleImportFile(file);
  };

  const onSelChange = () => {
    const active = document.activeElement;
    if (active && bodyEl.contains(active)) captureFocus(active);
  };
  const onPageHide = () => {
    captureFocus(document.activeElement);
    void flushSave({keepalive: true, isUnload: true});
  };
  const onVisChange = () => {
    if (document.visibilityState === 'hidden') {
      captureFocus(document.activeElement);
      void flushSave({keepalive: true});
    }
  };
  document.addEventListener('selectionchange', onSelChange);
  window.addEventListener('pagehide', onPageHide);
  document.addEventListener('visibilitychange', onVisChange);

  if (ctx.direct?.on) {
    disposeUnsub = ctx.direct.on(snap => {
      if (disposed || signal.aborted) return;
      if (snap?.job) {
        const prevKey = JSON.stringify(job);
        const nextKey = JSON.stringify(snap.job);
        job = snap.job;
        if (job.failureCode === 'beat_map_unavailable' && !actionAlert) {
          actionAlert = {tone: 'bad', title: '配乐的节拍图读不到', detail: FAILURE_COPY.beat_map_unavailable, action: 'beat-map'};
        } else if (job.failureCode === 'claude_cli_unavailable' && !actionAlert) {
          actionAlert = {tone: 'bad', title: FAILURE_COPY.claude_cli_unavailable, detail: '在终端里确认 Claude 能用，再回来点重试。', action: 'settings'};
        }
        if (step === 2 && prevKey !== nextKey) {
          if (!openRetryShotId || !bodyEl.querySelector(`[data-dm-retry-form="${openRetryShotId}"] textarea:focus`)) {
            paint();
          }
        }
      }
    });
  }

  function dispose() {
    if (disposed) return;
    const currentPayload = serializeForm();
    const isDirty = !draftReadError && !conflict && contentSignature(currentPayload) !== lastSavedSignature;
    const shouldFlush = !draftReadError && !conflict && (isDirty || saveTimer !== null || savePending);
    disposed = true;
    clearTimeout(saveTimer);
    clearTimeout(draftPollTimer);
    clearInterval(clockTimer);
    document.removeEventListener('selectionchange', onSelChange);
    window.removeEventListener('pagehide', onPageHide);
    document.removeEventListener('visibilitychange', onVisChange);
    disposeUnsub?.();
    cleanupEditors();
    promoAudio?.pause();
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== css);
    if (shouldFlush) {
      // In-SPA screen switch: use keepalive only if <= 60 KB; larger forms send normal request.
      void flushSave({keepalive: true});
    }
  }

  signal?.addEventListener('abort', dispose, {once: true});

  paint();
  await loadInitialDraft();
  if (disposed || signal.aborted) return dispose;
  const tasks = [
    loadStyles(),
    loadHandoff(),
    loadStoredVoice(),
  ];
  if (form.kind === 'promo' || ctx.draft?.musicPickerResult) {
    tasks.push(loadPromoData().catch(() => { promoLoadError = true; }));
  }
  await Promise.allSettled(tasks);
  if (disposed || signal.aborted) return dispose;
  reconcileStyleBase();
  await applyReturnedMusicChoice();
  // Sync signature after initial handoff/voice hydration so opening without editing won't save.
  if (!draftReadError && !pendingPickedTrack) {
    lastSavedSignature = contentSignature(serializeForm());
  }
  if (job?.failureCode === 'beat_map_unavailable' && !actionAlert) {
    actionAlert = {tone: 'bad', title: '配乐的节拍图读不到', detail: FAILURE_COPY.beat_map_unavailable, action: 'beat-map'};
  } else if (job?.failureCode === 'claude_cli_unavailable' && !actionAlert) {
    actionAlert = {tone: 'bad', title: FAILURE_COPY.claude_cli_unavailable, detail: '在终端里确认 Claude 能用，再回来点重试。', action: 'settings'};
  }
  initialLoading = false;
  paint();
  return dispose;
}

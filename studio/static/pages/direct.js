/* Script-direct page outer frame and final-film step (S05b). */
import {
  FAILURE_COPY,
  elapsed,
  failureMessage,
  jobUrl,
  mmss,
  outputDurationSec,
  posterUrl,
  safeText,
  shotSeconds,
  shotStart,
  shouldPoll,
  writtenCount,
} from '/direct-view.js';
import {promoShotTiming} from '/direct-promo.js';
import {renderShotDetail} from '/direct-shot-detail.js';
import {renderRevisionLog} from '/direct-revision-log.js';
import {applySwatches, bannedText, motionText, sourceText, swatches} from '/direct-style.js';
import {chooseTrack, readMusicPickerResult} from '/pages/music.js';
import {withApproval} from '/ui/approval.js';
import {request, sheet, stateBlock, toldOr} from '/ui/desk.js';

const STYLES = `
.dr-page{color:var(--ink);font-family:var(--f-ui);overflow-wrap:anywhere}
.dr-page :where(h1,h2,h3,h4,p,ul,ol){margin:0;padding:0;list-style:none}
.dr-page [hidden],.dr-bar-slot:empty{display:none}
.dr-head{display:flex;align-items:flex-end;justify-content:space-between;gap:12px 16px;margin-bottom:20px}
.dr-head>div:first-child{min-width:0;flex:1 1 auto}
.dr-head h1{margin:0;color:var(--ink)}
.dr-crumb{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:0 0 4px;color:var(--ink-3)}
.dr-crumb button{border:0;background:none;padding:7px 0;margin:-7px 0;color:var(--ac-soft);font:inherit;line-height:inherit;cursor:pointer}
.dr-crumb span[aria-hidden]{color:var(--ink-3)}
.dr-acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px;flex:0 0 auto}
.dr-seg3{display:inline-flex;gap:2px;padding:3px;border-radius:12px;background:var(--raise)}
.dr-seg3 button{border:0;background:none;min-height:32px;padding:5px 12px;border-radius:9px;color:var(--ink-3);white-space:nowrap;text-align:center;cursor:pointer}
.dr-seg3 button[aria-pressed=true]{background:var(--panel);color:var(--ink);box-shadow:var(--shadow-btn)}
.dr-steps{display:flex;gap:4px;margin:0 0 22px;padding:6px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-card)}
.dr-steps li{flex:1 1 0;min-width:0}
.dr-steps button{display:flex;align-items:center;gap:10px;width:100%;min-height:54px;padding:7px 8px;border:0;background:none;border-radius:11px;text-align:left;color:var(--ink);cursor:pointer}
.dr-steps button:disabled{cursor:not-allowed;opacity:.55}
.dr-im{position:relative;flex:0 0 30px;width:30px;height:30px;border-radius:50%;overflow:hidden;display:grid;place-items:center;box-shadow:inset 0 0 0 1.5px var(--rule-2);color:var(--ink-3)}
.dr-tx{display:grid;min-width:0}
.dr-tx>span{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;overflow:hidden;word-break:break-word}
.dr-tx .ty-note{color:var(--ink-3)}
.dr-steps .dr-todo .dr-tx>span:first-child{color:var(--ink-3)}
.dr-steps .dr-done .dr-im{box-shadow:none;background:var(--ac);color:var(--on-ac)}
.dr-steps .dr-done .dr-im .ty-label{visibility:hidden}
.dr-steps .dr-done .dr-im::before{content:"";position:absolute;right:12px;bottom:10px;width:5px;height:10px;border:solid var(--on-ac);border-width:0 2px 2px 0;transform:rotate(45deg)}
.dr-steps .dr-cur button{background:var(--ac-bg)}
.dr-steps .dr-cur .dr-im{box-shadow:0 0 0 2px var(--ac);background:var(--panel)}
.dr-steps .dr-cur .dr-im .ty-label,.dr-steps .dr-cur .dr-tx .ty-note{color:var(--ac-soft)}
.dr-sub{display:flex;align-items:flex-end;justify-content:space-between;gap:12px 16px;margin-bottom:20px}
.dr-sub>div:first-child{min-width:0;flex:1 1 auto}
.dr-sub h2{margin:0;color:var(--ink)}
.dr-sub .ty-note{margin-top:4px;color:var(--ink-3)}
.dr-alert{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px 14px;margin-bottom:16px;padding:12px 16px;border-radius:14px;border:1px solid var(--warn-line);background:var(--warn-bg);color:var(--ink)}
.dr-alert--bad{border-color:var(--cut-line);background:var(--cut-bg)}
.dr-alert--ok{border-color:var(--ok-line);background:var(--ok-bg)}
.dr-alert>div:first-child{flex:1 1 220px;min-width:0}
.dr-alert strong{display:block;color:var(--ink)}
.dr-alert p{margin-top:2px;color:var(--ink-2)}
.dr-two{display:grid;grid-template-columns:312px minmax(0,1fr);gap:20px;align-items:start}
.dr-two--wide{grid-template-columns:minmax(0,1.15fr) minmax(0,1fr)}
.dr-port{position:relative;width:100%;aspect-ratio:9/16;border-radius:16px;overflow:hidden;background:linear-gradient(170deg,#10383C,var(--media-bg) 70%);color:var(--on-ac)}
.dr-port--wide{aspect-ratio:16/9}
.dr-port video,.dr-port>img{width:100%;height:100%;object-fit:contain;background:var(--media-bg);display:block}
.dr-port-empty{position:absolute;inset:0;display:grid;place-items:center;padding:24px;text-align:center;color:var(--media-ink)}
.dr-port-empty--err{align-content:center;gap:12px;background:var(--media-bg)}
.dr-port-empty--err p{margin:0;color:var(--media-ink)}
.dr-port-empty--err .btn{justify-self:center}
.dr-tc{position:absolute;left:12px;top:12px;z-index:2;width:max-content;max-width:calc(100% - 24px);padding:3px 7px;border-radius:6px;background:var(--media-scrim);color:var(--on-ac);font-variant-numeric:tabular-nums}
.dr-big{position:absolute;inset:62% 0 0 0;margin:auto;z-index:2;display:grid;place-items:center;width:60px;height:60px;border:0;border-radius:50%;background:color-mix(in srgb,var(--panel) 94%,transparent);color:var(--media-bg);cursor:pointer;transition:transform .15s}
.dr-port--wide .dr-big{inset:0;margin:auto}
.dr-big svg{width:24px;height:24px;fill:currentColor;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;margin-left:4px}
.dr-big[hidden]{display:none}
.dr-scrub-wrap{position:absolute;left:12px;right:12px;bottom:10px;z-index:2;display:flex;align-items:center;gap:8px;opacity:0;pointer-events:none;transition:opacity .15s}
.dr-port:hover .dr-scrub-wrap,.dr-scrub-wrap:focus-within,.dr-port[data-playing="true"] .dr-scrub-wrap,.dr-port[data-controls="true"] .dr-scrub-wrap{opacity:1;pointer-events:auto}
.dr-scrub{width:100%;margin:0;accent-color:var(--hi);cursor:pointer}
.dr-stack{display:grid;grid-template-columns:minmax(0,1fr);gap:16px;min-width:0;align-content:start}
.dr-box{background:var(--panel);border-radius:16px;box-shadow:var(--shadow-card);min-width:0}
.dr-pad{padding:18px 20px 20px}
.dr-box-head{margin-bottom:14px}
.dr-box-head h3{margin:0;color:var(--ink)}
.dr-box-head .ty-note{margin-top:4px;color:var(--ink-3)}
.dr-mini{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:10px}
.dr-mini--wide{grid-template-columns:repeat(4,minmax(0,1fr))}
.dr-mini button{display:block;min-width:0;padding:0;border:0;background:none;text-align:left;color:var(--ink);cursor:pointer;align-self:start}
.dr-mini button:disabled{cursor:not-allowed;opacity:.55}
.dr-mini button>.ty-body{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;overflow:hidden;margin-top:6px;color:var(--ink-2)}
.dr-pv{position:relative;display:block;aspect-ratio:3/4;border-radius:10px;overflow:hidden;background:linear-gradient(170deg,#17474C,var(--media-bg) 75%)}
.dr-mini--wide .dr-pv{aspect-ratio:16/9}
.dr-pv img{width:100%;height:100%;object-fit:cover;display:block}
.dr-pv .dr-tc{left:6px;top:6px;max-width:calc(100% - 12px)}
.dr-mini button[aria-current=true] .dr-pv{outline:3px solid var(--ac);outline-offset:1px}
.dr-poster-err,.dr-poster-veil{position:absolute;inset:0;display:grid;place-items:center;padding:8px;text-align:center;background:var(--media-scrim);color:var(--media-ink)}
.dr-poster-err{background:var(--media-bg)}
.dr-poster-veil--bad{color:var(--warn-line)}
.dr-shot-bad{position:absolute;left:6px;bottom:6px;z-index:2;padding:2px 6px;border-radius:6px;background:var(--cut-bg);color:var(--cut);border:1px solid var(--cut-line);white-space:nowrap}
.dr-lines{display:block}
.dr-lines li{display:flex;align-items:center;gap:12px;padding:12px 18px;border-top:1px solid var(--rule)}
.dr-lines li>div:not(.dr-acts){flex:1;min-width:0}
.dr-lines li .ty-note{margin-top:2px;color:var(--ink-3)}
.dr-lines li:first-child{border-top:0;border-top-left-radius:16px;border-top-right-radius:16px}
.dr-lines li:last-child{border-bottom-left-radius:16px;border-bottom-right-radius:16px}
.dr-lines li.dr-warnish{background:var(--warn-bg)}
.dr-tag{display:inline-flex;align-items:center;padding:3px 8px;border-radius:99px;background:var(--raise);color:var(--ink-3);white-space:nowrap;flex:none}
.dr-tag.ok{background:var(--ok-bg);color:var(--ok-ink)}
.dr-tag.warn{background:var(--warn-bg);color:var(--warn-ink)}
.dr-tag.bad{background:var(--cut-bg);color:var(--cut)}
.dr-sws{display:flex;gap:4px;flex:none}
.dr-sws i{width:18px;height:18px;border-radius:5px;background:var(--swatch,var(--raise));box-shadow:inset 0 0 0 1px rgba(21,32,33,.12)}
.dr-page .btn.sm{min-height:32px;padding:5px 11px;color:var(--ink-2)}
.dr-page .btn.sm.pri{color:var(--on-ac)}
.dr-bar-slot{position:sticky;bottom:14px;z-index:5;margin-top:20px}
.dr-make-host,.dr-log-host{min-width:0}
.dr-voice-input{display:none}
dialog.desk-sheet.dr-detail-sheet{width:min(1080px,calc(100vw - 24px));max-width:100%;height:min(92dvh,960px);max-height:92dvh;inset:0;margin:auto;border-radius:16px;padding:20px;overflow:auto;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal)}
dialog.desk-sheet.dr-detail-sheet .rv-detail{border:0;padding:0;grid-template-columns:minmax(260px,360px) minmax(0,1fr);gap:28px;justify-content:stretch}
dialog.desk-sheet.dr-detail-sheet .rv-stage{width:100%;max-width:360px}
@media (hover:hover){
  .dr-crumb button:hover{text-decoration:underline;text-underline-offset:3px}
  .dr-steps button:hover:not(:disabled){background:var(--panel-2)}
  .dr-steps .dr-cur button:hover{background:var(--ac-bg)}
  .dr-big:hover{transform:scale(1.05)}
}
@media (min-width:1696px){
  .dr-two{grid-template-columns:380px minmax(0,1fr)}
}
@media (max-width:1180px){
  .dr-two,.dr-two--wide{grid-template-columns:minmax(0,1fr)}
  .dr-port{max-width:270px;margin:0 auto}
  .dr-port--wide{max-width:100%}
}
@media (max-width:860px){
  .dr-head{flex-wrap:wrap;align-items:flex-start;margin-bottom:16px}
  .dr-head>div:first-child{flex:1 1 164px}
  .dr-head>.dr-acts{flex:1 1 100%}
  .dr-seg3{display:flex;width:100%}
  .dr-seg3 button{position:relative;flex:1;min-height:32px;padding:5px 4px}
  .dr-seg3 button::after{content:"";position:absolute;inset:-4px 0}
  .dr-crumb button,.dr-sub .btn,.dr-lines .btn.sm,.dr-alert .btn.sm{position:relative}
  .dr-crumb button::after,.dr-sub .btn::after,.dr-lines .btn.sm::after,.dr-alert .btn.sm::after{content:"";position:absolute;left:0;right:0;top:50%;height:42px;transform:translateY(-50%)}
  .dr-steps{gap:0;padding:5px}
  .dr-steps button{flex-direction:column;gap:5px;min-height:62px;padding:7px 2px 6px;text-align:center}
  .dr-im{flex:0 0 28px;width:28px;height:28px}
  .dr-steps .dr-done .dr-im::before{right:11px;bottom:9px}
  .dr-tx{max-width:100%;justify-items:center}
  .dr-tx .ty-note{display:none}
  .dr-sub{flex-wrap:wrap;align-items:flex-start;margin-bottom:16px}
  .dr-sub>div:first-child,.dr-sub>.dr-acts{flex:1 1 100%}
  .dr-mini,.dr-mini--wide{display:grid;grid-template-columns:none;grid-auto-flow:column;grid-auto-columns:116px;overflow-x:auto;margin:0 -20px;padding:4px 20px;scrollbar-width:none}
  .dr-mini::-webkit-scrollbar,.dr-mini--wide::-webkit-scrollbar{display:none}
  .dr-lines li{flex-wrap:wrap}
  .dr-lines li>div:not(.dr-acts){flex:1 1 150px}
  .dr-bar-slot{bottom:calc(66px + env(safe-area-inset-bottom))}
  dialog.desk-sheet.dr-detail-sheet{width:100vw;height:100dvh;max-height:100dvh;border-radius:0;padding:14px}
  dialog.desk-sheet.dr-detail-sheet .rv-detail{grid-template-columns:minmax(0,1fr);gap:18px}
  dialog.desk-sheet.dr-detail-sheet .rv-stage{max-width:280px;margin:0 auto}
}
@media (prefers-reduced-motion:reduce){
  .dr-big,.dr-scrub-wrap{transition:none}
}
`;

const PLAY_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>';
const POLL_FAST_MS = 2000;
const POLL_IDLE_MS = 20000;
const READING_WARN_CODES = new Set(['text_too_fast', 'too_fast', 'read_time', 'unreadable_text', 'reading_time', 'subtitle_too_fast']);
const READING_WARN_RE = /来不及读|读不完|只停\s*[\d.]+\s*秒/;
const READ_ERROR_COPY = '直出进度没读到，上一次读到的还在';
const DISMISS_PREFIX = 'direct-dismiss:';
const MUSIC_HANDLED_PREFIX = 'desk:direct-music-handled:';

const esc = value => String(value ?? '').replace(/[&<>"']/g, ch =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));

function shotNum(shot, index) {
  const num = Number(shot?.shotId);
  return Number.isFinite(num) && num > 0 ? String(num) : String(index + 1);
}

function shotCaption(shot, index, kind) {
  const num = shotNum(shot, index);
  const raw = shot?.mainAction || (kind === 'promo' ? shot?.visual : shot?.dialogue) || shot?.dialogue || '';
  const text = safeText(raw).trim();
  return text ? `${num}. ${text}` : `${num}. 第 ${num} 镜`;
}

function shotDurationSec(job, shot) {
  if (job?.kind === 'promo') {
    const bpm = Number(job?.promo?.bpm) || 120;
    const bars = Number(shot?.bars) || 0;
    return bars > 0 ? bars * 4 * 60 / bpm : shotSeconds(shot);
  }
  return shotSeconds(shot);
}

function shotDurationLabel(job, shot) {
  if (job?.kind === 'promo' && job?.promo?.bpm) {
    return promoShotTiming(shot, job.promo.bpm);
  }
  return `${shotSeconds(shot).toFixed(1)} 秒`;
}

function isShotWritten(shot) {
  return ['written', 'rendering', 'rendered'].includes(shot?.status);
}

function allShotsWritten(job) {
  return Boolean(job && Array.isArray(job.shots) && job.shots.length > 0 && writtenCount(job.shots) === job.shots.length);
}

function needsFastPoll(job) {
  if (!job) return false;
  if (shouldPoll(job)) return true;
  if (job.trackChange) return true;
  return (job.shots || []).some(shot => {
    const cur = (shot.versions || []).find(v => v.version === shot.currentVersion);
    return shot.look?.status === 'running' || cur?.verify?.status === 'running';
  });
}

function isDismissed(key) {
  try { return localStorage.getItem(DISMISS_PREFIX + key) === '1'; } catch { return false; }
}

function markDismissed(key) {
  try { localStorage.setItem(DISMISS_PREFIX + key, '1'); } catch { /* ignore storage restrictions */ }
}

function isMusicHandled(token) {
  try { return sessionStorage.getItem(MUSIC_HANDLED_PREFIX + token) === '1'; } catch { return false; }
}

function markMusicHandled(token) {
  try { sessionStorage.setItem(MUSIC_HANDLED_PREFIX + token, '1'); } catch { /* ignore */ }
}

function buildShortInstruction(shot, warning) {
  const msg = String(warning?.message || '');
  const quoted = msg.match(/[「“"]([^」”"]+)[」”"]/)?.[1] || shot?.text || shot?.mainAction || shot?.dialogue || '';
  const chars = msg.match(/(\d+)\s*个?字/)?.[1] || String(Array.from(quoted).length);
  const text = quoted
    ? `把「${quoted}」（要读 ${chars} 个字）改短一点，留足停顿时间`
    : `把这一镜屏幕上的字（要读 ${chars} 个字）改短一点，留足停顿时间`;
  return Array.from(text).slice(0, 200).join('');
}

function readingWarnings(projectId, job) {
  if (!job) return [];
  const items = [];
  (job.shots || []).forEach((shot, index) => {
    const list = shot.checks?.warnings || [];
    list.forEach((warning, wi) => {
      const code = String(warning?.code || '');
      const msg = String(warning?.message || '');
      if (!READING_WARN_CODES.has(code) && !READING_WARN_RE.test(msg)) return;
      const version = shot.currentVersion || 0;
      const key = `${projectId}:${job.jobId}:${shot.shotId}:${version}:${code || wi}`;
      if (isDismissed(key)) return;
      items.push({
        key,
        shot,
        num: shotNum(shot, index),
        detail: safeText(msg),
        instruction: buildShortInstruction(shot, warning),
      });
    });
  });
  return items;
}

function shotStartAt(job, index) {
  if (job?.kind === 'promo') {
    let acc = 0;
    for (let i = 0; i < index; i++) acc += shotDurationSec(job, job.shots[i]);
    return acc;
  }
  return shotStart(job?.shots || [], index);
}

function shotAtTime(job, sec) {
  const shots = job?.shots || [];
  if (!shots.length) return {shot: null, index: 0};
  let acc = 0;
  for (let i = 0; i < shots.length; i++) {
    acc += shotDurationSec(job, shots[i]);
    if (sec < acc || i === shots.length - 1) return {shot: shots[i], index: i};
  }
  return {shot: shots[shots.length - 1], index: shots.length - 1};
}

function staleEditedShot(job, lastEditedShotId) {
  if (!job) return null;
  const output = job.output || {};
  const composedMs = output.composedAt ? Date.parse(output.composedAt) : NaN;
  const shots = job.shots || [];
  if (output.status === 'ready' && Number.isFinite(composedMs)) {
    const newer = shots.filter(s => s.renderedAt && Date.parse(s.renderedAt) > composedMs);
    if (!newer.length) return null;
    if (lastEditedShotId) {
      const hit = newer.find(s => s.shotId === lastEditedShotId);
      if (hit) return hit;
    }
    return newer.sort((a, b) => Date.parse(b.renderedAt) - Date.parse(a.renderedAt))[0];
  }
  if (output.status === 'none' && (output.revision > 0 || Number.isFinite(composedMs))) {
    if (lastEditedShotId) {
      const hit = shots.find(s => s.shotId === lastEditedShotId);
      if (hit) return hit;
    }
    const withInstr = shots.find(s => s.lastInstruction);
    if (withInstr) return withInstr;
    const latest = [...shots].filter(s => s.renderedAt).sort((a, b) => Date.parse(b.renderedAt) - Date.parse(a.renderedAt))[0];
    return latest || shots[0] || null;
  }
  return null;
}

function soundKindLabel(job) {
  if (job?.kind === 'promo') return '只有音乐';
  const kind = job?.output?.kind;
  if (kind === 'narrated') return '带配音';
  if (kind === 'music') return '只有音乐';
  return '没有声音';
}

function hasEstimatedTiming(job) {
  if (!job || job.kind === 'promo') return false;
  return (job.shots || []).some(s => s.timingSource !== 'narration');
}

function errorCopy(error, fallback = '没做成，再试一次') {
  if (error?.code && Object.hasOwn(FAILURE_COPY, error.code)) return FAILURE_COPY[error.code];
  const map = {
    track_missing: '曲库里找不到这首歌，原来的歌和成片还在',
    context_changed: '任务在别处改过了，已保留原来的歌，刷新再试',
    job_busy: '任务正在忙，等它停下来再试',
    not_promo: '只有宣传片能换音乐',
    beat_map_unavailable: FAILURE_COPY.beat_map_unavailable,
    track_too_short: FAILURE_COPY.track_too_short,
    shots_not_ready: '还有镜头没写完，写完就能合成',
    narration_invalid: FAILURE_COPY.narration_invalid,
  };
  if (error?.code && Object.hasOwn(map, error.code)) return map[error.code];
  return toldOr(error, error?.code ? failureMessage(error.code) : fallback);
}

function stepLabelForWrite(job) {
  if (!job) return '还没开始';
  const shots = job.shots || [];
  const total = shots.length;
  const done = writtenCount(shots);
  if (done === total && total > 0) {
    const start = Date.parse(job.createdAt);
    const end = Math.max(...shots.map(s => Date.parse(s.writtenAt || s.renderedAt || '')).filter(Number.isFinite));
    const secs = Number.isFinite(start) && Number.isFinite(end) && end >= start ? (end - start) / 1000 : null;
    if (secs != null && secs >= 60) return `${total} 镜都好了，用了 ${Math.round(secs / 60)} 分钟`;
    if (secs != null) return `${total} 镜都好了，用了不到 1 分钟`;
    return `${total} 镜都好了`;
  }
  if (job.design?.status !== 'done') return '正在定全片设计';
  return `${done} / ${total} 镜写好`;
}

function stepLabelForOutput(job, lastEditedShotId = null, mediaDuration = null) {
  if (!job) return '还没合成';
  const status = job.output?.status;
  if (status === 'composing') return '正在合成';
  if (status === 'failed') return '合成没成';
  if (staleEditedShot(job, lastEditedShotId)) return '要重新合成';
  if (status === 'ready') {
    const dur = outputDurationSec(job, mediaDuration);
    return dur != null ? `${soundKindLabel(job)}，${mmss(dur)}` : `${soundKindLabel(job)}，时长没读到`;
  }
  return '还没合成';
}

function designSummaryText(design) {
  if (!design || design.status !== 'done') return '正在定全片设计';
  const parts = [];
  const motion = safeText(motionText(design)).trim();
  if (motion) parts.push(motion);
  const banned = Array.isArray(bannedText(design)) ? bannedText(design).slice(0, 2).map(x => safeText(x).trim()).filter(Boolean) : [];
  if (banned.length) {
    const missing = banned.filter(item => !motion.includes(item));
    if (missing.length) {
      const clause = `不用${missing.join('和')}`;
      if (!motion.includes(clause)) parts.push(clause);
    }
  }
  const seen = new Set();
  const deduped = [];
  for (const seg of parts.join('，').split(/[，,]\s*/)) {
    const s = seg.trim();
    if (!s || seen.has(s)) continue;
    seen.add(s);
    deduped.push(s);
  }
  return deduped.join('，') || sourceText(design.source) || '已定好全片风格';
}

async function probeModule(path, signal) {
  const response = await fetch(path, {signal});
  if (response.status === 404) return null;
  if (response.ok && response.headers.get('content-type')?.startsWith('text/html')) return null;
  if (!response.ok) throw Object.assign(new Error('module load failed'), {status: response.status});
  return import(path);
}

export async function mount(ctx) {
  const {root, signal, projectId, project} = ctx;
  const css = new CSSStyleSheet();
  css.replaceSync(STYLES);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, css];

  let disposed = false;
  let job = null;
  let readError = false;
  let readErrorState = 'error';
  let unavailable = false;
  let step = 3;
  let selectedShotId = ctx.draft?.selectedShotId || ctx.draft?.shotId || null;
  let lastEditedShotId = null;
  let notice = null; // {tone: 'ok'|'warn'|'bad', title, detail, actions?}
  let failedVoice = null; // {file, reason}
  let trackChangeDeskJobId = ctx.draft?.trackChangeDeskJobId || null;
  let revisionSummary = null; // {total, adopted}
  let promoCache = null;
  let pollTimer = null;
  let activeSheet = null;
  let moment = null;
  let detailContainer = null;
  let makeDispose = null;
  let makeOpenSeq = 0;
  let makeActiveStep = null;
  let makeAbort = null;
  let showingLog = false;
  let currentVideoKey = '';
  let lastSubHtml = '';
  let lastNotesHtml = '';
  let lastStepsHtml = '';
  let lastCenteredShotId = null;
  let lastMobileLayout = window.innerWidth <= 860;
  let resolvingTrackChange = false;
  let lastPosterRevs = new Map();
  let brokenPosters = new Map(); // shotId -> posterRevision that failed
  let videoFailed = false;
  let videoRetryNonce = 0;
  let lastMediaDuration = null;
  let audioTimer = null;
  let busyCompose = false;
  let busyShort = false;
  let busyVoice = false;
  let listeners = new Set();
  let initialResolved = false;

  const directApi = path => request(path, {signal});

  function currentVideoDuration() {
    if (videoFailed) return null;
    const video = playerEl.querySelector('video');
    if (!video || video.error) return null;
    return Number.isFinite(video.duration) && video.duration > 0 ? video.duration : null;
  }

  function currentOutputDuration() {
    return outputDurationSec(job, currentVideoDuration());
  }

  function getSnapshot() {
    return {
      projectId,
      project,
      job,
      state: readError ? readErrorState : !initialResolved ? 'loading' : !job ? 'empty' : job.status,
      step,
      selectedShotId,
      mediaDuration: currentVideoDuration(),
      readError,
      unavailable,
    };
  }

  function emit() {
    const snap = getSnapshot();
    for (const fn of listeners) {
      try { fn(snap); } catch { /* listener errors must not break page */ }
    }
  }

  async function loadPromoData() {
    if (promoCache) return promoCache;
    const [r, m] = await Promise.all([directApi('/api/direct/recipes'), directApi('/api/review/music')]);
    promoCache = {
      recipes: Array.isArray(r.recipes) ? r.recipes : [],
      categories: Array.isArray(r.categories) ? r.categories : [],
      tracks: Array.isArray(m.tracks) ? m.tracks.map(t => ({...t, id: t.id || t.file_sha256})) : [],
    };
    return promoCache;
  }

  async function sendPost(path, body, {binary = false, skipApproval = false} = {}) {
    const bootstrap = await request('/api/bootstrap', {signal});
    const csrf = bootstrap.csrfToken;
    const headers = {'X-Content-OS-CSRF': csrf, 'Content-Type': binary ? 'audio/wav' : 'application/json'};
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

  function seekPlayer(seconds) {
    if (videoFailed) return;
    const video = outputView.querySelector('video');
    if (!video || !Number.isFinite(seconds)) return;
    const max = currentOutputDuration();
    if (max == null) return;
    video.currentTime = Math.max(0, Math.min(seconds, max));
    updatePlayerBadge();
  }

  function playSoundRange(start, end) {
    const video = outputView.querySelector('video');
    if (!video) return;
    clearTimeout(audioTimer);
    seekPlayer(Number(start) || 0);
    video.play().catch(() => { /* ignore autoplay denial */ });
    const span = (Number(end) - Number(start)) * 1000;
    if (Number.isFinite(span) && span > 0) {
      audioTimer = setTimeout(() => { if (!disposed) video.pause(); }, span);
    }
  }

  ctx.direct = {
    data: getSnapshot,
    on(fn) {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    reload: () => refresh({latest: true}),
    act(op, args = {}) {
      return ctx.run(op, {projectId, ...args}).then(async res => {
        await refresh({latest: false});
        return res;
      });
    },
    player: {
      seek: seekPlayer,
      playSound: playSoundRange,
    },
  };

  root.innerHTML = `<div class="dr-page" data-dr-page>
    <header class="dr-head" data-design-id="direct-head">
      <div>
        <small class="dr-crumb ty-note">
          <button type="button" data-dr-go="projects">项目</button>
          <span aria-hidden="true">/</span>
          <button type="button" data-dr-go="files">${esc(project?.group || '其他作品')}</button>
        </small>
        <h1 class="ty-page-title" data-dr-title>${esc(project?.title || '脚本直出')}</h1>
      </div>
      <div class="dr-acts">
        <div class="dr-seg3" role="group" aria-label="做法">
          <button class="ty-body" type="button" aria-pressed="false" data-dr-mode="shots">按素材剪</button>
          <button class="ty-body" type="button" aria-pressed="false" data-dr-mode="script">按脚本做</button>
          <button class="ty-body" type="button" aria-pressed="true" data-dr-mode="direct">脚本直出</button>
        </div>
      </div>
    </header>
    <ol class="dr-steps" data-design-id="direct-steps" aria-label="做到哪一步"></ol>
    <div data-dr-notice></div>
    <div data-dr-state></div>
    <div data-dr-output-view hidden>
      <div class="dr-sub" data-design-id="direct-sub"></div>
      <div class="dr-two" data-dr-two>
        <div class="dr-port" data-design-id="direct-player"></div>
        <div class="dr-stack">
          <section class="dr-box dr-pad" data-design-id="direct-shots">
            <div class="dr-box-head">
              <h3 class="ty-card-title">逐镜看</h3>
              <small class="ty-note">点一镜，写一句要怎么改，只重做这一镜</small>
            </div>
            <div class="dr-mini" data-dr-mini></div>
          </section>
          <section class="dr-box" data-design-id="direct-notes"></section>
        </div>
      </div>
    </div>
    <div class="dr-make-host" data-dr-make-view hidden></div>
    <div class="dr-log-host" data-dr-log-view hidden></div>
    <input class="dr-voice-input" type="file" accept=".wav,audio/wav" data-dr-voice-input>
    <div class="dr-bar-slot" data-slot="bar"></div>
  </div>`;

  const stepsEl = root.querySelector('[data-design-id="direct-steps"]');
  const noticeEl = root.querySelector('[data-dr-notice]');
  const stateEl = root.querySelector('[data-dr-state]');
  const outputView = root.querySelector('[data-dr-output-view]');
  const subEl = root.querySelector('[data-design-id="direct-sub"]');
  const twoEl = root.querySelector('[data-dr-two]');
  const playerEl = root.querySelector('[data-design-id="direct-player"]');
  const miniEl = root.querySelector('[data-dr-mini]');
  const notesEl = root.querySelector('[data-design-id="direct-notes"]');
  const makeView = root.querySelector('[data-dr-make-view]');
  const logView = root.querySelector('[data-dr-log-view]');
  const voiceInput = root.querySelector('[data-dr-voice-input]');

  root.querySelector('[data-dr-go="projects"]').onclick = () => ctx.go('projects');
  root.querySelector('[data-dr-go="files"]').onclick = () => ctx.go('files');
  root.querySelectorAll('[data-dr-mode]').forEach(btn => {
    btn.onclick = () => {
      const target = btn.dataset.drMode;
      if (target !== 'direct') ctx.go(target);
    };
  });

  function saveLocalDraft() {
    if (!ctx.draft) return;
    ctx.draft.step = step;
    if (selectedShotId) ctx.draft.selectedShotId = selectedShotId;
    if (trackChangeDeskJobId) ctx.draft.trackChangeDeskJobId = trackChangeDeskJobId;
    else delete ctx.draft.trackChangeDeskJobId;
  }

  function disposeMake() {
    makeActiveStep = null;
    if (makeAbort) {
      const ctrl = makeAbort;
      makeAbort = null;
      ctrl.abort();
    }
    if (makeDispose) {
      const fn = makeDispose;
      makeDispose = null;
      if (typeof fn === 'function') fn();
      else fn?.dispose?.();
    }
  }

  async function openMakeStep(targetStep, {fromUser = false} = {}) {
    if (targetStep === 3) {
      switchToOutputStep();
      return;
    }
    if (makeActiveStep === targetStep && !showingLog) {
      step = targetStep;
      outputView.hidden = true;
      makeView.hidden = false;
      saveLocalDraft();
      renderSteps();
      return;
    }
    const seq = ++makeOpenSeq;
    step = targetStep;
    showingLog = false;
    logView.hidden = true;
    saveLocalDraft();
    renderSteps();
    disposeMake();
    makeActiveStep = targetStep;
    const stepAbort = new AbortController();
    makeAbort = stepAbort;
    let mod = null;
    try {
      mod = await probeModule('/pages/direct-make.js', stepAbort.signal);
    } catch {
      if (disposed || signal.aborted || seq !== makeOpenSeq || stepAbort.signal.aborted) return;
      makeActiveStep = null;
      notice = {tone: 'bad', title: '前两步页面没打开', detail: '请再试一次。当前任务数据没有动。'};
      renderNotice();
      return;
    }
    if (disposed || signal.aborted || seq !== makeOpenSeq || stepAbort.signal.aborted) return;
    if (!mod) {
      makeActiveStep = null;
      if (fromUser) {
        ctx.fallback?.();
        return;
      }
      // Standalone S05b before S05c lands: stay on step 3 view so unfinished jobs remain usable.
      step = 3;
      saveLocalDraft();
      paint();
      return;
    }
    outputView.hidden = true;
    stateEl.replaceChildren();
    makeView.hidden = false;
    makeView.replaceChildren();
    const mountFn = mod.mount || mod.render;
    if (typeof mountFn === 'function') {
      let res;
      try {
        res = await mountFn({
          ...ctx,
          signal: stepAbort.signal,
          root: makeView,
          step: targetStep,
          job,
          onStep: s => openMakeStep(s, {fromUser: true}),
          reload: () => refresh({latest: true}),
        });
      } catch {
        if (disposed || signal.aborted || seq !== makeOpenSeq || stepAbort.signal.aborted) return;
        makeActiveStep = null;
        if (makeAbort === stepAbort) makeAbort = null;
        makeView.hidden = true;
        makeView.replaceChildren();
        notice = {tone: 'bad', title: '前两步页面没打开', detail: '请再试一次。当前任务数据没有动。'};
        renderNotice();
        return;
      }
      if (disposed || signal.aborted || seq !== makeOpenSeq || stepAbort.signal.aborted) {
        if (typeof res === 'function') res();
        else res?.dispose?.();
        return;
      }
      makeDispose = res;
    }
    if (notice?.title === '前两步页面没打开') {
      notice = null;
      renderNotice();
    }
    emit();
  }

  function switchToOutputStep() {
    makeOpenSeq += 1;
    step = 3;
    showingLog = false;
    disposeMake();
    makeView.hidden = true;
    logView.hidden = true;
    saveLocalDraft();
    paint();
    emit();
  }

  function renderSteps() {
    const failedInitialRead = readError && !job;
    const n = job?.shots?.length || 0;
    const isPromo = job?.kind === 'promo';
    const step1Note = failedInitialRead ? '没读到' : !job ? '还没开始' : isPromo ? `${n} 镜，横屏宣传片` : `${n} 镜，竖屏口播`;
    const step2Note = failedInitialRead ? '没读到' : stepLabelForWrite(job);
    const step3Note = failedInitialRead ? '没读到' : stepLabelForOutput(job, lastEditedShotId, currentVideoDuration());
    const done1 = Boolean(job && n > 0);
    const done2 = allShotsWritten(job);
    const activeStep = failedInitialRead ? 0 : !job && initialResolved ? 1 : step;
    const items = [
      {n: 1, title: '分镜', note: step1Note, done: done1},
      {n: 2, title: '逐镜写画面', note: step2Note, done: done2},
      {n: 3, title: '成片', note: step3Note, done: false},
    ];
    const nextStepsHtml = items.map(item => {
      const cur = activeStep === item.n;
      const cls = cur ? 'dr-cur' : item.done ? 'dr-done' : 'dr-todo';
      const titleCls = cur ? 'ty-row-title' : 'ty-body';
      return `<li class="${cls}"><button type="button" data-dr-step="${item.n}"${cur ? ' aria-current="step"' : ''}>` +
        `<span class="dr-im"><span class="ty-label">${item.n}</span></span>` +
        `<span class="dr-tx"><span class="${titleCls}">${item.title}</span><span class="ty-note">${esc(item.note)}</span></span>` +
        `</button></li>`;
    }).join('');
    if (nextStepsHtml === lastStepsHtml) return;
    lastStepsHtml = nextStepsHtml;
    stepsEl.innerHTML = nextStepsHtml;
    stepsEl.querySelectorAll('[data-dr-step]').forEach(btn => {
      btn.onclick = () => {
        const target = Number(btn.dataset.drStep);
        if (target === 3) switchToOutputStep();
        else openMakeStep(target, {fromUser: true});
      };
    });
  }

  function renderNotice() {
    const blocks = [];
    if (readError && job) {
      blocks.push(`<div class="dr-alert" role="alert"><div><strong class="ty-row-title">${READ_ERROR_COPY}</strong><p class="ty-note">点重试再读一次，不会丢当前画面。</p></div><div class="dr-acts"><button type="button" class="btn sm" data-dr-retry>重试</button></div></div>`);
    }
    if (unavailable) {
      blocks.push(`<div class="dr-alert dr-alert--bad" role="alert"><div><strong class="ty-row-title">${esc(FAILURE_COPY.claude_cli_unavailable)}</strong><p class="ty-note">在终端里确认 Claude 能用，再回来点重试。</p></div><div class="dr-acts"><button type="button" class="btn sm" data-dr-settings>去设置看看</button><button type="button" class="btn sm" data-dr-retry>重试</button></div></div>`);
    }
    if (failedVoice) {
      blocks.push(`<div class="dr-alert dr-alert--bad" role="alert"><div><strong class="ty-row-title">配音没存上：${esc(safeText(failedVoice.file.name))}</strong><p class="ty-note">${esc(failedVoice.reason)}</p></div><div class="dr-acts"><button type="button" class="btn sm" data-dr-voice-retry>再传</button><button type="button" class="btn sm" data-dr-voice-dismiss>收起</button></div></div>`);
    }
    if (notice) {
      const cls = notice.tone === 'bad' ? 'dr-alert--bad' : notice.tone === 'ok' ? 'dr-alert--ok' : '';
      blocks.push(`<div class="dr-alert ${cls}" role="${notice.tone === 'bad' ? 'alert' : 'status'}"><div><strong class="ty-row-title">${esc(notice.title)}</strong>${notice.detail ? `<p class="ty-note">${esc(notice.detail)}</p>` : ''}</div>${notice.action === 'music-lib' ? '<div class="dr-acts"><button type="button" class="btn sm" data-dr-go-music>去音乐库</button></div>' : ''}</div>`);
    }
    noticeEl.innerHTML = blocks.join('');
    noticeEl.querySelectorAll('[data-dr-retry]').forEach(btn => { btn.onclick = () => { unavailable = false; refresh({latest: true}); }; });
    noticeEl.querySelector('[data-dr-settings]')?.addEventListener('click', () => ctx.go('settings', {tab: 'models'}));
    noticeEl.querySelector('[data-dr-voice-retry]')?.addEventListener('click', () => { if (failedVoice) uploadVoice(failedVoice.file); });
    noticeEl.querySelector('[data-dr-voice-dismiss]')?.addEventListener('click', () => { failedVoice = null; renderNotice(); });
    noticeEl.querySelector('[data-dr-go-music]')?.addEventListener('click', () => ctx.go('music'));
  }

  function renderSub() {
    if (!job) return;
    const shots = job.shots || [];
    const total = shots.length;
    const done = writtenCount(shots);
    const tc = job.trackChange;
    const locked = Boolean(tc);
    const isPromo = job.kind === 'promo';
    const isReady = job.output?.status === 'ready';
    const isComposing = job.output?.status === 'composing';
    const isOutputFailed = job.output?.status === 'failed';
    const failedShot = shots.find(s => s.status === 'failed');
    const failedShotNo = failedShot ? shotNum(failedShot, shots.indexOf(failedShot)) : null;
    const staleShot = staleEditedShot(job, lastEditedShotId);
    const warnings = readingWarnings(projectId, job);
    const firstWarn = warnings[0] || null;
    const estNote = hasEstimatedTiming(job) ? ' · 时间是按字数估的' : '';

    let title = '';
    let lede = '';
    let composeLabel = isReady || staleShot || isOutputFailed ? '重新合成' : '合成成片';
    let composeDisabled = locked || isComposing || !allShotsWritten(job) || busyCompose || (!isPromo && ['aligning', 'invalid'].includes(job.narration?.status));

    if (tc) {
      const idx = tc.total > 0 ? (tc.done >= tc.total ? tc.total : Math.min(tc.total, (tc.done || 0) + 1)) : 0;
      title = tc.total > 0 && tc.done >= tc.total
        ? `正在换成《${safeText(tc.title)}》，正在合成新配乐`
        : `正在换成《${safeText(tc.title)}》，第 ${idx} 镜，共 ${tc.total || 0} 镜`;
      lede = '换完以前不能点镜头卡、合成成片或换音乐';
    } else if (isComposing) {
      title = job.output?.kind === 'silent' ? '正在合成无声预览' : '正在合成成片';
      lede = isPromo ? '按配乐小节拼好每一镜，可以离开这一页' : '按画面时长逐帧拼起来，可以离开这一页';
    } else if (failedShot) {
      title = `${done} 镜写好了，第 ${failedShotNo} 镜没写成`;
      lede = failureMessage(failedShot.failureCode) || '点那一镜写意见重写，或直接重试';
    } else if (job.failureCode === 'beat_map_unavailable' && isPromo) {
      title = '配乐的节拍图读不到';
      lede = FAILURE_COPY.beat_map_unavailable;
    } else if (isOutputFailed || (job.status === 'failed' && !failedShot)) {
      title = '合成没成';
      if (job.failureCode === 'render_failed') {
        lede = '合成时画面渲染没做成，点「重新合成」再试一次';
      } else {
        lede = failureMessage(job.failureCode) || '没做成，可以再试一次';
      }
    } else if (!allShotsWritten(job)) {
      title = job.design?.status !== 'done' ? '正在定全片设计' : `正在写画面，${done} / ${total} 镜好了`;
      lede = isPromo ? '写完按配乐小节排好再合成' : '写完就能合成，现在也能先换配音';
    } else if (!isPromo && job.narration?.status === 'invalid') {
      title = '配音读不出来，换一份再传';
      lede = '原来的画面和成片都在';
    } else if (staleShot) {
      const idx = shots.indexOf(staleShot);
      title = `第 ${shotNum(staleShot, idx)} 镜改过了，成片还是旧的`;
      lede = `其余 ${Math.max(0, total - 1)} 镜没变，点「重新合成」更新成片${estNote}`;
    } else if (isReady) {
      const outKind = isPromo ? 'music' : job.output?.kind;
      const syncCopy = outKind === 'silent'
        ? '没有声音，画面长短对得上'
        : outKind === 'music'
          ? '配乐和小节对得上'
          : '声音和画面对得上';
      if (firstWarn) {
        title = `合成好了，第 ${firstWarn.num} 镜有一行字来不及读完`;
        lede = `其余 ${Math.max(0, total - 1)} 镜没问题，${syncCopy}${estNote}`;
      } else {
        title = '合成好了';
        lede = `${syncCopy}${estNote}`;
      }
    } else {
      title = `${total} 镜都写好了`;
      if (!isPromo && job.narration?.status !== 'ready') {
        lede = `还没有配音，点「合成成片」会先合成无声的看看${estNote}`;
      } else if (!isPromo) {
        lede = `配音已对上，看过没问题就能合成${estNote}`;
      } else {
        lede = '按配乐小节排好，看过没问题就能合成';
      }
    }

    const actions = [];
    if (tc && trackChangeDeskJobId) {
      actions.push('<button type="button" class="btn ty-body" data-dr-stop-track>停下</button>');
    }
    if (!tc) {
      actions.push('<button type="button" class="btn ty-body" data-dr-rescript>改分镜</button>');
    }
    if (!tc && failedShot) {
      actions.push(`<button type="button" class="btn ty-body" data-dr-open-shot="${esc(failedShot.shotId)}">打开第 ${esc(failedShotNo)} 镜</button>`);
    }
    if (isPromo) {
      if (job.failureCode === 'beat_map_unavailable') {
        actions.push('<button type="button" class="btn ty-body" data-dr-music-lib>去音乐库</button>');
      }
      actions.push(`<button type="button" class="btn ty-body" data-dr-change-music${locked || isComposing ? ' disabled' : ''}>换音乐</button>`);
    } else {
      actions.push(`<button type="button" class="btn ty-body" data-dr-voice${locked || isComposing || busyVoice ? ' disabled' : ''}>换配音</button>`);
    }
    actions.push(`<button type="button" class="btn ty-body" data-dr-compose${composeDisabled ? ' disabled' : ''}>${isComposing ? '合成中…' : composeLabel}</button>`);

    const nextHtml = `<div><h2 class="ty-secondary-page-title">${esc(title)}</h2><small class="ty-note">${esc(lede)}</small></div><div class="dr-acts">${actions.join('')}</div>`;
    if (nextHtml === lastSubHtml) return;
    lastSubHtml = nextHtml;
    subEl.innerHTML = nextHtml;
    subEl.querySelector('[data-dr-rescript]')?.addEventListener('click', () => openMakeStep(1, {fromUser: true}));
    subEl.querySelector('[data-dr-open-shot]')?.addEventListener('click', event => {
      const btn = event.currentTarget;
      selectShot(btn.dataset.drOpenShot, {openDetail: true, trigger: btn});
    });
    subEl.querySelector('[data-dr-voice]')?.addEventListener('click', () => voiceInput.click());
    subEl.querySelector('[data-dr-change-music]')?.addEventListener('click', startMusicPicker);
    subEl.querySelector('[data-dr-music-lib]')?.addEventListener('click', () => ctx.go('music'));
    subEl.querySelector('[data-dr-compose]')?.addEventListener('click', handleCompose);
    subEl.querySelector('[data-dr-stop-track]')?.addEventListener('click', handleStopTrackChange);
  }

  function updatePlayerBadge() {
    if (!job) return;
    const badge = playerEl.querySelector('[data-dr-tc]');
    if (!badge) return;
    const video = playerEl.querySelector('video');
    const duration = currentOutputDuration();
    if (video && !videoFailed) {
      const t = Number.isFinite(video.currentTime) ? video.currentTime : 0;
      const {shot, index} = shotAtTime(job, t);
      const durText = duration != null ? `共 ${mmss(duration)}` : '时长没读到';
      const nextText = `第 ${shotNum(shot, index)} 镜，${mmss(t)}，${durText}`;
      if (badge.textContent !== nextText) badge.textContent = nextText;
      const scrub = playerEl.querySelector('[data-dr-scrub]');
      if (scrub) {
        if (duration != null) {
          if (scrub.disabled) scrub.disabled = false;
          const nextMax = String(duration);
          if (scrub.max !== nextMax) scrub.max = nextMax;
          const nextVal = String(t);
          if (document.activeElement !== scrub && scrub.value !== nextVal) scrub.value = nextVal;
        } else {
          if (!scrub.disabled) scrub.disabled = true;
          if (scrub.max !== '0') scrub.max = '0';
          if (scrub.value !== '0') scrub.value = '0';
        }
      }
    } else if (videoFailed) {
      const shots = job.shots || [];
      const idx = Math.max(0, shots.findIndex(s => s.shotId === selectedShotId));
      const shot = shots[idx];
      const durText = duration != null ? `共 ${mmss(duration)}` : '时长没读到';
      const nextText = shot ? `第 ${shotNum(shot, idx)} 镜，${durText}` : durText;
      if (badge.textContent !== nextText) badge.textContent = nextText;
    } else {
      const shots = job.shots || [];
      const idx = Math.max(0, shots.findIndex(s => s.shotId === selectedShotId));
      const shot = shots[idx];
      const nextText = shot ? `第 ${shotNum(shot, idx)} 镜，${shotDurationLabel(job, shot)}` : '还没合成';
      if (badge.textContent !== nextText) badge.textContent = nextText;
    }
  }

  function syncVideoPoster() {
    const video = playerEl.querySelector('video');
    if (!video || videoFailed || video.readyState >= 2) return;
    const selShot = (job?.shots || []).find(s => s.shotId === selectedShotId) || null;
    const hasPoster = Boolean(selShot && selShot.posterRevision > 0 && brokenPosters.get(selShot.shotId) !== selShot.posterRevision);
    if (hasPoster) {
      const next = posterUrl(projectId, job, selShot);
      if (video.getAttribute('poster') !== next) video.setAttribute('poster', next);
    } else {
      video.removeAttribute('poster');
    }
  }

  function renderVideoError() {
    playerEl.dataset.playing = 'false';
    delete playerEl.dataset.controls;
    playerEl.innerHTML = `<small class="dr-tc ty-label" data-dr-tc></small>` +
      `<div class="dr-port-empty dr-port-empty--err ty-body"><div><p>成片放不出来</p><button type="button" class="btn sm" data-dr-video-retry>再读一次</button></div></div>`;
    playerEl.querySelector('[data-dr-video-retry]')?.addEventListener('click', () => {
      videoRetryNonce += 1;
      videoFailed = false;
      lastMediaDuration = null;
      currentVideoKey = '';
      renderPlayer();
      renderSteps();
      emit();
    });
    updatePlayerBadge();
  }

  function renderPlayer() {
    if (!job) return;
    const isPromo = job.kind === 'promo';
    twoEl.classList.toggle('dr-two--wide', isPromo);
    playerEl.classList.toggle('dr-port--wide', isPromo);
    const out = job.output || {};
    const ready = out.status === 'ready';
    const selShot = (job.shots || []).find(s => s.shotId === selectedShotId) || null;
    const selHasPoster = Boolean(selShot && selShot.posterRevision > 0 && brokenPosters.get(selShot.shotId) !== selShot.posterRevision);
    const key = ready ? `video:${job.jobId}:${out.revision}` : `poster:${job.jobId}:${selectedShotId}:${selShot?.posterRevision || 0}`;
    if (key === currentVideoKey) {
      updatePlayerBadge();
      return;
    }
    currentVideoKey = key;
    videoFailed = false;
    lastMediaDuration = null;
    const duration = outputDurationSec(job, null);
    if (ready) {
      const retryPart = videoRetryNonce > 0 ? `&retry=${videoRetryNonce}` : '';
      const src = `${jobUrl(projectId, job.jobId)}/output.mp4?v=${encodeURIComponent(out.revision)}${retryPart}`;
      const poster = selHasPoster ? ` poster="${esc(posterUrl(projectId, job, selShot))}"` : '';
      const scrubAttrs = duration != null
        ? `min="0" max="${duration}" step="0.1" value="0"`
        : `min="0" max="0" step="0.1" value="0" disabled`;
      playerEl.innerHTML = `<small class="dr-tc ty-label" data-dr-tc></small>` +
        `<video src="${esc(src)}"${poster} playsinline preload="metadata"></video>` +
        `<button class="dr-big" type="button" data-dr-play aria-label="播放成片">${PLAY_SVG}</button>` +
        `<div class="dr-scrub-wrap"><input class="dr-scrub" type="range" ${scrubAttrs} data-dr-scrub aria-label="拖到成片哪里"></div>`;
      const video = playerEl.querySelector('video');
      const playBtn = playerEl.querySelector('[data-dr-play]');
      const scrub = playerEl.querySelector('[data-dr-scrub]');
      playerEl.dataset.playing = 'false';
      delete playerEl.dataset.controls;
      const togglePlay = () => {
        if (video.paused) video.play().catch(() => { /* ignore autoplay denial */ });
        else video.pause();
      };
      playBtn.onclick = togglePlay;
      video.onclick = event => {
        if (event.pointerType === 'touch' || window.innerWidth <= 860) {
          playerEl.dataset.controls = playerEl.dataset.controls === 'true' ? 'false' : 'true';
        }
        togglePlay();
      };
      video.onplay = () => { playBtn.hidden = true; playerEl.dataset.playing = 'true'; };
      video.onpause = () => { playBtn.hidden = false; playerEl.dataset.playing = 'false'; };
      video.onended = () => { playBtn.hidden = false; playerEl.dataset.playing = 'false'; };
      video.ontimeupdate = updatePlayerBadge;
      video.onseeked = updatePlayerBadge;
      const applyScrub = () => {
        if (scrub.disabled || currentOutputDuration() == null) return;
        video.currentTime = Number(scrub.value);
        updatePlayerBadge();
      };
      scrub.oninput = applyScrub;
      scrub.onchange = applyScrub;
      // Initialize video and badge at selected shot so pressing play starts there.
      const initIdx = Math.max(0, (job.shots || []).findIndex(s => s.shotId === selectedShotId));
      const initStart = initIdx > 0 ? shotStartAt(job, initIdx) : 0;
      const badge = playerEl.querySelector('[data-dr-tc]');
      const initShot = job.shots?.[initIdx];
      const durText = duration != null ? `共 ${mmss(duration)}` : '时长没读到';
      badge.textContent = initShot
        ? `第 ${shotNum(initShot, initIdx)} 镜，${mmss(initStart)}，${durText}`
        : `0:00，${durText}`;
      let didInitSeek = false;
      const onMeta = () => {
        if (!video.isConnected || videoFailed) return;
        const mediaDur = currentVideoDuration();
        if (initStart > 0 && !didInitSeek) {
          const cap = outputDurationSec(job, mediaDur);
          if (cap != null) {
            didInitSeek = true;
            video.currentTime = Math.min(initStart, Math.max(0, cap - 0.1));
            scrub.value = String(video.currentTime);
          }
        }
        updatePlayerBadge();
        if (mediaDur !== lastMediaDuration) {
          lastMediaDuration = mediaDur;
          renderSteps();
          emit();
        }
      };
      video.onloadedmetadata = onMeta;
      video.ondurationchange = onMeta;
      video.onerror = () => {
        if (!video.isConnected || videoFailed) return;
        videoFailed = true;
        lastMediaDuration = null;
        renderVideoError();
        renderSteps();
        emit();
      };
      if (video.readyState >= 1) onMeta();
      return;
    }
    if (selHasPoster) {
      playerEl.innerHTML = `<small class="dr-tc ty-label" data-dr-tc></small>` +
        `<img src="${esc(posterUrl(projectId, job, selShot))}" alt="">`;
      const img = playerEl.querySelector('img');
      img.onerror = () => {
        brokenPosters.set(selShot.shotId, selShot.posterRevision);
        img.replaceWith(Object.assign(document.createElement('div'), {className: 'dr-port-empty ty-body', textContent: '这张读不出来'}));
      };
    } else if (selShot && selShot.posterRevision > 0) {
      playerEl.innerHTML = `<small class="dr-tc ty-label" data-dr-tc></small><div class="dr-port-empty ty-body">这张读不出来</div>`;
    } else {
      playerEl.innerHTML = `<small class="dr-tc ty-label" data-dr-tc></small><div class="dr-port-empty ty-body">这一镜还没有画面</div>`;
    }
    updatePlayerBadge();
  }

  function updateShotCardElement(btn, shot, index) {
    const isPromo = job.kind === 'promo';
    const isCurrent = shot.shotId === selectedShotId;
    const locked = Boolean(job.trackChange);
    btn.disabled = locked;
    btn.setAttribute('aria-current', isCurrent ? 'true' : 'false');
    btn.dataset.drShot = shot.shotId;
    const rev = shot.posterRevision || 0;
    const prevRev = lastPosterRevs.get(shot.shotId);
    let pv = btn.querySelector('.dr-pv');
    let cap = btn.querySelector('.ty-body');
    if (!pv) {
      pv = document.createElement('span');
      pv.className = 'dr-pv';
      btn.append(pv);
    }
    if (!cap) {
      cap = document.createElement('span');
      cap.className = 'ty-body';
      btn.append(cap);
    }
    const caption = shotCaption(shot, index, job.kind);
    if (cap.textContent !== caption) cap.textContent = caption;
    const durText = shotDurationLabel(job, shot);

    const needsMediaUpdate = prevRev !== rev || !pv.dataset.drInit;
    if (needsMediaUpdate) {
      lastPosterRevs.set(shot.shotId, rev);
      pv.dataset.drInit = '1';
      pv.replaceChildren();
      const tc = document.createElement('span');
      tc.className = 'dr-tc ty-label';
      tc.textContent = durText;
      if (rev > 0 && brokenPosters.get(shot.shotId) !== rev) {
        const img = document.createElement('img');
        img.alt = '';
        img.src = posterUrl(projectId, job, shot);
        img.onerror = () => {
          brokenPosters.set(shot.shotId, rev);
          img.remove();
          if (!pv.querySelector('.dr-poster-err')) {
            const err = document.createElement('span');
            err.className = 'dr-poster-err ty-label';
            err.textContent = '这张读不出来';
            pv.append(err);
          }
        };
        pv.append(img);
      } else if (rev > 0 && brokenPosters.get(shot.shotId) === rev) {
        const err = document.createElement('span');
        err.className = 'dr-poster-err ty-label';
        err.textContent = '这张读不出来';
        pv.append(err);
      } else {
        const veil = document.createElement('span');
        veil.className = `dr-poster-veil ty-label${shot.status === 'failed' ? ' dr-poster-veil--bad' : ''}`;
        veil.textContent = shot.status === 'failed' ? '没写成' : shot.status === 'interrupted' ? '中断了' : shot.status === 'writing' ? '正在写' : shot.status === 'rendering' ? '正在渲染' : '等着写';
        pv.append(veil);
      }
      pv.append(tc);
    } else {
      const tc = pv.querySelector('.dr-tc');
      if (tc && tc.textContent !== durText) tc.textContent = durText;
      const veil = pv.querySelector('.dr-poster-veil');
      if (rev === 0 && veil) {
        const label = shot.status === 'failed' ? '没写成' : shot.status === 'interrupted' ? '中断了' : shot.status === 'writing' ? '正在写' : shot.status === 'rendering' ? '正在渲染' : '等着写';
        if (veil.textContent !== label) veil.textContent = label;
        veil.classList.toggle('dr-poster-veil--bad', shot.status === 'failed');
      }
    }
    // Keep existing poster image on failed rewrite and mark it bottom-left.
    let badBadge = pv.querySelector('.dr-shot-bad');
    if (rev > 0 && shot.status === 'failed') {
      if (!badBadge) {
        badBadge = document.createElement('span');
        badBadge.className = 'dr-shot-bad ty-label';
        badBadge.textContent = '没写成';
        pv.append(badBadge);
      }
    } else if (badBadge) {
      badBadge.remove();
    }
    btn.onclick = () => {
      if (job.trackChange) return;
      selectShot(shot.shotId, {openDetail: true, trigger: btn});
    };
    btn.setAttribute('aria-label', `${caption}，${durText}${isPromo ? '，宣传片' : ''}`);
  }

  function renderShots() {
    if (!job) return;
    const shots = job.shots || [];
    miniEl.classList.toggle('dr-mini--wide', job.kind === 'promo');
    const existing = new Map([...miniEl.querySelectorAll('[data-dr-shot]')].map(el => [el.dataset.drShot, el]));
    const keepIds = new Set(shots.map(s => s.shotId));
    for (const [id, el] of existing) {
      if (!keepIds.has(id)) { el.remove(); lastPosterRevs.delete(id); }
    }
    shots.forEach((shot, index) => {
      let btn = existing.get(shot.shotId);
      if (!btn) {
        btn = document.createElement('button');
        btn.type = 'button';
        btn.dataset.drShot = shot.shotId;
      }
      updateShotCardElement(btn, shot, index);
      if (miniEl.children[index] !== btn) miniEl.insertBefore(btn, miniEl.children[index] || null);
    });
    centerSelectedShotOnMobile();
  }

  function centerSelectedShotOnMobile({force = false} = {}) {
    if (window.innerWidth > 860 || !selectedShotId) return;
    if (!force && lastCenteredShotId === selectedShotId) return;
    const target = [...miniEl.querySelectorAll('[data-dr-shot]')].find(el => el.dataset.drShot === selectedShotId);
    if (!target || miniEl.scrollWidth <= miniEl.clientWidth) return;
    const maxScroll = Math.max(0, miniEl.scrollWidth - miniEl.clientWidth);
    const desired = target.offsetLeft - miniEl.offsetLeft - (miniEl.clientWidth - target.offsetWidth) / 2;
    miniEl.scrollLeft = Math.max(0, Math.min(maxScroll, desired));
    lastCenteredShotId = selectedShotId;
  }

  function renderNotes() {
    if (!job) return;
    const isPromo = job.kind === 'promo';
    const out = job.output || {};
    const checks = out.checks || {};
    const warnings = readingWarnings(projectId, job);
    const firstWarn = warnings[0] || null;
    const rows = [];

    if (firstWarn) {
      rows.push(`<li class="dr-warnish">` +
        `<div><b class="ty-row-title">第 ${esc(firstWarn.num)} 镜：来不及读完</b><small class="ty-note">${esc(firstWarn.detail)}</small></div>` +
        `<div class="dr-acts">` +
        `<button type="button" class="btn ty-note sm pri" data-dr-shorten${busyShort || job.trackChange ? ' disabled' : ''}>让 AI 改短</button>` +
        `<button type="button" class="btn ty-note sm" data-dr-dismiss-warn>没关系</button>` +
        `</div></li>`);
    }

    let checkDesc = '';
    let checkTag = ['待合成', ''];
    if (out.status === 'ready') {
      if (isPromo) {
        checkDesc = '能从头放到尾，每一镜都切在小节线上，配乐不爆音，没有黑帧';
        const barsOk = checks.barsAligned ? checks.barsAligned.aligned === checks.barsAligned.total : null;
        const peakOk = Number.isFinite(checks.peakDb) ? checks.peakDb <= 0 : null;
        const allOk = checks.playable === 'pass' && barsOk === true && peakOk === true && checks.blackFrames === 'pass';
        const anyFail = checks.playable === 'fail' || barsOk === false || peakOk === false || checks.blackFrames === 'fail';
        checkTag = allOk ? ['都通过', 'ok'] : anyFail ? ['有没过', 'bad'] : ['有提醒', 'warn'];
      } else {
        const silent = out.kind === 'silent';
        checkDesc = silent
          ? '能从头放到尾，没有声音，画面长短对得上，时长一致，没有黑帧'
          : '能从头放到尾，声音画面对得上，时长和配音一致，没有黑帧';
        const avOk = silent ? true : Number.isFinite(checks.avOffsetSeconds) ? Math.abs(checks.avOffsetSeconds) <= 0.1 : null;
        const allOk = checks.playable === 'pass' && avOk === true && checks.blackFrames === 'pass';
        const anyFail = checks.playable === 'fail' || avOk === false || checks.blackFrames === 'fail';
        checkTag = allOk ? ['都通过', 'ok'] : anyFail ? ['有没过', 'bad'] : ['有提醒', 'warn'];
      }
    } else if (out.status === 'composing') {
      checkDesc = '合成完会自动查 4 项';
      checkTag = ['检查中', 'warn'];
    } else {
      checkDesc = isPromo
        ? '合成后会查：能不能放完、小节线、音量峰值、黑帧'
        : '合成后会查：能不能放完、声音画面、时长、黑帧';
    }
    const checkTitle = out.status === 'ready' ? '合成后查过 4 项' : '合成后会查 4 项';
    rows.push(`<li><div><b class="ty-row-title">${checkTitle}</b><small class="ty-note">${esc(checkDesc)}</small></div><span class="dr-tag ty-label ${checkTag[1]}">${checkTag[0]}</span></li>`);

    rows.push(`<li><div><b class="ty-row-title">全片设计</b><small class="ty-note">${esc(designSummaryText(job.design))}</small></div>` +
      (job.design?.palette ? `<span class="dr-sws" aria-hidden="true">${swatches(job.design, false)}</span>` : '') +
      `<button type="button" class="btn ty-note sm" data-dr-swap-style${job.trackChange ? ' disabled' : ''}>换风格</button></li>`);

    const logText = revisionSummary
      ? (revisionSummary.total > 0
        ? `这条改过 ${revisionSummary.total} 次${revisionSummary.adoptedKnown && revisionSummary.adopted > 0 ? `，其中 ${revisionSummary.adopted} 条变成了固定规则` : ''}`
        : '还没有改过画面，改过的都会记在这里')
      : '改过的问题和规则草稿都在这里';
    rows.push(`<li><div><b class="ty-row-title">改过的都记着</b><small class="ty-note">${esc(logText)}</small></div><button type="button" class="btn ty-note sm" data-dr-open-log>看记录</button></li>`);

    const nextNotesHtml = `<ul class="dr-lines">${rows.join('')}</ul>`;
    if (nextNotesHtml === lastNotesHtml) return;
    lastNotesHtml = nextNotesHtml;
    notesEl.innerHTML = nextNotesHtml;
    applySwatches(notesEl);
    notesEl.querySelector('[data-dr-shorten]')?.addEventListener('click', () => handleShorten(firstWarn));
    notesEl.querySelector('[data-dr-dismiss-warn]')?.addEventListener('click', () => {
      markDismissed(firstWarn.key);
      renderSub();
      renderNotes();
    });
    notesEl.querySelector('[data-dr-swap-style]')?.addEventListener('click', () => openMakeStep(1, {fromUser: true}));
    notesEl.querySelector('[data-dr-open-log]')?.addEventListener('click', openRevisionLog);
  }

  function updateOpenDetail() {
    if (!activeSheet || !detailContainer || !job) return;
    const shot = (job.shots || []).find(s => s.shotId === selectedShotId);
    if (!shot) return;
    renderShotDetail(detailContainer, {
      job,
      shot,
      projectId,
      moment,
      api: directApi,
      loadPromo: loadPromoData,
      pickerHost: activeSheet,
      onRewrite: changedId => {
        if (changedId) lastEditedShotId = changedId;
        refresh({latest: false});
      },
    });
  }

  function selectShot(shotId, {openDetail = false, trigger = null} = {}) {
    moment = null;
    selectedShotId = shotId;
    saveLocalDraft();
    renderShots();
    if (job?.output?.status !== 'ready') renderPlayer();
    else {
      syncVideoPoster();
      const idx = (job.shots || []).findIndex(s => s.shotId === shotId);
      if (idx >= 0) {
        const video = outputView.querySelector('video');
        const shot = job.shots[idx];
        const start = shotStartAt(job, idx);
        const offset = video?.currentTime - start;
        if (openDetail && !videoFailed && video?.paused && video.readyState >= 1 &&
            offset > 0.3 && offset < shotDurationSec(job, shot) && shotAtTime(job, video.currentTime).index === idx &&
            Date.parse(shot.renderedAt) <= Date.parse(job.output.composedAt)) {
          moment = {sec: Number(offset.toFixed(1)), version: shot.currentVersion};
        } else {
          seekPlayer(start);
        }
      }
    }
    if (openDetail) {
      if (activeSheet) {
        updateOpenDetail();
        return;
      }
      const host = document.createElement('div');
      detailContainer = host;
      const idx = (job.shots || []).findIndex(s => s.shotId === shotId);
      const shot = job.shots?.[idx];
      const dialog = sheet({
        title: '改这一镜',
        body: host,
        trigger,
        onClose: () => {
          activeSheet = null;
          detailContainer = null;
        },
      });
      dialog.classList.add('dr-detail-sheet');
      activeSheet = dialog;
      updateOpenDetail();
    }
    emit();
  }

  async function handleShorten(item) {
    if (!item || busyShort || !job) return;
    busyShort = true;
    renderNotes();
    try {
      const res = await sendPost(
        `${jobUrl(projectId, job.jobId)}/shots/${encodeURIComponent(item.shot.shotId)}/revise`,
        {lines: [{text: item.instruction, own: true}]},
      );
      if (disposed || signal.aborted) return;
      lastEditedShotId = item.shot.shotId;
      if (res.job) job = res.job;
      notice = {tone: 'ok', title: `正在按建议改短第 ${item.num} 镜`, detail: '改好以后这一镜会更新，其他镜不动。'};
      paint();
      schedulePoll();
    } catch (error) {
      if (disposed || signal.aborted || error?.code === 'cancelled') return;
      notice = {tone: 'bad', title: '没发起改短', detail: errorCopy(error)};
      renderNotice();
    } finally {
      busyShort = false;
      if (!disposed) renderNotes();
    }
  }

  async function handleCompose() {
    if (!job || busyCompose || job.trackChange) return;
    busyCompose = true;
    renderSub();
    try {
      const res = await sendPost(`${jobUrl(projectId, job.jobId)}/compose`, {});
      if (disposed || signal.aborted) return;
      if (res.job) job = res.job;
      notice = null;
      paint();
      schedulePoll();
    } catch (error) {
      if (disposed || signal.aborted || error?.code === 'cancelled') return;
      notice = {tone: 'bad', title: '没开始合成', detail: errorCopy(error)};
      renderNotice();
    } finally {
      busyCompose = false;
      if (!disposed) renderSub();
    }
  }

  async function uploadVoice(file) {
    if (!job || !file || busyVoice) return;
    busyVoice = true;
    renderSub();
    const stillWriting = !allShotsWritten(job);
    try {
      const res = await sendPost(`${jobUrl(projectId, job.jobId)}/narration`, file, {binary: true, skipApproval: true});
      if (disposed || signal.aborted) return;
      failedVoice = null;
      if (res.job) job = res.job;
      notice = {
        tone: 'ok',
        title: stillWriting ? '配音收到了，写完画面自己对上' : '配音收到了，正在按配音重排时长',
        detail: safeText(file.name),
      };
      paint();
      schedulePoll();
    } catch (error) {
      if (disposed || signal.aborted) return;
      failedVoice = {file, reason: errorCopy(error, FAILURE_COPY.narration_invalid)};
      notice = null;
      renderNotice();
    } finally {
      busyVoice = false;
      voiceInput.value = '';
      if (!disposed) renderSub();
    }
  }

  voiceInput.onchange = () => {
    const file = voiceInput.files?.[0];
    if (file) uploadVoice(file);
  };

  function startMusicPicker() {
    if (!job || job.kind !== 'promo' || job.trackChange) return;
    try {
      chooseTrack({
        returnTo: {screen: 'direct', projectId, jobId: job.jobId},
        projectTitle: project?.title,
        trackId: job.promo?.trackId ?? null,
        revision: ctx.revision ?? null,
        draft: {step: 3, selectedShotId, startBar: job.promo?.startBar ?? 1},
      });
    } catch (error) {
      notice = {tone: 'bad', title: '没打开音乐库', detail: errorCopy(error)};
      renderNotice();
    }
  }

  async function applyReturnedMusicChoice() {
    if (ctx.draft?.musicPickerOrigin === 'make') return;
    const token = ctx.draft?.musicPickerResult?.token || ctx.draft?.musicPickerToken;
    if (!token || isMusicHandled(token) || !job) return;
    const result = readMusicPickerResult(token);
    if (!result) return;
    markMusicHandled(token);
    if (ctx.draft) {
      delete ctx.draft.musicPickerResult;
      delete ctx.draft.musicPickerToken;
    }
    if (result.cancelled || !result.trackId) {
      // Cancelled: leave the job file untouched and keep focus on the same shot.
      return;
    }
    try {
      const res = await ctx.run('direct.music', {
        projectId,
        jobId: job.jobId,
        trackId: result.trackId,
        ...(Number.isInteger(result.startBar) && result.startBar >= 1 ? {startBar: result.startBar} : {}),
        expectedUpdatedAt: job.updatedAt,
      });
      if (disposed || signal.aborted) return;
      const payload = res?.data || {};
      if (payload.receipt?.jobId) {
        trackChangeDeskJobId = payload.receipt.jobId;
        saveLocalDraft();
        notice = {tone: 'ok', title: '已确认换歌，正在重写需要改动的镜头'};
      } else if (payload.job) {
        job = payload.job;
        notice = {tone: 'ok', title: '配乐已换好'};
      }
      paint();
      schedulePoll();
    } catch (error) {
      if (disposed || signal.aborted || error?.state === 'cancelled' || error?.code === 'cancelled') return;
      notice = {
        tone: 'bad',
        title: '没换成这首歌，原来的歌和成片还在',
        detail: errorCopy(error),
        action: error?.code === 'beat_map_unavailable' ? 'music-lib' : null,
      };
      renderNotice();
    }
  }

  async function handleStopTrackChange() {
    if (!trackChangeDeskJobId) return;
    try {
      await ctx.stopJob?.(trackChangeDeskJobId);
      if (disposed || signal.aborted) return;
      trackChangeDeskJobId = null;
      saveLocalDraft();
      notice = {tone: 'ok', title: '已停下换歌，保留原来那首'};
      await refresh({latest: false});
    } catch (error) {
      if (disposed || signal.aborted) return;
      notice = {tone: 'bad', title: '没停下来', detail: errorCopy(error)};
      renderNotice();
    }
  }

  function openRevisionLog() {
    showingLog = true;
    outputView.hidden = true;
    makeView.hidden = true;
    stateEl.replaceChildren();
    logView.hidden = false;
    renderRevisionLog(logView, {
      api: directApi,
      onBack: () => {
        showingLog = false;
        logView.hidden = true;
        loadRevisionSummary();
        paint();
      },
    });
  }

  async function resolveFinishedTrackChange(finishedDeskJobId) {
    if (!finishedDeskJobId || resolvingTrackChange) return;
    resolvingTrackChange = true;
    try {
      const res = await ctx.showJob?.(finishedDeskJobId);
      if (disposed || signal.aborted || res?.ok === false) return;
      const dj = res?.data?.job || res?.data;
      let resolved = false;
      if (dj?.status === 'failed' || dj?.error) {
        notice = {
          tone: 'bad',
          title: '没换成这首歌，原来的歌和成片还在',
          detail: errorCopy({code: dj.failureCode || dj.error?.code, told: dj.error?.message}),
          action: (dj.failureCode || dj.error?.code) === 'beat_map_unavailable' ? 'music-lib' : null,
        };
        resolved = true;
      } else if (dj?.status === 'stopped') {
        notice = {tone: 'ok', title: '已停下换歌，保留原来那首'};
        resolved = true;
      } else if (dj?.status === 'succeeded' || dj?.status === 'completed' || dj?.status === 'done') {
        notice = {tone: 'ok', title: '配乐已换好'};
        resolved = true;
      }
      if (resolved) {
        if (trackChangeDeskJobId === finishedDeskJobId) {
          trackChangeDeskJobId = null;
          saveLocalDraft();
        }
        renderNotice();
      }
    } catch { /* keep trackChangeDeskJobId so the next job read retries */ } finally {
      resolvingTrackChange = false;
    }
  }

  async function loadRevisionSummary() {
    try {
      const log = await directApi('/api/direct/revision-log');
      if (disposed || signal.aborted || !Array.isArray(log?.categories)) return;
      let total = 0;
      let adopted = 0;
      let adoptedKnown = true;
      for (const cat of log.categories) {
        const sources = Array.isArray(cat?.sources) ? cat.sources : [];
        const mine = sources.filter(src => src && src.projectId === projectId && (!job?.jobId || src.jobId === job.jobId));
        total += mine.length;
        for (const prop of (cat?.proposals || [])) {
          if (prop?.status !== 'adopted') continue;
          if (Array.isArray(prop.sources) && prop.sources.length) {
            if (prop.sources.every(s => s && s.projectId === projectId && (!job?.jobId || s.jobId === job.jobId))) {
              adopted += 1;
            }
          } else if (sources.length > 0 && mine.length === sources.length) {
            adopted += 1;
          } else if (sources.length > 0 && mine.length > 0) {
            adoptedKnown = false;
          }
        }
      }
      revisionSummary = {total, adopted, adoptedKnown};
      if (!showingLog && job) renderNotes();
    } catch { /* non-blocking summary */ }
  }

  function paint() {
    if (disposed || signal.aborted || showingLog) return;
    renderSteps();
    renderNotice();
    if (!initialResolved) {
      outputView.hidden = true;
      makeView.hidden = true;
      stateEl.innerHTML = stateBlock('loading', {screen: 'direct'});
      return;
    }
    if (readError && !job) {
      outputView.hidden = true;
      makeView.hidden = true;
      const st = readErrorState === 'denied' || readErrorState === 'offline' ? readErrorState : 'error';
      stateEl.innerHTML = stateBlock(st, {screen: 'direct'});
      const retry = stateEl.querySelector('[data-state-action]');
      if (retry) retry.onclick = () => (st === 'denied' ? ctx.go('settings') : refresh({latest: true}));
      return;
    }
    if (!job) {
      outputView.hidden = true;
      makeView.hidden = true;
      stateEl.innerHTML = stateBlock('empty', {screen: 'direct', title: '还没有分镜', label: '写分镜'});
      const btn = stateEl.querySelector('[data-state-action]');
      if (btn) btn.onclick = () => openMakeStep(1, {fromUser: true});
      return;
    }
    stateEl.replaceChildren();
    if (step !== 3) return;
    makeView.hidden = true;
    outputView.hidden = false;
    if (!selectedShotId || !(job.shots || []).some(s => s.shotId === selectedShotId)) {
      selectedShotId = job.shots?.[0]?.shotId || null;
    }
    renderSub();
    renderPlayer();
    renderShots();
    renderNotes();
    updateOpenDetail();
  }

  function schedulePoll() {
    clearTimeout(pollTimer);
    if (disposed || signal.aborted) return;
    const delay = (needsFastPoll(job) || Boolean(trackChangeDeskJobId)) ? POLL_FAST_MS : POLL_IDLE_MS;
    pollTimer = setTimeout(() => refresh({latest: !job}), delay);
  }

  async function refresh({latest = false} = {}) {
    clearTimeout(pollTimer);
    if (disposed || signal.aborted) return;
    try {
      const result = await directApi(jobUrl(projectId, latest || !job ? 'latest' : job.jobId));
      if (disposed || signal.aborted) return;
      if (!Object.hasOwn(result, 'job') || (result.job !== null && (!Array.isArray(result.job.shots) || !result.job.output || !result.job.design))) {
        throw Object.assign(new Error('invalid job'), {state: 'error'});
      }
      const hadJob = Boolean(job);
      job = result.job;
      initialResolved = true;
      readError = false;
      readErrorState = 'error';
      unavailable = job?.failureCode === 'claude_cli_unavailable';
      if (job && !job?.trackChange && trackChangeDeskJobId) {
        // Resolve after trackChange finishes, on return, or on retry after a failed status lookup.
        resolveFinishedTrackChange(trackChangeDeskJobId);
      }
      if (!hadJob && job && !makeDispose) {
        const draftStep = Number(ctx.draft?.step);
        if (ctx.draft?.musicPickerOrigin === 'make') {
          step = draftStep === 2 ? 2 : 1;
        } else if (ctx.draft?.musicPickerResult || ctx.draft?.musicPickerToken) {
          step = 3;
        } else if (draftStep === 1 || draftStep === 2 || draftStep === 3) {
          step = draftStep;
        } else {
          step = allShotsWritten(job) ? 3 : 2;
        }
      }
      paint();
      emit();
      schedulePoll();
    } catch (error) {
      if (disposed || signal.aborted) return;
      initialResolved = true;
      readError = true;
      readErrorState = error?.state === 'denied' || error?.state === 'offline' ? error.state : 'error';
      paint();
      emit();
      schedulePoll();
    }
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    clearTimeout(pollTimer);
    clearTimeout(audioTimer);
    saveLocalDraft();
    disposeMake();
    activeSheet?.close();
    const video = outputView.querySelector('video');
    if (video) video.pause();
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== css);
    listeners.clear();
  }

  const onResize = () => {
    const isMobile = window.innerWidth <= 860;
    const enteredMobile = !lastMobileLayout && isMobile;
    lastMobileLayout = isMobile;
    if (enteredMobile) centerSelectedShotOnMobile({force: true});
  };
  window.addEventListener('resize', onResize, {signal});

  signal.addEventListener('abort', dispose, {once: true});

  paint();
  await refresh({latest: true});
  if (!disposed && !signal.aborted) {
    loadRevisionSummary();
    await applyReturnedMusicChoice();
    if (ctx.draft?.musicPickerOrigin === 'make') {
      const target = Number(ctx.draft?.step) === 2 ? 2 : 1;
      if (makeOpenSeq === 0) await openMakeStep(target, {fromUser: false});
    } else if (job && (step === 1 || step === 2)) {
      if (makeOpenSeq === 0) await openMakeStep(step, {fromUser: false});
    }
  }
  return {state: readError && !job ? readErrorState : !job ? 'empty' : 'ready', data: getSnapshot(), dispose};
}

import {glyphs, sec} from '/review-common.js';
import {formatTime, openDialog, run as rawRun, sheet, stateBlock} from '/ui/desk.js';
import {bindWorkframe, workDock, workHead, workSteps} from '/ui/workframe.js';

const STATUS_LABELS = {
  selected: '精选',
  usable: '可用',
  unused: '不用',
  rejected: '画质不行',
};

const TAB_ORDER = ['selected', 'usable', 'unused', 'rejected'];
const EDIT_STATUSES = ['selected', 'usable', 'unused'];
const PHASES = [
  ['local', '切镜头、体检'],
  ['model', 'AI 看图'],
  ['hooks', '挑开场候选'],
];
const PHOTO_MS = 2500;
const POLL_MS = 2000;
const FLAT_CAP = 24;
const MEASURED_CAP = 36;

// Keep per-project save chains across mount/unmount so leaving the page never loses an edit.
const saveChains = new Map();

const STYLES = `
.sh-page{display:block;width:100%;max-width:100%;min-width:0;color:var(--ink);font-family:var(--f-ui);overflow-wrap:anywhere}
.sh-page [hidden]{display:none!important}
.sh-page :is(h1,h2,h3,p,figure,figcaption){margin:0}
.sh-sub{display:flex;align-items:flex-end;justify-content:space-between;gap:12px 16px;margin:0 0 20px}
.sh-sub>div:first-child{min-width:0;flex:1 1 auto}
.sh-sub h2{color:var(--ink)}
.sh-sub-note{display:block;margin-top:4px;color:var(--ink-3);font-family:var(--f-tx)}
.sh-sub-acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px;flex:0 0 auto}
.sh-sub-acts .btn{min-height:38px;padding:7px 14px}
.sh-fresh{display:flex;align-items:center;justify-content:space-between;gap:12px;margin:0 0 14px;padding:10px 14px;border-radius:var(--r-md);background:var(--ac-bg);border:1px solid var(--ac-2);color:var(--ink)}
.sh-fresh b{font-variant-numeric:tabular-nums;white-space:nowrap}
.sh-fresh .btn{flex:none;white-space:nowrap}
.sh-banner{display:flex;align-items:center;justify-content:space-between;gap:12px 16px;margin:0 0 16px;padding:14px 16px;border-radius:var(--r-lg);background:var(--panel);border:1px solid var(--rule);box-shadow:var(--shadow-card)}
.sh-banner.sh-warn{background:var(--warn-bg);border-color:var(--warn-line);color:var(--ink)}
.sh-banner.sh-warn strong{color:var(--warn)}
.sh-banner.sh-ready{background:var(--ac-bg);border-color:var(--ac-2);color:var(--ink)}
.sh-banner-copy{min-width:0;flex:1 1 auto}
.sh-banner-copy strong{display:block}
.sh-banner-copy p{margin-top:3px;color:var(--ink-2);font-family:var(--f-tx)}
.sh-banner-acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px;flex:0 0 auto}
.sh-banner-acts .btn{white-space:nowrap}
.sh-stage-card{padding:28px 24px;border-radius:var(--r-lg);background:var(--panel);border:1px solid var(--rule);box-shadow:var(--shadow-card);text-align:center}
.sh-stage-card h2{color:var(--ink)}
.sh-stage-card p{max-width:460px;margin:8px auto 0;color:var(--ink-3);font-family:var(--f-tx)}
.sh-stage-card .sh-stage-acts{display:flex;flex-wrap:wrap;justify-content:center;gap:10px;margin-top:18px}
.sh-drop{display:grid;justify-items:center;gap:10px;max-width:440px;margin:18px auto 0;padding:22px 16px;border:1px dashed var(--ac);border-radius:var(--r-lg);background:var(--ac-bg)}
.sh-drop.sh-over{border-style:solid;background:var(--panel-2)}
.sh-drop .sh-err{color:var(--warn)}
.sh-empty-steps{list-style:none;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;max-width:760px;margin:22px auto 18px;padding:0}
.sh-empty-steps li{display:grid;justify-items:center;gap:6px;padding:12px;border-radius:var(--r-md);background:var(--panel-2);border:1px solid var(--rule)}
.sh-empty-ico{width:40px;height:40px;display:grid;place-items:center;border-radius:50%;background:var(--ac-bg);color:var(--ac);border:1px solid var(--ac-2)}
.sh-empty-ico .sh-ic{width:18px;height:18px}
.sh-empty-steps small{color:var(--ink-3);font-family:var(--f-tx)}
.sh-facts{list-style:none;display:flex;flex-wrap:wrap;justify-content:center;gap:8px;margin:0;padding:0}
.sh-facts li{display:inline-flex;align-items:center;gap:6px;padding:5px 11px;border-radius:var(--r-md);background:var(--ac-bg);border:1px solid var(--ac-2);color:var(--ac-soft)}
.sh-facts .sh-ic{width:14px;height:14px;flex:none}
.sh-num-tiles{display:flex;flex-wrap:wrap;justify-content:center;gap:10px;margin:0 0 16px}
.sh-num-tile{min-width:112px;padding:12px 16px;border-radius:var(--r-md);background:var(--panel-2);border:1px solid var(--rule);text-align:center}
.sh-num-tile b{display:inline;color:var(--ink);font-family:var(--f-mo);font-variant-numeric:tabular-nums}
.sh-num-tile span{margin-left:4px;color:var(--ink-3)}
.sh-num-tile small{display:block;margin-top:4px;color:var(--ink-3)}
.sh-two{display:grid;grid-template-columns:minmax(0,1fr) 332px;gap:20px;align-items:start}
.sh-player{position:relative;border-radius:16px;overflow:hidden;background:linear-gradient(180deg,transparent 30%,var(--media-bg) 60%);color:var(--on-ac)}
.sh-pic{position:relative;aspect-ratio:21/10;overflow:hidden;display:grid;place-items:center}
.sh-pic.sh-is-playing,.sh-pic:not(:has(img,video)){background:var(--media-bg)}
.sh-pic img,.sh-pic video{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;object-position:center;display:block}
.sh-pic.sh-is-playing img,.sh-pic.sh-is-playing video{object-fit:contain;background:var(--media-bg)}
.sh-badge-wrap{position:absolute;left:14px;top:14px;z-index:2;display:flex;flex-wrap:wrap;align-items:center;gap:6px;max-width:calc(100% - 28px)}
.sh-tc{display:inline-flex;align-items:center;gap:4px;padding:3px 7px;border-radius:var(--r-sm);background:color-mix(in srgb,var(--media-bg) 66%,transparent);color:var(--on-ac);white-space:nowrap;font-variant-numeric:tabular-nums}
.sh-tc-warn{background:var(--warn-bg);color:var(--warn);border:1px solid var(--warn-line)}
.sh-back-btn{border:1px solid var(--rule-2);background:var(--panel);color:var(--ink);min-height:30px;padding:3px 10px;border-radius:var(--r-sm);white-space:nowrap;cursor:pointer;font-family:inherit}
.sh-big-play{position:absolute;inset:0;margin:auto;z-index:2;display:grid;place-items:center;width:60px;height:60px;border:0;border-radius:50%;background:color-mix(in srgb,var(--on-ac) 94%,transparent);color:var(--media-bg);cursor:pointer;transition:transform .15s}
.sh-big-play .sh-ic{width:24px;height:24px;fill:currentColor;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;margin-left:4px}
.sh-ic{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.sh-big-play.sh-is-playing{opacity:0;pointer-events:none}
.sh-pctl{position:absolute;right:14px;bottom:14px;z-index:2;display:flex;gap:6px}
.sh-pctl button{min-height:32px;padding:5px 11px;border-radius:var(--r-md);border:1px solid color-mix(in srgb,var(--on-ac) 30%,transparent);background:color-mix(in srgb,var(--media-bg) 66%,transparent);color:var(--on-ac);white-space:nowrap;cursor:pointer;font-family:inherit}
.sh-pctl button:disabled{opacity:.45;cursor:not-allowed}
.sh-scrub{display:flex;gap:2px;padding:10px 12px 12px;background:var(--media-bg)}
.sh-scrub button{position:relative;flex:var(--sh-w,1) 1 0;min-width:4px;height:22px;padding:0;border:0;border-radius:3px;background:color-mix(in srgb,var(--media-ink) 22%,transparent);overflow:hidden;cursor:pointer}
.sh-scrub button i{display:block;height:100%;width:0%;border-radius:inherit;background:var(--hi)}
.sh-scrub button.sh-on{background:var(--hi)}
.sh-scrub button.sh-on.sh-playing{background:color-mix(in srgb,var(--hi) 30%,transparent);box-shadow:inset 0 0 0 1px var(--hi)}
.sh-scrub button.sh-done i{width:100%}
.sh-info{display:flex;flex-direction:column;gap:0;padding:18px 20px 12px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-card);min-width:0}
.sh-info h3{color:var(--ink)}
.sh-meta{display:block;margin-top:3px;color:var(--ink-3);font-family:var(--f-tx)}
.sh-page p.sh-why{margin:10px 0 0;color:var(--ink);font-family:var(--f-tx)}
.sh-tags{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}
.sh-tag{display:inline-flex;align-items:center;padding:2px 8px;border-radius:var(--r-pill);background:var(--raise);color:var(--ink-2);border:1px solid var(--rule);white-space:nowrap}
.sh-tag.sh-tag-warn{background:var(--warn-bg);color:var(--warn);border-color:var(--warn-line)}
.sh-tag-btn{cursor:pointer;font-family:inherit;background:var(--ac-bg);border-color:var(--ac-2);color:var(--ac-soft)}
.sh-pick-wrap{margin:14px 0 16px}
.sh-pick{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:2px;padding:3px;border-radius:12px;background:var(--raise)}
.sh-pick button{min-height:44px;padding:6px 8px;border:0;border-radius:9px;background:none;color:var(--ink-3);cursor:pointer;font-family:inherit;white-space:nowrap;display:inline-flex;align-items:center;justify-content:center;gap:0}
.sh-pick button[aria-pressed=true]{background:var(--panel);color:var(--ink);box-shadow:var(--shadow-btn)}
.sh-pick button:disabled{opacity:.5;cursor:not-allowed}
.sh-pick kbd{margin-left:6px;padding:0 5px;border-radius:4px;border:1px solid var(--rule-2);background:var(--panel);color:var(--ink-3);font-family:var(--f-ui);line-height:calc(var(--ty-label-lh) - 2px)}
.sh-save-err{margin-top:8px;padding:8px 10px;border-radius:var(--r-md);background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--warn)}
.sh-save-note{margin-top:8px;color:var(--ink-3)}
.sh-metrics{display:grid;gap:10px;width:100%;padding:0;border:0;background:none;color:inherit;font-family:inherit;text-align:left;cursor:pointer;border-radius:var(--r-sm)}
.sh-metrics:focus-visible{outline:none;box-shadow:var(--ring-ac)}
.sh-metric{display:grid;grid-template-columns:52px minmax(0,1fr) 32px;align-items:center;gap:10px}
.sh-metric>small:first-child{color:var(--ink-3);white-space:nowrap}
.sh-metric>small:last-child{color:var(--ink-3);text-align:left;white-space:nowrap}
.sh-bar{display:block;height:4px;border-radius:2px;background:var(--rule-2);overflow:hidden}
.sh-bar i{display:block;height:100%;width:var(--sh-v,0%);background:var(--ac)}
.sh-bar.sh-bar-warn i{background:var(--warn)}
.sh-more-list{display:grid;gap:6px;margin-top:10px;padding-top:8px;border-top:1px solid var(--rule);color:var(--ink-2)}
.sh-more-row{display:flex;justify-content:space-between;gap:10px;color:var(--ink-2)}
.sh-more-row strong{font-family:var(--f-mo);font-variant-numeric:tabular-nums;color:var(--ink)}
.sh-jump{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:12px;padding-top:8px;border-top:1px solid var(--rule);color:var(--ink-3);min-height:41px}
.sh-jump+.sh-jump{margin-top:6px;padding-top:8px}
.sh-jump-btn{border:1px solid transparent;background:none;color:var(--ac-soft);padding:5px 11px;margin-right:-8px;min-height:32px;border-radius:var(--r-md);cursor:pointer;font-family:inherit;white-space:nowrap}
.sh-jump-note{color:var(--ink-3);white-space:nowrap}
.sh-star-err{margin-top:4px;color:var(--warn)}
.sh-progress-box{padding:18px 20px;border-radius:var(--r-lg);background:var(--panel);border:1px solid var(--rule);box-shadow:var(--shadow-card);margin:0 0 18px}
.sh-phases{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px}
.sh-phase{display:grid;gap:6px;min-width:0}
.sh-phase-head{display:flex;align-items:baseline;justify-content:space-between;gap:8px}
.sh-phase-head b{color:var(--ink)}
.sh-phase-head span{color:var(--ink-3);font-family:var(--f-mo);font-variant-numeric:tabular-nums;white-space:nowrap}
.sh-phase-bar{height:6px;border-radius:var(--r-pill);background:var(--raise);overflow:hidden}
.sh-phase-bar i{display:block;height:100%;width:var(--sh-p,0%);background:var(--ac);border-radius:var(--r-pill);transition:width .25s ease}
.sh-grid-sec{margin-top:32px}
.sh-grid-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px 12px;margin:0 0 14px}
.sh-grid-head .sh-pills button{margin-top:4px}
.sh-pills{display:flex;gap:6px;overflow-x:auto;scrollbar-width:none;padding:1px}
.sh-pills::-webkit-scrollbar{display:none}
.sh-pills button{flex:0 0 auto;min-height:32px;padding:6px 12px;border:0;box-shadow:inset 0 0 0 1px var(--rule);border-radius:var(--r-pill);background:var(--panel);color:var(--ink-3);cursor:pointer;font-family:inherit;white-space:nowrap}
.sh-pills button i{font-style:normal;margin-left:5px;font-variant-numeric:tabular-nums}
.sh-pills button[aria-pressed=true]{background:var(--ac-bg);box-shadow:var(--inset-ac);color:var(--ac-soft)}
.sh-group-head{display:flex;align-items:baseline;justify-content:space-between;gap:10px;margin:0 0 10px}
.sh-group-head h3{color:var(--ink)}
.sh-group-head span{color:var(--ink-3);font-variant-numeric:tabular-nums;white-space:nowrap}
.sh-grid{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:14px 10px}
.sh-card{display:flex;flex-direction:column;min-width:0;padding:0;border:0;background:none;text-align:left;cursor:pointer;font-family:inherit;color:var(--ink)}
.sh-cv{position:relative;display:block;width:100%;aspect-ratio:16/10;border-radius:9px;overflow:hidden;background:var(--raise)}
.sh-cv::after{content:"";position:absolute;inset:0;z-index:1;border-radius:inherit;box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--ink) 8%,transparent);pointer-events:none}
.sh-cv img,.sh-cv video{width:100%;height:100%;object-fit:cover;display:block}
.sh-cv video{position:absolute;inset:0;z-index:1}
.sh-strip{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1px;width:100%;height:100%}
.sh-strip img{width:100%;height:100%;object-fit:cover;display:block}
.sh-card-tc{position:absolute;right:5px;bottom:5px;z-index:2;padding:3px 7px;border-radius:var(--r-sm);background:color-mix(in srgb,var(--media-bg) 66%,transparent);color:var(--on-ac);white-space:nowrap;font-variant-numeric:tabular-nums}
.sh-card-name{margin-top:5px;color:var(--ink);display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;overflow:hidden;word-break:break-all}
.sh-card-why{margin-top:2px;color:var(--ink-3);display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;overflow:hidden;font-family:var(--f-tx)}
.sh-card[aria-current=true] .sh-cv{outline:3px solid var(--ac);outline-offset:1px}
.sh-card[aria-current=true] .sh-card-name{color:var(--ac-soft)}
.sh-card[aria-selected=true] .sh-cv{outline:3px solid var(--ac-2);outline-offset:1px}
.sh-more-btn{margin-top:10px}
.sh-confirm-body{display:grid;gap:14px;color:var(--ink)}
.sh-confirm-body p{color:var(--ink-2);font-family:var(--f-tx)}
.sh-confirm-acts{display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap}
@media (min-width:1696px){
  .sh-grid{grid-template-columns:repeat(9,minmax(0,1fr))}
}
@media (hover:hover){
  .sh-big-play:hover{transform:scale(1.05)}
  .sh-pctl button:not(:disabled):hover{border-color:var(--media-ink)}
  .sh-jump-btn:hover{text-decoration:underline;text-underline-offset:3px}
  .sh-metrics:hover .sh-metric>small:first-child{color:var(--ink)}
  .sh-tag-btn:hover{border-color:var(--ac);text-decoration:underline;text-underline-offset:3px}
  .sh-pills button:hover{box-shadow:inset 0 0 0 1px var(--ac-2);color:var(--ink)}
  .sh-card:hover .sh-cv{box-shadow:var(--shadow-hover)}
  .sh-scrub button:hover{background:color-mix(in srgb,var(--media-ink) 38%,transparent)}
}
@media (max-width:1180px){
  .sh-two{grid-template-columns:minmax(0,1fr)}
}
@media (max-width:860px){
  .sh-sub{flex-wrap:wrap;align-items:flex-start;margin-bottom:16px}
  .sh-banner{flex-direction:column;align-items:stretch}
  .sh-empty-steps,.sh-phases{grid-template-columns:minmax(0,1fr)}
  .sh-grid-sec{margin-top:28px}
  .sh-grid{grid-template-columns:repeat(3,minmax(0,1fr));gap:12px 8px}
  .sh-pick-wrap{order:-1;margin:0 0 14px}
  .sh-metrics{margin-top:14px}
  .sh-pick button{min-height:48px}
  .sh-pick kbd{display:none}
  .sh-pctl{right:8px;bottom:8px}
  /* Small buttons keep the drawn height; the invisible edge around them takes the finger. */
  .sh-pctl button,.sh-sub-acts .btn,.sh-pills button,.sh-jump-btn{position:relative}
  .sh-sub-acts .btn::after,.sh-pills button::after{content:"";position:absolute;inset:-4px 0}
  .sh-pctl button::after,.sh-jump-btn::after{content:"";position:absolute;inset:-5px 0}
  .sh-scrub button{overflow:visible}
  .sh-scrub button::after{content:"";position:absolute;inset:-10px 0}
  .sh-pctl button,.sh-pills button,.sh-jump-btn{min-height:32px}
  .sh-sub-acts .btn{min-height:38px}
  .sh-banner-acts .btn,.sh-fresh .btn,.sh-more-btn{min-height:40px}
  .sh-pills{margin:-4px -16px;padding:5px 16px}
  .sh-tag-btn{min-height:40px;padding:6px 12px}
  .sh-back-btn{min-height:36px}
}
@media (prefers-reduced-motion:reduce){
  .sh-big-play,.sh-phase-bar i{transition:none}
}
`;

const PLAY_SVG = '<svg class="sh-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>';
const PAUSE_SVG = '<svg class="sh-ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/></svg>';
const shotsGlyph = k => `<svg class="sh-ic" viewBox="0 0 24 24" aria-hidden="true">${glyphs[k] || ''}</svg>`;

const esc = value => String(value ?? '').replace(/[&<>"']/g, ch =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));

const safeUrl = value => (typeof value === 'string' && /^\/(?![\\/])/.test(value) ? value : '');

function mmss(totalSec) {
  const t = Math.max(0, Math.round(Number(totalSec) || 0));
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`;
}

function capturedText(ts) {
  const num = Number(ts);
  if (!Number.isFinite(num) || num <= 0) return '';
  const date = new Date(num * 1000);
  if (Number.isNaN(date.valueOf())) return '';
  const m = date.getMonth() + 1;
  const d = date.getDate();
  const hh = String(date.getHours()).padStart(2, '0');
  const mm = String(date.getMinutes()).padStart(2, '0');
  return `${m} 月 ${d} 日 ${hh}:${mm} 拍的`;
}

function shotFrame(shot) {
  const frames = Array.isArray(shot?.frames) ? shot.frames.filter(Boolean) : [];
  if (!frames.length) return '';
  return safeUrl(frames[Math.floor(frames.length / 2)]);
}

function shotDur(shot) {
  return shot?.kind === 'photo' ? 2.5 : Number(shot?.duration || shot?.duration_sec || 0);
}

function clamp(n, lo, hi) {
  return Math.max(lo, Math.min(hi, n));
}

function qualityBars(shot, median) {
  const m = shot?.metrics || {};
  const isPhoto = shot?.kind === 'photo';
  const blur = m.blur_variance;
  let sharpPct = 0;
  let sharpWord = '—';
  let sharpWarn = false;
  let sharpTitle = '没测出清晰度';
  if (typeof blur === 'number' && Number.isFinite(blur)) {
    const ref = typeof median === 'number' && median > 0 ? median : Math.max(blur, 100);
    const ratio = blur / ref;
    sharpPct = clamp(Math.round(ratio * 70), 12, 100);
    if (ratio >= 0.85) {
      sharpWord = '好';
    } else if (ratio >= 0.55) {
      sharpWord = '一般';
    } else {
      sharpWord = '偏糊';
      sharpWarn = true;
    }
    sharpTitle = `清晰度 ${Math.round(blur)}（这件作品中间值 ${typeof median === 'number' ? Math.round(median) : '—'}）`;
  }

  const over = Number(m.overexposed_fraction);
  const under = Number(m.underexposed_fraction);
  let expPct = 82;
  let expWord = '好';
  let expWarn = false;
  let expTitle = '没测出曝光';
  if (Number.isFinite(over) || Number.isFinite(under)) {
    const hi = Math.max(Number.isFinite(over) ? over : 0, Number.isFinite(under) ? under : 0);
    expPct = clamp(Math.round((1 - hi) * 100), 15, 100);
    if (hi > 0.25) {
      expWord = (over || 0) >= (under || 0) ? '偏亮' : '偏暗';
      expWarn = true;
    } else if (hi > 0.14) {
      expWord = '一般';
    }
    expTitle = `偏亮占比 ${Math.round((Number.isFinite(over) ? over : 0) * 100)}%，偏暗占比 ${Math.round((Number.isFinite(under) ? under : 0) * 100)}%`;
  }

  const shake = m.shake_high_frequency;
  let stabPct = 0;
  let stabWord = isPhoto ? '—' : '量不准';
  let stabWarn = false;
  let stabTitle = isPhoto ? '照片不用测抖动' : '没测出抖动';
  if (typeof shake === 'number' && Number.isFinite(shake)) {
    if (shake > 0.015) {
      stabWord = '偏抖';
      stabPct = 34;
      stabWarn = true;
    } else if (shake > 0.008) {
      stabWord = '一般';
      stabPct = 64;
    } else {
      stabWord = '稳';
      stabPct = 90;
    }
    stabTitle = `抖动 ${shake.toFixed(4)}`;
  }

  return [
    {label: '清晰', pct: sharpPct, word: sharpWord, warn: sharpWarn, title: sharpTitle},
    {label: '曝光', pct: expPct, word: expWord, warn: expWarn, title: expTitle},
    {label: '稳不稳', pct: stabPct, word: stabWord, warn: stabWarn, title: stabTitle},
  ];
}

const shotName = shot => (typeof shot?.name === 'string' && shot.name.trim()) ? shot.name.trim() : '镜头';
const shotTitle = shot => (typeof shot?.title === 'string' && shot.title.trim()) ? shot.title.trim() : shotName(shot);

function buildTitleCounts(shots) {
  const counts = new Map();
  for (const s of shots) {
    const t = shotTitle(s);
    counts.set(t, (counts.get(t) || 0) + 1);
  }
  return counts;
}

function gridLabelFor(shot, titleCounts) {
  const t = shotTitle(shot);
  return (titleCounts.get(t) || 0) > 1 ? shotName(shot) : t;
}

function readPlayParam(ctx) {
  if (typeof ctx?.play === 'string' && ctx.play) return ctx.play;
  const hashVal = new URLSearchParams(location.hash.slice(1)).get('play');
  if (hashVal) return hashVal;
  return new URLSearchParams(location.search).get('play') || '';
}

function clearPlayParam() {
  let nextSearch = location.search;
  if (nextSearch) {
    const sp = new URLSearchParams(nextSearch);
    if (sp.has('play')) {
      sp.delete('play');
      const qs = sp.toString();
      nextSearch = qs ? `?${qs}` : '';
    }
  }
  let nextHash = location.hash;
  if (nextHash) {
    const hp = new URLSearchParams(nextHash.slice(1));
    if (hp.has('play')) {
      hp.delete('play');
      const hs = hp.toString();
      nextHash = hs ? `#${hs}` : '';
    }
  }
  if (nextSearch !== location.search || nextHash !== location.hash) {
    history.replaceState(null, '', `${location.pathname}${nextSearch}${nextHash}`);
  }
}

function shotTags(shot, byId) {
  const tags = [];
  if (shot.duplicate_of) {
    const target = byId.get(shot.duplicate_of);
    tags.push({
      text: target ? `和 ${shotName(target)} 重复` : '重复备选',
      warn: false,
      targetId: target ? target.id : '',
    });
  }
  if (shot.visual_flags?.has_occlusion) tags.push({text: '有遮挡', warn: true, targetId: ''});
  if (shot.missing) tags.push({text: '原片找不到', warn: true, targetId: ''});
  return tags;
}

function dropPath(transfer) {
  const path = transfer?.files?.[0]?.path;
  if (path) return path;
  const uriList = transfer?.getData?.('text/uri-list') || '';
  const url = uriList.split(/\r?\n/).find(line => line.startsWith('file:///'));
  if (url) {
    try { return decodeURIComponent(new URL(url).pathname); }
    catch { return undefined; }
  }
  return undefined;
}

function enqueueProjectSave(projectId, task) {
  const prev = saveChains.get(projectId) || Promise.resolve();
  const next = prev.catch(() => {}).then(task);
  const tracked = next.finally(() => {
    if (saveChains.get(projectId) === tracked) saveChains.delete(projectId);
  });
  saveChains.set(projectId, tracked);
  return tracked;
}

function recomputeCounts(review) {
  const counts = {selected: 0, usable: 0, unused: 0, rejected: 0};
  let duration = 0;
  const selected = [];
  for (const row of review.shots || []) {
    if (row.status && Object.hasOwn(counts, row.status)) counts[row.status] += 1;
    if (row.status === 'selected') {
      selected.push(row.id);
      duration += shotDur(row);
    }
  }
  review.counts = counts;
  review.selected = selected;
  review.duration = duration;
}

function errorMessage(err, fallback) {
  if (err?.state === 'offline') return err.message;
  if (typeof err?.told === 'string' && err.told.trim()) return err.told.trim();
  if (err?.code === 'selection_changed') return '镜头决定有变化，已为你重新读取。';
  if (err?.code === 'review_incomplete') return '看图做完之前不能确认。已看完的部分可以先播一遍。';
  if (err?.code === 'job_running') return '正在挑镜头，等这一轮做完或先停下。';
  if (err?.code === 'usage_unreadable') return '没读到作品用了哪些素材，先没动。';
  if (err?.code === 'no_material') return '还没放素材进来。';
  if (err?.code === 'not_ready') return '请先切完镜头再看图。';
  if (err?.code === 'shot_invalid') return '这个镜头不能修改结论。';
  if (err?.state === 'timeout') return '等了太久，没存上，请再试一次。';
  return fallback || err?.message || '这次没办成，请再试一次。';
}

function showConfirmDialog(ctx, {title, body, confirmLabel = '确定', cancelLabel = '先不', trigger}) {
  return new Promise(resolve => {
    let settled = false;
    const content = document.createElement('div');
    content.className = 'sh-confirm-body';
    content.innerHTML = `<p class="ty-body">${esc(body)}</p>` +
      `<div class="sh-confirm-acts">` +
      `<button type="button" class="btn ty-body" data-sh-no>${esc(cancelLabel)}</button>` +
      `<button type="button" class="btn btn--pri ty-body" data-sh-yes>${esc(confirmLabel)}</button>` +
      `</div>`;
    const dialog = sheet({
      title,
      body: content,
      trigger,
      onClose: () => {
        if (!settled) {
          settled = true;
          resolve(false);
        }
      },
    });
    const release = () => {
      if (dialog.open) dialog.close();
    };
    ctx.onDispose?.(release);
    content.querySelector('[data-sh-no]').onclick = () => {
      if (settled) return;
      settled = true;
      dialog.close();
      resolve(false);
    };
    content.querySelector('[data-sh-yes]').onclick = () => {
      if (settled) return;
      settled = true;
      dialog.close();
      resolve(true);
    };
  });
}

function ensureSheet() {
  const css = new CSSStyleSheet();
  css.replaceSync(STYLES);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, css];
  return () => {
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(item => item !== css);
  };
}

function parseMediaCountsFromDesk(desk) {
  const note = String(desk?.steps?.[0]?.note || '');
  const vm = note.match(/(\d+)\s*段视频/);
  const pm = note.match(/(\d+)\s*张照片/);
  return {
    videos: vm ? Number(vm[1]) : 0,
    photos: pm ? Number(pm[1]) : 0,
  };
}

function pendingSummary(review) {
  const pending = (review?.shots || []).filter(s => !s.status);
  const scenes = [...new Set(pending.map(s => s.scene_name).filter(Boolean))];
  return {count: pending.length, scenes};
}

export async function mount(ctx) {
  const {root, projectId, signal} = ctx;
  const disposeSheet = ensureSheet();
  ctx.onDispose(disposeSheet);

  const canStar = (ctx.catalog || []).some(spec => spec?.op === 'assets.add');
  const starringShots = new Set();
  const starErrors = new Map();

  const page = document.createElement('div');
  page.className = 'sh-page';
  root.replaceChildren(page);

  let disposed = false;
  let payload = null;
  let lastSuccess = '';
  let loadError = null;
  let loadTimer = null;
  let pollTimer = null;
  let photoTimer = null;
  let photoStart = 0;

  let activeDeskJobId = '';
  let activeJobProgress = null;
  let unbindWork = null;

  let focusId = null;
  let dupReturnId = '';
  let selIndex = 0;
  let playing = false;
  let muted = false;
  let autoPlayAll = readPlayParam(ctx) === 'all';
  let autoMuteFallback = false;
  let tab = 'selected';
  let scene = 'all';
  let expandedGroups = new Set();
  let detailOpen = false;

  let actionError = '';
  let saveError = '';
  let saveNotice = '';
  let pendingSaves = 0;
  let confirmedSnapshot = null;
  let serverVersion = 0;
  let pickBusy = false;
  let actionBusy = false;
  let renderedStage = '';
  let renderedGridKey = '';
  let renderedShotIds = [];

  const getShots = () => Array.isArray(payload?.review?.shots) ? payload.review.shots : [];
  const getSelected = () => getShots().filter(s => s.status === 'selected');
  const getCurrentShot = () => {
    const all = getShots();
    if (focusId) {
      const found = all.find(s => s.id === focusId);
      if (found) return found;
      focusId = null;
    }
    const sel = getSelected();
    if (!sel.length) return all[0] || null;
    selIndex = clamp(selIndex, 0, sel.length - 1);
    return sel[selIndex] || null;
  };
  const getProjectRevision = () => payload?.desk?.revision ?? ctx.revision;

  const isRunningStage = stage => stage === 'cutting' || stage === 'looking';

  function clearPhotoTimer() {
    if (photoTimer) {
      clearInterval(photoTimer);
      photoTimer = null;
    }
  }

  function clearPoll() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function clearUnbind() {
    if (unbindWork) {
      unbindWork();
      unbindWork = null;
    }
  }

  function ensureDefaultTab() {
    const counts = payload?.review?.counts || {};
    if (counts[tab] > 0) return;
    const first = TAB_ORDER.find(k => (counts[k] || 0) > 0);
    if (first) tab = first;
  }

  function syncSnapshot() {
    if (!payload?.review) return;
    confirmedSnapshot = new Map(getShots().map(s => [s.id, s.status]));
    serverVersion = typeof payload.review.version === 'number' ? payload.review.version : 0;
  }

  function applyProgress(jobData) {
    if (!jobData) return;
    const p = jobData.progress || jobData.stepReceipt?.progress || {};
    activeJobProgress = {
      phase: p.phase || payload?.job?.phase || (payload?.stage === 'cutting' ? 'local' : 'model'),
      completed: Number.isFinite(Number(p.completed ?? p.done)) ? Number(p.completed ?? p.done) : (payload?.job?.completed || 0),
      total: Number.isFinite(Number(p.total)) ? Number(p.total) : (payload?.job?.total || 0),
    };
  }

  function patchProgressDOM() {
    const box = page.querySelector('[data-sh-progress]');
    if (!box) return;
    const job = activeJobProgress || payload?.job || {};
    const phase = job.phase || (payload?.stage === 'cutting' ? 'local' : 'model');
    const at = Math.max(0, PHASES.findIndex(([k]) => k === phase));
    const completed = Number(job.completed || 0);
    const total = Number(job.total || 0);
    PHASES.forEach(([key], idx) => {
      const node = box.querySelector(`[data-sh-phase="${key}"]`);
      if (!node) return;
      const span = node.querySelector('[data-sh-count]');
      const bar = node.querySelector('.sh-phase-bar i');
      const pct = idx < at ? 100 : idx === at && total > 0 ? clamp(Math.round(completed / total * 100), 0, 100) : 0;
      if (span) span.textContent = idx === at && total > 0 ? `${completed} / ${total}` : (idx < at ? '完成' : '');
      if (bar) {
        bar.dataset.shP = String(pct);
        bar.style.setProperty('--sh-p', `${pct}%`);
        bar.style.width = `${pct}%`;
      }
    });
    const subTitle = page.querySelector('[data-sh-sub-title]');
    if (subTitle) {
      subTitle.textContent = payload?.stage === 'cutting' ? '正在切镜头' : '正在看图';
    }
    const measuredCount = page.querySelector('[data-sh-measured-count]');
    if (measuredCount) {
      measuredCount.textContent = String(getShots().length);
    }
  }

  function cardHtml(shot, {showReason = false, isCurrent = false, isFocused = false, displayName = ''} = {}) {
    const frames = (Array.isArray(shot.frames) ? shot.frames : []).map(safeUrl).filter(Boolean);
    const thumb = frames.length >= 3 && showReason
      ? `<span class="sh-strip">${frames.slice(0, 3).map(f => `<img src="${esc(f)}" alt="" loading="lazy">`).join('')}</span>`
      : (shotFrame(shot) ? `<img src="${esc(shotFrame(shot))}" alt="" loading="lazy">` : '');
    const durLabel = shot.kind === 'photo' ? '照片' : `${sec(shotDur(shot))} 秒`;
    const whyText = showReason ? (shot.model_reason || (shot.rejection_reasons || []).join('、') || '') : '';
    const hoverAttr = shot.kind === 'video' && safeUrl(shot.preview) ? ` data-sh-hover="${esc(shot.id)}"` : '';
    const label = displayName || shotTitle(shot);
    return `<button type="button" class="sh-card" data-sh-card="${esc(shot.id)}"` +
      ` aria-current="${isCurrent ? 'true' : 'false'}"` +
      ` aria-selected="${isFocused ? 'true' : 'false'}">` +
      `<span class="sh-cv"${hoverAttr}>${thumb}<span class="sh-card-tc ty-label">${esc(durLabel)}</span></span>` +
      `<span class="sh-card-name ty-body">${esc(label)}</span>` +
      (whyText ? `<span class="sh-card-why ty-note">${esc(whyText)}</span>` : '') +
      `</button>`;
  }

  function patchMeasuredGridDOM() {
    const grid = page.querySelector('[data-sh-measured-grid]');
    if (!grid) return;
    const shots = getShots();
    const titleCounts = buildTitleCounts(shots);
    const limit = expandedGroups.has('__measured') ? shots.length : MEASURED_CAP;
    const visible = shots.slice(0, limit);
    const existingIds = new Set(renderedShotIds);
    // Append only new cards so existing thumbnails never flash during polling.
    for (const shot of visible) {
      if (existingIds.has(shot.id)) continue;
      grid.insertAdjacentHTML('beforeend', cardHtml(shot, {
        showReason: false,
        displayName: gridLabelFor(shot, titleCounts),
      }));
      renderedShotIds.push(shot.id);
    }
    const moreHost = page.querySelector('[data-sh-measured-more]');
    if (moreHost) {
      if (shots.length > limit) {
        const rem = shots.length - limit;
        moreHost.innerHTML = `<button type="button" class="btn ty-body sh-more-btn" data-sh-more="__measured">再看 ${rem} 个</button>`;
        const btn = moreHost.querySelector('button');
        if (btn) btn.onclick = () => { expandedGroups.add('__measured'); patchMeasuredGridDOM(); };
      } else {
        moreHost.replaceChildren();
      }
    }
    bindCardHovers(grid);
    grid.querySelectorAll('[data-sh-card]').forEach(btn => {
      btn.onclick = () => {
        const id = btn.dataset.shCard;
        const shot = getShots().find(s => s.id === id);
        if (!shot) return;
        focusId = id;
        playing = false;
        renderFull();
      };
    });
  }

  function renderDockHtml() {
    const stage = payload?.stage;
    const review = payload?.review || {};
    const selCount = Number(review?.counts?.selected ?? getSelected().length);
    const durText = mmss(review?.duration || 0);
    if (stage === 'unconnected' || stage === 'no_material' || stage === 'not_started') {
      return '';
    }
    if (isRunningStage(stage)) {
      const label = stage === 'cutting' ? '正在切镜头' : '正在看图';
      return workDock({
        designId: 'shots-bar',
        title: `${label}，已切出 ${getShots().length} 段`,
        note: '做完会自己换成结果，先停下也不会丢已切好的',
        notePhone: '先停下不会丢已切好的',
        secondary: [{action: 'stopJob', label: '停下', disabled: actionBusy}],
        primary: null,
      });
    }
    if (stage === 'ready_to_look') {
      const segs = Number(payload?.plan?.segments ?? getShots().length);
      return workDock({
        designId: 'shots-bar',
        title: `切出 ${segs} 段，还没让 AI 看`,
        note: '先确认要看几张、问几次，再让 AI 开始看',
        notePhone: '点一下先确认张数',
        secondary: [{action: 'restart', label: '重新挑选', disabled: actionBusy}],
        primary: {action: 'startLook', label: '让 AI 开始看', disabled: actionBusy},
      });
    }
    if (stage === 'paused') {
      const {count: pendingCount} = pendingSummary(review);
      return workDock({
        designId: 'shots-bar',
        title: `${selCount} 个精选，${durText}`,
        note: '看图做完之前不能确认。已看完的部分可以先播一遍。',
        notePhone: '点小图换镜头',
        secondary: getSelected().length ? [{action: 'playAll', label: '从头播一遍'}] : [],
        primary: {
          action: 'confirm',
          label: '确认精选，去配乐',
          disabled: true,
          reason: pendingCount > 0 ? `还差 ${pendingCount} 个镜头没看完` : '看图做完之前不能确认',
        },
      });
    }
    return workDock({
      designId: 'shots-bar',
      title: `${selCount} 个精选，${durText}`,
      note: '左右键换镜头，1、2、3 改结论',
      notePhone: '点小图换镜头',
      secondary: getSelected().length ? [{action: 'playAll', label: '从头播一遍'}] : [],
      primary: {
        action: 'confirm',
        label: stage === 'confirmed' ? '去配乐' : '确认精选，去配乐',
        disabled: actionBusy || (!review.confirmed && selCount === 0),
        reason: !review.confirmed && selCount === 0 ? '先选出至少一个精选镜头' : '',
      },
    });
  }

  function renderSubHtml() {
    const stage = payload?.stage;
    const review = payload?.review || {};
    const selCount = Number(review?.counts?.selected ?? getSelected().length);
    const durText = mmss(review?.duration || 0);
    const fresh = payload?.source?.fresh;
    const freshHtml = Number.isInteger(fresh) && fresh > 0 && ['review', 'confirmed', 'paused', 'ready_to_look'].includes(stage)
      ? `<div class="sh-fresh" role="status"><span>又放进来 <b>${fresh}</b> 个，还没切</span><button type="button" class="btn ty-body" data-sh-fresh${actionBusy ? ' disabled' : ''}>切进来</button></div>`
      : '';

    let title = '';
    let note = '';
    let right = '';
    if (isRunningStage(stage)) {
      title = stage === 'cutting' ? '正在切镜头' : '正在看图';
      note = '切好的先列在下面，可以先去做别的，做完会自己换成结果。';
    } else if (stage === 'ready_to_look') {
      const p = payload?.plan || {};
      const segs = Number(p.segments ?? getShots().length);
      title = `切出 ${segs} 段，还没让 AI 看`;
      note = `切出 ${segs} 段。要看 ${Number(p.frames || 0)} 张图，问 ${Number(p.calls || 0)} 次，用你的 ${esc(p.via || '模型')} 额度，不另外扣钱`;
      right = `<button type="button" class="btn ty-body" data-sh-restart${actionBusy ? ' disabled' : ''}>重新挑选</button>`;
    } else if (stage === 'paused') {
      title = `已经挑出 ${selCount} 个镜头`;
      note = '看图做完之前不能确认。已看完的部分可以先播一遍。';
      right = '';
    } else if (stage === 'confirmed') {
      title = `已确认 ${selCount} 个精选，一共 ${durText}`;
      note = '再改结论需要重新确认';
      right = `<button type="button" class="btn ty-body" data-sh-restart${actionBusy ? ' disabled' : ''}>重新挑选</button>`;
    } else {
      title = `过目 ${selCount} 个精选，一共 ${durText}`;
      note = '不合适的就改，改了以你为准';
      right = `<button type="button" class="btn ty-body" data-sh-restart${actionBusy ? ' disabled' : ''}>重新挑选</button>`;
    }
    return `<div class="sh-sub" data-design-id="shots-sub">` +
      `<div><h2 class="ty-secondary-page-title" data-sh-sub-title>${esc(title)}</h2>` +
      `<small class="sh-sub-note ty-note">${note}</small></div>` +
      (right ? `<div class="sh-sub-acts">${right}</div>` : '') +
      `</div>${freshHtml}`;
  }

  function renderBannersHtml() {
    const parts = [];
    if (actionError) {
      parts.push(`<div class="sh-banner sh-warn" role="alert"><div class="sh-banner-copy"><strong class="ty-body">没办成</strong><p class="ty-note">${esc(actionError)}</p></div></div>`);
    }
    if (payload?.stage === 'paused') {
      const {count, scenes} = pendingSummary(payload?.review);
      const pendingSheets = Number(payload?.plan?.pendingSheets || 0);
      const rawReason = typeof payload?.reason?.message === 'string' ? payload.reason.message.trim() : '';
      const isGenericReason = !rawReason || rawReason === '停在一半，做完的页已留着';
      const tail = count > 0
        ? `还有 ${count} 个镜头没看${scenes.length ? `（${scenes.join('、')}）` : ''}，接着看不会重做`
        : (pendingSheets > 0 ? `还有 ${pendingSheets} 页没看，接着看不会重做` : '');
      const baseMsg = `上次停在一半，看完的都留着。${tail}`;
      const msg = isGenericReason
        ? baseMsg
        : `${rawReason}${/[。！？.!?]$/.test(rawReason) ? ' ' : '。'}${baseMsg}`;
      parts.push(`<div class="sh-banner sh-warn" role="alert">` +
        `<div class="sh-banner-copy"><strong class="ty-row-title">挑镜头停在一半</strong>` +
        `<p class="ty-note">${esc(msg)}</p></div>` +
        `<div class="sh-banner-acts">` +
        `<button type="button" class="btn ty-body" data-sh-restart${actionBusy ? ' disabled' : ''}>重新挑选</button>` +
        `<button type="button" class="btn pri ty-body" data-sh-resume${actionBusy ? ' disabled' : ''}>接着看</button>` +
        `</div></div>`);
    }
    return parts.join('');
  }

  function renderProgressHtml() {
    const job = activeJobProgress || payload?.job || {};
    const phase = job.phase || (payload?.stage === 'cutting' ? 'local' : 'model');
    const at = Math.max(0, PHASES.findIndex(([k]) => k === phase));
    const completed = Number(job.completed || 0);
    const total = Number(job.total || 0);
    const items = PHASES.map(([key, label], idx) => {
      const pct = idx < at ? 100 : idx === at && total > 0 ? clamp(Math.round(completed / total * 100), 0, 100) : 0;
      const count = idx === at && total > 0 ? `${completed} / ${total}` : (idx < at ? '完成' : '');
      return `<div class="sh-phase" data-sh-phase="${key}">` +
        `<div class="sh-phase-head"><b class="ty-body">${label}</b><span class="ty-label" data-sh-count>${esc(count)}</span></div>` +
        `<div class="sh-phase-bar"><i data-sh-p="${pct}"></i></div></div>`;
    }).join('');
    return `<section class="sh-progress-box" data-sh-progress aria-label="挑镜头进度"><div class="sh-phases">${items}</div></section>`;
  }

  function renderPlayerHtml() {
    const sel = getSelected();
    const shot = getCurrentShot();
    if (!shot) return '';
    const inSel = sel.findIndex(s => s.id === shot.id);
    const isAlt = inSel < 0 || Boolean(focusId && focusId === shot.id && inSel < 0);
    const badgeText = isAlt
      ? `${STATUS_LABELS[shot.status] || '未定'} · 不在精选里`
      : `第 ${inSel + 1} 个，共 ${sel.length} 个，${shot.kind === 'photo' ? '照片' : `${sec(shotDur(shot))} 秒`}`;
    const poster = shotFrame(shot);
    const preview = safeUrl(shot.preview);
    const mediaHtml = shot.kind === 'video' && preview
      ? `<video class="sh-video" data-sh-video src="${esc(preview)}"${poster ? ` poster="${esc(poster)}"` : ''} playsinline${muted ? ' muted' : ''}${isAlt ? ' loop' : ''}></video>`
      : (poster ? `<img src="${esc(poster)}" alt="${esc(shot.name || '镜头')}">` : '<span class="ty-note">没有预览图</span>');
    const backBtn = isAlt && sel.length
      ? `<button type="button" class="sh-back-btn ty-label" data-sh-back-reel>回到精选</button>`
      : '';
    const missingBadge = shot.missing
      ? `<span class="sh-tc sh-tc-warn ty-label">原片暂时没找到</span>`
      : '';
    const scrubHtml = sel.length
      ? `<div class="sh-scrub" aria-label="按时长分段">${sel.map((s, i) => {
          const isCur = !isAlt && i === inSel;
          const isDone = !isAlt && i < inSel;
          return `<button type="button" class="${isCur ? `sh-on${playing ? ' sh-playing' : ''}` : isDone ? 'sh-done' : ''}" data-sh-scrub="${i}" data-sh-w="${Math.max(0.5, shotDur(s))}" aria-label="第 ${i + 1} 个镜头"><i data-sh-fill="${isDone ? 100 : 0}"></i></button>`;
        }).join('')}</div>`
      : '';
    const canPrev = !isAlt && inSel > 0;
    const canNext = !isAlt && inSel >= 0 && inSel < sel.length - 1;
    return `<div class="sh-player" data-design-id="shots-player">` +
      `<div class="sh-pic${playing ? ' sh-is-playing' : ''}">${mediaHtml}` +
      `<div class="sh-badge-wrap"><small class="sh-tc ty-label" data-sh-pos>${esc(badgeText)}</small>${missingBadge}${backBtn}</div>` +
      `<button type="button" class="sh-big-play${playing ? ' sh-is-playing' : ''}" data-sh-toggle aria-label="${playing ? '暂停' : '播放'}">${playing ? PAUSE_SVG : PLAY_SVG}</button>` +
      `<div class="sh-pctl">` +
      `<button type="button" class="ty-note" data-sh-prev${canPrev ? '' : ' disabled'}>上一个</button>` +
      `<button type="button" class="ty-note" data-sh-next${canNext ? '' : ' disabled'}>下一个</button>` +
      `<button type="button" class="ty-note" data-sh-mute>${muted ? '声音关' : '声音开'}</button>` +
      `</div></div>${scrubHtml}</div>`;
  }

  function renderInfoHtml() {
    const shot = getCurrentShot();
    if (!shot) return '';
    const review = payload?.review || {};
    const byId = new Map(getShots().map(s => [s.id, s]));
    const hookIds = new Set((review.hook_candidates || []).map(h => h.id));
    const cap = capturedText(shot.captured);
    const meta = [shot.scene_name, cap].filter(Boolean).join('，');
    const modelReason = typeof shot.model_reason === 'string' ? shot.model_reason.trim() : '';
    const visual = typeof shot.visual === 'string' && shot.visual.trim() ? shot.visual.trim() : '';
    const rejectReason = Array.isArray(shot.rejection_reasons) ? shot.rejection_reasons.filter(Boolean).join('、') : '';
    let reason = modelReason || visual || rejectReason;
    if (hookIds.has(shot.id) && !reason.includes('开场')) {
      if (reason) {
        const hasEnd = /[。！.]$/.test(reason);
        reason = `${reason.replace(/[。！.]+$/, '')}，适合当开场${hasEnd ? '。' : ''}`;
      } else {
        reason = '适合当开场';
      }
    }
    const tags = shotTags(shot, byId);
    const backDup = dupReturnId && dupReturnId !== shot.id ? byId.get(dupReturnId) : null;
    const tagNodes = tags.map(tag => tag.targetId
      ? `<button type="button" class="sh-tag sh-tag-btn ty-label" data-sh-dup="${esc(tag.targetId)}">${esc(tag.text)}</button>`
      : `<span class="sh-tag ty-label${tag.warn ? ' sh-tag-warn' : ''}">${esc(tag.text)}</span>`
    );
    if (backDup) {
      tagNodes.push(`<button type="button" class="sh-tag sh-tag-btn ty-label" data-sh-dup-back="${esc(backDup.id)}">回到 ${esc(shotName(backDup))}</button>`);
    }
    const tagsHtml = tagNodes.length ? `<div class="sh-tags">${tagNodes.join('')}</div>` : '';
    const pickHtml = shot.status === 'rejected'
      ? ''
      : `<div class="sh-pick-wrap"><div class="sh-pick" role="group" aria-label="这个镜头怎么处理">` +
        EDIT_STATUSES.map((k, idx) =>
          `<button type="button" class="ty-body" data-sh-decision="${k}" aria-pressed="${shot.status === k ? 'true' : 'false'}">${STATUS_LABELS[k]}<kbd class="ty-label">${idx + 1}</kbd></button>`
        ).join('') +
        `</div>` +
        (saveError ? `<p class="sh-save-err ty-note" role="alert">${esc(saveError)}</p>` : '') +
        (!saveError && saveNotice ? `<p class="sh-save-note ty-note" role="status">${esc(saveNotice)}</p>` : '') +
        `</div>`;
    const bars = qualityBars(shot, review.median);
    const metricsHtml = `<button type="button" class="sh-metrics" data-sh-detail-toggle aria-expanded="${detailOpen ? 'true' : 'false'}" aria-controls="sh-detail-panel" title="看打分细节">` +
      bars.map(b =>
        `<span class="sh-metric"><small class="ty-note">${b.label}</small>` +
        `<span class="sh-bar${b.warn ? ' sh-bar-warn' : ''}"><i data-sh-v="${b.pct}"></i></span>` +
        `<small class="ty-note">${esc(b.word)}</small></span>`
      ).join('') +
      `</button>`;
    const m = shot.metrics || {};
    const moreHtml = `<div class="sh-more-list" id="sh-detail-panel"${detailOpen ? '' : ' hidden'}>` +
      `<div class="sh-more-row ty-note"><span>美感分</span><strong>${esc(shot.aesthetic?.score != null ? Number(shot.aesthetic.score).toFixed(2) : '—')}</strong></div>` +
      `<div class="sh-more-row ty-note"><span>主体清晰度</span><strong>${esc(m.blur_variance != null ? Math.round(m.blur_variance) : '—')}（中位 ${esc(review.median != null ? Math.round(review.median) : '—')}）</strong></div>` +
      `<div class="sh-more-row ty-note"><span>曝光</span><strong>${esc(bars[1].word)}</strong></div>` +
      `<div class="sh-more-row ty-note"><span>抖动</span><strong>${esc(m.shake_high_frequency != null ? Number(m.shake_high_frequency).toFixed(4) : (shot.kind === 'photo' ? '不适用' : '量不准'))}</strong></div>` +
      `</div>`;
    const peakOffset = m.motion_peak_time_sec != null
      ? Math.max(0, Number(m.motion_peak_time_sec) - Number(shot.start_sec || 0))
      : null;
    const peakHtml = peakOffset != null
      ? `<small class="sh-jump ty-note"><span>动作最猛在第 ${sec(peakOffset)} 秒</span>` +
        `<button type="button" class="sh-jump-btn ty-note" data-sh-seek="${peakOffset}">跳到这里</button></small>`
      : '';
    const srcRange = shot.kind === 'photo'
      ? '照片原件'
      : `取自原片 ${mmss(shot.start_sec)} 到 ${mmss(shot.end_sec)}`;
    const lib = shot.library && typeof shot.library === 'object' ? shot.library : null;
    const libUnreadable = Boolean(payload?.libraryUnreadable);
    let starHtml = '';
    if (libUnreadable) {
      starHtml = `<span class="sh-jump-note ty-note" data-sh-star-unreadable>素材库没读到</span>`;
    } else if (lib && canStar) {
      const isStarred = Boolean(lib.starred);
      const isBusy = starringShots.has(shot.id);
      const starLabel = isStarred ? '已收藏' : (shot.kind === 'photo' ? '收藏这张' : '收藏这一段');
      starHtml = `<button type="button" class="sh-jump-btn ty-note" data-sh-star aria-pressed="${isStarred ? 'true' : 'false'}"${isBusy ? ' disabled' : ''}>${starLabel}</button>`;
    }
    const starErrMsg = starErrors.get(shot.id) || '';
    return `<aside class="sh-info" data-design-id="shots-info">` +
      `<h3 class="ty-card-title">${esc(shotName(shot))}</h3>` +
      (meta ? `<small class="sh-meta ty-note">${esc(meta)}</small>` : '') +
      (reason ? `<p class="sh-why ty-body">${esc(reason)}</p>` : '') +
      tagsHtml +
      pickHtml +
      metricsHtml +
      moreHtml +
      peakHtml +
      `<small class="sh-jump ty-note" data-sh-src-row><span>${esc(srcRange)}</span>${starHtml}</small>` +
      (starErrMsg ? `<p class="sh-star-err ty-note" role="alert" data-sh-star-err>${esc(starErrMsg)}</p>` : '') +
      `</aside>`;
  }

  function renderGridHtml() {
    const stage = payload?.stage;
    const shots = getShots();
    if (!shots.length) return '';

    if (isRunningStage(stage)) {
      const titleCounts = buildTitleCounts(shots);
      const limit = expandedGroups.has('__measured') ? shots.length : MEASURED_CAP;
      const visible = shots.slice(0, limit);
      renderedShotIds = visible.map(s => s.id);
      const rem = shots.length - limit;
      return `<section class="sh-grid-sec" data-design-id="shots-grid">` +
        `<div class="sh-group-head"><h3 class="ty-section-title">已经切好的镜头</h3>` +
        `<span class="ty-note"><span data-sh-measured-count>${shots.length}</span> 个 · 等看图</span></div>` +
        `<div class="sh-grid" data-sh-measured-grid>${visible.map(s => cardHtml(s, {
          showReason: false,
          displayName: gridLabelFor(s, titleCounts),
        })).join('')}</div>` +
        `<div data-sh-measured-more>${rem > 0 ? `<button type="button" class="btn ty-body sh-more-btn" data-sh-more="__measured">再看 ${rem} 个</button>` : ''}</div>` +
        `</section>`;
    }

    const review = payload?.review || {};
    const counts = review.counts || {};
    const allScenes = [];
    const sceneNames = new Map();
    const sceneTotals = new Map();
    for (const s of shots) {
      if (!sceneNames.has(s.scene)) {
        sceneNames.set(s.scene, s.scene_name || s.scene || '未分组');
        allScenes.push(s.scene);
      }
      sceneTotals.set(s.scene, (sceneTotals.get(s.scene) || 0) + 1);
    }
    allScenes.sort((a, b) => (sceneTotals.get(b) || 0) - (sceneTotals.get(a) || 0));
    const tabRows = shots.filter(s => s.status === tab);
    const matching = scene === 'all' ? tabRows : tabRows.filter(s => s.scene === scene);
    const sel = getSelected();
    const curShot = getCurrentShot();
    const curId = curShot?.id || '';
    const isAltFocus = Boolean(focusId && sel.findIndex(s => s.id === focusId) < 0);

    const statusPills = TAB_ORDER.map(k =>
      `<button type="button" class="ty-note" data-sh-tab="${k}" aria-pressed="${tab === k ? 'true' : 'false'}">${STATUS_LABELS[k]}<i>${Number(counts[k] || 0)}</i></button>`
    ).join('');
    const scenePills = `<button type="button" class="ty-note" data-sh-scene="all" aria-pressed="${scene === 'all' ? 'true' : 'false'}">全部场景</button>` +
      allScenes.map(k => {
        const cnt = tabRows.filter(s => s.scene === k).length;
        return `<button type="button" class="ty-note" data-sh-scene="${esc(k)}" aria-pressed="${scene === k ? 'true' : 'false'}">${esc(sceneNames.get(k))}<i>${cnt}</i></button>`;
      }).join('');

    let bodyHtml = '';
    if (!matching.length) {
      if (scene !== 'all') {
        const sName = sceneNames.get(scene) || scene;
        const filterLabel = `${sName} · ${STATUS_LABELS[tab]}`;
        const filterMsg = `「${sName}」里没有「${STATUS_LABELS[tab]}」镜头`;
        bodyHtml = stateBlock('filtered', {
          screen: 'shots',
          filter: filterLabel,
          detail: '换一个场景，或看全部镜头。',
        })
          .replace(
            'data-state-action="clear">清掉条件</button>',
            'data-state-action="show-all">看全部</button>',
          )
          .replace(
            `没有符合“${esc(filterLabel)}”的结果`,
            esc(filterMsg),
          );
      } else {
        bodyHtml = stateBlock('empty', {
          screen: 'shots',
          title: `还没有「${STATUS_LABELS[tab]}」镜头`,
          detail: '可以切换别的分类继续看。',
          action: 'show-usable',
          label: '看可用',
        });
      }
    } else {
      const titleCounts = buildTitleCounts(matching);
      const capKey = `${tab}:${scene}`;
      const shouldCap = tab !== 'selected' && matching.length > FLAT_CAP && !expandedGroups.has(capKey);
      const visible = shouldCap ? matching.slice(0, FLAT_CAP) : matching;
      const rem = matching.length - visible.length;
      bodyHtml = `<div class="sh-grid">${visible.map(s => cardHtml(s, {
        showReason: tab !== 'selected',
        isCurrent: !isAltFocus && s.id === curId,
        isFocused: isAltFocus && s.id === curId,
        displayName: gridLabelFor(s, titleCounts),
      })).join('')}</div>` +
        (rem > 0 ? `<button type="button" class="btn ty-body sh-more-btn" data-sh-more="${esc(capKey)}">再看 ${rem} 个</button>` : '');
    }

    return `<section class="sh-grid-sec" data-design-id="shots-grid">` +
      `<header class="sh-grid-head">` +
      `<div class="sh-pills" role="group" aria-label="看哪一类">${statusPills}</div>` +
      `<div class="sh-pills" role="group" aria-label="看哪个场景">${scenePills}</div>` +
      `</header>${bodyHtml}</section>`;
  }

  function renderUnconnectedHtml() {
    return `<section class="sh-stage-card">` +
      `<h2 class="ty-secondary-page-title">这件作品还没连上素材文件夹</h2>` +
      `<p class="ty-body">要挑镜头，先给它连上本机的素材文件夹。选完会自动开始切镜头。按脚本做视频不受影响。</p>` +
      `<div class="sh-drop" data-sh-drop>` +
      `<span class="ty-note">把素材文件夹拖到这里，或点下面选文件夹</span>` +
      `<button type="button" class="btn btn--pri ty-body" data-sh-pick${pickBusy ? ' disabled' : ''}>选文件夹</button>` +
      (actionError ? `<p class="sh-err ty-note" role="alert">${esc(actionError)}</p>` : '') +
      `</div></section>`;
  }

  function renderNoMaterialHtml() {
    return `<section class="sh-stage-card">` +
      stateBlock('empty', {
        screen: 'shots',
        title: '还没放素材进来',
        detail: '这件作品的素材清单是空的，先放进素材再挑镜头。',
        action: 'go-inbox',
        label: '去整理台',
      }).replace('class="btn" data-state-action="go-inbox"', 'class="btn btn--pri" data-state-action="go-inbox"') + `</section>`;
  }

  function renderNotStartedHtml() {
    const desk = payload?.desk || {};
    const media = parseMediaCountsFromDesk(desk);
    const totalAssets = Number(payload?.source?.assets || 0);
    const tiles = [];
    if (media.videos) tiles.push([media.videos, '段', '视频']);
    if (media.photos) tiles.push([media.photos, '张', '照片']);
    if (!tiles.length && totalAssets) tiles.push([totalAssets, '个', '素材']);
    const hasVideo = media.videos > 0 || (!media.photos && totalAssets > 0);
    const steps = hasVideo
      ? [['scissors', '切镜头体检', '本机量清晰度与抖动'], ['spark', 'AI 看图', '切完报数，点头再看'], ['check', '过目卡点', '确认后去配乐']]
      : [['photo', '本机量质', '测清晰度与曝光'], ['spark', 'AI 看图', '量完报数，点头再看'], ['check', '过目卡点', '确认后去配乐']];
    const facts = [['lock', '原素材只读，不会改动']];
    if (desk.filmLabel) facts.push(['star', `已出 ${desk.filmLabel}，右上角可看`]);
    const warn = payload?.reason?.message
      ? `<div class="sh-banner sh-warn" role="alert"><div class="sh-banner-copy"><strong class="ty-body">上次没挑完</strong><p class="ty-note">${esc(payload.reason.message)}</p></div></div>`
      : '';
    return `${warn}<section class="sh-stage-card">` +
      `<h2 class="ty-secondary-page-title">先挑镜头，再配乐卡点</h2>` +
      `<ol class="sh-empty-steps">${steps.map(([ic, t, s]) =>
        `<li><span class="sh-empty-ico">${shotsGlyph(ic)}</span><b class="ty-body">${t}</b><small class="ty-note">${s}</small></li>`
      ).join('')}</ol>` +
      (tiles.length ? `<div class="sh-num-tiles">${tiles.map(([n, u, l]) =>
        `<div class="sh-num-tile"><b class="ty-page-title">${n}</b><span class="ty-label">${u}</span><small class="ty-note">${l}</small></div>`
      ).join('')}</div>` : '') +
      `<ul class="sh-facts">${facts.map(([ic, t]) => `<li class="ty-note">${shotsGlyph(ic)}<span>${esc(t)}</span></li>`).join('')}</ul>` +
      (actionError ? `<p class="sh-save-err ty-note" role="alert">${esc(actionError)}</p>` : '') +
      `<div class="sh-stage-acts"><button type="button" class="btn btn--pri ty-body" data-sh-start${actionBusy ? ' disabled' : ''}>开始挑</button></div>` +
      `</section>`;
  }

  // Apply dynamic widths/flex via CSSOM because Studio enforces CSP style-src 'self'.
  function applyInlineMetrics(scope = page) {
    if (!scope) return;
    scope.querySelectorAll('[data-sh-v]').forEach(el => {
      const pct = `${el.dataset.shV}%`;
      el.style.setProperty('--sh-v', pct);
      el.style.width = pct;
    });
    scope.querySelectorAll('[data-sh-p]').forEach(el => {
      const pct = `${el.dataset.shP}%`;
      el.style.setProperty('--sh-p', pct);
      el.style.width = pct;
    });
    scope.querySelectorAll('[data-sh-w]').forEach(el => {
      const w = el.dataset.shW;
      el.style.setProperty('--sh-w', w);
      el.style.flex = `${w} 1 0`;
    });
    scope.querySelectorAll('[data-sh-fill]').forEach(el => {
      el.style.width = `${el.dataset.shFill}%`;
    });
  }

  function renderFull() {
    if (disposed) return;
    clearUnbind();
    clearPhotoTimer();

    if (loadError) {
      const desk = payload?.desk || {projectId, title: '挑镜头', steps: []};
      page.innerHTML = workHead(desk, {screen: 'shots'}) +
        workSteps(desk, {screen: 'shots'}) +
        stateBlock(loadError.state === 'denied' ? 'denied' : 'error', {
          screen: 'shots',
          title: loadError.title || '镜头没读到，挑过的结果还在',
          detail: loadError.detail || '',
          lastSuccess,
        });
      const retry = page.querySelector('[data-state-action]');
      if (retry) retry.onclick = () => reload({showSkeleton: true});
      unbindWork = bindWorkframe(page, ctx, desk);
      return;
    }

    if (!payload) {
      page.innerHTML = workHead({projectId, title: '挑镜头', steps: []}, {screen: 'shots'}) +
        workSteps(null, {screen: 'shots'}) +
        stateBlock('loading', {screen: 'shots'});
      return;
    }

    const desk = payload.desk || {projectId, title: '挑镜头', steps: []};
    const stage = payload.stage;
    renderedStage = stage;

    let body = '';
    if (stage === 'unconnected') {
      body = renderUnconnectedHtml();
    } else if (stage === 'no_material') {
      body = renderNoMaterialHtml();
    } else if (stage === 'not_started') {
      body = renderNotStartedHtml();
    } else if (isRunningStage(stage)) {
      body = renderSubHtml() + renderBannersHtml() + renderProgressHtml() + renderGridHtml();
    } else if (!getShots().length) {
      body = renderSubHtml() + renderBannersHtml() + renderNotStartedHtml();
    } else {
      body = renderSubHtml() + renderBannersHtml() +
        `<div class="sh-two">${renderPlayerHtml()}${renderInfoHtml()}</div>` +
        renderGridHtml();
    }

    page.innerHTML = workHead(desk, {screen: 'shots'}) +
      workSteps(desk, {screen: 'shots'}) +
      body +
      renderDockHtml();

    unbindWork = bindWorkframe(page, ctx, desk, {
      playAll: () => playFromStart(),
      confirm: () => confirmAndGo(),
      restart: (_, btn) => confirmAndRestart(btn),
      startLook: (_, btn) => startLook(btn),
      stopJob: () => stopActiveJob(),
    });
    applyInlineMetrics(page);
    bindBodyHandlers();
    setupMedia();
    syncPolling();
  }

  function patchReviewOnly() {
    if (disposed || !payload || isRunningStage(payload.stage)) return renderFull();
    const subHost = page.querySelector('[data-design-id="shots-sub"]');
    const playerHost = page.querySelector('[data-design-id="shots-player"]');
    const infoHost = page.querySelector('[data-design-id="shots-info"]');
    const gridHost = page.querySelector('[data-design-id="shots-grid"]');
    const dockHost = page.querySelector('[data-design-id="shots-bar"]');
    if (!subHost || !playerHost || !infoHost || !gridHost) return renderFull();

    const temp = document.createElement('div');
    temp.innerHTML = renderSubHtml();
    subHost.replaceWith(temp.querySelector('[data-design-id="shots-sub"]'));
    const nextFresh = temp.querySelector('.sh-fresh');
    page.querySelector('.sh-fresh')?.remove();
    if (nextFresh) page.querySelector('[data-design-id="shots-sub"]')?.after(nextFresh);

    infoHost.outerHTML = renderInfoHtml();
    gridHost.outerHTML = renderGridHtml();
    if (dockHost) dockHost.outerHTML = renderDockHtml();
    updatePlayerChrome();
    applyInlineMetrics(page);
    bindBodyHandlers();
  }

  function updatePlayerChrome() {
    const sel = getSelected();
    const shot = getCurrentShot();
    if (!shot) return;
    const inSel = sel.findIndex(s => s.id === shot.id);
    const isAlt = inSel < 0;
    const badgeWrap = page.querySelector('.sh-badge-wrap');
    if (badgeWrap) {
      const badgeText = isAlt
        ? `${STATUS_LABELS[shot.status] || '未定'} · 不在精选里`
        : `第 ${inSel + 1} 个，共 ${sel.length} 个，${shot.kind === 'photo' ? '照片' : `${sec(shotDur(shot))} 秒`}`;
      const missingBadge = shot.missing
        ? `<span class="sh-tc sh-tc-warn ty-label">原片暂时没找到</span>`
        : '';
      const backBtn = isAlt && sel.length
        ? `<button type="button" class="sh-back-btn ty-label" data-sh-back-reel>回到精选</button>`
        : '';
      badgeWrap.innerHTML = `<small class="sh-tc ty-label" data-sh-pos>${esc(badgeText)}</small>${missingBadge}${backBtn}`;
      const backEl = badgeWrap.querySelector('[data-sh-back-reel]');
      if (backEl) backEl.onclick = () => { focusId = null; playing = false; renderPlayerAndInfo(); };
    }
    const videoEl = page.querySelector('[data-sh-video]');
    if (videoEl) {
      if (isAlt) videoEl.setAttribute('loop', '');
      else videoEl.removeAttribute('loop');
    }
    const prev = page.querySelector('[data-sh-prev]');
    const next = page.querySelector('[data-sh-next]');
    if (prev) prev.disabled = isAlt || inSel <= 0;
    if (next) next.disabled = isAlt || inSel < 0 || inSel >= sel.length - 1;
    const toggle = page.querySelector('[data-sh-toggle]');
    if (toggle) {
      toggle.classList.toggle('sh-is-playing', playing);
      toggle.setAttribute('aria-label', playing ? '暂停' : '播放');
      toggle.innerHTML = playing ? PAUSE_SVG : PLAY_SVG;
    }
    page.querySelector('.sh-pic')?.classList.toggle('sh-is-playing', playing);
    const mute = page.querySelector('[data-sh-mute]');
    if (mute) mute.textContent = muted ? '声音关' : '声音开';
    const scrub = page.querySelector('.sh-scrub');
    if (scrub) {
      scrub.innerHTML = sel.map((s, i) => {
        const isCur = !isAlt && i === inSel;
        const isDone = !isAlt && i < inSel;
        return `<button type="button" class="${isCur ? `sh-on${playing ? ' sh-playing' : ''}` : isDone ? 'sh-done' : ''}" data-sh-scrub="${i}" data-sh-w="${Math.max(0.5, shotDur(s))}" aria-label="第 ${i + 1} 个镜头"><i data-sh-fill="${isDone ? 100 : 0}"></i></button>`;
      }).join('');
      applyInlineMetrics(scrub);
      scrub.querySelectorAll('[data-sh-scrub]').forEach(btn => {
        btn.onclick = () => {
          focusId = null;
          selIndex = Number(btn.dataset.shScrub);
          renderPlayerAndInfo();
        };
      });
    }
  }

  function renderPlayerAndInfo() {
    if (disposed || !payload) return;
    clearPhotoTimer();
    const playerHost = page.querySelector('[data-design-id="shots-player"]');
    const infoHost = page.querySelector('[data-design-id="shots-info"]');
    if (!playerHost || !infoHost) return renderFull();
    playerHost.outerHTML = renderPlayerHtml();
    infoHost.outerHTML = renderInfoHtml();
    const sel = getSelected();
    const cur = getCurrentShot();
    const isAltFocus = Boolean(focusId && sel.findIndex(s => s.id === focusId) < 0);
    page.querySelectorAll('[data-sh-card]').forEach(btn => {
      const id = btn.dataset.shCard;
      btn.setAttribute('aria-current', !isAltFocus && id === cur?.id ? 'true' : 'false');
      btn.setAttribute('aria-selected', isAltFocus && id === cur?.id ? 'true' : 'false');
    });
    applyInlineMetrics(page);
    bindPlayerHandlers();
    bindInfoHandlers();
    setupMedia();
  }

  function updateScrubProgress(currentSec) {
    const sel = getSelected();
    const shot = getCurrentShot();
    if (!shot) return;
    const inSel = sel.findIndex(s => s.id === shot.id);
    if (inSel < 0) return;
    const dur = Math.max(0.1, shotDur(shot));
    const pct = clamp(currentSec / dur * 100, 0, 100);
    page.querySelectorAll('[data-sh-scrub]').forEach((btn, idx) => {
      const bar = btn.firstElementChild;
      if (!bar) return;
      if (idx < inSel) bar.style.width = '100%';
      else if (idx === inSel) bar.style.width = `${pct}%`;
      else bar.style.width = '0%';
    });
  }

  function advanceShot() {
    const sel = getSelected();
    if (focusId && sel.findIndex(s => s.id === focusId) < 0) return;
    if (selIndex < sel.length - 1) {
      selIndex += 1;
      renderPlayerAndInfo();
    } else {
      playing = false;
      clearPhotoTimer();
      updatePlayerChrome();
    }
  }

  function playFromStart({fallbackMute = false} = {}) {
    const sel = getSelected();
    if (!sel.length) return;
    focusId = null;
    selIndex = 0;
    playing = true;
    autoMuteFallback = fallbackMute;
    renderPlayerAndInfo();
  }

  function setupMedia() {
    clearPhotoTimer();
    const shot = getCurrentShot();
    if (!shot) return;
    const video = page.querySelector('[data-sh-video]');
    if (video) {
      video.muted = muted;
      video.ontimeupdate = () => updateScrubProgress(video.currentTime);
      video.onended = () => advanceShot();
      video.onclick = () => togglePlay();
      if (playing) {
        const allowMuteFallback = autoMuteFallback;
        autoMuteFallback = false;
        video.play().catch(() => {
          if (disposed || !playing) return;
          if (allowMuteFallback && !muted) {
            muted = true;
            video.muted = true;
            updatePlayerChrome();
            video.play().catch(() => {
              if (disposed) return;
              playing = false;
              updatePlayerChrome();
            });
            return;
          }
          playing = false;
          updatePlayerChrome();
        });
      }
      return;
    }
    if (playing && shot.kind === 'photo') {
      photoStart = performance.now();
      photoTimer = setInterval(() => {
        if (disposed) return clearPhotoTimer();
        const elapsed = performance.now() - photoStart;
        updateScrubProgress(elapsed / 1000);
        if (elapsed >= PHOTO_MS) {
          clearPhotoTimer();
          advanceShot();
        }
      }, 60);
    }
  }

  function togglePlay() {
    const shot = getCurrentShot();
    if (!shot) return;
    const video = page.querySelector('[data-sh-video]');
    if (video) {
      if (playing && !video.paused) {
        playing = false;
        video.pause();
        updatePlayerChrome();
      } else {
        playing = true;
        updatePlayerChrome();
        video.play().catch(() => {
          playing = false;
          updatePlayerChrome();
        });
      }
      return;
    }
    playing = !playing;
    updatePlayerChrome();
    setupMedia();
  }

  function stepSelection(delta) {
    const sel = getSelected();
    if (!sel.length) return;
    focusId = null;
    dupReturnId = '';
    selIndex = clamp(selIndex + delta, 0, sel.length - 1);
    renderPlayerAndInfo();
  }

  function bindCardHovers(scope = page) {
    if (typeof window === 'undefined' || !window.matchMedia?.('(hover: hover)').matches) return;
    scope.querySelectorAll('[data-sh-hover]').forEach(el => {
      if (el.dataset.shHoverBound) return;
      el.dataset.shHoverBound = '1';
      el.addEventListener('pointerenter', () => {
        if (el.querySelector('video')) return;
        const shot = getShots().find(s => s.id === el.dataset.shHover);
        const src = safeUrl(shot?.preview);
        if (!src) return;
        const v = document.createElement('video');
        v.src = src;
        v.muted = true;
        v.loop = true;
        v.playsInline = true;
        el.append(v);
        v.play().catch(() => v.remove());
      });
      el.addEventListener('pointerleave', () => {
        el.querySelector('video')?.remove();
      });
    });
  }

  function bindPlayerHandlers() {
    const toggleBtn = page.querySelector('[data-sh-toggle]');
    if (toggleBtn) toggleBtn.onclick = togglePlay;
    const prevBtn = page.querySelector('[data-sh-prev]');
    if (prevBtn) prevBtn.onclick = () => stepSelection(-1);
    const nextBtn = page.querySelector('[data-sh-next]');
    if (nextBtn) nextBtn.onclick = () => stepSelection(1);
    const muteBtn = page.querySelector('[data-sh-mute]');
    if (muteBtn) muteBtn.onclick = () => {
      muted = !muted;
      const v = page.querySelector('[data-sh-video]');
      if (v) v.muted = muted;
      muteBtn.textContent = muted ? '声音关' : '声音开';
    };
    const backBtn = page.querySelector('[data-sh-back-reel]');
    if (backBtn) backBtn.onclick = () => {
      focusId = null;
      dupReturnId = '';
      playing = false;
      renderPlayerAndInfo();
    };
    page.querySelectorAll('[data-sh-scrub]').forEach(btn => {
      btn.onclick = () => {
        focusId = null;
        dupReturnId = '';
        selIndex = Number(btn.dataset.shScrub);
        renderPlayerAndInfo();
      };
    });
  }

  function jumpToShot(id, {play = false} = {}) {
    const shot = getShots().find(s => s.id === id);
    if (!shot) return;
    const selIdx = getSelected().findIndex(s => s.id === id);
    if (selIdx >= 0) {
      focusId = null;
      selIndex = selIdx;
    } else {
      focusId = id;
    }
    playing = play;
    if (shot.status && TAB_ORDER.includes(shot.status) && tab !== shot.status) {
      tab = shot.status;
      scene = 'all';
      const grid = page.querySelector('[data-design-id="shots-grid"]');
      if (grid) {
        grid.outerHTML = renderGridHtml();
        bindGridHandlers();
      }
    }
    renderPlayerAndInfo();
    page.querySelector('[data-design-id="shots-player"]')?.scrollIntoView?.({
      block: 'nearest',
      behavior: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
    });
  }

  function bindInfoHandlers() {
    const detailBtn = page.querySelector('[data-sh-detail-toggle]');
    if (detailBtn) {
      detailBtn.onclick = () => {
        detailOpen = !detailOpen;
        detailBtn.setAttribute('aria-expanded', detailOpen ? 'true' : 'false');
        const panel = page.querySelector('#sh-detail-panel');
        if (panel) panel.hidden = !detailOpen;
      };
    }
    page.querySelectorAll('[data-sh-decision]').forEach(btn => {
      btn.onclick = () => setDecision(btn.dataset.shDecision);
    });
    page.querySelectorAll('[data-sh-dup]').forEach(btn => {
      btn.onclick = () => {
        const targetId = btn.dataset.shDup;
        const fromShot = getCurrentShot();
        dupReturnId = fromShot && fromShot.id !== targetId ? fromShot.id : '';
        jumpToShot(targetId, {play: false});
      };
    });
    const dupBackBtn = page.querySelector('[data-sh-dup-back]');
    if (dupBackBtn) dupBackBtn.onclick = () => {
      const backId = dupBackBtn.dataset.shDupBack;
      dupReturnId = '';
      jumpToShot(backId, {play: false});
    };
    const seekBtn = page.querySelector('[data-sh-seek]');
    if (seekBtn) seekBtn.onclick = event => {
      const targetSec = Number(event.currentTarget.dataset.shSeek || 0);
      const v = page.querySelector('[data-sh-video]');
      if (!v) return;
      v.currentTime = targetSec;
      playing = true;
      updatePlayerChrome();
      v.play().catch(() => {
        playing = false;
        updatePlayerChrome();
      });
    };
    const starBtn = page.querySelector('[data-sh-star]');
    if (starBtn && canStar) {
      starBtn.onclick = async () => {
        const shot = getCurrentShot();
        const lib = shot?.library && typeof shot.library === 'object' ? shot.library : null;
        if (!shot || !lib || starringShots.has(shot.id)) return;
        const shotId = shot.id;
        const nextAction = lib.starred ? 'unstar' : 'star';
        starringShots.add(shotId);
        starErrors.delete(shotId);
        starBtn.disabled = true;
        const staleErr = page.querySelector('[data-sh-star-err]');
        if (staleErr) staleErr.remove();
        try {
          const {data: res} = await rawRun('assets.add', {
            assetId: lib.assetId,
            version: lib.version,
            action: nextAction,
            startMs: lib.startMs,
            endMs: lib.endMs,
            key: crypto.randomUUID(),
          });
          const nextStarred = Array.isArray(res?.favorites)
            ? res.favorites.some(f => f && (f.startMs ?? null) === (lib.startMs ?? null) && (f.endMs ?? null) === (lib.endMs ?? null))
            : (nextAction === 'star');
          lib.starred = nextStarred;
          if (!disposed && getCurrentShot()?.id === shotId) {
            const liveBtn = page.querySelector('[data-sh-star]');
            if (liveBtn) {
              liveBtn.disabled = false;
              liveBtn.setAttribute('aria-pressed', nextStarred ? 'true' : 'false');
              liveBtn.textContent = nextStarred ? '已收藏' : (shot.kind === 'photo' ? '收藏这张' : '收藏这一段');
            }
          }
        } catch {
          starErrors.set(shotId, '收藏没存成，再试一次');
          if (!disposed && getCurrentShot()?.id === shotId) {
            const liveBtn = page.querySelector('[data-sh-star]');
            if (liveBtn) liveBtn.disabled = false;
            const srcRow = page.querySelector('[data-sh-src-row]');
            if (srcRow && !page.querySelector('[data-sh-star-err]')) {
              const p = document.createElement('p');
              p.className = 'sh-star-err ty-note';
              p.setAttribute('role', 'alert');
              p.dataset.shStarErr = '';
              p.textContent = '收藏没存成，再试一次';
              srcRow.after(p);
            }
          }
        } finally {
          starringShots.delete(shotId);
        }
      };
    }
  }

  function bindBodyHandlers() {
    bindPlayerHandlers();
    bindInfoHandlers();
    bindCardHovers();

    const pickBtn = page.querySelector('[data-sh-pick]');
    if (pickBtn) pickBtn.onclick = () => pickAndStart();
    const drop = page.querySelector('[data-sh-drop]');
    if (drop) {
      drop.ondragover = e => { e.preventDefault(); drop.classList.add('sh-over'); };
      drop.ondragleave = () => drop.classList.remove('sh-over');
      drop.ondrop = e => {
        e.preventDefault();
        drop.classList.remove('sh-over');
        if (!pickBusy) pickAndStart(dropPath(e.dataTransfer));
      };
    }

    const startBtn = page.querySelector('[data-sh-start]');
    if (startBtn) startBtn.onclick = () => startLocalCut();
    const restartBtn = page.querySelector('[data-sh-restart]');
    if (restartBtn) restartBtn.onclick = e => confirmAndRestart(e.currentTarget);
    const freshBtn = page.querySelector('[data-sh-fresh]');
    if (freshBtn) freshBtn.onclick = e => confirmAndRestart(e.currentTarget, {isFresh: true});
    const resumeBtn = page.querySelector('[data-sh-resume]');
    if (resumeBtn) resumeBtn.onclick = e => resumeLook(e.currentTarget);

    page.querySelectorAll('[data-sh-tab]').forEach(btn => {
      btn.onclick = () => {
        tab = btn.dataset.shTab;
        const grid = page.querySelector('[data-design-id="shots-grid"]');
        if (grid) grid.outerHTML = renderGridHtml();
        bindGridHandlers();
      };
    });
    bindGridHandlers();

    const stateBtn = page.querySelector('[data-design-id="shots-grid"] [data-state-action], .sh-stage-card [data-state-action]');
    if (stateBtn) {
      const act = stateBtn.dataset.stateAction;
      stateBtn.onclick = () => {
        if (act === 'show-all') {
          scene = 'all';
          const grid = page.querySelector('[data-design-id="shots-grid"]');
          if (grid) grid.outerHTML = renderGridHtml();
          bindGridHandlers();
        } else if (act === 'show-usable') {
          tab = 'usable';
          scene = 'all';
          const grid = page.querySelector('[data-design-id="shots-grid"]');
          if (grid) grid.outerHTML = renderGridHtml();
          bindGridHandlers();
        } else if (act === 'go-inbox') {
          ctx.go('inbox', {projectId});
        }
      };
    }
  }

  function scrollFirstResultIntoView() {
    const grid = page.querySelector('[data-design-id="shots-grid"]');
    if (!grid) return;
    const target = grid.querySelector('.sh-card') || grid.querySelector('.sh-group') || grid.querySelector('.desk-state, .sh-grid-head') || grid;
    const rect = target.getBoundingClientRect();
    const vh = window.innerHeight || document.documentElement?.clientHeight || 0;
    const dock = page.querySelector('.wf-dock');
    const dockRect = dock ? dock.getBoundingClientRect() : null;
    const dockVisible = dockRect && dockRect.height > 0 && dockRect.top < vh && dockRect.bottom > 0;
    let scroller = target.parentElement;
    while (scroller && scroller !== document.body && scroller !== document.documentElement) {
      const style = window.getComputedStyle?.(scroller);
      if (style && /(auto|scroll)/.test(style.overflowY) && scroller.scrollHeight > scroller.clientHeight + 1) {
        break;
      }
      scroller = scroller.parentElement;
    }
    const isWin = !scroller || scroller === document.body || scroller === document.documentElement;
    const sRect = isWin ? {top: 0, bottom: vh} : scroller.getBoundingClientRect();
    const topEdge = Math.max(0, sRect.top) + 12;
    const dockLimit = dockVisible ? dockRect.top - 12 : vh - 12;
    const bottomEdge = Math.min(sRect.bottom - 12, dockLimit);
    if (rect.top >= topEdge && rect.bottom <= bottomEdge) return;
    let delta = 0;
    if (rect.top < topEdge) {
      delta = rect.top - topEdge;
    } else if (rect.bottom > bottomEdge) {
      delta = rect.bottom - bottomEdge;
      if (rect.top - delta < topEdge) {
        delta = rect.top - topEdge;
      }
    }
    if (delta === 0) return;
    const reduced = Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches);
    const behavior = reduced ? 'auto' : 'smooth';
    if (isWin) {
      window.scrollBy({top: delta, behavior});
    } else {
      scroller.scrollBy({top: delta, behavior});
    }
  }

  function bindGridHandlers() {
    page.querySelectorAll('[data-sh-tab]').forEach(btn => {
      btn.onclick = () => {
        tab = btn.dataset.shTab;
        const grid = page.querySelector('[data-design-id="shots-grid"]');
        if (grid) grid.outerHTML = renderGridHtml();
        bindGridHandlers();
        scrollFirstResultIntoView();
      };
    });
    page.querySelectorAll('[data-sh-scene]').forEach(btn => {
      btn.onclick = () => {
        scene = btn.dataset.shScene;
        const grid = page.querySelector('[data-design-id="shots-grid"]');
        if (grid) grid.outerHTML = renderGridHtml();
        bindGridHandlers();
        scrollFirstResultIntoView();
      };
    });
    page.querySelectorAll('[data-sh-more]').forEach(btn => {
      btn.onclick = () => {
        const key = btn.dataset.shMore;
        expandedGroups.add(key);
        if (key === '__measured') {
          patchMeasuredGridDOM();
        } else {
          const grid = page.querySelector('[data-design-id="shots-grid"]');
          if (grid) grid.outerHTML = renderGridHtml();
          bindGridHandlers();
        }
      };
    });
    page.querySelectorAll('[data-sh-card]').forEach(btn => {
      btn.onclick = () => {
        const id = btn.dataset.shCard;
        const shot = getShots().find(s => s.id === id);
        if (!shot) return;
        dupReturnId = '';
        const selIdx = getSelected().findIndex(s => s.id === id);
        if (selIdx >= 0) {
          focusId = null;
          selIndex = selIdx;
        } else {
          focusId = id;
        }
        playing = true;
        renderPlayerAndInfo();
        page.querySelector('[data-design-id="shots-player"]')?.scrollIntoView?.({
          block: 'nearest',
          behavior: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
        });
      };
    });
    const stateBtn = page.querySelector('[data-design-id="shots-grid"] [data-state-action]');
    if (stateBtn) {
      stateBtn.onclick = () => {
        if (stateBtn.dataset.stateAction === 'show-all') {
          scene = 'all';
        } else if (stateBtn.dataset.stateAction === 'show-usable') {
          tab = 'usable';
          scene = 'all';
        }
        const grid = page.querySelector('[data-design-id="shots-grid"]');
        if (grid) grid.outerHTML = renderGridHtml();
        bindGridHandlers();
      };
    }
    bindCardHovers(page.querySelector('[data-design-id="shots-grid"]') || page);
  }

  function setDecision(nextStatus) {
    const shot = getCurrentShot();
    if (!shot || shot.status === 'rejected' || !EDIT_STATUSES.includes(nextStatus)) return;
    if (shot.status === nextStatus) return;

    const shotId = shot.id;
    const prevLocalStatus = shot.status;
    saveError = '';
    saveNotice = '';

    // Optimistic update immediately so consecutive clicks feel instant.
    shot.status = nextStatus;
    payload.review.confirmed = false;
    if (payload.stage === 'confirmed') payload.stage = 'review';
    recomputeCounts(payload.review);
    const sel = getSelected();
    if (nextStatus === 'selected') {
      focusId = null;
      selIndex = Math.max(0, sel.findIndex(s => s.id === shotId));
    } else {
      focusId = shotId;
      selIndex = clamp(selIndex, 0, Math.max(0, sel.length - 1));
    }
    playing = false;
    patchReviewOnly();

    pendingSaves += 1;
    // Do NOT pass page signal: edits must finish saving even if the user navigates away immediately.
    enqueueProjectSave(projectId, async () => {
      try {
        const {data} = await rawRun('shots.mark', {
          projectId,
          shotId,
          status: nextStatus,
          expectedVersion: serverVersion,
        }, {revision: getProjectRevision()});
        if (data && typeof data.version === 'number') {
          serverVersion = data.version;
        }
        confirmedSnapshot?.set(shotId, nextStatus);
        if (!disposed && payload?.review && data?.shots) {
          payload.review = data;
          if (payload.stage === 'confirmed' && !data.confirmed) payload.stage = 'review';
          syncSnapshot();
          if (pendingSaves <= 1) patchReviewOnly();
        }
      } catch (err) {
        if (err?.code === 'selection_changed') {
          saveNotice = '镜头决定有变化，已为你重新读取。';
          if (!disposed) await reload({silent: true});
          return;
        }
        // Roll back only this shot's status and show the reason so the user can retry.
        const rollbackTo = confirmedSnapshot?.has(shotId) ? confirmedSnapshot.get(shotId) : prevLocalStatus;
        if (!disposed && payload?.review) {
          const row = getShots().find(s => s.id === shotId);
          if (row) row.status = rollbackTo;
          recomputeCounts(payload.review);
          const nextSel = getSelected();
          if (rollbackTo === 'selected') {
            focusId = null;
            selIndex = Math.max(0, nextSel.findIndex(s => s.id === shotId));
          } else {
            focusId = shotId;
          }
          saveError = (typeof err?.told === 'string' && err.told.trim())
            ? err.told.trim()
            : errorMessage(err, '这次没存上，已退回原样，请再试一次。');
          patchReviewOnly();
        }
      } finally {
        pendingSaves = Math.max(0, pendingSaves - 1);
      }
    });
  }

  async function pickAndStart(droppedPath) {
    if (pickBusy || disposed) return;
    pickBusy = true;
    actionError = '';
    renderFull();
    try {
      const {data: picked} = await ctx.run('folders.pick', droppedPath ? {droppedPath} : {}, {timeout: 125000});
      if (disposed || picked?.cancelled) return;
      if (!picked?.folderRef) throw new Error('没选到文件夹');
      let workRev = getProjectRevision();
      try {
        const {data: work} = await ctx.run('works.show', {projectId});
        if (typeof work?.revision === 'number') workRev = work.revision;
      } catch {
        // Fallback to context revision if works.show is unavailable.
      }
      const {data: connected} = await ctx.run('works.add', {
        projectId,
        revision: workRev,
        folderRef: picked.folderRef,
      });
      if (disposed) return;
      if (connected?.sourceMode === 'selection') {
        ctx.go('inbox', {
          projectId,
          draft: {projectId, revision: connected.revision, folderRef: picked.folderRef, items: []},
        });
        return;
      }
      const {data: started} = await ctx.run('shots.draft', {projectId, revision: connected?.revision ?? workRev});
      activeDeskJobId = started?.jobId || '';
      await reload({showSkeleton: false});
    } catch (err) {
      if (disposed || err?.state === 'cancelled') return;
      actionError = err?.state === 'denied'
        ? (err.folder?.message || '请在本机制作台重新选择文件夹。')
        : errorMessage(err, '没能连上这个文件夹，请再试一次。');
    } finally {
      pickBusy = false;
      if (!disposed) renderFull();
    }
  }

  async function startLocalCut() {
    if (actionBusy || disposed) return;
    actionBusy = true;
    actionError = '';
    renderFull();
    try {
      const {data} = await ctx.run('shots.draft', {projectId, revision: getProjectRevision()});
      activeDeskJobId = data?.jobId || '';
      await reload({silent: true});
    } catch (err) {
      if (disposed || err?.state === 'cancelled') return;
      actionError = errorMessage(err, '没能开始切镜头，请再试一次。');
    } finally {
      actionBusy = false;
      if (!disposed) renderFull();
    }
  }

  async function confirmAndRestart(trigger, {isFresh = false} = {}) {
    const ok = await showConfirmDialog(ctx, {
      title: isFresh ? '把新放进来的素材切进来' : '重新挑选',
      body: isFresh
        ? '会把新放进来的素材一起切镜头。你改过的结论会带过去。切完会再问你要不要看图。'
        : '你改过的结论会带过去。重新切镜头不扣额度，切完会再问你要不要看图。',
      confirmLabel: isFresh ? '切进来' : '重新挑选',
      cancelLabel: '先不',
      trigger,
    });
    if (!ok || disposed) return;
    await startLocalCut();
  }

  async function startLook(trigger) {
    if (actionBusy || disposed) return;
    actionBusy = true;
    actionError = '';
    renderFull();
    try {
      const {data} = await ctx.run('shots.draft', {projectId, look: true, revision: getProjectRevision()});
      activeDeskJobId = data?.receipt?.jobId || data?.jobId || '';
      await reload({silent: true});
    } catch (err) {
      // User clicked "先不" in the approval modal: stay cleanly in ready_to_look.
      if (disposed || err?.state === 'cancelled') return;
      actionError = errorMessage(err, '没能让 AI 开始看，请再试一次。');
    } finally {
      actionBusy = false;
      if (!disposed) renderFull();
    }
  }

  async function resumeLook(trigger) {
    if (actionBusy || disposed) return;
    actionBusy = true;
    actionError = '';
    renderFull();
    try {
      // Pass resume + ackDoubleCharge; if shots changed, server returns 428 and desk.js opens the approval modal automatically.
      const {data} = await ctx.run('shots.draft', {
        projectId,
        look: true,
        resume: true,
        ackDoubleCharge: true,
        revision: getProjectRevision(),
      });
      activeDeskJobId = data?.receipt?.jobId || data?.jobId || '';
      await reload({silent: true});
    } catch (err) {
      if (disposed || err?.state === 'cancelled') return;
      if (err?.status === 428) {
        actionError = '请先确认这次看图的张数和次数，再接着看。';
      } else {
        actionError = errorMessage(err, '没能接着看，请再试一次。');
      }
    } finally {
      actionBusy = false;
      if (!disposed) renderFull();
    }
  }

  async function stopActiveJob() {
    const jobId = activeDeskJobId || payload?.job?.jobId;
    if (!jobId || actionBusy || disposed) return;
    actionBusy = true;
    actionError = '';
    renderFull();
    try {
      await ctx.stopJob(jobId);
      await reload({silent: true});
    } catch (err) {
      if (disposed) return;
      actionError = errorMessage(err, '没能停下，请再试一次。');
    } finally {
      actionBusy = false;
      if (!disposed) renderFull();
    }
  }

  async function confirmAndGo() {
    if (actionBusy || disposed) return;
    const inflight = saveChains.get(projectId);
    if (inflight) {
      actionBusy = true;
      const dockEl = page.querySelector('[data-design-id="shots-bar"]');
      if (dockEl) dockEl.outerHTML = renderDockHtml();
      await inflight.catch(() => {});
      actionBusy = false;
      if (disposed) return;
    }
    if (saveError) return;
    if (payload?.stage === 'confirmed' || payload?.review?.confirmed) {
      ctx.go('cut', {projectId});
      return;
    }
    actionBusy = true;
    actionError = '';
    renderFull();
    try {
      const {data} = await ctx.run('shots.submit', {
        projectId,
        expectedVersion: payload.review.version,
        selectionDigest: payload.review.selection_digest,
        revision: getProjectRevision(),
      });
      if (data) payload = data;
      ctx.go('cut', {projectId});
    } catch (err) {
      if (disposed) return;
      actionError = errorMessage(err, '没能确认精选，请再试一次。');
      if (err?.code === 'selection_changed') await reload({silent: true});
    } finally {
      actionBusy = false;
      if (!disposed) renderFull();
    }
  }

  function syncPolling() {
    const needPoll = Boolean(payload && (isRunningStage(payload.stage) || activeDeskJobId));
    if (!needPoll) {
      clearPoll();
      return;
    }
    if (pollTimer) return;
    pollTimer = setInterval(() => {
      if (disposed || !payload) return clearPoll();
      pollTick();
    }, POLL_MS);
  }

  async function pollTick() {
    if (disposed) return;
    const prevStage = payload?.stage;
    const jobId = activeDeskJobId || payload?.job?.jobId;
    try {
      if (jobId) {
        try {
          const {data: j} = await ctx.showJob(jobId);
          applyProgress(j);
          if (j?.state && ['done', 'stopped', 'failed', 'interrupted'].includes(j.state)) {
            if (activeDeskJobId === jobId) activeDeskJobId = '';
          }
        } catch {
          // shots.show below remains the authoritative stage check.
        }
      }
      const {data} = await ctx.run('shots.show', {projectId});
      if (disposed || !data) return;
      if (!isRunningStage(data.stage)) activeDeskJobId = '';
      const stageChanged = data.stage !== prevStage;
      const hadVideo = Boolean(page.querySelector('[data-sh-video]'));
      payload = data;
      lastSuccess = formatTime(Date.now(), {hour: '2-digit', minute: '2-digit'});
      if (!stageChanged && isRunningStage(data.stage)) {
        // Patch progress counters/bars and append newly cut cards without flashing or rebuilding.
        patchProgressDOM();
        patchMeasuredGridDOM();
        const dock = page.querySelector('[data-design-id="shots-bar"]');
        if (dock) {
          dock.outerHTML = renderDockHtml();
        }
      } else if (!stageChanged && hadVideo && !playing) {
        // Video is present and stage unchanged: avoid rebuilding video element.
        patchReviewOnly();
      } else if (!stageChanged && hadVideo && playing) {
        // Playing video must never be interrupted during polling.
      } else {
        syncSnapshot();
        ensureDefaultTab();
        renderFull();
      }
      syncPolling();
    } catch {
      // Keep current view intact on transient poll failures; next tick retries.
    }
  }

  async function reload({showSkeleton = false, silent = false} = {}) {
    if (disposed) return;
    if (showSkeleton) {
      loadError = null;
      page.innerHTML = workHead({projectId, title: '挑镜头', steps: []}, {screen: 'shots'}) +
        workSteps(null, {screen: 'shots'}) +
        stateBlock('loading', {screen: 'shots'});
    }
    const inflight = saveChains.get(projectId);
    if (inflight) await inflight.catch(() => {});
    if (disposed) return;
    try {
      const {data} = await ctx.run('shots.show', {projectId});
      if (disposed) return;
      loadError = null;
      payload = data;
      lastSuccess = formatTime(Date.now(), {hour: '2-digit', minute: '2-digit'});
      syncSnapshot();
      ensureDefaultTab();
      if (autoPlayAll && !isRunningStage(data.stage) && !['unconnected', 'no_material', 'not_started'].includes(data.stage)) {
        autoPlayAll = false;
        clearPlayParam();
        if (getSelected().length) {
          focusId = null;
          selIndex = 0;
          playing = true;
          autoMuteFallback = true;
        }
      }
      if (!silent || renderedStage !== data.stage) {
        renderFull();
      } else if (isRunningStage(data.stage)) {
        patchProgressDOM();
        patchMeasuredGridDOM();
        syncPolling();
      } else {
        patchReviewOnly();
      }
    } catch (err) {
      if (disposed || signal?.aborted) return;
      if (err?.state === 'offline' || err?.state === 'expired') throw err;
      loadError = {
        state: err?.state === 'denied' ? 'denied' : 'error',
        title: err?.code === 'usage_unreadable' ? '没读到作品用了哪些素材，先没动' : '镜头没读到，挑过的结果还在',
        detail: err?.code === 'usage_unreadable' ? '请检查素材清单后重试。' : '',
      };
      renderFull();
    }
  }

  function onKeyDown(event) {
    if (disposed || !payload) return;
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    const target = event.target;
    if (target && (target.matches?.('input, textarea, select') || target.isContentEditable)) return;
    if (document.querySelector('dialog[open]')) return;
    if (['unconnected', 'no_material', 'not_started', 'cutting', 'looking'].includes(payload.stage)) return;
    if (!getShots().length) return;

    if (event.key === 'ArrowLeft') {
      event.preventDefault();
      stepSelection(-1);
    } else if (event.key === 'ArrowRight') {
      event.preventDefault();
      stepSelection(1);
    } else if (event.key === '1') {
      event.preventDefault();
      setDecision('selected');
    } else if (event.key === '2') {
      event.preventDefault();
      setDecision('usable');
    } else if (event.key === '3') {
      event.preventDefault();
      setDecision('unused');
    } else if (event.key === ' ' || event.code === 'Space') {
      if (target && target.matches?.('[data-sh-detail-toggle]')) return;
      event.preventDefault();
      togglePlay();
    }
  }

  window.addEventListener('keydown', onKeyDown);

  const dispose = () => {
    if (disposed) return;
    disposed = true;
    clearTimeout(loadTimer);
    clearPoll();
    clearPhotoTimer();
    clearUnbind();
    window.removeEventListener('keydown', onKeyDown);
    page.querySelector('[data-sh-video]')?.pause?.();
  };
  ctx.onDispose(dispose);

  // Render frame immediately (FE-01), then fetch shots.show without blocking on thumbnails.
  await reload({showSkeleton: true});

  return {
    dispose,
    state: loadError ? 'error' : (payload?.stage || 'ready'),
    data: payload,
  };
}

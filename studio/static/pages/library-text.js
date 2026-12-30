// Footage auto-send subpage ("传到策划台") under Library (#view=library&tab=text).
import {ensureSignoffSheet, isOutsideDialog} from '/ui/approval.js';
import {openClipView} from '/ui/clipview.js';
import {run as deskRun, toldOr} from '/ui/desk.js';
import {openDeskConnect} from '/ui/deskconnect.js';
import {ensureStyles as ensureHeadStyles} from '/ui/workframe.js';

const ICON = {
  ok: '<svg class="ftr-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>',
  go: '<svg class="ftr-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 19V5"/><path d="m6 11 6-6 6 6"/></svg>',
  no: '<svg class="ftr-ic" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 8v5"/><path d="M12 16.5v.01"/></svg>',
  off: '<svg class="ftr-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 14 4 9l5-5"/><path d="M4 9h10a6 6 0 0 1 0 12h-3"/></svg>',
  shot: '<svg class="ftr-ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="6" width="13" height="12" rx="2"/><path d="m16 10 5-3v10l-5-3"/></svg>',
};

const FLAG_LABELS = {child: '提到孩子', looks: '写了长相', place: '写了地点'};
const NETWORK_RETRY_REASONS = new Set(['offline', 'timeout', 'rate_limited', 'retrying', 'processing']);
const DELIVER_BUSY_WAIT_MS = 2000;
const DELIVER_BUSY_TRIES = 30;
const FAILED_STEPS = new Set(['blocked', 'speech_failed', 'unreadable', 'boundary_missing']);
const POLL_INTERVAL_MS = 5000;
const TOAST_DURATION_MS = 6000;

const STYLES = `
.ftr{color:var(--ink);font-family:var(--f-ui);overflow-wrap:anywhere}
.ftr [hidden]{display:none!important}
.ftr .ftr-ic{width:16px;height:16px;flex:none;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.ftr button:not(.btn){font:inherit;color:inherit}
.ftr .btn.btn--pri{background:var(--ac-soft);border-color:var(--ac-soft);color:var(--on-ac)}
.ftr .btn.btn--pri:hover{background:var(--ac-hover);border-color:var(--ac-hover)}
.ftr .wf-crumb button{color:var(--ac-soft)}
.ftr-ph{display:inline-block}
.ftr-sub{margin-top:4px;color:var(--ink-3)}
.ftr-two{display:grid;grid-template-columns:328px minmax(0,1fr);gap:20px;align-items:start}

/* D2 / D3: left trip list */
.ftr-trips{position:sticky;top:16px;display:grid;gap:4px;padding:8px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-card),inset 0 0 0 1px var(--rule)}
.ftr-trip{display:grid;grid-template-columns:72px minmax(0,1fr);gap:12px;align-items:center;width:100%;padding:8px;border:0;border-radius:12px;background:none;text-align:left;cursor:pointer}
.ftr-trip-thumb{width:72px;height:54px;border-radius:8px;overflow:hidden;background:var(--raise);display:grid;place-items:center;color:var(--ink-4);flex:none}
.ftr-trip-thumb img{width:100%;height:100%;object-fit:cover;display:block}
.ftr-trip-info{display:grid;gap:1px;min-width:0}
.ftr-trip-info b{color:var(--ink);overflow-wrap:anywhere}
.ftr-trip-info small{color:var(--ink-3)}
.ftr-trip-info em{display:inline-flex;align-items:center;gap:5px;font-style:normal;color:var(--ok-ink)}
.ftr-trip-info em .ftr-ic{width:14px;height:14px;stroke-width:2.5}
.ftr-trip-info em[data-k=go]{color:var(--ac-soft)}
.ftr-trip-info em[data-k=no]{color:var(--warn-ink)}
.ftr-trip-info em[data-k=off]{color:var(--ink-3)}
.ftr-trip[aria-current=true]{background:var(--ac-bg);box-shadow:var(--inset-ac)}
@media (hover:hover){.ftr-trip:not([aria-current=true]):hover{background:var(--panel-2)}}
.ftr-old{display:grid;gap:8px;margin-top:4px;padding:12px 8px 8px;border-top:1px solid var(--rule)}
.ftr-old p{color:var(--ink-3)}
.ftr-old .btn{width:100%;min-height:40px}
.ftr-old-err{color:var(--warn-ink)}

/* D4 - D9: right detail pane */
.ftr-right{container-type:inline-size;min-width:0}
.ftr-head{display:flex;align-items:center;gap:6px 16px;flex-wrap:wrap;margin-bottom:14px}
.ftr-head>div:first-child{flex:1 1 0;min-width:0;display:grid;gap:4px}
.ftr-head h2{margin:0;color:var(--ink)}
.ftr-head p{color:var(--ink-3)}
.ftr-head p b{color:var(--ok-ink);font-weight:var(--ty-row-title-weight)}
.ftr-tip{display:flex;align-items:center;gap:8px 12px;flex-wrap:wrap;margin-bottom:14px;padding:10px 10px 10px 14px;border-radius:12px;background:var(--panel);box-shadow:inset 0 0 0 1px var(--rule);color:var(--ink-2)}
.ftr-tip p{flex:1 1 240px;margin:0}
.ftr-tip.is-warn{background:var(--warn-bg);color:var(--warn-ink);box-shadow:inset 0 0 0 1px var(--warn-line)}
.ftr-lnk2{min-height:36px;padding:0 8px;border:0;background:none;color:var(--ac-soft)!important;cursor:pointer;white-space:nowrap}
@media (hover:hover){.ftr-lnk2:hover{text-decoration:underline;text-underline-offset:3px}}
.ftr-clips{display:grid;gap:12px;margin:0;padding:0;list-style:none}
.ftr-clip{display:grid;grid-template-columns:148px minmax(0,1fr);gap:14px;padding:12px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-card),inset 0 0 0 1px var(--rule)}
.ftr-cbody{min-width:0}
.ftr-cbody>b{display:block;color:var(--ink);overflow-wrap:anywhere}
.ftr-pic{position:relative;display:grid;place-items:center;align-self:start;width:148px;aspect-ratio:4/3;padding:0;border:0;border-radius:10px;overflow:hidden;background:var(--media-bg);color:var(--ink-4);cursor:pointer}
.ftr-pic:disabled{cursor:default;opacity:1}
.ftr-pic img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:block}
.ftr-pic.is-gone{background:var(--raise);color:var(--ink-4)}
.ftr-pic.is-gone .ftr-ic{width:22px;height:22px}
.ftr-pic span{position:absolute;right:6px;bottom:6px;padding:1px 7px;border-radius:6px;background:var(--media-scrim);color:var(--on-ac);font-variant-numeric:tabular-nums}
.ftr-rows{margin:4px 0 0;padding:0;list-style:none}
.ftr-rows li{display:grid;grid-template-columns:42px minmax(0,1fr);gap:8px;padding:4px 0;border-radius:6px;outline:0}
.ftr-rows li:focus-visible{box-shadow:var(--ring-sel)}
.ftr-rows time{color:var(--ink-3);font-size:var(--ty-body-size);font-variant-numeric:tabular-nums;cursor:pointer}
.ftr-rows time[data-play-row]:hover{color:var(--ac-soft)}
.ftr-rows .ftr-rcell{min-width:0}
.ftr-rows .ftr-text{display:block;margin:-2px -6px;padding:2px 6px;border-radius:6px;color:var(--ink-2)}
.ftr-rows .ftr-text[data-text]{cursor:text}
.ftr-rows [data-k=t] .ftr-text{color:var(--ac-soft)}
@media (hover:hover){.ftr-rows .ftr-text[data-text]:hover{background:var(--panel-2)}}
.ftr-rows .is-skip .ftr-text{color:var(--ink-3);text-decoration:line-through;cursor:default}
.ftr-rows .is-skip small{display:flex;align-items:center;flex-wrap:wrap;gap:4px;margin-top:2px;color:var(--warn-ink)}
.ftr-rows .is-skip .ftr-lnk2{min-height:28px}
.ftr-edit{display:block;width:calc(100% + 12px);min-height:calc(var(--ty-body-lh) + 4px);padding:2px 6px;margin:-2px -6px 2px;border:0;border-radius:6px;resize:none;overflow:hidden;background:var(--panel);color:var(--ink);font-family:var(--f-ui);font-size:var(--ty-body-size);font-weight:var(--ty-body-weight);line-height:var(--ty-body-lh);box-shadow:0 0 0 2px var(--ac),var(--ring-ac);outline:0}
.ftr-row-err{margin:2px 0 0;color:var(--warn-ink)}
.ftr-gone{margin-top:6px;color:var(--ink-3)}
.ftr-wait{opacity:.55}
@container (min-width:740px){
  .ftr-clips{display:block;columns:2;column-gap:12px}
  .ftr-clip{break-inside:avoid;margin-bottom:12px;grid-template-columns:120px minmax(0,1fr)}
  .ftr-pic{width:120px}
}
@container (min-width:900px){
  .ftr-clip{grid-template-columns:148px minmax(0,1fr)}
  .ftr-pic{width:148px}
}

/* Sending indeterminate progress bar (no clip count from backend) */
.ftr-bar{height:6px;border-radius:3px;background:var(--rule);overflow:hidden;flex:0 0 160px}
.ftr-bar i{display:block;height:100%;width:36%;background:var(--ac-soft);animation:ftrGo 1.4s ease-in-out infinite alternate}
@keyframes ftrGo{to{transform:translateX(178%)}}
@media (prefers-reduced-motion:reduce){.ftr-bar i{animation:none}}

/* D11 empty & unreadable panel */
.ftr-none{display:grid;justify-items:center;gap:10px;padding:72px 20px;text-align:center;border-radius:16px;background:var(--panel);box-shadow:inset 0 0 0 1px var(--rule);color:var(--ink-3)}
.ftr-none .ftr-ic{width:28px;height:28px}
.ftr-none b{color:var(--ink)}
.ftr-none .ftr-old{width:min(300px,100%);margin-top:14px}

/* Skeleton loading */
.ftr-skel i{display:block;border-radius:var(--r-md);background:var(--raise)}
.ftr-skel .ftr-skbar{height:14px;margin:10px 0;border-radius:var(--r-sm)}
.ftr-skel .ftr-skbar.w40{width:40%}
.ftr-skel .ftr-skbar.w76{width:76%}
.ftr-skel .ftr-skbar.w90{width:90%}
.ftr-skel .ftr-trip-thumb{background:var(--raise)}

/* D8 withdraw dialog body spacing */
.ftr-askd p{margin:12px 0 16px;color:var(--ink-2)}
.ftr-askd .notice.is-cut{margin-top:0}

/* D12 bottom toast */
.ftr-say{position:fixed;z-index:40;left:50%;bottom:28px;transform:translateX(-50%);display:flex;align-items:center;gap:8px;max-width:calc(100vw - 24px);padding:8px 8px 8px 18px;border-radius:14px;background:var(--ink);color:var(--panel);white-space:nowrap}
.ftr-say button{min-height:36px;padding:0 12px;border:0;border-radius:9px;background:color-mix(in srgb,var(--panel) 18%,transparent);color:var(--panel);cursor:pointer}

@media (max-width:1100px){
  .ftr-two{grid-template-columns:264px minmax(0,1fr)}
}
@media (max-width:860px){
  .ftr{padding-bottom:calc(90px + env(safe-area-inset-bottom))}
  .ftr-two{grid-template-columns:minmax(0,1fr);gap:16px}
  .ftr-trips{position:static;display:flex;gap:10px;margin:0 -16px;padding:4px 16px 8px;overflow-x:auto;scroll-snap-type:x mandatory;scroll-padding:16px;background:none;box-shadow:none;border-radius:0;scrollbar-width:none}
  .ftr-trips::-webkit-scrollbar{display:none}
  .ftr-trip,.ftr-old{flex:0 0 270px;scroll-snap-align:start;background:var(--panel);box-shadow:inset 0 0 0 1px var(--rule);margin:0;border-radius:14px}
  .ftr-old{align-content:center;padding:10px 12px;border:0}
  .ftr-clip{grid-template-columns:112px minmax(0,1fr);gap:12px}
  .ftr-pic{width:112px}
  .ftr-rows li{grid-template-columns:minmax(0,1fr);gap:0}
  .ftr-rows time{display:none}
  .ftr-lnk2{min-height:44px}
  .ftr-say{bottom:calc(84px + env(safe-area-inset-bottom));white-space:normal}
}
`;

let styleSheet = null;
let styleUsers = 0;
// Module-level per-trip write queues outlive page navigation and trip switches so queued saves never drop.
const tripWriteChains = new Map();

function acquireStyles() {
  if (!styleSheet) {
    styleSheet = new CSSStyleSheet();
    styleSheet.replaceSync(STYLES);
  }
  if (styleUsers === 0 && !document.adoptedStyleSheets.includes(styleSheet)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, styleSheet];
  }
  styleUsers += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    styleUsers = Math.max(0, styleUsers - 1);
    if (styleUsers === 0 && styleSheet) {
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== styleSheet);
    }
  };
}

const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const ph = t => esc(t).split(/(?<=[，。、：])/).filter(Boolean).map(x => `<span class="ftr-ph">${x}</span>`).join('');
const clockMs = ms => {
  const s = Math.max(0, Math.floor((Number(ms) || 0) / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
};
const fmtMonthDay = d => {
  const m = String(d || '').match(/^\d{4}-(\d{2})-(\d{2})$/);
  return m ? `${Number(m[1])} 月 ${Number(m[2])} 日` : '';
};
const defaultTripTitle = t => {
  const md = fmtMonthDay(t?.date);
  return md ? `${md}那趟` : '没写日期的一趟';
};
const isPageFailure = error => error?.state === 'offline' || error?.state === 'expired';

function formatSentAt(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const now = new Date();
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  if (d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate()) {
    return `今天 ${hh}:${mm}`;
  }
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日 ${hh}:${mm}`;
}

function targetMsForRow(row) {
  if (!row) return 0;
  if (row.kind === 'visual') {
    return Number.isInteger(row.bestMs)
      ? row.bestMs
      : Math.floor(((Number(row.startMs) || 0) + (Number(row.endMs) || 0)) / 2);
  }
  return Number(row.startMs) || 0;
}

function withMs(base, ms) {
  if (typeof base !== 'string' || !base.trim()) return '';
  const trimmed = base.trim();
  if (/^data:image\//.test(trimmed)) return trimmed;
  try {
    const u = new URL(trimmed, location.origin);
    u.searchParams.set('ms', String(Math.max(0, Math.round(ms))));
    return u.pathname + u.search;
  } catch {
    return trimmed;
  }
}

function flagReasonText(flags) {
  const list = Array.isArray(flags) ? flags : [];
  const names = [...new Set(list.map(f => FLAG_LABELS[f] || f).filter(Boolean))];
  return names.join('、') || '要留意';
}

function autosizeTextarea(el) {
  if (!el) return;
  el.style.height = 'auto';
  el.style.height = `${Math.max(el.scrollHeight, 25)}px`;
}

function isFailedStep(step) {
  if (!step) return true;
  if (FAILED_STEPS.has(step)) return true;
  return step.endsWith('_unreadable');
}

function isAdminDisabledTrip(trip) {
  if (!trip) return false;
  return trip.step === 'auto_send_disabled' || (trip.step === 'skipped' && trip.reason === 'auto_send_disabled');
}

// Archive folders start with the date, which the page already shows on its own line.
function tripTitle(trip) {
  return String(trip?.label || '').replace(/^\d{4}-\d{2}-\d{2}[_\s]+(?=\S)/, '') || defaultTripTitle(trip);
}

function classifyTrip(trip, summary, linkState) {
  const step = String(trip?.step || '');
  const reason = String(trip?.reason || '');
  const rawMsg = String(trip?.message || '').trim();
  const notLinked = linkState && linkState !== 'ready';

  if (step === 'sent' || step === 'already_sent') {
    return {kind: 'sent', mark: 'ok', tone: 'ok', label: '传好了', tip: '', canSendNow: false};
  }
  if (step === 'withdrawn') {
    return {kind: 'withdrawn', mark: 'off', tone: 'off', label: '撤回了', tip: '', canSendNow: false};
  }
  if (notLinked) {
    return {kind: 'unlinked', mark: '', tone: 'off', label: '等连上', tip: '', canSendNow: false};
  }
  if (step === 'sending') {
    return {kind: 'sending', mark: 'go', tone: 'go', label: '正在传', tip: '', canSendNow: false};
  }
  if (isAdminDisabledTrip(trip)) {
    return {kind: 'disabled', mark: '', tone: 'off', label: '等管理员开', tip: '自动传关着，由管理员开。', canSendNow: false};
  }
  if (step === 'retrying') {
    const netMsg = '网断了一下。连上以后自己接着传，不用管。';
    const pausedMsg = summary?.paused && summary?.pauseMessage ? summary.pauseMessage : '';
    const useNet = !pausedMsg && (NETWORK_RETRY_REASONS.has(reason) || !rawMsg || rawMsg === '等待到点重试。');
    return {kind: 'failed', mark: 'no', tone: 'no', label: '没传成', tip: pausedMsg || (useNet ? netMsg : rawMsg), canSendNow: true};
  }
  if (isFailedStep(step)) {
    const tip = (summary?.paused && summary?.pauseMessage) ? summary.pauseMessage : (rawMsg || '没传成');
    return {kind: 'failed', mark: 'no', tone: 'no', label: '没传成', tip, canSendNow: true};
  }
  if (step === 'ready' || step === 'backfill_queued') {
    return {kind: 'waiting', mark: 'go', tone: 'go', label: '排着队', tip: '', canSendNow: false};
  }
  if (step === 'waiting_look' || step === 'waiting_look_and_speech' || step === 'backfill_waiting') {
    return {kind: 'waiting', mark: 'go', tone: 'off', label: '还在看图', tip: '', canSendNow: false};
  }
  if (step === 'waiting_speech') {
    return {kind: 'waiting', mark: 'go', tone: 'off', label: '还在转文字', tip: '', canSendNow: false};
  }
  if (step === 'skipped' || step === 'trip_missing') {
    return {kind: 'skipped', mark: '', tone: 'off', label: '没有能传的', tip: '', canSendNow: false};
  }
  // Unrecognized step: never treat as sent.
  return {kind: 'failed', mark: 'no', tone: 'no', label: '没传成', tip: rawMsg || '没传成', canSendNow: true};
}

function buildClipModels({isSent, sentDetail, showData}) {
  const showClips = Array.isArray(showData?.clips) ? showData.clips : [];
  const showByFp = new Map();
  const showRowById = new Map();
  for (const c of showClips) {
    if (c.sha256) showByFp.set(String(c.sha256).toLowerCase(), c);
    for (const r of (c.rows || [])) showRowById.set(r.rowId, {clip: c, row: r});
  }

  const clips = [];
  const skippedRows = [];

  if (isSent && sentDetail && sentDetail.exists) {
    const sentLineIds = new Set();
    const sentFpSet = new Set();
    for (const dc of (sentDetail.clips || [])) {
      const fp = String(dc.fingerprint || '').toLowerCase();
      if (fp) sentFpSet.add(fp);
      const localClip = fp ? showByFp.get(fp) : null;
      const rows = [];
      for (const line of (dc.lines || [])) {
        sentLineIds.add(line.lineId);
        const localRow = showRowById.get(line.lineId)?.row || null;
        rows.push({
          rowId: line.lineId,
          kind: line.kind || localRow?.kind || 'visual',
          startMs: line.startMs ?? localRow?.startMs ?? 0,
          endMs: line.endMs ?? localRow?.endMs ?? 0,
          text: line.text || '',
          frame: line.frame || (localRow ? withMs(localRow.frame || localClip?.frame, targetMsForRow(localRow)) : ''),
          digest: localRow?.digest || '',
          editable: Boolean(localRow?.digest),
          skipped: false,
          flags: [],
          reasonText: '',
        });
      }
      // Merge unsent flagged rows belonging to this clip from show.
      if (localClip) {
        for (const lr of (localClip.rows || [])) {
          if (lr.flags?.length && !sentLineIds.has(lr.rowId)) {
            const reasonText = flagReasonText(lr.flags);
            const item = {
              rowId: lr.rowId,
              kind: lr.kind || 'visual',
              startMs: lr.startMs ?? 0,
              endMs: lr.endMs ?? 0,
              text: lr.text || '',
              frame: withMs(lr.frame || localClip.frame, targetMsForRow(lr)),
              digest: lr.digest || '',
              editable: false,
              skipped: true,
              flags: lr.flags,
              reasonText,
            };
            rows.push(item);
            skippedRows.push(item);
          }
        }
      }
      rows.sort((a, b) => (a.startMs - b.startMs) || ((a.kind === 'visual' ? 0 : 1) - (b.kind === 'visual' ? 0 : 1)));
      const firstThumb = (dc.lines || []).find(l => l.frame)?.frame
        || (localClip ? withMs(localClip.frame, targetMsForRow((localClip.rows || [])[0])) : '');
      const durationMs = localClip?.durationMs ?? null;
      clips.push({
        key: localClip ? `${localClip.assetId}:${localClip.version}` : `fp:${fp || clips.length}`,
        assetId: localClip?.assetId || '',
        version: localClip?.version || 0,
        name: dc.displayName || localClip?.sendTitle || localClip?.title || '',
        sec: durationMs != null ? Math.max(0, Math.round(Number(durationMs) / 1000)) : null,
        thumb: firstThumb,
        canPlay: Boolean(dc.sourcePresent && localClip?.assetId),
        rows,
        allSkipped: false,
        allSkippedReason: '',
        localClip,
      });
    }
    // Surface local clips whose rows were all flagged and therefore absent from sent_detail.
    for (const lc of showClips) {
      const fp = String(lc.sha256 || '').toLowerCase();
      if (fp && sentFpSet.has(fp)) continue;
      const clipSkipped = (lc.rows || []).filter(r => r.flags?.length && !sentLineIds.has(r.rowId));
      if (!clipSkipped.length) continue;
      const rows = clipSkipped.map(lr => {
        const reasonText = flagReasonText(lr.flags);
        const item = {
          rowId: lr.rowId,
          kind: lr.kind || 'visual',
          startMs: lr.startMs ?? 0,
          endMs: lr.endMs ?? 0,
          text: lr.text || '',
          frame: withMs(lr.frame || lc.frame, targetMsForRow(lr)),
          digest: lr.digest || '',
          editable: false,
          skipped: true,
          flags: lr.flags,
          reasonText,
        };
        skippedRows.push(item);
        return item;
      });
      const firstRow = lc.rows?.[0];
      clips.push({
        key: `${lc.assetId}:${lc.version}`,
        assetId: lc.assetId,
        version: lc.version,
        name: lc.sendTitle || lc.title || '',
        sec: lc.durationMs != null ? Math.max(0, Math.round(Number(lc.durationMs) / 1000)) : null,
        thumb: withMs(firstRow?.frame || lc.frame, targetMsForRow(firstRow)),
        canPlay: Boolean(lc.assetId),
        rows,
        allSkipped: true,
        allSkippedReason: rows[0]?.reasonText || '要留意',
        localClip: lc,
      });
    }
    return {
      clips,
      skippedRows,
      sentClipsCount: (sentDetail.clips || []).length,
      sentLinesCount: (sentDetail.clips || []).reduce((acc, c) => acc + (c.lines || []).length, 0),
    };
  }

  // Non-sent trips (or withdrawn): render from showData.
  let sendableClips = 0;
  let sendableLines = 0;
  for (const lc of showClips) {
    if (!lc.rows?.length) continue;
    const rows = lc.rows.map(lr => {
      const isSkipped = Boolean(lr.flags?.length) && !lr.kept;
      const reasonText = isSkipped ? flagReasonText(lr.flags) : '';
      const item = {
        rowId: lr.rowId,
        kind: lr.kind || 'visual',
        startMs: lr.startMs ?? 0,
        endMs: lr.endMs ?? 0,
        text: lr.text || '',
        frame: withMs(lr.frame || lc.frame, targetMsForRow(lr)),
        digest: lr.digest || '',
        editable: !isSkipped && Boolean(lr.digest),
        skipped: isSkipped,
        flags: lr.flags || [],
        reasonText,
      };
      if (isSkipped) skippedRows.push(item);
      return item;
    });
    const activeRows = rows.filter(r => !r.skipped);
    if (activeRows.length > 0) {
      sendableClips += 1;
      sendableLines += activeRows.length;
    }
    const bestRow = lc.rows.find(r => r.kind === 'visual' && Number.isInteger(r.bestMs)) || lc.rows[0];
    clips.push({
      key: `${lc.assetId}:${lc.version}`,
      assetId: lc.assetId,
      version: lc.version,
      name: lc.sendTitle || lc.title || '',
      sec: lc.durationMs != null ? Math.max(0, Math.round(Number(lc.durationMs) / 1000)) : null,
      thumb: withMs(bestRow?.frame || lc.frame, targetMsForRow(bestRow)),
      canPlay: Boolean(lc.assetId),
      rows,
      allSkipped: activeRows.length === 0 && rows.length > 0,
      allSkippedReason: rows[0]?.reasonText || '要留意',
      localClip: lc,
    });
  }
  return {clips, skippedRows, sentClipsCount: sendableClips, sentLinesCount: sendableLines};
}

export function mount(ctx) {
  ensureHeadStyles();
  const releaseStyles = acquireStyles();
  const {root, draft, signal, run, stateBlock} = ctx;

  const hasDeliverOp = Array.isArray(ctx.catalog) && ctx.catalog.some(i => i?.op === 'trip_text.deliver');
  const hasKeepOp = Array.isArray(ctx.catalog) && ctx.catalog.some(i => i?.op === 'trip_text.keep');
  const hasLinkOp = Array.isArray(ctx.catalog) && ctx.catalog.some(i => i?.op === 'trip_text.link');
  const hasWithdrawOp = Array.isArray(ctx.catalog) && ctx.catalog.some(i => i?.op === 'trip_text.withdraw');
  const hasBackfillOp = Array.isArray(ctx.catalog) && ctx.catalog.some(i => i?.op === 'trip_text.backfill');
  const hasSentDetailOp = Array.isArray(ctx.catalog) && ctx.catalog.some(i => i?.op === 'trip_text.sent_detail');
  const hasConnectOp = Array.isArray(ctx.catalog) && ctx.catalog.some(i => i?.op === 'desk.connect');

  const st = {
    view: 'loading', // loading | list | empty | error | denied
    trips: [],
    summary: {autoSend: null, paused: false, pauseReason: null, pauseMessage: '', eligibleLegacyCount: 0, backfill: {active: false, batchId: null, counts: {}}},
    tripId: '',
    detailView: 'loading', // loading | ready | error
    sentDetail: null,
    showData: null,
    linkState: hasDeliverOp ? 'ready' : 'unsupported',
    showSkipped: false,
    actionBusy: false,
    actionError: '',
    backfillBusy: false,
    backfillError: '',
    lastBackfillCount: 0,
    editingRowId: '',
    editingDraftText: '',
    activeRowId: '',
  };

  const rowErrors = new Map();
  const failedRowDrafts = new Map();
  let boardSeq = 0;
  let tripSeq = 0;
  let pollTimer = null;
  let linkPollTimer = null;
  let focusReloadTimer = null;
  let toastTimer = null;
  let toastUndo = null;
  let toastUndoBusy = false;
  let clipModal = null;
  let withdrawDialog = null;
  let connectModal = null;
  let openingPlayKey = '';
  let writeChain = Promise.resolve();
  let writeDepth = 0;
  let linkChecked = false;
  let disposed = false;

  const wrap = document.createElement('div');
  wrap.className = 'ftr ty-body';
  wrap.dataset.designState = 'loading';
  root.replaceChildren(wrap);

  const toastEl = document.createElement('div');
  toastEl.className = 'ftr-say ty-body';
  toastEl.setAttribute('role', 'status');
  toastEl.dataset.designId = 'D12';
  toastEl.hidden = true;

  const notifyPageFailure = error => {
    if (!disposed && isPageFailure(error)) ctx.onFailure?.(error);
  };

  function visibleTrips() {
    return st.trips.filter(t => t && t.step !== 'legacy_idle');
  }

  function currentTrip() {
    return visibleTrips().find(t => t.tripId === st.tripId) || null;
  }

  // The background sender may hold the same trip: wait for it, then deliver again so this change is not lost.
  async function deliverTrip(tripId) {
    for (let left = DELIVER_BUSY_TRIES; ; left -= 1) {
      try {
        return await deskRun('trip_text.deliver', {tripId}, {timeout: 120000});
      } catch (error) {
        if (error?.code !== 'trip_sending' || left <= 0) throw error;
        await new Promise(resolve => setTimeout(resolve, DELIVER_BUSY_WAIT_MS));
      }
    }
  }

  function enqueueWrite(tripId, fn) {
    writeDepth += 1;
    const prevTrip = tripId ? (tripWriteChains.get(tripId) || Promise.resolve()) : Promise.resolve();
    const runTask = async () => {
      try {
        return await fn();
      } finally {
        writeDepth = Math.max(0, writeDepth - 1);
      }
    };
    const next = Promise.all([writeChain.catch(() => {}), prevTrip.catch(() => {})]).then(runTask);
    const settled = next.catch(() => {});
    writeChain = settled;
    if (tripId) {
      tripWriteChains.set(tripId, settled);
      settled.then(() => {
        if (tripWriteChains.get(tripId) === settled) tripWriteChains.delete(tripId);
      });
    }
    return next;
  }

  function showToast(text, undoFn = null) {
    if (disposed) return;
    toastUndo = typeof undoFn === 'function' ? undoFn : null;
    toastUndoBusy = false;
    toastEl.innerHTML = `<span>${esc(text)}</span>${toastUndo ? '<button type="button" class="ty-body" data-toast-undo>撤销</button>' : ''}`;
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toastEl.hidden = true;
      toastUndo = null;
    }, TOAST_DURATION_MS);
  }

  function hideToast() {
    clearTimeout(toastTimer);
    toastEl.hidden = true;
    toastUndo = null;
    toastUndoBusy = false;
  }

  function findShowRow(rowId) {
    for (const clip of (st.showData?.clips || [])) {
      for (const row of (clip.rows || [])) {
        if (row.rowId === rowId) return {clip, row};
      }
    }
    return null;
  }

  function findDisplayRow(rowId) {
    const trip = currentTrip();
    const info = trip ? classifyTrip(trip, st.summary, st.linkState) : null;
    const isSent = info?.kind === 'sent';
    const model = buildClipModels({isSent, sentDetail: st.sentDetail, showData: st.showData});
    for (const clip of model.clips) {
      for (const row of clip.rows) {
        if (row.rowId === rowId) return {clip, row};
      }
    }
    return null;
  }

  function headHtml() {
    return `<header class="wf-head" data-design-id="D1">
      <div>
        <small class="wf-crumb ty-note"><button class="ty-note" type="button" data-go="library">素材库</button></small>
        <h1 class="ty-page-title">传到策划台</h1>
        <p class="ftr-sub ty-body">${ph('新拍的自动传，不用点。只传文字和小图，视频留在这台电脑。')}</p>
      </div>
    </header>`;
  }

  function topBannerHtml(selectedInfo) {
    if (st.linkState === 'unlinked') {
      return `<div class="ftr-tip is-warn" data-design-id="D10"><p>${ph('还没连上策划台。连上以后，新拍的会自己传过去。')}</p><button type="button" class="btn btn--pri ty-body" data-link>连上策划台</button></div>`;
    }
    if (st.linkState === 'offline') {
      return `<div class="ftr-tip is-warn" data-design-id="D5"><p>${ph('网断了一下。连上以后自己接着传，不用管。')}</p></div>`;
    }
    if (st.summary?.autoSend === false && selectedInfo?.kind !== 'disabled') {
      return `<div class="ftr-tip is-warn" data-design-id="D5" data-admin-disabled><p>${ph('自动传关着，由管理员开。')}</p></div>`;
    }
    if (st.summary?.paused && st.summary?.pauseMessage && selectedInfo?.kind !== 'failed') {
      return `<div class="ftr-tip is-warn" data-design-id="D5"><p>${ph(st.summary.pauseMessage)}</p></div>`;
    }
    return '';
  }

  function oldBlockHtml() {
    const eligible = Math.max(0, Number(st.summary?.eligibleLegacyCount) || 0);
    const bf = st.summary?.backfill || {};
    const bfCounts = bf.counts || {};
    const bfPending = (Number(bfCounts.waiting) || 0) + (Number(bfCounts.retry) || 0);
    const active = Boolean(bf.active || st.backfillBusy);
    const count = active ? Math.max(eligible, bfPending, st.lastBackfillCount, 1) : eligible;
    if (!active && count <= 0) return '';
    const showBtn = st.summary?.autoSend !== false && !active && hasBackfillOp && st.linkState === 'ready';
    const activeText = st.linkState === 'ready'
      ? `以前拍的 <span data-design-data>${count}</span> 趟，正在传`
      : `以前拍的 <span data-design-data>${count}</span> 趟，连上就传`;
    return `<div class="ftr-old" data-design-id="D3">
      <p class="ty-note">${active ? activeText : `以前拍的 <span data-design-data>${count}</span> 趟没传`}</p>
      ${showBtn ? '<button type="button" class="btn ty-body" data-backfill>一起传上去</button>' : ''}
      ${st.backfillError ? `<p class="ftr-old-err ty-note" role="alert">${esc(st.backfillError)}</p>` : ''}
    </div>`;
  }

  function tripThumbHtml(t) {
    const src = typeof t.frame === 'string' && t.frame ? t.frame : '';
    if (src) {
      return `<span class="ftr-trip-thumb"><img src="${esc(src)}" alt="" loading="lazy" data-trip-img="${esc(t.tripId)}"></span>`;
    }
    return `<span class="ftr-trip-thumb" aria-hidden="true">${ICON.shot}</span>`;
  }

  function tripsNavHtml(list) {
    const items = list.map(t => {
      const info = classifyTrip(t, st.summary, st.linkState);
      const md = fmtMonthDay(t.date);
      const clipCount = Number(t.clips) || Number(t.sent?.clips) || 0;
      const meta = md ? `${md}，${clipCount} 条` : `${clipCount} 条`;
      const statusHtml = `${info.mark ? ICON[info.mark] : ''}${esc(info.label)}`;
      return `<button type="button" class="ftr-trip" data-trip="${esc(t.tripId)}" aria-current="${t.tripId === st.tripId}">
        ${tripThumbHtml(t)}
        <span class="ftr-trip-info">
          <b class="ty-row-title" data-design-data>${esc(tripTitle(t))}</b>
          <small class="ty-note" data-design-data>${esc(meta)}</small>
          <em class="ty-note" data-k="${info.tone}">${statusHtml}</em>
        </span>
      </button>`;
    }).join('');
    return `<nav class="ftr-trips" aria-label="每一趟" data-design-id="D2">${items}${oldBlockHtml()}</nav>`;
  }

  function rowHtml(row, clip, allowEdit) {
    const editing = st.editingRowId === row.rowId;
    const isSpeech = row.kind === 'speech';
    const displayText = isSpeech ? `「${row.text}」` : row.text;
    const canEdit = allowEdit && row.editable && !row.skipped && !st.actionBusy;
    const err = rowErrors.get(row.rowId) || '';
    const isActive = st.activeRowId === row.rowId;
    const textHtml = editing
      ? `<textarea class="ftr-edit ty-body" rows="1" maxlength="2000" data-edit="${esc(row.rowId)}" aria-label="改这一行文字">${esc(st.editingDraftText)}</textarea>`
      : `<span class="ftr-text ty-body"${canEdit ? ` data-text="${esc(row.rowId)}"` : ''}>${esc(displayText)}</span>`;
    const canKeep = hasKeepOp && hasDeliverOp && st.linkState === 'ready';
    const skipMeta = row.skipped
      ? `<small class="ty-note">没传，${esc(row.reasonText)}${canKeep ? `<button type="button" class="ftr-lnk2 ty-note" data-keep-row="${esc(row.rowId)}"${st.actionBusy ? ' disabled' : ''}>照样传</button>` : ''}</small>`
      : '';
    return `<li data-row="${esc(row.rowId)}" data-k="${isSpeech ? 't' : 's'}" class="${row.skipped ? 'is-skip' : ''}${editing ? ' is-editing' : ''}" tabindex="${isActive ? '0' : '-1'}"${row.skipped && !st.showSkipped ? ' hidden' : ''}>
      <time class="ty-body"${clip.canPlay ? ` data-play-row="${esc(row.rowId)}"` : ''}>${clockMs(row.startMs)}</time>
      <div class="ftr-rcell">
        ${textHtml}
        ${skipMeta}
        ${err ? `<p class="ftr-row-err ty-note" role="alert">${esc(err)}</p>` : ''}
      </div>
    </li>`;
  }

  function clipHtml(clip, {allowEdit, isSent}) {
    const thumb = clip.thumb
      ? `<img src="${esc(clip.thumb)}" alt="" loading="lazy" data-clip-img="${esc(clip.key)}">`
      : ICON.shot;
    const secBadge = clip.sec != null ? `<span class="ty-body" data-design-data>${clip.sec} 秒</span>` : '';
    const verb = isSent ? '没传' : '不会传';
    const gone = !st.showSkipped && clip.allSkipped
      ? `<p class="ftr-gone ty-note">这条${verb}，${esc(clip.allSkippedReason)}</p>`
      : '';
    return `<li class="ftr-clip" data-clip="${esc(clip.key)}" data-design-id="D7">
      <button type="button" class="ftr-pic${clip.thumb ? '' : ' is-gone'}" data-play-clip="${esc(clip.key)}" aria-label="播放${esc(clip.name)}"${clip.canPlay ? '' : ' disabled'}>${thumb}${secBadge}</button>
      <div class="ftr-cbody">
        <b class="ty-row-title" data-design-data>${esc(clip.name)}</b>
        <ul class="ftr-rows">${clip.rows.map(r => rowHtml(r, clip, allowEdit)).join('')}</ul>
        ${gone}
      </div>
    </li>`;
  }

  function rightPaneHtml(trip) {
    if (!trip) return '';
    const info = classifyTrip(trip, st.summary, st.linkState);
    const tripName = tripTitle(trip);

    if (st.detailView === 'loading') {
      return `<div class="ftr-head" data-design-id="D4"><div><h2 class="sec-title ty-secondary-page-title" data-design-data>${esc(tripName)}</h2><p class="ty-body">读取中</p></div></div>
        <ul class="ftr-clips ftr-skel" aria-busy="true">
          <li class="ftr-clip"><div class="ftr-pic is-gone"></div><div><i class="ftr-skbar w40"></i><i class="ftr-skbar w90"></i><i class="ftr-skbar w76"></i></div></li>
          <li class="ftr-clip"><div class="ftr-pic is-gone"></div><div><i class="ftr-skbar w40"></i><i class="ftr-skbar w90"></i><i class="ftr-skbar w76"></i></div></li>
        </ul>`;
    }

    if (st.detailView === 'error') {
      return `<div class="ftr-head" data-design-id="D4"><div><h2 class="sec-title ty-secondary-page-title" data-design-data>${esc(tripName)}</h2></div></div>
        <div class="ftr-none" data-trip-unreadable="true" role="alert">
          ${ICON.no}
          <b class="ty-row-title">这一趟没读出来</b>
          <p class="ty-body">已经传过去的不受影响。</p>
          <button type="button" class="btn ty-body" data-retry-trip>再读一次</button>
        </div>`;
    }

    // If backend list said sent, but Planning Desk explicitly says exists === false -> treat as withdrawn.
    const effectiveKind = (info.kind === 'sent' && st.sentDetail && st.sentDetail.exists === false) ? 'withdrawn' : info.kind;
    const isSent = effectiveKind === 'sent';
    const model = buildClipModels({isSent, sentDetail: st.sentDetail, showData: st.showData});

    const totalClips = Number(trip.clips) || Math.max(model.clips.length, model.sentClipsCount);
    let statusHtml = '';
    let headAction = '';

    if (effectiveKind === 'sent') {
      const sentClips = model.sentClipsCount;
      const sentLines = model.sentLinesCount;
      const atText = formatSentAt(st.sentDetail?.receivedAt || trip.sent?.at);
      const countPart = sentClips < totalClips ? `${totalClips} 条里传了 ${sentClips} 条` : `${sentClips} 条视频`;
      statusHtml = `<span class="ftr-ph"><b>${esc(atText ? `${atText} 传好` : '传好了')}</b>，</span>${ph(`${countPart}，${sentLines} 行字`)}`;
      if (hasWithdrawOp) {
        headAction = `<button type="button" class="btn ty-body" data-withdraw${st.actionBusy ? ' disabled' : ''}>撤回这一趟</button>`;
      }
    } else if (effectiveKind === 'sending') {
      statusHtml = ph(`正在传，${totalClips} 条视频`);
      headAction = '<div class="ftr-bar" role="progressbar" aria-label="正在传"><i></i></div>';
    } else if (effectiveKind === 'withdrawn') {
      statusHtml = ph('策划台里已经没有这一趟');
      if (hasDeliverOp) {
        const disabled = st.actionBusy || st.linkState !== 'ready' || model.sentLinesCount === 0;
        headAction = `<button type="button" class="btn btn--pri ty-body" data-resend${disabled ? ' disabled' : ''}>重新传</button>`;
      }
    } else if (effectiveKind === 'unlinked') {
      statusHtml = ph(`${model.sentClipsCount} 条视频，${model.sentLinesCount} 行字，连上就传`);
    } else if (effectiveKind === 'failed' || effectiveKind === 'disabled') {
      statusHtml = ph(`${model.sentClipsCount} 条视频，${model.sentLinesCount} 行字，还没传过去`);
    } else if (effectiveKind === 'skipped') {
      statusHtml = ph(trip.message || '没有能传的');
    } else {
      statusHtml = ph(`${model.sentClipsCount || totalClips} 条视频，${model.sentLinesCount} 行字，还没传过去`);
    }

    const tipBlocks = [];
    if (st.actionError) {
      const canRetrySend = hasDeliverOp && st.linkState === 'ready' && model.clips.some(c => c.rows.length > 0);
      tipBlocks.push(`<div class="ftr-tip is-warn" role="alert" data-design-id="D5" data-action-err><p>${ph(st.actionError)}</p>${canRetrySend ? `<button type="button" class="btn ty-body" data-send-now${st.actionBusy ? ' disabled' : ''}>现在传</button>` : ''}</div>`);
    } else if (info.tip) {
      const showSendNow = info.canSendNow && hasDeliverOp && st.linkState === 'ready';
      tipBlocks.push(`<div class="ftr-tip is-warn" data-design-id="D5"${effectiveKind === 'disabled' ? ' data-admin-disabled' : ''}><p>${ph(info.tip)}</p>${showSendNow ? `<button type="button" class="btn ty-body" data-send-now${st.actionBusy ? ' disabled' : ''}>现在传</button>` : ''}</div>`);
    }

    if (model.skippedRows.length > 0 && effectiveKind !== 'withdrawn') {
      const reasons = [...new Set(model.skippedRows.map(r => r.reasonText))];
      const n = model.skippedRows.length;
      const skipVerb = isSent ? '没传' : '不会传';
      tipBlocks.push(`<div class="ftr-tip" data-design-id="D6"><p>${ph(`有 ${n} 行${skipVerb}：${reasons.join('、')}。`)}</p><button type="button" class="ftr-lnk2 ty-body" data-toggle-skip aria-expanded="${st.showSkipped}">${st.showSkipped ? '收起' : `看这 ${n} 行`}</button></div>`);
    }

    const allowEdit = effectiveKind !== 'sending' && effectiveKind !== 'withdrawn';
    const clipsClass = `ftr-clips${effectiveKind === 'withdrawn' ? ' ftr-wait' : ''}`;
    const clipsAttr = effectiveKind === 'withdrawn' ? ' data-design-id="D9"' : '';

    return `<div class="ftr-head" data-design-id="D4"><div><h2 class="sec-title ty-secondary-page-title" data-design-data>${esc(tripName)}</h2><p class="ty-body">${statusHtml}</p></div>${headAction}</div>
      ${tipBlocks.join('')}
      <ul class="${clipsClass}"${clipsAttr}>${model.clips.map(c => clipHtml(c, {allowEdit, isSent})).join('')}</ul>`;
  }

  function designStateNow() {
    if (st.view !== 'list') return st.view;
    if (st.linkState === 'unlinked') return 'unlinked';
    const trip = currentTrip();
    if (!trip) return 'empty';
    if (st.detailView === 'error') return 'error';
    const info = classifyTrip(trip, st.summary, st.linkState);
    if (info.kind === 'sent' && st.sentDetail?.exists === false) return 'back';
    return info.kind === 'withdrawn' ? 'back' : info.kind;
  }

  function bindImageFallbacks(scope) {
    for (const img of scope.querySelectorAll('img[data-clip-img]')) {
      const onErr = () => {
        const btn = img.closest('.ftr-pic');
        if (!btn) return;
        img.remove();
        btn.classList.add('is-gone');
        if (!btn.querySelector('.ftr-ic')) btn.insertAdjacentHTML('afterbegin', ICON.shot);
      };
      img.addEventListener('error', onErr, {once: true, signal});
      if (img.complete && img.naturalWidth === 0) onErr();
    }
    for (const img of scope.querySelectorAll('img[data-trip-img]')) {
      const onErr = () => {
        const box = img.closest('.ftr-trip-thumb');
        if (!box) return;
        box.innerHTML = ICON.shot;
      };
      img.addEventListener('error', onErr, {once: true, signal});
      if (img.complete && img.naturalWidth === 0) onErr();
    }
  }

  function ensureActiveRowTarget() {
    const rows = [...wrap.querySelectorAll('.ftr-rows li:not([hidden])')];
    if (!rows.length) {
      st.activeRowId = '';
      return;
    }
    if (!st.activeRowId || !rows.some(el => el.dataset.row === st.activeRowId)) {
      st.activeRowId = rows[0].dataset.row || '';
    }
    for (const el of rows) {
      el.tabIndex = el.dataset.row === st.activeRowId ? 0 : -1;
    }
  }

  function renderAll() {
    if (disposed) return;
    wrap.dataset.designState = designStateNow();

    if (st.view === 'loading') {
      const item = '<div class="ftr-trip"><span class="ftr-trip-thumb"></span><span class="ftr-trip-info"><i class="ftr-skbar w76"></i><i class="ftr-skbar w40"></i></span></div>';
      const card = '<li class="ftr-clip"><div class="ftr-pic is-gone"></div><div><i class="ftr-skbar w40"></i><i class="ftr-skbar w90"></i><i class="ftr-skbar w76"></i></div></li>';
      wrap.innerHTML = headHtml() + `<div class="ftr-two ftr-skel" aria-busy="true"><div class="ftr-trips">${item}${item}</div><div class="ftr-right"><ul class="ftr-clips">${card}${card}</ul></div></div>`;
      wrap.append(toastEl);
      return;
    }

    if (st.view === 'denied') {
      wrap.innerHTML = headHtml() + stateBlock('denied');
      wrap.append(toastEl);
      return;
    }

    if (st.view === 'error') {
      wrap.innerHTML = headHtml() + `<div class="ftr-none" role="alert" data-design-state="error">${ICON.no}<b class="ty-row-title">传送记录没读出来</b>
          <p class="ty-body">已经传过去的不受影响。</p><button type="button" class="btn ty-body" data-state-action="retry">再读一次</button></div>`;
      wrap.append(toastEl);
      return;
    }

    const vis = visibleTrips();
    if (st.view === 'empty' || !vis.length) {
      wrap.dataset.designState = st.linkState === 'unlinked' ? 'unlinked' : 'empty';
      wrap.innerHTML = headHtml()
        + `<div data-top-banner>${topBannerHtml(null)}</div>`
        + `<div class="ftr-none" data-design-id="D11">${ICON.go}<b class="ty-row-title">还没有传过</b><p class="ty-body">${ph('整理台里入库一趟素材，看完图就自动传。')}</p>${oldBlockHtml()}</div>`;
      wrap.append(toastEl);
      return;
    }

    const trip = currentTrip() || vis[0];
    st.tripId = trip.tripId;
    const selectedInfo = classifyTrip(trip, st.summary, st.linkState);
    wrap.innerHTML = headHtml()
      + `<div data-top-banner>${topBannerHtml(selectedInfo)}</div>`
      + `<div class="ftr-two">${tripsNavHtml(vis)}<div class="ftr-right" data-right>${rightPaneHtml(trip)}</div></div>`;
    wrap.append(toastEl);
    bindImageFallbacks(wrap);
    ensureActiveRowTarget();
  }

  function renderRightOnly() {
    if (disposed || st.view !== 'list') return;
    const rightEl = wrap.querySelector('[data-right]');
    const trip = currentTrip();
    if (!rightEl || !trip) {
      renderAll();
      return;
    }
    wrap.dataset.designState = designStateNow();
    // Preserve live textarea if user is currently editing another row during a quiet refresh.
    const activeTa = st.editingRowId ? rightEl.querySelector(`[data-edit="${CSS.escape(st.editingRowId)}"]`) : null;
    if (activeTa && document.activeElement === activeTa) {
      st.editingDraftText = activeTa.value;
      patchRightKeepingActiveEditor(rightEl, trip, activeTa);
      return;
    }
    const scrollY = window.scrollY;
    rightEl.innerHTML = rightPaneHtml(trip);
    bindImageFallbacks(rightEl);
    ensureActiveRowTarget();
    window.scrollTo(0, scrollY);
  }

  function patchRightKeepingActiveEditor(rightEl, trip, liveTa) {
    const editRowId = st.editingRowId;
    const tmp = document.createElement('div');
    tmp.innerHTML = rightPaneHtml(trip);
    const liveRow = liveTa.closest('li[data-row]');
    const liveClip = liveTa.closest('li[data-clip]');
    if (!liveRow || !liveClip) return;

    const freshClips = tmp.querySelector('.ftr-clips');
    const liveClips = rightEl.querySelector('.ftr-clips');
    if (freshClips && liveClips) {
      while (rightEl.firstChild && rightEl.firstChild !== liveClips) rightEl.firstChild.remove();
      const frag = document.createDocumentFragment();
      while (tmp.firstChild && tmp.firstChild !== freshClips) frag.append(tmp.firstChild);
      rightEl.insertBefore(frag, liveClips);
      for (const fRow of freshClips.querySelectorAll('li[data-row]')) {
        const rid = fRow.dataset.row;
        if (!rid || rid === editRowId) continue;
        const cur = liveClips.querySelector(`li[data-row="${CSS.escape(rid)}"]`);
        if (cur) cur.replaceWith(fRow);
      }
      const freshEditRow = freshClips.querySelector(`li[data-row="${CSS.escape(editRowId)}"]`);
      const curErr = liveRow.querySelector('.ftr-row-err');
      const nextErr = freshEditRow?.querySelector('.ftr-row-err');
      if (curErr && nextErr) curErr.textContent = nextErr.textContent;
      else if (curErr && !nextErr) curErr.remove();
      else if (!curErr && nextErr) liveRow.querySelector('.ftr-rcell')?.append(nextErr);
    }
  }

  function renderNavOnly() {
    if (disposed || st.view !== 'list') return;
    const navEl = wrap.querySelector('.ftr-trips');
    const vis = visibleTrips();
    if (!navEl || !vis.length) {
      renderAll();
      return;
    }
    const trip = currentTrip();
    const bannerHost = wrap.querySelector('[data-top-banner]');
    if (bannerHost) {
      bannerHost.innerHTML = topBannerHtml(trip ? classifyTrip(trip, st.summary, st.linkState) : null);
    }
    const tmp = document.createElement('div');
    tmp.innerHTML = tripsNavHtml(vis);
    const fresh = tmp.firstElementChild;
    if (fresh) {
      navEl.replaceWith(fresh);
      bindImageFallbacks(fresh);
    }
  }

  function needsPolling() {
    if (disposed || st.view !== 'list') return false;
    if (st.summary?.backfill?.active) return true;
    return visibleTrips().some(t => t.step === 'sending');
  }

  function schedulePoll() {
    clearTimeout(pollTimer);
    pollTimer = null;
    if (!needsPolling()) return;
    pollTimer = setTimeout(() => {
      pollTimer = null;
      pollBoardQuiet();
    }, POLL_INTERVAL_MS);
  }

  async function pollBoardQuiet() {
    if (disposed || signal.aborted || st.view !== 'list') return;
    if (writeDepth > 0 || st.actionBusy) {
      schedulePoll();
      return;
    }
    const startBoardSeq = boardSeq;
    const prevTrip = currentTrip();
    const prevStep = prevTrip?.step || '';
    const prevAt = prevTrip?.sent?.at || '';
    try {
      const {data} = await run('trip_text.list', {}, {signal});
      if (disposed || signal.aborted || startBoardSeq !== boardSeq) return;
      st.trips = Array.isArray(data?.trips) ? data.trips : [];
      st.summary = data?.summary || st.summary;
      if (!st.summary?.backfill?.active) st.backfillBusy = false;
      const vis = visibleTrips();
      if (!vis.length) {
        st.view = 'empty';
        renderAll();
        return;
      }
      if (!vis.some(t => t.tripId === st.tripId)) {
        st.tripId = vis[0].tripId;
        renderAll();
        loadSelectedTrip(st.tripId);
        schedulePoll();
        return;
      }
      renderNavOnly();
      const nextTrip = currentTrip();
      if (nextTrip && (nextTrip.step !== prevStep || (nextTrip.sent?.at || '') !== prevAt)) {
        loadSelectedTrip(st.tripId, {quiet: Boolean(st.editingRowId)});
      }
    } catch {
      // Keep current view on quiet poll failure; retry next tick if still needed.
    } finally {
      schedulePoll();
    }
  }

  async function checkLink() {
    clearTimeout(linkPollTimer);
    if (!hasDeliverOp) {
      st.linkState = 'unsupported';
      return;
    }
    if (!hasLinkOp) {
      st.linkState = 'ready';
      return;
    }
    linkChecked = true;
    const prev = st.linkState;
    try {
      const {data} = await run('trip_text.link', {}, {signal});
      if (disposed || signal.aborted) return;
      st.linkState = data?.state || 'ready';
    } catch (error) {
      if (disposed || signal.aborted) return;
      st.linkState = error?.code === 'desk_unlinked'
        ? 'unlinked'
        : error?.code === 'desk_unsupported'
          ? 'unsupported'
          : 'offline';
    }
    if (prev !== st.linkState && st.view !== 'loading') renderAll();
    if (!disposed && st.linkState === 'offline') {
      linkPollTimer = setTimeout(() => checkLink(), 30000);
    }
  }

  async function loadSelectedTrip(tripId, {quiet = false} = {}) {
    if (!tripId) return;
    const seq = ++tripSeq;
    st.tripId = tripId;
    draft.tripTextTripId = tripId;
    if (!quiet) {
      st.detailView = 'loading';
      st.actionError = '';
      st.showSkipped = false;
      st.editingRowId = '';
      st.editingDraftText = '';
      rowErrors.clear();
      failedRowDrafts.clear();
      renderRightOnly();
    }

    const inflight = tripWriteChains.get(tripId);
    if (inflight) await inflight;
    if (disposed || signal.aborted || seq !== tripSeq || st.tripId !== tripId) return;

    const trip = currentTrip();
    const info = trip ? classifyTrip(trip, st.summary, st.linkState) : null;
    const isSent = info?.kind === 'sent';

    try {
      if (isSent && hasSentDetailOp) {
        const [detailRes, showRes] = await Promise.allSettled([
          run('trip_text.sent_detail', {tripId}, {signal}),
          run('trip_text.show', {tripId}, {signal}),
        ]);
        if (disposed || signal.aborted || seq !== tripSeq || st.tripId !== tripId) return;
        if (detailRes.status === 'rejected') {
          const err = detailRes.reason;
          if (isPageFailure(err)) { notifyPageFailure(err); return; }
          if (err?.code === 'desk_unlinked') {
            st.linkState = 'unlinked';
            st.detailView = 'error';
            st.sentDetail = null;
            st.showData = null;
            renderAll();
            return;
          }
          st.detailView = 'error';
          st.sentDetail = null;
          st.showData = null;
          renderRightOnly();
          return;
        }
        st.sentDetail = detailRes.value.data;
        st.showData = showRes.status === 'fulfilled' ? showRes.value.data : null;
        st.detailView = 'ready';
        renderRightOnly();
      } else {
        const {data: showData} = await run('trip_text.show', {tripId}, {signal});
        if (disposed || signal.aborted || seq !== tripSeq || st.tripId !== tripId) return;
        st.showData = showData;
        st.sentDetail = null;
        st.detailView = 'ready';
        renderRightOnly();
      }
    } catch (error) {
      if (disposed || signal.aborted || seq !== tripSeq || st.tripId !== tripId) return;
      if (isPageFailure(error)) { notifyPageFailure(error); return; }
      st.detailView = 'error';
      st.sentDetail = null;
      st.showData = null;
      renderRightOnly();
    }
  }

  async function loadBoard(preferredTripId = '') {
    const seq = ++boardSeq;
    clearTimeout(pollTimer);
    st.view = 'loading';
    st.actionError = '';
    st.backfillError = '';
    st.editingRowId = '';
    st.editingDraftText = '';
    rowErrors.clear();
    failedRowDrafts.clear();
    renderAll();

    if (!linkChecked) checkLink();

    try {
      const {data: listData} = await run('trip_text.list', {}, {signal});
      if (disposed || signal.aborted || seq !== boardSeq) return;
      st.trips = Array.isArray(listData?.trips) ? listData.trips : [];
      st.summary = listData?.summary || st.summary;
      if (!st.summary?.backfill?.active) st.backfillBusy = false;

      const vis = visibleTrips();
      if (!vis.length) {
        st.tripId = '';
        st.showData = null;
        st.sentDetail = null;
        st.view = 'empty';
        renderAll();
        return;
      }

      const candidate = preferredTripId || draft.tripTextTripId || listData?.latest || vis[0].tripId;
      const targetId = vis.some(t => t.tripId === candidate) ? candidate : vis[0].tripId;
      st.tripId = targetId;
      st.view = 'list';
      st.detailView = 'loading';
      renderAll();
      await loadSelectedTrip(targetId);
      if (!disposed && seq === boardSeq) schedulePoll();
    } catch (error) {
      if (disposed || signal.aborted || seq !== boardSeq) return;
      if (isPageFailure(error)) { notifyPageFailure(error); return; }
      st.view = (error?.state === 'denied' || error?.code === 'folder_denied') ? 'denied' : 'error';
      renderAll();
    }
  }

  async function refreshAfterMutation(tripId, {keepSkipped = false} = {}) {
    if (disposed) return;
    try {
      const {data} = await run('trip_text.list', {}, {signal});
      if (disposed || signal.aborted) return;
      st.trips = Array.isArray(data?.trips) ? data.trips : st.trips;
      st.summary = data?.summary || st.summary;
      if (!st.summary?.backfill?.active) st.backfillBusy = false;
      const vis = visibleTrips();
      if (!vis.length) {
        st.view = 'empty';
        renderAll();
        return;
      }
      if (!vis.some(t => t.tripId === st.tripId)) st.tripId = vis[0].tripId;
      renderAll();
      if (st.tripId === tripId) {
        const prevSkip = st.showSkipped;
        await loadSelectedTrip(tripId, {quiet: true});
        if (!disposed && keepSkipped && st.tripId === tripId) {
          st.showSkipped = prevSkip;
          renderRightOnly();
        }
      }
      schedulePoll();
    } catch {
      if (!disposed && st.tripId === tripId) await loadSelectedTrip(tripId, {quiet: true});
    }
  }

  async function keepWithFreshDigest(tripId, rowId, initialDigest, on) {
    let digest = initialDigest;
    if (!digest) {
      const {data: freshShow} = await deskRun('trip_text.show', {tripId});
      digest = (freshShow.clips || []).flatMap(c => c.rows || []).find(r => r.rowId === rowId)?.digest || '';
    }
    if (!digest) throw Object.assign(new Error('没找到这一行'), {code: 'row_missing', told: '没找到这一行文字，请刷新后再试。'});
    try {
      return await deskRun('trip_text.keep', {tripId, rowId, digest, on}, {keepalive: true});
    } catch (error) {
      if (error?.code === 'row_changed') {
        const {data: freshShow} = await deskRun('trip_text.show', {tripId});
        const nextDigest = (freshShow.clips || []).flatMap(c => c.rows || []).find(r => r.rowId === rowId)?.digest || '';
        if (nextDigest && nextDigest !== digest) {
          return deskRun('trip_text.keep', {tripId, rowId, digest: nextDigest, on}, {keepalive: true});
        }
      }
      throw error;
    }
  }

  async function sendTripNow() {
    if (st.actionBusy || !hasDeliverOp || !st.tripId) return;
    const reqTrip = st.tripId;
    st.actionBusy = true;
    st.actionError = '';
    renderRightOnly();

    try {
      await enqueueWrite(reqTrip, async () => {
        await deliverTrip(reqTrip);
      });
      if (disposed) return;
      st.actionBusy = false;
      st.actionError = '';
      await refreshAfterMutation(reqTrip);
      showToast('传好了');
    } catch (error) {
      if (disposed) return;
      st.actionBusy = false;
      if (error?.code === 'desk_unlinked') {
        st.linkState = 'unlinked';
        renderAll();
      } else if (error?.code === 'upstream_unavailable' || error?.state === 'upstream') {
        st.linkState = 'offline';
        renderAll();
        checkLink();
      } else {
        st.actionError = toldOr(error, '没传完，再试一次');
        renderRightOnly();
      }
      notifyPageFailure(error);
    }
  }

  async function keepSkippedRow(rowId) {
    if (st.actionBusy || !hasKeepOp || !hasDeliverOp || !st.tripId || !rowId) return;
    const reqTrip = st.tripId;
    const digest = findShowRow(rowId)?.row?.digest || '';
    st.actionBusy = true;
    st.actionError = '';
    renderRightOnly();

    try {
      await enqueueWrite(reqTrip, async () => {
        await keepWithFreshDigest(reqTrip, rowId, digest, true);
        await deliverTrip(reqTrip);
      });
      if (disposed) return;
      st.actionBusy = false;
      await refreshAfterMutation(reqTrip, {keepSkipped: true});
      if (!disposed && st.tripId === reqTrip) {
        const trip = currentTrip();
        const isSent = trip ? classifyTrip(trip, st.summary, st.linkState).kind === 'sent' : false;
        const m = buildClipModels({isSent, sentDetail: st.sentDetail, showData: st.showData});
        if (!m.skippedRows.length && st.showSkipped) {
          st.showSkipped = false;
          renderRightOnly();
        }
      }
      showToast('这一行也传过去了', () => {
        undoKeepSkippedRow(reqTrip, rowId);
      });
    } catch (error) {
      if (disposed) return;
      st.actionBusy = false;
      if (error?.code === 'desk_unlinked') {
        st.linkState = 'unlinked';
        renderAll();
      } else {
        st.actionError = toldOr(error, '没传完，再试一次');
        renderRightOnly();
      }
      notifyPageFailure(error);
    }
  }

  async function undoKeepSkippedRow(reqTrip, rowId) {
    if (disposed || st.actionBusy) return;
    st.actionBusy = true;
    st.actionError = '';
    renderRightOnly();
    try {
      await enqueueWrite(reqTrip, async () => {
        await keepWithFreshDigest(reqTrip, rowId, '', false);
        try {
          await deliverTrip(reqTrip);
        } catch (err) {
          if (err?.code === 'nothing_to_send' && hasWithdrawOp) {
            await deskRun('trip_text.withdraw', {tripId: reqTrip}, {timeout: 120000});
          } else {
            throw err;
          }
        }
      });
      if (disposed) return;
      st.actionBusy = false;
      st.showSkipped = true;
      await refreshAfterMutation(reqTrip, {keepSkipped: true});
    } catch (error) {
      if (disposed) return;
      st.actionBusy = false;
      st.actionError = toldOr(error, '没撤回，再试一次');
      renderRightOnly();
      notifyPageFailure(error);
    }
  }

  async function triggerBackfill() {
    if (st.summary?.autoSend === false || st.backfillBusy || !hasBackfillOp || st.linkState !== 'ready') return;
    const prevEligible = Math.max(0, Number(st.summary?.eligibleLegacyCount) || 0);
    st.backfillBusy = true;
    st.backfillError = '';
    st.lastBackfillCount = Math.max(prevEligible, 1);
    if (st.view === 'list') renderNavOnly();
    else renderAll();

    try {
      const {data} = await deskRun('trip_text.backfill', {});
      if (disposed) return;
      const count = Array.isArray(data?.tripIds) ? data.tripIds.length : prevEligible;
      st.lastBackfillCount = Math.max(count, prevEligible, 1);
      st.summary = {
        ...st.summary,
        backfill: {
          active: Boolean(data?.active ?? true),
          batchId: data?.batchId || null,
          counts: data?.counts || {},
        },
      };
      const {data: listData} = await run('trip_text.list', {}, {signal});
      if (disposed || signal.aborted) return;
      st.trips = Array.isArray(listData?.trips) ? listData.trips : st.trips;
      st.summary = listData?.summary || st.summary;
      if (!st.summary?.backfill?.active) st.backfillBusy = false;
      const vis = visibleTrips();
      if (vis.length && st.view === 'empty') {
        st.view = 'list';
        st.tripId = vis[0].tripId;
        renderAll();
        await loadSelectedTrip(st.tripId);
      } else {
        renderAll();
      }
      schedulePoll();
    } catch (error) {
      if (disposed) return;
      st.backfillBusy = false;
      st.backfillError = toldOr(error, '没能开始补传，再试一次');
      renderAll();
      notifyPageFailure(error);
    }
  }

  function openWithdrawDialog() {
    if (!hasWithdrawOp || !st.tripId || st.actionBusy) return;
    const trip = currentTrip();
    if (!trip) return;
    const reqTrip = trip.tripId;
    const tripName = tripTitle(trip);
    ensureSignoffSheet();
    withdrawDialog?.close();
    const trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const dialog = document.createElement('dialog');
    dialog.className = 'home-askd ftr-askd';
    dialog.setAttribute('aria-labelledby', 'ftr-wd-t');
    dialog.dataset.designId = 'D8';
    dialog.innerHTML = `<h2 class="sec-title ty-secondary-page-title" id="ftr-wd-t">撤回「${esc(tripName)}」</h2>
      <p class="ty-body">策划台里这一趟的文字和小图会删掉。电脑里的视频不动，以后还能重新传。</p>
      <p class="notice is-cut ty-note" role="alert" data-wd-err hidden></p>
      <div class="acts"><button type="button" class="btn ty-body" data-wd-no autofocus>不撤了</button><button type="button" class="btn btn--pri ty-body" data-wd-yes>撤回</button></div>`;
    let busy = false;
    const errEl = dialog.querySelector('[data-wd-err]');
    const noBtn = dialog.querySelector('[data-wd-no]');
    const yesBtn = dialog.querySelector('[data-wd-yes]');
    noBtn.onclick = () => { if (!busy) dialog.close(); };
    yesBtn.onclick = async () => {
      if (busy) return;
      busy = true;
      noBtn.disabled = true;
      yesBtn.disabled = true;
      errEl.hidden = true;
      try {
        await enqueueWrite(reqTrip, async () => {
          await deskRun('trip_text.withdraw', {tripId: reqTrip}, {timeout: 120000});
        });
        if (disposed) return;
        dialog.close();
        await refreshAfterMutation(reqTrip);
      } catch (error) {
        if (disposed) return;
        busy = false;
        noBtn.disabled = false;
        yesBtn.disabled = false;
        errEl.textContent = toldOr(error, '没撤回，再试一次');
        errEl.hidden = false;
        notifyPageFailure(error);
      }
    };
    dialog.addEventListener('cancel', e => { if (busy) e.preventDefault(); });
    dialog.addEventListener('click', e => { if (!busy && isOutsideDialog(dialog, e)) dialog.close(); });
    dialog.addEventListener('close', () => {
      dialog.remove();
      if (withdrawDialog === dialog) withdrawDialog = null;
      if (trigger?.isConnected) trigger.focus({preventScroll: true});
    }, {once: true});
    document.body.append(dialog);
    withdrawDialog = dialog;
    dialog.showModal();
    noBtn.focus();
  }

  function startRowEdit(rowId) {
    if (st.actionBusy) return;
    const found = findDisplayRow(rowId);
    if (!found || !found.row.editable || found.row.skipped) return;
    if (st.editingRowId && st.editingRowId !== rowId) {
      const curTa = wrap.querySelector(`[data-edit="${CSS.escape(st.editingRowId)}"]`);
      if (curTa) commitRowEdit(st.editingRowId, curTa);
    }
    st.editingRowId = rowId;
    st.editingDraftText = failedRowDrafts.has(rowId) ? failedRowDrafts.get(rowId) : found.row.text;
    failedRowDrafts.delete(rowId);
    st.activeRowId = rowId;
    rowErrors.delete(rowId);
    renderRightOnly();
    const ta = wrap.querySelector(`[data-edit="${CSS.escape(rowId)}"]`);
    if (ta) {
      autosizeTextarea(ta);
      ta.focus();
      ta.setSelectionRange(ta.value.length, ta.value.length);
    }
  }

  function cancelRowEdit(rowId) {
    st.editingRowId = '';
    st.editingDraftText = '';
    rowErrors.delete(rowId);
    renderRightOnly();
    wrap.querySelector(`li[data-row="${CSS.escape(rowId)}"]`)?.focus({preventScroll: true});
  }

  function applyRowTextLocally(rowId, newText, freshRow = null) {
    const showMatch = findShowRow(rowId);
    if (showMatch) {
      if (freshRow) {
        const idx = showMatch.clip.rows.findIndex(r => r.rowId === rowId);
        if (idx >= 0) showMatch.clip.rows[idx] = freshRow;
      } else {
        showMatch.row.text = newText;
        showMatch.row.edited = true;
      }
    }
    if (st.sentDetail?.exists) {
      for (const dc of (st.sentDetail.clips || [])) {
        for (const l of (dc.lines || [])) {
          if (l.lineId === rowId) l.text = newText;
        }
      }
    }
  }

  async function commitRowEdit(rowId, ta, {refocusRow = false} = {}) {
    if (st.editingRowId !== rowId) return;
    const found = findShowRow(rowId);
    if (!found) {
      st.editingRowId = '';
      return;
    }
    const {row} = found;
    const raw = ta.value;
    const cleaned = raw.replace(/\s*\r?\n\s*/g, ' ').trim();
    if (!cleaned) {
      st.editingDraftText = raw;
      rowErrors.set(rowId, '写点什么');
      renderRightOnly();
      const nextTa = wrap.querySelector(`[data-edit="${CSS.escape(rowId)}"]`);
      if (nextTa) { autosizeTextarea(nextTa); nextTa.focus(); }
      return;
    }
    const displayNow = findDisplayRow(rowId)?.row?.text ?? row.text;
    if (cleaned === displayNow && cleaned === row.text) {
      st.editingRowId = '';
      st.editingDraftText = '';
      rowErrors.delete(rowId);
      renderRightOnly();
      if (refocusRow) wrap.querySelector(`li[data-row="${CSS.escape(rowId)}"]`)?.focus({preventScroll: true});
      return;
    }

    const digest = row.digest;
    const reqTrip = st.tripId;
    const oldText = row.text;
    const prevRow = {...row};
    const trip = currentTrip();
    const wasSent = Boolean(trip && classifyTrip(trip, st.summary, st.linkState).kind === 'sent' && st.sentDetail?.exists);
    const shouldRedeliver = wasSent && hasDeliverOp && st.linkState === 'ready';

    st.editingRowId = '';
    st.editingDraftText = '';
    rowErrors.delete(rowId);
    applyRowTextLocally(rowId, cleaned);
    renderRightOnly();
    if (refocusRow) wrap.querySelector(`li[data-row="${CSS.escape(rowId)}"]`)?.focus({preventScroll: true});

    const outcome = await enqueueWrite(reqTrip, async () => {
      let fixedRow = null;
      try {
        const {data} = await deskRun('trip_text.fix', {tripId: reqTrip, rowId, digest, text: cleaned}, {keepalive: true});
        fixedRow = data?.row || null;
        if (!disposed && st.tripId === reqTrip) {
          applyRowTextLocally(rowId, cleaned, fixedRow);
          renderRightOnly();
        }
      } catch (error) {
        if (disposed) return {fixed: false};
        if (st.tripId !== reqTrip) { notifyPageFailure(error); return {fixed: false}; }
        const reopenOrStash = msg => {
          if (!st.editingRowId) {
            st.editingRowId = rowId;
            st.editingDraftText = cleaned;
            rowErrors.set(rowId, msg);
            renderRightOnly();
            const nextTa = wrap.querySelector(`[data-edit="${CSS.escape(rowId)}"]`);
            if (nextTa) {
              autosizeTextarea(nextTa);
              nextTa.focus();
              nextTa.setSelectionRange(nextTa.value.length, nextTa.value.length);
            }
          } else {
            failedRowDrafts.set(rowId, cleaned);
            rowErrors.set(rowId, '没存上，点一下接着改');
            renderRightOnly();
          }
        };
        if (error?.code === 'row_changed') {
          try {
            const {data: freshShow} = await deskRun('trip_text.show', {tripId: reqTrip});
            if (disposed || st.tripId !== reqTrip) return {fixed: false};
            st.showData = freshShow;
            const freshFound = findShowRow(rowId);
            if (!freshFound) {
              renderRightOnly();
              return {fixed: false};
            }
            reopenOrStash(`这一行刚变过，现在是「${freshFound.row.text}」。要用你写的就再按一次回车`);
            return {fixed: false};
          } catch (reloadErr) {
            if (isPageFailure(reloadErr)) {
              applyRowTextLocally(rowId, oldText, prevRow);
              reopenOrStash('没存上，再试一次');
              notifyPageFailure(reloadErr);
              return {fixed: false};
            }
          }
        }
        applyRowTextLocally(rowId, oldText, prevRow);
        reopenOrStash(isPageFailure(error) ? '没存上，再试一次' : toldOr(error, '没存上，再试一次'));
        notifyPageFailure(error);
        return {fixed: false};
      }

      if (shouldRedeliver) {
        try {
          await deliverTrip(reqTrip);
          return {fixed: true, delivered: true, fixedRow};
        } catch (sendErr) {
          if (!disposed && st.tripId === reqTrip) {
            st.actionError = toldOr(sendErr, '改好了，但没传上去，再试一次');
            renderRightOnly();
          }
          notifyPageFailure(sendErr);
          return {fixed: true, delivered: false, fixedRow};
        }
      }
      return {fixed: true, delivered: false, fixedRow};
    });

    // Reload sent_detail OUTSIDE enqueueWrite so loadSelectedTrip never awaits its own queue entry.
    if (outcome?.delivered && !disposed && st.tripId === reqTrip) {
      await loadSelectedTrip(reqTrip, {quiet: true});
      if (!disposed && st.tripId === reqTrip) {
        const newDigest = outcome.fixedRow?.digest || findShowRow(rowId)?.row?.digest || '';
        showToast('改好了，已经重新传', () => {
          undoRowEdit(reqTrip, rowId, newDigest, oldText, true);
        });
      }
    }
  }

  async function undoRowEdit(reqTrip, rowId, expectedDigest, restoreText, shouldRedeliver) {
    if (disposed) return;
    const ok = await enqueueWrite(reqTrip, async () => {
      try {
        let digestToUse = expectedDigest;
        if (!digestToUse) {
          const {data: freshShow} = await deskRun('trip_text.show', {tripId: reqTrip});
          digestToUse = (freshShow.clips || []).flatMap(c => c.rows || []).find(r => r.rowId === rowId)?.digest || '';
        }
        if (!digestToUse) return false;
        await deskRun('trip_text.fix', {tripId: reqTrip, rowId, digest: digestToUse, text: restoreText}, {keepalive: true});
        if (shouldRedeliver && hasDeliverOp) {
          await deliverTrip(reqTrip);
        }
        return true;
      } catch (error) {
        if (!disposed && st.tripId === reqTrip) {
          st.actionError = toldOr(error, '没撤回，再试一次');
          renderRightOnly();
        }
        notifyPageFailure(error);
        return false;
      }
    });

    // Reload OUTSIDE enqueueWrite.
    if (ok && !disposed && st.tripId === reqTrip) {
      await loadSelectedTrip(reqTrip, {quiet: true});
    }
  }

  async function openPlayer(clipKey, rowId = '') {
    const dedup = `${clipKey}:${rowId}`;
    if (openingPlayKey === dedup) return;
    const trip = currentTrip();
    const isSent = trip ? classifyTrip(trip, st.summary, st.linkState).kind === 'sent' : false;
    const model = buildClipModels({isSent, sentDetail: st.sentDetail, showData: st.showData});
    const clip = model.clips.find(c => c.key === clipKey);
    if (!clip || !clip.canPlay || !clip.assetId) return;

    const targetRow = (rowId && clip.rows.find(r => r.rowId === rowId)) || clip.rows[0] || null;
    openingPlayKey = dedup;
    try {
      const {data} = await run('assets.show', {assetId: clip.assetId, version: clip.version}, {signal});
      if (disposed || signal.aborted) return;
      if (!data?.asset) throw new Error('missing');
      const startMs = targetRow ? Number(targetRow.startMs) || 0 : 0;
      const seg = targetRow ? {startMs: targetRow.startMs, endMs: targetRow.endMs} : null;
      const localClip = clip.localClip || {};
      const item = {
        assetId: clip.assetId,
        version: clip.version,
        title: clip.name,
        durationMs: localClip.durationMs,
        capturedAt: localClip.capturedAt,
        orientation: localClip.orientation,
        frame: localClip.frame || clip.thumb,
        kind: 'video',
        ...data.asset,
        segments: Array.isArray(data.asset.segments) ? data.asset.segments : (Array.isArray(data.segments) ? data.segments : []),
      };
      clipModal?.dispose();
      const modal = openClipView({
        item,
        items: [item],
        index: 0,
        segment: seg,
        startMs,
        ariaLabel: '看一个素材',
        hideProject: true,
        frameUrl: cur => targetRow?.frame || cur?.frame || clip.thumb,
        clipUrl: cur => cur?.clipUrl || '',
        segments: cur => Array.isArray(cur?.segments) ? cur.segments : [],
        onClose() { if (clipModal === modal) clipModal = null; },
      });
      clipModal = modal;
    } catch {
      if (disposed || signal.aborted) return;
      if (rowId) {
        rowErrors.set(rowId, '这条暂时打不开');
        renderRightOnly();
      } else {
        st.actionError = '这条暂时打不开';
        renderRightOnly();
      }
    } finally {
      if (openingPlayKey === dedup) openingPlayKey = '';
    }
  }

  wrap.addEventListener('input', e => {
    if (e.target.matches?.('[data-edit]')) {
      st.editingDraftText = e.target.value;
      autosizeTextarea(e.target);
    }
  }, {signal});

  wrap.addEventListener('click', e => {
    const t = e.target;
    const goBtn = t.closest?.('[data-go]');
    if (goBtn) { ctx.go(goBtn.dataset.go); return; }

    const stateBtn = t.closest?.('[data-state-action]');
    if (stateBtn) {
      const a = stateBtn.dataset.stateAction;
      if (a === 'settings') ctx.go('settings');
      else if (a === 'retry') loadBoard(st.tripId);
      return;
    }

    if (t.closest?.('[data-retry-trip]')) {
      loadSelectedTrip(st.tripId);
      return;
    }

    const linkBtn = t.closest?.('[data-link]');
    if (linkBtn) {
      if (!hasConnectOp) {
        ctx.go('settings');
        return;
      }
      if (connectModal && !connectModal.isClosed()) return;
      connectModal = openDeskConnect({
        signal,
        trigger: linkBtn,
        onNotPaired() {
          connectModal = null;
          ctx.go('settings');
        },
        async onConnected() {
          connectModal = null;
          if (disposed || signal.aborted) return;
          st.linkState = 'ready';
          linkChecked = true;
          await loadBoard(st.tripId);
          if (!disposed && !signal.aborted) {
            showToast('连上了，新拍的会自己传');
          }
        },
        onFailure(error) {
          connectModal = null;
          notifyPageFailure(error);
        },
        onClose() {
          connectModal = null;
        },
      });
      return;
    }

    const tripBtn = t.closest?.('[data-trip]');
    if (tripBtn) {
      const nextId = tripBtn.dataset.trip;
      if (nextId && nextId !== st.tripId) {
        if (st.editingRowId) {
          const curTa = wrap.querySelector(`[data-edit="${CSS.escape(st.editingRowId)}"]`);
          if (curTa) commitRowEdit(st.editingRowId, curTa);
        }
        st.tripId = nextId;
        renderNavOnly();
        loadSelectedTrip(nextId);
      }
      return;
    }

    if (t.closest?.('[data-backfill]')) {
      triggerBackfill();
      return;
    }

    if (t.closest?.('[data-withdraw]')) {
      openWithdrawDialog();
      return;
    }

    if (t.closest?.('[data-resend]') || t.closest?.('[data-send-now]')) {
      sendTripNow();
      return;
    }

    if (t.closest?.('[data-toggle-skip]')) {
      st.showSkipped = !st.showSkipped;
      renderRightOnly();
      return;
    }

    const keepBtn = t.closest?.('[data-keep-row]');
    if (keepBtn) {
      keepSkippedRow(keepBtn.dataset.keepRow);
      return;
    }

    const textEl = t.closest?.('[data-text]');
    if (textEl) {
      startRowEdit(textEl.dataset.text);
      return;
    }

    const playRow = t.closest?.('[data-play-row]');
    if (playRow) {
      const clipEl = playRow.closest?.('[data-clip]');
      if (clipEl) openPlayer(clipEl.dataset.clip, playRow.dataset.playRow);
      return;
    }

    const playClip = t.closest?.('[data-play-clip]');
    if (playClip) {
      openPlayer(playClip.dataset.playClip);
      return;
    }

    const undoBtn = t.closest?.('[data-toast-undo]');
    if (undoBtn && toastUndo && !toastUndoBusy) {
      toastUndoBusy = true;
      undoBtn.disabled = true;
      const fn = toastUndo;
      hideToast();
      fn();
    }
  }, {signal});

  wrap.addEventListener('keydown', e => {
    const isIme = Boolean(e.isComposing) || e.keyCode === 229;
    const editTa = e.target.closest?.('[data-edit]');
    if (editTa) {
      if (isIme) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        cancelRowEdit(editTa.dataset.edit);
        return;
      }
      if (e.key === 'Enter') {
        e.preventDefault();
        if (e.shiftKey) {
          const s = editTa.selectionStart ?? editTa.value.length;
          editTa.setRangeText(' ', s, editTa.selectionEnd ?? s, 'end');
          st.editingDraftText = editTa.value;
          autosizeTextarea(editTa);
        } else {
          commitRowEdit(editTa.dataset.edit, editTa, {refocusRow: true});
        }
      }
      return;
    }

    if (e.target.matches?.('input,select,textarea')) return;
    const rowEl = e.target.closest?.('.ftr-rows li[data-row]');
    if (!rowEl) return;
    const rows = [...wrap.querySelectorAll('.ftr-rows li[data-row]:not([hidden])')];
    const idx = rows.indexOf(rowEl);
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      const next = rows[Math.min(rows.length - 1, idx + 1)];
      if (next) {
        st.activeRowId = next.dataset.row || '';
        ensureActiveRowTarget();
        next.focus({preventScroll: false});
      }
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      const prev = rows[Math.max(0, idx - 1)];
      if (prev) {
        st.activeRowId = prev.dataset.row || '';
        ensureActiveRowTarget();
        prev.focus({preventScroll: false});
      }
    } else if (e.key === 'Enter' && !e.target.matches?.('button')) {
      e.preventDefault();
      startRowEdit(rowEl.dataset.row);
    }
  }, {signal});

  wrap.addEventListener('focusout', e => {
    const editTa = e.target.closest?.('[data-edit]');
    if (editTa) {
      const id = editTa.dataset.edit;
      setTimeout(() => {
        if (!disposed && st.editingRowId === id && document.activeElement !== editTa) {
          commitRowEdit(id, editTa);
        }
      }, 0);
    }
  }, {signal});

  const scheduleFocusReload = () => {
    if (disposed || document.visibilityState === 'hidden') return;
    if (connectModal && !connectModal.isClosed()) return;
    if (st.view !== 'list' || st.actionBusy || st.editingRowId) return;
    clearTimeout(focusReloadTimer);
    focusReloadTimer = setTimeout(() => {
      if (disposed || st.view !== 'list' || st.actionBusy || st.editingRowId) return;
      if (connectModal && !connectModal.isClosed()) return;
      if (hasDeliverOp && hasLinkOp && st.linkState !== 'ready') checkLink();
      pollBoardQuiet();
    }, 250);
  };
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') scheduleFocusReload();
  }, {signal});
  window.addEventListener('focus', scheduleFocusReload, {signal});

  loadBoard();

  return {
    dispose() {
      disposed = true;
      clearTimeout(pollTimer);
      clearTimeout(linkPollTimer);
      clearTimeout(focusReloadTimer);
      clearTimeout(toastTimer);
      clipModal?.dispose();
      clipModal = null;
      withdrawDialog?.close();
      withdrawDialog = null;
      connectModal?.close();
      connectModal = null;
      releaseStyles();
    },
  };
}

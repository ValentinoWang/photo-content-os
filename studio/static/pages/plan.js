/* 剪辑方案页面：按秒数比例时间带、四格事实条、五列逐镜表、AI 改法与底栏（S20 r2）。 */
import {run as deskRun} from '/ui/desk.js';
import {mountFrame} from '/ui/scriptframe.js';
import {chooseTrack} from '/pages/music.js';
import {createCellSave} from '/ui/cellsave.js';

const CHECK_ITEMS = ['声音', '画面', '时长', '剪点', '字幕'];
const ROW_FIELD_LABELS = {how: '怎么剪', howNote: '补充说明'};
const ROW_FIELD_ORDER = ['how', 'howNote'];
const FACT_PROPOSAL_IDS = {subtitle: 'fact-subtitle', cover: 'fact-cover'};

const ICON_IMAGE =
  '<svg class="pl-ic" viewBox="0 0 24 24" aria-hidden="true">' +
  '<rect width="18" height="18" x="3" y="3" rx="2"/>' +
  '<circle cx="9" cy="9" r="2"/>' +
  '<path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/>' +
  '</svg>';
const ICON_MUSIC =
  '<svg class="pl-ic" viewBox="0 0 24 24" aria-hidden="true">' +
  '<path d="M9 18V5l12-2v13"/>' +
  '<circle cx="6" cy="18" r="3"/>' +
  '<circle cx="18" cy="16" r="3"/>' +
  '</svg>';
const ICON_TYPE =
  '<svg class="pl-ic" viewBox="0 0 24 24" aria-hidden="true">' +
  '<path d="M4 7V5a1 1 0 0 1 1-1h14a1 1 0 0 1 1 1v2M9 20h6M12 4v16"/>' +
  '</svg>';
const ICON_CHECK =
  '<svg class="pl-ic" viewBox="0 0 24 24" aria-hidden="true">' +
  '<path d="M20 6 9 17l-5-5"/>' +
  '</svg>';

const PLAN_CSS = `
.sf-root .pl-ic,.pl-checks-list .pl-ic{width:18px;height:18px;flex:0 0 auto;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.sf-root .pl-wrap{display:grid;gap:16px;min-width:0}
.sf-root .pl-wrap [hidden]{display:none!important}
.sf-root .pl-bar{padding:12px 12px 8px;border-radius:16px;background:var(--media-bg);min-width:0}
.sf-root .pl-segs,.sf-root .pl-ticks{display:flex;gap:3px}
.sf-root button.pl-seg{position:relative;flex:var(--pl-w) 1 0;min-width:0;height:74px;border-radius:7px;overflow:hidden;background:color-mix(in srgb,var(--media-bg) 92%,var(--media-muted));color:var(--on-ac);display:block;padding:0;border:0;text-align:left}
.sf-root button.pl-seg img.pl-thumb{width:100%;height:100%;object-fit:cover;display:block}
.sf-root button.pl-seg:not([aria-pressed=true]) img.pl-thumb{opacity:.62}
.sf-root button.pl-seg[aria-pressed=true]{outline:2px solid var(--hi);outline-offset:1px;z-index:1}
.sf-root .pl-num{position:absolute;left:6px;top:6px;display:grid;place-items:center;width:20px;height:20px;border-radius:6px;background:color-mix(in srgb,var(--media-bg) 72%,transparent);color:var(--on-ac);z-index:1}
.sf-root button.pl-seg.pl-lack{display:grid;place-items:center;color:var(--warn-line);background:repeating-linear-gradient(135deg,color-mix(in srgb,var(--warn-line) 26%,transparent) 0 6px,transparent 6px 13px)}
.sf-root button.pl-seg.pl-lack .pl-ic{width:18px;height:18px;color:var(--warn-line)}
.sf-root .pl-thumb-bad{display:grid;place-items:center;width:100%;height:100%;padding:0 4px 0 28px;background:color-mix(in srgb,var(--media-bg) 76%,var(--media-ink));color:var(--media-muted);text-align:center;line-height:1.2}
.sf-root .pl-ticks{position:relative;margin-top:6px}
.sf-root .pl-tick{flex:var(--pl-w) 1 0;min-width:0;color:var(--media-muted);white-space:nowrap}
.sf-root .pl-end{position:absolute;right:0;flex:none;color:var(--media-muted);white-space:nowrap}
.sf-root .pl-facts{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));overflow:hidden}
.sf-root .pl-fact{min-width:0;display:grid;align-content:start}
.sf-root .pl-fact+.pl-fact{border-left:1px solid var(--rule)}
.sf-root .pl-fact.pl-fact-aion{background:color-mix(in srgb,var(--ok-bg) 45%,var(--panel))}
.sf-root button.pl-fact-btn{display:grid;gap:6px;align-content:start;width:100%;padding:14px 18px 16px;text-align:left;background:none;border:0;color:inherit;cursor:pointer}
.sf-root .pl-fact-lbl{display:flex;align-items:center;gap:6px;color:var(--ink-3)}
.sf-root .pl-fact-lbl .pl-ic{width:15px;height:15px}
.sf-root .pl-fact-val{color:var(--ink);overflow-wrap:anywhere}
.sf-root .pl-fact-val u{text-decoration:underline;text-decoration-color:var(--ok);text-decoration-thickness:2px;text-underline-offset:5px}
.sf-root .pl-fact-warn{color:var(--warn-ink)}
.sf-root .pl-fact-edit{display:grid;gap:6px;padding:12px 14px 14px}
.sf-root .pl-fact-input{width:100%;min-height:38px;padding:6px 10px;border:1px solid var(--ac-2);border-radius:var(--r-sm);background:var(--panel);color:var(--ink);font-family:var(--f-ui);font-size:var(--ty-body-size);font-weight:var(--ty-body-weight);line-height:var(--ty-body-lh)}
.sf-root .pl-fact-ai{display:grid;gap:6px;padding:0 18px 14px}
.sf-root .pl-fact-ai-acts{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.sf-root .pl-fact-msg-host{padding:0 18px 12px}
.sf-root .pl-fact-msg-host:empty{display:none}
.sf-root .pl-table{padding-bottom:6px;overflow:hidden}
.sf-root .pl-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px 16px;padding:18px 20px 14px}
.sf-root .pl-head h2{margin:0}
.sf-root .pl-head .ty-note{margin-top:3px;color:var(--ink-3)}
.sf-root .pl-plan-note,.sf-root .pl-unread{margin:4px 0 0;color:var(--warn-ink)}
.sf-root .pl-cols,.sf-root .pl-row{display:grid;grid-template-columns:104px minmax(0,1.15fr) minmax(0,1.25fr) minmax(0,.8fr) 92px;gap:0 20px;padding:0 20px}
.sf-root .pl-cols{padding-bottom:8px;color:var(--ink-3)}
.sf-root .pl-cols small{color:var(--ink-3)}
.sf-root .pl-list{list-style:none;margin:0;padding:0}
.sf-root .pl-row{align-items:start;padding-top:12px;padding-bottom:12px;border-top:1px solid var(--rule);transition:background-color .15s}
.sf-root .pl-row.pl-on{background:var(--ac-bg)}
.sf-root .pl-row.pl-lack-row:not(.pl-on){background:var(--warn-bg)}
.sf-root .pl-row.pl-aion:not(.pl-on){background:color-mix(in srgb,var(--ok-bg) 45%,var(--panel))}
.sf-root .pl-no{min-width:0}
.sf-root .pl-start{display:block;color:var(--ink)}
.sf-root .pl-meta{margin-top:2px;color:var(--ink-3)}
.sf-root .pl-diff{margin-top:3px;color:var(--warn-ink)}
.sf-root .pl-cut{min-width:0;display:grid;gap:2px}
.sf-root .pl-cut-field{min-width:0;display:grid;gap:2px}
.sf-root .pl-cut-field>[data-pl-msg-host]:empty{display:none}
.sf-root .pl-how,.sf-root .pl-note{margin:-1px -4px;padding:1px 4px;border-radius:6px;outline:none;word-break:break-word;min-height:1.4em}
.sf-root .pl-how{color:var(--ink)}
.sf-root .pl-note{color:var(--ink-3)}
.sf-root .pl-how u,.sf-root .pl-note u{text-decoration:underline;text-decoration-color:var(--ok);text-decoration-thickness:2px;text-underline-offset:5px}
.sf-root .pl-how[contenteditable="plaintext-only"],.sf-root .pl-note[contenteditable="plaintext-only"]{cursor:text}
.sf-root .pl-how[contenteditable="plaintext-only"]:focus,.sf-root .pl-note[contenteditable="plaintext-only"]:focus{background:var(--panel);box-shadow:inset 0 0 0 1px var(--ac-2)}
.sf-root .pl-how:empty::before,.sf-root .pl-note:empty::before{content:attr(data-placeholder);color:var(--ink-4)}
.sf-root button.pl-cell-link{display:grid;gap:2px;text-align:left;width:100%;padding:0;margin:0;background:none;border:0;color:inherit;cursor:pointer;min-width:0}
.sf-root .pl-screen{margin:0;color:var(--ink);overflow-wrap:anywhere}
.sf-root .pl-sub{margin:0;color:var(--ink-3);overflow-wrap:anywhere}
.sf-root .pl-sound{margin:0;color:var(--ink);overflow-wrap:anywhere}
.sf-root .pl-asset{display:flex;justify-content:flex-start;min-width:0}
.sf-root .pl-asset>.btn{width:100%;margin-top:2px}
.sf-root .pl-has{display:inline-flex;align-items:center;gap:5px;margin-top:2px;color:var(--ok-ink);white-space:nowrap}
.sf-root .pl-has .pl-ic{width:15px;height:15px}
.sf-root .pl-ai-meta{display:grid;gap:4px;margin-top:4px;justify-items:start}
.sf-root button.pl-ai-orig{justify-self:start;margin:0 0 0 -8px}
.sf-root .pl-ai-was-box{display:grid;gap:4px;width:100%;padding:6px 8px;border-radius:8px;background:var(--panel-2);color:var(--ink-3)}
.sf-root .pl-ai-was{margin:0;color:var(--ink-3);overflow-wrap:anywhere}
.sf-root .pl-ai-note{margin:0;color:var(--warn-ink);overflow-wrap:anywhere}
.sf-root .pl-ai-acts{grid-column:2/-1;justify-self:end;display:flex;gap:6px;margin-top:8px}
.sf-root .pl-cell-msg{display:grid;gap:4px;margin-top:4px;padding:6px 8px;border-radius:8px;background:var(--warn-bg);color:var(--warn-ink);overflow-wrap:anywhere}
.sf-root .pl-cell-msg p{margin:0}
.sf-root .pl-cell-msg-saving{background:var(--panel-2);color:var(--ink-3)}
.sf-root .pl-cell-msg-acts{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.sf-root button.pl-link{padding:0;min-height:auto;background:none;border:0;color:var(--ac-soft);text-decoration:underline;text-underline-offset:3px;cursor:pointer}
.sf-root .pl-dock{display:flex;align-items:center;gap:8px;padding:10px 12px 10px 20px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-float),inset 0 0 0 1px var(--rule)}
.sf-root .pl-dock-txt{flex:1;min-width:0}
.sf-root .pl-dock-txt .ty-note{margin-top:1px;color:var(--ink-3)}
.sf-root .pl-dock-acts{display:flex;align-items:center;gap:8px;flex:none}
.sf-root .pl-dock .btn{min-height:42px}
.sf-root .pl-dock .btn.pri{padding:9px 20px}
dialog.pl-modal{width:min(440px,calc(100vw - 32px));max-height:100dvh;padding:22px 24px;border:0;border-radius:18px;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal)}
dialog.pl-modal::backdrop{background:var(--scrim)}
dialog.pl-modal h2{margin:0 0 6px}
dialog.pl-modal .pl-modal-sub{margin:0 0 14px;color:var(--ink-3)}
.pl-checks-list{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.pl-checks-list li{display:flex;align-items:center;gap:8px;padding:9px 12px;border-radius:var(--r-md);background:var(--panel-2);color:var(--ink)}
.pl-checks-list .pl-ic{width:16px;height:16px;color:var(--ok)}
.pl-modal-acts{display:flex;justify-content:flex-end;margin-top:16px}
@media (hover:hover){
  .sf-root button.pl-fact-btn:hover{background:var(--panel-2)}
  .sf-root button.pl-cell-link:hover .pl-screen,.sf-root button.pl-cell-link:hover .pl-sound{color:var(--ac-soft)}
  .sf-root .pl-how[contenteditable="plaintext-only"]:hover,.sf-root .pl-note[contenteditable="plaintext-only"]:hover{background:var(--panel-2)}
}
@media (max-width:760px){
  .sf-root .pl-bar{margin:0 -16px;padding:12px 0 8px 16px;border-radius:0;overflow-x:auto;scrollbar-width:none}
  .sf-root .pl-bar::-webkit-scrollbar{display:none}
  .sf-root .pl-segs,.sf-root .pl-ticks{width:660px;padding-right:16px}
  .sf-root .pl-end{right:16px}
  .sf-root .pl-facts{grid-template-columns:repeat(2,minmax(0,1fr))}
  .sf-root .pl-fact:nth-child(3){border-left:0}
  .sf-root .pl-fact:nth-child(n+3){border-top:1px solid var(--rule)}
  .sf-root button.pl-fact-btn{padding:13px 16px}
  .sf-root .pl-fact-ai{padding:0 16px 12px}
  .sf-root .pl-fact-msg-host{padding:0 16px 12px}
  .sf-root .pl-cols{display:none}
  .sf-root .pl-head{padding:16px}
  .sf-root .pl-row{grid-template-columns:minmax(0,1fr) auto;gap:8px 12px;padding:14px 16px}
  .sf-root .pl-no{grid-column:1/-1;display:flex;align-items:baseline;flex-wrap:wrap;gap:2px 8px}
  .sf-root .pl-cut,.sf-root .pl-screen-cell{grid-column:1/-1}
  .sf-root .pl-sound-cell{color:var(--ink-3)}
  .sf-root .pl-sound-cell .pl-sound{color:var(--ink-3)}
  .sf-root .pl-sound-cell button.pl-cell-link{position:relative}
  .sf-root .pl-sound-cell button.pl-cell-link::after{content:"";position:absolute;left:0;right:0;top:-7px;bottom:-13px}
  .sf-root .pl-asset{justify-content:flex-end}
  .sf-root .pl-asset>.btn{width:auto}
  .sf-root .pl-ai-acts{grid-column:1/-1;position:relative;z-index:1}
  .sf-root .pl-dock{flex-wrap:wrap;gap:8px;padding:10px;border-radius:20px}
  .sf-root .pl-dock-txt{flex:1 1 100%;padding:0 4px}
  .sf-root .pl-dock-acts{flex:1 1 100%;display:flex;gap:8px}
  .sf-root .pl-dock .btn{flex:1;padding:8px 10px}
}
@media (prefers-reduced-motion:reduce){
  .sf-root .pl-row{transition:none}
}
`;

function ensureStyles() {
  if (typeof document === 'undefined') return;
  if (document.adoptedStyleSheets) {
    if (document.adoptedStyleSheets.some(s => s._plSheet)) return;
    try {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(PLAN_CSS);
      sheet._plSheet = true;
      document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
      return;
    } catch { /* fallback below */ }
  }
  if (!document.querySelector('style[data-pl-style]')) {
    const style = document.createElement('style');
    style.setAttribute('data-pl-style', '');
    style.textContent = PLAN_CSS;
    document.head.append(style);
  }
}

function el(tag, cls = '', text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function iconNode(svg) {
  const wrap = document.createElement('span');
  wrap.innerHTML = svg;
  return wrap.firstElementChild;
}

function formatClock(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${mins}:${String(secs).padStart(2, '0')}`;
}

function formatSecLabel(seconds) {
  const num = Number(seconds);
  if (!Number.isFinite(num)) return '0.0';
  return num.toFixed(1);
}

function appendRuns(node, runs, fallbackText) {
  node.replaceChildren();
  if (Array.isArray(runs) && runs.length) {
    for (const part of runs) {
      if (part?.new) {
        const u = document.createElement('u');
        u.textContent = String(part.t ?? '');
        node.append(u);
      } else {
        node.append(document.createTextNode(String(part?.t ?? '')));
      }
    }
    return;
  }
  node.textContent = String(fallbackText ?? '');
}

function planErrorText(error) {
  const status = Number(error?.status ?? 0);
  const code = String(error?.code || '');
  if (code === 'upstream_owned' || status === 423) return '文字在策划台改，这里不能改';
  if (code === 'block_locked') return '这一处已锁住，不能改';
  if (code === 'shot_not_found' || code === 'row_not_found' || status === 404) return '这一镜已经不在了，你的字先留着';
  if (code === 'fact_read_only') return '这一格是自动算的，不能改';
  if (code === 'invalid_parameters' || status === 422) return '写得太长或格式不对，改短一点再试';
  if (code === 'denied' || status === 403) return '没有改动这一处的权限';
  if (code === 'version_conflict') return '这一格刚在别处改过，重新读回来再存';
  return '没存上，你的字还在格子里';
}

function thumbKey(asset) {
  if (!asset?.assetId) return '';
  return `${asset.assetId}@${asset.version ?? 1}`;
}

function rowCellKey(shotId, field) {
  return `${shotId}:${field}`;
}

function factCellKey(factName) {
  return `fact:${factName}`;
}

function parseCellKey(key) {
  const idx = key.indexOf(':');
  if (idx < 0) return {shotId: key, field: 'howNote'};
  const left = key.slice(0, idx);
  const right = key.slice(idx + 1);
  if (left === 'fact') {
    return {fact: right, field: right === 'music' ? 'trackId' : 'text'};
  }
  return {shotId: left, field: right};
}

function proposalFieldsMap(target) {
  const fields = target?.proposal?.fields;
  if (!fields || typeof fields !== 'object' || Array.isArray(fields)) return null;
  const hasAny = Object.values(fields).some(v => v && typeof v === 'object');
  return hasAny ? fields : null;
}

function musicDisplay(music) {
  if (!music || typeof music !== 'object') {
    return {text: '还没选音乐，点这里挑一首', warn: false};
  }
  const state = music.state || 'none';
  const title = String(music.title || '').trim();
  const note = String(music.text || '').trim();
  if (state === 'ok') {
    if (title && note && note.includes(title)) return {text: note, warn: false};
    return {text: title || note || '已选音乐', warn: false};
  }
  if (state === 'missing') {
    return {text: '选过的歌不在库里了，点这里重选', warn: true};
  }
  if (state === 'unreadable') {
    return {text: '音乐库没读到，点这里再试', warn: true};
  }
  return {text: note || '还没选音乐，点这里挑一首', warn: false};
}

function safeImageSrc(src) {
  if (typeof src !== 'string' || !src.trim()) return null;
  if (/^data:image\/(jpeg|png|webp);base64,/.test(src)) return src;
  if (/^https?:\/\//i.test(src) || /^\/(?![\\/])/.test(src)) return src;
  return null;
}

function stripUnderlineNodes(root) {
  root.querySelectorAll('u').forEach(u => {
    u.replaceWith(document.createTextNode(u.textContent || ''));
  });
  root.normalize();
}

export async function mount(ctx) {
  ensureStyles();
  const draftBag = ctx.draft && typeof ctx.draft === 'object' ? ctx.draft : (ctx.draft = {});
  const projectId = ctx.projectId;

  let sheet = null;
  let plan = null;
  let planVersion = 0;
  let disposed = false;
  let selectedShotId = typeof draftBag.planSelectedShotId === 'string' ? draftBag.planSelectedShotId : null;
  let editingFact = null;
  let autoOpenedAi = false;
  let musicPickAccepted = false;
  let frame = null;

  const thumbs = new Map();
  const inflightThumbs = new Set();
  const shownOldIds = new Set();       // row.id or fact key
  const dismissedTargets = new Set();  // `${askId}:${targetId}`
  const activeUseIds = new Set();      // row.id or 'fact-subtitle' / 'fact-cover'

  function canEditPlan() {
    if (!sheet?.canEdit) return true;
    return sheet.canEdit.plan !== false;
  }

  function rows() {
    return Array.isArray(plan?.rows) ? plan.rows : [];
  }

  function findRow(shotId) {
    return rows().find(r => r.id === shotId) || null;
  }

  function proposalKey(askId, targetId) {
    return `${askId || ''}:${targetId}`;
  }

  function activeRowProposal(row) {
    if (!row?.proposal) return null;
    const fields = proposalFieldsMap(row);
    if (!fields) return null;
    if (dismissedTargets.has(proposalKey(row.proposal.askId, row.id))) return null;
    return {...row.proposal, fields};
  }

  function activeFactProposal(factKey) {
    const fact = plan?.facts?.[factKey];
    if (!fact?.proposal) return null;
    const fields = proposalFieldsMap(fact);
    if (!fields?.text) return null;
    const targetId = FACT_PROPOSAL_IDS[factKey];
    if (targetId && dismissedTargets.has(proposalKey(fact.proposal.askId, targetId))) return null;
    return {...fact.proposal, fields};
  }

  function getServerCellValue(key) {
    if (!plan) return undefined;
    const parsed = parseCellKey(key);
    if (parsed.fact) {
      const fact = plan.facts?.[parsed.fact];
      if (!fact) return undefined;
      if (parsed.fact === 'music') return fact.trackId ?? null;
      return String(fact.text ?? '');
    }
    const row = findRow(parsed.shotId);
    if (!row) return undefined;
    return String(row[parsed.field] ?? '');
  }

  function clearMusicPickerIfSettled() {
    if (!musicPickAccepted) return;
    const pickerResult = draftBag.musicPickerResult;
    if (!pickerResult || typeof pickerResult !== 'object') return;
    if (pickerResult.cancelled) {
      delete draftBag.musicPickerResult;
      return;
    }
    const key = factCellKey('music');
    if (cells.value(key) === undefined && cells.state(key) === null) {
      delete draftBag.musicPickerResult;
    }
  }

  function buildCellMsgEl(key) {
    const st = cells.state(key);
    if (!st) return null;
    const box = el('div', st.kind === 'saving' ? 'pl-cell-msg pl-cell-msg-saving ty-note' : 'pl-cell-msg ty-note');
    box.dataset.plCellMsg = key;
    box.setAttribute('role', st.kind === 'saving' ? 'status' : 'alert');
    box.append(el('p', '', st.text || ''));
    if (st.kind === 'taken') {
      const acts = el('div', 'pl-cell-msg-acts');
      const mineBtn = el('button', 'pl-link ty-note', '用我的');
      mineBtn.type = 'button';
      mineBtn.dataset.plKeep = 'mine';
      mineBtn.addEventListener('click', () => cells.keep(key, 'mine'));
      const theirsBtn = el('button', 'pl-link ty-note', '用那边的');
      theirsBtn.type = 'button';
      theirsBtn.dataset.plKeep = 'theirs';
      theirsBtn.addEventListener('click', () => cells.keep(key, 'theirs'));
      acts.append(mineBtn, theirsBtn);
      box.append(acts);
    }
    return box;
  }

  function updateCellUI(key) {
    if (disposed) return;
    const parsed = parseCellKey(key);
    if (parsed.fact === 'music') {
      clearMusicPickerIfSettled();
    }
    if (parsed.fact) {
      const slot = factEls[parsed.fact];
      if (!slot) return;
      slot.msgHost.replaceChildren();
      const msg = buildCellMsgEl(key);
      if (msg) slot.msgHost.append(msg);
      if (editingFact !== parsed.fact && parsed.fact !== 'music') {
        const unsaved = cells.value(key);
        const srvText = String(plan?.facts?.[parsed.fact]?.text ?? '');
        const prop = activeFactProposal(parsed.fact);
        if (unsaved !== undefined) {
          slot.val.textContent = String(unsaved) || (canEditPlan() ? '点这里写一句' : '没写');
        } else if (prop?.fields?.text) {
          appendRuns(slot.val, prop.fields.text.runs, prop.fields.text.text);
        } else {
          slot.val.textContent = srvText || (canEditPlan() ? '点这里写一句' : '没写');
        }
      }
      return;
    }

    const li = rowList.querySelector(`.pl-row[data-pl-row="${CSS.escape(parsed.shotId)}"]`);
    if (!li) return;
    const msgHost = li.querySelector(`[data-pl-msg-host="${CSS.escape(key)}"]`);
    if (msgHost) {
      msgHost.replaceChildren();
      const msg = buildCellMsgEl(key);
      if (msg) msgHost.append(msg);
    }
    const fieldEl = li.querySelector(`[data-pl-field="${CSS.escape(parsed.field)}"]`);
    const row = findRow(parsed.shotId);
    if (fieldEl && row && document.activeElement !== fieldEl) {
      const unsaved = cells.value(key);
      if (unsaved !== undefined) {
        fieldEl.textContent = String(unsaved);
      } else {
        const prop = activeRowProposal(row);
        const pf = prop?.fields?.[parsed.field];
        if (pf) {
          appendRuns(fieldEl, pf.runs, pf.text);
        } else {
          fieldEl.textContent = String(row[parsed.field] ?? '');
        }
      }
    }
  }

  function applyPlanData(nextPlan) {
    plan = nextPlan;
    if (Number(nextPlan?.version) > 0) {
      planVersion = Number(nextPlan.version);
    }
    if (sheet) {
      sheet.plan = nextPlan;
      if (nextPlan.version != null) sheet.version = nextPlan.version;
      if (sheet.tabs?.plan && nextPlan.seconds != null) sheet.tabs.plan.seconds = nextPlan.seconds;
    }
    if (!disposed) {
      updateAll();
    }
  }

  const cells = createCellSave({
    op: 'script.row',
    run: deskRun,
    payload: (key, value) => {
      const parsed = parseCellKey(key);
      if (parsed.fact) {
        return {projectId, fact: parsed.fact, change: {[parsed.field]: value}};
      }
      return {projectId, shotId: parsed.shotId, change: {[parsed.field]: value}};
    },
    version: () => planVersion,
    serverValue: getServerCellValue,
    reread: async () => {
      const res = await deskRun('script.show', {projectId, page: 'plan'});
      const data = res?.data ?? res;
      if (data?.plan && Array.isArray(data.plan.rows)) {
        sheet = data;
        applyPlanData(data.plan);
      }
    },
    onData: data => {
      if (disposed) return false;
      if (data && Array.isArray(data.rows)) {
        applyPlanData(data);
        return true;
      }
      return false;
    },
    store: draftBag,
    storeKey: 'planCells',
    onChange: key => updateCellUI(key),
    errorText: planErrorText,
  });

  // Override error headline inside .sf-state so plan always shows exact copy
  const stateObserver = new MutationObserver(() => {
    const errHeading = ctx.root.querySelector('.sf-state [data-design-state="error"] strong');
    if (errHeading && errHeading.textContent !== '剪辑方案没读到，上一版还在') {
      errHeading.textContent = '剪辑方案没读到，上一版还在';
    }
  });
  stateObserver.observe(ctx.root, {childList: true, subtree: true});

  // Main DOM tree (stay hidden until real plan data loads)
  const wrap = el('div', 'pl-wrap');
  wrap.hidden = true;

  // 1) Timeline bar
  const bar = el('section', 'pl-bar');
  bar.dataset.designId = 'plan-bar';
  bar.dataset.designComponent = 'planbar';
  const segsWrap = el('div', 'pl-segs');
  const ticksWrap = el('div', 'pl-ticks');
  ticksWrap.setAttribute('aria-hidden', 'true');
  bar.append(segsWrap, ticksWrap);

  // 2) Four-cell facts strip
  const factsList = el('ul', 'box pl-facts');
  factsList.dataset.designId = 'plan-facts';
  factsList.dataset.designComponent = 'factstrip';

  const factEls = {};
  for (const [key, label, svg] of [
    ['music', '音乐', ICON_MUSIC],
    ['subtitle', '字幕', ICON_TYPE],
    ['cover', '封面', ICON_IMAGE],
    ['checks', '出片前检查', ICON_CHECK],
  ]) {
    const li = el('li', 'pl-fact');
    li.dataset.plFact = key;
    const btn = el('button', 'pl-fact-btn');
    btn.type = 'button';
    const lbl = el('span', 'ty-label pl-fact-lbl');
    lbl.append(iconNode(svg), el('span', '', label));
    const val = el('span', 'ty-body pl-fact-val', '');
    btn.append(lbl, val);
    li.append(btn);

    const aiBox = el('div', 'pl-fact-ai');
    aiBox.hidden = true;
    li.append(aiBox);

    const msgHost = el('div', 'pl-fact-msg-host');
    msgHost.dataset.plMsgHost = factCellKey(key);
    li.append(msgHost);

    btn.addEventListener('click', () => onFactClick(key, btn));
    factEls[key] = {li, btn, val, aiBox, msgHost, label, svg};
    factsList.append(li);
  }

  // 3) Shot table
  const tableBox = el('section', 'box pl-table');
  tableBox.dataset.designId = 'plan-table';
  tableBox.dataset.designComponent = 'plantable';

  const tableHead = el('header', 'pl-head');
  const headLeft = document.createElement('div');
  headLeft.append(el('h2', 'ty-secondary-page-title', '一镜一镜怎么剪'));
  headLeft.append(el('small', 'pp ty-note', '跟着分镜走，分镜换了这里自动跟上'));
  const planNoteEl = el('small', 'pp ty-note pl-plan-note', '');
  planNoteEl.hidden = true;
  const unreadEl = el('small', 'pp ty-note pl-unread', '');
  unreadEl.hidden = true;
  headLeft.append(planNoteEl, unreadEl);

  const regenBtn = el('button', 'btn ty-note sm', '重新生成');
  regenBtn.type = 'button';
  regenBtn.setAttribute('data-pl-regen', '');
  regenBtn.addEventListener('click', () => {
    const toggle = ctx.root.querySelector('[data-aux]');
    if (toggle && toggle.getAttribute('aria-expanded') === 'false') {
      toggle.click();
    }
    const aiInput = ctx.root.querySelector('.aitell textarea');
    if (aiInput) aiInput.focus();
    frame?.say('说说想要什么节奏，AI 一键改好');
  });
  tableHead.append(headLeft, regenBtn);

  const colsHead = el('div', 'pl-cols');
  colsHead.setAttribute('aria-hidden', 'true');
  for (const name of ['从哪开始', '怎么剪', '屏幕字和字幕', '声音', '素材']) {
    colsHead.append(el('small', 'ty-label', name));
  }

  const rowList = el('ol', 'pl-list');
  tableBox.append(tableHead, colsHead, rowList);

  wrap.append(bar, factsList, tableBox);

  // 4) Bottom dock (stay hidden until real plan data loads)
  const dockBar = el('div', 'pl-dock');
  dockBar.hidden = true;
  dockBar.dataset.designId = 'plan-bar-go';
  dockBar.dataset.designComponent = 'actionbar';
  const dockTxt = el('div', 'pl-dock-txt');
  const dockTitle = el('b', 'ty-row-title', '');
  const dockSub = el('small', 'pp ty-note', '');
  dockTxt.append(dockTitle, dockSub);

  const dockActs = el('div', 'pl-dock-acts');
  const directBtn = el('button', 'btn ty-body', '不拍了，直接出片');
  directBtn.type = 'button';
  directBtn.setAttribute('data-pl-go', 'direct');
  directBtn.addEventListener('click', () => leaveTo('direct'));

  const relayBtn = el('button', 'btn ty-row-title pri', '放进录好的原片');
  relayBtn.type = 'button';
  relayBtn.setAttribute('data-pl-go', 'relay');
  relayBtn.addEventListener('click', () => leaveTo('relay'));

  dockActs.append(directBtn, relayBtn);
  dockBar.append(dockTxt, dockActs);

  function flushActiveCell() {
    if (disposed) return;
    const active = typeof document !== 'undefined' ? document.activeElement : null;
    if (!active || !wrap.contains(active)) return;
    if (active.classList.contains('pl-fact-input')) {
      const editBox = active.closest('[data-pl-fact-edit]');
      const factKey = editBox?.dataset?.plFactEdit;
      if (factKey === 'subtitle' || factKey === 'cover') {
        if (active.dataset?.plProposed === '1' && active.dataset?.plTyped !== '1') return;
        const nextText = String(active.value || '').trim();
        const origProp = activeFactProposal(factKey);
        if (origProp?.fields?.text && active.dataset?.plTyped === '1') {
          dismissedTargets.add(proposalKey(origProp.askId, FACT_PROPOSAL_IDS[factKey]));
        }
        cells.set(factCellKey(factKey), nextText);
      }
      return;
    }
    const field = active.dataset?.plField;
    const li = active.closest('.pl-row[data-pl-row]');
    const shotId = li?.dataset?.plRow;
    if (!field || !shotId) return;
    if (active.dataset?.plProposed === '1' && active.dataset?.plTyped !== '1') return;
    const raw = String(active.textContent || '');
    const cleaned = field === 'how' ? raw.replace(/[\r\n]+/g, ' ').trim() : raw.trim();
    cells.set(rowCellKey(shotId, field), cleaned);
  }

  function leaveTo(target, params = {}) {
    if (selectedShotId) draftBag.planSelectedShotId = selectedShotId;
    flushActiveCell();
    void cells.flush({keepalive: true});
    ctx.go?.(target, params);
  }

  function goToBoard(shotId) {
    leaveTo('board', {draft: {boardSelectedShotId: shotId, shotId}});
  }

  function selectShot(shotId, {scroll = false, focus = false} = {}) {
    const list = rows();
    if (!list.length) return;
    const exists = list.some(r => r.id === shotId);
    const nextId = exists ? shotId : list[0].id;
    selectedShotId = nextId;
    draftBag.planSelectedShotId = nextId;

    segsWrap.querySelectorAll('.pl-seg').forEach(btn => {
      const on = btn.dataset.plPick === nextId;
      btn.setAttribute('aria-pressed', String(on));
      if (on && focus) btn.focus({preventScroll: true});
    });
    let targetRow = null;
    rowList.querySelectorAll('.pl-row').forEach(li => {
      const on = li.dataset.plRow === nextId;
      li.classList.toggle('pl-on', on);
      if (on) targetRow = li;
    });
    if (scroll && targetRow) {
      const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
      targetRow.scrollIntoView({block: 'nearest', behavior: reduced ? 'auto' : 'smooth'});
    }
  }

  function openChecksDialog(trigger) {
    const checks = plan?.facts?.checks || {};
    const dialog = document.createElement('dialog');
    dialog.className = 'pl-modal';
    dialog.setAttribute('aria-label', '出片前检查');
    dialog.append(el('h2', 'ty-secondary-page-title', '出片前检查'));
    dialog.append(el('p', 'ty-note pl-modal-sub', checks.text || '出片时自动查'));
    if (Number(checks.count) === CHECK_ITEMS.length) {
      const ul = el('ul', 'pl-checks-list');
      for (const name of CHECK_ITEMS) {
        const li = el('li', 'ty-body');
        li.append(iconNode(ICON_CHECK), el('span', '', name));
        ul.append(li);
      }
      dialog.append(ul);
    }
    const acts = el('div', 'pl-modal-acts');
    const closeBtn = el('button', 'btn ty-body', '知道了');
    closeBtn.type = 'button';
    closeBtn.setAttribute('data-pl-close', '');
    closeBtn.addEventListener('click', () => dialog.close());
    acts.append(closeBtn);
    dialog.append(acts);
    dialog.addEventListener('close', () => {
      dialog.remove();
      if (trigger?.isConnected) trigger.focus({preventScroll: true});
    }, {once: true});
    document.body.append(dialog);
    dialog.showModal();
  }

  function startFactInlineEdit(key) {
    if (!canEditPlan() || editingFact === key) return;
    const slot = factEls[key];
    if (!slot) return;
    editingFact = key;
    const cellKey = factCellKey(key);
    const unsaved = cells.value(cellKey);
    const prop = activeFactProposal(key);
    const initialText = unsaved !== undefined
      ? String(unsaved)
      : (prop?.fields?.text ? String(prop.fields.text.text ?? '') : String(plan?.facts?.[key]?.text || ''));
    slot.btn.hidden = true;
    slot.aiBox.hidden = true;

    const editBox = el('div', 'pl-fact-edit');
    editBox.dataset.plFactEdit = key;
    const lbl = el('span', 'ty-label pl-fact-lbl');
    lbl.append(iconNode(slot.svg), el('span', '', slot.label));
    const input = el('input', 'pl-fact-input');
    input.type = 'text';
    input.value = initialText;
    input.dataset.plProposed = prop ? '1' : '0';
    input.dataset.plTyped = '0';
    input.setAttribute('aria-label', slot.label);
    editBox.append(lbl, input);
    slot.li.insertBefore(editBox, slot.aiBox);
    input.focus();
    input.select();

    let typed = false;
    input.addEventListener('input', () => {
      typed = true;
      input.dataset.plTyped = '1';
    });

    let finished = false;
    const finish = (save) => {
      if (finished) return;
      finished = true;
      const nextText = input.value.trim();
      editBox.remove();
      slot.btn.hidden = false;
      editingFact = null;
      const shouldSave = save && (
        typed
        || (!prop && nextText !== String(plan?.facts?.[key]?.text || '').trim())
        || (unsaved !== undefined && nextText !== String(unsaved).trim())
      );
      if (shouldSave) {
        if (prop && typed) {
          dismissedTargets.add(proposalKey(prop.askId, FACT_PROPOSAL_IDS[key]));
        }
        cells.set(cellKey, nextText);
      }
      updateFacts();
    };

    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        finish(true);
      } else if (event.key === 'Escape') {
        event.preventDefault();
        finish(false);
      }
    });
    input.addEventListener('blur', () => finish(true));
  }

  function onFactClick(key, trigger) {
    if (key === 'music') {
      if (selectedShotId) draftBag.planSelectedShotId = selectedShotId;
      flushActiveCell();
      void cells.flush({keepalive: true});
      const returnTo = {screen: 'plan', projectId};
      if (ctx.jobId) returnTo.jobId = ctx.jobId;
      if (ctx.draftKey) returnTo.draftKey = ctx.draftKey;
      chooseTrack({
        returnTo,
        projectTitle: sheet?.title,
        trackId: plan?.facts?.music?.trackId ?? null,
        revision: ctx.revision,
        draft: {...draftBag, planSelectedShotId: selectedShotId},
      });
      return;
    }
    if (key === 'checks') {
      openChecksDialog(trigger);
      return;
    }
    if (key === 'subtitle' || key === 'cover') {
      startFactInlineEdit(key);
    }
  }

  function renderThumbContent(btn, row) {
    const existing = btn.querySelector('.pl-thumb, .pl-thumb-bad, .pl-lack-icon');
    if (existing) existing.remove();

    if (row.assetState === 'missing') {
      const icon = iconNode(ICON_IMAGE);
      icon.classList.add('pl-lack-icon');
      btn.prepend(icon);
      return;
    }
    const directSrc = safeImageSrc(row.image);
    const cached = row.asset ? thumbs.get(thumbKey(row.asset)) : null;
    const src = directSrc || (cached?.state === 'ready' ? safeImageSrc(cached.src) : null);

    if (src) {
      const img = document.createElement('img');
      img.className = 'pl-thumb';
      img.alt = '';
      img.loading = 'lazy';
      img.addEventListener('error', () => {
        if (row.asset) thumbs.set(thumbKey(row.asset), {state: 'unreadable'});
        if (img.isConnected) {
          const bad = el('span', 'ty-label pl-thumb-bad', '这张读不出来');
          img.replaceWith(bad);
        }
      }, {once: true});
      img.src = src;
      btn.prepend(img);
      return;
    }
    if (cached && (cached.state === 'unreadable' || cached.state === 'missing')) {
      btn.prepend(el('span', 'ty-label pl-thumb-bad', '这张读不出来'));
      return;
    }
    const placeholder = el('span', 'pl-thumb-bad pl-lack-icon');
    placeholder.append(iconNode(ICON_IMAGE));
    btn.prepend(placeholder);
  }

  async function loadThumbnails(list) {
    const refs = [];
    const seen = new Set();
    for (const row of list) {
      if (row.assetState === 'missing' || row.image || !row.asset?.assetId) continue;
      const key = thumbKey(row.asset);
      if (thumbs.has(key) || inflightThumbs.has(key) || seen.has(key)) continue;
      seen.add(key);
      inflightThumbs.add(key);
      refs.push({assetId: row.asset.assetId, version: row.asset.version ?? 1});
    }
    if (!refs.length) return;
    try {
      const res = await ctx.run('assets.thumbnail', {assetVersions: refs});
      const images = res?.data?.images || res?.images || [];
      for (const img of images) {
        if (!img?.assetId) continue;
        if (img.state === 'ready' || img.state === 'missing' || img.state === 'unreadable') {
          thumbs.set(thumbKey(img), img);
        }
      }
    } catch {
      // Request failure itself must NOT be cached as unreadable; next refresh retries.
    } finally {
      for (const r of refs) inflightThumbs.delete(thumbKey(r));
    }
    if (disposed) return;
    for (const row of rows()) {
      const btn = segsWrap.querySelector(`.pl-seg[data-pl-pick="${CSS.escape(row.id)}"]`);
      if (btn) renderThumbContent(btn, row);
    }
  }

  function updateBar() {
    const list = rows();
    bar.hidden = list.length === 0;
    if (!list.length) {
      segsWrap.replaceChildren();
      ticksWrap.replaceChildren();
      return;
    }
    bar.setAttribute('aria-label', `按秒数排开的 ${list.length} 镜`);

    const segById = new Map();
    segsWrap.querySelectorAll('.pl-seg').forEach(btn => segById.set(btn.dataset.plPick, btn));
    const orderedIds = new Set(list.map(r => r.id));
    for (const [id, btn] of segById) {
      if (!orderedIds.has(id)) btn.remove();
    }

    list.forEach((row, idx) => {
      const weight = Number(row.seconds) > 0 ? String(row.seconds) : '1';
      let btn = segById.get(row.id);
      if (!btn) {
        btn = el('button', 'pl-seg');
        btn.type = 'button';
        btn.dataset.plPick = row.id;
        btn.append(el('span', 'ty-label pl-num', String(row.no ?? idx + 1)));
        btn.addEventListener('click', () => selectShot(row.id, {scroll: true}));
        btn.addEventListener('keydown', (event) => {
          if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
          event.preventDefault();
          const curList = rows();
          const curIdx = curList.findIndex(r => r.id === row.id);
          if (curIdx < 0) return;
          const nextIdx = event.key === 'ArrowRight'
            ? Math.min(curList.length - 1, curIdx + 1)
            : Math.max(0, curIdx - 1);
          if (nextIdx !== curIdx) {
            selectShot(curList[nextIdx].id, {scroll: true, focus: true});
          }
        });
        renderThumbContent(btn, row);
      } else {
        const numEl = btn.querySelector('.pl-num');
        if (numEl) numEl.textContent = String(row.no ?? idx + 1);
        const prevSig = btn.dataset.plThumbSig || '';
        const nextSig = `${row.assetState}|${row.image || ''}|${thumbKey(row.asset)}`;
        if (prevSig !== nextSig) renderThumbContent(btn, row);
      }
      btn.dataset.plThumbSig = `${row.assetState}|${row.image || ''}|${thumbKey(row.asset)}`;
      btn.classList.toggle('pl-lack', row.assetState === 'missing');
      btn.style.setProperty('--pl-w', weight);
      btn.setAttribute('aria-pressed', String(row.id === selectedShotId));
      btn.setAttribute('aria-label', `第 ${row.no ?? idx + 1} 镜，${formatSecLabel(row.seconds)} 秒`);
      const curAt = segsWrap.children[idx];
      if (curAt !== btn) segsWrap.insertBefore(btn, curAt || null);
    });

    ticksWrap.replaceChildren();
    for (const row of list) {
      const weight = Number(row.seconds) > 0 ? String(row.seconds) : '1';
      const t = el('small', 'ty-note pl-tick', formatClock(row.start));
      t.style.setProperty('--pl-w', weight);
      ticksWrap.append(t);
    }
    ticksWrap.append(el('small', 'ty-note pl-end', formatClock(plan?.seconds)));
  }

  async function handleAiUse(targetId, askId, use, containerEl) {
    if (!canEditPlan() || activeUseIds.has(targetId) || !askId) return;
    flushActiveCell();
    await cells.flush();
    activeUseIds.add(targetId);
    containerEl?.querySelectorAll('[data-pl-ai-use]').forEach(b => { b.disabled = true; });
    try {
      await deskRun('script.use', {
        projectId,
        askId,
        baseVersion: planVersion || Number(plan?.version ?? sheet?.version ?? 1),
        items: [{id: targetId, use: Boolean(use)}],
      });
      dismissedTargets.delete(proposalKey(askId, targetId));
      shownOldIds.delete(targetId);
      await frame?.refresh({silent: true});
    } catch (error) {
      containerEl?.querySelectorAll('[data-pl-ai-use]').forEach(b => { b.disabled = false; });
      frame?.say(planErrorText(error));
    } finally {
      activeUseIds.delete(targetId);
    }
  }

  function buildFactProposalUI(factKey, slot, prop) {
    const targetId = FACT_PROPOSAL_IDS[factKey];
    const aiBox = slot.aiBox;
    aiBox.replaceChildren();
    const showOrig = shownOldIds.has(targetId);
    const wasText = prop.fields.text.was;
    if (wasText != null) {
      const origBtn = el('button', 'btn ty-note bare sm pl-ai-orig', showOrig ? '收起原来的' : '看原来的');
      origBtn.type = 'button';
      origBtn.setAttribute('data-pl-ai-orig', '');
      origBtn.addEventListener('click', () => {
        if (shownOldIds.has(targetId)) shownOldIds.delete(targetId);
        else shownOldIds.add(targetId);
        updateFacts();
      });
      aiBox.append(origBtn);
      if (showOrig) {
        const wasBox = el('div', 'pl-ai-was-box');
        wasBox.append(el('small', 'ty-note pl-ai-was', `原来：${String(wasText)}`));
        aiBox.append(wasBox);
      }
    }
    if (Array.isArray(prop.invented) && prop.invented.length > 0) {
      aiBox.append(el('small', 'ty-note pl-ai-note', '是 AI 编的，用之前换成真事'));
    }
    if (prop.moved) {
      aiBox.append(el('small', 'ty-note pl-ai-note', '这一镜后来改过，用了会盖掉'));
    }
    if (canEditPlan()) {
      const acts = el('div', 'pl-fact-ai-acts');
      const useBtn = el('button', 'btn ty-note sm', '用这句');
      useBtn.type = 'button';
      useBtn.dataset.plAiUse = '1';
      useBtn.addEventListener('click', () => { void handleAiUse(targetId, prop.askId, true, slot.li); });
      const skipBtn = el('button', 'btn ty-note sm bare', '不要');
      skipBtn.type = 'button';
      skipBtn.dataset.plAiUse = '0';
      skipBtn.addEventListener('click', () => { void handleAiUse(targetId, prop.askId, false, slot.li); });
      acts.append(useBtn, skipBtn);
      const busy = activeUseIds.has(targetId);
      acts.querySelectorAll('button').forEach(b => { b.disabled = busy; });
      aiBox.append(acts);
    }
    aiBox.hidden = false;
  }

  function updateFacts() {
    const facts = plan?.facts || {};
    const editable = canEditPlan();

    // Music
    const m = musicDisplay(facts.music);
    factEls.music.val.textContent = m.text;
    factEls.music.val.classList.toggle('pl-fact-warn', m.warn);
    factEls.music.aiBox.hidden = true;
    updateCellUI(factCellKey('music'));

    // Subtitle & Cover
    for (const factKey of ['subtitle', 'cover']) {
      const slot = factEls[factKey];
      const cellKey = factCellKey(factKey);
      const prop = activeFactProposal(factKey);
      slot.li.classList.toggle('pl-fact-aion', Boolean(prop));
      if (editingFact !== factKey) {
        const unsaved = cells.value(cellKey);
        const srvText = String(facts[factKey]?.text || '');
        if (unsaved !== undefined) {
          slot.val.textContent = String(unsaved) || (editable ? '点这里写一句' : '没写');
        } else if (prop?.fields?.text) {
          appendRuns(slot.val, prop.fields.text.runs, prop.fields.text.text);
        } else {
          slot.val.textContent = srvText || (editable ? '点这里写一句' : '没写');
        }
        slot.btn.disabled = !editable;
        if (prop) buildFactProposalUI(factKey, slot, prop);
        else {
          slot.aiBox.replaceChildren();
          slot.aiBox.hidden = true;
        }
      }
      updateCellUI(cellKey);
    }

    // Checks
    factEls.checks.val.textContent = String(facts.checks?.text || '出片时自动查');
    factEls.checks.aiBox.hidden = true;
  }

  function buildCutField(row, field, cls, placeholder, propField, askId) {
    const editable = canEditPlan();
    const key = rowCellKey(row.id, field);
    const unsaved = cells.value(key);
    const wrapField = el('div', 'pl-cut-field');
    wrapField.dataset.plFieldHost = key;

    const node = el('div', field === 'how' ? `ty-row-title ${cls}` : `pp ty-note ${cls}`);
    node.dataset.plField = field;
    node.dataset.placeholder = placeholder;
    node.dataset.plProposed = propField ? '1' : '0';
    node.dataset.plTyped = '0';
    if (unsaved !== undefined) {
      node.textContent = String(unsaved);
    } else if (propField) {
      appendRuns(node, propField.runs, propField.text);
    } else {
      node.textContent = String(row[field] ?? '');
    }

    if (editable) {
      node.setAttribute('contenteditable', 'plaintext-only');
      node.setAttribute('spellcheck', 'false');
    } else {
      node.setAttribute('aria-readonly', 'true');
    }

    let typed = false;
    node.addEventListener('input', () => {
      if (!editable) return;
      typed = true;
      node.dataset.plTyped = '1';
      if (propField && askId) {
        const pk = proposalKey(askId, row.id);
        if (!dismissedTargets.has(pk)) {
          dismissedTargets.add(pk);
          stripUnderlineNodes(node);
          const li = node.closest('.pl-row[data-pl-row]');
          if (li) {
            li.classList.remove('pl-aion');
            li.querySelector('.pl-ai-meta')?.remove();
            li.querySelector('.pl-ai-acts')?.remove();
          }
        }
      }
    });

    node.addEventListener('keydown', (event) => {
      if (!editable) return;
      if (event.key === 'Enter' && field === 'how') {
        event.preventDefault();
        node.blur();
      }
    });

    node.addEventListener('blur', () => {
      if (!editable) return;
      const raw = String(node.textContent || '');
      const cleaned = field === 'how' ? raw.replace(/[\r\n]+/g, ' ').trim() : raw.trim();
      if (cleaned !== raw) node.textContent = cleaned;
      if (!typed && propField && cells.value(key) === undefined) return;
      typed = false;
      cells.set(key, cleaned);
    });

    const msgHost = document.createElement('div');
    msgHost.dataset.plMsgHost = key;
    const msg = buildCellMsgEl(key);
    if (msg) msgHost.append(msg);

    wrapField.append(node, msgHost);
    return wrapField;
  }

  function patchRowElement(li, row) {
    const activeEl = typeof document !== 'undefined' ? document.activeElement : null;
    const cutCell = li.querySelector('.pl-cut');
    const isEditingCut = Boolean(
      activeEl
      && cutCell
      && cutCell.contains(activeEl)
      && typeof activeEl.matches === 'function'
      && activeEl.matches('[contenteditable="plaintext-only"]')
    );
    const prop = activeRowProposal(row);

    li.classList.toggle('pl-on', row.id === selectedShotId);
    li.classList.toggle('pl-lack-row', row.assetState === 'missing');
    li.classList.toggle('pl-aion', Boolean(prop));
    li.dataset.plNo = String(row.no ?? '');

    // Col 1: Start / meta / differs
    const noCell = li.querySelector('.pl-no');
    if (noCell) {
      noCell.replaceChildren(
        el('b', 'ty-row-title pl-start', formatClock(row.start)),
        el('small', 'pp ty-note pl-meta', `第 ${row.no} 镜，${formatSecLabel(row.seconds)} 秒`),
      );
      if (row.differs?.text) {
        noCell.append(el('small', 'pp ty-note pl-diff', row.differs.text));
      }
    }

    // Col 2: How / howNote / optional AI proposal (skip overwriting active text editor)
    if (cutCell && !isEditingCut) {
      const howKey = rowCellKey(row.id, 'how');
      const noteKey = rowCellKey(row.id, 'howNote');
      const sig = JSON.stringify({
        how: row.how,
        howNote: row.howNote,
        unsavedHow: cells.value(howKey),
        unsavedNote: cells.value(noteKey),
        proposal: prop || null,
        editable: canEditPlan(),
        oldShown: shownOldIds.has(row.id),
      });
      if (cutCell.dataset.plCutSig !== sig) {
        cutCell.dataset.plCutSig = sig;
        cutCell.replaceChildren();
        const howProp = prop?.fields?.how || null;
        const noteProp = prop?.fields?.howNote || null;
        cutCell.append(
          buildCutField(row, 'how', 'pl-how', '怎么剪', howProp, prop?.askId),
          buildCutField(row, 'howNote', 'pl-note', '补充说明', noteProp, prop?.askId),
        );

        if (prop) {
          const meta = el('div', 'pl-ai-meta');
          const wasEntries = ROW_FIELD_ORDER
            .filter(f => prop.fields[f] && prop.fields[f].was != null)
            .map(f => ({label: ROW_FIELD_LABELS[f] || f, was: String(prop.fields[f].was)}));
          if (wasEntries.length > 0) {
            const showOrig = shownOldIds.has(row.id);
            const origBtn = el('button', 'btn ty-note bare sm pl-ai-orig', showOrig ? '收起原来的' : '看原来的');
            origBtn.type = 'button';
            origBtn.setAttribute('data-pl-ai-orig', '');
            origBtn.addEventListener('click', () => {
              if (shownOldIds.has(row.id)) shownOldIds.delete(row.id);
              else shownOldIds.add(row.id);
              patchRowElement(li, findRow(row.id) || row);
            });
            meta.append(origBtn);
            if (showOrig) {
              const wasBox = el('div', 'pl-ai-was-box');
              for (const entry of wasEntries) {
                wasBox.append(el('small', 'ty-note pl-ai-was', `原来 · ${entry.label}：${entry.was}`));
              }
              meta.append(wasBox);
            }
          }
          if (Array.isArray(prop.invented) && prop.invented.length > 0) {
            meta.append(el('small', 'ty-note pl-ai-note', '是 AI 编的，用之前换成真事'));
          }
          if (prop.moved) {
            meta.append(el('small', 'ty-note pl-ai-note', '这一镜后来改过，用了会盖掉'));
          }
          if (meta.childElementCount > 0) cutCell.append(meta);
        }
      }
    }

    // Col 3: Screen text & subtitle (links to board)
    const screenCell = li.querySelector('.pl-screen-cell');
    if (screenCell) {
      const btn = screenCell.querySelector('[data-pl-board="screen"]');
      if (btn) {
        btn.replaceChildren(
          el('p', 'ty-body pl-screen', String(row.screenText || '')),
          el('small', 'pp ty-note pl-sub', `字幕：${row.subtitle ? String(row.subtitle) : '没有'}`),
        );
      }
    }

    // Col 4: Sound (links to board)
    const soundCell = li.querySelector('.pl-sound-cell');
    if (soundCell) {
      const btn = soundCell.querySelector('[data-pl-board="sound"]');
      if (btn) {
        btn.replaceChildren(el('p', 'ty-body pl-sound', String(row.sound || '')));
      }
    }

    // Col 5: Asset state
    const assetCell = li.querySelector('.pl-asset');
    if (assetCell) {
      const wantMissing = row.assetState === 'missing';
      if (assetCell.dataset.plState !== (wantMissing ? 'missing' : 'ok')) {
        assetCell.dataset.plState = wantMissing ? 'missing' : 'ok';
        assetCell.replaceChildren();
        if (wantMissing) {
          const findBtn = el('button', 'btn ty-note sm', '去找素材');
          findBtn.type = 'button';
          findBtn.dataset.plFind = row.id;
          findBtn.addEventListener('click', () => goToBoard(row.id));
          assetCell.append(findBtn);
        } else {
          const has = el('span', 'ty-note pl-has');
          has.append(iconNode(ICON_CHECK), el('span', '', '有了'));
          assetCell.append(has);
        }
      }
    }

    // AI action row (用这句 / 不要)
    let aiActs = li.querySelector('.pl-ai-acts');
    if (prop && canEditPlan()) {
      if (!aiActs) {
        aiActs = el('div', 'pl-ai-acts');
        const useBtn = el('button', 'btn ty-note sm', '用这句');
        useBtn.type = 'button';
        useBtn.dataset.plAiUse = '1';
        useBtn.addEventListener('click', () => { void handleAiUse(row.id, prop.askId, true, li); });
        const skipBtn = el('button', 'btn ty-note sm bare', '不要');
        skipBtn.type = 'button';
        skipBtn.dataset.plAiUse = '0';
        skipBtn.addEventListener('click', () => { void handleAiUse(row.id, prop.askId, false, li); });
        aiActs.append(useBtn, skipBtn);
        li.append(aiActs);
      }
      const busy = activeUseIds.has(row.id);
      aiActs.querySelectorAll('button').forEach(b => { b.disabled = busy; });
    } else if (aiActs) {
      aiActs.remove();
    }

    updateCellUI(rowCellKey(row.id, 'how'));
    updateCellUI(rowCellKey(row.id, 'howNote'));
  }

  function createRowElement(row) {
    const li = el('li', 'pl-row');
    li.dataset.plRow = row.id;
    li.append(el('div', 'pl-no'));
    li.append(el('div', 'pl-cut'));

    const screenCell = el('div', 'pl-screen-cell');
    const screenBtn = el('button', 'pl-cell-link');
    screenBtn.type = 'button';
    screenBtn.dataset.plBoard = 'screen';
    screenBtn.addEventListener('click', () => goToBoard(row.id));
    screenCell.append(screenBtn);
    li.append(screenCell);

    const soundCell = el('div', 'pl-sound-cell');
    const soundBtn = el('button', 'pl-cell-link');
    soundBtn.type = 'button';
    soundBtn.dataset.plBoard = 'sound';
    soundBtn.addEventListener('click', () => goToBoard(row.id));
    soundCell.append(soundBtn);
    li.append(soundCell);

    li.append(el('div', 'pl-asset'));
    patchRowElement(li, row);
    return li;
  }

  function updateTable() {
    const list = rows();
    tableBox.hidden = list.length === 0;
    const editable = canEditPlan();
    if (editable && !regenBtn.isConnected) {
      tableHead.append(regenBtn);
    } else if (!editable && regenBtn.isConnected) {
      regenBtn.remove();
    }

    const noteText = typeof plan?.note === 'string' ? plan.note.trim() : '';
    planNoteEl.hidden = !noteText;
    planNoteEl.textContent = noteText;

    const unreadCount = Array.isArray(plan?.unread) ? plan.unread.length : 0;
    unreadEl.hidden = unreadCount === 0;
    unreadEl.textContent = unreadCount ? `有 ${unreadCount} 行没认出来` : '';

    const byId = new Map();
    rowList.querySelectorAll('.pl-row').forEach(li => byId.set(li.dataset.plRow, li));
    const keepIds = new Set(list.map(r => r.id));
    for (const [id, li] of byId) {
      if (!keepIds.has(id)) {
        li.remove();
        byId.delete(id);
      }
    }

    list.forEach((row, idx) => {
      let li = byId.get(row.id);
      if (!li) {
        li = createRowElement(row);
        byId.set(row.id, li);
      } else {
        patchRowElement(li, row);
      }
      const curAt = rowList.children[idx];
      if (curAt !== li) rowList.insertBefore(li, curAt || null);
    });
  }

  function updateDock() {
    const list = rows();
    dockBar.hidden = list.length === 0;
    if (!list.length) return;
    const missingCount = list.filter(r => r.assetState === 'missing').length;
    if (missingCount > 0) {
      dockTitle.textContent = `可以去录了，还缺 ${missingCount} 镜`;
      dockSub.textContent = '录好放进来，照这份方案自动剪第 1 版，缺的那镜先留空';
    } else {
      dockTitle.textContent = '可以去录了，素材都齐了';
      dockSub.textContent = '录好放进来，照这份方案自动剪第 1 版';
    }
    directBtn.disabled = false;
    relayBtn.disabled = false;
  }

  function hasAnyProposal(list) {
    if (list.some(r => Boolean(activeRowProposal(r)))) return true;
    return Boolean(activeFactProposal('subtitle') || activeFactProposal('cover'));
  }

  function updateAll() {
    const list = rows();
    if (!list.length) {
      wrap.hidden = true;
      dockBar.hidden = true;
      return;
    }
    wrap.hidden = false;
    if (!selectedShotId || !list.some(r => r.id === selectedShotId)) {
      selectedShotId = list[0].id;
    }
    updateBar();
    updateFacts();
    updateTable();
    updateDock();
    void loadThumbnails(list);

    if (!autoOpenedAi && sheet?.ai?.state === 'done' && hasAnyProposal(list)) {
      autoOpenedAi = true;
      const toggle = ctx.root.querySelector('[data-aux]');
      if (toggle && toggle.getAttribute('aria-expanded') === 'false') {
        toggle.click();
      }
      frame?.say('改好了，新写的字下面画了绿线。点了「用这句」才算');
    }
  }

  function applySheet(data) {
    sheet = data;
    plan = data?.plan || null;
    if (!plan) {
      wrap.hidden = true;
      dockBar.hidden = true;
      return;
    }
    if (Number(plan.version) > 0) {
      planVersion = Number(plan.version);
    }
    updateAll();
    cells.resume();

    // Handle return from music library without deleting before save finishes
    const pickerResult = draftBag.musicPickerResult;
    if (pickerResult && typeof pickerResult === 'object') {
      if (pickerResult.cancelled) {
        delete draftBag.musicPickerResult;
      } else if (typeof pickerResult.trackId === 'string' && pickerResult.trackId) {
        musicPickAccepted = true;
        const musicKey = factCellKey('music');
        if (cells.value(musicKey) === undefined && cells.state(musicKey) === null) {
          cells.set(musicKey, pickerResult.trackId);
          clearMusicPickerIfSettled();
        }
      }
    }
  }

  const onVisibilityChange = () => {
    if (document.hidden && !disposed) {
      flushActiveCell();
      void cells.flush({keepalive: true});
    }
  };
  const onPageHide = () => {
    if (!disposed) {
      flushActiveCell();
      void cells.flush({keepalive: true});
    }
  };
  document.addEventListener('visibilitychange', onVisibilityChange);
  window.addEventListener('pagehide', onPageHide);

  ctx.beforeWrite = () => {
    flushActiveCell();
    return cells.flush();
  };

  frame = await mountFrame(ctx, {page: 'plan'});
  frame.body.replaceChildren(wrap);
  frame.dock.replaceChildren(dockBar);

  const unsubscribe = frame.onSheet(applySheet);

  const onDispose = () => {
    if (disposed) return;
    flushActiveCell();
    void cells.flush({keepalive: true});
    disposed = true;
    stateObserver.disconnect();
    document.removeEventListener('visibilitychange', onVisibilityChange);
    window.removeEventListener('pagehide', onPageHide);
    if (selectedShotId) draftBag.planSelectedShotId = selectedShotId;
    cells.dispose();
    unsubscribe();
  };
  ctx.onDispose?.(onDispose);
  ctx.signal?.addEventListener('abort', onDispose, {once: true});

  return {
    state: 'ready',
    data: sheet,
    refresh: (...args) => frame.refresh(...args),
    dispose() {
      onDispose();
      frame?.dispose?.();
    },
  };
}

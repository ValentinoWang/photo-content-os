/* 分镜页面：精简/全部视图、要换的镜、换素材弹窗、直接改与底栏（S19）。 */
import {run as deskRun, sheet as openSheet} from '/ui/desk.js';
import {createCellSave} from '/ui/cellsave.js';
import {openClipView} from '/ui/clipview.js';
import {mountFrame} from '/ui/scriptframe.js';

const PHOTO_SVG =
  '<svg class="bd-ph-ic" viewBox="0 0 24 24" aria-hidden="true">' +
  '<rect width="18" height="18" x="3" y="3" rx="2"/>' +
  '<circle cx="9" cy="9" r="2"/>' +
  '<path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/>' +
  '</svg>';

const THUMB_BATCH_SIZE = 6;
const FIELD_LABELS = {
  title: '标题',
  visual: '拍什么',
  narration: '旁白',
  screenText: '屏幕字',
  sound: '声音',
  asset: '素材',
  reshoot: '补拍',
};
const PROPOSAL_FIELD_ORDER = ['title', 'visual', 'narration', 'screenText', 'sound'];

const BOARD_CSS = `
.sf-root .bd-card{padding:0 0 6px;overflow:hidden}
.sf-root .bd-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px 16px;padding:18px 20px 14px}
.sf-root .bd-head-info{min-width:0}
.sf-root .bd-head-info h2{margin:0}
.sf-root .bd-sub{margin-top:3px;color:var(--ink-3)}
.sf-root .bd-head-acts{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.sf-root .bd-head-acts .ty-note{margin-top:3px}
.sf-root .bd-seg{display:inline-flex;gap:2px;padding:3px;border-radius:12px;background:var(--raise)}
.sf-root .bd-seg button{min-height:32px;padding:5px 12px;border-radius:9px;color:var(--ink-3);white-space:nowrap;text-align:center}
.sf-root .bd-seg button[aria-pressed=true]{background:var(--panel);color:var(--ink);box-shadow:var(--shadow-btn)}
.sf-root .bd-cols{display:grid;grid-template-columns:52px 104px minmax(0,1fr) minmax(0,1.05fr) 128px;gap:16px;padding:0 20px 8px;color:var(--ink-3)}
.sf-root .bd-list{list-style:none;margin:0;padding:0}
.sf-root .bd-row{display:grid;grid-template-columns:52px 104px minmax(0,1fr) minmax(0,1.05fr) 128px;gap:0 16px;align-items:start;padding:14px 20px;border-top:1px solid var(--rule);background:var(--panel)}
.sf-root .bd-row-due{background:var(--warn-bg)}
.sf-root .bd-row-ai{background:var(--ok-bg)}
.sf-root .bd-no{min-width:0;display:grid;gap:2px}
.sf-root .bd-no b{color:var(--ink)}
.sf-root .bd-no small{color:var(--ink-3)}
.sf-root .bd-pic{position:relative;width:104px;height:65px;border-radius:9px;overflow:hidden;background:var(--raise);display:grid;place-items:center;flex:0 0 auto}
.sf-root .bd-pic .bd-look{display:block;width:100%;height:100%;padding:0;border:0;background:none;border-radius:inherit;cursor:zoom-in;overflow:hidden;min-width:0;min-height:0;box-shadow:none}
.sf-root .bd-pic .bd-look:focus-visible{outline:2px solid var(--ac);outline-offset:-2px}
.sf-root .bd-pic:has(.bd-look:focus-visible){box-shadow:var(--ring-ac)}
.sf-root .bd-pic img{display:block;width:100%;height:100%;object-fit:cover}
.sf-root .bd-pic-empty{background:var(--warn-bg);border:1.5px dashed var(--warn-line);color:var(--warn-ink)}
.sf-root .bd-pic-bad{background:var(--raise);color:var(--ink-3);padding:4px;text-align:center}
.sf-root .bd-pic-wait{background:var(--raise)}
.sf-root .bd-ph-ic{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.sf-root .bd-what{min-width:0;display:grid;gap:2px;align-content:start}
.sf-root .bd-say{min-width:0;display:grid;gap:4px;align-content:start}
.sf-root .bd-asset{min-width:0;display:grid;gap:0;align-content:start}
.sf-root .bd-cell-wrap{min-width:0;display:grid;gap:3px}
.sf-root .bd-title{color:var(--ink);margin:0;word-break:break-word;outline:none}
.sf-root .bd-visual{color:var(--ink-3);margin:0;word-break:break-word;outline:none}
.sf-root .bd-narration{color:var(--ink);margin:0;word-break:break-word;outline:none}
.sf-root .bd-narration-empty{color:var(--ink)}
.sf-root .bd-edit{border-radius:6px;padding:1px 3px;margin:-1px -3px;cursor:text}
.sf-root .bd-edit:focus{background:var(--panel);box-shadow:var(--ring-ac)}
.sf-root .bd-due-tip{color:var(--warn-ink);margin:2px 0 0}
.sf-root .bd-unread{color:var(--warn-ink);margin:0}
.sf-root .bd-miss-txt{display:block;margin-top:2px;color:var(--warn-ink)}
.sf-root .bd-asset-lbl{display:block;margin-top:2px;color:var(--ink-3);word-break:break-word}
.sf-root .bd-asset .btn{margin:2px 0 0 -11px;justify-self:start}
.sf-root .bd-asset-acts{display:flex;flex-direction:column;align-items:flex-start;gap:0;margin-top:6px}
.sf-root .bd-asset-acts .btn:first-child{margin:0}
.sf-root button.bd-link:not(.btn),.sf-root .bd-link:not(.btn){display:inline-flex;align-items:center;color:var(--ac-soft);text-decoration:none;padding:2px 0;white-space:nowrap;text-align:left;justify-self:start;background:none;border:0;box-shadow:none;min-height:0}
.sf-root .bd-extra{grid-column:3/5;display:flex;flex-wrap:wrap;gap:6px 20px;padding-top:6px;color:var(--ink-2)}
.sf-root .bd-extra-item{display:grid;gap:2px;min-width:0;max-width:100%}
.sf-root .bd-extra-line{display:inline-flex;align-items:baseline;gap:6px;min-width:0}
.sf-root .bd-extra-lbl{color:var(--ink-3);white-space:nowrap}
.sf-root .bd-extra-val{color:var(--ink);word-break:break-word;outline:none}
.sf-root .bd-ai-u{text-decoration:underline;text-decoration-color:var(--ok);text-decoration-thickness:2px;text-underline-offset:4px}
.sf-root .bd-ai-meta{display:grid;gap:3px;margin-top:2px}
.sf-root .bd-ai-was-box{display:grid;gap:2px}
.sf-root .bd-ai-was{color:var(--ink-3);margin:0}
.sf-root .bd-ai-note{color:var(--warn-ink);margin:0}
.sf-root .bd-ai-acts{grid-column:5;display:flex;align-items:center;justify-content:flex-end;gap:8px;padding-top:4px;flex-wrap:wrap}
.sf-root .bd-cell-msg{margin:2px 0 0;color:var(--warn-ink);background:var(--warn-bg);border:1px solid var(--warn-line);border-radius:8px;padding:5px 8px;display:grid;gap:4px}
.sf-root .bd-cell-msg-saving{color:var(--ink-3);background:none;border:0;padding:0}
.sf-root .bd-cell-msg p{margin:0;color:inherit;word-break:break-word}
.sf-root .bd-cell-msg-acts{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.sf-root .bd-row-err{grid-column:1/-1;margin-top:4px}
.sf-root .bd-dock{display:flex;align-items:center;gap:8px;padding:10px 12px 10px 20px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-float),inset 0 0 0 1px var(--rule)}
.sf-root .bd-dock-info{flex:1;min-width:0}
.sf-root .bd-dock-info strong{display:block;color:var(--ink)}
.sf-root .bd-dock-info small{margin-top:1px;color:var(--ink-3)}
.sf-root .bd-dock .btn{min-height:42px}
.sf-root .bd-dock .btn.pri{padding:9px 20px}
dialog.desk-sheet:has(.bd-swap-body){inset:0;margin:auto;width:min(860px,calc(100vw - 32px));max-width:none;height:fit-content;max-height:calc(100dvh - 32px);border-radius:18px;padding:22px 24px 18px;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal);overflow:hidden}
dialog.desk-sheet[open]:has(.bd-swap-body){display:flex;flex-direction:column}
dialog.desk-sheet:has(.bd-swap-body)>header{flex:0 0 auto;margin-bottom:14px}
dialog.desk-sheet:has(.bd-swap-body)>header h2{margin:0}
dialog.desk-sheet:has(.bd-swap-body)>header .icon-button{min-width:36px;min-height:36px;color:var(--ac-soft);background:none;border:0;cursor:pointer}
dialog.desk-sheet:has(.bd-swap-body)>div{flex:0 1 auto;min-height:0;display:flex;flex-direction:column;overflow:hidden}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-body{display:flex;flex-direction:column;gap:14px;flex:0 1 auto;min-height:0;min-width:0;overflow:hidden}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,2fr);gap:24px;align-items:start;flex:0 1 auto;min-height:0;overflow:auto;padding-bottom:4px}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-brief{background:var(--panel-2);border-radius:14px;padding:16px;display:grid;gap:8px;min-width:0}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-brief-lbl{color:var(--ink-3)}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-brief b{color:var(--ink)}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-brief-vis{color:var(--ink-3)}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-brief-nar{color:var(--ink);margin:4px 0 0;word-break:break-word}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-brief-sec{color:var(--ink-3);margin-top:4px}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-main{display:grid;gap:10px;min-width:0}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-search{display:flex;gap:8px;align-items:center}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-search input{flex:1;min-width:0;min-height:36px;padding:6px 10px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--bg);color:var(--ink);font-family:inherit;font-size:var(--ty-body-size)}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-tip{color:var(--ink-3);margin:0}
dialog.desk-sheet:has(.bd-swap-body) .bd-cand-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
dialog.desk-sheet:has(.bd-swap-body) button.bd-cand{display:grid;gap:5px;text-align:left;border:1px solid transparent;border-radius:12px;padding:0;background:none;cursor:pointer;min-width:0;font-family:inherit;color:inherit;box-shadow:none}
dialog.desk-sheet:has(.bd-swap-body) .bd-cand-thumb{position:relative;width:100%;aspect-ratio:16/10;border-radius:10px;overflow:hidden;background:var(--raise);display:grid;place-items:center;color:var(--ink-3);border:1.5px solid transparent}
dialog.desk-sheet:has(.bd-swap-body) .bd-cand-thumb img{display:block;width:100%;height:100%;object-fit:cover}
dialog.desk-sheet:has(.bd-swap-body) .bd-cand-title{color:var(--ink);display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;overflow:hidden}
dialog.desk-sheet:has(.bd-swap-body) .bd-cand-fit-ok{color:var(--ok-ink)}
dialog.desk-sheet:has(.bd-swap-body) .bd-cand-fit-short{color:var(--warn-ink)}
dialog.desk-sheet:has(.bd-swap-body) .bd-cand-fit-na{color:var(--ink-3)}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-empty{padding:24px 12px;border-radius:12px;background:var(--panel-2);text-align:center;display:grid;justify-items:center;gap:10px;color:var(--ink-2)}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-empty p{margin:0}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-foot{flex:0 0 auto;display:flex;align-items:center;justify-content:flex-end;gap:12px;flex-wrap:wrap;padding-top:12px;border-top:1px solid var(--rule)}
dialog.desk-sheet:has(.bd-swap-body) button.bd-link{display:inline-flex;align-items:center;color:var(--ac-soft);text-decoration:none;padding:2px 0;white-space:nowrap;background:none;border:0;box-shadow:none;min-height:0;cursor:pointer;font-family:inherit}
@media (hover:hover){
  .sf-root button.bd-link:not(.btn):hover,.sf-root .bd-link:not(.btn):hover,dialog.desk-sheet:has(.bd-swap-body) button.bd-link:hover{text-decoration:underline;text-underline-offset:3px}
  .sf-root .bd-edit:hover{background:var(--raise)}
  dialog.desk-sheet:has(.bd-swap-body) button.bd-cand:hover .bd-cand-thumb{border-color:var(--ac)}
}
@media (max-width:760px){
  .sf-root .bd-head{padding:16px}
  .sf-root .bd-seg button{position:relative}
  .sf-root .bd-seg button::after{content:"";position:absolute;inset:-4px 0}
  .sf-root .bd-cols{display:none}
  .sf-root .bd-row{grid-template-columns:86px minmax(0,1fr);gap:6px 12px;padding:14px 16px}
  .sf-root .bd-pic{grid-column:1;grid-row:1/5;width:86px;height:58px;border-radius:9px}
  .sf-root .bd-no{grid-column:2;display:flex;align-items:baseline;gap:8px}
  .sf-root .bd-what{gap:2px}
  .sf-root .bd-what,.sf-root .bd-say,.sf-root .bd-asset,.sf-root .bd-extra{grid-column:2}
  .sf-root .bd-extra{gap:4px 12px;padding-top:4px}
  .sf-root .bd-asset{display:flex;flex-wrap:wrap;align-items:center;gap:0 10px;margin-top:0}
  .sf-root .bd-asset .btn{margin:0}
  .sf-root .bd-asset-acts{flex-direction:row;align-items:center;gap:6px;margin-top:0}
  .sf-root .bd-ai-acts{grid-column:1/-1;justify-content:flex-end;padding-top:6px}
  .sf-root .bd-dock{flex-wrap:wrap;gap:8px;padding:10px;border-radius:20px}
  .sf-root .bd-dock-info{flex:1 1 100%;padding:0 4px}
  .sf-root .bd-dock .btn{flex:1;padding:8px 10px}
  dialog.desk-sheet:has(.bd-swap-body){width:min(390px,calc(100vw - 16px));padding:18px 16px 14px;max-height:calc(100dvh - 16px)}
  dialog.desk-sheet:has(.bd-swap-body) .bd-swap-grid{grid-template-columns:minmax(0,1fr);gap:14px}
  dialog.desk-sheet:has(.bd-swap-body) .bd-cand-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
  dialog.desk-sheet:has(.bd-swap-body) .bd-swap-foot{justify-content:space-between}
}
`;

function ensureBoardStyles() {
  if (typeof document === 'undefined') return;
  if (document.adoptedStyleSheets) {
    if (document.adoptedStyleSheets.some(s => s._bdSheet)) return;
    try {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(BOARD_CSS);
      sheet._bdSheet = true;
      document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
      return;
    } catch { /* fallback to style tag below */ }
  }
  if (!document.querySelector('style[data-bd-style]')) {
    const style = document.createElement('style');
    style.setAttribute('data-bd-style', '');
    style.textContent = BOARD_CSS;
    document.head.append(style);
  }
}

function el(tag, cls = '', text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function thumbKey(ref) {
  return `${ref.assetId}@${ref.version ?? 1}`;
}

function cellKey(shotId, field) {
  return `${shotId}:${field}`;
}

function parseCellKey(key) {
  const idx = key.indexOf(':');
  if (idx < 0) return {shotId: key, field: ''};
  return {shotId: key.slice(0, idx), field: key.slice(idx + 1)};
}

function formatStart(ms) {
  if (ms == null || !Number.isFinite(Number(ms)) || Number(ms) < 0) return '';
  const totalSec = Math.floor(Number(ms) / 1000);
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return `${m}:${String(s).padStart(2, '0')} 起`;
}

function formatAssetLabel(asset) {
  if (!asset) return '';
  const label = asset.label || asset.title || '已选素材';
  const start = formatStart(asset.startMs);
  return start ? `${label}，${start}` : label;
}

function formatSeconds(sec) {
  const n = Number(sec ?? 0);
  if (!Number.isFinite(n)) return '0 秒';
  return `${n.toFixed(1)} 秒`;
}

function actionErrorText(error) {
  const code = String(error?.code || '');
  if (code === 'upstream_owned') return '文字在策划台改，这里只能换素材或记补拍';
  if (code === 'shot_not_found') return '这一镜已经不在了，你的字先留着';
  if (code === 'block_locked') return '这一镜已锁住，不能改文字';
  if (code === 'shots_already_exist') return '已经有分镜了，不能重排覆盖';
  if (code === 'invalid_parameters') return '这段文字太长或格式不对，改短再试';
  if (code === 'version_conflict') return '这一镜刚被改过，重新读回来再试';
  return '没存上，你的字还在格子里';
}

function safeImageUrl(raw) {
  if (!raw || typeof raw !== 'string') return null;
  if (raw.startsWith('data:image/') || raw.startsWith('/')) return raw;
  try {
    const u = new URL(raw, typeof location !== 'undefined' ? location.origin : 'https://desk.invalid');
    if (u.protocol === 'https:' || u.protocol === 'http:') return u.href;
  } catch { /* ignore invalid */ }
  return null;
}

function appendRuns(node, runs, fallback) {
  node.replaceChildren();
  if (Array.isArray(runs) && runs.length) {
    for (const part of runs) {
      if (part?.new) {
        node.append(el('u', 'bd-ai-u', String(part.t ?? '')));
      } else {
        node.append(document.createTextNode(String(part?.t ?? '')));
      }
    }
    return;
  }
  node.textContent = String(fallback ?? '');
}

function proposalFieldsMap(shot) {
  const fields = shot?.proposal?.fields;
  if (!fields || typeof fields !== 'object' || Array.isArray(fields)) return null;
  const entries = Object.keys(fields).filter(k => fields[k] && typeof fields[k] === 'object');
  return entries.length ? fields : null;
}

function readStoredView(projectId, draftBag) {
  if (draftBag.boardView === 'full' || draftBag.boardView === 'compact') {
    return draftBag.boardView;
  }
  try {
    const raw = sessionStorage.getItem(`bd-view:${projectId}`);
    if (raw === 'full' || raw === 'compact') {
      draftBag.boardView = raw;
      return raw;
    }
  } catch { /* ignore storage issues */ }
  return 'compact';
}

function saveStoredView(projectId, draftBag, view) {
  draftBag.boardView = view;
  try {
    sessionStorage.setItem(`bd-view:${projectId}`, view);
  } catch { /* ignore storage issues */ }
}

function shotSignature(shot, viewMode, canEditBoard, showOrig) {
  return JSON.stringify([
    shot.id,
    shot.no,
    shot.seconds,
    shot.title,
    shot.visual,
    shot.narration,
    shot.screenText,
    shot.sound,
    shot.due,
    shot.reshoot,
    shot.assetMissing || false,
    shot.note || '',
    shot.unread || [],
    shot.image || '',
    shot.asset || null,
    shot.proposal || null,
    viewMode,
    canEditBoard,
    showOrig,
  ]);
}

function candidateFit(seg, requiredSec) {
  const start = seg?.startMs;
  const end = seg?.endMs;
  if (start == null || end == null || !Number.isFinite(Number(start)) || !Number.isFinite(Number(end)) || Number(end) <= Number(start)) {
    return {cls: 'bd-cand-fit-na', text: '未标时长'};
  }
  const avail = (Number(end) - Number(start)) / 1000;
  const need = Number(requiredSec ?? 0);
  if (avail >= need) {
    return {cls: 'bd-cand-fit-ok', text: `够 ${Math.round(avail)} 秒`};
  }
  const short = Math.max(1, Math.ceil(need - avail));
  return {cls: 'bd-cand-fit-short', text: `只有 ${Math.floor(avail)} 秒，差 ${short} 秒`};
}

function getShotFieldValue(shot, field) {
  if (!shot) return undefined;
  if (field === 'asset') return shot.asset ?? null;
  if (field === 'reshoot') return Boolean(shot.reshoot);
  if (field === 'seconds') return shot.seconds;
  return String(shot[field] ?? '');
}

export async function mount(ctx) {
  ensureBoardStyles();
  const draftBag = ctx.draft && typeof ctx.draft === 'object' ? ctx.draft : (ctx.draft = {});
  const projectId = ctx.projectId;

  let viewMode = readStoredView(projectId, draftBag);
  let sheet = null;
  let board = null;
  let boardVersion = 0;
  let disposed = false;
  let lastReadState = null; // null | 'error' | 'denied' | 'offline'
  let lastReadErrorCode = '';
  let frame = null;
  let clipView = null;
  let clipShotId = null;
  let clipDetailPending = null;
  let clipDetailSeq = 0;

  const thumbs = new Map();
  const thumbInflight = new Set();
  const rowCache = new Map(); // shotId -> {el, sig}
  const shownWas = new Set();

  function findShot(shotId) {
    const shots = Array.isArray(board?.shots) ? board.shots : [];
    return shots.find(s => s.id === shotId) || null;
  }

  function buildCellMsgEl(key) {
    const st = cells.state(key);
    if (!st) return null;
    const box = el('div', st.kind === 'saving' ? 'bd-cell-msg bd-cell-msg-saving ty-note' : 'bd-cell-msg ty-note');
    box.dataset.bdCellMsg = key;
    box.setAttribute('role', st.kind === 'saving' ? 'status' : 'alert');
    box.append(el('p', '', st.text || ''));
    if (st.kind === 'taken') {
      const acts = el('div', 'bd-cell-msg-acts');
      const mineBtn = el('button', 'bd-link ty-note', '用我的');
      mineBtn.type = 'button';
      mineBtn.dataset.bdKeep = 'mine';
      mineBtn.addEventListener('click', () => cells.keep(key, 'mine'));
      const theirsBtn = el('button', 'bd-link ty-note', '用那边的');
      theirsBtn.type = 'button';
      theirsBtn.dataset.bdKeep = 'theirs';
      theirsBtn.addEventListener('click', () => cells.keep(key, 'theirs'));
      acts.append(mineBtn, theirsBtn);
      box.append(acts);
    }
    return box;
  }

  function updateCellUI(key) {
    if (disposed) return;
    const {shotId, field} = parseCellKey(key);
    const cached = rowCache.get(shotId);
    if (!cached?.el) return;
    const rowEl = cached.el;

    // Remove previous message box for this exact cell key only.
    const existing = rowEl.querySelector(`[data-bd-cell-msg="${CSS.escape(key)}"]`);
    const nextMsg = buildCellMsgEl(key);
    if (existing) {
      if (nextMsg) existing.replaceWith(nextMsg);
      else existing.remove();
    } else if (nextMsg) {
      const host = rowEl.querySelector(`[data-bd-cell-host="${CSS.escape(key)}"]`);
      if (host) host.append(nextMsg);
      else {
        nextMsg.classList.add('bd-row-err');
        rowEl.append(nextMsg);
      }
    }

    // If cell was cleared (e.g. saved or chose 'theirs') and not focused, align UI to server.
    if (cells.value(key) === undefined && cells.state(key) === null) {
      if ((field === 'asset' || field === 'reshoot') && board) {
        renderBoardIncremental(board);
        return;
      }
      const fieldEl = rowEl.querySelector(`[data-bd-field="${CSS.escape(field)}"]`);
      const shot = findShot(shotId);
      if (fieldEl && shot && document.activeElement !== fieldEl) {
        const emptyLabel = field === 'narration' ? '没有旁白' : (field === 'screenText' || field === 'sound' ? '无' : '');
        const srvText = String(getShotFieldValue(shot, field) ?? '');
        if (!srvText && emptyLabel) {
          fieldEl.textContent = emptyLabel;
          fieldEl.classList.add('bd-narration-empty');
        } else {
          fieldEl.textContent = srvText;
          fieldEl.classList.remove('bd-narration-empty');
        }
      }
    }
  }

  const cells = createCellSave({
    op: 'script.shot',
    run: deskRun,
    payload: (key, value) => {
      const {shotId, field} = parseCellKey(key);
      return {projectId, shotId, change: {[field]: value}};
    },
    version: () => boardVersion,
    serverValue: key => {
      const {shotId, field} = parseCellKey(key);
      return getShotFieldValue(findShot(shotId), field);
    },
    reread: async () => {
      const res = await deskRun('script.show', {projectId, page: 'board'});
      const data = res?.data ?? res;
      if (data?.board && Array.isArray(data.board.shots)) {
        sheet = data;
        board = data.board;
        if (Number(data.board.version) > 0) boardVersion = Number(data.board.version);
        if (!disposed) applyBoardData(data.board);
      }
    },
    onData: data => {
      if (disposed) return false;
      if (data && Array.isArray(data.shots)) {
        applyBoardData(data);
        return true;
      }
      return false;
    },
    store: draftBag,
    storeKey: 'boardCells',
    onChange: key => updateCellUI(key),
  });

  // Root card
  const card = el('section', 'box bd-card');
  card.hidden = true;
  card.dataset.designId = 'board-table';
  card.dataset.designComponent = 'board-table';
  card.dataset.designComponentTier = 'new';

  const cardHead = el('header', 'bd-head');
  const headInfo = el('div', 'bd-head-info');
  const headTitle = el('h2', 'ty-secondary-page-title', '分镜');
  const headSub = el('small', 'pp ty-note bd-sub', '');
  headInfo.append(headTitle, headSub);

  const headActs = el('div', 'bd-head-acts');
  const segWrap = el('div', 'bd-seg');
  segWrap.setAttribute('role', 'group');
  segWrap.setAttribute('aria-label', '视图');
  const compactBtn = el('button', 'ty-note', '精简');
  compactBtn.type = 'button';
  const fullBtn = el('button', 'ty-note', '全部');
  fullBtn.type = 'button';
  segWrap.append(compactBtn, fullBtn);

  const followBtn = el('button', 'btn ty-note sm', '重新生成');
  followBtn.type = 'button';
  headActs.append(segWrap, followBtn);
  cardHead.append(headInfo, headActs);

  const colsHead = el('div', 'bd-cols ty-label');
  for (const label of ['镜', '画面', '拍什么', '旁白', '用哪段素材']) {
    colsHead.append(el('span', '', label));
  }

  const listEl = el('ol', 'bd-list');
  card.append(cardHead, colsHead, listEl);

  // Bottom dock
  const dockBar = el('div', 'bd-dock');
  dockBar.hidden = true;
  dockBar.dataset.designId = 'board-bar';
  dockBar.dataset.designComponent = 'actionbar';
  dockBar.dataset.designComponentTier = 'variant';
  dockBar.dataset.designComponentBase = 'summary';
  const dockInfo = el('div', 'bd-dock-info');
  const dockStrong = el('strong', 'ty-row-title', '画面都齐了');
  const dockNote = el('small', 'pp ty-note', '可以接着看剪辑方案');
  dockInfo.append(dockStrong, dockNote);
  const backBtn = el('button', 'btn ty-body', '回去改稿');
  backBtn.type = 'button';
  backBtn.addEventListener('click', () => ctx.go?.('script'));
  const planBtn = el('button', 'btn ty-row-title pri', '看剪辑方案');
  planBtn.type = 'button';
  planBtn.addEventListener('click', () => ctx.go?.('plan'));
  dockBar.append(dockInfo, backBtn, planBtn);

  function canEditBoard() {
    if (!sheet?.canEdit) return true;
    return sheet.canEdit.board !== false;
  }

  function updateViewButtons() {
    compactBtn.setAttribute('aria-pressed', String(viewMode === 'compact'));
    fullBtn.setAttribute('aria-pressed', String(viewMode === 'full'));
  }

  function setViewMode(nextMode) {
    if (viewMode === nextMode) return;
    viewMode = nextMode;
    saveStoredView(projectId, draftBag, nextMode);
    updateViewButtons();
    if (board) renderBoardIncremental(board);
  }

  compactBtn.addEventListener('click', () => setViewMode('compact'));
  fullBtn.addEventListener('click', () => setViewMode('full'));
  updateViewButtons();

  function updateHeaderAndDock() {
    if (!board) return;
    const shots = Array.isArray(board.shots) ? board.shots : [];
    const dueIds = shots.filter(s => s.due).map(s => s.id);
    const followsVer = board.followsScript;
    if (dueIds.length > 0) {
      headSub.textContent = followsVer != null
        ? `${shots.length} 镜，${dueIds.length} 镜还是按第 ${followsVer} 版配的`
        : `${shots.length} 镜，${dueIds.length} 镜要换`;
      followBtn.textContent = `只换这 ${dueIds.length} 镜`;
      followBtn.dataset.followMode = 'due';
    } else {
      const sec = Math.round(Number(board.seconds ?? 0));
      headSub.textContent = followsVer != null
        ? `${shots.length} 镜，约 ${sec} 秒，跟着口播稿第 ${followsVer} 版`
        : `${shots.length} 镜，约 ${sec} 秒`;
      followBtn.textContent = '重新生成';
      followBtn.dataset.followMode = 'all';
    }

    const missing = Array.isArray(board.missing) ? board.missing : [];
    if (missing.length > 0) {
      dockStrong.textContent = `还缺第 ${missing.join('、')} 镜的画面`;
      dockNote.textContent = '缺着也能往下走，出初版时那一镜先留空';
    } else {
      dockStrong.textContent = '画面都齐了';
      dockNote.textContent = '可以接着看剪辑方案';
    }
  }

  function flushActiveCell() {
    if (disposed) return;
    const active = document.activeElement;
    if (!active || !listEl.contains(active)) return;
    const field = active.dataset?.bdField;
    const rowEl = active.closest('[data-shot-id]');
    const shotId = rowEl?.dataset?.shotId;
    if (!field || !shotId) return;
    const emptyLabel = active.dataset?.bdEmptyLabel || '';
    let nextText = (active.textContent || '').replace(/\r?\n/g, ' ').trim();
    if (emptyLabel && active.classList.contains('bd-narration-empty') && nextText === emptyLabel) {
      nextText = '';
    }
    cells.set(cellKey(shotId, field), nextText);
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

  async function runFollow(payload) {
    followBtn.disabled = true;
    try {
      const res = await deskRun('script.follow', {
        projectId,
        baseVersion: boardVersion,
        ...payload,
      });
      const nextBoard = res?.data ?? res;
      if (disposed) return;
      if (nextBoard && Array.isArray(nextBoard.shots)) {
        applyBoardData(nextBoard);
      } else {
        await frame?.refresh({silent: true});
      }
    } catch (error) {
      if (!disposed) frame?.say(actionErrorText(error));
    } finally {
      if (!disposed) followBtn.disabled = false;
    }
  }

  followBtn.addEventListener('click', () => {
    if (!board) return;
    const dueIds = (board.shots || []).filter(s => s.due).map(s => s.id);
    if (dueIds.length > 0) {
      void runFollow({shotIds: dueIds});
    } else {
      void runFollow({all: true});
    }
  });

  function shotThumbUrl(shot) {
    if (!shot?.asset || shot.assetMissing) return '';
    const direct = safeImageUrl(shot.image);
    if (direct) return direct;
    const info = thumbs.get(thumbKey(shot.asset));
    if (info?.state === 'ready') return safeImageUrl(info.src) || '';
    return '';
  }

  function shotSegment(shot) {
    const start = shot?.asset?.startMs;
    if (start == null || !Number.isFinite(Number(start)) || Number(start) < 0) return null;
    const startMs = Math.round(Number(start));
    const sec = Number(shot?.seconds ?? 0);
    const durMs = Number.isFinite(sec) && sec > 0 ? Math.round(sec * 1000) : 0;
    const endMs = durMs > 0
      ? startMs + durMs
      : (shot?.asset?.endMs != null && Number.isFinite(Number(shot.asset.endMs))
        ? Math.round(Number(shot.asset.endMs))
        : startMs);
    return {startMs, endMs};
  }

  function findShotLookBtn(shotId) {
    if (!shotId) return null;
    const entry = rowCache.get(shotId);
    return entry?.el?.querySelector('[data-bd-look]') || null;
  }

  function findShotSwapBtn(shotId) {
    if (!shotId) return null;
    const entry = rowCache.get(shotId);
    return entry?.el?.querySelector('[data-bd-swap]') || null;
  }

  function buildClipStub(shot) {
    const asset = shot.asset || {};
    return {
      assetId: String(asset.assetId || ''),
      version: Number(asset.version ?? 1),
      title: asset.label || asset.title || '已选素材',
      facts: '',
      line: '正在读详情...',
      thumbSrc: shotThumbUrl(shot),
      frame: '',
      clipUrl: '',
      tags: [],
      _shotId: shot.id,
      _shotNo: shot.no,
      _seconds: shot.seconds,
    };
  }

  function closeActiveClipView() {
    clipDetailPending?.abort();
    clipDetailPending = null;
    clipDetailSeq += 1;
    if (clipView) {
      const view = clipView;
      clipView = null;
      clipShotId = null;
      view.dispose();
    }
  }

  function openShotClipView(shotId, trigger) {
    if (disposed || !board) return;
    const shots = (Array.isArray(board.shots) ? board.shots : [])
      .filter(s => s?.asset?.assetId && !s.assetMissing);
    const startIdx = shots.findIndex(s => s.id === shotId);
    if (startIdx < 0) return;

    closeActiveClipView();

    const viewItems = shots.map(buildClipStub);
    const originShotId = shotId;
    const originTrigger = trigger instanceof HTMLElement ? trigger : findShotLookBtn(shotId);
    let skipCloseFocus = false;
    let userPickedSeg = false;

    clipShotId = shotId;

    async function loadShotDetail(targetShotId, idx) {
      const stub = viewItems[idx];
      if (!stub?.assetId || !clipView) return;
      clipDetailPending?.abort();
      const controller = new AbortController();
      clipDetailPending = controller;
      const seq = ++clipDetailSeq;
      const reqSignal = ctx.signal && typeof AbortSignal?.any === 'function'
        ? AbortSignal.any([ctx.signal, controller.signal])
        : controller.signal;
      const assetId = stub.assetId;
      const version = Number.isInteger(stub.version) ? stub.version : 1;

      try {
        const res = await ctx.run('assets.show', {assetId, version}, {signal: reqSignal});
        if (disposed || reqSignal.aborted || seq !== clipDetailSeq || !clipView || clipShotId !== targetShotId) return;
        const payload = res?.data ?? res;
        const detail = payload?.asset;
        if (!detail || (detail.assetId && detail.assetId !== assetId)) {
          throw new Error('missing_asset_detail');
        }
        const latestShot = findShot(targetShotId) || shots[idx];
        const detailSegs = Array.isArray(detail.segments) && detail.segments.length
          ? detail.segments
          : (Array.isArray(payload?.segments) ? payload.segments : []);
        const shotSeg = shotSegment(latestShot);
        let segments = detailSegs;
        if (shotSeg && detailSegs.length > 0) {
          const hasExact = detailSegs.some(
            s => s && s.startMs === shotSeg.startMs && s.endMs === shotSeg.endMs
          );
          if (!hasExact) {
            segments = [{...shotSeg, visual: latestShot.visual || latestShot.title || `第 ${latestShot.no} 镜`}, ...detailSegs];
          }
        }
        const merged = {
          ...stub,
          ...detail,
          assetId,
          version: Number(detail.version ?? version),
          title: detail.title || stub.title,
          line: '',
          thumbSrc: stub.thumbSrc,
          frame: detail.frame || stub.thumbSrc,
          clipUrl: detail.clipUrl || '',
          places: detail.places ?? stub.places,
          tags: [],
          segments,
          _shotId: targetShotId,
          _shotNo: latestShot?.no ?? stub._shotNo,
          _seconds: latestShot?.seconds ?? stub._seconds,
          _detailError: false,
        };
        viewItems[idx] = merged;
        const patch = {item: merged, items: viewItems, index: idx};
        if (!userPickedSeg) patch.segment = shotSeg;
        clipView.update(patch);
      } catch {
        if (disposed || reqSignal.aborted || seq !== clipDetailSeq || !clipView || clipShotId !== targetShotId) return;
        const failed = {
          ...stub,
          frame: '',
          clipUrl: '',
          facts: '',
          line: '这个素材的详情没读到，关掉再点一次',
          tags: [],
          _detailError: true,
        };
        viewItems[idx] = failed;
        clipView.update({item: failed, items: viewItems, index: idx});
      } finally {
        if (clipDetailPending === controller) clipDetailPending = null;
      }
    }

    clipView = openClipView({
      item: viewItems[startIdx],
      items: viewItems,
      index: startIdx,
      segment: shotSegment(shots[startIdx]),
      returnFocusTo: originTrigger,
      ariaLabel: '看一个素材',
      hideProject: true,
      segHint: '点哪段放哪段',
      isVideo: cur => Boolean(cur?.clipUrl),
      segments: cur => Array.isArray(cur?.segments) ? cur.segments : [],
      frameUrl: cur => cur?.frame || cur?.thumbSrc || '',
      clipUrl: cur => cur?.clipUrl || '',
      footer: {
        primaryLabel: '换一段',
        note: cur => {
          const latest = findShot(cur?._shotId);
          const no = latest?.no ?? cur?._shotNo ?? '';
          const sec = latest?.seconds ?? cur?._seconds ?? 0;
          return `第 ${no} 镜，${formatSeconds(sec)}`;
        },
        onPrimary: (cur, _seg, api) => {
          const targetId = cur?._shotId;
          const latestShot = findShot(targetId);
          const nextTrigger = findShotLookBtn(targetId) || findShotSwapBtn(targetId);
          skipCloseFocus = true;
          api.close();
          if (latestShot) openSwapDialog(latestShot, nextTrigger);
        },
      },
      onSelectSegment: () => {
        userPickedSeg = true;
      },
      onNavigate: (nextItem, nextIdx) => {
        if (!clipView || !nextItem) return;
        clipShotId = nextItem._shotId;
        userPickedSeg = false;
        const latestShot = findShot(clipShotId) || shots[nextIdx];
        if (nextItem._detailError) {
          viewItems[nextIdx] = buildClipStub(latestShot);
          clipView.update({
            item: viewItems[nextIdx],
            items: viewItems,
            index: nextIdx,
            segment: shotSegment(latestShot),
          });
        } else {
          const seg = shotSegment(latestShot);
          if (seg) {
            clipView.update({item: viewItems[nextIdx], items: viewItems, index: nextIdx, segment: seg});
          }
        }
        void loadShotDetail(clipShotId, nextIdx);
      },
      onClose: () => {
        clipDetailPending?.abort();
        clipDetailPending = null;
        clipDetailSeq += 1;
        clipView = null;
        clipShotId = null;
        if (disposed || skipCloseFocus) return;
        if (!originTrigger?.isConnected) {
          const freshBtn = findShotLookBtn(originShotId) || findShotSwapBtn(originShotId);
          if (freshBtn?.isConnected) {
            try { freshBtn.focus({preventScroll: true}); } catch {}
          }
        }
      },
    });

    void loadShotDetail(shotId, startIdx);
  }

  function paintThumbBox(box, shot) {
    if (!shot.asset || shot.assetMissing) {
      box.className = 'bd-pic bd-pic-empty';
      box.innerHTML = PHOTO_SVG;
      return;
    }
    let src = safeImageUrl(shot.image);
    if (!src) {
      const key = thumbKey(shot.asset);
      const info = thumbs.get(key);
      if (!info) {
        box.className = 'bd-pic bd-pic-wait';
        box.replaceChildren();
        return;
      }
      src = info.state === 'ready' ? safeImageUrl(info.src) : null;
      if (!src) {
        box.className = 'bd-pic bd-pic-bad ty-label';
        box.textContent = '这张读不出来';
        return;
      }
    }
    const label = `放大看第 ${shot.no} 镜`;
    const existing = box.querySelector('[data-bd-look]');
    if (existing && existing.dataset.bdThumbSrc === src) {
      if (existing.getAttribute('aria-label') !== label) {
        existing.setAttribute('aria-label', label);
      }
      return;
    }
    box.className = 'bd-pic';
    box.replaceChildren();
    const btn = el('button', 'bd-look');
    btn.type = 'button';
    btn.dataset.bdLook = '';
    btn.dataset.bdThumbSrc = src;
    btn.setAttribute('aria-label', label);
    const img = new Image();
    img.alt = '';
    img.onerror = () => {
      box.className = 'bd-pic bd-pic-bad ty-label';
      box.textContent = '这张读不出来';
    };
    img.src = src;
    btn.append(img);
    btn.addEventListener('click', () => openShotClipView(shot.id, btn));
    box.append(btn);
  }

  async function loadThumbsBatched(refs, onBatch) {
    const missing = [];
    const seen = new Set();
    for (const ref of refs) {
      if (!ref?.assetId) continue;
      const norm = {assetId: ref.assetId, version: Number(ref.version ?? 1)};
      const key = thumbKey(norm);
      if (thumbs.has(key) || thumbInflight.has(key) || seen.has(key)) continue;
      seen.add(key);
      missing.push(norm);
    }
    if (!missing.length) return;
    for (let i = 0; i < missing.length; i += THUMB_BATCH_SIZE) {
      if (disposed) return;
      const chunk = missing.slice(i, i + THUMB_BATCH_SIZE);
      for (const item of chunk) thumbInflight.add(thumbKey(item));
      try {
        const res = await ctx.run('assets.thumbnail', {assetVersions: chunk});
        const images = res?.data?.images || [];
        const returned = new Set();
        for (const img of images) {
          const key = thumbKey(img);
          thumbs.set(key, img);
          returned.add(key);
        }
        // Only cache explicit server responses; missing items from a 200 response are truly missing.
        for (const item of chunk) {
          const key = thumbKey(item);
          if (!returned.has(key)) {
            thumbs.set(key, {assetId: item.assetId, version: item.version, state: 'missing'});
          }
        }
      } catch {
        // Request failure (network blip etc.): do NOT cache as unreadable; retry next refresh.
      } finally {
        for (const item of chunk) thumbInflight.delete(thumbKey(item));
      }
      if (!disposed) onBatch();
    }
  }

  function makeEditableCell(node, shot, field, emptyLabel) {
    const editable = canEditBoard();
    const key = cellKey(shot.id, field);
    const wrap = el('div', 'bd-cell-wrap');
    wrap.dataset.bdCellHost = key;

    const unsaved = cells.value(key);
    const value = unsaved !== undefined ? String(unsaved) : String(getShotFieldValue(shot, field) ?? '');
    if (!value && emptyLabel) {
      node.textContent = emptyLabel;
      node.classList.add('bd-narration-empty');
    } else {
      node.textContent = value;
    }
    node.dataset.bdField = field;
    if (emptyLabel) node.dataset.bdEmptyLabel = emptyLabel;

    if (!editable) {
      node.setAttribute('contenteditable', 'false');
    } else {
      node.classList.add('bd-edit');
      node.setAttribute('contenteditable', 'plaintext-only');
      node.addEventListener('focus', () => {
        if (emptyLabel && node.classList.contains('bd-narration-empty')) {
          node.textContent = '';
          node.classList.remove('bd-narration-empty');
        }
      });
      node.addEventListener('blur', () => {
        const nextText = (node.textContent || '').replace(/\r?\n/g, ' ').trim();
        const curSrv = String(getShotFieldValue(findShot(shot.id), field) ?? '').trim();
        if (!nextText && emptyLabel) {
          node.textContent = emptyLabel;
          node.classList.add('bd-narration-empty');
        }
        cells.set(key, nextText);
        if (nextText === curSrv && cells.value(key) === undefined && !nextText && emptyLabel) {
          node.textContent = emptyLabel;
          node.classList.add('bd-narration-empty');
        }
      });
    }

    wrap.append(node);
    const msg = buildCellMsgEl(key);
    if (msg) wrap.append(msg);
    return wrap;
  }

  async function handleUseProposal(shot, accept) {
    const prop = shot.proposal;
    if (!prop?.askId) return;
    try {
      await deskRun('script.use', {
        projectId,
        askId: prop.askId,
        baseVersion: boardVersion,
        items: [{id: shot.id, use: Boolean(accept)}],
      });
      if (disposed) return;
      frame?.say(accept ? '已按这句更新' : '已跳过这处改法');
      await frame?.refresh({silent: true});
    } catch (error) {
      if (!disposed) frame?.say(actionErrorText(error));
    }
  }

  function buildProposalFieldEl(tag, cls, fieldSpec) {
    const node = el(tag, cls);
    appendRuns(node, fieldSpec.runs, fieldSpec.text);
    return node;
  }

  function buildRow(shot) {
    const editable = canEditBoard();
    const propFields = proposalFieldsMap(shot);
    const hasProp = Boolean(propFields);
    const showOrig = shownWas.has(shot.id);
    const titleTrim = String(shot.title ?? '').trim();
    const visualTrim = String(shot.visual ?? '').trim();
    const dedupeVisual = !editable && !propFields?.visual && titleTrim !== '' && titleTrim === visualTrim;

    const li = el('li', 'bd-row');
    li.dataset.shotId = shot.id;
    if (shot.due) li.classList.add('bd-row-due');
    else if (hasProp) li.classList.add('bd-row-ai');

    // Col 1: shot number & seconds
    const colNo = el('div', 'bd-no');
    colNo.append(el('b', 'ty-row-title', String(shot.no)));
    colNo.append(el('small', 'ty-note', formatSeconds(shot.seconds)));

    // Col 2: thumbnail
    const pic = el('div', 'bd-pic');
    pic.dataset.bdThumb = '';
    paintThumbBox(pic, shot);

    // Col 3: title + visual (plus one unified AI meta area per shot)
    const colWhat = el('div', 'bd-what');
    if (propFields?.title) {
      colWhat.append(buildProposalFieldEl('b', 'bd-title ty-row-title', propFields.title));
    } else if (titleTrim || editable) {
      colWhat.append(makeEditableCell(el('b', 'bd-title ty-row-title'), shot, 'title', ''));
    }

    if (propFields?.visual) {
      colWhat.append(buildProposalFieldEl('p', 'bd-visual ty-note', propFields.visual));
    } else if (!dedupeVisual) {
      colWhat.append(makeEditableCell(el('p', 'bd-visual ty-note'), shot, 'visual', ''));
    }

    // Col 4: narration (+ due tip + unread notice)
    const colSay = el('div', 'bd-say');
    if (propFields?.narration) {
      colSay.append(buildProposalFieldEl('p', 'bd-narration ty-body', propFields.narration));
    } else {
      colSay.append(makeEditableCell(el('p', 'bd-narration ty-body'), shot, 'narration', '没有旁白'));
    }
    if (shot.due) {
      colSay.append(el('small', 'bd-due-tip ty-note', '稿子改了，这一镜还没跟上'));
    }
    if (Array.isArray(shot.unread) && shot.unread.length > 0) {
      colSay.append(el('small', 'bd-unread ty-note', `有 ${shot.unread.length} 行没认出来`));
    }

    // One 「看原来的」 button & notes per shot covering all modified fields
    if (hasProp) {
      const wasEntries = PROPOSAL_FIELD_ORDER
        .filter(f => propFields[f] && propFields[f].was != null)
        .map(f => ({field: f, label: FIELD_LABELS[f] || f, was: String(propFields[f].was)}));
      const meta = el('div', 'bd-ai-meta');
      if (wasEntries.length > 0) {
        const wasBtn = el('button', 'bd-link ty-note', showOrig ? '收起原来的' : '看原来的');
        wasBtn.type = 'button';
        wasBtn.dataset.bdWasToggle = '';
        wasBtn.addEventListener('click', () => {
          if (shownWas.has(shot.id)) shownWas.delete(shot.id);
          else shownWas.add(shot.id);
          renderBoardIncremental(board);
        });
        meta.append(wasBtn);
        if (showOrig) {
          const wasBox = el('div', 'bd-ai-was-box');
          for (const entry of wasEntries) {
            wasBox.append(el('small', 'bd-ai-was ty-note', `原来 · ${entry.label}：${entry.was}`));
          }
          meta.append(wasBox);
        }
      }
      if (Array.isArray(shot.proposal?.invented) && shot.proposal.invented.length > 0) {
        meta.append(el('small', 'bd-ai-note ty-note', '是 AI 编的，用之前换成真事'));
      }
      if (shot.proposal?.moved) {
        meta.append(el('small', 'bd-ai-note ty-note', '这一镜后来改过，用了会盖掉'));
      }
      if (meta.childElementCount > 0) {
        (propFields.visual || propFields.title || !propFields.narration ? colWhat : colSay).append(meta);
      }
    }

    // Col 5: asset / missing actions
    const colAsset = el('div', 'bd-asset');
    colAsset.dataset.bdCellHost = cellKey(shot.id, 'asset');
    if (!shot.asset || shot.assetMissing) {
      colAsset.append(el('span', 'bd-miss-txt ty-note', shot.assetMissing && shot.note ? shot.note : '还没有这个画面'));
      const findBtn = el('button', 'btn sm ty-note', '去找素材');
      findBtn.type = 'button';
      findBtn.dataset.bdSwap = '';
      findBtn.addEventListener('click', () => openSwapDialog(shot, findBtn));
      const acts = el('div', 'bd-asset-acts');
      acts.append(findBtn);
      const reshootBtn = el('button', 'btn ty-note bare sm bd-link', shot.reshoot ? '记到补拍了' : '记到补拍');
      reshootBtn.type = 'button';
      reshootBtn.dataset.bdReshoot = '';
      reshootBtn.addEventListener('click', () => {
        cells.set(cellKey(shot.id, 'reshoot'), !shot.reshoot);
      });
      acts.append(reshootBtn);
      if (shot.reshoot) {
        const cancelBtn = el('button', 'btn ty-note bare sm bd-link', '取消');
        cancelBtn.type = 'button';
        cancelBtn.addEventListener('click', () => {
          cells.set(cellKey(shot.id, 'reshoot'), false);
        });
        acts.append(cancelBtn);
      }
      colAsset.append(acts);
    } else {
      colAsset.append(el('span', 'bd-asset-lbl ty-note', formatAssetLabel(shot.asset)));
      const swapBtn = el('button', 'btn ty-note bare sm bd-link', '换一段');
      swapBtn.type = 'button';
      swapBtn.dataset.bdSwap = '';
      swapBtn.addEventListener('click', () => openSwapDialog(shot, swapBtn));
      colAsset.append(swapBtn);
    }
    const assetMsg = buildCellMsgEl(cellKey(shot.id, 'asset'));
    if (assetMsg) colAsset.append(assetMsg);
    const reshootMsg = buildCellMsgEl(cellKey(shot.id, 'reshoot'));
    if (reshootMsg) colAsset.append(reshootMsg);

    li.append(colNo, pic, colWhat, colSay, colAsset);

    // Extra row for 全部 view: 屏幕字 & 声音
    if (viewMode === 'full') {
      const extra = el('div', 'bd-extra ty-note');
      const stWrap = el('div', 'bd-extra-item');
      stWrap.dataset.bdCellHost = cellKey(shot.id, 'screenText');
      const stLine = el('span', 'bd-extra-line');
      stLine.append(el('span', 'bd-extra-lbl', '屏幕字'));
      if (propFields?.screenText) {
        stLine.append(buildProposalFieldEl('span', 'bd-extra-val', propFields.screenText));
        stWrap.append(stLine);
      } else {
        stLine.append(makeEditableCell(el('span', 'bd-extra-val'), shot, 'screenText', '无'));
        stWrap.append(stLine);
      }

      const sndWrap = el('div', 'bd-extra-item');
      sndWrap.dataset.bdCellHost = cellKey(shot.id, 'sound');
      const sndLine = el('span', 'bd-extra-line');
      sndLine.append(el('span', 'bd-extra-lbl', '声音'));
      if (propFields?.sound) {
        sndLine.append(buildProposalFieldEl('span', 'bd-extra-val', propFields.sound));
        sndWrap.append(sndLine);
      } else {
        sndLine.append(makeEditableCell(el('span', 'bd-extra-val'), shot, 'sound', '无'));
        sndWrap.append(sndLine);
      }
      extra.append(stWrap, sndWrap);
      li.append(extra);
    }

    // One pair of AI accept / reject buttons per shot
    if (hasProp && editable) {
      const aiActs = el('div', 'bd-ai-acts');
      const useBtn = el('button', 'btn sm ty-note', '用这句');
      useBtn.type = 'button';
      useBtn.dataset.bdUse = '1';
      useBtn.addEventListener('click', () => { void handleUseProposal(shot, true); });
      const skipBtn = el('button', 'bd-link ty-note', '不要');
      skipBtn.type = 'button';
      skipBtn.dataset.bdUse = '0';
      skipBtn.addEventListener('click', () => { void handleUseProposal(shot, false); });
      aiActs.append(useBtn, skipBtn);
      li.append(aiActs);
    }

    return li;
  }

  function refreshAllThumbs() {
    if (disposed || !board) return;
    for (const shot of board.shots || []) {
      const entry = rowCache.get(shot.id);
      if (!entry?.el) continue;
      const box = entry.el.querySelector('[data-bd-thumb]');
      if (box) paintThumbBox(box, shot);
    }
  }

  function rowHasDirtyCell(shotId) {
    for (const field of ['title', 'visual', 'narration', 'screenText', 'sound', 'asset', 'reshoot']) {
      const k = cellKey(shotId, field);
      if (cells.value(k) !== undefined || cells.state(k) !== null) return true;
    }
    return false;
  }

  function renderBoardIncremental(data) {
    if (disposed) return;
    const shots = Array.isArray(data?.shots) ? data.shots : [];
    const editable = canEditBoard();
    const activeEl = document.activeElement;
    const seenIds = new Set();

    shots.forEach((shot, idx) => {
      seenIds.add(shot.id);
      const sig = shotSignature(shot, viewMode, editable, shownWas.has(shot.id));
      const cached = rowCache.get(shot.id);
      const focusedInside = Boolean(cached?.el && activeEl && cached.el.contains(activeEl) && activeEl.matches?.('[contenteditable="plaintext-only"],[contenteditable="true"],input,textarea'));
      const hasDirty = rowHasDirtyCell(shot.id);

      if (cached && (cached.sig === sig || focusedInside || hasDirty)) {
        const curAt = listEl.children[idx];
        if (curAt !== cached.el) listEl.insertBefore(cached.el, curAt || null);
        return;
      }

      const row = buildRow(shot);
      if (cached?.el && cached.el.parentNode === listEl) {
        cached.el.replaceWith(row);
      } else {
        const curAt = listEl.children[idx];
        listEl.insertBefore(row, curAt || null);
      }
      rowCache.set(shot.id, {el: row, sig});
    });

    for (const [id, cached] of rowCache.entries()) {
      if (!seenIds.has(id)) {
        cached.el.remove();
        rowCache.delete(id);
      }
    }

    updateHeaderAndDock();

    // FE-01: table renders FIRST; thumbnails load asynchronously in batches.
    const refs = shots
      .filter(s => s.asset && !s.assetMissing && !safeImageUrl(s.image))
      .map(s => ({assetId: s.asset.assetId, version: Number(s.asset.version ?? 1)}));
    if (refs.length) {
      void loadThumbsBatched(refs, refreshAllThumbs);
    }
  }

  function applyBoardData(nextBoard) {
    if (disposed) return;
    board = nextBoard;
    if (Number(nextBoard?.version) > 0) {
      boardVersion = Number(nextBoard.version);
    }
    const shots = Array.isArray(nextBoard?.shots) ? nextBoard.shots : [];
    const stateSlot = ctx.root.querySelector('.sf-state');
    if (shots.length === 0) {
      card.hidden = true;
      dockBar.hidden = true;
      if (stateSlot) {
        stateSlot.hidden = false;
        const h = stateSlot.querySelector('strong');
        const p = stateSlot.querySelector('p');
        const btn = stateSlot.querySelector('[data-state-action]');
        if (h) h.textContent = '还没有分镜';
        if (p) p.textContent = '照口播稿排一版，就能配素材';
        if (btn) {
          btn.textContent = '照口播稿排一版';
          btn.onclick = () => { void runFollow({all: true}); };
        }
      }
      return;
    }
    if (stateSlot && !lastReadState) {
      stateSlot.hidden = true;
      stateSlot.replaceChildren();
    }
    card.hidden = false;
    dockBar.hidden = false;
    renderBoardIncremental(nextBoard);
    cells.resume();
  }

  function openSwapDialog(shot, trigger) {
    const body = el('div', 'bd-swap-body');
    const grid = el('div', 'bd-swap-grid');

    // Left brief (deduplicate visual if identical to title)
    const brief = el('div', 'bd-swap-brief');
    const briefTitle = (shot.title || `第 ${shot.no} 镜`).trim();
    const briefVis = (shot.visual || '').trim();
    brief.append(el('small', 'bd-swap-brief-lbl ty-label', '这一镜'));
    brief.append(el('b', 'ty-row-title', briefTitle));
    if (briefVis && briefVis !== briefTitle) brief.append(el('span', 'bd-swap-brief-vis ty-note', briefVis));
    if (shot.narration) brief.append(el('p', 'bd-swap-brief-nar ty-reading-body', shot.narration));
    brief.append(el('small', 'bd-swap-brief-sec ty-note', `要 ${formatSeconds(shot.seconds)}`));

    // Right search + results
    const main = el('div', 'bd-swap-main');
    const searchForm = el('form', 'bd-swap-search');
    const input = document.createElement('input');
    input.type = 'search';
    input.value = shot.visual || '';
    input.placeholder = '输入想找的画面词';
    input.setAttribute('aria-label', '搜索素材');
    const searchBtn = el('button', 'btn sm ty-note', '找一找');
    searchBtn.type = 'submit';
    searchForm.append(input, searchBtn);

    const tip = el('p', 'bd-swap-tip ty-note', '正在素材库里找...');
    const candBox = el('div', '');
    main.append(searchForm, tip, candBox);
    grid.append(brief, main);

    // Footer (stays visible on mobile while grid scrolls)
    const foot = el('div', 'bd-swap-foot');
    const reshootBtn = el('button', 'bd-link ty-note', shot.reshoot ? '记到补拍了' : '记到补拍');
    reshootBtn.type = 'button';
    const libBtn = el('button', 'btn ty-body', '去素材库自己找');
    libBtn.type = 'button';
    foot.append(reshootBtn, libBtn);
    body.append(grid, foot);

    const dialog = openSheet({
      title: `换第 ${shot.no} 镜的画面`,
      body,
      trigger,
    });

    let dialogClosed = false;
    dialog.addEventListener('close', () => { dialogClosed = true; }, {once: true});

    reshootBtn.addEventListener('click', () => {
      cells.set(cellKey(shot.id, 'reshoot'), true);
      dialog.close();
    });
    libBtn.addEventListener('click', () => {
      dialog.close();
      ctx.go?.('library', {draft: {query: input.value.trim()}});
    });

    let searchSeq = 0;
    let currentCands = [];

    function paintCandThumbs() {
      if (dialogClosed || disposed) return;
      candBox.querySelectorAll('[data-cand-key]').forEach(box => {
        const key = box.dataset.candKey;
        const info = thumbs.get(key);
        box.className = 'bd-cand-thumb';
        box.replaceChildren();
        if (!info) return;
        const src = safeImageUrl(info.src);
        if (info.state !== 'ready' || !src) {
          box.classList.add('ty-label');
          box.textContent = '这张读不出来';
          return;
        }
        const img = new Image();
        img.alt = '';
        img.onerror = () => {
          box.className = 'bd-cand-thumb ty-label';
          box.textContent = '这张读不出来';
        };
        img.src = src;
        box.append(img);
      });
    }

    function renderEmptySearch(query) {
      tip.textContent = '';
      const empty = el('div', 'bd-swap-empty');
      empty.append(el('p', 'ty-body', query ? `没有搜到「${query}」的素材` : '素材库里还没有可配的段'));
      if (query) {
        const clearBtn = el('button', 'btn sm ty-note', '清掉条件');
        clearBtn.type = 'button';
        clearBtn.addEventListener('click', () => {
          input.value = '';
          void runSearch('');
        });
        empty.append(clearBtn);
      }
      candBox.append(empty);
    }

    async function runSearch(query) {
      const seq = ++searchSeq;
      const q = String(query ?? '').trim();
      tip.textContent = '正在素材库里找...';
      candBox.replaceChildren();
      try {
        // Step 1: coarse search across the ENTIRE library (never pass projectId).
        const listRes = await ctx.run('assets.list', {
          query: q,
          limit: 30,
        });
        if (dialogClosed || disposed || seq !== searchSeq) return;
        const hits = listRes?.data?.hits || [];
        if (!hits.length) {
          renderEmptySearch(q);
          return;
        }
        const assetVersions = hits.slice(0, 30).map(h => ({
          assetId: h.assetId,
          version: Number(h.version ?? 1),
        }));
        // Step 2: fine segment search scoped to coarse library hits, up to 12.
        const segRes = await ctx.run('assets.segments', {
          query: q,
          assetVersions,
          limit: 12,
        });
        if (dialogClosed || disposed || seq !== searchSeq) return;
        const list = (segRes?.data?.segments || []).slice(0, 12);
        currentCands = list;
        if (!list.length) {
          renderEmptySearch(q);
          return;
        }
        tip.textContent = `素材库里最像的 ${list.length} 段，点一段就换上`;
        const cgrid = el('div', 'bd-cand-grid');
        for (const seg of list) {
          const btn = el('button', 'bd-cand');
          btn.type = 'button';
          const th = el('div', 'bd-cand-thumb');
          th.dataset.candKey = thumbKey(seg);
          const lbl = el('b', 'bd-cand-title ty-row-title', seg.title || seg.label || '素材');
          const fit = candidateFit(seg, shot.seconds);
          const fitEl = el('small', `ty-note ${fit.cls}`, fit.text);
          btn.append(th, lbl, fitEl);
          btn.addEventListener('click', () => {
            btn.disabled = true;
            cells.set(cellKey(shot.id, 'asset'), {
              assetId: seg.assetId,
              version: Number(seg.version ?? 1),
              label: seg.title || seg.label || '已选素材',
              startMs: seg.startMs ?? null,
              endMs: seg.endMs ?? null,
            });
            dialog.close();
            void cells.flush().then(() => {
              if (!dialogClosed && !disposed) btn.disabled = false;
            });
          });
          cgrid.append(btn);
        }
        candBox.append(cgrid);
        paintCandThumbs();
        void loadThumbsBatched(currentCands, paintCandThumbs);
      } catch {
        if (dialogClosed || disposed || seq !== searchSeq) return;
        tip.textContent = '';
        const err = el('div', 'bd-swap-empty');
        err.append(el('p', 'ty-body', '素材没读到'));
        const retryBtn = el('button', 'btn sm ty-note', '再试一次');
        retryBtn.type = 'button';
        retryBtn.addEventListener('click', () => { void runSearch(input.value); });
        err.append(retryBtn);
        candBox.append(err);
      }
    }

    searchForm.addEventListener('submit', event => {
      event.preventDefault();
      void runSearch(input.value);
    });
    void runSearch(input.value);
  }

  function patchStateCopy() {
    if (!lastReadState || disposed) return;
    const slot = ctx.root.querySelector('.sf-state');
    if (!slot || slot.hidden) return;
    const strong = slot.querySelector('strong');
    const act = slot.querySelector('[data-state-action]');
    if (lastReadState === 'error') {
      if (strong) strong.textContent = '分镜没读到，上一版还在';
      return;
    }
    if (lastReadState === 'denied') {
      const folderDenied = lastReadErrorCode === 'folder_denied';
      if (strong) {
        strong.textContent = folderDenied ? '这个文件夹不让读' : '还没有允许读取分镜';
      }
      let detail = slot.querySelector('p.bd-denied-detail');
      if (!detail) {
        detail = el('p', 'ty-note bd-denied-detail', '');
        if (strong) strong.after(detail);
      }
      detail.textContent = folderDenied
        ? '去设置与诊断里重新允许访问，就能接着看分镜'
        : '去设置与诊断里允许访问这个文件夹，或连上策划台';
      if (act) {
        act.textContent = '去设置与诊断';
        act.onclick = () => ctx.go?.('settings');
      }
    }
  }

  // Wrap ctx so frame gets board-specific error/denied copy & beforeWrite flush hook without changing scriptframe.js.
  const frameCtx = {
    ...ctx,
    beforeWrite: () => {
      flushActiveCell();
      return cells.flush();
    },
    async run(op, args, options) {
      try {
        const res = await ctx.run(op, args, options);
        if (op === 'script.show') {
          lastReadState = null;
          lastReadErrorCode = '';
        }
        return res;
      } catch (error) {
        if (op === 'script.show') {
          const st = error?.state || (error?.status === 403 ? 'denied' : error?.status === 503 ? 'offline' : 'error');
          lastReadState = st;
          lastReadErrorCode = String(error?.code || '');
          if (st === 'error' || st === 'denied') {
            setTimeout(patchStateCopy, 0);
          }
        }
        throw error;
      }
    },
  };

  frame = await mountFrame(frameCtx, {page: 'board'});
  patchStateCopy();
  frame.body.replaceChildren(card);
  frame.dock.replaceChildren(dockBar);

  function onSheet(data) {
    if (disposed) return;
    sheet = data;
    if (data?.board) {
      applyBoardData(data.board);
    }
  }

  const unsubscribe = frame.onSheet(onSheet);

  const onDispose = () => {
    if (disposed) return;
    flushActiveCell();
    disposed = true;
    closeActiveClipView();
    document.removeEventListener('visibilitychange', onVisibilityChange);
    window.removeEventListener('pagehide', onPageHide);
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

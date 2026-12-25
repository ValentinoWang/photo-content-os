/* Post-archive rename modal sheet (F07). Uses rns-* prefix and existing Studio CSS tokens. */
import {toldOr} from '/ui/desk.js';
import {isOutsideDialog} from '/ui/approval.js';

const SHEET_ID = 'rns-sheet-style';
const RNS_CSS = `
.rns-dialog{width:min(640px,calc(100vw - 32px));max-height:min(86dvh,760px);padding:0;border:0;
  border-radius:var(--r-lg);background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal);
  overscroll-behavior:contain;overflow:hidden}
.rns-dialog[open]{display:flex;flex-direction:column}
.rns-dialog::backdrop{background:var(--scrim)}
.rns-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;
  padding:22px 26px 14px;border-bottom:1px solid var(--rule);flex:none}
.rns-head h2{margin:0;color:var(--ink)}
.rns-sub{margin:4px 0 0;color:var(--ink-3)}
.rns-close{border:0;background:transparent;color:var(--ink-3);width:44px;height:44px;
  border-radius:50%;display:grid;place-items:center;padding:0;flex:none;cursor:pointer}
.rns-close svg{width:18px;height:18px}
.rns-close:focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.rns-body{padding:16px 26px;overflow-y:auto;min-height:120px;flex:1 1 auto;display:grid;gap:12px;align-content:start}
.rns-list{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.rns-row{display:grid;grid-template-columns:48px minmax(0,1fr);gap:12px;align-items:center;
  padding:10px 12px;border:1px solid var(--rule);border-radius:var(--r-md);background:var(--panel-2)}
.rns-row.is-conflict{background:var(--cut-bg);border-color:var(--cut-line)}
.rns-row.is-done{background:var(--ok-bg);border-color:var(--ok-line)}
.rns-thumb{width:48px;height:48px;border-radius:var(--r-sm);background:var(--raise);border:1px solid var(--rule);
  object-fit:cover;display:block;flex:none}
.rns-thumb-ph{width:48px;height:48px;border-radius:var(--r-sm);background:var(--raise);border:1px solid var(--rule);
  display:grid;place-items:center;color:var(--ink-3)}
.rns-main{min-width:0;display:grid;gap:4px}
.rns-pair{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px;min-width:0;overflow-wrap:anywhere}
.rns-from{color:var(--ink-3);overflow-wrap:anywhere}
.rns-arrow{color:var(--ink-4);flex:none}
.rns-to{color:var(--ink);font-weight:600;overflow-wrap:anywhere}
.rns-row.is-conflict .rns-to{color:var(--cut)}
.rns-err{margin:0;color:var(--cut);overflow-wrap:anywhere}
.rns-edit{display:grid;gap:4px;margin-top:4px}
.rns-sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
.rns-input{width:100%;min-width:0;min-height:38px;padding:7px 10px;border:1px solid var(--rule-2);
  border-radius:var(--r-md);background:var(--panel);color:var(--ink);font-family:inherit;
  font-size:var(--ty-body-size);line-height:var(--ty-body-lh)}
.rns-state{padding:18px 16px;border-radius:var(--r-md);border:1px solid var(--rule);
  background:var(--panel-2);color:var(--ink-2);display:grid;gap:8px;justify-items:start}
.rns-state p{margin:0}
.rns-state.is-warn{background:var(--warn-bg);border-color:var(--warn-line);color:var(--warn)}
.rns-state.is-ok{background:var(--ok-bg);border-color:var(--ok-line);color:var(--ok)}
.rns-state.is-cut{background:var(--cut-bg);border-color:var(--cut-line);color:var(--cut)}
.rns-skipped{display:grid;gap:8px;padding:12px 14px;border:1px solid var(--rule);border-radius:var(--r-md);background:var(--panel-2)}
.rns-skipped-title{margin:0;color:var(--ink-2);font-weight:600}
.rns-skipped-list{list-style:none;margin:0;padding:0;display:grid;gap:6px}
.rns-skipped-item{display:grid;gap:2px;padding:6px 8px;border:1px solid var(--rule);border-radius:var(--r-sm);background:var(--panel)}
.rns-skipped-name{color:var(--ink);font-weight:600;overflow-wrap:anywhere}
.rns-skipped-reason{margin:0;color:var(--ink-3);overflow-wrap:anywhere}
.rns-skipped-toggle{justify-self:start}
.rns-progress{width:100%;height:8px;border-radius:var(--r-pill);background:var(--raise);overflow:hidden}
.rns-progress-bar{height:100%;background:var(--ac);transition:width .15s}
.rns-foot{position:sticky;bottom:0;display:grid;gap:10px;padding:14px 26px 20px;
  background:var(--panel);border-top:1px solid var(--rule);flex:none}
.rns-foot-note{margin:0;padding:8px 12px;border-radius:var(--r-md);border:1px solid var(--rule);
  background:var(--panel-2);color:var(--ink-2);overflow-wrap:anywhere}
.rns-foot-note.is-cut{background:var(--cut-bg);border-color:var(--cut-line);color:var(--cut)}
.rns-foot-note.is-ok{background:var(--ok-bg);border-color:var(--ok-line);color:var(--ok)}
.rns-foot-note.is-warn{background:var(--warn-bg);border-color:var(--warn-line);color:var(--warn)}
.rns-acts{display:flex;align-items:center;justify-content:flex-end;gap:10px;flex-wrap:wrap}
.rns-acts .btn.btn--pri{background:var(--ac-soft);border-color:var(--ac-soft);color:var(--on-ac)}
@media (hover:hover){
  .rns-close:hover{background:var(--raise);color:var(--ink)}
  .rns-acts .btn.btn--pri:not(:disabled):hover{background:var(--ac-hover);border-color:var(--ac-hover);color:var(--on-ac)}
}
@media(max-width:520px){
  .rns-dialog{width:calc(100vw - 16px);max-height:92dvh}
  .rns-head{padding:18px 18px 12px}
  .rns-body{padding:14px 18px}
  .rns-foot{padding:12px 18px 16px}
  .rns-acts .btn{min-height:40px}
}
`;

const MODE_TITLES = {
  names: '改名',
  original: '改回拍下来时的名字',
  found: '认回访达里改过的名字',
};

const MODE_SUBTITLES = {
  names: '只改名字，作品里照样认得',
  original: '按拍下来时的文件名改回，已有重名的那一组会先停下。',
  found: '核对好磁盘上的新名字，认回后和原来一样能搜能用。',
};

const CLOSE_ICON_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>';

const activeSheets = new Set();
let sharedStyleSheet = null;

function attachStyle() {
  if (typeof document === 'undefined' || !document.adoptedStyleSheets) return;
  if (!sharedStyleSheet) {
    sharedStyleSheet = new CSSStyleSheet();
    sharedStyleSheet.replaceSync(RNS_CSS);
    sharedStyleSheet._rnsSheet = SHEET_ID;
  }
  if (!document.adoptedStyleSheets.includes(sharedStyleSheet)) {
    document.adoptedStyleSheets.push(sharedStyleSheet);
  }
}

function detachStyleIfUnused() {
  if (activeSheets.size > 0 || !sharedStyleSheet || typeof document === 'undefined' || !document.adoptedStyleSheets) return;
  const idx = document.adoptedStyleSheets.indexOf(sharedStyleSheet);
  if (idx >= 0) document.adoptedStyleSheets.splice(idx, 1);
}

function el(tag, cls = '', text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function makeKey(prefix = 'rns') {
  try {
    return `${prefix}-${crypto.randomUUID()}`;
  } catch {
    return `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }
}

function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

const OCCUPIED_MSG_MARK = '那个名字被别的文件占了';
const TEMP_TOKEN_RE = /\.rns-[^\s「」"'，。！？)）]+/g;

function isOccupiedMessage(text) {
  return typeof text === 'string' && text.includes(OCCUPIED_MSG_MARK);
}

function sanitizeVisibleName(name) {
  const s = String(name || '').trim();
  if (!s) return '这个文件';
  if (s.startsWith('.rns-')) return '临时文件';
  return s;
}

function sanitizeVisibleReason(message) {
  const raw = String(message || '').trim();
  if (!raw) return '这一组先没改';
  if (isOccupiedMessage(raw)) return raw;
  return raw.replace(TEMP_TOKEN_RE, '临时文件');
}

function canUndoResult(applied, undone) {
  return Boolean(
    applied
    && typeof applied.renameId === 'string'
    && applied.renameId
    && (Number(applied.renamed || 0) > 0 || Number(applied.waitingFiles || 0) > 0)
    && !undone
  );
}

export function openRename({run, items = [], mode = 'names', onDone} = {}) {
  if (typeof run !== 'function') {
    throw new TypeError('openRename requires a run function');
  }
  const safeMode = Object.hasOwn(MODE_TITLES, mode) ? mode : 'names';
  const normalizedItems = (Array.isArray(items) ? items : []).map(item => ({
    assetId: String(item?.assetId || ''),
    title: String(item?.title || ''),
    fileName: String(item?.fileName || ''),
    frame: String(item?.frame || ''),
    what: String(item?.what ?? item?.title ?? '').trim(),
    to: String(item?.to ?? item?.fileName ?? '').trim(),
  })).filter(item => item.assetId);
  const itemById = new Map(normalizedItems.map(item => [item.assetId, item]));

  attachStyle();
  const token = {};
  activeSheets.add(token);

  const dialog = el('dialog', 'rns-dialog');
  dialog.setAttribute('aria-label', MODE_TITLES[safeMode]);
  dialog.setAttribute('tabindex', '-1');
  dialog.dataset.designId = 'rename-sheet';

  const head = el('div', 'rns-head');
  const headText = el('div', '');
  const titleEl = el('h2', 'sec-title ty-section-title', MODE_TITLES[safeMode]);
  titleEl.setAttribute('data-typo-role', 'heading');
  const subEl = el('p', 'rns-sub ty-note', MODE_SUBTITLES[safeMode]);
  headText.append(titleEl, subEl);
  const closeBtn = el('button', 'rns-close');
  closeBtn.type = 'button';
  closeBtn.setAttribute('aria-label', '关闭');
  closeBtn.innerHTML = CLOSE_ICON_SVG;
  head.append(headText, closeBtn);

  const body = el('div', 'rns-body');
  const foot = el('div', 'rns-foot');
  const footNote = el('p', 'rns-foot-note ty-note');
  footNote.hidden = true;
  footNote.setAttribute('role', 'status');
  const acts = el('div', 'rns-acts');
  foot.append(footNote, acts);

  dialog.append(head, body, foot);
  document.body.append(dialog);

  let closed = false;
  let phase = 'loading'; // loading | ready | applying | done | undone | error
  let plan = null;
  let applied = null;
  let undone = false;
  let undoResult = null;
  let showAllSkipped = false;
  let progress = {done: 0, total: 0};
  let statusMessage = '';
  let statusTone = ''; // '' | ok | warn | cut
  let errorDetail = '';
  let busyUndo = false;
  let planSeq = 0;
  let pendingKey = null;
  let initialFocusDone = false;

  const setFootNote = (text, tone = '') => {
    statusMessage = text || '';
    statusTone = tone;
    if (!statusMessage) {
      footNote.hidden = true;
      footNote.textContent = '';
      footNote.className = 'rns-foot-note ty-note';
      return;
    }
    footNote.hidden = false;
    footNote.textContent = statusMessage;
    footNote.className = `rns-foot-note ty-note${tone ? ` is-${tone}` : ''}`;
    footNote.setAttribute('role', tone === 'cut' ? 'alert' : 'status');
  };

  const renderThumb = (info) => {
    if (info?.frame) {
      const img = el('img', 'rns-thumb');
      img.src = info.frame;
      img.alt = info.title || info.fileName || '';
      img.loading = 'lazy';
      return img;
    }
    const ph = el('div', 'rns-thumb-ph ty-label', '片');
    ph.setAttribute('aria-hidden', 'true');
    return ph;
  };

  const renderRows = () => {
    const groups = Array.isArray(plan?.groups) ? plan.groups : [];
    const list = el('ul', 'rns-list');
    for (const group of groups) {
      const members = Array.isArray(group?.members) ? group.members : [];
      const conflict = group?.conflict || null;
      for (const member of members) {
        const info = itemById.get(member.assetId) || {title: member.assetId, fileName: member.from};
        const li = el('li', `rns-row${conflict ? ' is-conflict' : ''}${phase === 'done' && !conflict ? ' is-done' : ''}`);
        li.dataset.assetId = member.assetId;
        li.append(renderThumb(info));

        const main = el('div', 'rns-main');
        const pair = el('div', 'rns-pair ty-note');
        pair.append(
          el('span', 'rns-from', member.from || info.fileName || '—'),
          el('span', 'rns-arrow', '→'),
          el('span', 'rns-to', member.to || '—'),
        );
        main.append(pair);

        if (conflict) {
          main.append(el('p', 'rns-err ty-note', conflict.message || '这个名字已经有了，这一组先不改'));
        }

        if (safeMode === 'names' && phase === 'ready' && members[0]?.assetId === member.assetId && itemById.has(member.assetId)) {
          const edit = el('div', 'rns-edit');
          const inputId = `rns-what-${member.assetId}`;
          const lbl = el('label', 'rns-sr-only field-label', '画面词');
          lbl.setAttribute('data-field', '');
          lbl.setAttribute('for', inputId);
          const input = el('input', 'rns-input');
          input.id = inputId;
          input.type = 'text';
          input.value = info.what;
          input.placeholder = '画面里是什么';
          input.addEventListener('change', () => {
            info.what = input.value.trim();
            pendingKey = null;
            void loadPlan();
          });
          edit.append(lbl, input);
          main.append(edit);
        }

        li.append(main);
        list.append(li);
      }
    }
    return list;
  };

  const renderFooter = () => {
    acts.textContent = '';
    const count = Number(plan?.count || 0);
    const conflictCount = (Array.isArray(plan?.groups) ? plan.groups : []).filter(g => g?.conflict).length;

    if (phase === 'loading') {
      const cancel = el('button', 'btn ty-body', '取消');
      cancel.type = 'button';
      cancel.onclick = () => close();
      acts.append(cancel);
      return;
    }

    if (phase === 'error') {
      const cancel = el('button', 'btn ty-body', '关闭');
      cancel.type = 'button';
      cancel.onclick = () => close();
      const retry = el('button', 'btn btn--pri ty-row-title', '再试一次');
      retry.type = 'button';
      retry.onclick = () => void loadPlan();
      acts.append(cancel, retry);
      return;
    }

    if (phase === 'ready') {
      if (!statusMessage && count === 0 && conflictCount > 0) {
        setFootNote('这些名字都有冲突，先改一下再确认。', 'cut');
      } else if (!statusMessage && count === 0) {
        setFootNote('没有可以改的文件。', 'warn');
      }
      const cancel = el('button', 'btn ty-body', '取消');
      cancel.type = 'button';
      cancel.onclick = () => close();
      const applyBtn = el('button', 'btn btn--pri ty-row-title', `改好这 ${count} 个`);
      applyBtn.type = 'button';
      applyBtn.dataset.action = 'rename-apply';
      applyBtn.disabled = count === 0;
      applyBtn.onclick = () => void applyPlan();
      acts.append(cancel, applyBtn);
      return;
    }

    if (phase === 'applying') {
      const applyBtn = el('button', 'btn btn--pri ty-row-title', '正在改…');
      applyBtn.type = 'button';
      applyBtn.disabled = true;
      acts.append(applyBtn);
      return;
    }

    if (phase === 'done') {
      if (canUndoResult(applied, undone)) {
        const undoBtn = el('button', 'btn ty-body', busyUndo ? '正在撤回…' : '撤回');
        undoBtn.type = 'button';
        undoBtn.dataset.action = 'rename-undo';
        undoBtn.disabled = busyUndo;
        undoBtn.onclick = () => void undoApplied();
        acts.append(undoBtn);
      }
      const finishBtn = el('button', 'btn btn--pri ty-row-title', '完成');
      finishBtn.type = 'button';
      finishBtn.onclick = () => close();
      acts.append(finishBtn);
      return;
    }

    if (phase === 'undone') {
      const finishBtn = el('button', 'btn btn--pri ty-row-title', '完成');
      finishBtn.type = 'button';
      finishBtn.onclick = () => close();
      acts.append(finishBtn);
    }
  };

  const focusInitialTarget = () => {
    if (initialFocusDone || closed || phase === 'loading') return;
    initialFocusDone = true;
    const firstInput = dialog.querySelector('input.rns-input:not(:disabled)');
    if (firstInput) {
      firstInput.focus({preventScroll: true});
      return;
    }
    const priBtn = dialog.querySelector('button.btn.btn--pri:not(:disabled)');
    if (priBtn) {
      priBtn.focus({preventScroll: true});
    }
  };

  const renderSkippedSection = (skippedList) => {
    const items = Array.isArray(skippedList) ? skippedList : [];
    if (!items.length) return null;
    const planNameById = new Map();
    for (const group of (Array.isArray(plan?.groups) ? plan.groups : [])) {
      for (const member of (Array.isArray(group?.members) ? group.members : [])) {
        if (member?.assetId && member?.from) planNameById.set(String(member.assetId), String(member.from));
      }
    }
    const wrap = el('div', 'rns-skipped');
    wrap.append(el('p', 'rns-skipped-title ty-note', `没改的 ${items.length} 个`));
    const list = el('ul', 'rns-skipped-list');
    const visible = showAllSkipped || items.length <= 4 ? items : items.slice(0, 4);
    for (const sk of visible) {
      const aid = String(sk?.assetId || '');
      const rawName = sk?.fileName || planNameById.get(aid) || itemById.get(aid)?.fileName || aid;
      const reason = sanitizeVisibleReason(sk?.message);
      const li = el('li', 'rns-skipped-item');
      const displayName = isOccupiedMessage(sk?.message) ? String(rawName || '这个文件') : sanitizeVisibleName(rawName);
      li.append(
        el('span', 'rns-skipped-name ty-note', displayName),
        el('p', 'rns-skipped-reason ty-note', reason),
      );
      list.append(li);
    }
    wrap.append(list);
    if (items.length > 4 && !showAllSkipped) {
      const toggleBtn = el('button', 'btn ty-note rns-skipped-toggle', '看全部');
      toggleBtn.type = 'button';
      toggleBtn.dataset.action = 'rename-skipped-all';
      toggleBtn.onclick = () => {
        showAllSkipped = true;
        render();
      };
      wrap.append(toggleBtn);
    }
    return wrap;
  };

  const render = () => {
    body.textContent = '';

    if (phase === 'loading') {
      const box = el('div', 'rns-state');
      box.setAttribute('role', 'status');
      box.append(el('strong', 'ty-body', '正在排新名字…'));
      body.append(box);
    } else if (phase === 'error') {
      const box = el('div', 'rns-state is-cut');
      box.setAttribute('role', 'alert');
      box.append(el('strong', 'ty-body', '改名预览没读到'));
      body.append(box);
    } else if (phase === 'applying') {
      const box = el('div', 'rns-state');
      box.setAttribute('role', 'status');
      const total = Math.max(1, Number(progress.total || plan?.count || 1));
      const done = Math.min(total, Number(progress.done || 0));
      const pct = Math.round((done / total) * 100);
      box.append(el('strong', 'ty-body', `正在改名（${done}/${total}）`));
      const barWrap = el('div', 'rns-progress');
      const bar = el('div', 'rns-progress-bar');
      bar.style.width = `${pct}%`;
      barWrap.append(bar);
      box.append(barWrap, el('p', 'ty-note', '只改文件名，不复制内容，马上就好。'));
      body.append(box);
      if (plan?.groups?.length) body.append(renderRows());
    } else if (phase === 'done') {
      const count = Number(applied?.renamed || 0);
      const waitingFiles = Number(applied?.waitingFiles || 0);
      const waitingDisk = Number(applied?.waitingDisk || 0);
      const skippedList = Array.isArray(applied?.skipped) ? applied.skipped : [];
      const hasWarn = Boolean(waitingFiles > 0 || applied?.manifestUnreadable || applied?.diskUnreadable || skippedList.length > 0);
      const summary = waitingFiles > 0
        ? (count > 0
          ? `改好了 ${count} 个，还有 ${waitingFiles} 个在外接盘上没改完`
          : `外接盘拔掉了，还有 ${waitingFiles} 个没改完`)
        : `改好了 ${count} 个`;
      const box = el('div', `rns-state ${hasWarn ? 'is-warn' : 'is-ok'}`);
      box.setAttribute('role', 'status');
      box.append(el('strong', 'ty-body', summary));
      if (waitingFiles > 0) {
        box.append(el('p', 'ty-note', '插回外接盘，会自己接着改'));
      }
      if (waitingDisk > 0) {
        box.append(el('p', 'ty-note', `外接盘上的 ${waitingDisk} 份，插上后自己跟着改名`));
      }
      if (applied?.manifestUnreadable) {
        box.append(el('p', 'ty-note', '归档清单没读到，名字已经改好'));
      }
      if (applied?.diskUnreadable) {
        box.append(el('p', 'ty-note', '外接盘登记读坏了，没法确认盘插没插'));
      }
      body.append(box);
      const skippedEl = renderSkippedSection(skippedList);
      if (skippedEl) body.append(skippedEl);
      if (plan?.groups?.length) body.append(renderRows());
    } else if (phase === 'undone') {
      const uCount = Number(undoResult?.undone || 0);
      const uWaitingFiles = Number(undoResult?.waitingFiles || 0);
      const uWaitingDisk = Number(undoResult?.waitingDisk || 0);
      const uSkipped = Array.isArray(undoResult?.skipped) ? undoResult.skipped : [];
      const hasWarn = Boolean(uWaitingFiles > 0 || uSkipped.length > 0);
      const box = el('div', `rns-state ${hasWarn ? 'is-warn' : 'is-ok'}`);
      box.setAttribute('role', 'status');
      if (uWaitingFiles > 0 && uSkipped.length === 0) {
        const uSummary = uCount > 0
          ? `撤回了 ${uCount} 个，还有 ${uWaitingFiles} 个在外接盘上没撤完`
          : `外接盘拔掉了，还有 ${uWaitingFiles} 个没撤完`;
        box.append(el('strong', 'ty-body', uSummary));
        box.append(el('p', 'ty-note', '插回外接盘，会自己接着撤回'));
      } else if (uSkipped.length > 0) {
        box.append(el('strong', 'ty-body', uCount > 0 ? `撤回了 ${uCount} 个` : '有文件还在外接盘上没撤回'));
      } else {
        box.append(el('strong', 'ty-body', '已经撤回，文件回到原来的名字'));
      }
      if (uWaitingDisk > 0) {
        box.append(el('p', 'ty-note', `外接盘上的 ${uWaitingDisk} 份，插上后自己跟着改名`));
      }
      body.append(box);
      const skippedEl = renderSkippedSection(uSkipped);
      if (skippedEl) body.append(skippedEl);
    } else {
      body.append(renderRows());
    }

    renderFooter();
    focusInitialTarget();
  };

  const buildPlanItems = () => {
    if (safeMode === 'original') {
      return normalizedItems.map(item => ({assetId: item.assetId}));
    }
    if (safeMode === 'found') {
      return normalizedItems.map(item => ({assetId: item.assetId, to: item.to || item.fileName}));
    }
    return normalizedItems.map(item => ({assetId: item.assetId, what: item.what || item.title || item.fileName}));
  };

  const loadPlan = async () => {
    if (closed) return;
    const seq = ++planSeq;
    phase = 'loading';
    errorDetail = '';
    setFootNote('');
    render();
    if (!normalizedItems.length) {
      phase = 'error';
      errorDetail = '先选要改名的素材。';
      setFootNote(errorDetail, 'cut');
      render();
      return;
    }
    try {
      const res = await run('footage.rename.plan', {mode: safeMode, items: buildPlanItems()});
      if (closed || seq !== planSeq) return;
      let data = res?.data ?? res;
      if (data?.jobId) {
        data = await waitForJob(data.jobId);
        if (closed || seq !== planSeq || !data) return;
      }
      plan = data;
      if (!plan || !Array.isArray(plan.groups)) {
        throw new Error('invalid plan');
      }
      phase = 'ready';
      setFootNote('');
      render();
    } catch (error) {
      if (closed || seq !== planSeq) return;
      phase = 'error';
      errorDetail = toldOr(error, '改名预览没读到，原来的文件没有动。');
      setFootNote(errorDetail, 'cut');
      render();
    }
  };

  const waitForJob = async (jobId) => {
    for (let attempt = 0; attempt < 240; attempt += 1) {
      if (closed) return null;
      const res = await run('jobs.show', {jobId});
      const job = res?.data?.job ?? res?.data ?? res;
      const p = job?.progress || {};
      progress = {done: Number(p.done || 0), total: Number(p.total || plan?.count || 0)};
      if (job?.state === 'done') {
        return job.receipt ?? job.result ?? {};
      }
      if (['failed', 'stopped', 'interrupted'].includes(job?.state)) {
        const err = new Error(job?.step || '改名没完成');
        err.told = job?.receipt?.message || job?.result?.message || job?.step || '';
        throw err;
      }
      render();
      await sleep(250);
    }
    const err = new Error('timeout');
    err.told = '等了太久没收到改名结果，请刷新看一眼状态。';
    throw err;
  };

  const applyPlan = async () => {
    if (!plan?.planId || Number(plan?.count || 0) === 0 || phase !== 'ready') return;
    const key = pendingKey || (pendingKey = makeKey('rns-apply'));
    phase = 'applying';
    progress = {done: 0, total: Number(plan.count || 0)};
    setFootNote('');
    render();
    try {
      // Do not pass a page abort signal so saves finish cleanly even if the page navigates away.
      const res = await run('footage.rename.apply', {planId: plan.planId, key});
      const data = res?.data ?? res;
      let result = data;
      if (data?.jobId) {
        result = await waitForJob(data.jobId);
        if (closed || !result) return;
      }
      applied = result;
      undone = false;
      undoResult = null;
      showAllSkipped = false;
      phase = 'done';
      setFootNote('');
      render();
      onDone?.({applied, mode: safeMode});
    } catch (error) {
      if (closed) return;
      phase = 'ready';
      const msg = toldOr(error, '这次没能改名，原来的文件没有动。');
      setFootNote(msg, 'cut');
      render();
    }
  };

  const undoApplied = async () => {
    if (!canUndoResult(applied, undone) || busyUndo) return;
    busyUndo = true;
    setFootNote('');
    renderFooter();
    try {
      const res = await run('footage.rename.undo', {renameId: applied.renameId});
      const data = res?.data ?? res;
      let result = data;
      if (data?.jobId) {
        result = await waitForJob(data.jobId);
        if (closed || !result) return;
      }
      undone = true;
      undoResult = result;
      showAllSkipped = false;
      busyUndo = false;
      phase = 'undone';
      setFootNote('');
      render();
      onDone?.({undone: result, mode: safeMode});
    } catch (error) {
      busyUndo = false;
      setFootNote(toldOr(error, '这次没能撤回，请核对文件后再试。'), 'cut');
      renderFooter();
    }
  };

  const onDialogClick = (event) => {
    if (phase === 'applying') return;
    if (isOutsideDialog(dialog, event)) close();
  };

  const onDialogCancel = (event) => {
    if (phase === 'applying') {
      event.preventDefault();
      return;
    }
    event.preventDefault();
    close();
  };

  const close = () => {
    if (closed) return;
    closed = true;
    dialog.removeEventListener('click', onDialogClick);
    dialog.removeEventListener('cancel', onDialogCancel);
    if (typeof dialog.close === 'function' && dialog.open) {
      try { dialog.close(); } catch { /* ignore */ }
    }
    dialog.remove();
    activeSheets.delete(token);
    detachStyleIfUnused();
  };

  closeBtn.onclick = () => {
    if (phase !== 'applying') close();
  };
  dialog.addEventListener('click', onDialogClick);
  dialog.addEventListener('cancel', onDialogCancel);

  if (typeof dialog.showModal === 'function') {
    dialog.showModal();
    dialog.focus?.({preventScroll: true});
  } else {
    dialog.setAttribute('open', '');
  }

  void loadPlan();
  return {close};
}

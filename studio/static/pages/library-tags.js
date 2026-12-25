import {mountSayline} from '/ui/sayline.js';
import {stateBlock as defaultStateBlock, toldOr} from '/ui/desk.js';

const ICONS = {
  x: '<svg class="ltg-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>',
  plus: '<svg class="ltg-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14M12 5v14"/></svg>',
};

const STYLES = `
.clipd .clip-tags:has(.ltg-root){padding-top:0;border-top:0;margin-top:0}
.clipd .clip-tags:has(.ltg-root)>header{display:none}
.clipd [data-slot="tags"]:has(.ltg-root):not(:empty){margin-top:0}
.ltg-root{padding-top:14px;border-top:1px solid var(--rule);color:var(--ink);font-family:var(--f-ui);overflow-wrap:anywhere}
.ltg-root [hidden]{display:none!important}
.ltg-root :is(h3,p,ul,li){margin:0;padding:0}
.ltg-root ul{list-style:none}
.ltg-root button{font-family:inherit;cursor:pointer}
.ltg-root button:disabled{cursor:not-allowed;opacity:.6}
.ltg-root :focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.ltg-root .ltg-ic{width:12px;height:12px;flex:none;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.ltg-root .ltg-head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:6px}
.ltg-root .ltg-head h3{color:var(--ink)}
.ltg-root .ltg-sep{display:inline-flex;align-items:center;justify-content:center;min-height:28px;margin-right:-10px;padding:3px 10px;border:1px solid transparent;border-radius:var(--r-md);background:none;color:var(--ac-soft);white-space:nowrap}
.ltg-root .ltg-sep.is-open{margin-right:0;border:1px solid var(--rule-2);background:var(--panel);color:var(--ac-soft)}
.ltg-root:has(.sayl.asking)>.ltg-head>.ltg-sep,.ltg-root.is-asking>.ltg-head>.ltg-sep{display:none}
.ltg-root .ltg-tagrow{display:flex;flex-wrap:wrap;gap:4px;margin-bottom:10px}
.ltg-root .ltg-chip{display:inline-flex;align-items:center;padding:3px 9px;border-radius:var(--r-pill);background:var(--raise);color:var(--ink-2);white-space:nowrap}
.ltg-root .ltg-say{min-width:0}
.ltg-root .ltg-say .sayl{margin-top:2px}
.ltg-root .ltg-rows>li{display:grid;grid-template-columns:76px minmax(0,1fr);gap:10px;align-items:center;min-height:40px;border-bottom:1px solid var(--rule)}
.ltg-root .ltg-cat{display:block;color:var(--ink-3);min-width:0}
.ltg-root .ltg-yours{display:block;margin-top:2px;color:var(--ac-soft)}
.ltg-root .ltg-vals{display:flex;flex-wrap:wrap;align-items:center;gap:5px;padding:4px 0;min-width:0}
.ltg-root .ltg-tag{display:inline-flex;align-items:center;gap:2px;padding:3px 3px 3px 9px;border-radius:13px;background:var(--raise);color:var(--ink-2);white-space:nowrap}
.ltg-root .ltg-x{display:grid;place-items:center;width:20px;height:20px;border-radius:10px;border:0;background:none;padding:0;color:var(--ink-3)}
.ltg-root .ltg-addbtn{display:inline-flex;align-items:center;gap:3px;min-height:28px;margin:0;padding:3px 6px;border:0;border-radius:var(--r-sm);background:none;color:var(--ac-soft);white-space:nowrap}
.ltg-root .ltg-addbtn .ltg-ic{width:13px;height:13px}
.ltg-root .ltg-ro{color:var(--ink-3)}
.ltg-root .ltg-inline{display:inline-flex;align-items:center;gap:4px;max-width:100%}
.ltg-root .ltg-inline input{width:110px;min-width:0;min-height:28px;padding:2px 8px;border:1px solid var(--rule-2);border-radius:var(--r-sm);background:var(--panel);color:var(--ink)}
.ltg-root .ltg-inline .ltg-ok{min-height:28px;padding:2px 8px;border:1px solid var(--ac-soft);border-radius:var(--r-sm);background:var(--ac-soft);color:var(--on-ac);white-space:nowrap}
.ltg-root .ltg-inline .ltg-cancel{min-height:28px;padding:2px 6px;border:0;border-radius:var(--r-sm);background:none;color:var(--ink-3);white-space:nowrap}
.ltg-root .ltg-newk{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(0,1fr) auto;gap:6px;margin:10px 0 6px}
.ltg-root .ltg-in{min-width:0;min-height:34px;padding:4px 10px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--panel);color:var(--ink)}
.ltg-root .ltg-in::placeholder{color:var(--ink-4)}
.ltg-root .ltg-addcat{min-height:34px;margin:0;padding:5px 11px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--panel);color:var(--ink-2);white-space:nowrap}
.ltg-root .ltg-note{display:block;color:var(--ink-3);margin-top:2px}
.ltg-root .ltg-status{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:8px;padding:8px 10px;border-radius:var(--r-md);background:var(--panel-2);color:var(--ink-2)}
.ltg-root .ltg-status.is-warn{background:var(--warn-bg);color:var(--warn)}
.ltg-root .ltg-status p{margin:0;min-width:0}
.ltg-root .ltg-status-act{flex:none;min-height:30px;padding:4px 10px;border:1px solid var(--rule-2);border-radius:var(--r-sm);background:var(--panel);color:var(--ink);white-space:nowrap}
.ltg-root .ltg-status-act.is-pri{border:1px solid var(--ac-soft);background:var(--ac-soft);color:var(--on-ac)}
.ltg-root .ltg-err{display:flex;align-items:center;justify-content:space-between;gap:8px;margin:10px 0 0;padding:8px 10px;border-radius:var(--r-md);background:var(--warn-bg);color:var(--warn)}
.ltg-root .ltg-err p{margin:0;min-width:0}
.ltg-root .ltg-err-btn{flex:none;min-height:30px;padding:4px 10px;border:1px solid var(--warn-line);border-radius:var(--r-sm);background:var(--panel);color:var(--warn);white-space:nowrap}
.ltg-root .ltg-state{padding:4px 0}
.ltg-root .desk-state .btn{min-height:34px;padding:6px 14px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--panel);color:var(--ink-2);box-shadow:var(--shadow-btn)}
.ltg-root .ltg-loading{display:grid;gap:6px;padding:4px 0;color:var(--ink-3)}
.ltg-root .ltg-skel{display:block;height:14px;width:72%;border-radius:var(--r-pill);background:var(--raise)}
@media (hover:hover){
  .ltg-root .ltg-sep:not(.is-open):hover{background:var(--raise)}
  .ltg-root .ltg-sep.is-open:hover{border-color:var(--ac-2);background:var(--panel-2)}
  .ltg-root .ltg-x:hover{background:var(--rule-2);color:var(--ink)}
  .ltg-root .ltg-addbtn:hover{background:var(--raise)}
  .ltg-root .ltg-addcat:not(:disabled):hover,.ltg-root .ltg-status-act:not(:disabled):hover{border-color:var(--ac-2);background:var(--panel-2)}
}
@media (max-width:760px){
  .ltg-root .ltg-tag{font-size:var(--ty-body-size);font-weight:var(--ty-body-weight);line-height:var(--ty-body-lh)}
  .ltg-root .ltg-sep,.ltg-root .ltg-addbtn,.ltg-root .ltg-x{position:relative}
  .ltg-root .ltg-sep::after,.ltg-root .ltg-addbtn::after,.ltg-root .ltg-x::after{content:"";position:absolute;top:50%;left:50%;width:max(100%,40px);height:40px;transform:translate(-50%,-50%)}
  .ltg-root .ltg-sep::after{width:100%}
  .ltg-root .ltg-addcat,.ltg-root .ltg-status-act,.ltg-root .ltg-err-btn,.ltg-root .ltg-inline .ltg-ok,.ltg-root .ltg-inline .ltg-cancel{min-height:40px}
  .ltg-root .ltg-in{min-height:40px}
  .ltg-root .ltg-newk{grid-template-columns:minmax(0,1.5fr) minmax(0,1fr) auto}
}
`;

let sharedSheet = null;
let sheetUsers = 0;

function acquireStyles() {
  if (!sharedSheet) {
    sharedSheet = new CSSStyleSheet();
    sharedSheet.replaceSync(STYLES);
  }
  if (sheetUsers === 0 && !document.adoptedStyleSheets.includes(sharedSheet)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sharedSheet];
  }
  sheetUsers += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    sheetUsers = Math.max(0, sheetUsers - 1);
    if (sheetUsers === 0 && sharedSheet) {
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== sharedSheet);
    }
  };
}

function el(tag, cls = '', text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function isConflict(error) {
  return error?.status === 409 || error?.code === 'stale_revision' || error?.state === 'conflict';
}

function formatError(error, fallback) {
  if (isConflict(error)) return '这份刚被改过，填的先留着，刷新后再试';
  return toldOr(error, fallback);
}

function flattenTags(rows) {
  const out = [];
  const seen = new Set();
  for (const row of rows || []) {
    if (row?.id === 'public' || row?.readOnly) continue;
    for (const tag of row.tags || []) {
      const val = String(tag?.value || '').trim();
      if (val && !seen.has(val)) {
        seen.add(val);
        out.push(val);
      }
    }
  }
  return out;
}

function diffTagLists(was, now) {
  const a = Array.isArray(was) ? was : [];
  const b = Array.isArray(now) ? now : [];
  const add = b.filter(w => !a.includes(w));
  const cut = a.filter(w => !b.includes(w));
  return [
    add.length ? `加上${add.join('、')}` : '',
    cut.length ? `去掉${cut.join('、')}` : '',
  ].filter(Boolean).join('，');
}

export function mount(ctx) {
  const {root, signal} = ctx;
  const run = ctx.run;
  const stateBlockFn = ctx.stateBlock || defaultStateBlock;
  const releaseStyles = acquireStyles();

  // Capture library host before clipview moves the slot node into its dialog.
  const libraryHost = root.closest('.lib10')?.parentElement || ctx.libraryRoot || null;

  let disposed = false;
  let activeAssetId = null;
  let loadSeq = 0;
  let pendingRead = null;
  let viewState = 'idle'; // 'idle' | 'loading' | 'error'
  let loadError = null;
  let expanded = Boolean(ctx.initialExpanded);
  let busySave = false;
  let busyFill = false;
  let assetData = null; // {assetId, version, revision, rows, facts}
  let addingInCatId = null;
  let saveError = null; // {message, retry?}
  let lastFillInfo = null; // {categoryId, name, filled, unknown, partial}
  const drafts = new Map(); // assetId -> {kindName, kindTag, addDraft, sayText}

  function getDraft(id = activeAssetId) {
    if (!id) return {kindName: '', kindTag: '', addDraft: '', sayText: ''};
    if (!drafts.has(id)) drafts.set(id, {kindName: '', kindTag: '', addDraft: '', sayText: ''});
    return drafts.get(id);
  }

  // DOM skeleton
  const section = el('section', 'ltg-root');
  section.dataset.designId = 'library-tags';
  section.dataset.designComponent = 'tagedit';
  section.dataset.designComponentTier = 'new';
  section.dataset.designComponentType = '数据录入/表单';

  const head = el('header', 'ltg-head');
  const heading = el('h3', 'ty-card-title', '标签');
  const sepBtn = el('button', 'btn ty-note bare sm ltg-sep', '分开改');
  sepBtn.type = 'button';
  sepBtn.setAttribute('data-ltg-sep', '');
  head.append(heading, sepBtn);

  const stateHost = el('div', 'ltg-state');
  stateHost.hidden = true;

  const flatRow = el('div', 'ltg-tagrow');
  flatRow.setAttribute('data-ltg-flat', '');

  const sayHost = el('div', 'ltg-say');
  sayHost.setAttribute('data-ltg-say', '');

  const sepBox = el('div', 'ltg-sepbox');
  sepBox.setAttribute('data-ltg-sepbox', '');
  sepBox.hidden = true;

  const rowsList = el('ul', 'ltg-rows');
  rowsList.setAttribute('data-ltg-rows', '');

  const errBar = el('div', 'ltg-err');
  errBar.setAttribute('role', 'alert');
  errBar.setAttribute('data-ltg-err', '');
  errBar.hidden = true;
  const errMsg = el('p', 'ty-note', '');
  const errRetryBtn = el('button', 'ltg-err-btn ty-note', '再试一次');
  errRetryBtn.type = 'button';
  errRetryBtn.setAttribute('data-ltg-retry-save', '');
  errBar.append(errMsg, errRetryBtn);

  const newk = el('div', 'ltg-newk');
  const kindNameInput = el('input', 'ty-body ltg-in');
  kindNameInput.type = 'text';
  kindNameInput.placeholder = '新类，比如天气';
  kindNameInput.setAttribute('aria-label', '新的一类叫什么');
  kindNameInput.setAttribute('data-ltg-kindname', '');
  kindNameInput.maxLength = 20;

  const kindTagInput = el('input', 'ty-body ltg-in');
  kindTagInput.type = 'text';
  kindTagInput.placeholder = '有雾';
  kindTagInput.setAttribute('aria-label', '第一个标签');
  kindTagInput.setAttribute('data-ltg-kindtag', '');
  kindTagInput.maxLength = 20;

  const kindAddBtn = el('button', 'ltg-addcat ty-note', '加一类');
  kindAddBtn.type = 'button';
  kindAddBtn.setAttribute('data-ltg-kindadd', '');
  newk.append(kindNameInput, kindTagInput, kindAddBtn);

  const fillBar = el('div', 'ltg-status');
  fillBar.setAttribute('data-ltg-fillbar', '');
  fillBar.hidden = true;
  const fillMsg = el('p', 'ty-note', '');
  const fillBtn = el('button', 'ltg-status-act ty-note', '用 AI 补');
  fillBtn.type = 'button';
  fillBtn.setAttribute('data-ltg-fill', '');
  fillBar.append(fillMsg, fillBtn);

  const humanNote = el('small', 'ty-note ltg-note', '你改过的，AI 不会再动');

  sepBox.append(rowsList, errBar, newk, fillBar, humanNote);
  section.append(head, stateHost, flatRow, sayHost, sepBox);
  root.replaceChildren(section);

  function saveCurrentDraftInputs() {
    if (!activeAssetId) return;
    const d = getDraft(activeAssetId);
    d.kindName = kindNameInput.value;
    d.kindTag = kindTagInput.value;
    d.sayText = sayline.getText();
  }

  function restoreDraftInputs() {
    const d = getDraft(activeAssetId);
    kindNameInput.value = d.kindName || '';
    kindTagInput.value = d.kindTag || '';
    sayline.setText(d.sayText || '');
  }

  function emitTagsChanged() {
    if (libraryHost) {
      libraryHost.dispatchEvent(new CustomEvent('library-tags-changed', {
        detail: {assetId: activeAssetId, data: assetData},
      }));
    }
    root.dispatchEvent(new CustomEvent('tags-changed', {
      bubbles: true,
      detail: {assetId: activeAssetId, data: assetData},
    }));
  }

  function mapTellProposal(data) {
    const rawFields = Array.isArray(data?.fields) ? data.fields : [];
    const fields = rawFields.map(f => ({
      key: f.key,
      name: f.name || '标签',
      chips: true,
      was: Array.isArray(f.from) ? f.from : [],
      value: Array.isArray(f.to) ? f.to : [],
      summary: value => diffTagLists(f.from, value) || '标签没有变化',
      show: true,
    }));
    const unheard = Array.isArray(data?.unheard) ? data.unheard.filter(Boolean) : [];
    const leftover = Array.isArray(data?.leftover) ? data.leftover.filter(Boolean) : [];
    const miss = unheard.length
      ? unheard
      : (leftover.length ? [`没听懂：${leftover.join('、')}`] : []);
    return {fields, miss, note: data?.note};
  }

  const sayline = mountSayline(sayHost, {
    scope: 'tags',
    designId: 'library-say',
    title: '说一句，AI 一键改标签',
    placeholder: '比如：加上下雨，去掉人物',
    buttonLabel: '一键改好',
    sticky: false,
    onTell: async (text, info) => {
      if (!activeAssetId || typeof run !== 'function') {
        return {fields: [], miss: ['先打开一个素材再改标签']};
      }
      const res = await run('footage.tell', {
        scope: 'tags',
        targetRef: `library/${activeAssetId}`,
        text,
        revision: assetData?.revision,
      }, {signal: info.signal});
      return mapTellProposal(res?.data ?? res);
    },
    onApply: async changes => {
      if (!activeAssetId) return {};
      // Do not pass page abort signal so confirmed writes always finish.
      const res = await run('footage.tell.apply', {
        scope: 'tags',
        targetRef: `library/${activeAssetId}`,
        fields: changes.map(c => ({key: c.key, to: c.value})),
        expectedRevision: assetData?.revision,
        revision: assetData?.revision,
      });
      const data = res?.data ?? res ?? {};
      const summary = changes.map(c => c.summary).join('；');
      await loadAsset(activeAssetId, {keepDrafts: true, silent: true});
      emitTagsChanged();
      return {undoToken: data.undoToken ?? null, summary};
    },
    onUndo: async undoToken => {
      if (!undoToken) return;
      await run('footage.tell.undo', {undoToken});
      await loadAsset(activeAssetId, {keepDrafts: true, silent: true});
      emitTagsChanged();
    },
    onConflict: async () => {
      setSaveError('这份刚被改过，原话还在框里，刷新后再点一次', null);
      if (activeAssetId) {
        await loadAsset(activeAssetId, {keepDrafts: true, silent: true}).catch(() => {});
      }
    },
  });

  function setSaveError(message, retryFn) {
    saveError = message ? {message, retry: retryFn || null} : null;
    renderErrorBar();
  }

  function renderErrorBar() {
    if (!saveError?.message) {
      errBar.hidden = true;
      errMsg.textContent = '';
      errRetryBtn.hidden = true;
      return;
    }
    errBar.hidden = false;
    errMsg.textContent = saveError.message;
    errRetryBtn.hidden = typeof saveError.retry !== 'function';
  }

  function renderFillBar() {
    if (!lastFillInfo) {
      fillBar.hidden = true;
      return;
    }
    const unknown = Number(lastFillInfo.unknown) || 0;
    const left = lastFillInfo.left !== undefined ? Number(lastFillInfo.left) : unknown;
    if (!(unknown > 0 || (lastFillInfo.partial && left > 0))) {
      fillBar.hidden = true;
      return;
    }
    fillBar.hidden = false;
    fillBar.classList.toggle('is-warn', Boolean(lastFillInfo.partial && left > 0));
    if (lastFillInfo.partial && left > 0) {
      fillMsg.textContent = `「${lastFillInfo.name}」还有 ${left} 个没补`;
      fillBtn.textContent = '接着补';
      fillBtn.hidden = false;
    } else if (left > 0) {
      fillMsg.textContent = lastFillInfo.filled > 0
        ? `「${lastFillInfo.name}」补上了 ${lastFillInfo.filled} 个，还有 ${unknown} 个没认出来`
        : `「${lastFillInfo.name}」还有 ${unknown} 个没认出来`;
      fillBtn.textContent = '用 AI 补';
      fillBtn.hidden = false;
    } else {
      fillMsg.textContent = `「${lastFillInfo.name}」还有 ${unknown} 个没认出来`;
      fillBtn.hidden = true;
    }
    fillBtn.disabled = busyFill || busySave;
  }

  function renderStateBlock() {
    stateHost.replaceChildren();
    if (viewState === 'loading') {
      stateHost.hidden = false;
      stateHost.innerHTML = `<div class="ltg-loading" data-design-state="loading" role="status"><span class="ltg-skel" aria-hidden="true"></span><small class="ty-note">正在读标签，读完自动出来</small></div>`;
      return;
    }
    if (viewState === 'error') {
      stateHost.hidden = false;
      const detail = toldOr(loadError, '原来的标签没有动，再试一次就行');
      stateHost.innerHTML = stateBlockFn('error', {
        title: '标签没读到',
        detail,
      });
      const act = stateHost.querySelector('[data-state-action]');
      if (act) {
        act.addEventListener('click', () => {
          if (activeAssetId) loadAsset(activeAssetId, {keepDrafts: true});
        });
      }
      return;
    }
    stateHost.hidden = true;
  }

  function renderFlat() {
    const rows = assetData?.rows || [];
    const words = flattenTags(rows);
    flatRow.replaceChildren();
    if (!words.length) {
      flatRow.append(el('small', 'ty-note ltg-ro', '还没有标签，点右上角「分开改」或直接说一句'));
      return;
    }
    for (const w of words) {
      flatRow.append(el('span', 'ltg-chip ty-label', w));
    }
  }

  function renderExpanded() {
    const rows = assetData?.rows || [];
    rowsList.replaceChildren();
    for (const row of rows) {
      const li = el('li');
      li.dataset.ltgCat = row.id;
      const catCell = el('small', 'ty-note ltg-cat', row.name);
      if (!row.builtin) {
        catCell.append(el('small', 'ty-label ltg-yours', '你加的'));
      }

      const vals = el('div', 'ltg-vals');
      if (row.readOnly) {
        vals.append(el('small', 'ty-note ltg-ro', row.note || '程序量的，这一段没毛病'));
      } else {
        for (const t of row.tags || []) {
          const chip = el('span', 'ltg-tag ty-label');
          chip.dataset.source = t.source || 'ai';
          chip.append(t.value);
          const rm = el('button', 'ltg-x');
          rm.type = 'button';
          rm.disabled = busySave;
          rm.setAttribute('aria-label', `去掉${t.value}`);
          rm.setAttribute('data-ltg-del', t.value);
          rm.dataset.ltgCatId = row.id;
          rm.innerHTML = ICONS.x;
          chip.append(rm);
          vals.append(chip);
        }

        if (addingInCatId === row.id) {
          const wrap = el('span', 'ltg-inline');
          const inp = el('input', 'ty-body');
          inp.type = 'text';
          inp.maxLength = 20;
          inp.placeholder = '输入标签词';
          inp.setAttribute('aria-label', `给${row.name}加一个标签`);
          inp.setAttribute('data-ltg-addinput', '');
          inp.value = getDraft().addDraft || '';
          inp.addEventListener('input', () => {
            getDraft().addDraft = inp.value;
          });
          inp.addEventListener('keydown', e => {
            if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) {
              e.preventDefault();
              commitAddTag(row.id, inp.value);
            } else if (e.key === 'Escape') {
              addingInCatId = null;
              getDraft().addDraft = '';
              renderExpanded();
            }
          });
          const okBtn = el('button', 'ltg-ok ty-note', '加上');
          okBtn.type = 'button';
          okBtn.disabled = busySave;
          okBtn.addEventListener('click', () => commitAddTag(row.id, inp.value));
          const cancelBtn = el('button', 'ltg-cancel ty-note', '取消');
          cancelBtn.type = 'button';
          cancelBtn.addEventListener('click', () => {
            addingInCatId = null;
            getDraft().addDraft = '';
            renderExpanded();
          });
          wrap.append(inp, okBtn, cancelBtn);
          vals.append(wrap);
          queueMicrotask(() => inp.focus?.());
        } else {
          const addBtn = el('button', 'ltg-addbtn ty-note');
          addBtn.type = 'button';
          addBtn.disabled = busySave;
          addBtn.setAttribute('data-ltg-add', row.id);
          addBtn.innerHTML = `${ICONS.plus}<span>加</span>`;
          vals.append(addBtn);
        }
      }
      li.append(catCell, vals);
      rowsList.append(li);
    }
    kindAddBtn.disabled = busySave;
    renderErrorBar();
    renderFillBar();
  }

  function render() {
    sepBtn.textContent = expanded ? '收起来' : '分开改';
    sepBtn.classList.toggle('is-open', expanded);
    sepBtn.disabled = !activeAssetId || viewState === 'loading';

    if (viewState === 'loading' || viewState === 'error') {
      renderStateBlock();
      flatRow.hidden = true;
      sayHost.hidden = true;
      sepBox.hidden = true;
      return;
    }

    stateHost.hidden = true;
    if (expanded) {
      flatRow.hidden = true;
      sayHost.hidden = true;
      sepBox.hidden = false;
      renderExpanded();
    } else {
      sepBox.hidden = true;
      flatRow.hidden = false;
      sayHost.hidden = false;
      renderFlat();
    }
  }

  async function saveChanges(changes, retryFn) {
    if (!activeAssetId || !assetData || busySave) return;
    busySave = true;
    setSaveError(null, null);
    render();
    try {
      // Do not pass page abort signal so writes complete safely.
      const res = await run('tags.save', {
        assetId: activeAssetId,
        version: assetData.version,
        revision: assetData.revision,
        changes,
      });
      const data = res?.data ?? res;
      if (data && Array.isArray(data.rows)) {
        assetData = {
          ...assetData,
          rows: data.rows,
          revision: data.revision,
        };
      }
      addingInCatId = null;
      getDraft().addDraft = '';
      busySave = false;
      render();
      emitTagsChanged();
    } catch (error) {
      busySave = false;
      const msg = formatError(error, '没存上，再点一次试试');
      setSaveError(msg, isConflict(error) ? null : retryFn);
      if (isConflict(error)) {
        await loadAsset(activeAssetId, {keepDrafts: true, silent: true}).catch(() => {});
      }
      render();
    }
  }

  function commitRemoveTag(catId, value) {
    const changes = [{category: catId, value, action: 'remove'}];
    return saveChanges(changes, () => commitRemoveTag(catId, value));
  }

  function commitAddTag(catId, rawVal) {
    const val = String(rawVal || '').trim();
    if (!val) {
      setSaveError('先输入标签词再点加上', null);
      return;
    }
    if (val.length > 20) {
      setSaveError('标签不能超过 20 个字', null);
      return;
    }
    const changes = [{category: catId, value: val, action: 'add'}];
    return saveChanges(changes, () => commitAddTag(catId, val));
  }

  async function commitAddCategory() {
    if (busySave) return;
    const name = kindNameInput.value.trim();
    const firstTerm = kindTagInput.value.trim();
    if (!name) {
      setSaveError('先写这一类叫什么，比如天气', null);
      kindNameInput.focus();
      return;
    }
    if (name.length > 20 || firstTerm.length > 20) {
      setSaveError('类别名和标签词不能超过 20 个字', null);
      return;
    }
    const terms = firstTerm ? [firstTerm] : [];
    busySave = true;
    setSaveError(null, null);
    render();
    try {
      const res = await run('tags.add', {name, terms});
      const data = res?.data ?? res ?? {};
      kindNameInput.value = '';
      kindTagInput.value = '';
      const d = getDraft();
      d.kindName = '';
      d.kindTag = '';
      lastFillInfo = {
        categoryId: data.categoryId,
        name,
        filled: Number(data.filled) || 0,
        unknown: Number(data.unknown) || 0,
        left: Number(data.unknown) || 0,
        partial: false,
      };
      busySave = false;
      if (activeAssetId) {
        await loadAsset(activeAssetId, {keepDrafts: true, silent: true});
      }
      render();
      emitTagsChanged();
    } catch (error) {
      busySave = false;
      // Preserve typed inputs so user can retry immediately.
      setSaveError(formatError(error, '没加上这一类，再点一次试试'), () => commitAddCategory());
      render();
    }
  }

  async function commitFillCategory() {
    if (!lastFillInfo?.categoryId || busyFill) return;
    const target = lastFillInfo;
    busyFill = true;
    setSaveError(null, null);
    renderFillBar();
    try {
      const res = await run('tags.fill', {categoryId: target.categoryId});
      const data = res?.data ?? res ?? {};
      const rem = Number(data.unknown) || 0;
      const left = data.left !== undefined ? (Number(data.left) || 0) : rem;
      const filled = Number(data.filled) || 0;
      lastFillInfo = {
        ...target,
        filled: (target.filled || 0) + filled,
        unknown: rem,
        left,
        partial: left > 0,
      };
      busyFill = false;
      if (activeAssetId) {
        await loadAsset(activeAssetId, {keepDrafts: true, silent: true});
      }
      render();
      emitTagsChanged();
    } catch (error) {
      busyFill = false;
      if (error?.state === 'cancelled') {
        renderFillBar();
        return;
      }
      const remLeft = target.left !== undefined ? (Number(target.left) || 0) : (Number(target.unknown) || 0);
      lastFillInfo = {...target, partial: remLeft > 0};
      setSaveError(formatError(error, 'AI 补到一半停下了，补好的都存下来了'), () => commitFillCategory());
      render();
    }
  }

  async function loadAsset(assetId, {keepDrafts = false, silent = false} = {}) {
    if (!assetId || disposed || signal.aborted) {
      activeAssetId = null;
      assetData = null;
      root.hidden = true;
      return;
    }
    root.hidden = false;
    if (activeAssetId && activeAssetId !== assetId) {
      saveCurrentDraftInputs();
      addingInCatId = null;
      saveError = null;
      assetData = null;
      sayline.fold();
    }
    activeAssetId = assetId;
    if (!keepDrafts) restoreDraftInputs();
    pendingRead?.abort();
    const controller = new AbortController();
    pendingRead = controller;
    const reqSeq = ++loadSeq;
    const reqSignal = AbortSignal.any([signal, controller.signal]);

    if (!silent && !assetData) {
      viewState = 'loading';
      render();
    }

    try {
      const res = await run('tags.show', {assetId}, {signal: reqSignal});
      if (disposed || reqSignal.aborted || reqSeq !== loadSeq || activeAssetId !== assetId) return;
      const data = res?.data ?? res;
      assetData = {
        assetId: data.assetId || assetId,
        version: data.version ?? 1,
        revision: data.revision ?? 0,
        rows: Array.isArray(data.rows) ? data.rows : [],
        facts: data.facts || '',
      };
      loadError = null;
      viewState = 'idle';
      render();
    } catch (error) {
      if (disposed || reqSignal.aborted || reqSeq !== loadSeq || activeAssetId !== assetId) return;
      loadError = error;
      if (!silent) {
        viewState = 'error';
      } else {
        setSaveError(formatError(error, '没读到最新的标签，再试一次'), () => loadAsset(assetId, {keepDrafts: true}));
      }
      render();
    } finally {
      if (pendingRead === controller) pendingRead = null;
    }
  }

  function onLibraryChange(event) {
    const selected = event?.detail?.selected ?? ctx.library?.data?.selected;
    const nextId = selected?.assetId || null;
    if (!nextId) {
      if (activeAssetId) saveCurrentDraftInputs();
      activeAssetId = null;
      assetData = null;
      pendingRead?.abort();
      root.hidden = true;
      return;
    }
    if (nextId !== activeAssetId) {
      loadAsset(nextId, {keepDrafts: false});
    }
  }

  // Event listeners
  sepBtn.addEventListener('click', () => {
    expanded = !expanded;
    if (!expanded) {
      addingInCatId = null;
      saveError = null;
    }
    render();
  }, {signal});

  rowsList.addEventListener('click', e => {
    const delBtn = e.target.closest('[data-ltg-del]');
    if (delBtn) {
      commitRemoveTag(delBtn.dataset.ltgCatId, delBtn.dataset.ltgDel);
      return;
    }
    const addBtn = e.target.closest('[data-ltg-add]');
    if (addBtn) {
      addingInCatId = addBtn.dataset.ltgAdd;
      getDraft().addDraft = '';
      renderExpanded();
    }
  }, {signal});

  kindNameInput.addEventListener('input', () => { getDraft().kindName = kindNameInput.value; }, {signal});
  kindTagInput.addEventListener('input', () => { getDraft().kindTag = kindTagInput.value; }, {signal});
  kindAddBtn.addEventListener('click', () => commitAddCategory(), {signal});
  kindTagInput.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      commitAddCategory();
    }
  }, {signal});
  fillBtn.addEventListener('click', () => commitFillCategory(), {signal});
  errRetryBtn.addEventListener('click', () => {
    if (typeof saveError?.retry === 'function') saveError.retry();
  }, {signal});

  if (libraryHost) {
    libraryHost.addEventListener('library-change', onLibraryChange, {signal});
  }

  const initialId = ctx.library?.data?.selected?.assetId || ctx.assetId || null;
  if (initialId) {
    loadAsset(initialId);
  } else {
    root.hidden = true;
  }

  return {
    el: section,
    sayline,
    refresh(assetId) {
      return loadAsset(assetId || activeAssetId, {keepDrafts: true});
    },
    setExpanded(flag) {
      expanded = Boolean(flag);
      render();
    },
    setFillInfo(info) {
      lastFillInfo = info || null;
      renderFillBar();
    },
    setSaveError(message, retryFn) {
      setSaveError(message, retryFn);
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      pendingRead?.abort();
      sayline.destroy();
      releaseStyles();
    },
  };
}

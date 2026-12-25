// Single-item peek modal for Inbox (F41, 7th draft).
// Reuses ui/clipview.js (openClipView) and ui/sayline.js (scope: 'one').

import {withFrameWidth} from '/ui/desk.js';
import {openClipView} from '/ui/clipview.js';
import {mountSayline} from '/ui/sayline.js';

const CSS = `
.inbox-peek-dlg .shz,
.inbox-peek-dlg [data-meta],
.inbox-peek-dlg [data-where-wrap],
.inbox-peek-dlg [data-spoken-wrap],
.inbox-peek-dlg [data-meta-more],
.inbox-peek-dlg [data-tags-section],
.inbox-peek-dlg [data-links],
.inbox-peek-dlg [data-star],
.inbox-peek-dlg [data-addpart],
.inbox-peek-dlg [data-addto]{display:none!important}
.inbox-peek-dlg .stage{max-width:none;aspect-ratio:auto;width:100%}
.inbox-peek-dlg .told1{margin-top:12px}
.inbox-peek-dlg .told1 b{color:var(--ac-soft);font-weight:var(--ty-reading-body-weight)}
.inbox-peek-dlg .aifh{margin:0}
.inbox-peek-dlg .airs{margin-top:14px}
.inbox-peek-dlg .crb{display:flex;flex-direction:column;gap:12px}
.inbox-peek-dlg .crb .sayl{margin-top:4px;position:relative;top:auto}
.inbox-peek-dlg .peek-banner{
  padding:8px 12px;border-radius:10px;
  background:var(--warn-bg);color:var(--warn-ink);
  box-shadow:inset 0 0 0 1px var(--warn-line);
}
.inbox-peek-dlg .peek-unsaved{
  display:grid;gap:8px;padding:10px 12px;border-radius:12px;
  background:var(--warn-bg);color:var(--ink);
  box-shadow:inset 0 0 0 1px var(--warn-line);
}
.inbox-peek-dlg .peek-unsaved-acts{display:flex;flex-wrap:wrap;gap:6px}
.inbox-peek-dlg .peek-unsaved-acts .btn{
  min-height:36px;padding:6px 12px;border:1px solid var(--rule-2);border-radius:var(--r-md);
  background:var(--panel);color:var(--ink-2);white-space:nowrap;
}
.inbox-peek-dlg .peek-unsaved-acts .btn.pri{
  border-color:var(--ac-soft);background:var(--ac-soft);color:var(--on-ac);
}
.inbox-peek-dlg .peek-sep{display:grid;gap:10px}
.inbox-peek-dlg .peek-sep[hidden]{display:none!important}
.inbox-peek-dlg .peek-sep label{display:grid;gap:4px;min-width:0}
.inbox-peek-dlg .peek-sep input,
.inbox-peek-dlg .peek-sep select{
  width:100%;min-width:0;min-height:40px;padding:8px 12px;
  border:1px solid var(--rule-2);border-radius:var(--r-md);
  background:var(--panel);color:var(--ink);font:inherit;
}
.inbox-peek-dlg .peek-sep input:focus,
.inbox-peek-dlg .peek-sep select:focus{outline:2px solid var(--ac);outline-offset:1px}
.inbox-peek-dlg.is-sep .peek-say-host{display:none}
.inbox-peek-dlg .crf.acts{
  display:flex;align-items:center;justify-content:space-between;gap:12px;
  padding:14px 24px 16px 16px;border-top:1px solid var(--rule);
}
.inbox-peek-dlg.asking .crf,
.inbox-peek-dlg.asking .crf.acts,
.inbox-peek-dlg:has(.sayl.asking) .crf{display:none}
.inbox-peek-dlg .crf.acts .addto{margin:0;display:flex;align-items:center;gap:8px;width:auto}
.inbox-peek-dlg .crf.acts .btn.bare{
  min-height:40px;padding:8px 10px;border:0;border-radius:var(--r-md);
  background:none;color:var(--ac-soft);box-shadow:none;white-space:nowrap;
}
.inbox-peek-dlg .crf.acts .btn.pri{
  min-height:42px;padding:9px 22px;border:1px solid var(--ac-soft);border-radius:var(--r-md);
  background:var(--ac-soft);color:var(--on-ac);white-space:nowrap;
}
.inbox-peek-dlg .crf.acts .btn:disabled{opacity:.55;cursor:not-allowed}
@media (hover:hover){
  .inbox-peek-dlg .crf.acts .btn.bare:not(:disabled):hover{background:var(--raise)}
  .inbox-peek-dlg .crf.acts .btn.pri:not(:disabled):hover{background:var(--ac-hover);border-color:var(--ac-hover)}
  .inbox-peek-dlg .peek-unsaved-acts .btn:not(:disabled):hover{border-color:var(--ac-2)}
}
@media (max-width:760px){
  .inbox-peek-dlg .crf.acts{padding:12px 16px;gap:10px}
  .inbox-peek-dlg .crf.acts .btn.bare,
  .inbox-peek-dlg .crf.acts .btn.pri{min-height:44px}
  .inbox-peek-dlg .peek-unsaved-acts .btn{min-height:40px}
  .inbox-peek-dlg .peek-sep input,
  .inbox-peek-dlg .peek-sep select{min-height:44px}
}
`;

let sharedSheet = null;
let styleUsers = 0;

function acquireStyles() {
  if (!sharedSheet) {
    if ('adoptedStyleSheets' in document && typeof CSSStyleSheet === 'function') {
      sharedSheet = new CSSStyleSheet();
      sharedSheet.replaceSync(CSS);
    } else {
      sharedSheet = document.createElement('style');
      sharedSheet.dataset.inboxPeekStyles = '1';
      sharedSheet.textContent = CSS;
    }
  }
  if (sharedSheet instanceof CSSStyleSheet) {
    if (!document.adoptedStyleSheets.includes(sharedSheet)) {
      document.adoptedStyleSheets = [...document.adoptedStyleSheets, sharedSheet];
    }
  } else if (!sharedSheet.isConnected) {
    document.head.append(sharedSheet);
  }
  styleUsers += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    styleUsers = Math.max(0, styleUsers - 1);
    if (styleUsers === 0) {
      if (sharedSheet instanceof CSSStyleSheet) {
        document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== sharedSheet);
      } else {
        sharedSheet.remove();
      }
    }
  };
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function splitTags(raw) {
  if (Array.isArray(raw)) return raw.map(x => String(x || '').trim()).filter(Boolean);
  return String(raw || '').split(/[、,，\s]+/).map(x => x.trim()).filter(Boolean);
}

function sameTags(a, b) {
  const sa = splitTags(a);
  const sb = splitTags(b);
  if (sa.length !== sb.length) return false;
  return sa.every((v, i) => v === sb[i]);
}

function isConflictError(err) {
  return Boolean(err && (err.status === 409 || err.code === 'stale_revision'));
}

function unwrapRunData(res) {
  if (res && typeof res === 'object' && 'data' in res && 'state' in res) {
    return res.data;
  }
  return res?.data ?? res;
}

function collectAlbumScenes(album, currentScene = '') {
  const opts = [];
  for (const sc of album?.scenes || []) {
    const name = String(sc?.name || '').trim();
    if (name && !opts.includes(name)) opts.push(name);
  }
  const cur = String(currentScene || '').trim();
  if (cur && !opts.includes(cur)) opts.push(cur);
  return opts;
}

function collectAllScenes(desk, currentScene = '') {
  const opts = [];
  for (const alb of desk?.albums || []) {
    for (const sc of alb?.scenes || []) {
      const name = String(sc?.name || '').trim();
      if (name && !opts.includes(name)) opts.push(name);
    }
  }
  const cur = String(currentScene || '').trim();
  if (cur && !opts.includes(cur)) opts.push(cur);
  return opts;
}

function normalizeClipItem(raw, fallback = {}) {
  const tags = Array.isArray(raw?.tags) ? raw.tags.slice() : (Array.isArray(fallback.tags) ? fallback.tags.slice() : []);
  const what = String(raw?.what ?? fallback.what ?? '');
  const place = String(raw?.place ?? fallback.place ?? '');
  const scene = String(raw?.scene ?? fallback.scene ?? '');
  const title = String(raw?.title ?? (what || fallback.title || raw?.assetId || fallback.assetId || ''));
  const fileName = String(raw?.fileName ?? fallback.fileName ?? '');
  const frame = String(raw?.frame ?? fallback.frame ?? '');
  const clipUrl = String(raw?.clipUrl ?? fallback.clipUrl ?? '');
  const ext = String(raw?.ext ?? fallback.ext ?? '').toLowerCase();
  const isVideo = Boolean(raw?.isVideo ?? fallback.isVideo ?? ['mp4', 'mov', 'm4v', 'mkv', 'avi', 'webm'].includes(ext));
  return {
    assetId: String(raw?.assetId ?? fallback.assetId ?? ''),
    title,
    what,
    place,
    scene,
    tags,
    fileName,
    frame,
    clipUrl,
    ext,
    isVideo,
    kind: isVideo ? 'video' : 'photo',
  };
}

function buildBatch(desk, assetId) {
  const target = String(assetId || '');
  const pileById = new Map((desk?.pile || []).map(p => [String(p.assetId), p]));

  // 1) Look inside albums first.
  for (const alb of desk?.albums || []) {
    const flat = [];
    for (const sc of alb?.scenes || []) {
      for (const it of sc?.items || []) {
        flat.push(normalizeClipItem(it, {scene: sc?.name || ''}));
      }
    }
    const idx = flat.findIndex(it => it.assetId === target);
    if (idx >= 0) {
      return {
        source: 'album',
        albumId: alb.id,
        questionId: null,
        questionKind: null,
        items: flat,
        index: idx,
        sceneOptions: collectAlbumScenes(alb, flat[idx].scene),
      };
    }
  }

  // 2) Look inside questions ("说几句").
  for (const q of desk?.questions || []) {
    const ids = (q?.assetIds || []).map(String);
    const idx = ids.indexOf(target);
    if (idx >= 0) {
      const items = ids.map((id, i) => {
        const pile = pileById.get(id) || {};
        const frame = (Array.isArray(q.frames) && q.frames[i]) || pile.frame || '';
        const what = (q.kind === 'name' && q.answer) ? String(q.answer) : (pile.what || '');
        const place = (q.kind === 'day' && q.answer) ? String(q.answer) : (pile.place || '');
        return normalizeClipItem(
          {
            assetId: id,
            title: what || pile.what || id,
            what,
            place,
            scene: pile.scene || '',
            tags: pile.tags || [],
            fileName: pile.fileName || '',
            frame,
            clipUrl: pile.clipUrl || '',
            ext: pile.ext || '',
          },
          pile,
        );
      });
      return {
        source: 'question',
        albumId: null,
        questionId: q.id,
        questionKind: q.kind,
        items,
        index: idx,
        sceneOptions: collectAllScenes(desk, items[idx].scene),
      };
    }
  }

  // 3) Fallback to desk.pile.
  const pileItems = (desk?.pile || []).map(p => normalizeClipItem(p));
  const pIdx = pileItems.findIndex(it => it.assetId === target);
  if (pIdx >= 0) {
    return {
      source: 'pile',
      albumId: null,
      questionId: null,
      questionKind: null,
      items: pileItems,
      index: pIdx,
      sceneOptions: collectAllScenes(desk, pileItems[pIdx].scene),
    };
  }
  return null;
}

function renderToldSentence(elNode, item) {
  elNode.classList.add('told1');
  elNode.replaceChildren();
  const place = String(item?.place || '').trim();
  const what = String(item?.what || '').trim();
  const scene = String(item?.scene || '').trim();
  const tags = splitTags(item?.tags);

  const clauses = [];
  if (place || what) {
    const frag = document.createDocumentFragment();
    if (place && what) {
      frag.append('在', el('b', 'ty-reading-body', place), '拍的', el('b', 'ty-reading-body', what));
    } else if (place) {
      frag.append('在', el('b', 'ty-reading-body', place), '拍的');
    } else {
      frag.append(el('b', 'ty-reading-body', what));
    }
    clauses.push(frag);
  }
  if (scene) {
    const frag = document.createDocumentFragment();
    frag.append('放在', el('b', 'ty-reading-body', `「${scene}」`));
    clauses.push(frag);
  }
  if (clauses.length) {
    clauses.forEach((frag, i) => {
      if (i > 0) elNode.append('，');
      elNode.append(frag);
    });
    elNode.append('。');
  }
  if (tags.length) {
    elNode.append(`搜${tags.join('、')}都能找到它。`);
  }
}

export function openPeek(ctx = {}, {assetId} = {}) {
  const {run, onDesk, onNotice, signal} = ctx;
  let desk = ctx.desk || {};
  let batch = buildBatch(desk, assetId);
  if (!batch || !batch.items.length) {
    onNotice?.('没找到这个素材');
    return {close() {}};
  }

  const releaseStyles = acquireStyles();
  const abort = new AbortController();
  let closed = false;
  let sepOpen = false;
  let busySave = false;
  let pendingAction = null;
  let sayline = null;
  let bodyHost = null;
  let sepBaseline = {place: '', what: '', scene: '', tags: []};

  // Persistent DOM controls inside right-hand body.
  const banner = el('div', 'peek-banner ty-note');
  banner.setAttribute('role', 'alert');
  banner.hidden = true;

  const unsavedBox = el('div', 'peek-unsaved');
  unsavedBox.setAttribute('role', 'alertdialog');
  unsavedBox.dataset.unsaved = '';
  unsavedBox.hidden = true;
  unsavedBox.append(el('p', 'ty-body', '还没存，要存吗'));
  const unsavedActs = el('div', 'peek-unsaved-acts');
  const saveSwitchBtn = el('button', 'btn ty-body pri', '存并切换');
  saveSwitchBtn.type = 'button';
  saveSwitchBtn.dataset.unsavedSave = '';
  const discardSwitchBtn = el('button', 'btn ty-body', '不存切换');
  discardSwitchBtn.type = 'button';
  discardSwitchBtn.dataset.unsavedDiscard = '';
  const stayBtn = el('button', 'btn ty-body', '留在这儿');
  stayBtn.type = 'button';
  stayBtn.dataset.unsavedStay = '';
  unsavedActs.append(saveSwitchBtn, discardSwitchBtn, stayBtn);
  unsavedBox.append(unsavedActs);

  const sayHost = el('div', 'peek-say-host');

  const sepForm = el('div', 'peek-sep');
  sepForm.dataset.sepForm = '';
  sepForm.hidden = true;

  function makeSepInput(labelText, key) {
    const lbl = el('label');
    lbl.setAttribute('data-field', '');
    lbl.append(el('span', 'field-label ty-field-label', labelText));
    const input = el('input', 'ty-body');
    input.type = 'text';
    input.dataset.sep = key;
    lbl.append(input);
    return {lbl, input};
  }

  const placeField = makeSepInput('地点或活动', 'place');
  const whatField = makeSepInput('画面是什么', 'what');

  const sceneLbl = el('label');
  sceneLbl.setAttribute('data-field', '');
  sceneLbl.append(el('span', 'field-label ty-field-label', '放进哪个场景'));
  const sceneSelect = el('select', 'ty-body');
  sceneSelect.dataset.sep = 'scene';
  sceneLbl.append(sceneSelect);

  const tagsField = makeSepInput('标签', 'tags');
  tagsField.input.placeholder = '用顿号隔开，比如：空镜、树林';

  sepForm.append(placeField.lbl, whatField.lbl, sceneLbl, tagsField.lbl);

  function currentItem() {
    return batch.items[batch.index] || batch.items[0];
  }

  function showBanner(msg) {
    if (!msg) {
      banner.hidden = true;
      banner.textContent = '';
      return;
    }
    banner.textContent = String(msg);
    banner.hidden = false;
  }

  function fillSceneOptions(sceneValue) {
    const cur = currentItem();
    const opts = batch.source === 'album'
      ? collectAlbumScenes((desk?.albums || []).find(a => a.id === batch.albumId), sceneValue || cur?.scene || '')
      : collectAllScenes(desk, sceneValue || cur?.scene || '');
    sceneSelect.replaceChildren();
    if (!opts.length && !sceneValue) {
      sceneSelect.append(new Option('未分组', ''));
    }
    opts.forEach(name => sceneSelect.append(new Option(name, name)));
    sceneSelect.value = sceneValue || '';
  }

  function syncSepInputs(item) {
    sepBaseline = {
      place: String(item?.place || ''),
      what: String(item?.what || ''),
      scene: String(item?.scene || ''),
      tags: splitTags(item?.tags),
    };
    placeField.input.value = sepBaseline.place;
    whatField.input.value = sepBaseline.what;
    fillSceneOptions(sepBaseline.scene);
    tagsField.input.value = sepBaseline.tags.join('、');
  }

  function getSepDiff() {
    const changes = [];
    const nextPlace = placeField.input.value.trim();
    const nextWhat = whatField.input.value.trim();
    const nextScene = sceneSelect.value;
    const nextTags = splitTags(tagsField.input.value);
    if (nextPlace !== sepBaseline.place) changes.push({key: 'place', to: nextPlace, by: 'human'});
    if (nextWhat !== sepBaseline.what) changes.push({key: 'what', to: nextWhat, by: 'human'});
    if (nextScene !== sepBaseline.scene) changes.push({key: 'scene', to: nextScene, by: 'human'});
    if (!sameTags(nextTags, sepBaseline.tags)) changes.push({key: 'tags', to: nextTags, by: 'human'});
    return changes;
  }

  function isSepDirty() {
    return sepOpen && getSepDiff().length > 0;
  }

  function isSayDirty() {
    if (!sayline) return false;
    const formEl = sayline.el?.querySelector('[data-aiform]');
    const formOpen = Boolean(formEl && !formEl.hidden);
    const hasDraft = Boolean(sayline.getText?.().trim());
    return formOpen || hasDraft;
  }

  function hasUnsavedChanges() {
    return isSepDirty() || isSayDirty();
  }

  function setSepOpen(open) {
    sepOpen = Boolean(open);
    sepForm.hidden = !sepOpen;
    cv.dialog.classList.toggle('is-sep', sepOpen);
    sepToggleBtn.textContent = sepOpen ? '收起' : '分开改';
    if (sepOpen) {
      syncSepInputs(currentItem());
      placeField.input.focus({preventScroll: true});
    }
  }

  async function refreshDesk({preserveInputs = false} = {}) {
    if (typeof run !== 'function') return desk;
    const res = await run('footage.desk', {
      scanId: desk.scanId,
      planId: desk.planId,
    });
    const nextDesk = unwrapRunData(res);
    if (!nextDesk) return desk;
    desk = nextDesk;
    const curId = currentItem()?.assetId;
    const rebuilt = buildBatch(desk, curId);
    if (rebuilt) {
      batch = rebuilt;
    }
    onDesk?.(desk);
    if (!preserveInputs) {
      syncSepInputs(currentItem());
    } else {
      const keptScene = sceneSelect.value;
      fillSceneOptions(keptScene);
      sceneSelect.value = keptScene;
    }
    return desk;
  }

  function mapTellProposal(data, item) {
    const rawFields = Array.isArray(data?.fields) ? data.fields : [];
    const byKey = new Map(rawFields.map(f => [String(f.key), f]));
    const sceneOpts = batch.sceneOptions.slice();
    if (item.scene && !sceneOpts.includes(item.scene)) sceneOpts.push(item.scene);
    const proposedScene = byKey.get('scene')?.to;
    if (proposedScene && !sceneOpts.includes(String(proposedScene))) {
      sceneOpts.push(String(proposedScene));
    }

    const defs = [
      {key: 'place', name: '地点或活动', was: item.place || ''},
      {key: 'what', name: '画面是什么', was: item.what || ''},
      {key: 'scene', name: '放进哪个场景', was: item.scene || '', options: sceneOpts},
      {key: 'tags', name: '标签', was: splitTags(item.tags).join('、')},
    ];
    const fields = defs.map(def => {
      const hit = byKey.get(def.key);
      if (!hit) {
        return {...def, value: def.was};
      }
      const val = def.key === 'tags'
        ? splitTags(hit.to).join('、')
        : String(hit.to ?? '');
      return {...def, value: val};
    });
    const miss = Array.isArray(data?.unheard) && data.unheard.length
      ? data.unheard.map(String)
      : (Array.isArray(data?.leftover) && data.leftover.length ? [`没听懂：${data.leftover.join('、')}`] : []);
    return {fields, miss, note: data?.note || ''};
  }

  function updateModalHeader() {
    const item = currentItem();
    const nameEl = cv.dialog.querySelector('[data-as="name"]');
    const fileEl = cv.dialog.querySelector('[data-as="file"]');
    const lineEl = cv.dialog.querySelector('[data-as="line"]');
    if (nameEl) nameEl.textContent = item.title || item.what || item.assetId;
    if (fileEl) {
      fileEl.textContent = item.fileName || '';
      fileEl.hidden = !item.fileName;
    }
    if (lineEl) renderToldSentence(lineEl, item);
  }

  function mountSaylineForCurrent() {
    if (sayline) {
      sayline.destroy();
      sayline = null;
    }
    const item = currentItem();
    const targetRef = `${desk.planId}/${item.assetId}`;
    sayHost.replaceChildren();
    sayline = mountSayline(sayHost, {
      scope: 'one',
      designId: 'inbox-say-one',
      title: '不对就说一句，AI 一键改好',
      placeholder: '比如：是隧道口，放进铁路',
      buttonLabel: '一键改好',
      sticky: false,
      showUnchanged: true,
      onNotice,
      onTell: async (text, {signal: tellSignal}) => {
        showBanner('');
        const res = await run('footage.tell', {
          scope: 'one',
          targetRef,
          text,
          revision: desk.revision,
        }, {signal: tellSignal});
        const data = unwrapRunData(res);
        return mapTellProposal(data || {}, currentItem());
      },
      onApply: async changes => {
        showBanner('');
        const fields = changes.map(c => ({
          key: c.key,
          to: c.key === 'tags' ? splitTags(c.value) : String(c.value ?? ''),
          by: 'human',
        }));
        const res = await run('footage.tell.apply', {
          scope: 'one',
          targetRef,
          fields,
          expectedRevision: desk.revision,
        });
        const applied = unwrapRunData(res);
        await refreshDesk({preserveInputs: false});
        updateModalHeader();
        return {
          undoToken: applied?.undoToken ?? null,
          summary: changes.map(c => c.summary).join('；'),
        };
      },
      onUndo: async undoToken => {
        showBanner('');
        if (!undoToken) return;
        const res = await run('footage.tell.undo', {undoToken});
        unwrapRunData(res);
        await refreshDesk({preserveInputs: false});
        updateModalHeader();
      },
      onConflict: async () => {
        try {
          await refreshDesk({preserveInputs: true});
          updateModalHeader();
        } catch {}
        showBanner('内容有变化，已刷新');
        onNotice?.('内容有变化，已刷新');
      },
    });
  }

  async function saveSepChanges() {
    if (busySave) return false;
    const changes = getSepDiff();
    if (!changes.length) return true;
    busySave = true;
    showBanner('');
    const primaryBtn = cv.dialog.querySelector('[data-added]');
    if (primaryBtn) primaryBtn.disabled = true;
    const item = currentItem();
    const targetRef = `${desk.planId}/${item.assetId}`;
    try {
      await run('footage.tell.apply', {
        scope: 'one',
        targetRef,
        fields: changes,
        expectedRevision: desk.revision,
      });
      await refreshDesk({preserveInputs: false});
      updateModalHeader();
      setSepOpen(false);
      onNotice?.('改好了');
      return true;
    } catch (err) {
      if (isConflictError(err)) {
        try {
          await refreshDesk({preserveInputs: true});
          updateModalHeader();
        } catch {}
        showBanner('内容有变化，已刷新');
        onNotice?.('内容有变化，已刷新');
      } else {
        showBanner(err?.message && !/[a-zA-Z]{4,}/.test(err.message) ? err.message : '没存上，再试一次');
      }
      return false;
    } finally {
      busySave = false;
      if (primaryBtn) primaryBtn.disabled = false;
    }
  }

  async function savePendingUnsaved() {
    if (isSepDirty()) return saveSepChanges();
    const formOpen = Boolean(sayline?.el?.querySelector('[data-aiform]:not([hidden])'));
    if (formOpen) {
      const yesBtn = sayline.el.querySelector('[data-aiyes]');
      if (yesBtn && !yesBtn.disabled) {
        const changes = sayline.getChanges();
        if (!changes.length) return true;
        const fields = changes.map(c => ({
          key: c.key,
          to: c.key === 'tags' ? splitTags(c.value) : String(c.value ?? ''),
          by: 'human',
        }));
        const item = currentItem();
        try {
          await run('footage.tell.apply', {
            scope: 'one',
            targetRef: `${desk.planId}/${item.assetId}`,
            fields,
            expectedRevision: desk.revision,
          });
          await refreshDesk({preserveInputs: false});
          updateModalHeader();
          onNotice?.('改好了');
          return true;
        } catch (err) {
          if (isConflictError(err)) {
            try { await refreshDesk({preserveInputs: true}); updateModalHeader(); } catch {}
            showBanner('内容有变化，已刷新');
            onNotice?.('内容有变化，已刷新');
          } else {
            showBanner(err?.message && !/[a-zA-Z]{4,}/.test(err.message) ? err.message : '没存上，再试一次');
          }
          return false;
        }
      }
    }
    if (isSayDirty()) {
      const discardLabel = pendingAction?.type === 'close' ? '不存' : '不存切换';
      showBanner(`这句还没提交给 AI，先点「一键改好」或选「${discardLabel}」`);
      return false;
    }
    return true;
  }

  function showUnsaved(action) {
    pendingAction = action;
    if (action.type === 'close') {
      saveSwitchBtn.textContent = '存好再关';
      discardSwitchBtn.textContent = '不存';
    } else {
      saveSwitchBtn.textContent = '存并切换';
      discardSwitchBtn.textContent = '不存切换';
    }
    stayBtn.textContent = '留在这儿';
    unsavedBox.hidden = false;
    saveSwitchBtn.focus({preventScroll: true});
  }

  function requestClose() {
    if (closed) return;
    if (hasUnsavedChanges()) {
      showUnsaved({type: 'close'});
      return;
    }
    cv.close();
  }

  function switchTo(nextIdx) {
    if (nextIdx < 0 || nextIdx >= batch.items.length) return;
    pendingAction = null;
    unsavedBox.hidden = true;
    showBanner('');
    batch.index = nextIdx;
    sepOpen = false;
    sepForm.hidden = true;
    cv.dialog.classList.remove('is-sep', 'asking');
    sepToggleBtn.textContent = '分开改';
    cv.update({items: batch.items, item: batch.items[nextIdx], index: nextIdx});
    updateModalHeader();
    syncSepInputs(currentItem());
    mountSaylineForCurrent();
  }

  function requestNavigate(delta) {
    const nextIdx = batch.index + delta;
    if (nextIdx < 0 || nextIdx >= batch.items.length) return;
    if (hasUnsavedChanges()) {
      showUnsaved({type: 'nav', index: nextIdx});
      return;
    }
    switchTo(nextIdx);
  }

  const sepToggleBtn = el('button', 'btn ty-body bare', '分开改');
  sepToggleBtn.type = 'button';
  sepToggleBtn.dataset.sepToggle = '';

  const cv = openClipView({
    mode: 'peek',
    designId: 'inbox-peek',
    ariaLabel: '放大看，改名字',
    item: currentItem(),
    items: batch.items,
    index: batch.index,
    isVideo: it => Boolean(it?.isVideo),
    frameUrl: it => withFrameWidth(it?.frame, 1280),
    clipUrl: it => it?.clipUrl || '',
    renderBody: host => {
      bodyHost = host;
      if (!banner.isConnected || banner.parentNode !== host) {
        host.append(banner, unsavedBox, sayHost, sepForm);
      }
    },
    footer: {
      primaryLabel: '就这样',
      onPrimary: async () => {
        if (hasUnsavedChanges()) {
          const ok = await savePendingUnsaved();
          if (!ok) return;
        }
        cv.close();
      },
    },
    onClose: () => {
      if (closed) return;
      closed = true;
      abort.abort();
      sayline?.destroy();
      sayline = null;
      releaseStyles();
    },
  });

  cv.dialog.classList.add('inbox-peek-dlg');
  const footerEl = cv.dialog.querySelector('[data-footer]');
  if (footerEl) {
    footerEl.classList.add('acts');
    const addto = footerEl.querySelector('.addto');
    if (addto) {
      footerEl.insertBefore(sepToggleBtn, addto);
    } else {
      footerEl.prepend(sepToggleBtn);
    }
  }

  sepToggleBtn.addEventListener('click', () => {
    setSepOpen(!sepOpen);
  }, {signal: abort.signal});

  saveSwitchBtn.addEventListener('click', async () => {
    const action = pendingAction;
    const ok = await savePendingUnsaved();
    if (!ok) return;
    if (action?.type === 'close') {
      pendingAction = null;
      unsavedBox.hidden = true;
      cv.close();
    } else if (action?.type === 'nav' && action.index != null) {
      switchTo(action.index);
    }
  }, {signal: abort.signal});

  discardSwitchBtn.addEventListener('click', () => {
    const action = pendingAction;
    pendingAction = null;
    unsavedBox.hidden = true;
    if (action?.type === 'close') {
      cv.close();
    } else if (action?.type === 'nav' && action.index != null) {
      switchTo(action.index);
    }
  }, {signal: abort.signal});

  stayBtn.addEventListener('click', () => {
    pendingAction = null;
    unsavedBox.hidden = true;
  }, {signal: abort.signal});

  // Intercept clipview prev/next and close clicks in capture phase so unsaved edits are never lost.
  cv.dialog.addEventListener('click', e => {
    if (e.target === cv.dialog) {
      e.stopImmediatePropagation();
      e.preventDefault();
      requestClose();
      return;
    }
    const btn = e.target.closest?.('button');
    if (!btn) return;
    if (btn.hasAttribute('data-close') || btn.hasAttribute('data-assetshut')) {
      e.stopImmediatePropagation();
      e.preventDefault();
      requestClose();
    } else if (btn.hasAttribute('data-prev')) {
      e.stopImmediatePropagation();
      e.preventDefault();
      requestNavigate(-1);
    } else if (btn.hasAttribute('data-next')) {
      e.stopImmediatePropagation();
      e.preventDefault();
      requestNavigate(1);
    }
  }, {capture: true, signal: abort.signal});

  cv.dialog.addEventListener('cancel', e => {
    e.preventDefault();
    e.stopImmediatePropagation();
    requestClose();
  }, {capture: true, signal: abort.signal});

  document.addEventListener('keydown', e => {
    if (!cv.dialog.open || e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopImmediatePropagation();
      requestClose();
      return;
    }
    const target = e.target;
    if (target instanceof HTMLElement && target.matches('input,textarea,select,[contenteditable="true"],[contenteditable=""]')) return;
    if (e.key === 'ArrowLeft') {
      e.stopImmediatePropagation();
      e.preventDefault();
      requestNavigate(-1);
    } else if (e.key === 'ArrowRight') {
      e.stopImmediatePropagation();
      e.preventDefault();
      requestNavigate(1);
    }
  }, {capture: true, signal: abort.signal});

  if (signal) {
    if (signal.aborted) {
      cv.close();
    } else {
      signal.addEventListener('abort', () => cv.close(), {once: true});
    }
  }

  updateModalHeader();
  const initialTitle = cv.dialog.querySelector('[data-as="name"]');
  if (initialTitle) {
    initialTitle.setAttribute('tabindex', '-1');
    initialTitle.focus({preventScroll: true});
  }
  syncSepInputs(currentItem());
  mountSaylineForCurrent();

  return {
    dialog: cv.dialog,
    close: () => cv.close(),
  };
}

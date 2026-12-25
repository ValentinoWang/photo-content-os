/* 口播稿页面：正文逐句定、直接改、锁段、底栏与交接提示（S16）。 */
import {run as deskRun} from '/ui/desk.js';
import {mountFrame, openPick} from '/ui/scriptframe.js';
import {combineBoth, createScriptSync, errorMessageFor} from '/ui/scriptsync.js';

const LOCK_SVG =
  '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true">' +
  '<rect width="18" height="11" x="3" y="11" rx="2"/>' +
  '<path d="M7 11V7a5 5 0 0 1 10 0v4"/>' +
  '</svg>';

const PAPER_CSS = `
.sf-root .paper>header{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px 16px;padding:22px 28px 6px 60px}
.sf-root .paper>header h2{margin:0}
.sf-root .paper>header .ty-note{margin-top:3px;color:var(--ink-3)}
.sf-root .paper>header .acts{display:flex;align-items:center;gap:8px}
.sf-root .ms{list-style:none;margin:0;display:grid;gap:10px;padding:12px 28px 32px 12px}
.sf-root .mp{display:grid;grid-template-columns:36px minmax(0,1fr) auto;gap:0 12px;align-items:start}
.sf-root .mp .prose{margin:0;font-size:var(--ty-reading-body-size);font-weight:var(--ty-reading-body-weight);line-height:var(--ty-reading-body-lh);max-width:34em;outline:none;word-break:break-word;white-space:pre-wrap}
.sf-root .mp .prose:empty::before{content:attr(data-placeholder);color:var(--ink-4);pointer-events:none}
.sf-root .mp .prose[aria-readonly=true]{cursor:default}
.sf-root .mp .mp-body{min-width:0}
.sf-root .mp .clash-tip{margin-top:4px;color:var(--warn-ink)}
.sf-root .mp .lock-tip{margin:4px 0 0;color:var(--warn-ink)}
.sf-root .mp u{text-decoration:underline;text-decoration-color:var(--ok);text-decoration-thickness:2px;text-underline-offset:6px}
.sf-root .mp .was2{margin-top:4px;color:var(--ink-3)}
.sf-root .mp>.acts{display:flex;padding-top:1px;flex-wrap:nowrap;gap:2px}
.sf-root .mpn{display:flex;flex-wrap:wrap;align-items:center;gap:2px 12px;margin:2px 0 4px}
.sf-root .mpn .btn{margin-left:-11px}
.sf-root .mind{color:var(--warn-ink)}
.sf-root .gut{display:grid;place-items:center;width:36px;height:36px;margin-top:-3px;border-radius:9px;color:var(--ink-4)}
.sf-root .gut>*{grid-area:1/1}
.sf-root .gut .ty-label{color:var(--ink-3)}
.sf-root .gut .ic{width:15px;height:15px;opacity:0}
.sf-root .gut[aria-pressed=true]{color:var(--ink-2)}
.sf-root .gut[aria-pressed=true] .ic{opacity:1}
.sf-root .gut[aria-pressed=true] .ty-label{visibility:hidden}
.sf-root .gut:focus-visible{background:var(--raise)}
.sf-root .gut:focus-visible .ic{opacity:1}
.sf-root .gut:focus-visible .ty-label{visibility:hidden}
.sf-root .dock{display:flex;align-items:center;gap:8px;padding:10px 12px 10px 20px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-float),inset 0 0 0 1px var(--rule)}
.sf-root .dock>div{flex:1;min-width:0}
.sf-root .dock .ty-note{margin-top:1px;color:var(--ink-3)}
.sf-root .dock .btn{min-height:42px}
.sf-root .dock .btn.pri{padding:9px 20px}
.sf-root .twin[data-on=putpending]>[data-tw=putpending]{visibility:visible}
@media (hover:hover){
  .sf-root .gut:hover{background:var(--raise)}
  .sf-root .gut:hover .ic{opacity:1}
  .sf-root .gut:hover .ty-label{visibility:hidden}
}
@media (max-width:760px){
  .sf-root .paper>header{padding:18px 16px 4px}
  .sf-root .paper>header .acts{flex:1 1 100%}
  .sf-root .paper>header .btn{flex:1}
  .sf-root .ms{gap:14px;padding:10px 14px 24px 4px}
  .sf-root .mp{grid-template-columns:36px minmax(0,1fr);gap:0 6px}
  .sf-root .mp .prose{font-size:var(--prose-size);line-height:var(--ty-reading-body-height)}
  .sf-root .mp>.acts{grid-column:2;margin-top:4px}
  .sf-root .mp>.acts .btn{min-height:40px}
  .sf-root .gut{height:32px;position:relative}
  .sf-root .gut::after{content:"";position:absolute;inset:-4px 0}
  .sf-root .dock{flex-wrap:wrap;gap:8px;padding:10px;border-radius:20px}
  .sf-root .dock>div{flex:1 1 100%;padding:0 4px}
  .sf-root .dock .btn{flex:1;padding:8px 10px}
}
`;

function ensurePaperStyles() {
  if (typeof document === 'undefined') return;
  if (document.adoptedStyleSheets) {
    if (document.adoptedStyleSheets.some(s => s._spSheet)) return;
    try {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(PAPER_CSS);
      sheet._spSheet = true;
      document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
      return;
    } catch { /* fallback to style tag below */ }
  }
  if (!document.querySelector('style[data-sp-style]')) {
    const style = document.createElement('style');
    style.setAttribute('data-sp-style', '');
    style.textContent = PAPER_CSS;
    document.head.append(style);
  }
}

function el(tag, cls = '', text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function estimateSeconds(segs) {
  let chars = 0;
  for (const s of segs) {
    chars += String(s?.text || '').replace(/\s+/g, '').length;
  }
  return Math.max(0, Math.round(chars / 5.1));
}

function appendRuns(p, runs, fallbackText) {
  p.replaceChildren();
  if (Array.isArray(runs) && runs.length) {
    for (const part of runs) {
      if (part?.new) {
        const u = document.createElement('u');
        u.textContent = String(part.t ?? '');
        p.append(u);
      } else {
        p.append(document.createTextNode(String(part?.t ?? '')));
      }
    }
    return;
  }
  p.textContent = String(fallbackText ?? '');
}

function getCaretOffsets(container) {
  const sel = window.getSelection();
  if (!sel || sel.rangeCount === 0) return null;
  const range = sel.getRangeAt(0);
  if (!container.contains(range.startContainer) || !container.contains(range.endContainer)) {
    return null;
  }
  const measure = (node, offset) => {
    const r = document.createRange();
    r.selectNodeContents(container);
    r.setEnd(node, offset);
    return r.toString().length;
  };
  return {
    start: measure(range.startContainer, range.startOffset),
    end: measure(range.endContainer, range.endOffset),
  };
}

function setCaretOffset(container, offset) {
  const target = Math.max(0, offset);
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
  let remaining = target;
  let lastText = null;
  while (walker.nextNode()) {
    const node = walker.currentNode;
    lastText = node;
    const len = node.nodeValue.length;
    if (remaining <= len) {
      const range = document.createRange();
      range.setStart(node, remaining);
      range.collapse(true);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      return;
    }
    remaining -= len;
  }
  const range = document.createRange();
  if (lastText) {
    range.setStart(lastText, lastText.nodeValue.length);
  } else {
    range.selectNodeContents(container);
  }
  range.collapse(true);
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
}

function inventedSentence(list) {
  const clean = (Array.isArray(list) ? list : []).map(x => String(x || '').trim()).filter(Boolean);
  if (!clean.length) return '';
  return `「${clean.join('」「')}」是 AI 编的例子，用之前换成真事`;
}

function formatAffects(list) {
  const nums = (Array.isArray(list) ? list : []).filter(n => n != null && n !== '');
  return nums.length ? nums.join('、') : '';
}

function normalizeClash(item, fallbackSeg) {
  const c = item || {};
  const rawDesk = c.deskText !== undefined ? c.deskText : (c.desk !== undefined ? c.desk : c.current_text);
  const rawHere = c.hereText !== undefined ? c.hereText : (c.here !== undefined ? c.here : c.incoming_text);
  return {
    id: c.id || fallbackSeg?.id || '',
    no: c.no ?? fallbackSeg?.no ?? '',
    deskText: rawDesk === undefined ? null : (rawDesk === null ? null : String(rawDesk)),
    hereText: rawHere === undefined ? null : (rawHere === null ? null : String(rawHere)),
    deskAt: c.deskAt || '',
    hereAt: c.hereAt || '',
    deskRuns: c.deskRuns,
    hereRuns: c.hereRuns,
    reason: c.reason ?? null,
  };
}

export async function mount(ctx) {
  ensurePaperStyles();
  const draftBag = ctx.draft && typeof ctx.draft === 'object' ? ctx.draft : (ctx.draft = {});

  let sheet = null;
  let disposed = false;
  let hasLoadedOnce = false;
  let emptyStarted = false;
  let putBusy = false;
  let suppressingFocusSave = false;
  let pickDialogOpen = false;
  const activeUseIds = new Set();
  const composingNodes = new WeakSet();
  const shownOldIds = new Set();
  const pendingPickQueue = [];

  let frame = null;

  // Build paper section
  const paper = el('section', 'box paper');
  paper.dataset.designId = 'script-paper';
  paper.dataset.designComponent = 'writer';
  paper.dataset.designComponentTier = 'new';
  paper.dataset.designComponentType = '数据录入/表单';

  const paperHead = el('header');
  const headLeft = document.createElement('div');
  const paperTitle = el('h2', 'ty-secondary-page-title', '口播稿');
  const paperMeta = el('small', 'pp ty-note', '');
  headLeft.append(paperTitle, paperMeta);

  const reviewActs = el('div', 'acts');
  reviewActs.setAttribute('data-review', '');
  reviewActs.hidden = true;
  const rejectAllBtn = el('button', 'btn ty-body bare', '都不要');
  rejectAllBtn.type = 'button';
  rejectAllBtn.setAttribute('data-reject', '');
  const adoptAllBtn = el('button', 'btn ty-row-title pri', '');
  adoptAllBtn.type = 'button';
  adoptAllBtn.setAttribute('data-adopt', '');
  reviewActs.append(rejectAllBtn, adoptAllBtn);
  paperHead.append(headLeft, reviewActs);

  const segList = el('ol', 'ms');
  paper.append(paperHead, segList);

  // Build bottom dock
  const dockBar = el('div', 'dock');
  dockBar.dataset.designId = 'script-bar';
  dockBar.dataset.designComponent = 'actionbar';
  dockBar.dataset.designComponentTier = 'variant';
  dockBar.dataset.designComponentBase = 'summary';
  dockBar.dataset.designComponentType = '其他/固钉';
  const dockText = document.createElement('div');
  const dockHeadline = el('b', 'ty-row-title', '');
  const dockSub = el('small', 'pp ty-note', '');
  dockText.append(dockHeadline, dockSub);
  const directBtn = el('button', 'btn ty-body', '不拍了，直接出片');
  directBtn.type = 'button';
  directBtn.setAttribute('data-go', 'direct');
  const boardBtn = el('button', 'btn ty-body', '去看分镜');
  boardBtn.type = 'button';
  boardBtn.setAttribute('data-go', 'board');
  dockBar.append(dockText, directBtn, boardBtn);

  function getActiveSegId() {
    const active = typeof document !== 'undefined' ? document.activeElement : null;
    if (!active || !segList.contains(active)) return null;
    const li = active.closest('li.mp');
    return li?.dataset?.segId || null;
  }

  function isTypingInSegment() {
    const active = typeof document !== 'undefined' ? document.activeElement : null;
    return Boolean(active && segList.contains(active) && active.hasAttribute('data-seg-text'));
  }

  function canEditScript() {
    if (!sheet?.canEdit) return true;
    return sheet.canEdit.script !== false;
  }

  function isLocalOnly() {
    return sheet?.link?.state === 'local_only';
  }

  function pendingProposals() {
    return sync.segments.filter(s => Boolean(s.proposal));
  }

  function persistDraft() {
    const serialized = sync.serializeDraft();
    if (!serialized) {
      if (draftBag.script && draftBag.script.projectId === ctx.projectId) {
        delete draftBag.script;
      }
      return;
    }
    draftBag.script = serialized;
  }

  function updateHeaderTabsVersion(version) {
    if (!frame || version == null) return;
    const tabNote = ctx.root.querySelector('[data-design-id="script-tabs"] [role="group"] button:first-child .ty-note');
    if (tabNote) tabNote.textContent = `第 ${version} 版`;
    const curStepNote = ctx.root.querySelector('.steps li.cur .tx .ty-note');
    if (curStepNote) curStepNote.textContent = `口播稿第 ${version} 版`;
  }

  function updatePaperMeta() {
    const count = sync.segments.length;
    const dirty = sync.hasUnsavedChanges();
    const rawSeconds = dirty ? estimateSeconds(sync.segments) : sheet?.script?.seconds;
    const sec = rawSeconds != null && Number.isFinite(Number(rawSeconds))
      ? Math.round(Number(rawSeconds))
      : estimateSeconds(sync.segments);
    paperMeta.textContent = `第 ${sync.version} 版，${count} 段，约 ${sec} 秒`;

    const pending = pendingProposals();
    if (pending.length > 0 && canEditScript()) {
      reviewActs.hidden = false;
      adoptAllBtn.textContent = `${pending.length} 处都用`;
      const busy = pending.some(s => activeUseIds.has(s.id));
      adoptAllBtn.disabled = busy;
      rejectAllBtn.disabled = busy;
    } else {
      reviewActs.hidden = true;
    }
  }

  function updateDock() {
    if (sync.segments.length === 0 && !emptyStarted) {
      dockBar.hidden = true;
      return;
    }
    dockBar.hidden = false;
    const pending = pendingProposals();
    const affectsText = formatAffects(sheet?.script?.affects);
    if (sync.unsaved && !sync.retrying && sync.lastError && !sync.lastError.retryable) {
      dockHeadline.textContent = sync.lastError.message || errorMessageFor(sync.lastError);
      dockSub.textContent = '刚打的字先留在原地';
      return;
    }
    if (sync.unsaved || sync.retrying) {
      dockHeadline.textContent = sync.retrying ? '还没存上，正在重试' : '还没存上';
      dockSub.textContent = '刚打的字先留在原地';
      return;
    }
    if (pending.length > 0) {
      dockHeadline.textContent = `有 ${pending.length} 处改法等你定`;
      dockSub.textContent = affectsText ? `用了以后，分镜第 ${affectsText} 镜也要跟着换` : '';
      return;
    }
    dockHeadline.textContent = sync.inFlight ? '正在保存…' : `第 ${sync.version} 版已保存`;
    if (sync.hasLockedDirty() && !sync.hasUnsavedChanges()) {
      dockSub.textContent = '有段锁住了，解开才能存';
    } else if (affectsText) {
      dockSub.textContent = `分镜第 ${affectsText} 镜还是按旧稿配的`;
    } else {
      dockSub.textContent = '分镜也换好了';
    }
  }

  const sync = createScriptSync({
    run: (op, args, opts) => deskRun(op, args, opts),
    projectId: ctx.projectId,
    getActiveId: getActiveSegId,
    onStateChange: () => {
      if (disposed) return;
      persistDraft();
      updateLockTips();
      updatePaperMeta();
      updateDock();
    },
    onHint: (message) => {
      if (disposed) return;
      frame?.say(message);
    },
    onVersion: (v) => {
      if (disposed) return;
      if (sheet) {
        sheet.version = v;
        if (sheet.tabs?.script) sheet.tabs.script.version = v;
      }
      updateHeaderTabsVersion(v);
    },
    onClashes: (fresh) => {
      if (disposed) return;
      enqueuePickItems(fresh.map(c => ({kind: 'clash', item: c})));
    },
    onMerge: (diff) => {
      if (disposed || !hasLoadedOnce) return;
      applyDiffToDom(diff);
    },
  });

  function leaveTo(target) {
    persistDraft();
    if (sync.inFlight || sync.hasUnsavedChanges()) {
      void sync.flush();
    }
    ctx.go?.(target);
  }

  directBtn.addEventListener('click', () => leaveTo('direct'));
  boardBtn.addEventListener('click', () => leaveTo('board'));

  async function ensureSavedBeforeWrite() {
    const res = await sync.flush();
    if (!res.ok) {
      frame?.say('刚打的字还没存上，稍等再点');
      return false;
    }
    return true;
  }

  ctx.beforeWrite = ensureSavedBeforeWrite;

  function syncTwinExtras(data) {
    const twin = ctx.root.querySelector('.twin');
    if (!twin) return;
    let putRow = twin.querySelector('[data-tw="putpending"]');
    const link = data?.link || {};
    const customSay = typeof link.say === 'string' && link.say.trim() ? link.say.trim() : '';

    if (link.putPending === true) {
      if (!putRow) {
        putRow = el('p', 'twr');
        putRow.dataset.tw = 'putpending';
        const dot = el('i', 'twd warn');
        dot.setAttribute('aria-hidden', 'true');
        const msg = el('small', 'ty-note', '');
        msg.setAttribute('data-put-msg', '');
        const btn = el('button', 'btn ty-note sm', '接着放');
        btn.type = 'button';
        btn.setAttribute('data-put-resume', '');
        btn.addEventListener('click', handleResumePut);
        putRow.append(dot, msg, btn);
        twin.append(putRow);
      }
      const msgEl = putRow.querySelector('[data-put-msg]');
      msgEl.textContent = customSay
        ? `正在放到策划台，还没放完。${customSay}`
        : '正在放到策划台，还没放完';
      const resumeBtn = putRow.querySelector('[data-put-resume]');
      if (resumeBtn) resumeBtn.disabled = putBusy;
      twin.dataset.on = 'putpending';
      return;
    }

    if (putRow) putRow.remove();
    if (customSay) {
      const activeKey = twin.dataset.on;
      const activeRow = twin.querySelector(`[data-tw="${activeKey}"]`);
      const noteEl = activeRow?.querySelector('small.ty-note:not(.twn)');
      if (noteEl) noteEl.textContent = customSay;
    }
  }

  async function handleResumePut() {
    if (disposed || putBusy) return;
    if (!(await ensureSavedBeforeWrite())) return;
    putBusy = true;
    const btn = ctx.root.querySelector('[data-put-resume]');
    if (btn) btn.disabled = true;
    try {
      await ctx.run('script.put', {
        projectId: ctx.projectId,
        baseVersion: sync.version,
      });
      frame?.say('已经接着放到策划台');
      await frame?.refresh({silent: true});
    } catch (error) {
      frame?.say(errorMessageFor(error));
    } finally {
      putBusy = false;
      const b = ctx.root.querySelector('[data-put-resume]');
      if (b) b.disabled = false;
    }
  }

  function openSinglePick(entry, trigger) {
    const openFn = frame?.openPick || openPick;
    pickDialogOpen = true;

    const finishClose = () => {
      pickDialogOpen = false;
      updateClashBadges();
      setTimeout(() => maybeOpenNextPick(), 30);
    };

    if (entry.kind === 'moved') {
      const m = entry.item;
      const seg = sync.segments.find(s => s.id === m.id);
      const clash = {
        id: m.id,
        no: seg?.no ?? '',
        deskText: m.text === undefined ? null : m.text,
        hereText: m.currentText === undefined ? null : m.currentText,
      };
      openFn(clash, {
        trigger,
        labels: {left: 'AI 改的', right: '现在这一句'},
        onPick: async (keep) => {
          const draftChange = sync.applyMovedPick(m, keep);
          if (draftChange) {
            if (draftChange.text === null) {
              const res = await ctx.run('script.draft', {
                projectId: ctx.projectId,
                baseVersion: sync.version,
                changes: [{id: draftChange.id, drop: true, was: draftChange.was}],
              });
              const data = res?.data ?? res;
              if (Number(data?.version ?? 0) > 0) sync.setVersion(Number(data.version));
            } else {
              const res = await ctx.run('script.draft', {
                projectId: ctx.projectId,
                baseVersion: sync.version,
                changes: [draftChange],
              });
              const data = res?.data ?? res;
              if (Number(data?.version ?? 0) > 0) sync.setVersion(Number(data.version));
            }
          }
          await ctx.run('script.use', {
            projectId: ctx.projectId,
            askId: entry.askId || seg?.proposal?.askId || sheet?.ai?.askId || '',
            baseVersion: sync.version,
            items: [{id: m.id, use: false}],
          });
          await frame?.refresh({silent: true});
          frame?.say(keep === 'both' ? '两句都留下来了' : '按你挑的留下了');
        },
        onClose: finishClose,
      });
      return;
    }

    const match = sync.segments.find(s => s.id === entry.item?.id);
    const clash = normalizeClash(entry.item, match);
    const shownHereText = clash.hereText;

    if (isLocalOnly() || entry.localOnly) {
      openFn(clash, {
        trigger,
        labels: {left: '在别处改的', right: '在这里改的'},
        onPick: async (keep, item) => {
          const res = sync.resolveLocalClash(item.id, keep);
          renderAllSegments();
          persistDraft();
          if (res?.needsSave) {
            const saveRes = await sync.flush();
            if (!saveRes.ok) {
              return;
            }
          }
          frame?.say(keep === 'both' ? '两句都留下来了' : '按你挑的留下了');
        },
        onClose: finishClose,
      });
      return;
    }

    openFn(clash, {
      trigger,
      onPick: async (keep, item) => {
        if (!(await ensureSavedBeforeWrite())) {
          throw new Error('刚打的字还没存上，稍等再点');
        }
        let res;
        try {
          res = await ctx.run('script.settle', {
            projectId: ctx.projectId,
            baseVersion: sync.version,
            id: item.id,
            keep,
          });
        } catch (err) {
          if (err?.code === 'clash_not_found') {
            await frame?.refresh({silent: true});
            throw new Error('这一段刚才已经挑过了');
          }
          throw new Error(errorMessageFor(err));
        }
        const settledData = res?.data ?? res;
        if (sheet && settledData?.link) sheet.link = settledData.link;
        const applied = sync.applySettled(settledData, {
          id: item.id,
          keep,
          shownHereText,
          deskText: clash.deskText,
        });
        renderAllSegments();
        persistDraft();
        if (applied.needsSave) {
          void sync.flush();
        }
        frame?.say(keep === 'both' ? '两句都留下来了' : '按你挑的留下了');
      },
      onClose: finishClose,
    });
  }

  function maybeOpenNextPick() {
    if (disposed || pickDialogOpen || !pendingPickQueue.length) return;
    if (isTypingInSegment()) return;
    const next = pendingPickQueue.shift();
    openSinglePick(next);
  }

  function enqueuePickItems(items) {
    for (const entry of items) {
      const id = entry?.item?.id;
      if (!id) continue;
      if (pendingPickQueue.some(q => q.kind === entry.kind && q.item?.id === id)) continue;
      pendingPickQueue.push(entry);
    }
    maybeOpenNextPick();
  }

  function updateLockTips() {
    const segById = new Map(sync.segments.map(s => [s.id, s]));
    segList.querySelectorAll('li.mp').forEach(li => {
      const id = li.dataset.segId;
      const seg = segById.get(id);
      const bodyWrap = li.querySelector('.mp-body');
      let tip = li.querySelector('.lock-tip');
      const lockedDirty = Boolean(seg && seg.locked && (seg.was === null ? seg.text.trim() !== '' : seg.text !== seg.was));
      if (!lockedDirty) {
        if (tip) tip.remove();
        return;
      }
      if (!tip && bodyWrap) {
        tip = el('p', 'ty-note lock-tip', '这一段锁住了，解开才能存');
        bodyWrap.append(tip);
      }
    });
  }

  function updateClashBadges() {
    const clashedMap = new Map(sync.clashes.map(c => [c.id, c]));
    segList.querySelectorAll('li.mp').forEach(li => {
      const id = li.dataset.segId;
      const clash = clashedMap.get(id);
      const bodyWrap = li.querySelector('.mp-body');
      let tip = li.querySelector('.clash-tip');
      if (!clash) {
        if (tip) tip.remove();
        return;
      }
      if (!tip && bodyWrap) {
        tip = el('button', 'btn ty-note bare sm clash-tip', '两边都改过，点这里挑一句');
        tip.type = 'button';
        tip.setAttribute('data-clash-open', id);
        tip.addEventListener('click', () => {
          const cur = sync.clashes.find(c => c.id === id);
          if (cur) openSinglePick({kind: 'clash', item: cur, localOnly: isLocalOnly()}, tip);
        });
        bodyWrap.append(tip);
      }
    });
  }

  function renumberDom() {
    const items = segList.querySelectorAll('li.mp');
    items.forEach((li, idx) => {
      const seg = sync.segments[idx];
      if (!seg) return;
      seg.no = idx + 1;
      li.dataset.segIndex = String(idx);
      li.dataset.segId = seg.id;
      const gut = li.querySelector('[data-lock]');
      if (gut) {
        const lbl = gut.querySelector('.ty-label');
        if (lbl) lbl.textContent = String(seg.no);
        gut.setAttribute('aria-pressed', String(seg.locked));
        gut.setAttribute('aria-label', `${seg.locked ? '解开' : '锁定'}第 ${seg.no} 段`);
      }
    });
  }

  function focusSegment(index, offset = 0) {
    const li = segList.children[index];
    const p = li?.querySelector('[data-seg-text]');
    if (!p) return;
    suppressingFocusSave = true;
    try {
      p.focus();
      setCaretOffset(p, offset);
    } finally {
      suppressingFocusSave = false;
    }
  }

  function buildGutter(seg, idx) {
    const gut = el('button', 'gut');
    gut.type = 'button';
    gut.setAttribute('data-lock', '');
    gut.setAttribute('aria-pressed', String(seg.locked));
    gut.setAttribute('aria-label', `${seg.locked ? '解开' : '锁定'}第 ${seg.no ?? idx + 1} 段`);
    gut.disabled = !canEditScript();
    gut.append(el('span', 'ty-label', String(seg.no ?? idx + 1)));
    const iconWrap = document.createElement('span');
    iconWrap.innerHTML = LOCK_SVG;
    if (iconWrap.firstElementChild) gut.append(iconWrap.firstElementChild);
    gut.addEventListener('click', () => handleToggleLock(seg));
    return gut;
  }

  function buildProposalRow(seg, idx) {
    const li = el('li', 'mp new');
    li.dataset.segId = seg.id;
    li.dataset.segIndex = String(idx);
    li.append(buildGutter(seg, idx));

    const mid = el('div', 'mp-body');
    const newP = el('p', 'ty-reading-body prose');
    newP.setAttribute('data-newline', '');
    appendRuns(newP, seg.proposal.runs, seg.proposal.text);

    const oldP = el('p', 'ty-reading-body prose was2', seg.text);
    oldP.setAttribute('data-oldline', '');
    oldP.hidden = !shownOldIds.has(seg.id);

    const mpn = el('div', 'mpn');
    const oldBtn = el('button', 'btn ty-note bare sm', oldP.hidden ? '看原来的' : '收起原来的');
    oldBtn.type = 'button';
    oldBtn.setAttribute('data-oldshow', '');
    oldBtn.addEventListener('click', () => {
      const nextHidden = !oldP.hidden;
      oldP.hidden = nextHidden;
      oldBtn.textContent = nextHidden ? '看原来的' : '收起原来的';
      if (nextHidden) shownOldIds.delete(seg.id);
      else shownOldIds.add(seg.id);
    });
    mpn.append(oldBtn);

    const inventedText = inventedSentence(seg.proposal.invented);
    if (inventedText) {
      mpn.append(el('small', 'ty-note mind', inventedText));
    }
    mid.append(newP, oldP, mpn);

    const acts = el('div', 'acts');
    const useBtn = el('button', 'btn ty-note sm', '用这句');
    useBtn.type = 'button';
    useBtn.setAttribute('data-use', '1');
    const skipBtn = el('button', 'btn ty-note sm bare', '不要');
    skipBtn.type = 'button';
    skipBtn.setAttribute('data-use', '0');
    const disabled = !canEditScript() || activeUseIds.has(seg.id);
    useBtn.disabled = disabled;
    skipBtn.disabled = disabled;
    useBtn.addEventListener('click', () => handleUse([seg], true));
    skipBtn.addEventListener('click', () => handleUse([seg], false));
    acts.append(useBtn, skipBtn);

    li.append(mid, acts);
    return li;
  }

  function splitSegmentAtCaret(seg, p) {
    const curIdx = sync.segments.indexOf(seg);
    if (curIdx < 0) return;
    const offsets = getCaretOffsets(p) || {start: p.textContent.length, end: p.textContent.length};
    const full = p.textContent || '';
    const before = full.slice(0, offsets.start);
    const after = full.slice(offsets.end);
    sync.setSegmentText(seg.id, before);
    p.textContent = before;

    const created = sync.insertSegmentAfter(curIdx, {text: after});
    const newRow = buildEditableRow(created, curIdx + 1);
    const curLi = segList.children[curIdx];
    curLi.after(newRow);
    renumberDom();
    focusSegment(curIdx + 1, 0);
  }

  function mergeWithPrevSegment(seg, p) {
    const curIdx = sync.segments.indexOf(seg);
    if (curIdx <= 0) return;
    const offsets = getCaretOffsets(p);
    if (!offsets || offsets.start !== 0 || offsets.end !== 0) return;
    const prevSeg = sync.segments[curIdx - 1];
    if (prevSeg.locked) {
      frame?.say('先点小锁解开');
      return;
    }
    if (prevSeg.proposal) {
      frame?.say('上一段还有改法没定，先定好再并');
      return;
    }
    sync.setSegmentText(seg.id, p.textContent || '');
    const res = sync.mergeWithPrev(curIdx);
    if (!res) return;

    const prevLi = segList.children[curIdx - 1];
    const prevP = prevLi?.querySelector('[data-seg-text]');
    if (prevP) prevP.textContent = res.prev.text;
    const curLi = segList.children[curIdx];
    suppressingFocusSave = true;
    try {
      focusSegment(curIdx - 1, res.joinOffset);
      curLi?.remove();
    } finally {
      suppressingFocusSave = false;
    }
    renumberDom();
  }

  function buildEditableRow(seg, idx) {
    const li = el('li', 'mp');
    li.dataset.segId = seg.id;
    li.dataset.segIndex = String(idx);
    li.append(buildGutter(seg, idx));

    const bodyWrap = el('div', 'mp-body');
    const p = el('p', 'ty-reading-body prose', seg.text);
    p.setAttribute('data-seg-text', '');
    p.setAttribute('data-placeholder', '在这里写，回车拆成两段');
    const editable = canEditScript() && !seg.locked;
    p.setAttribute('contenteditable', editable ? 'plaintext-only' : 'false');
    p.setAttribute('spellcheck', 'false');
    if (!editable) p.setAttribute('aria-readonly', 'true');

    p.addEventListener('click', () => {
      if (seg.locked) {
        frame?.say('先点小锁解开');
        return;
      }
      const clash = sync.clashes.find(c => c.id === seg.id);
      if (clash && !isTypingInSegment()) {
        openSinglePick({kind: 'clash', item: clash, localOnly: isLocalOnly()}, p);
      }
    });

    p.addEventListener('compositionstart', () => {
      composingNodes.add(p);
    });
    p.addEventListener('compositionend', () => {
      composingNodes.delete(p);
      const next = p.textContent || '';
      if (next !== seg.text) {
        sync.setSegmentText(seg.id, next);
      }
    });

    p.addEventListener('beforeinput', event => {
      if (seg.locked || !canEditScript()) {
        if (event.inputType?.startsWith('insert') || event.inputType?.startsWith('delete')) {
          event.preventDefault();
          if (seg.locked) frame?.say('先点小锁解开');
        }
        return;
      }
      if (event.isComposing || composingNodes.has(p)) return;
      if (event.inputType === 'insertParagraph' || event.inputType === 'insertLineBreak') {
        event.preventDefault();
        splitSegmentAtCaret(seg, p);
      }
    });

    p.addEventListener('input', () => {
      if (seg.locked || !canEditScript()) {
        p.textContent = seg.text;
        return;
      }
      if (composingNodes.has(p)) return;
      sync.setSegmentText(seg.id, p.textContent || '');
    });

    p.addEventListener('keydown', event => {
      if (seg.locked || !canEditScript()) {
        if (event.key.length === 1 || event.key === 'Enter' || event.key === 'Backspace' || event.key === 'Delete') {
          event.preventDefault();
          if (seg.locked) frame?.say('先点小锁解开');
        }
        return;
      }
      if (event.isComposing || composingNodes.has(p) || event.keyCode === 229) return;

      if (event.key === 'Enter') {
        event.preventDefault();
        splitSegmentAtCaret(seg, p);
        return;
      }

      if (event.key === 'Backspace') {
        const curIdx = sync.segments.indexOf(seg);
        if (curIdx <= 0) return;
        const offsets = getCaretOffsets(p);
        if (!offsets || offsets.start !== 0 || offsets.end !== 0) return;
        event.preventDefault();
        mergeWithPrevSegment(seg, p);
      }
    });

    p.addEventListener('paste', event => {
      if (seg.locked || !canEditScript()) {
        event.preventDefault();
        if (seg.locked) frame?.say('先点小锁解开');
        return;
      }
      const raw = event.clipboardData?.getData('text/plain');
      if (typeof raw !== 'string') return;
      const normalized = raw.replace(/\r\n?/g, '\n');
      if (!normalized.includes('\n')) return;
      event.preventDefault();
      const lines = normalized.split('\n');
      while (lines.length > 1 && lines[lines.length - 1] === '') lines.pop();
      if (lines.length <= 1) {
        const text = lines[0] || '';
        const offsets = getCaretOffsets(p) || {start: p.textContent.length, end: p.textContent.length};
        const full = p.textContent || '';
        const merged = full.slice(0, offsets.start) + text + full.slice(offsets.end);
        p.textContent = merged;
        setCaretOffset(p, offsets.start + text.length);
        sync.setSegmentText(seg.id, merged);
        return;
      }
      const curIdx = sync.segments.indexOf(seg);
      if (curIdx < 0) return;
      const offsets = getCaretOffsets(p) || {start: p.textContent.length, end: p.textContent.length};
      const full = p.textContent || '';
      const prefix = full.slice(0, offsets.start);
      const suffix = full.slice(offsets.end);
      const headText = `${prefix}${lines[0]}`;
      p.textContent = headText;
      sync.setSegmentText(seg.id, headText);

      let anchor = segList.children[curIdx];
      let lastInsertedIndex = curIdx;
      for (let i = 1; i < lines.length; i += 1) {
        const isLast = i === lines.length - 1;
        const text = isLast ? `${lines[i]}${suffix}` : lines[i];
        const created = sync.insertSegmentAfter(curIdx + i - 1, {text});
        const row = buildEditableRow(created, curIdx + i);
        anchor.after(row);
        anchor = row;
        lastInsertedIndex = curIdx + i;
      }
      renumberDom();
      focusSegment(lastInsertedIndex, lines[lines.length - 1].length);
    });

    p.addEventListener('focusout', () => {
      if (suppressingFocusSave || disposed) return;
      // Apply deferred remote text if user left without typing.
      const deferredSeg = sync.applyDeferred(seg.id);
      if (deferredSeg && p.textContent !== deferredSeg.text) {
        p.textContent = deferredSeg.text;
      }
      // Collapse empty segment on blur unless it is the last remaining segment.
      // Defer DOM removal to a microtask so Chromium never throws during blur inside remove()/replaceChildren().
      if (!seg.locked && seg.text.trim() === '' && sync.segments.length > 1) {
        queueMicrotask(() => {
          if (disposed || !li.isConnected) return;
          if (!seg.locked && seg.text.trim() === '' && sync.segments.length > 1 && sync.segments.includes(seg)) {
            sync.removeSegment(seg.id);
            li.remove();
            renumberDom();
            if (sync.hasUnsavedChanges()) void sync.flush();
          }
        });
      } else if (sync.hasUnsavedChanges()) {
        void sync.flush();
      }
      setTimeout(() => maybeOpenNextPick(), 30);
    });

    bodyWrap.append(p);
    li.append(bodyWrap);
    return li;
  }

  function renderAllSegments() {
    segList.replaceChildren();
    sync.segments.forEach((seg, idx) => {
      segList.append(seg.proposal ? buildProposalRow(seg, idx) : buildEditableRow(seg, idx));
    });
    updateLockTips();
    updateClashBadges();
    updatePaperMeta();
    updateDock();
  }

  function applyDiffToDom(diff) {
    if (!diff || diff.skipped) return;
    const rowById = new Map();
    segList.querySelectorAll('li.mp').forEach(li => {
      if (li.dataset.segId) rowById.set(li.dataset.segId, li);
    });

    // Update data-seg-id for renamed and rekeyed rows without recreating active nodes.
    const remapRow = (oldId, newId) => {
      const li = rowById.get(oldId);
      if (!li || oldId === newId) return;
      rowById.delete(oldId);
      li.dataset.segId = newId;
      rowById.set(newId, li);
    };
    if (diff.renamed) {
      for (const [oldId, newId] of Object.entries(diff.renamed)) {
        remapRow(oldId, newId);
      }
    }
    if (Array.isArray(diff.rekeyed)) {
      for (const {oldId, newId} of diff.rekeyed) {
        remapRow(oldId, newId);
      }
    }

    // Remove deleted rows.
    for (const id of (diff.removed || [])) {
      const li = rowById.get(id);
      if (li) {
        li.remove();
        rowById.delete(id);
      }
    }

    const activeEl = typeof document !== 'undefined' ? document.activeElement : null;

    // Update changed rows in place; keep the focused paragraph node intact.
    for (const id of (diff.updated || [])) {
      const li = rowById.get(id);
      if (!li) continue;
      const idx = sync.segments.findIndex(s => s.id === id);
      if (idx < 0) continue;
      const seg = sync.segments[idx];
      const isFocusedRow = Boolean(activeEl && li.contains(activeEl));
      const isProposalDom = li.classList.contains('new');
      const wantsProposal = Boolean(seg.proposal);

      if (!isFocusedRow && isProposalDom !== wantsProposal) {
        const nextRow = wantsProposal ? buildProposalRow(seg, idx) : buildEditableRow(seg, idx);
        li.replaceWith(nextRow);
        rowById.set(id, nextRow);
        continue;
      }
      if (!isFocusedRow && isProposalDom && wantsProposal) {
        const nextRow = buildProposalRow(seg, idx);
        li.replaceWith(nextRow);
        rowById.set(id, nextRow);
        continue;
      }

      const gut = li.querySelector('[data-lock]');
      if (gut) {
        gut.setAttribute('aria-pressed', String(seg.locked));
        gut.setAttribute('aria-label', `${seg.locked ? '解开' : '锁定'}第 ${seg.no} 段`);
        gut.disabled = !canEditScript();
      }
      const p = li.querySelector('[data-seg-text]');
      if (p) {
        const editable = canEditScript() && !seg.locked;
        p.setAttribute('contenteditable', editable ? 'plaintext-only' : 'false');
        if (editable) p.removeAttribute('aria-readonly');
        else p.setAttribute('aria-readonly', 'true');
        if (p !== activeEl && p.textContent !== seg.text) {
          p.textContent = seg.text;
        }
      }
    }

    // Insert newly added rows and reorder without moving the focused node.
    const needsReorder = Boolean(diff.orderChanged || (diff.added && diff.added.length));
    if (needsReorder) {
      const activeIdx = activeEl && segList.contains(activeEl)
        ? sync.segments.findIndex(s => rowById.get(s.id)?.contains(activeEl))
        : -1;
      const activeLi = activeIdx >= 0 ? rowById.get(sync.segments[activeIdx].id) : null;

      if (activeLi) {
        // Place segments before activeLi in front of it without detaching activeLi.
        for (let i = 0; i < activeIdx; i += 1) {
          const seg = sync.segments[i];
          let li = rowById.get(seg.id);
          if (!li) {
            li = seg.proposal ? buildProposalRow(seg, i) : buildEditableRow(seg, i);
            rowById.set(seg.id, li);
          }
          if (li !== activeLi.previousElementSibling || i < activeIdx - 1) {
            segList.insertBefore(li, activeLi);
          }
        }
        // Place segments after activeLi after it in order without detaching activeLi.
        let cursor = activeLi;
        for (let i = activeIdx + 1; i < sync.segments.length; i += 1) {
          const seg = sync.segments[i];
          let li = rowById.get(seg.id);
          if (!li) {
            li = seg.proposal ? buildProposalRow(seg, i) : buildEditableRow(seg, i);
            rowById.set(seg.id, li);
          }
          if (cursor.nextElementSibling !== li) {
            cursor.after(li);
          }
          cursor = li;
        }
      } else {
        sync.segments.forEach((seg, idx) => {
          let li = rowById.get(seg.id);
          if (!li) {
            li = seg.proposal ? buildProposalRow(seg, idx) : buildEditableRow(seg, idx);
            rowById.set(seg.id, li);
          }
          const curAtIdx = segList.children[idx];
          if (curAtIdx !== li) {
            segList.insertBefore(li, curAtIdx || null);
          }
        });
      }
    }

    renumberDom();
    updateLockTips();
    updateClashBadges();
    updatePaperMeta();
    updateDock();
  }

  async function handleToggleLock(seg) {
    if (disposed || !canEditScript()) return;
    if (!(await ensureSavedBeforeWrite())) return;
    const nextLocked = !seg.locked;
    try {
      const res = await ctx.run('script.lock', {
        projectId: ctx.projectId,
        baseVersion: sync.version,
        segmentId: seg.id,
        locked: nextLocked,
      });
      const data = res?.data ?? res;
      if (data?.renamed) sync.applyRenamed(data.renamed);
      if (Number(data?.version ?? 0) > 0) sync.setVersion(Number(data.version));
      sync.setSegmentLocked(seg.id, nextLocked);
      if (Array.isArray(data?.segments)) {
        sync.mergeServer(data.segments, {
          version: data?.version,
          renamed: data?.renamed,
          allowDuringSave: true,
        });
      } else {
        const idx = sync.segments.indexOf(seg);
        if (idx >= 0) {
          const li = segList.children[idx];
          const gut = li?.querySelector('[data-lock]');
          if (gut) {
            gut.setAttribute('aria-pressed', String(nextLocked));
            gut.setAttribute('aria-label', `${nextLocked ? '解开' : '锁定'}第 ${seg.no} 段`);
          }
          const p = li?.querySelector('[data-seg-text]');
          if (p) {
            p.setAttribute('contenteditable', nextLocked ? 'false' : 'plaintext-only');
            if (nextLocked) p.setAttribute('aria-readonly', 'true');
            else p.removeAttribute('aria-readonly');
          }
        }
      }
      updateLockTips();
      updatePaperMeta();
      updateDock();
      if (!nextLocked && sync.hasUnsavedChanges()) {
        void sync.flush();
      }
    } catch (error) {
      frame?.say(errorMessageFor(error));
    }
  }

  async function handleUse(targetSegs, use) {
    if (disposed || !canEditScript()) return;
    const withProposals = targetSegs.filter(s => s.proposal && !activeUseIds.has(s.id));
    if (!withProposals.length) return;
    if (!(await ensureSavedBeforeWrite())) return;

    const movedLocal = withProposals.filter(s => s.proposal?.moved);
    if (use && movedLocal.length) {
      enqueuePickItems(movedLocal.map(s => ({
        kind: 'moved',
        askId: s.proposal.askId || sheet?.ai?.askId || '',
        item: {
          id: s.id,
          baseText: s.proposal.baseText ?? s.text,
          currentText: s.text,
          text: s.proposal.text,
        },
      })));
      return;
    }

    const byAsk = new Map();
    for (const seg of withProposals) {
      const askId = seg.proposal.askId || sheet?.ai?.askId || '';
      if (!byAsk.has(askId)) byAsk.set(askId, []);
      byAsk.get(askId).push(seg);
      activeUseIds.add(seg.id);
    }
    updatePaperMeta();
    for (const seg of withProposals) {
      const li = segList.querySelector(`[data-seg-id="${CSS.escape(seg.id)}"]`);
      li?.querySelectorAll('[data-use]').forEach(b => { b.disabled = true; });
    }

    try {
      for (const [askId, group] of byAsk.entries()) {
        const res = await ctx.run('script.use', {
          projectId: ctx.projectId,
          askId,
          baseVersion: sync.version,
          items: group.map(s => ({id: s.id, use: Boolean(use)})),
        });
        const data = res?.data ?? res;
        const movedList = Array.isArray(data?.moved) ? data.moved : (data?.moved ? [data.moved] : []);
        const clashes = Array.isArray(data?.clashes) ? data.clashes : [];
        const movedIds = new Set(movedList.map(m => m?.id).filter(Boolean));

        if (Number(data?.version ?? 0) > 0) sync.setVersion(Number(data.version));
        if (sheet?.script) {
          if (Array.isArray(data?.affects)) sheet.script.affects = data.affects;
          if (data?.seconds != null) sheet.script.seconds = data.seconds;
        }

        for (const seg of group) {
          if (movedIds.has(seg.id)) continue;
          const idx = sync.segments.indexOf(seg);
          if (idx < 0) continue;
          if (use && seg.proposal) {
            seg.text = seg.proposal.text;
            seg.was = seg.proposal.text;
          }
          seg.proposal = null;
          shownOldIds.delete(seg.id);
          const newRow = buildEditableRow(seg, idx);
          segList.children[idx]?.replaceWith(newRow);
        }
        renumberDom();

        if (movedList.length) {
          enqueuePickItems(movedList.map(m => ({kind: 'moved', askId, item: m})));
        }
        if (clashes.length) {
          enqueuePickItems(clashes.map(c => ({kind: 'clash', item: c, localOnly: isLocalOnly()})));
        }
      }
      // script.use does not return segments; re-read once after use completes.
      await frame?.refresh({silent: true});
      updatePaperMeta();
      updateDock();
    } catch (error) {
      for (const seg of withProposals) {
        const li = segList.querySelector(`[data-seg-id="${CSS.escape(seg.id)}"]`);
        li?.querySelectorAll('[data-use]').forEach(b => { b.disabled = false; });
      }
      frame?.say(errorMessageFor(error));
    } finally {
      for (const seg of withProposals) activeUseIds.delete(seg.id);
      updatePaperMeta();
    }
  }

  rejectAllBtn.addEventListener('click', () => handleUse(pendingProposals(), false));
  adoptAllBtn.addEventListener('click', () => handleUse(pendingProposals(), true));

  function hookEmptyAction() {
    const stateSlot = ctx.root.querySelector('.sf-state');
    if (!stateSlot || stateSlot.hidden) return;
    const btn = stateSlot.querySelector('[data-state-action="continue"]');
    if (!btn || btn.textContent.trim() !== '写第一版') return;
    paper.hidden = true;
    dockBar.hidden = true;
    btn.onclick = () => {
      emptyStarted = true;
      stateSlot.hidden = true;
      stateSlot.replaceChildren();
      paper.hidden = false;
      sync.insertSegmentAfter(-1, {text: ''});
      renderAllSegments();
      focusSegment(0, 0);
    };
  }

  function applySheet(data, metaInfo = {}) {
    const startedAt = metaInfo?.startedAt ?? null;
    if (hasLoadedOnce && sync.shouldSkipRead(startedAt)) return;

    sheet = data;
    syncTwinExtras(data);

    const serverSegs = Array.isArray(data?.script?.segments) ? data.script.segments : [];
    const serverVer = Number(data?.version ?? 1);
    const renamed = data?.renamed ?? data?.script?.renamed ?? null;
    const linkClashes = Array.isArray(data?.link?.clashes) ? data.link.clashes : null;
    const linkState = data?.link?.state || 'local_only';

    if (!hasLoadedOnce) {
      hasLoadedOnce = true;
      const savedDraft = draftBag.script && draftBag.script.projectId === ctx.projectId && draftBag.script.dirty
        ? draftBag.script
        : null;
      if (savedDraft) {
        sync.restoreDraft(savedDraft, {serverVersion: serverVer, linkState});
        sync.mergeServer(serverSegs, {
          version: serverVer,
          renamed,
          linkClashes,
          linkState,
          startedAt,
          autoFlush: false,
        });
        emptyStarted = sync.segments.length > 0;
        const stateSlot = ctx.root.querySelector('.sf-state');
        if (stateSlot) {
          stateSlot.hidden = true;
          stateSlot.replaceChildren();
        }
        paper.hidden = false;
        renderAllSegments();
        if (sync.hasUnsavedChanges()) {
          void sync.flush();
        }
        return;
      }

      sync.loadInitial(serverSegs, {version: serverVer, renamed, linkClashes: linkClashes || [], linkState});
      if (serverSegs.length === 0 && !emptyStarted) {
        paper.hidden = true;
        dockBar.hidden = true;
        hookEmptyAction();
        return;
      }
      paper.hidden = false;
      renderAllSegments();
      return;
    }

    // Incremental merge only: never full-redraw existing sheet on periodic refresh.
    if (serverSegs.length === 0 && sync.segments.length === 0 && !emptyStarted) {
      paper.hidden = true;
      dockBar.hidden = true;
      hookEmptyAction();
      return;
    }
    paper.hidden = false;
    sync.mergeServer(serverSegs, {
      version: serverVer,
      renamed,
      linkClashes,
      linkState,
      startedAt,
    });
  }

  const onVisibilityChange = () => {
    if (document.hidden && !disposed) {
      persistDraft();
      if (sync.inFlight || sync.hasUnsavedChanges()) void sync.flush({keepalive: true});
    }
  };
  const onPageHide = () => {
    if (disposed) return;
    persistDraft();
    if (sync.inFlight || sync.hasUnsavedChanges()) void sync.flush({keepalive: true});
  };
  document.addEventListener('visibilitychange', onVisibilityChange);
  window.addEventListener('pagehide', onPageHide);

  frame = await mountFrame(ctx, {page: 'script', beforeFirstRead: () => sync.waitPrior()});
  frame.body.replaceChildren(paper);
  frame.dock.replaceChildren(dockBar);

  const unsubscribe = frame.onSheet(applySheet);

  const onDispose = () => {
    if (disposed) return;
    disposed = true;
    document.removeEventListener('visibilitychange', onVisibilityChange);
    window.removeEventListener('pagehide', onPageHide);
    sync.dispose();
    persistDraft();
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

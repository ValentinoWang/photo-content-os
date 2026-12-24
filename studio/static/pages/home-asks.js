import {formatTime, glyph, openDialog} from '/components.js';
import {delayedLoading} from '/ui/desk.js';
import {esc} from '/review-view.js';
import {confirmSelection, decideAsk, describeOp, ensureSignoffSheet, hasMissingMedia, isOutsideDialog, labelActor, normalizeBinding} from '/ui/approval.js';

const styles = `
.home-asks{background:var(--panel);border-radius:var(--r-lg);padding:15px 20px 18px;box-shadow:var(--shadow-card);color:var(--ink)}
.home-asks>header{display:flex;align-items:baseline;justify-content:space-between;gap:12px;margin-bottom:12px}
.home-asks>header h2{margin:0}
.home-asks>header .hd-meta{display:flex;align-items:center;gap:10px;white-space:nowrap}
.home-asks>header small{color:var(--ink-3);white-space:nowrap}
.home-asks .btn-more{display:inline-flex;align-items:center;gap:4px;border:0;background:var(--raise);
  color:var(--ac-soft);border-radius:var(--r-pill);padding:3px 10px;font-weight:500;cursor:pointer}
.home-asks .btn-more:hover{background:var(--ac-bg);color:var(--ac-hover)}
.home-asks .btn-more[hidden]{display:none}
.home-asks .nods{display:flex;flex-wrap:nowrap;overflow-x:auto;overflow-y:hidden;overscroll-behavior-x:contain;
  scroll-snap-type:x proximity;margin:0;padding:0;list-style:none;scrollbar-width:thin}
.home-asks .nods>li{flex:1 0 calc(100% / 3);min-width:290px;max-width:440px;scroll-snap-align:start;
  display:grid;grid-template-columns:48px minmax(0,1fr) auto;gap:12px;align-items:center;
  margin:0;padding:0 20px;border:0;border-left:1px solid var(--rule);overflow-wrap:anywhere}
.home-asks .nods:has(> li:nth-child(4))>li{flex:0 0 calc((100% - 40px) / 3);min-width:290px;max-width:440px}
.home-asks .nods>li:first-child{margin:0;padding-left:0;border-left:0}
.home-asks .nods>li:last-child{padding-right:0}
.home-asks .nods>li:only-child{flex:0 1 440px;max-width:100%}
.home-asks .th{width:48px;height:48px;border-radius:var(--r-md);overflow:hidden;
  display:grid;place-items:center;background:var(--raise);color:var(--ac-soft);flex:none}
.home-asks .th img{width:100%;height:100%;object-fit:cover;display:block}
.home-asks .th.is-warn{background:var(--warn-bg);color:var(--warn)}
.home-asks .th.is-ok{background:var(--ok-bg);color:var(--ok)}
.home-asks .tx{min-width:0}
.home-asks .tx b{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.home-asks .tx .ty-note{display:block;margin-top:2px;color:var(--ink-3);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.home-asks .tx .ty-note.is-warn{color:var(--warn)}
.home-asks .tx .ty-note.is-ok{color:var(--ok)}
.home-asks .nods .btn{min-width:58px;white-space:nowrap}
.home-asks .partial-note{margin-top:12px;border-top:1px solid var(--rule);padding-top:10px}
.home-asks .partial-note .desk-state{margin:4px auto;padding:8px 12px}
@media(max-width:860px){
  .home-asks{padding:14px 16px 8px}
  .home-asks>header{margin-bottom:4px}
  .home-asks .btn-more{display:none}
  .home-asks .nods{flex-direction:column;overflow-x:visible}
  .home-asks .nods>li,.home-asks .nods:has(> li:nth-child(4))>li,.home-asks .nods>li:first-child,.home-asks .nods>li:last-child,.home-asks .nods>li:only-child{
    flex:none;min-width:0;max-width:none;margin:0;padding:11px 0;border:0;border-top:1px solid var(--rule)}
  .home-asks .nods>li:first-child{border-top:0}
  .home-asks .nods .btn{min-height:40px}
}
`;

const safeImage = src => typeof src === 'string' && (/^\/(?![\\/])/.test(src) || src.startsWith('/api/review/pieces/'));
const safeText = (value, fallback = '') => typeof value === 'string' && value.trim() ? value.trim() : fallback;
const moneyText = value => Number.isFinite(value) ? `${Number(value.toFixed(2))} 元` : '没读到';
const NEW_WORK = '__new__';
const DRAFT_KEY = 'desk-home-asks-draft';

const readTime = value => {
  if (value == null || value === '') return null;
  const ts = typeof value === 'number' ? (value < 1e12 ? value * 1000 : value) : Date.parse(value);
  return Number.isFinite(ts) ? ts : null;
};

const formatExpiry = value => {
  const ts = readTime(value);
  if (ts === null) return '没读到';
  return formatTime(ts, {timeZone: 'Asia/Taipei', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
};

const remainingNote = value => {
  const ts = readTime(value);
  if (ts === null) return '';
  const minutes = Math.ceil((ts - Date.now()) / 60000);
  if (minutes <= 0) return '已过期';
  if (minutes < 60) return `还剩 ${minutes} 分钟`;
  const hours = Math.ceil(minutes / 60);
  return `还剩 ${hours} 小时`;
};

function readDrafts() {
  try {
    const parsed = JSON.parse(sessionStorage.getItem(DRAFT_KEY) || '{}');
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

function saveDraft(requestId, value) {
  try {
    const all = readDrafts();
    if (value == null) delete all[requestId];
    else all[requestId] = value;
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify(all));
  } catch { /* ignore storage restrictions */ }
}

function thumbMarkup(cover, iconName, tone = '') {
  const cls = tone ? ` is-${tone}` : '';
  if (safeImage(cover)) {
    return `<span class="th${cls}"><img src="${esc(cover)}" alt="" loading="lazy"></span>`;
  }
  return `<span class="th${cls}" aria-hidden="true">${glyph(iconName)}</span>`;
}

function isSelectionAsk(ask) {
  return ['inbox.submit', 'confirmStudioProjectSelection'].includes(ask?.op);
}

function askCardSummary(ask) {
  if (ask.state === 'unreadable') {
    return {title: '一条确认记录读不到', note: '没有执行，点开看看', tone: 'warn', icon: 'alert', button: '看看'};
  }
  const meta = describeOp(ask.op);
  const title = safeText(ask.title, meta.label);
  const cap = Number.isFinite(ask.cap) ? ask.cap : null;
  const calls = Number.isSafeInteger(ask.calls) ? ask.calls : null;
  const actor = labelActor(ask.actor);
  const actorGap = /[A-Za-z0-9]$/.test(actor) ? ' ' : '';
  if (ask.state === 'charge_unknown') {
    return {title, note: '上次结果还没确认，先核对', tone: 'warn', icon: 'alert', button: '看看'};
  }
  if (ask.state === 'expired') {
    return {title, note: '已过期，点开重新要一张', tone: 'warn', icon: 'alert', button: '看看'};
  }
  if (ask.state === 'rejected') {
    return {title, note: '已回绝，没有执行', tone: '', icon: 'video', button: '看看'};
  }
  if (ask.state === 'completed') {
    return {title, note: '已确认完成', tone: 'ok', icon: 'check', button: '看看'};
  }
  const note = safeText(ask.note) || (cap === null ? '会花钱，多少现在算不出来' :
    cap > 0 ? `${meta.label}最多花 ${moneyText(cap)}` :
    calls > 0 ? `${meta.label}，约 ${calls} 次调用` : `${actor}${actorGap}想${meta.label}`);
  return {title, note, tone: '', icon: ask.op === 'shots.draft' ? 'video' : 'bot', button: '看看'};
}

function selectionCardSummary(card, works, localNote) {
  const boundWork = card.projectId ? works.find(w => w.projectId === card.projectId) : null;
  const title = safeText(boundWork?.title || card.title || card.defaultTitle, `策划台第 ${card.workRevision || 1} 版`);
  if (localNote?.kind === 'source_missing') {
    return {title, note: '先放素材，这张卡留着', tone: 'warn', icon: 'inbox', button: '看看'};
  }
  if (localNote?.kind === 'deferred') {
    const left = remainingNote(card.expiresAt);
    return {title, note: left ? `先留着，${left}` : '先留着，还没放进作品', tone: '', icon: 'file', button: '看看'};
  }
  if (card.cardState === 'confirmed') {
    return {title, note: '新稿放好了', tone: 'ok', icon: 'check', button: '看看'};
  }
  if (card.cardState === 'awaitingAck') {
    return {title, note: '已确认，等待回执', tone: 'warn', icon: 'wave', button: '看看'};
  }
  if (card.cardState === 'expired') {
    return {title, note: '已过期，点开重新要一张', tone: 'warn', icon: 'alert', button: '看看'};
  }
  if (card.cardState === 'rejected') {
    return {title, note: '已先不放，没有改动作品', tone: '', icon: 'file', button: '看看'};
  }
  if (normalizeBinding(card.expectedBinding)) {
    return {title, note: `策划台交来第 ${card.workRevision || 1} 版，更新绑定`, tone: '', icon: 'file', button: '看看'};
  }
  return {title, note: safeText(card.note) || `策划台交来第 ${card.workRevision || 1} 版稿子`, tone: '', icon: 'file', button: '看看'};
}

function buildRows(asks, cards, works, localNotes, filter) {
  const cardIds = new Set(cards.map(c => c.requestId));
  const rows = [];
  for (const ask of asks) {
    if (isSelectionAsk(ask) && Array.isArray(ask.targets) && ask.targets.some(t => cardIds.has(t))) continue;
    const summary = askCardSummary(ask);
    rows.push({kind: 'ask', id: ask.askId, state: ask.state, raw: ask, cover: ask.cover, ...summary});
  }
  for (const card of cards) {
    const summary = selectionCardSummary(card, works, localNotes.get(card.requestId));
    rows.push({kind: 'selection', id: card.requestId, state: card.cardState, raw: card, cover: card.cover, ...summary});
  }
  if (filter === 'pending') return rows.filter(r => r.state === 'pending');
  if (filter === 'expired') return rows.filter(r => r.state === 'expired');
  if (filter === 'awaiting') return rows.filter(r => r.state === 'awaitingAck' || r.state === 'charge_unknown');
  return rows;
}

function ensureSheet() {
  ensureSignoffSheet();
  const existing = document.adoptedStyleSheets.find(s => s._homeAsksSheet);
  if (existing) return existing;
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(styles);
  sheet._homeAsksSheet = true;
  document.adoptedStyleSheets.push(sheet);
  return sheet;
}

function showDialog({designId, title, ariaLabel, trigger, render, onClose}) {
  const dialog = document.createElement('dialog');
  dialog.className = 'home-askd desk-signoff';
  dialog.dataset.designId = designId;
  dialog.dataset.designComponent = 'signoff';
  dialog.setAttribute('aria-label', ariaLabel || title);
  document.body.append(dialog);
  dialog.addEventListener('close', () => {
    dialog.remove();
    onClose?.(dialog.returnValue);
  }, {once: true});
  render(dialog);
  dialog.addEventListener('click', event => {
    if (isOutsideDialog(dialog, event)) dialog.close();
  });
  return openDialog(dialog, trigger);
}

function openAskDialog(ctx, ask, trigger, callbacks) {
  const meta = describeOp(ask.op);
  const title = safeText(ask.title, meta.label);
  const actor = labelActor(ask.actor);
  const unreadable = ask.state === 'unreadable';
  const expired = ask.state === 'expired';
  const unknown = ask.state === 'charge_unknown';
  const done = ask.state === 'completed';
  const rejected = ask.state === 'rejected';
  let notice = null;
  let busy = false;

  const renderDialog = dialog => {
    const cap = Number.isFinite(ask.cap) ? ask.cap : null;
    const calls = Number.isSafeInteger(ask.calls) ? ask.calls : null;
    const costText = unreadable ? '没读到' : cap === null ? '会花钱，多少现在算不出来' : cap > 0 ? `最多 ${moneyText(cap)}，到上限会停下来再问你` : '不花钱';
    const workText = unreadable ? '没读到' : calls === null ? (meta.unknownWork || meta.label) : calls > 0 ? `${meta.label}，约 ${calls} 次调用` : meta.label;
    const actorGap = /[A-Za-z0-9]$/.test(actor) ? ' ' : '';
    const targetCount = Array.isArray(ask.targets) ? ask.targets.length : 0;
    const scopeText = targetCount > 0 ? `${meta.effect}（涉及 ${targetCount} 项）` : meta.effect;
    const alertHtml = notice
      ? `<p class="notice is-${esc(notice.tone)} ty-note" role="alert">${esc(notice.text)}</p>`
      : unreadable ? '<p class="notice is-warn ty-note" role="alert">这条确认记录读不到，已暂停执行，不会自动放行。</p>'
      : unknown ? '<p class="notice is-warn ty-note" role="alert">上次结果还没确认，不会自动再跑一次。请先核对结果。</p>'
      : expired ? '<p class="notice is-warn ty-note" role="alert">这张单已经过期，没有改动任何东西。需要的话重新要一张。</p>'
      : rejected ? '<p class="notice ty-note" role="status">已回绝，没有执行，没有花钱。</p>'
      : done ? '<p class="notice is-ok ty-note" role="status">已确认完成。</p>' : '';
    const actions = unreadable || done || rejected
      ? `<button type="button" class="btn ty-body" data-close autofocus>关闭</button>`
      : unknown
      ? `<button type="button" class="btn ty-body" data-close>关闭</button>
         <button type="button" class="btn btn--pri ty-row-title" data-check ${busy ? 'disabled' : ''}>核对结果</button>`
      : expired
      ? `<button type="button" class="btn ty-body" data-close>关闭</button>
         <button type="button" class="btn btn--pri ty-row-title" data-rerequest ${busy ? 'disabled' : ''}>重新要一张</button>`
      : `<button type="button" class="btn ty-body" data-reject ${busy ? 'disabled' : ''}>不行</button>
         <button type="button" class="btn btn--pri ty-row-title" data-approve ${busy ? 'disabled' : ''}>可以</button>`;

    dialog.innerHTML = `<div class="by">${glyph('bot')}<small class="ty-note">${esc(actor)}${actorGap}想做这件事</small></div>
      <h2 class="sec-title ty-secondary-page-title">${esc(title)}</h2>
      <dl class="fx">
        <div><dt><small class="ty-note">要花</small></dt><dd class="ty-body">${esc(costText)}</dd></div>
        <div><dt><small class="ty-note">要做</small></dt><dd class="ty-body">${esc(workText)}</dd></div>
        <div><dt><small class="ty-note">会动</small></dt><dd class="ty-body">${esc(scopeText)}</dd></div>
        <div><dt><small class="ty-note">有效到</small></dt><dd class="ty-body">${esc(formatExpiry(ask.expiresAt))}</dd></div>
      </dl>
      ${alertHtml}
      <div class="acts">${actions}</div>`;

    dialog.querySelector('[data-close]')?.addEventListener('click', () => dialog.close());
    dialog.querySelector('[data-check]')?.addEventListener('click', async () => {
      if (busy) return;
      busy = true;
      dialog.querySelectorAll('button').forEach(b => { b.disabled = true; });
      await callbacks.refresh();
      dialog.close();
    });
    dialog.querySelector('[data-rerequest]')?.addEventListener('click', async () => {
      if (busy) return;
      busy = true;
      dialog.querySelectorAll('button').forEach(b => { b.disabled = true; });
      await callbacks.rerequest(ask);
      notice = {tone: 'warn', text: '已刷新列表。请发起方重新递交一张新的确认单。'};
      busy = false;
      renderDialog(dialog);
    });
    dialog.querySelector('[data-reject]')?.addEventListener('click', async () => {
      if (busy) return;
      busy = true;
      dialog.querySelectorAll('button').forEach(b => { b.disabled = true; });
      const result = await decideAsk(ctx, ask.askId, 'reject');
      busy = false;
      if (result.status === 'rejected') {
        callbacks.patchAsk(ask.askId, 'rejected');
        dialog.close();
        await callbacks.refresh();
        return;
      }
      notice = {tone: 'warn', text: result.message || '没能回绝，请重新读取后再试。'};
      if (result.status === 'expired') callbacks.patchAsk(ask.askId, 'expired');
      renderDialog(dialog);
    });
    dialog.querySelector('[data-approve]')?.addEventListener('click', async () => {
      if (busy) return;
      busy = true;
      dialog.querySelectorAll('button').forEach(b => { b.disabled = true; });
      const result = await decideAsk(ctx, ask.askId, 'approve');
      busy = false;
      if (result.status === 'completed' || result.status === 'charge_unknown' || result.status === 'rejected') {
        callbacks.patchAsk(ask.askId, result.status);
        dialog.close();
        await callbacks.refresh();
        return;
      }
      if (result.status === 'expired') callbacks.patchAsk(ask.askId, 'expired');
      notice = {tone: result.status === 'denied' ? 'cut' : 'warn', text: result.message || '没能确认，请重新读取后再试。'};
      renderDialog(dialog);
    });
  };

  showDialog({
    designId: 'home-approve',
    title,
    ariaLabel: title,
    trigger,
    render: renderDialog,
  });
}

function openSelectionDialog(ctx, card, works, trigger, callbacks) {
  const binding = normalizeBinding(card.expectedBinding);
  const savedDraft = readDrafts()[card.requestId] || {};
  const boundWork = card.projectId ? works.find(w => w.projectId === card.projectId) : null;
  let selectedTarget = savedDraft.target ?? (boundWork ? boundWork.projectId : binding ? (works[0]?.projectId || '') : (works[0]?.projectId || NEW_WORK));
  let customTitle = savedDraft.title ?? safeText(card.defaultTitle, `策划台作品第 ${card.workRevision || 1} 版`);
  let notice = callbacks.getNote(card.requestId)
    ? callbacks.getNote(card.requestId).kind === 'source_missing'
      ? {tone: 'warn', kind: 'source_missing', title: '先放素材', text: '这件作品文件夹里还没有视频。先去整理台导入素材，再回到这张卡确认，不会多建作品。'}
      : null
    : null;
  let busy = false;

  const isExpired = () => card.cardState === 'expired';
  const isConfirmed = () => card.cardState === 'confirmed';
  const isAwaiting = () => card.cardState === 'awaitingAck';
  const isRejected = () => card.cardState === 'rejected';

  const currentChoice = () => {
    if (selectedTarget === NEW_WORK) {
      return {mode: 'created', title: customTitle};
    }
    const work = works.find(w => w.projectId === selectedTarget);
    if (!work) return null;
    return {
      mode: 'existing',
      projectId: work.projectId,
      projectRevision: work.revision,
      editor: work.editor,
      videos: work.videos,
      connected: work.connected,
    };
  };

  const renderDialog = dialog => {
    const choice = currentChoice();
    const missingNow = card.cardState === 'pending' && hasMissingMedia(card, choice);
    const bindingMissing = !!binding && selectedTarget !== NEW_WORK && !choice;
    const options = [];
    for (const work of works) {
      const tag = work.connected === false || work.videos === 0 ? ' · 没素材' : '';
      options.push(`<option value="${esc(work.projectId)}"${selectedTarget === work.projectId ? ' selected' : ''}>${esc(work.title)}（已有${esc(tag)}）</option>`);
    }
    if (!binding) {
      options.push(`<option value="${NEW_WORK}"${selectedTarget === NEW_WORK ? ' selected' : ''}>新建一件作品</option>`);
    }

    const left = remainingNote(card.expiresAt);
    const expiryLabel = `${formatExpiry(card.expiresAt)}${left && !isConfirmed() ? `（${left}）` : ''}`;

    const showSourceBlock = notice?.kind === 'source_missing' || missingNow;
    const alertHtml = showSourceBlock
      ? `<p class="notice is-warn ty-note" role="alert"><strong>先放素材</strong>：这件作品文件夹里还没有视频。先去整理台导入素材，再回到这张卡确认，不会多建作品。</p>`
      : notice
      ? `<p class="notice is-${esc(notice.tone)} ty-note" role="alert">${esc(notice.text)}</p>`
      : isConfirmed()
      ? `<p class="notice is-ok ty-note" role="status">新稿放好了，已收到绑定回执${normalizeBinding(card) ? `（第 ${card.bindingGeneration} 次）` : ''}。</p>`
      : isAwaiting()
      ? `<p class="notice is-warn ty-note" role="status">已确认，正在等策划台回执，还没有放好。断网重开也能在这里看到。</p>`
      : isExpired()
      ? `<p class="notice is-warn ty-note" role="alert">这张卡已过期，还留在这里，没有改动任何作品。可以重新要一张。</p>`
      : isRejected()
      ? `<p class="notice ty-note" role="status">已先不放，没有改动作品。</p>`
      : bindingMissing
      ? `<p class="notice is-warn ty-note" role="alert">原来绑定的作品暂时读不到，请重新读取。</p>` : '';

    const actions = isConfirmed() || isRejected()
      ? `<button type="button" class="btn ty-body" data-close autofocus>关闭</button>`
      : isAwaiting()
      ? `<button type="button" class="btn ty-body" data-close>关闭</button>
         <button type="button" class="btn btn--pri ty-row-title" data-refresh ${busy ? 'disabled' : ''}>再看回执</button>`
      : isExpired()
      ? `<button type="button" class="btn ty-body" data-close>关闭</button>
         <button type="button" class="btn btn--pri ty-row-title" data-rerequest ${busy ? 'disabled' : ''}>重新要一张</button>`
      : showSourceBlock
      ? `<button type="button" class="btn ty-body" data-close>先留着</button>
         <button type="button" class="btn btn--pri ty-row-title" data-go-inbox>去整理台</button>`
      : `<button type="button" class="btn ty-body" data-defer ${busy ? 'disabled' : ''}>先不放</button>
         <button type="button" class="btn btn--pri ty-row-title" data-confirm ${busy || bindingMissing ? 'disabled' : ''}>放进去</button>`;

    const targetEditable = card.cardState === 'pending';
    const targetRow = targetEditable
      ? `<select class="ty-body" aria-label="放进哪件作品" data-target>${options.join('')}</select>
         ${selectedTarget === NEW_WORK && !binding ? `<div class="new-title-wrap"><label data-field class="ty-note" for="home-ask-new-title">作品名称</label><input id="home-ask-new-title" class="ty-body" type="text" data-title maxlength="120" value="${esc(customTitle)}"></div>` : ''}`
      : `<span>${esc(boundWork?.title || customTitle)}</span>`;

    dialog.innerHTML = `<div class="by">${glyph('file')}<small class="ty-note">策划台交来第 ${esc(card.workRevision || 1)} 版稿子</small></div>
      <h2 class="sec-title ty-secondary-page-title">${esc(boundWork?.title || card.title || '放进哪件作品')}</h2>
      <dl class="fx">
        <div><dt><small class="ty-note">放进</small></dt><dd class="ty-body">${targetRow}</dd></div>
        ${binding ? `<div><dt><small class="ty-note">绑定</small></dt><dd class="ty-body">更新已有绑定（第 ${esc(binding.bindingGeneration)} 次）</dd></div>` : ''}
        <div><dt><small class="ty-note">会动</small></dt><dd class="ty-body">只更新这件作品的稿件绑定，原片和已做的精修不动</dd></div>
        <div><dt><small class="ty-note">有效到</small></dt><dd class="ty-body">${esc(expiryLabel)}</dd></div>
      </dl>
      ${alertHtml}
      <div class="acts">${actions}</div>`;

    const selectEl = dialog.querySelector('[data-target]');
    selectEl?.addEventListener('change', () => {
      selectedTarget = selectEl.value;
      notice = null;
      callbacks.clearNote(card.requestId);
      saveDraft(card.requestId, {target: selectedTarget, title: customTitle});
      renderDialog(dialog);
    });
    const titleEl = dialog.querySelector('[data-title]');
    titleEl?.addEventListener('input', () => {
      customTitle = titleEl.value;
      saveDraft(card.requestId, {target: selectedTarget, title: customTitle});
    });

    dialog.querySelector('[data-close]')?.addEventListener('click', () => dialog.close());
    dialog.querySelector('[data-go-inbox]')?.addEventListener('click', () => {
      saveDraft(card.requestId, {target: selectedTarget, title: customTitle});
      dialog.close();
      ctx.go('inbox', choice?.mode === 'existing' ? {projectId: choice.projectId} : {});
    });
    dialog.querySelector('[data-refresh]')?.addEventListener('click', async () => {
      if (busy) return;
      busy = true;
      dialog.querySelectorAll('button').forEach(b => { b.disabled = true; });
      await callbacks.refresh();
      dialog.close();
    });
    dialog.querySelector('[data-rerequest]')?.addEventListener('click', async () => {
      if (busy) return;
      busy = true;
      dialog.querySelectorAll('button').forEach(b => { b.disabled = true; });
      await callbacks.rerequest(card);
      busy = false;
      notice = {tone: 'warn', text: '已重新读取，这张卡先留在这里。请回策划台重新发一张新的。'};
      renderDialog(dialog);
    });
    dialog.querySelector('[data-defer]')?.addEventListener('click', async () => {
      if (busy) return;
      busy = true;
      dialog.querySelectorAll('button').forEach(b => { b.disabled = true; });
      callbacks.setNote(card.requestId, {kind: 'deferred'});
      dialog.close();
      callbacks.repaint();
    });
    dialog.querySelector('[data-confirm]')?.addEventListener('click', async () => {
      if (busy) return;
      const latest = currentChoice();
      if (!latest) {
        notice = {tone: 'warn', text: '请先选择一件作品。'};
        renderDialog(dialog);
        return;
      }
      busy = true;
      dialog.querySelectorAll('button').forEach(b => { b.disabled = true; });
      const result = await confirmSelection(ctx, card, latest);
      busy = false;
      if (result.status === 'source_missing') {
        callbacks.setNote(card.requestId, {kind: 'source_missing'});
        notice = {tone: 'warn', kind: 'source_missing', text: result.message};
        callbacks.repaint();
        renderDialog(dialog);
        return;
      }
      if (result.status === 'confirmed' || result.status === 'awaitingAck') {
        saveDraft(card.requestId, null);
        callbacks.clearNote(card.requestId);
        callbacks.patchCard(card.requestId, result.card || {...card, cardState: result.status});
        dialog.close();
        await callbacks.refresh();
        return;
      }
      if (result.status === 'expired') {
        callbacks.patchCard(card.requestId, {...card, cardState: 'expired'});
        notice = {tone: 'warn', text: result.message};
        renderDialog(dialog);
        return;
      }
      if (result.status === 'stale') {
        notice = {tone: 'warn', text: result.message};
        renderDialog(dialog);
        await callbacks.refresh();
        return;
      }
      notice = {tone: result.status === 'denied' ? 'cut' : 'warn', text: result.message || '暂时没能放进去，可以再试一次。'};
      renderDialog(dialog);
    });
  };

  showDialog({
    designId: 'home-approve-desk',
    title: safeText(card.title, `策划台交来第 ${card.workRevision || 1} 版`),
    ariaLabel: safeText(card.title, `策划台交来第 ${card.workRevision || 1} 版`),
    trigger,
    render: renderDialog,
  });
}

export function renderAsks(ctx) {
  const {root, signal} = ctx;
  ensureSheet();
  const localNotes = new Map();
  let asks = [];
  let cards = [];
  let works = [];
  let asksError = null;
  let cardsError = null;
  let lastSuccess = null;
  let loadingStop = null;
  let currentRows = [];

  const updateBadge = () => {
    const count = buildRows(asks, cards, works, localNotes, ctx.draft?.askFilter || null).length;
    ctx.updateFrame?.({askCount: count});
  };

  const paint = () => {
    const filter = ctx.draft?.askFilter || null;
    currentRows = buildRows(asks, cards, works, localNotes, filter);
    const hasError = !!(asksError || cardsError);
    if (!currentRows.length && !hasError) {
      if (filter) {
        root.innerHTML = `<section class="home-asks" aria-label="等你点头" data-design-id="home-asks" data-design-component="asklist">
          <header><h2 class="sec-title ty-card-title">等你点头</h2><small class="ty-note">0 件</small></header>
          ${ctx.stateBlock('filtered', {filter, action: 'clear'})}</section>`;
        root.querySelector('[data-state-action="clear"]')?.addEventListener('click', () => {
          if (ctx.draft) delete ctx.draft.askFilter;
          paint();
        });
      } else {
        root.innerHTML = '';
      }
      return;
    }

    if (!currentRows.length && hasError) {
      if (asksError?.state === 'expired' || cardsError?.state === 'expired') {
        root.innerHTML = '';
        return;
      }
      const state = asksError?.state === 'denied' || cardsError?.state === 'denied' ? 'denied' : 'error';
      root.innerHTML = `<section class="home-asks" aria-label="等你点头" data-design-id="home-asks" data-design-component="asklist">
        <header><h2 class="sec-title ty-card-title">等你点头</h2><small class="ty-note">没读到</small></header>
        ${ctx.stateBlock(state, {title: '等你点头的事没读到，作品照常能打开', lastSuccess})}</section>`;
      root.querySelector('[data-state-action="retry"]')?.addEventListener('click', () => refresh());
      return;
    }

    const countLabel = `${currentRows.length} 件`;
    const listHtml = currentRows.map(row => `<li data-ask-kind="${esc(row.kind)}" data-ask-id="${esc(row.id)}" data-ask-state="${esc(row.state)}">
      ${thumbMarkup(row.cover, row.icon, row.tone)}
      <div class="tx"><b class="ty-row-title">${esc(row.title)}</b>
        <small class="ty-note${row.tone ? ` is-${esc(row.tone)}` : ''}">${esc(row.note)}</small></div>
      <button type="button" class="btn ty-note" data-open-ask="${esc(row.kind)}:${esc(row.id)}">${esc(row.button)}</button>
    </li>`).join('');
    const partialHtml = hasError
      ? `<div class="partial-note">${ctx.stateBlock('error', {title: '有一部分待确认的事没读到，已读到的先留着', lastSuccess})}</div>`
      : '';

    root.innerHTML = `<section class="home-asks" aria-label="等你点头" data-design-id="home-asks" data-design-component="asklist">
      <header><h2 class="sec-title ty-card-title">等你点头</h2>
        <div class="hd-meta"><small class="ty-note">${esc(countLabel)}</small>
          <button type="button" class="btn-more ty-note" data-scroll-more hidden></button></div></header>
      <ul class="nods">${listHtml}</ul>
      ${partialHtml}
    </section>`;
    root.querySelector('[data-state-action="retry"]')?.addEventListener('click', () => refresh());
    const list = root.querySelector('.nods');
    const moreBtn = root.querySelector('[data-scroll-more]');
    if (list && moreBtn) {
      list.addEventListener('scroll', updateMoreButton, {passive: true, signal});
      moreBtn.addEventListener('click', () => {
        const behavior = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
        list.scrollBy({left: Math.max(list.clientWidth - 40, 290), behavior});
        requestAnimationFrame(updateMoreButton);
      });
      updateMoreButton();
      requestAnimationFrame(updateMoreButton);
    }
  };

  const updateMoreButton = () => {
    const list = root.querySelector('.nods');
    const moreBtn = root.querySelector('[data-scroll-more]');
    if (!list || !moreBtn) return;
    const maxScroll = list.scrollWidth - list.clientWidth;
    if (maxScroll <= 2) {
      moreBtn.hidden = true;
      return;
    }
    const listRight = list.getBoundingClientRect().right;
    const remaining = [...list.children].filter(li => li.getBoundingClientRect().right > listRight + 2).length;
    if (remaining <= 0 || list.scrollLeft >= maxScroll - 2) {
      moreBtn.hidden = true;
      return;
    }
    moreBtn.textContent = `往右还有 ${remaining} 件`;
    moreBtn.hidden = false;
  };

  const refresh = async () => {
    loadingStop?.();
    const hadContent = currentRows.length > 0;
    const stop = hadContent ? null : delayedLoading(root, signal);
    loadingStop = stop;
    const [asksRes, cardsRes, worksRes] = await Promise.allSettled([
      ctx.run('asks.list', {}, {signal}),
      ctx.run('inbox.list', {}, {signal}),
      ctx.run('works.list', {}, {signal}),
    ]);
    stop?.();
    if (signal?.aborted) return;

    let anyOk = false;
    let offlineError = null;
    if (asksRes.status === 'fulfilled') {
      const items = asksRes.value?.data?.items;
      if (Array.isArray(items)) {
        asks = items;
        asksError = null;
        anyOk = true;
      } else {
        asksError = {state: 'error', code: 'invalid'};
      }
    } else if (asksRes.reason?.state === 'offline') {
      offlineError = asksRes.reason;
      asksError = asksRes.reason;
    } else {
      asksError = asksRes.reason || {state: 'error'};
    }

    if (cardsRes.status === 'fulfilled') {
      const items = cardsRes.value?.data?.items;
      if (Array.isArray(items)) {
        cards = items;
        cardsError = null;
        anyOk = true;
      } else {
        cardsError = {state: 'error', code: 'invalid'};
      }
    } else if (cardsRes.reason?.state === 'offline') {
      offlineError = cardsRes.reason;
      cardsError = cardsRes.reason;
    } else {
      cardsError = cardsRes.reason || {state: 'error'};
    }

    if (worksRes.status === 'fulfilled' && Array.isArray(worksRes.value?.data?.works)) {
      works = worksRes.value.data.works;
    }

    if (anyOk && !asksError && !cardsError) {
      lastSuccess = formatTime(Date.now(), {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
    } else if (offlineError) {
      ctx.onFailure?.(offlineError);
    }
    if (anyOk) updateBadge();
    paint();
  };

  const callbacks = {
    refresh,
    repaint: paint,
    getNote: id => localNotes.get(id) || null,
    setNote: (id, note) => localNotes.set(id, note),
    clearNote: id => localNotes.delete(id),
    patchAsk(id, state) {
      asks = asks.map(a => a.askId === id ? {...a, state} : a);
      updateBadge();
      paint();
    },
    patchCard(id, next) {
      cards = cards.map(c => c.requestId === id ? {...c, ...next} : c);
      updateBadge();
      paint();
    },
    async rerequest() {
      await refresh();
    },
  };

  const onClick = event => {
    const button = event.target.closest('button[data-open-ask]');
    if (!button || !root.contains(button)) return;
    const raw = button.dataset.openAsk;
    const idx = raw.indexOf(':');
    const kind = raw.slice(0, idx);
    const id = raw.slice(idx + 1);
    if (kind === 'ask') {
      const ask = asks.find(a => a.askId === id);
      if (ask) openAskDialog(ctx, ask, button, callbacks);
    } else if (kind === 'selection') {
      const card = cards.find(c => c.requestId === id);
      if (card) openSelectionDialog(ctx, card, works, button, callbacks);
    }
  };
  root.addEventListener('click', onClick, {signal});

  const onPageShow = event => {
    if (event.persisted) refresh();
  };
  window.addEventListener('pageshow', onPageShow, {signal});
  window.addEventListener('resize', updateMoreButton, {signal});

  const ready = refresh();
  root.dataset.mounted = ctx.slot || 'asks';
  return {
    ready,
    refresh,
    dispose() {
      loadingStop?.();
    },
  };
}

export function mount(ctx) {
  if (ctx.slot === 'selection') {
    const hasAsksSlot = ctx.root?.parentElement?.querySelector?.('[data-slot="asks"]')
      || document.querySelector('#desk-page [data-slot="asks"]');
    ctx.root.dataset.mounted = 'selection';
    if (hasAsksSlot) return {dispose() {}};
  }
  return renderAsks(ctx);
}

/* Shared Studio single-use approval and project-selection confirmation helpers. */

const inFlight = new Map();

const storageKey = (card, choice) => JSON.stringify([
  'desk-approval-key',
  card?.requestId ?? '',
  card?.selectionRevision ?? 1,
  choice?.mode ?? '',
  choice?.projectId ?? '',
  String(choice?.title ?? '').trim(),
  choice?.noVideo === true || (Array.isArray(choice?.takes) && choice.takes.length === 0) ? 'no-video' : '',
]);

function readKey(keyName) {
  try {
    let value = sessionStorage.getItem(keyName);
    if (!value) {
      value = crypto.randomUUID();
      sessionStorage.setItem(keyName, value);
    }
    return value;
  } catch {
    return crypto.randomUUID();
  }
}

function clearKey(keyName) {
  try { sessionStorage.removeItem(keyName); } catch { /* ignore storage restrictions */ }
}

const actorLabels = {
  browser: '本机制作台',
  agent: '本机助手',
  assistant: '本机助手',
  claude: 'Claude Code',
  'claude-code': 'Claude Code',
  codex: 'Codex',
  'mediapilot-desk': '命令行',
  desk: '策划台',
  planning: '策划台',
  mediapilot: '策划台',
  system: '制作台',
};

const opMeta = {
  'footage.draft': {label: 'AI 一键整理', effect: '发小图给模型看，原片不出这台电脑'},
  'assets.look': {label: '先看一遍', effect: '逐段取小图给模型看，原片不出这台电脑'},
  'assets.refine': {label: 'AI 一键细找', effect: '只发已经存好的文字给模型挑，不重新看视频'},
  'footage.tell': {label: '说一句改好', effect: '只按你说的话生成改动建议，确认前不动原片'},
  'footage.tell.apply': {label: '记下这句改动', effect: '只更新刚才确认的名字和标签，原片不动'},
  'footage.tell.undo': {label: '撤回这句改动', effect: '恢复刚才这一句改动前的样子'},
  'footage.desk': {label: '读取整理台', effect: '只读取整理台列表，不改任何文件'},
  'footage.desk.answer': {label: '答完这题', effect: '只记下你的回答，原片不动'},
  'footage.desk.album': {label: '改这本信息', effect: '只更新这一本的归属和备注，原片不动'},
  'footage.desk.keep': {label: '留下这个素材', effect: '把它从建议删里移回入库列表'},
  'footage.desk.commit': {label: '入库这批素材', effect: '按确认的名字归档，整批都能撤回'},
  'footage.desk.trash': {label: '移到最近删除', effect: '30 天内都能找回，相机卡原件不动'},
  'footage.desk.apply_all': {label: '都按建议来', effect: '一次办完入库和建议删，30 天内都能全部撤回'},
  'footage.desk.undo_all': {label: '全部撤回', effect: '把这一批整理过的恢复原状'},
  'shots.draft': {label: '挑镜头', effect: '只写挑选建议，原片和你选过的都不动'},
  'inbox.submit': {label: '放进作品', effect: '只更新作品绑定，原片和已做的精修不动'},
  confirmStudioProjectSelection: {label: '放进作品', effect: '只更新作品绑定，原片和已做的精修不动'},
  deleteProjects: {label: '移入回收站', effect: '先把选中作品移进回收站，原文件可以找回'},
  'film.submit': {label: '定版并交回', effect: '把这一版成片记为定版，并按确认范围交回策划台'},
  'film.drive.save': {label: '存到手机云盘', effect: '把定下来的成片传到你自己的手机云盘，原片和工程不传'},
  'speech.start': {label: '取声并转写', effect: '只读取音频并生成草稿转写，不改原片'},
  mutateProjectDocument: {label: '让 AI 改稿', effect: '只生成修改建议，采用前不覆盖原来的稿子'},
  'jobs.resume': {label: '继续上次任务', effect: '从上次停下的地方接着跑，不重跑已完成部分'},
  'agent.open': {label: '打开后台接稿', effect: '允许在这台电脑上继续接收策划台交来的稿子'},
  'agent.stop': {label: '暂停后台接稿', effect: '暂停接收新稿，交来的会排队等着'},
  'archive.rename': {label: '整批改名', effect: '按预览结果改名，保留原名记录可撤回'},
  'archive.run': {label: '归档这批素材', effect: '只归档这一批，原片核验后再清理临时副本'},
  createDirectJob: {label: '直出', unknownWork: '直出，请模型写每一镜', effect: '生成新的分镜动画工程，原片不动'},
  rewriteDirectShot: {label: '重写这一镜', effect: '只重写这一镜，别的镜头和原片不动'},
  reviseDirectShot: {label: '重写这一镜', effect: '只按你的意见改这一镜，别的镜头和原片不动'},
  lookDirectShot: {label: '看一眼这一镜', effect: '只看渲染出来的画面并给意见，不改原片'},
  createDirectStyleDraft: {label: '做一套风格', effect: '只生成风格草稿，采用前不改你的作品'},
  reviseDirectStyleDraft: {label: '做一套风格', effect: '只改风格草稿，采用前不改你的作品'},
  transcribeRoughcutShots: {label: '取声并转写', effect: '只读取音频并生成草稿转写，不改原片'},
  runShotSelection: {label: '挑镜头', effect: '只写挑选建议，原片和你选过的都不动'},
};

const SIGNOFF_CSS = `
.home-askd{width:min(460px,calc(100vw - 32px));max-height:100dvh;padding:24px 26px 22px;border:0;
  border-radius:var(--r-lg);background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal);overscroll-behavior:contain}
.home-askd::backdrop{background:var(--scrim)}
.home-askd .by{display:flex;align-items:center;gap:8px;color:var(--ink-3);margin-bottom:8px}
.home-askd .by .ic{width:16px;height:16px;flex:none;color:var(--ac-soft)}
.home-askd h2{margin:0;color:var(--ink)}
.home-askd .fx{margin:16px 0 20px;padding:0;display:grid;gap:0}
.home-askd .fx>div{display:grid;grid-template-columns:64px minmax(0,1fr);gap:12px;align-items:start;
  padding:10px 0;border-top:1px solid var(--rule)}
.home-askd .fx>div:first-child{border-top:0}
.home-askd .fx dt{margin:0;padding-top:2px}
.home-askd .fx dt small{color:var(--ink-3)}
.home-askd .fx dd{margin:0;min-width:0;overflow-wrap:anywhere;color:var(--ink)}
.home-askd select,.home-askd input[type="text"]{width:100%;min-width:0;min-height:40px;padding:8px 10px;
  border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--bg);color:var(--ink);
  font-family:inherit;font-size:var(--ty-body-size);line-height:var(--ty-body-lh);font-weight:var(--ty-body-weight)}
.home-askd .new-title-wrap{margin-top:10px;display:grid;gap:8px}
.home-askd .new-title-wrap label[data-field]{margin:0;color:var(--ink-3)}
.home-askd .home-askd-hint{margin:8px 0 0;color:var(--ink-3)}
.home-askd .home-askd-opt{display:flex;align-items:center;gap:8px;margin-top:8px;color:var(--ink);cursor:pointer;min-height:24px}
.home-askd .home-askd-opt input[type="checkbox"]{width:18px;height:18px;margin:0;accent-color:var(--ac-soft);flex:0 0 auto}
.home-askd .notice{margin:0 0 16px;padding:10px 12px;border-radius:var(--r-md);
  background:var(--panel-2);color:var(--ink-2);border:1px solid var(--rule)}
.home-askd .notice.is-warn{background:var(--warn-bg);color:var(--warn);border-color:var(--warn-line)}
.home-askd .notice.is-ok{background:var(--ok-bg);color:var(--ok);border-color:var(--ok-line)}
.home-askd .notice.is-cut{background:var(--cut-bg);color:var(--cut);border-color:var(--cut-line)}
.home-askd .ask-skipped{margin:0 0 16px;padding:8px 12px;border-radius:var(--r-md);background:var(--panel-2);border:1px solid var(--rule);color:var(--ink-2)}
.home-askd .ask-skipped summary{cursor:pointer;color:var(--warn)}
.home-askd .ask-skipped ul{margin:8px 0 2px;padding-left:18px;display:grid;gap:4px;color:var(--ink-3)}
.home-askd .acts{display:flex;align-items:center;justify-content:flex-end;gap:10px;flex-wrap:wrap}
.home-askd .acts .btn.btn--pri{background:var(--ac-soft);border-color:var(--ac-soft);color:var(--on-ac)}
@media (hover:hover){.home-askd .acts .btn.btn--pri:not(:disabled):hover{background:var(--ac-hover);border-color:var(--ac-hover);color:var(--on-ac)}}
@media(max-width:480px){.home-askd{padding:20px 18px 18px}}
`;

const SPARK_ICON = '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9.94 15.5A2 2 0 0 0 8.5 14.06l-6.14-1.58a.5.5 0 0 1 0-.96L8.5 9.94A2 2 0 0 0 9.94 8.5l1.58-6.14a.5.5 0 0 1 .96 0l1.58 6.14a2 2 0 0 0 1.44 1.44l6.14 1.58a.5.5 0 0 1 0 .96l-6.14 1.58a2 2 0 0 0-1.44 1.44l-1.58 6.14a.5.5 0 0 1-.96 0z"/><path d="M20 3v4M22 5h-4M4 17v2M5 18H3"/></svg>';
const escHtml = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const moneyText = value => Number.isFinite(value) ? `${Number(value.toFixed(2))} 元` : '会花钱，多少现在算不出来';

export function isOutsideDialog(dialog, event) {
  if (event.target !== dialog) return false;
  const rect = dialog.getBoundingClientRect();
  return event.clientX < rect.left || event.clientX > rect.right
    || event.clientY < rect.top || event.clientY > rect.bottom;
}

export function ensureSignoffSheet() {
  if (typeof document === 'undefined' || !document.adoptedStyleSheets) return null;
  const existing = document.adoptedStyleSheets.find(s => s._deskSignoffSheet);
  if (existing) return existing;
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(SIGNOFF_CSS);
  sheet._deskSignoffSheet = true;
  document.adoptedStyleSheets.push(sheet);
  return sheet;
}

export function labelActor(actor) {
  if (typeof actor !== 'string' || !actor.trim()) return '本机助手';
  const raw = actor.trim();
  const mapped = actorLabels[raw.toLowerCase()];
  if (mapped) return mapped;
  if (/^[a-z0-9_.:/-]{1,80}$/i.test(raw)) return '本机助手';
  return raw;
}

export function describeOp(op) {
  if (typeof op === 'string' && Object.hasOwn(opMeta, op)) return opMeta[op];
  return {label: '执行这次操作', effect: '只按确认的范围执行，原片不会被改写'};
}

export function normalizeBinding(binding) {
  if (!binding || typeof binding !== 'object') return null;
  const {bindingId, bindingGeneration} = binding;
  if (typeof bindingId !== 'string' || !bindingId.trim() || !Number.isSafeInteger(bindingGeneration) || bindingGeneration < 1) {
    return null;
  }
  return {bindingId, bindingGeneration};
}

export function hasMissingMedia(card, choice) {
  if (choice?.noVideo === true || (Array.isArray(choice?.takes) && choice.takes.length === 0)) return false;
  if (card?.hasMedia === false || card?.sourceAvailable === false) return true;
  if (choice?.hasMedia === false || choice?.sourceAvailable === false) return true;
  if (choice?.mode === 'existing') {
    if (choice.connected === false) return true;
    if (typeof choice.videos === 'number' && choice.videos === 0) return true;
  }
  if (choice?.mode === 'created' && typeof card?.videos === 'number' && card.videos === 0) return true;
  return false;
}

export function mapApprovalError(error) {
  const code = error?.code || '';
  const status = error?.status || 0;
  if (code === 'video_source_unavailable') {
    const rawMsg = typeof error?.message === 'string' ? error.message.trim() : '';
    const safeMsg = rawMsg && /[\u4e00-\u9fff]/.test(rawMsg) && !/[a-z]+_[a-z_]+/.test(rawMsg)
      ? rawMsg
      : '这件作品文件夹里还没有视频。先去整理台导入素材，再回到这张卡确认，不会多建作品。';
    return {
      status: 'source_missing',
      code,
      title: '先放素材',
      message: safeMsg,
    };
  }
  if (status === 410 || code === 'expired' || code === 'video_selection_expired') {
    return {
      status: 'expired',
      code: 'expired',
      title: '这张卡已过期',
      message: '这张卡还留在这里，没有改动任何作品。可以重新要一张。',
    };
  }
  if (code === 'charge_unknown') {
    return {
      status: 'charge_unknown',
      code,
      title: '上次结果还没确认',
      message: '上次有一次操作不知道有没有完成或扣费，不会自动再跑一次。请先核对结果。',
    };
  }
  if (status === 409 || ['video_identity_stale', 'ask_changed', 'version_changed'].includes(code)) {
    return {
      status: 'stale',
      code: code || 'video_identity_stale',
      title: '内容已经变化',
      message: '内容或绑定已经变化，没有改动任何东西。请重新读取后再确认。',
    };
  }
  if (status === 403 || ['denied', 'browser_required', 'folder_denied'].includes(code)) {
    return {
      status: 'denied',
      code: code || 'denied',
      title: '需要在本机确认',
      message: '请在这台电脑的制作台里确认这次操作。',
    };
  }
  if (error?.state === 'offline') {
    return {
      status: 'offline',
      code: 'offline',
      title: '制作台停了',
      message: '制作台停了。填过的都还在，重新打开就能看到待收状态。',
    };
  }
  if (error?.state === 'timeout') {
    return {
      status: 'timeout',
      code: 'timeout',
      title: '等了太久没收到回执',
      message: '这次没有确认成功，请先重新读取核对状态，避免重复操作。',
    };
  }
  return {
    status: 'error',
    code: code || 'error',
    title: '这次没能提交',
    message: '暂时没能完成确认，内容都还留着，可以核对后再试一次。',
  };
}

function buildSelectionPayload(card, choice) {
  if (!card?.requestId || !Number.isSafeInteger(card.selectionRevision) || card.selectionRevision < 1) {
    throw Object.assign(new Error('invalid selection'), {code: 'video_identity_stale', status: 409});
  }
  const expectedBinding = normalizeBinding(card.expectedBinding);
  if (card.expectedBinding != null && !expectedBinding) {
    throw Object.assign(new Error('invalid binding'), {code: 'video_identity_stale', status: 409});
  }
  const payload = {
    requestId: card.requestId,
    selectionRevision: card.selectionRevision,
    expectedBinding,
  };
  if (choice.mode === 'existing') {
    if (!choice.projectId || !Number.isSafeInteger(choice.projectRevision) || choice.projectRevision < 1) {
      throw Object.assign(new Error('invalid project'), {code: 'video_identity_stale', status: 409});
    }
    payload.projectId = choice.projectId;
    payload.projectRevision = choice.projectRevision;
    if (typeof choice.editor === 'string' && choice.editor.trim()) {
      payload.editor = choice.editor.trim();
    }
  } else {
    const title = String(choice.title ?? card.defaultTitle ?? '').trim();
    if (!title || title.length > 120) {
      throw Object.assign(new Error('invalid title'), {code: 'invalid_title', status: 422});
    }
    payload.title = title;
  }
  if (choice?.noVideo === true) {
    payload.takes = [];
  } else if (Array.isArray(choice.takes)) {
    payload.takes = choice.takes;
  } else if (Array.isArray(card.takes) && card.takes.length) {
    payload.takes = card.takes;
  }
  return payload;
}

function findMatchingSelectionAsk(items, requestId) {
  if (!Array.isArray(items)) return null;
  return items.find(item =>
    item?.state === 'pending' &&
    ['inbox.submit', 'confirmStudioProjectSelection'].includes(item.op) &&
    Array.isArray(item.targets) &&
    item.targets.includes(requestId)
  ) || null;
}

async function readBackCard(ctx, requestId, signal) {
  try {
    const result = await ctx.run('inbox.list', {}, {signal});
    const items = result?.data?.items;
    if (Array.isArray(items)) {
      return items.find(item => item?.requestId === requestId) || null;
    }
  } catch { /* fall back to submitted state without claiming confirmed */ }
  return null;
}

export async function confirmSelection(ctx, card, choice) {
  if (!card?.requestId) {
    return {status: 'error', code: 'invalid_selection', title: '这条记录读不到', message: '请重新读取后再试。'};
  }
  if (card.cardState === 'expired') {
    return mapApprovalError({status: 410, code: 'expired'});
  }
  if (hasMissingMedia(card, choice)) {
    return mapApprovalError({status: 422, code: 'video_source_unavailable'});
  }
  const lockKey = `sel:${card.requestId}`;
  if (inFlight.has(lockKey)) return inFlight.get(lockKey);

  const task = (async () => {
    const savedKeyName = storageKey(card, choice);
    const idempotencyKey = readKey(savedKeyName);
    let payload;
    try {
      payload = buildSelectionPayload(card, choice);
    } catch (error) {
      if (error.code === 'invalid_title') {
        return {status: 'invalid', code: 'invalid_title', title: '请填写作品名称', message: '名称需要 1 到 120 个字。'};
      }
      return mapApprovalError(error);
    }

    const signal = ctx.signal;
    try {
      const response = await ctx.run('inbox.submit', payload, {key: idempotencyKey, signal, skipApproval: true});
      const data = response?.data || {};
      if (data.cardState === 'confirmed' && normalizeBinding(data)) {
        clearKey(savedKeyName);
        return {status: 'confirmed', requestId: card.requestId, card: data};
      }
      const updated = await readBackCard(ctx, card.requestId, signal);
      if (updated?.cardState === 'confirmed' && normalizeBinding(updated)) {
        clearKey(savedKeyName);
        return {status: 'confirmed', requestId: card.requestId, card: updated};
      }
      return {status: 'awaitingAck', requestId: card.requestId, card: updated || {...card, cardState: 'awaitingAck'}};
    } catch (error) {
      if (error?.status === 428 && error?.code === 'approval_required') {
        try {
          const list = await ctx.run('asks.list', {}, {signal});
          const pendingAsk = findMatchingSelectionAsk(list?.data?.items, card.requestId);
          if (!pendingAsk) {
            return {
              status: 'awaitingAck',
              code: 'approval_pending',
              requestId: card.requestId,
              title: '还差一次本机点头',
              message: '已记下这次选择，请在「等你点头」里重新读取后完成确认。',
            };
          }
          const decided = await ctx.run('asks.decide', {askId: pendingAsk.askId, decision: 'approve'}, {signal});
          const decisionData = decided?.data || {};
          if (decisionData.state === 'charge_unknown' && !decisionData.executionId) {
            return mapApprovalError({status: 409, code: 'charge_unknown'});
          }
          if (decisionData.state === 'rejected') {
            clearKey(savedKeyName);
            return {status: 'rejected', requestId: card.requestId, askId: pendingAsk.askId};
          }
          const updated = await readBackCard(ctx, card.requestId, signal);
          if (updated?.cardState === 'confirmed' && normalizeBinding(updated)) {
            clearKey(savedKeyName);
            return {status: 'confirmed', requestId: card.requestId, askId: pendingAsk.askId, card: updated};
          }
          return {
            status: 'awaitingAck',
            requestId: card.requestId,
            askId: pendingAsk.askId,
            card: updated || {...card, cardState: 'awaitingAck'},
          };
        } catch (nested) {
          return mapApprovalError(nested);
        }
      }
      if (error?.code === 'video_source_unavailable' || error?.status === 410 || error?.code === 'expired' || error?.code === 'video_selection_expired') {
        clearKey(savedKeyName);
      }
      return mapApprovalError(error);
    } finally {
      inFlight.delete(lockKey);
    }
  })();

  inFlight.set(lockKey, task);
  return task;
}

export async function decideAsk(ctx, askId, decision) {
  if (!askId || (decision !== 'approve' && decision !== 'reject')) {
    return {status: 'error', code: 'invalid_decision', title: '这次操作无效', message: '请重新读取后再试。'};
  }
  const lockKey = `ask:${askId}`;
  if (inFlight.has(lockKey)) return inFlight.get(lockKey);

  const task = (async () => {
    try {
      const response = await ctx.run('asks.decide', {askId, decision}, {signal: ctx.signal});
      const data = response?.data || {};
      const state = data.state || (decision === 'reject' ? 'rejected' : 'charge_unknown');
      return {status: state, askId, data};
    } catch (error) {
      return mapApprovalError(error);
    } finally {
      inFlight.delete(lockKey);
    }
  })();

  inFlight.set(lockKey, task);
  return task;
}

export function clearApprovalLocks() {
  inFlight.clear();
}

export async function reopenStudio() {
  try {
    const res = await fetch('/_studio/open', {
      method: 'POST',
      mode: 'same-origin',
      credentials: 'same-origin',
      headers: {Accept: 'application/json'},
    });
    return res.ok;
  } catch {
    return false;
  }
}

const cancelledError = () => Object.assign(new Error('已取消'), {code: 'cancelled', state: 'cancelled'});
const unknownChargeError = () => Object.assign(new Error('不知道做没做成，先看看'), {code: 'charge_unknown', state: 'error', status: 0});

function readQuoteNumbers(ask) {
  const cap = Number.isFinite(ask?.cap) ? ask.cap : null;
  const calls = Number.isSafeInteger(ask?.calls) ? ask.calls : null;
  return {cap, calls};
}

async function resolveCsrf(options) {
  if (typeof options.csrf === 'string' && options.csrf) return options.csrf;
  if (typeof options.getCsrf === 'function') {
    const token = await options.getCsrf();
    if (token) return token;
  }
  const response = await fetch('/api/bootstrap', {mode: 'same-origin', credentials: 'same-origin', headers: {Accept: 'application/json'}});
  const payload = await response.json().catch(() => null);
  return payload?.csrfToken || '';
}

async function postDecision(askId, decision, options) {
  const csrf = await resolveCsrf(options);
  const headers = {'Accept': 'application/json', 'Content-Type': 'application/json'};
  if (csrf) headers['X-Content-OS-CSRF'] = csrf;
  headers['Idempotency-Key'] = crypto.randomUUID();
  const response = await fetch('/api/desk/run/asks.decide', {
    method: 'POST',
    mode: 'same-origin',
    credentials: 'same-origin',
    headers,
    body: JSON.stringify({askId, decision}),
  });
  const payload = await response.json().catch(() => null);
  return {response, payload};
}

function cloneIfPossible(response) {
  if (response && typeof response.clone === 'function') {
    try { return response.clone(); } catch { return response; }
  }
  return response;
}

function openApprovalModal({askId, ask, send, idempotencyKey, options}) {
  ensureSignoffSheet();
  const trigger = document.activeElement;
  const dialog = document.createElement('dialog');
  dialog.className = 'home-askd desk-signoff';
  dialog.dataset.designId = 'home-approve-desk';
  dialog.dataset.designComponent = 'signoff';

  let currentAskId = askId;
  let currentAsk = ask || {};
  let mode = 'ready'; // ready | stale | denied | unknown | error
  let notice = null;
  let busy = false;
  let settled = false;
  let needsRefetch = false;

  return new Promise((resolve, reject) => {
    const finishResolve = value => {
      if (settled) return;
      settled = true;
      dialog.close();
      resolve(value);
    };
    const finishReject = error => {
      if (settled) return;
      settled = true;
      dialog.close();
      reject(error);
    };

    const paint = () => {
      const meta = describeOp(currentAsk?.op);
      const {cap, calls} = readQuoteNumbers(currentAsk);
      const frames = Number.isSafeInteger(currentAsk?.frames) ? currentAsk.frames : null;
      const viaLabel = typeof currentAsk?.via === 'string' && currentAsk.via.trim() ? currentAsk.via.trim() : '';
      const isQuota = currentAsk?.billing === 'quota';
      const title = meta.label;
      const costText = isQuota
        ? `用你的 ${viaLabel || '模型'} 额度，不另外扣钱`
        : cap === null
        ? '会花钱，多少现在算不出来'
        : cap > 0
        ? `最多 ${moneyText(cap)}，到上限会停下来再问你`
        : '不花钱';
      const workText = calls === null
        ? (meta.unknownWork || meta.label)
        : frames !== null && frames > 0 && viaLabel
        ? `用 ${viaLabel} 看 ${frames} 张图，约 ${calls} 次调用`
        : frames !== null && frames > 0
        ? `${meta.label}，看 ${frames} 张图，约 ${calls} 次调用`
        : calls > 0
        ? `${meta.label}，约 ${calls} 次调用`
        : meta.label;
      const effectText = frames !== null && frames > 0
        ? (viaLabel
          ? `发 ${frames} 张小图给 ${viaLabel} 看，原片不出这台电脑`
          : `发 ${frames} 张小图给模型看，原片不出这台电脑`)
        : meta.effect;
      const showWorkRow = !(frames !== null && frames > 0)
        && Boolean(workText)
        && workText !== meta.label
        && workText !== effectText
        && workText !== costText;
      const skippedList = Array.isArray(currentAsk?.skipped)
        ? currentAsk.skipped.filter(s => s && typeof s === 'object')
        : [];
      const skippedHtml = skippedList.length
        ? `<details class="ask-skipped">
            <summary class="ty-note">另外 ${skippedList.length} 段看不了，这次跳过</summary>
            <ul class="ty-note">${skippedList.map(s => {
              const name = s.title || s.assetId || '这段';
              const why = s.message || s.reason || '暂时看不了';
              return `<li>${escHtml(name)}：${escHtml(why)}</li>`;
            }).join('')}</ul>
          </details>`
        : '';
      const noticeHtml = notice
        ? `<p class="notice is-${escHtml(notice.tone)} ty-note" role="alert">${escHtml(notice.text)}</p>`
        : '';
      const actionsHtml = mode === 'denied'
        ? `<button type="button" class="btn ty-body" data-cancel>关闭</button>
           <button type="button" class="btn btn--pri ty-row-title" data-reopen ${busy ? 'disabled' : ''}>重新打开</button>`
        : mode === 'unknown'
        ? `<button type="button" class="btn ty-body" data-cancel>关闭</button>
           <button type="button" class="btn btn--pri ty-row-title" data-reload ${busy ? 'disabled' : ''}>重新读取</button>`
        : `<button type="button" class="btn ty-body" data-cancel ${busy ? 'disabled' : ''}>先不</button>
           <button type="button" class="btn btn--pri ty-row-title" data-start ${busy ? 'disabled' : ''}>就这么办</button>`;

      dialog.setAttribute('aria-label', title);
      dialog.innerHTML = `<div class="by">${SPARK_ICON}<small class="ty-note">等你点头</small></div>
        <h2 class="sec-title ty-secondary-page-title">${escHtml(title)}</h2>
        <dl class="fx">
          <div><dt><small class="ty-note">会动</small></dt><dd class="ty-body">${escHtml(effectText)}</dd></div>
          <div><dt><small class="ty-note">要花</small></dt><dd class="ty-body">${escHtml(costText)}</dd></div>
          ${showWorkRow ? `<div><dt><small class="ty-note">要做</small></dt><dd class="ty-body">${escHtml(workText)}</dd></div>` : ''}
        </dl>
        ${skippedHtml}
        ${noticeHtml}
        <div class="acts">${actionsHtml}</div>`;

      dialog.querySelector('[data-cancel]')?.addEventListener('click', async () => {
        if (busy || settled) return;
        if (mode === 'unknown') {
          finishReject(unknownChargeError());
          return;
        }
        if (mode === 'denied') {
          finishReject(cancelledError());
          return;
        }
        busy = true;
        dialog.querySelectorAll('button').forEach(b => { b.disabled = true; });
        try {
          await postDecision(currentAskId, 'reject', options);
        } catch { /* best-effort reject on cancel */ }
        finishReject(cancelledError());
      });

      dialog.querySelector('[data-reopen]')?.addEventListener('click', async () => {
        if (busy || settled) return;
        busy = true;
        dialog.querySelectorAll('button').forEach(b => { b.disabled = true; });
        const ok = await reopenStudio();
        notice = ok
          ? {tone: 'ok', text: '已在新标签页打开，请在那里确认。'}
          : {tone: 'warn', text: '没能打开，请从本机制作台重新进入。'};
        busy = false;
        if (!settled) paint();
      });

      dialog.querySelector('[data-reload]')?.addEventListener('click', () => {
        if (settled) return;
        const onReload = options.onReload;
        finishReject(unknownChargeError());
        if (typeof onReload === 'function') onReload();
        else if (typeof location !== 'undefined' && typeof location.reload === 'function') location.reload();
      });

      dialog.querySelector('[data-start]')?.addEventListener('click', async () => {
        if (busy || settled) return;
        busy = true;
        dialog.querySelectorAll('button').forEach(b => { b.disabled = true; });
        try {
          if (needsRefetch) {
            const refreshed = await send(idempotencyKey);
            if (refreshed.status === 428) {
              const body = await refreshed.clone().json().catch(() => null);
              currentAskId = body?.askId || currentAskId;
              currentAsk = body?.ask || currentAsk;
              needsRefetch = false;
              mode = 'stale';
              notice = {tone: 'warn', text: '内容或价钱变了'};
              busy = false;
              paint();
              return;
            }
            finishResolve(refreshed);
            return;
          }

          const {response: decideRes, payload: decidePayload} = await postDecision(currentAskId, 'approve', options);
          if (decideRes.status === 403) {
            mode = 'denied';
            notice = {tone: 'cut', text: '要从制作台打开的页面里点'};
            busy = false;
            paint();
            return;
          }
          if (decideRes.status === 409) {
            const nextAskId = decidePayload?.askId ?? decidePayload?.data?.askId;
            const nextAsk = decidePayload?.ask ?? decidePayload?.data?.ask;
            if (nextAskId) currentAskId = nextAskId;
            if (nextAsk) currentAsk = nextAsk;
            needsRefetch = !nextAskId;
            mode = 'stale';
            notice = {tone: 'warn', text: '内容或价钱变了'};
            busy = false;
            paint();
            return;
          }
          if (!decideRes.ok || decidePayload?.ok === false) {
            mode = 'error';
            notice = {tone: 'warn', text: '没能确认，请重新读取后再试。'};
            busy = false;
            paint();
            return;
          }

          let retryRes;
          try {
            retryRes = await send(idempotencyKey);
          } catch {
            mode = 'unknown';
            notice = {tone: 'warn', text: '不知道做没做成，先看看'};
            busy = false;
            paint();
            return;
          }
          if (retryRes.status >= 500) {
            mode = 'unknown';
            notice = {tone: 'warn', text: '不知道做没做成，先看看'};
            busy = false;
            paint();
            return;
          }
          if (retryRes.status === 428 || retryRes.status === 409) {
            const retryPayload = await retryRes.clone().json().catch(() => null);
            const nextAskId = retryPayload?.askId ?? retryPayload?.data?.askId;
            const nextAsk = retryPayload?.ask ?? retryPayload?.data?.ask;
            if (nextAskId || nextAsk) {
              if (nextAskId) currentAskId = nextAskId;
              if (nextAsk) currentAsk = nextAsk;
              needsRefetch = !nextAskId;
              mode = 'stale';
              notice = {tone: 'warn', text: '内容或价钱变了'};
              busy = false;
              paint();
              return;
            }
          }
          finishResolve(retryRes);
        } catch {
          mode = 'error';
          notice = {tone: 'warn', text: '没能确认，请重新读取后再试。'};
          busy = false;
          if (!settled) paint();
        }
      });
    };

    dialog.addEventListener('cancel', event => {
      event.preventDefault();
      if (busy || settled) return;
      if (mode === 'unknown') {
        finishReject(unknownChargeError());
      } else if (mode === 'denied') {
        finishReject(cancelledError());
      } else {
        dialog.querySelector('[data-cancel]')?.click();
      }
    });
    dialog.addEventListener('click', event => {
      if (isOutsideDialog(dialog, event) && !busy) dialog.querySelector('[data-cancel]')?.click();
    });
    dialog.addEventListener('close', () => {
      dialog.remove();
      if (trigger?.isConnected) trigger.focus({preventScroll: true});
      if (!settled) {
        settled = true;
        reject(mode === 'unknown' ? unknownChargeError() : cancelledError());
      }
    }, {once: true});

    document.body.append(dialog);
    paint();
    dialog.returnValue = '';
    dialog.showModal();
  });
}

export async function withApproval(send, options = {}) {
  const idempotencyKey = options.key || crypto.randomUUID();
  const response = await send(idempotencyKey);
  if (response?.status !== 428) return response;

  const payload = await response.clone().json().catch(() => null);
  const askId = payload?.askId;
  if (!askId) return response;

  if (typeof document === 'undefined' || typeof HTMLDialogElement === 'undefined') {
    throw Object.assign(new Error('请回制作台确认'), {status: 428, code: 'approval_required'});
  }

  const lockKey = `modal:${askId}`;
  if (inFlight.has(lockKey)) {
    const shared = await inFlight.get(lockKey);
    return cloneIfPossible(shared);
  }

  const task = openApprovalModal({
    askId,
    ask: payload.ask || {},
    send,
    idempotencyKey,
    options,
  });
  inFlight.set(lockKey, task);
  try {
    return await task;
  } finally {
    inFlight.delete(lockKey);
  }
}

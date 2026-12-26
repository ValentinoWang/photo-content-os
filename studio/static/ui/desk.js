import {flowSteps, formatTime, glyph} from '/review-common.js';
import {reopenStudio, withApproval} from '/ui/approval.js';
export {formatTime};
export {reopenStudio};

export function withFrameWidth(src, width = 320) {
  const raw = String(src || '');
  if (!raw || !raw.startsWith('/api/footage/frame/') || /[?&]w=/.test(raw)) return raw;
  return `${raw}${raw.includes('?') ? '&' : '?'}w=${width}`;
}

const screens = new Set('home inbox projects files mend shots cut edit film script board plan relay direct library music settings'.split(' '));
const extensions = new Set(('home-asks settings-device settings-places inbox-archive inbox-target ' +
  'inbox-tiers inbox-long inbox-ask inbox-put inbox-cut library-said library-where settings-speech ' +
  'inbox-rename inbox-copies files-storage library-tags library-segments library-topics direct-film film-submit relay-open relay-first').split(' '));
const escape = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const messages = {
  timeout:'等了太久，没读到结果', invalid:'服务返回的内容读不到', error:'这次没读到，请再试一次',
  denied:'请先在这台电脑上允许访问', expired:'这一页放太久了', offline:'制作台停了。填过的都还在，重新打开就接着用。',
  upstream:'策划台连不上，这台电脑上的功能照常', conflict:'内容有变化，请重新读取后再试',
  loading:'读取中', empty:'还没有内容', filtered:'没有符合条件的结果',
};

const HAS_HAN = /[\u4e00-\u9fff]/;
const UNSAFE_TOLD = /~\/|\\|Traceback|Error|Exception|(?<![A-Za-z0-9._-])\/[A-Za-z0-9._-]+\/|[A-Za-z]:\/|(?<![A-Za-z0-9._-])\/(?:Users|Volumes|home|var|tmp|private|etc|opt|usr|bin|sbin|lib|root|Applications|Library|System|dev|proc|sys)(?![A-Za-z0-9._-])|[A-Za-z]+_[A-Za-z0-9_]+/i;

function cleanTold(value) {
  if (typeof value !== 'string') return '';
  const text = value.trim();
  if (!text || text.length > 120 || !HAS_HAN.test(text) || UNSAFE_TOLD.test(text)) return '';
  return text;
}

export function toldOr(error, fallback) {
  return typeof error?.told === 'string' && error.told.trim() ? error.told : fallback;
}

function failure(state, status = 0, code = state, told = '') {
  return Object.assign(new Error(messages[state]), {state, status, code, told});
}

let csrf = '';
let operations = new Map();
export function configureDesk(token, catalog) {
  if (!token || !Array.isArray(catalog) || catalog.some(item => typeof item?.op !== 'string')) {
    throw failure('invalid');
  }
  csrf = token;
  operations = new Map(catalog.map(spec => [spec.op, spec]));
}

export async function request(path, {timeout = 15000, key, revision, skipApproval = false, keepalive = false, ...options} = {}) {
  const method = String(options.method || 'GET').toUpperCase();
  const isWrite = method !== 'GET' && method !== 'HEAD';
  const bodyIsObject = options.body != null && typeof options.body !== 'string';
  const serializedBody = bodyIsObject ? JSON.stringify(options.body) : options.body;
  const bodyVersion = bodyIsObject ? (options.body.expectedRevision ?? options.body.revision ?? revision) : revision;
  const baseKey = key ?? (bodyIsObject ? options.body.key : undefined);

  const sendOnce = async idemKey => {
    const controller = new AbortController();
    const abort = () => controller.abort();
    options.signal?.throwIfAborted();
    options.signal?.addEventListener('abort', abort, {once:true});
    const timer = setTimeout(abort, timeout);
    try {
      const headers = new Headers(options.headers);
      headers.set('Accept', 'application/json');
      if (isWrite) {
        headers.set('X-Content-OS-CSRF', csrf);
        headers.set('Idempotency-Key', idemKey);
        if (bodyVersion != null) headers.set('X-Project-Revision', String(bodyVersion));
      }
      if (bodyIsObject) headers.set('Content-Type', 'application/json');
      return await fetch(path, {...options, ...(keepalive ? {keepalive: true} : {}), body: serializedBody, mode:'same-origin', credentials:'same-origin',
        headers, signal:controller.signal});
    } catch (error) {
      if (options.signal?.aborted) throw options.signal.reason;
      if (controller.signal.aborted) throw failure('timeout');
      throw failure('offline');
    } finally {
      clearTimeout(timer);
      options.signal?.removeEventListener('abort', abort);
    }
  };

  try {
    const useApproval = isWrite && !skipApproval && !path.endsWith('/asks.decide');
    const response = useApproval
      ? await withApproval(sendOnce, {csrf, key: baseKey})
      : await sendOnce(baseKey ?? crypto.randomUUID());
    const payload = await response.json().catch(error => {
      if (options.signal?.aborted) throw error;
      if (response.ok) throw failure('invalid', response.status);
      return null;
    });
    if (!response.ok || payload?.ok === false) {
      const code = payload?.error?.code;
      const status = response.status;
      const told = cleanTold(payload?.error?.message);
      if (status === 403) {
        if (code === 'browser_required' || code === 'denied') {
          throw failure('expired', status, code, told);
        }
        if (code === 'outside_allowed') {
          throw failure('error', status, code, told);
        }
        const error = failure('denied', status, code, told);
        if (code === 'folder_denied') error.folder = payload.error;
        throw error;
      }
      if (status === 409) {
        const conflict = failure('conflict', status, code, told);
        if (payload?.error?.runId) conflict.runId = payload.error.runId;
        if (payload?.error?.phase) conflict.phase = payload.error.phase;
        throw conflict;
      }
      if (['agent_unavailable','device_offline','upstream_unavailable'].includes(code)) {
        throw failure('upstream', status, code, told);
      }
      if (status === 503 && (!code || code === 'offline')) throw failure('offline', status, code, told);
      throw failure('error', status, code, told);
    }
    if (payload?.ok !== true) throw failure('invalid', response.status);
    return payload;
  } catch (error) {
    if (options.signal?.aborted) throw options.signal.reason;
    if (error?.state === 'cancelled' || error?.code === 'cancelled') {
      throw Object.assign(error, {state: 'cancelled', told: ''});
    }
    if (error?.state) {
      if (typeof error.told !== 'string') error.told = '';
      throw error;
    }
    throw failure('offline');
  }
}

// B01 accepts the registered input directly. Keep old strict request bodies unchanged.
export async function run(op, args = {}, options = {}) {
  if (!operations.has(op) || !/^[\w][\w.-]*$/.test(op)) throw failure('denied',403);
  const key = args.key ?? options.key ?? crypto.randomUUID();
  const revision = args.revision ?? options.revision;
  const body = {...args, revision, key};
  const result = await request(`/api/desk/run/${op}`, {...options, method:'POST', body, key, revision});
  return {data:result.data ?? result, state:result.state ?? 'ready'};
}

export function go(screen, ctx = {}) {
  if (!screens.has(screen)) throw failure('denied',403);
  const params = new URLSearchParams({view:screen});
  for (const name of ['projectId','jobId','draftKey','tab','play']) {
    if (ctx[name] != null) params.set(name, ctx[name]);
  }
  const key = draftKey(screen, ctx);
  if (ctx.returnTo || ctx.draft) saveDraft(key, ctx);
  location.hash = params.toString();
}

const draftKey = (screen, ctx) => JSON.stringify(['desk',screen,ctx.projectId,ctx.jobId,ctx.draftKey]);
function saveDraft(key, {draft,returnTo}) {
  const previous = JSON.parse(sessionStorage.getItem(key) || '{}');
  sessionStorage.setItem(key, JSON.stringify({draft:draft ?? previous.draft,returnTo:returnTo ?? previous.returnTo}));
}

const pageCopy = {
  home:['没有等你的事。新拍的素材拖进整理台，就从那里开始','去整理台','等你的事没读到，作品照常能打开'],
  inbox:['没有新素材。把文件夹拖进来，先扫一遍，不动原来的文件','选文件夹','新素材没读到，原来的文件没有动'],
  projects:['还没有项目。选一个素材文件夹，或者先写脚本','新建作品','项目没读到'],
  files:['这个项目还没有素材','去整理台导入','素材没读到，归档里的原片没有动'],
  mend:['没有要修的','看全部素材','要修的没读到'],
  shots:['还没挑过。先看要看多少段、花多少钱，再开始','开始挑','镜头没读到，挑过的结果还在'],
  cut:['先定好精选，再来排','去挑镜头','粗剪没读到，上一次存的还在'],
  edit:['还没有草稿','出草稿','工程没读到，没有改动任何文件'],
  film:['还没有成片。精修完导出，会自己出现在这里','去精修','成片没读到，文件还在作品里'],
  script:['还没有稿子','写第一版','稿子没读到，上一版还在'],
  relay:['策划台还没交稿过来','去策划台','交来的稿子没读到，策划台那边不受影响'],
  direct:['还没有分镜','写分镜','直出的进度没读到，做好的镜头还在'],
  library:['还没有归档的素材','去整理台','素材没读到，归档的原片没有动。硬盘没插也能搜'],
  music:['还没有歌。粘贴分享链接就能收进来','粘贴链接','音乐没读到，收过的歌还在'],
  settings:[null,null,'这一项没读到，别的设置照常能改'],
};

const expiredCopy = {
  idle: ['这一页放太久了', '重新打开就能接着用，填过的都还在', 'reopen', '重新打开'],
  opened: ['已经在新标签页打开，这一页也能接着用', '', 'continue', '接着用'],
  failed: ['没能打开', '请从电脑上的制作台图标重新进', 'reopen', '再试一次'],
};

export function stateBlock(state, options = {}) {
  const [empty, next, unreadable] = pageCopy[options.screen] || [];
  const {title, detail, filter, lastSuccess, seconds=0, stoppable, action, label} = options;
  const loading = state === 'loading';
  const icon = {denied:'lock',expired:'lock',empty:'inbox',filtered:'split',offline:'link',loading:'wave'}[state] || 'alert';
  const description = state === 'filtered' ? `没有符合“${filter}”的结果` :
    loading && seconds >= 4 ? `还在读，已经 ${seconds} 秒` : title || (state==='empty' && empty) ||
      (state==='error' && unreadable) || messages[state] || messages.error;
  const detailText = detail === undefined && state === 'expired' ? expiredCopy.idle[1] : detail;
  const buttons = {
    loading:stoppable ? ['stop','停下'] : [], filtered:['clear','清掉条件'],
    empty:[action || 'continue',label || next], denied:[action || 'settings',label || '设置与诊断'],
    expired:[action || expiredCopy.idle[2], label || expiredCopy.idle[3]],
    offline:[], upstream:[],
  };
  const [verb, text] = buttons[state] || [action || 'retry', label || '再试一次'];
  const skeleton = loading ? '<div class="desk-skeleton" aria-hidden="true"><i></i><i></i><i></i></div>' : '';
  return `<div class="desk-state" data-design-state="${escape(state)}" role="${icon==='alert'?'alert':'status'}">
    ${skeleton}${glyph(icon)}<strong class="ty-body">${escape(description)}</strong>
    ${detailText ? `<p class="ty-note">${escape(detailText)}</p>` : ''}
    ${lastSuccess ? `<p class="ty-note">这是 ${escape(lastSuccess)} 读到的</p>` : ''}
    ${text ? `<button type="button" class="btn" data-state-action="${escape(verb)}">${escape(text)}</button>` : ''}
  </div>`;
}

export function bindExpired(host, onResume, onPhase, initialPhase = 'idle') {
  let busy = false;
  const paint = phase => {
    const [title, detail, action, label] = expiredCopy[phase] || expiredCopy.idle;
    host.innerHTML = stateBlock('expired', {title, detail, action, label});
    onPhase?.(phase);
    const button = host.querySelector('[data-state-action]');
    if (!button) return;
    if (action === 'continue') {
      button.onclick = () => onResume?.();
      return;
    }
    button.onclick = async () => {
      if (busy) return;
      busy = true;
      button.disabled = true;
      const ok = await reopenStudio();
      busy = false;
      paint(ok ? 'opened' : 'failed');
    };
  };
  paint(initialPhase);
  return paint;
}

export const stepbar = steps => flowSteps(steps.map(s => ({...s,title:escape(s.title),note:escape(s.note)})));
export const actionbar = actions => `<div class="desk-actions">${actions.map(({action,label,disabled,primary}) =>
  `<button type="button" class="btn${primary?' btn--pri':''}" data-action="${escape(action)}"${disabled?' disabled':''}>${escape(label)}</button>`).join('')}</div>`;
export const asklist = items => `<section class="desk-asks" data-design-component="asklist">
  <h2 class="sec-title ty-section-title">等你点头 <small>${items.length} 件</small></h2>
  <div>${items.map(({title,note,askId,cover}) => `<article>
    ${cover && /^\/(?![\\/])/.test(cover) ? `<img alt="" src="${escape(cover)}">` : ''}
    <div><strong class="ty-row-title">${escape(title)}</strong><p class="ty-note">${escape(note)}</p></div>
    <button type="button" class="btn" data-ask="${escape(askId)}">看看</button></article>`).join('')}</div></section>`;

export function openDialog(dialog, trigger = document.activeElement) {
  dialog.returnValue = '';
  dialog.addEventListener('close', () => {
    if (trigger?.isConnected) trigger.focus({preventScroll:true});
  }, {once:true});
  dialog.showModal();
  return dialog;
}

function overlay(kind, {title, body, trigger, onClose} = {}) {
  const dialog = document.createElement('dialog');
  dialog.className = `desk-${kind}`;
  dialog.setAttribute('aria-label', title);
  dialog.innerHTML = `<header><h2 class="sec-title ty-section-title">${escape(title)}</h2>
    <button type="button" autofocus class="icon-button" aria-label="关闭">×</button></header><div></div>`;
  dialog.querySelector('button').onclick = () => dialog.close();
  dialog.lastElementChild.append(body ?? '');
  document.body.append(dialog);
  dialog.addEventListener('close', () => {
    dialog.remove();
    onClose?.(dialog.returnValue);
  }, {once:true});
  return openDialog(dialog, trigger);
}
export const sheet = options => overlay('sheet', options);
export const signoff = options => overlay('signoff', options);

// Missing scripts on older Studio servers resolve to the index document.
// Never hide a broken module or a failed request behind an empty legacy page.
async function pageModule(name, signal) {
  const path = `/pages/${name}.js`;
  const deadline = AbortSignal.timeout(15000);
  let response;
  try {
    response = await fetch(path, {signal:AbortSignal.any([signal,deadline])});
  } catch (error) {
    signal.throwIfAborted();
    throw failure(deadline.aborted ? 'timeout' : 'offline');
  }
  if (response.status === 404 || (response.ok && response.headers.get('content-type')?.startsWith('text/html'))) return null;
  if (!response.ok) throw failure(response.status===403?'denied':'error', response.status);
  if (deadline.aborted) throw failure('timeout');
  const module = await import(path);
  if (typeof module.mount !== 'function') throw failure('invalid');
  return module;
}

export async function mountSlots(ctx) {
  const knownRoots = new Map();
  if (ctx.root?.querySelectorAll) {
    for (const el of ctx.root.querySelectorAll('[data-slot]')) {
      const slotName = el.dataset.slot;
      if (slotName && !knownRoots.has(slotName)) knownRoots.set(slotName, el);
    }
  }
  const libraryRoot = ctx.libraryRoot || ctx.root;
  const mounted = new Set();
  const seen = new Set();

  async function mountOne(name, module, root) {
    if (mounted.has(name) || ctx.signal?.aborted) return;
    try {
      const extension = await pageModule(module, ctx.signal);
      ctx.signal?.throwIfAborted();
      if (!extension) return;
      if (root.querySelector('[data-slot-error]')) root.replaceChildren();
      const cleanup = await extension.mount({...ctx, root, slot: name, libraryRoot});
      mounted.add(name);
      ctx.onDispose(cleanup);
    } catch (error) {
      if (ctx.signal?.aborted) return;
      root.innerHTML = stateBlock('error', {
        screen: ctx.screen,
        title: '这一块没读到',
        action: 'retry',
        label: '再试一次',
      });
      const wrap = root.firstElementChild;
      if (wrap) wrap.dataset.slotError = module;
      const btn = root.querySelector('[data-state-action]');
      if (btn) {
        btn.onclick = () => {
          btn.disabled = true;
          mountOne(name, module, root);
        };
      }
    }
  }

  for (const {slots=[]} of operations.values()) {
    for (const {screen,name,module} of slots) {
      if (ctx.screen !== screen || !extensions.has(module) || !module.startsWith(screen+'-') || seen.has(name)) continue;
      seen.add(name);
      const root = knownRoots.get(name)
        ?? (ctx.root?.querySelectorAll
          ? [...ctx.root.querySelectorAll('[data-slot]')].find(el => el.dataset.slot === name)
          : undefined);
      if (!root) continue;
      await mountOne(name, module, root);
    }
  }
}

export function delayedLoading(host, signal, cancel) {
  const start = performance.now();
  const indicator = document.createElement('div');
  function paint() {
    if (!indicator.isConnected) host.append(indicator);
    indicator.innerHTML = stateBlock('loading',{seconds:Math.floor((performance.now()-start)/1000),stoppable:!!cancel});
    if (cancel) indicator.querySelector('button').onclick = cancel;
  }
  const delay = setTimeout(paint,300);
  const interval = setInterval(() => { if (performance.now()-start >= 4000) paint(); },1000);
  function stop() {
    clearInterval(interval);
    clearTimeout(delay);
    signal.removeEventListener('abort',stop);
    indicator.remove();
  }
  signal.addEventListener('abort',stop,{once:true});
  return stop;
}

// Use an adjacent status region so rereads cannot erase form edits or the last good result.
export function mountPage(screen, context) {
  const controller = new AbortController();
  const {signal} = controller;
  const cleanups = [];
  const handle = {state:'loading',dispose() {
    if (signal.aborted) return;
    controller.abort();
    for (const release of cleanups.reverse()) release();
  }};
  function onDispose(value) {
    const release = typeof value === 'function' ? value : value?.dispose?.bind(value);
    if (!release) return;
    if (signal.aborted) release();
    else cleanups.push(release);
  }
  const {status, fallback, onFailure} = context;
  status.replaceChildren();
  const block = (state,options) => stateBlock(state,{screen,...options});
  const saved = new WeakMap();
  async function read(host, load, paint, options = {}) {
    const prior = saved.get(host);
    prior?.controller.abort();
    host.replaceChildren();
    const current = {controller:new AbortController(),time:prior?.time};
    saved.set(host,current);
    const combined = AbortSignal.any([signal,current.controller.signal]);
    const stop = delayedLoading(host, combined, options.stoppable ? () => current.controller.abort() : null);
    try {
      const data = await load(combined);
      if (combined.aborted) return;
      stop();
      await paint(data);
      current.time = formatTime(Date.now(),{hour:'2-digit',minute:'2-digit'});
      return data;
    } catch (error) {
      if (combined.aborted) return;
      stop();
      const state = error.state || 'error';
      if (state === 'offline' || state === 'expired') return onFailure(error);
      const extra = error.code === 'outside_allowed' && error.told && !options.title ? {title: error.told} : {};
      host.innerHTML = block(state, {...options, ...extra, lastSuccess:current.time});
      const button = host.querySelector('[data-state-action]');
      if (button) button.onclick = state==='denied' ? options.allow || (() => go('settings')) :
        () => read(host,load,paint,options);
    }
  }
  handle.ready = (async () => {
    const stop = delayedLoading(status,signal);
    try {
      const page = screens.has(screen) ? await pageModule(screen,signal) : null;
      signal.throwIfAborted();
      if (!page) {
        stop();
        handle.state = 'legacy';
        return await fallback();
      }
      if (context.activate?.() === false) {
        stop();
        return;
      }
      const {projectId,jobId} = context;
      const source = operations.has('shell.context')
        ? (await run('shell.context',{projectId,jobId},{signal})).data
        : {projectId,revision:context.revision};
      signal.throwIfAborted();
      const key = draftKey(screen,context);
      const restored = JSON.parse(sessionStorage.getItem(key) || '{}');
      const draft = context.draft ?? restored.draft ?? {};
      const returnTo = context.returnTo ?? restored.returnTo;
      const save = () => saveDraft(key,{draft,returnTo});
      window.addEventListener('pagehide',save,{signal});
      onDispose(save);
      const scopedRun = async (op,args,options) => {
        try {
          return await run(op,args,{revision:source.revision,...options,
            signal:options?.signal ? AbortSignal.any([signal,options.signal]) : signal});
        } catch (error) {
          if (!signal.aborted && (error.state === 'offline' || error.state === 'expired')) onFailure(error);
          throw error;
        }
      };
      const ctx = {...context, ...source, screen, draft, returnTo, signal, onDispose, read, stateBlock:block,
        go:(target,params) => go(target,{projectId,...params}),
        showJob:jobId => scopedRun('jobs.show',{jobId}),
        stopJob:jobId => scopedRun('jobs.stop',{jobId}),
        catalog:[...operations.values()], run:scopedRun,
        poll(fn,ms) {
          const timer = setInterval(fn,ms);
          onDispose(() => clearInterval(timer));
          return () => clearInterval(timer);
        }};
      const mounted = await page.mount(ctx);
      onDispose(mounted);
      signal.throwIfAborted();
      stop();
      await mountSlots(ctx);
      signal.throwIfAborted();
      handle.state = mounted?.state ?? 'ready';
      handle.data = mounted?.data;
    } catch (error) {
      if (signal.aborted) return;
      stop();
      handle.state = error.state || (error.name==='TypeError' && !navigator.onLine ? 'offline':'error');
      onFailure(error);
    }
  })();
  return handle;
}

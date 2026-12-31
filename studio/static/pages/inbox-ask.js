import {mountSayline} from '/ui/sayline.js';
import {stateBlock as defaultStateBlock} from '/ui/desk.js';
import {ensureStyles as ensureHeadStyles} from '/ui/workframe.js';

const VIDEO_EXTS = new Set(['mov', 'mp4', 'm4v', 'mkv', 'avi', 'webm']);

const ICONS = {
  check: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>',
  play: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13l11-6.5z"/></svg>',
  search: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>',
};

const CSS = `
.inbox-ask-page{display:grid;gap:14px;min-width:0;color:var(--ink);font-family:var(--f-ui);overflow-wrap:anywhere}
.inbox-ask-page [hidden]{display:none!important}
.inbox-ask-page :is(h1,h2,h3,p,ul,li){margin:0;padding:0}
.inbox-ask-page ul{list-style:none}
.inbox-ask-page button{font-family:inherit;color:inherit;background:none;border:0;padding:0;cursor:pointer;text-align:left}
.inbox-ask-page button:disabled{cursor:not-allowed;opacity:.6}
.inbox-ask-page :focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.inbox-ask-page .ic{width:18px;height:18px;flex:0 0 auto;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.inbox-ask-page .wf-head{margin:0 0 6px}
.inbox-ask-page .inbox-ask-offbar{padding:10px 14px;border-radius:12px;background:var(--warn-bg);color:var(--ink-2)}
.inbox-ask-page .inbox-ask-say{min-width:0}
.inbox-ask-page .qgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(max(208px,calc((100% - 56px)/5)),1fr));gap:12px;min-width:0}
.inbox-ask-page .qc{display:flex;flex-direction:column;gap:8px;min-width:0;padding:8px 8px 10px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-card)}
.inbox-ask-page .qc.done{box-shadow:var(--shadow-card),inset 0 0 0 1.5px var(--ok-line)}
.inbox-ask-page .qp{position:relative;display:block;min-width:0}
.inbox-ask-page .qi{position:relative;display:block;width:100%;aspect-ratio:16/10;border-radius:8px;overflow:hidden;background:var(--raise)}
.inbox-ask-page .qi img{display:block;width:100%;height:100%;object-fit:cover}
.inbox-ask-page .qi.grp{display:grid;grid-template-columns:2fr 1fr;grid-template-rows:1fr 1fr;gap:2px}
.inbox-ask-page .qi.grp>span{position:relative;display:block;min-width:0;min-height:0;overflow:hidden;background:var(--raise)}
.inbox-ask-page .qi.grp>span:first-child{grid-row:1/3}
.inbox-ask-page .qi.grp>span:nth-child(2):nth-last-child(1){grid-row:1/3}
.inbox-ask-page .qi.is-broken,.inbox-ask-page .qi.grp>span.is-broken{display:grid;place-items:center;background:var(--raise)}
.inbox-ask-page .qimg-err{padding:4px 8px;color:var(--ink-3);text-align:center}
.inbox-ask-page .zoom{position:absolute;right:4px;bottom:4px;display:grid;place-items:center;width:20px;height:20px;border-radius:50%;background:var(--media-scrim);color:var(--on-ac)}
.inbox-ask-page .zoom .ic{width:11px;height:11px;stroke-width:2.4}
.inbox-ask-page .qn{position:absolute;left:6px;top:6px;pointer-events:none;display:grid;place-items:center;min-width:24px;height:24px;padding:0 7px;border-radius:99px;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-btn)}
.inbox-ask-page .qn .ic{width:13px;height:13px;stroke-width:2.4}
.inbox-ask-page .qc.done .qn{background:var(--ok-bg);color:var(--ok-ink)}
.inbox-ask-page .cnt{position:absolute;right:6px;bottom:6px;pointer-events:none;padding:2px 7px;border-radius:6px;background:var(--media-scrim);color:var(--on-ac)}
.inbox-ask-page .qt{display:grid;gap:2px;padding:0 4px;min-width:0}
.inbox-ask-page .qt>.ty-row-title{color:var(--ink)}
.inbox-ask-page .qw{display:flex;align-items:baseline;gap:8px;min-width:0}
.inbox-ask-page .qw>:first-child{flex:1;min-width:0;color:var(--ink-3)}
.inbox-ask-page .opt{min-height:34px;padding:4px 10px;border:1px solid var(--rule-2);border-radius:99px;background:var(--panel);color:var(--ink-2);line-height:1.2;text-align:center}
.inbox-ask-page .opt[data-custom-ans]{max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.inbox-ask-page .opt[data-dash]{border-style:dashed;border-color:var(--ink-4)}
.inbox-ask-page .opt[aria-pressed=true]{border:1px solid var(--ac-soft);border-style:solid;background:var(--ac-soft);color:var(--on-ac)}
@media (hover:hover){.inbox-ask-page .opt:not(:disabled):not([aria-pressed=true]):hover{border-color:var(--ac-2);color:var(--ink)}}
.inbox-ask-page .opt.other{flex:none;min-height:0;padding:0 2px;border:0;border-radius:6px;background:none;color:var(--ac-soft);white-space:nowrap}
.inbox-ask-page .opt.other[aria-pressed=true]{padding:1px 8px;border:0;border-radius:99px;background:var(--ac-soft);color:var(--on-ac)}
@media (hover:hover){.inbox-ask-page .opt.other:not(:disabled):not([aria-pressed=true]):hover{border:0;color:var(--ac-soft);text-decoration:underline;text-underline-offset:3px}}
.inbox-ask-page .opts{display:flex;flex-wrap:wrap;gap:4px;margin-top:auto;padding:0 2px}
.inbox-ask-page .qerr{grid-column:1/-1;display:flex;align-items:center;gap:8px;margin:2px 0 0;padding:6px 4px 0;border-top:1px solid var(--warn-line)}
.inbox-ask-page .qerr>span{flex:1;min-width:0;color:var(--warn-ink)}
.inbox-ask-page .qerr .btn{min-height:32px;padding:4px 8px;border-color:transparent;background:none;box-shadow:none;color:var(--ac-soft);white-space:nowrap}
@media (hover:hover){.inbox-ask-page .qerr .btn:not(:disabled):hover{background:var(--raise);color:var(--ac-soft)}}
.inbox-ask-page .dock{position:sticky;bottom:14px;z-index:5;display:flex;align-items:center;gap:8px;margin-top:6px;padding:10px 12px 10px 20px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-float),inset 0 0 0 1px var(--rule)}
.inbox-ask-page .dock>div{flex:1;min-width:0}
.inbox-ask-page .dock .ty-row-title{color:var(--ink)}
.inbox-ask-page .dock .ty-note{margin-top:1px;color:var(--ink-3)}
.inbox-ask-page .dock .btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:42px;padding:9px 16px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--panel);color:var(--ink-2);box-shadow:var(--shadow-btn);white-space:nowrap;text-align:center}
.inbox-ask-page .dock .btn.pri{border-color:var(--ac-soft);background:var(--ac-soft);color:var(--on-ac);padding:9px 20px}
.inbox-ask-page .dock .btn:disabled,.inbox-ask-page .dock .btn.pri:disabled{opacity:1;border-color:var(--rule);background:var(--panel-2);color:var(--ink-3)}
@media (hover:hover){
  .inbox-ask-page .dock .btn:not(:disabled):hover{border-color:var(--ac-2);background:var(--panel-2);color:var(--ink)}
  .inbox-ask-page .dock .btn.pri:not(:disabled):hover{border-color:var(--ac-hover);background:var(--ac-hover);color:var(--on-ac)}
}
.inbox-ask-page .inbox-ask-state{padding:12px 0}
.inbox-ask-page .inbox-ask-skel{display:grid;grid-template-columns:repeat(auto-fill,minmax(max(208px,calc((100% - 56px)/5)),1fr));gap:12px}
.inbox-ask-page .inbox-ask-skel li{display:grid;gap:8px;padding:8px 8px 12px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-card)}
.inbox-ask-page .inbox-ask-skel i{display:block;border-radius:8px;background:var(--raise)}
.inbox-ask-page .inbox-ask-skel i.sk-img{aspect-ratio:16/10}
.inbox-ask-page .inbox-ask-skel i.sk-t{height:16px;width:78%}
.inbox-ask-page .inbox-ask-skel i.sk-s{height:12px;width:54%}
.inbox-ask-page .inbox-ask-skel i.sk-b{height:34px;width:68%;border-radius:99px}
@media (max-width:760px){
  .inbox-ask-page .wf-head{margin-bottom:2px}
  .inbox-ask-page .qgrid,.inbox-ask-page .inbox-ask-skel{grid-template-columns:minmax(0,1fr);gap:10px}
  .inbox-ask-page .qc{display:grid;grid-template-columns:112px minmax(0,1fr);gap:6px 12px;padding:8px}
  .inbox-ask-page .qp{grid-row:1/3;display:flex;width:112px}
  .inbox-ask-page .qi{aspect-ratio:auto;height:100%;min-height:76px}
  .inbox-ask-page .qt,.inbox-ask-page .opts{padding:0}
  .inbox-ask-page .qt{gap:0}
  .inbox-ask-page .qw{align-items:center}
  .inbox-ask-page .opt{min-height:40px;padding:6px 12px}
  .inbox-ask-page .opt.other{position:relative;min-height:0;display:inline-flex;align-items:center;margin:0;padding:0 4px}
  .inbox-ask-page .opt.other::after{content:"";position:absolute;left:0;right:0;top:-18px;bottom:-7px}
  .inbox-ask-page .opts{margin-top:2px}
  .inbox-ask-page .dock{flex-wrap:wrap;bottom:66px;gap:8px;padding:10px;border-radius:20px}
  .inbox-ask-page .dock>div{flex:1 1 100%;padding:0 4px}
  .inbox-ask-page .dock .btn{flex:1;min-height:42px;padding:8px 10px}
  .inbox-ask-page:has(.sayl.asking) .inbox-ask-offbar{order:-1}
  .inbox-ask-page:has(.sayl.asking) .wf-head{order:0}
  .inbox-ask-page:has(.sayl.asking) .inbox-ask-say{order:1}
  .inbox-ask-page:has(.sayl.asking) .inbox-ask-state{order:2}
  .inbox-ask-page:has(.sayl.asking) .dock{order:3;position:relative;bottom:auto;margin-top:0}
  .inbox-ask-page:has(.sayl.asking) .qgrid{order:4}
}
`;

let sharedSheet = null;
let styleUsers = 0;

function acquireStyles() {
  if (!sharedSheet) {
    sharedSheet = new CSSStyleSheet();
    sharedSheet.replaceSync(CSS);
  }
  if (styleUsers === 0 && !document.adoptedStyleSheets.includes(sharedSheet)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sharedSheet];
  }
  styleUsers += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    styleUsers = Math.max(0, styleUsers - 1);
    if (styleUsers === 0 && sharedSheet) {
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

function qKey(q) {
  return String(q?.id ?? q?.no ?? '');
}

function isAnswered(q) {
  return q?.answer != null && String(q.answer).trim() !== '';
}

function isVideoExt(ext) {
  return VIDEO_EXTS.has(String(ext || '').replace(/^\./, '').toLowerCase());
}

function frameUrl(raw, width) {
  if (typeof raw !== 'string' || !raw.trim()) return '';
  const url = raw.trim();
  if (/^data:image\//.test(url)) return url;
  if (/[?&]w=\d+/.test(url)) return url.replace(/([?&]w=)\d+/, `$1${width}`);
  return `${url}${url.includes('?') ? '&' : '?'}w=${width}`;
}

function formatExtraCost(value) {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return '';
  const formatted = Number.isInteger(value)
    ? String(value)
    : value.toFixed(2).replace(/\.?0+$/, '');
  return `起名约 ${formatted} 元`;
}

function otherPrefix(q) {
  if (q.kind === 'day') return `${q.no} 在`;
  return `${q.no} 是`;
}

function isConflictError(error) {
  return Boolean(error && (error.status === 409 || error.state === 'conflict' || error.code === 'conflict' || error.code === 'stale_revision'));
}

function asArrayOptions(q) {
  const out = [];
  const raw = Array.isArray(q?.options) ? q.options : [];
  for (const item of raw) {
    const val = String(item ?? '').trim();
    if (val && !out.includes(val)) out.push(val);
  }
  const def = q?.defaultOption == null ? '' : String(q.defaultOption).trim();
  if (def && !out.includes(def)) out.unshift(def);
  return out;
}

function toPeekItem(q, desk) {
  const frames = Array.isArray(q.frames) ? q.frames : [];
  const meta = q.meta || {};
  const ext = String(meta.ext || '').toLowerCase();
  const aid = Array.isArray(q.assetIds) && q.assetIds[0] ? String(q.assetIds[0]) : qKey(q);
  return {
    assetId: aid,
    title: q.ask || q.shortName || `第 ${q.no} 个问题`,
    fileName: '',
    facts: q.why || '',
    frame: frames[0] || '',
    kind: isVideoExt(ext) ? 'video' : 'photo',
    ext,
    capturedAt: meta.date || '',
    place: meta.place || '',
    event: meta.event || '',
    scene: meta.scene || '',
    tags: Array.isArray(meta.tags) ? meta.tags : [],
    clipUrl: desk?.scanId && aid ? `/api/footage/clip/${encodeURIComponent(desk.scanId)}/${encodeURIComponent(aid)}` : '',
    questionNo: q.no,
    questionId: qKey(q),
    options: asArrayOptions(q),
  };
}

function makeImageErrorNode() {
  const span = el('span', 'qimg-err ty-label', '这张读不出来');
  return span;
}

function makeBrokenHost(host) {
  host.classList.add('is-broken');
  host.replaceChildren(makeImageErrorNode());
}

export function mount(ctx = {}) {
  const {root, signal} = ctx;
  if (!root) throw new TypeError('inbox-ask mount requires ctx.root');

  const releaseStyles = acquireStyles();
  ensureHeadStyles();
  const panel = el('section', 'bp inbox-ask-page');
  panel.dataset.panel = 'ask';
  panel.dataset.of = 'ask';

  // Offline banner (kept visible above content in offline state without clearing user text)
  const offbar = el('p', 'ty-note inbox-ask-offbar', '制作台停了。填过的都还在，重新打开就接着用。');
  offbar.setAttribute('role', 'alert');
  offbar.hidden = true;

  // Header (inbox-title-ask)
  const header = el('header', 'wf-head');
  header.dataset.designId = 'inbox-title-ask';
  header.dataset.designComponent = 'screen-head';

  const headLeft = el('div');
  const crumb = el('small', 'wf-crumb ty-note');
  const backBtn = el('button', 'ty-note');
  backBtn.type = 'button';
  backBtn.setAttribute('data-hub', '');
  backBtn.textContent = '整理台';
  crumb.append(backBtn);

  const titleEl = el('h1', 'ty-page-title', '0 个要你说几句');
  headLeft.append(crumb, titleEl);

  const acts = el('div', 'wf-acts');
  const seg = el('div', 'wf-seg3 lsw');
  seg.setAttribute('role', 'group');
  seg.setAttribute('aria-label', '换一条');

  const segBtns = {};
  for (const [lane, label] of [['ask', '说几句'], ['put', '入库'], ['cut', '建议删']]) {
    const b = el('button', 'ty-body');
    b.type = 'button';
    b.dataset.lane = lane;
    b.setAttribute('aria-pressed', lane === 'ask' ? 'true' : 'false');
    const txt = el('span', '', `${label} `);
    const num = el('span', '', '0');
    num.dataset.n = lane;
    b.append(txt, num);
    seg.append(b);
    segBtns[lane] = {btn: b, labelNode: txt, countNode: num};
  }
  acts.append(seg);
  header.append(headLeft, acts);

  // Sticky sayline container
  const sayHost = el('div', 'inbox-ask-say');

  // State block host (loading / empty / error / denied)
  const stateHost = el('div', 'inbox-ask-state');
  stateHost.hidden = true;

  // Question card grid (inbox-ask)
  const grid = el('ul', 'qgrid');
  grid.dataset.designId = 'inbox-ask';
  grid.dataset.designComponent = 'askcard';

  // Dual-state dock (inbox-bar-ask & inbox-bar-ask-done)
  const todoDock = el('div', 'dock');
  todoDock.dataset.designId = 'inbox-bar-ask';
  todoDock.dataset.designComponent = 'actionbar';
  todoDock.setAttribute('data-todo', '');
  const todoText = el('div');
  const todoTitle = el('p', 'ty-row-title');
  todoTitle.append('0 个问题，答了 ');
  const todoAnsCount = el('span', '', '0');
  todoAnsCount.setAttribute('data-askn', '');
  todoTitle.append(todoAnsCount, ' 个');
  const todoSub = el('p', 'ty-note', '没答的按虚线那个来，以后能改');
  todoText.append(todoTitle, todoSub);
  const restBtn = el('button', 'btn ty-body', '剩下的都按 AI 的');
  restBtn.type = 'button';
  restBtn.setAttribute('data-askrest', '');
  const doneBtn = el('button', 'btn ty-body pri', '好了，下一步');
  doneBtn.type = 'button';
  doneBtn.setAttribute('data-askdone', '');
  todoDock.append(todoText, restBtn, doneBtn);

  const doneDock = el('div', 'dock');
  doneDock.dataset.designId = 'inbox-bar-ask-done';
  doneDock.dataset.designComponent = 'actionbar';
  doneDock.setAttribute('data-done', '');
  doneDock.hidden = true;
  const doneText = el('div');
  doneText.append(
    el('p', 'ty-row-title', '说完了，去看一眼就能入库'),
    el('p', 'ty-note', '改主意了就点「再改改」'),
  );
  const againBtn = el('button', 'btn ty-body', '再改改');
  againBtn.type = 'button';
  againBtn.setAttribute('data-askagain', '');
  const goPutBtn = el('button', 'btn ty-body pri', '去看一眼');
  goPutBtn.type = 'button';
  goPutBtn.dataset.lane = 'put';
  doneDock.append(doneText, againBtn, goPutBtn);

  panel.append(offbar, header, sayHost, stateHost, grid, todoDock, doneDock);
  root.append(panel);

  // Runtime state
  let desk = null;
  let viewState = 'idle';
  let activePeek = null;
  let dockBusy = false;
  let disposed = false;
  const pendingCards = new Set();
  const cardErrors = new Map();
  const stateBlockFn = typeof ctx.stateBlock === 'function'
    ? (st, opts) => ctx.stateBlock(st, opts)
    : (st, opts) => defaultStateBlock(st, {screen: 'inbox', ...opts});

  function notify(msg) {
    if (!msg) return;
    ctx.onNotice?.(msg);
  }

  function navigateHub() {
    if (typeof ctx.onHub === 'function') return ctx.onHub();
    if (typeof ctx.go === 'function') ctx.go('inbox');
  }

  function navigateLane(lane) {
    if (lane === 'ask') return;
    ctx.onLane?.(lane);
  }

  function emitDesk(nextDesk) {
    if (!nextDesk) return;
    desk = nextDesk;
    ctx.onDesk?.(nextDesk);
  }

  async function refreshDesk() {
    const scanId = desk?.scanId || ctx.scanId;
    const planId = desk?.planId || ctx.planId;
    if (typeof ctx.run === 'function' && (planId || scanId)) {
      const res = await ctx.run('footage.desk', {
        ...(scanId ? {scanId} : {}),
        ...(planId ? {planId} : {}),
      });
      if (disposed) return null;
      const next = res?.data?.desk || res?.data || res;
      if (next && typeof next === 'object') applyDesk(next);
      return next;
    }
    return desk;
  }

  function circledNo(n) {
    const num = Number(n);
    if (Number.isInteger(num) && num >= 1 && num <= 20) {
      return String.fromCharCode(0x2460 + num - 1);
    }
    return `(${n})`;
  }

  function formatAskFieldName(rawName, q) {
    const text = String(rawName || '').trim();
    if (!q) return text;
    const prefix = `${q.no} `;
    if (text.startsWith(prefix)) {
      return `${circledNo(q.no)} ${text.slice(prefix.length)}`;
    }
    return text;
  }

  function findQuestionByKey(key) {
    const questions = Array.isArray(desk?.questions) ? desk.questions : [];
    const target = String(key);
    return questions.find(q => qKey(q) === target || String(q.no) === target) || null;
  }

  function mapTellProposal(rawData) {
    const data = rawData?.data || rawData || {};
    const rawFields = Array.isArray(data.fields) ? data.fields : [];
    const questions = Array.isArray(desk?.questions) ? desk.questions : [];
    const explicitKeys = new Set(
      rawFields
        .filter(rf => !(rf.fixed || rf.key === 'rest'))
        .map(rf => String(rf.key)),
    );
    const restCount = questions.filter(
      qq => !isAnswered(qq) && !explicitKeys.has(qKey(qq)) && !explicitKeys.has(String(qq.no)),
    ).length;
    const fields = rawFields.map(f => {
      const q = findQuestionByKey(f.key);
      const isFixed = Boolean(f.fixed || f.key === 'rest');
      const opts = q ? asArrayOptions(q) : (Array.isArray(f.options) ? f.options : undefined);
      const isSelect = !isFixed && Array.isArray(opts) && (q?.kind === 'day' || q?.kind === 'date' || f.kind === 'select');
      const answered = q ? isAnswered(q) : false;
      const guess = q?.defaultOption || f.guess || (!isFixed && f.from != null ? String(f.from) : '');
      const was = isFixed
        ? (f.from !== undefined ? f.from : f.was)
        : (answered ? String(q.answer) : '');
      const summary = isFixed
        ? () => (restCount > 0 ? `其余 ${restCount} 个按虚线那个来` : '其余都已经答过了')
        : q
          ? value => `${circledNo(q.no)} 是「${Array.isArray(value) ? value.join('、') : value}」`
          : undefined;
      return {
        key: f.key,
        name: isFixed ? (f.name || f.key) : formatAskFieldName(f.name || q?.shortName || f.key, q),
        value: f.to !== undefined ? f.to : f.value,
        was,
        fixed: isFixed,
        kind: isFixed ? 'fixed' : isSelect ? 'select' : 'text',
        options: isSelect ? opts : undefined,
        guess,
        summary,
        show: true,
        removeLabel: f.removeLabel || '先不认',
      };
    });
    const unheard = Array.isArray(data.unheard) ? data.unheard.filter(Boolean) : [];
    const leftover = Array.isArray(data.leftover) ? data.leftover.filter(Boolean) : [];
    const miss = unheard.length
      ? unheard
      : (leftover.length ? [`没听懂：${leftover.join('、')}`] : []);
    return {fields, miss, note: data.note};
  }

  const sayline = mountSayline(sayHost, {
    scope: 'ask',
    designId: 'inbox-say',
    sticky: true,
    dockSelector: '.dock:not([hidden])',
    onNotice: notify,
    onTell: async (text, info) => {
      if (typeof ctx.run !== 'function') return {fields: [], miss: ['暂时没连上制作台']};
      const res = await ctx.run('footage.tell', {
        scope: 'ask',
        targetRef: desk?.planId || '',
        text,
        revision: desk?.revision,
      }, {signal: info.signal});
      return mapTellProposal(res?.data ?? res);
    },
    onApply: async (changes, info) => {
      const res = await ctx.run('footage.tell.apply', {
        scope: 'ask',
        targetRef: desk?.planId || '',
        fields: changes.map(c => ({key: c.key, to: c.value})),
        expectedRevision: desk?.revision,
        revision: desk?.revision,
      });
      const data = res?.data ?? res ?? {};
      const nextDesk = data.desk || (await refreshDesk());
      if (data.desk) applyDesk(nextDesk);
      const summary = changes.map(c => c.summary).join('；');
      return {undoToken: data.undoToken ?? null, summary};
    },
    onUndo: async undoToken => {
      await ctx.run('footage.tell.undo', {undoToken});
      await refreshDesk();
    },
    onConflict: async () => {
      notify('内容有变化，原话还在框里');
      try {
        await refreshDesk();
      } catch {
        // Keep sayline textarea and conflict notice intact if refresh also fails.
      }
    },
  });

  function renderHeaderAndDock() {
    const counts = desk?.counts || {};
    const askCount = Number.isFinite(counts.ask) ? counts.ask : 0;
    const putCount = Number.isFinite(counts.put) ? counts.put : 0;
    const cutCount = Number.isFinite(counts.cut) ? counts.cut : 0;
    const cutLabel = desk?.cutMode === 'skip' ? '不拷的' : '建议删';

    const questions = Array.isArray(desk?.questions) ? desk.questions : [];
    const answeredCount = Number.isFinite(counts.said)
      ? counts.said
      : questions.filter(isAnswered).length;
    const isDone = desk?.lanes?.ask === 'done' || desk?.askComplete === true || askCount === 0;

    if (askCount === 0 && questions.length > 0) {
      titleEl.textContent = '都说完了';
    } else {
      titleEl.textContent = `${askCount} 个要你说几句`;
    }
    segBtns.ask.countNode.textContent = String(askCount);
    segBtns.put.countNode.textContent = String(putCount);
    segBtns.cut.labelNode.textContent = `${cutLabel} `;
    segBtns.cut.countNode.textContent = String(cutCount);

    todoTitle.replaceChildren('' + questions.length + ' 个问题，答了 ');
    todoAnsCount.textContent = String(answeredCount);
    todoTitle.append(todoAnsCount, ' 个');

    const extraCost = formatExtraCost(desk?.naming?.askExtraCost);
    todoSub.textContent = extraCost ? `没答的按虚线那个来，以后能改。${extraCost}` : '没答的按虚线那个来，以后能改';

    panel.classList.toggle('fin', isDone);

    const showDocks = viewState === 'idle' && questions.length > 0;
    const isOffline = viewState === 'offline';
    todoDock.hidden = !(showDocks || (isOffline && desk && questions.length > 0)) || isDone;
    doneDock.hidden = !(showDocks || (isOffline && desk && questions.length > 0)) || !isDone;

    const saylineAsking = Boolean(sayHost.querySelector('.sayl.asking'));
    const disableDock = dockBusy || isOffline || saylineAsking;
    restBtn.disabled = disableDock;
    doneBtn.disabled = disableDock;
    againBtn.disabled = disableDock;
    goPutBtn.disabled = isOffline || saylineAsking;
  }

  function buildSkeleton() {
    const skel = el('ul', 'inbox-ask-skel');
    skel.setAttribute('aria-hidden', 'true');
    for (let i = 0; i < 6; i += 1) {
      const li = el('li');
      li.append(el('i', 'sk-img'), el('i', 'sk-t'), el('i', 'sk-s'), el('i', 'sk-b'));
      skel.append(li);
    }
    return skel;
  }

  function renderStateBlock(state, opts = {}) {
    stateHost.replaceChildren();
    if (state === 'loading') {
      const wrap = document.createElement('div');
      wrap.innerHTML = stateBlockFn('loading', {
        title: opts.title || '正在读取要你说几句的问题',
        detail: opts.detail || '读完自动出来，不用等',
        stoppable: opts.stoppable,
      });
      stateHost.append(wrap, buildSkeleton());
    } else if (state === 'empty') {
      const wrap = document.createElement('div');
      wrap.innerHTML = stateBlockFn('empty', {
        title: opts.title || '没有要你说几句的问题',
        detail: opts.detail || '这批素材都起好名字了，可以直接去看一眼入库',
        action: 'put',
        label: opts.label || '去看一眼',
      });
      stateHost.append(wrap);
    } else if (state === 'error') {
      const wrap = document.createElement('div');
      wrap.innerHTML = stateBlockFn('error', {
        title: opts.title || '问题没读到，原来的文件没有动',
        detail: opts.detail || '再试一次就行，别的页面照常能打开',
        lastSuccess: opts.lastSuccess,
      });
      stateHost.append(wrap);
    } else if (state === 'denied') {
      const wrap = document.createElement('div');
      wrap.innerHTML = stateBlockFn('denied', {
        title: opts.title || '这个文件夹不让读',
        detail: opts.detail || '打开权限以后，再回来接着答',
        label: opts.label || '去打开',
      });
      stateHost.append(wrap);
    }

    const actionBtn = stateHost.querySelector('[data-state-action]');
    if (actionBtn) {
      actionBtn.addEventListener('click', () => {
        if (typeof opts.onAction === 'function') return opts.onAction();
        if (state === 'empty') return navigateLane('put');
        if (state === 'denied') return ctx.go?.('settings');
        if (state === 'error') {
          refreshDesk().catch(() => setViewState('error'));
        }
      });
    }
  }

  function buildMediaButton(q) {
    const frames = Array.isArray(q.frames) ? q.frames : [];
    const ext = String(q.meta?.ext || '').toLowerCase();
    const isCollage = frames.length > 1;
    const isGroup = isCollage || Number(q.fileCount) > 1;
    const btn = el('button', `qi${isCollage ? ' grp' : ''}`);
    btn.type = 'button';
    btn.setAttribute('aria-label', isGroup ? `放大看这 ${q.fileCount || frames.length} 个` : `放大看第 ${q.no} 个`);
    btn.setAttribute('data-peek', '');

    if (!frames.length) {
      makeBrokenHost(btn);
      return btn;
    }

    if (frames.length === 1) {
      const src = frameUrl(frames[0], 640);
      if (!src) {
        makeBrokenHost(btn);
        return btn;
      }
      const img = document.createElement('img');
      img.src = src;
      img.alt = '';
      img.loading = 'lazy';
      img.addEventListener('error', () => makeBrokenHost(btn), {once: true});
      const zoom = el('span', 'zoom');
      zoom.innerHTML = isVideoExt(ext) ? ICONS.play : ICONS.search;
      btn.append(img, zoom);
      return btn;
    }

    for (const raw of frames.slice(0, 3)) {
      const cell = el('span');
      const src = frameUrl(raw, 320);
      if (!src) {
        makeBrokenHost(cell);
      } else {
        const img = document.createElement('img');
        img.src = src;
        img.alt = '';
        img.loading = 'lazy';
        img.addEventListener('error', () => makeBrokenHost(cell), {once: true});
        cell.append(img);
      }
      btn.append(cell);
    }
    return btn;
  }

  function buildCard(q) {
    const key = qKey(q);
    const answered = isAnswered(q);
    const busy = pendingCards.has(key);
    const errInfo = cardErrors.get(key);
    const options = asArrayOptions(q);
    const defOpt = q.defaultOption == null ? '' : String(q.defaultOption).trim();
    const isOffline = viewState === 'offline';

    const li = el('li', `qc${answered ? ' done' : ''}`);
    li.dataset.q = String(q.no);
    li.dataset.qid = key;
    li.dataset.kind = String(q.kind || 'name');
    if (defOpt) li.dataset.first = defOpt;
    if (q.shortName) li.dataset.short = q.shortName;
    if (q.fileCount != null) li.dataset.nfiles = String(q.fileCount);

    const qp = el('span', 'qp');
    const picBtn = buildMediaButton(q);
    picBtn.addEventListener('click', () => openQuestionPeek(q, picBtn));
    qp.append(picBtn);

    const badge = el('span', 'qn ty-label');
    badge.setAttribute('aria-hidden', 'true');
    if (answered) {
      badge.innerHTML = ICONS.check;
      badge.dataset.checked = '1';
    } else {
      badge.textContent = String(q.no);
    }
    qp.append(badge);

    if ((Array.isArray(q.frames) && q.frames.length > 1) || Number(q.fileCount) > 1) {
      const cnt = el('span', 'cnt ty-label', `${Number(q.fileCount) || q.frames.length} 个`);
      cnt.setAttribute('aria-hidden', 'true');
      qp.append(cnt);
    }

    const qt = el('div', 'qt');
    qt.append(el('p', 'ty-row-title', q.ask || q.shortName || `第 ${q.no} 个问题`));
    const qw = el('p', 'qw');
    qw.append(el('span', 'ty-note', q.why || ''));
    const ansText = answered ? String(q.answer).trim() : '';
    const hasCustomAnswer = answered && !options.includes(ansText);
    const otherBtn = el('button', 'opt other ty-note', '说别的');
    otherBtn.type = 'button';
    otherBtn.setAttribute('aria-pressed', 'false');
    otherBtn.setAttribute('data-other', '');
    otherBtn.disabled = isOffline;
    otherBtn.addEventListener('click', () => focusOtherPrefix(q));
    qw.append(otherBtn);
    qt.append(qw);

    const optsWrap = el('div', 'opts');
    if (hasCustomAnswer) {
      const customBtn = el('button', 'opt ty-body', ansText);
      customBtn.type = 'button';
      customBtn.dataset.customAns = '';
      customBtn.dataset.ans = ansText;
      customBtn.title = ansText;
      customBtn.setAttribute('aria-pressed', 'true');
      customBtn.disabled = busy || isOffline;
      customBtn.addEventListener('click', () => focusOtherPrefix(q));
      optsWrap.append(customBtn);
    }
    for (const opt of options) {
      const b = el('button', 'opt ty-body', opt);
      b.type = 'button';
      b.dataset.ans = opt;
      if (opt === defOpt) b.setAttribute('data-dash', '');
      b.setAttribute('aria-pressed', answered && ansText === opt ? 'true' : 'false');
      b.disabled = busy || isOffline;
      b.addEventListener('click', () => submitAnswer(q, opt));
      optsWrap.append(b);
    }

    li.append(qp, qt, optsWrap);

    if (errInfo) {
      const errP = el('p', 'qerr');
      errP.setAttribute('role', 'status');
      errP.append(el('span', 'ty-note', errInfo.message));
      const retryBtn = el('button', 'btn ty-note bare sm', '再点一次');
      retryBtn.type = 'button';
      retryBtn.setAttribute('data-qretry', '');
      retryBtn.disabled = busy || isOffline;
      retryBtn.addEventListener('click', () => submitAnswer(q, errInfo.attempted));
      errP.append(retryBtn);
      li.append(errP);
    }

    return li;
  }

  function renderGrid() {
    const questions = Array.isArray(desk?.questions) ? desk.questions : [];
    grid.replaceChildren(...questions.map(buildCard));
  }

  function focusOtherPrefix(q) {
    const prefix = otherPrefix(q);
    const current = sayline.getText().trim();
    let next = prefix;
    if (current && !current.includes(prefix)) {
      next = `${current}，${prefix}`;
    } else if (current) {
      next = current;
    }
    sayline.setText(next);
    sayline.textarea.dispatchEvent(new Event('input', {bubbles: true}));
    sayline.textarea.scrollIntoView?.({block: 'nearest'});
    sayline.textarea.focus();
    const len = sayline.textarea.value.length;
    try {
      sayline.textarea.setSelectionRange(len, len);
    } catch {}
  }

  async function submitAnswer(q, choice) {
    if (viewState === 'offline') return;
    const key = qKey(q);
    if (pendingCards.has(key)) return;
    const prevAnswer = isAnswered(q) ? String(q.answer) : '';
    pendingCards.add(key);
    cardErrors.delete(key);
    renderGrid();

    try {
      const res = await ctx.run('footage.desk.answer', {
        scanId: desk?.scanId,
        planId: desk?.planId,
        action: 'set',
        answers: {[key]: choice},
        expectedRevision: desk?.revision,
      });
      pendingCards.delete(key);
      if (disposed) return;
      const next = res?.data?.desk || res?.data || res;
      if (next && typeof next === 'object' && Array.isArray(next.questions)) {
        applyDesk(next);
      } else {
        await refreshDesk();
      }
      notify(`记下了：${choice}`);
    } catch (error) {
      pendingCards.delete(key);
      if (disposed) return;
      if (isConflictError(error)) {
        cardErrors.set(key, {
          attempted: choice,
          message: '内容刚有变化，已刷新，再点一次试试',
        });
        try {
          await refreshDesk();
        } catch {
          renderGrid();
        }
        return;
      }
      const fallback = prevAnswer ? `没存上，「${prevAnswer}」还选着` : '没存上，再点一次试试';
      cardErrors.set(key, {attempted: choice, message: fallback});
      renderGrid();
    }
  }

  async function runDockAction(action, {navigateOnSuccess = false} = {}) {
    if (dockBusy || viewState === 'offline' || !desk) return;
    dockBusy = true;
    renderHeaderAndDock();

    try {
      const res = await ctx.run('footage.desk.answer', {
        scanId: desk.scanId,
        planId: desk.planId,
        action,
        expectedRevision: desk.revision,
      });
      dockBusy = false;
      if (disposed) return;
      const next = res?.data?.desk || res?.data || res;
      if (next && typeof next === 'object' && Array.isArray(next.questions)) {
        applyDesk(next);
      } else {
        await refreshDesk();
      }
      if (navigateOnSuccess) {
        navigateLane('put');
      } else if (action === 'fill_rest') {
        notify('剩下的都按 AI 的填好了');
      } else if (action === 'reopen') {
        notify('可以继续改了');
      }
    } catch (error) {
      dockBusy = false;
      if (disposed) return;
      if (isConflictError(error)) {
        notify('内容刚有变化，已帮你刷新');
        try {
          await refreshDesk();
        } catch {
          renderHeaderAndDock();
        }
        return;
      }
      notify('这次没存上，请再试一次');
      renderHeaderAndDock();
    }
  }

  function openQuestionPeek(q) {
    const assetId = (Array.isArray(q?.assetIds) && q.assetIds[0]) ? String(q.assetIds[0]) : qKey(q);
    if (!assetId || typeof ctx.openPeek !== 'function') return null;
    if (activePeek) {
      activePeek.close?.();
      activePeek = null;
    }
    activePeek = ctx.openPeek({assetId}) || null;
    return activePeek;
  }

  function setViewState(nextState, opts = {}) {
    const wasOffline = viewState === 'offline';
    viewState = nextState || 'idle';
    const isOffline = viewState === 'offline';
    offbar.hidden = !isOffline;
    if (isOffline) {
      sayline.setState('offline');
    } else if (wasOffline) {
      sayline.setState('idle');
    }

    if (viewState === 'idle') {
      const questions = Array.isArray(desk?.questions) ? desk.questions : [];
      if (!desk) {
        stateHost.hidden = false;
        grid.hidden = true;
        renderStateBlock('loading', opts);
      } else if (!questions.length) {
        stateHost.hidden = false;
        grid.hidden = true;
        renderStateBlock('empty', opts);
      } else {
        stateHost.hidden = true;
        stateHost.replaceChildren();
        grid.hidden = false;
        renderGrid();
      }
    } else if (isOffline) {
      stateHost.hidden = true;
      stateHost.replaceChildren();
      const questions = Array.isArray(desk?.questions) ? desk.questions : [];
      grid.hidden = !questions.length;
      if (questions.length) renderGrid();
    } else {
      stateHost.hidden = false;
      grid.hidden = true;
      renderStateBlock(viewState, opts);
    }
    renderHeaderAndDock();
  }

  function applyDesk(nextDesk) {
    if (!nextDesk || typeof nextDesk !== 'object') return;
    emitDesk(nextDesk);
    setViewState('idle');
  }

  const onInboxDesk = event => {
    const detail = event?.detail;
    if (!detail) return;
    if (detail.state && detail.state !== 'ready' && detail.state !== 'idle') {
      if (detail.desk) emitDesk(detail.desk);
      setViewState(detail.state, detail.stateOptions || {});
      return;
    }
    const nextDesk = detail.desk || (Array.isArray(detail.questions) ? detail : null);
    if (nextDesk) applyDesk(nextDesk);
  };

  backBtn.addEventListener('click', navigateHub, {signal});
  seg.addEventListener('click', event => {
    const btn = event.target.closest('button[data-lane]');
    if (!btn) return;
    navigateLane(btn.dataset.lane);
  }, {signal});
  restBtn.addEventListener('click', () => runDockAction('fill_rest'), {signal});
  doneBtn.addEventListener('click', () => runDockAction('complete', {navigateOnSuccess: true}), {signal});
  againBtn.addEventListener('click', () => runDockAction('reopen'), {signal});
  goPutBtn.addEventListener('click', () => navigateLane('put'), {signal});
  root.addEventListener('inbox:desk', onInboxDesk, {signal});

  // Initial render
  const initialDesk = ctx.desk || null;
  if (initialDesk) {
    applyDesk(initialDesk);
  } else {
    setViewState('loading');
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    if (activePeek) {
      activePeek.close?.();
      activePeek = null;
    }
    sayline.destroy();
    panel.remove();
    releaseStyles();
  }

  return {
    el: panel,
    sayline,
    setState: setViewState,
    update: applyDesk,
    dispose,
  };
}

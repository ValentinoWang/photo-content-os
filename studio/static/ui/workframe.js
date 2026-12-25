/* Shared header, five-step bar and sticky bottom dock for shots, cut and edit screens. */

const STYLES = `
.wf-head{display:flex;align-items:flex-end;justify-content:space-between;gap:12px 16px;width:100%;max-width:100%;min-width:0;margin:0 0 20px;color:var(--ink);font-family:var(--f-ui)}
.wf-head>div:first-child{flex:1 1 auto;min-width:0}
.wf-head h1{margin:0;color:var(--ink);overflow-wrap:anywhere}
.wf-crumb{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:0 0 4px;color:var(--ink-3)}
.wf-head .wf-crumb button{border:0;background:none;padding:7px 0;margin:-7px 0;color:var(--ac-soft);font:inherit;line-height:inherit;cursor:pointer}
.wf-crumb span[aria-hidden]{color:var(--ink-3)}
.wf-acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px;flex:0 0 auto}
.wf-seg3{display:inline-flex;gap:2px;padding:3px;border-radius:12px;background:var(--raise)}
.wf-head .wf-seg3 button{border:0;background:none;min-height:32px;padding:5px 12px;border-radius:9px;color:var(--ink-3);white-space:nowrap;text-align:center;cursor:pointer;font-family:inherit;line-height:var(--ty-body-lh)}
.wf-head .wf-seg3 button[aria-pressed=true]{background:var(--panel);color:var(--ink);box-shadow:var(--shadow-btn)}
.wf-vw .wf-ic{width:16px;height:16px;flex:none;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.wf-steps{list-style:none;display:flex;gap:4px;width:100%;max-width:100%;min-width:0;margin:0 0 22px;padding:6px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-card);font-family:var(--f-ui)}
.wf-steps li{flex:1 1 0;min-width:0}
.wf-steps button{display:flex;align-items:center;gap:10px;width:100%;min-width:0;min-height:54px;padding:7px 8px;border:0;background:none;border-radius:11px;text-align:left;color:var(--ink);cursor:pointer;font-family:inherit}
.wf-im{position:relative;flex:0 0 52px;height:36px;border-radius:7px;overflow:hidden;background:var(--raise);display:grid;place-items:center;color:var(--ink-3)}
.wf-im img{width:100%;height:100%;object-fit:cover;display:block}
.wf-im.wf-num{flex-basis:30px;height:30px;border-radius:50%;background:none;box-shadow:inset 0 0 0 1.5px var(--rule-2);color:var(--ink-3)}
.wf-tx{display:grid;min-width:0}
.wf-tx>span{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;overflow:hidden;word-break:break-word}
.wf-tx .ty-note{color:var(--ink-3)}
.wf-steps .wf-todo .wf-tx>span:first-child{color:var(--ink-3)}
.wf-steps .wf-unreadable .wf-tx .ty-note{color:var(--warn)}
.wf-steps .wf-unreadable .wf-im.wf-num{box-shadow:inset 0 0 0 1.5px var(--warn-line);color:var(--warn);background:var(--warn-bg)}
.wf-steps .wf-done .wf-im:after{content:"";position:absolute;right:3px;bottom:3px;width:14px;height:14px;border-radius:50%;background:var(--ac)}
.wf-steps .wf-done .wf-im:before{content:"";position:absolute;right:8px;bottom:7px;width:3px;height:6px;border:solid var(--on-ac);border-width:0 1.6px 1.6px 0;transform:rotate(45deg);z-index:1}
.wf-steps .wf-done .wf-im.wf-num{box-shadow:none;background:var(--ac)}
.wf-steps .wf-done .wf-im.wf-num .ty-label{visibility:hidden}
.wf-steps .wf-done .wf-im.wf-num:after{display:none}
.wf-steps .wf-done .wf-im.wf-num:before{right:12px;bottom:10px;width:5px;height:10px;border-width:0 2px 2px 0}
.wf-steps .wf-cur button{background:var(--ac-bg)}
.wf-steps .wf-cur .wf-tx>span:first-child{color:var(--ink)}
.wf-steps .wf-cur .wf-im{box-shadow:0 0 0 2px var(--ac)}
.wf-steps .wf-cur .wf-im.wf-num{background:var(--panel)}
.wf-steps .wf-cur .wf-im.wf-num .ty-label,.wf-steps .wf-cur .wf-tx .ty-note{color:var(--ac-soft)}
.wf-steps .wf-skel{opacity:.65}
.wf-steps .wf-skel .wf-tx i{display:block;height:12px;width:64%;border-radius:var(--r-sm);background:var(--raise)}
.wf-bars{display:flex;align-items:center;gap:2px;width:34px;height:20px}
.wf-bars i{flex:1;border-radius:1px;background:var(--ac)}
.wf-bars i:nth-child(1){height:30%}
.wf-bars i:nth-child(2){height:58%}
.wf-bars i:nth-child(3){height:86%}
.wf-bars i:nth-child(4){height:100%}
.wf-bars i:nth-child(5){height:74%}
.wf-bars i:nth-child(6){height:90%}
.wf-bars i:nth-child(7){height:52%}
.wf-bars i:nth-child(8){height:34%}
.wf-dock{position:sticky;bottom:14px;z-index:5;display:flex;align-items:center;gap:8px;width:100%;max-width:100%;min-width:0;margin-top:20px;padding:10px 12px 10px 20px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-float),inset 0 0 0 1px var(--rule);color:var(--ink);font-family:var(--f-ui)}
.wf-dock-copy{flex:1 1 auto;min-width:0}
.wf-dock-copy b{display:block;color:var(--ink);overflow-wrap:anywhere}
.wf-dock-copy small{display:block;margin-top:1px;color:var(--ink-3);font-family:var(--f-tx)}
.wf-dock-acts{display:flex;align-items:center;gap:8px;flex:0 0 auto}
.wf-reason{color:var(--warn);white-space:normal}
.wf-dock .wf-btn{min-height:42px}
.wf-dock .wf-btn.wf-pri{padding:9px 20px}
.wf-mob{display:none}
@media (hover:hover){
  .wf-crumb button:hover{text-decoration:underline;text-underline-offset:3px}
  .wf-steps button:hover{background:var(--panel-2)}
  .wf-steps .wf-cur button:hover{background:var(--ac-bg)}
}
@media (max-width:860px){
  .wf-head{flex-wrap:wrap;align-items:flex-start;margin-bottom:16px}
  .wf-head>div:first-child{flex:1 1 164px}
  /* Small buttons keep the drawn height; the invisible edge around them takes the finger. */
  .wf-head .wf-crumb button,.wf-head .wf-seg3 button{position:relative}
  .wf-head .wf-crumb button::after{content:"";position:absolute;inset:-5px 0}
  .wf-head .wf-seg3 button::after{content:"";position:absolute;inset:-5px 0}
  .wf-head .wf-vw::after{content:"";position:absolute;inset:-4px 0}
  .wf-head:has(.wf-vw){position:relative}
  .wf-head:has(.wf-vw)>div:first-child{padding-right:116px}
  .wf-head .wf-vw{position:absolute;right:0;top:14px;min-height:38px}
  .wf-acts{flex:1 1 100%}
  .wf-seg3{display:flex;width:100%}
  .wf-head .wf-seg3 button{flex:1 1 0;padding:5px 4px}
  .wf-steps{gap:0;padding:5px}
  .wf-steps button{flex-direction:column;gap:5px;min-height:62px;padding:7px 2px 6px;text-align:center}
  .wf-im,.wf-im.wf-num{flex:0 0 28px;height:28px}
  .wf-im{width:42px}
  .wf-im.wf-num{width:28px}
  .wf-steps .wf-done .wf-im.wf-num:before{right:11px;bottom:9px}
  .wf-tx{max-width:100%;justify-items:center}
  .wf-tx .ty-note{display:none}
  .wf-dock{flex-wrap:wrap;bottom:calc(66px + env(safe-area-inset-bottom));gap:8px;padding:10px;border-radius:20px}
  .wf-dock-copy{flex:1 1 100%;padding:0 4px}
  .wf-dock-acts{flex:1 1 100%;flex-wrap:wrap}
  .wf-dock .wf-btn{flex:1 1 0;padding:8px 10px}
  .wf-reason{flex:1 1 100%;padding:0 4px}
  .wf-pc{display:none}
  .wf-mob{display:inline}
}
`;

const PLAY_SVG = '<svg class="wf-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>';
const BARS_HTML = '<span class="wf-bars" aria-hidden="true">' + '<i></i>'.repeat(8) + '</span>';

const STEP_TARGET = {
  assets: 'files',
  shots: 'shots',
  cut: 'cut',
  edit: 'edit',
  film: 'film',
};

const SCREEN_TO_STEP = {
  files: 'assets',
  shots: 'shots',
  cut: 'cut',
  edit: 'edit',
  film: 'film',
};

const MODE_TABS = [
  ['shots', '按素材剪'],
  ['script', '按脚本做'],
  ['direct', '脚本直出'],
];

const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, ch =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));

const safeLocalUrl = value => (typeof value === 'string' && /^\/(?![\\/])/.test(value) ? value : '');

let sheet = null;
export function ensureStyles() {
  if (typeof document === 'undefined' || !('adoptedStyleSheets' in document)) return;
  if (!sheet) {
    sheet = new CSSStyleSheet();
    sheet.replaceSync(STYLES);
  }
  if (!document.adoptedStyleSheets.includes(sheet)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  }
}

function activeMode(desk, screen) {
  if (screen === 'script' || screen === 'board' || screen === 'plan' || screen === 'relay') return 'script';
  if (screen === 'direct') return 'direct';
  if (screen === 'shots' || screen === 'cut' || screen === 'edit' || screen === 'film' || screen === 'files') return 'shots';
  if (desk?.sourceMode === 'script') return 'script';
  if (desk?.sourceMode === 'direct') return 'direct';
  return 'shots';
}

function buttonAttrs(btn, isPrimary) {
  const attrs = ['type="button"'];
  attrs.push(`class="btn wf-btn${isPrimary ? ' pri wf-pri ty-row-title' : ' ty-body'}"`);
  if (btn.action) attrs.push(`data-wf-action="${escapeHtml(btn.action)}"`);
  if (btn.go) attrs.push(`data-go="${escapeHtml(btn.go)}"`);
  if (btn.ariaLabel) attrs.push(`aria-label="${escapeHtml(btn.ariaLabel)}"`);
  if (btn.disabled) attrs.push('disabled');
  return attrs.join(' ');
}

export function workHead(desk, {screen} = {}) {
  ensureStyles();
  const title = desk?.title || '未命名作品';
  const workspaceLabel = typeof desk?.workspaceLabel === 'string' ? desk.workspaceLabel.trim() : '';
  const filmLabel = typeof desk?.filmLabel === 'string' ? desk.filmLabel.trim() : '';
  const mode = activeMode(desk, screen);
  const designId = screen ? ` data-design-id="${escapeHtml(screen)}-head"` : '';

  const crumbParts = [
    '<button class="ty-note" type="button" data-go="projects">项目</button>',
  ];
  if (workspaceLabel && workspaceLabel !== '项目') {
    crumbParts.push(
      `<span aria-hidden="true">/</span><button class="ty-note" type="button" data-go="files">${escapeHtml(workspaceLabel)}</button>`
    );
  }

  const tabs = MODE_TABS.map(([target, label]) =>
    `<button class="ty-body" type="button" aria-pressed="${target === mode ? 'true' : 'false'}" data-go="${target}">${label}</button>`
  ).join('');

  const filmBtn = filmLabel && screen !== 'film'
    ? `<button class="btn wf-btn wf-vw ty-body" type="button" data-go="film">${PLAY_SVG}看${escapeHtml(filmLabel)}</button>`
    : '';

  return `<header class="wf-head"${designId}>` +
    `<div><small class="wf-crumb ty-note">${crumbParts.join('')}</small>` +
    `<h1 class="ty-page-title">${escapeHtml(title)}</h1></div>` +
    `<div class="wf-acts"><div class="wf-seg3" role="group" aria-label="做法">${tabs}</div>${filmBtn}</div>` +
    `</header>`;
}

export function workSteps(desk, {screen} = {}) {
  ensureStyles();
  const steps = Array.isArray(desk?.steps) ? desk.steps : [];
  const currentStepId = SCREEN_TO_STEP[screen] || '';
  const designId = screen ? ` data-design-id="${escapeHtml(screen)}-steps"` : '';

  if (!steps.length) {
    const placeholders = ['素材', '挑镜头', '配乐卡点', '精修', '成片'];
    const items = placeholders.map((label, idx) =>
      `<li class="wf-todo wf-skel"><button type="button" disabled>` +
      `<span class="wf-im wf-num"><span class="ty-label">${idx + 1}</span></span>` +
      `<span class="wf-tx"><span class="ty-body">${label}</span><i aria-hidden="true"></i></span>` +
      `</button></li>`
    ).join('');
    return `<ol class="wf-steps"${designId} aria-label="做到哪一步">${items}</ol>`;
  }

  const items = steps.map((step, idx) => {
    const id = String(step?.id || '');
    const target = STEP_TARGET[id] || id;
    const state = ['done', 'now', 'todo', 'unreadable'].includes(step?.state) ? step.state : 'todo';
    const isCurrent = Boolean(currentStepId && id === currentStepId);
    const classes = [`wf-${state}`];
    if (isCurrent) classes.push('wf-cur');
    const showVisual = state === 'done' || isCurrent;
    const symbol = state === 'unreadable' ? '!' : String(idx + 1);
    const thumb = showVisual ? safeLocalUrl(step?.thumb) : '';
    let media;
    if (thumb) {
      media = `<span class="wf-im"><img src="${escapeHtml(thumb)}" alt="" loading="lazy" data-wf-fallback="${symbol}"></span>`;
    } else if (id === 'cut' && showVisual) {
      media = `<span class="wf-im">${BARS_HTML}</span>`;
    } else {
      media = `<span class="wf-im wf-num"><span class="ty-label">${symbol}</span></span>`;
    }
    const titleClass = isCurrent ? 'ty-row-title' : 'ty-body';
    const note = state === 'done' && !isCurrent && typeof step?.doneNote === 'string' && step.doneNote.trim()
      ? step.doneNote.trim()
      : (step?.note != null ? String(step.note) : '');
    const currentAttr = isCurrent ? ' aria-current="step"' : '';
    return `<li class="${classes.join(' ')}">` +
      `<button type="button"${currentAttr} data-go="${escapeHtml(target)}">` +
      `${media}` +
      `<span class="wf-tx"><span class="${titleClass}">${escapeHtml(step?.title)}</span>` +
      `<span class="ty-note">${escapeHtml(note)}</span></span>` +
      `</button></li>`;
  }).join('');

  return `<ol class="wf-steps"${designId} aria-label="做到哪一步">${items}</ol>`;
}

export function workDock({title = '', note = '', notePhone = '', secondary = [], primary = null, designId = ''} = {}) {
  ensureStyles();
  const secs = (Array.isArray(secondary) ? secondary : []).filter(Boolean).slice(0, 2);
  const noteHtml = notePhone
    ? `<span class="wf-pc">${escapeHtml(note)}</span><span class="wf-mob">${escapeHtml(notePhone)}</span>`
    : escapeHtml(note);
  const copyHtml = `<div class="wf-dock-copy"><b class="ty-row-title">${escapeHtml(title)}</b>` +
    (note || notePhone ? `<small class="ty-note">${noteHtml}</small>` : '') +
    `</div>`;

  const buttons = [];
  for (const btn of secs) {
    buttons.push(`<button ${buttonAttrs(btn, false)}>${escapeHtml(btn.label)}</button>`);
  }
  const reasonHtml = primary?.disabled && primary?.reason
    ? `<span class="wf-reason ty-note" role="status">${escapeHtml(primary.reason)}</span>`
    : '';
  if (primary) {
    buttons.push(`<button ${buttonAttrs(primary, true)}>${escapeHtml(primary.label)}</button>`);
  }

  const didAttr = designId ? ` data-design-id="${escapeHtml(designId)}"` : '';
  return `<div class="wf-dock"${didAttr}>${copyHtml}${reasonHtml}<div class="wf-dock-acts">${buttons.join('')}</div></div>`;
}

function fallbackBrokenThumb(img) {
  const host = img?.closest?.('.wf-im');
  if (!host) return;
  const symbol = img.dataset.wfFallback || '';
  host.classList.add('wf-num');
  host.textContent = '';
  const label = document.createElement('span');
  label.className = 'ty-label';
  label.textContent = symbol;
  host.append(label);
}

export function bindWorkframe(root, ctx, desk, handlers = {}) {
  ensureStyles();
  if (!root || typeof root.addEventListener !== 'function') {
    return () => {};
  }
  let disposed = false;
  const onImgError = event => {
    if (disposed) return;
    const target = event.target;
    if (target?.tagName === 'IMG' && target.hasAttribute('data-wf-fallback') && root.contains(target)) {
      fallbackBrokenThumb(target);
    }
  };
  const onClick = event => {
    if (disposed) return;
    const actionBtn = event.target?.closest?.('[data-wf-action]');
    if (actionBtn && root.contains(actionBtn)) {
      if (actionBtn.disabled) return;
      const action = actionBtn.dataset.wfAction;
      if (typeof handlers?.[action] === 'function') {
        handlers[action](event, actionBtn);
      } else if (typeof handlers?.onAction === 'function') {
        handlers.onAction(action, actionBtn, event);
      }
      return;
    }
    const goBtn = event.target?.closest?.('[data-go]');
    if (!goBtn || !root.contains(goBtn) || goBtn.disabled) return;
    const target = goBtn.dataset.go;
    if (!target) return;
    if (typeof handlers?.onGo === 'function' && handlers.onGo(target, goBtn, event) === false) {
      return;
    }
    const projectId = desk?.projectId ?? ctx?.projectId;
    ctx?.go?.(target, projectId != null && projectId !== '' ? {projectId} : {});
  };
  root.addEventListener('error', onImgError, true);
  root.addEventListener('click', onClick);
  for (const img of root.querySelectorAll?.('img[data-wf-fallback]') || []) {
    if (img.complete && img.naturalWidth === 0) fallbackBrokenThumb(img);
  }
  return () => {
    disposed = true;
    root.removeEventListener('error', onImgError, true);
    root.removeEventListener('click', onClick);
  };
}

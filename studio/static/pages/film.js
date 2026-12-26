import {glyph, openDialog} from '/components.js';
import {esc} from '/review-view.js';
import {bindWorkframe, workSteps} from '/ui/workframe.js';

const styles = `
.desk-film{color:var(--ink);overflow-wrap:anywhere}
.desk-film :where(h1,h2,h3,p,ul,ol:not(.wf-steps)){margin:0;padding:0;list-style:none}
.desk-film .wf-steps{margin-bottom:22px}
.desk-film [hidden],.desk-film [data-slot]:empty{display:none}
.desk-film .hd{display:flex;align-items:flex-end;justify-content:space-between;gap:12px 16px;margin-bottom:20px}
.desk-film .hd>div:first-child{min-width:0}
.desk-film .hd>div>.ty-note:not(.crumb){margin-top:4px;color:var(--ink-3)}
.desk-film .crumb{display:flex;gap:6px;align-items:center;margin:0 0 4px;color:var(--ink-3)}
.desk-film .crumb [data-workspace]:empty,.desk-film .crumb:has([data-workspace]:empty) span[aria-hidden]{display:none}
.desk-film .crumb button{border:0;background:none;padding:7px 0;margin:-7px 0;color:var(--ac-soft);font:inherit;line-height:inherit}
.desk-film .crumb span[aria-hidden]{color:var(--ink-3);font:inherit;line-height:inherit}
.desk-film .acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.desk-film .seg3{display:inline-flex;gap:2px;padding:3px;border-radius:12px;background:var(--raise)}
.desk-film .seg3 button{border:0;background:none;min-height:32px;padding:5px 12px;border-radius:9px;color:var(--ink-3);white-space:nowrap;text-align:center}
.desk-film .seg3 button[aria-pressed=true]{background:var(--panel);color:var(--ink);box-shadow:var(--shadow-btn)}
.desk-film .two{display:grid;grid-template-columns:minmax(0,1fr) 332px;gap:20px;align-items:start}
.desk-film .player{position:relative;isolation:isolate;border-radius:16px;overflow:hidden;background:linear-gradient(180deg,transparent 30%,var(--media-bg) 60%);color:var(--on-ac)}
.desk-film .player .pic{position:relative;aspect-ratio:21/10;border-radius:16px 16px 0 0;overflow:hidden;display:grid;place-items:center}
.desk-film .player .pic.is-contain,.desk-film .player .pic:has(.no-media){background:var(--media-bg)}
.desk-film .player .pic>img,.desk-film .player .pic>video{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:block;border-radius:inherit}
.desk-film .player .pic.is-contain>img,.desk-film .player .pic.is-contain>video{object-fit:contain}
.desk-film .player .pic .no-media{position:absolute;inset:auto 0 20px;width:max-content;max-width:calc(100% - 24px);margin-inline:auto;padding:4px 10px;border-radius:var(--r-sm);background:var(--media-scrim);display:flex;justify-content:center;align-items:center;gap:6px;color:var(--on-ac);pointer-events:none}
.desk-film .player .pic .play-err{position:absolute;inset:0;z-index:3;display:grid;align-content:center;justify-items:center;gap:10px;padding:16px;text-align:center;background:var(--media-scrim);color:var(--on-ac)}
.desk-film .player .pic .play-err .btn{color:var(--ink)}
.desk-film .player .pic>.tc{position:absolute;left:14px;top:14px;z-index:2;width:max-content;padding:3px 7px;border-radius:var(--r-sm);background:var(--media-scrim);color:var(--on-ac);font-variant-numeric:tabular-nums}
.desk-film .big{position:absolute;inset:0;margin:auto;display:grid;place-items:center;width:60px;height:60px;border:0;border-radius:50%;background:color-mix(in srgb,var(--panel) 94%,transparent);color:var(--media-bg);transition:transform .15s;z-index:2}
.desk-film .big .ic{width:24px;height:24px;fill:currentColor;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;margin-left:4px}
.desk-film .big[data-playing=true] .ic{margin-left:0}
.desk-film .scrub{padding:10px 12px 12px;background:var(--media-bg);cursor:pointer;outline-offset:-2px}
.desk-film .scrub:focus-visible{outline:2px solid var(--hi)}
.desk-film .scrub.is-disabled{cursor:default}
.desk-film .scrub-inner{display:flex;align-items:center;gap:2px;width:100%;height:22px}
.desk-film .scrub .film-seg,.desk-film .scrub .film-track{position:relative;display:block;height:22px;border-radius:3px;overflow:hidden;background:color-mix(in srgb,var(--media-ink) 22%,transparent)}
.desk-film .scrub .film-seg{flex:var(--w,1) 1 0;min-width:4px}
.desk-film .scrub .film-track{flex:1 1 auto;width:100%}
.desk-film .scrub .film-fill{position:absolute;inset:0 auto 0 0;width:var(--fill,0%);display:block;background:var(--hi)}
.desk-film .box{background:var(--panel);border-radius:16px;box-shadow:var(--shadow-card);overflow:hidden}
.desk-film .pad2{padding:16px 18px 12px}
.desk-film .lines li{display:flex;align-items:center;gap:12px;padding:12px 18px;border-top:1px solid var(--rule)}
.desk-film .lines li>div:first-child{flex:1;min-width:0}
.desk-film .lines li>div:first-child .ty-note{margin-top:2px;color:var(--ink-3)}
.desk-film .lines li.warnish{background:var(--warn-bg)}
.desk-film .lines li.failish{background:var(--cut-bg)}
.desk-film .lines li .acts{gap:6px;flex:none}
.desk-film .film-tag{display:inline-flex;align-items:center;padding:3px 8px;border-radius:var(--r-pill);background:var(--raise);color:var(--ink-3);white-space:nowrap}
.desk-film .film-tag.ok{background:var(--ok-bg);color:var(--ok-ink)}
.desk-film .film-tag.warn{background:var(--warn-bg);color:var(--warn)}
.desk-film .film-tag.fail{background:var(--cut-bg);color:var(--cut)}
.desk-film .film-tag.ac{background:var(--ac-bg);color:var(--ac-soft)}
.desk-film .btn.sm{min-height:32px;padding:5px 11px;color:var(--ink-2)}
.desk-film .sec{margin-top:32px}
.desk-film .sec>header{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px 12px;margin-bottom:14px}
.desk-film .vers{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 16px}
.desk-film .ver{display:grid;grid-template-columns:112px minmax(0,1fr) auto;gap:14px;align-items:center;padding:10px 14px 10px 10px;border-radius:14px;background:var(--panel);box-shadow:var(--shadow-card)}
.desk-film .ver-select{display:contents;text-align:left;cursor:pointer}
.desk-film .ver-hit{display:flex;align-items:center;gap:14px;min-width:0;grid-column:1/3;padding:0;border:0;background:none;text-align:left;color:inherit}
.desk-film .ver .cv{position:relative;flex:0 0 112px;aspect-ratio:16/10;border-radius:5px;overflow:hidden;background:var(--raise);display:grid;place-items:center;color:var(--ink-3)}
.desk-film .ver .cv:after{content:"";position:absolute;inset:0;border-radius:inherit;box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--ink) 8%,transparent);pointer-events:none}
.desk-film .ver .cv img{width:100%;height:100%;object-fit:cover;display:block}
.desk-film .ver .meta{min-width:0}
.desk-film .ver .meta b{display:block}
.desk-film .ver .meta .ty-note{margin-top:0;color:var(--ink-3)}
.desk-film .film-bar-slot{min-height:84px;margin-top:20px}
.desk-film .film-bar-slot:empty{display:block;min-height:76px;pointer-events:none}
.desk-film .film-note-banner{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:14px;padding:10px 14px;border-radius:var(--r-md);background:var(--warn-bg);color:var(--warn)}
.film-compare{display:grid;gap:16px}
.film-compare-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
.film-compare-pane{border:1px solid var(--rule);border-radius:var(--r-md);padding:12px;background:var(--panel-2);display:grid;gap:8px;min-width:0}
.film-compare-pane .pic{position:relative;aspect-ratio:16/9;border-radius:var(--r-sm);overflow:hidden;background:var(--media-bg);display:grid;place-items:center;color:var(--media-muted)}
.film-compare-pane img,.film-compare-pane video{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;display:block}
.film-compare-list{display:grid;gap:6px}
.film-compare-row{display:flex;justify-content:space-between;gap:8px;padding:6px 0;border-top:1px solid var(--rule)}
dialog.film-compare-dialog{width:min(780px,calc(100vw - 24px));max-height:90dvh;padding:20px;background:var(--panel);color:var(--ink);border-radius:var(--r-lg);box-shadow:var(--shadow-modal)}
dialog.film-compare-dialog header{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:14px}
@media (hover:hover){
  .desk-film .big:hover{transform:scale(1.05)}
  .desk-film .ver:hover{box-shadow:var(--shadow-hover)}
  .desk-film .crumb button:hover{text-decoration:underline}
  .desk-film .scrub:not(.is-disabled):hover .film-seg,.desk-film .scrub:not(.is-disabled):hover .film-track{background:color-mix(in srgb,var(--media-ink) 32%,transparent)}
}
@media (max-width:1180px){
  .desk-film .two{grid-template-columns:minmax(0,1fr)}
  .desk-film .vers{grid-template-columns:minmax(0,1fr)}
}
@media (max-width:760px){
  .desk-film .hd{flex-wrap:wrap;align-items:flex-start;margin-bottom:16px}
  .desk-film .hd>div:first-child{flex:1 1 164px}
  .desk-film .hd>.acts{flex:1 1 100%}
  .desk-film .crumb button,.desk-film .seg3 button,.desk-film .btn.sm{position:relative}
  .desk-film .seg3 button::after{content:"";position:absolute;inset:-4px 0}
  .desk-film .crumb button::after,.desk-film .btn.sm::after{content:"";position:absolute;inset:-5px 0}
  .desk-film .seg3{display:flex;width:100%}
  .desk-film .seg3 button{flex:1;min-height:32px;padding:5px 4px}
  .desk-film .sec{margin-top:28px}
  .desk-film .ver{grid-template-columns:96px minmax(0,1fr) auto}
  .desk-film .ver .cv{flex-basis:96px}
  .desk-film .btn.sm{min-height:32px;padding:5px 11px}
  .desk-film .lines li{flex-wrap:wrap}
  .desk-film .lines li>div:first-child{flex:1 1 160px}
  .desk-film .film-bar-slot:empty{min-height:68px}
  .film-compare-grid{grid-template-columns:minmax(0,1fr)}
}
`;

const PLAY_ICON = '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>';
const PAUSE_ICON = '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/></svg>';
const PLAY_ERR_TEXT = '这一版放不出来，再试一次';

function safeMedia(src) {
  if (typeof src !== 'string') return '';
  if (/^(?:\/(?!\/)|data:image\/(?:jpeg|png|webp);base64,|blob:|https?:)/.test(src)) return src;
  return '';
}

function safeVideo(src) {
  if (typeof src !== 'string') return '';
  if (/^(?:\/(?!\/)|blob:|https?:)/.test(src)) return src;
  return '';
}

function finitePos(raw) {
  if (raw === null || raw === undefined || raw === '' || typeof raw === 'boolean') return null;
  const n = Number(raw);
  return Number.isFinite(n) && n > 0 ? n : null;
}

function finiteNonNeg(raw) {
  if (raw === null || raw === undefined || raw === '' || typeof raw === 'boolean') return null;
  const n = Number(raw);
  return Number.isFinite(n) && n >= 0 ? n : null;
}

function validShotStarts(ver, dur) {
  const raw = ver?.shotStarts;
  if (!Array.isArray(raw) || raw.length < 2) return null;
  const out = [];
  for (const item of raw) {
    const n = finiteNonNeg(item);
    if (n === null) return null;
    if (out.length && n <= out[out.length - 1]) return null;
    if (dur !== null && n >= dur) break;
    out.push(n);
  }
  if (out.length < 2 || out[0] !== 0) return null;
  return out;
}

function formatClock(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

function formatVersionNote(ver) {
  if (ver.note) return ver.note;
  const raw = ver.importedAt || ver.createdAt;
  let dayLabel = '';
  if (raw) {
    const dt = new Date(raw);
    if (Number.isFinite(dt.getTime())) {
      const now = new Date();
      const sameDay = dt.toDateString() === now.toDateString();
      const hh = String(dt.getHours()).padStart(2, '0');
      const mm = String(dt.getMinutes()).padStart(2, '0');
      dayLabel = sameDay ? `今天 ${hh}:${mm}` : `${dt.getMonth() + 1} 月 ${dt.getDate()} 日`;
    }
  }
  const sourceLabel = ver.origin?.label || (ver.sourceKind === 'manual' ? '你自己放进来的' : ver.sourceKind === 'direct' ? '脚本直出' : '导出');
  if (ver.sourceKind === 'manual') return dayLabel ? `${dayLabel}，${sourceLabel}` : sourceLabel;
  if (!dayLabel) return sourceLabel;
  return dayLabel.endsWith('日') ? `${dayLabel}${sourceLabel}` : `${dayLabel} ${sourceLabel}`;
}

function subHeading(ver, totalCount) {
  const checks = Array.isArray(ver.checks) ? ver.checks : [];
  const warns = checks.filter(c => c.status === 'warn').length;
  const fails = checks.filter(c => c.status === 'fail').length;
  const label = ver.label || `第 ${ver.versionNumber || 1} 版`;
  if (fails > 0) return `${label}检查没过，有 ${fails} 处要处理`;
  if (warns > 0) return `${label}做好了，有 ${warns} 处要你听一下`;
  if (checks.length && checks.every(c => c.status === 'pass')) return `${label}做好了，自动检查都过了`;
  return `${label}已存好`;
}

function checkStatusTag(check, versionId) {
  if (check.status === 'warn') {
    const rawAt = finiteNonNeg(check.atSeconds);
    if (rawAt === null) return '<span class="film-tag ty-label warn">要听</span>';
    const at = Math.max(0, rawAt - 2);
    return `<button class="btn ty-note sm" type="button" data-seek="${at}">${esc(check.actionLabel || '听这里')}</button>`;
  }
  if (check.status === 'fail') {
    return `<div class="acts"><span class="film-tag ty-label fail">没过</span><button class="btn ty-note sm" type="button" data-recheck="${esc(versionId)}">重查</button></div>`;
  }
  if (check.status === 'pass') return '<span class="film-tag ty-label ok">通过</span>';
  return '<span class="film-tag ty-label">未核对</span>';
}

function validateFilmList(data) {
  if (!data || !Array.isArray(data.versions)) throw new Error('invalid');
  return data;
}

function stopVideosIn(node) {
  if (!node) return;
  node.querySelectorAll('video').forEach(v => {
    try { v.pause(); } catch {}
  });
}

function openCompareDialog(current, other, trigger) {
  const dialog = document.createElement('dialog');
  dialog.className = 'film-compare-dialog';
  dialog.setAttribute('aria-label', '两版并排比较');
  const pane = ver => {
    const img = safeMedia(ver.posterSrc || ver.cover);
    const vid = safeVideo(ver.mediaSrc || ver.previewRef);
    const checks = Array.isArray(ver.checks) ? ver.checks : [];
    const dur = finitePos(ver.durationSeconds);
    const media = vid
      ? `<video src="${esc(vid)}" controls playsinline preload="metadata"${img ? ` poster="${esc(img)}"` : ''}></video>`
      : img
        ? `<img src="${esc(img)}" alt="${esc(ver.label || '成片')}">`
        : `<span>${glyph('video')}</span>`;
    return `<section class="film-compare-pane">
      <div class="pic">${media}</div>
      <div><b class="ty-row-title">${esc(ver.label || `第 ${ver.versionNumber || ''} 版`)}</b>
      <small class="ty-note">${esc(formatVersionNote(ver))}</small></div>
      <div class="ty-note">${dur !== null ? `时长 ${formatClock(dur)}` : '时长没读到'}</div>
      <div class="film-compare-list">${checks.map(c =>
        `<div class="film-compare-row"><span class="ty-note">${esc(c.title)}</span><span class="film-tag ty-label ${c.status === 'pass' ? 'ok' : c.status === 'fail' ? 'fail' : c.status === 'warn' ? 'warn' : ''}">${c.status === 'pass' ? '通过' : c.status === 'fail' ? '没过' : c.status === 'warn' ? '要听' : '未核对'}</span></div>`
      ).join('')}</div>
    </section>`;
  };
  dialog.innerHTML = `<header><h2 class="sec-title ty-section-title">两版并排比较</h2>
    <button type="button" autofocus class="icon-button" aria-label="关闭">×</button></header>
    <div class="film-compare"><div class="film-compare-grid">${pane(current)}${pane(other)}</div></div>`;
  dialog.querySelector('button').onclick = () => dialog.close();
  dialog.addEventListener('close', () => {
    stopVideosIn(dialog);
    dialog.querySelectorAll('video').forEach(v => {
      v.removeAttribute('src');
      v.load();
    });
    dialog.remove();
  }, {once: true});
  document.body.append(dialog);
  openDialog(dialog, trigger);
  return dialog;
}

export function mount(ctx) {
  const {root, draft, signal} = ctx;
  const css = new CSSStyleSheet();
  css.replaceSync(styles);
  document.adoptedStyleSheets.push(css);
  let registeringTimer = null;
  let activeDialog = null;
  function stopRegisteringPoll() {
    if (registeringTimer) {
      clearTimeout(registeringTimer);
      registeringTimer = null;
    }
  }
  function syncRegisteringPoll() {
    stopRegisteringPoll();
    if ((Number(listData?.registering) || 0) > 0 && !signal.aborted) {
      registeringTimer = setTimeout(() => {
        registeringTimer = null;
        if (!signal.aborted) refresh();
      }, 2000);
    }
  }
  signal.addEventListener('abort', stopRegisteringPoll, {once: true});
  ctx.onDispose(() => {
    stopPlayback();
    if (activeDialog?.isConnected) {
      stopVideosIn(activeDialog);
      if (activeDialog.open) activeDialog.close();
      activeDialog = null;
    }
    stopRegisteringPoll();
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(item => item !== css);
  });

  root.innerHTML = `<div class="desk-film">
    <header class="hd" data-design-id="film-head" data-design-component="screen-head">
      <div>
        <p class="crumb ty-note"><button class="ty-note" type="button" data-go="projects">项目</button><span aria-hidden="true">/</span><button class="ty-note" type="button" data-go="files" data-workspace></button></p>
        <h1 class="ty-page-title" data-title>成片</h1>
      </div>
      <div class="acts">
        <div class="seg3" role="group" aria-label="做法">
          <button class="ty-body" type="button" aria-pressed="true" data-go="shots">按素材剪</button>
          <button class="ty-body" type="button" aria-pressed="false" data-go="script">按脚本做</button>
          <button class="ty-body" type="button" aria-pressed="false" data-go="direct">脚本直出</button>
        </div>
      </div>
    </header>
    <div data-steps><ol class="wf-steps" data-design-id="film-steps" aria-label="做到哪一步"></ol></div>
    <div data-feedback></div>
    <div data-results></div>
    <div class="film-bar-slot" data-slot="bar"></div>
  </div>`;

  root.querySelector('[data-title]').textContent = ctx.project?.title || '成片';
  const feedback = root.querySelector('[data-feedback]');
  const results = root.querySelector('[data-results]');
  const stepsEl = root.querySelector('[data-steps]');
  const titleEl = root.querySelector('[data-title]');
  const wsEl = root.querySelector('[data-workspace]');
  const unbindSteps = bindWorkframe(stepsEl, ctx, null, {onGo: () => false});
  ctx.onDispose(unbindSteps);

  let listData = null;
  let current = null;
  let activeVersionId = null;
  let playTime = 0;
  let playing = false;
  let hasStarted = false;
  let loading = false;
  let playError = '';
  let loadedDuration = null;
  let mediaNatural = null;
  let lastReadNote = '';

  function currentDuration(video = results.querySelector('video')) {
    return finitePos(current?.durationSeconds) ?? loadedDuration ?? finitePos(video?.duration);
  }

  function isPortraitOrSquare(video = results.querySelector('video')) {
    const w = finitePos(mediaNatural?.w) ?? finitePos(video?.videoWidth) ?? finitePos(current?.width);
    const h = finitePos(mediaNatural?.h) ?? finitePos(video?.videoHeight) ?? finitePos(current?.height);
    return Boolean(w && h && w <= h);
  }

  function resetMediaState(versionId) {
    if (activeVersionId === versionId) return;
    activeVersionId = versionId;
    playTime = 0;
    playing = false;
    hasStarted = false;
    loading = false;
    playError = '';
    loadedDuration = null;
    mediaNatural = null;
  }

  function stopPlayback() {
    playing = false;
    loading = false;
    const video = results.querySelector('video');
    if (video && !video.paused) {
      try { video.pause(); } catch {}
    }
  }

  function renderScrubHtml(ver, dur, hasVideo) {
    const starts = dur !== null ? validShotStarts(ver, dur) : null;
    const disabledClass = (!hasVideo || dur === null) ? ' is-disabled' : '';
    const maxAttr = dur !== null ? ` aria-valuemax="${Math.round(dur * 100) / 100}"` : '';
    const inner = starts
      ? starts.map((s, i) => {
          const end = i + 1 < starts.length ? starts[i + 1] : dur;
          return `<span class="film-seg" data-seg-start="${s}" data-seg-end="${end}" data-w="${Math.max(0.1, end - s)}"><i class="film-fill"></i></span>`;
        }).join('')
      : '<span class="film-track"><i class="film-fill"></i></span>';
    return `<div class="scrub${disabledClass}" role="slider" tabindex="${hasVideo && dur !== null ? '0' : '-1'}" aria-label="播放进度" aria-valuemin="0"${maxAttr} aria-valuenow="0"><div class="scrub-inner">${inner}</div></div>`;
  }

  function applyScrubWeights(scrubEl) {
    if (!scrubEl) return;
    scrubEl.querySelectorAll('.film-seg[data-w]').forEach(node => {
      node.style.setProperty('--w', node.dataset.w);
    });
  }

  function syncScrubElement() {
    const player = results.querySelector('[data-design-id="film-player"]');
    const oldScrub = player?.querySelector('.scrub');
    if (!player || !oldScrub || !current) return;
    const video = player.querySelector('video');
    const dur = currentDuration(video);
    const starts = dur !== null ? validShotStarts(current, dur) : null;
    const hasSegs = oldScrub.querySelectorAll('.film-seg').length;
    const wantSegs = starts ? starts.length : 0;
    const wasDisabled = oldScrub.classList.contains('is-disabled');
    const wantDisabled = !video || dur === null;
    if (hasSegs !== wantSegs || wasDisabled !== wantDisabled) {
      const wrap = document.createElement('div');
      wrap.innerHTML = renderScrubHtml(current, dur, Boolean(video));
      const next = wrap.firstElementChild;
      if (next) {
        oldScrub.replaceWith(next);
        applyScrubWeights(next);
      }
    }
  }

  function updatePlayerChrome() {
    if (!current) return;
    const video = results.querySelector('video');
    const pic = results.querySelector('.player .pic');
    const dur = currentDuration(video);
    const label = current.label || `第 ${current.versionNumber || 1} 版`;
    const tc = results.querySelector('[data-tc]');
    if (tc) {
      if (dur === null) tc.textContent = label;
      else if (hasStarted || playing) tc.textContent = `${label}，${formatClock(playTime)} / ${formatClock(dur)}`;
      else tc.textContent = `${label}，${formatClock(dur)}`;
    }
    if (pic) {
      pic.classList.toggle('is-contain', hasStarted || playing || isPortraitOrSquare(video));
    }
    const playBtn = results.querySelector('[data-play]');
    if (playBtn) {
      playBtn.hidden = Boolean(playError);
      playBtn.dataset.playing = playing ? 'true' : 'false';
      playBtn.dataset.loading = loading ? 'true' : 'false';
      playBtn.setAttribute('aria-label', playing ? '暂停' : '播放');
      playBtn.innerHTML = playing ? PAUSE_ICON : PLAY_ICON;
    }
    if (pic) {
      let errBox = pic.querySelector('.play-err');
      if (playError) {
        if (!errBox) {
          errBox = document.createElement('div');
          errBox.className = 'play-err';
          errBox.setAttribute('role', 'alert');
          errBox.innerHTML = `<span class="ty-body">${esc(PLAY_ERR_TEXT)}</span><button class="btn ty-note sm" type="button" data-retry-play>再试一次</button>`;
          pic.append(errBox);
        }
      } else if (errBox) {
        errBox.remove();
      }
    }
    const scrub = results.querySelector('[data-design-id="film-player"] .scrub');
    if (scrub) {
      scrub.setAttribute('aria-valuenow', String(Math.round(playTime * 100) / 100));
      if (dur !== null) scrub.setAttribute('aria-valuemax', String(Math.round(dur * 100) / 100));
      const segs = [...scrub.querySelectorAll('.film-seg')];
      if (segs.length && dur !== null) {
        for (const seg of segs) {
          const s = Number(seg.dataset.segStart);
          const e = Number(seg.dataset.segEnd);
          const span = Math.max(0.001, e - s);
          const pct = playTime <= s ? 0 : playTime >= e ? 100 : ((playTime - s) / span) * 100;
          seg.classList.toggle('on', playTime > s);
          const fill = seg.querySelector('.film-fill');
          if (fill) fill.style.setProperty('--fill', `${pct.toFixed(2)}%`);
        }
      } else {
        const pct = (dur !== null && playTime > 0) ? Math.min(100, (playTime / dur) * 100) : 0;
        const track = scrub.querySelector('.film-track');
        if (track) track.classList.toggle('on', playTime > 0 && dur !== null);
        const fill = scrub.querySelector('.film-fill');
        if (fill) fill.style.setProperty('--fill', `${pct.toFixed(2)}%`);
      }
    }
  }

  function seekTo(seconds, autoPlay = false) {
    if (!current) return;
    const video = results.querySelector('video');
    if (!video) return;
    const dur = currentDuration(video);
    const raw = Math.max(0, Number(seconds) || 0);
    const target = dur !== null ? Math.min(dur, raw) : raw;
    playTime = target;
    try { video.currentTime = target; } catch {}
    updatePlayerChrome();
    if (autoPlay) startPlayback();
  }

  function startPlayback({reload = false} = {}) {
    if (!current) return;
    const video = results.querySelector('video');
    if (!video) return;
    playError = '';
    if (reload || video.error) {
      try { video.load(); } catch {}
    }
    hasStarted = true;
    loading = true;
    updatePlayerChrome();
    const res = video.play();
    if (res && typeof res.catch === 'function') {
      res.catch(err => {
        if (signal.aborted || err?.name === 'AbortError') return;
        playing = false;
        loading = false;
        playError = PLAY_ERR_TEXT;
        updatePlayerChrome();
      });
    }
  }

  function bindPlayerMedia() {
    const video = results.querySelector('[data-design-id="film-player"] video');
    if (video) {
      const onMeta = () => {
        const d = finitePos(video.duration);
        if (d !== null) loadedDuration = d;
        if (video.videoWidth > 0 && video.videoHeight > 0) {
          mediaNatural = {w: video.videoWidth, h: video.videoHeight};
        }
        syncScrubElement();
        updatePlayerChrome();
      };
      video.addEventListener('loadedmetadata', onMeta);
      video.addEventListener('durationchange', onMeta);
      video.addEventListener('timeupdate', () => {
        if (Number.isFinite(video.currentTime)) playTime = video.currentTime;
        updatePlayerChrome();
      });
      video.addEventListener('seeked', () => {
        if (Number.isFinite(video.currentTime)) playTime = video.currentTime;
        updatePlayerChrome();
      });
      video.addEventListener('playing', () => {
        playing = true;
        hasStarted = true;
        loading = false;
        playError = '';
        updatePlayerChrome();
      });
      video.addEventListener('pause', () => {
        playing = false;
        loading = false;
        if (Number.isFinite(video.currentTime)) playTime = video.currentTime;
        updatePlayerChrome();
      });
      video.addEventListener('waiting', () => {
        loading = true;
        updatePlayerChrome();
      });
      video.addEventListener('ended', () => {
        playing = false;
        loading = false;
        hasStarted = false;
        playTime = 0;
        try { video.currentTime = 0; } catch {}
        updatePlayerChrome();
      });
      video.addEventListener('error', () => {
        playing = false;
        loading = false;
        playError = PLAY_ERR_TEXT;
        updatePlayerChrome();
      });
      if (video.readyState >= 1) onMeta();
      return;
    }
    const img = results.querySelector('[data-design-id="film-player"] .pic > img');
    if (img) {
      const onImg = () => {
        if (img.naturalWidth > 0 && img.naturalHeight > 0) {
          mediaNatural = {w: img.naturalWidth, h: img.naturalHeight};
          updatePlayerChrome();
        }
      };
      img.addEventListener('load', onImg, {once: true});
      if (img.complete) onImg();
    }
  }

  function renderSteps() {
    stepsEl.innerHTML = workSteps(listData?.desk, {screen: 'film'});
  }
  renderSteps();

  function paintResults() {
    if (!listData) return;
    titleEl.textContent = listData.desk?.title || listData.projectTitle || ctx.project?.title || '成片';
    const rawWs = (listData.desk?.workspaceLabel || listData.workspaceLabel || '').trim();
    wsEl.textContent = rawWs && rawWs !== '项目' ? rawWs : '';
    const mode = listData.sourceMode === 'script' ? 'script' : listData.sourceMode === 'direct' ? 'direct' : 'shots';
    for (const btn of root.querySelectorAll('.seg3 button')) {
      btn.setAttribute('aria-pressed', btn.dataset.go === mode ? 'true' : 'false');
    }

    const allVersions = listData.versions;
    const filter = draft.versionFilter;
    const versions = filter
      ? allVersions.filter(v => v.sourceKind === filter || v.state === filter)
      : allVersions;
    const registeringNote = (Number(listData.registering) || 0) > 0
      ? '<p class="ty-note" role="status" data-registering-note>刚导出的一版正在存进来</p>'
      : '';

    if (!allVersions.length) {
      stopPlayback();
      current = null;
      activeVersionId = null;
      renderSteps();
      results.innerHTML = `${registeringNote}${ctx.stateBlock('empty', {action: 'edit', label: '去精修'})}`;
      return;
    }
    if (!versions.length) {
      stopPlayback();
      current = null;
      activeVersionId = null;
      renderSteps();
      results.innerHTML = `${registeringNote}${ctx.stateBlock('filtered', {filter})}`;
      return;
    }

    const wantedId = draft.versionId || listData.currentVersionId || versions[0].versionId;
    current = versions.find(v => v.versionId === wantedId) || versions[0];
    resetMediaState(current.versionId);
    renderSteps();

    const prevCount = Math.max(0, allVersions.length - 1);
    const subNote = current.subNote || `${formatVersionNote(current)}${prevCount > 0 ? `，前面 ${prevCount} 版都还在` : ''}`;
    const poster = safeMedia(current.posterSrc || current.cover);
    const videoSrc = safeVideo(current.mediaSrc || current.previewRef);
    const checks = Array.isArray(current.checks) ? current.checks : [];
    const dur = currentDuration(null);
    const verLabel = current.label || `第 ${current.versionNumber || 1} 版`;
    const containClass = (hasStarted || playing || isPortraitOrSquare(null)) ? ' is-contain' : '';

    const mediaHtml = videoSrc
      ? `<video src="${esc(videoSrc)}" playsinline preload="metadata"${poster ? ` poster="${esc(poster)}"` : ''}></video>`
      : poster
        ? `<img src="${esc(poster)}" alt="${esc(verLabel)}"><div class="no-media">${glyph('video')}<span class="ty-note">暂时没有预览画面</span></div>`
        : `<div class="no-media">${glyph('video')}<span class="ty-note">暂时没有预览画面</span></div>`;

    const playBtnHtml = videoSrc
      ? `<button class="big" type="button" data-play aria-label="播放"${playError ? ' hidden' : ''}>${PLAY_ICON}</button>`
      : '';

    const checksHtml = checks.length
      ? checks.map(c => `<li class="${c.status === 'warn' ? 'sel warnish' : c.status === 'fail' ? 'failish' : ''}">
          <div><b class="ty-row-title">${esc(c.title)}</b><small class="ty-note">${esc(c.detail || '')}</small></div>
          ${checkStatusTag(c, current.versionId)}
        </li>`).join('')
      : `<li><div><b class="ty-row-title">还没检查</b><small class="ty-note">导出完成后会自动核对声音、画面、时长和字幕</small></div><span class="film-tag ty-label">未核对</span></li>`;

    results.innerHTML = `${lastReadNote ? `<div class="film-note-banner ty-note" role="status"><span>${esc(lastReadNote)}</span><button type="button" class="btn sm" data-retry>再试一次</button></div>` : ''}
      <div class="hd" data-design-id="film-sub" data-design-component="screen-head">
        <div>
          <h2 class="sec-title ty-secondary-page-title">${esc(subHeading(current, allVersions.length))}</h2>
          <small class="ty-note">${esc(subNote)}</small>
        </div>
      </div>
      <div class="two">
        <div class="player low" data-design-id="film-player" data-design-component="player">
          <div class="pic${containClass}">
            ${mediaHtml}
            <small class="tc ty-label" data-tc>${esc(dur !== null ? `${verLabel}，${formatClock(dur)}` : verLabel)}</small>
            ${playBtnHtml}
          </div>
          ${renderScrubHtml(current, dur, Boolean(videoSrc))}
        </div>
        <div class="film-checks-slot" data-slot="checks">
          <aside class="box" data-film-checks aria-label="自动检查">
            <div class="pad2"><h3 class="ty-card-title">自动检查</h3></div>
            <ul class="lines">${checksHtml}</ul>
          </aside>
        </div>
      </div>
      ${registeringNote}
      <section class="sec" data-design-id="film-versions" data-design-component="versions">
        <header><h2 class="sec-title ty-secondary-page-title">每一版都留着</h2></header>
        <ul class="vers">
          ${versions.map(v => {
            const isCur = v.versionId === current.versionId;
            const thumb = safeMedia(v.posterSrc || v.cover);
            return `<li class="ver${isCur ? ' is-cur' : ''}">
              <button type="button" class="ver-hit" data-select="${esc(v.versionId)}" aria-pressed="${isCur}">
                <span class="cv">${thumb ? `<img src="${esc(thumb)}" alt="" loading="lazy">` : glyph('video')}</span>
                <span class="meta"><b class="ty-row-title">${esc(v.label || `第 ${v.versionNumber || 1} 版`)}</b>
                <small class="ty-note">${esc(formatVersionNote(v))}</small></span>
              </button>
              ${isCur
                ? '<span class="film-tag ty-label ac">正在看</span>'
                : `<button class="btn ty-note sm" type="button" data-compare="${esc(v.versionId)}">比一比</button>`}
            </li>`;
          }).join('')}
        </ul>
      </section>`;
    applyScrubWeights(results.querySelector('[data-design-id="film-player"] .scrub'));
    results.querySelectorAll('.ver .cv img').forEach(img => {
      img.addEventListener('error', () => {
        const span = document.createElement('span');
        span.innerHTML = glyph('video');
        img.replaceWith(span.firstElementChild || '');
      }, {once: true});
    });
    bindPlayerMedia();
    updatePlayerChrome();
  }

  async function selectVersion(versionId) {
    if (!versionId) return;
    stopPlayback();
    activeVersionId = null;
    playTime = 0;
    hasStarted = false;
    loading = false;
    playError = '';
    loadedDuration = null;
    mediaNatural = null;
    draft.versionId = versionId;
    if (listData?.versions) {
      const local = listData.versions.find(v => v.versionId === versionId);
      if (local) {
        current = local;
        paintResults();
      }
    }
    try {
      const resp = await ctx.run('film.show', {projectId: ctx.projectId, versionId}, {signal});
      if (resp?.data && listData) {
        listData.versions = listData.versions.map(v => v.versionId === versionId ? {...v, ...resp.data} : v);
        current = listData.versions.find(v => v.versionId === versionId) || resp.data;
        const vidEl = results.querySelector('[data-design-id="film-player"] video');
        const nextVideo = safeVideo(current.mediaSrc || current.previewRef);
        if (vidEl && vidEl.getAttribute('src') === nextVideo && draft.versionId === versionId) {
          syncScrubElement();
          updatePlayerChrome();
        } else {
          paintResults();
        }
      }
    } catch (error) {
      if (signal.aborted) return;
      if (error.state === 'offline') return;
      lastReadNote = '这一版的最新检查没读到，先显示上次存好的内容';
      paintResults();
    }
  }

  async function recheckVersion(versionId, trigger) {
    const ver = listData?.versions?.find(v => v.versionId === versionId);
    if (!ver || !ver.sha256 || !ver.exportId) {
      lastReadNote = '这一版缺少重查信息，原来的记录还在';
      paintResults();
      return;
    }
    if (trigger) trigger.disabled = true;
    try {
      const resp = await ctx.run('film.add', {
        projectId: ctx.projectId,
        revision: ctx.revision ?? ver.revision ?? 1,
        sourceKind: ver.sourceKind || 'native',
        exportId: ver.exportId,
        localRef: ver.localRef || `version:${ver.versionId}`,
        sha256: ver.sha256,
        recheck: true,
      }, {signal});
      if (resp?.data && listData) {
        lastReadNote = '';
        listData.versions = listData.versions.map(v => v.versionId === versionId ? {...v, ...resp.data} : v);
        current = listData.versions.find(v => v.versionId === versionId) || resp.data;
        paintResults();
      }
    } catch (error) {
      if (signal.aborted) return;
      lastReadNote = error.state === 'conflict' ? '同一个导出号的内容变了，没有覆盖原版本' : '重查没跑成，原来的记录还在';
      paintResults();
    } finally {
      if (trigger?.isConnected) trigger.disabled = false;
    }
  }

  function refresh() {
    if (!ctx.projectId) {
      results.innerHTML = ctx.stateBlock('empty', {action: 'edit', label: '去精修'});
      return Promise.resolve();
    }
    return ctx.read(feedback, async sig => {
      const resp = await ctx.run('film.list', {projectId: ctx.projectId}, {signal: sig});
      return validateFilmList(resp.data);
    }, value => {
      if (signal.aborted) return;
      lastReadNote = '';
      listData = value;
      paintResults();
      syncRegisteringPoll();
    }, {stoppable: true});
  }

  function scrubPointerSeek(scrub, clientX) {
    const video = results.querySelector('video');
    const dur = currentDuration(video);
    if (!video || dur === null) return;
    const segs = [...scrub.querySelectorAll('.film-seg')];
    if (segs.length) {
      for (const seg of segs) {
        const sr = seg.getBoundingClientRect();
        if (sr.width > 0 && clientX >= sr.left && clientX <= sr.right) {
          const s = Number(seg.dataset.segStart);
          const e = Number(seg.dataset.segEnd);
          const frac = Math.max(0, Math.min(1, (clientX - sr.left) / sr.width));
          seekTo(s + (e - s) * frac, false);
          return;
        }
      }
    }
    const inner = scrub.querySelector('.scrub-inner') || scrub;
    const rect = inner.getBoundingClientRect();
    if (rect.width <= 0) return;
    const frac = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    seekTo(dur * frac, false);
  }

  root.addEventListener('click', event => {
    const scrub = event.target.closest('.scrub');
    if (scrub && !scrub.classList.contains('is-disabled')) {
      scrubPointerSeek(scrub, event.clientX);
      return;
    }
    const button = event.target.closest('button');
    if (!button || button.closest('[data-slot="bar"]')) return;
    const {go, stateAction, select, compare, seek, recheck} = button.dataset;
    if ('play' in button.dataset) {
      const video = results.querySelector('video');
      if (!video) return;
      if (!video.paused && !video.ended) stopPlayback();
      else startPlayback();
      updatePlayerChrome();
    } else if ('retryPlay' in button.dataset) {
      startPlayback({reload: true});
    } else if (seek != null) {
      const target = finiteNonNeg(seek);
      if (target !== null) seekTo(target, true);
    } else if (select) {
      selectVersion(select);
    } else if (compare && current) {
      const other = listData?.versions?.find(v => v.versionId === compare);
      if (other) {
        stopPlayback();
        updatePlayerChrome();
        activeDialog = openCompareDialog(current, other, button);
      }
    } else if (recheck) {
      recheckVersion(recheck, button);
    } else if ('retry' in button.dataset) {
      refresh();
    } else if (stateAction === 'edit') {
      ctx.go('edit');
    } else if (stateAction === 'clear') {
      delete draft.versionFilter;
      paintResults();
    } else if (go) {
      stopPlayback();
      ctx.go(go);
    }
  }, {signal});

  root.addEventListener('keydown', event => {
    const scrub = event.target.closest?.('.scrub');
    if (!scrub || scrub.classList.contains('is-disabled')) return;
    const dur = currentDuration(results.querySelector('video'));
    if (dur === null) return;
    const step = event.shiftKey ? 5 : (dur <= 5 ? 0.5 : 1);
    if (event.key === 'ArrowLeft') {
      event.preventDefault();
      seekTo(playTime - step, false);
    } else if (event.key === 'ArrowRight') {
      event.preventDefault();
      seekTo(playTime + step, false);
    } else if (event.key === 'Home') {
      event.preventDefault();
      seekTo(0, false);
    } else if (event.key === 'End') {
      event.preventDefault();
      seekTo(dur, false);
    }
  }, {signal});

  const handle = {
    refresh,
    get data() { return listData; },
    get current() { return current; },
  };
  handle.ready = refresh();
  return handle;
}

import {glyph, openDialog} from '/components.js';
import {esc} from '/review-view.js';

const styles = `
.desk-film{color:var(--ink);overflow-wrap:anywhere}
.desk-film :is(h1,h2,h3,p,ul,ol){margin:0;padding:0;list-style:none}
.desk-film [hidden],.desk-film [data-slot]:empty{display:none}
.desk-film .hd{display:flex;align-items:flex-end;justify-content:space-between;gap:12px 16px;margin-bottom:20px}
.desk-film .hd>div:first-child{min-width:0}
.desk-film .hd>div>.ty-note:not(.crumb){margin-top:4px;color:var(--ink-3)}
.desk-film .crumb{display:flex;gap:6px;align-items:baseline;margin:0 0 4px;color:var(--ink-3)}
.desk-film .crumb [data-workspace]:empty,.desk-film .crumb:has([data-workspace]:empty) span[aria-hidden]{display:none}
.desk-film .crumb button{border:0;background:none;padding:7px 0;margin:-7px 0;color:var(--ac-soft);font:inherit;line-height:inherit}
.desk-film .crumb span[aria-hidden]{color:var(--ink-3);font:inherit;line-height:inherit}
.desk-film .acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.desk-film .seg3{display:inline-flex;gap:2px;padding:3px;border-radius:12px;background:var(--raise)}
.desk-film .seg3 button{border:0;background:none;min-height:32px;padding:5px 12px;border-radius:9px;color:var(--ink-3);white-space:nowrap;text-align:center}
.desk-film .seg3 button[aria-pressed=true]{background:var(--panel);color:var(--ink);box-shadow:var(--shadow-btn)}
.desk-film .steps{display:flex;gap:4px;margin:0 0 22px;padding:6px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-card)}
.desk-film .steps:empty{display:none}
.desk-film .steps li{flex:1 1 0;min-width:0}
.desk-film .steps button{display:flex;align-items:center;gap:10px;width:100%;min-height:54px;padding:7px 8px;border:0;background:none;border-radius:10px;text-align:left}
.desk-film .steps .im{position:relative;flex:0 0 52px;height:36px;border-radius:7px;overflow:hidden;background:var(--raise);display:grid;place-items:center;color:var(--ink-3)}
.desk-film .steps .im img{width:100%;height:100%;object-fit:cover;display:block}
.desk-film .steps .tx{min-width:0}
.desk-film .steps .tx>span{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;overflow:hidden;word-break:break-all}
.desk-film .steps .tx .ty-note{color:var(--ink-3)}
.desk-film .steps .todo .tx>span:first-child{color:var(--ink-3)}
.desk-film .steps .done .im:after{content:"";position:absolute;right:3px;bottom:3px;width:14px;height:14px;border-radius:50%;background:var(--ac)}
.desk-film .steps .done .im:before{content:"";position:absolute;right:8px;bottom:7px;width:3px;height:6px;border:solid var(--on-ac);border-width:0 1.6px 1.6px 0;transform:rotate(45deg);z-index:1}
.desk-film .steps .cur button{background:var(--ac-bg)}
.desk-film .steps .cur .im{box-shadow:0 0 0 2px var(--ac)}
.desk-film .steps .cur .tx .ty-note{color:var(--ac-soft)}
.desk-film .bars{display:flex;align-items:center;gap:2px;width:34px;height:20px}
.desk-film .bars i{flex:1;border-radius:1px;background:var(--ac)}
.desk-film .two{display:grid;grid-template-columns:minmax(0,1fr) 332px;gap:20px;align-items:start}
.desk-film .player{position:relative;isolation:isolate;border-radius:16px;overflow:hidden;background:linear-gradient(180deg,transparent 30%,var(--media-bg) 60%);color:var(--on-ac)}
.desk-film .player .pic{position:relative;aspect-ratio:21/10;border-radius:16px 16px 0 0;overflow:hidden;display:grid;place-items:center}
.desk-film .player .pic:has(.no-media){background:var(--media-bg)}
.desk-film .player .pic>img,.desk-film .player .pic>video{width:100%;height:100%;object-fit:cover;display:block;border-radius:inherit}
.desk-film .player .pic .no-media{position:absolute;inset:auto 0 20px;display:flex;justify-content:center;align-items:center;gap:6px;color:var(--media-muted);pointer-events:none}
.desk-film .player .pic>.tc{position:absolute;left:14px;top:14px;z-index:2;width:max-content;padding:4px 8px;border-radius:var(--r-sm);background:var(--media-scrim);color:var(--on-ac);font-variant-numeric:tabular-nums}
.desk-film .big{position:absolute;inset:0;margin:auto;display:grid;place-items:center;width:60px;height:60px;border:0;border-radius:50%;background:var(--panel);color:var(--media-bg);box-shadow:var(--shadow-float);transition:transform .15s;z-index:2}
.desk-film .big .ic{width:24px;height:24px;fill:currentColor;margin-left:3px}
.desk-film .big[data-playing=true] .ic{margin-left:0}
.desk-film .scrub{display:flex;gap:3px;padding:10px 12px 12px;background:var(--media-bg)}
.desk-film .scrub button{flex:var(--w,1) 1 0;min-width:4px;height:22px;padding:0;border:0;border-radius:3px;background:color-mix(in srgb,var(--media-ink) 20%,transparent)}
.desk-film .scrub button.on{background:var(--hi)}
.desk-film .box{background:var(--panel);border-radius:16px;box-shadow:var(--shadow-card);overflow:hidden}
.desk-film .pad2{padding:16px 18px 12px}
.desk-film .lines li{display:flex;align-items:center;gap:12px;padding:12px 18px;border-top:1px solid var(--rule)}
.desk-film .lines li>div:first-child{flex:1;min-width:0}
.desk-film .lines li .ty-note{margin-top:2px;color:var(--ink-3)}
.desk-film .lines li.warnish{background:var(--warn-bg)}
.desk-film .lines li.failish{background:var(--cut-bg)}
.desk-film .lines li .acts{gap:6px;flex:none}
.desk-film .tag{display:inline-flex;align-items:center;padding:3px 9px;border-radius:var(--r-pill);background:var(--raise);color:var(--ink-3);white-space:nowrap}
.desk-film .tag.ok{background:var(--ok-bg);color:var(--ok)}
.desk-film .tag.warn{background:var(--warn-bg);color:var(--warn)}
.desk-film .tag.fail{background:var(--cut-bg);color:var(--cut)}
.desk-film .tag.ac{background:var(--ac-bg);color:var(--ac-soft)}
.desk-film .btn.sm{min-height:32px;padding:5px 12px}
.desk-film .sec{margin-top:32px}
.desk-film .sec>header{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px 12px;margin-bottom:14px}
.desk-film .vers{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 16px}
.desk-film .ver{display:grid;grid-template-columns:112px minmax(0,1fr) auto;gap:14px;align-items:center;padding:8px 14px 8px 8px;border-radius:14px;background:var(--panel);box-shadow:var(--shadow-card)}
.desk-film .ver-select{display:contents;text-align:left;cursor:pointer}
.desk-film .ver-hit{display:flex;align-items:center;gap:14px;min-width:0;grid-column:1/3;padding:0;border:0;background:none;text-align:left;color:inherit}
.desk-film .ver .cv{flex:0 0 112px;aspect-ratio:16/10;border-radius:6px;overflow:hidden;background:var(--raise);display:grid;place-items:center;color:var(--ink-3)}
.desk-film .ver .cv img{width:100%;height:100%;object-fit:cover;display:block}
.desk-film .ver .meta{min-width:0}
.desk-film .ver .meta b{display:block}
.desk-film .ver .meta .ty-note{margin-top:2px;color:var(--ink-3)}
.desk-film .film-bar-slot{min-height:84px;margin-top:20px}
.desk-film .film-bar-slot:empty{display:block;min-height:76px;pointer-events:none}
.desk-film .film-note-banner{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:14px;padding:10px 14px;border-radius:var(--r-md);background:var(--warn-bg);color:var(--warn)}
.film-compare{display:grid;gap:16px}
.film-compare-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
.film-compare-pane{border:1px solid var(--rule);border-radius:var(--r-md);padding:12px;background:var(--panel-2);display:grid;gap:8px;min-width:0}
.film-compare-pane .pic{aspect-ratio:16/9;border-radius:var(--r-sm);overflow:hidden;background:var(--media-bg);display:grid;place-items:center;color:var(--media-muted)}
.film-compare-pane img,.film-compare-pane video{width:100%;height:100%;object-fit:cover;display:block}
.film-compare-list{display:grid;gap:6px}
.film-compare-row{display:flex;justify-content:space-between;gap:8px;padding:6px 0;border-top:1px solid var(--rule)}
dialog.film-compare-dialog{width:min(780px,calc(100vw - 24px));max-height:90dvh;padding:20px;background:var(--panel);color:var(--ink);border-radius:var(--r-lg);box-shadow:var(--shadow-modal)}
dialog.film-compare-dialog header{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:14px}
@media (hover:hover){
  .desk-film .steps button:hover{background:var(--panel-2)}
  .desk-film .big:hover{transform:scale(1.05)}
  .desk-film .ver:hover{box-shadow:var(--shadow-hover)}
  .desk-film .crumb button:hover{text-decoration:underline}
  .desk-film .scrub button:not(.on):hover{background:color-mix(in srgb,var(--media-ink) 38%,transparent)}
}
@media (max-width:1180px){
  .desk-film .two{grid-template-columns:minmax(0,1fr)}
  .desk-film .vers{grid-template-columns:minmax(0,1fr)}
}
@media (max-width:760px){
  .desk-film .hd{flex-wrap:wrap;align-items:flex-start;margin-bottom:16px}
  .desk-film .hd>div:first-child{flex:1 1 164px}
  .desk-film .hd>.acts{flex:1 1 100%}
  .desk-film .seg3{display:flex;width:100%}
  .desk-film .seg3 button{flex:1;min-height:40px;padding:6px 4px}
  .desk-film .steps{gap:0;padding:5px}
  .desk-film .steps button{flex-direction:column;gap:5px;min-height:62px;padding:7px 2px 6px;text-align:center}
  .desk-film .steps .im{flex:0 0 28px;height:28px;width:42px}
  .desk-film .steps .tx{max-width:100%}
  .desk-film .steps .tx .ty-note{display:none}
  .desk-film .player .pic{aspect-ratio:16/9}
  .desk-film .sec{margin-top:28px}
  .desk-film .ver{grid-template-columns:96px minmax(0,1fr) auto;gap:12px}
  .desk-film .ver-hit{gap:12px}
  .desk-film .ver .cv{flex-basis:96px}
  .desk-film .btn.sm{min-height:40px;padding:8px 12px}
  .desk-film .lines li{flex-wrap:wrap}
  .desk-film .lines li>div:first-child{flex:1 1 160px}
  .desk-film .film-bar-slot:empty{min-height:68px}
  .film-compare-grid{grid-template-columns:minmax(0,1fr)}
}
`;

const SCRUB_WEIGHTS = [3.2, 2.8, 4.1, 2.6, 3.4, 2.9, 2.4, 3.0, 2.7, 3.3, 2.2, 2.6, 3.6, 2.5, 3.1, 2.8, 2.4, 2.4];
const BAR_HEIGHTS = [30, 58, 86, 100, 74, 90, 52, 34];

const PLAY_ICON = '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>';
const PAUSE_ICON = '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/></svg>';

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
  return dayLabel ? `${dayLabel} ${sourceLabel}` : sourceLabel;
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
    const at = Number.isFinite(Number(check.atSeconds)) ? Math.max(0, Number(check.atSeconds) - 2) : 0;
    return `<button class="btn ty-note sm" type="button" data-seek="${at}">${esc(check.actionLabel || '听这里')}</button>`;
  }
  if (check.status === 'fail') {
    return `<div class="acts"><span class="tag ty-label fail">没过</span><button class="btn ty-note sm" type="button" data-recheck="${esc(versionId)}">重查</button></div>`;
  }
  if (check.status === 'pass') return '<span class="tag ty-label ok">通过</span>';
  return '<span class="tag ty-label">未核对</span>';
}

function validateFilmList(data) {
  if (!data || !Array.isArray(data.versions)) throw new Error('invalid');
  return data;
}

function openCompareDialog(current, other, trigger) {
  const dialog = document.createElement('dialog');
  dialog.className = 'film-compare-dialog';
  dialog.setAttribute('aria-label', '两版并排比较');
  const pane = ver => {
    const img = safeMedia(ver.posterSrc || ver.cover);
    const vid = safeVideo(ver.mediaSrc || ver.previewRef);
    const checks = Array.isArray(ver.checks) ? ver.checks : [];
    const media = vid
      ? `<video src="${esc(vid)}" controls playsinline preload="metadata"${img ? ` poster="${esc(img)}"` : ''}></video>`
      : img
        ? `<img src="${esc(img)}" alt="${esc(ver.label || '成片')}">`
        : `<span>${glyph('video')}</span>`;
    return `<section class="film-compare-pane">
      <div class="pic">${media}</div>
      <div><b class="ty-row-title">${esc(ver.label || `第 ${ver.versionNumber || ''} 版`)}</b>
      <small class="ty-note">${esc(formatVersionNote(ver))}</small></div>
      <div class="ty-note">时长 ${formatClock(ver.durationSeconds)}</div>
      <div class="film-compare-list">${checks.map(c =>
        `<div class="film-compare-row"><span class="ty-note">${esc(c.title)}</span><span class="tag ty-label ${c.status === 'pass' ? 'ok' : c.status === 'fail' ? 'fail' : c.status === 'warn' ? 'warn' : ''}">${c.status === 'pass' ? '通过' : c.status === 'fail' ? '没过' : c.status === 'warn' ? '要听' : '未核对'}</span></div>`
      ).join('')}</div>
    </section>`;
  };
  dialog.innerHTML = `<header><h2 class="sec-title ty-section-title">两版并排比较</h2>
    <button type="button" autofocus class="icon-button" aria-label="关闭">×</button></header>
    <div class="film-compare"><div class="film-compare-grid">${pane(current)}${pane(other)}</div></div>`;
  dialog.querySelector('button').onclick = () => dialog.close();
  dialog.addEventListener('close', () => dialog.remove(), {once: true});
  document.body.append(dialog);
  openDialog(dialog, trigger);
}

export function mount(ctx) {
  const {root, draft, signal} = ctx;
  const css = new CSSStyleSheet();
  css.replaceSync(styles);
  document.adoptedStyleSheets.push(css);
  ctx.onDispose(() => {
    stopPlayback();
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
    <ol class="steps" data-design-id="film-steps" data-design-component="stepbar" aria-label="做到哪一步" data-steps></ol>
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

  let listData = null;
  let current = null;
  let playTime = 0;
  let playing = false;
  let timer = null;
  let lastReadNote = '';

  function stopPlayback() {
    playing = false;
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
    const video = results.querySelector('video');
    if (video && !video.paused) video.pause();
  }

  function updatePlayerChrome() {
    if (!current) return;
    const dur = Math.max(1, Number(current.durationSeconds) || 54);
    const label = current.label || `第 ${current.versionNumber || 1} 版`;
    const tc = results.querySelector('[data-tc]');
    if (tc) tc.textContent = playing ? `${label}，${formatClock(playTime)} / ${formatClock(dur)}` : `${label}，${formatClock(playTime || dur)}`;
    const playBtn = results.querySelector('[data-play]');
    if (playBtn) {
      playBtn.dataset.playing = playing ? 'true' : 'false';
      playBtn.setAttribute('aria-label', playing ? '暂停' : '播放');
      playBtn.innerHTML = playing ? PAUSE_ICON : PLAY_ICON;
    }
    const ratio = playTime > 0 ? Math.min(1, playTime / dur) : (5 / SCRUB_WEIGHTS.length);
    const bars = [...results.querySelectorAll('.scrub button')];
    const lit = Math.max(1, Math.round(ratio * bars.length));
    bars.forEach((b, i) => b.classList.toggle('on', i < lit));
  }

  function seekTo(seconds, autoPlay = true) {
    if (!current) return;
    const dur = Math.max(1, Number(current.durationSeconds) || 54);
    playTime = Math.max(0, Math.min(dur, Number(seconds) || 0));
    const video = results.querySelector('video');
    if (video) video.currentTime = playTime;
    if (autoPlay) startPlayback();
    else updatePlayerChrome();
  }

  function startPlayback() {
    if (!current) return;
    stopPlayback();
    playing = true;
    const video = results.querySelector('video');
    if (video) {
      video.play().catch(() => {});
    }
    const dur = Math.max(1, Number(current.durationSeconds) || 54);
    timer = setInterval(() => {
      if (video && Number.isFinite(video.currentTime) && !video.paused) {
        playTime = video.currentTime;
      } else {
        playTime += 0.25;
      }
      if (playTime >= dur) {
        playTime = dur;
        stopPlayback();
      }
      updatePlayerChrome();
    }, 250);
    updatePlayerChrome();
  }

  function paintSteps() {
    const info = listData?.steps || {};
    const unreadable = info.state === 'unreadable';
    const countText = unreadable ? '没读到' : ((info.videos != null || info.photos != null)
      ? `${info.videos || 0} 段视频，${info.photos || 0} 张照片`
      : '已连好素材');
    const selText = unreadable ? '没读到' : (info.selectedCount != null ? `${info.selectedCount} 个，已确认` : '已确认');
    const trackText = unreadable ? '没读到' : (info.trackTitle || '配乐已定');
    const latestNote = unreadable ? '没读到' : (current ? (current.stepNote || formatVersionNote(current).replace(/，.*/, '')) : '还没导出');
    const curVerText = unreadable ? '没读到' : (current ? `${current.label || `第 ${current.versionNumber || 1} 版`}等你看` : '还没出片');
    const thumb = (src, fallbackIcon) => {
      const safe = safeMedia(src);
      return safe ? `<img src="${esc(safe)}" alt="" loading="lazy">` : glyph(fallbackIcon);
    };
    const doneCls = unreadable ? '' : 'done';
    const stepDefs = [
      ['files', doneCls, '素材', countText, thumb(info.stepCovers?.files || info.cover, 'photo')],
      ['shots', doneCls, '挑镜头', selText, thumb(info.stepCovers?.shots || info.cover, 'video')],
      ['cut', doneCls, '配乐卡点', trackText, `<span class="bars" aria-hidden="true">${BAR_HEIGHTS.map(h => `<i style="height:${h}%"></i>`).join('')}</span>`],
      ['edit', doneCls, '精修', latestNote, thumb(info.stepCovers?.edit || current?.posterSrc, 'scissors')],
      ['film', 'cur', '成片', curVerText, thumb(info.stepCovers?.film || current?.posterSrc || info.cover, 'video')],
    ];
    stepsEl.innerHTML = stepDefs.map(([goTarget, cls, label, note, media]) =>
      `<li class="${cls}"><button type="button"${cls === 'cur' ? ' aria-current="step"' : ''} data-go="${goTarget}">
        <span class="im">${media}</span>
        <span class="tx"><span class="${cls === 'cur' ? 'ty-row-title' : 'ty-body'}">${esc(label)}</span><span class="ty-note">${esc(note)}</span></span>
      </button></li>`
    ).join('');
  }

  function paintResults() {
    if (!listData) return;
    titleEl.textContent = listData.projectTitle || ctx.project?.title || '成片';
    wsEl.textContent = listData.workspaceLabel || '项目';
    const mode = listData.sourceMode === 'script' ? 'script' : listData.sourceMode === 'direct' ? 'direct' : 'shots';
    for (const btn of root.querySelectorAll('.seg3 button')) {
      btn.setAttribute('aria-pressed', btn.dataset.go === mode ? 'true' : 'false');
    }

    const allVersions = listData.versions;
    const filter = draft.versionFilter;
    const versions = filter
      ? allVersions.filter(v => v.sourceKind === filter || v.state === filter)
      : allVersions;

    if (!allVersions.length) {
      current = null;
      paintSteps();
      results.innerHTML = ctx.stateBlock('empty', {action: 'edit', label: '去精修'});
      return;
    }
    if (!versions.length) {
      current = null;
      paintSteps();
      results.innerHTML = ctx.stateBlock('filtered', {filter});
      return;
    }

    const wantedId = draft.versionId || listData.currentVersionId || versions[0].versionId;
    current = versions.find(v => v.versionId === wantedId) || versions[0];
    paintSteps();

    const prevCount = Math.max(0, allVersions.length - 1);
    const subNote = current.subNote || `${formatVersionNote(current)}${prevCount > 0 ? `，前面 ${prevCount} 版都还在` : ''}`;
    const poster = safeMedia(current.posterSrc || current.cover);
    const videoSrc = safeVideo(current.mediaSrc || current.previewRef);
    const checks = Array.isArray(current.checks) ? current.checks : [];
    const dur = Math.max(1, Number(current.durationSeconds) || 54);
    const verLabel = current.label || `第 ${current.versionNumber || 1} 版`;

    const mediaHtml = videoSrc
      ? `<video src="${esc(videoSrc)}" playsinline preload="metadata"${poster ? ` poster="${esc(poster)}"` : ''}></video>`
      : poster
        ? `<img src="${esc(poster)}" alt="${esc(verLabel)}">`
        : `<div class="no-media">${glyph('video')}<span class="ty-note">暂时没有预览画面</span></div>`;

    const checksHtml = checks.length
      ? checks.map(c => `<li class="${c.status === 'warn' ? 'sel warnish' : c.status === 'fail' ? 'failish' : ''}">
          <div><b class="ty-row-title">${esc(c.title)}</b><small class="ty-note">${esc(c.detail || '')}</small></div>
          ${checkStatusTag(c, current.versionId)}
        </li>`).join('')
      : `<li><div><b class="ty-row-title">还没检查</b><small class="ty-note">导出完成后会自动核对声音、画面、时长和字幕</small></div><span class="tag ty-label">未核对</span></li>`;

    results.innerHTML = `${lastReadNote ? `<div class="film-note-banner ty-note" role="status"><span>${esc(lastReadNote)}</span><button type="button" class="btn sm" data-retry>再试一次</button></div>` : ''}
      <div class="hd" data-design-id="film-sub" data-design-component="screen-head">
        <div>
          <h2 class="sec-title ty-secondary-page-title">${esc(subHeading(current, allVersions.length))}</h2>
          <small class="ty-note">${esc(subNote)}</small>
        </div>
      </div>
      <div class="two">
        <div class="player low" data-design-id="film-player" data-design-component="player">
          <div class="pic">
            ${mediaHtml}
            <small class="tc ty-label" data-tc>${esc(verLabel)}，${formatClock(dur)}</small>
            <button class="big" type="button" data-play aria-label="播放">${PLAY_ICON}</button>
          </div>
          <div class="scrub" role="group" aria-label="播放进度">
            ${SCRUB_WEIGHTS.map((w, i) => `<button type="button" data-scrub="${i}" style="--w:${w}" class="${i < 5 ? 'on' : ''}" aria-label="跳到第 ${i + 1} 段"></button>`).join('')}
          </div>
        </div>
        <div class="film-checks-slot" data-slot="checks">
          <aside class="box" data-film-checks aria-label="自动检查">
            <div class="pad2"><h3 class="ty-card-title">自动检查</h3></div>
            <ul class="lines">${checksHtml}</ul>
          </aside>
        </div>
      </div>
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
                ? '<span class="tag ty-label ac">正在看</span>'
                : `<button class="btn ty-note sm" type="button" data-compare="${esc(v.versionId)}">比一比</button>`}
            </li>`;
          }).join('')}
        </ul>
      </section>`;
  }

  async function selectVersion(versionId) {
    if (!versionId) return;
    stopPlayback();
    playTime = 0;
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
        paintResults();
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
      lastReadNote = '';
      listData = value;
      paintResults();
    }, {stoppable: true});
  }

  root.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button || button.closest('[data-slot="bar"]')) return;
    const {go, stateAction, select, compare, seek, recheck, scrub} = button.dataset;
    if ('play' in button.dataset) {
      if (playing) stopPlayback();
      else startPlayback();
      updatePlayerChrome();
    } else if (seek != null) {
      seekTo(Number(seek), true);
    } else if (scrub != null) {
      const dur = Math.max(1, Number(current?.durationSeconds) || 54);
      const frac = (Number(scrub) + 1) / SCRUB_WEIGHTS.length;
      seekTo(dur * frac, false);
    } else if (select) {
      selectVersion(select);
    } else if (compare && current) {
      const other = listData?.versions?.find(v => v.versionId === compare);
      if (other) openCompareDialog(current, other, button);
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
      ctx.go(go);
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

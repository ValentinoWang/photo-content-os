/* Bottom save-version bar slot (data-slot="bar") for the script-direct screen (S06b). */
import {FAILURE_COPY, failureMessage, mmss, outputDurationSec, writtenCount} from '/direct-view.js';
import {run as deskRun, toldOr} from '/ui/desk.js';

const STYLES = `
.dr-bar{display:flex;align-items:center;gap:8px;width:100%;max-width:100%;min-width:0;padding:10px 12px 10px 20px;border-radius:16px;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-float),inset 0 0 0 1px var(--rule);font-family:var(--f-ui)}
.dr-bar-copy{flex:1 1 auto;min-width:0}
.dr-bar-head{display:block;color:var(--ink);overflow-wrap:anywhere}
.dr-bar-note{display:block;margin-top:1px;color:var(--ink-3);font-family:var(--f-tx);overflow-wrap:anywhere}
.dr-bar-note.dr-warn{color:var(--warn)}
.dr-bar-note.dr-ok{color:var(--ok)}
.dr-bar-acts{display:flex;align-items:center;gap:8px;flex:0 0 auto}
.dr-bar .dr-bar-btn{min-height:42px;white-space:nowrap;box-shadow:none}
.dr-bar .dr-bar-btn.pri{padding:9px 20px;border-color:var(--ac-soft);background:var(--ac-soft);color:var(--on-ac)}
.dr-bar .dr-bar-btn:disabled,.dr-bar .dr-bar-btn.pri:disabled{opacity:1;border-color:var(--rule);background:var(--panel-2);color:var(--ink-3);cursor:not-allowed;box-shadow:none;transform:none}
@media (hover:hover){
  .dr-bar .dr-bar-btn.pri:not(:disabled):hover{border-color:var(--ac-hover);background:var(--ac-hover);color:var(--on-ac)}
}
@media (max-width:860px){
  .dr-bar{flex-wrap:wrap;gap:8px;padding:10px;border-radius:20px}
  .dr-bar-copy{flex:1 1 100%;padding:0 4px}
  .dr-bar-acts{flex:1 1 100%;flex-wrap:wrap}
  .dr-bar .dr-bar-btn{flex:1 1 0;min-height:42px;padding:8px 10px}
}
`;

const DELIVER_POLL_MS = 2000;
const SHOW_REFRESH_MS = 20000;
const SAVE_KEEP_MSG = '成片还在，不用重新合成';

const esc = value => String(value ?? '').replace(/[&<>"']/g, ch =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));

function formatHm(raw) {
  if (!raw) return '';
  const dt = new Date(raw);
  if (!Number.isFinite(dt.getTime())) return '';
  return `${String(dt.getHours()).padStart(2, '0')}:${String(dt.getMinutes()).padStart(2, '0')}`;
}

function shotNum(shot, index) {
  const num = Number(shot?.shotId);
  return Number.isFinite(num) && num > 0 ? String(num) : String(index + 1);
}

function staleEditedShot(job) {
  if (!job) return null;
  const output = job.output || {};
  const composedMs = output.composedAt ? Date.parse(output.composedAt) : NaN;
  const shots = Array.isArray(job.shots) ? job.shots : [];
  if (output.status === 'ready' && Number.isFinite(composedMs)) {
    const newer = shots.filter(s => s.renderedAt && Date.parse(s.renderedAt) > composedMs);
    if (!newer.length) return null;
    return newer.sort((a, b) => Date.parse(b.renderedAt) - Date.parse(a.renderedAt))[0];
  }
  if (output.status === 'none' && (output.revision > 0 || Number.isFinite(composedMs))) {
    const withInstr = shots.find(s => s.lastInstruction);
    if (withInstr) return withInstr;
    const latest = [...shots].filter(s => s.renderedAt).sort((a, b) => Date.parse(b.renderedAt) - Date.parse(a.renderedAt))[0];
    return latest || shots[0] || null;
  }
  return null;
}

function isSilentOutput(job) {
  if (!job || job.kind === 'promo') return false;
  return job.output?.kind === 'silent';
}

function outputKeyOf(job) {
  if (!job) return '';
  const out = job.output || {};
  return `${job.jobId || ''}\0${out.status || ''}\0${out.revision || 0}\0${out.composedAt || ''}`;
}

function versionLabel(listData, versionId) {
  if (!versionId) return '这一版';
  const versions = Array.isArray(listData?.versions) ? listData.versions : [];
  const ver = versions.find(v => v?.versionId === versionId);
  if (ver) {
    const raw = typeof ver.label === 'string' ? ver.label.trim() : '';
    if (raw) return raw;
    const num = Number(ver.versionNumber);
    if (Number.isFinite(num) && num > 0) return `第 ${num} 版`;
  }
  return '这一版';
}

function ensurePeriod(text) {
  const s = String(text || '').trim();
  if (!s) return '';
  return /[。！？]$/.test(s) ? s : `${s}。`;
}

function mapSaveError(error) {
  const code = String(error?.code || '').toLowerCase();
  const status = Number(error?.status) || 0;
  const told = typeof error?.told === 'string' ? error.told.trim() : '';

  if (code === 'output_not_ready') {
    return '成片还没合成好，先合成再试';
  }
  if (
    code === 'disk_full' || code === 'no_space' || code === 'enospc' ||
    code === 'insufficient_storage' || status === 507 ||
    /盘满|空间不足|没有空间/.test(told)
  ) {
    return `硬盘满了，腾出空间再试一次。${SAVE_KEEP_MSG}`;
  }
  if (
    code === 'folder_denied' || code === 'denied' || code === 'permission_denied' || code === 'eacces' ||
    status === 403 || /权限|不让读|不让写/.test(told)
  ) {
    return `没有写入权限，检查一下文件夹权限再试。${SAVE_KEEP_MSG}`;
  }
  if (code === 'film_unreadable' || code === 'films_unreadable') {
    return `成片文件读不到，再试一次。${SAVE_KEEP_MSG}`;
  }
  if (
    error?.state === 'offline' || error?.state === 'timeout' ||
    code === 'offline' || code === 'timeout'
  ) {
    return `没连上制作台，再试一次。${SAVE_KEEP_MSG}`;
  }
  const base = toldOr(error, '没存上，再试一次');
  return `${ensurePeriod(base)}${SAVE_KEEP_MSG}`;
}

function mapComposeError(error) {
  if (error?.code && Object.hasOwn(FAILURE_COPY, error.code)) return FAILURE_COPY[error.code];
  const map = {
    job_busy: '任务正在忙，等它停下来再试',
    shots_not_ready: '还有镜头没写完，写完就能合成',
    output_not_ready: '成片还没合成好',
  };
  if (error?.code && Object.hasOwn(map, error.code)) return map[error.code];
  return toldOr(error, error?.code ? failureMessage(error.code) : '没开始合成，再试一次');
}

function composingElapsedSec(job, fallbackStartMs) {
  const raw = job?.output?.startedAt || job?.updatedAt || '';
  const parsed = raw ? Date.parse(raw) : NaN;
  const start = Number.isFinite(parsed) && parsed <= Date.now() + 2000 ? parsed : fallbackStartMs;
  if (!Number.isFinite(start)) return 0;
  return Math.max(0, Math.floor((Date.now() - start) / 1000));
}

function deliverView(listData, listError, savedVerId) {
  if (listError && !listData) {
    return {
      note: '交回状态没读到，稍后再看',
      noteTone: 'dr-warn',
      secondary: [{action: 'retry-read', label: '再读一次'}],
      primary: savedVerId ? {action: 'view-film', label: '看成片'} : null,
    };
  }
  const deliver = listData?.deliver && typeof listData.deliver === 'object' ? listData.deliver : null;
  const dState = deliver?.state || 'none';
  const dAvail = Boolean(deliver?.available);
  const dReread = Boolean(deliver?.reread);
  const dRehandoff = Boolean(deliver?.rehandoff);
  const dMsg = typeof deliver?.message === 'string' ? deliver.message.trim() : '';
  const dVerId = deliver?.versionId || null;
  const dTime = formatHm(deliver?.at);
  const label = versionLabel(listData, savedVerId);

  if (dState === 'sending') {
    return {
      note: dMsg || '正在交回',
      noteTone: '',
      secondary: [],
      primary: savedVerId ? {action: 'view-film', label: '看成片'} : null,
    };
  }
  if (dState === 'waiting') {
    return {
      note: dMsg.includes('断网了，连上会接着传') ? dMsg : '断网了，连上会接着传',
      noteTone: 'dr-warn',
      secondary: [],
      primary: savedVerId ? {action: 'view-film', label: '看成片'} : null,
    };
  }
  if (dState === 'delivered') {
    const deliveredHere = Boolean(dVerId && savedVerId && dVerId === savedVerId);
    const note = deliveredHere
      ? `${label}已交回${dTime ? `，${dTime}` : ''}`
      : `这件任务已经交过${versionLabel(listData, dVerId)}，新的一版先存在这台电脑`;
    return {
      note,
      noteTone: deliveredHere ? 'dr-ok' : 'dr-warn',
      secondary: [],
      primary: savedVerId
        ? {action: 'view-film', label: deliveredHere || !dAvail ? '看成片' : '看成片，交回'}
        : null,
    };
  }
  if (dState === 'failed') {
    if (dAvail) {
      return {
        note: dMsg || '交回没做成，再试一次',
        noteTone: 'dr-warn',
        secondary: [],
        primary: savedVerId ? {action: 'view-film', label: '看成片，交回'} : null,
      };
    }
    if (dReread) {
      // Unreadable delivery state: offer reread without collapsing to local-only.
      return {
        note: dMsg || '交回状态没读到，稍后再看',
        noteTone: 'dr-warn',
        secondary: savedVerId ? [{action: 'view-film', label: '看成片'}] : [],
        primary: {action: 'retry-read', label: '再读一次'},
      };
    }
    if (dRehandoff) {
      // Planner must re-handoff: only show 看看交过来没有 here, no dead primary button.
      return {
        note: dMsg || '没交成，到策划台重新交过来以后再交',
        noteTone: 'dr-warn',
        secondary: [
          {action: 'back', label: '回去再改'},
          {action: 'retry-read', label: '看看交过来没有'},
        ],
        primary: null,
      };
    }
    // Both reread and rehandoff are false: follow film-submit.js and keep only 回去再改.
    return {
      note: dMsg || '这一版先不能交回',
      noteTone: 'dr-warn',
      secondary: [{action: 'back', label: '回去再改'}],
      primary: null,
    };
  }
  if (dAvail && dState === 'ready') {
    return {
      note: '存好了，去成片页看一眼就能交回',
      noteTone: 'dr-ok',
      secondary: [],
      primary: savedVerId ? {action: 'view-film', label: '看成片，交回'} : null,
    };
  }
  return {
    note: '随时能找回这一版',
    noteTone: '',
    secondary: [],
    primary: savedVerId ? {action: 'view-film', label: '看成片'} : null,
  };
}

export function mount(ctx) {
  const {root, signal} = ctx;
  const css = new CSSStyleSheet();
  css.replaceSync(STYLES);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, css];

  let disposed = false;
  let showData = null; // {job, form, film}
  let showError = '';
  let showLoadedForKey = '';
  let lastShowAt = 0;
  let listData = null;
  let listError = '';
  let stateInFlight = null;
  let listInFlight = null;
  let deliverPollTimer = null;
  let composeClockTimer = null;
  let composingStartMs = NaN;
  let lastOutputKey = '';
  let saving = false;
  let composingReq = false;
  let saveError = '';
  let composeError = '';
  let changedNotice = false;
  let reloadingAfterChange = false;
  let suppressClearOnce = false;
  let justSaved = null; // {versionId, again}
  let saveKey = '';
  let saveKeyTarget = '';
  let lastRenderSig = '';

  function getSnap() {
    return ctx.direct?.data?.() || null;
  }

  function stopDeliverPoll() {
    if (deliverPollTimer) {
      clearTimeout(deliverPollTimer);
      deliverPollTimer = null;
    }
  }

  function syncDeliverPoll() {
    stopDeliverPoll();
    if (disposed || signal.aborted) return;
    const state = listData?.deliver?.state;
    if (state === 'sending' || state === 'waiting') {
      deliverPollTimer = setTimeout(() => {
        deliverPollTimer = null;
        if (!disposed && !signal.aborted) loadList({silent: true});
      }, DELIVER_POLL_MS);
    }
  }

  function stopComposeClock() {
    if (composeClockTimer) {
      clearInterval(composeClockTimer);
      composeClockTimer = null;
    }
  }

  function syncComposeClock(active, job) {
    if (!active) {
      composingStartMs = NaN;
      stopComposeClock();
      return;
    }
    if (!Number.isFinite(composingStartMs)) {
      const parsed = Date.parse(job?.output?.startedAt || job?.updatedAt || '');
      composingStartMs = Number.isFinite(parsed) && parsed <= Date.now() + 2000 ? parsed : Date.now();
    }
    if (composeClockTimer) return;
    composeClockTimer = setInterval(() => {
      if (disposed || signal.aborted) {
        stopComposeClock();
        return;
      }
      const curJob = getSnap()?.job;
      if (curJob?.output?.status !== 'composing') {
        stopComposeClock();
        return;
      }
      const headEl = root.querySelector('[data-df-head]');
      if (headEl) {
        const nextText = `正在合成，已用 ${mmss(composingElapsedSec(curJob, composingStartMs))}`;
        if (headEl.textContent !== nextText) headEl.textContent = nextText;
      }
    }, 1000);
  }

  function computeView(snap) {
    const job = snap?.job;
    if (!job || (snap.step != null && snap.step !== 3)) return null;

    const shots = Array.isArray(job.shots) ? job.shots : [];
    const total = shots.length;
    const done = writtenCount(shots);
    const remaining = Math.max(0, total - done);
    const output = job.output || {};
    const outStatus = output.status || 'none';
    const curKey = outputKeyOf(job);

    // 6b: currently composing — show elapsed time, no primary button.
    if (outStatus === 'composing' || composingReq) {
      const secs = composingElapsedSec(job, Number.isFinite(composingStartMs) ? composingStartMs : Date.now());
      return {
        composing: true,
        head: `正在合成，已用 ${mmss(secs)}`,
        note: '可以离开这一页，好了就能存成一版',
        noteTone: '',
        secondary: [],
        primary: null,
      };
    }

    // 6a: shots not finished — show remaining count, no primary button.
    if (total === 0 || done < total) {
      return {
        composing: false,
        head: remaining > 0 ? `还差 ${remaining} 镜` : '还没有分镜',
        note: '写完就能合成成片',
        noteTone: '',
        secondary: [],
        primary: null,
      };
    }

    // 6c: compose failed — show real reason and 重新合成.
    if (outStatus === 'failed' || (job.status === 'failed' && outStatus !== 'ready')) {
      const reason = composeError || failureMessage(job.failureCode) || '没做成，可以再试一次';
      return {
        composing: false,
        head: '没合成成',
        note: reason,
        noteTone: 'dr-warn',
        secondary: [],
        primary: {action: 'compose', label: '重新合成'},
      };
    }

    // 5: composed previously, then a shot was edited —成片还是旧的.
    const staleShot = staleEditedShot(job);
    if (staleShot) {
      const idx = shots.indexOf(staleShot);
      const num = shotNum(staleShot, idx >= 0 ? idx : 0);
      return {
        composing: false,
        head: `第 ${num} 镜改过了，成片还是旧的`,
        note: composeError || '重新合成后再存，不花钱',
        noteTone: 'dr-warn',
        secondary: [],
        primary: {action: 'compose', label: '重新合成'},
      };
    }

    // 6d: all shots written, not yet composed.
    if (outStatus !== 'ready') {
      return {
        composing: false,
        head: '画面都写好了，合成一下就能看',
        note: composeError || '合成不花钱，好了就能存',
        noteTone: composeError ? 'dr-warn' : '',
        secondary: [],
        primary: {action: 'compose', label: '合成成片'},
      };
    }

    // Output claims ready — inspect direct.show film metadata.
    const film = showData?.film && typeof showData.film === 'object' ? showData.film : null;
    const digest = typeof film?.outputDigest === 'string' && film.outputDigest.trim() ? film.outputDigest.trim() : '';
    const hasShowForKey = Boolean(film) && showLoadedForKey === curKey;
    const isMissing = Boolean(film && (film.missing === true || (hasShowForKey && !digest)));

    // 8a: output file missing on disk — never claim unsaved.
    if (isMissing) {
      return {
        composing: false,
        head: '成片文件不见了',
        note: composeError || '重新合成一份就能看、能存',
        noteTone: 'dr-warn',
        secondary: [],
        primary: {action: 'compose', label: '重新合成'},
      };
    }

    // Unreadable direct.show — never collapse to missing or unsaved.
    if (showError && !film) {
      return {
        composing: false,
        head: '成片信息没读到',
        note: showError,
        noteTone: 'dr-warn',
        secondary: [],
        primary: {action: 'retry-read', label: '再试一次'},
      };
    }

    const outSec = outputDurationSec(job, snap?.mediaDuration);
    const clock = outSec != null ? mmss(outSec) : '';
    const silent = isSilentOutput(job);
    const headBase = clock
      ? (silent ? `成片 ${clock}，没有声音` : `成片 ${clock}`)
      : (silent ? '成片（时长没读到），没有声音' : '成片（时长没读到）');

    // 4: output changed elsewhere before save — re-read, do not auto-save.
    if (changedNotice) {
      return {
        composing: false,
        head: '成片刚换过，看一眼再存',
        note: reloadingAfterChange ? '正在读取最新成片' : '已换成最新的一份，看一眼再存',
        noteTone: 'dr-warn',
        secondary: [],
        primary: {action: 'save', label: '存成一版', disabled: reloadingAfterChange || !digest},
      };
    }

    // 8b: save failed — keep real reason and offer retry without re-composing.
    if (saveError) {
      return {
        composing: false,
        head: '没存上',
        note: saveError,
        noteTone: 'dr-warn',
        secondary: [],
        primary: {action: 'save', label: '再试一次', disabled: !digest},
      };
    }

    // 2a: saving in flight — show 在存 and prevent double clicks.
    if (saving) {
      return {
        composing: false,
        head: headBase,
        note: '正在存这一版，稍等',
        noteTone: '',
        secondary: [],
        primary: {action: 'save', label: '在存', disabled: true},
      };
    }

    // 2b / 3: saved (either just saved this visit or already saved for this digest).
    const savedVerId = justSaved?.versionId || (film?.saved && film?.versionId ? film.versionId : null);
    if (savedVerId) {
      const label = versionLabel(listData, savedVerId);
      const dv = deliverView(listData, listError, savedVerId);
      let head = headBase;
      let note = dv.note;
      let noteTone = dv.noteTone;
      if (justSaved?.again) {
        head = `这一版存过了，是${label}`;
      } else if (justSaved) {
        head = `存成${label}了`;
        if (silent && !noteTone) note = '没有声音，一样能看、能存';
      } else {
        note = dv.noteTone ? dv.note : `这一版存过了，是${label}`;
      }
      return {
        composing: false,
        head,
        note,
        noteTone,
        secondary: dv.secondary,
        primary: dv.primary,
      };
    }

    // 1 / 7: composed, ready, not yet saved.
    return {
      composing: false,
      head: headBase,
      note: '存下来以后，随时能找回这一版',
      noteTone: '',
      secondary: [],
      primary: {action: 'save', label: '存成一版', disabled: !digest},
    };
  }

  function render() {
    if (disposed || signal.aborted) return;
    const snap = getSnap();
    const view = computeView(snap);
    if (!view) {
      syncComposeClock(false, null);
      if (lastRenderSig !== '') {
        lastRenderSig = '';
        root.replaceChildren();
      }
      return;
    }

    syncComposeClock(view.composing, snap?.job);

    const sig = JSON.stringify([
      view.composing ? 'composing' : view.head,
      view.note,
      view.noteTone,
      view.secondary,
      view.primary,
    ]);
    if (sig === lastRenderSig) {
      if (view.composing) {
        const headEl = root.querySelector('[data-df-head]');
        if (headEl && headEl.textContent !== view.head) headEl.textContent = view.head;
      }
      return;
    }
    lastRenderSig = sig;

    const secsHtml = view.secondary.map(btn =>
      `<button type="button" class="btn dr-bar-btn ty-body" data-df-${esc(btn.action)}${btn.disabled ? ' disabled' : ''}>${esc(btn.label)}</button>`
    ).join('');
    const priHtml = view.primary
      ? `<button type="button" class="btn dr-bar-btn pri ty-row-title" data-df-${esc(view.primary.action)}${view.primary.disabled ? ' disabled' : ''}>${esc(view.primary.label)}</button>`
      : '';
    const actsHtml = (secsHtml || priHtml)
      ? `<div class="dr-bar-acts">${secsHtml}${priHtml}</div>`
      : '';

    root.innerHTML = `<div class="dr-bar" data-design-id="direct-bar">
      <div class="dr-bar-copy">
        <b class="dr-bar-head ty-row-title" data-df-head>${esc(view.head)}</b>
        <small class="dr-bar-note ${esc(view.noteTone)} ty-note">${esc(view.note)}</small>
      </div>
      ${actsHtml}
    </div>`;
  }

  async function loadList({silent = false} = {}) {
    if (disposed || signal.aborted || !ctx.projectId) return null;
    if (listInFlight) return listInFlight;
    const promise = (async () => {
      try {
        const resp = await ctx.run('film.list', {projectId: ctx.projectId}, {signal});
        if (disposed || signal.aborted) return null;
        if (!resp?.data || !Array.isArray(resp.data.versions)) {
          throw new Error('invalid');
        }
        listData = resp.data;
        listError = '';
        render();
        syncDeliverPoll();
        return listData;
      } catch {
        if (disposed || signal.aborted) return null;
        if (!silent || !listData) {
          listError = '交回状态没读到，稍后再看';
          render();
        }
        syncDeliverPoll();
        return null;
      } finally {
        listInFlight = null;
      }
    })();
    listInFlight = promise;
    return promise;
  }

  async function loadState({silent = false, force = false} = {}) {
    if (disposed || signal.aborted || !ctx.projectId) return null;
    const snap = getSnap();
    const job = snap?.job;
    if (!job) return null;
    const curKey = outputKeyOf(job);
    if (!force && stateInFlight) return stateInFlight;
    const promise = (async () => {
      try {
        const showResp = await ctx.run('direct.show', {projectId: ctx.projectId}, {signal});
        if (disposed || signal.aborted) return null;
        const data = showResp?.data;
        if (!data || typeof data !== 'object' || !data.film || typeof data.film !== 'object') {
          throw new Error('invalid');
        }
        showData = data;
        showError = '';
        // Bind loaded digest strictly to the job state returned by direct.show when available.
        showLoadedForKey = data.job ? outputKeyOf(data.job) : curKey;
        lastShowAt = Date.now();
        await loadList({silent: true});
        if (!disposed && !signal.aborted) render();
        return showData;
      } catch (error) {
        if (disposed || signal.aborted) return null;
        if (!silent || !showData) {
          showError = toldOr(error, '成片信息没读到，请再试一次');
          render();
        }
        return null;
      } finally {
        if (stateInFlight === promise) stateInFlight = null;
      }
    })();
    stateInFlight = promise;
    return promise;
  }

  async function saveFilm() {
    if (saving || reloadingAfterChange || disposed || signal.aborted) return;
    const snap = getSnap();
    const job = snap?.job;
    const digest = typeof showData?.film?.outputDigest === 'string' ? showData.film.outputDigest.trim() : '';
    if (!job?.jobId || !digest) return;

    const target = `${job.jobId}:${digest}`;
    if (!saveKey || saveKeyTarget !== target) {
      saveKeyTarget = target;
      saveKey = crypto.randomUUID();
    }
    const key = saveKey;

    saving = true;
    saveError = '';
    changedNotice = false;
    render();

    try {
      // Do not attach page signal: leaving the page mid-save must not abort persisting.
      const resp = await deskRun(
        'direct.film.save',
        {projectId: ctx.projectId, jobId: job.jobId, outputDigest: digest},
        {revision: ctx.revision, key},
      );
      const data = resp?.data || {};
      saveKey = '';
      saveKeyTarget = '';
      if (disposed || signal.aborted) return;
      justSaved = {versionId: data.versionId || null, again: Boolean(data.again)};
      if (showData?.film) {
        showData = {
          ...showData,
          film: {...showData.film, saved: true, versionId: data.versionId || showData.film.versionId},
        };
      }
      saveError = '';
      changedNotice = false;
      await loadList({silent: true});
      if (!disposed && !signal.aborted) {
        render();
        syncDeliverPoll();
      }
    } catch (error) {
      if (disposed || signal.aborted) return;
      if (error?.code === 'output_changed') {
        saveKey = '';
        saveKeyTarget = '';
        justSaved = null;
        saveError = '';
        changedNotice = true;
        reloadingAfterChange = true;
        suppressClearOnce = true;
        render();
        try {
          await Promise.all([
            loadState({silent: false, force: true}),
            ctx.direct?.reload?.(),
          ]);
        } finally {
          reloadingAfterChange = false;
          suppressClearOnce = false;
          if (!disposed && !signal.aborted) render();
        }
        return;
      }
      if (error?.code === 'output_not_ready') {
        saveKey = '';
        saveKeyTarget = '';
        justSaved = null;
        saveError = '';
        await Promise.all([
          loadState({silent: false, force: true}),
          ctx.direct?.reload?.(),
        ]);
        return;
      }
      // Keep saveKey so retrying after network errors hits idempotency deduplication.
      saveError = mapSaveError(error);
    } finally {
      saving = false;
      if (!disposed && !signal.aborted) render();
    }
  }

  async function triggerCompose() {
    if (composingReq || disposed || signal.aborted) return;
    const snap = getSnap();
    const job = snap?.job;
    if (!job?.jobId) return;
    composingReq = true;
    composeError = '';
    saveError = '';
    changedNotice = false;
    justSaved = null;
    saveKey = '';
    saveKeyTarget = '';
    render();
    try {
      await deskRun(
        'direct.draft',
        {projectId: ctx.projectId, compose: true},
        {revision: ctx.revision},
      );
      if (disposed || signal.aborted) return;
      await ctx.direct?.reload?.();
    } catch (error) {
      if (disposed || signal.aborted) return;
      composeError = mapComposeError(error);
    } finally {
      composingReq = false;
      if (!disposed && !signal.aborted) render();
    }
  }

  function onBarClick(event) {
    const button = event.target?.closest?.('button');
    if (!button || !root.contains(button) || button.disabled) return;
    if ('dfSave' in button.dataset) {
      saveFilm();
    } else if ('dfCompose' in button.dataset) {
      triggerCompose();
    } else if ('dfViewFilm' in button.dataset) {
      const film = showData?.film;
      const versionId = justSaved?.versionId || (film?.saved ? film?.versionId : null);
      if (versionId) ctx.go('film', {draft: {versionId}});
      else ctx.go('film');
    } else if ('dfRetryRead' in button.dataset) {
      showError = '';
      listError = '';
      loadState({silent: false, force: true});
    } else if ('dfBack' in button.dataset) {
      const target = root.closest('.dr-page')?.querySelector('[data-design-id="direct-shots"]');
      if (target) {
        target.scrollIntoView({behavior: 'smooth', block: 'center'});
        target.querySelector('button')?.focus({preventScroll: true});
      }
    }
  }

  function onSnap(snap) {
    if (disposed || signal.aborted) return;
    const job = snap?.job || null;
    const curKey = outputKeyOf(job);
    const keyChanged = curKey !== lastOutputKey;
    if (keyChanged) {
      lastOutputKey = curKey;
      if (!suppressClearOnce) {
        saveError = '';
        composeError = '';
        changedNotice = false;
        justSaved = null;
        saveKey = '';
        saveKeyTarget = '';
      } else {
        suppressClearOnce = false;
      }
    }
    render();
    if (!job || (snap.step != null && snap.step !== 3)) return;
    if (job.output?.status === 'ready') {
      const staleShow = showLoadedForKey !== curKey || (Date.now() - lastShowAt >= SHOW_REFRESH_MS);
      if (keyChanged || staleShow) {
        loadState({silent: Boolean(showData), force: keyChanged});
      }
    } else if (keyChanged && showData) {
      showData = null;
      showLoadedForKey = '';
      showError = '';
    }
  }

  root.addEventListener('click', onBarClick);
  const unsubscribe = ctx.direct?.on ? ctx.direct.on(onSnap) : null;

  function dispose() {
    if (disposed) return;
    disposed = true;
    stopDeliverPoll();
    stopComposeClock();
    root.removeEventListener('click', onBarClick);
    if (typeof unsubscribe === 'function') unsubscribe();
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(item => item !== css);
  }

  signal.addEventListener('abort', dispose, {once: true});
  if (ctx.onDispose) ctx.onDispose(dispose);

  const initialSnap = getSnap();
  lastOutputKey = outputKeyOf(initialSnap?.job);
  render();
  const ready = initialSnap?.job && (initialSnap.step == null || initialSnap.step === 3) && initialSnap.job.output?.status === 'ready'
    ? loadState({silent: false, force: true})
    : Promise.resolve(null);

  return {dispose, ready};
}

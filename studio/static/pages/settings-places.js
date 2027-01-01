import {formatTime, request, stateBlock} from '/components.js';
import {formatBytes} from '/ui/bytes.js';
import {esc} from '/review-view.js';

const CSS = `
.desk-set .setplc-wrap{color:var(--ink);overflow-wrap:anywhere}
.desk-set .setplc-wrap [hidden]{display:none!important}
.desk-set .setplc-wrap ul:not(.setplc-issues-list){margin:0;padding:0;list-style:none}
.desk-set .setplc-wrap li:not(.setplc-row){margin:0;padding:0;list-style:none}
.desk-set .setplc-offline{margin:0;padding:10px 24px;border-top:1px solid var(--rule);background:var(--warn-bg);color:var(--warn)}
.desk-set .setplc-stale{margin:0;padding:8px 24px;border-top:1px solid var(--rule);color:var(--warn)}
.desk-set .setplc-notice{margin:0;padding:10px 24px;border-top:1px solid var(--rule);background:var(--warn-bg);color:var(--warn)}
.desk-set .setplc-notice.is-ok{background:var(--ok-bg);color:var(--ok)}
.desk-set .setplc-row{display:flex;align-items:center;flex-wrap:wrap;gap:10px 12px;padding:14px 24px;border-top:1px solid var(--rule)}
.desk-set .setplc-main{flex:1 1 190px;min-width:0}
.desk-set .setplc-title{display:block;color:var(--ink)}
.desk-set .setplc-note{display:block;margin-top:2px;color:var(--ink-3)}
.desk-set .setplc-note.is-warn{color:var(--warn)}
.desk-set .setplc-note.is-ok{color:var(--ok)}
.desk-set .setplc-dot{width:7px;height:7px;border-radius:50%;background:var(--ink-4);flex:0 0 7px}
.desk-set .setplc-dot.is-ok{background:var(--ok)}
.desk-set .setplc-dot.is-warn{background:var(--warn)}
.desk-set .setplc-acts{display:flex;align-items:center;gap:8px;flex:none;flex-wrap:wrap}
.desk-set .setplc-acts .btn{position:relative;min-height:32px;padding:5px 11px;white-space:nowrap}
.desk-set .setplc-prog{margin-top:6px;display:grid;gap:4px}
.desk-set .setplc-track{height:4px;border-radius:var(--r-pill);background:var(--raise);overflow:hidden}
.desk-set .setplc-fill{display:block;height:100%;border-radius:var(--r-pill);background:var(--ac);transition:width .2s}
.desk-set .setplc-issues{margin:0;padding:12px 24px;border-top:1px solid var(--rule);background:var(--warn-bg);color:var(--warn);display:grid;gap:4px}
.desk-set .setplc-wrap .setplc-issues-list{margin:4px 0 0;padding-left:16px;list-style:disc;display:grid;gap:2px}
.desk-set .setplc-wrap .setplc-issues-list li{list-style:disc}
.desk-set .setplc-more{border-top:1px solid var(--rule)}
.desk-set .setplc-more summary{display:flex;align-items:center;gap:6px;min-height:48px;padding:0 24px;cursor:pointer;list-style:none;color:var(--ac-soft)}
.desk-set .setplc-more summary::-webkit-details-marker{display:none}
.desk-set .setplc-more-ic{width:15px;height:15px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;transition:transform .15s}
.desk-set .setplc-more[open] .setplc-more-ic{transform:rotate(180deg)}
.desk-set .setplc-state{padding:12px 24px;border-top:1px solid var(--rule)}
.desk-set .setplc-skel{padding:14px 24px;border-top:1px solid var(--rule);display:grid;gap:10px}
.desk-set .setplc-skel i{display:block;height:40px;border-radius:var(--r-md);background:var(--raise)}
@media (hover:hover){
  .desk-set .setplc-more summary:hover{color:var(--ac-hover)}
}
@media (max-width:860px){
  .desk-set .setplc-row{padding:14px 24px}
  .desk-set .setplc-offline,.desk-set .setplc-stale,.desk-set .setplc-notice,.desk-set .setplc-issues,.desk-set .setplc-state,.desk-set .setplc-skel{padding-left:24px;padding-right:24px}
  .desk-set .setplc-more summary{padding:0 24px;min-height:48px}
  .desk-set .setplc-acts .btn{min-height:32px;padding:5px 11px}
  .desk-set .setplc-acts .btn::after{content:"";position:absolute;inset:-6px -4px}
}
@media (prefers-reduced-motion:reduce){
  .desk-set .setplc-wrap *{transition:none!important}
}
`;

const styles = new CSSStyleSheet();
styles.replaceSync(CSS);

const CHEV_DOWN = '<svg class="setplc-more-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>';

function nowClock() {
  return formatTime(Date.now(), {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
}

function diskFreeNote(bytes) {
  const txt = formatBytes(bytes);
  return txt ? `还剩 ${txt.replace(/\.0 GB$/, ' GB')}` : '还剩多少没读到';
}

function locationTitle(loc) {
  const label = String(loc?.label || '外接盘').trim() || '外接盘';
  return `第二份：外接盘「${label}」`;
}

function isRunningState(job) {
  return job && (job.state === 'running' || job.state === 'stopping');
}

const SWAPPED_VOLUME_TEXT = '插着的是另一块同名的盘，不是登记的那块。插回原来那块，或者把这块另外添加进来';

function primaryNote(loc, job) {
  if (!loc) return '还没登记外接盘，原片现在只在这台电脑上';
  if (loc.volumeChanged) {
    return SWAPPED_VOLUME_TEXT;
  }
  const stored = Number.isFinite(loc.storedCount) ? `已存 ${loc.storedCount} 个` : '已存几个没数出来';
  if (isRunningState(job) && (!job.locationId || job.locationId === loc.id)) {
    const total = Number(job.totalCount || 0);
    const checked = Number(job.checkedCount || 0);
    const cur = job.currentTitle ? `（${job.currentTitle}）` : '';
    return job.state === 'stopping'
      ? `正在停下，已比到第 ${checked} / ${total} 个`
      : `正在逐个比对，已比到第 ${checked} / ${total} 个${cur}`;
  }
  if (job?.state === 'stopped' && (!job.locationId || job.locationId === loc.id)) {
    const total = Number(job.totalCount || 0);
    const checked = Number(job.checkedCount || 0);
    if (job.stopReason === 'disk_unplugged') {
      return `盘拔掉了，比到第 ${checked} 个，插上再接着比`;
    }
    if (job.stopReason === 'volume_changed') {
      return SWAPPED_VOLUME_TEXT;
    }
    return `上次停在第 ${checked} / ${total} 个，点「接着核对」从这里继续`;
  }
  if (loc.online) {
    const free = diskFreeNote(loc.availableBytes);
    const verified = loc.readbackState === 'verified' ? '已核对一致' : (loc.readbackState === 'failed' ? '上次核对发现问题' : '已插上');
    return `${stored}，${free}。${verified}`;
  }
  return `${stored}。现在没插，要取原片时插上`;
}

function issuesMarkup(job) {
  if (!job || isRunningState(job)) return '';
  const mismatches = Array.isArray(job.mismatches) ? job.mismatches : [];
  const missing = Array.isArray(job.missing) ? job.missing : [];
  const unreadable = Array.isArray(job.unreadable) ? job.unreadable : [];
  const changed = Array.isArray(job.volumeChangedVolumes) ? job.volumeChangedVolumes : [];
  const totalIssues = mismatches.length + missing.length + unreadable.length + changed.length;
  if (!totalIssues) return '';
  const lines = [];
  for (const item of mismatches) {
    lines.push(`<li>${esc(item.title || '未命名素材')}：文件内容和记录对不上</li>`);
  }
  for (const item of missing) {
    lines.push(`<li>${esc(item.title || '未命名素材')}：外接盘里没找到这个文件</li>`);
  }
  for (const item of unreadable) {
    lines.push(`<li>${esc(item.title || '未命名素材')}：暂时读不到</li>`);
  }
  for (const vol of changed) {
    lines.push(`<li>外接盘「${esc(vol.label || '外接盘')}」：${SWAPPED_VOLUME_TEXT}</li>`);
  }
  return `<div class="setplc-issues ty-note" role="alert" data-setplc-issues>
    <b class="ty-row-title">核对发现 ${totalIssues} 处问题</b>
    <ul class="setplc-issues-list">${lines.join('')}</ul>
  </div>`;
}

function missingRowNote(ac, diskLabel, hasRegisteredDisk) {
  if (!hasRegisteredDisk || ac?.state === 'no_disk') return '现在只在这台电脑上';
  if (ac === null) return '现在只在这台电脑上。自动存进度没读到';
  if (ac?.state === 'no_space' && diskLabel) {
    const shortTxt = Number(ac.shortBytes) > 0 ? formatBytes(ac.shortBytes) : '';
    return shortTxt ? `「${diskLabel}」放不下了，还差 ${shortTxt}` : `「${diskLabel}」放不下了`;
  }
  if (ac?.state === 'copying' && Number.isFinite(ac.done) && Number.isFinite(ac.total)) {
    return `正在存，${ac.done}/${ac.total}，读回来比对过才算`;
  }
  if (ac && diskLabel) {
    return `现在只在这台电脑上。插上「${diskLabel}」就自动存，逐个比对`;
  }
  return '现在只在这台电脑上';
}

function missingRowMarkup(data, offline) {
  if (!data.counted) {
    return `<li class="setplc-row" data-setplc-missing>
      <i class="setplc-dot is-warn" aria-hidden="true"></i>
      <div class="setplc-main">
        <b class="ty-row-title setplc-title">第二份份数没数出来</b>
        <small class="ty-note setplc-note is-warn">没读到素材索引或归档记录，请再试一次</small>
      </div>
      <div class="setplc-acts">
        <button class="btn ty-note" type="button" data-setplc-reload ${offline ? 'disabled' : ''}>再试一次</button>
      </div>
    </li>`;
  }
  const missing = Number(data.missingSecondCopyCount);
  const total = Number(data.totalCount);
  const ac = data.autoCopy;
  const primary = data.primaryExternal || (Array.isArray(data.locations) ? data.locations[0] : null);
  const diskLabel = String(ac?.label || primary?.label || '').trim();
  const hasRegisteredDisk = Boolean(primary) && ac?.state !== 'no_disk';
  if (missing > 0) {
    const note = missingRowNote(ac, diskLabel, hasRegisteredDisk);
    return `<li class="setplc-row" data-setplc-missing>
      <i class="setplc-dot is-warn" data-setplc-missing-dot aria-hidden="true"></i>
      <div class="setplc-main">
        <b class="ty-row-title setplc-title" data-setplc-missing-title>${missing} 个还差一份</b>
        <small class="ty-note setplc-note" data-setplc-missing-note>${esc(note)}</small>
      </div>
    </li>`;
  }
  if (total > 0) {
    return `<li class="setplc-row" data-setplc-missing>
      <i class="setplc-dot is-ok" data-setplc-missing-dot aria-hidden="true"></i>
      <div class="setplc-main">
        <b class="ty-row-title setplc-title" data-setplc-missing-title>都在外接盘留了一份</b>
        <small class="ty-note setplc-note is-ok" data-setplc-missing-note>一共 ${total} 个，电脑和外接盘都有记录</small>
      </div>
    </li>`;
  }
  return '';
}

function progressBarMarkup(job) {
  if (!job || (!isRunningState(job) && job.state !== 'stopped')) return '';
  const total = Math.max(1, Number(job.totalCount || 0));
  const checked = Math.min(total, Math.max(0, Number(job.checkedCount || 0)));
  const pct = Math.round((checked / total) * 100);
  return `<div class="setplc-prog" data-setplc-progress>
    <div class="setplc-track" role="progressbar" aria-valuemin="0" aria-valuemax="${total}" aria-valuenow="${checked}">
      <span class="setplc-fill" data-pct="${pct}"></span>
    </div>
  </div>`;
}

export function mount(ctx) {
  const {root, signal} = ctx;
  if (!document.adoptedStyleSheets.includes(styles)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, styles];
  }
  root.dataset.mounted = '1';
  const sheetEl = root.closest('.sheet') || null;
  const legacyBody = sheetEl?.querySelector('[data-places-body]') || null;
  if (legacyBody) {
    legacyBody.replaceChildren();
    legacyBody.hidden = true;
  }
  const speechSlot = sheetEl?.querySelector('[data-slot="speech"]') || null;
  const speechHome = speechSlot ? {parent: speechSlot.parentNode, next: speechSlot.nextSibling} : null;

  function restoreSpeechSlot() {
    if (!speechSlot || !speechHome?.parent || !speechHome.parent.isConnected) return;
    if (speechHome.parent === speechSlot.parentNode && speechSlot.nextSibling === speechHome.next) return;
    if (speechHome.next && speechHome.next.parentNode === speechHome.parent) {
      speechHome.parent.insertBefore(speechSlot, speechHome.next);
    } else {
      speechHome.parent.append(speechSlot);
    }
  }

  const state = {
    loading: true,
    loadingSeconds: 0,
    data: null,
    error: null,
    offline: false,
    lastSuccess: null,
    busyAdd: false,
    busyVerify: false,
    notice: null,
    moreOpen: false,
  };

  let pollTimer = null;
  let replicaTimer = null;
  let replicaInFlight = false;
  let slowTimer = null;
  let loadStartedAt = 0;
  let disposed = false;

  const stopPolling = () => {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  };

  const stopReplicaPolling = () => {
    if (replicaTimer) {
      clearTimeout(replicaTimer);
      replicaTimer = null;
    }
  };

  const stopSlowTimer = () => {
    if (slowTimer) {
      clearTimeout(slowTimer);
      slowTimer = null;
    }
  };

  function desiredReplicaIntervalMs() {
    const ac = state.data?.autoCopy;
    const primary = state.data?.primaryExternal || (Array.isArray(state.data?.locations) ? state.data.locations[0] : null);
    if (ac?.state === 'copying') return 2000;
    if (ac?.state === 'done') return 15000;
    if (primary && primary.online === false) return 15000;
    return 2000;
  }

  function scheduleReplicaPoll(immediate = false) {
    stopReplicaPolling();
    if (disposed || signal.aborted || state.offline || !state.data?.counted) return;
    const primary = state.data?.primaryExternal || (Array.isArray(state.data?.locations) ? state.data.locations[0] : null);
    if (!primary || typeof ctx.run !== 'function') return;
    if (document.hidden) return;
    const delay = immediate ? 0 : desiredReplicaIntervalMs();
    replicaTimer = setTimeout(async () => {
      replicaTimer = null;
      if (disposed || signal.aborted || state.offline || document.hidden) return;
      await pollReplicaStatus();
      scheduleReplicaPoll(false);
    }, delay);
  }

  function onVisibilityChange() {
    if (disposed || signal.aborted) return;
    if (document.hidden) {
      stopReplicaPolling();
    } else {
      scheduleReplicaPoll(true);
    }
  }
  document.addEventListener('visibilitychange', onVisibilityChange, {signal});

  function patchReplicaRow(replica) {
    const row = root.querySelector('[data-setplc-missing]');
    if (!row || !state.data?.counted) return false;
    const dot = row.querySelector('[data-setplc-missing-dot]');
    const titleEl = row.querySelector('[data-setplc-missing-title]');
    const noteEl = row.querySelector('[data-setplc-missing-note]');
    if (!dot || !titleEl || !noteEl) return false;

    const total = Number.isFinite(replica.total) ? replica.total : Number(state.data.totalCount || 0);
    const done = Number.isFinite(replica.done) ? replica.done : Number(state.data.hasSecondCopyCount || 0);
    const missing = Math.max(0, total - done);
    const primary = state.data.primaryExternal || (Array.isArray(state.data.locations) ? state.data.locations[0] : null);
    const diskLabel = String(replica.disk?.label || primary?.label || '').trim();
    const hasRegisteredDisk = Boolean(replica.disk) && replica.state !== 'no_disk';
    const ac = {
      state: replica.state,
      label: diskLabel || null,
      done,
      total,
      shortBytes: Number.isFinite(replica.shortBytes) ? replica.shortBytes : 0,
    };

    const prevMissing = Number(state.data.missingSecondCopyCount || 0);
    const prevState = state.data.autoCopy?.state;
    const prevDone = state.data.autoCopy?.done;
    const prevShort = state.data.autoCopy?.shortBytes;
    state.data.autoCopy = ac;
    state.data.totalCount = total;
    state.data.hasSecondCopyCount = done;
    state.data.missingSecondCopyCount = missing;

    if (missing > 0) {
      dot.className = 'setplc-dot is-warn';
      titleEl.textContent = `${missing} 个还差一份`;
      noteEl.className = 'ty-note setplc-note';
      noteEl.textContent = missingRowNote(ac, diskLabel, hasRegisteredDisk);
    } else if (total > 0) {
      dot.className = 'setplc-dot is-ok';
      titleEl.textContent = '都在外接盘留了一份';
      noteEl.className = 'ty-note setplc-note is-ok';
      noteEl.textContent = `一共 ${total} 个，电脑和外接盘都有记录`;
    }

    if (primary) {
      const prevStored = primary.storedCount;
      const prevOnline = primary.online;
      const prevChanged = primary.volumeChanged;
      if (Number.isFinite(done)) primary.storedCount = done;
      if (replica.disk && typeof replica.disk.online === 'boolean') primary.online = replica.disk.online;
      if (replica.disk && typeof replica.disk.volumeChanged === 'boolean') primary.volumeChanged = replica.disk.volumeChanged;
      if ((prevStored !== primary.storedCount || prevOnline !== primary.online || prevChanged !== primary.volumeChanged) && !isRunningState(state.data.verifyJob)) {
        const pNote = root.querySelector('[data-design-id="set-copy2"] .setplc-note');
        if (pNote) {
          pNote.textContent = primaryNote(primary, state.data.verifyJob);
          pNote.className = `ty-note setplc-note${primary.volumeChanged ? ' is-warn' : ''}`;
        }
        const pDot = root.querySelector('[data-design-id="set-copy2"] .setplc-dot');
        if (pDot) {
          pDot.className = `setplc-dot ${primary.volumeChanged || !primary.online || primary.readbackState === 'failed' ? 'is-warn' : 'is-ok'}`;
        }
      }
    }

    if (prevMissing !== missing || prevState !== ac.state || prevDone !== done || prevShort !== ac.shortBytes) {
      root.dispatchEvent(new CustomEvent('places-updated', {bubbles: true}));
    }
    return true;
  }

  async function pollReplicaStatus() {
    if (disposed || signal.aborted || replicaInFlight || !state.data?.counted) return;
    replicaInFlight = true;
    try {
      const res = await ctx.run('footage.replica.show', {}, {signal});
      if (disposed || signal.aborted) return;
      const replica = res?.data;
      if (!replica || typeof replica !== 'object') {
        const noteEl = root.querySelector('[data-setplc-missing-note]');
        if (noteEl && Number(state.data.missingSecondCopyCount || 0) > 0) {
          noteEl.textContent = '现在只在这台电脑上。自动存进度没读到';
        }
        return;
      }
      state.offline = false;
      patchReplicaRow(replica);
    } catch (error) {
      if (disposed || signal.aborted) return;
      if (error?.state === 'offline') {
        state.offline = true;
        stopReplicaPolling();
        stopPolling();
        render();
        return;
      }
      const noteEl = root.querySelector('[data-setplc-missing-note]');
      if (noteEl && Number(state.data.missingSecondCopyCount || 0) > 0) {
        noteEl.textContent = '现在只在这台电脑上。自动存进度没读到';
      }
    } finally {
      replicaInFlight = false;
    }
  }

  function schedulePoll() {
    if (disposed || signal.aborted) return;
    if (!isRunningState(state.data?.verifyJob)) {
      stopPolling();
      return;
    }
    if (pollTimer) return;
    pollTimer = setInterval(() => {
      if (disposed || signal.aborted) {
        stopPolling();
        return;
      }
      pollVerifyStatus();
    }, 1000);
  }

  function render() {
    if (disposed || signal.aborted) return;
    const offlineBanner = state.offline
      ? '<p class="setplc-offline ty-note" role="alert">制作台停了。填过的都还在，重新打开就接着用。</p>'
      : '';
    const staleBanner = (state.error && state.data)
      ? `<p class="setplc-stale ty-note" role="status">没能重新读取${state.lastSuccess ? `，这是 ${esc(state.lastSuccess)} 读到的` : ''}</p>`
      : '';
    const noticeBanner = state.notice
      ? `<p class="setplc-notice ty-note ${state.notice.ok ? 'is-ok' : ''}" role="status">${esc(state.notice.text)}</p>`
      : '';

    if (state.loading && !state.data) {
      restoreSpeechSlot();
      const waitNote = state.loadingSeconds >= 4
        ? `<p class="ty-note setplc-note">还在读，已经 ${state.loadingSeconds} 秒</p>`
        : '';
      root.innerHTML = `<div class="setplc-wrap" data-setplc-state="loading">
        <div class="setplc-skel" aria-hidden="true"><i></i><i></i></div>
        ${waitNote ? `<div class="setplc-state">${waitNote}</div>` : ''}
      </div>`;
      return;
    }

    if (state.error && !state.data) {
      restoreSpeechSlot();
      const kind = state.offline ? 'offline' : ((state.error.state === 'denied' || state.error.status === 403) ? 'denied' : 'error');
      const title = kind === 'denied'
        ? '没有读取存放位置的权限'
        : (kind === 'offline' ? '制作台停了。填过的都还在，重新打开就接着用。' : '存放状态没读到');
      const detail = kind === 'denied'
        ? '请在系统设置里允许制作台访问文件夹'
        : (kind === 'error' ? '别的设置照常能改，原来的文件没有动' : undefined);
      root.innerHTML = `<div class="setplc-wrap" data-setplc-state="${kind}">
        ${offlineBanner}
        <div class="setplc-state">${stateBlock(kind, {title, detail, lastSuccess: state.lastSuccess, action: kind === 'denied' ? 'retry' : undefined, label: kind === 'denied' ? '再试一次' : undefined})}</div>
      </div>`;
      return;
    }

    const data = state.data;
    const locations = Array.isArray(data.locations) ? data.locations : [];
    const primary = data.primaryExternal || locations[0] || null;
    const extraLocations = locations.filter(loc => !primary || loc.id !== primary.id);
    const job = data.verifyJob;
    const running = isRunningState(job);
    const stoppedMid = job?.state === 'stopped';
    const disabledAttr = state.offline ? 'disabled' : '';

    const local = data.local || {};
    const localCount = Number.isFinite(local.inUseCount) ? `留着在用的 ${local.inUseCount} 个` : '在用数量没数出来';
    const localFree = formatBytes(local.availableBytes);
    const localNote = `${localCount}，${localFree ? `剩 ${localFree}` : '剩多少没读到'}`;

    const copy2Btn = running
      ? `<button class="btn ty-note" type="button" data-setplc-stop ${disabledAttr}>停下</button>`
      : `<button class="btn ty-note" type="button" data-setplc-verify="${esc(primary?.id || '')}" ${disabledAttr || (state.busyVerify ? 'disabled' : '')}>${stoppedMid ? '接着核对' : '再核对'}</button>`;

    const copy2Row = primary
      ? `<li class="setplc-row" data-design-id="set-copy2" data-design-component="setrow">
          <i class="setplc-dot ${primary.volumeChanged || !primary.online || primary.readbackState === 'failed' ? 'is-warn' : 'is-ok'}" aria-hidden="true"></i>
          <div class="setplc-main">
            <b class="ty-row-title setplc-title">${esc(locationTitle(primary))}</b>
            <small class="ty-note setplc-note ${primary.volumeChanged ? 'is-warn' : ''}">${esc(primaryNote(primary, job))}</small>
            ${progressBarMarkup(job)}
          </div>
          <div class="setplc-acts">${copy2Btn}</div>
        </li>`
      : `<li class="setplc-row" data-design-id="set-copy2" data-design-component="setrow">
          <i class="setplc-dot is-warn" aria-hidden="true"></i>
          <div class="setplc-main">
            <b class="ty-row-title setplc-title">还没登记外接盘</b>
            <small class="ty-note setplc-note">选一块外接盘或别的文件夹，用来给原片留第二份</small>
          </div>
          <div class="setplc-acts">
            <button class="btn ty-note" type="button" data-setplc-add ${disabledAttr || (state.busyAdd ? 'disabled' : '')}>${state.busyAdd ? '选择中…' : '添加位置'}</button>
          </div>
        </li>`;

    const extraRows = extraLocations.map(loc => {
      const storedText = Number.isFinite(loc.storedCount) ? loc.storedCount : '没数出来';
      const note = loc.volumeChanged
        ? SWAPPED_VOLUME_TEXT
        : (loc.online
          ? `已存 ${storedText} 个，${diskFreeNote(loc.availableBytes)}。已插上`
          : `已存 ${storedText} 个。现在没插`);
      return `<li class="setplc-row">
        <i class="setplc-dot ${loc.volumeChanged || !loc.online ? 'is-warn' : 'is-ok'}" aria-hidden="true"></i>
        <div class="setplc-main">
          <b class="ty-row-title setplc-title">${esc(loc.label || '外接盘')}</b>
          <small class="ty-note setplc-note ${loc.volumeChanged ? 'is-warn' : ''}">${esc(note)}</small>
        </div>
      </li>`;
    }).join('');

    const partialWarn = Number(data.unreadableReceiptsCount || 0) > 0
      ? `<p class="setplc-stale ty-note">有 ${Number(data.unreadableReceiptsCount)} 份归档记录没读出来，统计可能不全</p>`
      : '';

    // Detach external speech slot before innerHTML replaces descendants so its mounted DOM/state survive.
    if (speechSlot && root.contains(speechSlot)) restoreSpeechSlot();
    root.innerHTML = `<div class="setplc-wrap" data-setplc-state="${primary ? 'ready' : 'empty'}">
      ${offlineBanner}
      ${staleBanner}
      ${noticeBanner}
      ${partialWarn}
      <ul>
        ${copy2Row}
      </ul>
      <div class="setplc-speech-mount" data-setplc-speech-mount></div>
      <ul>
        ${missingRowMarkup(data, state.offline)}
      </ul>
      ${issuesMarkup(job)}
      <details class="setplc-more" ${state.moreOpen ? 'open' : ''}>
        <summary class="ty-body">更多${CHEV_DOWN}</summary>
        <ul>
          <li class="setplc-row">
            <i class="setplc-dot ${local.online === false ? 'is-warn' : 'is-ok'}" aria-hidden="true"></i>
            <div class="setplc-main">
              <b class="ty-row-title setplc-title">这台电脑</b>
              <small class="ty-note setplc-note">${esc(localNote)}</small>
            </div>
          </li>
          ${extraRows}
          <li class="setplc-row">
            <div class="setplc-main">
              <b class="ty-row-title setplc-title">再加一个位置</b>
              <small class="ty-note setplc-note">选一块外接盘或别的文件夹，作为归档位置</small>
            </div>
            <div class="setplc-acts">
              <button class="btn ty-note" type="button" data-setplc-add ${disabledAttr || (state.busyAdd ? 'disabled' : '')}>${state.busyAdd ? '选择中…' : '添加'}</button>
            </div>
          </li>
        </ul>
      </details>
    </div>`;

    if (speechSlot) {
      const speechMount = root.querySelector('[data-setplc-speech-mount]');
      if (speechMount) speechMount.replaceWith(speechSlot);
    }

    const details = root.querySelector('.setplc-more');
    if (details) {
      details.addEventListener('toggle', () => { state.moreOpen = details.open; });
    }
    root.querySelectorAll('.setplc-fill[data-pct]').forEach(node => {
      node.style.setProperty('width', `${node.dataset.pct}%`);
    });
  }

  async function loadStatus() {
    if (disposed || signal.aborted) return;
    if (!state.data) {
      state.loading = true;
      loadStartedAt = performance.now();
      stopSlowTimer();
      slowTimer = setTimeout(function tick() {
        if (disposed || signal.aborted || !state.loading) return;
        state.loadingSeconds = Math.floor((performance.now() - loadStartedAt) / 1000);
        render();
        slowTimer = setTimeout(tick, 1000);
      }, 4000);
      render();
    }
    try {
      const payload = await request('/api/settings/archive/second-copy', {signal});
      if (disposed || signal.aborted) return;
      state.loading = false;
      state.offline = false;
      state.error = null;
      state.data = payload;
      state.lastSuccess = nowClock();
      stopSlowTimer();
      render();
      root.dispatchEvent(new CustomEvent('places-updated', {bubbles: true}));
      schedulePoll();
      scheduleReplicaPoll();
    } catch (error) {
      if (disposed || signal.aborted) return;
      state.loading = false;
      stopSlowTimer();
      if (error?.state === 'offline') state.offline = true;
      state.error = error;
      render();
    }
  }

  async function pollVerifyStatus() {
    if (disposed || signal.aborted) return;
    try {
      const payload = await request('/api/settings/archive/second-copy/verify', {signal});
      if (disposed || signal.aborted) return;
      if (state.data) state.data.verifyJob = payload.job || null;
      state.offline = false;
      if (!isRunningState(payload.job)) {
        stopPolling();
        await loadStatus();
        return;
      }
      render();
    } catch (error) {
      if (disposed || signal.aborted) return;
      if (error?.state === 'offline') {
        state.offline = true;
        stopPolling();
        render();
      }
    }
  }

  async function startVerify(locationId) {
    if (state.busyVerify || state.offline) return;
    const locations = Array.isArray(state.data?.locations) ? state.data.locations : [];
    const target = locationId
      ? locations.find(loc => loc.id === locationId)
      : (state.data?.primaryExternal || locations[0] || null);
    if (target) {
      if (target.volumeChanged) {
        state.notice = {ok: false, text: SWAPPED_VOLUME_TEXT};
        render();
        return;
      }
      if (!target.online) {
        state.notice = {ok: false, text: `先插上「${target.label || '外接盘'}」，再点再核对`};
        render();
        return;
      }
    }
    state.busyVerify = true;
    state.notice = null;
    render();
    try {
      const body = {resume: true};
      if (locationId) body.locationId = locationId;
      const payload = await request('/api/settings/archive/second-copy/verify', {
        method: 'POST',
        body,
        signal,
      });
      if (disposed || signal.aborted) return;
      if (state.data) state.data.verifyJob = payload.job || null;
      state.offline = false;
      render();
      if (!isRunningState(payload.job)) {
        state.busyVerify = false;
        stopPolling();
        await loadStatus();
        return;
      }
      schedulePoll();
    } catch (error) {
      if (disposed || signal.aborted) return;
      if (error?.state === 'offline') state.offline = true;
      if (error?.code === 'volume_changed') {
        state.notice = {ok: false, text: SWAPPED_VOLUME_TEXT};
      } else if (error?.code === 'disk_offline' && error?.message) {
        state.notice = {ok: false, text: error.message};
      } else {
        state.notice = {ok: false, text: error?.state === 'conflict' ? SWAPPED_VOLUME_TEXT : '没能开始核对，请再试一次'};
      }
      render();
    } finally {
      state.busyVerify = false;
    }
  }

  async function stopRunningVerify() {
    if (state.offline) return;
    try {
      const payload = await request('/api/settings/archive/second-copy/verify/stop', {
        method: 'POST',
        body: {},
        signal,
      });
      if (disposed || signal.aborted) return;
      if (state.data) state.data.verifyJob = payload.job || null;
      render();
    } catch (error) {
      if (disposed || signal.aborted) return;
      if (error?.state === 'offline') state.offline = true;
      state.notice = {ok: false, text: '没能停下，请再试一次'};
      render();
    }
  }

  async function addLocation() {
    if (state.busyAdd || state.offline) return;
    state.busyAdd = true;
    state.notice = null;
    render();
    try {
      const picked = await request('/api/settings/archive/pick-folder', {
        method: 'POST',
        body: {},
        signal,
      });
      if (disposed || signal.aborted || picked?.cancelled) return;
      if (!picked?.folderRef) throw new Error('missing');
      const revision = Number.isInteger(state.data?.revision) ? state.data.revision : undefined;
      await request('/api/settings/archive/locations', {
        method: 'POST',
        body: {folderRef: picked.folderRef, revision},
        signal,
      });
      if (disposed || signal.aborted) return;
      state.notice = {ok: true, text: '已经记下这个位置'};
      await loadStatus();
    } catch (error) {
      if (disposed || signal.aborted) return;
      if (error?.state === 'offline') state.offline = true;
      if (error?.code === 'volume_changed') {
        state.notice = {ok: false, text: SWAPPED_VOLUME_TEXT};
      } else if (error?.code === 'volume_identity_unavailable') {
        state.notice = {ok: false, text: '认不出这是哪块盘，换一个文件夹'};
      } else if (error?.code === 'duplicate_location') {
        state.notice = {ok: false, text: '这个文件夹已经登记过了'};
      } else if (error?.state === 'denied' || error?.state === 'expired') {
        state.notice = {ok: false, text: '没有读取这个文件夹的权限，或页面放太久了'};
      } else if (error?.state === 'conflict') {
        state.notice = {ok: false, text: '存放位置刚才有变化，请再试一次'};
      } else {
        state.notice = {ok: false, text: '没能加上这个位置，请再试一次'};
      }
      render();
    } finally {
      state.busyAdd = false;
      render();
    }
  }

  root.addEventListener('click', event => {
    const addBtn = event.target.closest('[data-setplc-add]');
    if (addBtn) {
      addLocation();
      return;
    }
    const verifyBtn = event.target.closest('[data-setplc-verify]');
    if (verifyBtn) {
      startVerify(verifyBtn.dataset.setplcVerify || '');
      return;
    }
    if (event.target.closest('[data-setplc-stop]')) {
      stopRunningVerify();
      return;
    }
    if (event.target.closest('[data-setplc-reload]') || event.target.closest('[data-state-action="retry"]')) {
      state.notice = null;
      loadStatus();
    }
  }, {signal});

  loadStatus();

  return {
    refresh: loadStatus,
    dispose() {
      disposed = true;
      stopPolling();
      stopReplicaPolling();
      stopSlowTimer();
      restoreSpeechSlot();
      delete root.dataset.mounted;
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== styles);
    },
  };
}

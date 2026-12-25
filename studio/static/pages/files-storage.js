// F06b: Storage eviction & restore slot (files-storage) mounted inside files-bar's "更多" menu.
import {formatBytes} from '/ui/bytes.js';
import {run as deskRun, toldOr} from '/ui/desk.js';

const REASON_FALLBACK = {
  same_volume: '和归档在同一块盘上，清了也腾不出地方',
  copy_changed: '这份改过，和归档的不一样',
  archive_offline: '归档盘没插上，插上再清',
  not_archived: '还没归档',
  busy: '剪辑软件正开着这个工程',
  copy_missing: '这份文件已经不在作品里了',
  copy_unreadable: '这份文件读不到，没有删',
  copy_locked: '这份正被别的程序占着，没有删',
  archive_changed: '归档那份和当时的不一样，没有放回',
  target_exists: '原来位置已经有别的文件，没有覆盖',
};

const STYLES = new CSSStyleSheet();
STYLES.replaceSync(`
.fst-menu-btn{display:block;width:100%;min-height:40px;padding:9px 12px;border-radius:9px;color:var(--ink);background:none;border:0;text-align:left;cursor:pointer;font-family:inherit}
@media (hover:hover){.fst-menu-btn:hover{background:var(--panel-2)}}
.fst-menu-btn span{display:block}
.fst-menu-btn .ty-note{color:var(--ink-3)}

.fst-panel{display:grid;gap:12px;min-width:0}
.fst-panel[hidden]{display:none!important}
.fst-card{display:grid;gap:10px;padding:14px 18px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-card),inset 0 0 0 1px var(--rule);color:var(--ink);font-family:var(--f-ui)}
.fst-card.fst-warn{background:var(--warn-bg);box-shadow:inset 0 0 0 1px var(--warn-line);color:var(--warn-ink)}
.fst-card.fst-ok{background:var(--ok-bg);box-shadow:inset 0 0 0 1px var(--ok-line);color:var(--ok-ink)}
.fst-head{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.fst-head-text{flex:1;min-width:0}
.fst-head-text .ty-note{color:var(--ink-3);margin-top:2px;display:block}
.fst-card.fst-warn .fst-head-text .ty-note{color:var(--warn-ink)}
.fst-card.fst-ok .fst-head-text .ty-note{color:var(--ok-ink)}
.fst-head-acts{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.fst-btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:36px;padding:6px 14px;border-radius:10px;border:1px solid var(--rule-2);background:var(--panel);color:var(--ink-2);white-space:nowrap;cursor:pointer;font-family:inherit;box-shadow:var(--shadow-btn)}
.fst-btn.fst-pri{background:var(--ac-soft);border-color:var(--ac-soft);color:var(--on-ac)}
.fst-btn:disabled{cursor:not-allowed;opacity:1;background:var(--panel-2);border-color:var(--rule);color:var(--ink-3)}
@media (hover:hover){
  .fst-btn:not(:disabled):hover{border-color:var(--ac-2);color:var(--ink)}
  .fst-btn.fst-pri:not(:disabled):hover{background:var(--ac-hover);border-color:var(--ac-hover);color:var(--on-ac)}
}
.fst-bar{width:100%;height:6px;border-radius:999px;background:var(--raise);overflow:hidden}
.fst-bar-fill{display:block;height:100%;width:var(--fst-pct,0%);border-radius:999px;background:var(--ac-soft);transition:width .2s}
.fst-list{list-style:none;margin:0;padding:0;display:grid;gap:0}
.fst-item{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:10px 0;border-top:1px solid var(--rule);flex-wrap:nowrap}
.fst-item:first-child{border-top:0;padding-top:2px}
.fst-item:last-child{padding-bottom:0}
.fst-item-info{flex:1 1 0;min-width:0;overflow-wrap:anywhere}
.fst-item-info .ty-note{display:block;color:var(--ink-3);margin-top:2px}
.fst-item-info .fst-offline{color:var(--warn-ink)}
.fst-item-acts{display:flex;align-items:center;gap:8px;flex:0 0 auto}
.fst-more-toggle{justify-self:start;min-height:36px;padding:6px 12px;border:0;border-radius:9px;background:var(--panel-2);color:var(--ink-2);cursor:pointer;font-family:inherit}
@media (hover:hover){.fst-more-toggle:hover{background:var(--raise);color:var(--ink)}}
.fst-notice{padding:8px 12px;border-radius:10px;background:var(--warn-bg);color:var(--warn-ink);border:1px solid var(--warn-line)}
.fst-notice.fst-notice-ok{background:var(--ok-bg);color:var(--ok-ink);border-color:var(--ok-line)}
.fst-close-x{min-width:32px;min-height:32px;padding:0 8px;border:0;background:none;color:inherit;cursor:pointer;border-radius:8px;font-family:inherit}
@media (hover:hover){.fst-close-x:hover{background:var(--panel-2)}}

/* Confirmation dialog matching approval.js (.home-askd) layout and tokens */
.fst-dlg{width:min(480px,calc(100vw - 32px));max-height:100dvh;padding:24px 26px 22px;border:0;border-radius:var(--r-lg);background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal);overscroll-behavior:contain;font-family:var(--f-ui)}
.fst-dlg::backdrop{background:var(--scrim)}
.fst-dlg :where(h2,p,ul,li,dl,dt,dd){margin:0;padding:0}
.fst-dlg .fst-by{display:flex;align-items:center;gap:8px;color:var(--ink-3);margin-bottom:8px}
.fst-dlg .fst-ic{width:16px;height:16px;flex:none;color:var(--ac-soft);fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.fst-dlg .fst-sum{margin-top:8px;color:var(--ink-2)}
.fst-dlg .fst-fx{margin:16px 0 18px;display:grid;gap:0}
.fst-dlg .fst-fx>div{display:grid;grid-template-columns:72px minmax(0,1fr);gap:12px;align-items:start;padding:10px 0;border-top:1px solid var(--rule)}
.fst-dlg .fst-fx>div:first-child{border-top:0}
.fst-dlg .fst-fx dt{padding-top:2px;color:var(--ink-3)}
.fst-dlg .fst-fx dd{min-width:0;overflow-wrap:anywhere;color:var(--ink)}
.fst-dlg .fst-dlg-list{list-style:none;display:grid;gap:8px}
.fst-dlg .fst-dlg-row{display:grid;gap:2px;padding:8px 10px;border-radius:10px;background:var(--panel-2)}
.fst-dlg .fst-dlg-row.fst-blocked{background:var(--warn-bg);color:var(--warn-ink)}
.fst-dlg .fst-dlg-row .ty-note{color:var(--ink-3);display:block}
.fst-dlg .fst-dlg-row.fst-blocked .ty-note{color:var(--warn-ink)}
.fst-dlg .fst-dlg-meta{color:var(--ink-3)}
.fst-dlg .fst-dlg-foot{display:grid;gap:10px;margin-top:14px;position:sticky;bottom:0;background:var(--panel);padding-top:8px}
.fst-dlg .fst-acts{display:flex;align-items:center;justify-content:flex-end;gap:10px;flex-wrap:wrap}
.fst-dlg .fst-state-wrap{display:grid;gap:10px;padding:12px 0;color:var(--ink-2)}

@media (max-width:760px){
  .fst-card{padding:12px 14px}
  .fst-btn{min-height:40px}
  .fst-item{align-items:center;gap:10px}
  .fst-dlg{padding:20px 18px 18px}
  .fst-dlg .fst-fx>div{grid-template-columns:1fr;gap:6px}
  .fst-dlg .fst-acts .fst-btn{flex:1;min-height:42px}
}
`);

const TRASH_ICON = '<svg class="fst-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M6 6l1 14h10l1-14"/><path d="M10 11v6M14 11v6"/></svg>';

const esc = v => String(v ?? '').replace(/[&<>"']/g, c =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

function isOutsideDialog(dialog, event) {
  if (event.target !== dialog) return false;
  const rect = dialog.getBoundingClientRect();
  return event.clientX < rect.left || event.clientX > rect.right
    || event.clientY < rect.top || event.clientY > rect.bottom;
}

function sizeLabel(bytes) {
  const txt = formatBytes(bytes);
  return txt || '0 B';
}

function jobStoreKey(projectId) {
  return `fst-job:${projectId || ''}`;
}

function resultStoreKey(projectId) {
  return `fst-result:${projectId || ''}`;
}

function readSessionJson(key) {
  try {
    const raw = sessionStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? parsed : null;
  } catch {
    return null;
  }
}

function writeSessionJson(key, value) {
  try {
    if (value == null) sessionStorage.removeItem(key);
    else sessionStorage.setItem(key, JSON.stringify(value));
  } catch { /* ignore storage quota errors */ }
}

function fileBaseName(relPath) {
  const raw = String(relPath || '').trim();
  if (!raw) return '';
  const idx = Math.max(raw.lastIndexOf('/'), raw.lastIndexOf('\\'));
  return idx >= 0 ? raw.slice(idx + 1) : raw;
}

function readStoredJob(projectId) {
  const parsed = readSessionJson(jobStoreKey(projectId));
  if (!parsed) return null;
  if (!parsed.jobId || typeof parsed.jobId !== 'string') {
    writeSessionJson(jobStoreKey(projectId), null);
    return null;
  }
  return parsed;
}

function rowIdToAssetId(rowId) {
  const raw = String(rowId || '');
  if (raw.startsWith('a-') && raw.length > 2) return raw.slice(2);
  return null;
}

function reasonMessage(item) {
  if (item?.reasonText) return String(item.reasonText);
  if (item?.reason && Object.hasOwn(REASON_FALLBACK, item.reason)) {
    return REASON_FALLBACK[item.reason];
  }
  return '现在不能移走';
}

function offlineRestoreText(diskName) {
  const name = String(diskName || '').trim();
  if (name) return `在「${name}」上，插上再放回来`;
  return '归档盘没插上，插上再放回来';
}

function summarizePlanForSelection(plan, selectedRowIds) {
  const rowIds = Array.isArray(selectedRowIds) ? selectedRowIds : [];
  const selectedAssetIds = new Set();
  const unregisteredIds = [];
  for (const rid of rowIds) {
    const aid = rowIdToAssetId(rid);
    if (aid) selectedAssetIds.add(aid);
    else unregisteredIds.push(rid);
  }
  const items = Array.isArray(plan?.items) ? plan.items : [];
  const matched = items.filter(it => selectedAssetIds.has(String(it.assetId)));
  const clearable = matched.filter(it => it.canClear === true);
  const blocked = matched.filter(it => it.canClear !== true);
  const clearableIds = [...new Set(clearable.map(it => String(it.assetId)))];
  const freesBytes = clearable.reduce((sum, it) => sum + (Number(it.bytes) || 0), 0);
  const missingIds = [...selectedAssetIds].filter(
    aid => !matched.some(it => String(it.assetId) === aid),
  );
  return {
    clearable,
    blocked,
    clearableIds,
    freesBytes,
    unregisteredCount: unregisteredIds.length,
    missingCount: missingIds.length,
  };
}

function formatJobSummary(kind, job) {
  const receipt = job?.receipt && typeof job.receipt === 'object' ? job.receipt : {};
  const state = job?.state;
  if (state === 'stopped') {
    const done = Array.isArray(receipt.cleared)
      ? receipt.cleared.length
      : (Array.isArray(receipt.restored) ? receipt.restored.length : Number(job?.progress?.done || 0));
    return {
      tone: 'warn',
      text: done > 0 ? `已停下，做完的 ${done} 个算做完` : '已停下，没有改动剩下的文件',
    };
  }
  if (state === 'failed' || state === 'interrupted') {
    return {
      tone: 'warn',
      text: receipt.message || job?.step || (kind === 'evict' ? '没能移完，做完的已记下' : '没能放回，原来的文件没有动'),
    };
  }
  if (kind === 'evict') {
    const cleared = Array.isArray(receipt.cleared) ? receipt.cleared.length : 0;
    const skipped = Array.isArray(receipt.skipped) ? receipt.skipped.length : 0;
    const freed = Number(receipt.freedBytes) || 0;
    const parts = [`已移走 ${cleared} 个`];
    if (freed > 0) parts.push(`腾出 ${sizeLabel(freed)}`);
    if (skipped > 0) parts.push(`${skipped} 个没移`);
    return {tone: skipped > 0 ? 'warn' : 'ok', text: parts.join('，')};
  }
  const restored = Array.isArray(receipt.restored) ? receipt.restored.length : 0;
  const skipped = Array.isArray(receipt.skipped) ? receipt.skipped.length : 0;
  const parts = [`已放回 ${restored} 个`];
  if (skipped > 0) {
    const firstMsg = receipt.skipped[0]?.message || '';
    parts.push(`${skipped} 个没放回${firstMsg ? `（${firstMsg}）` : ''}`);
  }
  return {tone: skipped > 0 ? 'warn' : 'ok', text: parts.join('，')};
}

function progressLabel(activeJob, job) {
  const step = typeof job?.step === 'string' ? job.step.trim() : '';
  if (step && step !== '正在处理' && step !== '准备放回' && step !== '准备清理') {
    return step;
  }
  const prog = job?.progress || activeJob?.progress || {};
  const total = Number(prog.total || activeJob?.total || 0);
  const done = Number(prog.done || 0);
  if (total > 0) {
    const current = Math.min(done + 1, total);
    return activeJob.kind === 'evict'
      ? `正在清第 ${current} 个，一共 ${total} 个`
      : `正在放回第 ${current} 个，一共 ${total} 个`;
  }
  return activeJob.kind === 'evict' ? '正在移走……' : '正在放回……';
}

function progressPercent(job) {
  const prog = job?.progress;
  if (!prog) return 8;
  const bt = Number(prog.bytesTotal || 0);
  const bd = Number(prog.bytesDone || 0);
  if (bt > 0 && bd >= 0) return Math.max(4, Math.min(100, Math.round((bd / bt) * 100)));
  const total = Number(prog.total || 0);
  const done = Number(prog.done || 0);
  if (total > 0 && done >= 0) return Math.max(4, Math.min(100, Math.round((done / total) * 100)));
  return 8;
}

export function mount(ctx) {
  const {root, projectId, run, signal, onDispose} = ctx;
  const filesApi = ctx.files || null;
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, STYLES];

  // Menu entry inside files-bar's "更多" dropdown.
  root.innerHTML = `<button type="button" class="fst-menu-btn" data-fst-open>
    <span class="ty-body">移走</span>
    <span class="ty-note">随时能放回来</span>
  </button>`;

  // In-page panel inserted inside .fl-stack above the sticky dock so progress and
  // cleared copies stay visible even when nothing is selected or the menu is closed.
  const flPage = root.closest('.fl-page');
  const stackEl = flPage?.querySelector('.fl-stack') || null;
  const dockEl = stackEl?.querySelector('[data-dock]') || null;
  const panelHost = document.createElement('section');
  panelHost.className = 'fst-panel';
  panelHost.setAttribute('data-fst-panel', '');
  panelHost.setAttribute('aria-label', '移走与放回');
  panelHost.hidden = true;
  if (stackEl) {
    stackEl.insertBefore(panelHost, dockEl);
  }

  let disposed = false;
  let planData = null;
  let planError = '';
  let planSeq = 0;
  let activeJob = readStoredJob(projectId);
  let latestJobSnapshot = activeJob?.snapshot || null;
  let lastResult = readSessionJson(resultStoreKey(projectId));
  let panelError = '';
  let showAllCleared = false;
  const rowErrors = new Map(); // assetId -> message
  let pollTimer = null;
  let pollInFlight = false;
  let activeDialog = null;
  let stopRequested = false;

  function closeMoreMenu() {
    const details = root.closest('details');
    if (details) details.open = false;
  }

  function closeDialog() {
    if (activeDialog) {
      const dlg = activeDialog;
      activeDialog = null;
      try { dlg.close(); } catch { /* already closed */ }
      dlg.remove();
    }
  }

  function saveActiveJob(next) {
    if (next && (!next.jobId || typeof next.jobId !== 'string')) {
      next = null;
    }
    activeJob = next;
    if (next) {
      writeSessionJson(jobStoreKey(projectId), {
        jobId: next.jobId,
        kind: next.kind,
        total: next.total || 0,
        startedAt: next.startedAt || Date.now(),
        step: next.step || '',
        snapshot: latestJobSnapshot || null,
      });
    } else {
      latestJobSnapshot = null;
      writeSessionJson(jobStoreKey(projectId), null);
    }
  }

  function saveResult(res) {
    lastResult = res;
    writeSessionJson(resultStoreKey(projectId), res);
  }

  function stopPolling() {
    if (pollTimer !== null) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function startPolling() {
    stopPolling();
    if (!activeJob?.jobId || disposed) return;
    const pollOnce = async () => {
      if (disposed || pollInFlight || !activeJob?.jobId) return;
      const targetJobId = activeJob.jobId;
      const targetKind = activeJob.kind;
      pollInFlight = true;
      try {
        const res = await run('jobs.show', {jobId: targetJobId}, {signal});
        if (disposed || activeJob?.jobId !== targetJobId) return;
        const job = res?.data || res;
        if (!job || typeof job !== 'object') return;
        latestJobSnapshot = job;
        if (job.state === 'queued' || job.state === 'running' || job.state === 'stopping') {
          saveActiveJob({...activeJob, step: progressLabel(activeJob, job)});
          renderPanel();
          return;
        }
        stopPolling();
        stopRequested = false;
        const summary = formatJobSummary(targetKind, job);
        saveActiveJob(null);
        saveResult({...summary, at: Date.now()});
        if (job.state === 'done' && targetKind === 'restore') {
          rowErrors.clear();
        }
        panelError = '';
        renderPanel();
        void loadPlan();
        filesApi?.reload?.();
      } catch (error) {
        if (disposed || signal?.aborted || activeJob?.jobId !== targetJobId) return;
        if (error?.status === 404 || error?.code === 'job_missing') {
          stopPolling();
          stopRequested = false;
          saveActiveJob(null);
          renderPanel();
          void loadPlan();
          return;
        }
        panelError = toldOr(error, '进度暂时没读到，后台任务还在跑');
        renderPanel();
      } finally {
        pollInFlight = false;
      }
    };
    void pollOnce();
    pollTimer = setInterval(pollOnce, 1000);
  }

  function renderPanel() {
    if (disposed || !panelHost.isConnected) return;
    const cards = [];

    if (activeJob) {
      const label = progressLabel(activeJob, latestJobSnapshot);
      const canStop = Boolean(activeJob.jobId) && latestJobSnapshot?.state !== 'stopping';
      const stopText = stopRequested || latestJobSnapshot?.state === 'stopping' ? '正在停下……' : '停下';
      cards.push(`<div class="fst-card" data-fst-progress role="status" aria-live="polite">
        <div class="fst-head">
          <div class="fst-head-text">
            <strong class="ty-row-title" data-fst-step>${esc(label)}</strong>
            <small class="ty-note">${activeJob.kind === 'evict' ? '可以离开这一页，移完回来看得到结果' : '可以离开这一页，放回完回来看得到结果'}</small>
          </div>
          <div class="fst-head-acts">
            <button type="button" class="fst-btn ty-note" data-fst-stop${canStop && !stopRequested ? '' : ' disabled'}>${esc(stopText)}</button>
          </div>
        </div>
        ${panelError ? `<div class="fst-notice ty-note" role="alert">${esc(panelError)}</div>` : ''}
        <div class="fst-bar" aria-hidden="true"><i class="fst-bar-fill" data-fst-fill></i></div>
      </div>`);
    } else if (lastResult?.text) {
      const toneCls = lastResult.tone === 'warn' ? ' fst-warn' : ' fst-ok';
      cards.push(`<div class="fst-card${toneCls}" data-fst-result role="status" aria-live="polite">
        <div class="fst-head">
          <div class="fst-head-text"><strong class="ty-body">${esc(lastResult.text)}</strong></div>
          <button type="button" class="fst-close-x ty-body" aria-label="知道了" data-fst-dismiss>×</button>
        </div>
      </div>`);
    }

    if (planError && !activeJob) {
      cards.push(`<div class="fst-card fst-warn" data-fst-plan-err role="alert">
        <div class="fst-head">
          <div class="fst-head-text">
            <strong class="ty-body">${esc(planError)}</strong>
            <small class="ty-note">归档里的原片没有动</small>
          </div>
          <button type="button" class="fst-btn ty-note" data-fst-retry-plan>再试一次</button>
        </div>
      </div>`);
    }

    const cleared = Array.isArray(planData?.cleared) ? planData.cleared : [];
    if (cleared.length > 0) {
      const showAllBtn = cleared.length >= 2 && cleared.some(r => !r.needDisk) && !activeJob;
      const collapsedLimit = 5;
      const hiddenCount = !showAllCleared && cleared.length > collapsedLimit ? cleared.length - collapsedLimit : 0;
      const visibleCleared = hiddenCount > 0 ? cleared.slice(0, collapsedLimit) : cleared;
      const rowsHtml = visibleCleared.map(row => {
        const aid = String(row.assetId || '');
        const needDisk = row.needDisk ? String(row.needDisk) : '';
        const offlineMsg = needDisk ? offlineRestoreText(needDisk) : '';
        const errMsg = rowErrors.get(aid) || '';
        const sameOfflineErr = Boolean(offlineMsg && errMsg === offlineMsg);
        const fname = fileBaseName(row.relPath);
        const statusLines = sameOfflineErr
          ? `<div class="fst-notice ty-note" role="alert" data-fst-need-disk data-fst-row-err>${esc(offlineMsg)}</div>`
          : `${offlineMsg ? `<small class="ty-note fst-offline" data-fst-need-disk>${esc(offlineMsg)}</small>` : ''}${errMsg ? `<div class="fst-notice ty-note" role="alert" data-fst-row-err>${esc(errMsg)}</div>` : ''}`;
        return `<li class="fst-item" data-fst-cleared-row="${esc(aid)}">
          <div class="fst-item-info">
            <strong class="ty-body">${esc(row.title || fname || aid)}</strong>
            <small class="ty-note">${esc(sizeLabel(row.bytes))}${fname ? ` · ${esc(fname)}` : ''}</small>
            ${statusLines}
          </div>
          <div class="fst-item-acts">
            <button type="button" class="fst-btn ty-note" data-fst-restore="${esc(aid)}"${activeJob ? ' disabled' : ''}>放回来</button>
          </div>
        </li>`;
      }).join('');
      const expandBtn = hiddenCount > 0
        ? `<button type="button" class="fst-more-toggle ty-note" data-fst-expand-cleared>还有 ${hiddenCount} 个</button>`
        : '';
      cards.push(`<div class="fst-card" data-fst-cleared>
        <div class="fst-head">
          <div class="fst-head-text">
            <h2 class="sec-title ty-row-title" data-typo-role="heading">已移走 ${cleared.length} 个</h2>
            <small class="ty-note">放回原来的位置，放之前先核对是不是同一份</small>
          </div>
          ${showAllBtn ? '<button type="button" class="fst-btn ty-note" data-fst-restore-all>全部放回来</button>' : ''}
        </div>
        ${panelError && !activeJob ? `<div class="fst-notice ty-note" role="alert">${esc(panelError)}</div>` : ''}
        <ul class="fst-list">${rowsHtml}</ul>
        ${expandBtn}
      </div>`);
    } else if (planData?.remind && Number(planData.freesBytes) > 0 && !activeJob) {
      cards.push(`<div class="fst-card" data-fst-remind>
        <div class="fst-head">
          <div class="fst-head-text">
            <strong class="ty-body">已发布 ${Number(planData.remind.days) || 30} 天，还有 ${esc(sizeLabel(planData.freesBytes))} 可以腾出来</strong>
            <small class="ty-note">选中素材后在底栏「更多」里点「移走」，随时能放回来</small>
          </div>
        </div>
      </div>`);
    }

    if (!cards.length) {
      panelHost.hidden = true;
      panelHost.replaceChildren();
      return;
    }
    panelHost.hidden = false;
    panelHost.innerHTML = cards.join('');
    const fillEl = panelHost.querySelector('[data-fst-fill]');
    if (fillEl) {
      fillEl.style.setProperty('--fst-pct', `${progressPercent(latestJobSnapshot)}%`);
    }
  }

  async function loadPlan() {
    if (disposed) return null;
    const seq = ++planSeq;
    try {
      const res = await run('footage.copies.show', {projectId}, {signal});
      if (disposed || seq !== planSeq) return null;
      planData = res?.data || res;
      planError = '';
      renderPanel();
      return planData;
    } catch (error) {
      if (disposed || signal?.aborted || seq !== planSeq) return null;
      planError = toldOr(error, '可移走清单没读到，归档里的原片没有动');
      renderPanel();
      return null;
    }
  }

  async function runRestore(assetIds) {
    if (activeJob) return;
    panelError = '';
    const targets = Array.isArray(assetIds) && assetIds.length ? assetIds : null;
    const key = crypto.randomUUID();
    try {
      const args = targets ? {projectId, assetIds: targets, key} : {projectId, key};
      // Do not pass page signal so restore finishes even if user leaves immediately.
      const res = await deskRun('footage.restore', args, {key});
      const data = res?.data || res;
      if (targets) targets.forEach(id => rowErrors.delete(id));
      else rowErrors.clear();
      if (data?.jobId) {
        stopRequested = false;
        latestJobSnapshot = null;
        saveResult(null);
        saveActiveJob({
          jobId: data.jobId,
          kind: 'restore',
          total: targets ? targets.length : (planData?.cleared?.length || 0),
          startedAt: Date.now(),
          step: '',
        });
        if (!disposed) {
          renderPanel();
          startPolling();
        }
        return;
      }
      const msg = '后台放回任务没起来，原来的文件没有动';
      if (targets?.length === 1) rowErrors.set(String(targets[0]), msg);
      else panelError = msg;
      if (!disposed) renderPanel();
    } catch (error) {
      const offline = error?.code === 'source_offline' || error?.status === 409;
      let fallback = toldOr(error, '没能放回来，原来的文件没有动');
      if (offline && targets?.length === 1) {
        const matched = (planData?.cleared || []).find(r => String(r.assetId) === String(targets[0]));
        if (matched?.needDisk) {
          fallback = offlineRestoreText(matched.needDisk);
        }
      }
      if (targets?.length === 1) {
        rowErrors.set(String(targets[0]), fallback);
      } else {
        panelError = fallback;
      }
      if (!disposed) renderPanel();
    }
  }

  async function runStopJob() {
    if (!activeJob?.jobId || stopRequested) return;
    stopRequested = true;
    panelError = '';
    renderPanel();
    try {
      if (typeof ctx.stopJob === 'function') {
        await ctx.stopJob(activeJob.jobId);
      } else {
        await run('jobs.stop', {jobId: activeJob.jobId}, {signal});
      }
    } catch (error) {
      stopRequested = false;
      panelError = toldOr(error, '没能停下，可以再试一次');
      if (!disposed) renderPanel();
    }
  }

  function renderDialogLoading(dlg) {
    dlg.innerHTML = `<div class="fst-by ty-note">${TRASH_ICON}<span>确认移走</span></div>
      <h2 class="sec-title ty-secondary-page-title" data-typo-role="heading">正在算能腾出多少……</h2>
      <p class="ty-note fst-sum">核对归档副本和磁盘位置，不会动原片</p>
      <div class="fst-dlg-foot">
        <div class="fst-acts"><button type="button" class="fst-btn ty-body" data-fst-close>先不</button></div>
      </div>`;
  }

  function renderDialogError(dlg, message, onRetry) {
    dlg.innerHTML = `<div class="fst-by ty-note">${TRASH_ICON}<span>确认移走</span></div>
      <h2 class="sec-title ty-secondary-page-title" data-typo-role="heading">可移走清单没读到</h2>
      <div class="fst-state-wrap">
        <div class="fst-notice ty-note" role="alert">${esc(message)}</div>
        <p class="ty-note">归档里的原片和作品文件都没有动。</p>
      </div>
      <div class="fst-dlg-foot">
        <div class="fst-acts">
          <button type="button" class="fst-btn ty-body" data-fst-close>先不</button>
          <button type="button" class="fst-btn fst-pri ty-body" data-fst-dlg-retry>再试一次</button>
        </div>
      </div>`;
    dlg.querySelector('[data-fst-dlg-retry]')?.addEventListener('click', onRetry);
  }

  function renderDialogPlan(dlg, plan, selectedRowIds, {notice = '', stale = false} = {}) {
    const summary = summarizePlanForSelection(plan, selectedRowIds);
    const totalCount = summary.clearable.length + summary.blocked.length + summary.unregisteredCount + summary.missingCount;
    const clearCount = summary.clearableIds.length;
    const hasPrimary = clearCount > 0;
    const clearBytesText = sizeLabel(summary.freesBytes);
    const title = hasPrimary
      ? `移走这 ${clearCount} 个副本`
      : (totalCount > 0 ? `这 ${totalCount} 个还不能移走` : '没有选中的可移走副本');

    const clearableRows = summary.clearable.map(it => {
      const fname = fileBaseName(it.relPath);
      return `<li class="fst-dlg-row">
      <strong class="ty-body">${esc(it.title || fname || it.assetId)}</strong>
      <small class="ty-note fst-dlg-meta">${esc(sizeLabel(it.bytes))}${fname ? ` · ${esc(fname)}` : ''}</small>
    </li>`;
    }).join('');

    const blockedItems = summary.blocked.map(it => {
      const fname = fileBaseName(it.relPath);
      return `<li class="fst-dlg-row fst-blocked">
      <strong class="ty-body">${esc(it.title || fname || it.assetId)}</strong>
      <small class="ty-note">${esc(reasonMessage(it))}</small>
    </li>`;
    });
    if (summary.unregisteredCount > 0) {
      blockedItems.push(`<li class="fst-dlg-row fst-blocked">
        <strong class="ty-body">没归档的 ${summary.unregisteredCount} 个素材</strong>
        <small class="ty-note">还没归档</small>
      </li>`);
    }
    if (summary.missingCount > 0) {
      blockedItems.push(`<li class="fst-dlg-row fst-blocked">
        <strong class="ty-body">另外 ${summary.missingCount} 个素材</strong>
        <small class="ty-note">不在可移走清单里，不会删</small>
      </li>`);
    }

    const fxRows = [];
    if (clearableRows) {
      fxRows.push(`<div><dt class="ty-label">能移走</dt><dd><ul class="fst-dlg-list">${clearableRows}</ul></dd></div>`);
    }
    if (blockedItems.length) {
      fxRows.push(`<div><dt class="ty-label">不能移</dt><dd><ul class="fst-dlg-list">${blockedItems.join('')}</ul></dd></div>`);
    }
    if (!fxRows.length) {
      fxRows.push('<div><dt class="ty-label">说明</dt><dd><p class="ty-note">请先勾选要移走的素材。</p></dd></div>');
    }

    dlg.innerHTML = `<div class="fst-by ty-note">${TRASH_ICON}<span>确认移走</span></div>
      <h2 class="sec-title ty-secondary-page-title" data-typo-role="heading">${esc(title)}</h2>
      ${hasPrimary
        ? `<p class="ty-body fst-sum">能腾出 <strong data-fst-frees>${esc(clearBytesText)}</strong>。随时能放回来，归档里的原片不会动。</p>`
        : '<p class="ty-note fst-sum">这些文件暂时不满足移走条件，这次不会删任何文件。</p>'}
      <dl class="fst-fx">${fxRows.join('')}</dl>
      <div class="fst-dlg-foot">
        <div class="fst-notice ty-note" data-fst-dlg-err role="alert"${notice ? '' : ' hidden'}>${esc(notice)}</div>
        <div class="fst-acts">
          <button type="button" class="fst-btn ty-body" data-fst-close>${hasPrimary ? '先不' : '知道了'}</button>
          ${hasPrimary ? `<button type="button" class="fst-btn fst-pri ty-body" data-fst-confirm${stale ? '' : ''}>移走这 ${clearCount} 个</button>` : ''}
        </div>
      </div>`;

    const confirmBtn = dlg.querySelector('[data-fst-confirm]');
    const errEl = dlg.querySelector('[data-fst-dlg-err]');
    let submitKey = crypto.randomUUID();
    let submitting = false;

    confirmBtn?.addEventListener('click', async () => {
      if (submitting) return;
      submitting = true;
      confirmBtn.disabled = true;
      if (errEl) {
        errEl.hidden = true;
        errEl.textContent = '';
      }
      const assetIds = summary.clearableIds;
      const expectedRevision = plan.revision;
      const plannedCount = assetIds.length;

      try {
        // Do not pass page signal so the background job starts even if user navigates away.
        const res = await deskRun('footage.copies.evict', {
          projectId,
          assetIds,
          revision: expectedRevision,
          key: submitKey,
        }, {revision: expectedRevision, key: submitKey});
        const data = res?.data || res;

        if (!data?.jobId) {
          submitting = false;
          confirmBtn.disabled = false;
          if (errEl) {
            errEl.hidden = false;
            errEl.textContent = '后台移走任务没起来，原来的文件没有动';
          }
          return;
        }

        stopRequested = false;
        latestJobSnapshot = null;
        saveResult(null);
        saveActiveJob({
          jobId: data.jobId,
          kind: 'evict',
          total: plannedCount,
          startedAt: Date.now(),
          step: `正在清第 1 个，一共 ${plannedCount} 个`,
        });
        if (activeDialog === dlg) closeDialog();
        if (!disposed) {
          renderPanel();
          startPolling();
        } else {
          window.dispatchEvent(new CustomEvent('fst:update', {detail: {projectId}}));
        }
      } catch (error) {
        submitting = false;
        if (error?.code === 'stale_revision') {
          submitKey = crypto.randomUUID();
          if (activeDialog === dlg) {
            renderDialogLoading(dlg);
            const refreshed = await loadPlan();
            if (activeDialog !== dlg || disposed) return;
            if (!refreshed) {
              renderDialogError(dlg, planError || '清单刚刚变了，重新读取没成功，请再试一次', () => void openClearDialog());
              return;
            }
            renderDialogPlan(dlg, refreshed, filesApi?.selected?.() || selectedRowIds, {
              notice: '清单刚刚变了，已重新算好，请核对后再点',
              stale: true,
            });
          }
          return;
        }
        confirmBtn.disabled = false;
        if (errEl) {
          errEl.hidden = false;
          errEl.textContent = toldOr(error, '没能移走，原来的文件没有动');
        }
      }
    });
  }

  async function openClearDialog() {
    closeMoreMenu();
    closeDialog();
    const selectedRowIds = filesApi?.selected?.() || [];
    const dlg = document.createElement('dialog');
    dlg.className = 'fst-dlg';
    dlg.setAttribute('aria-label', '确认移走');
    renderDialogLoading(dlg);
    dlg.addEventListener('click', e => {
      if (isOutsideDialog(dlg, e) || e.target.closest('[data-fst-close]')) {
        closeDialog();
      }
    });
    dlg.addEventListener('cancel', e => {
      e.preventDefault();
      closeDialog();
    });
    document.body.append(dlg);
    activeDialog = dlg;
    dlg.showModal();

    const freshPlan = await loadPlan();
    if (activeDialog !== dlg || disposed) return;
    if (!freshPlan) {
      renderDialogError(dlg, planError || '可移走清单没读到，原来的文件没有动', () => void openClearDialog());
      return;
    }
    renderDialogPlan(dlg, freshPlan, selectedRowIds);
  }

  root.addEventListener('click', e => {
    if (e.target.closest('[data-fst-open]')) {
      void openClearDialog();
    }
  }, {signal});

  panelHost.addEventListener('click', e => {
    if (e.target.closest('[data-fst-stop]')) {
      void runStopJob();
      return;
    }
    if (e.target.closest('[data-fst-dismiss]')) {
      saveResult(null);
      renderPanel();
      return;
    }
    if (e.target.closest('[data-fst-retry-plan]')) {
      panelError = '';
      void loadPlan();
      return;
    }
    if (e.target.closest('[data-fst-expand-cleared]')) {
      showAllCleared = true;
      renderPanel();
      return;
    }
    const restoreBtn = e.target.closest('[data-fst-restore]');
    if (restoreBtn) {
      void runRestore([restoreBtn.dataset.fstRestore]);
      return;
    }
    if (e.target.closest('[data-fst-restore-all]')) {
      void runRestore(null);
    }
  }, {signal});

  window.addEventListener('fst:update', e => {
    if (disposed || e.detail?.projectId !== projectId) return;
    activeJob = readStoredJob(projectId);
    latestJobSnapshot = activeJob?.snapshot || null;
    lastResult = readSessionJson(resultStoreKey(projectId));
    renderPanel();
    if (activeJob?.jobId) startPolling();
    void loadPlan();
    filesApi?.reload?.();
  }, {signal});

  // Boot: restore any in-flight job progress & read current cleared copies list.
  renderPanel();
  if (activeJob?.jobId) {
    startPolling();
  }
  void loadPlan();

  const dispose = () => {
    if (disposed) return;
    disposed = true;
    stopPolling();
    closeDialog();
    panelHost.remove();
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== STYLES);
  };
  onDispose?.(dispose);
  return {dispose};
}

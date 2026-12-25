/* Bottom finalize & deliver bar slot (data-slot="bar") for the film screen. */
import {openDialog, run as deskRun} from '/ui/desk.js';

const STYLES = `
.desk-film .film-bar-slot:has(.fb-bar){position:sticky;bottom:14px;z-index:5;min-height:0}
.fb-bar{display:flex;align-items:center;gap:8px;width:100%;max-width:100%;min-width:0;padding:10px 12px 10px 20px;border-radius:16px;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-float),inset 0 0 0 1px var(--rule);font-family:var(--f-ui)}
.fb-copy{flex:1 1 auto;min-width:0}
.fb-head{display:block;color:var(--ink);overflow-wrap:anywhere}
.fb-ver{white-space:nowrap}
.fb-note{display:block;margin-top:1px;color:var(--ink-3);font-family:var(--f-tx);overflow-wrap:anywhere}
.fb-note.fb-warn{color:var(--warn)}
.fb-note.fb-ok{color:var(--ok)}
.fb-err{margin:4px 0 0;color:var(--cut);font-family:var(--f-tx);overflow-wrap:anywhere}
.fb-acts{display:flex;align-items:center;gap:8px;flex:0 0 auto}
.fb-bar .fb-btn{min-height:42px;white-space:nowrap}
.fb-bar .fb-btn.pri{padding:9px 20px}
dialog.fb-dialog{width:min(460px,calc(100vw - 32px));max-height:100dvh;padding:24px 26px 22px;border:0;border-radius:var(--r-lg);background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal);overscroll-behavior:contain;font-family:var(--f-ui)}
dialog.fb-dialog::backdrop{background:var(--scrim)}
.fb-dlg-head{margin:0;color:var(--ink)}
.fb-dlg-copy{margin:14px 0 18px;color:var(--ink-2);overflow-wrap:anywhere}
.fb-dlg-list{margin:16px 0 18px;padding:0;display:grid;gap:0}
.fb-dlg-row{display:grid;grid-template-columns:72px minmax(0,1fr);gap:12px;align-items:start;padding:10px 0;border-top:1px solid var(--rule)}
.fb-dlg-row:first-child{border-top:0}
.fb-dlg-row dt{margin:0;padding-top:2px;color:var(--ink-3)}
.fb-dlg-row dd{margin:0;min-width:0;color:var(--ink);overflow-wrap:anywhere}
.fb-dlg-num{white-space:nowrap;font-variant-numeric:tabular-nums}
.fb-dlg-err{margin:0 0 16px;padding:10px 12px;border-radius:var(--r-md);background:var(--cut-bg);border:1px solid var(--cut-line);color:var(--cut);overflow-wrap:anywhere}
.fb-dlg-err[hidden]{display:none}
.fb-dlg-acts{display:flex;align-items:center;justify-content:flex-end;gap:10px;flex-wrap:wrap}
.fb-dialog .fb-btn{min-height:42px;white-space:nowrap}
.fb-dialog .fb-btn.pri{padding:9px 20px}
@media (max-width:860px){
  .desk-film .film-bar-slot:has(.fb-bar){bottom:calc(66px + env(safe-area-inset-bottom))}
  .fb-bar{flex-wrap:wrap;gap:8px;padding:10px;border-radius:20px}
  .fb-copy{flex:1 1 100%;padding:0 4px}
  .fb-acts{flex:1 1 100%;flex-wrap:wrap}
  .fb-bar .fb-btn{flex:1 1 0;min-height:42px;padding:8px 10px}
  .fb-bar .fb-acts:has(> .fb-btn:nth-child(3)) .fb-btn{flex:1 1 auto}
  dialog.fb-dialog{padding:20px 18px 18px}
  .fb-dialog .fb-btn{min-height:42px}
}
`;

const esc = value => String(value ?? '').replace(/[&<>"']/g, ch =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));

function formatClock(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

function formatHm(raw) {
  if (!raw) return '';
  const dt = new Date(raw);
  if (!Number.isFinite(dt.getTime())) return '';
  return `${String(dt.getHours()).padStart(2, '0')}:${String(dt.getMinutes()).padStart(2, '0')}`;
}

function formatMonthDayHm(raw) {
  if (!raw) return '';
  const dt = new Date(raw);
  if (!Number.isFinite(dt.getTime())) return '';
  return `${dt.getMonth() + 1} 月 ${dt.getDate()} 日 ${String(dt.getHours()).padStart(2, '0')}:${String(dt.getMinutes()).padStart(2, '0')}`;
}

function formatBytes(raw) {
  const n = Math.max(0, Number(raw) || 0);
  const gb = 1024 ** 3;
  const mb = 1024 ** 2;
  const kb = 1024;
  if (n >= gb) return `${(n / gb).toFixed(1)} GB`;
  if (n >= 10 * mb) return `${Math.round(n / mb)} MB`;
  if (n >= mb) return `${(n / mb).toFixed(1)} MB`;
  if (n >= kb) return `${Math.max(1, Math.round(n / kb))} KB`;
  return `${Math.round(n)} B`;
}

function versionLabel(ver) {
  if (!ver) return '';
  const raw = typeof ver.label === 'string' ? ver.label.trim() : '';
  if (raw) return raw;
  const num = Number(ver.versionNumber);
  return Number.isFinite(num) && num > 0 ? `第 ${num} 版` : '这一版';
}

function checkSummary(ver) {
  const checks = Array.isArray(ver?.checks) ? ver.checks : [];
  const fails = checks.filter(c => c?.status === 'fail');
  if (fails.length > 0) return `有 ${fails.length} 项没过，先改好`;
  const warns = checks.filter(c => c?.status === 'warn');
  if (warns.length > 0) return `还有 ${warns.length} 处没听`;
  if (checks.length > 0 && checks.every(c => c?.status === 'pass')) return '检查都过了';
  return '这一版已存好';
}

function failedCheckTitles(ver) {
  const checks = Array.isArray(ver?.checks) ? ver.checks : [];
  return checks
    .filter(c => c?.status === 'fail')
    .map(c => String(c.title || c.id || '').trim())
    .filter(Boolean);
}

function mapSubmitError(error, ver, listData, {forDeliver = false} = {}) {
  const code = error?.code || '';
  const status = error?.status || 0;
  if (code === 'already_delivered') {
    if (typeof error?.told === 'string' && (
      error.told.includes('更新电脑上的策划台助手')
      || error.told.includes('不知道助手是哪个版本')
      || error.told.includes('正在交回途中')
    )) {
      return error.told;
    }
    const deliveredId = listData?.deliver?.versionId;
    const deliveredVer = deliveredId && Array.isArray(listData?.versions)
      ? listData.versions.find(v => v.versionId === deliveredId)
      : null;
    const deliveredName = versionLabel(deliveredVer) || '上一版';
    return `这件任务已经交过${deliveredName}，新的一版先存在这台电脑`;
  }
  if (code === 'version_failed') {
    const titles = failedCheckTitles(ver);
    return titles.length
      ? `${titles.join('、')}没过，先改好再${forDeliver ? '交' : '定版'}`
      : `这一版有检查没过，先改好再${forDeliver ? '交' : '定版'}`;
  }
  if (status === 413 || code === 'preview_too_large') {
    return '小样太大，超过 20 MB，请缩短时长或压小一点';
  }
  if (code === 'video_identity_stale') {
    return '作品交接有变化，请重新打开这一页';
  }
  if (code === 'deliver_unavailable') {
    return '这一版现在还不能交回';
  }
  return error?.told || (forDeliver ? '没交成，请再试一次' : '没存上，请再试一次');
}

export function mount(ctx) {
  const {root, signal} = ctx;
  const css = new CSSStyleSheet();
  css.replaceSync(STYLES);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, css];

  let disposed = false;
  let listData = null;
  let driveData = null;
  let driveSeq = 0;
  let selectedId = null;
  let readError = '';
  let actionError = '';
  let busy = false;
  let pollTimer = null;
  let drivePollTimer = null;
  let syncTimer = null;
  let activeDialog = null;
  let lastRenderSig = '';
  let readInFlight = null;

  const hasDriveOp = Array.isArray(ctx.catalog) && ctx.catalog.some(item => item?.op === 'film.drive.show');
  const deskHost = root.closest('.desk-film') || document.querySelector('.desk-film');

  function findVersion(versionId) {
    const versions = Array.isArray(listData?.versions) ? listData.versions : [];
    return versions.find(v => v.versionId === versionId) || null;
  }

  function resolveSelectedVersion() {
    const versions = Array.isArray(listData?.versions) ? listData.versions : [];
    if (!versions.length) return null;
    if (selectedId && versions.some(v => v.versionId === selectedId)) {
      return findVersion(selectedId);
    }
    const draftId = ctx.draft?.versionId;
    if (draftId && versions.some(v => v.versionId === draftId)) {
      selectedId = draftId;
      return findVersion(draftId);
    }
    const fallbackId = listData.currentVersionId && versions.some(v => v.versionId === listData.currentVersionId)
      ? listData.currentVersionId
      : versions[0].versionId;
    selectedId = fallbackId;
    return findVersion(fallbackId);
  }

  function stopPoll() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    if (drivePollTimer) {
      clearTimeout(drivePollTimer);
      drivePollTimer = null;
    }
  }

  function syncPoll() {
    stopPoll();
    const state = listData?.deliver?.state;
    if (disposed || signal.aborted) return;
    if (state === 'sending' || state === 'waiting') {
      pollTimer = setTimeout(() => {
        pollTimer = null;
        if (!disposed && !signal.aborted) loadList({silent: true});
      }, 2000);
    }
    if (hasDriveOp && driveData?.state === 'uploading') {
      drivePollTimer = setTimeout(() => {
        drivePollTimer = null;
        if (!disposed && !signal.aborted) {
          const ver = resolveSelectedVersion();
          loadDrive(ver?.versionId, {silent: true});
        }
      }, 1000);
    }
  }

  function computeView() {
    const ver = resolveSelectedVersion();
    if (!ver) return null;
    const label = versionLabel(ver);
    const clock = formatClock(ver.durationSeconds);
    const checks = checkSummary(ver);
    const isFinal = Boolean(listData?.finalVersionId && listData.finalVersionId === ver.versionId);
    const rawDeliver = listData?.deliver;
    const deliver = rawDeliver && typeof rawDeliver === 'object' ? rawDeliver : null;
    const dState = deliver?.state || 'none';
    const dAvail = Boolean(deliver?.available);
    const dReread = Boolean(deliver?.reread);
    const dRehandoff = Boolean(deliver?.rehandoff);
    const dMsg = typeof deliver?.message === 'string' ? deliver.message.trim() : '';
    const dVerId = deliver?.versionId || null;
    const dVer = dVerId ? findVersion(dVerId) : null;
    const dVerName = versionLabel(dVer) || '上一版';
    const dTime = formatHm(deliver?.at);

    let note = '';
    let noteTone = '';
    let secondary = [{action: 'back', label: '回去再改'}];
    let primary = null;

    if (dState === 'sending') {
      note = dMsg || '正在交回';
      noteTone = '';
    } else if (dState === 'waiting') {
      note = dMsg.includes('断网了，连上会接着传') ? dMsg : '断网了，连上会接着传';
      noteTone = 'fb-warn';
    } else if (dState === 'delivered') {
      if (dVerId && dVerId === ver.versionId) {
        note = `${label}已交回${dTime ? `，${dTime}` : ''}`;
        noteTone = 'fb-ok';
      } else if (isFinal) {
        if (dAvail) {
          note = `${dVerName}已交回。这一版也能交过去，前一版留着`;
          noteTone = 'fb-ok';
          primary = {action: 'open-deliver', label: '交回策划台'};
        } else if (dMsg && dMsg !== '已交回' && dMsg !== '已交回策划台') {
          note = dMsg;
          noteTone = 'fb-warn';
        } else {
          note = `这一版已经定了。这件任务已经交过${dVerName}，新的一版先存在这台电脑`;
          noteTone = 'fb-warn';
        }
      } else {
        if (!dAvail && dMsg && dMsg !== '已交回' && dMsg !== '已交回策划台') {
          note = `${checks}。${dMsg}`;
          noteTone = 'fb-warn';
        } else {
          note = `${checks}。这件任务已经交过${dVerName}，新的一版先存在这台电脑`;
        }
        primary = {action: 'finalize', label: '就用这一版'};
      }
    } else if (dState === 'failed') {
      if (dAvail) {
        note = dMsg || '交回没做成，再试一次';
        noteTone = 'fb-warn';
        primary = isFinal
          ? {action: 'retry-deliver', label: '再试一次'}
          : {action: 'finalize', label: '就用这一版'};
      } else if (dReread) {
        // Deliver status unreadable: re-reading can recover, never collapse to no-task.
        note = dMsg || '交回状态没读到，稍后再看';
        noteTone = 'fb-warn';
        if (isFinal) {
          primary = {action: 'retry-read', label: '再试一次'};
        } else {
          secondary.push({action: 'retry-read', label: '再试一次'});
          primary = {action: 'finalize', label: '就用这一版'};
        }
      } else if (dRehandoff) {
        // Planner must re-handoff this task: no dead primary "再试一次", offer check button.
        note = dMsg || '没交成，到策划台重新交过来以后再交';
        noteTone = 'fb-warn';
        if (isFinal) {
          secondary.push({action: 'retry-read', label: '看看交过来没有'});
        } else {
          primary = {action: 'finalize', label: '就用这一版'};
        }
      } else {
        // Preview too large / source changed: nobody is re-handing off, keep only 回去再改 on finalized.
        note = dMsg || '这一版先不能交回';
        noteTone = 'fb-warn';
        if (!isFinal) {
          primary = {action: 'finalize', label: '就用这一版'};
        }
      }
    } else if (dAvail && dState === 'ready') {
      if (isFinal) {
        note = `这一版已经定了。${checks}`;
        noteTone = 'fb-ok';
        primary = {action: 'open-deliver', label: '交回策划台'};
      } else {
        note = `${checks}。定下来以后，随时能找回这一版`;
        primary = {action: 'finalize', label: '就用这一版'};
      }
    } else {
      // No task (or deliver absent): keep completely local with no mention of 策划台.
      if (isFinal) {
        note = '这一版已经定了。随时能找回这一版';
        noteTone = 'fb-ok';
      } else {
        note = `${checks}。定下来以后，随时能找回这一版`;
        primary = {action: 'finalize', label: '就用这一版'};
      }
    }

    const drive = driveData && typeof driveData === 'object' ? driveData : null;
    const driveConfig = drive?.configState || 'absent';
    const driveForVer = drive && (!drive.versionId || drive.versionId === ver.versionId) ? drive : null;
    const driveState = driveConfig === 'ok' ? (driveForVer?.state || 'idle') : driveConfig;

    if (driveConfig === 'broken') {
      if (isFinal) {
        note = drive?.message || '手机云盘的命令找不到了';
        noteTone = 'fb-warn';
      } else if (dState === 'none' || (dAvail && dState === 'ready')) {
        note = `${checks}。${drive?.message || '手机云盘的命令找不到了'}`;
        noteTone = 'fb-warn';
      }
    } else if (driveConfig === 'ok') {
      if (!isFinal) {
        if (dState === 'none' || (dAvail && dState === 'ready')) {
          note = `${checks}。定下来以后能存到手机云盘`;
        }
      } else if (dState !== 'sending' && dState !== 'waiting') {
        const hasDeliverPrimary = Boolean(primary);
        const sizeText = formatBytes(driveForVer?.byteSize ?? ver.byteSize ?? 0);
        if (driveState === 'uploading') {
          let elapsed = Math.max(0, Math.floor(Number(driveForVer?.elapsedSeconds) || 0));
          if (driveForVer?.startedAt) {
            const startedMs = Date.parse(driveForVer.startedAt);
            if (Number.isFinite(startedMs)) {
              elapsed = Math.max(elapsed, Math.floor((Date.now() - startedMs) / 1000));
            }
          }
          note = `正在存到手机云盘，${sizeText}，已经传了 ${elapsed} 秒`;
          noteTone = '';
          secondary.push({action: 'stop-drive', label: '停下'});
        } else if (driveState === 'done') {
          const doneTime = formatMonthDayHm(driveForVer?.finishedAt || driveForVer?.startedAt);
          if (driveForVer?.alreadyOnDrive) {
            note = doneTime ? `已经在手机云盘里，${doneTime}` : '已经在手机云盘里';
          } else {
            note = doneTime ? `已存到手机云盘，${doneTime}` : '已存到手机云盘';
          }
          noteTone = 'fb-ok';
          secondary.push({action: 'open-drive', label: '再存一次'});
        } else if (driveState === 'failed') {
          if (driveForVer?.errorCode === 'command_missing') {
            note = '手机云盘的命令找不到了';
            noteTone = 'fb-warn';
          } else {
            note = (typeof driveForVer?.message === 'string' && driveForVer.message.trim())
              ? driveForVer.message.trim()
              : '没存到手机云盘，请再试一次';
            noteTone = 'fb-warn';
            if (hasDeliverPrimary) {
              secondary.push({action: 'retry-drive', label: '再试一次'});
            } else {
              primary = {action: 'retry-drive', label: '再试一次'};
            }
          }
        } else if (driveState === 'stopped') {
          note = '已停下，还能再存到手机云盘';
          noteTone = 'fb-warn';
          if (hasDeliverPrimary) {
            secondary.push({action: 'open-drive', label: '存到手机云盘'});
          } else {
            primary = {action: 'open-drive', label: '存到手机云盘'};
          }
        } else {
          note = '这一版已经定了，能存到手机云盘';
          noteTone = 'fb-ok';
          if (hasDeliverPrimary) {
            secondary.push({action: 'open-drive', label: '存到手机云盘'});
          } else {
            primary = {action: 'open-drive', label: '存到手机云盘'};
          }
        }
      }
    }

    return {
      ver,
      head: `${label}，${clock}`,
      note,
      noteTone,
      secondary,
      primary,
      error: actionError || readError,
    };
  }

  function render() {
    if (disposed || signal.aborted) return;
    if (!listData) {
      if (readError) {
        const sig = `ERR\0${readError}`;
        if (sig === lastRenderSig) return;
        lastRenderSig = sig;
        root.innerHTML = `<div class="fb-bar" data-design-id="film-bar">
          <div class="fb-copy"><b class="fb-head ty-row-title">成片信息没读到</b><small class="fb-note fb-warn ty-note">${esc(readError)}</small></div>
          <div class="fb-acts">
            <button type="button" class="btn fb-btn ty-body" data-fb-back>回去再改</button>
            <button type="button" class="btn fb-btn pri ty-row-title" data-fb-retry-read>再试一次</button>
          </div>
        </div>`;
      } else {
        lastRenderSig = '';
        root.replaceChildren();
      }
      return;
    }

    const view = computeView();
    if (!view) {
      lastRenderSig = '';
      root.replaceChildren();
      return;
    }

    const sig = JSON.stringify([
      view.ver.versionId,
      view.head,
      view.note,
      view.noteTone,
      view.secondary,
      view.primary,
      view.error,
      busy,
    ]);
    if (sig === lastRenderSig) return;
    lastRenderSig = sig;

    const secsHtml = view.secondary.map(btn =>
      `<button type="button" class="btn fb-btn ty-body" data-fb-${esc(btn.action)}${busy ? ' disabled' : ''}>${esc(btn.label)}</button>`
    ).join('');
    const priHtml = view.primary
      ? `<button type="button" class="btn fb-btn pri ty-row-title" data-fb-${esc(view.primary.action)}${busy ? ' disabled' : ''}>${esc(view.primary.label)}</button>`
      : '';
    const errHtml = view.error
      ? `<p class="fb-err ty-note" role="alert">${esc(view.error)}</p>`
      : '';

    root.innerHTML = `<div class="fb-bar" data-design-id="film-bar">
      <div class="fb-copy">
        <b class="fb-head ty-row-title"><span class="fb-ver">${esc(view.head)}</span></b>
        <small class="fb-note ${esc(view.noteTone)} ty-note">${esc(view.note)}</small>
        ${errHtml}
      </div>
      <div class="fb-acts">${secsHtml}${priHtml}</div>
    </div>`;
  }

  async function loadDrive(versionId, {silent = true} = {}) {
    if (!hasDriveOp || disposed || signal.aborted || !ctx.projectId) return null;
    const seq = ++driveSeq;
    try {
      const args = versionId
        ? {projectId: ctx.projectId, versionId}
        : {projectId: ctx.projectId};
      const resp = await ctx.run('film.drive.show', args, {signal});
      if (disposed || signal.aborted || seq !== driveSeq) return null;
      if (versionId && selectedId && versionId !== selectedId) return null;
      if (resp?.data && typeof resp.data === 'object') {
        driveData = resp.data;
        render();
        syncPoll();
      }
      return driveData;
    } catch (error) {
      if (disposed || signal.aborted || seq !== driveSeq) return null;
      if (!silent) {
        actionError = error?.told || '手机云盘状态没读到，请再试一次';
        render();
      }
      syncPoll();
      return null;
    }
  }

  async function loadList({silent = false} = {}) {
    if (disposed || signal.aborted || !ctx.projectId) return null;
    if (readInFlight) return readInFlight;
    const promise = (async () => {
      try {
        const resp = await ctx.run('film.list', {projectId: ctx.projectId}, {signal});
        if (disposed || signal.aborted) return null;
        if (!resp?.data || !Array.isArray(resp.data.versions)) {
          throw new Error('invalid');
        }
        listData = resp.data;
        readError = '';
        if (hasDriveOp) {
          const ver = resolveSelectedVersion();
          await loadDrive(ver?.versionId, {silent: true});
          if (disposed || signal.aborted) return null;
        }
        render();
        syncPoll();
        return listData;
      } catch (error) {
        if (disposed || signal.aborted) return null;
        if (!silent || !listData) {
          readError = '成片状态没读到，请再试一次';
          render();
        }
        syncPoll();
        return null;
      } finally {
        readInFlight = null;
      }
    })();
    readInFlight = promise;
    return promise;
  }

  async function finalizeVersion(ver) {
    if (!ver || busy) return;
    busy = true;
    actionError = '';
    render();
    try {
      // Writes do not carry page signal so leaving mid-save still finishes persisting.
      const resp = await deskRun(
        'film.submit',
        {projectId: ctx.projectId, versionId: ver.versionId, deliver: false},
        {revision: ctx.revision},
      );
      if (disposed || signal.aborted) return;
      if (listData) {
        listData.finalVersionId = resp?.data?.finalVersionId || ver.versionId;
        if (resp?.data?.deliver && typeof resp.data.deliver === 'object') {
          listData.deliver = resp.data.deliver;
        }
      }
      actionError = '';
      if (hasDriveOp) {
        await loadDrive(ver.versionId, {silent: true});
      }
    } catch (error) {
      if (disposed || signal.aborted) return;
      actionError = mapSubmitError(error, ver, listData, {forDeliver: false});
    } finally {
      busy = false;
      if (!disposed && !signal.aborted) {
        render();
        syncPoll();
      }
    }
  }

  async function executeDeliver(ver) {
    try {
      // Writes do not carry page signal so leaving mid-request still completes.
      const resp = await deskRun(
        'film.submit',
        {projectId: ctx.projectId, versionId: ver.versionId, deliver: true},
        {revision: ctx.revision},
      );
      if (disposed || signal.aborted) return {aborted: true};
      if (listData) {
        listData.finalVersionId = resp?.data?.finalVersionId || ver.versionId;
        if (resp?.data?.deliver && typeof resp.data.deliver === 'object') {
          listData.deliver = resp.data.deliver;
        }
      }
      actionError = '';
      return {ok: true};
    } catch (error) {
      if (disposed || signal.aborted) return {aborted: true};
      if (error?.code === 'already_delivered' && !listData?.deliver?.versionId) {
        await loadList({silent: true});
      }
      if (disposed || signal.aborted) return {aborted: true};
      return {ok: false, message: mapSubmitError(error, ver, listData, {forDeliver: true})};
    }
  }

  async function submitDeliverFromBar(ver) {
    if (!ver || busy) return;
    busy = true;
    actionError = '';
    render();
    try {
      const result = await executeDeliver(ver);
      if (result.aborted) return;
      if (!result.ok) actionError = result.message;
    } finally {
      busy = false;
      if (!disposed && !signal.aborted) {
        render();
        syncPoll();
      }
    }
  }

  function openDeliverDialog(ver, trigger) {
    if (!ver || activeDialog) return;
    const label = versionLabel(ver);
    const clock = formatClock(ver.durationSeconds);
    const dialog = document.createElement('dialog');
    dialog.className = 'fb-dialog';
    dialog.setAttribute('aria-label', '确认交回这一版');
    dialog.innerHTML = `<h2 class="fb-dlg-head sec-title ty-section-title">交回这一版？</h2>
      <dl class="fb-dlg-list">
        <div class="fb-dlg-row"><dt class="ty-label">版本</dt><dd class="ty-body fb-dlg-num">${esc(label)}</dd></div>
        <div class="fb-dlg-row"><dt class="ty-label">时长</dt><dd class="ty-body fb-dlg-num">${esc(clock)}</dd></div>
        <div class="fb-dlg-row"><dt class="ty-label">发送</dt><dd class="ty-body">只发 480 的小样</dd></div>
        <div class="fb-dlg-row"><dt class="ty-label">原片</dt><dd class="ty-body">原片不出这台电脑</dd></div>
      </dl>
      <p class="fb-dlg-err ty-note" role="alert" data-fb-dlg-err hidden></p>
      <div class="fb-dlg-acts">
        <button type="button" class="btn fb-btn ty-body" data-fb-cancel>先不</button>
        <button type="button" class="btn fb-btn pri ty-row-title" data-fb-confirm>交回</button>
      </div>`;

    const errEl = dialog.querySelector('[data-fb-dlg-err]');
    const cancelBtn = dialog.querySelector('[data-fb-cancel]');
    const confirmBtn = dialog.querySelector('[data-fb-confirm]');
    let submitting = false;

    cancelBtn.onclick = () => {
      if (!submitting) dialog.close('cancel');
    };

    confirmBtn.onclick = async () => {
      if (submitting) return;
      submitting = true;
      cancelBtn.disabled = true;
      confirmBtn.disabled = true;
      confirmBtn.textContent = '正在交';
      errEl.hidden = true;
      errEl.textContent = '';
      try {
        const result = await executeDeliver(ver);
        if (result.aborted) return;
        if (result.ok) {
          dialog.close('delivered');
          render();
          syncPoll();
        } else {
          errEl.textContent = result.message;
          errEl.hidden = false;
        }
      } finally {
        submitting = false;
        if (dialog.isConnected) {
          cancelBtn.disabled = false;
          confirmBtn.disabled = false;
          confirmBtn.textContent = '交回';
        }
      }
    };

    dialog.addEventListener('close', () => {
      if (activeDialog === dialog) activeDialog = null;
      dialog.remove();
    }, {once: true});

    document.body.append(dialog);
    activeDialog = dialog;
    openDialog(dialog, trigger);
  }

  async function executeDriveSave(ver) {
    const seq = ++driveSeq;
    try {
      const resp = await deskRun(
        'film.drive.save',
        {projectId: ctx.projectId, versionId: ver.versionId},
        {revision: ctx.revision},
      );
      if (disposed || signal.aborted) return {aborted: true};
      if (seq === driveSeq && (!selectedId || ver.versionId === selectedId) && resp?.data && typeof resp.data === 'object') {
        driveData = resp.data;
      }
      actionError = '';
      return {ok: true};
    } catch (error) {
      if (disposed || signal.aborted) return {aborted: true};
      if (hasDriveOp && (!selectedId || ver.versionId === selectedId)) {
        await loadDrive(ver.versionId, {silent: true});
      }
      if (disposed || signal.aborted) return {aborted: true};
      return {
        ok: false,
        code: error?.code || '',
        message: error?.told || '没存到手机云盘，请再试一次',
      };
    }
  }

  async function retryDriveFromBar(ver) {
    if (!ver || busy) return;
    busy = true;
    actionError = '';
    render();
    try {
      const result = await executeDriveSave(ver);
      if (result.aborted) return;
      if (!result.ok && !(driveData && (driveData.state === 'failed' || driveData.configState === 'broken'))) {
        actionError = result.message;
      }
    } finally {
      busy = false;
      if (!disposed && !signal.aborted) {
        render();
        syncPoll();
      }
    }
  }

  async function stopDriveFromBar(ver) {
    if (!ver || busy) return;
    const seq = ++driveSeq;
    busy = true;
    actionError = '';
    render();
    try {
      const resp = await deskRun(
        'film.drive.stop',
        {projectId: ctx.projectId, versionId: ver.versionId},
        {revision: ctx.revision},
      );
      if (disposed || signal.aborted) return;
      if (seq === driveSeq && (!selectedId || ver.versionId === selectedId) && resp?.data && typeof resp.data === 'object') {
        driveData = resp.data;
      }
    } catch (error) {
      if (disposed || signal.aborted) return;
      actionError = error?.told || '没停下来，请再试一次';
    } finally {
      busy = false;
      if (!disposed && !signal.aborted) {
        render();
        syncPoll();
      }
    }
  }

  function openDriveDialog(ver, trigger) {
    if (!ver || activeDialog) return;
    const label = versionLabel(ver);
    const sizeText = formatBytes(ver.byteSize ?? driveData?.byteSize ?? 0);
    const dialog = document.createElement('dialog');
    dialog.className = 'fb-dialog';
    dialog.setAttribute('aria-label', '存到手机云盘？');
    dialog.innerHTML = `<h2 class="fb-dlg-head sec-title ty-section-title">存到手机云盘？</h2>
      <p class="fb-dlg-copy ty-body">${esc(label)}，${esc(sizeText)}，传到你自己的手机云盘。原片和工程不传</p>
      <p class="fb-dlg-err ty-note" role="alert" data-fb-dlg-err hidden></p>
      <div class="fb-dlg-acts">
        <button type="button" class="btn fb-btn ty-body" data-fb-cancel>先不</button>
        <button type="button" class="btn fb-btn pri ty-row-title" data-fb-confirm>存过去</button>
      </div>`;

    const errEl = dialog.querySelector('[data-fb-dlg-err]');
    const cancelBtn = dialog.querySelector('[data-fb-cancel]');
    const confirmBtn = dialog.querySelector('[data-fb-confirm]');
    let submitting = false;

    cancelBtn.onclick = () => {
      if (!submitting) dialog.close('cancel');
    };

    confirmBtn.onclick = async () => {
      if (submitting) return;
      submitting = true;
      cancelBtn.disabled = true;
      confirmBtn.disabled = true;
      confirmBtn.textContent = '正在存';
      errEl.hidden = true;
      errEl.textContent = '';
      try {
        const result = await executeDriveSave(ver);
        if (result.aborted) return;
        if (result.ok) {
          dialog.close('saved');
          render();
          syncPoll();
        } else if (driveData && (driveData.state === 'failed' || driveData.configState === 'broken')) {
          dialog.close('failed');
          render();
          syncPoll();
        } else {
          errEl.textContent = result.message;
          errEl.hidden = false;
        }
      } finally {
        submitting = false;
        if (dialog.isConnected) {
          cancelBtn.disabled = false;
          confirmBtn.disabled = false;
          confirmBtn.textContent = '存过去';
        }
      }
    };

    dialog.addEventListener('close', () => {
      if (activeDialog === dialog) activeDialog = null;
      dialog.remove();
    }, {once: true});

    document.body.append(dialog);
    activeDialog = dialog;
    openDialog(dialog, trigger);
  }

  function onBarClick(event) {
    const button = event.target?.closest?.('button');
    if (!button || !root.contains(button) || button.disabled) return;
    const ver = resolveSelectedVersion();
    if ('fbBack' in button.dataset) {
      ctx.go('edit');
    } else if ('fbFinalize' in button.dataset) {
      finalizeVersion(ver);
    } else if ('fbOpenDeliver' in button.dataset) {
      openDeliverDialog(ver, button);
    } else if ('fbRetryDeliver' in button.dataset) {
      submitDeliverFromBar(ver);
    } else if ('fbOpenDrive' in button.dataset) {
      openDriveDialog(ver, button);
    } else if ('fbRetryDrive' in button.dataset) {
      retryDriveFromBar(ver);
    } else if ('fbStopDrive' in button.dataset) {
      stopDriveFromBar(ver);
    } else if ('fbRetryRead' in button.dataset) {
      actionError = '';
      readError = '';
      loadList({silent: false});
    }
  }

  function onDeskSelectClick(event) {
    const selectBtn = event.target?.closest?.('[data-select]');
    if (!selectBtn) return;
    if (syncTimer) clearTimeout(syncTimer);
    // Use a macrotask so film.js's click listener on #desk-page updates ctx.draft.versionId first.
    syncTimer = setTimeout(() => {
      syncTimer = null;
      if (disposed || signal.aborted) return;
      const nextId = ctx.draft?.versionId;
      if (nextId && nextId !== selectedId) {
        selectedId = nextId;
        driveSeq += 1;
        actionError = '';
        render();
        if (hasDriveOp) {
          loadDrive(nextId, {silent: true});
        }
      }
    }, 0);
  }

  root.addEventListener('click', onBarClick);
  if (deskHost) {
    deskHost.addEventListener('click', onDeskSelectClick);
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    stopPoll();
    if (syncTimer) {
      clearTimeout(syncTimer);
      syncTimer = null;
    }
    root.removeEventListener('click', onBarClick);
    if (deskHost) {
      deskHost.removeEventListener('click', onDeskSelectClick);
    }
    if (activeDialog) {
      try { activeDialog.close('dispose'); } catch { /* ignore */ }
      activeDialog.remove();
      activeDialog = null;
    }
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(item => item !== css);
  }

  signal.addEventListener('abort', dispose, {once: true});
  if (ctx.onDispose) ctx.onDispose(dispose);

  const ready = loadList({silent: false});
  return {dispose, ready};
}

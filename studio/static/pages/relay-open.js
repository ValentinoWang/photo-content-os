/* Spoken-relay bottom bar slot (S04/S04b): open Concat for refine and receive exported/manual films. */
import {run as deskRun} from '/ui/desk.js';
import {bindWorkframe, workDock} from '/ui/workframe.js';

const BLOCKING_ACTION_STATES = new Set(['sound', 'words', 'building', 'asking']);

function formatClock(rawSeconds) {
  const sec = Math.max(0, Math.round(Number(rawSeconds) || 0));
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, '0')}`;
}

function filmsOf(data) {
  const raw = data?.films;
  if (!raw || typeof raw !== 'object') {
    return {count: 0, lastVersionId: null, seconds: null, lastState: null, lastNumber: null, lastFailReason: '', unreadable: false};
  }
  const unreadable = Boolean(raw.unreadable) || raw.count === null;
  const count = unreadable ? null : Math.max(0, Number(raw.count) || 0);
  const secs = Number(raw.seconds);
  return {
    count,
    lastVersionId: typeof raw.lastVersionId === 'string' && raw.lastVersionId ? raw.lastVersionId : null,
    seconds: Number.isFinite(secs) && secs > 0 ? secs : null,
    lastState: typeof raw.lastState === 'string' ? raw.lastState : null,
    lastNumber: Number.isFinite(Number(raw.lastNumber)) && Number(raw.lastNumber) >= 1 ? Number(raw.lastNumber) : null,
    lastFailReason: typeof raw.lastFailReason === 'string' ? raw.lastFailReason.trim() : '',
    unreadable,
  };
}

function mapOpenError(error) {
  const code = String(error?.code || '');
  const told = typeof error?.told === 'string' ? error.told.trim() : '';
  if (code === 'missing_media' && /换了地方/.test(told)) {
    return {
      kind: 'relink',
      title: told,
      note: '原片没有动，只改这条工程里记的位置',
    };
  }
  if (code === 'missing_media') {
    return {
      kind: 'error',
      title: told || '有 1 段原片找不到，插上那块盘再打开',
      note: '第一版还在，没有动',
    };
  }
  if (code === 'ambiguous_source') {
    return {
      kind: 'error',
      title: '找到两份一样的原片',
      note: '留一份，移走另一份，再打开',
    };
  }
  if (code === 'editor_unavailable') {
    return {
      kind: 'editor',
      title: told || '没找到 Concat，去设置里看看',
      note: '第一版还在，没有动',
    };
  }
  if (code === 'first_not_ready') {
    return {
      kind: 'error',
      title: '第一版还没剪好',
      note: '等第一版剪好再打开',
    };
  }
  if (code === 'identity_stale') {
    return {
      kind: 'stale',
      title: '策划台又交了一次，请重新打开这一页',
      note: '',
    };
  }
  if (code === 'speech_unreadable') {
    return {
      kind: 'error',
      title: told || '交来的稿子没读到，策划台那边不受影响',
      note: '第一版还在，没有动',
    };
  }
  return {
    kind: 'error',
    title: told || '没打开，再试一次',
    note: '原片没有动',
  };
}

function mapReceiveError(error) {
  const code = String(error?.code || '');
  const told = typeof error?.told === 'string' ? error.told.trim() : '';
  if (code === 'already_running') {
    return {
      kind: 'receive-error',
      title: '上一个文件还在收',
      note: '等上一个收完再选',
    };
  }
  if (code === 'folder_denied') {
    return {
      kind: 'receive-error',
      title: '成片文件不让读',
      note: told || '请检查文件夹权限',
    };
  }
  if (code === 'speech_unreadable') {
    return {
      kind: 'receive-error',
      title: told || '交来的稿子没读到，策划台那边不受影响',
      note: '',
    };
  }
  if (code === 'candidate_failed') {
    return {
      kind: 'receive-error',
      title: '这个文件没收下',
      note: told ? told.replace(/^这个文件没收下[：:]\s*/, '') : '检查没通过，换一个文件再试',
    };
  }
  if (code === 'file_missing') {
    return {
      kind: 'receive-error',
      title: '没找到这个文件',
      note: '确认文件还在原处后再选',
    };
  }
  if (code === 'identity_stale') {
    return {
      kind: 'stale',
      title: '策划台又交了一次，请重新打开这一页',
      note: '',
    };
  }
  return {
    kind: 'receive-error',
    title: '这个文件没收下',
    note: told || '再选一次试试，原片没有动',
  };
}

export async function mount(ctx) {
  const root = ctx.root;
  const relay = ctx.relay;
  if (!relay || typeof relay.data !== 'function') return () => {};

  let disposed = false;
  let busyKind = '';
  let notice = null;
  let noticeScope = null;
  let receiveKickTimer = null;
  let lastRenderSig = '';
  let unbindFrame = () => {};

  const scopeOf = data => (data ? `${data.runId || ''}|${data.state || ''}|${data.version ?? ''}` : '');

  const setNotice = (next, data) => {
    notice = next;
    noticeScope = next ? scopeOf(data) : null;
  };

  const clearNotice = () => {
    notice = null;
    noticeScope = null;
  };

  const act = (op, args = {}, options = {}) => {
    if (typeof relay.act === 'function') return relay.act(op, args, options);
    return deskRun(op, args, {revision: ctx.revision, ...options, signal: undefined});
  };

  const doOpen = async ({relink = false} = {}) => {
    const data = relay.data();
    if (disposed || busyKind || !data?.runId) return;
    busyKind = relink ? 'relinking' : 'opening';
    clearNotice();
    render();
    try {
      const args = {projectId: ctx.projectId, runId: data.runId};
      if (relink) args.relink = true;
      await act('speech.open', args, {timeout: 180000});
      clearNotice();
      await relay.reload?.();
    } catch (error) {
      if (error?.state !== 'cancelled') {
        setNotice(mapOpenError(error), relay.data() || data);
      }
    } finally {
      busyKind = '';
      render();
    }
  };

  const doReceive = async () => {
    const data = relay.data();
    if (disposed || busyKind || !data?.runId) return;
    busyKind = 'receiving';
    clearNotice();
    render();
    if (receiveKickTimer) clearTimeout(receiveKickTimer);
    receiveKickTimer = setTimeout(() => {
      receiveKickTimer = null;
      if (!disposed && busyKind === 'receiving') relay.reload?.();
    }, 150);
    try {
      const res = await act('speech.receive', {projectId: ctx.projectId, runId: data.runId}, {timeout: 600000});
      const payload = res?.data ?? res;
      if (!payload?.cancelled) {
        await relay.reload?.();
      }
    } catch (error) {
      if (error?.state !== 'cancelled') {
        setNotice(mapReceiveError(error), relay.data() || data);
        if (error?.code === 'already_running') {
          relay.reload?.();
        }
      }
    } finally {
      if (receiveKickTimer) {
        clearTimeout(receiveKickTimer);
        receiveKickTimer = null;
      }
      busyKind = '';
      render();
    }
  };

  const goFilm = () => {
    const data = relay.data();
    const films = filmsOf(data);
    const params = {projectId: ctx.projectId};
    if (films.lastVersionId) params.draft = {versionId: films.lastVersionId};
    ctx.go?.('film', params);
  };

  const dockSpec = data => {
    if (!data || data.state === 'empty') return null;

    const recv = data.receiving && typeof data.receiving === 'object' ? data.receiving : null;
    if (recv || busyKind === 'receiving') {
      const stage = recv?.stage || 'choosing';
      if (stage === 'reading') {
        const pct = Number.isFinite(Number(recv?.percent))
          ? Math.max(0, Math.min(100, Math.round(Number(recv.percent))))
          : 0;
        return {
          title: `正在收成片，${pct}%`,
          note: '可以先做别的，收好会写在这里',
          secondary: [],
          primary: null,
          designId: 'relay-bar',
        };
      }
      if (stage === 'checking') {
        return {
          title: '在检查成片',
          note: '',
          secondary: [],
          primary: null,
          designId: 'relay-bar',
        };
      }
      return {
        title: '在等你选文件',
        note: '选文件的窗口开在电脑上',
        secondary: [],
        primary: null,
        designId: 'relay-bar',
      };
    }

    const activeNotice = notice && scopeOf(data) === noticeScope && !BLOCKING_ACTION_STATES.has(data.state)
      ? notice
      : null;

    if (activeNotice?.kind === 'stale') {
      return {
        title: activeNotice.title,
        note: '',
        secondary: [],
        primary: {label: '重新打开这一页', action: 'reload'},
        designId: 'relay-bar',
      };
    }

    if (activeNotice?.kind === 'relink') {
      return {
        title: activeNotice.title,
        note: activeNotice.note,
        secondary: [{label: '先不打开', action: 'dismiss'}],
        primary: {label: busyKind === 'relinking' ? '正在重指…' : '重新指过去再打开', action: 'relink', disabled: Boolean(busyKind)},
        designId: 'relay-bar',
      };
    }

    if (activeNotice?.kind === 'receive-error') {
      const films = filmsOf(data);
      const isDesk = data.line === 'desk';
      const primary = !films.unreadable && films.count > 0
        ? {label: isDesk ? '看成片，交回' : '看成片', action: 'film'}
        : (data.state === 'refining'
          ? {label: '再打开', action: 'open', disabled: Boolean(busyKind)}
          : {label: '去精修', action: 'open', disabled: Boolean(busyKind)});
      return {
        title: activeNotice.title,
        note: activeNotice.note,
        secondary: [{label: '自己选成片文件', action: 'receive', disabled: Boolean(busyKind)}],
        primary,
        designId: 'relay-bar',
      };
    }

    if (activeNotice?.kind === 'editor') {
      return {
        title: activeNotice.title,
        note: activeNotice.note,
        secondary: [{label: '去设置', go: 'settings'}],
        primary: {label: '再试一次', action: 'open', disabled: Boolean(busyKind)},
        designId: 'relay-bar',
      };
    }

    if (activeNotice?.kind === 'error') {
      return {
        title: activeNotice.title,
        note: activeNotice.note,
        secondary: [{label: '自己选成片文件', action: 'receive', disabled: Boolean(busyKind)}],
        primary: {label: '再试一次', action: 'open', disabled: Boolean(busyKind)},
        designId: 'relay-bar',
      };
    }

    const state = data.state;
    const isDesk = data.line === 'desk';
    const films = filmsOf(data);
    const actState = relay.actions?.state?.() || {};
    const writeBusy = Boolean(actState.writeBusy);
    const startingCheck = Boolean(actState.startingCheck);

    if (state === 'ready' || state === 'refining') {
      if (films.unreadable) {
        return {
          title: '成片没读到',
          note: '文件还在作品里',
          secondary: [{label: '自己选成片文件', action: 'receive', disabled: Boolean(busyKind)}],
          primary: {label: '再读一次', action: 'reload'},
          designId: 'relay-bar',
        };
      }
      if (films.count > 0) {
        const isFailed = films.lastState === 'failed' || films.lastState === 'check_failed';
        const secBtns = state === 'ready'
          ? [
              {label: busyKind === 'opening' ? '正在打开…' : '去精修', action: 'open', disabled: Boolean(busyKind)},
              {label: '自己选成片文件', action: 'receive', disabled: Boolean(busyKind)},
            ]
          : [{label: '自己选成片文件', action: 'receive', disabled: Boolean(busyKind)}];
        if (isFailed) {
          const verNo = films.lastNumber || films.count;
          return {
            title: `第 ${verNo} 版没通过检查`,
            note: films.lastFailReason || '检查没通过',
            secondary: secBtns,
            primary: {label: '去看看', action: 'film'},
            designId: 'relay-bar',
          };
        }
        const durPart = films.seconds != null ? `，${formatClock(films.seconds)}` : '';
        return {
          title: `成片回来了${durPart}，一共 ${films.count} 版`,
          note: '',
          secondary: secBtns,
          primary: {label: isDesk ? '看成片，交回' : '看成片', action: 'film'},
          designId: 'relay-bar',
        };
      }
      if (state === 'ready') {
        return {
          title: isDesk ? '精修完点「交回」，才会传给策划台' : '精修完导出来，会自动收进成片',
          note: isDesk ? '只传 480p 预览，原片一直在你电脑上' : '原片一直在你电脑上',
          secondary: [{label: '自己选成片文件', action: 'receive', disabled: Boolean(busyKind)}],
          primary: {label: busyKind === 'opening' ? '正在打开…' : '去精修', action: 'open', disabled: Boolean(busyKind)},
          designId: 'relay-bar',
        };
      }
      return {
        title: '在 Concat 里精修，导出后会自己回来',
        note: '',
        secondary: [{label: '自己选成片文件', action: 'receive', disabled: Boolean(busyKind)}],
        primary: {label: busyKind === 'opening' ? '正在打开…' : '再打开', action: 'open', disabled: Boolean(busyKind)},
        designId: 'relay-bar',
      };
    }

    if (state === 'pick') {
      const summary = relay.actions?.pickSummary?.() || {count: 0, seconds: 0};
      return {
        title: `选了 ${summary.count} 段，共 ${formatClock(summary.seconds)}`,
        note: '',
        secondary: [],
        primary: {
          label: startingCheck ? '正在核对录像' : '开始剪',
          action: 'start',
          disabled: summary.count === 0 || writeBusy,
        },
        designId: 'relay-bar',
      };
    }

    if (state === 'idle') {
      return {
        title: '稿子和原片都到了，还没开始剪',
        note: '',
        secondary: [],
        primary: {label: startingCheck ? '正在核对录像' : '开始剪', action: 'start', disabled: writeBusy},
        designId: 'relay-bar',
      };
    }

    if (state === 'sound' || state === 'words' || state === 'building') {
      const titles = {sound: '正在取声音', words: '正在转成文字', building: '正在剪第一版'};
      return {
        title: titles[state],
        note: '',
        secondary: [],
        primary: {label: '停下', action: 'stop', disabled: writeBusy},
        designId: 'relay-bar',
      };
    }

    if (state === 'asking' && data.ask?.askId) {
      return {
        title: '转写要花钱，等你点头',
        note: '',
        secondary: [{label: '先不转', action: 'reject', disabled: writeBusy}],
        primary: {label: '同意，开始转', action: 'approve', disabled: writeBusy},
        designId: 'relay-bar',
      };
    }

    if (state === 'failed') {
      return {
        title: '没剪成',
        note: '',
        secondary: [],
        primary: {label: startingCheck ? '正在核对录像' : '再试一次', action: 'start', disabled: writeBusy},
        designId: 'relay-bar',
      };
    }

    if (state === 'stopped' || state === 'interrupted') {
      return {
        title: state === 'stopped' ? '停下了' : '上次做到一半断了',
        note: '',
        secondary: [],
        primary: {label: startingCheck ? '正在核对录像' : '接着做', action: 'start', disabled: writeBusy},
        designId: 'relay-bar',
      };
    }

    if (state === 'expired') {
      return {
        title: '策划台那边等过时了',
        note: '请在策划台再交一次。这里做好的都留着，不会重新花钱',
        secondary: [],
        primary: {label: '去策划台', action: 'desk'},
        designId: 'relay-bar',
      };
    }

    return null;
  };

  const render = () => {
    if (disposed) return;
    const data = relay.data();
    const spec = dockSpec(data);
    if (!spec) {
      if (lastRenderSig !== '') {
        lastRenderSig = '';
        unbindFrame();
        unbindFrame = () => {};
        root.replaceChildren();
      }
      return;
    }
    const sig = JSON.stringify(spec);
    if (sig === lastRenderSig) return;
    lastRenderSig = sig;
    unbindFrame();
    root.innerHTML = workDock(spec);
    unbindFrame = bindWorkframe(root, ctx, {projectId: ctx.projectId}, {
      open: () => doOpen({relink: false}),
      relink: () => doOpen({relink: true}),
      receive: () => doReceive(),
      film: () => goFilm(),
      reload: () => {
        clearNotice();
        render();
        relay.reload?.();
      },
      dismiss: () => {
        clearNotice();
        render();
      },
      start: (_ev, btn) => relay.actions?.start?.(btn),
      stop: () => relay.actions?.stop?.(),
      approve: () => relay.actions?.ask?.('approve'),
      reject: () => relay.actions?.ask?.('reject'),
      desk: () => relay.actions?.desk?.(),
    });
  };

  const unsubscribe = relay.on?.(data => {
    if (notice && scopeOf(data) !== noticeScope) {
      clearNotice();
    }
    render();
  }) || (() => {});

  render();

  return () => {
    disposed = true;
    if (receiveKickTimer) clearTimeout(receiveKickTimer);
    unsubscribe();
    unbindFrame();
  };
}

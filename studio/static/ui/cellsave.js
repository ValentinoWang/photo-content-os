/* Pure per-cell serialized save, draft persistence, and 409 conflict engine (no DOM access). */

export const RETRY_DELAYS_MS = [8000, 16000, 30000];
const MAX_CONFLICT_RETRIES = 3;

const PERMANENT_CODES = new Set([
  'upstream_owned',
  'shot_not_found',
  'block_locked',
  'shots_already_exist',
  'invalid_parameters',
  'version_invalid',
  'project_id_invalid',
  'row_not_found',
]);

function defaultErrorText(error) {
  const code = String(error?.code || '');
  if (code === 'upstream_owned') return '文字在策划台改，这里只能换素材或记补拍';
  if (code === 'shot_not_found' || code === 'row_not_found') return '这一镜已经不在了，你的字先留着';
  if (code === 'block_locked') return '这一镜已锁住，不能改文字';
  if (code === 'shots_already_exist') return '已经有分镜了，不能重排覆盖';
  if (code === 'invalid_parameters') return '这段文字太长或格式不对，改短再试';
  if (code === 'version_conflict') return '这一格刚在别处改过，重新读回来再存';
  return '没存上，你的字还在格子里';
}

function defaultIsPermanent(error) {
  const status = Number(error?.status ?? 0);
  const code = String(error?.code || '');
  if (code === 'version_conflict') return false;
  if (PERMANENT_CODES.has(code)) return true;
  if (status === 400 || status === 403 || status === 404 || status === 409 || status === 422 || status === 423) return true;
  return false;
}

function isConflictError(error) {
  return String(error?.code || '') === 'version_conflict';
}

function stableStringify(val) {
  if (val === null || typeof val !== 'object') return JSON.stringify(val);
  if (Array.isArray(val)) return '[' + val.map(stableStringify).join(',') + ']';
  const keys = Object.keys(val).sort();
  return '{' + keys.map(k => JSON.stringify(k) + ':' + stableStringify(val[k])).join(',') + '}';
}

function cloneValue(val) {
  if (val === null || val === undefined || typeof val !== 'object') return val;
  try {
    return structuredClone(val);
  } catch {
    return JSON.parse(JSON.stringify(val));
  }
}

export function sameCellValue(a, b) {
  if (Object.is(a, b)) return true;
  if (typeof a === 'string' && typeof b === 'string') return a.trim() === b.trim();
  if (a && b && typeof a === 'object' && typeof b === 'object') {
    return stableStringify(a) === stableStringify(b);
  }
  return false;
}

function formatTheirsText(val) {
  if (val === null || val === undefined) return '（空）';
  if (typeof val === 'string') return val.trim() ? val.trim() : '（空）';
  if (typeof val === 'boolean') return val ? '已标记' : '已取消';
  if (typeof val === 'number') return String(val);
  if (typeof val === 'object') {
    if (typeof val.label === 'string' && val.label.trim()) return val.label.trim();
    if (typeof val.title === 'string' && val.title.trim()) return val.title.trim();
    return '新素材';
  }
  return String(val);
}

async function lazyDeskRun(op, body, opts) {
  const mod = await import('/ui/desk.js');
  return mod.run(op, body, opts);
}

export function createCellSave(options = {}) {
  const {
    op,
    payload,
    version,
    serverValue,
    reread = null,
    onData = null,
    store = null,
    storeKey = 'cells',
    onChange = null,
    run = null,
    retryDelays = RETRY_DELAYS_MS,
    errorText = defaultErrorText,
    isPermanentError = defaultIsPermanent,
    setTimer = (fn, ms) => setTimeout(fn, ms),
    clearTimer = id => clearTimeout(id),
    events = typeof window !== 'undefined' && typeof window.addEventListener === 'function' ? window : null,
    maxConflictRetries = MAX_CONFLICT_RETRIES,
  } = options;

  const execRun = typeof run === 'function' ? run : lazyDeskRun;

  let disposed = false;
  let drainRunning = false;
  let resumed = false;

  // key -> {value, baseline, inflight, sentValue, queued, attempt, taken, permanent, lastErrorText, theirs}
  const pending = new Map();
  // key -> null | {kind: 'saving' | 'retrying' | 'failed' | 'taken', text, theirs}
  const cellStates = new Map();
  // key -> timerId
  const retryTimers = new Map();
  // Serialized write jobs
  const queue = [];
  const flushWaiters = [];

  function notify(key) {
    if (disposed || typeof onChange !== 'function') return;
    onChange(key);
  }

  function serializeEntry(entry) {
    return {
      value: cloneValue(entry.value),
      baseline: cloneValue(entry.baseline),
      ...(entry.taken ? {taken: true, theirs: cloneValue(entry.theirs)} : {}),
      ...(entry.permanent ? {permanent: true, lastErrorText: entry.lastErrorText || ''} : {}),
    };
  }

  function writeStoreKey(key, entry) {
    if (disposed || !store || typeof store !== 'object' || !storeKey || !entry) return;
    const existing = store[storeKey] && typeof store[storeKey] === 'object' ? store[storeKey] : {};
    existing[key] = serializeEntry(entry);
    store[storeKey] = existing;
  }

  function removeStoreKey(key, matchValue = undefined, checkMatch = false) {
    if (!store || typeof store !== 'object' || !storeKey) return;
    const existing = store[storeKey];
    if (!existing || typeof existing !== 'object' || !(key in existing)) return;
    if (checkMatch && !sameCellValue(existing[key]?.value, matchValue)) {
      return;
    }
    delete existing[key];
    if (Object.keys(existing).length === 0) {
      delete store[storeKey];
    }
  }

  function clearRetry(key) {
    const id = retryTimers.get(key);
    if (id !== undefined) {
      clearTimer(id);
      retryTimers.delete(key);
    }
  }

  function setState(key, nextState) {
    if (!nextState) cellStates.delete(key);
    else cellStates.set(key, nextState);
    notify(key);
  }

  function removeCell(key, {savedValue = undefined, checkMatch = false} = {}) {
    clearRetry(key);
    pending.delete(key);
    cellStates.delete(key);
    removeStoreKey(key, savedValue, checkMatch);
    notify(key);
  }

  function enterTaken(key, cur, freshServer) {
    clearRetry(key);
    cur.inflight = false;
    cur.queued = false;
    cur.taken = true;
    cur.theirs = cloneValue(freshServer);
    writeStoreKey(key, cur);
    setState(key, {
      kind: 'taken',
      text: `这一格刚在别处改过：『${formatTheirsText(freshServer)}』`,
      theirs: cloneValue(freshServer),
    });
  }

  function resolveFlushWaiters() {
    if (drainRunning || queue.length > 0) return;
    while (flushWaiters.length > 0) {
      const done = flushWaiters.shift();
      done(pending.size === 0);
    }
  }

  function enqueue(key, {attempt = 0, conflictAttempt = 0, keepalive = false, front = false} = {}) {
    const entry = pending.get(key);
    if (!entry || entry.taken) return;
    if (entry.queued) {
      // Update keepalive flag on existing queued job if requested.
      if (keepalive) {
        const existing = queue.find(j => j.key === key);
        if (existing) existing.keepalive = true;
      }
      return;
    }
    clearRetry(key);
    entry.queued = true;
    entry.permanent = false;
    entry.attempt = attempt;
    const job = {key, attempt, conflictAttempt, keepalive};
    if (front) queue.unshift(job);
    else queue.push(job);
    void drain();
  }

  function scheduleRetry(key, attempt, errMsg, {exactText = false} = {}) {
    if (disposed) return;
    const entry = pending.get(key);
    if (entry) {
      entry.permanent = false;
      entry.lastErrorText = errMsg;
      writeStoreKey(key, entry);
    }
    clearRetry(key);
    const text = exactText ? errMsg : `${errMsg}，正在重试`;
    setState(key, {kind: 'retrying', text, theirs: null});
    const fallbackDelay = retryDelays.length > 0 ? retryDelays[retryDelays.length - 1] : 30000;
    const delay = attempt < retryDelays.length ? retryDelays[attempt] : fallbackDelay;
    const timerId = setTimer(() => {
      retryTimers.delete(key);
      if (disposed) return;
      const cur = pending.get(key);
      if (!cur || cur.taken || cur.inflight || cur.queued) return;
      enqueue(key, {attempt: attempt + 1});
    }, delay);
    retryTimers.set(key, timerId);
  }

  async function handleConflict(key, job, entry, error) {
    if (typeof reread !== 'function') {
      scheduleRetry(key, job.attempt, errorText(error));
      return;
    }
    try {
      await reread();
    } catch {
      scheduleRetry(key, job.attempt, errorText(error));
      return;
    }
    const cur = pending.get(key);
    if (!cur) return;
    const freshServer = serverValue(key);
    if (sameCellValue(cur.value, freshServer)) {
      removeCell(key);
      return;
    }
    if (sameCellValue(freshServer, entry.baseline)) {
      cur.inflight = false;
      cur.queued = false;
      if (job.conflictAttempt < maxConflictRetries) {
        // Only another shot/cell changed: retry immediately with the new version, invisible to user.
        enqueue(key, {
          attempt: job.attempt,
          conflictAttempt: job.conflictAttempt + 1,
          keepalive: job.keepalive,
          front: true,
        });
        return;
      }
      // Exhausted immediate retries, but this exact cell never changed on server -> retry later.
      scheduleRetry(key, job.attempt, '别处正在连着保存，过一会儿再试', {exactText: true});
      return;
    }
    // This exact cell changed elsewhere: stop retrying and ask the user which sentence to keep.
    enterTaken(key, cur, freshServer);
  }

  async function drain() {
    if (drainRunning) return;
    drainRunning = true;
    try {
      while (queue.length > 0) {
        const job = queue.shift();
        const key = job.key;
        const entry = pending.get(key);
        if (!entry || entry.taken) {
          if (entry) entry.queued = false;
          continue;
        }
        entry.queued = false;
        const srvAtSend = serverValue(key);
        if (!disposed) {
          if (srvAtSend !== undefined && sameCellValue(entry.value, srvAtSend)) {
            removeCell(key);
            continue;
          }
          if (
            entry.baseline !== undefined &&
            srvAtSend !== undefined &&
            !sameCellValue(srvAtSend, entry.baseline)
          ) {
            enterTaken(key, entry, srvAtSend);
            continue;
          }
        }
        const sentValue = cloneValue(entry.value);
        entry.inflight = true;
        entry.sentValue = sentValue;
        setState(key, {kind: 'saving', text: '正在存', theirs: null});

        const baseVer = version();
        const body = {...payload(key, sentValue), baseVersion: baseVer};
        const reqOpts = job.keepalive ? {keepalive: true} : {};

        try {
          const res = await execRun(op, body, reqOpts);
          const data = res?.data ?? res;
          const cur = pending.get(key);
          if (cur) {
            cur.inflight = false;
            cur.sentValue = undefined;
          }
          const hasNewer = cur && !sameCellValue(cur.value, sentValue);
          if (cur && !hasNewer) {
            clearRetry(key);
            pending.delete(key);
            cellStates.delete(key);
            removeStoreKey(key, sentValue, true);
          }
          let dataApplied = false;
          if (!disposed && typeof onData === 'function' && data !== undefined) {
            dataApplied = onData(data) === true;
          }
          if (!cur) continue;
          if (!hasNewer) {
            notify(key);
            continue;
          }
          // User typed more while this request was in flight: advance baseline to server's returned value.
          const srvAfter = !disposed ? serverValue(key) : undefined;
          const nextBaseline = (!disposed && srvAfter !== undefined && (dataApplied || !Object.is(srvAfter, srvAtSend)))
            ? srvAfter
            : sentValue;
          cur.baseline = cloneValue(nextBaseline);
          cur.attempt = 0;
          writeStoreKey(key, cur);
          if (!disposed && srvAfter !== undefined && sameCellValue(cur.value, srvAfter)) {
            removeCell(key);
          } else {
            enqueue(key, {attempt: 0, keepalive: job.keepalive, front: true});
          }
        } catch (error) {
          const cur = pending.get(key);
          if (cur) {
            cur.inflight = false;
            cur.sentValue = undefined;
          }
          if (!cur) continue;

          if (isConflictError(error)) {
            await handleConflict(key, job, cur, error);
            continue;
          }

          const msg = errorText(error);
          if (isPermanentError(error)) {
            clearRetry(key);
            cur.permanent = true;
            cur.lastErrorText = msg;
            writeStoreKey(key, cur);
            setState(key, {kind: 'failed', text: msg, theirs: null});
          } else {
            scheduleRetry(key, job.attempt, msg);
          }
        }
      }
    } finally {
      drainRunning = false;
      resolveFlushWaiters();
    }
  }

  function restoreFromStore() {
    if (!store || typeof store !== 'object' || !storeKey) return;
    const saved = store[storeKey];
    if (!saved || typeof saved !== 'object') return;
    for (const [key, raw] of Object.entries(saved)) {
      if (!raw || typeof raw !== 'object' || !('value' in raw)) continue;
      const entry = {
        value: cloneValue(raw.value),
        baseline: cloneValue(raw.baseline),
        inflight: false,
        sentValue: undefined,
        queued: false,
        attempt: 0,
        taken: Boolean(raw.taken),
        permanent: Boolean(raw.permanent),
        lastErrorText: raw.lastErrorText || '',
        theirs: raw.taken ? cloneValue(raw.theirs) : undefined,
      };
      pending.set(key, entry);
      if (entry.taken) {
        cellStates.set(key, {
          kind: 'taken',
          text: `这一格刚在别处改过：『${formatTheirsText(entry.theirs)}』`,
          theirs: cloneValue(entry.theirs),
        });
      } else if (entry.permanent) {
        cellStates.set(key, {
          kind: 'failed',
          text: entry.lastErrorText || defaultErrorText(null),
          theirs: null,
        });
      }
    }
  }

  function resume() {
    if (disposed || resumed) return;
    resumed = true;
    for (const [key, entry] of [...pending.entries()]) {
      if (entry.inflight || entry.queued || entry.taken || entry.permanent) continue;
      const srv = serverValue(key);
      if (srv !== undefined && sameCellValue(entry.value, srv)) {
        removeCell(key);
        continue;
      }
      if (entry.baseline === undefined && srv !== undefined) {
        entry.baseline = cloneValue(srv);
      }
      enqueue(key, {attempt: 0});
    }
  }

  function set(key, nextValue) {
    const val = cloneValue(nextValue);
    const cur = pending.get(key);
    const srv = serverValue(key);

    if (cur?.inflight) {
      // Never discard a change made while an older value is still in flight.
      cur.value = val;
      cur.taken = false;
      cur.permanent = false;
      writeStoreKey(key, cur);
      return;
    }

    if (sameCellValue(val, srv)) {
      if (cur || cellStates.has(key) || retryTimers.has(key)) {
        removeCell(key);
      }
      return;
    }

    let entry = cur;
    if (entry) {
      const wasTaken = entry.taken;
      entry.value = val;
      entry.taken = false;
      entry.permanent = false;
      entry.theirs = undefined;
      if (wasTaken || entry.baseline === undefined) entry.baseline = cloneValue(srv);
      entry.attempt = 0;
    } else {
      entry = {
        value: val,
        baseline: cloneValue(srv),
        inflight: false,
        sentValue: undefined,
        queued: false,
        attempt: 0,
        taken: false,
        permanent: false,
        lastErrorText: '',
        theirs: undefined,
      };
      pending.set(key, entry);
    }
    writeStoreKey(key, entry);
    enqueue(key, {attempt: 0});
  }

  function value(key) {
    const entry = pending.get(key);
    return entry ? cloneValue(entry.value) : undefined;
  }

  function state(key) {
    const st = cellStates.get(key);
    return st ? {...st} : null;
  }

  function keep(key, choice) {
    const entry = pending.get(key);
    if (!entry) return;
    if (choice === 'theirs') {
      removeCell(key);
      return;
    }
    if (choice === 'mine') {
      clearRetry(key);
      entry.taken = false;
      entry.permanent = false;
      entry.theirs = undefined;
      entry.baseline = cloneValue(serverValue(key));
      entry.attempt = 0;
      writeStoreKey(key, entry);
      setState(key, {kind: 'saving', text: '正在存', theirs: null});
      enqueue(key, {attempt: 0, front: true});
    }
  }

  function flush({keepalive = false} = {}) {
    if (keepalive) {
      for (const job of queue) job.keepalive = true;
    }
    for (const [key, entry] of pending.entries()) {
      if (entry.taken || entry.permanent || entry.inflight) continue;
      if (entry.queued) continue;
      enqueue(key, {attempt: 0, keepalive});
    }
    if (!drainRunning && queue.length === 0) {
      return Promise.resolve(pending.size === 0);
    }
    return new Promise(resolve => {
      flushWaiters.push(resolve);
    });
  }

  function retryNow() {
    if (disposed) return;
    for (const [key, entry] of pending.entries()) {
      if (entry.taken || entry.permanent || entry.inflight || entry.queued) continue;
      clearRetry(key);
      enqueue(key, {attempt: 0});
    }
  }

  const onOnline = () => retryNow();
  if (events && typeof events.addEventListener === 'function') {
    events.addEventListener('online', onOnline);
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    if (events && typeof events.removeEventListener === 'function') {
      events.removeEventListener('online', onOnline);
    }
    for (const timerId of retryTimers.values()) {
      clearTimer(timerId);
    }
    retryTimers.clear();
    // Do NOT abort or clear `queue`: queued saves keep draining without calling onChange/onData.
  }

  restoreFromStore();
  // Auto-resume when caller already has a loaded version at construction time.
  if (pending.size > 0 && Number(version?.() ?? 0) > 0) {
    queueMicrotask(() => {
      if (!disposed && !resumed) resume();
    });
  }

  return {
    set,
    value,
    state,
    keep,
    flush,
    dispose,
    resume,
  };
}

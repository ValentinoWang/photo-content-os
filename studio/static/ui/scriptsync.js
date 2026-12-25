/* Pure script segment synchronization, merge, and serialized save engine (no DOM access). */

export const IDLE_SAVE_MS = 8000;
export const RETRY_DELAYS_MS = [8000, 16000, 30000];

export const ERROR_COPY = {
  block_missing: '这一段已经不在了，你的字先留着',
  block_clashed: '这一段两边都改过，先挑一句',
  block_locked: '先点小锁解开',
  empty_script: '至少留一段',
  too_many_segments: '段数太多，分成两条稿子写',
  desk_away: '还没拿到策划台那份稿子，连上再改',
};

const DEFAULT_SAVE_ERROR = '没存上，你的字还在原地';
const CJK_END_PUNCT = '。！？；，：!?;,:';

export function errorMessageFor(error) {
  const code = typeof error === 'string' ? error : error?.code;
  if (code && Object.prototype.hasOwnProperty.call(ERROR_COPY, code)) {
    return ERROR_COPY[code];
  }
  return DEFAULT_SAVE_ERROR;
}

export function isRetryableError(error) {
  const status = Number(error?.status ?? 0);
  const code = error?.code || '';
  if (
    code === 'block_missing'
    || code === 'block_clashed'
    || code === 'block_locked'
    || code === 'empty_script'
    || code === 'too_many_segments'
  ) {
    return false;
  }
  if (status === 400 || status === 403 || status === 422) return false;
  return true;
}

export function defaultTempId() {
  const raw = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID().replace(/-/g, '').slice(0, 10)
    : `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
  return `new_${raw}`;
}

export function combineBoth(firstText, secondText) {
  const first = firstText == null ? '' : String(firstText).trim();
  const second = secondText == null ? '' : String(secondText).trim();
  if (first && second) {
    return CJK_END_PUNCT.includes(first[first.length - 1])
      ? `${first}${second}`
      : `${first} ${second}`;
  }
  return first || second;
}

export function resolveAlias(id, renamed) {
  if (!id || !renamed || typeof renamed !== 'object') return id;
  let cur = String(id);
  const seen = new Set([cur]);
  while (Object.prototype.hasOwnProperty.call(renamed, cur)) {
    const next = String(renamed[cur] ?? '');
    if (!next || seen.has(next)) break;
    seen.add(next);
    cur = next;
  }
  return cur;
}

function cloneProposal(p) {
  if (!p) return null;
  if (typeof structuredClone === 'function') return structuredClone(p);
  return JSON.parse(JSON.stringify(p));
}

function proposalsEqual(a, b) {
  if (!a && !b) return true;
  if (!a || !b) return false;
  return JSON.stringify(a) === JSON.stringify(b);
}

function normalizeServerSeg(seg, idx) {
  return {
    id: String(seg?.id ?? ''),
    no: Number(seg?.no ?? idx + 1),
    text: String(seg?.text ?? ''),
    locked: Boolean(seg?.locked),
    proposal: cloneProposal(seg?.proposal),
  };
}

function normalizeClash(raw, segIndexById) {
  if (!raw || typeof raw !== 'object') return null;
  const id = String(raw.id ?? '');
  const rawDesk = raw.deskText !== undefined ? raw.deskText : raw.now;
  const rawHere = raw.hereText !== undefined ? raw.hereText : raw.mine;
  const fallbackNo = segIndexById?.has(id) ? segIndexById.get(id) + 1 : '';
  return {
    id,
    no: raw.no ?? fallbackNo,
    deskText: rawDesk === undefined ? null : (rawDesk === null ? null : String(rawDesk)),
    hereText: rawHere === undefined ? null : (rawHere === null ? null : String(rawHere)),
    deskAt: raw.deskAt ? String(raw.deskAt) : '',
    hereAt: raw.hereAt ? String(raw.hereAt) : '',
    reason: raw.reason ?? null,
    deskRuns: Array.isArray(raw.deskRuns) ? raw.deskRuns : undefined,
    hereRuns: Array.isArray(raw.hereRuns) ? raw.hereRuns : undefined,
  };
}

const MAX_PRIOR_SAVE_WAIT_MS = 10000;
const lastPendingSaveByProject = new Map();

function trackProjectSave(projectId, promise) {
  if (!projectId || !promise) return null;
  const prev = lastPendingSaveByProject.get(projectId);
  const entry = { done: false, promise: null };
  const finish = () => {
    entry.done = true;
    if (lastPendingSaveByProject.get(projectId) === entry) {
      lastPendingSaveByProject.delete(projectId);
    }
  };
  const base = prev && !prev.done ? prev.promise : Promise.resolve();
  entry.promise = base.then(() => promise.catch(() => {})).then(finish, finish);
  lastPendingSaveByProject.set(projectId, entry);
  return finish;
}

function recordAttempted(state, id, text) {
  if (!id) return;
  if (!(state.attempted instanceof Map)) state.attempted = new Map();
  let bucket = state.attempted.get(id);
  if (!(bucket instanceof Set)) {
    bucket = new Set(Array.isArray(bucket) ? bucket : []);
    state.attempted.set(id, bucket);
  }
  bucket.add(String(text ?? ''));
}

function removeAttemptedTexts(state, id, texts) {
  const bucket = state.attempted?.get(id);
  if (!(bucket instanceof Set)) return;
  for (const t of texts) bucket.delete(String(t ?? ''));
  if (bucket.size === 0) state.attempted.delete(id);
}

function matchAttempted(state, id, serverText) {
  const bucket = state.attempted?.get(id);
  if (!(bucket instanceof Set) || bucket.size === 0) return null;
  const needle = String(serverText ?? '').trim();
  for (const item of bucket) {
    if (String(item ?? '').trim() === needle) return item;
  }
  return null;
}

function lastAttemptedValue(state, id) {
  const bucket = state.attempted?.get(id);
  if (!(bucket instanceof Set) || bucket.size === 0) return null;
  let last = null;
  for (const item of bucket) last = item;
  return last;
}

function renameAttempted(state, oldId, newId) {
  if (!state.attempted?.has(oldId)) return;
  const from = state.attempted.get(oldId);
  state.attempted.delete(oldId);
  if (!(from instanceof Set) || from.size === 0) return;
  for (const item of from) recordAttempted(state, newId, item);
}

function serializeAttempted(state) {
  const out = [];
  if (!(state.attempted instanceof Map)) return out;
  for (const [id, bucket] of state.attempted.entries()) {
    if (bucket instanceof Set && bucket.size > 0) {
      out.push([id, [...bucket]]);
    }
  }
  return out;
}

function restoreAttempted(raw) {
  const out = new Map();
  if (!Array.isArray(raw)) return out;
  for (const entry of raw) {
    if (!Array.isArray(entry) || entry.length < 2) continue;
    const id = String(entry[0]);
    const list = Array.isArray(entry[1]) ? entry[1] : [entry[1]];
    const bucket = new Set(list.map(item => String(item ?? '')));
    if (bucket.size > 0) out.set(id, bucket);
  }
  return out;
}

export function applyRenamedToState(state, renamed) {
  const mapping = {};
  if (!renamed || typeof renamed !== 'object') return mapping;
  const keys = Object.keys(renamed);
  if (!keys.length) return mapping;

  const seenIds = new Set();
  const nextSegments = [];
  for (const seg of state.segments) {
    const resolved = resolveAlias(seg.id, renamed);
    if (resolved !== seg.id) {
      mapping[seg.id] = resolved;
      if (state.deferredText?.has(seg.id)) {
        state.deferredText.set(resolved, state.deferredText.get(seg.id));
        state.deferredText.delete(seg.id);
      }
      renameAttempted(state, seg.id, resolved);
      seg.id = resolved;
    }
    if (!seenIds.has(seg.id)) {
      seenIds.add(seg.id);
      nextSegments.push(seg);
    }
  }
  state.segments = nextSegments;

  const nextDropped = new Map();
  for (const [id, was] of state.dropped.entries()) {
    const resolved = resolveAlias(id, renamed);
    if (resolved !== id) mapping[id] = resolved;
    if (!nextDropped.has(resolved)) nextDropped.set(resolved, was);
  }
  state.dropped = nextDropped;

  if (state.attempted?.size) {
    const nextAttempted = new Map();
    for (const [id, bucket] of state.attempted.entries()) {
      const resolved = resolveAlias(id, renamed);
      if (!nextAttempted.has(resolved)) nextAttempted.set(resolved, new Set());
      const target = nextAttempted.get(resolved);
      if (bucket instanceof Set) {
        for (const item of bucket) target.add(item);
      }
    }
    state.attempted = nextAttempted;
  }

  if (state.serverIds instanceof Set) {
    const nextServerIds = new Set();
    for (const id of state.serverIds) {
      nextServerIds.add(resolveAlias(id, renamed));
    }
    state.serverIds = nextServerIds;
  }

  if (Array.isArray(state.clashes) && state.clashes.length) {
    const byId = new Map();
    for (const c of state.clashes) {
      const resolved = resolveAlias(c.id, renamed);
      if (resolved !== c.id) {
        mapping[c.id] = resolved;
        c.id = resolved;
      }
      byId.set(c.id, c);
    }
    state.clashes = [...byId.values()];
  }

  return mapping;
}

export function mergeSegments(state, serverSegsInput, {
  renamed = null,
  activeId = null,
  makeTempId = defaultTempId,
} = {}) {
  const renamedApplied = applyRenamedToState(state, renamed);
  const serverSegs = (Array.isArray(serverSegsInput) ? serverSegsInput : []).map(normalizeServerSeg);
  const serverById = new Map(serverSegs.map(s => [s.id, s]));
  if (state.linkState === 'local_only' && Array.isArray(state.clashes) && state.clashes.length) {
    const segById = new Map(state.segments.map(s => [s.id, s]));
    const refreshedClashes = [];
    for (const c of state.clashes) {
      if (c.source !== 'local') {
        refreshedClashes.push(c);
        continue;
      }
      const onSrv = serverById.get(c.id) || null;
      const localSeg = segById.get(c.id) || null;
      const nextDeskText = onSrv ? onSrv.text : null;
      const nextHereText = localSeg
        ? (localSeg.text.trim() === '' ? null : localSeg.text)
        : (state.dropped.has(c.id) ? null : c.hereText);
      const converged = nextDeskText === null
        ? nextHereText === null
        : (nextHereText !== null && nextDeskText.trim() === nextHereText.trim());
      if (converged) {
        if (localSeg) localSeg.was = nextDeskText;
        state.dropped.delete(c.id);
        state.attempted?.delete(c.id);
        continue;
      }
      c.deskText = nextDeskText;
      c.hereText = nextHereText;
      c.reason = nextDeskText === null || nextHereText === null ? 'deleted' : 'changed';
      refreshedClashes.push(c);
    }
    state.clashes = refreshedClashes;
  }
  const clashedIds = new Set((state.clashes || []).map(c => c.id).filter(Boolean));
  const oldIdsOrder = state.segments.map(s => s.id);
  const updated = new Set();
  const added = [];
  const removed = [];
  const rekeyed = [];
  const unlockedDirtyIds = [];

  for (const oldId of Object.keys(renamedApplied)) {
    updated.add(renamedApplied[oldId]);
  }

  const localById = new Map();
  const prevServerIds = [];
  for (const seg of state.segments) {
    localById.set(seg.id, seg);
    if (serverById.has(seg.id)) prevServerIds.push(seg.id);
  }

  // Compute anchors for local-only segments before mutating order.
  // Anchor maps serverId (or '' for head) -> array of local segment objects staying after it.
  const anchored = new Map();
  const pushAnchor = (anchorKey, seg) => {
    if (!anchored.has(anchorKey)) anchored.set(anchorKey, []);
    anchored.get(anchorKey).push(seg);
  };

  let curAnchor = '';
  for (const local of state.segments) {
    const onServer = serverById.get(local.id);
    if (onServer) {
      curAnchor = local.id;
      // Step 2: present on both sides
      const touched = local.text !== local.was;
      if (local.locked !== onServer.locked) {
        const wasLocked = local.locked;
        local.locked = onServer.locked;
        updated.add(local.id);
        if (wasLocked && !onServer.locked && (local.was === null ? local.text.trim() !== '' : local.text !== local.was)) {
          unlockedDirtyIds.push(local.id);
        }
      }
      if (!proposalsEqual(local.proposal, onServer.proposal)) {
        local.proposal = cloneProposal(onServer.proposal);
        updated.add(local.id);
      }
      if (!touched) {
        if (local.id === activeId && local.text !== onServer.text) {
          // Defer text replacement until user leaves this segment.
          state.deferredText?.set(local.id, onServer.text);
        } else if (local.text !== onServer.text) {
          local.text = onServer.text;
          local.was = onServer.text;
          state.deferredText?.delete(local.id);
          updated.add(local.id);
        } else {
          local.was = onServer.text;
          state.deferredText?.delete(local.id);
        }
        state.attempted?.delete(local.id);
      } else {
        // Touched locally: if server text is in our unacknowledged attempted set,
        // or already matches our local text on the same id, advance was instead of clashing.
        const matched = matchAttempted(state, local.id, onServer.text);
        if (matched !== null || local.text.trim() === onServer.text.trim()) {
          local.was = onServer.text;
          if (local.text.trim() === onServer.text.trim()) {
            if (local.id !== activeId && local.text !== onServer.text) {
              local.text = onServer.text;
              updated.add(local.id);
            }
            state.attempted?.delete(local.id);
          }
        } else if (local.was === null) {
          const fallback = lastAttemptedValue(state, local.id);
          if (fallback !== null) {
            local.was = fallback;
            if (local.text === fallback && local.id !== activeId && local.text !== onServer.text) {
              local.text = onServer.text;
              local.was = onServer.text;
              updated.add(local.id);
            }
            state.attempted?.delete(local.id);
          }
        }
        state.deferredText?.delete(local.id);
      }
      continue;
    }

    // Step 4: present locally, missing on server
    if (local.was === null) {
      // Not delivered yet — keep anchored to previous segment.
      pushAnchor(curAnchor, local);
    } else if (clashedIds.has(local.id)) {
      // Unresolved deletion clash — keep id & was until user picks.
      pushAnchor(curAnchor, local);
    } else if (local.text === local.was) {
      // Untouched and removed on server — follow deletion.
      state.deferredText?.delete(local.id);
      removed.push(local.id);
    } else {
      // Touched and removed on server — keep text with a fresh new_ id to re-send.
      const oldId = local.id;
      const newId = makeTempId();
      local.id = newId;
      local.was = null;
      local.proposal = null;
      state.deferredText?.delete(oldId);
      rekeyed.push({ oldId, newId });
      updated.add(newId);
      pushAnchor(curAnchor, local);
    }
  }

  // Step 3: prune dropped ids that server no longer has, and refresh dropped `was`
  // when a previously dropped edit response actually landed on server.
  for (const droppedId of [...state.dropped.keys()]) {
    if (!serverById.has(droppedId)) {
      state.dropped.delete(droppedId);
      state.attempted?.delete(droppedId);
    } else {
      const onSrv = serverById.get(droppedId);
      if (onSrv && matchAttempted(state, droppedId, onSrv.text) !== null) {
        state.dropped.set(droppedId, onSrv.text);
        state.attempted?.delete(droppedId);
      }
    }
  }

  // Step 5: rebuild list following server order, with local new segments staying after their anchor
  const merged = [];
  const appendAnchored = (anchorKey) => {
    const list = anchored.get(anchorKey);
    if (!list) return;
    for (const item of list) merged.push(item);
  };

  appendAnchored('');
  for (const srv of serverSegs) {
    if (state.dropped.has(srv.id)) {
      appendAnchored(srv.id);
      continue;
    }
    if (localById.has(srv.id)) {
      merged.push(localById.get(srv.id));
    } else {
      const created = {
        id: srv.id,
        no: merged.length + 1,
        text: srv.text,
        was: srv.text,
        locked: srv.locked,
        proposal: cloneProposal(srv.proposal),
      };
      merged.push(created);
      added.push(srv.id);
    }
    appendAnchored(srv.id);
  }

  // If every surviving server segment was locally dropped and nothing else remains
  // (e.g. Planning Desk deleted the other segments concurrently), keep the server's
  // surviving segments instead of leaving the page empty and stuck on 422 empty_script.
  const hasSurvivingContent = merged.some(s => s.was !== null || s.text.trim() !== '');
  if (!hasSurvivingContent && serverSegs.length > 0 && state.dropped.size > 0) {
    const trailingLocal = [...merged];
    const restored = [];
    for (const srv of serverSegs) {
      if (state.dropped.has(srv.id)) {
        state.dropped.delete(srv.id);
        state.attempted?.delete(srv.id);
      }
      const existing = localById.get(srv.id);
      if (existing) {
        existing.text = srv.text;
        existing.was = srv.text;
        existing.locked = srv.locked;
        existing.proposal = cloneProposal(srv.proposal);
        restored.push(existing);
        updated.add(srv.id);
      } else {
        restored.push({
          id: srv.id,
          no: restored.length + 1,
          text: srv.text,
          was: srv.text,
          locked: srv.locked,
          proposal: cloneProposal(srv.proposal),
        });
        added.push(srv.id);
      }
    }
    merged.length = 0;
    merged.push(...restored, ...trailingLocal);
  }

  merged.forEach((seg, idx) => { seg.no = idx + 1; });
  state.segments = merged;

  const newIdsOrder = merged.map(s => s.id);
  let orderChanged = false;
  if (prevServerIds.length > 1) {
    const keptPrev = prevServerIds.filter(id => serverById.has(id) && !state.dropped.has(id));
    const keptNew = newIdsOrder.filter(id => localById.has(id) && serverById.has(id));
    if (keptPrev.length === keptNew.length) {
      for (let i = 0; i < keptPrev.length; i += 1) {
        if (keptPrev[i] !== keptNew[i]) {
          orderChanged = true;
          break;
        }
      }
    }
  }
  if (!orderChanged && oldIdsOrder.length === newIdsOrder.length && added.length === 0 && removed.length === 0) {
    for (let i = 0; i < oldIdsOrder.length; i += 1) {
      const mappedOld = renamedApplied[oldIdsOrder[i]]
        ?? rekeyed.find(r => r.oldId === oldIdsOrder[i])?.newId
        ?? oldIdsOrder[i];
      if (mappedOld !== newIdsOrder[i]) {
        orderChanged = true;
        break;
      }
    }
  }

  return {
    updated: [...updated],
    added,
    removed,
    rekeyed,
    renamed: renamedApplied,
    orderChanged,
    unlockedDirtyIds,
    segments: merged,
  };
}

export function createScriptSync(options = {}) {
  const {
    run,
    projectId = '',
    setTimer = (fn, ms) => setTimeout(fn, ms),
    clearTimer = (id) => clearTimeout(id),
    now = () => Date.now(),
    makeTempId = defaultTempId,
    onStateChange,
    onHint,
    onClashes,
    onVersion,
    onMerge,
    getActiveId = () => null,
  } = options;

  const state = {
    segments: [],
    dropped: new Map(),
    clashes: [],
    deferredText: new Map(),
    attempted: new Map(),
    serverIds: null,
    linkState: 'local_only',
  };

  const priorEntry = projectId ? (lastPendingSaveByProject.get(projectId) || null) : null;
  const priorSave = priorEntry && !priorEntry.done ? priorEntry.promise : null;
  let priorWaitDone = !priorSave;
  let priorWaitPromise = null;

  function waitForPriorSave() {
    if (priorWaitDone || (priorEntry && priorEntry.done)) {
      priorWaitDone = true;
      return Promise.resolve(false);
    }
    if (!priorWaitPromise) {
      priorWaitPromise = new Promise(resolve => {
        let settled = false;
        let timerId = null;
        const finish = (timedOut) => {
          if (settled) return;
          settled = true;
          if (timerId !== null) {
            clearTimer(timerId);
            timerId = null;
          }
          priorWaitDone = true;
          resolve(timedOut);
        };
        timerId = setTimer(() => finish(true), MAX_PRIOR_SAVE_WAIT_MS);
        priorSave.then(() => finish(false), () => finish(false));
      });
    }
    return priorWaitPromise;
  }

  let version = 1;
  let inFlight = false;
  let saveQueued = false;
  let inFlightPromise = null;
  let lastSaveFinishedAt = 0;
  let idleTimer = null;
  let retryTimer = null;
  let retryStep = 0;
  let lastHintKey = null;
  let unsaved = false;
  let lastSaveFailed = false;
  let lastError = null;
  let autoSaveBlocked = false;
  let disposed = false;
  let finalFlushDone = false;

  function isLinkedMode() {
    return state.linkState !== 'local_only';
  }

  function updateServerIds(serverSegs) {
    if (!Array.isArray(serverSegs)) return;
    state.serverIds = new Set(serverSegs.map(s => String(s?.id ?? '')).filter(Boolean));
  }

  function emitState() {
    if (disposed) return;
    onStateChange?.({
      saving: inFlight,
      unsaved,
      retrying: retryTimer !== null,
      version,
      lastError,
      hasUnsaved: hasUnsavedChanges(),
      hasLockedDirty: hasLockedDirty(),
    });
  }

  function hintOnce(errorOrKey, message) {
    if (disposed) return;
    const key = errorOrKey || 'default';
    if (lastHintKey === key) return;
    lastHintKey = key;
    onHint?.(message, key);
  }

  function clearIdleTimer() {
    if (idleTimer !== null) {
      clearTimer(idleTimer);
      idleTimer = null;
    }
  }

  function clearRetryTimer() {
    if (retryTimer !== null) {
      clearTimer(retryTimer);
      retryTimer = null;
    }
  }

  function clearTimers() {
    clearIdleTimer();
    clearRetryTimer();
  }

  function clashedIdSet() {
    return new Set(state.clashes.map(c => c.id).filter(Boolean));
  }

  function renumber() {
    state.segments.forEach((seg, idx) => { seg.no = idx + 1; });
  }

  function buildChanges({ activeId = null } = {}) {
    const clashed = clashedIdSet();
    const changes = [];
    const dropChanges = [];
    const sentDrops = new Map();
    const sentEdits = new Map();
    const sentNew = new Map();
    const knownServer = state.serverIds instanceof Set ? state.serverIds : null;

    let anchor = '';
    for (const seg of state.segments) {
      if (clashed.has(seg.id)) {
        // Clashed segments (including deleted on desk) must never be used as `after`.
        continue;
      }
      if (seg.locked) {
        // Locked segments are never submitted; keep them as anchor only if server has them.
        if (seg.was !== null && (!knownServer || knownServer.has(seg.id))) {
          anchor = seg.id;
        }
        continue;
      }
      if (seg.was === null) {
        if (seg.text.trim() === '') continue;
        changes.push({ after: anchor, id: seg.id, text: seg.text });
        sentNew.set(seg.id, seg.text);
        anchor = seg.id;
        continue;
      }
      if (seg.text !== seg.was) {
        if (seg.text.trim() === '') {
          // Do not delete an existing segment while cursor is still inside it waiting to type.
          if (seg.id !== activeId && state.segments.length > 1) {
            dropChanges.push({ id: seg.id, drop: true, was: seg.was });
            sentDrops.set(seg.id, seg.was);
            continue;
          }
        } else {
          changes.push({ id: seg.id, text: seg.text, was: seg.was });
          sentEdits.set(seg.id, { text: seg.text, was: seg.was });
        }
      }
      if (!knownServer || knownServer.has(seg.id)) {
        anchor = seg.id;
      }
    }

    // Apply drops AFTER inserts/edits so replacing the sole segment never trips empty_script (422).
    for (const [id, was] of state.dropped.entries()) {
      if (clashed.has(id)) continue;
      if (knownServer && !knownServer.has(id)) continue;
      dropChanges.push({ id, drop: true, was });
      sentDrops.set(id, was);
    }
    changes.push(...dropChanges);

    return { changes, sentDrops, sentEdits, sentNew };
  }

  function hasUnsavedChanges() {
    return buildChanges({ activeId: getActiveId() }).changes.length > 0;
  }

  function hasLockedDirty() {
    for (const seg of state.segments) {
      if (!seg.locked) continue;
      if (seg.was === null) {
        if (seg.text.trim() !== '') return true;
      } else if (seg.text !== seg.was) {
        return true;
      }
    }
    return false;
  }

  function hasDirtyOrPending() {
    if (state.dropped.size > 0) return true;
    for (const seg of state.segments) {
      if (seg.was === null) {
        if (seg.text.trim() !== '') return true;
      } else if (seg.text !== seg.was) {
        return true;
      }
    }
    return false;
  }

  function scheduleSave(ms = IDLE_SAVE_MS) {
    clearIdleTimer();
    if (disposed) return;
    idleTimer = setTimer(() => {
      idleTimer = null;
      void flush();
    }, ms);
  }

  function scheduleRetry() {
    clearRetryTimer();
    if (disposed) return;
    const delay = RETRY_DELAYS_MS[Math.min(retryStep, RETRY_DELAYS_MS.length - 1)];
    retryStep = Math.min(retryStep + 1, RETRY_DELAYS_MS.length);
    retryTimer = setTimer(() => {
      retryTimer = null;
      void flush({ readFirst: true });
    }, delay);
    emitState();
  }

  function mergeClashes(list, { replaceFromServer = false, source = 'local' } = {}) {
    const segIdx = new Map(state.segments.map((s, i) => [s.id, i]));
    const normalized = (Array.isArray(list) ? list : [])
      .map(item => normalizeClash(item, segIdx))
      .filter(Boolean)
      .map(item => {
        // Never let a stale in-flight clash snapshot overwrite newer local typing/deletion.
        const seg = state.segments.find(s => s.id === item.id);
        if (seg && seg.text !== seg.was) {
          return { ...item, hereText: seg.text.trim() === '' ? null : seg.text, source };
        }
        if (!seg && state.dropped.has(item.id)) {
          return { ...item, hereText: null, source };
        }
        return { ...item, source };
      });
    const prevIds = new Set(state.clashes.map(c => c.id));
    if (replaceFromServer) {
      if (isLinkedMode()) {
        // In linked mode, server clashes are authoritative; never keep stale client entries.
        state.clashes = normalized.map(c => ({ ...c, source: 'server' }));
        return state.clashes.filter(c => !prevIds.has(c.id));
      }
      const merged = new Map();
      for (const c of state.clashes) {
        if (c.source !== 'server') merged.set(c.id, c);
      }
      for (const c of normalized) merged.set(c.id, { ...c, source: 'server' });
      state.clashes = [...merged.values()];
      return normalized.filter(c => !prevIds.has(c.id));
    }
    const existing = new Map(state.clashes.map(c => [c.id, c]));
    const fresh = [];
    for (const c of normalized) {
      const isNew = !existing.has(c.id);
      existing.set(c.id, c);
      if (isNew) fresh.push(c);
    }
    state.clashes = [...existing.values()];
    return fresh;
  }

  function updateVersion(rawVer) {
    const v = Number(rawVer ?? 0);
    if (Number.isFinite(v) && v > version) {
      version = v;
      if (!disposed) onVersion?.(version);
    }
  }

  function loadInitial(serverSegs, { version: srvVer = 1, renamed = null, linkClashes = [], linkState = 'local_only' } = {}) {
    const v = Number(srvVer ?? 1);
    if (Number.isFinite(v) && v > 0) {
      version = v;
      if (!disposed) onVersion?.(version);
    }
    state.linkState = linkState || 'local_only';
    state.dropped.clear();
    state.deferredText.clear();
    state.attempted.clear();
    state.segments = (Array.isArray(serverSegs) ? serverSegs : []).map((seg, idx) => ({
      id: String(seg?.id || makeTempId()),
      no: Number(seg?.no ?? idx + 1),
      text: String(seg?.text ?? ''),
      was: String(seg?.text ?? ''),
      locked: Boolean(seg?.locked),
      proposal: cloneProposal(seg?.proposal),
    }));
    updateServerIds(serverSegs);
    state.clashes = [];
    lastSaveFailed = false;
    lastError = null;
    autoSaveBlocked = false;
    if (renamed) applyRenamedToState(state, renamed);
    if (Array.isArray(linkClashes) && linkClashes.length) {
      mergeClashes(linkClashes, { replaceFromServer: true, source: 'server' });
    }
    renumber();
    emitState();
  }

  function restoreDraft(draft, { serverVersion = 1, linkState = null } = {}) {
    if (!draft || typeof draft !== 'object') return false;
    const v = Number(draft.baseVersion ?? serverVersion ?? 1);
    if (Number.isFinite(v) && v > 0) version = v;
    if (linkState) state.linkState = linkState;
    else if (draft.linkState) state.linkState = draft.linkState;
    state.segments = (Array.isArray(draft.segments) ? draft.segments : []).map((seg, idx) => ({
      id: String(seg?.id || makeTempId()),
      no: Number(seg?.no ?? idx + 1),
      text: String(seg?.text ?? ''),
      was: seg?.was === undefined
        ? (String(seg?.id || '').startsWith('new_') ? null : String(seg?.text ?? ''))
        : (seg.was === null ? null : String(seg.was)),
      locked: Boolean(seg?.locked),
      proposal: cloneProposal(seg?.proposal),
    }));
    state.dropped = new Map();
    if (Array.isArray(draft.dropped)) {
      for (const entry of draft.dropped) {
        if (Array.isArray(entry) && entry.length >= 2) {
          state.dropped.set(String(entry[0]), entry[1] == null ? '' : String(entry[1]));
        }
      }
    } else if (Array.isArray(draft.droppedIds)) {
      for (const id of draft.droppedIds) {
        state.dropped.set(String(id), '');
      }
    }
    state.attempted = restoreAttempted(draft.attempted);
    state.clashes = Array.isArray(draft.clashes) ? draft.clashes.map(c => ({ ...c })) : [];
    renumber();
    emitState();
    return true;
  }

  function serializeDraft() {
    if (!hasDirtyOrPending() && state.clashes.length === 0 && state.attempted.size === 0) return null;
    return {
      projectId,
      baseVersion: version,
      linkState: state.linkState,
      segments: state.segments.map(s => ({
        id: s.id,
        no: s.no,
        text: s.text,
        was: s.was,
        locked: s.locked,
      })),
      dropped: [...state.dropped.entries()],
      attempted: serializeAttempted(state),
      clashes: state.clashes.map(c => ({ ...c })),
      dirty: true,
    };
  }

  function shouldSkipRead(startedAt) {
    if (inFlight) return true;
    if (startedAt != null && lastSaveFinishedAt > 0 && startedAt < lastSaveFinishedAt) return true;
    return false;
  }

  function mergeServer(serverSegs, {
    version: srvVer,
    renamed = null,
    activeId = getActiveId(),
    linkClashes = null,
    linkState = null,
    startedAt = null,
    allowDuringSave = false,
    autoFlush = true,
  } = {}) {
    if (!allowDuringSave && shouldSkipRead(startedAt)) {
      return { skipped: true, updated: [], added: [], removed: [], rekeyed: [], renamed: {}, orderChanged: false, unlockedDirtyIds: [], segments: state.segments };
    }
    if (linkState) state.linkState = linkState;
    if (srvVer != null) updateVersion(srvVer);
    if (Array.isArray(linkClashes)) {
      const fresh = mergeClashes(linkClashes, { replaceFromServer: true, source: 'server' });
      if (!disposed && fresh.length && !allowDuringSave) {
        onClashes?.(fresh);
      }
    }
    updateServerIds(serverSegs);
    const diff = mergeSegments(state, serverSegs, { renamed, activeId, makeTempId });
    if (diff.unlockedDirtyIds?.length) {
      autoSaveBlocked = false;
    }
    const result = { skipped: false, ...diff };
    if (!disposed) onMerge?.(result);
    emitState();
    if (
      autoFlush
      && !allowDuringSave
      && !inFlight
      && !disposed
      && idleTimer === null
      && retryTimer === null
      && !autoSaveBlocked
      && hasUnsavedChanges()
    ) {
      scheduleSave(0);
    }
    return result;
  }

  function applyDeferred(id) {
    if (!id || !state.deferredText.has(id)) return null;
    const pendingText = state.deferredText.get(id);
    state.deferredText.delete(id);
    const seg = state.segments.find(s => s.id === id);
    if (!seg) return null;
    if (seg.text === seg.was && seg.text !== pendingText) {
      seg.text = pendingText;
      seg.was = pendingText;
      emitState();
      return seg;
    }
    return null;
  }

  function syncClashHereText(id, nextHereText) {
    const cl = state.clashes.find(c => c.id === id);
    if (cl) cl.hereText = nextHereText;
  }

  function setSegmentText(id, text) {
    const seg = state.segments.find(s => s.id === id);
    if (!seg) return null;
    seg.text = String(text ?? '');
    autoSaveBlocked = false;
    state.deferredText.delete(id);
    syncClashHereText(id, seg.text.trim() === '' ? null : seg.text);
    scheduleSave();
    emitState();
    return seg;
  }

  function insertSegmentAfter(afterIndex, { id = makeTempId(), text = '' } = {}) {
    const idx = Math.max(-1, Math.min(afterIndex, state.segments.length - 1));
    const created = {
      id: String(id),
      no: idx + 2,
      text: String(text ?? ''),
      was: null,
      locked: false,
      proposal: null,
    };
    state.segments.splice(idx + 1, 0, created);
    autoSaveBlocked = false;
    renumber();
    scheduleSave();
    emitState();
    return created;
  }

  function removeSegment(id) {
    const idx = state.segments.findIndex(s => s.id === id);
    if (idx < 0) return null;
    const [removed] = state.segments.splice(idx, 1);
    autoSaveBlocked = false;
    state.deferredText.delete(id);
    if (removed.was !== null) {
      state.dropped.set(removed.id, removed.was);
    }
    syncClashHereText(removed.id, null);
    renumber();
    scheduleSave();
    emitState();
    return removed;
  }

  function mergeWithPrev(index) {
    if (index <= 0 || index >= state.segments.length) return null;
    const prev = state.segments[index - 1];
    const cur = state.segments[index];
    const joinOffset = prev.text.length;
    prev.text = `${prev.text}${cur.text}`;
    autoSaveBlocked = false;
    state.deferredText.delete(prev.id);
    state.deferredText.delete(cur.id);
    if (cur.was !== null) {
      state.dropped.set(cur.id, cur.was);
    }
    syncClashHereText(prev.id, prev.text);
    syncClashHereText(cur.id, null);
    state.segments.splice(index, 1);
    renumber();
    scheduleSave();
    emitState();
    return { prev, removed: cur, joinOffset };
  }

  function setSegmentLocked(id, locked) {
    const seg = state.segments.find(s => s.id === id);
    if (!seg) return null;
    const wasLocked = seg.locked;
    seg.locked = Boolean(locked);
    if (wasLocked && !seg.locked) autoSaveBlocked = false;
    emitState();
    return seg;
  }

  function setLinkState(nextLinkState) {
    if (nextLinkState) state.linkState = String(nextLinkState);
  }

  function setVersion(v) {
    updateVersion(v);
    emitState();
  }

  function applyRenamed(renamed) {
    const mapped = applyRenamedToState(state, renamed);
    if (Object.keys(mapped).length) emitState();
    return mapped;
  }

  function resolveLocalClash(id, keep) {
    const idx = state.clashes.findIndex(c => c.id === id);
    if (idx < 0) return null;
    const clash = state.clashes[idx];
    state.clashes.splice(idx, 1);
    const segIdx = state.segments.findIndex(s => s.id === id);
    const seg = segIdx >= 0 ? state.segments[segIdx] : null;
    let needsSave = false;

    if (keep === 'desk') {
      if (clash.deskText === null) {
        if (segIdx >= 0) state.segments.splice(segIdx, 1);
        state.dropped.delete(id);
      } else if (seg) {
        seg.text = clash.deskText;
        seg.was = clash.deskText;
      } else {
        state.dropped.delete(id);
        state.segments.push({
          id,
          no: state.segments.length + 1,
          text: clash.deskText,
          was: clash.deskText,
          locked: false,
          proposal: null,
        });
      }
      renumber();
      emitState();
      return { action: 'desk', needsSave: false, seg, clash };
    }

    if (keep === 'here') {
      if (clash.hereText === null) {
        if (clash.deskText === null) {
          if (segIdx >= 0) state.segments.splice(segIdx, 1);
          state.dropped.delete(id);
          needsSave = false;
        } else {
          if (segIdx >= 0) state.segments.splice(segIdx, 1);
          state.dropped.set(id, clash.deskText);
          needsSave = true;
        }
      } else if (clash.deskText === null) {
        if (seg) {
          seg.id = makeTempId();
          seg.was = null;
          seg.text = clash.hereText;
        } else {
          state.segments.push({
            id: makeTempId(),
            no: state.segments.length + 1,
            text: clash.hereText,
            was: null,
            locked: false,
            proposal: null,
          });
        }
        state.dropped.delete(id);
        needsSave = true;
      } else {
        if (seg) {
          seg.was = clash.deskText;
          seg.text = clash.hereText;
        } else {
          state.segments.push({
            id,
            no: state.segments.length + 1,
            text: clash.hereText,
            was: clash.deskText,
            locked: false,
            proposal: null,
          });
        }
        state.dropped.delete(id);
        needsSave = true;
      }
      renumber();
      emitState();
      return { action: 'here', needsSave, seg, clash };
    }

    if (keep === 'both') {
      const combined = combineBoth(clash.deskText, clash.hereText);
      if (clash.deskText === null) {
        if (combined) {
          if (seg) {
            seg.id = makeTempId();
            seg.was = null;
            seg.text = combined;
          } else {
            state.segments.push({
              id: makeTempId(),
              no: state.segments.length + 1,
              text: combined,
              was: null,
              locked: false,
              proposal: null,
            });
          }
          state.dropped.delete(id);
          needsSave = true;
        }
      } else if (seg) {
        seg.was = clash.deskText;
        seg.text = combined;
        state.dropped.delete(id);
        needsSave = true;
      } else {
        state.segments.push({
          id,
          no: state.segments.length + 1,
          text: combined,
          was: clash.deskText,
          locked: false,
          proposal: null,
        });
        state.dropped.delete(id);
        needsSave = true;
      }
      renumber();
      emitState();
      return { action: 'both', needsSave, seg, clash };
    }

    emitState();
    return null;
  }

  function applyMovedPick(movedItem, keep) {
    if (!movedItem || keep === 'here') return null;
    if (keep === 'desk') {
      return {
        id: movedItem.id,
        text: movedItem.text,
        was: movedItem.currentText,
      };
    }
    if (keep === 'both') {
      return {
        id: movedItem.id,
        text: combineBoth(movedItem.currentText, movedItem.text),
        was: movedItem.currentText,
      };
    }
    return null;
  }

  function applySettled(data, { id, keep, shownHereText, deskText } = {}) {
    const renamed = data?.renamed ?? null;
    if (renamed) applyRenamedToState(state, renamed);
    if (data?.link?.state) state.linkState = data.link.state;
    if (data?.version != null) updateVersion(data.version);
    const serverSegs = Array.isArray(data?.segments) ? data.segments.map(normalizeServerSeg) : null;
    const realId = resolveAlias(String(id ?? ''), renamed);
    const localIdx = state.segments.findIndex(s => s.id === realId);
    const localSeg = localIdx >= 0 ? state.segments[localIdx] : null;
    const isDroppedLocally = state.dropped.has(realId);
    const liveText = localSeg ? localSeg.text : (isDroppedLocally ? null : shownHereText);
    const extraTyped = shownHereText !== undefined && (
      liveText === null
        ? shownHereText !== null
        : (shownHereText === null ? String(liveText).trim() !== '' : String(liveText) !== String(shownHereText))
    );

    const serverClashes = Array.isArray(data?.clashes)
      ? data.clashes
      : (Array.isArray(data?.link?.clashes) ? data.link.clashes : []);
    state.clashes = [];
    if (serverClashes.length) {
      mergeClashes(serverClashes, { replaceFromServer: true, source: 'server' });
    } else {
      state.clashes = [];
    }

    let diff = { skipped: true, updated: [], added: [], removed: [], rekeyed: [], renamed: {}, orderChanged: false, segments: state.segments };
    if (serverSegs) {
      updateServerIds(serverSegs);
      diff = mergeSegments(state, serverSegs, { renamed, activeId: null, makeTempId });
      const settledSeg = serverSegs.find(s => s.id === realId) || null;
      const curIdx = state.segments.findIndex(s => s.id === realId);
      const curSeg = curIdx >= 0 ? state.segments[curIdx] : null;
      state.attempted.delete(realId);
      state.deferredText.delete(realId);

      if (keep === 'desk' || !extraTyped) {
        state.dropped.delete(realId);
        if (settledSeg) {
          if (curSeg) {
            curSeg.text = settledSeg.text;
            curSeg.was = settledSeg.text;
            curSeg.locked = settledSeg.locked;
            curSeg.proposal = cloneProposal(settledSeg.proposal);
          } else {
            const targetPos = serverSegs.findIndex(s => s.id === realId);
            state.segments.splice(Math.min(targetPos, state.segments.length), 0, {
              id: settledSeg.id,
              no: targetPos + 1,
              text: settledSeg.text,
              was: settledSeg.text,
              locked: settledSeg.locked,
              proposal: cloneProposal(settledSeg.proposal),
            });
          }
        } else if (curIdx >= 0) {
          state.segments.splice(curIdx, 1);
        }
      } else if (liveText === null || String(liveText).trim() === '') {
        // User cleared/deleted while pick dialog was open and kept here/both.
        if (curIdx >= 0) state.segments.splice(curIdx, 1);
        if (settledSeg) state.dropped.set(realId, settledSeg.text);
        else state.dropped.delete(realId);
      } else {
        // User typed extra characters while pick dialog was open and kept here/both.
        const desired = (keep === 'both' && deskText !== null && deskText !== undefined && settledSeg)
          ? combineBoth(deskText, String(liveText))
          : String(liveText);
        state.dropped.delete(realId);
        if (settledSeg) {
          if (curSeg) {
            curSeg.was = settledSeg.text;
            curSeg.text = desired;
            curSeg.locked = settledSeg.locked;
          } else {
            const targetPos = serverSegs.findIndex(s => s.id === realId);
            state.segments.splice(Math.min(targetPos, state.segments.length), 0, {
              id: settledSeg.id,
              no: targetPos + 1,
              text: desired,
              was: settledSeg.text,
              locked: settledSeg.locked,
              proposal: cloneProposal(settledSeg.proposal),
            });
          }
        } else {
          // Desk deleted the segment; re-insert extra typed text with fresh temp id.
          const newId = makeTempId();
          if (curSeg) {
            curSeg.id = newId;
            curSeg.was = null;
            curSeg.text = desired;
            curSeg.proposal = null;
          } else {
            state.segments.push({
              id: newId,
              no: state.segments.length + 1,
              text: desired,
              was: null,
              locked: false,
              proposal: null,
            });
          }
        }
      }
      renumber();
    }
    autoSaveBlocked = false;
    lastSaveFinishedAt = now();
    const needsSave = keep !== 'desk' && extraTyped && hasUnsavedChanges();
    emitState();
    return { diff, needsSave, realId, extraTyped };
  }

  async function readOnce(runner, { initial = false } = {}) {
    const res = await runner('script.show', { projectId, page: 'script' });
    const data = res?.data ?? res;
    if (!data) return null;
    const serverSegs = data?.script?.segments;
    if (!Array.isArray(serverSegs)) return data;
    const renamed = data?.renamed ?? data?.script?.renamed ?? null;
    const linkClashes = Array.isArray(data?.link?.clashes) ? data.link.clashes : null;
    const linkState = data?.link?.state || null;
    if (initial) {
      loadInitial(serverSegs, {
        version: data?.version,
        renamed,
        linkClashes: linkClashes || [],
        linkState: linkState || 'local_only',
      });
    } else {
      mergeServer(serverSegs, {
        version: data?.version,
        renamed,
        linkClashes,
        linkState,
        allowDuringSave: true,
        autoFlush: false,
      });
    }
    return data;
  }

  async function read(runOverride = null, { initial = false } = {}) {
    const runner = runOverride || run;
    if (!runner) return null;
    await waitForPriorSave();
    return await readOnce(runner, { initial });
  }

  async function runSaveLoop({ runOverride = null, readFirst = false, allow409Retry = true, keepalive = false } = {}) {
    const runner = runOverride || run;
    if (!runner) return { ok: true, skipped: true };

    if (readFirst) {
      try {
        await readOnce(runner);
        lastSaveFailed = false;
      } catch (err) {
        lastSaveFailed = true;
        const msg = errorMessageFor(err);
        const retryable = isRetryableError(err);
        lastError = { code: err?.code || '', status: Number(err?.status ?? 0), message: msg, retryable };
        unsaved = true;
        hintOnce(err?.code || 'read_error', msg);
        if (!disposed && !keepalive && retryable) scheduleRetry();
        emitState();
        return { ok: false, error: err };
      }
    }

    const { changes, sentDrops, sentEdits, sentNew } = buildChanges({ activeId: getActiveId() });
    if (!changes.length) {
      unsaved = false;
      lastError = null;
      retryStep = 0;
      lastHintKey = null;
      clearRetryTimer();
      emitState();
      return { ok: true, skipped: true };
    }

    // Record outgoing texts BEFORE awaiting so serializeDraft() captures in-flight edits too.
    for (const [tempId, sentText] of sentNew.entries()) {
      recordAttempted(state, tempId, sentText);
    }
    for (const [origId, { text: sentText }] of sentEdits.entries()) {
      recordAttempted(state, origId, sentText);
    }
    for (const [origId, sentWas] of sentDrops.entries()) {
      recordAttempted(state, origId, sentWas);
    }

    try {
      const reqOpts = keepalive ? { keepalive: true } : undefined;
      const res = await runner('script.draft', {
        projectId,
        baseVersion: version,
        changes,
      }, reqOpts);
      const data = res?.data ?? res;
      if (data?.link?.state) state.linkState = data.link.state;
      const renamed = data?.renamed ?? data?.script?.renamed ?? null;
      if (renamed) applyRenamedToState(state, renamed);
      updateVersion(data?.version);
      lastSaveFinishedAt = now();

      const respClashes = Array.isArray(data?.clashes) ? data.clashes : [];
      const clashIds = new Set(respClashes.map(c => resolveAlias(String(c?.id ?? ''), renamed)));
      const respSegIds = new Set((Array.isArray(data?.segments) ? data.segments : []).map(s => String(s?.id ?? '')));

      // Rule 3: record sent text as `was`; if a sent new segment was removed in-flight, record in dropped.
      let needFollowUp = false;
      for (const [tempId, sentText] of sentNew.entries()) {
        const realId = resolveAlias(tempId, renamed);
        state.attempted.delete(tempId);
        state.attempted.delete(realId);
        if (clashIds.has(realId)) continue;
        const seg = state.segments.find(s => s.id === realId);
        if (seg) {
          if (seg.was === null) seg.was = sentText;
          if (seg.text !== seg.was) needFollowUp = true;
        } else {
          state.dropped.set(realId, sentText);
          needFollowUp = true;
        }
      }

      for (const [origId, { text: sentText, was: sentWas }] of sentEdits.entries()) {
        const realId = resolveAlias(origId, renamed);
        state.attempted.delete(origId);
        state.attempted.delete(realId);
        if (clashIds.has(realId)) continue;
        const seg = state.segments.find(s => s.id === realId);
        if (seg && seg.was === sentWas) {
          seg.was = sentText;
          if (seg.text !== seg.was) needFollowUp = true;
        } else if (!seg && state.dropped.has(realId) && state.dropped.get(realId) === sentWas) {
          state.dropped.set(realId, sentText);
        }
      }

      for (const [origId, sentWas] of sentDrops.entries()) {
        const realId = resolveAlias(origId, renamed);
        state.attempted.delete(origId);
        state.attempted.delete(realId);
        if (clashIds.has(realId)) continue;
        if (state.dropped.get(realId) === sentWas) {
          state.dropped.delete(realId);
        }
      }

      if (isLinkedMode()) {
        const freshClashes = mergeClashes(respClashes, { replaceFromServer: true, source: 'server' });
        if (!disposed && freshClashes.length) {
          onClashes?.(freshClashes);
        }
      } else if (respClashes.length) {
        const addedClashes = mergeClashes(respClashes, { replaceFromServer: false, source: 'local' });
        if (!disposed && addedClashes.length) {
          onClashes?.(addedClashes);
        }
      }

      if (Array.isArray(data?.segments)) {
        updateServerIds(data.segments);
        const diff = mergeSegments(state, data.segments, {
          renamed,
          activeId: getActiveId(),
          makeTempId,
        });
        if (!disposed) onMerge?.({ skipped: false, ...diff });
        // Check if any newly merged state still has a non-clashed local edit or drop.
        if (respSegIds.size >= 0 && hasUnsavedChanges()) {
          needFollowUp = true;
        }
      }

      unsaved = false;
      lastSaveFailed = false;
      lastError = null;
      autoSaveBlocked = false;
      retryStep = 0;
      lastHintKey = null;
      clearRetryTimer();
      if (needFollowUp) saveQueued = true;
      emitState();
      return { ok: true, clashes: respClashes, data };
    } catch (error) {
      lastSaveFailed = true;
      const status = Number(error?.status ?? 0);
      const definitelyRejected = status >= 400 && status < 500 && status !== 409 && status !== 408 && status !== 429;
      for (const [tempId, sentText] of sentNew.entries()) {
        const seg = state.segments.find(s => s.id === tempId);
        if (!seg && !definitelyRejected) {
          // User already deleted/merged it while in-flight; record drop so recovery read won't resurrect it.
          state.dropped.set(tempId, sentText);
        }
        if (definitelyRejected) removeAttemptedTexts(state, tempId, [sentText]);
      }
      if (definitelyRejected) {
        for (const [origId, { text: sentText }] of sentEdits.entries()) {
          removeAttemptedTexts(state, origId, [sentText]);
        }
        for (const [origId, sentWas] of sentDrops.entries()) {
          removeAttemptedTexts(state, origId, [sentWas]);
        }
      }

      // Rule 7: 409 -> read once, recompute, retry once; only hint if still 409.
      if (Number(error?.status) === 409 && allow409Retry && !keepalive) {
        try {
          await readOnce(runner);
          lastSaveFailed = false;
        } catch { /* proceed with retry or surface error below */ }
        return await runSaveLoop({ runOverride, readFirst: false, allow409Retry: false, keepalive });
      }

      const retryable = isRetryableError(error);
      const msg = errorMessageFor(error);
      unsaved = true;
      lastError = { code: error?.code || '', status: Number(error?.status ?? 0), message: msg, retryable };
      if (!retryable) autoSaveBlocked = true;
      const key = error?.code || `status_${error?.status || 0}`;
      hintOnce(key, msg);
      if (!disposed && !keepalive && retryable) {
        scheduleRetry();
      }
      emitState();
      return { ok: false, error };
    }
  }

  async function flush({ runOverride = null, readFirst = false, keepalive = false, allowWhenDisposed = false } = {}) {
    if (disposed && !allowWhenDisposed) return { ok: true, skipped: true };
    clearIdleTimer();

    if (inFlight) {
      saveQueued = true;
      if (inFlightPromise) return await inFlightPromise;
      return { ok: true, queued: true };
    }

    const effectiveReadFirst = Boolean(readFirst || lastSaveFailed);
    if (!effectiveReadFirst && !hasUnsavedChanges()) {
      unsaved = false;
      emitState();
      return { ok: true, skipped: true };
    }

    clearRetryTimer();
    inFlight = true;
    emitState();

    let finishTracked = null;
    const p = (async () => {
      let lastResult = { ok: true };
      let nextReadFirst = effectiveReadFirst;
      let nextKeepalive = keepalive;
      try {
        if (!priorWaitDone) {
          const timedOut = await waitForPriorSave();
          if (timedOut) nextReadFirst = true;
        }
        while (true) {
          saveQueued = false;
          const wasDisposedBeforeCall = disposed;
          lastResult = await runSaveLoop({ runOverride, readFirst: nextReadFirst, keepalive: nextKeepalive });
          nextReadFirst = false;
          nextKeepalive = false;
          if (!lastResult.ok) break;
          if (disposed) {
            if (wasDisposedBeforeCall || finalFlushDone) break;
            if ((saveQueued || hasUnsavedChanges()) && hasUnsavedChanges() && !autoSaveBlocked) {
              finalFlushDone = true;
              continue;
            }
            break;
          }
          if (!saveQueued || !hasUnsavedChanges()) break;
        }
        return lastResult;
      } finally {
        inFlight = false;
        inFlightPromise = null;
        finishTracked?.();
        emitState();
      }
    })();

    inFlightPromise = p;
    finishTracked = trackProjectSave(projectId, p);
    return await p;
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    clearTimers();
    if (inFlight) {
      if (hasUnsavedChanges()) saveQueued = true;
    } else if (!finalFlushDone && hasUnsavedChanges() && !autoSaveBlocked) {
      finalFlushDone = true;
      void flush({ allowWhenDisposed: true });
    }
  }

  return {
    get segments() { return state.segments; },
    get dropped() { return state.dropped; },
    get clashes() { return state.clashes; },
    get version() { return version; },
    get inFlight() { return inFlight; },
    get unsaved() { return unsaved; },
    get retrying() { return retryTimer !== null; },
    get lastError() { return lastError; },
    get lastSaveFailed() { return lastSaveFailed; },
    get lastSaveFinishedAt() { return lastSaveFinishedAt; },
    get linkState() { return state.linkState; },
    hasUnsavedChanges,
    hasLockedDirty,
    loadInitial,
    restoreDraft,
    serializeDraft,
    shouldSkipRead,
    mergeServer,
    applySettled,
    applyDeferred,
    setSegmentText,
    insertSegmentAfter,
    removeSegment,
    mergeWithPrev,
    setSegmentLocked,
    setLinkState,
    setVersion,
    applyRenamed,
    mergeClashes,
    resolveLocalClash,
    applyMovedPick,
    scheduleSave,
    clearTimers,
    read,
    waitPrior: waitForPriorSave,
    flush,
    dispose,
  };
}

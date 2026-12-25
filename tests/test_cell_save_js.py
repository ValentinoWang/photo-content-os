"""Unit tests for studio/static/ui/cellsave.js via node (covering S19 r2 items 1-7 and r3 items 1-5)."""
from __future__ import annotations

from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
CELLSAVE_JS = ROOT / "studio/static/ui/cellsave.js"


def test_cell_save_items_1_to_7():
    assert CELLSAVE_JS.exists(), "missing studio/static/ui/cellsave.js"
    proc = subprocess.run(
        ["node", "--input-type=module", "-"],
        input=NODE_TESTS,
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=30,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-2500:]}\nSTDERR:\n{proc.stderr[-2500:]}"
    assert "CELLSAVE_OK" in proc.stdout


NODE_TESTS = r"""
import assert from 'node:assert/strict';
import {RETRY_DELAYS_MS, createCellSave} from './studio/static/ui/cellsave.js';

function tick(ms = 0) {
  return new Promise(r => setTimeout(r, ms));
}

function makeFakeTimers() {
  let seq = 0;
  const timers = new Map();
  return {
    timers,
    setTimer(fn, ms) {
      const id = ++seq;
      timers.set(id, {fn, ms});
      return id;
    },
    clearTimer(id) {
      timers.delete(id);
    },
    fireAll(msFilter = null) {
      for (const [id, entry] of [...timers.entries()]) {
        if (msFilter !== null && entry.ms !== msFilter) continue;
        timers.delete(id);
        entry.fn();
      }
    },
  };
}

// Item 1: Two cells on the SAME shot failing sequentially keep independent retryTimers & states.
{
  const clock = makeFakeTimers();
  const srv = {'sh_1:visual': '旧画面', 'sh_1:narration': '旧旁白'};
  const calls = [];
  const store = {};
  const cells = createCellSave({
    op: 'script.shot',
    payload: (key, value) => {
      const [shotId, field] = key.split(':');
      return {projectId: 'p1', shotId, change: {[field]: value}};
    },
    version: () => 2,
    serverValue: k => srv[k],
    store,
    storeKey: 'boardCells',
    setTimer: clock.setTimer,
    clearTimer: clock.clearTimer,
    run: async (_op, body) => {
      calls.push(body);
      throw Object.assign(new Error('net'), {status: 503, code: 'network'});
    },
  });

  cells.set('sh_1:visual', '新画面');
  cells.set('sh_1:narration', '新旁白');
  await cells.flush();

  assert.equal(calls.length, 2, 'both cells must be sent');
  assert.equal(clock.timers.size, 2, 'both cells must keep independent retry timers');
  assert.equal(cells.state('sh_1:visual').kind, 'retrying');
  assert.equal(cells.state('sh_1:narration').kind, 'retrying');
  assert.equal(cells.value('sh_1:visual'), '新画面');
  assert.equal(cells.value('sh_1:narration'), '新旁白');
  assert.deepEqual(RETRY_DELAYS_MS, [8000, 16000, 30000]);

  // Firing retry timers re-sends BOTH cells independently.
  clock.fireAll(8000);
  await tick(20);
  assert.equal(calls.length, 4, 'both retry timers must fire without overwriting each other');
}

// Item 2: Unsaved cell persists in store[storeKey] across remount and resumes saving.
{
  const store = {};
  const srv = {'sh_2:visual': '原来画面'};
  let ver = 3;
  let shouldFail = true;
  const cells1 = createCellSave({
    op: 'script.shot',
    payload: (key, value) => {
      const [shotId, field] = key.split(':');
      return {projectId: 'p1', shotId, change: {[field]: value}};
    },
    version: () => ver,
    serverValue: k => srv[k],
    store,
    storeKey: 'boardCells',
    run: async () => {
      if (shouldFail) throw Object.assign(new Error('offline'), {status: 502, code: 'bad_gateway'});
      srv['sh_2:visual'] = '草稿画面';
      ver = 4;
      return {data: {version: 4}};
    },
  });
  cells1.set('sh_2:visual', '草稿画面');
  await cells1.flush();
  assert.equal(cells1.value('sh_2:visual'), '草稿画面');
  assert.ok(store.boardCells && store.boardCells['sh_2:visual'], 'unsaved cell must persist in ctx.draft');
  cells1.dispose();

  // Remount with same store -> value immediately visible and auto-resumes saving.
  shouldFail = false;
  const savedCalls = [];
  const cells2 = createCellSave({
    op: 'script.shot',
    payload: (key, value) => {
      const [shotId, field] = key.split(':');
      return {projectId: 'p1', shotId, change: {[field]: value}};
    },
    version: () => ver,
    serverValue: k => srv[k],
    store,
    storeKey: 'boardCells',
    run: async (_op, body) => {
      savedCalls.push(body);
      srv['sh_2:visual'] = body.change.visual;
      ver = 4;
      return {data: {version: 4}};
    },
  });
  assert.equal(cells2.value('sh_2:visual'), '草稿画面', 'restored value must appear before save completes');
  await tick(20);
  await cells2.flush();
  assert.equal(savedCalls.length, 1, 'remount must resume saving persisted cell');
  assert.equal(savedCalls[0].change.visual, '草稿画面');
  assert.equal(cells2.value('sh_2:visual'), undefined, 'saved cell must clear dirty value');
  assert.equal(store.boardCells, undefined, 'store must clean up once all cells are saved');
}

// Item 3: After dispose(), queued saves still finish, but onChange/onData are NEVER called.
{
  const srv = {'sh_3:visual': '旧'};
  let ver = 1;
  let releaseFirst;
  const firstStarted = new Promise(r => { releaseFirst = r; });
  let resolveReq1;
  const sent = [];
  let onDataCalls = 0;
  let onChangeCalls = 0;
  const store = {};
  const cells = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: key.split(':')[0], change: {visual: value}}),
    version: () => ver,
    serverValue: k => srv[k],
    store,
    storeKey: 'boardCells',
    onData: () => { onDataCalls += 1; },
    onChange: () => { onChangeCalls += 1; },
    run: async (_op, body) => {
      sent.push(body);
      if (sent.length === 1) {
        releaseFirst();
        await new Promise(r => { resolveReq1 = r; });
      }
      ver += 1;
      srv[`${body.shotId}:visual`] = body.change.visual;
      return {data: {version: ver}};
    },
  });
  cells.set('sh_3:visual', '新3');
  cells.set('sh_4:visual', '新4');
  await firstStarted;
  const beforeData = onDataCalls;
  const beforeChange = onChangeCalls;
  cells.dispose();
  resolveReq1();
  await cells.flush();
  assert.equal(sent.length, 2, 'queued second save must still finish after dispose');
  assert.equal(onDataCalls, beforeData, 'onData must NOT fire after dispose');
  assert.equal(onChangeCalls, beforeChange, 'onChange must NOT fire after dispose');
  assert.equal(store.boardCells, undefined, 'persisted dirty store cleans up after background save completes');
}

// Item 4: A -> B (saved) -> back to A MUST save (compare against current serverValue, not initial render value).
{
  const srv = {'sh_1:title': '原句'};
  let ver = 1;
  const sent = [];
  const cells = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: 'sh_1', change: {title: value}}),
    version: () => ver,
    serverValue: k => srv[k],
    run: async (_op, body) => {
      sent.push(body.change.title);
      srv['sh_1:title'] = body.change.title;
      ver += 1;
      return {data: {version: ver}};
    },
  });
  cells.set('sh_1:title', '原句');
  assert.equal(sent.length, 0, 'unchanged value must be ignored');
  cells.set('sh_1:title', '新句');
  await cells.flush();
  assert.deepEqual(sent, ['新句']);
  cells.set('sh_1:title', '原句');
  await cells.flush();
  assert.deepEqual(sent, ['新句', '原句'], 'reverting back to original after saving B must save again');
}

// Item 5: Typing again while save is in flight keeps dirty flag and immediately saves the newer text.
{
  const srv = {'sh_1:visual': 'A'};
  let ver = 1;
  let resolveFirst;
  let startedFirst;
  const firstInFlight = new Promise(r => { startedFirst = r; });
  const sent = [];
  const cells = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: 'sh_1', change: {visual: value}}),
    version: () => ver,
    serverValue: k => srv[k],
    onData: d => { ver = d.version; },
    run: async (_op, body) => {
      sent.push(body.change.visual);
      if (sent.length === 1) {
        startedFirst();
        await new Promise(r => { resolveFirst = r; });
      }
      srv['sh_1:visual'] = body.change.visual;
      return {data: {version: ver + 1}};
    },
  });
  cells.set('sh_1:visual', 'B');
  await firstInFlight;
  cells.set('sh_1:visual', 'BC');
  resolveFirst();
  await cells.flush();
  assert.deepEqual(sent, ['B', 'BC'], 'newer text typed while saving must trigger follow-up save');
  assert.equal(srv['sh_1:visual'], 'BC');
  assert.equal(cells.value('sh_1:visual'), undefined);

  // Edge case: A -> B (in flight) -> revert back to A while B is still saving -> MUST send A after B completes!
  let resolveRevert;
  let startedRevert;
  const revertInFlight = new Promise(r => { startedRevert = r; });
  const sent2 = [];
  const srv2 = {'sh_1:visual': 'A'};
  let ver2 = 1;
  const cells2 = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: 'sh_1', change: {visual: value}}),
    version: () => ver2,
    serverValue: k => srv2[k],
    onData: d => { ver2 = d.version; },
    run: async (_op, body) => {
      sent2.push(body.change.visual);
      if (sent2.length === 1) {
        startedRevert();
        await new Promise(r => { resolveRevert = r; });
      }
      srv2['sh_1:visual'] = body.change.visual;
      return {data: {version: ver2 + 1}};
    },
  });
  cells2.set('sh_1:visual', 'B');
  await revertInFlight;
  cells2.set('sh_1:visual', 'A');
  resolveRevert();
  await cells2.flush();
  assert.deepEqual(sent2, ['B', 'A'], 'reverting to A while B is in flight must send A after B lands');
  assert.equal(srv2['sh_1:visual'], 'A');
}

// Item 6a: 409 when ONLY another shot changed -> invisible reread + immediate retry succeeds.
{
  const srv = {'sh_1:visual': '原句1', 'sh_2:visual': '原句2'};
  let ver = 1;
  let serverVer = 2; // Another tab edited sh_2.
  const sent = [];
  const statesSeen = [];
  let rereads = 0;
  const cells = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: 'sh_1', change: {visual: value}}),
    version: () => ver,
    serverValue: k => srv[k],
    reread: async () => {
      rereads += 1;
      ver = serverVer;
      srv['sh_2:visual'] = '别处改的2';
    },
    onChange: k => {
      const s = cells.state(k);
      if (s) statesSeen.push(s.kind);
    },
    run: async (_op, body) => {
      sent.push({baseVersion: body.baseVersion, visual: body.change.visual});
      if (body.baseVersion !== serverVer) {
        throw Object.assign(new Error('conflict'), {status: 409, code: 'version_conflict'});
      }
      serverVer += 1;
      ver = serverVer;
      srv['sh_1:visual'] = body.change.visual;
      return {data: {version: ver}};
    },
  });
  cells.set('sh_1:visual', '我改的1');
  await cells.flush();
  assert.equal(rereads, 1);
  assert.equal(sent.length, 2);
  assert.equal(sent[0].baseVersion, 1);
  assert.equal(sent[1].baseVersion, 2);
  assert.equal(srv['sh_1:visual'], '我改的1');
  assert.ok(!statesSeen.includes('failed') && !statesSeen.includes('retrying') && !statesSeen.includes('taken'));
}

// Item 6b: 409 when THIS exact cell changed elsewhere -> taken state + keep('mine') and keep('theirs').
{
  const srv = {'sh_1:visual': '初始'};
  let ver = 1;
  let serverVer = 2;
  const cells = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: 'sh_1', change: {visual: value}}),
    version: () => ver,
    serverValue: k => srv[k],
    reread: async () => {
      ver = serverVer;
      srv['sh_1:visual'] = '别处刚改的';
    },
    run: async (_op, body) => {
      if (body.baseVersion !== serverVer) {
        throw Object.assign(new Error('conflict'), {status: 409, code: 'version_conflict'});
      }
      serverVer += 1;
      ver = serverVer;
      srv['sh_1:visual'] = body.change.visual;
      return {data: {version: ver}};
    },
  });
  cells.set('sh_1:visual', '我这边的');
  await cells.flush();
  const st = cells.state('sh_1:visual');
  assert.equal(st.kind, 'taken');
  assert.equal(st.theirs, '别处刚改的');
  assert.ok(st.text.includes('这一格刚在别处改过：『别处刚改的』'));
  assert.equal(cells.value('sh_1:visual'), '我这边的');

  // Choose mine -> saves with fresh version.
  cells.keep('sh_1:visual', 'mine');
  await cells.flush();
  assert.equal(srv['sh_1:visual'], '我这边的');
  assert.equal(cells.state('sh_1:visual'), null);
  assert.equal(cells.value('sh_1:visual'), undefined);

  // Conflict again -> choose theirs -> discards local and clears state.
  serverVer = ver + 1;
  cells.set('sh_1:visual', '又要冲突');
  await cells.flush();
  assert.equal(cells.state('sh_1:visual').kind, 'taken');
  cells.keep('sh_1:visual', 'theirs');
  assert.equal(cells.state('sh_1:visual'), null);
  assert.equal(cells.value('sh_1:visual'), undefined);
}

// Item 7: flush({keepalive: true}) passes keepalive: true to run (even for queued/retry-waiting cells).
{
  const clock = makeFakeTimers();
  const srv = {'sh_1:visual': '旧'};
  const optsSeen = [];
  let failOnce = true;
  const cells = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: 'sh_1', change: {visual: value}}),
    version: () => 1,
    serverValue: k => srv[k],
    setTimer: clock.setTimer,
    clearTimer: clock.clearTimer,
    run: async (_op, body, opts) => {
      optsSeen.push(opts);
      if (failOnce) {
        failOnce = false;
        throw Object.assign(new Error('net'), {status: 503, code: 'network'});
      }
      srv['sh_1:visual'] = body.change.visual;
      return {data: {version: 2}};
    },
  });
  cells.set('sh_1:visual', '切走前刚打的字');
  await cells.flush();
  assert.equal(clock.timers.size, 1);
  const allSaved = await cells.flush({keepalive: true});
  assert.equal(allSaved, true);
  assert.equal(optsSeen.length, 2);
  assert.equal(optsSeen[1].keepalive, true, 'flush({keepalive:true}) must forward keepalive');
}

const r3Failures = [];
async function r3Case(name, fn) {
  try {
    await fn();
  } catch (err) {
    r3Failures.push(`${name}: ${err?.message || err}`);
  }
}

// S19 r3 Item 1a: resume() with newer version must NOT silently overwrite when serverValue != baseline.
await r3Case('r3-1a', async () => {
  const store = {};
  const srv = {'sh_1:visual': '原句'};
  let ver = 1;
  let shouldFail = true;
  const cells1 = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: 'sh_1', change: {visual: value}}),
    version: () => ver,
    serverValue: k => srv[k],
    store,
    storeKey: 'boardCells',
    run: async () => {
      if (shouldFail) throw Object.assign(new Error('net'), {status: 503, code: 'network'});
      return {data: {version: ver + 1}};
    },
  });
  cells1.set('sh_1:visual', '我改的');
  await cells1.flush();
  assert.equal(store.boardCells['sh_1:visual'].baseline, '原句');
  cells1.dispose();

  // While away, another tab changed sh_1 to '别处改的' and bumped version to 2.
  shouldFail = false;
  srv['sh_1:visual'] = '别处改的';
  ver = 2;
  const sent = [];
  const cells2 = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: 'sh_1', change: {visual: value}}),
    version: () => ver,
    serverValue: k => srv[k],
    store,
    storeKey: 'boardCells',
    run: async (_op, body) => {
      sent.push(body);
      srv['sh_1:visual'] = body.change.visual;
      return {data: {version: ++ver}};
    },
  });
  await tick(20);
  await cells2.flush();
  assert.equal(sent.length, 0, 'r3-1a: resume must NOT overwrite cell that changed elsewhere');
  assert.equal(srv['sh_1:visual'], '别处改的');
  const st = cells2.state('sh_1:visual');
  assert.equal(st?.kind, 'taken', 'r3-1a: must enter taken conflict state');
  assert.ok(st.text.includes('这一格刚在别处改过：『别处改的』'), `r3-1a: unexpected state text ${st.text}`);
  assert.equal(cells2.value('sh_1:visual'), '我改的');
});

// S19 r3 Item 1b: when saving cell 1 returns full board via onData showing cell 2 changed, cell 2 must enter taken.
await r3Case('r3-1b', async () => {
  const srv = {'sh_1:visual': '原1', 'sh_2:visual': '原2'};
  let ver = 1;
  const sent = [];
  const cells = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: key.split(':')[0], change: {visual: value}}),
    version: () => ver,
    serverValue: k => srv[k],
    onData: d => {
      ver = d.version;
      Object.assign(srv, d.srv);
      return true;
    },
    run: async (_op, body) => {
      sent.push(body.shotId);
      if (body.shotId === 'sh_1') {
        return {data: {version: 2, srv: {'sh_1:visual': body.change.visual, 'sh_2:visual': '别处刚改2'}}};
      }
      return {data: {version: 3, srv: {'sh_2:visual': body.change.visual}}};
    },
  });
  cells.set('sh_1:visual', '我改1');
  cells.set('sh_2:visual', '我改2');
  await cells.flush();
  assert.deepEqual(sent, ['sh_1'], 'r3-1b: must stop before sending sh_2 after onData showed remote edit');
  assert.equal(srv['sh_2:visual'], '别处刚改2');
  assert.equal(cells.state('sh_2:visual')?.kind, 'taken');
  assert.ok(cells.state('sh_2:visual').text.includes('别处刚改2'));
});

// S19 r3 Item 1c: follow-up typing after server collapses spaces uses server's returned value as baseline.
await r3Case('r3-1c', async () => {
  const srv = {'sh_1:visual': '旧句'};
  let ver = 1;
  let releaseFirst;
  let firstStarted;
  const waitFirst = new Promise(r => { firstStarted = r; });
  const sent = [];
  const cells = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: 'sh_1', change: {visual: value}}),
    version: () => ver,
    serverValue: k => srv[k],
    onData: d => {
      ver = d.version;
      srv['sh_1:visual'] = d.visual;
      return true;
    },
    run: async (_op, body) => {
      sent.push(body.change.visual);
      if (sent.length === 1) {
        firstStarted();
        await new Promise(r => { releaseFirst = r; });
      }
      // Server collapses consecutive spaces.
      const normalized = body.change.visual.replace(/\s+/g, ' ').trim();
      return {data: {version: ver + 1, visual: normalized}};
    },
  });
  cells.set('sh_1:visual', 'a  b');
  await waitFirst;
  cells.set('sh_1:visual', 'a  b c');
  releaseFirst();
  await cells.flush();
  assert.deepEqual(sent, ['a  b', 'a  b c'], 'r3-1c: server space-collapsing must NOT self-conflict');
  assert.equal(cells.state('sh_1:visual'), null);
  assert.equal(srv['sh_1:visual'], 'a b c');
});

// S19 r3 Item 1d: server collapses spaces right back to the previous server value -> still uses server value as baseline.
await r3Case('r3-1d', async () => {
  const srv = {'sh_1:visual': 'a b'};
  let ver = 1;
  let releaseFirst;
  let firstStarted;
  const waitFirst = new Promise(r => { firstStarted = r; });
  const sent = [];
  const cells = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: 'sh_1', change: {visual: value}}),
    version: () => ver,
    serverValue: k => srv[k],
    onData: d => {
      ver = d.version;
      srv['sh_1:visual'] = d.visual;
      return true;
    },
    run: async (_op, body) => {
      sent.push(body.change.visual);
      if (sent.length === 1) {
        firstStarted();
        await new Promise(r => { releaseFirst = r; });
      }
      const normalized = body.change.visual.replace(/\s+/g, ' ').trim();
      return {data: {version: ver + 1, visual: normalized}};
    },
  });
  cells.set('sh_1:visual', 'a  b');
  await waitFirst;
  cells.set('sh_1:visual', 'a  b c');
  releaseFirst();
  await cells.flush();
  assert.deepEqual(sent, ['a  b', 'a  b c'], 'r3-1d: collapsing back to previous server value must NOT self-conflict');
  assert.equal(cells.state('sh_1:visual'), null);
  assert.equal(srv['sh_1:visual'], 'a b c');
});

// S19 r3 Item 2: non-version_conflict 409 errors (block_locked, shots_already_exist, other 409) are permanent.
for (const [code, expectSub] of [
  ['block_locked', '锁住'],
  ['shots_already_exist', '已经有分镜'],
  ['other_409_error', '没存上'],
]) {
  await r3Case(`r3-2(${code})`, async () => {
  const clock = makeFakeTimers();
  const srv = {'sh_1:visual': '原句'};
  let rereads = 0;
  let sent = 0;
  const cells = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: 'sh_1', change: {visual: value}}),
    version: () => 1,
    serverValue: k => srv[k],
    setTimer: clock.setTimer,
    clearTimer: clock.clearTimer,
    reread: async () => { rereads += 1; },
    run: async () => {
      sent += 1;
      throw Object.assign(new Error(code), {status: 409, code});
    },
  });
  cells.set('sh_1:visual', '新句');
  await cells.flush();
  assert.equal(rereads, 0, `r3-2(${code}): must NOT reread on non-version_conflict 409`);
  assert.equal(sent, 1, `r3-2(${code}): must NOT retry on non-version_conflict 409`);
  assert.equal(clock.timers.size, 0, `r3-2(${code}): must NOT schedule retry timer`);
  const st = cells.state('sh_1:visual');
  assert.equal(st?.kind, 'failed', `r3-2(${code}): must be failed (permanent), got ${st?.kind}`);
  assert.ok(!st.text.includes('刚在别处改过'), `r3-2(${code}): must NOT claim edited elsewhere: ${st.text}`);
  assert.ok(st.text.includes(expectSub), `r3-2(${code}): expected '${expectSub}' in '${st.text}'`);
  });
}

// S19 r3 Item 3: 3 consecutive version_conflict retries where THIS cell never changed -> retry later, NOT taken.
await r3Case('r3-3', async () => {
  const clock = makeFakeTimers();
  const srv = {'sh_1:visual': '原来那句'};
  let ver = 1;
  let serverVer = 2;
  let rereads = 0;
  const cells = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: 'sh_1', change: {visual: value}}),
    version: () => ver,
    serverValue: k => srv[k],
    setTimer: clock.setTimer,
    clearTimer: clock.clearTimer,
    reread: async () => {
      rereads += 1;
      ver = serverVer;
      // This cell stays unchanged on the server; someone else keeps saving another shot.
      serverVer += 1;
    },
    run: async () => {
      throw Object.assign(new Error('conflict'), {status: 409, code: 'version_conflict'});
    },
  });
  cells.set('sh_1:visual', '我改的');
  await cells.flush();
  assert.equal(rereads, 4, 'r3-3: expected initial + 3 reread attempts');
  const st = cells.state('sh_1:visual');
  assert.equal(st?.kind, 'retrying', `r3-3: expected retrying, got ${st?.kind}`);
  assert.ok(st.text.includes('过一会儿再试'), `r3-3: expected 过一会儿再试, got ${st.text}`);
  assert.ok(!st.text.includes('刚在别处改过'), `r3-3: must NOT say 刚在别处改过, got ${st.text}`);
  assert.equal(clock.timers.size, 1, 'r3-3: must schedule a retry timer');
});

// S19 r3 Item 4: disposed old instance writes per-key and only removes own saved cell if value matches.
await r3Case('r3-4', async () => {
  const store = {};
  const srv = {'sh_1:visual': '原1', 'sh_2:visual': '原2'};
  let ver = 1;
  let releaseFirst;
  let firstStarted;
  const waitFirst = new Promise(r => { firstStarted = r; });
  const cellsOld = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: key.split(':')[0], change: {visual: value}}),
    version: () => ver,
    serverValue: k => srv[k],
    store,
    storeKey: 'boardCells',
    run: async (_op, body) => {
      if (body.shotId === 'sh_1') {
        firstStarted();
        await new Promise(r => { releaseFirst = r; });
      }
      return {data: {version: ++ver}};
    },
  });
  cellsOld.set('sh_1:visual', '旧1');
  cellsOld.set('sh_2:visual', '旧2');
  await waitFirst;
  cellsOld.dispose();

  // New page writes sh_3 and overwrites sh_1 with newer draft while old saves are still finishing.
  store.boardCells['sh_3:visual'] = {value: '新3', baseline: '原3'};
  store.boardCells['sh_1:visual'] = {value: '新1', baseline: '原1'};

  releaseFirst();
  await cellsOld.flush();
  assert.equal(store.boardCells?.['sh_3:visual']?.value, '新3', 'r3-4: old page must NOT wipe new page cell sh_3');
  assert.equal(store.boardCells?.['sh_1:visual']?.value, '新1', 'r3-4: old page must NOT delete sh_1 when draft value changed');
  assert.equal(store.boardCells?.['sh_2:visual'], undefined, 'r3-4: old page must remove sh_2 whose draft value matches saved value');

  // Also: if old page save fails after dispose, it must NOT overwrite/wipe new page draft.
  const store2 = {};
  let releaseFail;
  let failStarted;
  const waitFail = new Promise(r => { failStarted = r; });
  const cellsFail = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: 'sh_1', change: {visual: value}}),
    version: () => 1,
    serverValue: () => '原',
    store: store2,
    storeKey: 'boardCells',
    run: async () => {
      failStarted();
      await new Promise(r => { releaseFail = r; });
      throw Object.assign(new Error('net'), {status: 503, code: 'network'});
    },
  });
  cellsFail.set('sh_1:visual', '旧失败');
  await waitFail;
  cellsFail.dispose();
  store2.boardCells['sh_9:visual'] = {value: '新9', baseline: '原9'};
  releaseFail();
  await cellsFail.flush();
  assert.equal(store2.boardCells?.['sh_9:visual']?.value, '新9', 'r3-4: failed old save after dispose must NOT touch sh_9');
});

// S19 r3 Item 5: non-permanent errors retry forever every 30s after 8/16/30, and retry immediately on 'online'.
await r3Case('r3-5', async () => {
  const clock = makeFakeTimers();
  const listeners = new Map();
  const fakeEvents = {
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      listeners.get(type)?.delete(fn);
    },
    dispatch(type) {
      for (const fn of [...(listeners.get(type) || [])]) fn();
    },
  };
  const srv = {'sh_1:visual': '原句'};
  let calls = 0;
  let onlineUp = false;
  const cells = createCellSave({
    op: 'script.shot',
    payload: (key, value) => ({projectId: 'p1', shotId: 'sh_1', change: {visual: value}}),
    version: () => 1,
    serverValue: k => srv[k],
    setTimer: clock.setTimer,
    clearTimer: clock.clearTimer,
    events: fakeEvents,
    run: async (_op, body) => {
      calls += 1;
      if (!onlineUp) throw Object.assign(new Error('net'), {status: 503, code: 'network'});
      srv['sh_1:visual'] = body.change.visual;
      return {data: {version: 2}};
    },
  });
  cells.set('sh_1:visual', '离线改的');
  await cells.flush();
  assert.equal(calls, 1);
  // 8s, 16s, 30s, 30s, 30s -> still retrying!
  for (const expectMs of [8000, 16000, 30000, 30000, 30000]) {
    const entries = [...clock.timers.values()];
    assert.equal(entries.length, 1, `r3-5: expected 1 timer before ${expectMs}ms retry`);
    assert.equal(entries[0].ms, expectMs, `r3-5: expected ${expectMs}ms delay, got ${entries[0].ms}`);
    clock.fireAll(expectMs);
    await tick(20);
  }
  assert.equal(calls, 6, 'r3-5: expected 6 total attempts after 5 retries');
  assert.equal(cells.state('sh_1:visual')?.kind, 'retrying', 'r3-5: must keep retrying past 3 attempts');
  assert.equal(clock.timers.size, 1, 'r3-5: must still schedule another 30s timer');

  // Network comes back -> online event retries IMMEDIATELY without waiting for timer.
  onlineUp = true;
  fakeEvents.dispatch('online');
  await tick(20);
  assert.equal(calls, 7, 'r3-5: online event must retry immediately');
  assert.equal(srv['sh_1:visual'], '离线改的');
  assert.equal(cells.state('sh_1:visual'), null);
  assert.equal(clock.timers.size, 0, 'r3-5: timer must clear on success');

  // dispose() removes online listener.
  cells.dispose();
  assert.equal(listeners.get('online')?.size ?? 0, 0, 'r3-5: dispose must remove online listener');
});

if (r3Failures.length > 0) {
  throw new Error('R3_FAILURES:\n' + r3Failures.join('\n'));
}

console.log('CELLSAVE_OK');
"""

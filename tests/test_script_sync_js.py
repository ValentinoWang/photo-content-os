"""Unit and 2000-round fuzz tests for studio/static/ui/scriptsync.js via node."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SYNC_JS = ROOT / "studio/static/ui/scriptsync.js"


def _run_node(script: str, *, seed: str = "20261225", timeout: int = 120) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, FUZZ_SEED=seed)
    return subprocess.run(
        ["node", "--input-type=module", "-"],
        input=script,
        text=True,
        capture_output=True,
        cwd=ROOT,
        env=env,
        timeout=timeout,
    )


def test_scriptsync_unit_cases():
    assert SYNC_JS.exists(), "missing studio/static/ui/scriptsync.js"
    proc = _run_node(UNIT_JS, timeout=30)
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-2000:]}\nSTDERR:\n{proc.stderr[-2500:]}"
    assert "UNIT_OK" in proc.stdout


def test_scriptsync_r3_regressions():
    assert SYNC_JS.exists(), "missing studio/static/ui/scriptsync.js"
    proc = _run_node(R3_UNIT_JS, timeout=30)
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-2000:]}\nSTDERR:\n{proc.stderr[-2500:]}"
    assert "R3_UNIT_OK" in proc.stdout


def test_scriptsync_r4_regressions():
    assert SYNC_JS.exists(), "missing studio/static/ui/scriptsync.js"
    proc = _run_node(R4_UNIT_JS, timeout=30)
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-2000:]}\nSTDERR:\n{proc.stderr[-2500:]}"
    assert "R4_UNIT_OK" in proc.stdout


def test_scriptsync_fuzz_2000_rounds():
    seed = "20261225"
    proc = _run_node(FUZZ_JS, seed=seed, timeout=120)
    assert proc.returncode == 0, (
        f"fuzz failed (seed={seed}):\nSTDOUT:\n{proc.stdout[-2500:]}\nSTDERR:\n{proc.stderr[-2500:]}"
    )
    assert "FUZZ_OK rounds=2000" in proc.stdout


UNIT_JS = r"""
import assert from 'node:assert/strict';
import {
  ERROR_COPY,
  RETRY_DELAYS_MS,
  combineBoth,
  createScriptSync,
  errorMessageFor,
  mergeSegments,
  resolveAlias,
} from './studio/static/ui/scriptsync.js';

// 1) Error copy mapping
assert.equal(errorMessageFor({code: 'block_missing'}), '这一段已经不在了，你的字先留着');
assert.equal(errorMessageFor({code: 'block_clashed'}), '这一段两边都改过，先挑一句');
assert.equal(errorMessageFor({code: 'block_locked'}), '先点小锁解开');
assert.equal(errorMessageFor({code: 'empty_script'}), '至少留一段');
assert.equal(errorMessageFor({code: 'too_many_segments'}), '段数太多，分成两条稿子写');
assert.equal(errorMessageFor({code: 'desk_away'}), '还没拿到策划台那份稿子，连上再改');
assert.equal(errorMessageFor({code: 'unknown_code'}), '没存上，你的字还在原地');
assert.deepEqual(RETRY_DELAYS_MS, [8000, 16000, 30000]);
assert.equal(Object.keys(ERROR_COPY).length, 6);

// 2) Alias chain resolution
assert.equal(resolveAlias('new_1', {new_1: 'new_2', new_2: 'p_real'}), 'p_real');
assert.equal(resolveAlias('new_a', {new_a: 'new_b', new_b: 'new_a'}), 'new_b'); // cycle guard

// 3) Merge: renamed applies to segments & dropped, active segment defers untouched remote text,
//    touched missing segment gets fresh new_ id with was=null, untouched missing segment deleted.
let idSeq = 0;
const makeTempId = () => `new_gen_${++idSeq}`;
const state = {
  segments: [
    {id: 'sg_1', no: 1, text: '第一段', was: '第一段', locked: false, proposal: null},
    {id: 'sg_2', no: 2, text: '我改过的第二段', was: '第二段', locked: false, proposal: null},
    {id: 'sg_3', no: 3, text: '没碰过的第三段', was: '没碰过的第三段', locked: false, proposal: null},
    {id: 'new_local', no: 4, text: '新加的还没送', was: null, locked: false, proposal: null},
  ],
  dropped: new Map([['new_del', '旧字']]),
  clashes: [],
  deferredText: new Map(),
  attempted: new Map(),
};
const diff = mergeSegments(
  state,
  [
    {id: 'sg_1', no: 1, text: '别处改的第一段', locked: true, proposal: null},
    {id: 'p_del', no: 2, text: '旧字', locked: false, proposal: null}, // renamed from new_del -> must not re-add
    {id: 'sg_4', no: 3, text: '别处新加的', locked: false, proposal: null},
  ],
  {renamed: {new_del: 'p_del'}, activeId: 'sg_1', makeTempId},
);
assert.deepEqual(diff.removed, ['sg_3']);
assert.deepEqual(diff.added, ['sg_4']);
assert.equal(diff.rekeyed.length, 1);
assert.equal(diff.rekeyed[0].oldId, 'sg_2');
assert.ok(diff.rekeyed[0].newId.startsWith('new_gen_'));
const s1 = state.segments.find(s => s.id === 'sg_1');
assert.equal(s1.text, '第一段', 'active untouched segment defers text replacement');
assert.equal(s1.locked, true, 'locked always follows server');
assert.equal(state.deferredText.get('sg_1'), '别处改的第一段');
assert.ok(!state.segments.some(s => s.id === 'p_del'), 'dropped renamed segment must not come back');
const s2 = state.segments.find(s => s.id === diff.rekeyed[0].newId);
assert.equal(s2.text, '我改过的第二段');
assert.equal(s2.was, null);
assert.ok(state.segments.some(s => s.id === 'new_local'));
assert.ok(state.segments.some(s => s.id === 'sg_4'));

// 4) Empty new segment is skipped and subsequent new segment hangs on previous sent anchor
const calls = [];
const sync = createScriptSync({
  projectId: 'p1',
  run: async (op, args) => {
    calls.push({op, args});
    if (op === 'script.draft') {
      return {
        data: {
          version: 2,
          renamed: {new_b: 'p_b'},
          clashes: [],
          segments: [
            {id: 'sg_1', no: 1, text: '头', locked: false, proposal: null},
            {id: 'p_b', no: 2, text: '正文B', locked: false, proposal: null},
          ],
        },
      };
    }
    return {data: {version: 2, script: {segments: []}}};
  },
});
sync.loadInitial([{id: 'sg_1', no: 1, text: '头', locked: false, proposal: null}], {version: 1});
sync.insertSegmentAfter(0, {id: 'new_empty', text: '   '});
sync.insertSegmentAfter(1, {id: 'new_b', text: '正文B'});
const r1 = await sync.flush();
assert.equal(r1.ok, true);
assert.equal(calls.length, 1);
assert.deepEqual(calls[0].args.changes, [{after: 'sg_1', id: 'new_b', text: '正文B'}]);
assert.equal(sync.segments.find(s => s.id === 'p_b')?.was, '正文B');

// 5) Clashed segment skipped on subsequent saves while other segments save
const calls2 = [];
const sync2 = createScriptSync({
  projectId: 'p1',
  run: async (op, args) => {
    calls2.push({op, args});
    if (op === 'script.draft' && calls2.length === 1) {
      return {
        data: {
          version: 2,
          renamed: {},
          clashes: [{id: 'sg_1', no: 1, deskText: '那边1', hereText: '这边1', deskAt: '10:00', hereAt: '10:01'}],
          segments: [
            {id: 'sg_1', no: 1, text: '那边1', locked: false, proposal: null},
            {id: 'sg_2', no: 2, text: '原文2', locked: false, proposal: null},
          ],
        },
      };
    }
    if (op === 'script.draft') {
      return {
        data: {
          version: 3,
          renamed: {},
          clashes: [],
          segments: [
            {id: 'sg_1', no: 1, text: '那边1', locked: false, proposal: null},
            {id: 'sg_2', no: 2, text: '这边2', locked: false, proposal: null},
          ],
        },
      };
    }
    return {data: {}};
  },
});
sync2.loadInitial([
  {id: 'sg_1', no: 1, text: '原文1', locked: false, proposal: null},
  {id: 'sg_2', no: 2, text: '原文2', locked: false, proposal: null},
], {version: 1});
sync2.setSegmentText('sg_1', '这边1');
await sync2.flush();
assert.equal(sync2.clashes.length, 1);
sync2.setSegmentText('sg_2', '这边2');
await sync2.flush();
assert.deepEqual(calls2[1].args.changes, [{id: 'sg_2', text: '这边2', was: '原文2'}]);

// Resolve local clash with 'both', 'here', 'desk' and deleted (null)
const resBoth = sync2.resolveLocalClash('sg_1', 'both');
assert.equal(resBoth.needsSave, true);
assert.equal(sync2.segments[0].was, '那边1');
assert.equal(sync2.segments[0].text, '那边1 这边1');

// 6) In-flight new segment deleted before response -> added to dropped and deleted next pass
let resolveFirst;
const dropCalls = [];
const sync3 = createScriptSync({
  projectId: 'p1',
  run: async (op, args) => {
    dropCalls.push({op, args});
    if (dropCalls.length === 1) {
      return await new Promise(r => { resolveFirst = r; });
    }
    return {
      data: {
        version: 3,
        renamed: {},
        clashes: [],
        segments: [{id: 'sg_1', no: 1, text: '一', locked: false, proposal: null}],
      },
    };
  },
});
sync3.loadInitial([{id: 'sg_1', no: 1, text: '一', locked: false, proposal: null}], {version: 1});
sync3.insertSegmentAfter(0, {id: 'new_x', text: '临时'});
const pSave = sync3.flush();
sync3.removeSegment('new_x');
resolveFirst({
  data: {
    version: 2,
    renamed: {new_x: 'p_x'},
    clashes: [],
    segments: [
      {id: 'sg_1', no: 1, text: '一', locked: false, proposal: null},
      {id: 'p_x', no: 2, text: '临时', locked: false, proposal: null},
    ],
  },
});
await pSave;
assert.equal(dropCalls.length, 2, 'follow-up save must drop in-flight deleted new segment');
assert.deepEqual(dropCalls[1].args.changes, [{id: 'p_x', drop: true, was: '临时'}]);
assert.equal(sync3.segments.length, 1);

// 7) Failure -> backoff 8,16,30s, hint once per reason, read first on retry
const timers = [];
const hints = [];
let failMode = true;
const retryOps = [];
const sync4 = createScriptSync({
  projectId: 'p1',
  setTimer: (fn, ms) => { const t = {fn, ms, cleared: false}; timers.push(t); return t; },
  clearTimer: (t) => { if (t) t.cleared = true; },
  onHint: (msg, key) => hints.push({msg, key}),
  run: async (op, args) => {
    retryOps.push(op);
    if (failMode && op === 'script.draft') throw Object.assign(new Error('net'), {status: 503, code: 'desk_away'});
    if (op === 'script.show') {
      return {data: {version: 1, script: {segments: [{id: 'sg_1', no: 1, text: '一', locked: false, proposal: null}], renamed: {}}}};
    }
    return {data: {version: 2, renamed: {}, clashes: [], segments: [{id: 'sg_1', no: 1, text: '二', locked: false, proposal: null}]}};
  },
});
sync4.loadInitial([{id: 'sg_1', no: 1, text: '一', locked: false, proposal: null}], {version: 1});
sync4.setSegmentText('sg_1', '二');
sync4.clearTimers();
await sync4.flush();
assert.equal(sync4.unsaved, true);
assert.equal(hints.length, 1);
assert.equal(hints[0].msg, '还没拿到策划台那份稿子，连上再改');
assert.equal(timers.at(-1).ms, 8000);
await sync4.flush({readFirst: true});
assert.equal(hints.length, 1, 'same error reason hinted only once');
assert.equal(timers.at(-1).ms, 16000);
await sync4.flush({readFirst: true});
assert.equal(timers.at(-1).ms, 30000);
assert.equal(retryOps.filter(x => x === 'script.show').length, 2);
failMode = false;
await sync4.flush({readFirst: true});
assert.equal(sync4.unsaved, false);
assert.equal(sync4.segments[0].text, '二');

// 8) 409 -> read once, recompute, retry once; hint only if still 409
const hints409 = [];
const ops409 = [];
let conflictCount = 0;
const sync5 = createScriptSync({
  projectId: 'p1',
  onHint: (msg) => hints409.push(msg),
  run: async (op) => {
    ops409.push(op);
    if (op === 'script.show') {
      return {data: {version: 2, script: {segments: [{id: 'sg_1', no: 1, text: '一', locked: false, proposal: null}], renamed: {}}}};
    }
    conflictCount += 1;
    if (conflictCount <= 2) throw Object.assign(new Error('409'), {status: 409, code: 'block_clashed'});
    return {data: {version: 3, clashes: [], segments: []}};
  },
});
sync5.loadInitial([{id: 'sg_1', no: 1, text: '一', locked: false, proposal: null}], {version: 1});
sync5.setSegmentText('sg_1', '二');
const r409 = await sync5.flush();
assert.equal(r409.ok, false);
assert.deepEqual(ops409, ['script.draft', 'script.show', 'script.draft']);
assert.deepEqual(hints409, ['这一段两边都改过，先挑一句']);

// 9) Stale read guard using startedAt
let clock = 1000;
const sync6 = createScriptSync({
  projectId: 'p1',
  now: () => clock,
  run: async () => ({
    data: {
      version: 2,
      renamed: {},
      clashes: [],
      segments: [{id: 'sg_1', no: 1, text: '新', locked: false, proposal: null}],
    },
  }),
});
sync6.loadInitial([{id: 'sg_1', no: 1, text: '旧', locked: false, proposal: null}], {version: 1});
sync6.setSegmentText('sg_1', '新');
clock = 2000;
await sync6.flush();
const skipped = sync6.mergeServer([{id: 'sg_1', no: 1, text: '更旧', locked: false, proposal: null}], {startedAt: 1500});
assert.equal(skipped.skipped, true);
assert.equal(sync6.segments[0].text, '新');

// 10) moved pick puts currentText first on 'both'
assert.equal(combineBoth('现在的话。', 'AI的话。'), '现在的话。AI的话。');
const mvBoth = sync6.applyMovedPick({id: 'sg_1', baseText: '原', currentText: '现在的话。', text: 'AI的话。'}, 'both');
assert.deepEqual(mvBoth, {id: 'sg_1', text: '现在的话。AI的话。', was: '现在的话。'});
assert.equal(sync6.applyMovedPick({id: 'sg_1', baseText: '原', currentText: '现', text: 'AI'}, 'here'), null);

console.log('UNIT_OK');
"""

R3_UNIT_JS = r"""
import assert from 'node:assert/strict';
import {createScriptSync} from './studio/static/ui/scriptsync.js';

// R3-1: dispose waits for in-flight save and sends one final queued save without calling UI callbacks
{
  let resolveFirst;
  const sent = [];
  const callbacksAfterDispose = [];
  let isDisposed = false;
  const sync = createScriptSync({
    projectId: 'p1',
    setTimer: () => ({}),
    clearTimer: () => {},
    onStateChange: () => { if (isDisposed) callbacksAfterDispose.push('state'); },
    onHint: () => { if (isDisposed) callbacksAfterDispose.push('hint'); },
    onClashes: () => { if (isDisposed) callbacksAfterDispose.push('clashes'); },
    onVersion: () => { if (isDisposed) callbacksAfterDispose.push('version'); },
    onMerge: () => { if (isDisposed) callbacksAfterDispose.push('merge'); },
    run: async (op, args, opts) => {
      sent.push({op, args: structuredClone(args), opts});
      if (sent.length === 1) {
        return await new Promise(r => { resolveFirst = r; });
      }
      return {
        data: {
          version: 3,
          renamed: {},
          clashes: [],
          segments: [{id: 'sg_1', no: 1, text: '第二句', locked: false, proposal: null}],
        },
      };
    },
  });
  sync.loadInitial([{id: 'sg_1', no: 1, text: '原句', locked: false, proposal: null}], {version: 1});
  sync.setSegmentText('sg_1', '第一句');
  const p = sync.flush();
  sync.setSegmentText('sg_1', '第二句');
  void sync.flush(); // queues second save
  isDisposed = true;
  sync.dispose();
  resolveFirst({
    data: {
      version: 2,
      renamed: {},
      clashes: [],
      segments: [{id: 'sg_1', no: 1, text: '第一句', locked: false, proposal: null}],
    },
  });
  await p;
  assert.equal(sent.length, 2, 'dispose must send final queued save after in-flight returns');
  assert.equal(sent[1].args.changes[0].text, '第二句');
  assert.deepEqual(callbacksAfterDispose, [], 'must not touch UI/callbacks after dispose');
}

// R3-2: linked mode clashes strictly follow server & applySettled handles extra typing
{
  const sync = createScriptSync({
    projectId: 'p1',
    setTimer: () => ({}),
    clearTimer: () => {},
    run: async (op) => {
      if (op === 'script.draft') {
        return {
          data: {
            version: 2,
            renamed: {},
            link: {state: 'both_changed'},
            clashes: [{id: 'sg_1', no: 1, deskText: '策划台句', hereText: '这里句'}],
            segments: [{id: 'sg_1', no: 1, text: '策划台句', locked: false, proposal: null}],
          },
        };
      }
      return {data: {}};
    },
  });
  sync.loadInitial([{id: 'sg_1', no: 1, text: '原句', locked: false, proposal: null}], {version: 1, linkState: 'same'});
  sync.setSegmentText('sg_1', '这里句');
  await sync.flush();
  assert.equal(sync.clashes.length, 1);
  assert.equal(sync.clashes[0].source, 'server');

  // Empty server clashes clears it completely
  sync.mergeServer([{id: 'sg_1', no: 1, text: '策划台句', locked: false, proposal: null}], {
    version: 3, linkState: 'same', linkClashes: [], autoFlush: false,
  });
  assert.equal(sync.clashes.length, 0);

  // applySettled with extra typing while dialog open: keep='desk' follows desk; keep='here' re-sends extra typing
  sync.mergeClashes([{id: 'sg_1', no: 1, deskText: '策划台新句', hereText: '这里旧句'}], {replaceFromServer: true, source: 'server'});
  sync.setSegmentText('sg_1', '这里旧句补充');
  const d1 = sync.applySettled(
    {version: 4, renamed: {}, clashes: [], link: {state: 'same', clashes: []}, segments: [{id: 'sg_1', no: 1, text: '策划台新句', locked: false, proposal: null}]},
    {id: 'sg_1', keep: 'desk', shownHereText: '这里旧句', deskText: '策划台新句'},
  );
  assert.equal(d1.needsSave, false);
  assert.equal(sync.segments[0].text, '策划台新句');
  assert.equal(sync.segments[0].was, '策划台新句');

  sync.setSegmentText('sg_1', '这里旧句再改');
  const d2 = sync.applySettled(
    {version: 5, renamed: {}, clashes: [], link: {state: 'same', clashes: []}, segments: [{id: 'sg_1', no: 1, text: '这里旧句', locked: false, proposal: null}]},
    {id: 'sg_1', keep: 'here', shownHereText: '这里旧句', deskText: '策划台新句'},
  );
  assert.equal(d2.needsSave, true);
  assert.equal(sync.segments[0].was, '这里旧句');
  assert.equal(sync.segments[0].text, '这里旧句再改');

  // keep='both' with extra typing keeps both desk text and extra typing
  sync.setSegmentText('sg_1', '这里旧句再加');
  const d3 = sync.applySettled(
    {version: 6, renamed: {}, clashes: [], link: {state: 'same', clashes: []}, segments: [{id: 'sg_1', no: 1, text: '策划台新句 这里旧句', locked: false, proposal: null}]},
    {id: 'sg_1', keep: 'both', shownHereText: '这里旧句', deskText: '策划台新句'},
  );
  assert.equal(d3.needsSave, true);
  assert.equal(sync.segments[0].was, '策划台新句 这里旧句');
  assert.equal(sync.segments[0].text, '策划台新句 这里旧句再加');
}

// R3-3: dropped edit response -> next user flush reads first and updates `was` -> zero clash!
{
  let serverText = '原文';
  let dropOnce = true;
  const ops = [];
  const sync = createScriptSync({
    projectId: 'p1',
    setTimer: () => ({}),
    clearTimer: () => {},
    run: async (op, args) => {
      ops.push({op, args: structuredClone(args)});
      if (op === 'script.show') {
        return {data: {version: 2, script: {segments: [{id: 'sg_1', no: 1, text: serverText, locked: false, proposal: null}]}}};
      }
      if (op === 'script.draft') {
        const ch = args.changes[0];
        if (ch.was !== undefined && ch.was !== serverText) {
          throw Object.assign(new Error('self clash'), {status: 409, code: 'block_clashed'});
        }
        serverText = ch.text;
        if (dropOnce) {
          dropOnce = false;
          throw Object.assign(new Error('lost reply'), {status: 503, code: 'desk_away'});
        }
        return {data: {version: 3, renamed: {}, clashes: [], segments: [{id: 'sg_1', no: 1, text: serverText, locked: false, proposal: null}]}};
      }
      return {data: {}};
    },
  });
  sync.loadInitial([{id: 'sg_1', no: 1, text: '原文', locked: false, proposal: null}], {version: 1});
  sync.setSegmentText('sg_1', '第一次改');
  const r1 = await sync.flush();
  assert.equal(r1.ok, false);
  assert.equal(sync.lastSaveFailed, true);
  sync.setSegmentText('sg_1', '第二次改');
  const r2 = await sync.flush(); // NO explicit readFirst!
  assert.equal(r2.ok, true);
  assert.equal(ops.map(o => o.op).join(','), 'script.draft,script.show,script.draft');
  assert.equal(ops[2].args.changes[0].was, '第一次改');
  assert.equal(sync.clashes.length, 0);
}

// R3-4: locked dirty segment is skipped while other segments save; unlocking triggers auto flush
{
  const timers = [];
  const drafts = [];
  const sync = createScriptSync({
    projectId: 'p1',
    setTimer: (fn, ms) => { const t = {fn, ms}; timers.push(t); return t; },
    clearTimer: () => {},
    run: async (op, args) => {
      if (op === 'script.draft') {
        drafts.push(structuredClone(args.changes));
        return {
          data: {
            version: 2,
            renamed: {},
            clashes: [],
            segments: [
              {id: 'sg_1', no: 1, text: '原1', locked: true, proposal: null},
              {id: 'sg_2', no: 2, text: '新2', locked: false, proposal: null},
            ],
          },
        };
      }
      return {data: {}};
    },
  });
  sync.loadInitial([
    {id: 'sg_1', no: 1, text: '原1', locked: false, proposal: null},
    {id: 'sg_2', no: 2, text: '原2', locked: false, proposal: null},
  ], {version: 1});
  sync.setSegmentText('sg_1', '锁前改1');
  sync.setSegmentText('sg_2', '新2');
  sync.setSegmentLocked('sg_1', true);
  assert.equal(sync.hasLockedDirty(), true);
  await sync.flush();
  assert.deepEqual(drafts[0], [{id: 'sg_2', text: '新2', was: '原2'}]);
  assert.equal(sync.segments[0].text, '锁前改1');
  sync.clearTimers();
  timers.length = 0;
  // Server unlocks sg_1 -> mergeServer schedules immediate flush
  sync.mergeServer([
    {id: 'sg_1', no: 1, text: '原1', locked: false, proposal: null},
    {id: 'sg_2', no: 2, text: '新2', locked: false, proposal: null},
  ], {version: 3});
  assert.equal(timers.some(t => t.ms === 0), true, 'unlocking dirty segment must schedule save');
}

// R3-5: clashed segment (deleted on desk) is never used as `after` anchor
{
  const drafts = [];
  const sync = createScriptSync({
    projectId: 'p1',
    setTimer: () => ({}),
    clearTimer: () => {},
    run: async (op, args) => {
      drafts.push(structuredClone(args.changes));
      return {
        data: {
          version: 3,
          renamed: {new_c: 'p_c'},
          clashes: [{id: 'sg_2', no: 2, deskText: null, hereText: '这里2'}],
          segments: [
            {id: 'sg_1', no: 1, text: '段1', locked: false, proposal: null},
            {id: 'p_c', no: 2, text: '新段3', locked: false, proposal: null},
          ],
        },
      };
    },
  });
  sync.loadInitial([
    {id: 'sg_1', no: 1, text: '段1', locked: false, proposal: null},
    {id: 'sg_2', no: 2, text: '段2', locked: false, proposal: null},
  ], {version: 1, linkState: 'both_changed'});
  sync.mergeClashes([{id: 'sg_2', no: 2, deskText: null, hereText: '这里2'}], {replaceFromServer: true, source: 'server'});
  sync.insertSegmentAfter(1, {id: 'new_c', text: '新段3'});
  await sync.flush();
  assert.deepEqual(drafts[0], [{after: 'sg_1', id: 'new_c', text: '新段3'}]);
}

// R3-7: keepalive option forwarded to runner
{
  let seenOpts = null;
  const sync = createScriptSync({
    projectId: 'p1',
    setTimer: () => ({}),
    clearTimer: () => {},
    run: async (_op, _args, opts) => {
      seenOpts = opts;
      return {data: {version: 2, clashes: [], renamed: {}, segments: [{id: 'sg_1', no: 1, text: '改', locked: false, proposal: null}]}};
    },
  });
  sync.loadInitial([{id: 'sg_1', no: 1, text: '原', locked: false, proposal: null}], {version: 1});
  sync.setSegmentText('sg_1', '改');
  await sync.flush({keepalive: true});
  assert.deepEqual(seenOpts, {keepalive: true});
}

// R3-9: non-retryable error records lastError with retryable=false and blocks auto-flush loop
{
  const timers = [];
  const sync = createScriptSync({
    projectId: 'p1',
    setTimer: (fn, ms) => { const t = {fn, ms}; timers.push(t); return t; },
    clearTimer: () => {},
    run: async () => {
      throw Object.assign(new Error('too many'), {status: 422, code: 'too_many_segments'});
    },
  });
  sync.loadInitial([{id: 'sg_1', no: 1, text: '原', locked: false, proposal: null}], {version: 1});
  sync.setSegmentText('sg_1', '改');
  const r = await sync.flush();
  assert.equal(r.ok, false);
  assert.equal(sync.retrying, false);
  assert.equal(sync.lastError?.code, 'too_many_segments');
  assert.equal(sync.lastError?.retryable, false);
  assert.equal(sync.lastError?.message, '段数太多，分成两条稿子写');
  timers.length = 0;
  sync.mergeServer([{id: 'sg_1', no: 1, text: '原', locked: false, proposal: null}], {version: 2});
  assert.equal(timers.length, 0, 'non-retryable error must not trigger auto-flush loop on merge');
}

console.log('R3_UNIT_OK');
"""

R4_UNIT_JS = r"""
import assert from 'node:assert/strict';
import {createScriptSync} from './studio/static/ui/scriptsync.js';

// R4-1a: seed=20261227 round=20 local_only — lost reply before edit & page reopen must not self-clash
{
  let srvText = '初';
  let srvVer = 1;
  let dropReply = true;
  const makeRunner = () => async (op, args) => {
    if (op === 'script.show') {
      return {data: {version: srvVer, link: {state: 'local_only', clashes: []}, script: {segments: [{id: 'sg_1', no: 1, text: srvText, locked: false, proposal: null}]}}};
    }
    if (op === 'script.draft') {
      const ch = args.changes[0];
      assert.equal(ch.was, srvText, `must not self-clash: sent was=${JSON.stringify(ch.was)}, srv=${JSON.stringify(srvText)}`);
      srvText = ch.text;
      srvVer += 1;
      if (dropReply) {
        dropReply = false;
        throw Object.assign(new Error('lost reply'), {status: 503, code: 'desk_away'});
      }
      return {data: {version: srvVer, clashes: [], renamed: {}, segments: [{id: 'sg_1', no: 1, text: srvText, locked: false, proposal: null}]}};
    }
    throw new Error(`unexpected ${op}`);
  };

  let sync = createScriptSync({
    projectId: 'p_r4_1a',
    setTimer: () => ({}),
    clearTimer: () => {},
    run: makeRunner(),
  });
  sync.loadInitial([{id: 'sg_1', no: 1, text: '初', locked: false, proposal: null}], {version: 1, linkState: 'local_only'});
  sync.setSegmentText('sg_1', '左');
  const r1 = await sync.flush();
  assert.equal(r1.ok, false);
  assert.equal(srvText, '左');
  sync.setSegmentText('sg_1', '我');
  const draft = sync.serializeDraft();
  assert.ok(draft, 'draft must be serialized');
  sync.dispose();

  sync = createScriptSync({
    projectId: 'p_r4_1a',
    setTimer: () => ({}),
    clearTimer: () => {},
    run: makeRunner(),
  });
  sync.restoreDraft(draft, {serverVersion: draft.baseVersion});
  // Direct attempted-set assertion (no readFirst needed when server already has '左')
  sync.mergeServer([{id: 'sg_1', no: 1, text: '左', locked: false, proposal: null}], {version: 2, autoFlush: false});
  assert.equal(sync.segments[0].was, '左', 'server text in attempted set must advance was');
  assert.equal(sync.segments[0].text, '我');
  // Real reopen waits for dispose's final save via sync.read()
  await sync.read();
  assert.equal(sync.segments[0].text, '我');
  assert.equal(sync.segments[0].was, '我');
  assert.equal(sync.clashes.length, 0);
  assert.equal(srvText, '我');
}

// R4-1b: multiple dropped replies AND in-flight edit preserved across serializeDraft/restoreDraft
{
  let srvText = '初';
  let srvVer = 1;
  let resolveInFlight;
  const inFlightStarted = new Promise(res => { resolveInFlight = res; });
  let releaseInFlight;
  const gate = new Promise(res => { releaseInFlight = res; });
  let callCount = 0;

  const sync1 = createScriptSync({
    projectId: 'p_r4_1b',
    setTimer: () => ({}),
    clearTimer: () => {},
    run: async (op, args) => {
      if (op === 'script.draft') {
        callCount += 1;
        const ch = args.changes[0];
        if (callCount === 1) {
          srvText = ch.text; // '甲' landed, reply lost
          srvVer += 1;
          throw Object.assign(new Error('lost 1'), {status: 503, code: 'desk_away'});
        }
        // call 2 ('乙') stays in flight while user leaves page
        resolveInFlight();
        await gate;
        srvText = ch.text;
        srvVer += 1;
        throw Object.assign(new Error('lost 2'), {status: 503, code: 'desk_away'});
      }
      return {data: {version: srvVer, link: {state: 'local_only', clashes: []}, script: {segments: [{id: 'sg_1', no: 1, text: srvText, locked: false, proposal: null}]}}};
    },
  });
  sync1.loadInitial([{id: 'sg_1', no: 1, text: '初', locked: false, proposal: null}], {version: 1, linkState: 'local_only'});
  sync1.setSegmentText('sg_1', '甲');
  await sync1.flush();
  sync1.setSegmentText('sg_1', '乙');
  const p2 = sync1.flush();
  await inFlightStarted;
  // Serialize while '乙' is still in flight; '甲' was already attempted earlier.
  const draft = sync1.serializeDraft();
  assert.ok(draft);
  releaseInFlight();
  await p2;

  const sync2 = createScriptSync({
    projectId: 'p_r4_1b',
    setTimer: () => ({}),
    clearTimer: () => {},
    run: async () => ({data: {version: srvVer, clashes: [], segments: [{id: 'sg_1', no: 1, text: srvText, locked: false, proposal: null}]}}),
  });
  sync2.restoreDraft(draft, {serverVersion: draft.baseVersion});
  sync2.mergeServer([{id: 'sg_1', no: 1, text: '乙', locked: false, proposal: null}], {version: srvVer, autoFlush: false});
  assert.equal(sync2.segments[0].was, '乙', 'in-flight attempted text must be carried in draft');
  assert.equal(sync2.segments[0].text, '乙');
  // Re-test with server holding earlier '甲' while local moved to '丙'
  const sync3 = createScriptSync({
    projectId: 'p_r4_1b_early',
    setTimer: () => ({}),
    clearTimer: () => {},
    run: async () => ({data: {version: 2, clashes: [], segments: []}}),
  });
  sync3.restoreDraft(draft, {serverVersion: 1});
  sync3.setSegmentText('sg_1', '丙');
  sync3.mergeServer([{id: 'sg_1', no: 1, text: '甲', locked: false, proposal: null}], {version: 2, autoFlush: false});
  assert.equal(sync3.segments[0].was, '甲', 'earlier attempted text in set must also advance was');
  assert.equal(sync3.segments[0].text, '丙');
}

// R4-2a: new createScriptSync for same projectId waits for previous page's in-flight save before read and flush
{
  const events = [];
  let releaseOld;
  const oldGate = new Promise(res => { releaseOld = res; });
  const sync1 = createScriptSync({
    projectId: 'p_r4_2a',
    setTimer: () => ({}),
    clearTimer: () => {},
    run: async (op, args) => {
      events.push(`s1:${op}:${args.changes[0].text}`);
      await oldGate;
      return {data: {version: 2, clashes: [], renamed: {}, segments: [{id: 'sg_1', no: 1, text: '旧页改', locked: false, proposal: null}]}};
    },
  });
  sync1.loadInitial([{id: 'sg_1', no: 1, text: '初', locked: false, proposal: null}], {version: 1});
  sync1.setSegmentText('sg_1', '旧页改');
  sync1.dispose(); // starts final save in flight

  const sync2 = createScriptSync({
    projectId: 'p_r4_2a',
    setTimer: () => ({}),
    clearTimer: () => {},
    run: async (op) => {
      events.push(`s2:${op}`);
      if (op === 'script.show') {
        return {data: {version: 2, link: {state: 'local_only', clashes: []}, script: {segments: [{id: 'sg_1', no: 1, text: '旧页改', locked: false, proposal: null}]}}};
      }
      return {data: {version: 3, clashes: [], renamed: {}, segments: [{id: 'sg_1', no: 1, text: '新页改', locked: false, proposal: null}]}};
    },
  });
  sync2.loadInitial([{id: 'sg_1', no: 1, text: '旧页改', locked: false, proposal: null}], {version: 2});
  sync2.setSegmentText('sg_1', '新页改');
  const readPromise = sync2.read();
  const flushPromise = sync2.flush();
  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(events, ['s1:script.draft:旧页改'], 'new instance must wait for prior in-flight save before read/flush');
  releaseOld();
  await readPromise;
  await flushPromise;
  assert.equal(events[0], 's1:script.draft:旧页改');
  assert.ok(events.includes('s2:script.show'));
  assert.ok(events.includes('s2:script.draft'));
}

// R4-2b: if prior save never finishes within 10s, new instance proceeds and reads once first
{
  const timers = [];
  const events = [];
  let neverResolve;
  const sync1 = createScriptSync({
    projectId: 'p_r4_2b',
    setTimer: (fn, ms) => { const t = {fn, ms, cleared: false}; timers.push(t); return t; },
    clearTimer: (t) => { if (t) t.cleared = true; },
    run: async () => {
      events.push('s1:draft');
      await new Promise(res => { neverResolve = res; });
      return {data: {version: 2, clashes: [], segments: []}};
    },
  });
  sync1.loadInitial([{id: 'sg_1', no: 1, text: '初', locked: false, proposal: null}], {version: 1});
  sync1.setSegmentText('sg_1', '卡住');
  sync1.dispose();

  const s2Timers = [];
  const sync2 = createScriptSync({
    projectId: 'p_r4_2b',
    setTimer: (fn, ms) => { const t = {fn, ms, cleared: false}; s2Timers.push(t); return t; },
    clearTimer: (t) => { if (t) t.cleared = true; },
    run: async (op) => {
      events.push(`s2:${op}`);
      if (op === 'script.show') {
        return {data: {version: 1, link: {state: 'local_only', clashes: []}, script: {segments: [{id: 'sg_1', no: 1, text: '初', locked: false, proposal: null}]}}};
      }
      return {data: {version: 2, clashes: [], renamed: {}, segments: [{id: 'sg_1', no: 1, text: '新页', locked: false, proposal: null}]}};
    },
  });
  sync2.loadInitial([{id: 'sg_1', no: 1, text: '初', locked: false, proposal: null}], {version: 1});
  sync2.setSegmentText('sg_1', '新页');
  const fp = sync2.flush();
  await Promise.resolve();
  await Promise.resolve();
  const waitTimer = s2Timers.find(t => t.ms === 10000);
  assert.ok(waitTimer, 'must schedule 10s max wait timer for prior save');
  assert.deepEqual(events, ['s1:draft']);
  waitTimer.fn(); // simulate 10s elapsed
  await fp;
  assert.deepEqual(events, ['s1:draft', 's2:script.show', 's2:script.draft'], 'after 10s timeout, must read once then save');
  neverResolve?.();
}

// R4-3: local_only stale clash refreshes deskText on server merge so picking does not clash a second time
{
  let srvText = '别窗-10';
  let srvVer = 3;
  const sync = createScriptSync({
    projectId: 'p_r4_3',
    setTimer: () => ({}),
    clearTimer: () => {},
    run: async (op, args) => {
      if (op === 'script.show') {
        return {data: {version: srvVer, link: {state: 'local_only', clashes: []}, script: {segments: [{id: 'b1', no: 1, text: srvText, locked: false, proposal: null}]}}};
      }
      const ch = args.changes[0];
      assert.equal(ch.was, srvText, `must send fresh deskText as was, got ${ch.was} vs ${srvText}`);
      srvText = ch.text;
      srvVer += 1;
      return {data: {version: srvVer, clashes: [], renamed: {}, segments: [{id: 'b1', no: 1, text: srvText, locked: false, proposal: null}]}};
    },
  });
  sync.loadInitial([{id: 'b1', no: 1, text: '初', locked: false, proposal: null}], {version: 1, linkState: 'local_only'});
  sync.setSegmentText('b1', '左-0');
  sync.mergeClashes([{id: 'b1', no: 1, deskText: '别窗-4', hereText: '左-0', reason: 'changed'}], {source: 'local'});
  sync.mergeServer([{id: 'b1', no: 1, text: '别窗-10', locked: false, proposal: null}], {version: 3, autoFlush: false});
  assert.equal(sync.clashes[0].deskText, '别窗-10', 'local clash deskText must refresh to latest server text');
  const res = sync.resolveLocalClash('b1', 'both');
  assert.equal(res.needsSave, true);
  assert.equal(sync.segments[0].was, '别窗-10');
  const fr = await sync.flush();
  assert.equal(fr.ok, true);
  assert.equal(sync.clashes.length, 0);
  assert.equal(srvText, '别窗-10 左-0');
}

// S24: concurrent delete leaving zero segments restores server surviving segments instead of empty_script deadlock
{
  const sync = createScriptSync({
    projectId: 'p_empty_race',
    setTimer: () => ({}),
    clearTimer: () => {},
    run: async () => ({data: {version: 2, segments: [{no: 1, id: 'p2', text: '初8-1', locked: false}]}}),
  });
  sync.loadInitial([
    {no: 1, id: 'p1', text: '初8-0', locked: false},
    {no: 2, id: 'p2', text: '初8-1', locked: false},
  ], {version: 1, linkState: 'same'});
  sync.removeSegment('p2');
  sync.mergeServer(
    [{no: 1, id: 'p2', text: '初8-1', locked: false}],
    {version: 2, linkState: 'same', autoFlush: false},
  );
  assert.deepEqual(sync.segments.map(s => [s.id, s.text]), [['p2', '初8-1']]);
  assert.equal(sync.dropped.size, 0);
  assert.equal(sync.hasUnsavedChanges(), false);
}

console.log('R4_UNIT_OK');
"""

FUZZ_JS = r"""
import assert from 'node:assert/strict';
import {createScriptSync} from './studio/static/ui/scriptsync.js';

const SEED = Number(process.env.FUZZ_SEED || 20261225);
const ROUNDS = 2000;

function makeRng(seed) {
  let s = seed >>> 0;
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 0x100000000;
  };
}

class FakeServer {
  constructor() {
    this.version = 1;
    this.segments = [];
    this.aliases = {};
    this.clashes = [];
    this.nextReal = 1;
    this.clock = 1;
  }

  seed(texts) {
    this.version = 1;
    this.segments = texts.map((t, i) => ({
      id: `p_init_${i + 1}`,
      no: i + 1,
      text: t,
      locked: false,
      proposal: null,
    }));
    this.aliases = {};
    this.clashes = [];
  }

  resolve(id) {
    let cur = id;
    const seen = new Set([cur]);
    while (this.aliases[cur]) {
      cur = this.aliases[cur];
      if (seen.has(cur)) break;
      seen.add(cur);
    }
    return cur;
  }

  snapshot() {
    return {
      version: this.version,
      script: {
        segments: this.segments.map((s, i) => ({...s, no: i + 1})),
        renamed: {...this.aliases},
      },
      renamed: {...this.aliases},
      link: {
        state: 'local_only',
        clashes: this.clashes.map(c => ({...c})),
      },
    };
  }

  renumber() {
    this.segments.forEach((s, i) => { s.no = i + 1; });
  }

  applyDraft(changes) {
    const clashes = [];
    const saved = [];
    const localAliases = {};
    const draftSegs = this.segments.map(s => ({...s}));
    const draftAliases = {...this.aliases};
    const clashIds = new Set(this.clashes.map(c => c.id));
    const batchNewIds = new Set();
    let nextReal = this.nextReal;

    const resolveWith = (id) => {
      let cur = id;
      const seen = new Set([cur]);
      while (draftAliases[cur]) {
        cur = draftAliases[cur];
        if (seen.has(cur)) break;
        seen.add(cur);
      }
      return cur;
    };

    for (const ch of changes) {
      if (ch.drop) {
        const rid = resolveWith(ch.id);
        if (clashIds.has(rid)) {
          throw Object.assign(new Error('clashed'), {status: 409, code: 'block_clashed'});
        }
        const idx = draftSegs.findIndex(s => s.id === rid);
        if (idx < 0) continue;
        const cur = draftSegs[idx];
        if (cur.locked) {
          throw Object.assign(new Error('locked'), {status: 409, code: 'block_locked'});
        }
        if (ch.was !== undefined && ch.was !== null && cur.text !== ch.was) {
          clashes.push({
            id: rid,
            no: idx + 1,
            deskText: cur.text,
            hereText: null,
            deskAt: '12:00',
            hereAt: '12:01',
          });
          continue;
        }
        if (draftSegs.length <= 1) {
          throw Object.assign(new Error('empty'), {status: 422, code: 'empty_script'});
        }
        draftSegs.splice(idx, 1);
        saved.push(rid);
        continue;
      }

      if (ch.after !== undefined) {
        const txt = String(ch.text ?? '');
        if (txt.trim() === '') continue; // empty new segment not saved
        const rawId = ch.id;
        const rid = resolveWith(rawId);
        if (clashIds.has(rid)) {
          throw Object.assign(new Error('clashed'), {status: 409, code: 'block_clashed'});
        }
        const existingIdx = draftSegs.findIndex(s => s.id === rid);
        if (existingIdx >= 0) {
          if (draftSegs[existingIdx].locked) {
            throw Object.assign(new Error('locked'), {status: 409, code: 'block_locked'});
          }
          // Re-submitted new segment -> update in place, never duplicate!
          draftSegs[existingIdx].text = txt;
          saved.push(rid);
          if (rawId !== rid) localAliases[rawId] = rid;
          batchNewIds.add(rawId);
          continue;
        }
        const anchorId = ch.after ? resolveWith(ch.after) : '';
        if (anchorId && !draftSegs.some(s => s.id === anchorId) && !batchNewIds.has(anchorId)) {
          if (clashIds.has(anchorId)) {
            throw Object.assign(new Error('after clashed'), {status: 409, code: 'block_clashed'});
          }
          throw Object.assign(new Error('after missing'), {status: 409, code: 'block_missing'});
        }
        const realId = `p_${nextReal++}`;
        draftAliases[rawId] = realId;
        localAliases[rawId] = realId;
        const anchorIdx = anchorId ? draftSegs.findIndex(s => s.id === anchorId) : -1;
        const insertAt = anchorIdx >= 0 ? anchorIdx + 1 : 0;
        draftSegs.splice(insertAt, 0, {
          id: realId,
          no: insertAt + 1,
          text: txt,
          locked: false,
          proposal: null,
        });
        batchNewIds.add(rawId);
        batchNewIds.add(realId);
        saved.push(realId);
        continue;
      }

      const rid = resolveWith(ch.id);
      if (clashIds.has(rid)) {
        throw Object.assign(new Error('clashed'), {status: 409, code: 'block_clashed'});
      }
      const idx = draftSegs.findIndex(s => s.id === rid);
      const txt = String(ch.text ?? '');
      if (idx < 0) {
        if (txt.trim() !== '') {
          clashes.push({
            id: rid,
            no: 1,
            deskText: null,
            hereText: txt,
            deskAt: '12:00',
            hereAt: '12:01',
          });
        }
        continue;
      }
      const cur = draftSegs[idx];
      if (cur.locked) {
        throw Object.assign(new Error('locked'), {status: 409, code: 'block_locked'});
      }
      if (txt === cur.text) {
        saved.push(rid);
        continue;
      }
      if (ch.was !== undefined && ch.was !== null && cur.text !== ch.was) {
        clashes.push({
          id: rid,
          no: idx + 1,
          deskText: cur.text,
          hereText: txt.trim() === '' ? null : txt,
          deskAt: '12:00',
          hereAt: '12:01',
        });
        continue;
      }
      if (txt.trim() === '') {
        if (draftSegs.length <= 1) {
          throw Object.assign(new Error('empty'), {status: 422, code: 'empty_script'});
        }
        draftSegs.splice(idx, 1);
      } else {
        cur.text = txt;
      }
      saved.push(rid);
    }

    this.segments = draftSegs;
    this.aliases = draftAliases;
    this.nextReal = nextReal;
    this.version += 1;
    this.renumber();
    return {
      version: this.version,
      saved,
      clashes,
      renamed: {...this.aliases, ...localAliases},
      segments: this.segments.map((s, i) => ({...s, no: i + 1})),
    };
  }

  otherWindowMutate(rng) {
    const pick = rng();
    if (pick < 0.45 && this.segments.length > 0) {
      const idx = Math.floor(rng() * this.segments.length);
      this.segments[idx].text = `别处-${this.clock++}-${idx}`;
    } else if (pick < 0.78 && this.segments.length < 8) {
      const realId = `p_other_${this.nextReal++}`;
      const at = Math.floor(rng() * (this.segments.length + 1));
      this.segments.splice(at, 0, {
        id: realId,
        no: at + 1,
        text: `别处新-${this.clock++}`,
        locked: false,
        proposal: null,
      });
    } else if (this.segments.length > 1) {
      const idx = Math.floor(rng() * this.segments.length);
      this.segments.splice(idx, 1);
    }
    this.version += 1;
    this.renumber();
  }
}

for (let round = 0; round < ROUNDS; round += 1) {
  const rng = makeRng(SEED + round * 7919);
  const srv = new FakeServer();
  const initCount = 1 + Math.floor(rng() * 4);
  srv.seed(Array.from({length: initCount}, (_, i) => `初${round}-${i}`));

  let clock = 100;
  let seq = 0;
  const userLastTyped = new Map(); // id -> last non-empty text
  const pendingReads = [];

  const run = async (op, args) => {
    const dropRoll = rng();
    const delayMs = Math.floor(rng() * 5);
    if (op === 'script.show') {
      const snap = srv.snapshot();
      await new Promise(r => setTimeout(r, 0));
      if (dropRoll < 0.15) throw Object.assign(new Error('read drop'), {status: 503, code: 'desk_away'});
      return {data: snap};
    }
    if (op === 'script.draft') {
      // Simulate random network drop before or AFTER server applies write
      if (dropRoll < 0.15) {
        throw Object.assign(new Error('drop before'), {status: 503, code: 'desk_away'});
      }
      const res = srv.applyDraft(args.changes);
      if (dropRoll < 0.30) {
        // Server DID apply, response dropped!
        throw Object.assign(new Error('drop after'), {status: 503, code: 'desk_away'});
      }
      if (delayMs > 2) await new Promise(r => setTimeout(r, 0));
      return {data: res};
    }
    return {data: {}};
  };

  const sync = createScriptSync({
    projectId: 'fuzz',
    now: () => ++clock,
    makeTempId: () => `new_f_${round}_${++seq}`,
    setTimer: () => ({}),
    clearTimer: () => {},
    run,
  });

  const initSnap = srv.snapshot();
  sync.loadInitial(initSnap.script.segments, {version: initSnap.version, renamed: initSnap.renamed});

  const steps = 4 + Math.floor(rng() * 8);
  let activeId = null;

  for (let st = 0; st < steps; st += 1) {
    const act = rng();
    if (act < 0.28 && sync.segments.length > 0) {
      // User edits a segment
      const idx = Math.floor(rng() * sync.segments.length);
      const seg = sync.segments[idx];
      const text = `我-${round}-${st}-${idx}`;
      activeId = seg.id;
      sync.setSegmentText(seg.id, text);
      userLastTyped.set(seg.id, text);
    } else if (act < 0.46 && sync.segments.length > 0 && sync.segments.length < 8) {
      // User splits a segment
      const idx = Math.floor(rng() * sync.segments.length);
      const seg = sync.segments[idx];
      const left = `左-${round}-${st}`;
      const right = `右-${round}-${st}`;
      sync.setSegmentText(seg.id, left);
      userLastTyped.set(seg.id, left);
      const created = sync.insertSegmentAfter(idx, {text: right});
      userLastTyped.set(created.id, right);
      activeId = created.id;
    } else if (act < 0.58 && sync.segments.length > 1) {
      // User merges segment with previous
      const idx = 1 + Math.floor(rng() * (sync.segments.length - 1));
      const removedId = sync.segments[idx].id;
      const res = sync.mergeWithPrev(idx);
      if (res) {
        userLastTyped.delete(removedId);
        userLastTyped.set(res.prev.id, res.prev.text);
        activeId = res.prev.id;
      }
    } else if (act < 0.66 && sync.segments.length > 1) {
      // User clears a segment (removes on blur)
      const idx = Math.floor(rng() * sync.segments.length);
      const removed = sync.removeSegment(sync.segments[idx].id);
      if (removed) userLastTyped.delete(removed.id);
      activeId = null;
    } else if (act < 0.80) {
      // Other window mutates server
      srv.otherWindowMutate(rng);
    } else if (act < 0.90) {
      // Trigger async read (may arrive later out of order!)
      pendingReads.push({startedAt: ++clock, snap: srv.snapshot()});
    } else {
      // Attempt save
      void sync.flush();
    }

    // Occasionally deliver a stale out-of-order read
    if (pendingReads.length && rng() < 0.5) {
      const rIdx = Math.floor(rng() * pendingReads.length);
      const rd = pendingReads.splice(rIdx, 1)[0];
      sync.mergeServer(rd.snap.script.segments, {
        version: rd.snap.version,
        renamed: rd.snap.renamed,
        activeId,
        startedAt: rd.startedAt,
      });
    }
  }

  // User leaves active segment and stops. Drain with reliable network.
  activeId = null;
  const reliableRun = async (op, args) => {
    if (op === 'script.show') return {data: srv.snapshot()};
    if (op === 'script.draft') return {data: srv.applyDraft(args.changes)};
    return {data: {}};
  };

  // Wait for any in-flight unreliable save to finish
  for (let i = 0; i < 6 && sync.inFlight; i += 1) {
    await new Promise(r => setTimeout(r, 1));
  }

  // Track unsaved sentences user still holds locally right after stopping (not yet resolved by clash picker).
  const userKeptBeforeSettle = new Set();
  for (const s of sync.segments) {
    if (s.text !== s.was && s.text.trim() !== '') {
      userKeptBeforeSettle.add(s.text);
    }
  }
  const clashTextsSeen = new Set();
  const droppedByDeskChoice = new Set();

  // Deliver remaining recovery reads & flush until settled
  for (let settleTry = 0; settleTry < 10; settleTry += 1) {
    await sync.flush({runOverride: reliableRun, readFirst: true});
    for (const cl of sync.clashes) {
      if (cl.hereText != null) clashTextsSeen.add(cl.hereText);
    }
    if (sync.clashes.length > 0) {
      const cl = sync.clashes[0];
      const keep = rng() < 0.5 ? 'desk' : 'here';
      if (keep === 'desk' && cl.hereText != null) droppedByDeskChoice.add(cl.hereText);
      sync.resolveLocalClash(cl.id, keep);
      continue;
    }
    if (!sync.hasUnsavedChanges()) break;
  }

  // Final authoritative read
  const finalSnap = srv.snapshot();
  sync.mergeServer(finalSnap.script.segments, {
    version: finalSnap.version,
    renamed: finalSnap.renamed,
    activeId: null,
    startedAt: ++clock,
  });

  // Invariant 1: No duplicate segment IDs on either side
  const pageIds = sync.segments.map(s => s.id);
  const srvIds = srv.segments.map(s => s.id);
  assert.equal(new Set(pageIds).size, pageIds.length, `round ${round}: duplicate page ids ${JSON.stringify(pageIds)}`);
  assert.equal(new Set(srvIds).size, srvIds.length, `round ${round}: duplicate server ids ${JSON.stringify(srvIds)}`);

  // Invariant 2: Page and server match character-for-character (text and order)
  assert.deepEqual(
    sync.segments.map(s => s.text),
    srv.segments.map(s => s.text),
    `round ${round}: text mismatch\npage=${JSON.stringify(sync.segments)}\nsrv=${JSON.stringify(srv.segments)}`,
  );

  // Invariant 3: Every sentence the user still held when stopping is either in the script,
  // was reported in clashes (hereText), or explicitly discarded by choosing 'desk'
  const finalTexts = new Set(srv.segments.map(s => s.text));
  for (const txt of userKeptBeforeSettle) {
    assert.ok(
      finalTexts.has(txt) || clashTextsSeen.has(txt) || droppedByDeskChoice.has(txt),
      `round ${round}: user sentence lost: "${txt}"\nfinal=${JSON.stringify([...finalTexts])}\nclashes=${JSON.stringify([...clashTextsSeen])}`,
    );
  }
  assert.equal(sync.clashes.length, 0, `round ${round}: unresolved clashes left`);
}

console.log(`FUZZ_OK rounds=${ROUNDS} seed=${SEED}`);
"""

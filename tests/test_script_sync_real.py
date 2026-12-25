"""End-to-end randomized sync tests: real Studio HTTP server + real scriptsync.js + _InMemoryDeskPort."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import random
import subprocess
import threading
import uuid

from scripts.atomic_write import write_text_atomic
from scripts.bridge.openclaw_product_contract import video_digest
from studio.constants import RUN_RECORD_SCHEMA
from studio.desk.sessions import issue_session
from studio.direct import handoff_contract
from studio.project_store import ProjectStore
from studio.script_sheet import desk_port as dp
from studio.script_sheet import desk_sheet, service
from studio.server import StudioApplication
from tests.test_script_sync_server import _InMemoryDeskPort

ROOT = Path(__file__).resolve().parents[1]


class _RoutingDeskPort:
    """Routes DeskPort calls to per-work _InMemoryDeskPort instances."""

    def __init__(self) -> None:
        self.ports: dict[str, _InMemoryDeskPort] = {}
        self.lock = threading.Lock()

    def register(self, work_id: str, port: _InMemoryDeskPort) -> None:
        with self.lock:
            self.ports[work_id] = port

    def get(self, work_id: str) -> _InMemoryDeskPort:
        with self.lock:
            return self.ports[work_id]

    def show(self, work_id: str, *, version: int | None = None):
        return self.get(work_id).show(work_id, version=version)

    def save(self, work_id: str, base_version: int, edits):
        return self.get(work_id).save(work_id, base_version, edits)


def _create_local_project(store: ProjectStore, seed_texts: list[str]) -> str:
    project = store.create_project(title="真服务本地随机测试", platform="抖音")
    pid = project["id"]
    store.save_blocks(
        pid,
        "script",
        [{"id": "b1", "title": "正文", "body": "\n".join(seed_texts), "locked": False}],
        base_version=project["documents"]["script"]["version"],
        actor="user",
        reason="seed",
    )
    return pid


def _create_linked_project(
    store: ProjectStore,
    media_root: Path,
    router: _RoutingDeskPort,
    seed_texts: list[str],
) -> tuple[str, str]:
    work_id = f"w_real_{uuid.uuid4().hex[:8]}"
    job_id = f"job-{uuid.uuid4().hex[:10]}"
    ws = media_root / "pieces" / f"ws-{work_id}"
    ws.mkdir(parents=True, exist_ok=True)
    project = store.create_project(title="真服务策划台随机测试", platform="抖音", local_workspace=str(ws))
    pid = project["id"]
    rev = project["revision"]

    mx_identity = {
        "job_id": job_id,
        "work_id": work_id,
        "work_revision": 1,
        "project_id": pid,
        "project_revision": rev,
        "catalog_digest": "cat-real",
        "confirmation_ref": "conf-real",
    }
    mx_payload = {"identity": mx_identity, "scope": "test"}
    digest = video_digest(mx_payload)
    mx = {**mx_payload, "handoff_digest": digest}

    descriptor = {
        "scope": "video_handoff_v1",
        "binding_id": f"bind-{work_id}",
        "binding_generation": 1,
        "identity": {
            "jobId": job_id,
            "publicVariantId": work_id,
            "workRevision": 1,
            "photoProjectId": pid,
            "photoProjectRevision": rev,
            "catalogDigest": "cat-real",
            "confirmationRef": "conf-real",
        },
        "mxHandoff": mx,
        "shots": [
            {
                "shot": {"shotId": "s1", "startSeconds": 0.0, "endSeconds": 2.0},
                "dialogue": seed_texts[0],
                "subtitle": seed_texts[0],
                "camera": "近景",
                "audio": "原声",
                "visual": {"text": "画面"},
            },
        ],
    }
    write_text_atomic(ws / "video-inputs" / job_id / "video.json", json.dumps(descriptor, ensure_ascii=False))

    record = {
        "schema": RUN_RECORD_SCHEMA,
        "job_id": job_id,
        "device_id": "dev-1",
        "project_id": pid,
        "project_revision": rev,
        "project_root_ref": f"pieces/ws-{work_id}",
        "workspace_ref": f"pieces/ws-{work_id}",
        "binding_id": f"bind-{work_id}",
        "binding_generation": 1,
        "confirmation_ref": "conf-real",
        "input_ref": f"video-inputs/{job_id}/video.json",
        "catalog_digest": "cat-real",
        "identity": mx_identity,
        "handoff_digest": digest,
        "steps": [],
        "candidate_ref": "cand-1",
        "request_id": f"req-{work_id}",
        "source_refs": [],
        "delivered_at": "2026-12-25T00:00:00Z",
    }
    rec_path = handoff_contract.run_record_path(handoff_contract.selection_root(media_root), job_id)
    write_text_atomic(rec_path, json.dumps(record, ensure_ascii=False))

    segs = [{"id": f"p_init_{i + 1}", "text": t} for i, t in enumerate(seed_texts)]
    port = _InMemoryDeskPort(segs)
    port.last_written_ver = {t: 1 for t in seed_texts}
    router.register(work_id, port)
    return pid, work_id


def _run_real_sync_suite(tmp_path: Path, monkeypatch, *, mode: str, rounds: int, single_actor: bool, seed: int) -> dict:
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    media_root.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))

    store = ProjectStore(state_dir)
    app = StudioApplication(store)
    router = _RoutingDeskPort()
    monkeypatch.setattr(dp, "port_for", lambda _app: router)

    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    app.video_workflow.origin = base_url
    app.server = server
    server.desk_sessions = issue_session(state_dir, base_url + "/")
    csrf_token = app.csrf_token
    cookie = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]

    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    rng_lock = threading.Lock()
    ctrl_rng = random.Random(seed + 17)

    class _ControlHandler(BaseHTTPRequestHandler):
        def log_message(self, _fmt, *_args):
            return

        def _reply(self, payload: dict, status: int = 200):
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path == "/new_round":
                texts = body["texts"]
                if body["mode"] == "linked":
                    pid, wid = _create_linked_project(store, media_root, router, texts)
                    sheet = service.read_sheet(app, pid, "script")
                    return self._reply({"projectId": pid, "workId": wid, "sheet": sheet})
                pid = _create_local_project(store, texts)
                sheet = service.read_sheet(app, pid, "script")
                return self._reply({"projectId": pid, "workId": None, "sheet": sheet})

            if self.path == "/desk_edit":
                wid = body["workId"]
                label = body["label"]
                with rng_lock:
                    wrote = router.get(wid).desk_edit(ctrl_rng, label)
                return self._reply({"wrote": wrote})

            if self.path == "/desk_flush":
                pid = body["projectId"]
                res = desk_sheet.flush(app, pid, force=True)
                return self._reply({"result": res})

            if self.path == "/inspect":
                pid = body["projectId"]
                wid = body.get("workId")
                shown = service.read_sheet(app, pid, "script")
                desk_segs = None
                history_texts = []
                kept_texts = []
                if wid:
                    dp_inst = router.get(wid)
                    desk_segs = [dict(s) for s in dp_inst.segments]
                    for hist in dp_inst.history.values():
                        history_texts.extend(s["text"] for s in hist)
                    copy_path = state_dir / "script-copies" / f"{pid}.json"
                    if copy_path.exists():
                        copy_data = json.loads(copy_path.read_text(encoding="utf-8"))
                        kept_texts.extend(str(k.get("text") or "") for k in (copy_data.get("kept") or []))
                else:
                    project = store.get_project(pid)
                    doc = (project.get("documents") or {}).get("script") or {}
                    for hist in doc.get("history") or []:
                        for block in hist.get("blocks") or []:
                            history_texts.append(str(block.get("body") or ""))
                    for v in shown.get("versions") or []:
                        for k in v.get("kept") or []:
                            kept_texts.append(str(k.get("text") or ""))
                return self._reply({
                    "sheet": shown,
                    "deskSegments": desk_segs,
                    "historyTexts": history_texts,
                    "keptTexts": kept_texts,
                })

            return self._reply({"error": "unknown"}, status=404)

    ctrl_server = ThreadingHTTPServer(("127.0.0.1", 0), _ControlHandler)
    ctrl_url = f"http://127.0.0.1:{ctrl_server.server_address[1]}"
    ctrl_thread = threading.Thread(target=ctrl_server.serve_forever, daemon=True)
    ctrl_thread.start()

    try:
        env = dict(
            os.environ,
            STUDIO_BASE=base_url,
            CTRL_BASE=ctrl_url,
            STUDIO_COOKIE=cookie,
            STUDIO_CSRF=csrf_token,
            SYNC_MODE=mode,
            SYNC_ROUNDS=str(rounds),
            SYNC_SINGLE_ACTOR="1" if single_actor else "0",
            SYNC_SEED=str(seed),
        )
        proc = subprocess.run(
            ["node", "--input-type=module", "-"],
            input=NODE_REAL_SYNC,
            text=True,
            capture_output=True,
            cwd=ROOT,
            env=env,
            timeout=360,
        )
        assert proc.returncode == 0, (
            f"mode={mode} single={single_actor} seed={seed} failed:\n"
            f"STDOUT:\n{proc.stdout[-3000:]}\nSTDERR:\n{proc.stderr[-3000:]}"
        )
        summary_line = next((ln for ln in reversed(proc.stdout.splitlines()) if ln.startswith("SUMMARY ")), "")
        assert summary_line, f"missing SUMMARY line:\n{proc.stdout[-2000:]}"
        return json.loads(summary_line[8:])
    finally:
        ctrl_server.shutdown()
        server.shutdown()
        app.review_jobs.close()
        try:
            app.video_workflow.close()
        finally:
            server.server_close()
            ctrl_server.server_close()
        ctrl_thread.join(timeout=5)
        server_thread.join(timeout=5)


def test_real_local_only_150_rounds(tmp_path, monkeypatch):
    summary = _run_real_sync_suite(tmp_path, monkeypatch, mode="local_only", rounds=150, single_actor=False, seed=20261225)
    print(f"REAL_SYNC_SUMMARY {json.dumps(summary, ensure_ascii=False)}")
    assert summary["rounds"] == 150
    assert summary["seed"] == 20261225


def test_real_linked_150_rounds(tmp_path, monkeypatch):
    summary = _run_real_sync_suite(tmp_path, monkeypatch, mode="linked", rounds=150, single_actor=False, seed=20261226)
    print(f"REAL_SYNC_SUMMARY {json.dumps(summary, ensure_ascii=False)}")
    assert summary["rounds"] == 150
    assert summary["seed"] == 20261226


def test_real_local_only_single_actor_50_rounds_zero_clashes(tmp_path, monkeypatch):
    summary = _run_real_sync_suite(tmp_path, monkeypatch, mode="local_only", rounds=50, single_actor=True, seed=20261227)
    print(f"REAL_SYNC_SUMMARY {json.dumps(summary, ensure_ascii=False)}")
    assert summary["clashes"] == 0, f"local_only single-actor had clashes: {summary}"


def test_real_linked_single_actor_50_rounds_zero_clashes(tmp_path, monkeypatch):
    summary = _run_real_sync_suite(tmp_path, monkeypatch, mode="linked", rounds=50, single_actor=True, seed=20261228)
    print(f"REAL_SYNC_SUMMARY {json.dumps(summary, ensure_ascii=False)}")
    assert summary["clashes"] == 0, f"linked single-actor had clashes: {summary}"


def test_real_linked_round107_desk_edits_then_reload_lock_converges(tmp_path, monkeypatch):
    """Fast reproducer (<1s) for seed=20261226 round=107: desk edits twice, reload, lock, merge skipped, converge."""
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    media_root.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))

    store = ProjectStore(state_dir)
    app = StudioApplication(store)
    router = _RoutingDeskPort()
    monkeypatch.setattr(dp, "port_for", lambda _app: router)

    try:
        init_texts = ["初107-0", "初107-1", "初107-2", "初107-3"]
        pid, wid = _create_linked_project(store, media_root, router, init_texts)
        desk = router.get(wid)

        s0 = service.read_sheet(app, pid, "script")
        assert [s["text"] for s in s0["script"]["segments"]] == init_texts
        assert s0["link"]["state"] == "same"

        # st=0, st=1: Planning Desk edits two segments; desk_flush runs with no local edits.
        desk.save(wid, desk.version, [{"id": "p_init_4", "text": "台-107-0"}])
        desk_sheet.flush(app, pid, force=True)
        desk.save(wid, desk.version, [{"id": "p_init_2", "text": "台-107-1"}])
        desk_sheet.flush(app, pid, force=True)

        # st=2: reload; st=3: lock seg 3; st=4: merge skipped by lock.
        service.read_sheet(app, pid, "script")
        service.set_lock(app, pid, base_version=1, segment_id="p_init_4", locked=True)

        # Converge: unlock seg 3, readFirst, desk_flush, inspect.
        service.set_lock(app, pid, base_version=1, segment_id="p_init_4", locked=False)
        service.read_sheet(app, pid, "script")
        desk_sheet.flush(app, pid, force=True)
        final = service.read_sheet(app, pid, "script")

        srv_texts = [s["text"] for s in final["script"]["segments"]]
        desk_texts = [s["text"] for s in desk.segments]
        assert srv_texts == desk_texts, f"server vs desk mismatch: srv={srv_texts} desk={desk_texts} link={final['link']}"
        assert final["link"]["state"] == "same"
        assert final["link"]["clashes"] == []
    finally:
        app.review_jobs.close()
        app.video_workflow.close()


NODE_REAL_SYNC = r"""
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import {createScriptSync} from './studio/static/ui/scriptsync.js';

const STUDIO_BASE = process.env.STUDIO_BASE;
const CTRL_BASE = process.env.CTRL_BASE;
const COOKIE = process.env.STUDIO_COOKIE;
const CSRF = process.env.STUDIO_CSRF;
const MODE = process.env.SYNC_MODE;
const ROUNDS = Number(process.env.SYNC_ROUNDS);
const SINGLE_ACTOR = process.env.SYNC_SINGLE_ACTOR === '1';
const SEED = Number(process.env.SYNC_SEED);

function makeRng(seed) {
  let s = seed >>> 0;
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 0x100000000;
  };
}

async function ctrl(path, payload) {
  const res = await fetch(`${CTRL_BASE}${path}`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`ctrl ${path} failed ${res.status}`);
  return await res.json();
}

async function realHttpRun(op, args, options = {}) {
  const idemKey = options.key || args.key || crypto.randomUUID();
  const res = await fetch(`${STUDIO_BASE}/api/desk/run/${op}`, {
    method: 'POST',
    headers: {
      Accept: 'application/json',
      'Content-Type': 'application/json',
      Origin: STUDIO_BASE,
      Cookie: COOKIE,
      'X-Content-OS-CSRF': CSRF,
      'Idempotency-Key': idemKey,
    },
    body: JSON.stringify({...args, key: idemKey}),
    ...(options.keepalive ? {keepalive: true} : {}),
  });
  const payload = await res.json().catch(() => null);
  if (!res.ok || payload?.ok === false) {
    const err = new Error(payload?.error?.message || `http_${res.status}`);
    err.status = res.status;
    err.code = payload?.error?.code || `http_${res.status}`;
    throw err;
  }
  return {data: payload.data, state: payload.state ?? 'ready'};
}

let totalClashes = 0;

for (let round = 0; round < ROUNDS; round += 1) {
  const rng = makeRng(SEED + round * 7919);
  const initCount = 2 + Math.floor(rng() * 3);
  const texts = Array.from({length: initCount}, (_, i) => `初${round}-${i}`);
  const created = await ctrl('/new_round', {mode: MODE, texts});
  const pid = created.projectId;
  const wid = created.workId;
  const initSheet = created.sheet;

  let clock = 100;
  let seq = 0;
  let lastTypedSentence = '';
  const settledIds = new Set();
  const droppedByDesk = new Set();
  const seenClashTexts = new Set();
  const opsLog = [];
  const explicitlyCleared = new Set();

  const makeRunner = (allowDrops) => async (op, args, opts) => {
    if (allowDrops && op === 'script.draft') {
      const r = rng();
      if (r < 0.14) {
        opsLog.push(`drop_before(${op})`);
        const e = new Error('drop before send');
        e.status = 503;
        e.code = 'desk_away';
        throw e;
      }
      const out = await realHttpRun(op, args, opts);
      if (r < 0.30) {
        opsLog.push(`drop_after(${op})`);
        const e = new Error('drop after server applied');
        e.status = 503;
        e.code = 'desk_away';
        throw e;
      }
      opsLog.push(`ok(${op},changes=${JSON.stringify(args.changes)})`);
      return out;
    }
    return await realHttpRun(op, args, opts);
  };

  let sync = createScriptSync({
    projectId: pid,
    now: () => ++clock,
    makeTempId: () => `new_r_${round}_${++seq}`,
    setTimer: () => ({}),
    clearTimer: () => {},
    run: makeRunner(true),
  });

  sync.loadInitial(initSheet.script.segments, {
    version: initSheet.version,
    renamed: initSheet.renamed ?? {},
    linkClashes: initSheet.link?.clashes ?? [],
    linkState: initSheet.link?.state ?? (MODE === 'linked' ? 'same' : 'local_only'),
  });

  const steps = SINGLE_ACTOR ? 6 + Math.floor(rng() * 6) : 5 + Math.floor(rng() * 8);

  for (let st = 0; st < steps; st += 1) {
    const roll = rng();

    if (roll < 0.25 && sync.segments.length > 0) {
      // Edit a random unlocked segment
      const unlocked = sync.segments.filter(s => !s.locked);
      if (unlocked.length) {
        const target = unlocked[Math.floor(rng() * unlocked.length)];
        const txt = `我-${round}-${st}`;
        sync.setSegmentText(target.id, txt);
        lastTypedSentence = txt;
        opsLog.push(`edit(${target.id}->${txt})`);
      }
    } else if (roll < 0.40 && sync.segments.length > 0 && sync.segments.length < 8) {
      // Split
      const unlocked = sync.segments.filter(s => !s.locked);
      if (unlocked.length) {
        const target = unlocked[Math.floor(rng() * unlocked.length)];
        const idx = sync.segments.indexOf(target);
        const left = `左-${round}-${st}`;
        const right = `右-${round}-${st}`;
        sync.setSegmentText(target.id, left);
        sync.insertSegmentAfter(idx, {text: right});
        lastTypedSentence = right;
        opsLog.push(`split(${target.id}->${left}|${right})`);
      }
    } else if (roll < 0.50 && sync.segments.length > 1) {
      // Merge with previous
      const idx = 1 + Math.floor(rng() * (sync.segments.length - 1));
      if (!sync.segments[idx].locked && !sync.segments[idx - 1].locked) {
        const res = sync.mergeWithPrev(idx);
        if (res && res.prev.text.trim()) lastTypedSentence = res.prev.text;
      }
    } else if (roll < 0.57 && sync.segments.length > 1) {
      // Clear / remove an unlocked segment
      const unlocked = sync.segments.filter(s => !s.locked);
      if (unlocked.length && sync.segments.length > 1) {
        const target = unlocked[Math.floor(rng() * unlocked.length)];
        explicitlyCleared.add(target.text.trim());
        opsLog.push(`remove(${target.id}:${target.text})`);
        sync.removeSegment(target.id);
      }
    } else if (roll < 0.65 && sync.segments.length > 0) {
      // Lock or unlock an existing server segment (via real script.lock)
      const target = sync.segments[Math.floor(rng() * sync.segments.length)];
      if (target.was !== null && !sync.clashes.some(c => c.id === target.id)) {
        try {
          await sync.flush({runOverride: makeRunner(false)});
          const lockRes = await realHttpRun('script.lock', {
            projectId: pid,
            baseVersion: sync.version,
            segmentId: target.id,
            locked: !target.locked,
          });
          sync.setSegmentLocked(lockRes.data.segmentId || target.id, lockRes.data.locked);
          if (Array.isArray(lockRes.data.segments)) {
            sync.mergeServer(lockRes.data.segments, {
              version: lockRes.data.version,
              renamed: lockRes.data.renamed ?? {},
              autoFlush: false,
            });
          }
        } catch {
          // Version drift/missing segment during random interleaving is fine
        }
      }
    } else if (roll < 0.72) {
      // Simulate page leave + immediate reopen; scriptsync itself waits for the prior in-flight save
      const savedDraft = sync.serializeDraft();
      sync.dispose();
      sync = createScriptSync({
        projectId: pid,
        now: () => ++clock,
        makeTempId: () => `new_r_${round}_${++seq}`,
        setTimer: () => ({}),
        clearTimer: () => {},
        run: makeRunner(true),
      });
      if (savedDraft) {
        sync.restoreDraft(savedDraft, {serverVersion: savedDraft.baseVersion});
      }
      await sync.read(makeRunner(false), {initial: !savedDraft});
    } else if (!SINGLE_ACTOR && MODE === 'linked' && roll < 0.86) {
      // Planning Desk edits/inserts/deletes
      await ctrl('/desk_edit', {workId: wid, label: `台-${round}-${st}`});
      await ctrl('/desk_flush', {projectId: pid});
    } else if (!SINGLE_ACTOR && MODE === 'local_only' && roll < 0.84) {
      // Another window edits local script directly via real HTTP
      try {
        const snap = await realHttpRun('script.show', {projectId: pid, page: 'script'});
        const segs = snap.data.script.segments;
        if (segs.length) {
          const target = segs[Math.floor(rng() * segs.length)];
          if (!target.locked) {
            await realHttpRun('script.draft', {
              projectId: pid,
              baseVersion: snap.data.version,
              changes: [{id: target.id, text: `别窗-${round}-${st}`, was: target.text}],
            });
          }
        }
      } catch {
        // Concurrent conflict with locked segment is expected occasionally
      }
    } else {
      // Flush with possible dropped reply
      await sync.flush();
    }
  }

  // Stop phase: reliable network, unlock any locked segments so final convergence is possible.
  const reliable = makeRunner(false);

  if (sync.clashes.length > 0 && SINGLE_ACTOR) {
    assert.fail(`seed=${SEED} round=${round} mode=${MODE}: single-actor clashed mid-round: ${JSON.stringify(sync.clashes)}`);
  }

  for (let converge = 0; converge < 12; converge += 1) {
    // Unlock any locked segments so dirty local edits can flush.
    const curShow = await realHttpRun('script.show', {projectId: pid, page: 'script'});
    for (const s of curShow.data.script.segments) {
      if (s.locked && !sync.clashes.some(c => c.id === s.id)) {
        try {
          await realHttpRun('script.lock', {
            projectId: pid,
            baseVersion: curShow.data.version,
            segmentId: s.id,
            locked: false,
          });
        } catch { /* ignore */ }
      }
    }

    const fr = await sync.flush({runOverride: reliable, readFirst: true});
    if (!fr.ok) opsLog.push(`converge_flush_err(${fr.error?.status}:${fr.error?.code}:${fr.error?.message})`);

    if (MODE === 'linked') {
      await ctrl('/desk_flush', {projectId: pid});
      const afterFlush = await realHttpRun('script.show', {projectId: pid, page: 'script'});
      sync.mergeServer(afterFlush.data.script.segments, {
        version: afterFlush.data.version,
        renamed: afterFlush.data.renamed ?? {},
        linkClashes: afterFlush.data.link?.clashes ?? [],
        linkState: afterFlush.data.link?.state ?? 'same',
        allowDuringSave: true,
        autoFlush: false,
      });
    }

    if (sync.clashes.length > 0) {
      totalClashes += sync.clashes.length;
      if (SINGLE_ACTOR) {
        assert.fail(`seed=${SEED} round=${round} mode=${MODE}: single-actor clashed on converge: ${JSON.stringify(sync.clashes)}`);
      }
      const cl = sync.clashes[0];
      if (cl.hereText != null) seenClashTexts.add(cl.hereText);
      const keep = (cl.deskText === null || cl.hereText === null)
        ? (rng() < 0.5 ? 'desk' : 'here')
        : ['desk', 'here', 'both'][Math.floor(rng() * 3)];
      if (keep === 'desk' && cl.hereText != null) droppedByDesk.add(cl.hereText);

      // Invariant 4: settled id must NOT clash a second time
      if (settledIds.has(cl.id)) {
        assert.fail(`seed=${SEED} round=${round} mode=${MODE}: segment ${cl.id} clashed again after settle\nclash=${JSON.stringify(cl)}\nseg=${JSON.stringify(sync.segments)}\ndropped=${JSON.stringify([...sync.dropped.entries()])}\nopsLog=${JSON.stringify(opsLog)}`);
      }

      if (MODE === 'linked') {
        opsLog.push(`settle(${cl.id},${keep},desk=${cl.deskText},here=${cl.hereText})`);
        const res = await realHttpRun('script.settle', {
          projectId: pid,
          baseVersion: sync.version,
          id: cl.id,
          keep,
        });
        sync.applySettled(res.data, {
          id: cl.id,
          keep,
          shownHereText: cl.hereText,
          deskText: cl.deskText,
        });
        settledIds.add(res.data.segmentId || cl.id);
      } else {
        sync.resolveLocalClash(cl.id, keep);
        settledIds.add(cl.id);
      }
      continue;
    }

    if (!sync.hasUnsavedChanges()) break;
  }

  if (MODE === 'linked') {
    await ctrl('/desk_flush', {projectId: pid});
  }
  const finalInspect = await ctrl('/inspect', {projectId: pid, workId: wid});
  sync.mergeServer(finalInspect.sheet.script.segments, {
    version: finalInspect.sheet.version,
    renamed: finalInspect.sheet.renamed ?? {},
    linkClashes: finalInspect.sheet.link?.clashes ?? [],
    linkState: finalInspect.sheet.link?.state ?? (MODE === 'linked' ? 'same' : 'local_only'),
    allowDuringSave: true,
    autoFlush: false,
  });

  // Invariant 1: Page, server, (and planning desk) match character-for-character
  const pageTexts = sync.segments.map(s => s.text.trim());
  const srvTexts = finalInspect.sheet.script.segments.map(s => s.text.trim());
  assert.deepEqual(
    pageTexts,
    srvTexts,
    `seed=${SEED} round=${round} mode=${MODE}: page vs server mismatch\npage=${JSON.stringify(sync.segments)}\nsrv=${JSON.stringify(finalInspect.sheet.script.segments)}\nlastError=${JSON.stringify(sync.lastError)}\nclashes=${JSON.stringify(sync.clashes)}\nopsLog=${JSON.stringify(opsLog)}`,
  );
  if (MODE === 'linked') {
    const deskTexts = finalInspect.deskSegments.map(s => s.text.trim());
    assert.deepEqual(
      srvTexts,
      deskTexts,
      `seed=${SEED} round=${round} mode=${MODE}: server vs desk mismatch\nsrv=${JSON.stringify(srvTexts)}\ndesk=${JSON.stringify(deskTexts)}`,
    );
  }

  // Invariant 2: No duplicate segment IDs on page, server, or desk
  const pageIds = sync.segments.map(s => s.id);
  const srvIds = finalInspect.sheet.script.segments.map(s => s.id);
  assert.equal(new Set(pageIds).size, pageIds.length, `seed=${SEED} round=${round}: duplicate page ids ${JSON.stringify(pageIds)}`);
  assert.equal(new Set(srvIds).size, srvIds.length, `seed=${SEED} round=${round}: duplicate server ids ${JSON.stringify(srvIds)}`);
  if (MODE === 'linked') {
    const deskIds = finalInspect.deskSegments.map(s => s.id);
    assert.equal(new Set(deskIds).size, deskIds.length, `seed=${SEED} round=${round}: duplicate desk ids ${JSON.stringify(deskIds)}`);
  }

  // Invariant 3: User's last typed sentence is in script, version history/kept, clash record,
  // dropped by desk pick, or explicitly removed by the user in a later step.
  if (lastTypedSentence && lastTypedSentence.trim()) {
    const needle = lastTypedSentence.trim();
    const haystack = [
      ...srvTexts,
      ...finalInspect.historyTexts,
      ...finalInspect.keptTexts,
      ...seenClashTexts,
      ...droppedByDesk,
      ...explicitlyCleared,
    ];
    const found = haystack.some(h => String(h).includes(needle));
    assert.ok(
      found,
      `seed=${SEED} round=${round} mode=${MODE}: lastTypedSentence lost: ${JSON.stringify(needle)}\nsrv=${JSON.stringify(srvTexts)}\nkept=${JSON.stringify(finalInspect.keptTexts)}\nopsLog=${JSON.stringify(opsLog)}`,
    );
  }

  assert.equal(sync.clashes.length, 0, `seed=${SEED} round=${round} mode=${MODE}: unresolved clashes remain`);
}

console.log('SUMMARY ' + JSON.stringify({mode: MODE, rounds: ROUNDS, singleActor: SINGLE_ACTOR, seed: SEED, clashes: totalClashes}));
"""

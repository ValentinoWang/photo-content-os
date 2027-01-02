"""F30 tests for inbox desk aggregation, approval gating, naming states, resume & undo-all."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import patch

_SCRIPTS_DIR = str(Path(__file__).resolve().parents[1] / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import pytest

from scripts.atomic_write import write_json_atomic
from intake import archive_batch, archive_eviction, asset_library_index, footage_tiers, inbox_desk, project_usage
from intake import told_sentence
from scripts.media import stable_json_hash
from scripts.media_ops.scan_media_manifest import staging_root
from studio.desk import cli, jobs
from studio.desk.registry import Registry
from studio.routes import footage
from studio.server import serve
from tests.test_desk_runtime import _raw_http


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _write_148_fixture(media_root: Path, *, external: bool = False, unreadable_count: int = 0, name_plan_done: bool = True, named_for_archive: bool = False):
    """Build 148 synthetic items: 31 ask + 109 put (66+43) + 8 cut."""
    scan_id = _sha("scan-148-" + ("ext" if external else "int") + f"-{unreadable_count}")
    base_dir = Path("/Volumes/FakeCardTest/DCIM") if external else (media_root / "inbox-raw")
    if not external:
        base_dir.mkdir(parents=True, exist_ok=True)

    items: list[dict] = []
    names: list[dict] = []
    uncertain: list[str] = []
    analysis: dict[str, dict] = {}

    def add_item(aid: str, date_str: str, place: str, *, ext: str = "mov", media_type: str = "video",
                 bytes_sz: int = 10_000_000, duration: float = 12.0, **extra):
        sha = _sha(f"{scan_id}:{aid}")
        fname = f"{aid}.{ext}"
        row = {
            "media_id": aid,
            "assetId": aid,
            "sha256": sha,
            "filename": fname,
            "extension": f".{ext}",
            "relative_path": fname,
            "absolute_path": str(base_dir / fname),
            "media_type": media_type,
            "bytes": bytes_sz,
            "size_bytes": bytes_sz,
            "duration_sec": duration,
            "duration_ms": int(duration * 1000),
            "capturedDate": date_str,
            "place": place,
            **extra,
        }
        items.append(row)
        names.append({
            "assetId": aid,
            "event": "郊游",
            "fileName": f"{date_str.replace('-', '') or 'nodate'}_{place or 'noplace'}_{aid}.{ext}",
            "picture": f"画面{aid}",
            "place": place,
            "scene": f"场景{place or '未定'}",
            "tags": [place or "待定"],
        })
        if name_plan_done:
            analysis[aid] = {
                "event": "郊游",
                "picture": f"画面{aid}",
                "confidence": "low" if aid.startswith("ask_name_") else "high",
            }

    # 8 cut items (include 1 item that is ALSO uncertain to prove cut > ask priority!)
    for i in range(1, 9):
        aid = f"cut_{i:02d}"
        if i <= unreadable_count:
            add_item(aid, "2026-05-15", "山路", bytes_sz=300_000_000, unreadable=True, error="打不开")
        elif i == 1:
            add_item(aid, "2026-05-15", "山路", bytes_sz=300_000_000, suggestedTier="建议删", reasonCode="blur", detail="糊了")
            uncertain.append(aid)  # Must still land ONLY in cut!
        else:
            add_item(aid, "2026-05-15", "山路", bytes_sz=150_000_000, suggestedTier="建议删", reasonCode="blur", detail="太糊")

    # 31 ask items: 4 uncertain + 19 missing place + 8 missing date
    for i in range(1, 5):
        aid = f"ask_name_{i:02d}"
        add_item(aid, "2026-05-15", "山路")
        uncertain.append(aid)
    for i in range(1, 20):
        aid = f"ask_place_{i:02d}"
        add_item(aid, "2026-05-09", "老城区" if named_for_archive else "")
        if named_for_archive:
            uncertain.append(aid)
            analysis[aid]["confidence"] = "low"
    for i in range(1, 9):
        add_item(f"ask_date_{i:02d}", "", "公园", ext="jpg", media_type="image", duration=0.0)

    # 109 put items: 66 in 山路 + 43 in 湖边
    for i in range(1, 67):
        add_item(f"put_road_{i:02d}", "2026-05-15", "山路", ext="mov" if i <= 54 else "jpg",
                 media_type="video" if i <= 54 else "image", duration=15.0 if i <= 54 else 0.0)
    for i in range(1, 44):
        add_item(f"put_lake_{i:02d}", "2026-05-14", "湖边", ext="mov" if i <= 31 else "jpg",
                 media_type="video" if i <= 31 else "image", duration=15.0 if i <= 31 else 0.0)

    assert len(items) == 148
    scan_doc = {
        "scanId": scan_id,
        "sourceKind": "camera_card" if external else "local",
        "source_root": str(base_dir),
        "items": items,
        "incomplete": False,
    }
    plan_id = stable_json_hash([
        scan_id,
        None,
        sorted((r["assetId"], r["sha256"]) for r in items),
    ])
    plan_doc = {
        "planId": plan_id,
        "scanId": scan_id,
        "batchId": None,
        "members": [r["assetId"] for r in items],
        "place": "",
        "note": "",
        "scene": "",
        "names": names,
        "manual": {n["assetId"]: {"place": n["place"], "event": n["event"]}
                   for n in names if named_for_archive},
        "analysis": analysis,
        "uncertain": uncertain,
        "revision": 1,
        "changedBy": "model" if name_plan_done else "metadata",
        "cap": 0.1,
    }

    sroot = staging_root()
    sroot.mkdir(parents=True, exist_ok=True)
    write_json_atomic(sroot / f"{scan_id}.json", scan_doc, random_temp=True, fsync=True)
    write_json_atomic(sroot / f"names-{plan_id}.json", plan_doc, random_temp=True, fsync=True)
    return scan_id, plan_id, items


def _make_app(tmp_path: Path, **extra):
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    store = SimpleNamespace(
        state_dir=state_dir,
        list_projects=lambda: [],
        local_workspace_path=lambda pid: None,
    )
    app = SimpleNamespace(
        store=store,
        asset_index_path=state_dir / "asset-library" / asset_library_index.INDEX_NAME,
        **extra,
    )
    return app


def _assert_no_base64_and_frame_urls(payload: dict, scan_id: str) -> None:
    raw = json.dumps(payload, ensure_ascii=False)
    assert "data:image/" not in raw
    assert "base64," not in raw

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k in ("frame", "coverFrame") and isinstance(v, str):
                    assert v.startswith(f"/api/footage/frame/{scan_id}/"), v
                    assert "w=" not in v, v
                elif k == "frames" and isinstance(v, list):
                    for u in v:
                        assert u.startswith(f"/api/footage/frame/{scan_id}/"), u
                        assert "w=" not in u, u
                else:
                    walk(v)
        elif isinstance(node, list):
            for elem in node:
                walk(elem)

    walk(payload)


@pytest.fixture
def env_roots(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir(parents=True, exist_ok=True)
    music = tmp_path / "music"
    music.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music))
    inbox_desk._USAGE_CACHE.clear()
    return tmp_path, media


@contextmanager
def _live_desk_server(state_dir: Path):
    server = serve(state_dir=state_dir, port=0)
    worker = Thread(target=server.serve_forever, args=(0.02,))
    worker.start()
    port = server.server_port
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )
    try:
        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        web = {"Cookie": cookie, "Origin": session.origin, "X-Content-OS-CSRF": csrf}
        token = server.desk_sessions.agent_token("mediapilot-desk")
        agent = {"X-Content-OS-CSRF": csrf, "X-Desk-Agent": "mediapilot-desk", "Authorization": f"Bearer {token}"}
        yield server, app, port, web, agent
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def test_148_split_frame_urls_mutual_exclusion_and_latency(env_roots):
    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media)
    app = _make_app(tmp_path)

    # Warm once, then measure typical polled read.
    _ = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    t0 = time.perf_counter()
    desk = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    print(f"READ_DESK_148_MS={elapsed_ms:.2f}")

    assert elapsed_ms < 300.0, f"read_desk took {elapsed_ms:.1f}ms (>300ms)"
    counts = desk["counts"]
    assert counts["total"] == 148
    assert counts["ask"] == 31
    assert counts["put"] == 109
    assert counts["cut"] == 8
    assert counts["ask"] + counts["put"] + counts["cut"] == counts["total"]
    assert counts["already"] == 0
    assert desk["cutMode"] == "trash"
    assert desk["naming"]["state"] == "done"
    assert len(desk["albums"]) == 2
    assert {a["count"] for a in desk["albums"]} == {66, 43}

    # Mutual exclusivity: cut_01 was marked both blur and uncertain, must ONLY be in cut.
    cut_ids = {i["assetId"] for i in desk["cutItems"]}
    ask_ids = {aid for q in desk["questions"] for aid in q["assetIds"]}
    put_ids = {aid for a in desk["albums"] for aid in a["memberIds"]}
    assert "cut_01" in cut_ids
    assert cut_ids.isdisjoint(ask_ids)
    assert cut_ids.isdisjoint(put_ids)
    assert ask_ids.isdisjoint(put_ids)
    _assert_no_base64_and_frame_urls(desk, scan_id)


def test_3_unreadable_do_not_break_145(env_roots):
    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, unreadable_count=3)
    app = _make_app(tmp_path)

    desk = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    assert desk["counts"]["total"] == 148
    assert desk["counts"]["unreadable"] == 3
    assert desk["counts"]["ask"] == 31
    assert desk["counts"]["put"] == 109
    assert desk["counts"]["cut"] == 8
    assert desk["counts"]["ask"] + desk["counts"]["put"] + desk["counts"]["cut"] == 148


def _index_asset(row: dict) -> dict:
    rel = f"media/{row['filename']}"
    proj = "fixture-proj"
    return {
        "asset_id": asset_library_index.stable_asset_id(proj, rel),
        "title": row["assetId"],
        "category": "Reusable_风景",
        "card_path": f"Reusable_风景/{row['assetId']}.asset.md",
        "source_project": proj,
        "source_relative_path": rel,
        "source_sha256": row["sha256"],
        "source_size": row["bytes"] or 100,
        "public_status": "待确认",
        "tags": [],
        "uses": [],
        "cuts": [],
        "icloud_copy": None,
        "notes": "",
    }


def test_already_indexed_excluded_and_all_already_returns_zero(env_roots):
    tmp_path, media = env_roots
    scan_id, plan_id, items = _write_148_fixture(media)
    app = _make_app(tmp_path)

    # First index 5 items.
    idx = asset_library_index.empty_index()
    for row in items[:5]:
        idx, _ = asset_library_index.upsert_asset(idx, _index_asset(row))
    asset_library_index.save_index(app.asset_index_path, idx)

    desk = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    assert desk["counts"]["already"] == 5
    assert desk["counts"]["total"] == 143
    assert desk["counts"]["ask"] + desk["counts"]["put"] + desk["counts"]["cut"] == 143

    # Now index ALL 148 items (index_update requires delta == 1 per save_index call).
    idx_full = asset_library_index.load_index(app.asset_index_path)
    prev_rev = idx_full["revision"]
    for row in items[5:]:
        idx_full, _ = asset_library_index.upsert_asset(idx_full, _index_asset(row))
    idx_full = asset_library_index._build_index(idx_full, prev_rev + 1, idx_full["assets"])
    asset_library_index.save_index(app.asset_index_path, idx_full, expectedRevision=prev_rev)

    desk_all = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    assert desk_all["counts"]["already"] == 148
    assert desk_all["counts"]["total"] == 0
    assert desk_all["counts"]["ask"] == 0
    assert desk_all["counts"]["put"] == 0
    assert desk_all["counts"]["cut"] == 0


def test_external_cut_mode_skip_touches_zero_card_files(env_roots, monkeypatch):
    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, external=True)
    app = _make_app(tmp_path)

    desk = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    assert desk["cutMode"] == "skip"

    called_trash_flow = []

    def forbid_trash(*args, **kwargs):
        called_trash_flow.append(args)
        raise AssertionError("skip mode must never touch trash flow!")

    monkeypatch.setattr(footage_tiers, "get_system_trash_backend", forbid_trash)
    res = inbox_desk._trash_op(app, {"scanId": scan_id, "planId": plan_id, "action": "trash", "expectedRevision": 0, "key": "skip-1"})
    assert res["cutMode"] == "skip"
    assert res["trashedCount"] == 8
    assert not called_trash_flow

    undone = inbox_desk._trash_op(app, {"scanId": scan_id, "planId": plan_id, "action": "undo", "receiptId": res["receiptId"], "expectedRevision": 1, "key": "skip-undo-1"})
    assert undone["cutMode"] == "skip"
    assert undone["desk"]["lanes"]["cut"] == "todo"


def test_naming_states_none_running_and_dead_pid_charge_unknown(env_roots):
    tmp_path, media = env_roots
    scan_id, plan_id, items = _write_148_fixture(media, name_plan_done=False)
    app = _make_app(tmp_path)

    # 1) none state
    desk_none = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    assert desk_none["naming"]["state"] == "none"

    # 2) running state with live current PID — lanes count only reviewed items, total stays 148!
    plan_path = staging_root() / f"names-{plan_id}.json"
    plan_doc = json.loads(plan_path.read_text(encoding="utf-8"))
    reviewed_subset = [r["assetId"] for r in items if r["assetId"].startswith("put_road_")][:10]
    plan_doc["analysis"] = {aid: {"picture": f"看过{aid}"} for aid in reviewed_subset}
    write_json_atomic(plan_path, plan_doc, random_temp=True, fsync=True)

    jobs.start_job(
        app,
        kind="desk",
        inputRevision=1,
        key="look-live",
        jobId="desk-look-live",
        owner={"pid": os.getpid()},
        stepReceipt={
            "state": "running",
            "step": "正在看图",
            "progress": {"planId": plan_id, "completedFrames": 10, "totalFrames": 148, "completedCalls": 1, "totalCalls": 3, "askId": "ask-1"},
        },
    )
    desk_run = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    assert desk_run["naming"]["state"] == "running"
    assert desk_run["naming"]["doneFrames"] == 10
    assert desk_run["naming"]["totalFrames"] == 148
    assert desk_run["counts"]["total"] == 148
    assert desk_run["counts"]["put"] == 10
    assert desk_run["counts"]["ask"] + desk_run["counts"]["put"] + desk_run["counts"]["cut"] == 10

    # 3) dead PID must NOT report running — reports charge_unknown + reviewRecovery!
    job_path = app.store.state_dir / "desk-jobs" / "desk-look-live.json"
    job_doc = json.loads(job_path.read_text(encoding="utf-8"))
    job_doc["owner"] = {"pid": 99999999, "startedAt": "dead-stamp"}
    write_json_atomic(job_path, job_doc, random_temp=True, fsync=True)

    desk_dead = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    assert desk_dead["naming"]["state"] == "charge_unknown"
    assert desk_dead["reviewRecovery"] is not None
    assert desk_dead["reviewRecovery"]["state"] == "charge_unknown"
    assert desk_dead["reviewRecovery"]["askId"] == "ask-1"


def test_unmounted_volumes_workspace_raises_usage_unreadable_and_cache(env_roots):
    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media)
    app = _make_app(tmp_path)
    app.store.list_projects = lambda: [{"id": "p-off", "title": "离线盘作品"}]
    app.store.local_workspace_path = lambda pid: "/Volumes/DefinitelyUnmountedTestVol999/work"

    with pytest.raises(project_usage.UsageUnreadable) as exc_info:
        project_usage.assets_in_use(app)
    assert exc_info.value.status == 503
    assert exc_info.value.code == "usage_unreadable"

    status, body = inbox_desk._handle_desk(
        SimpleNamespace(app=app, headers={}),
        "footage.desk.trash",
        {"scanId": scan_id, "planId": plan_id, "action": "trash", "expectedRevision": 0},
    )
    assert status == 503 and body["error"]["code"] == "usage_unreadable"

    # Also verify archive_eviction._handle_binding propagates 503 usage_unreadable.
    ev_status, ev_body = archive_eviction._handle_binding(
        SimpleNamespace(app=app, headers={}),
        "footage.clean.evict",
        {"assetIds": ["a1"]},
    )
    assert ev_status == 503 and ev_body["error"]["code"] == "usage_unreadable"

    # Cache hit on read_desk when mtimes are unchanged.
    ws_dir = tmp_path / "ws-local"
    ws_dir.mkdir()
    doc = ws_dir / "project-manifest.json"
    write_json_atomic(doc, {"assets": []}, random_temp=True, fsync=True)
    app.store.list_projects = lambda: [{"id": "p-ok", "title": "本机作品"}]
    app.store.local_workspace_path = lambda pid: str(ws_dir)

    calls = []
    orig = project_usage.assets_in_use

    def spy(a):
        calls.append(1)
        return orig(a)

    with patch.object(project_usage, "assets_in_use", side_effect=spy):
        inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
        inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    assert len(calls) == 1


def _seed_fake_archive_receipt(app, rcpt_id: str, members: list[str], *, batch_id: str = "b-fake", plan_id: str = "") -> None:
    rcpt = {
        "schema_version": 1,
        "receipt_id": rcpt_id,
        "batch_id": batch_id,
        "plan_id": plan_id,
        "copied_files": [{"asset_id": str(m), "original": f"{m}.mov", "sha256": ""} for m in members],
        "created_at": "2026-05-15T12:00:00Z",
    }
    rcpt["digest"] = archive_batch._receipt_digest(rcpt)
    r_path = archive_batch._receipt_path(app, rcpt_id)
    write_json_atomic(r_path, rcpt, random_temp=True, fsync=True)


def test_apply_all_resume_zero_duplicate_and_undo_all_returns_148(env_roots, monkeypatch):
    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, external=True, named_for_archive=True)
    app = _make_app(tmp_path)

    archive_calls = []

    def fake_archive_batch(*, plan_id, batch_revision, members, app, key, **kwargs):
        archive_calls.append(key)
        rcpt_id = f"rcpt-{len(archive_calls)}"
        batch_id = f"b-{len(archive_calls)}"
        _seed_fake_archive_receipt(app, rcpt_id, list(members), batch_id=batch_id, plan_id=plan_id)
        return {"receiptId": rcpt_id, "batchId": batch_id, "verified": list(members)}

    undo_archive_calls = []

    def fake_undo_archive(receipt_id, *, app, key):
        undo_archive_calls.append(receipt_id)
        return {"receiptId": receipt_id, "state": "undone"}

    monkeypatch.setattr(archive_batch, "archive_batch", fake_archive_batch)
    monkeypatch.setattr(archive_batch, "undo_archive_batch", fake_undo_archive)

    fail_once = [True]
    orig_apply_tiers = footage_tiers.apply_tiers

    def flaky_tiers(*args, **kwargs):
        if fail_once[0]:
            fail_once[0] = False
            raise footage_tiers.FootageTiersError(503, "disk_temp", "模拟中断")
        return orig_apply_tiers(*args, **kwargs)

    monkeypatch.setattr(footage_tiers, "apply_tiers", flaky_tiers)

    with pytest.raises(Exception):
        inbox_desk.apply_desk_all(app, scan_id=scan_id, plan_id=plan_id, expected_revision=0, key="all-1")

    journal_path = staging_root() / f"desk-all-{plan_id}.json"
    assert journal_path.is_file()
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    assert journal["steps"]["answer"]["status"] == "done"
    assert journal["steps"]["archive"]["status"] == "done"
    assert journal["steps"]["trash"]["status"] == "failed"
    run_id = journal["runId"]
    first_archive_count = len(archive_calls)
    assert first_archive_count == 4  # 2 initial albums + 2 albums created from answered ask groups

    # Resume — Step 1 and Step 2 must NOT run again!
    desk_mid = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    assert desk_mid["applyAllRun"]["runId"] == run_id

    done = inbox_desk.apply_desk_all(app, scan_id=scan_id, plan_id=plan_id, run_id=run_id, resume=True)
    assert len(archive_calls) == first_archive_count  # ZERO duplication!
    assert done["steps"]["trash"]["status"] == "done"
    assert done["desk"]["lanes"]["ask"] == "done"
    assert done["desk"]["lanes"]["put"] == "done"
    assert done["desk"]["lanes"]["cut"] == "done"

    # Undo all — returns back to 148 = 31 + 109 + 8!
    undone = inbox_desk.undo_desk_all(
        app, plan_id=plan_id, run_id=run_id, expected_revision=done["desk"]["revision"]
    )
    assert undone["revertedSteps"] == ["trash", "archive", "answer"]
    assert len(undo_archive_calls) == 4
    d = undone["desk"]
    assert d["counts"]["total"] == 148
    assert d["counts"]["ask"] == 31
    assert d["counts"]["put"] == 109
    assert d["counts"]["cut"] == 8


def test_stale_revision_409_and_slots_extensions_contract(env_roots):
    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media)
    app = _make_app(tmp_path)

    inbox_desk._answer_op(app, {"scanId": scan_id, "planId": plan_id, "action": "set", "answers": {"1": "林间路"}, "expectedRevision": 0})
    status, body = inbox_desk._handle_desk(
        SimpleNamespace(app=app, headers={}),
        "footage.desk.keep",
        {"scanId": scan_id, "planId": plan_id, "assetId": "cut_01", "kept": True, "expectedRevision": 0},
    )
    assert status == 409
    assert body["error"]["code"] == "stale_revision"
    assert body["error"]["currentRevision"] == 1

    # Slots & desk.js whitelist include inbox-ask / inbox-put / inbox-cut.
    desk_js = (Path(__file__).resolve().parents[1] / "studio" / "static" / "ui" / "desk.js").read_text(encoding="utf-8")
    for mod in ("inbox-ask", "inbox-put", "inbox-cut"):
        assert mod in desk_js

    registry = Registry()
    footage.register(registry)
    ops = {o["op"]: o for o in registry.catalog()["operations"]}
    approval_ops = {"footage.desk.commit", "footage.desk.trash", "footage.desk.apply_all", "footage.clean.evict"}
    for op in approval_ops:
        assert ops[op]["authorization"] == "approval" and ops[op]["cost"] is False
    for op in ("footage.desk", "footage.desk.answer", "footage.desk.album", "footage.desk.keep", "footage.desk.undo_all"):
        assert ops[op]["authorization"] == "agent" and ops[op]["cost"] is False


def test_http_approval_routing_draft_quote_stop_and_tell_quote(env_roots):
    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, external=True, name_plan_done=False)
    state_dir = tmp_path / "state"

    # Prepare a told_sentence target for local vs model quote check.
    told_target = {
        "scope": "ask",
        "targetRef": "t1",
        "revision": 1,
        "fields": {"place": {"name": "地点", "kind": "place", "value": ""}},
    }
    told_sentence.save_target("t1", told_target, state_dir=state_dir / "told_sentence")

    with _live_desk_server(state_dir) as (server, app, port, web, agent):
        # 1) Non-paid approval ops: web runs directly (not 428), agent gets 428!
        for op, body in (
            ("footage.desk.commit", {"scanId": scan_id, "planId": plan_id, "action": "undo"}),
            ("footage.desk.trash", {"scanId": scan_id, "planId": plan_id, "action": "trash"}),
            ("footage.desk.apply_all", {"scanId": scan_id, "planId": plan_id}),
        ):
            s_agent, b_agent = _raw_http(port, "POST", f"/api/desk/run/{op}", body=body, headers=agent)
            assert s_agent == 428 and b_agent["error"]["code"] == "approval_required", (op, s_agent, b_agent)

        s_ev_agent, _ = _raw_http(port, "POST", "/api/desk/run/footage.clean.evict", body={"assetIds": ["missing"]}, headers=agent)
        assert s_ev_agent == 428

        # Web session runs footage.desk.trash directly (skip mode, zero 428).
        s_web, b_web = _raw_http(
            port, "POST", "/api/desk/run/footage.desk.trash",
            body={"scanId": scan_id, "planId": plan_id, "action": "trash", "expectedRevision": 0},
            headers=web,
        )
        assert s_web == 200 and b_web["data"]["cutMode"] == "skip", (s_web, b_web)

        # Missing expectedRevision on mutating op returns 422 revision_required.
        s_norev, b_norev = _raw_http(
            port, "POST", "/api/desk/run/footage.desk.trash",
            body={"scanId": scan_id, "planId": plan_id, "action": "trash"},
            headers=web,
        )
        assert s_norev == 422 and b_norev["error"]["code"] == "revision_required", (s_norev, b_norev)

        # Free agent op does not get 428.
        s_free, b_free = _raw_http(
            port, "POST", "/api/desk/run/footage.desk.answer",
            body={"scanId": scan_id, "planId": plan_id, "action": "set", "answers": {"1": "林间路"}},
            headers=agent,
        )
        assert s_free == 200, (s_free, b_free)

        # 2) footage.tell: local rule returns 200 directly; leftover + allowModel=True returns 428 quote!
        model_calls = []

        def fake_text_model(prompt):
            model_calls.append(prompt)
            return "{}"

        fake_text_model.via = "假文字模型"
        fake_text_model.cap = 0.05
        app.footage_text_model = fake_text_model

        s_tell_local, b_tell_local = _raw_http(
            port, "POST", "/api/desk/run/footage.tell",
            body={"scope": "ask", "targetRef": "t1", "text": "地点是山路"},
            headers=web,
        )
        assert s_tell_local == 200 and not model_calls, (s_tell_local, b_tell_local)

        s_tell_428, b_tell_428 = _raw_http(
            port, "POST", "/api/desk/run/footage.tell",
            body={"scope": "ask", "targetRef": "t1", "text": "这里当时有点冷而且风很大", "allowModel": True},
            headers=web,
        )
        assert s_tell_428 == 428 and b_tell_428["ask"]["calls"] == 1 and b_tell_428["ask"]["cap"] == 0.05, (s_tell_428, b_tell_428)
        assert not model_calls

        # 3) footage.draft with look=True (reuse _write_scan_photos so real image bytes & SHA-256 pass)
        # returns 428 with frames/calls/cap, runs with progress & can stop.
        from tests.test_desk_runtime import _write_scan_photos

        real_scan_id = _sha("real-draft-scan")
        real_dir = media / "draft-real"
        real_dir.mkdir(parents=True, exist_ok=True)
        real_batch_id, _ = _write_scan_photos(real_dir, real_scan_id, 2)

        gate = Event()
        entered = Event()

        def fake_vision(inputs, execution_id):
            entered.set()
            gate.wait(5)
            return {
                i["assetId"]: {
                    "picture": "山景", "facts": "", "story": "", "fit": "", "tags": [],
                    "tier": "可能有用", "tierReason": "正常", "confidence": "high", "scene": "01 测试", "segments": [],
                }
                for i in inputs
            }

        app.footage_vision = SimpleNamespace(analyze=fake_vision, price=lambda n: n * 0.01, via="假看图模型")
        s_draft, b_draft = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={"scanId": real_scan_id, "batchId": real_batch_id, "look": True},
            headers=web,
        )
        assert s_draft == 428 and b_draft["ask"]["frames"] == 2 and b_draft["ask"]["calls"] > 0, (s_draft, b_draft)
        s_acc, b_acc = _raw_http(
            port, "POST", "/api/desk/run/asks.decide",
            body={"askId": b_draft["askId"], "decision": "approve"},
            headers=web,
        )
        assert s_acc == 200, (s_acc, b_acc)
        job_id = b_acc["data"]["receipt"]["jobId"]
        assert entered.wait(3)
        s_stop, b_stop = _raw_http(port, "POST", "/api/desk/run/jobs.stop", body={"jobId": job_id}, headers=web)
        assert s_stop == 200 and b_stop["data"]["state"] in ("stopping", "stopped"), (s_stop, b_stop)
        gate.set()


def test_1_commit_undo_reverses_split_before_archive(env_roots, monkeypatch):
    """Item 1: With a split long video in an album, undo must undo_split BEFORE undo_archive_batch."""
    tmp_path, media = env_roots
    scan_id, plan_id, items = _write_148_fixture(media, external=True)
    # Give one put_road video long duration + split segments on name plan.
    sroot = staging_root()
    scan_path = sroot / f"{scan_id}.json"
    scan_doc = json.loads(scan_path.read_text(encoding="utf-8"))
    target_row = next(r for r in scan_doc["items"] if r["assetId"] == "put_road_01")
    target_row["duration_sec"] = 600.0
    target_row["duration_ms"] = 600_000
    write_json_atomic(scan_path, scan_doc, random_temp=True, fsync=True)
    plan_path = sroot / f"names-{plan_id}.json"
    plan_doc = json.loads(plan_path.read_text(encoding="utf-8"))
    target_name = next(n for n in plan_doc["names"] if n["assetId"] == "put_road_01")
    target_name["segments"] = [{"startMs": 0, "endMs": 60000}, {"startMs": 60000, "endMs": 120000}]
    write_json_atomic(plan_path, plan_doc, random_temp=True, fsync=True)

    app = _make_app(tmp_path)
    desk0 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    lake_alb_id = next(a["id"] for a in desk0["albums"] if a["place"] == "湖边")
    # Uncheck lake album so only road album (with the long video) is committed.
    inbox_desk._album_op(app, {"scanId": scan_id, "planId": plan_id, "albumId": lake_alb_id, "checked": False, "expectedRevision": 0})

    archived_file = tmp_path / "archive" / "put_road_01.mov"
    archived_file.parent.mkdir(parents=True, exist_ok=True)
    archived_file.write_bytes(b"fake-video")
    original_trashed = [False]
    order: list[str] = []

    def fake_archive_batch(*, plan_id, batch_revision, members, app, key, **kwargs):
        return {"receiptId": "rcpt-road-1", "batchId": "b-road-1", "verified": True}

    def fake_load_rcpt(path):
        return {"archive_base": str(archived_file.parent), "copied_files": [{"asset_id": "put_road_01", "relative_path": "put_road_01.mov"}]}

    def fake_split(src, ranges, **kwargs):
        original_trashed[0] = True
        return {"receiptId": "split-road-1", "parts": [{"path": "p1.mov"}, {"path": "p2.mov"}]}

    def fake_undo_split(receipt_id, **kwargs):
        order.append("undo_split")
        original_trashed[0] = False
        return {"undone": True}

    def fake_undo_archive(receipt_id, *, app, key):
        order.append("undo_archive")
        if original_trashed[0]:
            raise archive_batch.ArchiveBatchError(409, "archive_missing", "归档原片还在最近删除里，核对不过")
        archived_file.unlink(missing_ok=True)
        return {"receiptId": receipt_id, "state": "undone"}

    from intake import split_long_video
    monkeypatch.setattr(archive_batch, "archive_batch", fake_archive_batch)
    monkeypatch.setattr(archive_batch, "_load_immutable_receipt", fake_load_rcpt)
    monkeypatch.setattr(archive_batch, "undo_archive_batch", fake_undo_archive)
    monkeypatch.setattr(split_long_video, "split_long_video", fake_split)
    monkeypatch.setattr(split_long_video, "undo_split", fake_undo_split)

    committed = inbox_desk._commit_op(
        app, {"scanId": scan_id, "planId": plan_id, "action": "commit", "expectedRevision": 1, "key": "c1"}
    )
    assert committed["longSplitJob"] == "split-road-1"
    assert committed["notSplit"] == []
    assert original_trashed[0] is True

    undone = inbox_desk._commit_op(
        app, {"scanId": scan_id, "planId": plan_id, "action": "undo", "commitId": committed["commitId"], "expectedRevision": 2, "key": "u1"}
    )
    assert order == ["undo_split", "undo_archive"]
    assert not archived_file.exists()
    assert undone["desk"]["lanes"]["put"] == "todo"
    assert undone["desk"]["counts"]["putDone"] == 0


def test_2_multi_album_and_multi_round_commits_undo(env_roots, monkeypatch):
    """Item 2: Commit 2 albums in one round -> undo removes both; commit 2 rounds -> undo round 2 keeps round 1."""
    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, external=True)
    app = _make_app(tmp_path)

    undone_rcpts: list[str] = []
    seq = [0]

    def fake_archive_batch(*, plan_id, batch_revision, members, app, key, **kwargs):
        seq[0] += 1
        return {"receiptId": f"rcpt-{seq[0]}", "batchId": f"b-{seq[0]}", "verified": True}

    def fake_undo_archive(receipt_id, *, app, key):
        undone_rcpts.append(receipt_id)
        return {"receiptId": receipt_id, "state": "undone"}

    monkeypatch.setattr(archive_batch, "archive_batch", fake_archive_batch)
    monkeypatch.setattr(archive_batch, "undo_archive_batch", fake_undo_archive)

    # Part A: 1 round with 2 albums -> undo removes BOTH.
    c_both = inbox_desk._commit_op(
        app, {"scanId": scan_id, "planId": plan_id, "action": "commit", "expectedRevision": 0, "key": "both"}
    )
    assert c_both["commitId"]
    assert len(c_both["receipts"]) == 2
    assert c_both["receiptId"] == c_both["receipts"][0]["receiptId"]
    inbox_desk._commit_op(
        app, {"scanId": scan_id, "planId": plan_id, "action": "undo", "commitId": c_both["commitId"], "expectedRevision": 1, "key": "undo-both"}
    )
    assert set(undone_rcpts) == {"rcpt-1", "rcpt-2"}

    # Part B: 2 separate rounds -> undo round 2 leaves round 1 intact and undoable!
    undone_rcpts.clear()
    desk_b = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    alb_1 = desk_b["albums"][0]["id"]
    alb_2 = desk_b["albums"][1]["id"]
    inbox_desk._album_op(app, {"scanId": scan_id, "planId": plan_id, "albumId": alb_2, "checked": False, "expectedRevision": 2})
    c1 = inbox_desk._commit_op(
        app, {"scanId": scan_id, "planId": plan_id, "action": "commit", "expectedRevision": 3, "key": "round-1"}
    )
    inbox_desk._album_op(app, {"scanId": scan_id, "planId": plan_id, "albumId": alb_1, "checked": False, "expectedRevision": 4})
    inbox_desk._album_op(app, {"scanId": scan_id, "planId": plan_id, "albumId": alb_2, "checked": True, "expectedRevision": 5})
    c2 = inbox_desk._commit_op(
        app, {"scanId": scan_id, "planId": plan_id, "action": "commit", "expectedRevision": 6, "key": "round-2"}
    )
    assert c1["commitId"] != c2["commitId"]

    # Undo without commitId reverts latest round (c2) only.
    u2 = inbox_desk._commit_op(
        app, {"scanId": scan_id, "planId": plan_id, "action": "undo", "expectedRevision": 7, "key": "undo-2"}
    )
    assert undone_rcpts == [c2["receipts"][0]["receiptId"]]
    assert u2["desk"]["lanes"]["put"] == "done"
    assert u2["desk"]["counts"]["putDone"] == sum(int(r.get("archivedCount") or 0) for r in c1["receipts"])

    # Round 1 is still intact and can be undone next.
    u1 = inbox_desk._commit_op(
        app, {"scanId": scan_id, "planId": plan_id, "action": "undo", "commitId": c1["commitId"], "expectedRevision": 8, "key": "undo-1"}
    )
    assert undone_rcpts == [c2["receipts"][0]["receiptId"], c1["receipts"][0]["receiptId"]]
    assert u1["desk"]["lanes"]["put"] == "todo"
    assert u1["desk"]["counts"]["putDone"] == 0


def test_3_partial_album_failure_persists_first_album_for_resume_and_undo(env_roots, monkeypatch):
    """Item 3: Out of 3 albums, album 2 fails with 507 -> album 1 is persisted; resume skips album 1, undo_all reverts album 1."""
    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, external=True, named_for_archive=True)
    # Split put_lake into 2 dates so we have 3 albums (b1, b2, b3).
    sroot = staging_root()
    scan_path = sroot / f"{scan_id}.json"
    scan_doc = json.loads(scan_path.read_text(encoding="utf-8"))
    for r in scan_doc["items"]:
        if r["assetId"].startswith("put_lake_") and int(r["assetId"].split("_")[-1]) <= 20:
            r["capturedDate"] = "2026-05-13"
            r["place"] = "海边"
    write_json_atomic(scan_path, scan_doc, random_temp=True, fsync=True)

    app = _make_app(tmp_path)
    calls: list[str] = []
    undone: list[str] = []
    fail_second = [True]

    def fake_archive_batch(*, plan_id, batch_revision, members, app, key, **kwargs):
        calls.append(key)
        if fail_second[0] and len(calls) == 2:
            raise archive_batch.ArchiveBatchError(507, "no_space", "磁盘空间不够")
        rcpt_id = f"rcpt-{key}"
        batch_id = f"b-{len(calls)}"
        _seed_fake_archive_receipt(app, rcpt_id, list(members), batch_id=batch_id, plan_id=plan_id)
        return {"receiptId": rcpt_id, "batchId": batch_id, "verified": list(members)}

    def fake_undo_archive(receipt_id, *, app, key):
        undone.append(receipt_id)
        return {"receiptId": receipt_id, "state": "undone"}

    monkeypatch.setattr(archive_batch, "archive_batch", fake_archive_batch)
    monkeypatch.setattr(archive_batch, "undo_archive_batch", fake_undo_archive)

    # Scenario A: album 2 fails -> album 1 is recorded -> resume only runs albums 2 and 3.
    with pytest.raises(Exception):
        inbox_desk.apply_desk_all(app, scan_id=scan_id, plan_id=plan_id, expected_revision=0, key="r3a")
    j_path = staging_root() / f"desk-all-{plan_id}.json"
    journal = json.loads(j_path.read_text(encoding="utf-8"))
    assert len(journal["steps"]["archive"]["archiveReceipts"]) == 1
    first_rcpt = journal["steps"]["archive"]["archiveReceipts"][0]["receiptId"]
    _, st = inbox_desk._load_desk_state(plan_id, scan_id)
    assert any(r["receiptId"] == first_rcpt for r in st["archiveReceipts"])

    fail_second[0] = False
    calls.clear()
    done = inbox_desk.apply_desk_all(app, scan_id=scan_id, plan_id=plan_id, run_id=journal["runId"], resume=True)
    assert len(calls) == 4  # Album 1 skipped, remaining 4 albums (2 initial + 2 answered-ask) ran!
    assert len(done["steps"]["archive"]["archiveReceipts"]) == 5

    # Scenario B: album 2 fails -> undo_all WITHOUT resuming still reverts album 1!
    j_path.unlink(missing_ok=True)
    (staging_root() / f"desk-state-{plan_id}.json").unlink(missing_ok=True)
    calls.clear()
    undone.clear()
    fail_second[0] = True
    with pytest.raises(Exception):
        inbox_desk.apply_desk_all(app, scan_id=scan_id, plan_id=plan_id, expected_revision=0, key="r3b")
    journal_b = json.loads(j_path.read_text(encoding="utf-8"))
    recorded_b = journal_b["steps"]["archive"]["archiveReceipts"][0]["receiptId"]
    _, st_b = inbox_desk._load_desk_state(plan_id, scan_id)
    inbox_desk.undo_desk_all(app, plan_id=plan_id, run_id=journal_b["runId"], expected_revision=st_b["revision"])
    assert undone == [recorded_b]


def test_4_missing_and_corrupt_name_plan_never_fake_done_or_none(env_roots):
    """Item 4: Missing plan -> 404 plan_missing on commit; corrupt plan -> 503 plan_unreadable on commit AND read_desk."""
    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, external=True)
    app = _make_app(tmp_path)
    plan_path = staging_root() / f"names-{plan_id}.json"

    # Corrupt JSON -> 503 plan_unreadable on both read_desk and commit.
    plan_path.write_text("{bad json", encoding="utf-8")
    st_r, b_r = inbox_desk._handle_desk(
        SimpleNamespace(app=app, headers={}), "footage.desk", {"scanId": scan_id, "planId": plan_id}
    )
    assert st_r == 503 and b_r["error"]["code"] == "plan_unreadable", (st_r, b_r)

    st_c, b_c = inbox_desk._handle_desk(
        SimpleNamespace(app=app, headers={}),
        "footage.desk.commit",
        {"scanId": scan_id, "planId": plan_id, "action": "commit", "expectedRevision": 0},
    )
    assert st_c == 503 and b_c["error"]["code"] == "plan_unreadable", (st_c, b_c)

    # Truly missing plan -> read_desk shows naming.state="none", commit returns 404 plan_missing and keeps lane="todo"!
    plan_path.unlink()
    desk_missing = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    assert desk_missing["naming"]["state"] == "none"
    st_m, b_m = inbox_desk._handle_desk(
        SimpleNamespace(app=app, headers={}),
        "footage.desk.commit",
        {"scanId": scan_id, "planId": plan_id, "action": "commit", "expectedRevision": 0},
    )
    assert st_m == 404 and b_m["error"]["code"] == "plan_missing", (st_m, b_m)
    assert inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)["lanes"]["put"] == "todo"


def test_5_long_video_not_split_reasons_and_receipt_read_error_propagates(env_roots, monkeypatch):
    """Item 5: In-use / missing archived copy reports notSplit[{assetId, why}]; receipt read failure raises 503."""
    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, external=True)
    sroot = staging_root()
    scan_path = sroot / f"{scan_id}.json"
    scan_doc = json.loads(scan_path.read_text(encoding="utf-8"))
    target_row = next(r for r in scan_doc["items"] if r["assetId"] == "put_road_01")
    target_row["duration_sec"] = 600.0
    target_row["duration_ms"] = 600_000
    write_json_atomic(scan_path, scan_doc, random_temp=True, fsync=True)
    plan_path = sroot / f"names-{plan_id}.json"
    plan_doc = json.loads(plan_path.read_text(encoding="utf-8"))
    target_name = next(n for n in plan_doc["names"] if n["assetId"] == "put_road_01")
    target_name["segments"] = [{"startMs": 0, "endMs": 60000}]
    write_json_atomic(plan_path, plan_doc, random_temp=True, fsync=True)

    app = _make_app(tmp_path)
    desk0 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    lake_alb_id = next(a["id"] for a in desk0["albums"] if a["place"] == "湖边")
    inbox_desk._album_op(app, {"scanId": scan_id, "planId": plan_id, "albumId": lake_alb_id, "checked": False, "expectedRevision": 0})
    monkeypatch.setattr(archive_batch, "archive_batch", lambda **kw: {"receiptId": "rcpt-x", "batchId": "bx", "verified": list(kw.get("members") or [])})

    # Case A: Asset is in use by a work -> notSplit includes Chinese reason.
    app.check_assets_in_use = lambda ids: {"put_road_01": ["作品A"]}
    res_in_use = inbox_desk._commit_op(
        app, {"scanId": scan_id, "planId": plan_id, "action": "commit", "expectedRevision": 1, "key": "c-inuse"}
    )
    assert res_in_use["notSplit"] and res_in_use["notSplit"][0]["assetId"] == "put_road_01"
    assert "在用" in res_in_use["notSplit"][0]["why"]

    # Case B: Receipt read fails -> raises instead of silently returning None!
    del app.check_assets_in_use
    def broken_rcpt(path):
        raise archive_batch.ArchiveBatchError(503, "receipt_unreadable", "回执坏了")
    monkeypatch.setattr(archive_batch, "_load_immutable_receipt", broken_rcpt)
    st_err, b_err = inbox_desk._handle_desk(
        SimpleNamespace(app=app, headers={}),
        "footage.desk.commit",
        {"scanId": scan_id, "planId": plan_id, "action": "commit", "expectedRevision": 2, "key": "c-err"},
    )
    assert st_err == 503 and b_err["error"]["code"] == "receipt_unreadable", (st_err, b_err)


def test_6_four_file_mutating_ops_require_expected_revision(env_roots):
    """Item 6: commit, trash, apply_all (non-resume), undo_all all reject missing expectedRevision with 422 revision_required."""
    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, external=True)
    app = _make_app(tmp_path)
    ctx = SimpleNamespace(app=app, headers={})

    # Create a fake apply_all journal so undo_all reaches the revision check instead of 404.
    write_json_atomic(
        staging_root() / f"desk-all-{plan_id}.json",
        {"runId": "run-rev-1", "scanId": scan_id, "planId": plan_id, "state": "done",
         "steps": {"answer": {"status": "pending"}, "archive": {"status": "pending"}, "trash": {"status": "pending"}},
         "revertedSteps": []},
        random_temp=True, fsync=True,
    )

    for op, body in (
        ("footage.desk.commit", {"scanId": scan_id, "planId": plan_id, "action": "commit"}),
        ("footage.desk.trash", {"scanId": scan_id, "planId": plan_id, "action": "trash"}),
        ("footage.desk.apply_all", {"scanId": scan_id, "planId": plan_id}),
        ("footage.desk.undo_all", {"planId": plan_id, "runId": "run-rev-1"}),
    ):
        status, resp = inbox_desk._handle_desk(ctx, op, body)
        assert status == 422 and resp["error"]["code"] == "revision_required", (op, status, resp)


def test_f40_clean_box_frame_size_notes_and_unreadable_errors(env_roots, monkeypatch):
    """F40 10 & 11: cleanBox items include frame & real size/notes; unreadable deps emit explicit error fields."""
    from intake import archive_eviction
    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, external=True)
    app = _make_app(tmp_path)

    # Healthy desk must NOT include error fields.
    desk_ok = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    assert "workOptionsError" not in desk_ok
    assert "goneError" not in desk_ok
    assert "error" not in desk_ok["cleanBox"]
    assert "lastCommit" in desk_ok and desk_ok["lastCommit"] is None

    # Mock cleanable entries matching archive_eviction.list_cleanable's real schema ("size", not "bytes").
    idx = asset_library_index.empty_index()
    idx, _ = asset_library_index.upsert_asset(idx, {
        "asset_id": "master_ceremony",
        "title": "典礼原片.mp4",
        "category": "video",
        "card_path": "cards/master_ceremony.asset.md",
        "source_project": None,
        "source": "batch:b1",
        "source_relative_path": "素材归档/2026/20260515_典礼/典礼原片.mp4",
        "source_sha256": "a" * 64,
        "source_size": 1_760_000_000,
        "public_status": "internal",
        "place": "典礼",
        "notes": "",
        "tags": [],
        "uses": [],
        "cuts": [],
        "icloud_copy": None,
    })
    asset_library_index.save_index(app.asset_index_path, idx)
    monkeypatch.setattr(archive_eviction, "list_cleanable", lambda *a, **kw: {
        archive_eviction.CLEAN_KIND_EXACT_DUP: [
            {"assetId": "dup_1", "title": "d1.jpg", "relativePath": "a/d1.jpg", "sha256": "1" * 64,
             "size": 10_000_000, "canClean": True, "keepAssetId": "keep_1"},
            {"assetId": "dup_2", "title": "d2.jpg", "relativePath": "a/d2.jpg", "sha256": "2" * 64,
             "size": 28_000_000, "canClean": True, "keepAssetId": "keep_1"},
        ],
        archive_eviction.CLEAN_KIND_TOO_SHORT: [
            {"assetId": "short_1", "title": "s1.mp4", "relativePath": "a/s1.mp4", "sha256": "3" * 64,
             "size": 500_000, "canClean": True, "durationSec": 0.6},
        ],
        archive_eviction.CLEAN_KIND_PROXY: [
            {"assetId": "proxy_1", "title": "p1.lrf", "relativePath": "a/p1.lrf", "sha256": "4" * 64,
             "size": 1_760_000_000, "canClean": True, "masterAssetId": "master_ceremony"},
        ],
        "counts": {},
    })
    desk_cb = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    groups = {g["key"]: g for g in desk_cb["cleanBox"]["groups"]}
    assert groups["exact_dup"]["bytes"] == 38_000_000
    assert groups["exact_dup"]["note"] == "2 张，38 MB，会留下最早的一张"
    assert groups["exact_dup"]["items"][0]["frame"] == f"/api/footage/frame/{scan_id}/dup_1?v={'1' * 8}"
    assert groups["too_short"]["note"] == "1 段，500 KB，0.6 秒，像是误按"
    assert groups["proxy_has_master"]["note"] == "1 段，1.76 GB，原件在「典礼」里"

    # BE-11: unreadable projects / cleanable / recent trashed report distinct Chinese error fields.
    def _boom(*a, **kw):
        raise RuntimeError("disk gone")

    monkeypatch.setattr(inbox_desk, "_cached_assets_in_use", lambda *a, **kw: {})
    monkeypatch.setattr(app.store, "list_projects", _boom)
    monkeypatch.setattr(archive_eviction, "list_cleanable", lambda *a, **kw: (_ for _ in ()).throw(
        archive_eviction.ArchiveEvictionError(503, "index_unreadable", "库里多余的素材读不到")
    ))
    monkeypatch.setattr(archive_eviction, "list_recent_trashed", lambda *a, **kw: (_ for _ in ()).throw(
        archive_eviction.ArchiveEvictionError(503, "ledger_unreadable", "最近移走的记录读不到")
    ))
    desk_err = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    assert desk_err["workOptionsError"] == "作品列表读不到，暂时没法选放进哪件作品。"
    assert desk_err["cleanBox"]["error"] == "库里多余的素材读不到"
    assert desk_err["goneError"] == "最近移走的记录读不到"


def test_f40_r2_split_error_records_not_split_and_continues(env_roots, monkeypatch):
    """F40-r2 Item 3: split_long_video failure records notSplit, keeps archive, proceeds to take and next album."""
    from intake import split_long_video
    from studio.project_store import ProjectStore

    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, external=True)
    sroot = staging_root()
    scan_path = sroot / f"{scan_id}.json"
    scan_doc = json.loads(scan_path.read_text(encoding="utf-8"))
    target_row = next(r for r in scan_doc["items"] if r["assetId"] == "put_road_01")
    target_row["duration_sec"] = 600.0
    target_row["duration_ms"] = 600_000
    write_json_atomic(scan_path, scan_doc, random_temp=True, fsync=True)
    plan_path = sroot / f"names-{plan_id}.json"
    plan_doc = json.loads(plan_path.read_text(encoding="utf-8"))
    target_name = next(n for n in plan_doc["names"] if n["assetId"] == "put_road_01")
    target_name["segments"] = [{"startMs": 0, "endMs": 60000}]
    write_json_atomic(plan_path, plan_doc, random_temp=True, fsync=True)

    app = _make_app(tmp_path)
    app.store = ProjectStore(tmp_path / "state")
    work = app.store.create_project(title="山路作品")
    desk0 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    road_alb = next(a for a in desk0["albums"] if a["place"] == "山路")
    inbox_desk._album_op(app, {
        "scanId": scan_id, "planId": plan_id, "albumId": road_alb["id"],
        "toWork": {"id": work["id"]}, "expectedRevision": 0,
    })

    archived_albums: list[str] = []
    taken_albums: list[str] = []

    def fake_archive_batch(*, plan_id, batch_revision, members, app, key, **kwargs):
        archived_albums.append(key)
        rcpt_id = f"rcpt-{len(archived_albums)}"
        _seed_fake_archive_receipt(app, rcpt_id, list(members), batch_id=f"b-{len(archived_albums)}", plan_id=plan_id)
        return {"receiptId": rcpt_id, "batchId": f"b-{len(archived_albums)}", "verified": list(members)}

    def fake_split(*args, **kwargs):
        raise split_long_video.SplitLongVideoError(500, "ffmpeg_failed", "切视频时编码器报错了，先整段留着")

    def fake_take_assets(app, project_id, items, *, key, ask_id=None):
        taken_albums.append(key)
        return {
            "receiptId": f"take-{len(taken_albums)}",
            "projectId": project_id,
            "title": "山路作品",
            "revision": 1,
            "copies": [],
            "skipped": [],
        }

    dummy_archived = media / "dummy_long.mp4"
    dummy_archived.write_bytes(b"mp4")
    monkeypatch.setattr(archive_batch, "archive_batch", fake_archive_batch)
    monkeypatch.setattr(inbox_desk, "_find_archived_copy_path", lambda app, rcpt_id, aid: dummy_archived)
    monkeypatch.setattr(split_long_video, "split_long_video", fake_split)
    monkeypatch.setattr(inbox_desk.take_assets, "take_assets", fake_take_assets)

    res = inbox_desk._commit_op(
        app, {"scanId": scan_id, "planId": plan_id, "action": "commit", "expectedRevision": 1, "key": "r2-split-err"}
    )
    assert len(archived_albums) == 2
    assert len(taken_albums) == 1
    assert any(n["assetId"] == "put_road_01" and "编码器报错" in n["why"] for n in res["notSplit"]), res["notSplit"]


def test_f40_r2_take_items_unreadable_receipt_records_not_taken(env_roots, monkeypatch):
    """F40-r2 Item 4: unreadable archive/split receipt in _take_items_from_receipts records notTaken instead of crashing."""
    from studio.project_store import ProjectStore

    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, external=True)
    app = _make_app(tmp_path)
    app.store = ProjectStore(tmp_path / "state")
    work = app.store.create_project(title="读回执失败测试")
    desk0 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    for idx, alb in enumerate(desk0["albums"]):
        inbox_desk._album_op(app, {
            "scanId": scan_id, "planId": plan_id, "albumId": alb["id"],
            "toWork": {"id": work["id"]}, "expectedRevision": idx,
        })

    def fake_archive_batch(*, plan_id, batch_revision, members, app, key, **kwargs):
        return {"receiptId": f"rcpt-{key}", "batchId": f"b-{key}", "verified": list(members)}

    def broken_load(path):
        raise archive_batch.ArchiveBatchError(503, "receipt_unreadable", "归档回执损坏读不到")

    monkeypatch.setattr(archive_batch, "archive_batch", fake_archive_batch)
    monkeypatch.setattr(archive_batch, "_load_immutable_receipt", broken_load)

    res = inbox_desk._commit_op(
        app, {"scanId": scan_id, "planId": plan_id, "action": "commit", "expectedRevision": len(desk0["albums"]), "key": "r2-rcpt-err"}
    )
    assert len(res["notTaken"]) == len(desk0["albums"]), res["notTaken"]
    assert all("归档回执损坏读不到" in nt["why"] for nt in res["notTaken"])


def test_f40_r2_done_summary_skipped_count_and_take_without_commit_id(env_roots, monkeypatch):
    """F40-r2 Item 11: doneSummary counts skipped existing items, adds albumId/commitId to notTaken, and action:take retries all commits."""
    from studio.project_store import ProjectStore

    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, external=True)
    app = _make_app(tmp_path)
    app.store = ProjectStore(tmp_path / "state")
    ws_dir = media / "projects" / "r2-item11"
    ws_dir.mkdir(parents=True, exist_ok=True)
    work = app.store.create_project(title="已存在跳过测试", local_workspace=str(ws_dir))
    ws = app.store.local_workspace_path(work["id"])
    # Place 2 real files referenced by take_receipt.items (copies=[]).
    rel1 = "unclassified/20260515_山路/a.jpg"
    rel2 = "unclassified/20260515_山路/b.jpg"
    (ws / rel1).parent.mkdir(parents=True, exist_ok=True)
    (ws / rel1).write_bytes(b"aa")
    (ws / rel2).write_bytes(b"bb")

    desk0 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    alb1, alb2 = desk0["albums"][0], desk0["albums"][1]
    _seed_fake_archive_receipt(app, "ar-1", alb1["memberIds"][:1], batch_id="b1", plan_id=plan_id)
    _seed_fake_archive_receipt(app, "ar-2", alb2["memberIds"][:1], batch_id="b2", plan_id=plan_id)

    # Seed a take receipt with empty copies but 2 existing files in items.
    t_rcpt = {
        "schema_version": 1,
        "receipt_id": "take-skip-all",
        "key": "k-skip",
        "project_id": work["id"],
        "title": work["title"],
        "workspace_path": str(ws),
        "usage_revision": 1,
        "usage_existed_before": True,
        "created_work": False,
        "copies": [],
        "skipped": [{"assetId": "x1", "why": "作品里已经有了"}, {"assetId": "x2", "why": "作品里已经有了"}],
        "items": [
            {"assetId": "x1", "path": rel1, "sha256": "1" * 64},
            {"assetId": "x2", "path": rel2, "sha256": "2" * 64},
        ],
        "added_ranges_by_asset": {},
        "added_at": "2026-12-25T00:00:00Z",
        "created_at": "2026-12-25T00:00:00Z",
    }
    t_rcpt["digest"] = inbox_desk.take_assets._receipt_digest(t_rcpt)
    write_json_atomic(inbox_desk.take_assets._receipt_path(app, "take-skip-all"), t_rcpt, random_temp=True)

    st_path, st = inbox_desk._load_desk_state(plan_id, scan_id)
    st["commits"] = [
        {
            "commitId": "c-old",
            "archiveReceipts": [{"albumId": alb1["id"], "planId": plan_id, "receiptId": "ar-1", "archivedCount": 1, "toWork": {"id": work["id"], "title": work["title"]}, "next": "take"}],
            "splitReceipts": [],
            "notSplit": [],
            "takeReceipts": [],
            "notTaken": [{"albumId": alb1["id"], "title": work["title"], "why": "旧失败"}],
            "createdWorks": {},
            "takeKeys": {},
        },
        {
            "commitId": "c-new",
            "archiveReceipts": [{"albumId": alb2["id"], "planId": plan_id, "receiptId": "ar-2", "archivedCount": 1, "toWork": {"id": work["id"], "title": work["title"]}, "next": "take"}],
            "splitReceipts": [],
            "notSplit": [],
            "takeReceipts": [],
            "notTaken": [{"albumId": alb2["id"], "title": work["title"], "why": "新失败"}],
            "createdWorks": {},
            "takeKeys": {},
        },
    ]
    st["lanes"] = {"ask": "done", "put": "done", "cut": "done"}
    inbox_desk._sync_flat_receipts(st)
    inbox_desk._bump_and_save(st_path, st)

    desk_before = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    # lastCommit.notTaken ONLY shows the latest commit (c-new).
    assert [n["albumId"] for n in desk_before["lastCommit"]["notTaken"]] == [alb2["id"]]
    # doneSummary.notTaken includes BOTH commits with albumId and commitId.
    ds_nt = desk_before["doneSummary"]["notTaken"]
    assert {(n["commitId"], n["albumId"]) for n in ds_nt} == {("c-old", alb1["id"]), ("c-new", alb2["id"])}

    t_rcpt_2 = {
        "schema_version": 1,
        "receipt_id": "take-empty-2",
        "key": "k-empty-2",
        "project_id": work["id"],
        "title": work["title"],
        "workspace_path": str(ws),
        "usage_revision": 1,
        "usage_existed_before": True,
        "created_work": False,
        "copies": [],
        "skipped": [],
        "items": [],
        "added_ranges_by_asset": {},
        "added_at": "2026-12-25T00:00:00Z",
        "created_at": "2026-12-25T00:00:00Z",
    }
    t_rcpt_2["digest"] = inbox_desk.take_assets._receipt_digest(t_rcpt_2)
    write_json_atomic(inbox_desk.take_assets._receipt_path(app, "take-empty-2"), t_rcpt_2, random_temp=True)

    # action:"take" WITHOUT commitId retries BOTH commits!
    retried_keys: list[str] = []

    def fake_take(app, project_id, items, *, key, ask_id=None):
        retried_keys.append(key)
        rid = "take-skip-all" if len(retried_keys) == 1 else "take-empty-2"
        return {
            "receiptId": rid,
            "projectId": project_id,
            "title": work["title"],
            "revision": 2,
            "copies": [],
            "skipped": [],
        }

    monkeypatch.setattr(inbox_desk.take_assets, "take_assets", fake_take)
    take_res = inbox_desk._commit_op(
        app, {"scanId": scan_id, "planId": plan_id, "action": "take", "expectedRevision": desk_before["revision"], "key": "retry-all"}
    )
    assert take_res["notTaken"] == []
    assert len(retried_keys) == 2

    # doneSummary.works[].count counts items really present on disk (including skipped ones!).
    ds_after = take_res["desk"]["doneSummary"]
    w_entry = next(w for w in ds_after["works"] if w["id"] == work["id"])
    assert w_entry["count"] == 2, w_entry


def test_album_event_roundtrip(env_roots):
    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, external=True)
    app = _make_app(tmp_path)
    ref = {"scanId": scan_id, "planId": plan_id}
    plan_path = staging_root() / f"names-{plan_id}.json"
    legacy = json.loads(plan_path.read_text(encoding="utf-8"))
    for entry in legacy["names"]:
        entry.pop("event", None)
    write_json_atomic(plan_path, legacy, random_temp=True, fsync=True)
    desk = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    album = desk["albums"][0]
    assert album["place"] and album["event"] == "" and album["missingEvent"]
    with pytest.raises(inbox_desk.DeskError, match="还差事件"):
        inbox_desk._commit_albums(app, scan_id, plan_id, desk, {}, {})
    inbox_desk._album_op(app, {**ref, "albumId": album["id"], "event": "散步", "expectedRevision": 0})
    refreshed = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    updated = next(a for a in refreshed["albums"] if a["id"] == album["id"])
    assert updated["event"] == "散步"
    assert updated["missingEvent"] is False


@pytest.fixture
def partial_archive_desk(env_roots, monkeypatch):
    from media_ops.rename_media_file import _plan_id_for_value

    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, external=True)
    members = ["put_lake_01", "put_lake_02", "put_road_01"]
    scan_path = staging_root() / f"{scan_id}.json"
    scan = json.loads(scan_path.read_text(encoding="utf-8"))
    scan["items"] = [row for row in scan["items"] if row["assetId"] in members]
    write_json_atomic(scan_path, scan, random_temp=True, fsync=True)
    original_path = staging_root() / f"names-{plan_id}.json"
    plan = json.loads(original_path.read_text(encoding="utf-8"))
    plan["members"] = members
    plan["names"] = [entry for entry in plan["names"] if entry["assetId"] in members]
    for entry in plan["names"]:
        if entry["assetId"] == "put_lake_01":
            entry["event"] = "划船"
        if entry["assetId"] == "put_road_01":
            entry.pop("event")
    plan_id = _plan_id_for_value({"scanId": scan_id, "batchId": plan.get("batchId")})
    plan["planId"] = plan_id
    write_json_atomic(staging_root() / f"names-{plan_id}.json", plan, random_temp=True, fsync=True)
    app = _make_app(tmp_path)
    archived = []

    def archive_only_ready_album(*, members, **kwargs):
        archived.append(list(members))
        _seed_fake_archive_receipt(app, "only-lake", list(members), batch_id="lake", plan_id=plan_id)
        return {"receiptId": "only-lake", "batchId": "lake", "verified": True}

    monkeypatch.setattr(archive_batch, "archive_batch", archive_only_ready_album)
    return app, scan_id, plan_id, archived


def test_mixed_events_partial_archive_and_legacy_place(partial_archive_desk):
    app, scan_id, plan_id, archived = partial_archive_desk
    ref = {"scanId": scan_id, "planId": plan_id}
    assert inbox_desk._item_place({"placeOrEvent": "旧街"}) == "旧街"
    desk = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    lake = next(a for a in desk["albums"] if a["place"] == "湖边")
    road = next(a for a in desk["albums"] if a["place"] == "山路")
    assert lake["eventMixed"] and lake["event"] == "" and not lake["missingEvent"]
    assert road["sampleParts"]["place"] == "山路"
    assert road["sampleParts"]["event"] == ""
    assert road["sampleParts"]["picture"] == "画面put_road_01"
    assert road["missingEventCount"] == 1
    result = inbox_desk._commit_op(app, {**ref, "action": "commit", "expectedRevision": 0, "key": "mixed"})
    assert len(archived) == 1
    assert set(archived[0]) == {"put_lake_01", "put_lake_02"}
    assert [r["albumId"] for r in result["receipts"]] == [lake["id"]]
    assert result["skippedAlbums"] == [{"albumId": road["id"], "missing": ["还差事件"]}]
    # 替身不写素材库索引，已入库相册从台面消失由 tests/test_inbox_browser_walk.py 覆盖。
    remaining_road = next(a for a in result["desk"]["albums"] if a["id"] == road["id"])
    assert remaining_road["missingEventCount"] == 1


def test_apply_all_archives_complete_album_and_reports_missing_event(partial_archive_desk):
    app, scan_id, plan_id, archived = partial_archive_desk
    desk = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    assert len(desk["albums"]) == 2
    lake = next(a for a in desk["albums"] if a["place"] == "湖边")
    road = next(a for a in desk["albums"] if a["place"] == "山路")
    result = inbox_desk.apply_desk_all(
        app, scan_id=scan_id, plan_id=plan_id, expected_revision=desk["revision"], key="partial-auto"
    )

    assert len(archived) == 1
    assert set(archived[0]) == {"put_lake_01", "put_lake_02"}
    assert [r["albumId"] for r in result["steps"]["archive"]["archiveReceipts"]] == [lake["id"]]
    assert result["skippedAlbums"] == [{"albumId": road["id"], "missing": ["还差事件"]}]
    # 替身不写素材库索引，已入库相册从台面消失由 tests/test_inbox_browser_walk.py 覆盖。
    remaining_road = next(a for a in result["desk"]["albums"] if a["id"] == road["id"])
    assert remaining_road["missingEventCount"] == 1


def test_note_place_before_event():
    from intake.batch_note import render_batch_note_markdown

    note = render_batch_note_markdown({"place": "湖边", "event": "划船"})
    assert note.index("地点：湖边") < note.index("事件：划船")


def test_selected_album_tell_commit(partial_archive_desk):
    app, scan_id, plan_id, archived = partial_archive_desk
    desk = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    road = next(a for a in desk["albums"] if a["place"] == "山路")
    ref = f"{plan_id}/{road['id']}"
    target = inbox_desk._told_target(app, "put", ref)
    key = f"{road['id']}:event"
    assert target["selectedBatch"] == road["id"] and key in target["fields"]
    rev, _ = inbox_desk._apply_told_fields(app, "put", ref, [{"key": key, "to": "骑行"}])
    result = inbox_desk._commit_op(app, {"planId": plan_id, "scanId": scan_id, "action": "commit",
                                      "albumId": road["id"], "expectedRevision": rev, "key": "single"})
    assert [r["albumId"] for r in result["receipts"]] == [road["id"]]
    assert len(archived) == 1


def test_three_fields_edit_clear_undo_refresh_and_preview_parity(env_roots):
    from types import SimpleNamespace
    from scripts.intake import told_sentence as ts

    tmp_path, media = env_roots
    scan_id, plan_id, _ = _write_148_fixture(media, external=True)
    app = _make_app(tmp_path)
    app.state_dir = tmp_path / "desk-state"
    ctx = SimpleNamespace(app=app, headers={})

    desk0 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    lake = next(a for a in desk0["albums"] if a["place"] == "湖边")
    item0 = lake["scenes"][0]["items"][0]
    aid0 = item0["assetId"]
    orig_date = item0["date"]
    assert orig_date == "2026-05-14"
    assert item0["time"] == ""
    assert item0["seq"] is None
    assert item0["autoSeq"]
    orig_preview = inbox_desk._preview_op(app, {
        "scanId": scan_id,
        "planId": plan_id,
        "assetId": aid0,
        "fields": {},
    })
    assert orig_preview["name"].startswith("20260514_湖边_郊游_画面put_lake_01_")

    # 1) Read-only preview returns exact backend filename without mutating revision
    rev_before = desk0["revision"]
    prev = inbox_desk._preview_op(app, {
        "scanId": scan_id,
        "planId": plan_id,
        "assetId": aid0,
        "fields": {"place": "大鹏海边", "event": "看日出", "what": "踩浪", "date": "2026-06-01", "time": "06:30", "seq": 5},
    })
    assert prev["name"].startswith("20260601_大鹏海边_看日出_踩浪_05.")
    assert "0630" not in prev["name"]
    assert inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)["revision"] == rev_before

    # 2) Apply three fields on single item -> matches preview byte-for-byte, survives refresh
    applied = ts.apply_sentence(
        "one",
        f"{plan_id}/{aid0}",
        [
            {"key": "place", "to": "大鹏海边", "by": "human"},
            {"key": "event", "to": "看日出", "by": "human"},
            {"key": "what", "to": "踩浪", "by": "human"},
            {"key": "date", "to": "2026-06-01", "by": "human"},
            {"key": "time", "to": "06:30", "by": "human"},
            {"key": "seq", "to": 5, "by": "human"},
        ],
        expected_revision=rev_before,
        ctx=ctx,
    )
    desk1 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    it1 = next(it for a in desk1["albums"] for sc in a["scenes"] for it in sc["items"] if it["assetId"] == aid0)
    assert it1["fileName"] == prev["name"]
    assert it1["date"] == "2026-06-01" and it1["time"] == "06:30" and it1["seq"] == 5

    # 3) Undo reverts all three fields together and restores original rendered filename
    ts.undo_sentence(applied["undoToken"], ctx=ctx)
    desk2 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    it2 = next(it for a in desk2["albums"] for sc in a["scenes"] for it in sc["items"] if it["assetId"] == aid0)
    assert it2["date"] == orig_date and it2["time"] == "" and it2["seq"] is None
    assert it2["fileName"] == orig_preview["name"]

    # 4) Album seqStart + date + time edit, refresh persistence, and clear back to auto
    ref_album = f"{plan_id}/{lake['id']}"
    alb_applied = ts.apply_sentence(
        "put",
        ref_album,
        [
            {"key": f"{lake['id']}:date", "to": "2026-07-02", "by": "human"},
            {"key": f"{lake['id']}:time", "to": "09:15", "by": "human"},
            {"key": f"{lake['id']}:seq", "to": 5, "by": "human"},
        ],
        expected_revision=desk2["revision"],
        ctx=ctx,
    )
    desk3 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    lake3 = next(a for a in desk3["albums"] if a["id"] == lake["id"])
    assert lake3["date"] == "20260702" and lake3["time"] == "09:15" and lake3["seqStart"] == 5
    lake3_items = [it for sc in lake3["scenes"] for it in sc["items"]]
    assert lake3_items[0]["seq"] == 5 and lake3_items[1]["seq"] == 6

    # Clear back to auto
    ts.apply_sentence(
        "put",
        ref_album,
        [
            {"key": f"{lake['id']}:date", "to": None, "by": "human"},
            {"key": f"{lake['id']}:time", "to": None, "by": "human"},
            {"key": f"{lake['id']}:seq", "to": None, "by": "human"},
        ],
        expected_revision=desk3["revision"],
        ctx=ctx,
    )
    desk4 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    lake4 = next(a for a in desk4["albums"] if a["id"] == lake["id"])
    assert lake4["date"] == "20260514" and lake4["time"] == "" and lake4["seqStart"] is None
    assert all(it["seq"] is None and it["time"] == "" for sc in lake4["scenes"] for it in sc["items"])


def test_album_seq_start_groups_live_photo_pairs_without_skipping_and_undoes(env_roots):
    from types import SimpleNamespace
    from media_ops.rename_media_file import draft_names
    from scripts.intake import told_sentence as ts

    tmp_path, media = env_roots
    scan_id = "e" * 64
    base_dir = Path("/Volumes/FakeCardTest/DCIM")
    rows = [
        {
            "media_id": "lp_still",
            "assetId": "lp_still",
            "group_id": "live:1",
            "live_photo_role": "still",
            "sha256": _sha("lp_still"),
            "filename": "IMG_0001.heic",
            "extension": ".heic",
            "relative_path": "IMG_0001.heic",
            "absolute_path": str(base_dir / "IMG_0001.heic"),
            "media_type": "image",
            "bytes": 4_000_000,
            "captured_local": "2026-05-14T08:00:00",
            "place": "湖边",
        },
        {
            "media_id": "lp_mov",
            "assetId": "lp_mov",
            "group_id": "live:1",
            "live_photo_role": "video",
            "sha256": _sha("lp_mov"),
            "filename": "IMG_0001.mov",
            "extension": ".mov",
            "relative_path": "IMG_0001.mov",
            "absolute_path": str(base_dir / "IMG_0001.mov"),
            "media_type": "video",
            "bytes": 6_000_000,
            "duration_sec": 3.0,
            "duration_ms": 3000,
            "captured_local": "2026-05-14T08:00:00",
            "place": "湖边",
        },
        {
            "media_id": "raw_jpg",
            "assetId": "raw_jpg",
            "group_id": "pair:2",
            "sha256": _sha("raw_jpg"),
            "filename": "IMG_0002.jpg",
            "extension": ".jpg",
            "relative_path": "IMG_0002.jpg",
            "absolute_path": str(base_dir / "IMG_0002.jpg"),
            "media_type": "image",
            "bytes": 5_000_000,
            "captured_local": "2026-05-14T08:01:00",
            "place": "湖边",
        },
        {
            "media_id": "raw_dng",
            "assetId": "raw_dng",
            "group_id": "pair:2",
            "sha256": _sha("raw_dng"),
            "filename": "IMG_0002.dng",
            "extension": ".dng",
            "relative_path": "IMG_0002.dng",
            "absolute_path": str(base_dir / "IMG_0002.dng"),
            "media_type": "image",
            "bytes": 18_000_000,
            "captured_local": "2026-05-14T08:01:00",
            "place": "湖边",
        },
        {
            "media_id": "single_3",
            "assetId": "single_3",
            "sha256": _sha("single_3"),
            "filename": "IMG_0003.jpg",
            "extension": ".jpg",
            "relative_path": "IMG_0003.jpg",
            "absolute_path": str(base_dir / "IMG_0003.jpg"),
            "media_type": "image",
            "bytes": 4_000_000,
            "captured_local": "2026-05-14T08:02:00",
            "place": "湖边",
        },
    ]
    write_json_atomic(
        staging_root() / f"{scan_id}.json",
        {"scanId": scan_id, "sourceKind": "camera_card", "source_root": str(base_dir), "items": rows, "incomplete": False},
        random_temp=True,
        fsync=True,
    )
    plan = draft_names(
        scan_id,
        place="湖边",
        manual=[
            {"assetId": "lp_still", "event": "散步", "picture": "晨光", "seq": 2, "confirmed": True},
            {"assetId": "raw_jpg", "event": "散步", "picture": "晨光", "confirmed": True},
            {"assetId": "single_3", "event": "散步", "picture": "晨光", "confirmed": True},
        ],
    )
    plan_id = plan["planId"]
    app = _make_app(tmp_path)
    app.state_dir = tmp_path / "desk-state"
    ctx = SimpleNamespace(app=app, headers={})

    desk0 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    alb0 = desk0["albums"][0]
    orig_by_id = {it["assetId"]: (it["fileName"], it["seq"]) for sc in alb0["scenes"] for it in sc["items"]}
    assert orig_by_id["lp_still"][0] == "20260514_湖边_散步_晨光_02.heic"
    assert orig_by_id["lp_mov"][0] == "20260514_湖边_散步_晨光_02.mov"
    assert orig_by_id["lp_still"][1] == 2

    # 3 naming units (5 files): 998 overflows (998,999,1000) in both _preview_op and _album_op; 997 succeeds
    with pytest.raises(inbox_desk.DeskError) as exc_prev:
        inbox_desk._preview_op(app, {"scanId": scan_id, "planId": plan_id, "albumId": alb0["id"], "fields": {"seq": 998}})
    assert exc_prev.value.status == 422
    with pytest.raises(inbox_desk.DeskError) as exc_alb:
        inbox_desk._album_op(app, {"scanId": scan_id, "planId": plan_id, "albumId": alb0["id"], "seqStart": 998, "expectedRevision": desk0["revision"]})
    assert exc_alb.value.status == 422
    ok_997 = inbox_desk._preview_op(app, {"scanId": scan_id, "planId": plan_id, "albumId": alb0["id"], "fields": {"seq": 997}})
    assert [n["seq"] for n in ok_997["names"]] == ["997", "997", "998", "998", "999"]

    # Starting from 5 produces continuous 05, 06, 07 across the 3 naming units
    preview5 = inbox_desk._preview_op(app, {"scanId": scan_id, "planId": plan_id, "albumId": alb0["id"], "fields": {"seq": 5}})
    preview_map = {n["assetId"]: n["name"] for n in preview5["names"]}
    assert preview_map == {
        "lp_still": "20260514_湖边_散步_晨光_05.heic",
        "lp_mov": "20260514_湖边_散步_晨光_05.mov",
        "raw_jpg": "20260514_湖边_散步_晨光_06.jpg",
        "raw_dng": "20260514_湖边_散步_晨光_06.dng",
        "single_3": "20260514_湖边_散步_晨光_07.jpg",
    }

    applied = ts.apply_sentence(
        "put",
        f"{plan_id}/{alb0['id']}",
        [{"key": f"{alb0['id']}:seq", "to": 5, "by": "human"}],
        expected_revision=desk0["revision"],
        ctx=ctx,
    )
    desk1 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    alb1 = desk1["albums"][0]
    saved_map = {it["assetId"]: it["fileName"] for sc in alb1["scenes"] for it in sc["items"]}
    assert saved_map == preview_map

    # Undo restores every unit back to original (including lp_still's prior manual seq=2)
    ts.undo_sentence(applied["undoToken"], ctx=ctx)
    desk2 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    alb2 = desk2["albums"][0]
    restored_by_id = {it["assetId"]: (it["fileName"], it["seq"]) for sc in alb2["scenes"] for it in sc["items"]}
    assert alb2["seqStart"] is None
    assert restored_by_id == orig_by_id



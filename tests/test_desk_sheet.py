"""Tests for S13: Planning Desk script copy, debounce/retry flush, merge, settle, put, and resume."""
from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest
from PIL import Image

from scripts.atomic_write import write_text_atomic
from scripts.bridge.openclaw_product_contract import video_digest
from studio.constants import RUN_RECORD_SCHEMA
from studio.desk import cli
from studio.desk.registry import Registry
from studio.direct import handoff_contract
from studio.project_store import ProjectStore
from studio.routes import RequestContext, script as script_routes
from studio.script_sheet import desk_port as dp
from studio.script_sheet import service
from studio.server import serve
from tests import fake_planning_desk as fake

FAKE_SCRIPT = str(Path(fake.__file__).resolve())


def _make_delivered_fixture(
    tmp_path: Path,
    monkeypatch,
    *,
    work_id: str = "w_demo",
    device_id: str = "dev-1",
    job_id: str = "job-s13-1",
    segments: list[dict[str, str]] | None = None,
    with_shots_dialogue: list[str] | None = None,
):
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = media_root / "pieces" / "proj-ws"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))

    store = ProjectStore(state_dir)
    project = store.create_project(title="断更一个月的复盘", platform="抖音", local_workspace=str(ws))
    pid = project["id"]
    rev = project["revision"]
    store.save_blocks(
        pid,
        "script",
        [
            {"id": "local-1", "title": "开头", "body": "本机旧正文一。\n本机旧正文二。", "locked": False},
        ],
        base_version=project["documents"]["script"]["version"],
        actor="user",
        reason="seed",
    )
    project = store.get_project(pid)
    rev = project["revision"]

    mx_identity = {
        "job_id": job_id,
        "work_id": work_id,
        "work_revision": 1,
        "project_id": pid,
        "project_revision": rev,
        "catalog_digest": "cat-digest-1",
        "confirmation_ref": "conf-ref-1",
    }
    mx_payload = {"identity": mx_identity, "scope": "test"}
    digest = video_digest(mx_payload)
    mx = {**mx_payload, "handoff_digest": digest}

    descriptor: dict = {
        "scope": "video_handoff_v1",
        "binding_id": "bind-1",
        "binding_generation": 1,
        "identity": {
            "jobId": job_id,
            "publicVariantId": work_id,
            "workRevision": 1,
            "photoProjectId": pid,
            "photoProjectRevision": rev,
            "catalogDigest": "cat-digest-1",
            "confirmationRef": "conf-ref-1",
        },
        "mxHandoff": mx,
        "shots": [
            {
                "shot": {"shotId": f"s{i}", "startSeconds": i * 2.0, "endSeconds": (i + 1) * 2.0},
                "dialogue": line,
                "subtitle": line,
                "camera": "近景",
                "audio": "原声",
                "visual": {"text": "画面"},
            }
            for i, line in enumerate(with_shots_dialogue or ["交稿里的第一句。", "交稿里的第二句。"], 1)
        ],
    }
    if segments is not None:
        descriptor["segments"] = segments

    desc_path = ws / "video-inputs" / job_id / "video.json"
    write_text_atomic(desc_path, json.dumps(descriptor, ensure_ascii=False))

    record = {
        "schema": RUN_RECORD_SCHEMA,
        "job_id": job_id,
        "device_id": device_id,
        "project_id": pid,
        "project_revision": rev,
        "project_root_ref": "pieces/proj-ws",
        "workspace_ref": "pieces/proj-ws",
        "binding_id": "bind-1",
        "binding_generation": 1,
        "confirmation_ref": "conf-ref-1",
        "input_ref": f"video-inputs/{job_id}/video.json",
        "catalog_digest": "cat-digest-1",
        "identity": mx_identity,
        "handoff_digest": digest,
        "steps": [],
        "candidate_ref": "cand-1",
        "request_id": "req-s13-1",
        "source_refs": [],
        "delivered_at": "2026-12-25T00:00:00Z",
    }
    rec_path = handoff_contract.run_record_path(handoff_contract.selection_root(media_root), job_id)
    write_text_atomic(rec_path, json.dumps(record, ensure_ascii=False))

    # Setup fake Planning Desk state with 4 segments
    desk_state_path = tmp_path / "desk_state.json"
    desk_state = fake.default_state()
    four_segs = [
        {"id": "p_111111111111", "text": "第一段原文。"},
        {"id": "p_222222222222", "text": "第二段原文。"},
        {"id": "p_333333333333", "text": "第三段原文。"},
        {"id": "p_444444444444", "text": "第四段原文。"},
    ]
    desk_state["works"][work_id]["segments"] = four_segs
    desk_state["works"][work_id]["history"] = {"1": [dict(s) for s in four_segs]}
    fake.write_state(desk_state_path, desk_state)

    app = SimpleNamespace(
        store=store,
        planning_command=[sys.executable, FAKE_SCRIPT, "--state", str(desk_state_path)],
        desk_hooks=SimpleNamespace(approval_session=None),
    )
    return app, store, pid, rev, desk_state_path, desc_path, rec_path


@pytest.fixture(autouse=True)
def _cancel_leaked_desk_sheet_timers():
    from studio.script_sheet import desk_sheet

    yield
    with desk_sheet._LOCKS_GUARD:
        timers = list(desk_sheet._TIMERS.values())
        desk_sheet._TIMERS.clear()
    for t in timers:
        t.cancel()


def _set_desk_mode(desk_state_path: Path, mode: str, **extra) -> None:
    with fake._locked_state(desk_state_path):
        st = fake.read_state(desk_state_path)
        st["mode"] = mode
        st.update(extra)
        fake.write_state(desk_state_path, st)


def _store_sha(store: ProjectStore) -> str:
    return hashlib.sha256(store.path.read_bytes()).hexdigest()


def _copy_path(store: ProjectStore, pid: str) -> Path:
    return store.state_dir / "script-copies" / f"{pid}.json"


def _write_large_png(path: Path, size=(2000, 1400)) -> Path:
    img = Image.effect_noise(size, 96.0).convert("RGB")
    img.save(path, format="PNG")
    return path


def _wait_until(predicate, timeout: float = 8.0, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return False


def test_offline_edit_three_segments_restart_auto_flush_preserves_revision(tmp_path, monkeypatch):
    from studio.script_sheet import desk_sheet

    app, store, pid, rev, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    store_hash_before = _store_sha(store)

    # First read while online creates copy
    sheet0 = service.read_sheet(app, pid, "script")
    assert sheet0["link"]["state"] == "same"
    assert sheet0["version"] == 1
    assert len(sheet0["script"]["segments"]) == 4
    assert _copy_path(store, pid).is_file()

    # Go offline and edit 3 segments
    _set_desk_mode(desk_state_path, "away")
    for idx in (0, 1, 2):
        seg_id = sheet0["script"]["segments"][idx]["id"]
        service.save_draft(
            app, pid,
            base_version=1,
            changes=[{"id": seg_id, "text": f"断网改第 {idx + 1} 段。"}],
        )

    # Force a flush attempt while offline so state flips to away
    desk_sheet.flush(app, pid, force=True)

    offline_sheet = service.read_sheet(app, pid, "script")
    assert offline_sheet["link"]["state"] == "waiting"
    assert offline_sheet["link"]["why"] == "away"
    assert offline_sheet["link"]["pending"] == 3
    assert _store_sha(store) == store_hash_before

    # Verify lock and ref also never touch creative-projects.json
    service.set_lock(app, pid, base_version=1, segment_id="p_444444444444", locked=True)
    assert _store_sha(store) == store_hash_before

    # Come back online, restart real Studio server (bootstrap._recover calls resume_pending)
    _set_desk_mode(desk_state_path, "ok")
    monkeypatch.setattr(dp, "port_for", lambda _app: dp.DeskPort(app.planning_command))
    server = serve(state_dir=store.state_dir, host="127.0.0.1", port=0)
    worker = Thread(target=server.serve_forever, args=(0.02,))
    worker.start()
    try:
        assert _wait_until(
            lambda: (
                fake.read_state(desk_state_path)["works"]["w_demo"]["version"] == 2
                and service.read_sheet(app, pid, "script")["link"]["state"] == "same"
            ),
            timeout=10.0,
        )
        desk_work = fake.read_state(desk_state_path)["works"]["w_demo"]
        assert desk_work["version"] == 2
        assert desk_work["versions"][0]["editSource"] == "studio"
        assert [s["text"] for s in desk_work["segments"][:3]] == [
            "断网改第 1 段。",
            "断网改第 2 段。",
            "断网改第 3 段。",
        ]
        after = service.read_sheet(app, pid, "script")
        assert after["link"]["state"] == "same"
        assert after["link"]["pending"] == 0
        assert after["versions"][0]["where"] == "制作台"
        assert store.get_project(pid)["revision"] == rev
        assert _store_sha(store) == store_hash_before
        assert handoff_contract.read_delivered_handoff(store, pid, device_id=None) is not None
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def test_merge_disjoint_and_clash_sends_other_segment_and_three_settle_modes(tmp_path, monkeypatch):
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    s0 = service.read_sheet(app, pid, "script")
    assert s0["version"] == 1

    # Desk edits seg 2; here edits seg 4 -> auto-merge cleanly
    fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_222222222222", "text": "策划台改第 2 段。"}])
    service.save_draft(app, pid, base_version=1, changes=[{"id": "p_444444444444", "text": "制作台改第 4 段。"}])
    res1 = desk_sheet.flush(app, pid, force=True)
    assert res1["status"] == "saved"
    desk_work = fake.read_state(desk_state_path)["works"]["w_demo"]
    by_id = {s["id"]: s["text"] for s in desk_work["segments"]}
    assert by_id["p_222222222222"] == "策划台改第 2 段。"
    assert by_id["p_444444444444"] == "制作台改第 4 段。"

    # Both edit seg 3, here also edits seg 4 -> seg 3 clashes, seg 4 STILL gets sent!
    cur_v = desk_work["version"]
    fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_333333333333", "text": "那边第 3 段。"}])
    service.save_draft(
        app, pid,
        base_version=cur_v,
        changes=[
            {"id": "p_333333333333", "text": "这边第 3 段。"},
            {"id": "p_444444444444", "text": "第 4 段照送。"},
        ],
    )
    res2 = desk_sheet.flush(app, pid, force=True)
    assert res2["status"] == "clashes"
    shown = service.read_sheet(app, pid, "script")
    assert shown["link"]["state"] == "both_changed"
    assert len(shown["link"]["clashes"]) == 1
    c = shown["link"]["clashes"][0]
    assert c["id"] == "p_333333333333"
    assert c["now"] == "那边第 3 段。"
    assert c["mine"] == "这边第 3 段。"
    desk_after = fake.read_state(desk_state_path)["works"]["w_demo"]
    assert next(s for s in desk_after["segments"] if s["id"] == "p_444444444444")["text"] == "第 4 段照送。"

    # Settle #1: keep="desk" -> desk text kept, discarded local text in versions[].kept
    desk_sheet.settle(app, pid, segment_id="p_333333333333", keep="desk")
    s_desk = service.read_sheet(app, pid, "script")
    assert s_desk["link"]["state"] == "same"
    assert next(s for s in s_desk["script"]["segments"] if s["id"] == "p_333333333333")["text"] == "那边第 3 段。"
    assert any(
        item.get("text") == "这边第 3 段。"
        for v in s_desk["versions"]
        for item in (v.get("kept") or [])
    )

    # Settle #2: keep="here" -> here text sent to desk, discarded desk text in versions[].kept
    cur_v = fake.read_state(desk_state_path)["works"]["w_demo"]["version"]
    fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_111111111111", "text": "那边第 1 段。"}])
    service.save_draft(app, pid, base_version=cur_v, changes=[{"id": "p_111111111111", "text": "这边第 1 段。"}])
    desk_sheet.flush(app, pid, force=True)
    desk_sheet.settle(app, pid, segment_id="p_111111111111", keep="here")
    s_here = service.read_sheet(app, pid, "script")
    assert s_here["link"]["state"] == "same"
    assert next(s for s in fake.read_state(desk_state_path)["works"]["w_demo"]["segments"] if s["id"] == "p_111111111111")["text"] == "这边第 1 段。"
    assert any(
        item.get("text") == "那边第 1 段。"
        for v in s_here["versions"]
        for item in (v.get("kept") or [])
    )

    # Settle #3: keep="both" -> desk sentence followed by local sentence in same segment
    cur_v = fake.read_state(desk_state_path)["works"]["w_demo"]["version"]
    fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_222222222222", "text": "那边句。"}])
    service.save_draft(app, pid, base_version=cur_v, changes=[{"id": "p_222222222222", "text": "这边句。"}])
    desk_sheet.flush(app, pid, force=True)
    desk_sheet.settle(app, pid, segment_id="p_222222222222", keep="both")
    desk_both = next(
        s["text"] for s in fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]
        if s["id"] == "p_222222222222"
    )
    assert desk_both == "那边句。这边句。"


def test_crash_mid_send_replays_same_send_id_once_for_replace_and_insert(tmp_path, monkeypatch):
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    # Simulate sending was persisted to disk right before process died, AND server already applied it!
    cpath = _copy_path(store, pid)
    copy_data = json.loads(cpath.read_text(encoding="utf-8"))
    edits = [
        {"id": "p_111111111111", "text": "中断重发的改字。"},
        {"after": "p_222222222222", "text": "中断重发的插段。"},
    ]
    copy_data["sending"] = {
        "id": "snd_fixed001",
        "baseVersion": 1,
        "baseSegments": [dict(s) for s in copy_data["base"]["segments"]],
        "edits": edits,
        "mineItems": [
            {"id": "p_111111111111", "text": "中断重发的改字。", "baseText": "第一段原文。"},
            {"after": "p_222222222222", "text": "中断重发的插段。", "baseText": None},
        ],
        "startedAt": "2026-12-25T00:00:00+00:00",
    }
    copy_data["mine"] = [dict(x) for x in copy_data["sending"]["mineItems"]]
    copy_data["why"] = "sending"
    write_text_atomic(cpath, json.dumps(copy_data, ensure_ascii=False, indent=2))

    # Server applied it once while response was lost
    fake.edit_on_desk(desk_state_path, "w_demo", edits, edit_source="studio")
    assert fake.read_state(desk_state_path)["works"]["w_demo"]["version"] == 2

    # Replay via flush: must still be version 2 with NO duplicated inserted segment!
    res = desk_sheet.flush(app, pid, force=True)
    assert res["status"] in ("saved", "idle")
    desk_work = fake.read_state(desk_state_path)["works"]["w_demo"]
    assert desk_work["version"] == 2
    texts = [s["text"] for s in desk_work["segments"]]
    assert texts.count("中断重发的插段。") == 1
    assert texts[0] == "中断重发的改字。"
    assert json.loads(cpath.read_text(encoding="utf-8"))["sending"] is None

    # Also verify retry keeps same sending.id while offline
    service.save_draft(app, pid, base_version=2, changes=[{"id": "p_333333333333", "text": "离线再改。"}])
    _set_desk_mode(desk_state_path, "away")
    desk_sheet.flush(app, pid, force=True)
    id1 = json.loads(cpath.read_text(encoding="utf-8"))["sending"]["id"]
    desk_sheet.flush(app, pid, force=True)
    id2 = json.loads(cpath.read_text(encoding="utf-8"))["sending"]["id"]
    assert id1 == id2


def test_desk_edit_on_locked_segment_keeps_local_text_and_clashes(tmp_path, monkeypatch):
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    s0 = service.read_sheet(app, pid, "script")
    service.set_lock(app, pid, base_version=s0["version"], segment_id="p_222222222222", locked=True)

    # Local edit to locked segment rejected with 409
    with pytest.raises(service.ScriptSheetError) as exc:
        service.save_draft(app, pid, base_version=s0["version"], changes=[{"id": "p_222222222222", "text": "不该改成功"}])
    assert exc.value.code == "block_locked"

    # Desk modifies locked segment 2
    fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_222222222222", "text": "策划台改了锁住的段。"}])
    service.save_draft(app, pid, base_version=s0["version"], changes=[{"id": "p_444444444444", "text": "未锁的第 4 段。"}])
    desk_sheet.flush(app, pid, force=True)

    shown = service.read_sheet(app, pid, "script")
    assert shown["link"]["state"] == "both_changed"
    seg2 = next(s for s in shown["script"]["segments"] if s["id"] == "p_222222222222")
    assert seg2["text"] == "第二段原文。"
    assert seg2["locked"] is True
    assert any(c["id"] == "p_222222222222" and c["reason"] == "locked" for c in shown["link"]["clashes"])


def test_corrupt_copy_returns_503_and_preserves_bad_file(tmp_path, monkeypatch):
    app, store, pid, _, _, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    cpath = _copy_path(store, pid)
    bad_raw = "{broken json!!!"
    write_text_atomic(cpath, bad_raw)

    with pytest.raises(service.ScriptSheetError) as exc:
        service.read_sheet(app, pid, "script")
    assert exc.value.http_status == 503
    assert cpath.read_text(encoding="utf-8") == bad_raw


def test_handoff_exists_but_unreadable_without_copy_returns_503(tmp_path, monkeypatch):
    app, store, pid, _, _, desc_path, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    # Break descriptor while keeping run record intact
    write_text_atomic(desc_path, "{corrupt")

    with pytest.raises(service.ScriptSheetError) as exc:
        service.read_sheet(app, pid, "script")
    assert exc.value.http_status == 503

    with pytest.raises(service.ScriptSheetError) as exc_w:
        service.save_draft(app, pid, base_version=1, changes=[{"id": "p_111111111111", "text": "不该退回本机"}])
    assert exc_w.value.http_status == 503


def test_first_open_offline_uses_handoff_text_readonly_and_resume_prefetches(tmp_path, monkeypatch):
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(
        tmp_path, monkeypatch, with_shots_dialogue=["交稿兜底第一句。", "交稿兜底第二句。"],
    )
    _set_desk_mode(desk_state_path, "away")

    sheet = service.read_sheet(app, pid, "script")
    assert sheet["link"]["state"] == "waiting"
    assert sheet["link"]["why"] == "away"
    assert sheet["canEdit"]["script"] is False
    assert [s["text"] for s in sheet["script"]["segments"]] == ["交稿兜底第一句。", "交稿兜底第二句。"]
    assert not _copy_path(store, pid).exists()

    # When back online, resume_pending prefetches the copy for delivered handoffs without one
    _set_desk_mode(desk_state_path, "ok")
    desk_sheet.resume_pending(app, background=False)
    assert _copy_path(store, pid).is_file()

    # Now even offline, copy serves editable view
    _set_desk_mode(desk_state_path, "away")
    cached = service.read_sheet(app, pid, "script")
    assert cached["canEdit"]["script"] is True
    assert len(cached["script"]["segments"]) == 4


def test_show_reads_copy_only_and_refreshes_background_after_30s(tmp_path, monkeypatch):
    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")
    calls_after_seed = sum(
        1 for c in fake.read_state(desk_state_path)["calls"]
        if not any(a == "works" and b == "quote" for a, b in zip(c.get("argv", []), c.get("argv", [])[1:]))
    )

    # Recent read (<30s) does NOT trigger CLI call
    service.read_sheet(app, pid, "script")
    time.sleep(0.05)
    assert sum(
        1 for c in fake.read_state(desk_state_path)["calls"]
        if not any(a == "works" and b == "quote" for a, b in zip(c.get("argv", []), c.get("argv", [])[1:]))
    ) == calls_after_seed

    # Age lastCheckedAt > 30s and edit desk externally
    fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_111111111111", "text": "后台刷新的字。"}])
    cpath = _copy_path(store, pid)
    data = json.loads(cpath.read_text(encoding="utf-8"))
    data["lastCheckedAt"] = time.time() - 60.0
    write_text_atomic(cpath, json.dumps(data, ensure_ascii=False, indent=2))

    # Immediate response returns old cached copy without waiting
    quick = service.read_sheet(app, pid, "script")
    assert quick["script"]["segments"][0]["text"] == "第一段原文。"

    # Background refresh updates copy
    assert _wait_until(
        lambda: json.loads(cpath.read_text(encoding="utf-8"))["base"]["segments"][0]["text"] == "后台刷新的字。",
        timeout=5.0,
    )


def test_debounce_10s_single_flight_and_retry_delays(tmp_path, monkeypatch):
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    # Save edits without forcing -> debounce skips flush before 10s
    service.save_draft(app, pid, base_version=1, changes=[{"id": "p_111111111111", "text": "防抖测试。"}])
    assert desk_sheet.flush(app, pid, force=False)["status"] == "debouncing"
    assert fake.read_state(desk_state_path)["works"]["w_demo"]["version"] == 1

    # Single-flight: second concurrent flush returns busy
    entered = threading.Event()
    release = threading.Event()
    orig_save = dp.DeskPort.save

    def slow_save(self, *args, **kwargs):
        entered.set()
        assert release.wait(5)
        return orig_save(self, *args, **kwargs)

    monkeypatch.setattr(dp.DeskPort, "save", slow_save)
    first_result = {}
    t = threading.Thread(target=lambda: first_result.setdefault("r", desk_sheet.flush(app, pid, force=True)))
    t.start()
    assert entered.wait(3)
    assert desk_sheet.flush(app, pid, force=True)["status"] == "busy"
    release.set()
    t.join(5)
    assert first_result["r"]["status"] == "saved"
    monkeypatch.setattr(dp.DeskPort, "save", orig_save)

    # Retry backoff sequence: 5, 15, 60, 60
    _set_desk_mode(desk_state_path, "away")
    service.save_draft(app, pid, base_version=2, changes=[{"id": "p_222222222222", "text": "退避测试。"}])
    delays = [desk_sheet.flush(app, pid, force=True)["retryIn"] for _ in range(4)]
    assert delays == [5, 15, 60, 60]


def test_put_records_work_id_first_and_resumes_without_creating_duplicate_work(tmp_path, monkeypatch):
    from studio.script_sheet import desk_sheet

    media_root = tmp_path / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    store = ProjectStore(tmp_path / "state")
    project = store.create_project(title="本机新稿", platform="抖音")
    pid = project["id"]
    store.save_blocks(
        pid, "script",
        [{"id": "b1", "title": "正文", "body": "本机第一句。\n本机第二句。", "locked": False}],
        base_version=project["documents"]["script"]["version"],
        actor="user", reason="seed",
    )
    desk_state_path = tmp_path / "desk_state.json"
    fake.write_state(desk_state_path, fake.default_state())
    app = SimpleNamespace(
        store=store,
        planning_command=[sys.executable, FAKE_SCRIPT, "--state", str(desk_state_path)],
    )

    # Fail the patch step right after `works new` succeeds
    orig_save = dp.DeskPort.save

    def fail_once(self, *args, **kwargs):
        raise dp.DeskAway("临时断网", code="retry_later", retry="later")

    monkeypatch.setattr(dp.DeskPort, "save", fail_once)
    with pytest.raises(service.ScriptSheetError) as exc:
        desk_sheet.put_to_desk(app, pid)
    assert exc.value.http_status == 503

    # workId was persisted before sending body!
    saved_copy = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    first_work_id = saved_copy["workId"]
    assert first_work_id == "w_1"
    assert saved_copy["putState"] == "created"
    assert len(fake.read_state(desk_state_path)["works"]) == 2  # w_demo + w_1

    # Clicking put again resumes sending body WITHOUT creating w_2!
    monkeypatch.setattr(dp.DeskPort, "save", orig_save)
    res = desk_sheet.put_to_desk(app, pid)
    assert res["workId"] == first_work_id
    st = fake.read_state(desk_state_path)
    assert len(st["works"]) == 2
    assert [s["text"] for s in st["works"][first_work_id]["segments"]] == ["本机第一句。", "本机第二句。"]


def test_image_ref_uses_desk_port_strips_exif_and_never_writes_store(tmp_path, monkeypatch):
    import io

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")
    store_hash_before = _store_sha(store)

    exif = Image.Exif()
    exif[34853] = {1: "N", 2: (39.0, 54.0, 0.0), 3: "E", 4: (116.0, 24.0, 0.0)}
    img_path = tmp_path / "gps_small.jpg"
    Image.new("RGB", (80, 80), (12, 80, 140)).save(img_path, format="JPEG", exif=exif)
    orig_bytes = img_path.read_bytes()

    captured_payload = {}
    orig_run = dp.DeskPort._run

    def spy_run(self, args, *, payload=None, allow_waiting_exit=False):
        if list(args[:2]) == ["works", "add"]:
            captured_payload.update(payload or {})
        return orig_run(self, args, payload=payload, allow_waiting_exit=allow_waiting_exit)

    monkeypatch.setattr(dp.DeskPort, "_run", spy_run)
    ffmpeg_calls = []
    orig_sub_run = subprocess.run

    def spy_sub_run(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]).endswith("ffmpeg"):
            ffmpeg_calls.append(list(cmd))
        return orig_sub_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy_sub_run)
    res = service.add_ref(
        app, pid,
        base_version=1, title="后台截图", url=str(img_path), kind="image", note="测试图",
    )
    assert not ffmpeg_calls, "不得再调用 ffmpeg 缩图"
    sent_bytes = base64.b64decode(captured_payload["dataBase64"])
    assert sent_bytes != orig_bytes
    assert len(sent_bytes) <= 256 * 1024
    with Image.open(io.BytesIO(sent_bytes)) as opened:
        assert 34853 not in opened.getexif()
    assert any(r["kind"] == "image" for r in res["refs"])
    assert _store_sha(store) == store_hash_before


def test_refs_error_preserved_not_turned_into_empty_list(tmp_path, monkeypatch):
    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    st = fake.read_state(desk_state_path)
    st["refsError"] = "参考暂时读不到"
    fake.write_state(desk_state_path, st)

    sheet = service.read_sheet(app, pid, "script")
    assert sheet["refs"] == {"error": "参考暂时读不到"}


def test_settle_and_put_bindings_are_browser_only(tmp_path, monkeypatch):
    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    registry = Registry()
    script_routes.register(registry)
    ops = {o["op"]: o for o in registry.catalog()["operations"]}
    assert ops["script.settle"]["authorization"] == "browser"
    assert ops["script.settle"]["cost"] is False
    assert ops["script.put"]["authorization"] == "browser"
    assert ops["script.put"]["cost"] is False

    # Validate reject bad keep value
    assert registry.validate("script.settle", {"projectId": pid, "id": "p_1", "keep": "bad"}) is not None
    assert registry.validate("script.settle", {"projectId": pid, "id": "p_1", "keep": "desk"}) is None
    assert registry.validate("script.put", {"projectId": pid}) is None

    # End-to-end dispatch via registry
    service.read_sheet(app, pid, "script")
    fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_333333333333", "text": "那边的字。"}])
    service.save_draft(app, pid, base_version=1, changes=[{"id": "p_333333333333", "text": "这边的字。"}])
    from studio.script_sheet import desk_sheet
    desk_sheet.flush(app, pid, force=True)

    ctx = RequestContext(app=app, headers={}, method="POST", path="/api/desk/run/script.settle", params={}, query="")
    status, body = registry.dispatch(ctx, "script.settle", {"projectId": pid, "id": "p_333333333333", "keep": "desk"})
    assert status == 200 and body["ok"] is True
    assert body["data"]["keep"] == "desk"


def test_bootstrap_recover_survives_resume_pending_error(tmp_path, monkeypatch, caplog):
    from studio.desk import bootstrap
    from studio.script_sheet import desk_sheet

    media_root = tmp_path / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    app = SimpleNamespace(store=ProjectStore(tmp_path / "state"))

    def boom(_app):
        raise RuntimeError("recover boom")

    monkeypatch.setattr(desk_sheet, "resume_pending", boom)
    bootstrap._recover(app)
    assert "recover boom" in caplog.text or "稿子副本恢复失败" in caplog.text


def _run_with_timeout(fn, timeout: float = 5.0):
    box: dict = {}

    def _worker():
        try:
            box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    t = Thread(target=_worker, daemon=True)
    t.start()
    t.join(timeout)
    assert not t.is_alive(), f"调用在 {timeout}s 内未返回（疑似锁重入死锁）"
    if "error" in box:
        raise box["error"]
    return box["result"]


def test_first_call_without_copy_draft_lock_restore_does_not_deadlock(tmp_path, monkeypatch):
    # #1: No copy on disk, online — draft, lock, and restore must each finish within 5s
    app1, _, pid1, _, _, _, _ = _make_delivered_fixture(tmp_path / "d1", monkeypatch, job_id="job-d1")
    res_draft = _run_with_timeout(
        lambda: service.save_draft(app1, pid1, base_version=1, changes=[{"id": "p_111111111111", "text": "直接改。"}]),
        timeout=5.0,
    )
    assert res_draft["segments"][0]["text"] == "直接改。"

    app2, _, pid2, _, _, _, _ = _make_delivered_fixture(tmp_path / "d2", monkeypatch, job_id="job-d2")
    res_lock = _run_with_timeout(
        lambda: service.set_lock(app2, pid2, base_version=1, segment_id="p_222222222222", locked=True),
        timeout=5.0,
    )
    assert res_lock["locked"] is True

    app3, _, pid3, _, _, _, _ = _make_delivered_fixture(tmp_path / "d3", monkeypatch, job_id="job-d3")
    res_restore = _run_with_timeout(
        lambda: service.restore_version(app3, pid3, base_version=1, target_version=1),
        timeout=5.0,
    )
    assert res_restore["targetVersion"] == 1


def test_put_desk_changed_lost_receipt_and_remote_edit_before_body(tmp_path, monkeypatch):
    # #2: Case A (lost receipt after body stored) & Case B (remote edit before body sent)
    from studio.script_sheet import desk_sheet

    def _setup_local(sub: str):
        base = tmp_path / sub
        media_root = base / "media"
        media_root.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
        store = ProjectStore(base / "state")
        project = store.create_project(title="放过去测试", platform="抖音")
        pid = project["id"]
        store.save_blocks(
            pid, "script",
            [{"id": "b1", "title": "正文", "body": "正文甲。\n正文乙。", "locked": False}],
            base_version=project["documents"]["script"]["version"],
            actor="user", reason="seed",
        )
        dstate = base / "desk_state.json"
        fake.write_state(dstate, fake.default_state())
        app = SimpleNamespace(store=store, planning_command=[sys.executable, FAKE_SCRIPT, "--state", str(dstate)])
        return app, store, pid, dstate

    # Case A: created, body already saved on desk with studio version 2, receipt lost
    app_a, store_a, pid_a, dstate_a = _setup_local("case_a")
    orig_save = dp.DeskPort.save
    monkeypatch.setattr(dp.DeskPort, "save", lambda *a, **k: (_ for _ in ()).throw(dp.DeskAway("丢回执")))
    with pytest.raises(service.ScriptSheetError):
        desk_sheet.put_to_desk(app_a, pid_a)
    monkeypatch.setattr(dp.DeskPort, "save", orig_save)

    work_a = json.loads(_copy_path(store_a, pid_a).read_text(encoding="utf-8"))["workId"]
    fake.edit_on_desk(dstate_a, work_a, [{"after": "", "text": "正文甲。"}, {"after": "", "text": "正文乙。"}], edit_source="studio")
    desk_sheet.flush(app_a, pid_a, force=True)
    desk_sheet.flush(app_a, pid_a, force=True)
    desk_sheet.resume_pending(app_a, background=False)
    segs_a = [s["text"] for s in fake.read_state(dstate_a)["works"][work_a]["segments"]]
    assert segs_a == ["正文甲。", "正文乙。"]
    assert json.loads(_copy_path(store_a, pid_a).read_text(encoding="utf-8"))["putState"] is None

    # Case B: created, remote planning_desk wrote a segment BEFORE body was sent
    app_b, store_b, pid_b, dstate_b = _setup_local("case_b")
    monkeypatch.setattr(dp.DeskPort, "save", lambda *a, **k: (_ for _ in ()).throw(dp.DeskAway("断网")))
    with pytest.raises(service.ScriptSheetError):
        desk_sheet.put_to_desk(app_b, pid_b)
    monkeypatch.setattr(dp.DeskPort, "save", orig_save)

    work_b = json.loads(_copy_path(store_b, pid_b).read_text(encoding="utf-8"))["workId"]
    fake.edit_on_desk(dstate_b, work_b, [{"after": "", "text": "那边先写的一段。"}], edit_source="planning_desk")
    desk_sheet.flush(app_b, pid_b, force=True)
    segs_b = [s["text"] for s in fake.read_state(dstate_b)["works"][work_b]["segments"]]
    assert "那边先写的一段。" in segs_b
    assert "正文甲。" in segs_b and "正文乙。" in segs_b


def test_revert_edit_while_sending_in_flight_ends_with_original_text(tmp_path, monkeypatch):
    # #3: Offline A -> B, sending holds B, revert B -> A -> after reconnect desk ends with A
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")
    _set_desk_mode(desk_state_path, "away")

    service.save_draft(app, pid, base_version=1, changes=[{"id": "p_111111111111", "text": "乙。"}])
    assert desk_sheet.flush(app, pid, force=True)["status"] == "away"
    assert json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))["sending"] is not None

    # Revert back to original text while sending is still in flight
    service.save_draft(app, pid, base_version=1, changes=[{"id": "p_111111111111", "text": "第一段原文。"}])
    _set_desk_mode(desk_state_path, "ok")
    desk_sheet.flush(app, pid, force=True)

    desk_seg1 = next(
        s["text"] for s in fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]
        if s["id"] == "p_111111111111"
    )
    assert desk_seg1 == "第一段原文。"


def test_consecutive_new_segments_whole_text_and_restore(tmp_path, monkeypatch):
    # #4: Paste 3 consecutive new segments; also restore 3 consecutive deleted segments
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    s0 = service.read_sheet(app, pid, "script")
    orig = [s["text"] for s in s0["script"]["segments"]]
    pasted = "\n".join([orig[0], "新插一。", "新插二。", "新插三。", *orig[1:]])
    service.save_draft(app, pid, base_version=1, text=pasted)
    res = desk_sheet.flush(app, pid, force=True)
    assert res["status"] == "saved"
    desk_texts = [s["text"] for s in fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]]
    assert desk_texts == [orig[0], "新插一。", "新插二。", "新插三。", *orig[1:]]

    # Delete the 3 middle segments on desk, then restore back to version 2
    v2_segs = fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]
    fake.edit_on_desk(
        desk_state_path, "w_demo",
        [{"id": v2_segs[1]["id"], "drop": True}, {"id": v2_segs[2]["id"], "drop": True}, {"id": v2_segs[3]["id"], "drop": True}],
    )
    desk_sheet._refresh_copy(app, pid)
    cur_v = fake.read_state(desk_state_path)["works"]["w_demo"]["version"]
    service.restore_version(app, pid, base_version=cur_v, target_version=2)
    res2 = desk_sheet.flush(app, pid, force=True)
    assert res2["status"] == "saved"
    restored_texts = [s["text"] for s in fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]]
    assert restored_texts == [orig[0], "新插一。", "新插二。", "新插三。", *orig[1:]]


def test_temp_new_id_stable_across_edits_lock_flush_and_alias(tmp_path, monkeypatch):
    # #5: new_ temp ID stays stable, editable twice, lockable, and usable via alias after flush
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    # Offline: insert -> edit twice -> lock -> verify same temp ID every read
    _set_desk_mode(desk_state_path, "away")
    ins = service.save_draft(app, pid, base_version=1, changes=[{"after": "p_111111111111", "text": "草稿一。"}])
    temp_id = ins["saved"][0]
    assert temp_id.startswith("new_") and len(temp_id) == 14
    assert [s["id"] for s in service.read_sheet(app, pid, "script")["script"]["segments"]][1] == temp_id
    assert [s["id"] for s in service.read_sheet(app, pid, "script")["script"]["segments"]][1] == temp_id

    service.save_draft(app, pid, base_version=1, changes=[{"id": temp_id, "text": "草稿二。"}])
    service.save_draft(app, pid, base_version=1, changes=[{"id": temp_id, "text": "草稿三。"}])
    r_show = service.read_sheet(app, pid, "script")
    assert r_show["script"]["segments"][1]["id"] == temp_id
    assert r_show["script"]["segments"][1]["text"] == "草稿三。"
    assert r_show["link"]["pending"] == 1

    service.set_lock(app, pid, base_version=1, segment_id=temp_id, locked=True)
    assert service.read_sheet(app, pid, "script")["script"]["segments"][1]["locked"] is True

    # Online: flush assigns real p_... ID, saves alias, migrates lock
    _set_desk_mode(desk_state_path, "ok")
    res = desk_sheet.flush(app, pid, force=True)
    assert res["status"] == "saved"
    copy_after = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    real_id = copy_after["aliases"][temp_id]
    assert real_id.startswith("p_")
    assert real_id in copy_after["locks"]
    assert temp_id not in copy_after["locks"]

    # Unlock and edit using the OLD temp_id -> routed via alias to real_id!
    service.set_lock(app, pid, base_version=2, segment_id=temp_id, locked=False)
    service.save_draft(app, pid, base_version=2, changes=[{"id": temp_id, "text": "别名改字。"}])
    assert desk_sheet.flush(app, pid, force=True)["status"] == "saved"
    assert next(
        s["text"] for s in fake.read_state(desk_state_path)["works"]["w_demo"]["segments"] if s["id"] == real_id
    ) == "别名改字。"


def test_settle_restore_deleted_segment_and_insert_anchor_deleted(tmp_path, monkeypatch):
    # #6: Deleted segment 4 settled with "here" returns after segment 3; deleted insert anchor re-anchors without clash
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_444444444444", "drop": True}])
    service.save_draft(app, pid, base_version=1, changes=[{"id": "p_444444444444", "text": "留住第 4 段。"}])
    assert desk_sheet.flush(app, pid, force=True)["status"] == "clashes"

    desk_sheet.settle(app, pid, segment_id="p_444444444444", keep="here")
    texts = [s["text"] for s in fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]]
    assert texts[-1] == "留住第 4 段。"
    assert texts[2] == "第三段原文。"

    # Delete seg 2 on desk while local inserted a new segment after seg 2 -> auto re-anchor, NO clash
    cur_v = fake.read_state(desk_state_path)["works"]["w_demo"]["version"]
    fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_222222222222", "drop": True}])
    service.save_draft(app, pid, base_version=cur_v, changes=[{"after": "p_222222222222", "text": "落脚点删了的插段。"}])
    res_ins = desk_sheet.flush(app, pid, force=True)
    assert res_ins["status"] == "saved"
    texts2 = [s["text"] for s in fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]]
    assert texts2[0] == "第一段原文。"
    assert texts2[1] == "落脚点删了的插段。"

    # restore(segment_id) for deleted segment 2 restores right after segment 1
    cur_v2 = fake.read_state(desk_state_path)["works"]["w_demo"]["version"]
    service.restore_version(app, pid, base_version=cur_v2, target_version=1, segment_id="p_222222222222")
    assert desk_sheet.flush(app, pid, force=True)["status"] == "saved"
    texts3 = [s["text"] for s in fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]]
    assert texts3[0] == "第一段原文。"
    assert texts3[1] == "第二段原文。"


def test_unreadable_foreign_grant_recovery_and_link_say(tmp_path, monkeypatch):
    # #7: unreadable -> away+retry; foreign -> grant; refresh after grant auto-flushes; link.say populated
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    # unreadable treated as away with retry backoff and link.say
    _set_desk_mode(desk_state_path, "bad_json")
    service.save_draft(app, pid, base_version=1, changes=[{"id": "p_111111111111", "text": "等重连。"}])
    r_bad = desk_sheet.flush(app, pid, force=True)
    assert r_bad["status"] == "away" and r_bad["retryIn"] == 5
    shown_bad = service.read_sheet(app, pid, "script")
    assert shown_bad["link"]["state"] == "waiting"
    assert shown_bad["link"]["why"] == "away"
    assert shown_bad["link"]["say"]

    # foreign treated as grant with link.say
    _set_desk_mode(desk_state_path, "foreign")
    r_for = desk_sheet.flush(app, pid, force=True)
    assert r_for["status"] == "grant"
    shown_for = service.read_sheet(app, pid, "script")
    assert shown_for["link"]["why"] == "grant"
    assert "这台电脑" in (shown_for["link"]["say"] or "")

    # User grants permission -> _refresh_copy succeeds -> automatically schedules flush without click
    _set_desk_mode(desk_state_path, "ok")
    desk_sheet._refresh_copy(app, pid)
    assert _wait_until(
        lambda: next(
            s["text"] for s in fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]
            if s["id"] == "p_111111111111"
        ) == "等重连。",
        timeout=5.0,
    )


def test_put_concurrent_single_work_and_delivered_handoff_no_duplicate(tmp_path, monkeypatch):
    # #8: Concurrent double click creates only 1 work (other gets 409); delivered project returns existing workId
    from studio.script_sheet import desk_sheet

    # Delivered project returns existing workId without creating a new work
    app_d, _, pid_d, _, dstate_d, _, _ = _make_delivered_fixture(tmp_path / "deliv", monkeypatch)
    before_count = len(fake.read_state(dstate_d)["works"])
    res_d = desk_sheet.put_to_desk(app_d, pid_d)
    assert res_d["workId"] == "w_demo"
    assert len(fake.read_state(dstate_d)["works"]) == before_count

    # Concurrent double click on local project
    media_root = tmp_path / "conc" / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    store = ProjectStore(tmp_path / "conc" / "state")
    proj = store.create_project(title="并发放过去", platform="抖音")
    pid = proj["id"]
    store.save_blocks(
        pid, "script",
        [{"id": "b1", "title": "", "body": "一句。", "locked": False}],
        base_version=proj["documents"]["script"]["version"],
        actor="user", reason="seed",
    )
    dstate = tmp_path / "conc" / "desk_state.json"
    fake.write_state(dstate, fake.default_state())
    app = SimpleNamespace(store=store, planning_command=[sys.executable, FAKE_SCRIPT, "--state", str(dstate)])

    entered = threading.Event()
    release = threading.Event()
    orig_create = dp.DeskPort.create

    def slow_create(self, *args, **kwargs):
        entered.set()
        assert release.wait(5)
        return orig_create(self, *args, **kwargs)

    monkeypatch.setattr(dp.DeskPort, "create", slow_create)
    out: dict = {}

    def _first():
        out["first"] = desk_sheet.put_to_desk(app, pid)

    t = Thread(target=_first)
    t.start()
    assert entered.wait(3)
    with pytest.raises(service.ScriptSheetError) as exc_409:
        desk_sheet.put_to_desk(app, pid)
    assert exc_409.value.http_status == 409
    assert "正在放过去" in exc_409.value.message
    release.set()
    t.join(5)
    assert out["first"]["workId"] == "w_1"
    assert len(fake.read_state(dstate)["works"]) == 2


def test_compare_and_restore_error_statuses_404_503_403(tmp_path, monkeypatch):
    # #9: not_found -> 404, unreadable -> 503, foreign -> 403
    app, _, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    with pytest.raises(service.ScriptSheetError) as e404c:
        service.compare_versions(app, pid, from_version=1, to_version=99)
    assert e404c.value.http_status == 404
    with pytest.raises(service.ScriptSheetError) as e404r:
        service.restore_version(app, pid, base_version=1, target_version=99)
    assert e404r.value.http_status == 404

    _set_desk_mode(desk_state_path, "bad_json")
    with pytest.raises(service.ScriptSheetError) as e503c:
        service.compare_versions(app, pid, from_version=1, to_version=2)
    assert e503c.value.http_status == 503
    with pytest.raises(service.ScriptSheetError) as e503r:
        service.restore_version(app, pid, base_version=1, target_version=2)
    assert e503r.value.http_status == 503

    _set_desk_mode(desk_state_path, "foreign")
    with pytest.raises(service.ScriptSheetError) as e403c:
        service.compare_versions(app, pid, from_version=1, to_version=2)
    assert e403c.value.http_status == 403
    with pytest.raises(service.ScriptSheetError) as e403r:
        service.restore_version(app, pid, base_version=1, target_version=2)
    assert e403r.value.http_status == 403


def test_refresh_copy_skips_base_update_while_sending_inflight(tmp_path, monkeypatch):
    # #10: When sending is active, _refresh_copy does NOT overwrite base (no doubled new segment)
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    # Insert a segment offline and persist sending
    _set_desk_mode(desk_state_path, "away")
    service.save_draft(app, pid, base_version=1, changes=[{"after": "p_111111111111", "text": "唯一新段。"}])
    desk_sheet.flush(app, pid, force=True)

    # Server actually applied it (lost receipt)
    fake.edit_on_desk(desk_state_path, "w_demo", [{"after": "p_111111111111", "text": "唯一新段。"}], edit_source="studio")

    # Block scheduled flush so we can inspect right after _refresh_copy
    scheduled = []
    monkeypatch.setattr(desk_sheet, "_schedule_flush", lambda _a, _p, _d: scheduled.append(_d))
    _set_desk_mode(desk_state_path, "ok")
    desk_sheet._refresh_copy(app, pid)

    copy_mid = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert copy_mid["base"]["version"] == 1
    assert scheduled, "有 sending 时重读应排一次补送"
    texts = [s["text"] for s in service.read_sheet(app, pid, "script")["script"]["segments"]]
    assert texts.count("唯一新段。") == 1


def test_lost_receipt_records_alias_for_mixed_edits_and_subsequent_temp_id_edits(tmp_path, monkeypatch):
    # r3-1: Mixed replace + drop + insert lands on desk, receipt lost.
    # Page keeps editing the inserted segment twice via old temp ID -> only 1 segment with final text.
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    ins = service.save_draft(
        app, pid,
        base_version=1,
        changes=[
            {"id": "p_111111111111", "text": "混交改字。"},
            {"id": "p_333333333333", "drop": True},
            {"after": "p_222222222222", "text": "混交插段。"},
        ],
    )
    temp_id = next(sid for sid in ins["saved"] if sid.startswith("new_"))

    # Simulate save reached desk and bumped version to 2, then receipt was lost.
    def lose_receipt(self, work_id, base_version, edits):
        fake.edit_on_desk(desk_state_path, work_id, edits, edit_source="studio")
        raise dp.DeskAway("回话丢了", code="retry_later", retry="later")

    orig_save = dp.DeskPort.save
    monkeypatch.setattr(dp.DeskPort, "save", lose_receipt)
    assert desk_sheet.flush(app, pid, force=True)["status"] == "away"
    monkeypatch.setattr(dp.DeskPort, "save", orig_save)

    # Flush again -> hits DeskChanged -> _sending_landed detects mixed batch landed and records alias.
    res = desk_sheet.flush(app, pid, force=True)
    assert res["status"] == "saved"
    copy_after = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert temp_id in copy_after["aliases"]
    real_id = copy_after["aliases"][temp_id]
    assert real_id.startswith("p_")

    # Verify _sending_landed accepts when at least one replace/insert outcome still holds,
    # omits unmatched inserts (no alias recorded, no resend), and checks all drops when drop-only.
    assert not hasattr(desk_sheet, "_already_applied_insert")
    shown_v2 = dp.DeskPort(app.planning_command).show("w_demo")
    sending_snap = {
        "baseVersion": 1,
        "baseSegments": [
            {"id": "p_111111111111", "text": "第一段原文。"},
            {"id": "p_222222222222", "text": "第二段原文。"},
            {"id": "p_333333333333", "text": "第三段原文。"},
            {"id": "p_444444444444", "text": "第四段原文。"},
        ],
        "edits": [
            {"id": "p_111111111111", "text": "混交改字。"},
            {"id": "p_333333333333", "drop": True},
            {"after": "p_222222222222", "text": "混交插段。"},
        ],
    }
    assert desk_sheet._sending_landed(sending_snap, shown_v2) == [{"index": 2, "id": real_id}]
    bad_replace = {**sending_snap, "edits": [{"id": "p_111111111111", "text": "不对的字。"}, *sending_snap["edits"][1:]]}
    bad_drop = {**sending_snap, "edits": [sending_snap["edits"][0], {"id": "p_444444444444", "drop": True}, sending_snap["edits"][2]]}
    bad_insert = {**sending_snap, "edits": [*sending_snap["edits"][:2], {"after": "p_222222222222", "text": "没有的插段。"}]}
    assert desk_sheet._sending_landed(bad_replace, shown_v2) == [{"index": 2, "id": real_id}]
    assert desk_sheet._sending_landed(bad_drop, shown_v2) == [{"index": 2, "id": real_id}]
    assert desk_sheet._sending_landed(bad_insert, shown_v2) == []
    drop_only = {**sending_snap, "edits": [{"id": "p_333333333333", "drop": True}]}
    drop_only_missing = {**sending_snap, "edits": [{"id": "p_444444444444", "drop": True}]}
    assert desk_sheet._sending_landed(drop_only, shown_v2) == []
    assert desk_sheet._sending_landed(drop_only_missing, shown_v2) is None
    none_matched = {
        **sending_snap,
        "edits": [
            {"id": "p_111111111111", "text": "不对的字。"},
            {"after": "p_222222222222", "text": "没有的插段。"},
        ],
    }
    assert desk_sheet._sending_landed(none_matched, shown_v2) is None

    # Page still holds old temp_id and edits twice -> desk has ONLY 1 inserted segment with final text.
    service.save_draft(app, pid, base_version=2, changes=[{"id": temp_id, "text": "接着改一次。"}])
    service.save_draft(app, pid, base_version=2, changes=[{"id": temp_id, "text": "最后那次。"}])
    assert desk_sheet.flush(app, pid, force=True)["status"] == "saved"
    desk_segs = fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]
    assert [s["text"] for s in desk_segs] == ["混交改字。", "第二段原文。", "最后那次。", "第四段原文。"]
    assert [s["id"] for s in desk_segs].count(real_id) == 1

    # Also test: lost receipt while user ALREADY edited the inserted segment to new text before recovery.
    ins2 = service.save_draft(app, pid, base_version=3, changes=[{"after": "p_111111111111", "text": "送出原文。"}])
    temp_id2 = ins2["saved"][0]
    monkeypatch.setattr(dp.DeskPort, "save", lose_receipt)
    assert desk_sheet.flush(app, pid, force=True)["status"] == "away"
    monkeypatch.setattr(dp.DeskPort, "save", orig_save)
    service.save_draft(app, pid, base_version=3, changes=[{"id": temp_id2, "text": "送出后又改。"}])
    assert desk_sheet.flush(app, pid, force=True)["status"] == "saved"
    desk_texts2 = [s["text"] for s in fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]]
    assert desk_texts2.count("送出原文。") == 0
    assert desk_texts2.count("送出后又改。") == 1


def test_delete_new_segment_after_entering_sending_removes_it_everywhere(tmp_path, monkeypatch):
    # r3-2: Offline add -> enters sending -> delete (and add -> edit -> delete).
    # After reconnect, neither Planning Desk nor local copy has the segment.
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    # Case A: add -> enters sending -> delete
    _set_desk_mode(desk_state_path, "away")
    ins = service.save_draft(app, pid, base_version=1, changes=[{"after": "p_111111111111", "text": "要删的新段。"}])
    temp_id = ins["saved"][0]
    assert desk_sheet.flush(app, pid, force=True)["status"] == "away"
    assert json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))["sending"]["newTempIds"]

    service.save_draft(app, pid, base_version=1, changes=[{"id": temp_id, "drop": True}])
    mine_mid = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))["mine"]
    assert any(m.get("id") == temp_id and m.get("drop") is True for m in mine_mid)
    assert "要删的新段。" not in [s["text"] for s in service.read_sheet(app, pid, "script")["script"]["segments"]]

    _set_desk_mode(desk_state_path, "ok")
    res = desk_sheet.flush(app, pid, force=True)
    assert res["status"] == "saved"
    desk_texts = [s["text"] for s in fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]]
    local_texts = [s["text"] for s in service.read_sheet(app, pid, "script")["script"]["segments"]]
    assert "要删的新段。" not in desk_texts
    assert "要删的新段。" not in local_texts
    assert len(desk_texts) == 4

    # Case B: add -> enters sending -> edit -> delete
    cur_v = fake.read_state(desk_state_path)["works"]["w_demo"]["version"]
    _set_desk_mode(desk_state_path, "away")
    ins2 = service.save_draft(app, pid, base_version=cur_v, changes=[{"after": "p_222222222222", "text": "新段原字。"}])
    temp_id2 = ins2["saved"][0]
    assert desk_sheet.flush(app, pid, force=True)["status"] == "away"
    service.save_draft(app, pid, base_version=cur_v, changes=[{"id": temp_id2, "text": "新段改字。"}])
    service.save_draft(app, pid, base_version=cur_v, changes=[{"id": temp_id2, "drop": True}])

    _set_desk_mode(desk_state_path, "ok")
    res2 = desk_sheet.flush(app, pid, force=True)
    assert res2["status"] == "saved"
    desk_texts2 = [s["text"] for s in fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]]
    local_texts2 = [s["text"] for s in service.read_sheet(app, pid, "script")["script"]["segments"]]
    assert "新段原字。" not in desk_texts2 and "新段改字。" not in desk_texts2
    assert "新段原字。" not in local_texts2 and "新段改字。" not in local_texts2
    assert len(desk_texts2) == 4


def test_missing_and_clashed_segments_return_409_without_mutating_copy(tmp_path, monkeypatch):
    # r3-3: Unknown ID -> 409 block_missing, copy untouched byte-for-byte (save_draft/set_lock/restore).
    # Clashed ID -> 409 block_clashed, both sides' texts stay intact.
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")
    cpath = _copy_path(store, pid)
    raw_before = cpath.read_bytes()

    with pytest.raises(service.ScriptSheetError) as e_draft:
        service.save_draft(
            app, pid,
            base_version=1,
            changes=[
                {"id": "p_111111111111", "text": "不该存下这一条。"},
                {"id": "p_does_not_exist", "text": "乱写编号。"},
            ],
        )
    assert e_draft.value.http_status == 409
    assert e_draft.value.code == "block_missing"
    assert e_draft.value.message == "这一段已经不在了，刷新看看再改"
    assert cpath.read_bytes() == raw_before

    with pytest.raises(service.ScriptSheetError) as e_lock:
        service.set_lock(app, pid, base_version=1, segment_id="p_does_not_exist", locked=True)
    assert e_lock.value.http_status == 409
    assert e_lock.value.code == "block_missing"
    assert e_lock.value.message == "这一段已经不在了，刷新看看再改"
    assert cpath.read_bytes() == raw_before

    with pytest.raises(service.ScriptSheetError) as e_restore:
        service.restore_version(app, pid, base_version=1, target_version=1, segment_id="p_does_not_exist")
    assert e_restore.value.http_status == 409
    assert e_restore.value.code == "block_missing"
    assert e_restore.value.message == "这一段已经不在了，刷新看看再改"
    assert cpath.read_bytes() == raw_before

    # Create a clash on p_333333333333
    fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_333333333333", "text": "策划台的字。"}])
    service.save_draft(app, pid, base_version=1, changes=[{"id": "p_333333333333", "text": "本机的字。"}])
    assert desk_sheet.flush(app, pid, force=True)["status"] == "clashes"
    clash_raw = cpath.read_bytes()

    for call in (
        lambda: service.save_draft(app, pid, base_version=2, changes=[{"id": "p_333333333333", "text": "再强改。"}]),
        lambda: service.set_lock(app, pid, base_version=2, segment_id="p_333333333333", locked=True),
        lambda: service.restore_version(app, pid, base_version=2, target_version=1, segment_id="p_333333333333"),
    ):
        with pytest.raises(service.ScriptSheetError) as e_clash:
            call()
        assert e_clash.value.http_status == 409
        assert e_clash.value.code == "block_clashed"
        assert e_clash.value.message == "这一段两边都改过，先挑一句"
        assert cpath.read_bytes() == clash_raw

    clash_entry = json.loads(cpath.read_text(encoding="utf-8"))["clashes"][0]
    assert clash_entry["now"] == "策划台的字。"
    assert clash_entry["mine"] == "本机的字。"


def _make_local_put_fixture(tmp_path: Path, monkeypatch):
    media_root = tmp_path / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    store = ProjectStore(tmp_path / "state")
    project = store.create_project(title="放到策划台本地稿", platform="抖音")
    pid = project["id"]
    store.save_blocks(
        pid, "script",
        [{"id": "b1", "title": "正文", "body": "第一句原文。\n第二句原文。", "locked": False}],
        base_version=project["documents"]["script"]["version"],
        actor="user", reason="seed",
    )
    desk_state_path = tmp_path / "desk_state.json"
    fake.write_state(desk_state_path, fake.default_state())
    app = SimpleNamespace(
        store=store,
        planning_command=[sys.executable, FAKE_SCRIPT, "--state", str(desk_state_path)],
    )
    return app, store, pid, desk_state_path


def test_put_created_offline_reads_and_writes_local_then_resumes_with_edits(tmp_path, monkeypatch):
    # r3-4: After work created, offline -> script.show still shows full local script with putPending=True,
    # edit a segment locally, reconnect and click put again -> edited text on desk, 1 work, 1 copy of body.
    from studio.script_sheet import desk_sheet

    app, store, pid, desk_state_path = _make_local_put_fixture(tmp_path, monkeypatch)
    orig_save = dp.DeskPort.save
    monkeypatch.setattr(dp.DeskPort, "save", lambda *a, **k: (_ for _ in ()).throw(dp.DeskAway("断网")))
    with pytest.raises(service.ScriptSheetError) as exc:
        desk_sheet.put_to_desk(app, pid)
    assert exc.value.http_status == 503
    monkeypatch.setattr(dp.DeskPort, "save", orig_save)

    copy_mid = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert "putSegments" not in copy_mid
    work_id = copy_mid["workId"]

    shown = service.read_sheet(app, pid, "script")
    assert shown["link"]["state"] == "local_only"
    assert shown["link"]["putPending"] is True
    assert [s["text"] for s in shown["script"]["segments"]] == ["第一句原文。", "第二句原文。"]

    service.save_draft(
        app, pid,
        base_version=shown["version"],
        changes=[{"id": shown["script"]["segments"][0]["id"], "text": "断网期间改了第一句。"}],
    )

    res = desk_sheet.put_to_desk(app, pid)
    assert res["workId"] == work_id
    st = fake.read_state(desk_state_path)
    assert len(st["works"]) == 2
    assert [s["text"] for s in st["works"][work_id]["segments"]] == ["断网期间改了第一句。", "第二句原文。"]
    final_copy = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert final_copy["putState"] is None
    assert "putSegments" not in final_copy


def test_put_lost_receipt_with_local_edit_sends_diff_without_duplicate_body(tmp_path, monkeypatch):
    # r3-5: Same as r3-4, except body actually landed on desk and receipt was lost;
    # local script was edited meanwhile -> final desk has edited text and no duplicated body.
    from studio.script_sheet import desk_sheet

    app, store, pid, desk_state_path = _make_local_put_fixture(tmp_path, monkeypatch)
    orig_save = dp.DeskPort.save

    def lose_receipt(self, work_id, base_version, edits):
        fake.edit_on_desk(desk_state_path, work_id, edits, edit_source="studio")
        raise dp.DeskAway("回话丢了", code="retry_later", retry="later")

    monkeypatch.setattr(dp.DeskPort, "save", lose_receipt)
    with pytest.raises(service.ScriptSheetError) as exc:
        desk_sheet.put_to_desk(app, pid)
    assert exc.value.http_status == 503
    monkeypatch.setattr(dp.DeskPort, "save", orig_save)

    work_id = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))["workId"]
    shown = service.read_sheet(app, pid, "script")
    assert shown["link"]["state"] == "local_only"
    assert shown["link"]["putPending"] is True
    service.save_draft(
        app, pid,
        base_version=shown["version"],
        changes=[{"id": shown["script"]["segments"][0]["id"], "text": "丢回话后本机改第一句。"}],
    )

    res = desk_sheet.put_to_desk(app, pid)
    assert res["workId"] == work_id
    st = fake.read_state(desk_state_path)
    assert len(st["works"]) == 2
    assert [s["text"] for s in st["works"][work_id]["segments"]] == ["丢回话后本机改第一句。", "第二句原文。"]
    final_copy = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert final_copy["putState"] is None
    assert "putSegments" not in final_copy


def test_lost_receipt_with_desk_follow_up_edit_keeps_inserted_segment_once(tmp_path, monkeypatch):
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    # Replace segment 1 and insert a new segment after segment 2.
    service.save_draft(
        app, pid,
        base_version=1,
        changes=[
            {"id": "p_111111111111", "text": "这边改的第一段。"},
            {"after": "p_222222222222", "text": "只该有一份的新段。"},
        ],
    )

    def lose_receipt(self, work_id, base_version, edits):
        fake.edit_on_desk(desk_state_path, work_id, edits, edit_source="studio")
        raise dp.DeskAway("回话丢了", code="retry_later", retry="later")

    orig_save = dp.DeskPort.save
    monkeypatch.setattr(dp.DeskPort, "save", lose_receipt)
    assert desk_sheet.flush(app, pid, force=True)["status"] == "away"
    monkeypatch.setattr(dp.DeskPort, "save", orig_save)

    # Planning Desk subsequently edits segment 1 before Studio reopens/resumes.
    fake.edit_on_desk(
        desk_state_path,
        "w_demo",
        [{"id": "p_111111111111", "text": "那边又改的第一段。"}],
        edit_source="planning_desk",
    )

    # Reopen and resume pending sends -> must NOT insert the new segment a second time.
    desk_sheet.resume_pending(app, background=False)
    desk_segs = fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]
    texts = [s["text"] for s in desk_segs]
    assert texts.count("只该有一份的新段。") == 1
    assert desk_segs[0]["text"] == "那边又改的第一段。"
    final_copy = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert final_copy["sending"] is None


def test_desk_sheet_has_no_internal_port_calls_no_asserts_and_narrow_excepts():
    # #8 & #14 static guard
    src = Path(__file__).resolve().parents[1] / "studio" / "script_sheet" / "desk_sheet.py"
    code = src.read_text(encoding="utf-8")
    assert "port._run(" not in code
    assert "port._require_data(" not in code
    assert "dp._validate_" not in code
    assert "\nassert " not in code and "        assert " not in code
    assert code.count("except Exception") <= 2  # only outer daemon thread boundaries


@pytest.mark.parametrize("remote_action", ["edit", "delete"])
@pytest.mark.parametrize("keep", ["desk", "here", "both"])
def test_locked_segment_settle_six_cases_no_reclash_and_no_swap(tmp_path, monkeypatch, remote_action, keep):
    from studio.script_sheet import desk_sheet

    app, store, pid, _rev, desk_state_path, _desc, _rec = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    target_id = "p_333333333333"
    orig_text = "第三段原文。"
    desk_edit_text = "台-0-3"

    lk = service.set_lock(app, pid, base_version=1, segment_id=target_id, locked=True)
    assert lk["locked"] is True

    if remote_action == "edit":
        fake.edit_on_desk(desk_state_path, "w_demo", [{"id": target_id, "text": desk_edit_text}])
        expected_text = (
            desk_edit_text
            if keep == "desk"
            else orig_text
            if keep == "here"
            else f"{desk_edit_text} {orig_text}"
        )
    else:
        fake.edit_on_desk(desk_state_path, "w_demo", [{"id": target_id, "drop": True}])
        expected_text = None if keep == "desk" else orig_text

    desk_sheet._refresh_copy(app, pid)
    sheet_clash = service.read_sheet(app, pid, "script")
    clashes = sheet_clash["link"]["clashes"]
    assert len(clashes) == 1
    assert clashes[0]["id"] == target_id
    assert clashes[0]["hereText"] == orig_text
    assert clashes[0]["deskText"] == (desk_edit_text if remote_action == "edit" else None)

    settled = desk_sheet.settle(app, pid, segment_id=target_id, keep=keep)
    assert settled["clashes"] == []

    # Three consecutive reads + refreshes must stay clash-free with matching text.
    for _ in range(3):
        desk_sheet._refresh_copy(app, pid)
        shown = service.read_sheet(app, pid, "script")
        assert shown["link"]["clashes"] == []
        screen_texts = [s["text"] for s in shown["script"]["segments"]]
        desk_texts = [s["text"] for s in fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]]
        assert screen_texts == desk_texts
        if expected_text is None:
            assert orig_text not in screen_texts
            assert target_id not in [s["id"] for s in shown["script"]["segments"]]
        else:
            assert expected_text in screen_texts
            matched = next(s for s in shown["script"]["segments"] if s["text"] == expected_text)
            assert matched["locked"] is True


def test_duplicate_new_segment_without_was_keeps_old_text_in_both_paths(tmp_path, monkeypatch):
    from studio.script_sheet import desk_sheet

    app, store, pid, _rev, desk_state_path, _desc, _rec = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    # Path A: still in `mine` (not flushed yet)
    r1 = service.save_draft(
        app, pid, base_version=1,
        changes=[{"after": "p_111111111111", "id": "new_dup_1", "text": "旧新段文字。"}],
    )
    assert r1["saved"] == ["new_dup_1"]

    # Same text again -> no-op, nothing in kept
    service.save_draft(
        app, pid, base_version=1,
        changes=[{"after": "p_111111111111", "id": "new_dup_1", "text": "旧新段文字。"}],
    )
    copy_same = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert copy_same["kept"] == []

    # Different text without `was` -> old text saved to `kept`
    service.save_draft(
        app, pid, base_version=1,
        changes=[{"after": "p_111111111111", "id": "new_dup_1", "text": "覆盖后的新段文字。"}],
    )
    copy_a = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert any(k["segmentId"] == "new_dup_1" and k["text"] == "旧新段文字。" for k in copy_a["kept"])
    sheet_a = service.read_sheet(app, pid, "script")
    assert any(
        any(k["text"] == "旧新段文字。" for k in (v.get("kept") or []))
        for v in sheet_a["versions"]
    )

    # Flush so `new_dup_1` is aliased to a real Planning Desk ID
    assert desk_sheet.flush(app, pid, force=True)["status"] == "saved"
    copy_flushed = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    real_id = copy_flushed["aliases"]["new_dup_1"]
    assert real_id != "new_dup_1"

    # Path B: already aliased to real ID -> same text is no-op, different text saves old text to `kept`
    service.save_draft(
        app, pid, base_version=copy_flushed["base"]["version"],
        changes=[{"after": "p_111111111111", "id": "new_dup_1", "text": "覆盖后的新段文字。"}],
    )
    copy_b_same = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert not any(k["segmentId"] == real_id for k in copy_b_same["kept"])

    service.save_draft(
        app, pid, base_version=copy_flushed["base"]["version"],
        changes=[{"after": "p_111111111111", "id": "new_dup_1", "text": "第三次覆盖的新段文字。"}],
    )
    copy_b = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert any(k["segmentId"] == real_id and k["text"] == "覆盖后的新段文字。" for k in copy_b["kept"])
    assert any(s["id"] == real_id and s["text"] == "第三次覆盖的新段文字。" for s in desk_sheet._effective_segments(copy_b))


def test_flush_timeout_distinguished_from_offline_away(tmp_path, monkeypatch):
    """Subprocess timeout reports busy/sending rather than misreporting true offline away."""
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")
    service.save_draft(app, pid, base_version=1, changes=[{"id": "p_111111111111", "text": "超时验证。"}])

    orig_save = dp.DeskPort.save
    monkeypatch.setattr(
        dp.DeskPort,
        "save",
        lambda self, *a, **k: (_ for _ in ()).throw(dp.DeskAway("连策划台超时了，稍后再试", code="timeout", retry="later")),
    )
    res_timeout = desk_sheet.flush(app, pid, force=True)
    assert res_timeout["status"] == "busy", res_timeout
    assert res_timeout.get("reason") == "timeout", res_timeout
    sheet_timeout = service.read_sheet(app, pid, "script")
    assert sheet_timeout["link"]["state"] == "waiting"
    assert sheet_timeout["link"]["why"] == "sending", sheet_timeout["link"]

    # True offline still reports status=away and link.why=away
    monkeypatch.setattr(dp.DeskPort, "save", orig_save)
    _set_desk_mode(desk_state_path, "away")
    res_away = desk_sheet.flush(app, pid, force=True)
    assert res_away["status"] == "away", res_away
    sheet_away = service.read_sheet(app, pid, "script")
    assert sheet_away["link"]["why"] == "away", sheet_away["link"]


def test_consecutive_timeouts_escalate_from_busy_to_away_and_reset_after_save(tmp_path, monkeypatch):
    """First timeout reports busy/sending; second consecutive timeout switches to away until a save succeeds."""
    from studio.script_sheet import desk_sheet

    app, store, pid, _, desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")
    service.save_draft(app, pid, base_version=1, changes=[{"id": "p_111111111111", "text": "连续超时。"}])

    orig_save = dp.DeskPort.save
    orig_show = dp.DeskPort.show

    def raise_timeout(self, *a, **k):
        raise dp.DeskAway("连策划台超时了，稍后再试", code="timeout", retry="later")

    monkeypatch.setattr(dp.DeskPort, "save", raise_timeout)
    monkeypatch.setattr(dp.DeskPort, "show", raise_timeout)

    r1 = desk_sheet.flush(app, pid, force=True)
    assert r1["status"] == "busy" and r1.get("reason") == "timeout", r1
    assert service.read_sheet(app, pid, "script")["link"]["why"] == "sending"

    r2 = desk_sheet.flush(app, pid, force=True)
    assert r2["status"] == "away", r2
    assert service.read_sheet(app, pid, "script")["link"]["why"] == "away"

    # Successful flush resets retryIndex to 0, so a fresh timeout starts from busy again
    monkeypatch.setattr(dp.DeskPort, "save", orig_save)
    monkeypatch.setattr(dp.DeskPort, "show", orig_show)
    assert desk_sheet.flush(app, pid, force=True)["status"] == "saved"
    copy_ok = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert copy_ok["retryIndex"] == 0

    service.save_draft(app, pid, base_version=2, changes=[{"id": "p_111111111111", "text": "重置后再超时。"}])
    monkeypatch.setattr(dp.DeskPort, "save", raise_timeout)
    r3 = desk_sheet.flush(app, pid, force=True)
    assert r3["status"] == "busy" and r3.get("reason") == "timeout", r3
    assert service.read_sheet(app, pid, "script")["link"]["why"] == "sending"


def test_refresh_copy_timeout_with_no_pending_edits_marks_away(tmp_path, monkeypatch):
    """Reading latest copy timing out with zero pending edits must report link.why=away, not sending."""
    from studio.script_sheet import desk_sheet

    app, _store, pid, _, _desk_state_path, _, _ = _make_delivered_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    monkeypatch.setattr(
        dp.DeskPort,
        "show",
        lambda self, *a, **k: (_ for _ in ()).throw(dp.DeskAway("连策划台超时了，稍后再试", code="timeout", retry="later")),
    )
    desk_sheet._refresh_copy(app, pid)
    sheet = service.read_sheet(app, pid, "script")
    assert sheet["link"]["pending"] == 0
    assert sheet["link"]["state"] == "waiting"
    assert sheet["link"]["why"] == "away", sheet["link"]


def test_w1_put_to_desk_same_title_two_projects_get_two_works_and_retry_keeps_one(tmp_path, monkeypatch):
    from studio.script_sheet import desk_sheet

    media_root = tmp_path / "media"
    media_root.mkdir()
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    state_dir = tmp_path / "state"
    store = ProjectStore(state_dir)
    proj_a = store.create_project(title="完全相同的项目标题", platform="抖音")
    proj_b = store.create_project(title="完全相同的项目标题", platform="抖音")
    for p in (proj_a, proj_b):
        store.save_blocks(
            p["id"],
            "script",
            [{"id": "b1", "title": "正文", "body": "第一句。\n第二句。", "locked": False}],
            base_version=p["documents"]["script"]["version"],
            actor="user",
            reason="seed",
        )
    desk_state_path = tmp_path / "desk_state.json"
    fake.write_state(desk_state_path, fake.default_state())
    app = SimpleNamespace(
        store=store,
        planning_command=[sys.executable, FAKE_SCRIPT, "--state", str(desk_state_path)],
    )

    res_a = desk_sheet.put_to_desk(app, proj_a["id"])
    res_b = desk_sheet.put_to_desk(app, proj_b["id"])
    assert res_a["workId"] != res_b["workId"]

    # Simulate local copy lost after `works new` succeeded for proj_c: retrying gets the SAME workId
    proj_c = store.create_project(title="重试防重标题", platform="抖音")
    res_c1 = desk_sheet.put_to_desk(app, proj_c["id"])
    _copy_path(store, proj_c["id"]).unlink()
    res_c2 = desk_sheet.put_to_desk(app, proj_c["id"])
    assert res_c2["workId"] == res_c1["workId"]


def test_w1_put_to_desk_sanitizes_sent_title_without_modifying_local_project_title(tmp_path, monkeypatch):
    from studio.script_sheet import desk_sheet

    media_root = tmp_path / "media"
    media_root.mkdir()
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    state_dir = tmp_path / "state"
    store = ProjectStore(state_dir)
    raw_title = "本机原标题\n第二行\x07第三行"
    proj = store.create_project(title=raw_title, platform="抖音")
    pid = proj["id"]
    desk_state_path = tmp_path / "desk_state.json"
    fake.write_state(desk_state_path, fake.default_state())
    app = SimpleNamespace(
        store=store,
        planning_command=[sys.executable, FAKE_SCRIPT, "--state", str(desk_state_path)],
    )

    res = desk_sheet.put_to_desk(app, pid)
    sent_title = fake.read_state(desk_state_path)["works"][res["workId"]]["title"]
    assert sent_title == "本机原标题 第二行 第三行"
    assert store.get_project(pid)["title"] == raw_title

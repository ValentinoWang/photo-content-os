"""Tests for speech handoff listener classification, gate protection, late scripts, and stale cleanup (S02b5)."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import sys

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from atomic_write import write_bytes_atomic, write_json_atomic  # noqa: E402
from creative import speech_job  # noqa: E402
import media as media_mod  # noqa: E402
from media_ops.first_cut_gate import gate_path, read_gate, write_gate  # noqa: E402
from media_ops.media_project_selection import RefineRun, delivered_context  # noqa: E402
from studio import speech  # noqa: E402
from studio.desk import cli  # noqa: E402
from studio.direct import deliver as direct_deliver  # noqa: E402
from studio.direct.handoff_contract import run_record_path, selection_root  # noqa: E402
from studio.script_sheet import service as script_service  # noqa: E402
from studio.server import StudioApplication  # noqa: E402
from studio.project_store import ProjectStore  # noqa: E402
from test_speech_run import (  # noqa: E402
    _FakeProvider,
    _browser_headers,
    _create_project,
    _setup_world,
    _speech_show,
    _start_server,
    _stop_server,
    _wait_for,
    _write_handoff,
)


def _run_dir(world: dict, job_id: str) -> Path:
    digest = hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:32]
    return world["workspace_dir"] / "runs" / digest


def _set_run_steps(world: dict, job_id: str, steps: list[dict]) -> None:
    sroot = selection_root(world["media_root"])
    path = run_record_path(sroot, job_id)
    record = json.loads(path.read_text(encoding="utf-8"))
    record["steps"] = steps
    write_json_atomic(path, record, random_temp=True, cleanup="error", mode=0o600)


def _video_json_path(world: dict, job_id: str) -> Path:
    return world["workspace_dir"] / "video-inputs" / job_id / "video.json"


def _set_video_line(world: dict, job_id: str, line_value) -> None:
    vp = _video_json_path(world, job_id)
    data = json.loads(vp.read_text(encoding="utf-8"))
    data["line"] = line_value
    write_json_atomic(vp, data, random_temp=True, cleanup="error", mode=0o600)


@pytest.mark.parametrize("order", [("direct", "suggest", "spoken"), ("spoken", "suggest", "direct")])
def test_watcher_three_lines_both_orders(tmp_path, monkeypatch, order):
    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    sroot = selection_root(world["media_root"])
    provider = _FakeProvider()
    server, app, worker = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(server)
        p_direct = app.store.create_project(title="直出作品", local_workspace=str(world["project_dir"]))
        p_suggest = app.store.create_project(title="按素材剪作品", local_workspace=str(world["project_dir"]))
        p_spoken = _create_project(app, world["project_dir"], title="口播作品")

        # Direct job already has release gate.
        direct_job = "job_line_direct"
        suggest_job = "job_line_suggest"
        spoken_job = "job_line_spoken"
        write_gate(sroot, direct_job, state="release", steps=[])

        sug_dir = world["project_dir"] / "ai-analysis"
        sug_dir.mkdir(parents=True, exist_ok=True)
        write_json_atomic(sug_dir / "edit_suggestions.json", {"suggestions": []}, random_temp=True, cleanup="error")

        # Start real background watcher on StudioApplication.
        speech.watch_handoffs(app)

        def stage(kind: str) -> None:
            if kind == "direct":
                _write_handoff(world, p_direct, job_id=direct_job, line="direct", script_segments=[])
            elif kind == "suggest":
                _write_handoff(world, p_suggest, job_id=suggest_job, script_segments=[])
            else:
                _write_handoff(world, p_spoken, job_id=spoken_job, line="spoken")

        for item in order:
            stage(item)
            time.sleep(0.05)

        # Wait for the watcher to pick up the spoken job and advance to asking.
        spoken_data = _wait_for(
            lambda: (
                lambda d: d if d.get("runId") and d.get("state") == "asking" else None
            )(_speech_show(server, hdr, p_spoken["id"])[1]["data"]),
            timeout=25.0,
        )
        assert spoken_data["runId"] is not None
        assert spoken_data["state"] == "asking"

        # Extra scans must never touch direct or suggest.
        speech.scan_handoffs(app)
        assert speech._list_project_ledgers(app, p_direct["id"]) == []
        assert speech._list_project_ledgers(app, p_suggest["id"]) == []
        assert read_gate(sroot, direct_job)["state"] == "release"
        assert read_gate(sroot, suggest_job) is None
        assert len(provider.submits) == 0
    finally:
        speech.stop_watcher(app)
        _stop_server(server, worker)


def test_line_field_variants_late_descriptor_and_empty_takes(tmp_path, monkeypatch, caplog):
    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    sroot = selection_root(world["media_root"])
    server, app, worker = _start_server(world, provider=_FakeProvider())
    try:
        hdr = _browser_headers(server)

        # 1) teaching -> skipped
        p_teach = _create_project(app, world["project_dir"], title="教学")
        _write_handoff(world, p_teach, job_id="job_var_teaching", line="teaching")

        # 2) direct -> skipped
        p_dir = _create_project(app, world["project_dir"], title="直出")
        _write_handoff(world, p_dir, job_id="job_var_direct", line="direct")

        # 3) unknown line value -> skipped + warning logged
        p_unk = _create_project(app, world["project_dir"], title="未知线")
        _write_handoff(world, p_unk, job_id="job_var_unknown", line="experimental_v9")

        # 4) no line + compose step -> skipped
        p_comp = _create_project(app, world["project_dir"], title="旧直出compose")
        _write_handoff(world, p_comp, job_id="job_var_compose")
        _set_run_steps(world, "job_var_compose", [{"action": "compose", "function": "render", "kwargs": {}}])

        # 5) no line + native-suggest.json -> skipped
        p_nat = _create_project(app, world["project_dir"], title="旧建议native")
        _write_handoff(world, p_nat, job_id="job_var_native")
        rnat = _run_dir(world, "job_var_native")
        rnat.mkdir(parents=True, exist_ok=True)
        write_json_atomic(rnat / "native-suggest.json", {"suggestions": []}, random_temp=True, cleanup="error")

        # 6) line="spoken" + direct-deliver.lock -> skipped (direct delivering overrides line!)
        p_dd = _create_project(app, world["project_dir"], title="直出中")
        _write_handoff(world, p_dd, job_id="job_var_ddlock", line="spoken")
        rdd = _run_dir(world, "job_var_ddlock")
        rdd.mkdir(parents=True, exist_ok=True)
        (rdd / "direct-deliver.lock").write_bytes(b"")

        # 7) empty takes with line="direct" and line="spoken" -> skipped, no error
        p_emp_d = app.store.create_project(title="直出无录像", local_workspace=str(world["project_dir"]))
        _write_handoff(world, p_emp_d, job_id="job_var_empty_d", line="direct", takes=[], script_segments=[])
        p_emp_s = _create_project(app, world["project_dir"], title="口播无录像")
        _write_handoff(world, p_emp_s, job_id="job_var_empty_s", line="spoken", takes=[])

        # 8) late video.json: absent for 2 rounds, arrives on round 3 -> accepted!
        p_late = _create_project(app, world["project_dir"], title="描述文件晚到")
        _write_handoff(world, p_late, job_id="job_var_late", line="spoken")
        vp_late = _video_json_path(world, "job_var_late")
        saved_late = vp_late.read_bytes()
        vp_late.unlink()

        # 9) corrupt video.json on round 1 -> skipped; repaired on round 2 -> accepted!
        p_bad = _create_project(app, world["project_dir"], title="描述文件损坏")
        _write_handoff(world, p_bad, job_id="job_var_corrupt", line="spoken")
        vp_bad = _video_json_path(world, "job_var_corrupt")
        saved_bad = vp_bad.read_bytes()
        vp_bad.write_text("{corrupt", encoding="utf-8")

        with caplog.at_level("WARNING", logger="studio.speech"):
            speech.scan_handoffs(app)
            speech.scan_handoffs(app)

        assert any("experimental_v9" in rec.getMessage() or "读不懂" in rec.getMessage() for rec in caplog.records)

        for p, jid in (
            (p_teach, "job_var_teaching"),
            (p_dir, "job_var_direct"),
            (p_unk, "job_var_unknown"),
            (p_comp, "job_var_compose"),
            (p_nat, "job_var_native"),
            (p_dd, "job_var_ddlock"),
            (p_emp_d, "job_var_empty_d"),
            (p_emp_s, "job_var_empty_s"),
            (p_late, "job_var_late"),
            (p_bad, "job_var_corrupt"),
        ):
            assert speech._list_project_ledgers(app, p["id"]) == [], jid
            assert read_gate(sroot, jid) is None, jid

        # Round 3: late and corrupt descriptors arrive.
        vp_late.write_bytes(saved_late)
        vp_bad.write_bytes(saved_bad)
        speech.scan_handoffs(app)

        assert _speech_show(server, hdr, p_late["id"])[1]["data"]["runId"] is not None
        assert _speech_show(server, hdr, p_bad["id"])[1]["data"]["runId"] is not None

        # Non-skipped cases remain clean.
        for p, jid in (
            (p_teach, "job_var_teaching"),
            (p_dir, "job_var_direct"),
            (p_unk, "job_var_unknown"),
            (p_comp, "job_var_compose"),
            (p_nat, "job_var_native"),
            (p_dd, "job_var_ddlock"),
            (p_emp_d, "job_var_empty_d"),
            (p_emp_s, "job_var_empty_s"),
        ):
            assert speech._list_project_ledgers(app, p["id"]) == [], jid
            assert read_gate(sroot, jid) is None, jid

        # Legacy client without line, with script and no direct/suggest markers -> accepted.
        p_leg = _create_project(app, world["project_dir"], title="旧版口播")
        _write_handoff(world, p_leg, job_id="job_var_legacy")
        speech.scan_handoffs(app)
        assert _speech_show(server, hdr, p_leg["id"])[1]["data"]["runId"] is not None
    finally:
        _stop_server(server, worker)


def test_direct_deliver_race_with_watcher_50_rounds(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    sroot = selection_root(world["media_root"])
    server, app, worker = _start_server(world, provider=_FakeProvider())
    try:
        proj = _create_project(app, world["project_dir"], title="并发放行直出")
        job_id = "job_race_direct_50"
        _write_handoff(world, proj, job_id=job_id, line="spoken")
        rdir = _run_dir(world, job_id)
        rdir.mkdir(parents=True, exist_ok=True)
        (rdir / "direct-deliver.lock").write_bytes(b"")

        for i in range(50):
            barrier = threading.Barrier(2)
            errors: list[BaseException] = []

            def writer() -> None:
                try:
                    barrier.wait(timeout=5)
                    direct_deliver._ensure_release_gate(sroot, job_id)
                except BaseException as exc:
                    errors.append(exc)

            def scanner() -> None:
                try:
                    barrier.wait(timeout=5)
                    speech.scan_handoffs(app)
                except BaseException as exc:
                    errors.append(exc)

            t1 = threading.Thread(target=writer)
            t2 = threading.Thread(target=scanner)
            t1.start()
            t2.start()
            t1.join(timeout=5)
            t2.join(timeout=5)
            assert not errors, (i, errors)
            assert read_gate(sroot, job_id)["state"] == "release", i
            assert speech._list_project_ledgers(app, proj["id"]) == [], i
    finally:
        _stop_server(server, worker)


def test_empty_script_ten_scans_no_hash_then_picks_up_on_write(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    sroot = selection_root(world["media_root"])
    hash_calls: list[str] = []
    probe_calls: list[str] = []
    orig_sha = media_mod.file_sha256
    orig_probe = speech_job._probe_audio_duration

    def counting_sha(path, **kwargs):
        hash_calls.append(str(path))
        return orig_sha(path, **kwargs)

    def counting_probe(path):
        probe_calls.append(str(path))
        return orig_probe(path)

    monkeypatch.setattr(media_mod, "file_sha256", counting_sha)
    monkeypatch.setattr(speech_job, "_probe_audio_duration", counting_probe)
    media_mod._SHA256_CACHE.clear()
    speech._DURATION_CACHE.clear()

    provider = _FakeProvider()
    server, app, worker = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(server)
        proj = app.store.create_project(title="先交稿后写稿", local_workspace=str(world["project_dir"]))
        job_id = "job_late_script"
        _write_handoff(world, proj, job_id=job_id, line="spoken", script_segments=[])

        for _ in range(10):
            speech.scan_handoffs(app)

        assert speech._list_project_ledgers(app, proj["id"]) == []
        assert read_gate(sroot, job_id) is None
        assert hash_calls == []
        assert probe_calls == []

        # Now write the script; unreadable round first must still skip cleanly.
        orig_read = script_service.read_sheet
        monkeypatch.setattr(
            script_service,
            "read_sheet",
            lambda a, pid, page="script": (_ for _ in ()).throw(OSError("transient"))
            if pid == proj["id"]
            else orig_read(a, pid, page),
        )
        speech.scan_handoffs(app)
        assert speech._list_project_ledgers(app, proj["id"]) == []
        assert read_gate(sroot, job_id) is None
        assert hash_calls == []
        assert probe_calls == []

        monkeypatch.setattr(script_service, "read_sheet", orig_read)
        vp = _video_json_path(world, job_id)
        desc = json.loads(vp.read_text(encoding="utf-8"))
        desc["segments"] = [{"id": "seg_1", "text": "这是第段话。"}]
        write_json_atomic(vp, desc, random_temp=True, cleanup="error", mode=0o600)
        speech.scan_handoffs(app)

        data = _wait_for(
            lambda: (
                lambda d: d if d.get("runId") and d.get("state") == "asking" else None
            )(_speech_show(server, hdr, proj["id"])[1]["data"]),
            timeout=25.0,
        )
        assert data["state"] == "asking"
        assert len(provider.submits) == 0
    finally:
        _stop_server(server, worker)


def test_stale_script_empty_ledger_hidden_and_not_deleted(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    server, app, worker = _start_server(world, provider=_FakeProvider())
    try:
        hdr = _browser_headers(server)
        proj = app.store.create_project(title="旧坏口播记录", local_workspace=str(world["project_dir"]))
        run_id = "sp_" + "a" * 16
        lpath = speech._ledger_path(app, proj["id"], run_id)
        stale_ledger = {
            "schema": speech.LEDGER_SCHEMA,
            "runId": run_id,
            "projectId": proj["id"],
            "line": "desk",
            "jobId": "job_stale_empty",
            "version": 0,
            "state": "failed",
            "takes": [
                {
                    "no": 1,
                    "name": "take-01.mp4",
                    "sha256": world["takes"][0]["sha256"],
                    "startMs": None,
                    "endMs": None,
                    "takeKey": speech_job.take_key({"sha256": world["takes"][0]["sha256"], "startMs": None, "endMs": None}),
                }
            ],
            "fail": {"code": "script_empty", "reason": "这件作品还没有口播稿，先去写稿子", "next": "先写好口播稿再开始"},
            "createdAt": "2026-12-25T00:00:00Z",
        }
        write_json_atomic(lpath, stale_ledger, random_temp=True, cleanup="error", mode=0o600)

        c, resp = _speech_show(server, hdr, proj["id"])
        assert c == 200
        assert resp["data"]["runId"] is None
        assert resp["data"]["fail"] is None
        assert resp["data"]["state"] in {"pick", "empty"}
        assert lpath.is_file(), "stale ledger file must not be deleted"
    finally:
        _stop_server(server, worker)


def test_direct_deliver_reclick_restores_overwritten_failed_gate(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    sroot = selection_root(world["media_root"])
    app = StudioApplication(ProjectStore(world["state_dir"]))
    proj = app.store.create_project(title="直出补放行", local_workspace=str(world["project_dir"]))
    job_id = "job_restore_gate"
    _write_handoff(world, proj, job_id=job_id, line="direct", script_segments=[])
    vp = _video_json_path(world, job_id)
    desc = json.loads(vp.read_text(encoding="utf-8"))
    desc["public_account_id"] = "account_fixture"
    write_json_atomic(vp, desc, random_temp=True, cleanup="error", mode=0o600)

    src_mp4 = world["project_dir"] / world["takes"][0]["ref"]
    sha = media_mod.file_sha256(src_mp4)
    from studio.roughcut import film_store

    def fake_checker(video, **kwargs):
        return {
            "state": "ready",
            "checks": [{"id": "sound", "title": "声音", "status": "pass", "detail": "正常", "errorCodes": []}],
            "summary": {},
            "meta": {"durationSeconds": 3.2, "width": 160, "height": 90, "fps": 25.0},
            "errorCodes": [],
        }

    version = film_store.receive_film(
        Path(app.store.state_dir),
        project_id=proj["id"],
        revision=proj["revision"],
        source_kind="direct",
        export_id=f"direct-{job_id}-{sha[:12]}",
        local_ref=src_mp4,
        sha256=sha,
        check_runner=fake_checker,
    )
    version = film_store.show_film(
        Path(app.store.state_dir),
        project_id=proj["id"],
        version_id=version["versionId"],
        include_stored_path=True,
    )

    identity = json.loads(_video_json_path(world, job_id).read_text(encoding="utf-8"))["identity"]
    from studio.desk.runtime import _EXECUTION

    token = _EXECUTION.set({"job_id": "exec_restore", "ask_id": None})
    try:
        ctx = delivered_context(app.store, proj["id"], identity, media=world["media_root"])
        direct_deliver.submit_direct(app, ctx, version, key="restore-1")
    finally:
        _EXECUTION.reset(token)

    assert read_gate(sroot, job_id)["state"] == "release"

    # Simulate the old bug having overwritten the gate back to failed.
    write_gate(
        sroot,
        job_id,
        state="failed",
        steps=[{"step": "transcribe", "status": "failed", "failureCode": "script_empty"}],
        leave_release_reason="simulate_old_bug",
    )
    assert read_gate(sroot, job_id)["state"] == "failed"

    st_before = direct_deliver.direct_deliver_state(app, proj["id"])
    assert st_before["available"] is True
    assert st_before["state"] == "failed"
    assert "再点一次" in st_before["message"]

    token = _EXECUTION.set({"job_id": "exec_restore_2", "ask_id": None})
    try:
        ctx = delivered_context(app.store, proj["id"], identity, media=world["media_root"])
        with patch("studio.desk.device.device_status", return_value={"running": True}):
            direct_deliver.submit_direct(app, ctx, version, key="restore-2")
    finally:
        _EXECUTION.reset(token)

    assert read_gate(sroot, job_id)["state"] == "release"


def test_retry_copy_unified_to_try_again():
    for key, entry in speech._BUILD_FAILURE_MAP.items():
        assert "「重试」" not in entry[2] and "「重试」" not in entry[3], (key, entry)
        assert "后重试" not in entry[2] and "后重试" not in entry[3], (key, entry)
    assert "「重试」" not in speech._DEFAULT_FAIL_REASON[0]
    assert "「重试」" not in speech._DEFAULT_FAIL_REASON[1]
    for code, (reason, next_action) in speech._FAIL_REASON_BY_CODE.items():
        assert "「重试」" not in reason and "「重试」" not in next_action, (code, reason, next_action)
        assert "后重试" not in reason and "后重试" not in next_action, (code, reason, next_action)
    for code, tmpl in speech._TAKE_SCOPED_FAIL_TEMPLATES.items():
        assert "「重试」" not in tmpl and "后重试" not in tmpl, (code, tmpl)


def test_corrupt_ledger_blocks_new_run_across_five_scans(tmp_path, monkeypatch, caplog):
    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    server, app, worker = _start_server(world, provider=_FakeProvider())
    try:
        proj = _create_project(app, world["project_dir"], title="坏账监听不新建")
        pid = proj["id"]
        pdir = speech._project_speech_dir(app, pid)
        pdir.mkdir(parents=True, exist_ok=True)
        bad_path = pdir / "sp_0000000000000009.json"
        bad_bytes = b'{"broken": true'
        write_bytes_atomic(bad_path, bad_bytes, random_temp=True, cleanup="error", mode=0o600)

        _write_handoff(world, proj, job_id="job_bad_5_scans", line="spoken")
        with caplog.at_level("WARNING", logger="studio.speech"):
            for _ in range(5):
                created = speech.scan_handoffs(app)
                assert created == []
        assert sorted(p.name for p in pdir.glob("*.json")) == [bad_path.name]
        assert bad_path.read_bytes() == bad_bytes
        assert any("不新建" in rec.getMessage() for rec in caplog.records)
    finally:
        _stop_server(server, worker)

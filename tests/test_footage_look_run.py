"""F37: non-blocking look drafts, incremental merges, full progress plan, single-flight, and safe revisions."""
from __future__ import annotations

import json
import time
from threading import Event
from types import SimpleNamespace

import pytest

from scripts.atomic_write import write_bytes_atomic, write_json_atomic
from scripts.media import file_sha256, stable_json_hash
from scripts.media_ops import rename_media_file as naming
from studio.desk import cli, jobs
from studio.inbox_manifest import _cache
from tests.test_desk_runtime import (
    _live_studio,
    _raw_http,
    _wait_job_terminal,
    _write_scan_photos,
)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))
    monkeypatch.setattr(cli, "_state", lambda: tmp_path / "state")
    return cli._state()


def _write_long_video_scan(media_root, scan_id, duration_sec=9000):
    media_root.mkdir(parents=True, exist_ok=True)
    path = media_root / f"clip_{duration_sec}.mov"
    write_bytes_atomic(path, f"synthetic-video-{duration_sec}".encode())
    row = {
        "filename": path.name,
        "extension": ".mov",
        "media_id": "1",
        "assetId": "1",
        "relative_path": path.name,
        "captured_local": "2026-05-15T13:00:00",
        "absolute_path": str(path),
        "sha256": file_sha256(path),
        "media_type": "video",
        "duration_sec": duration_sec,
        "avg_frame_rate": "25/1",
        "annotations": [],
    }
    write_json_atomic(_cache(scan_id + ".json"), {"manifest_version": 1, "items": [row]})
    return stable_json_hash(["1"]), [row]


def _make_photo_result(inputs, prefix):
    return {
        item["assetId"]: dict(
            picture=f"{prefix}{item['assetId']}",
            facts="",
            story="",
            fit="",
            tags=[],
            tier="可能有用",
            tierReason="正常",
            confidence="high",
            scene="01 测试",
            segments=[],
        )
        for item in inputs
    }


def test_look_unlocked_incremental_dedup_edit_and_revision(root, tmp_path):
    """Covers criteria ① ② ③ ④ and revision safety (model-only bump vs human edit 409)."""
    scan_id = "7" * 64
    batch_id, _ = _write_scan_photos(tmp_path / "media", scan_id, 70)
    calls = []
    chunk2_entered = Event()
    release_chunk2 = Event()

    def analyze(inputs, execution_id):
        ids = [i["assetId"] for i in inputs]
        calls.append(ids)
        if len(calls) == 2:
            chunk2_entered.set()
            assert release_chunk2.wait(10)
        return _make_photo_result(inputs, f"看图{len(calls)}-")

    with _live_studio(root) as (server, app, port, csrf, web, _):
        app.footage_vision = SimpleNamespace(
            analyze=analyze, price=lambda n: round(n * 0.01, 2), via="Codex",
        )
        base_req = {"scanId": scan_id, "batchId": batch_id}

        # Initial preview to capture pre-run revision.
        st, initial = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=base_req, headers=web)
        assert st == 200, initial
        pre_rev = initial["data"]["revision"]

        # Request quote and approve background look.
        look_req = {**base_req, "look": True}
        st, pending = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=look_req, headers=web)
        assert st == 428, pending
        st, decided = _raw_http(
            port, "POST", "/api/desk/run/asks.decide",
            body={"askId": pending["askId"], "decision": "approve"}, headers=web,
        )
        assert st == 200, decided
        job_id = decided["data"]["receipt"]["jobId"]

        # Wait until chunk 1 finished and chunk 2 is blocked inside fake model.
        assert chunk2_entered.wait(10)

        try:
            # ① Reading names returns within 1s and already contains chunk 1's results.
            t0 = time.monotonic()
            st, mid = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=base_req, headers=web)
            read_elapsed = time.monotonic() - t0
            assert st == 200, mid
            assert read_elapsed < 1.0, f"read blocked for {read_elapsed:.2f}s"
            by_id = {n["assetId"]: n for n in mid["data"]["names"]}
            chunk1_ids = set(calls[0])
            chunk2_ids = set(calls[1])
            assert all(by_id[aid]["picture"] == f"看图1-{aid}" for aid in chunk1_ids)
            assert all(not by_id[aid]["picture"] for aid in chunk2_ids)
            assert mid["data"]["revision"] > pre_rev

            # ② Editing a name with the pre-run revision succeeds within 1s (only model merged in between).
            edited_id = next(iter(chunk1_ids))
            edited_chunk2_id = next(iter(chunk2_ids))
            t1 = time.monotonic()
            st, edited = _raw_http(
                port, "POST", "/api/desk/run/footage.draft",
                body={
                    **base_req,
                    "planRevision": pre_rev,
                    "place": "用户地点",
                    "note": "用户说明",
                    "manual": [
                        {"assetId": edited_id, "picture": "用户改的1"},
                        {"assetId": edited_chunk2_id, "picture": "用户改的2"},
                    ],
                },
                headers=web,
            )
            edit_elapsed = time.monotonic() - t1
            assert st == 200, edited
            assert edit_elapsed < 1.0, f"edit blocked for {edit_elapsed:.2f}s"
            human_rev = edited["data"]["revision"]
            assert human_rev > mid["data"]["revision"]

            # Another caller holding an older revision across a human edit MUST get 409.
            st_stale, stale_body = _raw_http(
                port, "POST", "/api/desk/run/footage.draft",
                body={**base_req, "planRevision": pre_rev, "manual": [{"assetId": edited_id, "picture": "冲突改"}]},
                headers=web,
            )
            assert st_stale == 409 and stale_body["error"]["code"] == "stale_revision", stale_body

            # ③ Sending look:true while running returns the SAME jobId without quoting or calling model.
            st_dup, dup_body = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=look_req, headers=web)
            assert st_dup == 200, dup_body
            assert dup_body["data"]["jobId"] == job_id
            assert len(calls) == 2
        finally:
            release_chunk2.set()

        # ④ After chunk 2 finishes, user's edits are preserved untouched.
        final = _wait_job_terminal(port, job_id, web)
        assert final["state"] == "done", final
        st_end, end = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=base_req, headers=web)
        assert st_end == 200, end
        end_by_id = {n["assetId"]: n for n in end["data"]["names"]}
        assert end_by_id[edited_id]["picture"] == "用户改的1"
        assert end_by_id[edited_chunk2_id]["picture"] == "用户改的2"
        assert end["data"]["place"] == "用户地点"
        assert end["data"]["note"] == "用户说明"
        for aid in chunk1_ids - {edited_id}:
            assert end_by_id[aid]["picture"] == f"看图1-{aid}"
        for aid in chunk2_ids - {edited_chunk2_id}:
            assert end_by_id[aid]["picture"] == f"看图2-{aid}"


def test_resume_after_intermediate_edit_does_not_reanalyze_completed_chunk(root, tmp_path):
    """Covers criterion ⑤: progress stores full plan so edits between failure and resume never re-call chunk 1."""
    scan_id = "8" * 64
    batch_id, _ = _write_scan_photos(tmp_path / "media", scan_id, 70)
    attempts = []
    fail_second = [True]

    def analyze(inputs, execution_id):
        ids = [i["assetId"] for i in inputs]
        attempts.append(ids)
        if fail_second[0] and len(attempts) == 2:
            raise RuntimeError("drop on chunk 2")
        return _make_photo_result(inputs, f"续看{len(attempts)}-")

    with _live_studio(root) as (server, app, port, csrf, web, _):
        app.footage_vision = SimpleNamespace(
            analyze=analyze, price=lambda n: round(n * 0.01, 2), via="Codex",
        )
        base_req = {"scanId": scan_id, "batchId": batch_id}
        look_req = {**base_req, "look": True}

        st, pending = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=look_req, headers=web)
        assert st == 428, pending
        st, decided = _raw_http(
            port, "POST", "/api/desk/run/asks.decide",
            body={"askId": pending["askId"], "decision": "approve"}, headers=web,
        )
        assert st == 200, decided
        job = _wait_job_terminal(port, decided["data"]["receipt"]["jobId"], web)
        assert job["state"] == "failed" and job["charged"] is None
        assert len(attempts) == 2
        chunk1_ids = set(attempts[0])
        chunk2_ids = set(attempts[1])

        # Edit one photo in chunk 2 (shrinking pending set) and one in chunk 1.
        edited_c2 = next(iter(chunk2_ids))
        edited_c1 = next(iter(chunk1_ids))
        st, edited = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={
                **base_req,
                "manual": [
                    {"assetId": edited_c1, "picture": "中断后改1"},
                    {"assetId": edited_c2, "picture": "中断后改2"},
                ],
            },
            headers=web,
        )
        assert st == 200, edited
        rec = edited["data"]["reviewRecovery"]
        assert rec is not None
        assert rec["completedCalls"] == 1 and rec["totalCalls"] == 2
        assert rec["completedFrames"] == 64 and rec["totalFrames"] == 70

        # Plain look:true stays blocked at 409 with accurate recovery.
        fail_second[0] = False
        st_blk, bd_blk = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=look_req, headers=web)
        assert st_blk == 409 and bd_blk["error"]["code"] == "charge_unknown", bd_blk
        assert bd_blk["error"]["reviewRecovery"]["completedCalls"] == 1

        # Resume with ackDoubleCharge: must NOT re-call any photo from chunk 1.
        st_res, resumed = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={**look_req, "resume": True, "ackDoubleCharge": True},
            headers=web,
        )
        assert st_res == 200, resumed
        final = _wait_job_terminal(port, resumed["data"]["jobId"], web)
        assert final["state"] == "done", final
        assert len(attempts) == 3
        assert not (chunk1_ids & set(attempts[2])), f"re-analyzed chunk 1 assets: {chunk1_ids & set(attempts[2])}"
        assert set(attempts[2]) == chunk2_ids

        # Manual edits survived completion.
        st_end, end = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=base_req, headers=web)
        assert st_end == 200, end
        end_by_id = {n["assetId"]: n for n in end["data"]["names"]}
        assert end_by_id[edited_c1]["picture"] == "中断后改1"
        assert end_by_id[edited_c2]["picture"] == "中断后改2"


def test_long_video_across_chunks_hides_partial_until_complete(root, tmp_path, monkeypatch):
    """Covers criterion ⑥: a long video split across 2 calls never leaks half results after call 1."""
    import numpy as np
    from pipeline import shot_quality

    monkeypatch.setattr(shot_quality, "read_frame", lambda path, second, config: np.zeros((64, 96, 3), np.uint8))
    scan_id = "9" * 64
    batch_id, _ = _write_long_video_scan(tmp_path / "media", scan_id, duration_sec=9000)
    calls = []
    chunk2_entered = Event()
    release_chunk2 = Event()

    def analyze(inputs, execution_id):
        item = inputs[0]
        windows = item["sheetWindows"]
        calls.append((len(windows), windows[0]["startMs"], windows[-1]["endMs"]))
        if len(calls) == 2:
            chunk2_entered.set()
            assert release_chunk2.wait(10)
        segs = [{"startMs": w["startMs"], "endMs": w["endMs"], "line": f"第{w['no']}段画面"} for w in windows]
        return {
            item["assetId"]: dict(
                picture="长途骑行",
                facts="全程记录",
                story="长骑",
                fit="长片",
                tags=["骑行"],
                tier="可能有用",
                tierReason="正常",
                confidence="high",
                scene="01 骑行",
                segments=segs,
            )
        }

    with _live_studio(root) as (server, app, port, csrf, web, _):
        app.footage_vision = SimpleNamespace(analyze=analyze, price=lambda n: round(n * 0.01, 2), via="Codex")
        base_req = {"scanId": scan_id, "batchId": batch_id}
        look_req = {**base_req, "look": True}

        st, pending = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=look_req, headers=web)
        assert st == 428, pending
        assert pending["ask"]["frames"] == 75 and pending["ask"]["calls"] == 2
        st, decided = _raw_http(
            port, "POST", "/api/desk/run/asks.decide",
            body={"askId": pending["askId"], "decision": "approve"}, headers=web,
        )
        assert st == 200, decided
        job_id = decided["data"]["receipt"]["jobId"]
        assert chunk2_entered.wait(10)

        try:
            # ⑥ After chunk 1 finishes, no half result for the video may appear in names.
            t0 = time.monotonic()
            st, mid = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=base_req, headers=web)
            assert time.monotonic() - t0 < 1.0
            assert st == 200, mid
            entry = mid["data"]["names"][0]
            assert entry["picture"] == ""
            assert entry["segments"] == []
            assert "1" in mid["data"]["uncertain"]
        finally:
            release_chunk2.set()

        final = _wait_job_terminal(port, job_id, web)
        assert final["state"] == "done", final
        st_end, end = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=base_req, headers=web)
        assert st_end == 200, end
        done_entry = end["data"]["names"][0]
        assert done_entry["picture"] == "长途骑行"
        assert len(done_entry["segments"]) == 75
        assert [s["description"] for s in done_entry["segments"]] == [f"第{i}段画面" for i in range(1, 76)]


def test_dead_owner_job_ignored_and_progress_formats(root, tmp_path):
    """Dead-process job does not block look:true; old progress format loads; corrupt plan fails loudly."""
    scan_id = "6" * 64
    batch_id, rows = _write_scan_photos(tmp_path / "media", scan_id, 2)
    plan_id = stable_json_hash([scan_id, batch_id, sorted((r["assetId"], r["sha256"]) for r in rows)])

    # Dead owner job with state=running must NOT be treated as active.
    dead_job = {
        "jobId": "desk-dead-owner",
        "kind": "desk",
        "keyHash": "0" * 64,
        "inputRevision": 0,
        "step": "正在看图",
        "state": "running",
        "charged": False,
        "resumable": False,
        "restartOnly": True,
        "owner": {"pid": 999999, "startedAt": "Thu Jan  1 00:00:00 1970"},
        "progress": {"planId": plan_id, "askId": "dead-ask"},
    }
    write_json_atomic(root / "desk-jobs" / "desk-dead-owner.json", dead_job)

    with _live_studio(root) as (server, app, port, csrf, web, _):
        app.footage_vision = SimpleNamespace(
            analyze=lambda inputs, execution_id: _make_photo_result(inputs, "活"),
            price=lambda n: round(n * 0.01, 2),
            via="Codex",
        )
        st, pending = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={"scanId": scan_id, "batchId": batch_id, "look": True},
            headers=web,
        )
        assert st == 428, pending

    # Old-format progress file (no callChunks/targets/totalFrames) remains readable.
    old_path = tmp_path / "old.progress.json"
    write_json_atomic(old_path, {
        "askId": "ask-1",
        "executionId": "exec-1",
        "completedCalls": {"0": {"1": {"picture": "旧"}}},
        "completedMotions": {"0": {"1": []}},
        "planId": plan_id,
    })
    loaded = naming._read_review_progress(old_path, "ask-1")
    assert loaded is not None and "callChunks" not in loaded
    rec, _ = naming._review_recovery("ask-1", old_path, [[("1", None)], [("2", None)]], 2)
    assert rec["completedCalls"] == 1 and rec["totalCalls"] == 2 and rec["completedFrames"] == 1

    # Corrupt new-format progress file (invalid callChunks) raises progress_unreadable.
    bad_path = tmp_path / "bad.progress.json"
    write_json_atomic(bad_path, {
        "askId": "ask-2",
        "executionId": "exec-2",
        "completedCalls": {},
        "completedMotions": {},
        "callChunks": "not-a-list",
        "targets": ["1"],
        "totalFrames": 1,
    })
    with pytest.raises(Exception) as exc_info:
        naming._read_review_progress(bad_path, "ask-2")
    assert getattr(exc_info.value, "code", None) == "progress_unreadable"

    # Also test resume hitting corrupt plan doesn't silently skip error.
    bad_text = tmp_path / "bad2.progress.json"
    write_json_atomic(bad_text, {
        "askId": "ask-3",
        "executionId": "exec-3",
        "completedCalls": {},
        "completedMotions": {},
        "callChunks": [[["1", None]]],
        "targets": ["1"],
        "totalFrames": True,  # bool must be rejected
    })
    with pytest.raises(Exception) as exc_info2:
        naming._read_review_progress(bad_text, "ask-3")
    assert getattr(exc_info2.value, "code", None) == "progress_unreadable"

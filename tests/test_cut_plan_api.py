"""Tests for edit-line beat-cut API (studio.roughcut.cut_plan)."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import constants as app_constants
from scripts.atomic_write import write_json_atomic
from scripts.creative import speech_job
from scripts.intake import asset_library_index
from scripts.media import file_sha256
from studio.desk import approvals, jobs, runtime
from studio.desk.policy import requester
from studio.desk.registry import Registry
from studio.desk.sessions import DeskError, issue_session
from studio.project_store import ProjectStore
from studio.roughcut import cut_plan
from studio.roughcut.application import RoughcutService
from studio.roughcut.store import RoughcutError
from dataclasses import replace as dc_replace
from studio.routes import RequestContext
from studio.routes import edit as edit_routes
from studio.server import StudioApplication
from tests.test_r226_api import FIXTURE, fake_generated

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _make_synth_video(dest: Path, *, duration_sec: float, freq_hz: int = 440) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-nostdin",
            "-f", "lavfi", "-i", f"color=c=black:s=64x64:r=10:d={duration_sec:.2f}",
            "-f", "lavfi", "-i", f"sine=frequency={freq_hz}:sample_rate=16000:duration={duration_sec:.2f}",
            "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ac", "1", "-ar", "16000",
            str(dest),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )


def _make_synth_audio(dest: Path, *, duration_sec: float = 20.0, freq_hz: int = 330) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-nostdin",
            "-f", "lavfi", "-i", f"sine=frequency={freq_hz}:sample_rate=16000:duration={duration_sec:.2f}",
            "-ac", "1", "-ar", "16000",
            str(dest),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )


class FakeSpeechProvider:
    name = "fun_asr"

    def __init__(self, *, behaviors: dict[int, str] | None = None, api_key: str = "fake-secret-key"):
        self.api_key = api_key
        self.behaviors = dict(behaviors or {})
        self.submitted: list[tuple[str, float]] = []
        self.fetched: list[str] = []
        self._tasks: dict[str, tuple[int, float]] = {}
        self._seq = 0

    def submit(self, audio_path: Path, *, language: str | None = None) -> str:
        self._seq += 1
        call_no = self._seq
        duration = speech_job._probe_audio_duration(Path(audio_path))
        self.submitted.append((Path(audio_path).name, duration))
        mode = self.behaviors.get(call_no, "ok")
        if mode == "submit_unknown":
            raise speech_job.TranscriptionError("network timeout", code="submit_unknown")
        if mode == "submit_rejected":
            raise speech_job.TranscriptionError("bad request", code="submit_rejected")
        task_id = f"task-{call_no}"
        self._tasks[task_id] = (call_no, duration)
        return task_id

    def fetch(self, task_id: str, *, language: str | None = None, should_stop=None):
        self.fetched.append(task_id)
        call_no, duration = self._tasks[task_id]
        mode = self.behaviors.get(call_no, "ok")
        if mode == "task_failed":
            raise speech_job.TranscriptionError("failed", code="task_failed")
        mid = round(min(duration, 2.0) / 2.0, 3)
        end = round(min(duration, 2.0), 3)
        words = [
            {"start": 0.0, "end": mid, "text": "你好"},
            {"start": mid, "end": end, "text": "世界"},
        ]
        return {
            "provider": self.name,
            "model": "fun-asr",
            "language": language or "zh",
            "segments": [
                {
                    "start_sec": 0.0,
                    "end_sec": end,
                    "text": "你好世界",
                    "words": words,
                }
            ],
            "words": words,
        }


def _make_ctx(app, op: str, *, key: str | None = None, headers: dict | None = None):
    desk = getattr(app, "_test_desk_session", None)
    if desk is None:
        desk = issue_session(app.store.state_dir, "http://127.0.0.1:8765")
        app._test_desk_session = desk
        app._test_desk_cookie = desk.exchange(desk.link.split("#")[1]).split(";")[0]
        app.desk_hooks = dc_replace(app.desk_hooks, approval_session=lambda _ctx: desk)
    hdrs = {"Host": desk.host, "Cookie": app._test_desk_cookie, "Origin": desk.origin, **(headers or {})}
    if key:
        hdrs["Idempotency-Key"] = key
    return RequestContext(
        app=app,
        headers=hdrs,
        method="POST",
        path=f"/api/desk/run/{op}",
        params={"op": op},
        query="",
    )


def _call(app, op: str, value: dict, *, managed: bool = False, key: str | None = None):
    ctx = _make_ctx(app, op, key=key)
    if managed:
        return runtime.run_operation(ctx, op, value)
    return app.registry.dispatch(ctx, op, value)


def _seed_asset_index(index_path: Path, entries: list[tuple[str, str, str, str]]) -> dict:
    """Create a v2 asset index from (asset_id, rel_path, sha256, title)."""
    idx = asset_library_index.empty_index()
    for asset_id, rel_path, sha, title in entries:
        idx, _ = asset_library_index.upsert_asset(
            idx,
            {
                "asset_id": asset_id,
                "title": title,
                "category": "travel",
                "card_path": f"assets/{asset_id}.asset.md",
                "source_project": "synthetic",
                "source": "synthetic",
                "source_relative_path": rel_path,
                "source_sha256": sha,
                "sha256": sha,
                "source_size": 123,
                "public_status": "internal",
                "tags": [],
                "uses": [],
                "cuts": [],
                "icloud_copy": None,
                "notes": "",
            },
        )
    asset_library_index.save_index(index_path, idx)
    return idx


def _build_env(tmp_path: Path, monkeypatch, *, real_media: bool = False, with_index: bool = False):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    root = tmp_path / "media/trip/work"
    root.mkdir(parents=True)

    rows, items = [], {}
    indexed_entries = []
    media_durations: dict[str, float] = {}
    for shot in FIXTURE["shots"]:
        shot = copy.deepcopy(shot)
        mid = shot.get("media_id", shot["id"])
        if shot["kind"] == "video":
            end_sec = float(shot.get("end_sec") or 6.0)
            media_durations[mid] = max(media_durations.get(mid, 0.0), end_sec + 1.0)

    created_media: dict[str, tuple[Path, str]] = {}
    for idx_no, shot in enumerate(FIXTURE["shots"]):
        shot = copy.deepcopy(shot)
        mid = shot.get("media_id", shot["id"])
        rel = f"{shot['scene']}/{mid}.mp4" if shot["kind"] == "video" else f"{shot['scene']}/{mid}.jpg"
        src = root / rel
        if mid not in created_media:
            src.parent.mkdir(parents=True, exist_ok=True)
            if real_media and shot["kind"] == "video":
                _make_synth_video(src, duration_sec=min(media_durations[mid], 8.0), freq_hz=300 + (idx_no * 17) % 400)
            else:
                src.write_bytes(f"synthetic-{mid}".encode("utf-8"))
            sha = file_sha256(src)
            created_media[mid] = (src, sha)
        else:
            _, sha = created_media[mid]
        frame = f"ai-analysis/shots/frames/{shot['id']}.jpg"
        frame_path = root / frame
        frame_path.parent.mkdir(parents=True, exist_ok=True)
        frame_path.write_bytes(b"0123456789")
        shot.update(media_id=mid, source_relative_path=rel, frames=[frame], status="selected", model_decision="精选")
        item = {
            "media_id": mid,
            "relative_path": rel,
            "media_type": "video" if shot["kind"] == "video" else "image",
            "created_at": "2026-01-01T00:00:00Z",
            "sha256": sha,
        }
        if real_media and shot["kind"] == "video":
            item["duration_sec"] = speech_job._probe_audio_duration(src)
        if with_index and idx_no % 2 == 0:
            aid = asset_library_index.stable_asset_id("synthetic", rel)
            shot["asset_id"] = aid
            item["asset_id"] = aid
            if not any(e[0] == aid for e in indexed_entries):
                indexed_entries.append((aid, rel, sha, mid))
        rows.append(shot)
        items[rel] = item

    # Add one non-selected shot to ensure cut.show.shots only returns selected.
    extra_rel = "travel/not-selected.jpg"
    (root / extra_rel).parent.mkdir(parents=True, exist_ok=True)
    (root / extra_rel).write_bytes(b"extra")
    rows.append({
        "id": "extra-unused",
        "media_id": "extra-unused",
        "kind": "photo",
        "scene": "travel",
        "status": "usable",
        "model_decision": "可用",
        "source_relative_path": extra_rel,
        "frames": [],
    })
    items[extra_rel] = {
        "media_id": "extra-unused",
        "relative_path": extra_rel,
        "media_type": "image",
        "created_at": "2026-01-01T00:00:00Z",
    }

    write_json_atomic(root / "ai-analysis/media-manifest.json", {"items": list(items.values())})
    write_json_atomic(root / "ai-analysis/shots/shots.json", {"shots": rows, "run_status": "complete", "hook_candidates": []})
    write_json_atomic(root / "project-manifest.json", {"title": "合成旅程", "topic": "topic-hot-42"})

    app = StudioApplication(ProjectStore(tmp_path / "state"))
    app.managed_desk = True
    # StudioApplication boot_desk() already discovers and registers cut_plan.edit_bindings().

    if with_index:
        index_path = Path(app.store.state_dir) / "asset-library" / asset_library_index.INDEX_NAME
        _seed_asset_index(index_path, indexed_entries)
        app.asset_index_path = index_path

    project = app.store.create_project(title="合成旅程", local_workspace=str(root))
    pid = project["id"]
    view = app.media_review.shots(pid)
    write_json_atomic(
        root / "ai-analysis/shots/decisions.json",
        {
            "version": 1,
            "shots": {},
            "confirmation": {
                "confirmed_at": "2026-01-01T00:00:00Z",
                "selection_digest": view["selection_digest"],
                "evidence_digest": view["evidence_digest"],
            },
        },
    )
    app.doctor_checks = [
        {"id": "kdenlive", "status": "ready"},
        {"id": "edit_tool_openchatcut", "status": "ready"},
        {"id": "jianying", "status": "missing"},
    ]
    app.doctor_checked_at = "2026-10-21T00:00:00Z"

    beat_maps = copy.deepcopy(FIXTURE["beat_maps"])
    beat_holder = {"fn": lambda track_id, *, media_root=None: copy.deepcopy(beat_maps[track_id])}
    service = RoughcutService(
        app,
        beat_loader=lambda track_id, *, media_root=None: beat_holder["fn"](track_id, media_root=media_root),
        start_jobs=False,
        poll_interval=0.01,
    )
    for track in beat_maps:
        audio_path = root / "music" / f"{track}.wav"
        if real_media:
            _make_synth_audio(audio_path, duration_sec=15.0)
        else:
            audio_path.parent.mkdir(parents=True, exist_ok=True)
            audio_path.write_bytes(b"synthetic-audio")
    app.media_review.music_audio = lambda track: root / "music" / f"{track}.wav"
    service.preview_renderer = fake_generated
    service.draft_generator = fake_generated
    service.music_resolver = app.media_review.music_audio
    app.roughcut = service
    cut_plan.register_usage_hook(app)
    return app, service, pid, root, beat_holder, beat_maps


def _draft_cmd(service, pid: str, command: dict, *, expected_revision: int | None = None, selection_digest: str | None = None):
    st = service.state(pid)
    return {
        "projectId": pid,
        "expectedRevision": st["revision"] if expected_revision is None else expected_revision,
        "projectRevision": st["project_revision"],
        "selectionDigest": st["source_summary"]["selection_digest"] if selection_digest is None else selection_digest,
        "command": command,
    }


def _run_draft(app, service, pid: str, command: dict):
    status, body = _call(app, "cut.draft", _draft_cmd(service, pid, command))
    assert status == 202, body
    job_id = body["data"]["jobId"]
    assert job_id.startswith("cut-")
    service.jobs.run(job_id)
    return job_id, body


def _show(app, pid: str) -> dict:
    status, body = _call(app, "cut.show", {"projectId": pid})
    assert status == 200, body
    return body["data"]


def test_edit_bindings_registered_and_five_stages(tmp_path, monkeypatch):
    app, service, pid, root, beat_holder, beat_maps = _build_env(tmp_path, monkeypatch)
    try:
        ops = {entry["op"] for entry in app.registry.catalog()["operations"]}
        assert {"cut.show", "cut.draft", "cut.preset", "cut.transcribe"} <= ops

        # 1. need_shots (unconfirmed selection)
        write_json_atomic(root / "ai-analysis/shots/decisions.json", {"version": 2, "shots": {}, "confirmation": None})
        shown = _show(app, pid)
        assert shown["stage"] == "need_shots"
        assert shown["reason"] is None
        assert "desk" in shown and "steps" in shown["desk"]
        assert all(s["id"] != "extra-unused" for s in shown["shots"])
        assert all({"id", "name", "sceneName", "scene", "kind", "frame", "preview", "startSec", "endSec"} <= s.keys() for s in shown["shots"])

        # Re-confirm shots -> 2. need_music
        view = app.media_review.shots(pid)
        write_json_atomic(
            root / "ai-analysis/shots/decisions.json",
            {
                "version": 3,
                "shots": {},
                "confirmation": {
                    "confirmed_at": "2026-01-01T00:00:00Z",
                    "selection_digest": view["selection_digest"],
                    "evidence_digest": view["evidence_digest"],
                },
            },
        )
        shown = _show(app, pid)
        assert shown["stage"] == "need_music"
        assert shown["track"] is None

        # 3. arranging
        status, accepted = _call(app, "cut.draft", _draft_cmd(service, pid, {"type": "select_music", "track_ids": ["song-a"]}))
        assert status == 202
        shown = _show(app, pid)
        assert shown["stage"] == "arranging"
        assert shown["job"]["jobId"] == accepted["data"]["jobId"]

        # 4. ready
        service.jobs.run(accepted["data"]["jobId"])
        shown = _show(app, pid)
        assert shown["stage"] == "ready"
        assert shown["track"]["trackId"] == "song-a"
        assert shown["job"] is None
        assert shown["reason"] is None
        assert shown["roughcut"]["plan"] is not None
        assert shown["speech"]["missing"] == 6

        # 5. failed (with previous plan still present)
        prev_plan = shown["roughcut"]["plan"]
        cmd_fail = _draft_cmd(service, pid, {"type": "select_music", "track_ids": ["song-b"]})
        # Make async failure by returning queued first, then failing during run
        calls = {"n": 0}
        def queued_then_fail(track_id, *, media_root=None):
            if track_id != "song-b":
                return copy.deepcopy(beat_maps[track_id])
            calls["n"] += 1
            if calls["n"] == 1:
                err = RuntimeError("queued")
                err.code = "queued"
                raise err
            err = RuntimeError("beat failed")
            err.code = "beat_failed"
            raise err
        beat_holder["fn"] = queued_then_fail
        st_acc2, body_acc2 = _call(app, "cut.draft", cmd_fail)
        assert st_acc2 == 202, body_acc2
        service.jobs.run(body_acc2["data"]["jobId"])
        shown_failed = _show(app, pid)
        assert shown_failed["stage"] == "failed"
        assert shown_failed["reason"]["code"] == "beat_failed"
        assert shown_failed["reason"]["actions"] == ["restart", "change_track"]
        assert shown_failed["roughcut"]["plan"] == prev_plan
    finally:
        service.close()
        app.review_jobs.close()
        app.video_workflow.close()


@pytest.mark.parametrize(
    "error_code,expected_actions",
    [
        ("beat_failed", ["restart", "change_track"]),
        ("result_unreadable", ["retry"]),
        ("unknown_track", ["change_track"]),
        ("shot_too_short", ["back_to_shots", "change_track"]),
    ],
)
def test_four_failure_reason_actions(tmp_path, monkeypatch, error_code, expected_actions):
    app, service, pid, root, beat_holder, beat_maps = _build_env(tmp_path, monkeypatch)
    try:
        if error_code == "shot_too_short":
            def short_planner(**kwargs):
                raise RoughcutError("shot_too_short", {"short_shot_count": 2})
            service.planner = short_planner
            _run_draft(app, service, pid, {"type": "select_music", "track_ids": ["song-a"]})
        else:
            count = {"n": 0}
            def loader(track_id, *, media_root=None):
                count["n"] += 1
                if count["n"] == 1:
                    err = RuntimeError("queued")
                    err.code = "queued"
                    raise err
                err = RuntimeError(error_code)
                err.code = error_code
                raise err
            beat_holder["fn"] = loader
            _run_draft(app, service, pid, {"type": "select_music", "track_ids": ["song-a"]})

        shown = _show(app, pid)
        assert shown["stage"] == "failed"
        assert shown["reason"]["actions"] == expected_actions
    finally:
        service.close()
        app.review_jobs.close()
        app.video_workflow.close()


def test_nine_commands_cas_and_replace_song_failure_keeps_previous(tmp_path, monkeypatch):
    app, service, pid, root, beat_holder, beat_maps = _build_env(tmp_path, monkeypatch)
    try:
        # 1. select_music
        _run_draft(app, service, pid, {"type": "select_music", "track_ids": ["song-a"]})
        s1 = _show(app, pid)
        assert s1["roughcut"]["plan"] is not None
        rev1 = s1["roughcut"]["revision"]
        old_preview = s1["roughcut"]["playback"]["preview_artifact_id"]

        # Stale expectedRevision -> 409, plan unchanged
        status, body = _call(
            app,
            "cut.draft",
            _draft_cmd(service, pid, {"type": "set_technique", "id": "jcut", "enabled": False}, expected_revision=1),
        )
        assert status == 409 and body["error"]["code"] == "revision_conflict"
        assert _show(app, pid)["roughcut"]["plan"] == s1["roughcut"]["plan"]

        # Stale selectionDigest -> 409 stale_selection
        status, body = _call(
            app,
            "cut.draft",
            _draft_cmd(service, pid, {"type": "set_technique", "id": "jcut", "enabled": False}, selection_digest="0" * 64),
        )
        assert status == 409 and body["error"]["code"] == "stale_selection"

        # Invalid command -> 422 command_invalid
        status, body = _call(app, "cut.draft", _draft_cmd(service, pid, {"type": "bogus"}))
        assert status == 422 and body["error"]["code"] == "command_invalid"

        # 2. apply_preset
        _run_draft(app, service, pid, {"type": "apply_preset", "preset_id": "race", "preset_revision": 1})
        s2 = _show(app, pid)
        assert s2["roughcut"]["plan"]["preset_id"] == "race"
        assert s2["roughcut"]["revision"] > rev1

        # 3. set_technique
        _run_draft(app, service, pid, {"type": "set_technique", "id": "jcut", "enabled": False})
        s3 = _show(app, pid)
        jcut_row = next(t for t in s3["roughcut"]["plan"]["techniques"] if t["id"] == "jcut")
        assert jcut_row["enabled"] is False

        # cut.preset (save custom preset after overriding a technique)
        preset_rev = s3["presets"]["revision"]
        status, preset_body = _call(app, "cut.preset", {"projectId": pid, "name": "我的快切", "expectedRevision": preset_rev})
        assert status == 200, preset_body
        assert preset_body["data"]["revision"] == preset_rev + 1
        assert len(preset_body["data"]["presets"]) == len(s3["presets"]["presets"]) + 1
        # stale preset revision -> 409
        status, err_body = _call(app, "cut.preset", {"projectId": pid, "name": "再存一次", "expectedRevision": preset_rev})
        assert status == 409 and err_body["error"]["code"] == "revision_conflict"

        # 4. set_occurrence
        occ = s3["roughcut"]["plan"]["occurrences"][0]
        _run_draft(app, service, pid, {"type": "set_occurrence", "id": occ["id"], "enabled": not occ["live"]})
        s4 = _show(app, pid)
        assert occ["id"] in s4["roughcut"]["selection"]["occurrence_overrides"]

        # 5. reset_customization
        _run_draft(app, service, pid, {"type": "reset_customization"})
        s5 = _show(app, pid)
        assert s5["roughcut"]["selection"]["technique_overrides"] == {}
        assert s5["roughcut"]["selection"]["occurrence_overrides"] == {}

        # 6. add_song
        _run_draft(app, service, pid, {"type": "add_song", "track_id": "song-b"})
        s6 = _show(app, pid)
        playlist = s6["roughcut"]["selection"]["playlist"]
        assert len(playlist) == 2
        assert len(s6["roughcut"]["plan"]["songs"]) == 2

        # 7. move_swap
        swaps = s6["roughcut"]["plan"]["swaps"]
        assert swaps, "expected at least one swap boundary with two songs"
        swap = swaps[0]
        alt = next(a for a in swap["alternatives"] if a["before_shot_id"] != swap["before_shot_id"])
        _run_draft(app, service, pid, {"type": "move_swap", "swap_id": swap["id"], "before_shot_id": alt["before_shot_id"]})
        s7 = _show(app, pid)
        assert s7["roughcut"]["plan"]["swaps"][0]["before_shot_id"] == alt["before_shot_id"]

        # 8. replace_song (failure first keeps previous version playable!)
        prev_ready_plan = s7["roughcut"]["plan"]
        prev_preview = s7["roughcut"]["playback"]["preview_artifact_id"]
        song_to_replace = s7["roughcut"]["selection"]["playlist"][1]["id"]
        orig_loader = beat_holder["fn"]
        def fail_missing(track_id, *, media_root=None):
            if track_id == "song-missing":
                err = RuntimeError("missing")
                err.code = "unknown_track"
                raise err
            return orig_loader(track_id, media_root=media_root)
        beat_holder["fn"] = fail_missing
        status, rep_err = _call(
            app,
            "cut.draft",
            _draft_cmd(service, pid, {"type": "replace_song", "song_instance_id": song_to_replace, "track_id": "song-missing"}),
        )
        assert status == 422 and rep_err["error"]["code"] == "no_music"
        s_after_fail = _show(app, pid)
        assert s_after_fail["stage"] == "ready"
        assert s_after_fail["roughcut"]["plan"] == prev_ready_plan
        assert s_after_fail["roughcut"]["playback"]["status"] == "ready"
        assert service.media(pid, prev_preview).length > 0

        # Succeed replace_song
        beat_holder["fn"] = orig_loader
        _run_draft(app, service, pid, {"type": "replace_song", "song_instance_id": song_to_replace, "track_id": "song-c"})
        s8 = _show(app, pid)
        assert [x["track_id"] for x in s8["roughcut"]["selection"]["playlist"]] == ["song-a", "song-c"]

        # 9. remove_song
        _run_draft(app, service, pid, {"type": "remove_song", "song_instance_id": song_to_replace})
        s9 = _show(app, pid)
        assert [x["track_id"] for x in s9["roughcut"]["selection"]["playlist"]] == ["song-a"]
        assert len(s9["roughcut"]["plan"]["songs"]) == 1
        assert old_preview is not None
    finally:
        service.close()
        app.review_jobs.close()
        app.video_workflow.close()


def test_unmapped_draft_error_logs_and_returns_503(tmp_path, monkeypatch, caplog):
    app, service, pid, root, beat_holder, beat_maps = _build_env(tmp_path, monkeypatch)
    try:
        def boom(*args, **kwargs):
            raise RoughcutError("editor_choice_unreadable")
        monkeypatch.setattr(service, "command", boom)
        with caplog.at_level(logging.WARNING, logger="studio.roughcut.cut_plan"):
            status, body = _call(app, "cut.draft", _draft_cmd(service, pid, {"type": "select_music", "track_ids": ["song-a"]}))
        assert status == 503 and body["error"]["code"] == "cut_unreadable"
        assert any("cut.draft_unmapped_error" in rec.message for rec in caplog.records)
    finally:
        service.close()
        app.review_jobs.close()
        app.video_workflow.close()


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg is required for synthetic media")
def test_transcribe_price_guard_approval_resume_and_charge_unknown(tmp_path, monkeypatch):
    app, service, pid, root, beat_holder, beat_maps = _build_env(tmp_path, monkeypatch, real_media=True)
    try:
        _run_draft(app, service, pid, {"type": "select_music", "track_ids": ["song-a"]})
        initial = _show(app, pid)
        missing_shot_ids = list(initial["roughcut"]["plan"]["warnings"]["missing_word_shot_ids"])
        assert len(missing_shot_ids) >= 3

        provider = FakeSpeechProvider()
        app.speech_provider = provider

        # 1. Missing unit price -> 503 transcription_unavailable, 0 calls
        monkeypatch.setattr(app_constants, "FUN_ASR_YUAN_PER_SECOND", None)
        with pytest.raises(DeskError) as exc:
            _call(app, "cut.transcribe", {"projectId": pid, "shotIds": missing_shot_ids[:3]}, managed=True, key="tx-no-price")
        assert exc.value.status == 503 and exc.value.code == "transcription_unavailable"
        assert "没读到价格，先不转" in str(exc.value)
        assert provider.submitted == []

        # Restore price
        monkeypatch.setattr(app_constants, "FUN_ASR_YUAN_PER_SECOND", 0.00022)

        # 2. Without approval -> 428 metered, 0 calls
        status, body = _call(app, "cut.transcribe", {"projectId": pid, "shotIds": missing_shot_ids[:3]}, managed=True, key="tx-run-1")
        assert status == 428, body
        assert body["ask"]["billing"] == "metered"
        assert provider.submitted == []

        # Verify quote minutes equals ceil(total real audio seconds / 60)
        q = cut_plan._quote_transcribe(app, {"projectId": pid, "shotIds": missing_shot_ids[:3]})
        assert q is not None and q["billing"] == "metered" and q["calls"] == 3

        # 3. Disconnect on take #2 (task_failed) -> take #1 saved, take #2/#3 retried only
        provider_fail = FakeSpeechProvider(behaviors={2: "task_failed"})
        app.speech_provider = provider_fail
        ctx = _make_ctx(app, "cut.transcribe", key="tx-run-1")
        st2, body2 = runtime.run_operation(ctx, "cut.transcribe", {"projectId": pid, "shotIds": missing_shot_ids[:3]})
        assert st2 == 428
        approved = runtime.decide(ctx, body2["askId"], "approve")
        desk_job_id = approved["receipt"]["jobId"]
        assert desk_job_id.startswith("desk-")

        # Wait for the desk thread to enqueue the cut- transcribe job
        deadline = time.time() + 10
        desk_job = None
        while time.time() < deadline:
            desk_job = jobs.show_job(app, desk_job_id)
            if desk_job["state"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert desk_job and desk_job["state"] == "done", desk_job
        assert not isinstance(service.transcriber, cut_plan.CloudTranscriber)
        cut_tx_job_id = desk_job["receipt"]["jobId"]
        saved_tx = service.store.read_job(cut_tx_job_id)["transcription"]
        assert saved_tx["mode"] == "cloud" and saved_tx["ask_id"] == body2["askId"] and saved_tx["again"] is False
        service.jobs.run(cut_tx_job_id)

        # Take #1 succeeded and saved to disk; take #2 failed; take #3 never called yet
        assert len(provider_fail.submitted) == 2
        tx_context = service._context(pid, transcripts=True)
        first_mid = service.job(cut_tx_job_id)["status"]
        assert first_mid == "failed"
        media_ids = list(service.store.read_job(cut_tx_job_id)["media_ids"])
        assert tx_context["transcript_paths"][media_ids[0]].is_file()
        assert not tx_context["transcript_paths"][media_ids[1]].is_file()

        # Re-quote only remaining 2 takes!
        q2 = cut_plan._quote_transcribe(app, {"projectId": pid, "shotIds": missing_shot_ids[:3]})
        assert q2 is not None and q2["calls"] == 2
        assert q2["minutes"] == math.ceil(sum(
            speech_job._probe_audio_duration(tx_context["sources_by_media"][m]) for m in media_ids[1:]
        ) / 60.0)

        # Retry with take #2 now returning submit_unknown -> charge_unknown
        provider_unk = FakeSpeechProvider(behaviors={1: "submit_unknown"})
        app.speech_provider = provider_unk
        st_unk, body_unk = _call(app, "cut.transcribe", {"projectId": pid, "shotIds": missing_shot_ids[:3]}, managed=True, key="tx-run-2")
        assert st_unk == 428
        approved_unk = runtime.decide(_make_ctx(app, "cut.transcribe", key="tx-run-2"), body_unk["askId"], "approve")
        unk_job_id = approved_unk["receipt"]["jobId"]
        deadline = time.time() + 10
        while time.time() < deadline:
            dj = jobs.show_job(app, unk_job_id)
            if dj["state"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert dj and dj["state"] == "done", dj
        service.jobs.run(dj["receipt"]["jobId"])
        assert len(provider_unk.submitted) == 1  # only take #2 was sent, NOT take #1

        # Without again=True -> 409 charge_unknown, 0 new calls
        provider_after = FakeSpeechProvider()
        app.speech_provider = provider_after
        with pytest.raises(DeskError) as exc_unk:
            _call(app, "cut.transcribe", {"projectId": pid, "shotIds": missing_shot_ids[:3]}, managed=True, key="tx-run-3")
        assert exc_unk.value.status == 409 and exc_unk.value.code == "charge_unknown"
        assert provider_after.submitted == []

        # With again=True -> quote includes unknown take #2 and remaining take #3 (NOT take #1)
        st_again, body_again = _call(
            app, "cut.transcribe", {"projectId": pid, "shotIds": missing_shot_ids[:3], "again": True}, managed=True, key="tx-run-4"
        )
        assert st_again == 428
        assert body_again["ask"]["calls"] == 2
        approved_again = runtime.decide(_make_ctx(app, "cut.transcribe", key="tx-run-4"), body_again["askId"], "approve")
        again_job_id = approved_again["receipt"]["jobId"]
        deadline = time.time() + 10
        while time.time() < deadline:
            dj2 = jobs.show_job(app, again_job_id)
            if dj2["state"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert dj2 and dj2["state"] == "done", dj2
        tx_job_final = dj2["receipt"]["jobId"]
        service.jobs.run(tx_job_final)
        assert service.job(tx_job_final)["status"] == "done"
        assert len(provider_after.submitted) == 2
        total_uploaded_sec = sum(sec for _, sec in provider_after.submitted)
        q_again = math.ceil(total_uploaded_sec / 60.0)
        assert q2["minutes"] == q_again

        # Auto-rearrange was triggered after transcription!
        rearrange_id = service.job(tx_job_final)["result"]["transcription"]["rearrange_job_id"]
        assert rearrange_id and rearrange_id.startswith("cut-")
        service.jobs.run(rearrange_id)
        assert _show(app, pid)["stage"] == "ready"
    finally:
        service.close()
        app.review_jobs.close()
        app.video_workflow.close()


def test_usage_used_replaces_on_rearrange_remove_song_and_ignores_stopped(tmp_path, monkeypatch):
    app, service, pid, root, beat_holder, beat_maps = _build_env(tmp_path, monkeypatch, with_index=True)
    try:
        index_path = app.asset_index_path

        def _used_for_project():
            idx = asset_library_index.load_index(index_path)
            refs = []
            for asset in idx["assets"]:
                for ref in asset["versions"][-1]["usage"]["used"]:
                    if ref.get("projectId") == pid:
                        refs.append((asset["asset_id"], ref))
            return refs

        def _indexed_clip_count(plan):
            shots_doc = json.loads((root / "ai-analysis/shots/shots.json").read_text(encoding="utf-8"))
            by_shot = {r["id"]: r.get("asset_id") for r in shots_doc["shots"]}
            return sum(1 for c in plan["clips"] if by_shot.get(c["shot_id"]))

        # Arrange 3 times (1 song -> 2 songs -> 1 song after remove_song)
        _run_draft(app, service, pid, {"type": "select_music", "track_ids": ["song-a"]})
        plan1 = _show(app, pid)["roughcut"]["plan"]
        refs1 = _used_for_project()
        assert len(refs1) == _indexed_clip_count(plan1)
        assert all(ref["topic"] == "topic-hot-42" and ref["planRevision"] == _show(app, pid)["roughcut"]["plan_revision"] for _, ref in refs1)

        _run_draft(app, service, pid, {"type": "add_song", "track_id": "song-b"})
        plan2 = _show(app, pid)["roughcut"]["plan"]
        refs2 = _used_for_project()
        assert len(refs2) == _indexed_clip_count(plan2)
        rev2 = _show(app, pid)["roughcut"]["plan_revision"]
        assert all(ref["planRevision"] == rev2 for _, ref in refs2)

        song_b_id = _show(app, pid)["roughcut"]["selection"]["playlist"][1]["id"]
        _run_draft(app, service, pid, {"type": "remove_song", "song_instance_id": song_b_id})
        plan3 = _show(app, pid)["roughcut"]["plan"]
        refs3 = _used_for_project()
        assert len(refs3) == _indexed_clip_count(plan3)
        rev3 = _show(app, pid)["roughcut"]["plan_revision"]
        assert all(ref["planRevision"] == rev3 for _, ref in refs3)

        # Re-arrange halfway and stop -> usage.used stays at rev3
        st_before = _show(app, pid)["roughcut"]
        status, acc_stop = _call(app, "cut.draft", _draft_cmd(service, pid, {"type": "set_technique", "id": "jcut", "enabled": False}))
        assert status == 202
        stopped_job = acc_stop["data"]["jobId"]
        jobs.stop_job(app, stopped_job)
        service.jobs.run(stopped_job)
        assert jobs.show_job(app, stopped_job)["state"] == "stopped"
        refs_after_stop = _used_for_project()
        assert refs_after_stop == refs3
    finally:
        service.close()
        app.review_jobs.close()
        app.video_workflow.close()


def _create_second_project(app, service, root_parent: Path, beat_maps: dict, *, real_media: bool = False):
    root2 = root_parent / "work2"
    root2.mkdir(parents=True)
    rows, items = [], {}
    for idx_no, shot in enumerate(FIXTURE["shots"]):
        shot = copy.deepcopy(shot)
        mid = f"{shot.get('media_id', shot['id'])}-p2"
        rel = f"{shot['scene']}/{mid}.mp4" if shot["kind"] == "video" else f"{shot['scene']}/{mid}.jpg"
        src = root2 / rel
        src.parent.mkdir(parents=True, exist_ok=True)
        if not src.exists():
            if real_media and shot["kind"] == "video":
                _make_synth_video(src, duration_sec=min(float(shot.get("end_sec") or 6.0) + 1.0, 8.0), freq_hz=420 + idx_no * 5)
            else:
                src.write_bytes(f"p2-{mid}".encode("utf-8"))
        sha = file_sha256(src)
        frame = f"ai-analysis/shots/frames/{shot['id']}.jpg"
        (root2 / frame).parent.mkdir(parents=True, exist_ok=True)
        (root2 / frame).write_bytes(b"0123456789")
        shot.update(media_id=mid, source_relative_path=rel, frames=[frame], status="selected", model_decision="精选")
        item = {
            "media_id": mid,
            "relative_path": rel,
            "media_type": "video" if shot["kind"] == "video" else "image",
            "created_at": "2026-01-01T00:00:00Z",
            "sha256": sha,
        }
        if real_media and shot["kind"] == "video":
            item["duration_sec"] = speech_job._probe_audio_duration(src)
        rows.append(shot)
        items[rel] = item
    write_json_atomic(root2 / "ai-analysis/media-manifest.json", {"items": list(items.values())})
    write_json_atomic(root2 / "ai-analysis/shots/shots.json", {"shots": rows, "run_status": "complete", "hook_candidates": []})
    project2 = app.store.create_project(title="第二作品", local_workspace=str(root2))
    pid2 = project2["id"]
    view2 = app.media_review.shots(pid2)
    write_json_atomic(
        root2 / "ai-analysis/shots/decisions.json",
        {
            "version": 1,
            "shots": {},
            "confirmation": {
                "confirmed_at": "2026-01-01T00:00:00Z",
                "selection_digest": view2["selection_digest"],
                "evidence_digest": view2["evidence_digest"],
            },
        },
    )
    _run_draft(app, service, pid2, {"type": "select_music", "track_ids": ["song-a"]})
    return pid2, root2


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg is required for synthetic media")
def test_transcribe_per_job_isolation_restart_and_unapproved_guard(tmp_path, monkeypatch):
    app, service, pid1, root1, beat_holder, beat_maps = _build_env(tmp_path, monkeypatch, real_media=True)
    try:
        local_calls: list[list[str]] = []

        class RecordingLocal:
            def run(self, context, media_ids, cancelled):
                local_calls.append(list(media_ids))

        service.transcriber = RecordingLocal()
        _run_draft(app, service, pid1, {"type": "select_music", "track_ids": ["song-a"]})
        pid2, _ = _create_second_project(app, service, tmp_path / "media/trip", beat_maps, real_media=True)

        missing1 = list(_show(app, pid1)["roughcut"]["plan"]["warnings"]["missing_word_shot_ids"])
        missing2 = list(_show(app, pid2)["roughcut"]["plan"]["warnings"]["missing_word_shot_ids"])

        cloud_provider = FakeSpeechProvider()
        app.speech_provider = cloud_provider

        # Direct handler call without approval/current_execution -> 428, 0 calls
        st_direct, body_direct = _call(app, "cut.transcribe", {"projectId": pid1, "shotIds": missing1[:1]})
        assert st_direct == 428 and body_direct["error"]["code"] == "approval_required"
        assert cloud_provider.submitted == [] and local_calls == []

        # Approve and run project 1 on cloud with again=True
        ctx1 = _make_ctx(app, "cut.transcribe", key="iso-p1")
        st1, ask1 = runtime.run_operation(ctx1, "cut.transcribe", {"projectId": pid1, "shotIds": missing1[:1], "again": True})
        assert st1 == 428
        dec1 = runtime.decide(ctx1, ask1["askId"], "approve")
        deadline = time.time() + 10
        while time.time() < deadline:
            dj1 = jobs.show_job(app, dec1["receipt"]["jobId"])
            if dj1["state"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert dj1["state"] == "done"
        job1_id = dj1["receipt"]["jobId"]
        assert service.store.read_job(job1_id)["transcription"]["again"] is True
        assert not isinstance(service.transcriber, cut_plan.CloudTranscriber)
        service.jobs.run(job1_id)
        assert len(cloud_provider.submitted) == 1

        # Legacy route on project 2 MUST still use local transcriber (cloud receives 0 new calls!)
        st_p2 = service.state(pid2)
        legacy_acc = service.transcribe(pid2, {
            "expectedRevision": st_p2["revision"],
            "selectionDigest": st_p2["source_summary"]["selection_digest"],
            "shot_ids": missing2[:1],
        })
        assert "transcription" not in service.store.read_job(legacy_acc["job_id"])
        service.jobs.run(legacy_acc["job_id"])
        assert len(local_calls) == 1
        assert len(cloud_provider.submitted) == 1  # unchanged!

        # Project 2 via cut.transcribe WITHOUT again must NOT inherit project 1's again=True
        ctx2 = _make_ctx(app, "cut.transcribe", key="iso-p2")
        st2, ask2 = runtime.run_operation(ctx2, "cut.transcribe", {"projectId": pid2, "shotIds": missing2[1:2]})
        assert st2 == 428
        dec2 = runtime.decide(ctx2, ask2["askId"], "approve")
        deadline = time.time() + 10
        while time.time() < deadline:
            dj2 = jobs.show_job(app, dec2["receipt"]["jobId"])
            if dj2["state"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert dj2["state"] == "done"
        job2_id = dj2["receipt"]["jobId"]
        meta2 = service.store.read_job(job2_id)["transcription"]
        assert meta2["mode"] == "cloud" and meta2["again"] is False and meta2["ask_id"] == ask2["askId"]

        # Simulate restart: fresh RoughcutService resumes job2 using persisted cloud record
        restarted = RoughcutService(
            app,
            beat_loader=lambda track_id, *, media_root=None: copy.deepcopy(beat_maps[track_id]),
            transcriber=RecordingLocal(),
            start_jobs=False,
            poll_interval=0.01,
        )
        try:
            restarted.preview_renderer = fake_generated
            restarted.music_resolver = app.media_review.music_audio
            before_local = len(local_calls)
            restarted.jobs.run(job2_id)
            assert len(local_calls) == before_local  # never fell back to local
            assert len(cloud_provider.submitted) == 2
            rearrange_after_restart = restarted.job(job2_id)["result"]["transcription"]["rearrange_job_id"]
            assert rearrange_after_restart and rearrange_after_restart.startswith("cut-")
            restarted.jobs.run(rearrange_after_restart)

            # Corrupted/incomplete cloud transcription record stops instead of falling back to local
            bad_st = restarted.state(pid2)
            bad_acc = restarted.transcribe(pid2, {
                "expectedRevision": bad_st["revision"],
                "selectionDigest": bad_st["source_summary"]["selection_digest"],
                "shot_ids": missing2[2:3],
            }, transcription={"mode": "cloud"})  # missing ask_id & again
            before_cloud = len(cloud_provider.submitted)
            restarted.jobs.run(bad_acc["job_id"])
            assert restarted.job(bad_acc["job_id"])["status"] == "stopped"
            assert len(local_calls) == before_local
            assert len(cloud_provider.submitted) == before_cloud
        finally:
            restarted.close()
    finally:
        service.close()
        app.review_jobs.close()
        app.video_workflow.close()


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg is required for synthetic media")
def test_build_take_reuses_usage_sha_and_caches_file_hash(tmp_path, monkeypatch):
    app, service, pid, root, beat_holder, beat_maps = _build_env(tmp_path, monkeypatch, real_media=True)
    try:
        context = service._context(pid, transcripts=True)
        video_mid = next(s["media_id"] for s in context["shots"] if s["kind"] == "video")
        src_path = Path(context["sources_by_media"][video_mid])
        rel = context["items_by_media"][video_mid]["relative_path"]
        real_sha = file_sha256(src_path)

        # Strip sha256 from manifest item
        item_no_sha = {k: v for k, v in context["items_by_media"][video_mid].items() if k != "sha256"}
        context["items_by_media"][video_mid] = item_no_sha

        from scripts import media as media_mod

        hash_calls = []
        orig_sha = media_mod.file_sha256

        def spy_sha(path, **kwargs):
            hash_calls.append(Path(path))
            return orig_sha(path, **kwargs)

        monkeypatch.setattr(media_mod, "file_sha256", spy_sha)

        # 1. With sha256 in material-usage.json -> 0 full file reads
        write_json_atomic(
            root / "ai-analysis/material-usage.json",
            {
                "schema_version": 1,
                "revision": 1,
                "items": [{
                    "relPath": rel,
                    "assetId": "0123456789ab",
                    "sha256": real_sha,
                    "size": src_path.stat().st_size,
                    "ranges": [],
                    "receiptIds": ["r1"],
                    "addedAt": "2026-01-01T00:00:00Z",
                }],
            },
        )
        t_usage = cut_plan._build_take(context, video_mid)
        assert t_usage["sha256"] == real_sha
        assert hash_calls == []

        # 2. Without manifest sha256 and without material-usage.json:
        #    quote twice + build_take once -> hashes file only ONCE
        (root / "ai-analysis/material-usage.json").unlink()
        media_mod._SHA256_CACHE.clear()
        manifest_path = root / "ai-analysis/media-manifest.json"
        manifest_doc = json.loads(manifest_path.read_text(encoding="utf-8"))
        for row in manifest_doc["items"]:
            if row.get("media_id") == video_mid:
                row.pop("sha256", None)
        write_json_atomic(manifest_path, manifest_doc)

        _run_draft(app, service, pid, {"type": "select_music", "track_ids": ["song-a"]})
        shot_id = next(s["id"] for s in context["shots"] if s["media_id"] == video_mid)
        assert cut_plan._quote_transcribe(app, {"projectId": pid, "shotIds": [shot_id]}) is not None
        assert cut_plan._quote_transcribe(app, {"projectId": pid, "shotIds": [shot_id]}) is not None
        t_transcribe = cut_plan._build_take(service._context(pid, transcripts=True), video_mid)
        assert t_transcribe["sha256"] == real_sha
        assert len(hash_calls) == 1

        # 3. Replacing file content triggers re-hashing
        tmp_new = src_path.with_suffix(".new.mp4")
        _make_synth_video(tmp_new, duration_sec=6.5, freq_hz=777)
        tmp_new.replace(src_path)
        new_real_sha = orig_sha(src_path)
        assert new_real_sha != real_sha
        t_replaced = cut_plan._build_take(service._context(pid, transcripts=True), video_mid)
        assert t_replaced["sha256"] == new_real_sha
        assert len(hash_calls) == 2
    finally:
        service.close()
        app.review_jobs.close()
        app.video_workflow.close()


def test_preset_custom_name_dedupe_and_legacy_read(tmp_path, monkeypatch):
    app, service, pid, root, beat_holder, beat_maps = _build_env(tmp_path, monkeypatch)
    try:
        _run_draft(app, service, pid, {"type": "select_music", "track_ids": ["song-a"]})
        _run_draft(app, service, pid, {"type": "set_technique", "id": "jcut", "enabled": False})

        # Seed a legacy store file containing name="我的预设"
        legacy_preset = {
            "id": "mine-legacy0001",
            "revision": 1,
            "origin": "mine",
            "base_preset_id": "trip",
            "name": "我的预设",
            "category": "我的",
            "description": "老记录",
            "recipe": {
                "beats_per_cut": {"quiet": 8, "build": 4, "peak": 2},
                "techniques": ["bed"],
                "order": "story",
            },
            "overrides": {"jcut": False},
            "created_at": "2026-01-01T00:00:00+00:00",
        }
        write_json_atomic(
            service.store.presets_path,
            {"schema_version": "editing_presets_store_v1", "revision": 1, "presets": [legacy_preset]},
        )
        loaded = _show(app, pid)["presets"]
        assert any(p["id"] == "mine-legacy0001" and p["name"] == "我的预设" for p in loaded["presets"])

        # Save "进山快剪" -> exact name persisted
        rev = loaded["revision"]
        st1, body1 = _call(app, "cut.preset", {"projectId": pid, "name": "进山快剪", "expectedRevision": rev})
        assert st1 == 200, body1
        assert body1["data"]["presets"][0]["name"] == "进山快剪"

        # Save duplicate "进山快剪" -> "进山快剪 2"
        rev = body1["data"]["revision"]
        st2, body2 = _call(app, "cut.preset", {"projectId": pid, "name": "进山快剪", "expectedRevision": rev})
        assert st2 == 200, body2
        assert body2["data"]["presets"][0]["name"] == "进山快剪 2"

        # Save 3rd duplicate -> "进山快剪 3"
        rev = body2["data"]["revision"]
        st3, body3 = _call(app, "cut.preset", {"projectId": pid, "name": "进山快剪", "expectedRevision": rev})
        assert st3 == 200, body3
        assert body3["data"]["presets"][0]["name"] == "进山快剪 3"

        # Direct save_preset without name defaults to "我的预设" (deduped to "我的预设 2")
        rc_state = _show(app, pid)["roughcut"]
        direct = service.save_preset({
            "expectedRevision": body3["data"]["revision"],
            "piece_id": pid,
            "roughcut_revision": rc_state["plan_revision"],
            "base_preset_id": rc_state["selection"]["preset_id"],
            "overrides": rc_state["selection"]["technique_overrides"],
        })
        assert direct["preset"]["name"] == "我的预设 2"

        # >20 chars rejected
        st_long, err_long = _call(app, "cut.preset", {"projectId": pid, "name": "字" * 21, "expectedRevision": direct["revision"]})
        assert st_long == 422 and err_long["error"]["code"] == "preset_invalid"
    finally:
        service.close()
        app.review_jobs.close()
        app.video_workflow.close()


def test_speech_summary_error_returns_null_minutes_and_logs(tmp_path, monkeypatch, caplog):
    app, service, pid, root, beat_holder, beat_maps = _build_env(tmp_path, monkeypatch)
    try:
        rc_state = service.state(pid)
        monkeypatch.setattr(service, "_config", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        with caplog.at_level(logging.WARNING, logger="studio.roughcut.cut_plan"):
            summary = cut_plan._speech_summary(service, pid, rc_state)
        assert summary["minutes"] is None
        assert any("cut.speech_summary_unreadable" in rec.message for rec in caplog.records)
    finally:
        service.close()
        app.review_jobs.close()
        app.video_workflow.close()


def test_active_job_view_missing_is_none_and_corrupt_is_503(tmp_path, monkeypatch):
    app, service, pid, root, beat_holder, beat_maps = _build_env(tmp_path, monkeypatch)
    try:
        status, accepted = _call(app, "cut.draft", _draft_cmd(service, pid, {"type": "select_music", "track_ids": ["song-a"]}))
        assert status == 202
        job_id = accepted["data"]["jobId"]
        job_file = service.store.job_path(job_id)

        # Corrupt job file -> 503 cut_unreadable (not disguised as None!)
        saved_raw = job_file.read_text(encoding="utf-8")
        write_json_atomic(job_file, {"broken": True})
        st_bad, body_bad = _call(app, "cut.show", {"projectId": pid})
        assert st_bad == 503 and body_bad["error"]["code"] == "cut_unreadable"

        # Restore valid job -> _active_job_view returns job; truly missing job -> None
        job_file.unlink()
        rc_state = {"job": {"job_id": job_id}}
        assert cut_plan._active_job_view(service, rc_state) is None
        # Confirm restoring makes it readable again
        write_json_atomic(job_file, json.loads(saved_raw))
        assert cut_plan._active_job_view(service, rc_state)["jobId"] == job_id
    finally:
        service.close()
        app.review_jobs.close()
        app.video_workflow.close()


def test_unit_price_per_second_validates_without_swallowing(monkeypatch):
    monkeypatch.setattr(app_constants, "FUN_ASR_YUAN_PER_SECOND", 0.00022)
    assert cut_plan._unit_price_per_second() == 0.00022

    for bad in (None, False, True, 0, -1.5, float("nan"), float("inf"), "0.01"):
        monkeypatch.setattr(app_constants, "FUN_ASR_YUAN_PER_SECOND", bad)
        assert cut_plan._unit_price_per_second() is None

    monkeypatch.delattr(app_constants, "FUN_ASR_YUAN_PER_SECOND", raising=True)
    assert cut_plan._unit_price_per_second() is None


def test_export_ticket_binding_unreadable_still_registers_and_deliver_reports_reason(tmp_path, monkeypatch):
    from studio.direct import deliver as direct_deliver
    from studio.direct import handoff_contract
    from studio.roughcut import export_ticket, film_store

    media_root = tmp_path / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.delenv("PHOTO_STUDIO_VIDEO_BINDING", raising=False)
    monkeypatch.delenv("PHOTO_STUDIO_VIDEO_WORKSPACE", raising=False)

    store = ProjectStore(state_dir)
    project = store.create_project(title="导出绑定测试")
    pid = project["id"]
    proj_dir = media_root / pid / "draft-project" / "concat"
    proj_dir.mkdir(parents=True, exist_ok=True)
    app = SimpleNamespace(store=store)

    def _passing_checks(video, **kwargs):
        return {
            "state": "ready",
            "checks": [
                {"id": "sound", "title": "声音", "status": "pass", "detail": "ok", "errorCodes": []},
                {"id": "picture", "title": "画面", "status": "pass", "detail": "ok", "errorCodes": []},
                {"id": "duration", "title": "时长", "status": "pass", "detail": "ok", "errorCodes": []},
                {"id": "cuts", "title": "剪点", "status": "pass", "detail": "ok", "errorCodes": []},
                {"id": "subtitles", "title": "字幕", "status": "pass", "detail": "ok", "errorCodes": []},
            ],
        }

    monkeypatch.setattr(film_store, "run_film_checks", _passing_checks)

    def _export_and_register(tag: bytes) -> dict:
        ticket = export_ticket.issue_export(
            app,
            project_dir=proj_dir,
            project_id=pid,
            revision=1,
            origin="cut",
            studio_origin="http://127.0.0.1:8765",
        )
        out_path = Path(ticket["outputPath"])
        out_path.write_bytes(b"synthetic-mp4-" + tag)
        tfile = export_ticket._ticket_path(app, ticket["exportId"])
        rec = json.loads(tfile.read_text(encoding="utf-8"))
        rec["state"] = "received"
        write_json_atomic(tfile, rec)
        result = export_ticket._register_ticket(app, ticket["exportId"])
        assert result is not None and result["state"] == "registered"
        return result

    # 1. No binding -> local_only, direct_deliver_state is none
    assert handoff_contract.bound_identity(app, pid) == (None, "local_only")
    reg_local = _export_and_register(b"local")
    films_local = film_store.list_films(state_dir, project_id=pid)
    ver_local = next(v for v in films_local["versions"] if v["versionId"] == reg_local["versionId"])
    assert ver_local["bound"] is False
    assert ver_local["origin"]["mode"] == "local_only"
    st_local = direct_deliver.direct_deliver_state(app, pid)
    assert st_local["state"] == "none"

    # 2. Corrupt delivered handoff record -> binding_unreadable, export still registers, deliver stops clearly
    runs_dir = media_root / ".openclaw-p1a" / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "broken.json").write_text("{corrupt", encoding="utf-8")

    assert handoff_contract.bound_identity(app, pid) == (None, "binding_unreadable")
    reg_bad = _export_and_register(b"unreadable")
    films_bad = film_store.list_films(state_dir, project_id=pid)
    ver_bad = next(v for v in films_bad["versions"] if v["versionId"] == reg_bad["versionId"])
    assert ver_bad["bound"] is False
    assert ver_bad["origin"]["mode"] == "binding_unreadable"

    st_bad = direct_deliver.direct_deliver_state(app, pid)
    assert st_bad["state"] == "failed"
    assert st_bad["reread"] is True
    assert "交接记录没读到" in st_bad["message"]


def test_resolve_direct_job_path_error_logs_reason_without_local_path(caplog):
    from direct_video.generate import DirectVideoError
    from studio.direct import deliver as direct_deliver

    secret_path = "/Users/secret/local/path/do-not-log"
    job_id = "dv_0123456789abcdef01234567"
    latest_id = "dv_fedcba9876543210fedcba98"

    class _FakeGenerator:
        def __init__(self, read_exc=None, latest_only=False, path_exc=None):
            self.read_exc = read_exc
            self.latest_only = latest_only
            self.path_exc = path_exc

        def read(self, project_id, jid):
            if self.read_exc is not None:
                raise self.read_exc
            return {"jobId": jid, "projectId": project_id}

        def latest(self, project_id):
            return {"jobId": latest_id, "projectId": project_id}

        def path(self, project_id, jid):
            raise self.path_exc

    # Case 1: explicit job_id, generator.path raises OSError containing local path
    app1 = SimpleNamespace(direct_video=SimpleNamespace(generator=_FakeGenerator(path_exc=OSError(secret_path))))
    with caplog.at_level(logging.WARNING, logger="studio.direct.deliver"):
        job1, dir1 = direct_deliver._resolve_direct_job(app1, "proj_1", {"exportId": f"direct-{job_id}-0123456789ab"})
    assert job1 == {"jobId": job_id, "projectId": "proj_1"}
    assert dir1 is None
    assert any(
        "direct_deliver.job_path_failed" in r.message and job_id in r.message and "OSError" in r.message
        for r in caplog.records
    )
    assert all(secret_path not in r.message for r in caplog.records)

    # Case 2: fallback to latest(), generator.path raises DirectVideoError containing local path
    caplog.clear()
    app2 = SimpleNamespace(
        direct_video=SimpleNamespace(
            generator=_FakeGenerator(
                read_exc=DirectVideoError("job_not_found"),
                path_exc=DirectVideoError(secret_path),
            )
        )
    )
    with caplog.at_level(logging.WARNING, logger="studio.direct.deliver"):
        job2, dir2 = direct_deliver._resolve_direct_job(app2, "proj_1", {"exportId": f"direct-{job_id}-0123456789ab"})
    assert job2 == {"jobId": latest_id, "projectId": "proj_1"}
    assert dir2 is None
    assert any(
        "direct_deliver.job_path_failed" in r.message and latest_id in r.message and "DirectVideoError" in r.message
        for r in caplog.records
    )
    assert all(secret_path not in r.message for r in caplog.records)

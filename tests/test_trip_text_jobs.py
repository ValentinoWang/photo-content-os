"""Tests for background trip-text delivery watcher, legacy/new boundary, recovery, and backfill (C8)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from http.server import ThreadingHTTPServer
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from scripts.intake import (  # noqa: E402
    asset_library_index as ali,
    segment_actions,
    trip_text,
    trip_text_board,
    trip_text_jobs,
    trip_text_send,
)
from studio.desk.sessions import agent_token, issue_session  # noqa: E402
from studio.project_store import ProjectStore  # noqa: E402
from studio.script_sheet import desk_port as dp  # noqa: E402
from studio.server import StudioApplication, serve  # noqa: E402
from tests.test_desk_runtime import _raw_http  # noqa: E402
from tests.test_trip_text_delivery import (  # noqa: E402
    DEFAULT_POLICY,
    FAKE_DELIVERY_CLI_SOURCE,
    _read_cli,
    _send_calls,
    _update_cli,
)


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _make_video(
    rel_path: str,
    *,
    asset_id: str | None = None,
    title: str = "素材片段",
    sha: str | None = None,
    segments: list[dict[str, Any]] | None = None,
    speech: list[dict[str, Any]] | None = None,
    speech_state: str | None = None,
    has_voice: bool | None = None,
    public_status: str = "可以",
    captured_at: str = "2026-12-20T09:00:00Z",
) -> dict[str, Any]:
    file_sha = sha or _sha(rel_path)
    aid = asset_id or ali.stable_asset_id("proj-jobs-test", rel_path)
    entry: dict[str, Any] = {
        "asset_id": aid,
        "title": title,
        "category": "video",
        "card_path": f"cards/{aid}.asset.md",
        "source_project": "proj-jobs-test",
        "source_relative_path": rel_path,
        "source_sha256": file_sha,
        "source_size": 2048,
        "public_status": public_status,
        "tags": [],
        "uses": [],
        "cuts": [],
        "icloud_copy": None,
        "notes": "",
        "capturedAt": captured_at,
        "place": "",
        "orientation": "横屏",
        "durationMs": 6000,
        "segments": list(segments or []),
        "speech": list(speech or []),
        "locations": [{"path": rel_path, "locationId": "local", "kind": "original"}],
        "usage": {"favorites": [], "added": [], "used": []},
    }
    if speech_state is not None:
        entry["speechState"] = {"sha256": file_sha, "state": speech_state, "at": "2026-12-27T00:00:00+00:00"}
    if has_voice is not None:
        entry["hasVoice"] = has_voice
    return entry


def _ready_video(archive: str, name: str, label: str, *, asset_id: str | None = None) -> dict[str, Any]:
    return _make_video(
        f"{archive}/{name}",
        asset_id=asset_id,
        title=f"片段_{label}",
        sha=_sha(label),
        segments=[{"startMs": 0, "endMs": 4000, "visual": f"画面描述_{label}", "shot": "中景", "bestMs": 2000, "by": "ai"}],
        speech=[{"startMs": 0, "endMs": 4000, "text": f"口播文字_{label}", "by": "ai"}],
        speech_state="done",
    )


def _add_assets(idx_path: Path, assets: list[dict[str, Any]]) -> dict[str, Any]:
    index = ali.load_index(idx_path)
    for asset in assets:
        index, _ = ali.upsert_asset(index, asset)
        ali.save_index(idx_path, index)
    return index


def _defaults_calls(cli_state: Path) -> list[dict[str, Any]]:
    return [c for c in _read_cli(cli_state)["calls"] if c["argv"][:2] == ["footage", "defaults"]]


def _make_env(
    tmp_path: Path,
    assets: list[dict[str, Any]],
    *,
    defaults_override: dict[str, Any] | None = None,
    cli_overrides: dict[str, Any] | None = None,
    start_watcher: bool = False,
    poll_interval: float | None = None,
) -> dict[str, Any]:
    dp.clear_footage_caches()
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    idx_path = state_dir / "asset-library" / ali.INDEX_NAME
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    index = ali.empty_index()
    for asset in assets:
        index, _ = ali.upsert_asset(index, asset)
    ali.save_index(idx_path, index)

    cli_dir = tmp_path / "fake_cli"
    cli_dir.mkdir(parents=True, exist_ok=True)
    cli_script = cli_dir / "fake_delivery_cli.py"
    cli_script.write_text(FAKE_DELIVERY_CLI_SOURCE, encoding="utf-8")
    cli_script.chmod(0o755)
    cli_state = cli_dir / "state.json"
    policy = {**DEFAULT_POLICY, "withThumb": False, **(defaults_override or {})}
    state_obj: dict[str, Any] = {
        "capabilities": ["footage_text_v1", "footage_defaults_v1"],
        "service": "https://desk.example",
        "whoamiData": {"user_id": "creator-c8", "tenant_id": "space-c8", "service": "https://desk.example"},
        "defaultsData": policy,
        "versionMode": "ok",
        "whoamiMode": "ok",
        "defaultsMode": "ok",
        "listMode": "ok",
        "sendMode": "ok",
        "showMode": "ok",
        "withdrawMode": "ok",
        "sendDelay": 0.0,
        "sleepSeconds": 5.0,
        "receivedAt": "2026-12-27T00:10:00+08:00",
        "trips": {},
        "calls": [],
    }
    if cli_overrides:
        state_obj.update(cli_overrides)
    cli_state.write_text(json.dumps(state_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    cmd = [sys.executable, str(cli_script), "--state", str(cli_state)]

    app = StudioApplication(ProjectStore(state_dir))
    trip_text_jobs.stop_watcher(app)
    app.asset_index_path = idx_path
    app.planning_command = cmd
    if poll_interval is not None:
        app.trip_text_jobs_poll_interval = poll_interval
    if start_watcher:
        trip_text_jobs.footage_boot(app)

    return {
        "app": app,
        "state_dir": state_dir,
        "index_path": idx_path,
        "cli_state": cli_state,
        "cli_cmd": cmd,
    }


def _cleanup_env(env: dict[str, Any]) -> None:
    trip_text_jobs.stop_watcher(env["app"])
    dp.clear_footage_caches()


def _wait_until(predicate, *, timeout: float = 5.0, step: float = 0.03) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


def test_background_watcher_sends_new_trip_without_opening_page(tmp_path: Path):
    """Background watcher sends a newly added ready trip automatically without opening any page."""
    old_archive = "archive/2026-12-10_batch_a"
    new_archive = "archive/2026-12-21_batch_b"
    old_tid = trip_text._trip_id_for(old_archive)
    new_tid = trip_text._trip_id_for(new_archive)

    env = _make_env(
        tmp_path,
        [_ready_video(old_archive, "clip_01.mp4", "old1")],
        start_watcher=True,
        poll_interval=0.05,
    )
    try:
        boundary_file = env["state_dir"] / "trip-text-jobs" / "legacy-boundary.json"
        assert _wait_until(lambda: boundary_file.is_file(), timeout=5.0)
        assert len(_send_calls(env["cli_state"])) == 0
        assert trip_text_jobs.jobs_status(env["app"])["trips"][old_tid]["scope"] == "legacy"

        _add_assets(env["index_path"], [_ready_video(new_archive, "clip_02.mp4", "new1")])
        assert _wait_until(
            lambda: trip_text_jobs.jobs_status(env["app"])["trips"].get(new_tid, {}).get("step") == "sent",
            timeout=5.0,
        )
        assert len(_send_calls(env["cli_state"])) == 1
        assert _send_calls(env["cli_state"])[0]["payload"]["tripId"] == new_tid
        status = trip_text_jobs.jobs_status(env["app"])
        assert status["autoSend"] is True
        assert status["trips"][new_tid]["step"] == "sent"
        assert status["trips"][old_tid]["step"] == "legacy_idle"
    finally:
        _cleanup_env(env)


def test_both_completion_orders_look_first_and_speech_first_send_once(tmp_path: Path):
    """Whether look finishes first or speech finishes first, each new trip sends exactly once."""
    old_archive = "archive/2026-12-10_init"
    look_first_archive = "archive/2026-12-22_look_first"
    speech_first_archive = "archive/2026-12-23_speech_first"
    tid_lf = trip_text._trip_id_for(look_first_archive)
    tid_sf = trip_text._trip_id_for(speech_first_archive)

    env = _make_env(tmp_path, [_ready_video(old_archive, "init.mp4", "init")])
    try:
        trip_text_jobs.run_once(env["app"])
        assert len(_send_calls(env["cli_state"])) == 0

        # Order A: look completes first, clip 1 speech still pending.
        sha_lf1, sha_lf2 = _sha("lf-clip1"), _sha("lf-clip2")
        clip_lf1 = _make_video(
            f"{look_first_archive}/c1.mp4",
            asset_id="lf1",
            sha=sha_lf1,
            segments=[{"startMs": 0, "endMs": 3000, "visual": "镜头一画面", "shot": "远景", "bestMs": 1500, "by": "ai"}],
            speech=[],
            speech_state="pending",
        )
        clip_lf2 = _make_video(
            f"{look_first_archive}/c2.mp4",
            asset_id="lf2",
            sha=sha_lf2,
            segments=[{"startMs": 0, "endMs": 3000, "visual": "镜头二画面", "shot": "中景", "bestMs": 1500, "by": "ai"}],
            speech=[{"startMs": 0, "endMs": 3000, "text": "第二条已转完", "by": "ai"}],
            speech_state="done",
        )
        _add_assets(env["index_path"], [clip_lf1, clip_lf2])
        segment_actions._complete_asset_progress(env["app"], "lf1", 1, sha_lf1, 1)
        segment_actions._complete_asset_progress(env["app"], "lf2", 1, sha_lf2, 1)

        trip_text_jobs.run_once(env["app"])
        assert len(_send_calls(env["cli_state"])) == 0
        assert trip_text_jobs.jobs_status(env["app"])["trips"][tid_lf]["step"] == "waiting_speech"

        clip_lf1_done = {
            **clip_lf1,
            "speech": [{"startMs": 0, "endMs": 3000, "text": "第一条转完了", "by": "ai"}],
            "speechState": {"sha256": sha_lf1, "state": "done", "at": "2026-12-27T00:05:00+00:00"},
        }
        _add_assets(env["index_path"], [clip_lf1_done])
        r_lf = trip_text_jobs.run_once(env["app"])
        assert r_lf["action"] == "delivered" and r_lf["tripId"] == tid_lf and r_lf["origin"] == "auto"
        assert len(_send_calls(env["cli_state"])) == 1

        trip_text_jobs.run_once(env["app"], force=True)
        assert len(_send_calls(env["cli_state"])) == 1

        # Order B: speech completes first, NOT looked yet.
        sha_sf = _sha("sf-clip1")
        clip_sf = _make_video(
            f"{speech_first_archive}/c1.mp4",
            asset_id="sf1",
            sha=sha_sf,
            segments=[],
            speech=[{"startMs": 0, "endMs": 4000, "text": "先转好了文字", "by": "ai"}],
            speech_state="done",
        )
        _add_assets(env["index_path"], [clip_sf])
        trip_text_jobs.run_once(env["app"])
        assert len(_send_calls(env["cli_state"])) == 1
        assert trip_text_jobs.jobs_status(env["app"])["trips"][tid_sf]["step"] == "waiting_look"

        segment_actions._complete_asset_progress(env["app"], "sf1", 1, sha_sf, 1)
        r_sf = trip_text_jobs.run_once(env["app"])
        assert r_sf["action"] == "delivered" and r_sf["tripId"] == tid_sf and r_sf["origin"] == "auto"
        assert len(_send_calls(env["cli_state"])) == 2

        trip_text_jobs.run_once(env["app"], force=True)
        assert len(_send_calls(env["cli_state"])) == 2
    finally:
        _cleanup_env(env)


def test_no_voice_video_counts_as_speech_done(tmp_path: Path):
    """Videos with speech status `no_voice` (or `hasVoice=False`) count as speech-complete."""
    env = _make_env(tmp_path, [_ready_video("archive/2026-12-10_init", "a.mp4", "nv-init")])
    try:
        trip_text_jobs.run_once(env["app"])

        archive = "archive/2026-12-24_silent"
        tid = trip_text._trip_id_for(archive)
        clip1 = _make_video(
            f"{archive}/c1.mp4",
            asset_id="nv1",
            sha=_sha("nv1"),
            segments=[{"startMs": 0, "endMs": 3000, "visual": "纯画面空镜一", "shot": "远景", "bestMs": 1500, "by": "ai"}],
            speech=[],
            speech_state="no_voice",
        )
        clip2 = _make_video(
            f"{archive}/c2.mp4",
            asset_id="nv2",
            sha=_sha("nv2"),
            segments=[{"startMs": 0, "endMs": 3000, "visual": "纯画面空镜二", "shot": "特写", "bestMs": 1500, "by": "ai"}],
            speech=[],
            has_voice=False,
        )
        _add_assets(env["index_path"], [clip1, clip2])

        res = trip_text_jobs.run_once(env["app"])
        assert res["action"] == "delivered" and res["tripId"] == tid and res["origin"] == "auto"
        assert len(_send_calls(env["cli_state"])) == 1
        assert trip_text_jobs.jobs_status(env["app"])["trips"][tid]["step"] == "sent"
    finally:
        _cleanup_env(env)


def test_speech_failed_trip_not_sent_and_reports_reason(tmp_path: Path):
    """A trip with any video in `speechState=failed` must NOT send and must expose the failure reason."""
    env = _make_env(tmp_path, [_ready_video("archive/2026-12-10_init", "a.mp4", "sf-init")])
    try:
        trip_text_jobs.run_once(env["app"])

        archive = "archive/2026-12-24_fail_speech"
        tid = trip_text._trip_id_for(archive)
        clip = _make_video(
            f"{archive}/c1.mp4",
            asset_id="fail1",
            sha=_sha("fail1"),
            segments=[{"startMs": 0, "endMs": 4000, "visual": "正常看完了画面", "shot": "中景", "bestMs": 2000, "by": "ai"}],
            speech=[],
            speech_state="failed",
        )
        _add_assets(env["index_path"], [clip])

        trip_text_jobs.run_once(env["app"])
        assert len(_send_calls(env["cli_state"])) == 0
        st = trip_text_jobs.jobs_status(env["app"])["trips"][tid]
        assert st["step"] == "speech_failed"
        assert st["reason"] == "speech_failed"
        assert st["message"]
    finally:
        _cleanup_env(env)


def test_first_enable_snapshots_existing_trips_including_private_as_legacy(tmp_path: Path):
    """Trips existing when autoSend is first seen ON (including private ones) never auto-send."""
    old_pub = "archive/2026-12-11_old_pub"
    old_priv = "archive/2026-12-12_old_priv"
    tid_pub = trip_text._trip_id_for(old_pub)
    tid_priv = trip_text._trip_id_for(old_priv)

    priv_asset = _make_video(
        f"{old_priv}/p1.mp4",
        asset_id="priv1",
        sha=_sha("priv1"),
        segments=[{"startMs": 0, "endMs": 3000, "visual": "先别公开的旧片", "shot": "中景", "bestMs": 1500, "by": "ai"}],
        speech=[{"startMs": 0, "endMs": 3000, "text": "旧片说话", "by": "ai"}],
        speech_state="done",
        public_status="先别公开",
    )
    env = _make_env(tmp_path, [_ready_video(old_pub, "c1.mp4", "oldpub"), priv_asset])
    try:
        trip_text_jobs.run_once(env["app"])
        assert len(_send_calls(env["cli_state"])) == 0
        assert trip_text_jobs.jobs_status(env["app"])["trips"][tid_pub]["scope"] == "legacy"

        # Later making the previously private legacy trip public must STILL treat it as legacy.
        _add_assets(env["index_path"], [{**priv_asset, "public_status": "可以"}])
        trip_text_jobs.run_once(env["app"])
        assert len(_send_calls(env["cli_state"])) == 0
        assert trip_text_jobs.jobs_status(env["app"])["trips"][tid_priv]["scope"] == "legacy"
    finally:
        _cleanup_env(env)


def test_toggle_off_then_on_marks_interim_as_legacy_and_survives_rename_and_rebuild(tmp_path: Path):
    """Toggling autoSend off -> on captures interim trips; renaming or rebuilding index keeps them legacy."""
    old_archive = "archive/2026-12-10_old"
    mid_archive = "archive/2026-12-15_interim"
    new_archive = "archive/2026-12-25_brand_new"
    tid_mid = trip_text._trip_id_for(mid_archive)
    tid_new = trip_text._trip_id_for(new_archive)

    old_asset = _ready_video(old_archive, "c1.mp4", "old-keep", asset_id="old1")
    env = _make_env(tmp_path, [old_asset])
    try:
        t0 = datetime.now(timezone.utc)
        now_box = [t0]
        env["app"].trip_text_jobs_clock = lambda: now_box[0]

        trip_text_jobs.run_once(env["app"])
        assert len(_send_calls(env["cli_state"])) == 0

        # Turn autoSend OFF and add mid_archive.
        _update_cli(env["cli_state"], defaultsData={**DEFAULT_POLICY, "autoSend": False, "withThumb": False})
        _add_assets(env["index_path"], [_ready_video(mid_archive, "m1.mp4", "mid1")])
        trip_text_jobs.run_once(env["app"])
        assert len(_send_calls(env["cli_state"])) == 0
        assert trip_text_jobs.jobs_status(env["app"])["autoSend"] is False

        # Turn autoSend back ON -> after 10 min defaults poll, OFF->ON captures mid_archive into legacy boundary.
        _update_cli(env["cli_state"], defaultsData={**DEFAULT_POLICY, "autoSend": True, "withThumb": False})
        now_box[0] = t0 + timedelta(seconds=600)
        trip_text_jobs.run_once(env["app"])
        assert len(_send_calls(env["cli_state"])) == 0
        assert trip_text_jobs.jobs_status(env["app"])["trips"][tid_mid]["scope"] == "legacy"

        # Rename old_archive folder AND rebuild index with a brand new asset_id -> still legacy!
        renamed_archive = "archive/2026-12-10_old_renamed"
        tid_renamed = trip_text._trip_id_for(renamed_archive)
        rebuilt = ali.empty_index()
        rebuilt, _ = ali.upsert_asset(
            rebuilt,
            _ready_video(renamed_archive, "c1.mp4", "old-keep", asset_id="rebuilt-id-99"),
        )
        rebuilt, _ = ali.upsert_asset(rebuilt, _ready_video(mid_archive, "m1.mp4", "mid1"))
        rebuilt, _ = ali.upsert_asset(rebuilt, _ready_video(new_archive, "n1.mp4", "new2"))
        rebuilt["revision"] = 10
        ali._write(env["index_path"], rebuilt)

        res = trip_text_jobs.run_once(env["app"])
        assert res["action"] == "delivered" and res["tripId"] == tid_new
        sends = _send_calls(env["cli_state"])
        assert len(sends) == 1
        assert sends[0]["payload"]["tripId"] == tid_new
        st = trip_text_jobs.jobs_status(env["app"])
        assert st["trips"][tid_renamed]["scope"] == "legacy"
        assert st["trips"][tid_mid]["scope"] == "legacy"
        assert st["trips"][tid_new]["step"] == "sent"
    finally:
        _cleanup_env(env)


def test_admin_enables_auto_send_with_unchanged_index_saves_boundary_after_10m_then_sends_new_trip(tmp_path: Path):
    """With unchanged index, enabling autoSend is picked up at 10m, snapshots existing trips, then sends new trip."""
    old_archive = "archive/2026-12-10_existing"
    new_archive = "archive/2026-12-27_after_enable"
    tid_old = trip_text._trip_id_for(old_archive)
    tid_new = trip_text._trip_id_for(new_archive)

    env = _make_env(
        tmp_path,
        [_ready_video(old_archive, "c1.mp4", "p10-old")],
        defaults_override={"autoSend": False},
    )
    try:
        t0 = datetime.now(timezone.utc)
        now_box = [t0]
        env["app"].trip_text_jobs_clock = lambda: now_box[0]

        # Startup tick reads defaults once: autoSend=False, boundary not initialized yet.
        trip_text_jobs.run_once(env["app"])
        assert len(_defaults_calls(env["cli_state"])) == 1
        assert trip_text_jobs.jobs_status(env["app"])["autoSend"] is False

        # Admin turns autoSend ON while index does NOT change.
        _update_cli(env["cli_state"], defaultsData={**DEFAULT_POLICY, "autoSend": True, "withThumb": False})

        # At 9 minutes (< 10m): 0 CLI calls.
        calls_before_9m = len(_read_cli(env["cli_state"])["calls"])
        now_box[0] = t0 + timedelta(seconds=540)
        assert trip_text_jobs.run_once(env["app"])["action"] == "idle"
        assert len(_read_cli(env["cli_state"])["calls"]) == calls_before_9m

        # At 10 minutes: polls defaults once, captures old_archive into legacy-boundary.json, 0 sends.
        now_box[0] = t0 + timedelta(seconds=600)
        r_10m = trip_text_jobs.run_once(env["app"])
        assert r_10m["action"] == "checked"
        assert len(_defaults_calls(env["cli_state"])) == 2
        assert len(_send_calls(env["cli_state"])) == 0
        st_10m = trip_text_jobs.jobs_status(env["app"])
        assert st_10m["autoSend"] is True
        assert st_10m["trips"][tid_old]["scope"] == "legacy"

        # Now a brand-new trip arrives -> auto-sends immediately without being swallowed as legacy!
        now_box[0] = t0 + timedelta(seconds=630)
        _add_assets(env["index_path"], [_ready_video(new_archive, "n1.mp4", "p10-new")])
        r_new = trip_text_jobs.run_once(env["app"])
        assert r_new["action"] == "delivered" and r_new["tripId"] == tid_new and r_new["origin"] == "auto"
        sends = _send_calls(env["cli_state"])
        assert len(sends) == 1 and sends[0]["payload"]["tripId"] == tid_new
    finally:
        _cleanup_env(env)


def test_corrupted_boundary_and_corrupted_index_pause_without_sending(tmp_path: Path):
    """BE-11: corrupted boundary, deleted boundary, corrupted index, or corrupted progress pauses safely."""
    env = _make_env(tmp_path, [_ready_video("archive/2026-12-10_old", "c1.mp4", "b11-old")])
    try:
        trip_text_jobs.run_once(env["app"])
        _add_assets(env["index_path"], [_ready_video("archive/2026-12-26_new", "c2.mp4", "b11-new")])

        boundary_path = env["state_dir"] / "trip-text-jobs" / "legacy-boundary.json"
        saved_boundary = boundary_path.read_text(encoding="utf-8")

        # Case 1: Corrupted boundary JSON -> pauses, 0 CLI calls, 0 sends.
        calls_before = len(_read_cli(env["cli_state"])["calls"])
        boundary_path.write_text("{broken json", encoding="utf-8")
        r_bad_b = trip_text_jobs.run_once(env["app"])
        assert r_bad_b["action"] == "paused" and r_bad_b["reason"] == "boundary_unreadable"
        assert len(_read_cli(env["cli_state"])["calls"]) == calls_before
        assert len(_send_calls(env["cli_state"])) == 0
        st_b = trip_text_jobs.jobs_status(env["app"])
        assert st_b["paused"] is True and st_b["pauseReason"] == "boundary_unreadable"

        # Case 2: Boundary file deleted after init -> pauses (never treated as empty list!).
        boundary_path.unlink()
        r_miss_b = trip_text_jobs.run_once(env["app"])
        assert r_miss_b["action"] == "paused" and r_miss_b["reason"] == "boundary_missing"
        assert len(_send_calls(env["cli_state"])) == 0

        # Restore boundary, now corrupt index.json -> pauses, 0 CLI calls, 0 sends.
        boundary_path.write_text(saved_boundary, encoding="utf-8")
        saved_index = env["index_path"].read_text(encoding="utf-8")
        env["index_path"].write_text("not-json!!!", encoding="utf-8")
        r_bad_i = trip_text_jobs.run_once(env["app"])
        assert r_bad_i["action"] == "paused" and r_bad_i["reason"] == "index_unreadable"
        assert len(_read_cli(env["cli_state"])["calls"]) == calls_before
        assert len(_send_calls(env["cli_state"])) == 0
        st_i = trip_text_jobs.jobs_status(env["app"])
        assert st_i["paused"] is True and st_i["pauseReason"] == "index_unreadable"

        # Restore index, corrupt look-progress.json -> pauses, 0 sends.
        env["index_path"].write_text(saved_index, encoding="utf-8")
        prog_path = segment_actions._progress_path(env["app"])
        prog_path.parent.mkdir(parents=True, exist_ok=True)
        prog_path.write_text("{corrupt", encoding="utf-8")
        r_bad_p = trip_text_jobs.run_once(env["app"])
        assert r_bad_p["action"] == "paused" and r_bad_p["reason"] == "look_progress_unreadable"
        assert len(_send_calls(env["cli_state"])) == 0
    finally:
        _cleanup_env(env)


def test_restart_resumes_unfinished_new_trip_and_backfill_batch(tmp_path: Path):
    """After restart (new StudioApplication), saved boundary and unfinished backfill resume cleanly."""
    old1 = "archive/2026-12-01_old1"
    old2 = "archive/2026-12-02_old2"
    new1 = "archive/2026-12-26_new1"
    tid_old1 = trip_text._trip_id_for(old1)
    tid_old2 = trip_text._trip_id_for(old2)
    tid_new1 = trip_text._trip_id_for(new1)

    env = _make_env(
        tmp_path,
        [_ready_video(old1, "a.mp4", "rst-o1"), _ready_video(old2, "b.mp4", "rst-o2")],
    )
    try:
        trip_text_jobs.run_once(env["app"])
        b1 = trip_text_jobs.backfill(env["app"])
        assert b1["counts"]["waiting"] == 2
        r1 = trip_text_jobs.run_once(env["app"])
        assert r1["action"] == "delivered" and r1["origin"] == "backfill"

        _add_assets(env["index_path"], [_ready_video(new1, "n.mp4", "rst-n1")])

        # Simulate process restart: clear in-memory caches and construct a new StudioApplication.
        trip_text_jobs.stop_watcher(env["app"])
        with trip_text_jobs._WATCHERS_LOCK:
            trip_text_jobs._IDLE_CACHE.clear()
        dp.clear_footage_caches()

        app2 = StudioApplication(ProjectStore(env["state_dir"]))
        trip_text_jobs.stop_watcher(app2)
        app2.asset_index_path = env["index_path"]
        app2.planning_command = env["cli_cmd"]
        env["app"] = app2

        r2 = trip_text_jobs.run_once(app2)
        assert r2["action"] == "delivered" and r2["tripId"] == tid_new1 and r2["origin"] == "auto"
        r3 = trip_text_jobs.run_once(app2)
        assert r3["action"] == "delivered" and r3["origin"] == "backfill"

        sent_ids = {c["payload"]["tripId"] for c in _send_calls(env["cli_state"])}
        assert sent_ids == {tid_old1, tid_old2, tid_new1}
        st = trip_text_jobs.jobs_status(app2)
        assert st["backfill"]["batchId"] == b1["batchId"]
        assert st["backfill"]["active"] is False
        assert st["backfill"]["counts"] == {"sent": 2, "skipped": 0, "retry": 0, "waiting": 0}
    finally:
        _cleanup_env(env)


def test_offline_retry_waits_until_due_with_fake_clock(tmp_path: Path):
    """Offline delivery schedules nextRetryAt; fake clock before due makes 0 CLI calls, after due retries."""
    env = _make_env(tmp_path, [_ready_video("archive/2026-12-10_init", "a.mp4", "off-init")])
    try:
        t0 = datetime.now(timezone.utc)
        now_box = [t0]
        env["app"].trip_text_jobs_clock = lambda: now_box[0]

        trip_text_jobs.run_once(env["app"])

        new_archive = "archive/2026-12-26_retry_me"
        tid_new = trip_text._trip_id_for(new_archive)
        _add_assets(env["index_path"], [_ready_video(new_archive, "r1.mp4", "retry1")])
        _update_cli(env["cli_state"], sendMode="offline")

        r1 = trip_text_jobs.run_once(env["app"])
        assert r1["action"] == "delivered" and r1["origin"] == "auto"
        assert r1["delivery"]["status"] == "retry"
        assert r1["delivery"]["nextRetryAt"]
        assert trip_text_jobs.jobs_status(env["app"])["trips"][tid_new]["step"] == "retrying"

        # Before nextRetryAt (+5s < 30s): 0 CLI calls!
        calls_before_wait = len(_read_cli(env["cli_state"])["calls"])
        now_box[0] = t0 + timedelta(seconds=5)
        r_early = trip_text_jobs.run_once(env["app"])
        assert r_early["action"] == "idle"
        assert len(_read_cli(env["cli_state"])["calls"]) == calls_before_wait

        # Network recovers and fake clock advances past nextRetryAt (+120s) -> retries with origin="retry".
        _update_cli(env["cli_state"], sendMode="ok")
        now_box[0] = t0 + timedelta(seconds=120)
        r_due = trip_text_jobs.run_once(env["app"])
        assert r_due["action"] == "delivered" and r_due["tripId"] == tid_new and r_due["origin"] == "retry"
        assert r_due["delivery"]["status"] == "sent"
        assert trip_text_jobs.jobs_status(env["app"])["trips"][tid_new]["step"] == "sent"
    finally:
        _cleanup_env(env)


def test_refused_trip_records_reason_and_does_not_loop_and_one_per_tick(tmp_path: Path):
    """Terminal refused trip records reason without looping; ready trips send strictly one per tick."""
    env = _make_env(tmp_path, [_ready_video("archive/2026-12-10_init", "a.mp4", "ref-init")])
    try:
        trip_text_jobs.run_once(env["app"])

        ref_archive = "archive/2026-12-26_refused"
        tid_ref = trip_text._trip_id_for(ref_archive)
        _add_assets(env["index_path"], [_ready_video(ref_archive, "r.mp4", "ref1")])
        _update_cli(env["cli_state"], sendMode="refused_other_computer")

        r1 = trip_text_jobs.run_once(env["app"])
        assert r1["delivery"]["status"] == "blocked"
        assert r1["delivery"]["reason"] == "footage_other_computer"
        st_ref = trip_text_jobs.jobs_status(env["app"])["trips"][tid_ref]
        assert st_ref["step"] == "blocked"
        assert st_ref["reason"] == "footage_other_computer"

        # Restore sendMode=ok and add TWO new ready trips -> refused trip is NOT retried,
        # and the two new trips send one per tick.
        _update_cli(env["cli_state"], sendMode="ok")
        a1 = "archive/2026-12-26_new_a"
        a2 = "archive/2026-12-26_new_b"
        tid_a1 = trip_text._trip_id_for(a1)
        tid_a2 = trip_text._trip_id_for(a2)
        _add_assets(env["index_path"], [_ready_video(a1, "1.mp4", "one1"), _ready_video(a2, "2.mp4", "one2")])

        sends_before = len(_send_calls(env["cli_state"]))
        r2 = trip_text_jobs.run_once(env["app"])
        assert r2["action"] == "delivered" and r2["moreWorkReady"] is True
        assert len(_send_calls(env["cli_state"])) == sends_before + 1

        r3 = trip_text_jobs.run_once(env["app"])
        assert r3["action"] == "delivered" and r3["moreWorkReady"] is False
        assert len(_send_calls(env["cli_state"])) == sends_before + 2

        sent_after = [c["payload"]["tripId"] for c in _send_calls(env["cli_state"])[sends_before:]]
        assert set(sent_after) == {tid_a1, tid_a2}
        assert tid_ref not in sent_after
    finally:
        _cleanup_env(env)


def test_backfill_double_click_merges_batch_waits_for_unready_and_excludes_withdrawn(tmp_path: Path):
    """Repeated backfill merges into one batch, excludes withdrawn/sent, and waits for unready trips."""
    old_r1 = "archive/2026-12-01_bf_r1"
    old_r2 = "archive/2026-12-02_bf_r2"
    old_wait = "archive/2026-12-03_bf_wait"
    old_wd = "archive/2026-12-04_bf_withdrawn"
    old_sent = "archive/2026-12-05_bf_already_sent"
    tid_r1 = trip_text._trip_id_for(old_r1)
    tid_r2 = trip_text._trip_id_for(old_r2)
    tid_wait = trip_text._trip_id_for(old_wait)
    tid_wd = trip_text._trip_id_for(old_wd)
    tid_sent = trip_text._trip_id_for(old_sent)

    wait_sha = _sha("bf-wait")
    wait_asset = _make_video(
        f"{old_wait}/w.mp4",
        asset_id="bfw",
        sha=wait_sha,
        segments=[{"startMs": 0, "endMs": 3000, "visual": "等待转字的旧片", "shot": "远景", "bestMs": 1500, "by": "ai"}],
        speech=[],
        speech_state="pending",
    )
    env = _make_env(
        tmp_path,
        [
            _ready_video(old_r1, "1.mp4", "bf-r1"),
            _ready_video(old_r2, "2.mp4", "bf-r2"),
            wait_asset,
            _ready_video(old_wd, "4.mp4", "bf-wd"),
            _ready_video(old_sent, "5.mp4", "bf-sent"),
        ],
        defaults_override={"autoSend": False},
    )
    try:
        assert trip_text_send.deliver_trip(env["app"], tid_sent, "manual")["status"] == "sent"
        assert trip_text_send.deliver_trip(env["app"], tid_wd, "manual")["status"] == "sent"
        trip_text_send.withdraw_trip(env["app"], tid_wd)

        trip_text_jobs.run_once(env["app"])
        sends_before = len(_send_calls(env["cli_state"]))

        # Click backfill TWICE -> single merged batch excluding withdrawn and already-sent.
        b1 = trip_text_jobs.backfill(env["app"])
        b2 = trip_text_jobs.backfill(env["app"])
        assert b2["batchId"] == b1["batchId"]
        assert set(b1["tripIds"]) == {tid_r1, tid_r2, tid_wait}
        assert tid_wd not in b1["tripIds"]
        assert tid_sent not in b1["tripIds"]
        assert b1["counts"] == {"sent": 0, "skipped": 0, "retry": 0, "waiting": 3}

        # Backfill works even with autoSend=False, one trip per tick, origin="backfill".
        t1 = trip_text_jobs.run_once(env["app"])
        assert t1["action"] == "delivered" and t1["origin"] == "backfill"
        t2 = trip_text_jobs.run_once(env["app"])
        assert t2["action"] == "delivered" and t2["origin"] == "backfill"
        assert len(_send_calls(env["cli_state"])) == sends_before + 2

        # Third tick: only tid_wait remains and is not ready -> 0 new CLI calls while index unchanged.
        calls_mid = len(_read_cli(env["cli_state"])["calls"])
        t3 = trip_text_jobs.run_once(env["app"])
        assert t3["action"] == "idle"
        assert len(_read_cli(env["cli_state"])["calls"]) == calls_mid

        st_mid = trip_text_jobs.jobs_status(env["app"])
        assert st_mid["autoSend"] is False
        assert st_mid["backfill"]["active"] is True
        assert st_mid["backfill"]["counts"] == {"sent": 2, "skipped": 0, "retry": 0, "waiting": 1}

        # Complete speech on tid_wait -> batch finishes!
        _add_assets(
            env["index_path"],
            [{
                **wait_asset,
                "speech": [{"startMs": 0, "endMs": 3000, "text": "旧片补齐了文字", "by": "ai"}],
                "speechState": {"sha256": wait_sha, "state": "done", "at": "2026-12-27T00:20:00+00:00"},
            }],
        )
        t4 = trip_text_jobs.run_once(env["app"])
        assert t4["action"] == "delivered" and t4["tripId"] == tid_wait and t4["origin"] == "backfill"

        st_done = trip_text_jobs.jobs_status(env["app"])
        assert st_done["backfill"]["active"] is False
        assert st_done["backfill"]["counts"] == {"sent": 3, "skipped": 0, "retry": 0, "waiting": 0}
    finally:
        _cleanup_env(env)


def test_unchanged_index_zero_cli_within_10m_and_one_defaults_poll_at_10m(tmp_path: Path, monkeypatch):
    """When index is unchanged: 0 CLI/index calls within 10m, exactly 1 defaults poll at 10m, then 0 again."""
    env = _make_env(tmp_path, [_ready_video("archive/2026-12-10_idle", "c1.mp4", "idle1")])
    try:
        t0 = datetime.now(timezone.utc)
        now_box = [t0]
        env["app"].trip_text_jobs_clock = lambda: now_box[0]

        # Startup tick reads defaults once.
        trip_text_jobs.run_once(env["app"])
        calls_after_boot = len(_read_cli(env["cli_state"])["calls"])
        defaults_after_boot = len(_defaults_calls(env["cli_state"]))
        assert defaults_after_boot == 1

        load_count = [0]
        orig_load = ali.load_index

        def counting_load(path: Path):
            load_count[0] += 1
            return orig_load(path)

        monkeypatch.setattr(ali, "load_index", counting_load)

        # Within 10 minutes (at +1m, +5m, +9m59s): 0 CLI calls, 0 index reads.
        for delta_s in (60, 300, 599):
            now_box[0] = t0 + timedelta(seconds=delta_s)
            r = trip_text_jobs.run_once(env["app"])
            assert r["action"] == "idle" and r["ran"] is False
        assert len(_read_cli(env["cli_state"])["calls"]) == calls_after_boot
        assert load_count[0] == 0

        # Background watcher running several ticks within 10m also makes 0 CLI/index calls.
        env["app"].trip_text_jobs_poll_interval = 0.03
        trip_text_jobs.footage_boot(env["app"])
        time.sleep(0.25)
        trip_text_jobs.stop_watcher(env["app"])
        assert len(_read_cli(env["cli_state"])["calls"]) == calls_after_boot
        assert load_count[0] == 0

        # At exactly 10 minutes (+600s): polls defaults once (no sends).
        now_box[0] = t0 + timedelta(seconds=600)
        r_10m = trip_text_jobs.run_once(env["app"])
        assert r_10m["action"] == "checked"
        assert len(_defaults_calls(env["cli_state"])) == defaults_after_boot + 1
        assert len(_send_calls(env["cli_state"])) == 0

        # Next 9 minutes (+660s, +1140s): again 0 CLI calls.
        calls_after_10m = len(_read_cli(env["cli_state"])["calls"])
        for delta_s in (660, 1140):
            now_box[0] = t0 + timedelta(seconds=delta_s)
            assert trip_text_jobs.run_once(env["app"])["action"] == "idle"
        assert len(_read_cli(env["cli_state"])["calls"]) == calls_after_10m
    finally:
        _cleanup_env(env)


def test_stop_watcher_stops_within_two_seconds_and_single_instance_per_state_dir(tmp_path: Path):
    """footage_boot starts at most one watcher per state_dir, and stop_watcher stops within 2s."""
    env = _make_env(tmp_path, [_ready_video("archive/2026-12-10_stop", "c1.mp4", "stop1")])
    try:
        trip_text_jobs.footage_boot(env["app"])
        trip_text_jobs.footage_boot(env["app"])
        assert trip_text_jobs.jobs_status(env["app"])["watcherRunning"] is True

        t0 = time.monotonic()
        trip_text_jobs.stop_watcher(env["app"])
        assert (time.monotonic() - t0) < 2.0
        assert trip_text_jobs.jobs_status(env["app"])["watcherRunning"] is False

        trip_text_jobs.footage_boot(env["app"])
        assert trip_text_jobs.jobs_status(env["app"])["watcherRunning"] is True
        trip_text_jobs.stop_watcher(env["app"])
        assert trip_text_jobs.jobs_status(env["app"])["watcherRunning"] is False
    finally:
        _cleanup_env(env)


def test_real_http_backfill_rejects_agent_and_extra_params_and_allows_browser(tmp_path: Path):
    """trip_text.backfill rejects agent callers (403) and extra params (400), and succeeds for browser."""
    old_archive = "archive/2026-12-08_http_bf"
    tid_old = trip_text._trip_id_for(old_archive)
    env = _make_env(tmp_path, [_ready_video(old_archive, "c1.mp4", "http1")])

    server = ThreadingHTTPServer(("127.0.0.1", 0), env["app"].handler())
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    env["app"].video_workflow.origin = base
    env["app"].server = server
    server.desk_sessions = issue_session(env["state_dir"], base + "/")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
        _, bs = _raw_http(port, "GET", "/api/bootstrap")
        csrf = bs["csrfToken"]
        web_headers = {"Cookie": cookie_pair, "Origin": base, "X-Content-OS-CSRF": csrf}
        tok = agent_token(env["state_dir"], "helper-agent")
        agent_headers = {
            "X-Desk-Agent": "helper-agent",
            "Authorization": f"Bearer {tok}",
            "X-Content-OS-CSRF": csrf,
        }

        st_a, body_a = _raw_http(port, "POST", "/api/desk/run/trip_text.backfill", body={}, headers=agent_headers)
        assert st_a == 403 and body_a["error"]["code"] == "denied"
        assert trip_text_jobs.jobs_status(env["app"])["backfill"]["batchId"] is None

        st_bad, body_bad = _raw_http(
            port,
            "POST",
            "/api/desk/run/trip_text.backfill",
            body={"tripId": tid_old},
            headers=web_headers,
        )
        assert st_bad == 400 and body_bad["ok"] is False and body_bad["error"]["code"] == "invalid_parameters"

        st_ok, body_ok = _raw_http(port, "POST", "/api/desk/run/trip_text.backfill", body={}, headers=web_headers)
        assert st_ok == 200 and body_ok["ok"] is True
        data = body_ok["data"]
        assert data["batchId"]
        assert data["tripIds"] == [tid_old]
        assert data["counts"] == {"sent": 0, "skipped": 0, "retry": 0, "waiting": 1}

        # trip_text.keep and trip_text.deliver also reject agent (403) and allow browser (200).
        view_old = trip_text.show_trip(env["app"], tid_old)
        r0 = view_old["clips"][0]["rows"][0]
        st_ka, body_ka = _raw_http(
            port,
            "POST",
            "/api/desk/run/trip_text.keep",
            body={"tripId": tid_old, "rowId": r0["rowId"], "digest": r0["digest"], "on": True},
            headers=agent_headers,
        )
        assert st_ka == 403 and body_ka["error"]["code"] == "denied"
        st_da, body_da = _raw_http(
            port,
            "POST",
            "/api/desk/run/trip_text.deliver",
            body={"tripId": tid_old},
            headers=agent_headers,
        )
        assert st_da == 403 and body_da["error"]["code"] == "denied"

        st_kw, body_kw = _raw_http(
            port,
            "POST",
            "/api/desk/run/trip_text.keep",
            body={"tripId": tid_old, "rowId": r0["rowId"], "digest": r0["digest"], "on": True},
            headers=web_headers,
        )
        assert st_kw == 200 and body_kw["ok"] is True and body_kw["data"]["kept"] is True
        st_dw, body_dw = _raw_http(
            port,
            "POST",
            "/api/desk/run/trip_text.deliver",
            body={"tripId": tid_old},
            headers=web_headers,
        )
        assert st_dw == 200 and body_dw["ok"] is True and body_dw["data"]["status"] == "sent"
    finally:
        server.shutdown()
        server.server_close()
        _cleanup_env(env)


def test_serve_close_stops_trip_text_jobs_watcher(tmp_path: Path):
    """Closing a Studio server created via serve() stops the trip_text_jobs watcher."""
    state_dir = tmp_path / "srv_state"
    server = serve(state_dir=state_dir, host="127.0.0.1", port=0)
    try:
        with trip_text_jobs._WATCHERS_LOCK:
            entry = trip_text_jobs._WATCHERS.get(state_dir.resolve())
        assert entry is not None and entry[2].is_alive()
    finally:
        server.server_close()
    with trip_text_jobs._WATCHERS_LOCK:
        assert state_dir.resolve() not in trip_text_jobs._WATCHERS


def test_new_trip_second_batch_auto_sends_once_after_ready_and_edits_do_not_resend(tmp_path: Path):
    """Same new trip imported in two batches auto-sends second batch once when ready; text/thumb/order edits do not."""
    env = _make_env(tmp_path, [_ready_video("archive/2026-12-01_base", "base.mp4", "base-1")])
    try:
        # Startup initializes legacy boundary.
        trip_text_jobs.run_once(env["app"])

        # Batch 1 of a brand-new trip arrives ready -> auto-sends once.
        archive = "archive/2026-12-26_分批新趟"
        tid = trip_text._trip_id_for(archive)
        clip1 = _ready_video(archive, "part1.mp4", "batch-1")
        _add_assets(env["index_path"], [clip1])
        r1 = trip_text_jobs.run_once(env["app"])
        assert r1["action"] == "delivered" and r1["tripId"] == tid and r1["origin"] == "auto"
        assert len(_send_calls(env["cli_state"])) == 1
        assert len(_read_cli(env["cli_state"])["trips"][tid]["clips"]) == 1

        # Batch 2 arrives NOT looked and NOT transcribed -> waits, does NOT resend yet.
        clip2_pending = _make_video(
            f"{archive}/part2.mp4",
            title="片段_batch2",
            sha=_sha("batch-2"),
            segments=[],
            speech=[],
            speech_state=None,
            captured_at="2026-12-20T10:00:00Z",
        )
        _add_assets(env["index_path"], [clip2_pending])
        r_wait = trip_text_jobs.run_once(env["app"])
        assert r_wait["action"] == "checked"
        assert len(_send_calls(env["cli_state"])) == 1
        assert trip_text_jobs.jobs_status(env["app"])["trips"][tid]["step"] == "waiting_look_and_speech"

        # Batch 2 finishes look + speech -> auto-sends ONCE with both clips.
        clip2_ready = {
            **clip2_pending,
            "segments": [{"startMs": 0, "endMs": 4000, "visual": "第二批新增画面", "shot": "中景", "bestMs": 1500, "by": "ai"}],
            "speech": [{"startMs": 0, "endMs": 4000, "text": "第二批新增口播", "by": "ai"}],
            "speechState": {"sha256": _sha("batch-2"), "state": "done", "at": "2026-12-27T00:10:00+00:00"},
        }
        _add_assets(env["index_path"], [clip2_ready])
        r2 = trip_text_jobs.run_once(env["app"])
        assert r2["action"] == "delivered" and r2["tripId"] == tid and r2["origin"] == "auto"
        assert len(_send_calls(env["cli_state"])) == 2
        assert len(_read_cli(env["cli_state"])["trips"][tid]["clips"]) == 2
        assert trip_text_jobs.jobs_status(env["app"])["trips"][tid]["step"] == "sent"

        # Subsequent forced tick does NOT send again.
        r3 = trip_text_jobs.run_once(env["app"], force=True)
        assert r3["action"] == "checked"
        assert len(_send_calls(env["cli_state"])) == 2

        # Only editing text -> must NOT auto-resend.
        view = trip_text.show_trip(env["app"], tid)
        row0 = view["clips"][0]["rows"][0]
        trip_text.fix_row(env["app"], tid, row0["rowId"], row0["digest"], "手动改过的字", is_agent=False)
        r_edit = trip_text_jobs.run_once(env["app"], force=True)
        assert r_edit["action"] == "checked"
        assert len(_send_calls(env["cli_state"])) == 2

        # Only changing thumbnail frame (bestMs) and clip order (capturedAt) -> must NOT auto-resend.
        _add_assets(
            env["index_path"],
            [
                {
                    **clip2_ready,
                    "capturedAt": "2026-12-20T07:00:00Z",
                    "segments": [
                        {"startMs": 0, "endMs": 4000, "visual": "第二批新增画面", "shot": "中景", "bestMs": 2800, "by": "ai"}
                    ],
                }
            ],
        )
        r_reorder = trip_text_jobs.run_once(env["app"], force=True)
        assert r_reorder["action"] == "checked"
        assert len(_send_calls(env["cli_state"])) == 2
    finally:
        _cleanup_env(env)


def test_legacy_and_withdrawn_trips_never_auto_resend_on_added_video(tmp_path: Path):
    """Legacy trips (even after manual/backfill send) and withdrawn trips never auto-send when new videos arrive."""
    old_archive = "archive/2026-12-02_旧趟补片"
    old_tid = trip_text._trip_id_for(old_archive)
    env = _make_env(tmp_path, [_ready_video(old_archive, "old1.mp4", "old-c1")])
    try:
        trip_text_jobs.run_once(env["app"])
        # Send the legacy trip manually once, then add a brand-new ready clip into that legacy trip.
        assert trip_text_send.deliver_trip(env["app"], old_tid, "manual")["status"] == "sent"

        # Also create a new trip, auto-send it, then withdraw it.
        wd_archive = "archive/2026-12-26_撤回后补片"
        wd_tid = trip_text._trip_id_for(wd_archive)
        _add_assets(env["index_path"], [_ready_video(wd_archive, "w1.mp4", "wd-c1")])
        assert trip_text_jobs.run_once(env["app"])["action"] == "delivered"
        trip_text_send.withdraw_trip(env["app"], wd_tid)

        sends_before = len(_send_calls(env["cli_state"]))

        # Add brand-new ready clips into BOTH the legacy trip and the withdrawn trip.
        _add_assets(
            env["index_path"],
            [
                _ready_video(old_archive, "old2.mp4", "old-c2"),
                _ready_video(wd_archive, "w2.mp4", "wd-c2"),
            ],
        )
        r = trip_text_jobs.run_once(env["app"], force=True)
        assert r["action"] == "checked"
        assert len(_send_calls(env["cli_state"])) == sends_before
        st = trip_text_jobs.jobs_status(env["app"])["trips"]
        assert st[old_tid]["scope"] == "legacy" and st[old_tid]["step"] == "sent"
        assert st[wd_tid]["step"] == "withdrawn"
    finally:
        _cleanup_env(env)


def test_added_video_all_skipped_does_not_loop_and_next_valid_clip_still_sends(tmp_path: Path):
    """If an appended clip is completely filtered by skip words, watcher does not spin; a later valid clip still triggers."""
    env = _make_env(tmp_path, [_ready_video("archive/2026-12-03_anchor", "a.mp4", "anc-1")])
    try:
        trip_text_jobs.run_once(env["app"])

        archive = "archive/2026-12-26_跳过新片"
        tid = trip_text._trip_id_for(archive)
        _add_assets(env["index_path"], [_ready_video(archive, "c1.mp4", "skip-c1")])
        assert trip_text_jobs.run_once(env["app"])["action"] == "delivered"
        assert len(_send_calls(env["cli_state"])) == 1

        # Append a ready clip whose every row hits skip word "孩子" -> deliver returns unchanged, no send call.
        skipped_clip = _make_video(
            f"{archive}/c2.mp4",
            title="片段二",
            sha=_sha("skip-c2"),
            segments=[{"startMs": 0, "endMs": 3000, "visual": "孩子在客厅跑", "shot": "中景", "bestMs": 1000, "by": "ai"}],
            speech=[{"startMs": 0, "endMs": 3000, "text": "孩子笑得很开心", "by": "ai"}],
            speech_state="done",
        )
        _add_assets(env["index_path"], [skipped_clip])
        r_skip = trip_text_jobs.run_once(env["app"])
        assert r_skip["action"] == "delivered" and r_skip["delivery"]["status"] == "unchanged"
        assert len(_send_calls(env["cli_state"])) == 1

        # Next forced tick must NOT keep re-invoking deliver_trip in a loop.
        r_idle = trip_text_jobs.run_once(env["app"], force=True)
        assert r_idle["action"] == "checked"

        # Appending a third valid clip still auto-sends once!
        _add_assets(env["index_path"], [_ready_video(archive, "c3.mp4", "skip-c3")])
        r_c3 = trip_text_jobs.run_once(env["app"])
        assert r_c3["action"] == "delivered" and r_c3["delivery"]["status"] == "sent"
        assert len(_send_calls(env["cli_state"])) == 2
        assert len(_read_cli(env["cli_state"])["trips"][tid]["clips"]) == 2
    finally:
        _cleanup_env(env)


def test_manual_picked_trip_never_auto_resends_on_unpicked_edits_or_added_video(tmp_path: Path):
    """Manually picked trips (missing selectionMode or selectionMode=='manual') never auto-resend and stay step=='sent'."""
    env = _make_env(tmp_path, [_ready_video("archive/2026-12-04_anchor", "a.mp4", "man-anc")])
    try:
        trip_text_jobs.run_once(env["app"])

        archive = "archive/2026-12-26_手勾新趟"
        tid = trip_text._trip_id_for(archive)
        clip1 = _ready_video(archive, "c1.mp4", "man-c1")
        clip2 = _ready_video(archive, "c2.mp4", "man-c2")
        _add_assets(env["index_path"], [clip1, clip2])

        # User picks ONLY clip1's rows and manually sends (state file has no selectionMode key -> legacy manual).
        view0 = trip_text.show_trip(env["app"], tid)
        clip1_view = next(c for c in view0["clips"] if c["assetId"] == clip1["asset_id"])
        trip_text.mark_rows(
            env["app"],
            tid,
            [{"rowId": r["rowId"], "digest": r["digest"]} for r in clip1_view["rows"]],
            True,
        )
        res = trip_text_send.deliver_trip(env["app"], tid, "manual")
        assert res["status"] == "sent"

        sends_after_manual = len(_send_calls(env["cli_state"]))
        desk_snapshot = _read_cli(env["cli_state"])["trips"][tid]
        assert len(desk_snapshot["clips"]) == 1
        assert len(desk_snapshot["clips"][0]["lines"]) == 2

        # Multiple watcher ticks must NOT re-send because unpicked clip2 is absent from sent.
        for _ in range(3):
            r = trip_text_jobs.run_once(env["app"], force=True)
            assert r["action"] == "checked"
        assert len(_send_calls(env["cli_state"])) == sends_after_manual
        assert _read_cli(env["cli_state"])["trips"][tid] == desk_snapshot
        assert trip_text_jobs.jobs_status(env["app"])["trips"][tid]["step"] == "sent"
        listed = {t["tripId"]: t for t in trip_text_board.list_trips(env["app"])["trips"]}
        assert listed[tid]["step"] == "sent"

        # Editing a previously sent row must NOT trigger auto re-send or drop lines on Planning Desk.
        row0 = clip1_view["rows"][0]
        trip_text.fix_row(env["app"], tid, row0["rowId"], row0["digest"], "传完后再改的字", is_agent=False)
        for _ in range(2):
            assert trip_text_jobs.run_once(env["app"], force=True)["action"] == "checked"
        assert len(_send_calls(env["cli_state"])) == sends_after_manual
        assert _read_cli(env["cli_state"])["trips"][tid] == desk_snapshot

        # Appending a brand-new ready clip to this manually picked trip must also NOT auto-send.
        _add_assets(env["index_path"], [_ready_video(archive, "c3.mp4", "man-c3")])
        for _ in range(2):
            assert trip_text_jobs.run_once(env["app"], force=True)["action"] == "checked"
        assert len(_send_calls(env["cli_state"])) == sends_after_manual
        assert _read_cli(env["cli_state"])["trips"][tid] == desk_snapshot
        assert trip_text_jobs.jobs_status(env["app"])["trips"][tid]["step"] == "sent"
        listed2 = {t["tripId"]: t for t in trip_text_board.list_trips(env["app"])["trips"]}
        assert listed2[tid]["step"] == "sent"

        # Explicit selectionMode="manual" behaves identically.
        with trip_text._trip_lock(env["app"], tid):
            st = trip_text._read_trip_state(env["app"], tid)
            st["selectionMode"] = "manual"
            trip_text._write_trip_state(env["app"], tid, st)
        assert trip_text_jobs.run_once(env["app"], force=True)["action"] == "checked"
        assert len(_send_calls(env["cli_state"])) == sends_after_manual
        assert _read_cli(env["cli_state"])["trips"][tid] == desk_snapshot
        assert trip_text_jobs.jobs_status(env["app"])["trips"][tid]["step"] == "sent"
    finally:
        _cleanup_env(env)


def test_keep_survives_new_video_auto_resend_with_thumbnails(tmp_path: Path, monkeypatch):
    """After trip_text.keep + trip_text.deliver, adding a new video and auto-resending preserves the kept row and thumbnails."""
    from scripts.intake import trip_text_thumb
    from tests.test_trip_text_delivery import _make_jpeg_bytes

    thumb_bytes = _make_jpeg_bytes((40, 130, 120))
    monkeypatch.setattr(
        trip_text_thumb,
        "extract_segment_thumbnail",
        lambda *a, **kw: trip_text_thumb.ThumbResult(data=thumb_bytes, reason=None, picked_ms=1000),
    )

    env = _make_env(
        tmp_path,
        [_ready_video("archive/2026-12-01_keep_anc", "a.mp4", "keep-anc")],
        defaults_override={"withThumb": True},
    )
    try:
        trip_text_jobs.run_once(env["app"])

        archive = "archive/2026-12-26_照样传保图"
        tid = trip_text._trip_id_for(archive)
        clip1 = _make_video(
            f"{archive}/c1.mp4",
            title="片段_keep-c1",
            sha=_sha("keep-c1"),
            segments=[
                {"startMs": 0, "endMs": 4000, "visual": "山脊晴朗风景", "shot": "远景", "bestMs": 2000, "by": "ai"},
                {"startMs": 4000, "endMs": 8000, "visual": "小朋友在山坡上挥手", "shot": "中景", "bestMs": 6000, "by": "ai"},
            ],
            speech=[],
            speech_state="no_voice",
        )
        _add_assets(env["index_path"], [clip1])

        # Initial auto-send skips the flagged row ("小朋友") and attaches thumbnail for the normal visual row.
        r1 = trip_text_jobs.run_once(env["app"])
        assert r1["action"] == "delivered" and r1["delivery"]["status"] == "sent"
        first_payload = _send_calls(env["cli_state"])[-1]["payload"]
        first_lines = [ln for c in first_payload["clips"] for ln in c["lines"]]
        assert len(first_lines) == 1
        assert first_lines[0].get("thumbJpegBase64")

        # Stale digest on trip_text.keep -> 409 row_changed.
        view = trip_text.show_trip(env["app"], tid)
        flagged = next(r for r in view["clips"][0]["rows"] if r["flags"])
        with pytest.raises(trip_text.TripTextError) as stale_exc:
            trip_text.keep_row(env["app"], tid, flagged["rowId"], "0" * 32, True)
        assert stale_exc.value.status == 409 and stale_exc.value.code == "row_changed"

        # Keep the flagged row and deliver via trip_text_board.deliver_trip_now.
        kept_res = trip_text.keep_row(env["app"], tid, flagged["rowId"], flagged["digest"], True)
        assert kept_res["kept"] is True
        deliv = trip_text_board.deliver_trip_now(env["app"], tid)
        assert deliv["status"] == "sent" and deliv["thumbCount"] == 2
        second_payload = _send_calls(env["cli_state"])[-1]["payload"]
        second_lines = {ln["lineId"]: ln for c in second_payload["clips"] for ln in c["lines"]}
        assert flagged["rowId"] in second_lines
        assert second_lines[flagged["rowId"]].get("thumbJpegBase64")

        # Append a new video to the same trip and let auto-send re-deliver the trip.
        clip2 = _make_video(
            f"{archive}/c2.mp4",
            title="片段_keep-c2",
            sha=_sha("keep-c2"),
            segments=[{"startMs": 0, "endMs": 4000, "visual": "山路拐弯处云海", "shot": "远景", "bestMs": 2000, "by": "ai"}],
            speech=[],
            speech_state="no_voice",
        )
        _add_assets(env["index_path"], [clip2])
        r2 = trip_text_jobs.run_once(env["app"])
        assert r2["action"] == "delivered" and r2["delivery"]["status"] == "sent"
        third_payload = _send_calls(env["cli_state"])[-1]["payload"]
        third_lines = {ln["lineId"]: ln for c in third_payload["clips"] for ln in c["lines"]}
        assert flagged["rowId"] in third_lines
        assert third_lines[flagged["rowId"]].get("thumbJpegBase64")
        assert sum(1 for ln in third_lines.values() if ln.get("thumbJpegBase64")) == 3
    finally:
        _cleanup_env(env)


def test_jobs_status_corrupted_defaults_cache_logs_and_reports_unreadable(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    archive = "2026-12-20_缓存损坏"
    tid = trip_text._trip_id_for(archive)
    env = _make_env(tmp_path, [_ready_video(archive, "c1.mp4", "corrupt-cache")])
    try:
        state_dir = env["state_dir"]
        _, bpath, _ = trip_text_jobs._paths(state_dir)
        bpath.parent.mkdir(parents=True, exist_ok=True)
        bpath.write_text(
            json.dumps(
                {
                    "version": 1,
                    "initialized": True,
                    "updatedAt": "2026-12-20T00:00:00+00:00",
                    "legacyTripIds": [],
                    "legacyFingerprints": [],
                    "lastAutoSend": False,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        # Missing defaults cache still falls back to boundary.lastAutoSend.
        missing_status = trip_text_jobs.jobs_status(env["app"])
        assert missing_status["autoSend"] is False
        assert missing_status["autoSendSource"] == "cached"

        # Corrupted defaults cache logs without path/account, reports unreadable, and never looks disabled.
        cache_dir = state_dir / "trip-text-defaults"
        cache_dir.mkdir(parents=True, exist_ok=True)
        active_file = cache_dir / "active.json"
        active_file.write_text("{not-valid-json", encoding="utf-8")

        caplog.clear()
        with caplog.at_level("WARNING", logger=trip_text_jobs.LOGGER.name):
            status = trip_text_jobs.jobs_status(env["app"])
            board = trip_text_board.list_trips(env["app"])

        assert status["autoSend"] is None
        assert status["autoSendSource"] == "unreadable"
        assert status["autoSendSource"] != "cached"
        assert tid in status["trips"]
        assert status["trips"][tid]["reason"] != "auto_send_disabled"

        assert board["summary"]["autoSend"] is None
        assert board["summary"]["autoSendSource"] == "unreadable"
        assert board["summary"]["autoSendSource"] != "cached"
        trip_row = next(t for t in board["trips"] if t["tripId"] == tid)
        assert trip_row["reason"] != "auto_send_disabled"
        assert trip_row["step"] != "auto_send_disabled"

        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert warnings
        joined = "\n".join(warnings)
        assert "defaults cache unreadable" in joined
        assert str(state_dir) not in joined
        assert "active.json" not in joined
        assert "creator-c8" not in joined
        assert "space-c8" not in joined
        assert "desk.example" not in joined
    finally:
        _cleanup_env(env)


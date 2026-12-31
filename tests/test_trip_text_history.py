"""Tests for trip_text.list summary, trip_text.sent_detail, port show fields, and sourceless withdraw (C9)."""
from __future__ import annotations

import base64
import hashlib
from http.server import ThreadingHTTPServer
import json
import sys
import threading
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
    trip_text,
    trip_text_board,
    trip_text_jobs,
    trip_text_open,
    trip_text_send,
    trip_text_thumb,
)
from studio.desk.sessions import agent_token, issue_session  # noqa: E402
from studio.project_store import ProjectStore  # noqa: E402
from studio.script_sheet import desk_port as dp  # noqa: E402
from studio.server import StudioApplication  # noqa: E402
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


def _write_fake_media(media_root: Path, rel_path: str, payload: bytes = b"fake-video-bytes-01") -> Path:
    dest = media_root / rel_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(payload)
    return dest


def _make_asset(
    media_root: Path,
    rel_path: str,
    *,
    asset_id: str | None = None,
    title: str = "片段一",
    sha: str | None = None,
    segments: list[dict[str, Any]] | None = None,
    speech: list[dict[str, Any]] | None = None,
    speech_state: str = "done",
    captured_at: str = "2026-12-21T09:00:00Z",
    create_file: bool = True,
) -> tuple[dict[str, Any], Path]:
    payload = f"video-data-{rel_path}-{title}".encode("utf-8")
    media_file = media_root / rel_path
    if create_file:
        _write_fake_media(media_root, rel_path, payload)
    file_sha = sha or _sha(rel_path)
    aid = asset_id or ali.stable_asset_id("proj-c9", rel_path)
    entry: dict[str, Any] = {
        "asset_id": aid,
        "title": title,
        "category": "video",
        "card_path": f"cards/{aid}.asset.md",
        "source_project": "proj-c9",
        "source_relative_path": rel_path,
        "source_sha256": file_sha,
        "source_size": len(payload),
        "public_status": "可以",
        "tags": [],
        "uses": [],
        "cuts": [],
        "icloud_copy": None,
        "notes": "",
        "capturedAt": captured_at,
        "place": "",
        "orientation": "横屏",
        "durationMs": 8000,
        "segments": list(segments or []),
        "speech": list(speech or []),
        "locations": [{"path": rel_path, "locationId": "local", "kind": "original"}],
        "usage": {"favorites": [], "added": [], "used": []},
        "speechState": {"sha256": file_sha, "state": speech_state, "at": "2026-12-27T00:00:00+00:00"},
    }
    return entry, media_file


def _make_env(tmp_path: Path, assets: list[dict[str, Any]], *, defaults_override: dict[str, Any] | None = None) -> dict[str, Any]:
    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    state_dir.mkdir(parents=True, exist_ok=True)
    media_root.mkdir(parents=True, exist_ok=True)
    idx_path = state_dir / "asset-library" / ali.INDEX_NAME
    index = ali.empty_index()
    for asset in assets:
        index, _ = ali.upsert_asset(index, asset)
    ali.save_index(idx_path, index)

    cli_script = tmp_path / "fake_c9_cli.py"
    cli_script.write_text(FAKE_DELIVERY_CLI_SOURCE, encoding="utf-8")
    cli_script.chmod(0o755)
    cli_state = tmp_path / "cli_state.json"
    defaults_data = dict(DEFAULT_POLICY)
    if defaults_override:
        defaults_data.update(defaults_override)
    cli_state.write_text(
        json.dumps(
            {
                "calls": [],
                "trips": {},
                "defaultsData": defaults_data,
                "whoamiData": {"user_id": "u-c9", "tenant_id": "t-c9", "service": "https://desk.example"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    store = ProjectStore(state_dir)
    app = StudioApplication(store)
    app.asset_index_path = idx_path
    app.media_root = media_root
    app.planning_command = [sys.executable, str(cli_script), "--state", str(cli_state)]
    dp.clear_footage_caches()
    with trip_text_jobs._WATCHERS_LOCK:
        trip_text_jobs._IDLE_CACHE.pop(state_dir.resolve(), None)
    return {
        "app": app,
        "state_dir": state_dir,
        "media_root": media_root,
        "index_path": idx_path,
        "cli_state": cli_state,
    }


def _start_http(env: dict[str, Any]):
    server = ThreadingHTTPServer(("127.0.0.1", 0), env["app"].handler())
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    env["app"].video_workflow.origin = base
    env["app"].server = server
    server.desk_sessions = issue_session(env["state_dir"], base + "/")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
    _, bs = _raw_http(port, "GET", "/api/bootstrap")
    csrf = bs["csrfToken"]
    web_headers = {"Cookie": cookie_pair, "Origin": base, "X-Content-OS-CSRF": csrf}
    tok = agent_token(env["state_dir"], "helper-bot")
    agent_headers = {
        "X-Desk-Agent": "helper-bot",
        "Authorization": f"Bearer {tok}",
        "X-Content-OS-CSRF": csrf,
    }
    return server, port, web_headers, agent_headers


def _cleanup_http(server: ThreadingHTTPServer, env: dict[str, Any]) -> None:
    server.shutdown()
    server.server_close()
    trip_text_jobs.stop_watcher(env["app"])
    dp.clear_footage_caches()


def test_list_uses_local_status_without_cli_or_full_row_assembly(tmp_path: Path, monkeypatch):
    """trip_text.list makes 0 CLI calls, avoids _assemble_trip, preserves old keys, and adds status + summary."""
    media_root = tmp_path / "media"
    old_archive = "archive/2026-12-05_旧行程"
    new_archive = "archive/2026-12-22_新行程"
    old_asset, _ = _make_asset(
        media_root,
        f"{old_archive}/clip_old.mp4",
        title="旧片段",
        segments=[{"startMs": 0, "endMs": 4000, "visual": "旧画面内容", "shot": "远景", "bestMs": 2000, "by": "ai"}],
        speech=[{"startMs": 0, "endMs": 4000, "text": "旧口播内容", "by": "ai"}],
        captured_at="2026-12-05T08:00:00Z",
    )
    env = _make_env(tmp_path, [old_asset])

    # Startup freezes old_archive as legacy; then add new_archive and deliver with one thumbnail.
    # If this first pass pauses, the next one freezes both trips; fail here with the real reason.
    first = trip_text_jobs.run_once(env["app"])
    assert first["action"] == "checked", first
    new_asset, _ = _make_asset(
        media_root,
        f"{new_archive}/clip_new.mp4",
        title="新片段",
        segments=[{"startMs": 0, "endMs": 4000, "visual": "新画面内容", "shot": "中景", "bestMs": 1500, "by": "ai"}],
        speech=[{"startMs": 500, "endMs": 3500, "text": "新口播内容", "by": "ai"}],
        captured_at="2026-12-22T10:00:00Z",
    )
    idx = ali.load_index(env["index_path"])
    idx, _ = ali.upsert_asset(idx, new_asset)
    ali.save_index(env["index_path"], idx)

    monkeypatch.setattr(
        trip_text_thumb,
        "extract_segment_thumbnail",
        lambda *args, **kwargs: trip_text_thumb.ThumbResult(data=b"\xff\xd8\xff\xd9", reason=None, picked_ms=1500),
    )
    r = trip_text_jobs.run_once(env["app"], force=True)
    assert r["action"] == "delivered", r

    tid_old = trip_text._trip_id_for(old_archive)
    tid_new = trip_text._trip_id_for(new_archive)

    # Guard: list_trips must NEVER invoke CLI or _assemble_trip / _build_clip_rows.
    calls_before = len(_read_cli(env["cli_state"])["calls"])

    def _forbid(*_args, **_kwargs):
        raise AssertionError("trip_text.list must not assemble all trip rows")

    monkeypatch.setattr(trip_text, "_assemble_trip", _forbid)
    monkeypatch.setattr(trip_text, "_build_clip_rows", _forbid)

    listed = trip_text_board.list_trips(env["app"])
    assert len(_read_cli(env["cli_state"])["calls"]) == calls_before

    # Existing keys still present.
    assert listed["latest"] == tid_new
    by_id = {item["tripId"]: item for item in listed["trips"]}
    assert set(by_id) == {tid_new, tid_old}

    new_item = by_id[tid_new]
    for legacy_key in ("tripId", "label", "date", "clips", "unseen", "pickedRows"):
        assert legacy_key in new_item
    assert new_item["clips"] == 1
    assert new_item["unseen"] == 0
    assert new_item["step"] == "sent"
    assert new_item["reason"] == "ok"
    assert new_item["scope"] == "new"
    assert new_item["sent"] is not None
    assert new_item["sent"]["clips"] == 1
    assert new_item["sent"]["lines"] == 2
    assert new_item["sent"]["thumbs"] == 1
    assert new_item["sent"]["at"]

    old_item = by_id[tid_old]
    assert old_item["step"] == "legacy_idle"
    assert old_item["reason"] == "legacy_trip"
    assert old_item["scope"] == "legacy"
    assert old_item["sent"] is None

    summary = listed["summary"]
    assert summary["autoSend"] is True
    assert summary["paused"] is False
    assert summary["pauseReason"] is None
    assert summary["eligibleLegacyCount"] == 1
    assert summary["backfill"]["active"] is False
    assert summary["backfill"]["counts"] == {"sent": 0, "skipped": 0, "retry": 0, "waiting": 0}


def test_sent_detail_shows_planning_version_local_frames_and_rejects_agent(tmp_path: Path, monkeypatch):
    """sent_detail returns desk-stored text even after local edits, uses local frame URLs only, and blocks agents."""
    media_root = tmp_path / "media"
    archive = "archive/2026-12-23_详情测试"
    asset, media_file = _make_asset(
        media_root,
        f"{archive}/clip1.mp4",
        title="清晨湖面",
        segments=[{"startMs": 1000, "endMs": 5000, "visual": "已传画面描述", "shot": "近景", "bestMs": 2400, "by": "ai"}],
        speech=[{"startMs": 1200, "endMs": 4200, "text": "已传口播文字", "by": "ai"}],
    )
    env = _make_env(tmp_path, [asset])
    tid = trip_text._trip_id_for(archive)

    # Pick rows and set people label before sending so Planning Desk stores them.
    initial_view = trip_text.show_trip(env["app"], tid)
    trip_text.mark_rows(
        env["app"],
        tid,
        [{"rowId": r["rowId"], "digest": r["digest"]} for r in initial_view["clips"][0]["rows"]],
        True,
    )
    trip_text.label_trip(env["app"], trip_id=tid, asset_id=asset["asset_id"], version=1, title="片名甲", who="人物甲")
    monkeypatch.setattr(
        trip_text_thumb,
        "extract_segment_thumbnail",
        lambda *args, **kwargs: trip_text_thumb.ThumbResult(data=b"\xff\xd8\xff\xd9", reason=None, picked_ms=2400),
    )
    res = trip_text_send.deliver_trip(env["app"], tid, "manual")
    assert res["status"] == "sent"

    # Inject a remote thumbUrl into fake Planning Desk state to prove we NEVER leak/use remote thumbUrl.
    cli_data = _read_cli(env["cli_state"])
    for ln in cli_data["trips"][tid]["clips"][0]["lines"]:
        ln["thumbUrl"] = "https://desk.example/remote-thumb-must-not-appear.jpg"
    env["cli_state"].write_text(json.dumps(cli_data, ensure_ascii=False), encoding="utf-8")

    # Mutate local index text & local clip label AFTER sending.
    local_view = trip_text.show_trip(env["app"], tid)
    first_row = local_view["clips"][0]["rows"][0]
    trip_text.fix_row(env["app"], tid, first_row["rowId"], first_row["digest"], "本机后来改过的字", is_agent=False)
    trip_text.label_trip(env["app"], trip_id=tid, asset_id=asset["asset_id"], version=1, title="改后的片名", who="人物乙")

    server, port, web, agent = _start_http(env)
    try:
        # Agent caller must be rejected (403 denied), extra params rejected (400).
        st_a, body_a = _raw_http(port, "POST", "/api/desk/run/trip_text.sent_detail", body={"tripId": tid}, headers=agent)
        assert st_a == 403 and body_a["error"]["code"] == "denied"

        st_extra, body_extra = _raw_http(
            port,
            "POST",
            "/api/desk/run/trip_text.sent_detail",
            body={"tripId": tid, "extra": 1},
            headers=web,
        )
        assert st_extra == 400 and body_extra["error"]["code"] == "invalid_parameters"

        # Browser caller sees Planning Desk version (NOT locally edited text/title/people) + local frame URL.
        st_ok, body_ok = _raw_http(port, "POST", "/api/desk/run/trip_text.sent_detail", body={"tripId": tid}, headers=web)
        assert st_ok == 200 and body_ok["ok"] is True, body_ok
        detail = body_ok["data"]
        assert detail["exists"] is True
        assert detail["tripId"] == tid
        assert len(detail["clips"]) == 1
        clip = detail["clips"][0]
        assert clip["displayName"] == "片名甲"
        assert clip["people"] == "人物甲"
        assert clip["sourcePresent"] is True

        lines = clip["lines"]
        assert len(lines) == 2
        vis = next(ln for ln in lines if ln["kind"] == "visual")
        sp = next(ln for ln in lines if ln["kind"] == "speech")
        assert vis["text"] == "已传画面描述"
        assert "本机后来改过的字" not in json.dumps(detail, ensure_ascii=False)
        assert "remote-thumb-must-not-appear" not in json.dumps(detail, ensure_ascii=False)
        assert vis["startMs"] == 1000 and vis["endMs"] == 5000 and vis["shot"] == "近景"
        assert vis["frame"] == trip_text_open._frame_url_at(asset["asset_id"], 1, 2400)
        assert sp["text"] == "已传口播文字"
        assert sp["startMs"] == 1200 and sp["endMs"] == 4200 and sp["shot"] == ""
        assert sp["frame"] == trip_text_open._frame_url_at(asset["asset_id"], 1, 1200)

        # Delete local original file -> detail still returns text, frames become None.
        media_file.unlink()
        st_missing, body_missing = _raw_http(
            port, "POST", "/api/desk/run/trip_text.sent_detail", body={"tripId": tid}, headers=web
        )
        assert st_missing == 200 and body_missing["ok"] is True
        clip_m = body_missing["data"]["clips"][0]
        assert clip_m["sourcePresent"] is False
        assert all(ln["frame"] is None for ln in clip_m["lines"])
        assert {ln["text"] for ln in clip_m["lines"]} == {"已传画面描述", "已传口播文字"}
    finally:
        _cleanup_http(server, env)


def test_sent_detail_distinguishes_offline_unlinked_corrupt_and_withdrawn_and_legacy_port(tmp_path: Path):
    """BE-11: offline, unlinked, bad format (incl. null data), and withdrawn/not-found are strictly distinct."""
    media_root = tmp_path / "media"
    archive = "archive/2026-12-24_错误分类"
    asset, _ = _make_asset(
        media_root,
        f"{archive}/clip1.mp4",
        title="片段甲",
        segments=[{"startMs": 0, "endMs": 3000, "visual": "稳定画面", "shot": "中景", "bestMs": 1000, "by": "ai"}],
    )
    env = _make_env(tmp_path, [asset], defaults_override={"withThumb": False})
    tid = trip_text._trip_id_for(archive)
    assert trip_text_send.deliver_trip(env["app"], tid, "manual")["status"] == "sent"

    # Legacy Planning Desk omitting startMs/endMs/shot/bestMs -> allowed as empty (None / "").
    cli_data = _read_cli(env["cli_state"])
    for ln in cli_data["trips"][tid]["clips"][0]["lines"]:
        for field in ("startMs", "endMs", "shot", "bestMs"):
            ln.pop(field, None)
    env["cli_state"].write_text(json.dumps(cli_data, ensure_ascii=False), encoding="utf-8")
    legacy_detail = trip_text_send.sent_detail(env["app"], tid)
    assert legacy_detail["exists"] is True
    ln0 = legacy_detail["clips"][0]["lines"][0]
    assert ln0["startMs"] is None and ln0["endMs"] is None and ln0["shot"] == "" and ln0["frame"] is None

    # 1. Offline -> 503 upstream_unavailable.
    _update_cli(env["cli_state"], showMode="offline")
    with pytest.raises(trip_text.TripTextError) as exc_off:
        trip_text_send.sent_detail(env["app"], tid)
    assert exc_off.value.status == 503 and exc_off.value.code == "upstream_unavailable"

    # 2. Unlinked -> 409 desk_unlinked.
    _update_cli(env["cli_state"], showMode="unlinked")
    with pytest.raises(trip_text.TripTextError) as exc_unlinked:
        trip_text_send.sent_detail(env["app"], tid)
    assert exc_unlinked.value.status == 409 and exc_unlinked.value.code == "desk_unlinked"

    # 3a. Corrupt JSON -> 502 desk_unreadable (never treated as missing).
    _update_cli(env["cli_state"], showMode="bad_json")
    with pytest.raises(trip_text.TripTextError) as exc_bad:
        trip_text_send.sent_detail(env["app"], tid)
    assert exc_bad.value.status == 502 and exc_bad.value.code == "desk_unreadable"

    # 3b. Missing/null data envelope -> DeskUnreadable (NOT None / not-found!).
    null_cli = tmp_path / "null_data_cli.py"
    null_cli.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "cmd = sys.argv[1:]\n"
        "if cmd == ['--version', '--json']:\n"
        "    print(json.dumps({'name': 'mediapilot', 'version': '0.6.0', 'capabilities': ['footage_text_v1']}))\n"
        "elif cmd[:2] == ['footage', 'show']:\n"
        "    print(json.dumps({'ok': True, 'data': None}))\n"
        "else:\n"
        "    print(json.dumps({'ok': True, 'data': {}}))\n",
        encoding="utf-8",
    )
    null_cli.chmod(0o755)
    null_port = dp.DeskPort([sys.executable, str(null_cli)])
    with pytest.raises(dp.DeskUnreadable) as exc_null_port:
        null_port.footage_show(tid)
    assert exc_null_port.value.code == "invalid_data"
    with pytest.raises(trip_text.TripTextError) as exc_null_detail:
        trip_text_send.sent_detail(env["app"], tid, port=null_port)
    assert exc_null_detail.value.status == 502 and exc_null_detail.value.code == "desk_unreadable"

    # 3c. Explicit withdrawn payload -> returns exists=False.
    wd_cli = tmp_path / "withdrawn_cli.py"
    wd_cli.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "cmd = sys.argv[1:]\n"
        "if cmd == ['--version', '--json']:\n"
        "    print(json.dumps({'name': 'mediapilot', 'version': '0.6.0', 'capabilities': ['footage_text_v1']}))\n"
        "elif cmd[:2] == ['footage', 'show']:\n"
        "    print(json.dumps({'ok': True, 'data': {'state': 'withdrawn'}}))\n"
        "else:\n"
        "    print(json.dumps({'ok': True, 'data': {}}))\n",
        encoding="utf-8",
    )
    wd_cli.chmod(0o755)
    wd_detail = trip_text_send.sent_detail(env["app"], tid, port=dp.DeskPort([sys.executable, str(wd_cli)]))
    assert wd_detail["exists"] is False and wd_detail["clips"] == []

    # 4. Explicit not_found (after removing from fake desk) -> returns exists=False.
    _update_cli(env["cli_state"], showMode="ok", trips={})
    missing_detail = trip_text_send.sent_detail(env["app"], tid)
    assert missing_detail["exists"] is False and missing_detail["clips"] == []


def test_withdraw_succeeds_without_local_source_and_stays_withdrawn_across_restart_and_backfill(tmp_path: Path):
    """Even when local source file and index entry are gone, withdraw succeeds, detail is empty, and restart/backfill never re-send."""
    media_root = tmp_path / "media"
    archive = "archive/2026-12-25_删源撤回"
    asset, media_file = _make_asset(
        media_root,
        f"{archive}/clip1.mp4",
        title="片段甲",
        segments=[{"startMs": 0, "endMs": 4000, "visual": "要撤回的画面", "shot": "远景", "bestMs": 1500, "by": "ai"}],
    )
    env = _make_env(tmp_path, [asset], defaults_override={"withThumb": False})
    tid = trip_text._trip_id_for(archive)

    # First tick freezes as legacy; deliver via manual send.
    trip_text_jobs.run_once(env["app"])
    assert trip_text_send.deliver_trip(env["app"], tid, "manual")["status"] == "sent"

    # Remove BOTH the local media file and the index entry completely.
    media_file.unlink()
    cur_idx = ali.load_index(env["index_path"])
    ali.save_index(env["index_path"], ali._build_index(cur_idx, cur_idx["revision"] + 1, []))

    # List still surfaces the orphan sent trip so the user can inspect/withdraw it.
    listed_before = trip_text_board.list_trips(env["app"])
    assert [t["tripId"] for t in listed_before["trips"]] == [tid]
    assert listed_before["trips"][0]["step"] == "sent"
    assert listed_before["trips"][0]["sent"]["clips"] == 1

    # Detail still readable without local source (frames are None).
    detail_before = trip_text_send.sent_detail(env["app"], tid)
    assert detail_before["exists"] is True
    assert detail_before["clips"][0]["lines"][0]["frame"] is None

    # Withdraw succeeds with no local source and no index entry.
    wd = trip_text_send.withdraw_trip(env["app"], tid)
    assert wd == {"sent": None}

    # Detail is now empty.
    detail_after = trip_text_send.sent_detail(env["app"], tid)
    assert detail_after["exists"] is False and detail_after["clips"] == []

    # Orphan withdrawn trip no longer shows as sent in list.
    listed_after = trip_text_board.list_trips(env["app"])
    assert listed_after["trips"] == []

    # Simulate restart + re-importing the clip back into the index: neither watcher nor backfill may re-send.
    restarted_store = ProjectStore(env["state_dir"])
    restarted_app = StudioApplication(restarted_store)
    restarted_app.asset_index_path = env["index_path"]
    restarted_app.media_root = env["media_root"]
    restarted_app.planning_command = env["app"].planning_command
    dp.clear_footage_caches()
    with trip_text_jobs._WATCHERS_LOCK:
        trip_text_jobs._IDLE_CACHE.pop(env["state_dir"].resolve(), None)

    re_idx = ali.load_index(env["index_path"])
    re_idx, _ = ali.upsert_asset(re_idx, asset)
    ali.save_index(env["index_path"], re_idx)

    sends_before = len(_send_calls(env["cli_state"]))
    trip_text_jobs.run_once(restarted_app, force=True)
    bf = trip_text_jobs.backfill(restarted_app)
    assert tid not in bf["tripIds"]
    trip_text_jobs.run_once(restarted_app, force=True)
    assert len(_send_calls(env["cli_state"])) == sends_before
    assert trip_text_jobs.jobs_status(restarted_app)["trips"][tid]["step"] == "withdrawn"


def test_list_trip_frame_visual_and_unseen_without_reading_media(tmp_path: Path):
    """trip_text.list returns show-compatible frame URL for visual trips and None for unseen trips without media I/O."""
    media_root = tmp_path / "media"
    a_visual, f_visual = _make_asset(
        media_root,
        "archive/2026-12-26_有画面/v1.mp4",
        title="山顶风车",
        segments=[{"startMs": 0, "endMs": 4000, "visual": "风车在山顶慢慢转", "shot": "远景", "bestMs": 2000, "by": "ai"}],
    )
    a_unseen, f_unseen = _make_asset(
        media_root,
        "archive/2026-12-25_没画面/v2.mp4",
        title="还没看图",
        segments=[],
        speech=[],
    )
    env = _make_env(tmp_path, [a_visual, a_unseen], defaults_override={"withThumb": False})
    tid_vis = trip_text._trip_id_for("archive/2026-12-26_有画面")
    tid_unseen = trip_text._trip_id_for("archive/2026-12-25_没画面")

    # Remove actual video files on disk so list_trips proves zero media file reads.
    f_visual.unlink()
    f_unseen.unlink()

    listed = {t["tripId"]: t for t in trip_text_board.list_trips(env["app"])["trips"]}
    shown_vis = trip_text.show_trip(env["app"], tid_vis)
    assert listed[tid_vis]["frame"] == shown_vis["clips"][0]["rows"][0]["frame"]
    assert listed[tid_vis]["frame"] is not None
    assert listed[tid_unseen]["frame"] is None

"""Tests for trip_text.locate (U6), /api/footage/clip?v=, withdraw_trip message, and real-browser open-seconds flow."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from scripts.intake import asset_library_index as ali  # noqa: E402
from scripts.intake import trip_text, trip_text_open, trip_text_send  # noqa: E402
from studio.desk.sessions import agent_token, issue_session  # noqa: E402
from studio.project_store import ProjectStore  # noqa: E402
from studio.server import StudioApplication  # noqa: E402
from tests.test_desk_runtime import _raw_http  # noqa: E402


def _make_mp4(dest: Path, *, color: str = "#3e5c56", size: str = "160x90", duration_s: float = 3.0) -> bool:
    if not shutil.which("ffmpeg"):
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            "ffmpeg", "-y", "-nostdin", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}:d={duration_s}:r=12",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            "-an", str(dest),
        ],
        capture_output=True,
        timeout=30,
    )
    return proc.returncode == 0 and dest.exists()


def _write_dummy_video(path: Path, payload: bytes) -> tuple[str, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return hashlib.sha256(payload).hexdigest(), len(payload)


def _file_sha_size(path: Path) -> tuple[str, int]:
    data = path.read_bytes()
    return hashlib.sha256(data).hexdigest(), len(data)


def _make_asset_entry(
    *,
    asset_id: str,
    title: str,
    rel_path: str,
    sha256: str,
    size: int,
    duration_ms: int | None = 12000,
    location_id: str = "local",
    extra_versions: list[dict[str, Any]] | None = None,
    original_asset_id: str | None = None,
    part: dict[str, Any] | None = None,
    source_project: str = "trip-proj",
) -> dict[str, Any]:
    v_entry = {
        "version": 1,
        "sha256": sha256,
        "size": size,
        "tags": [],
        "facts": "",
        "story": "",
        "fit": "",
        "annotations": [],
        "segments": [],
        "thumbnails": [],
        "locations": [{"locationId": location_id, "kind": "original", "path": rel_path}],
        "processing": [],
        "speech": [],
        "usage": {"favorites": [], "added": [], "used": []},
        "tier": None,
        "tierBy": None,
        "tierReason": None,
        "livePhotoId": None,
        "originalAssetId": original_asset_id,
        "part": part,
    }
    if duration_ms is not None:
        v_entry["durationMs"] = duration_ms
    versions = list(extra_versions) if extra_versions is not None else [v_entry]
    latest = versions[-1]
    entry: dict[str, Any] = {
        "asset_id": asset_id,
        "assetId": asset_id,
        "title": title,
        "category": "video",
        "public_status": "可以",
        "card_path": f"cards/{asset_id}.asset.md",
        "icloud_copy": None,
        "source_project": source_project,
        "source": source_project,
        "source_relative_path": rel_path,
        "source_sha256": latest["sha256"],
        "sha256": latest["sha256"],
        "source_size": latest["size"],
        "version": latest["version"],
        "notes": "",
        "tags": [],
        "uses": [],
        "cuts": [],
        "versions": versions,
    }
    if duration_ms is not None:
        entry["durationMs"] = duration_ms
    if original_asset_id is not None:
        entry["originalAssetId"] = original_asset_id
    if part is not None:
        entry["part"] = part
    return entry


def _write_index(index_path: Path, assets: list[dict[str, Any]]) -> None:
    index_path.parent.mkdir(parents=True, exist_ok=True)
    idx = ali.empty_index()
    for asset in assets:
        idx, _ = ali.upsert_asset(idx, asset)
    ali._write(index_path, idx)


def _write_sent_trip(
    state_dir: Path,
    trip_id: str,
    clips: dict[str, dict[str, str]] | None,
    *,
    sent_at: str = "2026-12-26T10:00:00Z",
    trip_name: str = "12 月 26 日那趟",
) -> Path:
    trip_dir = state_dir / "trip-text"
    trip_dir.mkdir(parents=True, exist_ok=True)
    path = trip_dir / f"{trip_id}.json"
    if clips is None:
        sent_obj = None
    else:
        sent_obj = {
            "at": sent_at,
            "name": trip_name,
            "receipt": {
                "tripId": trip_id,
                "result": "ok",
                "revision": 1,
                "clipCount": len(clips),
                "lineCount": 1,
                "receivedAt": sent_at,
            },
            "clips": clips,
            "rows": {},
        }
    payload = {
        "version": 1,
        "name": trip_name,
        "picks": {},
        "clips": {},
        "edits": {},
        "sent": sent_obj,
        "sending": None,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _start_studio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    project_dir = media_root / "trip-proj"
    for d in (media_root, state_dir, project_dir):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    store = ProjectStore(state_dir)
    store.create_project(title="测试项目", local_workspace=str(project_dir))
    app = StudioApplication(store)
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    app.server = server
    server.desk_sessions = issue_session(state_dir, base + "/")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
    _, bs = _raw_http(port, "GET", "/api/bootstrap")
    csrf = bs["csrfToken"]
    headers = {
        "Cookie": cookie_pair,
        "Origin": base,
        "X-Content-OS-CSRF": csrf,
    }
    tok = agent_token(state_dir, "helper-agent")
    agent_headers = {
        "X-Desk-Agent": "helper-agent",
        "Authorization": f"Bearer {tok}",
        "X-Content-OS-CSRF": csrf,
    }
    return {
        "app": app,
        "server": server,
        "port": port,
        "thread": thread,
        "media_root": media_root,
        "state_dir": state_dir,
        "project_dir": project_dir,
        "cookie": cookie_pair,
        "headers": headers,
        "agent_headers": agent_headers,
    }


def _stop_studio(env: dict[str, Any]) -> None:
    env["server"].shutdown()
    env["server"].server_close()
    env["thread"].join(timeout=3)


def _post_op(env: dict[str, Any], op: str, body: dict[str, Any], *, headers: dict[str, str] | None = None):
    hdrs = env["headers"] if headers is None else headers
    return _raw_http(env["port"], "POST", f"/api/desk/run/{op}", body=body, headers=hdrs)


def test_locate_success_clamping_readonly_and_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = _start_studio(tmp_path, monkeypatch)
    try:
        clip_path = env["project_dir"] / "clip_a.mp4"
        sha, size = _write_dummy_video(clip_path, b"video-bytes-v1-alpha")
        aid = ali.stable_asset_id("trip-proj", "clip_a.mp4")
        _write_index(
            env["app"].asset_index_path,
            [_make_asset_entry(asset_id=aid, title="原文件名", rel_path="clip_a.mp4", sha256=sha, size=size, duration_ms=9000)],
        )
        trip_id = "a" * 16
        state_file = _write_sent_trip(
            env["state_dir"],
            trip_id,
            {f"{aid}:1": {"fingerprint": sha, "sendTitle": "山顶日出", "who": ""}},
        )
        before_bytes = state_file.read_bytes()

        # 1. Normal browser call succeeds, returns sent title and clamped endMs.
        status, body = _post_op(env, "trip_text.locate", {"fingerprint": sha, "startMs": 6000, "endMs": 12000})
        assert status == 200, body
        assert body["ok"] is True
        data = body["data"]
        assert data["title"] == "山顶日出"
        assert data["moved"] is False
        assert data["parts"] == [{
            "assetId": aid,
            "version": 1,
            "frame": f"/api/footage/frame/{'0' * 64}/{aid}?v=1&w=640&ms=6000",
            "startMs": 6000,
            "endMs": 9000,
        }]
        # Must remain strictly read-only.
        assert state_file.read_bytes() == before_bytes
        assert not (env["state_dir"] / "trip-text" / ".locks").exists()

        # 2. Agent token is forbidden (browser-only authorization, TEST-04 没权限).
        agent_status, agent_body = _post_op(
            env,
            "trip_text.locate",
            {"fingerprint": sha, "startMs": 1000, "endMs": 2000},
            headers=env["agent_headers"],
        )
        assert agent_status == 403, agent_body
        assert agent_body["ok"] is False

        # 3. Invalid parameters fail closed.
        st_bad, bad_body = _post_op(env, "trip_text.locate", {"fingerprint": sha, "startMs": 5000, "endMs": 5000})
        assert st_bad == 422, bad_body
        st_upper, _ = _post_op(env, "trip_text.locate", {"fingerprint": sha.upper(), "startMs": 0, "endMs": 1000})
        assert st_upper in (400, 422)

        # 4. startMs >= durationMs -> version_not_found.
        st_past, body_past = _post_op(env, "trip_text.locate", {"fingerprint": sha, "startMs": 9000, "endMs": 10000})
        assert st_past == 404
        assert body_past["error"]["code"] == "version_not_found"
    finally:
        _stop_studio(env)


def test_locate_exact_version_never_upgrades_and_clip_route_honors_v(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = _start_studio(tmp_path, monkeypatch)
    try:
        v1_path = env["project_dir"] / "clip_v1.mp4"
        v2_path = env["project_dir"] / "clip_v2.mp4"
        v1_bytes = b"version-one-exact-bytes"
        v2_bytes = b"version-two-newer-bytes"
        sha1, size1 = _write_dummy_video(v1_path, v1_bytes)
        sha2, size2 = _write_dummy_video(v2_path, v2_bytes)
        aid = ali.stable_asset_id("trip-proj", "clip_v2.mp4")

        v1_obj = {
            "version": 1, "sha256": sha1, "size": size1, "tags": [],
            "facts": "", "story": "", "fit": "", "annotations": [], "segments": [],
            "thumbnails": [], "locations": [{"locationId": "local", "kind": "original", "path": "clip_v1.mp4"}],
            "processing": [], "speech": [], "usage": {"favorites": [], "added": [], "used": []},
            "tier": None, "tierBy": None, "tierReason": None, "livePhotoId": None,
            "originalAssetId": None, "part": None, "durationMs": 15000,
        }
        v2_obj = {
            **v1_obj,
            "version": 2, "sha256": sha2, "size": size2,
            "locations": [{"locationId": "local", "kind": "original", "path": "clip_v2.mp4"}],
        }
        _write_index(
            env["app"].asset_index_path,
            [_make_asset_entry(
                asset_id=aid, title="双版本素材", rel_path="clip_v2.mp4",
                sha256=sha2, size=size2, duration_ms=15000, extra_versions=[v1_obj, v2_obj],
            )],
        )
        _write_sent_trip(
            env["state_dir"],
            "b" * 16,
            {f"{aid}:1": {"fingerprint": sha1, "sendTitle": "第一版片段", "who": ""}},
        )

        # When v1 exists alongside v2, locate returns v1 and /api/footage/clip?v=1 serves v1 bytes.
        status, body = _post_op(env, "trip_text.locate", {"fingerprint": sha1, "startMs": 1000, "endMs": 4000})
        assert status == 200, body
        assert body["data"]["parts"][0]["version"] == 1
        assert body["data"]["moved"] is False

        c_status, c_raw = _raw_http(
            env["port"],
            "GET",
            f"/api/footage/clip/{'0' * 64}/{aid}?v=1",
            headers={"Cookie": env["cookie"]},
        )
        assert c_status == 200
        assert c_raw == v1_bytes

        # Delete v1 while v2 remains -> MUST fail with version_not_found, NEVER upgrade to v2.
        v1_path.unlink()
        st_gone, body_gone = _post_op(env, "trip_text.locate", {"fingerprint": sha1, "startMs": 1000, "endMs": 4000})
        assert st_gone == 404, body_gone
        assert body_gone["error"]["code"] == "version_not_found"
        assert body_gone["error"]["message"] == "这一版的画面找不到了"
    finally:
        _stop_studio(env)


def test_locate_error_states_corrupt_state_and_no_leakage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    env = _start_studio(tmp_path, monkeypatch)
    try:
        secret_name = "secret_private_clip_2026.mp4"
        clip_path = env["project_dir"] / secret_name
        sha, size = _write_dummy_video(clip_path, b"secret-media-payload")
        aid = ali.stable_asset_id("trip-proj", secret_name)

        # 1. Never sent -> clip_not_sent (404), even if file is in index.
        _write_index(
            env["app"].asset_index_path,
            [_make_asset_entry(asset_id=aid, title="私密素材", rel_path=secret_name, sha256=sha, size=size)],
        )
        with caplog.at_level(logging.WARNING):
            st, body = _post_op(env, "trip_text.locate", {"fingerprint": sha, "startMs": 0, "endMs": 2000})
        assert st == 404
        assert body["error"]["code"] == "clip_not_sent"
        assert body["error"]["message"] == "这条没从这台电脑传过，或者已经撤回了"

        # 2. Withdrawn (sent: None) -> clip_not_sent (404).
        trip_id = "c" * 16
        _write_sent_trip(env["state_dir"], trip_id, None)
        st_w, body_w = _post_op(env, "trip_text.locate", {"fingerprint": sha, "startMs": 0, "endMs": 2000})
        assert st_w == 404
        assert body_w["error"]["code"] == "clip_not_sent"

        # 3. Corrupt trip state JSON -> 503 trip_text_unreadable (NEVER clip_not_sent, BE-11).
        bad_file = env["state_dir"] / "trip-text" / f"{'d' * 16}.json"
        bad_file.write_text("{not valid json", encoding="utf-8")
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            st_bad, body_bad = _post_op(env, "trip_text.locate", {"fingerprint": sha, "startMs": 0, "endMs": 2000})
        assert st_bad == 503
        assert body_bad["error"]["code"] == "trip_text_unreadable"
        bad_file.unlink()

        # 4. External drive offline -> 409 drive_offline; after plugging in -> 200.
        ext_dir = tmp_path / "ext-disk"
        ext_file = ext_dir / secret_name
        _write_dummy_video(ext_file, b"secret-media-payload")
        clip_path.unlink()  # evicted from local PC
        _write_index(
            env["app"].asset_index_path,
            [_make_asset_entry(
                asset_id=aid, title="外接盘素材", rel_path=secret_name,
                sha256=sha, size=size, location_id="ext-disk-1",
            )],
        )
        _write_sent_trip(
            env["state_dir"],
            trip_id,
            {f"{aid}:1": {"fingerprint": sha, "sendTitle": "外接盘镜头", "who": ""}},
        )
        st_off, body_off = _post_op(env, "trip_text.locate", {"fingerprint": sha, "startMs": 1000, "endMs": 3000})
        assert st_off == 409, body_off
        assert body_off["error"]["code"] == "drive_offline"
        assert body_off["error"]["message"] == "外接盘没插，插上再看"

        # Plug in drive -> retry succeeds.
        env["app"].archive_roots["ext-disk-1"] = ext_dir
        st_on, body_on = _post_op(env, "trip_text.locate", {"fingerprint": sha, "startMs": 1000, "endMs": 3000})
        assert st_on == 200, body_on
        assert body_on["data"]["title"] == "外接盘镜头"

        # 5. Unreadable asset index -> 503 index_unreadable.
        env["app"].asset_index_path.write_text("{corrupt index", encoding="utf-8")
        st_idx, body_idx = _post_op(env, "trip_text.locate", {"fingerprint": sha, "startMs": 1000, "endMs": 3000})
        assert st_idx == 503, body_idx
        assert body_idx["error"]["code"] == "index_unreadable"
        assert body_idx["error"]["message"] == "素材清单读不出来"

        # No error message or log record may leak filename, path, or full 64-hex fingerprint.
        all_texts = [
            json.dumps(body, ensure_ascii=False),
            json.dumps(body_bad, ensure_ascii=False),
            json.dumps(body_off, ensure_ascii=False),
            json.dumps(body_idx, ensure_ascii=False),
            caplog.text,
        ]
        for txt in all_texts:
            assert secret_name not in txt
            assert str(tmp_path) not in txt
            assert sha not in txt
    finally:
        _stop_studio(env)


def test_locate_skips_corrupt_trip_when_target_in_another_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    env = _start_studio(tmp_path, monkeypatch)
    try:
        clip_path = env["project_dir"] / "good_clip.mp4"
        sha, size = _write_dummy_video(clip_path, b"good-media-payload")
        aid = ali.stable_asset_id("trip-proj", "good_clip.mp4")
        _write_index(
            env["app"].asset_index_path,
            [_make_asset_entry(asset_id=aid, title="好素材", rel_path="good_clip.mp4", sha256=sha, size=size)],
        )

        # Corrupt trip sorts BEFORE good trip so scan hits it first.
        trip_dir = env["state_dir"] / "trip-text"
        trip_dir.mkdir(parents=True, exist_ok=True)
        (trip_dir / f"{'a' * 16}.json").write_text("{not valid json", encoding="utf-8")
        _write_sent_trip(
            env["state_dir"],
            "b" * 16,
            {f"{aid}:1": {"fingerprint": sha, "sendTitle": "另一趟的镜头", "who": ""}},
        )

        # Target is in another valid trip -> opens normally despite earlier corrupt file.
        st_ok, body_ok = _post_op(env, "trip_text.locate", {"fingerprint": sha, "startMs": 1000, "endMs": 3000})
        assert st_ok == 200, body_ok
        assert body_ok["data"]["title"] == "另一趟的镜头"

        # Target is not in any good file while a corrupt file exists -> 503 trip_text_unreadable (BE-11).
        missing_sha = "e" * 64
        st_miss, body_miss = _post_op(
            env, "trip_text.locate", {"fingerprint": missing_sha, "startMs": 0, "endMs": 2000}
        )
        assert st_miss == 503, body_miss
        assert body_miss["error"]["code"] == "trip_text_unreadable"
    finally:
        _stop_studio(env)


def test_locate_split_long_video_single_cross_gap_and_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = _start_studio(tmp_path, monkeypatch)
    try:
        # Original video (file removed after splitting), parts p1 [0, 10000] and p2 [15000, 25000] (gap 10000..15000 dropped).
        orig_sha = "1" * 64
        orig_aid = ali.stable_asset_id("trip-proj", "long_orig.mp4")

        p1_path = env["project_dir"] / "long_p1.mp4"
        p2_path = env["project_dir"] / "long_p2.mp4"
        p1_sha, p1_size = _write_dummy_video(p1_path, b"part-one-video-data")
        p2_sha, p2_size = _write_dummy_video(p2_path, b"part-two-video-data")
        p1_aid = ali.stable_asset_id("trip-proj", "long_p1.mp4")
        p2_aid = ali.stable_asset_id("trip-proj", "long_p2.mp4")

        _write_index(
            env["app"].asset_index_path,
            [
                _make_asset_entry(asset_id=orig_aid, title="长视频原片", rel_path="long_orig.mp4", sha256=orig_sha, size=999, duration_ms=25000),
                _make_asset_entry(
                    asset_id=p1_aid, title="长视频 (第1段)", rel_path="long_p1.mp4", sha256=p1_sha, size=p1_size,
                    duration_ms=10000, original_asset_id=orig_aid, part={"no": 1, "startMs": 0, "endMs": 10000},
                ),
                _make_asset_entry(
                    asset_id=p2_aid, title="长视频 (第2段)", rel_path="long_p2.mp4", sha256=p2_sha, size=p2_size,
                    duration_ms=10000, original_asset_id=orig_aid, part={"no": 2, "startMs": 15000, "endMs": 25000},
                ),
            ],
        )
        _write_sent_trip(
            env["state_dir"],
            "e" * 16,
            {f"{orig_aid}:1": {"fingerprint": orig_sha, "sendTitle": "全程跟拍", "who": ""}},
        )

        # Single part within p1.
        st1, b1 = _post_op(env, "trip_text.locate", {"fingerprint": orig_sha, "startMs": 2000, "endMs": 6000})
        assert st1 == 200, b1
        assert b1["data"]["moved"] is True
        assert b1["data"]["title"] == "全程跟拍"
        assert b1["data"]["parts"] == [{
            "assetId": p1_aid, "version": 1,
            "frame": f"/api/footage/frame/{'0' * 64}/{p1_aid}?v=1&w=640&ms=2000",
            "startMs": 2000, "endMs": 6000,
        }]

        # Cross cutpoint + skipped gap [8000, 18000] -> p1 [8000, 10000] + p2 [0, 3000].
        st2, b2 = _post_op(env, "trip_text.locate", {"fingerprint": orig_sha, "startMs": 8000, "endMs": 18000})
        assert st2 == 200, b2
        assert b2["data"]["moved"] is True
        assert b2["data"]["parts"] == [
            {
                "assetId": p1_aid, "version": 1,
                "frame": f"/api/footage/frame/{'0' * 64}/{p1_aid}?v=1&w=640&ms=8000",
                "startMs": 8000, "endMs": 10000,
            },
            {
                "assetId": p2_aid, "version": 1,
                "frame": f"/api/footage/frame/{'0' * 64}/{p2_aid}?v=1&w=640&ms=0",
                "startMs": 0, "endMs": 3000,
            },
        ]

        # Entirely inside discarded gap [11000, 14000] -> version_not_found.
        st_gap, b_gap = _post_op(env, "trip_text.locate", {"fingerprint": orig_sha, "startMs": 11000, "endMs": 14000})
        assert st_gap == 404, b_gap
        assert b_gap["error"]["code"] == "version_not_found"

        # Original entry removed from index, only parts remain -> still resolved via sent.clips key.
        _write_index(
            env["app"].asset_index_path,
            [
                _make_asset_entry(
                    asset_id=p1_aid, title="长视频 (第1段)", rel_path="long_p1.mp4", sha256=p1_sha, size=p1_size,
                    duration_ms=10000, original_asset_id=orig_aid, part={"no": 1, "startMs": 0, "endMs": 10000},
                ),
            ],
        )
        st_rem, b_rem = _post_op(env, "trip_text.locate", {"fingerprint": orig_sha, "startMs": 1000, "endMs": 3000})
        assert st_rem == 200, b_rem
        assert b_rem["data"]["moved"] is True
        assert b_rem["data"]["parts"][0]["assetId"] == p1_aid
    finally:
        _stop_studio(env)


def test_withdraw_prewrite_error_says_withdraw(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = _start_studio(tmp_path, monkeypatch)
    try:
        trip_id = "f" * 16
        with mock.patch.object(trip_text, "_write_trip_state", side_effect=OSError("disk full")):
            with pytest.raises(trip_text.TripTextError) as exc_info:
                trip_text_send.withdraw_trip(env["app"], trip_id)
        assert exc_info.value.status == 503
        assert exc_info.value.code == "trip_text_unreadable"
        assert exc_info.value.message == "勾选记录写不进去，先没有撤回。"
    finally:
        _stop_studio(env)


_BROWSER_SCRIPT = r"""
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';

const require = createRequire(import.meta.url);
const {chromium} = require(process.env.PLAYWRIGHT_MODULE);
const cfg = JSON.parse(process.env.OPEN_SECONDS_CFG);

const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.VIDEO_RENDER_BROWSER || undefined,
});

try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{
    name: cfg.cookieName,
    value: cfg.cookieValue,
    url: cfg.origin,
    httpOnly: true,
    sameSite: 'Strict',
  }]);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));

  const hashInfo = async () => page.evaluate(() => {
    const p = Object.fromEntries(new URLSearchParams(location.hash.slice(1)));
    return {search: location.search, hash: location.hash, params: p};
  });

  // 1) Valid link opens modal stopped at startMs, no autoplay, plays to endMs <=0.1s, resumes past endMs.
  await page.goto(`${cfg.origin}/?clip=${cfg.mainFp}&from=6000&to=7500`);
  const dlg = page.locator('body > dialog.clipd[open]');
  await dlg.waitFor();
  await page.waitForFunction(() => {
    const img = document.querySelector('body > dialog.clipd[open] .stage .pic img');
    return img && img.complete && img.naturalWidth > 0;
  });
  {
    const loc = await hashInfo();
    assert.equal(loc.search, '', `query should be cleared: ${JSON.stringify(loc)}`);
    assert.equal(loc.params.view, 'library');
    assert.equal(loc.params.clip, undefined, `clip must be stripped from hash: ${JSON.stringify(loc)}`);
    assert.equal(loc.params.from, undefined);
    assert.equal(loc.params.to, undefined);

    assert.equal((await dlg.locator('[data-as="name"]').innerText()).trim(), '山坡日出');
    assert.equal((await dlg.locator('[data-range-badge]').innerText()).trim(), '0:06–0:07');
    assert.equal(await dlg.locator('video').count(), 0, 'must NOT auto-play before clicking play');
    const imgSrc = await dlg.locator('.stage .pic img').getAttribute('src');
    assert.ok(imgSrc && imgSrc.includes('ms=6000') && imgSrc.includes('v=1'), `expected start frame at ms=6000: ${imgSrc}`);
  }

  // Click play -> starts at ~6.0s and auto-stops at 7.5s within 0.1s.
  await dlg.locator('[data-play]').click();
  await page.waitForFunction(() => {
    const v = document.querySelector('body > dialog.clipd[open] video');
    return v && !v.paused && v.currentTime >= 5.8;
  }, {timeout: 10000});
  await page.waitForFunction(() => {
    const v = document.querySelector('body > dialog.clipd[open] video');
    return v && v.paused && v.currentTime >= 7.3;
  }, {timeout: 10000});
  const stoppedAt = await dlg.locator('video').evaluate(v => ({paused: v.paused, t: v.currentTime}));
  assert.equal(stoppedAt.paused, true, 'must pause at endMs');
  assert.ok(Math.abs(stoppedAt.t - 7.5) <= 0.1, `stop accuracy must be <= 0.1s, got ${stoppedAt.t}`);

  // Click play again -> continues past 7.5s without stopping again.
  await dlg.locator('[data-play]').click();
  await page.waitForFunction(() => {
    const v = document.querySelector('body > dialog.clipd[open] video');
    return v && !v.paused && v.currentTime >= 8.1;
  }, {timeout: 10000});

  // Close modal -> ordinary library, reload and back do NOT re-open modal.
  await dlg.locator('[data-close]').click();
  await dlg.waitFor({state: 'detached'});
  await page.reload();
  await page.locator('[data-design-id="library-head"]').waitFor();
  await page.waitForTimeout(300);
  assert.equal(await page.locator('body > dialog.clipd[open]').count(), 0, 'reload must not re-open modal');

  // Navigate away and go back -> must not re-open modal.
  await page.evaluate(() => { location.hash = '#view=home'; });
  await page.waitForFunction(() => new URLSearchParams(location.hash.slice(1)).get('view') === 'home');
  await page.goBack();
  await page.locator('[data-design-id="library-head"]').waitFor();
  await page.waitForTimeout(300);
  assert.equal(await page.locator('body > dialog.clipd[open]').count(), 0, 'back must not re-open modal');

  // 2) Cross-cutpoint two parts play continuously from part 1 into part 2 and stop at part 2 endMs <= 0.1s.
  await page.goto(`${cfg.origin}/?clip=${cfg.splitFp}&from=2200&to=3800`);
  await dlg.waitFor();
  await page.waitForFunction(() => {
    const img = document.querySelector('body > dialog.clipd[open] .stage .pic img');
    return img && img.complete && img.naturalWidth > 0;
  });
  assert.equal((await dlg.locator('[data-range-badge]').innerText()).trim(), '0:02–0:03');
  assert.equal(await dlg.locator('video').count(), 0, 'split clip must not autoplay');
  await dlg.locator('[data-play]').click();
  await page.waitForFunction(p1 => {
    const v = document.querySelector('body > dialog.clipd[open] video');
    return v && v.dataset.partAssetId === p1 && v.currentTime >= 2.0;
  }, cfg.part1Id, {timeout: 10000});
  await page.waitForFunction(p2 => {
    const v = document.querySelector('body > dialog.clipd[open] video');
    return v && v.dataset.partAssetId === p2 && v.paused && v.currentTime >= 0.65;
  }, cfg.part2Id, {timeout: 12000});
  const part2Stop = await dlg.locator('video').evaluate(v => ({
    partId: v.dataset.partAssetId, paused: v.paused, t: v.currentTime,
  }));
  assert.equal(part2Stop.partId, cfg.part2Id);
  assert.equal(part2Stop.paused, true);
  assert.ok(Math.abs(part2Stop.t - 0.8) <= 0.1, `part2 stop accuracy must be <= 0.1s, got ${part2Stop.t}`);
  await dlg.locator('[data-close]').click();
  await dlg.waitFor({state: 'detached'});

  // 3) Error states: never sent, withdrawn, missing file, drive offline + retry, index unreadable.
  // 加载中和出错共用同一个文字元素，要等加载文字换掉再核对结果。
  const waitLocateDone = () => page.waitForFunction(() => {
    const el = document.querySelector('body > dialog.clipd[open] [data-stage-message]');
    return el && el.textContent.trim() && el.textContent.trim() !== '正在找那几秒';
  });
  for (const [label, fp, expectedMsg] of [
    ['not_sent', cfg.unsentFp, '这条没从这台电脑传过，或者已经撤回了'],
    ['withdrawn', cfg.withdrawnFp, '这条没从这台电脑传过，或者已经撤回了'],
    ['missing', cfg.missingFp, '这一版的画面找不到了'],
  ]) {
    await page.goto(`${cfg.origin}/?clip=${fp}&from=0&to=1000`);
    await dlg.waitFor();
    await waitLocateDone();
    assert.equal((await dlg.locator('[data-stage-message]').innerText()).trim(), expectedMsg, label);
    assert.equal(await dlg.locator('[data-stage-retry]').count(), 0, `${label} must not show retry`);
    await dlg.locator('[data-close]').click();
    await dlg.waitFor({state: 'detached'});
  }

  // drive_offline shows exact copy + 再试一次; plugging in drive and clicking retry succeeds.
  await page.goto(`${cfg.origin}/?clip=${cfg.offlineFp}&from=500&to=1500`);
  await dlg.waitFor();
  await dlg.locator('[data-stage-retry]').waitFor();
  assert.equal((await dlg.locator('[data-stage-message]').innerText()).trim(), '外接盘没插，插上再看');
  assert.equal((await dlg.locator('[data-stage-retry]').innerText()).trim(), '再试一次');
  // Trigger server-side drive plug-in via test helper endpoint.
  await fetch(cfg.plugUrl, {method: 'POST'});
  await dlg.locator('[data-stage-retry]').click();
  await page.waitForFunction(() => {
    const img = document.querySelector('body > dialog.clipd[open] .stage .pic img');
    return img && img.complete && img.naturalWidth > 0;
  });
  assert.equal((await dlg.locator('[data-as="name"]').innerText()).trim(), '外接盘镜头');
  await dlg.locator('[data-close]').click();
  await dlg.waitFor({state: 'detached'});

  // index_unreadable -> exact copy.
  await page.route('**/api/desk/run/trip_text.locate', route =>
    route.fulfill({status: 503, json: {ok: false, error: {code: 'index_unreadable', message: '素材清单读不出来'}}})
  );
  await page.goto(`${cfg.origin}/?clip=${cfg.mainFp}&from=0&to=1000`);
  await dlg.waitFor();
  await waitLocateDone();
  assert.equal((await dlg.locator('[data-stage-message]').innerText()).trim(), '素材清单读不出来');
  await dlg.locator('[data-close]').click();
  await dlg.waitFor({state: 'detached'});
  await page.unroute('**/api/desk/run/trip_text.locate');

  // 4) Loading state ("正在找那几秒") + closing mid-flight ignores late stale response.
  let releaseLocate;
  const heldLocate = new Promise(resolve => { releaseLocate = resolve; });
  await page.route('**/api/desk/run/trip_text.locate', async route => {
    await heldLocate;
    await route.continue();
  });
  await page.goto(`${cfg.origin}/?clip=${cfg.mainFp}&from=6000&to=7500`);
  await dlg.waitFor();
  assert.equal((await dlg.locator('[data-stage-message]').innerText()).trim(), '正在找那几秒');
  await dlg.locator('[data-close]').click();
  await dlg.waitFor({state: 'detached'});
  releaseLocate();
  await page.waitForTimeout(300);
  assert.equal(await page.locator('body > dialog.clipd[open]').count(), 0, 'late locate response must not reopen closed modal');
  await page.unroute('**/api/desk/run/trip_text.locate');

  // 5) Malformed / incomplete links fall back to home page without modal or error.
  for (const qs of [
    `?clip=${cfg.mainFp}&from=1000`,
    `?clip=${cfg.mainFp.toUpperCase()}&from=0&to=1000`,
    `?clip=${cfg.mainFp}&from=5000&to=5000`,
    `?clip=${cfg.mainFp}&from=-1&to=1000`,
    `?clip=short&from=0&to=1000`,
  ]) {
    await page.goto(`${cfg.origin}/${qs}`);
    await page.locator('[data-nav="home"][aria-current="page"]').waitFor();
    await page.waitForTimeout(200);
    assert.equal(await page.locator('body > dialog.clipd[open]').count(), 0, `malformed ${qs} must not open modal`);
  }

  assert.deepEqual(errors, [], `unexpected page errors: ${JSON.stringify(errors)}`);
  console.log('PASS U6 open-seconds browser checks');
} finally {
  await browser.close();
}
"""


@pytest.mark.skipif(not os.environ.get("PLAYWRIGHT_MODULE"), reason="需要开发机浏览器")
def test_open_seconds_real_browser_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = _start_studio(tmp_path, monkeypatch)
    plug_server = None
    plug_thread = None
    try:
        main_mp4 = env["project_dir"] / "main_10s.mp4"
        part1_mp4 = env["project_dir"] / "split_p1.mp4"
        part2_mp4 = env["project_dir"] / "split_p2.mp4"
        ext_dir = tmp_path / "ext-drive"
        offline_mp4 = ext_dir / "offline_clip.mp4"
        assert _make_mp4(main_mp4, color="#3e5c56", duration_s=10.0)
        assert _make_mp4(part1_mp4, color="#5c3e56", duration_s=3.0)
        assert _make_mp4(part2_mp4, color="#3e567c", duration_s=3.0)
        assert _make_mp4(offline_mp4, color="#7c563e", duration_s=3.0)

        main_sha, main_size = _file_sha_size(main_mp4)
        p1_sha, p1_size = _file_sha_size(part1_mp4)
        p2_sha, p2_size = _file_sha_size(part2_mp4)
        off_sha, off_size = _file_sha_size(offline_mp4)
        split_sha = "2" * 64
        unsent_sha = "3" * 64
        withdrawn_sha = "4" * 64
        missing_sha = "5" * 64

        main_aid = ali.stable_asset_id("trip-proj", "main_10s.mp4")
        split_aid = ali.stable_asset_id("trip-proj", "split_orig.mp4")
        p1_aid = ali.stable_asset_id("trip-proj", "split_p1.mp4")
        p2_aid = ali.stable_asset_id("trip-proj", "split_p2.mp4")
        off_aid = ali.stable_asset_id("trip-proj", "offline_clip.mp4")
        miss_aid = ali.stable_asset_id("trip-proj", "missing_clip.mp4")

        _write_index(
            env["app"].asset_index_path,
            [
                _make_asset_entry(asset_id=main_aid, title="原片10秒", rel_path="main_10s.mp4", sha256=main_sha, size=main_size, duration_ms=10000),
                _make_asset_entry(asset_id=split_aid, title="长视频原片", rel_path="split_orig.mp4", sha256=split_sha, size=1234, duration_ms=6000),
                _make_asset_entry(
                    asset_id=p1_aid, title="长视频 (第1段)", rel_path="split_p1.mp4", sha256=p1_sha, size=p1_size,
                    duration_ms=3000, original_asset_id=split_aid, part={"no": 1, "startMs": 0, "endMs": 3000},
                ),
                _make_asset_entry(
                    asset_id=p2_aid, title="长视频 (第2段)", rel_path="split_p2.mp4", sha256=p2_sha, size=p2_size,
                    duration_ms=3000, original_asset_id=split_aid, part={"no": 2, "startMs": 3000, "endMs": 6000},
                ),
                _make_asset_entry(
                    asset_id=off_aid, title="外接盘视频", rel_path="offline_clip.mp4", sha256=off_sha, size=off_size,
                    duration_ms=3000, location_id="ext-1",
                ),
                _make_asset_entry(
                    asset_id=miss_aid, title="丢失视频", rel_path="missing_clip.mp4", sha256=missing_sha, size=888,
                    duration_ms=3000,
                ),
            ],
        )

        _write_sent_trip(
            env["state_dir"],
            "1" * 16,
            {
                f"{main_aid}:1": {"fingerprint": main_sha, "sendTitle": "山坡日出", "who": ""},
                f"{split_aid}:1": {"fingerprint": split_sha, "sendTitle": "两段连播", "who": ""},
                f"{off_aid}:1": {"fingerprint": off_sha, "sendTitle": "外接盘镜头", "who": ""},
                f"{miss_aid}:1": {"fingerprint": missing_sha, "sendTitle": "丢了的镜头", "who": ""},
            },
        )
        _write_sent_trip(env["state_dir"], "2" * 16, None)

        # Tiny local helper server so Playwright can trigger plugging in ext-1 mid-test.
        from http.server import BaseHTTPRequestHandler

        class PlugHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                env["app"].archive_roots["ext-1"] = ext_dir
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        plug_server = ThreadingHTTPServer(("127.0.0.1", 0), PlugHandler)
        plug_thread = threading.Thread(target=plug_server.serve_forever, daemon=True)
        plug_thread.start()

        cookie_name, cookie_value = env["cookie"].split("=", 1)
        cfg = {
            "origin": f"http://127.0.0.1:{env['port']}",
            "cookieName": cookie_name,
            "cookieValue": cookie_value,
            "mainFp": main_sha,
            "splitFp": split_sha,
            "part1Id": p1_aid,
            "part2Id": p2_aid,
            "unsentFp": unsent_sha,
            "withdrawnFp": withdrawn_sha,
            "missingFp": missing_sha,
            "offlineFp": off_sha,
            "plugUrl": f"http://127.0.0.1:{plug_server.server_address[1]}/plug",
        }
        proc = subprocess.run(
            ["node", "--input-type=module"],
            cwd=SYSTEM,
            input=_BROWSER_SCRIPT,
            text=True,
            capture_output=True,
            timeout=120,
            env={**os.environ, "OPEN_SECONDS_CFG": json.dumps(cfg)},
        )
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    finally:
        if plug_server is not None:
            plug_server.shutdown()
            plug_server.server_close()
        if plug_thread is not None:
            plug_thread.join(timeout=3)
        _stop_studio(env)


def test_r329_fix10_resolve_version_media_accept_skips_same_size_impostor(tmp_path: Path):
    import hashlib
    from scripts.intake import trip_text_open

    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    (proj_a / "clips").mkdir(parents=True)
    (proj_b / "clips").mkdir(parents=True)

    impostor_bytes = b"X" * 2048
    real_bytes = b"R" * 2048
    impostor_path = proj_a / "clips" / "same.mp4"
    real_path = proj_b / "clips" / "same.mp4"
    impostor_path.write_bytes(impostor_bytes)
    real_path.write_bytes(real_bytes)
    real_sha = hashlib.sha256(real_bytes).hexdigest()

    asset = {
        "asset_id": "a_dup_size",
        "source_sha256": real_sha,
        "source_size": len(real_bytes),
        "source_relative_path": "clips/same.mp4",
    }
    ver_obj = {
        "version": 1,
        "sha256": real_sha,
        "size": len(real_bytes),
        "locations": [{"locationId": "local", "kind": "original", "path": "clips/same.mp4"}],
    }

    def match_real_sha(cand: Path) -> bool:
        return hashlib.sha256(cand.read_bytes()).hexdigest() == real_sha

    app = type("FakeApp", (), {})()
    state, found = trip_text_open._resolve_version_media(
        app,
        asset,
        ver_obj,
        roots_by_name={},
        project_roots=[proj_a, proj_b],
        fallback_roots=[],
        accept=match_real_sha,
    )
    assert state == "ready"
    assert found == real_path.resolve()

    # If only the impostor exists, accept rejects it and result is missing.
    real_path.unlink()
    state_miss, found_miss = trip_text_open._resolve_version_media(
        app,
        asset,
        ver_obj,
        roots_by_name={},
        project_roots=[proj_a, proj_b],
        fallback_roots=[],
        accept=match_real_sha,
    )
    assert state_miss == "missing"
    assert found_miss is None


"""Tests for trip_text.{link,send,withdraw} and trip_text.show sent tracking (U5)."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from scripts.intake import asset_library_index as ali  # noqa: E402
from scripts.intake import trip_text, trip_text_send  # noqa: E402
from studio.desk.sessions import agent_token, issue_session  # noqa: E402
from studio.project_store import ProjectStore  # noqa: E402
from studio.script_sheet import desk_port as dp  # noqa: E402
from studio.server import StudioApplication  # noqa: E402
from tests.test_desk_runtime import _raw_http  # noqa: E402


FAKE_FOOTAGE_CLI_SOURCE = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    """Fake mediapilot CLI implementing --version --json and footage {list,send,show,withdraw}."""
    from __future__ import annotations

    import fcntl
    import json
    import os
    import sys
    import time
    from contextlib import contextmanager
    from pathlib import Path
    from typing import Any

    TOP_KEYS = {"tripId", "title", "clips"}
    CLIP_KEYS = {"fingerprint", "displayName", "durationMs", "orientation", "people", "derivedFrom", "lines"}
    LINE_KEYS = {"lineId", "kind", "startMs", "endMs", "text", "shot", "bestMs", "authoredBy", "contentDigest"}
    ORIENTATIONS = {None, "横屏", "竖屏", "方形"}


    @contextmanager
    def _lock(state_path: Path):
        lock_path = state_path.with_suffix(state_path.suffix + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


    def _read(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))


    def _write(path: Path, data: dict[str, Any]) -> None:
        tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)


    def _emit(obj: dict[str, Any], rc: int = 0) -> int:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
        sys.stdout.flush()
        return rc


    def _err(code: str, say: str, retry: str | None, rc: int) -> int:
        return _emit({"ok": False, "error": {"code": code, "say": say, "retry": retry}, "next": []}, rc)


    def _sleep_timeout(state: dict[str, Any]) -> None:
        pid_file = state.get("pidFile")
        if pid_file:
            Path(pid_file).write_text(str(os.getpid()), encoding="utf-8")
        time.sleep(float(state.get("sleepSeconds", 5.0)))


    def _validate_send_payload(payload: Any) -> str | None:
        if not isinstance(payload, dict) or set(payload.keys()) != TOP_KEYS:
            return "参数字段不齐全或包含多余字段"
        if not isinstance(payload["tripId"], str) or not payload["tripId"]:
            return "缺少趟号"
        if not isinstance(payload["title"], str) or not payload["title"].strip():
            return "缺少标题"
        clips = payload["clips"]
        if not isinstance(clips, list) or not clips:
            return "没有可传的视频"
        for clip in clips:
            if not isinstance(clip, dict) or set(clip.keys()) != CLIP_KEYS:
                return "视频字段不齐全或包含多余字段"
            if not isinstance(clip["fingerprint"], str) or len(clip["fingerprint"]) != 64:
                return "视频指纹不合法"
            if not isinstance(clip["displayName"], str) or not clip["displayName"]:
                return "视频名字不能为空"
            if clip["durationMs"] is not None and (type(clip["durationMs"]) is not int or clip["durationMs"] <= 0):
                return "视频时长不合法"
            if clip["orientation"] not in ORIENTATIONS:
                return "横竖方向不合法"
            if clip["people"] is not None and not isinstance(clip["people"], str):
                return "人物字段不合法"
            if clip["derivedFrom"] is not None and (not isinstance(clip["derivedFrom"], str) or len(clip["derivedFrom"]) != 64):
                return "来源指纹不合法"
            lines = clip["lines"]
            if not isinstance(lines, list) or not lines:
                return "视频没有可传的文字行"
            for line in lines:
                if not isinstance(line, dict) or set(line.keys()) != LINE_KEYS:
                    return "文字行字段不齐全或包含多余字段"
                if line["kind"] not in ("visual", "speech"):
                    return "行类型不合法"
                if line["authoredBy"] not in ("human", "ai"):
                    return "来源标记不合法"
                if line["kind"] == "speech" and (line["shot"] != "" or line["bestMs"] is not None):
                    return "说话行不能带景别或最清楚时间"
        return None


    def _store_trip(state: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        tid = payload["tripId"]
        prev = state.setdefault("trips", {}).get(tid)
        received_at = state.get("receivedAt", "2026-12-26T16:40:00+08:00")
        if prev is None:
            result = "created"
            revision = 1
        elif prev.get("payload") == payload:
            result = "unchanged"
            revision = int(prev["revision"])
        else:
            result = "replaced"
            revision = int(prev["revision"]) + 1
        line_count = sum(len(c["lines"]) for c in payload["clips"])
        receipt = {
            "tripId": tid,
            "result": result,
            "revision": revision,
            "clipCount": len(payload["clips"]),
            "lineCount": line_count,
            "retiredClips": int(state.get("retiredClips", 0)),
            "arrivedRetired": int(state.get("arrivedRetired", 0)),
            "receivedAt": received_at,
        }
        state["trips"][tid] = {
            "tripId": tid,
            "title": payload["title"],
            "clips": payload["clips"],
            "revision": revision,
            "receivedAt": received_at,
            "receipt": receipt,
            "payload": payload,
        }
        return receipt


    def _mode_error(mode: str, state: dict[str, Any]) -> int | None:
        if mode == "ok":
            return None
        if mode == "unlinked":
            return _err("unauthenticated", "还没登录策划台", "login", 3)
        if mode == "studio_required":
            return _err("footage_studio_required", "请先在策划台打开制作台连接", "login", 3)
        if mode == "offline":
            return _err("retry_later", "策划台连不上，稍后再试", "later", 5)
        if mode == "rate_limited":
            return _err("too_many_requests", "操作太频繁，稍后再试", "later", 5)
        if mode == "unsupported":
            return _err("unsupported_operation", "策划台服务端还不认识这个操作", None, 2)
        if mode == "refused_other_computer":
            return _err("footage_other_computer", "这一趟已在另一台电脑传过，请先在策划台确认", None, 2)
        if mode == "refused_too_large":
            return _err("footage_too_large", "这一趟字数太多，请分批传", None, 2)
        if mode == "refused_upload_gone":
            return _err("footage_upload_gone", "这一趟刚在策划台被清掉，请刷新后再传", None, 2)
        if mode == "refused_invalid_arguments":
            return _err("invalid_arguments", "这一趟里的格式策划台认不出来", None, 2)
        if mode == "server_error":
            return _err("internal_error", "策划台内部出错", None, 1)
        if mode == "bad_json":
            sys.stdout.write("{broken json\\n")
            sys.stdout.flush()
            return 0
        if mode == "timeout":
            _sleep_timeout(state)
            return _emit({"ok": True, "data": {}}, 0)
        return _err("unknown_mode", f"未知模式 {mode}", None, 2)


    def main() -> int:
        argv = sys.argv[1:]
        if len(argv) < 2 or argv[0] != "--state":
            sys.stderr.write("missing --state\\n")
            return 2
        state_path = Path(argv[1])
        cmd = argv[2:]

        with _lock(state_path):
            state = _read(state_path)
            call_rec: dict[str, Any] = {"argv": list(cmd)}
            state.setdefault("calls", []).append(call_rec)
            _write(state_path, state)

        if cmd == ["--version", "--json"]:
            vmode = state.get("versionMode", "ok")
            if vmode == "timeout":
                _sleep_timeout(state)
                return 0
            if vmode == "old_text":
                sys.stdout.write("mediapilot 0.4.2\\n")
                return 0
            if vmode == "bad_flag":
                sys.stderr.write("error: unrecognized arguments: --json\\n")
                return 2
            if vmode == "no_cap":
                return _emit({"name": "mediapilot", "version": "0.5.0", "capabilities": []}, 0)
            return _emit({"name": "mediapilot", "version": "0.5.0", "capabilities": ["footage_text_v1"]}, 0)

        if cmd == ["footage", "list", "--json"]:
            delay = float(state.get("listDelay", 0.0))
            if delay > 0:
                time.sleep(delay)
            with _lock(state_path):
                state = _read(state_path)
            rc = _mode_error(state.get("listMode", "ok"), state)
            if rc is not None:
                return rc
            trips = [{"tripId": tid, "title": t["title"]} for tid, t in state.get("trips", {}).items()]
            return _emit({"ok": True, "data": {"trips": trips}}, 0)

        if cmd[:3] == ["footage", "send", "--json"] and "--input" in cmd:
            raw_in = sys.stdin.read()
            payload = json.loads(raw_in) if raw_in.strip() else {}
            with _lock(state_path):
                state = _read(state_path)
                state["calls"][-1]["payload"] = payload
                _write(state_path, state)
            send_delay = float(state.get("sendDelay", 0.0))
            if send_delay > 0:
                time.sleep(send_delay)
            with _lock(state_path):
                state = _read(state_path)
            smode = state.get("sendMode", "ok")
            if smode == "timeout_landed":
                bad = _validate_send_payload(payload)
                if bad:
                    return _err("invalid_arguments", bad, None, 2)
                with _lock(state_path):
                    state = _read(state_path)
                    _store_trip(state, payload)
                    _write(state_path, state)
                _sleep_timeout(state)
                return 0
            if smode == "timeout_unlanded":
                _sleep_timeout(state)
                return 0
            rc = _mode_error(smode, state)
            if rc is not None:
                return rc
            bad = _validate_send_payload(payload)
            if bad:
                return _err("invalid_arguments", bad, None, 2)
            with _lock(state_path):
                state = _read(state_path)
                receipt = _store_trip(state, payload)
                _write(state_path, state)
            return _emit({"ok": True, "data": {"state": "done", "receipt": receipt}}, 0)

        if len(cmd) == 4 and cmd[0] == "footage" and cmd[1] == "show" and cmd[3] == "--json":
            tid = cmd[2]
            with _lock(state_path):
                state = _read(state_path)
            rc = _mode_error(state.get("showMode", "ok"), state)
            if rc is not None:
                return rc
            trip = state.get("trips", {}).get(tid)
            if trip is None:
                return _err("trip_not_found", "策划台里没有这一趟", None, 2)
            out = {k: v for k, v in trip.items() if k != "payload"}
            return _emit({"ok": True, "data": out}, 0)

        if len(cmd) == 4 and cmd[0] == "footage" and cmd[1] == "withdraw" and cmd[3] == "--json":
            tid = cmd[2]
            with _lock(state_path):
                state = _read(state_path)
            withdraw_delay = float(state.get("withdrawDelay", 0.0))
            if withdraw_delay > 0:
                time.sleep(withdraw_delay)
            with _lock(state_path):
                state = _read(state_path)
            wmode = state.get("withdrawMode", "ok")
            if wmode == "timeout_withdrawn":
                with _lock(state_path):
                    state = _read(state_path)
                    state.setdefault("trips", {}).pop(tid, None)
                    _write(state_path, state)
                _sleep_timeout(state)
                return 0
            if wmode == "timeout_still_there":
                _sleep_timeout(state)
                return 0
            if wmode == "not_found":
                with _lock(state_path):
                    state = _read(state_path)
                    state.setdefault("trips", {}).pop(tid, None)
                    _write(state_path, state)
                return _err("trip_not_found", "没有这一趟", None, 2)
            rc = _mode_error(wmode, state)
            if rc is not None:
                return rc
            with _lock(state_path):
                state = _read(state_path)
                existed = state.setdefault("trips", {}).pop(tid, None) is not None
                _write(state_path, state)
            return _emit({"ok": True, "data": {"state": "done", "alreadyWithdrawn": not existed}}, 0)

        sys.stderr.write(f"unrecognized arguments: {' '.join(cmd)}\\n")
        return 2


    if __name__ == "__main__":
        raise SystemExit(main())
    '''
)


def make_fake_footage_cli(
    base_dir: Path,
    *,
    script_name: str = "fake_mediapilot.py",
    **state_overrides: Any,
) -> tuple[list[str], Path, Path]:
    base_dir.mkdir(parents=True, exist_ok=True)
    script_path = base_dir / script_name
    script_path.write_text(FAKE_FOOTAGE_CLI_SOURCE, encoding="utf-8")
    state_path = base_dir / "fake_footage_state.json"
    state: dict[str, Any] = {
        "versionMode": "ok",
        "listMode": "ok",
        "sendMode": "ok",
        "showMode": "ok",
        "withdrawMode": "ok",
        "listDelay": 0.0,
        "sendDelay": 0.0,
        "withdrawDelay": 0.0,
        "sleepSeconds": 5.0,
        "pidFile": None,
        "receivedAt": "2026-12-26T16:40:00+08:00",
        "retiredClips": 0,
        "arrivedRetired": 0,
        "trips": {},
        "calls": [],
    }
    state.update(state_overrides)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return [sys.executable, str(script_path), "--state", str(state_path)], state_path, script_path


def update_fake_cli_state(state_path: Path, **updates: Any) -> dict[str, Any]:
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state.update(updates)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return state


def read_fake_cli_state(state_path: Path) -> dict[str, Any]:
    return json.loads(state_path.read_text(encoding="utf-8"))


def _sha(tag: str) -> str:
    return hashlib.sha256(tag.encode("utf-8")).hexdigest()


def _make_asset(
    rel_path: str,
    *,
    title: str,
    sha: str,
    captured_at: str = "2026-12-20T09:00:00Z",
    place: str = "",
    orientation: str = "横屏",
    duration_ms: int | None = 15000,
    public_status: str = "可以",
    segments: list[dict[str, Any]] | None = None,
    speech: list[dict[str, Any]] | None = None,
    original_asset_id: str | None = None,
    part: dict[str, Any] | None = None,
) -> dict[str, Any]:
    asset_id = ali.stable_asset_id("proj-send-test", rel_path)
    entry: dict[str, Any] = {
        "asset_id": asset_id,
        "title": title,
        "category": "video",
        "card_path": f"cards/{asset_id}.asset.md",
        "source_project": "proj-send-test",
        "source_relative_path": rel_path,
        "source_sha256": sha,
        "source_size": 2048,
        "public_status": public_status,
        "tags": [],
        "uses": [],
        "cuts": [],
        "icloud_copy": None,
        "notes": "",
        "capturedAt": captured_at,
        "place": place,
        "orientation": orientation,
        "durationMs": duration_ms,
        "segments": list(segments or []),
        "speech": list(speech or []),
        "locations": [{"path": rel_path, "locationId": "local", "kind": "original"}],
        "usage": {"favorites": [], "added": [], "used": []},
    }
    if original_asset_id:
        entry["originalAssetId"] = original_asset_id
    if part:
        entry["part"] = part
    return entry


def _build_env(tmp_path: Path, assets: list[dict[str, Any]], **cli_overrides: Any):
    dp.clear_footage_caches()
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    idx_path = state_dir / "asset-library" / ali.INDEX_NAME
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    index = ali.empty_index()
    for a in assets:
        index, _ = ali.upsert_asset(index, a)
    ali.save_index(idx_path, index)

    cli_cmd, cli_state, cli_script = make_fake_footage_cli(tmp_path / "fake_cli", **cli_overrides)
    store = ProjectStore(state_dir)
    app = StudioApplication(store)
    app.asset_index_path = idx_path
    app.planning_command = cli_cmd

    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    app.video_workflow.origin = base
    app.server = server
    server.desk_sessions = issue_session(state_dir, base + "/")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
    _, bs = _raw_http(port, "GET", "/api/bootstrap")
    csrf = bs["csrfToken"]
    web_headers = {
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
        "web": web_headers,
        "agent": agent_headers,
        "state_dir": state_dir,
        "index_path": idx_path,
        "cli_state": cli_state,
        "cli_script": cli_script,
    }


def _close_env(env: dict[str, Any]) -> None:
    env["server"].shutdown()
    env["server"].server_close()
    dp.clear_footage_caches()


def _post(env: dict[str, Any], headers: dict[str, str], op: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return _raw_http(env["port"], "POST", f"/api/desk/run/{op}", body=body, headers=headers)


def _send_payload_from_show(show_data: dict[str, Any]) -> dict[str, Any]:
    name = (show_data.get("name") or "").strip() or trip_text._default_trip_title(show_data["trip"]["date"])
    clips = []
    for clip in show_data["clips"]:
        picked = [r for r in clip["rows"] if r["picked"]]
        if not picked:
            continue
        clips.append({
            "assetId": clip["assetId"],
            "version": clip["version"],
            "sendTitle": clip["sendTitle"],
            "who": clip["who"],
            "rows": [{"rowId": r["rowId"], "digest": r["digest"]} for r in picked],
        })
    return {"tripId": show_data["trip"]["tripId"], "name": name, "clips": clips}


def test_real_authorization_link_send_withdraw(tmp_path: Path):
    """TEST-04: real browser vs agent authorization on trip_text.{link,send,withdraw}."""
    sha1 = _sha("auth-v1")
    assets = [
        _make_asset(
            "archive/2026-12-20_清晨/clip_01.mp4",
            title="2026-12-20_清晨起跑",
            sha=sha1,
            segments=[{"startMs": 0, "endMs": 4000, "visual": "清晨跑道热身", "shot": "远景", "bestMs": 2000, "by": "ai"}],
        )
    ]
    env = _build_env(tmp_path, assets)
    try:
        # Both browser and agent may call read-only trip_text.link.
        st_b, body_b = _post(env, env["web"], "trip_text.link", {})
        assert st_b == 200 and body_b["data"] == {"state": "ready"}
        st_a, body_a = _post(env, env["agent"], "trip_text.link", {})
        assert st_a == 200 and body_a["data"] == {"state": "ready"}

        tid = trip_text._trip_id_for("archive/2026-12-20_清晨")
        _, show = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        row0 = show["data"]["clips"][0]["rows"][0]
        st_m, _ = _post(env, env["web"], "trip_text.mark", {"tripId": tid, "rows": [{"rowId": row0["rowId"], "digest": row0["digest"]}], "on": True})
        assert st_m == 200
        _, show2 = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        payload = _send_payload_from_show(show2["data"])

        # Agent MUST be rejected by real authorization check on send and withdraw.
        st_as, body_as = _post(env, env["agent"], "trip_text.send", payload)
        assert st_as == 403 and body_as["error"]["code"] == "denied"
        st_aw, body_aw = _post(env, env["agent"], "trip_text.withdraw", {"tripId": tid})
        assert st_aw == 403 and body_aw["error"]["code"] == "denied"
        # Fake CLI must not have received send or withdraw.
        calls = read_fake_cli_state(env["cli_state"])["calls"]
        assert not any(c["argv"][:2] == ["footage", "send"] for c in calls)
        assert not any(c["argv"][:2] == ["footage", "withdraw"] for c in calls)

        # Browser succeeds on send and withdraw.
        st_s, body_s = _post(env, env["web"], "trip_text.send", payload)
        assert st_s == 200
        assert body_s["data"]["sent"]["rows"] == 1
        assert body_s["data"]["sent"]["clips"] == 1
        assert body_s["data"]["sent"]["at"] == "2026-12-26T16:40:00+08:00"
        assert body_s["data"]["sent"]["gone"] == 0
        assert body_s["data"]["sent"]["labelsChanged"] is False

        st_w, body_w = _post(env, env["web"], "trip_text.withdraw", {"tripId": tid})
        assert st_w == 200 and body_w["data"] == {"sent": None}
    finally:
        _close_env(env)


def test_seen_equals_sent_every_mismatch_returns_content_changed_without_calling_cli(tmp_path: Path):
    """Any mismatch in name, clip sendTitle/who/count/order, or row rowId/digest/count/order -> 409 content_changed."""
    sha1, sha2 = _sha("cmp-v1"), _sha("cmp-v2")
    a1 = _make_asset(
        "archive/2026-12-20_操场/v1.mp4",
        title="2026-12-20_第一条",
        sha=sha1,
        captured_at="2026-12-20T09:00:00Z",
        segments=[
            {"startMs": 0, "endMs": 3000, "visual": "起跑线前准备", "shot": "近景", "bestMs": 1000, "by": "ai"},
            {"startMs": 3000, "endMs": 6000, "visual": "加速冲出弯道", "shot": "中景", "bestMs": 4500, "by": "ai"},
        ],
    )
    a2 = _make_asset(
        "archive/2026-12-20_操场/v2.mp4",
        title="2026-12-20_第二条",
        sha=sha2,
        captured_at="2026-12-20T09:05:00Z",
        segments=[
            {"startMs": 0, "endMs": 4000, "visual": "终点线后拉伸", "shot": "远景", "bestMs": 2000, "by": "ai"},
        ],
    )
    assets = [a1, a2]
    env = _build_env(tmp_path, assets)
    try:
        tid = trip_text._trip_id_for("archive/2026-12-20_操场")

        # Empty picks + empty clips -> 422 nothing_to_send, no CLI call.
        st_empty, body_empty = _post(env, env["web"], "trip_text.send", {"tripId": tid, "name": "12 月 20 日那趟", "clips": []})
        assert st_empty == 422 and body_empty["error"]["code"] == "nothing_to_send"

        _, show = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        all_rows = [{"rowId": r["rowId"], "digest": r["digest"]} for c in show["data"]["clips"] for r in c["rows"]]
        _post(env, env["web"], "trip_text.mark", {"tripId": tid, "rows": all_rows, "on": True})
        _post(env, env["web"], "trip_text.label", {"tripId": tid, "name": "周末训练"})
        _post(env, env["web"], "trip_text.label", {"tripId": tid, "assetId": a1["asset_id"], "version": 1, "who": "我"})
        _, show2 = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        good = _send_payload_from_show(show2["data"])

        # 1. Wrong trip name
        m1 = {**good, "name": "旧名字"}
        # 2. Wrong clip sendTitle
        m2 = {**good, "clips": [{**good["clips"][0], "sendTitle": "改坏的名字"}, good["clips"][1]]}
        # 3. Wrong clip who
        m3 = {**good, "clips": [{**good["clips"][0], "who": "朋友"}, good["clips"][1]]}
        # 4. Wrong clip order
        m4 = {**good, "clips": [good["clips"][1], good["clips"][0]]}
        # 5. Wrong clip count (missing clip)
        m5 = {**good, "clips": [good["clips"][0]]}
        # 6. Wrong row order
        m6 = {**good, "clips": [{**good["clips"][0], "rows": list(reversed(good["clips"][0]["rows"]))}, good["clips"][1]]}
        # 7. Wrong row count
        m7 = {**good, "clips": [{**good["clips"][0], "rows": [good["clips"][0]["rows"][0]]}, good["clips"][1]]}
        # 8. Wrong row digest
        m8 = {**good, "clips": [{**good["clips"][0], "rows": [{**good["clips"][0]["rows"][0], "digest": "f" * 32}, good["clips"][0]["rows"][1]]}, good["clips"][1]]}
        # 9. Wrong rowId
        m9 = {**good, "clips": [{**good["clips"][0], "rows": [{**good["clips"][0]["rows"][0], "rowId": "e" * 32}, good["clips"][0]["rows"][1]]}, good["clips"][1]]}

        for idx, bad_payload in enumerate((m1, m2, m3, m4, m5, m6, m7, m8, m9), 1):
            st, body = _post(env, env["web"], "trip_text.send", bad_payload)
            assert st == 409 and body["error"]["code"] == "content_changed", f"case {idx}: {st} {body}"

        # No CLI send was ever invoked!
        calls = read_fake_cli_state(env["cli_state"])["calls"]
        assert not any(c["argv"][:2] == ["footage", "send"] for c in calls)
    finally:
        _close_env(env)


def test_no_leakage_strict_payload_derived_from_and_safe_logs(tmp_path: Path, caplog):
    """Payload never leaks filename, path, archiveDir, or place; derivedFrom resolves repaired/split and warns cleanly if missing."""
    orig_repaired_sha = _sha("orig-repaired")
    repaired_sha = _sha("repaired-clip")
    orig_long_sha = _sha("orig-long-video")
    part_sha = _sha("split-part-1")
    orphan_part_sha = _sha("orphan-part")

    secret_place = "秘密测试地点XYZ"
    secret_dir = "archive/2026-12-20_秘密归档目录ABC"
    secret_filename = "SECRET_FILENAME_9988.mp4"

    orig_rep = _make_asset(
        f"{secret_dir}/old_{secret_filename}",
        title="旧片",
        sha=orig_repaired_sha,
        place=secret_place,
    )
    repaired_asset = _make_asset(
        f"{secret_dir}/{secret_filename}",
        title=f"2026-12-20_{secret_place}_修好画面",
        sha=repaired_sha,
        captured_at="2026-12-20T09:00:00Z",
        place=secret_place,
        orientation="portrait",
        duration_ms=12300,
        original_asset_id=orig_rep["asset_id"],
        segments=[
            {"startMs": 1000, "endMs": 5000, "visual": "单人跑过终点", "shot": "近景", "bestMs": 3200, "by": "human"},
        ],
        speech=[
            {"startMs": 6000, "endMs": 8000, "text": "刚才节奏挺稳", "by": "ai"},
        ],
    )
    orig_long = _make_asset(
        f"{secret_dir}/long_raw.mp4",
        title="长原片",
        sha=orig_long_sha,
        place=secret_place,
    )
    part_asset = _make_asset(
        f"{secret_dir}/part1.mp4",
        title="2026-12-20_第一小段",
        sha=part_sha,
        captured_at="2026-12-20T09:05:00Z",
        place=secret_place,
        orientation="unknown_orient",
        duration_ms=None,
        original_asset_id=orig_long["asset_id"],
        part={"no": 1, "sourceAssetId": orig_long["asset_id"], "startMs": 0, "endMs": 8000},
        segments=[
            {"startMs": 0, "endMs": 4000, "visual": "小段热身", "shot": "远景", "bestMs": None, "by": "ai"},
        ],
    )
    missing_parent_id = ali.stable_asset_id("proj-send-test", f"{secret_dir}/missing_parent.mp4")
    orphan_asset = _make_asset(
        f"{secret_dir}/orphan_part.mp4",
        title="2026-12-20_私密标题绝不入日志",
        sha=orphan_part_sha,
        captured_at="2026-12-20T09:10:00Z",
        place=secret_place,
        duration_ms=0,
        original_asset_id=missing_parent_id,
        part={"no": 2, "sourceAssetId": missing_parent_id, "startMs": 8000, "endMs": 16000},
        segments=[
            {"startMs": 0, "endMs": 4000, "visual": "绝密正文绝不入日志", "shot": "", "bestMs": None, "by": "ai"},
        ],
    )
    assets = [orig_rep, repaired_asset, orig_long, part_asset, orphan_asset]
    env = _build_env(tmp_path, assets)
    try:
        tid = trip_text._trip_id_for(secret_dir)
        _, show = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        all_rows = [{"rowId": r["rowId"], "digest": r["digest"]} for c in show["data"]["clips"] for r in c["rows"]]
        _post(env, env["web"], "trip_text.mark", {"tripId": tid, "rows": all_rows, "on": True})
        _post(env, env["web"], "trip_text.label", {"tripId": tid, "name": "绝密趟名不入日志"})
        _post(env, env["web"], "trip_text.label", {"tripId": tid, "assetId": repaired_asset["asset_id"], "version": 1, "who": "我"})
        _, show2 = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        req = _send_payload_from_show(show2["data"])

        with caplog.at_level(logging.DEBUG, logger="intake.trip_text_send"):
            st, body = _post(env, env["web"], "trip_text.send", req)
        assert st == 200, body

        calls = read_fake_cli_state(env["cli_state"])["calls"]
        send_call = next(c for c in calls if c["argv"][:2] == ["footage", "send"])
        sent_payload = send_call["payload"]
        serialized = json.dumps(sent_payload, ensure_ascii=False)

        # Zero leakage of filenames, paths, archiveDir, place, or internal assetId!
        for forbidden in (secret_place, secret_dir, secret_filename, "part1.mp4", repaired_asset["asset_id"], "archiveDir", "fileName", "place"):
            assert forbidden not in serialized, f"leaked {forbidden!r} in CLI payload"
        # Argv never contains title or text!
        joined_argv = " ".join(send_call["argv"])
        assert "绝密趟名" not in joined_argv and "单人跑过终点" not in joined_argv

        # Exact schema + derivedFrom + orientation/durationMs/authoredBy/shot/bestMs checks.
        c_rep, c_part, c_orphan = sent_payload["clips"]
        assert c_rep["fingerprint"] == repaired_sha
        assert c_rep["derivedFrom"] == orig_repaired_sha
        assert c_rep["orientation"] == "竖屏"
        assert c_rep["durationMs"] == 12300
        assert c_rep["people"] == "我"
        assert c_rep["lines"][0]["authoredBy"] == "human"
        assert c_rep["lines"][0]["shot"] == "近景"
        assert c_rep["lines"][0]["bestMs"] == 3200
        assert c_rep["lines"][1]["kind"] == "speech"
        assert c_rep["lines"][1]["authoredBy"] == "ai"
        assert c_rep["lines"][1]["shot"] == ""
        assert c_rep["lines"][1]["bestMs"] is None

        assert c_part["fingerprint"] == part_sha
        assert c_part["derivedFrom"] == orig_long_sha
        assert c_part["orientation"] is None
        assert c_part["durationMs"] is None
        assert c_part["people"] is None

        assert c_orphan["fingerprint"] == orphan_part_sha
        assert c_orphan["derivedFrom"] is None
        assert c_orphan["durationMs"] is None

        # Warning logged for missing derivedFrom parent, WITHOUT any title, text, or trip name!
        log_blob = "\n".join(rec.getMessage() for rec in caplog.records)
        assert "derivedFrom" in log_blob
        for secret_text in ("私密标题绝不入日志", "绝密正文绝不入日志", "绝密趟名不入日志", "单人跑过终点"):
            assert secret_text not in log_blob
    finally:
        _close_env(env)


def test_sent_record_diff_gone_private_and_labels_changed(tmp_path: Path):
    """After send: show computes per-row sent (yes/changed/no), labelsChanged, and gone when a sent clip becomes 先别公开."""
    sha1, sha2 = _sha("diff-v1"), _sha("diff-v2")
    d1 = _make_asset(
        "archive/2026-12-20_海边/v1.mp4",
        title="2026-12-20_海浪",
        sha=sha1,
        captured_at="2026-12-20T10:00:00Z",
        segments=[
            {"startMs": 0, "endMs": 4000, "visual": "浪花打在礁石上", "shot": "远景", "bestMs": 2000, "by": "ai"},
            {"startMs": 4000, "endMs": 8000, "visual": "海风吹动长发", "shot": "近景", "bestMs": 6000, "by": "ai"},
        ],
    )
    d2 = _make_asset(
        "archive/2026-12-20_海边/v2.mp4",
        title="2026-12-20_沙滩",
        sha=sha2,
        captured_at="2026-12-20T10:05:00Z",
        segments=[
            {"startMs": 0, "endMs": 5000, "visual": "脚印留在湿沙上", "shot": "中景", "bestMs": 2500, "by": "ai"},
            {"startMs": 5000, "endMs": 9000, "visual": "夕阳照亮海面", "shot": "远景", "bestMs": 7000, "by": "ai"},
        ],
    )
    assets = [d1, d2]
    env = _build_env(tmp_path, assets)
    try:
        tid = trip_text._trip_id_for("archive/2026-12-20_海边")
        _, s0 = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        assert s0["data"]["sent"] is None
        r1a, r1b = s0["data"]["clips"][0]["rows"]
        r2a, r2b = s0["data"]["clips"][1]["rows"]

        # Pick r1a, r2a, r2b (leave r1b unpicked) and send.
        _post(env, env["web"], "trip_text.mark", {"tripId": tid, "rows": [
            {"rowId": r1a["rowId"], "digest": r1a["digest"]},
            {"rowId": r2a["rowId"], "digest": r2a["digest"]},
            {"rowId": r2b["rowId"], "digest": r2b["digest"]},
        ], "on": True})
        _, s1 = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        st_send, send_body = _post(env, env["web"], "trip_text.send", _send_payload_from_show(s1["data"]))
        assert st_send == 200
        assert send_body["data"]["sent"] == {
            "rows": 3, "clips": 2, "at": "2026-12-26T16:40:00+08:00", "gone": 0, "labelsChanged": False,
        }

        # State file saved sent record with 0600 permissions, and show does NOT call footage show!
        calls_before = len(read_fake_cli_state(env["cli_state"])["calls"])
        _, s2 = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        calls_after = len(read_fake_cli_state(env["cli_state"])["calls"])
        assert calls_after == calls_before
        assert s2["data"]["clips"][0]["rows"][0]["sent"] == "yes"
        assert s2["data"]["clips"][0]["rows"][1]["sent"] == "no"
        state_file = env["state_dir"] / "trip-text" / f"{tid}.json"
        assert (state_file.stat().st_mode & 0o777) == 0o600
        raw_state = json.loads(state_file.read_text(encoding="utf-8"))
        assert raw_state["sent"]["receipt"]["result"] == "created"

        # Edit r1a -> row.sent becomes "changed".
        _post(env, env["web"], "trip_text.fix", {
            "tripId": tid, "rowId": r1a["rowId"], "digest": r1a["digest"], "text": "白浪打在黑礁石上",
        })
        _, s3 = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        assert s3["data"]["clips"][0]["rows"][0]["sent"] == "changed"
        assert s3["data"]["sent"]["labelsChanged"] is False

        # Rename clip 1 -> labelsChanged becomes True.
        _post(env, env["web"], "trip_text.label", {"tripId": tid, "assetId": d1["asset_id"], "version": 1, "title": "礁石海浪"})
        _, s4 = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        assert s4["data"]["sent"]["labelsChanged"] is True

        # Mark clip 2 as 先别公开 in index -> its 2 sent rows count in gone=2!
        idx = ali.load_index(env["index_path"])
        target = next(a for a in idx["assets"] if a["asset_id"] == d2["asset_id"])
        updated = {**target, "public_status": "先别公开"}
        if isinstance(updated.get("versions"), list):
            updated["versions"] = [{**v, "public_status": "先别公开"} for v in updated["versions"]]
        idx, _ = ali.upsert_asset(idx, updated)
        ali.save_index(env["index_path"], idx)
        _, s5 = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        assert s5["data"]["sent"]["gone"] == 2
        assert s5["data"]["hidden"]["private"] == 1

        # Re-send updated trip (result="replaced") -> gone resets to 0, labelsChanged resets to False.
        st_send2, send_body2 = _post(env, env["web"], "trip_text.send", _send_payload_from_show(s5["data"]))
        assert st_send2 == 200
        assert send_body2["data"]["sent"]["gone"] == 0
        assert send_body2["data"]["sent"]["labelsChanged"] is False
        assert send_body2["data"]["sent"]["rows"] == 1

        # Re-send identical content -> result="unchanged" also succeeds!
        _, s6 = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        st_send3, _ = _post(env, env["web"], "trip_text.send", _send_payload_from_show(s6["data"]))
        assert st_send3 == 200
        raw_state3 = json.loads(state_file.read_text(encoding="utf-8"))
        assert raw_state3["sent"]["receipt"]["result"] == "unchanged"
    finally:
        _close_env(env)


def test_local_write_failure_tells_user_and_backfills_via_footage_show_on_next_open(tmp_path: Path, monkeypatch):
    """Pre-write failure aborts before CLI; post-CLI write failure leaves `sending` on disk and reconciles on next open."""
    sha1 = _sha("backfill-v1")
    assets = [
        _make_asset(
            "archive/2026-12-20_山顶/v1.mp4",
            title="2026-12-20_山顶日出",
            sha=sha1,
            segments=[{"startMs": 0, "endMs": 5000, "visual": "太阳从云海升起", "shot": "远景", "bestMs": 2500, "by": "ai"}],
        )
    ]
    env = _build_env(tmp_path, assets)
    try:
        tid = trip_text._trip_id_for("archive/2026-12-20_山顶")
        _, s0 = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        r0 = s0["data"]["clips"][0]["rows"][0]
        _post(env, env["web"], "trip_text.mark", {"tripId": tid, "rows": [{"rowId": r0["rowId"], "digest": r0["digest"]}], "on": True})
        _, s1 = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        req = _send_payload_from_show(s1["data"])

        orig_write = trip_text._write_trip_state

        # A. Pre-write `sending` fails -> MUST NOT call CLI, return 503 "勾选记录写不进去，先没有传".
        def fail_always(*args, **kwargs):
            raise trip_text.TripTextError(503, "trip_text_unreadable", "磁盘写入失败")

        monkeypatch.setattr(trip_text, "_write_trip_state", fail_always)
        st_pre, body_pre = _post(env, env["web"], "trip_text.send", req)
        assert st_pre == 503 and body_pre["error"]["code"] == "trip_text_unreadable"
        assert "勾选记录写不进去，先没有传" in body_pre["error"]["message"]
        assert not any(c["argv"][:2] == ["footage", "send"] for c in read_fake_cli_state(env["cli_state"])["calls"])

        # B. Pre-write succeeds (`sending` persisted), CLI succeeds, post-write `sent` fails ->
        #    returns 503 "传上去了，这台电脑没记住" and keeps `sending` on disk.
        write_calls = [0]

        def fail_on_second(*args, **kwargs):
            write_calls[0] += 1
            if write_calls[0] >= 2:
                raise trip_text.TripTextError(503, "trip_text_unreadable", "磁盘写入失败")
            return orig_write(*args, **kwargs)

        monkeypatch.setattr(trip_text, "_write_trip_state", fail_on_second)
        st, body = _post(env, env["web"], "trip_text.send", req)
        assert st == 503 and body["error"]["code"] == "trip_text_unreadable"
        assert "传上去了，这台电脑没记住" in body["error"]["message"]
        assert tid in read_fake_cli_state(env["cli_state"])["trips"]
        raw_after_fail = json.loads((env["state_dir"] / "trip-text" / f"{tid}.json").read_text(encoding="utf-8"))
        assert raw_after_fail["sending"] is not None and raw_after_fail["sending"]["op"] == "send"
        assert raw_after_fail["sent"] is None

        # C. Restore local write, wipe all in-memory caches, and open the trip ->
        #    reads persisted `sending`, calls `footage show` ONCE, backfills `sent`, clears `sending`.
        monkeypatch.setattr(trip_text, "_write_trip_state", orig_write)
        dp.clear_footage_caches()
        st_show, show_body = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        assert st_show == 200
        assert show_body["data"]["sent"] is not None
        assert show_body["data"]["sent"]["rows"] == 1
        assert show_body["data"]["sent"]["at"] == "2026-12-26T16:40:00+08:00"
        assert show_body["data"]["clips"][0]["rows"][0]["sent"] == "yes"
        raw_reconciled = json.loads((env["state_dir"] / "trip-text" / f"{tid}.json").read_text(encoding="utf-8"))
        assert raw_reconciled["sending"] is None

        show_calls = [c for c in read_fake_cli_state(env["cli_state"])["calls"] if c["argv"][:2] == ["footage", "show"]]
        assert len(show_calls) == 1

        # Subsequent open reads from local record and does NOT call `footage show` again.
        st_show2, show_body2 = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        assert st_show2 == 200 and show_body2["data"]["sent"]["rows"] == 1
        show_calls2 = [c for c in read_fake_cli_state(env["cli_state"])["calls"] if c["argv"][:2] == ["footage", "show"]]
        assert len(show_calls2) == 1
    finally:
        _close_env(env)


def test_kill_mid_send_new_app_reconciles_and_offline_show_capped_8s(tmp_path: Path):
    """Kill worker mid-CLI -> brand-new StudioApplication reconciles from persisted `sending`; offline show <= 8s + 60s cooldown."""
    dp.clear_footage_caches()
    sha1 = _sha("crash-v1")
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    idx_path = state_dir / "asset-library" / ali.INDEX_NAME
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    index = ali.empty_index()
    asset = _make_asset(
        "archive/2026-12-20_山谷/v1.mp4",
        title="2026-12-20_山谷晨雾",
        sha=sha1,
        segments=[{"startMs": 0, "endMs": 5000, "visual": "晨雾从山谷漫上来", "shot": "远景", "bestMs": 2500, "by": "ai"}],
    )
    index, _ = ali.upsert_asset(index, asset)
    ali.save_index(idx_path, index)

    pid_file = tmp_path / "cli_mid.pid"
    cli_cmd, cli_state, _ = make_fake_footage_cli(
        tmp_path / "fake_cli",
        sendMode="timeout_landed",
        sleepSeconds=30.0,
        pidFile=str(pid_file),
    )

    # Mark one row using an initial app.
    app0 = StudioApplication(ProjectStore(state_dir))
    app0.asset_index_path = idx_path
    app0.planning_command = cli_cmd
    tid = trip_text._trip_id_for("archive/2026-12-20_山谷")
    s0 = trip_text_send.show_trip(app0, tid)
    r0 = s0["clips"][0]["rows"][0]
    trip_text.mark_rows(app0, tid, [{"rowId": r0["rowId"], "digest": r0["digest"]}], True)
    s1 = trip_text_send.show_trip(app0, tid)
    req = _send_payload_from_show(s1)

    # Spawn a separate process that runs send_trip, then SIGKILL it mid-CLI!
    worker_code = textwrap.dedent(
        f"""\
        import json, sys
        from pathlib import Path
        sys.path.insert(0, {str(SYSTEM)!r})
        sys.path.insert(0, {str(SCRIPTS)!r})
        from studio.project_store import ProjectStore
        from studio.server import StudioApplication
        from scripts.intake import trip_text_send
        app = StudioApplication(ProjectStore(Path({str(state_dir)!r})))
        app.asset_index_path = Path({str(idx_path)!r})
        app.planning_command = {cli_cmd!r}
        req = {req!r}
        trip_text_send.send_trip(app, req["tripId"], req["name"], req["clips"])
        """
    )
    worker = subprocess.Popen(
        [sys.executable, "-c", worker_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # Wait until fake CLI has stored the trip and written its pidFile (meaning `sending` is persisted).
        deadline = time.monotonic() + 10.0
        while not pid_file.exists() and time.monotonic() < deadline:
            assert worker.poll() is None, f"worker exited early: {worker.stderr.read()}"
            time.sleep(0.05)
        assert pid_file.exists(), "fake CLI did not reach mid-send state"
        cli_pid = int(pid_file.read_text(encoding="utf-8").strip())
        # Kill the Studio worker process mid-flight!
        os.kill(worker.pid, signal.SIGKILL)
        worker.wait(timeout=5)
        # Clean up the orphaned fake CLI process too.
        try:
            os.kill(cli_pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=5)

    # Confirm disk state has persisted `sending` and no `sent`.
    state_file = state_dir / "trip-text" / f"{tid}.json"
    raw_mid = json.loads(state_file.read_text(encoding="utf-8"))
    assert raw_mid["sending"] is not None and raw_mid["sending"]["op"] == "send"
    assert raw_mid["sent"] is None

    # Open a brand-new StudioApplication (fresh caches) -> show reconciles via `footage show`!
    dp.clear_footage_caches()
    app_new = StudioApplication(ProjectStore(state_dir))
    app_new.asset_index_path = idx_path
    app_new.planning_command = cli_cmd
    reconciled = trip_text_send.show_trip(app_new, tid)
    assert reconciled["sent"] is not None
    assert reconciled["sent"]["rows"] == 1
    assert reconciled["clips"][0]["rows"][0]["sent"] == "yes"
    raw_done = json.loads(state_file.read_text(encoding="utf-8"))
    assert raw_done["sending"] is None

    # Now simulate offline / hanging Planning Desk with a persisted `sending` marker:
    # must wait at most 8s, still return normal trip content, and skip reconcile within 60s cooldown!
    raw_done["sending"] = {"op": "send", "at": "2026-12-26T18:00:00+08:00"}
    state_file.write_text(json.dumps(raw_done, ensure_ascii=False, indent=2), encoding="utf-8")
    update_fake_cli_state(cli_state, showMode="timeout", sleepSeconds=30.0)
    dp.clear_footage_caches()
    app_offline = StudioApplication(ProjectStore(state_dir))
    app_offline.asset_index_path = idx_path
    app_offline.planning_command = cli_cmd

    t0 = time.monotonic()
    shown_off = trip_text_send.show_trip(app_offline, tid)
    elapsed_first = time.monotonic() - t0
    assert elapsed_first < 10.0, f"reconcile exceeded 8s budget: {elapsed_first:.2f}s"
    assert len(shown_off["clips"]) == 1
    assert shown_off["clips"][0]["rows"][0]["text"] == "晨雾从山谷漫上来"
    # Still persisted on disk since reconcile failed.
    assert json.loads(state_file.read_text(encoding="utf-8"))["sending"] is not None

    # Second open immediately hits 60s cooldown -> fast (< 1s) and zero new `footage show` calls!
    show_count_before = sum(1 for c in read_fake_cli_state(cli_state)["calls"] if c["argv"][:2] == ["footage", "show"])
    t1 = time.monotonic()
    shown_off2 = trip_text_send.show_trip(app_offline, tid)
    elapsed_second = time.monotonic() - t1
    show_count_after = sum(1 for c in read_fake_cli_state(cli_state)["calls"] if c["argv"][:2] == ["footage", "show"])
    assert elapsed_second < 1.0
    assert show_count_after == show_count_before
    assert len(shown_off2["clips"]) == 1
    dp.clear_footage_caches()


def test_concurrent_same_trip_refused_different_trips_allowed(tmp_path: Path):
    """Only one send/withdraw per trip at a time (409 desk_refused); different trips run concurrently."""
    sha1, sha2 = _sha("conc-a"), _sha("conc-b")
    assets = [
        _make_asset(
            "archive/2026-12-20_趟甲/v1.mp4",
            title="2026-12-20_甲片",
            sha=sha1,
            segments=[{"startMs": 0, "endMs": 4000, "visual": "甲趟画面", "shot": "远景", "bestMs": 2000, "by": "ai"}],
        ),
        _make_asset(
            "archive/2026-12-21_趟乙/v2.mp4",
            title="2026-12-21_乙片",
            sha=sha2,
            captured_at="2026-12-21T09:00:00Z",
            segments=[{"startMs": 0, "endMs": 4000, "visual": "乙趟画面", "shot": "近景", "bestMs": 2000, "by": "ai"}],
        ),
    ]
    env = _build_env(tmp_path, assets, sendDelay=0.8, withdrawDelay=0.8)
    try:
        tid_a = trip_text._trip_id_for("archive/2026-12-20_趟甲")
        tid_b = trip_text._trip_id_for("archive/2026-12-21_趟乙")
        for tid in (tid_a, tid_b):
            _, s = _post(env, env["web"], "trip_text.show", {"tripId": tid})
            r = s["data"]["clips"][0]["rows"][0]
            _post(env, env["web"], "trip_text.mark", {"tripId": tid, "rows": [{"rowId": r["rowId"], "digest": r["digest"]}], "on": True})
        _, sa = _post(env, env["web"], "trip_text.show", {"tripId": tid_a})
        _, sb = _post(env, env["web"], "trip_text.show", {"tripId": tid_b})
        req_a = _send_payload_from_show(sa["data"])
        req_b = _send_payload_from_show(sb["data"])

        # Start slow send on trip A in background thread.
        res_a: list[tuple[int, dict[str, Any]]] = []
        t_a = threading.Thread(target=lambda: res_a.append(_post(env, env["web"], "trip_text.send", req_a)))
        t_a.start()
        deadline = time.monotonic() + 5.0
        while dp.active_footage_op(env["state_dir"], tid_a) != "send" and time.monotonic() < deadline:
            time.sleep(0.02)
        assert dp.active_footage_op(env["state_dir"], tid_a) == "send"

        # Same trip A: duplicate send AND withdraw are refused with 409 desk_refused.
        st_dup, body_dup = _post(env, env["web"], "trip_text.send", req_a)
        assert st_dup == 409 and body_dup["error"]["code"] == "desk_refused"
        assert "正在传，等这一次传完" in body_dup["error"]["message"]

        st_wd, body_wd = _post(env, env["web"], "trip_text.withdraw", {"tripId": tid_a})
        assert st_wd == 409 and body_wd["error"]["code"] == "desk_refused"
        assert "正在传，等这一次传完" in body_wd["error"]["message"]

        # show on trip A while sending does NOT trigger `footage show` reconcile.
        st_sa, _ = _post(env, env["web"], "trip_text.show", {"tripId": tid_a})
        assert st_sa == 200
        assert not any(c["argv"][:2] == ["footage", "show"] for c in read_fake_cli_state(env["cli_state"])["calls"])

        # Different trip B succeeds concurrently!
        update_fake_cli_state(env["cli_state"], sendDelay=0.0)
        st_b, body_b = _post(env, env["web"], "trip_text.send", req_b)
        assert st_b == 200 and body_b["data"]["sent"]["rows"] == 1

        t_a.join(timeout=10)
        assert res_a and res_a[0][0] == 200

        # Now start slow withdraw on trip A -> second withdraw and send get "正在撤回，等这一次撤完".
        res_wa: list[tuple[int, dict[str, Any]]] = []
        t_wa = threading.Thread(target=lambda: res_wa.append(_post(env, env["web"], "trip_text.withdraw", {"tripId": tid_a})))
        t_wa.start()
        deadline2 = time.monotonic() + 5.0
        while dp.active_footage_op(env["state_dir"], tid_a) != "withdraw" and time.monotonic() < deadline2:
            time.sleep(0.02)
        assert dp.active_footage_op(env["state_dir"], tid_a) == "withdraw"

        st_wdup, body_wdup = _post(env, env["web"], "trip_text.withdraw", {"tripId": tid_a})
        assert st_wdup == 409 and body_wdup["error"]["code"] == "desk_refused"
        assert "正在撤回，等这一次撤完" in body_wdup["error"]["message"]

        st_sw, body_sw = _post(env, env["web"], "trip_text.send", req_a)
        assert st_sw == 409 and body_sw["error"]["code"] == "desk_refused"
        assert "正在撤回，等这一次撤完" in body_sw["error"]["message"]

        t_wa.join(timeout=10)
        assert res_wa and res_wa[0][0] == 200
    finally:
        _close_env(env)


def test_timeout_checks_footage_show_and_all_error_mappings(tmp_path: Path, monkeypatch):
    """Timeout checks footage show (match -> success, mismatch/absent -> 502 send_unsure); definite errors clear sending."""
    sha1 = _sha("err-v1")
    assets = [
        _make_asset(
            "archive/2026-12-20_夜跑/v1.mp4",
            title="2026-12-20_夜跑灯影",
            sha=sha1,
            segments=[{"startMs": 0, "endMs": 4000, "visual": "路灯下匀速奔跑", "shot": "中景", "bestMs": 2000, "by": "ai"}],
        )
    ]
    env = _build_env(tmp_path, assets, sleepSeconds=5.0)
    try:
        tid = trip_text._trip_id_for("archive/2026-12-20_夜跑")
        state_file = env["state_dir"] / "trip-text" / f"{tid}.json"
        _, s0 = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        r0 = s0["data"]["clips"][0]["rows"][0]
        _post(env, env["web"], "trip_text.mark", {"tripId": tid, "rows": [{"rowId": r0["rowId"], "digest": r0["digest"]}], "on": True})
        _, s1 = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        req = _send_payload_from_show(s1["data"])

        # Fast timeout override for testing timeout branches without waiting 110s.
        monkeypatch.setattr(dp, "FOOTAGE_SEND_TIMEOUT_SECONDS", 0.5)
        monkeypatch.setattr(dp, "FOOTAGE_WITHDRAW_TIMEOUT_SECONDS", 0.5)

        # 1. Timeout where data did NOT land -> footage show sees nothing -> 502 send_unsure, `sending` kept on disk.
        update_fake_cli_state(env["cli_state"], sendMode="timeout_unlanded")
        st_tu, body_tu = _post(env, env["web"], "trip_text.send", req)
        assert st_tu == 502 and body_tu["error"]["code"] == "send_unsure"
        assert "不确定传完没有，再传一次不会重复" in body_tu["error"]["message"]
        assert json.loads(state_file.read_text(encoding="utf-8"))["sending"] is not None
        # Next open reconciles via footage show -> sees not on server -> clears `sending`, `sent` stays None.
        _, s_after_tu = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        assert s_after_tu["data"]["sent"] is None
        assert json.loads(state_file.read_text(encoding="utf-8"))["sending"] is None

        # 2. Timeout where data DID land -> footage show matches payload -> 200 success, `sent` saved, `sending` cleared!
        update_fake_cli_state(env["cli_state"], sendMode="timeout_landed")
        st_tl, body_tl = _post(env, env["web"], "trip_text.send", req)
        assert st_tl == 200 and body_tl["data"]["sent"]["rows"] == 1
        assert json.loads(state_file.read_text(encoding="utf-8"))["sending"] is None
        _, s_after_tl = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        assert s_after_tl["data"]["sent"]["rows"] == 1

        # 3. Error mapping table on send: definite errors clear `sending`, unsure errors keep `sending`.
        cases = [
            ("unsupported", 409, "desk_unsupported", None, True),
            ("unlinked", 409, "desk_unlinked", None, True),
            ("studio_required", 409, "desk_unlinked", None, True),
            ("offline", 503, "upstream_unavailable", None, True),
            ("rate_limited", 503, "upstream_unavailable", None, True),
            ("refused_other_computer", 409, "desk_refused", "这一趟已在另一台电脑传过，请先在策划台确认", True),
            ("refused_too_large", 409, "desk_refused", "这一趟字数太多，请分批传", True),
            ("refused_upload_gone", 409, "desk_refused", "这一趟刚在策划台被清掉，请刷新后再传", True),
            ("refused_invalid_arguments", 409, "desk_refused", "这一趟里的格式策划台认不出来", True),
            ("server_error", 502, "send_failed", None, True),
            ("bad_json", 502, "send_unsure", "不确定传完没有，再传一次不会重复。", False),
        ]
        for mode, exp_status, exp_code, exp_msg, clears_sending in cases:
            update_fake_cli_state(env["cli_state"], sendMode=mode)
            st_e, body_e = _post(env, env["web"], "trip_text.send", req)
            assert st_e == exp_status and body_e["error"]["code"] == exp_code, f"mode={mode}: {st_e} {body_e}"
            if exp_msg is not None:
                assert body_e["error"]["message"] == exp_msg
            raw_st = json.loads(state_file.read_text(encoding="utf-8"))
            if clears_sending:
                assert raw_st["sending"] is None, f"mode={mode} should clear sending"
            else:
                assert raw_st["sending"] is not None, f"mode={mode} should keep sending"

        # 4. Withdraw when server returns not_found -> still clears local sent & sending and succeeds!
        update_fake_cli_state(env["cli_state"], sendMode="ok", withdrawMode="not_found")
        st_wnf, body_wnf = _post(env, env["web"], "trip_text.withdraw", {"tripId": tid})
        assert st_wnf == 200 and body_wnf["data"] == {"sent": None}
        assert json.loads(state_file.read_text(encoding="utf-8"))["sending"] is None
        _, s_after_wnf = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        assert s_after_wnf["data"]["sent"] is None
        assert s_after_wnf["data"]["clips"][0]["rows"][0]["picked"] is True

        # 5. Withdraw when alreadyWithdrawn=True -> succeeds!
        update_fake_cli_state(env["cli_state"], withdrawMode="ok")
        st_wa, body_wa = _post(env, env["web"], "trip_text.withdraw", {"tripId": tid})
        assert st_wa == 200 and body_wa["data"] == {"sent": None}

        # 6. Withdraw timeout: still on server -> 502 send_unsure + keeps sending; gone on server -> 200 success.
        _post(env, env["web"], "trip_text.send", req)
        update_fake_cli_state(env["cli_state"], withdrawMode="timeout_still_there")
        st_wt1, body_wt1 = _post(env, env["web"], "trip_text.withdraw", {"tripId": tid})
        assert st_wt1 == 502 and body_wt1["error"]["code"] == "send_unsure"
        assert "不确定撤掉没有，再撤一次就行" in body_wt1["error"]["message"]
        assert json.loads(state_file.read_text(encoding="utf-8"))["sending"] is not None
        _, s_still = _post(env, env["web"], "trip_text.show", {"tripId": tid})
        assert s_still["data"]["sent"] is not None

        update_fake_cli_state(env["cli_state"], withdrawMode="timeout_withdrawn")
        st_wt2, body_wt2 = _post(env, env["web"], "trip_text.withdraw", {"tripId": tid})
        assert st_wt2 == 200 and body_wt2["data"] == {"sent": None}
        assert json.loads(state_file.read_text(encoding="utf-8"))["sending"] is None
    finally:
        _close_env(env)

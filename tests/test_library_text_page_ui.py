"""UI and real-Studio Playwright tests for the footage auto-send subpage (Pho_R35)."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from scripts.intake import asset_library_index as ali  # noqa: E402
from scripts.intake import trip_text, trip_text_board, trip_text_jobs  # noqa: E402
from studio.desk.sessions import issue_session  # noqa: E402
from studio.project_store import ProjectStore  # noqa: E402
from studio.script_sheet import desk_port as dp  # noqa: E402
from studio.server import StudioApplication  # noqa: E402
from tests.test_desk_connect import FAKE_CONNECT_CLI_SOURCE, _write_binding  # noqa: E402
from tests.test_desk_runtime import _raw_http  # noqa: E402
from tests.test_trip_text_delivery import (  # noqa: E402
    DEFAULT_POLICY,
    FAKE_DELIVERY_CLI_SOURCE,
    _read_cli,
    _update_cli,
)


def _make_mp4(dest: Path, *, color: str = "#3e5c56", size: str = "320x180", duration_s: float = 12.0) -> bool:
    if not shutil.which("ffmpeg"):
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            "ffmpeg", "-y", "-nostdin", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}:d={duration_s}:r=8",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            "-an", str(dest),
        ],
        capture_output=True,
        timeout=30,
    )
    return proc.returncode == 0 and dest.exists()


def _sha_and_size(path: Path) -> tuple[str, int]:
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_size


def _make_asset(
    *,
    asset_id: str,
    rel_path: str,
    title: str,
    file_sha: str,
    file_size: int,
    category: str = "video",
    public_status: str = "可以",
    captured_at: str = "2026-12-20T09:00:00Z",
    place: str = "",
    orientation: str = "横屏",
    duration_ms: int = 12000,
    segments: list[dict] | None = None,
    speech: list[dict] | None = None,
) -> dict:
    return {
        "asset_id": asset_id,
        "title": title,
        "category": category,
        "public_status": public_status,
        "card_path": f"cards/{asset_id}.asset.md",
        "icloud_copy": None,
        "source_project": "trip-src",
        "source": "trip-src",
        "source_relative_path": rel_path,
        "source_sha256": file_sha,
        "source_size": file_size,
        "notes": "",
        "tags": [],
        "uses": [],
        "cuts": [],
        "capturedAt": captured_at,
        "place": place,
        "orientation": orientation,
        "durationMs": duration_ms,
        "segments": list(segments or []),
        "speech": list(speech or []),
        "speechState": "done",
        "hasVoice": bool(speech),
        "locations": [{"path": rel_path, "locationId": "local", "kind": "original"}],
        "usage": {"favorites": [], "added": [], "used": []},
    }


def _attach_fake_cli(app: StudioApplication, root: Path, *, supported: bool) -> dict:
    dp.clear_footage_caches()
    cli_dir = root / ("fake_cli_ok" if supported else "fake_cli_old")
    cli_dir.mkdir(parents=True, exist_ok=True)
    cli_script = cli_dir / "fake_delivery_cli.py"
    cli_script.write_text(FAKE_DELIVERY_CLI_SOURCE, encoding="utf-8")
    cli_script.chmod(0o755)
    state_path = cli_dir / "state.json"
    state_obj = {
        "capabilities": ["footage_text_v1", "footage_defaults_v1"] if supported else [],
        "service": "https://desk.example",
        "whoamiData": {"user_id": "creator-1", "tenant_id": "space-1", "service": "https://desk.example"},
        "defaultsData": {**DEFAULT_POLICY, "withThumb": True},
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
    state_path.write_text(json.dumps(state_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    cmd = [sys.executable, str(cli_script), "--state", str(state_path)]
    app.planning_command = cmd
    return {"cli_state": state_path, "cmd": cmd}


def _write_boundary(state_dir: Path, *, legacy_trip_ids: list[str], legacy_fps: list[str], auto_send: bool = True) -> None:
    jobs_dir = state_dir / "trip-text-jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    boundary = {
        "version": 1,
        "initialized": True,
        "lastAutoSend": auto_send,
        "legacyTripIds": sorted(set(legacy_trip_ids)),
        "legacyFingerprints": sorted(set(legacy_fps)),
        "updatedAt": "2026-12-20T00:00:00+00:00",
    }
    (jobs_dir / "legacy-boundary.json").write_text(json.dumps(boundary, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_jobs_state(
    state_dir: Path,
    *,
    auto_send: bool = True,
    paused: bool = False,
    pause_reason: str | None = None,
    pause_message: str = "",
    trips: dict | None = None,
    backfill: dict | None = None,
) -> None:
    jobs_dir = state_dir / "trip-text-jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "boundaryExpected": True,
        "policy": {
            "autoSend": auto_send,
            "source": "live",
            "reason": "ok",
            "message": "",
            "checkedAt": "2026-12-20T00:00:00+00:00",
        },
        "pause": {
            "paused": paused,
            "reason": pause_reason,
            "message": pause_message,
        },
        "backfill": backfill,
        "trips": dict(trips or {}),
    }
    (jobs_dir / "jobs-state.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


class LibraryTextStaticTests(unittest.TestCase):
    def test_contract_and_no_css_collisions(self):
        page_js = (SYSTEM / "studio/static/pages/library-text.js").read_text(encoding="utf-8")
        lib_js = (SYSTEM / "studio/static/pages/library.js").read_text(encoding="utf-8")

        self.assertIn("ctx.tab === 'text'", lib_js)
        self.assertIn("trip_text.deliver", lib_js)
        self.assertIn("trip_text.link", lib_js)
        self.assertIn("<span>传到策划台</span>", lib_js)
        self.assertNotIn("传文字到策划台", lib_js)

        # Shared modules, new ops, typography primitives, contrast tokens, phrase wrapping.
        self.assertIn("from '/ui/workframe.js'", page_js)
        self.assertIn("from '/ui/approval.js'", page_js)
        self.assertIn("from '/ui/clipview.js'", page_js)
        self.assertIn("from '/ui/desk.js'", page_js)
        self.assertIn("from '/ui/deskconnect.js'", page_js)
        self.assertIn('h2 class="sec-title', page_js)
        self.assertIn("trip_text.keep", page_js)
        self.assertIn("trip_text.deliver", page_js)
        self.assertNotIn("trip_text.send", page_js)
        self.assertNotIn("trip_text.mark", page_js)
        self.assertIn("var(--ok-ink)", page_js)
        self.assertIn("ftr-ph", page_js)

        # IME guards & design IDs D1-D12 present.
        self.assertIn("isComposing", page_js)
        self.assertIn("keyCode === 229", page_js)
        for did in ("D1", "D2", "D3", "D4", "D5", "D6", "D7", "D8", "D9", "D10", "D11", "D12"):
            self.assertIn(did, page_js)

        # Old per-row checkbox and right preview pane removed.
        self.assertNotIn("data-ck", page_js)
        self.assertNotIn("ftr-out", page_js)
        self.assertNotIn("策划台会收到", page_js)
        self.assertNotIn("全部勾上", page_js)
        self.assertNotIn("传到第 3 条", page_js)

        # No hardcoded hex colors in library-text.js stylesheet.
        css_match = re.search(r"const STYLES = `(.*?)`;", page_js, re.S)
        self.assertIsNotNone(css_match)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", css_match.group(1)), [])

        # No CSS class collisions with shared sheets.
        shared = "\n".join(
            (SYSTEM / "studio/static" / name).read_text(encoding="utf-8")
            for name in ("styles.css", "review.css", "review-cut.css", "workflow.css", "direct.css")
            if (SYSTEM / "studio/static" / name).is_file()
        )
        shared_classes = set(re.findall(r"\.([a-zA-Z][a-zA-Z0-9_-]*)", shared))
        defined = set(re.findall(r"\.(ftr[a-zA-Z0-9_-]*)", css_match.group(1)))
        self.assertEqual(sorted(defined & shared_classes), [])

        # Shared deskconnect.js modal contract: reused signoff shell, typography tokens, copy, no hex colors or class collisions.
        conn_js = (SYSTEM / "studio/static/ui/deskconnect.js").read_text(encoding="utf-8")
        self.assertIn("from '/ui/approval.js'", conn_js)
        self.assertIn("ensureSignoffSheet", conn_js)
        self.assertIn('h2 class="sec-title', conn_js)
        self.assertIn("ty-page-title", conn_js)
        self.assertIn("var(--f-mo)", conn_js)
        self.assertIn("tabular-nums", conn_js)
        for required_copy in (
            "连上策划台",
            "正在取六位数字",
            "网页里也有六位数字，和这里一样就点「允许」。",
            "打开网页",
            "先不连",
            "过了时间，这组数字不能用了。",
            "换一组",
            "暂时连不上策划台，等一会儿再试。",
            "再试一次",
        ):
            self.assertIn(required_copy, conn_js)
        conn_css = re.search(r"const CONNECT_CSS = `(.*?)`;", conn_js, re.S)
        self.assertIsNotNone(conn_css)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", conn_css.group(1)), [])
        conn_classes = set(re.findall(r"\.(dconn[a-zA-Z0-9_-]*)", conn_css.group(1)))
        self.assertEqual(sorted(conn_classes & shared_classes), [])


@unittest.skipUnless(os.environ.get("PLAYWRIGHT_MODULE"), "需要开发机浏览器")
class LibraryTextBrowserTests(unittest.TestCase):
    def _run_pw(self, script: str, cfg: dict, *, timeout: int = 120) -> dict:
        pw_mod = os.environ["PLAYWRIGHT_MODULE"]
        browser_bin = os.environ.get("VIDEO_RENDER_BROWSER") or os.environ.get("VIDEO_RENDER_TEST_BROWSER") or ""
        node_script = f"""
const cfg = {json.dumps(cfg, ensure_ascii=False)};
import assert from "node:assert/strict";
const pw = await import({json.dumps(pw_mod)});
const launchOpts = {json.dumps({"executablePath": browser_bin} if browser_bin else {})};
const browser = await pw.chromium.launch(launchOpts);
try {{
{script}
}} finally {{
  await browser.close();
}}
"""
        proc = subprocess.run(
            ["node", "--input-type=module"],
            cwd=SYSTEM,
            input=node_script,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
        self.assertEqual(proc.returncode, 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        lines = [line for line in proc.stdout.splitlines() if line.startswith("RESULT_JSON:")]
        self.assertTrue(lines, f"missing RESULT_JSON in stdout:\n{proc.stdout}")
        return json.loads(lines[-1].split("RESULT_JSON:", 1)[1])

    def _start_studio(self, root: Path, entries: list[dict], *, install_send: bool = True, media_root: Path | None = None):
        state_dir = root / "state"
        media_root = media_root or (root / "media")
        state_dir.mkdir(parents=True, exist_ok=True)
        media_root.mkdir(parents=True, exist_ok=True)
        index = ali.empty_index()
        for entry in entries:
            index, _ = ali.upsert_asset(index, entry)
        index_path = state_dir / "asset-library" / ali.INDEX_NAME
        index_path.parent.mkdir(parents=True, exist_ok=True)
        ali.save_index(index_path, index)

        store = ProjectStore(state_dir)
        app = StudioApplication(store)
        app.asset_index_path = index_path
        app.media_root = media_root
        harness = _attach_fake_cli(app, root, supported=install_send)

        server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        app.video_workflow.origin = base
        app.server = server
        server.desk_sessions = issue_session(state_dir, base + "/")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        sessions = server.desk_sessions
        cookie_pair = sessions.exchange(sessions.link.split("#")[1]).split(";")[0]
        cookie_name, cookie_value = cookie_pair.split("=", 1)
        _bs, bs_body = _raw_http(port, "GET", "/api/bootstrap")
        csrf = bs_body["csrfToken"]
        return server, app, port, base, cookie_name, cookie_value, csrf, state_dir, index_path, harness

    def _build_synthetic_entries(self, media_root: Path):
        t1_dir = media_root / "archive" / "2026-12-20_周末去山里"
        t2_dir = media_root / "archive" / "2026-12-13_湖边两天"
        t3_dir = media_root / "archive" / "2026-12-01_旧素材一趟"
        for d in (t1_dir, t2_dir, t3_dir):
            d.mkdir(parents=True, exist_ok=True)

        v1 = t1_dir / "ridge.mp4"
        v2 = t1_dir / "harbor.mp4"
        v3 = t1_dir / "fog_lake.mp4"
        v4 = t2_dir / "boat.mp4"
        v5 = t3_dir / "old_clip.mp4"
        self.assertTrue(_make_mp4(v1, color="#2e564c", duration_s=14.0))
        self.assertTrue(_make_mp4(v2, color="#69483b", duration_s=12.0))
        self.assertTrue(_make_mp4(v3, color="#3a4c5e", duration_s=16.0))
        self.assertTrue(_make_mp4(v4, color="#2f5e6e", duration_s=20.0))
        self.assertTrue(_make_mp4(v5, color="#5a4f40", duration_s=10.0))

        s1, z1 = _sha_and_size(v1)
        s2, z2 = _sha_and_size(v2)
        s3, z3 = _sha_and_size(v3)
        s4, z4 = _sha_and_size(v4)
        s5, z5 = _sha_and_size(v5)

        rel1 = "archive/2026-12-20_周末去山里/ridge.mp4"
        rel2 = "archive/2026-12-20_周末去山里/harbor.mp4"
        rel3 = "archive/2026-12-20_周末去山里/fog_lake.mp4"
        rel4 = "archive/2026-12-13_湖边两天/boat.mp4"
        rel5 = "archive/2026-12-01_旧素材一趟/old_clip.mp4"

        entries = [
            _make_asset(
                asset_id=ali.stable_asset_id("trip-src", rel1),
                rel_path=rel1,
                title="2026-12-20_沿山脊往上走",
                file_sha=s1,
                file_size=z1,
                captured_at="2026-12-20T09:00:00Z",
                duration_ms=14000,
                segments=[
                    {"startMs": 0, "endMs": 5000, "visual": "背着包沿山脊往上走", "shot": "远景", "bestMs": 3000, "people": True, "by": "ai"},
                    {"startMs": 6000, "endMs": 10000, "visual": "手扶着石头一步一步往上挪", "shot": "中景", "bestMs": 8000, "people": True, "by": "ai"},
                ],
                speech=[
                    {"startMs": 6000, "endMs": 8000, "text": "前面那段坡有点陡", "source": "local"},
                ],
            ),
            _make_asset(
                asset_id=ali.stable_asset_id("trip-src", rel2),
                rel_path=rel2,
                title="2026-12-20_码头日落",
                file_sha=s2,
                file_size=z2,
                captured_at="2026-12-20T10:00:00Z",
                duration_ms=12000,
                segments=[
                    {"startMs": 0, "endMs": 6000, "visual": "太阳快落到水面了", "shot": "远景", "bestMs": 4000, "people": False, "by": "ai"},
                    {"startMs": 6000, "endMs": 12000, "visual": "天边最后一点橙色", "shot": "近景", "bestMs": 9000, "people": False, "by": "ai"},
                ],
                speech=[
                    {"startMs": 3000, "endMs": 6000, "text": "你看小朋友在码头那头跑来跑去", "source": "local"},
                ],
            ),
            _make_asset(
                asset_id=ali.stable_asset_id("trip-src", rel3),
                rel_path=rel3,
                title="2026-12-20_雾里的湖",
                file_sha=s3,
                file_size=z3,
                captured_at="2026-12-20T11:00:00Z",
                duration_ms=16000,
                segments=[
                    {"startMs": 0, "endMs": 16000, "visual": "穿深色外套的男人站在湖边，戴眼镜的高个子", "shot": "中景", "bestMs": 10000, "people": True, "by": "ai"},
                ],
                speech=[],
            ),
            _make_asset(
                asset_id=ali.stable_asset_id("trip-src", rel4),
                rel_path=rel4,
                title="2026-12-13_湖上划船",
                file_sha=s4,
                file_size=z4,
                captured_at="2026-12-13T15:00:00Z",
                duration_ms=20000,
                segments=[
                    {"startMs": 0, "endMs": 8000, "visual": "两个人划着船从左边进来", "shot": "远景", "bestMs": 5000, "people": True, "by": "ai"},
                ],
                speech=[
                    {"startMs": 6000, "endMs": 9000, "text": "这里水好清，能看到底", "source": "local"},
                ],
            ),
            _make_asset(
                asset_id=ali.stable_asset_id("trip-src", rel5),
                rel_path=rel5,
                title="2026-12-01_旧日山坡",
                file_sha=s5,
                file_size=z5,
                captured_at="2026-12-01T08:00:00Z",
                duration_ms=10000,
                segments=[
                    {"startMs": 0, "endMs": 10000, "visual": "草坡一直铺到山脚下", "shot": "远景", "bestMs": 5000, "people": False, "by": "ai"},
                ],
                speech=[],
            ),
        ]
        tid1 = trip_text._trip_id_for("archive/2026-12-20_周末去山里")
        tid2 = trip_text._trip_id_for("archive/2026-12-13_湖边两天")
        tid3 = trip_text._trip_id_for("archive/2026-12-01_旧素材一趟")
        return entries, tid1, tid2, tid3, s5

    def test_all_states_five_actions_polling_and_viewports(self):
        shot_dir = os.environ.get("FTR_SHOT_DIR", "").strip()
        if shot_dir:
            Path(shot_dir).mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="ftr-r35-") as tmp:
            root = Path(tmp).resolve()
            media_root = root / "media"
            entries, tid1, tid2, tid3, s5 = self._build_synthetic_entries(media_root)

            with mock.patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(media_root)}):
                server, app, _port, base, cname, cval, _csrf, state_dir, _idx, harness = self._start_studio(
                    root / "studio", entries, install_send=True, media_root=media_root
                )
                # The page steps set every state themselves; a live background sender would race them.
                trip_text_jobs.stop_watcher(app)
                _write_boundary(state_dir, legacy_trip_ids=[tid3], legacy_fps=[s5], auto_send=True)
                _write_jobs_state(state_dir, auto_send=True)
                trip_text_board.deliver_trip_now(app, tid1)
                trip_text_board.deliver_trip_now(app, tid2)

                orig_list = app.registry._commands["trip_text.list"]
                list_calls = {"count": 0}
                mode_ctrl = {"force_step": None}

                def list_wrap(ctx_req, op, val):
                    list_calls["count"] += 1
                    st_code, body = orig_list.handler(ctx_req, op, val)
                    if st_code == 200 and mode_ctrl["force_step"] and body.get("ok"):
                        for t in body["data"].get("trips") or []:
                            if t["tripId"] == tid1:
                                t["step"] = mode_ctrl["force_step"]["step"]
                                t["reason"] = mode_ctrl["force_step"].get("reason")
                                t["message"] = mode_ctrl["force_step"].get("message", t["message"])
                    return st_code, body

                app.registry._commands["trip_text.list"] = dataclasses.replace(orig_list, handler=list_wrap)

                class CtrlHandler(BaseHTTPRequestHandler):
                    def log_message(self, *args):
                        pass

                    def do_POST(self):
                        n = int(self.headers.get("Content-Length") or "0")
                        req = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                        action = req.get("action")
                        extra: dict = {}
                        if action == "set_failed":
                            mode_ctrl["force_step"] = None
                            tpath = trip_text._trip_state_path(app, tid1)
                            cur = json.loads(tpath.read_text(encoding="utf-8"))
                            cur["sent"] = None
                            cur["withdrawnByUser"] = False
                            cur["nextRetryAt"] = "2026-12-30T00:00:00+00:00"
                            cur["lastError"] = "offline"
                            tpath.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
                            jobs_path = state_dir / "trip-text-jobs" / "jobs-state.json"
                            existing_backfill = (
                                json.loads(jobs_path.read_text(encoding="utf-8")).get("backfill")
                                if jobs_path.exists()
                                else None
                            )
                            _write_jobs_state(state_dir, auto_send=True, backfill=existing_backfill)
                        elif action == "get_backfill_state":
                            jobs_path = state_dir / "trip-text-jobs" / "jobs-state.json"
                            raw_jobs = json.loads(jobs_path.read_text(encoding="utf-8")) if jobs_path.exists() else {}
                            extra["backfill"] = raw_jobs.get("backfill")
                        elif action == "hold_send":
                            # The background sender holds this trip for a moment, as it does in real life.
                            def _hold() -> None:
                                if dp.try_begin_footage_op(state_dir, tid1, "deliver") is None:
                                    time.sleep(2.5)
                                    dp.end_footage_op(state_dir, tid1)
                            threading.Thread(target=_hold, daemon=True).start()
                            time.sleep(0.2)
                        elif action == "set_sending":
                            mode_ctrl["force_step"] = {"step": "sending", "reason": "sending", "message": "正在传到策划台。"}
                            list_calls["count"] = 0
                        elif action == "clear_force":
                            mode_ctrl["force_step"] = None
                        elif action == "set_unlinked":
                            mode_ctrl["force_step"] = None
                            _update_cli(harness["cli_state"], listMode="unlinked")
                            dp.clear_footage_caches()
                        elif action == "set_linked":
                            mode_ctrl["force_step"] = None
                            _update_cli(harness["cli_state"], listMode="ok", showMode="ok", sendMode="ok", defaultsMode="ok")
                            dp.clear_footage_caches()
                        elif action == "set_disabled":
                            mode_ctrl["force_step"] = None
                            tpath = trip_text._trip_state_path(app, tid1)
                            cur = json.loads(tpath.read_text(encoding="utf-8"))
                            cur["sent"] = None
                            cur["withdrawnByUser"] = False
                            cur["nextRetryAt"] = None
                            tpath.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
                            _write_jobs_state(state_dir, auto_send=False)
                        elif action == "set_enabled":
                            _write_jobs_state(state_dir, auto_send=True)
                        elif action == "set_sent_again":
                            mode_ctrl["force_step"] = None
                            _write_jobs_state(state_dir, auto_send=True)
                            trip_text_board.deliver_trip_now(app, tid1)
                        elif action == "set_detail_fail":
                            _update_cli(harness["cli_state"], showMode="server_error")
                        elif action == "set_detail_ok":
                            _update_cli(harness["cli_state"], showMode="ok")
                        elif action == "get_list_calls":
                            pass
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(json.dumps({"ok": True, "listCalls": list_calls["count"], **extra}).encode("utf-8"))

                ctrl_srv = ThreadingHTTPServer(("127.0.0.1", 0), CtrlHandler)
                ctrl_base = f"http://127.0.0.1:{ctrl_srv.server_address[1]}"
                threading.Thread(target=ctrl_srv.serve_forever, daemon=True).start()

                try:
                    res = self._run_pw(
                        """
const ctrl = async payload => {
  const r = await fetch(cfg.ctrl, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
  return r.json();
};
const waitImgs = async p => {
  await p.waitForFunction(() => [...document.querySelectorAll('.ftr img')].every(i => i.complete && i.naturalWidth > 0), null, {timeout: 5000}).catch(() => {});
};
const snap = async (p, name) => {
  if (!cfg.shotDir) return;
  await p.setViewportSize({width: 1440, height: 900});
  await waitImgs(p);
  await p.waitForTimeout(160);
  await p.screenshot({fullPage: !(await p.locator('dialog[open]').count()), path: cfg.shotDir + '/desktop-' + name + '.png'});
  await p.setViewportSize({width: 390, height: 844});
  await waitImgs(p);
  await p.waitForTimeout(160);
  await p.screenshot({fullPage: !(await p.locator('dialog[open]').count()), path: cfg.shotDir + '/mobile-' + name + '.png'});
  await p.setViewportSize({width: 1440, height: 900});
  await p.waitForTimeout(80);
};
const checkOverflow = async p => {
  await p.setViewportSize({width: 1440, height: 900});
  await p.waitForTimeout(60);
  const d = await p.evaluate(() => ({sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth}));
  await p.setViewportSize({width: 390, height: 844});
  await p.waitForTimeout(60);
  const m = await p.evaluate(() => ({sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth}));
  await p.setViewportSize({width: 1440, height: 900});
  return {d, m};
};

const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
const pageErrors = [];
p.on('pageerror', e => pageErrors.push(String(e)));

const opsSeen = [];
p.on('request', req => {
  const m = req.url().match(/\\/api\\/desk\\/run\\/(trip_text\\.[a-z_]+)/);
  if (m) opsSeen.push(m[1]);
});

// 1. Entry button text on Library page is "传到策划台".
await p.goto(cfg.base + '/#view=library');
await p.waitForSelector('[data-design-id="library-ftr-entry"]');
const entryText = (await p.locator('[data-design-id="library-ftr-entry"]').textContent()).trim();
await p.click('[data-design-id="library-ftr-entry"]');
await p.waitForSelector('[data-design-id="D7"]');

// 2. Sent state: legacy_idle excluded, left nav has real img thumbnails from list.frame, D6 shows "没传", gone says "这条没传".
const tripCount = await p.locator('.ftr-trip').count();
const tripImgCount = await p.locator('.ftr-trip img[data-trip-img]').count();
const d1Title = (await p.locator('[data-design-id="D1"] h1').textContent()).trim();
const d3Text = (await p.locator('[data-design-id="D3"]').textContent()).trim();
const d4Line = (await p.locator('[data-design-id="D4"] p').textContent()).trim();
const d6Text = (await p.locator('[data-design-id="D6"] p').textContent()).trim();
const goneText = (await p.locator('.ftr-gone').first().textContent()).trim();
const speechText = (await p.locator('[data-k="t"] .ftr-text').first().textContent()).trim();
const sentOverflow = await checkOverflow(p);
await snap(p, 'sent');

// 3. Expand D6 -> click "照样传" -> verify keep + deliver + sent_detail (NO send/mark) -> click "撤销".
await p.click('[data-toggle-skip]');
await p.waitForSelector('[data-keep-row]');
await snap(p, 'skip');
const keepRowId = await p.locator('[data-keep-row]').first().getAttribute('data-keep-row');
const opsBeforeKeep = opsSeen.length;
await p.locator('[data-keep-row]').first().click();
await p.waitForFunction(() => document.querySelector('[data-design-id="D12"]')?.textContent?.includes('这一行也传过去了'));
const opsAfterKeep = opsSeen.slice(opsBeforeKeep);
const d6AfterKeep = (await p.locator('[data-design-id="D6"] p').textContent()).trim();

const opsBeforeUndoKeep = opsSeen.length;
await p.click('[data-toast-undo]');
await p.waitForFunction(() => document.querySelector('[data-design-id="D6"] p')?.textContent?.includes('有 2 行没传'));
const opsAfterUndoKeep = opsSeen.slice(opsBeforeUndoKeep);

// 4. Inline edit on sent trip: keyboard ArrowDown, IME Enter/Esc ignored, Escape cancels, Enter saves + deliver + sent_detail + toast + leave/return queue empty + Undo.
const firstRowId = await p.locator('.ftr-rows li[data-row]:not([hidden])').first().getAttribute('data-row');
const secondRowId = await p.locator('.ftr-rows li[data-row]:not([hidden])').nth(1).getAttribute('data-row');
await p.locator(`li[data-row="${firstRowId}"]`).focus();
await p.keyboard.press('ArrowDown');
const focusedAfterArrow = await p.evaluate(() => document.activeElement?.dataset?.row || '');

await p.click(`[data-text="${firstRowId}"]`);
const ta = p.locator(`[data-edit="${firstRowId}"]`);
await ta.waitFor();
await ta.fill('拼音候选中');
await ta.dispatchEvent('keydown', {key: 'Enter', isComposing: true, keyCode: 229, bubbles: true});
await ta.dispatchEvent('keydown', {key: 'Escape', isComposing: true, keyCode: 229, bubbles: true});
const imeStillOpen = (await p.locator(`[data-edit="${firstRowId}"]`).count()) === 1;
await ta.press('Escape');
const afterEscText = (await p.locator(`[data-text="${firstRowId}"]`).textContent()).trim();

const opsBeforeFix = opsSeen.length;
await p.click(`[data-text="${firstRowId}"]`);
await p.locator(`[data-edit="${firstRowId}"]`).fill('背着包沿山脊慢慢往上走');
await p.locator(`[data-edit="${firstRowId}"]`).press('Enter');
await p.waitForFunction(() => document.querySelector('[data-design-id="D12"]')?.textContent?.includes('改好了，已经重新传'));
const opsAfterFix = opsSeen.slice(opsBeforeFix);
const editedText = (await p.locator(`[data-text="${firstRowId}"]`).textContent()).trim();

// Verify leaving and returning after editing a sent trip completes cleanly (no hung write queue).
await p.click('[data-go="library"]');
await p.waitForSelector('[data-design-id="library-ftr-entry"]');
await p.click('[data-design-id="library-ftr-entry"]');
await p.waitForSelector(`[data-text="${firstRowId}"]`);
const textAfterLeaveAndReturn = (await p.locator(`[data-text="${firstRowId}"]`).textContent()).trim();

// Edit back via inline edit + click undo button? Instead restore cleanly and dismiss toast before withdraw screenshots.
await p.click(`[data-text="${firstRowId}"]`);
await p.locator(`[data-edit="${firstRowId}"]`).fill('背着包沿山脊往上走');
await p.locator(`[data-edit="${firstRowId}"]`).press('Enter');
await p.waitForFunction(() => document.querySelector('[data-design-id="D12"]')?.textContent?.includes('改好了，已经重新传'));
await p.evaluate(() => { const t = document.querySelector('[data-design-id="D12"]'); if (t) t.hidden = true; });

// 5. Play clip opens clipview with hidden footer.
await p.locator('[data-play-clip]').first().click();
await p.waitForSelector('dialog.clipd[open]');
const playFooterHidden = await p.locator('dialog.clipd [data-footer]').isHidden();
await p.locator('dialog.clipd [data-close]').click();

// 6. Withdraw (D8 -> D9): default focus on "不撤了", confirm sends trip_text.withdraw -> faded cards + "重新传" + "这条不会传".
await p.click('[data-withdraw]');
await p.waitForSelector('dialog[data-design-id="D8"][open]');
const askDefaultFocus = await p.evaluate(() => document.activeElement?.textContent?.trim() || '');
await snap(p, 'ask');
const opsBeforeWithdraw = opsSeen.length;
await p.click('[data-wd-yes]');
await p.waitForSelector('[data-resend]');
const opsAfterWithdraw = opsSeen.slice(opsBeforeWithdraw);
const backLine = (await p.locator('[data-design-id="D4"] p').textContent()).trim();
const backHasWait = await p.locator('.ftr-clips.ftr-wait').count();
const backGoneText = (await p.locator('.ftr-gone').first().textContent()).trim();
const backOverflow = await checkOverflow(p);
await snap(p, 'back');

// 7. Failed state (D5) -> D6 says "不会传", double-click "现在传" calls trip_text.deliver ONCE -> transitions to sent.
await ctrl({action: 'set_failed'});
await p.reload();
await p.waitForSelector('[data-send-now]');
const failedTip = (await p.locator('[data-design-id="D5"] p').textContent()).trim();
const failedD6Text = (await p.locator('[data-design-id="D6"] p').textContent()).trim();
const failedOverflow = await checkOverflow(p);
await snap(p, 'failed');
const opsBeforeSendNow = opsSeen.length;
await ctrl({action: 'hold_send'});
await p.evaluate(() => {
  const b = document.querySelector('[data-send-now]');
  b.click();
  b.click();
});
await p.waitForTimeout(800);
const deliverNowCount = opsSeen.slice(opsBeforeSendNow).filter(o => o === 'trip_text.deliver').length;
await p.waitForSelector('[data-withdraw]');
const opsAfterSendNow = opsSeen.slice(opsBeforeSendNow);
const deliverAfterBusy = opsAfterSendNow.filter(o => o === 'trip_text.deliver').length;

// 8. Sending state + 5s polling + stops on leave.
await ctrl({action: 'set_sending'});
await p.reload();
await p.waitForSelector('.ftr-bar[role="progressbar"]');
const sendingLine = (await p.locator('[data-design-id="D4"] p').textContent()).trim();
const hasValuenow = await p.locator('.ftr-bar').getAttribute('aria-valuenow');
const sendingOverflow = await checkOverflow(p);
await snap(p, 'sending');
await p.waitForTimeout(5400);
const pollAfter5s = (await ctrl({action: 'get_list_calls'})).listCalls;
await p.click('[data-go="library"]');
await p.waitForSelector('.lib10 .lib-head');
const callsAtLeave = (await ctrl({action: 'get_list_calls'})).listCalls;
await p.waitForTimeout(5400);
const callsAfterLeave = (await ctrl({action: 'get_list_calls'})).listCalls;
await ctrl({action: 'clear_force'});

// 9. Backfill ("一起传上去") -> verifies trip_text.backfill persists before unlinked & text updates to "正在传".
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-backfill]');
const opsBeforeBackfill = opsSeen.length;
const backfillDone = p.waitForResponse(r => r.url().includes('/api/desk/run/trip_text.backfill'));
const backfillListDone = backfillDone.then(() => p.waitForResponse(r => r.url().includes('/api/desk/run/trip_text.list')));
await p.click('[data-backfill]');
const backfillResp = await backfillDone;
const backfillBody = await backfillResp.json();
await backfillListDone;
await p.waitForFunction(() => document.querySelector('[data-design-id="D3"]')?.textContent?.includes('正在传'));
const backfillState = (await ctrl({action: 'get_backfill_state'})).backfill;
const opsAfterBackfill = opsSeen.slice(opsBeforeBackfill);
const backfillBtnGone = (await p.locator('[data-backfill]').count()) === 0;

// 10. Unlinked state (D10) -> banner + "连上策划台", D3 hides "一起传上去", non-sent trips show "等连上", D6 says "不会传".
await ctrl({action: 'set_failed'});
await ctrl({action: 'set_unlinked'});
await p.reload();
await p.waitForSelector('[data-design-id="D10"]');
const d10Text = (await p.locator('[data-design-id="D10"]').textContent()).trim();
const unlinkedD3Text = (await p.locator('[data-design-id="D3"]').textContent()).trim();
const unlinkedTripBadge = (await p.locator('.ftr-trip').first().locator('em').textContent()).trim();
const unlinkedBackfillBtnCount = await p.locator('[data-backfill]').count();
const unlinkedD6Text = (await p.locator('[data-design-id="D6"] p').textContent()).trim();
const unlinkedOverflow = await checkOverflow(p);
await snap(p, 'unlinked');
await ctrl({action: 'set_linked'});

// 11. Admin disabled state -> "自动传关着，由管理员开。" without "现在传".
await ctrl({action: 'set_disabled'});
await p.reload();
await p.waitForSelector('[data-admin-disabled]');
const disabledTip = (await p.locator('[data-admin-disabled]').textContent()).trim();
const disabledHasSendNow = await p.locator('[data-send-now]').count();
assert.equal(await p.locator('[data-backfill]').count(), 0);
await snap(p, 'disabled');
await ctrl({action: 'set_enabled'});
await p.reload();
await p.waitForSelector('[data-backfill]');

// 12. sent_detail unreadable -> shows "这一趟没读出来", NEVER falls back to local show, retry recovers.
await ctrl({action: 'set_sent_again'});
await ctrl({action: 'set_detail_fail'});
await p.reload();
await p.waitForSelector('[data-trip-unreadable="true"]');
const unreadableMsg = (await p.locator('[data-trip-unreadable="true"]').textContent()).trim();
const unreadableClipsCount = await p.locator('[data-design-id="D7"]').count();
await snap(p, 'unreadable');
await ctrl({action: 'set_detail_ok'});
await p.click('[data-retry-trip]');
await p.waitForSelector('[data-design-id="D7"]');
const recoveredClipsCount = await p.locator('[data-design-id="D7"]').count();

console.log('RESULT_JSON:' + JSON.stringify({
  pageErrors, opsSeen, entryText, tripCount, tripImgCount, d1Title, d3Text, d4Line, d6Text, goneText, speechText,
  sentOverflow, keepRowId, opsAfterKeep, d6AfterKeep, opsAfterUndoKeep,
  secondRowId, focusedAfterArrow, imeStillOpen, afterEscText, opsAfterFix, editedText, textAfterLeaveAndReturn,
  playFooterHidden, askDefaultFocus, opsAfterWithdraw, backLine, backHasWait, backGoneText, backOverflow,
  failedTip, failedD6Text, failedOverflow, opsAfterSendNow, deliverNowCount, deliverAfterBusy,
  sendingLine, hasValuenow, sendingOverflow, pollAfter5s, callsAtLeave, callsAfterLeave,
  opsAfterBackfill, backfillBtnGone, backfillBody, backfillState,
  d10Text, unlinkedD3Text, unlinkedTripBadge, unlinkedBackfillBtnCount, unlinkedD6Text, unlinkedOverflow,
  disabledTip, disabledHasSendNow,
  unreadableMsg, unreadableClipsCount, recoveredClipsCount,
}));
await ctx.close();
""",
                        {"base": base, "ctrl": ctrl_base, "cname": cname, "cval": cval, "shotDir": shot_dir},
                        timeout=180,
                    )

                    self.assertEqual(res["pageErrors"], [])
                    self.assertNotIn("trip_text.send", res["opsSeen"])
                    self.assertNotIn("trip_text.mark", res["opsSeen"])
                    self.assertEqual(res["entryText"], "传到策划台")
                    self.assertEqual(res["d1Title"], "传到策划台")
                    self.assertEqual(res["tripCount"], 2)
                    self.assertEqual(res["tripImgCount"], 2)
                    self.assertIn("以前拍的 1 趟没传", res["d3Text"])
                    self.assertIn("传好", res["d4Line"])
                    self.assertIn("3 条里传了 2 条", res["d4Line"])
                    self.assertIn("有 2 行没传", res["d6Text"])
                    self.assertIn("这条没传，写了长相", res["goneText"])
                    self.assertTrue(res["speechText"].startswith("「") and res["speechText"].endswith("」"))

                    # 5 actions verified against actual requests (keep + deliver, no send/mark).
                    self.assertIn("trip_text.keep", res["opsAfterKeep"])
                    self.assertIn("trip_text.deliver", res["opsAfterKeep"])
                    self.assertIn("trip_text.sent_detail", res["opsAfterKeep"])
                    self.assertIn("有 1 行没传", res["d6AfterKeep"])
                    self.assertIn("trip_text.keep", res["opsAfterUndoKeep"])
                    self.assertIn("trip_text.deliver", res["opsAfterUndoKeep"])

                    self.assertEqual(res["focusedAfterArrow"], res["secondRowId"])
                    self.assertTrue(res["imeStillOpen"])
                    self.assertEqual(res["afterEscText"], "背着包沿山脊往上走")
                    self.assertIn("trip_text.fix", res["opsAfterFix"])
                    self.assertIn("trip_text.deliver", res["opsAfterFix"])
                    self.assertIn("trip_text.sent_detail", res["opsAfterFix"])
                    self.assertEqual(res["editedText"], "背着包沿山脊慢慢往上走")
                    self.assertEqual(res["textAfterLeaveAndReturn"], "背着包沿山脊慢慢往上走")

                    self.assertTrue(res["playFooterHidden"])
                    self.assertEqual(res["askDefaultFocus"], "不撤了")
                    self.assertIn("trip_text.withdraw", res["opsAfterWithdraw"])
                    self.assertEqual(res["backLine"], "策划台里已经没有这一趟")
                    self.assertEqual(res["backHasWait"], 1)
                    self.assertIn("这条不会传，写了长相", res["backGoneText"])

                    self.assertIn("网断了一下", res["failedTip"])
                    self.assertIn("有 2 行不会传", res["failedD6Text"])
                    self.assertEqual(res["deliverNowCount"], 1)
                    self.assertGreaterEqual(res["deliverAfterBusy"], 2)

                    self.assertIn("正在传，3 条视频", res["sendingLine"])
                    self.assertNotIn("第 3 条", res["sendingLine"])
                    self.assertIsNone(res["hasValuenow"])
                    self.assertGreaterEqual(res["pollAfter5s"], 2)
                    self.assertEqual(res["callsAfterLeave"], res["callsAtLeave"])

                    self.assertIn("trip_text.backfill", res["opsAfterBackfill"])
                    self.assertTrue(res["backfillBtnGone"])
                    self.assertTrue(res["backfillBody"]["ok"])
                    self.assertTrue(res["backfillBody"]["data"]["active"])
                    self.assertIn(tid3, res["backfillBody"]["data"]["tripIds"])
                    self.assertIsInstance(res["backfillState"], dict)
                    self.assertTrue(res["backfillState"]["active"])
                    self.assertEqual(res["backfillState"]["items"][tid3]["status"], "waiting")

                    self.assertIn("还没连上策划台", res["d10Text"])
                    self.assertIn("连上策划台", res["d10Text"])
                    self.assertIn("连上就传", res["unlinkedD3Text"])
                    self.assertNotIn("正在传", res["unlinkedD3Text"])
                    self.assertEqual(res["unlinkedTripBadge"], "等连上")
                    self.assertEqual(res["unlinkedBackfillBtnCount"], 0)
                    self.assertIn("有 2 行不会传", res["unlinkedD6Text"])

                    self.assertIn("自动传关着，由管理员开。", res["disabledTip"])
                    self.assertEqual(res["disabledHasSendNow"], 0)

                    self.assertIn("这一趟没读出来", res["unreadableMsg"])
                    self.assertIn("已经传过去的不受影响。", res["unreadableMsg"])
                    self.assertIn("再读一次", res["unreadableMsg"])
                    self.assertEqual(res["unreadableClipsCount"], 0)
                    self.assertGreaterEqual(res["recoveredClipsCount"], 2)

                    for ov in (res["sentOverflow"], res["backOverflow"], res["failedOverflow"], res["sendingOverflow"], res["unlinkedOverflow"]):
                        self.assertLessEqual(ov["d"]["sw"], ov["d"]["cw"], ov)
                        self.assertLessEqual(ov["m"]["sw"], ov["m"]["cw"], ov)

                    # Verify real CLI calls include kept row, edited text, AND thumbnails preserved on visual rows.
                    cli_calls = _read_cli(harness["cli_state"])["calls"]
                    send_payloads = [c["payload"] for c in cli_calls if c["argv"][:2] == ["footage", "send"]]
                    withdraw_calls = [c for c in cli_calls if c["argv"][:2] == ["footage", "withdraw"]]
                    self.assertTrue(any(
                        line["lineId"] == res["keepRowId"]
                        for pl in send_payloads for c in pl["clips"] for line in c["lines"]
                    ))
                    edited_visual = [
                        line
                        for pl in send_payloads for c in pl["clips"] for line in c["lines"]
                        if line["text"] == "背着包沿山脊慢慢往上走"
                    ]
                    self.assertTrue(edited_visual)
                    self.assertTrue(edited_visual[-1].get("thumbJpegBase64"))
                    self.assertGreaterEqual(len(withdraw_calls), 1)
                finally:
                    server.shutdown()
                    server.server_close()
                    ctrl_srv.shutdown()
                    ctrl_srv.server_close()

    def test_empty_unreadable_denied_and_unsupported(self):
        shot_dir = os.environ.get("FTR_SHOT_DIR", "").strip()
        if shot_dir:
            Path(shot_dir).mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="ftr-states-") as tmp:
            root = Path(tmp).resolve()
            with mock.patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(root / "media")}):
                server, app, _port, base, cname, cval, _csrf, _sd, index_path, _ = self._start_studio(
                    root / "empty", [], install_send=False
                )
                try:
                    res = self._run_pw(
                        """
const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();

const linkDone = p.waitForResponse(r => r.url().includes('/api/desk/run/trip_text.link'));
await p.goto(cfg.base + '/#view=library');
await p.waitForSelector('.lib10 .lib-head');
await linkDone;
await p.waitForTimeout(60);
const entryWhenUnsupported = await p.locator('[data-design-id="library-ftr-entry"]').count();

await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-design-id="D11"]');
const d11Text = (await p.locator('[data-design-id="D11"]').textContent()).trim();
const d1440 = await p.evaluate(() => ({sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth}));
if (cfg.shotDir) await p.screenshot({fullPage: !(await p.locator('dialog[open]').count()), path: cfg.shotDir + '/desktop-empty.png'});
await p.setViewportSize({width: 390, height: 844});
await p.waitForTimeout(80);
const m390 = await p.evaluate(() => ({sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth}));
if (cfg.shotDir) await p.screenshot({fullPage: !(await p.locator('dialog[open]').count()), path: cfg.shotDir + '/mobile-empty.png'});
console.log('RESULT_JSON:' + JSON.stringify({entryWhenUnsupported, d11Text, d1440, m390}));
await ctx.close();
""",
                        {"base": base, "cname": cname, "cval": cval, "shotDir": shot_dir},
                    )
                    self.assertEqual(res["entryWhenUnsupported"], 0)
                    self.assertIn("还没有传过", res["d11Text"])
                    self.assertIn("整理台里入库一趟素材", res["d11Text"])
                    self.assertLessEqual(res["d1440"]["sw"], res["d1440"]["cw"])
                    self.assertLessEqual(res["m390"]["sw"], res["m390"]["cw"])

                    # 2. Corrupt index -> unreadable error state (NEVER D11 empty).
                    orig_index_text = index_path.read_text(encoding="utf-8")
                    index_path.write_text("{corrupt json", encoding="utf-8")
                    res_err = self._run_pw(
                        """
const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-design-state="error"]');
const errText = (await p.locator('[data-design-state="error"]').first().textContent()).trim();
const hasD11 = await p.locator('[data-design-id="D11"]').count();
await p.setViewportSize({width: 390, height: 844});
if (cfg.shotDir) await p.screenshot({path: cfg.shotDir + '/mobile-list-error.png', fullPage: true});
const reread = p.waitForRequest(r => r.url().endsWith('/trip_text.list'));
await p.click('[data-state-action="retry"]');
await reread;
console.log('RESULT_JSON:' + JSON.stringify({errText, hasD11}));
await ctx.close();
""",
                        {"base": base, "cname": cname, "cval": cval, "shotDir": shot_dir},
                    )
                    self.assertIn("传送记录没读出来", res_err["errText"])
                    self.assertIn("已经传过去的不受影响。", res_err["errText"])
                    self.assertIn("再读一次", res_err["errText"])
                    self.assertEqual(res_err["hasD11"], 0)
                    index_path.write_text(orig_index_text, encoding="utf-8")

                    # 3. Denied (403 folder_denied) -> denied state.
                    orig_cmd = app.registry._commands["trip_text.list"]

                    def deny_handler(ctx_req, op, val):
                        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "没有文件夹权限"}}

                    app.registry._commands["trip_text.list"] = dataclasses.replace(orig_cmd, handler=deny_handler)
                    try:
                        res_den = self._run_pw(
                            """
const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-design-state="denied"]');
const action = await p.locator('.desk-state [data-state-action]').getAttribute('data-state-action');
console.log('RESULT_JSON:' + JSON.stringify({action}));
await ctx.close();
""",
                            {"base": base, "cname": cname, "cval": cval},
                        )
                        self.assertEqual(res_den["action"], "settings")
                    finally:
                        app.registry._commands["trip_text.list"] = orig_cmd
                finally:
                    server.shutdown()
                    server.server_close()

    def test_stale_response_edit_regressions_and_auth_failures(self):
        """Stale trip switch response, leave-during-save, fix fail/row_changed/IME preservation, and expired/offline."""
        with tempfile.TemporaryDirectory(prefix="ftr-reg-") as tmp:
            root = Path(tmp).resolve()
            media_root = root / "media"
            entries, tid1, tid2, tid3, s5 = self._build_synthetic_entries(media_root)

            with mock.patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(media_root)}):
                server, app, _port, base, cname, cval, _csrf, state_dir, _idx, harness = self._start_studio(
                    root / "reg", entries, install_send=True, media_root=media_root
                )
                _write_boundary(state_dir, legacy_trip_ids=[tid3], legacy_fps=[s5], auto_send=True)
                _write_jobs_state(state_dir, auto_send=True)
                trip_text_board.deliver_trip_now(app, tid1)
                trip_text_board.deliver_trip_now(app, tid2)

                ctrl = {
                    "slow_detail_tid": "",
                    "fix_delay": 0.0,
                    "fix_fail": False,
                    "fix_conflict_once": False,
                }
                orig_detail = app.registry._commands["trip_text.sent_detail"]
                orig_fix = app.registry._commands["trip_text.fix"]

                def detail_wrap(ctx_req, op, val):
                    if ctrl["slow_detail_tid"] and val.get("tripId") == ctrl["slow_detail_tid"]:
                        time.sleep(0.45)
                    return orig_detail.handler(ctx_req, op, val)

                def fix_wrap(ctx_req, op, val):
                    if ctrl["fix_delay"] > 0:
                        time.sleep(ctrl["fix_delay"])
                    if ctrl["fix_fail"]:
                        return 503, {"ok": False, "error": {"code": "index_unreadable", "message": "暂时写不进去"}}
                    if ctrl["fix_conflict_once"]:
                        ctrl["fix_conflict_once"] = False
                        trip_text.fix_row(app, val["tripId"], val["rowId"], val["digest"], "服务端已更新的句子", is_agent=True)
                        return 409, {"ok": False, "error": {"code": "row_changed", "message": "这一行文字刚刚变过了"}}
                    return orig_fix.handler(ctx_req, op, val)

                app.registry._commands["trip_text.sent_detail"] = dataclasses.replace(orig_detail, handler=detail_wrap)
                app.registry._commands["trip_text.fix"] = dataclasses.replace(orig_fix, handler=fix_wrap)

                class CtrlH(BaseHTTPRequestHandler):
                    def log_message(self, *args):
                        pass

                    def do_POST(self):
                        n = int(self.headers.get("Content-Length") or "0")
                        ctrl.update(json.loads(self.rfile.read(n).decode("utf-8") or "{}"))
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(b'{"ok":true}')

                ctrl_srv = ThreadingHTTPServer(("127.0.0.1", 0), CtrlH)
                ctrl_base = f"http://127.0.0.1:{ctrl_srv.server_address[1]}"
                threading.Thread(target=ctrl_srv.serve_forever, daemon=True).start()

                try:
                    res = self._run_pw(
                        """
const setCtrl = async patch => {
  await fetch(cfg.ctrl, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(patch)});
};
const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();

// 1. Stale response late arrival: switch Trip 1 -> Trip 2 -> Trip 1 (slow) -> Trip 2 (fast).
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-design-id="D7"]');
await setCtrl({slow_detail_tid: cfg.tid1});
await p.click(`[data-trip="${cfg.tid2}"]`);
await p.waitForFunction(() => document.querySelector('[data-design-id="D4"] h2')?.textContent?.includes('湖边两天') && document.querySelectorAll('[data-design-id="D7"]').length > 0);
await p.click(`[data-trip="${cfg.tid1}"]`);
await p.waitForTimeout(60);
await p.click(`[data-trip="${cfg.tid2}"]`);
await p.waitForTimeout(650);
const staleTitle = (await p.locator('[data-design-id="D4"] h2').textContent()).trim();
const staleClips = (await p.locator('[data-design-id="D7"]').allTextContents()).join(' ');
await setCtrl({slow_detail_tid: ''});

// Switch back to Trip 1 for edit regressions.
await p.click(`[data-trip="${cfg.tid1}"]`);
await p.waitForFunction(() =>
  document.querySelector('[data-design-id="D4"] h2')?.textContent?.includes('周末去山里')
  && document.querySelectorAll('.ftr-rows li[data-row]:not([hidden])').length >= 3
);
const rowIds = await p.locator('.ftr-rows li[data-row]:not([hidden])').evaluateAll(els => els.map(e => e.dataset.row));
const [r0, r1, r2] = rowIds;

// 2. Fix failure keeps textarea open with user's typed text.
await setCtrl({fix_fail: true});
await p.click(`[data-text="${r0}"]`);
await p.locator(`[data-edit="${r0}"]`).fill('失败后要留住的新句');
await p.locator(`[data-edit="${r0}"]`).press('Enter');
await p.waitForSelector('.ftr-row-err');
const failOpen = (await p.locator(`[data-edit="${r0}"]`).count()) === 1;
const failVal = failOpen ? await p.locator(`[data-edit="${r0}"]`).inputValue() : '';
await p.keyboard.press('Escape');
await setCtrl({fix_fail: false});

// 3. row_changed reloads fresh digest & shows server text, pressing Enter again succeeds.
await setCtrl({fix_conflict_once: true});
await p.click(`[data-text="${r1}"]`);
await p.locator(`[data-edit="${r1}"]`).fill('冲突后重试的句子');
await p.locator(`[data-edit="${r1}"]`).press('Enter');
await p.waitForFunction(() => document.querySelector('.ftr-row-err')?.textContent?.includes('再按一次回车'));
const conflictMsg = (await p.locator('.ftr-row-err').textContent()).trim();
await p.locator(`[data-edit="${r1}"]`).press('Enter');
await p.waitForFunction(id => document.querySelector(`[data-text="${id}"]`)?.textContent?.includes('冲突后重试的句子'), r1);
const afterConflictText = (await p.locator(`[data-text="${r1}"]`).textContent()).trim();

// 4. Slow fix on r0 while editing r2: r2's textarea node, caret, and IME composition survive untouched.
await setCtrl({fix_delay: 0.35});
await p.click(`[data-text="${r0}"]`);
await p.locator(`[data-edit="${r0}"]`).fill('慢保存第一行');
await p.locator(`[data-edit="${r0}"]`).press('Enter');

await p.click(`[data-text="${r2}"]`);
const ta2 = p.locator(`[data-edit="${r2}"]`);
await ta2.waitFor();
await ta2.fill('正在打的半句话');
await p.evaluate(id => {
  const el = document.querySelector(`[data-edit="${id}"]`);
  window.__ta2 = el;
  el.setSelectionRange(3, 5);
}, r2);
const cdp = await ctx.newCDPSession(p);
await cdp.send('Input.imeSetComposition', {text: 'pingyin', selectionStart: 7, selectionEnd: 7});
await p.waitForTimeout(700);
const editSurvive = await p.evaluate(id => {
  const live = document.querySelector(`[data-edit="${id}"]`);
  return {
    sameNode: live === window.__ta2,
    activeIsSame: document.activeElement === window.__ta2,
    value: live ? live.value : '',
  };
}, r2);
await cdp.send('Input.imeSetComposition', {text: '', selectionStart: 0, selectionEnd: 0});
if (editSurvive.sameNode) await p.locator(`[data-edit="${r2}"]`).press('Escape');
await cdp.detach();

// 5. Leave page during slow fix on sent trip -> returning still sees saved text and queue is empty (no hang).
await p.click(`[data-text="${r2}"]`);
await p.locator(`[data-edit="${r2}"]`).fill('离开前改的一句');
await p.locator(`[data-edit="${r2}"]`).press('Enter');
await p.click('[data-go="library"]');
await p.waitForSelector('.lib10 .lib-head');
await p.waitForTimeout(650);
await setCtrl({fix_delay: 0});
await p.click('[data-design-id="library-ftr-entry"]');
await p.waitForSelector(`[data-text="${r2}"]`);
const textAfterLeave = (await p.locator(`[data-text="${r2}"]`).textContent()).trim();
await ctx.close();

// 6. Expired (403 browser_required) on write triggers expired overlay.
let expiredOk = false;
{
  const c2 = await browser.newContext({viewport: {width: 1440, height: 900}});
  await c2.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
  const p2 = await c2.newPage();
  await p2.goto(cfg.base + '/#view=library&tab=text');
  await p2.waitForSelector(`[data-text="${r0}"]`);
  await p2.route('**/api/desk/run/trip_text.fix', async route => {
    await route.fulfill({status: 403, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'browser_required', message: '请重新打开制作台'}})});
  });
  await p2.click(`[data-text="${r0}"]`);
  await p2.locator(`[data-edit="${r0}"]`).fill('触发过期');
  await p2.locator(`[data-edit="${r0}"]`).press('Enter');
  await p2.waitForSelector('[data-design-state="expired"]');
  expiredOk = true;
  await c2.close();
}

// 7. Offline (network abort) on write triggers #offline banner.
let offlineOk = false;
{
  const c3 = await browser.newContext({viewport: {width: 1440, height: 900}});
  await c3.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
  const p3 = await c3.newPage();
  await p3.goto(cfg.base + '/#view=library&tab=text');
  await p3.waitForSelector(`[data-text="${r0}"]`);
  await p3.route('**/api/desk/run/trip_text.fix', async route => { await route.abort('failed'); });
  await p3.click(`[data-text="${r0}"]`);
  await p3.locator(`[data-edit="${r0}"]`).fill('触发断网');
  await p3.locator(`[data-edit="${r0}"]`).press('Enter');
  await p3.waitForFunction(() => { const b = document.querySelector('#offline'); return b && !b.hidden; });
  offlineOk = true;
  await c3.close();
}

console.log('RESULT_JSON:' + JSON.stringify({
  staleTitle, staleClips, failOpen, failVal, conflictMsg, afterConflictText,
  editSurvive, textAfterLeave, expiredOk, offlineOk,
}));
""",
                        {"base": base, "ctrl": ctrl_base, "cname": cname, "cval": cval, "tid1": tid1, "tid2": tid2},
                        timeout=150,
                    )

                    self.assertIn("湖边两天", res["staleTitle"])
                    self.assertIn("湖上划船", res["staleClips"])
                    self.assertNotIn("沿山脊往上走", res["staleClips"])
                    self.assertTrue(res["failOpen"])
                    self.assertEqual(res["failVal"], "失败后要留住的新句")
                    self.assertIn("服务端已更新的句子", res["conflictMsg"])
                    self.assertEqual(res["afterConflictText"], "冲突后重试的句子")
                    self.assertTrue(res["editSurvive"]["sameNode"])
                    self.assertTrue(res["editSurvive"]["activeIsSame"])
                    self.assertEqual(res["editSurvive"]["value"], "正在打pingyin句话")
                    self.assertEqual(res["textAfterLeave"], "「离开前改的一句」")
                    self.assertTrue(res["expiredOk"])
                    self.assertTrue(res["offlineOk"])
                finally:
                    server.shutdown()
                    server.server_close()
                    ctrl_srv.shutdown()
                    ctrl_srv.server_close()

    def test_desk_connect_modal_all_states_polling_and_screenshots(self):
        """Real browser test for desk.connect: not_paired, loading, waiting+5s poll+visibility+close, expired, offline, outdated, connected, leave."""
        shot_dir = os.environ.get("FTR_CONNECT_SHOT_DIR", "").strip()
        if shot_dir:
            Path(shot_dir).mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="ftr-conn-") as tmp:
            root = Path(tmp).resolve()
            media_root = root / "media"
            entries, tid1, tid2, tid3, s5 = self._build_synthetic_entries(media_root)

            with mock.patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(media_root)}):
                server, app, _port, base, cname, cval, _csrf, state_dir, _idx, _ = self._start_studio(
                    root / "studio", entries, install_send=True, media_root=media_root
                )
                trip_text_jobs.stop_watcher(app)
                _write_boundary(state_dir, legacy_trip_ids=[tid3], legacy_fps=[s5], auto_send=True)
                _write_jobs_state(state_dir, auto_send=True)

                # Attach fake connect CLI (supports --version, whoami --studio, footage *, login --studio).
                dp.clear_footage_caches()
                cli_dir = root / "connect_cli"
                cli_dir.mkdir(parents=True, exist_ok=True)
                cli_script = cli_dir / "fake_connect_cli.py"
                cli_script.write_text(FAKE_CONNECT_CLI_SOURCE, encoding="utf-8")
                cli_script.chmod(0o755)
                cli_state = cli_dir / "state.json"
                cli_state.write_text(
                    json.dumps(
                        {
                            "version": "0.6.0",
                            "capabilities": ["footage_text_v1", "footage_defaults_v1", "desk_photos_v1"],
                            "service": "https://desk.example",
                            "whoamiMode": "ok",
                            "listMode": "unlinked",
                            "loginMode": "waiting",
                            "loginDelay": 0.0,
                            "userCode": "123456",
                            "loginUrl": "https://desk.example/pair?code=verify-ui-1",
                            "expiresAt": "2027-12-30T10:00:00+08:00",
                            "calls": [],
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                app.planning_command = [sys.executable, str(cli_script), "--state", str(cli_state)]

                class ConnCtrl(BaseHTTPRequestHandler):
                    def log_message(self, *args):
                        pass

                    def do_POST(self):
                        n = int(self.headers.get("Content-Length") or "0")
                        req = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                        action = req.get("action")
                        if action == "pair_device":
                            _write_binding(state_dir, root / "agent_dir", root / "workspace")
                        elif action == "unpair_device":
                            bpath = state_dir / "device" / "binding.json"
                            if bpath.exists():
                                bpath.unlink()
                        elif action == "set_cli":
                            cur = json.loads(cli_state.read_text(encoding="utf-8"))
                            cur.update(req.get("patch") or {})
                            cli_state.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
                            if req.get("clearCaches"):
                                dp.clear_footage_caches()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(b'{"ok":true}')

                ctrl_srv = ThreadingHTTPServer(("127.0.0.1", 0), ConnCtrl)
                ctrl_base = f"http://127.0.0.1:{ctrl_srv.server_address[1]}"
                threading.Thread(target=ctrl_srv.serve_forever, daemon=True).start()

                try:
                    res = self._run_pw(
                        """
const ctrl = async payload => {
  await fetch(cfg.ctrl, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
};
const snap = async (p, name) => {
  if (!cfg.shotDir) return;
  await p.setViewportSize({width: 1440, height: 900});
  await p.waitForTimeout(100);
  await p.screenshot({fullPage: !(await p.locator('dialog[open]').count()), path: cfg.shotDir + '/desktop-' + name + '.png'});
  await p.setViewportSize({width: 390, height: 844});
  await p.waitForTimeout(100);
  await p.screenshot({fullPage: !(await p.locator('dialog[open]').count()), path: cfg.shotDir + '/mobile-' + name + '.png'});
  await p.setViewportSize({width: 1440, height: 900});
  await p.waitForTimeout(60);
};
const measureDialogMobile = async p => {
  await p.setViewportSize({width: 390, height: 844});
  await p.waitForTimeout(80);
  const metrics = await p.evaluate(() => {
    const dlg = document.querySelector('dialog.dconn[open]');
    if (!dlg) return null;
    const r = dlg.getBoundingClientRect();
    const btns = [...dlg.querySelectorAll('.acts .btn')].map(b => b.getBoundingClientRect().height);
    const codeEl = dlg.querySelector('[data-dconn-code]');
    const codeStyle = codeEl ? getComputedStyle(codeEl) : null;
    return {
      left: r.left,
      right: r.right,
      vw: window.innerWidth,
      minBtnHeight: btns.length ? Math.min(...btns) : 0,
      codeFontSize: codeStyle ? parseFloat(codeStyle.fontSize) : 0,
      codeFontFamily: codeStyle ? codeStyle.fontFamily : '',
    };
  });
  await p.setViewportSize({width: 1440, height: 900});
  return metrics;
};

const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
await ctx.addCookies([{name: cfg.cname, value: cfg.cval, url: cfg.base}]);
const p = await ctx.newPage();
const pageErrors = [];
p.on('pageerror', e => pageErrors.push(String(e)));

let connectCalls = 0;
p.on('request', req => {
  if (req.url().includes('/api/desk/run/desk.connect')) connectCalls += 1;
});

// 1. Not paired -> clicking "连上策划台" routes to settings.
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-design-id="D10"] [data-link]');
await p.click('[data-link]');
await p.waitForFunction(() => location.hash.includes('view=settings'));
const hashAfterNotPaired = await p.evaluate(() => location.hash);
const dialogOpenAfterNotPaired = await p.locator('dialog.dconn[open]').count();

// Pair device for all remaining states.
await ctrl({action: 'pair_device'});
await p.goto(cfg.base + '/#view=library&tab=text');
await p.waitForSelector('[data-design-id="D10"] [data-link]');

// Exercise the shared dialog with controlled command responses.
await p.evaluate(async () => {
  const {openDeskConnect} = await import('/ui/deskconnect.js');
  const check = (ok, detail) => { if (!ok) throw new Error(detail); };
  const waiting = {state: 'waiting', userCode: '123-456', url: 'https://desk.example/old'};
  for (const data of [{...waiting, userCode: 'AB1 234'}, {state: 'expired'}, {state: 'timeout'}]) {
    const {dialog, close} = openDeskConnect({run: async (_, args, opts) => {
      check(opts.timeout > 40000, 'browser timeout');
      if (data.state === 'timeout') throw {state: 'timeout'};
      return {data};
    }});
    await new Promise(resolve => setTimeout(resolve, 0));
    check(dialog.dataset.designState === (data.state === 'expired' ? 'expired' : 'error'), 'unexpected state');
    check(!dialog.querySelector('[data-dconn-code]').textContent.trim(), 'unexpected code');
    if (data.state === 'expired') check(dialog.textContent.includes('没取到数字，点「换一组」。'), 'initial expiry');
    if (data.state === 'timeout') check(dialog.textContent.includes('等太久没回应，等一会儿再试。'), 'timeout');
    close();
  }
  let count = 0;
  const busy = async () => { count++; throw {code: 'connect_in_progress'}; };
  const cancelled = openDeskConnect({run: busy, pollIntervalMs: 10});
  await new Promise(resolve => setTimeout(resolve, 0));
  cancelled.close();
  await new Promise(resolve => setTimeout(resolve, 30));
  check(count === 1, 'retry after close');
  const bounded = openDeskConnect({run: busy, pollIntervalMs: 10});
  await new Promise(resolve => setTimeout(resolve, 250));
  check(count > 2 && bounded.dialog.dataset.designState === 'error', 'busy retry limit');
  bounded.close();
  let first = true;
  const handle = openDeskConnect({pollIntervalMs: 10, run: async () => {
    const url = first ? waiting.url : 'https://desk.example/new';
    first = false;
    return {data: {...waiting, url}};
  }});
  await new Promise(resolve => setTimeout(resolve, 0));
  const cancel = handle.dialog.querySelector('[data-dconn-close]');
  cancel.focus();
  const status = handle.dialog.querySelector('[role=status]').firstElementChild;

  await new Promise(resolve => setTimeout(resolve, 60));
  check(document.activeElement === cancel && status.isConnected, 'poll repainted');
  const original = window.open;
  let target;
  try {
    window.open = url => { target = url; };
    handle.dialog.querySelector('[data-dconn-open]').click();
    check(target === 'https://desk.example/new', 'stale url');
  } finally {
    window.open = original;
    handle.close();
  }
});

// 2. Loading state ("正在取六位数字") + closing during slow request ignores stale response.
await ctrl({action: 'set_cli', patch: {loginMode: 'waiting', loginDelay: 2.2, userCode: '123456'}});
await p.click('[data-link]');
await p.waitForSelector('dialog.dconn[open][data-design-state="loading"]');
const loadingText = (await p.locator('dialog.dconn[open]').textContent()).trim();
let mobileHeight;
const checkDialog = async () => {
  const dlg = p.locator('dialog.dconn[open]');
  assert.equal(await dlg.locator('[data-dconn-code] b').count(), 6);
  assert.ok(await dlg.evaluate(d => document.activeElement === (d.querySelector('.btn--pri') || d.querySelector('[data-dconn-close]'))));
  const desktop = (await dlg.boundingBox()).height;
  await p.setViewportSize({width: 390, height: 844});
  const height = (await dlg.boundingBox()).height;
  mobileHeight ??= height;
  assert.equal(height, mobileHeight);
  await p.setViewportSize({width: 1440, height: 900});
  return desktop;
};
const loadingHeight = await checkDialog();
await snap(p, 'loading');
// Close while request still in flight -> stale response must NOT re-open modal.
await p.click('dialog.dconn [data-dconn-close]');
const busyResponse = p.waitForResponse(r => r.url().endsWith('/desk.connect') && r.status() === 409);
await p.click('[data-link]');
assert.equal((await (await busyResponse).json()).error.code, 'connect_in_progress');
await p.waitForSelector('dialog.dconn[data-design-state="loading"]');
await p.waitForSelector('dialog.dconn[data-design-state="waiting"]');
await p.click('[data-dconn-close]');
const reopenedAfterCancel = await p.locator('dialog.dconn[open]').count();

// 3. Waiting state ("等点允许") + 6-digit code formatting + mobile 390 layout/44px button + popup open.
await ctrl({action: 'set_cli', patch: {loginMode: 'waiting', loginDelay: 0.0, userCode: '123456', loginUrl: 'https://desk.example/pair?code=verify-ui-1'}});
await p.click('[data-link]');
await p.waitForSelector('dialog.dconn[open][data-design-state="waiting"]');
const waitingText = (await p.locator('dialog.dconn[open]').textContent()).trim();
const waitingCode = (await p.locator('[data-dconn-code]').textContent()).trim();
const mobileMetrics = await measureDialogMobile(p);
assert.equal(await checkDialog(), loadingHeight);
await snap(p, 'waiting');

// Intercept window.open to verify new-tab URL without hitting real external host.
const openedUrls = await p.evaluate(() => {
  window.__opened = [];
  const orig = window.open;
  window.open = (u, target, features) => { window.__opened.push({u, target, features}); return null; };
  document.querySelector('[data-dconn-open]').click();
  window.open = orig;
  return window.__opened;
});

// 4. Visibility pause: while hidden, ZERO desk.connect calls happen over 5.5s.
await p.evaluate(() => {
  Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => 'hidden'});
  document.dispatchEvent(new Event('visibilitychange'));
});
const callsBeforeHidden = connectCalls;
await p.waitForTimeout(5400);
const callsWhileHidden = connectCalls - callsBeforeHidden;

// Restore visible -> resumes polling immediately; then close modal -> ZERO calls over 5.5s.
await p.evaluate(() => {
  Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => 'visible'});
  document.dispatchEvent(new Event('visibilitychange'));
});
await p.waitForTimeout(400);
const callsAfterVisible = connectCalls - callsBeforeHidden;
await p.click('dialog.dconn [data-dconn-close]');
const callsAtClose = connectCalls;
await p.waitForTimeout(5400);
const callsAfterClose = connectCalls - callsAtClose;

// 5. Expired state -> "换一组" gets a fresh waiting code.
await p.click('[data-link]');
await p.waitForSelector('dialog.dconn[open][data-design-state="waiting"]');
const originalDigits = await p.locator('[data-dconn-code]').textContent();
await ctrl({action: 'set_cli', patch: {loginMode: 'expired'}});
await p.waitForSelector('dialog.dconn[open][data-design-state="expired"]');
const expiredText = (await p.locator('dialog.dconn[open]').textContent()).trim();
assert.equal(await checkDialog(), loadingHeight);
assert.equal(await p.locator('[data-dconn-code]').textContent(), originalDigits);
await snap(p, 'expired');
await ctrl({action: 'set_cli', patch: {loginMode: 'waiting', userCode: '654321'}});
await p.click('dialog.dconn [data-dconn-retry]');
await p.waitForSelector('dialog.dconn[open][data-design-state="waiting"]');
const refreshedCode = (await p.locator('[data-dconn-code]').textContent()).trim();
await p.click('dialog.dconn [data-dconn-close]');

// 6. Offline / network error state -> "再试一次" recovers.
await ctrl({action: 'set_cli', patch: {loginMode: 'offline'}});
await p.click('[data-link]');
await p.waitForSelector('dialog.dconn[open][data-design-state="error"]');
const offlineErrorText = (await p.locator('dialog.dconn[open]').textContent()).trim();
assert.equal(await checkDialog(), loadingHeight);
await snap(p, 'error');
await ctrl({action: 'set_cli', patch: {loginMode: 'waiting', userCode: '246810'}});
await p.click('dialog.dconn [data-dconn-retry]');
await p.waitForSelector('dialog.dconn[open][data-design-state="waiting"]');
await p.click('dialog.dconn [data-dconn-close]');

await ctrl({action: 'set_cli', patch: {loginMode: 'unauthenticated'}});
await p.click('[data-link]');
await p.waitForSelector('dialog.dconn[data-design-state="error"]');
assert.ok((await p.locator('dialog.dconn').textContent()).includes('策划台的登录过期了'));
await snap(p, 'login');
await p.click('[data-dconn-close]');

// 7. Outdated desktop CLI -> error state with Chinese outdated message, no English code.
await ctrl({action: 'set_cli', patch: {capabilities: ['footage_text_v1'], loginMode: 'waiting'}, clearCaches: true});
await p.click('[data-link]');
await p.waitForSelector('dialog.dconn[open][data-design-state="error"]');
const outdatedErrorText = (await p.locator('dialog.dconn[open]').textContent()).trim();
await p.click('dialog.dconn [data-dconn-close]');

// 8. Leave page while modal open -> modal closes and stops polling cleanly.
await ctrl({action: 'set_cli', patch: {capabilities: ['footage_text_v1', 'footage_defaults_v1', 'desk_photos_v1'], loginMode: 'waiting'}, clearCaches: true});
await p.click('[data-link]');
await p.waitForSelector('dialog.dconn[open][data-design-state="waiting"]');
await p.evaluate(() => { location.hash = 'view=library'; });
await p.waitForSelector('[data-design-id="library-ftr-entry"]');
const openAfterLeave = await p.locator('dialog.dconn[open]').count();
const callsAtLeave = connectCalls;
await p.waitForTimeout(5400);
const callsAfterLeave = connectCalls - callsAtLeave;

// 9. Return to page -> open modal (waiting) -> backend flips to connected (and listMode=ok WITHOUT clearing cache manually) -> 5s poll auto-closes modal, reloads list, shows toast.
await p.click('[data-design-id="library-ftr-entry"]');
await p.waitForSelector('[data-design-id="D10"] [data-link]');
await p.click('[data-link]');
await p.waitForSelector('dialog.dconn[open][data-design-state="waiting"]');
await ctrl({action: 'set_cli', patch: {loginMode: 'connected', listMode: 'ok'}});
await p.waitForFunction(() => !document.querySelector('dialog.dconn[open]') && !document.querySelector('[data-design-id="D10"]'), null, {timeout: 12000});
await p.waitForFunction(() => document.querySelector('[data-design-id="D12"]')?.textContent?.includes('连上了，新拍的会自己传'), null, {timeout: 8000});
const toastAfterConnect = (await p.locator('[data-design-id="D12"]').textContent()).trim();
const d10AfterConnect = await p.locator('[data-design-id="D10"]').count();
const tripBadgeAfterConnect = (await p.locator('.ftr-trip').first().locator('em').textContent()).trim();

console.log('RESULT_JSON:' + JSON.stringify({
  pageErrors, hashAfterNotPaired, dialogOpenAfterNotPaired,
  loadingText, reopenedAfterCancel,
  waitingText, waitingCode, mobileMetrics, openedUrls,
  callsWhileHidden, callsAfterVisible, callsAfterClose,
  expiredText, refreshedCode,
  offlineErrorText, outdatedErrorText,
  openAfterLeave, callsAfterLeave,
  toastAfterConnect, d10AfterConnect, tripBadgeAfterConnect,
}));
await ctx.close();
""",
                        {"base": base, "ctrl": ctrl_base, "cname": cname, "cval": cval, "shotDir": shot_dir},
                        timeout=180,
                    )

                    self.assertEqual(res["pageErrors"], [])
                    self.assertIn("view=settings", res["hashAfterNotPaired"])
                    self.assertEqual(res["dialogOpenAfterNotPaired"], 0)
                    self.assertIn("连上策划台", res["loadingText"])
                    self.assertIn("正在取六位数字", res["loadingText"])
                    self.assertIn("先不连", res["loadingText"])
                    self.assertEqual(res["reopenedAfterCancel"], 0)

                    self.assertIn("网页里也有六位数字，和这里一样就点「允许」。", res["waitingText"])
                    self.assertIn("打开网页", res["waitingText"])
                    self.assertIn("先不连", res["waitingText"])
                    self.assertEqual(res["waitingCode"], "123456")
                    self.assertEqual(res["openedUrls"][0]["u"], "https://desk.example/pair?code=verify-ui-1")
                    self.assertEqual(res["openedUrls"][0]["target"], "_blank")
                    self.assertGreaterEqual(res["mobileMetrics"]["left"], 0)
                    self.assertLessEqual(res["mobileMetrics"]["right"], res["mobileMetrics"]["vw"])
                    self.assertGreaterEqual(res["mobileMetrics"]["minBtnHeight"], 44)
                    self.assertGreaterEqual(res["mobileMetrics"]["codeFontSize"], 24)

                    self.assertEqual(res["callsWhileHidden"], 0)
                    self.assertGreaterEqual(res["callsAfterVisible"], 1)
                    self.assertEqual(res["callsAfterClose"], 0)

                    self.assertIn("过了时间，这组数字不能用了。", res["expiredText"])
                    self.assertIn("换一组", res["expiredText"])
                    self.assertEqual(res["refreshedCode"], "654321")

                    self.assertIn("暂时连不上策划台，等一会儿再试。", res["offlineErrorText"])
                    self.assertIn("再试一次", res["offlineErrorText"])
                    self.assertNotIn("retry_later", res["offlineErrorText"])

                    self.assertNotIn("稍后再跑", res["outdatedErrorText"])
                    self.assertIn("电脑端版本旧了", res["outdatedErrorText"])
                    self.assertNotIn("desktop_outdated", res["outdatedErrorText"])

                    self.assertEqual(res["openAfterLeave"], 0)
                    self.assertEqual(res["callsAfterLeave"], 0)

                    self.assertIn("连上了，新拍的会自己传", res["toastAfterConnect"])
                    self.assertEqual(res["d10AfterConnect"], 0)
                    self.assertNotEqual(res["tripBadgeAfterConnect"], "等连上")
                finally:
                    server.shutdown()
                    server.server_close()
                    ctrl_srv.shutdown()
                    ctrl_srv.server_close()


if __name__ == "__main__":
    unittest.main()

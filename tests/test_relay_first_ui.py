"""S03c tests for studio/static/pages/relay-first.js (listen & changed right column)."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from http.server import ThreadingHTTPServer
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from atomic_write import write_json_atomic
from bridge.openclaw_product_contract import video_digest
from creative import speech_first, spoken_batch_roughcut as batch
from media import file_sha256
from studio import speech as studio_speech
from studio.constants import RUN_RECORD_SCHEMA
from studio.desk import cli
from studio.desk.sessions import issue_session
from studio.direct.handoff_contract import run_record_path, selection_root
from studio.project_store import ProjectStore
from studio.script_sheet import service as script_service
from studio.server import StudioApplication

RELAY_FIRST_JS = ROOT / "studio" / "static" / "pages" / "relay-first.js"


class _MemoryMCP:
    """In-memory Concat MCP double that persists concat.json to disk."""

    def __init__(self, *args, **kwargs):
        self.media, self.clips = [], []
        self.tracks = [{"id": "v", "index": 0}]
        self.durations = {}
        self.fps = 25.0
        self.width = 160
        self.height = 90

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def call(self, tool, args, **kwargs):
        if tool == "project_create":
            video = args["video"]
            self.fps = video["rateNum"] / video["rateDen"]
            self.width, self.height = video["width"], video["height"]
            (Path(args["location"]) / args["name"]).mkdir(parents=True, exist_ok=True)
            return {"timeline": {"tracks": self.tracks}}
        if tool == "media_import":
            path = args["file"]
            info = batch.probe_media(Path(path))
            v = next(s for s in info["streams"] if s["codec_type"] == "video")
            dur = float(v.get("duration") or info["format"]["duration"])
            mid = str(len(self.media))
            self.media.append({"id": mid, "path": path, "duration": dur})
            self.durations[mid] = dur
            return {"createdId": mid, "media": self.media}
        if tool == "clip_add":
            mid = args["mediaId"]
            dur = self.durations[mid]
            self.clips.append({
                "kind": "video", "track": args["trackId"], "media": mid,
                "sourceStart": 0.0, "start": args["start"], "end": args["start"] + dur,
            })
            return {"createdId": str(len(self.clips) - 1)}
        if tool == "clip_trim":
            clip = self.clips[int(args["clipId"])]
            clip[args["edge"]] += args["delta"]
            if args["edge"] == "start":
                clip["sourceStart"] += args["delta"]
        elif tool == "clips_move":
            for move in args["moves"]:
                clip = self.clips[int(move["clipId"])]
                clip["end"] += move["start"] - clip["start"]
                clip["start"] = move["start"]
        elif tool == "captions_add":
            self.tracks.append({"id": "text", "index": 1})
            self.clips.extend(dict(c, kind="text", track="text") for c in args["captions"])
        elif tool == "project_save":
            for clip in self.clips:
                if clip["kind"] == "video":
                    clip["duration"] = clip["end"] - clip["start"]
            state = {
                "project": {"fps": self.fps, "width": self.width, "height": self.height},
                "media": self.media,
                "timeline": {
                    "tracks": self.tracks, "clips": self.clips,
                    "duration": max((c["end"] for c in self.clips), default=0.0),
                },
            }
            write_json_atomic(Path(args["path"]) / "concat.json", state, random_temp=True, cleanup="error")
        elif tool in ("timeline_read", "project_open"):
            return json.loads((Path(args["path"]) / "concat.json").read_text(encoding="utf-8"))
        elif tool != "project_close":
            raise AssertionError(f"unexpected tool: {tool}")
        return {}


class _RichFakeProvider:
    """Fake ASR provider emitting a pause, a filler ('就是说'), and a complete repeated sentence."""

    name = "fake_asr"
    api_key = "sk-test-secret"

    def __init__(self, segments: list[dict]):
        self.segments = segments
        self.submits: list[str] = []

    def submit(self, audio_path: Path, *, language=None) -> str:
        tid = f"task_{len(self.submits) + 1}"
        self.submits.append(tid)
        return tid

    def fetch(self, task_id: str, *, language=None, should_stop=None):
        words = [w for seg in self.segments for w in (seg.get("words") or [])]
        return {
            "provider": self.name,
            "language": language or "zh",
            "segments": self.segments,
            "words": words,
        }


def _words(text: str, start: float, end: float) -> list[dict]:
    chars = list(text)
    step = (end - start) / max(1, len(chars))
    return [
        {"text": ch, "start": round(start + i * step, 3), "end": round(start + (i + 1) * step, 3)}
        for i, ch in enumerate(chars)
    ]


def _seg(idx: int, start: float, end: float, text: str) -> dict:
    return {"id": idx, "start_sec": start, "end_sec": end, "text": text, "words": _words(text, start, end)}


def _resolve_playwright():
    try:
        from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
        node, module = _resolve_node_and_playwright()
        executable = _resolve_browser_executable()
    except Exception as exc:
        pytest.skip(f"Playwright unavailable: {exc}")
    if not node or not module:
        pytest.skip("Node Playwright unavailable")
    return node, module, executable


def _run_node(node: str, script: str, args: list[str], *, timeout: int = 120) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        [node, "--input-type=module", "-e", script, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"node failed (rc={proc.returncode})\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc


def _make_take_with_pause(path: Path, *, duration: float = 7.6, pause: tuple[float, float] = (1.6, 2.6),
                          seed: int = 202, size: str = "320x180", color: str = "0x1d3b42") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    p0, p1 = pause
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-nostdin",
        "-f", "lavfi", "-i", f"color=c={color}:s={size}:r=25:d={duration}",
        "-f", "lavfi", "-i", f"anoisesrc=d={duration}:c=pink:r=48000:a=0.35:s={seed}",
        "-af", f"volume=enable='between(t,{p0},{p1})':volume=0",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-color_trc", "bt709", "-color_primaries", "bt709", "-colorspace", "bt709",
        "-r", "25", "-c:a", "aac", "-ar", "48000", "-ac", "1",
        str(path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60)
    return path


def _wait_for(predicate, *, timeout: float = 35.0, interval: float = 0.1):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for condition; last={last!r}")


def _start_studio(tmp_path: Path, monkeypatch, *, provider=None):
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    music_root = tmp_path / "music"
    workspace_dir = media_root / "desk-workspace"
    project_dir = media_root / "projects" / "relay-first-demo"
    for d in (workspace_dir, project_dir, music_root):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music_root))

    app = StudioApplication(ProjectStore(state_dir))
    if provider is not None:
        app.speech_provider = provider
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    app.server = server
    server.desk_sessions = issue_session(state_dir, base_url + "/")
    cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
    cookie_name, cookie_value = cookie_pair.split("=", 1)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
    headers = {"X-Content-OS-CSRF": csrf, "Cookie": cookie_pair, "Origin": base_url, "Content-Type": "application/json"}

    def stop():
        studio_speech.stop_watcher(app)
        server.shutdown()
        server.server_close()

    return {
        "app": app,
        "server": server,
        "base_url": base_url,
        "port": port,
        "cookie_name": cookie_name,
        "cookie_value": cookie_value,
        "headers": headers,
        "media_root": media_root,
        "state_dir": state_dir,
        "workspace_dir": workspace_dir,
        "project_dir": project_dir,
        "stop": stop,
    }


def _create_project(app, project_dir: Path, *, title: str = "夜景通勤",
                    platform: str = "城市夜晚", script_text: str = "第一句。",
                    editor: str = "concat") -> dict:
    proj = app.store.create_project(title=title, platform=platform, local_workspace=str(project_dir))
    if script_text:
        script_service.save_draft(app, proj["id"], base_version=1, text=script_text, actor="user")
    choice = app.video_editor_choice(proj["id"])
    if choice["editor"] != editor:
        app.video_editor_choice(proj["id"], {"editor": editor, "revision": choice["revision"]})
    return app.store.get_project(proj["id"])


def _seed_local_ready_run(env: dict, project: dict, take_path: Path, segments: list[dict], *, script_text: str) -> tuple[str, dict]:
    """Start a real speech run with the fake provider and wait until v1 is ready."""
    app = env["app"]
    app.speech_provider = _RichFakeProvider(segments)
    port = env["port"]
    headers = env["headers"]
    status, start_res = cli._request(
        port, "/api/desk/run/speech.start",
        body={"projectId": project["id"], "takes": [{"name": take_path.name}]},
        headers=headers,
    )
    if status == 428:
        ask_id = start_res["askId"]
        s2, r2 = cli._request(
            port, "/api/desk/run/asks.decide",
            body={"askId": ask_id, "decision": "approve"},
            headers=headers,
        )
        assert s2 == 200, r2
    else:
        assert status == 200, start_res

    def _state():
        _, res = cli._request(port, "/api/desk/run/speech.show",
                              body={"projectId": project["id"]}, headers=headers)
        return res.get("data")

    def _ready_or_asking():
        d = _state()
        if d and d.get("state") in ("asking", "ready", "failed"):
            return d
        return None

    snap = _wait_for(_ready_or_asking)
    if snap["state"] == "asking":
        ask_id = snap["ask"]["askId"]
        s2, r2 = cli._request(
            port, "/api/desk/run/asks.decide",
            body={"askId": ask_id, "decision": "approve"},
            headers=headers,
        )
        assert s2 == 200, r2
        snap = _wait_for(lambda: (d := _state()) if (d and d.get("state") in ("ready", "failed")) else None)
    assert snap["state"] == "ready", f"expected ready, got {snap.get('state')} fail={snap.get('fail')}"
    return snap["runId"], snap


def _load_edl(env: dict, project_id: str, run_id: str, version: int) -> dict:
    p = env["project_dir"] / "draft-project" / "speech" / run_id / str(version) / "spoken-edl.json"
    assert p.is_file(), f"expected spoken-edl.json for version {version} at {p}"
    return json.loads(p.read_text(encoding="utf-8"))


def _build_bars(n: int = 170) -> list[dict]:
    bars = []
    for i in range(n):
        env_h = 0.25 + 0.65 * abs(math.sin(i * 0.23)) * (0.55 + 0.45 * math.sin(i * 0.07 + 0.5))
        if i < 6 or i > 163:
            env_h *= 0.45
        cut = (32 <= i <= 41) or (66 <= i <= 76) or (118 <= i <= 126) or (i % 19 == 0 and 15 < i < 155)
        bars.append({"h": round(max(0.12, min(0.95, env_h)), 2), "cut": bool(cut)})
    return bars


@pytest.fixture(autouse=True)
def offline_concat(monkeypatch):
    monkeypatch.setattr(batch.concat_adapter, "_require_app", lambda app: None)
    monkeypatch.setattr(batch.concat_adapter, "ConcatMCP", _MemoryMCP)


def test_relay_first_static_contract():
    assert RELAY_FIRST_JS.is_file(), "studio/static/pages/relay-first.js missing"
    src = RELAY_FIRST_JS.read_text(encoding="utf-8")
    assert "export async function mount(" in src or "export function mount(" in src
    assert "sheet" in src and "/ui/desk.js" in src
    # Never redefine bare shared classes or fetch speech.show directly.
    assert "speech.show" not in src
    assert "relay-listen" in src and "relay-changed" in src
    for banned in (".steps{", ".player{", ".wave{", ".two{", ".dock{", ".port{", ".mini{", ".lines{", ".hd{", ".tag{", ".stage{"):
        assert banned not in src, f"banned bare class {banned}"
    assert "keepalive" in src
    # Slot must be declared in speech.show spec now that relay-first.js exists.
    bindings = {spec["op"]: spec for spec, _ in studio_speech.script_bindings()}
    assert bindings["speech.show"].get("slots") == [{"screen": "relay", "name": "listen", "module": "relay-first"}]


def test_relay_first_field_contract_from_real_server(tmp_path: Path, monkeypatch):
    """Compare every field of speech.show listen/cuts/script.changed returned by the real server."""
    env = _start_studio(tmp_path, monkeypatch)
    try:
        proj = _create_project(
            env["app"], env["project_dir"],
            script_text="第一句话讲清楚。第二句话说完整。",
        )
        take = _make_take_with_pause(env["project_dir"] / "take-01.mp4", duration=7.8, pause=(1.6, 2.6))
        segments = [
            _seg(0, 0.1, 0.7, "就是说"),
            _seg(1, 0.8, 1.5, "第一句话讲清楚。"),
            _seg(2, 2.7, 4.1, "第二句话说完整。"),
            _seg(3, 4.3, 5.7, "第二句话说完整。"),
        ]
        _run_id, snap = _seed_local_ready_run(env, proj, take, segments, script_text="第一句话讲清楚。第二句话说完整。")

        expected_cut_keys = {
            "id", "kind", "takeNo", "start", "end", "at", "firstAt", "text",
            "state", "again", "actions", "chosen",
        }
        expected_listen_keys = expected_cut_keys | {"why"}
        assert snap["cuts"], "expected real cuts from pause/filler/retake"
        assert snap["listen"], "expected real listen items from filler/retake"
        for row in snap["cuts"]:
            assert set(row.keys()) == expected_cut_keys, row
        for row in snap["listen"]:
            assert set(row.keys()) == expected_listen_keys, row
            if row["again"] is not None:
                assert set(row["again"].keys()) == {"takeNo", "start", "end", "at"}
        assert set(snap["script"].keys()) >= {"version", "changed"}
        assert snap["script"]["changed"] is None

        # Mutate script to verify script.changed exact keys.
        script_service.save_draft(
            env["app"], proj["id"], base_version=snap["script"]["version"],
            text="第一句话改过啦。第二句话说完整。", actor="user",
        )
        _, after = cli._request(env["port"], "/api/desk/run/speech.show",
                                body={"projectId": proj["id"]}, headers=env["headers"])
        changed = after["data"]["script"]["changed"]
        assert changed is not None
        assert set(changed.keys()) == {"toVersion", "lines", "canRecut"}
        assert changed["lines"], changed
        for ln in changed["lines"]:
            assert set(ln.keys()) == {"no", "kind", "was", "now"}
    finally:
        env["stop"]()


def test_relay_first_real_e2e_filler_longer_and_retake(tmp_path: Path, monkeypatch):
    """Real server + fake ASR + real browser: cut '就是说', lengthen a pause by 0.2s, keep retake pass 1, verify EDL on disk."""
    node, module, executable = _resolve_playwright()
    env = _start_studio(tmp_path, monkeypatch)
    try:
        script_text = "第一句话讲清楚。第二句话说完整。"
        proj = _create_project(env["app"], env["project_dir"], script_text=script_text)
        take = _make_take_with_pause(env["project_dir"] / "take-01.mp4", duration=7.8, pause=(1.8, 2.8))
        segments = [
            _seg(0, 0.1, 0.6, "就是说"),
            _seg(1, 0.7, 1.6, "第一句话讲清楚。"),
            _seg(2, 2.9, 4.3, "第二句话说完整。"),
            _seg(3, 4.5, 5.9, "第二句话说完整。"),
        ]
        run_id, v1_snap = _seed_local_ready_run(env, proj, take, segments, script_text=script_text)
        v1_filler = next((c for c in v1_snap["listen"] if c["kind"] == "filler" and "就是说" in c["text"]), None)
        v1_retake = next((c for c in v1_snap["listen"] if c["kind"] == "retake" and "twice" in c["actions"]), None)
        v1_pause = next((c for c in v1_snap["cuts"] if c["kind"] == "pause" and c["state"] == "cut"), None)
        assert v1_filler is not None, v1_snap["listen"]
        assert v1_retake is not None, v1_snap["listen"]
        assert v1_pause is not None, v1_snap["cuts"]
        v1_seconds = float(v1_snap["first"]["seconds"])
        v1_filler_len = float(v1_filler["end"] - v1_filler["start"])

        js = r"""
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));

  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  await page.waitForSelector('[data-design-id="relay-listen"]', {timeout: 15000});
  await page.waitForFunction(() => document.body.innerText.includes('就是说'), null, {timeout: 15000});

  // Verify real non-zero geometry.
  const geo = await page.evaluate(() => {
    const l = document.querySelector('[data-design-id="relay-listen"]').getBoundingClientRect();
    const c = document.querySelector('[data-design-id="relay-changed"]').getBoundingClientRect();
    return {lw: l.width, lh: l.height, cw: c.width, ch: c.height, cTop: c.top, lBottom: l.bottom};
  });
  if (!(geo.lw > 200 && geo.lh > 80 && geo.cw > 200 && geo.ch > 40 && geo.cTop >= geo.lBottom)) {
    throw new Error('bad geometry: ' + JSON.stringify(geo));
  }

  // 1) Click '去掉' on '就是说' filler row.
  const fillerRow = page.locator('[data-design-id="relay-listen"] li', {hasText: '就是说'}).first();
  await fillerRow.getByRole('button', {name: '去掉'}).click();
  // Immediately marked as selected before 1.5s debounce fires.
  const pressed = await fillerRow.getByRole('button', {name: '去掉'}).getAttribute('aria-pressed');
  if (pressed !== 'true') throw new Error('filler cut button not immediately pressed');

  // 2) Within 1.5s, open '看全部', filter '停顿', click '放长一点' on the first pause cut.
  await page.getByRole('button', {name: '看全部'}).click();
  await page.waitForSelector('dialog.desk-sheet', {timeout: 5000});
  await page.locator('dialog.desk-sheet').getByRole('button', {name: /停顿/}).click();
  await page.locator('dialog.desk-sheet li').first().getByRole('button', {name: '放长一点'}).click();
  await page.locator('dialog.desk-sheet button[aria-label="关闭"]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.desk-sheet'));

  // Wait for '正在重剪' status and then v2 ready.
  await page.waitForFunction(() => document.body.innerText.includes('你改了 2 处，正在重剪') || document.body.innerText.includes('第 2 版剪好了'), null, {timeout: 25000});
  await page.waitForFunction(() => document.body.innerText.includes('第 2 版剪好了'), null, {timeout: 35000});

  // 3) Now open '听两遍' on the retake row and choose '用第一遍' -> v3 keeps first pass & deletes second pass.
  const retakeRow = page.locator('[data-design-id="relay-listen"] li').filter({has: page.getByRole('button', {name: '听两遍'})}).first();
  if (await retakeRow.getByRole('button', {name: '用第一遍'}).count() !== 1) {
    throw new Error('retake main row missing 用第一遍 button');
  }
  if (await retakeRow.getByRole('button', {name: '用第二遍'}).count() !== 1) {
    throw new Error('retake main row missing 用第二遍 button');
  }
  if (await retakeRow.getByRole('button', {name: '去掉'}).count() !== 0) {
    throw new Error('retake main row must not label cut as 去掉');
  }
  await retakeRow.getByRole('button', {name: '听两遍'}).click();
  await page.waitForSelector('dialog.desk-sheet', {timeout: 5000});
  const sheetText = await page.locator('dialog.desk-sheet').innerText();
  if (!sheetText.includes('第一遍') || !sheetText.includes('第二遍')) {
    throw new Error('twice sheet missing passes: ' + sheetText);
  }
  await page.locator('dialog.desk-sheet').getByRole('button', {name: '用第一遍'}).click();
  await page.waitForFunction(() => document.body.innerText.includes('第 3 版剪好了'), null, {timeout: 35000});

  // Verify '全部剪点' reflects '留第一遍' and active '用第一遍' without rendering '听两遍'.
  await page.getByRole('button', {name: '看全部'}).click();
  await page.waitForSelector('dialog.desk-sheet li', {timeout: 5000});
  await page.locator('dialog.desk-sheet').getByRole('button', {name: /重说/}).click();
  const retakeAllRow = page.locator('dialog.desk-sheet li').first();
  const retakeAllTxt = await retakeAllRow.innerText();
  if (!retakeAllTxt.includes('留第一遍')) {
    throw new Error('all-cuts sheet retake missing 留第一遍: ' + retakeAllTxt);
  }
  if (await retakeAllRow.getByRole('button', {name: '用第一遍'}).getAttribute('aria-pressed') !== 'true') {
    throw new Error('all-cuts sheet retake 用第一遍 not pressed');
  }
  if (await page.locator('dialog.desk-sheet').getByRole('button', {name: '听两遍'}).count() !== 0) {
    throw new Error('all-cuts sheet must not render 听两遍');
  }
  await page.locator('dialog.desk-sheet button[aria-label="关闭"]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.desk-sheet'));

  if (errors.length) throw new Error('page errors: ' + errors.join('; '));
  console.log('OK');
} finally {
  await browser.close();
}
"""
        _run_node(node, js, [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"], proj["id"]])

        _, v3_res = cli._request(env["port"], "/api/desk/run/speech.show",
                                 body={"projectId": proj["id"]}, headers=env["headers"])
        v3 = v3_res["data"]
        assert v3["version"] == 3
        ledger = json.loads((env["state_dir"] / "speech" / proj["id"] / f"{run_id}.json").read_text(encoding="utf-8"))
        assert ledger["decisions"][v1_filler["id"]] == "cut"
        assert ledger["decisions"][v1_pause["id"]] == "longer"
        assert ledger["decisions"][v1_retake["id"]] == "first"
        # Verify on-disk cut records match decisions: filler cut, retake chose first pass (second pass cut).
        cut_by_id = {c["id"]: c for c in v3["cuts"]}
        assert cut_by_id[v1_filler["id"]]["state"] == "cut"
        assert cut_by_id[v1_retake["id"]]["chosen"] == "first"
        assert cut_by_id[v1_retake["id"]]["state"] == "cut"
        # Verify v3 EDL exists strictly at version 3, keeps first pass source range, and removes second pass.
        edl = _load_edl(env, proj["id"], run_id, 3)
        clips = edl.get("clips") or []
        assert clips, edl
        first_start, first_end = float(v1_retake["start"]), float(v1_retake["end"])
        second_start, second_end = float(v1_retake["again"]["start"]), float(v1_retake["again"]["end"])

        def _overlap_sec(lo: float, hi: float) -> float:
            total = 0.0
            for clip in clips:
                cs = float(clip["source_start_sec"])
                ce = float(clip["source_end_sec"])
                ov = min(hi, ce) - max(lo, cs)
                if ov > 0:
                    total += ov
            return total

        first_cov = _overlap_sec(first_start, first_end)
        second_cov = _overlap_sec(second_start, second_end)
        assert first_cov >= (first_end - first_start) - 0.15, (
            f"first pass [{first_start}, {first_end}] not preserved in v3 EDL: cov={first_cov}, clips={clips}"
        )
        assert second_cov <= 0.12, (
            f"second pass [{second_start}, {second_end}] not removed in v3 EDL: cov={second_cov}, clips={clips}"
        )
        first_len = first_end - first_start
        second_len = second_end - second_start
        expected_v3 = v1_seconds - v1_filler_len + 0.2 + (first_len - second_len)
        assert float(v3["first"]["seconds"]) == pytest.approx(expected_v3, abs=0.25)
    finally:
        env["stop"]()


def test_relay_first_real_e2e_tail_longer_and_keep_revert(tmp_path: Path, monkeypatch):
    """Real server + fake ASR + real browser: tail '放长一点' extends EDL on disk by 0.2s, v1 stays untouched, '留着' restores v1."""
    node, module, executable = _resolve_playwright()
    env = _start_studio(tmp_path, monkeypatch)
    try:
        script_text = "第一句话讲清楚。第二句话说完整。"
        proj = _create_project(env["app"], env["project_dir"], script_text=script_text)
        take = _make_take_with_pause(env["project_dir"] / "take-tail.mp4", duration=5.2, pause=(1.0, 2.0), seed=215)
        # Clip 0 ends before a silent pause gap (safe to extend by 0.2s without touching any deleted retake).
        orig_build_spec = studio_speech._build_delivery_spec
        monkeypatch.setattr(
            studio_speech,
            "_build_delivery_spec",
            lambda takes: {**orig_build_spec(takes), "word_tail_sec": 0.2},
        )
        segments = [
            _seg(0, 0.10, 0.98, "第一句话讲清楚。"),
            _seg(1, 2.10, 3.40, "第二句话说完整。"),
        ]
        run_id, v1_snap = _seed_local_ready_run(env, proj, take, segments, script_text=script_text)
        v1_tail = next((c for c in v1_snap["listen"] if c["kind"] == "tail"), None)
        assert v1_tail is not None, v1_snap["listen"]
        assert v1_tail["why"] == "最后一个字像被切掉了"
        assert v1_tail["actions"] == ["keep", "longer"]
        assert v1_tail["chosen"] is None

        v1_edl_path = env["project_dir"] / "draft-project" / "speech" / run_id / "1" / "spoken-edl.json"
        assert v1_edl_path.is_file()
        v1_edl_bytes = v1_edl_path.read_bytes()
        v1_edl = json.loads(v1_edl_bytes.decode("utf-8"))

        js = r"""
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));

  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  await page.waitForSelector('[data-design-id="relay-listen"]', {timeout: 15000});
  await page.waitForFunction(() => document.body.innerText.includes('最后一个字像被切掉了'), null, {timeout: 15000});

  // 1) Click '放长一点' on the tail row -> wait for v2 ready.
  const tailRow = page.locator('[data-design-id="relay-listen"] li', {hasText: '最后一个字像被切掉了'}).first();
  await tailRow.getByRole('button', {name: '放长一点'}).click();
  await page.waitForFunction(() => document.body.innerText.includes('第 2 版剪好了'), null, {timeout: 35000});

  // Tail row must remain visible with '放长一点' selected so the user can revert.
  const v2TailRow = page.locator('[data-design-id="relay-listen"] li', {hasText: '最后一个字像被切掉了'}).first();
  const pressedLonger = await v2TailRow.getByRole('button', {name: '放长一点'}).getAttribute('aria-pressed');
  if (pressedLonger !== 'true') throw new Error('v2 tail longer button not pressed');

  // 2) Click '留着' on the same tail row -> wait for v3 ready.
  await v2TailRow.getByRole('button', {name: '留着'}).click();
  await page.waitForFunction(() => document.body.innerText.includes('第 3 版剪好了'), null, {timeout: 35000});

  if (errors.length) throw new Error('page errors: ' + errors.join('; '));
  console.log('OK');
} finally {
  await browser.close();
}
"""
        _run_node(node, js, [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"], proj["id"]])

        # Verify v1 EDL file on disk was never modified.
        assert v1_edl_path.read_bytes() == v1_edl_bytes

        # Verify v2 EDL on disk: clip 0 source_end_sec +0.2s (<= 1 frame diff), total +0.2s, next clip start unchanged.
        v2_edl = _load_edl(env, proj["id"], run_id, 2)
        assert v2_edl["clips"][0]["source_end_sec"] == pytest.approx(v1_edl["clips"][0]["source_end_sec"] + 0.2, abs=0.042)
        assert v2_edl["duration_sec"] == pytest.approx(v1_edl["duration_sec"] + 0.2, abs=0.042)
        assert v2_edl["clips"][1]["source_start_sec"] == v1_edl["clips"][1]["source_start_sec"]

        # Verify v3 EDL on disk matches v1 clip-for-clip, and speech.show retains same tail id with chosen="keep".
        v3_edl = _load_edl(env, proj["id"], run_id, 3)
        assert v3_edl["clips"] == v1_edl["clips"]
        assert v3_edl["duration_sec"] == v1_edl["duration_sec"]

        _, show_res = cli._request(env["port"], "/api/desk/run/speech.show",
                                   body={"projectId": proj["id"]}, headers=env["headers"])
        v3 = show_res["data"]
        assert v3["version"] == 3
        v3_tail = next((c for c in v3["listen"] if c["id"] == v1_tail["id"]), None)
        assert v3_tail is not None, v3["listen"]
        assert v3_tail["chosen"] == "keep"
    finally:
        env["stop"]()


def test_relay_first_offline_retry_and_flush_on_navigate(tmp_path: Path, monkeypatch):
    """Offline click retains selection & shows retry; reconnect retries ok; click + immediate navigate still saves."""
    node, module, executable = _resolve_playwright()
    env = _start_studio(tmp_path, monkeypatch)
    try:
        script_text = "第一句话讲清楚。第二句话说完整。"
        proj = _create_project(env["app"], env["project_dir"], script_text=script_text)
        take = _make_take_with_pause(env["project_dir"] / "take-01.mp4", duration=7.8, pause=(1.8, 2.8))
        segments = [
            _seg(0, 0.1, 0.6, "就是说"),
            _seg(1, 0.7, 1.6, "第一句话讲清楚。"),
            _seg(2, 2.9, 4.3, "第二句话说完整。"),
        ]
        run_id, v1_snap = _seed_local_ready_run(env, proj, take, segments, script_text=script_text)
        filler = next(c for c in v1_snap["listen"] if c["kind"] == "filler")

        js = r"""
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => document.body.innerText.includes('就是说'), null, {timeout: 15000});

  // Fail speech.cuts once via route abort to simulate disconnect.
  let blockCuts = true;
  let seenCalls = 0;
  await page.route('**/api/desk/run/speech.cuts', route => {
    seenCalls++;
    if (blockCuts) return route.abort('failed');
    return route.continue();
  });

  const fillerRow = page.locator('[data-design-id="relay-listen"] li', {hasText: '就是说'}).first();
  await fillerRow.getByRole('button', {name: '去掉'}).click();
  await page.waitForFunction(() => document.body.innerText.includes('再试一次'), null, {timeout: 10000});
  // Selection MUST still be highlighted!
  if (await fillerRow.getByRole('button', {name: '去掉'}).getAttribute('aria-pressed') !== 'true') {
    throw new Error('selection lost on network failure');
  }

  // Reconnect and click retry.
  blockCuts = false;
  await page.locator('[data-design-id="relay-listen"]').getByRole('button', {name: '再试一次'}).click();
  await page.waitForFunction(() => document.body.innerText.includes('第 2 版剪好了'), null, {timeout: 35000});
  if (seenCalls < 2) throw new Error('expected at least 2 calls, got ' + seenCalls);

  // Revert choice ('留着') and IMMEDIATELY navigate away before 1.5s timer expires!
  const row2 = page.locator('[data-design-id="relay-listen"] li', {hasText: '就是说'}).first();
  await row2.getByRole('button', {name: '留着', exact: true}).click();
  await page.evaluate(() => { location.hash = 'view=projects'; });
  await page.waitForFunction(() => document.body.innerText.includes('项目') && !document.querySelector('[data-design-id="relay-listen"]'), null, {timeout: 10000});
  // Wait briefly for server to finish the flushed keepalive write.
  await page.waitForTimeout(1500);
  console.log('OK');
} finally {
  await browser.close();
}
"""
        _run_node(node, js, [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"], proj["id"]])

        def _v3_decision():
            ledger = json.loads((env["state_dir"] / "speech" / proj["id"] / f"{run_id}.json").read_text(encoding="utf-8"))
            if ledger.get("decisions", {}).get(filler["id"]) == "keep":
                return ledger
            return None

        ledger = _wait_for(_v3_decision, timeout=20.0)
        assert ledger["decisions"][filler["id"]] == "keep"
    finally:
        env["stop"]()


def test_relay_first_timed_out_cut_reconciles_after_server_commits(tmp_path: Path, monkeypatch):
    """A submitted cut can finish after the browser loses its response."""
    node, module, executable = _resolve_playwright()
    env = _start_studio(tmp_path, monkeypatch)
    try:
        script_text = "第一句话讲清楚。第二句话说完整。"
        proj = _create_project(env["app"], env["project_dir"], script_text=script_text)
        take = _make_take_with_pause(env["project_dir"] / "take-01.mp4", duration=7.8, pause=(1.8, 2.8))
        segments = [
            _seg(0, 0.1, 0.6, "就是说"),
            _seg(1, 0.7, 1.6, "第一句话讲清楚。"),
            _seg(2, 2.9, 4.3, "第二句话说完整。"),
        ]
        run_id, v1 = _seed_local_ready_run(env, proj, take, segments, script_text=script_text)
        filler = next(c for c in v1["listen"] if c["kind"] == "filler")
        js = r"""
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  let revealVersion = false;
  let writes = 0;
  let initialSnapshot;
  await page.route('**/api/desk/run/speech.show', async route => {
    if (revealVersion) return route.continue();
    const response = await route.fetch();
    const json = await response.json();
    await route.fulfill({response, json: initialSnapshot ??= json});
  });
  await page.route('**/api/desk/run/speech.cuts', async route => {
    writes++;
    const response = await route.fetch();
    if (!response.ok()) throw new Error('speech.cuts never reached the server');
    // Leave the browser's request unanswered so its own timeout fires.
  });

  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  const card = page.locator('[data-design-id="relay-listen"]');
  const cut = card.locator('[data-rlf-act="cut"]', {hasText: '去掉'});
  const retry = card.getByRole('button', {name: '再试一次'});
  await cut.click();
  await retry.waitFor({timeout: 25000});
  if (await cut.getAttribute('aria-pressed') !== 'true') throw new Error('timed-out selection lost before reconciliation');
  if (!(await card.getByRole('alert').innerText()).includes('等了太久')) throw new Error('expected a request timeout');

  revealVersion = true;
  // The next real speech.show poll reads the server's confirmed next version.
  await page.waitForFunction(() => document.body.innerText.includes('第 2 版剪好了'), null, {timeout: 30000});
  await retry.waitFor({state: 'hidden', timeout: 5000});
  if (await cut.getAttribute('aria-pressed') !== 'true' || await card.getByRole('alert').count()) {
    throw new Error('confirmed cut must stay selected with no error');
  }
  if (writes !== 1) throw new Error(`unexpected cut writes: ${writes}`);
} finally {
  await browser.close();
}
"""
        _run_node(node, js, [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"], proj["id"]])
        ledger = json.loads((env["state_dir"] / "speech" / proj["id"] / f"{run_id}.json").read_text(encoding="utf-8"))
        assert ledger["version"] == 2
        assert ledger["decisions"][filler["id"]] == "cut"
    finally:
        env["stop"]()


def test_relay_first_script_changed_recut_and_refining_readonly(tmp_path: Path, monkeypatch):
    """Edit two script lines -> shows exact 2 lines -> recut bumps to v2; when refining, buttons are hidden."""
    node, module, executable = _resolve_playwright()
    env = _start_studio(tmp_path, monkeypatch)
    try:
        proj = _create_project(
            env["app"], env["project_dir"],
            script_text="第一句旧话。\n第二句不变。\n第三句旧话。",
        )
        take = _make_take_with_pause(env["project_dir"] / "take-01.mp4", duration=6.0, pause=(1.8, 2.8))
        segments = [
            _seg(0, 0.1, 1.5, "第一句旧话。"),
            _seg(1, 2.9, 4.2, "第二句不变。"),
            _seg(2, 4.3, 5.5, "第三句旧话。"),
        ]
        run_id, snap = _seed_local_ready_run(env, proj, take, segments, script_text="第一句旧话。\n第二句不变。\n第三句旧话。")
        # Edit two non-adjacent sentences so segment IDs are carried and _diff_script emits 2 edit lines.
        script_service.save_draft(
            env["app"], proj["id"], base_version=snap["script"]["version"],
            text="第一句新话。\n第二句不变。\n第三句新话。", actor="user",
        )

        js = r"""
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  await page.waitForSelector('[data-design-id="relay-changed"]', {timeout: 15000});
  await page.waitForFunction(() => document.querySelector('[data-design-id="relay-changed"]').innerText.includes('改了 2 句'), null, {timeout: 15000});
  const txt = await page.locator('[data-design-id="relay-changed"]').innerText();
  if (!txt.includes('第一句旧话。') || !txt.includes('第一句新话。') || !txt.includes('第三句旧话。') || !txt.includes('第三句新话。')) {
    throw new Error('diff lines wrong: ' + txt);
  }
  if (txt.includes('第二句不变。')) {
    throw new Error('unchanged line leaked into diff: ' + txt);
  }
  if (txt.includes('策划台')) {
    throw new Error('local script must not mention 策划台: ' + txt);
  }
  await page.locator('[data-design-id="relay-changed"]').getByRole('button', {name: '按新稿重剪'}).click();
  await page.waitForFunction(() => document.body.innerText.includes('第 2 版剪好了'), null, {timeout: 35000});
  console.log('OK');
} finally {
  await browser.close();
}
"""
        _run_node(node, js, [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"], proj["id"]])

        # Now mark ledger as refining + change script again -> NO recut button and NO cut buttons!
        ledger_path = env["state_dir"] / "speech" / proj["id"] / f"{run_id}.json"
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        ledger["state"] = "refining"
        ledger["openedAt"] = datetime.now(timezone.utc).isoformat()
        ledger["listen"] = [{
            "id": "ln_demo_1", "kind": "filler", "takeNo": 1, "start": 0.1, "end": 0.6,
            "at": 0.1, "firstAt": 0.1, "text": "就是说", "state": "kept", "again": None,
            "why": "口水词", "actions": ["cut", "keep"], "chosen": None,
        }]
        write_json_atomic(ledger_path, ledger, mode=0o600)
        cur_ver = script_service.read_sheet(env["app"], proj["id"], "script")["version"]
        script_service.save_draft(
            env["app"], proj["id"], base_version=cur_ver,
            text="第一句再改。\n第二句不变。\n第三句新话。", actor="user",
        )
        js_ref = r"""
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  await page.waitForSelector('[data-design-id="relay-listen"]', {timeout: 15000});
  await page.waitForFunction(() => document.querySelector('[data-design-id="relay-listen"]').innerText.includes('剪点在 Concat 里改'), null, {timeout: 15000});
  const listenBtns = await page.locator('[data-design-id="relay-listen"]').getByRole('button', {name: /去掉|留着|放长一点|听两遍|用第一遍|用第二遍/}).count();
  const recutBtns = await page.locator('[data-design-id="relay-changed"]').getByRole('button', {name: '按新稿重剪'}).count();
  if (listenBtns !== 0 || recutBtns !== 0) {
    throw new Error(`refining leaked buttons: listen=${listenBtns}, recut=${recutBtns}`);
  }
  console.log('OK');
} finally {
  await browser.close();
}
"""
        _run_node(node, js_ref, [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"], proj["id"]])
    finally:
        env["stop"]()


def test_relay_first_200_cuts_fast_and_filter_and_focus_return(tmp_path: Path, monkeypatch):
    """200 cuts dialog opens in < 500ms, filters '重说' accurately, scrolls, and restores focus on close."""
    node, module, executable = _resolve_playwright()
    env = _start_studio(tmp_path, monkeypatch)
    try:
        proj = _create_project(env["app"], env["project_dir"], script_text="测试。")
        run_id = "sp_0123456789abcdef"
        media_dir = env["state_dir"] / "speech" / proj["id"] / run_id
        media_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-nostdin",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
            "-t", "2", "-c:a", "aac", "-ar", "48000", "-ac", "1",
            str(media_dir / "sound.m4a"),
        ], check=True, timeout=60)
        cuts = []
        for i in range(200):
            kind = "retake" if i % 10 == 0 else ("filler" if i % 7 == 0 else "pause")
            actions = (
                ["first", "cut", "twice"] if kind == "retake"
                else (["cut", "keep"] if kind == "filler" else ["cut", "keep", "longer"])
            )
            cuts.append({
                "id": f"c_{i:04d}", "kind": kind, "takeNo": 1,
                "start": round(i * 0.5, 2), "end": round(i * 0.5 + 0.3, 2),
                "at": round(i * 0.5, 2), "firstAt": round(i * 0.4, 2),
                "text": {"retake": f"重说第{i}句", "filler": "就是说", "pause": ""}[kind],
                "state": "cut" if kind != "filler" else "kept",
                "again": {"takeNo": 1, "start": round(i * 0.5 + 0.35, 2), "end": round(i * 0.5 + 0.65, 2), "at": round(i * 0.5 + 0.35, 2)} if kind == "retake" else None,
                "actions": actions,
                "chosen": None,
            })
        ledger = {
            "schema": 1, "runId": run_id, "projectId": proj["id"], "line": "desk",
            "version": 1, "state": "ready", "editor": "concat",
            "projectDir": str(env["project_dir"]), "mediaRoot": str(env["media_root"]),
            "takes": [{"no": 1, "name": "t1.mp4", "path": str(env["project_dir"] / "t1.mp4"),
                       "sha256": "1" * 64, "takeKey": "1" * 32, "seconds": 100.0, "state": "done"}],
            "first": {"no": 1, "seconds": 74.0, "sourceSeconds": 100.0, "removed": {"pauses": 150, "retakes": 20}},
            "sound": {"seconds": 100.0, "bars": _build_bars()},
            "listen": [], "cuts": cuts, "handledCount": 200,
            "scriptSnapshot": {"version": 1, "segments": [{"id": "s1", "text": "测试。"}]},
            "scriptText": "测试。",
            "createdAt": "2026-12-25T07:00:00Z", "updatedAt": "2026-12-25T07:05:00Z",
        }
        write_json_atomic(env["state_dir"] / "speech" / proj["id"] / f"{run_id}.json", ledger, mode=0o600)

        js = r"""
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  await page.waitForSelector('[data-design-id="relay-listen"]', {timeout: 15000});
  await page.waitForFunction(() => document.body.innerText.includes('没有要你听的'), null, {timeout: 15000});

  const openBtn = page.getByRole('button', {name: '看全部'});
  const t0 = await page.evaluate(() => performance.now());
  await openBtn.click();
  await page.waitForSelector('dialog.desk-sheet li', {timeout: 5000});
  const elapsed = await page.evaluate(start => performance.now() - start, t0);
  if (elapsed >= 500) throw new Error(`200-cut dialog took ${elapsed.toFixed(1)}ms (>= 500ms)`);

  const allCount = await page.locator('dialog.desk-sheet li').count();
  if (allCount !== 200) throw new Error(`expected 200 rows, got ${allCount}`);

  // Verify scrollable container.
  const scrollable = await page.evaluate(() => {
    const ul = document.querySelector('dialog.desk-sheet .rlf-all-list');
    return ul && ul.scrollHeight > ul.clientHeight;
  });
  if (!scrollable) throw new Error('200-cut list is not scrollable');

  // Filter '重说' -> only retake rows remain (20), rendered with '用第二遍' and no '听两遍'.
  await page.locator('dialog.desk-sheet').getByRole('button', {name: /重说/}).click();
  const retakeCount = await page.locator('dialog.desk-sheet li').count();
  if (retakeCount !== 20) throw new Error(`expected 20 retakes, got ${retakeCount}`);
  const badRow = await page.locator('dialog.desk-sheet li').evaluateAll(els => els.some(e => !e.innerText.includes('重说')));
  if (badRow) throw new Error('non-retake row present after filter');
  if (await page.locator('dialog.desk-sheet').getByRole('button', {name: '听两遍'}).count() !== 0) {
    throw new Error('all-cuts sheet must never render 听两遍');
  }
  if (await page.locator('dialog.desk-sheet li').first().getByRole('button', {name: '用第二遍'}).count() !== 1) {
    throw new Error('retake row in all-cuts sheet missing 用第二遍');
  }

  // Close dialog -> focus returns to '看全部'.
  await page.locator('dialog.desk-sheet button[aria-label="关闭"]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.desk-sheet'));
  const focused = await page.evaluate(() => document.activeElement?.textContent?.trim());
  if (focused !== '看全部') throw new Error(`focus not restored, active=${focused}`);
  console.log(`OK ${elapsed.toFixed(1)}ms`);
} finally {
  await browser.close();
}
"""
        _run_node(node, js, [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"], proj["id"]])
    finally:
        env["stop"]()


def test_relay_first_collapse_nine_chosen_zero_handled_and_actions_gating(tmp_path: Path, monkeypatch):
    """12-item listen list folds at 8, preserves expand across reload, shows all 9 chosen, displays 0 handledCount (never cuts.length), and gates ineligible actions."""
    node, module, executable = _resolve_playwright()
    env = _start_studio(tmp_path, monkeypatch)
    try:
        proj = _create_project(env["app"], env["project_dir"], script_text="测试折叠。")
        run_id = "sp_f01d1234567890ab"
        media_dir = env["state_dir"] / "speech" / proj["id"] / run_id
        media_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-nostdin",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
            "-t", "2", "-c:a", "aac", "-ar", "48000", "-ac", "1",
            str(media_dir / "sound.m4a"),
        ], check=True, timeout=60)

        def make_listen(chosen_indices: set[int]) -> list[dict]:
            items = []
            # 10 actionable items + 2 readonly reminders (indices 6, 11) in server risk order.
            for idx in range(12):
                cid = f"ln_{idx:02d}"
                if idx == 1:
                    # Non-first-eligible retake: twice sheet must NOT show fake '用第一遍'.
                    items.append({
                        "id": cid, "kind": "retake", "takeNo": 1,
                        "start": 10.0, "end": 12.0, "at": 10.0, "firstAt": 10.0,
                        "text": "不能留第一遍的重说", "state": "cut",
                        "again": {"takeNo": 1, "start": 12.5, "end": 14.5, "at": 12.5},
                        "why": "两遍都清楚，默认留后一遍",
                        "actions": ["keep", "cut", "twice"],
                        "chosen": "keep" if idx in chosen_indices else None,
                    })
                elif idx in (6, 11):
                    items.append({
                        "id": cid, "kind": "choppy" if idx == 6 else "fast", "takeNo": 1,
                        "start": float(idx * 3), "end": float(idx * 3 + 1),
                        "at": float(idx * 3), "firstAt": float(idx * 3),
                        "text": f"提醒第{idx}处", "state": "kept", "again": None,
                        "why": "这里切得太碎" if idx == 6 else "这一句语速较快",
                        "actions": [], "chosen": None,
                    })
                else:
                    items.append({
                        "id": cid, "kind": "filler", "takeNo": 1,
                        "start": float(idx * 3), "end": float(idx * 3 + 0.5),
                        "at": float(idx * 3), "firstAt": float(idx * 3),
                        "text": f"口水词{idx}", "state": "kept", "again": None,
                        "why": "像口水词，也可能是你的语气",
                        "actions": ["cut", "keep"],
                        "chosen": "cut" if idx in chosen_indices else None,
                    })
            return items

        cuts = [
            {
                "id": f"c_zero_{i}", "kind": "filler" if i < 4 else "choppy", "takeNo": 1,
                "start": float(i * 2), "end": float(i * 2 + 0.5),
                "at": float(i * 2), "firstAt": float(i * 2),
                "text": f"未删剪点{i}", "state": "kept", "again": None,
                "actions": ["cut", "keep"] if i < 4 else [],
                "chosen": None,
            }
            for i in range(5)
        ]

        ledger_path = env["state_dir"] / "speech" / proj["id"] / f"{run_id}.json"

        def write_ledger(chosen_indices: set[int]):
            ledger = {
                "schema": 1, "runId": run_id, "projectId": proj["id"], "line": "desk",
                "version": 1, "state": "ready", "editor": "concat",
                "projectDir": str(env["project_dir"]), "mediaRoot": str(env["media_root"]),
                "takes": [{"no": 1, "name": "t1.mp4", "path": str(env["project_dir"] / "t1.mp4"),
                           "sha256": "1" * 64, "takeKey": "1" * 32, "seconds": 50.0, "state": "done"}],
                "first": {"no": 1, "seconds": 50.0, "sourceSeconds": 50.0, "removed": {"pauses": 0, "retakes": 0}},
                "sound": {"seconds": 50.0, "bars": _build_bars()},
                "listen": make_listen(chosen_indices),
                "cuts": cuts,
                "handledCount": 0,
                "scriptSnapshot": {"version": 1, "segments": [{"id": "s1", "text": "测试折叠。"}]},
                "scriptText": "测试折叠。",
                "createdAt": "2026-12-25T07:00:00Z", "updatedAt": "2026-12-25T07:05:00Z",
            }
            write_json_atomic(ledger_path, ledger, mode=0o600)

        write_ledger(set())
        js_fold = r"""
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  for (const [width, height] of [[1440, 900], [390, 844]]) {
    const ctx = await browser.newContext({viewport: {width, height}});
    await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
    const page = await ctx.newPage();
    await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
    await page.waitForFunction(() => document.body.innerText.includes('要你听一下的 12 处'), null, {timeout: 15000});

    const card = page.locator('[data-design-id="relay-listen"]');
    const initialSeekCount = await card.locator('[data-rlf-seek]').count();
    if (initialSeekCount !== 8) throw new Error(`vp=${width}: expected 8 folded items, got ${initialSeekCount}`);
    const cardTxt = await card.innerText();
    if (!cardTxt.includes('实际已剪 0 处')) throw new Error(`vp=${width}: zero handledCount must show 0, got: ${cardTxt}`);
    if (!cardTxt.includes('待试听 10 处 · 只读提醒 2 处')) throw new Error(`vp=${width}: wrong counts: ${cardTxt}`);
    if (await card.getByRole('button', {name: '看全部'}).count() !== 1) throw new Error('missing 看全部 when cuts.length > 0');
    if (await card.getByRole('button', {name: '展开全部 12 处'}).count() !== 1) throw new Error('missing 展开全部 12 处');

    const overflowFolded = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    if (overflowFolded > 1) throw new Error(`vp=${width}: folded overflow=${overflowFolded}`);

    // Expand -> 12 items visible -> reload retains expanded state -> collapse returns to 8.
    await card.getByRole('button', {name: '展开全部 12 处'}).click();
    if (await card.locator('[data-rlf-seek]').count() !== 12) throw new Error('expand did not show all 12 items');
    await page.reload({waitUntil: 'domcontentloaded'});
    await page.waitForFunction(() => document.body.innerText.includes('要你听一下的 12 处'), null, {timeout: 15000});
    if (await card.locator('[data-rlf-seek]').count() !== 12) throw new Error('reload lost expanded state');
    const overflowExpanded = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    if (overflowExpanded > 1) throw new Error(`vp=${width}: expanded overflow=${overflowExpanded}`);
    await card.getByRole('button', {name: '收起'}).click();
    if (await card.locator('[data-rlf-seek]').count() !== 8) throw new Error('collapse did not return to 8 items');

    // Non-first-eligible retake: twice sheet must NOT render fake '用第一遍'.
    await card.locator('li', {hasText: '不能留第一遍的重说'}).getByRole('button', {name: '听两遍'}).click();
    await page.waitForSelector('dialog.desk-sheet', {timeout: 5000});
    const dlg = page.locator('dialog.desk-sheet');
    if (await dlg.getByRole('button', {name: '用第一遍'}).count() !== 0) {
      throw new Error('twice sheet leaked fake 用第一遍 when first not in actions');
    }
    if (await dlg.getByRole('button', {name: '用第二遍'}).count() !== 1 || await dlg.getByRole('button', {name: '留着'}).count() !== 1) {
      throw new Error('twice sheet missing expected keep/cut buttons');
    }
    await dlg.locator('button[aria-label="关闭"]').click();
    await page.waitForFunction(() => !document.querySelector('dialog.desk-sheet'));

    // All-cuts sheet: readonly item (actions=[]) must render only 试听, zero mutation buttons.
    await card.getByRole('button', {name: '看全部'}).click();
    await page.waitForSelector('dialog.desk-sheet li', {timeout: 5000});
    const readonlyRow = page.locator('dialog.desk-sheet li', {hasText: '未删剪点4'});
    if (await readonlyRow.locator('[data-rlf-do]').count() !== 0) {
      throw new Error('all-cuts sheet rendered illegal action buttons for empty actions');
    }
    await page.locator('dialog.desk-sheet button[aria-label="关闭"]').click();
    await ctx.close();
  }
  console.log('OK');
} finally {
  await browser.close();
}
"""
        _run_node(node, js_fold, [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"], proj["id"]])

        # Now mark 9 items chosen (including indices 8, 9, 10 beyond the first 8!) -> all 9 chosen MUST be shown even when collapsed.
        chosen_nine = {0, 1, 2, 3, 4, 5, 8, 9, 10}
        write_ledger(chosen_nine)
        js_nine = r"""
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => document.body.innerText.includes('要你听一下的 12 处'), null, {timeout: 15000});

  const card = page.locator('[data-design-id="relay-listen"]');
  const seekIds = await card.locator('[data-rlf-seek]').evaluateAll(els => els.map(e => e.dataset.rlfSeek));
  // First 8 (0..7) union 9 chosen (0..5, 8..10) = 11 unique items in server order; index 11 stays folded.
  const expected = ['ln_00', 'ln_01', 'ln_02', 'ln_03', 'ln_04', 'ln_05', 'ln_06', 'ln_07', 'ln_08', 'ln_09', 'ln_10'];
  if (JSON.stringify(seekIds) !== JSON.stringify(expected)) {
    throw new Error(`expected ${JSON.stringify(expected)}, got ${JSON.stringify(seekIds)}`);
  }
  const txt = await card.innerText();
  if (!txt.includes('实际已剪 0 处')) throw new Error('expected 实际已剪 0 处: ' + txt);
  if (!txt.includes('待试听 1 处 · 只读提醒 2 处')) throw new Error('expected 待试听 1 处 · 只读提醒 2 处: ' + txt);
  if (await card.getByRole('button', {name: '展开全部 12 处'}).count() !== 1) {
    throw new Error('expected expand button for remaining folded item');
  }
  // Verify index 1 (retake chosen='keep') shows '两遍都留' in twice sheet (both cards marked is-current).
  await card.locator('li', {hasText: '不能留第一遍的重说'}).getByRole('button', {name: '听两遍'}).click();
  await page.waitForSelector('dialog.desk-sheet', {timeout: 5000});
  const currentCards = await page.locator('dialog.desk-sheet .rlf-pass-card.is-current').count();
  if (currentCards !== 2) throw new Error(`retake keep must mark both pass cards current, got ${currentCards}`);
  await page.locator('dialog.desk-sheet button[aria-label="关闭"]').click();
  console.log('OK');
} finally {
  await browser.close();
}
"""
        _run_node(node, js_nine, [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"], proj["id"]])
    finally:
        env["stop"]()


def test_relay_first_background_failure_and_stop_rollback_ui(tmp_path: Path, monkeypatch):
    """When background recut enters failed/stopped/interrupted without advancing version, UI clears submitted and reverts to server confirmed chosen."""
    node, module, executable = _resolve_playwright()
    env = _start_studio(tmp_path, monkeypatch)
    try:
        script_text = "第一句话讲清楚。第二句话说完整。"
        proj = _create_project(env["app"], env["project_dir"], script_text=script_text)
        take = _make_take_with_pause(env["project_dir"] / "take-01.mp4", duration=7.8, pause=(1.8, 2.8))
        segments = [
            _seg(0, 0.1, 0.6, "就是说"),
            _seg(1, 0.7, 1.6, "第一句话讲清楚。"),
            _seg(2, 2.9, 4.3, "第二句话说完整。"),
        ]
        run_id, v1_snap = _seed_local_ready_run(env, proj, take, segments, script_text=script_text)
        filler = next(c for c in v1_snap["listen"] if c["kind"] == "filler")
        assert filler["chosen"] is None

        # Force real background build to fail on recut so server rolls back to v1 state='failed', decisions={}.
        real_build_first = speech_first.build_first
        fail_flag = {"boom": True}

        def failing_build_first(*args, **kwargs):
            if fail_flag["boom"]:
                raise RuntimeError("simulated background rebuild failure")
            return real_build_first(*args, **kwargs)

        monkeypatch.setattr(speech_first, "build_first", failing_build_first)

        js = r"""
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));

  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => document.body.innerText.includes('就是说'), null, {timeout: 15000});

  const fillerRow = page.locator('[data-design-id="relay-listen"] li', {hasText: '就是说'}).first();
  await fillerRow.getByRole('button', {name: '去掉'}).click();
  // Wait for server background failure rollback to arrive.
  await page.waitForFunction(() => {
    const card = document.querySelector('[data-design-id="relay-listen"]');
    return card && card.innerText.includes('重剪没完成，已退回上一版选择');
  }, null, {timeout: 25000});

  // Button must have reverted to unpressed (confirmed server chosen=null), never shown as saved.
  const pressedAfterFail = await fillerRow.getByRole('button', {name: '去掉'}).getAttribute('aria-pressed');
  if (pressedAfterFail !== 'false') {
    throw new Error(`failed rebuild left uncommitted selection pressed: ${pressedAfterFail}`);
  }
  const cardTxt = await page.locator('[data-design-id="relay-listen"]').innerText();
  if (cardTxt.includes('正在重剪') || cardTxt.includes('保存成功')) {
    throw new Error('failed rebuild showed bogus saving/success status: ' + cardTxt);
  }

  // All-cuts sheet must also reflect confirmed server state ('留着'), not uncommitted '已去掉'.
  await page.getByRole('button', {name: '看全部'}).click();
  await page.waitForSelector('dialog.desk-sheet li', {timeout: 5000});
  const fillerAllRow = page.locator('dialog.desk-sheet li', {hasText: '就是说'}).first();
  if (await fillerAllRow.getByRole('button', {name: '去掉'}).getAttribute('aria-pressed') !== 'false') {
    throw new Error('all-cuts sheet kept uncommitted cut active after failure rollback');
  }
  await page.locator('dialog.desk-sheet button[aria-label="关闭"]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.desk-sheet'));

  // Retry in the same page and version, starting from failed, stopped, then interrupted.
  for (const termState of ['stopped', 'interrupted', 'failed']) {
    let phase = 'building';
    let cutsAcknowledged = false;
    let submittedItems;
    await page.route('**/api/desk/run/speech.cuts', async route => {
      const showResp = await page.request.post(`${baseUrl}/api/desk/run/speech.show`, {
        data: {projectId},
        headers: {'Content-Type': 'application/json', 'X-Content-OS-CSRF': (await (await page.request.get(`${baseUrl}/api/bootstrap`)).json()).csrfToken},
      });
      const showJson = await showResp.json();
      const d = {...showJson.data, state: 'building', pendingCount: 1};
      submittedItems = route.request().postDataJSON();
      cutsAcknowledged = true;
      await route.fulfill({status: 200, json: {ok: true, data: d}});
    });
    await page.route('**/api/desk/run/speech.show', async route => {
      try {
        const resp = await route.fetch();
        const json = await resp.json();
        if (cutsAcknowledged && json?.data) {
          json.data.state = phase;
          json.data.pendingCount = phase === 'building' ? 1 : 0;
        }
        await route.fulfill({status: resp.status(), contentType: 'application/json', body: JSON.stringify(json)});
      } catch {
        // Route may already be aborted/unrouted during teardown.
      }
    });
    const refresh = page.waitForResponse(r => r.url().endsWith('/speech.show') && cutsAcknowledged);
    await fillerRow.getByRole('button', {name: '去掉'}).click();
    await refresh;
    if (submittedItems.version !== 1 || submittedItems.items.length !== 1 || submittedItems.items[0].do !== 'cut') {
      throw new Error('same-version retry did not submit the new choice');
    }
    const selected = fillerRow.locator('[data-rlf-act="cut"][aria-pressed="true"]');
    await selected.waitFor({timeout: 5000});
    await page.locator('[data-design-id="relay-listen"]')
      .getByText('你改了 1 处，正在重剪', {exact: true}).waitFor({timeout: 5000});
    await page.getByRole('button', {name: '看全部'}).click();
    const queuedCut = page.locator('dialog.desk-sheet li', {hasText: '就是说'}).first()
      .locator('[data-rlf-do="cut"][aria-pressed="true"]');
    await queuedCut.waitFor({timeout: 5000});
    phase = termState;
    await queuedCut.waitFor({state: 'hidden', timeout: 10000});
    await page.locator('dialog.desk-sheet button[aria-label="关闭"]').click();
    await page.waitForFunction(() => {
      const row = [...document.querySelectorAll('[data-design-id="relay-listen"] li')].find(el => el.innerText.includes('就是说'));
      const btn = row?.querySelector('button[data-rlf-act="cut"]');
      const card = document.querySelector('[data-design-id="relay-listen"]');
      return btn?.getAttribute('aria-pressed') === 'false' && card?.innerText.includes('重剪没完成，已退回上一版选择');
    }, null, {timeout: 15000});
    await page.unrouteAll({behavior: 'ignoreErrors'});
  }

  if (errors.length) throw new Error('page errors: ' + errors.join('; '));
  console.log('OK');
} finally {
  await browser.close();
}
"""
        _run_node(node, js, [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"], proj["id"]])

        # Confirm server ledger stayed at v1 with empty decisions.
        ledger = json.loads((env["state_dir"] / "speech" / proj["id"] / f"{run_id}.json").read_text(encoding="utf-8"))
        assert ledger["version"] == 1
        assert ledger.get("decisions") in ({}, None)

        # Now restore build_first -> user retries clicking '去掉' -> succeeds cleanly to v2!
        fail_flag["boom"] = False
        js_retry = r"""
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => document.body.innerText.includes('就是说'), null, {timeout: 15000});
  await page.locator('[data-design-id="relay-listen"] li', {hasText: '就是说'}).first().getByRole('button', {name: '去掉'}).click();
  await page.waitForFunction(() => document.body.innerText.includes('第 2 版剪好了'), null, {timeout: 35000});
  console.log('OK');
} finally {
  await browser.close();
}
"""
        _run_node(node, js_retry, [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"], proj["id"]])
        ledger2 = json.loads((env["state_dir"] / "speech" / proj["id"] / f"{run_id}.json").read_text(encoding="utf-8"))
        assert ledger2["version"] == 2
        assert ledger2["decisions"][filler["id"]] == "cut"
    finally:
        env["stop"]()


def test_relay_first_open_twice_sheet_refreshes_on_rollback_and_dispatches_latest_item(tmp_path: Path, monkeypatch):
    """A live browser keeps the open sheet in sync with the current run and item."""
    node, module, executable = _resolve_playwright()
    env = _start_studio(tmp_path, monkeypatch)
    try:
        script_text = "第一句话讲清楚。第二句话说完整。"
        proj = _create_project(env["app"], env["project_dir"], script_text=script_text)
        take = _make_take_with_pause(env["project_dir"] / "take-01.mp4", duration=7.8, pause=(1.8, 2.8))
        segments = [
            _seg(0, 0.7, 1.6, "第一句话讲清楚。"),
            _seg(1, 2.9, 4.3, "第二句话说完整。"),
            _seg(2, 4.5, 5.9, "第二句话说完整。"),
        ]
        _, v1 = _seed_local_ready_run(env, proj, take, segments, script_text=script_text)
        item = next(c for c in v1["listen"] if c["kind"] == "retake" and "first" in c["actions"])
        js = r"""
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId, itemId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 390, height: 844}});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  let state = 'ready';
  let removed = false;
  let writes = [];
  let snapshot;
  const payload = data => ({
    ...data, state, pendingCount: state === 'building' ? 1 : 0,
    listen: data.listen.filter(item => !removed || item.id !== itemId).map(item =>
      item.id === itemId && state === 'failed'
        ? {...item, text: '重新确认的句子', chosen: 'keep', actions: ['first', 'keep', 'twice']}
        : item),
  });
  await page.route('**/api/desk/run/speech.show', async route => {
    const response = await route.fetch();
    snapshot = (await response.json()).data;
    await route.fulfill({response, json: {ok: true, data: payload(snapshot)}});
  });
  await page.route('**/api/desk/run/speech.cuts', async route => {
    writes.push(route.request().postDataJSON());
    state = 'building';
    await route.fulfill({status: 200, json: {ok: true, data: payload(snapshot)}});
  });

  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  const row = page.locator('[data-design-id="relay-listen"] li').filter({
    has: page.getByRole('button', {name: '听两遍'}),
  }).first();
  const sheet = page.getByRole('dialog', {name: '听两遍'});
  const badge = (pass) => sheet.locator('.rlf-pass-card').filter({hasText: pass}).getByText('当前留着');
  const firstWrite = page.waitForResponse(r => r.url().endsWith('/speech.cuts'), {timeout: 10000});
  await row.getByRole('button', {name: '用第一遍'}).click();
  await row.getByRole('button', {name: '听两遍'}).click();
  await sheet.locator('[data-rlf-pick="first"][aria-pressed="true"]').waitFor();
  await badge('第一遍 ·').waitFor();
  if (await badge('第二遍 ·').count()) throw new Error('queued first pass should be the sole current pass');

  await firstWrite;
  state = 'failed';
  await sheet.locator('[data-rlf-pick="first"][aria-pressed="false"]').waitFor({timeout: 10000});
  await badge('第一遍 ·').waitFor();
  await badge('第二遍 ·').waitFor();
  if (await sheet.getByText('重新确认的句子', {exact: true}).count() !== 2 ||
      await sheet.locator('[data-rlf-pick="cut"]').count()) {
    throw new Error('open sheet did not refresh latest text and allowed actions on rollback');
  }

  // The latest server choice is keep. Clicking it again must not enqueue a write.
  await sheet.locator('[data-rlf-pick="keep"][aria-pressed="true"]').click();
  await sheet.waitFor({state: 'hidden'});
  if (await page.locator('[data-rlf-retry="cuts"], .rlf-status').count()) {
    throw new Error('confirmed selection was queued again using a stale chosen value');
  }
  await row.getByRole('button', {name: '听两遍'}).click();
  const secondWrite = page.waitForResponse(r => r.url().endsWith('/speech.cuts'), {timeout: 10000});
  await sheet.locator('[data-rlf-pick="first"]').click();
  await secondWrite;
  if (writes.length !== 2 || writes[1].items.length !== 1 ||
      writes[1].items[0].id !== itemId || writes[1].items[0].do !== 'first') {
    throw new Error('updated sheet did not dispatch the latest item');
  }

  await row.getByRole('button', {name: '听两遍'}).click();
  await sheet.waitFor();
  removed = true;
  await sheet.waitFor({state: 'hidden', timeout: 10000});
} finally {
  await browser.close();
}
"""
        _run_node(node, js, [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"], proj["id"], item["id"]])
    finally:
        env["stop"]()


def test_relay_first_screenshots_against_draft(tmp_path: Path, monkeypatch):
    """Capture parity full pages + all non-draft states (pc & m) to ~/.photo-content-os/evidence/pdesk-s03c/."""
    node, module, executable = _resolve_playwright()
    out_dir = Path.home() / ".photo-content-os" / "evidence" / "pdesk-s03c"
    out_dir.mkdir(parents=True, exist_ok=True)
    env = _start_studio(tmp_path, monkeypatch)
    try:
        proj_dir = env["project_dir"] / "city-night"
        proj_dir.mkdir(parents=True, exist_ok=True)
        project = _create_project(
            env["app"], proj_dir, title="夜景通勤", platform="城市夜晚", script_text="第一句。\n第二句。"
        )
        run_id = "sp_0123456789abcdef"
        media_dir = env["state_dir"] / "speech" / project["id"] / run_id
        media_dir.mkdir(parents=True, exist_ok=True)
        vf_scene = (
            "drawbox=x=0:y=0:w=1280:h=340:color=0x162436@1:t=fill,"
            "drawbox=x=0:y=340:w=1280:h=380:color=0x2c2630@1:t=fill,"
            "drawbox=x=90:y=160:w=180:h=520:color=0x1f3340@1:t=fill,"
            "drawbox=x=1010:y=120:w=190:h=560:color=0x233845@1:t=fill,"
            "drawbox=x=210:y=110:w=860:h=16:color=0xf6d598@0.9:t=fill,"
            "drawbox=x=300:y=220:w=80:h=50:color=0xf3b86b@0.95:t=fill,"
            "drawbox=x=580:y=210:w=110:h=58:color=0x6fd0d8@0.9:t=fill,"
            "drawbox=x=890:y=225:w=90:h=48:color=0xf6d598@0.95:t=fill,"
            "drawbox=x=410:y=430:w=460:h=18:color=0x6fd0d8@0.65:t=fill,"
            "drawbox=x=340:y=500:w=600:h=24:color=0xe8a862@0.55:t=fill"
        )
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-nostdin",
            "-f", "lavfi", "-i", "color=c=0x1a2632:s=1280x720:r=25:d=4",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
            "-vf", vf_scene,
            "-t", "4", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-ac", "1",
            str(media_dir / "first-1.mp4"),
        ], check=True, timeout=60)
        vf_take1 = (
            "drawbox=x=0:y=0:w=320:h=180:color=0x2a4d55@1:t=fill,"
            "drawbox=x=20:y=24:w=120:h=132:color=0x6fd0d8@0.85:t=fill,"
            "drawbox=x=165:y=40:w=135:h=100:color=0xdfe9ea@0.8:t=fill"
        )
        vf_take6 = (
            "drawbox=x=0:y=0:w=320:h=180:color=0x332a24@1:t=fill,"
            "drawbox=x=24:y=30:w=140:h=120:color=0xe8a862@0.9:t=fill,"
            "drawbox=x=185:y=24:w=110:h=132:color=0x6fd0d8@0.75:t=fill"
        )
        for take_name, vf_t in (("take-01.mp4", vf_take1), ("take-06.mp4", vf_take6)):
            subprocess.run([
                "ffmpeg", "-y", "-v", "error", "-nostdin",
                "-f", "lavfi", "-i", "color=c=0x1e2530:s=320x180:r=25:d=2",
                "-vf", vf_t,
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                str(proj_dir / take_name),
            ], check=True, timeout=60)
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-nostdin",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
            "-t", "4", "-c:a", "aac", "-ar", "48000", "-ac", "1",
            str(media_dir / "sound.m4a"),
        ], check=True, timeout=60)

        bars = _build_bars()
        listen_items = [
            {
                "id": "ln_filler", "kind": "filler", "takeNo": 1, "start": 12.0, "end": 12.6,
                "at": 12.0, "firstAt": 12.0, "text": "就是说", "state": "kept", "again": None,
                "why": "像口水词，也可能是你的语气", "actions": ["cut", "keep"], "chosen": None,
            },
            {
                "id": "ln_tail", "kind": "tail", "takeNo": 2, "start": 38.0, "end": 38.0,
                "at": 38.0, "firstAt": 38.0, "text": "句尾有点急", "state": "kept", "again": None,
                "why": "最后一个字像被切掉了", "actions": ["longer"], "chosen": None,
            },
            {
                "id": "ln_retake", "kind": "retake", "takeNo": 3, "start": 51.0, "end": 53.5,
                "at": 51.0, "firstAt": 51.0, "text": "讲错了重说", "state": "cut",
                "again": {"takeNo": 3, "start": 54.0, "end": 56.5, "at": 54.0},
                "why": "两遍都清楚，默认留后一遍", "actions": ["first", "cut", "twice"], "chosen": None,
            },
        ]
        all_cuts = [
            {
                "id": f"c_{i:03d}",
                "kind": "pause" if i % 5 else ("retake" if i % 10 == 0 else "filler"),
                "takeNo": 1, "start": float(i), "end": float(i) + 0.5, "at": float(i), "firstAt": float(i),
                "text": "讲错了重说" if i % 10 == 0 else ("就是说" if i % 5 == 0 else ""),
                "state": "cut" if i % 5 else "kept",
                "again": {"takeNo": 1, "start": float(i) + 0.6, "end": float(i) + 1.1, "at": float(i) + 0.6} if i % 10 == 0 else None,
                "actions": ["cut", "keep", "longer"] if i % 5 else (["first", "cut", "twice"] if i % 10 == 0 else ["cut", "keep"]),
                "chosen": None,
            }
            for i in range(44)
        ]

        ledger_path = env["state_dir"] / "speech" / project["id"] / f"{run_id}.json"

        def save_ledger(patch: dict):
            base = {
                "schema": 1, "runId": run_id, "projectId": project["id"], "line": "desk",
                "version": 1, "state": "ready", "editor": "concat",
                "projectDir": str(proj_dir), "mediaRoot": str(env["media_root"]),
                "deliveredAt": "2026-12-25T07:20:00Z",
                "takes": [
                    {"no": i, "name": f"口播-0{i}.mp4", "path": str(proj_dir / f"take-0{i}.mp4"),
                     "sha256": f"{i}" * 64, "takeKey": f"{i}" * 32, "seconds": 18.6, "state": "done"}
                    for i in range(1, 7)
                ],
                "first": {"no": 1, "seconds": 74.0, "sourceSeconds": 112.0, "removed": {"pauses": 41, "retakes": 6}, "builtAt": "2026-12-25T07:31:00Z"},
                "sound": {"seconds": 112.0, "bars": bars},
                "listen": listen_items, "cuts": all_cuts, "handledCount": 44,
                "scriptSnapshot": {"version": 2, "segments": [{"id": "s1", "text": "第一句。"}, {"id": "s2", "text": "第二句。"}]},
                "scriptText": "第一句。\n第二句。",
                "createdAt": "2026-12-25T07:26:00Z", "updatedAt": "2026-12-25T07:31:00Z",
            }
            base.update(patch)
            write_json_atomic(ledger_path, base, mode=0o600)
            return base

        # 1) Full parity screenshots (match draft images).
        ledger = save_ledger({})
        studio_speech._THUMB_STATE.clear()
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            p = studio_speech._build_show_payload(env["app"], project["id"], ledger)
            if p["steps"][0]["image"] and p["steps"][1]["image"] and p["steps"][3]["image"]:
                break
            time.sleep(0.1)

        parity_js = r"""
import path from 'node:path';
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId, outDir] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
async function saveFull(page, filename, {width, height}) {
  await page.evaluate(() => Promise.all([...document.images].map(img => img.complete ? null : new Promise(r => { img.onload = img.onerror = r; }))));
  await page.waitForTimeout(150);
  // Keep fixed viewport height (never stretch viewport to fullH) and scroll through before full-page capture.
  const fullH = await page.evaluate(() => Math.max(document.documentElement.scrollHeight, window.innerHeight));
  if (fullH > height) {
    for (let y = height; y < fullH; y += Math.max(200, Math.floor(height * 0.8))) {
      await page.evaluate(top => window.scrollTo(0, top), y);
      await page.waitForTimeout(50);
    }
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.waitForTimeout(100);
  }
  await page.screenshot({path: path.join(outDir, filename), fullPage: true, type: 'jpeg', quality: 88});
}
try {
  const specs = [
    {name: 'relay-u-full.jpg', width: 1594, height: 884, scale: 2},
    {name: 'relay-d-full.jpg', width: 1920, height: 1080, scale: 1},
    {name: 'relay-m-full.jpg', width: 390, height: 844, scale: 2},
  ];
  for (const spec of specs) {
    const ctx = await browser.newContext({viewport: {width: spec.width, height: spec.height}, deviceScaleFactor: spec.scale, reducedMotion: 'reduce'});
    await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
    const page = await ctx.newPage();
    await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
    await page.waitForSelector('[data-design-id="relay-listen"]', {timeout: 15000});
    await page.waitForFunction(() => document.body.innerText.includes('要你听一下的 3 处'), null, {timeout: 15000});
    // Verify mobile order: player -> listen -> sound -> changed.
    if (spec.width === 390) {
      const order = await page.evaluate(() => ({
        player: document.querySelector('[data-design-id="relay-player"]').getBoundingClientRect().top,
        listen: document.querySelector('[data-design-id="relay-listen"]').getBoundingClientRect().top,
        sound: document.querySelector('[data-design-id="relay-sound"]').getBoundingClientRect().top,
        changed: document.querySelector('[data-design-id="relay-changed"]').getBoundingClientRect().top,
        overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
      }));
      if (!(order.player < order.listen && order.listen < order.sound && order.sound < order.changed)) {
        throw new Error('mobile order wrong: ' + JSON.stringify(order));
      }
      if (order.overflow) throw new Error('mobile horizontal overflow');
    }
    await saveFull(page, spec.name, spec);
    await ctx.close();
  }
  // Capture '听两遍' & '看全部' sheets (pc & m).
  for (const [tag, width, height, scale] of [['pc', 1440, 900, 1], ['m', 390, 844, 2]]) {
    const ctx = await browser.newContext({viewport: {width, height}, deviceScaleFactor: scale, reducedMotion: 'reduce'});
    await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
    const page = await ctx.newPage();
    await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
    await page.waitForFunction(() => document.body.innerText.includes('听两遍'), null, {timeout: 15000});
    await page.getByRole('button', {name: '听两遍'}).click();
    await page.waitForSelector('dialog.desk-sheet', {timeout: 5000});
    await page.waitForTimeout(150);
    await page.screenshot({path: path.join(outDir, `relay-st-listen-twice-${tag}.jpg`), type: 'jpeg', quality: 88});
    await page.locator('dialog.desk-sheet button[aria-label="关闭"]').click();
    await page.waitForFunction(() => !document.querySelector('dialog.desk-sheet'));
    await page.getByRole('button', {name: '看全部'}).click();
    await page.waitForSelector('dialog.desk-sheet li', {timeout: 5000});
    await page.waitForTimeout(150);
    await page.screenshot({path: path.join(outDir, `relay-st-listen-all-${tag}.jpg`), type: 'jpeg', quality: 88});
    const list = page.locator('dialog.desk-sheet .rlf-all-list');
    const scroll = await list.evaluate(el => ({
      max: el.scrollHeight - el.clientHeight, step: el.clientHeight - 24,
    }));
    if (scroll.max <= 0 || scroll.step <= 0 || await list.locator('li').count() !== 44) {
      throw new Error(`expected 44 cuts in a scrollable list on ${tag}`);
    }
    for (let top = scroll.step, frame = 1; top < scroll.max; top += scroll.step, frame++) {
      await list.evaluate((el, y) => { el.scrollTop = y; }, top);
      await page.screenshot({path: path.join(outDir, `relay-st-listen-all-scroll-${frame}-${tag}.jpg`), type: 'jpeg', quality: 88});
    }
    await list.evaluate(el => { el.scrollTop = el.scrollHeight; });
    const lastRowInFrame = await list.evaluate(el => {
      const listRect = el.getBoundingClientRect();
      const rowRect = el.lastElementChild.getBoundingClientRect();
      const visibleTop = listRect.top + el.clientTop;
      return Math.abs(el.scrollHeight - el.clientHeight - el.scrollTop) <= 1
        && el.lastElementChild.querySelector('[data-rlf-audition="c_043"]') !== null
        && rowRect.height > 0 && rowRect.top >= Math.max(0, visibleTop) - 1
        && rowRect.bottom <= Math.min(window.innerHeight, visibleTop + el.clientHeight) + 1
        && rowRect.left >= 0 && rowRect.right <= window.innerWidth;
    });
    if (!lastRowInFrame) throw new Error(`last cut is clipped in the ${tag} bottom screenshot`);
    await page.screenshot({path: path.join(outDir, `relay-st-listen-all-bottom-${tag}.jpg`), type: 'jpeg', quality: 88});
    await ctx.close();
  }
  // Capture '没发成' state (pc & m).
  for (const [tag, width, height, scale] of [['pc', 1440, 900, 1], ['m', 390, 844, 2]]) {
    const ctx = await browser.newContext({viewport: {width, height}, deviceScaleFactor: scale, reducedMotion: 'reduce'});
    await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
    const page = await ctx.newPage();
    await page.route('**/api/desk/run/speech.cuts', r => r.abort('failed'));
    await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
    await page.waitForFunction(() => document.body.innerText.includes('就是说'), null, {timeout: 15000});
    await page.locator('[data-design-id="relay-listen"] li', {hasText: '就是说'}).first().getByRole('button', {name: '去掉'}).click();
    await page.waitForFunction(() => document.body.innerText.includes('再试一次'), null, {timeout: 10000});
    await page.waitForTimeout(150);
    await page.screenshot({path: path.join(outDir, `relay-st-listen-failed-${tag}.jpg`), type: 'jpeg', quality: 88});
    await ctx.close();
  }
} finally {
  await browser.close();
}
"""
        _run_node(node, parity_js, [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"], project["id"], str(out_dir)])

        # Capture remaining non-draft states: empty, building, changed, refining.
        def capture_state(name: str, patch: dict, wait_text: str, script_ver_text: str | None = None):
            save_ledger(patch)
            if script_ver_text is not None:
                cur = script_service.read_sheet(env["app"], project["id"], "script")["version"]
                script_service.save_draft(env["app"], project["id"], base_version=cur, text=script_ver_text, actor="user")
            st_js = r"""
import path from 'node:path';
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId, outDir, name, waitText] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  for (const [tag, width, height, scale] of [['pc', 1440, 900, 1], ['m', 390, 844, 2]]) {
    const ctx = await browser.newContext({viewport: {width, height}, deviceScaleFactor: scale, reducedMotion: 'reduce'});
    await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
    const page = await ctx.newPage();
    await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
    await page.waitForSelector('[data-design-id="relay-listen"]', {timeout: 15000});
    await page.waitForFunction(t => document.body.innerText.includes(t), waitText, {timeout: 15000});
    await page.waitForTimeout(200);
    await page.screenshot({path: path.join(outDir, `relay-st-listen-${name}-${tag}.jpg`), fullPage: true, type: 'jpeg', quality: 88});
    await ctx.close();
  }
} finally {
  await browser.close();
}
"""
            _run_node(node, st_js, [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"], project["id"], str(out_dir), name, wait_text])

        capture_state("empty", {"listen": [], "handledCount": 0}, "没有要你听的")
        capture_state("building", {"state": "building"}, "正在重剪")
        capture_state(
            "changed",
            {"state": "ready", "scriptSnapshot": {"version": 2, "segments": [
                {"id": "s1", "text": "原第一句。"}, {"id": "s2", "text": "原第二句。"},
                {"id": "s3", "text": "原第三句。"}, {"id": "s4", "text": "原第四句。"},
            ]}},
            "稿子到第",
            script_ver_text="新第一句。\n新第二句。\n新第三句。\n新第四句。\n多出来的第五句。",
        )
        capture_state("refining", {"state": "refining", "openedAt": "2026-12-25T07:40:00Z"}, "剪点在 Concat 里改")

        # Capture long-list (12 items) collapsed, expanded, and scrolled viewport shots (pc 1440x900 & m 390x844).
        long_listen = [
            *listen_items,
            *[
                {
                    "id": f"ln_extra_{i}", "kind": "choppy" if i in (5, 8) else "filler",
                    "takeNo": 1, "start": float(60 + i * 4), "end": float(60 + i * 4 + 0.6),
                    "at": float(60 + i * 4), "firstAt": float(60 + i * 4),
                    "text": f"切点提醒 {i}" if i in (5, 8) else f"就是说{i}",
                    "state": "kept", "again": None,
                    "why": "这里切得太碎" if i in (5, 8) else "像口水词，也可能是你的语气",
                    "actions": [] if i in (5, 8) else ["cut", "keep"],
                    "chosen": None,
                }
                for i in range(9)
            ],
        ]
        save_ledger({"listen": long_listen, "handledCount": 0})
        long_js = r"""
import path from 'node:path';
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId, outDir] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  for (const [tag, width, height, scale] of [['pc', 1440, 900, 1], ['m', 390, 844, 2]]) {
    const ctx = await browser.newContext({viewport: {width, height}, deviceScaleFactor: scale, reducedMotion: 'reduce'});
    await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
    const page = await ctx.newPage();
    await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
    await page.waitForFunction(() => document.body.innerText.includes('展开全部 12 处'), null, {timeout: 15000});
    const ov1 = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    if (ov1 > 1) throw new Error(`long collapsed ${tag} horizontal overflow=${ov1}`);
    await page.screenshot({path: path.join(outDir, `relay-st-listen-long-collapsed-${tag}.jpg`), fullPage: true, type: 'jpeg', quality: 88});

    await page.getByRole('button', {name: '展开全部 12 处'}).click();
    await page.waitForFunction(() => document.body.innerText.includes('收起'), null, {timeout: 5000});
    const ov2 = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    if (ov2 > 1) throw new Error(`long expanded ${tag} horizontal overflow=${ov2}`);
    await page.screenshot({path: path.join(outDir, `relay-st-listen-long-expanded-${tag}.jpg`), fullPage: true, type: 'jpeg', quality: 88});

    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    await page.waitForTimeout(120);
    await page.screenshot({path: path.join(outDir, `relay-st-listen-long-scrolled-${tag}.jpg`), fullPage: false, type: 'jpeg', quality: 88});
    await ctx.close();
  }
} finally {
  await browser.close();
}
"""
        _run_node(node, long_js, [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"], project["id"], str(out_dir)])

        for expected in (
            "relay-u-full.jpg", "relay-d-full.jpg", "relay-m-full.jpg",
            "relay-st-listen-twice-pc.jpg", "relay-st-listen-twice-m.jpg",
            "relay-st-listen-all-pc.jpg", "relay-st-listen-all-m.jpg",
            "relay-st-listen-all-bottom-pc.jpg", "relay-st-listen-all-bottom-m.jpg",
            "relay-st-listen-long-collapsed-pc.jpg", "relay-st-listen-long-collapsed-m.jpg",
            "relay-st-listen-long-expanded-pc.jpg", "relay-st-listen-long-expanded-m.jpg",
            "relay-st-listen-long-scrolled-pc.jpg", "relay-st-listen-long-scrolled-m.jpg",
        ):
            assert (out_dir / expected).is_file(), f"missing {expected}"
    finally:
        env["stop"]()

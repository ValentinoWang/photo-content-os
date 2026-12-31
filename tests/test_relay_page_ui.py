"""S03b tests for studio/static/pages/relay.js (spoken-relay page)."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic
from bridge.openclaw_product_contract import video_digest
from creative import speech_job, spoken_batch_roughcut as batch
from media import file_sha256
from studio import speech as studio_speech
from studio.constants import RUN_RECORD_SCHEMA
from studio.desk import cli
from studio.desk.sessions import issue_session
from studio.direct.handoff_contract import run_record_path, selection_root
from studio.project_store import ProjectStore
from studio.script_sheet import service as script_service
from studio.server import StudioApplication

RELAY_JS = ROOT / "studio" / "static" / "pages" / "relay.js"
WORKFRAME_JS = ROOT / "studio" / "static" / "ui" / "workframe.js"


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


class _FakeProvider:
    name = "fake_asr"
    api_key = "sk-test-secret"

    def __init__(self, *, gate_on_idx: int | None = None, gate_event: threading.Event | None = None,
                 entered_event: threading.Event | None = None):
        self.lock = threading.Lock()
        self.submits: list[str] = []
        self.fetches: list[str] = []
        self.gate_on_idx = gate_on_idx
        self.gate_event = gate_event
        self.entered_event = entered_event

    def submit(self, audio_path: Path, *, language=None) -> str:
        with self.lock:
            idx = len(self.submits) + 1
            tid = f"task_{idx}"
            self.submits.append(tid)
            return tid

    def fetch(self, task_id: str, *, language=None, should_stop=None):
        with self.lock:
            self.fetches.append(task_id)
            idx = int(task_id.split("_")[1])
        if self.gate_on_idx == idx and self.gate_event is not None:
            if self.entered_event is not None:
                self.entered_event.set()
            while not self.gate_event.is_set():
                if should_stop is not None and should_stop():
                    self.gate_event.set()
                    from pipeline.transcribe_audio import TranscriptionError
                    raise TranscriptionError("stopped", code="stopped")
                time.sleep(0.05)
        words = [
            {"text": "这", "start": 0.1, "end": 0.35},
            {"text": "是", "start": 0.35, "end": 0.6},
            {"text": "第", "start": 0.6, "end": 0.85},
            {"text": "段", "start": 0.85, "end": 1.05},
            {"text": "话", "start": 1.9, "end": 2.25},
            {"text": "。", "start": 2.25, "end": 2.4},
        ]
        return {
            "provider": self.name,
            "language": language or "zh",
            "segments": [{"id": 0, "start_sec": 0.1, "end_sec": 2.4, "text": "这是第段话。", "words": words}],
            "words": words,
        }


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


def _make_take(path: Path, *, duration: float = 3.2, seed: int = 101, size: str = "320x180",
               color: str = "0x1d3b42", with_pause: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-nostdin",
        "-f", "lavfi", "-i", f"color=c={color}:s={size}:r=25:d={duration}",
        "-f", "lavfi", "-i", f"anoisesrc=d={duration}:c=pink:r=48000:a=0.35:s={seed}",
    ]
    if with_pause:
        cmd.extend(["-af", "volume=enable='between(t,1.1,1.8)':volume=0"])
    cmd.extend([
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "48000", "-ac", "1",
        str(path),
    ])
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60)
    return path


def _wait_for(predicate, *, timeout: float = 30.0, interval: float = 0.1):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for condition; last={last!r}")


def _write_handoff(media_root: Path, project_dir: Path, workspace_dir: Path, project: dict, takes: list[dict],
                   *, job_id: str = "job_relay_001", editor: str = "concat") -> Path:
    sroot = selection_root(media_root)
    digest = hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:32]
    delivered = datetime.now(timezone.utc).isoformat()
    work_id = f"work_{job_id}"
    mx_identity = {
        "job_id": job_id,
        "work_id": work_id,
        "work_revision": 1,
        "project_id": project["id"],
        "project_revision": project["revision"],
        "catalog_digest": "sha256:" + "b" * 64,
        "confirmation_ref": "conf_001",
    }
    mx_payload = {"identity": mx_identity, "scope": "test"}
    handoff_digest = video_digest(mx_payload)
    mx = {**mx_payload, "handoff_digest": handoff_digest}
    from studio.script_sheet.segments import split_blocks
    raw_blocks = ((project.get("documents") or {}).get("script") or {}).get("blocks") or []
    desc_segments = [{"id": s["id"], "text": s["text"]} for s in split_blocks(raw_blocks)]
    descriptor = {
        "scope": "video_handoff_v1",
        "binding_id": "bind_00000001",
        "binding_generation": 1,
        "identity": {
            "jobId": job_id,
            "publicVariantId": work_id,
            "workRevision": 1,
            "photoProjectId": project["id"],
            "photoProjectRevision": project["revision"],
            "catalogDigest": "sha256:" + "b" * 64,
            "confirmationRef": "conf_001",
        },
        "mxHandoff": mx,
        "segments": desc_segments,
        "shots": [],
    }
    write_json_atomic(workspace_dir / "video-inputs" / job_id / "video.json", descriptor, random_temp=True, cleanup="error", mode=0o600)
    record = {
        "schema": RUN_RECORD_SCHEMA,
        "job_id": job_id,
        "device_id": "dev-test",
        "project_id": project["id"],
        "project_revision": project["revision"],
        "binding_id": "bind_00000001",
        "binding_generation": 1,
        "confirmation_ref": "conf_001",
        "handoff_digest": handoff_digest,
        "input_ref": f"video-inputs/{job_id}/video.json",
        "catalog_digest": "sha256:" + "b" * 64,
        "identity": mx_identity,
        "workspace_ref": workspace_dir.relative_to(media_root).as_posix(),
        "project_root_ref": project_dir.relative_to(media_root).as_posix(),
        "source_refs": [t["ref"] for t in takes],
        "steps": [{"action": "editor", "function": "render", "kwargs": {}}],
        "candidate_ref": "candidate.json",
        "request_id": "req_001",
        "delivered_at": delivered,
    }
    write_json_atomic(run_record_path(sroot, job_id), record, random_temp=True, cleanup="error", mode=0o600)
    event = {
        "jobId": job_id,
        "requestId": "req_001",
        "binding": {
            "bindingId": "bind_00000001",
            "bindingGeneration": 1,
            "projectId": project["id"],
            "projectRevision": project["revision"],
            "sourceDigest": "sha256:" + "c" * 64,
        },
        "editor": editor,
        "takes": takes,
        "scriptDigest": "sha256:" + "d" * 64,
    }
    event_path = sroot / "handoffs" / f"{digest}.json"
    write_json_atomic(event_path, event, random_temp=True, cleanup="error", mode=0o600)
    return event_path


def _start_studio(tmp_path: Path, monkeypatch, *, provider=None):
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    music_root = tmp_path / "music"
    workspace_dir = media_root / "desk-workspace"
    project_dir = media_root / "projects" / "relay-demo"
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
                    platform: str = "城市夜晚", script_text: str = "这是第段话。",
                    editor: str = "concat") -> dict:
    proj = app.store.create_project(title=title, platform=platform, local_workspace=str(project_dir))
    if script_text:
        script_service.save_draft(app, proj["id"], base_version=1, text=script_text, actor="user")
    choice = app.video_editor_choice(proj["id"])
    if choice["editor"] != editor:
        app.video_editor_choice(proj["id"], {"editor": editor, "revision": choice["revision"]})
    return app.store.get_project(proj["id"])


def _browser_headers(server) -> dict[str, str]:
    session = server.desk_sessions
    cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
    csrf = cli._request(server.server_port, "/api/bootstrap")[1]["csrfToken"]
    return {"X-Content-OS-CSRF": csrf, "Cookie": cookie, "Origin": session.origin, "Content-Type": "application/json"}


def _seed_six_takes(project_dir: Path, *, duration: float = 3.2) -> list[dict]:
    takes = []
    for idx in range(1, 7):
        name = f"take-{idx:02d}.mp4"
        fp = _make_take(project_dir / name, duration=duration, seed=100 + idx)
        takes.append({"ref": name, "sha256": file_sha256(fp)})
    return takes


@pytest.fixture(autouse=True)
def offline_concat(monkeypatch):
    monkeypatch.setattr(batch.concat_adapter, "_require_app", lambda app: None)
    monkeypatch.setattr(batch.concat_adapter, "ConcatMCP", _MemoryMCP)


def test_relay_static_contract():
    assert RELAY_JS.is_file(), "studio/static/pages/relay.js missing"
    src = RELAY_JS.read_text(encoding="utf-8")
    assert "export async function mount(" in src or "export function mount(" in src
    assert "from '/ui/workframe.js'" in src
    assert "ensureStyles" in src
    assert not re.search(r"\bworkHead\s*\(|\bworkSteps\s*\(", src), "must not call workHead/workSteps"
    assert "from '/ui/approval.js'" in src and "decideAsk" in src
    assert "180000" in src, "speech.start timeout must be 180000"
    assert "正在核对录像" in src
    assert "sec-title" in src
    assert "data-slot" in src
    assert "#D9705C" in src or "#d9705c" in src.lower()

    # Check CSS rules in template literal: no hardcoded font-size, no bare legacy classes.
    css_match = re.search(r"const\s+(?:STYLES|RELAY_CSS)\s*=\s*`([\s\S]*?)`;", src)
    assert css_match, "relay.js must declare STYLES or RELAY_CSS template literal"
    css = css_match.group(1)
    assert not re.search(r"font-size\s*:\s*\d+(?:\.\d+)?(?:px|rem|em)", css), "hardcoded font-size forbidden"
    bare_legacy = r"(?<![-\w])(?:\.steps|\.player|\.wave|\.two|\.dock|\.port|\.mini|\.lines|\.hd|\.tag|\.stage)(?![-\w])"
    bad_selectors = []
    for line in css.splitlines():
        sel = line.split("{", 1)[0] if "{" in line else ""
        if re.search(bare_legacy, sel):
            bad_selectors.append(sel.strip())
    assert not bad_selectors, f"bare legacy classes found: {bad_selectors}"

    # Verify workframe.js is unmodified relative to HEAD~0 expectations (has workHead/workSteps exports).
    wf_src = WORKFRAME_JS.read_text(encoding="utf-8")
    assert "export function workHead(" in wf_src and "export function workSteps(" in wf_src


def test_relay_field_contract_from_real_server(tmp_path: Path, monkeypatch):
    provider = _FakeProvider()
    env = _start_studio(tmp_path, monkeypatch, provider=provider)
    try:
        headers = env["headers"]
        # 1) empty project (no script, no video)
        empty_dir = env["project_dir"] / "empty"
        empty_dir.mkdir(parents=True, exist_ok=True)
        p_empty = _create_project(env["app"], empty_dir, script_text="")
        st, body = cli._request(env["port"], "/api/desk/run/speech.show",
                                body={"projectId": p_empty["id"]}, headers=headers)
        assert st == 200 and body["ok"] is True
        expected_top = {
            "projectId", "title", "group", "line", "runId", "version", "state", "readAt",
            "steps", "progress", "queue", "ask", "fail", "takes", "candidates",
            "first", "sound", "listen", "cuts", "handledCount", "script", "editor", "films", "receiving", "desk",
            "unreadableRuns", "doubleCharge",
        }
        assert set(body["data"].keys()) == expected_top
        assert body["data"]["state"] == "empty"
        assert body["data"]["receiving"] is None
        assert body["data"]["unreadableRuns"] == 0
        assert body["data"]["doubleCharge"] is None

        # 2) pick project (candidate mp4 present)
        pick_dir = env["project_dir"] / "pick"
        _make_take(pick_dir / "clip-a.mp4", duration=2.4, seed=11)
        p_pick = _create_project(env["app"], pick_dir, script_text="第一句口播。")
        st, body = cli._request(env["port"], "/api/desk/run/speech.show",
                                body={"projectId": p_pick["id"]}, headers=headers)
        assert st == 200 and body["data"]["state"] == "pick"
        assert set(body["data"].keys()) == expected_top
        assert len(body["data"]["candidates"]) == 1
        assert {"name", "seconds", "sizeMb", "assetId", "version", "thumb"}.issubset(
            set(body["data"]["candidates"][0].keys())
        )
    finally:
        env["stop"]()


def test_relay_e2e_six_takes_real_browser_and_disk_project(tmp_path: Path, monkeypatch):
    node, module, executable = _resolve_playwright()
    provider = _FakeProvider()
    env = _start_studio(tmp_path, monkeypatch, provider=provider)
    try:
        takes = _seed_six_takes(env["project_dir"], duration=3.2)
        project = _create_project(env["app"], env["project_dir"], title="夜景通勤", platform="城市夜晚")
        _write_handoff(env["media_root"], env["project_dir"], env["workspace_dir"], project, takes,
                       job_id="job_relay_e2e_6")
        studio_speech.scan_handoffs(env["app"], sync=False)
        digest = hashlib.sha256(b"job_relay_e2e_6").hexdigest()[:32]
        expected_project_json = env["workspace_dir"] / "runs" / digest / "editor" / "concat-project" / "concat.json"

        script = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push(e.message));
  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});

  // Should transition through sound/asking automatically and show inline approval (no extra modal).
  await page.waitForFunction(() => {
    const text = document.body.innerText || '';
    return text.includes('转写要花钱，等你点头') && text.includes('同意，开始转');
  }, {timeout: 30000});
  const openDialogs = await page.locator('dialog[open]').count();
  assert.equal(openDialogs, 0, 'must approve inline without opening an extra modal');
  const askText = await page.locator('[data-design-id="relay-sub"]').innerText();
  assert.match(askText, /6\s*段/);
  assert.match(askText, /分钟/);
  assert.match(askText, /元/);

  // Click inline approve button -> decideAsk directly -> completes to ready.
  await page.getByRole('button', {name: '同意，开始转'}).click();
  await page.waitForFunction(() => {
    const text = document.body.innerText || '';
    return text.includes('第 1 版剪好了');
  }, {timeout: 60000});

  // Verify 170 sound bars exist (SVG waveform + transparent overlay buttons).
  const barCount = await page.locator('[data-design-id="relay-sound"] [data-bar-index]').count();
  assert.equal(barCount, 170, 'sound bar must have exactly 170 bars');
  const svgCheck = await page.evaluate(() => {
    const svg = document.querySelector('[data-design-id="relay-sound"] svg.rl-bars-svg');
    const rects = [...(svg?.querySelectorAll('rect') || [])];
    const btns = [...document.querySelectorAll('[data-design-id="relay-sound"] button.rl-bar')];
    window.__rlSvgNode = svg;
    return {
      viewBox: svg?.getAttribute('viewBox') || '',
      rectCount: rects.length,
      btnChildMax: Math.max(0, ...btns.map(b => b.childElementCount)),
    };
  });
  assert.equal(svgCheck.viewBox, '0 0 680 76');
  assert.equal(svgCheck.rectCount, 170);
  assert.equal(svgCheck.btnChildMax, 0, 'overlay hit buttons must not draw inner sticks');

  // Hover feedback toggles data-hover on the matching SVG rect and clears on leave.
  await page.locator('[data-design-id="relay-sound"] [data-bar-index="10"]').hover();
  assert.equal(
    await page.locator('[data-design-id="relay-sound"] svg.rl-bars-svg rect[data-bar-rect="10"]').getAttribute('data-hover'),
    'true',
  );
  await page.locator('[data-design-id="relay-player"]').hover();
  assert.equal(
    await page.locator('[data-design-id="relay-sound"] svg.rl-bars-svg rect[data-hover="true"]').count(),
    0,
  );

  // Verify video element is playable.
  const video = page.locator('[data-design-id="relay-player"] video');
  await video.waitFor({state: 'visible', timeout: 10000});
  await page.waitForFunction(() => {
    const v = document.querySelector('[data-design-id="relay-player"] video');
    return v && v.readyState >= 1 && v.duration > 0;
  }, {timeout: 15000});

  // Play video via big play button.
  await page.locator('[data-design-id="relay-player"] .rl-play-btn').click();
  await page.waitForFunction(() => {
    const v = document.querySelector('[data-design-id="relay-player"] video');
    return v && !v.paused;
  }, {timeout: 10000});

  // Click 60th sound bar (index 59) -> pauses video, seeks/plays near expected second, and moves stroke after 1s without redrawing SVG.
  await page.locator('[data-design-id="relay-sound"] [data-bar-index="59"]').click();
  await page.waitForFunction(() => {
    const a = document.querySelector('[data-design-id="relay-sound"] audio');
    return a && a.readyState >= 1 && a.duration > 0 && !a.paused && a.currentTime > 0.1;
  }, {timeout: 15000});
  const catchupStart = Date.now();
  await page.waitForFunction(() => {
    const curRect = document.querySelector('[data-design-id="relay-sound"] svg.rl-bars-svg rect[data-current="true"]');
    return curRect && Number(curRect.dataset.barRect) >= 59;
  }, {timeout: 250});
  const catchupSec = (Date.now() - catchupStart) / 1000;
  assert.ok(catchupSec <= 0.25, `highlight catch-up took too long: ${catchupSec}s`);
  const bar60Start = await page.evaluate(() => {
    const a = document.querySelector('[data-design-id="relay-sound"] audio');
    const curRect = document.querySelector('[data-design-id="relay-sound"] svg.rl-bars-svg rect[data-current="true"]');
    return {
      audioTime: a.currentTime,
      expected: (59 / 170) * a.duration,
      curIdx: curRect ? Number(curRect.dataset.barRect) : -1,
      stroke: curRect ? getComputedStyle(curRect).stroke : '',
      sameSvg: document.querySelector('[data-design-id="relay-sound"] svg.rl-bars-svg') === window.__rlSvgNode,
    };
  });
  assert.ok(Math.abs(bar60Start.audioTime - bar60Start.expected) <= 0.3,
    `60th bar seek drift too large: ${JSON.stringify(bar60Start)}`);
  assert.ok(bar60Start.curIdx >= 59, `expected active rect >= 59, got ${JSON.stringify(bar60Start)}`);
  assert.equal(bar60Start.stroke, 'rgb(255, 255, 255)');
  assert.equal(bar60Start.sameSvg, true, 'playback must not redraw SVG');
  await page.waitForTimeout(1100);
  const bar60Later = await page.evaluate(() => {
    const curRect = document.querySelector('[data-design-id="relay-sound"] svg.rl-bars-svg rect[data-current="true"]');
    return {
      curIdx: curRect ? Number(curRect.dataset.barRect) : -1,
      stroke: curRect ? getComputedStyle(curRect).stroke : '',
      sameSvg: document.querySelector('[data-design-id="relay-sound"] svg.rl-bars-svg') === window.__rlSvgNode,
    };
  });
  assert.ok(bar60Later.curIdx > bar60Start.curIdx, `stroke must move to later bar after 1s: ${JSON.stringify({bar60Start, bar60Later})}`);
  assert.equal(bar60Later.stroke, 'rgb(255, 255, 255)');
  assert.equal(bar60Later.sameSvg, true, 'playback advance must not redraw SVG');

  // Click 100th sound bar (index 99) -> pauses video & seeks/plays sound near expected second.
  await page.locator('[data-design-id="relay-sound"] [data-bar-index="99"]').click();
  await page.waitForFunction(() => {
    const a = document.querySelector('[data-design-id="relay-sound"] audio');
    return a && a.readyState >= 1 && a.duration > 0 && a.currentTime > 0.1;
  }, {timeout: 15000});
  const mediaCheck = await page.evaluate(() => {
    const v = document.querySelector('[data-design-id="relay-player"] video');
    const a = document.querySelector('[data-design-id="relay-sound"] audio');
    return {
      videoPaused: v.paused,
      audioPaused: a.paused,
      audioTime: a.currentTime,
      audioDuration: a.duration,
      expected: (99 / 170) * a.duration,
    };
  });
  assert.equal(mediaCheck.videoPaused, true, 'playing sound must pause video');
  assert.ok(Math.abs(mediaCheck.audioTime - mediaCheck.expected) <= 0.25,
    `audio seek drift too large: got ${mediaCheck.audioTime}, expected ${mediaCheck.expected}`);

  // Playing video again must pause audio.
  await page.locator('[data-design-id="relay-player"] .rl-play-btn').click();
  await page.waitForFunction(() => {
    const v = document.querySelector('[data-design-id="relay-player"] video');
    const a = document.querySelector('[data-design-id="relay-sound"] audio');
    return v && !v.paused && a && a.paused;
  }, {timeout: 10000});

  assert.deepEqual(errors, [], `unexpected page errors: ${errors.join('; ')}`);
} finally {
  await browser.close();
}
"""
        _run_node(node, script, [module, executable or "", env["base_url"],
                                 env["cookie_name"], env["cookie_value"], project["id"]], timeout=120)
        assert expected_project_json.is_file(), f"concat project missing on disk: {expected_project_json}"
    finally:
        env["stop"]()


def test_relay_refresh_navigate_stop_resume_no_extra_asr(tmp_path: Path, monkeypatch):
    node, module, executable = _resolve_playwright()
    gate = threading.Event()
    entered = threading.Event()
    provider = _FakeProvider(gate_on_idx=2, gate_event=gate, entered_event=entered)
    env = _start_studio(tmp_path, monkeypatch, provider=provider)
    try:
        takes = [_seed_six_takes(env["project_dir"], duration=3.0)[i] for i in range(3)]
        project = _create_project(env["app"], env["project_dir"], title="断点续跑")
        _write_handoff(env["media_root"], env["project_dir"], env["workspace_dir"], project, takes,
                       job_id="job_relay_resume")
        studio_speech.scan_handoffs(env["app"], sync=False)

        script = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push(e.message));
  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});

  await page.waitForFunction(() => document.body.innerText.includes('同意，开始转'), null, {timeout: 25000});
  await page.getByRole('button', {name: '同意，开始转'}).click();

  await page.waitForFunction(() => document.body.innerText.includes('在转成文字'), null, {timeout: 25000});
  // Refresh mid-transcription -> progress persists.
  await page.reload({waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => document.body.innerText.includes('在转成文字'), null, {timeout: 15000});

  // Navigate away and back -> progress continues.
  await page.goto(`${baseUrl}/#view=projects`, {waitUntil: 'domcontentloaded'});
  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => document.body.innerText.includes('在转成文字'), null, {timeout: 15000});

  // Click 停下 -> becomes 接着做.
  await page.getByRole('button', {name: '停下'}).click();
  await page.waitForFunction(() => document.body.innerText.includes('停下了') && document.body.innerText.includes('接着做'),
    null, {timeout: 20000});

  // Click 接着做 -> finishes to ready.
  await page.getByRole('button', {name: '接着做'}).click();
  await page.waitForFunction(() => document.body.innerText.includes('第 1 版剪好了'), null, {timeout: 45000});
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
"""
        _run_node(node, script, [module, executable or "", env["base_url"],
                                 env["cookie_name"], env["cookie_value"], project["id"]], timeout=120)
        # Release gate cleanly if still held (though stop unblocks it).
        gate.set()
        assert len(provider.submits) == 3, f"expected no extra ASR submits, got {provider.submits}"
    finally:
        gate.set()
        env["stop"]()


def test_relay_video_no_jump_across_five_polls(tmp_path: Path, monkeypatch):
    node, module, executable = _resolve_playwright()
    env = _start_studio(tmp_path, monkeypatch)
    try:
        project = _create_project(env["app"], env["project_dir"], title="防跳测试")
        run_id = "sp_0123456789abcdef"
        media_dir = env["state_dir"] / "speech" / project["id"] / run_id
        media_dir.mkdir(parents=True, exist_ok=True)
        _make_take(media_dir / "first-1.mp4", duration=26.0, seed=55, with_pause=False)
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-nostdin",
            "-f", "lavfi", "-i", "anoisesrc=d=26:c=pink:r=48000:a=0.25:s=7",
            "-c:a", "aac", "-ar", "48000", "-ac", "1", str(media_dir / "sound.m4a"),
        ], check=True, timeout=60)
        bars = [{"h": round(0.2 + 0.7 * ((i * 17) % 10) / 10, 2), "cut": i % 5 == 0} for i in range(170)]
        ledger = {
            "schema": 1, "runId": run_id, "projectId": project["id"], "line": "desk",
            "version": 1, "state": "ready", "editor": "concat",
            "projectDir": str(env["project_dir"]), "mediaRoot": str(env["media_root"]),
            "takes": [{"no": 1, "name": "take-01.mp4", "path": str(env["project_dir"] / "take-01.mp4"),
                       "sha256": "a" * 64, "takeKey": "b" * 32, "seconds": 26.0, "state": "done"}],
            "first": {"no": 1, "seconds": 26.0, "sourceSeconds": 26.0, "removed": {"pauses": 4, "retakes": 1}},
            "sound": {"seconds": 26.0, "bars": bars},
            "listen": [], "cuts": [], "handledCount": 5,
            "scriptSnapshot": {"version": 1, "segments": [{"id": "s1", "text": "测试"}]},
            "scriptText": "测试", "createdAt": datetime.now(timezone.utc).isoformat(),
            "updatedAt": datetime.now(timezone.utc).isoformat(),
        }
        write_json_atomic(env["state_dir"] / "speech" / project["id"] / f"{run_id}.json", ledger, mode=0o600)

        script = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => !!document.querySelector('[data-design-id="relay-player"] video'), {timeout: 15000});

  const result = await page.evaluate(async (pid) => {
    const {mount} = await import('/pages/relay.js');
    const {configureDesk, run} = await import('/ui/desk.js');
    const [boot, cat] = await Promise.all([
      fetch('/api/bootstrap', {credentials: 'same-origin'}).then(r => r.json()),
      fetch('/api/desk/catalog', {credentials: 'same-origin'}).then(r => r.json()),
    ]);
    configureDesk(boot.csrfToken, cat.operations);
    const root = document.createElement('section');
    document.body.innerHTML = '';
    document.body.append(root);
    const cleanups = [];
    const rctx = {
      root, projectId: pid, revision: 1, screen: 'relay', draft: {},
      signal: new AbortController().signal,
      onDispose(fn) { cleanups.push(fn); },
      go() {},
      run: (op, args, opts) => run(op, args, opts),
    };
    await mount(rctx);
    const v = root.querySelector('[data-design-id="relay-player"] video');
    if (v.readyState < 1) {
      await new Promise((res, rej) => {
        v.addEventListener('loadedmetadata', res, {once: true});
        v.addEventListener('error', () => rej(new Error('video failed')), {once: true});
      });
    }
    v.muted = true;
    v.currentTime = 20;
    await v.play();
    await new Promise(r => setTimeout(r, 150));
    const ref = v;
    const times = [];
    let sameAll = true;
    let pausedAny = false;
    for (let i = 0; i < 5; i++) {
      await rctx.relay.reload();
      await new Promise(r => setTimeout(r, 160));
      const cur = root.querySelector('[data-design-id="relay-player"] video');
      if (cur !== ref) sameAll = false;
      if (cur.paused) pausedAny = true;
      times.push(cur.currentTime);
    }
    for (const fn of cleanups) fn();
    return {sameAll, pausedAny, times};
  }, projectId);

  assert.equal(result.sameAll, true, 'video element must not be replaced across 5 polls');
  assert.equal(result.pausedAny, false, 'video must stay playing across 5 polls');
  assert.ok(result.times[0] >= 20, `expected >=20s, got ${result.times}`);
  for (let i = 1; i < result.times.length; i++) {
    assert.ok(result.times[i] >= result.times[i - 1] - 0.05, `video jumped backwards: ${result.times}`);
  }
} finally {
  await browser.close();
}
"""
        _run_node(node, script, [module, executable or "", env["base_url"],
                                 env["cookie_name"], env["cookie_value"], project["id"]])
    finally:
        env["stop"]()


def test_relay_unknown_take_confirm_cancel_sends_nothing(tmp_path: Path, monkeypatch):
    node, module, executable = _resolve_playwright()
    env = _start_studio(tmp_path, monkeypatch)
    try:
        project = _create_project(env["app"], env["project_dir"], title="确认扣费")
        run_id = "sp_abcdef0123456789"
        tkey = "c" * 32
        write_json_atomic(env["state_dir"] / "speech-asr" / f"{tkey}.json", {
            "schema": 1, "key": tkey, "sha256": "a" * 64, "startMs": None, "endMs": None,
            "model": "fun-asr", "state": "unknown", "taskId": None, "seconds": 30.0,
            "cost": None, "submittedAt": datetime.now(timezone.utc).isoformat(),
            "doneAt": None, "error": "submit_unknown",
        }, mode=0o600)
        ledger = {
            "schema": 1, "runId": run_id, "projectId": project["id"], "line": "desk",
            "version": 0, "state": "stopped", "editor": "concat",
            "projectDir": str(env["project_dir"]), "mediaRoot": str(env["media_root"]),
            "takes": [
                {"no": 1, "name": "take-01.mp4", "path": str(env["project_dir"] / "take-01.mp4"),
                 "sha256": "1" * 64, "takeKey": "1" * 32, "seconds": 10.0, "state": "done"},
                {"no": 2, "name": "take-02.mp4", "path": str(env["project_dir"] / "take-02.mp4"),
                 "sha256": "2" * 64, "takeKey": "2" * 32, "seconds": 10.0, "state": "done"},
                {"no": 3, "name": "take-03.mp4", "path": str(env["project_dir"] / "take-03.mp4"),
                 "sha256": "a" * 64, "takeKey": tkey, "seconds": 30.0, "state": "unknown"},
            ],
            "scriptSnapshot": {"version": 1, "segments": [{"id": "s1", "text": "测试"}]},
            "scriptText": "测试", "createdAt": datetime.now(timezone.utc).isoformat(),
            "updatedAt": datetime.now(timezone.utc).isoformat(),
        }
        write_json_atomic(env["state_dir"] / "speech" / project["id"] / f"{run_id}.json", ledger, mode=0o600)

        script = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  const starts = [];
  page.on('request', req => {
    if (req.url().includes('/api/desk/run/speech.start')) starts.push(req.url());
  });
  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => document.body.innerText.includes('接着做'), {timeout: 15000});
  await page.getByRole('button', {name: '接着做'}).click();
  const dialog = page.locator('dialog[open]');
  await dialog.waitFor({state: 'visible', timeout: 5000});
  const txt = await dialog.innerText();
  assert.match(txt, /第 3 段可能已经扣过钱/);
  assert.match(txt, /再转一次/);
  assert.match(txt, /先不转/);
  await dialog.getByRole('button', {name: '先不转'}).click();
  await page.waitForTimeout(300);
  assert.equal(await dialog.count(), 0);
  assert.equal(starts.length, 0, `expected zero speech.start requests, got ${starts}`);
} finally {
  await browser.close();
}
"""
        _run_node(node, script, [module, executable or "", env["base_url"],
                                 env["cookie_name"], env["cookie_value"], project["id"]])
    finally:
        env["stop"]()


def test_relay_pick_draft_reorder_and_mobile_390(tmp_path: Path, monkeypatch):
    node, module, executable = _resolve_playwright()
    env = _start_studio(tmp_path, monkeypatch)
    try:
        pick_dir = env["project_dir"] / "pick-demo"
        _make_take(pick_dir / "01-intro.mp4", duration=2.2, seed=1)
        _make_take(pick_dir / "02-body.mp4", duration=2.6, seed=2)
        _make_take(pick_dir / "03-outro.mp4", duration=2.0, seed=3)
        project = _create_project(env["app"], pick_dir, title="挑原片")

        script = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 390, height: 844}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => document.body.innerText.includes('挑录好的视频'), {timeout: 15000});

  // No horizontal scroll on 390px mobile.
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  assert.ok(overflow <= 1, `horizontal overflow on 390px: ${overflow}px`);

  // Check 01 and 03, then move 03 up twice via mobile button.
  await page.locator('[data-pick-name="01-intro.mp4"] input[type="checkbox"]').check();
  await page.locator('[data-pick-name="03-outro.mp4"] input[type="checkbox"]').check();
  await page.locator('[data-pick-name="03-outro.mp4"] [data-move="up"]').click();
  await page.locator('[data-pick-name="03-outro.mp4"] [data-move="up"]').click();
  const orderBefore = await page.locator('[data-pick-name]').evaluateAll(els => els.map(el => el.dataset.pickName));
  assert.equal(orderBefore[0], '03-outro.mp4');

  // Reload and confirm order + selection persisted in ctx.draft.
  await page.reload({waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => document.body.innerText.includes('挑录好的视频'), {timeout: 15000});
  const orderAfter = await page.locator('[data-pick-name]').evaluateAll(els => els.map(el => el.dataset.pickName));
  assert.equal(orderAfter[0], '03-outro.mp4');
  assert.equal(await page.locator('[data-pick-name="03-outro.mp4"] input[type="checkbox"]').isChecked(), true);
  assert.equal(await page.locator('[data-pick-name="01-intro.mp4"] input[type="checkbox"]').isChecked(), true);
  assert.equal(await page.locator('[data-pick-name="02-body.mp4"] input[type="checkbox"]').isChecked(), false);
  await page.waitForSelector('[data-design-id="relay-bar"]', {timeout: 15000});
  assert.match(await page.locator('[data-design-id="relay-bar"]').innerText(), /选了 2 段/);
  assert.equal(await page.locator('[data-design-id="relay-sub"] [data-rl-inline-acts] button').count(), 0);
} finally {
  await browser.close();
}
"""
        _run_node(node, script, [module, executable or "", env["base_url"],
                                 env["cookie_name"], env["cookie_value"], project["id"]])
    finally:
        env["stop"]()


def test_relay_states_slots_errors_queue_and_keyboard(tmp_path: Path, monkeypatch):
    node, module, executable = _resolve_playwright()
    env = _start_studio(tmp_path, monkeypatch)
    try:
        project = _create_project(env["app"], env["project_dir"], title="状态全测")
        script = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];
try {
  const ctx = await browser.newContext({viewport: {width: 390, height: 844}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push(e.message));

  // First test without projectId -> empty state.
  await page.goto(`${baseUrl}/#view=relay`, {waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => document.body.innerText.includes('策划台还没交稿过来'), {timeout: 15000});

  // Mount relay module directly in an isolated harness for deterministic state/slot/error/keyboard checks.
  const result = await page.evaluate(async (pid) => {
    const {mount} = await import('/pages/relay.js');
    const root = document.createElement('section');
    root.id = 'relay-test-host';
    document.body.innerHTML = '';
    document.body.append(root);

    const bars = Array.from({length: 170}, (_, i) => ({h: 0.25 + (i % 7) * 0.1, cut: i === 100}));
    let payload = {
      projectId: pid, title: '状态全测', group: '城市夜晚', line: 'desk', runId: 'sp_1111222233334444',
      version: 1, state: 'sound', readAt: new Date().toISOString(),
      steps: [
        {key: 'sent', state: 'done', note: '策划台，15:20', image: null},
        {key: 'received', state: 'done', note: '15:26 放进作品', image: null},
        {key: 'first', state: 'now', note: '准备第一版', image: null},
        {key: 'refine', state: 'todo', note: '还没打开', image: null},
        {key: 'return', state: 'todo', note: '你点了才传', image: null},
        {key: 'watch', state: 'todo', note: '在策划台看', image: null},
      ],
      progress: {step: 'sound', done: 1, total: 6, seconds: 12},
      queue: {ahead: 1},
      ask: null, fail: null,
      takes: [{no: 1, name: 'a.mp4', seconds: 12, state: 'done'}, {no: 2, name: 'b.mp4', seconds: 18, state: 'sound'}],
      candidates: [], first: null, sound: {url: '', seconds: 112, bars},
      listen: [], cuts: [], handledCount: 44,
      script: {version: 2, changed: null},
      editor: {id: 'concat', name: 'Concat', available: true, reason: null},
      films: {count: 0, lastVersionId: null},
      desk: {canReturn: true, expired: false, openUrl: null},
    };
    let shouldFail = null;
    const listeners = [];
    const ctx = {
      root, projectId: pid, revision: 1, screen: 'relay', draft: {},
      signal: new AbortController().signal,
      onDispose(fn) { listeners.push(fn); },
      go() {},
      stateBlock(state, opts = {}) { return `<div data-design-state="${state}">${opts.title || state}</div>`; },
      run: async (op) => {
        if (op === 'speech.show') {
          if (shouldFail) throw shouldFail;
          return {data: structuredClone(payload)};
        }
        return {data: {runId: payload.runId}};
      },
    };
    await mount(ctx);
    const listenSlot0 = root.querySelector('[data-slot="listen"]');
    const barSlot0 = root.querySelector('[data-slot="bar"]');
    const out = {};
    out.queueShown = root.innerText.includes('前面还有 1 件');
    out.soundTitle = root.querySelector('[data-design-id="relay-sub"]').innerText;
    out.emptySlotsNoBox = getComputedStyle(listenSlot0).borderTopWidth === '0px' && getComputedStyle(barSlot0).borderTopWidth === '0px';

    // Poll error keeps last good DOM visible!
    shouldFail = Object.assign(new Error('boom'), {state: 'error', status: 503, code: 'speech_unreadable'});
    await ctx.relay.reload();
    out.keptAfterError = root.innerText.includes('在取声音');
    out.errBanner = root.innerText.includes('没读到') || root.innerText.includes('交来的稿子');
    shouldFail = null;

    // Failed with verbatim fail.reason / fail.next
    payload.state = 'failed';
    payload.queue = null;
    payload.fail = {code: 'source_changed', takeNo: 2, step: 'sound', canRetry: true, mayDoubleCharge: false,
                    reason: '第 2 段被外部改写过', next: '请重新从策划台发一遍'};
    await ctx.relay.reload();
    out.queueHidden = !root.innerText.includes('前面还有');
    out.verbatimReason = root.innerText.includes('第 2 段被外部改写过') && root.innerText.includes('请重新从策划台发一遍');

    // Ready + keyboard on sound bars
    payload.state = 'ready';
    payload.fail = null;
    payload.first = {no: 1, seconds: 74, sourceSeconds: 112, previewUrl: '', removed: {pauses: 41, retakes: 6}, stale: false};
    await ctx.relay.reload();
    const bar99 = root.querySelector('[data-bar-index="99"]');
    bar99.focus();
    bar99.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowRight', bubbles: true}));
    out.keyMovedTo100 = document.activeElement?.dataset?.barIndex === '100';
    out.bar100Label = document.activeElement?.getAttribute('aria-label') || '';

    // Populating bar slot hides inline actions in relay-sub.
    payload.state = 'words';
    payload.progress = {step: 'words', done: 2, total: 6, seconds: 41};
    await ctx.relay.reload();
    out.inlineStopShownBeforeBar = !!root.querySelector('[data-design-id="relay-sub"] button');
    const mockBar = document.createElement('div');
    mockBar.textContent = 'S04 bar';
    barSlot0.append(mockBar);
    await new Promise(r => setTimeout(r, 20));
    out.inlineStopHiddenAfterBar = !root.querySelector('[data-design-id="relay-sub"] [data-rl-inline-acts] button');

    // Slots must be exact same DOM nodes across all state changes.
    out.sameListenSlot = root.querySelector('[data-slot="listen"]') === listenSlot0;
    out.sameBarSlot = root.querySelector('[data-slot="bar"]') === barSlot0;
    out.overflow390 = document.documentElement.scrollWidth - window.innerWidth;
    out.hasRelayApi = typeof ctx.relay?.data === 'function' && typeof ctx.relay?.on === 'function' &&
                      typeof ctx.relay?.reload === 'function' && typeof ctx.relay?.act === 'function' &&
                      typeof ctx.relay?.player?.seek === 'function' && typeof ctx.relay?.player?.playSound === 'function';
    for (const fn of listeners) fn();
    return out;
  }, projectId);

  assert.equal(result.queueShown, true);
  assert.match(result.soundTitle, /在取声音，第 2 段，共 6 段/);
  assert.equal(result.emptySlotsNoBox, true);
  assert.equal(result.keptAfterError, true);
  assert.equal(result.errBanner, true);
  assert.equal(result.queueHidden, true);
  assert.equal(result.verbatimReason, true);
  assert.equal(result.keyMovedTo100, true);
  assert.match(result.bar100Label, /去掉的/);
  assert.equal(result.inlineStopShownBeforeBar, true);
  assert.equal(result.inlineStopHiddenAfterBar, true);
  assert.equal(result.sameListenSlot, true);
  assert.equal(result.sameBarSlot, true);
  assert.ok(result.overflow390 <= 1, `mobile overflow: ${result.overflow390}`);
  assert.equal(result.hasRelayApi, true);
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
"""
        _run_node(node, script, [module, executable or "", env["base_url"],
                                 env["cookie_name"], env["cookie_value"], project["id"]])
    finally:
        env["stop"]()


def test_relay_s03b2_ui_behaviors(tmp_path: Path, monkeypatch):
    node, module, executable = _resolve_playwright()
    env = _start_studio(tmp_path, monkeypatch)
    try:
        project = _create_project(env["app"], env["project_dir"], title="S03b2交互检查")
        script = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push(e.message));
  await page.goto(`${baseUrl}/#view=relay`, {waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => !!document.body, {timeout: 15000});

  const out = await page.evaluate(async (pid) => {
    const {mount} = await import('/pages/relay.js');
    const host = document.createElement('section');
    document.body.innerHTML = '';
    document.body.append(host);

    const openedUrls = [];
    const origOpen = window.open;
    window.open = (url, target, feat) => { openedUrls.push({url, target, feat}); return null; };

    const wentTo = [];
    const baseSteps = [
      {key: 'sent', state: 'done', note: '策划台，15:20', image: null},
      {key: 'received', state: 'done', note: '15:26 放进作品', image: null},
      {key: 'first', state: 'now', note: '准备第一版', image: null},
      {key: 'refine', state: 'todo', note: '还没打开', image: null},
      {key: 'return', state: 'todo', note: '你点了才传', image: null},
      {key: 'watch', state: 'todo', note: '在策划台看', image: null},
    ];
    let payload = {
      projectId: pid, title: 'S03b2', group: '城市夜晚', line: 'desk', runId: 'sp_1111222233334444',
      version: 0, state: 'sound', readAt: new Date().toISOString(),
      steps: baseSteps, progress: {step: 'sound', done: 1, total: 4, seconds: 5},
      queue: null, ask: null, fail: null,
      takes: [
        {no: 1, name: 'a.mp4', seconds: 10, state: 'done'},
        {no: 2, name: 'b.mp4', seconds: 10, state: 'sound'},
        {no: 3, name: 'c.mp4', seconds: 10, state: 'todo'},
        {no: 4, name: 'd.mp4', seconds: 10, state: 'failed'},
      ],
      candidates: [], first: null, sound: null, listen: [], cuts: [], handledCount: 0,
      script: {version: 2, changed: null},
      editor: {id: 'concat', name: 'Concat', available: true, reason: null},
      films: {count: 0, lastVersionId: null},
      desk: {canReturn: true, expired: false, openUrl: 'https://desk.example/work/1'},
      unreadableRuns: 1,
      doubleCharge: null,
    };
    let shouldFail = null;
    const cleanups = [];
    const rctx = {
      root: host, projectId: pid, revision: 1, screen: 'relay', draft: {},
      signal: new AbortController().signal,
      onDispose(fn) { cleanups.push(fn); },
      go(screen) { wentTo.push(screen); },
      stateBlock(state, opts = {}) {
        return `<div data-design-state="${state}"><span>${opts.title || ''}</span>` +
               (opts.label ? `<button type="button" data-state-action="${opts.action || ''}">${opts.label}</button>` : '') +
               `</div>`;
      },
      run: async (op) => {
        if (op === 'speech.show') {
          if (shouldFail) throw shouldFail;
          return {data: structuredClone(payload)};
        }
        return {data: {runId: payload.runId}};
      },
    };
    await mount(rctx);
    const res = {};

    // 1) unreadableRuns banner & sound take labels
    res.unreadableShown = host.innerText.includes('有一次记录没读到');
    res.soundLabels = [...host.querySelectorAll('.rl-row-state')].map(el => el.textContent.trim());

    // 2) read error banner button reads 再试一次 (not 重试)
    shouldFail = Object.assign(new Error('err'), {state: 'error', status: 503, code: 'speech_unreadable'});
    await rctx.relay.reload();
    res.retryBtnLabel = host.querySelector('[data-rl-retry-read]')?.textContent?.trim();
    shouldFail = null;

    // 3) words phase labels + fail.step === 'words' -> 没转成
    payload.state = 'words';
    payload.fail = {code: 'transcribe_failed', takeNo: 4, step: 'words', reason: '没转成'};
    payload.takes = [
      {no: 1, name: 'a.mp4', seconds: 10, state: 'done'},
      {no: 2, name: 'b.mp4', seconds: 10, state: 'submitted'},
      {no: 3, name: 'c.mp4', seconds: 10, state: 'todo'},
      {no: 4, name: 'd.mp4', seconds: 10, state: 'failed'},
    ];
    await rctx.relay.reload();
    res.wordsLabels = [...host.querySelectorAll('.rl-row-state')].map(el => el.textContent.trim());

    // 4) doubleCharge dialog uses server cap & lists ALL segments
    payload.state = 'stopped';
    payload.fail = null;
    payload.unreadableRuns = 0;
    payload.doubleCharge = {takeNos: [2, 3], cap: 0.05};
    payload.takes = [
      {no: 1, name: 'a.mp4', seconds: 10, state: 'done'},
      {no: 2, name: 'b.mp4', seconds: 10, state: 'unknown'},
      {no: 3, name: 'c.mp4', seconds: 10, state: 'unknown'},
    ];
    await rctx.relay.reload();
    res.unreadableHidden = host.querySelector('[data-rl-unreadable-banner]').hidden;
    host.querySelector('[data-design-id="relay-sub"] button').click();
    await new Promise(r => setTimeout(r, 30));
    const dlg = document.querySelector('dialog[open]');
    res.dlgText = dlg ? dlg.innerText : '';
    dlg?.querySelector('[data-rl-dlg="cancel"]')?.click();
    await new Promise(r => setTimeout(r, 30));

    // 5) expired 去策划台: https -> window.open, http/null -> settings (never inbox)
    payload.state = 'expired';
    payload.doubleCharge = null;
    payload.desk = {canReturn: true, expired: true, openUrl: 'https://desk.example/work/1'};
    await rctx.relay.reload();
    host.querySelector('[data-design-id="relay-sub"] button').click();
    payload.desk.openUrl = 'http://insecure.example/work/1';
    await rctx.relay.reload();
    host.querySelector('[data-design-id="relay-sub"] button').click();

    // 6) empty 去策划台: https -> window.open, null -> settings
    payload.state = 'empty';
    payload.desk = {canReturn: false, expired: false, openUrl: 'https://desk.example/empty'};
    await rctx.relay.reload();
    host.querySelector('[data-state-action]').click();
    payload.desk.openUrl = null;
    await rctx.relay.reload();
    host.querySelector('[data-state-action]').click();

    // 7) pick list: no redraw during drag across 3 reloads, and keyboard move keeps focus
    payload.state = 'pick';
    payload.candidates = [
      {name: '01.mp4', seconds: 5, sizeMb: 1, assetId: null, version: null, thumb: null},
      {name: '02.mp4', seconds: 6, sizeMb: 1, assetId: null, version: null, thumb: null},
      {name: '03.mp4', seconds: 7, sizeMb: 1, assetId: null, version: null, thumb: null},
    ];
    await rctx.relay.reload();
    const row0 = host.querySelector('[data-pick-name="01.mp4"]');
    row0.dispatchEvent(new Event('dragstart', {bubbles: true}));
    await rctx.relay.reload();
    await rctx.relay.reload();
    await rctx.relay.reload();
    res.sameRowDuringDrag = host.querySelector('[data-pick-name="01.mp4"]') === row0;
    row0.dispatchEvent(new Event('dragend', {bubbles: true}));

    // Same content reload does not replace DOM either.
    const row0After = host.querySelector('[data-pick-name="01.mp4"]');
    await rctx.relay.reload();
    res.sameRowNoChange = host.querySelector('[data-pick-name="01.mp4"]') === row0After;

    // Move 01 down twice via button -> ends at index 2, focus lands on up button (since down disabled).
    let downBtn = host.querySelector('[data-pick-name="01.mp4"] [data-move="down"]');
    downBtn.focus();
    downBtn.click();
    res.focusAfterFirstDown = {
      name: document.activeElement?.closest('[data-pick-name]')?.dataset?.pickName,
      dir: document.activeElement?.dataset?.move,
    };
    document.activeElement.click();
    res.focusAfterSecondDown = {
      name: document.activeElement?.closest('[data-pick-name]')?.dataset?.pickName,
      dir: document.activeElement?.dataset?.move,
    };
    res.finalPickOrder = [...host.querySelectorAll('[data-pick-name]')].map(el => el.dataset.pickName);

    res.openedUrls = openedUrls;
    res.wentTo = wentTo;
    window.open = origOpen;
    for (const fn of cleanups) fn();
    return res;
  }, projectId);

  assert.equal(out.unreadableShown, true);
  assert.equal(out.unreadableHidden, true);
  assert.deepEqual(out.soundLabels, ['取好了', '在取', '还没轮到', '没取成']);
  assert.equal(out.retryBtnLabel, '再试一次');
  assert.deepEqual(out.wordsLabels, ['转好了', '在转', '还没轮到', '没转成']);
  assert.match(out.dlgText, /第 2、3 段可能已经扣过钱/);
  assert.match(out.dlgText, /0\.05 元/);
  assert.deepEqual(out.openedUrls.map(x => x.url), ['https://desk.example/work/1', 'https://desk.example/empty']);
  assert.equal(out.openedUrls.every(x => x.target === '_blank'), true);
  assert.deepEqual(out.wentTo, ['settings', 'settings']);
  assert.equal(out.sameRowDuringDrag, true);
  assert.equal(out.sameRowNoChange, true);
  assert.deepEqual(out.focusAfterFirstDown, {name: '01.mp4', dir: 'down'});
  assert.deepEqual(out.focusAfterSecondDown, {name: '01.mp4', dir: 'up'});
  assert.deepEqual(out.finalPickOrder, ['02.mp4', '03.mp4', '01.mp4']);
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
"""
        _run_node(node, script, [module, executable or "", env["base_url"],
                                 env["cookie_name"], env["cookie_value"], project["id"]])
    finally:
        env["stop"]()


def test_relay_steps_copy_taipei_tz_and_thumb_cache(tmp_path: Path, monkeypatch):
    """Verify _steps_view Taipei copy, empty=all-todo, local copy, and non-blocking single-shot thumbnail cache."""
    import urllib.request

    # 1) Pure _steps_view tests independent of host timezone.
    monkeypatch.setenv("TZ", "America/New_York")
    if hasattr(time, "tzset"):
        time.tzset()
    try:
        desk_ledger = {
            "deliveredAt": "2026-12-25T07:20:00Z",  # 15:20 Taipei
            "createdAt": "2026-12-25T07:26:00Z",    # 15:26 Taipei
            "first": {"no": 1, "builtAt": "2026-12-25T07:31:00Z"},  # 15:31 Taipei
        }
        imgs = {"sent": "/a.jpg", "received": "/b.jpg", "refine": "/c.jpg"}
        s_desk = studio_speech._steps_view(desk_ledger, "ready", line="desk", script_ver=2, refining=False, step_images=imgs)
        assert [(s["key"], s["state"], s["note"], s["image"]) for s in s_desk] == [
            ("sent", "done", "策划台，15:20", "/a.jpg"),
            ("received", "done", "15:26 放进作品", "/b.jpg"),
            ("first", "done", "15:31 自动剪好", None),
            ("refine", "now", "在等你", "/c.jpg"),
            ("return", "todo", "你点了才传", None),
            ("watch", "todo", "在策划台看", None),
        ]
        # Refining state changes refine note to 精修中.
        s_ref = studio_speech._steps_view(desk_ledger, "refining", line="desk", script_ver=2, refining=True, step_images=imgs)
        assert s_ref[3]["state"] == "now" and s_ref[3]["note"] == "精修中"
        # Old record without builtAt -> 自动剪好.
        old_ledger = {**desk_ledger, "first": {"no": 1}}
        s_old = studio_speech._steps_view(old_ledger, "ready", line="desk", script_ver=2, refining=False)
        assert s_old[2]["note"] == "自动剪好"
        # Empty state -> ALL steps todo, no checkmarks, no images.
        s_empty_desk = studio_speech._steps_view(desk_ledger, "empty", line="desk", script_ver=2, refining=False, step_images=imgs)
        assert all(s["state"] == "todo" and s["image"] is None for s in s_empty_desk)
        s_empty_local = studio_speech._steps_view({}, "empty", line="local", script_ver=1, refining=False, step_images=imgs)
        assert len(s_empty_local) == 5
        assert all(s["state"] == "todo" and s["image"] is None for s in s_empty_local)
        # Local 5 steps never mention 策划台.
        s_local = studio_speech._steps_view(
            {"createdAt": "2026-12-25T07:26:00Z", "takes": [{"no": 1}], "first": {"no": 1, "builtAt": "2026-12-25T07:31:00Z"}},
            "ready", line="local", script_ver=2, refining=False, step_images=imgs,
        )
        assert len(s_local) == 5
        assert all("策划台" not in s["note"] for s in s_local)
        assert s_local[1]["note"] == "15:26 放进作品"
        assert s_local[2]["note"] == "15:31 自动剪好"
        assert s_local[3]["state"] == "now" and s_local[3]["note"] == "在等你"
    finally:
        monkeypatch.delenv("TZ", raising=False)
        if hasattr(time, "tzset"):
            time.tzset()

    # 2) Real server: non-blocking background thumbnail extraction + 20 consecutive reads run ffmpeg only 3 times.
    env = _start_studio(tmp_path, monkeypatch)
    try:
        proj_dir = env["project_dir"] / "thumb-work"
        proj_dir.mkdir(parents=True, exist_ok=True)
        for idx, color in ((1, "0x2b5f66"), (6, "0xc98a4a")):
            subprocess.run([
                "ffmpeg", "-y", "-v", "error", "-nostdin",
                "-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=25:d=1.2",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                str(proj_dir / f"take-0{idx}.mp4"),
            ], check=True, timeout=60)
        project = _create_project(env["app"], proj_dir, title="小图缓存测试", platform="城市夜晚", script_text="第一句。")
        run_id = "sp_a1b2c3d4e5f60718"
        media_dir = env["state_dir"] / "speech" / project["id"] / run_id
        media_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-nostdin",
            "-f", "lavfi", "-i", "color=c=0x466d85:s=320x180:r=25:d=1.2",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(media_dir / "first-1.mp4"),
        ], check=True, timeout=60)
        ledger = {
            "schema": 1, "runId": run_id, "projectId": project["id"], "line": "desk",
            "version": 1, "state": "ready", "editor": "concat",
            "projectDir": str(proj_dir), "mediaRoot": str(env["media_root"]),
            "deliveredAt": "2026-12-25T07:20:00Z",
            "takes": [
                {"no": i, "name": f"take-0{i}.mp4", "path": str(proj_dir / f"take-0{i}.mp4"),
                 "sha256": f"{i}" * 64, "takeKey": f"{i}" * 32, "seconds": 1.2, "state": "done"}
                for i in range(1, 7)
            ],
            "first": {"no": 1, "seconds": 1.2, "sourceSeconds": 7.2, "removed": {"pauses": 0, "retakes": 0}, "builtAt": "2026-12-25T07:31:00Z"},
            "sound": {"seconds": 7.2, "bars": []},
            "listen": [], "cuts": [], "handledCount": 0,
            "scriptSnapshot": {"version": 2, "segments": [{"id": "s1", "text": "第一句。"}]},
            "scriptText": "第一句。",
            "createdAt": "2026-12-25T07:26:00Z", "updatedAt": "2026-12-25T07:31:00Z",
        }
        studio_speech._write_ledger(env["app"], ledger)

        calls = {"n": 0}
        orig_extract = studio_speech._extract_frame_jpeg

        def counting_extract(src: Path, dest: Path) -> bool:
            calls["n"] += 1
            return orig_extract(src, dest)

        monkeypatch.setattr(studio_speech, "_extract_frame_jpeg", counting_extract)
        studio_speech._THUMB_STATE.clear()

        # First call returns immediately with None while background extracts.
        first_payload = studio_speech._build_show_payload(env["app"], project["id"], ledger)
        assert all(s["image"] is None for s in first_payload["steps"])

        # Wait until all 3 thumbnails are written on disk.
        deadline = time.monotonic() + 15.0
        ready_payload = None
        while time.monotonic() < deadline:
            p = studio_speech._build_show_payload(env["app"], project["id"], ledger)
            if p["steps"][0]["image"] and p["steps"][1]["image"] and p["steps"][3]["image"]:
                ready_payload = p
                break
            time.sleep(0.1)
        assert ready_payload is not None
        assert ready_payload["steps"][2]["image"] is None
        assert ready_payload["first"]["posterUrl"] == ready_payload["steps"][3]["image"]
        assert calls["n"] == 3

        # 20 more consecutive reads trigger 0 extra extractions.
        for _ in range(20):
            again = studio_speech._build_show_payload(env["app"], project["id"], ledger)
            assert again["steps"][0]["image"] == ready_payload["steps"][0]["image"]
        assert calls["n"] == 3

        # Verify HTTP serving returns image/jpeg.
        for url_path in (ready_payload["steps"][0]["image"], ready_payload["steps"][1]["image"], ready_payload["steps"][3]["image"]):
            req = urllib.request.Request(
                f"{env['base_url']}{url_path}",
                headers={"Cookie": f"{env['cookie_name']}={env['cookie_value']}"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                assert resp.status == 200
                assert resp.headers.get("Content-Type", "").startswith("image/jpeg")
                assert len(resp.read()) > 100
    finally:
        env["stop"]()


def test_relay_screenshots_against_draft(tmp_path: Path, monkeypatch):
    """Capture draft-parity and all non-draft state screenshots into ~/.photo-content-os/evidence/pdesk-s03b/."""
    import math
    node, module, executable = _resolve_playwright()
    out_dir = Path.home() / ".photo-content-os" / "evidence" / "pdesk-s03b"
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
        # Generate visibly structured evening-street style scenes (no solid black blocks, no font dependency).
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
        # First and last take videos with distinct visible frames for step thumbnails.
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

        bars = []
        for i in range(170):
            env_h = 0.25 + 0.65 * abs(math.sin(i * 0.23)) * (0.55 + 0.45 * math.sin(i * 0.07 + 0.5))
            if i < 6 or i > 163:
                env_h *= 0.45
            cut = (32 <= i <= 41) or (66 <= i <= 76) or (118 <= i <= 126) or (i % 19 == 0 and 15 < i < 155)
            bars.append({"h": round(max(0.12, min(0.95, env_h)), 2), "cut": bool(cut)})

        ledger = {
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
            "listen": [], "cuts": [], "handledCount": 44,
            "scriptSnapshot": {"version": 2, "segments": [{"id": "s1", "text": "第一句。"}, {"id": "s2", "text": "第二句。"}]},
            "scriptText": "第一句。\n第二句。",
            "createdAt": "2026-12-25T07:26:00Z", "updatedAt": "2026-12-25T07:31:00Z",
        }
        write_json_atomic(env["state_dir"] / "speech" / project["id"] / f"{run_id}.json", ledger, mode=0o600)

        # Warm up background thumbnails via the REAL _build_show_payload before taking screenshots.
        studio_speech._THUMB_STATE.clear()
        deadline = time.monotonic() + 15.0
        warmed = None
        while time.monotonic() < deadline:
            p = studio_speech._build_show_payload(env["app"], project["id"], ledger)
            if p["steps"][0]["image"] and p["steps"][1]["image"] and p["steps"][3]["image"]:
                warmed = p
                break
            time.sleep(0.1)
        assert warmed is not None, "step thumbnails did not finish generating in background"
        assert [s["note"] for s in warmed["steps"]] == [
            "策划台，15:20", "15:26 放进作品", "15:31 自动剪好", "在等你", "你点了才传", "在策划台看",
        ]
        script = r"""
import path from 'node:path';
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId, outDir, barsJson] = process.argv.slice(1);
const bars = JSON.parse(barsJson);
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
  // 1) Draft parity shots against real server + real shell + real thumbnails + computed geometry assertions.
  const paritySpecs = [
    {name: 'relay-u-full.jpg', width: 1594, height: 884, scale: 2},
    {name: 'relay-d-full.jpg', width: 1920, height: 1080, scale: 1},
    {name: 'relay-m-full.jpg', width: 390, height: 844, scale: 2},
  ];
  for (const spec of paritySpecs) {
    const ctx = await browser.newContext({
      viewport: {width: spec.width, height: spec.height},
      deviceScaleFactor: spec.scale,
      reducedMotion: 'reduce',
    });
    await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
    const page = await ctx.newPage();
    await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
    await page.waitForFunction(() => document.body.innerText.includes('第 1 版剪好了'), null, {timeout: 15000});
    await page.waitForTimeout(250);
    await saveFull(page, spec.name, spec);

    const m = await page.evaluate(() => {
      const box = sel => {
        const el = document.querySelector(sel);
        if (!el) return null;
        const r = el.getBoundingClientRect();
        const cs = getComputedStyle(el);
        return {
          w: r.width, h: r.height, top: r.top, left: r.left, right: r.right, bottom: r.bottom,
          mb: parseFloat(cs.marginBottom), pt: parseFloat(cs.paddingTop), pr: parseFloat(cs.paddingRight),
          pb: parseFloat(cs.paddingBottom), pl: parseFloat(cs.paddingLeft),
          col: cs.color, fs: parseFloat(cs.fontSize), fit: cs.objectFit, gap: cs.columnGap, rgap: cs.rowGap,
          cols: cs.gridTemplateColumns,
        };
      };
      const stepImgs = [...document.querySelectorAll('[data-design-id="relay-steps"] img')].map(img => ({
        src: img.getAttribute('src'), complete: img.complete, nw: img.naturalWidth,
      }));
      const groupBtn = document.querySelector('[data-design-id="relay-head"] [data-rl-go="files"]');
      const vid = document.querySelector('[data-design-id="relay-player"] video');
      const legs = [...document.querySelectorAll('[data-design-id="relay-sound"] .rl-leg')].map(el => getComputedStyle(el).color);
      const hint = getComputedStyle(document.querySelector('[data-design-id="relay-sound"] .rl-sound-hint')).color;
      return {
        head: box('[data-design-id="relay-head"]'),
        steps: box('[data-design-id="relay-steps"]'),
        sub: box('[data-design-id="relay-sub"]'),
        two: box('.rl-two-col'),
        listen: box('[data-slot="listen"]'),
        mediaCol: box('.rl-media-col'),
        player: box('[data-design-id="relay-player"]'),
        videoFit: vid ? getComputedStyle(vid).objectFit : '',
        poster: vid ? vid.getAttribute('poster') : '',
        sound: box('[data-design-id="relay-sound"]'),
        bars: box('[data-design-id="relay-sound"] .rl-bars-row'),
        tag: box('[data-design-id="relay-head"] .rl-script-tag'),
        groupIsBtn: !!groupBtn,
        groupCol: groupBtn ? getComputedStyle(groupBtn).color : '',
        legs, hint, stepImgs,
        overflow: document.documentElement.scrollWidth - window.innerWidth,
        playBtn: box('[data-design-id="relay-player"] .rl-play-btn'),
      };
    });
    const assertNear = (a, b, tol, label) => {
      if (!(Math.abs(a - b) <= tol)) throw new Error(`${spec.name} ${label}: got ${a}, expected ${b}`);
    };
    assertNear(m.player.w / m.player.h, 21 / 10, 0.03, 'player aspect 21/10');
    if (m.player.w <= 0 || m.player.h <= 0) throw new Error(`${spec.name} player zero size`);
    if (m.videoFit !== 'cover') throw new Error(`${spec.name} paused video fit=${m.videoFit}`);
    if (!m.poster || !m.poster.includes('thumb-first.jpg')) throw new Error(`${spec.name} missing poster: ${m.poster}`);
    assertNear(m.sound.pt, 14, 1, 'sound pt');
    assertNear(m.sound.pr, 16, 1, 'sound pr');
    assertNear(m.sound.pb, 12, 1, 'sound pb');
    assertNear(m.bars.h, 72, 1, 'bars h');
    if (!m.legs.every(c => c === m.hint)) throw new Error(`${spec.name} legend colors mismatch: ${m.legs} vs ${m.hint}`);
    if (!m.groupIsBtn) throw new Error(`${spec.name} group breadcrumb is not clickable files button`);
    assertNear(m.tag.fs, 12, 0.5, 'script tag font-size');
    assertNear(m.tag.h, 21.6, 1, 'script tag height');
    assertNear(m.playBtn.w, 60, 1, 'play btn w');
    if (m.stepImgs.length !== 3 || !m.stepImgs.every(i => i.complete && i.nw > 0)) {
      throw new Error(`${spec.name} step images bad: ${JSON.stringify(m.stepImgs)}`);
    }
    if (m.overflow > 1) throw new Error(`${spec.name} horizontal overflow=${m.overflow}`);
    if (spec.width >= 1000) {
      assertNear(parseFloat(m.two.gap), 20, 1, 'two col gap');
      assertNear(parseFloat(m.mediaCol.rgap), 16, 1, 'media col row gap');
      assertNear(m.head.mb, 20, 1, 'head mb');
      assertNear(m.steps.mb, 22, 1, 'steps mb');
      assertNear(m.sub.mb, 20, 1, 'sub mb');
      const parts = m.two.cols.split(/\s+/).map(parseFloat);
      if (parts.length !== 2) throw new Error(`${spec.name} expected 2 grid cols: ${m.two.cols}`);
      assertNear(parts[1], 332, 1, 'right col 332px');
      // Toggle playing mode via dataset to assert object-fit switches to contain without cropping.
      const playFit = await page.evaluate(() => {
        const card = document.querySelector('[data-design-id="relay-player"]');
        card.dataset.playing = 'true';
        const fit = getComputedStyle(card.querySelector('video')).objectFit;
        card.dataset.playing = 'false';
        return fit;
      });
      if (playFit !== 'contain') throw new Error(`${spec.name} playing video fit=${playFit}`);
    } else {
      assertNear(m.head.mb, 16, 1, 'mobile head mb');
      assertNear(m.steps.mb, 22, 1, 'mobile steps mb');
      assertNear(m.sub.mb, 16, 1, 'mobile sub mb');
      assertNear(parseFloat(m.two.rgap), 20, 1, 'mobile two col gap');
    }
    await ctx.close();
  }

  // 2) All non-draft state shots (-pc 1594x884, -m 390x844)
  const modes = [
    'loading', 'empty', 'unreadable', 'pick', 'idle', 'sound', 'asking',
    'words', 'building', 'failed', 'stopped', 'interrupted', 'expired',
    'unreadable-run', 'unknown-dialog',
  ];
  for (const mode of modes) {
    for (const vp of [{suf: 'pc', width: 1594, height: 884, scale: 1}, {suf: 'm', width: 390, height: 844, scale: 2}]) {
      const ctx = await browser.newContext({
        viewport: {width: vp.width, height: vp.height},
        deviceScaleFactor: vp.scale,
        reducedMotion: 'reduce',
      });
      await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
      const page = await ctx.newPage();
      await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
      await page.waitForFunction(() => document.body.innerText.includes('第 1 版剪好了'), null, {timeout: 15000});
      await page.evaluate(async ({mode, pid, bars}) => {
        const host = document.querySelector('#desk-page');
        host.innerHTML = '';
        const {mount} = await import('/pages/relay.js');
        const {stateBlock} = await import('/ui/desk.js');
        if (mode === 'loading') {
          host.innerHTML = stateBlock('loading', {screen: 'relay', seconds: 4});
          return;
        }
        const steps = mode === 'empty' ? [
          {key: 'sent', state: 'todo', note: '策划台', image: null},
          {key: 'received', state: 'todo', note: '放进作品', image: null},
          {key: 'first', state: 'todo', note: '准备第一版', image: null},
          {key: 'refine', state: 'todo', note: '还没打开', image: null},
          {key: 'return', state: 'todo', note: '你点了才传', image: null},
          {key: 'watch', state: 'todo', note: '在策划台看', image: null},
        ] : [
          {key: 'sent', state: 'done', note: '策划台，15:20', image: null},
          {key: 'received', state: 'done', note: '15:26 放进作品', image: null},
          {key: 'first', state: ['ready', 'expired'].includes(mode) ? 'done' : 'now', note: ['ready', 'expired'].includes(mode) ? '15:31 自动剪好' : '准备第一版', image: null},
          {key: 'refine', state: mode === 'expired' ? 'now' : 'todo', note: mode === 'expired' ? '在等你' : '还没打开', image: null},
          {key: 'return', state: 'todo', note: '你点了才传', image: null},
          {key: 'watch', state: 'todo', note: '在策划台看', image: null},
        ];
        const takesBase = [
          {no: 1, name: '口播-01.mp4', seconds: 18.4, state: 'done'},
          {no: 2, name: '口播-02.mp4', seconds: 21.0, state: mode === 'sound' ? 'sound' : mode === 'words' ? 'submitted' : mode === 'unknown-dialog' ? 'unknown' : 'done'},
          {no: 3, name: '口播-03.mp4', seconds: 19.2, state: mode === 'failed' ? 'failed' : mode === 'unknown-dialog' ? 'unknown' : 'todo'},
          {no: 4, name: '口播-04.mp4', seconds: 16.8, state: 'todo'},
        ];
        const stateMap = {
          'unreadable-run': 'ready',
          'unknown-dialog': 'stopped',
          'unreadable': 'ready',
        };
        const data = {
          projectId: pid, title: '夜景通勤', group: '城市夜晚', line: mode === 'pick' ? 'local' : 'desk',
          runId: mode === 'empty' || mode === 'pick' ? null : 'sp_0123456789abcdef',
          version: ['building', 'expired', 'unreadable-run'].includes(mode) ? 1 : 0,
          state: stateMap[mode] || mode,
          readAt: new Date().toISOString(),
          steps: mode === 'pick' ? [
            {key: 'script', state: 'done', note: '口播稿第 2 版', image: null},
            {key: 'takes', state: 'now', note: '等挑视频', image: null},
            {key: 'first', state: 'todo', note: '准备第一版', image: null},
            {key: 'refine', state: 'todo', note: '还没打开', image: null},
            {key: 'film', state: 'todo', note: '还没出片', image: null},
          ] : steps,
          progress: mode === 'sound' ? {step: 'sound', done: 1, total: 4, seconds: 8}
                  : mode === 'words' ? {step: 'words', done: 1, total: 4, seconds: 41}
                  : null,
          queue: null,
          ask: mode === 'asking' ? {askId: 'ask_demo', takes: 3, minutes: 1, cap: 0.02, via: '百炼', state: 'pending'} : null,
          fail: mode === 'failed' ? {code: 'transcribe_failed', takeNo: 3, step: 'words', reason: '第 3 段没转成，对方没有收钱', next: '点「再试一次」再转一次', canRetry: true, mayDoubleCharge: false} : null,
          takes: mode === 'empty' || mode === 'pick' ? [] : takesBase,
          candidates: mode === 'pick' ? [
            {name: '01-开场.mp4', seconds: 32, sizeMb: 18, assetId: null, version: null, thumb: null},
            {name: '02-夜景主体.mp4', seconds: 54, sizeMb: 31, assetId: null, version: null, thumb: null},
            {name: '03-收尾.mp4', seconds: 44, sizeMb: 25, assetId: null, version: null, thumb: null},
          ] : [],
          first: ['building', 'expired', 'unreadable-run'].includes(mode)
            ? {no: 1, seconds: 74, sourceSeconds: 112, previewUrl: '', removed: {pauses: 41, retakes: 6}, stale: false}
            : null,
          sound: ['building', 'expired', 'unreadable-run'].includes(mode)
            ? {url: '', seconds: 112, bars}
            : null,
          listen: [], cuts: [], handledCount: 44,
          script: {version: 2, changed: null},
          editor: {id: 'concat', name: 'Concat', available: true, reason: null},
          films: {count: 0, lastVersionId: null},
          desk: {canReturn: mode !== 'pick', expired: mode === 'expired', openUrl: 'https://desk.example/work/1'},
          unreadableRuns: mode === 'unreadable-run' ? 1 : 0,
          doubleCharge: mode === 'unknown-dialog' ? {takeNos: [2, 3], cap: 0.02} : null,
        };
        const ctxObj = {
          root: host, projectId: pid, revision: 1, screen: 'relay', draft: mode === 'pick' ? {pickSelected: ['01-开场.mp4', '02-夜景主体.mp4']} : {},
          signal: new AbortController().signal, onDispose() {}, go() {},
          stateBlock: (s, o) => stateBlock(s, {screen: 'relay', ...o}),
          run: async (op) => {
            if (op === 'speech.show' && mode === 'unreadable') {
              throw Object.assign(new Error('unreadable'), {state: 'error', status: 503, code: 'speech_unreadable'});
            }
            return {data};
          },
        };
        await mount(ctxObj);
        if (mode === 'unknown-dialog') {
          host.querySelector('[data-design-id="relay-sub"] button')?.click();
          await new Promise(r => setTimeout(r, 80));
        }
        if (mode === 'empty') {
          const btns = [...host.querySelectorAll('.rl-empty-acts button')];
          if (btns.length !== 2) throw new Error(`empty acts count=${btns.length}`);
          const r0 = btns[0].getBoundingClientRect();
          const r1 = btns[1].getBoundingClientRect();
          if (Math.abs((r0.top + r0.height / 2) - (r1.top + r1.height / 2)) > 2) {
            throw new Error(`empty buttons not side-by-side: y0=${r0.top} y1=${r1.top}`);
          }
          if (!(r1.left > r0.right)) {
            throw new Error(`empty buttons overlap or wrapped: r0.right=${r0.right} r1.left=${r1.left}`);
          }
          const doneSteps = host.querySelectorAll('[data-design-id="relay-steps"] .wf-done').length;
          if (doneSteps !== 0) throw new Error(`empty state has ${doneSteps} done steps`);
        }
      }, {mode, pid: projectId, bars});
      await page.waitForTimeout(200);
      await saveFull(page, `relay-st-${mode}-${vp.suf}.jpg`, vp);
      await ctx.close();
    }
  }
} finally {
  await browser.close();
}
"""
        _run_node(
            node, script,
            [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"],
             project["id"], str(out_dir), json.dumps(bars)],
            timeout=300,
        )
        assert (out_dir / "relay-u-full.jpg").is_file()
        assert (out_dir / "relay-d-full.jpg").is_file()
        assert (out_dir / "relay-m-full.jpg").is_file()
        assert len(list(out_dir.glob("relay-st-*.jpg"))) == 30
    finally:
        env["stop"]()


def test_relay_sound_bar_boundary_timeupdate_does_not_regress_bar(tmp_path: Path, monkeypatch):
    """Microsecond truncation right at bar 59's left boundary must not knock active highlight back to bar 58."""
    node, module, executable = _resolve_playwright()
    provider = _FakeProvider()
    env = _start_studio(tmp_path, monkeypatch, provider=provider)
    try:
        project = _create_project(env["app"], env["project_dir"], title="边界高亮测试", platform="抖音")
        bars = [{"h": 0.5, "cut": False} for _ in range(170)]
        script = r"""
import assert from 'node:assert/strict';
const [pwModule, executable, baseUrl, cookieName, cookieValue, projectId, barsJson] = process.argv.slice(1);
const bars = JSON.parse(barsJson);
const {chromium} = await import(pwModule);
const browser = await chromium.launch({executablePath: executable || undefined, headless: true});
try {
  const ctx = await browser.newContext({viewport: {width: 1280, height: 800}});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl, httpOnly: true, sameSite: 'Strict'}]);
  const page = await ctx.newPage();
  await page.goto(`${baseUrl}/`, {waitUntil: 'domcontentloaded'});
  const result = await page.evaluate(async ({pid, bars}) => {
    const {mount} = await import('/pages/relay.js');
    const host = document.createElement('div');
    document.body.replaceChildren(host);
    const data = {
      projectId: pid, title: '边界高亮测试', group: '其他作品', line: 'desk', runId: 'r1',
      version: 1, state: 'ready', readAt: new Date().toISOString(),
      steps: [{key: 'first', state: 'done', note: '已剪好'}],
      first: {no: 1, seconds: 10.0, sourceSeconds: 19.2, url: '', posterUrl: null, removed: {pauses: 0, retakes: 0}, stale: false},
      sound: {url: '/fake-sound.m4a', seconds: 19.2, bars},
      listen: [], cuts: [], handledCount: 0, takes: [], candidates: [],
      script: {version: 1, changed: false}, editor: null, films: {count: 0}, desk: {canReturn: true, expired: false},
    };
    await mount({
      root: host, projectId: pid, revision: 1, screen: 'relay', draft: {},
      signal: new AbortController().signal, onDispose() {}, go() {},
      stateBlock: () => '',
      run: async () => ({data}),
    });
    const audio = host.querySelector('audio');
    Object.defineProperty(audio, 'duration', {configurable: true, get: () => 19.2});
    Object.defineProperty(audio, 'readyState', {configurable: true, get: () => 4});
    let ct = 0;
    Object.defineProperty(audio, 'currentTime', {configurable: true, get: () => ct, set: v => { ct = v; }});
    audio.play = () => Promise.resolve();

    host.querySelector('[data-bar-index="59"]').click();
    // Simulate Chromium microsecond truncation of (59 / 170) * 19.2 = 6.6635294117647055 -> 6.663529
    ct = 6.663529;
    audio.dispatchEvent(new Event('timeupdate'));
    const curRect = host.querySelector('svg.rl-bars-svg rect[data-current="true"]');
    return {curIdx: curRect ? Number(curRect.dataset.barRect) : -1, ct};
  }, {pid: projectId, bars});
  assert.equal(result.curIdx, 59, `boundary microsecond truncation regressed active bar: ${JSON.stringify(result)}`);
  console.log('OK');
} finally {
  await browser.close();
}
"""
        _run_node(
            node, script,
            [module, executable or "", env["base_url"], env["cookie_name"], env["cookie_value"],
             project["id"], json.dumps(bars)],
            timeout=120,
        )
    finally:
        env["stop"]()


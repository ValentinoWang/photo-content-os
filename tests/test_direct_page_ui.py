"""S05b r2 UI tests for studio/static/pages/direct.js: contracts, real walkthrough, edge states, and draft-parity captures."""
from __future__ import annotations

import hashlib
import http.client
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import wave
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from _support import SHORT_TAPS_JS
from scripts.atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic
from studio.constants import JOB_FIELDS, SHOT_FIELDS
from studio.desk.sessions import issue_session
from studio.project_store import ProjectStore
from studio.server import StudioApplication
from test_direct_music_choice import _make_track
from test_r276_direct_video import design, html as shot_html

PAGE_JS = ROOT / "studio/static/pages/direct.js"

DESIGN_IDS = (
    "direct-head",
    "direct-steps",
    "direct-sub",
    "direct-player",
    "direct-shots",
    "direct-notes",
)
FORBIDDEN_BARE_CLASSES = (
    "steps", "player", "wave", "two", "dock", "port", "mini", "lines", "hd", "tag", "stage",
)

# Exact SVGs copied from studio.html direct-shots & direct-player so side-by-side comparison shows real layout drift only.
SHOT_SPECS = (
    (
        "01", "先把话说反", 5.2, "#17474C", None,
        '<svg viewBox="0 0 80 142" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"><g transform="translate(0 30)"><path d="M14 58h52M14 72h34" stroke-width="7"/></g></svg>',
    ),
    (
        "02", "前一半慢", 6.1, "#184E54", None,
        '<svg viewBox="0 0 80 142" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"><g transform="translate(0 30)"><path d="M12 96h56" opacity=".35"/><path d="M12 96h26" stroke="#6FD0D8" stroke-width="5"/><circle cx="24" cy="80" r="6" fill="#6FD0D8" stroke="none"/></g></svg>',
    ),
    (
        "03", "后一半快", 6.0, "#1D565C", None,
        '<svg viewBox="0 0 80 142" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"><g transform="translate(0 30)"><path d="M12 96h56" opacity=".35"/><path d="M42 96h26" stroke="#E8CB8C" stroke-width="5"/><circle cx="50" cy="80" r="6" fill="#E8CB8C" stroke="none"/><path d="M34 78h8M30 84h8" stroke="#E8CB8C"/></g></svg>',
    ),
    (
        "04", "不是 4 米", 4.8, "#1A4A4F", None,
        '<svg viewBox="0 0 80 142" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"><g transform="translate(0 30)"><text x="40" y="96" text-anchor="middle" font-size="44" font-weight="600" fill="#fff" stroke="none">4</text><path d="M16 98 64 62" stroke="#E98E7C" stroke-width="5"/></g></svg>',
    ),
    (
        "05", "路程除以时间", 7.4, "#123C40", None,
        '<svg viewBox="0 0 80 142" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"><g transform="translate(0 30)"><rect x="14" y="58" width="52" height="14" rx="3" fill="#6FD0D8" stroke="none"/><path d="M14 82h52"/><rect x="14" y="92" width="52" height="14" rx="3" fill="#E8CB8C" stroke="none"/></g></svg>',
    ),
    (
        "06", "1200÷400=3", 6.6, "#10383C", "「1200 ÷ 400 = 3」只停 1.6 秒，要读 11 个字",
        '<svg viewBox="0 0 80 142" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"><g transform="translate(0 30)"><text x="40" y="100" text-anchor="middle" font-size="56" font-weight="600" fill="#6FD0D8" stroke="none">3</text></g></svg>',
    ),
    (
        "07", "慢的说了算", 5.9, "#154348", None,
        '<svg viewBox="0 0 80 142" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"><g transform="translate(0 30)"><rect x="12" y="76" width="42" height="18" rx="3" fill="#6FD0D8" stroke="none"/><rect x="56" y="76" width="12" height="18" rx="3" fill="#E8CB8C" stroke="none"/></g></svg>',
    ),
)


def _resolve_playwright():
    try:
        from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

        node, module = _resolve_node_and_playwright()
        executable = _resolve_browser_executable() or ""
        return node, module, executable
    except Exception:
        module = os.environ.get("PLAYWRIGHT_MODULE")
        if not module:
            pytest.skip("Playwright browser unavailable in this environment")
        return "node", module, os.environ.get("VIDEO_RENDER_BROWSER") or ""


def _wav_bytes(seconds: float = 42.0, rate: int = 8000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x00" * int(seconds * rate))
    return buf.getvalue()


def _make_poster_jpg(dest: Path, color: str = "#10383C", size: str = "270x480") -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not available")
    hex_color = color.lstrip("#")
    proc = subprocess.run(
        [
            ffmpeg, "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c=0x{hex_color}:s={size}:d=0.1",
            "-frames:v", "1", "-q:v", "4", str(dest),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr


def _make_mp4(
    dest: Path,
    duration: float = 42.0,
    size: str = "270x480",
    with_audio: bool = True,
    still_image: Path | None = None,
    color: str = "0x10383C",
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not available")
    if still_image and still_image.is_file():
        cmd = [ffmpeg, "-v", "error", "-y", "-loop", "1", "-framerate", "10", "-t", str(duration), "-i", str(still_image)]
    else:
        cmd = [ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s={size}:r=10:d={duration}"]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=16000:duration={duration}"]
    cmd += [
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2:out_color_matrix=bt709:out_range=tv,format=yuv420p",
        "-pix_fmt", "yuv420p", "-color_range", "tv", "-colorspace", "bt709",
        "-color_primaries", "bt709", "-color_trc", "bt709",
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "10",
        "-movflags", "+faststart",
    ]
    if with_audio:
        cmd += ["-c:a", "aac", "-shortest"]
    cmd += [str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


class _RealMediaFake:
    """Synthetic media backend using real ffmpeg JPEG/MP4 outputs so playback & seeking are genuine."""

    def __init__(self):
        self.composed_count = 0
        self.rendered = []
        self.player_poster: Path | None = None
        self.player_poster_d: Path | None = None
        self.player_poster_m: Path | None = None
        self.output_d_path: Path | None = None
        self.output_m_path: Path | None = None
        self.fail_next_compose = False
        self.compose_error_code = "compose_failed"

    def render(self, root: Path, shot: dict):
        self.rendered.append(shot["shotId"])
        idx = int(shot["shotId"]) - 1 if shot["shotId"].isdigit() else 0
        spec = SHOT_SPECS[idx] if 0 <= idx < len(SHOT_SPECS) else SHOT_SPECS[0]
        color = "#1F6F78" if shot.get("lastInstruction") else spec[3]
        target = root / "posters" / f"{shot['shotId']}.jpg"
        _make_poster_jpg(target, color=color, size="270x480")

    def transcribe(self, path: Path):
        acc = 0.0
        segs = []
        for spec in SHOT_SPECS:
            segs.append({"start": round(acc, 2), "end": round(acc + spec[2], 2), "text": spec[1]})
            acc += spec[2]
        return {"segments": segs}

    def compose(self, root: Path, job: dict):
        self.composed_count += 1
        if self.fail_next_compose:
            self.fail_next_compose = False
            from direct_video.media import RenderError
            raise RenderError(self.compose_error_code, "Composition failed")
        kind = job.get("narration", {}).get("status") == "ready"
        duration = float(sum(s.get("measuredSeconds") or s.get("estimatedSeconds") or 6.0 for s in job["shots"]))
        size = "480x270" if job.get("kind") == "promo" else "312x554"
        still = self.player_poster if (job.get("kind") != "promo" and self.player_poster and self.player_poster.is_file()) else None
        _make_mp4(root / "output.mp4", duration=duration, size=size, with_audio=(kind or job.get("kind") == "promo"), still_image=still)
        if job.get("kind") != "promo":
            if self.player_poster_d and self.player_poster_d.is_file() and self.output_d_path:
                _make_mp4(self.output_d_path, duration=duration, size="380x676", with_audio=kind, still_image=self.player_poster_d)
            if self.player_poster_m and self.player_poster_m.is_file() and self.output_m_path:
                _make_mp4(self.output_m_path, duration=duration, size="270x480", with_audio=kind, still_image=self.player_poster_m)
        checks = {
            "playable": "pass",
            "frameCount": "pass",
            "blackFrames": "pass",
            "avOffsetSeconds": 0.01 if kind else None,
        }
        if job.get("kind") == "promo":
            checks["barsAligned"] = {"aligned": len(job["shots"]), "total": len(job["shots"])}
            checks["peakDb"] = -1.2
        return {"frames": int(round(duration * 30)), "durationSeconds": duration, "checks": checks}


class _FakeModel:
    def __init__(self):
        self.calls = []

    def __call__(self, **kwargs):
        ctx = json.loads(kwargs["user_prompt"])
        self.calls.append(ctx)
        if "shots" in ctx:
            d = design(ctx["shots"])
            d["palette"] = {"background": "#10383C", "primary": "#6FD0D8", "accent": "#E8CB8C", "neutral": "#E4EBEB"}
            d["motionSummary"] = "深青底，一镜一个主动作，不用光晕和渐变"
            return json.dumps(d, ensure_ascii=False)
        size = (1920, 1080) if "width:1920px;height:1080px" in kwargs.get("system_prompt", "") else (1080, 1920)
        label = ctx.get("instruction") or "示意图"
        return json.dumps({"code": shot_html(ctx.get("D", 6), label, size)}, ensure_ascii=False)


@contextmanager
def _studio_server(state_dir: Path):
    app = StudioApplication(ProjectStore(state_dir))
    app.direct_video.generator.model_call = _FakeModel()
    app.direct_video.generator.media = _RealMediaFake()
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_port
    origin = f"http://127.0.0.1:{port}"
    app.video_workflow.origin = origin
    app.server = server
    server.desk_sessions = issue_session(state_dir, f"{origin}/")
    worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    worker.start()
    try:
        raw_cookie = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
        cookie_name, cookie_value = raw_cookie.split("=", 1)
        yield app, origin, cookie_name, cookie_value
    finally:
        deadline = time.monotonic() + 10
        while app.direct_video.generator.active and time.monotonic() < deadline:
            time.sleep(0.02)
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def _seed_seven_shot_job(app: StudioApplication, project_id: str, *, composed: bool = False) -> dict:
    gen = app.direct_video.generator
    shots = [
        {"shotId": sid, "dialogue": f"第{int(sid)}镜：{text}", "visual": text}
        for sid, text, _dur, _color, _warn, _svg in SHOT_SPECS
    ]
    job = gen.create(project_id, {"storyboard": {"shots": shots}, "style": "深青底图解"}, background=False)
    gen.generate(project_id, job["jobId"])
    root = gen.path(project_id, job["jobId"])
    loaded = gen.read(project_id, job["jobId"])
    # Make elapsed time exactly 9 minutes (matching draft: 7 镜都好了，用了 9 分钟).
    end_dt = datetime.now(timezone.utc)
    start_dt = end_dt - timedelta(minutes=9)
    loaded["createdAt"] = start_dt.isoformat().replace("+00:00", "Z")
    loaded["design"]["palette"] = {"background": "#10383C", "primary": "#6FD0D8", "accent": "#E8CB8C", "neutral": "#E4EBEB"}
    loaded["design"]["motionSummary"] = "深青底，一镜一个主动作，不用光晕和渐变"
    loaded["design"]["bannedShort"] = ["光晕", "渐变"]
    for idx, (shot, (sid, text, dur, color, warn, _svg)) in enumerate(zip(loaded["shots"], SHOT_SPECS)):
        shot["mainAction"] = text
        shot["measuredSeconds"] = dur
        shot["timingSource"] = "narration"
        shot["status"] = "rendered"
        shot["posterRevision"] = max(1, shot.get("posterRevision") or 0)
        shot["writtenAt"] = (start_dt + timedelta(minutes=idx + 1, seconds=120 if idx == 6 else 0)).isoformat().replace("+00:00", "Z")
        shot["renderedAt"] = end_dt.isoformat().replace("+00:00", "Z")
        shot["checks"] = {
            "errors": [],
            "warnings": [{"code": "text_too_fast", "message": warn}] if warn else [],
        }
        vdir = gen.version_dir(root, sid, shot["currentVersion"]) if shot.get("currentVersion") else (root / "posters")
        vdir.mkdir(parents=True, exist_ok=True)
        _make_poster_jpg(vdir / ("poster.jpg" if shot.get("currentVersion") else f"{sid}.jpg"), color=color)
    # Last shot finished exactly 9 minutes after createdAt.
    loaded["shots"][-1]["writtenAt"] = end_dt.isoformat().replace("+00:00", "Z")
    loaded["narration"] = {"status": "ready", "durationSeconds": 42.0}
    loaded["status"] = "ready"
    loaded["output"] = {
        "status": "none",
        "composedAt": None,
        "kind": "narrated",
        "durationSeconds": None,
        "frames": None,
        "revision": 0,
        "checks": {"playable": "unknown", "avOffsetSeconds": None, "blackFrames": None},
    }
    gen.save(root, loaded)
    if composed:
        _make_mp4(root / "output.mp4", duration=42.0, with_audio=True)
        loaded = gen.read(project_id, job["jobId"])
        loaded["status"] = "done"
        loaded["output"] = {
            "status": "ready",
            "composedAt": loaded["updatedAt"],
            "kind": "narrated",
            "durationSeconds": 42.0,
            "frames": 1260,
            "revision": 1,
            "checks": {"playable": "pass", "avOffsetSeconds": 0.01, "blackFrames": "pass"},
        }
        gen.save(root, loaded)
    return gen.read(project_id, job["jobId"])


def _seed_revision_rules(state_dir: Path, project_id: str, job_id: str) -> None:
    """Seed 3 revisions + 1 adopted rule for this job, and 5 revisions on another project to verify filtering."""
    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    rules_path = state_dir / "direct-rules" / "state.json"
    rules_data = {
        "revision": 1,
        "rules": ["字号放大且居中"],
        "issues": [
            {"category": "主次不清", "text": "主角太小", "projectId": project_id, "projectTitle": "平均速度", "jobId": job_id, "shotId": "02", "submittedAt": now_iso},
            {"category": "主次不清", "text": "标题压住主图", "projectId": project_id, "projectTitle": "平均速度", "jobId": job_id, "shotId": "05", "submittedAt": now_iso},
            {"category": "主次不清", "text": "数字不够大", "projectId": project_id, "projectTitle": "平均速度", "jobId": job_id, "shotId": "06", "submittedAt": now_iso},
            # 5 revisions belonging to a DIFFERENT project/category must NOT pollute this piece's count.
            *[{"category": "颜色太乱", "text": f"别的作品问题{i}", "projectId": "other-project", "projectTitle": "别的片子", "jobId": "dv_other", "shotId": f"0{i}", "submittedAt": now_iso} for i in range(1, 6)],
        ],
        "proposals": [
            {"proposalId": "proposal_111111111111111111111111", "category": "主次不清", "throughCount": 3, "status": "adopted", "text": "字号放大且居中", "failureCode": None},
            {"proposalId": "proposal_222222222222222222222222", "category": "颜色太乱", "throughCount": 5, "status": "adopted", "text": "只留一个强调色", "failureCode": None},
        ],
    }
    write_json_atomic(rules_path, rules_data)


def test_static_contract_and_prefix_hygiene():
    assert PAGE_JS.is_file(), "missing studio/static/pages/direct.js"
    text = PAGE_JS.read_text(encoding="utf-8")
    assert re.search(r"export\s+async\s+function\s+mount\s*\(", text)
    assert not re.search(r"\bstyle\s*=", text), "inline style attribute forbidden"
    for bad in ("/Users/", "/home/", "undefined</", "NaN</", "校运会"):
        assert bad not in text, f"forbidden literal in direct.js: {bad}"
    assert "FAILURE_COPY =" not in text and "FAILURE_COPY=" not in text, "must reuse FAILURE_COPY from direct-view.js"
    for did in DESIGN_IDS:
        assert f'data-design-id="{did}"' in text, f"missing data-design-id={did}"
    assert 'data-slot="bar"' in text
    assert "ctx.direct =" in text
    assert ".dr-page :where(h1,h2,h3,h4,p,ul,ol)" in text, "reset selector must use :where() so .dr-steps padding/margin win"
    assert "用了不到 1 分钟" in text
    assert "合成后会查 4 项" in text
    assert "要重新合成" in text
    assert "配音读不出来，换一份再传" in text
    assert "原来的画面和成片都在" in text
    for mod in (
        "/direct-view.js",
        "/direct-shot-detail.js",
        "/direct-revision-log.js",
        "/pages/music.js",
        "/ui/desk.js",
        "/ui/approval.js",
    ):
        assert mod in text, f"missing reuse import {mod}"
    css_match = re.search(r"const STYLES = `([\s\S]*?)`;", text)
    assert css_match, "missing STYLES block"
    css = css_match.group(1)
    for cls in FORBIDDEN_BARE_CLASSES:
        assert not re.search(rf"(?<![A-Za-z0-9_-])\.{cls}(?![A-Za-z0-9_-])", css), f"bare forbidden class .{cls}"


def test_real_server_job_field_contract(tmp_path):
    with _studio_server(tmp_path / "state") as (app, origin, cookie_name, cookie_value):
        project = app.store.create_project(title="平均速度")
        job = _seed_seven_shot_job(app, project["id"], composed=True)
        host = origin.split("://", 1)[1]
        conn = http.client.HTTPConnection(host, timeout=10)
        conn.request(
            "GET",
            f"/api/projects/{project['id']}/direct/jobs/{job['jobId']}",
            headers={"Cookie": f"{cookie_name}={cookie_value}"},
        )
        resp = conn.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        conn.close()
        assert resp.status == 200
        assert body["ok"] is True
        actual_job = body["job"]
        assert set(actual_job.keys()) == set(JOB_FIELDS) | {"kind", "handoff", "handoffNewer"}
        assert len(actual_job["shots"]) == 7
        for s in actual_job["shots"]:
            assert set(s.keys()) == set(SHOT_FIELDS)
        assert set(actual_job["output"].keys()) == {
            "status", "kind", "composedAt", "durationSeconds", "frames", "revision", "checks"
        }
        assert set(actual_job["output"]["checks"].keys()) == {"playable", "avOffsetSeconds", "blackFrames"}


def test_real_walkthrough_and_captures(tmp_path, monkeypatch):
    node, pw_module, pw_exec = _resolve_playwright()
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    track_a = _make_track(media_root, title="城市晨光", freq=440.0, bpm=120, bars=12)
    track_b = _make_track(media_root, title="夏夜公路", freq=660.0, bpm=120, bars=12)

    evidence_dir = Path.home() / ".photo-content-os/evidence/pdesk-s05b"
    if evidence_dir.exists():
        shutil.rmtree(evidence_dir)
    evidence_dir.mkdir(parents=True, exist_ok=True)

    with _studio_server(tmp_path / "state") as (app, origin, cookie_name, cookie_value):
        proj_talk = app.store.create_project(title="平均速度")
        job_talk = _seed_seven_shot_job(app, proj_talk["id"], composed=False)
        _seed_revision_rules(tmp_path / "state", proj_talk["id"], job_talk["jobId"])

        # Seed a clean 7-shot project that genuinely fails compose once via the real backend.
        proj_fail = app.store.create_project(title="合成失败复现")
        job_fail = _seed_seven_shot_job(app, proj_fail["id"], composed=False)
        app.direct_video.generator.media.fail_next_compose = True
        app.direct_video.generator.request_compose(proj_fail["id"], job_fail["jobId"])
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            cur_fail = app.direct_video.generator.read(proj_fail["id"], job_fail["jobId"])
            if cur_fail["output"]["status"] == "failed" and (proj_fail["id"], job_fail["jobId"]) not in app.direct_video.generator.active:
                break
            time.sleep(0.05)
        cur_fail = app.direct_video.generator.read(proj_fail["id"], job_fail["jobId"])
        assert cur_fail["output"]["status"] == "failed", f"expected real compose failure, got {cur_fail['output']}"
        assert cur_fail["status"] == "failed"
        assert cur_fail["failureCode"] == "compose_failed"
        assert all(s["status"] == "rendered" for s in cur_fail["shots"])

        dur40_path = tmp_path / "dur40.mp4"
        landscape_path = tmp_path / "landscape-coral.mp4"
        portrait_path = tmp_path / "portrait-cyan.mp4"
        _make_mp4(dur40_path, duration=40.0, size="312x554", with_audio=True)
        _make_mp4(landscape_path, duration=2.0, size="480x270", with_audio=True, color="0xE98E7C")
        _make_mp4(portrait_path, duration=2.0, size="270x480", with_audio=True, color="0x6FD0D8")

        proj_empty = app.store.create_project(title="空项目直出")

        proj_promo = app.store.create_project(title="夏日宣传片")
        from direct_video import recipe_library
        rid = recipe_library.load_index()[0]["id"]
        promo_job = app.direct_video.generator.create(
            proj_promo["id"],
            {
                "kind": "promo",
                "style": "简洁产品",
                "promo": {
                    "brief": "夏日宣传片",
                    "trackId": track_a["id"],
                    "startBar": 1,
                    "fadeOutSeconds": 1,
                    "shots": [
                        {"visual": "开场产品亮相", "text": "亮相", "bars": 2, "recipeId": rid},
                        {"visual": "核心卖点演示", "text": "卖点", "bars": 2, "recipeId": rid},
                    ],
                },
            },
            background=False,
        )
        app.direct_video.generator.generate(proj_promo["id"], promo_job["jobId"])
        promo_root = app.direct_video.generator.path(proj_promo["id"], promo_job["jobId"])
        pj = app.direct_video.generator.read(proj_promo["id"], promo_job["jobId"])
        for s in pj["shots"]:
            s["status"] = "rendered"
            s["posterRevision"] = 1
        pj["status"] = "done"
        pj["output"] = {
            "status": "ready",
            "composedAt": pj["updatedAt"],
            "kind": "music",
            "durationSeconds": 8.0,
            "frames": 240,
            "revision": 1,
            "checks": {
                "playable": "pass",
                "avOffsetSeconds": None,
                "blackFrames": "pass",
                "barsAligned": {"aligned": 2, "total": 2},
                "peakDb": -1.2,
            },
        }
        _make_mp4(promo_root / "output.mp4", duration=8.0, size="480x270", with_audio=True)
        app.direct_video.generator.save(promo_root, pj)
        promo_job_path = promo_root / "job.json"
        promo_job_sha_before = hashlib.sha256(promo_job_path.read_bytes()).hexdigest()

        # Prepare exact poster paths so Playwright renders studio.html SVGs straight into them before browsing.
        talk_root = app.direct_video.generator.path(proj_talk["id"], job_talk["jobId"])
        poster_targets = {}
        for shot, (sid, _text, _dur, _color, _warn, svg) in zip(job_talk["shots"], SHOT_SPECS):
            vdir = app.direct_video.generator.version_dir(talk_root, sid, shot["currentVersion"]) if shot.get("currentVersion") else (talk_root / "posters")
            vdir.mkdir(parents=True, exist_ok=True)
            poster_targets[sid] = {"path": str(vdir / ("poster.jpg" if shot.get("currentVersion") else f"{sid}.jpg")), "svg": svg}
        player_poster_path = tmp_path / "player-shot6.jpg"
        player_poster_d_path = tmp_path / "player-shot6-d.jpg"
        player_poster_m_path = tmp_path / "player-shot6-m.jpg"
        output_d_path = tmp_path / "output-d.mp4"
        output_m_path = tmp_path / "output-m.mp4"
        app.direct_video.generator.media.player_poster = player_poster_path
        app.direct_video.generator.media.player_poster_d = player_poster_d_path
        app.direct_video.generator.media.player_poster_m = player_poster_m_path
        app.direct_video.generator.media.output_d_path = output_d_path
        app.direct_video.generator.media.output_m_path = output_m_path

        wav_path = tmp_path / "narration.wav"
        write_text_atomic(tmp_path / "bad.wav", "not-a-wav")
        write_bytes_atomic(wav_path, _wav_bytes(42.0))

        targets_json = tmp_path / "poster_targets.json"
        write_json_atomic(targets_json, poster_targets)

        script_path = tmp_path / "walkthrough.mjs"
        write_text_atomic(script_path, r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PW_MODULE);

const ORIGIN = process.env.ORIGIN;
const COOKIE_NAME = process.env.COOKIE_NAME;
const COOKIE_VALUE = process.env.COOKIE_VALUE;
const TALK_PID = process.env.TALK_PID;
const TALK_JID = process.env.TALK_JID;
const FAIL_PID = process.env.FAIL_PID;
const EMPTY_PID = process.env.EMPTY_PID;
const PROMO_PID = process.env.PROMO_PID;
const PROMO_JID = process.env.PROMO_JID;
const TRACK_B_ID = process.env.TRACK_B_ID;
const BAD_WAV_PATH = process.env.BAD_WAV_PATH;
const DUR40_PATH = process.env.DUR40_PATH;
const LANDSCAPE_PATH = process.env.LANDSCAPE_PATH;
const PORTRAIT_PATH = process.env.PORTRAIT_PATH;
const TARGETS_JSON = process.env.TARGETS_JSON;
const PLAYER_POSTER_PATH = process.env.PLAYER_POSTER_PATH;
const PLAYER_POSTER_D_PATH = process.env.PLAYER_POSTER_D_PATH;
const PLAYER_POSTER_M_PATH = process.env.PLAYER_POSTER_M_PATH;
const OUTPUT_D_MP4 = process.env.OUTPUT_D_MP4;
const OUTPUT_M_MP4 = process.env.OUTPUT_M_MP4;
const EVIDENCE_DIR = process.env.EVIDENCE_DIR;
const TY_FONT_FAMILY = process.env.TY_FONT_FAMILY;
assert.ok(TY_FONT_FAMILY && TY_FONT_FAMILY.trim(), 'TY_FONT_FAMILY must be read from design/generated/typography-tokens.css');

async function routeVideo(targetPage, mp4Path) {
  const buf = fs.readFileSync(mp4Path);
  await targetPage.route('**/output.mp4*', async route => {
    const range = route.request().headers()['range'];
    if (range) {
      const m = /^bytes=(\d+)-(\d*)$/.exec(range);
      const start = m ? Number(m[1]) : 0;
      const end = m && m[2] ? Math.min(Number(m[2]), buf.length - 1) : buf.length - 1;
      await route.fulfill({
        status: 206,
        headers: {
          'Content-Type': 'video/mp4',
          'Accept-Ranges': 'bytes',
          'Content-Range': `bytes ${start}-${end}/${buf.length}`,
          'Content-Length': String(end - start + 1),
        },
        body: buf.subarray(start, end + 1),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      headers: {
        'Content-Type': 'video/mp4',
        'Accept-Ranges': 'bytes',
        'Content-Length': String(buf.length),
      },
      body: buf,
    });
  });
}

const BLOCK_IDS = ['direct-head', 'direct-steps', 'direct-sub', 'direct-player', 'direct-shots', 'direct-notes'];

async function waitFor(fn, label, timeoutMs = 15000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    if (await fn()) return;
    await new Promise(r => setTimeout(r, 100));
  }
  throw new Error(`Timed out waiting for: ${label}`);
}

async function captureFullPage(page, fname, width, height) {
  await page.setViewportSize({width, height});
  await page.waitForTimeout(250);
  const totalHeight = await page.evaluate(() => Math.max(document.documentElement.scrollHeight, window.innerHeight));
  await page.setViewportSize({width, height: totalHeight});
  await page.waitForTimeout(200);
  await page.screenshot({path: path.join(EVIDENCE_DIR, fname), fullPage: true});
  await page.setViewportSize({width, height});
}

async function measureBlocks(page) {
  return page.evaluate(ids => {
    const out = {};
    for (const id of ids) {
      const el = document.querySelector(`[data-design-id="${id}"]`);
      if (!el) continue;
      const r = el.getBoundingClientRect();
      out[id] = {left: Math.round(r.left * 10) / 10, top: Math.round(r.top * 10) / 10, width: Math.round(r.width * 10) / 10, height: Math.round(r.height * 10) / 10};
    }
    return out;
  }, BLOCK_IDS);
}

async function applyDraftSidebar(page) {
  await page.route('**/api/settings', async route => {
    const res = await route.fetch();
    const json = await res.json();
    if (json?.settings?.upstream) {
      json.settings.upstream.upstream_features_available = true;
      json.settings.upstream.accountLabel = '山野的装备柜';
    }
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });
}

async function setDraftBadge(page) {
  await page.evaluate(() => {
    const badge = document.querySelector('#home-count');
    if (badge) { badge.textContent = '3'; badge.hidden = false; }
    const acct = document.querySelector('.acct');
    if (acct) {
      acct.classList.remove('off');
      const st = acct.querySelector('[data-deskstate]');
      const ln = acct.querySelector('[data-deskline]');
      const nm = acct.querySelector('[data-account]');
      const av = acct.querySelector('.av');
      if (st) st.textContent = '策划台已连上';
      if (ln) ln.textContent = '在等新稿';
      if (nm) nm.textContent = '山野的装备柜';
      if (av) av.textContent = '野';
    }
  });
}

const browser = await chromium.launch({
  executablePath: process.env.PW_EXEC || undefined,
});

try {
  // 0) Render exact studio.html SVG graphics into real JPEG posters & player frame
  const artCtx = await browser.newContext({viewport: {width: 320, height: 568}, deviceScaleFactor: 2});
  const artPage = await artCtx.newPage();
  const targets = JSON.parse(fs.readFileSync(TARGETS_JSON, 'utf8'));
  for (const [, info] of Object.entries(targets)) {
    await artPage.setViewportSize({width: 240, height: 320});
    await artPage.setContent(`<!doctype html><html><head><style>body{margin:0;width:240px;height:320px;overflow:hidden;position:relative;background:linear-gradient(170deg,#17474C,#0D1314 75%);font-family:${TY_FONT_FAMILY};font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased}svg{position:absolute;left:0;top:-12%;width:100%;height:112%}</style></head><body>${info.svg}</body></html>`);
    await artPage.screenshot({path: info.path, type: 'jpeg', quality: 92});
  }
  // Exact shot-6 player frames from studio.html direct-player for each window width (u=312, d=380, m=270)
  for (const [pw, ph, dest] of [
    [312, 555, PLAYER_POSTER_PATH],
    [380, 676, PLAYER_POSTER_D_PATH],
    [270, 480, PLAYER_POSTER_M_PATH],
  ]) {
    await artPage.setViewportSize({width: pw, height: ph});
    await artPage.setContent(`<!doctype html><html><head><style>body{margin:0;width:${pw}px;height:${ph}px;overflow:hidden;position:relative;background:linear-gradient(170deg,#10383C,#0D1314 70%);color:#fff;font-family:${TY_FONT_FAMILY};font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased}.film-in{position:absolute;inset:auto 18px 44%;display:grid;gap:10px;font:400 15px/1.5 ${TY_FONT_FAMILY}}.film-in span{opacity:.8}.film-in b{font-weight:600;font-size:30px;line-height:1.4;color:#6FD0D8}</style></head><body><div class="film-in"><span>总路程 1200 米，总时间 400 秒</span><b>1200 ÷ 400 = 3</b><span>平均每秒走 3 米</span></div></body></html>`);
    await artPage.screenshot({path: dest, type: 'jpeg', quality: 92});
  }
  await artCtx.close();

  const context = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
  const url = new URL(ORIGIN);
  await context.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: url.hostname, path: '/'}]);
  const page = await context.newPage();

  const posterRequests = [];
  page.on('response', res => {
    if (res.url().includes('/poster.jpg')) posterRequests.push({url: res.url(), status: res.status()});
  });

  // 1) Open 7-shot uncomposed talk project (真实服务，无 page.route)
  await page.goto(`${ORIGIN}/#view=direct&projectId=${TALK_PID}`);
  await waitFor(() => page.locator('[data-design-id="direct-shots"] button[data-dr-shot]').count().then(c => c === 7), '7 shot cards');
  assert.equal(await page.locator('[data-slot="bar"]').count(), 1);

  // Item 2: Verify .dr-steps padding & margin NOT clobbered by reset
  const stepsStyle = await page.evaluate(() => {
    const cs = getComputedStyle(document.querySelector('[data-design-id="direct-steps"]'));
    return {padTop: cs.paddingTop, marginBottom: cs.marginBottom};
  });
  assert.equal(stepsStyle.padTop, '6px', `expected .dr-steps paddingTop 6px, got ${stepsStyle.padTop}`);
  assert.equal(stepsStyle.marginBottom, '22px', `expected .dr-steps marginBottom 22px, got ${stepsStyle.marginBottom}`);

  // Item 6: Step 2 label says 用了 9 分钟
  assert.match(await page.locator('[data-dr-step="2"]').textContent(), /7 镜都好了，用了 9 分钟/);
  // Item 7: Design summary does NOT duplicate 不用光晕和渐变
  const designTxt = await page.locator('[data-design-id="direct-notes"] li').nth(2).textContent();
  assert.equal((designTxt.match(/不用光晕和渐变/g) || []).length, 1, `duplicated design copy: ${designTxt}`);
  // Item 8: direct-sub buttons are ALL secondary (no .pri or .btn--pri)
  assert.equal(await page.locator('[data-design-id="direct-sub"] .pri, [data-design-id="direct-sub"] .btn--pri').count(), 0);
  // Item 10: uncomposed row 2 says 合成后会查 4 项
  assert.match(await page.locator('[data-design-id="direct-notes"]').textContent(), /合成后会查 4 项/);
  // Item 14: revision log counts ONLY this piece (3), ignoring other project's 5!
  await waitFor(async () => /这条改过 3 次，其中 1 条变成了固定规则/.test((await page.locator('[data-design-id="direct-notes"]').textContent()) || ''), 'per-piece revision summary 3/1');

  await captureFullPage(page, 'direct-uncomposed-u.png', 1594, 884);
  await captureFullPage(page, 'direct-uncomposed-m.png', 390, 844);
  await page.setViewportSize({width: 1594, height: 884});

  // 2) Click 合成成片 -> real ffmpeg video genuinely plays
  await page.locator('[data-dr-compose]').click();
  await waitFor(() => page.locator('[data-design-id="direct-player"] video').isVisible(), 'composed video');
  await page.waitForFunction(() => {
    const v = document.querySelector('[data-design-id="direct-player"] video');
    return v && v.readyState >= 1;
  }, undefined, {timeout: 15000});

  // Item 10: composed row 2 now says 合成后查过 4 项
  assert.match(await page.locator('[data-design-id="direct-notes"]').textContent(), /合成后查过 4 项/);

  // Item 4: scrub bar is hidden when idle
  const scrubIdleOpacity = await page.evaluate(() => getComputedStyle(document.querySelector('.dr-scrub-wrap')).opacity);
  assert.equal(scrubIdleOpacity, '0', `scrub bar must be hidden when idle, got opacity=${scrubIdleOpacity}`);

  // Item 3: portrait play button sits in lower half (inset: 62% 0 0 0)
  const playPos = await page.evaluate(() => {
    const p = document.querySelector('.dr-port').getBoundingClientRect();
    const b = document.querySelector('.dr-big').getBoundingClientRect();
    return {centerRelY: ((b.top + b.height / 2) - p.top) / p.height};
  });
  assert.ok(playPos.centerRelY > 0.7, `portrait play button should sit low like draft, got ${playPos.centerRelY}`);

  const canPlay = await page.evaluate(async () => {
    const v = document.querySelector('[data-design-id="direct-player"] video');
    v.muted = true;
    await v.play();
    await new Promise(r => setTimeout(r, 250));
    const playing = !v.paused && v.currentTime > 0;
    v.pause();
    return playing;
  });
  assert.equal(canPlay, true, 'composed video must genuinely play');

  // 3) Select shot 6 genuinely & scrub to 0:31 -> badge 第 6 镜，0:31，共 0:42
  await page.locator('button[data-dr-shot="06"]').click();
  await waitFor(() => page.locator('dialog.dr-detail-sheet').isVisible(), 'shot 6 detail for selection');
  await page.locator('dialog.dr-detail-sheet .icon-button').click();
  await waitFor(() => page.locator('dialog.dr-detail-sheet').count().then(c => c === 0), 'shot 6 detail closed');
  await page.evaluate(() => {
    const s = document.querySelector('[data-dr-scrub]');
    s.value = '31';
    s.dispatchEvent(new Event('input', {bubbles: true}));
  });
  await waitFor(async () => (await page.locator('[data-dr-tc]').textContent())?.trim() === '第 6 镜，0:31，共 0:42', 'badge 第 6 镜，0:31，共 0:42');

  // Verify video color matches draft gradient (no crushed black from wrong color range)
  const videoColor = await page.evaluate(() => {
    const v = document.querySelector('[data-design-id="direct-player"] video');
    const c = document.createElement('canvas');
    c.width = v.videoWidth || 270;
    c.height = v.videoHeight || 480;
    const g = c.getContext('2d');
    g.drawImage(v, 0, 0, c.width, c.height);
    const top = [...g.getImageData(Math.floor(c.width / 2), 16, 1, 1).data];
    const bot = [...g.getImageData(Math.floor(c.width / 2), c.height - 16, 1, 1).data];
    return {top, bot};
  });
  console.log('videoColor', JSON.stringify(videoColor));
  assert.ok(Math.abs(videoColor.top[0] - 0x10) <= 12 && Math.abs(videoColor.top[1] - 0x38) <= 12 && Math.abs(videoColor.top[2] - 0x3c) <= 12, `video top color shifted: ${JSON.stringify(videoColor)}`);
  assert.ok(Math.abs(videoColor.bot[0] - 0x0d) <= 12 && Math.abs(videoColor.bot[1] - 0x13) <= 12 && Math.abs(videoColor.bot[2] - 0x14) <= 12, `video bottom color shifted: ${JSON.stringify(videoColor)}`);

  // 4) Draft-parity captures (direct-u-full, direct-d-full, direct-m-full) + geometry measurements
  await applyDraftSidebar(page);
  await setDraftBadge(page);
  const metrics = {};
  await page.setViewportSize({width: 1594, height: 884});
  await page.waitForTimeout(150);
  await waitFor(() => page.locator('[data-design-id="direct-bar"]').isVisible(), 'u bottom bar visible');
  metrics.u = await measureBlocks(page);
  metrics.u_height = await page.evaluate(() => document.documentElement.scrollHeight);
  const uGeom = await page.evaluate(() => {
    const segBtn = document.querySelector('.dr-seg3 button');
    const steps = document.querySelector('.dr-steps');
    const boxHeadH3 = document.querySelector('.dr-box-head h3');
    const boxHeadNote = document.querySelector('.dr-box-head .ty-note');
    return {
      segBtnH: segBtn ? Number(segBtn.getBoundingClientRect().height.toFixed(1)) : null,
      stepsMb: steps ? parseFloat(getComputedStyle(steps).marginBottom) : null,
      boxHeadNoteMt: boxHeadNote ? getComputedStyle(boxHeadNote).marginTop : null,
      boxHeadNoteGap: (boxHeadH3 && boxHeadNote) ? Number((boxHeadNote.getBoundingClientRect().top - boxHeadH3.getBoundingClientRect().bottom).toFixed(2)) : null,
    };
  });
  assert.equal(uGeom.segBtnH, 32, `desktop seg3 button height must be 32px: ${JSON.stringify(uGeom)}`);
  assert.equal(uGeom.stepsMb, 22, `desktop steps margin-bottom must be 22px: ${JSON.stringify(uGeom)}`);
  assert.equal(uGeom.boxHeadNoteMt, '4px', `direct .dr-box-head .ty-note margin-top must be 4px: ${JSON.stringify(uGeom)}`);
  assert.ok(uGeom.boxHeadNoteGap !== null && Math.abs(uGeom.boxHeadNoteGap - 4) <= 0.5, `direct .dr-box-head h3->note gap must be ~4px: ${JSON.stringify(uGeom)}`);
  await captureFullPage(page, 'direct-u-full.png', 1594, 884);

  const dCtx = await browser.newContext({viewport: {width: 1920, height: 1080}, deviceScaleFactor: 1});
  await dCtx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: url.hostname, path: '/'}]);
  const dPage = await dCtx.newPage();
  await applyDraftSidebar(dPage);
  await routeVideo(dPage, OUTPUT_D_MP4);
  await dPage.goto(`${ORIGIN}/#view=direct&projectId=${TALK_PID}`);
  await waitFor(() => dPage.locator('[data-design-id="direct-player"] video').isVisible(), 'd video');
  await dPage.locator('button[data-dr-shot="06"]').click();
  await waitFor(() => dPage.locator('dialog.dr-detail-sheet').isVisible(), 'd shot 6 detail');
  await dPage.locator('dialog.dr-detail-sheet .icon-button').click();
  await waitFor(() => dPage.locator('dialog.dr-detail-sheet').count().then(c => c === 0), 'd shot 6 detail closed');
  await dPage.evaluate(() => {
    const s = document.querySelector('[data-dr-scrub]');
    s.value = '31';
    s.dispatchEvent(new Event('input', {bubbles: true}));
  });
  await waitFor(async () => (await dPage.locator('[data-dr-tc]').textContent())?.trim() === '第 6 镜，0:31，共 0:42', 'd badge 第 6 镜，0:31，共 0:42');
  await setDraftBadge(dPage);
  await dPage.waitForTimeout(150);
  await waitFor(() => dPage.locator('[data-design-id="direct-bar"]').isVisible(), 'd bottom bar visible');
  metrics.d = await measureBlocks(dPage);
  metrics.d_height = await dPage.evaluate(() => document.documentElement.scrollHeight);
  await captureFullPage(dPage, 'direct-d-full.png', 1920, 1080);
  await dCtx.close();

  // Item 5: Mobile 390x844 automatically centers selected shot 6 & stays centered during captureFullPage height resize
  await routeVideo(page, OUTPUT_M_MP4);
  await page.evaluate(async () => {
    const v = document.querySelector('[data-design-id="direct-player"] video');
    if (v) {
      v.load();
      await new Promise(resolve => {
        if (v.readyState >= 2) return resolve();
        v.addEventListener('loadeddata', resolve, {once: true});
      });
      v.currentTime = 31;
      await new Promise(resolve => {
        v.addEventListener('seeked', resolve, {once: true});
        setTimeout(resolve, 400);
      });
      const s = document.querySelector('[data-dr-scrub]');
      if (s) {
        s.value = '31';
        s.dispatchEvent(new Event('input', {bubbles: true}));
      }
    }
  });
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(200);
  const measureMiniCenter = () => page.evaluate(() => {
    const docOverflow = document.documentElement.scrollWidth > window.innerWidth + 1;
    const mini = document.querySelector('.dr-mini');
    const t = document.querySelector('[data-dr-shot="06"]');
    const t5 = document.querySelector('[data-dr-shot="05"]');
    const mr = mini.getBoundingClientRect();
    const tr = t.getBoundingClientRect();
    const t5r = t5 ? t5.getBoundingClientRect() : null;
    const segBtn = document.querySelector('.dr-seg3 button');
    const segR = segBtn ? segBtn.getBoundingClientRect() : null;
    const segA = segBtn ? getComputedStyle(segBtn, '::after') : null;
    const segHitH = segR && segA && segA.content !== 'none' ? segR.height - (parseFloat(segA.top) || 0) - (parseFloat(segA.bottom) || 0) : (segR?.height || 0);
    const centerDelta = Math.abs((tr.left + tr.width / 2) - (mr.left + mr.width / 2));
    return {
      docOverflow, miniScrolls: mini.scrollWidth > mini.clientWidth, scrollLeft: mini.scrollLeft,
      centerDelta, current: t.getAttribute('aria-current'),
      shot5Left: t5r ? Number(t5r.left.toFixed(1)) : null,
      segBtnH: segR ? Number(segR.height.toFixed(1)) : null,
      segHitH: Number(segHitH.toFixed(1)),
    };
  });
  const mCheck = await measureMiniCenter();
  assert.equal(mCheck.docOverflow, false, `mobile page overflow: ${JSON.stringify(mCheck)}`);
  assert.equal(mCheck.miniScrolls, true, 'shot strip .dr-mini must scroll horizontally on 390px');
  assert.equal(mCheck.current, 'true', `shot 6 must be genuinely selected on mobile: ${JSON.stringify(mCheck)}`);
  assert.ok(mCheck.scrollLeft > 0, `expected .dr-mini scrolled, got ${mCheck.scrollLeft}`);
  assert.ok(mCheck.centerDelta < 40, `shot 6 should be centered on mobile, delta=${mCheck.centerDelta}`);
  assert.ok(mCheck.centerDelta <= 2, `shot 6 should be tightly centered on mobile (<=2px), got ${JSON.stringify(mCheck)}`);
  assert.ok(Math.abs(mCheck.shot5Left - 10.5) <= 2, `shot 5 left should align with draft (~10px), got ${JSON.stringify(mCheck)}`);
  assert.equal(mCheck.segBtnH, 32, `mobile seg3 button visual height must be 32px: ${JSON.stringify(mCheck)}`);
  assert.ok(mCheck.segHitH >= 40, `mobile seg3 button touch target must be >=40px: ${JSON.stringify(mCheck)}`);
  await waitFor(() => page.locator('[data-design-id="direct-bar"]').isVisible(), 'm bottom bar visible');
  metrics.m = await measureBlocks(page);
  metrics.m_height = await page.evaluate(() => document.documentElement.scrollHeight);
  await captureFullPage(page, 'direct-m-full.png', 390, 844);
  const mCheckAfter = await measureMiniCenter();
  assert.ok(mCheckAfter.centerDelta < 40, `shot 6 drifted after mobile full-page capture: ${JSON.stringify(mCheckAfter)}`);
  const directShortTaps = await page.evaluate(() => {
    __SHORT_TAPS_JS__
    return shortTaps();
  });
  assert.deepEqual(directShortTaps, [], `direct mobile shortTaps must be empty: ${JSON.stringify(directShortTaps)}`);
  fs.writeFileSync(path.join(EVIDENCE_DIR, 'metrics.json'), JSON.stringify(metrics, null, 2));
  await page.setViewportSize({width: 1594, height: 884});
  await page.unroute('**/output.mp4*');
  await page.unroute('**/api/settings');

  const player = page.locator('[data-design-id="direct-player"] video');
  const extra = page.locator('dialog.dr-detail-sheet [data-extra]');
  const pauseInSix = async () => {
    await page.waitForFunction(() => document.querySelector('[data-design-id="direct-player"] video')?.readyState >= 1);
    await player.evaluate(v => { v.pause(); v.currentTime = 31; });
  };
  await pauseInSix();
  await page.locator('button[data-dr-shot="02"]').click();
  assert.ok(Math.abs(await player.evaluate(v => v.currentTime) - 5.2) < 0.1);
  assert.equal(await extra.getAttribute('placeholder'), '再补一句（可不填），例：底色不动');
  await page.locator('dialog.dr-detail-sheet .icon-button').click();

  await pauseInSix();
  await page.locator('button[data-dr-shot="06"]').click();
  await page.locator('dialog.dr-detail-sheet [data-whole]').first().click();
  await page.route('**/shots/06/revise', route => route.fulfill({json:{ok:true}}), {times:1});
  const preset = page.waitForRequest('**/shots/06/revise');
  await page.locator('dialog.dr-detail-sheet [data-revise]').click();
  const approval = page.locator('dialog.home-askd [data-start]');
  if (await approval.waitFor({state:'visible',timeout:2500}).then(()=>true).catch(()=>false)) await approval.click();
  assert.equal(JSON.stringify((await preset).postDataJSON()).includes('这一镜第'), false);
  await page.locator('dialog.dr-detail-sheet .icon-button').click();

  // Item 16: Select shot 6 in the real UI, close detail, reload -> video seeks to shot 6 (~29.5s) on metadata load
  await page.locator('button[data-dr-shot="06"]').click();
  await waitFor(() => page.locator('dialog.dr-detail-sheet').isVisible(), 'shot 6 detail for reload test');
  await page.locator('dialog.dr-detail-sheet .icon-button').click();
  await waitFor(() => page.locator('dialog.dr-detail-sheet').count().then(c => c === 0), 'shot 6 detail closed');
  await page.reload();
  await waitFor(() => page.locator('[data-design-id="direct-player"] video').isVisible(), 'reloaded video for init seek');
  await page.waitForFunction(() => {
    const v = document.querySelector('[data-design-id="direct-player"] video');
    return v && v.readyState >= 1 && v.currentTime > 25;
  }, undefined, {timeout: 15000});

  // 5) Capture single-shot detail sheet (direct-detail-u / -m) & verify non-duplicate title
  await page.locator('button[data-dr-shot="06"]').click();
  await waitFor(() => page.locator('dialog.dr-detail-sheet').isVisible(), 'shot detail dialog');
  const dialogTitle = (await page.locator('dialog.dr-detail-sheet header h2, dialog.dr-detail-sheet .sheet-title, dialog.dr-detail-sheet h2').first().textContent())?.trim();
  assert.equal(dialogTitle, '改这一镜', `expected modal title 改这一镜, got ${dialogTitle}`);
  await page.waitForTimeout(200);
  await page.screenshot({path: path.join(EVIDENCE_DIR, 'direct-detail-u.png')});
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(150);
  await page.screenshot({path: path.join(EVIDENCE_DIR, 'direct-detail-m.png')});
  await page.setViewportSize({width: 1594, height: 884});
  await page.locator('dialog.dr-detail-sheet .icon-button').click();
  await waitFor(() => page.locator('dialog.dr-detail-sheet').count().then(c => c === 0), 'dialog closed');

  // 6) Partial polling keeps <video> node & currentTime intact
  await page.evaluate(() => {
    const v = document.querySelector('[data-design-id="direct-player"] video');
    v.dataset.marker = 'same-node';
    v.currentTime = 12;
  });
  await page.waitForTimeout(250);
  const markerCheck = await page.evaluate(() => {
    const v = document.querySelector('[data-design-id="direct-player"] video');
    return {marker: v?.dataset.marker, time: v?.currentTime};
  });
  assert.equal(markerCheck.marker, 'same-node');
  assert.ok(markerCheck.time >= 11, `video time reset: ${markerCheck.time}`);

  // 7) 看记录 opens direct-revision-log.js and returns keeping data-slot="bar"
  await page.locator('[data-dr-open-log]').click();
  await waitFor(() => page.locator('.rv-log-page').isVisible(), 'revision log');
  assert.equal(await page.locator('[data-slot="bar"]').count(), 1);
  await page.locator('[data-back]').click();
  await waitFor(() => page.locator('[data-design-id="direct-shots"]').isVisible(), 'back from revision log');

  // 8) 没关系 dismisses reading warning on current version
  assert.equal(await page.locator('[data-dr-shorten]').isVisible(), true);
  await page.locator('[data-dr-dismiss-warn]').click();
  await waitFor(async () => (await page.locator('[data-dr-shorten]').count()) === 0, 'warning dismissed');
  await page.evaluate(() => localStorage.clear());

  // 9) Rewrite shot 6 -> ONLY shot 6 poster re-downloaded & stale step 3 says 要重新合成
  await page.reload();
  await waitFor(() => page.locator('[data-design-id="direct-shots"] button[data-dr-shot="06"]').isVisible(), 'reloaded shot 06');
  await page.waitForFunction(() => {
    const imgs = [...document.querySelectorAll('[data-design-id="direct-shots"] button[data-dr-shot] img')];
    return imgs.length === 7 && imgs.every(img => img.complete && img.naturalWidth > 0);
  }, undefined, {timeout: 15000});
  await page.waitForTimeout(100);
  await pauseInSix();
  posterRequests.length = 0;
  await page.locator('button[data-dr-shot="06"]').click();
  await waitFor(() => page.locator('dialog.dr-detail-sheet').isVisible(), 'shot detail dialog');
  await page.screenshot({path: path.join(EVIDENCE_DIR, 'direct-detail-moment-u.png')});
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(150);
  await page.screenshot({path: path.join(EVIDENCE_DIR, 'direct-detail-moment-m.png')});
  await page.setViewportSize({width: 1594, height: 884});
  assert.equal(await player.evaluate(v => v.currentTime), 31);
  assert.equal(await extra.getAttribute('placeholder'), '第 1.5 秒这里要怎么改（可不填）');
  const revision = page.waitForRequest('**/shots/06/revise');
  await extra.fill('数字放大一点');
  await page.locator('dialog.dr-detail-sheet [data-revise]').click();
  const startBtn = page.locator('dialog.home-askd [data-start]');
  if (await startBtn.waitFor({state: 'visible', timeout: 2500}).then(() => true).catch(() => false)) {
    await startBtn.click();
  }
  assert.equal((await revision).postDataJSON().lines.at(-1).text, '这一镜第 1.5 秒处：数字放大一点');
  await waitFor(async () => /第 6 镜改过了，成片还是旧的/.test((await page.locator('[data-design-id="direct-sub"] h2').textContent()) || ''), 'stale output notice');
  // Item 10: step 3 says 要重新合成
  assert.match(await page.locator('[data-dr-step="3"]').textContent(), /要重新合成/);
  await page.locator('dialog.dr-detail-sheet .icon-button').click();
  await waitFor(() => page.locator('dialog.dr-detail-sheet').count().then(c => c === 0), 'dialog closed');
  const redownloadedShots = new Set(posterRequests.map(r => r.url.match(/\/shots\/(\d+)\/poster\.jpg/)?.[1]).filter(Boolean));
  assert.equal(redownloadedShots.has('06'), true, `expected shot 06 poster refresh, got ${[...redownloadedShots]}`);
  for (const unchanged of ['01', '02', '03', '04', '05', '07']) {
    assert.equal(redownloadedShots.has(unchanged), false, `unchanged shot ${unchanged} must not re-download`);
  }
  await captureFullPage(page, 'direct-stale-u.png', 1594, 884);
  await captureFullPage(page, 'direct-stale-m.png', 390, 844);

  // 10) Failed WAV upload retains filename & retry button, and preserves existing ready narration & compose button (S05c)
  await page.locator('[data-dr-voice-input]').setInputFiles(BAD_WAV_PATH);
  await waitFor(() => page.locator('[data-dr-voice-retry]').isVisible(), 'bad wav retry button');
  assert.match(await page.locator('[data-dr-notice]').textContent(), /bad\.wav/);
  await page.reload();
  await waitFor(() => page.locator('[data-dr-compose]').isVisible(), 'compose button still visible after bad wav on ready job');
  assert.equal(await page.locator('[data-dr-compose]').isDisabled(), false, 'compose button stays enabled when ready narration preserved');
  assert.doesNotMatch(await page.locator('[data-design-id="direct-sub"] h2').textContent() || '', /配音读不出来，换一份再传/, 'ready narration must not flip to invalid');

  // 11) Missing direct-make.js -> click 分镜 calls ctx.fallback() -> legacy opens same job
  await page.route('**/pages/direct-make.js', route => route.fulfill({status: 404, body: ''}));
  await page.locator('[data-dr-step="1"]').click();
  await waitFor(() => page.locator('.dv-direct').isVisible(), 'legacy fallback page');
  assert.match(await page.locator('#review-screen').textContent() || '', /先把话说反|平均速度/);
  await page.unroute('**/pages/direct-make.js');

  // 12) Promo job: 只有音乐 capture + cancel music picker leaves job.json unchanged + trackChange return recovery
  const pCtx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
  await pCtx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: url.hostname, path: '/'}]);
  const pPage = await pCtx.newPage();
  await pPage.goto(`${ORIGIN}/#view=direct&projectId=${PROMO_PID}`);
  await waitFor(() => pPage.locator('[data-dr-change-music]').isVisible(), 'promo music button');
  await captureFullPage(pPage, 'direct-music-u.png', 1594, 884);
  await captureFullPage(pPage, 'direct-music-m.png', 390, 844);
  await pPage.evaluate(() => document.querySelector('[data-dr-shot="02"]').click());
  await waitFor(() => pPage.locator('dialog.dr-detail-sheet').isVisible(), 'promo shot 02 sheet');
  await pPage.locator('dialog.dr-detail-sheet .icon-button').click();
  await pPage.locator('[data-dr-change-music]').click();
  await waitFor(() => pPage.evaluate(() => location.hash.includes('view=music')), 'music library screen');
  await pPage.locator('[data-cancel-pick]').waitFor({state: 'visible', timeout: 8000});
  await pPage.locator('[data-cancel-pick]').click();
  await waitFor(() => pPage.evaluate(() => location.hash.includes('view=direct')), 'back from cancel music');
  await waitFor(() => pPage.locator('[data-dr-shot="02"][aria-current="true"]').count().then(c => c === 1), 'restored shot 02');
  await pCtx.close();

  // 13) Empty state: step 1 is highlighted (item 9)
  const eCtx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
  await eCtx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: url.hostname, path: '/'}]);
  const ePage = await eCtx.newPage();
  await ePage.goto(`${ORIGIN}/#view=direct&projectId=${EMPTY_PID}`);
  await waitFor(() => ePage.locator('[data-design-state="empty"]').isVisible(), 'empty state');
  assert.equal(await ePage.locator('[data-dr-step="1"]').getAttribute('aria-current'), 'step', 'empty state must highlight step 1 分镜');
  await captureFullPage(ePage, 'direct-empty-u.png', 1594, 884);
  await captureFullPage(ePage, 'direct-empty-m.png', 390, 844);
  await eCtx.close();

  // 14) All remaining edge-state assertions & captures
  const sCtx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
  await sCtx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: url.hostname, path: '/'}]);
  const sPage = await sCtx.newPage();

  // 14a) Broken poster 404 on shot 03 only
  await sPage.route('**/shots/03/poster.jpg*', route => route.fulfill({status: 404, body: ''}));
  await sPage.goto(`${ORIGIN}/#view=direct&projectId=${TALK_PID}`);
  await waitFor(() => sPage.locator('button[data-dr-shot="03"] .dr-poster-err').isVisible(), 'broken poster fallback');
  assert.equal(await sPage.locator('button[data-dr-shot="03"] .dr-poster-err').textContent(), '这张读不出来');
  assert.equal(await sPage.locator('button[data-dr-shot="01"] img').count(), 1);
  await sPage.unroute('**/shots/03/poster.jpg*');

  // 14b) 403 forbidden -> state='denied' & step bar says 没读到 with no checkmarks lit
  await sPage.route(`**/api/projects/${TALK_PID}/direct/jobs/**`, route => route.fulfill({status: 403, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'forbidden'}})}));
  await sPage.goto(`${ORIGIN}/#view=direct&projectId=${EMPTY_PID}`);
  await sPage.goto(`${ORIGIN}/#view=direct&projectId=${TALK_PID}`);
  await waitFor(() => sPage.locator('[data-design-state="denied"]').isVisible(), 'denied state');
  const deniedSteps = await sPage.evaluate(() => ({
    notes: [...document.querySelectorAll('[data-design-id="direct-steps"] .ty-note')].map(el => el.textContent?.trim()),
    done: document.querySelectorAll('[data-design-id="direct-steps"] .dr-done').length,
    cur: document.querySelectorAll('[data-design-id="direct-steps"] [aria-current="step"]').length,
  }));
  assert.deepEqual(deniedSteps, {notes: ['没读到', '没读到', '没读到'], done: 0, cur: 0}, `denied steps mismatch: ${JSON.stringify(deniedSteps)}`);
  await captureFullPage(sPage, 'direct-denied-u.png', 1594, 884);
  await captureFullPage(sPage, 'direct-denied-m.png', 390, 844);
  await sPage.unroute(`**/api/projects/${TALK_PID}/direct/jobs/**`);

  // 14c) 503 offline -> step bar says 没读到 with no checkmarks lit
  await sPage.route(`**/api/projects/${TALK_PID}/direct/jobs/**`, route => route.fulfill({status: 503, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'offline'}})}));
  await sPage.reload();
  await waitFor(() => sPage.locator('[data-design-state="offline"]').isVisible(), 'offline state');
  const offlineSteps = await sPage.evaluate(() => ({
    notes: [...document.querySelectorAll('[data-design-id="direct-steps"] .ty-note')].map(el => el.textContent?.trim()),
    done: document.querySelectorAll('[data-design-id="direct-steps"] .dr-done').length,
    cur: document.querySelectorAll('[data-design-id="direct-steps"] [aria-current="step"]').length,
  }));
  assert.deepEqual(offlineSteps, {notes: ['没读到', '没读到', '没读到'], done: 0, cur: 0}, `offline steps mismatch: ${JSON.stringify(offlineSteps)}`);
  await captureFullPage(sPage, 'direct-offline-u.png', 1594, 884);
  await captureFullPage(sPage, 'direct-offline-m.png', 390, 844);
  await sPage.unroute(`**/api/projects/${TALK_PID}/direct/jobs/**`);

  // 14d) Error after success keeps last content & step bar visible + focus stability + mobile manual scroll stability
  let failNow = false;
  let pollCount = 0;
  await sPage.route(`**/api/projects/${TALK_PID}/direct/jobs/**`, async route => {
    const pathname = new URL(route.request().url()).pathname;
    if (!/\/direct\/jobs\/[^/]+$/.test(pathname)) {
      await route.continue();
      return;
    }
    pollCount += 1;
    if (failNow) {
      await route.fulfill({status: 500, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'boom'}})});
      return;
    }
    const res = await route.fetch();
    const ct = res.headers()['content-type'] || '';
    if (!ct.includes('application/json')) {
      await route.fulfill({response: res});
      return;
    }
    const json = await res.json();
    if (json.job) {
      json.job.output.status = 'composing';
      json.job.status = 'composing';
    }
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });
  await sPage.reload();
  await waitFor(() => sPage.locator('[data-design-id="direct-shots"]').isVisible(), 'loaded composing');
  await captureFullPage(sPage, 'direct-composing-u.png', 1594, 884);
  await captureFullPage(sPage, 'direct-composing-m.png', 390, 844);
  const stepsBeforeErr = await sPage.evaluate(() => ({
    notes: [...document.querySelectorAll('[data-design-id="direct-steps"] .ty-note')].map(el => el.textContent?.trim()),
    done: document.querySelectorAll('[data-design-id="direct-steps"] .dr-done').length,
  }));
  // Item 17: Focus on 看记录 and step button stays intact across 3 real polls
  await sPage.locator('[data-dr-open-log]').focus();
  let startPolls = pollCount;
  await waitFor(() => pollCount >= startPolls + 3, '3 real polls for log focus stability', 10000);
  assert.equal(await sPage.evaluate(() => document.activeElement?.hasAttribute('data-dr-open-log')), true, 'focus on 看记录 must survive 3 polls');

  await sPage.locator('[data-dr-step="2"]').focus();
  startPolls = pollCount;
  await waitFor(() => pollCount >= startPolls + 3, '3 real polls for step focus stability', 10000);
  assert.equal(await sPage.evaluate(() => document.activeElement?.getAttribute('data-dr-step')), '2', 'focus on step 2 must survive 3 polls');

  // Mobile manual scroll: user scrolls .dr-mini to leftmost (0) with shot 6 selected -> stays at 0 across 3 real polls
  await sPage.locator('button[data-dr-shot="06"]').click();
  await waitFor(() => sPage.locator('dialog.dr-detail-sheet').isVisible(), 'mobile scroll test shot 6');
  await sPage.locator('dialog.dr-detail-sheet .icon-button').click();
  await waitFor(() => sPage.locator('dialog.dr-detail-sheet').count().then(c => c === 0), 'mobile scroll test dialog closed');
  await sPage.setViewportSize({width: 390, height: 844});
  await sPage.waitForTimeout(200);
  const initialMobileScroll = await sPage.evaluate(() => document.querySelector('.dr-mini')?.scrollLeft || 0);
  assert.ok(initialMobileScroll > 0, `expected mobile shot strip centered on shot 6 first, got ${initialMobileScroll}`);
  await sPage.evaluate(() => {
    const mini = document.querySelector('.dr-mini');
    mini.scrollLeft = 0;
  });
  startPolls = pollCount;
  await waitFor(() => pollCount >= startPolls + 3, '3 real polls for mobile scroll stability', 10000);
  const afterScrollLeft = await sPage.evaluate(() => document.querySelector('.dr-mini')?.scrollLeft ?? -1);
  assert.equal(afterScrollLeft, 0, `mobile manual scrollLeft was snapped away after 3 polls: ${afterScrollLeft}`);
  await sPage.setViewportSize({width: 1594, height: 884});

  failNow = true;
  await waitFor(() => sPage.locator('.dr-alert').textContent().then(t => /直出进度没读到/.test(t || '')), 'error alert keeping previous content', 6000);
  assert.equal(await sPage.locator('[data-design-id="direct-shots"]').isVisible(), true);
  const stepsAfterErr = await sPage.evaluate(() => ({
    notes: [...document.querySelectorAll('[data-design-id="direct-steps"] .ty-note')].map(el => el.textContent?.trim()),
    done: document.querySelectorAll('[data-design-id="direct-steps"] .dr-done').length,
  }));
  assert.deepEqual(stepsAfterErr, stepsBeforeErr, `poll error after success must keep previous steps: ${JSON.stringify({stepsBeforeErr, stepsAfterErr})}`);
  await captureFullPage(sPage, 'direct-error-u.png', 1594, 884);
  await captureFullPage(sPage, 'direct-error-m.png', 390, 844);
  await sPage.unroute(`**/api/projects/${TALK_PID}/direct/jobs/**`);

  // 14e) Loading state capture
  let releaseLoading = null;
  const loadingGate = new Promise(resolve => { releaseLoading = resolve; });
  await sPage.route(`**/api/projects/${TALK_PID}/direct/jobs/latest`, async route => {
    await loadingGate;
    await route.continue().catch(() => {});
  });
  const loadNav = sPage.reload({waitUntil: 'domcontentloaded'});
  await waitFor(() => sPage.locator('[data-design-state="loading"]').isVisible(), 'loading state', 5000);
  await captureFullPage(sPage, 'direct-loading-u.png', 1594, 884);
  await captureFullPage(sPage, 'direct-loading-m.png', 390, 844);
  releaseLoading();
  await sPage.unroute(`**/api/projects/${TALK_PID}/direct/jobs/latest`);
  await loadNav.catch(() => {});

  // 14f) Silent state capture (must never claim audio sync)
  await sPage.route(`**/api/projects/${TALK_PID}/direct/jobs/latest`, async route => {
    const res = await route.fetch();
    const json = await res.json();
    json.job.output.status = 'ready';
    json.job.output.kind = 'silent';
    json.job.output.durationSeconds = 42;
    json.job.output.checks.avOffsetSeconds = null;
    json.job.narration = {status: 'none', durationSeconds: null};
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });
  await sPage.reload();
  await waitFor(() => sPage.locator('[data-design-id="direct-sub"] small').textContent().then(t => /没有声音，画面长短对得上/.test(t || '')), 'silent copy');
  assert.equal(/声音和画面对得上|声音画面对得上/.test((await sPage.locator('.dr-page').textContent()) || ''), false);
  await captureFullPage(sPage, 'direct-silent-u.png', 1594, 884);
  await captureFullPage(sPage, 'direct-silent-m.png', 390, 844);
  await sPage.unroute(`**/api/projects/${TALK_PID}/direct/jobs/latest`);

  // 14g) Real failed compose capture + retry succeeds + shot-level failure names shot and opens it
  await sPage.goto(`${ORIGIN}/#view=direct&projectId=${FAIL_PID}`);
  await waitFor(() => sPage.locator('[data-design-id="direct-sub"] h2').textContent().then(t => /合成没成/.test(t || '')), 'real failed copy');
  const failSubText = (await sPage.locator('[data-design-id="direct-sub"]').textContent()) || '';
  assert.equal(/可以只重试这一镜/.test(failSubText), false, `real compose failure must not blame unnamed shot: ${failSubText}`);
  assert.equal(/compose_failed/.test(failSubText), false, `real compose failure must not leak raw code: ${failSubText}`);
  assert.match(failSubText, /合成成片没做成/);
  assert.equal(await sPage.locator('[data-dr-compose]').isDisabled(), false, 'compose retry button must be enabled when all 7 shots are rendered');
  assert.equal((await sPage.locator('[data-dr-compose]').textContent())?.trim(), '重新合成');
  await captureFullPage(sPage, 'direct-failed-u.png', 1594, 884);
  await captureFullPage(sPage, 'direct-failed-m.png', 390, 844);
  await sPage.locator('[data-dr-compose]').click();
  await waitFor(() => sPage.locator('[data-design-id="direct-player"] video').isVisible(), 'retry compose succeeds');
  await waitFor(() => sPage.locator('[data-design-id="direct-sub"] h2').textContent().then(t => /合成好了/.test(t || '')), 'retry compose ready copy');

  // 14g-2) Compose failure with render_failed and no failedShot must not say 可以只重试这一镜
  await sPage.route(`**/api/projects/${TALK_PID}/direct/jobs/latest`, async route => {
    const res = await route.fetch();
    const json = await res.json();
    json.job.status = 'failed';
    json.job.output.status = 'failed';
    json.job.failureCode = 'render_failed';
    json.job.narration = {status: 'ready', durationSeconds: 42};
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });
  await sPage.goto(`${ORIGIN}/#view=direct&projectId=${TALK_PID}`);
  await waitFor(() => sPage.locator('[data-design-id="direct-sub"] h2').textContent().then(t => /合成没成/.test(t || '')), 'render_failed compose sub');
  const rfSubText = (await sPage.locator('[data-design-id="direct-sub"]').textContent()) || '';
  assert.equal(/可以只重试这一镜/.test(rfSubText), false, `unnamed shot copy must not appear: ${rfSubText}`);
  assert.equal(await sPage.locator('[data-dr-compose]').isDisabled(), false, 'compose button enabled when narration ready');
  await sPage.unroute(`**/api/projects/${TALK_PID}/direct/jobs/latest`);

  // 14g-3) Shot-level failure names the shot and button opens that shot detail
  await sPage.route(`**/api/projects/${TALK_PID}/direct/jobs/latest`, async route => {
    const res = await route.fetch();
    const json = await res.json();
    json.job.status = 'failed';
    json.job.failureCode = 'render_failed';
    json.job.output.status = 'none';
    json.job.shots[3].status = 'failed';
    json.job.shots[3].failureCode = 'render_failed';
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });
  await sPage.reload();
  await waitFor(() => sPage.locator('[data-design-id="direct-sub"] h2').textContent().then(t => /第 4 镜没写成/.test(t || '')), 'failed shot title names shot 4');
  await waitFor(() => sPage.locator('[data-dr-open-shot="04"]').isVisible(), 'open shot 4 button');
  assert.match((await sPage.locator('[data-dr-open-shot="04"]').textContent()) || '', /打开第 4 镜/);
  await sPage.locator('[data-dr-open-shot="04"]').click();
  await waitFor(() => sPage.locator('dialog.dr-detail-sheet').isVisible(), 'open shot 4 dialog');
  await sPage.locator('dialog.dr-detail-sheet .icon-button').click();
  await waitFor(() => sPage.locator('dialog.dr-detail-sheet').count().then(c => c === 0), 'close shot 4 dialog');
  await sPage.unroute(`**/api/projects/${TALK_PID}/direct/jobs/latest`);

  // 14g-4) S05d Item 1: durationSeconds missing / null / 0 -> 时长没读到 before metadata, real 0:40 after (plan is 42s)
  const dur40Bytes = fs.readFileSync(DUR40_PATH);
  for (const variant of ['missing', null, 0]) {
    let releaseVideo = null;
    const videoGate = new Promise(resolve => { releaseVideo = resolve; });
    await sPage.route(`**/api/projects/${TALK_PID}/direct/jobs/**`, async route => {
      const urlPath = new URL(route.request().url()).pathname;
      if (urlPath.endsWith('/output.mp4')) {
        await videoGate;
        await route.fulfill({status: 200, contentType: 'video/mp4', body: dur40Bytes});
        return;
      }
      if (!/\/direct\/jobs\/[^/]+$/.test(urlPath)) {
        await route.continue();
        return;
      }
      const res = await route.fetch();
      const json = await res.json();
      json.job.status = 'done';
      json.job.output.status = 'ready';
      json.job.output.kind = 'narrated';
      json.job.narration = {status: 'ready', durationSeconds: 42};
      if (variant === 'missing') delete json.job.output.durationSeconds;
      else json.job.output.durationSeconds = variant;
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
    });
    await sPage.reload();
    await waitFor(() => sPage.locator('[data-dr-tc]').isVisible(), `nodur badge (${String(variant)})`);
    const beforeTc = (await sPage.locator('[data-dr-tc]').textContent()) || '';
    const beforeStep3 = (await sPage.locator('[data-dr-step="3"]').textContent()) || '';
    const beforeBar = (await sPage.locator('[data-design-id="direct-bar"]').textContent()) || '';
    assert.match(beforeTc, /时长没读到$/, `badge before metadata (${String(variant)}): ${beforeTc}`);
    assert.equal(/共\s*0:(?:42|00)/.test(beforeTc), false, `badge leaked plan/zero (${String(variant)}): ${beforeTc}`);
    assert.match(beforeStep3, /时长没读到/, `step3 before metadata (${String(variant)}): ${beforeStep3}`);
    assert.match(beforeBar, /时长没读到/, `bar before metadata (${String(variant)}): ${beforeBar}`);
    assert.equal(await sPage.locator('[data-dr-scrub]').isDisabled(), true, `scrub must be disabled (${String(variant)})`);
    if (variant === null) {
      await captureFullPage(sPage, 'direct-nodur-u.png', 1594, 884);
      await captureFullPage(sPage, 'direct-nodur-m.png', 390, 844);
    }
    releaseVideo();
    await sPage.waitForFunction(() => {
      const v = document.querySelector('[data-design-id="direct-player"] video');
      return v && v.readyState >= 1 && Number.isFinite(v.duration) && v.duration > 39;
    }, undefined, {timeout: 15000});
    await waitFor(async () => /共 0:40/.test((await sPage.locator('[data-dr-tc]').textContent()) || ''), `badge 0:40 (${String(variant)})`);
    await waitFor(async () => /0:40/.test((await sPage.locator('[data-dr-step="3"]').textContent()) || ''), `step3 0:40 (${String(variant)})`);
    await waitFor(async () => /成片 0:40/.test((await sPage.locator('[data-design-id="direct-bar"]').textContent()) || ''), `bar 0:40 (${String(variant)})`);
    assert.equal(await sPage.locator('[data-dr-scrub]').isDisabled(), false, `scrub enabled after metadata (${String(variant)})`);
    const scrubMax = Number(await sPage.locator('[data-dr-scrub]').getAttribute('max'));
    assert.ok(Math.abs(scrubMax - 40) < 0.5, `expected scrub max ~40, got ${scrubMax}`);
    await sPage.unroute(`**/api/projects/${TALK_PID}/direct/jobs/**`);
  }

  // 14g-5) S05d Item 2: contain framing for landscape-in-portrait & portrait-in-landscape
  const checkContainFourCorners = async (page, expectedRgb, orientation) => {
    const fit = await page.evaluate(() => ({
      videoFit: getComputedStyle(document.querySelector('[data-design-id="direct-player"] video')).objectFit,
      miniFit: getComputedStyle(document.querySelector('[data-design-id="direct-shots"] .dr-pv img')).objectFit,
    }));
    assert.equal(fit.videoFit, 'contain', `${orientation} video must use object-fit: contain`);
    assert.equal(fit.miniFit, 'cover', `mini shot thumb must stay object-fit: cover`);
    await page.evaluate(() => {
      const p = document.querySelector('[data-design-id="direct-player"]');
      if (p) p.scrollIntoView({block: 'start'});
    });
    const clip = await page.locator('[data-design-id="direct-player"]').screenshot({type: 'png'});
    const samples = await page.evaluate(async ({b64, orientation}) => {
      const img = new Image();
      await new Promise((resolve, reject) => {
        img.onload = resolve;
        img.onerror = reject;
        img.src = 'data:image/png;base64,' + b64;
      });
      const c = document.createElement('canvas');
      c.width = img.width;
      c.height = img.height;
      const g = c.getContext('2d');
      g.drawImage(img, 0, 0);
      const px = (fx, fy) => [...g.getImageData(Math.floor(fx * (c.width - 1)), Math.floor(fy * (c.height - 1)), 1, 1).data];
      if (orientation === 'landscape-in-portrait') {
        const vidH = c.width * (9 / 16);
        const y0 = (c.height - vidH) / 2;
        const pyTop = (y0 + 6) / c.height;
        const pyBot = (y0 + vidH - 6) / c.height;
        return {
          size: [c.width, c.height],
          barA: px(0.15, 0.22),
          barB: px(0.15, 0.72),
          corners: [px(0.03, pyTop), px(0.97, pyTop), px(0.03, pyBot), px(0.97, pyBot)],
        };
      }
      const vidW = c.height * (9 / 16);
      const x0 = (c.width - vidW) / 2;
      const pxL = (x0 + 6) / c.width;
      const pxR = (x0 + vidW - 6) / c.width;
      return {
        size: [c.width, c.height],
        barA: px(0.15, 0.5),
        barB: px(0.85, 0.5),
        corners: [px(pxL, 0.22), px(pxR, 0.04), px(pxL, 0.96), px(pxR, 0.96)],
      };
    }, {b64: clip.toString('base64'), orientation});
    const near = (a, b, tol = 28) => Math.abs(a[0] - b[0]) <= tol && Math.abs(a[1] - b[1]) <= tol && Math.abs(a[2] - b[2]) <= tol;
    // --media-bg is #0D1314 (13, 19, 20)
    assert.ok(near(samples.barA, [13, 19, 20]) && near(samples.barB, [13, 19, 20]), `${orientation} letterbox must be --media-bg: ${JSON.stringify(samples)}`);
    for (const corner of samples.corners) {
      assert.ok(near(corner, expectedRgb), `${orientation} corner cropped/wrong color: ${JSON.stringify(samples)}`);
    }
  };

  const waitForDecodedVideoFrame = async (page, expectedW, expectedH) => {
    await page.waitForFunction(({w, h}) => {
      const v = document.querySelector('[data-design-id="direct-player"] video');
      return v && v.readyState >= 2 && v.videoWidth === w && v.videoHeight === h;
    }, {w: expectedW, h: expectedH}, {timeout: 15000});
    await page.evaluate(async () => {
      const v = document.querySelector('[data-design-id="direct-player"] video');
      v.muted = true;
      await v.play();
      await new Promise(resolve => {
        if (typeof v.requestVideoFrameCallback === 'function') v.requestVideoFrameCallback(() => resolve());
        else setTimeout(resolve, 200);
      });
      v.pause();
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    });
  };

  const landBytes = fs.readFileSync(LANDSCAPE_PATH);
  await sPage.route(`**/api/projects/${TALK_PID}/direct/jobs/**`, async route => {
    const urlPath = new URL(route.request().url()).pathname;
    if (urlPath.endsWith('/output.mp4')) {
      await route.fulfill({status: 200, contentType: 'video/mp4', body: landBytes});
      return;
    }
    if (!/\/direct\/jobs\/[^/]+$/.test(urlPath)) {
      await route.continue();
      return;
    }
    const res = await route.fetch();
    const json = await res.json();
    json.job.status = 'done';
    json.job.output.status = 'ready';
    json.job.output.durationSeconds = 2;
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });
  await sPage.reload();
  await waitForDecodedVideoFrame(sPage, 480, 270);
  await checkContainFourCorners(sPage, [0xE9, 0x8E, 0x7C], 'landscape-in-portrait');
  await sPage.unroute(`**/api/projects/${TALK_PID}/direct/jobs/**`);

  const portBytes = fs.readFileSync(PORTRAIT_PATH);
  await sPage.route(`**/api/projects/${PROMO_PID}/direct/jobs/**`, async route => {
    const urlPath = new URL(route.request().url()).pathname;
    if (urlPath.endsWith('/output.mp4')) {
      await route.fulfill({status: 200, contentType: 'video/mp4', body: portBytes});
      return;
    }
    await route.continue();
  });
  await sPage.goto(`${ORIGIN}/#view=direct&projectId=${PROMO_PID}`);
  await waitForDecodedVideoFrame(sPage, 270, 480);
  await checkContainFourCorners(sPage, [0x6F, 0xD0, 0xD8], 'portrait-in-landscape');
  await sPage.unroute(`**/api/projects/${PROMO_PID}/direct/jobs/**`);

  // 14g-6) S05d Item 3: poster matches selected shot, no fallback when missing, 404 shows 成片放不出来 + 再读一次
  await sPage.goto(`${ORIGIN}/#view=direct&projectId=${EMPTY_PID}`);
  await waitFor(() => sPage.locator('[data-design-state="empty"]').isVisible(), 'reset before poster test');
  await sPage.evaluate(pid => {
    sessionStorage.setItem(JSON.stringify(['desk', 'direct', pid, null, null]), JSON.stringify({draft: {step: 3, selectedShotId: '06'}}));
  }, TALK_PID);
  let releasePosterVideo = null;
  const posterVideoGate = new Promise(resolve => { releasePosterVideo = resolve; });
  await sPage.route(`**/api/projects/${TALK_PID}/direct/jobs/**`, async route => {
    const urlPath = new URL(route.request().url()).pathname;
    if (urlPath.endsWith('/output.mp4')) {
      await posterVideoGate;
      await route.continue().catch(() => {});
      return;
    }
    if (!/\/direct\/jobs\/[^/]+$/.test(urlPath)) {
      await route.continue();
      return;
    }
    const res = await route.fetch();
    const json = await res.json();
    json.job.status = 'done';
    json.job.output.status = 'ready';
    json.job.output.durationSeconds = 42;
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });
  await sPage.goto(`${ORIGIN}/#view=direct&projectId=${TALK_PID}`);
  await waitFor(() => sPage.locator('[data-design-id="direct-player"] video').count().then(c => c === 1), 'video mounted for poster check');
  const shot6Poster = (await sPage.locator('[data-design-id="direct-player"] video').getAttribute('poster')) || '';
  assert.match(shot6Poster, /\/shots\/06\/poster\.jpg/, `selected shot 6 must use shot 6 poster, got ${shot6Poster}`);
  releasePosterVideo();
  await sPage.unroute(`**/api/projects/${TALK_PID}/direct/jobs/**`);

  // Missing poster on shot 6 must NOT fall back to shot 1 (both ready and uncomposed)
  let releaseNoPosterVideo = null;
  const noPosterVideoGate = new Promise(resolve => { releaseNoPosterVideo = resolve; });
  await sPage.route(`**/api/projects/${TALK_PID}/direct/jobs/**`, async route => {
    const urlPath = new URL(route.request().url()).pathname;
    if (urlPath.endsWith('/output.mp4')) {
      await noPosterVideoGate;
      await route.fulfill({status: 200, contentType: 'video/mp4', body: dur40Bytes}).catch(() => {});
      return;
    }
    if (!/\/direct\/jobs\/[^/]+$/.test(urlPath)) {
      await route.continue();
      return;
    }
    const res = await route.fetch();
    const json = await res.json();
    json.job.status = 'done';
    json.job.output.status = 'ready';
    json.job.output.durationSeconds = 42;
    json.job.shots[5].posterRevision = 0;
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });
  await sPage.reload();
  await waitFor(() => sPage.locator('[data-design-id="direct-player"] video').count().then(c => c === 1), 'video mounted for no-poster check');
  assert.equal(await sPage.locator('[data-design-id="direct-player"] video').getAttribute('poster'), null, 'missing shot 6 poster must not fall back to shot 1');
  releaseNoPosterVideo();
  await sPage.unroute(`**/api/projects/${TALK_PID}/direct/jobs/**`);

  // Uncomposed missing poster on shot 6 must NOT fall back to shot 1
  await sPage.route(`**/api/projects/${TALK_PID}/direct/jobs/**`, async route => {
    const urlPath = new URL(route.request().url()).pathname;
    if (!/\/direct\/jobs\/[^/]+$/.test(urlPath)) {
      await route.continue();
      return;
    }
    const res = await route.fetch();
    const json = await res.json();
    json.job.status = 'ready';
    json.job.output.status = 'none';
    json.job.shots[5].posterRevision = 0;
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });
  await sPage.reload();
  await waitFor(() => sPage.locator('[data-design-id="direct-player"] .dr-port-empty').isVisible(), 'uncomposed no-poster empty state');
  assert.equal(await sPage.locator('[data-design-id="direct-player"] img').count(), 0, 'uncomposed missing shot 6 poster must not fall back to shot 1');
  assert.match((await sPage.locator('[data-design-id="direct-player"]').textContent()) || '', /这一镜还没有画面/);
  await sPage.unroute(`**/api/projects/${TALK_PID}/direct/jobs/**`);

  // Video 404 -> 成片放不出来 + 再读一次, no poster left behind, clicking retries real request
  let failVideo = true;
  let videoHits = 0;
  await sPage.route(`**/api/projects/${TALK_PID}/direct/jobs/**`, async route => {
    const urlPath = new URL(route.request().url()).pathname;
    if (urlPath.endsWith('/output.mp4')) {
      videoHits += 1;
      if (failVideo) {
        await route.fulfill({status: 404, body: ''});
        return;
      }
      await route.fulfill({status: 200, contentType: 'video/mp4', body: dur40Bytes});
      return;
    }
    if (!/\/direct\/jobs\/[^/]+$/.test(urlPath)) {
      await route.continue();
      return;
    }
    const res = await route.fetch();
    const json = await res.json();
    json.job.status = 'done';
    json.job.output.status = 'ready';
    json.job.output.durationSeconds = 42;
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });
  await sPage.reload();
  await waitFor(() => sPage.locator('[data-dr-video-retry]').isVisible(), 'badfile retry button');
  assert.match((await sPage.locator('[data-design-id="direct-player"]').textContent()) || '', /成片放不出来/);
  assert.equal(await sPage.locator('[data-design-id="direct-player"] video').count(), 0, '404 must not keep video node');
  assert.equal(await sPage.locator('[data-design-id="direct-player"] img').count(), 0, '404 must not keep poster image');
  await captureFullPage(sPage, 'direct-badfile-u.png', 1594, 884);
  await captureFullPage(sPage, 'direct-badfile-m.png', 390, 844);
  const hitsBefore = videoHits;
  failVideo = false;
  await sPage.locator('[data-dr-video-retry]').click();
  await waitFor(() => videoHits > hitsBefore, 'retry button re-requests output.mp4');
  await sPage.waitForFunction(() => {
    const v = document.querySelector('[data-design-id="direct-player"] video');
    return v && v.readyState >= 1;
  }, undefined, {timeout: 15000});
  await sPage.unroute(`**/api/projects/${TALK_PID}/direct/jobs/**`);

  // 14g-7) S05d Item 4: idle progress stability (paused, ended, poll refresh, tab switch) + playing not interrupted by poll
  // Use FAIL_PID (real composed 42s output.mp4 served by the real HTTP server with proper Range support).
  let idlePolls = 0;
  await sPage.route(`**/api/projects/${FAIL_PID}/direct/jobs/**`, async route => {
    const urlPath = new URL(route.request().url()).pathname;
    if (/\/direct\/jobs\/[^/]+$/.test(urlPath)) idlePolls += 1;
    await route.continue();
  });
  await sPage.goto(`${ORIGIN}/#view=direct&projectId=${FAIL_PID}`);
  await sPage.waitForFunction(() => {
    const v = document.querySelector('[data-design-id="direct-player"] video');
    return v && v.readyState >= 1;
  }, undefined, {timeout: 15000});
  const snapIdle = () => sPage.evaluate(() => ({
    tc: document.querySelector('[data-dr-tc]')?.textContent?.trim(),
    scrub: document.querySelector('[data-dr-scrub]')?.value,
  }));
  // (a) Paused for 2s
  const paused0 = await snapIdle();
  await sPage.waitForTimeout(2000);
  assert.deepEqual(await snapIdle(), paused0, 'paused progress drifted over 2s');
  // (b) Ended for 2s
  await sPage.evaluate(async () => {
    const v = document.querySelector('[data-design-id="direct-player"] video');
    v.muted = true;
    await new Promise(resolve => {
      v.addEventListener('seeked', resolve, {once: true});
      v.currentTime = Math.max(0, v.duration - 0.25);
    });
    await v.play();
  });
  await sPage.waitForFunction(() => document.querySelector('[data-design-id="direct-player"] video')?.ended === true, undefined, {timeout: 10000});
  const ended0 = await snapIdle();
  await sPage.waitForTimeout(2000);
  assert.deepEqual(await snapIdle(), ended0, 'ended progress drifted over 2s');
  // (c) Playing survives poll without interrupting or replacing <video>
  await sPage.evaluate(async () => {
    const v = document.querySelector('[data-design-id="direct-player"] video');
    v.dataset.keepNode = 'playing';
    await new Promise(resolve => {
      v.addEventListener('seeked', resolve, {once: true});
      v.currentTime = 1;
    });
    await v.play();
  });
  const polls0 = idlePolls;
  await waitFor(() => idlePolls >= polls0 + 1, 'poll while playing', 28000);
  const playAfterPoll = await sPage.evaluate(() => {
    const v = document.querySelector('[data-design-id="direct-player"] video');
    return {same: v?.dataset.keepNode === 'playing', paused: v?.paused, t: v?.currentTime};
  });
  assert.equal(playAfterPoll.same, true, 'poll replaced playing video element');
  assert.equal(playAfterPoll.paused, false, 'poll interrupted video playback');
  await sPage.evaluate(() => document.querySelector('[data-design-id="direct-player"] video')?.pause());
  // (d) Switch to another page and come back, wait 2s -> unchanged
  await sPage.goto(`${ORIGIN}/#view=projects`);
  await waitFor(() => sPage.evaluate(() => location.hash.includes('view=projects')), 'switched to projects');
  await sPage.goto(`${ORIGIN}/#view=direct&projectId=${FAIL_PID}`);
  await sPage.waitForFunction(() => {
    const v = document.querySelector('[data-design-id="direct-player"] video');
    return v && v.readyState >= 1;
  }, undefined, {timeout: 15000});
  const back0 = await snapIdle();
  await sPage.waitForTimeout(2000);
  assert.deepEqual(await snapIdle(), back0, 'progress drifted 2s after switching back');
  await sPage.unroute(`**/api/projects/${FAIL_PID}/direct/jobs/**`);

  // 14h) Item 19: Shot rewrite failed keeps old poster AND shows bottom-left 没写成 badge
  await sPage.route(`**/api/projects/${TALK_PID}/direct/jobs/latest`, async route => {
    const res = await route.fetch();
    const json = await res.json();
    json.job.shots[3].status = 'failed';
    json.job.shots[3].failureCode = 'render_failed';
    json.job.shots[3].posterRevision = Math.max(1, json.job.shots[3].posterRevision || 0);
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });
  await sPage.goto(`${ORIGIN}/#view=direct&projectId=${TALK_PID}`);
  await waitFor(() => sPage.locator('button[data-dr-shot="04"] .dr-shot-bad').isVisible(), 'shotfailed badge on kept poster');
  assert.equal(await sPage.locator('button[data-dr-shot="04"] img').count(), 1, 'old poster image must stay');
  assert.equal(await sPage.locator('button[data-dr-shot="04"] .dr-shot-bad').textContent(), '没写成');
  await captureFullPage(sPage, 'direct-shotfailed-u.png', 1594, 884);
  await captureFullPage(sPage, 'direct-shotfailed-m.png', 390, 844);
  await sPage.unroute(`**/api/projects/${TALK_PID}/direct/jobs/latest`);

  // 14i) Item 14 extra: mixed-source adopted rule omits second half
  await sPage.route('**/api/direct/revision-log', route => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      ok: true,
      rulesRevision: 1,
      categories: [{
        category: '主次不清',
        count: 6,
        sources: [
          {projectId: TALK_PID, jobId: TALK_JID, shotId: '01'},
          {projectId: 'other-p', jobId: 'other-j', shotId: '02'},
        ],
        proposals: [{proposalId: 'p1', status: 'adopted', throughCount: 2}],
      }],
    }),
  }));
  await sPage.reload();
  await waitFor(async () => /这条改过 1 次/.test((await sPage.locator('[data-design-id="direct-notes"]').textContent()) || ''), 'mixed revision count 1');
  assert.equal(/变成了固定规则/.test((await sPage.locator('[data-design-id="direct-notes"]').textContent()) || ''), false, 'ambiguous rule source must omit second clause');
  await sPage.unroute('**/api/direct/revision-log');

  // 14j) trackChange banner persists & locks buttons
  await sPage.route(`**/api/projects/${PROMO_PID}/direct/jobs/latest`, async route => {
    const res = await route.fetch();
    const json = await res.json();
    json.job.trackChange = {trackId: TRACK_B_ID, title: '夏夜公路', done: 1, total: 5};
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(json)});
  });
  await sPage.goto(`${ORIGIN}/#view=direct&projectId=${PROMO_PID}`);
  await waitFor(() => sPage.locator('[data-design-id="direct-sub"] h2').textContent().then(t => /正在换成《夏夜公路》，第 2 镜，共 5 镜/.test(t || '')), 'trackChange banner');
  assert.equal(await sPage.locator('[data-dr-compose]').isDisabled(), true);
  assert.equal(await sPage.locator('[data-dr-change-music]').isDisabled(), true);
  assert.equal(await sPage.locator('[data-dr-shot="01"]').isDisabled(), true);
  await captureFullPage(sPage, 'direct-trackchange-u.png', 1594, 884);
  await captureFullPage(sPage, 'direct-trackchange-m.png', 390, 844);
  await sPage.unroute(`**/api/projects/${PROMO_PID}/direct/jobs/latest`);

  // 14k) Item 15: first showJob lookup returns 503 -> keeps trackChangeDeskJobId; second returns failed -> shows reason & clears id
  let showJobCalls = 0;
  await sPage.route('**/api/desk/run/jobs.show', route => {
    showJobCalls += 1;
    if (showJobCalls === 1) {
      return route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({ok: false, error: {code: 'offline'}}),
      });
    }
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ok: true, data: {job: {status: 'failed', failureCode: 'beat_map_unavailable'}}}),
    });
  });
  // Leave PROMO_PID first so dispose/pagehide does not overwrite PROMO_PID's sessionStorage draft.
  await sPage.goto(`${ORIGIN}/#view=direct&projectId=${EMPTY_PID}`);
  await waitFor(() => sPage.locator('[data-design-state="empty"]').isVisible(), 'left promo before seeding draft');
  await sPage.evaluate(pid => {
    sessionStorage.setItem(JSON.stringify(['desk', 'direct', pid, null, null]), JSON.stringify({draft: {step: 3, trackChangeDeskJobId: 'desk_tc_1'}}));
  }, PROMO_PID);
  await sPage.goto(`${ORIGIN}/#view=direct&projectId=${PROMO_PID}`);
  await waitFor(() => showJobCalls >= 1, 'first showJob 503 attempt');
  await sPage.waitForTimeout(200);
  const keptDraft = await sPage.evaluate(pid => JSON.parse(sessionStorage.getItem(JSON.stringify(['desk', 'direct', pid, null, null])) || '{}'), PROMO_PID);
  assert.equal(keptDraft?.draft?.trackChangeDeskJobId, 'desk_tc_1', `503 must keep trackChangeDeskJobId: ${JSON.stringify(keptDraft)}`);
  await waitFor(async () => /没换成这首歌，原来的歌和成片还在/.test((await sPage.locator('[data-dr-notice]').textContent()) || ''), 'recovered trackChange failure notice', 10000);
  assert.ok(showJobCalls >= 2, `expected retry of showJob, calls=${showJobCalls}`);
  assert.match(await sPage.locator('[data-dr-notice]').textContent(), /节拍图读不到/);
  // Navigate away so desk.js flushes the cleared draft to sessionStorage via onDispose.
  await sPage.goto(`${ORIGIN}/#view=direct&projectId=${EMPTY_PID}`);
  await waitFor(() => sPage.locator('[data-design-state="empty"]').isVisible(), 'left promo to flush cleared draft');
  const clearedDraft = await sPage.evaluate(pid => JSON.parse(sessionStorage.getItem(JSON.stringify(['desk', 'direct', pid, null, null])) || '{}'), PROMO_PID);
  assert.equal(clearedDraft?.draft?.trackChangeDeskJobId, undefined, `terminal result must clear trackChangeDeskJobId: ${JSON.stringify(clearedDraft)}`);
  await sPage.unroute('**/api/desk/run/jobs.show');

  await sCtx.close();
} finally {
  await browser.close();
}
""".replace("__SHORT_TAPS_JS__", SHORT_TAPS_JS))

        ty_css_path = ROOT / "design" / "generated" / "typography-tokens.css"
        ty_css = ty_css_path.read_text(encoding="utf-8")
        ty_font_match = re.search(r"--ty-font-family\s*:\s*([^;]+);", ty_css)
        assert ty_font_match and ty_font_match.group(1).strip(), (
            f"missing --ty-font-family in {ty_css_path}"
        )
        ty_font_family = ty_font_match.group(1).strip()

        env = {
            **os.environ,
            "PW_MODULE": pw_module,
            "PW_EXEC": pw_exec,
            "ORIGIN": origin,
            "COOKIE_NAME": cookie_name,
            "COOKIE_VALUE": cookie_value,
            "TALK_PID": proj_talk["id"],
            "TALK_JID": job_talk["jobId"],
            "FAIL_PID": proj_fail["id"],
            "EMPTY_PID": proj_empty["id"],
            "PROMO_PID": proj_promo["id"],
            "PROMO_JID": promo_job["jobId"],
            "TRACK_B_ID": track_b["id"],
            "BAD_WAV_PATH": str(tmp_path / "bad.wav"),
            "DUR40_PATH": str(dur40_path),
            "LANDSCAPE_PATH": str(landscape_path),
            "PORTRAIT_PATH": str(portrait_path),
            "TARGETS_JSON": str(targets_json),
            "PLAYER_POSTER_PATH": str(player_poster_path),
            "PLAYER_POSTER_D_PATH": str(player_poster_d_path),
            "PLAYER_POSTER_M_PATH": str(player_poster_m_path),
            "OUTPUT_D_MP4": str(output_d_path),
            "OUTPUT_M_MP4": str(output_m_path),
            "EVIDENCE_DIR": str(evidence_dir),
            "TY_FONT_FAMILY": ty_font_family,
        }
        proc = subprocess.run([node, str(script_path)], env=env, capture_output=True, text=True, timeout=240)
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-2000:]}\nSTDERR:\n{proc.stderr[-2000:]}"

        promo_job_sha_after = hashlib.sha256(promo_job_path.read_bytes()).hexdigest()
        assert promo_job_sha_after == promo_job_sha_before, "cancelling music picker must not touch job.json"

        for fname in (
            "direct-u-full.png",
            "direct-d-full.png",
            "direct-m-full.png",
            "direct-uncomposed-u.png",
            "direct-uncomposed-m.png",
            "direct-stale-u.png",
            "direct-stale-m.png",
            "direct-music-u.png",
            "direct-music-m.png",
            "direct-empty-u.png",
            "direct-empty-m.png",
            "direct-denied-u.png",
            "direct-denied-m.png",
            "direct-offline-u.png",
            "direct-offline-m.png",
            "direct-error-u.png",
            "direct-error-m.png",
            "direct-loading-u.png",
            "direct-loading-m.png",
            "direct-silent-u.png",
            "direct-silent-m.png",
            "direct-composing-u.png",
            "direct-composing-m.png",
            "direct-failed-u.png",
            "direct-failed-m.png",
            "direct-nodur-u.png",
            "direct-nodur-m.png",
            "direct-badfile-u.png",
            "direct-badfile-m.png",
            "direct-trackchange-u.png",
            "direct-trackchange-m.png",
            "direct-shotfailed-u.png",
            "direct-shotfailed-m.png",
            "direct-detail-u.png",
            "direct-detail-m.png",
            "metrics.json",
        ):
            assert (evidence_dir / fname).is_file(), f"missing capture {fname}"

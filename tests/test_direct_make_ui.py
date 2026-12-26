"""S05c UI & integration tests for studio/static/pages/direct-make.js (Round 1 + Round 2)."""
from __future__ import annotations

import hashlib
import http.client
import io
import json
import os
import re
import shutil
import struct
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

from scripts.atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic
from studio.desk.sessions import issue_session
from studio.project_store import ProjectStore
from studio.server import StudioApplication
from test_direct_music_choice import _make_track
from test_r276_direct_video import design as fake_design, html as shot_html

PAGE_JS = ROOT / "studio/static/pages/direct-make.js"
EVIDENCE_DIR = Path.home() / ".photo-content-os/evidence/pdesk-s05c"

FORBIDDEN_BARE_CLASSES = (
    "steps", "player", "wave", "two", "dock", "port", "mini", "lines", "hd", "tag", "stage",
)

TALK_LINES = [
    "先把话说反，很多人算错了平均速度。",
    "前一半路程走得慢，每秒只有两米。",
    "后一半路程走得快，每秒冲到六米。",
    "很多人直接平均，得出四米每秒。",
    "其实应该用总路程，除以总时间。",
    "一千二除以四百，答案是三米每秒。",
    "慢的那一段，才是说了算的那一段。",
]

# Distinct SVG poster artwork per shot so captures never show uniform dark blocks.
SHOT_POSTERS = (
    ("#17474C", '<svg viewBox="0 0 80 142" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"><g transform="translate(0 30)"><path d="M14 58h52M14 72h34" stroke-width="7"/></g></svg>'),
    ("#184E54", '<svg viewBox="0 0 80 142" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"><g transform="translate(0 30)"><path d="M12 96h56" opacity=".35"/><path d="M12 96h26" stroke="#6FD0D8" stroke-width="5"/><circle cx="24" cy="80" r="6" fill="#6FD0D8" stroke="none"/></g></svg>'),
    ("#1D565C", '<svg viewBox="0 0 80 142" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"><g transform="translate(0 30)"><path d="M12 96h56" opacity=".35"/><path d="M42 96h26" stroke="#E8CB8C" stroke-width="5"/><circle cx="50" cy="80" r="6" fill="#E8CB8C" stroke="none"/></g></svg>'),
    ("#1A4A4F", '<svg viewBox="0 0 80 142" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"><g transform="translate(0 30)"><text x="40" y="96" text-anchor="middle" font-family="sans-serif" font-size="44" font-weight="700" fill="#fff" stroke="none">4</text><path d="M16 98 64 62" stroke="#E98E7C" stroke-width="5"/></g></svg>'),
    ("#123C40", '<svg viewBox="0 0 80 142" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"><g transform="translate(0 30)"><rect x="14" y="58" width="52" height="14" rx="3" fill="#6FD0D8" stroke="none"/><path d="M14 82h52"/><rect x="14" y="92" width="52" height="14" rx="3" fill="#E8CB8C" stroke="none"/></g></svg>'),
    ("#10383C", '<svg viewBox="0 0 80 142" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"><g transform="translate(0 30)"><text x="40" y="100" text-anchor="middle" font-family="sans-serif" font-size="56" font-weight="700" fill="#6FD0D8" stroke="none">3</text></g></svg>'),
    ("#154348", '<svg viewBox="0 0 80 142" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"><g transform="translate(0 30)"><rect x="12" y="76" width="42" height="18" rx="3" fill="#6FD0D8" stroke="none"/><rect x="56" y="76" width="12" height="18" rx="3" fill="#E8CB8C" stroke="none"/></g></svg>'),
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


def _wav_bytes(seconds: float = 4.0, rate: int = 8000, freq: float = 440.0) -> bytes:
    import math

    buf = io.BytesIO()
    n = int(seconds * rate)
    samples = bytearray()
    for i in range(n):
        val = int(12000 * math.sin(2 * math.pi * freq * i / rate))
        samples.extend(struct.pack("<h", val))
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(bytes(samples))
    return buf.getvalue()


def _make_poster_jpg(dest: Path, color: str = "#17474C", size: str = "270x480") -> None:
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
        capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr


def _make_mp4(dest: Path, duration: float = 4.0, size: str = "270x480", with_audio: bool = True, audio_wav: Path | None = None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not available")
    cmd = [ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x10383C:s={size}:r=30:d={duration:.3f}"]
    if audio_wav and audio_wav.is_file():
        cmd += ["-i", str(audio_wav), "-c:a", "aac", "-shortest"]
    elif with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={duration:.3f}", "-c:a", "aac"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


class _FakeMedia:
    def render(self, root: Path, shot: dict):
        is_promo = shot.get("recipe") is not None or shot.get("bars") is not None
        size = "480x270" if is_promo else "270x480"
        idx = int(shot["shotId"]) - 1 if str(shot.get("shotId", "")).isdigit() else 0
        color = SHOT_POSTERS[idx % len(SHOT_POSTERS)][0]
        target = root / "posters" / f"{shot['shotId']}.jpg"
        _make_poster_jpg(target, color=color, size=size)

    def compose(self, root: Path, job: dict):
        wav_file = root / "narration.wav"
        has_wav = wav_file.is_file() and job.get("narration", {}).get("status") == "ready"
        duration = float(job["narration"]["durationSeconds"]) if has_wav else float(
            sum(s.get("measuredSeconds") or s.get("estimatedSeconds") or 6.0 for s in job["shots"])
        )
        size = "480x270" if job.get("kind") == "promo" else "270x480"
        _make_mp4(root / "output.mp4", duration=duration, size=size, with_audio=has_wav, audio_wav=wav_file if has_wav else None)
        checks = {"playable": "pass", "frameCount": "pass", "avOffsetSeconds": 0.02 if has_wav else None, "blackFrames": "pass"}
        if job.get("kind") == "promo":
            checks.update({"barsAligned": {"aligned": len(job["shots"]), "total": len(job["shots"])}, "peakDb": -1.5})
        return {
            "durationSeconds": round(duration, 2),
            "frames": max(1, round(duration * 30)),
            "checks": checks,
        }

    def transcribe(self, wav_path: Path):
        total = 3.5
        try:
            with wave.open(str(wav_path), "rb") as w:
                total = max(0.5, w.getnframes() / float(w.getframerate()))
        except Exception:
            pass
        per = total / len(TALK_LINES)
        acc = 0.0
        segs = []
        for line in TALK_LINES:
            segs.append({"start": round(acc, 3), "end": round(acc + per, 3), "text": line})
            acc += per
        return {"segments": segs}


class _CountingFakeModel:
    def __init__(self):
        self.lock = threading.Lock()
        self.calls: list[dict] = []

    def count_for_shot(self, sid: str) -> int:
        with self.lock:
            return sum(1 for c in self.calls if c.get("shotId") == sid)

    def __call__(self, **kwargs):
        ctx = json.loads(kwargs["user_prompt"])
        if "shots" in ctx:
            with self.lock:
                self.calls.append({"kind": "design"})
            d = fake_design(ctx["shots"])
            d["palette"] = {"background": "#10383C", "primary": "#6FD0D8", "accent": "#E8CB8C", "neutral": "#E4EBEB"}
            d["motionSummary"] = "深青底，一镜一个主动作，不用光晕和渐变"
            return json.dumps(d, ensure_ascii=False)
        sid = ctx.get("shotId", "01")
        with self.lock:
            self.calls.append({"kind": "shot", "shotId": sid})
        size = (1920, 1080) if "width:1920px;height:1080px" in kwargs.get("system_prompt", "") else (1080, 1920)
        sec = float(ctx.get("D") or ctx.get("durationSeconds") or 6.0)
        return json.dumps({"code": shot_html(sec, f"第 {sid} 镜", size)}, ensure_ascii=False)


@contextmanager
def _start_server(state_dir: Path, model, media):
    store = ProjectStore(state_dir)
    app = StudioApplication(store)
    app.direct_video.generator.model_call = model
    app.direct_video.generator.media = media
    app.direct_video.generator.workers = 3
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_port
    origin = f"http://127.0.0.1:{port}"
    app.video_workflow.origin = origin
    app.server = server
    server.desk_sessions = issue_session(state_dir, f"{origin}/")
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        raw_cookie = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
        cookie_name, cookie_value = raw_cookie.split("=", 1)
        yield {
            "app": app,
            "store": store,
            "origin": origin,
            "cookie_name": cookie_name,
            "cookie_value": cookie_value,
            "port": port,
        }
    finally:
        deadline = time.monotonic() + 10
        while app.direct_video.generator.active and time.monotonic() < deadline:
            time.sleep(0.02)
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _http_desk(port: int, cookie_name: str, cookie_value: str, op: str, value: dict):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        origin = f"http://127.0.0.1:{port}"
        conn.request("GET", "/api/bootstrap", headers={"Host": f"127.0.0.1:{port}", "Cookie": f"{cookie_name}={cookie_value}"})
        boot = json.loads(conn.getresponse().read().decode("utf-8"))
        csrf = boot["csrfToken"]
        idem = f"k-{time.time_ns()}"
        body = json.dumps({**value, "key": idem}).encode("utf-8")
        conn.request(
            "POST",
            f"/api/desk/run/{op}",
            body=body,
            headers={
                "Host": f"127.0.0.1:{port}",
                "Origin": origin,
                "Cookie": f"{cookie_name}={cookie_value}",
                "X-Content-OS-CSRF": csrf,
                "Content-Type": "application/json",
                "Idempotency-Key": idem,
            },
        )
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read().decode("utf-8"))
    finally:
        conn.close()


def _write_handoff(workspace: Path, project_id: str, job_id: str, revision: int, title: str, lines: list[str], tmp_dir: Path, binding_path: Path):
    run_dir = workspace / "runs" / hashlib.sha256(job_id.encode()).hexdigest()[:32]
    run_dir.mkdir(parents=True, exist_ok=True)
    mx = {
        "schema": "mx_handoff_v1",
        "identity": {"job_id": job_id, "project_id": project_id, "project_revision": revision},
        "title": title,
        "revision": revision,
        "handed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "shots": [
            {"shotId": f"{i + 1:02d}", "dialogue": line, "visual": f"画面 {i + 1}", "startSeconds": i * 3.0, "endSeconds": (i + 1) * 3.0}
            for i, line in enumerate(lines)
        ],
    }
    descriptor = {
        "scope": "video_handoff_v1",
        "identity": {"jobId": job_id, "photoProjectId": project_id, "photoProjectRevision": revision},
        "title": title,
        "shots": mx["shots"],
        "animations": [],
        "narration": None,
        "mxHandoff": mx,
    }
    write_json_atomic(workspace / "video.json", descriptor)
    creative_path = tmp_dir / "creative.json"
    write_json_atomic(creative_path, {"projects": [{"id": project_id, "title": title}]})
    write_json_atomic(binding_path, {
        "identity": {"project_id": project_id, "project_revision": revision, "job_id": job_id},
        "project_root": str(workspace),
        "creative_store": str(creative_path),
        "source_refs": [],
        "steps": [],
    })


def test_direct_make_static_contract_and_reuse():
    text = PAGE_JS.read_text(encoding="utf-8")
    for name in (
        "renderStoryboard", "renderStyle", "renderPromoTable", "renderMusic",
        "openRecipePicker", "promoPayload", "stylePayload", "storyboard",
        "chooseTrack", "readMusicPickerResult", "FAILURE_COPY",
    ):
        assert name in text, f"missing reuse import/usage: {name}"
    assert not re.search(r'\bstyle\s*=\s*["\']', text), "inline style attribute forbidden"
    for forbidden in ("/Users/", "/home/", "undefined</", "NaN</", "校运会"):
        assert forbidden not in text, f"forbidden string: {forbidden}"
    assert "7 镜，" not in text, "shot count must be dynamic, not hardcoded 7"
    for required in (
        "direct-voice:", "direct.form.show", "direct.form.save",
        "另一个页面也改过", "用这边的", "用那边的", "那边那一份没读到",
        "配音要重新选一次", "配音还没传上去", "再传一次",
        "策划台又交了一版", "用新的", "换回来",
        "现在写的还没存", "没读到，正在再试",
        "配方和配乐没读到", "风格列表没读到", "策划台分镜没读到",
        "歌单没读到，刚才选的那首已先记下",
        "你还有一份没用上的草稿", "换成这一版的分镜",
        "用你的 Claude 额度，不另外扣钱",
        "写一句再试", "直接再试", "jobs.stop", "jobs.resume",
        "字幕、景别、音效", "KEEPALIVE_MAX_BYTES",
    ):
        assert required in text, f"missing required contract string: {required}"
    for cls in re.findall(r'class="([^"]+)"', text):
        for token in cls.split():
            if "${" in token:
                continue
            assert token not in FORBIDDEN_BARE_CLASSES, f"bare legacy class forbidden: {token}"


def test_direct_form_field_contract_against_real_server(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    media_root.mkdir()
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    model = _CountingFakeModel()
    with _start_server(tmp_path / "state", model, _FakeMedia()) as srv:
        proj = srv["store"].create_project(title="平均速度别再直接除", local_workspace=str(media_root))
        st0, b0 = _http_desk(srv["port"], srv["cookie_name"], srv["cookie_value"], "direct.form.show", {"projectId": proj["id"]})
        assert st0 == 200 and set(b0["data"].keys()) == {"form", "savedAt", "version"}
        sample_form = {
            "kind": "talk",
            "shots": [{"dialogue": "第一镜", "visual": "", "subtitle": "", "camera": "", "audio": ""}],
            "talkShots": [{"dialogue": "第一镜", "visual": "", "subtitle": "", "camera": "", "audio": ""}],
            "promoShots": [{"visual": "宣传第一镜", "text": "卖点", "recipeId": None, "bars": "auto"}],
            "product": "产品一句话",
            "style": "浅底图解",
            "recipe": None,
            "bars": None,
            "trackId": None,
            "startBar": 1,
            "focus": {"screen": "direct", "shotId": "01", "field": "dialogue"},
            "voice": {"name": "a.wav", "seconds": 3.5},
            "cursor": {"rowIndex": 0, "field": "dialogue", "start": 2, "end": 2},
            "styleState": {"mode": "base", "base": None, "adjust": "", "text": "", "revise": "", "draft": None, "accepted": False},
            "handoff": None,
            "handoffBackup": None,
            "measured": False,
        }
        st1, b1 = _http_desk(srv["port"], srv["cookie_name"], srv["cookie_value"], "direct.form.save", {
            "projectId": proj["id"], "form": sample_form, "baseVersion": 0,
        })
        assert st1 == 200 and set(b1["data"].keys()) == {"version", "savedAt"} and b1["data"]["version"] == 1
        st2, b2 = _http_desk(srv["port"], srv["cookie_name"], srv["cookie_value"], "direct.form.save", {
            "projectId": proj["id"], "form": sample_form, "baseVersion": 0,
        })
        assert st2 == 409 and b2["error"]["code"] == "form_changed" and b2["current"]["version"] == 1


def test_real_walkthrough_conflicts_resume_and_captures(tmp_path, monkeypatch):
    node, pw_module, executable = _resolve_playwright()
    media_root = tmp_path / "media"
    media_root.mkdir()
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    for old in EVIDENCE_DIR.glob("*.png"):
        old.unlink()

    track_a = _make_track(media_root, title="城市晚风", freq=440.0, bpm=120, bars=16)
    track_b = _make_track(media_root, title="雨后跑道", freq=660.0, bpm=120, bars=16)

    model = _CountingFakeModel()
    media = _FakeMedia()
    with _start_server(tmp_path / "state", model, media) as srv:
        app = srv["app"]
        gen = app.direct_video.generator

        # Realistic project titles (no internal test names)
        talk_proj = srv["store"].create_project(title="平均速度别再直接除", local_workspace=str(media_root))
        promo_proj = srv["store"].create_project(title="上线检查清单宣传片", local_workspace=str(media_root))
        conflict_proj = srv["store"].create_project(title="平均速度别再直接除", local_workspace=str(media_root))
        writing_proj = srv["store"].create_project(title="平均速度别再直接除", local_workspace=str(media_root))
        failed_proj = srv["store"].create_project(title="平均速度别再直接除", local_workspace=str(media_root))
        resume_proj = srv["store"].create_project(title="平均速度别再直接除", local_workspace=str(media_root))
        empty_proj = srv["store"].create_project(title="平均速度别再直接除", local_workspace=str(media_root))
        voice_miss_proj = srv["store"].create_project(title="平均速度别再直接除", local_workspace=str(media_root))
        voice_retry_proj = srv["store"].create_project(title="平均速度别再直接除", local_workspace=str(media_root))
        r2_proj = srv["store"].create_project(title="平均速度别再直接除", local_workspace=str(media_root))
        s05e_save_proj = srv["store"].create_project(title="平均速度别再直接除", local_workspace=str(media_root))
        s05e_rescript_proj = srv["store"].create_project(title="平均速度别再直接除", local_workspace=str(media_root))
        s05e_retry_new_proj = srv["store"].create_project(title="平均速度别再直接除", local_workspace=str(media_root))

        _http_desk(srv["port"], srv["cookie_name"], srv["cookie_value"], "direct.form.save", {
            "projectId": voice_miss_proj["id"],
            "baseVersion": 0,
            "form": {
                "kind": "talk",
                "shots": [{"dialogue": "第一句台词"}],
                "product": "", "style": "", "recipe": None, "bars": None,
                "trackId": None, "startBar": 1,
                "focus": {"screen": "direct", "shotId": None, "field": None},
                "voice": {"name": "丢掉的配音.wav", "seconds": 12.0},
            },
        })

        # Seed consistent clock timestamps for writing_proj:
        # whole job started 110s ago; shot 1 finished in 36s, shot 2 finished in 39s, shot 3 writing 34s.
        now_dt = datetime.now(timezone.utc)
        job_start_dt = now_dt - timedelta(seconds=110)
        now_iso = now_dt.isoformat().replace("+00:00", "Z")
        w_job = gen.create(writing_proj["id"], {"script": "\n".join(TALK_LINES), "style": "浅底图解"}, background=False)
        w_root = gen.path(writing_proj["id"], w_job["jobId"])
        w_raw = gen.read(writing_proj["id"], w_job["jobId"])
        w_raw["createdAt"] = job_start_dt.isoformat().replace("+00:00", "Z")
        w_raw["design"] = {
            "status": "done",
            **fake_design([{"shotId": f"{i+1:02d}"} for i in range(7)]),
            "palette": {"background": "#10383C", "primary": "#6FD0D8", "accent": "#E8CB8C", "neutral": "#E4EBEB"},
            "source": {"kind": "library", "name": "浅底图解"},
        }
        w_raw["status"] = "writing"
        poster_targets = []
        for idx, s in enumerate(w_raw["shots"]):
            if idx < 2:
                st = job_start_dt + timedelta(seconds=idx * 2)
                en = st + timedelta(seconds=36 + idx * 3)
                s.update(status="rendered", posterRevision=1, writingStartedAt=st.isoformat().replace("+00:00", "Z"), writtenAt=en.isoformat().replace("+00:00", "Z"))
                p = w_root / "posters" / f"{s['shotId']}.jpg"
                p.parent.mkdir(parents=True, exist_ok=True)
                poster_targets.append({"path": str(p), "bg": SHOT_POSTERS[idx][0], "svg": SHOT_POSTERS[idx][1]})
            elif idx == 2:
                s.update(status="writing", attempts=2, writingStartedAt=(now_dt - timedelta(seconds=34)).isoformat().replace("+00:00", "Z"))
            else:
                s.update(status="queued")
        gen.save(w_root, w_raw)

        # Seed failed_proj (shot 3 failed, other 6 rendered with distinct SVG posters)
        f_job = gen.create(failed_proj["id"], {"script": "\n".join(TALK_LINES), "style": "浅底图解"}, background=False)
        f_root = gen.path(failed_proj["id"], f_job["jobId"])
        f_raw = gen.read(failed_proj["id"], f_job["jobId"])
        f_raw["createdAt"] = (now_dt - timedelta(seconds=240)).isoformat().replace("+00:00", "Z")
        f_raw["design"] = {
            "status": "done",
            **fake_design([{"shotId": f"{i+1:02d}"} for i in range(7)]),
            "palette": {"background": "#10383C", "primary": "#6FD0D8", "accent": "#E8CB8C", "neutral": "#E4EBEB"},
            "source": {"kind": "library", "name": "浅底图解"},
        }
        f_raw["status"] = "failed"
        f_raw["failureCode"] = "lint_failed_after_retry"
        for idx, s in enumerate(f_raw["shots"]):
            if idx == 2:
                s.update(status="failed", failureCode="lint_failed_after_retry", attempts=2, checks={"errors": [{"code": "lint", "message": "字号太小"}], "warnings": []})
            else:
                st = now_dt - timedelta(seconds=220 - idx * 10)
                en = st + timedelta(seconds=28 + idx * 2)
                s.update(status="rendered", posterRevision=1, writingStartedAt=st.isoformat().replace("+00:00", "Z"), writtenAt=en.isoformat().replace("+00:00", "Z"))
                p = f_root / "posters" / f"{s['shotId']}.jpg"
                p.parent.mkdir(parents=True, exist_ok=True)
                poster_targets.append({"path": str(p), "bg": SHOT_POSTERS[idx][0], "svg": SHOT_POSTERS[idx][1]})
        gen.save(f_root, f_raw)

        # Seed voice_retry_proj (all 7 shots rendered, narration status = none)
        vr_job = gen.create(voice_retry_proj["id"], {"script": "\n".join(TALK_LINES), "style": "浅底图解"}, background=False)
        vr_root = gen.path(voice_retry_proj["id"], vr_job["jobId"])
        vr_raw = gen.read(voice_retry_proj["id"], vr_job["jobId"])
        vr_raw["createdAt"] = (now_dt - timedelta(seconds=180)).isoformat().replace("+00:00", "Z")
        vr_raw["design"] = {
            "status": "done",
            **fake_design([{"shotId": f"{i+1:02d}"} for i in range(7)]),
            "palette": {"background": "#10383C", "primary": "#6FD0D8", "accent": "#E8CB8C", "neutral": "#E4EBEB"},
            "source": {"kind": "library", "name": "浅底图解"},
        }
        vr_raw["status"] = "ready"
        vr_raw["narration"] = {"status": "none", "durationSeconds": None}
        for idx, s in enumerate(vr_raw["shots"]):
            st = now_dt - timedelta(seconds=160 - idx * 10)
            en = st + timedelta(seconds=22 + idx)
            s.update(status="rendered", posterRevision=1, writingStartedAt=st.isoformat().replace("+00:00", "Z"), writtenAt=en.isoformat().replace("+00:00", "Z"))
            p = vr_root / "posters" / f"{s['shotId']}.jpg"
            p.parent.mkdir(parents=True, exist_ok=True)
            poster_targets.append({"path": str(p), "bg": SHOT_POSTERS[idx][0], "svg": SHOT_POSTERS[idx][1]})
        gen.save(vr_root, vr_raw)

        # Seed s05e_rescript_proj (old job with all shots rendered, narration status = none)
        sr_job = gen.create(s05e_rescript_proj["id"], {"script": "\n".join(TALK_LINES[:2]), "style": "浅底图解"}, background=False)
        sr_root = gen.path(s05e_rescript_proj["id"], sr_job["jobId"])
        sr_raw = gen.read(s05e_rescript_proj["id"], sr_job["jobId"])
        sr_raw["design"] = {
            "status": "done",
            **fake_design([{"shotId": f"{i+1:02d}"} for i in range(2)]),
            "palette": {"background": "#10383C", "primary": "#6FD0D8", "accent": "#E8CB8C", "neutral": "#E4EBEB"},
            "source": {"kind": "library", "name": "浅底图解"},
        }
        sr_raw["status"] = "ready"
        sr_raw["narration"] = {"status": "none", "durationSeconds": None}
        for idx, s in enumerate(sr_raw["shots"]):
            s.update(status="rendered", posterRevision=1, writingStartedAt=now_iso, writtenAt=now_iso)
            p = sr_root / "posters" / f"{s['shotId']}.jpg"
            p.parent.mkdir(parents=True, exist_ok=True)
            poster_targets.append({"path": str(p), "bg": SHOT_POSTERS[idx][0], "svg": SHOT_POSTERS[idx][1]})
        gen.save(sr_root, sr_raw)

        # Seed resume_proj (shots 01 & 02 rendered, shot 03 interrupted, 04 queued)
        r_job = gen.create(resume_proj["id"], {"script": "\n".join(TALK_LINES[:4]), "style": "浅底图解"}, background=False)
        r_root = gen.path(resume_proj["id"], r_job["jobId"])
        r_raw = gen.read(resume_proj["id"], r_job["jobId"])
        r_design = fake_design([{"shotId": f"{i+1:02d}"} for i in range(4)])
        r_raw["design"] = {"status": "done", **r_design, "source": {"kind": "library", "name": "浅底图解"}}
        write_json_atomic(r_root / "design.json", r_design)
        r_raw["status"] = "failed"
        r_raw["failureCode"] = "process_interrupted"
        for idx, s in enumerate(r_raw["shots"]):
            if idx < 2:
                s.update(status="rendered", posterRevision=1, writtenAt=now_iso, writingStartedAt=now_iso)
                p = r_root / "posters" / f"{s['shotId']}.jpg"
                p.parent.mkdir(parents=True, exist_ok=True)
                poster_targets.append({"path": str(p), "bg": SHOT_POSTERS[idx][0], "svg": SHOT_POSTERS[idx][1]})
            elif idx == 2:
                s.update(status="interrupted", failureCode="process_interrupted")
            else:
                s.update(status="queued")
        gen.save(r_root, r_raw)
        ledger_path = Path(app.store.state_dir) / "desk-jobs" / f"{r_job['jobId']}.json"
        if ledger_path.is_file():
            rec = json.loads(ledger_path.read_text(encoding="utf-8"))
            rec["state"] = "failed"
            rec["charged"] = False
            rec["resumable"] = True
            write_json_atomic(ledger_path, rec)

        wav_path = tmp_path / "narration.wav"
        write_bytes_atomic(wav_path, _wav_bytes(3.5, rate=8000, freq=520.0))
        bad_wav_path = tmp_path / "bad_voice.wav"
        write_text_atomic(bad_wav_path, "not-a-wav")
        sb_json_path = tmp_path / "import_sb.json"
        write_json_atomic(sb_json_path, {
            "shots": [
                {"dialogue": "导入第一镜", "visual": "卡片飞入", "subtitle": "第一句", "camera": "推进", "audio": "轻点"},
                {"dialogue": "导入第二镜", "visual": "数字放大", "subtitle": "第二句", "camera": "固定", "audio": "滴"},
            ]
        })
        targets_json = tmp_path / "poster_targets.json"
        write_json_atomic(targets_json, poster_targets)

        script_path = tmp_path / "make_walkthrough.mjs"
        write_text_atomic(script_path, r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
let chromium;
try {
  ({ chromium } = require(process.env.PW_MODULE));
} catch {
  ({ chromium } = await import(pathToFileURL(process.env.PW_MODULE).href));
}

const ORIGIN = process.env.ORIGIN;
const COOKIE_NAME = process.env.COOKIE_NAME;
const COOKIE_VALUE = process.env.COOKIE_VALUE;
const TALK_PID = process.env.TALK_PID;
const PROMO_PID = process.env.PROMO_PID;
const CONFLICT_PID = process.env.CONFLICT_PID;
const WRITING_PID = process.env.WRITING_PID;
const FAILED_PID = process.env.FAILED_PID;
const RESUME_PID = process.env.RESUME_PID;
const EMPTY_PID = process.env.EMPTY_PID;
const VOICE_MISS_PID = process.env.VOICE_MISS_PID;
const VOICE_RETRY_PID = process.env.VOICE_RETRY_PID;
const VOICE_RETRY_JOB_ID = process.env.VOICE_RETRY_JOB_ID;
const R2_PID = process.env.R2_PID;
const S05E_SAVE_PID = process.env.S05E_SAVE_PID;
const S05E_RESCRIPT_PID = process.env.S05E_RESCRIPT_PID;
const S05E_RESCRIPT_OLD_JOB_ID = process.env.S05E_RESCRIPT_OLD_JOB_ID;
const S05E_RETRY_NEW_PID = process.env.S05E_RETRY_NEW_PID;
const TRACK_A_ID = process.env.TRACK_A_ID;
const TRACK_B_ID = process.env.TRACK_B_ID;
const WAV_PATH = process.env.WAV_PATH;
const BAD_WAV_PATH = process.env.BAD_WAV_PATH;
const SB_JSON_PATH = process.env.SB_JSON_PATH;
const TARGETS_JSON = process.env.TARGETS_JSON;
const EVIDENCE_DIR = process.env.EVIDENCE_DIR;
const TALK_TEXT = JSON.parse(process.env.TALK_TEXT);

const heights = {};

async function waitFor(fn, label, timeoutMs = 20000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    if (await fn()) return;
    await new Promise(r => setTimeout(r, 100));
  }
  throw new Error(`Timed out waiting for: ${label}`);
}

function attachLogs(page, tag) {
  page.on('pageerror', e => console.error(`[${tag}:pageerror]`, e.stack || e.message));
  page.on('console', m => { if (m.type() === 'error') console.error(`[${tag}:console]`, m.text()); });
}

async function seedShell(page) {
  await page.evaluate(() => {
    const badge = document.querySelector('#home-count');
    if (badge) { badge.textContent = '3'; badge.hidden = false; }
    const acct = document.querySelector('.acct');
    if (acct) {
      acct.hidden = false;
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

async function capture(page, fname, width, height) {
  await page.setViewportSize({width, height});
  await seedShell(page);
  await page.waitForTimeout(200);
  const totalHeight = await page.evaluate(() => Math.max(document.documentElement.scrollHeight, window.innerHeight));
  heights[fname] = totalHeight;
  await page.setViewportSize({width, height: totalHeight});
  await page.waitForTimeout(150);
  await page.screenshot({path: path.join(EVIDENCE_DIR, fname), fullPage: true});
  await page.setViewportSize({width, height});
}

async function renderDistinctPosters(browser) {
  const targets = JSON.parse(fs.readFileSync(TARGETS_JSON, 'utf-8'));
  const ctx = await browser.newContext({viewport: {width: 270, height: 480}, deviceScaleFactor: 1});
  const page = await ctx.newPage();
  for (const t of targets) {
    await page.setContent(`<!doctype html><html><body style="margin:0;width:270px;height:480px;background:${t.bg};display:grid;place-items:center">${t.svg}</body></html>`);
    await page.screenshot({path: t.path, type: 'jpeg', quality: 88});
  }
  await ctx.close();
}

const launchOpts = {headless: true};
if (process.env.CHROME_EXE) launchOpts.executablePath = process.env.CHROME_EXE;
const browser = await chromium.launch(launchOpts);

try {
  await renderDistinctPosters(browser);

  // 1) Empty state capture
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
    await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: '127.0.0.1', path: '/'}]);
    const page = await ctx.newPage();
    await page.goto(`${ORIGIN}/#view=direct&projectId=${EMPTY_PID}`);
    await waitFor(() => page.locator('[data-design-state="empty"]').isVisible(), 'empty state');
    await capture(page, 'direct-empty-u.png', 1594, 884);
    await capture(page, 'direct-empty-m.png', 390, 844);
    await ctx.close();
  }

  // 2) Talk walkthrough + layout checks + IDB voice + reload + start -> step 3 带配音
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
    await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: '127.0.0.1', path: '/'}]);
    const page = await ctx.newPage();
    attachLogs(page, 'talk');
    await page.goto(`${ORIGIN}/#view=direct&projectId=${TALK_PID}`);
    await waitFor(() => page.locator('[data-state-action]').isVisible(), 'empty write button');
    await page.locator('[data-state-action]').click();
    await waitFor(() => page.locator('[data-empty]').isVisible(), 'storyboard empty textarea');
    await page.locator('[data-empty]').fill(TALK_TEXT.join('\n'));
    await waitFor(() => page.locator('textarea[data-f="dialogue"]').count().then(c => c === 7), '7 storyboard rows');
    assert.match(await page.locator('[data-dm-gen-text]').textContent() || '', /7 镜，.*用你的 Claude 额度，不另外扣钱/);

    // Layout checks on Step 1:
    // a) No duplicate "分镜脚本" heading inside direct-make-head
    assert.doesNotMatch(await page.locator('[data-design-id="direct-make-head"]').textContent() || '', /分镜脚本/);
    // b) Empty notice/conflict layers take 0 height
    const noticeBox = await page.locator('[data-dm-notice]').boundingBox();
    assert.equal(noticeBox == null || noticeBox.height === 0, true, 'empty notice must not take space');
    // c) "还没有画面" placeholder hidden on step 1
    const phVisible = await page.evaluate(() => {
      const el = document.querySelector('.sb-pic.sb-none');
      return el ? getComputedStyle(el).display !== 'none' : false;
    });
    assert.equal(phVisible, false, 'empty image placeholder box must be hidden');

    // Split row 0 -> 8, merge back -> 7
    const row0 = page.locator('textarea[data-row="0"][data-f="dialogue"]');
    await row0.focus();
    await page.evaluate(() => document.querySelector('textarea[data-row="0"][data-f="dialogue"]').setSelectionRange(4, 4));
    await page.keyboard.press('Enter');
    await waitFor(() => page.locator('textarea[data-f="dialogue"]').count().then(c => c === 8), 'split 8');
    const row1 = page.locator('textarea[data-row="1"][data-f="dialogue"]');
    await row1.focus();
    await page.evaluate(() => document.querySelector('textarea[data-row="1"][data-f="dialogue"]').setSelectionRange(0, 0));
    await page.keyboard.press('Backspace');
    await waitFor(() => page.locator('textarea[data-f="dialogue"]').count().then(c => c === 7), 'merge 7');

    // Style card + WAV validation + IDB save
    const libCards = page.locator('[data-style-card]');
    if (await libCards.count() > 0) await libCards.first().click();
    await page.locator('[data-dm-voice-input]').setInputFiles(BAD_WAV_PATH);
    await waitFor(() => page.locator('.dr-m-voice-warn').isVisible(), 'bad wav rejected');
    await page.locator('[data-dm-voice-input]').setInputFiles(WAV_PATH);
    await waitFor(() => page.locator('[data-dm-voice-card]').textContent().then(t => /narration\.wav/.test(t || '')), 'voice shown');

    // Captures + mobile layout checks (full-width start button, collapsed extras toggle, no overflow)
    await capture(page, 'direct-talk-u.png', 1594, 884);
    await capture(page, 'direct-talk-m.png', 390, 844);
    await page.setViewportSize({width: 390, height: 844});
    const talkOverflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    assert.equal(talkOverflow, false, 'mobile talk must not horizontally scroll');
    assert.equal(await page.locator('[data-dm-toggle-extra="0"]').isVisible(), true, 'mobile collapses empty subtitle/camera/audio');
    const startBtnW = await page.locator('[data-dm-start]').evaluate(el => el.getBoundingClientRect().width);
    assert.ok(startBtnW > 300, `mobile start button must be full-width, got ${startBtnW}`);
    await page.setViewportSize({width: 1594, height: 884});
    await page.locator('[data-dm-style-slot]').scrollIntoViewIfNeeded();
    await capture(page, 'direct-style-u.png', 1594, 884);
    await capture(page, 'direct-style-m.png', 390, 844);

    // Reload -> rows & voice restored
    await page.waitForTimeout(1300);
    await page.reload();
    await waitFor(() => page.locator('[data-state-action]').isVisible(), 'empty write after reload');
    await page.locator('[data-state-action]').click();
    await waitFor(() => page.locator('textarea[data-f="dialogue"]').count().then(c => c === 7), '7 rows restored');
    await waitFor(() => page.locator('[data-dm-voice-card]').textContent().then(t => /narration\.wav/.test(t || '')), 'voice restored');

    // Start writing -> approve 428 -> finishes -> IDB deleted -> step 3 带配音
    await page.locator('[data-dm-start]').click();
    await waitFor(() => Promise.all([
      page.locator('[data-start]').isVisible().catch(() => false),
      page.locator('[data-design-id="direct-write-head"]').isVisible().catch(() => false),
    ]).then(([a, b]) => a || b), 'approval dialog or step 2');
    if (await page.locator('[data-start]').isVisible().catch(() => false)) {
      await page.locator('[data-start]').click();
    }
    await waitFor(() => page.locator('[data-design-id="direct-write-head"]').isVisible(), 'step 2 visible');
    await waitFor(() => page.locator('[data-dm-go-output]').isVisible(), 'all 7 shots done', 25000);
    // When idle, progress note must NOT say 三镜同时写
    assert.doesNotMatch(await page.locator('[data-dm-elapsed]').textContent() || '', /三镜同时写/);
    const idbAfter = await page.evaluate(async pid => {
      const db = await new Promise((res, rej) => { const r = indexedDB.open('production-desk-direct', 1); r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
      const rec = await new Promise((res, rej) => { const r = db.transaction('voices', 'readonly').objectStore('voices').get(`direct-voice:${pid}`); r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
      db.close();
      return rec ?? null;
    }, TALK_PID);
    assert.equal(idbAfter, null, 'IDB voice deleted after successful upload');
    await page.locator('[data-dm-go-output]').click();
    await waitFor(() => page.locator('[data-dr-compose]').isVisible(), 'step 3 compose');
    await page.locator('[data-dr-compose]').click();
    await page.waitForTimeout(300);
    if (await page.locator('[data-start]').isVisible().catch(() => false)) await page.locator('[data-start]').click();
    await waitFor(() => page.locator('[data-dr-step="3"]').textContent().then(t => /带配音/.test(t || '')), 'step 3 带配音', 25000);

    // Import storyboard JSON
    await page.goto(`${ORIGIN}/#view=direct&projectId=${EMPTY_PID}`);
    await waitFor(() => page.locator('[data-state-action]').isVisible(), 'empty write btn');
    await page.locator('[data-state-action]').click();
    await page.locator('[data-dm-import-input]').setInputFiles(SB_JSON_PATH);
    await waitFor(() => page.locator('textarea[data-f="dialogue"]').count().then(c => c === 2), 'imported 2 rows');
    await ctx.close();
  }

  // 3) Missing IDB voice warning
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
    await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: '127.0.0.1', path: '/'}]);
    const page = await ctx.newPage();
    await page.goto(`${ORIGIN}/#view=direct&projectId=${VOICE_MISS_PID}`);
    await waitFor(() => page.locator('[data-state-action]').isVisible(), 'empty btn');
    await page.locator('[data-state-action]').click();
    await waitFor(() => page.locator('.dr-m-voice-warn').textContent().then(t => /配音要重新选一次/.test(t || '')), 'missing voice warning');
    await ctx.close();
  }

  // 4) Promo mode + music library cursor preservation + cancel + captures + R2 #3 keep both talk & promo drafts
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
    await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: '127.0.0.1', path: '/'}]);
    const page = await ctx.newPage();
    attachLogs(page, 'promo');
    await page.goto(`${ORIGIN}/#view=direct&projectId=${PROMO_PID}`);
    await waitFor(() => page.locator('[data-state-action]').isVisible(), 'promo empty btn');
    await page.locator('[data-state-action]').click();
    await waitFor(() => page.locator('[data-empty]').isVisible(), 'talk textarea');
    await page.locator('[data-empty]').fill('留住的口播第一句');
    await waitFor(() => page.locator('textarea[data-f="dialogue"]').count().then(c => c === 1), '1 talk row');

    await page.locator('[data-kind="promo"]').click();
    await waitFor(() => page.locator('[data-design-id="DV-PROMO"] [data-empty]').isVisible(), 'promo empty textarea');
    await page.locator('[data-design-id="DV-PROMO"] [data-empty]').fill('第一镜开场\n第二镜亮点\n第三镜总结');
    await waitFor(() => page.locator('tr[data-index]').count().then(c => c === 3), '3 promo rows');
    await page.locator(`[data-track="${TRACK_A_ID}"]`).click();
    await waitFor(() => page.locator(`[data-track="${TRACK_A_ID}"][aria-checked="true"]`).count().then(c => c === 1), 'track A selected');

    await capture(page, 'direct-promo-u.png', 1594, 884);
    await capture(page, 'direct-promo-m.png', 390, 844);

    // Edit shot 3 subtitle halfway, go to music library, pick Track B, check cursor & text & track
    const sub3 = page.locator('tr[data-index="2"] [data-field="text"]');
    await sub3.fill('改到一半');
    await page.evaluate(() => {
      const el = document.querySelector('tr[data-index="2"] [data-field="text"]');
      el.focus();
      el.setSelectionRange(2, 2);
    });
    await page.locator('[data-dm-go-music]').click();
    await waitFor(() => page.evaluate(() => location.hash.includes('view=music')), 'music lib');
    await page.locator(`[data-use-track="${TRACK_B_ID}"]`).first().waitFor({state: 'visible', timeout: 8000});
    await page.locator(`[data-use-track="${TRACK_B_ID}"]`).first().click();
    await waitFor(() => page.evaluate(() => location.hash.includes('view=direct')), 'back to direct');
    await waitFor(() => page.locator('tr[data-index="2"] [data-field="text"]').isVisible(), 'promo row 3 restored');
    assert.equal(await page.locator('tr[data-index="2"] [data-field="text"]').inputValue(), '改到一半');
    await waitFor(() => page.locator(`[data-track="${TRACK_B_ID}"][aria-checked="true"]`).count().then(c => c === 1), 'track B selected');
    const activeInfo = await page.evaluate(() => ({
      field: document.activeElement?.getAttribute('data-field'),
      row: document.activeElement?.closest('tr[data-index]')?.getAttribute('data-index'),
      pos: document.activeElement?.selectionStart,
    }));
    assert.deepEqual(activeInfo, {field: 'text', row: '2', pos: 2});

    // R2 #3: Reload and switch back to talk -> talk row must still be there!
    await page.reload();
    await waitFor(() => page.locator('[data-state-action]').isVisible(), 'promo reload empty btn');
    await page.locator('[data-state-action]').click();
    await waitFor(() => page.locator('tr[data-index]').count().then(c => c === 3), 'promo 3 rows survived reload');
    await page.locator('[data-kind="talk"]').click();
    await waitFor(() => page.locator('textarea[data-row="0"][data-f="dialogue"]').inputValue().then(v => v === '留住的口播第一句'), 'talk draft preserved across promo switch');

    // Cancel music picker leaves Track B intact
    await page.locator('[data-kind="promo"]').click();
    await waitFor(() => page.locator('[data-dm-go-music]').isVisible(), 'promo music button');
    await page.locator('[data-dm-go-music]').click();
    await waitFor(() => page.evaluate(() => location.hash.includes('view=music')), 'music lib cancel');
    await page.locator('[data-cancel-pick]').click();
    await waitFor(() => page.evaluate(() => location.hash.includes('view=direct')), 'back from cancel');
    await waitFor(() => page.locator(`[data-track="${TRACK_B_ID}"][aria-checked="true"]`).count().then(c => c === 1), 'track B kept after cancel');
    await ctx.close();
  }

  // 5) Two-page 409 conflict + capture direct-conflict-{u,m}.png + R2 #4 unreadable server copy
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
    await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: '127.0.0.1', path: '/'}]);
    const pageA = await ctx.newPage();
    const pageB = await ctx.newPage();
    attachLogs(pageA, 'conflictA');
    attachLogs(pageB, 'conflictB');
    await pageA.goto(`${ORIGIN}/#view=direct&projectId=${CONFLICT_PID}`);
    await pageB.goto(`${ORIGIN}/#view=direct&projectId=${CONFLICT_PID}`);
    await waitFor(() => pageA.locator('[data-state-action]').isVisible(), 'A empty');
    await waitFor(() => pageB.locator('[data-state-action]').isVisible(), 'B empty');
    await pageA.locator('[data-state-action]').click();
    await pageB.locator('[data-state-action]').click();
    await waitFor(() => pageA.locator('[data-empty]').isVisible(), 'A editor');
    await waitFor(() => pageB.locator('[data-empty]').isVisible(), 'B editor');

    await pageA.locator('[data-empty]').fill('甲页面写的台词');
    await pageA.waitForTimeout(1400);

    // First test R2 #4: make follow-up direct.form.show return 503 when B hits 409
    let failShow = true;
    await pageB.route('**/api/desk/run/direct.form.show', route => {
      if (failShow) return route.fulfill({status: 503, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'form_unreadable', message: '草稿读不到'}})});
      return route.continue();
    });
    await pageB.locator('[data-empty]').fill('乙页面写的台词');
    await waitFor(() => pageB.locator('[data-dm-conflict-box]').isVisible(), 'B 409 conflict box', 8000);
    assert.match(await pageB.locator('[data-dm-conflict-box]').textContent() || '', /那边那一份没读到/);
    assert.equal(await pageB.locator('[data-dm-use-theirs]').isDisabled(), true, 'use-theirs disabled when unread');
    assert.equal(await pageB.locator('[data-dm-use-mine]').isDisabled(), true, 'use-mine disabled when unread');

    failShow = false;
    await pageB.locator('[data-dm-conflict-reread]').click();
    await waitFor(() => pageB.locator('[data-dm-use-theirs]').isDisabled().then(d => d === false), 'conflict reread succeeded');
    const conflictText = await pageB.locator('[data-dm-conflict-box]').textContent() || '';
    assert.match(conflictText, /甲页面写的台词/);
    assert.match(conflictText, /乙页面写的台词/);
    await capture(pageB, 'direct-conflict-u.png', 1594, 884);
    await capture(pageB, 'direct-conflict-m.png', 390, 844);
    await pageB.locator('[data-dm-use-theirs]').click();
    await waitFor(() => pageB.locator('textarea[data-row="0"][data-f="dialogue"]').inputValue().then(v => v === '甲页面写的台词'), 'adopted theirs');
    await ctx.close();
  }

  // 6) Writing shot 3 (swatches colored, 1-row 7 cards on pc, compact row on mobile, single 三镜同时写)
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
    await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: '127.0.0.1', path: '/'}]);
    const page = await ctx.newPage();
    attachLogs(page, 'writing');
    await page.goto(`${ORIGIN}/#view=direct&projectId=${WRITING_PID}`);
    await waitFor(() => page.locator('[data-design-id="direct-write-head"]').isVisible(), 'step 2 writing auto-opened');
    await waitFor(() => page.locator('.dr-m-shot').count().then(c => c === 7), '7 writing shot cards');
    // Wait briefly so any background refresh settles before measuring.
    await page.waitForTimeout(200);
    assert.match(await page.locator('[data-design-id="direct-write-head"]').textContent() || '', /正在写第 3 镜/);
    assert.match(await page.locator('[data-design-id="direct-write-shots"]').textContent() || '', /自动重写过/);
    // R2 layout #6: swatches actually colored (not transparent/white empty!)
    const swatchBg = await page.evaluate(() => getComputedStyle(document.querySelector('.dr-m-design-inner .dv-sw i')).backgroundColor);
    assert.notEqual(swatchBg, 'rgba(0, 0, 0, 0)', `swatch color must be rendered, got ${swatchBg}`);
    // R2 layout #7: "三镜同时写" only ONCE (progress bar only, not head)
    const writingBodyText = await page.locator('[data-dr-make]').textContent() || '';
    assert.equal((writingBodyText.match(/三镜同时写/g) || []).length, 1, '三镜同时写 must appear only once while writing');
    // R2 layout #1: all 7 vertical shot cards fit on 1 row at 1594px!
    const topSet = await page.evaluate(() => [...document.querySelectorAll('.dr-m-shot')].map(el => Math.round(el.getBoundingClientRect().top)));
    assert.equal(topSet.length, 7, `expected 7 cards, got ${topSet.length}`);
    assert.equal(new Set(topSet).size, 1, `expected all 7 cards in 1 row at 1594px, tops=${JSON.stringify(topSet)}`);
    await capture(page, 'direct-writing-u.png', 1594, 884);
    await capture(page, 'direct-writing-m.png', 390, 844);
    await ctx.close();
  }

  // 7) Failed shot 3 captures & retry buttons
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
    await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: '127.0.0.1', path: '/'}]);
    const page = await ctx.newPage();
    attachLogs(page, 'failed');
    await page.goto(`${ORIGIN}/#view=direct&projectId=${FAILED_PID}`);
    await waitFor(() => page.locator('[data-dr-step="2"]').isVisible(), 'failed loaded');
    await page.locator('[data-dr-step="2"]').click();
    await waitFor(() => page.locator('[data-dm-open-retry="03"]').isVisible(), 'failed retry buttons');
    const padCheck = await page.evaluate(() => {
      const card = document.querySelector('[data-dm-shot="03"]');
      const acts = card?.querySelector('.dr-m-shot-acts');
      const btns = [...(acts?.querySelectorAll('button') || [])];
      if (!card || btns.length < 2) return null;
      const cr = card.getBoundingClientRect();
      const first = btns[0].getBoundingClientRect();
      const last = btns[btns.length - 1].getBoundingClientRect();
      return {
        left: first.left - cr.left,
        right: cr.right - last.right,
        bottom: cr.bottom - Math.max(...btns.map(b => b.getBoundingClientRect().bottom)),
      };
    });
    assert.ok(padCheck, 'shot 03 retry buttons missing');
    assert.ok(padCheck.left >= 10, `desktop retry buttons left inset must be >=10, got ${padCheck.left}`);
    assert.ok(padCheck.right >= 10, `desktop retry buttons right inset must be >=10, got ${padCheck.right}`);
    assert.ok(padCheck.bottom >= 10, `desktop retry buttons bottom inset must be >=10, got ${padCheck.bottom}`);
    await capture(page, 'direct-failed-u.png', 1594, 884);
    await capture(page, 'direct-failed-m.png', 390, 844);
    await ctx.close();
  }

  // 8) R2 #6 voice retry banner when returning with job (no narration) + blob still in IndexedDB
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
    await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: '127.0.0.1', path: '/'}]);
    const page = await ctx.newPage();
    attachLogs(page, 'voiceRetry');
    await page.goto(`${ORIGIN}/#view=direct&projectId=${VOICE_RETRY_PID}`);
    const wavBytes = [...fs.readFileSync(WAV_PATH)];
    await page.evaluate(async ({pid, bytes, jobId}) => {
      const db = await new Promise((res, rej) => {
        const req = indexedDB.open('production-desk-direct', 1);
        req.onupgradeneeded = () => req.result.createObjectStore('voices');
        req.onsuccess = () => res(req.result);
        req.onerror = () => rej(req.error);
      });
      await new Promise((res, rej) => {
        const tx = db.transaction('voices', 'readwrite');
        tx.objectStore('voices').put({blob: new Blob([new Uint8Array(bytes)], {type: 'audio/wav'}), name: 'narration.wav', seconds: 3.5, savedAt: new Date().toISOString(), jobId: jobId}, `direct-voice:${pid}`);
        tx.oncomplete = () => res();
        tx.onerror = () => rej(tx.error);
      });
      db.close();
    }, {pid: VOICE_RETRY_PID, bytes: wavBytes, jobId: VOICE_RETRY_JOB_ID});
    await page.locator('[data-dr-step="2"]').click();
    await waitFor(() => page.locator('[data-dm-voice-retry-banner]').isVisible(), 'voice retry banner');
    assert.match(await page.locator('[data-dm-voice-retry-banner]').textContent() || '', /配音还没传上去/);
    const retryBtnCls = await page.locator('[data-dm-voice-retry]').getAttribute('class') || '';
    assert.match(retryBtnCls, /\bpri\b/, 'voice retry button should be primary');
    const goOutClsWithBanner = await page.locator('[data-dm-go-output]').getAttribute('class') || '';
    assert.doesNotMatch(goOutClsWithBanner, /\bpri\b/, '去看成片 must NOT be primary while voice retry banner is shown');
    await capture(page, 'direct-voice-retry-u.png', 1594, 884);
    await capture(page, 'direct-voice-retry-m.png', 390, 844);
    await page.locator('[data-dm-voice-retry]').click();
    await waitFor(() => page.locator('[data-dm-voice-retry-banner]').count().then(c => c === 0), 'voice retry cleared banner', 15000);
    await waitFor(() => page.locator('[data-dm-go-output]').getAttribute('class').then(c => /\bpri\b/.test(c || '')), '去看成片 restored as primary after retry', 5000);
    await ctx.close();
  }

  // 9) Interrupted at shot 3 -> resume -> shots 01 & 02 untouched
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
    await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: '127.0.0.1', path: '/'}]);
    const page = await ctx.newPage();
    attachLogs(page, 'resume');
    await page.goto(`${ORIGIN}/#view=direct&projectId=${RESUME_PID}`);
    await waitFor(() => page.locator('[data-dr-step="2"]').isVisible(), 'resume loaded');
    await page.locator('[data-dr-step="2"]').click();
    await waitFor(() => page.locator('[data-dm-resume]').isVisible(), 'resume btn');
    assert.match(await page.locator('[data-design-id="direct-write-head"]').textContent() || '', /写到第 3 镜断了/);
    await page.locator('[data-dm-resume]').click();
    await page.waitForTimeout(300);
    if (await page.locator('[data-start]').isVisible().catch(() => false)) await page.locator('[data-start]').click();
    await waitFor(() => page.locator('[data-dm-go-output]').isVisible(), 'resumed job finished', 25000);
    await ctx.close();
  }

  // 10) R2 logic tests: #1 pending save on leave, #2 zero-edit no save/no conflict, #5 read-error retry, #7 read errors, #8 rescript keeps draft, #9 >60KB disables keepalive
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
    await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: '127.0.0.1', path: '/'}]);
    const page = await ctx.newPage();
    attachLogs(page, 'r2');

    // #2: Two tabs open blank, switch visibility 5 times -> 0 saves!
    let saveCount = 0;
    await page.route('**/api/desk/run/direct.form.save', async route => {
      saveCount += 1;
      await route.continue();
    });
    await page.goto(`${ORIGIN}/#view=direct&projectId=${R2_PID}`);
    await waitFor(() => page.locator('[data-state-action]').isVisible(), 'r2 empty');
    await page.locator('[data-state-action]').click();
    await waitFor(() => page.locator('[data-empty]').isVisible(), 'r2 editor');
    for (let i = 0; i < 5; i++) {
      await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
      await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
    }
    await page.waitForTimeout(300);
    assert.equal(saveCount, 0, `zero edits must trigger 0 saves, got ${saveCount}`);
    await page.unroute('**/api/desk/run/direct.form.save');

    // #1: Hold first save for 1s, type trailing char, navigate away -> trailing char persisted!
    let firstHeld = false;
    await page.route('**/api/desk/run/direct.form.save', async route => {
      if (!firstHeld) {
        firstHeld = true;
        await new Promise(r => setTimeout(r, 1000));
      }
      await route.continue();
    });
    await page.locator('[data-empty]').fill('第一版');
    await page.waitForTimeout(1150); // triggers first save (now in-flight & held 1s)
    await page.locator('textarea[data-row="0"][data-f="dialogue"]').fill('第一版尾字');
    await page.evaluate(() => { location.hash = 'view=projects'; });
    await page.waitForTimeout(1600);
    await page.unroute('**/api/desk/run/direct.form.save');
    await page.goto(`${ORIGIN}/#view=direct&projectId=${R2_PID}`);
    await waitFor(() => page.locator('[data-state-action]').isVisible(), 'r2 reopen');
    await page.locator('[data-state-action]').click();
    await waitFor(async () => {
      const loc = page.locator('textarea[data-row="0"][data-f="dialogue"]');
      if (await loc.count() === 0) return false;
      return (await loc.inputValue()) === '第一版尾字';
    }, 'trailing char saved on leave');

    // #5: Initial direct.form.show fails -> type something -> shows 现在写的还没存 -> retry offers both copies
    let failDraftShow = true;
    await page.route('**/api/desk/run/direct.form.show', route => {
      if (failDraftShow) return route.fulfill({status: 503, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'form_unreadable', message: '草稿读不到'}})});
      return route.continue();
    });
    await page.goto(`${ORIGIN}/#view=direct&projectId=${R2_PID}`);
    await page.waitForTimeout(100);
    await page.reload();
    await waitFor(() => page.locator('[data-state-action]').isVisible(), 'r2 #5 empty');
    await page.locator('[data-state-action]').click();
    await waitFor(() => page.locator('[data-dm-draft-read-error]').isVisible(), 'draft read error shown');
    await page.locator('[data-empty]').fill('没读到时写的新内容');
    await waitFor(() => page.locator('[data-dm-draft-read-error]').textContent().then(t => /现在写的还没存/.test(t || '')), 'unsaved warning');
    failDraftShow = false;
    await page.locator('[data-dm-reload-draft]').click();
    await waitFor(() => page.locator('[data-dm-conflict-box]').isVisible(), 'retry offered both copies');
    assert.match(await page.locator('[data-dm-conflict-box]').textContent() || '', /第一版尾字/);
    assert.match(await page.locator('[data-dm-conflict-box]').textContent() || '', /没读到时写的新内容/);
    await page.unroute('**/api/desk/run/direct.form.show');

    // #7: Styles & handoff read failure show explicit banners
    await page.route('**/api/direct/styles', route => route.fulfill({status: 503, body: ''}));
    await page.route('**/direct/handoff', route => route.fulfill({status: 503, body: ''}));
    await page.reload();
    await waitFor(() => page.locator('[data-state-action]').isVisible(), 'r2 #7 empty');
    await page.locator('[data-state-action]').click();
    await waitFor(() => page.locator('[data-dm-styles-error]').isVisible(), 'styles load error banner');
    await waitFor(() => page.locator('[data-dm-handoff-error]').isVisible(), 'handoff load error banner');
    await page.unroute('**/api/direct/styles');
    await page.unroute('**/direct/handoff');

    // #8: On FAILED_PID (has 7 shots), with different draft saved on R2? Test on FAILED_PID directly:
    await page.goto(`${ORIGIN}/#view=direct&projectId=${FAILED_PID}`);
    await waitFor(() => page.locator('[data-dr-step="1"]').isVisible(), 'failed step 1');
    await page.locator('[data-dr-step="1"]').click();
    await waitFor(() => page.locator('[data-empty]').isVisible(), 'failed draft empty');
    await page.locator('[data-empty]').fill('还没用上的新草稿');
    await page.waitForTimeout(1200);
    await page.locator('[data-dr-step="2"]').click();
    await waitFor(() => page.locator('[data-dm-rescript]').isVisible(), 'rescript button');
    await page.locator('[data-dm-rescript]').click();
    await waitFor(() => page.locator('[data-dm-rescript-offer]').isVisible(), 'rescript keeps draft offer');
    assert.equal(await page.locator('textarea[data-row="0"][data-f="dialogue"]').inputValue(), '还没用上的新草稿');

    // #9: >60KB form disables keepalive on SPA switch
    const bigText = '字'.repeat(22000); // ~66KB UTF-8
    await page.locator('textarea[data-row="0"][data-f="dialogue"]').fill(bigText);
    const keepaliveSeen = [];
    await page.evaluate(() => {
      const orig = window.fetch;
      window.__keepalives = [];
      window.fetch = (url, init) => {
        if (String(url).includes('direct.form.save')) window.__keepalives.push(Boolean(init?.keepalive));
        return orig(url, init);
      };
    });
    await page.evaluate(() => { location.hash = 'view=projects'; });
    await page.waitForTimeout(600);
    const ks = await page.evaluate(() => window.__keepalives || []);
    assert.equal(ks.includes(true), false, `>60KB form must not use keepalive, got ${JSON.stringify(ks)}`);
    void keepaliveSeen;
    await ctx.close();
  }

  // 11) S05e regressions:
  // 11a) 66KB form edit + visibilitychange <1s -> wait 2s -> server has the char (normal request);
  //      pagehide does NOT cancel pending saveTimer.
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
    await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: '127.0.0.1', path: '/'}]);
    const page = await ctx.newPage();
    attachLogs(page, 's05e-save');
    await page.goto(`${ORIGIN}/#view=direct&projectId=${S05E_SAVE_PID}`);
    await waitFor(() => page.locator('[data-state-action]').isVisible(), 's05e-save empty');
    await page.locator('[data-state-action]').click();
    await waitFor(() => page.locator('[data-empty]').isVisible(), 's05e-save editor');
    const base66k = '字'.repeat(22000); // ~66KB UTF-8
    await page.locator('[data-empty]').fill(base66k);
    await page.waitForTimeout(1300); // baseline saved
    await page.evaluate(() => {
      const orig = window.fetch;
      window.__s05eKeepalives = [];
      window.fetch = (url, init) => {
        if (String(url).includes('direct.form.save')) window.__s05eKeepalives.push(Boolean(init?.keepalive));
        return orig(url, init);
      };
    });
    const ta = page.locator('textarea[data-row="0"][data-f="dialogue"]');
    await ta.fill(base66k + '尾');
    await page.waitForTimeout(150); // <1s debounce
    await page.evaluate(() => {
      Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => 'hidden'});
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await page.waitForTimeout(2000);
    const visKeepalives = await page.evaluate(() => window.__s05eKeepalives || []);
    assert.ok(visKeepalives.length >= 1, `visibilitychange on 66KB form must send save request, got ${JSON.stringify(visKeepalives)}`);
    assert.equal(visKeepalives.includes(true), false, `66KB visibilitychange save must not use keepalive, got ${JSON.stringify(visKeepalives)}`);
    const showForm = pid => page.evaluate(async p => {
      const boot = await (await fetch('/api/bootstrap')).json();
      const key = `s05e-show-${Date.now()}-${Math.random()}`;
      const r = await fetch('/api/desk/run/direct.form.show', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-Content-OS-CSRF': boot.csrfToken,
          'Idempotency-Key': key,
        },
        body: JSON.stringify({projectId: p, key}),
      });
      return r.json();
    }, pid);
    const savedAfterVis = await showForm(S05E_SAVE_PID);
    const visText = savedAfterVis?.data?.form?.shots?.[0]?.dialogue || '';
    assert.equal(visText.length, 22001, `expected 22001 chars after visibilitychange, got ${visText.length}`);
    assert.equal(visText.endsWith('尾'), true, 'server must have trailing char after visibilitychange');

    // Now verify pagehide on 66KB dirty form does NOT cancel pending saveTimer
    await page.evaluate(() => {
      Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => 'visible'});
    });
    await ta.fill(base66k + '尾归');
    await page.waitForTimeout(100);
    await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
    await page.waitForTimeout(1500);
    const savedAfterHide = await showForm(S05E_SAVE_PID);
    const hideText = savedAfterHide?.data?.form?.shots?.[0]?.dialogue || '';
    assert.equal(hideText.length, 22002, `expected 22002 chars after pagehide timer resumes, got ${hideText.length}`);
    assert.equal(hideText.endsWith('归'), true, 'pagehide must keep saveTimer so trailing edit saves');
    await ctx.close();
  }

  // 11b) Old job without narration -> 改分镜 -> pick new WAV -> NO retry banner ->
  //      回到当前任务 still NO retry banner -> 改分镜 -> 开始写画面 -> old job untouched, new job has WAV.
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
    await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: '127.0.0.1', path: '/'}]);
    const page = await ctx.newPage();
    attachLogs(page, 's05e-rescript');
    await page.goto(`${ORIGIN}/#view=direct&projectId=${S05E_RESCRIPT_PID}`);
    await waitFor(() => page.locator('[data-dr-step="2"]').isVisible(), 's05e-rescript step 2');
    await page.locator('[data-dr-step="2"]').click();
    await waitFor(() => page.locator('[data-dm-rescript]').isVisible(), 's05e-rescript btn');
    await page.locator('[data-dm-rescript]').click();
    await waitFor(() => page.locator('[data-dm-voice-input]').count().then(c => c === 1), 's05e-rescript voice input');
    await page.locator('[data-dm-voice-input]').setInputFiles(WAV_PATH);
    await waitFor(() => page.locator('[data-dm-voice-card]').textContent().then(t => /narration\.wav/.test(t || '')), 's05e-rescript voice picked');
    assert.equal(await page.locator('[data-dm-voice-retry-banner]').count(), 0, 'editingNew must NOT show voice retry banner');

    // Switch back to old job without starting -> still no retry banner (voice record has no jobId)
    await page.locator('[data-dm-back-job]').click();
    await page.waitForTimeout(300);
    if (await page.locator('[data-dr-step="2"]').isVisible().catch(() => false)) {
      await page.locator('[data-dr-step="2"]').click();
    }
    await waitFor(() => page.locator('[data-dm-rescript]').isVisible(), 's05e-rescript back to old job');
    assert.equal(await page.locator('[data-dm-voice-retry-banner]').count(), 0, 'unsubmitted voice must NOT show retry banner on old job');

    await page.locator('[data-dm-rescript]').click();
    await waitFor(() => page.locator('[data-dm-start]').isVisible(), 's05e-rescript start visible');
    const libCards = page.locator('[data-style-card]');
    if (await libCards.count() > 0) await libCards.first().click();
    await page.locator('[data-dm-start]').click();
    await waitFor(() => Promise.all([
      page.locator('[data-start]').isVisible().catch(() => false),
      page.locator('[data-design-id="direct-write-head"]').isVisible().catch(() => false),
    ]).then(([a, b]) => a || b), 's05e-rescript approval or step 2');
    if (await page.locator('[data-start]').isVisible().catch(() => false)) {
      await page.locator('[data-start]').click();
    }
    await waitFor(async () => {
      const data = await page.evaluate(async pid => {
        const r = await fetch(`/api/projects/${encodeURIComponent(pid)}/direct/jobs/latest`);
        return r.json();
      }, S05E_RESCRIPT_PID);
      const j = data?.job;
      return Boolean(j && j.jobId !== S05E_RESCRIPT_OLD_JOB_ID && ['ready', 'aligning'].includes(j.narration?.status));
    }, 'new job created with WAV narration', 20000);
    const oldJobData = await page.evaluate(async ({pid, jid}) => {
      const r = await fetch(`/api/projects/${encodeURIComponent(pid)}/direct/jobs/${encodeURIComponent(jid)}`);
      return r.json();
    }, {pid: S05E_RESCRIPT_PID, jid: S05E_RESCRIPT_OLD_JOB_ID});
    assert.equal(oldJobData?.job?.narration?.status, 'none', 'old job must remain without narration');
    await ctx.close();
  }

  // 11c) Create job, narration upload fails -> IDB stores jobId -> reopen page -> banner persists -> retry uploads to THAT job.
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2});
    await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, domain: '127.0.0.1', path: '/'}]);
    const page = await ctx.newPage();
    attachLogs(page, 's05e-retry-new');
    await page.goto(`${ORIGIN}/#view=direct&projectId=${S05E_RETRY_NEW_PID}`);
    await waitFor(() => page.locator('[data-state-action]').isVisible(), 's05e-retry-new empty');
    await page.locator('[data-state-action]').click();
    await waitFor(() => page.locator('[data-empty]').isVisible(), 's05e-retry-new editor');
    await page.locator('[data-empty]').fill('测试配音重传失败');
    const libCards = page.locator('[data-style-card]');
    if (await libCards.count() > 0) await libCards.first().click();
    await page.locator('[data-dm-voice-input]').setInputFiles(WAV_PATH);
    await waitFor(() => page.locator('[data-dm-voice-card]').textContent().then(t => /narration\.wav/.test(t || '')), 's05e-retry-new voice picked');

    await page.route('**/narration', route => route.fulfill({status: 503, contentType: 'application/json', body: JSON.stringify({error: {code: 'narration_unavailable', message: '暂不可用'}})}));
    await page.locator('[data-dm-start]').click();
    await waitFor(() => Promise.all([
      page.locator('[data-start]').isVisible().catch(() => false),
      page.locator('[data-design-id="direct-write-head"]').isVisible().catch(() => false),
    ]).then(([a, b]) => a || b), 's05e-retry-new approval or step 2');
    if (await page.locator('[data-start]').isVisible().catch(() => false)) {
      await page.locator('[data-start]').click();
    }
    await waitFor(() => page.locator('[data-dm-voice-retry-banner]').isVisible(), 's05e-retry-new retry banner after failed upload', 20000);
    const createdJobData = await page.evaluate(async pid => {
      const r = await fetch(`/api/projects/${encodeURIComponent(pid)}/direct/jobs/latest`);
      return r.json();
    }, S05E_RETRY_NEW_PID);
    const createdJobId = createdJobData?.job?.jobId;
    assert.ok(createdJobId, 'created jobId missing');
    const storedJobId = await page.evaluate(async pid => {
      const db = await new Promise((res, rej) => {
        const req = indexedDB.open('production-desk-direct', 1);
        req.onsuccess = () => res(req.result);
        req.onerror = () => rej(req.error);
      });
      const rec = await new Promise((res, rej) => {
        const tx = db.transaction('voices', 'readonly');
        const req = tx.objectStore('voices').get(`direct-voice:${pid}`);
        req.onsuccess = () => res(req.result);
        req.onerror = () => rej(req.error);
      });
      db.close();
      return rec?.jobId || null;
    }, S05E_RETRY_NEW_PID);
    assert.equal(storedJobId, createdJobId, 'IDB voice record must bind created jobId');

    await page.unroute('**/narration');
    await page.close();

    // Reopen fresh tab in same context (simulates reopening browser with persisted IDB)
    const page2 = await ctx.newPage();
    attachLogs(page2, 's05e-retry-reopen');
    await page2.goto(`${ORIGIN}/#view=direct&projectId=${S05E_RETRY_NEW_PID}`);
    await waitFor(() => page2.locator('[data-dr-step="2"]').isVisible(), 's05e-retry-reopen step 2');
    await page2.locator('[data-dr-step="2"]').click();
    await waitFor(() => page2.locator('[data-dm-voice-retry-banner]').isVisible(), 's05e-retry-reopen banner persisted');
    await page2.locator('[data-dm-voice-retry]').click();
    await waitFor(() => page2.locator('[data-dm-voice-retry-banner]').count().then(c => c === 0), 's05e-retry-reopen banner cleared', 15000);
    const retriedJobData = await page2.evaluate(async ({pid, jid}) => {
      const r = await fetch(`/api/projects/${encodeURIComponent(pid)}/direct/jobs/${encodeURIComponent(jid)}`);
      return r.json();
    }, {pid: S05E_RETRY_NEW_PID, jid: createdJobId});
    assert.ok(['ready', 'aligning'].includes(retriedJobData?.job?.narration?.status), `expected narration uploaded to ${createdJobId}, got ${JSON.stringify(retriedJobData?.job?.narration)}`);
    await ctx.close();
  }

  console.log('CAPTURE_HEIGHTS=' + JSON.stringify(heights));
} finally {
  await browser.close();
}
""")

        env = os.environ.copy()
        env.update({
            "PW_MODULE": pw_module,
            "CHROME_EXE": executable,
            "ORIGIN": srv["origin"],
            "COOKIE_NAME": srv["cookie_name"],
            "COOKIE_VALUE": srv["cookie_value"],
            "TALK_PID": talk_proj["id"],
            "PROMO_PID": promo_proj["id"],
            "CONFLICT_PID": conflict_proj["id"],
            "WRITING_PID": writing_proj["id"],
            "FAILED_PID": failed_proj["id"],
            "RESUME_PID": resume_proj["id"],
            "EMPTY_PID": empty_proj["id"],
            "VOICE_MISS_PID": voice_miss_proj["id"],
            "VOICE_RETRY_PID": voice_retry_proj["id"],
            "VOICE_RETRY_JOB_ID": vr_job["jobId"],
            "R2_PID": r2_proj["id"],
            "S05E_SAVE_PID": s05e_save_proj["id"],
            "S05E_RESCRIPT_PID": s05e_rescript_proj["id"],
            "S05E_RESCRIPT_OLD_JOB_ID": sr_job["jobId"],
            "S05E_RETRY_NEW_PID": s05e_retry_new_proj["id"],
            "TRACK_A_ID": track_a["id"],
            "TRACK_B_ID": track_b["id"],
            "WAV_PATH": str(wav_path),
            "BAD_WAV_PATH": str(bad_wav_path),
            "SB_JSON_PATH": str(sb_json_path),
            "TARGETS_JSON": str(targets_json),
            "EVIDENCE_DIR": str(EVIDENCE_DIR),
            "TALK_TEXT": json.dumps(TALK_LINES, ensure_ascii=False),
        })
        proc = subprocess.run([node, str(script_path)], env=env, capture_output=True, text=True, timeout=240)
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        print(proc.stdout)

        r_after = gen.read(resume_proj["id"], r_job["jobId"])
        assert all(s["status"] == "rendered" for s in r_after["shots"])
        assert r_after["shots"][0]["writtenAt"] == now_iso
        assert r_after["shots"][1]["writtenAt"] == now_iso

        for name in (
            "direct-talk-u.png", "direct-talk-m.png",
            "direct-style-u.png", "direct-style-m.png",
            "direct-promo-u.png", "direct-promo-m.png",
            "direct-writing-u.png", "direct-writing-m.png",
            "direct-failed-u.png", "direct-failed-m.png",
            "direct-empty-u.png", "direct-empty-m.png",
            "direct-voice-retry-u.png", "direct-voice-retry-m.png",
            "direct-conflict-u.png", "direct-conflict-m.png",
        ):
            assert (EVIDENCE_DIR / name).is_file(), f"missing capture: {name}"


def test_direct_step2_concurrent_open_does_not_wipe_retry_buttons(tmp_path, monkeypatch):
    """Clicking step 2 while initial auto-open or a slow form read is in flight must not wipe shot 03 retry buttons."""
    node, pw_module, executable = _resolve_playwright()
    media_root = tmp_path / "media"
    media_root.mkdir()
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    model = _CountingFakeModel()
    media = _FakeMedia()
    with _start_server(tmp_path / "state", model, media) as srv:
        app = srv["app"]
        gen = app.direct_video.generator
        now_dt = datetime.now(timezone.utc)
        failed_proj = srv["store"].create_project(title="并发打开重现", local_workspace=str(media_root))
        f_job = gen.create(failed_proj["id"], {"script": "\n".join(TALK_LINES), "style": "浅底图解"}, background=False)
        f_root = gen.path(failed_proj["id"], f_job["jobId"])
        f_raw = gen.read(failed_proj["id"], f_job["jobId"])
        f_raw["createdAt"] = (now_dt - timedelta(seconds=240)).isoformat().replace("+00:00", "Z")
        f_raw["design"] = {
            "status": "done",
            **fake_design([{"shotId": f"{i+1:02d}"} for i in range(7)]),
            "palette": {"background": "#10383C", "primary": "#6FD0D8", "accent": "#E8CB8C", "neutral": "#E4EBEB"},
            "source": {"kind": "library", "name": "浅底图解"},
        }
        f_raw["status"] = "failed"
        f_raw["failureCode"] = "lint_failed_after_retry"
        for idx, s in enumerate(f_raw["shots"]):
            if idx == 2:
                s.update(status="failed", failureCode="lint_failed_after_retry", attempts=2, checks={"errors": [{"code": "lint", "message": "字号太小"}], "warnings": []})
            else:
                st = now_dt - timedelta(seconds=220 - idx * 10)
                en = st + timedelta(seconds=28 + idx * 2)
                s.update(status="rendered", posterRevision=0, writingStartedAt=st.isoformat().replace("+00:00", "Z"), writtenAt=en.isoformat().replace("+00:00", "Z"))
        gen.save(f_root, f_raw)

        script = r"""
import assert from 'node:assert/strict';
const {chromium} = await import(process.env.PW_MODULE);
const browser = await chromium.launch({executablePath: process.env.CHROME_EXE || undefined, headless: true});
try {
  const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
  await ctx.addCookies([{name: process.env.COOKIE_NAME, value: process.env.COOKIE_VALUE, domain: '127.0.0.1', path: '/'}]);
  const page = await ctx.newPage();

  // Hold the first direct.form.show response so initial openMakeStep(2) is still awaiting while user clicks step 2.
  let formCalls = 0;
  let releaseFirstForm;
  const firstFormHeld = new Promise(resolve => { releaseFirstForm = resolve; });
  let releaseHeldNext;
  let holdNextForm = false;
  const heldNext = new Promise(resolve => { releaseHeldNext = resolve; });

  await page.route('**/api/desk/run/direct.form.show', async route => {
    formCalls += 1;
    if (formCalls === 1) {
      await firstFormHeld;
      await route.continue();
      return;
    }
    if (holdNextForm) {
      await heldNext;
      await route.continue();
      return;
    }
    await route.continue();
  });

  await page.goto(`${process.env.ORIGIN}/#view=direct&projectId=${process.env.FAILED_PID}`);
  await page.waitForSelector('[data-dr-step="2"]', {timeout: 15000});
  await page.locator('[data-dr-step="2"]').click();
  releaseFirstForm();
  await page.locator('[data-dm-open-retry="03"]').waitFor({state: 'visible', timeout: 15000});

  // Now hold any subsequent direct.form.show and click step 2 again: already on step 2, must not tear down retry buttons!
  holdNextForm = true;
  await page.locator('[data-dr-step="2"]').click();
  await page.waitForTimeout(150);
  const check = await page.evaluate(() => {
    const cards = document.querySelectorAll('[data-dm-shot="03"]');
    const btns = cards[0]?.querySelectorAll('.dr-m-shot-acts button') || [];
    return {cardCount: cards.length, btnCount: btns.length};
  });
  releaseHeldNext();
  assert.equal(check.cardCount, 1, `expected exactly 1 shot 03 card, got ${JSON.stringify(check)}`);
  assert.ok(check.btnCount >= 2, `shot 03 retry buttons wiped while step 2 reopened: ${JSON.stringify(check)}`);
  console.log('OK');
} finally {
  await browser.close();
}
"""
        env = os.environ.copy()
        env.update({
            "PW_MODULE": pw_module,
            "CHROME_EXE": executable or "",
            "ORIGIN": srv["origin"],
            "COOKIE_NAME": srv["cookie_name"],
            "COOKIE_VALUE": srv["cookie_value"],
            "FAILED_PID": failed_proj["id"],
        })
        proc = subprocess.run([node, "--input-type=module", "-e", script], env=env, capture_output=True, text=True, timeout=120)
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


def test_direct_step2_mount_throw_shows_notice_and_allows_retry_click(tmp_path, monkeypatch):
    """If direct-make.js mount() throws on first open of step 2, notice appears and clicking step 2 again recovers."""
    node, pw_module, executable = _resolve_playwright()
    media_root = tmp_path / "media"
    media_root.mkdir()
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    model = _CountingFakeModel()
    media = _FakeMedia()
    with _start_server(tmp_path / "state", model, media) as srv:
        app = srv["app"]
        gen = app.direct_video.generator
        now_dt = datetime.now(timezone.utc)
        failed_proj = srv["store"].create_project(title="挂载失败重试", local_workspace=str(media_root))
        f_job = gen.create(failed_proj["id"], {"script": "\n".join(TALK_LINES), "style": "浅底图解"}, background=False)
        f_root = gen.path(failed_proj["id"], f_job["jobId"])
        f_raw = gen.read(failed_proj["id"], f_job["jobId"])
        f_raw["createdAt"] = (now_dt - timedelta(seconds=240)).isoformat().replace("+00:00", "Z")
        f_raw["design"] = {
            "status": "done",
            **fake_design([{"shotId": f"{i+1:02d}"} for i in range(7)]),
            "palette": {"background": "#10383C", "primary": "#6FD0D8", "accent": "#E8CB8C", "neutral": "#E4EBEB"},
            "source": {"kind": "library", "name": "浅底图解"},
        }
        f_raw["status"] = "failed"
        f_raw["failureCode"] = "lint_failed_after_retry"
        for idx, s in enumerate(f_raw["shots"]):
            if idx == 2:
                s.update(status="failed", failureCode="lint_failed_after_retry", attempts=2, checks={"errors": [{"code": "lint", "message": "字号太小"}], "warnings": []})
            else:
                st = now_dt - timedelta(seconds=220 - idx * 10)
                en = st + timedelta(seconds=28 + idx * 2)
                s.update(status="rendered", posterRevision=0, writingStartedAt=st.isoformat().replace("+00:00", "Z"), writtenAt=en.isoformat().replace("+00:00", "Z"))
        gen.save(f_root, f_raw)

        script = r"""
import assert from 'node:assert/strict';
const {chromium} = await import(process.env.PW_MODULE);
const browser = await chromium.launch({executablePath: process.env.CHROME_EXE || undefined, headless: true});
try {
  const ctx = await browser.newContext({viewport: {width: 1594, height: 884}});
  await ctx.addCookies([{name: process.env.COOKIE_NAME, value: process.env.COOKIE_VALUE, domain: '127.0.0.1', path: '/'}]);
  const page = await ctx.newPage();

  await page.addInitScript(() => {
    window.__failNextDirectMakeMount = true;
  });
  await page.route('**/pages/direct-make.js', async route => {
    const resp = await route.fetch();
    const body = await resp.text();
    const patched = body.replace(
      'export async function mount(ctx) {',
      "export async function mount(ctx) { if (window.__failNextDirectMakeMount) { window.__failNextDirectMakeMount = false; throw new Error('injected mount failure'); }",
    );
    assert.notEqual(patched, body, 'failed to instrument direct-make.js mount');
    await route.fulfill({response: resp, body: patched, contentType: 'text/javascript; charset=utf-8'});
  });

  await page.goto(`${process.env.ORIGIN}/#view=direct&projectId=${process.env.FAILED_PID}`);
  await page.waitForSelector('[data-dr-step="2"]', {timeout: 15000});
  await page.waitForFunction(
    () => (document.querySelector('[data-dr-notice]')?.textContent || '').includes('前两步页面没打开'),
    null,
    {timeout: 5000},
  );
  const noticeText = await page.locator('[data-dr-notice]').textContent() || '';
  assert.match(noticeText, /前两步页面没打开/, `missing error notice: ${noticeText}`);
  assert.match(noticeText, /请再试一次/, `missing retry hint: ${noticeText}`);

  // Click step 2 again -> must clear stuck state and mount normally!
  await page.locator('[data-dr-step="2"]').click();
  await page.locator('[data-dm-open-retry="03"]').waitFor({state: 'visible', timeout: 10000});
  const btns = await page.locator('[data-dm-shot="03"] .dr-m-shot-acts button').count();
  assert.ok(btns >= 2, `expected shot 03 retry buttons after retry click, got ${btns}`);
  console.log('OK');
} finally {
  await browser.close();
}
"""
        env = os.environ.copy()
        env.update({
            "PW_MODULE": pw_module,
            "CHROME_EXE": executable or "",
            "ORIGIN": srv["origin"],
            "COOKIE_NAME": srv["cookie_name"],
            "COOKIE_VALUE": srv["cookie_value"],
            "FAILED_PID": failed_proj["id"],
        })
        proc = subprocess.run([node, "--input-type=module", "-e", script], env=env, capture_output=True, text=True, timeout=120)
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"



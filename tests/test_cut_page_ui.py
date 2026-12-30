"""E05c tests for beat-cut screen (cut.js): static contracts, real walkthrough, edge cases, and draft-aligned captures."""
from __future__ import annotations

import base64
import copy
import io
import json
import math
import os
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from _support import SHORT_TAPS_JS, TAP_HEIGHT_JS
from scripts.atomic_write import write_json_atomic
from scripts.media import file_sha256
from studio.desk import cli
from studio.desk.sessions import issue_session
from studio.project_store import ProjectStore
from studio.roughcut import cut_plan
from studio.roughcut.application import RoughcutService
from studio.server import StudioApplication
from tests.test_r226_api import FIXTURE, fake_generated

ROOT = Path(__file__).resolve().parents[1]
PAGE_JS = ROOT / "studio/static/pages/cut.js"
LEGACY_CUT_JS = ROOT / "studio/static/review-cut.js"
SCENE_NAMES_JSON = ROOT / "studio/static/scene-names.json"
STATIC_DIR = ROOT / "studio/static"
TYPO_CSS = ROOT / "design/generated/typography-tokens.css"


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


def _make_jpeg_bytes(color: tuple[int, int, int], size: tuple[int, int] = (480, 270), seed: int = 0) -> bytes:
    try:
        from PIL import Image, ImageDraw

        img = Image.new("RGB", size, color)
        draw = ImageDraw.Draw(img)
        w, h = size
        horizon = int(h * (0.48 + (seed % 4) * 0.05))
        draw.rectangle(
            (0, horizon, w, h),
            fill=(max(0, color[0] - 32), max(0, color[1] - 26), max(0, color[2] - 20)),
        )
        # Road/mountain silhouette variation so every thumbnail looks distinct.
        pts = [
            (0, horizon),
            (int(w * (0.2 + (seed % 3) * 0.08)), int(horizon - h * (0.14 + (seed % 2) * 0.08))),
            (int(w * (0.55 + (seed % 4) * 0.06)), int(horizon - h * 0.05)),
            (w, horizon),
        ]
        draw.polygon(pts, fill=(max(0, color[0] - 18), max(0, color[1] - 14), max(0, color[2] - 10)))
        cx = int(w * (0.18 + ((seed * 19) % 64) / 100.0))
        cy = int(h * (0.16 + ((seed * 7) % 18) / 100.0))
        r = int(min(w, h) * 0.1)
        draw.ellipse(
            (cx - r, cy - r, cx + r, cy + r),
            fill=(min(255, color[0] + 55), min(255, color[1] + 46), min(255, color[2] + 24)),
        )
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=82)
        return buf.getvalue()
    except Exception:
        return base64.b64decode(
            "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AVN//2Q=="
        )


def _make_synth_video(dest: Path, *, duration_sec: float = 4.0, color: str = "0x24565e", fps: int = 15) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not available")
    proc = subprocess.run(
        [
            ffmpeg, "-y", "-v", "error", "-nostdin",
            "-f", "lavfi", "-i", f"color=c={color}:s=320x180:r={fps}:d={duration_sec:.2f}",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=16000:duration={duration_sec:.2f}",
            "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "36", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ac", "1", "-ar", "16000",
            str(dest),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr


def _make_corner_image_bytes(size: tuple[int, int], square: int = 48) -> bytes:
    """Create a dark-gray JPEG with 4 distinct solid corner squares (R, G, B, Y)."""
    from PIL import Image, ImageDraw

    w, h = size
    s = min(square, w // 3, h // 3)
    img = Image.new("RGB", size, (48, 54, 62))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, s - 1, s - 1), fill=(255, 0, 0))          # top-left: red
    draw.rectangle((w - s, 0, w - 1, s - 1), fill=(0, 255, 0))      # top-right: green
    draw.rectangle((0, h - s, s - 1, h - 1), fill=(0, 0, 255))      # bottom-left: blue
    draw.rectangle((w - s, h - s, w - 1, h - 1), fill=(255, 255, 0))  # bottom-right: yellow
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _make_corner_video(dest: Path, *, width: int, height: int, duration_sec: float = 4.0, fps: int = 5) -> None:
    """Generate a real MP4 whose every frame has 4 distinct corner squares."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not available")
    img_path = dest.with_suffix(".png")
    from PIL import Image, ImageDraw

    s = min(48, width // 3, height // 3)
    img = Image.new("RGB", (width, height), (48, 54, 62))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, s - 1, s - 1), fill=(255, 0, 0))
    draw.rectangle((width - s, 0, width - 1, s - 1), fill=(0, 255, 0))
    draw.rectangle((0, height - s, s - 1, height - 1), fill=(0, 0, 255))
    draw.rectangle((width - s, height - s, width - 1, height - 1), fill=(255, 255, 0))
    img.save(img_path, format="PNG")
    try:
        proc = subprocess.run(
            [
                ffmpeg, "-y", "-v", "error", "-nostdin",
                "-loop", "1", "-framerate", str(fps), "-t", f"{duration_sec:.2f}", "-i", str(img_path),
                "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=16000:duration={duration_sec:.2f}",
                "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-ac", "1", "-ar", "16000", "-movflags", "+faststart",
                str(dest),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
    finally:
        if img_path.exists():
            img_path.unlink()


def _assert_four_corner_colors(png_path: Path, box: dict, label: str) -> None:
    """Assert all 4 corner color squares (R, G, B, Y) of a contained frame are visible inside the screenshot."""
    from PIL import Image

    im = Image.open(png_path).convert("RGB")
    dpr = float(box["dpr"])
    rx, ry, rw, rh = box["x"], box["y"], box["w"], box["h"]
    sx, sy = box["squareFracX"], box["squareFracY"]
    # Sample inside each corner square; shift top-left sample slightly down to avoid .ct-tc badge overlap on 16:9.
    pts = {
        "red_tl":    (rx + rw * (sx * 0.5), ry + rh * (sy * (0.78 if box.get("shiftTL") else 0.45))),
        "green_tr":  (rx + rw * (1 - sx * 0.45), ry + rh * (sy * 0.45)),
        "blue_bl":   (rx + rw * (sx * 0.45), ry + rh * (1 - sy * 0.45)),
        "yellow_br": (rx + rw * (1 - sx * 0.45), ry + rh * (1 - sy * 0.45)),
    }
    def _matches(name: str, rgb: tuple[int, int, int]) -> bool:
        r, g, b = rgb
        if name == "red_tl":
            return r > 170 and g < 90 and b < 90
        if name == "green_tr":
            return g > 170 and r < 90 and b < 90
        if name == "blue_bl":
            return b > 170 and r < 90 and g < 90
        return r > 170 and g > 170 and b < 100

    for name, (cx, cy) in pts.items():
        px = min(im.width - 1, max(0, round(cx * dpr)))
        py = min(im.height - 1, max(0, round(cy * dpr)))
        rgb = im.getpixel((px, py))
        assert _matches(name, rgb), f"[{label}] corner {name} not visible at CSS({cx:.1f},{cy:.1f}) PX({px},{py}): got RGB={rgb}, box={box}"


def _make_dynamic_audio(dest: Path, *, duration_sec: float = 15.0) -> list[float]:
    """Generate a real WAV with varied musical envelope (quiet intro, dynamic choruses, dip, outro) and compute real peaks."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not available")
    d = max(1.0, float(duration_sec))
    base_env = (
        f"if(lt(t,{d*0.18:.2f}),0.22+0.12*sin(6.283*t/{d*0.18:.2f}),"
        f"if(lt(t,{d*0.23:.2f}),0.30+0.50*(t-{d*0.18:.2f})/{d*0.05:.2f},"
        f"if(lt(t,{d*0.44:.2f}),0.70+0.26*abs(sin(3.1416*t*1.15))*cos(3.1416*t*0.27),"
        f"if(lt(t,{d*0.50:.2f}),0.28+0.18*abs(sin(3.1416*t*0.8)),"
        f"if(lt(t,{d*0.92:.2f}),0.68+0.28*abs(sin(3.1416*t*1.35))*sin(1.2+3.1416*t*0.21),"
        f"0.16+0.12*(1-(t-{d*0.92:.2f})/{d*0.08:.2f}))))))"
    )
    beat_mod = "(0.55+0.45*abs(sin(3.1416*t*2.0))+0.18*sin(3.1416*t*5.3))"
    vol_expr = f"max(0.05,min(0.98,({base_env})*{beat_mod}))"
    proc = subprocess.run(
        [
            ffmpeg, "-y", "-v", "error", "-nostdin",
            "-f", "lavfi", "-i", f"sine=frequency=330:sample_rate=16000:duration={d:.2f}",
            "-af", f"volume='{vol_expr}':eval=frame",
            "-ac", "1", "-ar", "16000",
            str(dest),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    try:
        from scripts.video_tools.video_candidate import waveform_peaks

        peaks = waveform_peaks(dest, count=170)
        if peaks:
            return [round(float(p), 3) for p in peaks]
    except Exception:
        pass
    # Fallback pure-stdlib amplitude envelope if helper unavailable
    import array
    import wave

    with wave.open(str(dest), "rb") as wf:
        frames = wf.readframes(wf.getnframes())
    samples = array.array("h", frames)
    bins = 170
    step = max(1, len(samples) // bins)
    out = []
    for i in range(bins):
        chunk = samples[i * step:(i + 1) * step]
        peak = max((abs(s) for s in chunk), default=0) / 32768.0
        out.append(round(peak, 3))
    return out


def test_cut_static_contracts_and_css_hygiene():
    assert PAGE_JS.exists(), "missing studio/static/pages/cut.js"
    js = PAGE_JS.read_text(encoding="utf-8")

    assert "export async function mount(" in js
    assert "from '/ui/workframe.js'" in js
    for fn in ("workHead", "workSteps", "workDock", "bindWorkframe"):
        assert fn in js
    assert "from '/pages/music.js'" in js
    assert "chooseTrack" in js
    assert "readMusicPickerResult" in js
    assert "from '/ui/desk.js'" in js
    assert "openDialog" in js
    assert "stateBlock" in js
    assert "import('/beat-map.js')" in js

    for did in ("cut-sub", "cut-player", "cut-presets", "cut-timeline", "cut-speech", "cut-bar"):
        assert did in js, f"missing designId {did}"

    for phrase in (
        "的拍子排好了",
        "正在重新排，第",
        "换一首",
        "加一首歌",
        "去掉",
        "在用",
        "也能存自己的",
        "种手法，一共",
        "恢复原样",
        "看第 1 处",
        "波形没读到",
        "排好以后就能去精修",
        "时长没读到",
        "时长没读到，位置先不画",
        "段自拍已转成文字（发给阿里云转的）",
        "重新转写",
        "没转成文字",
        "转成文字",
        "上次可能已经扣过费",
        "再转一次",
        "粗剪排好了",
        "从头播一遍",
        "去精修",
        "精修就在这个窗口里，不动原片",
        "会打开 Concat，不动原片",
        "精修还没接上",
        "去挑镜头",
        "去音乐库选歌",
        "粗剪没读到，上一次存的还在",
    ):
        assert phrase in js, f"missing required copy: {phrase}"

    # Round 2 removals
    assert "ct-tl-legend" not in js, "timeline legend must be removed"
    assert "ct-audio-strip" not in js, "separate audio strip below shot strip must be removed"
    assert " · 自动做" not in js and " · 精修时做" not in js, "row subtitle must not append mode suffix"
    assert "校运会" not in js, "legacy sample word must not appear in cut.js"
    assert LEGACY_CUT_JS.exists()
    assert SCENE_NAMES_JSON.exists()
    assert not re.search(r"\bstyle\s*=", js), "inline style attribute forbidden by CSP"
    assert "--glass" not in js

    styles = js.split("const STYLES = `", 1)[1].split("`;", 1)[0]
    assert re.search(r"\.ct-pic img,\.ct-pic video\{[^}]*object-fit:cover", styles), ".ct-pic img/video must default to object-fit:cover when idle"
    assert re.search(r"\.ct-pic\.ct-contain img,\.ct-pic\.ct-contain video\{[^}]*object-fit:contain", styles), ".ct-pic.ct-contain img/video must use object-fit:contain when playing or portrait"
    assert "ct-au-lead" not in js and "ct-au-bed" not in js, "pink audio marks must be removed from filmstrip"
    assert "ct-au-mute" in js, "muted audio diagonal mark must remain"
    assert re.search(r"\.ct-th img\{[^}]*object-fit:cover", styles), ".ct-th img must stay object-fit:cover"
    assert re.search(r"\.ct-fs button img\{[^}]*object-fit:cover", styles), ".ct-fs button img must stay object-fit:cover"
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", styles), "hardcoded hex color in cut.js"
    assert not re.search(r"\brgba?\(", styles), "hardcoded rgb/rgba color in cut.js"
    assert not re.search(r"font-size:\s*\d", styles), "hardcoded font-size in cut.js"
    no_hover_mq = re.sub(r"@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}", "", styles)
    assert ":hover" not in no_hover_mq, ":hover outside @media (hover: hover)"

    existing = set()
    for name in ("review.css", "review-cut.css", "workflow.css", "direct.css", "styles.css"):
        css = (STATIC_DIR / name).read_text(encoding="utf-8")
        for m in re.finditer(r"\.([a-zA-Z_][a-zA-Z0-9_-]*)", css):
            existing.add(m.group(1))
    own = set(re.findall(r"\.([a-zA-Z_][a-zA-Z0-9_-]*)", styles))
    external = {
        "btn", "ic", "on", "bars", "build", "peak", "selected",
        "ty-label", "ty-note",
        "bm-overview", "bm-band", "bm-cuts", "bm-bar-line", "bm-cut",
        "bm-head", "bm-song-names", "bm-song-change", "bm-swap", "bm-fade",
    }
    collided = sorted((own & existing) - external)
    assert not collided, f"CSS class collisions: {collided}"
    non_ct = sorted(c for c in own if not c.startswith("ct-") and c not in external)
    assert not non_ct, f"non ct- classes in STYLES: {non_ct}"

    defs = set(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", (STATIC_DIR / "styles.css").read_text(encoding="utf-8")))
    defs |= set(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", TYPO_CSS.read_text(encoding="utf-8")))
    used = set(re.findall(r"var\((--[a-zA-Z0-9_-]+)", styles))
    unknown = sorted(used - defs - {"--ct-p", "--ct-w", "--ct-left", "--ct-width"})
    assert not unknown, f"unknown CSS variables: {unknown}"

    proc = subprocess.run(["node", "--check", str(PAGE_JS)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def _build_real_cut_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    root = tmp_path / "media/trip/work"
    root.mkdir(parents=True)

    colors = [
        (78, 108, 128), (112, 126, 92), (96, 110, 124), (132, 112, 86),
        (68, 112, 104), (120, 104, 126), (88, 122, 134), (104, 122, 84),
    ]
    rows = []
    items = {}
    created_media: dict[str, tuple[Path, str]] = {}
    for idx_no, raw_shot in enumerate(FIXTURE["shots"]):
        shot = copy.deepcopy(raw_shot)
        if shot.get("scene") == "sports-meet":
            shot["scene"] = "ceremony"
            shot["scene_name"] = "山路"
        elif shot.get("scene") == "travel":
            shot["scene_name"] = "湖边"
        elif shot.get("scene") == "selfie-moments":
            shot["scene_name"] = "自拍"
        mid = shot.get("media_id", shot["id"])
        rel = f"{shot['scene']}/{mid}.mp4" if shot["kind"] == "video" else f"{shot['scene']}/{mid}.jpg"
        src = root / rel
        if mid not in created_media:
            src.parent.mkdir(parents=True, exist_ok=True)
            if shot["kind"] == "video":
                _make_synth_video(src, duration_sec=4.0)
            else:
                src.write_bytes(_make_jpeg_bytes(colors[idx_no % len(colors)], seed=idx_no))
            created_media[mid] = (src, file_sha256(src))
        _, sha = created_media[mid]
        frame = f"ai-analysis/shots/frames/{shot['id']}.jpg"
        frame_path = root / frame
        frame_path.parent.mkdir(parents=True, exist_ok=True)
        frame_path.write_bytes(_make_jpeg_bytes(colors[idx_no % len(colors)], seed=idx_no))
        shot.update(media_id=mid, source_relative_path=rel, frames=[frame], status="selected", model_decision="精选")
        items[rel] = {
            "media_id": mid,
            "relative_path": rel,
            "media_type": "video" if shot["kind"] == "video" else "image",
            "created_at": "2026-01-01T00:00:00Z",
            "sha256": sha,
        }
        rows.append(shot)

    write_json_atomic(root / "ai-analysis/media-manifest.json", {"items": list(items.values())})
    write_json_atomic(root / "ai-analysis/shots/shots.json", {"shots": rows, "run_status": "complete", "hook_candidates": []})
    write_json_atomic(root / "project-manifest.json", {"title": "两天一夜 · 进山"})

    app = StudioApplication(ProjectStore(tmp_path / "state"))
    app.managed_desk = True
    project = app.store.create_project(title="两天一夜 · 进山", local_workspace=str(root))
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

    beat_maps = copy.deepcopy(FIXTURE["beat_maps"])
    track_ids = list(beat_maps.keys())
    track_titles = {track_ids[0]: "夏夜公路"}
    if len(track_ids) > 1:
        track_titles[track_ids[1]] = "山顶晨风"
    if len(track_ids) > 2:
        track_titles[track_ids[2]] = "晚风慢行"

    music_tracks = []
    real_peaks_map: dict[str, list[float]] = {}
    for i, tid in enumerate(track_ids):
        audio_path = root / "music" / f"{tid}.wav"
        peaks = _make_dynamic_audio(audio_path, duration_sec=15.0)
        real_peaks_map[tid] = peaks
        bm = beat_maps[tid]
        music_tracks.append({
            "id": tid,
            "file_sha256": tid,
            "title": track_titles.get(tid, f"合成配乐 {i + 1}"),
            "artist": "合成样本",
            "platform": "local",
            "original_url": "",
            "duration_seconds": bm.get("duration_seconds", 52.0),
            "audio": f"/api/review/music/{tid}/audio",
            "peaks": peaks,
            "beat": {"status": "done", **bm},
        })

    app.media_review.music_audio = lambda tid: root / "music" / f"{tid}.wav"
    app.media_review.music.list_tracks = lambda *a, **kw: music_tracks

    service = RoughcutService(
        app,
        beat_loader=lambda tid, *, media_root=None: copy.deepcopy(beat_maps[tid]),
        start_jobs=True,
        poll_interval=0.01,
    )

    preview_mp4 = root / "preview.mp4"
    _make_synth_video(preview_mp4, duration_sec=52.0, color="0x1f8d96", fps=5)

    def _real_preview_renderer(**kwargs):
        res = fake_generated(**kwargs)
        preview_dest = Path(res["directory"]) / "preview.mp4"
        if preview_dest.exists():
            shutil.copyfile(preview_mp4, preview_dest)
        return res

    service.preview_renderer = _real_preview_renderer
    service.draft_generator = fake_generated
    service.music_resolver = app.media_review.music_audio
    app.roughcut = service
    cut_plan.register_usage_hook(app)
    return app, service, pid, root, track_ids, music_tracks, real_peaks_map, preview_mp4


@contextmanager
def _serve_studio(app: StudioApplication, state_dir: Path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_port
    origin = f"http://127.0.0.1:{port}"
    app.video_workflow.origin = origin
    app.server = server
    server.desk_sessions = issue_session(state_dir, f"{origin}/")
    worker = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    worker.start()
    try:
        session = server.desk_sessions
        raw_cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        cookie_name, cookie_value = raw_cookie.split("=", 1)
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]

        def post(op: str, *, web: bool = False, **value):
            auth = {"Cookie": raw_cookie, "Origin": origin} if web else {}
            return cli._request(
                port,
                "/api/desk/run/" + op,
                body=value,
                headers={"X-Content-OS-CSRF": csrf, **auth},
            )

        yield origin, cookie_name, cookie_value, csrf, post
    finally:
        app.review_jobs.close()
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()


def _wait_ready(post, pid: str, timeout: float = 20.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        status, payload = post("cut.show", projectId=pid)
        assert status == 200 and payload.get("ok") is True, payload
        last = payload["data"]
        if last["stage"] == "ready":
            return last
        if last["stage"] == "failed":
            raise AssertionError(f"arrange failed: {last.get('reason')}")
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for ready; last={last and last.get('stage')}")


# Exact 170 bar heights (normalized by 40px viewBox) from draft #s-cut SVG.
DRAFT_CUT_WAVE_PEAKS = [
    0.0825, 0.12, 0.1475, 0.1775, 0.2, 0.25, 0.3075, 0.3, 0.2875, 0.325,
    0.3425, 0.325, 0.265, 0.2525, 0.205, 0.265, 0.305, 0.295, 0.355, 0.2625,
    0.2875, 0.275, 0.15, 0.5425, 0.7475, 0.74, 0.855, 0.8525, 0.8225, 0.795,
    0.92, 0.8, 0.7725, 0.865, 0.7325, 0.69, 0.9525, 0.695, 0.77, 0.9225,
    0.7475, 0.7975, 0.8275, 0.9475, 0.825, 0.8575, 0.855, 0.87, 0.6925, 0.735,
    0.8825, 0.795, 0.9825, 0.7875, 0.83, 0.9425, 0.8225, 0.725, 0.745, 0.845,
    0.7325, 0.75, 0.805, 0.895, 0.8725, 0.8375, 0.92, 0.8375, 0.86, 0.6675,
    0.66, 0.34, 0.5825, 0.73, 0.7775, 0.8075, 0.83, 0.7775, 0.7725, 0.91,
    0.7375, 0.76, 0.945, 0.745, 0.8075, 0.9, 0.865, 0.91, 0.9, 0.85,
    0.925, 0.875, 0.905, 0.84, 0.8525, 0.9125, 0.7375, 0.7725, 0.83, 0.795,
    0.735, 0.94, 0.8125, 0.775, 0.825, 0.85, 0.735, 0.7275, 0.91, 0.715,
    0.7775, 0.8625, 0.7575, 0.785, 0.7475, 0.2825, 0.23, 0.2375, 0.905, 0.7,
    0.725, 0.9125, 0.6925, 0.81, 0.94, 0.835, 0.8275, 0.885, 0.91, 0.8275,
    0.815, 0.8875, 0.7825, 0.7975, 0.7825, 1.0, 0.715, 0.9125, 0.7775, 0.7525,
    0.7725, 0.7875, 0.725, 0.715, 0.84, 0.73, 0.7575, 0.79, 0.8675, 0.7825,
    0.79, 0.8625, 0.785, 0.84, 0.81, 0.8225, 0.7425, 0.8575, 0.7575, 0.7825,
    0.86, 0.8, 0.18, 0.21, 0.185, 0.075, 0.05, 0.05, 0.05, 0.05,
]


def _build_draft_sample(base_ready: dict, pid: str, real_peaks: list[float], thumb_urls: list[str]) -> dict:
    """Keep the real cut.show schema keys while aligning display values to the approved draft (0:52, 18 clips, 23 occurrences)."""
    sample = copy.deepcopy(base_ready)
    sample["desk"] = {
        "projectId": pid,
        "title": "两天一夜 · 进山",
        "workspaceLabel": "周末去山里",
        "sourceMode": "workspace",
        "filmLabel": "第 3 版",
        "steps": [
            {"id": "assets", "title": "素材", "note": "55 段视频，6 张照片", "state": "done", "thumb": thumb_urls[1]},
            {"id": "shots", "title": "挑镜头", "note": "18 个，已确认", "state": "done", "thumb": thumb_urls[0]},
            {"id": "cut", "title": "配乐卡点", "note": "按拍子排好了", "state": "now"},
            {"id": "edit", "title": "精修", "note": "还没开始", "state": "todo"},
            {"id": "film", "title": "成片", "note": "已出 3 版", "state": "todo"},
        ],
    }
    sample["stage"] = "ready"
    sample["speech"] = {"done": 4, "missing": 0, "minutes": 1.6}
    sample["track"] = {**(sample.get("track") or {}), "title": "夏夜公路"}

    draft_shots = [
        ("山脊背影", "ceremony", "山路", 3.2),
        ("山谷和河", "ceremony", "山路", 2.8),
        ("盘山公路", "ceremony", "山路", 4.1),
        ("山顶草坡", "ceremony", "山路", 2.6),
        ("峡湾", "travel", "湖边", 3.4),
        ("天黑的人影", "selfie-moments", "自拍", 2.9),
        ("公路转弯", "ceremony", "山路", 2.4),
        ("芦苇", "travel", "湖边", 3.0),
        ("农舍日落", "ceremony", "山路", 2.7),
        ("林间路", "ceremony", "山路", 3.3),
        ("铁轨", "ceremony", "山路", 2.2),
        ("铁路桥", "ceremony", "山路", 2.6),
        ("码头日落", "travel", "湖边", 3.6),
        ("湖边站着", "selfie-moments", "自拍", 2.5),
        ("雾里的人", "selfie-moments", "自拍", 3.1),
        ("划船", "travel", "湖边", 2.8),
        ("小船", "travel", "湖边", 2.4),
        ("手里的相机", "selfie-moments", "自拍", 2.4),
    ]
    total = round(sum(row[3] for row in draft_shots), 2)
    t_cur = 0.0
    clips = []
    shots = []
    for i, (shot_name, scene, scene_name, dur) in enumerate(draft_shots):
        sid = f"shot-{i+1}"
        url = thumb_urls[i % len(thumb_urls)]
        shots.append({
            "id": sid, "name": shot_name, "sceneName": scene_name, "scene": scene,
            "kind": "video", "frame": url, "preview": None, "startSec": 0.0, "endSec": dur,
        })
        clips.append({
            "index": i + 1, "shot_id": sid, "scene": scene, "scene_name": scene_name,
            "kind": "video", "start": round(t_cur, 2), "end": round(t_cur + dur, 2),
            "source_start": 0.0, "source_end": dur,
        })
        t_cur += dur

    sample["shots"] = shots
    rc = sample["roughcut"]
    rc["status"] = "ready"
    rc["customization"] = {"changed": True, "disabled": [], "enabled": [], "skipped_occurrence_ids": []}
    rc["recommendation"] = {
        **(rc.get("recommendation") or {}),
        "preset_id": "trip",
        "reason": "山路的镜头最多，后面接湖边，适合先松后紧",
    }
    rc["source_summary"] = {**(rc.get("source_summary") or {}), "selected_shot_count": 18, "selection_confirmed": True}
    rc["display"] = {
        **(rc.get("display") or {}),
        "speech": {"eligible_video_count": 4, "missing_video_count": 0, "affected_techniques": [], "mode": "none", "by_technique": {}},
    }
    plan = rc["plan"]
    song_id = plan["songs"][0]["id"]
    track_id = plan["songs"][0]["track_id"]
    plan["preset_id"] = "trip"
    plan["clips"] = clips
    plan["songs"] = [{**plan["songs"][0], "title": "夏夜公路", "start": 0.0, "end": total, "offset": 0.0, "bpm": 120}]
    plan["mapped_sections"] = [
        {"song_id": song_id, "kind": "quiet", "start": 0.0, "end": 12.0},
        {"song_id": song_id, "kind": "peak", "start": 12.0, "end": 35.0},
        {"song_id": song_id, "kind": "build", "start": 35.0, "end": 38.0},
        {"song_id": song_id, "kind": "peak", "start": 38.0, "end": 50.0},
        {"song_id": song_id, "kind": "quiet", "start": 50.0, "end": total},
    ]

    # 23 occurrences: jcut 3, bed 1, duck 6, pause 6, action 7
    def _occ(tech, idx, tot, at, end, sids):
        return {
            "id": f"{tech}-{idx}", "technique": tech, "index": idx, "total": tot,
            "at": at, "end": end, "shot_ids": sids, "live": True, "skipped": False,
            "position": at / total, "end_position": end / total,
            "reason_data": {"lead_sec": 0.5, "peak_sec": 1.2, "shift_sec": 0.15, "source_shot_id": sids[0]},
        }

    occs = [
        _occ("jcut", 1, 3, 16.1, 16.6, ["shot-5", "shot-6"]),
        _occ("jcut", 2, 3, 24.4, 24.9, ["shot-8", "shot-9"]),
        _occ("jcut", 3, 3, 40.6, 41.1, ["shot-13", "shot-14"]),
        _occ("bed", 1, 1, 27.0, 40.5, ["shot-9", "shot-10", "shot-11", "shot-12", "shot-13"]),
        _occ("duck", 1, 6, 3.1, 5.7, ["shot-2"]),
        _occ("duck", 2, 6, 6.8, 8.9, ["shot-3"]),
        _occ("duck", 3, 6, 20.8, 23.9, ["shot-8"]),
        _occ("duck", 4, 6, 41.6, 44.2, ["shot-15"]),
        _occ("duck", 5, 6, 45.8, 47.9, ["shot-16"]),
        _occ("duck", 6, 6, 48.9, 50.4, ["shot-17"]),
        _occ("pause", 1, 6, 4.7, 4.9, ["shot-2"]),
        _occ("pause", 2, 6, 8.8, 9.0, ["shot-3"]),
        _occ("pause", 3, 6, 22.4, 22.6, ["shot-8"]),
        _occ("pause", 4, 6, 42.6, 42.8, ["shot-15"]),
        _occ("pause", 5, 6, 46.8, 47.0, ["shot-16"]),
        _occ("pause", 6, 6, 49.9, 50.1, ["shot-17"]),
        _occ("action", 1, 7, 11.4, 11.6, ["shot-4"]),
        _occ("action", 2, 7, 14.0, 14.2, ["shot-5"]),
        _occ("action", 3, 7, 18.2, 18.4, ["shot-7"]),
        _occ("action", 4, 7, 30.2, 30.4, ["shot-10"]),
        _occ("action", 5, 7, 33.3, 33.5, ["shot-11"]),
        _occ("action", 6, 7, 36.4, 36.6, ["shot-12"]),
        _occ("action", 7, 7, 39.0, 39.2, ["shot-13"]),
    ]
    plan["occurrences"] = occs
    plan["techniques"] = [
        {"id": "jcut", "enabled": True, "count": 3},
        {"id": "bed", "enabled": True, "count": 1},
        {"id": "duck", "enabled": True, "count": 6},
        {"id": "pause", "enabled": True, "count": 6},
        {"id": "action", "enabled": True, "count": 7},
    ]
    plan["metrics"] = {
        **(plan.get("metrics") or {}),
        "duration_sec": total,
        "shot_count": 18,
        "used_technique_count": 5,
        "occurrence_count": 23,
        "average_cut_sec": 2.9,
        "fade_out_sec": 1.6,
        "preview_shot_ids": [f"shot-{i+1}" for i in range(6)],
    }
    plan["warnings"] = {"bed_short_occurrences": [], "missing_word_count": 0, "missing_word_shot_ids": []}
    plan["cuts"] = []
    rc["source_audio"] = [{"position": 0.1, "end_position": 0.22, "mode": "muted"}]
    # Ensure real waveform peaks exist on analysis entry.
    rc["analysis"] = [{
        "song_instance_id": song_id,
        "track_id": track_id,
        "status": "done",
        "peaks": real_peaks,
        "beat_map": {"duration_seconds": total, "beats": [i * 0.5 for i in range(int(total * 2))], "downbeats": [i * 2.0 for i in range(int(total / 2))]},
    }]
    rc["preset_previews"] = [
        {"preset_id": "trip", "duration_sec": 53.6, "preview_shot_ids": ["shot-2", "shot-5", "shot-7"]},
        {"preset_id": "race", "duration_sec": 30.4, "preview_shot_ids": ["shot-7", "shot-10", "shot-12"]},
        {"preset_id": "calm", "duration_sec": 75.4, "preview_shot_ids": ["shot-8", "shot-13", "shot-15"]},
    ]
    # Ensure presets include the 3 main cards + 3 more (6 total)
    sample["presets"]["presets"] = [
        {"id": "trip", "name": "轻快旅行", "category": "旅行", "description": "先慢走，到湖边提速。", "origin": "builtin", "revision": 1, "recipe": {"techniques": ["jcut", "bed", "duck", "pause", "action"]}},
        {"id": "race", "name": "赛场热血", "category": "运动", "description": "动作镜头放前面，切得更密。", "origin": "builtin", "revision": 1, "recipe": {"techniques": ["jcut", "bed", "duck", "action"]}},
        {"id": "calm", "name": "松弛日常", "category": "日常", "description": "镜头留得久，多听现场声。", "origin": "builtin", "revision": 1, "recipe": {"techniques": ["bed", "duck", "pause"]}},
        {"id": "walk", "name": "城市漫步", "category": "旅行", "description": "跟着脚步慢慢走。", "origin": "builtin", "revision": 1, "recipe": {"techniques": ["jcut", "bed"]}},
        {"id": "night", "name": "夜晚氛围", "category": "日常", "description": "留住环境声和停顿。", "origin": "builtin", "revision": 1, "recipe": {"techniques": ["bed", "duck"]}},
        {"id": "fast", "name": "快闪卡点", "category": "运动", "description": "每个重拍都切一刀。", "origin": "builtin", "revision": 1, "recipe": {"techniques": ["action"]}},
    ]
    sample["presets"]["total"] = 6
    sample["presets"]["categories"] = [
        {"label": "全部", "count": 6}, {"label": "旅行", "count": 2},
        {"label": "运动", "count": 2}, {"label": "日常", "count": 2}, {"label": "我的", "count": 0},
    ]
    return sample


def test_cut_real_server_schema_and_browser_walkthrough(tmp_path: Path, monkeypatch):
    node, module, executable = _resolve_playwright()
    app, service, pid, root, track_ids, music_tracks, real_peaks_map, preview_mp4 = _build_real_cut_env(tmp_path, monkeypatch)

    with _serve_studio(app, tmp_path / "state") as (origin, cookie_name, cookie_value, csrf, post):
        st_code, show_res = post("cut.show", projectId=pid)
        assert st_code == 200 and show_res["ok"] is True
        sample_empty = show_res["data"]
        assert sample_empty["desk"]["steps"][2]["note"] == "还没选歌", sample_empty["desk"]["steps"][2]
        assert sample_empty["desk"]["steps"][2]["note"] != "按拍子排好了"
        expected_top = sorted(["desk", "mode", "availableModes", "stage", "roughcut", "board", "presets", "capabilities", "shots", "track", "job", "speech", "reason"])
        assert sorted(sample_empty.keys()) == expected_top
        assert sample_empty["stage"] == "need_music"

        rc_state = sample_empty["roughcut"]
        st_code, draft_res = post(
            "cut.draft",
            projectId=pid,
            expectedRevision=rc_state["revision"],
            projectRevision=rc_state["project_revision"],
            selectionDigest=rc_state["source_summary"]["selection_digest"],
            command={"type": "select_music", "track_ids": [track_ids[0]]},
        )
        assert st_code == 202 and draft_res["ok"] is True, draft_res
        ready_sample = _wait_ready(post, pid)
        assert ready_sample["stage"] == "ready"
        assert ready_sample["roughcut"]["plan"] is not None
        assert "校运会" not in json.dumps(ready_sample, ensure_ascii=False)

        script = r"""
const { chromium } = require(process.argv[1]);
const fs = require('fs');
const cfg = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
(async () => {
  const launchOpts = { headless: true };
  if (cfg.executable) launchOpts.executablePath = cfg.executable;
  const browser = await chromium.launch(launchOpts);
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    reducedMotion: 'reduce',
    animations: 'disabled',
  });
  await context.addCookies([{ name: cfg.cookieName, value: cfg.cookieValue, url: cfg.origin }]);
  const page = await context.newPage();
  const errors = [];
  const notFound = [];
  const draftLog = [];
  const showLog = [];
  page.on('pageerror', e => errors.push(String(e)));
  page.on('response', async r => {
    if (r.status() === 404 && !r.url().includes('favicon')) notFound.push(r.url());
    if (r.url().includes('/api/desk/run/cut.draft')) {
      const req = r.request();
      let sent = null;
      let recv = null;
      try { sent = req.postDataJSON(); } catch {}
      try { recv = await r.json(); } catch {}
      draftLog.push({
        t: Date.now(),
        status: r.status(),
        expectedRevision: sent?.expectedRevision,
        command: sent?.command,
        ok: recv?.ok,
        rev: recv?.data?.revision,
        error: recv?.error,
        accepted_selection: recv?.data?.accepted_selection,
      });
    } else if (r.url().includes('/api/desk/run/cut.show')) {
      let recv = null;
      try { recv = await r.json(); } catch {}
      const d = recv?.data || {};
      const tech = (d.roughcut?.plan?.techniques || []).find(t => t.id === 'jcut');
      showLog.push({
        t: Date.now(),
        stage: d.stage,
        rev: d.roughcut?.revision,
        planPreset: d.roughcut?.plan?.preset_id,
        jcutEnabled: tech?.enabled,
        jcutOverride: d.roughcut?.selection?.technique_overrides?.jcut,
      });
    }
  });

  const bootCut = async ({ hardReload = false } = {}) => {
    if (hardReload) {
      await page.goto('about:blank');
    }
    // The app opens this page itself as the last step of its start-up and asks for the unread count right after.
    // Mounting it by hand as well leaves two copies racing: the late one replaces every button on the page.
    const started = page.waitForRequest(req => req.url().endsWith('/api/desk/run/status'), { timeout: 30000 });
    await page.goto(cfg.origin + '/#view=cut&projectId=' + encodeURIComponent(cfg.pid), { waitUntil: 'load' });
    await started;
    await page.waitForFunction(async ({ pid }) => {
      const desk = await import('/ui/desk.js');
      const r = await desk.run('cut.show', { projectId: pid });
      return r.data.stage === 'ready';
    }, { pid: cfg.pid }, { timeout: 20000 });
  };

  await bootCut();
  await page.waitForSelector('[data-design-id="cut-timeline"]');

  const bodyText = await page.textContent('body');
  if (bodyText.includes('校运会')) throw new Error('found legacy word 校运会 in DOM');

  // 1) Switch preset via UI button
  const presetBtn = page.locator('[data-ct-preset]').first();
  const targetPresetId = await presetBtn.getAttribute('data-ct-preset');
  await presetBtn.click();
  await page.waitForFunction(async ({ pid, target }) => {
    const desk = await import('/ui/desk.js');
    const r = await desk.run('cut.show', { projectId: pid });
    return r.data.stage === 'ready' && r.data.roughcut.plan?.preset_id === target;
  }, { pid: cfg.pid, target: targetPresetId }, { timeout: 20000 });

  // 2) Turn off an enabled technique switch
  const onSwitch = page.locator('[data-ct-sw][aria-checked="true"]').first();
  const techId = await onSwitch.getAttribute('data-ct-sw');
  await onSwitch.click();
  await page.waitForFunction(async ({ pid, techId }) => {
    const desk = await import('/ui/desk.js');
    const r = await desk.run('cut.show', { projectId: pid });
    const row = (r.data.roughcut.plan?.techniques || []).find(t => t.id === techId);
    return r.data.stage === 'ready' && row && row.enabled === false;
  }, { pid: cfg.pid, techId }, { timeout: 20000 });

  // 3) Expand an occurrence and skip it
  const occBtn = page.locator('[data-ct-occ]').first();
  let skippedOccId = null;
  if ((await occBtn.count()) > 0) {
    skippedOccId = await occBtn.getAttribute('data-ct-occ');
    await occBtn.click();
    await page.waitForSelector('[data-ct-detail="occ"]');
    await page.click('[data-ct-occ-toggle="false"]');
    await page.waitForFunction(async ({ pid, occId }) => {
      const desk = await import('/ui/desk.js');
      const r = await desk.run('cut.show', { projectId: pid });
      const o = (r.data.roughcut.plan?.occurrences || []).find(x => x.id === occId);
      return r.data.stage === 'ready' && o && o.skipped === true;
    }, { pid: cfg.pid, occId: skippedOccId }, { timeout: 20000 });
  }

  // 4) Hard reload and verify persistence matches disk cut.show (even if still arranging!)
  await bootCut({ hardReload: true });
  await page.waitForSelector('[data-design-id="cut-timeline"]');
  const reloadShow = await page.evaluate(async ({ pid }) => {
    const desk = await import('/ui/desk.js');
    const r = await desk.run('cut.show', { projectId: pid });
    return {
      stage: r.data.stage,
      rev: r.data.roughcut.revision,
      preset_id: r.data.roughcut.plan?.preset_id,
      selection: r.data.roughcut.selection,
      techniques: r.data.roughcut.plan?.techniques,
      domSwitches: [...document.querySelectorAll('[data-ct-sw]')].map(el => ({ id: el.dataset.ctSw, checked: el.getAttribute('aria-checked') })),
    };
  }, { pid: cfg.pid });
  const swAfter = await page.getAttribute(`[data-ct-sw="${techId}"]`, 'aria-checked');
  console.log('WALKTHROUGH_TRACE=' + JSON.stringify({ targetPresetId, techId, skippedOccId, swAfter, reloadShow, draftLog, showLog }));
  if (swAfter !== 'false') {
    throw new Error(`expected switch ${techId} to persist as false, got ${swAfter} | DOM=${JSON.stringify(reloadShow.domSwitches)} | SHOWLOG=${JSON.stringify(showLog.slice(-8))} | DRAFTLOG=${JSON.stringify(draftLog)}`);
  }

  // 5) Preset library modal Esc closes & returns focus
  await page.locator('[data-ct-open-lib]').click();
  await page.waitForSelector('.ct-dialog[open]');
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('.ct-dialog[open]'));
  const focusedAttr = await page.evaluate(() => document.activeElement?.hasAttribute('data-ct-open-lib'));
  if (!focusedAttr) throw new Error('focus did not return to open-lib trigger after Esc');

  console.log(JSON.stringify({ ok: true, targetPresetId, techId, skippedOccId, errors, notFound }));
  await browser.close();
  if (errors.length) throw new Error('page errors: ' + errors.join('; '));
  if (notFound.length) throw new Error('404s: ' + notFound.join('; '));
})().catch(e => { console.error(e); process.exit(1); });
"""
        cfg = {
            "origin": origin,
            "pid": pid,
            "cookieName": cookie_name,
            "cookieValue": cookie_value,
            "executable": executable,
        }
        cfg_path = tmp_path / "cut_walkthrough_cfg.json"
        write_json_atomic(cfg_path, cfg)
        for attempt in range(1, 6):
            if attempt > 1:
                _, cur = post("cut.show", projectId=pid)
                cur_rc = cur["data"]["roughcut"]
                preset0 = cur["data"]["presets"]["presets"][0]
                st_r, _ = post(
                    "cut.draft",
                    projectId=pid,
                    expectedRevision=cur_rc["revision"],
                    projectRevision=cur_rc["project_revision"],
                    selectionDigest=cur_rc["source_summary"]["selection_digest"],
                    command={"type": "apply_preset", "preset_id": preset0["id"], "preset_revision": preset0["revision"]},
                )
                assert st_r == 202
                _wait_ready(post, pid)
            proc = subprocess.run([node, "-e", script, module, str(cfg_path)], capture_output=True, text=True, timeout=120)
            disk_state = service.store.read_state(pid)
            disk_overrides = (disk_state or {}).get("selection", {}).get("technique_overrides") or {}
            assert proc.returncode == 0, f"Attempt {attempt} failed! disk_overrides={disk_overrides}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            trace_line = next((l.split("WALKTHROUGH_TRACE=", 1)[1] for l in proc.stdout.splitlines() if l.startswith("WALKTHROUGH_TRACE=")), None)
            assert trace_line is not None, f"missing WALKTHROUGH_TRACE on attempt {attempt}"
            trace = json.loads(trace_line)
            assert disk_overrides.get(trace["techId"]) is False, f"Attempt {attempt} disk mismatch: {disk_overrides}"
        _, final_show = post("cut.show", projectId=pid)
        assert final_show["data"]["roughcut"]["plan"] is not None


def test_cut_browser_interactions_states_and_captures(tmp_path: Path, monkeypatch):
    node, module, executable = _resolve_playwright()
    app, service, pid, root, track_ids, _, real_peaks_map, preview_mp4 = _build_real_cut_env(tmp_path, monkeypatch)

    with _serve_studio(app, tmp_path / "state") as (origin, cookie_name, cookie_value, csrf, post):
        _, init_res = post("cut.show", projectId=pid)
        rc0 = init_res["data"]["roughcut"]
        post(
            "cut.draft",
            projectId=pid,
            expectedRevision=rc0["revision"],
            projectRevision=rc0["project_revision"],
            selectionDigest=rc0["source_summary"]["selection_digest"],
            command={"type": "select_music", "track_ids": [track_ids[0]]},
        )
        base_ready = _wait_ready(post, pid)

        evidence_dir = Path.home() / ".photo-content-os/evidence/pdesk-e05c"
        if evidence_dir.exists():
            shutil.rmtree(evidence_dir)
        evidence_dir.mkdir(parents=True, exist_ok=True)

        # Build 18 distinct synthetic thumbnails served via /__test_thumb/<i>.jpg
        palettes = [
            (72, 108, 134), (94, 118, 92), (126, 112, 86), (66, 116, 118), (112, 98, 128), (82, 124, 102),
            (138, 108, 82), (76, 98, 122), (104, 122, 96), (92, 108, 136), (120, 102, 92), (70, 114, 106),
            (108, 118, 82), (86, 96, 118), (132, 118, 94), (64, 108, 126), (98, 124, 108), (116, 106, 122),
        ]
        thumb_b64 = [base64.b64encode(_make_jpeg_bytes(c, (480, 270), seed=i)).decode("ascii") for i, c in enumerate(palettes)]
        thumb_urls = [f"/__test_thumb/{i}.jpg" for i in range(len(thumb_b64))]
        real_peaks = real_peaks_map[track_ids[0]]
        sample_ready = _build_draft_sample(base_ready, pid, DRAFT_CUT_WAVE_PEAKS, thumb_urls)
        assert "校运会" not in json.dumps(sample_ready, ensure_ascii=False)

        portrait_mp4 = tmp_path / "portrait_9x16.mp4"
        landscape_mp4 = tmp_path / "landscape_16x9.mp4"
        _make_corner_video(portrait_mp4, width=270, height=480, duration_sec=4.0, fps=5)
        _make_corner_video(landscape_mp4, width=480, height=270, duration_sec=4.0, fps=5)
        portrait_poster_b64 = base64.b64encode(_make_corner_image_bytes((270, 480), square=48)).decode("ascii")
        landscape_poster_b64 = base64.b64encode(_make_corner_image_bytes((480, 270), square=48)).decode("ascii")

        script = r"""
const { chromium } = require(process.argv[1]);
const path = require('path');
const fs = require('fs');
const cfg = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));

(async () => {
  const launchOpts = { headless: true };
  if (cfg.executable) launchOpts.executablePath = cfg.executable;
  const browser = await chromium.launch(launchOpts);

  const openCtx = async (width, height, scale = 1) => {
    const context = await browser.newContext({
      viewport: { width, height },
      deviceScaleFactor: scale,
      reducedMotion: 'reduce',
      animations: 'disabled',
    });
    await context.addCookies([{ name: cfg.cookieName, value: cfg.cookieValue, url: cfg.origin }]);
    const page = await context.newPage();
    page.on('pageerror', e => { throw e; });
    return { context, page };
  };

  const makeMockCatalog = ({ withCutOpen = true } = {}) => {
    const ops = [
      { op: 'cut.show', authorization: 'agent', cost: false },
      { op: 'cut.draft', authorization: 'agent', cost: false },
      { op: 'cut.preset', authorization: 'agent', cost: false },
      { op: 'cut.transcribe', authorization: 'agent', cost: true },
      { op: 'edit.show', authorization: 'agent', cost: false },
      { op: 'jobs.show', authorization: 'agent', cost: false },
      { op: 'jobs.stop', authorization: 'agent', cost: false },
    ];
    if (withCutOpen) ops.push({ op: 'cut.open', authorization: 'agent', cost: false });
    return ops;
  };

  const paintShellChrome = async (page) => {
    await page.evaluate(() => {
      for (const b of document.querySelectorAll('.side .nav button')) {
        b.removeAttribute('aria-current');
      }
      document.querySelector('.side .nav button[data-nav="projects"]')?.setAttribute('aria-current', 'page');
      const badge = document.getElementById('home-count');
      if (badge) { badge.hidden = false; badge.textContent = '3'; }
      const todo = document.getElementById('desk-todo');
      if (todo) todo.hidden = false;
      const acct = document.querySelector('.acct');
      if (acct) {
        acct.hidden = false;
        acct.classList.remove('off');
        const st = acct.querySelector('[data-deskstate]');
        if (st) st.textContent = '策划台已连上';
        const ln = acct.querySelector('[data-deskline]');
        if (ln) ln.textContent = '在等新稿';
        const ac = acct.querySelector('[data-account]');
        if (ac) ac.textContent = '山野的装备柜';
        const av = acct.querySelector('.av');
        if (av) av.textContent = '野';
      }
    });
  };

  const mountCutWithRoutes = async (page, initialData, opts = {}) => {
    const state = {
      data: JSON.parse(JSON.stringify(initialData)),
      editWindow: opts.editWindow || 'embedded',
      catalog: makeMockCatalog({ withCutOpen: opts.withCutOpen !== false }),
      calls: [],
      draftOverride: opts.draft || {},
      cutShowError: opts.cutShowError || null,
      draftError: opts.draftError || null,
      draftErrorOnce: opts.draftErrorOnce || null,
      draftDelayMs: opts.draftDelayMs || 0,
      transcribeMode: opts.transcribeMode || 'ok',
      openMode: opts.openMode || 'ok',
      presetReturnName: opts.presetReturnName || null,
      jobStatus: opts.jobStatus || 'done',
    };
    await page.unrouteAll({ behavior: 'ignoreErrors' });
    await page.route('**/__test_thumb/*.jpg', async route => {
      const m = route.request().url().match(/__test_thumb\/(\d+)\.jpg/);
      const idx = m ? Number(m[1]) : 0;
      const buf = Buffer.from(cfg.thumbs[idx % cfg.thumbs.length], 'base64');
      await route.fulfill({ status: 200, contentType: 'image/jpeg', body: buf });
    });
    await page.route('**/__test_preview.mp4', async route => {
      const buf = fs.readFileSync(cfg.previewPath);
      await route.fulfill({ status: 200, contentType: 'video/mp4', headers: { 'Accept-Ranges': 'bytes' }, body: buf });
    });
    await page.route('**/__test_preview_portrait.mp4', async route => {
      if (opts.holdPortrait) await new Promise(() => {});
      const buf = fs.readFileSync(cfg.portraitPath);
      await route.fulfill({ status: 200, contentType: 'video/mp4', headers: { 'Accept-Ranges': 'bytes' }, body: buf });
    });
    await page.route('**/__test_preview_landscape.mp4', async route => {
      const buf = fs.readFileSync(cfg.landscapePath);
      await route.fulfill({ status: 200, contentType: 'video/mp4', headers: { 'Accept-Ranges': 'bytes' }, body: buf });
    });
    await page.route('**/__test_preview_delayed.mp4', async route => {
      if (state.blockDelayedPreview) {
        return route.fulfill({ status: 503, contentType: 'text/plain', body: 'unavailable' });
      }
      const buf = fs.readFileSync(cfg.previewPath);
      await route.fulfill({ status: 200, contentType: 'video/mp4', headers: { 'Accept-Ranges': 'bytes' }, body: buf });
    });
    await page.route('**/__test_poster_portrait.jpg', async route => {
      await route.fulfill({ status: 200, contentType: 'image/jpeg', body: Buffer.from(cfg.portraitPoster, 'base64') });
    });
    await page.route('**/__test_poster_landscape.jpg', async route => {
      await route.fulfill({ status: 200, contentType: 'image/jpeg', body: Buffer.from(cfg.landscapePoster, 'base64') });
    });
    await page.route('**/api/review/music', async route => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ tracks: [] }) });
    });
    await page.route('**/api/desk/run/*', async route => {
      const url = route.request().url();
      const op = url.split('/api/desk/run/')[1].split('?')[0];
      const body = route.request().postDataJSON() || {};
      state.calls.push({ op, body });
      if (op === 'cut.show') {
        if (state.cutShowError) {
          return route.fulfill({ status: state.cutShowError.status || 503, contentType: 'application/json', body: JSON.stringify({ ok: false, error: state.cutShowError }) });
        }
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: state.data }) });
      }
      if (op === 'edit.show') {
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: { window: state.editWindow } }) });
      }
      if (op === 'cut.draft') {
        if (state.draftDelayMs > 0) await new Promise(r => setTimeout(r, state.draftDelayMs));
        if (state.draftErrorOnce) {
          const err = state.draftErrorOnce;
          state.draftErrorOnce = null;
          return route.fulfill({ status: err.status || 409, contentType: 'application/json', body: JSON.stringify({ ok: false, error: err }) });
        }
        if (state.draftError) {
          return route.fulfill({ status: state.draftError.status || 422, contentType: 'application/json', body: JSON.stringify({ ok: false, error: state.draftError }) });
        }
        state.data.roughcut.revision += 1;
        if (body.command?.type === 'set_technique') {
          const t = (state.data.roughcut.plan?.techniques || []).find(x => x.id === body.command.id);
          if (t) t.enabled = body.command.enabled;
        }
        return route.fulfill({ status: 202, contentType: 'application/json', body: JSON.stringify({ ok: true, data: { jobId: 'cut-job-1', revision: state.data.roughcut.revision, status: 'queued' } }) });
      }
      if (op === 'cut.preset') {
        const name = state.presetReturnName || (body.name + ' 2');
        const nextLib = JSON.parse(JSON.stringify(state.data.presets));
        nextLib.revision = (nextLib.revision || 1) + 1;
        nextLib.presets.push({ id: 'mine-new', name, category: '我的', description: '我存的节奏。', origin: 'mine', revision: 1, recipe: { techniques: ['jcut', 'bed'] } });
        state.data.presets = nextLib;
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: nextLib }) });
      }
      if (op === 'cut.transcribe') {
        if (state.transcribeMode === 'charge_unknown' && !body.again) {
          return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'charge_unknown', message: '上次转写没收到回话，可能已经扣过费；请确认再转一次' } }) });
        }
        if (state.transcribeMode === 'approval') {
          state.transcribeMode = 'ok';
          return route.fulfill({ status: 428, contentType: 'application/json', body: JSON.stringify({ ok: false, askId: 'ask-tr-1', ask: { op: 'cut.transcribe', via: '百炼', calls: 2, minutes: 2, cap: 0.12 } }) });
        }
        return route.fulfill({ status: 202, contentType: 'application/json', body: JSON.stringify({ ok: true, data: { jobId: 'tr-1', mediaIds: ['m1'], shotIds: ['s1'] } }) });
      }
      if (op === 'asks.decide') {
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: { status: 'approved' } }) });
      }
      if (op === 'cut.open') {
        if (state.openMode === 'missing_media') {
          return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'missing_media', message: '有源文件找不到了' } }) });
        }
        if (state.openMode === 'export_in_progress') {
          return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'export_in_progress', message: '正在导出成片，先等导出结束' } }) });
        }
        if (state.openMode === 'ambiguous_source') {
          return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'ambiguous_source', message: '找到了两份一样的原片，请先确认用哪一份' } }) });
        }
        if (state.openMode === 'opening') {
          return route.fulfill({ status: 202, contentType: 'application/json', body: JSON.stringify({ ok: true, data: { opening: true } }) });
        }
        if (state.openMode === '202') {
          return route.fulfill({ status: 202, contentType: 'application/json', body: JSON.stringify({ ok: true, data: { jobId: 'open-1' } }) });
        }
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: { opened: true, alreadyOpen: false, window: state.editWindow } }) });
      }
      if (op === 'jobs.show') {
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: { status: state.jobStatus, progress: { completed: 1, total: 1 } } }) });
      }
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: {} }) });
    });

    await page.goto(cfg.origin + '/', { waitUntil: 'networkidle' });
    await paintShellChrome(page);
    await page.evaluate(async ({ pid, catalog, draft }) => {
      document.querySelector('.topbar')?.setAttribute('hidden', '');
      document.querySelector('#review-screen')?.setAttribute('hidden', '');
      const root = document.querySelector('#desk-page');
      root.hidden = false;
      const desk = await import('/ui/desk.js');
      desk.configureDesk('csrf-test', catalog);
      const cut = await import('/pages/cut.js');
      window.__goLog = [];
      window.__cutHandle = await cut.mount({
        root,
        projectId: pid,
        draft,
        catalog,
        run: (op, args, options) => desk.run(op, args, options),
        go: (screen, params) => window.__goLog.push({ screen, params }),
        signal: new AbortController().signal,
        onDispose: () => {},
      });
    }, { pid: cfg.pid, catalog: state.catalog, draft: state.draftOverride });
    return state;
  };

  const captureFull = async (page, file, origWidth, origHeight) => {
    await page.waitForTimeout(200);
    let info = await page.evaluate(() => ({
      bodySize: getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim(),
      overflowX: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
      scrollW: document.documentElement.scrollWidth,
      clientW: document.documentElement.clientWidth,
      scrollH: document.documentElement.scrollHeight,
    }));
    if (!info.bodySize) throw new Error('missing --ty-body-size');
    if (info.overflowX) throw new Error(`horizontal overflow on ${file}: ${info.scrollW} > ${info.clientW}`);

    if (info.scrollH > origHeight) {
      await page.setViewportSize({ width: origWidth, height: info.scrollH });
      await page.waitForTimeout(160);
      const h2 = await page.evaluate(() => document.documentElement.scrollHeight);
      if (h2 > info.scrollH) {
        await page.setViewportSize({ width: origWidth, height: h2 });
        await page.waitForTimeout(120);
      }
    }
    await page.screenshot({ path: path.join(cfg.evidenceDir, file), fullPage: true });
    const capturedHeight = await page.evaluate(() => document.documentElement.scrollHeight);
    await page.setViewportSize({ width: origWidth, height: origHeight });
    return capturedHeight;
  };

  const measureBlocks = async (page) => page.evaluate(() => {
    const ids = ['cut-head', 'cut-steps', 'cut-sub', 'cut-player', 'cut-presets', 'cut-timeline', 'cut-speech', 'cut-bar'];
    return {
      pageH: document.documentElement.scrollHeight,
      blocks: ids.map(id => {
        const el = document.querySelector(`[data-design-id="${id}"]`);
        if (!el) return { id, missing: true };
        const r = el.getBoundingClientRect();
        return { id, top: Math.round(r.top + window.scrollY), h: Math.round(r.height), w: Math.round(r.width) };
      }),
    };
  });

  // --- Prepare draft-aligned sample for captures with real 52s preview video ---
  const readyForCap = JSON.parse(JSON.stringify(cfg.ready));
  readyForCap.roughcut.playback = { status: 'ready', preview_artifact_id: 'art-pv' };
  readyForCap.roughcut.artifacts = [{ id: 'art-pv', kind: 'preview', url: '/__test_preview.mp4' }];
  const stepsWithoutPlan = readyForCap.desk.steps.map(s => s.id === 'cut' ? { ...s, note: '还没选歌' } : s);
  const stepsFailed = readyForCap.desk.steps.map(s => s.id === 'cut' ? { ...s, note: '没排出来' } : s);

  // Build 2-song multi sample with swap point
  const multiSample = JSON.parse(JSON.stringify(readyForCap));
  const baseSong = multiSample.roughcut.plan.songs[0];
  multiSample.roughcut.plan.songs = [
    { ...baseSong, id: 's1', title: '夏夜公路', start: 0, end: 25.4, bpm: 120 },
    { ...baseSong, id: 's2', title: '山顶晨风', start: 25.4, end: 52.0, bpm: 128 },
  ];
  multiSample.roughcut.plan.swaps = [{
    id: 'swap-1', song_id: 's2', at: 25.4, before_shot_id: 'shot-9', bpm_delta: 8, speed_relation: 'faster',
    alternatives: [{ before_shot_id: 'shot-7', to_scene_name: '湖边', at: 18.0 }, { before_shot_id: 'shot-13', to_scene_name: '自拍', at: 36.2 }],
  }];

  // --- Desktop 1594x884 (2x): cut-u-full ---
  const { context: cU, page: pU } = await openCtx(1594, 884, 2);
  await mountCutWithRoutes(pU, readyForCap);
  await pU.waitForSelector('[data-design-id="cut-timeline"]');
  await pU.evaluate(() => window.__cutHandle.seek(19));
  await pU.waitForTimeout(120);

  // Verify SVG waveform geometry, colors, and bright threshold
  const checkWaveGeometryAndColors = async (page, label) => {
    const res = await page.evaluate(() => {
      const bm = document.querySelector('.ct-beat-map');
      const barsBox = document.querySelector('.ct-beat-map .bars');
      const svg = document.querySelector('.ct-beat-map .bars svg');
      const fs = document.querySelector('.ct-fs');
      const rects = svg ? [...svg.querySelectorAll('rect')] : [];
      const parseRgb = str => {
        const m = String(str || '').match(/[\d.]+/g);
        if (!m || m.length < 3) return null;
        return String(str).startsWith('color(srgb')
          ? m.slice(0, 3).map(v => Math.round(Number(v) * 255))
          : m.slice(0, 3).map(v => Math.round(Number(v)));
      };
      const barRects = rects.map(b => {
        const r = b.getBoundingClientRect();
        const hAttr = parseFloat(b.getAttribute('height')) || 0;
        const wAttr = parseFloat(b.getAttribute('width')) || 0;
        const rxAttr = parseFloat(b.getAttribute('rx')) || 0;
        return {
          h: r.height,
          w: r.width,
          left: r.left,
          right: r.right,
          hAttr,
          wAttr,
          rxAttr,
          loud: b.classList.contains('ct-loud'),
          fill: getComputedStyle(b).fill,
        };
      });
      const distinctHeights = new Set(barRects.map(b => Math.round(b.hAttr / 2))).size;
      const loudBars = barRects.filter(b => b.loud);
      const quietBars = barRects.filter(b => !b.loud);
      const mismatch = barRects.filter(b => b.loud !== (b.hAttr > 24.85)).length;
      const gaps = [];
      for (let i = 1; i < barRects.length; i += 1) {
        gaps.push(barRects[i].left - barRects[i - 1].right);
      }
      const bmRect = bm?.getBoundingClientRect();
      const boxRect = barsBox?.getBoundingClientRect();
      const fsRect = fs?.getBoundingClientRect();
      return {
        svgCount: document.querySelectorAll('.ct-beat-map .bars svg').length,
        barsCount: rects.length,
        distinctHeights,
        loudCount: loudBars.length,
        quietCount: quietBars.length,
        mismatch,
        maxBarH: Math.max(0, ...barRects.map(b => b.h)),
        avgBarW: barRects.length ? Math.round(barRects.reduce((s, b) => s + b.w, 0) / barRects.length * 100) / 100 : 0,
        minGap: gaps.length ? Math.round(Math.min(...gaps) * 100) / 100 : 0,
        attrW: barRects[0]?.wAttr || 0,
        attrRx: barRects[0]?.rxAttr || 0,
        quietRgb: quietBars[0] ? parseRgb(quietBars[0].fill) : null,
        loudRgb: loudBars[0] ? parseRgb(loudBars[0].fill) : null,
        barsBoxH: boxRect?.height || 0,
        bmH: bmRect?.height || 0,
        barsBottom: boxRect?.bottom || 0,
        fsTop: fsRect?.top || 0,
      };
    });
    if (res.svgCount !== 1) throw new Error(`[${label}] expected single waveform SVG, got ${res.svgCount}`);
    if (res.barsCount < 50) throw new Error(`[${label}] expected waveform bars >= 50, got ${res.barsCount}`);
    if (Math.abs(res.attrW - 2.4) > 0.05 || Math.abs(res.attrRx - 1) > 0.05) throw new Error(`[${label}] SVG bar width/rx mismatch: ${JSON.stringify(res)}`);
    if (res.minGap <= 0.3) throw new Error(`[${label}] waveform bars merged/touching (minGap=${res.minGap}): ${JSON.stringify(res)}`);
    if (!res.quietRgb || [64, 88, 91].some((t, i) => Math.abs(res.quietRgb[i] - t) > 4)) {
      throw new Error(`[${label}] quiet bar RGB mismatch: ${JSON.stringify(res.quietRgb)} expected ~[64,88,91]`);
    }
    if (!res.loudRgb || [111, 208, 216].some((t, i) => Math.abs(res.loudRgb[i] - t) > 4)) {
      throw new Error(`[${label}] loud bar RGB mismatch: ${JSON.stringify(res.loudRgb)} expected ~[111,208,216]`);
    }
    if (res.barsBoxH > 40.5) throw new Error(`[${label}] waveform .bars height exceeded 40px: ${res.barsBoxH}`);
    if (res.maxBarH > 40.5) throw new Error(`[${label}] waveform max bar height exceeded 40px: ${res.maxBarH}`);
    if (res.barsBottom > res.fsTop + 0.5) throw new Error(`[${label}] waveform overlapped 镜头 row: ${res.barsBottom} > ${res.fsTop}`);
    if (res.distinctHeights < 4) throw new Error(`[${label}] waveform bars look flat, distinct buckets=${res.distinctHeights}`);
    if (res.loudCount === 0 || res.quietCount === 0) throw new Error(`[${label}] expected both loud & quiet bars: ${JSON.stringify(res)}`);
    if (res.mismatch !== 0) throw new Error(`[${label}] waveform loud/quiet mismatch against 0.62 threshold: ${JSON.stringify(res)}`);
    return res;
  };

  const checkMultiSongNoOverlap = async (page, label) => {
    const res = await page.evaluate(() => {
      const bm = document.querySelector('.ct-beat-map')?.getBoundingClientRect();
      const labels = [...document.querySelectorAll('.bm-song-names span')].map(el => {
        const r = el.getBoundingClientRect();
        return { text: el.textContent, left: r.left, right: r.right, top: r.top, bottom: r.bottom };
      });
      const ticks = [...document.querySelectorAll('.ct-axis small')].filter(el => el.getBoundingClientRect().width > 0).map(el => {
        const r = el.getBoundingClientRect();
        return { text: el.textContent, left: r.left, right: r.right, top: r.top, bottom: r.bottom };
      });
      const swaps = [...document.querySelectorAll('.bm-swap')].map(el => {
        const r = el.getBoundingClientRect();
        return { text: el.textContent, left: r.left, right: r.right, top: r.top, bottom: r.bottom };
      });
      const hit = (a, b) => a.left < b.right - 0.5 && a.right > b.left + 0.5 && a.top < b.bottom - 0.5 && a.bottom > b.top + 0.5;
      const outsideBm = labels.filter(l => l.top < bm.top - 0.5 || l.bottom > bm.bottom + 0.5 || l.left < bm.left - 0.5 || l.right > bm.right + 0.5);
      const tickHits = labels.flatMap(l => ticks.filter(t => hit(l, t)).map(t => [l.text, t.text]));
      const swapHits = labels.flatMap(l => swaps.filter(s => hit(l, s)).map(s => [l.text, s.text]));
      return { bm, labels, outsideBm, tickHits, swapHits };
    });
    if (res.labels.length < 2) throw new Error(`[${label}] expected >=2 song labels`);
    if (res.outsideBm.length) throw new Error(`[${label}] song labels outside waveform box: ${JSON.stringify(res.outsideBm)} vs ${JSON.stringify(res.bm)}`);
    if (res.tickHits.length) throw new Error(`[${label}] song labels overlap axis ticks: ${JSON.stringify(res.tickHits)}`);
    if (res.swapHits.length) throw new Error(`[${label}] song labels overlap 换歌 badge: ${JSON.stringify(res.swapHits)}`);
  };

  const uiChecks = await pU.evaluate(() => {
    const trBtn = document.querySelector('[data-ct-transcribe]');
    const probe = document.createElement('span');
    probe.style.color = 'var(--ac-soft)';
    document.body.append(probe);
    const acSoft = getComputedStyle(probe).color;
    probe.remove();
    const trColor = trBtn ? getComputedStyle(trBtn).color : '';
    const trRect = trBtn ? trBtn.getBoundingClientRect() : null;
    const trPadL = trBtn ? parseFloat(getComputedStyle(trBtn).paddingLeft) : 0;
    const tcEl = document.querySelector('[data-ct-tc]');
    const tcColor = tcEl ? getComputedStyle(tcEl).color : '';
    const resetEl = document.querySelector('[data-ct-reset]');
    const resetCs = resetEl ? getComputedStyle(resetEl) : null;
    const playEl = document.querySelector('[data-ct-play]');
    const playCs = playEl ? getComputedStyle(playEl) : null;
    const playBg = playCs?.backgroundColor || '';
    const playShadow = playCs?.boxShadow || '';
    const playIcCs = playEl?.querySelector('.ct-ic') ? getComputedStyle(playEl.querySelector('.ct-ic')) : null;
    const playerEl = document.querySelector('.ct-player');
    const playerCs = playerEl ? getComputedStyle(playerEl) : null;
    const picEl = document.querySelector('.ct-pic');
    const picBg = picEl ? getComputedStyle(picEl).backgroundColor : '';
    const onShot = document.querySelector('.ct-fs button.ct-on');
    const onShotCs = onShot ? getComputedStyle(onShot) : null;
    const pauseDot = document.querySelector('[data-ct-tech-row="pause"] .ct-dt button');
    const actionDot = document.querySelector('[data-ct-tech-row="action"] .ct-dt button');
    const dotCs = pauseDot ? getComputedStyle(pauseDot) : null;
    const vidEl = document.querySelector('.ct-pic video');
    const idleFit = vidEl ? getComputedStyle(vidEl).objectFit : '';
    const pinkMarks = document.querySelectorAll('.ct-au-lead, .ct-au-bed').length;
    const muteMarks = document.querySelectorAll('.ct-au-mute').length;
    const subTexts = [...document.querySelectorAll('.ct-wy')].map(e => e.textContent);
    const presetDesc = [...document.querySelectorAll('.ct-presets .ct-lines small:nth-child(2)')].map(e => e.textContent);
    const presetText = document.querySelector('[data-design-id="cut-presets"]')?.textContent || '';
    const selPresetAria = document.querySelector('.ct-presets .ct-sel')?.getAttribute('aria-label') || '';
    const playDisabled = document.querySelector('[data-ct-play]')?.disabled;
    const playStartDisabled = [...document.querySelectorAll('[data-design-id="cut-bar"] button')].find(b => b.textContent.includes('从头播一遍'))?.disabled;
    const avText = document.querySelector('.acct .av')?.textContent || '';
    const barsCount = document.querySelectorAll('.ct-beat-map .bars svg rect').length;
    const tc = document.querySelector('[data-ct-tc]')?.textContent || '';
    const resetDisabled = document.querySelector('[data-ct-reset]')?.disabled;
    const subNote = document.querySelector('.ct-sub-note')?.textContent || '';
    return {
      acSoft, trColor, trW: trRect ? Math.round(trRect.width) : 0, trPadL,
      tcColor, resetColor: resetCs?.color || '', resetBg: resetCs?.backgroundColor || '',
      playBg, playShadow, playStrokeW: playIcCs?.strokeWidth || '', playMarginL: playIcCs?.marginLeft || '',
      playerShadow: playerCs?.boxShadow || '', playerBg: playerCs?.backgroundColor || '', picBg,
      onOutlineOffset: onShotCs?.outlineOffset || '',
      pauseDotW: pauseDot?.dataset?.ctWidth || '', actionDotW: actionDot?.dataset?.ctWidth || '',
      dotMinW: dotCs?.minWidth || '',
      idleFit, pinkMarks, muteMarks,
      subTexts, presetDesc, presetText, selPresetAria, playDisabled, playStartDisabled, avText, barsCount, tc, resetDisabled, subNote,
    };
  });
  if (uiChecks.trColor !== uiChecks.acSoft) throw new Error(`重新转写 color mismatch: ${uiChecks.trColor} vs ${uiChecks.acSoft}`);
  if (Math.abs(uiChecks.trPadL - 11) > 0.5 || Math.abs(uiChecks.trW - 76) > 1) throw new Error(`重新转写 padding/width mismatch: padL=${uiChecks.trPadL}, w=${uiChecks.trW}`);
  if (uiChecks.tcColor !== 'rgb(255, 255, 255)') throw new Error(`.ct-tc must be pure white --on-ac, got ${uiChecks.tcColor}`);
  if (uiChecks.resetColor !== 'rgb(255, 255, 255)') throw new Error(`恢复原样 text must be pure white --on-ac, got ${uiChecks.resetColor}`);
  if (!/0\.66|rgba\(13,\s*19,\s*20,\s*0\.66\)/.test(uiChecks.resetBg)) throw new Error(`恢复原样 bg must be 66% dark glass, got ${uiChecks.resetBg}`);
  if (!/0\.94|rgba\(255,\s*255,\s*255,\s*0\.94\)/.test(uiChecks.playBg)) throw new Error(`play button bg must be 94% white, got ${uiChecks.playBg}`);
  if (uiChecks.playShadow !== 'none') throw new Error(`play button must have no shadow, got ${uiChecks.playShadow}`);
  if (uiChecks.playStrokeW !== '1.75px' || uiChecks.playMarginL !== '4px') throw new Error(`play triangle mismatch: stroke=${uiChecks.playStrokeW}, ml=${uiChecks.playMarginL}`);
  if (uiChecks.playerShadow !== 'none') throw new Error(`.ct-player must have no shadow, got ${uiChecks.playerShadow}`);
  if (uiChecks.playerBg !== 'rgba(0, 0, 0, 0)' || uiChecks.picBg !== 'rgba(0, 0, 0, 0)') throw new Error(`.ct-player/.ct-pic idle cover bg must be transparent, got ${uiChecks.playerBg} / ${uiChecks.picBg}`);
  if (uiChecks.onOutlineOffset !== '0px') throw new Error(`.ct-fs button.ct-on outline-offset must be 0px, got ${uiChecks.onOutlineOffset}`);
  if (uiChecks.pauseDotW !== '1.2%' || uiChecks.actionDotW !== '1.2%') throw new Error(`pause/action dot width must be 1.2%, got ${uiChecks.pauseDotW} / ${uiChecks.actionDotW}`);
  if (uiChecks.dotMinW !== '8px') throw new Error(`.ct-dt button min-width must be 8px, got ${uiChecks.dotMinW}`);
  if (uiChecks.idleFit !== 'cover') throw new Error(`idle landscape video must be cover, got ${uiChecks.idleFit}`);
  if (uiChecks.pinkMarks !== 0 || uiChecks.muteMarks < 1) throw new Error(`filmstrip audio marks wrong: pink=${uiChecks.pinkMarks}, mute=${uiChecks.muteMarks}`);
  if (uiChecks.presetText.includes('改过')) throw new Error(`presets card must not show 改过 visibly: ${uiChecks.presetText}`);
  if (!uiChecks.selPresetAria.includes('改过')) throw new Error(`selected preset row aria-label must mention 改过: ${uiChecks.selPresetAria}`);
  if (uiChecks.playDisabled !== false) throw new Error('play button must be enabled with 52s preview');
  if (uiChecks.playStartDisabled !== false) throw new Error('从头播一遍 must be enabled with 52s preview');
  if (uiChecks.avText !== '野') throw new Error(`sidebar avatar must be 野, got ${uiChecks.avText}`);
  const waveCheckDesktop = await checkWaveGeometryAndColors(pU, 'desktop-ready');
  // Also verify SVG waveform renders cleanly from freshly generated real WAV audio peaks (not just draft sample).
  const realAudioSample = structuredClone(readyForCap);
  realAudioSample.roughcut.analysis[0].peaks = cfg.realPeaks;
  await mountCutWithRoutes(pU, realAudioSample);
  await pU.waitForSelector('[data-design-id="cut-timeline"]');
  const waveCheckRealAudio = await checkWaveGeometryAndColors(pU, 'desktop-real-wav');
  await mountCutWithRoutes(pU, readyForCap);
  await pU.waitForSelector('[data-design-id="cut-timeline"]');
  await pU.evaluate(() => window.__cutHandle.seek(19));
  await pU.waitForTimeout(120);
  if (uiChecks.subTexts.some(t => t.includes('自动做') || t.includes('精修时做'))) throw new Error('row subtitle still has mode suffix');
  if (uiChecks.presetDesc.some(t => t.endsWith('。'))) throw new Error('preset description still ends with 。');
  if (uiChecks.subNote.endsWith('。')) throw new Error('cut-sub reason still ends with 。');
  if (!uiChecks.tc.includes('0:19') || !uiChecks.tc.includes('副歌进来') || !uiChecks.tc.includes('第 7 个镜头')) {
    throw new Error(`unexpected corner badge at 19s: ${uiChecks.tc}`);
  }
  if (uiChecks.resetDisabled !== false) throw new Error('恢复原样 should be enabled when customized');

  const uMetrics = await measureBlocks(pU);
  const playheadCheckDesktop = await pU.evaluate(() => {
    const nowEl = document.querySelector('.ct-now');
    const axisEl = document.querySelector('.ct-axis');
    const rows = [...document.querySelectorAll('.ct-tl-inner .ct-ln')];
    const lastRow = rows[rows.length - 1];
    const nr = nowEl?.getBoundingClientRect();
    const ar = axisEl?.getBoundingClientRect();
    const lr = lastRow?.getBoundingClientRect();
    return {
      topDelta: nr && ar ? Math.round((ar.top - nr.top) * 10) / 10 : null,
      bottomDelta: nr && lr ? Math.round((nr.bottom - lr.bottom) * 10) / 10 : null,
    };
  });
  // Draft cut-u-full.jpg: playhead starts 4px above .ct-axis top and ends 2px below last row bottom (within +-2px).
  if (playheadCheckDesktop.topDelta === null || playheadCheckDesktop.topDelta < 2 || playheadCheckDesktop.topDelta > 6) {
    throw new Error(`playhead top does not match draft (-4px +-2px): ${JSON.stringify(playheadCheckDesktop)}`);
  }
  if (playheadCheckDesktop.bottomDelta === null || playheadCheckDesktop.bottomDelta < 0 || playheadCheckDesktop.bottomDelta > 4) {
    throw new Error(`playhead bottom does not match draft (-2px +-2px): ${JSON.stringify(playheadCheckDesktop)}`);
  }
  await captureFull(pU, 'cut-u-full.png', 1594, 884);

  // Helper to compute exact contained video rectangle inside .ct-pic for corner pixel assertions.
  const measureContainedVideo = async (page, vw, vh) => page.evaluate(({ vw, vh }) => {
    const v = document.querySelector('.ct-pic video');
    const pic = document.querySelector('.ct-pic');
    const pr = pic.getBoundingClientRect();
    const vr = v.getBoundingClientRect();
    const cs = getComputedStyle(v);
    const scale = Math.min(vr.width / vw, vr.height / vh);
    const rw = vw * scale;
    const rh = vh * scale;
    const rx = vr.left + (vr.width - rw) / 2;
    const ry = vr.top + (vr.height - rh) / 2;
    const sq = Math.min(48, Math.floor(vw / 3), Math.floor(vh / 3));
    return {
      objectFit: cs.objectFit,
      picW: Math.round(pr.width),
      picH: Math.round(pr.height),
      x: rx, y: ry, w: rw, h: rh,
      squareFracX: sq / vw,
      squareFracY: sq / vh,
      dpr: window.devicePixelRatio || 1,
      shiftTL: vw > vh,
    };
  }, { vw, vh });

  // E05d #1: Portrait 9:16 & Landscape 16:9 contained without cropping (desktop)
  const makeMediaSample = (artId, videoUrl, posterUrl) => {
    const s = JSON.parse(JSON.stringify(readyForCap));
    s.roughcut.playback = { status: 'ready', preview_artifact_id: artId };
    s.roughcut.artifacts = [{ id: artId, kind: 'preview', url: videoUrl }];
    s.shots = s.shots.map((sh, i) => i === 0 ? { ...sh, frame: posterUrl } : sh);
    return s;
  };
  await mountCutWithRoutes(pU, makeMediaSample('art-port', '/__test_preview_portrait.mp4', '/__test_poster_portrait.jpg'));
  await pU.waitForFunction(() => {
    const v = document.querySelector('.ct-pic video');
    return v && v.readyState >= 2 && v.videoWidth === 270 && v.videoHeight === 480;
  });
  const portraitBoxU = await measureContainedVideo(pU, 270, 480);
  if (portraitBoxU.objectFit !== 'contain') throw new Error(`portrait video objectFit=${portraitBoxU.objectFit}`);
  await captureFull(pU, 'cut-portrait-u.png', 1594, 884);

  await mountCutWithRoutes(pU, makeMediaSample('art-land', '/__test_preview_landscape.mp4', '/__test_poster_landscape.jpg'));
  await pU.waitForFunction(() => {
    const v = document.querySelector('.ct-pic video');
    return v && v.readyState >= 2 && v.videoWidth === 480 && v.videoHeight === 270;
  });
  const landscapeIdleFit = await pU.evaluate(() => getComputedStyle(document.querySelector('.ct-pic video')).objectFit);
  if (landscapeIdleFit !== 'cover') throw new Error(`landscape idle video must be cover, got ${landscapeIdleFit}`);
  await pU.evaluate(() => {
    const v = document.querySelector('.ct-pic video');
    if (v) v.muted = true;
  });
  await pU.click('[data-ct-play]');
  await pU.waitForFunction(() => {
    const v = document.querySelector('.ct-pic video');
    return v && !v.paused && getComputedStyle(v).objectFit === 'contain';
  });
  const landscapeBoxU = await measureContainedVideo(pU, 480, 270);
  if (landscapeBoxU.objectFit !== 'contain') throw new Error(`landscape playing video objectFit=${landscapeBoxU.objectFit}`);
  await captureFull(pU, 'cut-landscape-u.png', 1594, 884);
  await pU.evaluate(() => { document.querySelector('.ct-pic video')?.pause(); });

  // E05d #2: Missing / null / 0 duration_sec -> 时长没读到, then resolves from preview metadata
  const nodurChecks = {};
  for (const [label, durMode] of [['missing', 'delete'], ['null', 'null'], ['zero', 'zero']]) {
    const s = JSON.parse(JSON.stringify(readyForCap));
    if (durMode === 'delete') delete s.roughcut.plan.metrics.duration_sec;
    else if (durMode === 'null') s.roughcut.plan.metrics.duration_sec = null;
    else s.roughcut.plan.metrics.duration_sec = 0;
    s.roughcut.playback = { status: 'ready', preview_artifact_id: 'art-none' };
    s.roughcut.artifacts = [];
    await mountCutWithRoutes(pU, s);
    await pU.waitForSelector('[data-design-id="cut-timeline"]');
    const info = await pU.evaluate(() => ({
      subTitle: document.querySelector('[data-ct-sub-title]')?.textContent || '',
      dockText: document.querySelector('[data-design-id="cut-bar"]')?.textContent || '',
      nodurText: document.querySelector('[data-ct-nodur]')?.textContent || '',
      axisCount: document.querySelectorAll('.ct-axis').length,
      nowCount: document.querySelectorAll('.ct-now-layer').length,
      dtCount: document.querySelectorAll('.ct-dt').length,
      changeSongDisabled: document.querySelector('[data-ct-change-song]')?.disabled ?? true,
      swEnabled: !(document.querySelector('[data-ct-sw]')?.disabled ?? true),
    }));
    if (info.subTitle.includes('0:00') || !info.subTitle.includes('按《夏夜公路》的拍子排好了，时长没读到')) {
      throw new Error(`[nodur-${label}] bad subTitle: ${info.subTitle}`);
    }
    if (info.dockText.includes('0:00') || !info.dockText.includes('时长没读到')) {
      throw new Error(`[nodur-${label}] bad dockText: ${info.dockText}`);
    }
    if (!info.nodurText.includes('时长没读到，位置先不画')) {
      throw new Error(`[nodur-${label}] missing nodur hint: ${info.nodurText}`);
    }
    if (info.axisCount !== 0 || info.nowCount !== 0 || info.dtCount !== 0) {
      throw new Error(`[nodur-${label}] must hide axis/playhead/tech bars: ${JSON.stringify(info)}`);
    }
    if (info.changeSongDisabled || !info.swEnabled) {
      throw new Error(`[nodur-${label}] controls must stay usable: ${JSON.stringify(info)}`);
    }
    nodurChecks[label] = info;
  }
  // Toggle switch while duration unknown still dispatches cut.draft
  const nodurCap = JSON.parse(JSON.stringify(readyForCap));
  nodurCap.roughcut.plan.metrics.duration_sec = null;
  nodurCap.roughcut.playback = { status: 'ready', preview_artifact_id: 'art-pv-nd' };
  nodurCap.roughcut.artifacts = [{ id: 'art-pv-nd', kind: 'preview', url: '/__test_preview_delayed.mp4' }];
  // First capture with no artifact so screenshot reliably shows the 时长没读到 state.
  const nodurStatic = JSON.parse(JSON.stringify(readyForCap));
  nodurStatic.roughcut.plan.metrics.duration_sec = null;
  nodurStatic.roughcut.playback = { status: 'unavailable', preview_artifact_id: null };
  nodurStatic.roughcut.artifacts = [];
  const nodurState = await mountCutWithRoutes(pU, nodurStatic);
  await pU.waitForSelector('[data-ct-nodur]');
  await captureFull(pU, 'cut-nodur-u.png', 1594, 884);
  await pU.click('[data-ct-sw="jcut"]');
  await pU.waitForTimeout(150);
  if (!nodurState.calls.some(c => c.op === 'cut.draft' && c.body.command?.type === 'set_technique' && c.body.command?.id === 'jcut')) {
    throw new Error('switch toggle did not dispatch cut.draft in nodur state');
  }

  // Now mount with null duration_sec AND real 52s preview -> resolves to 一共 0:52 automatically!
  await mountCutWithRoutes(pU, nodurCap);
  await pU.waitForFunction(() => {
    const t = document.querySelector('[data-ct-sub-title]')?.textContent || '';
    return t.includes('一共 0:52');
  }, { timeout: 10000 });
  const resolvedNodur = await pU.evaluate(() => ({
    subTitle: document.querySelector('[data-ct-sub-title]')?.textContent || '',
    dockText: document.querySelector('[data-design-id="cut-bar"]')?.textContent || '',
    axisCount: document.querySelectorAll('.ct-axis').length,
    nowCount: document.querySelectorAll('.ct-now-layer').length,
    dtCount: document.querySelectorAll('.ct-dt').length,
    nodurCount: document.querySelectorAll('[data-ct-nodur]').length,
    playDisabled: document.querySelector('[data-ct-play]')?.disabled,
  }));
  if (!resolvedNodur.dockText.includes('0:52') || resolvedNodur.axisCount === 0 || resolvedNodur.nowCount === 0 || resolvedNodur.dtCount === 0 || resolvedNodur.nodurCount !== 0) {
    throw new Error(`preview metadata did not resolve nodur state: ${JSON.stringify(resolvedNodur)}`);
  }

  // E05d #3: Progress stays frozen when NOT playing (paused, ended, rearranging, leave & return)
  const readProgSnap = async (page) => page.evaluate(() => {
    const tc = document.querySelector('[data-ct-tc]')?.textContent || '';
    const nowWrap = document.querySelector('[data-ct-now-wrap]');
    const nowEl = document.querySelector('[data-ct-now]');
    const v = document.querySelector('.ct-pic video');
    return {
      tc,
      hidden: nowWrap?.hidden ?? null,
      leftVar: nowEl?.style.getPropertyValue('--ct-left') || '',
      rectLeft: nowEl ? Math.round(nowEl.getBoundingClientRect().left * 10) / 10 : null,
      paused: v?.paused ?? null,
    };
  });
  // 3a: paused
  await mountCutWithRoutes(pU, readyForCap);
  await pU.waitForSelector('video');
  await pU.evaluate(() => window.__cutHandle.seek(19));
  await pU.waitForTimeout(100);
  const idlePaused0 = await readProgSnap(pU);
  await pU.waitForTimeout(2000);
  const idlePaused1 = await readProgSnap(pU);
  if (JSON.stringify(idlePaused0) !== JSON.stringify(idlePaused1)) {
    throw new Error(`paused progress moved: ${JSON.stringify(idlePaused0)} -> ${JSON.stringify(idlePaused1)}`);
  }
  // 3b: ended (use 4s landscape mp4 so real playback hits 'ended' quickly)
  await mountCutWithRoutes(pU, makeMediaSample('art-end', '/__test_preview_landscape.mp4', '/__test_poster_landscape.jpg'));
  await pU.waitForFunction(() => {
    const v = document.querySelector('video');
    return v && v.readyState >= 2 && Number.isFinite(v.duration) && v.duration > 0;
  });
  await pU.evaluate(async () => {
    const v = document.querySelector('video');
    v.muted = true;
    v.currentTime = Math.max(0, v.duration - 0.15);
    await new Promise(resolve => {
      v.addEventListener('ended', resolve, { once: true });
      v.play().catch(resolve);
    });
  });
  const idleEnded0 = await readProgSnap(pU);
  await pU.waitForTimeout(2000);
  const idleEnded1 = await readProgSnap(pU);
  if (JSON.stringify(idleEnded0) !== JSON.stringify(idleEnded1)) {
    throw new Error(`ended progress moved: ${JSON.stringify(idleEnded0)} -> ${JSON.stringify(idleEnded1)}`);
  }
  // 3c: rearranging
  await mountCutWithRoutes(pU, {
    ...readyForCap,
    stage: 'arranging',
    job: { jobId: 'j-idle', phase: 'cuts', completed: 3, total: 10, determinate: true },
    desk: { ...readyForCap.desk, steps: readyForCap.desk.steps.map(s => s.id === 'cut' ? { ...s, note: '正在重排' } : s) },
  });
  await pU.waitForSelector('video');
  await pU.evaluate(() => window.__cutHandle.seek(19));
  await pU.waitForTimeout(100);
  const idleRearr0 = await readProgSnap(pU);
  await pU.waitForTimeout(2000);
  const idleRearr1 = await readProgSnap(pU);
  if (JSON.stringify(idleRearr0) !== JSON.stringify(idleRearr1)) {
    throw new Error(`rearranging progress moved: ${JSON.stringify(idleRearr0)} -> ${JSON.stringify(idleRearr1)}`);
  }
  // 3d: leave page & come back
  await pU.evaluate(() => {
    window.__cutHandle?.dispose?.();
    const root = document.querySelector('#desk-page');
    root.innerHTML = '<div data-other-page>其他页</div>';
  });
  await pU.waitForTimeout(150);
  await mountCutWithRoutes(pU, readyForCap);
  await pU.waitForSelector('video');
  const idleBack0 = await readProgSnap(pU);
  await pU.waitForTimeout(2000);
  const idleBack1 = await readProgSnap(pU);
  if (JSON.stringify(idleBack0) !== JSON.stringify(idleBack1)) {
    throw new Error(`returned-page progress moved: ${JSON.stringify(idleBack0)} -> ${JSON.stringify(idleBack1)}`);
  }

  // Restore readyForCap at t=19 before continuing with occ/lib/state captures
  await mountCutWithRoutes(pU, readyForCap);
  await pU.waitForSelector('[data-design-id="cut-timeline"]');
  await pU.evaluate(() => window.__cutHandle.seek(19));
  await pU.waitForTimeout(120);

  // Expanded occurrence (desktop) — waveform loud/quiet colors must NOT turn all gray!
  await pU.locator('[data-ct-occ]').first().click();
  await pU.waitForSelector('[data-ct-detail="occ"]');
  await checkWaveGeometryAndColors(pU, 'desktop-occ-open');
  await captureFull(pU, 'cut-occ-u.png', 1594, 884);
  await pU.click('[data-ct-close-detail]');
  await checkWaveGeometryAndColors(pU, 'desktop-occ-closed');

  // Preset library dialog (desktop)
  await pU.click('[data-ct-open-lib]');
  await pU.waitForSelector('.ct-dialog[open]');
  await pU.screenshot({ path: path.join(cfg.evidenceDir, 'cut-lib-u.png'), fullPage: false });
  await pU.fill('input[name="presetName"]', '山路节奏');
  await pU.click('[data-ct-save-form] button[type="submit"]');
  await pU.waitForFunction(() => document.querySelector('.ct-save-ok')?.textContent?.includes('山路节奏 2'));
  await pU.keyboard.press('Escape');
  await pU.waitForFunction(() => !document.querySelector('.ct-dialog[open]'));

  // Extra states (desktop)
  for (const [name, patch, opts] of [
    ['need-shots', { stage: 'need_shots', desk: { ...readyForCap.desk, steps: stepsWithoutPlan }, roughcut: { ...readyForCap.roughcut, plan: null } }, {}],
    ['need-music', { stage: 'need_music', desk: { ...readyForCap.desk, steps: stepsWithoutPlan }, roughcut: { ...readyForCap.roughcut, plan: null } }, {}],
    ['arranging', {
      stage: 'arranging',
      job: { jobId: 'j1', phase: 'cuts', completed: 4, total: 10, determinate: true },
      desk: { ...readyForCap.desk, steps: readyForCap.desk.steps.map(s => s.id === 'cut' ? { ...s, note: '正在排' } : s) },
      roughcut: { ...readyForCap.roughcut, plan: null },
    }, {}],
    ['rearranging', {
      stage: 'arranging',
      job: { jobId: 'j2', phase: 'cuts', completed: 6, total: 18, determinate: true },
      desk: { ...readyForCap.desk, steps: readyForCap.desk.steps.map(s => s.id === 'cut' ? { ...s, note: '正在重排' } : s) },
    }, {}],
    ['failed', { stage: 'failed', desk: { ...readyForCap.desk, steps: stepsFailed }, reason: { code: 'beat_failed', message: '这首歌的拍子没分析出来，可以重来或换一首', actions: ['restart', 'change_track'] }, roughcut: { ...readyForCap.roughcut, plan: null } }, {}],
    ['speech-missing', { speech: { done: 2, missing: 2, minutes: null } }, {}],
  ]) {
    await mountCutWithRoutes(pU, { ...readyForCap, ...patch }, opts);
    if (name === 'need-shots' || name === 'need-music' || name === 'failed') {
      if ((await pU.locator('[data-design-id="cut-bar"]').count()) !== 0) {
        throw new Error(`${name} must NOT render cut-bar dock`);
      }
      const stepsTxt = await pU.textContent('[data-design-id="cut-steps"]');
      if (stepsTxt.includes('按拍子排好了')) throw new Error(`${name} step 3 must not say 按拍子排好了: ${stepsTxt}`);
    }
    if (name === 'arranging') {
      const stopCount = await pU.locator('button', { hasText: '停下' }).count();
      if (stopCount !== 1) throw new Error(`arranging must have exactly 1 停下 button, got ${stopCount}`);
      const dockTxt = await pU.textContent('[data-design-id="cut-bar"]');
      if (!dockTxt.includes('排好以后就能去精修')) throw new Error(`arranging dock note wrong: ${dockTxt}`);
    }
    if (name === 'rearranging') {
      const h2 = await pU.textContent('[data-ct-sub-title]');
      if (!h2.includes('正在重新排，第 2 步，共 3 步')) throw new Error(`rearranging heading wrong: ${h2}`);
      if (await pU.locator('[data-ct-change-song]').isEnabled()) throw new Error('换一首 must be disabled while rearranging');
      if (await pU.locator('[data-ct-sw]').first().isDisabled()) throw new Error('switches must stay enabled while rearranging');
    }
    await captureFull(pU, `cut-${name}-u.png`, 1594, 884);
  }

  // Multi-song & swap detail expanded (desktop)
  await mountCutWithRoutes(pU, multiSample);
  await pU.waitForSelector('.bm-swap');
  await checkMultiSongNoOverlap(pU, 'desktop-multi');
  await captureFull(pU, 'cut-multi-u.png', 1594, 884);
  await pU.click('.bm-swap');
  await pU.waitForSelector('[data-ct-detail="swap"]');
  await checkWaveGeometryAndColors(pU, 'desktop-swap-open');
  await checkMultiSongNoOverlap(pU, 'desktop-swap-open');
  await captureFull(pU, 'cut-swap-u.png', 1594, 884);

  // Error (unreadable 503): no 未命名作品! Use ctx title if provided, else 作品名没读到.
  await mountCutWithRoutes(pU, readyForCap, { cutShowError: { status: 503, code: 'cut_unreadable', message: '粗剪没读到，上一次存的还在' } });
  const errText = await pU.textContent('.ct-page');
  if (!errText.includes('粗剪没读到') || errText.includes('还没选歌')) throw new Error(`BE-11 failed: ${errText}`);
  if (errText.includes('未命名作品')) throw new Error(`error page must not say 未命名作品: ${errText}`);
  if (!errText.includes('作品名没读到')) throw new Error(`error page missing 作品名没读到 fallback: ${errText}`);
  await captureFull(pU, 'cut-error-u.png', 1594, 884);

  // Error with ctx.projectTitle provided -> show that title instead of fallback
  await pU.evaluate(async ({ pid, catalog }) => {
    const desk = await import('/ui/desk.js');
    const cut = await import('/pages/cut.js');
    await cut.mount({
      root: document.querySelector('#desk-page'),
      projectId: pid,
      projectTitle: '两天一夜 · 进山',
      draft: {},
      catalog,
      run: (op, args, options) => desk.run(op, args, options),
      go: () => {},
      signal: new AbortController().signal,
      onDispose: () => {},
    });
  }, { pid: cfg.pid, catalog: makeMockCatalog() });
  const errWithTitle = await pU.textContent('.ct-page');
  if (!errWithTitle.includes('两天一夜 · 进山') || errWithTitle.includes('未命名作品')) {
    throw new Error(`error page should reuse ctx title: ${errWithTitle}`);
  }

  // --- Behavioral checks ---
  // No peaks shows "波形没读到", NOT vertical lines
  const noPeaksSample = JSON.parse(JSON.stringify(readyForCap));
  noPeaksSample.roughcut.analysis[0].peaks = [];
  await mountCutWithRoutes(pU, noPeaksSample);
  await pU.waitForTimeout(150);
  const waveTxt = await pU.textContent('[data-ct-beat-map]');
  if (!waveTxt.includes('波形没读到')) throw new Error(`missing 波形没读到 fallback: ${waveTxt}`);
  if ((await pU.locator('.ct-beat-map .bm-bar-line').count()) !== 0) throw new Error('must not render empty downbeat bars');

  // Test 4 failure action sets
  for (const [code, actions, expectedLabel] of [
    ['beat_failed', ['restart', 'change_track'], '重新排'],
    ['result_unreadable', ['retry'], '重试'],
    ['unknown_track', ['change_track'], '换一首歌'],
    ['shot_too_short', ['back_to_shots', 'change_track'], '去挑镜头'],
  ]) {
    await mountCutWithRoutes(pU, { ...readyForCap, stage: 'failed', reason: { code, message: '测试原因-' + code, actions }, roughcut: { ...readyForCap.roughcut, plan: null } });
    const txt = await pU.textContent('[data-ct-stage="failed"]');
    if (!txt.includes(expectedLabel)) throw new Error(`missing action ${expectedLabel} for ${code}`);
  }

  // Music picker cancel & duplicate token dedupe
  const cancelState = await mountCutWithRoutes(pU, readyForCap, {
    draft: { musicPickerResult: { token: 'tok-cancel', cancelled: true, trackId: null } },
  });
  if (cancelState.calls.some(c => c.op === 'cut.draft')) throw new Error('cancel should not send cut.draft');

  const usedState = await mountCutWithRoutes(pU, readyForCap, {
    draft: { musicPickerResult: { token: 'tok-once', cancelled: false, trackId: 't-new' }, cutPickerIntent: { action: 'add_song' } },
  });
  if (usedState.calls.filter(c => c.op === 'cut.draft' && c.body.command?.type === 'add_song').length !== 1) {
    throw new Error('expected exactly 1 add_song');
  }
  await pU.evaluate(async ({ pid, catalog }) => {
    const desk = await import('/ui/desk.js');
    const cut = await import('/pages/cut.js');
    await cut.mount({
      root: document.querySelector('#desk-page'),
      projectId: pid,
      draft: { musicPickerResult: { token: 'tok-once', cancelled: false, trackId: 't-new' }, cutPickerIntent: { action: 'add_song' } },
      catalog,
      run: (op, args, options) => desk.run(op, args, options),
      go: () => {},
      signal: new AbortController().signal,
      onDispose: () => {},
    });
  }, { pid: cfg.pid, catalog: makeMockCatalog() });
  if (usedState.calls.filter(c => c.op === 'cut.draft' && c.body.command?.type === 'add_song').length !== 1) {
    throw new Error('duplicate token re-sent add_song');
  }

  // E05c3 regression: reload while stage==='arranging' must reflect selection.technique_overrides & selection.preset_id,
  // NOT flip switches back to the stale previous published plan!
  const arrangingOverrideSample = JSON.parse(JSON.stringify(readyForCap));
  arrangingOverrideSample.stage = 'arranging';
  arrangingOverrideSample.job = { jobId: 'j-ovr', phase: 'cuts', completed: 2, total: 10, determinate: true };
  arrangingOverrideSample.roughcut.plan.preset_id = 'trip';
  arrangingOverrideSample.roughcut.selection = {
    ...(arrangingOverrideSample.roughcut.selection || {}),
    preset_id: 'race',
    technique_overrides: { jcut: false },
  };
  const arrOvrState = await mountCutWithRoutes(pU, arrangingOverrideSample);
  const arrSw = await pU.evaluate(() => ({
    jcut: document.querySelector('[data-ct-sw="jcut"]')?.getAttribute('aria-checked'),
    pause: document.querySelector('[data-ct-sw="pause"]')?.getAttribute('aria-checked'),
    bed: document.querySelector('[data-ct-sw="bed"]')?.getAttribute('aria-checked'),
  }));
  if (arrSw.jcut !== 'false' || arrSw.pause !== 'false' || arrSw.bed !== 'true') {
    throw new Error(`arranging switch state ignored accepted selection: ${JSON.stringify(arrSw)}`);
  }
  // Clicking jcut while arranging must toggle from accepted false -> true (not stale true -> false)
  await pU.click('[data-ct-sw="jcut"]');
  await pU.waitForTimeout(120);
  const sentJcut = arrOvrState.calls.filter(c => c.op === 'cut.draft' && c.body.command?.type === 'set_technique' && c.body.command?.id === 'jcut');
  if (sentJcut.length !== 1 || sentJcut[0].body.command.enabled !== true) {
    throw new Error(`clicking jcut during arranging toggled from stale plan instead of accepted false: ${JSON.stringify(sentJcut.map(s => s.body.command))}`);
  }

  // Round 2 #18: Double-click switch then IMMEDIATELY leave page -> BOTH saves reach server!
  const leaveState = await mountCutWithRoutes(pU, readyForCap, { draftDelayMs: 120 });
  await pU.evaluate(() => {
    const sw = document.querySelector('[data-ct-sw="jcut"]');
    sw.click();
    sw.click();
    window.__cutHandle.dispose();
  });
  await pU.waitForTimeout(550);
  const sentSw = leaveState.calls.filter(c => c.op === 'cut.draft' && c.body.command?.type === 'set_technique' && c.body.command?.id === 'jcut');
  if (sentSw.length !== 2) throw new Error(`expected 2 queued saves to survive dispose, got ${sentSw.length}`);
  if (sentSw[0].body.command.enabled !== false || sentSw[1].body.command.enabled !== true) {
    throw new Error(`unexpected save sequence: ${JSON.stringify(sentSw.map(s => s.body.command))}`);
  }
  if (sentSw[1].body.expectedRevision <= sentSw[0].body.expectedRevision) {
    throw new Error(`2nd queued save did not advance revision: ${sentSw[0].body.expectedRevision} -> ${sentSw[1].body.expectedRevision}`);
  }

  // Round 2 #19: Transcription polling keeps playing <video> moving and keeps focus!
  const videoSample = JSON.parse(JSON.stringify(readyForCap));
  videoSample.speech = { done: 0, missing: 2, minutes: null };
  videoSample.roughcut.playback = { status: 'ready', preview_artifact_id: 'art-pv' };
  videoSample.roughcut.artifacts = [{ id: 'art-pv', kind: 'preview', url: '/__test_preview.mp4' }];
  await mountCutWithRoutes(pU, videoSample, { jobStatus: 'running' });
  await pU.waitForSelector('video');
  await pU.evaluate(async () => {
    const v = document.querySelector('video');
    v.muted = true;
    await v.play();
  });
  const t0 = await pU.evaluate(() => document.querySelector('video').currentTime);
  await pU.click('[data-ct-transcribe]');
  await pU.locator('[data-ct-open-lib]').focus();
  await pU.waitForTimeout(2400);
  const playCheck = await pU.evaluate(() => ({
    paused: document.querySelector('video')?.paused,
    t1: document.querySelector('video')?.currentTime || 0,
    focusedLib: document.activeElement?.hasAttribute('data-ct-open-lib'),
  }));
  if (playCheck.paused !== false || !(playCheck.t1 > t0)) {
    throw new Error(`video stopped or froze during speech poll: t0=${t0}, ${JSON.stringify(playCheck)}`);
  }
  if (!playCheck.focusedLib) throw new Error('focus was lost during speech poll');

  // Speech charge_unknown -> again: true & 428 approval modal
  await mountCutWithRoutes(pU, { ...readyForCap, speech: { done: 0, missing: 2, minutes: null } }, { transcribeMode: 'charge_unknown' });
  const spText = await pU.textContent('[data-design-id="cut-speech"]');
  if (!spText.includes('还有 2 段没转成文字') || spText.includes('0 分钟') || spText.includes('null')) {
    throw new Error(`bad speech null minutes text: ${spText}`);
  }
  await pU.click('[data-ct-transcribe]');
  await pU.waitForSelector('[data-ct-charge-unknown]');
  await pU.click('[data-ct-transcribe-again]');
  await pU.waitForTimeout(150);

  await mountCutWithRoutes(pU, { ...readyForCap, speech: { done: 0, missing: 2, minutes: 2 } }, { transcribeMode: 'approval' });
  await pU.click('[data-ct-transcribe]');
  await pU.waitForSelector('dialog[open]');
  await pU.keyboard.press('Escape');

  // Round 2 #20: cut.open 202 {opening: true}, 409 export_in_progress, 409 ambiguous_source, unregistered, missing_media
  await mountCutWithRoutes(pU, readyForCap, { withCutOpen: false, editWindow: 'dual' });
  const dockNoOpen = await pU.textContent('[data-design-id="cut-bar"]');
  if (!dockNoOpen.includes('精修还没接上') || !dockNoOpen.includes('会打开 Concat，不动原片')) throw new Error('bad dock unregistered');

  await mountCutWithRoutes(pU, readyForCap, { openMode: 'opening', editWindow: 'embedded' });
  await pU.click('[data-wf-action="open-edit"]');
  await pU.waitForFunction(() => window.__goLog.some(g => g.screen === 'edit'));

  for (const [mode, expectedWord] of [
    ['export_in_progress', '正在导出成片'],
    ['ambiguous_source', '找到了两份一样的原片'],
  ]) {
    await mountCutWithRoutes(pU, readyForCap, { openMode: mode });
    await pU.click('[data-wf-action="open-edit"]');
    await pU.waitForSelector('[data-ct-notice]');
    const nTxt = await pU.textContent('[data-ct-notice]');
    if (!nTxt.includes(expectedWord)) throw new Error(`missing error.told for ${mode}: ${nTxt}`);
    const wentEdit = await pU.evaluate(() => window.__goLog.some(g => g.screen === 'edit'));
    if (wentEdit) throw new Error(`${mode} must stay on cut page`);
  }

  // 3-song hides 加一首歌
  const threeData = JSON.parse(JSON.stringify(readyForCap));
  threeData.roughcut.plan.songs = [
    { ...baseSong, id: 's1', title: '第一首', start: 0, end: 15 },
    { ...baseSong, id: 's2', title: '第二首', start: 15, end: 30 },
    { ...baseSong, id: 's3', title: '第三首', start: 30, end: 45 },
  ];
  await mountCutWithRoutes(pU, threeData);
  if ((await pU.locator('[data-ct-add-song]').count()) !== 0) throw new Error('3 songs must hide 加一首歌');
  await cU.close();

  // --- Desktop 1920x1080 (1x): cut-d-full ---
  const { context: cD, page: pD } = await openCtx(1920, 1080, 1);
  await mountCutWithRoutes(pD, readyForCap);
  await pD.waitForSelector('[data-design-id="cut-timeline"]');
  await pD.evaluate(() => window.__cutHandle.seek(19));
  const dMetrics = await measureBlocks(pD);
  await captureFull(pD, 'cut-d-full.png', 1920, 1080);
  await cD.close();

  // --- Mobile 390x844 (2x): cut-m-full + state captures ---
  const { context: cM, page: pM } = await openCtx(390, 844, 2);
  await mountCutWithRoutes(pM, readyForCap);
  await pM.waitForSelector('[data-design-id="cut-timeline"]');
  await pM.evaluate(() => window.__cutHandle.seek(19));
  const mobChecks = await pM.evaluate(() => {
    __SHORT_TAPS_JS__
    const measureTouch = el => {
      const r = el.getBoundingClientRect();
      return {
        text: (el.textContent || el.getAttribute('aria-label') || '').trim(),
        w: Math.round(r.width),
        h: Math.round(r.height * 10) / 10,
        hitH: tapHeight(el),
      };
    };
    const btns = [...document.querySelectorAll('.ct-sub-acts .btn')].map(b => Math.round(b.getBoundingClientRect().width));
    const scrollEl = document.querySelector('.ct-tl-scroll');
    const axisVisible = getComputedStyle(document.querySelector('.ct-axis')).display !== 'none';
    const subBtns = [...document.querySelectorAll('.ct-sub-acts .btn')].map(measureTouch);
    const smallBtns = [
      ...document.querySelectorAll('.ct-presets .ct-sm'),
      document.querySelector('[data-ct-reset]'),
      ...document.querySelectorAll('.ct-sw'),
      ...document.querySelectorAll('.ct-ln .ct-look'),
      document.querySelector('[data-ct-transcribe]'),
    ].filter(Boolean).map(measureTouch);
    const crumbBtns = [...document.querySelectorAll('.wf-head .wf-crumb button')].map(measureTouch);
    const segBtns = [...document.querySelectorAll('.wf-head .wf-seg3 button')].map(measureTouch);
    const trBtn = document.querySelector('[data-ct-transcribe]');
    const dotBoxes = [...document.querySelectorAll('.ct-dt button')].map(b => {
      const r = b.getBoundingClientRect();
      const row = b.closest('.ct-ln');
      const swR = row?.querySelector('.ct-sw')?.getBoundingClientRect();
      const lookR = row?.querySelector('.ct-look')?.getBoundingClientRect();
      const cx = r.left + r.width / 2;
      const inMiddle = Boolean(swR && lookR && cx > swR.right + 1 && cx < lookR.left - 1);
      return {
        occ: b.dataset.ctOcc || '',
        h: Math.round(r.height * 10) / 10,
        hitH: tapHeight(b),
        inMiddle,
        afterTop: getComputedStyle(b, '::after').top,
        afterBottom: getComputedStyle(b, '::after').bottom,
        afterLeft: getComputedStyle(b, '::after').left,
        afterRight: getComputedStyle(b, '::after').right,
      };
    });
    const shorts = shortTaps('.ct-fs button, .ct-dt button');
    return {
      btnWidths: btns,
      tlOverflow: scrollEl ? scrollEl.scrollWidth > scrollEl.clientWidth + 1 : false,
      axisVisible,
      subBtns,
      smallBtns,
      crumbBtns,
      segBtns,
      dotBoxes,
      shorts,
      trW: trBtn ? Math.round(trBtn.getBoundingClientRect().width) : 0,
    };
  });
  if (mobChecks.btnWidths.some(w => w > 180)) throw new Error(`mobile sub buttons stretched: ${mobChecks.btnWidths}`);
  if (mobChecks.tlOverflow) throw new Error('mobile timeline must not overflow horizontally');
  if (mobChecks.axisVisible) throw new Error('mobile timeline must hide axis row');
  for (const b of mobChecks.subBtns) {
    if (Math.abs(b.h - 38) > 1) throw new Error(`mobile sub button drawn height must be 38px: ${JSON.stringify(b)}`);
    if (b.hitH < 40) throw new Error(`mobile sub button hit height < 40px: ${JSON.stringify(b)}`);
  }
  for (const b of mobChecks.smallBtns) {
    if (Math.abs(b.h - 32) > 1) throw new Error(`mobile small button drawn height must be 32px: ${JSON.stringify(b)}`);
    if (b.hitH < 40) throw new Error(`mobile small button hit height < 40px: ${JSON.stringify(b)}`);
  }
  for (const b of mobChecks.crumbBtns) {
    if (b.hitH < 40) throw new Error(`mobile wf-crumb button hit height < 40px: ${JSON.stringify(b)}`);
  }
  for (const b of mobChecks.segBtns) {
    if (Math.abs(b.h - 32) > 1) throw new Error(`mobile wf-seg3 button drawn height must be 32px: ${JSON.stringify(b)}`);
    if (b.hitH < 40) throw new Error(`mobile wf-seg3 button hit height < 40px: ${JSON.stringify(b)}`);
  }
  if (mobChecks.dotBoxes.length !== 23) throw new Error(`mobile marker count must be 23, got ${mobChecks.dotBoxes.length}`);
  for (const d of mobChecks.dotBoxes) {
    if (Math.abs(d.h - 16) > 0.5) throw new Error(`mobile marker visual height must be 16px: ${JSON.stringify(d)}`);
    if (d.afterTop !== '-12px' || d.afterBottom !== '-12px' || d.afterLeft !== '0px' || d.afterRight !== '0px') {
      throw new Error(`mobile marker ::after must expand +-12px vertically only: ${JSON.stringify(d)}`);
    }
    if (d.hitH < 16) throw new Error(`mobile marker tap height < 16px: ${JSON.stringify(d)}`);
    if (d.inMiddle && d.hitH < 40) throw new Error(`mobile middle marker tap height < 40px: ${JSON.stringify(d)}`);
  }
  if (!mobChecks.dotBoxes.some(d => d.inMiddle)) {
    throw new Error('mobile marker check expected at least one middle marker');
  }
  if (Math.abs(mobChecks.trW - 76) > 1) throw new Error(`mobile 重新转写 width must be 76px, got ${mobChecks.trW}`);
  const waveCheckMobile = await checkWaveGeometryAndColors(pM, 'mobile-ready');

  const mMetrics = await measureBlocks(pM);
  const playheadHiddenM = await pM.evaluate(() => {
    const el = document.querySelector('.ct-now-layer');
    return el ? getComputedStyle(el).display === 'none' : true;
  });
  if (!playheadHiddenM) throw new Error('mobile timeline must hide .ct-now-layer playhead');
  await captureFull(pM, 'cut-m-full.png', 390, 844);

  // Mobile primary route: tap "看第 1 处" then "下一处" through every occurrence of duck (6) & pause (6),
  // asserting every tapped button has tapHeight >= 40px at the 390x844 phone viewport.
  const walkTechMobile = async (techId, techName, expectedCount) => {
    const firstTapH = await pM.evaluate((id) => {
      __SHORT_TAPS_JS__
      const btn = document.querySelector(`[data-ct-tech-row="${id}"] [data-ct-first]`);
      return btn && !btn.disabled ? tapHeight(btn) : 0;
    }, techId);
    if (firstTapH < 40) {
      throw new Error(`mobile ${techName} 看第 1 处 tap height < 40px: ${firstTapH}`);
    }
    await pM.locator(`[data-ct-tech-row="${techId}"] [data-ct-first]`).click();
    await pM.waitForSelector('[data-ct-detail="occ"]');
    const seen = [];
    for (let step = 1; step <= expectedCount; step++) {
      const info = await pM.evaluate(({ id, step }) => {
        __SHORT_TAPS_JS__
        const eyebrow = document.querySelector('[data-ct-detail="occ"] .ct-detail-eyebrow')?.textContent?.trim() || '';
        const active = [...document.querySelectorAll(`[data-ct-tech-row="${id}"] [data-ct-occ][aria-current="true"]`)].map(el => el.dataset.ctOcc || '');
        const navBtns = [...document.querySelectorAll('[data-ct-detail="occ"] [data-ct-nav-occ]')];
        const nextBtn = navBtns.find(b => b.textContent.trim() === '下一处') || null;
        return {
          eyebrow,
          active,
          nextDisabled: nextBtn ? nextBtn.disabled : null,
          nextTapH: nextBtn && !nextBtn.disabled ? tapHeight(nextBtn) : 0,
        };
      }, { id: techId, step });
      const expectedEyebrow = `${techName} · 第 ${step} / ${expectedCount} 处`;
      if (info.eyebrow !== expectedEyebrow) {
        throw new Error(`mobile ${techName} step ${step} eyebrow mismatch: ${info.eyebrow} vs ${expectedEyebrow}`);
      }
      if (info.active.length !== 1 || !info.active[0]) {
        throw new Error(`mobile ${techName} step ${step} expected 1 active marker: ${JSON.stringify(info.active)}`);
      }
      if (seen.includes(info.active[0])) {
        throw new Error(`mobile ${techName} step ${step} repeated marker: ${info.active[0]}`);
      }
      seen.push(info.active[0]);
      if (step < expectedCount) {
        if (info.nextDisabled !== false) {
          throw new Error(`mobile ${techName} step ${step} 下一处 must be enabled`);
        }
        if (info.nextTapH < 40) {
          throw new Error(`mobile ${techName} step ${step} 下一处 tap height < 40px: ${info.nextTapH}`);
        }
        await pM.locator('[data-ct-detail="occ"] [data-ct-nav-occ]', { hasText: '下一处' }).click();
      } else if (info.nextDisabled !== true) {
        throw new Error(`mobile ${techName} last step ${step} 下一处 must be disabled`);
      }
    }
    if (seen.length !== expectedCount) {
      throw new Error(`mobile ${techName} walked ${seen.length}/${expectedCount}`);
    }
    await pM.click('[data-ct-close-detail]');
    await pM.waitForFunction(() => !document.querySelector('[data-ct-detail="occ"]'));
  };
  await walkTechMobile('duck', '说话时压低音乐', 6);
  await walkTechMobile('pause', '停顿处切', 6);

  await mountCutWithRoutes(pM, makeMediaSample('art-port-m', '/__test_preview_portrait.mp4', '/__test_poster_portrait.jpg'));
  await pM.waitForFunction(() => {
    const v = document.querySelector('.ct-pic video');
    return v && v.readyState >= 2 && v.videoWidth === 270 && v.videoHeight === 480;
  });
  const portraitBoxM = await measureContainedVideo(pM, 270, 480);
  if (portraitBoxM.objectFit !== 'contain') throw new Error(`mobile portrait objectFit=${portraitBoxM.objectFit}`);
  await captureFull(pM, 'cut-portrait-m.png', 390, 844);

  await mountCutWithRoutes(pM, nodurStatic);
  await pM.waitForSelector('[data-ct-nodur]');
  await captureFull(pM, 'cut-nodur-m.png', 390, 844);

  // Restore readyForCap on mobile before occ/lib captures
  await mountCutWithRoutes(pM, readyForCap);
  await pM.waitForSelector('[data-design-id="cut-timeline"]');
  await pM.evaluate(() => window.__cutHandle.seek(19));

  await pM.locator('[data-ct-occ]').first().click();
  await pM.waitForSelector('[data-ct-detail="occ"]');
  await checkWaveGeometryAndColors(pM, 'mobile-occ-open');
  await captureFull(pM, 'cut-occ-m.png', 390, 844);
  await pM.click('[data-ct-close-detail]');

  await pM.click('[data-ct-open-lib]');
  await pM.waitForSelector('.ct-dialog[open]');
  await pM.screenshot({ path: path.join(cfg.evidenceDir, 'cut-lib-m.png'), fullPage: false });
  await pM.keyboard.press('Escape');

  for (const [name, patch] of [
    ['need-shots', { stage: 'need_shots', desk: { ...readyForCap.desk, steps: stepsWithoutPlan }, roughcut: { ...readyForCap.roughcut, plan: null } }],
    ['need-music', { stage: 'need_music', desk: { ...readyForCap.desk, steps: stepsWithoutPlan }, roughcut: { ...readyForCap.roughcut, plan: null } }],
    ['arranging', {
      stage: 'arranging',
      job: { jobId: 'j1', phase: 'cuts', completed: 4, total: 10, determinate: true },
      desk: { ...readyForCap.desk, steps: readyForCap.desk.steps.map(s => s.id === 'cut' ? { ...s, note: '正在排' } : s) },
      roughcut: { ...readyForCap.roughcut, plan: null },
    }],
    ['rearranging', {
      stage: 'arranging',
      job: { jobId: 'j2', phase: 'cuts', completed: 6, total: 18, determinate: true },
      desk: { ...readyForCap.desk, steps: readyForCap.desk.steps.map(s => s.id === 'cut' ? { ...s, note: '正在重排' } : s) },
    }],
    ['failed', { stage: 'failed', desk: { ...readyForCap.desk, steps: stepsFailed }, reason: { code: 'beat_failed', message: '这首歌的拍子没分析出来，可以重来或换一首', actions: ['restart', 'change_track'] }, roughcut: { ...readyForCap.roughcut, plan: null } }],
    ['speech-missing', { speech: { done: 2, missing: 2, minutes: null } }],
  ]) {
    await mountCutWithRoutes(pM, { ...readyForCap, ...patch });
    await captureFull(pM, `cut-${name}-m.png`, 390, 844);
  }

  await mountCutWithRoutes(pM, multiSample);
  await pM.waitForSelector('.bm-swap');
  await checkMultiSongNoOverlap(pM, 'mobile-multi');
  await captureFull(pM, 'cut-multi-m.png', 390, 844);
  await pM.click('.bm-swap');
  await pM.waitForSelector('[data-ct-detail="swap"]');
  await checkWaveGeometryAndColors(pM, 'mobile-swap-open');
  await checkMultiSongNoOverlap(pM, 'mobile-swap-open');
  await captureFull(pM, 'cut-swap-m.png', 390, 844);

  await mountCutWithRoutes(pM, readyForCap, { cutShowError: { status: 503, code: 'cut_unreadable', message: '粗剪没读到，上一次存的还在' } });
  await captureFull(pM, 'cut-error-m.png', 390, 844);
  await cM.close();

  await browser.close();
  if (mobChecks.shorts.length !== 0) throw new Error(`mobile cut shortTaps non-empty: ${JSON.stringify(mobChecks.shorts)}`);
  console.log(JSON.stringify({ ok: true, uMetrics, dMetrics, mMetrics, uiChecks, waveCheckDesktop, waveCheckRealAudio, waveCheckMobile, mobChecks, playheadCheckDesktop, portraitBoxU, landscapeBoxU, portraitBoxM, nodurChecks, resolvedNodur }));
})().catch(e => { console.error(e); process.exit(1); });
"""
        cfg = {
            "origin": origin,
            "pid": pid,
            "cookieName": cookie_name,
            "cookieValue": cookie_value,
            "executable": executable,
            "evidenceDir": str(evidence_dir),
            "ready": sample_ready,
            "realPeaks": real_peaks,
            "thumbs": thumb_b64,
            "previewPath": str(preview_mp4),
            "portraitPath": str(portrait_mp4),
            "landscapePath": str(landscape_mp4),
            "portraitPoster": portrait_poster_b64,
            "landscapePoster": landscape_poster_b64,
        }
        cfg_path = tmp_path / "cut_capture_cfg.json"
        write_json_atomic(cfg_path, cfg)
        proc = subprocess.run([node, "-e", script.replace("__SHORT_TAPS_JS__", SHORT_TAPS_JS), module, str(cfg_path)], capture_output=True, text=True, timeout=240)
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        assert out["ok"] is True
        assert out["uMetrics"]["pageH"] == 1312, f"u pageH changed: {out['uMetrics']['pageH']}"
        assert out["dMetrics"]["pageH"] == 1417, f"d pageH changed: {out['dMetrics']['pageH']}"
        assert out["mMetrics"]["pageH"] == 1815, f"m pageH changed: {out['mMetrics']['pageH']}"
        _assert_four_corner_colors(evidence_dir / "cut-portrait-u.png", out["portraitBoxU"], "cut-portrait-u")
        _assert_four_corner_colors(evidence_dir / "cut-landscape-u.png", out["landscapeBoxU"], "cut-landscape-u")
        _assert_four_corner_colors(evidence_dir / "cut-portrait-m.png", out["portraitBoxM"], "cut-portrait-m")
        write_json_atomic(evidence_dir / "metrics.json", out)
        print("METRICS_JSON=" + json.dumps(out, ensure_ascii=False))
        for name in (
            "cut-u-full.png", "cut-d-full.png", "cut-m-full.png",
            "cut-portrait-u.png", "cut-portrait-m.png", "cut-nodur-u.png", "cut-nodur-m.png",
            "cut-occ-u.png", "cut-occ-m.png", "cut-swap-u.png", "cut-swap-m.png",
            "cut-lib-u.png", "cut-lib-m.png", "cut-multi-u.png", "cut-multi-m.png",
            "cut-rearranging-u.png", "cut-rearranging-m.png",
            "cut-speech-missing-u.png", "cut-speech-missing-m.png",
            "cut-error-u.png", "cut-error-m.png",
        ):
            assert (evidence_dir / name).is_file(), f"missing screenshot {name}"


def test_cut_mode_switch_and_gap_positions(tmp_path):
    node, module, executable = _resolve_playwright()
    preview_mp4 = tmp_path / "c4_preview.mp4"
    _make_synth_video(preview_mp4, duration_sec=32.0, color="0x2d4a5c", fps=5)
    js = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import {createRequire} from 'node:module';

const require = createRequire(import.meta.url);
const {chromium} = require(process.argv[2]);
const execPath = process.argv[3] || undefined;
const PREVIEW_MP4 = fs.readFileSync(process.argv[4]);

const STATIC = path.resolve('studio/static');
const TY_TOKENS = path.resolve('design/generated/typography-tokens.css');
const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.json': 'application/json',
};

function makeThumbSvg(bg, fg, label) {
  return `<svg xmlns="http://www.w3.org/2000/svg" width="480" height="270">` +
    `<rect width="480" height="270" fill="${bg}"/>` +
    `<rect x="20" y="20" width="440" height="230" rx="14" fill="${fg}" fill-opacity="0.22"/>` +
    `<text x="240" y="148" font-family="sans-serif" font-size="30" fill="${fg}" text-anchor="middle">${label}</text>` +
    `</svg>`;
}

const THUMB_SVGS = {
  'c-1': makeThumbSvg('#3c4f44', '#f3ead9', '沿山脊往上走'),
  'c-2': makeThumbSvg('#2d4a5c', '#e6f2fa', '山谷和河'),
  'c-3': makeThumbSvg('#344e5e', '#e7f4fb', '湖边推车'),
  'c-4': makeThumbSvg('#2a555e', '#dff5f8', '湖上划船'),
  'c-5': makeThumbSvg('#8a4b2c', '#ffe6c2', '码头日落'),
  'c-6': makeThumbSvg('#36523a', '#e4f4de', '林间路'),
  'c-7': makeThumbSvg('#43546b', '#ebf2fa', '云从山口过'),
};
const THUMBS = Object.fromEntries(
  Object.entries(THUMB_SVGS).map(([k, svg]) => [k, 'data:image/svg+xml;base64,' + Buffer.from(svg).toString('base64')])
);

const RAW_INDEX = fs.readFileSync(path.join(STATIC, 'index.html'), 'utf-8');
const SHELL_HTML = RAW_INDEX.replace(/<script\s+type="module"\s+src="\/app\.js"><\/script>\s*/i, '');

const server = http.createServer((req, res) => {
  const urlPath = (req.url || '/').split('?')[0];
  if (urlPath === '/' || urlPath === '/index.html') {
    res.writeHead(200, {'Content-Type': MIME['.html']});
    res.end(SHELL_HTML);
    return;
  }
  if (urlPath === '/typography-tokens.css') {
    res.writeHead(200, {'Content-Type': MIME['.css']});
    res.end(fs.readFileSync(TY_TOKENS));
    return;
  }
  if (urlPath === '/__test_preview.mp4') {
    const total = PREVIEW_MP4.length;
    const range = req.headers.range;
    if (range) {
      const m = /^bytes=(\d+)-(\d*)$/.exec(range);
      if (m) {
        const start = Number(m[1]);
        const end = m[2] ? Math.min(total - 1, Number(m[2])) : total - 1;
        res.writeHead(206, {
          'Content-Type': 'video/mp4',
          'Accept-Ranges': 'bytes',
          'Content-Range': `bytes ${start}-${end}/${total}`,
          'Content-Length': String(end - start + 1),
        });
        res.end(PREVIEW_MP4.subarray(start, end + 1));
        return;
      }
    }
    res.writeHead(200, {
      'Content-Type': 'video/mp4',
      'Accept-Ranges': 'bytes',
      'Content-Length': String(total),
    });
    res.end(PREVIEW_MP4);
    return;
  }
  if (urlPath.startsWith('/__test_thumb/') && urlPath.endsWith('.svg')) {
    const id = urlPath.slice('/__test_thumb/'.length, -4);
    if (THUMB_SVGS[id]) {
      res.writeHead(200, {'Content-Type': MIME['.svg']});
      res.end(THUMB_SVGS[id]);
      return;
    }
  }
  if (urlPath === '/favicon.ico') {
    res.writeHead(204);
    res.end();
    return;
  }
  const safe = path.normalize(urlPath).replace(/^(\.\.(\/|\\|$))+/, '');
  const full = path.join(STATIC, safe);
  if (full.startsWith(STATIC) && fs.existsSync(full) && fs.statSync(full).isFile()) {
    const ext = path.extname(full);
    res.writeHead(200, {'Content-Type': MIME[ext] || 'application/octet-stream'});
    fs.createReadStream(full).pipe(res);
    return;
  }
  res.writeHead(404);
  res.end('not found');
});

await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const {port} = server.address();
const BASE_URL = `http://127.0.0.1:${port}`;

const CATALOG = [
  'cut.show', 'cut.draft', 'cut.open', 'edit.show', 'jobs.show', 'jobs.stop', 'assets.thumbnail',
].map(op => ({op, authorization: 'browser', cost: false, stoppable: false, resumable: false}));

function makeBoardShow({status = 'ready', planRevision = 2, gapMap = {}, allMissing = false, stage = 'ready', job = null} = {}) {
  const base = [
    {no: 1, id: 'hs_1', title: '天刚亮就出门', aid: 'c-1', label: '沿山脊往上走', a: 1200, b: 5400, len: 4200},
    {no: 2, id: 'hs_2', title: '第一眼看见河', aid: 'c-2', label: '山谷和河', a: 3000, b: 9000, len: 6000},
    {no: 3, id: 'hs_3', title: '在湖边停下', aid: 'c-3', label: '湖边推车', a: 0, b: 5100, len: 5100},
    {no: 4, id: 'hs_4', title: '有人划船过来', aid: 'c-4', label: '湖上划船', a: 2000, b: 5800, len: 3800},
    {no: 5, id: 'hs_5', title: '天黑前赶到码头', aid: 'c-5', label: '码头日落', a: 0, b: 4600, len: 4600},
    {no: 6, id: 'hs_6', title: '第二天走林子', aid: 'c-6', label: '林间路', a: 1000, b: 6000, len: 5000},
    {no: 7, id: 'hs_7', title: '回头再看一眼', aid: 'c-7', label: '云从山口过', a: 2000, b: 5400, len: 3400},
  ];
  let cursor = 0;
  const slots = [];
  const clips = [];
  const gaps = [];
  for (const s of base) {
    const g = allMissing ? (gapMap[s.no] || {code: 'unselected', reason: '还没有选素材'}) : gapMap[s.no];
    if (g) {
      const dur = s.len;
      const entry = {
        no: s.no, shot_no: s.no, shot_id: s.id, status: 'gap', title: s.title,
        timeline_start_ms: cursor, timeline_end_ms: cursor + dur, duration_ms: dur,
        start: cursor / 1000, end: (cursor + dur) / 1000, duration: dur / 1000,
        reason_code: g.code, reason: g.reason, action: g.action || '换一段',
      };
      slots.push(entry);
      gaps.push(entry);
      cursor += dur;
    } else {
      const dur = s.b - s.a;
      const entry = {
        no: s.no, shot_no: s.no, shot_id: s.id, status: 'clip', title: s.title,
        asset_id: s.aid, asset_version: 1, label: s.label,
        source_start_ms: s.a, source_end_ms: s.b,
        timeline_start_ms: cursor, timeline_end_ms: cursor + dur, duration_ms: dur,
        start: cursor / 1000, end: (cursor + dur) / 1000, duration: dur / 1000,
      };
      slots.push(entry);
      clips.push(entry);
      cursor += dur;
    }
  }
  const board = {
    version: 3,
    handoffJobId: 'job-c4-1',
    empty: false,
    allMissing: allMissing || clips.length === 0,
    emptyMessage: null,
    slots,
    clips,
    gaps,
    metrics: {total_duration_ms: cursor, duration_sec: cursor / 1000, shot_count: slots.length, clip_count: clips.length, gap_count: gaps.length, song_count: 0},
  };
  const isReady = status === 'ready' && !board.allMissing && planRevision != null;
  const doneNote = gaps.length === 0 ? `${clips.length} 镜` : `${clips.length} 镜，缺 ${gaps.length} 镜`;
  let cutNote = '按分镜待排';
  let cutState = 'now';
  let editState = 'todo';
  if (status === 'arranging') {
    cutNote = '正在排';
  } else if (board.allMissing) {
    cutNote = '缺素材';
  } else if (isReady) {
    cutNote = '按分镜排好了';
    cutState = 'done';
    editState = 'now';
  }
  const cutStep = {id: 'cut', title: '按分镜摆', note: cutNote, state: cutState};
  if (!board.allMissing && status !== 'arranging') cutStep.doneNote = doneNote;

  return {
    desk: {
      projectId: 'proj-cut-c4',
      title: '两天一夜进山',
      workspaceLabel: '周末去山里',
      sourceMode: 'workspace',
      steps: [
        {id: 'assets', title: '素材', note: '12 段视频', state: 'done', thumb: '/__test_thumb/c-1.svg'},
        {id: 'shots', title: '挑镜头', note: '分镜已选', state: 'done', thumb: '/__test_thumb/c-3.svg'},
        cutStep,
        {id: 'edit', title: '精修', note: '还没开始', state: editState},
        {id: 'film', title: '成片', note: '还没有', state: 'todo'},
      ],
    },
    mode: 'board',
    availableModes: ['board', 'music'],
    stage,
    board,
    roughcut: {
      revision: 3,
      project_revision: 1,
      status,
      mode: 'board',
      available_modes: ['board', 'music'],
      plan_revision: planRevision,
      source_summary: {selection_digest: 'a'.repeat(64), selection_confirmed: true, selected_shot_count: 7},
      plan: {schema_version: 'roughcut_board_plan_v1', mode: 'board', ...board},
      playback: isReady ? {status: 'ready', preview_artifact_id: 'art-c4-pv'} : {status: 'unavailable', preview_artifact_id: null},
      artifacts: isReady ? [{id: 'art-c4-pv', kind: 'preview', url: '/__test_preview.mp4'}] : [],
      display: {draft_allowed: clips.length > 0 && planRevision != null, draft_blockers: []},
    },
    presets: null,
    capabilities: {selected: {can_generate: true}},
    shots: [],
    track: null,
    job,
    speech: {done: 0, missing: 0, minutes: 0},
    reason: null,
  };
}

async function checkLayoutAndCapture(page, name, width, height, {checkMobile44 = false} = {}) {
  await page.setViewportSize({width, height});
  await page.waitForTimeout(200);
  const audit = await page.evaluate((need44) => {
    const overflow = document.documentElement.scrollWidth > window.innerWidth + 1;
    const shortBtns = [];
    if (need44) {
      const scope = document.querySelector('#desk-page');
      for (const el of scope.querySelectorAll('button')) {
        if (el.disabled || el.offsetParent === null) continue;
        if (el.closest('.wf-head') || el.closest('.wf-steps')) continue;
        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        let h = r.height;
        const aft = getComputedStyle(el, '::after');
        if (aft && aft.content && aft.content !== 'none' && aft.position === 'absolute') {
          const ah = parseFloat(aft.height);
          if (Number.isFinite(ah) && ah > h) h = ah;
        }
        if (h < 43.5) {
          shortBtns.push({text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 20), h: Math.round(h), cls: el.className});
        }
      }
    }
    return {overflow, shortBtns};
  }, checkMobile44);
  assert.equal(audit.overflow, false, `${name}: horizontal overflow at ${width}px`);
  if (checkMobile44) {
    assert.deepEqual(audit.shortBtns, [], `${name}: mobile buttons < 44px: ${JSON.stringify(audit.shortBtns)}`);
  }
  const buf = await page.screenshot({animations: 'disabled', fullPage: true});
  console.log(`PNG ${name} ${buf.toString('base64')}`);
}

const errors = [];
let browser;
try {
  browser = await chromium.launch({headless: true, executablePath: execPath});
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push(`pageerror:${e.message}`));
  page.on('console', m => { if (m.type() === 'error' && !m.text().includes('status of 409')) errors.push(`console:${m.text()}`); });

  let curData = makeBoardShow({
    gapMap: {
      2: {code: 'conflict', reason: '网页和电脑选的不一样'},
      4: {code: 'withdrawn', reason: '这段素材已撤回'},
      6: {code: 'offline', reason: '素材盘没插上'},
    },
  });
  let showCount = 0;
  const draftCalls = [];
  let failOpenStale = false;
  let failDraftStale = false;

  await page.route('**/api/desk/run/*', async route => {
    const op = new URL(route.request().url()).pathname.split('/').pop();
    const body = route.request().postDataJSON() || {};
    if (op === 'cut.show') {
      showCount += 1;
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: curData})});
    }
    if (op === 'edit.show') {
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {window: 'embedded'}})});
    }
    if (op === 'assets.thumbnail') {
      const imgs = (body.assetVersions || []).map(r => ({assetId: r.assetId, version: r.version, state: THUMBS[r.assetId] ? 'ready' : 'missing', src: THUMBS[r.assetId]}));
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {images: imgs}})});
    }
    if (op === 'cut.draft') {
      draftCalls.push(body);
      if (failDraftStale) {
        failDraftStale = false;
        curData.roughcut.revision += 1;
        return route.fulfill({status: 409, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'roughcut_inputs_stale', message: '分镜有更新，请重新排'}})});
      }
      curData.roughcut.status = 'ready';
      curData.roughcut.plan_revision = 3;
      curData.roughcut.revision += 1;
      return route.fulfill({status: 202, contentType: 'application/json', body: JSON.stringify({ok: true, data: {jobId: 'job-cut-1', revision: curData.roughcut.revision, status: 'queued'}})});
    }
    if (op === 'cut.open') {
      if (failOpenStale) {
        failOpenStale = false;
        return route.fulfill({status: 409, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'cut_not_ready', message: '分镜改过了，先重新排一次'}})});
      }
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {opening: true}})});
    }
    return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {}})});
  });

  await page.goto(BASE_URL, {waitUntil: 'networkidle'});

  async function mountCut() {
    await page.evaluate(async ({catalog}) => {
      const {configureDesk, run} = await import('/ui/desk.js');
      configureDesk('tok-cut', catalog);
      for (const b of document.querySelectorAll('.nav [data-nav]')) {
        b.setAttribute('aria-current', b.dataset.nav === 'projects' ? 'page' : 'false');
      }
      document.querySelector('.topbar')?.setAttribute('hidden', '');
      document.querySelector('#review-screen')?.setAttribute('hidden', '');
      const deskPage = document.querySelector('#desk-page');
      deskPage.hidden = false;
      deskPage.replaceChildren();
      if (window.__ctDispose) { try { window.__ctDispose(); } catch {} }
      const mod = await import('/pages/cut.js');
      const ac = new AbortController();
      window.__ctNav = [];
      const h = await mod.mount({
        root: deskPage,
        projectId: 'proj-cut-c4',
        catalog,
        signal: ac.signal,
        draft: {},
        run,
        go: (target, params) => { window.__ctNav.push({target, params}); },
      });
      window.__ctDispose = () => { ac.abort(); h?.dispose?.(); };
    }, {catalog: CATALOG});
    await page.waitForTimeout(350);
  }

  // 1. State: gaps & onegap
  await mountCut();
  assert.equal(await page.locator('.nav [data-nav="projects"]').getAttribute('aria-current'), 'page');
  const cutStepsText = await page.locator('.wf-steps li').allInnerTexts();
  assert.ok(cutStepsText[0].includes('素材') && cutStepsText[1].includes('挑镜头') && cutStepsText[2].includes('按分镜摆'), `cut steps missing names: ${JSON.stringify(cutStepsText)}`);
  assert.equal(await page.locator('[data-ct-play]').isDisabled(), false, 'ready board cut play button must be enabled');
  assert.equal(await page.locator('[data-wf-action="play-start"]').isDisabled(), false, 'ready board cut 从头播一遍 must be enabled');
  const subTxt = await page.locator('[data-design-id="cut-sub"]').innerText();
  assert.ok(subTxt.includes('按分镜摆好了，一共 0:32'));
  assert.ok(subTxt.includes('7 镜，3 镜先空着，时间给它留着。'));
  assert.equal(await page.locator('.ct-board-gaps li').count(), 3);
  assert.equal(await page.locator('.ct-fs.ct-bd button.ct-gap').count(), 3);
  await checkLayoutAndCapture(page, '1440-cut-gaps', 1440, 900);
  await checkLayoutAndCapture(page, '390-cut-gaps', 390, 844, {checkMobile44: true});

  // Click gap slot 4 -> onegap state
  await page.setViewportSize({width: 1440, height: 900});
  await page.locator('[data-ct-board-slot="4"]').click();
  await page.waitForTimeout(150);
  assert.ok((await page.locator('[data-ct-stage-gap]').innerText()).includes('第 4 镜先空着'));
  assert.ok((await page.locator('[data-ct-stage-gap]').innerText()).includes('这段素材已撤回，留 3.8 秒'));
  assert.ok((await page.locator('[data-ct-tc]').innerText()).includes('第 4 镜'));
  assert.ok((await page.locator('[data-ct-board-tl-title]').innerText()).includes('第 4 镜，有人划船过来'));
  await checkLayoutAndCapture(page, '1440-cut-onegap', 1440, 900);
  await checkLayoutAndCapture(page, '390-cut-onegap', 390, 844, {checkMobile44: true});

  // Test gap list buttons: 去选一个 -> board(shot 2), 再看一次 -> cut.show (0 cut.draft writes!)
  await page.setViewportSize({width: 1440, height: 900});
  const showsBefore = showCount;
  const draftsBefore = draftCalls.length;
  await page.locator('[data-ct-gap-act="refresh"]').click();
  await page.waitForTimeout(200);
  assert.ok(showCount > showsBefore, '再看一次 must re-read cut.show');
  assert.equal(draftCalls.length, draftsBefore, '再看一次 must not write');
  await page.locator('[data-ct-gap-shot-no="2"]').click();
  const nav1 = await page.evaluate(() => window.__ctNav);
  assert.equal(nav1.at(-1).target, 'board');
  assert.equal(nav1.at(-1).params.draft.focusShotNo, 2);

  // Test archive_config_unreadable / location_unregistered -> 去设置 -> settings
  curData = makeBoardShow({
    gapMap: {
      1: {code: 'archive_config_unreadable', reason: '素材盘的记录读不了'},
      2: {code: 'location_unregistered', reason: '这块盘还没登记'},
      3: {code: 'unselected', reason: '还没有选素材'},
    },
  });
  await mountCut();
  await page.locator('[data-ct-gap-act="settings"]').first().click();
  const navSet = await page.evaluate(() => window.__ctNav);
  assert.equal(navSet.at(-1).target, 'settings');
  assert.ok((await page.locator('.ct-board-gaps').innerText()).includes('去选'));

  // 2. State: before (board_preview) + clicking 开始粗剪 sends arrange_board with live selectionDigest
  curData = makeBoardShow({
    status: 'board_preview',
    planRevision: null,
    gapMap: {
      2: {code: 'conflict', reason: '网页和电脑选的不一样'},
      4: {code: 'withdrawn', reason: '这段素材已撤回'},
      6: {code: 'offline', reason: '素材盘没插上'},
    },
  });
  await mountCut();
  assert.ok((await page.locator('[data-design-id="cut-sub"]').innerText()).includes('照分镜摆好了，一共 0:32'));
  assert.ok((await page.locator('[data-design-id="cut-bar"]').innerText()).includes('开始粗剪'));
  await checkLayoutAndCapture(page, '1440-cut-before', 1440, 900);
  await checkLayoutAndCapture(page, '390-cut-before', 390, 844, {checkMobile44: true});

  await page.setViewportSize({width: 1440, height: 900});
  await page.locator('[data-wf-action="start-board"]').click();
  await page.waitForTimeout(200);
  assert.equal(draftCalls.at(-1).command.type, 'arrange_board');
  assert.equal(draftCalls.at(-1).selectionDigest, 'a'.repeat(64));

  // 3. State: ok (0 gaps -> no right column, full width player) + cut.open 409 cut_not_ready
  curData = makeBoardShow({gapMap: {}});
  await mountCut();
  assert.equal(await page.locator('.ct-board-gaps').count(), 0, 'ok state must hide gap list');
  assert.equal(await page.locator('.ct-two.ct-full').count(), 1, 'ok state must expand player');
  assert.equal(await page.locator('[data-ct-play]').isDisabled(), false, 'ok state play button must be enabled');
  assert.equal(await page.locator('[data-wf-action="play-start"]').isDisabled(), false, 'ok state 从头播一遍 must be enabled');
  assert.ok((await page.locator('[data-design-id="cut-sub"]').innerText()).includes('7 镜都有画面，起止和分镜里选的一样。'));
  await checkLayoutAndCapture(page, '1440-cut-ok', 1440, 900);
  await checkLayoutAndCapture(page, '390-cut-ok', 390, 844, {checkMobile44: true});

  await page.setViewportSize({width: 1440, height: 900});
  failOpenStale = true;
  await page.locator('[data-wf-action="open-edit"]').click();
  await page.waitForTimeout(200);
  assert.ok((await page.locator('[data-ct-notice]').innerText()).includes('分镜改过了，先重新排一次'));

  // 4. State: all (all missing -> no dock / no export button)
  curData = makeBoardShow({allMissing: true});
  await mountCut();
  assert.equal(await page.locator('[data-design-id="cut-bar"]').count(), 0, 'all-missing must not show dock/export');
  assert.ok((await page.locator('#desk-page').innerText()).includes('先在分镜里选素材'));
  await checkLayoutAndCapture(page, '1440-cut-all', 1440, 900);
  await checkLayoutAndCapture(page, '390-cut-all', 390, 844, {checkMobile44: true});

  // 5. State: arranging -> mode switch disabled!
  curData = makeBoardShow({stage: 'arranging', status: 'arranging', job: {jobId: 'j-1', phase: 'cuts'}});
  await mountCut();
  assert.equal(await page.locator('[data-ct-mode="music"]').isDisabled(), true, 'mode switch disabled while arranging');
  assert.equal(await page.locator('[data-ct-mode="board"]').isDisabled(), true, 'mode switch disabled while arranging');

  // 6. State: music (switch from board -> music -> board, plus 409 roughcut_inputs_stale reload)
  curData = makeBoardShow({gapMap: {}});
  await mountCut();
  await page.locator('[data-ct-mode="music"]').click();
  await page.waitForTimeout(150);
  assert.equal(await page.locator('[data-ct-mode="music"]').getAttribute('aria-pressed'), 'true');
  assert.ok((await page.locator('.wf-steps li').nth(2).innerText()).includes('配乐卡点'), 'music mode step 3 title must be 配乐卡点');
  assert.ok((await page.locator('#desk-page').innerText()).includes('先选一首歌'));
  await checkLayoutAndCapture(page, '1440-cut-music', 1440, 900);
  await checkLayoutAndCapture(page, '390-cut-music', 390, 844, {checkMobile44: true});

  // Switching from real server music mode -> board dispatches arrange_board with live selectionDigest
  await page.setViewportSize({width: 1440, height: 900});
  curData.mode = 'music';
  curData.stage = 'need_music';
  curData.roughcut.mode = 'music';
  curData.roughcut.plan = null;
  curData.board = null;
  curData.desk.steps = curData.desk.steps.map(s => s.id === 'cut' ? {id: 'cut', title: '配乐卡点', note: '还没选歌', state: 'now'} : (s.id === 'edit' ? {id: 'edit', title: '精修', note: '还没开始', state: 'todo'} : s));
  await mountCut();
  assert.ok((await page.locator('.wf-steps li').nth(2).innerText()).includes('配乐卡点'));
  failDraftStale = true;
  await page.locator('[data-ct-mode="board"]').click();
  await page.waitForTimeout(250);
  assert.equal(draftCalls.at(-1).command.type, 'arrange_board');
  assert.ok((await page.locator('[data-ct-notice]').innerText()).includes('内容刚刚变了'));

  console.log('REPORT ' + JSON.stringify({errors}));
} finally {
  if (browser) await browser.close();
  server.close();
}
"""
    proc = subprocess.run(
        [node, "--input-type=module", "-", module, executable, str(preview_mp4)],
        input=js,
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=180,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-2500:]}\nSTDERR:\n{proc.stderr[-3000:]}"
    out_dir = Path.home() / ".photo-content-os/evidence/r329-c4-page"
    out_dir.mkdir(parents=True, exist_ok=True)
    saved = set()
    report = None
    for line in proc.stdout.splitlines():
        if line.startswith("PNG "):
            _, name, b64 = line.split(" ", 2)
            out_dir.joinpath(f"{name}.png").write_bytes(base64.b64decode(b64))
            saved.add(name)
        elif line.startswith("REPORT "):
            report = json.loads(line[7:])
    assert report is not None, f"missing REPORT:\n{proc.stdout[-1500:]}"
    assert report["errors"] == [], f"console/page errors: {report['errors']}"
    expected = {
        "1440-cut-gaps", "390-cut-gaps",
        "1440-cut-onegap", "390-cut-onegap",
        "1440-cut-before", "390-cut-before",
        "1440-cut-ok", "390-cut-ok",
        "1440-cut-all", "390-cut-all",
        "1440-cut-music", "390-cut-music",
    }
    assert expected.issubset(saved), f"missing captures: {sorted(expected - saved)}"

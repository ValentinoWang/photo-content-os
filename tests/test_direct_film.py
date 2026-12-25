"""S06a tests: silent audio track, direct film saving, direct CLI ops.

Uses synthetic ffmpeg frames, fake Claude/model calls, isolated temp dirs.
No paid calls, no real media, no network requests to Planning Desk.
"""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import wave
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from direct_video.generate import Generator
from direct_video.media import LocalMedia, manifest
from edit_backends.editors.kdenlive_render import probe_media
from scripts.atomic_write import write_json_atomic
from studio.desk import approvals, cli
from studio.desk.registry import Registry
from studio.desk.runtime import run_operation
from studio.desk.sessions import issue_session
from studio.routes import RequestContext
from studio.project_store import ProjectStore
from studio.roughcut.film_store import list_films
from studio.server import StudioApplication
from test_r276_direct_video import html, wav
from video_render.multi_shot import fingerprint, load_manifest, owned_workspace, request_for, sha256, write_json

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _jid(label: str) -> str:
    return "dv_" + hashlib.sha256(label.encode()).hexdigest()[:24]


def _make_cached_job_dir(root: Path, monkeypatch, *, mode: str) -> tuple[dict, int]:
    """Build a synthetic cached job directory for 'narrated', 'music', or 'silent'."""
    font = root / "font.ttf"
    font.write_bytes(b"synthetic pinned-font identity")
    monkeypatch.setenv("DIRECT_VIDEO_FONT", str(font))
    shots = [
        {"shotId": "01", "estimatedSeconds": 0.2, "measuredSeconds": None},
        {"shotId": "02", "estimatedSeconds": 0.2, "measuredSeconds": None},
    ]
    (root / "shots").mkdir(parents=True, exist_ok=True)
    for shot in shots:
        sid = shot["shotId"]
        (root / "shots" / (sid + ".html")).write_text(html(0.2))
        mpath = root / "manifests" / (sid + ".json")
        write_json(mpath, manifest(root, [shot]))
        loaded = load_manifest(mpath)
        frames_dir = root / "cache" / sid / sid / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        for i in range(6):
            color = (180, 50, 50) if sid == "01" else (50, 80, 180)
            Image.new("RGB", (108, 192), color).save(frames_dir / f"frame-{i:06d}.png")
        entry = {
            "id": sid,
            "status": "completed",
            "frames_dir": str(frames_dir),
            "attempts": 1,
            "fingerprint": fingerprint(
                request_for(loaded, loaded["shots"][0], transparent=False),
                {"synthetic": "fixture"},
            ),
            "frame_hashes": [sha256(frames_dir / f"frame-{i:06d}.png") for i in range(6)],
            "dependencies": [
                {
                    "path": str(root / "shots" / (sid + ".html")),
                    "sha256": sha256(root / "shots" / (sid + ".html")),
                }
            ],
        }
        write_json(root / "cache" / sid / "shot-status.json", {"shots": [entry]})
    total_frames = 12
    job: dict = {
        "shots": shots,
        "narration": {"status": "ready" if mode == "narrated" else "none"},
    }
    if mode == "narrated":
        (root / "narration.wav").write_bytes(wav(0.4))
    elif mode == "music":
        with owned_workspace(root / "composition", root / "shots", "compose") as workspace:
            destination = workspace / "render"
            destination.mkdir(parents=True, exist_ok=True)
            entries = []
            for shot in shots:
                sid = shot["shotId"]
                cache = root / "cache" / sid
                entry = json.loads((cache / "shot-status.json").read_text())["shots"][0]
                target = destination / sid
                if target.exists():
                    shutil.rmtree(target)
                shutil.copytree(cache / sid, target, copy_function=shutil.copy2)
                entry["frames_dir"] = str(target / "frames")
                entries.append(entry)
            write_json(destination / "shot-status.json", {"shots": entries})
        music_path = root / "music.wav"
        music_path.write_bytes(wav(0.4))
        job["_promoComposition"] = {
            "render": {},
            "audio": str(music_path),
        }
    return job, total_frames


def _write_ready_job(
    app: StudioApplication,
    project_id: str,
    job_id: str,
    video_path: Path,
    *,
    kind: str = "talk",
    output_kind: str = "silent",
    handoff: dict | None = None,
    shots: list[dict] | None = None,
    status: str = "ready",
) -> dict:
    job_dir = app.direct_video.generator.path(project_id, job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    if video_path.is_file():
        shutil.copyfile(video_path, job_dir / "output.mp4")
    shot_rows = shots or [
        {
            "shotId": "01",
            "dialogue": "第一镜台词",
            "visual": "第一镜画面",
            "subtitle": None,
            "camera": None,
            "audio": None,
            "mainAction": "出现",
            "estimatedSeconds": 0.2,
            "measuredSeconds": 0.2,
            "timingSource": "estimate",
            "status": "rendered",
            "failureCode": None,
            "attempts": 1,
            "lastInstruction": None,
            "writingStartedAt": None,
            "writtenAt": "2026-12-25T00:00:00Z",
            "renderedAt": "2026-12-25T00:00:01Z",
            "codeChars": 120,
            "posterRevision": 1,
            "checks": {"errors": [], "warnings": []},
            "currentVersion": 1,
            "versions": [],
            "boxes": [],
            "look": {"status": "done", "failureCode": None, "findings": []},
            "sample": False,
            "fromDraft": False,
        },
        {
            "shotId": "02",
            "dialogue": "第二镜台词",
            "visual": "第二镜画面",
            "subtitle": None,
            "camera": None,
            "audio": None,
            "mainAction": "切换",
            "estimatedSeconds": 0.2,
            "measuredSeconds": 0.2,
            "timingSource": "estimate",
            "status": "rendered",
            "failureCode": None,
            "attempts": 1,
            "lastInstruction": None,
            "writingStartedAt": None,
            "writtenAt": "2026-12-25T00:00:02Z",
            "renderedAt": "2026-12-25T00:00:03Z",
            "codeChars": 120,
            "posterRevision": 1,
            "checks": {"errors": [], "warnings": []},
            "currentVersion": 1,
            "versions": [],
            "boxes": [],
            "look": {"status": "done", "failureCode": None, "findings": []},
            "sample": False,
            "fromDraft": False,
        },
    ]
    job = {
        "jobId": job_id,
        "projectId": project_id,
        "model": "claude-sonnet-4-6",
        "kind": kind,
        "style": "简洁明快",
        "_projectTitle": "测试作品",
        "status": status,
        "createdAt": "2026-12-25T00:00:00Z",
        "updatedAt": "2026-12-25T00:00:05Z",
        "failureCode": None,
        "design": {
            "status": "done",
            "palette": {"background": "#111111", "primary": "#eeeeee", "accent": "#ff5500", "neutral": "#888888"},
            "typeScale": [96, 64, 40],
            "motionRules": "稳健",
            "banned": ["闪烁", "晃动", "杂色"],
            "motionSummary": "稳健推进",
            "bannedShort": ["闪烁"],
            "source": None,
        },
        "shots": shot_rows,
        "narration": {"status": "ready" if output_kind == "narrated" else "none", "durationSeconds": 0.4 if output_kind == "narrated" else None},
        "output": {
            "status": "ready" if video_path.is_file() else "none",
            "kind": output_kind,
            "composedAt": "2026-12-25T00:00:05Z" if video_path.is_file() else None,
            "durationSeconds": 0.4 if video_path.is_file() else None,
            "frames": 12 if video_path.is_file() else None,
            "revision": 1 if video_path.is_file() else 0,
            "checks": {
                "playable": "pass" if video_path.is_file() else "unknown",
                "avOffsetSeconds": 0.02 if video_path.is_file() else None,
                "blackFrames": "pass" if video_path.is_file() else None,
            },
        },
        "handoff": handoff,
    }
    if kind == "promo":
        job["promo"] = {
            "trackId": "a" * 64,
            "trackTitle": "测试配乐",
            "bpm": 120,
            "startBar": 1,
            "endBar": 2,
            "seconds": 0.4,
        }
    write_json_atomic(job_dir / "job.json", job, fsync=True)
    return job


def _audio_peak(video_path: Path) -> int:
    raw = subprocess.check_output(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-i", str(video_path),
            "-map", "0:a:0", "-ac", "2", "-ar", "48000", "-f", "s16le", "-",
        ],
        timeout=30,
    )
    import array
    samples = array.array("h", raw)
    return max((abs(x) for x in samples), default=0)


def _file_digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _make_app(tmp_path: Path, monkeypatch) -> tuple[StudioApplication, dict]:
    media = tmp_path / "media"
    media.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.delenv("PHOTO_STUDIO_VIDEO_BINDING", raising=False)
    monkeypatch.delenv("PHOTO_STUDIO_VIDEO_WORKSPACE", raising=False)
    state = tmp_path / "state"
    store = ProjectStore(state)
    app = StudioApplication(store)
    project = store.create_project(title="直出测试作品", local_workspace=str(media))
    return app, project


def _ctx(app: StudioApplication, *, browser: bool = True, agent: bool = False, key: str = "") -> RequestContext:
    headers = {"X-Content-OS-CSRF": "local", "Origin": "http://127.0.0.1:8765", "Host": "127.0.0.1:8765"}
    if agent:
        if not getattr(app, "server", None) or not getattr(app.server, "desk_sessions", None):
            from types import SimpleNamespace
            app.server = SimpleNamespace(desk_sessions=issue_session(app.store.state_dir, "http://127.0.0.1:8765"))
        token = cli.agent_token(app.store.state_dir, "mediapilot-desk")
        headers = {"Authorization": f"Bearer {token}", "X-Desk-Agent": "mediapilot-desk"}
    elif browser:
        if not getattr(app, "server", None) or not getattr(app.server, "desk_sessions", None):
            from types import SimpleNamespace
            desk = issue_session(app.store.state_dir, "http://127.0.0.1:8765")
            app.server = SimpleNamespace(desk_sessions=desk)
        desk = app.server.desk_sessions
        cookie = getattr(app, "_test_browser_cookie", None)
        if cookie is None:
            links: list[str] = []
            desk.open_browser(links.append)
            cookie = desk.exchange(links[0].split("#", 1)[1]).split(";", 1)[0]
            app._test_browser_cookie = cookie
        headers["Cookie"] = cookie
        headers["Host"] = desk.host
        headers["Origin"] = desk.origin
    if key:
        headers["Idempotency-Key"] = key
    return RequestContext(app=app, headers=headers, method="POST", path="/api/desk/run/test", params={}, query="")


def _make_storyboard(app: StudioApplication, project_id: str, count: int) -> None:
    """Create a real storyboard with `count` shots in the project store."""
    lines = [
        {"id": f"shot_{i}", "title": f"镜{i}", "body": f"时长：3\n画面：第{i}镜画面\n口播：第{i}镜口播词\n屏幕字：字{i}\n声音：环境声"}
        for i in range(1, count + 1)
    ]
    app.store.save_blocks(project_id, "storyboard", lines, base_version=1, actor="user", reason="test_board")


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe unavailable")
@pytest.mark.parametrize("mode", ["narrated", "music", "silent"])
def test_three_compose_modes_have_audio_track_and_save_cleanly(tmp_path, monkeypatch, mode):
    job_root = tmp_path / f"compose-{mode}"
    job_root.mkdir()
    job, expected_frames = _make_cached_job_dir(job_root, monkeypatch, mode=mode)
    with patch("video_render.multi_shot.runtime_identity", return_value={"synthetic": "fixture"}), \
         patch("video_render.multi_shot.run_renderer", side_effect=AssertionError("unexpected rerender")):
        result = LocalMedia().compose(job_root, job)
    assert result["frames"] == expected_frames
    assert result["checks"]["playable"] == "pass"
    assert result["checks"]["frameCount"] == "pass"
    assert result["checks"]["blackFrames"] == "pass"
    if mode == "silent":
        assert result["checks"]["avOffsetSeconds"] is None
    else:
        assert result["checks"]["avOffsetSeconds"] is not None
        assert result["checks"]["avOffsetSeconds"] <= 1 / 30 + 1e-6

    out = job_root / "output.mp4"
    info = probe_media(out)
    videos = [s for s in info["streams"] if s.get("codec_type") == "video"]
    audios = [s for s in info["streams"] if s.get("codec_type") == "audio"]
    assert len(videos) == 1
    assert len(audios) == 1
    assert audios[0]["codec_name"] == "aac"
    assert int(videos[0]["nb_frames"]) == expected_frames
    diff = abs(float(videos[0]["duration"]) - float(audios[0]["duration"]))
    assert diff <= 1 / 30 + 1e-6
    if mode == "silent":
        assert _audio_peak(out) == 0

    app, project = _make_app(tmp_path / f"app-{mode}", monkeypatch)
    output_kind = "music" if mode == "music" else ("narrated" if mode == "narrated" else "silent")
    jid = _jid(mode)
    _write_ready_job(
        app, project["id"], jid, out,
        kind="promo" if mode == "music" else "talk",
        output_kind=output_kind,
    )
    digest = _file_digest(out)
    ctx = _ctx(app, browser=True, key=f"save-{mode}")
    status, body = run_operation(
        ctx, "direct.film.save",
        {"projectId": project["id"], "jobId": jid, "outputDigest": digest, "key": f"save-{mode}"},
    )
    assert status == 200, body
    assert body["data"]["again"] is False
    vid = body["data"]["versionId"]

    films = list_films(app.store.state_dir, project_id=project["id"])
    assert len(films["versions"]) == 1
    saved = films["versions"][0]
    assert saved["versionId"] == vid
    assert saved["bound"] is False
    error_codes = {c for item in saved["checks"] for c in item.get("errorCodes", [])}
    assert "audio_track_missing" not in error_codes
    sound_check = next(item for item in saved["checks"] if item["id"] == "sound")
    assert sound_check["status"] != "fail", sound_check

    # Verify film.list desk op can read it too
    list_status, list_body = run_operation(
        _ctx(app, browser=True), "film.list", {"projectId": project["id"]},
    )
    assert list_status == 200, list_body
    assert [v["versionId"] for v in list_body["data"]["versions"]] == [vid]

    # Verify output.kind stayed 'silent' for silent mode
    show_status, show_body = run_operation(
        _ctx(app, agent=True), "direct.show", {"projectId": project["id"]},
    )
    assert show_status == 200, show_body
    assert show_body["data"]["job"]["output"]["kind"] == output_kind
    assert show_body["data"]["film"] == {"saved": True, "versionId": vid, "outputDigest": digest}


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe unavailable")
def test_save_idempotency_conflict_and_handoff_binding(tmp_path, monkeypatch):
    app, project = _make_app(tmp_path, monkeypatch)
    job_root = tmp_path / "compose-v1"
    job_root.mkdir()
    job, _ = _make_cached_job_dir(job_root, monkeypatch, mode="silent")
    with patch("video_render.multi_shot.runtime_identity", return_value={"synthetic": "fixture"}), \
         patch("video_render.multi_shot.run_renderer", side_effect=AssertionError("unexpected rerender")):
        LocalMedia().compose(job_root, job)
    v1_video = job_root / "output.mp4"
    v1_digest = _file_digest(v1_video)

    # Own-written job (no handoff) -> bound=False
    local_jid = _jid("local")
    _write_ready_job(app, project["id"], local_jid, v1_video, handoff=None)
    desk_calls = []
    with patch("urllib.request.urlopen", side_effect=lambda *a, **k: desk_calls.append((a, k))):
        for idx in range(3):
            status, body = run_operation(
                _ctx(app, browser=True, key=f"save-dup-{idx}"),
                "direct.film.save",
                {"projectId": project["id"], "jobId": local_jid, "outputDigest": v1_digest, "key": f"save-dup-{idx}"},
            )
            assert status == 200, body
            if idx == 0:
                vid = body["data"]["versionId"]
                assert body["data"]["again"] is False
            else:
                assert body["data"]["versionId"] == vid
                assert body["data"]["again"] is True
    assert desk_calls == []
    assert len(list_films(app.store.state_dir, project_id=project["id"])["versions"]) == 1

    # Recompose with a modified shot -> old digest returns 409 output_changed
    v2_video = tmp_path / "v2.mp4"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=green:s=108x192:r=30:d=0.4",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-t", "0.4", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(v2_video),
        ],
        check=True,
        timeout=30,
    )
    shutil.copyfile(v2_video, app.direct_video.generator.path(project["id"], local_jid) / "output.mp4")
    conflict_status, conflict_body = run_operation(
        _ctx(app, browser=True, key="save-stale"),
        "direct.film.save",
        {"projectId": project["id"], "jobId": local_jid, "outputDigest": v1_digest, "key": "save-stale"},
    )
    assert conflict_status == 409, conflict_body
    assert conflict_body["error"]["code"] == "output_changed"

    # Handoff-bound job -> bound=True
    app2, project2 = _make_app(tmp_path / "bound", monkeypatch)
    bound_jid = _jid("bound")
    _write_ready_job(
        app2, project2["id"], bound_jid, v2_video,
        handoff={"jobId": "desk_job_1", "revision": 2, "title": "交稿作品", "handedAt": "2026-12-25T00:00:00Z"},
    )
    v2_digest = _file_digest(v2_video)
    status, body = run_operation(
        _ctx(app2, browser=True, key="save-bound"),
        "direct.film.save",
        {"projectId": project2["id"], "jobId": bound_jid, "outputDigest": v2_digest, "key": "save-bound"},
    )
    assert status == 200, body
    saved_bound = list_films(app2.store.state_dir, project_id=project2["id"])["versions"][0]
    assert saved_bound["bound"] is True
    assert saved_bound["origin"]["identity"]["jobId"] == "desk_job_1"
    assert desk_calls == []


def test_direct_show_draft_form_and_specs_have_no_forbidden_params(tmp_path, monkeypatch):
    app, project = _make_app(tmp_path, monkeypatch)
    # Check direct.* specs have no forbidden params and direct.film.save has slot contract
    ops = [op for op in app.registry.catalog()["operations"] if op["op"].startswith("direct.")]
    op_names = {op["op"] for op in ops}
    assert {"direct.show", "direct.draft", "direct.open", "direct.film.save"} <= op_names
    for op in ops:
        if op["authorization"] != "browser":
            spec = cli.command_spec(op)
            assert spec is not None, f"CLI rejected {op['op']}"
        props = set(op["parameters"].get("properties", {}))
        assert not (props & {"confirm", "confirmed", "force", "yes", "approve", "approved"})

    # No draft form yet -> form is None
    _write_ready_job(app, project["id"], _jid("show"), tmp_path / "missing.mp4")
    s, b = run_operation(_ctx(app, agent=True), "direct.show", {"projectId": project["id"]})
    assert s == 200 and b["data"]["form"] is None
    assert b["data"]["film"] == {"saved": False, "versionId": None, "outputDigest": None}

    # Write unsaved form (S05a path) -> returned in direct.show
    draft_path = app.store.state_dir / "direct-drafts" / f"{project['id']}.json"
    form_payload = {"kind": "talk", "style": "柔和", "shots": [{"shotId": "01", "dialogue": "你好"}]}
    write_json_atomic(draft_path, {"form": form_payload, "savedAt": "2026-12-25T00:00:00Z", "version": 1}, fsync=True)
    s, b = run_operation(_ctx(app, agent=True), "direct.show", {"projectId": project["id"], "shot": "02"})
    assert s == 200
    assert b["data"]["form"] == form_payload
    assert [sh["shotId"] for sh in b["data"]["job"]["shots"]] == ["02"]

    # Missing shot -> 404 shot_not_found
    s, b = run_operation(_ctx(app, agent=True), "direct.show", {"projectId": project["id"], "shot": "99"})
    assert s == 404 and b["error"]["code"] == "shot_not_found"

    # direct.open returns screen=direct
    s, b = run_operation(_ctx(app, agent=True), "direct.open", {"projectId": project["id"]})
    assert s == 200 and b["data"] == {"screen": "direct", "projectId": project["id"]}

    # Slot direct-film is only advertised when pages/direct-film.js exists
    save_spec = app.registry.specification("direct.film.save")
    has_js = (ROOT / "studio" / "static" / "pages" / "direct-film.js").is_file()
    if has_js:
        assert save_spec["slots"] == [{"screen": "direct", "name": "bar", "module": "direct-film"}]
    else:
        assert save_spec["slots"] == []


@contextmanager
def _serve_app(app: StudioApplication):
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    url = f"http://127.0.0.1:{server.server_port}"
    server.desk_sessions = issue_session(app.store.state_dir, url)
    app.server = server
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_cli_direct_show_draft_compose_and_draft_shot_approval(tmp_path, monkeypatch, capsys):
    app, project = _make_app(tmp_path, monkeypatch)
    # Prepare 2-shot job + 3-shot storyboard
    cli_jid = _jid("cli")
    cli_job = _write_ready_job(app, project["id"], cli_jid, tmp_path / "missing.mp4")
    write_json_atomic(app.direct_video.generator.path(project["id"], cli_jid) / "design.json", cli_job["design"], fsync=True)
    _make_storyboard(app, project["id"], 3)

    compose_calls = []
    rewrite_calls = []
    create_calls = []

    def fake_command(pid, jid, action, body, *, sid=None):
        if action == "compose":
            compose_calls.append((pid, jid))
            return app.direct_video.get(pid, jid)
        if action == "rewrite":
            rewrite_calls.append((pid, jid, sid, body.get("instruction")))
            return app.direct_video.get(pid, jid)
        raise AssertionError(f"unexpected action {action}")

    def fake_create(pid, body):
        create_calls.append((pid, body))
        return app.direct_video.get(pid, cli_jid)

    monkeypatch.setattr(app.direct_video, "command", fake_command)
    monkeypatch.setattr(app.direct_video, "create", fake_create)
    monkeypatch.setattr(cli, "_spawn", lambda *_: pytest.fail("should not spawn"))
    # Ensure cli._state() points to our test app's state_dir
    monkeypatch.setattr(cli, "_state", lambda: app.store.state_dir)

    with _serve_app(app) as server:
        port = server.server_port
        desk = server.desk_sessions

        # 1. direct show --shot (read-only, exit 0)
        rc = cli.main(["direct", "show", project["id"], "--shot", "01"], port=port)
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is True
        assert [sh["shotId"] for sh in out["data"]["job"]["shots"]] == ["01"]

        # 2. direct draft --compose (free, no approval ask, exit 0)
        rc = cli.main(["direct", "draft", project["id"], "--compose"], port=port)
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is True
        assert out["data"]["jobId"] == cli_jid
        assert compose_calls == [(project["id"], cli_jid)]
        assert approvals.list_asks(app.store.state_dir) == []

        # 3. direct draft --shot (asks first, exit 4, billing="quota", calls=1; reject leaves job unchanged)
        before_job = (app.direct_video.generator.path(project["id"], cli_jid) / "job.json").read_text()
        rc = cli.main(["direct", "draft", project["id"], "--shot", "01", "--instruction", "换成暖色"], port=port)
        assert rc == 4
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is True
        assert out["waiting"]["on"] == "user"
        assert out["data"]["ask"]["billing"] == "quota"
        assert out["data"]["ask"]["cap"] is None
        assert out["data"]["ask"]["calls"] == 1
        assert rewrite_calls == []
        ask_id = out["data"]["askId"]
        links: list[str] = []
        desk.open_browser(links.append)
        cookie = desk.exchange(links[0].split("#", 1)[1]).split(";", 1)[0]
        browser_actor = desk.browser({"Host": desk.host, "Origin": desk.origin, "Cookie": cookie})
        approvals.decide_once(desk, ask_id, actor=browser_actor, decision="reject")
        after_job = (app.direct_video.generator.path(project["id"], cli_jid) / "job.json").read_text()
        assert after_job == before_job
        assert rewrite_calls == []

        # 4. direct draft (no compose, no shot -> storyboard with N=3 shots, calls=3, cap=None, NOT hardcoded 7)
        rc = cli.main(["direct", "draft", project["id"]], port=port)
        assert rc == 4
        out = json.loads(capsys.readouterr().out)
        assert out["data"]["ask"]["billing"] == "quota"
        assert out["data"]["ask"]["cap"] is None
        assert out["data"]["ask"]["calls"] == 3
        assert create_calls == []


def test_direct_draft_busy_rendering_returns_409_without_ask(tmp_path, monkeypatch):
    from studio.desk.sessions import DeskError

    app, project = _make_app(tmp_path, monkeypatch)
    _make_storyboard(app, project["id"], 2)
    jid = _jid("rendering")
    _write_ready_job(app, project["id"], jid, tmp_path / "missing.mp4", status="rendering")

    # 1. Shot rewrite during rendering -> 409 job_busy, no approval ask
    with pytest.raises(DeskError) as exc_info:
        run_operation(
            _ctx(app, agent=True),
            "direct.draft",
            {"projectId": project["id"], "shot": "01", "instruction": "改亮"},
        )
    assert exc_info.value.status == 409 and exc_info.value.code == "job_busy"
    assert approvals.list_asks(app.store.state_dir) == []

    # 2. Compose during rendering -> 409 job_busy
    with pytest.raises(DeskError) as exc_info:
        run_operation(
            _ctx(app, agent=True),
            "direct.draft",
            {"projectId": project["id"], "compose": True},
        )
    assert exc_info.value.status == 409 and exc_info.value.code == "job_busy"

    # 3. Storyboard regeneration during writing/composing -> 409 job_busy, no ask
    for busy_status in ("writing", "composing"):
        job_path = app.direct_video.generator.path(project["id"], jid) / "job.json"
        data = json.loads(job_path.read_text())
        data["status"] = busy_status
        write_json_atomic(job_path, data, fsync=True)
        with pytest.raises(DeskError) as exc_info:
            run_operation(
                _ctx(app, agent=True),
                "direct.draft",
                {"projectId": project["id"]},
            )
        assert exc_info.value.status == 409 and exc_info.value.code == "job_busy", busy_status
        assert approvals.list_asks(app.store.state_dir) == []

    # 4. idle_shot busy via shot look.status == 'running' -> 409 job_busy, no ask
    job_path = app.direct_video.generator.path(project["id"], jid) / "job.json"
    data = json.loads(job_path.read_text())
    data["status"] = "ready"
    data["shots"][0]["look"]["status"] = "running"
    write_json_atomic(job_path, data, fsync=True)
    with pytest.raises(DeskError) as exc_info:
        run_operation(
            _ctx(app, agent=True),
            "direct.draft",
            {"projectId": project["id"], "shot": "01", "instruction": "再改"},
        )
    assert exc_info.value.status == 409 and exc_info.value.code == "job_busy"
    assert approvals.list_asks(app.store.state_dir) == []


def test_direct_show_caches_output_digest_and_reports_missing_file(tmp_path, monkeypatch):
    import os
    from studio.direct import film as direct_film

    app, project = _make_app(tmp_path, monkeypatch)
    jid = _jid("cache")
    v1 = tmp_path / "v1.mp4"
    v1.write_bytes(b"first-output-bytes")
    _write_ready_job(app, project["id"], jid, v1)
    out_path = app.direct_video.generator.path(project["id"], jid) / "output.mp4"
    expected_v1 = _file_digest(v1)

    from scripts import media as media_mod

    hash_calls = []
    real_hash = media_mod.file_sha256

    def counting_hash(path: Path, **kwargs) -> str:
        hash_calls.append(Path(path))
        return real_hash(path, **kwargs)

    monkeypatch.setattr(media_mod, "file_sha256", counting_hash)
    monkeypatch.setattr(direct_film, "file_sha256", counting_hash)

    # First two direct.show calls on unchanged file -> hash computed only once
    s1, b1 = run_operation(_ctx(app, agent=True), "direct.show", {"projectId": project["id"]})
    s2, b2 = run_operation(_ctx(app, agent=True), "direct.show", {"projectId": project["id"]})
    assert s1 == 200 and s2 == 200
    assert b1["data"]["film"] == {"saved": False, "versionId": None, "outputDigest": expected_v1}
    assert b2["data"]["film"] == b1["data"]["film"]
    assert len(hash_calls) == 1

    # Replace file (recompose) -> digest recomputed
    v2 = tmp_path / "v2.mp4"
    v2.write_bytes(b"second-recomposed-output-bytes-longer")
    tmp_replace = out_path.with_name("output.pending.mp4")
    shutil.copyfile(v2, tmp_replace)
    os.replace(tmp_replace, out_path)
    expected_v2 = _file_digest(v2)
    s3, b3 = run_operation(_ctx(app, agent=True), "direct.show", {"projectId": project["id"]})
    assert s3 == 200
    assert b3["data"]["film"]["outputDigest"] == expected_v2
    assert len(hash_calls) == 2

    # direct.film.save ALWAYS recomputes hash directly
    # (Even without changing file, save computes sha256 instead of hitting cache.)
    s_save, b_save = run_operation(
        _ctx(app, browser=True, key="save-always-hash"),
        "direct.film.save",
        {"projectId": project["id"], "jobId": jid, "outputDigest": expected_v1, "key": "save-always-hash"},
    )
    assert s_save == 409 and b_save["error"]["code"] == "output_changed"
    assert len(hash_calls) == 3

    # Delete output.mp4 while job.output.status is still 'ready' -> missing=True
    out_path.unlink()
    s4, b4 = run_operation(_ctx(app, agent=True), "direct.show", {"projectId": project["id"]})
    assert s4 == 200
    assert b4["data"]["film"] == {"saved": False, "versionId": None, "outputDigest": None, "missing": True}

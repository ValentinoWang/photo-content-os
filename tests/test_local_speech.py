"""Comprehensive backend tests for local speech-to-text (F18): scripts/intake/local_speech.py."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from scripts.intake import asset_library_index, local_speech
from scripts.intake.text_search import find_assets
from studio.desk.registry import Registry
from studio.routes import footage
from tests.test_inbox_walkthrough import _TempTrashBackend, _live_server, _post_op


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_video(path: Path, *, duration_s: float = 2.0, with_audio: bool = True, audio_hz: int = 440) -> Path:
    """Generate a real small mp4 with optional sine audio track using ffmpeg."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if with_audio:
        cmd = [
            "ffmpeg", "-y", "-nostdin", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c=#22333b:s=320x180:d={duration_s}:r=12",
            "-f", "lavfi", "-i", f"sine=frequency={audio_hz}:duration={duration_s}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            "-movflags", "+faststart", str(path),
        ]
    else:
        cmd = [
            "ffmpeg", "-y", "-nostdin", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c=#22333b:s=320x180:d={duration_s}:r=12",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an",
            "-movflags", "+faststart", str(path),
        ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return path


def _make_fake_whisper(path: Path, script_body: str) -> Path:
    path.write_text("#!/usr/bin/env python3\n" + script_body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _seed_index_with_video(
    index_path: Path,
    media_root: Path,
    *,
    asset_id: str,
    rel_path: str,
    title: str,
    video_path: Path,
    speech: list[dict] | None = None,
    tags: list[dict] | None = None,
    speech_state: dict | None = None,
    has_voice: bool | None = None,
    duration_ms: int = 8000,
    locations: list[dict] | None = None,
) -> str:
    dest = media_root / rel_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    if video_path != dest:
        shutil.copy2(video_path, dest)
    sha = _sha256_file(dest)
    size = dest.stat().st_size
    index = asset_library_index.load_index(index_path)
    payload = {
        "asset_id": asset_id,
        "title": title,
        "category": "video",
        "public_status": "可以",
        "card_path": f"assets/{asset_id}.asset.md",
        "icloud_copy": None,
        "source_relative_path": rel_path,
        "source_project": "p1",
        "source": "p1",
        "source_sha256": sha,
        "source_size": size,
        "notes": "",
        "tags": tags if tags is not None else [{"category": "free", "value": "夜景", "source": "ai"}],
        "uses": [],
        "cuts": [],
        "durationMs": duration_ms,
        "locations": locations if locations is not None else [{"path": rel_path, "locationId": "local", "kind": "original", "verified": True, "sha256": sha}],
        "speech": speech if speech is not None else [],
    }
    if speech_state is not None:
        payload["speechState"] = {**speech_state, "sha256": speech_state.get("sha256") or sha}
    if has_voice is not None:
        payload["hasVoice"] = has_voice
    updated, _ = asset_library_index.upsert_asset(index, payload)
    asset_library_index.save_index(index_path, updated)
    return sha


@contextmanager
def _block_external_network():
    """Fail immediately on any non-loopback TCP connection."""
    orig_create = socket.create_connection

    def guarded(address, *args, **kwargs):
        host = address[0] if isinstance(address, tuple) else str(address)
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise AssertionError(f"Unexpected external network connection to {host!r}")
        return orig_create(address, *args, **kwargs)

    with mock.patch.object(socket, "create_connection", side_effect=guarded):
        yield


@contextmanager
def _fake_model_server(payloads: dict[str, bytes], *, drop_first_bytes: int | None = None):
    """Serve fake models with Range support and optional mid-stream drop on the first GET."""
    state = {"hits": {}, "ranges": []}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            name = self.path.lstrip("/")
            if name not in payloads:
                self.send_response(404)
                self.end_headers()
                return
            data = payloads[name]
            rng = self.headers.get("Range")
            with lock:
                count = state["hits"].get(name, 0) + 1
                state["hits"][name] = count
                if rng:
                    state["ranges"].append((name, rng))
            start = 0
            if rng and rng.startswith("bytes="):
                raw_start = rng[len("bytes="):].split("-")[0]
                if raw_start.isdigit():
                    start = int(raw_start)
            if start >= len(data):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(data)}")
                self.end_headers()
                return
            body = data[start:]
            if start > 0:
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if drop_first_bytes is not None and count == 1 and start == 0:
                self.wfile.write(body[:drop_first_bytes])
                self.wfile.flush()
                # Abruptly cut off transfer before Content-Length is satisfied.
                self.connection.close()
                return
            self.wfile.write(body)
            self.wfile.flush()

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _make_fake_app(state_dir: Path, media_root: Path, models_dir: Path, models_spec: list[dict]) -> SimpleNamespace:
    return SimpleNamespace(
        store=SimpleNamespace(state_dir=state_dir),
        asset_index_path=state_dir / "asset-library" / asset_library_index.INDEX_NAME,
        local_media_root=media_root,
        speech_models_dir=models_dir,
        speech_models=models_spec,
    )


def _write_fake_models(models_dir: Path) -> list[dict]:
    models_dir.mkdir(parents=True, exist_ok=True)
    main_bytes = b"FAKE-ASR-MODEL-" * 200
    vad_bytes = b"FAKE-VAD-MODEL-" * 50
    (models_dir / "ggml-large-v3-turbo-q5_0.bin").write_bytes(main_bytes)
    (models_dir / "ggml-silero-v6.2.0.bin").write_bytes(vad_bytes)
    return [
        {"key": "asr", "filename": "ggml-large-v3-turbo-q5_0.bin", "url": "http://127.0.0.1/invalid", "size": len(main_bytes), "sha256": _sha256_bytes(main_bytes)},
        {"key": "vad", "filename": "ggml-silero-v6.2.0.bin", "url": "http://127.0.0.1/invalid", "size": len(vad_bytes), "sha256": _sha256_bytes(vad_bytes)},
    ]


class LocalSpeechTests(unittest.TestCase):
    def test_hf_constants_and_registry_contract(self):
        self.assertEqual(local_speech.MAIN_MODEL["filename"], "ggml-large-v3-turbo-q5_0.bin")
        self.assertEqual(local_speech.MAIN_MODEL["size"], 574_041_195)
        self.assertEqual(
            local_speech.MAIN_MODEL["sha256"],
            "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2",
        )
        self.assertIn("huggingface.co/ggerganov/whisper.cpp", local_speech.MAIN_MODEL["url"])
        self.assertEqual(local_speech.VAD_MODEL["filename"], "ggml-silero-v6.2.0.bin")
        self.assertEqual(local_speech.VAD_MODEL["size"], 885_098)
        self.assertEqual(
            local_speech.VAD_MODEL["sha256"],
            "2aa269b785eeb53a82983a20501ddf7c1d9c48e33ab63a41391ac6c9f7fb6987",
        )

        registry = Registry()
        footage.register(registry)
        specs = {o["op"]: o for o in registry.catalog()["operations"]}
        for op in (
            "footage.speech.show",
            "footage.speech.install",
            "footage.speech.stop",
            "footage.speech.run",
            "footage.speech.of",
        ):
            self.assertIn(op, specs)
        self.assertTrue(specs["footage.speech.show"]["readOnly"])
        self.assertTrue(specs["footage.speech.of"]["readOnly"])
        self.assertEqual(specs["footage.speech.install"]["authorization"], "browser")
        self.assertEqual(specs["footage.speech.stop"]["authorization"], "browser")
        self.assertEqual(specs["footage.speech.run"]["authorization"], "agent")

    def test_download_drop_resume_and_sha256_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir = root / "state", root / "media", root / "models"
            cli_path = _make_fake_whisper(root / "fake-whisper", "import sys; sys.exit(0)\n")
            asr_data = os.urandom(300_000)
            vad_data = os.urandom(40_000)
            payloads = {"asr.bin": asr_data, "vad.bin": vad_data}

            with _block_external_network(), _fake_model_server(payloads, drop_first_bytes=120_000) as (base_url, srv):
                models = [
                    {"key": "asr", "filename": "asr.bin", "url": f"{base_url}/asr.bin", "size": len(asr_data), "sha256": _sha256_bytes(asr_data)},
                    {"key": "vad", "filename": "vad.bin", "url": f"{base_url}/vad.bin", "size": len(vad_data), "sha256": _sha256_bytes(vad_data)},
                ]
                app = _make_fake_app(state_dir, media_root, models_dir, models)
                with mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path), "PHOTO_MODELS_DIR": str(models_dir)}):
                    # First attempt drops halfway -> .part preserved, download_failed.
                    st1 = local_speech.install_model(app, "install-key-1", background=False)
                    self.assertEqual(st1["state"], "download_failed")
                    part = models_dir / "asr.bin.part"
                    self.assertTrue(part.is_file())
                    self.assertEqual(part.stat().st_size, 120_000)
                    self.assertFalse((models_dir / "asr.bin").exists())

                    # Second attempt resumes using Range header and completes cleanly!
                    st2 = local_speech.install_model(app, "install-key-2", background=False)
                    self.assertEqual(st2["state"], "ready")
                    self.assertIn(("asr.bin", "bytes=120000-"), srv["ranges"])
                    self.assertFalse(part.exists())
                    self.assertEqual(_sha256_file(models_dir / "asr.bin"), _sha256_bytes(asr_data))
                    self.assertEqual(_sha256_file(models_dir / "vad.bin"), _sha256_bytes(vad_data))

            # Bad SHA-256 must NOT rename .part to final file.
            bad_models_dir = root / "models-bad"
            with _block_external_network(), _fake_model_server(payloads) as (base_url, _srv):
                bad_models = [
                    {"key": "asr", "filename": "asr.bin", "url": f"{base_url}/asr.bin", "size": len(asr_data), "sha256": "0" * 64},
                ]
                app_bad = _make_fake_app(root / "state-bad", media_root, bad_models_dir, bad_models)
                with mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path), "PHOTO_MODELS_DIR": str(bad_models_dir)}):
                    st_bad = local_speech.install_model(app_bad, "asr", background=False)
                    self.assertEqual(st_bad["state"], "download_failed")
                    self.assertFalse((bad_models_dir / "asr.bin").exists())
                    self.assertFalse((bad_models_dir / "asr.bin.part").exists())

    def test_no_space_and_tool_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir = root / "state", root / "media", root / "models"
            cli_path = _make_fake_whisper(root / "fake-whisper", "import sys; sys.exit(0)\n")
            data = b"x" * 1000
            models = [{"key": "asr", "filename": "asr.bin", "url": "http://127.0.0.1:1/never", "size": len(data), "sha256": _sha256_bytes(data)}]
            app = _make_fake_app(state_dir, media_root, models_dir, models)

            # Missing whisper-cli.
            with _block_external_network(), mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(root / "missing-cli")}):
                self.assertEqual(local_speech.speech_state(app)["state"], "tool_missing")
                with self.assertRaises(local_speech.LocalSpeechError) as cm:
                    local_speech.install_model(app, "asr", background=False)
                self.assertEqual(cm.exception.status, 503)
                self.assertEqual(cm.exception.code, "tool_missing")

            # Disk free < 2x model size -> refuses without downloading, reports shortfall.
            Usage = SimpleNamespace(total=10_000, used=8_500, free=1_500)
            with _block_external_network(), \
                 mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path)}), \
                 mock.patch.object(shutil, "disk_usage", return_value=Usage):
                st = local_speech.speech_state(app)
                self.assertEqual(st["state"], "no_space")
                self.assertEqual(st["shortBytes"], 500)
                with self.assertRaises(local_speech.LocalSpeechError) as cm:
                    local_speech.install_model(app, "asr", background=False)
                self.assertEqual(cm.exception.status, 507)
                self.assertEqual(cm.exception.code, "no_space")
                self.assertEqual(cm.exception.extra["shortBytes"], 500)

    def test_hallucination_filter_dedup_and_no_voice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir = root / "state", root / "media", root / "models"
            models = _write_fake_models(models_dir)
            app = _make_fake_app(state_dir, media_root, models_dir, models)

            vid_talk = _make_video(root / "talk.mp4", duration_s=3.0, with_audio=True)
            vid_silent = _make_video(root / "silent.mp4", duration_s=2.0, with_audio=False)
            vid_halluc = _make_video(root / "halluc.mp4", duration_s=2.0, with_audio=True)
            _seed_index_with_video(app.asset_index_path, media_root, asset_id="a-talk", rel_path="2026/a-talk.mp4", title="灯串 01", video_path=vid_talk)
            _seed_index_with_video(app.asset_index_path, media_root, asset_id="a-silent", rel_path="2026/a-silent.mp4", title="静音 01", video_path=vid_silent)
            _seed_index_with_video(app.asset_index_path, media_root, asset_id="a-halluc", rel_path="2026/a-halluc.mp4", title="噪声 01", video_path=vid_halluc)

            cli_script = r"""
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
of = args[args.index("-of") + 1]
mode = os.environ.get("WHISPER_MODE", "talk")
if mode == "talk":
    data = {"transcription": [
        {"offsets": {"from": 1000, "to": 2000}, "text": "谢谢观看"},
        {"offsets": {"from": 2000, "to": 3000}, "text": "字幕由示例平台提供"},
        {"offsets": {"from": 3000, "to": 4000}, "text": "请不吝点赞订阅转发"},
        {"offsets": {"from": 5000, "to": 7000}, "text": "这条街的灯要到九点才全亮"},
        {"offsets": {"from": 7000, "to": 8000}, "text": "重复三遍的话"},
        {"offsets": {"from": 8000, "to": 9000}, "text": "重复三遍的话"},
        {"offsets": {"from": 9000, "to": 10000}, "text": "重复三遍的话"},
        {"offsets": {"from": 10000, "to": 11000}, "text": "只说两遍"},
        {"offsets": {"from": 11000, "to": 12000}, "text": "只说两遍"},
    ]}
else:
    data = {"transcription": [
        {"offsets": {"from": 0, "to": 2000}, "text": "谢谢观看"},
    ]}
Path(of + ".json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
"""
            cli_path = _make_fake_whisper(root / "fake-whisper", cli_script)
            with _block_external_network():
                with mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path), "WHISPER_MODE": "talk"}):
                    res_talk = local_speech.transcribe_local(app, ["a-talk"])
                    self.assertEqual(res_talk["done"], 1)
                with mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path), "WHISPER_MODE": "halluc"}):
                    res_rest = local_speech.transcribe_local(app, ["a-silent", "a-halluc"])
                    self.assertEqual(res_rest["noVoice"], 2)

                talk_of = local_speech.speech_of(app, "a-talk")
                self.assertEqual(talk_of["state"], "done")
                texts = [r["text"] for r in talk_of["rows"]]
                self.assertEqual(
                    texts,
                    ["这条街的灯要到九点才全亮", "重复三遍的话", "只说两遍", "只说两遍"],
                )
                # Searchable in asset library text_search!
                index = asset_library_index.load_index(app.asset_index_path)
                found = find_assets(index, "九点才全亮")
                self.assertEqual(len(found["hits"]), 1)
                self.assertEqual(found["hits"][0]["assetId"], "a-talk")
                self.assertEqual(found["hits"][0]["speech"]["startMs"], 5000)

                # Silent & hallucination-only clips marked no_voice with no text.
                silent_of = local_speech.speech_of(app, "a-silent")
                self.assertEqual(silent_of, {"state": "no_voice", "rows": []})
                halluc_of = local_speech.speech_of(app, "a-halluc")
                self.assertEqual(halluc_of, {"state": "no_voice", "rows": []})

    def test_crash_resume_skips_completed_and_preserves_human_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir = root / "state", root / "media", root / "models"
            models = _write_fake_models(models_dir)
            app = _make_fake_app(state_dir, media_root, models_dir, models)

            vid1 = _make_video(root / "v1.mp4", duration_s=2.0, with_audio=True)
            vid2 = _make_video(root / "v2.mp4", duration_s=2.0, with_audio=True)
            _seed_index_with_video(
                app.asset_index_path, media_root, asset_id="a1", rel_path="2026/a1.mp4", title="第一条", video_path=vid1,
                speech=[{"startMs": 5000, "endMs": 7000, "text": "人改过的句子", "source": "local", "by": "human"}],
                speech_state={"state": "pending", "at": "2026-12-25T10:00:00Z"},
            )
            _seed_index_with_video(
                app.asset_index_path, media_root, asset_id="a2", rel_path="2026/a2.mp4", title="第二条", video_path=vid2,
            )

            call_log = root / "calls.log"
            cli_script = r"""
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
of = args[args.index("-of") + 1]
log = Path(os.environ["CALL_LOG"])
lines = log.read_text().splitlines() if log.exists() else []
with log.open("a") as fh:
    fh.write(f"call-{len(lines)+1}\n")
if len(lines) == 0:
    data = {"transcription": [
        {"offsets": {"from": 5000, "to": 7000}, "text": "程序想盖掉的旧句"},
        {"offsets": {"from": 9000, "to": 11000}, "text": "后面新增的一句"},
    ]}
elif len(lines) == 1 and os.environ.get("CRASH_ON_SECOND") == "1":
    os._exit(9)
else:
    data = {"transcription": [
        {"offsets": {"from": 1000, "to": 3000}, "text": "第二条转好的话"},
    ]}
Path(of + ".json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
"""
            cli_path = _make_fake_whisper(root / "fake-whisper", cli_script)

            # Run 1 in a subprocess; item 2 crashes mid-run after item 1 is committed.
            env1 = {
                **os.environ,
                "PHOTO_WHISPER_CLI": str(cli_path),
                "PHOTO_MODELS_DIR": str(models_dir),
                "CALL_LOG": str(call_log),
                "CRASH_ON_SECOND": "1",
            }
            driver = f"""
import sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, {str(SYSTEM)!r})
sys.path.insert(0, {str(SCRIPTS)!r})
from scripts.intake import asset_library_index, local_speech
models = {models!r}
app = SimpleNamespace(
    store=SimpleNamespace(state_dir=Path({str(state_dir)!r})),
    asset_index_path=Path({str(app.asset_index_path)!r}),
    local_media_root=Path({str(media_root)!r}),
    speech_models_dir=Path({str(models_dir)!r}),
    speech_models=models,
)
# Crash the worker process itself on the 2nd whisper call (simulate kill -9).
orig_run = local_speech._run_whisper_cli
def crashing_run(*a, **kw):
    res = orig_run(*a, **kw)
    if Path({str(call_log)!r}).read_text().count("call-") == 2:
        import os; os._exit(9)
    return res
local_speech._run_whisper_cli = crashing_run
local_speech.transcribe_local(app)
"""
            proc1 = subprocess.run([sys.executable, "-c", driver], env=env1, capture_output=True, text=True)
            self.assertEqual(proc1.returncode, 0, proc1.stderr)
            # Item 1 succeeded, item 2 failed because fake whisper exited 9.
            self.assertEqual(local_speech.speech_of(app, "a1")["state"], "done")
            self.assertEqual(local_speech.speech_of(app, "a2")["state"], "failed")
            # Human-edited row at 5000-7000ms must NOT be overwritten!
            a1_rows = local_speech.speech_of(app, "a1")["rows"]
            self.assertEqual([(r["startMs"], r["text"], r["by"]) for r in a1_rows], [
                (5000, "人改过的句子", "human"),
                (9000, "后面新增的一句", None),
            ])

            # Restart in a fresh process: a1 MUST NOT be re-transcribed; only a2 runs!
            env2 = {**env1, "CRASH_ON_SECOND": "0"}
            driver2 = f"""
import sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, {str(SYSTEM)!r})
sys.path.insert(0, {str(SCRIPTS)!r})
from scripts.intake import local_speech
app = SimpleNamespace(
    store=SimpleNamespace(state_dir=Path({str(state_dir)!r})),
    asset_index_path=Path({str(app.asset_index_path)!r}),
    local_media_root=Path({str(media_root)!r}),
    speech_models_dir=Path({str(models_dir)!r}),
    speech_models={models!r},
)
res = local_speech.transcribe_local(app)
assert res["done"] == 1, res
"""
            proc2 = subprocess.run([sys.executable, "-c", driver2], env=env2, capture_output=True, text=True)
            self.assertEqual(proc2.returncode, 0, proc2.stderr)
            self.assertEqual(local_speech.speech_of(app, "a2")["rows"][0]["text"], "第二条转好的话")
            # Total whisper calls: a1 (1) + a2 failed (1) + a2 retried (1) = 3 (a1 was NOT called again).
            self.assertEqual(len(call_log.read_text().splitlines()), 3)

    def test_unreadable_index_and_fast_atomic_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir = root / "state", root / "media", root / "models"
            models = _write_fake_models(models_dir)
            app = _make_fake_app(state_dir, media_root, models_dir, models)

            # Corrupt index must raise 503 speech_unreadable, never report no_voice!
            app.asset_index_path.parent.mkdir(parents=True, exist_ok=True)
            app.asset_index_path.write_text("{corrupt", encoding="utf-8")
            with self.assertRaises(local_speech.LocalSpeechError) as cm:
                local_speech.speech_of(app, "a1")
            self.assertEqual(cm.exception.status, 503)
            self.assertEqual(cm.exception.code, "speech_unreadable")
            with self.assertRaises(local_speech.LocalSpeechError) as cm2:
                local_speech.speech_state(app)
            self.assertEqual(cm2.exception.status, 503)
            self.assertEqual(cm2.exception.code, "speech_unreadable")

            # Clean index: per-asset write must be < 0.5s and preserve concurrent tag edits.
            app.asset_index_path.unlink()
            vid = _make_video(root / "v.mp4", duration_s=1.0, with_audio=True)
            sha = _seed_index_with_video(app.asset_index_path, media_root, asset_id="a-fast", rel_path="2026/a-fast.mp4", title="快写测试", video_path=vid)
            # Simulate concurrent tag update before _write_asset_speech commits.
            idx = asset_library_index.load_index(app.asset_index_path)
            entry = asset_library_index.get_asset(idx, "a-fast")
            entry["tags"] = [*entry["tags"], {"category": "free", "value": "并发标签", "source": "human"}]
            idx2, _ = asset_library_index.upsert_asset(idx, entry)
            asset_library_index.save_index(app.asset_index_path, idx2)

            t0 = time.monotonic()
            changed = local_speech._write_asset_speech(
                app, "a-fast", sha, state="done", has_voice=True,
                new_rows=[{"startMs": 1000, "endMs": 2000, "text": "并发测试句", "source": "local", "by": None}],
            )
            elapsed = time.monotonic() - t0
            self.assertTrue(changed)
            self.assertLess(elapsed, 0.5)
            after = asset_library_index.get_asset(asset_library_index.load_index(app.asset_index_path), "a-fast")
            self.assertIn("并发标签", after["tags"])
            self.assertEqual(after["versions"][-1]["speech"][0]["text"], "并发测试句")

    def test_live_server_off_state_and_boot_auto_transcribe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            media_root = root / "media"
            models_dir = root / "models"
            cli_path = _make_fake_whisper(
                root / "fake-whisper",
                """
import json, sys
from pathlib import Path
args = sys.argv[1:]
of = args[args.index("-of") + 1]
data = {"transcription": [{"offsets": {"from": 5000, "to": 8000}, "text": "这条街的灯要到九点才全亮"}]}
Path(of + ".json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
""",
            )
            trash = _TempTrashBackend(root / "trash")
            with _block_external_network(), \
                 mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path), "PHOTO_MODELS_DIR": str(models_dir), "LOCAL_MEDIA_ROOT": str(media_root)}), \
                 _live_server(state_dir, trash) as (_server, app, port, headers):
                vid = _make_video(root / "street.mp4", duration_s=2.0, with_audio=True)
                _seed_index_with_video(app.asset_index_path, media_root, asset_id="a-street", rel_path="2026/a-street.mp4", title="灯串 01", video_path=vid)

                # Without models installed: state is not_installed, footage.speech.of is "off", zero network.
                s, body = _post_op(port, headers, "footage.speech.show", {})
                self.assertEqual(s, 200, body)
                self.assertEqual(body["data"]["state"], "not_installed")
                self.assertEqual(body["data"]["modelBytes"], 574_041_195)

                s2, body2 = _post_op(port, headers, "footage.speech.of", {"assetId": "a-street"})
                self.assertEqual(s2, 200, body2)
                self.assertEqual(body2["data"], {"state": "off", "rows": []})

                # Install fake models -> footage_boot auto-transcribes within 60s!
                app.speech_models_dir = models_dir
                app.speech_models = _write_fake_models(models_dir)
                # Calling footage_boot twice must stay single-flight without error.
                local_speech.footage_boot(app)
                local_speech.footage_boot(app)

                deadline = time.monotonic() + 30.0
                got = None
                while time.monotonic() < deadline:
                    s3, body3 = _post_op(port, headers, "footage.speech.of", {"assetId": "a-street"})
                    self.assertEqual(s3, 200, body3)
                    if body3["data"]["state"] == "done":
                        got = body3["data"]
                        break
                    time.sleep(0.25)
                self.assertIsNotNone(got, "background boot watcher did not transcribe within 30s")
                self.assertEqual(got["rows"][0]["text"], "这条街的灯要到九点才全亮")
                self.assertEqual(got["rows"][0]["startMs"], 5000)

                # Searchable by spoken line through real assets.list API!
                s4, body4 = _post_op(port, headers, "assets.list", {"query": "九点才全亮"})
                self.assertEqual(s4, 200, body4)
                self.assertEqual(len(body4["data"]["hits"]), 1)
                self.assertEqual(body4["data"]["hits"][0]["assetId"], "a-street")

    def test_external_and_human_rows_preserved_and_unified_counts_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir = root / "state", root / "media", root / "models"
            models = _write_fake_models(models_dir)
            app = _make_fake_app(state_dir, media_root, models_dir, models)

            vid = _make_video(root / "v.mp4", duration_s=2.0, with_audio=True)
            _seed_index_with_video(
                app.asset_index_path, media_root, asset_id="a-cloud", rel_path="2026/a-cloud.mp4", title="云端台词",
                video_path=vid,
                speech=[{"startMs": 1000, "endMs": 3000, "text": "外部导入的原句", "source": "cloud", "by": None}],
            )
            _seed_index_with_video(
                app.asset_index_path, media_root, asset_id="a-novoice", rel_path="2026/a-novoice.mp4", title="判过静音",
                video_path=vid, has_voice=False,
            )
            _seed_index_with_video(
                app.asset_index_path, media_root, asset_id="a-mix", rel_path="2026/a-mix.mp4", title="混合行",
                video_path=vid,
                speech=[
                    {"startMs": 1000, "endMs": 3000, "text": "别处来的台词一字不差", "source": "cloud", "by": None},
                    {"startMs": 4000, "endMs": 6000, "text": "人改过的台词一字不差", "source": "local", "by": "human"},
                    {"startMs": 7000, "endMs": 8000, "text": "旧的本地自动行", "source": "local", "by": None},
                ],
                speech_state={"state": "pending", "at": "2026-12-25T10:00:00Z"},
            )
            cli_path = _make_fake_whisper(
                root / "fake-whisper",
                """
import json, sys
from pathlib import Path
of = sys.argv[sys.argv.index("-of") + 1]
data = {"transcription": [
    {"offsets": {"from": 1000, "to": 3000}, "text": "想覆盖云端的句"},
    {"offsets": {"from": 4000, "to": 6000}, "text": "想覆盖人工的句"},
    {"offsets": {"from": 7000, "to": 9000}, "text": "新的本地句"},
]}
Path(of + ".json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
""",
            )
            with mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path), "PHOTO_MODELS_DIR": str(models_dir)}):
                counts = local_speech._speech_counts(app, ready=True)
                pending = local_speech._pending_video_ids(app)
                self.assertEqual(counts, {"done": 1, "pending": 1, "noVoice": 1, "failed": 0})
                self.assertEqual(pending, ["a-mix"])
                self.assertEqual(local_speech.speech_of(app, "a-cloud")["state"], "done")
                self.assertEqual(local_speech.speech_of(app, "a-novoice")["state"], "no_voice")

                res = local_speech.transcribe_local(app)
                self.assertEqual(res["done"], 1)

                idx = asset_library_index.load_index(app.asset_index_path)
                mix_rows = asset_library_index.get_asset(idx, "a-mix")["versions"][-1]["speech"]
                self.assertEqual(
                    [(r["startMs"], r["endMs"], r["text"], r.get("source"), r.get("by")) for r in mix_rows],
                    [
                        (1000, 3000, "别处来的台词一字不差", "cloud", None),
                        (4000, 6000, "人改过的台词一字不差", "local", "human"),
                        (7000, 9000, "新的本地句", "local", None),
                    ],
                )

    def test_retry_backoff_persisted_and_duration_timeouts(self):
        self.assertGreater(local_speech._ffmpeg_timeout_s(3600), local_speech._ffmpeg_timeout_s(10))
        self.assertGreater(local_speech._whisper_timeout_s(3600), local_speech._whisper_timeout_s(10))
        self.assertGreaterEqual(local_speech._ffmpeg_timeout_s(0), local_speech._FFMPEG_MIN_TIMEOUT_S)
        self.assertGreaterEqual(local_speech._whisper_timeout_s(0), local_speech._WHISPER_MIN_TIMEOUT_S)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir = root / "state", root / "media", root / "models"
            models = _write_fake_models(models_dir)
            app = _make_fake_app(state_dir, media_root, models_dir, models)
            vid = _make_video(root / "bad.mp4", duration_s=2.0, with_audio=True)
            sha = _seed_index_with_video(
                app.asset_index_path, media_root, asset_id="a-bad", rel_path="2026/a-bad.mp4", title="坏条",
                video_path=vid, duration_ms=1800_000,
            )

            t0 = 1_700_000_000.0
            # Attempt 1 fails -> count=1, wait 10 min (600s).
            local_speech._record_retry_failure(app, sha, now=t0)
            local_speech._write_asset_speech(app, "a-bad", sha, state="failed", has_voice=None)
            self.assertEqual(local_speech._pending_video_ids(app, respect_retry=True, now=t0 + 599), [])
            self.assertEqual(local_speech._pending_video_ids(app, respect_retry=True, now=t0 + 600), ["a-bad"])

            # Attempt 2 fails -> count=2, wait 1 hour (3600s).
            local_speech._record_retry_failure(app, sha, now=t0 + 600)
            self.assertEqual(local_speech._pending_video_ids(app, respect_retry=True, now=t0 + 600 + 3599), [])
            self.assertEqual(local_speech._pending_video_ids(app, respect_retry=True, now=t0 + 600 + 3600), ["a-bad"])

            # Attempt 3 fails -> count=3, exhausted! Never auto-retries again even after a month.
            local_speech._record_retry_failure(app, sha, now=t0 + 4200)
            self.assertEqual(local_speech._pending_video_ids(app, respect_retry=True, now=t0 + 3_000_000), [])
            persisted = json.loads(local_speech._state_file(app).read_text(encoding="utf-8"))
            self.assertEqual(persisted["retries"][sha]["count"], 3)

            # Manual retry clears counter and runs cleanly.
            cli_path = _make_fake_whisper(
                root / "fake-whisper",
                """
import json, sys
from pathlib import Path
of = sys.argv[sys.argv.index("-of") + 1]
Path(of + ".json").write_text(json.dumps({"transcription": [{"offsets": {"from": 1000, "to": 2000}, "text": "手动重试成功"}]}, ensure_ascii=False), encoding="utf-8")
""",
            )
            with mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path), "PHOTO_MODELS_DIR": str(models_dir)}):
                res = local_speech.transcribe_local(app, asset_ids=["a-bad"])
                self.assertEqual(res["done"], 1)
            persisted_after = json.loads(local_speech._state_file(app).read_text(encoding="utf-8"))
            self.assertNotIn(sha, persisted_after.get("retries") or {})

    def test_unplugged_disk_stays_pending_and_resumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir, ext_root = root / "state", root / "media", root / "models", root / "ext"
            models = _write_fake_models(models_dir)
            app = _make_fake_app(state_dir, media_root, models_dir, models)

            vid = _make_video(root / "ext.mp4", duration_s=2.0, with_audio=True)
            ext_file = ext_root / "2026/a-ext.mp4"
            ext_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(vid, ext_file)
            sha = _sha256_file(ext_file)
            index = asset_library_index.load_index(app.asset_index_path)
            updated, _ = asset_library_index.upsert_asset(index, {
                "asset_id": "a-ext",
                "title": "盘上的视频",
                "category": "video",
                "public_status": "可以",
                "card_path": "assets/a-ext.asset.md",
                "icloud_copy": None,
                "source_relative_path": "2026/a-ext.mp4",
                "source_project": "p1",
                "source": "p1",
                "source_sha256": sha,
                "source_size": ext_file.stat().st_size,
                "notes": "",
                "tags": [],
                "uses": [],
                "cuts": [],
                "durationMs": 2000,
                "locations": [{"path": "2026/a-ext.mp4", "locationId": "disk1", "kind": "original", "verified": True, "sha256": sha}],
                "speech": [],
            })
            asset_library_index.save_index(app.asset_index_path, updated)

            # Also seed an online corrupt video that IS readable on disk path but fails ffmpeg -> must be failed!
            bad_vid = media_root / "2026/a-corrupt.mp4"
            bad_vid.parent.mkdir(parents=True, exist_ok=True)
            bad_vid.write_bytes(b"not a valid video container")
            _seed_index_with_video(
                app.asset_index_path, media_root, asset_id="a-corrupt", rel_path="2026/a-corrupt.mp4",
                title="损坏视频", video_path=bad_vid,
            )

            cli_path = _make_fake_whisper(
                root / "fake-whisper",
                """
import json, sys
from pathlib import Path
of = sys.argv[sys.argv.index("-of") + 1]
Path(of + ".json").write_text(json.dumps({"transcription": [{"offsets": {"from": 0, "to": 1000}, "text": "插盘后转好了"}]}, ensure_ascii=False), encoding="utf-8")
""",
            )
            with mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path), "PHOTO_MODELS_DIR": str(models_dir)}):
                with mock.patch.object(local_speech.take_assets, "_resolve_location_root", return_value=(None, "unplugged")):
                    outcome = local_speech._transcribe_one_asset(
                        app, "a-ext", str(cli_path), models_dir / "ggml-large-v3-turbo-q5_0.bin", None
                    )
                    self.assertEqual(outcome, "offline")
                    self.assertEqual(local_speech.speech_of(app, "a-ext")["state"], "pending")
                    st_after = local_speech._read_state(app)
                    self.assertNotIn(sha, st_after.get("retries") or {})

                # Online corrupt video raises and marks failed; plugging disk back in finishes a-ext.
                with self.assertRaises(local_speech.LocalSpeechError):
                    local_speech.transcribe_local(app, asset_ids=["a-corrupt"])
                self.assertEqual(local_speech.speech_of(app, "a-corrupt")["state"], "failed")

                def _resolve_online(_app, loc_id, local_root):
                    if loc_id == "disk1":
                        return ext_root, "online"
                    return local_root, "online"

                with mock.patch.object(local_speech.take_assets, "_resolve_location_root", side_effect=_resolve_online):
                    res_ok = local_speech.transcribe_local(app, asset_ids=["a-ext"])
                    self.assertEqual(res_ok["done"], 1)
                    self.assertEqual(local_speech.speech_of(app, "a-ext")["rows"][0]["text"], "插盘后转好了")

    def test_stop_kills_process_group_clears_marker_and_resumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir = root / "state", root / "media", root / "models"
            models = _write_fake_models(models_dir)
            app = _make_fake_app(state_dir, media_root, models_dir, models)

            # Stopping when idle must NOT leave a stop marker.
            local_speech.stop_speech(app)
            self.assertFalse(local_speech._stop_file(app).exists())

            vid = _make_video(root / "sleep.mp4", duration_s=2.0, with_audio=True)
            sha = _seed_index_with_video(
                app.asset_index_path, media_root, asset_id="a-sleep", rel_path="2026/a-sleep.mp4", title="慢视频", video_path=vid
            )
            pid_file = root / "pids.json"
            cli_path = _make_fake_whisper(
                root / "fake-whisper",
                """
import json, os, subprocess, sys, time
from pathlib import Path
if os.environ.get("FAST_WHISPER") == "1":
    of = sys.argv[sys.argv.index("-of") + 1]
    Path(of + ".json").write_text(json.dumps({"transcription": [{"offsets": {"from": 0, "to": 1000}, "text": "重开后转好了"}]}, ensure_ascii=False), encoding="utf-8")
    sys.exit(0)
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path(os.environ["PID_FILE"]).write_text(json.dumps({"parent": os.getpid(), "child": child.pid}))
time.sleep(60)
""",
            )

            def _pid_alive(pid: int) -> bool:
                try:
                    os.kill(pid, 0)
                    return True
                except ProcessLookupError:
                    return False

            done_ev = threading.Event()
            with mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path), "PHOTO_MODELS_DIR": str(models_dir), "PID_FILE": str(pid_file)}):
                def _runner():
                    try:
                        local_speech.transcribe_local(app, asset_ids=["a-sleep"], background=False)
                    finally:
                        done_ev.set()

                t = threading.Thread(target=_runner, daemon=True)
                t.start()

                deadline = time.monotonic() + 10.0
                while not pid_file.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(pid_file.exists(), "fake whisper did not start")
                pids = json.loads(pid_file.read_text())

                t_stop = time.monotonic()
                local_speech.stop_speech(app)
                self.assertTrue(done_ev.wait(timeout=5.0), "worker did not exit within 5s after stop")
                self.assertLess(time.monotonic() - t_stop, 5.0)
                time.sleep(0.1)
                self.assertFalse(_pid_alive(pids["parent"]), "whisper parent process still alive")
                self.assertFalse(_pid_alive(pids["child"]), "whisper child process still alive")
                self.assertFalse(local_speech._stop_file(app).exists(), "stop marker was not cleared")
                self.assertEqual(local_speech.speech_of(app, "a-sleep")["state"], "pending")
                self.assertNotIn(sha, local_speech._read_state(app).get("retries") or {})
                paused, _ = local_speech._get_watcher_pause(app)
                self.assertTrue(paused)

            # Simulating restart clears pause and finishes transcription.
            with mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path), "PHOTO_MODELS_DIR": str(models_dir), "FAST_WHISPER": "1"}):
                local_speech._clear_watcher_paused(app)
                res = local_speech.transcribe_local(app, asset_ids=["a-sleep"], background=False)
                self.assertEqual(res["done"], 1)
                self.assertEqual(local_speech.speech_of(app, "a-sleep")["rows"][0]["text"], "重开后转好了")

    def test_resume_space_calculation_and_oversized_download_abort(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir = root / "state", root / "media", root / "models"
            cli_path = _make_fake_whisper(root / "fake-whisper", "import sys; sys.exit(0)\n")
            data = os.urandom(1000)
            models = [{"key": "asr", "filename": "asr.bin", "url": "http://127.0.0.1:1/never", "size": 1000, "sha256": _sha256_bytes(data)}]
            app = _make_fake_app(state_dir, media_root, models_dir, models)
            models_dir.mkdir(parents=True, exist_ok=True)
            (models_dir / "asr.bin.part").write_bytes(data[:400])

            # 2 * 1000 - 400 = 1600 needed free.
            with mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path)}):
                with mock.patch.object(shutil, "disk_usage", return_value=SimpleNamespace(total=5000, used=3500, free=1500)):
                    st_low = local_speech.speech_state(app)
                    self.assertEqual(st_low["state"], "no_space")
                    self.assertEqual(st_low["shortBytes"], 100)
                with mock.patch.object(shutil, "disk_usage", return_value=SimpleNamespace(total=5000, used=3300, free=1700)):
                    st_ok = local_speech.speech_state(app)
                    self.assertNotEqual(st_ok["state"], "no_space")
                    self.assertEqual(st_ok["shortBytes"], 0)

            # Oversized download must stop immediately and not keep bloated .part.
            (models_dir / "asr.bin.part").unlink()
            oversized_payload = {"asr.bin": os.urandom(50_000)}
            with _block_external_network(), _fake_model_server(oversized_payload) as (base_url, _srv):
                small_models = [{"key": "asr", "filename": "asr.bin", "url": f"{base_url}/asr.bin", "size": 1000, "sha256": _sha256_bytes(data)}]
                app2 = _make_fake_app(root / "state2", media_root, models_dir, small_models)
                with mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path), "PHOTO_MODELS_DIR": str(models_dir)}):
                    st_over = local_speech.install_model(app2, "asr", background=False)
                    self.assertEqual(st_over["state"], "download_failed")
                    self.assertFalse((models_dir / "asr.bin").exists())
                    self.assertFalse((models_dir / "asr.bin.part").exists())

    def test_concurrent_status_reads_never_block_install_200x(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir = root / "state", root / "media", root / "models"
            cli_path = _make_fake_whisper(root / "fake-whisper", "import sys; sys.exit(0)\n")
            data = b"a" * 500
            models = [{"key": "asr", "filename": "asr.bin", "url": "http://127.0.0.1:1/never", "size": 500, "sha256": _sha256_bytes(data)}]
            app = _make_fake_app(state_dir, media_root, models_dir, models)
            models_dir.mkdir(parents=True, exist_ok=True)
            # Touch lock file so _is_flock_held exercises flock path continuously.
            local_speech._download_lock_path(app).parent.mkdir(parents=True, exist_ok=True)
            local_speech._download_lock_path(app).write_text("", encoding="utf-8")

            stop_reader = threading.Event()
            def _reader():
                while not stop_reader.is_set():
                    local_speech._is_flock_held(local_speech._download_lock_path(app))

            reader_t = threading.Thread(target=_reader, daemon=True)
            reader_t.start()
            try:
                with mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path), "PHOTO_MODELS_DIR": str(models_dir)}), \
                     mock.patch.object(local_speech, "_download_one_model", return_value=None):
                    for i in range(200):
                        # Remove final file check so install_model actually acquires download.lock every time.
                        st = local_speech.install_model(app, "asr", background=False)
                        self.assertIn(st["state"], ("not_installed", "download_failed", "ready"), f"iter {i}: {st}")
            finally:
                stop_reader.set()
                reader_t.join(timeout=5)

    def test_watcher_skips_index_read_when_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir = root / "state", root / "media", root / "models"
            models = _write_fake_models(models_dir)
            app = _make_fake_app(state_dir, media_root, models_dir, models)
            vid = _make_video(root / "w.mp4", duration_s=1.0, with_audio=True)
            _seed_index_with_video(
                app.asset_index_path, media_root, asset_id="a-w1", rel_path="2026/a-w1.mp4", title="已转",
                video_path=vid, speech=[{"startMs": 0, "endMs": 1000, "text": "已有", "source": "local", "by": None}],
            )
            cli_path = _make_fake_whisper(
                root / "fake-whisper",
                """
import json, sys
from pathlib import Path
of = sys.argv[sys.argv.index("-of") + 1]
Path(of + ".json").write_text(json.dumps({"transcription": [{"offsets": {"from": 0, "to": 1000}, "text": "新归档转好了"}]}, ensure_ascii=False), encoding="utf-8")
""",
            )
            orig_read = asset_library_index._read
            read_count = {"n": 0}
            def _counting_read(path):
                read_count["n"] += 1
                return orig_read(path)

            with mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path), "PHOTO_MODELS_DIR": str(models_dir)}), \
                 mock.patch.object(local_speech, "_BOOT_POLL_INTERVAL_S", 0.05), \
                 mock.patch.object(asset_library_index, "_read", side_effect=_counting_read):
                local_speech.footage_boot(app)
                try:
                    time.sleep(0.55)
                    count_idle = read_count["n"]
                    self.assertLessEqual(count_idle, 2, f"watcher re-read unchanged index {count_idle} times")

                    # Archive a new video -> watcher picks it up automatically.
                    _seed_index_with_video(
                        app.asset_index_path, media_root, asset_id="a-w2", rel_path="2026/a-w2.mp4", title="新归档", video_path=vid,
                    )
                    deadline = time.monotonic() + 5.0
                    while time.monotonic() < deadline:
                        if local_speech.speech_of(app, "a-w2")["state"] == "done":
                            break
                        time.sleep(0.05)
                    self.assertEqual(local_speech.speech_of(app, "a-w2")["rows"][0]["text"], "新归档转好了")
                finally:
                    local_speech.shutdown_speech(app)

    def test_live_server_speech_run_is_async(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir = root / "state", root / "media", root / "models"
            cli_path = _make_fake_whisper(
                root / "fake-whisper",
                """
import json, sys, time
from pathlib import Path
time.sleep(1.5)
of = sys.argv[sys.argv.index("-of") + 1]
Path(of + ".json").write_text(json.dumps({"transcription": [{"offsets": {"from": 2000, "to": 4000}, "text": "后台跑完的句子"}]}, ensure_ascii=False), encoding="utf-8")
""",
            )
            trash = _TempTrashBackend(root / "trash")
            with _block_external_network(), \
                 mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path), "PHOTO_MODELS_DIR": str(models_dir), "LOCAL_MEDIA_ROOT": str(media_root)}), \
                 _live_server(state_dir, trash) as (_server, app, port, headers):
                app.speech_models_dir = models_dir
                app.speech_models = _write_fake_models(models_dir)
                vid = _make_video(root / "async.mp4", duration_s=2.0, with_audio=True)
                _seed_index_with_video(app.asset_index_path, media_root, asset_id="a-async", rel_path="2026/a-async.mp4", title="异步视频", video_path=vid)

                t0 = time.monotonic()
                s, body = _post_op(port, headers, "footage.speech.run", {"assetIds": ["a-async"]})
                elapsed = time.monotonic() - t0
                self.assertEqual(s, 200, body)
                self.assertEqual(body["data"], {"started": True, "pending": 1})
                self.assertLess(elapsed, 0.5, f"footage.speech.run blocked for {elapsed:.2f}s")

                deadline = time.monotonic() + 10.0
                got = None
                while time.monotonic() < deadline:
                    s2, body2 = _post_op(port, headers, "footage.speech.of", {"assetId": "a-async"})
                    if s2 == 200 and body2["data"]["state"] == "done":
                        got = body2["data"]
                        break
                    time.sleep(0.15)
                self.assertIsNotNone(got)
                self.assertEqual(got["rows"][0]["text"], "后台跑完的句子")

    def test_watcher_transcribes_video_arriving_mid_round(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir = root / "state", root / "media", root / "models"
            models = _write_fake_models(models_dir)
            app = _make_fake_app(state_dir, media_root, models_dir, models)
            vid = _make_video(root / "v.mp4", duration_s=1.0, with_audio=True)
            _seed_index_with_video(
                app.asset_index_path, media_root, asset_id="a-mid1", rel_path="2026/a-mid1.mp4", title="第1条", video_path=vid
            )
            started_ev = root / "mid1.started"
            release_ev = root / "mid1.release"
            cli_path = _make_fake_whisper(
                root / "fake-whisper",
                """
import json, os, sys, time
from pathlib import Path
started = Path(os.environ["MID_STARTED"])
release = Path(os.environ["MID_RELEASE"])
if not started.exists():
    started.write_text("1", encoding="utf-8")
    deadline = time.monotonic() + 10.0
    while not release.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
of = sys.argv[sys.argv.index("-of") + 1]
Path(of + ".json").write_text(json.dumps({"transcription": [{"offsets": {"from": 0, "to": 1000}, "text": "转好了"}]}, ensure_ascii=False), encoding="utf-8")
""",
            )
            with mock.patch.dict(os.environ, {
                "PHOTO_WHISPER_CLI": str(cli_path),
                "PHOTO_MODELS_DIR": str(models_dir),
                "MID_STARTED": str(started_ev),
                "MID_RELEASE": str(release_ev),
            }), mock.patch.object(local_speech, "_BOOT_POLL_INTERVAL_S", 0.05):
                local_speech.footage_boot(app)
                try:
                    deadline = time.monotonic() + 10.0
                    while not started_ev.exists() and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(started_ev.exists(), "first video did not start")
                    # Archive video 2 while video 1 is still transcribing; after release, index stops changing.
                    _seed_index_with_video(
                        app.asset_index_path, media_root, asset_id="a-mid2", rel_path="2026/a-mid2.mp4", title="第2条", video_path=vid
                    )
                    release_ev.write_text("1", encoding="utf-8")
                    deadline = time.monotonic() + 10.0
                    while time.monotonic() < deadline:
                        if local_speech.speech_of(app, "a-mid1")["state"] == "done" and local_speech.speech_of(app, "a-mid2")["state"] == "done":
                            break
                        time.sleep(0.05)
                    self.assertEqual(local_speech.speech_of(app, "a-mid1")["state"], "done")
                    self.assertEqual(local_speech.speech_of(app, "a-mid2")["state"], "done")
                finally:
                    local_speech.shutdown_speech(app)

    def test_watcher_100_offline_assets_skips_index_reads_for_minute(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir, ext_root = root / "state", root / "media", root / "models", root / "ext"
            models = _write_fake_models(models_dir)
            app = _make_fake_app(state_dir, media_root, models_dir, models)
            vid = _make_video(root / "ext.mp4", duration_s=1.0, with_audio=True)
            ext_file = ext_root / "2026/shared.mp4"
            ext_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(vid, ext_file)
            sha = _sha256_file(ext_file)
            size = ext_file.stat().st_size

            index = asset_library_index.empty_index()
            for i in range(100):
                aid = f"a-off-{i:03d}"
                item_sha = sha if i == 0 else hashlib.sha256(f"off-fake-{i}".encode("utf-8")).hexdigest()
                item_rel = "2026/shared.mp4" if i == 0 else f"2026/off-{i:03d}.mp4"
                index, _ = asset_library_index.upsert_asset(index, {
                    "asset_id": aid,
                    "title": f"离线视频{i}",
                    "category": "video",
                    "public_status": "可以",
                    "card_path": f"assets/{aid}.asset.md",
                    "icloud_copy": None,
                    "source_relative_path": item_rel,
                    "source_project": "p1",
                    "source": "p1",
                    "source_sha256": item_sha,
                    "source_size": size,
                    "notes": "",
                    "tags": [],
                    "uses": [],
                    "cuts": [],
                    "durationMs": 1000,
                    "locations": [{"path": item_rel, "locationId": "disk1", "kind": "original", "verified": True, "sha256": item_sha}],
                    "speech": [],
                })
            asset_library_index.save_index(app.asset_index_path, index)

            cli_path = _make_fake_whisper(
                root / "fake-whisper",
                """
import json, sys
from pathlib import Path
of = sys.argv[sys.argv.index("-of") + 1]
Path(of + ".json").write_text(json.dumps({"transcription": [{"offsets": {"from": 0, "to": 1000}, "text": "盘回来转好了"}]}, ensure_ascii=False), encoding="utf-8")
""",
            )
            disk_state = {"online": False}
            fake_clock = {"t": 1_700_000_000.0}
            read_count = {"n": 0}
            orig_read = asset_library_index._read

            def _counting_read(path):
                read_count["n"] += 1
                return orig_read(path)

            resolve_calls = {"n": 0}

            def _resolve(_app, loc_id, local_root):
                if loc_id == "disk1":
                    resolve_calls["n"] += 1
                    return (ext_root, "online") if disk_state["online"] else (None, "unplugged")
                return local_root, "online"

            with mock.patch.dict(os.environ, {"PHOTO_WHISPER_CLI": str(cli_path), "PHOTO_MODELS_DIR": str(models_dir)}), \
                 mock.patch.object(local_speech, "_BOOT_POLL_INTERVAL_S", 0.02), \
                 mock.patch.object(local_speech, "_OFFLINE_RECHECK_S", 5.0), \
                 mock.patch.object(local_speech.time, "time", side_effect=lambda: fake_clock["t"]), \
                 mock.patch.object(local_speech.take_assets, "_resolve_location_root", side_effect=_resolve), \
                 mock.patch.object(asset_library_index, "_read", side_effect=_counting_read):
                warnings = []
                with mock.patch.object(local_speech.LOGGER, "warning", side_effect=lambda *a, **kw: warnings.append((a, kw))):
                    local_speech.footage_boot(app)
                    try:
                        init_deadline = time.monotonic() + 5.0
                        while time.monotonic() < init_deadline:
                            if (
                                read_count["n"] >= 1
                                and resolve_calls["n"] >= 1
                                and not local_speech._is_flock_held(local_speech._worker_lock_path(app))
                            ):
                                break
                            time.sleep(0.02)
                        self.assertGreaterEqual(read_count["n"], 1, "initial scan did not run")
                        self.assertFalse(
                            local_speech._is_flock_held(local_speech._worker_lock_path(app)),
                            "initial offline scan did not release worker lock",
                        )
                        # Advance clock through a full minute (12 * 5s checks) while disk stays unplugged.
                        for _ in range(12):
                            fake_clock["t"] += 5.0
                            time.sleep(0.05)
                        self.assertLessEqual(read_count["n"], 2, f"index read {read_count['n']} times for 100 offline assets over 1m; warnings={warnings}")

                        # Plug disk back in and advance clock past next recheck -> automatically transcribes.
                        disk_state["online"] = True
                        fake_clock["t"] += 6.0
                        deadline = time.monotonic() + 10.0
                        while time.monotonic() < deadline:
                            raw_idx = orig_read(app.asset_index_path)
                            a0 = next((a for a in raw_idx.get("assets") or [] if (a.get("assetId") or a.get("asset_id")) == "a-off-000"), {})
                            if a0.get("speechState", {}).get("state") == "done":
                                break
                            time.sleep(0.05)
                        a0_state = local_speech.speech_of(app, "a-off-000")
                        self.assertEqual(
                            a0_state["state"],
                            "done",
                            f"reads={read_count['n']} clock={fake_clock['t']} st={local_speech._read_state(app)} warnings={warnings}",
                        )
                        self.assertEqual(a0_state["rows"][0]["text"], "盘回来转好了")
                    finally:
                        local_speech.shutdown_speech(app)

    def test_shutdown_kills_subprocess_group_and_resumes_not_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir, media_root, models_dir = root / "state", root / "media", root / "models"
            models = _write_fake_models(models_dir)
            vid = _make_video(root / "shut.mp4", duration_s=2.0, with_audio=True)
            pid_file = root / "shut-pids.json"
            cli_path = _make_fake_whisper(
                root / "fake-whisper",
                """
import json, os, subprocess, sys, time
from pathlib import Path
if os.environ.get("FAST_SHUT") == "1":
    of = sys.argv[sys.argv.index("-of") + 1]
    Path(of + ".json").write_text(json.dumps({"transcription": [{"offsets": {"from": 0, "to": 1000}, "text": "重开接着转好"}]}, ensure_ascii=False), encoding="utf-8")
    sys.exit(0)
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path(os.environ["SHUT_PID_FILE"]).write_text(json.dumps({"parent": os.getpid(), "child": child.pid}))
time.sleep(60)
""",
            )

            def _pid_alive(pid: int) -> bool:
                try:
                    os.kill(pid, 0)
                    return True
                except ProcessLookupError:
                    return False

            trash = _TempTrashBackend(root / "trash")
            with _block_external_network(), \
                 mock.patch.dict(os.environ, {
                     "PHOTO_WHISPER_CLI": str(cli_path),
                     "PHOTO_MODELS_DIR": str(models_dir),
                     "LOCAL_MEDIA_ROOT": str(media_root),
                     "SHUT_PID_FILE": str(pid_file),
                 }):
                with _live_server(state_dir, trash) as (server, app, port, headers):
                    app.speech_models_dir = models_dir
                    app.speech_models = models
                    sha = _seed_index_with_video(
                        app.asset_index_path, media_root, asset_id="a-shut", rel_path="2026/a-shut.mp4", title="退出测试", video_path=vid
                    )
                    s, body = _post_op(port, headers, "footage.speech.run", {"assetIds": ["a-shut"]})
                    self.assertEqual(s, 200, body)
                    deadline = time.monotonic() + 10.0
                    while not pid_file.exists() and time.monotonic() < deadline:
                        time.sleep(0.05)
                    self.assertTrue(pid_file.exists(), "fake whisper did not start")
                    pids = json.loads(pid_file.read_text(encoding="utf-8"))
                    t0 = time.monotonic()
                    server.server_close()
                    elapsed = time.monotonic() - t0
                    self.assertLess(elapsed, 5.0)
                    time.sleep(0.15)
                    self.assertFalse(_pid_alive(pids["parent"]), "whisper parent survived server shutdown")
                    self.assertFalse(_pid_alive(pids["child"]), "whisper child survived server shutdown")
                    self.assertEqual(local_speech.speech_of(app, "a-shut")["state"], "pending")
                    self.assertNotIn(sha, local_speech._read_state(app).get("retries") or {})
                    self.assertFalse(local_speech._stop_file(app).exists())

            # Restart with fast whisper -> finishes without manual retry.
            with mock.patch.dict(os.environ, {
                "PHOTO_WHISPER_CLI": str(cli_path),
                "PHOTO_MODELS_DIR": str(models_dir),
                "FAST_SHUT": "1",
            }):
                app2 = _make_fake_app(state_dir, media_root, models_dir, models)
                res = local_speech.transcribe_local(app2, asset_ids=["a-shut"], background=False)
                self.assertEqual(res["done"], 1)
                self.assertEqual(local_speech.speech_of(app2, "a-shut")["rows"][0]["text"], "重开接着转好")

    def test_is_flock_held_logs_and_assumes_held_on_oserror(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "unreadable.lock"
            lock_path.write_text("", encoding="utf-8")
            with mock.patch.object(local_speech.os, "open", side_effect=PermissionError("denied")), \
                 self.assertLogs(local_speech.LOGGER, level="WARNING") as cm:
                self.assertTrue(local_speech._is_flock_held(lock_path))
            self.assertTrue(any("unreadable.lock" in msg for msg in cm.output))

            with mock.patch.object(local_speech.fcntl, "flock", side_effect=OSError("bad fd")), \
                 self.assertLogs(local_speech.LOGGER, level="WARNING") as cm2:
                self.assertTrue(local_speech._is_flock_held(lock_path))
            self.assertTrue(any("unreadable.lock" in msg for msg in cm2.output))

    def test_logs_omit_paths_and_raw_exception_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cases = [
                (base / "download.lock", "下载"),
                (base / ".transcribe.lock", "转写"),
                (base / "boot.lock", "开机"),
            ]
            for lock_path, expected_label in cases:
                lock_path.write_text("", encoding="utf-8")
                with mock.patch.object(
                    local_speech.os, "open", side_effect=PermissionError(f"secret_denied {lock_path}")
                ), self.assertLogs(local_speech.LOGGER, level="WARNING") as cm:
                    self.assertTrue(local_speech._is_flock_held(lock_path))
                joined = "\n".join(cm.output)
                self.assertIn(expected_label, joined)
                self.assertIn("PermissionError", joined)
                self.assertNotIn("secret_denied", joined)
                self.assertNotIn(str(base), joined)
                self.assertNotRegex(joined, r"(?<!\w)/[^\s]+")

                with mock.patch.object(
                    local_speech.fcntl, "flock", side_effect=OSError(f"secret_inspect {lock_path}")
                ), self.assertLogs(local_speech.LOGGER, level="WARNING") as cm2:
                    self.assertTrue(local_speech._is_flock_held(lock_path))
                joined2 = "\n".join(cm2.output)
                self.assertIn(expected_label, joined2)
                self.assertIn("OSError", joined2)
                self.assertNotIn("secret_inspect", joined2)
                self.assertNotIn(str(base), joined2)
                self.assertNotRegex(joined2, r"(?<!\w)/[^\s]+")

            fake_app = _make_fake_app(base / "state", base / "media", base / "models", [])
            fake_ctx = SimpleNamespace(app=fake_app)
            with mock.patch.object(
                local_speech, "speech_state", side_effect=RuntimeError(f"secret_handler {base}/foo")
            ), self.assertLogs(local_speech.LOGGER, level="ERROR") as cm3:
                status, body = local_speech._handle_speech(fake_ctx, "footage.speech.show", {})
            self.assertEqual(status, 503)
            self.assertFalse(body["ok"])
            joined3 = "\n".join(cm3.output)
            self.assertIn("RuntimeError", joined3)
            self.assertNotIn("secret_handler", joined3)
            self.assertNotIn(str(base), joined3)
            self.assertNotRegex(joined3, r"(?<!\w)/[^\s]+")

            with mock.patch.object(
                local_speech, "_try_acquire_flock", side_effect=RuntimeError(f"secret_boot {base}/bar")
            ), self.assertLogs(local_speech.LOGGER, level="ERROR") as cm4:
                local_speech.footage_boot(fake_app)
            joined4 = "\n".join(cm4.output)
            self.assertIn("RuntimeError", joined4)
            self.assertNotIn("secret_boot", joined4)
            self.assertNotIn(str(base), joined4)
            self.assertNotRegex(joined4, r"(?<!\w)/[^\s]+")

            fake_server = SimpleNamespace(server_close=lambda: None)
            fake_app.server = fake_server
            local_speech._hook_server_close(fake_app)
            with mock.patch.object(
                local_speech, "shutdown_speech", side_effect=RuntimeError(f"secret_shut {base}/baz")
            ), self.assertLogs(local_speech.LOGGER, level="WARNING") as cm5:
                fake_server.server_close()
            joined5 = "\n".join(cm5.output)
            self.assertIn("RuntimeError", joined5)
            self.assertNotIn("secret_shut", joined5)
            self.assertNotIn(str(base), joined5)
            self.assertNotRegex(joined5, r"(?<!\w)/[^\s]+")


if __name__ == "__main__":
    unittest.main()

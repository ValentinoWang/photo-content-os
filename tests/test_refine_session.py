"""E09a: refine_session desk bindings end-to-end tests with synthetic media only."""
from __future__ import annotations

from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from edit_backends.editors import concat_adapter, kdenlive_readback, relink_sources
from edit_backends.interface import BackendError
from media import file_sha256
from scripts.atomic_write import atomic_write_bytes, atomic_write_text, write_json_atomic
from studio.desk.editor_choice import editor_choice
from studio.desk.registry import Registry
from studio.desk.runtime import run_operation
from studio.project_store import ProjectStore
from studio.roughcut import application as roughcut_app
from studio.roughcut import refine_session
from studio.roughcut.constants import FILM_LEDGER_FILENAME
from studio.roughcut.export_ticket import issue_export, receive_export, resume_exports, tickets_for
from studio.roughcut.film_store import list_films, show_film
from studio.roughcut.store import digest
from studio.routes import edit as edit_routes


def _make_video(path: Path, *, width: int = 320, height: int = 180, fps: int = 30, duration: float = 1.0, color: str = "blue") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"color=c={color}:s={width}x{height}:r={fps}:d={duration}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "96k", "-shortest", str(path),
    ]
    subprocess.run(cmd, check=True, timeout=60)


def _probe_video_info(path: Path) -> dict:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True, text=True, check=True, timeout=30,
    )
    data = json.loads(res.stdout)
    v = next(s for s in data["streams"] if s["codec_type"] == "video")
    return {
        "width": int(v["width"]),
        "height": int(v["height"]),
        "fps": float(Fraction(v["avg_frame_rate"])),
    }


def _wait_until(pred, *, timeout: float = 15.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(interval)
    return pred()


def _make_fake_concat_app(tmp_path: Path, *, name: str = "Concat.app") -> Path:
    app = tmp_path / name
    binary = app / "Contents" / "MacOS" / "concat"
    binary.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(binary, "#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(binary, 0o755)
    return app


def _install_fake_open_script(monkeypatch, tmp_path: Path, *, write_lock: bool = True):
    """Replace /usr/bin/open and osascript with a script recorder that optionally writes concat.lock."""
    log_file = tmp_path / "open-invocations.jsonl"
    orig_run = subprocess.run
    launches: list[list[str]] = []
    focuses: list[list[str]] = []

    def _fake_run(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd:
            exe = str(cmd[0])
            if exe == "/usr/bin/open":
                cmd_list = [str(x) for x in cmd]
                if "--args" in cmd_list and "--project" in cmd_list:
                    launches.append(cmd_list)
                    p_idx = cmd_list.index("--project") + 1
                    proj_dir = Path(cmd_list[p_idx])
                    if write_lock:
                        atomic_write_text(proj_dir / "concat.lock", f"{os.getpid()}\n", encoding="utf-8")
                    line = json.dumps(cmd_list, ensure_ascii=False) + "\n"
                    prev = log_file.read_text(encoding="utf-8") if log_file.is_file() else ""
                    atomic_write_text(log_file, prev + line, encoding="utf-8")
                else:
                    focuses.append(cmd_list)
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if exe == "/usr/bin/osascript":
                focuses.append([str(x) for x in cmd])
                return subprocess.CompletedProcess(cmd, 0, "", "")
        return orig_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    return launches, focuses, log_file


def _install_fake_concat_mcp(monkeypatch, state_file_getter, *, recorded: list | None = None,
                             width: int = 320, height: int = 180, fps: int = 30,
                             fail_on_call: bool = False):
    class _FakeConcatMCP:
        def __init__(self, *args, **kwargs):
            self.calls = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def _state_file(self) -> Path:
            sf = state_file_getter()
            return Path(sf)

        def call(self, tool, args, **kwargs):
            if fail_on_call:
                raise AssertionError(f"ConcatMCP should not be called: {tool}")
            if recorded is not None:
                recorded.append((tool, args))
            self.calls.append((tool, args))
            sf = self._state_file()
            if tool == "timeline_read":
                return json.loads(sf.read_text(encoding="utf-8"))
            if tool in {"project_open", "project_save", "project_close"}:
                return {"ok": True}
            if tool == "edit_apply":
                data = json.loads(sf.read_text(encoding="utf-8"))
                cmd = args.get("command", args)
                by_id = {m["id"]: m for m in data["media"]}
                for sub in cmd.get("commands", []):
                    if sub.get("op") == "updateMediaPath":
                        by_id[sub["mediaId"]]["path"] = sub["newPath"]
                write_json_atomic(sf, data, ensure_ascii=False, indent=2, cleanup="error")
                return data
            if tool == "export_start":
                out = Path(args["output"])
                req_w = int(args.get("width", width))
                req_h = int(args.get("height", height))
                req_fps = fps
                if args.get("rateNum") and args.get("rateDen"):
                    req_fps = round(float(args["rateNum"]) / float(args["rateDen"]))
                _make_video(out, width=req_w, height=req_h, fps=req_fps, duration=1.0, color="green")
                return {"job": "job-fake-1", "state": "queued"}
            if tool == "export_wait":
                return {"job": args.get("job"), "state": "done"}
            raise AssertionError(f"unexpected tool {tool}")

    monkeypatch.setattr(concat_adapter, "ConcatMCP", _FakeConcatMCP)


def _seed_material_usage(workspace: Path, media_path: Path, asset_id: str = "a1") -> dict:
    from intake import project_usage

    rel = media_path.relative_to(workspace).as_posix()
    sha = file_sha256(media_path)
    size = media_path.stat().st_size
    doc = {
        "schema_version": 1,
        "revision": 1,
        "updated_at": "2026-12-25T00:00:00Z",
        "items": [
            {
                "assetId": asset_id,
                "relPath": rel,
                "sha256": sha,
                "size": size,
                "ranges": [{"startMs": 0, "endMs": 1000}],
                "receiptIds": [f"rcpt-{asset_id}"],
            }
        ],
    }
    usage_path = workspace / project_usage.MATERIAL_USAGE_RELPATH
    write_json_atomic(usage_path, doc, ensure_ascii=False, indent=2, cleanup="error")
    exists, validated = project_usage.load_material_usage(workspace)
    assert exists and validated["items"]
    return {"sha256": sha, "size": size, "rel": rel}


def _seed_concat_attempt(
    workspace: Path,
    *,
    project_id: str,
    project_revision: int,
    plan_revision: int,
    source_video: Path,
    include_sources: bool = True,
    width: int = 320,
    height: int = 180,
    fps: int = 30,
    attempt_name: str | None = None,
) -> tuple[Path, Path, Path, dict]:
    attempt_name = attempt_name or secrets.token_hex(16)
    attempt_dir = workspace / "draft-project" / "roughcut" / str(plan_revision) / attempt_name
    concat_dir = attempt_dir / "concat"
    proj_dir = concat_dir / "concat-project"
    proj_dir.mkdir(parents=True, exist_ok=True)

    sha = file_sha256(source_video)
    size = source_video.stat().st_size
    concat_state = {
        "project": {"width": width, "height": height, "fps": float(fps), "name": proj_dir.name},
        "media": [{"id": "m1", "path": str(source_video.resolve()), "duration": 1.0, "sha256": sha, "size": size}],
        "timeline": {
            "duration": 1.0,
            "tracks": [{"id": "t1", "index": 0}],
            "clips": [
                {"id": "c1", "kind": "video", "media": "m1", "track": "t1", "start": 0.0, "end": 1.0, "sourceStart": 0.0, "duration": 1.0}
            ],
        },
    }
    concat_json = proj_dir / "concat.json"
    write_json_atomic(concat_json, concat_state, ensure_ascii=False, indent=2, cleanup="error")

    receipt = {
        "editor_backend": "concat",
        "status": "candidate",
        "mode": "multi_source_edl",
        "project_id": project_id,
        "project_revision": project_revision,
        "project_dir": str(proj_dir.resolve()),
        "source": str(source_video.resolve()),
        "fps": float(fps),
        "delivery_spec": None,
        "video_track": "t1",
        "readback": {"pictures": [], "duration": 1.0},
    }
    if include_sources:
        receipt["sources"] = [{"mediaId": "m1", "path": str(source_video.resolve()), "sha256": sha, "size": size}]
    write_json_atomic(concat_dir / "render-result.json", receipt, ensure_ascii=False, indent=2, cleanup="error")

    edl = {
        "schema_version": "edit_decision_list_v1",
        "project_id": project_id,
        "project_revision": project_revision,
        "source_script_used": False,
        "provenance": {
            "kind": "media_first_planner",
            "planner": "roughcut_planner",
            "planner_version": "1",
            "preset_id": "trip",
            "input_digest": "0" * 64,
        },
        "clips": [
            {
                "slot": 1,
                "shot_id": "s1",
                "layer": "primary",
                "role": "b_roll",
                "time_range": "0.000-1.000",
                "source_file": str(source_video.resolve()),
                "source_start_sec": 0.0,
                "source_end_sec": 1.0,
                "purpose": "test",
                "visual_need": "test",
                "edit_note": "test",
                "caption": "测试字幕",
            }
        ],
        "captions": [{"text": "测试字幕", "start_sec": 0.0, "end_sec": 0.8}],
        "music": [],
        "audio_beds": [],
    }
    edl_path = attempt_dir / "06_edit_decision_list.json"
    write_json_atomic(edl_path, edl, ensure_ascii=False, indent=2, cleanup="error")
    edl_digest = file_sha256(edl_path)

    preview_path = attempt_dir / "preview.mp4"
    _make_video(preview_path, width=width, height=height, fps=fps, duration=1.0, color="blue")

    note_path = attempt_dir / "剪辑手法交接说明.txt"
    atomic_write_text(note_path, "剪辑交接说明\n\n镜头：1 个；总时长：1.00 秒。\n", encoding="utf-8")

    proj_art_id = "draft-proj-" + secrets.token_hex(6)
    edl_art_id = "draft-edl-" + secrets.token_hex(6)
    prev_art_id = "draft-prev-" + secrets.token_hex(6)
    guide_art_id = "guide-" + secrets.token_hex(6)
    st = concat_json.stat()
    rel_root = attempt_dir.relative_to(workspace).as_posix()

    artifacts = [
        {"id": prev_art_id, "kind": "preview", "content_type": "video/mp4", "revision": plan_revision, "shot_id": None, "url": f"/api/review/pieces/{project_id}/roughcut/media/{prev_art_id}"},
        {"id": edl_art_id, "kind": "draft", "content_type": "application/json", "revision": plan_revision, "shot_id": None, "url": f"/api/review/pieces/{project_id}/roughcut/media/{edl_art_id}"},
        {"id": proj_art_id, "kind": "draft", "content_type": "application/vnd.concat.project+json", "revision": plan_revision, "shot_id": None, "url": f"/api/review/pieces/{project_id}/roughcut/media/{proj_art_id}"},
        {"id": guide_art_id, "kind": "guide", "content_type": "text/plain; charset=utf-8", "revision": plan_revision, "shot_id": None, "url": f"/api/review/pieces/{project_id}/roughcut/media/{guide_art_id}"},
    ]
    artifact_index = {
        prev_art_id: {"relative_path": preview_path.relative_to(workspace).as_posix(), "allowed_root": rel_root, "content_type": "video/mp4"},
        edl_art_id: {"relative_path": edl_path.relative_to(workspace).as_posix(), "allowed_root": rel_root, "content_type": "application/json"},
        proj_art_id: {"relative_path": concat_json.relative_to(workspace).as_posix(), "allowed_root": rel_root, "content_type": "application/vnd.concat.project+json", "stamp": [st.st_size, st.st_mtime_ns, st.st_ctime_ns]},
        guide_art_id: {"relative_path": note_path.relative_to(workspace).as_posix(), "allowed_root": rel_root, "content_type": "text/plain; charset=utf-8"},
    }
    attempt_receipt = {
        "schema_version": "roughcut_draft_receipt_v1",
        "status": "done",
        "editor": "concat",
        "method": "external",
        "preview_duration_sec": 1.0,
        "edl_digest": edl_digest,
        "artifacts": [
            {**a, **artifact_index[a["id"]], "sha256": file_sha256(workspace / artifact_index[a["id"]]["relative_path"])}
            for a in artifacts
        ],
    }
    write_json_atomic(attempt_dir / "receipt.json", attempt_receipt, ensure_ascii=False, indent=2, cleanup="error")
    draft_info = {
        "directory": str(attempt_dir),
        "project_dir": proj_dir,
        "concat_json": concat_json,
        "edl_digest": edl_digest,
        "artifacts": artifacts,
        "artifact_index": artifact_index,
        "guide_artifact_id": guide_art_id,
        "project_artifact_id": proj_art_id,
        "receipt_path": str(attempt_dir / "receipt.json"),
    }
    return attempt_dir, proj_dir, concat_json, draft_info


def _build_env(tmp_path: Path, monkeypatch, *, concat_ready: bool = True, kdenlive_ready: bool = False,
               chatcut_ready: bool = False, openchatcut_ready: bool = False, created_choice: bool = True,
               include_draft: bool = True, include_sources: bool = True, width: int = 320, height: int = 180, fps: int = 30):
    media_root = tmp_path / "media"
    workspace = media_root / "piece-ws"
    workspace.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    concat_app = _make_fake_concat_app(tmp_path)
    monkeypatch.setenv("CONTENT_OS_CONCAT_APP", str(concat_app))
    monkeypatch.setattr(refine_session, "MODE_PATH", tmp_path / "no-mode.json")

    source_video = workspace / "clip_a.mp4"
    _make_video(source_video, width=width, height=height, fps=fps, duration=1.0, color="blue")
    _seed_material_usage(workspace, source_video)

    shots_dir = workspace / "ai-analysis" / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    shot_doc = {
        "run_status": "complete",
        "hook_candidates": [],
        "shots": [
            {
                "id": "s1",
                "media_id": "m1",
                "kind": "video",
                "scene": "travel",
                "source_relative_path": "clip_a.mp4",
                "start_sec": 0.0,
                "end_sec": 1.0,
                "status": "selected",
                "has_audio": True,
            }
        ],
    }
    manifest_doc = {
        "items": [
            {
                "id": "m1",
                "media_id": "m1",
                "media_type": "video",
                "relative_path": "clip_a.mp4",
                "sha256": file_sha256(source_video),
                "has_audio": True,
            }
        ]
    }
    from studio.media_review import digest as review_digest
    decisions_doc = {
        "version": 1,
        "shots": {"s1": {"status": "selected", "decided_at": "2026-12-25T00:00:00Z"}},
        "confirmation": {
            "confirmed_at": "2026-12-25T00:00:00Z",
            "selection_digest": review_digest(["s1"]),
            "evidence_digest": review_digest(shot_doc),
        },
    }
    write_json_atomic(shots_dir / "shots.json", shot_doc, ensure_ascii=False, indent=2, cleanup="error")
    write_json_atomic(workspace / "ai-analysis" / "media-manifest.json", manifest_doc, ensure_ascii=False, indent=2, cleanup="error")
    write_json_atomic(shots_dir / "decisions.json", decisions_doc, ensure_ascii=False, indent=2, cleanup="error")

    music_dir = media_root / "library" / "music" / "track1"
    music_dir.mkdir(parents=True, exist_ok=True)
    music_wav = music_dir / "song.wav"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=520:duration=3", str(music_wav)],
        check=True, timeout=30,
    )
    write_json_atomic(music_dir / "track.json", {"file_sha256": "track1", "audio_file": "song.wav"}, cleanup="error")

    state_dir = tmp_path / "state"
    store = ProjectStore(state_dir)
    project = store.create_project(title="精修测试作品")
    pid = project["id"]
    store.connect_workspace(pid, str(workspace), expected_revision=project["revision"])
    project = store.get_project(pid)

    choice = editor_choice(store, pid, created=created_choice)

    doctor_checks = [
        {"id": "concat", "status": "ready" if concat_ready else "missing"},
        {"id": "kdenlive", "status": "ready" if kdenlive_ready else "missing"},
        {"id": "edit_tool_openchatcut", "status": "ready" if openchatcut_ready else "missing"},
        {"id": "jianying", "status": "missing"},
    ]

    class _FakeServer:
        server_address = ("127.0.0.1", 43210)

    class _FakeApp:
        def __init__(self):
            self.store = store
            self.server = _FakeServer()
            self.doctor_checks = doctor_checks
            self.doctor_checked_at = "2026-12-25T00:00:00Z"
            self.chatcut_mcp = SimpleNamespace(state={"available": chatcut_ready, "visible": chatcut_ready})
            self.media_review = SimpleNamespace(
                piece=lambda p: {"title": p["title"], "group_title": "测试项目", "videos": 1, "photos": 0, "cover": None},
                shots=lambda _pid: {"shots": [], "counts": {"selected": 1}, "confirmed": True},
                workspace=lambda _pid: workspace,
            )

        def _video_editor_choice(self, project_id, value=None):
            return editor_choice(self.store, project_id, value, created=created_choice)

        def video_editor_choice(self, project_id, value=None):
            return self._video_editor_choice(project_id, value)

    app = _FakeApp()
    registry = Registry()
    edit_routes.register(registry)

    beat_map = {
        "track_id": "track1",
        "title": "测试歌曲",
        "duration_seconds": 10.0,
        "bpm": 120,
        "meter": 4,
        "beats": [i * 0.5 for i in range(20)],
        "downbeats": [i * 2.0 for i in range(5)],
        "beat_energy": [0.5] * 20,
        "sections": [{"start": 0.0, "end": 10.0, "kind": "build"}],
        "registry_version": 1,
    }
    service = roughcut_app.for_application(app)
    service.beat_loader = lambda tid, media_root=None: beat_map

    # Build a valid roughcut plan and draft state matching RoughcutStore schemas strictly.
    context = service._context(pid, transcripts=True)
    settings, builtins = service._config()
    preset = builtins[0]
    selection = {
        "playlist": [{"id": "song-1", "track_id": "track1"}],
        "preset_id": preset["id"],
        "preset_revision": preset["revision"],
        "technique_overrides": {},
        "occurrence_overrides": {},
        "swap_positions": {},
    }
    analysis = service._analysis(selection["playlist"])
    binding = service._binding(context, selection, preset, settings, analysis)

    from creative.roughcut_planner import plan_roughcut
    plan_shots = [dict(s, end_sec=6.0) for s in context["shots"]]
    plan_preset = {
        "id": preset["id"],
        "name": preset["name"],
        "category": preset["category"],
        "description": preset["description"],
        **preset["recipe"],
    }
    plan = plan_roughcut(
        shots=plan_shots,
        beat_maps={"track1": beat_map},
        playlist=selection["playlist"],
        preset=plan_preset,
        settings=settings,
        transcripts={},
    )
    valid_checks = [
        {"id": k, "status": "passed"}
        for k in ("source_ranges", "shot_identity", "duration", "photos", "audio", "music", "readback")
    ]
    draft_info = None
    attempt_dir = proj_dir = concat_json = None
    edl_digest = "a" * 64
    if include_draft:
        attempt_dir, proj_dir, concat_json, draft_info = _seed_concat_attempt(
            workspace, project_id=pid, project_revision=project["revision"], plan_revision=1,
            source_video=source_video, include_sources=include_sources, width=width, height=height, fps=fps,
        )
        edl_digest = draft_info["edl_digest"]

    published_binding = {**binding, "edl_digest": edl_digest}
    # Use a stub draft generator so auto-draft & reset work fast with real Concat project files.
    state_ref = {"concat_json": concat_json, "proj_dir": proj_dir, "draft_info": draft_info}

    def _stub_compile(**kwargs):
        return {"stub_edl_digest": edl_digest}

    draft_mod = SimpleNamespace(
        compile_roughcut_edl=_stub_compile,
        generate_draft=lambda **kw: _stub_generate_draft(kw),
        ConcatBackend=concat_adapter.Backend,
        Backend=lambda: None,
    )

    def _stub_generate_draft(kw):
        _, new_proj_dir, new_concat_json, new_info = _seed_concat_attempt(
            workspace,
            project_id=pid,
            project_revision=kw["project_revision"],
            plan_revision=kw["plan_revision"],
            source_video=source_video,
            include_sources=True,
            width=width,
            height=height,
            fps=fps,
        )
        state_ref["concat_json"] = new_concat_json
        state_ref["proj_dir"] = new_proj_dir
        state_ref["draft_info"] = new_info
        return {
            "result": {
                "editor": kw["editor_choice"]["editor"],
                "method": kw["editor_choice"]["method"],
                "project_revision": kw["project_revision"],
                "edl_digest": new_info["edl_digest"],
                "checks": [{"id": k, "status": "passed"} for k in ("source_ranges", "shot_identity", "duration", "photos", "audio", "music", "readback")],
                "artifact_ids": [a["id"] for a in new_info["artifacts"]],
            },
            "artifacts": new_info["artifacts"],
            "artifact_index": new_info["artifact_index"],
            "directory": new_info["directory"],
            "receipt_path": new_info["receipt_path"],
            "duration_sec": 1.0,
        }

    # Align edl_digest between published binding and _stub_compile digest.
    compiled_edl_digest = digest(_stub_compile())
    published_binding["edl_digest"] = compiled_edl_digest
    if draft_info is not None:
        draft_info_binding = {**published_binding, "editor_choice_revision": choice["revision"]}
        draft_published = {
            "job_id": "cut-initial",
            "plan_revision": 1,
            "choice": choice,
            "binding": draft_info_binding,
            "result": {
                "editor": choice["editor"],
                "method": choice["method"],
                "project_revision": project["revision"],
                "edl_digest": draft_info["edl_digest"],
                "checks": valid_checks,
                "artifact_ids": [a["id"] for a in draft_info["artifacts"]],
            },
            "artifacts": draft_info["artifacts"],
            "artifact_index": draft_info["artifact_index"],
            "guide_artifact_id": draft_info["guide_artifact_id"],
            "project_artifact_id": draft_info["project_artifact_id"],
        }
    else:
        draft_published = None

    music_facts = service._music_facts(service._music_sources(selection["playlist"]))
    record = {
        "schema_version": "roughcut_store_v1",
        "piece_id": pid,
        "revision": 2,
        "status": "ready",
        "selection": selection,
        "input_binding": published_binding,
        "published": {
            "revision": 1,
            "binding": published_binding,
            "plan": plan,
            "preset": preset,
            "planner_inputs": {"playlist": selection["playlist"]},
            "artifacts": [],
            "artifact_index": {},
            "music_facts": music_facts,
            "playback": {"status": "unavailable", "preview_artifact_id": None, "duration_sec": None, "audio_verified": False, "failure": None},
            "source_audio": [],
        },
        "job_id": None,
        "analysis": analysis,
        "failure": None,
        "preset_previews": [],
        "stop_revisions": {},
        "draft_published": draft_published,
    }
    service.store.write_state(pid, record)
    assert service.store.read_state(pid) is not None

    # Wire stub draft module cleanly for reset/auto-draft tests.
    service._draft_module = lambda: draft_mod
    service.draft_generator = lambda **kw: _stub_generate_draft(kw)
    # Match _run_draft's edl_digest check against the stubbed file digest.
    orig_generate = _stub_generate_draft

    def _matched_generate(kw):
        res = orig_generate(kw)
        edl_path = Path(res["directory"]) / "06_edit_decision_list.json"
        res["result"]["edl_digest"] = file_sha256(edl_path)
        return res

    service.draft_generator = lambda **kw: _matched_generate(kw)

    def call_op(op: str, value: dict):
        ctx = SimpleNamespace(app=app, headers={}, params={}, path=f"/api/desk/{op}")
        return registry.dispatch(ctx, op, value)

    return SimpleNamespace(
        app=app, store=store, service=service, registry=registry, call_op=call_op,
        project_id=pid, project=project, workspace=workspace, source_video=source_video,
        concat_app=concat_app, state_ref=state_ref, media_root=media_root,
    )


def test_edit_routes_registers_all_five_operations(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch)
    ops = {row["op"] for row in env.registry.catalog()["operations"]}
    for expected in ("edit.show", "cut.open", "edit.export", "edit.reset", "edit.handoff"):
        assert expected in ops


def test_window_mode_four_cases(tmp_path, monkeypatch):
    app = _make_fake_concat_app(tmp_path)
    real_digest = file_sha256(app / "Contents" / "MacOS" / "concat")
    mode_file = tmp_path / "mode.json"
    monkeypatch.setattr(refine_session, "MODE_PATH", mode_file)

    # 1. Missing -> dual
    assert refine_session.window_mode() == "dual"

    # 2. Corrupt -> dual
    atomic_write_text(mode_file, "{bad-json", encoding="utf-8")
    assert refine_session.window_mode() == "dual"

    # 3. Digest mismatch -> dual
    write_json_atomic(mode_file, {"mode": "embedded", "app": str(app), "buildDigest": "0" * 64}, cleanup="error")
    assert refine_session.window_mode() == "dual"

    # 4. Exact match -> embedded
    write_json_atomic(mode_file, {"mode": "embedded", "app": str(app), "buildDigest": real_digest}, cleanup="error")
    assert refine_session.window_mode() == "embedded"


def test_embedded_open_passes_app_and_studio_url(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch)
    embed_app = _make_fake_concat_app(tmp_path, name="ConcatEmbed.app")
    real_digest = file_sha256(embed_app / "Contents" / "MacOS" / "concat")
    mode_file = tmp_path / "embed-mode.json"
    write_json_atomic(mode_file, {"mode": "embedded", "app": str(embed_app), "buildDigest": real_digest}, cleanup="error")
    monkeypatch.setattr(refine_session, "MODE_PATH", mode_file)

    _install_fake_concat_mcp(monkeypatch, lambda: env.state_ref["concat_json"])
    launches, _, _ = _install_fake_open_script(monkeypatch, tmp_path)

    status, body = env.call_op("cut.open", {"projectId": env.project_id})
    assert status == 200, body
    assert body["data"]["opened"] is True
    assert body["data"]["window"] == "embedded"
    assert len(launches) == 1
    cmd = launches[0]
    assert str(embed_app.resolve()) in cmd
    assert "--studio-url" in cmd
    url = cmd[cmd.index("--studio-url") + 1]
    assert url == f"http://127.0.0.1:43210/#view=edit&projectId={env.project_id}"


def test_window_mode_caches_app_digest_and_recomputes_when_binary_changes(tmp_path, monkeypatch):
    app = _make_fake_concat_app(tmp_path, name="ConcatCache.app")
    binary = app / "Contents" / "MacOS" / "concat"
    real_digest = file_sha256(binary)
    mode_file = tmp_path / "cache-mode.json"
    write_json_atomic(mode_file, {"mode": "embedded", "app": str(app), "buildDigest": real_digest}, cleanup="error")
    monkeypatch.setattr(refine_session, "MODE_PATH", mode_file)
    refine_session._digest_cache.clear()

    calls = 0
    orig_sha = refine_session.file_sha256

    def _counting_sha(path: Path) -> str:
        nonlocal calls
        calls += 1
        return orig_sha(path)

    monkeypatch.setattr(refine_session, "file_sha256", _counting_sha)

    # Reading 10 times must hash the binary only once.
    results = [refine_session.window_mode() for _ in range(10)]
    assert results == ["embedded"] * 10
    assert calls == 1

    # Replacing the binary must invalidate the cache and recompute.
    atomic_write_text(binary, "#!/bin/sh\n# replaced binary build\nexit 0\n", encoding="utf-8")
    os.chmod(binary, 0o755)
    assert refine_session.window_mode() == "dual"
    assert calls == 2


def test_headless_export_errors_show_message_and_clear_on_retry_success(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, width=320, height=180, fps=30)
    orig_app = env.concat_app

    # 1. Software missing -> 503 + exportError populated, exporting empty.
    missing_app = tmp_path / "DoesNotExist.app"
    monkeypatch.setenv("CONTENT_OS_CONCAT_APP", str(missing_app))
    s_miss, b_miss = env.call_op("edit.export", {"projectId": env.project_id})
    assert s_miss == 503, b_miss
    _, show_miss = env.call_op("edit.show", {"projectId": env.project_id})
    assert show_miss["data"]["exporting"] is None
    assert show_miss["data"]["exportError"] is not None
    assert "软件没装" in show_miss["data"]["exportError"]["message"]

    # 2. Mid-export exception -> exportError populated, exporting empty.
    monkeypatch.setenv("CONTENT_OS_CONCAT_APP", str(orig_app))

    class _ExplodingMCP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def call(self, tool, args, **kwargs):
            if tool == "timeline_read":
                return json.loads(env.state_ref["concat_json"].read_text(encoding="utf-8"))
            if tool == "project_open":
                return {"ok": True}
            if tool == "export_start":
                raise RuntimeError("boom")
            if tool == "project_close":
                return {"ok": True}
            raise AssertionError(tool)

    monkeypatch.setattr(concat_adapter, "ConcatMCP", _ExplodingMCP)
    s_err, b_err = env.call_op("edit.export", {"projectId": env.project_id})
    assert s_err == 202, b_err
    err_id = b_err["data"]["exportId"]
    assert _wait_until(
        lambda: next((t["state"] for t in tickets_for(env.app, env.project_id) if t["exportId"] == err_id), None) == "failed",
        timeout=10.0,
    )
    _, show_err = env.call_op("edit.show", {"projectId": env.project_id})
    assert show_err["data"]["exporting"] is None
    assert show_err["data"]["exportError"]["exportId"] == err_id
    assert "没导出来" in show_err["data"]["exportError"]["message"]

    # 3. Timeout -> exportError populated with timeout message, exporting empty.
    class _TimeoutMCP(_ExplodingMCP):
        def call(self, tool, args, **kwargs):
            if tool == "export_start":
                raise BackendError("concat_timeout:export_wait")
            return super().call(tool, args, **kwargs)

    monkeypatch.setattr(concat_adapter, "ConcatMCP", _TimeoutMCP)
    s_to, b_to = env.call_op("edit.export", {"projectId": env.project_id})
    assert s_to == 202, b_to
    to_id = b_to["data"]["exportId"]
    assert _wait_until(
        lambda: next((t["state"] for t in tickets_for(env.app, env.project_id) if t["exportId"] == to_id), None) == "failed",
        timeout=10.0,
    )
    _, show_to = env.call_op("edit.show", {"projectId": env.project_id})
    assert show_to["data"]["exporting"] is None
    assert show_to["data"]["exportError"]["exportId"] == to_id
    assert "超过 5 分钟没导完" in show_to["data"]["exportError"]["message"]

    # 4. Retry succeeds -> exportError clears back to null and film.list adds exactly 1 version.
    _install_fake_concat_mcp(monkeypatch, lambda: env.state_ref["concat_json"], width=320, height=180, fps=30)
    before = list_films(env.store.state_dir, project_id=env.project_id)["versions"]
    s_ok, b_ok = env.call_op("edit.export", {"projectId": env.project_id})
    assert s_ok == 202, b_ok
    assert _wait_until(
        lambda: len(list_films(env.store.state_dir, project_id=env.project_id)["versions"]) == len(before) + 1,
        timeout=20.0,
    )
    _, show_ok = env.call_op("edit.show", {"projectId": env.project_id})
    assert show_ok["data"]["exporting"] is None
    assert show_ok["data"]["exportError"] is None
    assert len(list_films(env.store.state_dir, project_id=env.project_id)["versions"]) == len(before) + 1


def test_killed_headless_export_recovery_interrupted_vs_complete(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, width=320, height=180, fps=30)
    proj_dir = env.state_ref["proj_dir"]

    # 1. Incomplete (truncated/corrupt) file left by dead process -> marked failed ("被打断").
    t_inc = issue_export(
        env.app, project_dir=proj_dir, project_id=env.project_id,
        revision=env.project["revision"], origin="cut", headless=True, write_manifest=True,
    )
    atomic_write_bytes(Path(t_inc["outputPath"]), b"not-a-valid-mp4")
    t_inc_file = env.store.state_dir / "export-tickets" / f"{t_inc['exportId']}.json"
    rec_inc = json.loads(t_inc_file.read_text(encoding="utf-8"))
    rec_inc["pid"] = 999999
    rec_inc["processStartedAt"] = "Thu Jan  1 00:00:00 1970"
    write_json_atomic(t_inc_file, rec_inc, cleanup="error")

    # 2. Complete playable file left by dead process -> received and registered exactly once.
    t_done = issue_export(
        env.app, project_dir=proj_dir, project_id=env.project_id,
        revision=env.project["revision"], origin="cut", headless=True, write_manifest=True,
    )
    _make_video(Path(t_done["outputPath"]), width=320, height=180, fps=30, duration=1.0, color="cyan")
    t_done_file = env.store.state_dir / "export-tickets" / f"{t_done['exportId']}.json"
    rec_done = json.loads(t_done_file.read_text(encoding="utf-8"))
    rec_done["pid"] = 999998
    rec_done["processStartedAt"] = "Thu Jan  1 00:00:00 1970"
    write_json_atomic(t_done_file, rec_done, cleanup="error")

    resume_exports(env.app, project_id=env.project_id, probe_wait_seconds=0.0, synchronous=True, probe_offline=False)
    resume_exports(env.app, project_id=env.project_id, probe_wait_seconds=0.0, synchronous=True, probe_offline=False)

    tickets_by_id = {t["exportId"]: t for t in tickets_for(env.app, env.project_id)}
    assert tickets_by_id[t_inc["exportId"]]["state"] == "failed"
    assert tickets_by_id[t_inc["exportId"]]["errorCode"] == "export_interrupted"
    assert "导出被打断了，再点一次" in tickets_by_id[t_inc["exportId"]]["errorMessage"]
    assert tickets_by_id[t_done["exportId"]]["state"] == "registered"

    versions = list_films(env.store.state_dir, project_id=env.project_id)["versions"]
    assert len([v for v in versions if v.get("exportId") == t_done["exportId"]]) == 1
    assert len([v for v in versions if v.get("exportId") == t_inc["exportId"]]) == 0


def test_cut_open_blocked_during_active_headless_export(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch)
    launches, _, _ = _install_fake_open_script(monkeypatch, tmp_path)

    started = threading.Event()
    release = threading.Event()

    class _SlowExportMCP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def call(self, tool, args, **kwargs):
            if tool == "timeline_read":
                return json.loads(env.state_ref["concat_json"].read_text(encoding="utf-8"))
            if tool in {"project_open", "project_close"}:
                return {"ok": True}
            if tool == "export_start":
                started.set()
                release.wait(timeout=10.0)
                _make_video(Path(args["output"]), width=320, height=180, fps=30, duration=1.0, color="red")
                return {"job": "slow-1", "state": "queued"}
            if tool == "export_wait":
                return {"job": args["job"], "state": "done"}
            raise AssertionError(tool)

    monkeypatch.setattr(concat_adapter, "ConcatMCP", _SlowExportMCP)
    try:
        s_exp, b_exp = env.call_op("edit.export", {"projectId": env.project_id})
        assert s_exp == 202, b_exp
        assert started.wait(timeout=5.0)

        _, show_busy = env.call_op("edit.show", {"projectId": env.project_id})
        assert show_busy["data"]["exporting"] is not None
        assert show_busy["data"]["exporting"]["exportId"] == b_exp["data"]["exportId"]

        s_open, b_open = env.call_op("cut.open", {"projectId": env.project_id})
        assert s_open == 409, b_open
        assert b_open["error"]["code"] == "export_in_progress"
        assert "正在导出，等它完成再打开" in b_open["error"]["message"]
        assert launches == []
    finally:
        release.set()
        _wait_until(
            lambda: next((t["state"] for t in tickets_for(env.app, env.project_id) if t["exportId"] == b_exp["data"]["exportId"]), None) in {"received", "registered", "failed"},
            timeout=15.0,
        )


def test_studio_screen_url_opens_correct_project_in_browser(tmp_path, monkeypatch):
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
    from studio import server as studio_server

    node, module = _resolve_node_and_playwright()
    exe = _resolve_browser_executable()
    if not module or not exe:
        pytest.skip("需要开发机浏览器")

    captured: list = []
    orig_cls = studio_server.StudioApplication

    class _CapturingApp(orig_cls):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            captured.append(self)

    monkeypatch.setattr(studio_server, "StudioApplication", _CapturingApp)
    server = studio_server.serve(state_dir=tmp_path / "browser-state", host="127.0.0.1", port=0)
    monkeypatch.setattr(studio_server, "StudioApplication", orig_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        app = captured[-1]
        proj = app.store.create_project(title="浏览器精修跳转测试")
        pid = proj["id"]
        port = server.server_address[1]
        screen_url = refine_session._studio_screen_url(app, pid)
        assert screen_url == f"http://127.0.0.1:{port}/#view=edit&projectId={pid}"

        # Authenticate through Studio's real one-time browser session cookie before navigating to screen_url.
        raw_cookie = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
        cookie_name, cookie_value = raw_cookie.split("=", 1)
        origin = f"http://127.0.0.1:{port}"
        script = f"""
import {{pathToFileURL}} from 'node:url';
const modUrl = pathToFileURL({json.dumps(module)}).href;
const {{chromium}} = await import(modUrl);
const browser = await chromium.launch({{executablePath: {json.dumps(exe)}, headless: true}});
try {{
  const ctx = await browser.newContext();
  await ctx.addCookies([{{name: {json.dumps(cookie_name)}, value: {json.dumps(cookie_value)}, url: {json.dumps(origin)}}}]);
  const page = await ctx.newPage();
  const seen = {{initialHash: null, finalHash: null, text: ''}};
  await page.goto({json.dumps(screen_url)}, {{waitUntil: 'domcontentloaded', timeout: 20000}});
  seen.initialHash = await page.evaluate(() => location.hash);
  await page.waitForFunction((pid) => location.hash.includes(pid) && document.body.innerText.includes('浏览器精修跳转测试'), {json.dumps(pid)}, {{timeout: 15000}}).catch(() => null);
  seen.finalHash = await page.evaluate(() => location.hash);
  seen.text = await page.evaluate(() => document.body.innerText);
  console.log(JSON.stringify(seen));
}} finally {{
  await browser.close();
}}
"""
        proc = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60, check=False)
        assert proc.returncode == 0, f"node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        result = json.loads([ln for ln in proc.stdout.splitlines() if ln.strip()][-1])
        assert result["initialHash"] == f"#view=edit&projectId={pid}"
        assert pid in result["finalHash"]
        assert "浏览器精修跳转测试" in result["text"], result
    finally:
        server.shutdown()
        server.server_close()


def test_cut_open_auto_drafts_then_opens_exact_project(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, include_draft=False)
    _install_fake_concat_mcp(monkeypatch, lambda: env.state_ref["concat_json"])
    launches, _, _ = _install_fake_open_script(monkeypatch, tmp_path)

    # Align _run_draft's internal compile digest check so the real draft job completes.
    orig_draft = env.service.draft
    def _direct_draft(pid, req):
        # Generate draft synchronously into store so auto-open watcher runs cleanly.
        record = env.service.store.read_state(pid)
        proj = env.app.store.get_project(pid)
        choice = env.app._video_editor_choice(pid)
        _, new_proj_dir, new_concat_json, new_info = _seed_concat_attempt(
            env.workspace,
            project_id=pid,
            project_revision=proj["revision"],
            plan_revision=1,
            source_video=env.source_video,
            include_sources=True,
        )
        env.state_ref["proj_dir"] = new_proj_dir
        env.state_ref["concat_json"] = new_concat_json
        job_id = "cut-auto-" + secrets.token_hex(6)
        draft_result = {
            "editor": choice["editor"],
            "method": choice["method"],
            "project_revision": proj["revision"],
            "edl_digest": new_info["edl_digest"],
            "checks": [{"id": k, "status": "passed"} for k in ("source_ranges", "shot_identity", "duration", "photos", "audio", "music", "readback")],
            "artifact_ids": [a["id"] for a in new_info["artifacts"]],
        }
        job_binding = {**record["published"]["binding"], "editor_choice_revision": choice["revision"]}
        env.service.store.write_job({
            "public": {
                "ok": True, "job_id": job_id, "piece_id": pid,
                "revision": record["revision"] + 1, "kind": "draft", "status": "done",
                "progress": {"phase": "draft", "completed": 4, "total": 4, "unit": "artifacts", "determinate": True},
                "analysis": [], "failure": None, "result_revision": None,
                "result": {"kind": "draft", "draft": draft_result},
            },
            "binding": job_binding,
            "selection": record["selection"],
            "choice": choice,
            "plan_revision": 1,
            "confirmation_digest": "x",
            "media_ids": [],
            "shot_ids": [],
        })
        assert env.service.store.read_job(job_id) is not None
        record["revision"] += 1
        record["job_id"] = job_id
        record["draft_published"] = {
            "job_id": job_id,
            "plan_revision": 1,
            "choice": choice,
            "binding": job_binding,
            "result": draft_result,
            "artifacts": new_info["artifacts"],
            "artifact_index": new_info["artifact_index"],
            "guide_artifact_id": new_info["guide_artifact_id"],
            "project_artifact_id": new_info["project_artifact_id"],
        }
        env.service.store.write_state(pid, record)
        assert env.service.store.read_state(pid) is not None
        return {"ok": True, "job_id": job_id, "revision": record["revision"]}

    env.service.draft = _direct_draft

    status, body = env.call_op("cut.open", {"projectId": env.project_id})
    assert status == 202, body
    assert body["data"]["jobId"].startswith("cut-auto-")

    assert _wait_until(lambda: len(launches) == 1, timeout=10.0)
    cmd = launches[0]
    proj_idx = cmd.index("--project") + 1
    assert Path(cmd[proj_idx]).resolve() == env.state_ref["proj_dir"].resolve()


def test_double_click_open_launches_only_once(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch)
    _install_fake_concat_mcp(monkeypatch, lambda: env.state_ref["concat_json"])
    launches, focuses, _ = _install_fake_open_script(monkeypatch, tmp_path, write_lock=True)

    s1, b1 = env.call_op("cut.open", {"projectId": env.project_id})
    s2, b2 = env.call_op("cut.open", {"projectId": env.project_id})

    assert s1 == 200 and b1["data"]["opened"] is True and b1["data"]["alreadyOpen"] is False
    assert s2 == 200 and b2["data"]["opened"] is True and b2["data"]["alreadyOpen"] is True
    assert len(launches) == 1
    assert len(focuses) == 1


def test_headless_export_registers_film_matching_size_and_fps(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, width=320, height=180, fps=24)
    _install_fake_concat_mcp(monkeypatch, lambda: env.state_ref["concat_json"], width=320, height=180, fps=24)

    before = list_films(env.store.state_dir, project_id=env.project_id)["versions"]
    status, body = env.call_op("edit.export", {"projectId": env.project_id})
    assert status == 202, body
    export_id = body["data"]["exportId"]

    assert _wait_until(
        lambda: len(list_films(env.store.state_dir, project_id=env.project_id)["versions"]) == len(before) + 1,
        timeout=20.0,
    )
    after = list_films(env.store.state_dir, project_id=env.project_id)
    assert len(after["versions"]) == len(before) + 1
    latest = after["versions"][0]
    assert latest["exportId"] == export_id
    stored_film = Path(
        show_film(env.store.state_dir, project_id=env.project_id, version_id=latest["versionId"], include_stored_path=True)["storedPath"]
    )
    info = _probe_video_info(stored_film)
    assert info["width"] == 320
    assert info["height"] == 180
    assert abs(info["fps"] - 24.0) < 0.01


def test_export_crash_recovery_registers_exactly_once(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, width=320, height=180, fps=30)
    proj_dir = env.state_ref["proj_dir"]
    ticket = issue_export(env.app, project_dir=proj_dir, project_id=env.project_id, revision=env.project["revision"], origin="cut")
    out_path = Path(ticket["outputPath"])
    _make_video(out_path, width=320, height=180, fps=30, duration=1.0, color="yellow")

    # Simulate service killed right after receiving callback before registration finished.
    ticket_file = env.store.state_dir / "export-tickets" / f"{ticket['exportId']}.json"
    rec = json.loads(ticket_file.read_text(encoding="utf-8"))
    st = out_path.stat()
    rec.update(state="received", receivedAt="2026-12-25T00:00:00Z", byteSize=st.st_size, mtimeNs=st.st_mtime_ns, inode=st.st_ino)
    write_json_atomic(ticket_file, rec, cleanup="error")

    # Resume twice (simulating restart + film.list poll).
    resume_exports(env.app, project_id=env.project_id, synchronous=True, probe_offline=False)
    resume_exports(env.app, project_id=env.project_id, synchronous=True, probe_offline=False)

    versions = list_films(env.store.state_dir, project_id=env.project_id)["versions"]
    matching = [v for v in versions if v.get("exportId") == ticket["exportId"]]
    assert len(matching) == 1


def test_export_while_editor_open_returns_409_no_new_file(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch)
    _, focuses, _ = _install_fake_open_script(monkeypatch, tmp_path)
    proj_dir = env.state_ref["proj_dir"]
    atomic_write_text(proj_dir / "concat.lock", f"{os.getpid()}\n", encoding="utf-8")

    before_mp4s = set(proj_dir.parent.glob("export-*.mp4"))
    status, body = env.call_op("edit.export", {"projectId": env.project_id})
    after_mp4s = set(proj_dir.parent.glob("export-*.mp4"))

    assert status == 409, body
    assert body["error"]["code"] == "editor_open"
    assert "在 Concat 里点导出并回到制作台" in body["error"]["message"]
    assert after_mp4s == before_mp4s
    assert focuses  # Attempted to bring editor window to front


def test_music_rearrange_stale_draft_export_and_open_ignore_board_gate(tmp_path, monkeypatch):
    """After a music-only rearrange, stale draft export/open keep pre-board behavior and never mention 分镜."""
    env = _build_env(tmp_path, monkeypatch, width=320, height=180, fps=30)
    _install_fake_concat_mcp(monkeypatch, lambda: env.state_ref["concat_json"], width=320, height=180, fps=30)
    launches, _, _ = _install_fake_open_script(monkeypatch, tmp_path)

    # Simulate a pure-music rearrange: published advances to rev 2 while draft_published remains rev 1.
    record = env.service.store.read_state(env.project_id)
    assert record is not None
    music_job_id = "cut-music-" + secrets.token_hex(6)
    new_binding = {**record["published"]["binding"], "edl_digest": "b" * 64}
    env.service.store.write_job({
        "public": {
            "ok": True, "job_id": music_job_id, "piece_id": env.project_id,
            "revision": record["revision"] + 1, "kind": "arrange", "status": "done",
            "progress": {"phase": "preview", "completed": 1, "total": 1, "unit": "artifacts", "determinate": True},
            "analysis": [], "failure": None, "result_revision": 2,
            "result": {"kind": "arrange", "result_revision": 2},
        },
        "binding": new_binding,
        "selection": record["selection"],
        "confirmation_digest": "x",
        "media_ids": [],
        "shot_ids": [],
    })
    record["revision"] += 1
    record["job_id"] = music_job_id
    record["input_binding"] = new_binding
    record["published"]["revision"] = 2
    record["published"]["binding"] = new_binding
    record["retired_artifact_ids"] = ["old-music-preview-1"]
    env.service.store.write_state(env.project_id, record)

    # 1. edit.export on a stale music draft proceeds (202) and registers film, never mentioning 分镜.
    before_films = list_films(env.store.state_dir, project_id=env.project_id)["versions"]
    s_exp, b_exp = env.call_op("edit.export", {"projectId": env.project_id})
    assert s_exp == 202, b_exp
    assert "分镜" not in json.dumps(b_exp, ensure_ascii=False)
    assert _wait_until(
        lambda: len(list_films(env.store.state_dir, project_id=env.project_id)["versions"]) == len(before_films) + 1,
        timeout=20.0,
    )

    # 2. _open_editor_project on a stale music draft keeps 383eaeef behavior (opens owned draft, no 分镜 block).
    stale_record = env.service.store.read_state(env.project_id)
    assert stale_record is not None
    choice = env.app._video_editor_choice(env.project_id)
    s_direct, b_direct = refine_session._open_editor_project(
        env.app, env.service, env.project_id, env.project, env.workspace, stale_record,
        stale_record["draft_published"], env.state_ref["proj_dir"], "concat", choice,
    )
    assert s_direct == 200 and b_direct["data"]["opened"] is True, b_direct
    assert "分镜" not in json.dumps(b_direct, ensure_ascii=False)

    # 3. cut.open on a stale music draft auto-drafts the new music revision (202) and opens it, never mentioning 分镜.
    def _direct_music_draft(pid, req):
        rec = env.service.store.read_state(pid)
        proj = env.app.store.get_project(pid)
        ch = env.app._video_editor_choice(pid)
        _, new_proj_dir, new_concat_json, new_info = _seed_concat_attempt(
            env.workspace, project_id=pid, project_revision=proj["revision"], plan_revision=2,
            source_video=env.source_video, include_sources=True, width=320, height=180, fps=30,
        )
        env.state_ref["proj_dir"] = new_proj_dir
        env.state_ref["concat_json"] = new_concat_json
        jid = "cut-redraft-" + secrets.token_hex(6)
        draft_result = {
            "editor": ch["editor"], "method": ch["method"], "project_revision": proj["revision"],
            "edl_digest": new_info["edl_digest"],
            "checks": [{"id": k, "status": "passed"} for k in ("source_ranges", "shot_identity", "duration", "photos", "audio", "music", "readback")],
            "artifact_ids": [a["id"] for a in new_info["artifacts"]],
        }
        job_binding = {**rec["published"]["binding"], "editor_choice_revision": ch["revision"]}
        env.service.store.write_job({
            "public": {
                "ok": True, "job_id": jid, "piece_id": pid,
                "revision": rec["revision"] + 1, "kind": "draft", "status": "done",
                "progress": {"phase": "draft", "completed": 4, "total": 4, "unit": "artifacts", "determinate": True},
                "analysis": [], "failure": None, "result_revision": None,
                "result": {"kind": "draft", "draft": draft_result},
            },
            "binding": job_binding, "selection": rec["selection"], "choice": ch,
            "plan_revision": 2, "confirmation_digest": "x", "media_ids": [], "shot_ids": [],
        })
        rec["revision"] += 1
        rec["job_id"] = jid
        rec["draft_published"] = {
            "job_id": jid, "plan_revision": 2, "choice": ch, "binding": job_binding,
            "result": draft_result, "artifacts": new_info["artifacts"], "artifact_index": new_info["artifact_index"],
            "guide_artifact_id": new_info["guide_artifact_id"], "project_artifact_id": new_info["project_artifact_id"],
        }
        env.service.store.write_state(pid, rec)
        return {"ok": True, "job_id": jid, "revision": rec["revision"]}

    env.service.draft = _direct_music_draft
    launches_before = len(launches)
    s_open, b_open = env.call_op("cut.open", {"projectId": env.project_id})
    assert s_open == 202 and b_open["data"]["jobId"].startswith("cut-redraft-"), b_open
    assert "分镜" not in json.dumps(b_open, ensure_ascii=False)
    assert _wait_until(lambda: len(launches) == launches_before + 1, timeout=10.0)

    # 4. Music project without draft (or without published) + retired music artifacts never mentions 分镜;
    #    corrupt job record reports 503 job_unreadable instead of treating unreadable as absent (BE-11).
    rec_nodraft = env.service.store.read_state(env.project_id)
    assert rec_nodraft is not None
    rec_nodraft["job_id"] = music_job_id
    rec_nodraft["draft_published"] = None
    rec_nodraft["retired_artifact_ids"] = ["old-music-preview-1"]
    env.service.store.write_state(env.project_id, rec_nodraft)

    s_nd, b_nd = env.call_op("edit.export", {"projectId": env.project_id})
    assert s_nd == 409 and b_nd["error"]["message"] == "还没有粗剪草稿，先生成草稿再导出", b_nd
    assert "分镜" not in b_nd["error"]["message"]

    rec_nopub = env.service.store.read_state(env.project_id)
    assert rec_nopub is not None
    rec_nopub["published"] = None
    env.service.store.write_state(env.project_id, rec_nopub)

    s_np, b_np = env.call_op("cut.open", {"projectId": env.project_id})
    assert s_np == 409 and b_np["error"]["message"] == "还没排好粗剪，先选歌排一版再打开", b_np
    assert "分镜" not in b_np["error"]["message"]

    env.service.store.job_path(music_job_id).write_text("{corrupt", encoding="utf-8")
    s_bad_exp, b_bad_exp = env.call_op("edit.export", {"projectId": env.project_id})
    assert s_bad_exp == 503 and b_bad_exp["error"]["code"] == "job_unreadable", b_bad_exp
    s_bad_open, b_bad_open = env.call_op("cut.open", {"projectId": env.project_id})
    assert s_bad_open == 503 and b_bad_open["error"]["code"] == "job_unreadable", b_bad_open


def test_edit_show_while_open_does_not_call_mcp_and_reports_user_change(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch)
    _install_fake_concat_mcp(monkeypatch, lambda: env.state_ref["concat_json"], fail_on_call=True)
    proj_dir = env.state_ref["proj_dir"]
    concat_json = env.state_ref["concat_json"]

    # Modify concat.json as if the user edited it inside Concat and keep lock alive.
    data = json.loads(concat_json.read_text(encoding="utf-8"))
    data["timeline"]["duration"] = 1.5
    write_json_atomic(concat_json, data, ensure_ascii=False, indent=2, cleanup="error")
    atomic_write_text(proj_dir / "concat.lock", f"{os.getpid()}\n", encoding="utf-8")

    status, body = env.call_op("edit.show", {"projectId": env.project_id})
    assert status == 200, body
    d = body["data"]
    assert d["open"] is True
    assert d["draft"]["changedByUser"] is True
    assert d["draft"]["savedAt"] is not None
    assert d["stage"] == "ready"
    assert len(d["clips"]) == 1
    assert len(d["subtitles"]) == 1
    assert d["music"] == {"title": "测试歌曲"}
    assert d["duration"] == pytest.approx(3.6)


def test_rename_source_auto_relinks_and_delete_returns_409_with_filename(tmp_path, monkeypatch):
    # Start with a legacy receipt lacking `sources` so remember_sources backfills before rename.
    env = _build_env(tmp_path, monkeypatch, include_sources=False)
    _install_fake_concat_mcp(monkeypatch, lambda: env.state_ref["concat_json"])
    launches, _, _ = _install_fake_open_script(monkeypatch, tmp_path)

    # First open backfills receipt `sources` while file is still at original path.
    s0, b0 = env.call_op("cut.open", {"projectId": env.project_id})
    assert s0 == 200 and b0["data"]["opened"] is True
    (env.state_ref["proj_dir"] / "concat.lock").unlink(missing_ok=True)
    receipt = json.loads((env.state_ref["proj_dir"].parent / "render-result.json").read_text(encoding="utf-8"))
    assert receipt.get("sources"), "remember_sources should have backfilled fingerprints"

    # Rename file inside workspace -> cut.open auto-relinks and opens.
    renamed = env.workspace / "clip_renamed.mp4"
    env.source_video.rename(renamed)
    launches.clear()
    s1, b1 = env.call_op("cut.open", {"projectId": env.project_id})
    assert s1 == 200 and b1["data"]["opened"] is True, b1
    assert len(launches) == 1
    relinked_state = json.loads(env.state_ref["concat_json"].read_text(encoding="utf-8"))
    assert relinked_state["media"][0]["path"] == str(renamed.resolve())

    # Delete the file -> cut.open returns 409 missing_media containing filename and does NOT launch.
    (env.state_ref["proj_dir"] / "concat.lock").unlink(missing_ok=True)
    renamed.unlink()
    launches.clear()
    s2, b2 = env.call_op("cut.open", {"projectId": env.project_id})
    assert s2 == 409, b2
    assert b2["error"]["code"] == "missing_media"
    assert "clip_renamed.mp4" in b2["error"]["message"]
    assert launches == []


def test_old_project_uses_kdenlive_and_reports_missing_without_fallback(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, created_choice=False, concat_ready=True, kdenlive_ready=False, include_draft=False)

    s_show, b_show = env.call_op("edit.show", {"projectId": env.project_id})
    assert s_show == 200, b_show
    assert b_show["data"]["editor"]["id"] == "otio_kdenlive"
    assert b_show["data"]["editor"]["available"] is False
    assert "没装 Kdenlive" in (b_show["data"]["editor"]["reason"] or "")

    s_open, b_open = env.call_op("cut.open", {"projectId": env.project_id})
    assert s_open == 503, b_open
    assert b_open["error"]["code"] == "editor_unavailable"
    assert "没装 Kdenlive" in b_open["error"]["message"]

    # Handoff to missing kdenlive must NOT switch choice to concat.
    s_ho, b_ho = env.call_op("edit.handoff", {"projectId": env.project_id, "target": "otio_kdenlive"})
    assert s_ho == 503, b_ho
    assert b_ho["error"]["code"] == "editor_unavailable"
    assert "没换成别的软件" in b_ho["error"]["message"]

    # Handoff to disconnected chatcut must NOT switch choice.
    s_cc, b_cc = env.call_op("edit.handoff", {"projectId": env.project_id, "target": "chatcut"})
    assert s_cc == 503, b_cc
    assert b_cc["error"]["code"] == "editor_unavailable"
    assert "没连上" in b_cc["error"]["message"]


def test_handoff_note_list_and_available_editor_choice(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, created_choice=True, concat_ready=True, kdenlive_ready=True)

    s_note, b_note = env.call_op("edit.handoff", {"projectId": env.project_id, "target": "note"})
    assert s_note == 200 and "剪辑交接说明" in b_note["data"]["text"]

    s_list, b_list = env.call_op("edit.handoff", {"projectId": env.project_id, "target": "list"})
    assert s_list == 200, b_list
    assert b_list["data"]["target"] == "list"

    # Available Kdenlive handoff persists choice into studio/desk/editor_choice.py.
    saved_jobs = []
    orig_draft = env.service.draft
    env.service.draft = lambda pid, req: (saved_jobs.append(req), {"ok": True, "job_id": "cut-ho-1", "revision": 3})[1]
    s_kd, b_kd = env.call_op("edit.handoff", {"projectId": env.project_id, "target": "otio_kdenlive"})
    assert s_kd == 202, b_kd
    assert env.app._video_editor_choice(env.project_id)["editor"] == "otio_kdenlive"
    assert len(saved_jobs) == 1


def test_reset_preserves_user_modified_project_byte_for_byte(tmp_path, monkeypatch):
    # No draft -> nothing_to_reset
    empty_env = _build_env(tmp_path / "empty", monkeypatch, include_draft=False)
    s0, b0 = empty_env.call_op("edit.reset", {"projectId": empty_env.project_id})
    assert s0 == 409 and b0["error"]["code"] == "nothing_to_reset"

    env = _build_env(tmp_path / "with-draft", monkeypatch, include_draft=True)
    orig_concat_json = env.state_ref["concat_json"]
    # Simulate user edit
    modified = json.loads(orig_concat_json.read_text(encoding="utf-8"))
    modified["user_marker"] = "keep-every-single-byte"
    write_json_atomic(orig_concat_json, modified, ensure_ascii=False, indent=2, cleanup="error")
    original_bytes = orig_concat_json.read_bytes()

    # Editor open -> 409 editor_open
    lock_path = orig_concat_json.parent / "concat.lock"
    atomic_write_text(lock_path, f"{os.getpid()}\n", encoding="utf-8")
    s_open, b_open = env.call_op("edit.reset", {"projectId": env.project_id})
    assert s_open == 409 and b_open["error"]["code"] == "editor_open"

    # Closed -> reset creates a new draft attempt without modifying user's file
    lock_path.unlink()
    created_attempts: list[Path] = []

    def _reset_draft(pid, req):
        _, new_proj_dir, new_concat_json, _ = _seed_concat_attempt(
            env.workspace, project_id=pid, project_revision=env.project["revision"],
            plan_revision=1, source_video=env.source_video, include_sources=True,
            attempt_name=secrets.token_hex(16),
        )
        created_attempts.append(new_concat_json)
        return {"ok": True, "job_id": "cut-reset-1", "revision": 3}

    env.service.draft = _reset_draft
    s_reset, b_reset = env.call_op("edit.reset", {"projectId": env.project_id})
    assert s_reset == 202 and b_reset["data"]["jobId"] == "cut-reset-1"
    assert len(created_attempts) == 1
    assert created_attempts[0].resolve() != orig_concat_json.resolve()
    assert orig_concat_json.read_bytes() == original_bytes


def test_unreadable_lock_never_treated_as_closed(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch)
    lock_path = env.state_ref["proj_dir"] / "concat.lock"
    atomic_write_bytes(lock_path, b"\x00\xff{not-a-valid-lock")

    s_show, b_show = env.call_op("edit.show", {"projectId": env.project_id})
    assert s_show == 200, b_show
    assert b_show["data"]["stage"] == "unreadable"
    assert b_show["data"]["open"] is None

    s_open, b_open = env.call_op("cut.open", {"projectId": env.project_id})
    assert s_open == 503 and b_open["error"]["code"] == "editor_unavailable"

    s_exp, b_exp = env.call_op("edit.export", {"projectId": env.project_id})
    assert s_exp == 503 and b_exp["error"]["code"] == "editor_unavailable"

    s_rst, b_rst = env.call_op("edit.reset", {"projectId": env.project_id})
    assert s_rst == 503 and b_rst["error"]["code"] == "editor_unavailable"


def test_edit_show_never_spawns_concat_or_hashes_media(tmp_path, monkeypatch):
    import media as media_mod
    from pipeline import shot_segments

    env = _build_env(tmp_path, monkeypatch)
    counts = {"concat_mcp": 0, "file_sha256": 0, "cached_sha256": 0}

    class _CountingMCP:
        def __init__(self, *args, **kwargs):
            counts["concat_mcp"] += 1

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def call(self, tool, args, **kwargs):
            raise AssertionError(f"edit.show must not call ConcatMCP: {tool}")

    orig_file_sha = media_mod.file_sha256
    orig_cached_sha = shot_segments.cached_sha256

    def _counting_file_sha(path, *args, **kwargs):
        counts["file_sha256"] += 1
        return orig_file_sha(path, *args, **kwargs)

    def _counting_cached_sha(path, *args, **kwargs):
        counts["cached_sha256"] += 1
        return orig_cached_sha(path, *args, **kwargs)

    monkeypatch.setattr(concat_adapter, "ConcatMCP", _CountingMCP)
    monkeypatch.setattr(media_mod, "file_sha256", _counting_file_sha)
    monkeypatch.setattr(refine_session, "file_sha256", _counting_file_sha)
    monkeypatch.setattr(relink_sources, "file_sha256", _counting_file_sha)
    monkeypatch.setattr(shot_segments, "cached_sha256", _counting_cached_sha)
    monkeypatch.setattr(relink_sources, "cached_sha256", _counting_cached_sha)

    # Case 1: project closed (receipt has sources) -> 10 reads, all 0.
    for _ in range(10):
        status, body = env.call_op("edit.show", {"projectId": env.project_id})
        assert status == 200, body
        assert body["data"]["mediaChecked"] is True
        assert body["data"]["missing"] == []
    assert counts == {"concat_mcp": 0, "file_sha256": 0, "cached_sha256": 0}

    # Case 2: freshly generated draft attempt via real service.draft(...) -> 10 reads, all 0.
    record = env.service.store.read_state(env.project_id)
    choice = env.app._video_editor_choice(env.project_id)
    target_duration = float(record["published"]["plan"]["metrics"]["duration_sec"])
    orig_gen = env.service.draft_generator

    def _matched_duration_gen(**kw):
        res = orig_gen(**kw)
        res["duration_sec"] = target_duration
        guide_id = next((a["id"] for a in res["artifacts"] if a["kind"] == "guide"), None)
        if guide_id is not None:
            guide_meta = res["artifact_index"].pop(guide_id, None)
            res["artifacts"] = [a for a in res["artifacts"] if a["id"] != guide_id]
            res["result"]["artifact_ids"] = [a["id"] for a in res["artifacts"]]
            if isinstance(guide_meta, dict):
                (env.workspace / guide_meta["relative_path"]).unlink(missing_ok=True)
        return res

    monkeypatch.setattr(env.service, "draft_generator", _matched_duration_gen)
    draft_resp = env.service.draft(env.project_id, refine_session._draft_request_payload(record, env.project, choice))
    draft_job_id = draft_resp["job_id"]
    assert _wait_until(
        lambda: env.service.store.read_job(draft_job_id)["public"]["status"] == "done",
        timeout=15.0,
    ), env.service.store.read_job(draft_job_id)["public"]
    counts["concat_mcp"] = 0
    counts["file_sha256"] = 0
    counts["cached_sha256"] = 0
    for _ in range(10):
        status, body = env.call_op("edit.show", {"projectId": env.project_id})
        assert status == 200, body
        assert body["data"]["mediaChecked"] is True
        assert body["data"]["missing"] == []
    assert counts == {"concat_mcp": 0, "file_sha256": 0, "cached_sha256": 0}

    # Case 3: source moved + material-usage.json updated -> 10 reads, all 0, not missing.
    moved = env.workspace / "moved" / "clip_a_moved.mp4"
    moved.parent.mkdir(parents=True, exist_ok=True)
    env.source_video.rename(moved)
    usage_path = env.workspace / "ai-analysis" / "material-usage.json"
    usage_doc = json.loads(usage_path.read_text(encoding="utf-8"))
    usage_doc["items"][0]["relPath"] = moved.relative_to(env.workspace).as_posix()
    write_json_atomic(usage_path, usage_doc, ensure_ascii=False, indent=2, cleanup="error")
    for _ in range(10):
        status, body = env.call_op("edit.show", {"projectId": env.project_id})
        assert status == 200, body
        assert body["data"]["mediaChecked"] is True
        assert body["data"]["missing"] == []
    assert counts == {"concat_mcp": 0, "file_sha256": 0, "cached_sha256": 0}


def test_edit_show_tracks_delete_restore_rename_and_legacy_media_checked(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, include_sources=True)
    _install_fake_concat_mcp(monkeypatch, lambda: env.state_ref["concat_json"])
    launches, _, _ = _install_fake_open_script(monkeypatch, tmp_path)

    backup_bytes = env.source_video.read_bytes()
    usage_path = env.workspace / "ai-analysis" / "material-usage.json"
    orig_usage = json.loads(usage_path.read_text(encoding="utf-8"))

    # Delete source -> missing immediately contains filename.
    env.source_video.unlink()
    s_del, b_del = env.call_op("edit.show", {"projectId": env.project_id})
    assert s_del == 200, b_del
    assert b_del["data"]["mediaChecked"] is True
    assert b_del["data"]["missing"] == ["clip_a.mp4"]
    assert b_del["data"]["stage"] == "missing_media"

    # Restore source -> missing becomes empty.
    atomic_write_bytes(env.source_video, backup_bytes)
    s_res, b_res = env.call_op("edit.show", {"projectId": env.project_id})
    assert s_res == 200, b_res
    assert b_res["data"]["mediaChecked"] is True
    assert b_res["data"]["missing"] == []
    assert b_res["data"]["stage"] == "ready"

    # Rename source + update material-usage.json -> not missing; cut.open relinks automatically.
    renamed = env.workspace / "clip_renamed_ok.mp4"
    env.source_video.rename(renamed)
    updated_usage = json.loads(json.dumps(orig_usage))
    updated_usage["items"][0]["relPath"] = renamed.relative_to(env.workspace).as_posix()
    write_json_atomic(usage_path, updated_usage, ensure_ascii=False, indent=2, cleanup="error")
    s_mv, b_mv = env.call_op("edit.show", {"projectId": env.project_id})
    assert s_mv == 200, b_mv
    assert b_mv["data"]["mediaChecked"] is True
    assert b_mv["data"]["missing"] == []

    s_open, b_open = env.call_op("cut.open", {"projectId": env.project_id})
    assert s_open == 200 and b_open["data"]["opened"] is True, b_open
    assert len(launches) == 1
    relinked = json.loads(env.state_ref["concat_json"].read_text(encoding="utf-8"))
    assert relinked["media"][0]["path"] == str(renamed.resolve())

    # Legacy project without receipt sources -> mediaChecked is False until cut.open runs once.
    env_legacy = _build_env(tmp_path / "legacy", monkeypatch, include_sources=False)
    _install_fake_concat_mcp(monkeypatch, lambda: env_legacy.state_ref["concat_json"])
    s_leg0, b_leg0 = env_legacy.call_op("edit.show", {"projectId": env_legacy.project_id})
    assert s_leg0 == 200, b_leg0
    assert b_leg0["data"]["missing"] == []
    assert b_leg0["data"]["mediaChecked"] is False

    s_leg_open, b_leg_open = env_legacy.call_op("cut.open", {"projectId": env_legacy.project_id})
    assert s_leg_open == 200 and b_leg_open["data"]["opened"] is True, b_leg_open
    (env_legacy.state_ref["proj_dir"] / "concat.lock").unlink(missing_ok=True)
    s_leg1, b_leg1 = env_legacy.call_op("edit.show", {"projectId": env_legacy.project_id})
    assert s_leg1 == 200, b_leg1
    assert b_leg1["data"]["mediaChecked"] is True
    assert b_leg1["data"]["missing"] == []


def test_cut_open_prep_timeout_returns_202_dedupes_and_tracks_open_error(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch)
    _install_fake_concat_mcp(monkeypatch, lambda: env.state_ref["concat_json"])
    launches, _, _ = _install_fake_open_script(monkeypatch, tmp_path)

    entered = threading.Event()
    release = threading.Event()
    orig_check = relink_sources.check_sources
    mode = {"fail": False}

    def _slow_check(*args, **kwargs):
        entered.set()
        release.wait(timeout=10.0)
        if mode["fail"]:
            raise relink_sources.RelinkError(409, "missing_media", "找不到素材，先没打开：clip_a.mp4")
        return orig_check(*args, **kwargs)

    monkeypatch.setattr(relink_sources, "check_sources", _slow_check)

    t0 = time.monotonic()
    s1, b1 = env.call_op("cut.open", {"projectId": env.project_id})
    elapsed = time.monotonic() - t0
    assert s1 == 202, b1
    assert b1["data"] == {"opening": True}
    assert elapsed < 9.0, f"cut.open took too long: {elapsed:.2f}s"
    assert entered.is_set()

    # edit.show reports opening while prep runs.
    _, show_opening = env.call_op("edit.show", {"projectId": env.project_id})
    assert show_opening["data"]["opening"] is not None
    assert show_opening["data"]["opening"]["startedAt"]

    # Clicking twice more while opening returns 202 and launches script only once total.
    s2, b2 = env.call_op("cut.open", {"projectId": env.project_id})
    s3, b3 = env.call_op("cut.open", {"projectId": env.project_id})
    assert s2 == 202 and b2["data"] == {"opening": True}
    assert s3 == 202 and b3["data"] == {"opening": True}

    release.set()
    assert _wait_until(
        lambda: env.call_op("edit.show", {"projectId": env.project_id})[1]["data"]["opening"] is None,
        timeout=10.0,
    )
    assert len(launches) == 1
    _, show_done = env.call_op("edit.show", {"projectId": env.project_id})
    assert show_done["data"]["openError"] is None

    # Background failure populates openError; next successful cut.open clears it.
    (env.state_ref["proj_dir"] / "concat.lock").unlink(missing_ok=True)
    monkeypatch.setattr(refine_session, "_OPEN_WAIT_SECONDS", 0.05)
    entered.clear()
    release.clear()
    mode["fail"] = True
    s_f, b_f = env.call_op("cut.open", {"projectId": env.project_id})
    assert s_f == 202 and b_f["data"] == {"opening": True}
    assert entered.wait(timeout=5.0)
    release.set()
    assert _wait_until(
        lambda: env.call_op("edit.show", {"projectId": env.project_id})[1]["data"]["openError"] is not None,
        timeout=10.0,
    )
    _, show_err = env.call_op("edit.show", {"projectId": env.project_id})
    err = show_err["data"]["openError"]
    assert err["code"] == "missing_media"
    assert "clip_a.mp4" in err["message"]
    assert err["at"]

    # Retry succeeds -> openError clears.
    mode["fail"] = False
    monkeypatch.setattr(refine_session, "_OPEN_WAIT_SECONDS", 8.0)
    release.set()
    s_ok, b_ok = env.call_op("cut.open", {"projectId": env.project_id})
    assert s_ok == 200 and b_ok["data"]["opened"] is True, b_ok
    _, show_clr = env.call_op("edit.show", {"projectId": env.project_id})
    assert show_clr["data"]["openError"] is None


def test_disk_full_fail_export_recovers_and_does_not_block_cut_open(tmp_path, monkeypatch):
    import errno

    env = _build_env(tmp_path, monkeypatch)
    _install_fake_open_script(monkeypatch, tmp_path)

    worker_done = threading.Event()

    class _DiskFullMCP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def call(self, tool, args, **kwargs):
            if tool == "timeline_read":
                return json.loads(env.state_ref["concat_json"].read_text(encoding="utf-8"))
            if tool in {"project_open", "project_close"}:
                return {"ok": True}
            if tool == "export_start":
                worker_done.set()
                raise OSError(errno.ENOSPC, "No space left on device")
            raise AssertionError(tool)

    def _disk_full_fail(*args, **kwargs):
        raise OSError(errno.ENOSPC, "盘满了")

    monkeypatch.setattr(concat_adapter, "ConcatMCP", _DiskFullMCP)
    monkeypatch.setattr(refine_session, "fail_export", _disk_full_fail)

    s_exp, b_exp = env.call_op("edit.export", {"projectId": env.project_id})
    assert s_exp == 202, b_exp
    assert worker_done.wait(timeout=5.0)
    # Wait until the export thread has exited and removed itself from _active_exports.
    key = f"{Path(env.store.state_dir).resolve()}::{env.project_id}"
    assert _wait_until(lambda: key not in refine_session._active_exports, timeout=5.0)

    # Ticket is still issued on disk because fail_export threw ENOSPC, yet edit.show recovers.
    raw_ticket = next(t for t in tickets_for(env.app, env.project_id) if t["exportId"] == b_exp["data"]["exportId"])
    assert raw_ticket["state"] == "issued"

    _, show_after = env.call_op("edit.show", {"projectId": env.project_id})
    assert show_after["data"]["exporting"] is None
    assert show_after["data"]["exportError"] is not None
    assert "盘满了" in show_after["data"]["exportError"]["message"]

    # cut.open must NOT be blocked with 409 export_in_progress.
    _install_fake_concat_mcp(monkeypatch, lambda: env.state_ref["concat_json"])
    s_open, b_open = env.call_op("cut.open", {"projectId": env.project_id})
    assert s_open == 200 and b_open["data"]["opened"] is True, b_open

    # Without in-memory error (e.g. dead external PID), fallback message is shown even if fail_export fails.
    refine_session._export_errors.pop(b_exp["data"]["exportId"], None)
    _, show_fb = env.call_op("edit.show", {"projectId": env.project_id})
    assert show_fb["data"]["exporting"] is None
    assert "导出被打断了，再点一次" in show_fb["data"]["exportError"]["message"]


def test_older_ticket_callback_clears_export_error_and_preserves_return_manifest(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, width=320, height=180, fps=30)
    proj_dir = env.state_ref["proj_dir"]
    orig_app = env.concat_app

    # Seed original .studio-return.json ticket as generated with the draft.
    t_orig = issue_export(
        env.app,
        project_dir=proj_dir,
        project_id=env.project_id,
        revision=env.project["revision"],
        origin="cut",
    )
    manifest_path = proj_dir / ".studio-return.json"
    orig_manifest_bytes = manifest_path.read_bytes()

    # 1. Missing software failure must not touch .studio-return.json and sets exportError.
    monkeypatch.setenv("CONTENT_OS_CONCAT_APP", str(tmp_path / "MissingConcat.app"))
    s_miss, b_miss = env.call_op("edit.export", {"projectId": env.project_id})
    assert s_miss == 503, b_miss
    assert manifest_path.read_bytes() == orig_manifest_bytes
    _, show_miss = env.call_op("edit.show", {"projectId": env.project_id})
    assert show_miss["data"]["exportError"] is not None
    assert "软件没装" in show_miss["data"]["exportError"]["message"]

    # 2. Headless Concat export with app present also must NOT overwrite .studio-return.json.
    monkeypatch.setenv("CONTENT_OS_CONCAT_APP", str(orig_app))
    fail_started = threading.Event()

    class _FailOnceMCP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def call(self, tool, args, **kwargs):
            if tool == "timeline_read":
                return json.loads(env.state_ref["concat_json"].read_text(encoding="utf-8"))
            if tool in {"project_open", "project_close"}:
                return {"ok": True}
            if tool == "export_start":
                fail_started.set()
                raise RuntimeError("boom")
            raise AssertionError(tool)

    monkeypatch.setattr(concat_adapter, "ConcatMCP", _FailOnceMCP)
    s_hl, b_hl = env.call_op("edit.export", {"projectId": env.project_id})
    assert s_hl == 202, b_hl
    assert fail_started.wait(timeout=5.0)
    assert _wait_until(
        lambda: next((t["state"] for t in tickets_for(env.app, env.project_id) if t["exportId"] == b_hl["data"]["exportId"]), None) == "failed",
        timeout=10.0,
    )
    assert manifest_path.read_bytes() == orig_manifest_bytes

    # 3. Completing via the ORIGINAL older ticket clears exportError (receivedAt > failedAt).
    time.sleep(0.01)
    _make_video(Path(t_orig["outputPath"]), width=320, height=180, fps=30, duration=1.0, color="white")
    s_cb, b_cb = receive_export(
        env.app,
        {"X-Concat-Return-Nonce": t_orig["nonce"]},
        {
            "exportId": t_orig["exportId"],
            "projectId": t_orig["projectId"],
            "revision": t_orig["revision"],
            "origin": t_orig["origin"],
            "nonce": t_orig["nonce"],
            "outputPath": t_orig["outputPath"],
        },
    )
    assert s_cb == 202, b_cb
    t_orig_pub = next(t for t in tickets_for(env.app, env.project_id) if t["exportId"] == t_orig["exportId"])
    assert t_orig_pub.get("receivedAt") is not None
    _, show_clr = env.call_op("edit.show", {"projectId": env.project_id})
    assert show_clr["data"]["exportError"] is None


def test_concurrent_cut_open_and_edit_export_only_one_proceeds(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch)
    _install_fake_concat_mcp(monkeypatch, lambda: env.state_ref["concat_json"])
    _install_fake_open_script(monkeypatch, tmp_path)

    # Order A: cut.open holds lock past state check; edit.export arrives -> only cut.open proceeds.
    gate_entered = threading.Event()
    gate_release = threading.Event()
    open_worker_release = threading.Event()
    orig_export_active = refine_session._is_headless_export_active
    orig_check_a = relink_sources.check_sources
    triggered = {"done": False}

    def _gated_export_active(app, project_id):
        res = orig_export_active(app, project_id)
        if not triggered["done"]:
            triggered["done"] = True
            gate_entered.set()
            gate_release.wait(timeout=5.0)
        return res

    def _held_check_a(*args, **kwargs):
        open_worker_release.wait(timeout=5.0)
        return orig_check_a(*args, **kwargs)

    monkeypatch.setattr(refine_session, "_is_headless_export_active", _gated_export_active)
    monkeypatch.setattr(relink_sources, "check_sources", _held_check_a)
    monkeypatch.setattr(refine_session, "_OPEN_WAIT_SECONDS", 0.5)
    results_a: dict[str, tuple[int, dict]] = {}

    def _run_open():
        results_a["open"] = env.call_op("cut.open", {"projectId": env.project_id})

    def _run_export():
        results_a["export"] = env.call_op("edit.export", {"projectId": env.project_id})

    t_open = threading.Thread(target=_run_open)
    t_open.start()
    assert gate_entered.wait(timeout=5.0)
    t_export = threading.Thread(target=_run_export)
    t_export.start()
    time.sleep(0.05)
    gate_release.set()
    t_export.join(timeout=10.0)
    open_worker_release.set()
    t_open.join(timeout=10.0)
    assert _wait_until(
        lambda: env.call_op("edit.show", {"projectId": env.project_id})[1]["data"]["opening"] is None,
        timeout=10.0,
    )
    assert results_a["open"][0] in (200, 202), results_a
    assert results_a["export"][0] == 409, results_a
    assert results_a["export"][1]["error"]["code"] == "opening"
    assert "正在打开剪辑软件，等它开好再导出" in results_a["export"][1]["error"]["message"]

    # Order B: edit.export holds lock past opening check; cut.open arrives -> only edit.export proceeds.
    monkeypatch.setattr(refine_session, "_is_headless_export_active", orig_export_active)
    monkeypatch.setattr(relink_sources, "check_sources", orig_check_a)
    monkeypatch.setattr(refine_session, "_OPEN_WAIT_SECONDS", 8.0)
    (env.state_ref["proj_dir"] / "concat.lock").unlink(missing_ok=True)
    export_started = threading.Event()
    export_release = threading.Event()

    class _HeldExportMCP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def call(self, tool, args, **kwargs):
            if tool == "timeline_read":
                return json.loads(env.state_ref["concat_json"].read_text(encoding="utf-8"))
            if tool in {"project_open", "project_close"}:
                return {"ok": True}
            if tool == "export_start":
                export_started.set()
                export_release.wait(timeout=10.0)
                _make_video(Path(args["output"]), width=320, height=180, fps=30, duration=1.0, color="green")
                return {"job": "held-1", "state": "queued"}
            if tool == "export_wait":
                return {"job": args["job"], "state": "done"}
            raise AssertionError(tool)

    monkeypatch.setattr(concat_adapter, "ConcatMCP", _HeldExportMCP)
    gate_entered2 = threading.Event()
    gate_release2 = threading.Event()
    orig_is_opening = refine_session._is_opening_active
    triggered2 = {"done": False}

    def _gated_is_opening(app, project_id):
        res = orig_is_opening(app, project_id)
        if not triggered2["done"]:
            triggered2["done"] = True
            gate_entered2.set()
            gate_release2.wait(timeout=5.0)
        return res

    monkeypatch.setattr(refine_session, "_is_opening_active", _gated_is_opening)
    results_b: dict[str, tuple[int, dict]] = {}

    t_export2 = threading.Thread(target=lambda: results_b.setdefault("export", env.call_op("edit.export", {"projectId": env.project_id})))
    t_export2.start()
    assert gate_entered2.wait(timeout=5.0)
    t_open2 = threading.Thread(target=lambda: results_b.setdefault("open", env.call_op("cut.open", {"projectId": env.project_id})))
    t_open2.start()
    time.sleep(0.05)
    gate_release2.set()
    t_export2.join(timeout=10.0)
    t_open2.join(timeout=10.0)
    try:
        assert results_b["export"][0] == 202, results_b
        assert results_b["open"][0] == 409, results_b
        assert results_b["open"][1]["error"]["code"] == "export_in_progress"
    finally:
        export_release.set()
        if "export" in results_b and results_b["export"][0] == 202:
            exp_id = results_b["export"][1]["data"]["exportId"]
            _wait_until(
                lambda: next((t["state"] for t in tickets_for(env.app, env.project_id) if t["exportId"] == exp_id), None) in {"received", "registered", "failed"},
                timeout=15.0,
            )

    # Order C: slow prep running in background does NOT hold lock; edit.export returns 409 opening immediately.
    monkeypatch.setattr(refine_session, "_is_opening_active", orig_is_opening)
    prep_entered = threading.Event()
    prep_release = threading.Event()
    orig_check = relink_sources.check_sources

    def _slow_check(*args, **kwargs):
        prep_entered.set()
        prep_release.wait(timeout=10.0)
        return orig_check(*args, **kwargs)

    monkeypatch.setattr(relink_sources, "check_sources", _slow_check)
    monkeypatch.setattr(refine_session, "_OPEN_WAIT_SECONDS", 0.05)
    s_o3, b_o3 = env.call_op("cut.open", {"projectId": env.project_id})
    assert s_o3 == 202 and b_o3["data"] == {"opening": True}
    assert prep_entered.wait(timeout=5.0)
    t_start = time.monotonic()
    s_e3, b_e3 = env.call_op("edit.export", {"projectId": env.project_id})
    assert time.monotonic() - t_start < 1.0
    assert s_e3 == 409 and b_e3["error"]["code"] == "opening"
    prep_release.set()
    assert _wait_until(
        lambda: env.call_op("edit.show", {"projectId": env.project_id})[1]["data"]["opening"] is None,
        timeout=10.0,
    )


def test_auto_open_failure_records_open_error(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, include_draft=False)
    _install_fake_concat_mcp(monkeypatch, lambda: env.state_ref["concat_json"])

    # Make the real draft generator match plan duration so service.draft succeeds.
    record = env.service.store.read_state(env.project_id)
    target_duration = float(record["published"]["plan"]["metrics"]["duration_sec"])
    orig_gen = env.service.draft_generator

    def _matched_duration_gen(**kw):
        res = orig_gen(**kw)
        res["duration_sec"] = target_duration
        guide_id = next((a["id"] for a in res["artifacts"] if a["kind"] == "guide"), None)
        if guide_id is not None:
            guide_meta = res["artifact_index"].pop(guide_id, None)
            res["artifacts"] = [a for a in res["artifacts"] if a["id"] != guide_id]
            res["result"]["artifact_ids"] = [a["id"] for a in res["artifacts"]]
            if isinstance(guide_meta, dict):
                (env.workspace / guide_meta["relative_path"]).unlink(missing_ok=True)
        return res

    monkeypatch.setattr(env.service, "draft_generator", _matched_duration_gen)

    # Make the opener script (/usr/bin/open) fail to launch the editor.
    orig_run = subprocess.run
    open_attempts: list[list[str]] = []

    def _failing_open(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]) == "/usr/bin/open":
            open_attempts.append([str(x) for x in cmd])
            if kwargs.get("check"):
                raise subprocess.CalledProcessError(1, cmd, "", "failed to launch")
            return subprocess.CompletedProcess(cmd, 1, "", "failed to launch")
        return orig_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _failing_open)

    # Trigger real cut.open with no draft -> auto-draft -> _watch_draft_then_open -> opener fails.
    s_open, b_open = env.call_op("cut.open", {"projectId": env.project_id})
    assert s_open == 202 and b_open["data"].get("jobId"), b_open
    assert _wait_until(
        lambda: env.call_op("edit.show", {"projectId": env.project_id})[1]["data"]["openError"] is not None,
        timeout=15.0,
    )
    assert len(open_attempts) >= 1
    _, show = env.call_op("edit.show", {"projectId": env.project_id})
    err = show["data"]["openError"]
    assert err["code"] == "editor_unavailable"
    assert err["message"]
    assert err["at"]


def test_inspect_headless_exports_race_and_late_receive(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, width=320, height=180, fps=30)
    export_started = threading.Event()
    export_release = threading.Event()

    class _SlowExportMCP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def call(self, tool, args, **kwargs):
            if tool == "timeline_read":
                return json.loads(env.state_ref["concat_json"].read_text(encoding="utf-8"))
            if tool in {"project_open", "project_close"}:
                return {"ok": True}
            if tool == "export_start":
                export_started.set()
                export_release.wait(timeout=10.0)
                _make_video(Path(args["output"]), width=320, height=180, fps=30, duration=1.0, color="green")
                return {"job": "race-1", "state": "queued"}
            if tool == "export_wait":
                return {"job": args["job"], "state": "done"}
            raise AssertionError(tool)

    monkeypatch.setattr(concat_adapter, "ConcatMCP", _SlowExportMCP)

    # Part A: gate between reading issued tickets and reading active thread fires edit.export.
    orig_thread_id = refine_session._active_export_thread_id
    triggered = {"done": False}
    started_export: dict[str, str] = {}

    def _gated_thread_id(key):
        if not triggered["done"]:
            triggered["done"] = True
            s_exp, b_exp = env.call_op("edit.export", {"projectId": env.project_id})
            assert s_exp == 202, b_exp
            started_export["id"] = b_exp["data"]["exportId"]
        return orig_thread_id(key)

    monkeypatch.setattr(refine_session, "_active_export_thread_id", _gated_thread_id)
    try:
        s_show, b_show = env.call_op("edit.show", {"projectId": env.project_id})
        assert s_show == 200, b_show
        assert b_show["data"]["exportError"] is None
        assert export_started.wait(timeout=10.0)
        export_release.set()
        eid = started_export["id"]
        assert _wait_until(
            lambda: next((t["state"] for t in tickets_for(env.app, env.project_id) if t["exportId"] == eid), None) in {"received", "registered"},
            timeout=20.0,
        )
        _, show_done = env.call_op("edit.show", {"projectId": env.project_id})
        assert show_done["data"]["exportError"] is None
    finally:
        export_release.set()
        monkeypatch.setattr(refine_session, "_active_export_thread_id", orig_thread_id)

    # Part B: if a dead-looking issued ticket gets received right before fail_export commits, do NOT report error.
    t_late = issue_export(
        env.app,
        project_dir=env.state_ref["proj_dir"],
        project_id=env.project_id,
        revision=env.project["revision"],
        origin="cut",
        headless=True,
        write_manifest=False,
    )
    _make_video(Path(t_late["outputPath"]), width=320, height=180, fps=30, duration=1.0, color="yellow")
    orig_fail_export = refine_session.fail_export

    def _receive_before_fail(app, export_id, *, code, message):
        if export_id == t_late["exportId"]:
            receive_export(
                app,
                {"X-Concat-Return-Nonce": t_late["nonce"]},
                {
                    "exportId": t_late["exportId"],
                    "projectId": t_late["projectId"],
                    "revision": t_late["revision"],
                    "origin": t_late["origin"],
                    "nonce": t_late["nonce"],
                    "outputPath": t_late["outputPath"],
                },
            )
        return orig_fail_export(app, export_id, code=code, message=message)

    monkeypatch.setattr(refine_session, "fail_export", _receive_before_fail)
    _, show_late = env.call_op("edit.show", {"projectId": env.project_id})
    assert show_late["data"]["exportError"] is None
    late_state = next(t["state"] for t in tickets_for(env.app, env.project_id) if t["exportId"] == t_late["exportId"])
    assert late_state in {"received", "registered"}


def test_edit_export_checks_missing_and_relinks_moved_media(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, width=320, height=180, fps=30)
    _install_fake_concat_mcp(monkeypatch, lambda: env.state_ref["concat_json"], width=320, height=180, fps=30)
    proj_dir = env.state_ref["proj_dir"]
    backup_bytes = env.source_video.read_bytes()

    # 1. Delete source -> export fails with filename in exportError and creates no output mp4.
    before_mp4s = set(proj_dir.parent.glob("export-*.mp4"))
    env.source_video.unlink()
    s_miss, b_miss = env.call_op("edit.export", {"projectId": env.project_id})
    assert s_miss == 202, b_miss
    miss_id = b_miss["data"]["exportId"]
    assert _wait_until(
        lambda: next((t["state"] for t in tickets_for(env.app, env.project_id) if t["exportId"] == miss_id), None) == "failed",
        timeout=10.0,
    )
    _, show_miss = env.call_op("edit.show", {"projectId": env.project_id})
    assert show_miss["data"]["exporting"] is None
    assert show_miss["data"]["exportError"] is not None
    assert "clip_a.mp4" in show_miss["data"]["exportError"]["message"]
    assert set(proj_dir.parent.glob("export-*.mp4")) == before_mp4s

    # 2. Restore and rename source -> export auto-relinks and succeeds.
    renamed = env.workspace / "clip_a_exp_moved.mp4"
    atomic_write_bytes(renamed, backup_bytes)
    before_films = list_films(env.store.state_dir, project_id=env.project_id)["versions"]
    s_ok, b_ok = env.call_op("edit.export", {"projectId": env.project_id})
    assert s_ok == 202, b_ok
    assert _wait_until(
        lambda: len(list_films(env.store.state_dir, project_id=env.project_id)["versions"]) == len(before_films) + 1,
        timeout=20.0,
    )
    relinked = json.loads(env.state_ref["concat_json"].read_text(encoding="utf-8"))
    assert relinked["media"][0]["path"] == str(renamed.resolve())
    _, show_ok = env.call_op("edit.show", {"projectId": env.project_id})
    assert show_ok["data"]["exportError"] is None
    assert show_ok["data"]["mediaChecked"] is True
    assert show_ok["data"]["missing"] == []

    # 3. Kdenlive worker also checks sources before invoking render_saved.
    render_calls: list[dict] = []
    monkeypatch.setattr(kdenlive_readback, "read_project", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("render read should not run when media missing")))
    monkeypatch.setattr(kdenlive_readback, "render_saved", lambda **kw: render_calls.append(kw))
    monkeypatch.setattr(
        relink_sources,
        "check_sources",
        lambda *a, **kw: {"ok": False, "missing": [{"from": "/tmp/kden_clip.mp4"}], "moved": [], "ambiguous": []},
    )
    monkeypatch.setattr(relink_sources, "remember_sources", lambda *a, **kw: {"updated": False})
    k_ticket = issue_export(
        env.app,
        project_dir=proj_dir,
        project_id=env.project_id,
        revision=env.project["revision"],
        origin="cut",
        headless=True,
        write_manifest=False,
    )
    refine_session._run_kdenlive_headless_export(env.app, env.project_id, proj_dir, env.workspace, k_ticket)
    assert render_calls == []
    k_pub = next(t for t in tickets_for(env.app, env.project_id) if t["exportId"] == k_ticket["exportId"])
    assert k_pub["state"] == "failed"
    assert "kden_clip.mp4" in (k_pub["errorMessage"] or "")


def test_edit_show_external_volume_missing_returns_volume_reason_with_timeline(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch)
    receipt_path = env.state_ref["proj_dir"].parent / "render-result.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["sources"] = [{"mediaId": "m1", "path": "/Volumes/MyDisk/clip_a.mp4", "sha256": "0" * 64, "size": 1234}]
    write_json_atomic(receipt_path, receipt, ensure_ascii=False, indent=2, cleanup="error")

    orig_vol_missing = relink_sources._is_external_volume_missing

    def _fake_vol_missing(path: Path) -> bool:
        if len(path.parts) >= 3 and path.parts[0] == "/" and path.parts[1] == "Volumes" and path.parts[2] == "MyDisk":
            return True
        return orig_vol_missing(path)

    monkeypatch.setattr(relink_sources, "_is_external_volume_missing", _fake_vol_missing)

    status, body = env.call_op("edit.show", {"projectId": env.project_id})
    assert status == 200, body
    d = body["data"]
    assert d["stage"] == "unreadable"
    assert d["reason"] == {"code": "volume_missing", "message": "素材在移动硬盘「MyDisk」上，插上再试"}
    assert d["mediaChecked"] is False
    assert len(d["clips"]) == 1
    assert len(d["subtitles"]) == 1
    assert d["music"] == {"title": "测试歌曲"}
    assert d["duration"] == pytest.approx(3.6)
    assert d["preview"] is not None


def test_edit_show_timeline_extra_fields_scene_speed_gain_and_ambience(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch)
    service = roughcut_app.for_application(env.app)
    record = service.store.read_state(env.project_id)
    draft_pub = record["draft_published"]
    attempt_dir = env.workspace / draft_pub["artifact_index"][draft_pub["project_artifact_id"]]["allowed_root"]
    edl_path = attempt_dir / "06_edit_decision_list.json"
    edl = json.loads(edl_path.read_text(encoding="utf-8"))

    # Inject multiple clips & audio beds (no Concat spawn, no video decode)
    base_clip = dict(edl["clips"][0])
    edl["clips"] = [
        {**base_clip, "slot": 1, "shot_id": "s1", "purpose": "travel", "speed": 1.25, "audio_gain_db": -6.0},
        {**base_clip, "slot": 2, "shot_id": "s2", "purpose": "sports-meet", "visual_need": "sports-meet"},
        {**base_clip, "slot": 3, "shot_id": "s3", "purpose": "unclassified"},
        {**base_clip, "slot": 4, "shot_id": "s4", "purpose": "test"},
    ]
    edl["audio_beds"] = [
        {"source": str(env.workspace / "wind_river.wav"), "timeline_start_sec": 0.0, "timeline_end_sec": 2.4},
        {"source": str(env.workspace / "bad.wav"), "timeline_start_sec": 3.0, "timeline_end_sec": 3.0},
    ]
    write_json_atomic(edl_path, edl, ensure_ascii=False, indent=2, cleanup="error")

    record["published"]["plan"]["clips"] = [
        {"shot_id": "s1", "start": 0.0, "end": 2.0, "scene": "travel/raw-pending"},
        {"shot_id": "s2", "start": 2.0, "end": 4.0},
        {"shot_id": "s3", "start": 4.0, "end": 6.0, "scene": "unclassified"},
        {"shot_id": "s4", "start": 6.0, "end": 7.5},
    ]
    clips, subtitles, music, duration, preview_url, ambience = refine_session._timeline_from_plan(
        record, draft_pub, attempt_dir
    )

    assert [c["scene"] for c in clips] == ["路上", "运动会", None, None]
    assert clips[0]["speed"] == pytest.approx(1.25)
    assert clips[0]["gainDb"] == pytest.approx(-6.0)
    assert clips[1]["speed"] is None
    assert clips[1]["gainDb"] is None
    assert ambience == [{"name": "wind_river.wav", "start": 0.0, "end": 2.4}]

    # Ensure real edit.show returns ambience + scene/speed/gainDb keys and empty list when no beds.
    status, body = env.call_op("edit.show", {"projectId": env.project_id})
    assert status == 200, body
    assert body["data"]["ambience"] == [{"name": "wind_river.wav", "start": 0.0, "end": 2.4}]
    edl["audio_beds"] = []
    write_json_atomic(edl_path, edl, ensure_ascii=False, indent=2, cleanup="error")
    status, body = env.call_op("edit.show", {"projectId": env.project_id})
    assert status == 200, body
    assert body["data"]["ambience"] == []
    for c in body["data"]["clips"]:
        assert "scene" in c and "speed" in c and "gainDb" in c


def test_edit_show_spec_and_music_songs_peaks(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, width=1920, height=1080, fps=60)
    service = roughcut_app.for_application(env.app)
    record = service.store.read_state(env.project_id)
    draft_pub = record["draft_published"]
    attempt_dir = env.workspace / draft_pub["artifact_index"][draft_pub["project_artifact_id"]]["allowed_root"]
    concat_json = attempt_dir / "concat" / "concat-project" / "concat.json"

    # Saved concat.json provides spec {width, height, fps} without spawning Concat.
    spec = refine_session._spec_from_saved(record, draft_pub, attempt_dir, project_file=concat_json)
    assert spec == {"width": 1920, "height": 1080, "fps": 60}
    status, body = env.call_op("edit.show", {"projectId": env.project_id})
    assert status == 200, body
    assert body["data"]["spec"] == {"width": 1920, "height": 1080, "fps": 60}

    # Missing/unreadable spec returns None (never invents 1920x1080).
    assert refine_session._spec_from_saved({}, None, None, project_file=tmp_path / "missing.json") is None
    bad_json = tmp_path / "bad.json"
    write_json_atomic(bad_json, {"project": {"width": 0, "height": 1080, "fps": 60}}, ensure_ascii=False)
    assert refine_session._spec_from_saved({}, None, None, project_file=bad_json) is None

    # Two-song musicSongs: first song has peaks.json, second song has no peaks.json.
    music_root = tmp_path / "music_peaks"
    t1 = "a" * 64
    t2 = "b" * 64
    (music_root / t1).mkdir(parents=True, exist_ok=True)
    write_json_atomic(music_root / t1 / "peaks.json", [0.1, 0.4, 0.9, 0.6, 0.2], ensure_ascii=False)
    plan = {
        "songs": [
            {"track_id": t1, "title": "夏夜公路", "start": 0.0, "end": 28.0, "offset": 0.0, "duration_seconds": 60.0},
            {"track_id": t2, "title": "山间晚风", "start": 28.0, "end": 52.0, "offset": 4.0, "duration_seconds": 40.0},
        ]
    }
    songs = refine_session._music_songs_from_plan(plan, music_root)
    assert len(songs) == 2
    assert songs[0]["title"] == "夏夜公路"
    assert songs[0]["peaks"] == [0.1, 0.4, 0.9, 0.6, 0.2]
    assert songs[0]["start"] == 0.0 and songs[0]["end"] == 28.0
    assert songs[1]["title"] == "山间晚风"
    assert songs[1]["peaks"] is None
    assert songs[1]["start"] == 28.0 and songs[1]["end"] == 52.0
    # Path traversal in track_id must never load peaks.
    assert refine_session._load_song_peaks(music_root, "../secret") is None

    # Verify edit.show returns musicSongs through real handler when app.media_review.music exists.
    import types
    env.app.media_review.music = types.SimpleNamespace(root=music_root)
    record = service.store.read_state(env.project_id)
    base_song = dict(record["published"]["plan"]["songs"][0])
    total_end = float(base_song["end"])
    mid = round(total_end / 2.0, 2)
    record["published"]["plan"]["songs"] = [
        {**base_song, "id": "song-p1", "track_id": t1, "title": "夏夜公路", "start": 0.0, "end": mid, "offset": 0.0},
        {**base_song, "id": "song-p2", "track_id": t2, "title": "山间晚风", "start": mid, "end": total_end, "offset": 0.0},
    ]
    service.store.write_state(env.project_id, record)
    status, body = env.call_op("edit.show", {"projectId": env.project_id})
    assert status == 200, body
    assert body["data"]["music"] == {"title": "夏夜公路"}
    assert len(body["data"]["musicSongs"]) == 2
    assert body["data"]["musicSongs"][0]["peaks"] == [0.1, 0.4, 0.9, 0.6, 0.2]
    assert body["data"]["musicSongs"][1]["peaks"] is None


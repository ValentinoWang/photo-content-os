"""E09c tests for ambience waveform extraction (waveform_peaks) and edit.waves binding."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from bridge.openclaw_product_contract import ProductContractError
from scripts.atomic_write import write_json_atomic
from studio.roughcut import application as roughcut_app
from studio.roughcut import refine_session
from tests.test_refine_session import _build_env
from video_tools import video_candidate


def _make_wav(path: Path, filter_expr: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
            "-f", "lavfi", "-i", filter_expr,
            "-ac", "1", "-ar", "16000", str(path),
        ],
        check=True,
        timeout=30,
    )


def _make_half_silent_loud_wav(path: Path, *, half_sec: float = 3.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"anullsrc=r=16000:cl=mono:d={half_sec}",
            "-f", "lavfi", "-i", f"sine=f=440:r=16000:d={half_sec}",
            "-filter_complex", "[0:a]volume=0[a0];[1:a]volume=5.0[a1];[a0][a1]concat=n=2:v=0:a=1[out]",
            "-map", "[out]", "-ac", "1", "-ar", "16000", str(path),
        ],
        check=True,
        timeout=30,
    )


def _make_silent_loud_silent_wav(path: Path, *, seg_sec: float = 3.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"anullsrc=r=16000:cl=mono:d={seg_sec}",
            "-f", "lavfi", "-i", f"sine=f=660:r=16000:d={seg_sec}",
            "-f", "lavfi", "-i", f"anullsrc=r=16000:cl=mono:d={seg_sec}",
            "-filter_complex", "[0:a]volume=0[a0];[1:a]volume=5.0[a1];[2:a]volume=0[a2];[a0][a1][a2]concat=n=3:v=0:a=1[out]",
            "-map", "[out]", "-ac", "1", "-ar", "16000", str(path),
        ],
        check=True,
        timeout=30,
    )


def _make_silent_video(path: Path, *, sec: float = 2.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c=black:s=160x90:d={sec}",
            "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path),
        ],
        check=True,
        timeout=30,
    )


def _set_audio_beds(env, beds: list[dict]) -> Path:
    service = roughcut_app.for_application(env.app)
    record = service.store.read_state(env.project_id)
    draft_pub = record["draft_published"]
    attempt_dir = env.workspace / draft_pub["artifact_index"][draft_pub["project_artifact_id"]]["allowed_root"]
    edl_path = attempt_dir / "06_edit_decision_list.json"
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    edl["audio_beds"] = beds
    write_json_atomic(edl_path, edl, ensure_ascii=False, indent=2, cleanup="error")
    return attempt_dir


def _wait_waves_ready(env, *, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        status, body = env.call_op("edit.waves", {"projectId": env.project_id})
        assert status == 200, body
        last = body["data"]
        if last["status"] != "making":
            return last
        time.sleep(0.05)
    raise AssertionError(f"edit.waves stayed making past {timeout}s: {last}")


def test_waveform_peaks_silent_then_loud_and_middle_slice(tmp_path, monkeypatch):
    # Half silent (3s) + half loud (3s): second half bars clearly taller than first half.
    half_wav = tmp_path / "half.wav"
    _make_half_silent_loud_wav(half_wav, half_sec=3.0)
    peaks = video_candidate.waveform_peaks(half_wav, count=24)
    assert len(peaks) == 24
    first_half = peaks[:12]
    second_half = peaks[12:]
    assert max(first_half) < 0.05, first_half
    assert min(second_half) > 0.4, second_half

    # Middle 3s slice of 9s (silent-loud-silent) matches only the loud middle 3s.
    sls_wav = tmp_path / "sls.wav"
    _make_silent_loud_silent_wav(sls_wav, seg_sec=3.0)

    seen_cmds: list[list[str]] = []
    real_popen = subprocess.Popen

    def spy_popen(cmd, *args, **kwargs):
        if cmd and Path(str(cmd[0])).name == "ffmpeg":
            seen_cmds.append(list(cmd))
        return real_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(video_candidate.subprocess, "Popen", spy_popen)
    mid_peaks = video_candidate.waveform_peaks(sls_wav, count=12, start_sec=3.0, duration_sec=3.0)
    assert len(mid_peaks) == 12
    assert min(mid_peaks) > 0.35, mid_peaks

    assert len(seen_cmds) == 1
    cmd = seen_cmds[0]
    ss_idx = cmd.index("-ss")
    t_idx = cmd.index("-t")
    i_idx = cmd.index("-i")
    assert ss_idx < i_idx and t_idx < i_idx, f"-ss/-t must precede -i: {cmd}"
    assert "-vn" in cmd, cmd

    # Unsliced edges are silent, verifying we did not read the whole file starting from 0.
    head_peaks = video_candidate.waveform_peaks(sls_wav, count=12, start_sec=0.0, duration_sec=3.0)
    assert max(head_peaks) < 0.05, head_peaks

    # Invalid optional bounds rejected cleanly.
    with pytest.raises(ProductContractError):
        video_candidate.waveform_peaks(sls_wav, count=12, start_sec=-1.0)
    with pytest.raises(ProductContractError):
        video_candidate.waveform_peaks(sls_wav, count=12, duration_sec=0.0)


def test_waveform_peaks_without_duration_keeps_legacy_args_and_no_timer(tmp_path, monkeypatch):
    wav = tmp_path / "tone.wav"
    _make_wav(wav, "sine=f=440:r=16000:d=1")

    seen_cmds: list[list[str]] = []
    timer_created = False
    real_popen = subprocess.Popen
    real_timer = threading.Timer

    def spy_popen(cmd, *args, **kwargs):
        if cmd and Path(str(cmd[0])).name == "ffmpeg":
            seen_cmds.append(list(cmd))
        return real_popen(cmd, *args, **kwargs)

    def spy_timer(*args, **kwargs):
        nonlocal timer_created
        timer_created = True
        return real_timer(*args, **kwargs)

    monkeypatch.setattr(video_candidate.subprocess, "Popen", spy_popen)
    monkeypatch.setattr(video_candidate.threading, "Timer", spy_timer)

    peaks = video_candidate.waveform_peaks(wav, count=8)
    assert len(peaks) == 8
    assert timer_created is False
    assert seen_cmds == [[
        "ffmpeg", "-nostdin", "-v", "error", "-i", str(wav),
        "-map", "0:a:0", "-ac", "1", "-ar", "8000", "-f", "s16le", "-",
    ]]


def test_waveform_peaks_timeout_kills_hung_ffmpeg(tmp_path, monkeypatch):
    wav = tmp_path / "tone.wav"
    _make_wav(wav, "sine=f=440:r=16000:d=1")

    killed = threading.Event()

    class HangingStdout:
        def read(self, _n):
            killed.wait(timeout=2.0)
            return b""

        def close(self):
            pass

    class HangingProcess:
        def __init__(self, *args, **kwargs):
            self.stdout = HangingStdout()
            self._killed = False

        def poll(self):
            return -9 if self._killed else None

        def kill(self):
            self._killed = True
            killed.set()

        def wait(self, timeout=None):
            return -9

    real_popen = subprocess.Popen

    def maybe_hang(cmd, *args, **kwargs):
        if cmd and Path(str(cmd[0])).name == "ffmpeg":
            return HangingProcess()
        return real_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(video_candidate, "SEGMENT_WAVEFORM_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(video_candidate.subprocess, "Popen", maybe_hang)

    with pytest.raises(ProductContractError, match="video_waveform_decode_failed"):
        video_candidate.waveform_peaks(wav, count=4, start_sec=0.0, duration_sec=1.0)
    assert killed.is_set()


def test_edit_waves_dedup_10_calls_and_edit_show_stays_fast(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, concat_ready=True, include_draft=True, include_sources=True)
    bed_wav = env.workspace / "wind_river.wav"
    _make_half_silent_loud_wav(bed_wav, half_sec=3.0)
    attempt_dir = _set_audio_beds(env, [
        {"source": str(bed_wav), "timeline_start_sec": 0.0, "timeline_end_sec": 6.0},
    ])

    started = threading.Event()
    release = threading.Event()
    calls = 0
    calls_lock = threading.Lock()
    real_wp = refine_session.waveform_peaks

    def slow_wp(*args, **kwargs):
        nonlocal calls
        with calls_lock:
            calls += 1
        started.set()
        release.wait(timeout=5.0)
        return real_wp(*args, **kwargs)

    monkeypatch.setattr(refine_session, "waveform_peaks", slow_wp)

    statuses = []
    for _ in range(10):
        st, body = env.call_op("edit.waves", {"projectId": env.project_id})
        assert st == 200, body
        statuses.append(body["data"]["status"])
    assert all(s == "making" for s in statuses), statuses
    assert started.wait(timeout=5.0)

    # While waves are computing, edit.show must stay fast and never decode audio.
    t0 = time.monotonic()
    s_show, b_show = env.call_op("edit.show", {"projectId": env.project_id})
    elapsed = time.monotonic() - t0
    assert s_show == 200, b_show
    assert elapsed < 0.2, f"edit.show took {elapsed:.3f}s while waves making"
    assert b_show["data"]["ambience"] == [{"name": "wind_river.wav", "start": 0.0, "end": 6.0}]

    release.set()
    data = _wait_waves_ready(env)
    assert calls == 1, f"expected 1 decode for 10 concurrent calls, got {calls}"
    assert data["status"] == "ready"
    assert len(data["waves"]) == 1
    w0 = data["waves"][0]
    assert (w0["start"], w0["end"]) == (0.0, 6.0)
    assert len(w0["peaks"]) == 24  # 6s * ~4 bars/sec
    assert max(w0["peaks"][:12]) < 0.05
    assert min(w0["peaks"][12:]) > 0.4

    # Cached in ambience-waves.json beside draft; repeat calls do not recompute.
    cache_path = attempt_dir / "ambience-waves.json"
    assert cache_path.is_file()
    cached_doc = json.loads(cache_path.read_text(encoding="utf-8"))
    assert len(cached_doc["entries"]) == 1

    st_again, body_again = env.call_op("edit.waves", {"projectId": env.project_id})
    assert st_again == 200 and body_again["data"]["status"] == "ready"
    assert calls == 1

    # Simulated restart (clear in-memory _waves_jobs): cache still serves without recompute.
    with refine_session._waves_guard:
        refine_session._waves_jobs.clear()
    st_restart, body_restart = env.call_op("edit.waves", {"projectId": env.project_id})
    assert st_restart == 200 and body_restart["data"]["status"] == "ready"
    assert calls == 1

    # Replacing source file (different size/mtime) triggers recompute.
    _make_wav(bed_wav, "sine=f=880:r=16000:d=6")
    os.utime(bed_wav, None)
    data2 = _wait_waves_ready(env)
    assert data2["status"] == "ready"
    assert calls == 2
    assert min(data2["waves"][0]["peaks"]) > 0.05


def test_edit_waves_missing_then_restored_and_outside_media_root(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, concat_ready=True, include_draft=True, include_sources=True)
    ok_wav = env.workspace / "ok.wav"
    later_wav = env.workspace / "later.wav"
    outside_wav = tmp_path / "outside-media-root" / "secret.wav"
    symlink_wav = env.workspace / "evil-link.wav"
    no_audio_mp4 = env.workspace / "silent_video.mp4"

    _make_wav(ok_wav, "sine=f=440:r=16000:d=3")
    _make_wav(outside_wav, "sine=f=440:r=16000:d=3")
    _make_silent_video(no_audio_mp4, sec=2.0)
    symlink_wav.symlink_to(outside_wav)

    attempt_dir = _set_audio_beds(env, [
        {"source": str(ok_wav), "timeline_start_sec": 0.0, "timeline_end_sec": 3.0},
        {"source": str(later_wav), "timeline_start_sec": 3.0, "timeline_end_sec": 6.0},
        {"source": str(outside_wav), "timeline_start_sec": 6.0, "timeline_end_sec": 9.0},
        {"source": "../outside-media-root/secret.wav", "timeline_start_sec": 9.0, "timeline_end_sec": 12.0},
        {"source": str(symlink_wav), "timeline_start_sec": 12.0, "timeline_end_sec": 15.0},
        {"source": str(no_audio_mp4), "timeline_start_sec": 15.0, "timeline_end_sec": 17.0},
    ])

    decoded_paths: list[str] = []
    real_wp = refine_session.waveform_peaks

    def spy_wp(source, **kwargs):
        decoded_paths.append(str(source))
        return real_wp(source, **kwargs)

    monkeypatch.setattr(refine_session, "waveform_peaks", spy_wp)

    data = _wait_waves_ready(env)
    assert data["status"] == "ready"
    waves = data["waves"]
    assert len(waves) == 6
    assert isinstance(waves[0]["peaks"], list) and len(waves[0]["peaks"]) == 12
    assert waves[1]["peaks"] is None  # missing
    assert waves[2]["peaks"] is None  # outside root absolute
    assert waves[3]["peaks"] is None  # outside root relative
    assert waves[4]["peaks"] is None  # symlink escaping root
    assert waves[5]["peaks"] is None  # video without audio stream

    # Never tried to decode any outside-root or symlink path.
    assert all("secret.wav" not in p and "evil-link.wav" not in p for p in decoded_paths), decoded_paths

    # ambience-waves.json only persisted the successful ok.wav entry.
    cache_path = attempt_dir / "ambience-waves.json"
    cached_doc = json.loads(cache_path.read_text(encoding="utf-8"))
    assert len(cached_doc["entries"]) == 1
    assert all("ok.wav" in k for k in cached_doc["entries"])

    # Restore missing file (drive plugged back in) -> next query fills it in.
    _make_wav(later_wav, "sine=f=520:r=16000:d=3")
    restored = _wait_waves_ready(env)
    assert restored["status"] == "ready"
    assert isinstance(restored["waves"][0]["peaks"], list) and len(restored["waves"][0]["peaks"]) == 12
    assert isinstance(restored["waves"][1]["peaks"], list) and len(restored["waves"][1]["peaks"]) == 12
    assert restored["waves"][2]["peaks"] is None
    assert restored["waves"][3]["peaks"] is None
    assert restored["waves"][4]["peaks"] is None
    assert restored["waves"][5]["peaks"] is None

    # No-audio segment still matches failed_sigs on repeat query -> does not loop into making.
    st_rep, body_rep = env.call_op("edit.waves", {"projectId": env.project_id})
    assert st_rep == 200 and body_rep["data"]["status"] == "ready"

    # Match edit.show ambience start/end 1-to-1.
    s_show, b_show = env.call_op("edit.show", {"projectId": env.project_id})
    assert s_show == 200
    assert [(a["start"], a["end"]) for a in b_show["data"]["ambience"]] == [
        (w["start"], w["end"]) for w in restored["waves"]
    ]


def test_edit_waves_cap_at_400_and_all_unreadable(tmp_path, monkeypatch):
    # 150s bed caps at 400 peaks (~4/sec capped at 400).
    win = refine_session._bed_decode_window({
        "start": 0.0,
        "end": 150.0,
        "bed": {"source": "long.wav", "timeline_start_sec": 0.0, "timeline_end_sec": 150.0},
    })
    assert win is not None
    assert win[2] == 400

    # All segments unreadable returns status=unreadable and does not write cache file.
    env = _build_env(tmp_path, monkeypatch, concat_ready=True, include_draft=True, include_sources=True)
    attempt_dir = _set_audio_beds(env, [
        {"source": str(env.workspace / "does_not_exist.wav"), "timeline_start_sec": 0.0, "timeline_end_sec": 3.0},
    ])
    status, body = env.call_op("edit.waves", {"projectId": env.project_id})
    assert status == 200, body
    assert body["data"]["status"] == "unreadable"
    assert body["data"]["waves"] == [{"start": 0.0, "end": 3.0, "peaks": None}]
    assert not (attempt_dir / "ambience-waves.json").exists()


def test_edit_waves_cache_write_failure_uses_bounded_memory_without_redecode(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, concat_ready=True, include_draft=True, include_sources=True)
    bed_wav = env.workspace / "wind_river.wav"
    _make_half_silent_loud_wav(bed_wav, half_sec=3.0)
    attempt_dir = _set_audio_beds(env, [
        {"source": str(bed_wav), "timeline_start_sec": 0.0, "timeline_end_sec": 6.0},
    ])

    calls = 0
    real_wp = refine_session.waveform_peaks

    def spy_wp(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_wp(*args, **kwargs)

    def fail_write(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(refine_session, "waveform_peaks", spy_wp)
    monkeypatch.setattr(refine_session, "write_json_atomic", fail_write)

    # First query triggers background decode; wait until ready, then query twice more.
    first = _wait_waves_ready(env)
    second_status, second_body = env.call_op("edit.waves", {"projectId": env.project_id})
    third_status, third_body = env.call_op("edit.waves", {"projectId": env.project_id})

    assert not (attempt_dir / "ambience-waves.json").exists()
    assert calls == 1, f"expected single decode even when disk write fails, got {calls}"
    assert first["status"] == "ready"
    assert second_status == 200 and second_body["data"]["status"] == "ready"
    assert third_status == 200 and third_body["data"]["status"] == "ready"
    assert isinstance(second_body["data"]["waves"][0]["peaks"], list) and len(second_body["data"]["waves"][0]["peaks"]) == 24
    assert third_body["data"]["waves"] == second_body["data"]["waves"]

    # Replacing source file recomputes and prunes old memory entry (stays bounded to active draft beds).
    _make_wav(bed_wav, "sine=f=880:r=16000:d=6")
    os.utime(bed_wav, None)
    updated = _wait_waves_ready(env)
    assert updated["status"] == "ready"
    assert calls == 2
    with refine_session._waves_guard:
        job_states = [
            st for k, st in refine_session._waves_jobs.items()
            if str(attempt_dir.resolve()) in k
        ]
    assert len(job_states) == 1
    assert len(job_states[0]["mem_entries"]) == 1


def test_edit_waves_unexpected_worker_error_marks_failed_and_releases_running(tmp_path, monkeypatch):
    env = _build_env(tmp_path, monkeypatch, concat_ready=True, include_draft=True, include_sources=True)
    bed_wav = env.workspace / "boom.wav"
    _make_wav(bed_wav, "sine=f=440:r=16000:d=2")
    _set_audio_beds(env, [
        {"source": str(bed_wav), "timeline_start_sec": 0.0, "timeline_end_sec": 2.0},
    ])

    def boom(*args, **kwargs):
        raise RuntimeError("unexpected decoder bug")

    monkeypatch.setattr(refine_session, "waveform_peaks", boom)

    st1, b1 = env.call_op("edit.waves", {"projectId": env.project_id})
    assert st1 == 200 and b1["data"]["status"] == "making"

    # Wait briefly for worker thread to finish its finally block without hanging in making.
    deadline = time.monotonic() + 5.0
    final_data = None
    while time.monotonic() < deadline:
        st, b = env.call_op("edit.waves", {"projectId": env.project_id})
        assert st == 200
        if b["data"]["status"] != "making":
            final_data = b["data"]
            break
        time.sleep(0.05)
    assert final_data is not None, "worker stayed stuck in making after unexpected exception"
    assert final_data["status"] == "unreadable"
    assert final_data["waves"] == [{"start": 0.0, "end": 2.0, "peaks": None}]



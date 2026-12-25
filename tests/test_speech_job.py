from __future__ import annotations

import fcntl
import hashlib
import io
import json
import math
import multiprocessing
import os
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import wave
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import constants
from media import file_sha256
from pipeline import transcribe_audio as ta


POLICY_DATA = {
    "upload_dir": "test/audio",
    "upload_host": "https://upload.example.test",
    "policy": "stub-policy",
    "signature": "stub-signature",
    "oss_access_key_id": "stub-key-id",
    "x_oss_object_acl": "private",
    "x_oss_forbid_overwrite": "true",
}


def _sample_asr_payload(text: str = "你好世界", duration_ms: int = 1200) -> dict:
    mid = duration_ms // 2
    return {
        "transcripts": [
            {
                "channel_id": 0,
                "text": text,
                "sentences": [
                    {
                        "begin_time": 0,
                        "end_time": duration_ms,
                        "text": text,
                        "words": [
                            {"begin_time": 0, "end_time": mid, "text": text[:2], "punctuation": ""},
                            {"begin_time": mid, "end_time": duration_ms, "text": text[2:], "punctuation": ""},
                        ],
                    }
                ],
            }
        ]
    }


def _sentence_only_payload(text: str = "没有逐字时间", duration_ms: int = 1200) -> dict:
    return {
        "transcripts": [
            {
                "channel_id": 0,
                "text": text,
                "sentences": [
                    {
                        "begin_time": 0,
                        "end_time": duration_ms,
                        "text": text,
                    }
                ],
            }
        ]
    }


def _make_beep_wav(path: Path, duration_sec: float, beep_at_sec: float, *, beep_len_sec: float = 0.08, sample_rate: int = 16000) -> None:
    """Create a 16k mono WAV containing silence plus a clean 1 kHz beep."""
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-nostdin",
        "-f", "lavfi", "-i", f"anullsrc=r={sample_rate}:cl=mono",
        "-f", "lavfi", "-i", f"sine=f=1000:r={sample_rate}:d={beep_len_sec}",
        "-filter_complex",
        f"[1:a]adelay={int(round(beep_at_sec * 1000))}|{int(round(beep_at_sec * 1000))},volume=0.8[b];"
        f"[0:a][b]amix=inputs=2:duration=first:normalize=0[out]",
        "-map", "[out]", "-t", f"{duration_sec:.3f}",
        "-ac", "1", "-ar", str(sample_rate), "-c:a", "pcm_s16le",
        str(path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=60)


def _make_noisy_beep_wav(path: Path, duration_sec: float, beep_at_sec: float, *, sample_rate: int = 16000) -> None:
    """Create audio >20 MB as FLAC while keeping a clean silent window around a beep at beep_at_sec."""
    # First 3s silence + 80ms 1kHz beep at beep_at_sec, then incompressible white noise so FLAC exceeds 20 MiB.
    silence_tail_start = 3.0
    noise_dur = max(1.0, duration_sec - silence_tail_start)
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-nostdin",
        "-f", "lavfi", "-i", f"anullsrc=r={sample_rate}:cl=mono:d={silence_tail_start}",
        "-f", "lavfi", "-i", f"sine=f=1000:r={sample_rate}:d=0.08",
        "-f", "lavfi", "-i", f"anoisesrc=r={sample_rate}:c=white:a=0.8:d={noise_dur}",
        "-filter_complex",
        f"[1:a]adelay={int(round(beep_at_sec * 1000))}|{int(round(beep_at_sec * 1000))},volume=0.8[b];"
        f"[0:a][b]amix=inputs=2:duration=first:normalize=0[head];"
        f"[head][2:a]concat=n=2:v=0:a=1[out]",
        "-map", "[out]",
        "-ac", "1", "-ar", str(sample_rate), "-c:a", "pcm_s16le",
        str(path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=120)


def _detect_beep_ms(audio_path: Path, *, max_search_sec: float = 10.0) -> float:
    """Decode audio to 16k mono PCM and return the first sample crossing amplitude threshold in ms."""
    with tempfile.TemporaryDirectory() as tmp:
        decoded = Path(tmp) / "decoded.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-nostdin", "-i", str(audio_path),
             "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(decoded)],
            check=True, capture_output=True, timeout=60,
        )
        with wave.open(str(decoded), "rb") as wf:
            rate = wf.getframerate()
            # Scan 10ms chunks within [0, max_search_sec] to avoid huge memory usage.
            total_frames = min(wf.getnframes(), int(rate * max_search_sec))
            raw = wf.readframes(total_frames)
    samples = struct.unpack(f"<{len(raw) // 2}h", raw)
    threshold = 3000
    for idx, val in enumerate(samples):
        if abs(val) >= threshold:
            return (idx / rate) * 1000.0
    raise AssertionError(f"beep not found in {audio_path}")


def _make_take(path: Path, no: int = 1, *, start_ms: int | None = None, end_ms: int | None = None, seconds: float = 1.5) -> dict:
    return {
        "no": no,
        "name": path.name,
        "path": str(path),
        "sha256": file_sha256(path),
        "startMs": start_ms,
        "endMs": end_ms,
        "seconds": seconds,
    }


def _file_fake_request(state_file: Path, url: str, *, data=None, headers=None, authenticated=False, timeout=None, json_response=True,
                       fail_submit_mode: str | None = None, fail_poll_mode: str | None = None,
                       poll_event_file: Path | None = None, sentence_only: bool = False):
    """Cross-process fake DashScope transport operating at FunASRFileProvider._request."""
    lock_file = state_file.with_suffix(".lock")
    with lock_file.open("a+") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        if state_file.exists():
            state = json.loads(state_file.read_text(encoding="utf-8"))
        else:
            state = {"submits": 0, "polls": 0, "tasks": {}}

        if "/uploads?action=getPolicy" in url:
            result = {"data": POLICY_DATA}
        elif "upload.example.test" in url:
            result = None
        elif url.endswith("/services/audio/asr/transcription"):
            if fail_submit_mode == "4xx":
                raise ta.TranscriptionError("Fun-ASR HTTP 400", status=400)
            if fail_submit_mode == "5xx":
                state["submits"] += 1
                state_file.write_text(json.dumps(state), encoding="utf-8")
                raise ta.TranscriptionError("Fun-ASR HTTP 502", status=502)
            if fail_submit_mode == "timeout":
                state["submits"] += 1
                state_file.write_text(json.dumps(state), encoding="utf-8")
                raise ta.TranscriptionError("Fun-ASR transport failed")
            state["submits"] += 1
            tid = f"task-{state['submits']}"
            state["tasks"][tid] = {"polls": 0}
            state_file.write_text(json.dumps(state), encoding="utf-8")
            result = {"output": {"task_id": tid}}
        elif "/tasks/" in url:
            tid = url.rsplit("/tasks/", 1)[1]
            state["polls"] += 1
            if poll_event_file is not None:
                poll_event_file.write_text(tid, encoding="utf-8")
            if fail_poll_mode == "404":
                state_file.write_text(json.dumps(state), encoding="utf-8")
                raise ta.TranscriptionError("Fun-ASR HTTP 404", status=404)
            if fail_poll_mode == "unknown_status":
                state_file.write_text(json.dumps(state), encoding="utf-8")
                return {"output": {"task_id": tid, "task_status": "UNKNOWN"}}
            if fail_poll_mode == "failed":
                state_file.write_text(json.dumps(state), encoding="utf-8")
                return {"output": {"task_id": tid, "task_status": "FAILED"}}
            task = state["tasks"].get(tid)
            if task is None:
                state_file.write_text(json.dumps(state), encoding="utf-8")
                raise ta.TranscriptionError("Fun-ASR HTTP 404", status=404)
            task["polls"] += 1
            state_file.write_text(json.dumps(state), encoding="utf-8")
            if fail_poll_mode == "running_forever":
                return {"output": {"task_id": tid, "task_status": "RUNNING"}}
            result = {
                "output": {
                    "task_id": tid,
                    "task_status": "SUCCEEDED",
                    "results": [
                        {
                            "subtask_status": "SUCCEEDED",
                            "transcription_url": f"https://result.example.test/{tid}.json",
                        }
                    ],
                }
            }
        elif "result.example.test/" in url:
            result = _sentence_only_payload() if sentence_only else _sample_asr_payload()
        else:
            raise AssertionError(f"unexpected url: {url}")
        return result


def _batch_worker(takes, sounds, receipts_dir_str, state_file_str, crash_on_idx, ready_event_file_str):
    from creative import speech_job

    os.environ["SPEECH_TO_TEXT_API_KEY"] = "sk-super-secret-kill-test"
    os.environ["SPEECH_TO_TEXT_BASE_URL"] = "https://asr.example.test/api/v1"
    provider = ta.FunASRFileProvider("fun-asr")
    provider.poll_interval = 0.05
    state_file = Path(state_file_str)
    receipts_dir = Path(receipts_dir_str)
    ready_file = Path(ready_event_file_str) if ready_event_file_str else None

    for idx, (take, sound) in enumerate(zip(takes, sounds)):
        is_crash_target = crash_on_idx is not None and idx == crash_on_idx

        def fake_req(url, **kwargs):
            return _file_fake_request(
                state_file,
                url,
                fail_poll_mode="running_forever" if is_crash_target else None,
                poll_event_file=ready_file if is_crash_target else None,
                **kwargs,
            )

        with patch.object(provider, "_request", side_effect=fake_req):
            speech_job.transcribe_take(take, sound, receipts_dir, provider=provider, allowed=True)


def _concurrent_worker(take, sound, receipts_dir_str, state_file_str, start_barrier, out_queue):
    from creative import speech_job

    os.environ["SPEECH_TO_TEXT_API_KEY"] = "sk-super-secret-conc"
    os.environ["SPEECH_TO_TEXT_BASE_URL"] = "https://asr.example.test/api/v1"
    provider = ta.FunASRFileProvider("fun-asr")
    provider.poll_interval = 0.02
    state_file = Path(state_file_str)

    def fake_req(url, **kwargs):
        if url.endswith("/services/audio/asr/transcription"):
            time.sleep(0.15)
        return _file_fake_request(state_file, url, **kwargs)

    start_barrier.wait()
    with patch.object(provider, "_request", side_effect=fake_req):
        doc = speech_job.transcribe_take(take, sound, Path(receipts_dir_str), provider=provider, allowed=True)
    out_queue.put(doc["text"])


def test_single_price_constant():
    assert constants.FUN_ASR_YUAN_PER_SECOND == 0.00022


def test_take_key_identity_and_ranges():
    from creative import speech_job

    sha = "a" * 64
    k_default = speech_job.take_key({"sha256": sha, "startMs": None, "endMs": None})
    k_zero = speech_job.take_key({"sha256": sha, "startMs": 0, "endMs": None})
    assert len(k_default) == 32
    assert k_default == k_zero
    expected = hashlib.sha256(f"{sha}:0:end".encode("utf-8")).hexdigest()[:32]
    assert k_default == expected
    k_sub = speech_job.take_key({"sha256": sha, "startMs": 1000, "endMs": 5000})
    assert k_sub != k_default
    assert k_sub == hashlib.sha256(f"{sha}:1000:5000".encode("utf-8")).hexdigest()[:32]


def test_six_takes_kill9_on_third_resumes_with_six_submits(tmp_path):
    from creative import speech_job

    receipts_dir = tmp_path / "receipts"
    sounds_dir = tmp_path / "sounds"
    state_file = tmp_path / "fake_state.json"
    ready_file = tmp_path / "poll_started"

    takes, sounds = [], []
    for i in range(6):
        wav = tmp_path / f"take_{i + 1}.wav"
        _make_beep_wav(wav, 1.4, 0.2 + i * 0.05)
        take = _make_take(wav, no=i + 1, seconds=1.4)
        takes.append(take)
        sounds.append(speech_job.prepare_sound(take, sounds_dir))

    ctx = multiprocessing.get_context("spawn")
    proc = ctx.Process(
        target=_batch_worker,
        args=(takes, sounds, str(receipts_dir), str(state_file), 2, str(ready_file)),
    )
    proc.start()
    deadline = time.monotonic() + 20
    while not ready_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert ready_file.exists(), "worker did not reach polling on take 3"
    os.kill(proc.pid, signal.SIGKILL)
    proc.join(timeout=10)
    assert proc.exitcode == -signal.SIGKILL

    # Take 3 receipt must already be persisted as submitted with taskId before kill -9.
    r3 = speech_job.read_receipt(receipts_dir, speech_job.take_key(takes[2]))
    assert r3 is not None
    assert r3["state"] == "submitted"
    assert r3["taskId"] == "task-3"

    # Restart and finish all 6 takes.
    proc2 = ctx.Process(
        target=_batch_worker,
        args=(takes, sounds, str(receipts_dir), str(state_file), None, None),
    )
    proc2.start()
    proc2.join(timeout=30)
    assert proc2.exitcode == 0

    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["submits"] == 6
    for take in takes:
        rec = speech_job.read_receipt(receipts_dir, speech_job.take_key(take))
        assert rec["state"] == "done"
        rec_path = receipts_dir / f"{speech_job.take_key(take)}.json"
        tx_path = receipts_dir / f"{speech_job.take_key(take)}.transcript.json"
        assert (rec_path.stat().st_mode & 0o777) == 0o600
        assert (tx_path.stat().st_mode & 0o777) == 0o600


def test_submit_unknown_blocks_retry_until_ack_double(tmp_path):
    from creative import speech_job

    receipts_dir = tmp_path / "receipts"
    sounds_dir = tmp_path / "sounds"
    state_file = tmp_path / "fake_state.json"

    takes, sounds = [], []
    for i in range(3):
        wav = tmp_path / f"take_{i + 1}.wav"
        _make_beep_wav(wav, 1.3, 0.2 + i * 0.1)
        take = _make_take(wav, no=i + 1, seconds=1.3)
        takes.append(take)
        sounds.append(speech_job.prepare_sound(take, sounds_dir))

    with patch.dict(os.environ, {"SPEECH_TO_TEXT_API_KEY": "sk-test-unknown", "SPEECH_TO_TEXT_BASE_URL": "https://asr.example.test/api/v1"}):
        provider = ta.FunASRFileProvider("fun-asr")
        provider.poll_interval = 0.01

        def req_ok(url, **kwargs):
            return _file_fake_request(state_file, url, **kwargs)

        def req_timeout(url, **kwargs):
            return _file_fake_request(state_file, url, fail_submit_mode="timeout", **kwargs)

        with patch.object(provider, "_request", side_effect=req_ok):
            speech_job.transcribe_take(takes[0], sounds[0], receipts_dir, provider=provider, allowed=True)
            speech_job.transcribe_take(takes[1], sounds[1], receipts_dir, provider=provider, allowed=True)

        with patch.object(provider, "_request", side_effect=req_timeout):
            with pytest.raises(speech_job.SpeechJobError) as exc_info:
                speech_job.transcribe_take(takes[2], sounds[2], receipts_dir, provider=provider, allowed=True)
            assert exc_info.value.code == "charge_unknown"

        r3 = speech_job.read_receipt(receipts_dir, speech_job.take_key(takes[2]))
        assert r3["state"] == "unknown"
        submits_after_drop = json.loads(state_file.read_text(encoding="utf-8"))["submits"]
        assert submits_after_drop == 3

        # Retry without ack_double: refused, submit count unchanged.
        with patch.object(provider, "_request", side_effect=req_ok):
            with pytest.raises(speech_job.SpeechJobError) as exc_info:
                speech_job.transcribe_take(takes[2], sounds[2], receipts_dir, provider=provider, allowed=True)
            assert exc_info.value.code == "charge_unknown"
            assert json.loads(state_file.read_text(encoding="utf-8"))["submits"] == 3

            # Retry with ack_double=True: submits exactly once more.
            doc = speech_job.transcribe_take(
                takes[2], sounds[2], receipts_dir, provider=provider, allowed=True, ack_double=True
            )
            assert doc["text"] == "你好世界"
            assert json.loads(state_file.read_text(encoding="utf-8"))["submits"] == 4


def test_submit_rejected_5xx_and_task_gone_and_submitting_crash(tmp_path):
    from creative import speech_job

    receipts_dir = tmp_path / "receipts"
    sounds_dir = tmp_path / "sounds"
    state_file = tmp_path / "fake_state.json"

    wav1 = tmp_path / "a.wav"
    wav2 = tmp_path / "b.wav"
    wav3 = tmp_path / "c.wav"
    wav4 = tmp_path / "d.wav"
    for idx, w in enumerate((wav1, wav2, wav3, wav4)):
        _make_beep_wav(w, 1.3, 0.2 + idx * 0.1)
    t1, t2, t3, t4 = (_make_take(w, i + 1, seconds=1.3) for i, w in enumerate((wav1, wav2, wav3, wav4)))
    s1, s2, s3, s4 = (speech_job.prepare_sound(t, sounds_dir) for t in (t1, t2, t3, t4))

    with patch.dict(os.environ, {"SPEECH_TO_TEXT_API_KEY": "sk-test-errors", "SPEECH_TO_TEXT_BASE_URL": "https://asr.example.test/api/v1"}):
        provider = ta.FunASRFileProvider("fun-asr")
        provider.poll_interval = 0.01

        # 4xx -> submit_rejected -> receipt state failed (no charge), retry succeeds without ack_double.
        with patch.object(provider, "_request", side_effect=lambda u, **kw: _file_fake_request(state_file, u, fail_submit_mode="4xx", **kw)):
            with pytest.raises(speech_job.SpeechJobError) as exc:
                speech_job.transcribe_take(t1, s1, receipts_dir, provider=provider, allowed=True)
            assert exc.value.code == "transcribe_failed"
        assert speech_job.read_receipt(receipts_dir, speech_job.take_key(t1))["state"] == "failed"
        with patch.object(provider, "_request", side_effect=lambda u, **kw: _file_fake_request(state_file, u, **kw)):
            speech_job.transcribe_take(t1, s1, receipts_dir, provider=provider, allowed=True)
        assert speech_job.read_receipt(receipts_dir, speech_job.take_key(t1))["state"] == "done"

        # 5xx -> submit_unknown -> receipt state unknown.
        with patch.object(provider, "_request", side_effect=lambda u, **kw: _file_fake_request(state_file, u, fail_submit_mode="5xx", **kw)):
            with pytest.raises(speech_job.SpeechJobError) as exc:
                speech_job.transcribe_take(t2, s2, receipts_dir, provider=provider, allowed=True)
            assert exc.value.code == "charge_unknown"
        assert speech_job.read_receipt(receipts_dir, speech_job.take_key(t2))["state"] == "unknown"

        # task_gone (404 on poll) -> receipt moves from submitted to unknown.
        def submit_ok_poll_404(u, **kw):
            return _file_fake_request(state_file, u, fail_poll_mode="404", **kw)

        with patch.object(provider, "_request", side_effect=submit_ok_poll_404):
            with pytest.raises(speech_job.SpeechJobError) as exc:
                speech_job.transcribe_take(t3, s3, receipts_dir, provider=provider, allowed=True)
            assert exc.value.code == "charge_unknown"
        assert speech_job.read_receipt(receipts_dir, speech_job.take_key(t3))["state"] == "unknown"

        # Found `submitting` on lock acquisition -> converted to unknown, refused without ack_double.
        k4 = speech_job.take_key(t4)
        (receipts_dir / f"{k4}.json").write_text(
            json.dumps({
                "schema": 1, "key": k4, "sha256": t4["sha256"], "startMs": None, "endMs": None,
                "model": "fun-asr", "state": "submitting", "taskId": None, "seconds": 1.3,
                "cost": 0.01, "submittedAt": "2026-12-25T00:00:00Z", "doneAt": None, "error": None,
            }),
            encoding="utf-8",
        )
        with patch.object(provider, "_request", side_effect=lambda u, **kw: _file_fake_request(state_file, u, **kw)):
            with pytest.raises(speech_job.SpeechJobError) as exc:
                speech_job.transcribe_take(t4, s4, receipts_dir, provider=provider, allowed=True)
            assert exc.value.code == "charge_unknown"
        assert speech_job.read_receipt(receipts_dir, k4)["state"] == "unknown"


def test_rename_reuse_and_two_processes_concurrent_submit_once(tmp_path):
    from creative import speech_job

    receipts_dir = tmp_path / "receipts"
    sounds_dir = tmp_path / "sounds"
    state_file = tmp_path / "fake_state.json"

    orig = tmp_path / "proj_a" / "first_name.wav"
    orig.parent.mkdir(parents=True)
    _make_beep_wav(orig, 1.3, 0.25)
    t_orig = _make_take(orig, seconds=1.3)
    s_orig = speech_job.prepare_sound(t_orig, sounds_dir)

    # Concurrent two processes on same take -> submit exactly once.
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    q = ctx.Queue()
    p1 = ctx.Process(target=_concurrent_worker, args=(t_orig, s_orig, str(receipts_dir), str(state_file), barrier, q))
    p2 = ctx.Process(target=_concurrent_worker, args=(t_orig, s_orig, str(receipts_dir), str(state_file), barrier, q))
    p1.start()
    p2.start()
    p1.join(timeout=20)
    p2.join(timeout=20)
    assert p1.exitcode == 0 and p2.exitcode == 0
    assert q.get() == "你好世界"
    assert q.get() == "你好世界"
    assert json.loads(state_file.read_text(encoding="utf-8"))["submits"] == 1

    # Same content renamed and moved to another project -> 0 new submits.
    renamed = tmp_path / "proj_b" / "different_name.wav"
    renamed.parent.mkdir(parents=True)
    renamed.write_bytes(orig.read_bytes())
    t_renamed = _make_take(renamed, seconds=1.3)
    s_renamed = speech_job.prepare_sound(t_renamed, sounds_dir)

    with patch.dict(os.environ, {"SPEECH_TO_TEXT_API_KEY": "sk-test-reuse", "SPEECH_TO_TEXT_BASE_URL": "https://asr.example.test/api/v1"}):
        provider = ta.FunASRFileProvider("fun-asr")
        with patch.object(provider, "_request", side_effect=lambda u, **kw: _file_fake_request(state_file, u, **kw)):
            doc = speech_job.transcribe_take(t_renamed, s_renamed, receipts_dir, provider=provider, allowed=False)
    assert doc["text"] == "你好世界"
    assert json.loads(state_file.read_text(encoding="utf-8"))["submits"] == 1


def test_prepare_sound_three_codecs_beep_alignment_and_range_clamp(tmp_path):
    from creative import speech_job

    out_dir = tmp_path / "sounds"

    # 1) WAV (<= 10 minutes)
    wav_src = tmp_path / "short.wav"
    _make_beep_wav(wav_src, duration_sec=4.0, beep_at_sec=1.5)
    t_wav = _make_take(wav_src, start_ms=1000, end_ms=3000, seconds=2.0)
    s_wav = speech_job.prepare_sound(t_wav, out_dir)
    assert s_wav["codec"] == "wav"
    assert s_wav["path"].endswith(".wav")
    assert s_wav["bytes"] <= 20 * 1024 * 1024
    # Beep was at 1.5s in source, range starts at 1.0s => expected 500ms in clip.
    assert abs(_detect_beep_ms(Path(s_wav["path"])) - 500.0) <= 10.0

    # 2) FLAC (> 10 minutes, fits within 20 MB)
    flac_src = tmp_path / "long_quiet.wav"
    _make_beep_wav(flac_src, duration_sec=605.0, beep_at_sec=1.2)
    t_flac = _make_take(flac_src, seconds=605.0)
    s_flac = speech_job.prepare_sound(t_flac, out_dir)
    assert s_flac["codec"] == "flac"
    assert s_flac["path"].endswith(".flac")
    assert s_flac["bytes"] <= 20 * 1024 * 1024
    assert abs(_detect_beep_ms(Path(s_flac["path"])) - 1200.0) <= 10.0

    # 3) Opus (> 10 minutes, FLAC > 20 MB => fallback to 32k Opus)
    opus_src = tmp_path / "long_noisy.wav"
    _make_noisy_beep_wav(opus_src, duration_sec=700.0, beep_at_sec=1.0)
    t_opus = _make_take(opus_src, seconds=700.0)
    s_opus = speech_job.prepare_sound(t_opus, out_dir)
    assert s_opus["codec"] == "opus"
    assert s_opus["path"].endswith(".ogg")
    assert s_opus["bytes"] <= 20 * 1024 * 1024
    assert abs(_detect_beep_ms(Path(s_opus["path"])) - 1000.0) <= 10.0

    # Word timestamps shifted back to original file seconds and clamped within [startMs, endMs].
    receipts_dir = tmp_path / "receipts"
    state_file = tmp_path / "fake_state.json"
    with patch.dict(os.environ, {"SPEECH_TO_TEXT_API_KEY": "sk-test-range", "SPEECH_TO_TEXT_BASE_URL": "https://asr.example.test/api/v1"}):
        provider = ta.FunASRFileProvider("fun-asr")
        provider.poll_interval = 0.01

        def req_range(url, **kw):
            if "result.example.test/" in url:
                # End exceeds 2000ms by 18ms (simulating codec padding).
                return _sample_asr_payload("你好世界", duration_ms=2018)
            return _file_fake_request(state_file, url, **kw)

        with patch.object(provider, "_request", side_effect=req_range):
            doc = speech_job.transcribe_take(t_wav, s_wav, receipts_dir, provider=provider, allowed=True)
    assert doc["words"]
    assert all(1.0 <= w["start"] < w["end"] <= 3.0 for w in doc["words"])
    assert doc["segments"][0]["start_sec"] >= 1.0
    assert doc["segments"][-1]["end_sec"] <= 3.0


def test_prepare_sound_errors_and_take_too_long(tmp_path):
    from creative import speech_job

    out_dir = tmp_path / "sounds"

    # source_missing
    with pytest.raises(speech_job.SpeechJobError) as exc:
        speech_job.prepare_sound({"path": str(tmp_path / "missing.wav"), "sha256": "0" * 64}, out_dir)
    assert exc.value.code == "source_missing"

    # source_changed
    src = tmp_path / "ok.wav"
    _make_beep_wav(src, 1.0, 0.2)
    with pytest.raises(speech_job.SpeechJobError) as exc:
        speech_job.prepare_sound({"path": str(src), "sha256": "f" * 64}, out_dir)
    assert exc.value.code == "source_changed"

    # audio_missing (video only)
    vid = tmp_path / "silent_video.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=1", "-c:v", "libx264", str(vid)],
        check=True, capture_output=True, timeout=60,
    )
    with pytest.raises(speech_job.SpeechJobError) as exc:
        speech_job.prepare_sound(_make_take(vid, seconds=1.0), out_dir)
    assert exc.value.code == "audio_missing"

    # take_too_long (> 80 minutes)
    long_ogg = tmp_path / "too_long.ogg"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "4801",
         "-c:a", "libopus", "-b:a", "8k", str(long_ogg)],
        check=True, capture_output=True, timeout=60,
    )
    with pytest.raises(speech_job.SpeechJobError) as exc:
        speech_job.prepare_sound(_make_take(long_ogg, seconds=4801.0), out_dir)
    assert exc.value.code == "take_too_long"


def test_quote_and_corrupted_receipt(tmp_path):
    from creative import speech_job

    receipts_dir = tmp_path / "receipts"
    receipts_dir.mkdir()
    takes = [
        {"sha256": "1" * 64, "startMs": None, "endMs": None, "seconds": 60.0},
        {"sha256": "2" * 64, "startMs": None, "endMs": None, "seconds": 52.0},
    ]
    q = speech_job.quote(takes, receipts_dir)
    assert q["takes"] == 2
    assert q["seconds"] == 112.0
    assert q["minutes"] == 2
    assert q["cap"] == 0.03
    assert q["unknown"] == []
    assert len(q["keys"]) == 2

    # Mark both done -> 0 takes.
    for t in takes:
        k = speech_job.take_key(t)
        (receipts_dir / f"{k}.json").write_text(
            json.dumps({
                "schema": 1, "key": k, "sha256": t["sha256"], "startMs": None, "endMs": None,
                "model": "fun-asr", "state": "done", "taskId": f"t-{k[:4]}", "seconds": t["seconds"],
                "cost": 0.02, "submittedAt": "2026-12-25T00:00:00Z", "doneAt": "2026-12-25T00:00:01Z", "error": None,
            }),
            encoding="utf-8",
        )
    q_done = speech_job.quote(takes, receipts_dir)
    assert q_done["takes"] == 0
    assert q_done["seconds"] == 0.0
    assert q_done["minutes"] == 0
    assert q_done["cap"] == 0.0
    assert q_done["keys"] == []

    # Corrupt one byte in the first receipt -> quote and transcribe_take raise receipt_unreadable without resubmitting.
    k0 = speech_job.take_key(takes[0])
    p0 = receipts_dir / f"{k0}.json"
    raw = p0.read_bytes()
    p0.write_bytes(b"X" + raw[1:])

    with pytest.raises(speech_job.SpeechJobError) as exc:
        speech_job.quote(takes, receipts_dir)
    assert exc.value.code == "receipt_unreadable"

    wav = tmp_path / "dummy.wav"
    _make_beep_wav(wav, 1.0, 0.2)
    take_bad = {**takes[0], "path": str(wav)}
    sound_bad = {"path": str(wav), "seconds": 1.0, "bytes": wav.stat().st_size, "codec": "wav"}
    state_file = tmp_path / "fake_state.json"
    with patch.dict(os.environ, {"SPEECH_TO_TEXT_API_KEY": "sk-test-corrupt"}):
        provider = ta.FunASRFileProvider("fun-asr")
        with patch.object(provider, "_request", side_effect=lambda u, **kw: _file_fake_request(state_file, u, **kw)):
            with pytest.raises(speech_job.SpeechJobError) as exc:
                speech_job.transcribe_take(take_bad, sound_bad, receipts_dir, provider=provider, allowed=True)
            assert exc.value.code == "receipt_unreadable"
    assert not state_file.exists()


def test_quote_rejects_unreadable_or_zero_billable_duration_but_skips_done_and_submitted(tmp_path):
    from creative import speech_job

    receipts_dir = tmp_path / "receipts"
    receipts_dir.mkdir()
    t1 = {"no": 1, "sha256": "a" * 64, "startMs": None, "endMs": None, "seconds": 60.0}
    t2_none = {"no": 2, "sha256": "b" * 64, "startMs": None, "endMs": None, "seconds": None}
    t2_zero = {"no": 2, "sha256": "b" * 64, "startMs": None, "endMs": None, "seconds": 0.0}
    t2_zero_with_range = {"no": 2, "sha256": "b" * 64, "startMs": 0, "endMs": 5000, "seconds": 0}

    for bad in (t2_none, t2_zero, t2_zero_with_range):
        with pytest.raises(speech_job.SpeechJobError) as exc:
            speech_job.quote([t1, bad], receipts_dir)
        assert exc.value.code == "duration_unreadable"
        assert exc.value.take_no == 2

    # Done or submitted takes with missing/zero duration must NOT block quoting other takes.
    for state in ("done", "submitted"):
        k2 = speech_job.take_key(t2_none)
        (receipts_dir / f"{k2}.json").write_text(
            json.dumps({
                "schema": 1, "key": k2, "sha256": t2_none["sha256"], "startMs": None, "endMs": None,
                "model": "fun-asr", "state": state, "taskId": f"t-{state}", "seconds": 1.0,
                "cost": 0.0, "submittedAt": "2026-12-25T00:00:00Z",
                "doneAt": "2026-12-25T00:00:01Z" if state == "done" else None, "error": None,
            }),
            encoding="utf-8",
        )
        q = speech_job.quote([t1, t2_none], receipts_dir)
        assert q["takes"] == 1
        assert q["seconds"] == 60.0
        assert q["minutes"] == 1


def test_should_stop_and_not_approved_and_word_timing_missing(tmp_path):
    from creative import speech_job

    receipts_dir = tmp_path / "receipts"
    sounds_dir = tmp_path / "sounds"
    state_file = tmp_path / "fake_state.json"
    wav1, wav2, wav3 = tmp_path / "s1.wav", tmp_path / "s2.wav", tmp_path / "s3.wav"
    for idx, w in enumerate((wav1, wav2, wav3)):
        _make_beep_wav(w, 1.2, 0.2 + idx * 0.1)
    t1, t2, t3 = (_make_take(w, i + 1, seconds=1.2) for i, w in enumerate((wav1, wav2, wav3)))
    s1, s2, s3 = (speech_job.prepare_sound(t, sounds_dir) for t in (t1, t2, t3))

    with patch.dict(os.environ, {"SPEECH_TO_TEXT_API_KEY": "sk-test-stop"}):
        provider = ta.FunASRFileProvider("fun-asr")
        provider.poll_interval = 0.01

        # allowed=False before submit -> not_approved, 0 submits.
        with patch.object(provider, "_request", side_effect=lambda u, **kw: _file_fake_request(state_file, u, **kw)):
            with pytest.raises(speech_job.SpeechJobError) as exc:
                speech_job.transcribe_take(t1, s1, receipts_dir, provider=provider, allowed=False)
            assert exc.value.code == "not_approved"
        assert not state_file.exists()

        # should_stop=True before submit -> stopped, 0 submits.
        with patch.object(provider, "_request", side_effect=lambda u, **kw: _file_fake_request(state_file, u, **kw)):
            with pytest.raises(speech_job.SpeechJobError) as exc:
                speech_job.transcribe_take(t1, s1, receipts_dir, provider=provider, allowed=True, should_stop=lambda: True)
            assert exc.value.code == "stopped"
        assert not state_file.exists()

        # should_stop becomes True while polling -> stopped, receipt stays submitted.
        stop_flag = {"now": False}

        def poll_then_stop(url, **kw):
            if "/tasks/" in url:
                stop_flag["now"] = True
                return _file_fake_request(state_file, url, fail_poll_mode="running_forever", **kw)
            return _file_fake_request(state_file, url, **kw)

        with patch.object(provider, "_request", side_effect=poll_then_stop):
            with pytest.raises(speech_job.SpeechJobError) as exc:
                speech_job.transcribe_take(t2, s2, receipts_dir, provider=provider, allowed=True, should_stop=lambda: stop_flag["now"])
            assert exc.value.code == "stopped"
        assert speech_job.read_receipt(receipts_dir, speech_job.take_key(t2))["state"] == "submitted"

        # word_timing_missing -> raises word_timing_missing, receipt becomes failed with cost preserved.
        with patch.object(provider, "_request", side_effect=lambda u, **kw: _file_fake_request(state_file, u, sentence_only=True, **kw)):
            with pytest.raises(speech_job.SpeechJobError) as exc:
                speech_job.transcribe_take(t3, s3, receipts_dir, provider=provider, allowed=True)
            assert exc.value.code == "word_timing_missing"
        r3 = speech_job.read_receipt(receipts_dir, speech_job.take_key(t3))
        assert r3["state"] == "failed"
        assert r3["error"] == "word_timing_missing"
        assert r3["cost"] > 0


def test_secret_loaded_from_env_file_only_ignores_model_and_never_leaks(tmp_path, caplog):
    from creative import speech_job

    secret = "sk-only-in-env-file-987654321"
    fake_home = tmp_path / "home"
    env_dir = fake_home / ".config" / "harness"
    env_dir.mkdir(parents=True)
    env_file = env_dir / "speech-to-text.env"
    env_file.write_text(
        f'SPEECH_TO_TEXT_API_KEY="{secret}"\n'
        "SPEECH_TO_TEXT_BASE_URL=https://custom-asr.example.test/api/v1\n"
        "SPEECH_TO_TEXT_MODEL=qwen3-asr-flash\n"
        "MODEL=wrong-model\n",
        encoding="utf-8",
    )

    clean_env = {k: v for k, v in os.environ.items() if k not in ("SPEECH_TO_TEXT_API_KEY", "DASHSCOPE_API_KEY", "SPEECH_TO_TEXT_BASE_URL")}
    with patch.dict(os.environ, clean_env, clear=True), patch.object(Path, "home", return_value=fake_home):
        provider = ta.FunASRFileProvider("fun-asr")
        assert provider.api_key == secret
        assert provider.api_root == "https://custom-asr.example.test/api/v1"
        assert provider.model == "fun-asr"

        # Verify model sent in submit body is fun-asr and secret never leaks in receipt/logs/errors.
        receipts_dir = tmp_path / "receipts"
        sounds_dir = tmp_path / "sounds"
        wav = tmp_path / "secret.wav"
        _make_beep_wav(wav, 1.2, 0.2)
        take = _make_take(wav, seconds=1.2)
        sound = speech_job.prepare_sound(take, sounds_dir)
        seen_bodies = []

        def fake_err(url, data=None, **kw):
            if url.endswith("/services/audio/asr/transcription"):
                seen_bodies.append(json.loads(data))
                raise ta.TranscriptionError(f"boom {secret}", status=500)
            return _file_fake_request(tmp_path / "fake_state.json", url, data=data, **kw)

        with patch.object(provider, "_request", side_effect=fake_err):
            with pytest.raises(speech_job.SpeechJobError) as exc:
                speech_job.transcribe_take(take, sound, receipts_dir, provider=provider, allowed=True)
        assert secret not in str(exc.value)
        assert secret not in caplog.text
        assert seen_bodies[0]["model"] == "fun-asr"
        for p in receipts_dir.glob("*"):
            if p.is_file():
                assert secret not in p.read_text(encoding="utf-8", errors="ignore")


def test_missing_key_raises_key_missing_code(tmp_path):
    fake_home = tmp_path / "empty_home"
    fake_home.mkdir()
    clean_env = {k: v for k, v in os.environ.items() if k not in ("SPEECH_TO_TEXT_API_KEY", "DASHSCOPE_API_KEY", "SPEECH_TO_TEXT_BASE_URL")}
    with patch.dict(os.environ, clean_env, clear=True), patch.object(Path, "home", return_value=fake_home):
        with pytest.raises(ta.TranscriptionError) as exc:
            ta.FunASRFileProvider("fun-asr")
        assert exc.value.code == "key_missing"


def test_funasr_request_preserves_http_status_code():
    with patch.dict(os.environ, {"SPEECH_TO_TEXT_API_KEY": "sk-http-test", "SPEECH_TO_TEXT_BASE_URL": "https://asr.example.test/api/v1"}):
        provider = ta.FunASRFileProvider("fun-asr")
        err = urllib.error.HTTPError("https://asr.example.test/api/v1/tasks/t1", 404, "Not Found", hdrs=None, fp=io.BytesIO(b"nope"))
        with patch.object(ta.urllib.request, "urlopen", side_effect=err):
            with pytest.raises(ta.TranscriptionError) as exc:
                provider._request("https://asr.example.test/api/v1/tasks/t1", authenticated=True)
        assert exc.value.status == 404


def test_funasr_submit_and_fetch_error_codes(tmp_path):
    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"fake-audio-bytes")
    with patch.dict(os.environ, {"SPEECH_TO_TEXT_API_KEY": "sk-split-test", "SPEECH_TO_TEXT_BASE_URL": "https://asr.example.test/api/v1"}):
        provider = ta.FunASRFileProvider("fun-asr")
        provider.poll_interval = 0.01

        # Policy failure -> submit_rejected
        with patch.object(provider, "_request", side_effect=ta.TranscriptionError("HTTP 500", status=500)):
            with pytest.raises(ta.TranscriptionError) as exc:
                provider.submit(audio)
            assert exc.value.code == "submit_rejected"

        # Upload failure -> submit_rejected
        with patch.object(provider, "_request", side_effect=[{"data": POLICY_DATA}, ta.TranscriptionError("HTTP 503", status=503)]):
            with pytest.raises(ta.TranscriptionError) as exc:
                provider.submit(audio)
            assert exc.value.code == "submit_rejected"

        # Submit 4xx -> submit_rejected
        with patch.object(provider, "_request", side_effect=[{"data": POLICY_DATA}, None, ta.TranscriptionError("HTTP 400", status=400)]):
            with pytest.raises(ta.TranscriptionError) as exc:
                provider.submit(audio)
            assert exc.value.code == "submit_rejected"

        # Submit 5xx -> submit_unknown
        with patch.object(provider, "_request", side_effect=[{"data": POLICY_DATA}, None, ta.TranscriptionError("HTTP 502", status=502)]):
            with pytest.raises(ta.TranscriptionError) as exc:
                provider.submit(audio)
            assert exc.value.code == "submit_unknown"

        # Poll 404 -> task_gone
        with patch.object(provider, "_request", side_effect=ta.TranscriptionError("HTTP 404", status=404)):
            with pytest.raises(ta.TranscriptionError) as exc:
                provider.fetch("task-missing")
            assert exc.value.code == "task_gone"


def test_task_failed_and_subtask_failed_flip_receipt_to_failed_and_requote(tmp_path):
    from creative import speech_job

    receipts_dir = tmp_path / "receipts"
    sounds_dir = tmp_path / "sounds"
    state_file = tmp_path / "fake_state.json"

    for idx, mode in enumerate(("task_failed", "subtask_failed")):
        wav = tmp_path / f"fail_{idx}.wav"
        _make_beep_wav(wav, 1.3, 0.2 + idx * 0.1)
        take = _make_take(wav, no=idx + 1, seconds=1.3)
        sound = speech_job.prepare_sound(take, sounds_dir)
        sub_state = tmp_path / f"state_{idx}.json"

        with patch.dict(os.environ, {"SPEECH_TO_TEXT_API_KEY": "sk-r2-failed", "SPEECH_TO_TEXT_BASE_URL": "https://asr.example.test/api/v1"}):
            provider = ta.FunASRFileProvider("fun-asr")
            provider.poll_interval = 0.001

            def req_fail(url, **kw):
                if "/tasks/" in url:
                    if mode == "task_failed":
                        return {"output": {"task_id": url.rsplit("/", 1)[1], "task_status": "FAILED"}}
                    return {
                        "output": {
                            "task_id": url.rsplit("/", 1)[1],
                            "task_status": "SUCCEEDED",
                            "results": [{"subtask_status": "FAILED", "code": "INTERNAL_ERROR"}],
                        }
                    }
                return _file_fake_request(sub_state, url, **kw)

            with patch.object(provider, "_request", side_effect=req_fail):
                with pytest.raises(speech_job.SpeechJobError) as exc:
                    speech_job.transcribe_take(take, sound, receipts_dir, provider=provider, allowed=True)
                assert exc.value.code == "transcribe_failed"

            rec = speech_job.read_receipt(receipts_dir, speech_job.take_key(take))
            assert rec["state"] == "failed"
            assert rec["error"] == "task_failed"
            assert rec["cost"] > 0

            # Quote must include the failed take for re-approval.
            q = speech_job.quote([take], receipts_dir)
            assert q["takes"] == 1
            assert q["keys"] == [speech_job.take_key(take)]
            assert q["unknown"] == []

            # Without re-approval, do not resubmit.
            with patch.object(provider, "_request", side_effect=lambda u, **kw: _file_fake_request(sub_state, u, **kw)):
                with pytest.raises(speech_job.SpeechJobError) as exc:
                    speech_job.transcribe_take(take, sound, receipts_dir, provider=provider, allowed=False)
                assert exc.value.code == "not_approved"
                assert json.loads(sub_state.read_text(encoding="utf-8"))["submits"] == 1

                # With re-approval, resubmit and complete (total 2 submits).
                doc = speech_job.transcribe_take(take, sound, receipts_dir, provider=provider, allowed=True)
                assert doc["text"] == "你好世界"
            assert json.loads(sub_state.read_text(encoding="utf-8"))["submits"] == 2
            assert speech_job.read_receipt(receipts_dir, speech_job.take_key(take))["state"] == "done"


def test_task_timeout_stays_submitted_and_resumes_with_one_submit(tmp_path):
    from creative import speech_job

    receipts_dir = tmp_path / "receipts"
    sounds_dir = tmp_path / "sounds"
    state_file = tmp_path / "fake_state.json"
    wav = tmp_path / "slow.wav"
    _make_beep_wav(wav, 1.3, 0.3)
    take = _make_take(wav, seconds=1.3)
    sound = speech_job.prepare_sound(take, sounds_dir)

    with patch.dict(os.environ, {"SPEECH_TO_TEXT_API_KEY": "sk-r2-timeout", "SPEECH_TO_TEXT_BASE_URL": "https://asr.example.test/api/v1"}):
        provider = ta.FunASRFileProvider("fun-asr")
        provider.poll_interval = 0.005
        provider.max_wait = 0.02

        with patch.object(provider, "_request", side_effect=lambda u, **kw: _file_fake_request(state_file, u, fail_poll_mode="running_forever", **kw)):
            with pytest.raises(speech_job.SpeechJobError) as exc:
                speech_job.transcribe_take(take, sound, receipts_dir, provider=provider, allowed=True)
            assert exc.value.code == "still_running"

        rec = speech_job.read_receipt(receipts_dir, speech_job.take_key(take))
        assert rec["state"] == "submitted"
        assert rec["error"] == "task_timeout"
        assert rec["taskId"] == "task-1"
        assert json.loads(state_file.read_text(encoding="utf-8"))["submits"] == 1

        # Resume later (even with allowed=False) polls the same task; total submits stays 1.
        provider.max_wait = 5.0
        with patch.object(provider, "_request", side_effect=lambda u, **kw: _file_fake_request(state_file, u, **kw)):
            doc = speech_job.transcribe_take(take, sound, receipts_dir, provider=provider, allowed=False)
        assert doc["text"] == "你好世界"
        assert json.loads(state_file.read_text(encoding="utf-8"))["submits"] == 1
        assert speech_job.read_receipt(receipts_dir, speech_job.take_key(take))["state"] == "done"


def test_transient_poll_and_result_fetch_errors_retry_six_then_still_running(tmp_path):
    from creative import speech_job

    receipts_dir = tmp_path / "receipts"
    sounds_dir = tmp_path / "sounds"

    # Case A: poll fails 6 times in a row -> poll_failed / still_running, stays submitted; later resumes (1 submit).
    wav_a = tmp_path / "poll_6.wav"
    _make_beep_wav(wav_a, 1.3, 0.21)
    take_a = _make_take(wav_a, seconds=1.3)
    sound_a = speech_job.prepare_sound(take_a, sounds_dir)
    state_a = tmp_path / "state_a.json"

    with patch.dict(os.environ, {"SPEECH_TO_TEXT_API_KEY": "sk-r2-poll", "SPEECH_TO_TEXT_BASE_URL": "https://asr.example.test/api/v1"}):
        provider = ta.FunASRFileProvider("fun-asr")
        provider.poll_interval = 0.001
        poll_errs = [
            ta.TranscriptionError("HTTP 502", status=502),
            ta.TranscriptionError("transport timeout"),
            ta.TranscriptionError("HTTP 503", status=503),
            TimeoutError("read timed out"),
            ta.TranscriptionError("HTTP 500", status=500),
            ta.TranscriptionError("HTTP 504", status=504),
        ]
        poll_calls = {"n": 0}

        def req_poll_6(url, **kw):
            if "/tasks/" in url:
                idx = poll_calls["n"]
                poll_calls["n"] += 1
                if idx < len(poll_errs):
                    raise poll_errs[idx]
            return _file_fake_request(state_a, url, **kw)

        with patch.object(provider, "_request", side_effect=req_poll_6):
            with pytest.raises(speech_job.SpeechJobError) as exc:
                speech_job.transcribe_take(take_a, sound_a, receipts_dir, provider=provider, allowed=True)
            assert exc.value.code == "still_running"
        assert poll_calls["n"] == 6
        rec_a = speech_job.read_receipt(receipts_dir, speech_job.take_key(take_a))
        assert rec_a["state"] == "submitted"
        assert rec_a["error"] == "poll_failed"
        assert json.loads(state_a.read_text(encoding="utf-8"))["submits"] == 1

        # Next call succeeds with same taskId -> total 1 submit.
        with patch.object(provider, "_request", side_effect=lambda u, **kw: _file_fake_request(state_a, u, **kw)):
            doc_a = speech_job.transcribe_take(take_a, sound_a, receipts_dir, provider=provider, allowed=False)
        assert doc_a["text"] == "你好世界"
        assert json.loads(state_a.read_text(encoding="utf-8"))["submits"] == 1

    # Case B: poll fails 3 times, succeeds once (RUNNING resets counter), fails 5 times, then succeeds -> 1 submit.
    wav_b = tmp_path / "poll_reset.wav"
    _make_beep_wav(wav_b, 1.3, 0.31)
    take_b = _make_take(wav_b, seconds=1.3)
    sound_b = speech_job.prepare_sound(take_b, sounds_dir)
    state_b = tmp_path / "state_b.json"

    with patch.dict(os.environ, {"SPEECH_TO_TEXT_API_KEY": "sk-r2-reset", "SPEECH_TO_TEXT_BASE_URL": "https://asr.example.test/api/v1"}):
        provider = ta.FunASRFileProvider("fun-asr")
        provider.poll_interval = 0.001
        seq = [
            "err", "err", "err", "running",
            "err", "err", "err", "err", "err", "ok",
        ]

        def req_reset(url, **kw):
            if "/tasks/" in url:
                step = seq.pop(0)
                if step == "err":
                    raise ta.TranscriptionError("HTTP 503", status=503)
                if step == "running":
                    return {"output": {"task_id": url.rsplit("/", 1)[1], "task_status": "RUNNING"}}
            return _file_fake_request(state_b, url, **kw)

        with patch.object(provider, "_request", side_effect=req_reset):
            doc_b = speech_job.transcribe_take(take_b, sound_b, receipts_dir, provider=provider, allowed=True)
        assert doc_b["text"] == "你好世界"
        assert seq == []
        assert json.loads(state_b.read_text(encoding="utf-8"))["submits"] == 1

    # Case C: result URL fetch fails 6 times in a row -> poll_failed / still_running, stays submitted; resumes (1 submit).
    wav_c = tmp_path / "result_6.wav"
    _make_beep_wav(wav_c, 1.3, 0.41)
    take_c = _make_take(wav_c, seconds=1.3)
    sound_c = speech_job.prepare_sound(take_c, sounds_dir)
    state_c = tmp_path / "state_c.json"

    with patch.dict(os.environ, {"SPEECH_TO_TEXT_API_KEY": "sk-r2-res", "SPEECH_TO_TEXT_BASE_URL": "https://asr.example.test/api/v1"}):
        provider = ta.FunASRFileProvider("fun-asr")
        provider.poll_interval = 0.001
        res_calls = {"n": 0}

        def req_res_6(url, **kw):
            if "result.example.test/" in url:
                res_calls["n"] += 1
                raise ta.TranscriptionError("HTTP 502", status=502)
            return _file_fake_request(state_c, url, **kw)

        with patch.object(provider, "_request", side_effect=req_res_6):
            with pytest.raises(speech_job.SpeechJobError) as exc:
                speech_job.transcribe_take(take_c, sound_c, receipts_dir, provider=provider, allowed=True)
            assert exc.value.code == "still_running"
        assert res_calls["n"] == 6
        rec_c = speech_job.read_receipt(receipts_dir, speech_job.take_key(take_c))
        assert rec_c["state"] == "submitted"
        assert rec_c["error"] == "poll_failed"
        assert json.loads(state_c.read_text(encoding="utf-8"))["submits"] == 1

        with patch.object(provider, "_request", side_effect=lambda u, **kw: _file_fake_request(state_c, u, **kw)):
            doc_c = speech_job.transcribe_take(take_c, sound_c, receipts_dir, provider=provider, allowed=False)
        assert doc_c["text"] == "你好世界"
        assert json.loads(state_c.read_text(encoding="utf-8"))["submits"] == 1


def test_silent_empty_and_no_speech_codes_finish_done_with_one_submit(tmp_path):
    from creative import speech_job

    receipts_dir = tmp_path / "receipts"
    sounds_dir = tmp_path / "sounds"
    cases = [
        ("empty_list", {"transcripts": []}, None),
        ("blank_text", {"transcripts": [{"channel_id": 0, "text": "   ", "sentences": []}]}, None),
        ("no_valid_fragment", None, {"task_status": "SUCCEEDED", "results": [{"subtask_status": "FAILED", "code": "NO_VALID_FRAGMENT"}]}),
        ("no_words", None, {"task_status": "SUCCEEDED", "results": [{"subtask_status": "FAILED", "code": "ASR_NO_WORDS_FOUND"}]}),
    ]

    for idx, (label, raw_payload, poll_output) in enumerate(cases):
        wav = tmp_path / f"silent_{label}.wav"
        _make_beep_wav(wav, 1.3, 0.15 + idx * 0.1)
        take = _make_take(wav, no=idx + 1, seconds=1.3)
        sound = speech_job.prepare_sound(take, sounds_dir)
        state_file = tmp_path / f"silent_state_{label}.json"

        with patch.dict(os.environ, {"SPEECH_TO_TEXT_API_KEY": "sk-r2-silent", "SPEECH_TO_TEXT_BASE_URL": "https://asr.example.test/api/v1"}):
            provider = ta.FunASRFileProvider("fun-asr")
            provider.poll_interval = 0.001

            def req_silent(url, **kw):
                if "/tasks/" in url and poll_output is not None:
                    return {"output": {"task_id": url.rsplit("/", 1)[1], **poll_output}}
                if "result.example.test/" in url and raw_payload is not None:
                    return raw_payload
                return _file_fake_request(state_file, url, **kw)

            with patch.object(provider, "_request", side_effect=req_silent):
                doc1 = speech_job.transcribe_take(take, sound, receipts_dir, provider=provider, allowed=True)
                doc2 = speech_job.transcribe_take(take, sound, receipts_dir, provider=provider, allowed=False)

            assert doc1["segments"] == []
            assert doc1["words"] == []
            assert doc2["segments"] == []
            assert doc2["words"] == []
            assert speech_job.read_receipt(receipts_dir, speech_job.take_key(take))["state"] == "done"
            assert json.loads(state_file.read_text(encoding="utf-8"))["submits"] == 1


def test_wait_for_lock_honors_should_stop(tmp_path):
    from creative import speech_job

    receipts_dir = tmp_path / "receipts"
    sounds_dir = tmp_path / "sounds"
    receipts_dir.mkdir(parents=True)
    wav = tmp_path / "locked.wav"
    _make_beep_wav(wav, 1.2, 0.2)
    take = _make_take(wav, seconds=1.2)
    sound = speech_job.prepare_sound(take, sounds_dir)
    key = speech_job.take_key(take)

    # Hold the file lock externally while another caller tries to enter transcribe_take.
    lock_path = receipts_dir / f".{key}.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        stop_at = time.monotonic() + 0.15
        started = time.monotonic()
        with pytest.raises(speech_job.SpeechJobError) as exc:
            speech_job.transcribe_take(
                take,
                sound,
                receipts_dir,
                provider=object(),
                allowed=True,
                should_stop=lambda: time.monotonic() >= stop_at,
            )
        elapsed = time.monotonic() - started
        assert exc.value.code == "stopped"
        assert elapsed < 1.5
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_quote_distinguishes_active_submitting_from_crashed_submitting(tmp_path):
    from creative import speech_job

    receipts_dir = tmp_path / "receipts"
    receipts_dir.mkdir(parents=True)
    take = {"sha256": "9" * 64, "startMs": None, "endMs": None, "seconds": 30.0}
    key = speech_job.take_key(take)
    (receipts_dir / f"{key}.json").write_text(
        json.dumps({
            "schema": 1, "key": key, "sha256": take["sha256"], "startMs": None, "endMs": None,
            "model": "fun-asr", "state": "submitting", "taskId": None, "seconds": 30.0,
            "cost": 0.01, "submittedAt": "2026-12-25T00:00:00Z", "doneAt": None, "error": None,
        }),
        encoding="utf-8",
    )

    # Lock held -> actively submitting -> neither in unknown nor in keys.
    lock_path = receipts_dir / f".{key}.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        q_active = speech_job.quote([take], receipts_dir)
        assert q_active["unknown"] == []
        assert q_active["keys"] == []
        assert q_active["takes"] == 0
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    # Lock free -> crashed mid-flight -> reported as unknown (not in keys).
    q_crashed = speech_job.quote([take], receipts_dir)
    assert q_crashed["unknown"] == [key]
    assert q_crashed["keys"] == []
    assert q_crashed["takes"] == 0


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def test_run_until_stopped_drains_large_stderr_and_kills_ignorer(tmp_path):
    import media as media_mod

    # 1) >256 KB stderr must not deadlock pipe buffers.
    res = media_mod.run_until_stopped(
        [sys.executable, "-c", "import sys; sys.stderr.buffer.write(b'x' * 300000); sys.stderr.buffer.flush()"],
        timeout=10,
        should_stop=lambda: False,
    )
    assert res.returncode == 0
    assert len(res.stderr) >= 300000

    # 2) Subprocess ignoring SIGTERM must be SIGKILLed after grace period and reaped.
    marker = tmp_path / "ignorer.pid"
    stop_flag = threading.Event()
    script = (
        "import os, signal, time; from pathlib import Path; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"Path({str(marker)!r}).write_text(str(os.getpid())); "
        "time.sleep(60)"
    )

    def trigger():
        deadline = time.monotonic() + 5.0
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        stop_flag.set()

    t = threading.Thread(target=trigger, daemon=True)
    t.start()
    t0 = time.monotonic()
    with pytest.raises(media_mod.ProcessStoppedError):
        media_mod.run_until_stopped(
            [sys.executable, "-c", script],
            timeout=30,
            should_stop=stop_flag.is_set,
            poll_seconds=0.05,
            grace_seconds=0.3,
        )
    elapsed = time.monotonic() - t0
    assert elapsed < 5.0
    pid = int(marker.read_text(encoding="utf-8").strip())
    assert not _pid_alive(pid)

    # 3) Timeout must kill the subprocess cleanly.
    t_marker = tmp_path / "timeout.pid"
    t_script = f"import os, time; from pathlib import Path; Path({str(t_marker)!r}).write_text(str(os.getpid())); time.sleep(60)"
    with pytest.raises(subprocess.TimeoutExpired):
        media_mod.run_until_stopped(
            [sys.executable, "-c", t_script],
            timeout=0.3,
            should_stop=lambda: False,
            poll_seconds=0.05,
            grace_seconds=0.2,
        )
    t_pid = int(t_marker.read_text(encoding="utf-8").strip())
    assert not _pid_alive(t_pid)


def test_prepare_sound_stop_kills_real_ffmpeg_and_removes_temp_files(tmp_path, monkeypatch):
    import shutil
    from creative import speech_job

    src = tmp_path / "clip.wav"
    _make_beep_wav(src, 2.0, 0.5)
    take = _make_take(src, seconds=2.0)
    out_dir = tmp_path / "out-sound"
    marker = tmp_path / "ffmpeg.pid"
    real_ffmpeg = shutil.which("ffmpeg")
    assert real_ffmpeg

    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    wrapper = fake_bin / "ffmpeg"
    wrapper.write_text(
        f"""#!/usr/bin/env python3
import os, sys, time
from pathlib import Path
args = sys.argv[1:]
Path({str(marker)!r}).write_text(str(os.getpid()))
Path(args[-1]).write_bytes(b"partial")
time.sleep(60)
""",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")

    stop_flag = threading.Event()

    def trigger():
        deadline = time.monotonic() + 5.0
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        stop_flag.set()

    threading.Thread(target=trigger, daemon=True).start()
    t0 = time.monotonic()
    with pytest.raises(speech_job.SpeechJobError) as exc_info:
        speech_job.prepare_sound(take, out_dir, should_stop=stop_flag.is_set)
    assert exc_info.value.code == "stopped"
    assert (time.monotonic() - t0) < 5.0
    assert marker.exists()
    assert not _pid_alive(int(marker.read_text(encoding="utf-8").strip()))
    assert list(out_dir.iterdir()) == []


def test_prepare_sound_stop_during_hash_leaves_no_cache(tmp_path, monkeypatch):
    import media as media_mod
    from creative import speech_job

    src = tmp_path / "big.wav"
    _make_beep_wav(src, 1.0, 0.2)
    sha = file_sha256(src)
    st = src.stat()
    cache_key = (str(src.resolve()), st.st_size, st.st_mtime_ns, st.st_ino)
    media_mod._SHA256_CACHE.pop(cache_key, None)

    orig_sha = media_mod.file_sha256
    stop_flag = threading.Event()

    def chunked_sha(path, *, chunk_size=1024 * 1024, progress=None):
        def wrap_progress(pos):
            stop_flag.set()
            if progress:
                progress(pos)
        return orig_sha(path, chunk_size=1024, progress=wrap_progress)

    monkeypatch.setattr(media_mod, "file_sha256", chunked_sha)
    take = {"path": str(src), "sha256": sha, "seconds": 1.0}
    with pytest.raises(speech_job.SpeechJobError) as exc_info:
        speech_job.prepare_sound(take, tmp_path / "out", should_stop=stop_flag.is_set)
    assert exc_info.value.code == "stopped"
    assert cache_key not in media_mod._SHA256_CACHE


def test_prepare_sound_timeout_scales_with_duration(tmp_path, monkeypatch):
    import media as media_mod
    from creative import speech_job

    src = tmp_path / "long_mock.wav"
    _make_beep_wav(src, 1.0, 0.2)
    take = _make_take(src, seconds=3600.0)
    seen_timeouts: list[float] = []

    monkeypatch.setattr(speech_job, "_probe_audio_duration", lambda p: 3600.0)

    def fake_run(cmd, *, timeout, should_stop=None, **kwargs):
        seen_timeouts.append(timeout)
        Path(cmd[-1]).write_bytes(b"ok")
        return subprocess.CompletedProcess(list(cmd), 0, b"", b"")

    monkeypatch.setattr(media_mod, "run_until_stopped", fake_run)
    speech_job.prepare_sound(take, tmp_path / "out")
    assert seen_timeouts and seen_timeouts[0] == 14400.0

    seen_timeouts.clear()
    monkeypatch.setattr(speech_job, "_probe_audio_duration", lambda p: 10.0)
    speech_job.prepare_sound(take, tmp_path / "out2")
    assert seen_timeouts and seen_timeouts[0] == 600.0


def test_is_charged_unusable_receipt_and_quote_reask(tmp_path):
    from creative import speech_job

    receipts_dir = tmp_path / "receipts"
    receipts_dir.mkdir()
    takes = [
        {"no": 1, "sha256": "a" * 64, "startMs": None, "endMs": None, "seconds": 10.0},
        {"no": 2, "sha256": "b" * 64, "startMs": None, "endMs": None, "seconds": 10.0},
        {"no": 3, "sha256": "c" * 64, "startMs": None, "endMs": None, "seconds": 10.0},
        {"no": 4, "sha256": "d" * 64, "startMs": None, "endMs": None, "seconds": 10.0},
    ]
    errors = ["key_missing", "submit_rejected", "task_failed", "word_timing_missing"]
    for idx, (t, err) in enumerate(zip(takes, errors), 1):
        k = speech_job.take_key(t)
        rec = {
            "schema": 1, "key": k, "sha256": t["sha256"], "startMs": None, "endMs": None,
            "model": "fun-asr", "state": "failed", "taskId": f"t-{idx}" if idx >= 3 else None,
            "seconds": 10.0, "cost": 0.01 if err == "word_timing_missing" else None,
            "submittedAt": "2026-12-25T00:00:00Z", "doneAt": None, "error": err,
        }
        (receipts_dir / f"{k}.json").write_text(json.dumps(rec), encoding="utf-8")
        assert speech_job.is_charged_unusable_receipt(rec) is (err == "word_timing_missing")

    q = speech_job.quote(takes, receipts_dir)
    k4 = speech_job.take_key(takes[3])
    assert q["reask"] == [k4]
    assert k4 in q["reaskTokens"] and q["reaskTokens"][k4]
    assert len(q["keys"]) == 4


def test_resolve_output_fps_rate_unreadable_raises_batch_error(tmp_path, monkeypatch):
    from fractions import Fraction
    from creative import spoken_batch_roughcut as batch
    from edit_backends.editors import concat_adapter

    dummy = tmp_path / "take.mp4"
    dummy.write_bytes(b"not a video")

    def boom(_path):
        raise OSError("cannot read")

    monkeypatch.setattr(concat_adapter, "_video_stream", boom)
    with pytest.raises(batch.BatchError) as exc_info:
        batch.resolve_output_fps_rate({"fps": 25.0}, dummy)
    assert exc_info.value.code == "frame_rate_unreadable"

    monkeypatch.setattr(concat_adapter, "_video_stream", lambda _p: {"codec_type": "video", "avg_frame_rate": "0/0", "r_frame_rate": "0/0"})
    with pytest.raises(batch.BatchError) as exc_info:
        batch.resolve_output_fps_rate({"fps": 30.0}, dummy)
    assert exc_info.value.code == "frame_rate_unreadable"

    monkeypatch.setattr(concat_adapter, "_video_stream", lambda _p: {"codec_type": "video", "avg_frame_rate": "150/1"})
    with pytest.raises(batch.BatchError) as exc_info:
        batch.resolve_output_fps_rate({"fps": 30.0}, dummy)
    assert exc_info.value.code == "frame_rate_unreadable"

    # Readable but far from requested spec_fps -> keep requested spec_fps.
    monkeypatch.setattr(concat_adapter, "_video_stream", lambda _p: {"codec_type": "video", "avg_frame_rate": "60/1"})
    assert batch.resolve_output_fps_rate({"fps": 30.0}, dummy) == Fraction(30, 1)

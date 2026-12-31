"""Resumable, idempotent per-take speech transcription jobs.

Receipts are keyed by content hash and optional source slice (``takeKey``),
not by filename or project, so reusing or renaming a take never pays twice.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
from typing import Any
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.creative.schemas import SpokenSegment, TranscriptDocument, WordTiming
    from scripts.json_types import JsonValue
    from typing import Literal, Protocol, TypedDict

    class Take(TypedDict, total=False):
        no: int
        sha256: str
        path: str | Path
        seconds: float
        startMs: float | None
        endMs: float | None


    class PreparedSound(TypedDict):
        path: str
        seconds: float
        bytes: int
        codec: str


    class Receipt(TypedDict):
        schema: int
        key: str
        sha256: str
        startMs: float | None
        endMs: float | None
        model: str
        state: Literal["submitting", "submitted", "unknown", "failed", "done"]
        taskId: str | None
        seconds: float
        cost: float
        submittedAt: str
        doneAt: str | None
        error: str | None


    class Quote(TypedDict):
        takes: int
        seconds: float
        minutes: int
        cap: float
        keys: list[str]
        unknown: list[str]
        reask: list[str]
        reaskTokens: dict[str, str]


    class SpeechProvider(Protocol):
        def submit(self, audio_path: Path, *, language: str) -> str: ...
        def fetch(self, task_id: str, *, language: str, should_stop: Callable[[], bool] | None) -> TranscriptDocument: ...


_SCRIPTS_ROOT_DIR = str(Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_ROOT_DIR)

from atomic_write import write_json_atomic
from constants import FUN_ASR_YUAN_PER_SECOND
import media as _media
from media import cached_file_sha256, utc_now_iso
from pipeline.transcribe_audio import FunASRFileProvider, TranscriptionError, transcript_document

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
WAV_MAX_SECONDS = 10 * 60
MAX_TAKE_SECONDS = 80 * 60
FIXED_MODEL = "fun-asr"
LOCK_POLL_SECONDS = 0.2
RECEIPT_SCHEMA = 1
RECEIPT_STATES = frozenset({"submitting", "submitted", "done", "unknown", "failed"})
CHARGED_FAILED_ERRORS = frozenset({"word_timing_missing"})
_RECEIPT_MODE = 0o600
_RECEIPT_REQUIRED_KEYS = frozenset({
    "schema",
    "key",
    "sha256",
    "startMs",
    "endMs",
    "model",
    "state",
    "taskId",
    "seconds",
    "cost",
    "submittedAt",
    "doneAt",
    "error",
})


class SpeechJobError(RuntimeError):
    def __init__(self, code: str, message: str | None = None, *, take_no: int | None = None) -> None:
        self.code = code
        self.take_no = take_no
        super().__init__(message or code)


def _ms_number(value: JsonValue, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise SpeechJobError("sound_failed", f"invalid {name}")
    return float(value)


def _ms_token(value: JsonValue, *, default: str) -> str:
    if value is None:
        return default
    number = _ms_number(value, "range boundary")
    assert number is not None
    if number.is_integer():
        return str(int(number))
    return f"{number:.3f}".rstrip("0").rstrip(".")


def take_key(take: Take) -> str:
    """Compute the 32-hex content identity for a take (or slice of a take)."""
    if not isinstance(take, Mapping):
        raise SpeechJobError("sound_failed", "take must be a mapping")
    sha = take.get("sha256")
    if not isinstance(sha, str) or not sha.strip():
        raise SpeechJobError("sound_failed", "take sha256 is required")
    digest = sha.strip().lower()
    start_token = _ms_token(take.get("startMs"), default="0")
    end_token = _ms_token(take.get("endMs"), default="end")
    return hashlib.sha256(f"{digest}:{start_token}:{end_token}".encode("utf-8")).hexdigest()[:32]


def _cap_yuan(seconds: float) -> float:
    if seconds <= 0:
        return 0.0
    amount = Decimal(str(seconds)) * Decimal(str(FUN_ASR_YUAN_PER_SECOND))
    return float(amount.quantize(Decimal("0.01"), rounding=ROUND_CEILING))


def _probe_audio_duration(path: Path) -> float:
    try:
        completed = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "a:0",
                "-show_entries", "stream=index,duration:format=duration",
                "-of", "json",
                str(path),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
        payload = json.loads(completed.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise SpeechJobError("sound_failed", "ffprobe failed") from exc
    streams = payload.get("streams") if isinstance(payload, dict) else None
    if not isinstance(streams, list) or not streams:
        raise SpeechJobError("audio_missing", "source has no audio stream")
    raw_duration = streams[0].get("duration")
    if raw_duration in (None, "N/A"):
        fmt = payload.get("format") if isinstance(payload, dict) else None
        raw_duration = fmt.get("duration") if isinstance(fmt, dict) else None
    if raw_duration in (None, "N/A"):
        raise SpeechJobError("sound_failed", "audio duration unavailable")
    try:
        duration = float(raw_duration)
    except (TypeError, ValueError) as exc:
        raise SpeechJobError("sound_failed", "invalid audio duration") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise SpeechJobError("sound_failed", "audio duration must be positive")
    return duration


def _encode_audio(
    src: Path,
    dest: Path,
    *,
    fmt: str,
    codec_args: list[str],
    start_sec: float | None,
    end_sec: float | None,
    timeout: float = 600.0,
    should_stop: Callable[[], bool] | None = None,
) -> int:
    if should_stop is not None and should_stop():
        raise SpeechJobError("stopped")
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.stem}.", suffix=dest.suffix)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, _RECEIPT_MODE)
        # Put -ss/-to after -i so ffmpeg trims on exact decoded timestamps.
        cmd = ["ffmpeg", "-y", "-v", "error", "-nostdin", "-i", str(src)]
        if start_sec is not None:
            cmd.extend(["-ss", f"{start_sec:.3f}"])
        if end_sec is not None:
            cmd.extend(["-to", f"{end_sec:.3f}"])
        cmd.extend(["-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", *codec_args, "-f", fmt, str(tmp_path)])
        _media.run_until_stopped(cmd, timeout=timeout, should_stop=should_stop)
        if should_stop is not None and should_stop():
            raise SpeechJobError("stopped")
        size = tmp_path.stat().st_size
        if size <= 0:
            raise SpeechJobError("sound_failed", "encoded audio is empty")
        if size > MAX_UPLOAD_BYTES:
            tmp_path.unlink(missing_ok=True)
            return size
        os.replace(tmp_path, dest)
        return size
    except SpeechJobError:
        tmp_path.unlink(missing_ok=True)
        raise
    except _media.ProcessStoppedError as exc:
        tmp_path.unlink(missing_ok=True)
        raise SpeechJobError("stopped") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        tmp_path.unlink(missing_ok=True)
        raise SpeechJobError("sound_failed", "ffmpeg failed") from exc


def prepare_sound(
    take: Take,
    out_dir: Path | str,
    *,
    should_stop: Callable[[], bool] | None = None,
) -> PreparedSound:
    """Verify source hash and extract 16 kHz mono audio within the 20 MB budget.

    Uses WAV up to 10 minutes, FLAC if it fits in 20 MB, otherwise 32 kbps Opus.
    Never uses MP3 (which introduces tens of milliseconds of encoder delay).
    """
    if should_stop is not None and should_stop():
        raise SpeechJobError("stopped")
    src_raw = take.get("path")
    if not isinstance(src_raw, (str, Path)) or not str(src_raw).strip():
        raise SpeechJobError("source_missing")
    src = Path(src_raw)
    if not src.is_file():
        raise SpeechJobError("source_missing")

    expected_sha = take.get("sha256")
    if not isinstance(expected_sha, str) or not expected_sha.strip():
        raise SpeechJobError("source_changed")

    def _check_hash_stop(_pos: int) -> None:
        if should_stop is not None and should_stop():
            raise SpeechJobError("stopped")

    actual_sha = cached_file_sha256(src, progress=_check_hash_stop if should_stop is not None else None)
    if actual_sha.lower() != expected_sha.strip().lower():
        raise SpeechJobError("source_changed")
    if should_stop is not None and should_stop():
        raise SpeechJobError("stopped")

    full_seconds = _probe_audio_duration(src)
    if should_stop is not None and should_stop():
        raise SpeechJobError("stopped")
    start_ms = _ms_number(take.get("startMs"), "startMs")
    end_ms = _ms_number(take.get("endMs"), "endMs")
    start_sec = start_ms / 1000.0 if start_ms is not None else None
    end_sec = end_ms / 1000.0 if end_ms is not None else None

    eff_start = start_sec if start_sec is not None else 0.0
    if eff_start >= full_seconds:
        raise SpeechJobError("sound_failed", "startMs exceeds audio duration")
    if end_sec is not None:
        if end_sec <= eff_start:
            raise SpeechJobError("sound_failed", "endMs must exceed startMs")
        eff_end = min(end_sec, full_seconds)
    else:
        eff_end = full_seconds
    clip_seconds = eff_end - eff_start
    if clip_seconds <= 0:
        raise SpeechJobError("sound_failed", "empty slice")
    if clip_seconds > MAX_TAKE_SECONDS:
        raise SpeechJobError("take_too_long")

    key = take_key(take)
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    encode_timeout = max(600.0, float(clip_seconds) * 4.0)

    candidates: list[tuple[str, str, str, list[str]]] = []
    if clip_seconds <= WAV_MAX_SECONDS:
        candidates.append(("wav", ".wav", "wav", ["-c:a", "pcm_s16le"]))
    candidates.append(("flac", ".flac", "flac", ["-c:a", "flac"]))
    candidates.append(("opus", ".ogg", "ogg", ["-c:a", "libopus", "-b:a", "32k"]))

    for codec, suffix, fmt, codec_args in candidates:
        if should_stop is not None and should_stop():
            raise SpeechJobError("stopped")
        dest = target_dir / f"{key}{suffix}"
        size = _encode_audio(
            src,
            dest,
            fmt=fmt,
            codec_args=codec_args,
            start_sec=start_sec,
            end_sec=end_sec,
            timeout=encode_timeout,
            should_stop=should_stop,
        )
        if size <= MAX_UPLOAD_BYTES:
            if should_stop is not None and should_stop():
                raise SpeechJobError("stopped")
            measured = _probe_audio_duration(dest)
            return {
                "path": str(dest),
                "seconds": round(measured, 3),
                "bytes": size,
                "codec": codec,
            }
    raise SpeechJobError("take_too_long", "encoded audio exceeds 20 MB budget")


def _receipt_path(receipts_dir: Path, key: str) -> Path:
    return receipts_dir / f"{key}.json"


def _transcript_path(receipts_dir: Path, key: str) -> Path:
    return receipts_dir / f"{key}.transcript.json"


def read_receipt(receipts_dir: Path | str, key: str) -> Receipt | None:
    path = _receipt_path(Path(receipts_dir), key)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as exc:
        raise SpeechJobError("receipt_unreadable") from exc
    try:
        data: Receipt = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SpeechJobError("receipt_unreadable") from exc
    if not isinstance(data, dict):
        raise SpeechJobError("receipt_unreadable")
    if (
        not _RECEIPT_REQUIRED_KEYS.issubset(data)
        or data.get("schema") != RECEIPT_SCHEMA
        or data.get("key") != key
        or data.get("state") not in RECEIPT_STATES
    ):
        raise SpeechJobError("receipt_unreadable")
    return data


def is_charged_unusable_receipt(receipt: Receipt | None) -> bool:
    """Return True when a failed receipt represents a paid task whose output cannot be used."""
    return bool(
        isinstance(receipt, Mapping)
        and receipt.get("state") == "failed"
        and receipt.get("error") in CHARGED_FAILED_ERRORS
    )


def charged_attempt_token(receipt: Receipt | None) -> str:
    """Return a deterministic token identifying one charged-but-unusable failed attempt."""
    if not isinstance(receipt, Mapping):
        return ""
    payload = {
        "state": receipt.get("state"),
        "error": receipt.get("error"),
        "taskId": receipt.get("taskId"),
        "submittedAt": receipt.get("submittedAt"),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _read_transcript(receipts_dir: Path, key: str) -> TranscriptDocument:
    path = _transcript_path(receipts_dir, key)
    try:
        data: TranscriptDocument = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SpeechJobError("receipt_unreadable") from exc
    if not isinstance(data, dict) or not isinstance(data.get("segments"), list):
        raise SpeechJobError("receipt_unreadable")
    return data


def _write_receipt(receipts_dir: Path, receipt: Receipt) -> None:
    write_json_atomic(
        _receipt_path(receipts_dir, receipt["key"]),
        receipt,
        mode=_RECEIPT_MODE,
        fsync=True,
        random_temp=True,
        cleanup="error",
    )


def _write_transcript(receipts_dir: Path, key: str, document: TranscriptDocument) -> None:
    write_json_atomic(
        _transcript_path(receipts_dir, key),
        document,
        mode=_RECEIPT_MODE,
        fsync=True,
        random_temp=True,
        cleanup="error",
    )


@contextmanager
def _take_lock(receipts_dir: Path, key: str, *, should_stop: Callable[[], bool] | None = None):
    receipts_dir.mkdir(parents=True, exist_ok=True)
    lock_path = receipts_dir / f".{key}.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, _RECEIPT_MODE)
    locked = False
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except BlockingIOError:
                if should_stop is not None and should_stop():
                    raise SpeechJobError("stopped")
                time.sleep(LOCK_POLL_SECONDS)
        yield
    finally:
        try:
            if locked:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _is_take_locked(receipts_dir: Path, key: str) -> bool:
    lock_path = receipts_dir / f".{key}.lock"
    if not lock_path.exists():
        return False
    try:
        fd = os.open(lock_path, os.O_RDWR)
    except FileNotFoundError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _take_seconds(take: Take) -> float | None:
    raw = take.get("seconds")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(raw):
        return float(raw) if raw > 0.0 else None
    start_ms = _ms_number(take.get("startMs"), "startMs")
    end_ms = _ms_number(take.get("endMs"), "endMs")
    if end_ms is not None:
        clipped = (end_ms - (start_ms or 0.0)) / 1000.0
        return clipped if clipped > 0.0 else None
    return None


def quote(takes: Sequence[Take], receipts_dir: Path | str) -> Quote:
    """Quote unsubmitted takes without touching the network or modifying receipts."""
    root = Path(receipts_dir)
    seen: set[str] = set()
    keys_to_bill: list[str] = []
    unknown: list[str] = []
    reask: list[str] = []
    reask_tokens: dict[str, str] = {}
    total_seconds = 0.0
    for idx, take in enumerate(takes, 1):
        key = take_key(take)
        if key in seen:
            continue
        seen.add(key)
        receipt = read_receipt(root, key)
        if receipt is not None:
            state = receipt["state"]
            if state in {"done", "submitted"}:
                continue
            if state == "submitting":
                if _is_take_locked(root, key):
                    continue
                unknown.append(key)
                continue
            if state == "unknown":
                unknown.append(key)
                continue
            if is_charged_unusable_receipt(receipt):
                reask.append(key)
                reask_tokens[key] = charged_attempt_token(receipt)
        sec = _take_seconds(take)
        if sec is None or not math.isfinite(sec) or sec <= 0.0:
            raw_no = take.get("no")
            take_no = raw_no if isinstance(raw_no, int) and not isinstance(raw_no, bool) and raw_no >= 1 else idx
            raise SpeechJobError("duration_unreadable", f"take {take_no} duration unreadable", take_no=take_no)
        keys_to_bill.append(key)
        total_seconds += sec
    total_seconds = round(total_seconds, 3)
    minutes = math.ceil(total_seconds / 60.0) if total_seconds > 0 else 0
    return {
        "takes": len(keys_to_bill),
        "seconds": total_seconds,
        "minutes": minutes,
        "cap": _cap_yuan(total_seconds),
        "keys": keys_to_bill,
        "unknown": unknown,
        "reask": reask,
        "reaskTokens": reask_tokens,
    }


def _new_receipt(take: Take, key: str, seconds: float, *, state: Literal["submitting", "submitted", "unknown", "failed", "done"], task_id: str | None = None,
                 error: str | None = None) -> Receipt:
    return {
        "schema": RECEIPT_SCHEMA,
        "key": key,
        "sha256": str(take["sha256"]).strip().lower(),
        "startMs": take.get("startMs"),
        "endMs": take.get("endMs"),
        "model": FIXED_MODEL,
        "state": state,
        "taskId": task_id,
        "seconds": round(seconds, 3),
        "cost": _cap_yuan(seconds),
        "submittedAt": utc_now_iso(),
        "doneAt": None,
        "error": error,
    }


def _shift_and_clamp_document(
    document: TranscriptDocument,
    *,
    start_ms: float | None,
    end_ms: float | None,
) -> TranscriptDocument:
    offset = (start_ms / 1000.0) if start_ms is not None else 0.0
    upper = (end_ms / 1000.0) if end_ms is not None else None

    def shift_time(value: float, *, clamp_upper: bool = True) -> float:
        shifted = round(value + offset, 3)
        if shifted < offset:
            shifted = round(offset, 3)
        if clamp_upper and upper is not None and shifted > upper:
            shifted = round(upper, 3)
        return shifted

    segments: list[SpokenSegment] = []
    all_words: list[WordTiming] = []
    for seg in document.get("segments") or []:
        seg_start = shift_time(float(seg["start_sec"]))
        seg_end = shift_time(float(seg["end_sec"]))
        if seg_end < seg_start:
            seg_end = seg_start
        seg_words: list[WordTiming] = []
        for word in seg.get("words") or []:
            w_start = shift_time(float(word["start"]))
            w_end = shift_time(float(word["end"]))
            if w_end <= w_start:
                continue
            shifted_word: WordTiming = {"start": w_start, "end": w_end, "text": word["text"]}
            seg_words.append(shifted_word)
            all_words.append(shifted_word)
        if seg_words:
            seg_start = min(seg_start, seg_words[0]["start"])
            seg_end = max(seg_end, seg_words[-1]["end"])
        segments.append({**seg, "start_sec": seg_start, "end_sec": seg_end, "words": seg_words})
    return {**document, "segments": segments, "words": all_words}


def _check_no_secret(payload: TranscriptDocument, provider: SpeechProvider) -> None:
    secret = getattr(provider, "api_key", None)
    if isinstance(secret, str) and secret:
        serialized = json.dumps(payload, ensure_ascii=False)
        if secret in serialized:
            raise SpeechJobError("transcribe_failed", "secret detected in transcript output")


def transcribe_take(
    take: Take,
    sound: PreparedSound,
    receipts_dir: Path | str,
    *,
    provider: SpeechProvider | None = None,
    allowed: bool,
    ack_double: bool = False,
    should_stop: Callable[[], bool] | None = None,
) -> TranscriptDocument:
    """Transcribe a prepared take with crash-safe, single-charge receipt bookkeeping."""
    key = take_key(take)
    root = Path(receipts_dir)
    start_ms = _ms_number(take.get("startMs"), "startMs")
    end_ms = _ms_number(take.get("endMs"), "endMs")
    sound_path = Path(sound["path"])
    duration = sound.get("seconds")
    if duration is None:
        duration = _take_seconds(take)
    seconds = float(duration)

    with _take_lock(root, key, should_stop=should_stop):
        receipt = read_receipt(root, key)

        if receipt is not None and receipt["state"] == "done":
            return _read_transcript(root, key)

        if receipt is not None and receipt["state"] == "submitting":
            receipt = {**receipt, "state": "unknown", "error": "interrupted_while_submitting"}
            _write_receipt(root, receipt)

        if receipt is not None and receipt["state"] == "unknown" and not ack_double:
            raise SpeechJobError("charge_unknown")

        if receipt is None or receipt["state"] in {"failed", "unknown"}:
            if should_stop is not None and should_stop():
                raise SpeechJobError("stopped")
            if not allowed:
                raise SpeechJobError("not_approved")
            if provider is None:
                try:
                    provider = FunASRFileProvider(FIXED_MODEL)
                except TranscriptionError as exc:
                    if exc.code == "key_missing":
                        raise SpeechJobError("key_missing") from exc
                    raise SpeechJobError("transcribe_failed") from exc

            receipt = _new_receipt(take, key, seconds, state="submitting")
            _write_receipt(root, receipt)

            try:
                submitted_id = provider.submit(sound_path, language="zh")
            except TranscriptionError as exc:
                err_code = exc.code or "submit_unknown"
                if err_code == "key_missing":
                    _write_receipt(root, {**receipt, "state": "failed", "error": "key_missing"})
                    raise SpeechJobError("key_missing") from exc
                if err_code == "submit_rejected":
                    _write_receipt(root, {**receipt, "state": "failed", "error": "submit_rejected"})
                    raise SpeechJobError("transcribe_failed") from exc
                _write_receipt(root, {**receipt, "state": "unknown", "error": "submit_unknown"})
                raise SpeechJobError("charge_unknown") from exc
            except Exception as exc:
                _write_receipt(root, {**receipt, "state": "unknown", "error": "submit_unknown"})
                raise SpeechJobError("charge_unknown") from exc

            secret = getattr(provider, "api_key", None)
            if not isinstance(submitted_id, str) or not submitted_id or (isinstance(secret, str) and secret and secret in submitted_id):
                _write_receipt(root, {**receipt, "state": "unknown", "error": "submit_unknown"})
                raise SpeechJobError("charge_unknown")

            receipt = {**receipt, "state": "submitted", "taskId": submitted_id, "submittedAt": utc_now_iso(), "error": None}
            _write_receipt(root, receipt)

        # Receipt is now guaranteed to be in `submitted` state.
        if should_stop is not None and should_stop():
            raise SpeechJobError("stopped")

        task_id = receipt.get("taskId")
        if not isinstance(task_id, str) or not task_id:
            _write_receipt(root, {**receipt, "state": "unknown", "error": "missing_task_id"})
            raise SpeechJobError("charge_unknown")

        if provider is None:
            try:
                provider = FunASRFileProvider(FIXED_MODEL)
            except TranscriptionError as exc:
                if exc.code == "key_missing":
                    raise SpeechJobError("key_missing") from exc
                raise SpeechJobError("transcribe_failed") from exc

        try:
            result = provider.fetch(task_id, language="zh", should_stop=should_stop)
        except TranscriptionError as exc:
            err_code = exc.code or "task_failed"
            if err_code == "stopped":
                raise SpeechJobError("stopped") from exc
            if err_code in {"task_timeout", "poll_failed"}:
                _write_receipt(root, {**receipt, "error": err_code})
                raise SpeechJobError("still_running") from exc
            if err_code == "task_gone":
                _write_receipt(root, {**receipt, "state": "unknown", "error": err_code})
                raise SpeechJobError("charge_unknown") from exc
            if err_code == "key_missing":
                raise SpeechJobError("key_missing") from exc
            if err_code == "task_failed":
                _write_receipt(root, {**receipt, "state": "failed", "error": "task_failed"})
                raise SpeechJobError("transcribe_failed") from exc
            _write_receipt(root, {**receipt, "error": err_code})
            raise SpeechJobError("transcribe_failed") from exc
        except Exception as exc:
            _write_receipt(root, {**receipt, "error": "task_failed"})
            raise SpeechJobError("transcribe_failed") from exc

        try:
            document = transcript_document(
                media_id=key,
                audio_ref=sound_path.name,
                provider=str(result.get("provider") or getattr(provider, "name", "fun_asr")),
                model=FIXED_MODEL,
                language=result.get("language") or "zh",
                segments=result.get("segments") or [],
                words=result.get("words"),
            )
        except (TranscriptionError, KeyError, TypeError, ValueError) as exc:
            _write_receipt(root, {**receipt, "state": "failed", "error": "word_timing_missing"})
            raise SpeechJobError("word_timing_missing") from exc

        if not document["segments"] and not document["words"]:
            _check_no_secret(document, provider)
            _write_transcript(root, key, document)
            _write_receipt(root, {**receipt, "state": "done", "doneAt": utc_now_iso(), "error": None})
            return document

        if not document["words"] or document["precision"] != "word":
            _write_receipt(root, {**receipt, "state": "failed", "error": "word_timing_missing"})
            raise SpeechJobError("word_timing_missing")

        shifted = _shift_and_clamp_document(document, start_ms=start_ms, end_ms=end_ms)
        if not shifted["words"]:
            _write_receipt(root, {**receipt, "state": "failed", "error": "word_timing_missing"})
            raise SpeechJobError("word_timing_missing")

        _check_no_secret(shifted, provider)
        # Write transcript first, then flip receipt to done.
        _write_transcript(root, key, shifted)
        _write_receipt(root, {**receipt, "state": "done", "doneAt": utc_now_iso(), "error": None})
        return shifted

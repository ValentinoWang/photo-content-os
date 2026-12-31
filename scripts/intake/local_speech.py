"""Local speech-to-text (whisper-cli) management, model install, and background transcription (F18)."""

from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


import atexit
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Any, Literal, Mapping

_SCRIPTS_ROOT = Path(__file__).resolve().parents[1]
if str(_SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_ROOT))

from scripts.atomic_write import write_json_atomic
from scripts.intake import asset_library_index, take_assets, text_search
from scripts.runtime_paths import local_media_root

LOGGER = logging.getLogger(__name__)

# Real Hugging Face file metadata read from:
# - https://huggingface.co/api/models/ggerganov/whisper.cpp/tree/main?expand=true
# - https://huggingface.co/api/models/ggml-org/whisper-vad/tree/main?expand=true
MAIN_MODEL: JsonRecord = {
    "key": "asr",
    "filename": "ggml-large-v3-turbo-q5_0.bin",
    "url": "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin",
    "size": 574_041_195,
    "sha256": "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2",
}

VAD_MODEL: JsonRecord = {
    "key": "vad",
    "filename": "ggml-silero-v6.2.0.bin",
    "url": "https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-silero-v6.2.0.bin",
    "size": 885_098,
    "sha256": "2aa269b785eeb53a82983a20501ddf7c1d9c48e33ab63a41391ac6c9f7fb6987",
}

DEFAULT_MODELS: tuple[JsonRecord, ...] = (MAIN_MODEL, VAD_MODEL)
DEFAULT_MODELS_DIR = Path.home() / ".photo-content-os" / "models"
_DEFAULT_WHISPER_PATHS = ("/opt/homebrew/bin/whisper-cli",)
_DOWNLOAD_CHUNK_BYTES = 256 * 1024
_BOOT_POLL_INTERVAL_S = 1.5
_OFFLINE_RECHECK_S = 5.0
_FFMPEG_TIMEOUT_BASE_S = 60.0
_FFMPEG_TIMEOUT_PER_S = 0.5
_FFMPEG_MIN_TIMEOUT_S = 120.0
_WHISPER_TIMEOUT_BASE_S = 120.0
_WHISPER_TIMEOUT_PER_S = 2.0
_WHISPER_MIN_TIMEOUT_S = 300.0
_MAX_AUTO_RETRIES = 2
_RETRY_BACKOFF_S: tuple[float, ...] = (600.0, 3600.0)
_LOCK_ACQUIRE_RETRY_S = 0.15
_LOCK_ACQUIRE_STEP_S = 0.002

_ACTIVE_PROCS_LOCK = threading.Lock()
_ACTIVE_PROCS: dict[str, subprocess.Popen[str]] = {}
_SHUTDOWN_EVENTS_LOCK = threading.Lock()
_SHUTDOWN_EVENTS: dict[str, threading.Event] = {}
_WATCHER_THREADS: dict[str, threading.Thread] = {}
_HOOKED_SERVERS: set[int] = set()
_HELD_LOCKS_LOCK = threading.Lock()
_HELD_LOCKS: dict[str, int] = {}
_WATCHER_PAUSE_LOCK = threading.Lock()
_WATCHER_PAUSED: dict[str, tuple[int, int, int] | None] = {}
_UNSET = object()

_PUNCT_STRIP_RE = re.compile(r"[\s。！!？?，,、；;：:…·~\"'「」『』（）()【】\[\].]+")
_HALLUCINATION_EXACT = frozenset({
    "谢谢观看",
    "谢谢收看",
    "感谢观看",
    "感谢收看",
    "谢谢大家",
    "谢谢大家的观看",
    "感谢大家观看",
    "感谢大家的观看",
    "谢谢聆听",
    "感谢聆听",
    "请不吝点赞",
    "点赞订阅",
    "订阅",
    "欢迎订阅",
    "请订阅",
    "字幕制作",
    "优独播剧场",
    "amaraorg",
    "mbc뉴스",
    "thankyouforwatching",
    "thanksforwatching",
    "subtitlesby",
})
_HALLUCINATION_PATTERNS = (
    re.compile(r"^字幕由.{0,60}(?:提供|制作|赞助|校对|整理)"),
    re.compile(r"^请不吝点赞"),
    re.compile(r"^(?:谢谢|感谢)(?:大家)?(?:观看|收看|聆听|收听)"),
    re.compile(r"^(?:欢迎)?(?:点赞|订阅|关注|转发|投币|打赏){1,5}"),
    re.compile(r"^subtitles\s+by\b", re.IGNORECASE),
    re.compile(r"^thank(?:s|\s+you)\s+for\s+watching\b", re.IGNORECASE),
    re.compile(r"^amara\.org\b", re.IGNORECASE),
)
_TS_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})[,.](\d{1,3})$")


class _SpeechStopped(Exception):
    """Internal signal that stop was requested; caller must not write results or retries."""


class LocalSpeechError(RuntimeError):
    """Domain error mapped to HTTP status, stable code, and safe Chinese text."""

    def __init__(self, status: int, code: str, message: str, *, extra: JsonRecord | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = dict(extra or {})


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _format_bytes(value: int | float | None) -> str:
    if value is None or value < 0:
        return ""
    n = float(value)
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.1f} GB"
    if n >= 1_000_000:
        return f"{round(n / 1_000_000)} MB"
    if n >= 1_000:
        return f"{round(n / 1_000)} KB"
    return f"{int(n)} B"


def _state_dir(app: StudioApplication) -> Path:
    store = getattr(app, "store", None)
    if store is not None and getattr(store, "state_dir", None) is not None:
        return Path(store.state_dir).expanduser().resolve()
    settings_dir = getattr(app, "settings_dir", None)
    if settings_dir is not None:
        return Path(settings_dir).expanduser().resolve().parent
    raise LocalSpeechError(503, "speech_unreadable", "制作台状态目录读不到，转文字先没动。")


def _speech_dir(app: StudioApplication) -> Path:
    return _state_dir(app) / "local-speech"


def _state_file(app: StudioApplication) -> Path:
    return _speech_dir(app) / "state.json"


def _stop_file(app: StudioApplication) -> Path:
    return _speech_dir(app) / "stop"


def _download_lock_path(app: StudioApplication) -> Path:
    return _speech_dir(app) / "download.lock"


def _boot_lock_path(app: StudioApplication) -> Path:
    return _speech_dir(app) / "boot.lock"


def _index_path(app: StudioApplication) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    return _state_dir(app) / "asset-library" / asset_library_index.INDEX_NAME


def _local_media_root(app: StudioApplication) -> Path:
    explicit = getattr(app, "local_media_root", None)
    if explicit is not None:
        return Path(explicit).expanduser().resolve(strict=False)
    return local_media_root().expanduser().resolve(strict=False)


def _models_dir(app: StudioApplication) -> Path:
    explicit = getattr(app, "speech_models_dir", None)
    if explicit is not None:
        return Path(explicit).expanduser()
    env_dir = os.environ.get("PHOTO_MODELS_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    return DEFAULT_MODELS_DIR


def _worker_lock_path(app: StudioApplication) -> Path:
    # Scoped to models dir so one machine runs at most one transcription job at a time,
    # while isolated test runs with separate PHOTO_MODELS_DIR do not contend with each other.
    return _models_dir(app) / ".transcribe.lock"


def _models_catalog(app: StudioApplication) -> list[JsonRecord]:
    override = getattr(app, "speech_models", None)
    if isinstance(override, (list, tuple)) and override:
        return [dict(item) for item in override]
    return [dict(item) for item in DEFAULT_MODELS]


def _main_model_spec(app: StudioApplication) -> JsonRecord:
    catalog = _models_catalog(app)
    for item in catalog:
        if item.get("key") == "asr":
            return item
    return catalog[0]


def _vad_model_spec(app: StudioApplication) -> JsonRecord | None:
    catalog = _models_catalog(app)
    for item in catalog:
        if item.get("key") == "vad":
            return item
    return None


def _select_models_for_key(app: StudioApplication, key: str | None) -> list[JsonRecord]:
    catalog = _models_catalog(app)
    clean = (key or "").strip()
    if not clean or clean in ("default", "asr", "main", "all", _main_model_spec(app)["filename"]):
        return catalog
    for item in catalog:
        if clean in (item.get("key"), item.get("filename")):
            return [item]
    # Desk runtime passes Idempotency-Key in `key`; treat unknown non-model keys as full install.
    return catalog


def _whisper_cli_path() -> str | None:
    override = os.environ.get("PHOTO_WHISPER_CLI")
    if override is not None:
        if not override.strip():
            return None
        cand = Path(override.strip()).expanduser()
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
        return None
    found = shutil.which("whisper-cli")
    if found:
        return found
    for fallback in _DEFAULT_WHISPER_PATHS:
        p = Path(fallback)
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def _try_acquire_flock(lock_path: Path, *, retry_s: float = 0.0) -> int | None:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, retry_s)
    key = str(lock_path.resolve(strict=False))
    while True:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with _HELD_LOCKS_LOCK:
                _HELD_LOCKS[key] = _HELD_LOCKS.get(key, 0) + 1
            return fd
        except BlockingIOError:
            os.close(fd)
            if time.monotonic() >= deadline:
                return None
            time.sleep(_LOCK_ACQUIRE_STEP_S)
        except OSError:
            os.close(fd)
            raise


def _release_flock(fd: int | None, lock_path: Path | None = None) -> None:
    if fd is None:
        return
    if lock_path is not None:
        key = str(lock_path.resolve(strict=False))
        with _HELD_LOCKS_LOCK:
            cur = _HELD_LOCKS.get(key, 0)
            if cur <= 1:
                _HELD_LOCKS.pop(key, None)
            else:
                _HELD_LOCKS[key] = cur - 1
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


def _lock_label(lock_path: Path) -> str:
    name = lock_path.name
    if name == "download.lock":
        return "下载"
    if name == ".transcribe.lock":
        return "转写"
    if name == "boot.lock":
        return "开机"
    return name


def _is_flock_held(lock_path: Path) -> bool:
    key = str(lock_path.resolve(strict=False))
    with _HELD_LOCKS_LOCK:
        if _HELD_LOCKS.get(key, 0) > 0:
            return True
    try:
        fd = os.open(lock_path, os.O_RDONLY)
    except FileNotFoundError:
        return False
    except OSError as exc:
        LOGGER.warning("local_speech lock open failed lock=%s err=%s; assuming held", _lock_label(lock_path), type(exc).__name__)
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError as exc:
        LOGGER.warning("local_speech lock inspect failed lock=%s err=%s; assuming held", _lock_label(lock_path), type(exc).__name__)
        return True
    else:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        return False
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _state_key(app: StudioApplication) -> str:
    return str(_state_dir(app))


def _index_sig(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (int(st.st_ino), int(st.st_size), int(st.st_mtime_ns))


def _set_watcher_paused(app: StudioApplication, sig: tuple[int, int, int] | None) -> None:
    key = _state_key(app)
    with _WATCHER_PAUSE_LOCK:
        _WATCHER_PAUSED[key] = sig


def _clear_watcher_paused(app: StudioApplication) -> None:
    key = _state_key(app)
    with _WATCHER_PAUSE_LOCK:
        _WATCHER_PAUSED.pop(key, None)


def _get_watcher_pause(app: StudioApplication) -> tuple[bool, tuple[int, int, int] | None]:
    key = _state_key(app)
    with _WATCHER_PAUSE_LOCK:
        if key not in _WATCHER_PAUSED:
            return False, None
        return True, _WATCHER_PAUSED[key]


def _terminate_process_group(proc: subprocess.Popen[JsonValue], grace_s: float = 0.8) -> None:
    if proc.poll() is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
    except OSError:
        try:
            proc.terminate()
        except OSError:
            return
        try:
            proc.wait(timeout=grace_s)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        pass
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.02)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        pass
    try:
        proc.wait(timeout=1.0)
    except subprocess.TimeoutExpired:
        pass


def _register_active_proc(app: StudioApplication, proc: subprocess.Popen[str]) -> None:
    key = _state_key(app)
    with _ACTIVE_PROCS_LOCK:
        _ACTIVE_PROCS[key] = proc


def _unregister_active_proc(app: StudioApplication, proc: subprocess.Popen[str]) -> None:
    key = _state_key(app)
    with _ACTIVE_PROCS_LOCK:
        if _ACTIVE_PROCS.get(key) is proc:
            _ACTIVE_PROCS.pop(key, None)


def _get_active_proc(app: StudioApplication) -> subprocess.Popen[str] | None:
    key = _state_key(app)
    with _ACTIVE_PROCS_LOCK:
        proc = _ACTIVE_PROCS.get(key)
        if proc is not None and proc.poll() is not None:
            _ACTIVE_PROCS.pop(key, None)
            return None
        return proc


def _new_shutdown_event(app: StudioApplication) -> threading.Event:
    key = _state_key(app)
    event = threading.Event()
    with _SHUTDOWN_EVENTS_LOCK:
        _SHUTDOWN_EVENTS[key] = event
    return event


def _get_shutdown_event(app: StudioApplication) -> threading.Event | None:
    key = _state_key(app)
    with _SHUTDOWN_EVENTS_LOCK:
        return _SHUTDOWN_EVENTS.get(key)


def shutdown_speech(app: StudioApplication) -> None:
    """Signal watcher/worker for ``app`` to exit and kill any active subprocess group."""
    key = _state_key(app)
    with _SHUTDOWN_EVENTS_LOCK:
        event = _SHUTDOWN_EVENTS.get(key)
        if event is None:
            event = threading.Event()
            _SHUTDOWN_EVENTS[key] = event
        event.set()
        thread = _WATCHER_THREADS.get(key)
    with _ACTIVE_PROCS_LOCK:
        proc = _ACTIVE_PROCS.get(key)
    if proc is not None:
        _terminate_process_group(proc)
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=2.0)


def _shutdown_all_active_procs() -> None:
    with _SHUTDOWN_EVENTS_LOCK:
        events = list(_SHUTDOWN_EVENTS.values())
    for event in events:
        event.set()
    with _ACTIVE_PROCS_LOCK:
        procs = list(_ACTIVE_PROCS.values())
    for proc in procs:
        _terminate_process_group(proc)


atexit.register(_shutdown_all_active_procs)


def _hook_server_close(app: StudioApplication) -> None:
    server = getattr(app, "server", None)
    if server is None or not hasattr(server, "server_close"):
        return
    sid = id(server)
    with _SHUTDOWN_EVENTS_LOCK:
        if sid in _HOOKED_SERVERS or getattr(server, "_local_speech_close_hooked", False):
            return
        _HOOKED_SERVERS.add(sid)
        setattr(server, "_local_speech_close_hooked", True)
    original_close = server.server_close

    def _close_with_speech() -> None:
        try:
            shutdown_speech(app)
        except Exception as exc:
            LOGGER.warning("local_speech shutdown hook failed err=%s", type(exc).__name__)
        try:
            original_close()
        finally:
            with _SHUTDOWN_EVENTS_LOCK:
                _HOOKED_SERVERS.discard(sid)

    server.server_close = _close_with_speech


def _duration_seconds(asset: Mapping[str, JsonValue] | None) -> float:
    if not isinstance(asset, Mapping):
        return 0.0
    versions = asset.get("versions") or []
    latest = versions[-1] if versions and isinstance(versions[-1], Mapping) else {}
    raw_ms = latest.get("durationMs") if isinstance(latest, Mapping) else None
    if raw_ms is None:
        raw_ms = asset.get("durationMs")
    if isinstance(raw_ms, (int, float)) and raw_ms > 0:
        return float(raw_ms) / 1000.0
    raw_s = latest.get("duration_s") if isinstance(latest, Mapping) else None
    if raw_s is None:
        raw_s = asset.get("duration_s")
    if isinstance(raw_s, (int, float)) and raw_s > 0:
        return float(raw_s)
    return 0.0


def _ffmpeg_timeout_s(duration_s: float) -> float:
    return max(_FFMPEG_MIN_TIMEOUT_S, _FFMPEG_TIMEOUT_BASE_S + max(0.0, duration_s) * _FFMPEG_TIMEOUT_PER_S)


def _whisper_timeout_s(duration_s: float) -> float:
    return max(_WHISPER_MIN_TIMEOUT_S, _WHISPER_TIMEOUT_BASE_S + max(0.0, duration_s) * _WHISPER_TIMEOUT_PER_S)


def _read_state(app: StudioApplication) -> JsonRecord:
    path = _state_file(app)
    if not path.exists():
        return {}
    if path.is_symlink():
        raise LocalSpeechError(503, "speech_unreadable", "转文字的记录读不到，先没动。")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise LocalSpeechError(503, "speech_unreadable", "转文字的记录读不到，先没动。") from exc
    if not isinstance(data, dict):
        raise LocalSpeechError(503, "speech_unreadable", "转文字的记录格式坏了，先没动。")
    return data


def _mutate_state(app: StudioApplication, updater: Callable[[JsonRecord], JsonRecord]) -> JsonRecord:
    state_dir = _speech_dir(app)
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / "state.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        current = _read_state(app)
        updated = updater(deepcopy(current))
        updated["updatedAt"] = _now_iso()
        write_json_atomic(_state_file(app), updated, fsync=True, cleanup="error")
        return updated
    finally:
        _release_flock(fd)


def _update_state(app: StudioApplication, **patch: JsonValue) -> JsonRecord:
    return _mutate_state(app, lambda current: {**current, **patch})


def _record_retry_failure(app: StudioApplication, sha: str, *, now: float | None = None) -> JsonRecord:
    if not sha:
        return {}
    ts = float(time.time() if now is None else now)

    def _apply(current: JsonRecord) -> JsonRecord:
        retries = current.get("retries")
        if not isinstance(retries, dict):
            retries = {}
        entry = retries.get(sha)
        prev_count = int(entry.get("count") or 0) if isinstance(entry, dict) else 0
        retries[sha] = {"count": prev_count + 1, "lastFailedAt": ts}
        current["retries"] = retries
        return current

    return _mutate_state(app, _apply)


def _clear_retry(app: StudioApplication, shas: list[str] | set[str]) -> None:
    targets = {s for s in shas if s}
    if not targets:
        return

    def _apply(current: JsonRecord) -> JsonRecord:
        retries = current.get("retries")
        if isinstance(retries, dict):
            changed = False
            for s in targets:
                if s in retries:
                    retries.pop(s, None)
                    changed = True
            if changed:
                current["retries"] = retries
        return current

    _mutate_state(app, _apply)


def _retry_decision(retries: Mapping[str, JsonValue], sha: str, now: float) -> tuple[bool, float | None]:
    """Return (eligible_now, next_eligible_at_timestamp_or_none)."""
    entry = retries.get(sha) if isinstance(retries, Mapping) else None
    if not isinstance(entry, Mapping):
        return True, None
    count = int(entry.get("count") or 0)
    if count <= 0:
        return True, None
    if count > _MAX_AUTO_RETRIES:
        return False, None
    last_failed = float(entry.get("lastFailedAt") or 0.0)
    backoff = _RETRY_BACKOFF_S[min(count - 1, len(_RETRY_BACKOFF_S) - 1)]
    due = last_failed + backoff
    if now >= due:
        return True, None
    return False, due


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _model_path(app: StudioApplication, spec: Mapping[str, JsonValue]) -> Path:
    return _models_dir(app) / str(spec["filename"])


def _part_path(app: StudioApplication, spec: Mapping[str, JsonValue]) -> Path:
    return _models_dir(app) / f"{spec['filename']}.part"


def _models_ready(app: StudioApplication) -> bool:
    for spec in _models_catalog(app):
        path = _model_path(app, spec)
        try:
            st = path.stat()
        except OSError:
            return False
        if st.st_size != int(spec["size"]):
            return False
    return True


def _model_bytes_total(app: StudioApplication) -> int:
    # Main model bytes determine the user-facing size (574 MB for large-v3-turbo-q5_0).
    return int(_main_model_spec(app)["size"])


def _all_models_bytes(app: StudioApplication) -> int:
    return sum(int(spec["size"]) for spec in _models_catalog(app))


def _downloaded_bytes(app: StudioApplication) -> int:
    total = 0
    for spec in _models_catalog(app):
        final_p = _model_path(app, spec)
        part_p = _part_path(app, spec)
        expected = int(spec["size"])
        try:
            if final_p.is_file() and final_p.stat().st_size == expected:
                total += expected
                continue
        except OSError:
            pass
        try:
            if part_p.is_file():
                total += min(expected, part_p.stat().st_size)
        except OSError:
            pass
    return total


def _needed_free_bytes(app: StudioApplication) -> int:
    total = _all_models_bytes(app)
    downloaded = _downloaded_bytes(app)
    return max(0, 2 * total - downloaded)


def _free_bytes(path: Path) -> int:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return int(shutil.disk_usage(probe).free)
    except OSError as exc:
        raise LocalSpeechError(503, "speech_unreadable", "电脑剩余空间没读到，先没开始下载。") from exc


def _is_video_asset(asset: Mapping[str, JsonValue]) -> bool:
    latest = (asset.get("versions") or [{}])[-1]
    row = {**asset, **latest}
    return text_search._kind(row) == "video"


def _read_index_strict(app: StudioApplication) -> JsonRecord:
    path = _index_path(app)
    try:
        raw = asset_library_index._read(path)
        return asset_library_index._upgrade(raw)
    except FileNotFoundError:
        return asset_library_index.empty_index()
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
        raise LocalSpeechError(503, "speech_unreadable", "素材索引读不到，说的话先没动。") from exc


def _has_valid_speech_rows(raw_rows: JsonValue) -> bool:
    if not isinstance(raw_rows, list) or not raw_rows:
        return False
    for item in raw_rows:
        if not isinstance(item, dict):
            continue
        if str(item.get("text") or "").strip():
            return True
    return False


def _asset_speech_status(asset: Mapping[str, JsonValue]) -> str:
    """Single source of truth for an asset's speech status across counts, queue, and speech_of."""
    versions = asset.get("versions") or [{}]
    latest = versions[-1] if isinstance(versions[-1], Mapping) else {}
    sha = str(latest.get("sha256") or "")
    st = asset.get("speechState")
    if isinstance(st, dict) and st.get("sha256") == sha:
        kind = st.get("state")
        if kind in ("done", "no_voice", "failed", "pending"):
            return str(kind)
    if _has_valid_speech_rows(latest.get("speech")):
        return "done"
    if asset.get("hasVoice") is False:
        return "no_voice"
    return "pending"


def _speech_counts(app: StudioApplication, *, ready: bool) -> JsonRecord:
    index = _read_index_strict(app)
    done = pending = no_voice = failed = 0
    for asset in index.get("assets") or []:
        if not isinstance(asset, dict) or not _is_video_asset(asset):
            continue
        status = _asset_speech_status(asset)
        if status == "done":
            done += 1
        elif status == "no_voice":
            no_voice += 1
        elif status == "failed":
            failed += 1
        elif ready:
            pending += 1
    return {"done": done, "pending": pending, "noVoice": no_voice, "failed": failed}


def speech_state(app: StudioApplication) -> JsonRecord:
    """Return local speech tool, model install, and transcription queue state."""
    rec = _read_state(app)
    model_bytes = _model_bytes_total(app)
    free_bytes = _free_bytes(_models_dir(app))
    downloaded_bytes = _downloaded_bytes(app)
    tool_ok = _whisper_cli_path() is not None
    ready = _models_ready(app)
    downloading = _is_flock_held(_download_lock_path(app))
    transcribing = _is_flock_held(_worker_lock_path(app))
    needed_free = _needed_free_bytes(app) if not ready else 0
    short_bytes = max(0, needed_free - free_bytes) if not ready else 0

    if not tool_ok:
        state = "tool_missing"
    elif downloading:
        state = "downloading"
    elif ready:
        state = "ready"
    elif rec.get("installState") == "download_failed":
        state = "download_failed"
    elif free_bytes < needed_free:
        state = "no_space"
    else:
        state = "not_installed"

    counts = _speech_counts(app, ready=ready)
    current = rec.get("current") if transcribing else None
    result: JsonRecord = {
        "state": state,
        "modelBytes": model_bytes,
        "freeBytes": free_bytes,
        "downloadedBytes": downloaded_bytes,
        "done": counts["done"],
        "pending": counts["pending"],
        "noVoice": counts["noVoice"],
        "failed": counts["failed"],
        "current": current if isinstance(current, str) else None,
        "shortBytes": short_bytes,
    }
    if state == "download_failed" and isinstance(rec.get("installError"), str) and rec["installError"]:
        result["message"] = rec["installError"]
    return result


def _parse_content_range_start(header_value: str | None) -> int | None:
    if not header_value:
        return None
    m = re.match(r"^\s*bytes\s+(\d+)-(\d+|\*)/(\d+|\*)\s*$", header_value, re.IGNORECASE)
    if not m:
        return None
    return int(m.group(1))


def _validate_download_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise LocalSpeechError(422, "invalid_model_url", "模型下载地址无效。")
    return url


def _download_one_model(
    app: StudioApplication,
    spec: Mapping[str, JsonValue],
    *,
    stop_path: Path,
    timeout_s: float = 60.0,
) -> None:
    url = _validate_download_url(str(spec["url"]))
    expected_size = int(spec["size"])
    expected_sha = str(spec["sha256"]).lower()
    final_p = _model_path(app, spec)
    part_p = _part_path(app, spec)
    final_p.parent.mkdir(parents=True, exist_ok=True)

    if final_p.is_file() and final_p.stat().st_size == expected_size:
        if _file_sha256(final_p).lower() == expected_sha:
            return
        final_p.unlink(missing_ok=True)

    offset = 0
    if part_p.is_file():
        offset = part_p.stat().st_size
        if offset > expected_size:
            part_p.unlink(missing_ok=True)
            offset = 0

    if offset == expected_size:
        actual = _file_sha256(part_p).lower()
        if actual == expected_sha:
            os.replace(part_p, final_p)
            return
        part_p.unlink(missing_ok=True)
        offset = 0

    headers: dict[str, str] = {"User-Agent": "photo-content-os-local-speech/1.0"}
    if offset > 0:
        headers["Range"] = f"bytes={offset}-"

    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        resp = urllib.request.urlopen(req, timeout=timeout_s)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and offset > 0:
            part_p.unlink(missing_ok=True)
            _download_one_model(app, spec, stop_path=stop_path, timeout_s=timeout_s)
            return
        raise LocalSpeechError(503, "download_failed", "模型没下下来，检查一下网络再接着下。") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise LocalSpeechError(503, "download_failed", "下载断了，已经下的留着，再点一下接着下。") from exc

    with resp:
        status = getattr(resp, "status", 200)
        if status == 206:
            cr_start = _parse_content_range_start(resp.headers.get("Content-Range"))
            if cr_start is not None and cr_start != offset:
                # Server returned a mismatched range; restart cleanly rather than corrupting .part.
                mode = "wb"
                offset = 0
            else:
                mode = "ab"
        elif status == 200:
            mode = "wb"
            offset = 0
        else:
            raise LocalSpeechError(503, "download_failed", "模型没下下来，检查一下网络再接着下。")

        received = offset
        oversized = False
        try:
            with part_p.open(mode) as out:
                while True:
                    if stop_path.exists():
                        out.flush()
                        os.fsync(out.fileno())
                        stop_path.unlink(missing_ok=True)
                        raise LocalSpeechError(200, "stopped", "已停下，下次点一下接着下。")
                    remaining = expected_size - received
                    if remaining < 0:
                        oversized = True
                        raise LocalSpeechError(503, "download_failed", "下载的数据比应有的多，已停下，没占满磁盘。")
                    read_size = min(_DOWNLOAD_CHUNK_BYTES, remaining + 1)
                    chunk = resp.read(read_size)
                    if not chunk:
                        break
                    if received + len(chunk) > expected_size:
                        oversized = True
                        raise LocalSpeechError(503, "download_failed", "下载的数据比应有的多，已停下，没占满磁盘。")
                    out.write(chunk)
                    received += len(chunk)
                out.flush()
                os.fsync(out.fileno())
        except LocalSpeechError:
            if oversized:
                part_p.unlink(missing_ok=True)
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LocalSpeechError(503, "download_failed", "下载断了，已经下的留着，再点一下接着下。") from exc

    if received != expected_size:
        raise LocalSpeechError(503, "download_failed", "下载断了，已经下的留着，再点一下接着下。")

    actual_sha = _file_sha256(part_p).lower()
    if actual_sha != expected_sha:
        part_p.unlink(missing_ok=True)
        raise LocalSpeechError(503, "download_failed", "下下来的文件和指纹对不上，已清掉，再试一次。")

    os.replace(part_p, final_p)


def _run_install_locked(app: StudioApplication, specs: list[JsonRecord], lock_fd: int) -> None:
    stop_path = _stop_file(app)
    try:
        for spec in specs:
            _download_one_model(app, spec, stop_path=stop_path)
        _update_state(app, installState="ready", installError="", installStopped=False)
        # Kick background transcription after models become ready.
        footage_boot(app)
    except LocalSpeechError as exc:
        if exc.code == "stopped":
            _update_state(app, installState="download_failed", installError=exc.message, installStopped=True)
        else:
            _update_state(app, installState="download_failed", installError=exc.message, installStopped=False)
    except Exception as exc:
        LOGGER.error("local_speech install failed err=%s", type(exc).__name__)
        _update_state(app, installState="download_failed", installError="模型下载没完成，再点一下接着下。", installStopped=False)
    finally:
        stop_path.unlink(missing_ok=True)
        _release_flock(lock_fd, _download_lock_path(app))


def install_model(app: StudioApplication, key: str | None = None, *, background: bool = True) -> JsonRecord:
    """Validate prerequisites and download speech model(s) with resume and SHA-256 verification."""
    if _whisper_cli_path() is None:
        raise LocalSpeechError(503, "tool_missing", "这台电脑还没装转文字程序，先装好再来。")

    _clear_watcher_paused(app)
    specs = _select_models_for_key(app, key)
    if _models_ready(app):
        _update_state(app, installState="ready", installError="", installStopped=False)
        footage_boot(app)
        return speech_state(app)

    needed_free = _needed_free_bytes(app)
    free_bytes = _free_bytes(_models_dir(app))
    if free_bytes < needed_free:
        short = needed_free - free_bytes
        raise LocalSpeechError(
            507,
            "no_space",
            f"地方不够，还需要 {_format_bytes(needed_free)}，还差 {_format_bytes(short)}。",
            extra={"shortBytes": short, "freeBytes": free_bytes, "modelBytes": _model_bytes_total(app)},
        )

    lock_fd = _try_acquire_flock(_download_lock_path(app), retry_s=_LOCK_ACQUIRE_RETRY_S)
    if lock_fd is None:
        raise LocalSpeechError(409, "job_running", "正在下载模型，等这一轮停下再试。")

    _stop_file(app).unlink(missing_ok=True)
    _update_state(app, installState="downloading", installError="", installStopped=False)

    if background:
        thread = threading.Thread(
            target=_run_install_locked,
            args=(app, specs, lock_fd),
            name="local-speech-install",
            daemon=True,
        )
        thread.start()
        return speech_state(app)

    _run_install_locked(app, specs, lock_fd)
    return speech_state(app)


def stop_speech(app: StudioApplication) -> JsonRecord:
    """Stop the active download or transcription round without leaving a stale marker when idle."""
    stop_path = _stop_file(app)
    downloading = _is_flock_held(_download_lock_path(app))
    transcribing = _is_flock_held(_worker_lock_path(app))
    active_proc = _get_active_proc(app)
    if not downloading and not transcribing and active_proc is None:
        stop_path.unlink(missing_ok=True)
        return speech_state(app)

    stop_path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(stop_path, {"at": _now_iso()}, cleanup="error")
    _set_watcher_paused(app, _index_sig(_index_path(app)))
    if active_proc is not None:
        _terminate_process_group(active_proc)
    return speech_state(app)


def _normalize_for_match(text: str) -> str:
    return _PUNCT_STRIP_RE.sub("", text).lower()


def _is_hallucination(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    norm = _normalize_for_match(stripped)
    if not norm or norm in _HALLUCINATION_EXACT:
        return True
    for pat in _HALLUCINATION_PATTERNS:
        if pat.search(stripped):
            return True
    return False


def _filter_speech_rows(raw_rows: list[JsonRecord]) -> list[JsonRecord]:
    """Drop hallucinated sentences and collapse 3+ consecutive identical lines to one."""
    cleaned: list[JsonRecord] = []
    for row in raw_rows:
        text = str(row.get("text") or "").strip()
        if _is_hallucination(text):
            continue
        start_ms = row.get("startMs")
        end_ms = row.get("endMs")
        if not isinstance(start_ms, int) or start_ms < 0:
            continue
        if not isinstance(end_ms, int) or end_ms <= start_ms:
            end_ms = start_ms + 500
        cleaned.append({
            "startMs": start_ms,
            "endMs": end_ms,
            "text": text,
            "source": "local",
            "by": None,
        })

    if not cleaned:
        return []

    deduped: list[JsonRecord] = []
    i = 0
    while i < len(cleaned):
        norm = _normalize_for_match(cleaned[i]["text"])
        j = i + 1
        while j < len(cleaned) and _normalize_for_match(cleaned[j]["text"]) == norm:
            j += 1
        run_len = j - i
        if run_len >= 3:
            deduped.append(cleaned[i])
        else:
            deduped.extend(cleaned[i:j])
        i = j
    return deduped


def _parse_timestamp_ms(value: object) -> int | None:
    if not isinstance(value, str):
        return None
    m = _TS_RE.match(value.strip())
    if not m:
        return None
    hours, minutes, seconds, frac = m.groups()
    ms = int(frac.ljust(3, "0")[:3])
    return ((int(hours) * 3600 + int(minutes) * 60 + int(seconds)) * 1000) + ms


def _parse_whisper_json(path: Path) -> list[JsonRecord]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise LocalSpeechError(503, "speech_unreadable", "转文字的结果没读到，原片没有动。") from exc

    items = payload.get("transcription") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []

    rows: list[JsonRecord] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("text") or "").strip()
        if not text:
            continue
        offsets = entry.get("offsets") if isinstance(entry.get("offsets"), dict) else {}
        timestamps = entry.get("timestamps") if isinstance(entry.get("timestamps"), dict) else {}
        start_ms = offsets.get("from")
        end_ms = offsets.get("to")
        if type(start_ms) is not int:
            start_ms = _parse_timestamp_ms(timestamps.get("from"))
        if type(end_ms) is not int:
            end_ms = _parse_timestamp_ms(timestamps.get("to"))
        if type(start_ms) is not int or start_ms < 0:
            continue
        if type(end_ms) is not int or end_ms <= start_ms:
            end_ms = start_ms + 500
        rows.append({"startMs": start_ms, "endMs": end_ms, "text": text})
    return rows


def _run_subprocess_stoppable(
    cmd: list[str],
    *,
    timeout_s: float,
    app: StudioApplication | None = None,
    stop_path: Path | None = None,
    shutdown_event: threading.Event | None = None,
) -> subprocess.CompletedProcess[str]:
    if shutdown_event is not None and shutdown_event.is_set():
        raise _SpeechStopped()
    if app is not None:
        _hook_server_close(app)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    if app is not None:
        _register_active_proc(app, proc)
    deadline = time.monotonic() + max(0.1, float(timeout_s))
    try:
        while True:
            if shutdown_event is not None and shutdown_event.is_set():
                _terminate_process_group(proc)
                raise _SpeechStopped()
            if stop_path is not None and stop_path.exists():
                _terminate_process_group(proc)
                stop_path.unlink(missing_ok=True)
                raise _SpeechStopped()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _terminate_process_group(proc)
                raise subprocess.TimeoutExpired(cmd, timeout_s)
            slice_s = min(0.1, remaining)
            try:
                stdout, stderr = proc.communicate(timeout=slice_s)
                if shutdown_event is not None and shutdown_event.is_set():
                    raise _SpeechStopped()
                if stop_path is not None and stop_path.exists():
                    stop_path.unlink(missing_ok=True)
                    raise _SpeechStopped()
                return subprocess.CompletedProcess(cmd, proc.returncode, stdout or "", stderr or "")
            except subprocess.TimeoutExpired:
                continue
    finally:
        if proc.poll() is None:
            _terminate_process_group(proc)
        if app is not None:
            _unregister_active_proc(app, proc)


def _extract_wav(
    source_path: Path,
    wav_path: Path,
    *,
    timeout_s: float = _FFMPEG_MIN_TIMEOUT_S,
    app: StudioApplication | None = None,
    stop_path: Path | None = None,
    shutdown_event: threading.Event | None = None,
) -> bool:
    """Extract 16 kHz mono WAV. Return False if the media contains no audio stream."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise LocalSpeechError(503, "tool_missing", "这台电脑还没装音视频工具，先没法转文字。")

    cmd = [
        ffmpeg, "-nostdin", "-y", "-v", "error",
        "-i", str(source_path),
        "-vn", "-ac", "1", "-ar", "16000", "-f", "wav",
        str(wav_path),
    ]
    try:
        proc = _run_subprocess_stoppable(
            cmd, timeout_s=timeout_s, app=app, stop_path=stop_path, shutdown_event=shutdown_event
        )
    except _SpeechStopped:
        raise
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise LocalSpeechError(422, "audio_unreadable", "这段视频的声音没读出来。") from exc

    if proc.returncode != 0:
        err = (proc.stderr or "").lower()
        if (
            "does not contain any stream" in err
            or "output file does not contain any stream" in err
            or "matches no streams" in err
        ):
            return False
        raise LocalSpeechError(422, "audio_unreadable", "这段视频的声音没读出来。")

    if not wav_path.is_file() or wav_path.stat().st_size <= 44:
        return False
    return True


def _run_whisper_cli(
    whisper_cli: str,
    main_model: Path,
    vad_model: Path | None,
    wav_path: Path,
    out_prefix: Path,
    *,
    timeout_s: float = _WHISPER_MIN_TIMEOUT_S,
    app: StudioApplication | None = None,
    stop_path: Path | None = None,
    shutdown_event: threading.Event | None = None,
) -> list[JsonRecord]:
    nice_bin = shutil.which("nice")
    cmd: list[str] = [nice_bin, "-n", "10", whisper_cli] if nice_bin else [whisper_cli]
    cmd.extend(["-m", str(main_model)])
    if vad_model is not None and vad_model.is_file():
        cmd.extend(["--vad", "-vm", str(vad_model)])
    cmd.extend(["-oj", "-of", str(out_prefix), "-np", "-l", "auto", str(wav_path)])

    try:
        proc = _run_subprocess_stoppable(
            cmd, timeout_s=timeout_s, app=app, stop_path=stop_path, shutdown_event=shutdown_event
        )
    except _SpeechStopped:
        raise
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise LocalSpeechError(503, "speech_unreadable", "转文字没跑完，原片没有动。") from exc

    if proc.returncode != 0:
        raise LocalSpeechError(503, "speech_unreadable", "转文字没跑成，原片没有动。")

    out_json = Path(f"{out_prefix}.json")
    if not out_json.is_file():
        raise LocalSpeechError(503, "speech_unreadable", "转文字的结果没写出来，原片没有动。")
    return _parse_whisper_json(out_json)


def _rows_overlap(a: Mapping[str, JsonValue], b: Mapping[str, JsonValue]) -> bool:
    a0, a1 = int(a["startMs"]), int(a["endMs"])
    b0, b1 = int(b["startMs"]), int(b["endMs"])
    return a0 < b1 and b0 < a1


def _merge_preserving_human(
    existing_rows: list[JsonValue],
    new_local_rows: list[JsonRecord],
) -> list[JsonRecord]:
    kept_rows: list[JsonRecord] = []
    for row in existing_rows:
        if isinstance(row, dict) and (row.get("by") == "human" or row.get("source") != "local"):
            kept_rows.append(deepcopy(row))
    merged = list(kept_rows)
    for row in new_local_rows:
        if any(_rows_overlap(row, k) for k in kept_rows):
            continue
        merged.append(row)
    merged.sort(key=lambda r: (int(r.get("startMs") or 0), int(r.get("endMs") or 0)))
    return merged


def _write_asset_speech(
    app: StudioApplication,
    asset_id: str,
    expected_sha: str,
    *,
    state: Literal["done", "failed", "no_voice"],
    has_voice: bool | None,
    new_rows: list[JsonRecord] | None = None,
) -> bool:
    """Re-read index under lock, merge preserving human rows, and write atomically."""
    idx_path = _index_path(app)
    now = _now_iso()
    with asset_library_index._locked(idx_path):
        try:
            raw = asset_library_index._read(idx_path)
            index = asset_library_index._upgrade(raw)
        except FileNotFoundError:
            return False
        except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
            raise LocalSpeechError(503, "speech_unreadable", "素材索引读不到，说的话先没存。") from exc

        existing = asset_library_index.get_asset(index, asset_id)
        if existing is None:
            return False
        latest = existing["versions"][-1]
        if str(latest.get("sha256") or "") != expected_sha:
            # Asset was replaced with a new version while we transcribed; drop stale result.
            return False

        payload: JsonRecord = {
            **existing,
            "speechState": {"sha256": expected_sha, "state": state, "at": now},
        }
        if has_voice is not None:
            payload["hasVoice"] = bool(has_voice)
        if new_rows is not None:
            merged = _merge_preserving_human(list(latest.get("speech") or []), new_rows)
            payload["speech"] = merged
            if any(isinstance(r, dict) and r.get("by") == "human" for r in merged):
                if state == "no_voice":
                    payload["speechState"] = {"sha256": expected_sha, "state": "done", "at": now}
                if has_voice is False:
                    payload["hasVoice"] = True
        updated, changed = asset_library_index.upsert_asset(index, payload)
        if changed:
            asset_library_index._write(idx_path, updated)
        return changed


def _is_source_unplugged_error(exc: take_assets.TakeAssetsError) -> bool:
    return "没插上" in str(exc.message or "")


def _candidate_location_ids(asset: Mapping[str, JsonValue], *, index: Mapping[str, JsonValue] | None = None) -> set[str]:
    latest = (asset.get("versions") or [{}])[-1]
    loc_ids: set[str] = set()
    locations = list(latest.get("locations") or []) if isinstance(latest, Mapping) else []
    for loc in locations:
        if isinstance(loc, Mapping) and loc.get("path"):
            raw_id = loc.get("locationId")
            loc_ids.add(str(raw_id) if raw_id else "local")
    if not loc_ids and asset.get("source_relative_path"):
        loc_ids.add("local")
    orig_id = asset.get("originalAssetId") or (latest.get("originalAssetId") if isinstance(latest, Mapping) else None)
    if isinstance(orig_id, str) and orig_id and isinstance(index, Mapping) and asset.get("source_relative_path"):
        orig_entry = asset_library_index.get_asset(dict(index), orig_id)
        if isinstance(orig_entry, Mapping):
            orig_latest = (orig_entry.get("versions") or [{}])[-1]
            orig_locs = list(orig_latest.get("locations") or []) if isinstance(orig_latest, Mapping) else []
            for oloc in orig_locs:
                if isinstance(oloc, Mapping) and oloc.get("path"):
                    raw_id = oloc.get("locationId")
                    loc_ids.add(str(raw_id) if raw_id else "local")
            if not orig_locs and orig_entry.get("source_relative_path"):
                loc_ids.add("local")
    return loc_ids or {"local"}


def _transcribe_one_asset(
    app: StudioApplication,
    asset_id: str,
    whisper_cli: str,
    main_model: Path,
    vad_model: Path | None,
    *,
    preloaded_index: JsonRecord | None = None,
    shutdown_event: threading.Event | None = None,
) -> str:
    if shutdown_event is not None and shutdown_event.is_set():
        raise _SpeechStopped()
    stop_path = _stop_file(app)
    index = preloaded_index if preloaded_index is not None else _read_index_strict(app)
    asset = asset_library_index.get_asset(index, asset_id)
    if asset is None or not _is_video_asset(asset):
        return "skipped"

    latest = asset["versions"][-1]
    sha = str(latest.get("sha256") or "")
    status = _asset_speech_status(asset)
    if status in ("done", "no_voice"):
        return "skipped"

    title = str(asset.get("title") or asset_id)
    _update_state(app, current=title)
    duration_s = _duration_seconds(asset)

    try:
        src_path, _rel, _sha, _size = take_assets._locate_verified_source(
            app, asset, _local_media_root(app), index=index
        )
    except take_assets.TakeAssetsError as exc:
        if _is_source_unplugged_error(exc):
            return "offline"
        _write_asset_speech(app, asset_id, sha, state="failed", has_voice=None)
        raise LocalSpeechError(422, "audio_unreadable", exc.message) from exc

    if shutdown_event is not None and shutdown_event.is_set():
        raise _SpeechStopped()
    if stop_path.exists():
        stop_path.unlink(missing_ok=True)
        raise _SpeechStopped()

    with tempfile.TemporaryDirectory(prefix="pdesk-speech-") as tmp:
        tmp_dir = Path(tmp)
        wav_path = tmp_dir / "audio.wav"
        try:
            has_audio = _extract_wav(
                src_path,
                wav_path,
                timeout_s=_ffmpeg_timeout_s(duration_s),
                app=app,
                stop_path=stop_path,
                shutdown_event=shutdown_event,
            )
        except OSError as exc:
            if take_assets._is_disconnect(exc):
                return "offline"
            raise LocalSpeechError(422, "audio_unreadable", "这段视频的声音没读出来。") from exc
        if shutdown_event is not None and shutdown_event.is_set():
            raise _SpeechStopped()
        if stop_path.exists():
            stop_path.unlink(missing_ok=True)
            raise _SpeechStopped()
        if not has_audio:
            _write_asset_speech(app, asset_id, sha, state="no_voice", has_voice=False, new_rows=[])
            _clear_retry(app, [sha])
            return "no_voice"

        out_prefix = tmp_dir / "transcript"
        raw_rows = _run_whisper_cli(
            whisper_cli,
            main_model,
            vad_model,
            wav_path,
            out_prefix,
            timeout_s=_whisper_timeout_s(duration_s),
            app=app,
            stop_path=stop_path,
            shutdown_event=shutdown_event,
        )
        if shutdown_event is not None and shutdown_event.is_set():
            raise _SpeechStopped()
        if stop_path.exists():
            stop_path.unlink(missing_ok=True)
            raise _SpeechStopped()
        filtered = _filter_speech_rows(raw_rows)
        if not filtered:
            _write_asset_speech(app, asset_id, sha, state="no_voice", has_voice=False, new_rows=[])
            _clear_retry(app, [sha])
            return "no_voice"

        _write_asset_speech(app, asset_id, sha, state="done", has_voice=True, new_rows=filtered)
        _clear_retry(app, [sha])
        return "done"


def _scan_pending_batch(
    app: StudioApplication,
    asset_ids: list[str] | None = None,
    *,
    respect_retry: bool = False,
    now: float | None = None,
) -> tuple[JsonRecord, list[str], float | None]:
    index = _read_index_strict(app)
    wanted = set(asset_ids) if asset_ids is not None else None
    retries: Mapping[str, JsonValue] = {}
    if respect_retry:
        rec = _read_state(app)
        raw_retries = rec.get("retries")
        if isinstance(raw_retries, dict):
            retries = raw_retries
    ts = float(time.time() if now is None else now)
    result: list[str] = []
    next_due: float | None = None
    for asset in index.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        aid = str(asset.get("assetId") or asset.get("asset_id") or "")
        if not aid or (wanted is not None and aid not in wanted):
            continue
        if not _is_video_asset(asset):
            continue
        if _asset_speech_status(asset) in ("done", "no_voice"):
            continue
        if respect_retry:
            latest = (asset.get("versions") or [{}])[-1]
            sha = str(latest.get("sha256") or "")
            eligible, due = _retry_decision(retries, sha, ts)
            if not eligible:
                if due is not None and (next_due is None or due < next_due):
                    next_due = due
                continue
        result.append(aid)
    return index, result, next_due


def _pending_video_ids_with_next_retry(
    app: StudioApplication,
    asset_ids: list[str] | None = None,
    *,
    respect_retry: bool = False,
    now: float | None = None,
) -> tuple[list[str], float | None]:
    _index, targets, next_due = _scan_pending_batch(
        app, asset_ids, respect_retry=respect_retry, now=now
    )
    return targets, next_due


def _pending_video_ids(
    app: StudioApplication,
    asset_ids: list[str] | None = None,
    *,
    respect_retry: bool = False,
    now: float | None = None,
) -> list[str]:
    targets, _next_due = _pending_video_ids_with_next_retry(
        app, asset_ids, respect_retry=respect_retry, now=now
    )
    return targets


def transcribe_local(
    app: StudioApplication,
    asset_ids: list[str] | None = None,
    *,
    background: bool = False,
) -> JsonRecord:
    """Transcribe pending videos locally using whisper-cli under a machine-wide lock."""
    whisper_cli = _whisper_cli_path()
    if whisper_cli is None:
        raise LocalSpeechError(503, "tool_missing", "这台电脑还没装转文字程序，先装好再来。")
    if not _models_ready(app):
        raise LocalSpeechError(503, "model_missing", "还没装语音模型，先在设置里点「装上」。")

    main_model = _model_path(app, _main_model_spec(app))
    vad_spec = _vad_model_spec(app)
    vad_model = _model_path(app, vad_spec) if vad_spec is not None else None

    _hook_server_close(app)
    _clear_watcher_paused(app)
    shutdown_event = _new_shutdown_event(app)
    if asset_ids:
        index = _read_index_strict(app)
        reset_shas: list[str] = []
        for aid in asset_ids:
            entry = asset_library_index.get_asset(index, aid)
            if entry:
                sha = str(entry["versions"][-1].get("sha256") or "")
                if sha:
                    reset_shas.append(sha)
        _clear_retry(app, reset_shas)

    worker_lock = _worker_lock_path(app)
    lock_fd = _try_acquire_flock(worker_lock, retry_s=_LOCK_ACQUIRE_RETRY_S)
    if lock_fd is None:
        raise LocalSpeechError(409, "job_running", "后台正在转文字，等这一条转完再试。")

    targets = _pending_video_ids(app, asset_ids)

    def _run_batch() -> JsonRecord:
        done = 0
        no_voice = 0
        failed = 0
        skipped = 0
        offline = 0
        first_error: LocalSpeechError | None = None
        stop_path = _stop_file(app)
        stop_path.unlink(missing_ok=True)
        stopped = False
        try:
            if asset_ids is not None:
                skipped = len(set(asset_ids)) - len(targets)
            for aid in targets:
                if shutdown_event.is_set():
                    stopped = True
                    break
                if stop_path.exists():
                    stop_path.unlink(missing_ok=True)
                    stopped = True
                    break
                try:
                    outcome = _transcribe_one_asset(
                        app, aid, whisper_cli, main_model, vad_model, shutdown_event=shutdown_event
                    )
                except _SpeechStopped:
                    stopped = True
                    break
                except LocalSpeechError as exc:
                    failed += 1
                    if first_error is None:
                        first_error = exc
                    try:
                        idx = _read_index_strict(app)
                        entry = asset_library_index.get_asset(idx, aid)
                        if entry:
                            sha = str(entry["versions"][-1]["sha256"])
                            _record_retry_failure(app, sha)
                            _write_asset_speech(app, aid, sha, state="failed", has_voice=None)
                    except LocalSpeechError:
                        pass
                    continue
                if outcome == "done":
                    done += 1
                elif outcome == "no_voice":
                    no_voice += 1
                elif outcome == "offline":
                    offline += 1
                else:
                    skipped += 1
            if stopped and not shutdown_event.is_set():
                _set_watcher_paused(app, _index_sig(_index_path(app)))
            if asset_ids is not None and len(asset_ids) == 1 and failed == 1 and first_error is not None:
                raise first_error
            return {"done": done, "noVoice": no_voice, "failed": failed, "skipped": skipped}
        finally:
            try:
                _update_state(app, current=None)
            except LocalSpeechError:
                pass
            _release_flock(lock_fd, worker_lock)

    if background:
        thread = threading.Thread(target=_run_batch, name="local-speech-run", daemon=True)
        thread.start()
        return {"started": True, "pending": len(targets)}
    return _run_batch()


def speech_of(app: StudioApplication, asset_id: str) -> JsonRecord:
    """Return transcription status and rows for one asset."""
    index = _read_index_strict(app)
    asset = asset_library_index.get_asset(index, asset_id)
    if asset is None:
        raise LocalSpeechError(404, "asset_missing", "没找到这份素材。")

    latest = asset["versions"][-1]
    raw_rows = list(latest.get("speech") or [])
    rows: list[JsonRecord] = []
    for item in raw_rows:
        if not isinstance(item, dict):
            continue
        start_ms = item.get("startMs")
        end_ms = item.get("endMs")
        text = str(item.get("text") or "").strip()
        if not text or type(start_ms) is not int or type(end_ms) is not int:
            continue
        by = item.get("by")
        rows.append({
            "startMs": start_ms,
            "endMs": end_ms,
            "text": text,
            "by": by if isinstance(by, str) and by else None,
        })
    rows.sort(key=lambda r: (r["startMs"], r["endMs"]))

    status = _asset_speech_status(asset)
    if status == "done":
        return {"state": "done", "rows": rows}
    if status == "no_voice":
        return {"state": "no_voice", "rows": rows}
    if status == "failed":
        return {"state": "failed", "rows": rows}
    if not _is_video_asset(asset):
        return {"state": "no_voice", "rows": []}
    if _whisper_cli_path() is None or not _models_ready(app):
        return {"state": "off", "rows": []}
    return {"state": "pending", "rows": []}


def _boot_watcher_loop(
    app: StudioApplication,
    boot_lock_fd: int,
    shutdown_event: threading.Event | None = None,
) -> None:
    last_sig: JsonValue = _UNSET
    next_retry_at: float | None = None
    next_offline_at: float | None = None
    # asset_id -> candidate locationIds that were unplugged in the last check.
    offline_assets: dict[str, set[str]] = {}
    worker_lock = _worker_lock_path(app)
    boot_lock = _boot_lock_path(app)
    if shutdown_event is None:
        shutdown_event = _new_shutdown_event(app)
    try:
        while not shutdown_event.is_set():
            try:
                _hook_server_close(app)
                whisper_cli = _whisper_cli_path()
                if whisper_cli is not None and _models_ready(app):
                    sig = _index_sig(_index_path(app))
                    paused, paused_sig = _get_watcher_pause(app)
                    if paused:
                        if sig != paused_sig:
                            _clear_watcher_paused(app)
                            last_sig = _UNSET
                        else:
                            shutdown_event.wait(_BOOT_POLL_INTERVAL_S)
                            continue
                    now = time.time()
                    sig_changed = sig != last_sig
                    retry_due = next_retry_at is not None and now >= next_retry_at
                    offline_due = bool(offline_assets) and next_offline_at is not None and now >= next_offline_at
                    should_scan = sig_changed or retry_due
                    woken_offline: set[str] = set()
                    if not should_scan and offline_due:
                        local_root = _local_media_root(app)
                        distinct_locs = set().union(*offline_assets.values())
                        online_locs: set[str] = set()
                        for loc_id in distinct_locs:
                            _root, status = take_assets._resolve_location_root(app, loc_id, local_root)
                            if status == "online":
                                online_locs.add(loc_id)
                        if online_locs:
                            woken_offline = {aid for aid, locs in offline_assets.items() if locs & online_locs}
                            for aid in woken_offline:
                                offline_assets.pop(aid, None)
                            should_scan = bool(woken_offline)
                        next_offline_at = (now + _OFFLINE_RECHECK_S) if offline_assets else None
                    if should_scan:
                        scan_sig = sig
                        batch_index, targets, upcoming_retry = _scan_pending_batch(
                            app, respect_retry=True, now=now
                        )
                        next_retry_at = upcoming_retry
                        # When waking from offline, only re-run the woken assets if index didn't change.
                        if not sig_changed and not retry_due and woken_offline:
                            targets = [aid for aid in targets if aid in woken_offline]
                        # Drop entries that are no longer pending in the fresh index.
                        if sig_changed or retry_due:
                            pending_set = set(targets)
                            for aid in list(offline_assets):
                                if aid not in pending_set:
                                    offline_assets.pop(aid, None)
                        if targets:
                            lock_fd = _try_acquire_flock(worker_lock)
                            if lock_fd is None:
                                # Another worker holds the lock; re-check after it finishes.
                                last_sig = _UNSET
                            else:
                                main_model = _model_path(app, _main_model_spec(app))
                                vad_spec = _vad_model_spec(app)
                                vad_model = _model_path(app, vad_spec) if vad_spec is not None else None
                                stop_path = _stop_file(app)
                                attempted_in_round: set[str] = set()
                                known_unplugged_locs: set[str] = set()
                                local_root = _local_media_root(app)
                                stopped = False
                                shut_down = False
                                cur_index = batch_index
                                cur_targets = targets
                                cur_scan_sig = scan_sig
                                try:
                                    while cur_targets:
                                        for aid in cur_targets:
                                            if shutdown_event.is_set():
                                                shut_down = True
                                                break
                                            if stop_path.exists():
                                                stop_path.unlink(missing_ok=True)
                                                stopped = True
                                                break
                                            attempted_in_round.add(aid)
                                            asset = asset_library_index.get_asset(cur_index, aid)
                                            cand_locs = _candidate_location_ids(asset, index=cur_index) if asset else {"local"}
                                            if cand_locs and cand_locs <= known_unplugged_locs:
                                                offline_assets[aid] = cand_locs
                                                continue
                                            # Skip already-known-offline assets during an unrelated sig_changed scan
                                            # until their mount point comes back online.
                                            if aid in offline_assets and not (cand_locs - offline_assets[aid]):
                                                continue
                                            try:
                                                outcome = _transcribe_one_asset(
                                                    app,
                                                    aid,
                                                    whisper_cli,
                                                    main_model,
                                                    vad_model,
                                                    preloaded_index=cur_index,
                                                    shutdown_event=shutdown_event,
                                                )
                                                if outcome == "offline":
                                                    for loc_id in cand_locs:
                                                        _r, st = take_assets._resolve_location_root(app, loc_id, local_root)
                                                        if st != "online":
                                                            known_unplugged_locs.add(loc_id)
                                                    offline_assets[aid] = cand_locs
                                                else:
                                                    offline_assets.pop(aid, None)
                                            except _SpeechStopped:
                                                if shutdown_event.is_set():
                                                    shut_down = True
                                                else:
                                                    stopped = True
                                                break
                                            except LocalSpeechError:
                                                offline_assets.pop(aid, None)
                                                try:
                                                    entry = asset_library_index.get_asset(cur_index, aid)
                                                    if entry:
                                                        sha = str(entry["versions"][-1]["sha256"])
                                                        _record_retry_failure(app, sha)
                                                        _write_asset_speech(app, aid, sha, state="failed", has_voice=None)
                                                except LocalSpeechError:
                                                    pass
                                        if shut_down or stopped:
                                            break
                                        after_sig = _index_sig(_index_path(app))
                                        if after_sig == cur_scan_sig:
                                            cur_targets = []
                                            break
                                        cur_scan_sig = after_sig
                                        cur_index, refresh_targets, next_retry_at = _scan_pending_batch(
                                            app, respect_retry=True, now=time.time()
                                        )
                                        cur_targets = [
                                            aid for aid in refresh_targets
                                            if aid not in attempted_in_round and aid not in offline_assets
                                        ]
                                    if shut_down:
                                        next_retry_at = None
                                        next_offline_at = None
                                    elif stopped:
                                        _set_watcher_paused(app, _index_sig(_index_path(app)))
                                        next_retry_at = None
                                        next_offline_at = None
                                    else:
                                        if offline_assets:
                                            next_offline_at = time.time() + _OFFLINE_RECHECK_S
                                        else:
                                            next_offline_at = None
                                        last_sig = cur_scan_sig
                                finally:
                                    try:
                                        _update_state(app, current=None)
                                    except LocalSpeechError:
                                        pass
                                    _release_flock(lock_fd, worker_lock)
                        else:
                            last_sig = scan_sig
                            next_offline_at = (time.time() + _OFFLINE_RECHECK_S) if offline_assets else None
            except Exception as exc:
                LOGGER.warning("local_speech watcher tick failed err=%s", type(exc).__name__)
            if not shutdown_event.is_set():
                shutdown_event.wait(_BOOT_POLL_INTERVAL_S)
    finally:
        _release_flock(boot_lock_fd, boot_lock)


def footage_boot(app: StudioApplication) -> None:
    """Start at most one background transcription watcher per state_dir; return immediately."""
    try:
        _hook_server_close(app)
        _clear_watcher_paused(app)
        boot_lock = _boot_lock_path(app)
        lock_fd = _try_acquire_flock(boot_lock)
        if lock_fd is None:
            return
        shutdown_event = _new_shutdown_event(app)
        try:
            thread = threading.Thread(
                target=_boot_watcher_loop,
                args=(app, lock_fd, shutdown_event),
                name="local-speech-boot",
                daemon=True,
            )
            with _SHUTDOWN_EVENTS_LOCK:
                _WATCHER_THREADS[_state_key(app)] = thread
            thread.start()
        except Exception:
            _release_flock(lock_fd, boot_lock)
            raise
    except Exception as exc:
        LOGGER.error("local_speech footage_boot failed err=%s", type(exc).__name__)


def _handle_speech(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = ctx.app
    try:
        if op == "footage.speech.show":
            return 200, {"ok": True, "data": speech_state(app)}
        if op == "footage.speech.install":
            data = install_model(app, value.get("key"), background=True)
            return 200, {"ok": True, "data": data}
        if op == "footage.speech.stop":
            return 200, {"ok": True, "data": stop_speech(app)}
        if op == "footage.speech.run":
            ids = value.get("assetIds")
            asset_ids = [str(x) for x in ids] if isinstance(ids, list) else None
            data = transcribe_local(app, asset_ids=asset_ids, background=True)
            return 200, {"ok": True, "data": data}
        if op == "footage.speech.of":
            asset_id = str(value.get("assetId") or "").strip()
            return 200, {"ok": True, "data": speech_of(app, asset_id)}
        return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在。"}}
    except LocalSpeechError as exc:
        err: JsonRecord = {"code": exc.code, "message": exc.message}
        err.update(exc.extra)
        return exc.status, {"ok": False, "error": err}
    except Exception as exc:
        LOGGER.error("local_speech handler failed op=%s err=%s", op, type(exc).__name__)
        return 503, {"ok": False, "error": {"code": "speech_unreadable", "message": "转文字的状态读不到，先没动。"}}


def footage_bindings():
    """Register footage.speech.{show,install,stop,run,of}."""
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    common = {"key": {"type": "string"}, "revision": {"type": ["integer", "string"]}}

    def ok(*required: str) -> JsonRecord:
        return {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {"ok": {"const": True}, "data": {"type": "object", "required": list(required)}},
        }

    show_ok = ok("state", "modelBytes", "freeBytes", "downloadedBytes", "done", "pending", "noVoice", "failed", "current")
    of_ok = ok("state", "rows")
    run_ok = ok("started", "pending")

    yield {
        "op": "footage.speech.show",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {"type": "object", "additionalProperties": False, "properties": common},
        "responses": {"200": show_ok, "503": failure},
    }, _handle_speech

    yield {
        "op": "footage.speech.install",
        "authorization": "browser",
        "cost": False,
        "stoppable": True,
        "resumable": True,
        "parameters": {"type": "object", "additionalProperties": False, "properties": common},
        "responses": {"200": show_ok, "409": failure, "422": failure, "503": failure, "507": failure},
    }, _handle_speech

    yield {
        "op": "footage.speech.stop",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {"type": "object", "additionalProperties": False, "properties": common},
        "responses": {"200": show_ok, "503": failure},
    }, _handle_speech

    yield {
        "op": "footage.speech.run",
        "authorization": "agent",
        "cost": False,
        "stoppable": True,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                **common,
                "assetIds": {"type": "array", "items": {"type": "string", "minLength": 1}},
            },
        },
        "responses": {"200": run_ok, "409": failure, "422": failure, "503": failure, "507": failure},
    }, _handle_speech

    yield {
        "op": "footage.speech.of",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["assetId"],
            "properties": {
                **common,
                "assetId": {"type": "string", "minLength": 1},
            },
        },
        "responses": {"200": of_ok, "404": failure, "503": failure},
    }, _handle_speech

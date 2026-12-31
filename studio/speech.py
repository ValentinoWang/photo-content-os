"""Speech first-cut orchestration, desk actions, handoff watcher and crash recovery (S02b)."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Callable
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
import errno
from fractions import Fraction
import hashlib
from importlib import import_module
from importlib.util import find_spec
import inspect
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
import traceback
from typing import Any

_SCRIPTS_DIR = str(Path(__file__).resolve().parents[1] / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from atomic_write import write_bytes_atomic, write_json_atomic
from constants import FUN_ASR_YUAN_PER_SECOND, VIDEO_SUFFIXES
from creative import speech_first, speech_job
from creative.spoken_batch_roughcut import BatchError
from edit_backends.editors.kdenlive_render import ContractError, probe_media
from edit_backends.interface import BackendError
from media import cached_file_sha256, stable_json_hash, utc_now_iso
from media_ops import first_cut_gate
from studio.constants import STATIC_ROOT
from studio.desk import approvals, jobs, runtime as desk_runtime
from studio.desk.sessions import DeskError
from studio.direct.handoff_contract import read_run_record
from studio.project_store import ProjectStoreError
from studio.roughcut import export_ticket, film_store, film_submit
from studio.roughcut.export_ticket import ExportTicketError, issue_export, tickets_for
from studio.script_sheet import service as script_service

LOGGER = logging.getLogger(__name__)

LEDGER_SCHEMA = 1
_LEDGER_MODE = 0o600
_RUN_ID_RE = re.compile(r"^sp_[0-9a-f]{16}$")
_SAFE_PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_SEVEN_DAYS_SECONDS = 7 * 86400
WATCH_INTERVAL_SECONDS = 5.0
STILL_RUNNING_RETRY_SECONDS = 30.0
_REFINE_MARKERS = ("studio-refine.json", "studio-refine-opening.json", "video-refine.json")
_IDLE_MARKERS = ("studio-refine.json", "studio-candidates.json")
_DIRECT_DELIVER_MARKERS = ("direct-deliver.json", "direct-deliver", "direct-deliver.lock")
_SUGGEST_PROJECT_MARKERS = ("ai-analysis/edit_suggestions.json",)
_SUGGEST_RUN_MARKERS = ("native-suggest.json",)
_RUNNING_STATES = frozenset({"sound", "words", "building"})
_READONLY_CUT_KINDS = frozenset({"choppy", "fast", "missed"})
_EDITOR_NAMES = {
    "concat": "Concat",
    "otio_kdenlive": "Kdenlive",
    "kdenlive": "Kdenlive",
    "chatcut": "ChatCut",
    "openfilm": "OpenFilm",
    "openchatcut": "OpenChatCut",
    "handoff_pack": "剪辑交接包",
}
_VIA_LABEL = "百炼"
_ABS_PATH_RE = re.compile(r"(?:[A-Za-z]:\\[^\s'\",;)]+|/(?:[^\s'\",;)]+/)+[^\s'\",;)]*)")

_BUILD_FAILURE_MAP = {
    "stopped": (409, "stopped", "已停下", "需要时再点「开始剪」", True),
    "nothing_left": (422, "nothing_left", "剪完没有剩下能放的片段，请换一段录像或少剪一点", "重新挑录像", False),
    "take_ranges_overlap": (422, "take_ranges_overlap", "两段录像的起止时间重了，请重新挑", "重新挑录像", False),
    "spoken_sources_invalid": (422, "spoken_sources_invalid", "录像信息不对，没法接着剪", "重新挑录像", False),
    "take_range_invalid": (422, "take_range_invalid", "录像的起止时间不对，没法接着剪", "重新挑录像", False),
    "spoken_audio_video_required": (422, "spoken_audio_video_required", "这段录像缺少画面或声音", "换一段带声音的视频", False),
    "alignment_failed": (422, "alignment_failed", "转写稿和录像对不上，需要核对后再剪", "重新核对稿子或录像后再试", True),
    "transcript_mismatch": (422, "transcript_mismatch", "转写稿和录像对不上，没法接着建工程", "核对稿子或重新转写后再试", True),
    "source_missing": (409, "source_missing", "有段素材不见了，第一版没建出来", "确认素材放回原位后再点「再试一次」", True),
    "disk_full": (507, "disk_full", "磁盘空间满了，第一版没写完", "腾出一点空间后再点「再试一次」", True),
    "editor_unavailable": (503, "editor_unavailable", "Concat 现在连不上，没法建工程", "打开或检查 Concat 后再点「再试一次」", True),
    "build_io_failed": (503, "build_io_failed", "读写工程文件时出错，第一版没建完", "检查磁盘权限后再点「再试一次」", True),
    "frame_rate_unreadable": (422, "frame_rate_unreadable", "第 1 段没读到帧率，检查文件后再试一次", "检查录像文件后再点「再试一次」", True),
}

_DEFAULT_FAIL_REASON = ("没做成，再试一次。原片没有动", "点「再试一次」")

_FAIL_REASON_BY_CODE = {
    # 页面补充-S.md section 3
    "source_changed": ("原片换过了，请重新交稿", "请在策划台重新交稿，或换回原来的那一段再试"),
    "source_missing": ("原片找不到了，插上那块盘再试", "把原片放回原位或插上那块盘，再点「再试一次」"),
    "audio_missing": ("这段录像没有声音，换一段再交", "换一段带声音的视频再试"),
    "duration_unreadable": ("这段录像没读到时长，检查文件后再试一次", "检查录像文件后点「再试一次」"),
    "frame_rate_unreadable": ("第 1 段没读到帧率，检查文件后再试一次", "检查录像文件后再点「再试一次」"),
    "take_too_long": ("这段超过 80 分钟，先在素材库切开", "先在素材库切开后再试"),
    "key_missing": ("还没有百炼的密钥，去设置里填。声音还没发出去，没花钱", "先到设置里填好密钥再试"),
    "charge_unknown": ("有段录像发出去没收到回话，可能已经扣过钱", "确认后点「再试一次」"),
    "transcribe_failed": ("这一段没转成，对方没有收钱", "点「再试一次」再转一次"),
    "word_timing_missing": ("转出来没有逐字的时间，剪不准，这一段要重转", "点「再试一次」重新转写这一段"),
    "asr_word_timing_required": ("转出来没有逐字的时间，剪不准，这一段要重转", "点「再试一次」重新转写这一段"),
    "stale_binding": ("策划台又交了一次，请重新打开这一页", "重新打开这一页再试"),
    "identity_stale": ("策划台又交了一次，请重新打开这一页", "重新打开这一页再试"),
    "desk_must_resend": ("已经打开精修了。要按新稿剪，请在策划台再交一次", "请在策划台再交一次"),
    "already_refining": ("已经打开精修了，剪点在 Concat 里改", "去 Concat 里继续精修"),
    "first_not_ready": ("第一版还没剪好", "等第一版剪好再打开"),
    "editor_unavailable": ("没找到 Concat，去设置里看看", "打开或检查 Concat 后再点「再试一次」"),
    "missing_media": ("有原片找不到，插上那块盘再打开", "插上那块盘后再打开"),
    "ambiguous_source": ("找到两份一样的原片，选一份", "选一份后再试"),
    "candidate_failed": ("这个文件没收下，请看检查给出的原因", "换一个符合要求的文件再试"),
    "file_missing": ("没找到这个文件", "确认文件还在原处后再试"),
    "editor_one_take_only": ("有好几段录像，只有 Concat 能接起来剪。去设置里把剪辑软件换成 Concat", "去设置里把剪辑软件换成 Concat"),
    "no_takes": ("先挑至少一段录好的视频", "先挑一段视频再开始"),
    "no_script": ("先把口播稿写出来", "先写好口播稿再开始"),
    "speech_unreadable": ("交来的稿子没读到，策划台那边不受影响", "点「再试一次」再读一次"),
    # speech_job.py
    "sound_failed": ("这段录像的声音没取出来，请检查文件后再试一次", "检查录像文件后点「再试一次」"),
    "receipt_unreadable": ("转写记录没读到，请先核对后再试", "检查转写记录后再试"),
    "not_approved": ("还没同意付费转写，声音没有发出去", "先确认费用再开始转写"),
    "still_running": ("那边还在转写，请稍等一会儿", "不用重交，等它转完"),
    "stopped": ("已经停下了", "需要时再点「接着做」"),
    # speech_first.py / spoken_batch_roughcut.py
    "spoken_sources_invalid": ("录像信息不对，没法接着剪", "重新挑录像后再试"),
    "take_range_invalid": ("录像的起止时间不对，没法接着剪", "核对起止时间后再试"),
    "take_ranges_invalid": ("录像的起止时间不对，没法接着剪", "核对起止时间后再试"),
    "take_ranges_overlap": ("两段录像的起止时间重了，请重新挑", "重新挑录像后再试"),
    "spoken_audio_video_required": ("这段录像缺少画面或声音", "换一段带声音的视频再试"),
    "delivery_spec_invalid": ("成片规格信息不对，没法接着剪", "核对成片规格后再试"),
    "delivery_color_unsupported": ("这段录像的色彩格式暂不支持，没法接着剪", "转成普通色彩格式后再试"),
    "subtitle_mode_unsupported": ("字幕设置暂不支持，没法接着剪", "换一种字幕设置后再试"),
    "annotation_track_invalid": ("标记信息不对，没法接着剪", "核对标记后再试"),
    "annotation_text_invalid": ("标记文字不对，没法接着剪", "修改标记文字后再试"),
    "annotation_range_invalid": ("标记的时间范围不对，没法接着剪", "核对标记时间后再试"),
    "asr_runtime_missing": ("本机转写工具没装好，没法接着剪", "检查本机环境后再试"),
    "asr_transcription_failed": ("转写没有成功，没法接着剪", "点「再试一次」再转一次"),
    "asr_pending": ("转写还在进行中，请等它转完", "等转写完成后再试"),
    "decisions_invalid": ("剪点选择格式不对，没法重剪", "刷新页面后再试"),
    "decision_invalid": ("这一处剪点的选择不对，没法重剪", "重新选这一处后再试"),
    "spoken_script_required": ("先把口播稿写出来，没法接着剪", "先写好口播稿再开始"),
    "transcript_count_mismatch": ("转写稿和录像段数对不上，没法接着剪", "核对录像和转写稿后再试"),
    "pauses_invalid": ("停顿设置不对，没法接着剪", "恢复默认设置后再试"),
    "nothing_left": ("剪完没有剩下能放的片段，请换一段录像或少剪一点", "重新挑录像或少剪一点"),
    "spoken_edl_already_exists": ("这一版剪辑表已经存在，没有覆盖", "刷新页面查看已有版本"),
    # transcribe_audio.py
    "submit_rejected": ("对方没有收下这一段，没有收钱", "点「再试一次」"),
    "submit_unknown": ("这一段发出去没收到回话，可能已经扣过钱", "确认后点「再试一次」"),
    "task_gone": ("对方找不到这次转写任务，可能已经扣过钱", "确认后点「再试一次」"),
    "task_failed": ("这一段没转成，对方没有收钱", "点「再试一次」再转一次"),
    "task_timeout": ("转写等太久没有结果，请稍后再试", "稍后再点「再试一次」"),
    "poll_failed": ("查询转写结果时断网了，没有重新提交", "等网络恢复后接着查"),
    # studio/speech.py internal codes
    "script_unreadable": ("稿子这会儿读不到，请再试一次", "点「再试一次」"),
    "script_empty": ("这件作品还没有口播稿，先去写稿子", "先写好口播稿再开始"),
    "alignment_failed": ("转写稿和录像对不上，需要核对后再剪", "重新核对稿子或录像后再试"),
    "transcript_mismatch": ("转写稿和录像对不上，没法接着建工程", "核对稿子或重新转写后再试"),
    "transcript_missing": ("还有没转完的段", "先转完剩下的段再试"),
    "disk_full": ("磁盘空间满了，第一版没写完", "腾出一点空间后再点「再试一次」"),
    "build_io_failed": ("读写工程文件时出错，第一版没建完", "检查磁盘权限后再点「再试一次」"),
    "build_failed": ("第一版没建出来，转写结果还在，不用再花钱", "点「再试一次」"),
    "approval_required": ("需要确认后再转写", "确认费用后继续"),
    "already_running": ("正在剪这一版", "等这一版剪完再操作"),
    "not_running": ("现在没有在跑", "无需停下"),
    "version_changed": ("版次已经变了，请重新读取", "刷新页面后再改"),
    "cut_unknown": ("找不到这一处剪点", "刷新页面后再选"),
    "project_not_found": ("找不到这件作品", "返回作品列表再选"),
    "speech_not_found": ("找不到这次口播", "返回作品列表再选"),
    "operation_failed": _DEFAULT_FAIL_REASON,
}

_TAKE_SCOPED_FAIL_TEMPLATES = {
    "source_changed": "第 {n} 段原片换过了，请重新交稿",
    "source_missing": "第 {n} 段原片找不到了，插上那块盘再试",
    "audio_missing": "第 {n} 段没有声音，换一段再交",
    "duration_unreadable": "第 {n} 段没读到时长，检查文件后再试一次",
    "frame_rate_unreadable": "第 {n} 段没读到帧率，检查文件后再试一次",
    "take_too_long": "第 {n} 段超过 80 分钟，先在素材库切开",
    "charge_unknown": "第 {n} 段发出去没收到回话，可能已经扣过钱",
    "word_timing_missing": "第 {n} 段转过一次，不能用，再转一次可能多花钱",
    "transcribe_failed": "第 {n} 段没转成，对方没有收钱",
    "sound_failed": "第 {n} 段的声音没取出来，请检查文件后再试一次",
    "submit_rejected": "第 {n} 段对方没有收下，没有收钱",
    "submit_unknown": "第 {n} 段发出去没收到回话，可能已经扣过钱",
    "task_gone": "第 {n} 段对方找不到转写任务，可能已经扣过钱",
    "task_failed": "第 {n} 段没转成，对方没有收钱",
}


def _fail_reason_for(code: str, *, take_no: int | None = None) -> tuple[str, str]:
    reason, next_action = _FAIL_REASON_BY_CODE.get(code, _DEFAULT_FAIL_REASON)
    if isinstance(take_no, int) and not isinstance(take_no, bool) and take_no >= 1:
        tmpl = _TAKE_SCOPED_FAIL_TEMPLATES.get(code)
        if tmpl:
            reason = tmpl.format(n=take_no)
    return reason, next_action


def _redact_text(text: str, *, script_text: str = "") -> str:
    redacted = _ABS_PATH_RE.sub("<path>", str(text or ""))
    if script_text:
        for line in script_text.splitlines():
            snippet = line.strip()
            if len(snippet) >= 2:
                redacted = redacted.replace(snippet, "<script>")
    return redacted[:4000]


def _classify_build_error(exc: BaseException) -> tuple[int, str, str, str, bool]:
    if isinstance(exc, BatchError):
        mapped = _BUILD_FAILURE_MAP.get(exc.code)
        if mapped is not None:
            return mapped
        if "transcript" in exc.code or "align" in exc.code:
            return (422, exc.code, "转写稿和录像对不上，没法接着建工程", "核对稿子或重新转写后再试", True)
        return (422, exc.code, "剪辑方案没算出来，请检查录像和稿子", "点「再试一次」", True)
    if isinstance(exc, FileNotFoundError) or (isinstance(exc, OSError) and exc.errno == errno.ENOENT):
        return _BUILD_FAILURE_MAP["source_missing"]
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return _BUILD_FAILURE_MAP["disk_full"]
    if isinstance(exc, BackendError):
        return _BUILD_FAILURE_MAP["editor_unavailable"]
    if isinstance(exc, (KeyError, ValueError, TypeError)):
        return _BUILD_FAILURE_MAP["transcript_mismatch"]
    if isinstance(exc, OSError):
        return _BUILD_FAILURE_MAP["build_io_failed"]
    return (500, "build_failed", "第一版没建出来，转写结果还在，不用再花钱", "点「再试一次」", True)


def _all_takes_done(app: StudioApplication, ledger: Mapping[str, JsonValue]) -> bool:
    takes = ledger.get("takes") or []
    if not takes:
        return False
    rdir = _receipts_dir(app)
    for take in takes:
        tkey = take.get("takeKey") or speech_job.take_key(take)
        receipt = speech_job.read_receipt(rdir, tkey)
        if receipt is None or receipt.get("state") != "done":
            return False
    return True

_GLOBAL_GUARD = threading.Lock()
_PROJECT_LOCKS: dict[tuple[str, str], threading.RLock] = {}
_STOP_EVENTS: dict[tuple[str, str], threading.Event] = {}
_ACTIVE_RUNS: set[tuple[str, str]] = set()
_WAITING_RUNS: set[tuple[str, str]] = set()
_PROGRESS_WARNED_RUNS: set[str] = set()
_BAD_LEDGER_LOGGED: dict[tuple[str, str], tuple[int, int, int, str]] = {}
_BAD_LEDGER_LOGGED_MAX = 1024
_THUMB_STATE: dict[tuple[str, int, int, int], str] = {}
_THUMB_STATE_MAX = 4096
_TAIPEI_TZ = timezone(timedelta(hours=8))
_DURATION_CACHE: dict[tuple[str, int, int, int], tuple[float | None, float | None]] = {}
_DURATION_CACHE_LOCK = threading.Lock()
_DURATION_CACHE_MAX = 4096
_DURATION_FAIL_CACHE_SECONDS = 30.0
_CACHE_MISS = object()


class SpeechError(RuntimeError):
    def __init__(self, status: int, code: str, message: str | None = None, *, take_no: int | None = None) -> None:
        self.status = status
        self.code = code
        self.take_no = take_no
        if message and message != code:
            self.message = message
        else:
            self.message = _fail_reason_for(code, take_no=take_no)[0]
        super().__init__(self.message)


def _state_dir(app: StudioApplication) -> Path:
    return Path(app.store.state_dir).expanduser().resolve()


def _speech_root(app: StudioApplication) -> Path:
    return _state_dir(app) / "speech"


def _project_speech_dir(app: StudioApplication, project_id: str) -> Path:
    return _speech_root(app) / project_id


def _ledger_path(app: StudioApplication, project_id: str, run_id: str) -> Path:
    return _project_speech_dir(app, project_id) / f"{run_id}.json"


def _media_dir(app: StudioApplication, project_id: str, run_id: str) -> Path:
    return _project_speech_dir(app, project_id) / run_id


def _receipts_dir(app: StudioApplication) -> Path:
    return _state_dir(app) / "speech-asr"


def _selection_root(app: StudioApplication) -> Path:
    sel = getattr(app, "project_selection", None)
    if sel is not None and getattr(sel, "root", None) is not None:
        return Path(sel.root).expanduser().resolve()
    from studio.direct.handoff_contract import selection_root
    return Path(selection_root()).expanduser().resolve()


def _project_lock(app: StudioApplication, project_id: str) -> threading.RLock:
    key = (str(_state_dir(app)), project_id)
    with _GLOBAL_GUARD:
        lock = _PROJECT_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PROJECT_LOCKS[key] = lock
        return lock


def _app_run_lock(app: StudioApplication) -> threading.Lock:
    lock = getattr(app, "_speech_run_lock", None)
    if lock is None:
        with _GLOBAL_GUARD:
            lock = getattr(app, "_speech_run_lock", None)
            if lock is None:
                lock = threading.Lock()
                app._speech_run_lock = lock
    return lock


def _stop_event(app: StudioApplication, run_id: str) -> threading.Event:
    key = (str(_state_dir(app)), run_id)
    with _GLOBAL_GUARD:
        event = _STOP_EVENTS.get(key)
        if event is None:
            event = threading.Event()
            _STOP_EVENTS[key] = event
        return event


def _reset_stop_event(app: StudioApplication, run_id: str) -> threading.Event:
    key = (str(_state_dir(app)), run_id)
    with _GLOBAL_GUARD:
        event = threading.Event()
        _STOP_EVENTS[key] = event
        return event


def _mark_run_active(app: StudioApplication, run_id: str) -> None:
    key = (str(_state_dir(app)), run_id)
    with _GLOBAL_GUARD:
        _ACTIVE_RUNS.add(key)


def _unmark_run_active(app: StudioApplication, run_id: str) -> None:
    key = (str(_state_dir(app)), run_id)
    with _GLOBAL_GUARD:
        _ACTIVE_RUNS.discard(key)


def _is_run_active(app: StudioApplication, run_id: str) -> bool:
    key = (str(_state_dir(app)), run_id)
    with _GLOBAL_GUARD:
        return key in _ACTIVE_RUNS


def _mark_run_waiting(app: StudioApplication, run_id: str) -> None:
    key = (str(_state_dir(app)), run_id)
    with _GLOBAL_GUARD:
        _WAITING_RUNS.add(key)


def _unmark_run_waiting(app: StudioApplication, run_id: str) -> None:
    key = (str(_state_dir(app)), run_id)
    with _GLOBAL_GUARD:
        _WAITING_RUNS.discard(key)


def _is_run_waiting(app: StudioApplication, run_id: str) -> bool:
    key = (str(_state_dir(app)), run_id)
    with _GLOBAL_GUARD:
        return key in _WAITING_RUNS


def _has_other_active_run(app: StudioApplication, run_id: str) -> bool:
    state_key = str(_state_dir(app))
    with _GLOBAL_GUARD:
        return any(sk == state_key and rid != run_id for sk, rid in _ACTIVE_RUNS)


def _watcher_wake_event(app: StudioApplication) -> threading.Event:
    event = getattr(app, "_speech_watcher_wake", None)
    if event is None:
        with _GLOBAL_GUARD:
            event = getattr(app, "_speech_watcher_wake", None)
            if event is None:
                event = threading.Event()
                app._speech_watcher_wake = event
    return event


def _wake_watcher(app: StudioApplication) -> None:
    event = getattr(app, "_speech_watcher_wake", None)
    if event is not None:
        event.set()


def _is_queued_for_auto_start(ledger: Mapping[str, JsonValue]) -> bool:
    return (
        bool(ledger.get("autoStartQueued"))
        and not ledger.get("stopRequested")
        and ledger.get("state") == "idle"
    )


def _list_queued_runs(app: StudioApplication) -> list[JsonRecord]:
    root = _speech_root(app)
    try:
        project_dirs = sorted(p for p in root.iterdir() if p.is_dir())
    except (FileNotFoundError, OSError):
        return []
    queued: list[dict[str, Any]] = []
    for pdir in project_dirs:
        if not _is_valid_project_id(pdir.name):
            continue
        try:
            ledgers = _list_project_ledgers(app, pdir.name)
        except SpeechError:
            continue
        for ledger in ledgers:
            if _is_queued_for_auto_start(ledger):
                queued.append(ledger)
    queued.sort(key=lambda item: (item.get("queuedAt") or item.get("createdAt") or "", item["runId"]))
    return queued


def _compute_queue_info(app: StudioApplication, ledger: Mapping[str, JsonValue]) -> dict[str, int] | None:
    run_id = ledger["runId"]
    if _is_run_active(app, run_id):
        return None
    if ledger.get("stopRequested") or ledger.get("state") in {"stopped", "failed", "ready", "refining", "asking", "expired"}:
        return None
    is_waiting = _is_run_waiting(app, run_id)
    is_queued = _is_queued_for_auto_start(ledger)
    if not is_waiting and not is_queued:
        return None
    ahead = 0
    if _has_other_active_run(app, run_id) or _app_run_lock(app).locked():
        ahead += 1
    if is_queued:
        my_key = (ledger.get("queuedAt") or ledger.get("createdAt") or "", run_id)
        for item in _list_queued_runs(app):
            if item["runId"] == run_id:
                continue
            other_key = (item.get("queuedAt") or item.get("createdAt") or "", item["runId"])
            if other_key < my_key:
                ahead += 1
    if ahead <= 0:
        return None
    return {"ahead": ahead}


def _mutate_ledger(app: StudioApplication, project_id: str, run_id: str, mutator) -> JsonRecord:
    """Re-read the latest ledger under a brief lock, apply `mutator`, and write atomically."""
    with _project_lock(app, project_id):
        fresh = _load_run(app, project_id, run_id)
        mutator(fresh)
        _write_ledger(app, fresh)
        return fresh


def _is_valid_project_id(project_id: JsonValue) -> bool:
    return isinstance(project_id, str) and bool(_SAFE_PROJECT_RE.match(project_id))


def _is_valid_run_id(run_id: JsonValue) -> bool:
    return isinstance(run_id, str) and bool(_RUN_ID_RE.match(run_id))


def _validate_project(app: StudioApplication, project_id: str) -> JsonRecord:
    if not _is_valid_project_id(project_id):
        raise SpeechError(404, "project_not_found", "找不到这件作品")
    try:
        return app.store.get_project(project_id)
    except ProjectStoreError as exc:
        if exc.code in {"project_not_found", "not_found"}:
            raise SpeechError(404, "project_not_found", "找不到这件作品") from exc
        raise SpeechError(503, "speech_unreadable", "暂时读不到这件作品") from exc


def _write_ledger(app: StudioApplication, ledger: JsonRecord) -> None:
    ledger["updatedAt"] = utc_now_iso()
    path = _ledger_path(app, ledger["projectId"], ledger["runId"])
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    write_json_atomic(
        path,
        ledger,
        mode=_LEDGER_MODE,
        fsync=True,
        random_temp=True,
        cleanup="error",
        allow_nan=False,
    )


def _read_ledger_file(path: Path, expected_project_id: str | None = None) -> JsonRecord:
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        raise SpeechError(404, "speech_not_found", "找不到这次口播") from exc
    except OSError as exc:
        raise SpeechError(503, "speech_unreadable", "读不到口播记录") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise SpeechError(503, "speech_unreadable", "读不到口播记录")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SpeechError(503, "speech_unreadable", "读不到口播记录") from exc
    if (
        not isinstance(data, dict)
        or data.get("schema") != LEDGER_SCHEMA
        or not _is_valid_run_id(data.get("runId"))
        or data.get("runId") != path.stem
        or not _is_valid_project_id(data.get("projectId"))
        or data.get("line") not in {"desk", "local"}
        or not isinstance(data.get("takes"), list)
        or type(data.get("version")) is not int
        or data.get("version") < 0
    ):
        raise SpeechError(503, "speech_unreadable", "读不到口播记录")
    if expected_project_id is not None and data["projectId"] != expected_project_id:
        raise SpeechError(404, "speech_not_found", "找不到这次口播")
    return data


def _read_project_ledgers(app: StudioApplication, project_id: str) -> tuple[list[JsonRecord], list[str]]:
    """Read valid ledgers for a project, skipping corrupt files and returning their names.

    Raises SpeechError(503, "speech_unreadable") only when the directory itself cannot be read.
    Corrupt files are left untouched on disk.
    """
    folder = _project_speech_dir(app, project_id)
    try:
        info = folder.lstat()
    except FileNotFoundError:
        return [], []
    except OSError as exc:
        raise SpeechError(503, "speech_unreadable", "读不到口播记录") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise SpeechError(503, "speech_unreadable", "读不到口播记录")
    try:
        entries = sorted(p for p in folder.iterdir() if p.suffix == ".json")
    except OSError as exc:
        raise SpeechError(503, "speech_unreadable", "读不到口播记录") from exc
    ledgers: list[dict[str, Any]] = []
    bad_files: list[str] = []
    for entry in entries:
        try:
            ledgers.append(_read_ledger_file(entry, expected_project_id=project_id))
        except SpeechError as exc:
            try:
                st = entry.lstat()
                sig = (st.st_size, st.st_mtime_ns, st.st_ino, exc.code)
            except OSError:
                sig = (-1, -1, -1, exc.code)
            cache_key = (project_id, entry.name)
            should_log = False
            with _GLOBAL_GUARD:
                if _BAD_LEDGER_LOGGED.get(cache_key) != sig:
                    if cache_key not in _BAD_LEDGER_LOGGED and len(_BAD_LEDGER_LOGGED) >= _BAD_LEDGER_LOGGED_MAX:
                        _BAD_LEDGER_LOGGED.pop(next(iter(_BAD_LEDGER_LOGGED)))
                    _BAD_LEDGER_LOGGED[cache_key] = sig
                    should_log = True
            if should_log:
                LOGGER.warning("跳过读不懂的口播账本 code=%s", exc.code)
            bad_files.append(entry.name)
    ledgers.sort(key=lambda item: (item.get("createdAt") or "", item["runId"]))
    return ledgers, bad_files


def _list_project_ledgers(app: StudioApplication, project_id: str) -> list[JsonRecord]:
    ledgers, _bad_files = _read_project_ledgers(app, project_id)
    return ledgers


def _load_run(app: StudioApplication, project_id: str, run_id: str) -> JsonRecord:
    if not _is_valid_project_id(project_id) or not _is_valid_run_id(run_id):
        raise SpeechError(404, "speech_not_found", "找不到这次口播")
    return _read_ledger_file(_ledger_path(app, project_id, run_id), expected_project_id=project_id)


def _is_stale_script_empty_ledger(app: StudioApplication, ledger: Mapping[str, JsonValue]) -> bool:
    """True for legacy broken desk ledgers created with script_empty, no version, and no receipts."""
    if ledger.get("line") != "desk":
        return False
    if ledger.get("state") != "failed":
        return False
    if int(ledger.get("version") or 0) != 0:
        return False
    fail = ledger.get("fail")
    if not isinstance(fail, Mapping) or fail.get("code") != "script_empty":
        return False
    rdir = _receipts_dir(app)
    for take in ledger.get("takes") or []:
        if not isinstance(take, Mapping):
            continue
        tkey = take.get("takeKey")
        if not tkey and isinstance(take.get("sha256"), str) and take["sha256"]:
            try:
                tkey = speech_job.take_key(take)
            except (speech_job.SpeechJobError, ValueError, TypeError):
                return False
        if not tkey:
            continue
        try:
            if speech_job.read_receipt(rdir, str(tkey)) is not None:
                return False
        except (speech_job.SpeechJobError, OSError, ValueError):
            return False
    return True


def _latest_run_with_status(app: StudioApplication, project_id: str) -> tuple[JsonRecord | None, list[str]]:
    raw_ledgers, bad_files = _read_project_ledgers(app, project_id)
    ledgers = [item for item in raw_ledgers if not _is_stale_script_empty_ledger(app, item)]
    return (ledgers[-1] if ledgers else None), bad_files


def _latest_run(app: StudioApplication, project_id: str) -> JsonRecord | None:
    ledger, _bad_files = _latest_run_with_status(app, project_id)
    return ledger


def _run_dir_for(ledger: Mapping[str, JsonValue]) -> Path | None:
    if ledger.get("line") != "desk":
        return None
    workspace = ledger.get("workspace")
    job_id = ledger.get("jobId")
    if not workspace or not job_id:
        return None
    digest = hashlib.sha256(str(job_id).encode("utf-8")).hexdigest()[:32]
    return Path(workspace) / "runs" / digest


def _has_marker(run_dir: Path | None, names: Sequence[str]) -> bool:
    if run_dir is None:
        return False
    return any((run_dir / name).exists() or (run_dir / name).is_symlink() for name in names)


def _is_refining(ledger: Mapping[str, JsonValue]) -> bool:
    if ledger.get("refining"):
        return True
    return _has_marker(_run_dir_for(ledger), _REFINE_MARKERS)


def _desk_gate_write(app: StudioApplication, ledger: Mapping[str, JsonValue], *, state: str, steps: list[JsonRecord]) -> None:
    if ledger.get("line") != "desk" or not ledger.get("jobId"):
        return
    try:
        first_cut_gate.write_gate(_selection_root(app), ledger["jobId"], state=state, steps=steps)
    except (OSError, ValueError, first_cut_gate.GateUnreadableError) as exc:
        LOGGER.warning("写首版门状态失败 %s: %s", ledger.get("jobId"), exc)


def _read_script_snapshot(app: StudioApplication, project_id: str) -> JsonRecord:
    try:
        sheet = script_service.read_sheet(app, project_id, "script")
    except script_service.ScriptSheetError as exc:
        if exc.code == "project_not_found":
            raise SpeechError(404, "project_not_found", "找不到这件作品") from exc
        LOGGER.warning("读口播稿失败 project=%s code=%s", project_id, exc.code)
        raise SpeechError(503, "script_unreadable", "稿子这会儿读不到，请再试一次") from exc
    except (OSError, ValueError, KeyError, TypeError) as exc:
        LOGGER.warning("读口播稿出错 project=%s err=%s", project_id, type(exc).__name__)
        raise SpeechError(503, "script_unreadable", "稿子这会儿读不到，请再试一次") from exc
    if not isinstance(sheet, Mapping) or not isinstance(sheet.get("script"), Mapping):
        LOGGER.warning("读口播稿返回形状不对 project=%s", project_id)
        raise SpeechError(503, "script_unreadable", "稿子这会儿读不到，请再试一次")
    raw_segs = sheet["script"].get("segments")
    if not isinstance(raw_segs, list):
        LOGGER.warning("读口播稿缺少段落列表 project=%s", project_id)
        raise SpeechError(503, "script_unreadable", "稿子这会儿读不到，请再试一次")
    version = int(sheet.get("version") or 1)
    segments = [
        {"no": idx, "id": str(seg.get("id") or f"seg_{idx}"), "text": str(seg.get("text") or "").strip()}
        for idx, seg in enumerate(raw_segs, 1)
        if isinstance(seg, Mapping) and str(seg.get("text") or "").strip()
    ]
    return {"version": version, "segments": segments}


def _require_nonempty_script(snapshot: Mapping[str, JsonValue]) -> None:
    if not (snapshot.get("segments") or []):
        raise SpeechError(422, "script_empty", "这件作品还没有口播稿，先去写稿子")


def _script_text_from_snapshot(snapshot: Mapping[str, JsonValue] | None) -> str:
    if not snapshot:
        return ""
    return "\n".join(str(seg.get("text") or "").strip() for seg in snapshot.get("segments") or [] if str(seg.get("text") or "").strip())


def _diff_script(snapshot: Mapping[str, JsonValue] | None, current: Mapping[str, JsonValue]) -> list[JsonRecord]:
    old_segs = list((snapshot or {}).get("segments") or [])
    new_segs = list(current.get("segments") or [])
    old_by_id = {str(s["id"]): (idx, s) for idx, s in enumerate(old_segs, 1)}
    new_by_id = {str(s["id"]): (idx, s) for idx, s in enumerate(new_segs, 1)}
    lines: list[dict[str, Any]] = []
    seen_old: set[str] = set()
    for idx, seg in enumerate(new_segs, 1):
        sid = str(seg["id"])
        if sid in old_by_id:
            seen_old.add(sid)
            old_text = str(old_by_id[sid][1]["text"])
            new_text = str(seg["text"])
            if old_text != new_text:
                lines.append({"no": idx, "kind": "edit", "was": old_text, "now": new_text})
        else:
            lines.append({"no": idx, "kind": "add", "was": None, "now": str(seg["text"])})
    for idx, seg in enumerate(old_segs, 1):
        sid = str(seg["id"])
        if sid not in seen_old and sid not in new_by_id:
            lines.append({"no": idx, "kind": "drop", "was": str(seg["text"]), "now": None})
    lines.sort(key=lambda item: (item["no"], item["kind"]))
    return lines


def _cached_probe_duration(path: Path) -> float | None:
    """Cache media duration in memory keyed by resolved path, size, mtime_ns and inode.

    Returns None when duration cannot be read (including corrupt files), never 0.0.
    Valid durations stay cached until the file stat changes; unreadable results expire after 30 seconds.
    """
    try:
        resolved = Path(path).resolve()
        st = resolved.stat()
    except OSError:
        return None
    key = (str(resolved), st.st_size, st.st_mtime_ns, st.st_ino)
    now = time.monotonic()
    with _DURATION_CACHE_LOCK:
        cached = _DURATION_CACHE.get(key, _CACHE_MISS)
        if cached is not _CACHE_MISS:
            value, expires_at = cached  # type: ignore[misc]
            if expires_at is None or now < expires_at:
                return value
            _DURATION_CACHE.pop(key, None)

    duration: float | None = None
    try:
        val = float(speech_job._probe_audio_duration(resolved))
        if math.isfinite(val) and val > 0.0:
            duration = val
    except speech_job.SpeechJobError as exc:
        if exc.code == "audio_missing":
            try:
                info = probe_media(resolved)
                raw = (info.get("format") or {}).get("duration")
                if raw not in (None, "N/A"):
                    val = float(raw)
                    if math.isfinite(val) and val > 0.0:
                        duration = val
            except (ContractError, OSError, ValueError, TypeError, AttributeError) as inner_exc:
                LOGGER.warning("读取无音轨录像时长失败 err=%s", type(inner_exc).__name__)
                duration = None
        else:
            LOGGER.warning("读取音频时长失败 code=%s", exc.code)
    except (OSError, ValueError, TypeError) as exc:
        LOGGER.warning("解析音频时长失败 err=%s", type(exc).__name__)
        duration = None

    try:
        st_after = resolved.stat()
    except OSError:
        return duration
    if (
        st_after.st_size == st.st_size
        and st_after.st_mtime_ns == st.st_mtime_ns
        and st_after.st_ino == st.st_ino
    ):
        expires_at = None if duration is not None else (time.monotonic() + _DURATION_FAIL_CACHE_SECONDS)
        with _DURATION_CACHE_LOCK:
            if key not in _DURATION_CACHE and len(_DURATION_CACHE) >= _DURATION_CACHE_MAX:
                _DURATION_CACHE.pop(next(iter(_DURATION_CACHE)))
            _DURATION_CACHE[key] = (duration, expires_at)
    return duration


def _probe_duration(path: Path) -> float:
    dur = _cached_probe_duration(path)
    return dur if dur is not None else 0.0


def _resolve_fps(path: Path) -> float:
    try:
        info = probe_media(path)
    except (ContractError, OSError, ValueError, TypeError) as exc:
        LOGGER.warning("读取录像帧率失败 err=%s", type(exc).__name__)
        raise BatchError("frame_rate_unreadable") from exc
    streams = info.get("streams") if isinstance(info, Mapping) else None
    video = next((s for s in (streams or []) if isinstance(s, Mapping) and s.get("codec_type") == "video"), None)
    if video is None:
        raise BatchError("frame_rate_unreadable")
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = video.get(key)
        if raw in (None, "", "0/0", "N/A"):
            continue
        try:
            rate = Fraction(str(raw))
        except (ValueError, ZeroDivisionError, TypeError):
            continue
        val = float(rate)
        if math.isfinite(val) and 1.0 <= val <= 120.0:
            return round(val, 3)
    raise BatchError("frame_rate_unreadable")


def _build_delivery_spec(takes: Sequence[Mapping[str, JsonValue]]) -> JsonRecord:
    if not takes or not takes[0].get("path"):
        raise BatchError("frame_rate_unreadable")
    first_path = Path(takes[0]["path"])
    fps = _resolve_fps(first_path)
    total_sec = sum(float(t.get("seconds") or 0.0) for t in takes)
    return {
        "fps": fps,
        "target_duration_sec": max(1.0, round(total_sec, 3)),
        "hdr": False,
        "bit_depth": 8,
        "color_transfer": "bt709",
        "subtitle_mode": "track",
    }


def _editor_info(app: StudioApplication, project_id: str, editor_id: str | None = None) -> JsonRecord:
    if not editor_id:
        try:
            choice = app.video_editor_choice(project_id)
            editor_id = choice.get("editor") or "concat"
        except (OSError, ValueError, TypeError, KeyError, ProjectStoreError) as exc:
            LOGGER.warning("读取剪辑软件选择失败 err=%s", type(exc).__name__)
            editor_id = "concat"
    name = _EDITOR_NAMES.get(editor_id, editor_id)
    available = True
    reason = None
    if editor_id == "concat":
        try:
            from edit_backends.editors import concat_adapter
            concat_adapter._require_app(concat_adapter._app())
        except Exception as exc:
            available = False
            reason = str(exc) or "concat_unavailable"
    return {"id": editor_id, "name": name, "available": available, "reason": reason}


def _is_handoff_expired(delivered_at: str | None, event_path: Path) -> bool:
    ts = None
    if isinstance(delivered_at, str) and delivered_at.strip():
        raw = delivered_at.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            ts = dt.timestamp()
        except ValueError:
            ts = None
    if ts is None:
        try:
            ts = event_path.stat().st_mtime
        except OSError:
            return False
    return (time.time() - ts) > _SEVEN_DAYS_SECONDS


def _desk_take_clip_seconds(full_sec: float | None, start_ms: JsonValue, end_ms: JsonValue) -> float | None:
    if full_sec is None or isinstance(full_sec, bool) or not math.isfinite(full_sec) or full_sec <= 0.0:
        return None
    if start_ms is not None or end_ms is not None:
        s_sec = (float(start_ms) / 1000.0) if start_ms is not None else 0.0
        e_sec = (float(end_ms) / 1000.0) if end_ms is not None else full_sec
        return round(max(0.0, min(full_sec, e_sec) - s_sec), 3)
    return round(full_sec, 3)


def _has_positive_seconds(value: JsonValue) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0.0


def _require_billable_durations(takes: Sequence[Mapping[str, JsonValue]], bill_keys: Sequence[str]) -> None:
    wanted = set(bill_keys)
    for idx, take in enumerate(takes, 1):
        tkey = take.get("takeKey") or speech_job.take_key(take)
        if tkey not in wanted:
            continue
        sec = speech_job._take_seconds(take)
        if sec is None or not math.isfinite(sec) or sec <= 0.0:
            raw_no = take.get("no")
            take_no = raw_no if isinstance(raw_no, int) and not isinstance(raw_no, bool) and raw_no >= 1 else idx
            raise SpeechError(
                422,
                "duration_unreadable",
                _fail_reason_for("duration_unreadable", take_no=take_no)[0],
                take_no=take_no,
            )


def _refresh_local_missing_durations(takes: Sequence[Mapping[str, JsonValue]]) -> list[JsonRecord]:
    refreshed: list[dict[str, Any]] = []
    for take in takes:
        if _has_positive_seconds(take.get("seconds")):
            refreshed.append(dict(take))
            continue
        copy_t = dict(take)
        raw_path = copy_t.get("path")
        if isinstance(raw_path, str) and raw_path:
            secs = _cached_probe_duration(Path(raw_path))
            copy_t["seconds"] = round(secs, 3) if _has_positive_seconds(secs) else None
        refreshed.append(copy_t)
    return refreshed


def _resolve_desk_takes(project_root: Path, raw_takes: Sequence[Mapping[str, JsonValue]]) -> tuple[list[JsonRecord], SpeechError | None]:
    resolved_root = project_root.resolve()
    takes: list[dict[str, Any]] = []
    first_err: SpeechError | None = None
    for idx, item in enumerate(raw_takes, 1):
        ref = item.get("ref")
        expected_sha = item.get("sha256")
        exp_norm = expected_sha.strip().lower() if isinstance(expected_sha, str) else ""
        start_ms = item.get("startMs")
        end_ms = item.get("endMs")
        safe_ref = ref if isinstance(ref, str) else None
        display_name = Path(safe_ref).name if safe_ref else f"take-{idx}"

        target: Path | None = None
        if safe_ref and not Path(safe_ref).is_absolute():
            candidate = (resolved_root / safe_ref).resolve()
            if candidate.is_relative_to(resolved_root):
                target = candidate

        if first_err is not None:
            placeholder: dict[str, Any] = {
                "no": idx,
                "name": target.name if target is not None else display_name,
                "ref": safe_ref,
                "path": str(target) if target is not None else "",
                "sha256": exp_norm,
                "expectedSha256": exp_norm,
                "startMs": start_ms,
                "endMs": end_ms,
                "seconds": None,
                "state": "todo",
            }
            if exp_norm:
                placeholder["takeKey"] = speech_job.take_key(placeholder)
            takes.append(placeholder)
            continue

        err_code: str | None = None
        actual_sha = ""
        if target is None:
            err_code = "source_changed"
        elif not target.is_file():
            err_code = "source_missing"
        else:
            actual_sha = cached_file_sha256(target)
            if not exp_norm or actual_sha.lower() != exp_norm:
                err_code = "source_changed"

        if err_code is not None:
            reason, _ = _fail_reason_for(err_code, take_no=idx)
            first_err = SpeechError(409, err_code, reason, take_no=idx)
            bad_take: dict[str, Any] = {
                "no": idx,
                "name": target.name if target is not None else display_name,
                "ref": safe_ref,
                "path": str(target) if target is not None else "",
                "sha256": exp_norm,
                "expectedSha256": exp_norm,
                "startMs": start_ms,
                "endMs": end_ms,
                "seconds": None,
                "state": "failed",
                "error": err_code,
            }
            if exp_norm:
                bad_take["takeKey"] = speech_job.take_key(bad_take)
            takes.append(bad_take)
            continue

        assert target is not None
        full_sec = _cached_probe_duration(target)
        clip_sec = _desk_take_clip_seconds(full_sec, start_ms, end_ms)
        take: dict[str, Any] = {
            "no": idx,
            "name": target.name,
            "ref": safe_ref,
            "path": str(target),
            "sha256": actual_sha,
            "expectedSha256": exp_norm,
            "startMs": start_ms,
            "endMs": end_ms,
            "seconds": clip_sec,
            "state": "todo",
        }
        take["takeKey"] = speech_job.take_key(take)
        takes.append(take)
    return takes, first_err


def _recheck_desk_takes(ledger: Mapping[str, JsonValue]) -> list[JsonRecord]:
    """Re-verify desk takes before retry/quote; raises SpeechError with take_no on failure."""
    project_root = Path(ledger["projectDir"]).resolve()
    refreshed: list[dict[str, Any]] = []
    for idx, t in enumerate(ledger.get("takes") or [], 1):
        no = int(t.get("no") or idx)
        ref = t.get("ref")
        expected_sha = t.get("expectedSha256") or t.get("sha256")
        exp_norm = expected_sha.strip().lower() if isinstance(expected_sha, str) else ""
        if isinstance(ref, str) and ref:
            if Path(ref).is_absolute():
                raise SpeechError(409, "source_changed", _fail_reason_for("source_changed", take_no=no)[0], take_no=no)
            target = (project_root / ref).resolve()
            if not target.is_relative_to(project_root):
                raise SpeechError(409, "source_changed", _fail_reason_for("source_changed", take_no=no)[0], take_no=no)
        else:
            raw_path = t.get("path")
            if not isinstance(raw_path, str) or not raw_path:
                raise SpeechError(409, "source_missing", _fail_reason_for("source_missing", take_no=no)[0], take_no=no)
            target = Path(raw_path).resolve()
        if not target.is_file():
            raise SpeechError(409, "source_missing", _fail_reason_for("source_missing", take_no=no)[0], take_no=no)
        actual_sha = cached_file_sha256(target)
        if not exp_norm or actual_sha.lower() != exp_norm:
            raise SpeechError(409, "source_changed", _fail_reason_for("source_changed", take_no=no)[0], take_no=no)

        needs_fill = (
            not _has_positive_seconds(t.get("seconds"))
            or t.get("state") == "failed"
            or bool(t.get("error"))
            or not t.get("takeKey")
        )
        if needs_fill:
            copy_t = dict(t)
            full_sec = _cached_probe_duration(target)
            copy_t["name"] = target.name
            copy_t["path"] = str(target)
            copy_t["sha256"] = actual_sha
            copy_t["expectedSha256"] = exp_norm
            copy_t["seconds"] = _desk_take_clip_seconds(full_sec, copy_t.get("startMs"), copy_t.get("endMs"))
            copy_t["state"] = "todo"
            copy_t.pop("error", None)
            copy_t["takeKey"] = speech_job.take_key(copy_t)
            refreshed.append(copy_t)
        else:
            refreshed.append(dict(t))
    return refreshed


def _resolve_local_takes(app: StudioApplication, project_id: str, raw_takes: Sequence[Mapping[str, JsonValue]]) -> tuple[Path, list[JsonRecord]]:
    try:
        project_dir = app.store.local_workspace_path(project_id).resolve()
    except ProjectStoreError as exc:
        raise SpeechError(422, "no_takes", "还没选好录好的视频") from exc
    if not raw_takes:
        raise SpeechError(422, "no_takes", "请先挑录好的视频")
    asset_index = None
    takes: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_takes, 1):
        if "name" in item:
            name = item.get("name")
            if not isinstance(name, str) or not name or "/" in name or "\\" in name or name in {".", ".."}:
                raise SpeechError(422, "no_takes", "找不到挑的这段视频")
            target = (project_dir / name).resolve()
            if not target.is_relative_to(project_dir) or not target.is_file():
                raise SpeechError(422, "no_takes", "找不到挑的这段视频")
        elif "assetId" in item:
            from intake import asset_library_index
            if asset_index is None:
                try:
                    asset_index = app.load_asset_index()
                except Exception as exc:
                    raise SpeechError(503, "speech_unreadable", "读不到素材库索引") from exc
            asset = asset_library_index.get_asset(asset_index, str(item["assetId"]))
            if not asset:
                raise SpeechError(422, "no_takes", "找不到挑的这段视频")
            ver_no = item.get("version")
            ver = next((v for v in asset.get("versions") or [] if ver_no is None or v.get("version") == ver_no), None)
            if not ver:
                raise SpeechError(422, "no_takes", "找不到这一版视频")
            target = None
            for loc in ver.get("locations") or []:
                raw_path = loc.get("path") if isinstance(loc, dict) else None
                if isinstance(raw_path, str) and Path(raw_path).is_file():
                    target = Path(raw_path).resolve()
                    break
            if target is None:
                candidate = (project_dir / str(asset.get("filename") or "")).resolve()
                if candidate.is_relative_to(project_dir) and candidate.is_file():
                    target = candidate
            if target is None:
                raise SpeechError(422, "no_takes", "这段视频暂时读不到")
        else:
            raise SpeechError(422, "no_takes", "请先挑录好的视频")
        sha = cached_file_sha256(target)
        secs = _cached_probe_duration(target)
        take = {
            "no": idx,
            "name": target.name,
            "path": str(target),
            "sha256": sha,
            "startMs": None,
            "endMs": None,
            "seconds": round(secs, 3) if _has_positive_seconds(secs) else None,
            "state": "todo",
        }
        take["takeKey"] = speech_job.take_key(take)
        takes.append(take)
    return project_dir, takes


def _list_candidates(app: StudioApplication, project_id: str) -> list[JsonRecord]:
    try:
        project_dir = app.store.local_workspace_path(project_id).resolve()
    except ProjectStoreError:
        return []
    items: list[dict[str, Any]] = []
    try:
        files = sorted(p for p in project_dir.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_SUFFIXES)
    except OSError:
        return []
    for fp in files:
        try:
            size_mb = round(fp.stat().st_size / (1024 * 1024), 2)
        except OSError:
            continue
        dur = _cached_probe_duration(fp)
        row: dict[str, Any] = {
            "name": fp.name,
            "seconds": round(dur, 3) if dur is not None else None,
            "sizeMb": size_mb,
            "assetId": None,
            "version": None,
            "thumb": None,
        }
        if dur is None:
            row["durationUnreadable"] = True
            row["reason"] = "没读到这段录像的时长"
        items.append(row)
    return items


def _new_ledger(
    *,
    project_id: str,
    line: str,
    takes: list[JsonRecord],
    editor: str,
    project_dir: Path,
    media_root: Path,
    script_snapshot: JsonRecord,
    job_id: str | None = None,
    request_id: str | None = None,
    binding: JsonRecord | None = None,
    workspace: Path | None = None,
    delivered_at: str | None = None,
    desk_expired: bool = False,
    state: str = "idle",
) -> JsonRecord:
    now = utc_now_iso()
    return {
        "schema": LEDGER_SCHEMA,
        "runId": f"sp_{secrets.token_hex(8)}",
        "projectId": project_id,
        "line": line,
        "jobId": job_id,
        "requestId": request_id,
        "binding": binding,
        "editor": editor,
        "workspace": str(workspace) if workspace is not None else None,
        "projectDir": str(project_dir),
        "mediaRoot": str(media_root),
        "state": state,
        "version": 0,
        "pendingVersion": None,
        "takes": takes,
        "approved": None,
        "ask": None,
        "fail": None,
        "progress": None,
        "scriptSnapshot": script_snapshot,
        "scriptText": _script_text_from_snapshot(script_snapshot),
        "decisions": {},
        "retakeBindings": {},
        "pendingDecisions": None,
        "pendingRetakeBindings": None,
        "pendingScriptSnapshot": None,
        "pendingScriptText": None,
        "first": None,
        "sound": None,
        "listen": [],
        "cuts": [],
        "handledCount": 0,
        "buildSwap": None,
        "deskExpired": desk_expired,
        "deskOpenUrl": None,
        "stopRequested": False,
        "autoStartQueued": False,
        "queuedAt": None,
        "handoffSig": None,
        "refining": False,
        "deskJobId": None,
        "exportPending": False,
        "deliveredAt": delivered_at,
        "createdAt": now,
        "updatedAt": now,
    }


def _quote_digest(
    keys: Sequence[str],
    *,
    ack_double: bool = False,
    reask_tokens: Mapping[str, str] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "keys": sorted(keys),
        "price": FUN_ASR_YUAN_PER_SECOND,
        "ackDouble": bool(ack_double),
    }
    if reask_tokens:
        payload["reaskTokens"] = {k: str(v) for k, v in sorted(reask_tokens.items())}
    return stable_json_hash(payload)


def _cap_for_keys(takes: Sequence[Mapping[str, JsonValue]], keys: Sequence[str]) -> tuple[float, int, float]:
    wanted = set(keys)
    seen: set[str] = set()
    total_sec = 0.0
    for t in takes:
        k = t.get("takeKey") or speech_job.take_key(t)
        if k in wanted and k not in seen:
            seen.add(k)
            total_sec += float(t.get("seconds") or 0.0)
    total_sec = round(total_sec, 3)
    minutes = math.ceil(total_sec / 60.0) if total_sec > 0 else 0
    return speech_job._cap_yuan(total_sec), minutes, total_sec


def _write_non_concat_suggest(app: StudioApplication, ledger: JsonRecord) -> None:
    run_dir = _run_dir_for(ledger)
    if run_dir is not None:
        run_dir.mkdir(parents=True, exist_ok=True)
        suggest = {
            "schema": 1,
            "jobId": ledger.get("jobId"),
            "projectId": ledger["projectId"],
            "editor": ledger.get("editor"),
            "takes": [
                {"no": t["no"], "name": t["name"], "sha256": t["sha256"],
                 "startMs": t.get("startMs"), "endMs": t.get("endMs")}
                for t in ledger["takes"]
            ],
            "script": ledger.get("scriptText") or "",
        }
        write_json_atomic(
            run_dir / "native-suggest.json",
            suggest,
            mode=_LEDGER_MODE,
            fsync=True,
            random_temp=True,
            cleanup="error",
        )
    _desk_gate_write(app, ledger, state="release", steps=[
        {"step": "editor", "status": "completed", "failureCode": None},
    ])
    ledger["state"] = "idle"
    ledger["fail"] = None
    _write_ledger(app, ledger)


def _sync_ask_from_store(app: StudioApplication, ledger: JsonRecord) -> tuple[str, JsonRecord | None]:
    ask_info = ledger.get("ask")
    if not isinstance(ask_info, dict) or not ask_info.get("askId"):
        return ledger.get("state") or "idle", None
    try:
        record = approvals.read_ask(_state_dir(app), ask_info["askId"])
    except DeskError as exc:
        if exc.code == "ask_unreadable":
            return ledger.get("state") or "asking", {**ask_info, "state": "pending"}
        return ledger.get("state") or "asking", None
    now = time.time()
    rec_state = record["state"]
    if rec_state == "pending":
        if now >= record["expiresAt"]:
            return "expired", {
                "askId": ask_info["askId"],
                "takes": ask_info.get("takes", 0),
                "minutes": ask_info.get("minutes", 0),
                "cap": ask_info.get("cap", 0.0),
                "via": ask_info.get("via", _VIA_LABEL),
                "state": "expired",
            }
        return "asking", {
            "askId": ask_info["askId"],
            "takes": ask_info.get("takes", 0),
            "minutes": ask_info.get("minutes", 0),
            "cap": ask_info.get("cap", 0.0),
            "via": ask_info.get("via", _VIA_LABEL),
            "state": "pending",
        }
    if rec_state == "rejected":
        return "idle", {
            "askId": ask_info["askId"],
            "takes": ask_info.get("takes", 0),
            "minutes": ask_info.get("minutes", 0),
            "cap": ask_info.get("cap", 0.0),
            "via": ask_info.get("via", _VIA_LABEL),
            "state": "declined",
        }
    return ledger.get("state") or "asking", None


def _take_states_view(app: StudioApplication, ledger: Mapping[str, JsonValue]) -> list[JsonRecord]:
    rdir = _receipts_dir(app)
    rows: list[dict[str, Any]] = []
    for t in ledger.get("takes") or []:
        tkey = t.get("takeKey") or (speech_job.take_key(t) if t.get("sha256") else None)
        state = t.get("state") or "todo"
        receipt = None
        if tkey:
            try:
                receipt = speech_job.read_receipt(rdir, tkey)
            except speech_job.SpeechJobError:
                receipt = None
        if receipt is not None:
            rstate = receipt["state"]
            if rstate == "done":
                state = "done"
            elif rstate == "submitted":
                state = "submitted"
            elif rstate == "submitting":
                # A crashed submitting receipt (no live flock) is unknown, not submitted.
                state = "submitted" if (state != "unknown" and tkey and speech_job._is_take_locked(rdir, tkey)) else "unknown"
            elif rstate == "unknown":
                state = "unknown"
            elif rstate == "failed":
                state = "failed"
        raw_sec = t.get("seconds")
        row: dict[str, Any] = {
            "no": t["no"],
            "name": t["name"],
            "seconds": round(float(raw_sec), 3) if raw_sec is not None else None,
            "state": state,
        }
        if t.get("note"):
            row["note"] = t["note"]
        err_val = t.get("error") or (receipt.get("error") if receipt is not None and receipt.get("state") == "failed" else None)
        if err_val:
            row["error"] = err_val
        rows.append(row)
    return rows


def _fmt_taipei_hhmm(raw_iso: JsonValue) -> str | None:
    if not isinstance(raw_iso, str) or not raw_iso.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw_iso.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_TAIPEI_TZ).strftime("%H:%M")


def _thumb_file_exists(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return not stat.S_ISLNK(info.st_mode) and stat.S_ISREG(info.st_mode) and info.st_size > 0


def _extract_frame_jpeg(src: Path, dest: Path) -> bool:
    for seek in ("0.5", "0"):
        cmd = [
            "ffmpeg", "-y", "-v", "error", "-nostdin",
            "-ss", seek, "-i", str(src),
            "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "5",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-",
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            LOGGER.warning("生成口播小图失败 err=%s", type(exc).__name__)
            return False
        if proc.returncode == 0 and proc.stdout:
            try:
                write_bytes_atomic(dest, proc.stdout, random_temp=True, cleanup="always", mode=0o600)
                return True
            except OSError as exc:
                LOGGER.warning("保存口播小图失败 err=%s", type(exc).__name__)
                return False
    return False


def _schedule_thumb_job(src: Path, dest: Path) -> None:
    if _thumb_file_exists(dest):
        return
    try:
        st = src.lstat()
    except OSError:
        return
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return
    key = (str(dest), st.st_size, st.st_mtime_ns, st.st_ino)
    with _GLOBAL_GUARD:
        if key in _THUMB_STATE:
            return
        if len(_THUMB_STATE) >= _THUMB_STATE_MAX:
            _THUMB_STATE.pop(next(iter(_THUMB_STATE)))
        _THUMB_STATE[key] = "pending"

    def worker() -> None:
        ok = _extract_frame_jpeg(src, dest)
        with _GLOBAL_GUARD:
            _THUMB_STATE[key] = "done" if ok else "failed"

    threading.Thread(target=worker, name="speech-thumb", daemon=True).start()


def _resolve_step_images(app: StudioApplication, project_id: str, ledger: Mapping[str, JsonValue], *, schedule: bool = True) -> dict[str, str | None]:
    run_id = ledger.get("runId")
    if not isinstance(run_id, str) or not _is_valid_run_id(run_id):
        return {"sent": None, "received": None, "refine": None}
    mdir = _media_dir(app, project_id, run_id)
    takes = [t for t in (ledger.get("takes") or []) if isinstance(t, Mapping) and t.get("path")]
    first_take_src = Path(str(takes[0]["path"])) if takes else None
    last_take_src = Path(str(takes[-1]["path"])) if takes else None
    same_take = first_take_src is not None and last_take_src is not None and first_take_src == last_take_src

    sent_url: str | None = None
    recv_url: str | None = None
    refine_url: str | None = None

    first_take_dest = mdir / "thumb-first-take.jpg"
    if first_take_src is not None:
        if _thumb_file_exists(first_take_dest):
            recv_url = f"/api/projects/{project_id}/speech/{run_id}/thumb-first-take.jpg"
        elif schedule:
            _schedule_thumb_job(first_take_src, first_take_dest)

    if last_take_src is not None:
        if same_take:
            sent_url = recv_url
        else:
            last_take_dest = mdir / "thumb-last-take.jpg"
            if _thumb_file_exists(last_take_dest):
                sent_url = f"/api/projects/{project_id}/speech/{run_id}/thumb-last-take.jpg"
            elif schedule:
                _schedule_thumb_job(last_take_src, last_take_dest)

    version = int(ledger.get("version") or 0)
    if isinstance(ledger.get("first"), Mapping) and version >= 1:
        first_vid_src = mdir / f"first-{version}.mp4"
        first_vid_dest = mdir / f"thumb-first-v{version}.jpg"
        if _thumb_file_exists(first_vid_dest):
            refine_url = f"/api/projects/{project_id}/speech/{run_id}/thumb-first.jpg?v={version}"
        elif schedule:
            _schedule_thumb_job(first_vid_src, first_vid_dest)

    return {"sent": sent_url, "received": recv_url, "refine": refine_url}


_RECEIVING_LOCK = threading.Lock()


def _receiving_map(app: StudioApplication) -> dict[tuple[str, str], JsonRecord]:
    table = getattr(app, "_speech_receiving", None)
    if not isinstance(table, dict):
        table = {}
        setattr(app, "_speech_receiving", table)
    return table


def get_receiving(app: StudioApplication, project_id: str, run_id: str | None) -> JsonRecord | None:
    if not project_id or not run_id:
        return None
    with _RECEIVING_LOCK:
        entry = _receiving_map(app).get((project_id, run_id))
        return dict(entry) if isinstance(entry, dict) else None


def _acquire_receiving(app: StudioApplication, project_id: str, run_id: str) -> bool:
    with _RECEIVING_LOCK:
        table = _receiving_map(app)
        key = (project_id, run_id)
        if key in table:
            return False
        table[key] = {"stage": "choosing", "percent": 0}
        return True


def _set_receiving(app: StudioApplication, project_id: str, run_id: str, *, stage: str, percent: int) -> None:
    clamped = max(0, min(100, int(percent)))
    with _RECEIVING_LOCK:
        _receiving_map(app)[(project_id, run_id)] = {"stage": stage, "percent": clamped}


def _clear_receiving(app: StudioApplication, project_id: str, run_id: str) -> None:
    with _RECEIVING_LOCK:
        _receiving_map(app).pop((project_id, run_id), None)


def _run_project_root_for(ledger: Mapping[str, JsonValue]) -> Path | None:
    if ledger.get("line") == "desk":
        run_dir = _run_dir_for(ledger)
        return run_dir.resolve() if run_dir is not None else None
    project_dir = ledger.get("projectDir")
    run_id = ledger.get("runId")
    if isinstance(project_dir, str) and project_dir and isinstance(run_id, str) and run_id:
        return (Path(project_dir).resolve() / "draft-project" / "speech" / run_id).resolve()
    return None


def _failed_film_reason(record: Mapping[str, JsonValue]) -> str:
    for item in record.get("checks") or []:
        if isinstance(item, Mapping) and item.get("status") == "fail":
            detail = str(item.get("detail") or item.get("title") or "").strip()
            if detail:
                return detail
    return "检查没通过"


def _films_info(app: StudioApplication, project_id: str, ledger: Mapping[str, JsonValue] | None) -> JsonRecord:
    if ledger is None:
        return {"count": 0, "lastVersionId": None, "seconds": None, "lastState": None}
    try:
        listed = film_store.list_films(Path(app.store.state_dir), project_id=project_id)
    except (film_store.FilmStoreError, OSError) as exc:
        LOGGER.warning("speech.films_read_failed project=%s error=%s", project_id, type(exc).__name__)
        return {"count": None, "lastVersionId": None, "seconds": None, "lastState": None, "unreadable": True}
    versions = listed.get("versions") if isinstance(listed, Mapping) else None
    if not isinstance(versions, list):
        return {"count": None, "lastVersionId": None, "seconds": None, "lastState": None, "unreadable": True}

    run_root = _run_project_root_for(ledger)
    ticket_export_ids: set[str] = set()
    ticket_version_ids: set[str] = set()
    if versions:
        try:
            tickets = tickets_for(app, project_id)
        except ExportTicketError as exc:
            LOGGER.warning("speech.tickets_read_failed project=%s code=%s", project_id, exc.code)
            return {"count": None, "lastVersionId": None, "seconds": None, "lastState": None, "unreadable": True}
        if run_root is not None:
            for ticket in tickets:
                raw_dir = ticket.get("projectDir")
                if not isinstance(raw_dir, str) or not raw_dir:
                    continue
                try:
                    tdir = Path(raw_dir).resolve()
                    under = tdir == run_root or tdir.is_relative_to(run_root)
                except (OSError, ValueError):
                    under = False
                if under:
                    eid = ticket.get("exportId")
                    if isinstance(eid, str) and eid:
                        ticket_export_ids.add(eid)
                    vid = ticket.get("versionId")
                    if isinstance(vid, str) and vid:
                        ticket_version_ids.add(vid)

    run_id = str(ledger.get("runId") or "")
    job_id = ledger.get("jobId") if ledger.get("line") == "desk" and isinstance(ledger.get("jobId"), str) and ledger.get("jobId") else None
    manual_prefix = f"manual-{run_id}-" if run_id else ""

    matched: list[Mapping[str, Any]] = []
    for ver in versions:
        if not isinstance(ver, Mapping):
            continue
        state = str(ver.get("state") or "")
        if state in {"checking", "pending_check"}:
            continue
        origin = ver.get("origin") if isinstance(ver.get("origin"), Mapping) else {}
        origin_ident = origin.get("identity") if isinstance(origin.get("identity"), Mapping) else {}
        origin_job = origin_ident.get("jobId") if isinstance(origin_ident.get("jobId"), str) else None
        export_id = str(ver.get("exportId") or origin.get("exportId") or "")
        version_id = str(ver.get("versionId") or "")

        belongs = False
        if job_id is not None and origin_job == job_id:
            belongs = True
        elif manual_prefix and export_id.startswith(manual_prefix):
            belongs = True
        elif (export_id and export_id in ticket_export_ids) or (version_id and version_id in ticket_version_ids):
            if job_id is None or origin_job in (None, job_id):
                belongs = True
        if belongs:
            matched.append(ver)

    if not matched:
        return {"count": 0, "lastVersionId": None, "seconds": None, "lastState": None}

    newest = matched[0]
    raw_dur = newest.get("durationSeconds")
    seconds = (
        float(raw_dur)
        if isinstance(raw_dur, (int, float)) and not isinstance(raw_dur, bool) and float(raw_dur) > 0
        else None
    )
    last_state = str(newest.get("state") or "") or None
    out: dict[str, Any] = {
        "count": len(matched),
        "lastVersionId": newest.get("versionId") if isinstance(newest.get("versionId"), str) else None,
        "seconds": seconds,
        "lastState": last_state,
    }
    ver_no = newest.get("versionNumber")
    if isinstance(ver_no, int) and not isinstance(ver_no, bool) and ver_no >= 1:
        out["lastNumber"] = ver_no
    if last_state in {"failed", "check_failed"}:
        out["lastFailReason"] = _failed_film_reason(newest)
    return out


def _steps_view(
    ledger: Mapping[str, JsonValue],
    effective_state: str,
    *,
    line: str,
    script_ver: int,
    refining: bool,
    step_images: Mapping[str, str | None] | None = None,
    films: Mapping[str, JsonValue] | None = None,
    deliver: Mapping[str, JsonValue] | None = None,
) -> list[JsonRecord]:
    imgs = step_images or {}
    is_empty = effective_state == "empty"
    has_first = bool(ledger.get("first")) and not is_empty
    first_meta = ledger.get("first") if isinstance(ledger.get("first"), Mapping) else {}
    built_hhmm = _fmt_taipei_hhmm(first_meta.get("builtAt") or first_meta.get("createdAt"))
    first_note = (f"{built_hhmm} 自动剪好" if built_hhmm else "自动剪好") if has_first else "准备第一版"
    first_state = "todo" if is_empty else ("done" if has_first else ("now" if effective_state in {"sound", "asking", "words", "building"} else "todo"))

    films_unreadable = bool(isinstance(films, Mapping) and films.get("unreadable"))
    raw_count = films.get("count") if isinstance(films, Mapping) else 0
    film_count = int(raw_count) if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count > 0 else 0
    has_films = (not is_empty) and (not films_unreadable) and film_count > 0

    if is_empty:
        refine_state, refine_note = "todo", "还没打开"
    elif has_films:
        refine_state, refine_note = "done", f"导出了 {film_count} 版"
    elif refining:
        refine_state, refine_note = "now", "精修中"
    elif has_first:
        refine_state, refine_note = "now", "在等你"
    else:
        refine_state, refine_note = "todo", "还没打开"

    recv_hhmm = _fmt_taipei_hhmm(ledger.get("createdAt"))
    if line == "desk":
        sent_hhmm = _fmt_taipei_hhmm(ledger.get("deliveredAt"))
        sent_note = f"策划台，{sent_hhmm}" if sent_hhmm else "策划台"
        recv_note = f"{recv_hhmm} 放进作品" if recv_hhmm else "放进作品"
        return_state, return_note = "todo", "你点了才传"
        watch_state, watch_note = "todo", "在策划台看"
        if not is_empty and films_unreadable and has_first:
            return_state, return_note = "unreadable", "成片没读到"
        elif has_films:
            d_state = str(deliver.get("state") or "") if isinstance(deliver, Mapping) else ""
            if d_state in {"sending", "waiting"}:
                return_state, return_note = "now", "正在交回"
            elif d_state == "delivered":
                d_hhmm = _fmt_taipei_hhmm(deliver.get("at") if isinstance(deliver, Mapping) else None)
                return_state, return_note = "done", (f"{d_hhmm} 交回了" if d_hhmm else "交回了")
                watch_state, watch_note = "now", "在策划台看"
            elif d_state == "failed":
                return_state, return_note = "now", "没交成"
            else:
                return_state, return_note = "now", "等你点交回"
        return [
            {"key": "sent", "state": "todo" if is_empty else "done", "note": sent_note, "image": None if is_empty else imgs.get("sent")},
            {"key": "received", "state": "todo" if is_empty else "done", "note": recv_note, "image": None if is_empty else imgs.get("received")},
            {"key": "first", "state": first_state, "note": first_note, "image": None},
            {"key": "refine", "state": refine_state, "note": refine_note, "image": None if is_empty else imgs.get("refine")},
            {"key": "return", "state": return_state, "note": return_note, "image": None},
            {"key": "watch", "state": watch_state, "note": watch_note, "image": None},
        ]
    takes_done = bool(ledger.get("takes")) and not is_empty
    takes_note = (f"{recv_hhmm} 放进作品" if recv_hhmm else "放进作品") if takes_done else "等挑视频"
    film_step_state, film_step_note = "todo", "导出后存成一版"
    if not is_empty and films_unreadable and has_first:
        film_step_state, film_step_note = "unreadable", "成片没读到"
    elif has_films:
        film_step_state, film_step_note = "done", f"{film_count} 版"
    return [
        {"key": "script", "state": "todo" if is_empty else "done", "note": f"口播稿第 {script_ver} 版", "image": None},
        {"key": "takes", "state": "todo" if is_empty else ("done" if takes_done else "now"), "note": takes_note, "image": None if is_empty else imgs.get("received")},
        {"key": "first", "state": first_state, "note": first_note, "image": None},
        {"key": "refine", "state": refine_state, "note": refine_note, "image": None if is_empty else imgs.get("refine")},
        {"key": "film", "state": film_step_state, "note": film_step_note, "image": None},
    ]


def _double_charge_info(takes_view: Sequence[Mapping[str, JsonValue]]) -> JsonRecord | None:
    unknowns = [t for t in takes_view if t.get("state") == "unknown"]
    if not unknowns:
        return None
    take_nos = [int(t["no"]) for t in unknowns if t.get("no") is not None]
    total_sec = sum(
        float(t["seconds"])
        for t in unknowns
        if isinstance(t.get("seconds"), (int, float))
        and not isinstance(t.get("seconds"), bool)
        and float(t["seconds"]) > 0
    )
    cap = speech_job._cap_yuan(total_sec) if total_sec > 0 else 0.01
    return {"takeNos": take_nos, "cap": cap}


def _build_show_payload(
    app: StudioApplication,
    project_id: str,
    ledger: JsonRecord | None,
    *,
    unreadable_runs: int = 0,
) -> JsonRecord:
    project = _validate_project(app, project_id)
    script_unreadable = False
    if ledger is None:
        current_script = _read_script_snapshot(app, project_id)
        script_ver = current_script["version"]
    else:
        try:
            current_script = _read_script_snapshot(app, project_id)
            script_ver = current_script["version"]
        except SpeechError as exc:
            if exc.code == "project_not_found":
                raise
            current_script = None
            script_unreadable = True
            snap = ledger.get("scriptSnapshot") or {}
            script_ver = int(snap.get("version") or 1)
    films_info = _films_info(app, project_id, ledger)
    group = str(project.get("platform") or "")

    if ledger is None:
        candidates = _list_candidates(app, project_id)
        has_script = bool(current_script and current_script["segments"])
        state = "pick" if (candidates or has_script) else "empty"
        return {
            "projectId": project_id,
            "title": str(project.get("title") or ""),
            "group": group,
            "line": "local",
            "runId": None,
            "version": 0,
            "state": state,
            "readAt": utc_now_iso(),
            "steps": _steps_view({}, state, line="local", script_ver=script_ver, refining=False),
            "progress": None,
            "queue": None,
            "ask": None,
            "fail": None,
            "takes": [],
            "candidates": candidates,
            "first": None,
            "sound": None,
            "listen": [],
            "cuts": [],
            "handledCount": 0,
            "script": {"version": script_ver, "changed": None},
            "editor": _editor_info(app, project_id),
            "films": films_info,
            "receiving": None,
            "desk": {"canReturn": False, "expired": False, "openUrl": None},
            "unreadableRuns": int(unreadable_runs),
            "doubleCharge": None,
        }

    refining = _is_refining(ledger)
    effective_state = ledger.get("state") or "idle"
    ask_view = None
    if effective_state == "asking":
        effective_state, ask_view = _sync_ask_from_store(app, ledger)
    if refining and effective_state == "ready":
        effective_state = "refining"

    snapshot = ledger.get("scriptSnapshot")
    script_changed = None
    if current_script is not None and snapshot and int(snapshot.get("version") or 0) != script_ver:
        script_changed = {
            "toVersion": script_ver,
            "lines": _diff_script(snapshot, current_script),
            "canRecut": not refining,
        }

    first_info = None
    sound_info = None
    run_id = ledger["runId"]
    version = int(ledger.get("version") or 0)
    step_images = _resolve_step_images(app, project_id, ledger, schedule=True)
    if isinstance(ledger.get("first"), dict) and version >= 1:
        f = ledger["first"]
        first_info = {
            "no": f.get("no", version),
            "seconds": f.get("seconds", 0.0),
            "sourceSeconds": f.get("sourceSeconds", 0.0),
            "previewUrl": f"/api/projects/{project_id}/speech/{run_id}/first.mp4?v={version}",
            "posterUrl": step_images.get("refine"),
            "removed": f.get("removed", {"pauses": 0, "retakes": 0}),
            "stale": bool(script_changed),
        }
    if isinstance(ledger.get("sound"), dict) and version >= 1:
        s = ledger["sound"]
        sound_info = {
            "url": f"/api/projects/{project_id}/speech/{run_id}/sound.m4a?v={version}",
            "seconds": s.get("seconds", 0.0),
            "bars": s.get("bars", []),
        }

    script_info: dict[str, Any] = {"version": script_ver, "changed": script_changed}
    if script_unreadable:
        script_info["unreadable"] = True

    fail_out: dict[str, Any] | None = None
    if isinstance(ledger.get("fail"), dict):
        fail_out = dict(ledger["fail"])
        fail_code = str(fail_out.get("code") or "operation_failed")
        default_reason, default_next = _fail_reason_for(fail_code, take_no=fail_out.get("takeNo"))
        if not fail_out.get("reason") or fail_out.get("reason") == fail_code:
            fail_out["reason"] = default_reason
        if not fail_out.get("next"):
            fail_out["next"] = default_next

    line = ledger["line"]
    takes_view = _take_states_view(app, ledger)
    deliver_info: Mapping[str, Any] | None = None
    if (
        line == "desk"
        and effective_state != "empty"
        and not films_info.get("unreadable")
        and isinstance(films_info.get("count"), int)
        and films_info["count"] > 0
    ):
        deliver_info = film_submit.deliver_state(app, project_id)
    receiving_info = get_receiving(app, project_id, run_id)
    payload: dict[str, Any] = {
        "projectId": project_id,
        "title": str(project.get("title") or ""),
        "group": group,
        "line": line,
        "runId": run_id,
        "version": version,
        "state": effective_state,
        "readAt": utc_now_iso(),
        "steps": _steps_view(
            ledger,
            effective_state,
            line=line,
            script_ver=script_ver,
            refining=refining,
            step_images=step_images,
            films=films_info,
            deliver=deliver_info,
        ),
        "progress": ledger.get("progress"),
        "queue": _compute_queue_info(app, ledger),
        "ask": ask_view,
        "fail": fail_out,
        "reason": fail_out.get("reason") if fail_out is not None else None,
        "takes": takes_view,
        "candidates": [],
        "first": first_info,
        "sound": sound_info,
        "listen": list(ledger.get("listen") or []),
        "cuts": list(ledger.get("cuts") or []),
        "handledCount": int(ledger.get("handledCount") or 0),
        "script": script_info,
        "editor": _editor_info(app, project_id, ledger.get("editor")),
        "films": films_info,
        "receiving": receiving_info,
        "desk": {
            "canReturn": line == "desk",
            "expired": bool(ledger.get("deskExpired")),
            "openUrl": ledger.get("deskOpenUrl"),
        },
        "unreadableRuns": int(unreadable_runs),
        "doubleCharge": _double_charge_info(takes_view),
    }
    if effective_state == "building":
        pending_decisions = ledger.get("pendingDecisions")
        confirmed_decisions = ledger.get("decisions") or {}
        if isinstance(pending_decisions, Mapping):
            pending_count = sum(
                1 for cid, action in pending_decisions.items()
                if confirmed_decisions.get(cid) != action
            )
        else:
            pending_count = 0
        payload["pendingCount"] = pending_count
    return payload


def _update_progress(app: StudioApplication, ledger: JsonRecord, *, step: str, done: int, total: int, seconds: float = 0.0,
                     report_progress=None, take_updates: dict[int, JsonRecord] | None = None) -> None:
    progress = {"step": step, "done": done, "total": total, "seconds": round(float(seconds), 1)}
    ledger["progress"] = progress

    def apply(fresh: JsonRecord) -> None:
        fresh["progress"] = progress
        if take_updates:
            for idx, patch in take_updates.items():
                if 0 <= idx < len(fresh["takes"]):
                    for k, v in patch.items():
                        if v is _DELETE:
                            fresh["takes"][idx].pop(k, None)
                        else:
                            fresh["takes"][idx][k] = v

    fresh = _mutate_ledger(app, ledger["projectId"], ledger["runId"], apply)
    ledger["takes"] = fresh["takes"]
    ledger["stopRequested"] = bool(fresh.get("stopRequested"))
    if callable(report_progress):
        try:
            report_progress(step=step, done=done, total=total, seconds=round(float(seconds), 1))
        except (OSError, DeskError, jobs.JobError, ValueError, TypeError, RuntimeError) as exc:
            run_id = str(ledger.get("runId") or "")
            should_log = False
            with _GLOBAL_GUARD:
                if run_id not in _PROGRESS_WARNED_RUNS:
                    _PROGRESS_WARNED_RUNS.add(run_id)
                    should_log = True
            if should_log:
                LOGGER.warning("更新口播进度失败 run=%s err=%s", run_id, type(exc).__name__)


_DELETE = object()


def _is_stopped(app: StudioApplication, run_id: str, exec_ctx: JsonRecord | None, *, project_id: str | None = None) -> bool:
    if _stop_event(app, run_id).is_set():
        return True
    if exec_ctx and callable(exec_ctx.get("should_stop")) and exec_ctx["should_stop"]():
        return True
    if project_id:
        try:
            fresh = _load_run(app, project_id, run_id)
            if fresh.get("stopRequested"):
                return True
        except SpeechError:
            pass
    return False


def _take_key_of(take: Mapping[str, JsonValue]) -> str:
    return take.get("takeKey") or speech_job.take_key(take)


def _approved_keys_of(ledger: Mapping[str, JsonValue] | None) -> set[str]:
    if not isinstance(ledger, Mapping):
        return set()
    approved = ledger.get("approved")
    if not isinstance(approved, Mapping):
        return set()
    return {str(k) for k in (approved.get("keys") or []) if isinstance(k, str) and k}


def _charged_retry_approved(approved: Mapping[str, JsonValue] | None, key: str, token: str | None) -> bool:
    if not isinstance(approved, Mapping) or not token:
        return False
    tokens = approved.get("chargedRetryTokens")
    if not isinstance(tokens, Mapping):
        return False
    used = set(approved.get("chargedRetryUsed") or [])
    return key not in used and tokens.get(key) == token


def _reask_tokens_for(q: Mapping[str, JsonValue], bill_keys: Sequence[str]) -> dict[str, str]:
    raw_tokens = q.get("reaskTokens")
    if not isinstance(raw_tokens, Mapping):
        return {}
    wanted = set(bill_keys)
    return {str(k): str(v) for k, v in raw_tokens.items() if k in wanted and isinstance(v, str) and v}


def _charged_retry_note(takes: Sequence[Mapping[str, JsonValue]], reask_keys: Sequence[str]) -> str:
    wanted = set(reask_keys)
    take_nos: list[int] = []
    for t in takes:
        k = _take_key_of(t)
        if k in wanted and t.get("no") is not None:
            take_nos.append(int(t["no"]))
    cap, _, _ = _cap_for_keys(takes, reask_keys)
    seg = f"第 {'、'.join(str(n) for n in take_nos)} 段" if take_nos else "这几段"
    return f"{seg}转过一次，不能用，再转一次可能多花 {cap:.2f} 元"


def _consume_charged_retry(app: StudioApplication, project_id: str, run_id: str, tkey: str, token: str) -> bool:
    """Persistently consume one take's charged-failed retry approval BEFORE calling submit."""
    consumed = {"ok": False}

    def apply(fresh: JsonRecord) -> None:
        approved = fresh.get("approved")
        if not isinstance(approved, dict):
            return
        tokens = approved.get("chargedRetryTokens")
        if not isinstance(tokens, dict):
            return
        used_list = list(approved.get("chargedRetryUsed") or [])
        if tkey in used_list or tokens.get(tkey) != token:
            return
        tokens = {k: v for k, v in tokens.items() if k != tkey}
        used_list.append(tkey)
        approved["chargedRetryTokens"] = tokens
        approved["chargedRetryUsed"] = used_list
        fresh["approved"] = approved
        consumed["ok"] = True

    _mutate_ledger(app, project_id, run_id, apply)
    return consumed["ok"]


def _unapproved_keys(
    ledger: Mapping[str, JsonValue] | None,
    q: Mapping[str, JsonValue],
    *,
    ack_double: bool,
) -> tuple[list[str], list[str]]:
    approved_keys = _approved_keys_of(ledger)
    approved = ledger.get("approved") if isinstance(ledger, Mapping) else None
    reask_set = set(q.get("reask") or [])
    reask_tokens = q.get("reaskTokens") if isinstance(q.get("reaskTokens"), Mapping) else {}
    bill_keys: list[str] = []
    for k in (q.get("keys") or []):
        if k in reask_set:
            if not _charged_retry_approved(approved, k, reask_tokens.get(k)):
                bill_keys.append(k)
        elif k not in approved_keys:
            bill_keys.append(k)
    unknown_keys = list(q.get("unknown") or []) if ack_double else []
    if unknown_keys:
        bill_keys.extend(unknown_keys)
    return list(dict.fromkeys(bill_keys)), list(dict.fromkeys(unknown_keys))


def _approved_allows_unknown(approved: Mapping[str, JsonValue] | None, keys: Sequence[str]) -> bool:
    if not isinstance(approved, Mapping) or not approved.get("ackDouble"):
        return False
    allowed_raw = approved.get("ackDoubleKeys")
    if allowed_raw is None:
        allowed_set = set(approved.get("keys") or [])
    else:
        allowed_set = set(allowed_raw)
    used_set = set(approved.get("ackDoubleUsed") or [])
    return all((k in allowed_set and k not in used_set) for k in keys)


def _consume_ack_double(app: StudioApplication, project_id: str, run_id: str, tkey: str) -> bool:
    """Persistently consume one take's double-charge acknowledgment BEFORE calling submit."""
    consumed = {"ok": False}

    def apply(fresh: JsonRecord) -> None:
        approved = fresh.get("approved")
        if not isinstance(approved, dict) or not approved.get("ackDouble"):
            return
        allowed_raw = approved.get("ackDoubleKeys")
        allowed_list = list(approved.get("keys") or []) if allowed_raw is None else list(allowed_raw)
        used_list = list(approved.get("ackDoubleUsed") or [])
        if tkey not in allowed_list or tkey in used_list:
            return
        allowed_list = [k for k in allowed_list if k != tkey]
        used_list.append(tkey)
        approved["ackDoubleKeys"] = allowed_list
        approved["ackDoubleUsed"] = used_list
        if not allowed_list:
            approved["ackDouble"] = False
            if isinstance(fresh.get("ask"), dict):
                fresh["ask"]["ackDouble"] = False
                fresh["ask"]["ackDoubleKeys"] = []
        fresh["approved"] = approved
        consumed["ok"] = True

    _mutate_ledger(app, project_id, run_id, apply)
    return consumed["ok"]


def _clear_pending_fields(ledger: JsonRecord) -> None:
    ledger["pendingDecisions"] = None
    ledger["pendingRetakeBindings"] = None
    ledger["pendingScriptSnapshot"] = None
    ledger["pendingScriptText"] = None


def _sound_backup_path(mdir: Path, new_version: int) -> Path:
    return mdir / f".sound-prev-v{new_version}.m4a"


def _backup_sound_file(sound_dst: Path, sound_backup: Path) -> bool:
    if not sound_dst.is_file():
        return False
    try:
        sound_backup.unlink(missing_ok=True)
        try:
            os.link(sound_dst, sound_backup)
        except OSError:
            shutil.copy2(sound_dst, sound_backup)
        return True
    except OSError:
        LOGGER.warning("备份旧声音文件失败 path=%s", sound_dst)
        return False


def _restore_sound_file(mdir: Path, new_version: int, prev_version: int) -> None:
    sound_backup = _sound_backup_path(mdir, new_version)
    sound_dst = mdir / "sound.m4a"
    if sound_backup.is_file():
        try:
            os.replace(sound_backup, sound_dst)
        except OSError:
            LOGGER.warning("恢复旧声音文件失败 path=%s", sound_dst)
    elif prev_version == 0:
        try:
            if sound_dst.is_file() or sound_dst.is_symlink():
                sound_dst.unlink()
        except OSError:
            pass


def _snapshot_export_ticket_ids(app: StudioApplication) -> set[str] | None:
    try:
        return {p.stem for p in export_ticket._iter_ticket_paths(app)}
    except (OSError, ExportTicketError):
        # None means the listing is unknown, not that there are no tickets.
        LOGGER.warning("读不到导出票据目录", exc_info=True)
        return None


def _revoke_uncommitted_export_ticket(app: StudioApplication, project_id: str, export_id: str | None) -> bool:
    if not isinstance(export_id, str) or not export_ticket._EXPORT_ID_RE.match(export_id):
        return False
    try:
        tdir = export_ticket._tickets_dir(app)
        if not tdir.exists():
            return False
        tpath = export_ticket._ticket_path(app, export_id)
        with export_ticket._file_lock(tdir / ".lock"):
            with export_ticket._file_lock(tpath.with_suffix(".lock")):
                rec = export_ticket._read_ticket_file(tpath)
                if (
                    rec is None
                    or rec.get("state") != "issued"
                    or rec.get("projectId") != project_id
                    or rec.get("origin") != "speech"
                ):
                    return False
                tpath.unlink(missing_ok=True)
                manifest_path = Path(rec["projectDir"]) / export_ticket.RETURN_MANIFEST_NAME
                try:
                    if export_ticket._manifest_matches_export(rec["projectDir"], rec):
                        manifest_path.unlink(missing_ok=True)
                except OSError:
                    pass
                return True
    except (OSError, ExportTicketError):
        LOGGER.warning("撤销未提交导出票失败 project=%s export_id=%s", project_id, export_id)
        return False


def _cleanup_half_written_export_tickets(
    app: StudioApplication,
    *,
    project_id: str,
    project_dir: Path,
    before_ids: set[str] | None,
) -> list[str]:
    if before_ids is None:
        return []
    try:
        target_dir = str(project_dir.expanduser().resolve())
    except OSError:
        target_dir = str(project_dir)
    removed: list[str] = []
    try:
        tdir = export_ticket._tickets_dir(app)
        if not tdir.exists():
            return []
        with export_ticket._file_lock(tdir / ".lock"):
            for path in export_ticket._iter_ticket_paths(app):
                if path.stem in before_ids:
                    continue
                with export_ticket._file_lock(path.with_suffix(".lock")):
                    try:
                        rec = export_ticket._read_ticket_file(path)
                    except ExportTicketError:
                        continue
                    if (
                        rec is None
                        or rec.get("state") != "issued"
                        or rec.get("projectId") != project_id
                        or rec.get("origin") != "speech"
                        or rec.get("projectDir") != target_dir
                    ):
                        continue
                    if export_ticket._manifest_matches_export(target_dir, rec):
                        continue
                    path.unlink(missing_ok=True)
                    removed.append(rec["exportId"])
    except (OSError, ExportTicketError):
        LOGGER.warning("清理半写导出票失败 project=%s", project_id)
    return removed


def _cleanup_uncommitted_media(app: StudioApplication, project_id: str, run_id: str, new_version: int, prev_version: int) -> None:
    mdir = _media_dir(app, project_id, run_id)
    shutil.rmtree(mdir / f".stage-v{new_version}", ignore_errors=True)
    if new_version > prev_version:
        orphan_preview = mdir / f"first-{new_version}.mp4"
        try:
            if orphan_preview.is_file() or orphan_preview.is_symlink():
                orphan_preview.unlink()
        except OSError:
            pass
    _restore_sound_file(mdir, new_version, prev_version)


def _recover_build_swap(app: StudioApplication, ledger: JsonRecord) -> None:
    """Restore previous editor directory and clear pending rebuild state if a prior build crashed."""
    swap = ledger.get("buildSwap")
    if not isinstance(swap, dict):
        return
    run_root = _run_project_root_for(ledger)
    prev_raw = swap.get("prev")
    target_raw = swap.get("target")
    swap_ver = swap.get("version")
    prev_ver = swap.get("prevVersion")
    swap_export_id = swap.get("exportId")
    if isinstance(swap_export_id, str):
        _revoke_uncommitted_export_ticket(app, ledger["projectId"], swap_export_id)
    if run_root is not None and isinstance(target_raw, str):
        target_dir = Path(target_raw).resolve()
        if target_dir.is_relative_to(run_root):
            if isinstance(prev_raw, str):
                prev_dir = Path(prev_raw).resolve()
                if prev_dir.is_relative_to(run_root) and prev_dir.is_dir():
                    if target_dir.exists():
                        shutil.rmtree(target_dir)
                    os.replace(prev_dir, target_dir)
                    LOGGER.warning("恢复上一版工程 project=%s run=%s", ledger["projectId"], ledger["runId"])
            elif target_dir != run_root and target_dir.exists():
                shutil.rmtree(target_dir, ignore_errors=True)
                LOGGER.warning("清理未完成的本地重建目录 project=%s run=%s", ledger["projectId"], ledger["runId"])
    if isinstance(swap_ver, int) and not isinstance(swap_ver, bool):
        prev_v = prev_ver if isinstance(prev_ver, int) and not isinstance(prev_ver, bool) else 0
        _cleanup_uncommitted_media(app, ledger["projectId"], ledger["runId"], swap_ver, prev_v)

    def apply(fresh: JsonRecord) -> None:
        fresh["buildSwap"] = None
        fresh["pendingVersion"] = None
        _clear_pending_fields(fresh)
        if isinstance(prev_ver, int) and not isinstance(prev_ver, bool) and prev_ver >= 0 and int(fresh.get("version") or 0) > prev_ver:
            fresh["version"] = prev_ver

    fresh = _mutate_ledger(app, ledger["projectId"], ledger["runId"], apply)
    ledger["buildSwap"] = None
    ledger["pendingVersion"] = None
    _clear_pending_fields(ledger)
    ledger["version"] = fresh["version"]


def _prepare_all_sounds(app: StudioApplication, ledger: JsonRecord, *, exec_ctx: JsonRecord | None = None) -> list[JsonRecord]:
    run_id = ledger["runId"]
    project_id = ledger["projectId"]
    sound_dir = _media_dir(app, project_id, run_id) / "asr-sound"
    sound_dir.mkdir(parents=True, exist_ok=True)
    total = len(ledger["takes"])
    report = exec_ctx.get("report_progress") if exec_ctx else None

    def start_sound(fresh: JsonRecord) -> None:
        fresh["state"] = "sound"
        fresh["fail"] = None

    _mutate_ledger(app, project_id, run_id, start_sound)
    ledger["state"] = "sound"
    ledger["fail"] = None
    _desk_gate_write(app, ledger, state="working", steps=[
        {"step": "transcribe", "status": "waiting", "failureCode": None},
    ])
    sounds: list[dict[str, Any]] = []
    def _stop_check() -> bool:
        return _is_stopped(app, run_id, exec_ctx, project_id=project_id)

    for idx, take in enumerate(ledger["takes"], 1):
        if _stop_check():
            raise SpeechError(409, "stopped", "已停下")
        take["state"] = "sound"
        _update_progress(
            app, ledger, step="sound", done=idx - 1, total=total, report_progress=report,
            take_updates={idx - 1: {"state": "sound"}},
        )
        try:
            snd = speech_job.prepare_sound(take, sound_dir, should_stop=_stop_check)
        except speech_job.SpeechJobError as exc:
            if exc.code == "stopped":
                def mark_stop(fresh: JsonRecord, i: int = idx - 1) -> None:
                    if 0 <= i < len(fresh["takes"]) and fresh["takes"][i].get("state") == "sound":
                        fresh["takes"][i]["state"] = "todo"
                _mutate_ledger(app, project_id, run_id, mark_stop)
                take["state"] = "todo"
                raise SpeechError(409, "stopped", "已停下") from exc
            reason, next_action = _fail_reason_for(exc.code, take_no=take["no"])
            fail_info = {
                "code": exc.code,
                "reason": reason,
                "next": next_action,
                "takeNo": take["no"],
                "step": "sound",
                "canRetry": True,
                "mayDoubleCharge": False,
            }
            def mark_fail(fresh: JsonRecord, i: int = idx - 1, code: str = exc.code, fi: JsonRecord = fail_info) -> None:
                if 0 <= i < len(fresh["takes"]):
                    fresh["takes"][i]["state"] = "failed"
                    fresh["takes"][i]["error"] = code
                fresh["fail"] = fi
            _mutate_ledger(app, project_id, run_id, mark_fail)
            take["state"] = "failed"
            take["error"] = exc.code
            ledger["fail"] = fail_info
            raise SpeechError(422 if exc.code == "take_too_long" else 409, exc.code, reason, take_no=take["no"]) from exc
        if _stop_check():
            raise SpeechError(409, "stopped", "已停下")
        take["soundPath"] = snd["path"]
        take["seconds"] = snd["seconds"]
        take["state"] = "todo"
        sounds.append(snd)
        _update_progress(
            app, ledger, step="sound", done=idx, total=total, report_progress=report,
            take_updates={idx - 1: {"soundPath": snd["path"], "seconds": snd["seconds"], "state": "todo"}},
        )
    return sounds


def _ensure_sounds_for_takes(app: StudioApplication, ledger: JsonRecord, *, exec_ctx: JsonRecord | None = None) -> list[JsonRecord]:
    run_id = ledger["runId"]
    project_id = ledger["projectId"]
    sound_dir = _media_dir(app, project_id, run_id) / "asr-sound"
    sounds: list[dict[str, Any]] = []
    def _stop_check() -> bool:
        return _is_stopped(app, run_id, exec_ctx, project_id=project_id)

    for idx, take in enumerate(ledger["takes"]):
        existing = take.get("soundPath")
        if existing and Path(existing).is_file():
            sounds.append({"path": existing, "seconds": float(take.get("seconds") or 0.0)})
            continue
        if _stop_check():
            raise SpeechError(409, "stopped", "已停下")
        try:
            snd = speech_job.prepare_sound(take, sound_dir, should_stop=_stop_check)
        except speech_job.SpeechJobError as exc:
            if exc.code == "stopped":
                raise SpeechError(409, "stopped", "已停下") from exc
            reason, next_action = _fail_reason_for(exc.code, take_no=take["no"])
            fail_info = {
                "code": exc.code,
                "reason": reason,
                "next": next_action,
                "takeNo": take["no"],
                "step": "sound",
                "canRetry": True,
                "mayDoubleCharge": False,
            }
            def mark_fail(fresh: JsonRecord, i: int = idx, code: str = exc.code, fi: JsonRecord = fail_info) -> None:
                if 0 <= i < len(fresh["takes"]):
                    fresh["takes"][i]["state"] = "failed"
                    fresh["takes"][i]["error"] = code
                fresh["fail"] = fi
            _mutate_ledger(app, project_id, run_id, mark_fail)
            take["state"] = "failed"
            take["error"] = exc.code
            ledger["fail"] = fail_info
            raise SpeechError(422 if exc.code == "take_too_long" else 409, exc.code, reason, take_no=take["no"]) from exc
        if _stop_check():
            raise SpeechError(409, "stopped", "已停下")
        take["soundPath"] = snd["path"]
        take["seconds"] = snd["seconds"]

        def save_sound(fresh: JsonRecord, i: int = idx, s: JsonRecord = snd) -> None:
            if 0 <= i < len(fresh["takes"]):
                fresh["takes"][i]["soundPath"] = s["path"]
                fresh["takes"][i]["seconds"] = s["seconds"]

        _mutate_ledger(app, project_id, run_id, save_sound)
        sounds.append(snd)
    return sounds


def _propose_approval(
    app: StudioApplication,
    ledger: JsonRecord,
    *,
    bill_keys: list[str],
    ack_double: bool = False,
    ack_double_keys: list[str] | None = None,
    reask_tokens: Mapping[str, str] | None = None,
    note: str | None = None,
) -> bool:
    """Return True if free to proceed immediately, False if pending approval."""
    if not bill_keys:
        return True
    key = f"speech-start:{ledger['runId']}:{_quote_digest(bill_keys, ack_double=ack_double, reask_tokens=reask_tokens)[:16]}"
    payload: dict[str, Any] = {
        "projectId": ledger["projectId"],
        "runId": ledger["runId"],
        "key": key,
    }
    if ack_double:
        payload["ackDoubleCharge"] = True
    proposal = desk_runtime.propose_operation(app, "speech.start", payload, key=key)
    if proposal.get("free"):
        return True
    ask = proposal["ask"]
    cap, minutes, _ = _cap_for_keys(ledger["takes"], bill_keys)
    ask_payload: dict[str, Any] = {
        "askId": ask["askId"],
        "takes": len(bill_keys),
        "minutes": minutes,
        "cap": ask.get("cap", cap),
        "via": ask.get("via", _VIA_LABEL),
        "state": "pending",
        "keys": list(bill_keys),
        "ackDouble": bool(ack_double),
        "ackDoubleKeys": list(ack_double_keys or []) if ack_double else [],
        "chargedRetryTokens": dict(reask_tokens or {}),
    }
    if note:
        ask_payload["note"] = note

    def apply(fresh: JsonRecord) -> None:
        fresh["state"] = "asking"
        fresh["ask"] = ask_payload
        fresh["fail"] = None

    _mutate_ledger(app, ledger["projectId"], ledger["runId"], apply)
    ledger["state"] = "asking"
    ledger["ask"] = ask_payload
    ledger["fail"] = None
    _desk_gate_write(app, ledger, state="working", steps=[
        {"step": "transcribe", "status": "blocked", "failureCode": "approval_required"},
    ])
    return False


def _transcribe_all(app: StudioApplication, ledger: JsonRecord, sounds: list[JsonRecord], *,
                    exec_ctx: JsonRecord | None = None) -> tuple[list[JsonRecord], list[JsonRecord]]:
    run_id = ledger["runId"]
    project_id = ledger["projectId"]
    rdir = _receipts_dir(app)
    provider = getattr(app, "speech_provider", None)
    report = exec_ctx.get("report_progress") if exec_ctx else None
    total = len(ledger["takes"])

    def start_words(fresh: JsonRecord) -> None:
        fresh["state"] = "words"
        fresh["fail"] = None

    fresh_ledger = _mutate_ledger(app, project_id, run_id, start_words)
    ledger["state"] = "words"
    ledger["fail"] = None
    ledger["approved"] = fresh_ledger.get("approved")
    _desk_gate_write(app, ledger, state="working", steps=[
        {"step": "transcribe", "status": "running", "failureCode": None},
    ])

    spoken_takes: list[dict[str, Any]] = []
    spoken_transcripts: list[dict[str, Any]] = []
    for idx, (take, snd) in enumerate(zip(ledger["takes"], sounds), 1):
        tkey = _take_key_of(take)
        stop_fn = lambda: _is_stopped(app, run_id, exec_ctx, project_id=project_id)
        if stop_fn():
            raise SpeechError(409, "stopped", "已停下")

        latest_ledger = _load_run(app, project_id, run_id)
        approved = latest_ledger.get("approved") or {}
        approved_keys = set(approved.get("keys") or [])

        receipt = speech_job.read_receipt(rdir, tkey)
        is_submitted = receipt is not None and receipt["state"] == "submitted"
        is_done = receipt is not None and receipt["state"] == "done"
        is_unknown_like = receipt is not None and receipt["state"] in {"unknown", "submitting"}
        is_charged_unusable = speech_job.is_charged_unusable_receipt(receipt)
        allowed = (tkey in approved_keys) and not is_submitted and not is_done

        use_ack_double = False
        if is_charged_unusable:
            retry_token = speech_job.charged_attempt_token(receipt)
            if not _consume_charged_retry(app, project_id, run_id, tkey, retry_token):
                reason_r = _charged_retry_note([take], [tkey])
                fail_info_r = {
                    "code": "word_timing_missing",
                    "reason": reason_r,
                    "next": "点「再试一次」并确认费用后重新转写这一段",
                    "takeNo": take["no"],
                    "step": "words",
                    "canRetry": True,
                    "mayDoubleCharge": True,
                }
                def mark_reask(fresh: JsonRecord, i: int = idx - 1, fi: JsonRecord = fail_info_r) -> None:
                    if 0 <= i < len(fresh["takes"]):
                        fresh["takes"][i]["state"] = "failed"
                        fresh["takes"][i]["error"] = "word_timing_missing"
                    fresh["fail"] = fi
                _mutate_ledger(app, project_id, run_id, mark_reask)
                take["state"] = "failed"
                ledger["fail"] = fail_info_r
                raise SpeechError(422, "word_timing_missing", reason_r, take_no=take["no"])
        if is_unknown_like:
            # Consume this take's single-use double-charge approval BEFORE calling transcribe_take/submit.
            if not _consume_ack_double(app, project_id, run_id, tkey):
                reason_u, next_u = _fail_reason_for("charge_unknown", take_no=take["no"])
                def mark_unknown(fresh: JsonRecord, i: int = idx - 1, no: int = take["no"],
                                 ru: str = reason_u, nu: str = next_u) -> None:
                    if 0 <= i < len(fresh["takes"]):
                        fresh["takes"][i]["state"] = "unknown"
                    fresh["fail"] = {
                        "code": "charge_unknown",
                        "reason": ru,
                        "next": nu,
                        "takeNo": no,
                        "step": "words",
                        "canRetry": True,
                        "mayDoubleCharge": True,
                    }
                _mutate_ledger(app, project_id, run_id, mark_unknown)
                take["state"] = "unknown"
                raise SpeechError(409, "charge_unknown", reason_u, take_no=take["no"])
            use_ack_double = True

        take_state_now = "done" if is_done else "submitted"
        take["state"] = take_state_now
        _update_progress(
            app, ledger, step="words", done=idx - 1, total=total, report_progress=report,
            take_updates={idx - 1: {"state": take_state_now}},
        )

        while True:
            try:
                doc = speech_job.transcribe_take(
                    take, snd, rdir,
                    provider=provider,
                    allowed=allowed,
                    ack_double=use_ack_double,
                    should_stop=stop_fn,
                )
                break
            except speech_job.SpeechJobError as exc:
                if exc.code == "still_running":
                    # Provider is still transcribing or polling dropped; retry without re-submitting.
                    take["state"] = "submitted"
                    def mark_submitted(fresh: JsonRecord, i: int = idx - 1) -> None:
                        if 0 <= i < len(fresh["takes"]):
                            fresh["takes"][i]["state"] = "submitted"
                    _mutate_ledger(app, project_id, run_id, mark_submitted)
                    if _stop_event(app, run_id).wait(STILL_RUNNING_RETRY_SECONDS) or stop_fn():
                        raise SpeechError(409, "stopped", "已停下") from exc
                    allowed = False
                    use_ack_double = False
                    continue
                if exc.code == "stopped":
                    raise SpeechError(409, "stopped", "已停下") from exc
                if exc.code == "charge_unknown":
                    reason_u, next_u = _fail_reason_for("charge_unknown", take_no=take["no"])
                    fail_info = {
                        "code": "charge_unknown",
                        "reason": reason_u,
                        "next": next_u,
                        "takeNo": take["no"],
                        "step": "words",
                        "canRetry": True,
                        "mayDoubleCharge": True,
                    }
                    def mark_u(fresh: JsonRecord, i: int = idx - 1, fi: JsonRecord = fail_info) -> None:
                        if 0 <= i < len(fresh["takes"]):
                            fresh["takes"][i]["state"] = "unknown"
                        fresh["fail"] = fi
                    _mutate_ledger(app, project_id, run_id, mark_u)
                    take["state"] = "unknown"
                    ledger["fail"] = fail_info
                    raise SpeechError(409, "charge_unknown", reason_u, take_no=take["no"]) from exc
                if exc.code == "not_approved":
                    def mark_todo(fresh: JsonRecord, i: int = idx - 1) -> None:
                        if 0 <= i < len(fresh["takes"]):
                            fresh["takes"][i]["state"] = "todo"
                    _mutate_ledger(app, project_id, run_id, mark_todo)
                    take["state"] = "todo"
                    raise SpeechError(428, "approval_required", "需要确认后再转写") from exc
                if exc.code == "word_timing_missing":
                    reason_f = _charged_retry_note([take], [tkey])
                    next_f = "点「再试一次」并确认费用后重新转写这一段"
                    may_double = True
                else:
                    reason_f, next_f = _fail_reason_for(exc.code, take_no=take["no"])
                    may_double = False
                fail_info = {
                    "code": exc.code,
                    "reason": reason_f,
                    "next": next_f,
                    "takeNo": take["no"],
                    "step": "words",
                    "canRetry": True,
                    "mayDoubleCharge": may_double,
                }
                def mark_f(fresh: JsonRecord, i: int = idx - 1, code: str = exc.code, fi: JsonRecord = fail_info) -> None:
                    if 0 <= i < len(fresh["takes"]):
                        fresh["takes"][i]["state"] = "failed"
                        fresh["takes"][i]["error"] = code
                    fresh["fail"] = fi
                _mutate_ledger(app, project_id, run_id, mark_f)
                take["state"] = "failed"
                ledger["fail"] = fail_info
                status = 503 if exc.code == "key_missing" else 422
                raise SpeechError(status, exc.code, reason_f, take_no=take["no"]) from exc

        take["state"] = "done"
        take["error"] = None
        take_patch: dict[str, Any] = {"state": "done", "error": None}
        if not doc.get("segments") and not doc.get("words"):
            take["silent"] = True
            take["note"] = "这一段没有说话"
            take_patch["silent"] = True
            take_patch["note"] = "这一段没有说话"
        else:
            take["silent"] = False
            take.pop("note", None)
            take_patch["silent"] = False
            take_patch["note"] = _DELETE
            spoken_takes.append(take)
            spoken_transcripts.append(doc)
        _update_progress(
            app, ledger, step="words", done=idx, total=total, report_progress=report,
            take_updates={idx - 1: take_patch},
        )

    _desk_gate_write(app, ledger, state="working", steps=[
        {"step": "transcribe", "status": "completed", "failureCode": None},
    ])
    return spoken_takes, spoken_transcripts


def _load_done_transcripts(app: StudioApplication, ledger: JsonRecord) -> tuple[list[JsonRecord], list[JsonRecord]]:
    rdir = _receipts_dir(app)
    spoken_takes: list[dict[str, Any]] = []
    spoken_transcripts: list[dict[str, Any]] = []
    for take in ledger["takes"]:
        tkey = take.get("takeKey") or speech_job.take_key(take)
        receipt = speech_job.read_receipt(rdir, tkey)
        if receipt is None or receipt["state"] != "done":
            raise SpeechError(409, "transcript_missing", "还有没转完的段")
        doc = speech_job._read_transcript(rdir, tkey)
        if not doc.get("segments") and not doc.get("words"):
            take["silent"] = True
            take["note"] = "这一段没有说话"
        else:
            take["silent"] = False
            take.pop("note", None)
            spoken_takes.append(take)
            spoken_transcripts.append(doc)
    return spoken_takes, spoken_transcripts


def _build_first_version(
    app: StudioApplication,
    ledger: JsonRecord,
    spoken_takes: list[JsonRecord],
    spoken_transcripts: list[JsonRecord],
    *,
    exec_ctx: JsonRecord | None = None,
) -> None:
    run_id = ledger["runId"]
    project_id = ledger["projectId"]
    fresh_start = _load_run(app, project_id, run_id)
    ledger.update(fresh_start)
    if _is_refining(ledger):
        raise SpeechError(409, "already_refining", "已经打开精修，不能再动工程")

    # Always recover an incomplete buildSwap before deciding what to do next.
    _recover_build_swap(app, ledger)

    if _is_stopped(app, run_id, exec_ctx, project_id=project_id):
        raise SpeechError(409, "stopped", "已停下")

    if not spoken_takes:
        _, code, reason, next_action, can_retry = _BUILD_FAILURE_MAP["nothing_left"]
        fail_info = {
            "code": code,
            "reason": reason,
            "next": next_action,
            "takeNo": None,
            "step": "building",
            "canRetry": can_retry,
            "mayDoubleCharge": False,
        }
        _mutate_ledger(app, project_id, run_id, lambda f: f.__setitem__("fail", fail_info))
        ledger["fail"] = fail_info
        raise SpeechError(422, code, reason)

    prev_version = int(ledger.get("version") or 0)
    new_version = int(ledger.get("pendingVersion") or (prev_version + 1))

    def begin_build(fresh: JsonRecord) -> None:
        fresh["state"] = "building"
        fresh["pendingVersion"] = new_version
        fresh["fail"] = None

    fresh_b = _mutate_ledger(app, project_id, run_id, begin_build)
    ledger["state"] = "building"
    ledger["pendingVersion"] = new_version
    ledger["fail"] = None
    pending_decisions_raw = fresh_b.get("pendingDecisions")
    has_pending_decisions = isinstance(pending_decisions_raw, Mapping)
    decisions_snapshot = (
        dict(pending_decisions_raw)
        if has_pending_decisions
        else dict(fresh_b.get("decisions") or {})
    )
    pending_bindings_raw = fresh_b.get("pendingRetakeBindings")
    if isinstance(pending_bindings_raw, Mapping):
        retake_bindings_snapshot = dict(pending_bindings_raw)
    else:
        raw_retake_bindings = fresh_b.get("retakeBindings")
        retake_bindings_snapshot = (
            dict(raw_retake_bindings)
            if isinstance(raw_retake_bindings, Mapping)
            else {}
        )
    pending_script_snap_raw = fresh_b.get("pendingScriptSnapshot")
    pending_script_snap = dict(pending_script_snap_raw) if isinstance(pending_script_snap_raw, Mapping) else None
    pending_script_text_raw = fresh_b.get("pendingScriptText")
    has_pending_script = pending_script_snap is not None or (
        isinstance(pending_script_text_raw, str) and bool(pending_script_text_raw.strip())
    )
    if isinstance(pending_script_text_raw, str) and pending_script_text_raw.strip():
        script_text_snapshot = pending_script_text_raw
    elif pending_script_snap is not None:
        script_text_snapshot = _script_text_from_snapshot(pending_script_snap)
    else:
        script_text_snapshot = str(fresh_b.get("scriptText") or "")
    _desk_gate_write(app, ledger, state="working", steps=[
        {"step": "transcribe", "status": "completed", "failureCode": None},
        {"step": "editor", "status": "running", "failureCode": None},
    ])

    run_dir = _run_dir_for(ledger)
    is_desk_run = ledger["line"] == "desk" and run_dir is not None
    output_dir = (
        run_dir / "editor"
        if is_desk_run
        else Path(ledger["projectDir"]) / "draft-project" / "speech" / run_id / str(new_version)
    )
    final_media_dir = _media_dir(app, project_id, run_id)
    stage_media_dir = final_media_dir / f".stage-v{new_version}"
    sound_backup_path = _sound_backup_path(final_media_dir, new_version)
    backup_dir: Path | None = None
    swapped_to_backup = False
    clean_output_on_fail = not is_desk_run
    issued_export_id: str | None = None
    report = exec_ctx.get("report_progress") if exec_ctx else None

    def on_step(name: str) -> None:
        _update_progress(app, ledger, step="building", done=0, total=1, report_progress=report)

    def _restore_backup() -> None:
        if issued_export_id is not None:
            _revoke_uncommitted_export_ticket(app, project_id, issued_export_id)
        if swapped_to_backup:
            if output_dir.exists():
                shutil.rmtree(output_dir, ignore_errors=True)
            if backup_dir is not None and backup_dir.is_dir():
                os.replace(backup_dir, output_dir)
        elif clean_output_on_fail and output_dir.exists():
            shutil.rmtree(output_dir, ignore_errors=True)
        _cleanup_uncommitted_media(app, project_id, run_id, new_version, prev_version)

    stopped_after_export = {"yes": False}
    committed = False
    fresh_done: dict[str, Any] = {}
    try:
        if is_desk_run:
            if output_dir.exists():
                if prev_version >= 1 and (output_dir / "first.json").is_file():
                    backup_dir = run_dir / f"editor-v{prev_version}"
                    if backup_dir.exists():
                        shutil.rmtree(backup_dir)
                    swap_rec: dict[str, Any] = {
                        "prev": str(backup_dir),
                        "target": str(output_dir),
                        "version": new_version,
                        "prevVersion": prev_version,
                    }
                    _mutate_ledger(app, project_id, run_id, lambda f: f.__setitem__("buildSwap", swap_rec))
                    ledger["buildSwap"] = swap_rec
                    os.replace(output_dir, backup_dir)
                    swapped_to_backup = True
                else:
                    clean_output_on_fail = True
                    shutil.rmtree(output_dir)
            else:
                clean_output_on_fail = True
        else:
            if prev_version >= 1:
                swap_rec = {
                    "prev": None,
                    "target": str(output_dir),
                    "version": new_version,
                    "prevVersion": prev_version,
                }
                _mutate_ledger(app, project_id, run_id, lambda f: f.__setitem__("buildSwap", swap_rec))
                ledger["buildSwap"] = swap_rec
            if output_dir.exists():
                shutil.rmtree(output_dir)

        if stage_media_dir.exists():
            shutil.rmtree(stage_media_dir)
        stage_media_dir.mkdir(parents=True, exist_ok=True)

        project = _validate_project(app, project_id)

        delivery_spec = _build_delivery_spec(spoken_takes)
        build_kwargs: dict[str, Any] = {
            "output_dir": output_dir,
            "media_dir": stage_media_dir,
            "project_id": project_id,
            "project_revision": int(project["revision"]),
            "decisions": decisions_snapshot or None,
            "media_root": Path(ledger["mediaRoot"]),
            "should_stop": lambda: _is_stopped(app, run_id, exec_ctx, project_id=project_id),
            "on_step": on_step,
        }
        if _build_first_supports_retake_bindings(speech_first.build_first):
            build_kwargs["retake_bindings"] = retake_bindings_snapshot
        result = speech_first.build_first(
            spoken_takes,
            spoken_transcripts,
            script_text_snapshot,
            delivery_spec,
            **build_kwargs,
        )

        # If user requested stop right as build finished, roll back to previous version cleanly.
        if _is_stopped(app, run_id, exec_ctx, project_id=project_id):
            raise SpeechError(409, "stopped", "已停下")

        # Issue export ticket once the project is complete, before promoting media or committing.
        export_pending = False
        for _ in range(15):
            if getattr(app, "server", None) is not None:
                break
            time.sleep(0.1)
        result_project_dir = Path(result["projectDir"])
        before_ticket_ids = _snapshot_export_ticket_ids(app)
        try:
            issued_ticket = issue_export(
                app,
                project_dir=result_project_dir,
                project_id=project_id,
                revision=int(project["revision"]),
                origin="speech",
            )
            if isinstance(issued_ticket, Mapping) and isinstance(issued_ticket.get("exportId"), str):
                issued_export_id = issued_ticket["exportId"]
        except ExportTicketError as exc:
            removed_orphans = _cleanup_half_written_export_tickets(
                app,
                project_id=project_id,
                project_dir=result_project_dir,
                before_ids=before_ticket_ids,
            )
            if removed_orphans:
                LOGGER.warning("清理半写导出票 project=%s tickets=%s", project_id, removed_orphans)
                err_no = (
                    errno.ENOSPC
                    if isinstance(exc.__cause__, OSError) and exc.__cause__.errno == errno.ENOSPC
                    else errno.EIO
                )
                raise OSError(err_no, "export_ticket_partial_write") from exc
            if getattr(app, "server", None) is None:
                export_pending = True
            else:
                LOGGER.warning("发导出票失败 %s: %s", project_id, exc.code)
                export_pending = True

        if _is_stopped(app, run_id, exec_ctx, project_id=project_id):
            raise SpeechError(409, "stopped", "已停下")

        if issued_export_id is not None and isinstance(ledger.get("buildSwap"), Mapping):
            def attach_swap_ticket(fresh: JsonRecord, eid: str = issued_export_id) -> None:
                cur_swap = fresh.get("buildSwap")
                if isinstance(cur_swap, dict):
                    cur_swap["exportId"] = eid
            _mutate_ledger(app, project_id, run_id, attach_swap_ticket)
            if isinstance(ledger.get("buildSwap"), dict):
                ledger["buildSwap"]["exportId"] = issued_export_id

        # Atomically promote preview and sound files (keeping a backup of prior sound until commit succeeds).
        preview_src = Path(result["previewPath"])
        sound_src = Path(result["soundPath"])
        final_media_dir.mkdir(parents=True, exist_ok=True)
        if preview_src.is_file():
            os.replace(preview_src, final_media_dir / f"first-{new_version}.mp4")
        if sound_src.is_file():
            sound_dst = final_media_dir / "sound.m4a"
            _backup_sound_file(sound_dst, sound_backup_path)
            os.replace(sound_src, sound_dst)
        shutil.rmtree(stage_media_dir, ignore_errors=True)

        def commit_ready(fresh: JsonRecord) -> None:
            if fresh.get("stopRequested") or _stop_event(app, run_id).is_set():
                stopped_after_export["yes"] = True
                return
            fresh["version"] = new_version
            fresh["pendingVersion"] = None
            fresh["buildSwap"] = None
            if isinstance(result.get("effectiveDecisions"), Mapping):
                fresh["decisions"] = dict(result["effectiveDecisions"])
            elif has_pending_decisions:
                fresh["decisions"] = dict(decisions_snapshot)
            if isinstance(result.get("retakeBindings"), Mapping):
                fresh["retakeBindings"] = dict(result["retakeBindings"])
            if has_pending_script:
                if pending_script_snap is not None:
                    fresh["scriptSnapshot"] = dict(pending_script_snap)
                fresh["scriptText"] = script_text_snapshot
            _clear_pending_fields(fresh)
            fresh["exportPending"] = export_pending
            fresh["first"] = {
                "no": new_version,
                "seconds": result["seconds"],
                "sourceSeconds": result["sourceSeconds"],
                "removed": result["removed"],
                "builtAt": utc_now_iso(),
            }
            fresh["sound"] = {
                "seconds": result["sourceSeconds"],
                "bars": result["bars"],
            }
            fresh["listen"] = result["listen"]
            fresh["cuts"] = result["cuts"]
            fresh["handledCount"] = result["handledCount"]
            fresh["state"] = "ready"
            fresh["fail"] = None
            fresh["progress"] = None
            fresh["stopRequested"] = False

        fresh_done = _mutate_ledger(app, project_id, run_id, commit_ready)
        committed = not stopped_after_export["yes"]
    except Exception as exc:
        if not committed:
            _restore_backup()
            if isinstance(exc, SpeechError) and exc.code == "stopped":
                status, code, reason, next_action, can_retry = (409, "stopped", exc.message, "需要时再点「开始剪」", True)
            elif isinstance(exc, SpeechError):
                status, code, reason = exc.status, exc.code, exc.message
                next_action = _fail_reason_for(exc.code, take_no=exc.take_no)[1]
                can_retry = exc.code not in {"editor_one_take_only", "nothing_left"}
            else:
                status, code, reason, next_action, can_retry = _classify_build_error(exc)
            if code == "stopped":
                def finish_stop(fresh: JsonRecord) -> None:
                    fresh["buildSwap"] = None
                    fresh["pendingVersion"] = None
                    _clear_pending_fields(fresh)
                _mutate_ledger(app, project_id, run_id, finish_stop)
                ledger["buildSwap"] = None
                ledger["pendingVersion"] = None
                _clear_pending_fields(ledger)
                raise SpeechError(409, "stopped", reason) from exc
            # Log redacted traceback (never raw absolute source paths or script text).
            safe_tb = _redact_text("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)), script_text=script_text_snapshot)
            LOGGER.error("build first version failed project=%s run=%s err=%s\n%s",
                         project_id, run_id, type(exc).__name__, safe_tb)
            fail_info = {
                "code": code,
                "reason": reason,
                "next": next_action,
                "takeNo": 1 if code == "frame_rate_unreadable" else None,
                "step": "building",
                "canRetry": can_retry,
                "mayDoubleCharge": False,
            }
            def finish_fail(fresh: JsonRecord) -> None:
                fresh["buildSwap"] = None
                fresh["pendingVersion"] = None
                _clear_pending_fields(fresh)
                fresh["fail"] = fail_info
            _mutate_ledger(app, project_id, run_id, finish_fail)
            ledger["buildSwap"] = None
            ledger["pendingVersion"] = None
            _clear_pending_fields(ledger)
            ledger["fail"] = fail_info
            raise SpeechError(status, code, reason) from exc
        raise

    if stopped_after_export["yes"]:
        # Restore previous editor directory FIRST, then clear buildSwap so a crash stays recoverable.
        _restore_backup()
        def finish_stop_after_export(fresh: JsonRecord) -> None:
            fresh["buildSwap"] = None
            fresh["pendingVersion"] = None
            _clear_pending_fields(fresh)
        _mutate_ledger(app, project_id, run_id, finish_stop_after_export)
        ledger["buildSwap"] = None
        ledger["pendingVersion"] = None
        _clear_pending_fields(ledger)
        raise SpeechError(409, "stopped", "已停下")
    try:
        sound_backup_path.unlink(missing_ok=True)
    except OSError:
        pass
    ledger.update(fresh_done)
    _resolve_step_images(app, project_id, ledger, schedule=True)
    _desk_gate_write(app, ledger, state="ready", steps=[
        {"step": "transcribe", "status": "completed", "failureCode": None},
        {"step": "editor", "status": "completed", "failureCode": None},
    ])


def _execute_pipeline(
    app: StudioApplication,
    project_id: str,
    run_id: str,
    *,
    exec_ctx: JsonRecord | None = None,
    build_only: bool = False,
    from_watcher: bool = False,
) -> None:
    run_lock = _app_run_lock(app)
    acquired = False
    if from_watcher:
        acquired = run_lock.acquire(blocking=False)
        if not acquired:
            _unmark_run_waiting(app, run_id)
            return
    else:
        _mark_run_waiting(app, run_id)
        while True:
            if _is_stopped(app, run_id, exec_ctx, project_id=project_id):
                _unmark_run_waiting(app, run_id)
                def finish_queued_stop(fresh: JsonRecord) -> None:
                    fresh["state"] = "stopped"
                    fresh["autoStartQueued"] = False
                    fresh["queuedAt"] = None
                    fresh["pendingVersion"] = None
                    _clear_pending_fields(fresh)
                    fresh["fail"] = None
                    fresh["progress"] = None
                _mutate_ledger(app, project_id, run_id, finish_queued_stop)
                return
            if run_lock.acquire(timeout=0.2):
                acquired = True
                break
    _unmark_run_waiting(app, run_id)
    _mark_run_active(app, run_id)
    try:
        with _project_lock(app, project_id):
            ledger = _load_run(app, project_id, run_id)
            if ledger.get("stopRequested") or _stop_event(app, run_id).is_set():
                ledger["state"] = "stopped"
                ledger["autoStartQueued"] = False
                ledger["queuedAt"] = None
                ledger["pendingVersion"] = None
                _clear_pending_fields(ledger)
                ledger["fail"] = None
                ledger["progress"] = None
                _write_ledger(app, ledger)
                return
            if ledger.get("autoStartQueued") or ledger.get("queuedAt") is not None:
                ledger["autoStartQueued"] = False
                ledger["queuedAt"] = None
                if not (exec_ctx and exec_ctx.get("ask_id")):
                    _write_ledger(app, ledger)

            if exec_ctx and exec_ctx.get("ask_id"):
                ask_id = exec_ctx["ask_id"]
                ledger["deskJobId"] = exec_ctx.get("job_id")
                existing_approved = ledger.get("approved") or {}
                if existing_approved.get("askId") != ask_id:
                    ask_info = ledger.get("ask") or {}
                    ask_keys = list(ask_info.get("keys") or [])
                    if not ask_keys:
                        # Fall back to unsubmitted take keys if ask metadata was absent.
                        q_init = speech_job.quote(ledger["takes"], _receipts_dir(app))
                        ask_keys = list(q_init["keys"])
                        if ask_info.get("ackDouble"):
                            ask_keys.extend(q_init["unknown"])
                    ask_ack_double = bool(ask_info.get("ackDouble"))
                    ask_ack_keys = list(ask_info.get("ackDoubleKeys") or []) if ask_ack_double else []
                    if ask_ack_double and not ask_ack_keys:
                        q_init = speech_job.quote(ledger["takes"], _receipts_dir(app))
                        ask_ack_keys = [k for k in q_init["unknown"] if k in set(ask_keys)]
                    cap, _, _ = _cap_for_keys(ledger["takes"], ask_keys)
                    merged_keys = list(dict.fromkeys([*(existing_approved.get("keys") or []), *ask_keys]))
                    ledger["approved"] = {
                        "askId": ask_id,
                        "keys": merged_keys,
                        "cap": ask_info.get("cap", cap),
                        "ackDouble": ask_ack_double and bool(ask_ack_keys),
                        "ackDoubleKeys": ask_ack_keys,
                        "ackDoubleUsed": [],
                        "chargedRetryTokens": dict(ask_info.get("chargedRetryTokens") or {}),
                        "chargedRetryUsed": [],
                    }
                _write_ledger(app, ledger)

        # Long-running steps run strictly OUTSIDE _project_lock so stop/show/cuts never block.
        try:
            if ledger.get("editor") != "concat":
                if len(ledger["takes"]) == 1:
                    _write_non_concat_suggest(app, ledger)
                    return
                reason_e, next_e = _fail_reason_for("editor_one_take_only")
                fail_info = {
                    "code": "editor_one_take_only",
                    "reason": reason_e,
                    "next": next_e,
                    "takeNo": None,
                    "step": "sound",
                    "canRetry": False,
                    "mayDoubleCharge": False,
                }
                _mutate_ledger(app, project_id, run_id, lambda f: f.__setitem__("fail", fail_info))
                ledger["fail"] = fail_info
                raise SpeechError(422, "editor_one_take_only", reason_e)

            # Verify script exists and is readable BEFORE quoting or spending anything.
            if not (ledger.get("scriptText") or "").strip():
                snap = _read_script_snapshot(app, project_id)
                _require_nonempty_script(snap)
                script_text = _script_text_from_snapshot(snap)

                def save_script(fresh: JsonRecord) -> None:
                    fresh["scriptSnapshot"] = snap
                    fresh["scriptText"] = script_text

                _mutate_ledger(app, project_id, run_id, save_script)
                ledger["scriptSnapshot"] = snap
                ledger["scriptText"] = script_text

            if build_only:
                spoken_takes, spoken_transcripts = _load_done_transcripts(app, ledger)
                _build_first_version(app, ledger, spoken_takes, spoken_transcripts, exec_ctx=exec_ctx)
                return

            # 1) sound step (free)
            if ledger.get("state") in {"idle", "sound"}:
                sounds = _prepare_all_sounds(app, ledger, exec_ctx=exec_ctx)
            else:
                sounds = _ensure_sounds_for_takes(app, ledger, exec_ctx=exec_ctx)

            if _is_stopped(app, run_id, exec_ctx, project_id=project_id):
                raise SpeechError(409, "stopped", "已停下")

            # 2) check approval / quote before spending
            rdir = _receipts_dir(app)
            try:
                q = speech_job.quote(ledger["takes"], rdir)
            except speech_job.SpeechJobError as exc:
                if exc.code == "duration_unreadable":
                    raise SpeechError(
                        422,
                        "duration_unreadable",
                        _fail_reason_for("duration_unreadable", take_no=exc.take_no)[0],
                        take_no=exc.take_no,
                    ) from exc
                raise SpeechError(503, "speech_unreadable", "读不到转写回执") from exc

            latest_ledger = _load_run(app, project_id, run_id)
            approved = latest_ledger.get("approved") or {}
            approved_keys = set(approved.get("keys") or [])

            if q["unknown"] and not _approved_allows_unknown(approved, q["unknown"]):
                unknown_set = set(q["unknown"])
                reason_u, next_u = _fail_reason_for("charge_unknown")
                fail_info = {
                    "code": "charge_unknown",
                    "reason": reason_u,
                    "next": next_u,
                    "takeNo": None,
                    "step": "words",
                    "canRetry": True,
                    "mayDoubleCharge": True,
                }
                def mark_unknowns(fresh: JsonRecord) -> None:
                    for t in fresh["takes"]:
                        if _take_key_of(t) in unknown_set:
                            t["state"] = "unknown"
                    fresh["fail"] = fail_info
                _mutate_ledger(app, project_id, run_id, mark_unknowns)
                ledger["fail"] = fail_info
                raise SpeechError(409, "charge_unknown", reason_u)

            missing_approval, _ = _unapproved_keys(latest_ledger, q, ack_double=False)
            if missing_approval:
                reask_tokens = _reask_tokens_for(q, missing_approval)
                note = _charged_retry_note(ledger["takes"], list(reask_tokens)) if reask_tokens else None
                proceed = _propose_approval(
                    app, ledger, bill_keys=missing_approval, ack_double=False,
                    reask_tokens=reask_tokens, note=note,
                )
                if not proceed:
                    return

            # 3) words step
            spoken_takes, spoken_transcripts = _transcribe_all(app, ledger, sounds, exec_ctx=exec_ctx)

            # 4) building step
            _build_first_version(app, ledger, spoken_takes, spoken_transcripts, exec_ctx=exec_ctx)
        except SpeechError as exc:
            if exc.code == "stopped":
                def finish_stopped(fresh: JsonRecord) -> None:
                    fresh["state"] = "stopped"
                    fresh["pendingVersion"] = None
                    _clear_pending_fields(fresh)
                    fresh["fail"] = None
                    fresh["progress"] = None
                _mutate_ledger(app, project_id, run_id, finish_stopped)
                return
            if exc.code == "approval_required":
                return
            def finish_err(fresh: JsonRecord) -> JsonRecord:
                failed_step = fresh.get("state") or ledger.get("state") or "failed"
                fresh["state"] = "failed"
                fresh["pendingVersion"] = None
                _clear_pending_fields(fresh)
                if not fresh.get("fail"):
                    reason, next_action = _fail_reason_for(exc.code, take_no=exc.take_no)
                    fresh["fail"] = {
                        "code": exc.code,
                        "reason": reason,
                        "next": next_action,
                        "takeNo": exc.take_no,
                        "step": failed_step,
                        "canRetry": exc.code not in {"editor_one_take_only", "nothing_left"},
                        "mayDoubleCharge": exc.code == "charge_unknown",
                    }
                fresh["progress"] = None
                return fresh
            fresh_err = _mutate_ledger(app, project_id, run_id, finish_err)
            _desk_gate_write(app, fresh_err, state="failed", steps=[
                {"step": "editor" if fresh_err["fail"]["step"] == "building" else "transcribe",
                 "status": "failed", "failureCode": exc.code},
            ])
            if exec_ctx is not None:
                raise
        except Exception as exc:
            safe_tb = _redact_text(
                "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
                script_text=f"{ledger.get('scriptText') or ''}\n{ledger.get('pendingScriptText') or ''}",
            )
            LOGGER.error("口播处理出错 project=%s run=%s err=%s\n%s",
                         project_id, run_id, type(exc).__name__, safe_tb)
            def finish_unhandled(fresh: JsonRecord) -> None:
                failed_step = fresh.get("state") or ledger.get("state") or "failed"
                fresh["state"] = "failed"
                fresh["pendingVersion"] = None
                _clear_pending_fields(fresh)
                fresh["fail"] = {
                    "code": "operation_failed",
                    "reason": _FAIL_REASON_BY_CODE["operation_failed"][0],
                    "next": _FAIL_REASON_BY_CODE["operation_failed"][1],
                    "takeNo": None,
                    "step": failed_step,
                    "canRetry": True,
                    "mayDoubleCharge": False,
                }
                fresh["progress"] = None
            fresh_err = _mutate_ledger(app, project_id, run_id, finish_unhandled)
            _desk_gate_write(app, fresh_err, state="failed", steps=[
                {"step": "editor", "status": "failed", "failureCode": "operation_failed"},
            ])
            if exec_ctx is not None:
                raise
    finally:
        with _GLOBAL_GUARD:
            _PROGRESS_WARNED_RUNS.discard(str(run_id))
        _unmark_run_waiting(app, run_id)
        _unmark_run_active(app, run_id)
        if acquired:
            run_lock.release()
        _wake_watcher(app)


def _spawn_pipeline(app: StudioApplication, project_id: str, run_id: str, *, build_only: bool = False, from_watcher: bool = False) -> threading.Thread:
    t = threading.Thread(
        target=_execute_pipeline,
        args=(app, project_id, run_id),
        kwargs={"build_only": build_only, "from_watcher": from_watcher},
        name=f"speech-{run_id}",
        daemon=True,
    )
    t.start()
    return t


def _classify_handoff_line(
    app: StudioApplication,
    *,
    project_id: str,
    job_id: str,
    run_record: Mapping[str, JsonValue] | None,
    workspace: Path | None,
    project_dir: Path,
    run_dir: Path | None,
) -> tuple[str, JsonRecord | None]:
    """Classify a desk handoff as ``('spoken', snapshot_or_None)``, ``('skip', None)``, or ``('wait', None)``."""
    if _has_marker(run_dir, _DIRECT_DELIVER_MARKERS):
        return "skip", None
    if not isinstance(run_record, Mapping) or workspace is None:
        return "wait", None
    if "/" in job_id or "\\" in job_id or job_id in {".", ".."}:
        return "skip", None

    ws_resolved = workspace.resolve()
    descriptor_path = ws_resolved / "video-inputs" / job_id / "video.json"
    if not descriptor_path.resolve().is_relative_to(ws_resolved):
        return "skip", None
    try:
        desc_info = descriptor_path.lstat()
    except FileNotFoundError:
        return "wait", None
    except OSError:
        return "wait", None
    if stat.S_ISLNK(desc_info.st_mode) or not stat.S_ISREG(desc_info.st_mode):
        LOGGER.warning("交稿描述文件无效，下一轮再看 job=%s", job_id)
        return "wait", None
    try:
        descriptor = json.loads(descriptor_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        LOGGER.warning("交稿描述文件读不懂，下一轮再看 job=%s", job_id)
        return "wait", None
    if not isinstance(descriptor, dict):
        LOGGER.warning("交稿描述文件形状不对，下一轮再看 job=%s", job_id)
        return "wait", None

    if "line" in descriptor:
        raw_line = descriptor["line"]
        if raw_line == "spoken":
            return "spoken", None
        if raw_line in {"teaching", "direct"}:
            return "skip", None
        LOGGER.warning("跳过读不懂的 line 值 job=%s line=%r", job_id, raw_line)
        return "skip", None

    # Legacy client without top-level `line`: infer conservatively from work state.
    steps = run_record.get("steps")
    if isinstance(steps, list) and any(isinstance(s, Mapping) and s.get("action") == "compose" for s in steps):
        return "skip", None
    if _has_marker(project_dir, _SUGGEST_PROJECT_MARKERS) or _has_marker(run_dir, _SUGGEST_RUN_MARKERS):
        return "skip", None
    try:
        snapshot = _read_script_snapshot(app, project_id)
    except SpeechError as exc:
        LOGGER.warning("推断交稿类型时口播稿读不到，下一轮再看 job=%s code=%s", job_id, exc.code)
        return "wait", None
    if not snapshot["segments"]:
        return "wait", None
    return "spoken", snapshot


def _create_desk_run_from_event(app: StudioApplication, event_path: Path) -> tuple[JsonRecord, bool] | None:
    """Create a desk speech ledger for a new spoken handoff event. Returns (ledger, auto_start)."""
    try:
        info = event_path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            return None
    except OSError:
        return None
    event_sig = [info.st_size, info.st_mtime_ns, info.st_ino]
    bad_cache = getattr(app, "_speech_bad_handoffs", None)
    if bad_cache is None:
        with _GLOBAL_GUARD:
            bad_cache = getattr(app, "_speech_bad_handoffs", None)
            if bad_cache is None:
                bad_cache = {}
                app._speech_bad_handoffs = bad_cache
    ev_key = str(event_path)
    if bad_cache.get(ev_key) == event_sig:
        return None
    try:
        event = json.loads(event_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        LOGGER.warning("跳过读不到的交稿事件 %s", event_path.name)
        bad_cache[ev_key] = event_sig
        return None
    if not isinstance(event, dict):
        bad_cache[ev_key] = event_sig
        return None
    job_id = event.get("jobId")
    binding = event.get("binding") if isinstance(event.get("binding"), dict) else {}
    project_id = binding.get("projectId")
    raw_takes = event.get("takes")
    if not isinstance(job_id, str) or not job_id or not _is_valid_project_id(project_id) or not isinstance(raw_takes, list):
        bad_cache[ev_key] = event_sig
        return None
    if not raw_takes:
        return None

    # Resolve metadata and hash takes OUTSIDE _project_lock so scans never stall behind active runs.
    try:
        existing_pre, bad_pre = _read_project_ledgers(app, project_id)
    except SpeechError:
        LOGGER.warning("口播账本读不到，不新建 %s", project_id)
        return None
    if bad_pre:
        LOGGER.warning("口播账本有损坏文件，不新建 %s: %s", project_id, ", ".join(bad_pre))
        return None
    if any(item.get("jobId") == job_id for item in existing_pre):
        return None

    try:
        app.store.get_project(project_id)
    except ProjectStoreError:
        LOGGER.warning("找不到交稿作品 %s", project_id)
        return None

    sroot = _selection_root(app)
    media_root = sroot.parent.resolve()
    run_record = read_run_record(sroot, job_id)
    delivered_at = run_record.get("delivered_at") if isinstance(run_record, dict) else None
    workspace = (media_root / run_record["workspace_ref"]).resolve() if isinstance(run_record, dict) and run_record.get("workspace_ref") else None
    try:
        project_dir = (media_root / run_record["project_root_ref"]).resolve() if isinstance(run_record, dict) and run_record.get("project_root_ref") else app.store.local_workspace_path(project_id).resolve()
    except ProjectStoreError:
        return None

    run_dir = (workspace / "runs" / hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:32]) if workspace else None
    line_kind, snapshot = _classify_handoff_line(
        app,
        project_id=project_id,
        job_id=job_id,
        run_record=run_record,
        workspace=workspace,
        project_dir=project_dir,
        run_dir=run_dir,
    )
    if line_kind != "spoken":
        return None

    # Check script cheaply BEFORE hashing takes or running ffprobe.
    if snapshot is None:
        try:
            snapshot = _read_script_snapshot(app, project_id)
        except SpeechError as exc:
            LOGGER.warning("口播稿这会儿读不到，下一轮再看 job=%s code=%s", job_id, exc.code)
            return None
        if not snapshot["segments"]:
            return None

    editor = str(event.get("editor") or "concat")
    expired = _is_handoff_expired(delivered_at, event_path)
    idle_only = expired or _has_marker(run_dir, _IDLE_MARKERS)

    takes, take_err = _resolve_desk_takes(project_dir, raw_takes)
    if take_err is not None:
        LOGGER.warning("交稿录像核对失败 %s: %s (take=%s)", job_id, take_err.code, take_err.take_no)

    with _project_lock(app, project_id):
        try:
            existing, bad_files = _read_project_ledgers(app, project_id)
        except SpeechError:
            LOGGER.warning("口播账本读不到，不新建 %s", project_id)
            return None
        if bad_files:
            LOGGER.warning("口播账本有损坏文件，不新建 %s: %s", project_id, ", ".join(bad_files))
            return None
        if any(item.get("jobId") == job_id for item in existing):
            return None

        ledger = _new_ledger(
            project_id=project_id,
            line="desk",
            takes=takes,
            editor=editor,
            project_dir=project_dir,
            media_root=media_root,
            script_snapshot=snapshot,
            job_id=job_id,
            request_id=event.get("requestId"),
            binding=binding,
            workspace=workspace,
            delivered_at=delivered_at,
            desk_expired=expired,
            state="idle",
        )
        ledger["handoffSig"] = event_sig

        if take_err is not None:
            reason, next_action = _fail_reason_for(take_err.code, take_no=take_err.take_no)
            ledger["state"] = "failed"
            ledger["fail"] = {
                "code": take_err.code,
                "reason": reason,
                "next": next_action,
                "takeNo": take_err.take_no,
                "step": "sound",
                "canRetry": True,
                "mayDoubleCharge": False,
            }
            _write_ledger(app, ledger)
            _desk_gate_write(app, ledger, state="failed", steps=[
                {"step": "transcribe", "status": "failed", "failureCode": take_err.code},
            ])
            return ledger, False

        if editor != "concat" and len(takes) > 1:
            reason_e, next_e = _fail_reason_for("editor_one_take_only")
            ledger["state"] = "failed"
            ledger["fail"] = {
                "code": "editor_one_take_only",
                "reason": reason_e,
                "next": next_e,
                "takeNo": None,
                "step": "sound",
                "canRetry": False,
                "mayDoubleCharge": False,
            }
            _write_ledger(app, ledger)
            _desk_gate_write(app, ledger, state="failed", steps=[
                {"step": "editor", "status": "blocked", "failureCode": "editor_one_take_only"},
            ])
            return ledger, False

        auto_start = (editor == "concat") and (not idle_only)
        if auto_start:
            ledger["autoStartQueued"] = True
            ledger["queuedAt"] = utc_now_iso()
        _write_ledger(app, ledger)

        if editor != "concat":
            _write_non_concat_suggest(app, ledger)
            return ledger, False

        return ledger, auto_start


def scan_handoffs(app: StudioApplication, *, sync: bool = False) -> list[str]:
    """Scan handoffs/ once, create missing speech ledgers, and start at most one queued run."""
    handoffs_dir = _selection_root(app) / "handoffs"
    paths: list[Path] = []
    try:
        paths = sorted(p for p in handoffs_dir.iterdir() if p.suffix == ".json")
    except (FileNotFoundError, OSError):
        paths = []

    created: list[str] = []
    for event_path in paths:
        res = _create_desk_run_from_event(app, event_path)
        if res is None:
            continue
        ledger, _auto_start = res
        created.append(ledger["runId"])

    if not _app_run_lock(app).locked():
        for queued in _list_queued_runs(app):
            pid = queued["projectId"]
            rid = queued["runId"]
            if _is_run_active(app, rid) or _is_run_waiting(app, rid):
                continue
            with _project_lock(app, pid):
                try:
                    fresh = _load_run(app, pid, rid)
                except SpeechError:
                    continue
                if not _is_queued_for_auto_start(fresh):
                    continue
                if sync:
                    _execute_pipeline(app, pid, rid, from_watcher=True)
                    break
                if _app_run_lock(app).locked():
                    break
                _mark_run_waiting(app, rid)
                _spawn_pipeline(app, pid, rid, from_watcher=True)
                break
    return created


def watch_handoffs(app: StudioApplication) -> threading.Thread | None:
    """Start the background handoff watcher once per application."""
    if not hasattr(app, "store"):
        return None
    with _GLOBAL_GUARD:
        existing = getattr(app, "_speech_watcher", None)
        if existing is not None and existing.is_alive():
            return existing
        stop_event = threading.Event()
        wake_event = threading.Event()
        app._speech_watcher_stop = stop_event
        app._speech_watcher_wake = wake_event

        def loop() -> None:
            while not stop_event.is_set():
                wake_event.clear()
                try:
                    scan_handoffs(app)
                except Exception:
                    LOGGER.exception("扫描交稿事件出错")
                wake_event.wait(WATCH_INTERVAL_SECONDS)

        thread = threading.Thread(target=loop, name="speech-handoff-watch", daemon=True)
        app._speech_watcher = thread
        thread.start()
        return thread


def stop_watcher(app: StudioApplication) -> None:
    event = getattr(app, "_speech_watcher_stop", None)
    if event is not None:
        event.set()
    _wake_watcher(app)


def resume_runs(app: StudioApplication) -> list[str]:
    """Resume approved or non-paid interrupted speech runs on startup."""
    root = _speech_root(app)
    try:
        project_dirs = sorted(p for p in root.iterdir() if p.is_dir())
    except FileNotFoundError:
        return []
    except OSError as exc:
        LOGGER.warning("读取口播目录失败 err=%s", type(exc).__name__)
        return []

    to_resume: list[tuple[str, str, bool]] = []
    for pdir in project_dirs:
        if not _is_valid_project_id(pdir.name):
            continue
        try:
            ledgers = _list_project_ledgers(app, pdir.name)
        except SpeechError:
            LOGGER.warning("跳过损坏的口播目录")
            continue
        for ledger in ledgers:
            state = ledger.get("state")
            run_id = ledger["runId"]
            project_id = ledger["projectId"]
            if state == "asking":
                ask_info = ledger.get("ask") or {}
                ask_id = ask_info.get("askId")
                if not ask_id:
                    continue
                try:
                    rec = approvals.read_ask(_state_dir(app), ask_id)
                except DeskError:
                    continue
                if rec["state"] in {"charge_unknown", "completed"}:
                    def promote_ask(fresh: JsonRecord, aid: str = ask_id) -> None:
                        existing_app = fresh.get("approved") or {}
                        if existing_app.get("askId") != aid:
                            a_info = fresh.get("ask") or {}
                            a_keys = list(a_info.get("keys") or [])
                            a_ack = bool(a_info.get("ackDouble"))
                            a_ack_keys = list(a_info.get("ackDoubleKeys") or []) if a_ack else []
                            if a_ack and not a_ack_keys:
                                q_now = speech_job.quote(fresh["takes"], _receipts_dir(app))
                                a_ack_keys = [k for k in q_now["unknown"] if k in set(a_keys)]
                            cap, _, _ = _cap_for_keys(fresh["takes"], a_keys)
                            merged_keys = list(dict.fromkeys([*(existing_app.get("keys") or []), *a_keys]))
                            fresh["approved"] = {
                                "askId": aid,
                                "keys": merged_keys,
                                "cap": a_info.get("cap", cap),
                                "ackDouble": a_ack and bool(a_ack_keys),
                                "ackDoubleKeys": a_ack_keys,
                                "ackDoubleUsed": [],
                                "chargedRetryTokens": dict(a_info.get("chargedRetryTokens") or {}),
                                "chargedRetryUsed": [],
                            }
                        fresh["state"] = "words"
                    _mutate_ledger(app, project_id, run_id, promote_ask)
                    to_resume.append((project_id, run_id, False))
            elif state in {"sound", "words"}:
                to_resume.append((project_id, run_id, False))
            elif state == "building":
                swap = ledger.get("buildSwap")
                has_prev_version = int(ledger.get("version") or 0) >= 1 or (
                    isinstance(swap, Mapping)
                    and isinstance(swap.get("prevVersion"), int)
                    and not isinstance(swap.get("prevVersion"), bool)
                    and swap["prevVersion"] >= 1
                )
                if has_prev_version:
                    with _project_lock(app, project_id):
                        try:
                            cur = _load_run(app, project_id, run_id)
                        except SpeechError:
                            continue
                        if cur.get("state") != "building":
                            continue
                        _recover_build_swap(app, cur)
                        reason, next_action = _fail_reason_for("build_failed")
                        fail_info = {
                            "code": "build_failed",
                            "reason": reason,
                            "next": next_action,
                            "takeNo": None,
                            "step": "building",
                            "canRetry": True,
                            "mayDoubleCharge": False,
                        }
                        def finish_crashed_rebuild(fresh: JsonRecord, fi: JsonRecord = fail_info) -> None:
                            fresh["state"] = "failed"
                            fresh["fail"] = fi
                            fresh["progress"] = None
                            fresh["pendingVersion"] = None
                            fresh["buildSwap"] = None
                            _clear_pending_fields(fresh)
                        fresh_rec = _mutate_ledger(app, project_id, run_id, finish_crashed_rebuild)
                    _desk_gate_write(app, fresh_rec, state="failed", steps=[
                        {"step": "editor", "status": "failed", "failureCode": "build_failed"},
                    ])
                    continue
                build_only = all(
                    (speech_job.read_receipt(_receipts_dir(app), t.get("takeKey") or speech_job.take_key(t)) or {}).get("state") == "done"
                    for t in ledger.get("takes") or []
                )
                to_resume.append((project_id, run_id, build_only))

    if not to_resume:
        return []

    def runner() -> None:
        for pid, rid, build_only in to_resume:
            try:
                _execute_pipeline(app, pid, rid, build_only=build_only)
            except Exception:
                LOGGER.exception("恢复口播失败")

    threading.Thread(target=runner, name="speech-resume", daemon=True).start()
    return [rid for _, rid, _ in to_resume]


def media_file(app: StudioApplication, project_id: str, run_id: str, filename: str, *, version: int | None = None) -> tuple[Path, str]:
    """Resolve one preview/sound/thumb file strictly scoped to project_id and run_id."""
    allowed = {"first.mp4", "sound.m4a", "thumb-first-take.jpg", "thumb-last-take.jpg", "thumb-first.jpg"}
    if filename not in allowed:
        raise SpeechError(404, "speech_not_found", "找不到这个文件")
    ledger = _load_run(app, project_id, run_id)
    mdir = _media_dir(app, project_id, run_id).resolve()
    if filename == "sound.m4a":
        target = mdir / "sound.m4a"
        content_type = "audio/mp4"
    elif filename in {"thumb-first-take.jpg", "thumb-last-take.jpg"}:
        target = mdir / filename
        content_type = "image/jpeg"
    elif filename == "thumb-first.jpg":
        ver = version if version is not None else int(ledger.get("version") or 0)
        if type(ver) is not int or ver < 1:
            raise SpeechError(404, "speech_not_found", "还没有这一版预览")
        target = mdir / f"thumb-first-v{ver}.jpg"
        content_type = "image/jpeg"
    else:
        ver = version if version is not None else int(ledger.get("version") or 0)
        if type(ver) is not int or ver < 1:
            raise SpeechError(404, "speech_not_found", "还没有这一版预览")
        target = mdir / f"first-{ver}.mp4"
        content_type = "video/mp4"
    try:
        info = target.lstat()
    except OSError as exc:
        raise SpeechError(404, "speech_not_found", "找不到这个文件") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise SpeechError(404, "speech_not_found", "找不到这个文件")
    if not target.resolve().is_relative_to(mdir):
        raise SpeechError(404, "speech_not_found", "找不到这个文件")
    return target, content_type


def _resolve_start_context(app: StudioApplication, value: Mapping[str, JsonValue]) -> tuple[JsonRecord | None, list[JsonRecord], str, Path, Path]:
    project_id = value["projectId"]
    _validate_project(app, project_id)
    run_id = value.get("runId")
    raw_takes = value.get("takes")
    if run_id:
        ledger = _load_run(app, project_id, run_id)
        return ledger, list(ledger["takes"]), str(ledger.get("editor") or "concat"), Path(ledger["projectDir"]), Path(ledger["mediaRoot"])
    ledger, bad_files = _latest_run_with_status(app, project_id)
    if ledger is None and bad_files and raw_takes is None:
        raise SpeechError(503, "speech_unreadable", "读不到口播记录")
    if ledger is not None and raw_takes is None:
        return ledger, list(ledger["takes"]), str(ledger.get("editor") or "concat"), Path(ledger["projectDir"]), Path(ledger["mediaRoot"])
    if raw_takes is None:
        raise SpeechError(422, "no_takes", "请先挑录好的视频")
    project_dir, takes = _resolve_local_takes(app, project_id, raw_takes)
    choice = _editor_info(app, project_id)["id"]
    media_root = _selection_root(app).parent.resolve()
    return None, takes, choice, project_dir, media_root


def _quote_start(app: StudioApplication, value: JsonRecord) -> JsonRecord | None:
    try:
        ledger, takes, editor, _project_dir, _media_root = _resolve_start_context(app, value)
        if ledger is not None and ledger.get("line") == "desk":
            takes = _recheck_desk_takes(ledger)
        elif ledger is not None:
            takes = _refresh_local_missing_durations(takes)
    except SpeechError as exc:
        raise DeskError(exc.status, exc.code, exc.message) from exc
    if not takes:
        raise DeskError(422, "no_takes", "请先挑录好的视频")
    if ledger is None or not (ledger.get("scriptText") or "").strip():
        try:
            script = _read_script_snapshot(app, value["projectId"])
            _require_nonempty_script(script)
        except SpeechError as exc:
            raise DeskError(exc.status, exc.code, exc.message) from exc
    if editor != "concat":
        if len(takes) > 1:
            raise DeskError(422, "editor_one_take_only", "这个剪辑软件一次只能剪一段")
        return None
    try:
        q = speech_job.quote(takes, _receipts_dir(app))
    except speech_job.SpeechJobError as exc:
        if exc.code == "duration_unreadable":
            raise DeskError(
                422,
                "duration_unreadable",
                _fail_reason_for("duration_unreadable", take_no=exc.take_no)[0],
            ) from exc
        raise DeskError(503, "speech_unreadable", "读不到转写回执") from exc
    ack_double = bool(value.get("ackDoubleCharge"))
    if q["unknown"] and not ack_double:
        raise DeskError(409, "charge_unknown", "有段录像不确定有没有扣费")
    bill_keys, _unknown_keys = _unapproved_keys(ledger, q, ack_double=ack_double)
    if not bill_keys:
        return None
    try:
        _require_billable_durations(takes, bill_keys)
    except SpeechError as exc:
        raise DeskError(exc.status, exc.code, exc.message) from exc
    cap, _minutes, _sec = _cap_for_keys(takes, bill_keys)
    reask_tokens = _reask_tokens_for(q, bill_keys)
    digest = _quote_digest(bill_keys, ack_double=ack_double, reask_tokens=reask_tokens)
    revision = ledger["runId"] if ledger is not None else f"local:{digest}"
    return {
        "calls": len(bill_keys),
        "cap": cap,
        "via": _VIA_LABEL,
        "billing": "metered",
        "targets": [value["projectId"]],
        "digest": digest,
        "revision": revision,
    }


def _apply_exec_ask(
    ledger: JsonRecord,
    exec_ctx: JsonRecord,
    *,
    ack_double_charge: bool,
    bill_keys: list[str],
    unknown_keys: list[str],
    reask_tokens: Mapping[str, str] | None = None,
) -> None:
    # Approved ask already inside _launch's worker thread; never overwrite consumed ackDouble.
    existing_app = ledger.get("approved") or {}
    if existing_app.get("askId") != exec_ctx.get("ask_id"):
        ledger["ask"] = {
            **(ledger.get("ask") or {}),
            "askId": exec_ctx.get("ask_id"),
            "keys": bill_keys,
            "ackDouble": ack_double_charge and bool(unknown_keys),
            "ackDoubleKeys": unknown_keys if ack_double_charge else [],
            "chargedRetryTokens": dict(reask_tokens or {}),
        }


def _build_first_supports_retake_bindings(fn: Callable[..., JsonRecord]) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return "retake_bindings" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def _allowed_cut_actions(row: Mapping[str, JsonValue]) -> frozenset[str]:
    kind = str(row.get("kind") or "")
    if kind in _READONLY_CUT_KINDS:
        return frozenset()
    raw_actions = row.get("actions")
    has_actions = isinstance(raw_actions, Sequence) and not isinstance(raw_actions, (str, bytes))
    declared = {str(a) for a in raw_actions if isinstance(a, str)} if has_actions else set()

    if kind == "pause":
        allowed = {"cut", "keep", "longer"}
        return frozenset(declared & allowed) if has_actions else frozenset(allowed)
    if kind == "filler":
        allowed = {"cut", "keep"}
        return frozenset(declared & allowed) if has_actions else frozenset(allowed)
    if kind == "tail":
        if has_actions:
            return frozenset(declared & {"keep", "longer"})
        return frozenset({"keep"})
    if kind == "retake":
        if has_actions:
            saveable = declared & {"first", "cut", "keep"}
            if saveable:
                # Preserve legacy "keep" compatibility for retakes while gating "first" on explicit eligibility.
                saveable.add("keep")
            return frozenset(saveable)
        # Legacy ledger without `actions`: disallow "first", preserve "keep"/"cut".
        return frozenset({"keep", "cut"})
    return frozenset()


def _allowed_actions_by_cut_id(ledger: Mapping[str, JsonValue]) -> dict[str, frozenset[str]]:
    allowed_by_id: dict[str, frozenset[str]] = {}
    for source in (ledger.get("cuts") or (), ledger.get("listen") or ()):
        if not isinstance(source, Sequence) or isinstance(source, (str, bytes)):
            continue
        for row in source:
            if not isinstance(row, Mapping) or row.get("id") is None:
                continue
            cid = str(row["id"])
            row_allowed = _allowed_cut_actions(row)
            if cid in allowed_by_id:
                allowed_by_id[cid] = allowed_by_id[cid] & row_allowed
            else:
                allowed_by_id[cid] = row_allowed
    return allowed_by_id


def _retake_binding_for_cut(
    ledger: Mapping[str, JsonValue],
    cid: str,
    row: Mapping[str, JsonValue] | None,
) -> JsonRecord | None:
    existing = ledger.get("retakeBindings")
    if isinstance(existing, Mapping):
        bound = existing.get(cid)
        if isinstance(bound, Mapping):
            return dict(bound)
    if not isinstance(row, Mapping) or str(row.get("kind") or "") != "retake":
        return None
    again = row.get("again")
    if not isinstance(again, Mapping):
        return None
    raw_takes = ledger.get("takes") or ()
    spoken_takes = [t for t in raw_takes if isinstance(t, Mapping) and not t.get("silent")]
    if not spoken_takes:
        spoken_takes = [t for t in raw_takes if isinstance(t, Mapping)]
    take_no = row.get("takeNo")
    rep_take_no = again.get("takeNo")
    if type(take_no) is not int or type(rep_take_no) is not int:
        return None
    if not (1 <= take_no <= len(spoken_takes) and 1 <= rep_take_no <= len(spoken_takes)):
        return None
    try:
        take_key = _take_key_of(spoken_takes[take_no - 1])
        rep_key = _take_key_of(spoken_takes[rep_take_no - 1])
        start = round(float(row["start"]), 3)
        end = round(float(row["end"]), 3)
        rep_start = round(float(again["start"]), 3)
        rep_end = round(float(again["end"]), 3)
    except (KeyError, TypeError, ValueError, speech_job.SpeechJobError):
        return None
    if not all(math.isfinite(v) for v in (start, end, rep_start, rep_end)):
        return None
    return {
        "take_key": take_key,
        "start": start,
        "end": end,
        "repeated_at": {
            "take_key": rep_key,
            "start": rep_start,
            "end": rep_end,
        },
    }


def _failure(status: int, code: str, message: str):
    return status, {"ok": False, "error": {"code": code, "message": message}}


def _handle(ctx: RequestContext, op: str, value: JsonRecord):
    app = ctx.app
    project_id = value["projectId"]
    try:
        if op == "speech.show":
            ledger, bad_files = _latest_run_with_status(app, project_id)
            if ledger is None and bad_files:
                raise SpeechError(503, "speech_unreadable", "读不到口播记录")
            return 200, {"ok": True, "data": _build_show_payload(app, project_id, ledger, unreadable_runs=len(bad_files))}

        if op == "speech.start":
            exec_ctx = desk_runtime.current_execution()
            # Resolve context and hash takes OUTSIDE _project_lock so long hashes never stall stop/show.
            ledger, takes, editor, project_dir, media_root = _resolve_start_context(app, value)
            refreshed_desk_takes: list[dict[str, Any]] | None = None
            if ledger is not None and exec_ctx is None:
                if ledger.get("state") in _RUNNING_STATES or _is_run_active(app, ledger["runId"]):
                    raise SpeechError(409, "already_running", "正在剪这一版")
            if ledger is not None and ledger.get("line") == "desk":
                refreshed_desk_takes = _recheck_desk_takes(ledger)
                takes = refreshed_desk_takes

            script_snap: dict[str, Any] | None = None
            if ledger is None or not (ledger.get("scriptText") or "").strip():
                script_snap = _read_script_snapshot(app, project_id)
                _require_nonempty_script(script_snap)

            if editor != "concat" and len(takes) > 1:
                raise SpeechError(422, "editor_one_take_only", _fail_reason_for("editor_one_take_only")[0])

            build_only = False
            if exec_ctx is None and ledger is not None and editor == "concat":
                check_ledger = dict(ledger)
                if refreshed_desk_takes is not None:
                    check_ledger["takes"] = refreshed_desk_takes
                build_only = _all_takes_done(app, check_ledger)

            exec_ask_bill_keys: list[str] = []
            exec_ask_unknown_keys: list[str] = []
            exec_ask_reask_tokens: dict[str, str] = {}
            ack_double_charge = bool(value.get("ackDoubleCharge"))
            if exec_ctx is not None and editor == "concat":
                if refreshed_desk_takes is not None:
                    q_takes = refreshed_desk_takes
                elif ledger is not None:
                    q_takes = _refresh_local_missing_durations(ledger["takes"])
                    refreshed_desk_takes = q_takes
                else:
                    q_takes = takes
                try:
                    q_exec = speech_job.quote(q_takes, _receipts_dir(app))
                except speech_job.SpeechJobError as exc:
                    if exc.code == "duration_unreadable":
                        raise SpeechError(
                            422,
                            "duration_unreadable",
                            _fail_reason_for("duration_unreadable", take_no=exc.take_no)[0],
                            take_no=exc.take_no,
                        ) from exc
                    raise SpeechError(503, "speech_unreadable", _fail_reason_for("speech_unreadable")[0]) from exc
                exec_ask_bill_keys, exec_ask_unknown_keys = _unapproved_keys(
                    ledger, q_exec, ack_double=ack_double_charge
                )
                exec_ask_reask_tokens = _reask_tokens_for(q_exec, exec_ask_bill_keys)
                _require_billable_durations(q_takes, exec_ask_bill_keys)

            with _project_lock(app, project_id):
                if ledger is None:
                    assert script_snap is not None
                    ledger = _new_ledger(
                        project_id=project_id,
                        line="local",
                        takes=takes,
                        editor=editor,
                        project_dir=project_dir,
                        media_root=media_root,
                        script_snapshot=script_snap,
                        state="idle" if editor != "concat" else "sound",
                    )
                    if exec_ctx is not None and editor == "concat":
                        _apply_exec_ask(
                            ledger,
                            exec_ctx,
                            ack_double_charge=ack_double_charge,
                            bill_keys=exec_ask_bill_keys,
                            unknown_keys=exec_ask_unknown_keys,
                            reask_tokens=exec_ask_reask_tokens,
                        )
                    _write_ledger(app, ledger)
                    _reset_stop_event(app, ledger["runId"])
                else:
                    ledger = _load_run(app, project_id, ledger["runId"])
                    if exec_ctx is None and (ledger.get("state") in _RUNNING_STATES or _is_run_active(app, ledger["runId"])):
                        raise SpeechError(409, "already_running", "正在剪这一版")
                    if refreshed_desk_takes is not None:
                        ledger["takes"] = refreshed_desk_takes
                    if script_snap is not None and not (ledger.get("scriptText") or "").strip():
                        ledger["scriptSnapshot"] = script_snap
                        ledger["scriptText"] = _script_text_from_snapshot(script_snap)
                    if editor != "concat":
                        pass
                    else:
                        ledger["stopRequested"] = False
                        ledger["autoStartQueued"] = False
                        ledger["queuedAt"] = None
                        ledger["fail"] = None
                        if exec_ctx is not None:
                            _apply_exec_ask(
                                ledger,
                                exec_ctx,
                                ack_double_charge=ack_double_charge,
                                bill_keys=exec_ask_bill_keys,
                                unknown_keys=exec_ask_unknown_keys,
                                reask_tokens=exec_ask_reask_tokens,
                            )
                        else:
                            ledger["state"] = "building" if build_only else "sound"
                        _write_ledger(app, ledger)
                        _reset_stop_event(app, ledger["runId"])

            if editor != "concat":
                _write_non_concat_suggest(app, ledger)
                return 200, {"ok": True, "data": {"runId": ledger["runId"]}}

            if exec_ctx is not None:
                _execute_pipeline(app, project_id, ledger["runId"], exec_ctx=exec_ctx)
            else:
                _spawn_pipeline(app, project_id, ledger["runId"], build_only=build_only)
            return 200, {"ok": True, "data": {"runId": ledger["runId"]}}

        if op == "speech.cuts":
            run_id = value["runId"]
            with _project_lock(app, project_id):
                ledger = _load_run(app, project_id, run_id)
                if _is_refining(ledger):
                    raise SpeechError(409, "already_refining", "已经打开精修，不能再改剪点")
                if ledger.get("state") in _RUNNING_STATES or _is_run_active(app, run_id):
                    raise SpeechError(409, "already_running", "正在剪这一版")
                if int(ledger.get("version") or 0) != int(value["version"]):
                    raise SpeechError(409, "version_changed", "版次已经变了，请重新读取")
                allowed_by_id = _allowed_actions_by_cut_id(ledger)
                rows_by_id: dict[str, Mapping[str, Any]] = {}
                for source in (ledger.get("cuts") or (), ledger.get("listen") or ()):
                    if not isinstance(source, Sequence) or isinstance(source, (str, bytes)):
                        continue
                    for row in source:
                        if isinstance(row, Mapping) and row.get("id") is not None:
                            cid_row = str(row["id"])
                            if cid_row not in rows_by_id or (
                                rows_by_id[cid_row].get("again") is None and row.get("again") is not None
                            ):
                                rows_by_id[cid_row] = row
                pending_decisions = dict(ledger.get("decisions") or {})
                raw_existing_bindings = ledger.get("retakeBindings")
                pending_retake_bindings = (
                    dict(raw_existing_bindings)
                    if isinstance(raw_existing_bindings, Mapping)
                    else {}
                )
                for item in value["items"]:
                    cid = item["id"]
                    if cid not in allowed_by_id:
                        raise SpeechError(422, "cut_unknown", "找不到这一处剪点")
                    action = item["do"]
                    if action not in allowed_by_id[cid]:
                        raise SpeechError(422, "decision_invalid", _fail_reason_for("decision_invalid")[0])
                    pending_decisions[cid] = action
                    if action == "first":
                        binding = _retake_binding_for_cut(ledger, cid, rows_by_id.get(cid))
                        if binding is not None:
                            pending_retake_bindings[cid] = binding
                ledger["pendingDecisions"] = pending_decisions
                ledger["pendingRetakeBindings"] = pending_retake_bindings
                ledger["pendingScriptSnapshot"] = None
                ledger["pendingScriptText"] = None
                ledger["pendingVersion"] = int(ledger["version"]) + 1
                ledger["state"] = "building"
                ledger["stopRequested"] = False
                ledger["fail"] = None
                ledger["progress"] = {"step": "building", "done": 0, "total": 1, "seconds": 0.0}
                _write_ledger(app, ledger)
                _reset_stop_event(app, run_id)
            payload = _build_show_payload(app, project_id, ledger)
            _spawn_pipeline(app, project_id, run_id, build_only=True)
            return 200, {"ok": True, "data": payload}

        if op == "speech.recut":
            run_id = value["runId"]
            current_script = _read_script_snapshot(app, project_id)
            _require_nonempty_script(current_script)
            with _project_lock(app, project_id):
                ledger = _load_run(app, project_id, run_id)
                if _is_refining(ledger):
                    raise SpeechError(409, "already_refining", "已经打开精修，不能再重剪")
                if ledger.get("state") in _RUNNING_STATES or _is_run_active(app, run_id):
                    raise SpeechError(409, "already_running", "正在剪这一版")
                snapshot = ledger.get("scriptSnapshot") or {}
                if ledger.get("line") == "desk" and int(snapshot.get("version") or 0) != current_script["version"]:
                    raise SpeechError(409, "desk_must_resend", "策划台改了稿子，要从策划台重新交稿")
                ledger["pendingDecisions"] = None
                ledger["pendingRetakeBindings"] = None
                ledger["pendingScriptSnapshot"] = current_script
                ledger["pendingScriptText"] = _script_text_from_snapshot(current_script)
                ledger["pendingVersion"] = int(ledger.get("version") or 0) + 1
                ledger["state"] = "building"
                ledger["stopRequested"] = False
                ledger["fail"] = None
                ledger["progress"] = {"step": "building", "done": 0, "total": 1, "seconds": 0.0}
                _write_ledger(app, ledger)
                _reset_stop_event(app, run_id)
            payload = _build_show_payload(app, project_id, ledger)
            _spawn_pipeline(app, project_id, run_id, build_only=True)
            return 200, {"ok": True, "data": payload}

        if op == "speech.stop":
            run_id = value["runId"]
            with _project_lock(app, project_id):
                ledger = _load_run(app, project_id, run_id)
                is_active = _is_run_active(app, run_id)
                is_waiting = _is_run_waiting(app, run_id)
                is_queued = _is_queued_for_auto_start(ledger)
                is_running_state = ledger.get("state") in _RUNNING_STATES
                if not (is_active or is_waiting or is_queued or is_running_state):
                    raise SpeechError(409, "not_running", "现在没有在跑")
                ledger["stopRequested"] = True
                if not is_active and (is_waiting or is_queued):
                    ledger["autoStartQueued"] = False
                    ledger["queuedAt"] = None
                    ledger["pendingVersion"] = None
                    _clear_pending_fields(ledger)
                    ledger["state"] = "stopped"
                    ledger["fail"] = None
                    ledger["progress"] = None
                    _unmark_run_waiting(app, run_id)
                _write_ledger(app, ledger)
                _stop_event(app, run_id).set()
                desk_job_id = ledger.get("deskJobId")
            if desk_job_id and is_active:
                try:
                    jobs.stop_job(app, desk_job_id)
                except jobs.JobError:
                    pass
            payload = _build_show_payload(app, project_id, ledger)
            return 200, {"ok": True, "data": payload}

        return _failure(404, "route_not_found", "接口不存在")
    except SpeechError as exc:
        return _failure(exc.status, exc.code, exc.message)
    except DeskError as exc:
        return _failure(exc.status, exc.code, str(exc))
    except speech_job.SpeechJobError as exc:
        if exc.code == "duration_unreadable":
            return _failure(422, "duration_unreadable", _fail_reason_for("duration_unreadable", take_no=exc.take_no)[0])
        return _failure(503 if exc.code == "receipt_unreadable" else 422, exc.code, _fail_reason_for(exc.code)[0])


_handle.quote = _quote_start  # type: ignore[attr-defined]


def _optional_speech_open():
    name = "studio.speech_open"
    parts = name.split(".")
    if any(find_spec(".".join(parts[:idx])) is None for idx in range(1, len(parts) + 1)):
        return ()
    provider = getattr(import_module(name), "script_bindings", None)
    if provider is None:
        return ()
    return tuple(provider())


def script_bindings():
    text = {"type": "string"}
    nonempty = {"type": "string", "minLength": 1}
    version = {"type": "integer", "minimum": 1}
    common_props = {"key": text, "revision": {"type": ["integer", "string"]}}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    success = {"type": "object", "required": ["ok", "data"],
               "properties": {"ok": {"const": True}, "data": {"type": "object"}}}
    responses = {
        "200": success,
        **{code: failure for code in ("400", "403", "404", "409", "422", "428", "500", "503")},
    }
    take_item = {
        "oneOf": [
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["assetId", "version"],
                "properties": {"assetId": nonempty, "version": version},
            },
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["name"],
                "properties": {"name": nonempty},
            },
        ]
    }
    cut_item = {
        "type": "object",
        "additionalProperties": False,
        "required": ["id", "do"],
        "properties": {"id": nonempty, "do": {"enum": ["first", "cut", "keep", "longer"]}},
    }

    show_spec: dict[str, Any] = {
        "op": "speech.show",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "readOnly": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {"projectId": nonempty, **common_props},
        },
        "responses": responses,
    }
    if (STATIC_ROOT / "pages" / "relay-first.js").is_file():
        show_spec["slots"] = [{"screen": "relay", "name": "listen", "module": "relay-first"}]

    start_spec: dict[str, Any] = {
        "op": "speech.start",
        "command": "speech draft",
        "authorization": "agent",
        "cost": True,
        "stoppable": True,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {
                "projectId": nonempty,
                "takes": {"type": "array", "items": take_item},
                "runId": nonempty,
                "ackDoubleCharge": {"type": "boolean"},
                **common_props,
            },
        },
        "responses": responses,
    }

    cuts_spec: dict[str, Any] = {
        "op": "speech.cuts",
        "authorization": "browser",
        "cost": False,
        "stoppable": True,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "runId", "version", "items"],
            "properties": {
                "projectId": nonempty,
                "runId": nonempty,
                "version": version,
                "items": {"type": "array", "minItems": 1, "items": cut_item},
                **common_props,
            },
        },
        "responses": responses,
    }

    recut_spec: dict[str, Any] = {
        "op": "speech.recut",
        "authorization": "browser",
        "cost": False,
        "stoppable": True,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "runId"],
            "properties": {
                "projectId": nonempty,
                "runId": nonempty,
                **common_props,
            },
        },
        "responses": responses,
    }

    stop_spec: dict[str, Any] = {
        "op": "speech.stop",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "runId"],
            "properties": {
                "projectId": nonempty,
                "runId": nonempty,
                **common_props,
            },
        },
        "responses": responses,
    }

    return [
        (show_spec, _handle),
        (start_spec, _handle),
        (cuts_spec, _handle),
        (recut_spec, _handle),
        (stop_spec, _handle),
        *_optional_speech_open(),
    ]

"""Single boundary for talking to Planning Desk (mediapilot CLI) over subprocesses."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import logging
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any, Mapping, Sequence, TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication
    from PIL.Image import Image as PILImage

from studio.script_sheet.constants import (
    DESK_WHOAMI_COMMAND,
    DESK_WHOAMI_TIMEOUT_SECONDS,
    FOOTAGE_AUTH_DENIED_CODES,
    FOOTAGE_CAPABILITY,
    FOOTAGE_DEFAULTS_BOOL_KEYS,
    FOOTAGE_DEFAULTS_CAPABILITY,
    FOOTAGE_DEFAULTS_COMMAND,
    FOOTAGE_DEFAULTS_KEYS,
    FOOTAGE_DEFAULTS_TIMEOUT_SECONDS,
    FOOTAGE_LINK_CACHE_TTL_SECONDS,
    FOOTAGE_LINK_LONG_TTL_STATES,
    FOOTAGE_LINK_SHORT_TTL_SECONDS,
    FOOTAGE_LIST_TIMEOUT_SECONDS,
    FOOTAGE_NOT_FOUND_CODES,
    FOOTAGE_OFFLINE_CODES,
    FOOTAGE_PROCESSING_CODES,
    FOOTAGE_RECONCILE_COOLDOWN_SECONDS,
    FOOTAGE_REFUSED_CODES,
    FOOTAGE_SEND_RESULTS,
    FOOTAGE_SEND_TIMEOUT_SECONDS,
    FOOTAGE_SHOW_TIMEOUT_SECONDS,
    FOOTAGE_UNLINKED_CODES,
    FOOTAGE_UNSUPPORTED_CODES,
    FOOTAGE_VERSION_TIMEOUT_SECONDS,
    FOOTAGE_WITHDRAW_TIMEOUT_SECONDS,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 策划台命令和字段表（按实测命令行协议对齐）
# ---------------------------------------------------------------------------
CLI_CONTRACT: dict[str, Any] = {
    "source": "mediapilot CLI real wire contract",
    "commands": {
        "accounts_list": ("accounts", "list"),
        "show": ("works", "show"),
        "patch": ("works", "draft"),
        "quote": ("works", "quote"),
        "revise": ("works", "draft"),
        "add_image_ref": ("works", "add"),
        "create": ("works", "new"),
        "handoff": ("handoff", "show"),
        "writeBackCreationShotFootage": ("handoff", "draft"),
        "footage_list": ("footage", "list"),
        "footage_send": ("footage", "send"),
        "footage_show": ("footage", "show"),
        "footage_withdraw": ("footage", "withdraw"),
        "footage_defaults": FOOTAGE_DEFAULTS_COMMAND,
        "whoami": DESK_WHOAMI_COMMAND,
    },
    # works draft --kind 取值
    "patch_kind": "patch",
    "revise_kind": "revise",
    "kind_flag": "--kind",
    "version_flag": "--version",
    "based_on_flag": "--based-on",
    "account_flag": "--account",
    # 正文一律只走标准输入，绝不进命令行参数或日志
    "input_stdin_flags": ("--input", "-"),
    # 读（works show <work> [--version N]）
    "show_fields": (
        "creativeRevision",
        "version",
        "copyText",
        "segments",
        "versions",
        "refs",
        "openUrl",
        "session.conversationTurns",
        "pendingCandidate",
        "nods",
    ),
    "edit_sources": ("planning_desk", "studio", "agent"),
    "nod_statuses": ("pending", "running", "done", "failed"),
    # 存几段字（works draft <work> --kind patch --based-on N）
    "patch_payload_fields": ("edits",),
    "patch_response_fields": ("creativeRevision", "version", "segments", "added", "unchanged"),
    "conflict_fields": ("conflicts", "current_segments", "current_version"),
    # 报价与改稿（works quote / works draft <work> --kind revise --based-on N）
    "studio_clicked_field": "studioUserClicked",
    "waiting_reason_to_state": {
        "ask_each_time": "ask",
        "daily_cap": "cap",
        "not_clicked": "ask",
        "agent": "ask",
    },
    # 图片参考限制（先在本机缩略，原图不上云）
    "allowed_image_mimes": ("image/jpeg", "image/png", "image/webp"),
    "image_max_edge": 800,
    "image_max_bytes": 256 * 1024,
    # 错误识别
    "foreign_error_codes": ("not_delivered_here", "foreign_work", "work_not_delivered"),
    "foreign_say_marker": "这篇没有交到这台电脑",
    "changed_error_code": "version_changed",
}

DEFAULT_TIMEOUT_SECONDS = 20.0
FOOTAGE_UNCERTAIN_CODES = frozenset({
    "result_unknown",
    "send_timeout_uncertain",
    "withdraw_timeout_uncertain",
})
_RETRY_AFTER_KEYS = (
    "retryAfter",
    "retry_after",
    "retryAfterSeconds",
    "retry_after_seconds",
)
_CANDIDATE_READBACK_FAILED_REPLY = "AI 改好了，正文暂时没读回来。候选留在策划台，打开就能看。"
_CREATE_TITLE_MAX_LEN = 200
_CREATE_TITLE_FALLBACK = "未命名稿子"
VALID_ASK_STATES = frozenset({"running", "ask", "cap", "done", "failed"})
VALID_EDIT_SOURCES = frozenset(CLI_CONTRACT["edit_sources"])
VALID_NOD_STATUSES = frozenset(CLI_CONTRACT["nod_statuses"])
ALLOWED_IMAGE_MIMES = frozenset(CLI_CONTRACT["allowed_image_mimes"])
_PIL_FORMAT_TO_MIME = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
}
_EXT_TO_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
_HEX32_RE = re.compile(r"^[0-9a-f]{32}$")
_TRIP_PUBLIC_REF_RE = re.compile(r"^ftg_[0-9a-f]{32}$")
_PUBLIC_SOURCE_ID_RE = re.compile(r"^ftg_[0-9a-f]{32}_[0-9a-f]{32}$")
_FOOTAGE_BINDING_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_FINGERPRINT_PREFIX_LEN = 32
_WRITEBACK_MAX_REF_LEN = 160
_WRITEBACK_ITEM_KEYS = frozenset({
    "planItemRef",
    "baseBindingId",
    "publicSourceId",
    "startMs",
    "endMs",
    "source",
})
_WRITEBACK_SIDE_KEYS = frozenset({
    "publicSourceId",
    "title",
    "startMs",
    "endMs",
    "thumbUrl",
    "decidedBy",
    "decidedOn",
    "updatedAt",
})
_WRITEBACK_WEB_OPTIONAL_KEYS = frozenset({"footageBindingId"})
_WRITEBACK_DECIDED_BY = frozenset({"ai", "person"})
_WRITEBACK_DECIDED_ON = frozenset({"web", "desk"})
_MISSING_PUBLIC_SOURCE_ID_SAY = "还没拿到这段素材的编号"
_CMDS = CLI_CONTRACT["commands"]


class DeskPortError(RuntimeError):
    """Base error raised by DeskPort."""

    def __init__(
        self,
        say: str,
        *,
        code: str = "desk_error",
        retry: str | None = None,
        exit_code: int | None = None,
        data: JsonRecord | None = None,
        next_steps: list[JsonRecord] | None = None,
    ) -> None:
        super().__init__(say)
        self.code = code
        self.say = say
        self.retry = retry
        self.exit_code = exit_code
        self.data = data
        self.next_steps = list(next_steps) if next_steps is not None else []


class DeskAway(DeskPortError):
    """Planning Desk CLI is not installed, timed out, or asked to retry later."""


class DeskDenied(DeskPortError):
    """Planning Desk rejected authentication or grant (exit code 3)."""


class DeskForeign(DeskPortError):
    """The work was not delivered to this computer."""


class DeskChanged(DeskPortError):
    """The work changed on Planning Desk (version_changed)."""

    def __init__(
        self,
        say: str,
        *,
        code: str = "version_changed",
        retry: str | None = "reread",
        exit_code: int | None = None,
        data: JsonRecord | None = None,
        next_steps: list[JsonRecord] | None = None,
        conflicts: list[dict[str, str | None]] | None = None,
        current_segments: list[dict[str, str]] | None = None,
        current_version: int | None = None,
    ) -> None:
        super().__init__(say, code=code, retry=retry, exit_code=exit_code, data=data, next_steps=next_steps)
        self.conflicts = list(conflicts) if conflicts is not None else []
        self.current_segments = current_segments
        self.current_version = current_version


class DeskUnreadable(DeskPortError):
    """Planning Desk returned malformed JSON or invalid/missing required fields."""


class DeskUnsupported(DeskPortError):
    """Planning Desk CLI is missing, too old, or does not support the requested capability."""


class DeskRefused(DeskPortError):
    """Planning Desk explicitly refused the footage request with a user-facing Chinese reason."""


class DeskNotFound(DeskPortError):
    """Requested footage trip does not exist or has already been withdrawn on Planning Desk."""


class DeskFailed(DeskPortError):
    """Planning Desk returned a definite failure envelope (operation did not take effect)."""


_footage_cache_lock = threading.Lock()
_capability_cache: dict[tuple[Any, ...], tuple[str, frozenset[str] | None, str | None]] = {}
_link_state_cache: dict[tuple[Any, ...], tuple[str, float]] = {}
_inflight_footage_ops: dict[tuple[str, str], str] = {}
_inflight_footage_events: dict[tuple[str, str], threading.Event] = {}
_withdraw_preempted: set[tuple[str, str]] = set()
_reconcile_cooldown: dict[tuple[str, str], float] = {}


def clear_footage_caches() -> None:
    """Clear process-level capability, link-state, and reconcile cooldown caches (used in tests)."""
    with _footage_cache_lock:
        _capability_cache.clear()
        _link_state_cache.clear()
        _reconcile_cooldown.clear()
        _withdraw_preempted.clear()


def _trip_runtime_key(state_dir: Path | str, trip_id: str) -> tuple[str, str]:
    return (str(Path(state_dir).expanduser().resolve()), str(trip_id))


def try_begin_footage_op(state_dir: Path | str, trip_id: str, op: str) -> str | None:
    """Register an in-flight send/deliver/withdraw for one trip. Returns the active op if already running."""
    key = _trip_runtime_key(state_dir, trip_id)
    with _footage_cache_lock:
        active = _inflight_footage_ops.get(key)
        if active is not None:
            return active
        if op == "deliver" and key in _withdraw_preempted:
            return "withdraw"
        _inflight_footage_ops[key] = op
        _inflight_footage_events[key] = threading.Event()
        return None


def end_footage_op(state_dir: Path | str, trip_id: str) -> None:
    key = _trip_runtime_key(state_dir, trip_id)
    with _footage_cache_lock:
        _inflight_footage_ops.pop(key, None)
        ev = _inflight_footage_events.pop(key, None)
    if ev is not None:
        ev.set()


def active_footage_op(state_dir: Path | str, trip_id: str) -> str | None:
    key = _trip_runtime_key(state_dir, trip_id)
    with _footage_cache_lock:
        return _inflight_footage_ops.get(key)


def request_withdraw_preempt(state_dir: Path | str, trip_id: str) -> tuple[str | None, threading.Event | None]:
    """Signal an in-flight background delivery to yield to user withdraw.

    Returns ``("deliver", done_event)`` when a background delivery is active so the
    caller can wait for it to stop before running withdraw, or ``(active_op, None)``
    otherwise (preserving 409 rejection while interactive ``send_trip`` is active).
    """
    key = _trip_runtime_key(state_dir, trip_id)
    with _footage_cache_lock:
        active = _inflight_footage_ops.get(key)
        if active == "deliver":
            _withdraw_preempted.add(key)
            return active, _inflight_footage_events.get(key)
        return active, None


def is_withdraw_preempted(state_dir: Path | str, trip_id: str) -> bool:
    key = _trip_runtime_key(state_dir, trip_id)
    with _footage_cache_lock:
        return key in _withdraw_preempted


def clear_withdraw_preempt(state_dir: Path | str, trip_id: str) -> None:
    key = _trip_runtime_key(state_dir, trip_id)
    with _footage_cache_lock:
        _withdraw_preempted.discard(key)


def reconcile_in_cooldown(state_dir: Path | str, trip_id: str) -> bool:
    key = _trip_runtime_key(state_dir, trip_id)
    with _footage_cache_lock:
        ts = _reconcile_cooldown.get(key)
    return ts is not None and (time.monotonic() - ts) < FOOTAGE_RECONCILE_COOLDOWN_SECONDS


def mark_reconcile_cooldown(state_dir: Path | str, trip_id: str) -> None:
    key = _trip_runtime_key(state_dir, trip_id)
    with _footage_cache_lock:
        _reconcile_cooldown[key] = time.monotonic()


def clear_reconcile_cooldown(state_dir: Path | str, trip_id: str) -> None:
    key = _trip_runtime_key(state_dir, trip_id)
    with _footage_cache_lock:
        _reconcile_cooldown.pop(key, None)


def _stat_sig(path_str: str | None) -> tuple[str, int, int] | None:
    if not path_str:
        return None
    try:
        p = Path(path_str)
        st = p.stat()
        return (str(p.resolve()), st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _command_signature(command: Sequence[str]) -> tuple[JsonValue, ...]:
    cmd_tuple = tuple(command)
    if not cmd_tuple:
        return (cmd_tuple, None, None)
    exe = cmd_tuple[0]
    exe_path = exe if (os.path.sep in exe or (os.path.altsep and os.path.altsep in exe)) else shutil.which(exe)
    exe_sig = _stat_sig(exe_path)
    target_sig: tuple[str, int, int] | None = None
    if len(cmd_tuple) >= 3 and cmd_tuple[1] == "-m":
        if exe_path and _stat_sig(sys.executable) == exe_sig:
            try:
                spec = importlib.util.find_spec(cmd_tuple[2])
            except (ImportError, ValueError):
                spec = None
            target_sig = _stat_sig(spec.origin) if spec and spec.origin else None
    elif len(cmd_tuple) >= 2 and not cmd_tuple[1].startswith("-"):
        target_sig = _stat_sig(cmd_tuple[1])
    return (cmd_tuple, exe_sig, target_sig)


def _unsupported_stderr(returncode: int, stdout: str, stderr: str) -> bool:
    if returncode == 0 or stdout.strip():
        return False
    low = stderr.lower()
    return any(
        marker in low
        for marker in (
            "unrecognized arguments",
            "invalid choice",
            "unknown command",
            "unknown subcommand",
            "no such command",
            "unknown option",
            "no such option",
            "unknown flag",
        )
    )


def _normalize_service_origin(raw: JsonValue) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    parsed = urlsplit(text)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    return text.rstrip("/")


def _extract_service_origin(data: Mapping[str, JsonValue]) -> str | None:
    for key in ("service", "origin", "service_origin", "serviceOrigin", "web_base", "webBase", "api_base", "apiBase", "base_url", "baseUrl", "server", "endpoint"):
        origin = _normalize_service_origin(data.get(key))
        if origin is not None:
            return origin
    return None


def validate_footage_defaults(raw: JsonValue) -> JsonRecord:
    """Strictly validate the 5-key footage defaults object."""
    if not isinstance(raw, dict):
        raise DeskUnreadable("策划台返回的默认设置不是对象", code="invalid_defaults")
    if set(raw.keys()) != FOOTAGE_DEFAULTS_KEYS:
        raise DeskUnreadable("策划台返回的默认设置字段不完整或有多余项", code="invalid_defaults")
    out: dict[str, Any] = {}
    for key in FOOTAGE_DEFAULTS_BOOL_KEYS:
        value = raw[key]
        if type(value) is not bool:
            raise DeskUnreadable(f"策划台返回的 {key} 不是布尔值", code="invalid_defaults")
        out[key] = value
    raw_words = raw["skipWords"]
    if not isinstance(raw_words, list):
        raise DeskUnreadable("策划台返回的 skipWords 不是列表", code="invalid_defaults")
    words: list[str] = []
    seen: set[str] = set()
    for item in raw_words:
        if type(item) is not str:
            raise DeskUnreadable("策划台返回的 skipWords 包含非字符串项", code="invalid_defaults")
        cleaned = item.strip()
        if not cleaned or cleaned != item or item in seen:
            raise DeskUnreadable("策划台返回的 skipWords 包含空词、多余空白或重复项", code="invalid_defaults")
        seen.add(item)
        words.append(item)
    out["skipWords"] = words
    return out


def _validate_whoami(raw: JsonValue) -> dict[str, str | None]:
    if not isinstance(raw, dict):
        raise DeskUnreadable("策划台返回的登录身份不是对象", code="invalid_whoami")
    user_id = raw.get("user_id")
    tenant_id = raw.get("tenant_id")
    if type(user_id) is not str or not user_id.strip():
        raise DeskUnreadable("策划台返回的登录身份缺少有效账号标识", code="invalid_whoami")
    if type(tenant_id) is not str or not tenant_id.strip():
        raise DeskUnreadable("策划台返回的登录身份缺少有效空间标识", code="invalid_whoami")
    return {
        "userId": user_id.strip(),
        "tenantId": tenant_id.strip(),
        "service": _extract_service_origin(raw),
    }


def _validate_nonneg_int(value: JsonValue, *, field: str) -> int:
    if type(value) is not int or value < 0:
        raise DeskUnreadable(f"策划台返回的 {field} 不合法", code=f"invalid_{field}")
    return value


def _validate_count_or_list(value: JsonValue, *, field: str) -> int | list[JsonValue]:
    if value is None:
        return 0
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, list):
        return list(value)
    raise DeskUnreadable(f"策划台返回的 {field} 不合法", code=f"invalid_{field}")


def canonical_footage_json(payload: Mapping[str, JsonValue]) -> bytes:
    """Return canonical UTF-8 JSON bytes for a footage send payload (used for sizing & digesting)."""
    return json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def footage_payload_digest(payload: Mapping[str, JsonValue]) -> str:
    """Return the SHA-256 hex digest covering the complete ordered payload including thumbnails."""
    return hashlib.sha256(canonical_footage_json(payload)).hexdigest()


def footage_text_shape_digest(obj: Mapping[str, JsonValue]) -> str:
    """Return a SHA-256 hex digest over tripId, title, clips, and text line digests (legacy text-only match)."""
    norm_clips: list[dict[str, Any]] = []
    for c in obj.get("clips") or []:
        if not isinstance(c, Mapping):
            continue
        lines = sorted(
            [
                [str(line.get("lineId") or ""), str(line.get("contentDigest") or "")]
                for line in (c.get("lines") or [])
                if isinstance(line, Mapping)
            ]
        )
        norm_clips.append({
            "fingerprint": str(c.get("fingerprint") or "").lower(),
            "displayName": str(c.get("displayName") or ""),
            "people": c.get("people") or None,
            "lines": lines,
        })
    norm_clips.sort(key=lambda item: (item["fingerprint"], item["displayName"], item["people"] or ""))
    canonical = json.dumps(
        {
            "tripId": str(obj.get("tripId") or ""),
            "title": str(obj.get("title") or ""),
            "clips": norm_clips,
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _validate_footage_receipt(raw: JsonValue, *, expected_trip_id: str | None = None) -> JsonRecord:
    if not isinstance(raw, dict):
        raise DeskUnreadable("策划台返回的回执不是对象", code="invalid_receipt")
    trip_id = _validate_nonempty_str(raw.get("tripId"), field="receipt.tripId")
    if expected_trip_id and trip_id != expected_trip_id:
        raise DeskUnreadable("策划台返回的趟号和发送的不一致", code="mismatched_trip_id")
    result = _validate_nonempty_str(raw.get("result"), field="receipt.result")
    if result not in FOOTAGE_SEND_RESULTS:
        raise DeskUnreadable("策划台返回的回执结果不合法", code="invalid_receipt_result")
    out: dict[str, Any] = {
        "tripId": trip_id,
        "result": result,
        "revision": _validate_nonneg_int(raw.get("revision"), field="receipt.revision"),
        "clipCount": _validate_nonneg_int(raw.get("clipCount"), field="receipt.clipCount"),
        "lineCount": _validate_nonneg_int(raw.get("lineCount"), field="receipt.lineCount"),
        "retiredClips": _validate_count_or_list(raw.get("retiredClips"), field="receipt.retiredClips"),
        "arrivedRetired": _validate_count_or_list(raw.get("arrivedRetired"), field="receipt.arrivedRetired"),
        "receivedAt": _validate_nonempty_str(raw.get("receivedAt"), field="receipt.receivedAt"),
    }
    if "payloadDigest" in raw and raw["payloadDigest"] is not None:
        out["payloadDigest"] = _validate_nonempty_str(raw["payloadDigest"], field="receipt.payloadDigest").lower()
    return out


def _validate_footage_show(data: JsonRecord, *, expected_trip_id: str) -> JsonRecord:
    trip_id = _validate_nonempty_str(data.get("tripId"), field="tripId")
    if trip_id != expected_trip_id:
        raise DeskUnreadable("策划台返回的趟号不一致", code="mismatched_trip_id")
    title = data.get("title")
    if not isinstance(title, str):
        raise DeskUnreadable("策划台返回的标题不合法", code="invalid_title")
    raw_clips = data.get("clips")
    if not isinstance(raw_clips, list):
        raise DeskUnreadable("策划台返回的视频列表不合法", code="invalid_clips")
    trip_public_ref: str | None = None
    if "publicRef" in data and data["publicRef"] is not None:
        raw_pub_ref = _validate_nonempty_str(data["publicRef"], field="publicRef")
        if _TRIP_PUBLIC_REF_RE.fullmatch(raw_pub_ref) is None:
            raise DeskUnreadable("策划台返回的趟次公开编号不合法", code="invalid_public_ref")
        trip_public_ref = raw_pub_ref
    clips: list[dict[str, Any]] = []
    total_lines = 0
    for item in raw_clips:
        if not isinstance(item, dict):
            raise DeskUnreadable("策划台返回的视频条目不合法", code="invalid_clips")
        fp = _validate_nonempty_str(item.get("fingerprint"), field="clips[].fingerprint").lower()
        display_name = item.get("displayName")
        if not isinstance(display_name, str):
            raise DeskUnreadable("策划台返回的视频名称不合法", code="invalid_display_name")
        people = _validate_optional_str(item.get("people"), field="clips[].people")
        raw_lines = item.get("lines")
        if not isinstance(raw_lines, list):
            raise DeskUnreadable("策划台返回的文字行不合法", code="invalid_lines")
        lines: list[dict[str, Any]] = []
        for line in raw_lines:
            if not isinstance(line, dict):
                raise DeskUnreadable("策划台返回的文字行条目不合法", code="invalid_lines")
            line_id = _validate_nonempty_str(line.get("lineId"), field="lines[].lineId")
            digest = _validate_nonempty_str(line.get("contentDigest"), field="lines[].contentDigest")
            raw_start = line.get("startMs")
            start_ms = _validate_nonneg_int(raw_start, field="lines[].startMs") if raw_start is not None else None
            raw_end = line.get("endMs")
            end_ms = _validate_nonneg_int(raw_end, field="lines[].endMs") if raw_end is not None else None
            if start_ms is not None and end_ms is not None and end_ms <= start_ms:
                raise DeskUnreadable("策划台返回的段起止时间不合法", code="invalid_lines")
            raw_best = line.get("bestMs")
            best_ms = _validate_nonneg_int(raw_best, field="lines[].bestMs") if raw_best is not None else None
            line_out: dict[str, Any] = {
                "lineId": line_id,
                "contentDigest": digest,
                "kind": _validate_optional_str(line.get("kind"), field="lines[].kind"),
                "startMs": start_ms,
                "endMs": end_ms,
                "shot": _validate_optional_str(line.get("shot"), field="lines[].shot"),
                "bestMs": best_ms,
                "text": _validate_optional_str(line.get("text"), field="lines[].text"),
            }
            if "thumbJpegBase64" in line and line["thumbJpegBase64"] is not None:
                if not isinstance(line["thumbJpegBase64"], str):
                    raise DeskUnreadable("策划台返回的小图数据不合法", code="invalid_lines")
                line_out["thumbJpegBase64"] = line["thumbJpegBase64"]
            if "thumbDigest" in line and line["thumbDigest"] is not None:
                line_out["thumbDigest"] = _validate_nonempty_str(
                    line["thumbDigest"], field="lines[].thumbDigest"
                ).lower()
            if "thumbUrl" in line:
                line_out["thumbUrl"] = _validate_optional_str(line.get("thumbUrl"), field="lines[].thumbUrl")
            if "hasThumb" in line and line["hasThumb"] is not None:
                if type(line["hasThumb"]) is not bool:
                    raise DeskUnreadable("策划台返回的小图标记不合法", code="invalid_lines")
                line_out["hasThumb"] = line["hasThumb"]
            lines.append(line_out)
            total_lines += 1
        clip_out: dict[str, Any] = {
            "fingerprint": fp,
            "displayName": display_name,
            "people": people,
            "lines": lines,
        }
        pub_source_id: str | None = None
        if "publicSourceId" in item and item["publicSourceId"] is not None:
            raw_psid = _validate_nonempty_str(item["publicSourceId"], field="clips[].publicSourceId")
            if _PUBLIC_SOURCE_ID_RE.fullmatch(raw_psid) is None:
                raise DeskUnreadable("策划台返回的素材公开编号不合法", code="invalid_public_source_id")
            if trip_public_ref is not None and not raw_psid.startswith(f"{trip_public_ref}_"):
                raise DeskUnreadable("策划台返回的素材公开编号与趟次不一致", code="mismatched_public_source_id")
            if len(fp) >= _FINGERPRINT_PREFIX_LEN and not raw_psid.endswith(f"_{fp[:_FINGERPRINT_PREFIX_LEN]}"):
                raise DeskUnreadable("策划台返回的素材公开编号与指纹不一致", code="mismatched_public_source_id")
            pub_source_id = raw_psid
        elif (
            trip_public_ref is not None
            and len(fp) >= _FINGERPRINT_PREFIX_LEN
            and _HEX32_RE.fullmatch(fp[:_FINGERPRINT_PREFIX_LEN]) is not None
        ):
            pub_source_id = f"{trip_public_ref}_{fp[:_FINGERPRINT_PREFIX_LEN]}"
        if pub_source_id is not None:
            clip_out["publicSourceId"] = pub_source_id
        if "live" in item and item["live"] is not None:
            if type(item["live"]) is not bool:
                raise DeskUnreadable("策划台返回的素材状态不合法", code="invalid_clips")
            clip_out["live"] = item["live"]
        clips.append(clip_out)

    top_digest: str | None = None
    if "payloadDigest" in data and data["payloadDigest"] is not None:
        top_digest = _validate_nonempty_str(data["payloadDigest"], field="payloadDigest").lower()

    raw_receipt = data.get("receipt")
    if isinstance(raw_receipt, dict):
        receipt = _validate_footage_receipt(raw_receipt, expected_trip_id=expected_trip_id)
        revision = receipt["revision"]
        received_at = receipt["receivedAt"]
        if top_digest is None and isinstance(receipt.get("payloadDigest"), str):
            top_digest = receipt["payloadDigest"]
    else:
        if "revision" not in data:
            raise DeskUnreadable("策划台返回的修订号缺失", code="missing_revision")
        revision = _validate_nonneg_int(data.get("revision"), field="revision")
        received_at = _validate_nonempty_str(
            data.get("receivedAt") or data.get("updatedAt") or data.get("at"),
            field="receivedAt",
        )
        receipt = {
            "tripId": trip_id,
            "result": "replaced",
            "revision": revision,
            "clipCount": len(clips),
            "lineCount": total_lines,
            "retiredClips": 0,
            "arrivedRetired": 0,
            "receivedAt": received_at,
        }
        if top_digest is not None:
            receipt["payloadDigest"] = top_digest
    out_show: dict[str, Any] = {
        "tripId": trip_id,
        "title": title,
        "clips": clips,
        "revision": revision,
        "receivedAt": received_at,
        "receipt": receipt,
    }
    if top_digest is not None:
        out_show["payloadDigest"] = top_digest
    if trip_public_ref is not None:
        out_show["publicRef"] = trip_public_ref
    return out_show


def _line_thumb_sha256(b64: str) -> str | None:
    if not isinstance(b64, str) or not b64:
        return None
    try:
        raw = base64.b64decode(b64, validate=True)
    except ValueError:
        return None
    return hashlib.sha256(raw).hexdigest()


def _footage_matches_payload(shown: Mapping[str, JsonValue], payload: Mapping[str, JsonValue]) -> bool:
    if shown.get("tripId") != payload.get("tripId"):
        return False
    shown_digest = shown.get("payloadDigest")
    if not isinstance(shown_digest, str) or not shown_digest:
        receipt = shown.get("receipt")
        if isinstance(receipt, Mapping) and isinstance(receipt.get("payloadDigest"), str):
            shown_digest = receipt["payloadDigest"]
    if isinstance(shown_digest, str) and shown_digest:
        return shown_digest.lower() == footage_payload_digest(payload)

    if shown.get("title") != payload.get("title"):
        return False
    shown_clips = shown.get("clips")
    sent_clips = payload.get("clips")
    if not isinstance(shown_clips, list) or not isinstance(sent_clips, list):
        return False
    if len(shown_clips) != len(sent_clips):
        return False

    payload_has_thumbs = any(
        isinstance(line.get("thumbJpegBase64"), str) and bool(line["thumbJpegBase64"])
        for c in sent_clips
        if isinstance(c, Mapping)
        for line in (c.get("lines") or [])
        if isinstance(line, Mapping)
    )
    shown_has_b64 = any(
        "thumbJpegBase64" in line
        for c in shown_clips
        if isinstance(c, Mapping)
        for line in (c.get("lines") or [])
        if isinstance(line, Mapping)
    )
    shown_has_thumb_digest = any(
        "thumbDigest" in line
        for c in shown_clips
        if isinstance(c, Mapping)
        for line in (c.get("lines") or [])
        if isinstance(line, Mapping)
    )
    if payload_has_thumbs and not shown_has_b64 and not shown_has_thumb_digest:
        return False

    def _norm(clips: Sequence[Mapping[str, JsonValue]], *, is_shown: bool) -> list[tuple[JsonValue, ...]]:
        out: list[tuple[Any, ...]] = []
        for c in clips:
            people = c.get("people") or None
            line_items: list[tuple[Any, ...]] = []
            for line in (c.get("lines") or []):
                base_pair: tuple[Any, ...] = (
                    str(line.get("lineId") or ""),
                    str(line.get("contentDigest") or ""),
                )
                if payload_has_thumbs or shown_has_b64 or shown_has_thumb_digest:
                    if shown_has_b64:
                        thumb_token: Any = line.get("thumbJpegBase64") or None
                    else:
                        thumb_token = (
                            (line.get("thumbDigest") or None)
                            if is_shown
                            else _line_thumb_sha256(line.get("thumbJpegBase64"))
                        )
                    base_pair = (*base_pair, thumb_token)
                line_items.append(base_pair)
            line_items.sort()
            out.append((str(c.get("fingerprint") or "").lower(), str(c.get("displayName") or ""), people, tuple(line_items)))
        out.sort()
        return out

    return _norm(shown_clips, is_shown=True) == _norm(sent_clips, is_shown=False)


def _default_command() -> list[str]:
    return [sys.executable, "-m", "mediapilot.cli"]


def _normalize_command(raw: JsonValue) -> list[str]:
    if raw is None:
        return _default_command()
    if isinstance(raw, (list, tuple)):
        parts = [str(item) for item in raw if str(item)]
        return parts if parts else _default_command()
    if isinstance(raw, (str, Path)):
        text = str(raw).strip()
        return [text] if text else _default_command()
    raise TypeError("planning_command must be a sequence of strings, a path, or None")


def _parse_json_strict(text: str) -> JsonValue:
    def _reject_constant(token: str) -> JsonValue:
        raise ValueError(f"invalid JSON constant: {token}")

    return json.loads(text, parse_constant=_reject_constant)


def _validate_version(value: JsonValue, *, field: str = "version") -> int:
    if type(value) is int:
        if value >= 0:
            return value
        raise DeskUnreadable(f"策划台返回的 {field} 不合法", code="invalid_version")
    if type(value) is str and value and value.isascii() and value.isdigit():
        if len(value) == 1 or value[0] != "0":
            try:
                return int(value)
            except ValueError:
                pass
    raise DeskUnreadable(f"策划台返回的 {field} 不合法", code="invalid_version")


def _validate_optional_version(value: JsonValue, *, field: str = "finalVersion") -> int | None:
    if value is None:
        return None
    return _validate_version(value, field=field)


def _body_version(data: Mapping[str, JsonValue], *, field: str = "version") -> int:
    """Read document body revision from ``creativeRevision`` first, falling back to ``version``."""
    raw = data.get("creativeRevision")
    if raw is None:
        raw = data.get("version")
    return _validate_version(raw, field=field)


def _extract_candidate_revision(candidate: JsonValue) -> int | None:
    if not isinstance(candidate, Mapping):
        return None
    raw = candidate.get("candidateRevision")
    if raw is None:
        return None
    return _validate_version(raw, field="candidate.candidateRevision")


def _sanitize_create_title(title: JsonValue) -> str:
    raw = "" if title is None else str(title)
    cleaned = "".join(
        " " if (ch in ("\r", "\n") or unicodedata.category(ch) in {"Cc", "Zl", "Zp"}) else ch
        for ch in raw
    ).strip()
    return cleaned[:_CREATE_TITLE_MAX_LEN].rstrip() or _CREATE_TITLE_FALLBACK


def _build_revise_instruction(
    segments: Sequence[Mapping[str, str]],
    targets: Sequence[str],
    say: str,
) -> str:
    if not targets:
        return str(say)
    seg_by_id = {seg["id"]: (idx, seg["text"]) for idx, seg in enumerate(segments, start=1)}
    target_lines: list[str] = []
    for tid in targets:
        entry = seg_by_id.get(tid)
        if entry is None:
            raise DeskRefused("要改的段落不在这版稿子里，请先重新读取后再改。", code="target_not_found")
        pos, text = entry
        preview = " ".join(text.split())[:30]
        target_lines.append(f"第{pos}段（开头：「{preview}」）")
    return (
        f"只改以下段落：{'、'.join(target_lines)}。"
        f"其余段落一字不动，保持总段数不变（共{len(segments)}段）。\n"
        f"修改要求：{say}"
    )


def _validate_nonempty_str(value: JsonValue, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DeskUnreadable(f"策划台返回的 {field} 为空或不合法", code=f"invalid_{field}")
    return value


def _validate_optional_str(value: JsonValue, *, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise DeskUnreadable(f"策划台返回的 {field} 不是文字", code=f"invalid_{field}")
    return value


def _validate_money(value: JsonValue, *, field: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise DeskUnreadable(f"策划台返回的 {field} 为空", code=f"invalid_{field}")
        return stripped
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(value):
            raise DeskUnreadable(f"策划台返回的 {field} 不是有效数字", code=f"invalid_{field}")
        return str(value)
    raise DeskUnreadable(f"策划台返回的 {field} 不合法", code=f"invalid_{field}")


def _validate_segments(raw: JsonValue) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        raise DeskUnreadable("策划台返回的段列表不合法", code="invalid_segments")
    seen: set[str] = set()
    result: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise DeskUnreadable("策划台返回的段内容不是对象", code="invalid_segments")
        seg_id = item.get("id")
        text = item.get("text")
        if not isinstance(seg_id, str) or not seg_id.strip():
            raise DeskUnreadable("策划台返回的段编号为空", code="empty_segment_id")
        if seg_id in seen:
            raise DeskUnreadable("策划台返回的段编号重复", code="duplicate_segment_id")
        if not isinstance(text, str):
            raise DeskUnreadable("策划台返回的段文字不合法", code="invalid_segment_text")
        seen.add(seg_id)
        result.append({"id": seg_id, "text": text})
    return result


def _validate_added(raw: JsonValue, *, edit_count: int) -> list[JsonRecord]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise DeskUnreadable("策划台返回的 added 列表不合法", code="invalid_added")
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise DeskUnreadable("策划台返回的 added 条目不合法", code="invalid_added")
        idx = item.get("index")
        seg_id = item.get("id")
        if type(idx) is not int or idx < 0 or idx >= edit_count:
            raise DeskUnreadable("策划台返回的 added.index 不在本次 edits 范围内", code="invalid_added_index")
        if not isinstance(seg_id, str) or not seg_id.strip():
            raise DeskUnreadable("策划台返回的 added.id 为空", code="empty_segment_id")
        out.append({"index": idx, "id": seg_id})
    return out


def _validate_conflicts(raw: JsonValue) -> list[dict[str, str | None]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise DeskUnreadable("策划台返回的 conflicts 不合法", code="invalid_conflicts")
    conflicts: list[dict[str, str | None]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise DeskUnreadable("策划台返回的 conflict 条目不合法", code="invalid_conflicts")
        conflicts.append({
            "id": _validate_nonempty_str(item.get("id"), field="conflicts[].id"),
            "base_text": _validate_optional_str(item.get("base_text"), field="conflicts[].base_text"),
            "current_text": _validate_optional_str(item.get("current_text"), field="conflicts[].current_text"),
            "incoming_text": _validate_optional_str(item.get("incoming_text"), field="conflicts[].incoming_text"),
        })
    return conflicts


def _validate_versions(raw: JsonValue) -> tuple[list[JsonRecord], int | None]:
    if raw is None:
        return [], None
    if not isinstance(raw, list):
        raise DeskUnreadable("策划台返回的版本列表不合法", code="invalid_versions")
    result: list[dict[str, Any]] = []
    final_version: int | None = None
    for entry in raw:
        if not isinstance(entry, dict):
            raise DeskUnreadable("策划台返回的版本记录不合法", code="invalid_versions")
        ver = _validate_version(entry.get("version"), field="versions[].version")
        edit_source = _validate_optional_str(entry.get("editSource"), field="versions[].editSource")
        if edit_source is not None and edit_source not in VALID_EDIT_SOURCES:
            raise DeskUnreadable("策划台返回的 editSource 不合法", code="invalid_edit_source")
        is_final = entry.get("isFinal", False)
        if type(is_final) is not bool:
            raise DeskUnreadable("策划台返回的 isFinal 不是布尔值", code="invalid_is_final")
        if is_final and final_version is None:
            final_version = ver
        result.append({
            "version": ver,
            "at": _validate_optional_str(entry.get("at"), field="versions[].at"),
            "editSource": edit_source,
            "editSourceName": _validate_optional_str(entry.get("editSourceName"), field="versions[].editSourceName"),
            "what": _validate_optional_str(entry.get("what"), field="versions[].what"),
            "isFinal": is_final,
        })
    return result, final_version


def _validate_ref(raw: JsonValue, *, default_kind: str | None = None) -> dict[str, str | None]:
    if not isinstance(raw, dict):
        raise DeskUnreadable("策划台返回的参考不合法", code="invalid_ref")
    raw_id = raw.get("id") or raw.get("publicResourceId") or raw.get("publicSourceId")
    kind = _validate_optional_str(raw.get("kind"), field="ref.kind")
    if kind is None:
        kind = default_kind
    return {
        "id": _validate_nonempty_str(raw_id, field="ref.id"),
        "kind": kind,
        "title": _validate_optional_str(raw.get("title"), field="ref.title"),
        "note": _validate_optional_str(raw.get("note"), field="ref.note"),
        "url": _validate_optional_str(raw.get("url"), field="ref.url"),
    }


def _parse_show_ref_tolerant(raw: JsonValue) -> dict[str, str | None] | None:
    if not isinstance(raw, dict):
        return None
    ref_id: str | None = None
    for key in ("id", "publicResourceId", "publicSourceId"):
        cand = raw.get(key)
        if isinstance(cand, str) and cand.strip():
            ref_id = cand
            break
    if ref_id is None:
        return None
    kind = raw.get("kind") if isinstance(raw.get("kind"), str) else (
        raw.get("category") if isinstance(raw.get("category"), str) else None
    )
    title: str | None = None
    for key in ("title", "displayName", "fileName"):
        cand = raw.get(key)
        if isinstance(cand, str):
            title = cand
            break
    note = raw.get("note") if isinstance(raw.get("note"), str) else None
    url = raw.get("url") if isinstance(raw.get("url"), str) else None
    return {
        "id": ref_id,
        "kind": kind,
        "title": title,
        "note": note,
        "url": url,
    }


def _validate_refs(raw: JsonValue) -> tuple[list[dict[str, str | None]] | None, str | None]:
    """Return ``(refs, refsError)``. Never turn ``{"error": ...}`` into an empty list."""
    if raw is None:
        return [], None
    if isinstance(raw, dict):
        err = raw.get("error")
        if isinstance(err, str) and err.strip():
            return None, err.strip()
        raise DeskUnreadable("策划台返回的参考读不到且缺少说明", code="invalid_refs")
    if not isinstance(raw, list):
        raise DeskUnreadable("策划台返回的参考列表不合法", code="invalid_refs")
    out: list[dict[str, str | None]] = []
    for item in raw:
        parsed = _parse_show_ref_tolerant(item)
        if parsed is not None:
            out.append(parsed)
        else:
            logger.warning("忽略策划台返回的未识别参考条目")
    if raw and not out:
        return None, "参考暂时读不到"
    return out, None


def _validate_conversation_turns(data: JsonRecord) -> list[JsonRecord]:
    session = data.get("session")
    if session is None:
        return []
    if not isinstance(session, dict):
        raise DeskUnreadable("策划台返回的 session 不合法", code="invalid_session")
    turns = session.get("conversationTurns")
    if turns is None:
        return []
    if not isinstance(turns, list):
        raise DeskUnreadable("策划台返回的 conversationTurns 不合法", code="invalid_conversation_turns")
    out: list[dict[str, Any]] = []
    for item in turns:
        if not isinstance(item, dict):
            raise DeskUnreadable("策划台返回的对话轮次不合法", code="invalid_conversation_turns")
        out.append(dict(item))
    return out


def _validate_nods(raw: JsonValue) -> list[JsonRecord]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise DeskUnreadable("策划台返回的 nods 列表不合法", code="invalid_nods")
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise DeskUnreadable("策划台返回的 nod 条目不合法", code="invalid_nods")
        pending_id = _validate_nonempty_str(item.get("pending_id"), field="nods[].pending_id")
        status = item.get("status")
        if not isinstance(status, str) or status not in VALID_NOD_STATUSES:
            raise DeskUnreadable("策划台返回的 nod status 不合法", code="invalid_nod_status")
        out.append({
            "pending_id": pending_id,
            "status": status,
            "candidate": item.get("candidate"),
            "say": _validate_optional_str(item.get("say"), field="nods[].say"),
            "expires_at": _validate_optional_str(item.get("expires_at"), field="nods[].expires_at"),
        })
    return out


def _extract_candidate_items(candidate: JsonValue, raw_items: JsonValue) -> list[dict[str, str]]:
    """Return candidate segment items strictly as ``{id, text}`` (never trust model ``invented``)."""
    source = raw_items
    if source is None and isinstance(candidate, dict):
        source = candidate.get("items") or candidate.get("segments")
    if source is None:
        return []
    if not isinstance(source, list):
        raise DeskUnreadable("策划台返回的候选改法列表不合法", code="invalid_items")
    seen: set[str] = set()
    items: list[dict[str, str]] = []
    for item in source:
        if not isinstance(item, dict):
            raise DeskUnreadable("策划台返回的候选条目不合法", code="invalid_items")
        seg_id = item.get("id")
        text = item.get("text")
        if not isinstance(seg_id, str) or not seg_id.strip():
            raise DeskUnreadable("策划台返回的候选段编号为空", code="empty_segment_id")
        if seg_id in seen:
            raise DeskUnreadable("策划台返回的候选段编号重复", code="duplicate_segment_id")
        if not isinstance(text, str):
            raise DeskUnreadable("策划台返回的候选文字不合法", code="invalid_item_text")
        seen.add(seg_id)
        items.append({"id": seg_id, "text": text})
    return items


def _prepare_image_thumbnail(item: Mapping[str, JsonValue]) -> JsonRecord:
    """Validate, strip metadata, and re-encode image reference to <=800px and <=256KB."""
    from PIL import Image, ImageOps

    try:
        from pillow_heif import register_heif_opener
    except ImportError:
        pass
    else:
        register_heif_opener()

    max_edge = int(CLI_CONTRACT["image_max_edge"])
    max_bytes = int(CLI_CONTRACT["image_max_bytes"])

    raw_bytes: bytes | None = None
    hint_mime: str | None = item.get("mimeType") if isinstance(item.get("mimeType"), str) else None
    if isinstance(item.get("dataBytes"), (bytes, bytearray)):
        raw_bytes = bytes(item["dataBytes"])
    elif isinstance(item.get("dataBase64"), str) and item["dataBase64"].strip():
        raw_bytes = base64.b64decode(item["dataBase64"])
    elif isinstance(item.get("path") or item.get("imagePath"), (str, Path)):
        src_path = Path(item.get("path") or item["imagePath"])
        suffix = src_path.suffix.lower()
        if suffix not in {".heic", ".heif"}:
            hint_mime = hint_mime or _EXT_TO_MIME.get(suffix)
            if hint_mime is not None and hint_mime not in ALLOWED_IMAGE_MIMES:
                raise ValueError(f"不支持的图片格式: {hint_mime}")
        raw_bytes = src_path.read_bytes()
    else:
        raise ValueError("图片参考缺少 path 或 dataBytes/dataBase64")

    with Image.open(io.BytesIO(raw_bytes)) as opened:
        fmt = (opened.format or "").upper()
        if fmt in {"HEIF", "HEIC"}:
            mime = "image/jpeg"
        else:
            mime = _PIL_FORMAT_TO_MIME.get(fmt)
            if mime not in ALLOWED_IMAGE_MIMES:
                raise ValueError(f"不支持的图片格式: {opened.format}")
        img = ImageOps.exif_transpose(opened)
        if img.mode in {"P", "PA"}:
            img = img.convert("RGBA" if "transparency" in img.info else "RGB")
        if max(img.size) > max_edge:
            img.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        # Always copy pixels into a clean image and re-encode so EXIF/GPS/XMP are stripped.
        clean = Image.new(img.mode, img.size)
        clean.paste(img)
        out_bytes, out_mime, _out_w, _out_h = _encode_within_budget(clean, mime, max_edge, max_bytes)

    payload: dict[str, Any] = {
        "kind": "image",
        "mimeType": out_mime,
        "dataBase64": base64.b64encode(out_bytes).decode("ascii"),
    }
    title = item.get("title")
    if title is not None and title != "":
        payload["title"] = title
    note = item.get("note")
    if note is not None and note != "":
        payload["note"] = note
    return payload


def _encode_within_budget(img: PILImage, mime: str, max_edge: int, max_bytes: int) -> tuple[bytes, str, int, int]:
    from PIL import Image

    work = img.copy()
    pil_fmt = {v: k for k, v in _PIL_FORMAT_TO_MIME.items()}[mime]
    if pil_fmt == "JPEG" and work.mode not in {"RGB", "L"}:
        work = work.convert("RGB")

    # First try encoding in the original format.
    if pil_fmt == "PNG":
        buf = io.BytesIO()
        work.save(buf, format="PNG", optimize=True)
        if buf.tell() <= max_bytes:
            return buf.getvalue(), "image/png", work.size[0], work.size[1]
        # Fall back to JPEG if PNG exceeds 256 KB.
        work_rgb = work.convert("RGB")
        pil_fmt = "JPEG"
        mime = "image/jpeg"
        work = work_rgb

    for scale in (1.0, 0.85, 0.7, 0.55, 0.4):
        target = work if scale == 1.0 else work.resize(
            (max(1, int(work.size[0] * scale)), max(1, int(work.size[1] * scale))),
            Image.Resampling.LANCZOS,
        )
        for quality in (85, 72, 60, 48, 35):
            buf = io.BytesIO()
            save_kwargs: dict[str, Any] = {"format": pil_fmt, "quality": quality}
            if pil_fmt == "JPEG":
                save_kwargs["optimize"] = True
            target.save(buf, **save_kwargs)
            if buf.tell() <= max_bytes:
                return buf.getvalue(), mime, target.size[0], target.size[1]

    raise ValueError(f"图片缩到 {max_edge}px 后仍超过 {max_bytes} 字节")


def _missing_module_error(returncode: int, stdout: str, stderr: str) -> bool:
    if returncode != 0 and not stdout.strip():
        lower = stderr.lower()
        if "no module named" in lower and ("mediapilot" in lower or "mediapilot.cli" in lower):
            return True
    return False


def _terminate_process_group(proc: subprocess.Popen[str]) -> None:
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except ProcessLookupError:
        pass
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def _validate_writeback_side(
    raw: JsonValue,
    *,
    side: str,
    allow_binding_id: bool,
) -> JsonRecord:
    err_code = f"invalid_writeback_{side}"
    if not isinstance(raw, dict):
        raise DeskUnreadable("策划台返回的冲突详情不合法", code=err_code)
    keys = set(raw.keys())
    allowed = _WRITEBACK_SIDE_KEYS | _WRITEBACK_WEB_OPTIONAL_KEYS if allow_binding_id else _WRITEBACK_SIDE_KEYS
    if not _WRITEBACK_SIDE_KEYS.issubset(keys) or not keys.issubset(allowed):
        raise DeskUnreadable("策划台返回的冲突详情字段不完整或有多余字段", code=err_code)

    pub_source_id = raw["publicSourceId"]
    if pub_source_id is not None and (
        not isinstance(pub_source_id, str) or _PUBLIC_SOURCE_ID_RE.fullmatch(pub_source_id) is None
    ):
        raise DeskUnreadable("策划台返回的冲突素材编号不合法", code=err_code)

    title = raw["title"]
    if title is not None and not isinstance(title, str):
        raise DeskUnreadable("策划台返回的冲突素材标题不合法", code=err_code)

    start_ms = raw["startMs"]
    end_ms = raw["endMs"]
    if start_ms is not None and (type(start_ms) is not int or start_ms < 0):
        raise DeskUnreadable("策划台返回的冲突起止时间不合法", code=err_code)
    if end_ms is not None and (type(end_ms) is not int or end_ms <= 0):
        raise DeskUnreadable("策划台返回的冲突起止时间不合法", code=err_code)
    if (start_ms is None) != (end_ms is None):
        raise DeskUnreadable("策划台返回的冲突起止时间不完整", code=err_code)
    if start_ms is not None and end_ms is not None and end_ms <= start_ms:
        raise DeskUnreadable("策划台返回的冲突起止时间不合法", code=err_code)
    if (pub_source_id is None) != (start_ms is None):
        raise DeskUnreadable("策划台返回的冲突选段不完整", code=err_code)

    thumb_url = raw["thumbUrl"]
    if thumb_url is not None and (not isinstance(thumb_url, str) or not thumb_url.strip()):
        raise DeskUnreadable("策划台返回的冲突缩略图地址不合法", code=err_code)

    decided_by = raw["decidedBy"]
    if not isinstance(decided_by, str) or decided_by not in _WRITEBACK_DECIDED_BY:
        raise DeskUnreadable("策划台返回的冲突决定人不合法", code=err_code)
    decided_on = raw["decidedOn"]
    if not isinstance(decided_on, str) or decided_on not in _WRITEBACK_DECIDED_ON:
        raise DeskUnreadable("策划台返回的冲突决定端不合法", code=err_code)

    updated_at = raw["updatedAt"]
    if updated_at is not None and (not isinstance(updated_at, str) or not updated_at.strip()):
        raise DeskUnreadable("策划台返回的冲突时间不合法", code=err_code)

    if side == "desk":
        if pub_source_id is None or title is None or start_ms is None or end_ms is None or updated_at is None:
            raise DeskUnreadable("策划台返回的电脑选段不完整", code=err_code)
        if decided_by != "person" or decided_on != "desk":
            raise DeskUnreadable("策划台返回的电脑选段来源不合法", code=err_code)

    out: dict[str, Any] = {
        "publicSourceId": pub_source_id,
        "title": title,
        "startMs": start_ms,
        "endMs": end_ms,
        "thumbUrl": thumb_url,
        "decidedBy": decided_by,
        "decidedOn": decided_on,
        "updatedAt": updated_at,
    }
    if allow_binding_id and "footageBindingId" in raw:
        binding_id = raw["footageBindingId"]
        if binding_id is not None and (
            not isinstance(binding_id, str) or _FOOTAGE_BINDING_ID_RE.fullmatch(binding_id) is None
        ):
            raise DeskUnreadable("策划台返回的冲突绑定号不合法", code=err_code)
        out["footageBindingId"] = binding_id
    return out


def _validate_writeback_result(data: JsonRecord, *, expected_refs: set[str]) -> JsonRecord:
    if set(data.keys()) != {"applied", "skipped", "conflicts"}:
        raise DeskUnreadable("策划台写回结果字段不合法", code="invalid_writeback_result")
    raw_applied = data["applied"]
    raw_skipped = data["skipped"]
    raw_conflicts = data["conflicts"]
    if not isinstance(raw_applied, list) or not isinstance(raw_skipped, list) or not isinstance(raw_conflicts, list):
        raise DeskUnreadable("策划台写回结果分组不是数组", code="invalid_writeback_result")

    seen_refs: set[str] = set()

    def _claim_ref(raw_ref: JsonValue, err_code: str) -> str:
        if not isinstance(raw_ref, str) or not raw_ref.strip() or raw_ref.strip() != raw_ref:
            raise DeskUnreadable("策划台写回结果里的镜头行号不合法", code=err_code)
        if raw_ref not in expected_refs:
            raise DeskUnreadable("策划台写回结果包含未送出的镜头", code="unexpected_writeback_ref")
        if raw_ref in seen_refs:
            raise DeskUnreadable("策划台写回结果里镜头重复或互斥失败", code="duplicate_writeback_ref")
        seen_refs.add(raw_ref)
        return raw_ref

    applied: list[dict[str, str]] = []
    for entry in raw_applied:
        if not isinstance(entry, dict) or set(entry.keys()) != {"planItemRef", "footageBindingId"}:
            raise DeskUnreadable("策划台返回的 applied 条目不合法", code="invalid_writeback_applied")
        ref = _claim_ref(entry["planItemRef"], "invalid_writeback_applied")
        binding_id = entry["footageBindingId"]
        if not isinstance(binding_id, str) or _FOOTAGE_BINDING_ID_RE.fullmatch(binding_id) is None:
            raise DeskUnreadable("策划台返回的绑定号不合法", code="invalid_writeback_applied")
        applied.append({"planItemRef": ref, "footageBindingId": binding_id})

    skipped: list[dict[str, str]] = []
    for entry in raw_skipped:
        if not isinstance(entry, dict) or set(entry.keys()) != {"planItemRef", "reason"}:
            raise DeskUnreadable("策划台返回的 skipped 条目不合法", code="invalid_writeback_skipped")
        ref = _claim_ref(entry["planItemRef"], "invalid_writeback_skipped")
        reason = entry["reason"]
        if not isinstance(reason, str) or not reason.strip():
            raise DeskUnreadable("策划台返回的跳过原因不合法", code="invalid_writeback_skipped")
        skipped.append({"planItemRef": ref, "reason": reason})

    conflicts: list[dict[str, Any]] = []
    for entry in raw_conflicts:
        if not isinstance(entry, dict) or set(entry.keys()) != {"planItemRef", "web", "desk"}:
            raise DeskUnreadable("策划台返回的 conflicts 条目不合法", code="invalid_writeback_conflicts")
        ref = _claim_ref(entry["planItemRef"], "invalid_writeback_conflicts")
        conflicts.append({
            "planItemRef": ref,
            "web": _validate_writeback_side(entry["web"], side="web", allow_binding_id=True),
            "desk": _validate_writeback_side(entry["desk"], side="desk", allow_binding_id=False),
        })

    if seen_refs != expected_refs:
        raise DeskUnreadable("策划台写回结果缺少部分镜头", code="incomplete_writeback_result")
    return {"applied": applied, "skipped": skipped, "conflicts": conflicts}


class DeskPort:
    """Subprocess adapter to the Planning Desk CLI."""

    def __init__(self, command: Sequence[str] | str | Path | None = None, *, timeout: float | None = None) -> None:
        self.command = _normalize_command(command)
        self._timeout_override = float(timeout) if timeout is not None else None
        self.timeout = self._timeout_override if self._timeout_override is not None else DEFAULT_TIMEOUT_SECONDS

    def _footage_timeout(self, default_seconds: float, override: float | None = None) -> float:
        if override is not None:
            return float(override)
        if self._timeout_override is not None:
            return self._timeout_override
        return default_seconds

    def _run(
        self,
        args: Sequence[str],
        *,
        payload: Mapping[str, JsonValue] | None = None,
        allow_waiting_exit: bool = False,
        timeout: float | None = None,
        footage: bool = False,
    ) -> tuple[JsonRecord, int]:
        argv = [*self.command, *args]
        stdin_text: str | None = None
        if payload is not None:
            stdin_text = json.dumps(payload, ensure_ascii=False)
            argv.extend(CLI_CONTRACT["input_stdin_flags"])

        env = os.environ.copy()
        env["NO_COLOR"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONUTF8"] = "1"

        eff_timeout = float(timeout) if timeout is not None else self.timeout
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                start_new_session=(os.name == "posix"),
            )
        except OSError as exc:
            if footage:
                raise DeskUnsupported("策划台还没装或版本太旧，还收不了文字", code="not_installed") from exc
            raise DeskAway("没找到策划台命令行", code="not_installed") from exc

        try:
            stdout, stderr = proc.communicate(input=stdin_text, timeout=eff_timeout)
        except subprocess.TimeoutExpired as exc:
            _terminate_process_group(proc)
            try:
                proc.communicate(timeout=2.0)
            except (subprocess.TimeoutExpired, OSError):
                proc.wait()
            raise DeskAway("连策划台超时了，稍后再试", code="timeout", retry="later") from exc

        returncode = proc.returncode if proc.returncode is not None else -1
        if _missing_module_error(returncode, stdout, stderr):
            if footage:
                raise DeskUnsupported("这台电脑还没装策划台命令行", code="not_installed", exit_code=returncode)
            raise DeskAway("这台电脑还没装策划台命令行", code="not_installed", exit_code=returncode)

        if footage and _unsupported_stderr(returncode, stdout, stderr):
            raise DeskUnsupported("策划台版本太旧，还收不了文字", code="unsupported_operation", exit_code=returncode)

        if not stdout.strip():
            raise DeskUnreadable("策划台没有返回 JSON", code="empty_output", exit_code=returncode)

        try:
            envelope = _parse_json_strict(stdout)
        except ValueError as exc:
            raise DeskUnreadable("策划台返回的不是有效 JSON", code="bad_json", exit_code=returncode) from exc

        if not isinstance(envelope, dict) or type(envelope.get("ok")) is not bool:
            raise DeskUnreadable("策划台返回缺少 ok 标记", code="missing_ok", exit_code=returncode)

        next_steps = envelope.get("next")
        if next_steps is None:
            parsed_next: list[dict[str, Any]] = []
        elif isinstance(next_steps, list):
            parsed_next = [x for x in next_steps if isinstance(x, dict)]
        else:
            parsed_next = []

        if returncode == 4 and allow_waiting_exit:
            return envelope, returncode

        if envelope["ok"] is False:
            if footage:
                self._raise_footage_error(envelope, returncode, parsed_next)
            else:
                self._raise_error(envelope, returncode, parsed_next)

        if returncode != 0:
            raise DeskUnreadable(f"策划台返回异常退出码 {returncode}", code="unexpected_exit", exit_code=returncode, next_steps=parsed_next)
        return envelope, returncode

    def _raise_footage_error(self, envelope: JsonRecord, returncode: int, next_steps: list[JsonRecord]) -> None:
        raw_err = envelope.get("error")
        if not isinstance(raw_err, dict):
            raise DeskUnreadable("策划台报错格式不合法", code="invalid_error", exit_code=returncode, next_steps=next_steps)
        code = str(raw_err.get("code") or "desk_error")
        say = str(raw_err.get("say") or "策划台操作没做成")
        retry_val = raw_err.get("retry")
        retry = str(retry_val) if isinstance(retry_val, str) and retry_val else None
        raw_data = envelope.get("data")
        data = dict(raw_data) if isinstance(raw_data, dict) else None
        for rkey in _RETRY_AFTER_KEYS:
            if rkey in raw_err and (data is None or rkey not in data):
                if data is None:
                    data = {}
                data[rkey] = raw_err[rkey]

        if code in FOOTAGE_UNCERTAIN_CODES:
            raise DeskUnreadable(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)
        if code in FOOTAGE_UNSUPPORTED_CODES:
            raise DeskUnsupported(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)
        if returncode == 3 or code in FOOTAGE_UNLINKED_CODES or code in FOOTAGE_AUTH_DENIED_CODES or retry == "login":
            raise DeskDenied(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)
        if returncode == 4 or code in FOOTAGE_PROCESSING_CODES:
            raise DeskAway(say, code=code, retry=retry or "later", exit_code=returncode, data=data, next_steps=next_steps)
        if code in FOOTAGE_NOT_FOUND_CODES:
            raise DeskNotFound(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)
        if code in FOOTAGE_REFUSED_CODES:
            raise DeskRefused(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)
        if code in FOOTAGE_OFFLINE_CODES or retry == "later" or returncode == 5:
            raise DeskAway(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)
        raise DeskFailed(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)

    def _raise_error(self, envelope: JsonRecord, returncode: int, next_steps: list[JsonRecord]) -> None:
        raw_err = envelope.get("error")
        if not isinstance(raw_err, dict):
            raise DeskUnreadable("策划台报错格式不合法", code="invalid_error", exit_code=returncode, next_steps=next_steps)
        code = str(raw_err.get("code") or "desk_error")
        say = str(raw_err.get("say") or "策划台操作没做成")
        retry_val = raw_err.get("retry")
        retry = str(retry_val) if isinstance(retry_val, str) and retry_val else None
        raw_data = envelope.get("data")
        data = raw_data if isinstance(raw_data, dict) else None

        foreign_codes = CLI_CONTRACT["foreign_error_codes"]
        foreign_marker = CLI_CONTRACT["foreign_say_marker"]
        if code in foreign_codes or foreign_marker in say:
            raise DeskForeign(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)
        if code == CLI_CONTRACT["changed_error_code"]:
            conflict_src = data if data is not None else envelope
            raw_conflicts = conflict_src.get("conflicts") if "conflicts" in conflict_src else raw_err.get("conflicts")
            raw_cur_segs = (
                conflict_src.get("current_segments")
                if "current_segments" in conflict_src
                else raw_err.get("current_segments")
            )
            raw_cur_ver = (
                conflict_src.get("current_version")
                if "current_version" in conflict_src
                else raw_err.get("current_version")
            )
            conflicts = _validate_conflicts(raw_conflicts)
            current_segments = _validate_segments(raw_cur_segs) if raw_cur_segs is not None else None
            current_version = _validate_version(raw_cur_ver, field="current_version") if raw_cur_ver is not None else None
            raise DeskChanged(
                say,
                code=code,
                retry=retry,
                exit_code=returncode,
                data=data,
                next_steps=next_steps,
                conflicts=conflicts,
                current_segments=current_segments,
                current_version=current_version,
            )
        if returncode == 3:
            raise DeskDenied(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)
        if returncode == 5 and retry == "later":
            raise DeskAway(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)
        raise DeskUnreadable(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)

    def _require_data(self, envelope: JsonRecord, returncode: int) -> JsonRecord:
        data = envelope.get("data")
        if not isinstance(data, dict):
            raise DeskUnreadable("策划台返回的 data 不是对象", code="invalid_data", exit_code=returncode)
        return data

    def show(self, work: str, version: int | None = None) -> JsonRecord:
        args = [*_CMDS["show"], str(work)]
        if version is not None:
            args.extend([CLI_CONTRACT["version_flag"], str(version)])
        envelope, returncode = self._run(args)
        data = self._require_data(envelope, returncode)
        segments = _validate_segments(data.get("segments"))
        copy_text = data.get("copyText")
        if copy_text is None:
            copy_text = "\n".join(seg["text"] for seg in segments)
        elif not isinstance(copy_text, str):
            raise DeskUnreadable("策划台返回的 copyText 不是文字", code="invalid_copy_text")
        versions, derived_final = _validate_versions(data.get("versions"))
        final_version = _validate_optional_version(data.get("finalVersion")) if "finalVersion" in data else derived_final
        refs, refs_error = _validate_refs(data.get("refs"))
        return {
            "version": _body_version(data),
            "copyText": copy_text,
            "segments": segments,
            "versions": versions,
            "finalVersion": final_version,
            "refs": refs,
            "refsError": refs_error,
            "openUrl": _validate_optional_str(data.get("openUrl"), field="openUrl"),
            "conversationTurns": _validate_conversation_turns(data),
            "pendingCandidate": data.get("pendingCandidate") if isinstance(data.get("pendingCandidate"), dict) else None,
            "nods": _validate_nods(data.get("nods")),
        }

    def save(
        self,
        work: str,
        base: int,
        edits: Sequence[Mapping[str, JsonValue]],
    ) -> JsonRecord:
        args = [
            *_CMDS["patch"],
            str(work),
            CLI_CONTRACT["kind_flag"],
            CLI_CONTRACT["patch_kind"],
            CLI_CONTRACT["based_on_flag"],
            str(base),
        ]
        edits_list = [dict(e) for e in edits]
        payload: dict[str, Any] = {"edits": edits_list}
        envelope, returncode = self._run(args, payload=payload)
        data = self._require_data(envelope, returncode)
        raw_unchanged = data.get("unchanged", False)
        if type(raw_unchanged) is not bool:
            raise DeskUnreadable("策划台返回的 unchanged 不是布尔值", code="invalid_unchanged")
        return {
            "version": _body_version(data),
            "segments": _validate_segments(data.get("segments")),
            "added": _validate_added(data.get("added"), edit_count=len(edits_list)),
            "unchanged": raw_unchanged,
        }

    def quote(
        self,
        work: str,
        say: str = "",
        targets: Sequence[str] = (),
        base: int | None = None,
    ) -> JsonRecord:
        del targets
        args = [*_CMDS["quote"], str(work)]
        # Read-only works quote has no --based-on. Check the quoted revision on receipt.
        payload: dict[str, Any] = {"kind": "revise", "instruction": str(say)}
        envelope, returncode = self._run(args, payload=payload)
        data = self._require_data(envelope, returncode)
        if base is not None:
            version = _validate_version(data.get("version"), field="version")
            if version != base:
                raise DeskChanged("内容已有改动，请先读取最新版", current_version=version)
        cost = envelope.get("cost") if isinstance(envelope.get("cost"), dict) else {}
        calls_raw = cost.get("calls") if "calls" in cost else data.get("calls")
        if calls_raw is not None and (type(calls_raw) is not int or calls_raw < 0):
            raise DeskUnreadable("策划台返回的 calls 不合法", code="invalid_calls")
        est_raw = data.get("estimate_cny")
        if est_raw is None:
            est_raw = cost.get("estimate_cny")
        if est_raw is None:
            est_raw = data.get("estimateCny")
        if est_raw is None:
            est_raw = data.get("max_cny")
        daily_cap_raw = data.get("daily_cost_cap_cny")
        if daily_cap_raw is None:
            daily_cap_raw = data.get("daily_cap_cny") if "daily_cap_cny" in data else data.get("dayCapCny")
        daily_spent_raw = data.get("daily_spent_cny") if "daily_spent_cny" in data else data.get("daySpentCny")
        auto_mode_raw = data.get("auto_cost_mode") if "auto_cost_mode" in data else data.get("autoCostMode")
        return {
            "estimateCny": _validate_money(est_raw, field="estimateCny"),
            "calls": calls_raw,
            "dailyCapCny": _validate_money(daily_cap_raw, field="dailyCapCny"),
            "dailySpentCny": _validate_money(daily_spent_raw, field="dailySpentCny"),
            "autoCostMode": _validate_optional_str(auto_mode_raw, field="autoCostMode"),
        }

    def _finish_revise(self, work: str, normalized: JsonRecord) -> JsonRecord:
        result = self._hydrate_candidate_items(work, normalized)
        if result["reply"] == _CANDIDATE_READBACK_FAILED_REPLY and not (result["openUrl"] or "").strip():
            result["reply"] = "AI 改好了，正文暂时没读回来。请到策划台查看候选稿。"
        return result

    def _hydrate_candidate_items(self, work: str, normalized: JsonRecord) -> JsonRecord:
        if normalized["state"] != "done" or normalized["items"]:
            return normalized
        # Only retry the read. The write may already have been billed.
        try:
            revision = _extract_candidate_revision(normalized["candidate"])
        except DeskUnreadable:
            revision = None
        if revision is not None and revision > 0:
            for _ in range(3):
                try:
                    shown = self.show(work, version=revision)
                except DeskPortError:
                    continue
                if shown["version"] == revision and shown["segments"]:
                    normalized["items"] = shown["segments"]
                    return normalized
        logger.warning("策划台候选正文读不到，保留本次花费，候选版本 %s", revision)
        normalized.update(state="failed", items=[], reply=_CANDIDATE_READBACK_FAILED_REPLY)
        return normalized

    def _normalize_revise(self, envelope: JsonRecord, returncode: int) -> JsonRecord:
        raw_data = envelope.get("data")
        data = raw_data if isinstance(raw_data, dict) else {}
        waiting = envelope.get("waiting") if isinstance(envelope.get("waiting"), dict) else {}
        cost = envelope.get("cost") if isinstance(envelope.get("cost"), dict) else {}
        reason_map: dict[str, str] = CLI_CONTRACT["waiting_reason_to_state"]

        actual_cny_raw = cost.get("actual_cny") if cost.get("actual_cny") is not None else data.get("actual_cny")
        estimate_cny_raw = cost.get("estimate_cny") if cost.get("estimate_cny") is not None else data.get("estimateCny")
        daily_spent_raw = (
            cost.get("daily_used_cny")
            if cost.get("daily_used_cny") is not None
            else (
                cost.get("daily_spent_cny")
                if cost.get("daily_spent_cny") is not None
                else (
                    waiting.get("daily_spent_cny")
                    if waiting.get("daily_spent_cny") is not None
                    else data.get("daily_spent_cny")
                )
            )
        )
        daily_cap_raw = (
            cost.get("daily_cap_cny")
            if cost.get("daily_cap_cny") is not None
            else (
                waiting.get("daily_cap_cny")
                if waiting.get("daily_cap_cny") is not None
                else data.get("daily_cap_cny")
            )
        )

        def _safe_money(raw: JsonValue, *, field: str) -> str | None:
            try:
                return _validate_money(raw, field=field)
            except DeskUnreadable:
                return None

        def _safe_opt_str(raw: JsonValue) -> str | None:
            return raw if isinstance(raw, str) else None

        actual_cny = _safe_money(actual_cny_raw, field="actual_cny")
        charged = actual_cny is not None
        candidate = data.get("candidate")
        reply_raw = waiting.get("say") if waiting.get("say") is not None else data.get("reply")
        open_url_raw = waiting.get("url") if waiting.get("url") is not None else data.get("openUrl")
        pending_id_raw = waiting.get("pending_id") if waiting.get("pending_id") is not None else data.get("pending_id")
        expires_at_raw = waiting.get("expires_at") if waiting.get("expires_at") is not None else data.get("expires_at")

        try:
            reason = _validate_optional_str(waiting.get("reason") or data.get("reason"), field="reason")
            if returncode == 4 or waiting.get("on") == "user":
                if reason is not None:
                    if reason not in reason_map:
                        raise DeskUnreadable(f"策划台返回的等待原因不认识: {reason}", code="invalid_waiting_reason")
                    if reason == "not_clicked":
                        logger.warning("planning desk returned waiting.reason=not_clicked; Studio web click flag was missing")
                    state = reason_map[reason]
                else:
                    state = data.get("state") if data.get("state") in {"ask", "cap"} else "ask"
            else:
                state = data.get("state")
                if state is None:
                    state = "running" if waiting.get("on") == "job" else "done"
                if not isinstance(state, str) or state not in VALID_ASK_STATES:
                    raise DeskUnreadable("策划台返回的改稿状态不合法", code="invalid_state", exit_code=returncode)

            items = _extract_candidate_items(candidate, data.get("items"))
            return {
                "state": state,
                "reason": reason,
                "pendingId": _validate_optional_str(pending_id_raw, field="pending_id"),
                "expiresAt": _validate_optional_str(expires_at_raw, field="expires_at"),
                "candidate": candidate,
                "items": items,
                "reply": _validate_optional_str(reply_raw, field="reply"),
                "actualCny": _validate_money(actual_cny_raw, field="actual_cny"),
                "estimateCny": _validate_money(estimate_cny_raw, field="estimate_cny"),
                "dailySpentCny": _validate_money(daily_spent_raw, field="daily_spent_cny"),
                "dailyCapCny": _validate_money(daily_cap_raw, field="daily_cap_cny"),
                "openUrl": _validate_optional_str(open_url_raw, field="openUrl"),
            }
        except DeskUnreadable as exc:
            if not charged:
                raise
            logger.warning("改稿已扣费但返回体字段不可读，保留花费并转为失败: %s", exc)
            return {
                "state": "failed",
                "reason": None,
                "pendingId": _safe_opt_str(pending_id_raw),
                "expiresAt": _safe_opt_str(expires_at_raw),
                "candidate": candidate,
                "items": [],
                "reply": _CANDIDATE_READBACK_FAILED_REPLY,
                "actualCny": actual_cny,
                "estimateCny": _safe_money(estimate_cny_raw, field="estimate_cny"),
                "dailySpentCny": _safe_money(daily_spent_raw, field="daily_spent_cny"),
                "dailyCapCny": _safe_money(daily_cap_raw, field="daily_cap_cny"),
                "openUrl": _safe_opt_str(open_url_raw),
            }

    def revise(
        self,
        work: str,
        base: int,
        say: str,
        targets: Sequence[str],
        by_hand: bool = False,
    ) -> JsonRecord:
        target_ids = [str(t) for t in targets]
        shown = self.show(work, version=base)
        if shown["version"] != base:
            raise DeskRefused("正文版本变了，请重新读取后再改。", code="version_changed")
        instruction = _build_revise_instruction(shown["segments"], target_ids, str(say))
        args = [
            *_CMDS["revise"],
            str(work),
            CLI_CONTRACT["kind_flag"],
            CLI_CONTRACT["revise_kind"],
            CLI_CONTRACT["based_on_flag"],
            str(base),
        ]
        payload: dict[str, Any] = {"instruction": instruction}
        if by_hand:
            payload[CLI_CONTRACT["studio_clicked_field"]] = True
        envelope, returncode = self._run(args, payload=payload, allow_waiting_exit=True)
        normalized = self._normalize_revise(envelope, returncode)
        cur_url = normalized.get("openUrl")
        if (not isinstance(cur_url, str) or not cur_url.strip()) and shown.get("openUrl"):
            normalized["openUrl"] = shown["openUrl"]
        return self._finish_revise(work, normalized)

    def ask_state(self, work: str, pending_id: str) -> JsonRecord:
        shown = self.show(work)
        nod = next((n for n in shown["nods"] if n["pending_id"] == pending_id), None)
        if nod is None:
            raise DeskUnreadable("策划台里找不到这次等点头的改稿记录", code="pending_not_found")
        status_map = {"pending": "ask", "running": "running", "done": "done", "failed": "failed"}
        state = status_map[nod["status"]]
        candidate = nod.get("candidate")
        actual_cny_raw = candidate.get("actual_cny") if isinstance(candidate, dict) else None
        actual_cny = _validate_money(actual_cny_raw, field="actual_cny")
        reply = nod.get("say")
        try:
            items = _extract_candidate_items(candidate, None)
        except DeskUnreadable as exc:
            if state != "done" and actual_cny is None:
                raise
            logger.warning("点头改稿候选内容不可读，保留花费并转为失败 work=%s err=%s", work, exc)
            state = "failed"
            items = []
            reply = _CANDIDATE_READBACK_FAILED_REPLY
        normalized = {
            "state": state,
            "reason": None,
            "pendingId": nod["pending_id"],
            "expiresAt": nod.get("expires_at"),
            "candidate": candidate,
            "items": items,
            "reply": reply,
            "actualCny": actual_cny,
            "estimateCny": None,
            "dailySpentCny": None,
            "dailyCapCny": None,
            "openUrl": shown.get("openUrl"),
        }
        return self._finish_revise(work, normalized)

    def add_ref(self, work: str, item: Mapping[str, JsonValue]) -> dict[str, str | None]:
        kind = item.get("kind")
        is_image = kind == "image" or any(k in item for k in ("path", "imagePath", "dataBytes", "dataBase64"))
        if not is_image:
            raise DeskUnsupported("策划台暂时不能从这里加链接参考，请在策划台里加。", code="unsupported_link_ref")
        payload = _prepare_image_thumbnail(item)
        args = [*_CMDS["add_image_ref"], str(work)]
        envelope, returncode = self._run(args, payload=payload)
        data = self._require_data(envelope, returncode)
        raw_ref = data.get("ref") if isinstance(data.get("ref"), dict) else data
        return _validate_ref(raw_ref, default_kind="image")

    def _resolve_single_account(self) -> str:
        envelope, returncode = self._run([*_CMDS["accounts_list"]])
        data = self._require_data(envelope, returncode)
        raw_items = data.get("items")
        if not isinstance(raw_items, list):
            raise DeskUnreadable("策划台返回的账号列表不合法", code="invalid_accounts")
        account_ids: list[str] = []
        for entry in raw_items:
            if not isinstance(entry, dict):
                raise DeskUnreadable("策划台返回的账号条目不合法", code="invalid_accounts")
            acct_id = _validate_nonempty_str(entry.get("publicAccountId"), field="accounts[].publicAccountId")
            if acct_id not in account_ids:
                account_ids.append(acct_id)
        has_more = bool(
            (isinstance(data.get("next_cursor"), str) and data["next_cursor"].strip())
            or (isinstance(data.get("nextCursor"), str) and data["nextCursor"].strip())
            or data.get("hasMore") is True
            or data.get("has_more") is True
        )
        if not account_ids and not has_more:
            raise DeskRefused("策划台里还没有账号，先去策划台加一个。", code="no_account")
        if len(account_ids) > 1 or has_more:
            if has_more:
                count_text = f"超过 {len(account_ids)} 个" if account_ids else "多个"
                raise DeskRefused(
                    f"策划台里有{count_text}账号，分不清放到哪个。先在策划台建好这篇，再到这里写。",
                    code="multiple_accounts",
                )
            raise DeskRefused(
                f"策划台里有 {len(account_ids)} 个账号，分不清放到哪个。先在策划台建好这篇，再到这里写。",
                code="multiple_accounts",
            )
        return account_ids[0]

    def create(
        self,
        title: str,
        segments: Sequence[JsonValue],
        request_ref: str | None = None,
    ) -> JsonRecord:
        account_id = self._resolve_single_account()
        create_payload: dict[str, Any] = {"title": _sanitize_create_title(title)}
        if request_ref is not None and str(request_ref).strip():
            create_payload["requestRef"] = str(request_ref).strip()
        envelope, returncode = self._run(
            [*_CMDS["create"], CLI_CONTRACT["account_flag"], account_id],
            payload=create_payload,
        )
        data = self._require_data(envelope, returncode)
        work_id = _validate_nonempty_str(
            data.get("publicSessionId") or data.get("work") or data.get("workId") or data.get("id"),
            field="work",
        )
        version = _body_version(data)
        open_url = _validate_optional_str(data.get("openUrl"), field="openUrl")

        if not segments:
            return {"work": work_id, "version": version, "segments": [], "openUrl": open_url}

        edits: list[dict[str, Any]] = []
        for seg in segments:
            text = seg.get("text", "") if isinstance(seg, Mapping) else str(seg)
            edits.append({"after": "", "text": str(text)})
        patch_payload: dict[str, Any] = {"edits": edits}
        patch_env, patch_rc = self._run(
            [
                *_CMDS["patch"],
                work_id,
                CLI_CONTRACT["kind_flag"],
                CLI_CONTRACT["patch_kind"],
                CLI_CONTRACT["account_flag"],
                account_id,
                CLI_CONTRACT["based_on_flag"],
                str(version),
            ],
            payload=patch_payload,
        )
        patch_data = self._require_data(patch_env, patch_rc)
        return {
            "work": work_id,
            "version": _body_version(patch_data),
            "segments": _validate_segments(patch_data.get("segments")),
            "openUrl": open_url,
        }

    def handoff(self, work: str) -> JsonRecord:
        args = [*_CMDS["handoff"], str(work)]
        envelope, returncode = self._run(args)
        data = self._require_data(envelope, returncode)
        work_id = data.get("publicSessionId") or data.get("work") or data.get("workId") or work
        production = data.get("production") if isinstance(data.get("production"), Mapping) else {}
        item = data.get("item") if isinstance(data.get("item"), Mapping) else {}
        creative_ref = (
            item.get("creativeDocumentRef")
            if isinstance(item.get("creativeDocumentRef"), Mapping)
            else {}
        )
        state_raw = production.get("status")
        if state_raw is None:
            state_raw = item.get("status")
        if state_raw is None:
            state_raw = data.get("state") if data.get("state") is not None else data.get("status")
        doc_rev = creative_ref.get("revision")
        version = _validate_version(doc_rev) if doc_rev is not None else _body_version(data)
        final_version = (
            _validate_optional_version(doc_rev)
            if doc_rev is not None
            else _validate_optional_version(data.get("finalVersion"))
        )
        result: dict[str, Any] = {
            "work": _validate_nonempty_str(work_id, field="work"),
            "version": version,
            "finalVersion": final_version,
            "state": _validate_optional_str(state_raw, field="state"),
            "openUrl": _validate_optional_str(data.get("openUrl"), field="openUrl"),
        }
        if "segments" in data and data["segments"] is not None:
            result["segments"] = _validate_segments(data["segments"])
        return result

    # -----------------------------------------------------------------------
    # 分镜选段写回（writeBackCreationShotFootage）
    # -----------------------------------------------------------------------

    def write_back_shot_footage(
        self,
        work: str,
        handoff_job_id: str,
        items: Sequence[Mapping[str, JsonValue]],
        *,
        account_id: str | None = None,
        timeout: float | None = None,
    ) -> JsonRecord:
        """Write manual shot-footage edits back to a delivered work via handoff draft."""
        work_id = _validate_nonempty_str(work, field="work")
        if not isinstance(handoff_job_id, str) or not handoff_job_id.strip() or handoff_job_id.strip() != handoff_job_id:
            raise DeskUnreadable("缺少交接任务号", code="invalid_handoff_job_id")
        if isinstance(items, (str, bytes, bytearray)) or not isinstance(items, Sequence):
            raise DeskUnreadable("写回镜头清单必须是数组", code="invalid_writeback_items")
        acct: str | None = None
        if account_id is not None:
            if not isinstance(account_id, str) or not account_id.strip() or account_id.strip() != account_id:
                raise DeskUnreadable("账号编号不合法", code="invalid_account_id")
            acct = account_id
        if not items:
            return {"applied": [], "skipped": [], "conflicts": []}

        outbound_items: list[dict[str, Any]] = []
        sent_refs: set[str] = set()
        for entry in items:
            if not isinstance(entry, Mapping):
                raise DeskUnreadable("每条写回镜头必须是对象", code="invalid_writeback_item")
            keys = set(entry.keys())
            if keys != _WRITEBACK_ITEM_KEYS:
                if "source" not in keys:
                    raise DeskRefused("只允许写回手动改过的镜头", code="manual_source_required")
                raise DeskUnreadable("写回镜头字段不完整或有多余字段", code="invalid_writeback_item")
            source = entry["source"]
            if source != "manual":
                raise DeskRefused("只允许写回手动改过的镜头", code="manual_source_required")
            plan_item_ref = entry["planItemRef"]
            if (
                not isinstance(plan_item_ref, str)
                or not (1 <= len(plan_item_ref) <= _WRITEBACK_MAX_REF_LEN)
                or plan_item_ref.strip() != plan_item_ref
            ):
                raise DeskUnreadable("镜头行号不合法", code="invalid_plan_item_ref")
            if plan_item_ref in sent_refs:
                raise DeskUnreadable("写回清单里镜头行号重复", code="duplicate_plan_item_ref")
            base_binding_id = entry["baseBindingId"]
            if base_binding_id is not None and (
                not isinstance(base_binding_id, str)
                or _FOOTAGE_BINDING_ID_RE.fullmatch(base_binding_id) is None
            ):
                raise DeskUnreadable("基线绑定号不合法", code="invalid_base_binding_id")
            public_source_id = entry["publicSourceId"]
            if public_source_id is None or (isinstance(public_source_id, str) and not public_source_id.strip()):
                raise DeskUnreadable(_MISSING_PUBLIC_SOURCE_ID_SAY, code="missing_public_source_id")
            if not isinstance(public_source_id, str) or _PUBLIC_SOURCE_ID_RE.fullmatch(public_source_id) is None:
                raise DeskUnreadable("素材公开编号格式不合法", code="invalid_public_source_id")
            start_ms = entry["startMs"]
            end_ms = entry["endMs"]
            if type(start_ms) is not int or start_ms < 0 or type(end_ms) is not int or end_ms <= start_ms:
                raise DeskUnreadable("镜头起止毫秒不合法", code="invalid_writeback_span")
            sent_refs.add(plan_item_ref)
            outbound_items.append({
                "planItemRef": plan_item_ref,
                "baseBindingId": base_binding_id,
                "publicSourceId": public_source_id,
                "startMs": start_ms,
                "endMs": end_ms,
                "source": "manual",
            })

        args = [*_CMDS["writeBackCreationShotFootage"], work_id]
        if acct is not None:
            args.extend([CLI_CONTRACT["account_flag"], acct])
        payload: dict[str, Any] = {
            "handoffJobId": handoff_job_id,
            "items": outbound_items,
        }
        envelope, returncode = self._run(args, payload=payload, timeout=timeout)
        data = self._require_data(envelope, returncode)
        return _validate_writeback_result(data, expected_refs=sent_refs)

    def resolve_public_source_id(
        self,
        trip_id: str,
        fingerprint: str,
        *,
        shown: Mapping[str, JsonValue] | None = None,
        expected_revision: int | None = None,
        timeout: float | None = None,
    ) -> str:
        """Return the unique server-issued publicSourceId for one trip clip."""
        tid = _validate_nonempty_str(trip_id, field="tripId")
        fp = _validate_nonempty_str(fingerprint, field="fingerprint").lower()
        if shown is None:
            shown = self.footage_show(tid, timeout=timeout)
        if not isinstance(shown, Mapping) or str(shown.get("tripId") or "") != tid:
            raise DeskUnreadable(_MISSING_PUBLIC_SOURCE_ID_SAY, code="missing_public_source_id")
        if expected_revision is not None and (
            type(shown.get("revision")) is not int or shown.get("revision") != expected_revision
        ):
            raise DeskUnreadable(_MISSING_PUBLIC_SOURCE_ID_SAY, code="missing_public_source_id")
        raw_clips = shown.get("clips")
        if not isinstance(raw_clips, list):
            raise DeskUnreadable(_MISSING_PUBLIC_SOURCE_ID_SAY, code="missing_public_source_id")
        raw_pub_ref = shown.get("publicRef")
        trip_pub_ref = (
            raw_pub_ref
            if isinstance(raw_pub_ref, str) and _TRIP_PUBLIC_REF_RE.fullmatch(raw_pub_ref) is not None
            else None
        )
        matches: list[Mapping[str, Any]] = []
        for clip in raw_clips:
            if not isinstance(clip, Mapping):
                continue
            if str(clip.get("fingerprint") or "").lower() != fp:
                continue
            if "live" in clip and clip["live"] is not True:
                continue
            matches.append(clip)
        if len(matches) != 1:
            raise DeskUnreadable(_MISSING_PUBLIC_SOURCE_ID_SAY, code="missing_public_source_id")
        clip = matches[0]
        raw_psid = clip.get("publicSourceId")
        candidate: str | None = None
        if raw_psid is not None:
            if not isinstance(raw_psid, str) or _PUBLIC_SOURCE_ID_RE.fullmatch(raw_psid) is None:
                raise DeskUnreadable("策划台返回的素材公开编号不合法", code="invalid_public_source_id")
            if trip_pub_ref is not None and not raw_psid.startswith(f"{trip_pub_ref}_"):
                raise DeskUnreadable("策划台返回的素材公开编号与趟次不一致", code="mismatched_public_source_id")
            if len(fp) >= _FINGERPRINT_PREFIX_LEN and not raw_psid.endswith(f"_{fp[:_FINGERPRINT_PREFIX_LEN]}"):
                raise DeskUnreadable("策划台返回的素材公开编号与指纹不一致", code="mismatched_public_source_id")
            candidate = raw_psid
        elif (
            trip_pub_ref is not None
            and len(fp) >= _FINGERPRINT_PREFIX_LEN
            and _HEX32_RE.fullmatch(fp[:_FINGERPRINT_PREFIX_LEN]) is not None
        ):
            candidate = f"{trip_pub_ref}_{fp[:_FINGERPRINT_PREFIX_LEN]}"
        if candidate is None:
            raise DeskUnreadable(_MISSING_PUBLIC_SOURCE_ID_SAY, code="missing_public_source_id")
        return candidate

    def _probe_cli_capabilities(
        self,
        sig: tuple[JsonValue, ...],
        *,
        timeout: float | None = None,
        cache_unreadable: bool = True,
        timeout_message: str = "检查策划台版本超时",
    ) -> tuple[str, frozenset[str] | None, str | None]:
        with _footage_cache_lock:
            cached = _capability_cache.get(sig)
        if cached is not None:
            return cached

        argv = [*self.command, "--version", "--json"]
        env = os.environ.copy()
        env["NO_COLOR"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONUTF8"] = "1"
        eff_timeout = self._footage_timeout(FOOTAGE_VERSION_TIMEOUT_SECONDS, timeout)
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                start_new_session=(os.name == "posix"),
            )
        except OSError:
            result: tuple[str, frozenset[str] | None, str | None] = ("unreadable", None, None)
            if cache_unreadable:
                with _footage_cache_lock:
                    _capability_cache[sig] = result
            return result

        try:
            stdout, stderr = proc.communicate(timeout=eff_timeout)
        except subprocess.TimeoutExpired as exc:
            _terminate_process_group(proc)
            try:
                proc.communicate(timeout=2.0)
            except (subprocess.TimeoutExpired, OSError):
                proc.wait()
            raise DeskAway(timeout_message, code="timeout", retry="later") from exc

        returncode = proc.returncode if proc.returncode is not None else -1
        result = ("unreadable", None, None)
        if returncode == 0 and stdout.strip() and not _missing_module_error(returncode, stdout, stderr):
            try:
                parsed = _parse_json_strict(stdout)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                caps = parsed.get("capabilities")
                service_origin = _extract_service_origin(parsed)
                if isinstance(caps, list) and all(isinstance(c, str) for c in caps):
                    result = ("ok", frozenset(caps), service_origin)
                else:
                    result = ("unreadable", None, service_origin)
        if result[0] == "ok" or cache_unreadable:
            with _footage_cache_lock:
                _capability_cache[sig] = result
        return result

    def _probe_footage_capability(self, sig: tuple[JsonValue, ...], *, timeout: float | None = None) -> bool:
        _, caps, _ = self._probe_cli_capabilities(sig, timeout=timeout)
        return caps is not None and FOOTAGE_CAPABILITY in caps

    def _probe_footage_defaults_capability(self, sig: tuple[JsonValue, ...], *, timeout: float | None = None) -> bool:
        _, caps, _ = self._probe_cli_capabilities(sig, timeout=timeout)
        return caps is not None and FOOTAGE_DEFAULTS_CAPABILITY in caps

    def _ensure_footage_supported(self, *, timeout: float | None = None) -> tuple[JsonValue, ...]:
        sig = _command_signature(self.command)
        if not self._probe_footage_capability(sig, timeout=timeout):
            raise DeskUnsupported("策划台还收不了文字，请先升级策划台。", code="desk_unsupported")
        return sig

    def _ensure_footage_defaults_supported(self, *, timeout: float | None = None) -> tuple[JsonValue, ...]:
        sig = _command_signature(self.command)
        if not self._probe_footage_defaults_capability(sig, timeout=timeout):
            raise DeskUnsupported("策划台命令行版本太旧，还读不到默认设置，请先升级。", code="desk_unsupported")
        return sig

    def _handle_waiting_exit(self, envelope: JsonRecord, returncode: int) -> None:
        if returncode != 4:
            return
        if envelope.get("ok") is False:
            raw_next = envelope.get("next")
            parsed_next = [x for x in raw_next if isinstance(x, dict)] if isinstance(raw_next, list) else []
            self._raise_footage_error(envelope, returncode, parsed_next)
        waiting = envelope.get("waiting")
        say = "策划台还在处理，请稍后再试"
        if isinstance(waiting, dict) and isinstance(waiting.get("say"), str) and waiting["say"].strip():
            say = waiting["say"].strip()
        raise DeskAway(say, code="in_progress", retry="later", exit_code=returncode)

    def whoami(self, *, timeout: float | None = None) -> dict[str, str | None]:
        """Query the currently signed-in account identity via the CLI without reading credentials."""
        eff_timeout = self._footage_timeout(DESK_WHOAMI_TIMEOUT_SECONDS, timeout)
        try:
            envelope, returncode = self._run(
                [*_CMDS["whoami"], "--json"],
                timeout=eff_timeout,
                footage=True,
                allow_waiting_exit=True,
            )
        except DeskUnsupported as exc:
            if exc.code != "not_installed":
                raise DeskUnsupported(
                    "电脑端版本旧了，请先升级电脑端。",
                    code="desktop_outdated",
                    retry=exc.retry,
                    exit_code=exc.exit_code,
                    data=exc.data,
                    next_steps=exc.next_steps,
                ) from exc
            raise
        except DeskRefused as exc:
            if exc.code == "invalid_arguments" and "--studio" in (exc.say or ""):
                raise DeskUnsupported(
                    "电脑端版本旧了，请先升级电脑端。",
                    code="desktop_outdated",
                    retry=exc.retry,
                    exit_code=exc.exit_code,
                    data=exc.data,
                    next_steps=exc.next_steps,
                ) from exc
            raise
        self._handle_waiting_exit(envelope, returncode)
        data = self._require_data(envelope, returncode)
        identity = _validate_whoami(data)
        if identity["service"] is None:
            sig = _command_signature(self.command)
            with _footage_cache_lock:
                cached = _capability_cache.get(sig)
            if cached is not None and cached[2] is not None:
                identity["service"] = cached[2]
        return identity

    def footage_defaults(self, *, timeout: float | None = None) -> JsonRecord:
        """Read admin-configured footage defaults via `footage defaults --json`."""
        total_budget = self._footage_timeout(FOOTAGE_DEFAULTS_TIMEOUT_SECONDS, timeout)
        deadline = time.monotonic() + total_budget
        sig = self._ensure_footage_defaults_supported(timeout=total_budget)
        remaining = max(0.1, deadline - time.monotonic())
        try:
            envelope, returncode = self._run(
                [*_CMDS["footage_defaults"], "--json"],
                timeout=remaining,
                footage=True,
                allow_waiting_exit=True,
            )
        except DeskDenied:
            self._invalidate_link_cache(sig)
            raise
        self._handle_waiting_exit(envelope, returncode)
        data = self._require_data(envelope, returncode)
        return validate_footage_defaults(data)

    def _invalidate_link_cache(self, sig: tuple[JsonValue, ...]) -> None:
        with _footage_cache_lock:
            _link_state_cache.pop(sig, None)

    def clear_link_cache(self) -> None:
        """Clear cached link state for this port's CLI command."""
        self._invalidate_link_cache(_command_signature(self.command))

    def _set_link_cache(self, sig: tuple[JsonValue, ...], state: str) -> None:
        with _footage_cache_lock:
            _link_state_cache[sig] = (state, time.monotonic())

    def footage_state(self, *, force: bool = False, timeout: float | None = None) -> str:
        sig = _command_signature(self.command)
        if not force:
            with _footage_cache_lock:
                entry = _link_state_cache.get(sig)
            if entry is not None:
                cached_state, cached_at = entry
                ttl = (
                    FOOTAGE_LINK_CACHE_TTL_SECONDS
                    if cached_state in FOOTAGE_LINK_LONG_TTL_STATES
                    else FOOTAGE_LINK_SHORT_TTL_SECONDS
                )
                if (time.monotonic() - cached_at) < ttl:
                    return cached_state

        try:
            supported = self._probe_footage_capability(sig, timeout=timeout)
        except DeskAway:
            self._set_link_cache(sig, "offline")
            return "offline"
        if not supported:
            self._set_link_cache(sig, "unsupported")
            return "unsupported"

        try:
            self._run(
                [*_CMDS["footage_list"], "--json"],
                timeout=self._footage_timeout(FOOTAGE_LIST_TIMEOUT_SECONDS, timeout),
                footage=True,
            )
            state = "ready"
        except DeskDenied:
            state = "unlinked"
        except DeskUnsupported:
            state = "unsupported"
        except DeskAway:
            state = "offline"
        except DeskPortError:
            state = "offline"
        self._set_link_cache(sig, state)
        return state

    def footage_show(self, trip_id: str, *, timeout: float | None = None) -> JsonRecord | None:
        total_budget = self._footage_timeout(FOOTAGE_SHOW_TIMEOUT_SECONDS, timeout)
        deadline = time.monotonic() + total_budget
        self._ensure_footage_supported(timeout=total_budget)
        remaining = max(0.1, deadline - time.monotonic())
        try:
            envelope, returncode = self._run(
                [*_CMDS["footage_show"], str(trip_id), "--json"],
                timeout=remaining,
                footage=True,
            )
        except DeskNotFound:
            return None
        raw_data = self._require_data(envelope, returncode)
        if raw_data.get("state") == "withdrawn" or raw_data.get("withdrawn") is True:
            return None
        return _validate_footage_show(raw_data, expected_trip_id=str(trip_id))

    def footage_send(self, payload: Mapping[str, JsonValue], *, timeout: float | None = None) -> JsonRecord:
        sig = self._ensure_footage_supported()
        trip_id = str(payload.get("tripId") or "")
        try:
            envelope, returncode = self._run(
                [*_CMDS["footage_send"], "--json"],
                payload=payload,
                timeout=self._footage_timeout(FOOTAGE_SEND_TIMEOUT_SECONDS, timeout),
                footage=True,
            )
        except DeskAway as exc:
            self._invalidate_link_cache(sig)
            if exc.code == "timeout" and trip_id:
                try:
                    shown = self.footage_show(trip_id)
                except DeskPortError as show_exc:
                    raise DeskUnreadable(
                        "传到策划台超时，目前不确定有没有传完，请稍后核对。",
                        code="send_timeout_uncertain",
                    ) from show_exc
                if shown is not None and _footage_matches_payload(shown, payload):
                    self._set_link_cache(sig, "ready")
                    return {"state": "done", "receipt": shown["receipt"]}
                raise DeskUnreadable(
                    "传到策划台超时，目前不确定有没有传完，请稍后核对。",
                    code="send_timeout_uncertain",
                ) from exc
            raise
        except (DeskDenied, DeskUnsupported):
            self._invalidate_link_cache(sig)
            raise

        data = self._require_data(envelope, returncode)
        if data.get("state") != "done":
            raise DeskUnreadable("策划台返回的发送状态不是 done", code="invalid_state", exit_code=returncode)
        receipt = _validate_footage_receipt(data.get("receipt"), expected_trip_id=trip_id or None)
        self._set_link_cache(sig, "ready")
        return {"state": "done", "receipt": receipt}

    def footage_withdraw(self, trip_id: str, *, timeout: float | None = None) -> JsonRecord:
        sig = self._ensure_footage_supported()
        try:
            envelope, returncode = self._run(
                [*_CMDS["footage_withdraw"], str(trip_id), "--json"],
                timeout=self._footage_timeout(FOOTAGE_WITHDRAW_TIMEOUT_SECONDS, timeout),
                footage=True,
            )
        except DeskNotFound:
            self._set_link_cache(sig, "ready")
            return {"state": "done", "alreadyWithdrawn": True}
        except DeskAway as exc:
            self._invalidate_link_cache(sig)
            if exc.code == "timeout":
                try:
                    shown = self.footage_show(str(trip_id))
                except DeskPortError as show_exc:
                    raise DeskUnreadable(
                        "撤回超时，目前不确定有没有撤掉，请稍后再试。",
                        code="withdraw_timeout_uncertain",
                    ) from show_exc
                if shown is None:
                    self._set_link_cache(sig, "ready")
                    return {"state": "done", "alreadyWithdrawn": True}
                raise DeskUnreadable(
                    "撤回超时，目前不确定有没有撤掉，请稍后再试。",
                    code="withdraw_timeout_uncertain",
                ) from exc
            raise
        except (DeskDenied, DeskUnsupported):
            self._invalidate_link_cache(sig)
            raise

        data = self._require_data(envelope, returncode)
        already = data.get("alreadyWithdrawn", False)
        if type(already) is not bool:
            raise DeskUnreadable("策划台返回的 alreadyWithdrawn 不是布尔值", code="invalid_already_withdrawn", exit_code=returncode)
        self._set_link_cache(sig, "ready")
        return {"state": "done", "alreadyWithdrawn": already}


def port_for(app: StudioApplication) -> DeskPort:
    """Return a DeskPort bound to ``app.planning_command`` (or default mediapilot CLI)."""
    cmd = getattr(app, "planning_command", None)
    return DeskPort(cmd)

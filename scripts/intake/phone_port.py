#!/usr/bin/env python3
"""DeskPort photo adapter for the four frozen desk-phone-v1 CLI commands (P05).

Reuses ``studio.script_sheet.desk_port.DeskPort`` for subprocess execution,
process-group timeout cleanup, JSON envelope parsing, and error hierarchy,
while strictly isolating the ``photos`` channel from ``footage`` commands.
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue


_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
_REPO_ROOT_DIR = str(_Path(__file__).resolve().parents[2])
for _dir in (_REPO_ROOT_DIR, _SCRIPTS_ROOT_DIR):
    if _dir not in _sys.path:
        _sys.path.insert(0, _dir)

import base64
import binascii
import hashlib
import logging
import re
import struct
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from intake import people_wire, phone_pack, photos_triage
from studio.script_sheet.constants import (
    PHOTO_FOUR_TIERS_CAPABILITY,
    PHOTO_NAMING_CAPABILITY,
    PHOTO_PEOPLE_CAPABILITY,
    PHOTO_SOURCE_CAPABILITY,
    PHOTOS_CAPABILITY,
)
from studio.script_sheet.desk_port import (
    DeskAway,
    DeskChanged,
    DeskDenied,
    DeskFailed,
    DeskNotFound,
    DeskPort,
    DeskPortError,
    DeskRefused,
    DeskUnreadable,
    DeskUnsupported,
    _command_signature,
)


logger = logging.getLogger("intake.phone_port")

PHOTO_COMMANDS: Mapping[str, tuple[str, ...]] = {
    "whoami": ("whoami", "--studio"),
    "login": ("login", "--studio"),
    "send": ("photos", "send"),
    "decisions": ("photos", "decisions"),
    "result": ("photos", "result"),
    "withdraw": ("photos", "withdraw"),
    "rules": ("photos", "rules"),
}

PHOTO_VERSION_TIMEOUT_SECONDS = 10.0
PHOTO_WHOAMI_TIMEOUT_SECONDS = 15.0
PHOTO_LOGIN_TIMEOUT_SECONDS = 30.0
DESKTOP_OUTDATED_CODE = "desktop_outdated"
DESKTOP_OUTDATED_MESSAGE = "电脑端版本旧了，升级后再发照片"
SERVER_PHOTOS_UNSUPPORTED_MESSAGE = "策划台还没更新到能收照片的版本"
SERVER_FOUR_TIER_UNSUPPORTED_CODE = "server_four_tier_unsupported"
SERVER_FOUR_TIER_UNSUPPORTED_MESSAGE = "电脑端的命令行工具还没更新，暂时发不了四档。"
VERSION_UNREADABLE_CODE = "version_unreadable"
VERSION_UNREADABLE_MESSAGE = "读不到电脑端版本信息，先停下来排查。"
PHOTO_SEND_TIMEOUT_SECONDS = 120.0
PHOTO_DECISIONS_TIMEOUT_SECONDS = 20.0
PHOTO_RESULT_TIMEOUT_SECONDS = 30.0
PHOTO_WITHDRAW_TIMEOUT_SECONDS = 60.0
PHOTO_RULES_TIMEOUT_SECONDS = 20.0
MAX_RULE_TEXT_LENGTH = 60
MAX_RULES_PER_ACCOUNT = 50

PHOTO_KINDS = frozenset({"photo", "live", "video"})
PHOTO_TIERS = frozenset({"cut", "keep", "good", "fine", "cold"})
PHOTO_GROUPS = frozenset({"dup", "blur", "dark", "accidental", "screenshot", "none"})
PHOTO_REVIEWED_MODES = frozenset({"viewed", "batch"})
PHOTO_BATCH_STATES = frozenset({"ready", "confirmed", "running", "done", "partial", "failed"})
PHOTO_RESULT_STATUSES = frozenset({"running", "done", "partial", "failed"})
PHOTO_SKIPPED_REASONS = frozenset({"modified", "not_found", "error"})
PHOTO_ORIGINAL_STATES = frozenset({"queued", "downloading", "done", "failed", "disk_missing", "disk_full"})

_HEX32_RE = re.compile(r"\A[0-9a-f]{32}\Z")
_STANDARD_BASE64_RE = re.compile(r"\A[A-Za-z0-9+/]+={0,2}\Z")
_BASE64_BLOB_RE = re.compile(r"(?:/9j/[A-Za-z0-9+/]{16,}|[A-Za-z0-9+/]{120,}={0,2})")
_FORBIDDEN_ERROR_TEXT_RE = re.compile(r"(?:file://|特别好|建议删|私密)", re.IGNORECASE)

_BATCH_REQUIRED_KEYS = frozenset({"batchId", "title", "shotFrom", "shotTo", "items"})
_BATCH_OPTIONAL_KEYS = frozenset({"itemCount", "sourceKind"})
_ITEM_KEYS = frozenset({
    "itemId",
    "ordinal",
    "kind",
    "tier",
    "group",
    "groupKey",
    "keepItemId",
    "reasonText",
    "judge",
    "thumbJpeg",
    "largeJpeg",
    "unsure",
})
_ITEM_RULE_EVENT_KEYS = ("ruleId", "ruleEdition", "ruleText", "event")
_FOUR_TIER_ONLY_VALUES = frozenset({"fine", "cold"})
_NAMING_KEYS = frozenset({"naming", "dest", "info"})
_ITEM_OPTIONAL_KEYS = frozenset({"picture", *_ITEM_RULE_EVENT_KEYS})
# desk-people-v1 is negotiated separately from the frozen desk-phone-v1 fields.
_PEOPLE_KEYS = frozenset({"people"})
_RULE_ITEM_KEYS = frozenset({"ruleId", "text", "createdAt"})
_SEND_RECEIPT_KEYS = frozenset({"batchId", "revision", "state"})
_DECISION_BATCH_KEYS = frozenset({"batchId", "decisionId", "revision", "items"})
_DECISION_ITEM_KEYS = frozenset({"itemId", "tier", "reason", "reviewed", "toEdit"})
_RESULT_KEYS = frozenset({
    "batchId",
    "decisionId",
    "status",
    "albumGood",
    "albumCut",
    "cutExpectedCount",
    "skipped",
    "originals",
})
_ALBUM_SUMMARY_KEYS = frozenset({"added", "skippedExisting", "skippedModified", "notFound", "total"})
_SKIPPED_ITEM_KEYS = frozenset({"itemId", "reason"})
_ORIGINAL_ITEM_KEYS = frozenset({"itemId", "state"})

_UNSUPPORTED_CODES = frozenset({
    "unknown_command",
    "unsupported_operation",
    "not_implemented",
    "command_not_found",
    "unknown_subcommand",
    "unsupported",
    "desk_unsupported",
    "handler_missing",
    "not_installed",
})
_DENIED_CODES = frozenset({
    "unauthenticated",
    "device_not_paired",
    "unauthorized",
    "expired",
    "auth_expired",
    "token_expired",
    "unpaired",
    "revoked",
    "pairing_revoked",
    "not_logged_in",
    "forbidden",
    "scope_denied",
    "operation_not_allowed",
    "denied",
})
_NOT_FOUND_CODES = frozenset({"not_found"})
_REFUSED_CODES = frozenset({
    "desk_photo_confirmed",
    "desk_photo_running",
    "idempotency_conflict",
    "desk_photo_digest_mismatch",
    "desk_photo_image_gone",
    "invalid_arguments",
})
_UNCERTAIN_CODES = frozenset({"result_unknown"})
_OFFLINE_CODES = frozenset({
    "desk_photo_storage_full",
    "timeout",
    "retry_later",
    "rate_limited",
    "too_many_requests",
    "upstream_unavailable",
    "network_error",
    "connection_error",
    "service_unavailable",
})

_SAFE_ERROR_FALLBACKS: Mapping[str, str] = {
    "unauthenticated": "请先运行 phone_desk.py connect。",
    "device_not_paired": "这台电脑还没和策划台配对，请先在制作台设置里填配对码。",
    "expired": "制作台连接已过期，先运行 phone_desk.py connect。",
    "scope_denied": "当前配对没有照片操作权限。",
    "not_found": "策划台找不到这一趟记录。",
    "desk_photo_stale": "这一趟版本已更新，请先重新读取。",
    "desk_photo_confirmed": "这一趟已确认，不能再修改或覆盖。",
    "desk_photo_running": "这一趟正在执行，不能撤回。",
    "idempotency_conflict": "同一请求编号已用于其他内容。",
    "desk_photo_digest_mismatch": "图包摘要校验不一致，请重新发送。",
    "desk_photo_storage_full": "策划台存储空间不足，暂时无法接收。",
    "desk_photo_image_gone": "图包或上传暂存已过期清理。",
    "result_unknown": "远端处理结果未知，请稍后重试核对。",
    "invalid_arguments": "照片请求参数不符合冻结协议。",
}


def sanitize_error_say(raw_say: JsonValue, *, fallback: str = "策划台照片操作未完成。") -> str:
    """Return a clean user-facing Chinese error text with zero paths, IDs, album names, or image bytes."""
    if not isinstance(raw_say, str):
        return fallback
    cleaned = raw_say.strip()
    if not cleaned:
        return fallback
    if len(cleaned) > 200 or "\u0000" in cleaned or phone_pack._has_lone_surrogate(cleaned):
        return fallback
    if (
        phone_pack._EMBEDDED_PATH_RE.search(cleaned)
        or phone_pack._PHOTOS_ASSET_ID_RE.search(cleaned)
        or _BASE64_BLOB_RE.search(cleaned)
        or _FORBIDDEN_ERROR_TEXT_RE.search(cleaned)
    ):
        return fallback
    return cleaned


def _check_exact_keys(
    mapping: JsonValue,
    required: frozenset[str],
    *,
    optional: frozenset[str] = frozenset(),
    error_cls: type[DeskPortError],
    code: str,
    location: str,
) -> Mapping[str, JsonValue]:
    if not isinstance(mapping, Mapping):
        raise error_cls(f"{location}必须是对象。", code=code)
    actual = set(mapping.keys())
    if required - actual:
        raise error_cls(f"{location}缺少必填字段。", code=code)
    if actual - required - optional:
        raise error_cls(f"{location}包含不支持的字段。", code=code)
    return mapping


def _check_hex32(
    value: JsonValue,
    *,
    allow_none: bool = False,
    error_cls: type[DeskPortError],
    code: str,
    label: str,
) -> str | None:
    if value is None:
        if allow_none:
            return None
        raise error_cls(f"{label}不能为空。", code=code)
    if not isinstance(value, str) or not _HEX32_RE.fullmatch(value):
        raise error_cls(f"{label}必须是 32 位小写十六进制。", code=code)
    return value


def _check_clean_text(
    value: JsonValue,
    *,
    max_length: int,
    allow_none: bool = False,
    allow_empty: bool = False,
    error_cls: type[DeskPortError],
    code: str,
    label: str,
) -> str | None:
    if value is None:
        if allow_none:
            return None
        raise error_cls(f"{label}不能为空。", code=code)
    if not phone_pack._is_clean_text(value, max_length=max_length, allow_empty=allow_empty):
        raise error_cls(f"{label}格式不合法或包含受限内容。", code=code)
    return value


def _check_iso_tz(
    value: JsonValue,
    *,
    allow_none: bool,
    error_cls: type[DeskPortError],
    code: str,
    label: str,
) -> str | None:
    if value is None:
        if allow_none:
            return None
        raise error_cls(f"{label}不能为空。", code=code)
    if not isinstance(value, str) or not value.strip():
        raise error_cls(f"{label}必须是时间字符串。", code=code)
    if phone_pack._EMBEDDED_PATH_RE.search(value) or phone_pack._PHOTOS_ASSET_ID_RE.search(value):
        raise error_cls(f"{label}格式不合法。", code=code)
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        raise error_cls(f"{label}不是有效的 ISO 时间。", code=code) from None
    if parsed.tzinfo is None:
        raise error_cls(f"{label}必须包含时区信息。", code=code)
    return value


def _parse_jpeg_dimensions(raw: bytes) -> tuple[int, int] | None:
    if len(raw) < 4 or not raw.startswith(b"\xFF\xD8") or not raw.endswith(b"\xFF\xD9"):
        return None
    idx = 2
    end = len(raw) - 2
    while idx < end:
        if raw[idx] != 0xFF:
            return None
        while idx < end and raw[idx] == 0xFF:
            idx += 1
        if idx >= end:
            return None
        marker = raw[idx]
        idx += 1
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if marker == 0xDA:
            break
        if idx + 2 > end:
            return None
        seg_len = struct.unpack(">H", raw[idx:idx + 2])[0]
        if seg_len < 2 or idx + seg_len > len(raw):
            return None
        if marker in (0xC0, 0xC1, 0xC2, 0xC3):
            if seg_len < 7:
                return None
            height, width = struct.unpack(">HH", raw[idx + 3:idx + 7])
            if width > 0 and height > 0:
                return width, height
            return None
        idx += seg_len
    return None


def _validate_jpeg_b64(
    value: JsonValue,
    *,
    max_bytes: int,
    max_long_edge: int | None,
    label: str,
    cache: dict[tuple[str, int, int | None], tuple[int, str]],
) -> tuple[str, int, str]:
    if not isinstance(value, str) or not value:
        raise DeskRefused(f"{label}必须是标准 Base64。", code="invalid_arguments")
    cache_key = (value, max_bytes, max_long_edge)
    cached = cache.get(cache_key)
    if cached is not None:
        return value, cached[0], cached[1]
    max_b64_len = ((max_bytes + 2) // 3) * 4
    if len(value) > max_b64_len:
        raise DeskRefused(f"{label}超过大小上限。", code="invalid_arguments")
    if len(value) % 4 != 0 or not _STANDARD_BASE64_RE.fullmatch(value):
        raise DeskRefused(f"{label}不是规范的标准 Base64。", code="invalid_arguments")
    try:
        decoded = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise DeskRefused(f"{label}不是有效的 Base64 数据。", code="invalid_arguments") from None
    if not decoded or base64.b64encode(decoded).decode("ascii") != value:
        raise DeskRefused(f"{label}不是规范的标准 Base64。", code="invalid_arguments")
    if len(decoded) > max_bytes:
        raise DeskRefused(f"{label}超过字节上限。", code="invalid_arguments")
    dims = _parse_jpeg_dimensions(decoded)
    if dims is None:
        raise DeskRefused(f"{label}不是有效的 JPEG 小图。", code="invalid_arguments")
    if max_long_edge is not None and max(dims) > max_long_edge:
        raise DeskRefused(f"{label}长边超过 {max_long_edge} 像素。", code="invalid_arguments")
    sha = hashlib.sha256(decoded).hexdigest()
    cache[cache_key] = (len(decoded), sha)
    return value, len(decoded), sha


def validate_photo_batch_payload(payload: Mapping[str, JsonValue]) -> tuple[JsonRecord, str]:
    """Validate an outgoing photo pack against desk-phone-v1 and compute its canonical Q1 digest."""
    batch = _check_exact_keys(
        payload,
        _BATCH_REQUIRED_KEYS,
        optional=_BATCH_OPTIONAL_KEYS,
        error_cls=DeskRefused,
        code="invalid_arguments",
        location="照片批次",
    )
    batch_id = _check_hex32(
        batch["batchId"], error_cls=DeskRefused, code="invalid_arguments", label="批次编号"
    )
    assert batch_id is not None
    title = _check_clean_text(
        batch["title"],
        max_length=phone_pack.MAX_TITLE_LENGTH,
        error_cls=DeskRefused,
        code="invalid_arguments",
        label="批次标题",
    )
    assert title is not None

    source_kind = batch.get("sourceKind")
    if "sourceKind" in batch and source_kind not in (photos_triage.SOURCE_KIND_ICLOUD, photos_triage.SOURCE_KIND_FOLDER):
        raise DeskRefused("照片批次来源不支持。", code="invalid_arguments")

    raw_items = batch["items"]
    if not isinstance(raw_items, list):
        raise DeskRefused("照片批次 items 必须是数组。", code="invalid_arguments")
    if len(raw_items) > phone_pack.MAX_ITEMS_PER_BATCH:
        raise DeskRefused(f"单趟照片超过 {phone_pack.MAX_ITEMS_PER_BATCH} 张上限。", code="invalid_arguments")
    if "itemCount" in batch:
        declared = batch["itemCount"]
        if type(declared) is not int or declared != len(raw_items):
            raise DeskRefused("照片批次 itemCount 与条目数量不一致。", code="invalid_arguments")

    allow_empty_times = len(raw_items) == 0
    shot_from = _check_iso_tz(
        batch["shotFrom"],
        allow_none=allow_empty_times,
        error_cls=DeskRefused,
        code="invalid_arguments",
        label="开始时间",
    )
    shot_to = _check_iso_tz(
        batch["shotTo"],
        allow_none=allow_empty_times,
        error_cls=DeskRefused,
        code="invalid_arguments",
        label="结束时间",
    )

    seen_ids: set[str] = set()
    seen_ordinals: set[int] = set()
    jpeg_cache: dict[tuple[str, int, int | None], tuple[int, str]] = {}
    normalized_items: list[dict[str, Any]] = []
    digest_items: list[dict[str, Any]] = []
    total_image_bytes = 0

    for idx, raw_item in enumerate(raw_items, start=1):
        loc = f"第 {idx} 项照片"
        item = _check_exact_keys(
            raw_item, _ITEM_KEYS, optional=_ITEM_OPTIONAL_KEYS | _NAMING_KEYS | _PEOPLE_KEYS,
            error_cls=DeskRefused, code="invalid_arguments", location=loc,
        )
        item_id = _check_hex32(
            item["itemId"], error_cls=DeskRefused, code="invalid_arguments", label=f"{loc}编号"
        )
        assert item_id is not None
        if item_id in seen_ids:
            raise DeskRefused(f"{loc}编号重复。", code="invalid_arguments")
        seen_ids.add(item_id)

        ordinal = item["ordinal"]
        if type(ordinal) is not int or ordinal < 0:
            raise DeskRefused(f"{loc}序号必须是非负整数。", code="invalid_arguments")
        if ordinal in seen_ordinals:
            raise DeskRefused(f"{loc}序号重复。", code="invalid_arguments")
        seen_ordinals.add(ordinal)

        kind = item["kind"]
        if not isinstance(kind, str) or kind not in PHOTO_KINDS:
            raise DeskRefused(f"{loc}类型不支持。", code="invalid_arguments")
        tier = item["tier"]
        if not isinstance(tier, str) or tier not in PHOTO_TIERS:
            raise DeskRefused(f"{loc}分档不支持。", code="invalid_arguments")
        group = item["group"]
        if not isinstance(group, str) or group not in PHOTO_GROUPS:
            raise DeskRefused(f"{loc}分组不支持。", code="invalid_arguments")

        group_key = _check_clean_text(
            item["groupKey"],
            max_length=phone_pack.MAX_GROUP_KEY_LENGTH,
            allow_none=True,
            error_cls=DeskRefused,
            code="invalid_arguments",
            label=f"{loc}分组键",
        )
        keep_item_id = _check_hex32(
            item["keepItemId"],
            allow_none=True,
            error_cls=DeskRefused,
            code="invalid_arguments",
            label=f"{loc}保留项编号",
        )
        picture = item.get("picture")
        picture = _check_clean_text(
            picture.strip() if isinstance(picture, str) else picture,
            max_length=phone_pack.MAX_PICTURE_LENGTH,
            allow_none=True,
            error_cls=DeskRefused,
            code="invalid_arguments",
            label=f"{loc}画面短语",
        )
        picture_field = {"picture": picture} if picture is not None else {}

        raw_rule_id = item.get("ruleId")
        rule_id = _check_clean_text(
            raw_rule_id.strip() if isinstance(raw_rule_id, str) else raw_rule_id,
            max_length=phone_pack.MAX_ITEM_RULE_ID_LENGTH,
            allow_none=True,
            error_cls=DeskRefused,
            code="invalid_arguments",
            label=f"{loc}规矩编号",
        )
        rule_fields: dict[str, Any] = {}
        if rule_id is not None:
            rule_fields["ruleId"] = rule_id
        raw_rule_edition = item.get("ruleEdition")
        if raw_rule_edition is not None:
            if rule_id is None:
                raise DeskRefused(f"{loc}没有规矩编号时不能带规矩版号。", code="invalid_arguments")
            if type(raw_rule_edition) is not int or raw_rule_edition < 1:
                raise DeskRefused(f"{loc}规矩版号必须是正整数。", code="invalid_arguments")
            rule_fields["ruleEdition"] = raw_rule_edition
        raw_rule_text = item.get("ruleText")
        if raw_rule_text is not None:
            if rule_id is None:
                raise DeskRefused(f"{loc}没有规矩编号时不能带规矩说明。", code="invalid_arguments")
            rule_text = _check_clean_text(
                raw_rule_text.strip() if isinstance(raw_rule_text, str) else raw_rule_text,
                max_length=phone_pack.MAX_ITEM_RULE_TEXT_LENGTH,
                allow_none=False,
                error_cls=DeskRefused,
                code="invalid_arguments",
                label=f"{loc}规矩说明",
            )
            assert rule_text is not None
            rule_fields["ruleText"] = rule_text
        raw_event = item.get("event")
        event_text = _check_clean_text(
            raw_event.strip() if isinstance(raw_event, str) else raw_event,
            max_length=phone_pack.MAX_EVENT_LENGTH,
            allow_none=True,
            error_cls=DeskRefused,
            code="invalid_arguments",
            label=f"{loc}活动信息",
        )
        event_field = {"event": event_text} if event_text is not None else {}
        reason_text = _check_clean_text(
            item["reasonText"],
            max_length=phone_pack.MAX_REASON_TEXT_LENGTH,
            allow_empty=True,
            error_cls=DeskRefused,
            code="invalid_arguments",
            label=f"{loc}原因说明",
        )
        assert reason_text is not None
        judge = _check_clean_text(
            item["judge"],
            max_length=phone_pack.MAX_JUDGE_LENGTH,
            error_cls=DeskRefused,
            code="invalid_arguments",
            label=f"{loc}判断来源",
        )
        assert judge is not None

        raw_thumb = item["thumbJpeg"]
        raw_large = item["largeJpeg"]
        if raw_thumb is None or raw_large is None:
            if raw_thumb is not None or raw_large is not None:
                raise DeskRefused(f"{loc}看不了的图必须同时把缩略图和大图设为 null。", code="invalid_arguments")
            if tier not in ("keep", "cold"):
                raise DeskRefused(f"{loc}看不了的图分档必须为 keep 或 cold。", code="invalid_arguments")
            thumb_val: str | None = None
            large_val: str | None = None
            thumb_sha: str | None = None
            large_sha: str | None = None
        else:
            thumb_val, thumb_size, thumb_sha = _validate_jpeg_b64(
                raw_thumb,
                max_bytes=phone_pack.MAX_THUMB_BYTES,
                max_long_edge=None,
                label=f"{loc}缩略图",
                cache=jpeg_cache,
            )
            large_val, large_size, large_sha = _validate_jpeg_b64(
                raw_large,
                max_bytes=phone_pack.MAX_LARGE_BYTES,
                max_long_edge=phone_pack.MAX_LARGE_LONG_EDGE,
                label=f"{loc}大图",
                cache=jpeg_cache,
            )
            total_image_bytes += thumb_size + large_size
            if total_image_bytes > phone_pack.MAX_BATCH_IMAGE_BYTES:
                raise DeskRefused("本趟图片总大小超过 300 MB 上限。", code="invalid_arguments")

        unsure = item["unsure"]
        if type(unsure) is not bool:
            raise DeskRefused(f"{loc} unsure 必须是布尔值。", code="invalid_arguments")

        extra = {key: item[key] for key in _NAMING_KEYS if key in item}
        if extra:
            naming = extra.get("naming")
            lines = extra.get("info", [])
            try:
                if (not isinstance(naming, dict) or set(naming) != {"place", "event", "date", "time", "seq"}
                        or naming["seq"] is not None or tier == "keep"
                        or extra.get("dest") != phone_pack._resolve_dest(item, tier, {})
                        or not isinstance(lines, list) or phone_pack.clean_info(lines) != lines):
                    raise ValueError
                for key, value in naming.items():
                    if key != "seq" and value != "" and (value is None or phone_pack.clean_naming({key: value})[key] != value):
                        raise ValueError
            except ValueError:
                raise DeskRefused(f"{loc}命名、去处或信息无效。", code="invalid_arguments") from None
        if "people" in item:
            try:
                extra["people"] = people_wire.photo(item["people"], kind, tier)
            except ValueError:
                raise DeskRefused(f"{loc}人物字段无效。", code="invalid_arguments") from None
        normalized_items.append({
            "itemId": item_id,
            "ordinal": ordinal,
            "kind": kind,
            "tier": tier,
            "group": group,
            "groupKey": group_key,
            "keepItemId": keep_item_id,
            "reasonText": reason_text,
            **extra,
            **picture_field,
            **rule_fields,
            **event_field,
            "judge": judge,
            "thumbJpeg": thumb_val,
            "largeJpeg": large_val,
            "unsure": unsure,
        })
        digest_items.append({
            "itemId": item_id,
            "ordinal": ordinal,
            "kind": kind,
            "tier": tier,
            "group": group,
            "groupKey": group_key,
            "keepItemId": keep_item_id,
            "reasonText": reason_text,
            **extra,
            **picture_field,
            **rule_fields,
            **event_field,
            "judge": judge,
            "thumbSha256": thumb_sha,
            "largeSha256": large_sha,
            "unsure": unsure,
        })

    order = sorted(range(len(normalized_items)), key=lambda i: normalized_items[i]["ordinal"])
    sorted_items = [normalized_items[i] for i in order]
    sorted_digest_items = [digest_items[i] for i in order]

    batch_digest = phone_pack._compute_batch_digest(
        title=title,
        shot_from=shot_from,
        shot_to=shot_to,
        digest_items=sorted_digest_items,
        source_kind=source_kind,
    )
    normalized_batch = {
        "batchId": batch_id,
        "title": title,
        "shotFrom": shot_from,
        "shotTo": shot_to,
        "itemCount": len(sorted_items),
        "items": sorted_items,
        **({"sourceKind": source_kind} if source_kind is not None else {}),
    }
    return normalized_batch, batch_digest


def _has_rule_event_fields(batch: Mapping[str, JsonValue]) -> bool:
    return any(
        any(key in row for key in _ITEM_RULE_EVENT_KEYS)
        for row in batch.get("items") or ()
    )


def _has_four_tier_only_values(batch: Mapping[str, JsonValue]) -> bool:
    return any(
        row.get("tier") in _FOUR_TIER_ONLY_VALUES
        for row in batch.get("items") or ()
    )


def _strip_naming_fields(batch):
    return {**batch, "items": [
        {key: value for key, value in row.items() if key not in _NAMING_KEYS}
        for row in batch["items"]
    ]}


def _strip_rule_event_fields(batch: Mapping[str, JsonValue]) -> JsonRecord:
    stripped = dict(batch)
    stripped["items"] = []
    for row in batch["items"]:
        item = dict(row)
        for key in _ITEM_RULE_EVENT_KEYS:
            item.pop(key, None)
        stripped["items"].append(item)
    return stripped


def _legacy_photo_batch(
    batch: Mapping[str, JsonValue],
    *,
    fold_picture: bool = False,
    strip_rule_event: bool = True,
) -> JsonRecord:
    legacy = dict(batch)
    legacy.pop("sourceKind", None)
    legacy["items"] = []
    for row in batch["items"]:
        item = dict(row)
        picture = item.pop("picture", None)
        if strip_rule_event:
            for key in _ITEM_RULE_EVENT_KEYS:
                item.pop(key, None)
        if fold_picture and picture:
            combined = f'{picture}。{item["reasonText"]}'
            if len(combined) <= phone_pack.MAX_REASON_TEXT_LENGTH:
                item["reasonText"] = combined
        legacy["items"].append(item)
    return legacy


def _validate_album_summary(value: JsonValue, *, label: str) -> dict[str, int] | None:
    if value is None:
        return None
    obj = _check_exact_keys(
        value,
        _ALBUM_SUMMARY_KEYS,
        error_cls=DeskRefused,
        code="invalid_arguments",
        location=label,
    )
    out: dict[str, int] = {}
    for key in ("added", "skippedExisting", "skippedModified", "notFound", "total"):
        num = obj[key]
        if type(num) is not int or num < 0:
            raise DeskRefused(f"{label}统计字段必须是非负整数。", code="invalid_arguments")
        out[key] = num
    return out


def validate_photo_result_payload(payload: Mapping[str, JsonValue]) -> JsonRecord:
    """Validate an outgoing reportPhotoResult payload strictly against desk-phone-v1."""
    obj = _check_exact_keys(
        payload,
        _RESULT_KEYS,
        error_cls=DeskRefused,
        code="invalid_arguments",
        location="执行结果",
    )
    batch_id = _check_hex32(
        obj["batchId"], error_cls=DeskRefused, code="invalid_arguments", label="批次编号"
    )
    assert batch_id is not None
    decision_id = _check_hex32(
        obj["decisionId"], error_cls=DeskRefused, code="invalid_arguments", label="决定编号"
    )
    assert decision_id is not None
    status = obj["status"]
    if not isinstance(status, str) or status not in PHOTO_RESULT_STATUSES:
        raise DeskRefused("执行结果状态不支持。", code="invalid_arguments")

    album_good = _validate_album_summary(obj["albumGood"], label="albumGood")
    album_cut = _validate_album_summary(obj["albumCut"], label="albumCut")

    cut_expected = obj["cutExpectedCount"]
    if cut_expected is not None and (type(cut_expected) is not int or cut_expected < 0):
        raise DeskRefused("cutExpectedCount 必须是非负整数或 null。", code="invalid_arguments")

    raw_skipped = obj["skipped"]
    if not isinstance(raw_skipped, list):
        raise DeskRefused("skipped 必须是数组。", code="invalid_arguments")
    skipped: list[dict[str, str]] = []
    for idx, entry in enumerate(raw_skipped, start=1):
        row = _check_exact_keys(
            entry,
            _SKIPPED_ITEM_KEYS,
            error_cls=DeskRefused,
            code="invalid_arguments",
            location=f"skipped 第 {idx} 项",
        )
        item_id = _check_hex32(
            row["itemId"], error_cls=DeskRefused, code="invalid_arguments", label=f"skipped 第 {idx} 项编号"
        )
        assert item_id is not None
        reason = row["reason"]
        if not isinstance(reason, str) or reason not in PHOTO_SKIPPED_REASONS:
            raise DeskRefused(f"skipped 第 {idx} 项原因不支持。", code="invalid_arguments")
        skipped.append({"itemId": item_id, "reason": reason})

    raw_originals = obj["originals"]
    if not isinstance(raw_originals, list):
        raise DeskRefused("originals 必须是数组。", code="invalid_arguments")
    originals: list[dict[str, str]] = []
    for idx, entry in enumerate(raw_originals, start=1):
        row = _check_exact_keys(
            entry,
            _ORIGINAL_ITEM_KEYS,
            error_cls=DeskRefused,
            code="invalid_arguments",
            location=f"originals 第 {idx} 项",
        )
        item_id = _check_hex32(
            row["itemId"], error_cls=DeskRefused, code="invalid_arguments", label=f"originals 第 {idx} 项编号"
        )
        assert item_id is not None
        state = row["state"]
        if not isinstance(state, str) or state not in PHOTO_ORIGINAL_STATES:
            raise DeskRefused(f"originals 第 {idx} 项状态不支持。", code="invalid_arguments")
        originals.append({"itemId": item_id, "state": state})

    return {
        "batchId": batch_id,
        "decisionId": decision_id,
        "status": status,
        "albumGood": album_good,
        "albumCut": album_cut,
        "cutExpectedCount": cut_expected,
        "skipped": skipped,
        "originals": originals,
    }


def validate_send_receipt(data: JsonValue, *, expected_batch_id: str) -> JsonRecord:
    obj = _check_exact_keys(
        data,
        _SEND_RECEIPT_KEYS,
        error_cls=DeskUnreadable,
        code="invalid_send_receipt",
        location="发送回执",
    )
    batch_id = _check_hex32(
        obj["batchId"], error_cls=DeskUnreadable, code="invalid_send_receipt", label="发送回执批次编号"
    )
    if batch_id != expected_batch_id:
        raise DeskUnreadable("发送回执中的批次编号与发送的不一致。", code="mismatched_batch_id")
    revision = obj["revision"]
    if type(revision) is not int or revision < 1:
        raise DeskUnreadable("发送回执中的版本号不合法。", code="invalid_revision")
    state = obj["state"]
    if not isinstance(state, str) or state not in PHOTO_BATCH_STATES:
        raise DeskUnreadable("发送回执中的状态不合法。", code="invalid_state")
    return {"batchId": batch_id, "revision": revision, "state": state}


def validate_decisions_payload(data: JsonValue) -> list[JsonRecord]:
    obj = _check_exact_keys(
        data,
        frozenset({"batches"}),
        error_cls=DeskUnreadable,
        code="invalid_decisions",
        location="决定列表",
    )
    raw_batches = obj["batches"]
    if not isinstance(raw_batches, list):
        raise DeskUnreadable("决定列表 batches 必须是数组。", code="invalid_decisions")

    out: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for b_idx, raw_batch in enumerate(raw_batches, start=1):
        b_loc = f"决定列表第 {b_idx} 批"
        batch = _check_exact_keys(
            raw_batch,
            _DECISION_BATCH_KEYS,
            error_cls=DeskUnreadable,
            code="invalid_decisions",
            location=b_loc,
        )
        batch_id = _check_hex32(
            batch["batchId"], error_cls=DeskUnreadable, code="invalid_decisions", label=f"{b_loc}批次编号"
        )
        assert batch_id is not None
        decision_id = _check_hex32(
            batch["decisionId"], error_cls=DeskUnreadable, code="invalid_decisions", label=f"{b_loc}决定编号"
        )
        assert decision_id is not None
        pair = (batch_id, decision_id)
        if pair in seen_pairs:
            raise DeskUnreadable(f"{b_loc}出现重复的批次决定。", code="invalid_decisions")
        seen_pairs.add(pair)

        revision = batch["revision"]
        if type(revision) is not int or revision < 1:
            raise DeskUnreadable(f"{b_loc}版本号不合法。", code="invalid_decisions")
        raw_items = batch["items"]
        if not isinstance(raw_items, list):
            raise DeskUnreadable(f"{b_loc} items 必须是数组。", code="invalid_decisions")

        seen_item_ids: set[str] = set()
        items: list[dict[str, Any]] = []
        for i_idx, raw_item in enumerate(raw_items, start=1):
            i_loc = f"{b_loc}第 {i_idx} 项"
            item = _check_exact_keys(
                raw_item,
                _DECISION_ITEM_KEYS, optional=frozenset({"naming"}) | _PEOPLE_KEYS,
                error_cls=DeskUnreadable,
                code="invalid_decisions",
                location=i_loc,
            )
            item_id = _check_hex32(
                item["itemId"], error_cls=DeskUnreadable, code="invalid_decisions", label=f"{i_loc}编号"
            )
            assert item_id is not None
            if item_id in seen_item_ids:
                raise DeskUnreadable(f"{i_loc}编号重复。", code="invalid_decisions")
            seen_item_ids.add(item_id)

            tier = item["tier"]
            if not isinstance(tier, str) or tier not in PHOTO_TIERS:
                raise DeskUnreadable(f"{i_loc}分档取值不合法。", code="invalid_decisions")
            reason = _check_clean_text(
                item["reason"],
                max_length=200,
                allow_none=True,
                allow_empty=True,
                error_cls=DeskUnreadable,
                code="invalid_decisions",
                label=f"{i_loc}理由",
            )
            reviewed = item["reviewed"]
            if not isinstance(reviewed, str) or reviewed not in PHOTO_REVIEWED_MODES:
                raise DeskUnreadable(f"{i_loc}复核方式不合法。", code="invalid_decisions")
            to_edit = item["toEdit"]
            if type(to_edit) is not bool:
                raise DeskUnreadable(f"{i_loc} toEdit 必须是布尔值。", code="invalid_decisions")
            correction = {}
            if "people" in item:
                try:
                    correction["people"] = people_wire.answers(item["people"])
                except ValueError:
                    raise DeskUnreadable(f"{i_loc}人物答案无效。", code="invalid_decisions") from None
            if "naming" in item:
                try:
                    correction["naming"] = phone_pack.clean_naming(item["naming"])
                except ValueError as exc:
                    raise DeskUnreadable(f"{i_loc}{exc}", code="invalid_decisions") from None
            items.append({
                **correction,
                "itemId": item_id,
                "tier": tier,
                "reason": reason,
                "reviewed": reviewed,
                "toEdit": to_edit,
            })

        out.append({
            "batchId": batch_id,
            "decisionId": decision_id,
            "revision": revision,
            "items": items,
        })
    return out


def validate_rules_payload(data: JsonValue) -> list[dict[str, str]]:
    """Validate listPhotoRules response strictly without ever echoing rule text in errors."""
    obj = _check_exact_keys(
        data,
        frozenset({"rules"}),
        error_cls=DeskUnreadable,
        code="invalid_rules",
        location="判法列表",
    )
    raw_rules = obj["rules"]
    if not isinstance(raw_rules, list):
        raise DeskUnreadable("判法列表 rules 必须是数组。", code="invalid_rules")
    if len(raw_rules) > MAX_RULES_PER_ACCOUNT:
        raise DeskUnreadable("判法数量超过上限。", code="invalid_rules")

    out: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for idx, raw_rule in enumerate(raw_rules, start=1):
        loc = f"第 {idx} 条判法"
        rule = _check_exact_keys(
            raw_rule,
            _RULE_ITEM_KEYS,
            error_cls=DeskUnreadable,
            code="invalid_rules",
            location=loc,
        )
        rule_id = _check_hex32(
            rule["ruleId"], error_cls=DeskUnreadable, code="invalid_rules", label=f"{loc}编号"
        )
        assert rule_id is not None
        if rule_id in seen_ids:
            raise DeskUnreadable(f"{loc}编号重复。", code="invalid_rules")
        seen_ids.add(rule_id)

        text = _check_clean_text(
            rule["text"],
            max_length=MAX_RULE_TEXT_LENGTH,
            allow_empty=False,
            error_cls=DeskUnreadable,
            code="invalid_rules",
            label=f"{loc}内容",
        )
        assert text is not None
        created_at = _check_iso_tz(
            rule["createdAt"],
            allow_none=False,
            error_cls=DeskUnreadable,
            code="invalid_rules",
            label=f"{loc}时间",
        )
        assert created_at is not None
        out.append({"ruleId": rule_id, "text": text, "createdAt": created_at})
    return out


def validate_ok_receipt(data: JsonValue, *, location: str = "回执") -> JsonRecord:
    obj = _check_exact_keys(
        data,
        frozenset({"ok"}),
        error_cls=DeskUnreadable,
        code="invalid_receipt",
        location=location,
    )
    if obj["ok"] is not True:
        raise DeskUnreadable(f"{location}未返回 ok=true。", code="invalid_receipt")
    return {"ok": True}


def validate_whoami_payload(data: JsonValue) -> JsonRecord:
    if not isinstance(data, Mapping):
        raise DeskUnreadable("配对账号信息格式不合法。", code="invalid_whoami")

    def _req_str(key: str) -> str:
        val = data.get(key)
        if not isinstance(val, str) or not val.strip():
            raise DeskUnreadable(f"配对账号缺少有效字段 {key}。", code="invalid_whoami")
        if phone_pack._EMBEDDED_PATH_RE.search(val) or phone_pack._PHOTOS_ASSET_ID_RE.search(val):
            raise DeskUnreadable("配对账号信息包含非法内容。", code="invalid_whoami")
        return val.strip()

    tenant_id = _req_str("tenant_id")
    user_id = _req_str("user_id")
    grant_id = _req_str("grant_id")
    device_name = _req_str("device_name")
    expires_at = _req_str("expires_at")
    raw_scopes = data.get("scopes")
    if not isinstance(raw_scopes, list) or not all(isinstance(s, str) and s.strip() for s in raw_scopes):
        raise DeskUnreadable("配对账号权限列表不合法。", code="invalid_whoami")
    username = data.get("username")
    if username is not None and not isinstance(username, str):
        raise DeskUnreadable("配对账号用户名不合法。", code="invalid_whoami")

    return {
        "accountKey": f"{tenant_id}:{user_id}",
        "tenantId": tenant_id,
        "userId": user_id,
        "grantId": grant_id,
        "deviceName": device_name,
        "username": username.strip() if isinstance(username, str) and username.strip() else None,
        "scopes": list(raw_scopes),
        "expiresAt": expires_at,
    }


def _format_user_code(raw: JsonValue) -> str:
    if not isinstance(raw, str):
        raise DeskUnreadable("电脑端返回的核对码格式不合法。", code="invalid_login_waiting")
    compact = re.sub(r"[\s\-]+", "", raw.strip())
    if not re.fullmatch(r"[A-Za-z0-9]{6}", compact):
        raise DeskUnreadable("电脑端返回的核对码格式不合法。", code="invalid_login_waiting")
    return f"{compact[:3]} {compact[3:]}"


def _validate_login_url(raw: JsonValue) -> str:
    if not isinstance(raw, str):
        raise DeskUnreadable("电脑端返回的授权网址格式不合法。", code="invalid_login_waiting")
    url = raw.strip()
    if not url or not url.isprintable() or any(ch.isspace() for ch in url):
        raise DeskUnreadable("电脑端返回的授权网址格式不合法。", code="invalid_login_waiting")
    if not (url.startswith("https://") or url.startswith("http://")):
        raise DeskUnreadable("电脑端返回的授权网址格式不合法。", code="invalid_login_waiting")
    return url


def validate_login_studio_envelope(envelope: Mapping[str, JsonValue], returncode: int) -> JsonRecord:
    """Validate ``mediapilot login --studio --json`` waiting or connected response."""
    waiting = envelope.get("waiting")
    raw_data = envelope.get("data")
    data = raw_data if isinstance(raw_data, Mapping) else None
    has_waiting = (
        returncode == 4
        or isinstance(waiting, Mapping)
        or (data is not None and "user_code" in data and data.get("user_code") is not None)
    )
    if has_waiting:
        waiting_map = waiting if isinstance(waiting, Mapping) else {}
        url = _validate_login_url(waiting_map.get("url"))
        raw_code = data.get("user_code") if data is not None else None
        user_code = _format_user_code(raw_code)
        return {"state": "waiting", "url": url, "userCode": user_code}

    if data is None or envelope.get("ok") is not True or returncode != 0:
        raise DeskUnreadable("电脑端返回的制作台连接结果格式不合法。", code="invalid_login_response")
    account = validate_whoami_payload(data)
    return {"state": "connected", "account": account}


class PhonePort(DeskPort):
    """Strict paired-CLI adapter for ``photos {send,decisions,result,withdraw,rules}``, ``whoami --studio``, and ``login --studio``."""

    def _photo_timeout(self, default_seconds: float, override: float | None = None) -> float:
        if override is not None:
            return float(override)
        if self._timeout_override is not None:
            return self._timeout_override
        return default_seconds

    def _raise_footage_error(
        self,
        envelope: JsonRecord,
        returncode: int,
        next_steps: list[JsonRecord],
    ) -> None:
        raw_err = envelope.get("error")
        if not isinstance(raw_err, dict):
            raise DeskUnreadable("策划台报错格式不合法。", code="invalid_error", exit_code=returncode, next_steps=next_steps)
        code = str(raw_err.get("code") or "desk_error")
        fallback = _SAFE_ERROR_FALLBACKS.get(code, "策划台照片操作未完成。")
        raw_say = raw_err.get("say") if raw_err.get("say") is not None else raw_err.get("message")
        say = sanitize_error_say(raw_say, fallback=fallback)
        retry_val = raw_err.get("retry")
        retry = str(retry_val) if isinstance(retry_val, str) and retry_val else None
        raw_data = envelope.get("data")
        data = dict(raw_data) if isinstance(raw_data, dict) else None

        if code in _UNSUPPORTED_CODES:
            raise DeskUnsupported(
                SERVER_PHOTOS_UNSUPPORTED_MESSAGE,
                code=code,
                retry=retry,
                exit_code=returncode,
                data=data,
                next_steps=next_steps,
            )
        if code in _DENIED_CODES or returncode == 3 or retry == "login":
            raise DeskDenied(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)
        if code in _NOT_FOUND_CODES:
            raise DeskNotFound(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)
        if code == "desk_photo_stale":
            cur_rev: int | None = None
            raw_rev = None
            if data is not None and "currentRevision" in data:
                raw_rev = data.get("currentRevision")
            elif "currentRevision" in raw_err:
                raw_rev = raw_err.get("currentRevision")
            if raw_rev is not None:
                if type(raw_rev) is not int or raw_rev < 1:
                    raise DeskUnreadable("策划台返回的版本冲突信息不合法。", code="invalid_revision", exit_code=returncode)
                cur_rev = raw_rev
            raise DeskChanged(
                say,
                code=code,
                retry=retry or "reread",
                exit_code=returncode,
                data=data,
                next_steps=next_steps,
                current_version=cur_rev,
            )
        if code in _REFUSED_CODES:
            raise DeskRefused(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)
        if code in _UNCERTAIN_CODES:
            raise DeskUnreadable(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)
        if code in _OFFLINE_CODES or retry == "later":
            raise DeskAway(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)
        raise DeskFailed(say, code=code, retry=retry, exit_code=returncode, data=data, next_steps=next_steps)

    def ensure_photos_supported(self, *, timeout: float | None = None) -> frozenset[str]:
        """Probe ``--version --json`` via the shared DeskPort cache and verify ``desk_photos_v1``."""
        sig = _command_signature(self.command)
        status, caps, _ = self._probe_cli_capabilities(
            sig,
            timeout=self._photo_timeout(PHOTO_VERSION_TIMEOUT_SECONDS, timeout),
            cache_unreadable=False,
            timeout_message="检查电脑端版本超时，稍后再试。",
        )
        if status != "ok" or caps is None:
            # Raise DeskFailed (not DeskUnreadable) because send has not started yet:
            # phone_transfer treats DeskUnreadable as an uncertain post-send result.
            raise DeskFailed(VERSION_UNREADABLE_MESSAGE, code=VERSION_UNREADABLE_CODE)
        if PHOTOS_CAPABILITY not in caps:
            raise DeskUnsupported(DESKTOP_OUTDATED_MESSAGE, code=DESKTOP_OUTDATED_CODE)
        return caps

    def _run_photo(
        self,
        args: Sequence[str],
        *,
        payload: Mapping[str, JsonValue] | None = None,
        allow_waiting_exit: bool = False,
        timeout: float | None = None,
    ) -> tuple[JsonRecord, int]:
        if not args or args[0] not in {"photos", "whoami", "login"}:
            raise DeskUnsupported("照片通道禁止调用非照片命令。", code="unsupported_operation")
        if args[0] == "photos":
            capabilities = self.ensure_photos_supported(timeout=timeout)
            if tuple(args[1:2]) == ("send",) and payload is not None:
                if PHOTO_PEOPLE_CAPABILITY not in capabilities and any("people" in i for i in payload["items"]):
                    raise DeskUnsupported("请更新照片通道后再发送人物信息。", code="unsupported_operation")
                if PHOTO_NAMING_CAPABILITY not in capabilities:
                    payload = _strip_naming_fields(payload)
                has_four_tier = _has_four_tier_only_values(payload)
                has_rule_event = _has_rule_event_fields(payload)
                if (has_four_tier or has_rule_event) and PHOTO_FOUR_TIERS_CAPABILITY not in capabilities:
                    if has_four_tier:
                        raise DeskUnsupported(
                            SERVER_FOUR_TIER_UNSUPPORTED_MESSAGE,
                            code=SERVER_FOUR_TIER_UNSUPPORTED_CODE,
                        )
                    payload = _strip_rule_event_fields(payload)
                if PHOTO_SOURCE_CAPABILITY not in capabilities:
                    payload = _legacy_photo_batch(payload, fold_picture=True, strip_rule_event=False)
        # Reuse DeskPort._run subprocess execution, stdin piping, timeout process-group kill,
        # and strict JSON envelope checks. footage=True activates optional-subcommand unsupported
        # detection and routes error envelopes to this class's _raise_footage_error override.
        try:
            return super()._run(
                args,
                payload=payload,
                allow_waiting_exit=allow_waiting_exit,
                timeout=timeout,
                footage=True,
            )
        except DeskUnsupported as exc:
            if exc.code != "not_installed" and exc.code != DESKTOP_OUTDATED_CODE:
                if args[0] == "photos":
                    raise DeskUnsupported(
                        SERVER_PHOTOS_UNSUPPORTED_MESSAGE,
                        code=exc.code or "unsupported_operation",
                        retry=exc.retry,
                        exit_code=exc.exit_code,
                        data=exc.data,
                        next_steps=exc.next_steps,
                    ) from exc
                if args[0] in {"whoami", "login"}:
                    raise DeskUnsupported(
                        DESKTOP_OUTDATED_MESSAGE,
                        code=DESKTOP_OUTDATED_CODE,
                        retry=exc.retry,
                        exit_code=exc.exit_code,
                        data=exc.data,
                        next_steps=exc.next_steps,
                    ) from exc
            raise

    def whoami(self, *, timeout: float | None = None) -> JsonRecord:
        envelope, rc = self._run_photo(
            [*PHOTO_COMMANDS["whoami"], "--json"],
            timeout=self._photo_timeout(PHOTO_WHOAMI_TIMEOUT_SECONDS, timeout),
        )
        data = self._require_data(envelope, rc)
        return validate_whoami_payload(data)

    def login_studio(
        self,
        *,
        agent_dir: str | Path,
        name: str | None = "制作台",
        timeout: float | None = None,
    ) -> JsonRecord:
        raw_dir = str(agent_dir).strip()
        if not raw_dir or "\u0000" in raw_dir or not Path(raw_dir).is_absolute():
            raise DeskRefused("代理目录必须是有效的绝对路径。", code="invalid_arguments")
        args: list[str] = [*PHOTO_COMMANDS["login"], "--agent-dir", raw_dir]
        if isinstance(name, str) and name.strip():
            clean_name = name.strip()
            if "\u0000" in clean_name:
                raise DeskRefused("连接名称不合法。", code="invalid_arguments")
            args.extend(["--name", clean_name])
        args.append("--json")
        envelope, rc = self._run_photo(
            args,
            allow_waiting_exit=True,
            timeout=self._photo_timeout(PHOTO_LOGIN_TIMEOUT_SECONDS, timeout),
        )
        return validate_login_studio_envelope(envelope, rc)

    def send_photo_batch(
        self,
        pack: Mapping[str, JsonValue],
        *,
        expected_digest: str | None = None,
        timeout: float | None = None,
    ) -> JsonRecord:
        normalized, batch_digest = validate_photo_batch_payload(pack)
        if expected_digest is not None and expected_digest != batch_digest:
            raise DeskRefused("图包摘要与预期不一致，已拒绝发送。", code="desk_photo_digest_mismatch")
        envelope, rc = self._run_photo(
            [*PHOTO_COMMANDS["send"], "--json"],
            payload=normalized,
            timeout=self._photo_timeout(PHOTO_SEND_TIMEOUT_SECONDS, timeout),
        )
        data = self._require_data(envelope, rc)
        receipt = validate_send_receipt(data, expected_batch_id=normalized["batchId"])
        receipt["digest"] = batch_digest
        return receipt

    def list_photo_decisions(self, *, timeout: float | None = None) -> list[JsonRecord]:
        envelope, rc = self._run_photo(
            [*PHOTO_COMMANDS["decisions"], "--json"],
            timeout=self._photo_timeout(PHOTO_DECISIONS_TIMEOUT_SECONDS, timeout),
        )
        data = self._require_data(envelope, rc)
        return validate_decisions_payload(data)

    def list_photo_rules(self, *, timeout: float | None = None) -> list[dict[str, str]]:
        envelope, rc = self._run_photo(
            [*PHOTO_COMMANDS["rules"], "--json"],
            timeout=self._photo_timeout(PHOTO_RULES_TIMEOUT_SECONDS, timeout),
        )
        data = self._require_data(envelope, rc)
        return validate_rules_payload(data)

    def report_photo_result(
        self,
        result_payload: Mapping[str, JsonValue],
        *,
        timeout: float | None = None,
    ) -> JsonRecord:
        normalized = validate_photo_result_payload(result_payload)
        envelope, rc = self._run_photo(
            [*PHOTO_COMMANDS["result"], "--json"],
            payload=normalized,
            timeout=self._photo_timeout(PHOTO_RESULT_TIMEOUT_SECONDS, timeout),
        )
        data = self._require_data(envelope, rc)
        return validate_ok_receipt(data, location="上报结果回执")

    def withdraw_photo_batch(
        self,
        batch_id: str,
        *,
        timeout: float | None = None,
    ) -> JsonRecord:
        clean_id = _check_hex32(
            batch_id, error_cls=DeskRefused, code="invalid_arguments", label="批次编号"
        )
        assert clean_id is not None
        envelope, rc = self._run_photo(
            [*PHOTO_COMMANDS["withdraw"], clean_id, "--json"],
            timeout=self._photo_timeout(PHOTO_WITHDRAW_TIMEOUT_SECONDS, timeout),
        )
        data = self._require_data(envelope, rc)
        return validate_ok_receipt(data, location="撤回回执")


__all__ = [
    "PHOTO_BATCH_STATES",
    "PHOTO_COMMANDS",
    "PHOTO_GROUPS",
    "PHOTO_KINDS",
    "PHOTO_ORIGINAL_STATES",
    "PHOTO_RESULT_STATUSES",
    "PHOTO_REVIEWED_MODES",
    "PHOTO_SKIPPED_REASONS",
    "PHOTO_TIERS",
    "PhonePort",
    "sanitize_error_say",
    "validate_decisions_payload",
    "validate_login_studio_envelope",
    "validate_ok_receipt",
    "validate_photo_batch_payload",
    "validate_photo_result_payload",
    "validate_rules_payload",
    "validate_send_receipt",
    "validate_whoami_payload",
]

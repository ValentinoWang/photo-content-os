#!/usr/bin/env python3
"""Build a sanitized, two-tier JPEG phone-review pack from one triaged trip."""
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
import hashlib
import io
import json
import logging
import os
import re
import secrets
import struct
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageCms, ImageFile, ImageOps, UnidentifiedImageError

from intake import footage_probe, footage_tiers, photos_album_pull, photos_triage, trip_text
from media import path_inside
from runtime_paths import local_media_root


PACK_MAPPING_SCHEMA_VERSION = 1

_LOG = logging.getLogger(__name__)
# Pillow 图片解码可能抛出的窄异常：
# - UnidentifiedImageError: Image.open() 无法识别图片格式或文件头损坏
# - Image.DecompressionBombError: 像素数超 Pillow 防炸弹上限（非 OSError 子类）
# - OSError: 截断/损坏的图片流或 open/load 时的读盘失败
# - SyntaxError: PNG/JPEG/BMP 解析器遇到损坏块或标记
# - ValueError: 无效尺寸、模式、tile、EXIF 或色彩空间参数
# - EOFError: 截断图片流在读块时提前遇到文件尾
# - struct.error: 损坏或过短的二进制文件头/EXIF 字段解包失败
_IMAGE_DECODE_ERRORS = (
    UnidentifiedImageError,
    Image.DecompressionBombError,
    OSError,
    SyntaxError,
    ValueError,
    EOFError,
    struct.error,
)

MAX_ITEMS_PER_BATCH = 1500
MAX_BATCH_IMAGE_BYTES = 300 * 1024 * 1024
MAX_THUMB_BYTES = 61440
MAX_LARGE_BYTES = 300000
MAX_LARGE_LONG_EDGE = 1080
DEFAULT_THUMB_LONG_EDGE = 360

MAX_REASON_TEXT_LENGTH = 60
MAX_MODEL_REASON_LENGTH = 30
MAX_PICTURE_LENGTH = 30
MAX_ITEM_RULE_ID_LENGTH = 4
MAX_ITEM_RULE_TEXT_LENGTH = 120
MAX_EVENT_LENGTH = 30
MAX_TITLE_LENGTH = 80
MAX_GROUP_KEY_LENGTH = 64
MAX_JUDGE_LENGTH = 64
_UTC8 = timezone(timedelta(hours=8))
_RULE_EDITION_RE = re.compile(r"\Ar([1-9]\d*)\Z")

_LARGE_QUALITIES = (85, 80, 75, 70, 62, 55, 48, 40, 32, 25)
_LARGE_FALLBACK_EDGES = (960, 840, 720, 600, 480, 360)
_THUMB_QUALITIES = (78, 70, 62, 54, 46, 38, 30, 22)
_THUMB_FALLBACK_EDGES = (300, 240, 180, 120)

_HEX32_RE = re.compile(r"^[0-9a-f]{32}$")
_HEX32_INLINE_RE = re.compile(r"\b[0-9a-f]{32}\b", re.IGNORECASE)
_HEX64_INLINE_RE = re.compile(r"\b[0-9a-f]{64}\b", re.IGNORECASE)
_UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
_CONTROL_OR_NEWLINE_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u200b-\u200f\ufeff]")
_URL_RE = re.compile(
    r"(?:https?|ftp|file)://|www\.|[A-Za-z0-9-]+\.(?:com|cn|net|org|io|app|me|co|edu|gov|info|xyz|top|cc|vip|dev|ai)\b",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_FOUR_DIGITS_RE = re.compile(r"\d{4,}")
_EMBEDDED_PATH_RE = re.compile(
    r"(?:^|[\s'\"(])(?:/(?:Users|Volumes|private|var|tmp|home|etc|System|Library)/|[A-Za-z]:\\)"
)
_ANY_PATH_RE = re.compile(
    r"(?:(?:^|[\s'\"(])/(?:Users|Volumes|private|var|tmp|home|etc|System|Library|Applications|opt|usr|bin)/"
    r"|[A-Za-z]:\\"
    r"|\.\./"
    r"|~/"
    r"|(?:/[A-Za-z0-9_.-]+){2,}"
    r"|\b(?:DCIM|Users|Volumes|Pictures|Downloads|Desktop)/)"
)
_PHOTOS_ASSET_ID_RE = re.compile(r"(?:PHAsset|localIdentifier|/L0/001\b|folder:sha256:[0-9a-f]{64})", re.IGNORECASE)

_TIER_CN_TO_WIRE: Mapping[str, str] = {
    footage_tiers.TIER_CUT: "cut",
    footage_tiers.TIER_MAYBE: "keep",
    footage_tiers.TIER_BEST: "good",
}

_TIER4_CN_TO_WIRE: Mapping[str, str] = {
    photos_triage.TIER4_CUT: "cut",
    photos_triage.TIER4_COLD: "cold",
    photos_triage.TIER4_GOOD: "fine",
    photos_triage.TIER4_BEST: "good",
    footage_tiers.TIER_CUT: "cut",
    footage_tiers.TIER_MAYBE: "cold",
    footage_tiers.TIER_BEST: "good",
}

_REASON_CODE_TO_GROUP: Mapping[str, str] = {
    "duplicate": "dup",
    "blur": "blur",
    "dark": "dark",
    "accidental": "accidental",
}

_CUT_REASON_TEXT_WHITELIST: Mapping[str, str] = {
    "blur": "画面明显模糊",
    "dark": "画面几乎全黑",
    "accidental": "疑似误触拍摄",
    "short": "视频时长不足一秒",
    "corrupt": "素材读取异常",
}

_EXACT_SAFE_KEEP_DETAILS: Mapping[str, str] = {
    photos_triage.VIDEO_COVER_ONLY_DETAIL: "只看了视频封面，先留着",
    photos_triage.LIVE_PHOTO_COVER_UNCLEAR_DETAIL: "实况封面不清楚，动态可能有用",
    "预览图不足 800 像素，不按模糊判删。": "预览图偏小，不按模糊判删",
    "这天只有这一个": "当天只有这一张，先留着",
    photos_triage.PRIOR_SOURCE_FAVORITE: "你收藏过",
    photos_triage.PRIOR_SOURCE_MADE_ALBUM: "你修过或发过",
}


def _canonical_json_bytes(value: JsonValue) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _has_lone_surrogate(value: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)


def _is_clean_text(value: JsonValue, *, max_length: int, allow_empty: bool = False) -> bool:
    if not isinstance(value, str):
        return False
    if "\u0000" in value or _has_lone_surrogate(value):
        return False
    if any(ord(ch) < 0x20 for ch in value):
        return False
    if not allow_empty and not value.strip():
        return False
    if len(value) > max_length:
        return False
    if _EMBEDDED_PATH_RE.search(value) or _PHOTOS_ASSET_ID_RE.search(value):
        return False
    return True


def _normalize_iso_timestamp(raw: JsonValue) -> tuple[str | None, datetime | None]:
    if not isinstance(raw, str) or not raw.strip():
        return None, None
    text = raw.strip()
    if _EMBEDDED_PATH_RE.search(text):
        return None, None
    dt = photos_triage._parse_datetime(text)
    if dt is None:
        return None, None
    # Preserve timezone-aware ISO input verbatim if already timezone-aware, otherwise normalize with UTC.
    parse_src = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed_raw = datetime.fromisoformat(parse_src)
    except ValueError:
        return None, None
    if parsed_raw.tzinfo is None:
        return dt.astimezone(timezone.utc).isoformat(), dt
    return text, dt


def _pack_state_root(media_root: Path) -> Path:
    return media_root / ".desk-state" / "phone-packs"


def _trip_slot_key(triage_batch_id: str, trip_id: str) -> str:
    payload = f"{triage_batch_id}\0{trip_id}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:32]


def _load_existing_mapping(
    pack_root: Path,
    *,
    triage_batch_id: str,
    trip_id: str,
) -> tuple[JsonRecord | None, str | None]:
    """Load persisted private mapping for (triage_batch_id, trip_id), distinguishing missing vs unreadable."""
    trips_dir = pack_root / "trips"
    by_batch_dir = pack_root / "by-batch"
    slot_path = trips_dir / f"{_trip_slot_key(triage_batch_id, trip_id)}.json"

    if slot_path.is_symlink():
        return None, "pack_mapping_unreadable"
    if not slot_path.exists():
        return None, None
    if not path_inside(slot_path, trips_dir):
        return None, "pack_mapping_unreadable"

    try:
        slot_data = json.loads(slot_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "pack_mapping_unreadable"
    if not isinstance(slot_data, dict):
        return None, "pack_mapping_unreadable"
    if slot_data.get("schemaVersion") != PACK_MAPPING_SCHEMA_VERSION:
        return None, "pack_mapping_unreadable"
    if slot_data.get("triageBatchId") != triage_batch_id or slot_data.get("tripId") != trip_id:
        return None, "pack_mapping_unreadable"
    batch_id = slot_data.get("batchId")
    if not isinstance(batch_id, str) or not _HEX32_RE.fullmatch(batch_id):
        return None, "pack_mapping_unreadable"

    mapping_path = by_batch_dir / f"{batch_id}.json"
    if mapping_path.is_symlink() or not mapping_path.is_file() or not path_inside(mapping_path, by_batch_dir):
        return None, "pack_mapping_unreadable"

    try:
        mapping_data = json.loads(mapping_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "pack_mapping_unreadable"
    if not isinstance(mapping_data, dict):
        return None, "pack_mapping_unreadable"
    if mapping_data.get("schemaVersion") != PACK_MAPPING_SCHEMA_VERSION:
        return None, "pack_mapping_unreadable"
    if (
        mapping_data.get("batchId") != batch_id
        or mapping_data.get("triageBatchId") != triage_batch_id
        or mapping_data.get("tripId") != trip_id
    ):
        return None, "pack_mapping_unreadable"

    item_by_local = mapping_data.get("itemByLocalId")
    if not isinstance(item_by_local, dict):
        return None, "pack_mapping_unreadable"
    seen_item_ids: set[str] = set()
    for lid, iid in item_by_local.items():
        if not isinstance(lid, str) or not lid:
            return None, "pack_mapping_unreadable"
        if not isinstance(iid, str) or not _HEX32_RE.fullmatch(iid):
            return None, "pack_mapping_unreadable"
        if iid == batch_id or iid in seen_item_ids:
            return None, "pack_mapping_unreadable"
        seen_item_ids.add(iid)

    return mapping_data, None


def _fresh_hex32(exclude: set[str]) -> str:
    while True:
        cand = secrets.token_hex(16)
        if cand not in exclude:
            exclude.add(cand)
            return cand


def _resize_down(img: Image.Image, max_long_edge: int) -> Image.Image:
    w, h = img.size
    long_edge = max(w, h)
    if long_edge <= max_long_edge:
        return img
    scale = max_long_edge / float(long_edge)
    new_w = max(1, round(w * scale))
    new_h = max(1, round(h * scale))
    return img.resize((new_w, new_h), Image.Resampling.LANCZOS)


def _encode_jpeg_bounded(
    clean_rgb: Image.Image,
    *,
    max_long_edge: int,
    max_bytes: int,
    qualities: tuple[int, ...],
    fallback_edges: tuple[int, ...],
) -> bytes | None:
    edges = (max_long_edge,) + tuple(e for e in fallback_edges if e < max_long_edge)
    for edge in edges:
        resized = _resize_down(clean_rgb, edge)
        for q in qualities:
            buf = io.BytesIO()
            resized.save(buf, format="JPEG", quality=q, optimize=True, progressive=False)
            raw = buf.getvalue()
            if (
                len(raw) <= max_bytes
                and len(raw) >= 4
                and raw.startswith(b"\xFF\xD8")
                and raw.endswith(b"\xFF\xD9")
            ):
                return raw
    return None


def _reencode_preview_pair(path: Path) -> tuple[bytes, bytes] | None:
    """Decode preview strictly, bake EXIF orientation, strip all metadata, and encode thumb + large JPEG."""
    prev_truncated = ImageFile.LOAD_TRUNCATED_IMAGES
    try:
        ImageFile.LOAD_TRUNCATED_IMAGES = False
        with Image.open(path) as img:
            img.load()
            w, h = img.size
            if w <= 0 or h <= 0:
                return None
            transposed = ImageOps.exif_transpose(img)
            rgb = transposed.convert("RGB")
            profile = img.info.get("icc_profile")
            if profile:
                try:
                    source = ImageCms.ImageCmsProfile(io.BytesIO(profile))
                    rgb = ImageCms.profileToProfile(rgb, source, ImageCms.createProfile("sRGB"), outputMode="RGB")
                except (ImageCms.PyCMSError, OSError, TypeError, ValueError):
                    pass  # Keep the decoded pixels when the embedded profile is unusable.
            # Construct a fresh Image from raw RGB bytes so ZERO EXIF/GPS/XMP/ICC/COM metadata survives.
            clean_rgb = Image.frombytes("RGB", rgb.size, rgb.tobytes())
    except _IMAGE_DECODE_ERRORS as exc:
        _LOG.warning("preview image decode failed: %s", type(exc).__name__)
        return None
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = prev_truncated

    large_bytes = _encode_jpeg_bounded(
        clean_rgb,
        max_long_edge=MAX_LARGE_LONG_EDGE,
        max_bytes=MAX_LARGE_BYTES,
        qualities=_LARGE_QUALITIES,
        fallback_edges=_LARGE_FALLBACK_EDGES,
    )
    thumb_bytes = _encode_jpeg_bounded(
        clean_rgb,
        max_long_edge=DEFAULT_THUMB_LONG_EDGE,
        max_bytes=MAX_THUMB_BYTES,
        qualities=_THUMB_QUALITIES,
        fallback_edges=_THUMB_FALLBACK_EDGES,
    )
    if large_bytes is None or thumb_bytes is None:
        return None
    return thumb_bytes, large_bytes


def _item_kind(raw_item: Mapping[str, JsonValue]) -> str:
    if bool(raw_item.get("isLivePhoto", False)):
        return "live"
    if str(raw_item.get("mediaType") or "").lower() == "video":
        return "video"
    return "photo"


def _parse_rule_edition(version: JsonValue) -> int | None:
    if not isinstance(version, str):
        return None
    m = _RULE_EDITION_RE.fullmatch(version.strip())
    return int(m.group(1)) if m else None


def _load_rulebook_index(version: str | None = None) -> tuple[int, dict[str, Mapping[str, JsonValue]]]:
    from intake import photos_viewing

    book = photos_viewing._load_rulebook_module().load_batch_rulebook(version)
    edition = int(book["edition"])
    rules_by_id = {
        str(rule["id"]): rule
        for group in book.get("groups", ())
        for rule in group.get("rules", ())
    }
    return edition, rules_by_id


def _resolve_four_tier_rule_fields(
    raw_rule: JsonValue,
    *,
    batch_edition: int | None,
    current_edition: int,
    rules_by_id: Mapping[str, Mapping[str, JsonValue]],
) -> JsonRecord:
    if not isinstance(raw_rule, str):
        return {}
    rid = raw_rule.strip()
    if not rid or len(rid) > MAX_ITEM_RULE_ID_LENGTH or rid not in rules_by_id:
        return {}
    if not _is_clean_text(rid, max_length=MAX_ITEM_RULE_ID_LENGTH):
        return {}
    out: dict[str, Any] = {"ruleId": rid}
    if batch_edition is not None:
        out["ruleEdition"] = batch_edition
        if batch_edition == current_edition:
            rule = rules_by_id[rid]
            title = str(rule.get("title") or "").strip()
            body = str(rule.get("body") or "").strip()
            full = f"{title}：{body}" if (title and body) else (title or body)
            candidate = full if len(full) <= MAX_ITEM_RULE_TEXT_LENGTH else title
            if candidate and _is_clean_text(candidate, max_length=MAX_ITEM_RULE_TEXT_LENGTH):
                out["ruleText"] = candidate
    return out


def _resolve_four_tier_event(
    raw_creation_date: JsonValue,
    raw_place: JsonValue,
    *,
    forbidden_local_ids: set[str],
    excluded_albums: set[str],
) -> JsonRecord:
    _, dt = _normalize_iso_timestamp(raw_creation_date)
    if dt is None:
        return {}
    local_dt = dt.astimezone(_UTC8)
    date_part = f"{local_dt.month} 月 {local_dt.day} 日"
    from intake import photos_viewing

    place = photos_viewing._clean_place_name(raw_place)
    if (
        place
        and _is_clean_text(place, max_length=MAX_EVENT_LENGTH)
        and not any(ex and ex in place for ex in excluded_albums)
        and not any(fid and fid in place for fid in forbidden_local_ids)
    ):
        combined = f"{date_part} {place}"
        if len(combined) <= MAX_EVENT_LENGTH:
            return {"event": combined}
    return {"event": date_part}


def _resolve_default_title(
    selected_trip: str,
    shot_from: str | None,
    has_item_capture_dates: bool,
    shot_to: str | None = None,
) -> str:
    del selected_trip
    if not has_item_capture_dates or not isinstance(shot_from, str) or len(shot_from) < 10:
        return trip_text._default_trip_title("")
    m_from = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", shot_from[:10])
    if not m_from:
        return trip_text._default_trip_title("")
    y1, mo1, d1 = int(m_from.group(1)), int(m_from.group(2)), int(m_from.group(3))
    if isinstance(shot_to, str) and len(shot_to) >= 10:
        m_to = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", shot_to[:10])
        if m_to:
            y2, mo2, d2 = int(m_to.group(1)), int(m_to.group(2)), int(m_to.group(3))
            if (y1, mo1, d1) == (y2, mo2, d2):
                return f"{mo1} 月 {d1} 日"
            if (y1, mo1) == (y2, mo2):
                return f"{mo1} 月 {d1} 日到 {d2} 日"
            return f"{mo1} 月 {d1} 日到 {mo2} 月 {d2} 日"
    return f"{mo1} 月 {d1} 日"


def _sanitize_model_reason(
    raw: JsonValue,
    *,
    forbidden_local_ids: set[str],
    excluded_albums: set[str],
) -> str | None:
    """Validate a model reason or similarity label; return cleaned text or None to fall back."""
    if not isinstance(raw, str):
        return None
    if _has_lone_surrogate(raw) or _CONTROL_OR_NEWLINE_RE.search(raw):
        return None
    text = raw.strip()
    if not (1 <= len(text) <= MAX_MODEL_REASON_LENGTH):
        return None
    if (
        _EMBEDDED_PATH_RE.search(text)
        or _ANY_PATH_RE.search(text)
        or _PHOTOS_ASSET_ID_RE.search(text)
        or _URL_RE.search(text)
        or _EMAIL_RE.search(text)
        or _FOUR_DIGITS_RE.search(text)
        or _UUID_RE.search(text)
        or _HEX32_INLINE_RE.search(text)
        or _HEX64_INLINE_RE.search(text)
    ):
        return None
    if any(ex and ex in text for ex in excluded_albums):
        return None
    if any(fid and fid in text for fid in forbidden_local_ids):
        return None
    return text


def _resolve_whitelisted_reason(
    *,
    preview_state: str,
    is_screenshot: bool,
    kind: str,
    tier: str,
    group: str,
    is_dup_keeper: bool,
    dup_downgrade_reason: str | None,
    reason_code: str,
    reason_label: str = "",
    raw_detail: str,
    has_model: bool,
    model_allowed: bool = False,
    is_four_tier: bool = False,
    forbidden_local_ids: set[str] | None = None,
    excluded_albums: set[str] | None = None,
) -> str:
    """Generate reasonText using validated model reason / similarity reasonLabel, else closed boilerplate."""
    if preview_state == "unreadable":
        return "预览无法读取，默认保留"
    if preview_state == "missing":
        return "预览未获取，默认保留"
    if is_screenshot:
        return "截屏单独归组，先留着"
    if dup_downgrade_reason == "keeper_preview_unavailable":
        return "参考保留项预览不可读，先留着"
    if dup_downgrade_reason == "keeper_not_in_pack":
        return "参考保留项未纳入本趟，先留着"
    if raw_detail in _EXACT_SAFE_KEEP_DETAILS:
        return _EXACT_SAFE_KEEP_DETAILS[raw_detail]

    bad_ids = forbidden_local_ids or set()
    bad_albums = excluded_albums or set()

    if group == "dup":
        if is_dup_keeper:
            if has_model and model_allowed:
                cleaned = _sanitize_model_reason(
                    raw_detail,
                    forbidden_local_ids=bad_ids,
                    excluded_albums=bad_albums,
                )
                if cleaned is not None:
                    return cleaned
            return "重复组内优先保留实况照片" if kind == "live" else "重复组内建议保留这张"
        if (has_model and reason_label) or reason_label in {
            photos_triage.REASON_CLOSED_EYES_KEPT_OPEN,
            photos_triage.REASON_SAME_ACTION_KEPT_BETTER,
        }:
            cleaned = _sanitize_model_reason(
                reason_label,
                forbidden_local_ids=bad_ids,
                excluded_albums=bad_albums,
            )
            if cleaned is not None:
                return cleaned
        return "疑似重复，同组另有建议保留项"

    if has_model and model_allowed:
        cleaned = _sanitize_model_reason(
            raw_detail,
            forbidden_local_ids=bad_ids,
            excluded_albums=bad_albums,
        )
        if cleaned is not None:
            return cleaned

    if tier == "cut":
        if reason_code in _CUT_REASON_TEXT_WHITELIST:
            return _CUT_REASON_TEXT_WHITELIST[reason_code]
        return "模型建议删除" if has_model else "电脑初判建议删"
    if tier == "good":
        return "模型建议标为完美" if is_four_tier else "模型建议标为特别好"
    if tier == "fine":
        return "模型建议标为不错"
    if tier == "cold":
        return "模型建议冷处理" if has_model else "电脑初判先留着"
    return "模型建议先留着" if has_model else "电脑初判先留着"


@lru_cache(maxsize=1)
def _naming_rules():
    rules = json.loads(Path(__file__).with_name("desk_naming_rules.json").read_text(encoding="utf-8"))
    if rules["schemaVersion"] != "desk-naming-v1":
        raise ValueError("照片命名规则版本不匹配。")
    return rules


def clean_naming(value):
    """Validate a partial human correction, retaining explicit resets."""
    fields = {field["key"]: field for field in _naming_rules()["fields"]}
    if not isinstance(value, dict) or not value or value.keys() - fields.keys():
        raise ValueError("改名字段为空或无法识别。")
    result = {}
    for key, raw in value.items():
        field = fields[key]
        if raw is None:
            result[key] = None
            continue
        if key == "seq":
            valid = type(raw) is int and field["min"] <= raw <= field["max"]
        elif key in ("date", "time"):
            fmt = "%Y-%m-%d" if key == "date" else "%H:%M"
            try:
                datetime.strptime(raw, fmt)
                valid = len(raw) == len(field["format"]) and raw.isascii()
            except (TypeError, ValueError):
                valid = False
        else:
            if not isinstance(raw, str) or _CONTROL_OR_NEWLINE_RE.search(raw):
                raise ValueError(f'{field["label"]}必须是单行文字。')
            raw = raw.strip()
            valid = (_is_clean_text(raw, max_length=field["maxLength"])
                     and not any(c in raw for c in "<>/\\")
                     and not any(p.search(raw) for p in (_URL_RE, _EMAIL_RE, _ANY_PATH_RE, _UUID_RE)))
        if not valid:
            raise ValueError(f'{field["label"]}无效，请检查格式或清空后重试。')
        result[key] = raw
    return result


def _resolve_dest(item, tier, rules_by_id):
    rule = item.get("rule")
    matched = rules_by_id.get(rule.strip(), {}) if isinstance(rule, str) else {}
    dest = item.get("dest", matched.get("dest", "photo"))
    table = _naming_rules()["destByTier"].get(dest) if isinstance(dest, str) else None
    if not table or table.get(tier, table["*"]) != dest:
        _LOG.warning("照片去处与分档不符，已按照片处理")
        return "photo"
    return dest


def _info_has_blocked_path(line):
    # Exclude numeric dates only from the shared ASCII path check.
    without_dates = re.sub(r"(?<![\w/])\d+(?:/\d+){2,}(?![\w/.-])", " ", line)
    return (_ANY_PATH_RE.search(without_dates)
            or any(part.startswith("/") for part in line.replace("：", " ").replace(":", " ").split()))


def _info_has_relative_path(line):
    for token in re.findall(r"[^\s：，。；,;]+", line):
        if _URL_RE.search(token):
            continue
        segments = token.split("/")
        if len(segments) >= 3 and all(segments) and not all(s.isdecimal() for s in segments):
            return True
        if len(segments) == 2 and segments[0] and re.fullmatch(r".+\.\w+", segments[1]):
            return True
    return False


def clean_info(lines, forbidden_ids=()):
    chunks = []
    sensitive = ("密码", "验证码", "口令", "密钥", "卡号", "证件号", "身份证")
    for line in lines:
        if (not isinstance(line, str) or not line.strip() or _has_lone_surrogate(line)
                or any(p.search(line) for p in (_PHOTOS_ASSET_ID_RE, _UUID_RE, _HEX32_INLINE_RE, _HEX64_INLINE_RE))
                or any(lid and lid in line for lid in forbidden_ids)
                or _info_has_blocked_path(line)):
            continue
        parts = line.replace(":", "：").split("：")
        labels = parts[:-1] or parts
        if (_info_has_relative_path(line)
                or any(word in label for label in labels for word in sensitive)
                or re.search(r"\d{15}", line)):
            prefix = parts[0] + "：" if len(parts) > 1 and not re.search(r"\d{15}", parts[0]) else ""
            line = prefix + "没有抄录"
        chunks.extend(line[i:i + 200] for i in range(0, len(line), 200))
    if len(chunks) > 40:
        _LOG.warning("信息共 %d 条，仅发送前 40 条", len(chunks))
    return chunks[:40]


def _photo_context(item, forbidden_ids, excluded_albums):
    from intake.photos_viewing import _clean_place_name
    from media_ops.rename_media_file import _event_part, _photo_place

    data = item.get("info") if isinstance(item.get("info"), dict) else {}
    naming = dict(place="", event="", date="", time="", seq=None)
    place = _photo_place(data, item.get("place"))
    for key, text in (("place", place), ("event", _clean_place_name(data.get("event")))):
        if key == "place" and any(album and album in text for album in excluded_albums):
            continue
        if not text or any(lid and lid in text for lid in forbidden_ids):
            continue
        # Suppress machine identifiers in model output.
        if text.isascii() and "_" in text:
            continue
        try:
            naming[key] = clean_naming({key: _event_part(text) if key == "event" else text})[key]
        except ValueError:
            continue
    dt = photos_triage._parse_datetime(item.get("creationDate"))
    if dt:
        local = dt.astimezone(_UTC8)
        naming.update(date=local.date().isoformat(), time=local.strftime("%H:%M"))
    event = _resolve_four_tier_event(item.get("creationDate"), item.get("place"),
                                     forbidden_local_ids=forbidden_ids, excluded_albums=excluded_albums)
    return naming, event


def _naming_fields(item, tier, rules_by_id, forbidden_ids, naming):
    dest = _resolve_dest(item, tier, rules_by_id)
    info = item.get("info")
    lines = list(info) if isinstance(info, list) else []
    data = info if isinstance(info, dict) else {}
    if not isinstance(info, list) and dest in ("info_del", "info_keep"):
        for key, label in (("text", "文字"), ("numbers", "号码"), ("address", "地址")):
            values = data.get(key)
            for value in values if isinstance(values, list) else [values]:
                if isinstance(value, str) and value.strip():
                    lines.append(f"{label}：{value.strip()}")
    result = {"naming": naming, "dest": dest}
    # A truncated local object cannot serve as a complete transcription.
    if lines or not item.get("infoTruncated"):
        result["info"] = clean_info(lines, forbidden_ids)
    return result


def _compute_batch_digest(
    *,
    title: str,
    shot_from: str | None,
    shot_to: str | None,
    digest_items: list[JsonRecord],
    source_kind: str | None = None,
) -> str:
    sorted_items = sorted(digest_items, key=lambda x: x["ordinal"])
    payload = {
        **({"sourceKind": source_kind} if source_kind is not None else {}),
        "title": title,
        "shotFrom": shot_from,
        "shotTo": shot_to,
        "itemCount": len(sorted_items),
        "items": sorted_items,
    }
    return hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()


def build_pack(
    triage_batch_id: str,
    *,
    trip_id: str | None = None,
    title: str | None = None,
    media_root: str | Path | None = None,
    people_db: Path | None = None,
    people_state: Path | None = None,
    now_fn: Callable[[], datetime] = photos_triage._now_local,
) -> JsonRecord:
    """Build a sanitized phone-review pack for a single triaged trip and persist its private ID mapping."""
    if not photos_triage._validate_batch_id(triage_batch_id):
        return {"ok": False, "code": "invalid_argument", "message": "批次编号格式无效。"}
    if trip_id is not None and (not isinstance(trip_id, str) or not trip_id.strip()):
        return {"ok": False, "code": "invalid_argument", "message": "趟次编号格式无效。"}
    if title is not None and not _is_clean_text(title, max_length=MAX_TITLE_LENGTH):
        return {"ok": False, "code": "invalid_argument", "message": "批次标题格式无效或包含不允许的内容。"}

    root = local_media_root(media_root)
    vol_identity, vol_err = photos_album_pull.capture_volume_identity(root)
    if vol_err or vol_identity is None:
        return {
            "ok": False,
            "code": "disk_disconnected",
            "message": "素材盘未挂载或已断开连接，已停止打包。",
        }

    batch_dir = photos_triage._resolve_batch_dir(triage_batch_id, root)
    if batch_dir is None:
        return {"ok": False, "code": "invalid_argument", "message": "批次路径无效。"}
    if not batch_dir.is_dir():
        return {"ok": False, "code": "batch_not_found", "message": "找不到该分档批次。"}

    pack_root = _pack_state_root(root)
    try:
        photos_album_pull.verify_volume_identity(root, vol_identity)
        photos_triage._ensure_private_dir(pack_root)
        photos_triage._ensure_private_dir(pack_root / "trips")
        photos_triage._ensure_private_dir(pack_root / "by-batch")
    except OSError as exc:
        if photos_album_pull.is_disk_disconnected_error(exc, root):
            return {"ok": False, "code": "disk_disconnected", "message": "素材盘已断开连接，已停止打包。"}
        raise

    triage_lock_path = batch_dir / ".triage.lock"
    pack_lock_path = pack_root / ".pack.lock"

    with photos_album_pull.acquire_file_lock(triage_lock_path) as triage_acquired:
        if not triage_acquired:
            return {"ok": False, "code": "busy", "message": "该批次正在被另一个操作占用，请稍后再试。"}

        with photos_album_pull.acquire_file_lock(pack_lock_path) as pack_acquired:
            if not pack_acquired:
                return {"ok": False, "code": "busy", "message": "打包存储正在被另一个操作占用，请稍后再试。"}

            batch, batch_err = photos_triage._load_batch_file(batch_dir)
            if batch_err or batch is None:
                return {
                    "ok": False,
                    "code": batch_err or "batch_unreadable",
                    "message": "分档批次文件缺失或损坏，无法打包。",
                }

            batch_items = batch["items"]
            if not batch_items:
                return {"ok": False, "code": "batch_empty", "message": "该分档批次没有任何照片，无法打包。"}

            distinct_trips: list[str] = []
            for it in batch_items:
                if it.get("isScreenshot") is True:
                    continue
                if "tripId" in it and it["tripId"] is None:
                    continue
                tid = str(it.get("tripId") or "trip-undated")
                if tid not in distinct_trips:
                    distinct_trips.append(tid)

            if trip_id is None:
                if not distinct_trips:
                    return {
                        "ok": False,
                        "code": "no_packable_items",
                        "omitted": {
                            "excludedAlbum": 0,
                            "albumOwnershipUnreadable": 0,
                        },
                        "message": "本批次没有可打包的非截屏照片。",
                    }
                if len(distinct_trips) > 1:
                    return {
                        "ok": False,
                        "code": "trip_required",
                        "available_trips": distinct_trips,
                        "message": "该批次包含多趟，请指定要打包的单趟编号。",
                    }
                selected_trip = distinct_trips[0]
            else:
                selected_trip = trip_id.strip()
                if selected_trip not in distinct_trips:
                    return {
                        "ok": False,
                        "code": "trip_not_found",
                        "available_trips": distinct_trips,
                        "message": "该批次中找不到指定的趟次。",
                    }

            raw_model = str(batch.get("model_name") or "").strip()
            if not raw_model or raw_model == photos_triage.DEFAULT_MODEL_NAME:
                judge = photos_triage.DEFAULT_MODEL_NAME
                has_model = False
            else:
                if not _is_clean_text(raw_model, max_length=MAX_JUDGE_LENGTH):
                    return {"ok": False, "code": "batch_unreadable", "message": "批次中的模型名称格式无效。"}
                judge = raw_model
                has_model = True

            raw_excludes = batch.get("exclude_albums")
            excluded_albums: set[str] = set()
            if isinstance(raw_excludes, list):
                for name in raw_excludes:
                    if isinstance(name, str) and name.strip():
                        excluded_albums.add(name.strip())

            # Filter trip items strictly via shared photos_triage._select_trip_items.
            scoped_items = [
                it
                for it in batch_items
                if it.get("isScreenshot") is not True
                and not ("tripId" in it and it["tripId"] is None)
                and str(it.get("tripId") or "trip-undated") == selected_trip
            ]
            packable_raw, excluded_filtered_count, album_unreadable_count = photos_triage._select_trip_items(
                batch,
                selected_trip,
            )
            batch_source_kind = photos_triage.batch_source_kind(batch)
            forbidden_local_ids: set[str] = set()
            for it in scoped_items:
                lid_val = it.get("localIdentifier")
                if isinstance(lid_val, str) and lid_val:
                    forbidden_local_ids.add(lid_val)
                    if "/L0/" in lid_val:
                        stem = lid_val.split("/L0/", 1)[0]
                        if len(stem) >= 6:
                            forbidden_local_ids.add(stem)
                    elif photos_triage.is_folder_local_id(lid_val):
                        forbidden_local_ids.add(lid_val[len(photos_triage.FOLDER_ID_PREFIX):])
                raw_src_paths = it.get("sourcePaths")
                if isinstance(raw_src_paths, list):
                    for sp in raw_src_paths:
                        if isinstance(sp, str) and sp:
                            forbidden_local_ids.add(sp)

            if not packable_raw:
                if album_unreadable_count > 0:
                    return {
                        "ok": False,
                        "code": "album_ownership_unreadable",
                        "omitted": {
                            "excludedAlbum": excluded_filtered_count,
                            "albumOwnershipUnreadable": album_unreadable_count,
                        },
                        "message": "本趟照片相册归属无法判明，为防隐私泄出已拒绝打包。",
                    }
                return {
                    "ok": False,
                    "code": "no_packable_items",
                    "omitted": {
                        "excludedAlbum": excluded_filtered_count,
                        "albumOwnershipUnreadable": album_unreadable_count,
                    },
                    "message": "排除不可外传相册后本趟没有可打包的照片。",
                }

            if len(packable_raw) > MAX_ITEMS_PER_BATCH:
                return {
                    "ok": False,
                    "code": "batch_too_large",
                    "message": f"单趟照片数量超过 {MAX_ITEMS_PER_BATCH} 张上限。",
                }

            # Verify custom title does not match any excluded album or localIdentifier.
            if title is not None:
                clean_title = title.strip()
                if any(ex and ex in clean_title for ex in excluded_albums):
                    return {"ok": False, "code": "invalid_argument", "message": "批次标题包含受限内容。"}
                if any(it["localIdentifier"] in clean_title for it in scoped_items):
                    return {"ok": False, "code": "invalid_argument", "message": "批次标题包含受限内容。"}
            else:
                clean_title = ""

            # Load existing persisted mapping or allocate fresh independent random IDs.
            existing_mapping, map_err = _load_existing_mapping(
                pack_root,
                triage_batch_id=triage_batch_id,
                trip_id=selected_trip,
            )
            if map_err:
                return {
                    "ok": False,
                    "code": map_err,
                    "message": "已有私有编号映射文件损坏或不可读，已停止以免破坏编号稳定性。",
                }

            by_batch_dir = pack_root / "by-batch"
            used_ids: set[str] = set()
            if existing_mapping is not None:
                remote_batch_id = str(existing_mapping["batchId"])
                existing_item_by_local: dict[str, str] = dict(existing_mapping["itemByLocalId"])
                created_at = str(existing_mapping.get("createdAt") or now_fn().isoformat())
                used_ids.add(remote_batch_id)
                used_ids.update(existing_item_by_local.values())
            else:
                existing_batch_ids = {p.stem for p in by_batch_dir.glob("*.json") if _HEX32_RE.fullmatch(p.stem)}
                used_ids.update(existing_batch_ids)
                remote_batch_id = _fresh_hex32(used_ids)
                existing_item_by_local = {}
                created_at = now_fn().isoformat()

            item_id_by_local: dict[str, str] = {}
            for raw in packable_raw:
                lid = raw["localIdentifier"]
                if lid in existing_item_by_local:
                    item_id_by_local[lid] = existing_item_by_local[lid]
                else:
                    item_id_by_local[lid] = _fresh_hex32(used_ids)

            # Re-encode previews strictly from safe preview paths; track unreadable/missing items separately.
            preview_results: dict[str, tuple[str, bytes | None, bytes | None]] = {}
            probes_by_id: dict[str, dict[str, Any]] = {}
            issues: list[dict[str, Any]] = []
            thumb_total_bytes = 0
            large_total_bytes = 0

            if excluded_filtered_count > 0:
                issues.append({"code": "excluded_album_filtered", "count": excluded_filtered_count})
            if album_unreadable_count > 0:
                issues.append({"code": "album_ownership_unreadable", "count": album_unreadable_count})

            for ordinal, raw in enumerate(packable_raw, start=1):
                lid = raw["localIdentifier"]
                item_id = item_id_by_local[lid]
                preview_ok = raw.get("previewOk") is True
                preview_fname = raw.get("previewFilename")

                if not preview_ok or preview_fname is None:
                    preview_results[lid] = ("missing", None, None)
                    issues.append({"code": "preview_missing", "itemId": item_id, "ordinal": ordinal})
                    continue

                safe_path = photos_triage._safe_preview_path(batch_dir, preview_fname)
                if safe_path is None:
                    preview_results[lid] = ("unreadable", None, None)
                    issues.append({"code": "preview_unreadable", "itemId": item_id, "ordinal": ordinal})
                    continue
                if not safe_path.exists():
                    preview_results[lid] = ("missing", None, None)
                    issues.append({"code": "preview_missing", "itemId": item_id, "ordinal": ordinal})
                    continue
                if not safe_path.is_file():
                    preview_results[lid] = ("unreadable", None, None)
                    issues.append({"code": "preview_unreadable", "itemId": item_id, "ordinal": ordinal})
                    continue

                encoded = _reencode_preview_pair(safe_path)
                if encoded is None:
                    preview_results[lid] = ("unreadable", None, None)
                    issues.append({"code": "preview_unreadable", "itemId": item_id, "ordinal": ordinal})
                    continue

                thumb_raw, large_raw = encoded
                thumb_total_bytes += len(thumb_raw)
                large_total_bytes += len(large_raw)
                if thumb_total_bytes + large_total_bytes > MAX_BATCH_IMAGE_BYTES:
                    return {
                        "ok": False,
                        "code": "pack_too_large",
                        "message": "本趟图片总大小超过 300 MB 上限。",
                    }
                probe = footage_probe._probe_image_file(safe_path)
                if probe.get("probeStatus") == "ok":
                    probes_by_id[lid] = probe
                preview_results[lid] = ("ok", thumb_raw, large_raw)

            # Determine preliminary tiers and resolve valid duplicate clusters within this pack.
            is_four_tier = photos_triage.is_four_tier_batch(batch)
            batch_rule_edition = _parse_rule_edition(batch.get("judgePromptVersion")) if is_four_tier else None
            current_rule_edition, rules_by_id = _load_rulebook_index(f"r{batch_rule_edition}") if is_four_tier and batch_rule_edition is not None else (0, {})
            fallback_wire = "cold" if is_four_tier else "keep"
            tier_cn_to_wire = _TIER4_CN_TO_WIRE if is_four_tier else _TIER_CN_TO_WIRE
            packable_by_local = {it["localIdentifier"]: it for it in packable_raw}
            prelim_tier_by_local: dict[str, str] = {}
            for raw in packable_raw:
                lid = raw["localIdentifier"]
                p_state, _, _ = preview_results[lid]
                is_screenshot = bool(raw.get("isScreenshot", False))
                if p_state != "ok":
                    prelim_tier_by_local[lid] = fallback_wire
                    continue
                if is_screenshot:
                    prelim_tier_by_local[lid] = fallback_wire
                    continue
                mapped = tier_cn_to_wire.get(str(raw.get("suggestedTier") or ""), fallback_wire)
                is_prior_fav = raw.get("priorSource") == photos_triage.PRIOR_SOURCE_FAVORITE
                if mapped == "good" and not is_prior_fav and (not has_model or raw.get("modelAllowed") is not True):
                    mapped = fallback_wire
                prelim_tier_by_local[lid] = mapped

            valid_dup_keepers: set[str] = set()
            dup_keeper_for_local: dict[str, str] = {}
            dup_downgrade_by_local: dict[str, str] = {}

            for raw in packable_raw:
                lid = raw["localIdentifier"]
                p_state, _, _ = preview_results[lid]
                if p_state != "ok" or bool(raw.get("isScreenshot", False)):
                    continue
                if str(raw.get("reasonCode") or "") != "duplicate":
                    continue
                keep_lid = raw.get("keepAssetId")
                if not isinstance(keep_lid, str) or not keep_lid or keep_lid == lid or keep_lid not in packable_by_local:
                    dup_downgrade_by_local[lid] = "keeper_not_in_pack"
                    continue
                keeper_raw = packable_by_local[keep_lid]
                keeper_pstate, _, _ = preview_results[keep_lid]
                if (
                    keeper_pstate != "ok"
                    or bool(keeper_raw.get("isScreenshot", False))
                    or prelim_tier_by_local.get(keep_lid) == "cut"
                ):
                    dup_downgrade_by_local[lid] = "keeper_preview_unavailable"
                    continue
                valid_dup_keepers.add(keep_lid)
                dup_keeper_for_local[lid] = keep_lid

            # The destination depends on the final tier. The event and naming do not.
            contexts = {lid: _photo_context(raw, forbidden_local_ids, excluded_albums)
                        for lid, raw in packable_by_local.items()} if is_four_tier else {}
            projection = (existing_mapping or {}).get("people")
            if projection is not None and people_db is None:
                return {"ok": False, "code": "people_required", "message": "请沿用人物批次的发送入口。"}
            if people_db is not None:
                from intake import phone_people
                if not is_four_tier or batch_source_kind == photos_triage.SOURCE_KIND_FOLDER:
                    return {"ok": False, "code": "invalid_argument", "message": "人物题需要照片库的四档批次。"}
                try:
                    if projection is None:
                        projection = phone_people.project(
                            people_db, people_state or phone_people._state(), remote_batch_id, packable_by_local,
                            prelim_tier_by_local, dup_keeper_for_local, preview_results, dup_downgrade_by_local,
                            contexts, probes_by_id)
                    if projection.get("why"):
                        return {"ok": False, "code": "gallery_unavailable",
                                "message": projection["why"] + "，本人在不在不知道。"}
                    if set(projection["tiers"]) != set(packable_by_local):
                        raise ValueError
                    prelim_tier_by_local = projection["tiers"]
                    dup_keeper_for_local = projection["duplicates"]
                    valid_dup_keepers = set(dup_keeper_for_local.values())
                except (phone_people.DeskError, OSError, ValueError, KeyError, TypeError, AttributeError):
                    return {"ok": False, "code": "people_unreadable", "message": "名册或人物映射无法核对，未打包。"}

            # Assign a shared opaque groupKey to every member of each similarity group from find_similarity_groups.
            sim_candidates = [
                raw
                for raw in packable_raw
                if preview_results[raw["localIdentifier"]][0] == "ok"
                and not bool(raw.get("isScreenshot", False))
            ]
            sim_groups = photos_triage.find_similarity_groups(sim_candidates, probes_by_id)
            sim_group_key_by_local: dict[str, str] = {}
            for sim_group in sim_groups:
                dup_keepers_in_group = [g_lid for g_lid in sim_group if g_lid in valid_dup_keepers]
                if dup_keepers_in_group:
                    anchor_iid = item_id_by_local[dup_keepers_in_group[0]]
                    shared_gkey = f"dup_{anchor_iid[:12]}"
                else:
                    anchor_iid = item_id_by_local[sim_group[0]]
                    shared_gkey = f"sim_{anchor_iid[:12]}"
                for g_lid in sim_group:
                    sim_group_key_by_local[g_lid] = shared_gkey

            # Compute shotFrom / shotTo strictly from packable items (never from excluded items).
            dated_entries: list[tuple[datetime, str]] = []
            for raw in packable_raw:
                norm_iso, dt = _normalize_iso_timestamp(raw.get("creationDate"))
                if norm_iso is not None and dt is not None:
                    dated_entries.append((dt, norm_iso))
            dated_entries.sort(key=lambda pair: pair[0])

            has_item_capture_dates = bool(dated_entries)
            if has_item_capture_dates:
                shot_from: str | None = dated_entries[0][1]
                shot_to: str | None = dated_entries[-1][1]
            else:
                fb_from, _ = _normalize_iso_timestamp(batch.get("since"))
                fb_to, _ = _normalize_iso_timestamp(batch.get("until"))
                fb_created, _ = _normalize_iso_timestamp(batch.get("created_at"))
                fallback_ts = fb_created or now_fn().isoformat()
                shot_from = fb_from or fallback_ts
                shot_to = fb_to or shot_from

            batch_title = ""
            if batch_source_kind == photos_triage.SOURCE_KIND_FOLDER:
                raw_btitle = batch.get("title")
                if isinstance(raw_btitle, str) and _is_clean_text(raw_btitle, max_length=MAX_TITLE_LENGTH):
                    batch_title = raw_btitle.strip()

            resolved_title = clean_title or batch_title or _resolve_default_title(
                selected_trip,
                shot_from,
                has_item_capture_dates,
                shot_to=shot_to,
            )

            # Assemble outgoing frozen items, digest items, and private reverse-lookup records.
            pack_items: list[dict[str, Any]] = []
            digest_items: list[dict[str, Any]] = []
            private_items_by_item_id: dict[str, dict[str, Any]] = {}
            counts = (
                {"cut": 0, "cold": 0, "fine": 0, "good": 0, "total": 0}
                if is_four_tier
                else {"cut": 0, "keep": 0, "good": 0, "total": 0}
            )

            for ordinal, raw in enumerate(packable_raw, start=1):
                lid = raw["localIdentifier"]
                item_id = item_id_by_local[lid]
                p_state, thumb_raw, large_raw = preview_results[lid]
                kind = _item_kind(raw)
                is_screenshot = bool(raw.get("isScreenshot", False))
                reason_code = str(raw.get("reasonCode") or "")
                raw_detail = str(raw.get("detail") or "")

                tier = prelim_tier_by_local[lid]
                group = "none"
                group_key: str | None = None
                keep_item_id: str | None = None
                keep_asset_id_mapped: str | None = None
                is_dup_keeper = False
                dup_downgrade = dup_downgrade_by_local.get(lid)

                if p_state != "ok":
                    tier = fallback_wire
                    group = "none"
                elif is_screenshot:
                    tier = fallback_wire
                    group = "screenshot"
                elif dup_downgrade is not None:
                    tier = fallback_wire
                    group = "none"
                    group_key = sim_group_key_by_local.get(lid)
                elif lid in dup_keeper_for_local:
                    keep_lid = dup_keeper_for_local[lid]
                    keeper_iid = item_id_by_local[keep_lid]
                    group = "dup"
                    group_key = sim_group_key_by_local.get(lid) or f"dup_{keeper_iid[:12]}"
                    keep_item_id = keeper_iid
                    keep_asset_id_mapped = keep_lid
                elif lid in valid_dup_keepers:
                    is_dup_keeper = True
                    group = "dup"
                    group_key = sim_group_key_by_local.get(lid) or f"dup_{item_id[:12]}"
                    keep_item_id = item_id
                    keep_asset_id_mapped = lid
                else:
                    group = _REASON_CODE_TO_GROUP.get(reason_code, "none") if tier == "cut" else "none"
                    group_key = sim_group_key_by_local.get(lid)

                is_prior_fav = raw.get("priorSource") == photos_triage.PRIOR_SOURCE_FAVORITE
                if not has_model and tier == "good" and not is_prior_fav:
                    tier = fallback_wire

                reason_text = _resolve_whitelisted_reason(
                    preview_state=p_state,
                    is_screenshot=is_screenshot,
                    kind=kind,
                    tier=tier,
                    group=group,
                    is_dup_keeper=is_dup_keeper,
                    dup_downgrade_reason=dup_downgrade,
                    reason_code=reason_code,
                    reason_label=str(raw.get("reasonLabel") or ""),
                    raw_detail=raw_detail,
                    has_model=has_model,
                    model_allowed=bool(raw.get("modelAllowed") is True),
                    is_four_tier=is_four_tier,
                    forbidden_local_ids=forbidden_local_ids,
                    excluded_albums=excluded_albums,
                )
                if len(reason_text) > MAX_REASON_TEXT_LENGTH:
                    reason_text = reason_text[:MAX_REASON_TEXT_LENGTH]

                picture = _sanitize_model_reason(
                    raw.get("picture"),
                    forbidden_local_ids=forbidden_local_ids,
                    excluded_albums=excluded_albums,
                )
                naming, event_field = contexts.get(lid, ({}, {}))
                naming_fields = (_naming_fields(raw, tier, rules_by_id, forbidden_local_ids, naming)
                                 if is_four_tier else {})
                if projection and lid in projection["rows"]:
                    naming_fields["people"] = projection["rows"][lid]["wire"]
                picture_field = {"picture": picture} if picture is not None else {}
                if is_four_tier:
                    rule_fields = _resolve_four_tier_rule_fields(
                        raw.get("rule"),
                        batch_edition=batch_rule_edition,
                        current_edition=current_rule_edition,
                        rules_by_id=rules_by_id,
                    )
                else:
                    rule_fields = {}

                if p_state == "ok" and thumb_raw is not None and large_raw is not None:
                    thumb_b64: str | None = base64.b64encode(thumb_raw).decode("ascii")
                    large_b64: str | None = base64.b64encode(large_raw).decode("ascii")
                    thumb_sha: str | None = hashlib.sha256(thumb_raw).hexdigest()
                    large_sha: str | None = hashlib.sha256(large_raw).hexdigest()
                else:
                    thumb_b64 = None
                    large_b64 = None
                    thumb_sha = None
                    large_sha = None

                counts[tier] += 1
                counts["total"] += 1
                unsure = bool(
                    has_model
                    and raw.get("modelAllowed") is True
                    and p_state == "ok"
                    and not is_screenshot
                    and raw.get("unsure") is True
                )

                pack_items.append(
                    {
                        "itemId": item_id,
                        "ordinal": ordinal,
                        "kind": kind,
                        "tier": tier,
                        "group": group,
                        "groupKey": group_key,
                        "keepItemId": keep_item_id,
                        "reasonText": reason_text,
                        **naming_fields,
                        **picture_field,
                        **rule_fields,
                        **event_field,
                        "judge": judge,
                        "thumbJpeg": thumb_b64,
                        "largeJpeg": large_b64,
                        "unsure": unsure,
                    }
                )
                digest_items.append(
                    {
                        "itemId": item_id,
                        "ordinal": ordinal,
                        "kind": kind,
                        "tier": tier,
                        "group": group,
                        "groupKey": group_key,
                        "keepItemId": keep_item_id,
                        "reasonText": reason_text,
                        **naming_fields,
                        **picture_field,
                        **rule_fields,
                        **event_field,
                        "judge": judge,
                        "thumbSha256": thumb_sha,
                        "largeSha256": large_sha,
                        "unsure": unsure,
                    }
                )
                private_items_by_item_id[item_id] = {
                    "itemId": item_id,
                    "ordinal": ordinal,
                    "localIdentifier": lid,
                    "modificationDate": raw.get("modificationDate"),
                    "kind": kind,
                    "isLivePhoto": bool(raw.get("isLivePhoto", False)),
                    "isScreenshot": is_screenshot,
                    "suggestedTier": str(raw.get("suggestedTier") or footage_tiers.TIER_MAYBE),
                    "packTier": tier,
                    "group": group,
                    "groupKey": group_key,
                    "keepItemId": keep_item_id,
                    "keepAssetId": keep_asset_id_mapped,
                    "previewAvailable": p_state == "ok",
                    "unsure": unsure,
                }

            batch_digest = _compute_batch_digest(
                title=resolved_title,
                shot_from=shot_from,
                shot_to=shot_to,
                digest_items=digest_items,
                source_kind=batch_source_kind,
            )

            if projection and (existing_mapping or {}).get("people") and existing_mapping["digest"] != batch_digest:
                return {"ok": False, "code": "pack_changed", "message": "本趟内容已变，请新建批次。"}

            # Persist private mapping strictly locally (0700 dir / 0600 file).
            persisted_item_by_local = dict(existing_item_by_local)
            persisted_item_by_local.update(item_id_by_local)
            mapping_payload = {
                "schemaVersion": PACK_MAPPING_SCHEMA_VERSION,
                "batchId": remote_batch_id,
                "triageBatchId": triage_batch_id,
                "tripId": selected_trip,
                "sourceKind": batch_source_kind,
                **({"tierMode": "four"} if is_four_tier else {}),
                "title": resolved_title,
                "digest": batch_digest,
                "createdAt": created_at,
                "updatedAt": now_fn().isoformat(),
                "itemByLocalId": persisted_item_by_local,
                "itemsByItemId": private_items_by_item_id,
                **({"people": projection} if projection else {}),
            }
            slot_payload = {
                "schemaVersion": PACK_MAPPING_SCHEMA_VERSION,
                "triageBatchId": triage_batch_id,
                "tripId": selected_trip,
                "batchId": remote_batch_id,
            }
            mapping_path = by_batch_dir / f"{remote_batch_id}.json"
            slot_path = pack_root / "trips" / f"{_trip_slot_key(triage_batch_id, selected_trip)}.json"

            try:
                photos_album_pull.write_json_checked(
                    mapping_path,
                    mapping_payload,
                    media_root=root,
                    volume_identity=vol_identity,
                )
                os.chmod(mapping_path, 0o600)
                photos_album_pull.write_json_checked(
                    slot_path,
                    slot_payload,
                    media_root=root,
                    volume_identity=vol_identity,
                )
                os.chmod(slot_path, 0o600)
            except photos_album_pull.DiskDisconnectedError:
                return {
                    "ok": False,
                    "code": "disk_disconnected",
                    "message": "保存私有编号映射时素材盘已断开连接，已停止打包。",
                }
            except photos_album_pull.NoSpaceError:
                return {
                    "ok": False,
                    "code": "no_space",
                    "message": "保存私有编号映射时磁盘空间不足，已停止打包。",
                }

            pack_payload = {
                "batchId": remote_batch_id,
                "title": resolved_title,
                "sourceKind": batch_source_kind,
                "shotFrom": shot_from,
                "shotTo": shot_to,
                "itemCount": len(pack_items),
                "items": pack_items,
            }

            return {
                "ok": True,
                "code": "ok",
                "batchId": remote_batch_id,
                "digest": batch_digest,
                "triageBatchId": triage_batch_id,
                "tripId": selected_trip,
                "counts": counts,
                "pack": pack_payload,
                "mappingFile": str(mapping_path),
                "issues": issues,
                "omitted": {
                    "excludedAlbum": excluded_filtered_count,
                    "albumOwnershipUnreadable": album_unreadable_count,
                },
                "imageBytes": {
                    "thumbTotal": thumb_total_bytes,
                    "largeTotal": large_total_bytes,
                    "total": thumb_total_bytes + large_total_bytes,
                },
                "message": (
                    (
                        f"已打包 {counts['total']} 项（删除 {counts['cut']}，"
                        f"冷处理 {counts['cold']}，不错 {counts['fine']}，完美 {counts['good']}）。"
                    )
                    if is_four_tier
                    else (
                        f"已打包 {counts['total']} 项（建议删 {counts['cut']}，"
                        f"可能有用 {counts['keep']}，特别好 {counts['good']}）。"
                    )
                ),
            }

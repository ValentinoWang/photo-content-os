#!/usr/bin/env python3
"""Local photo library triage workflow: preview scan, append-only decisions, report, album-add apply, clean."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue


_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import argparse
import errno
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import time
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from atomic_write import write_json_atomic
from intake import footage_probe, footage_tiers, photos_album_pull, plan_inbox_batches
from media import path_inside, stable_json_hash
from runtime_paths import local_media_root


BATCH_SCHEMA_VERSION = 1
DECISION_SCHEMA_VERSION = 1
SOURCE_KIND_ICLOUD = "icloud_photos"
SOURCE_KIND_FOLDER = "local_folder"
VALID_SOURCE_KINDS = frozenset({SOURCE_KIND_ICLOUD, SOURCE_KIND_FOLDER})
FOLDER_ID_PREFIX = "folder:sha256:"
_FOLDER_ID_RE = re.compile(r"\Afolder:sha256:[0-9a-f]{64}\Z")
DEFAULT_SCAN_LIMIT = 200
TRIP_MERGE_TARGET_ITEMS = 60
TRIP_MERGE_MIN_TAIL_ITEMS = 20
PHONE_MIN_BEST_CAP = 3
ALLOWED_WRITE_ALBUMS = (footage_tiers.TIER_BEST, footage_tiers.TIER_CUT)
VALID_TIERS = frozenset(footage_tiers.VALID_TIERS)
TIER4_BEST = "完美"
TIER4_GOOD = "不错"
TIER4_COLD = "冷处理"
TIER4_CUT = "删除"
FOUR_TIERS = (TIER4_BEST, TIER4_GOOD, TIER4_COLD, TIER4_CUT)
VALID_FOUR_TIERS = frozenset(FOUR_TIERS)
ALL_VALID_TIERS = VALID_TIERS | VALID_FOUR_TIERS
TIER4_TO_DESK_TIER: Mapping[str, str] = {
    TIER4_BEST: footage_tiers.TIER_BEST,
    TIER4_GOOD: footage_tiers.TIER_MAYBE,
    TIER4_COLD: footage_tiers.TIER_MAYBE,
    TIER4_CUT: footage_tiers.TIER_CUT,
}
VALID_REVIEW_MODES = frozenset({"viewed", "batch"})
DEFAULT_MODEL_NAME = "local"
_CUT_APP_LOCK = ".cut-album.app.lock"
MIN_BLUR_CHECK_LONG_EDGE = 800
LIVE_PHOTO_COVER_UNCLEAR_DETAIL = "封面不清楚，动态可能有用"
VIDEO_COVER_ONLY_DETAIL = "只看了封面"
REASON_CLOSED_EYES_KEPT_OPEN = "有人闭眼，留了都睁眼的"
REASON_SAME_ACTION_KEPT_BETTER = "动作一样，留了更好的一张"
REASON_WHOLE_GROUP_UNQUALIFIED = "整组都不合格，整组都删"
PRIOR_SOURCE_FAVORITE = "你收藏过"
PRIOR_SOURCE_MADE_ALBUM = "你修过或发过"
VALID_SIMILARITY_EYES = frozenset({"都睁眼", "有人闭眼", "看不清", "没有人"})
_TIER_RANK_FOR_SIMILARITY = {
    footage_tiers.TIER_BEST: 0,
    TIER4_BEST: 0,
    TIER4_GOOD: 1,
    footage_tiers.TIER_MAYBE: 2,
    TIER4_COLD: 2,
    footage_tiers.TIER_CUT: 3,
    TIER4_CUT: 3,
}
_LIVE_PHOTO_SOFT_KEYWORDS = ("闭眼", "眨眼", "微糊", "糊了", "模糊", "虚焦", "失焦", "糊", "误触", "跑焦")
_BLUR_KEYWORDS = ("模糊", "微糊", "虚焦", "失焦", "糊了", "糊", "跑焦")
_HARD_DEFECT_REASON_CODES = frozenset({"blur", "dark", "short", "corrupt", "accidental"})
_HARD_MODEL_FLAWS = frozenset({"误拍", "糊", "挡住", "表情差", "构图差", "跑焦", "什么都体现不了"})
_ALTERNATIVE_DEPENDENT_FLAWS = frozenset({"闭眼", "没拍到人"})
_MODEL_DEFECT_KEYWORDS = (
    "模糊", "微糊", "虚焦", "失焦", "糊了", "糊",
    "全黑", "黑屏", "太暗", "纯黑",
    "误触", "太短", "不到 1 秒", "不到1秒", "打不开", "损坏", "坏了",
)

_BATCH_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SUBMISSION_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_PREVIEW_FILENAME_RE = re.compile(r"^preview_[0-9]+\.jpg$")
_CLEANABLE_PREVIEW_RE = re.compile(r"^preview_[0-9]+\.jpg(\.part)?$")
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_HELPER_PASS_THROUGH_ERRORS = frozenset({
    "unsupported_platform",
    "no_sign_identity",
    "sign_identity_missing",
    "sign_identity_unreadable",
    "sign_identity_query_failed",
    "build_failed",
    "codesign_failed",
    "codesign_verify_failed",
    "swiftc_missing",
    "source_missing",
    "helper_timeout",
    "previous_write_running",
    "helper_launch_failed",
    "helper_result_unreadable",
    "auth_timeout",
    "no_space",
    "space_unreadable",
    "busy",
    "dest_unwritable",
    "invalid_argument",
    "invalid_ids_file",
    "invalid_exclude_albums_file",
    "invalid_exclude_ids_file",
    "album_not_allowed",
    "album_ambiguous",
    "album_write_failed",
    "album_members_unreadable",
    "cut_album_not_empty",
    "readback_mismatch",
})


def _now_local() -> datetime:
    return datetime.now().astimezone()


def _triage_root(media_root: str | Path | None = None) -> Path:
    return local_media_root(media_root) / ".desk-state" / "photos-triage"


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)


def _validate_batch_id(batch_id: str) -> bool:
    if not isinstance(batch_id, str) or not _BATCH_ID_RE.fullmatch(batch_id):
        return False
    if ".." in batch_id:
        return False
    return True


def _resolve_batch_dir(batch_id: str, media_root: str | Path | None = None) -> Path | None:
    if not _validate_batch_id(batch_id):
        return None
    root = _triage_root(media_root)
    candidate = root / batch_id
    if not path_inside(candidate, root):
        return None
    return candidate


def _normalize_iso_bound(raw: str, *, is_end: bool) -> tuple[str | None, datetime | None]:
    if not isinstance(raw, str) or not raw.strip():
        return None, None
    text = raw.strip()
    if _DATE_ONLY_RE.fullmatch(text):
        suffix = "T23:59:59+00:00" if is_end else "T00:00:00+00:00"
        text = text + suffix
    parse_text = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(parse_text)
    except ValueError:
        return None, None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
        text = dt.isoformat()
    return text, dt


def _parse_datetime(raw: JsonValue) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


_UTC8 = timezone(timedelta(hours=8))


def archive_stem_for_item(
    item: Mapping[str, JsonValue],
    *,
    existing: Sequence[str] | None = None,
    burst: str | None = None,
) -> tuple[str, tuple[str, ...]]:
    """Return a read-only draft stem and the missing naming fields.

    The optional existing names are used only to allocate a sequence number.
    Only the picture phrase may contain a clearly visible race bib number.
    """
    from intake import photos_viewing
    from media_ops import rename_media_file

    dt = _parse_datetime(item.get("creationDate"))
    day = dt.astimezone(_UTC8).strftime("%Y%m%d") if dt is not None else ""

    info = item.get("info")
    info = info if isinstance(info, Mapping) else {}
    place = (photos_viewing._clean_place_name(item.get("place"))
             or photos_viewing._clean_place_name(info.get("place")))
    place_part = rename_media_file._part(place)
    event_part = rename_media_file._event_part(info.get("event"))
    raw_picture = item.get("picture")
    picture_part = rename_media_file._part(raw_picture) if isinstance(raw_picture, str) else ""
    missing = tuple(label for label, part in (
        ("缺日期", day), ("缺地点", place_part), ("缺事件", event_part), ("缺画面", picture_part),
    ) if not part)

    base = "_".join(filter(None, (day, place_part, event_part, picture_part)))
    if existing is None:
        return base, missing
    counts = rename_media_file._numbering(existing)
    return rename_media_file._allocate(counts, base, burst=burst, group_numbers={}), missing


def _safe_preview_path(batch_dir: Path, filename: JsonValue, *, allow_part: bool = False) -> Path | None:
    pattern = _CLEANABLE_PREVIEW_RE if allow_part else _PREVIEW_FILENAME_RE
    if not isinstance(filename, str) or not pattern.fullmatch(filename):
        return None
    if ".." in filename or "/" in filename or "\\" in filename:
        return None
    candidate = batch_dir / filename
    if candidate.is_symlink():
        return None
    if not path_inside(candidate, batch_dir):
        return None
    return candidate


def is_folder_local_id(value: JsonValue) -> bool:
    """Return True when value is a local-folder content-addressed identifier."""
    return isinstance(value, str) and bool(_FOLDER_ID_RE.fullmatch(value))


def batch_source_kind(batch: Mapping[str, JsonValue] | None) -> str:
    """Return normalized sourceKind for a batch payload (legacy batches default to icloud_photos)."""
    if not isinstance(batch, Mapping):
        return SOURCE_KIND_ICLOUD
    raw = batch.get("sourceKind")
    if raw == SOURCE_KIND_FOLDER:
        return SOURCE_KIND_FOLDER
    return SOURCE_KIND_ICLOUD


def _load_batch_file(batch_dir: Path) -> tuple[JsonRecord | None, str | None]:
    batch_path = batch_dir / "batch.json"
    if batch_path.is_symlink():
        return None, "batch_unreadable"
    if not batch_path.exists():
        return None, "batch_not_found"
    try:
        data = json.loads(batch_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "batch_unreadable"
    if not isinstance(data, dict):
        return None, "batch_unreadable"
    if type(data.get("schema_version")) is not int or data["schema_version"] != BATCH_SCHEMA_VERSION:
        return None, "batch_unreadable"
    if not isinstance(data.get("batch_id"), str) or data["batch_id"] != batch_dir.name:
        return None, "batch_unreadable"
    raw_source_kind = data.get("sourceKind")
    if raw_source_kind is not None and raw_source_kind not in VALID_SOURCE_KINDS:
        return None, "batch_unreadable"
    data.setdefault("sourceKind", SOURCE_KIND_ICLOUD)
    items = data.get("items")
    if not isinstance(items, list):
        return None, "batch_unreadable"
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("localIdentifier"), str) or not item["localIdentifier"]:
            return None, "batch_unreadable"
        item.setdefault("picture", "")
        item.setdefault("flaw", "")
    data.setdefault("judgePromptVersion", "")
    data.setdefault("judgePromptSha256", "")
    data.setdefault("judgeRulesSha256", "")
    return data, None


def _decision_fingerprint(row: Mapping[str, JsonValue]) -> str:
    return stable_json_hash({k: row[k] for k in (
        "submissionId", "localIdentifier", "modificationDate", "modelName", "suggestedTier",
        "suggestedReason", "humanTier", "overrideReason", "reviewMode",
    )} | {k: row[k] for k in ("shownTier", "toEdit", "naming") if k in row})


def _valid_phone_fields(row):
    if "naming" in row:
        from intake import phone_pack

        try:
            phone_pack.clean_naming(row["naming"])
        except ValueError:
            return False
    return (("shownTier" not in row or row["shownTier"] in tuple(ALL_VALID_TIERS))
            and ("toEdit" not in row or isinstance(row["toEdit"], bool)))


@dataclass
class _History:
    latest: dict[str, JsonRecord] = field(default_factory=dict)
    naming: dict[str, JsonRecord] = field(default_factory=dict)
    submissions: dict[str, tuple[Path, str, str]] = field(default_factory=dict)
    sequence: int = 0
    count: int = 0


def _read_history(batch_dir: Path, batch: Mapping[str, JsonValue]) -> _History | None:
    directory = batch_dir / "decisions"
    history = _History()
    items = {item["localIdentifier"]: item for item in batch["items"]}
    try:
        try:
            directory.lstat()
        except FileNotFoundError:
            return history
        if directory.is_symlink():
            return None
        for path in sorted(directory.iterdir()):
            if re.fullmatch(r"\.pending-[a-z0-9_]+\.tmp", path.name):
                continue  # A crash before rename leaves no committed decisions.
            match = re.fullmatch(r"([0-9]{6})-([0-9a-f]{32})\.json", path.name)
            if not match or path.is_symlink() or not path.is_file():
                return None
            sequence, sid = int(match[1]), match[2]
            if sequence <= history.sequence or sid in history.submissions:
                return None
            doc = json.loads(path.read_text(encoding="utf-8"))
            rows = doc["decisions"]
            if (doc["batchId"] != batch_dir.name or doc["submissionId"] != sid
                    or not isinstance(rows, list) or not isinstance(doc["recordedAt"], str)
                    or not doc["recordedAt"] or doc["submissionDigest"] != stable_json_hash(rows)):
                return None
            seen = set()
            for row in rows:
                lid = row["localIdentifier"]
                item = items[lid]
                if (not _valid_phone_fields(row) or lid in seen or row["batchId"] != batch_dir.name or row["submissionId"] != sid
                        or row["schema_version"] != DECISION_SCHEMA_VERSION
                        or row["modificationDate"] != item.get("modificationDate")
                        or row["suggestedTier"] != item["suggestedTier"] or row["suggestedTier"] not in ALL_VALID_TIERS
                        or row["humanTier"] not in ALL_VALID_TIERS or row["reviewMode"] not in VALID_REVIEW_MODES
                        or not all(isinstance(row[k], str) for k in (
                            "decidedAt", "modelName", "suggestedReason", "suggestedReasonCode", "overrideReason"))
                        or not row["modelName"] or not row["decidedAt"]
                        or row["basedOn"] != history.latest.get(lid, {}).get("decisionFingerprint")
                        or row["decisionFingerprint"] != _decision_fingerprint(row)):
                    return None
                seen.add(lid)
                if "naming" in row:
                    history.naming.setdefault(lid, {}).update(row["naming"])
                history.latest[lid] = row
            history.submissions[sid] = (path, doc["submissionDigest"], doc["recordedAt"])
            history.sequence = sequence
            history.count += len(rows)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    return history


def model_eligible_items(batch_or_items: Mapping[str, JsonValue] | Sequence[Mapping[str, JsonValue]]) -> list[JsonRecord]:
    """Return only batch items explicitly marked modelAllowed=True."""
    raw_items = batch_or_items.get("items", []) if isinstance(batch_or_items, Mapping) else batch_or_items
    if not isinstance(raw_items, Sequence) or isinstance(raw_items, (str, bytes)):
        return []
    return [dict(it) for it in raw_items if isinstance(it, Mapping) and it.get("modelAllowed") is True]


def _select_trip_items(
    batch: Mapping[str, JsonValue],
    trip_id: str,
) -> tuple[list[JsonRecord], int, int]:
    """Return (eligible_items, excluded_album_count, album_unreadable_count) for one trip.

    Single source of truth shared by phone_pack and apply_batch so excluded-album and
    album-ownership-unreadable items are never packed, never written to either album,
    never counted, and never deleted.
    """
    raw_excludes = batch.get("exclude_albums")
    excluded_albums: set[str] = set()
    if isinstance(raw_excludes, list):
        for name in raw_excludes:
            if isinstance(name, str) and name.strip():
                excluded_albums.add(name.strip())

    eligible: list[dict[str, Any]] = []
    excluded_count = 0
    unreadable_count = 0
    is_folder_batch = batch_source_kind(batch) == SOURCE_KIND_FOLDER

    for it in batch.get("items", []):
        if it.get("isScreenshot") is True:
            continue
        if "tripId" in it and it["tripId"] is None:
            continue
        if str(it.get("tripId") or "trip-undated") != trip_id:
            continue
        if is_folder_batch:
            eligible.append(it)
            continue
        albums_raw = it.get("albums")
        albums_readable = (
            it.get("albumsReadable") is True
            and isinstance(albums_raw, list)
            and all(isinstance(a, str) for a in albums_raw)
        )
        if not albums_readable:
            unreadable_count += 1
            continue
        in_excluded = bool(it.get("inExcludedAlbum")) or bool(set(albums_raw) & excluded_albums)
        if in_excluded:
            excluded_count += 1
            continue
        eligible.append(it)

    return eligible, excluded_count, unreadable_count


def _probe_image_dimensions(path: Path) -> tuple[int | None, int | None]:
    from PIL import Image, ImageOps

    try:
        with Image.open(path) as img:
            transposed = ImageOps.exif_transpose(img)
            w, h = transposed.size
            return int(w), int(h)
    except Exception:
        return None, None


def _stable_trip_id(asset_ids: Sequence[str]) -> str:
    """Derive a deterministic tripId solely from its member localIdentifiers."""
    sorted_ids = sorted({str(aid) for aid in asset_ids})
    digest = hashlib.sha256("\0".join(sorted_ids).encode("utf-8")).hexdigest()[:12]
    return f"trip-{digest}"


def _trip_start_sort_key(trip: Mapping[str, JsonValue]) -> tuple[datetime, list[str]]:
    dt = _parse_datetime(trip.get("captured_at_start"))
    if dt is None:
        dt = datetime.min.replace(tzinfo=timezone.utc)
    return (dt, sorted(str(aid) for aid in trip.get("asset_ids", [])))


def _plan_raw_trips(normal_items: Sequence[JsonRecord]) -> tuple[list[JsonRecord], list[str]]:
    """Run plan_inbox_batches.plan_batches on non-screenshots without merging."""
    if not normal_items:
        return [], []

    manifest_items: list[dict[str, Any]] = []
    for item in normal_items:
        lid = item["localIdentifier"]
        entry: dict[str, Any] = {
            "media_id": lid,
            "media_type": item.get("mediaType") or "image",
            "source_type": "icloud_photos",
        }
        cdate = item.get("creationDate")
        if isinstance(cdate, str) and cdate:
            entry["captured_at"] = cdate
        lat = item.get("latitude")
        lon = item.get("longitude")
        if (
            item.get("hasLocation")
            and isinstance(lat, (int, float))
            and not isinstance(lat, bool)
            and isinstance(lon, (int, float))
            and not isinstance(lon, bool)
            and math.isfinite(lat)
            and math.isfinite(lon)
        ):
            entry["gps_latitude"] = float(lat)
            entry["gps_longitude"] = float(lon)
        manifest_items.append(entry)

    manifest = {
        "manifest_version": 1,
        "items": manifest_items,
    }
    digest = hashlib.sha256(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    plan = plan_inbox_batches.plan_batches(manifest, manifest_sha256=digest)

    raw_dated_trips: list[dict[str, Any]] = []
    for b in plan["batches"]:
        asset_ids = [str(mid) for mid in b["media_ids"]]
        raw_dated_trips.append(
            {
                "trip_id": str(b["batch_id"]),
                "kind": "trip",
                "captured_at_start": b.get("captured_at_start"),
                "captured_at_end": b.get("captured_at_end"),
                "asset_ids": asset_ids,
            }
        )
    raw_dated_trips.sort(key=_trip_start_sort_key)

    pending = plan.get("pending_items") or []
    undated_ids: list[str] = []
    for p in pending:
        for mid in p.get("media_ids", []):
            undated_ids.append(str(mid))
    return raw_dated_trips, undated_ids


def _combine_trip_segments(segments: Sequence[Mapping[str, JsonValue]]) -> JsonRecord:
    asset_ids: list[str] = []
    start_best: tuple[datetime, str] | None = None
    end_best: tuple[datetime, str] | None = None
    for seg in segments:
        asset_ids.extend(str(aid) for aid in seg.get("asset_ids", []))
        raw_start = seg.get("captured_at_start")
        start_dt = _parse_datetime(raw_start)
        if start_dt is not None and (start_best is None or start_dt < start_best[0]):
            start_best = (start_dt, str(raw_start))
        raw_end = seg.get("captured_at_end")
        end_dt = _parse_datetime(raw_end)
        if end_dt is not None and (end_best is None or end_dt > end_best[0]):
            end_best = (end_dt, str(raw_end))
    return {
        "kind": "trip",
        "captured_at_start": start_best[1] if start_best is not None else None,
        "captured_at_end": end_best[1] if end_best is not None else None,
        "asset_ids": asset_ids,
    }


def _group_trips(
    raw_items: Sequence[JsonRecord],
    *,
    source_kind: str = SOURCE_KIND_ICLOUD,
) -> tuple[list[JsonRecord], dict[str, str]]:
    """Reuse plan_inbox_batches.plan_batches and merge small consecutive trips; screenshots stay out of all trips.

    For local_folder batches, all non-screenshot items in the batch form a single trip ordered chronologically.
    """
    normal_items = [it for it in raw_items if not bool(it.get("isScreenshot", False))]
    if source_kind == SOURCE_KIND_FOLDER:
        if not normal_items:
            return [], {}
        ordered = sorted(
            normal_items,
            key=lambda it: (
                _parse_datetime(it.get("creationDate")) or datetime.min.replace(tzinfo=timezone.utc),
                str(it["localIdentifier"]),
            ),
        )
        asset_ids = [str(it["localIdentifier"]) for it in ordered]
        dated = [
            (_parse_datetime(it.get("creationDate")), str(it["creationDate"]))
            for it in ordered
            if isinstance(it.get("creationDate"), str) and _parse_datetime(it.get("creationDate")) is not None
        ]
        dated.sort(key=lambda pair: pair[0])  # type: ignore[arg-type]
        trip_id = _stable_trip_id(asset_ids)
        trips = [
            {
                "trip_id": trip_id,
                "kind": "trip" if dated else "undated",
                "captured_at_start": dated[0][1] if dated else None,
                "captured_at_end": dated[-1][1] if dated else None,
                "asset_ids": asset_ids,
            }
        ]
        trip_by_asset = {aid: trip_id for aid in asset_ids}
        return trips, trip_by_asset

    raw_dated_trips, undated_ids = _plan_raw_trips(normal_items)

    merged_groups: list[list[dict[str, Any]]] = []
    current_group: list[dict[str, Any]] = []
    current_count = 0
    for seg in raw_dated_trips:
        if current_group and current_count >= TRIP_MERGE_TARGET_ITEMS:
            merged_groups.append(current_group)
            current_group = []
            current_count = 0
        current_group.append(seg)
        current_count += len(seg["asset_ids"])
    if current_group:
        merged_groups.append(current_group)

    merged_trips = [_combine_trip_segments(group) for group in merged_groups]
    if len(merged_trips) >= 2 and len(merged_trips[-1]["asset_ids"]) < TRIP_MERGE_MIN_TAIL_ITEMS:
        tail = merged_trips.pop()
        merged_trips[-1] = _combine_trip_segments([merged_trips[-1], tail])

    if undated_ids:
        sorted_undated = sorted(set(undated_ids))
        if merged_trips:
            merged_trips[-1]["asset_ids"].extend(sorted_undated)
        else:
            merged_trips.append(
                {
                    "kind": "undated",
                    "captured_at_start": None,
                    "captured_at_end": None,
                    "asset_ids": sorted_undated,
                }
            )

    trips: list[dict[str, Any]] = []
    trip_by_asset: dict[str, str] = {}
    for merged in merged_trips:
        asset_ids = merged["asset_ids"]
        trip_id = _stable_trip_id(asset_ids)
        trips.append(
            {
                "trip_id": trip_id,
                "kind": merged["kind"],
                "captured_at_start": merged["captured_at_start"],
                "captured_at_end": merged["captured_at_end"],
                "asset_ids": asset_ids,
            }
        )
        for aid in asset_ids:
            trip_by_asset[aid] = trip_id

    return trips, trip_by_asset


def _has_similarity_facts(opinion: JsonValue) -> bool:
    if not isinstance(opinion, Mapping):
        return False
    eyes = opinion.get("eyes")
    action = opinion.get("action")
    sure = opinion.get("sure")
    return (
        eyes in VALID_SIMILARITY_EYES
        and isinstance(action, str)
        and bool(action.strip())
        and isinstance(sure, bool)
    )


def _is_model_hard_defect(item: Mapping[str, JsonValue], opinion: Mapping[str, JsonValue] | None) -> bool:
    """True when model opinion confirms a hard defect (flaw field first, reason keywords as supplement)."""
    if not isinstance(opinion, Mapping):
        return False
    if not _tier_is_cut(opinion.get("tier")) or opinion.get("uncertain") is True:
        return False
    if opinion.get("recheckConsistent") is False:
        return False
    if item.get("isLivePhoto"):
        return False
    flaw = str(opinion.get("flaw") or item.get("flaw") or "").strip()
    op_reason = str(opinion.get("reason") or "")
    is_blur_only = (flaw in ("糊", "跑焦")) or (not flaw and any(tok in op_reason for tok in _BLUR_KEYWORDS))
    jlong = item.get("judgedImageLongEdge")
    if is_blur_only and isinstance(jlong, int) and jlong < MIN_BLUR_CHECK_LONG_EDGE:
        return False
    media_type = str(item.get("mediaType") or "image").lower()
    if media_type == "video" and (
        flaw in ("糊", "跑焦")
        or any(tok in op_reason for tok in ("模糊", "微糊", "虚焦", "失焦", "糊了", "糊", "跑焦", "全黑", "黑屏", "太暗", "纯黑"))
    ):
        return False
    if flaw in _HARD_MODEL_FLAWS:
        return True
    if flaw == "无":
        return False
    return any(tok in op_reason for tok in _MODEL_DEFECT_KEYWORDS)


def _has_hard_defect(item: Mapping[str, JsonValue], opinion: Mapping[str, JsonValue] | None) -> bool:
    """True for local machine hard defects or confirmed model hard defects (flaw first)."""
    if item.get("reasonCode") in _HARD_DEFECT_REASON_CODES and _tier_is_cut(item.get("suggestedTier")):
        return True
    if _is_model_hard_defect(item, opinion):
        return True
    if opinion is None and _tier_is_cut(item.get("suggestedTier")) and item.get("flaw") in _HARD_MODEL_FLAWS:
        return True
    return False


def _has_alternative_dependent_defect(item: Mapping[str, JsonValue], opinion: Mapping[str, JsonValue] | None) -> bool:
    """True when item has 闭眼 or 没拍到人."""
    if item.get("flaw") in _ALTERNATIVE_DEPENDENT_FLAWS:
        return True
    if isinstance(opinion, Mapping):
        if str(opinion.get("flaw") or "") in _ALTERNATIVE_DEPENDENT_FLAWS:
            return True
        if opinion.get("eyes") == "有人闭眼":
            return True
    return False


def _is_qualified_alternative(item: Mapping[str, JsonValue], opinion: Mapping[str, JsonValue] | None) -> bool:
    """True when item is healthy enough to serve as a qualified alternative for a sibling."""
    if item.get("previewOk") is False:
        return False
    if _has_hard_defect(item, opinion):
        return False
    if _has_alternative_dependent_defect(item, opinion):
        return False
    if _tier_is_cut(item.get("suggestedTier")) and item.get("reasonCode") != "duplicate":
        return False
    return True


def resolve_similarity_group(members: Sequence[Mapping[str, JsonValue]]) -> dict[str, JsonRecord]:
    """Pure decision function for one similarity group using model-reported facts and scores.

    Ruling 4:
    - Uncertain members (sure is not True, uncertain is True, or missing valid facts) never participate
      and never force others to cut; explicit unsure members are marked unsure=True.
    - Confident members are partitioned by action; different actions are judged independently.
    - Within the same action, qualified (non-closed, non-no-person, non-hard-defect, non-cut) members
      outrank defective ones; then rank by open eyes -> tier -> score -> Live Photo -> sharpness -> order.
    - When at least one qualified member exists: keep the best one, cut all losers (hard defects keep
      their own cut with keepAssetId=None; closed/no-person/ordinary duplicate losers are cut with
      rule='删3' and keepAssetId=winner).
    - When NO member in an action bucket is qualified (all closed, no-person, or hard-defect, and sure):
      cut ALL members with rule='删4' and keepAssetId=None.
    """
    results: dict[str, dict[str, Any]] = {}
    by_action: dict[str, list[Mapping[str, Any]]] = {}

    for m in members:
        mid = str(m["id"])
        explicit_unsure = m.get("sure") is False or m.get("uncertain") is True
        if not _has_similarity_facts(m) or m.get("sure") is not True or m.get("uncertain") is True:
            results[mid] = {
                "decision": "keep",
                "keepAssetId": None,
                "reasonLabel": "",
                "reasonCode": "",
                "rule": "",
                "capTier": None,
                "unsure": explicit_unsure,
            }
            continue
        action_key = str(m["action"]).strip().upper()
        by_action.setdefault(action_key, []).append(m)

    def _m_closed(m: Mapping[str, JsonValue]) -> bool:
        return m.get("eyes") == "有人闭眼" or str(m.get("flaw") or "") == "闭眼"

    def _m_no_person(m: Mapping[str, JsonValue]) -> bool:
        return str(m.get("flaw") or "") == "没拍到人"

    def _m_hard_defect(m: Mapping[str, JsonValue]) -> bool:
        return bool(m.get("hard_defect", False)) or str(m.get("flaw") or "") in _HARD_MODEL_FLAWS

    def _m_qualified(m: Mapping[str, JsonValue]) -> bool:
        return (
            not _m_closed(m)
            and not _m_no_person(m)
            and not _m_hard_defect(m)
            and not _tier_is_cut(m.get("tier"))
        )

    def _rank_key(m: Mapping[str, JsonValue]) -> tuple[int, int, int, float, int, float, int]:
        is_defective = 0 if _m_qualified(m) else 1
        is_closed = 1 if _m_closed(m) else 0
        tier_rank = _TIER_RANK_FOR_SIMILARITY.get(str(m.get("tier") or ""), 2)
        raw_score = m.get("score")
        score_val = float(raw_score) if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool) else 0.0
        live_rank = 0 if bool(m.get("is_live", False)) else 1
        raw_sharp = m.get("sharpness")
        sharp_val = float(raw_sharp) if isinstance(raw_sharp, (int, float)) and not isinstance(raw_sharp, bool) else 0.0
        order_val = int(m.get("order") or 0)
        return (is_defective, is_closed, tier_rank, -score_val, live_rank, -sharp_val, order_val)

    for bucket in by_action.values():
        if len(bucket) == 1:
            solo = bucket[0]
            solo_id = str(solo["id"])
            if _tier_is_cut(solo.get("tier")) or _m_hard_defect(solo):
                results[solo_id] = {
                    "decision": "cut",
                    "keepAssetId": None,
                    "reasonLabel": "",
                    "reasonCode": "",
                    "rule": str(solo.get("rule") or ""),
                    "capTier": None,
                    "unsure": False,
                }
            else:
                results[solo_id] = {
                    "decision": "keep",
                    "keepAssetId": None,
                    "reasonLabel": "",
                    "reasonCode": "",
                    "rule": "",
                    "capTier": None,
                    "unsure": False,
                }
            continue
        ordered = sorted(bucket, key=_rank_key)
        winner = ordered[0]
        winner_id = str(winner["id"])
        winner_qualified = _m_qualified(winner)
        if not winner_qualified:
            for member in ordered:
                results[str(member["id"])] = {
                    "decision": "cut",
                    "keepAssetId": None,
                    "reasonLabel": REASON_WHOLE_GROUP_UNQUALIFIED,
                    "reasonCode": "",
                    "rule": "删4",
                    "capTier": None,
                    "unsure": False,
                }
            continue

        results[winner_id] = {
            "decision": "keep",
            "keepAssetId": None,
            "reasonLabel": "",
            "reasonCode": "",
            "rule": "",
            "capTier": None,
            "unsure": False,
        }
        for loser in ordered[1:]:
            loser_id = str(loser["id"])
            if _m_hard_defect(loser):
                results[loser_id] = {
                    "decision": "cut",
                    "keepAssetId": None,
                    "reasonLabel": "",
                    "reasonCode": "",
                    "rule": str(loser.get("rule") or "删1"),
                    "capTier": None,
                    "unsure": False,
                }
            elif _m_closed(loser):
                results[loser_id] = {
                    "decision": "cut",
                    "keepAssetId": winner_id,
                    "reasonLabel": REASON_CLOSED_EYES_KEPT_OPEN,
                    "reasonCode": "duplicate",
                    "rule": "删3",
                    "capTier": None,
                    "unsure": False,
                }
            else:
                results[loser_id] = {
                    "decision": "cut",
                    "keepAssetId": winner_id,
                    "reasonLabel": REASON_SAME_ACTION_KEPT_BETTER,
                    "reasonCode": "duplicate",
                    "rule": "删3",
                    "capTier": None,
                    "unsure": False,
                }
    return results


def find_similarity_groups(
    items: Sequence[Mapping[str, JsonValue]],
    probes_by_id: Mapping[str, Mapping[str, JsonValue]],
) -> list[list[str]]:
    """Find disjoint candidate similarity/duplicate/burst groups (size >= 2) in item order."""
    by_id = {str(it["localIdentifier"]): it for it in items}
    order_idx = {str(it["localIdentifier"]): idx for idx, it in enumerate(items)}
    parent: dict[str, str] = {}

    def _find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: str, b: str) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    def _register_group(members: Sequence[str]) -> None:
        if len(members) < 2:
            return
        head = members[0]
        for mid in members[1:]:
            _union(head, mid)

    # 1. Explicit duplicate groups anchored by keepAssetId
    dup_clusters: dict[str, set[str]] = {}
    for it in items:
        lid = str(it["localIdentifier"])
        keep_id = it.get("keepAssetId")
        if isinstance(keep_id, str) and keep_id in by_id:
            dup_clusters.setdefault(keep_id, {keep_id}).add(lid)
    for members in dup_clusters.values():
        if len(members) >= 2:
            _register_group(sorted(members, key=lambda lid: order_idx[lid]))

    # 2. Explicit burstIdentifier groups
    burst_clusters: dict[str, list[str]] = {}
    for it in items:
        if it.get("isScreenshot"):
            continue
        bid = it.get("burstIdentifier")
        if isinstance(bid, str) and bid:
            burst_clusters.setdefault(bid, []).append(str(it["localIdentifier"]))
    for members in burst_clusters.values():
        _register_group(members)

    # 3. Implicit burst clusters (same trip, non-screenshot image, within window, dhash <= threshold)
    img_items = [
        it for it in items
        if not it.get("isScreenshot")
        and it.get("mediaType") == "image"
        and probes_by_id.get(str(it["localIdentifier"]), {}).get("dhash") is not None
    ]
    visited: set[str] = set()
    for i, base in enumerate(img_items):
        base_id = str(base["localIdentifier"])
        if base_id in visited:
            continue
        base_dt = _parse_datetime(base.get("creationDate"))
        if base_dt is None:
            continue
        base_hash = probes_by_id[base_id]["dhash"]
        cluster = [base_id]
        for other in img_items[i + 1 :]:
            other_id = str(other["localIdentifier"])
            if other_id in visited:
                continue
            if base.get("tripId") != other.get("tripId"):
                continue
            other_dt = _parse_datetime(other.get("creationDate"))
            if other_dt is None:
                continue
            if abs((other_dt - base_dt).total_seconds()) > footage_tiers.BURST_WINDOW_SECONDS:
                continue
            other_hash = probes_by_id[other_id]["dhash"]
            if footage_probe._hamming_distance(base_hash, other_hash) <= footage_tiers.BURST_DHASH_MAX_DISTANCE:
                cluster.append(other_id)
        if len(cluster) >= 2:
            visited.update(cluster)
            _register_group(cluster)

    components: dict[str, list[str]] = {}
    for lid in parent:
        components.setdefault(_find(lid), []).append(lid)
    groups = [sorted(members, key=lambda lid: order_idx[lid]) for members in components.values() if len(members) >= 2]
    groups.sort(key=lambda g: order_idx[g[0]])
    return groups


def _compute_similarity_group_decisions(
    group: Sequence[str],
    by_id: Mapping[str, Mapping[str, JsonValue]],
    probes_by_id: Mapping[str, Mapping[str, JsonValue]],
    order_idx: Mapping[str, int],
    model_opinions: Mapping[str, Mapping[str, JsonValue]],
    *,
    opinions_are_pre_merge: bool = False,
) -> tuple[dict[str, JsonRecord], dict[str, str]]:
    """Build similarity-group inputs and run resolve_similarity_group (shared by triage & viewing)."""
    def _sharpness(lid: str) -> float:
        p = probes_by_id.get(lid, {})
        val = p.get("rawSharpness") if p.get("rawSharpness") is not None else p.get("sharpness")
        return float(val or 0.0)

    four_tier = any(
        isinstance(model_opinions.get(lid), Mapping) and model_opinions[lid].get("tier") in VALID_FOUR_TIERS
        for lid in group
    ) or any(by_id[lid].get("suggestedTier") in VALID_FOUR_TIERS for lid in group)
    tier_keep = TIER4_COLD if four_tier else footage_tiers.TIER_MAYBE
    tier_cut = TIER4_CUT if four_tier else footage_tiers.TIER_CUT

    sim_members: list[dict[str, Any]] = []
    base_tier_by_id: dict[str, str] = {}
    for lid in group:
        it = by_id[lid]
        probe = probes_by_id.get(lid, {})
        # Unreadable previews always remain 可能有用/冷处理 and never participate in similarity cuts.
        if not it.get("previewOk", True) or (probe and probe.get("probeStatus") != "ok"):
            continue
        op = model_opinions.get(lid) if it.get("modelAllowed", True) is True else None
        op_flaw = str(op.get("flaw") or "") if isinstance(op, Mapping) else str(it.get("flaw") or "")
        hard_def = _has_hard_defect(it, op)
        is_alt_defect_cut = (
            isinstance(op, Mapping)
            and _tier_is_cut(op.get("tier"))
            and op.get("uncertain") is not True
            and op.get("recheckConsistent") is not False
            and op_flaw in _ALTERNATIVE_DEPENDENT_FLAWS
        )
        if hard_def or is_alt_defect_cut:
            base_tier = tier_cut
        elif it.get("reasonCode") == "duplicate":
            if (
                isinstance(op, Mapping)
                and op.get("tier") in ALL_VALID_TIERS
                and op.get("uncertain") is not True
                and not _tier_is_cut(op.get("tier"))
            ):
                base_tier = str(op["tier"])
            else:
                base_tier = tier_keep
        elif (
            opinions_are_pre_merge
            and it.get("reasonCode") not in _HARD_DEFECT_REASON_CODES
            and isinstance(op, Mapping)
            and op.get("tier") in ALL_VALID_TIERS
            and op.get("uncertain") is not True
        ):
            op_tier = str(op["tier"])
            base_tier = tier_keep if _tier_is_cut(op_tier) else op_tier
        else:
            base_tier = str(it.get("suggestedTier") or tier_keep)
        base_tier_by_id[lid] = base_tier
        raw_score = op.get("score") if isinstance(op, Mapping) else 0
        score_val = float(raw_score) if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool) else 0.0
        member: dict[str, Any] = {
            "id": lid,
            "tier": base_tier,
            "score": score_val,
            "flaw": op_flaw,
            "hard_defect": hard_def,
            "is_live": bool(it.get("isLivePhoto", False)),
            "sharpness": _sharpness(lid),
            "order": order_idx[lid],
            "uncertain": bool(isinstance(op, Mapping) and op.get("uncertain") is True),
            "rule": str(op.get("rule") or "") if isinstance(op, Mapping) else str(it.get("rule") or ""),
        }
        if _has_similarity_facts(op):
            member["eyes"] = op["eyes"]
            member["action"] = op["action"]
            member["sure"] = op["sure"]
        sim_members.append(member)

    return resolve_similarity_group(sim_members), base_tier_by_id


def _normalize_recheck_opinion(opinion: Mapping[str, JsonValue]) -> JsonRecord:
    """Enforce two-pass consistency on a single model opinion without touching local hard defects."""
    op = dict(opinion)
    first = op.get("firstPass")
    second = op.get("secondPass")
    inconsistent = op.get("recheckConsistent") is False
    four_tier = (
        op.get("tier") in VALID_FOUR_TIERS
        or (isinstance(first, Mapping) and first.get("tier") in VALID_FOUR_TIERS)
        or (isinstance(second, Mapping) and second.get("tier") in VALID_FOUR_TIERS)
    )
    if isinstance(first, Mapping) and isinstance(second, Mapping):
        if _tier_is_cut(first.get("tier")) and second.get("tier") in ALL_VALID_TIERS:
            if not _tier_is_cut(second.get("tier")):
                inconsistent = True
        if (
            "recheckConsistent" in op
            and _has_similarity_facts(first)
            and _has_similarity_facts(second)
        ):
            first_closed = first.get("eyes") == "有人闭眼"
            second_closed = second.get("eyes") == "有人闭眼"
            if first_closed and not second_closed:
                inconsistent = True
                op["sure"] = False
    if inconsistent:
        op["tier"] = TIER4_COLD if four_tier else footage_tiers.TIER_MAYBE
        op["uncertain"] = True
        op["confidence"] = "low"
        if four_tier:
            op["flaw"] = "无"
            op["hit"] = "无"
            op["rule"] = "冷3"
        first_reason = first.get("reason") if isinstance(first, Mapping) else None
        if isinstance(first_reason, str) and first_reason.strip():
            op["reason"] = first_reason.strip()
        if op.get("recheckConsistent") is False and _has_similarity_facts(op):
            op["sure"] = False
    return op


def _load_made_album_names(version: str = "") -> frozenset[str]:
    from intake import photos_viewing

    book = photos_viewing._load_rulebook_module().load_batch_rulebook(version)
    for group in book.get("groups", ()):
        for rule in group.get("rules", ()):
            if rule.get("id") == "好3":
                albums = rule.get("albums")
                if isinstance(albums, list):
                    return frozenset(str(a) for a in albums if isinstance(a, str) and a)
    return frozenset()


def _apply_prior_labels(items: list[JsonRecord], *, is_four_tier: bool) -> None:
    """Ruling 5: favorite -> at least 完美/特别好 ('你收藏过'); madeAlbum -> at least 不错/可能有用."""
    tier_best = TIER4_BEST if is_four_tier else footage_tiers.TIER_BEST
    for item in items:
        if item.get("favorite") is True:
            if item.get("suggestedTier") != tier_best:
                item["suggestedTier"] = tier_best
                item["priorSource"] = PRIOR_SOURCE_FAVORITE
                item["detail"] = PRIOR_SOURCE_FAVORITE
                item["reasonCode"] = ""
                item["reasonLabel"] = ""
                item["keepAssetId"] = None
                item["duplicateAdvisory"] = False
                item["unsure"] = False
                if is_four_tier:
                    item["rule"] = "完2"
                    item["flaw"] = "无"
        elif item.get("madeAlbum") is True:
            if is_four_tier:
                if item.get("suggestedTier") in (TIER4_COLD, TIER4_CUT):
                    item["suggestedTier"] = TIER4_GOOD
                    item["priorSource"] = PRIOR_SOURCE_MADE_ALBUM
                    item["detail"] = PRIOR_SOURCE_MADE_ALBUM
                    item["reasonCode"] = ""
                    item["reasonLabel"] = ""
                    item["keepAssetId"] = None
                    item["duplicateAdvisory"] = False
                    item["unsure"] = False
                    item["rule"] = "好3"
                    item["flaw"] = "无"
            else:
                if item.get("suggestedTier") == footage_tiers.TIER_CUT:
                    item["suggestedTier"] = footage_tiers.TIER_MAYBE
                    item["priorSource"] = PRIOR_SOURCE_MADE_ALBUM
                    item["detail"] = PRIOR_SOURCE_MADE_ALBUM
                    item["reasonCode"] = ""
                    item["reasonLabel"] = ""
                    item["keepAssetId"] = None
                    item["duplicateAdvisory"] = False
                    item["unsure"] = False


def _ensure_group_keeps_one(
    items: list[JsonRecord],
    probes_by_id: Mapping[str, JsonRecord],
    *,
    model_opinions: Mapping[str, Mapping[str, JsonValue]] | None = None,
    is_four_tier: bool = False,
) -> None:
    """Resolve similarity/duplicate groups using Ruling 4 when model facts are present; keep local fallback."""
    by_id = {it["localIdentifier"]: it for it in items}
    order_idx = {it["localIdentifier"]: idx for idx, it in enumerate(items)}
    tier_keep = TIER4_COLD if is_four_tier else footage_tiers.TIER_MAYBE
    tier_cut = TIER4_CUT if is_four_tier else footage_tiers.TIER_CUT

    def _sharpness(lid: str) -> float:
        p = probes_by_id.get(lid, {})
        val = p.get("rawSharpness") if p.get("rawSharpness") is not None else p.get("sharpness")
        return float(val or 0.0)

    def _rank_prefer_live(lid: str) -> tuple[int, float, int]:
        is_live = bool(by_id[lid].get("isLivePhoto", False))
        return (0 if is_live else 1, -_sharpness(lid), order_idx[lid])

    # Explicit duplicate groups anchored by keepAssetId for local-only fallback preference.
    dup_clusters: dict[str, set[str]] = {}
    for it in items:
        keep_id = it.get("keepAssetId")
        if isinstance(keep_id, str) and keep_id in by_id:
            dup_clusters.setdefault(keep_id, {keep_id}).add(it["localIdentifier"])

    all_groups = find_similarity_groups(items, probes_by_id)
    groups_with_sim_facts: set[tuple[str, ...]] = set()

    if model_opinions:
        for group in all_groups:
            if not any(_has_similarity_facts(model_opinions.get(lid)) for lid in group):
                continue
            groups_with_sim_facts.add(tuple(group))
            decisions, base_tier_by_id = _compute_similarity_group_decisions(
                group, by_id, probes_by_id, order_idx, model_opinions
            )
            for lid, dec in decisions.items():
                it = by_id[lid]
                op = model_opinions.get(lid) if it.get("modelAllowed", True) is True else None
                if dec.get("unsure") is True:
                    it["suggestedTier"] = tier_keep
                    it["unsure"] = True
                    it["reasonCode"] = ""
                    it["reasonLabel"] = ""
                    it["keepAssetId"] = None
                    it["duplicateAdvisory"] = False
                    if is_four_tier:
                        it["rule"] = "冷3"
                        it["flaw"] = "无"
                        it["hit"] = "无"
                    if isinstance(op, Mapping) and isinstance(op.get("reason"), str) and op.get("reason").strip():
                        it["detail"] = op["reason"].strip()
                    continue

                if dec["decision"] == "keep":
                    target_tier = base_tier_by_id[lid]
                    if it.get("reasonCode") == "duplicate":
                        it["suggestedTier"] = target_tier
                        it["reasonCode"] = ""
                        it["reasonLabel"] = ""
                        it["keepAssetId"] = None
                        it["duplicateAdvisory"] = False
                        if isinstance(op, Mapping) and isinstance(op.get("reason"), str) and op.get("reason").strip():
                            it["detail"] = op["reason"].strip()
                        else:
                            it["detail"] = "相似组按睁眼和动作保留。"
                elif dec["decision"] == "cut":
                    it["suggestedTier"] = tier_cut
                    it["unsure"] = False
                    if dec.get("rule") == "删4":
                        if it.get("reasonCode") not in _HARD_DEFECT_REASON_CODES:
                            it["reasonCode"] = ""
                        it["reasonLabel"] = dec["reasonLabel"]
                        it["keepAssetId"] = None
                        it["duplicateAdvisory"] = False
                        it["rule"] = "删4"
                        if isinstance(op, Mapping) and isinstance(op.get("reason"), str) and op.get("reason").strip():
                            it["detail"] = op["reason"].strip()
                        else:
                            it["detail"] = REASON_WHOLE_GROUP_UNQUALIFIED
                    elif dec.get("keepAssetId"):
                        it["reasonCode"] = "duplicate"
                        it["reasonLabel"] = dec["reasonLabel"]
                        it["keepAssetId"] = dec["keepAssetId"]
                        it["duplicateAdvisory"] = True
                        it["rule"] = "删3"
                        it["detail"] = f"基于小图判出的疑似重复（仅供参考），建议保留 {dec['keepAssetId']}。"
                    else:
                        if it.get("reasonCode") not in _HARD_DEFECT_REASON_CODES:
                            it["reasonCode"] = ""
                            it["reasonLabel"] = ""
                            if isinstance(op, Mapping) and isinstance(op.get("reason"), str) and op.get("reason").strip():
                                it["detail"] = op["reason"].strip()
                            else:
                                it["detail"] = str((op.get("flaw") if isinstance(op, Mapping) else "") or it.get("flaw") or "存在明显缺陷")
                        it["keepAssetId"] = None
                        it["duplicateAdvisory"] = False
                        if dec.get("rule") and not it.get("rule"):
                            it["rule"] = dec["rule"]

    # Local-only fallback for groups without similarity facts (exact previous behavior).
    for old_keep_id, members in dup_clusters.items():
        if len(members) < 2:
            continue
        ordered = sorted(members, key=lambda lid: order_idx[lid])
        if any(set(ordered).issubset(set(g)) for g in groups_with_sim_facts):
            continue
        old_keeper = by_id[old_keep_id]
        if (
            not old_keeper.get("isLivePhoto")
            and old_keeper["suggestedTier"] == tier_keep
        ):
            live_dups = [
                lid
                for lid in ordered
                if lid != old_keep_id
                and by_id[lid].get("isLivePhoto")
                and by_id[lid].get("reasonCode") == "duplicate"
            ]
            if live_dups:
                new_keep_id = sorted(live_dups, key=_rank_prefer_live)[0]
                new_keeper = by_id[new_keep_id]
                new_keeper["suggestedTier"] = tier_keep
                new_keeper["reasonCode"] = ""
                new_keeper["reasonLabel"] = ""
                new_keeper["detail"] = "重复组优先保留实况照片。"
                new_keeper["keepAssetId"] = None
                new_keeper["duplicateAdvisory"] = False

                old_keeper["suggestedTier"] = tier_cut
                old_keeper["reasonCode"] = "duplicate"
                old_keeper["reasonLabel"] = footage_tiers.REASON_LABELS_CN["duplicate"]
                old_keeper["keepAssetId"] = new_keep_id
                old_keeper["duplicateAdvisory"] = True
                old_keeper["detail"] = f"基于小图判出的疑似重复（仅供参考），建议保留 {new_keep_id}。"

                for sib_id in ordered:
                    if sib_id in {new_keep_id, old_keep_id}:
                        continue
                    sib = by_id[sib_id]
                    if sib.get("reasonCode") == "duplicate":
                        sib["keepAssetId"] = new_keep_id
                        sib["duplicateAdvisory"] = True
                        sib["detail"] = f"基于小图判出的疑似重复（仅供参考），建议保留 {new_keep_id}。"

    # Never allow keepAssetId to point at a cut or unqualified defective photo.
    for item in items:
        keep_id = item.get("keepAssetId")
        if isinstance(keep_id, str) and keep_id in by_id:
            keeper_it = by_id[keep_id]
            keeper_op = (model_opinions or {}).get(keep_id) if keeper_it.get("modelAllowed", True) is True else None
            if _tier_is_cut(keeper_it.get("suggestedTier")) or not _is_qualified_alternative(keeper_it, keeper_op):
                item["keepAssetId"] = None
                item["duplicateAdvisory"] = False
                if item.get("reasonCode") == "duplicate":
                    item["reasonCode"] = ""
                    item["reasonLabel"] = ""

    # Local-only fallback: when no AI similarity facts judged the group, keep at least one.
    # In four-tier batches with AI opinions on the group, leave all-cut groups to
    # _guard_four_tier_duplicate_cuts so flawless highest-score rescue / all-flawed / 删4 rules apply.
    for group in all_groups:
        if tuple(group) in groups_with_sim_facts:
            continue
        if is_four_tier and model_opinions and any(
            isinstance(model_opinions.get(lid), Mapping)
            and by_id[lid].get("modelAllowed", True) is True
            for lid in group
        ):
            continue
        if any(not _tier_is_cut(by_id[lid]["suggestedTier"]) for lid in group):
            continue
        keeper_id = sorted(group, key=_rank_prefer_live)[0]
        keeper = by_id[keeper_id]
        keeper["suggestedTier"] = tier_keep
        keeper["reasonCode"] = ""
        keeper["reasonLabel"] = ""
        keeper["detail"] = "连拍或重复组至少保留一张，先留着。"
        keeper["keepAssetId"] = None
        keeper["duplicateAdvisory"] = False
        for sibling_id in group:
            if sibling_id == keeper_id:
                continue
            sib = by_id[sibling_id]
            if sib.get("reasonCode") == "duplicate":
                sib["keepAssetId"] = keeper_id
                sib["duplicateAdvisory"] = True
                sib["detail"] = f"基于小图判出的疑似重复（仅供参考），建议保留 {keeper_id}。"


def _guard_four_tier_duplicate_cuts(
    items: list[JsonRecord],
    probes_by_id: Mapping[str, JsonRecord],
    *,
    model_opinions: Mapping[str, Mapping[str, JsonValue]] | None = None,
    similarity_groups: Sequence[Sequence[str]] | None = None,
) -> None:
    """Four-tier safety net for AI '删3' (duplicate) cuts before the final prior-label pass.

    1. AI-judged '删3' outside any similarity group -> demote to 冷处理 ('冷3', unsure=True).
    2. Similarity group with all members in 删除, at least one '删3', not whole-group '删4',
       and NOT already judged by resolve_similarity_group -> rescue highest-score flaw=='无'
       member back to 不错 (unsure=True); leave untouched if every member has a flaw.
    """
    by_id = {it["localIdentifier"]: it for it in items}
    order_idx = {it["localIdentifier"]: idx for idx, it in enumerate(items)}
    all_groups = (
        [list(g) for g in similarity_groups]
        if similarity_groups is not None
        else find_similarity_groups(items, probes_by_id)
    )
    in_any_group = {lid for group in all_groups for lid in group}
    resolved_groups: set[tuple[str, ...]] = set()
    if model_opinions:
        for group in all_groups:
            if any(
                by_id[lid].get("modelAllowed", True) is True
                and _has_similarity_facts(model_opinions.get(lid))
                for lid in group
                if lid in by_id
            ):
                resolved_groups.add(tuple(group))

    def _opinion_for(lid: str) -> Mapping[str, JsonValue] | None:
        it = by_id[lid]
        if not model_opinions or it.get("modelAllowed", True) is not True:
            return None
        op = model_opinions.get(lid)
        return op if isinstance(op, Mapping) else None

    def _sharpness(lid: str) -> float:
        p = probes_by_id.get(lid, {})
        val = p.get("rawSharpness") if p.get("rawSharpness") is not None else p.get("sharpness")
        return float(val or 0.0)

    def _member_flaw(lid: str) -> str:
        it = by_id[lid]
        op = _opinion_for(lid)
        return str(it.get("flaw") or (op.get("flaw") if op is not None else "") or "").strip()

    def _member_score(lid: str) -> float:
        it = by_id[lid]
        op = _opinion_for(lid)
        raw_score = op.get("score") if op is not None and op.get("score") is not None else it.get("score")
        return float(raw_score) if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool) else 0.0

    def _rescue_rank(lid: str) -> tuple[float, int, float, int]:
        is_live = bool(by_id[lid].get("isLivePhoto", False))
        return (-_member_score(lid), 0 if is_live else 1, -_sharpness(lid), order_idx[lid])

    # 1. Orphan AI '删3' outside any similarity group -> 冷处理 / 冷3 / unsure.
    for it in items:
        lid = it["localIdentifier"]
        if lid in in_any_group:
            continue
        if it.get("suggestedTier") != TIER4_CUT or it.get("rule") != "删3":
            continue
        if it.get("reasonCode") in _HARD_DEFECT_REASON_CODES:
            continue
        if model_opinions is not None:
            op = _opinion_for(lid)
            if op is None or not _tier_is_cut(op.get("tier")) or str(op.get("rule") or "") != "删3":
                continue
        it["suggestedTier"] = TIER4_COLD
        it["rule"] = "冷3"
        it["unsure"] = True
        it["flaw"] = "无"
        it["hit"] = "无"
        it["reasonCode"] = ""
        it["reasonLabel"] = ""
        it["keepAssetId"] = None
        it["duplicateAdvisory"] = False
        it["detail"] = "AI 说重复，但没找到像的那张"

    # 2. All-cut similarity group with >=1 '删3' (not whole-group '删4', not resolved by resolve_similarity_group).
    for group in all_groups:
        if tuple(group) in resolved_groups:
            continue
        if not all(lid in by_id and by_id[lid].get("suggestedTier") == TIER4_CUT for lid in group):
            continue
        rules = [str(by_id[lid].get("rule") or "") for lid in group]
        if not any(r == "删3" for r in rules) or all(r == "删4" for r in rules):
            continue
        flawless = [
            lid
            for lid in group
            if by_id[lid].get("reasonCode") not in _HARD_DEFECT_REASON_CODES
            and _member_flaw(lid) == "无"
        ]
        if not flawless:
            continue
        keeper_id = sorted(flawless, key=_rescue_rank)[0]
        keeper = by_id[keeper_id]
        keeper["suggestedTier"] = TIER4_GOOD
        keeper["unsure"] = True
        keeper["flaw"] = "无"
        keeper["reasonCode"] = ""
        keeper["reasonLabel"] = ""
        keeper["keepAssetId"] = None
        keeper["duplicateAdvisory"] = False
        keeper.pop("rule", None)
        keeper["detail"] = "相似组全被判删除，先保留无毛病里分最高的一张。"


def _load_model_opinions_file(path: Path) -> tuple[dict[str, JsonRecord] | None, str | None]:
    if path.is_symlink() or not path.is_file():
        return None, "model_opinions_unreadable"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "model_opinions_unreadable"
    if not isinstance(raw, dict):
        return None, "model_opinions_unreadable"
    opinions: dict[str, dict[str, Any]] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not isinstance(v, dict):
            return None, "model_opinions_unreadable"
        opinions[k] = dict(v)
    return opinions, None


def _load_raw_items_file(batch_dir: Path) -> tuple[list[JsonRecord] | None, str | None]:
    raw_path = batch_dir / "raw-items.json"
    if raw_path.is_symlink():
        return None, "raw_items_unreadable"
    if not raw_path.exists():
        return None, "raw_items_missing"
    if not raw_path.is_file():
        return None, "raw_items_unreadable"
    try:
        data = json.loads(raw_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "raw_items_unreadable"
    if not isinstance(data, dict):
        return None, "raw_items_unreadable"
    if type(data.get("schema_version")) is not int or data["schema_version"] != BATCH_SCHEMA_VERSION:
        return None, "raw_items_unreadable"
    if data.get("batch_id") != batch_dir.name:
        return None, "raw_items_unreadable"
    items = data.get("items")
    if not isinstance(items, list):
        return None, "raw_items_unreadable"
    valid_items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for entry in items:
        if not isinstance(entry, dict):
            return None, "raw_items_unreadable"
        lid = entry.get("localIdentifier")
        if not isinstance(lid, str) or not lid or lid in seen_ids:
            return None, "raw_items_unreadable"
        seen_ids.add(lid)
        valid_items.append(dict(entry))
    return valid_items, None


def _load_viewing_model_name(batch_dir: Path) -> tuple[str | None, str | None]:
    map_path = batch_dir / "viewing" / "id-map.json"
    if map_path.is_symlink():
        return None, "model_opinions_unreadable"
    if not map_path.exists():
        return None, None
    if not map_path.is_file():
        return None, "model_opinions_unreadable"
    try:
        data = json.loads(map_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "model_opinions_unreadable"
    if not isinstance(data, dict):
        return None, "model_opinions_unreadable"
    model_name = data.get("modelName")
    if model_name is not None and (not isinstance(model_name, str) or not model_name.strip()):
        return None, "model_opinions_unreadable"
    return (model_name.strip() if isinstance(model_name, str) else None), None


def _compute_truncation_plan(
    all_raw_items: Sequence[JsonRecord],
    *,
    truncated: bool,
    since_dt: datetime | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Return (deferred_trip_id, last_creation_date, next_since) for pagination without dropping undated items."""
    last_creation_date: str | None = None
    last_dt: datetime | None = None
    for raw in all_raw_items:
        cdate = raw.get("creationDate")
        dt = _parse_datetime(cdate)
        if dt is not None and (last_dt is None or dt > last_dt):
            last_dt = dt
            last_creation_date = str(cdate)

    if not truncated:
        return None, last_creation_date, None

    # Defer the last raw plan_batches segment (before merging) so large merged trips are never deferred whole.
    normal_items = [it for it in all_raw_items if not bool(it.get("isScreenshot", False))]
    raw_dated_trips, _ = _plan_raw_trips(normal_items)
    dated_trips: list[tuple[datetime, str, dict[str, Any]]] = []
    for trip in raw_dated_trips:
        start_dt = _parse_datetime(trip.get("captured_at_start"))
        if start_dt is not None:
            dated_trips.append((start_dt, str(trip["trip_id"]), trip))
    dated_trips.sort(key=lambda entry: (entry[0], entry[1]))

    if len(dated_trips) >= 2:
        first_dt, deferred_trip_id, _ = dated_trips[-1]
        first_iso = str(dated_trips[-1][2]["captured_at_start"])
        candidate_dt = first_dt - timedelta(seconds=1)
        if since_dt is not None and candidate_dt <= since_dt and first_dt > since_dt:
            next_since = first_iso
        else:
            next_since = candidate_dt.isoformat()
        return deferred_trip_id, last_creation_date, next_since

    # Single dated trip (or only undated/screenshots): process this round and advance to latest dated timestamp.
    return None, last_creation_date, last_creation_date


def _clean_picture(value: JsonValue, forbidden_ids: set[str], excluded_albums: set[str]) -> str:
    # phone_pack imports photos_triage for its reason labels.
    from intake import phone_pack

    if not isinstance(value, str) or len(value.strip()) > 24:
        return ""
    return phone_pack._sanitize_model_reason(
        value, forbidden_local_ids=forbidden_ids, excluded_albums=excluded_albums,
    ) or ""


def _judge_metadata(batch_dir: Path, opinions: Mapping[str, JsonValue]) -> tuple[str, str, str]:
    viewing = batch_dir / "viewing"
    run_path = viewing / "run.json"
    map_path = viewing / "id-map.json"
    try:
        if run_path.is_symlink() or map_path.is_symlink():
            raise ValueError
        mapping = json.loads(map_path.read_text(encoding="utf-8")) if map_path.exists() else {}
        if not run_path.exists() and isinstance(mapping, dict) and "runSha256" not in mapping:
            return "", "", ""
        run = json.loads(run_path.read_text(encoding="utf-8"))
        prompt_sha = run.get("promptSha256", "")
        if (not isinstance(run, dict) or not isinstance(mapping, dict)
                or run.get("batchId") != batch_dir.name
                or mapping.get("runSha256") != stable_json_hash(run)
                or mapping.get("opinionsSha256") != stable_json_hash(opinions)
                or run["rulesSha256"] != stable_json_hash(run["rules"])
                or not isinstance(run["promptVersion"], str)
                or not isinstance(prompt_sha, str)):
            raise ValueError
        return run["promptVersion"], prompt_sha, run["rulesSha256"]
    except (OSError, KeyError, ValueError) as exc:
        raise ValueError("无法核对判图记录") from exc


def is_four_tier_batch(batch: Mapping[str, JsonValue] | None) -> bool:
    if not isinstance(batch, Mapping):
        return False
    pv = batch.get("judgePromptVersion")
    if isinstance(pv, str) and pv.startswith("r") and pv[1:].isdigit():
        return True
    for it in batch.get("items") or ():
        if isinstance(it, Mapping) and it.get("suggestedTier") in VALID_FOUR_TIERS:
            return True
    return False


def _opinions_are_four_tier(
    opinions: Mapping[str, Mapping[str, JsonValue]] | None,
    prompt_version: str = "",
) -> bool:
    if isinstance(prompt_version, str) and prompt_version.startswith("r") and prompt_version[1:].isdigit():
        return True
    if not opinions:
        return False
    return any(
        isinstance(op, Mapping) and op.get("tier") in VALID_FOUR_TIERS
        for op in opinions.values()
    )


def _tier_is_cut(tier: JsonValue) -> bool:
    return tier in (footage_tiers.TIER_CUT, TIER4_CUT)


def _tier_is_best(tier: JsonValue) -> bool:
    return tier in (footage_tiers.TIER_BEST, TIER4_BEST)


def _map_opinion_to_three_tier(opinion: Mapping[str, JsonValue]) -> JsonRecord:
    mapped = dict(opinion)
    tier = mapped.get("tier")
    if tier in TIER4_TO_DESK_TIER:
        mapped["tier"] = TIER4_TO_DESK_TIER[tier]
    return mapped


def _build_batch_payload(
    *,
    batch_id: str,
    created_at: str,
    since_iso: str,
    until_iso: str,
    limit: int,
    exclude_albums: Sequence[str],
    excluded_count: int,
    valid_raw_items: Sequence[JsonRecord],
    batch_dir: Path,
    model_opinions: Mapping[str, Mapping[str, JsonValue]] | None = None,
    model_name: str | None = None,
    prompt_version: str = "",
    previews_cleaned_at: str | None = None,
    truncated: bool = False,
    last_creation_date: str | None = None,
    deferred_trip_id: str | None = None,
    next_since: str | None = None,
    source_kind: str = SOURCE_KIND_ICLOUD,
    batch_title: str | None = None,
    unreadable_count: int = 0,
) -> tuple[JsonRecord, dict[str, int]]:
    """Compute trips, preview probes, tiers, and final batch.json payload from raw items + previews + opinions."""
    if source_kind not in VALID_SOURCE_KINDS:
        raise ValueError(f"unsupported source_kind: {source_kind}")
    is_folder_batch = source_kind == SOURCE_KIND_FOLDER

    cleaned_excludes: list[str] = []
    for name in exclude_albums:
        if isinstance(name, str) and name.strip() and name.strip() not in cleaned_excludes:
            cleaned_excludes.append(name.strip())

    has_model_opinions = bool(model_opinions)
    effective_model_name = (model_name or DEFAULT_MODEL_NAME).strip() if has_model_opinions else DEFAULT_MODEL_NAME
    if not effective_model_name:
        effective_model_name = DEFAULT_MODEL_NAME

    trips, trip_by_asset = _group_trips(valid_raw_items, source_kind=source_kind)

    # Prepare items and preview-safe probe function for footage_tiers.suggest_tiers.
    excluded_set = set(cleaned_excludes)
    made_album_set = _load_made_album_names(prompt_version)
    probes_by_id: dict[str, dict[str, Any]] = {}
    meta_by_path: dict[Path, dict[str, Any]] = {}
    tier_inputs: list[dict[str, Any]] = []
    preview_ok_by_id: dict[str, bool] = {}
    model_allowed_by_id: dict[str, bool] = {}
    albums_readable_by_id: dict[str, bool | None] = {}
    albums_by_id: dict[str, list[str] | None] = {}

    for raw in valid_raw_items:
        lid = raw["localIdentifier"]
        is_screenshot = bool(raw.get("isScreenshot", False))
        if is_folder_batch:
            albums_readable_by_id[lid] = None
            albums_by_id[lid] = None
            model_allowed_by_id[lid] = not is_screenshot
        else:
            albums_raw = raw.get("albums")
            albums_readable = (
                raw.get("albumsReadable") is True
                and isinstance(albums_raw, list)
                and all(isinstance(a, str) for a in albums_raw)
            )
            in_excluded = bool(raw.get("inExcludedAlbum")) or (
                albums_readable and bool(set(albums_raw) & excluded_set)
            )
            model_allowed = (not is_screenshot) and albums_readable and (not in_excluded)
            albums_readable_by_id[lid] = albums_readable
            albums_by_id[lid] = list(albums_raw) if albums_readable else None
            model_allowed_by_id[lid] = model_allowed

        preview_ok = bool(raw.get("ok"))
        preview_filename = raw.get("previewFilename") if preview_ok else None
        preview_path = _safe_preview_path(batch_dir, preview_filename) if preview_filename else None
        if preview_path is None or not preview_path.is_file():
            preview_ok = False
            preview_path = None
        preview_ok_by_id[lid] = preview_ok

        media_type = str(raw.get("mediaType") or "image").lower()
        if media_type not in {"image", "video"}:
            media_type = "image"

        cdate = raw.get("creationDate")
        trip_id = None if is_screenshot else trip_by_asset.get(lid)
        t_item: dict[str, Any] = {
            "assetId": lid,
            "mediaType": media_type,
            "capturedAt": cdate if isinstance(cdate, str) else None,
            "capturedDate": cdate[:10] if isinstance(cdate, str) and len(cdate) >= 10 else "",
            "place": trip_id or "",
        }
        if isinstance(raw.get("burstIdentifier"), str) and raw["burstIdentifier"]:
            t_item["burstGroup"] = raw["burstIdentifier"]
        if isinstance(raw.get("durationSec"), (int, float)) and not isinstance(raw.get("durationSec"), bool):
            t_item["durationSec"] = float(raw["durationSec"])
        if preview_path is not None:
            t_item["path"] = str(preview_path)
            meta_by_path[preview_path.resolve()] = raw
        else:
            # BE-11: preview unavailable or download failed must stay 可能有用.
            t_item["imageHealth"] = "probe_unavailable"
        # Screenshots stay out of defect/duplicate rules in suggest_tiers.
        if not is_screenshot:
            tier_inputs.append(t_item)

    def _preview_probe_fn(path: Path, media_type: str) -> JsonRecord:
        raw = meta_by_path.get(path.resolve(), {})
        lid = str(raw.get("localIdentifier") or "")
        probe = footage_probe._probe_image_file(path)
        # Preview boundary: any missing/unavailable/corrupt preview is NOT proof the
        # iCloud original is damaged; convert to unavailable so suggest_tiers keeps 可能有用.
        if probe.get("probeStatus") != "ok":
            safe_probe = {
                "probeStatus": "unavailable",
                "reason": str(probe.get("reason") or "preview_unreadable"),
                "sizeBytes": int(probe.get("sizeBytes") or 0),
            }
            if lid:
                probes_by_id[lid] = safe_probe
            return safe_probe

        jw, jh = _probe_image_dimensions(path)
        if jw is None or jh is None:
            raw_pw = raw.get("previewWidth")
            raw_ph = raw.get("previewHeight")
            jw = int(raw_pw) if isinstance(raw_pw, int) and not isinstance(raw_pw, bool) else None
            jh = int(raw_ph) if isinstance(raw_ph, int) and not isinstance(raw_ph, bool) else None
        probe["judgedWidth"] = jw
        probe["judgedHeight"] = jh
        if "sharpness" in probe:
            probe["rawSharpness"] = probe["sharpness"]
        # Requirement 5: previews with long edge < 800px are NEVER judged blurry.
        if jw is not None and jh is not None and max(jw, jh) < MIN_BLUR_CHECK_LONG_EDGE:
            probe.pop("sharpness", None)
            probe["blurCheckSkipped"] = True

        if media_type == "video":
            dur = raw.get("durationSec")
            if isinstance(dur, (int, float)) and not isinstance(dur, bool):
                probe["durationSec"] = float(dur)
        if lid:
            probes_by_id[lid] = probe
        return probe

    # Only items with modelAllowed == True may receive model opinions (Requirement 3).
    filtered_opinions: dict[str, Mapping[str, Any]] | None = None
    if has_model_opinions and model_opinions:
        filtered_opinions = {
            aid: _normalize_recheck_opinion(op)
            for aid, op in model_opinions.items()
            if model_allowed_by_id.get(aid) is True
        }

    is_four_tier = _opinions_are_four_tier(filtered_opinions, prompt_version)
    tier_best = TIER4_BEST if is_four_tier else footage_tiers.TIER_BEST
    tier_keep = TIER4_COLD if is_four_tier else footage_tiers.TIER_MAYBE
    tier_cut = TIER4_CUT if is_four_tier else footage_tiers.TIER_CUT

    suggest_opinions = (
        {aid: _map_opinion_to_three_tier(op) for aid, op in filtered_opinions.items()}
        if filtered_opinions
        else None
    )
    suggestions = footage_tiers.suggest_tiers(
        tier_inputs,
        model_opinions=suggest_opinions,
        probe_fn=_preview_probe_fn,
        min_best_cap=max(PHONE_MIN_BEST_CAP, len(tier_inputs)),
    ) if tier_inputs else []
    sug_by_id = {s["assetId"]: s for s in suggestions}

    from intake import photos_viewing

    batch_items: list[dict[str, Any]] = []
    forbidden_ids = {it["localIdentifier"] for it in valid_raw_items}
    for raw in valid_raw_items:
        lid = raw["localIdentifier"]
        is_screenshot = bool(raw.get("isScreenshot", False))
        is_live_photo = bool(raw.get("isLivePhoto", False))
        model_allowed = model_allowed_by_id[lid]
        preview_ok = preview_ok_by_id.get(lid, False)
        preview_fname = raw.get("previewFilename") if preview_ok else None

        # Compute judged image dimensions for every item (including screenshots).
        probe_info = probes_by_id.get(lid, {})
        jw = probe_info.get("judgedWidth")
        jh = probe_info.get("judgedHeight")
        if (jw is None or jh is None) and preview_ok and preview_fname:
            ppath = _safe_preview_path(batch_dir, preview_fname)
            if ppath is not None and ppath.is_file():
                jw, jh = _probe_image_dimensions(ppath)
        if jw is None and isinstance(raw.get("previewWidth"), int) and not isinstance(raw.get("previewWidth"), bool):
            jw = raw["previewWidth"]
        if jh is None and isinstance(raw.get("previewHeight"), int) and not isinstance(raw.get("previewHeight"), bool):
            jh = raw["previewHeight"]
        jlong = max(jw, jh) if (isinstance(jw, int) and isinstance(jh, int)) else None

        raw_op = (filtered_opinions or {}).get(lid) if model_allowed and not is_screenshot else None
        item_unsure = False
        item_rule = str(raw_op.get("rule") or "") if isinstance(raw_op, Mapping) else ""
        item_fix = str(raw_op.get("fix") or "") if isinstance(raw_op, Mapping) else ""
        item_hit = str(raw_op.get("hit") or "") if isinstance(raw_op, Mapping) else ""
        if is_screenshot:
            tier = tier_keep
            reason_code = ""
            reason_label = ""
            detail = "截屏单独归组，默认冷处理。" if is_four_tier else "截屏单独归组，默认可能有用。"
            keep_asset_id = None
            dup_advisory = False
        else:
            sug = sug_by_id[lid]
            tier = str(sug["tier"])
            reason_code = str(sug.get("reasonCode") or "")
            reason_label = str(sug.get("reasonLabel") or "")
            detail = str(sug.get("detail") or "")
            keep_asset_id = sug.get("keepAssetId")
            dup_advisory = False

            if is_four_tier:
                if reason_code in _HARD_DEFECT_REASON_CODES and tier == footage_tiers.TIER_CUT:
                    tier = TIER4_CUT
                elif isinstance(raw_op, Mapping) and raw_op.get("tier") in VALID_FOUR_TIERS:
                    if raw_op.get("uncertain") is True:
                        tier = TIER4_COLD
                        item_unsure = True
                    else:
                        tier = str(raw_op["tier"])
                    if reason_code == "duplicate" and tier != TIER4_CUT:
                        reason_code = ""
                        reason_label = ""
                        keep_asset_id = None
                    if isinstance(raw_op.get("reason"), str) and raw_op.get("reason").strip():
                        detail = raw_op["reason"].strip()
                else:
                    tier = (
                        TIER4_CUT
                        if tier == footage_tiers.TIER_CUT
                        else (TIER4_BEST if tier == footage_tiers.TIER_BEST else TIER4_COLD)
                    )
            else:
                # Enforce local-only rule: without model opinions, never produce 特别好.
                if not has_model_opinions and tier == footage_tiers.TIER_BEST:
                    tier = footage_tiers.TIER_MAYBE
                    reason_code = ""
                    reason_label = ""
                    detail = "未启用模型评估，先留着。"
                elif (
                    isinstance(raw_op, Mapping)
                    and raw_op.get("tier") == footage_tiers.TIER_CUT
                    and raw_op.get("uncertain") is not True
                    and raw_op.get("recheckConsistent") is not False
                    and str(raw_op.get("flaw") or "") in (_HARD_MODEL_FLAWS | _ALTERNATIVE_DEPENDENT_FLAWS)
                ):
                    tier = footage_tiers.TIER_CUT
                    if isinstance(raw_op.get("reason"), str) and raw_op.get("reason").strip():
                        detail = raw_op["reason"].strip()

            item_unsure = bool(
                item_unsure
                or (
                    isinstance(raw_op, Mapping)
                    and (raw_op.get("uncertain") is True or raw_op.get("sure") is False)
                )
            )
            op_tier = raw_op.get("tier") if isinstance(raw_op, Mapping) else ""
            op_reason = str(raw_op.get("reason") or raw_op.get("detail") or "") if isinstance(raw_op, Mapping) else ""
            op_flaw = str(raw_op.get("flaw") or "") if isinstance(raw_op, Mapping) else ""

            # Item A: Videos only have a cover frame to inspect — cover dark/blur cannot alone cut a video.
            media_type_str = str(raw.get("mediaType") or "image").lower()
            if media_type_str == "video" and tier == tier_cut and reason_code in {"dark", "blur"}:
                tier = tier_keep
                reason_code = ""
                reason_label = ""
                keep_asset_id = None
                dup_advisory = False
                detail = VIDEO_COVER_ONLY_DETAIL

            # Item 13 (size): Final-stage guard on BOTH local and model opinions: <800px never cut for blur.
            if jlong is not None and jlong < MIN_BLUR_CHECK_LONG_EDGE and tier == tier_cut:
                if reason_code == "blur" or (
                    _tier_is_cut(op_tier) and (op_flaw in ("糊", "跑焦") or any(tok in op_reason for tok in _BLUR_KEYWORDS))
                ):
                    tier = tier_keep
                    reason_code = ""
                    reason_label = ""
                    keep_asset_id = None
                    dup_advisory = False
                    detail = "预览图不足 800 像素，不按模糊判删。"

            # Item 13 (Live Photo): Final-stage guard on BOTH local and model opinions.
            # Only LOCAL pixel evidence of emptyDark OR duplicate group may keep a Live Photo in 建议删/删除.
            if is_live_photo:
                local_pixel_dark = bool(
                    probe_info.get("probeStatus") == "ok" and probe_info.get("emptyDark") is True
                )
                allowed_live_cut = (reason_code == "dark" and local_pixel_dark) or (reason_code == "duplicate")
                model_soft_cut = _tier_is_cut(op_tier) and any(
                    tok in op_reason for tok in _LIVE_PHOTO_SOFT_KEYWORDS
                )
                if (tier == tier_cut and not allowed_live_cut) or (
                    model_soft_cut and not allowed_live_cut
                ):
                    tier = tier_keep
                    reason_code = ""
                    reason_label = ""
                    keep_asset_id = None
                    dup_advisory = False
                    detail = LIVE_PHOTO_COVER_UNCLEAR_DETAIL

            # Preview-based duplicate is strictly advisory and states which asset is kept.
            if reason_code == "duplicate" and isinstance(keep_asset_id, str) and keep_asset_id:
                dup_advisory = True
                detail = f"基于小图判出的疑似重复（仅供参考），建议保留 {keep_asset_id}。"

            # Preview unreadable / probe failed must always be 可能有用 / 冷处理.
            if not preview_ok or probe_info.get("probeStatus") != "ok":
                tier = tier_keep
                reason_code = ""
                reason_label = ""
                keep_asset_id = None
                dup_advisory = False
                item_unsure = False
                detail = "小图未获取或无法读取，先冷处理保留。" if is_four_tier else "小图未获取或无法读取，按可能有用保留。"

        batch_item: dict[str, Any] = {
            "localIdentifier": lid,
            "flaw": raw_op.get("flaw", "") if isinstance(raw_op, Mapping) else "",
            "picture": _clean_picture(
                raw_op.get("picture") if isinstance(raw_op, Mapping) else None,
                forbidden_ids, excluded_set,
            ),
            "creationDate": raw.get("creationDate"),
            "modificationDate": raw.get("modificationDate"),
            "mediaType": raw.get("mediaType") or "image",
            "isLivePhoto": is_live_photo,
            "isScreenshot": is_screenshot,
            "albumsReadable": albums_readable_by_id[lid],
            "albums": albums_by_id[lid],
            "inExcludedAlbum": False if is_folder_batch else (
                bool(raw.get("inExcludedAlbum")) or (
                    albums_readable_by_id[lid] is True and bool(set(albums_by_id[lid] or []) & excluded_set)
                )
            ),
            "modelAllowed": model_allowed,
            "hasLocation": bool(raw.get("hasLocation", False)),
            "latitude": raw.get("latitude"),
            "longitude": raw.get("longitude"),
            "place": photos_viewing._clean_place_name(raw.get("place")),
            "pixelWidth": raw.get("pixelWidth"),
            "pixelHeight": raw.get("pixelHeight"),
            "previewWidth": raw.get("previewWidth"),
            "previewHeight": raw.get("previewHeight"),
            "judgedImageWidth": jw,
            "judgedImageHeight": jh,
            "judgedImageLongEdge": jlong,
            "durationSec": raw.get("durationSec"),
            "burstIdentifier": raw.get("burstIdentifier"),
            "previewOk": preview_ok,
            "previewCode": str(raw.get("code") or ("ok" if preview_ok else "preview_failed")),
            "previewMessage": str(raw.get("message") or ""),
            "previewFilename": preview_fname,
            "tripId": None if is_screenshot else trip_by_asset.get(lid),
            "suggestedTier": tier,
            "reasonCode": reason_code,
            "reasonLabel": reason_label,
            "detail": detail,
            "keepAssetId": keep_asset_id,
            "duplicateAdvisory": dup_advisory,
            "unsure": item_unsure,
        }
        if item_rule:
            batch_item["rule"] = item_rule
        if item_fix:
            batch_item["fix"] = item_fix
        if item_hit:
            batch_item["hit"] = item_hit
        if isinstance(raw_op, Mapping) and isinstance(raw_op.get("info"), Mapping):
            clean_info, info_truncated = photos_viewing.validate_and_normalize_info(raw_op["info"])
            if clean_info is not None:
                batch_item["info"] = clean_info
                if info_truncated or raw_op.get("infoTruncated") is True:
                    batch_item["infoTruncated"] = True
        if raw.get("favorite") is True:
            batch_item["favorite"] = True
        if albums_readable_by_id[lid] is True:
            item_albums = albums_by_id[lid] or []
            if (made_album_set and bool(set(item_albums) & made_album_set)) or raw.get("madeAlbum") is True:
                batch_item["madeAlbum"] = True
        if isinstance(raw.get("sourcePaths"), list):
            batch_item["sourcePaths"] = [str(p) for p in raw["sourcePaths"] if isinstance(p, str)]
        if isinstance(raw.get("creationDateSource"), str) and raw["creationDateSource"]:
            batch_item["creationDateSource"] = raw["creationDateSource"]
        batch_items.append(batch_item)

    _apply_prior_labels(batch_items, is_four_tier=is_four_tier)
    pre_sim_groups = find_similarity_groups(batch_items, probes_by_id) if is_four_tier else None
    _ensure_group_keeps_one(batch_items, probes_by_id, model_opinions=filtered_opinions, is_four_tier=is_four_tier)
    if is_four_tier:
        _guard_four_tier_duplicate_cuts(
            batch_items,
            probes_by_id,
            model_opinions=filtered_opinions,
            similarity_groups=pre_sim_groups,
        )
    _apply_prior_labels(batch_items, is_four_tier=is_four_tier)

    count_keys = FOUR_TIERS if is_four_tier else footage_tiers.VALID_TIERS
    tier_counts = {t: 0 for t in count_keys}
    for it in batch_items:
        tier_counts[it["suggestedTier"]] = tier_counts.get(it["suggestedTier"], 0) + 1

    batch_payload: dict[str, Any] = {
        "schema_version": BATCH_SCHEMA_VERSION,
        "batch_id": batch_id,
        "sourceKind": source_kind,
        "created_at": created_at,
        "since": since_iso,
        "until": until_iso,
        "limit": limit,
        "exclude_albums": cleaned_excludes,
        "excluded_count": excluded_count,
        "model_name": effective_model_name,
        "judgePromptVersion": "",
        "judgePromptSha256": "",
        "judgeRulesSha256": "",
        "previews_cleaned_at": previews_cleaned_at,
        "truncated": bool(truncated),
        "last_creation_date": last_creation_date,
        "deferred_trip_id": deferred_trip_id,
        "next_since": next_since,
        "trips": trips,
        "items": batch_items,
    }
    if is_folder_batch:
        if isinstance(batch_title, str) and batch_title.strip():
            batch_payload["title"] = batch_title.strip()
        batch_payload["unreadable_count"] = int(unreadable_count)
    return batch_payload, tier_counts


def scan_library(
    *,
    since: str,
    until: str,
    limit: int = DEFAULT_SCAN_LIMIT,
    exclude_albums: Sequence[str] = (),
    exclude_local_ids: Collection[str] | None = None,
    model_opinions: Mapping[str, Mapping[str, JsonValue]] | None = None,
    model_name: str | None = None,
    floor_bytes: int = photos_album_pull.DEFAULT_FLOOR_BYTES,
    media_root: str | Path | None = None,
    build_root: Path | None = None,
    launcher: photos_album_pull.HelperLauncher | None = None,
    free_bytes_fn: Callable[[Path], int | None] = photos_album_pull.disk_free_bytes,
    now_fn: Callable[[], datetime] = _now_local,
    batch_id: str | None = None,
) -> JsonRecord:
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        return {"ok": False, "code": "invalid_argument", "message": "--limit 必须是大于 0 的整数。"}
    if not isinstance(floor_bytes, int) or isinstance(floor_bytes, bool) or floor_bytes < 0:
        return {"ok": False, "code": "invalid_argument", "message": "--floor-bytes 不能为负数。"}

    since_iso, since_dt = _normalize_iso_bound(since, is_end=False)
    until_iso, until_dt = _normalize_iso_bound(until, is_end=True)
    if since_iso is None or since_dt is None:
        return {"ok": False, "code": "invalid_argument", "message": "--since 时间格式无效。"}
    if until_iso is None or until_dt is None:
        return {"ok": False, "code": "invalid_argument", "message": "--until 时间格式无效。"}
    if since_dt > until_dt:
        return {"ok": False, "code": "invalid_argument", "message": "--since 不能晚于 --until。"}

    cleaned_excludes: list[str] = []
    for name in exclude_albums:
        if isinstance(name, str) and name.strip() and name.strip() not in cleaned_excludes:
            cleaned_excludes.append(name.strip())

    excluded_local_set = {lid for lid in (exclude_local_ids or ()) if isinstance(lid, str) and lid}

    root = local_media_root(media_root)
    vol_identity, vol_err = photos_album_pull.capture_volume_identity(root)
    if vol_err or vol_identity is None:
        return {
            "ok": False,
            "code": "disk_disconnected",
            "media_root": str(root),
            "message": "素材盘未挂载或已断开连接，已停止扫描且未退回写本机。",
        }

    free_bytes = free_bytes_fn(root)
    if free_bytes is None:
        return {
            "ok": False,
            "code": "space_unreadable",
            "message": "无法读取素材盘可用空间，已停止扫描。",
        }
    if free_bytes < floor_bytes:
        return {
            "ok": False,
            "code": "no_space",
            "available_bytes": free_bytes,
            "floor_bytes": floor_bytes,
            "message": "磁盘可用空间低于底线，已停止扫描。",
        }

    triage_root = _triage_root(root)
    try:
        photos_album_pull.verify_volume_identity(root, vol_identity)
        _ensure_private_dir(triage_root)
    except OSError as exc:
        if photos_album_pull.is_disk_disconnected_error(exc, root):
            return {"ok": False, "code": "disk_disconnected", "message": "素材盘已断开连接，已停止扫描。"}
        raise

    now_dt = now_fn()
    resolved_batch_id = batch_id or f"triage-{now_dt.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    if not _validate_batch_id(resolved_batch_id):
        return {"ok": False, "code": "invalid_argument", "message": "批次编号格式无效。"}

    scan_lock_path = triage_root / ".scan.lock"
    with photos_album_pull.acquire_file_lock(scan_lock_path) as acquired:
        if not acquired:
            return {
                "ok": False,
                "code": "busy",
                "message": "已有另一个照片扫描任务正在运行，请稍后再试。",
            }

        batch_dir = _resolve_batch_dir(resolved_batch_id, root)
        if batch_dir is None:
            return {"ok": False, "code": "invalid_argument", "message": "批次路径非法。"}
        if batch_dir.exists():
            return {"ok": False, "code": "batch_exists", "batch_id": resolved_batch_id, "message": "该批次目录已存在。"}

        try:
            photos_album_pull.verify_volume_identity(root, vol_identity)
            _ensure_private_dir(batch_dir)
        except OSError as exc:
            if photos_album_pull.is_disk_disconnected_error(exc, root):
                return {"ok": False, "code": "disk_disconnected", "message": "素材盘已断开连接，已停止扫描。"}
            raise
        cleanup_empty_dir = True
        try:
            exclude_ids_passed = exclude_local_ids is not None
            with tempfile.TemporaryDirectory(prefix="photos-triage-preview-") as tmp:
                tmp_path = Path(tmp)
                os.chmod(tmp_path, 0o700)
                result_path = tmp_path / "preview-result.json"
                helper_args = [
                    "--mode",
                    "preview",
                    "--since",
                    since_iso,
                    "--until",
                    until_iso,
                    "--limit",
                    str(limit),
                    "--dest",
                    str(batch_dir),
                    "--floor-bytes",
                    str(floor_bytes),
                    "--result",
                    str(result_path),
                ]
                if cleaned_excludes:
                    exclude_file = tmp_path / "exclude-albums.json"
                    photos_album_pull.write_json_checked(exclude_file, {"albums": cleaned_excludes})
                    os.chmod(exclude_file, 0o600)
                    helper_args.extend(["--exclude-albums-file", str(exclude_file)])
                if exclude_ids_passed:
                    exclude_ids_file = tmp_path / "exclude-ids.json"
                    photos_album_pull.write_json_checked(exclude_ids_file, {"ids": sorted(excluded_local_set)})
                    os.chmod(exclude_ids_file, 0o600)
                    helper_args.extend(["--exclude-ids-file", str(exclude_ids_file)])

                preview_raw = photos_album_pull.invoke_helper(
                    helper_args,
                    result_path=result_path,
                    build_root=build_root,
                    launcher=launcher,
                    timeout=photos_album_pull.compute_helper_timeout(limit),
                )

            auth = preview_raw.get("authorization")
            code = str(preview_raw.get("code") or "")
            if code == "helper_timeout":
                cleanup_empty_dir = False
                return {
                    "ok": False,
                    "code": "helper_timeout",
                    "batch_id": resolved_batch_id,
                    "batch_dir": str(batch_dir),
                    "message": preview_raw.get("message") or "扫描小图超时，已保留暂存目录。",
                }
            if not preview_raw.get("ok") and code == "invalid_argument" and exclude_ids_passed:
                raw_msg = str(preview_raw.get("message") or "")
                if "--exclude-ids-file" in raw_msg:
                    return {
                        "ok": False,
                        "code": "helper_outdated",
                        "message": "照片导出小程序版本太旧，不认识 --exclude-ids-file，请重新编译小程序后再跑。",
                    }
            if isinstance(auth, str) and auth != "authorized" and code.startswith("auth_"):
                return photos_album_pull.auth_failure_payload(auth)
            if not preview_raw.get("ok") and code in _HELPER_PASS_THROUGH_ERRORS:
                err_payload: dict[str, Any] = {
                    "ok": False,
                    "code": code,
                    "authorization": auth,
                    "limited": bool(preview_raw.get("limited", False)),
                    "message": preview_raw.get("message") or "扫描照片库小图失败。",
                }
                if code in {"no_space", "space_unreadable"}:
                    err_payload["truncated"] = True
                return err_payload
            if auth != "authorized":
                return photos_album_pull.auth_failure_payload(str(auth or "unknown"))

            stopped_reason = preview_raw.get("stopped_reason")
            if isinstance(stopped_reason, str) and stopped_reason:
                return {
                    "ok": False,
                    "code": stopped_reason,
                    "truncated": True,
                    "message": preview_raw.get("message") or f"扫描中途停止（{stopped_reason}）。",
                }

            raw_items = preview_raw.get("items")
            if not isinstance(raw_items, list):
                return {
                    "ok": False,
                    "code": "helper_result_unreadable",
                    "message": "小图扫描结果格式无效。",
                }

            all_raw_items: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            for entry in raw_items:
                if not isinstance(entry, dict):
                    continue
                lid = entry.get("localIdentifier")
                if not isinstance(lid, str) or not lid or lid in seen_ids:
                    continue
                seen_ids.add(lid)
                all_raw_items.append(entry)

            raw_returned_count = len(all_raw_items)
            # Use the helper's explicit truncated flag; never guess from len == limit.
            if "truncated" in preview_raw:
                raw_truncated = preview_raw["truncated"]
                if type(raw_truncated) is not bool:
                    return {
                        "ok": False,
                        "code": "helper_result_unreadable",
                        "message": "小图扫描结果的 truncated 字段格式无效。",
                    }
                truncated = raw_truncated
            elif exclude_ids_passed or raw_returned_count >= limit:
                return {
                    "ok": False,
                    "code": "helper_outdated",
                    "message": "照片导出小程序版本太旧，未返回 truncated 字段，请重新编译小程序后再跑。",
                }
            else:
                truncated = False
            deferred_trip_id, last_creation_date, next_since = _compute_truncation_plan(
                all_raw_items,
                truncated=truncated,
                since_dt=since_dt,
            )

            deferred_asset_ids: set[str] = set()
            if deferred_trip_id is not None:
                raw_normal = [it for it in all_raw_items if not bool(it.get("isScreenshot", False))]
                raw_dated_trips, _ = _plan_raw_trips(raw_normal)
                deferred_asset_ids = {
                    aid
                    for seg in raw_dated_trips
                    if seg["trip_id"] == deferred_trip_id
                    for aid in seg["asset_ids"]
                }

            valid_raw_items: list[dict[str, Any]] = []
            already_sent_count = 0
            deferred_count = 0
            for entry in all_raw_items:
                lid = entry["localIdentifier"]
                if lid in deferred_asset_ids:
                    deferred_count += 1
                    skipped_preview = _safe_preview_path(batch_dir, entry.get("previewFilename"))
                    if skipped_preview is not None and skipped_preview.is_file() and not skipped_preview.is_symlink():
                        try:
                            skipped_preview.unlink()
                        except OSError:
                            pass
                    continue
                if lid in excluded_local_set:
                    already_sent_count += 1
                    skipped_preview = _safe_preview_path(batch_dir, entry.get("previewFilename"))
                    if skipped_preview is not None and skipped_preview.is_file() and not skipped_preview.is_symlink():
                        try:
                            skipped_preview.unlink()
                        except OSError:
                            pass
                    continue
                valid_raw_items.append(entry)

            raw_helper_seen = preview_raw.get("already_seen_count")
            helper_already_seen = (
                raw_helper_seen
                if isinstance(raw_helper_seen, int) and not isinstance(raw_helper_seen, bool) and raw_helper_seen >= 0
                else 0
            )
            excluded_count = int(preview_raw.get("excluded_count") or 0)
            batch_payload, tier_counts = _build_batch_payload(
                batch_id=resolved_batch_id,
                created_at=now_dt.isoformat(),
                since_iso=since_iso,
                until_iso=until_iso,
                limit=limit,
                exclude_albums=cleaned_excludes,
                excluded_count=excluded_count,
                valid_raw_items=valid_raw_items,
                batch_dir=batch_dir,
                model_opinions=model_opinions,
                model_name=model_name,
                previews_cleaned_at=None,
                truncated=truncated,
                last_creation_date=last_creation_date,
                deferred_trip_id=deferred_trip_id,
                next_since=next_since,
            )

            raw_items_payload = {
                "schema_version": BATCH_SCHEMA_VERSION,
                "batch_id": resolved_batch_id,
                "items": valid_raw_items,
            }
            photos_album_pull.write_json_checked(
                batch_dir / "raw-items.json",
                raw_items_payload,
                media_root=root,
                volume_identity=vol_identity,
            )
            os.chmod(batch_dir / "raw-items.json", 0o600)

            photos_album_pull.write_json_checked(
                batch_dir / "batch.json",
                batch_payload,
                media_root=root,
                volume_identity=vol_identity,
            )
            os.chmod(batch_dir / "batch.json", 0o600)
            cleanup_empty_dir = False

            batch_items = batch_payload["items"]
            trips = batch_payload["trips"]
            effective_model_name = batch_payload["model_name"]

            return {
                "ok": True,
                "code": "no_matching_assets" if not batch_items else "ok",
                "sourceKind": SOURCE_KIND_ICLOUD,
                "batch_id": resolved_batch_id,
                "batch_dir": str(batch_dir),
                "batch_file": str(batch_dir / "batch.json"),
                "model_name": effective_model_name,
                "total_count": len(batch_items),
                "previewed_count": sum(1 for it in batch_items if it["previewOk"]),
                "preview_failed_count": sum(1 for it in batch_items if not it["previewOk"]),
                "excluded_count": excluded_count,
                "already_sent_count": helper_already_seen + already_sent_count,
                "raw_returned_count": raw_returned_count,
                "deferred_count": deferred_count,
                "truncated": truncated,
                "last_creation_date": last_creation_date,
                "deferred_trip_id": deferred_trip_id,
                "next_since": next_since,
                "trip_count": len(trips),
                "tier_counts": tier_counts,
                "message": (
                    "所选时间范围内没有符合条件的照片。"
                    if not batch_items
                    else f"已扫描 {len(batch_items)} 项，分为 {len(trips)} 趟，批次 {resolved_batch_id}。"
                ),
            }
        except photos_album_pull.DiskDisconnectedError:
            cleanup_empty_dir = False
            return {
                "ok": False,
                "code": "disk_disconnected",
                "message": "写批次文件时素材盘已断开连接，已停止扫描且未退回写本机。",
            }
        except photos_album_pull.NoSpaceError:
            return {
                "ok": False,
                "code": "no_space",
                "message": "写批次文件时磁盘已满，已停止扫描。",
            }
        finally:
            if cleanup_empty_dir and batch_dir.exists():
                shutil.rmtree(batch_dir, ignore_errors=True)


def apply_opinions(
    batch_id: str,
    *,
    model_name: str | None = None,
    opinions_path: Path | None = None,
    media_root: str | Path | None = None,
) -> JsonRecord:
    """Recompute batch.json from saved raw-items.json, existing previews, and viewing/opinions.json without touching Photos."""
    if not _validate_batch_id(batch_id):
        return {"ok": False, "code": "invalid_argument", "message": "批次编号格式无效。"}

    root = local_media_root(media_root)
    vol_identity, vol_err = photos_album_pull.capture_volume_identity(root)
    if vol_err or vol_identity is None:
        return {
            "ok": False,
            "code": "disk_disconnected",
            "media_root": str(root),
            "message": "素材盘未挂载或已断开连接，已停止并入意见。",
        }

    batch_dir = _resolve_batch_dir(batch_id, root)
    if batch_dir is None:
        return {"ok": False, "code": "invalid_argument", "message": "批次编号格式无效。"}
    if not batch_dir.is_dir():
        return {"ok": False, "code": "batch_not_found", "batch_id": batch_id, "message": "找不到该批次。"}

    lock_path = batch_dir / ".triage.lock"
    with photos_album_pull.acquire_file_lock(lock_path) as acquired:
        if not acquired:
            return {"ok": False, "code": "busy", "batch_id": batch_id, "message": "该批次正在被另一个操作占用。"}

        batch, batch_err = _load_batch_file(batch_dir)
        if batch_err or batch is None:
            return {
                "ok": False,
                "code": batch_err or "batch_unreadable",
                "batch_id": batch_id,
                "message": "批次文件缺失或损坏，拒绝并入意见。",
            }

        history = _read_history(batch_dir, batch)
        if history is None:
            return {
                "ok": False,
                "code": "decisions_unreadable",
                "batch_id": batch_id,
                "message": "判断记录文件损坏或无法读取，拒绝重算。",
            }
        if history.count > 0 or len(history.submissions) > 0:
            return {
                "ok": False,
                "code": "batch_has_decisions",
                "batch_id": batch_id,
                "message": "该批次已有人工判断记录，拒绝重算。",
            }

        from intake import phone_transfer

        already_sent, sent_err = phone_transfer._has_sent_or_pending_triage_batch(root, batch_id)
        if sent_err is not None:
            return {
                "ok": False,
                "code": sent_err,
                "batch_id": batch_id,
                "message": "传输状态文件损坏或不可读，拒绝重算。",
            }
        if already_sent:
            return {
                "ok": False,
                "code": "batch_already_sent",
                "batch_id": batch_id,
                "message": "该批次已经发给手机或正在发送，拒绝重算。",
            }

        raw_items, raw_err = _load_raw_items_file(batch_dir)
        if raw_err is not None or raw_items is None:
            return {
                "ok": False,
                "code": raw_err or "raw_items_unreadable",
                "batch_id": batch_id,
                "message": "缺少原始扫描条目或文件损坏，无法在不碰照片库的情况下重算。",
            }

        target_opinions_path = opinions_path if opinions_path is not None else (batch_dir / "viewing" / "opinions.json")
        opinions, op_err = _load_model_opinions_file(target_opinions_path)
        if op_err is not None or opinions is None:
            return {
                "ok": False,
                "code": op_err or "model_opinions_unreadable",
                "batch_id": batch_id,
                "message": "无法读取模型意见文件，拒绝重算。",
            }

        resolved_model_name = model_name
        if resolved_model_name is None and opinions_path is None:
            map_model, map_err = _load_viewing_model_name(batch_dir)
            if map_err is not None:
                return {
                    "ok": False,
                    "code": map_err,
                    "batch_id": batch_id,
                    "message": "无法读取看图模型记录，拒绝重算。",
                }
            resolved_model_name = map_model

        prompt_version, prompt_hash, rules_hash = "", "", ""
        if target_opinions_path == batch_dir / "viewing" / "opinions.json":
            try:
                prompt_version, prompt_hash, rules_hash = _judge_metadata(batch_dir, opinions)
            except ValueError:
                return {
                    "ok": False, "code": "model_opinions_unreadable", "batch_id": batch_id,
                    "message": "判图记录与意见不一致，拒绝重算。",
                }

        created_at = batch.get("created_at")
        since_iso = batch.get("since")
        until_iso = batch.get("until")
        limit = batch.get("limit")
        exclude_albums = batch.get("exclude_albums")
        excluded_count = batch.get("excluded_count")
        previews_cleaned_at = batch.get("previews_cleaned_at")
        if (
            not isinstance(created_at, str)
            or not isinstance(since_iso, str)
            or not isinstance(until_iso, str)
            or type(limit) is not int
            or not isinstance(exclude_albums, list)
            or type(excluded_count) is not int
        ):
            return {
                "ok": False,
                "code": "batch_unreadable",
                "batch_id": batch_id,
                "message": "批次元数据不完整或格式无效，拒绝重算。",
            }

        source_kind = batch_source_kind(batch)
        if source_kind == SOURCE_KIND_FOLDER:
            from intake import photos_folder

            verify_res = photos_folder.verify_folder_batch_hashes(batch_dir, batch=batch)
            if not verify_res.get("ok"):
                return {
                    "ok": False,
                    "code": str(verify_res.get("code") or "source_file_changed"),
                    "batch_id": batch_id,
                    "message": str(verify_res.get("message") or "原文件内容已变化，拒绝并入意见。"),
                }

        batch_payload, tier_counts = _build_batch_payload(
            batch_id=batch_id,
            created_at=created_at,
            since_iso=since_iso,
            until_iso=until_iso,
            limit=limit,
            exclude_albums=exclude_albums,
            excluded_count=excluded_count,
            valid_raw_items=raw_items,
            batch_dir=batch_dir,
            model_opinions=opinions,
            model_name=resolved_model_name,
            prompt_version=prompt_version,
            previews_cleaned_at=previews_cleaned_at if isinstance(previews_cleaned_at, str) else None,
            truncated=bool(batch.get("truncated", False)),
            last_creation_date=batch.get("last_creation_date") if isinstance(batch.get("last_creation_date"), str) else None,
            deferred_trip_id=batch.get("deferred_trip_id") if isinstance(batch.get("deferred_trip_id"), str) else None,
            next_since=batch.get("next_since") if isinstance(batch.get("next_since"), str) else None,
            source_kind=source_kind,
            batch_title=batch.get("title") if isinstance(batch.get("title"), str) else None,
            unreadable_count=int(batch.get("unreadable_count") or 0) if type(batch.get("unreadable_count")) is int else 0,
        )
        batch_payload["judgePromptVersion"] = prompt_version
        batch_payload["judgePromptSha256"] = prompt_hash
        batch_payload["judgeRulesSha256"] = rules_hash

        try:
            photos_album_pull.write_json_checked(
                batch_dir / "batch.json",
                batch_payload,
                media_root=root,
                volume_identity=vol_identity,
            )
            os.chmod(batch_dir / "batch.json", 0o600)
        except photos_album_pull.DiskDisconnectedError:
            return {
                "ok": False,
                "code": "disk_disconnected",
                "batch_id": batch_id,
                "message": "写回批次文件时素材盘已断开连接。",
            }
        except photos_album_pull.NoSpaceError:
            return {
                "ok": False,
                "code": "no_space",
                "batch_id": batch_id,
                "message": "写回批次文件时磁盘空间不足。",
            }

        batch_items = batch_payload["items"]
        trips = batch_payload["trips"]
        effective_model_name = batch_payload["model_name"]
        recheck_consistent_count = sum(
            1 for op in opinions.values() if isinstance(op, Mapping) and op.get("recheckConsistent") is True
        )
        recheck_inconsistent_count = sum(
            1 for op in opinions.values() if isinstance(op, Mapping) and op.get("recheckConsistent") is False
        )
        return {
            "ok": True,
            "code": "ok",
            "batch_id": batch_id,
            "batch_dir": str(batch_dir),
            "batch_file": str(batch_dir / "batch.json"),
            "model_name": effective_model_name,
            "total_count": len(batch_items),
            "previewed_count": sum(1 for it in batch_items if it["previewOk"]),
            "preview_failed_count": sum(1 for it in batch_items if not it["previewOk"]),
            "excluded_count": excluded_count,
            "trip_count": len(trips),
            "tier_counts": tier_counts,
            "recheck_consistent_count": recheck_consistent_count,
            "recheck_inconsistent_count": recheck_inconsistent_count,
            "message": f"已并入看图意见，重算 {len(batch_items)} 项、{len(trips)} 趟。",
        }


def _extract_decisions_envelope(
    decisions: Mapping[str, JsonValue] | str | Path,
) -> tuple[str | None, str | None, list[Mapping[str, JsonValue]] | None, str | None]:
    """Parse strict decision envelope: {batchId, submissionId (32-hex), decisions: [...]}."""
    if isinstance(decisions, (str, Path)):
        path = Path(decisions)
        if path.is_symlink() or not path.is_file():
            return None, None, None, "decisions_unreadable"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None, None, None, "decisions_unreadable"
    elif isinstance(decisions, Mapping):
        raw = decisions
    else:
        return None, None, None, "invalid_decisions"

    if not isinstance(raw, Mapping):
        return None, None, None, "invalid_decisions"

    declared_batch = raw.get("batchId")
    if not isinstance(declared_batch, str) or not declared_batch.strip():
        return None, None, None, "missing_batch_id"
    submission_id = raw.get("submissionId")
    if not isinstance(submission_id, str) or not _SUBMISSION_ID_RE.fullmatch(submission_id):
        return None, None, None, "invalid_submission_id"
    items = raw.get("decisions")
    if not isinstance(items, list):
        return None, None, None, "invalid_decisions"

    out: list[Mapping[str, Any]] = []
    for row in items:
        if not isinstance(row, Mapping):
            return None, None, None, "invalid_decisions"
        out.append(row)
    return declared_batch.strip(), submission_id.lower(), out, None


def record_decisions(
    batch_id: str,
    decisions: Mapping[str, JsonValue] | str | Path,
    *,
    media_root: str | Path | None = None,
    now_fn: Callable[[], datetime] = _now_local,
) -> JsonRecord:
    batch_dir = _resolve_batch_dir(batch_id, media_root)
    if batch_dir is None:
        return {"ok": False, "code": "invalid_argument", "message": "批次编号格式无效。"}
    if not batch_dir.is_dir():
        return {"ok": False, "code": "batch_not_found", "batch_id": batch_id, "message": "找不到该批次。"}

    declared_batch, submission_id, raw_rows, load_err = _extract_decisions_envelope(decisions)
    if load_err or raw_rows is None or declared_batch is None or submission_id is None:
        return {
            "ok": False,
            "code": load_err or "invalid_decisions",
            "batch_id": batch_id,
            "message": "决定文件必须包含顶层 batchId、32 位十六进制 submissionId 和 decisions 列表。",
        }
    if declared_batch != batch_id:
        return {
            "ok": False,
            "code": "batch_id_mismatch",
            "batch_id": batch_id,
            "declared_batch_id": declared_batch,
            "message": "决定文件的 batchId 与目标批次不一致。",
        }

    lock_path = batch_dir / ".triage.lock"
    with photos_album_pull.acquire_file_lock(lock_path) as acquired:
        if not acquired:
            return {"ok": False, "code": "busy", "batch_id": batch_id, "message": "该批次正在被另一个操作占用。"}

        batch, batch_err = _load_batch_file(batch_dir)
        if batch_err or batch is None:
            return {
                "ok": False,
                "code": batch_err or "batch_unreadable",
                "batch_id": batch_id,
                "message": "批次文件缺失或损坏，无法记录决定。",
            }

        history = _read_history(batch_dir, batch)
        if history is None:
            return {"ok": False, "code": "decisions_unreadable", "batch_id": batch_id,
                    "message": "已有判断损坏或无法读取，已停止记录。"}

        previous = history.submissions.get(submission_id)
        now_iso = previous[2] if previous else now_fn().isoformat()
        items_by_id = {it["localIdentifier"]: it for it in batch["items"]}
        batch_model_name = str(batch.get("model_name") or DEFAULT_MODEL_NAME)
        seen_in_submission: dict[str, dict[str, Any]] = {}

        for row in raw_rows:
            lid = row.get("localIdentifier")
            if not isinstance(lid, str) or lid not in items_by_id:
                return {
                    "ok": False,
                    "code": "unknown_asset_id",
                    "batch_id": batch_id,
                    "localIdentifier": lid,
                    "message": "决定中包含不属于本批次的照片标识。",
                }

            # Item 5: Every row MUST explicitly include modificationDate (str or explicit null).
            if "modificationDate" not in row:
                return {
                    "ok": False,
                    "code": "missing_modification_date",
                    "batch_id": batch_id,
                    "localIdentifier": lid,
                    "message": "每条决定都必须显式包含 modificationDate（为空则写 null），禁止自动补齐。",
                }
            mod_val = row["modificationDate"]
            if mod_val is not None and not isinstance(mod_val, str):
                return {
                    "ok": False,
                    "code": "modification_mismatch",
                    "batch_id": batch_id,
                    "localIdentifier": lid,
                    "message": "决定中的 modificationDate 格式无效。",
                }

            batch_item = items_by_id[lid]
            if mod_val != batch_item.get("modificationDate"):
                return {
                    "ok": False,
                    "code": "modification_mismatch",
                    "batch_id": batch_id,
                    "localIdentifier": lid,
                    "message": "决定中的修改时间与批次扫描记录不一致。",
                }

            human_tier = row.get("humanTier") if "humanTier" in row else row.get("human_tier")
            if not isinstance(human_tier, str) or human_tier not in ALL_VALID_TIERS:
                return {
                    "ok": False,
                    "code": "invalid_tier",
                    "batch_id": batch_id,
                    "localIdentifier": lid,
                    "message": "人定档位只能是四档（完美、不错、冷处理、删除）或旧三档（特别好、可能有用、建议删）。",
                }

            review_mode = (
                row.get("reviewMode")
                if "reviewMode" in row
                else (row.get("review_mode") if "review_mode" in row else row.get("mode"))
            )
            if not isinstance(review_mode, str) or review_mode not in VALID_REVIEW_MODES:
                return {
                    "ok": False,
                    "code": "invalid_review_mode",
                    "batch_id": batch_id,
                    "localIdentifier": lid,
                    "message": "复核方式只能是 viewed 或 batch。",
                }

            override_reason_raw = (
                row.get("overrideReason")
                if "overrideReason" in row
                else (row.get("override_reason") if "override_reason" in row else row.get("reason", ""))
            )
            if override_reason_raw is None:
                override_reason = ""
            elif isinstance(override_reason_raw, str):
                override_reason = override_reason_raw.strip()
            else:
                return {
                    "ok": False,
                    "code": "invalid_decisions",
                    "batch_id": batch_id,
                    "localIdentifier": lid,
                    "message": "改档原因必须是文本。",
                }

            based_on_raw = row.get("basedOn")
            if based_on_raw is None or based_on_raw == "":
                based_on: str | None = None
            elif isinstance(based_on_raw, str):
                based_on = based_on_raw.strip()
            else:
                return {
                    "ok": False,
                    "code": "stale_decision",
                    "batch_id": batch_id,
                    "localIdentifier": lid,
                    "message": "basedOn 格式无效。",
                }

            model_name_raw = row.get("modelName") if "modelName" in row else row.get("model_name")
            if isinstance(model_name_raw, str) and model_name_raw.strip():
                model_name = model_name_raw.strip()
            else:
                model_name = batch_model_name

            decided_at_raw = row.get("decidedAt") if "decidedAt" in row else row.get("decided_at")
            if isinstance(decided_at_raw, str) and decided_at_raw.strip():
                decided_at = decided_at_raw.strip()
            else:
                decided_at = now_iso

            suggested_tier = str(batch_item["suggestedTier"])
            suggested_reason = str(batch_item.get("detail") or batch_item.get("reasonLabel") or "")
            suggested_reason_code = str(batch_item.get("reasonCode") or "")

            rec = {
                "schema_version": DECISION_SCHEMA_VERSION,
                "batchId": batch_id,
                "submissionId": submission_id,
                "basedOn": based_on,
                "localIdentifier": lid,
                "modificationDate": mod_val,
                "modelName": model_name,
                "suggestedTier": suggested_tier,
                "suggestedReason": suggested_reason,
                "suggestedReasonCode": suggested_reason_code,
                "humanTier": str(human_tier),
                "overrideReason": override_reason,
                "reviewMode": str(review_mode),
                "decidedAt": decided_at,
            }
            if not _valid_phone_fields(row):
                return {"ok": False, "code": "invalid_decisions", "message": "实发档、剪辑选择或照片改名无效，请检查后重试。"}
            rec.update({k: row[k] for k in ("shownTier", "toEdit", "naming") if k in row})
            if "naming" in row:
                from intake import phone_pack

                rec["naming"] = phone_pack.clean_naming(row["naming"])
            rec["decisionFingerprint"] = _decision_fingerprint(rec)
            if lid in seen_in_submission:
                if seen_in_submission[lid] != rec:
                    return {"ok": False, "code": "duplicate_asset_in_decisions", "batch_id": batch_id,
                            "localIdentifier": lid, "message": "同一次提交里对同一张照片给出了冲突的决定。"}
                continue
            seen_in_submission[lid] = rec

        normalized_rows = [seen_in_submission[lid] for lid in sorted(seen_in_submission)]
        digest = stable_json_hash(normalized_rows)
        if previous:
            if previous[1] != digest:
                return {"ok": False, "code": "submission_conflict", "batch_id": batch_id,
                        "submissionId": submission_id, "message": "该提交编号已被使用且内容不同。"}
            path = previous[0]
        else:
            for rec in normalized_rows:
                lid = rec["localIdentifier"]
                expected = history.latest.get(lid, {}).get("decisionFingerprint")
                if rec["basedOn"] != expected:
                    return {"ok": False, "code": "stale_decision", "batch_id": batch_id,
                            "localIdentifier": lid, "expected_based_on": expected,
                            "message": "请根据最新判断重新改档。"}
            directory = batch_dir / "decisions"
            path = directory / f"{history.sequence + 1:06d}-{submission_id}.json"
            doc = {"batchId": batch_id, "submissionId": submission_id, "recordedAt": now_iso,
                   "submissionDigest": digest, "decisions": normalized_rows}
            try:
                directory.mkdir(mode=0o700, exist_ok=True)
                if history.sequence >= 999999 or os.path.lexists(path):
                    raise FileExistsError("no free submission number")
                write_json_atomic(path, doc, random_temp=True, temp_prefix=".pending-", temp_suffix=".tmp",
                                  create_parent=False, fsync=True, cleanup="error")
            except OSError as exc:
                return {"ok": False, "code": "no_space" if exc.errno == errno.ENOSPC else "write_failed",
                        "batch_id": batch_id, "message": "判断未写入，请重试。"}

        added = 0 if previous else len(normalized_rows)
        return {
            "ok": True, "code": "ok", "batch_id": batch_id, "submissionId": submission_id,
            "replayed_submission": bool(previous), "recorded_count": added,
            "skipped_duplicate_count": len(normalized_rows) - added,
            "total_records": history.count + added, "decisions_file": str(path),
            "message": "该提交已记录。" if previous else f"已记录 {added} 条决定。",
        }


def _empty_stats_bucket() -> JsonRecord:
    return {
        "unknown_shown_count": 0,
        "decided_count": 0,
        "agreed_count": 0,
        "overridden_count": 0,
        "rescued_from_delete_count": 0,
        "tier_counts": {t: 0 for t in footage_tiers.VALID_TIERS},
    }


def _add_to_stats(bucket: JsonRecord, rec: Mapping[str, JsonValue]) -> None:
    bucket["decided_count"] += 1
    if "shownTier" not in rec:
        bucket["unknown_shown_count"] += 1
    suggested = rec.get("shownTier", rec["suggestedTier"])
    human = rec["humanTier"]
    if human == suggested:
        bucket["agreed_count"] += 1
    else:
        bucket["overridden_count"] += 1
    if _tier_is_cut(suggested) and not _tier_is_cut(human):
        bucket["rescued_from_delete_count"] += 1
    bucket["tier_counts"][human] = bucket["tier_counts"].get(human, 0) + 1


def report_batch(
    batch_id: str,
    *,
    media_root: str | Path | None = None,
) -> JsonRecord:
    batch_dir = _resolve_batch_dir(batch_id, media_root)
    if batch_dir is None:
        return {"ok": False, "code": "invalid_argument", "message": "批次编号格式无效。"}
    if not batch_dir.is_dir():
        return {"ok": False, "code": "batch_not_found", "batch_id": batch_id, "message": "找不到该批次。"}

    batch, batch_err = _load_batch_file(batch_dir)
    if batch_err or batch is None:
        return {
            "ok": False,
            "code": batch_err or "batch_unreadable",
            "batch_id": batch_id,
            "message": "批次文件缺失或损坏，无法统计。",
        }

    history = _read_history(batch_dir, batch)
    if history is None:
        return {
            "ok": False,
            "code": "decisions_unreadable",
            "batch_id": batch_id,
            "message": "判断记录文件损坏或无法读取，无法统计。",
        }

    latest_by_id = history.latest
    viewed = _empty_stats_bucket()
    batch_mode = _empty_stats_bucket()
    overall = _empty_stats_bucket()

    for rec in latest_by_id.values():
        _add_to_stats(overall, rec)
        if rec["reviewMode"] == "viewed":
            _add_to_stats(viewed, rec)
        else:
            _add_to_stats(batch_mode, rec)

    total_assets = len(batch["items"])
    decided_assets = len(latest_by_id)
    undecided_assets = total_assets - decided_assets

    return {
        "ok": True,
        "code": "ok",
        "batch_id": batch_id,
        "total_assets": total_assets,
        "decided_assets": decided_assets,
        "undecided_assets": undecided_assets,
        "complete": total_assets > 0 and undecided_assets == 0,
        "total_decision_records": history.count,
        "overall": overall,
        "viewed": viewed,
        "batch": batch_mode,
        "message": (
            f"批次 {batch_id}：已决 {decided_assets}/{total_assets}，"
            f"同意 {overall['agreed_count']}，改档 {overall['overridden_count']}，"
            f"不知道实发档 {overall['unknown_shown_count']} 张，"
            f"从建议删救回 {overall['rescued_from_delete_count']}。"
        ),
    }


def _cut_write_error(lock_path: Path) -> JsonRecord | None:
    try:
        with photos_album_pull.acquire_file_lock(lock_path) as available:
            if available:
                return None
    except OSError:
        return {"ok": False, "code": "dest_unwritable", "message": "无法检查相册写入锁。"}
    return {"ok": False, "code": "previous_write_running",
            "message": "上一次写入「建议删」还未结束，请稍后重试。"}


def add_assets_to_album(
    album: str,
    items: Sequence[Mapping[str, JsonValue]],
    *,
    media_root: str | Path | None = None,
    build_root: Path | None = None,
    launcher: photos_album_pull.HelperLauncher | None = None,
) -> JsonRecord:
    if album not in ALLOWED_WRITE_ALBUMS:
        return {
            "ok": False,
            "code": "album_not_allowed",
            "album": album,
            "message": "相册名不在白名单内，只允许写入「特别好」或「建议删」。",
        }

    # Item B: album-add ONLY accepts items carrying explicit modificationDate (str or null).
    payload_items: list[dict[str, Any]] = []
    for entry in items:
        lid = entry.get("localIdentifier")
        if not isinstance(lid, str) or not lid:
            return {"ok": False, "code": "invalid_argument", "album": album, "message": "缺少照片标识。"}
        if "modificationDate" not in entry:
            return {"ok": False, "code": "invalid_argument", "album": album, "message": "每条写入项都必须显式提供 modificationDate。"}
        mod_val = entry["modificationDate"]
        if mod_val is not None and not isinstance(mod_val, str):
            return {"ok": False, "code": "invalid_argument", "album": album, "message": "modificationDate 必须是文本或 null。"}
        payload_items.append({"localIdentifier": lid, "modificationDate": mod_val})

    lock_args = []
    if album == footage_tiers.TIER_CUT:
        app_lock = _triage_root(media_root) / _CUT_APP_LOCK
        error = _cut_write_error(app_lock)
        if error:
            return {**error, "album": album}
        lock_args = ["--app-lock", str(app_lock)]

    timeout = photos_album_pull.PER_ITEM_TIMEOUT_SECONDS
    with tempfile.TemporaryDirectory(prefix="photos-triage-album-add-") as tmp:
        tmp_path = Path(tmp)
        ids_file = tmp_path / "ids.json"
        result_path = tmp_path / "album-add-result.json"
        photos_album_pull.write_json_checked(ids_file, {"items": payload_items})
        raw = photos_album_pull.invoke_helper(
            [
                "--mode",
                "album-add",
                "--deadline", str(time.time() + timeout),
                *lock_args,
                "--album",
                album,
                "--ids-file",
                str(ids_file),
                "--result",
                str(result_path),
            ],
            result_path=result_path,
            build_root=build_root,
            launcher=launcher,
            timeout=timeout,
        )

    auth = raw.get("authorization")
    code = str(raw.get("code") or "")
    if isinstance(auth, str) and auth != "authorized" and code.startswith("auth_"):
        return photos_album_pull.auth_failure_payload(auth, {"album": album})
    if not raw.get("ok"):
        out: dict[str, Any] = {
            "ok": False,
            "code": code or "album_write_failed",
            "authorization": auth,
            "limited": bool(raw.get("limited", False)),
            "album": album,
            "message": raw.get("message") or f"写入相册「{album}」失败。",
        }
        if isinstance(raw.get("existing_count"), int):
            out["existing_count"] = raw["existing_count"]
        return out
    if auth != "authorized":
        return photos_album_pull.auth_failure_payload(str(auth or "unknown"), {"album": album})
    return raw


def apply_batch(
    batch_id: str,
    *,
    confirm: bool = False,
    trip: str | None = None,
    media_root: str | Path | None = None,
    build_root: Path | None = None,
    launcher: photos_album_pull.HelperLauncher | None = None,
    now_fn: Callable[[], datetime] = _now_local,
) -> JsonRecord:
    if not confirm:
        return {
            "ok": False,
            "code": "confirm_required",
            "batch_id": batch_id,
            "message": "写入照片库相册前必须显式确认（--confirm）。",
        }

    batch_dir = _resolve_batch_dir(batch_id, media_root)
    if batch_dir is None:
        return {"ok": False, "code": "invalid_argument", "message": "批次编号格式无效。"}
    if not batch_dir.is_dir():
        return {"ok": False, "code": "batch_not_found", "batch_id": batch_id, "message": "找不到该批次。"}

    root = local_media_root(media_root)
    cut_lock_path = _triage_root(root) / ".cut-album.lock"
    lock_path = batch_dir / ".triage.lock"
    with photos_album_pull.acquire_file_lock(lock_path) as acquired:
        if not acquired:
            return {"ok": False, "code": "busy", "batch_id": batch_id, "message": "该批次正在被另一个操作占用。"}

        batch, batch_err = _load_batch_file(batch_dir)
        if batch_err or batch is None:
            return {
                "ok": False,
                "code": batch_err or "batch_unreadable",
                "batch_id": batch_id,
                "message": "批次文件缺失或损坏，拒绝写入相册。",
            }

        if batch_source_kind(batch) == SOURCE_KIND_FOLDER or any(
            is_folder_local_id(it.get("localIdentifier")) for it in batch.get("items", [])
        ):
            return {
                "ok": False,
                "code": "folder_batch_no_album",
                "batch_id": batch_id,
                "message": "文件夹来源批次不写入照片库相册。",
            }

        history = _read_history(batch_dir, batch)
        if history is None:
            return {
                "ok": False,
                "code": "decisions_unreadable",
                "batch_id": batch_id,
                "message": "判断记录文件损坏或无法读取，拒绝写入相册。",
            }

        batch_items = batch["items"]
        if not batch_items:
            return {
                "ok": False,
                "code": "batch_empty",
                "batch_id": batch_id,
                "message": "该批次没有任何照片，无需写入相册。",
            }

        # Item 1: Single-trip scoping (screenshots stay outside all trips).
        distinct_trips: list[str] = []
        for it in batch_items:
            if it.get("isScreenshot") is True:
                continue
            if "tripId" in it and it["tripId"] is None:
                continue
            tid = str(it.get("tripId") or "trip-undated")
            if tid not in distinct_trips:
                distinct_trips.append(tid)

        if trip is None:
            if not distinct_trips:
                return {
                    "ok": False,
                    "code": "trip_not_found",
                    "batch_id": batch_id,
                    "available_trips": [],
                    "message": f"批次 {batch_id} 没有可执行的非截屏趟次。",
                }
            if len(distinct_trips) > 1:
                return {
                    "ok": False,
                    "code": "trip_required",
                    "batch_id": batch_id,
                    "available_trips": distinct_trips,
                    "message": "该批次包含多趟（含截屏组），请通过 --trip 指定本次要执行的趟次。",
                }
            selected_trip = distinct_trips[0]
        else:
            if trip not in distinct_trips:
                return {
                    "ok": False,
                    "code": "trip_not_found",
                    "batch_id": batch_id,
                    "trip": trip,
                    "available_trips": distinct_trips,
                    "message": f"批次 {batch_id} 中找不到趟次 {trip}。",
                }
            selected_trip = trip

        scoped_items, excluded_count, unreadable_count = _select_trip_items(batch, selected_trip)
        omitted_count = excluded_count + unreadable_count
        if not scoped_items:
            if unreadable_count > 0:
                return {
                    "ok": False,
                    "code": "album_ownership_unreadable",
                    "batch_id": batch_id,
                    "trip_id": selected_trip,
                    "omitted_count": omitted_count,
                    "message": "本趟照片相册归属无法判明，为防隐私泄出已拒绝写入相册。",
                }
            return {
                "ok": False,
                "code": "no_packable_items",
                "batch_id": batch_id,
                "trip_id": selected_trip,
                "omitted_count": omitted_count,
                "message": "排除不可外传相册后本趟没有可写入相册的照片。",
            }

        latest_by_id = history.latest
        missing_ids = [it["localIdentifier"] for it in scoped_items if it["localIdentifier"] not in latest_by_id]
        if missing_ids:
            return {
                "ok": False,
                "code": "incomplete_decisions",
                "batch_id": batch_id,
                "trip_id": selected_trip,
                "missing_count": len(missing_ids),
                "missing_ids": missing_ids,
                "message": f"趟次 {selected_trip} 还有 {len(missing_ids)} 张照片缺少人工决定，已拒绝写入相册。",
            }

        by_album: dict[str, list[dict[str, Any]]] = {album: [] for album in ALLOWED_WRITE_ALBUMS}
        kept_count = 0
        for it in scoped_items:
            lid = it["localIdentifier"]
            dec = latest_by_id[lid]
            target_tier = dec["humanTier"]
            album_tier = TIER4_TO_DESK_TIER.get(target_tier, target_tier)
            if album_tier in by_album:
                by_album[album_tier].append(
                    {
                        "localIdentifier": lid,
                        "modificationDate": dec.get("modificationDate"),
                    }
                )
            else:
                kept_count += 1

        album_results: dict[str, dict[str, Any]] = {}
        total_added = 0
        total_skipped = 0
        total_skipped_existing = 0
        total_skipped_modified = 0
        total_not_found = 0
        all_added_ids: list[str] = []
        all_skipped_existing_ids: list[str] = []
        all_skipped_modified_ids: list[str] = []
        all_not_found_ids: list[str] = []
        cut_blocked_existing_count: int | None = None
        cut_expected_count: int | None = None

        best_album = footage_tiers.TIER_BEST
        cut_album = footage_tiers.TIER_CUT

        def _process_album(album_name: str, targets: list[JsonRecord]) -> JsonRecord | None:
            nonlocal total_added, total_skipped, total_skipped_existing, total_skipped_modified, total_not_found
            nonlocal cut_blocked_existing_count, cut_expected_count

            if not targets:
                album_results[album_name] = {
                    "ok": True,
                    "code": "ok",
                    "album": album_name,
                    "album_total_count": 0,
                    "requested_count": 0,
                    "added_count": 0,
                    "skipped_count": 0,
                    "skipped_existing_count": 0,
                    "skipped_modified_count": 0,
                    "not_found_count": 0,
                    "added_ids": [],
                    "skipped_existing_ids": [],
                    "skipped_modified_ids": [],
                    "not_found_ids": [],
                }
                return None

            if album_name == cut_album:
                st = photos_album_pull.check_status(
                    album=album_name,
                    prompt=False,
                    build_root=build_root,
                    launcher=launcher,
                )
                if not st.get("ok"):
                    return {
                        "ok": False,
                        "code": str(st.get("code") or "status_failed"),
                        "authorization": st.get("authorization"),
                        "limited": bool(st.get("limited", False)),
                        "batch_id": batch_id,
                        "trip_id": selected_trip,
                        "failed_album": album_name,
                        "albums": album_results,
                        "message": st.get("message") or "检查「建议删」相册状态失败。",
                    }
                album_count = st.get("album_count")
                if isinstance(album_count, int) and album_count > 1:
                    return {
                        "ok": False,
                        "code": "album_ambiguous",
                        "batch_id": batch_id,
                        "trip_id": selected_trip,
                        "failed_album": album_name,
                        "albums": album_results,
                        "message": f"存在 {album_count} 个同名「{album_name}」相册，拒绝写入。",
                    }
                if st.get("album_found") is True:
                    existing_cut_count = st.get("asset_count")
                    if not isinstance(existing_cut_count, int) or isinstance(existing_cut_count, bool):
                        return {
                            "ok": False,
                            "code": "helper_result_unreadable",
                            "batch_id": batch_id,
                            "trip_id": selected_trip,
                            "failed_album": album_name,
                            "albums": album_results,
                            "message": "无法读取「建议删」相册现有张数，已停止写入。",
                        }

            res = add_assets_to_album(
                album_name,
                targets,
                media_root=root,
                build_root=build_root,
                launcher=launcher,
            )
            if not res.get("ok"):
                err_code = str(res.get("code") or "album_write_failed")
                if album_name == cut_album and err_code == "cut_album_not_empty":
                    existing_cnt = int(res.get("existing_count") or 0)
                    cut_blocked_existing_count = existing_cnt
                    cut_expected_count = None
                    album_results[album_name] = {
                        "ok": False,
                        "code": "cut_album_not_empty",
                        "album": album_name,
                        "existing_count": existing_cnt,
                        "requested_count": len(targets),
                        "added_count": 0,
                        "skipped_count": 0,
                        "skipped_existing_count": 0,
                        "skipped_modified_count": 0,
                        "not_found_count": 0,
                        "added_ids": [],
                        "skipped_existing_ids": [],
                        "skipped_modified_ids": [],
                        "not_found_ids": [],
                        "message": f"「建议删」相册当前还有 {existing_cnt} 张未清空，本次未写入。",
                    }
                    return None
                return {
                    "ok": False,
                    "code": err_code,
                    "authorization": res.get("authorization"),
                    "limited": bool(res.get("limited", False)),
                    "batch_id": batch_id,
                    "trip_id": selected_trip,
                    "failed_album": album_name,
                    "albums": album_results,
                    "message": res.get("message") or f"写入相册「{album_name}」失败。",
                }

            added_ids = list(res.get("added_ids") or [])
            skipped_existing_ids = list(res.get("skipped_existing_ids") or [])
            skipped_modified_ids = list(res.get("skipped_modified_ids") or [])
            not_found_ids = list(res.get("not_found_ids") or [])

            added_count = int(res.get("added_count", len(added_ids)))
            skipped_existing_count = int(res.get("skipped_existing_count", len(skipped_existing_ids)))
            skipped_modified_count = int(res.get("skipped_modified_count", len(skipped_modified_ids)))
            skipped_count = int(res.get("skipped_count", skipped_existing_count + skipped_modified_count))
            not_found_count = int(res.get("not_found_count", len(not_found_ids)))

            raw_total = res.get("album_total_count")
            readback_ok = res.get("readback_verified") is True and isinstance(raw_total, int) and not isinstance(raw_total, bool)
            member_ids = res.get("album_member_ids")
            if album_name == cut_album:
                expected_cut_set = set(added_ids) | set(skipped_existing_ids)
                if not readback_ok or not isinstance(member_ids, list) or set(member_ids) != expected_cut_set or len(member_ids) != raw_total:
                    return {
                        "ok": False,
                        "code": "readback_mismatch",
                        "batch_id": batch_id,
                        "trip_id": selected_trip,
                        "failed_album": album_name,
                        "albums": album_results,
                        "message": "写入「建议删」相册后回读成员与预期不一致，拒绝输出预期张数。",
                    }
                cut_expected_count = int(raw_total)

            album_total_count = int(raw_total) if isinstance(raw_total, int) and not isinstance(raw_total, bool) else (added_count + skipped_existing_count)

            album_results[album_name] = {
                "ok": True,
                "code": "ok",
                "album": album_name,
                "album_created": bool(res.get("album_created", False)),
                "readback_verified": readback_ok,
                "album_total_count": album_total_count,
                "requested_count": len(targets),
                "added_count": added_count,
                "skipped_count": skipped_count,
                "skipped_existing_count": skipped_existing_count,
                "skipped_modified_count": skipped_modified_count,
                "not_found_count": not_found_count,
                "added_ids": added_ids,
                "skipped_existing_ids": skipped_existing_ids,
                "skipped_modified_ids": skipped_modified_ids,
                "not_found_ids": not_found_ids,
            }

            total_added += added_count
            total_skipped += skipped_count
            total_skipped_existing += skipped_existing_count
            total_skipped_modified += skipped_modified_count
            total_not_found += not_found_count
            all_added_ids.extend(added_ids)
            all_skipped_existing_ids.extend(skipped_existing_ids)
            all_skipped_modified_ids.extend(skipped_modified_ids)
            all_not_found_ids.extend(not_found_ids)
            return None

        # Serialize the trip, including status checks and readback. Probe before either album
        # so a surviving helper cannot leave a mixed trip half applied.
        has_cut = bool(by_album[cut_album])
        with (photos_album_pull.acquire_file_lock(cut_lock_path) if has_cut else nullcontext(True)) as acquired:
            if not acquired:
                return {"ok": False, "code": "busy", "batch_id": batch_id, "trip_id": selected_trip,
                        "message": "已有另一个批次正在操作「建议删」相册，请稍后再试。"}
            if has_cut:
                error = _cut_write_error(cut_lock_path.with_name(_CUT_APP_LOCK))
                if error:
                    return {**error, "batch_id": batch_id, "trip_id": selected_trip, "failed_album": cut_album}
            for album_name in (best_album, cut_album):
                error = _process_album(album_name, by_album[album_name])
                if error:
                    return error

        if cut_blocked_existing_count is not None:
            # Item 6: Failure result gives existing_count ONLY, NEVER cutExpectedCount!
            blocked_summary = {
                "ok": False,
                "code": "cut_album_not_empty",
                "batch_id": batch_id,
                "trip_id": selected_trip,
                "applied_at": now_fn().isoformat(),
                "existing_count": cut_blocked_existing_count,
                "cut_album_existing_count": cut_blocked_existing_count,
                "omitted_count": omitted_count,
                "kept_count": kept_count,
                "added_count": total_added,
                "skipped_count": total_skipped,
                "skipped_existing_count": total_skipped_existing,
                "skipped_modified_count": total_skipped_modified,
                "not_found_count": total_not_found,
                "added_ids": all_added_ids,
                "skipped_existing_ids": all_skipped_existing_ids,
                "skipped_modified_ids": all_skipped_modified_ids,
                "not_found_ids": all_not_found_ids,
                "albums": album_results,
                "message": (
                    f"「建议删」相册当前已有 {cut_blocked_existing_count} 张照片尚未清空，本次未写入「建议删」；"
                    f"「特别好」已照常处理（新加 {album_results[best_album]['added_count']} 张）。"
                ),
            }
            try:
                photos_album_pull.write_json_checked(batch_dir / "apply-result.json", blocked_summary)
                os.chmod(batch_dir / "apply-result.json", 0o600)
            except photos_album_pull.NoSpaceError:
                pass
            return blocked_summary

        summary = {
            "ok": True,
            "code": "ok",
            "batch_id": batch_id,
            "trip_id": selected_trip,
            "applied_at": now_fn().isoformat(),
            "cutExpectedCount": cut_expected_count,
            "omitted_count": omitted_count,
            "kept_count": kept_count,
            "added_count": total_added,
            "skipped_count": total_skipped,
            "skipped_existing_count": total_skipped_existing,
            "skipped_modified_count": total_skipped_modified,
            "not_found_count": total_not_found,
            "added_ids": all_added_ids,
            "skipped_existing_ids": all_skipped_existing_ids,
            "skipped_modified_ids": all_skipped_modified_ids,
            "not_found_ids": all_not_found_ids,
            "albums": album_results,
            "message": (
                f"已执行趟次 {selected_trip} 写入：新加 {total_added} 张，跳过 {total_skipped} 张"
                f"（已在相册 {total_skipped_existing}，已修改 {total_skipped_modified}），"
                f"找不到 {total_not_found} 张，保留未入相册 {kept_count} 张。"
                + (f"「建议删」核对总数 {cut_expected_count} 张。" if cut_expected_count is not None else "")
                + (f"已剔除未参评 {omitted_count} 张。" if omitted_count > 0 else "")
            ),
        }
        try:
            photos_album_pull.write_json_checked(batch_dir / "apply-result.json", summary)
            os.chmod(batch_dir / "apply-result.json", 0o600)
        except photos_album_pull.NoSpaceError:
            return {
                "ok": False,
                "code": "no_space",
                "batch_id": batch_id,
                "albums": album_results,
                "message": "写执行结果时磁盘已满。",
            }
        return summary


def clean_batch(
    batch_id: str,
    *,
    media_root: str | Path | None = None,
    now_fn: Callable[[], datetime] = _now_local,
) -> JsonRecord:
    batch_dir = _resolve_batch_dir(batch_id, media_root)
    if batch_dir is None:
        return {"ok": False, "code": "invalid_argument", "message": "批次编号格式无效。"}
    if not batch_dir.is_dir():
        return {"ok": False, "code": "batch_not_found", "batch_id": batch_id, "message": "找不到该批次。"}

    lock_path = batch_dir / ".triage.lock"
    with photos_album_pull.acquire_file_lock(lock_path) as acquired:
        if not acquired:
            return {"ok": False, "code": "busy", "batch_id": batch_id, "message": "该批次正在被另一个操作占用。"}

        batch, batch_err = _load_batch_file(batch_dir)
        if batch_err or batch is None:
            return {
                "ok": False,
                "code": batch_err or "batch_unreadable",
                "batch_id": batch_id,
                "message": "批次文件缺失或损坏，拒绝清理。",
            }

        # Item 4: Validate EVERY previewFilename in batch.json BEFORE deleting anything.
        import stat as _stat

        protected_names = {"batch.json", "decisions", "apply-result.json", ".triage.lock"}
        targets: set[Path] = set()
        for it in batch["items"]:
            pf = it.get("previewFilename")
            if pf is None:
                continue
            if not isinstance(pf, str) or not _CLEANABLE_PREVIEW_RE.fullmatch(pf) or pf in protected_names:
                return {
                    "ok": False,
                    "code": "invalid_preview_filename",
                    "batch_id": batch_id,
                    "previewFilename": pf,
                    "message": "批次文件包含不符合 preview_数字.jpg 规则的 previewFilename，已拒绝清理且未删任何文件。",
                }
            p = batch_dir / pf
            if not path_inside(p, batch_dir):
                return {
                    "ok": False,
                    "code": "invalid_preview_filename",
                    "batch_id": batch_id,
                    "previewFilename": pf,
                    "message": "批次文件包含越界 previewFilename，已拒绝清理且未删任何文件。",
                }
            try:
                st = os.lstat(p)
            except FileNotFoundError:
                continue
            if not _stat.S_ISREG(st.st_mode):
                return {
                    "ok": False,
                    "code": "invalid_preview_filename",
                    "batch_id": batch_id,
                    "previewFilename": pf,
                    "message": "小图目标不是普通文件，已拒绝清理且未删任何文件。",
                }
            targets.add(p)

        for child in batch_dir.iterdir():
            name = child.name
            if name in protected_names:
                continue
            if not (_CLEANABLE_PREVIEW_RE.fullmatch(name) or name == ".app.lock"):
                continue
            try:
                st = os.lstat(child)
            except OSError:
                continue
            if _stat.S_ISREG(st.st_mode) and path_inside(child, batch_dir):
                targets.add(child)

        removed_count = 0
        removed_bytes = 0
        for target in sorted(targets):
            try:
                size = target.stat().st_size
                target.unlink()
                removed_count += 1
                removed_bytes += size
            except FileNotFoundError:
                continue

        batch["previews_cleaned_at"] = now_fn().isoformat()
        try:
            photos_album_pull.write_json_checked(batch_dir / "batch.json", batch)
            os.chmod(batch_dir / "batch.json", 0o600)
        except photos_album_pull.NoSpaceError:
            return {
                "ok": False,
                "code": "no_space",
                "batch_id": batch_id,
                "removed_count": removed_count,
                "message": "已删小图，但更新批次文件时磁盘已满。",
            }

        return {
            "ok": True,
            "code": "ok",
            "batch_id": batch_id,
            "removed_count": removed_count,
            "removed_bytes": removed_bytes,
            "decisions_preserved": True,
            "message": f"已清理批次 {batch_id} 的 {removed_count} 张小图，保留了批次与判断记录。",
        }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="本机照片库分档整理（拉小图分趟分档、追加记录人定、统计、写入「特别好/建议删」相册、清理小图）。"
    )
    parser.add_argument("--json", dest="top_json", action="store_true", help="输出结构化 JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="取小图、分趟并用本机规则分档，生成批次文件")
    p_scan.add_argument("--since", required=True, help="起始时间（ISO 日期或时间）")
    p_scan.add_argument("--until", required=True, help="结束时间（ISO 日期或时间）")
    p_scan.add_argument("--limit", type=int, default=DEFAULT_SCAN_LIMIT, help=f"最多扫描张数，默认 {DEFAULT_SCAN_LIMIT}")
    p_scan.add_argument("--exclude-album", action="append", default=[], help="排除的相册名，可重复传入")
    p_scan.add_argument("--model-opinions", type=Path, default=None, help="可选的外部模型意见 JSON（不主动调模型）")
    p_scan.add_argument("--model-name", default=None, help="外部模型名（配合 --model-opinions 使用）")
    p_scan.add_argument("--floor-bytes", type=int, default=photos_album_pull.DEFAULT_FLOOR_BYTES, help="磁盘最低保留字节数")
    p_scan.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_record = sub.add_parser("record", help="追加写入人工判断记录（幂等防重）")
    p_record.add_argument("batch_id", help="批次编号")
    p_record.add_argument("--decisions", required=True, type=Path, help="人工决定 JSON 文件")
    p_record.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_report = sub.add_parser("report", help="统计同意数、改档数与从建议删救回数（逐张/整批分开）")
    p_report.add_argument("batch_id", help="批次编号")
    p_report.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_apply = sub.add_parser("apply", help="按完整人工决定写入「特别好」「建议删」相册")
    p_apply.add_argument("batch_id", help="批次编号")
    p_apply.add_argument("--trip", default=None, help="多趟批次必填，指定本次要写入的趟次 ID")
    p_apply.add_argument("--confirm", action="store_true", help="显式确认写入相册")
    p_apply.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_clean = sub.add_parser("clean", help="只删除本批次小图，保留批次与判断记录")
    p_clean.add_argument("batch_id", help="批次编号")
    p_clean.add_argument("--json", action="store_true", help="输出结构化 JSON")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False) or getattr(args, "top_json", False))

    if args.command == "scan":
        opinions = None
        if args.model_opinions is not None:
            opinions, err = _load_model_opinions_file(args.model_opinions)
            if err:
                result = {"ok": False, "code": err, "message": "无法读取模型意见文件。"}
            else:
                result = scan_library(
                    since=args.since,
                    until=args.until,
                    limit=args.limit,
                    exclude_albums=args.exclude_album,
                    model_opinions=opinions,
                    model_name=args.model_name,
                    floor_bytes=args.floor_bytes,
                )
        else:
            result = scan_library(
                since=args.since,
                until=args.until,
                limit=args.limit,
                exclude_albums=args.exclude_album,
                floor_bytes=args.floor_bytes,
            )
    elif args.command == "record":
        result = record_decisions(args.batch_id, args.decisions)
    elif args.command == "report":
        result = report_batch(args.batch_id)
    elif args.command == "apply":
        result = apply_batch(args.batch_id, confirm=args.confirm, trip=args.trip)
    elif args.command == "clean":
        result = clean_batch(args.batch_id)
    else:
        result = {"ok": False, "code": "invalid_command", "message": "未知子命令。"}

    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result.get("message") or ("完成。" if result.get("ok") else "失败。"))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

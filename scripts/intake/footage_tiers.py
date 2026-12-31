#!/usr/bin/env python3
"""Three-tier footage triage (特别好 / 可能有用 / 建议删), trash/skip apply, and undo.

Implements:
- suggest_tiers: deterministic defect checks first (corrupt, dark, short, blur,
  accidental, exact/burst duplicate), model opinions only as supplement,
  single-day-single-place protection, live keeper SHA-256 verification,
  in-use protection, <=10% cap on 特别好, and Live Photo pair coupling.
- apply_tiers: executes user-confirmed decisions with cut_mode="trash"|"skip".
  - "trash" moves library files into recoverable 30-day trash via MediaTrashFlow
    and delegates single-usable-segment videos to F24 split_long_video.
  - "skip" never touches camera cards, external volumes, or paths outside
    local_media_root(), and never calls media_trash_flow; it only writes an
    undoable skip receipt.
- undo_tiers: restores trashed files via MediaTrashFlow.restore_receipt with
  SHA-256 verification (coordinating with F24 undo_split), supports
  "applied", "applying", and "needs_attention" receipts, or clears skip
  receipts without touching card files.
- This module deliberately does NOT expose Desk footage_bindings() externally;
  F30 invokes suggest_tiers / apply_tiers / undo_tiers internally with
  server-resolved paths.
"""

from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication


import sys as _sys
from pathlib import Path as _Path

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import fcntl
import hashlib
import json
import logging
import os
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from atomic_write import write_json_atomic
from constants import (
    CANDIDATE_STATE,
    CONFIRMED_STATE,
    MEDIA_IMAGE_EXTS,
    MEDIA_VIDEO_EXTS,
    MIN_USABLE_VIDEO_DURATION_SECONDS,
    REASON_DURATION_TOO_SHORT,
    REASON_FILE_DAMAGED,
    REASON_HASH_DUPLICATE,
)
from intake import asset_library_index
from intake import split_long_video as slv
from intake.footage_probe import (
    _PROBE_TIMEOUT_SECONDS,
    _analyze_pil_image,
    _dhash_64,
    _hamming_distance,
    _laplacian_variance,
    _probe_image_file,
    _probe_video_file,
    _probe_video_frame,
)
from intake.plan_inbox_batches import live_group_key
from media import file_sha256
from media_ops.media_delete_recommendations import (
    DeleteRecommendationError,
    candidate_number_for_evidence,
)
from media_ops.media_trash_flow import (
    MediaTrashFlow,
    TrashBackend,
    MediaTrashFlowError,
    get_system_trash_backend,
)
from runtime_paths import local_media_root

_LOGGER = logging.getLogger(__name__)

TIER_BEST = "特别好"
TIER_MAYBE = "可能有用"
TIER_CUT = "建议删"
VALID_TIERS = (TIER_BEST, TIER_MAYBE, TIER_CUT)

VALID_CUT_MODES = ("trash", "skip")
CUT_REASON_CODES = ("blur", "dark", "accidental", "duplicate", "corrupt", "short")
DEFECT_REASON_CODES = frozenset({"blur", "dark", "accidental", "corrupt", "short"})

REASON_LABELS_CN: dict[str, str] = {
    "blur": "糊了",
    "dark": "全黑",
    "accidental": "误触",
    "duplicate": "重复",
    "corrupt": "打不开",
    "short": "不到 1 秒",
    "": "",
}

REASON_LOOK_MAP: dict[str, str] = {
    "blur": "soft",
    "dark": "dim",
    "accidental": "",
    "duplicate": "",
    "corrupt": "",
    "short": "",
    "": "",
}

BLUR_VARIANCE_THRESHOLD = 40.0
BURST_DHASH_MAX_DISTANCE = 6
BURST_WINDOW_SECONDS = 10.0
TRASH_RETENTION_DAYS = 30
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_MEDIA_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SINGLE_DAY_PLACE_DETAIL = "这天只有这一个"
_TIER_PRIORITY = {TIER_BEST: 3, TIER_MAYBE: 2, TIER_CUT: 1}
_REASON_PRIORITY = {
    "corrupt": 6,
    "dark": 5,
    "short": 4,
    "blur": 3,
    "accidental": 2,
    "duplicate": 1,
    "": 0,
}


class FootageTiersError(Exception):
    """Structured error carrying HTTP status, stable code, and operator-safe Chinese copy."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        details: JsonRecord | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.error_code = code
        self.message = message
        self.details = dict(details) if details else {}


# ---------------------------------------------------------------------------
# Internal helpers: paths, locks, atomic JSON, timestamps, IDs
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _validate_safe_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not _SAFE_ID_RE.fullmatch(value):
        raise FootageTiersError(422, "invalid_id", f"{label}格式不对。")
    return value


def _resolve_state_dir(*, state_dir: str | Path | None = None, app: StudioApplication | None = None) -> Path:
    if state_dir is not None:
        return Path(state_dir).expanduser().resolve()
    if app is not None:
        store = getattr(app, "store", None)
        if store is not None and getattr(store, "state_dir", None) is not None:
            return Path(store.state_dir).expanduser().resolve()
    return (local_media_root() / ".desk-state").resolve()


def _receipts_dir(*, state_dir: str | Path | None = None, app: StudioApplication | None = None) -> Path:
    return _resolve_state_dir(state_dir=state_dir, app=app) / "tier-receipts"


def _receipt_path(receipt_id: str, *, state_dir: str | Path | None = None, app: StudioApplication | None = None) -> Path:
    return _receipts_dir(state_dir=state_dir, app=app) / f"{receipt_id}.json"


def _skips_path(*, state_dir: str | Path | None = None, app: StudioApplication | None = None) -> Path:
    return _resolve_state_dir(state_dir=state_dir, app=app) / "tier-skips.json"


def _keys_path(*, state_dir: str | Path | None = None, app: StudioApplication | None = None) -> Path:
    return _resolve_state_dir(state_dir=state_dir, app=app) / "tier-keys.json"


@contextmanager
def _dir_lock(target_path: Path):
    """Advisory lock on the parent directory (safe across atomic os.replace)."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target_path.parent / ".tier.lock"
    with lock_path.open("a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _read_json_if_exists(path: Path) -> JsonRecord | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FootageTiersError(503, "receipt_unreadable", "记录没读到，原有文件没有动。") from exc
    if not isinstance(data, dict):
        raise FootageTiersError(503, "receipt_unreadable", "记录格式不对，原有文件没有动。")
    return data


def _media_id_for(asset_id: str, sha256_hex: str | None = None) -> str:
    if isinstance(asset_id, str) and _MEDIA_ID_RE.fullmatch(asset_id):
        return asset_id
    seed = f"{asset_id}:{sha256_hex or ''}".encode("utf-8")
    return hashlib.sha256(seed).hexdigest()[:12]


def _pick_str(mapping: Mapping[str, JsonValue], *keys: str) -> str:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _pick_num(mapping: Mapping[str, JsonValue], *keys: str) -> float | None:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


def _asset_id_of(item: Mapping[str, JsonValue]) -> str:
    asset_id = _pick_str(item, "assetId", "asset_id", "media_id", "id")
    if not asset_id:
        raise FootageTiersError(422, "missing_asset_id", "有素材缺少编号，先不动。")
    return asset_id


def _resolve_item_path(
    item: Mapping[str, JsonValue],
    *,
    source_root: Path | None = None,
    work_root: Path | None = None,
) -> Path | None:
    raw_path = _pick_str(item, "path", "sourcePath", "source_path")
    if raw_path:
        return Path(raw_path).expanduser().resolve()
    rel = _pick_str(item, "relativePath", "relative_path")
    if rel:
        base = source_root or work_root
        if base is not None:
            candidate = (base.resolve() / rel).resolve()
            if candidate.is_relative_to(base.resolve()):
                return candidate
    return None


def _is_external_volume_path(path: Path) -> bool:
    parts = path.resolve().parts
    # On macOS, removable drives/camera cards live under /Volumes/<volume>/...
    if len(parts) >= 3 and parts[1] == "Volumes":
        return True
    if len(parts) >= 3 and parts[1] in {"media", "mnt"}:
        return True
    return False


def resolve_cut_mode(
    paths: Sequence[Path],
    *,
    cut_mode: str | None = None,
    media_root: str | Path | None = None,
    items: Sequence[Mapping[str, JsonValue]] | None = None,
) -> str:
    """Resolve "trash" vs "skip". Camera cards, external volumes, or outside local_media_root() use "skip"."""
    if cut_mode is not None and cut_mode not in VALID_CUT_MODES:
        raise FootageTiersError(422, "invalid_cut_mode", "删除方式只能是移进最近删除或不拷进来。")

    effective_root = Path(media_root).expanduser().resolve() if media_root is not None else local_media_root()
    external = False
    for item in items or ():
        if item.get("isRemovable") or item.get("is_removable") or item.get("external"):
            external = True
            break
        source_kind = _pick_str(item, "sourceKind", "source_kind").lower()
        if source_kind in {"camera_card", "card", "sd_card", "external", "removable"}:
            external = True
            break
    if not external:
        for p in paths:
            resolved = p.resolve()
            if not resolved.is_relative_to(effective_root):
                external = True
                break
            if _is_external_volume_path(resolved) and not media_root:
                external = True
                break

    if cut_mode == "trash":
        if external:
            raise FootageTiersError(
                422,
                "external_source_skip_only",
                "这批素材来自相机卡或照片筛选以外的文件夹，只能选不拷进来，不会动原卡。",
            )
        return "trash"
    if cut_mode == "skip":
        return "skip"
    return "skip" if external else "trash"


def _parse_datetime(raw: object) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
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


def _captured_day(item: Mapping[str, JsonValue]) -> str:
    day = _pick_str(item, "capturedDate", "captured_date", "date")
    if day:
        return day[:10]
    dt = _parse_datetime(item.get("capturedAt") or item.get("captured_at") or item.get("timestamp"))
    if dt is not None:
        return dt.date().isoformat()
    return ""


def _captured_place(item: Mapping[str, JsonValue]) -> str:
    return _pick_str(item, "place", "location", "placeOrEvent", "place_or_event")


def _media_type_of(item: Mapping[str, JsonValue], path: Path | None) -> str:
    declared = _pick_str(item, "mediaType", "media_type").lower()
    if declared in {"image", "photo"}:
        return "image"
    if declared == "video":
        return "video"
    ext = (path.suffix if path is not None else Path(_pick_str(item, "relativePath", "relative_path", "filename")).suffix).lower()
    if ext in MEDIA_VIDEO_EXTS:
        return "video"
    if ext in MEDIA_IMAGE_EXTS:
        return "image"
    return "unknown"


# ---------------------------------------------------------------------------
# In-use lookup (Boundary 4)
# ---------------------------------------------------------------------------


def _in_use_reasons(
    asset_id: str,
    item: Mapping[str, JsonValue] | None,
    *,
    index: JsonRecord | None = None,
    in_use_checker: Callable[[str], JsonValue] | None = None,
) -> list[str] | bool:
    if item is not None:
        if item.get("inUse") is True or item.get("in_use") is True:
            used_by = item.get("usedBy") or item.get("used_by")
            return list(used_by) if isinstance(used_by, (list, tuple)) and used_by else True
        used_by = item.get("usedBy") or item.get("used_by")
        if isinstance(used_by, (list, tuple)) and used_by:
            return list(used_by)
        usage = item.get("usage")
        if isinstance(usage, Mapping):
            used = usage.get("used") or []
            if used:
                return list(used) if isinstance(used, (list, tuple)) else True
    if in_use_checker is not None:
        checked = in_use_checker(asset_id)
        if checked:
            return list(checked) if isinstance(checked, (list, tuple)) else True
    if index is not None:
        entry = asset_library_index.get_asset(index, asset_id)
        if entry is not None:
            latest = entry["versions"][-1]
            used = latest.get("usage", {}).get("used") or []
            if used:
                return list(used)
    return False


# ---------------------------------------------------------------------------
# Media probing lives in intake.footage_probe (re-imported above).
# ---------------------------------------------------------------------------


def _safe_sha256(path: Path) -> str | None:
    try:
        return file_sha256(path)
    except OSError:
        return None


# ---------------------------------------------------------------------------
# Live Photo pairing helper
# ---------------------------------------------------------------------------


def _pair_key_for(item: Mapping[str, JsonValue], path: Path | None) -> str | None:
    normalized = dict(item)
    if "relative_path" not in normalized and path is not None:
        normalized["relative_path"] = path.as_posix()
    elif "relative_path" not in normalized and "relativePath" in normalized:
        normalized["relative_path"] = normalized["relativePath"]
    if "stem" not in normalized and path is not None:
        normalized["stem"] = path.stem
    if "group_id" not in normalized and item.get("groupId"):
        normalized["group_id"] = item["groupId"]
    if "live_group_id" not in normalized and item.get("liveGroupId"):
        normalized["live_group_id"] = item["liveGroupId"]
    if "content_identifier" not in normalized and item.get("contentIdentifier"):
        normalized["content_identifier"] = item["contentIdentifier"]
    if "live_photo_status" not in normalized and item.get("livePhotoStatus"):
        normalized["live_photo_status"] = item["livePhotoStatus"]
    return live_group_key(normalized)


def _build_live_pairs(records: Sequence[JsonRecord]) -> dict[str, str]:
    """Return bidirectional assetId -> partnerAssetId map for Live Photo pairs."""
    pairs: dict[str, str] = {}
    by_id = {r["assetId"]: r for r in records}

    # 1. Explicit pairAssetId
    for r in records:
        partner = _pick_str(r["raw"], "pairAssetId", "pair_asset_id")
        if partner and partner in by_id and partner != r["assetId"]:
            pairs[r["assetId"]] = partner
            pairs[partner] = r["assetId"]

    # 2. Shared live_group_key (content_identifier / live_group_id / group_id)
    groups: dict[str, list[JsonRecord]] = {}
    for r in records:
        if r["assetId"] in pairs:
            continue
        key = r.get("liveKey")
        if key:
            groups.setdefault(key, []).append(r)
    for members in groups.values():
        if len(members) == 2:
            a, b = members[0]["assetId"], members[1]["assetId"]
            pairs[a] = b
            pairs[b] = a

    # 3. Matching (parent_dir, stem) with one image + one video
    by_stem: dict[tuple[str, str], list[JsonRecord]] = {}
    for r in records:
        if r["assetId"] in pairs or r["path"] is None:
            continue
        p = r["path"]
        by_stem.setdefault((p.parent.as_posix().casefold(), p.stem.casefold()), []).append(r)
    for members in by_stem.values():
        if len(members) == 2:
            types = {members[0]["mediaType"], members[1]["mediaType"]}
            if types == {"image", "video"}:
                a, b = members[0]["assetId"], members[1]["assetId"]
                pairs[a] = b
                pairs[b] = a

    return pairs


# ---------------------------------------------------------------------------
# Defect & model opinion classification
# ---------------------------------------------------------------------------


def _evaluate_program_defect(record: JsonRecord) -> tuple[str, str]:
    """Return (reasonCode, detail) for machine-detectable defects, or ("", "")."""
    raw = record["raw"]
    probe = record["probe"]
    probe_status = probe.get("probeStatus", "")
    image_health = _pick_str(raw, "image_health", "imageHealth").lower()

    # BE-11: probe unavailable / permission denied / missing must stay 可能有用.
    if probe_status in {"unavailable", "missing"} or image_health == "probe_unavailable":
        return "", ""

    # 1. Corrupt / unreadable media
    if (
        raw.get("corrupt") is True
        or probe_status == "corrupt"
        or image_health in {"malformed", "unreadable"}
    ):
        return "corrupt", "这个文件打不开，可能已经损坏。"

    # 2. Dark / empty black frame
    if raw.get("isBlack") is True or raw.get("is_black") is True or raw.get("isDark") is True:
        return "dark", "画面几乎全黑，没拍到东西。"
    if probe.get("emptyDark") is True:
        return "dark", "画面几乎全黑，没拍到东西。"

    # 3. Short video (< 1s)
    duration = _pick_num(raw, "durationSec", "duration_sec", "duration")
    if duration is None:
        duration = probe.get("durationSec")
    if (
        record["mediaType"] == "video"
        and duration is not None
        and 0 <= duration < MIN_USABLE_VIDEO_DURATION_SECONDS
    ):
        return "short", "这段视频不到 1 秒，很难剪进作品。"

    # 4. Blur / soft focus
    if raw.get("isBlur") is True or raw.get("is_blur") is True or raw.get("blurry") is True:
        return "blur", "画面糊得看不清主体。"
    sharpness = _pick_num(raw, "blurScore", "sharpness")
    if sharpness is None:
        sharpness = probe.get("sharpness")
    if sharpness is not None and sharpness < BLUR_VARIANCE_THRESHOLD:
        return "blur", "画面糊得看不清主体。"

    # 5. Accidental shot
    if raw.get("isAccidental") is True or raw.get("is_accidental") is True or raw.get("accidental") is True:
        return "accidental", "像是误触拍到的画面。"

    return "", ""


def _verify_keeper_live(
    keeper: JsonRecord,
    *,
    expected_sha256: str | None = None,
) -> tuple[bool, str | None]:
    """Verify right now that the keeper exists on disk and its live SHA-256 matches expected."""
    path: Path | None = keeper.get("path")
    if path is None or not path.is_file():
        return False, None
    live_sha = _safe_sha256(path)
    if not live_sha:
        return False, None
    target_sha = expected_sha256 or keeper.get("expectedSha256") or keeper.get("sha256")
    if target_sha and live_sha != target_sha:
        return False, None
    return True, live_sha


def _detect_duplicates(records: Sequence[JsonRecord]) -> dict[str, JsonRecord]:
    """Return assetId -> {'keepAssetId', 'keepSha256', 'matchKind'} for verified duplicates."""
    result: dict[str, JsonRecord] = {}

    def _sort_key(rec: JsonRecord) -> tuple[int, float, int]:
        is_rep = 0 if rec["raw"].get("isRepresentative") or rec["raw"].get("keepFirst") else 1
        dt = rec.get("capturedAt")
        ts = dt.timestamp() if dt is not None else float("inf")
        return (is_rep, ts, rec["order"])

    # 1. Exact SHA-256 duplicates (skip items already flagged as hard defects).
    by_sha: dict[str, list[JsonRecord]] = {}
    for rec in records:
        if rec["defectCode"]:
            continue
        sha = rec.get("sha256")
        if sha and _SHA256_RE.fullmatch(sha):
            by_sha.setdefault(sha, []).append(rec)

    for sha, group in by_sha.items():
        if len(group) < 2:
            continue
        ordered = sorted(group, key=_sort_key)
        keeper = ordered[0]
        # Boundary 3: verify keeper exists and live SHA-256 matches BOTH expected and shared hash.
        ok, live_sha = _verify_keeper_live(keeper, expected_sha256=sha)
        if not ok or live_sha != sha:
            # Mark candidates so caller reports why they stayed 可能有用.
            for dup in ordered[1:]:
                dup["duplicateUnverified"] = True
            continue
        for dup in ordered[1:]:
            if dup.get("sha256") != live_sha:
                dup["duplicateUnverified"] = True
                continue
            result[dup["assetId"]] = {
                "keepAssetId": keeper["assetId"],
                "keepSha256": live_sha,
                "matchKind": "exact",
            }

    # 2. Burst near-duplicates (same burstGroup or same day+place within window, dhash distance <= threshold).
    burst_candidates = [
        rec for rec in records
        if not rec["defectCode"]
        and rec["assetId"] not in result
        and rec["mediaType"] == "image"
    ]
    used_in_burst: set[str] = set()
    # Explicit burst groups first
    explicit_groups: dict[str, list[JsonRecord]] = {}
    for rec in burst_candidates:
        bg = _pick_str(rec["raw"], "burstGroup", "burst_group")
        if bg:
            explicit_groups.setdefault(bg, []).append(rec)
    candidate_clusters: list[list[JsonRecord]] = [g for g in explicit_groups.values() if len(g) >= 2]

    # Implicit burst clusters by (day, place) + timestamp proximity + dhash distance
    implicit: list[JsonRecord] = [
        rec for rec in burst_candidates
        if not _pick_str(rec["raw"], "burstGroup", "burst_group")
        and rec["probe"].get("dhash") is not None
    ]
    for i, base in enumerate(implicit):
        if base["assetId"] in used_in_burst:
            continue
        cluster = [base]
        for other in implicit[i + 1 :]:
            if other["assetId"] in used_in_burst:
                continue
            if base["day"] and other["day"] and base["day"] != other["day"]:
                continue
            if base["place"] and other["place"] and base["place"] != other["place"]:
                continue
            dt_a, dt_b = base.get("capturedAt"), other.get("capturedAt")
            if dt_a is None or dt_b is None:
                continue
            if abs((dt_a - dt_b).total_seconds()) > BURST_WINDOW_SECONDS:
                continue
            dist = _hamming_distance(base["probe"]["dhash"], other["probe"]["dhash"])
            if dist <= BURST_DHASH_MAX_DISTANCE:
                cluster.append(other)
        if len(cluster) >= 2:
            for member in cluster:
                used_in_burst.add(member["assetId"])
            candidate_clusters.append(cluster)

    for cluster in candidate_clusters:
        # Pick sharpest (or explicit representative) as keeper.
        def _burst_best(rec: JsonRecord) -> tuple[int, float, int]:
            is_rep = 0 if rec["raw"].get("isRepresentative") or rec["raw"].get("keepFirst") else 1
            sharp = float(rec["probe"].get("sharpness") or _pick_num(rec["raw"], "sharpness", "blurScore") or 0.0)
            return (is_rep, -sharp, rec["order"])

        ordered = sorted(cluster, key=_burst_best)
        keeper = ordered[0]
        ok, live_sha = _verify_keeper_live(keeper)
        if not ok or not live_sha:
            for dup in ordered[1:]:
                dup["duplicateUnverified"] = True
            continue
        for dup in ordered[1:]:
            if dup["assetId"] not in result:
                result[dup["assetId"]] = {
                    "keepAssetId": keeper["assetId"],
                    "keepSha256": live_sha,
                    "matchKind": "burst",
                }

    return result


def _defect_code_from_model_reason(reason: str) -> str:
    text = str(reason or "").strip()
    if not text:
        return ""
    if any(tok in text for tok in ("全黑", "黑屏", "太暗", "纯黑")):
        return "dark"
    if any(tok in text for tok in ("糊了", "模糊", "虚焦", "失焦", "糊")):
        return "blur"
    if any(tok in text for tok in ("不到 1 秒", "不到1秒", "太短")):
        return "short"
    if any(tok in text for tok in ("打不开", "损坏", "坏了")):
        return "corrupt"
    if "误触" in text:
        return "accidental"
    return ""


def _extract_model_opinion(
    item: Mapping[str, JsonValue],
    model_opinions: Mapping[str, Mapping[str, JsonValue]] | None,
    asset_id: str,
) -> JsonRecord:
    opinion = (model_opinions or {}).get(asset_id)
    if opinion is None:
        raw_op = item.get("modelOpinion") or item.get("modelSuggestion")
        if isinstance(raw_op, Mapping):
            opinion = raw_op
    if not isinstance(opinion, Mapping):
        return {}
    tier = opinion.get("tier")
    reason = _pick_str(opinion, "reason", "detail")
    confidence = _pick_str(opinion, "confidence").lower() or "medium"
    uncertain = bool(opinion.get("uncertain"))
    return {
        "tier": tier if tier in VALID_TIERS else "",
        "reason": reason,
        "confidence": confidence,
        "uncertain": uncertain,
    }


def _normalize_usable_ranges(raw: object) -> list[JsonRecord]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    out: list[JsonRecord] = []
    for entry in raw:
        if isinstance(entry, Mapping):
            if "startFrame" in entry and "endFrame" in entry:
                out.append({"startFrame": entry["startFrame"], "endFrame": entry["endFrame"], "exact": bool(entry.get("exact", True))})
            elif "startMs" in entry and "endMs" in entry:
                out.append({"startMs": entry["startMs"], "endMs": entry["endMs"]})
    return out


# ---------------------------------------------------------------------------
# Public: suggest_tiers
# ---------------------------------------------------------------------------


_LOCKED_TIER_SOURCES = frozenset({"human", "photo_judge"})


def _extract_locked_tier(
    raw: Mapping[str, JsonValue],
    locked_tiers: Mapping[str, Mapping[str, JsonValue]] | None,
    asset_id: str,
) -> JsonRecord | None:
    src: Mapping[str, JsonValue] | None = None
    if locked_tiers is not None and asset_id in locked_tiers and isinstance(locked_tiers[asset_id], Mapping):
        src = locked_tiers[asset_id]
    elif isinstance(raw.get("lockedTier"), Mapping):
        src = raw["lockedTier"]
    else:
        raw_tier_by = _pick_str(raw, "tierBy", "decidedBy").lower()
        raw_tier = _pick_str(raw, "tier")
        if raw_tier_by in ("human", "manual", "photo_judge") and raw_tier in VALID_TIERS:
            src = raw
    if src is None:
        return None
    tier = _pick_str(src, "tier")
    if tier not in VALID_TIERS:
        return None
    raw_by = _pick_str(src, "tierBy", "decidedBy").lower()
    if raw_by in ("human", "manual"):
        tier_by = "human"
    elif raw_by in ("photo_judge", "judge"):
        tier_by = "photo_judge"
    elif locked_tiers is not None and asset_id in locked_tiers:
        tier_by = "photo_judge"
    else:
        return None
    return {
        "tier": tier,
        "tierReason": _pick_str(src, "tierReason", "detail", "reason"),
        "tierBy": tier_by,
        "sourceKind": _pick_str(src, "sourceKind", "judgeSourceKind"),
        "flaw": _pick_str(src, "flaw"),
        "reasonCode": _pick_str(src, "reasonCode").lower(),
    }


def suggest_tiers(
    items: Sequence[Mapping[str, JsonValue]],
    *,
    model_opinions: Mapping[str, Mapping[str, JsonValue]] | None = None,
    locked_tiers: Mapping[str, Mapping[str, JsonValue]] | None = None,
    source_root: str | Path | None = None,
    work_root: str | Path | None = None,
    asset_index_path: str | Path | None = None,
    in_use_checker: Callable[[str], JsonValue] | None = None,
    probe_fn: Callable[[Path, str], JsonRecord] | None = None,
    app: StudioApplication | None = None,
    min_best_cap: int = 0,
) -> list[JsonRecord]:
    """Classify footage into 特别好 / 可能有用 / 建议删 without modifying any file.

    Returns a list of dicts matching:
        {assetId, tier, reasonCode, reasonLabel, detail, look, bytes, pairAssetId?}
    (plus optional keepAssetId / keepSha256 / usableRanges / sha256 when relevant).
    """
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        raise FootageTiersError(422, "invalid_items", "素材列表格式不对。")

    s_root = Path(source_root).expanduser().resolve() if source_root is not None else None
    w_root = Path(work_root).expanduser().resolve() if work_root is not None else None
    idx_path = asset_index_path if asset_index_path is not None else getattr(app, "asset_index_path", None)
    index = None
    if idx_path is not None and Path(idx_path).is_file():
        index = asset_library_index.load_index(Path(idx_path))

    records: list[JsonRecord] = []
    seen_ids: set[str] = set()
    for order, raw in enumerate(items):
        if not isinstance(raw, Mapping):
            raise FootageTiersError(422, "invalid_item", "有素材记录格式不对。")
        asset_id = _asset_id_of(raw)
        if asset_id in seen_ids:
            raise FootageTiersError(422, "duplicate_asset_id", "有重复的素材编号，先不动。")
        seen_ids.add(asset_id)

        path = _resolve_item_path(raw, source_root=s_root, work_root=w_root)
        media_type = _media_type_of(raw, path)
        declared_bytes = _pick_num(raw, "bytes", "sizeBytes", "size_bytes", "size")
        expected_sha = _pick_str(raw, "sha256", "expectedSha256", "expected_sha256").lower() or None

        probe: JsonRecord
        if path is not None:
            if probe_fn is not None:
                try:
                    probe = dict(probe_fn(path, media_type) or {})
                    probe.setdefault("probeStatus", "ok")
                except Exception:
                    # BE-11: probe failure never becomes a deletion suggestion.
                    probe = {"probeStatus": "unavailable", "reason": "probe_exception"}
            elif media_type == "image":
                probe = _probe_image_file(path)
            elif media_type == "video":
                probe = _probe_video_file(path)
            else:
                probe = {"probeStatus": "unavailable", "reason": "unknown_media_type"}
        else:
            probe = {"probeStatus": "skipped"}

        size_bytes = int(declared_bytes) if declared_bytes is not None else int(probe.get("sizeBytes") or 0)
        if size_bytes == 0 and path is not None and path.is_file():
            try:
                size_bytes = path.stat().st_size
            except OSError:
                size_bytes = 0

        live_sha = _safe_sha256(path) if (path is not None and path.is_file()) else None
        # Only use live sha256 when backed by a real file; otherwise fall back to declared sha256.
        sha256 = live_sha if live_sha is not None else expected_sha
        in_use = bool(_in_use_reasons(asset_id, raw, index=index, in_use_checker=in_use_checker))
        usable_ranges = _normalize_usable_ranges(
            raw.get("usableRanges") or raw.get("usable_ranges") or raw.get("keepRanges") or raw.get("keep_ranges")
        )
        day = _captured_day(raw)
        place = _captured_place(raw)
        captured_at = _parse_datetime(raw.get("capturedAt") or raw.get("captured_at") or raw.get("timestamp"))

        rec = {
            "order": order,
            "assetId": asset_id,
            "raw": raw,
            "path": path,
            "mediaType": media_type,
            "bytes": size_bytes,
            "sha256": sha256,
            "expectedSha256": expected_sha,
            "probe": probe,
            "inUse": in_use,
            "usableRanges": usable_ranges,
            "day": day,
            "place": place,
            "capturedAt": captured_at,
            "liveKey": _pair_key_for(raw, path),
            "opinion": _extract_model_opinion(raw, model_opinions, asset_id),
            "locked": _extract_locked_tier(raw, locked_tiers, asset_id),
            "defectCode": "",
            "defectDetail": "",
            "duplicateUnverified": False,
        }
        defect_code, defect_detail = _evaluate_program_defect(rec)
        rec["defectCode"] = defect_code
        rec["defectDetail"] = defect_detail
        records.append(rec)

    # Count (day, place) multiplicity for Boundary 2 ("这天只有这一个").
    day_place_counts: dict[tuple[str, str], int] = {}
    for rec in records:
        if rec["day"] and rec["place"]:
            dp_key = (rec["day"], rec["place"])
            day_place_counts[dp_key] = day_place_counts.get(dp_key, 0) + 1

    # Detect verified exact/burst duplicates (Boundary 3).
    duplicates = _detect_duplicates(records)

    # Build Live Photo pairs.
    live_pairs = _build_live_pairs(records)

    # First pass: assign preliminary tier per record.
    prelim: dict[str, JsonRecord] = {}
    for rec in records:
        aid = rec["assetId"]
        dp_key = (rec["day"], rec["place"]) if (rec["day"] and rec["place"]) else None
        is_only_day_place = bool(dp_key and day_place_counts.get(dp_key, 0) == 1)
        opinion = rec["opinion"]
        probe_status = rec["probe"].get("probeStatus", "")
        image_health = _pick_str(rec["raw"], "image_health", "imageHealth").lower()

        tier = TIER_MAYBE
        reason_code = ""
        detail = ""
        keep_asset_id = None
        keep_sha256 = None
        locked = rec["locked"]

        if locked is not None:
            tier = locked["tier"]
            detail = locked["tierReason"]
            if tier == TIER_CUT:
                reason_code = locked["reasonCode"] or _defect_code_from_model_reason(detail) or ""
            can_delete = True
            delete_blocked_reason = ""
            if rec["inUse"]:
                can_delete = False
                delete_blocked_reason = "in_use"
            elif locked["sourceKind"] == "local_folder":
                can_delete = False
                delete_blocked_reason = "folder_record_only"
            elif rec["duplicateUnverified"]:
                can_delete = False
                delete_blocked_reason = "duplicate_unverified"
            entry: JsonRecord = {
                "assetId": aid,
                "tier": tier,
                "tierBy": locked["tierBy"],
                "reasonCode": reason_code,
                "reasonLabel": REASON_LABELS_CN.get(reason_code, ""),
                "detail": detail,
                "look": REASON_LOOK_MAP.get(reason_code, ""),
                "bytes": rec["bytes"],
                "canDelete": can_delete,
                "_confidence": "high",
                "_order": rec["order"],
                "_locked": True,
            }
            if delete_blocked_reason:
                entry["deleteBlockedReason"] = delete_blocked_reason
            if rec["defectCode"]:
                entry["defectWarning"] = rec["defectDetail"] or REASON_LABELS_CN.get(rec["defectCode"], rec["defectCode"])
            if locked["sourceKind"]:
                entry["sourceKind"] = locked["sourceKind"]
            if locked["flaw"]:
                entry["flaw"] = locked["flaw"]
            if aid in live_pairs:
                entry["pairAssetId"] = live_pairs[aid]
            if aid in duplicates:
                entry["keepAssetId"] = duplicates[aid]["keepAssetId"]
                entry["keepSha256"] = duplicates[aid]["keepSha256"]
            if rec["usableRanges"]:
                entry["usableRanges"] = rec["usableRanges"]
            if rec["sha256"]:
                entry["sha256"] = rec["sha256"]
            prelim[aid] = entry
            continue

        # Boundary 4: in-use assets NEVER enter 建议删.
        if rec["inUse"]:
            tier = TIER_BEST if (opinion.get("tier") == TIER_BEST and not opinion.get("uncertain")) else TIER_MAYBE
            detail = "有作品在用，先留着。"
        # BE-11: probe unavailable stays 可能有用.
        elif probe_status in {"unavailable", "missing"} or image_health == "probe_unavailable":
            tier = TIER_MAYBE
            detail = "没法完成检查，先留着。"
        # Single usable segment in a longer video -> keep via F24 split_long_video, not whole-file cut.
        elif rec["usableRanges"]:
            tier = TIER_MAYBE
            detail = "只有一段能用，切出这段留下，其余建议删。"
        # Boundary 1: genuine machine defects may enter 建议删 even if sole file.
        elif rec["defectCode"]:
            tier = TIER_CUT
            reason_code = rec["defectCode"]
            detail = rec["defectDetail"]
        # Boundary 3: verified duplicates with live keeper SHA-256 match.
        elif aid in duplicates:
            dup_info = duplicates[aid]
            tier = TIER_CUT
            reason_code = "duplicate"
            keep_asset_id = dup_info["keepAssetId"]
            keep_sha256 = dup_info["keepSha256"]
            if dup_info["matchKind"] == "burst":
                detail = "连拍里几乎一样，已核对留下的那张指纹一致。"
            else:
                detail = "和另一张完全相同，已核对留下的那份指纹一致。"
        elif rec["duplicateUnverified"]:
            tier = TIER_MAYBE
            detail = "留存的那份没核对上指纹，先留着。"
        # Boundary 2: only shot from this (day, place) must NOT enter 建议删.
        elif is_only_day_place:
            if opinion.get("tier") == TIER_BEST and not opinion.get("uncertain"):
                tier = TIER_BEST
                detail = opinion.get("reason") or _SINGLE_DAY_PLACE_DETAIL
            else:
                tier = TIER_MAYBE
                detail = _SINGLE_DAY_PLACE_DETAIL
        # Model supplement (only when certain; uncertain always stays 可能有用).
        elif opinion.get("tier") == TIER_BEST and not opinion.get("uncertain"):
            tier = TIER_BEST
            detail = opinion.get("reason") or "画面质量不错，值得留下。"
        elif opinion.get("tier") == TIER_CUT and not opinion.get("uncertain"):
            inferred_code = _defect_code_from_model_reason(opinion.get("reason", ""))
            if inferred_code:
                tier = TIER_CUT
                reason_code = inferred_code
                detail = opinion.get("reason") or REASON_LABELS_CN.get(inferred_code, "建议删")
            else:
                # Model alone cannot invent an unverified delete without an explicit defect reason.
                tier = TIER_MAYBE
                detail = opinion.get("reason") or "拿不准，先留着。"
        else:
            tier = TIER_MAYBE
            detail = opinion.get("reason") or "拿不准，先留着。"

        entry: JsonRecord = {
            "assetId": aid,
            "tier": tier,
            "reasonCode": reason_code,
            "reasonLabel": REASON_LABELS_CN.get(reason_code, ""),
            "detail": detail,
            "look": REASON_LOOK_MAP.get(reason_code, ""),
            "bytes": rec["bytes"],
            "_confidence": opinion.get("confidence", "medium"),
            "_order": rec["order"],
            "_locked": False,
        }
        if aid in live_pairs:
            entry["pairAssetId"] = live_pairs[aid]
        if keep_asset_id is not None:
            entry["keepAssetId"] = keep_asset_id
        if keep_sha256 is not None:
            entry["keepSha256"] = keep_sha256
        if rec["usableRanges"]:
            entry["usableRanges"] = rec["usableRanges"]
        if rec["sha256"]:
            entry["sha256"] = rec["sha256"]
        prelim[aid] = entry

    # Live Photo coupling: both halves share the safer tier, except locked tiers never change
    # (protection blocks deletion instead of altering the judgment).
    handled_pairs: set[frozenset[str]] = set()
    for aid, partner_id in live_pairs.items():
        pair_key = frozenset((aid, partner_id))
        if pair_key in handled_pairs:
            continue
        handled_pairs.add(pair_key)
        a, b = prelim[aid], prelim[partner_id]
        if _TIER_PRIORITY[a["tier"]] >= _TIER_PRIORITY[b["tier"]]:
            winner, other = a, b
        else:
            winner, other = b, a
        if winner["tier"] != other["tier"]:
            if other["_locked"]:
                if other["tier"] == TIER_CUT and winner["tier"] != TIER_CUT:
                    other["canDelete"] = False
                    other.setdefault("deleteBlockedReason", "live_photo_pair")
            else:
                other["tier"] = winner["tier"]
                other["reasonCode"] = winner["reasonCode"]
                other["reasonLabel"] = winner["reasonLabel"]
                other["look"] = winner["look"]
                if winner["tier"] == TIER_CUT:
                    other["detail"] = winner["detail"]
                else:
                    other["detail"] = "实况照片的两半一起留下。"
                    other.pop("keepAssetId", None)
                    other.pop("keepSha256", None)

    # Cap 特别好 at max(min_best_cap, floor(unjudged / 10)), skipping locked tiers completely.
    # Default min_best_cap=0 preserves the exact <=10% asset-library cap.
    floor_best_cap = (
        min_best_cap
        if isinstance(min_best_cap, int) and not isinstance(min_best_cap, bool) and min_best_cap > 0
        else 0
    )
    unjudged_count = sum(1 for r in records if r["locked"] is None)
    ratio_best_limit = unjudged_count // 10
    best_limit = max(floor_best_cap, ratio_best_limit)
    best_used = 0
    best_candidates = sorted(
        (e for e in prelim.values() if e["tier"] == TIER_BEST and not e["_locked"]),
        key=lambda e: (e["_confidence"] != "high", e["_order"]),
    )
    visited_best: set[str] = set()
    for entry in best_candidates:
        aid = entry["assetId"]
        if aid in visited_best:
            continue
        partner_id = live_pairs.get(aid)
        group = [entry]
        if (
            partner_id
            and partner_id in prelim
            and prelim[partner_id]["tier"] == TIER_BEST
            and not prelim[partner_id]["_locked"]
        ):
            group.append(prelim[partner_id])
        for g in group:
            visited_best.add(g["assetId"])
        if best_used + len(group) <= best_limit:
            best_used += len(group)
        else:
            for g in group:
                g["tier"] = TIER_MAYBE
                g["reasonCode"] = ""
                g["reasonLabel"] = ""
                g["look"] = ""
                g["detail"] = (
                    "这批特别好的已经选足一成，先留着。"
                    if best_limit == ratio_best_limit
                    else "这批特别好的已经选满上限，先留着。"
                )

    # Clean internal keys and return in original order.
    output: list[JsonRecord] = []
    for rec in records:
        entry = prelim[rec["assetId"]]
        entry.pop("_confidence", None)
        entry.pop("_order", None)
        entry.pop("_locked", None)
        output.append(entry)
    return output


# ---------------------------------------------------------------------------
# Helpers for apply_tiers: F24 single-segment split + MediaTrashFlow
# ---------------------------------------------------------------------------


def _build_contiguous_split_ranges(
    source_path: Path,
    usable_ranges: Sequence[Mapping[str, JsonValue]],
) -> tuple[list[JsonRecord], list[int]]:
    """Expand usable ranges into contiguous <=120s segments covering the full video.

    Returns (full_ranges, keep_segment_numbers_1based).
    """
    probe = slv._probe_media(source_path)
    total_frames = len(probe.frames)
    if total_frames == 0:
        raise FootageTiersError(422, "cut_mismatch", "视频里没有读到画面，原片没有动。")

    def _to_frame(item: Mapping[str, JsonValue]) -> tuple[int, int]:
        if "startFrame" in item and "endFrame" in item:
            sf, ef = int(item["startFrame"]), int(item["endFrame"])
        elif "startMs" in item and "endMs" in item:
            sf = slv._frame_index_for_pts(probe.frames, Fraction(int(round(float(item["startMs"]))), 1000))
            ef = slv._frame_index_for_pts(probe.frames, Fraction(int(round(float(item["endMs"]))), 1000))
        else:
            raise FootageTiersError(422, "cut_mismatch", "保留段的起止时间不对，原片没有动。")
        if sf < 0 or ef > total_frames or sf >= ef:
            raise FootageTiersError(422, "cut_mismatch", "保留段超出视频范围，原片没有动。")
        return sf, ef

    intervals = sorted(_to_frame(r) for r in usable_ranges)
    # Merge overlapping usable intervals.
    merged: list[tuple[int, int]] = []
    for sf, ef in intervals:
        if not merged or sf > merged[-1][1]:
            merged.append((sf, ef))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], ef))

    def _chunk(sf: int, ef: int, is_keep: bool) -> list[tuple[int, int, bool]]:
        chunks: list[tuple[int, int, bool]] = []
        cursor = sf
        while cursor < ef:
            hi = ef
            # Shrink chunk until duration <= MAX_SEGMENT_SECONDS.
            while hi > cursor + 1 and (probe.frames[hi - 1].end_pts - probe.frames[cursor].pts) > slv.MAX_SEGMENT_SECONDS:
                # Binary search max feasible end frame
                lo_s, hi_s = cursor + 1, hi
                while lo_s < hi_s:
                    mid = (lo_s + hi_s + 1) // 2
                    if (probe.frames[mid - 1].end_pts - probe.frames[cursor].pts) <= slv.MAX_SEGMENT_SECONDS:
                        lo_s = mid
                    else:
                        hi_s = mid - 1
                hi = lo_s
            chunks.append((cursor, hi, is_keep))
            cursor = hi
        return chunks

    all_chunks: list[tuple[int, int, bool]] = []
    pos = 0
    for sf, ef in merged:
        if sf > pos:
            all_chunks.extend(_chunk(pos, sf, False))
        all_chunks.extend(_chunk(sf, ef, True))
        pos = ef
    if pos < total_frames:
        all_chunks.extend(_chunk(pos, total_frames, False))

    full_ranges = [{"startFrame": sf, "endFrame": ef, "exact": True} for sf, ef, _ in all_chunks]
    keep_nos = [idx for idx, (_, _, is_keep) in enumerate(all_chunks, start=1) if is_keep]
    return full_ranges, keep_nos


def _build_trash_confirmation(
    entries: Sequence[JsonRecord],
    *,
    operator: str,
    operation_time: str,
) -> JsonRecord:
    """Construct a B2-confirmed payload valid for MediaTrashFlow.trash_confirmed_candidates."""
    candidates: list[JsonRecord] = []
    numbers: list[str] = []
    for entry in entries:
        reason_code = entry["reasonCode"]
        sha = entry["sha256"]
        media_id = _media_id_for(entry["assetId"], sha)
        rel = entry["relativePath"]

        if reason_code == "short":
            dur = float(entry.get("durationSec") or 0.0)
            if dur >= MIN_USABLE_VIDEO_DURATION_SECONDS:
                dur = 0.0
            image_health = "not_applicable"
            image_readable = True
            reason = REASON_DURATION_TOO_SHORT
            reason_evidence: JsonRecord = {
                "duration_sec": dur,
                "threshold_sec": float(MIN_USABLE_VIDEO_DURATION_SECONDS),
                "tier_reason_code": "short",
            }
        elif reason_code == "duplicate" and entry.get("matchKind", "exact") == "exact" and entry.get("keepSha256") == sha:
            keeper_media_id = _media_id_for(entry["keepAssetId"], entry["keepSha256"])
            image_health = "healthy"
            image_readable = True
            reason = REASON_HASH_DUPLICATE
            reason_evidence = {
                "duplicate_of_media_id": keeper_media_id,
                "sha256": sha,
                "tier_reason_code": "duplicate",
            }
        else:
            image_health = "malformed" if reason_code == "corrupt" else "unreadable"
            image_readable = False
            reason = REASON_FILE_DAMAGED
            reason_evidence = {
                "image_health": image_health,
                "tier_reason_code": reason_code or "manual",
            }
            if entry.get("keepAssetId"):
                reason_evidence["duplicate_of_asset_id"] = entry["keepAssetId"]
            if entry.get("keepSha256"):
                reason_evidence["keeper_sha256"] = entry["keepSha256"]

        candidate: JsonRecord = {
            "media_id": media_id,
            "relative_path": rel,
            "sha256": sha,
            "image_health": image_health,
            "image_readable": image_readable,
            "reason": reason,
            "reason_evidence": reason_evidence,
            "state": CANDIDATE_STATE,
        }
        try:
            number = candidate_number_for_evidence(candidate)
        except DeleteRecommendationError as exc:
            raise FootageTiersError(422, "invalid_candidate_evidence", "素材信息不完整，没有移出。") from exc
        candidate["candidate_number"] = number
        candidate["candidate_id"] = number
        candidates.append(candidate)
        numbers.append(number)

    return {
        "state": CONFIRMED_STATE,
        "status": CONFIRMED_STATE,
        "operation_time": operation_time,
        "operator": operator,
        "selected_candidate_numbers": numbers,
        "selected_candidates": candidates,
    }


def _relative_under_root(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError as exc:
        raise FootageTiersError(422, "path_outside_work_root", "素材不在允许的文件夹里，没有动。") from exc


def _load_skips(path: Path) -> JsonRecord:
    data = _read_json_if_exists(path)
    if data is None:
        return {"schemaVersion": 1, "skipped": {}}
    skipped = data.get("skipped")
    if not isinstance(skipped, dict):
        return {"schemaVersion": 1, "skipped": {}}
    return {"schemaVersion": 1, "skipped": dict(skipped)}


def _load_keys(path: Path) -> dict[str, str]:
    data = _read_json_if_exists(path)
    if data is None:
        return {}
    mapping = data.get("keys")
    if not isinstance(mapping, dict):
        return {}
    return {str(k): str(v) for k, v in mapping.items()}


# ---------------------------------------------------------------------------
def _persist_receipt(r_path: Path, receipt: JsonRecord) -> None:
    with _dir_lock(r_path):
        write_json_atomic(r_path, receipt, random_temp=True, fsync=True, cleanup="error", allow_nan=False)


def _clear_key_binding(keys_file: Path, safe_key: str, receipt_id: str) -> None:
    with _dir_lock(keys_file):
        keys_map = _load_keys(keys_file)
        if keys_map.get(safe_key) == receipt_id:
            keys_map.pop(safe_key, None)
            write_json_atomic(
                keys_file,
                {"schemaVersion": 1, "keys": keys_map},
                random_temp=True,
                fsync=True,
                cleanup="error",
                allow_nan=False,
            )


def _rollback_recorded(
    trash_entries: Sequence[JsonRecord],
    split_ids: Sequence[str],
    *,
    effective_trash: TrashBackend,
    resolved_state: Path,
    idx_path: Path | None,
    app: StudioApplication,
    operator: str,
) -> tuple[list[JsonRecord], list[JsonRecord], list[JsonRecord], list[str], list[str]]:
    """Attempt to restore every recorded trash receipt and split receipt.

    Returns (restored_items, remaining_trash, undone_splits, remaining_splits, failure_reasons).
    """
    restored_items: list[JsonRecord] = []
    remaining_trash_rev: list[JsonRecord] = []
    undone_splits: list[JsonRecord] = []
    remaining_splits_rev: list[str] = []
    failure_reasons: list[str] = []

    for entry in reversed(list(trash_entries)):
        tr = entry["receipt"]
        rel_path = tr.get("original_relative_path", "")
        try:
            w_root = Path(entry["workRoot"]).expanduser().resolve()
            flow = MediaTrashFlow(w_root, backend=effective_trash)
            res = flow.restore_receipt(tr, operator=operator, operation_time=_now_iso())
        except Exception as exc:
            reason = f"{rel_path}: {exc}"
            _LOGGER.warning("回滚放回最近删除文件失败 path=%s reason=%s", rel_path, exc)
            remaining_trash_rev.append(entry)
            failure_reasons.append(reason)
            continue
        if res.get("status") != "restored" or not (res.get("restore_result") or {}).get("verified"):
            fail_code = (res.get("restore_result") or {}).get("failure_code") or "restore_verification_failed"
            reason = f"{rel_path}: {fail_code}"
            _LOGGER.warning("回滚校验放回文件失败 path=%s code=%s", rel_path, fail_code)
            remaining_trash_rev.append(entry)
            failure_reasons.append(reason)
            continue
        restored_items.append({
            "originalRelativePath": res["original_relative_path"],
            "sha256": res["sha256"],
            "verified": True,
        })

    for s_id in reversed(list(split_ids)):
        try:
            s_res = slv.undo_split(
                s_id,
                app=app,
                state_dir=resolved_state,
                trash_backend=effective_trash,
                asset_index_path=idx_path,
            )
        except Exception as exc:
            reason = f"{s_id}: {exc}"
            _LOGGER.warning("回滚撤回切分失败 splitReceiptId=%s reason=%s", s_id, exc)
            remaining_splits_rev.append(s_id)
            failure_reasons.append(reason)
            continue
        undone_splits.append({
            "splitReceiptId": s_id,
            "assetId": s_res.get("assetId"),
            "sha256": s_res.get("sha256"),
            "undone": bool(s_res.get("undone")),
        })

    return (
        restored_items,
        list(reversed(remaining_trash_rev)),
        undone_splits,
        list(reversed(remaining_splits_rev)),
        failure_reasons,
    )


def _needs_attention_error(receipt_id: str, remaining_count: int) -> FootageTiersError:
    return FootageTiersError(
        503,
        "needs_attention",
        f"有 {remaining_count} 个还在最近删除里，能拿回来",
        details={"receiptId": receipt_id, "remainingCount": remaining_count},
    )


# ---------------------------------------------------------------------------
# Public: apply_tiers
# ---------------------------------------------------------------------------


def apply_tiers(
    batch_id: str,
    decisions: Sequence[Mapping[str, JsonValue]],
    *,
    key: str | None = None,
    ask_id: str | None = None,
    items: Sequence[Mapping[str, JsonValue]] | None = None,
    cut_mode: str | None = None,
    work_root: str | Path | None = None,
    media_root: str | Path | None = None,
    output_dir: str | Path | None = None,
    trash_backend: TrashBackend | None = None,
    asset_index_path: str | Path | None = None,
    in_use_checker: Callable[[str], JsonValue] | None = None,
    state_dir: str | Path | None = None,
    app: StudioApplication | None = None,
    operator: str = "studio-user",
    require_approval: bool = False,
    approval_checker: Callable[[str | None], bool] | None = None,
) -> JsonRecord:
    """Apply confirmed tier decisions.

    - cut_mode="trash": moves library files into recoverable 30-day trash via
      MediaTrashFlow, and delegates single-usable-segment videos to F24
      split_long_video.
    - cut_mode="skip": never touches camera card / external source files and
      never calls media_trash_flow; writes an undoable skip receipt only.
    """
    safe_batch = _validate_safe_id(batch_id, "批次编号")
    if not isinstance(decisions, Sequence) or isinstance(decisions, (str, bytes)):
        raise FootageTiersError(422, "invalid_decisions", "整理结果格式不对，没有动任何文件。")

    if require_approval:
        approved = approval_checker(ask_id) if approval_checker is not None else bool(ask_id)
        if not approved:
            raise FootageTiersError(428, "approval_required", "这一步需要你点头确认后才会执行。")

    resolved_state = _resolve_state_dir(state_dir=state_dir, app=app)
    keys_file = _keys_path(state_dir=resolved_state)

    idx_path = asset_index_path if asset_index_path is not None else getattr(app, "asset_index_path", None)
    idx_path_resolved = Path(idx_path).expanduser().resolve() if idx_path is not None else None

    # Idempotency & crash-recovery check by key.
    # Policy on interrupted ("applying" / "needs_attention") receipt: roll back already-recorded items first.
    if key is not None:
        safe_key = _validate_safe_id(key, "操作编号")
        with _dir_lock(keys_file):
            keys_map = _load_keys(keys_file)
            prev_receipt_id = keys_map.get(safe_key)
        if prev_receipt_id:
            prev_path = _receipt_path(prev_receipt_id, state_dir=resolved_state)
            prev = _read_json_if_exists(prev_path)
            if prev is not None and prev.get("status") == "applied":
                replay = dict(prev["result"])
                replay["idempotentReplay"] = True
                return replay
            if prev is not None and prev.get("status") in ("applying", "needs_attention"):
                prev_trash = trash_backend
                if prev_trash is None and app is not None:
                    prev_trash = getattr(app, "trash_backend", None)
                if prev_trash is None:
                    prev_trash = get_system_trash_backend(registry_path=resolved_state / "trash-registry.json")
                prev_idx_raw = idx_path_resolved or prev.get("assetIndexPath")
                prev_idx = Path(prev_idx_raw).expanduser().resolve() if prev_idx_raw else None
                restored_prev, rem_trash, undone_prev, rem_splits, fail_reasons = _rollback_recorded(
                    prev.get("trashReceipts") or (),
                    prev.get("splitReceiptIds") or (),
                    effective_trash=prev_trash,
                    resolved_state=resolved_state,
                    idx_path=prev_idx,
                    app=app,
                    operator=operator,
                )
                rem_count = len(rem_trash) + len(rem_splits)
                if rem_count > 0:
                    updated_prev = dict(prev)
                    updated_prev["status"] = "needs_attention"
                    updated_prev["trashReceipts"] = rem_trash
                    updated_prev["splitReceiptIds"] = rem_splits
                    updated_prev["lastFailure"] = fail_reasons
                    updated_prev["updatedAt"] = _now_iso()
                    _persist_receipt(prev_path, updated_prev)
                    _LOGGER.error("中断回执恢复未全部完成 receiptId=%s remaining=%d", prev_receipt_id, rem_count)
                    raise _needs_attention_error(prev_receipt_id, rem_count)
                updated_prev = dict(prev)
                updated_prev["status"] = "rolled_back"
                updated_prev["trashReceipts"] = []
                updated_prev["splitReceiptIds"] = []
                updated_prev["rolledBackAt"] = _now_iso()
                _persist_receipt(prev_path, updated_prev)
                _clear_key_binding(keys_file, safe_key, prev_receipt_id)
                raise FootageTiersError(
                    409,
                    "previous_interrupted_rolled_back",
                    "上次中断时移走的文件已放回原位，请确认后再试。",
                    details={
                        "receiptId": prev_receipt_id,
                        "restoredCount": len(restored_prev) + len(undone_prev),
                    },
                )
    else:
        safe_key = None

    index = asset_library_index.load_index(idx_path_resolved) if (idx_path_resolved is not None and idx_path_resolved.is_file()) else None

    w_root = Path(work_root).expanduser().resolve() if work_root is not None else None
    item_by_id: dict[str, JsonRecord] = {}
    records_for_pairs: list[JsonRecord] = []
    for raw in items or ():
        if not isinstance(raw, Mapping):
            continue
        aid = _asset_id_of(raw)
        p = _resolve_item_path(raw, source_root=w_root, work_root=w_root)
        mt = _media_type_of(raw, p)
        item_by_id[aid] = {"raw": raw, "path": p, "mediaType": mt}
        records_for_pairs.append({"assetId": aid, "raw": raw, "path": p, "mediaType": mt, "liveKey": _pair_key_for(raw, p)})

    live_pairs = _build_live_pairs(records_for_pairs)
    # Also support pairAssetId specified directly in decisions.
    decision_map: dict[str, JsonRecord] = {}
    for dec in decisions:
        if not isinstance(dec, Mapping):
            raise FootageTiersError(422, "invalid_decision", "有条决定格式不对，没有动任何文件。")
        aid = _asset_id_of(dec)
        tier = dec.get("tier")
        if tier not in VALID_TIERS:
            raise FootageTiersError(422, "invalid_tier", "分档只能是特别好、可能有用或建议删。")
        if aid in decision_map:
            raise FootageTiersError(422, "duplicate_decision", "同一份素材传了两条决定。")
        decision_map[aid] = dict(dec)
        partner = _pick_str(dec, "pairAssetId", "pair_asset_id")
        if partner:
            live_pairs.setdefault(aid, partner)
            live_pairs.setdefault(partner, aid)

    # Live Photo coupling: check conflicts and auto-include omitted partner.
    for aid, dec in list(decision_map.items()):
        partner_id = live_pairs.get(aid)
        if not partner_id:
            continue
        if partner_id in decision_map:
            p_dec = decision_map[partner_id]
            if (dec["tier"] == TIER_CUT) != (p_dec["tier"] == TIER_CUT):
                raise FootageTiersError(
                    422,
                    "live_pair_mismatch",
                    "实况照片的两半要一起处理，不能只删一半。",
                    details={"assetId": aid, "pairAssetId": partner_id},
                )
        elif partner_id in item_by_id:
            decision_map[partner_id] = {
                "assetId": partner_id,
                "tier": dec["tier"],
                "reasonCode": dec.get("reasonCode", ""),
                "keepAssetId": dec.get("keepAssetId"),
                "keepSha256": dec.get("keepSha256"),
            }

    # Resolve paths for all targeted items to determine cut_mode.
    def _info_for(aid: str, dec: Mapping[str, JsonValue]) -> tuple[Mapping[str, JsonValue], Path | None, str]:
        meta = item_by_id.get(aid)
        raw = meta["raw"] if meta else {}
        path = _resolve_item_path(dec, source_root=w_root, work_root=w_root)
        if path is None and meta is not None:
            path = meta["path"]
        mt = meta["mediaType"] if meta else _media_type_of(raw or dec, path)
        return raw, path, mt

    cut_paths: list[Path] = []
    cut_raw_items: list[Mapping[str, JsonValue]] = []
    for aid, dec in decision_map.items():
        if dec["tier"] == TIER_CUT or dec.get("usableRanges") or (item_by_id.get(aid, {}).get("raw", {}).get("usableRanges")):
            raw, p, _ = _info_for(aid, dec)
            if p is not None:
                cut_paths.append(p)
            if raw:
                cut_raw_items.append({**raw, **dec})
            else:
                cut_raw_items.append(dec)

    resolved_cut_mode = resolve_cut_mode(
        cut_paths,
        cut_mode=cut_mode,
        media_root=media_root,
        items=cut_raw_items,
    )

    # Pre-flight 1: Boundary 4 in-use check (409 in_use) BEFORE touching anything.
    for aid, dec in decision_map.items():
        raw, _, _ = _info_for(aid, dec)
        usable_ranges = _normalize_usable_ranges(
            dec.get("usableRanges") or raw.get("usableRanges") or raw.get("usable_ranges")
        )
        if dec["tier"] == TIER_CUT or usable_ranges:
            used = _in_use_reasons(aid, raw or dec, index=index, in_use_checker=in_use_checker)
            if used:
                raise FootageTiersError(
                    409,
                    "in_use",
                    "有作品正在使用这份素材，不能删除。",
                    details={"assetId": aid, "usedBy": used if isinstance(used, list) else True},
                )
            partner_id = live_pairs.get(aid)
            if partner_id:
                p_raw = item_by_id.get(partner_id, {}).get("raw")
                p_used = _in_use_reasons(partner_id, p_raw, index=index, in_use_checker=in_use_checker)
                if p_used:
                    raise FootageTiersError(
                        409,
                        "in_use",
                        "这张实况照片的另一半正在作品里使用，不能删除。",
                        details={"assetId": partner_id, "usedBy": p_used if isinstance(p_used, list) else True},
                    )

    # Pre-flight 2: Boundary 3 live keeper SHA-256 verification for duplicates BEFORE deleting anything.
    for aid, dec in decision_map.items():
        if dec["tier"] != TIER_CUT:
            continue
        if _pick_str(dec, "reasonCode", "reason_code") != "duplicate":
            continue
        keep_id = _pick_str(dec, "keepAssetId", "keep_asset_id")
        expected_keep_sha = _pick_str(dec, "keepSha256", "keep_sha256").lower() or None
        if not keep_id:
            raise FootageTiersError(409, "keeper_mismatch", "重复素材缺少留存那份的记录，先不动。")
        if keep_id in decision_map and decision_map[keep_id]["tier"] == TIER_CUT:
            raise FootageTiersError(409, "keeper_mismatch", "不能把留存的那一份也一起删掉。")
        k_meta = item_by_id.get(keep_id)
        k_path = k_meta["path"] if k_meta else None
        k_raw = k_meta["raw"] if k_meta else {}
        if k_path is None:
            k_path = _resolve_item_path(k_raw, source_root=w_root, work_root=w_root)
        keeper_rec = {
            "path": k_path,
            "sha256": _pick_str(k_raw, "sha256").lower() or expected_keep_sha,
            "expectedSha256": expected_keep_sha or _pick_str(k_raw, "expectedSha256", "sha256").lower() or None,
        }
        ok, live_keep_sha = _verify_keeper_live(keeper_rec, expected_sha256=expected_keep_sha)
        if not ok or not live_keep_sha:
            raise FootageTiersError(409, "keeper_mismatch", "留存的那一份不存在或指纹不一致，没有删除。")
        _, dup_path, _ = _info_for(aid, dec)
        if dec.get("matchKind", "exact") == "exact" and dup_path is not None and dup_path.is_file():
            dup_sha = _safe_sha256(dup_path)
            if dup_sha != live_keep_sha:
                raise FootageTiersError(409, "keeper_mismatch", "这份和留存的那一份指纹不一致，没有删除。")
        dec["keepSha256"] = live_keep_sha

    kept: list[str] = []
    archived: list[str] = []
    trashed: list[str] = []
    skipped: list[str] = []
    split_parts: list[JsonRecord] = []
    freed_bytes = 0
    trash_receipts: list[JsonRecord] = []
    split_receipt_ids: list[str] = []
    skip_entries: list[JsonRecord] = []
    op_time = _now_iso()
    receipt_id = f"tier-{uuid.uuid4().hex[:16]}"

    # Split decisions into categories.
    to_split: list[tuple[str, JsonRecord, Mapping[str, JsonValue], Path, list[JsonRecord]]] = []
    to_cut: list[tuple[str, JsonRecord, Mapping[str, JsonValue], Path | None, str]] = []
    for aid, dec in decision_map.items():
        raw, path, mt = _info_for(aid, dec)
        usable_ranges = _normalize_usable_ranges(
            dec.get("usableRanges") or raw.get("usableRanges") or raw.get("usable_ranges")
        )
        if usable_ranges and dec["tier"] != TIER_BEST and path is not None:
            to_split.append((aid, dec, raw, path, usable_ranges))
        elif dec["tier"] == TIER_BEST:
            kept.append(aid)
        elif dec["tier"] == TIER_MAYBE:
            archived.append(aid)
        else:
            to_cut.append((aid, dec, raw, path, mt))

    # --- Cut mode: SKIP (camera card / external volume / outside media root) ---
    if resolved_cut_mode == "skip":
        # NEVER touch original card files and NEVER call media_trash_flow.
        for aid, dec, raw, path, _ in to_cut:
            size_b = int(_pick_num(dec, "bytes", "sizeBytes") or _pick_num(raw, "bytes", "sizeBytes", "size") or 0)
            if size_b == 0 and path is not None and path.is_file():
                try:
                    size_b = path.stat().st_size
                except OSError:
                    size_b = 0
            sha = _pick_str(dec, "sha256") or _pick_str(raw, "sha256") or (
                _safe_sha256(path) if (path is not None and path.is_file()) else ""
            )
            skipped.append(aid)
            freed_bytes += size_b
            skip_entries.append({
                "assetId": aid,
                "path": str(path) if path is not None else "",
                "sha256": sha or "",
                "bytes": size_b,
                "reasonCode": _pick_str(dec, "reasonCode", "reason_code"),
                "receiptId": receipt_id,
                "batchId": safe_batch,
                "createdAt": op_time,
            })
        for aid, dec, raw, path, usable_ranges in to_split:
            # On external cards, never modify/split original card file either; record skip plan.
            archived.append(aid)
            skip_entries.append({
                "assetId": aid,
                "path": str(path),
                "sha256": _safe_sha256(path) or "",
                "bytes": 0,
                "reasonCode": "partial_keep_planned",
                "usableRanges": usable_ranges,
                "receiptId": receipt_id,
                "batchId": safe_batch,
                "createdAt": op_time,
            })

        skips_file = _skips_path(state_dir=resolved_state)
        with _dir_lock(skips_file):
            store = _load_skips(skips_file)
            for entry in skip_entries:
                store["skipped"][entry["assetId"]] = entry
            write_json_atomic(skips_file, store, random_temp=True, fsync=True, cleanup="error", allow_nan=False)

        result = {
            "batchId": safe_batch,
            "receiptId": receipt_id,
            "cutMode": "skip",
            "kept": kept,
            "archived": archived,
            "trashed": [],
            "skipped": skipped,
            "splitParts": [],
            "freedBytes": freed_bytes,
            "retentionDays": 0,
            "undoable": True,
        }
        receipt = {
            "schemaVersion": 1,
            "receiptId": receipt_id,
            "batchId": safe_batch,
            "status": "applied",
            "cutMode": "skip",
            "operator": operator,
            "createdAt": op_time,
            "key": safe_key,
            "trashReceipts": [],
            "splitReceiptIds": [],
            "skippedAssetIds": [e["assetId"] for e in skip_entries],
            "result": result,
        }
        r_path = _receipt_path(receipt_id, state_dir=resolved_state)
        with _dir_lock(r_path):
            write_json_atomic(r_path, receipt, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
        if safe_key is not None:
            with _dir_lock(keys_file):
                keys_map = _load_keys(keys_file)
                keys_map[safe_key] = receipt_id
                write_json_atomic(keys_file, {"schemaVersion": 1, "keys": keys_map}, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
        return result

    # --- Cut mode: TRASH (library files -> 30-day recoverable trash via MediaTrashFlow) ---
    effective_work_root = w_root
    if effective_work_root is None:
        if media_root is not None:
            effective_work_root = Path(media_root).expanduser().resolve()
        elif cut_paths:
            effective_work_root = Path(os.path.commonpath([str(p.parent.resolve()) for p in cut_paths])).resolve()
        else:
            effective_work_root = local_media_root()

    effective_trash = trash_backend
    if effective_trash is None and app is not None:
        effective_trash = getattr(app, "trash_backend", None)
    if effective_trash is None:
        effective_trash = get_system_trash_backend(registry_path=resolved_state / "trash-registry.json")

    flow = MediaTrashFlow(effective_work_root, backend=effective_trash) if to_cut else None

    # Track trash flow work roots if split parts live in a different output dir.
    trash_work_root_by_receipt: list[JsonRecord] = []
    r_path = _receipt_path(receipt_id, state_dir=resolved_state)
    receipt: JsonRecord = {
        "schemaVersion": 1,
        "receiptId": receipt_id,
        "batchId": safe_batch,
        "status": "applying",
        "cutMode": "trash",
        "workRoot": str(effective_work_root),
        "operator": operator,
        "createdAt": op_time,
        "key": safe_key,
        "trashReceipts": [],
        "splitReceiptIds": [],
        "skippedAssetIds": [],
        "assetIndexPath": str(idx_path_resolved) if idx_path_resolved is not None else None,
        "result": None,
    }
    # Persist durable "applying" receipt and bind idempotency key BEFORE moving/splitting anything.
    _persist_receipt(r_path, receipt)
    if safe_key is not None:
        with _dir_lock(keys_file):
            keys_map = _load_keys(keys_file)
            keys_map[safe_key] = receipt_id
            write_json_atomic(keys_file, {"schemaVersion": 1, "keys": keys_map}, random_temp=True, fsync=True, cleanup="error", allow_nan=False)

    try:
        # 1. Handle single-usable-segment long videos via F24 split_long_video.
        for aid, dec, raw, path, usable_ranges in to_split:
            full_ranges, keep_nos = _build_contiguous_split_ranges(path, usable_ranges)
            target_out = Path(output_dir).expanduser().resolve() if output_dir is not None else path.parent
            try:
                split_res = slv.split_long_video(
                    path,
                    full_ranges,
                    output_dir=target_out,
                    asset_id=aid,
                    trash_backend=effective_trash,
                    asset_index_path=idx_path_resolved,
                    in_use_checker=in_use_checker,
                    state_dir=resolved_state,
                    app=app,
                )
            except slv.SplitLongVideoError as exc:
                raise FootageTiersError(exc.status, exc.code, exc.message, details=exc.details) from exc

            split_receipt_id = split_res.get("receiptId")
            if split_receipt_id:
                split_receipt_ids.append(split_receipt_id)
                receipt["splitReceiptIds"] = list(split_receipt_ids)
                receipt["updatedAt"] = _now_iso()
                _persist_receipt(r_path, receipt)

            parts = split_res.get("parts") or []
            unusable_entries: list[JsonRecord] = []
            for part in parts:
                if part["no"] in keep_nos:
                    split_parts.append({
                        "assetId": part["assetId"],
                        "sourceAssetId": aid,
                        "no": part["no"],
                        "path": part["path"],
                        "sha256": part["sha256"],
                        "bytes": part["bytes"],
                        "startFrame": part.get("startFrame"),
                        "endFrame": part.get("endFrame"),
                    })
                    kept.append(part["assetId"])
                else:
                    p_path = Path(part["path"]).resolve()
                    unusable_entries.append({
                        "assetId": part["assetId"],
                        "relativePath": _relative_under_root(p_path, target_out),
                        "sha256": part["sha256"],
                        "reasonCode": "accidental",
                        "bytes": int(part.get("bytes") or 0),
                    })
            if unusable_entries:
                part_flow = MediaTrashFlow(target_out, backend=effective_trash)
                for entry in unusable_entries:
                    confirmation = _build_trash_confirmation([entry], operator=operator, operation_time=op_time)
                    res = part_flow.trash_confirmed_candidates(
                        confirmation,
                        operator=operator,
                        second_confirmation=True,
                        operation_time=op_time,
                    )
                    # Always record moved receipts FIRST before inspecting pending.
                    for tr in res["receipts"]:
                        trash_work_root_by_receipt.append({
                            "workRoot": str(target_out),
                            "assetId": entry["assetId"],
                            "bytes": int(entry.get("bytes") or 0),
                            "receipt": tr,
                        })
                    if res["receipts"]:
                        receipt["trashReceipts"] = list(trash_work_root_by_receipt)
                        receipt["updatedAt"] = _now_iso()
                        _persist_receipt(r_path, receipt)
                    if res["pending"]:
                        raise FootageTiersError(503, "trash_failed", "切出的废段移进最近删除时失败，已停止。")
                    trashed.append(entry["assetId"])
                    freed_bytes += entry["bytes"]

        # 2. Handle whole-file cuts via MediaTrashFlow (one item at a time for durable crash recovery).
        whole_entries: list[JsonRecord] = []
        for aid, dec, raw, path, mt in to_cut:
            if path is None or not path.is_file():
                raise FootageTiersError(404, "source_missing", "有份要移出的素材找不到了，没有继续删除。")
            sha = _safe_sha256(path)
            if not sha:
                raise FootageTiersError(503, "source_unreadable", "有份素材读不了指纹，没有删除。")
            size_b = path.stat().st_size
            whole_entries.append({
                "assetId": aid,
                "relativePath": _relative_under_root(path, effective_work_root),
                "sha256": sha,
                "reasonCode": _pick_str(dec, "reasonCode", "reason_code"),
                "durationSec": _pick_num(dec, "durationSec", "duration_sec") or _pick_num(raw, "durationSec", "duration_sec", "duration"),
                "keepAssetId": _pick_str(dec, "keepAssetId", "keep_asset_id") or None,
                "keepSha256": _pick_str(dec, "keepSha256", "keep_sha256") or None,
                "matchKind": _pick_str(dec, "matchKind", "match_kind") or "exact",
                "bytes": size_b,
            })

        if whole_entries:
            assert flow is not None
            for entry in whole_entries:
                confirmation = _build_trash_confirmation([entry], operator=operator, operation_time=op_time)
                try:
                    trash_res = flow.trash_confirmed_candidates(
                        confirmation,
                        operator=operator,
                        second_confirmation=True,
                        operation_time=op_time,
                    )
                except MediaTrashFlowError as exc:
                    raise FootageTiersError(503, exc.code, "移进最近删除没有成功，文件没有丢失。") from exc
                # Always record moved receipts FIRST before inspecting pending.
                for tr in trash_res["receipts"]:
                    trash_work_root_by_receipt.append({
                        "workRoot": str(effective_work_root),
                        "assetId": entry["assetId"],
                        "bytes": int(entry.get("bytes") or 0),
                        "receipt": tr,
                    })
                if trash_res["receipts"]:
                    receipt["trashReceipts"] = list(trash_work_root_by_receipt)
                    receipt["updatedAt"] = _now_iso()
                    _persist_receipt(r_path, receipt)
                if trash_res["pending"]:
                    raise FootageTiersError(503, "trash_partial_failed", "有素材没能移进最近删除，已停下。")
                trashed.append(entry["assetId"])
                freed_bytes += entry["bytes"]

        trash_receipts = trash_work_root_by_receipt
    except BaseException:
        # Roll back anything already trashed or split in this call; never swallow restore failures.
        _, rem_trash, _, rem_splits, fail_reasons = _rollback_recorded(
            trash_work_root_by_receipt,
            split_receipt_ids,
            effective_trash=effective_trash,
            resolved_state=resolved_state,
            idx_path=idx_path_resolved,
            app=app,
            operator=operator,
        )
        rem_count = len(rem_trash) + len(rem_splits)
        if rem_count > 0:
            receipt["status"] = "needs_attention"
            receipt["trashReceipts"] = rem_trash
            receipt["splitReceiptIds"] = rem_splits
            receipt["lastFailure"] = fail_reasons
            receipt["updatedAt"] = _now_iso()
            _persist_receipt(r_path, receipt)
            _LOGGER.error("分档回滚未全部完成 receiptId=%s remaining=%d reasons=%s", receipt_id, rem_count, fail_reasons)
            raise _needs_attention_error(receipt_id, rem_count)
        receipt["status"] = "rolled_back"
        receipt["trashReceipts"] = []
        receipt["splitReceiptIds"] = []
        receipt["rolledBackAt"] = _now_iso()
        _persist_receipt(r_path, receipt)
        if safe_key is not None:
            _clear_key_binding(keys_file, safe_key, receipt_id)
        raise

    result = {
        "batchId": safe_batch,
        "receiptId": receipt_id,
        "cutMode": "trash",
        "kept": kept,
        "archived": archived,
        "trashed": trashed,
        "skipped": [],
        "splitParts": split_parts,
        "freedBytes": freed_bytes,
        "retentionDays": TRASH_RETENTION_DAYS,
        "undoable": True,
    }
    receipt["status"] = "applied"
    receipt["trashReceipts"] = list(trash_receipts)
    receipt["splitReceiptIds"] = list(split_receipt_ids)
    receipt["result"] = result
    receipt["completedAt"] = _now_iso()
    _persist_receipt(r_path, receipt)
    return result


# ---------------------------------------------------------------------------
# Public: list_recent_tier_trashed / restore_tier_trashed_item
# ---------------------------------------------------------------------------


def _parse_iso_utc(raw: JsonValue) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def list_recent_tier_trashed(
    app: StudioApplication,
    *,
    days: int = TRASH_RETENTION_DAYS,
    now: datetime | None = None,
) -> JsonRecord:
    """Return metadata-only un-restored trash entries written by apply_tiers within ``days``."""
    if type(days) is not int or days < 1 or days > 365:
        raise FootageTiersError(400, "invalid_days", "天数范围无效")
    r_dir = _receipts_dir(app=app)
    if not r_dir.is_dir():
        return {"days": days, "items": [], "total": 0}
    now_dt = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
    cutoff = now_dt - timedelta(days=days)
    items: list[JsonRecord] = []
    for path in sorted(r_dir.glob("*.json")):
        receipt = _read_json_if_exists(path)
        if not isinstance(receipt, dict):
            continue
        if receipt.get("status") != "applied" or receipt.get("cutMode", "trash") != "trash":
            continue
        tier_rcpt_id = str(receipt.get("receiptId") or path.stem)
        fallback_ts = receipt.get("completedAt") or receipt.get("createdAt")
        for idx, entry in enumerate(receipt.get("trashReceipts") or []):
            if not isinstance(entry, dict) or entry.get("restoredAt"):
                continue
            tr = entry.get("receipt")
            if not isinstance(tr, dict):
                continue
            ts_raw = tr.get("operation_time") or fallback_ts
            trashed_at = _parse_iso_utc(ts_raw)
            if trashed_at is None or trashed_at < cutoff:
                continue
            rel = str(tr.get("original_relative_path") or "")
            aid = str(entry.get("assetId") or tr.get("asset_id") or tr.get("media_id") or "")
            items.append({
                "receiptId": f"tier:{tier_rcpt_id}:{idx}",
                "tierReceiptId": tier_rcpt_id,
                "entryIndex": idx,
                "assetId": aid,
                "sha256": str(tr.get("sha256") or tr.get("content_sha256") or ""),
                "title": Path(rel).name if rel else aid,
                "note": f"在最近删除里，{days} 天内能找回",
                "trashedAt": ts_raw if isinstance(ts_raw, str) else trashed_at.isoformat(),
                "restorable": True,
            })
    items.sort(key=lambda item: (str(item.get("trashedAt") or ""), str(item["receiptId"])), reverse=True)
    return {"days": days, "items": items, "total": len(items)}


def restore_tier_trashed_item(
    receipt_ref: str,
    *,
    trash_backend: TrashBackend | None = None,
    state_dir: str | Path | None = None,
    app: StudioApplication | None = None,
    operator: str = "studio-user",
) -> JsonRecord:
    """Restore a single trashed item recorded inside an apply_tiers receipt."""
    parts = str(receipt_ref or "").split(":")
    if len(parts) != 3 or parts[0] != "tier" or not parts[2].isdigit():
        raise FootageTiersError(400, "invalid_receipt_id", "恢复凭证编号不对。")
    safe_receipt = _validate_safe_id(parts[1], "回执编号")
    idx = int(parts[2])
    resolved_state = _resolve_state_dir(state_dir=state_dir, app=app)
    r_path = _receipt_path(safe_receipt, state_dir=resolved_state)

    with _dir_lock(r_path):
        receipt = _read_json_if_exists(r_path)
        if not isinstance(receipt, dict):
            raise FootageTiersError(404, "receipt_missing", "没找到这条移走记录。")
        entries = list(receipt.get("trashReceipts") or [])
        if idx < 0 or idx >= len(entries) or not isinstance(entries[idx], dict):
            raise FootageTiersError(404, "receipt_missing", "没找到这条移走记录。")
        entry = dict(entries[idx])
        if entry.get("restoredAt"):
            raise FootageTiersError(409, "already_restored", "这份文件已经放回原位了。")
        tr = entry.get("receipt")
        if not isinstance(tr, dict):
            raise FootageTiersError(409, "receipt_invalid", "删除记录不完整，没法放回。")

        w_root = Path(entry["workRoot"]).expanduser().resolve()
        rel = str(tr.get("original_relative_path") or "")
        expected_sha = str(tr.get("sha256") or tr.get("content_sha256") or "")
        dest_path: Path | None = None
        if rel:
            cand = (w_root / rel).resolve(strict=False)
            try:
                cand.relative_to(w_root)
                dest_path = cand
            except ValueError as exc:
                raise FootageTiersError(409, "restore_path_invalid", "原来的位置不合法，没法放回。") from exc

        restored_from = "trash"
        outcome_sha = expected_sha
        outcome_rel = rel
        if dest_path is not None and (dest_path.exists() or dest_path.is_symlink()):
            if dest_path.is_symlink() or not dest_path.is_file():
                raise FootageTiersError(409, "restore_target_exists", "原来的位置已经有别的文件。")
            actual_sha = _safe_sha256(dest_path)
            if not expected_sha or actual_sha != expected_sha:
                raise FootageTiersError(409, "restore_target_exists", "原来的位置已经有别的文件。")
            restored_from = "already_restored"
            outcome_sha = actual_sha
        else:
            effective_trash = trash_backend
            if effective_trash is None and app is not None:
                effective_trash = getattr(app, "trash_backend", None)
            if effective_trash is None:
                effective_trash = get_system_trash_backend(registry_path=resolved_state / "trash-registry.json")
            flow = MediaTrashFlow(w_root, backend=effective_trash)
            try:
                outcome = flow.restore_receipt(tr, operator=operator, operation_time=_now_iso())
            except MediaTrashFlowError as exc:
                raise FootageTiersError(409, exc.code, "从最近删除放回失败，请检查文件状态。") from exc
            if outcome.get("status") != "restored" or not (outcome.get("restore_result") or {}).get("verified"):
                code = str((outcome.get("restore_result") or {}).get("failure_code") or "restore_verification_failed")
                if code in ("restore_target_exists", "target_exists"):
                    raise FootageTiersError(409, "restore_target_exists", "原来的位置已经有别的文件。")
                raise FootageTiersError(409, code, "从最近删除放回失败，请检查文件状态。")
            outcome_sha = str(outcome.get("sha256") or expected_sha)
            outcome_rel = str(outcome.get("original_relative_path") or rel)

        now_iso = _now_iso()
        entry["restoredAt"] = now_iso
        entries[idx] = entry
        updated = dict(receipt)
        updated["trashReceipts"] = entries
        updated["updatedAt"] = now_iso
        all_restored = all(
            not isinstance(item, dict) or bool(item.get("restoredAt"))
            for item in entries
        ) and not (updated.get("splitReceiptIds") or [])
        if all_restored:
            updated["status"] = "undone"
            updated["undoneAt"] = now_iso
        write_json_atomic(r_path, updated, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
        if all_restored and updated.get("key"):
            _clear_key_binding(_keys_path(state_dir=resolved_state), str(updated["key"]), safe_receipt)
        return {
            "receiptId": receipt_ref,
            "restored": True,
            "restoredFrom": restored_from,
            "sha256": outcome_sha,
            "originalRelativePath": outcome_rel,
            "allRestored": all_restored,
        }


# ---------------------------------------------------------------------------
# Public: undo_tiers
# ---------------------------------------------------------------------------


def undo_tiers(
    receipt_id: str,
    *,
    trash_backend: TrashBackend | None = None,
    asset_index_path: str | Path | None = None,
    state_dir: str | Path | None = None,
    app: StudioApplication | None = None,
    operator: str = "studio-user",
) -> JsonRecord:
    """Undo a previous apply_tiers call.

    - cutMode="trash": calls MediaTrashFlow.restore_receipt (verifying SHA-256)
      for every trashed item/part, then calls F24 undo_split for any splits.
    - cutMode="skip": clears the skip receipt without touching card files.
    """
    safe_receipt = _validate_safe_id(receipt_id, "回执编号")
    resolved_state = _resolve_state_dir(state_dir=state_dir, app=app)
    r_path = _receipt_path(safe_receipt, state_dir=resolved_state)

    with _dir_lock(r_path):
        receipt = _read_json_if_exists(r_path)
        if receipt is None:
            raise FootageTiersError(404, "receipt_missing", "找不到这次整理记录，无法撤回。")
        cut_mode = receipt.get("cutMode", "trash")
        if receipt.get("status") in ("undone", "rolled_back"):
            return {
                "receiptId": safe_receipt,
                "undone": True,
                "alreadyUndone": True,
                "cutMode": cut_mode,
                "restored": [],
                "clearedSkipped": [],
                "undoneSplits": [],
            }
        if receipt.get("status") not in ("applied", "applying", "needs_attention"):
            raise FootageTiersError(409, "receipt_not_undoable", "这次整理记录状态异常，无法撤回。")

        if cut_mode == "skip":
            cleared: list[str] = list(receipt.get("skippedAssetIds") or ())
            skips_file = _skips_path(state_dir=resolved_state)
            with _dir_lock(skips_file):
                store = _load_skips(skips_file)
                for aid in cleared:
                    entry = store["skipped"].get(aid)
                    if isinstance(entry, dict) and entry.get("receiptId") == safe_receipt:
                        store["skipped"].pop(aid, None)
                write_json_atomic(skips_file, store, random_temp=True, fsync=True, cleanup="error", allow_nan=False)

            updated = dict(receipt)
            updated["status"] = "undone"
            updated["undoneAt"] = _now_iso()
            write_json_atomic(r_path, updated, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
            return {
                "receiptId": safe_receipt,
                "undone": True,
                "alreadyUndone": False,
                "cutMode": "skip",
                "restored": [],
                "clearedSkipped": cleared,
                "undoneSplits": [],
            }

        # cutMode == "trash": restore via MediaTrashFlow.restore_receipt (checks SHA-256) + F24 undo_split.
        effective_trash = trash_backend
        if effective_trash is None and app is not None:
            effective_trash = getattr(app, "trash_backend", None)
        if effective_trash is None:
            effective_trash = get_system_trash_backend(registry_path=resolved_state / "trash-registry.json")

        idx_raw = asset_index_path or receipt.get("assetIndexPath") or (getattr(app, "asset_index_path", None) if app is not None else None)
        idx_resolved = Path(idx_raw).expanduser().resolve() if idx_raw is not None else None
        restored_items, rem_trash, undone_splits, rem_splits, fail_reasons = _rollback_recorded(
            receipt.get("trashReceipts") or (),
            receipt.get("splitReceiptIds") or (),
            effective_trash=effective_trash,
            resolved_state=resolved_state,
            idx_path=idx_resolved,
            app=app,
            operator=operator,
        )
        rem_count = len(rem_trash) + len(rem_splits)
        if rem_count > 0:
            updated = dict(receipt)
            updated["status"] = "needs_attention"
            updated["trashReceipts"] = rem_trash
            updated["splitReceiptIds"] = rem_splits
            updated["lastFailure"] = fail_reasons
            updated["updatedAt"] = _now_iso()
            write_json_atomic(r_path, updated, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
            _LOGGER.error("撤回未全部完成 receiptId=%s remaining=%d reasons=%s", safe_receipt, rem_count, fail_reasons)
            raise _needs_attention_error(safe_receipt, rem_count)

        updated = dict(receipt)
        updated["status"] = "undone"
        updated["trashReceipts"] = []
        updated["splitReceiptIds"] = []
        updated["undoneAt"] = _now_iso()
        write_json_atomic(r_path, updated, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
        if receipt.get("key"):
            _clear_key_binding(_keys_path(state_dir=resolved_state), receipt["key"], safe_receipt)
        return {
            "receiptId": safe_receipt,
            "undone": True,
            "alreadyUndone": False,
            "cutMode": "trash",
            "restored": restored_items,
            "clearedSkipped": [],
            "undoneSplits": undone_splits,
        }


__all__ = [
    "BLUR_VARIANCE_THRESHOLD",
    "CUT_REASON_CODES",
    "FootageTiersError",
    "TIER_BEST",
    "TIER_CUT",
    "TIER_MAYBE",
    "TRASH_RETENTION_DAYS",
    "VALID_CUT_MODES",
    "VALID_TIERS",
    "apply_tiers",
    "resolve_cut_mode",
    "suggest_tiers",
    "undo_tiers",
]

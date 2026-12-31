"""Transmit and withdraw per-trip reviewed footage text via DeskPort (mediapilot footage)."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import logging
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence
import uuid

from scripts.constants import ALLOWED_SHOTS, ASSET_LIBRARY_INDEX_SHA256_PATTERN
from scripts.intake import (
    asset_library_index,
    inbox_frame,
    text_search,
    trip_text,
    trip_text_defaults,
    trip_text_open,
    trip_text_thumb,
)
from scripts.media import now_iso
from scripts.runtime_paths import local_media_root
from studio.script_sheet.constants import (
    FOOTAGE_ALLOWED_ORIENTATIONS,
    FOOTAGE_PROCESSING_CODES,
    FOOTAGE_RATE_LIMITED_CODES,
    FOOTAGE_RECONCILE_TIMEOUT_SECONDS,
    FOOTAGE_SEND_TIMEOUT_SECONDS,
    FOOTAGE_TIMEOUT_CODES,
)
from studio.script_sheet.desk_port import (
    DeskAway,
    DeskDenied,
    DeskFailed,
    DeskPort,
    DeskPortError,
    DeskRefused,
    DeskUnreadable,
    DeskUnsupported,
    active_footage_op,
    canonical_footage_json,
    clear_reconcile_cooldown,
    clear_withdraw_preempt,
    end_footage_op,
    footage_payload_digest,
    footage_text_shape_digest,
    is_withdraw_preempted,
    mark_reconcile_cooldown,
    port_for,
    reconcile_in_cooldown,
    request_withdraw_preempt,
    try_begin_footage_op,
)

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


_log = logging.getLogger("intake.trip_text_send")
_sha64_re = re.compile(ASSET_LIBRARY_INDEX_SHA256_PATTERN.pattern, re.IGNORECASE)

FOOTAGE_MAX_THUMBS_PER_TRIP = 100
FOOTAGE_MAX_PAYLOAD_BYTES = 8 * 1024 * 1024  # 8 MiB canonical JSON limit
FOOTAGE_RETRY_BASE_SECONDS = 30
FOOTAGE_RETRY_MAX_SECONDS = 1800
FOOTAGE_MAX_PREPARE_ATTEMPTS = 3
FOOTAGE_DELIVERY_ORIGINS = frozenset({"auto", "backfill", "retry", "manual"})
_THUMB_JSON_OVERHEAD_BYTES = len(',"thumbJpegBase64":""')
_RETRY_AFTER_KEYS = (
    "retryAfter",
    "retry_after",
    "retryAfterSeconds",
    "retry_after_seconds",
)
_PREEMPT_WAIT_EXTRA_SECONDS = 5.0


def _norm_orientation(raw: JsonValue) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    canon = text_search._canon_orientation(raw)
    return canon if canon in FOOTAGE_ALLOWED_ORIENTATIONS else None


def _norm_duration_ms(raw: JsonValue) -> int | None:
    if type(raw) is int and raw > 0:
        return raw
    return None


def _valid_sha64(raw: JsonValue) -> str | None:
    if not isinstance(raw, str):
        return None
    clean = raw.strip().lower()
    if _sha64_re.fullmatch(clean):
        return clean
    return None


def _asset_fingerprints_by_id(index: Mapping[str, JsonValue]) -> dict[str, str]:
    """Map every assetId in the index (including superseded originals) to its 64-hex sha256."""
    result: dict[str, str] = {}
    for asset in index.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        aid = asset.get("assetId") or asset.get("asset_id")
        if not isinstance(aid, str) or not aid:
            continue
        sha = None
        versions = asset.get("versions")
        if isinstance(versions, list) and versions:
            current_ver = asset.get("version", versions[-1].get("version", 1))
            chosen = next((v for v in versions if isinstance(v, dict) and v.get("version") == current_ver), None)
            if chosen is None and isinstance(versions[-1], dict):
                chosen = versions[-1]
            if isinstance(chosen, dict):
                sha = _valid_sha64(chosen.get("sha256") or chosen.get("source_sha256"))
        if sha is None:
            sha = _valid_sha64(asset.get("sha256") or asset.get("source_sha256"))
        if sha is not None:
            result[aid] = sha
    return result


def _parent_asset_id(card: Mapping[str, JsonValue]) -> str | None:
    if card.get("partNo") and card.get("sourceAssetId"):
        return str(card["sourceAssetId"])
    if card.get("originalAssetId"):
        return str(card["originalAssetId"])
    return None


def _is_definite_failure(exc: DeskPortError) -> bool:
    return isinstance(exc, (DeskUnsupported, DeskDenied, DeskRefused, DeskAway, DeskFailed))


def _is_uncertain_delivery_error(exc: DeskPortError) -> bool:
    if isinstance(exc, DeskUnreadable):
        return True
    if isinstance(exc, DeskAway):
        if exc.exit_code == 4 or exc.code in FOOTAGE_PROCESSING_CODES:
            return True
    return False


def _extract_retry_after_seconds(exc: DeskPortError) -> int | None:
    data = getattr(exc, "data", None)
    if not isinstance(data, Mapping):
        return None
    for key in _RETRY_AFTER_KEYS:
        raw = data.get(key)
        if raw is None or isinstance(raw, bool):
            continue
        if isinstance(raw, (int, float)) and math.isfinite(raw) and raw > 0:
            return max(1, min(int(math.ceil(raw)), FOOTAGE_RETRY_MAX_SECONDS))
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                continue
            try:
                num = float(text)
            except ValueError:
                try:
                    dt = datetime.fromisoformat(text)
                except ValueError:
                    continue
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                delta = (dt - datetime.now(timezone.utc)).total_seconds()
                if delta > 0:
                    return max(1, min(int(math.ceil(delta)), FOOTAGE_RETRY_MAX_SECONDS))
                continue
            if math.isfinite(num) and num > 0:
                return max(1, min(int(math.ceil(num)), FOOTAGE_RETRY_MAX_SECONDS))
    return None


def _compute_next_retry_at(retry_count: int, *, server_wait_seconds: int | None = None) -> str:
    backoff = min(
        FOOTAGE_RETRY_MAX_SECONDS,
        FOOTAGE_RETRY_BASE_SECONDS * (2 ** min(max(retry_count, 0), 6)),
    )
    delay = max(server_wait_seconds, backoff) if server_wait_seconds is not None else backoff
    delay = max(1, min(delay, FOOTAGE_RETRY_MAX_SECONDS))
    return (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()


def _classify_delivery_retry_reason(exc: DeskPortError) -> str:
    if isinstance(exc, DeskUnreadable):
        return "send_unsure"
    if isinstance(exc, DeskAway):
        if exc.exit_code == 4 or exc.code in FOOTAGE_PROCESSING_CODES:
            return "processing"
        if exc.code in FOOTAGE_RATE_LIMITED_CODES:
            return "rate_limited"
        if exc.code in FOOTAGE_TIMEOUT_CODES:
            return "timeout"
        return "offline"
    return "send_failed"


def _classify_delivery_blocked_reason(exc: DeskPortError) -> str:
    if isinstance(exc, DeskUnsupported):
        return "desk_unsupported"
    if isinstance(exc, DeskDenied):
        return "desk_unlinked"
    if isinstance(exc, DeskRefused):
        return exc.code or "desk_refused"
    if isinstance(exc, DeskFailed):
        return exc.code or "send_failed"
    return exc.code or "desk_refused"


def _map_desk_error(exc: DeskPortError, *, for_withdraw: bool = False) -> trip_text.TripTextError:
    if isinstance(exc, DeskUnsupported):
        return trip_text.TripTextError(409, "desk_unsupported", "策划台还收不了，勾好的都在。")
    if isinstance(exc, DeskDenied):
        return trip_text.TripTextError(409, "desk_unlinked", "还没连策划台，勾好的都在。")
    if isinstance(exc, DeskRefused):
        say = (exc.say or "").strip() or "策划台没收下这一趟，请检查后再试。"
        return trip_text.TripTextError(409, "desk_refused", say)
    if isinstance(exc, DeskAway):
        return trip_text.TripTextError(503, "upstream_unavailable", "策划台连不上，勾好的都在，连上再传。")
    if isinstance(exc, DeskFailed):
        if for_withdraw:
            return trip_text.TripTextError(502, "send_failed", "没撤回，请再试一次。")
        return trip_text.TripTextError(502, "send_failed", "没传完，策划台里还是上一次的。")
    # DeskUnreadable / uncertain outcome (timeout without confirmation, malformed JSON, etc.)
    if for_withdraw:
        return trip_text.TripTextError(502, "send_unsure", "不确定撤掉没有，再撤一次就行。")
    return trip_text.TripTextError(502, "send_unsure", "不确定传完没有，再传一次不会重复。")


def _expected_send_shape(view: Mapping[str, JsonValue]) -> tuple[str, list[JsonRecord]]:
    expected_name = (view.get("name") or "").strip() or trip_text._default_trip_title(
        str((view.get("trip") or {}).get("date") or "")
    )
    expected_clips: list[dict[str, Any]] = []
    for clip in view.get("clips") or []:
        picked_rows = [r for r in clip.get("rows") or [] if r.get("picked")]
        if not picked_rows:
            continue
        expected_clips.append({
            "assetId": clip["assetId"],
            "version": clip["version"],
            "sendTitle": clip["sendTitle"],
            "who": clip["who"],
            "rows": [{"rowId": r["rowId"], "digest": r["digest"]} for r in picked_rows],
        })
    return expected_name, expected_clips


def _matches_expected(
    req_name: str,
    req_clips: Sequence[Mapping[str, JsonValue]],
    expected_name: str,
    expected_clips: Sequence[Mapping[str, JsonValue]],
) -> bool:
    if req_name != expected_name:
        return False
    if len(req_clips) != len(expected_clips):
        return False
    for rc, ec in zip(req_clips, expected_clips):
        if (
            rc.get("assetId") != ec["assetId"]
            or rc.get("version") != ec["version"]
            or rc.get("sendTitle") != ec["sendTitle"]
            or rc.get("who") != ec["who"]
        ):
            return False
        req_rows = rc.get("rows")
        exp_rows = ec["rows"]
        if not isinstance(req_rows, list) or len(req_rows) != len(exp_rows):
            return False
        for rr, er in zip(req_rows, exp_rows):
            if not isinstance(rr, Mapping):
                return False
            if rr.get("rowId") != er["rowId"] or rr.get("digest") != er["digest"]:
                return False
    return True


def _build_cli_payload_from_clips(
    trip_id: str,
    title: str,
    clips_src: Sequence[Mapping[str, JsonValue]],
    group: Mapping[str, JsonValue],
    index: Mapping[str, JsonValue],
    *,
    only_picked: bool,
) -> tuple[JsonRecord, dict[str, dict[str, str]], dict[str, str]]:
    """Build exact mediapilot footage send JSON payload (strict keys, zero path/place leakage)."""
    cards_by_key: dict[tuple[str, int], dict[str, Any]] = {}
    for card, row in group.get("entries") or []:
        ver = row.get("version")
        if type(ver) is int:
            cards_by_key[(card["assetId"], ver)] = card

    fp_by_id = _asset_fingerprints_by_id(index)
    cli_clips: list[dict[str, Any]] = []
    sent_clips_meta: dict[str, dict[str, str]] = {}
    sent_rows_meta: dict[str, str] = {}

    for clip in clips_src:
        rows_raw = clip.get("rows") or []
        chosen_rows = [r for r in rows_raw if r.get("picked")] if only_picked else list(rows_raw)
        if not chosen_rows:
            continue
        fp = _valid_sha64(clip.get("sha256"))
        if fp is None:
            raise trip_text.TripTextError(503, "index_unreadable", "素材指纹读不到，先没有传。")

        card = cards_by_key.get((clip["assetId"], clip["version"])) or {}
        parent_id = _parent_asset_id(card)
        derived_from: str | None = None
        if parent_id is not None:
            derived_from = fp_by_id.get(parent_id)
            if derived_from is None:
                _log.warning("trip_text_send derivedFrom fingerprint unavailable for trip=%s", trip_id)

        cli_lines: list[dict[str, Any]] = []
        for row in chosen_rows:
            kind = row["kind"]
            shot = row.get("shot") if (kind == "visual" and row.get("shot") in ALLOWED_SHOTS) else ""
            best_ms = row.get("bestMs") if kind == "visual" else None
            authored_by = row.get("authoredBy")
            if authored_by not in ("human", "ai"):
                authored_by = "human" if row.get("edited") else "ai"
            cli_lines.append({
                "lineId": row["rowId"],
                "kind": kind,
                "startMs": row["startMs"],
                "endMs": row["endMs"],
                "text": row["text"],
                "shot": shot,
                "bestMs": best_ms,
                "authoredBy": authored_by,
                "contentDigest": row["digest"],
            })
            sent_rows_meta[row["rowId"]] = row["digest"]

        who_str = clip.get("who") or ""
        cli_clips.append({
            "fingerprint": fp,
            "displayName": clip["sendTitle"],
            "durationMs": _norm_duration_ms(clip.get("durationMs")),
            "orientation": _norm_orientation(clip.get("orientation")),
            "people": who_str if who_str else None,
            "derivedFrom": derived_from,
            "lines": cli_lines,
        })
        ckey = trip_text._clip_key(clip["assetId"], clip["version"])
        sent_clips_meta[ckey] = {
            "fingerprint": fp,
            "sendTitle": clip["sendTitle"],
            "who": who_str,
        }

    cli_payload = {
        "tripId": trip_id,
        "title": title,
        "clips": cli_clips,
    }
    return cli_payload, sent_clips_meta, sent_rows_meta


def _build_cli_payload(
    trip_id: str,
    title: str,
    view: Mapping[str, JsonValue],
    group: Mapping[str, JsonValue],
    index: Mapping[str, JsonValue],
) -> tuple[JsonRecord, dict[str, dict[str, str]], dict[str, str]]:
    """Build exact mediapilot footage send JSON payload from picked rows."""
    return _build_cli_payload_from_clips(
        trip_id,
        title,
        view.get("clips") or [],
        group,
        index,
        only_picked=True,
    )


def _resolve_clip_source_path(
    app: StudioApplication,
    index: Mapping[str, JsonValue],
    asset_id: str,
    version: int,
    sha256: str,
) -> Path | None:
    """Locate a regular media file for one asset version within allowed roots (no symlink escape)."""
    roots_by_name, project_roots = inbox_frame._project_workspace_roots(app, asset_id=asset_id)
    fallback_roots: list[Path] = []
    explicit_media = getattr(app, "media_root", None)
    if isinstance(explicit_media, (Path, str)) and str(explicit_media).strip():
        fallback_roots.append(Path(explicit_media).expanduser())
    media_root = local_media_root()
    if isinstance(media_root, Path):
        fallback_roots.append(media_root)
    idx_path = getattr(app, "asset_index_path", None)
    if isinstance(idx_path, Path):
        fallback_roots.append(idx_path.parent)
    else:
        try:
            fallback_roots.append(trip_text._index_path(app).parent)
        except trip_text.TripTextError:
            pass

    norm_sha = sha256.strip().lower()
    matched_asset: dict[str, Any] | None = None
    matched_ver: dict[str, Any] | None = None
    for asset in index.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        aid = asset.get("asset_id") or asset.get("assetId")
        if aid != asset_id:
            continue
        matched_asset = asset
        versions = asset.get("versions")
        if isinstance(versions, list) and versions:
            for ver in versions:
                if isinstance(ver, dict) and ver.get("version") == version:
                    matched_ver = ver
                    break
            if matched_ver is None:
                for ver in reversed(versions):
                    if isinstance(ver, dict) and str(ver.get("sha256") or "").strip().lower() == norm_sha:
                        matched_ver = ver
                        break
        break

    if matched_asset is None:
        return None

    preferred_roots: list[Path] = []
    for key in (matched_asset.get("source_project"), matched_asset.get("source")):
        if isinstance(key, str) and key in roots_by_name:
            preferred_roots.append(roots_by_name[key])
    local_roots = [*preferred_roots, *project_roots, *fallback_roots]

    candidates: list[tuple[str, str, int | None]] = []
    ver_obj = matched_ver if isinstance(matched_ver, dict) else matched_asset
    raw_ver_size = ver_obj.get("size")
    ver_size = raw_ver_size if type(raw_ver_size) is int and raw_ver_size >= 0 else None

    locations = ver_obj.get("locations")
    if isinstance(locations, list):
        for loc in locations:
            if not isinstance(loc, dict) or not isinstance(loc.get("path"), str):
                continue
            loc_id = str(loc.get("locationId") or "local").strip() or "local"
            if loc_id == "cloud":
                continue
            kind = str(loc.get("kind") or "original").strip().lower() or "original"
            if kind == "original":
                candidates.append((loc["path"], loc_id, ver_size))

    top_sha = str(matched_asset.get("source_sha256") or matched_asset.get("sha256") or "").strip().lower()
    if not matched_ver or top_sha == norm_sha:
        raw_top_size = matched_asset.get("source_size")
        top_size = raw_top_size if type(raw_top_size) is int and raw_top_size >= 0 else ver_size
        for field in ("source_relative_path", "icloud_copy"):
            val = matched_asset.get(field)
            if isinstance(val, str) and val:
                candidates.append((val, "local", top_size))

    unreadable_candidate: Path | None = None
    for size_strict in (True, False):
        for rel_raw, loc_id, size_hint in candidates:
            try:
                safe_rel = asset_library_index.validate_relative_path(rel_raw, "asset_location")
            except asset_library_index.AssetIndexError:
                continue
            check_size = size_hint if size_strict else None
            if loc_id != "local":
                ext_root = inbox_frame._resolve_external_root(app, loc_id)
                if ext_root is None:
                    continue
                cand_path = ext_root / safe_rel
                found = inbox_frame._safe_regular_file(cand_path, [ext_root], expected_size=check_size)
                if found is not None:
                    return found
                if unreadable_candidate is None:
                    try:
                        cand_path.lstat()
                    except PermissionError:
                        unreadable_candidate = cand_path
                    except OSError:
                        pass
            else:
                for root in local_roots:
                    cand_path = root / safe_rel
                    found = inbox_frame._safe_regular_file(cand_path, [root], expected_size=check_size)
                    if found is not None:
                        return found
                    if unreadable_candidate is None:
                        try:
                            cand_path.lstat()
                        except PermissionError:
                            unreadable_candidate = cand_path
                        except OSError:
                            pass
    return unreadable_candidate


def _attach_thumbnails(
    app: StudioApplication,
    trip_id: str,
    index: Mapping[str, JsonValue],
    cli_payload: JsonRecord,
    selected_clips: Sequence[Mapping[str, JsonValue]],
    *,
    with_thumb: bool,
) -> tuple[int, int, list[dict[str, str]]]:
    """Attach up to 100 visual-only 480x360 JPEG thumbnails within the 8 MiB whole-payload limit.

    Always preserves all text first. Raises ``TripTextError(409, "footage_too_large", ...)``
    only when the text-only payload itself exceeds ``FOOTAGE_MAX_PAYLOAD_BYTES``.
    Returns ``(attached_count, omitted_count, failures)``.
    """
    current_size = len(canonical_footage_json(cli_payload))
    if current_size > FOOTAGE_MAX_PAYLOAD_BYTES:
        raise trip_text.TripTextError(
            409,
            "footage_too_large",
            "这一趟文字本身超过上限，无法发送。",
        )

    if not with_thumb:
        return 0, 0, []

    attached = 0
    omitted = 0
    failures: list[dict[str, str]] = []
    budget_full = False
    source_cache: dict[tuple[str, int, str], Path | None] = {}

    for cli_clip, sel_clip in zip(cli_payload["clips"], selected_clips):
        clip_key = (str(sel_clip["assetId"]), int(sel_clip["version"]), str(cli_clip["fingerprint"]))
        for cli_line in cli_clip["lines"]:
            if cli_line["kind"] != "visual":
                continue
            if attached >= FOOTAGE_MAX_THUMBS_PER_TRIP or budget_full:
                omitted += 1
                continue
            if current_size + _THUMB_JSON_OVERHEAD_BYTES >= FOOTAGE_MAX_PAYLOAD_BYTES:
                budget_full = True
                omitted += 1
                continue

            if clip_key not in source_cache:
                source_cache[clip_key] = _resolve_clip_source_path(
                    app,
                    index,
                    clip_key[0],
                    clip_key[1],
                    clip_key[2],
                )
            source_path = source_cache[clip_key]
            thumb_res = trip_text_thumb.extract_segment_thumbnail(
                source_path,
                cli_line["startMs"],
                cli_line["endMs"],
                best_ms=cli_line.get("bestMs"),
            )
            if not thumb_res.ok or thumb_res.data is None:
                reason = thumb_res.reason or trip_text_thumb.REASON_EXTRACT_FAILED
                failures.append({"lineId": cli_line["lineId"], "reason": reason})
                _log.warning(
                    "trip_text_send thumb_failed trip=%s line=%s reason=%s",
                    trip_id,
                    cli_line["lineId"],
                    reason,
                )
                continue

            b64 = base64.b64encode(thumb_res.data).decode("ascii")
            added_bytes = _THUMB_JSON_OVERHEAD_BYTES + len(b64)
            if current_size + added_bytes > FOOTAGE_MAX_PAYLOAD_BYTES:
                budget_full = True
                omitted += 1
                continue

            cli_line["thumbJpegBase64"] = b64
            current_size += added_bytes
            attached += 1

    return attached, omitted, failures


def _selection_fingerprint(selection: Mapping[str, JsonValue]) -> tuple[JsonValue, ...]:
    clips_sig: list[tuple[Any, ...]] = []
    for clip in selection.get("clips") or []:
        rows_sig = tuple(
            (r["rowId"], r["digest"], r["kind"], r["startMs"], r["endMs"])
            for r in (clip.get("rows") or [])
        )
        clips_sig.append((
            clip["assetId"],
            clip["version"],
            str(clip.get("sha256") or "").lower(),
            clip["sendTitle"],
            clip["who"],
            rows_sig,
        ))
    return (
        selection.get("title"),
        selection.get("mode"),
        tuple(clips_sig),
    )


def _legacy_sent_matches_payload(
    sent_rec: Mapping[str, JsonValue] | None,
    cli_payload: Mapping[str, JsonValue],
    *,
    has_thumbs: bool,
) -> bool:
    """Match an older local `sent` record that lacks `payloadDigest` against a text-only payload."""
    if has_thumbs or not isinstance(sent_rec, Mapping):
        return False
    if sent_rec.get("name") != cli_payload.get("title"):
        return False
    sent_clips_map = sent_rec.get("clips")
    sent_rows_map = sent_rec.get("rows")
    if not isinstance(sent_clips_map, Mapping) or not isinstance(sent_rows_map, Mapping):
        return False
    payload_clips = cli_payload.get("clips") or []
    if len(sent_clips_map) != len(payload_clips):
        return False
    sent_clip_set = sorted(
        (
            str(meta.get("fingerprint") or "").lower(),
            str(meta.get("sendTitle") or ""),
            str(meta.get("who") or ""),
        )
        for meta in sent_clips_map.values()
        if isinstance(meta, Mapping)
    )
    payload_clip_set = sorted(
        (
            str(c.get("fingerprint") or "").lower(),
            str(c.get("displayName") or ""),
            str(c.get("people") or ""),
        )
        for c in payload_clips
    )
    if sent_clip_set != payload_clip_set:
        return False
    payload_rows_map = {
        line["lineId"]: line["contentDigest"]
        for c in payload_clips
        for line in (c.get("lines") or [])
    }
    return dict(sent_rows_map) == payload_rows_map


def _same_delivery_identity(
    stored: Mapping[str, JsonValue] | None,
    current: Mapping[str, JsonValue] | None,
) -> bool:
    if stored is None or current is None:
        return True
    return dict(stored) == dict(current)


def _prior_sent_thumb_meta(
    state: Mapping[str, JsonValue],
    *,
    identity: Mapping[str, str] | None,
) -> JsonRecord | None:
    """Return prior sent text/thumbnail metadata when identity matches and optional metadata fields exist."""
    sent_rec = state.get("sent")
    if not isinstance(sent_rec, Mapping):
        return None
    stored_identity = state.get("deliveryIdentity")
    if stored_identity is None and isinstance(sent_rec.get("identity"), Mapping):
        stored_identity = sent_rec["identity"]
    if not _same_delivery_identity(stored_identity, identity):
        return None
    prev_text_digest = sent_rec.get("textDigest")
    prev_with_thumb = sent_rec.get("withThumb")
    prev_thumb_count = sent_rec.get("thumbCount")
    prev_failed_count = sent_rec.get("failedThumbCount")
    if (
        not isinstance(prev_text_digest, str)
        or not prev_text_digest
        or type(prev_with_thumb) is not bool
        or type(prev_thumb_count) is not int
        or prev_thumb_count < 0
        or type(prev_failed_count) is not int
        or prev_failed_count < 0
    ):
        return None
    raw_omitted = sent_rec.get("omittedThumbCount")
    prev_omitted = raw_omitted if type(raw_omitted) is int and raw_omitted >= 0 else 0
    return {
        "textDigest": prev_text_digest.lower(),
        "withThumb": prev_with_thumb,
        "thumbCount": prev_thumb_count,
        "failedThumbCount": prev_failed_count,
        "omittedThumbCount": prev_omitted,
        "payloadDigest": state.get("sentDigest") or sent_rec.get("payloadDigest"),
    }


def _already_sent_payload(
    state: Mapping[str, JsonValue],
    cli_payload: Mapping[str, JsonValue],
    payload_digest: str,
    *,
    has_thumbs: bool,
    identity: Mapping[str, str] | None,
) -> bool:
    sent_rec = state.get("sent")
    if not isinstance(sent_rec, Mapping):
        return False
    stored_identity = state.get("deliveryIdentity")
    if stored_identity is None and isinstance(sent_rec.get("identity"), Mapping):
        stored_identity = sent_rec["identity"]
    if not _same_delivery_identity(stored_identity, identity):
        return False
    last_digest = state.get("sentDigest") or sent_rec.get("payloadDigest")
    if isinstance(last_digest, str) and last_digest:
        return last_digest.lower() == payload_digest
    return _legacy_sent_matches_payload(sent_rec, cli_payload, has_thumbs=has_thumbs)


def _clear_sending_best_effort(app: StudioApplication, trip_id: str, *, expected_token: str | None = None) -> None:
    try:
        with trip_text._trip_lock(app, trip_id):
            fresh = trip_text._read_trip_state(app, trip_id)
            cur = fresh.get("sending")
            if cur is None:
                return
            if expected_token is not None and cur.get("token") != expected_token:
                return
            fresh["sending"] = None
            trip_text._write_trip_state(app, trip_id, fresh)
    except (trip_text.TripTextError, OSError):
        _log.warning("trip_text_send clear sending failed trip=%s", trip_id)


def _persist_delivery_failure_best_effort(
    app: StudioApplication,
    trip_id: str,
    *,
    expected_token: str | None,
    clear_sending: bool,
    pending_digest: str | None,
    next_retry_at: str | None,
    increment_retry: bool,
    last_error: str | None,
    origin: str,
    identity: dict[str, str] | None,
    restore_withdrawn: bool = False,
) -> tuple[int, str | None]:
    """Update delivery retry/terminal fields without clobbering a concurrent withdraw or newer op."""
    try:
        with trip_text._trip_lock(app, trip_id):
            fresh, existed = trip_text._read_trip_state_with_meta(app, trip_id)
            if fresh.get("withdrawnByUser") is True and origin != "manual":
                if clear_sending and (expected_token is None or (fresh.get("sending") or {}).get("token") == expected_token):
                    fresh["sending"] = None
                fresh["pendingDigest"] = None
                fresh["nextRetryAt"] = None
                if existed:
                    trip_text._write_trip_state(app, trip_id, fresh)
                return 0, None
            cur_sending = fresh.get("sending")
            if expected_token is not None and cur_sending is not None and cur_sending.get("token") != expected_token:
                return int(fresh.get("retryCount") or 0), fresh.get("nextRetryAt")
            if not existed and "selectionMode" not in fresh:
                fresh["selectionMode"] = "auto"
            if clear_sending:
                fresh["sending"] = None
            fresh["origin"] = origin
            fresh["pendingDigest"] = pending_digest
            if restore_withdrawn and clear_sending:
                fresh["withdrawnByUser"] = True
                fresh["retryCount"] = 0
                fresh["nextRetryAt"] = None
            else:
                prev_retries = int(fresh.get("retryCount") or 0)
                new_retries = prev_retries + 1 if increment_retry else prev_retries
                fresh["retryCount"] = new_retries if next_retry_at is not None else 0
                fresh["nextRetryAt"] = next_retry_at
            fresh["lastError"] = last_error
            if identity is not None:
                fresh["deliveryIdentity"] = dict(identity)
            trip_text._write_trip_state(app, trip_id, fresh)
            return fresh["retryCount"], fresh.get("nextRetryAt")
    except (trip_text.TripTextError, OSError):
        _log.warning("trip_text_send failure state write failed trip=%s", trip_id)
        return 0, next_retry_at


def _clear_stale_retry_best_effort(app: StudioApplication, trip_id: str) -> None:
    try:
        with trip_text._trip_lock(app, trip_id):
            fresh, existed = trip_text._read_trip_state_with_meta(app, trip_id)
            if not existed:
                return
            if fresh.get("sending") is not None:
                return
            if (
                fresh.get("pendingDigest") is None
                and fresh.get("nextRetryAt") is None
                and not fresh.get("retryCount")
                and fresh.get("lastError") is None
            ):
                return
            fresh["pendingDigest"] = None
            fresh["nextRetryAt"] = None
            fresh["retryCount"] = 0
            fresh["lastError"] = None
            trip_text._write_trip_state(app, trip_id, fresh)
    except (trip_text.TripTextError, OSError):
        _log.warning("trip_text_send clear retry metadata failed trip=%s", trip_id)


def _commit_send_receipt(
    app: StudioApplication,
    trip_id: str,
    *,
    state_dir: Path,
    receipt: Mapping[str, JsonValue],
    expected_name: str,
    sent_clips_meta: dict[str, dict[str, str]],
    sent_rows_meta: dict[str, str],
    payload_digest: str,
    text_digest: str,
    op_token: str,
    origin: str,
    with_thumb: bool = False,
    thumb_count: int = 0,
    failed_thumb_count: int = 0,
    omitted_thumb_count: int = 0,
    identity: dict[str, str] | None = None,
    respect_withdraw: bool = False,
) -> tuple[bool, JsonRecord | None]:
    """Atomically commit `sent` and clear `sending` when our op_token is still authoritative.

    Returns ``(committed, fresh_state)``. Returns ``(False, None)`` when a withdraw or newer
    operation superseded this send so stale write-back never clobbers a newer withdraw.
    """
    sent_record: dict[str, Any] = {
        "at": receipt["receivedAt"],
        "receipt": dict(receipt),
        "name": expected_name,
        "clips": sent_clips_meta,
        "rows": sent_rows_meta,
        "payloadDigest": payload_digest,
        "textDigest": text_digest,
        "withThumb": bool(with_thumb),
        "thumbCount": int(thumb_count),
        "failedThumbCount": int(failed_thumb_count),
        "omittedThumbCount": int(omitted_thumb_count),
        "origin": origin,
    }
    if identity is not None:
        sent_record["identity"] = dict(identity)

    with trip_text._trip_lock(app, trip_id):
        fresh_state = trip_text._read_trip_state(app, trip_id)
        cur_sending = fresh_state.get("sending")
        if respect_withdraw:
            if (
                is_withdraw_preempted(state_dir, trip_id)
                or fresh_state.get("withdrawnByUser") is True
                or not isinstance(cur_sending, Mapping)
                or cur_sending.get("op") != "send"
                or cur_sending.get("token") != op_token
            ):
                if isinstance(cur_sending, Mapping) and cur_sending.get("token") == op_token:
                    fresh_state["sending"] = None
                    try:
                        trip_text._write_trip_state(app, trip_id, fresh_state)
                    except (trip_text.TripTextError, OSError):
                        pass
                return False, fresh_state

        fresh_state["sent"] = sent_record
        fresh_state["sending"] = None
        fresh_state["sentDigest"] = payload_digest
        fresh_state["pendingDigest"] = None
        fresh_state["nextRetryAt"] = None
        fresh_state["retryCount"] = 0
        fresh_state["lastError"] = None
        fresh_state["origin"] = origin
        if identity is not None:
            fresh_state["deliveryIdentity"] = dict(identity)
        if origin == "manual" and fresh_state.get("withdrawnByUser"):
            fresh_state["withdrawnByUser"] = False
        trip_text._write_trip_state(app, trip_id, fresh_state)
        clear_reconcile_cooldown(state_dir, trip_id)
        return True, fresh_state


def _send_via_port(
    app: StudioApplication,
    trip_id: str,
    cli_payload: Mapping[str, JsonValue],
    *,
    port: DeskPort | None = None,
) -> JsonRecord:
    desk = port if port is not None else port_for(app)
    return desk.footage_send(cli_payload)


def link_state(app: StudioApplication) -> dict[str, str]:
    state = port_for(app).footage_state()
    return {"state": state}


def send_trip(app: StudioApplication, trip_id: str, name: str, clips_req: list[JsonRecord]) -> JsonRecord:
    trip_text._trip_state_path(app, trip_id)
    if not isinstance(name, str) or not isinstance(clips_req, list):
        raise trip_text.TripTextError(422, "invalid_parameters", "请检查要传的内容。")

    terms = trip_text._load_terms()
    state_dir = trip_text._state_dir(app)
    running = try_begin_footage_op(state_dir, trip_id, "send")
    if running is not None:
        msg = "正在撤回，等这一次撤完。" if running == "withdraw" else "正在传，等这一次传完。"
        raise trip_text.TripTextError(409, "desk_refused", msg)

    try:
        op_token = uuid.uuid4().hex
        # Phase 1: snapshot, compare, and persist sending marker before invoking external CLI.
        with trip_text._trip_lock(app, trip_id):
            index = trip_text._load_index(app)
            groups = trip_text._group_trips(index)
            group = groups.get(trip_id)
            if group is None:
                raise trip_text.TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")
            state = trip_text._read_trip_state(app, trip_id)
            view, _, _ = trip_text._assemble_trip(group, state, terms, int(index.get("revision") or 0))
            expected_name, expected_clips = _expected_send_shape(view)
            if not expected_clips and not clips_req:
                raise trip_text.TripTextError(422, "nothing_to_send", "先勾要传的文字，再点传到策划台。")
            if not _matches_expected(name, clips_req, expected_name, expected_clips):
                raise trip_text.TripTextError(409, "content_changed", "内容刚变过，看一眼右边再传。")
            cli_payload, sent_clips_meta, sent_rows_meta = _build_cli_payload(
                trip_id, expected_name, view, group, index,
            )
            payload_digest = footage_payload_digest(cli_payload)
            text_digest = footage_text_shape_digest(cli_payload)
            state["sending"] = {
                "op": "send",
                "at": now_iso(),
                "token": op_token,
                "origin": "manual",
                "pendingDigest": payload_digest,
                "textDigest": text_digest,
                "hasThumbs": False,
                "withThumb": False,
                "thumbCount": 0,
                "failedThumbCount": 0,
                "omittedThumbCount": 0,
            }
            try:
                trip_text._write_trip_state(app, trip_id, state)
            except (trip_text.TripTextError, OSError) as exc:
                _log.warning("trip_text_send pre-write sending failed trip=%s", trip_id)
                raise trip_text.TripTextError(503, "trip_text_unreadable", "勾选记录写不进去，先没有传。") from exc

        # Phase 2: transmit via DeskPort (no lock held; never log text or titles).
        try:
            res = _send_via_port(app, trip_id, cli_payload)
        except DeskPortError as exc:
            _log.warning("trip_text_send failed trip=%s code=%s", trip_id, exc.code)
            if _is_definite_failure(exc):
                _clear_sending_best_effort(app, trip_id, expected_token=op_token)
            else:
                clear_reconcile_cooldown(state_dir, trip_id)
            raise _map_desk_error(exc, for_withdraw=False) from exc

        receipt = res["receipt"]

        # Phase 3: persist local sent and clear sending in one atomic write without clobbering concurrent edits.
        try:
            _, fresh_state = _commit_send_receipt(
                app,
                trip_id,
                state_dir=state_dir,
                receipt=receipt,
                expected_name=expected_name,
                sent_clips_meta=sent_clips_meta,
                sent_rows_meta=sent_rows_meta,
                payload_digest=payload_digest,
                text_digest=text_digest,
                op_token=op_token,
                origin="manual",
                with_thumb=False,
                thumb_count=0,
                failed_thumb_count=0,
                omitted_thumb_count=0,
                respect_withdraw=False,
            )
            assert fresh_state is not None
            fresh_index = trip_text._load_index(app)
            fresh_group = trip_text._group_trips(fresh_index).get(trip_id)
            if fresh_group is not None:
                fresh_view, _, _ = trip_text._assemble_trip(
                    fresh_group, fresh_state, terms, int(fresh_index.get("revision") or 0),
                )
                return {"sent": fresh_view["sent"]}
            return {
                "sent": {
                    "rows": len(sent_rows_meta),
                    "clips": len(sent_clips_meta),
                    "at": receipt["receivedAt"],
                    "gone": 0,
                    "labelsChanged": False,
                }
            }
        except (trip_text.TripTextError, OSError) as exc:
            clear_reconcile_cooldown(state_dir, trip_id)
            _log.warning("trip_text_send local record write failed trip=%s", trip_id)
            raise trip_text.TripTextError(
                503,
                "trip_text_unreadable",
                "传上去了，这台电脑没记住，下次打开会自动补上。",
            ) from exc
    finally:
        end_footage_op(state_dir, trip_id)


def deliver_trip(
    app: StudioApplication,
    trip_id: str,
    origin: str = "auto",
    *,
    port: DeskPort | None = None,
) -> JsonRecord:
    """Background delivery entrypoint: defaults -> selection -> thumbnails -> dedup -> re-check -> send.

    Shares locking, `sending` placeholder, DeskPort transmission, reconciliation, and atomic
    state write-back with `send_trip` without altering interactive `send_trip` behavior.
    """
    trip_text._trip_state_path(app, trip_id)
    if not isinstance(origin, str) or origin not in FOOTAGE_DELIVERY_ORIGINS:
        raise trip_text.TripTextError(422, "invalid_parameters", "请检查发送来源。")

    desk = port if port is not None else port_for(app)
    terms = trip_text._load_terms()
    state_dir = trip_text._state_dir(app)
    running = try_begin_footage_op(state_dir, trip_id, "deliver")
    if running is not None:
        if running == "withdraw" and origin != "manual":
            return {
                "status": "skipped",
                "reason": "withdrawn_by_user",
                "tripId": trip_id,
                "origin": origin,
                "sent": False,
            }
        return {
            "status": "busy",
            "reason": "op_in_progress",
            "activeOp": running,
            "tripId": trip_id,
            "origin": origin,
            "sent": False,
        }

    try:
        # Quick local check: never auto-send or backfill a trip explicitly withdrawn by the user.
        initial_state, _ = trip_text._read_trip_state_with_meta(app, trip_id)
        if origin != "manual" and (
            initial_state.get("withdrawnByUser") is True
            or is_withdraw_preempted(state_dir, trip_id)
        ):
            return {
                "status": "skipped",
                "reason": "withdrawn_by_user",
                "tripId": trip_id,
                "origin": origin,
                "sent": False,
            }

        prepared: dict[str, Any] | None = None
        for _attempt in range(FOOTAGE_MAX_PREPARE_ATTEMPTS):
            if origin != "manual" and is_withdraw_preempted(state_dir, trip_id):
                return {
                    "status": "skipped",
                    "reason": "withdrawn_by_user",
                    "tripId": trip_id,
                    "origin": origin,
                    "sent": False,
                }

            # Step 1: read admin footage defaults before sending.
            defaults_res = trip_text_defaults.load_send_defaults(app, port=desk)
            if not defaults_res.get("canSend") or not isinstance(defaults_res.get("defaults"), dict):
                hold_reason = str(defaults_res.get("reason") or "defaults_unavailable")
                return {
                    "status": "blocked",
                    "reason": hold_reason,
                    "upstreamReason": defaults_res.get("upstreamReason"),
                    "message": defaults_res.get("message") or "",
                    "tripId": trip_id,
                    "origin": origin,
                    "sent": False,
                }
            defaults_snapshot = dict(defaults_res["defaults"])
            identity_raw = defaults_res.get("identity")
            identity_snapshot = dict(identity_raw) if isinstance(identity_raw, Mapping) else None

            # Load current index & state, and reconcile any leftover `sending` BEFORE sending again.
            index = trip_text._load_index(app)
            index_rev = int(index.get("revision") or 0)
            groups = trip_text._group_trips(index)
            group = groups.get(trip_id)
            if group is None:
                raise trip_text.TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")

            state, state_existed = trip_text._read_trip_state_with_meta(app, trip_id)
            if origin != "manual" and state.get("withdrawnByUser") is True:
                return {
                    "status": "skipped",
                    "reason": "withdrawn_by_user",
                    "tripId": trip_id,
                    "origin": origin,
                    "sent": False,
                }

            reconciled_any = False
            if state.get("sending") is not None:
                reconciled = reconcile_sent(
                    app,
                    trip_id,
                    group,
                    state["sending"],
                    allow_active_op=True,
                    ignore_cooldown=True,
                    port=desk,
                )
                if not reconciled:
                    prev_retries = int(state.get("retryCount") or 0)
                    next_retry_at = _compute_next_retry_at(prev_retries)
                    retry_count, _ = _persist_delivery_failure_best_effort(
                        app,
                        trip_id,
                        expected_token=state["sending"].get("token"),
                        clear_sending=False,
                        pending_digest=state.get("pendingDigest") or state["sending"].get("pendingDigest"),
                        next_retry_at=next_retry_at,
                        increment_retry=True,
                        last_error="reconcile_failed",
                        origin=origin,
                        identity=identity_snapshot,
                    )
                    return {
                        "status": "retry",
                        "reason": "send_unsure",
                        "tripId": trip_id,
                        "origin": origin,
                        "nextRetryAt": next_retry_at,
                        "retryCount": retry_count,
                        "sent": False,
                    }
                reconciled_any = True
                state, state_existed = trip_text._read_trip_state_with_meta(app, trip_id)
                if origin != "manual" and state.get("withdrawnByUser") is True:
                    return {
                        "status": "skipped",
                        "reason": "withdrawn_by_user",
                        "tripId": trip_id,
                        "origin": origin,
                        "reconciled": True,
                        "sent": False,
                    }

            effective_origin = state.get("origin") if origin == "retry" and state.get("origin") in ("auto", "backfill") else origin
            if effective_origin == "auto" and not defaults_snapshot.get("autoSend"):
                return {
                    "status": "skipped",
                    "reason": "auto_send_disabled",
                    "tripId": trip_id,
                    "origin": origin,
                    "reconciled": reconciled_any,
                    "sent": False,
                }

            # Step 2: select rows with admin skipWords merged.
            view, _, _ = trip_text._assemble_trip(group, state, terms, index_rev)
            selection = trip_text._select_from_view(
                view,
                group,
                state,
                terms,
                state_existed=state_existed,
                extra_skip_words=defaults_snapshot.get("skipWords") or (),
            )
            if not selection["clips"]:
                _clear_stale_retry_best_effort(app, trip_id)
                return {
                    "status": "skipped",
                    "reason": "all_rows_skipped",
                    "tripId": trip_id,
                    "origin": origin,
                    "selectedRows": 0,
                    "skippedRows": selection["counts"]["skippedRows"],
                    "reconciled": reconciled_any,
                    "sent": False,
                }
            sel_sig = _selection_fingerprint(selection)

            # Step 3: assemble text payload first and check whether thumbnail extraction can be skipped.
            cli_payload, sent_clips_meta, sent_rows_meta = _build_cli_payload_from_clips(
                trip_id,
                selection["title"],
                selection["clips"],
                group,
                index,
                only_picked=False,
            )
            current_with_thumb = bool(defaults_snapshot.get("withThumb"))
            text_digest = footage_text_shape_digest(cli_payload)
            prior_meta = _prior_sent_thumb_meta(state, identity=identity_snapshot)
            same_text_and_thumb_setting = (
                prior_meta is not None
                and prior_meta["textDigest"] == text_digest
                and prior_meta["withThumb"] == current_with_thumb
            )
            if same_text_and_thumb_setting and prior_meta["failedThumbCount"] == 0:
                _clear_stale_retry_best_effort(app, trip_id)
                return {
                    "status": "unchanged",
                    "reason": "already_sent",
                    "tripId": trip_id,
                    "origin": effective_origin,
                    "payloadDigest": prior_meta["payloadDigest"],
                    "textDigest": text_digest,
                    "thumbCount": prior_meta["thumbCount"],
                    "failedThumbCount": 0,
                    "omittedThumbCount": prior_meta["omittedThumbCount"],
                    "thumbFailures": [],
                    "reconciled": reconciled_any,
                    "sent": False,
                }

            try:
                thumb_count, omitted_thumb_count, thumb_failures = _attach_thumbnails(
                    app,
                    trip_id,
                    index,
                    cli_payload,
                    selection["clips"],
                    with_thumb=current_with_thumb,
                )
            except trip_text.TripTextError as exc:
                if exc.code == "footage_too_large":
                    _persist_delivery_failure_best_effort(
                        app,
                        trip_id,
                        expected_token=None,
                        clear_sending=False,
                        pending_digest=None,
                        next_retry_at=None,
                        increment_retry=False,
                        last_error="footage_too_large",
                        origin=effective_origin,
                        identity=identity_snapshot,
                    )
                    return {
                        "status": "blocked",
                        "reason": "footage_too_large",
                        "message": exc.message,
                        "tripId": trip_id,
                        "origin": effective_origin,
                        "sent": False,
                    }
                raise

            failed_thumb_count = len(thumb_failures)
            if (
                same_text_and_thumb_setting
                and prior_meta is not None
                and prior_meta["failedThumbCount"] > 0
                and thumb_count <= prior_meta["thumbCount"]
            ):
                _clear_stale_retry_best_effort(app, trip_id)
                return {
                    "status": "unchanged",
                    "reason": "thumbs_not_improved",
                    "tripId": trip_id,
                    "origin": effective_origin,
                    "payloadDigest": prior_meta["payloadDigest"],
                    "textDigest": text_digest,
                    "thumbCount": thumb_count,
                    "failedThumbCount": failed_thumb_count,
                    "omittedThumbCount": omitted_thumb_count,
                    "thumbFailures": thumb_failures,
                    "reconciled": reconciled_any,
                    "sent": False,
                }

            # Step 4: compute whole-payload digest (including thumbnails) and deduplicate.
            payload_digest = footage_payload_digest(cli_payload)
            if _already_sent_payload(
                state,
                cli_payload,
                payload_digest,
                has_thumbs=thumb_count > 0,
                identity=identity_snapshot,
            ):
                _clear_stale_retry_best_effort(app, trip_id)
                return {
                    "status": "unchanged",
                    "reason": "already_sent",
                    "tripId": trip_id,
                    "origin": effective_origin,
                    "payloadDigest": payload_digest,
                    "textDigest": text_digest,
                    "thumbCount": thumb_count,
                    "failedThumbCount": failed_thumb_count,
                    "omittedThumbCount": omitted_thumb_count,
                    "thumbFailures": thumb_failures,
                    "reconciled": reconciled_any,
                    "sent": False,
                }

            # Step 5a: re-check admin defaults before sending; re-prepare if changed.
            recheck_defaults = trip_text_defaults.load_send_defaults(app, port=desk)
            if not recheck_defaults.get("canSend") or not isinstance(recheck_defaults.get("defaults"), dict):
                return {
                    "status": "blocked",
                    "reason": str(recheck_defaults.get("reason") or "defaults_unavailable"),
                    "upstreamReason": recheck_defaults.get("upstreamReason"),
                    "message": recheck_defaults.get("message") or "",
                    "tripId": trip_id,
                    "origin": origin,
                    "sent": False,
                }
            recheck_identity_raw = recheck_defaults.get("identity")
            recheck_identity = dict(recheck_identity_raw) if isinstance(recheck_identity_raw, Mapping) else None
            if effective_origin == "auto" and not recheck_defaults["defaults"].get("autoSend"):
                return {
                    "status": "skipped",
                    "reason": "auto_send_disabled",
                    "tripId": trip_id,
                    "origin": origin,
                    "sent": False,
                }
            if recheck_defaults["defaults"] != defaults_snapshot or recheck_identity != identity_snapshot:
                _log.info("trip_text_send defaults changed before send, re-preparing trip=%s", trip_id)
                continue

            # Step 5b: under trip lock, re-check asset version/selection/withdraw, then persist `sending`.
            op_token = uuid.uuid4().hex
            need_reprepare = False
            with trip_text._trip_lock(app, trip_id):
                fresh_index = trip_text._load_index(app)
                fresh_rev = int(fresh_index.get("revision") or 0)
                fresh_group = trip_text._group_trips(fresh_index).get(trip_id)
                if fresh_group is None:
                    raise trip_text.TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")
                fresh_state, fresh_existed = trip_text._read_trip_state_with_meta(app, trip_id)
                if origin != "manual" and (
                    fresh_state.get("withdrawnByUser") is True
                    or is_withdraw_preempted(state_dir, trip_id)
                ):
                    return {
                        "status": "skipped",
                        "reason": "withdrawn_by_user",
                        "tripId": trip_id,
                        "origin": origin,
                        "sent": False,
                    }
                if fresh_state.get("sending") is not None:
                    if fresh_state["sending"].get("op") == "withdraw" and origin != "manual":
                        return {
                            "status": "skipped",
                            "reason": "withdrawn_by_user",
                            "tripId": trip_id,
                            "origin": origin,
                            "sent": False,
                        }
                    need_reprepare = True
                else:
                    fresh_view, _, _ = trip_text._assemble_trip(fresh_group, fresh_state, terms, fresh_rev)
                    fresh_sel = trip_text._select_from_view(
                        fresh_view,
                        fresh_group,
                        fresh_state,
                        terms,
                        state_existed=fresh_existed,
                        extra_skip_words=defaults_snapshot.get("skipWords") or (),
                    )
                    fresh_prior = _prior_sent_thumb_meta(fresh_state, identity=identity_snapshot)
                    fresh_same_text_thumb = (
                        fresh_prior is not None
                        and fresh_prior["textDigest"] == text_digest
                        and fresh_prior["withThumb"] == current_with_thumb
                    )
                    if fresh_rev != index_rev or _selection_fingerprint(fresh_sel) != sel_sig:
                        _log.info("trip_text_send content changed before send, re-preparing trip=%s", trip_id)
                        need_reprepare = True
                    elif fresh_same_text_thumb and fresh_prior is not None and (
                        fresh_prior["failedThumbCount"] == 0 or thumb_count <= fresh_prior["thumbCount"]
                    ):
                        return {
                            "status": "unchanged",
                            "reason": (
                                "already_sent"
                                if fresh_prior["failedThumbCount"] == 0
                                else "thumbs_not_improved"
                            ),
                            "tripId": trip_id,
                            "origin": effective_origin,
                            "payloadDigest": fresh_prior["payloadDigest"],
                            "textDigest": text_digest,
                            "thumbCount": thumb_count,
                            "failedThumbCount": failed_thumb_count,
                            "omittedThumbCount": omitted_thumb_count,
                            "thumbFailures": thumb_failures,
                            "sent": False,
                        }
                    elif _already_sent_payload(
                        fresh_state,
                        cli_payload,
                        payload_digest,
                        has_thumbs=thumb_count > 0,
                        identity=identity_snapshot,
                    ):
                        return {
                            "status": "unchanged",
                            "reason": "already_sent",
                            "tripId": trip_id,
                            "origin": effective_origin,
                            "payloadDigest": payload_digest,
                            "textDigest": text_digest,
                            "thumbCount": thumb_count,
                            "failedThumbCount": failed_thumb_count,
                            "omittedThumbCount": omitted_thumb_count,
                            "thumbFailures": thumb_failures,
                            "sent": False,
                        }
                    else:
                        if not fresh_existed and "selectionMode" not in fresh_state:
                            fresh_state["selectionMode"] = "auto"
                        was_withdrawn = bool(fresh_state.get("withdrawnByUser") is True)
                        if effective_origin == "manual" and was_withdrawn:
                            fresh_state["withdrawnByUser"] = False
                        sending_marker: dict[str, Any] = {
                            "op": "send",
                            "at": now_iso(),
                            "token": op_token,
                            "origin": effective_origin,
                            "pendingDigest": payload_digest,
                            "textDigest": text_digest,
                            "hasThumbs": thumb_count > 0,
                            "withThumb": current_with_thumb,
                            "thumbCount": thumb_count,
                            "failedThumbCount": failed_thumb_count,
                            "omittedThumbCount": omitted_thumb_count,
                            "indexRevision": fresh_rev,
                        }
                        if identity_snapshot is not None:
                            sending_marker["identity"] = dict(identity_snapshot)
                            fresh_state["deliveryIdentity"] = dict(identity_snapshot)
                        fresh_state["sending"] = sending_marker
                        fresh_state["origin"] = effective_origin
                        fresh_state["pendingDigest"] = payload_digest
                        try:
                            trip_text._write_trip_state(app, trip_id, fresh_state)
                        except (trip_text.TripTextError, OSError):
                            _log.warning("trip_text_send deliver pre-write failed trip=%s", trip_id)
                            return {
                                "status": "retry",
                                "reason": "trip_text_unreadable",
                                "tripId": trip_id,
                                "origin": effective_origin,
                                "nextRetryAt": _compute_next_retry_at(int(fresh_state.get("retryCount") or 0)),
                                "sent": False,
                            }
                        prepared = {
                            "op_token": op_token,
                            "cli_payload": cli_payload,
                            "expected_name": selection["title"],
                            "sent_clips_meta": sent_clips_meta,
                            "sent_rows_meta": sent_rows_meta,
                            "payload_digest": payload_digest,
                            "text_digest": text_digest,
                            "with_thumb": current_with_thumb,
                            "thumb_count": thumb_count,
                            "failed_thumb_count": failed_thumb_count,
                            "omitted_thumb_count": omitted_thumb_count,
                            "thumb_failures": thumb_failures,
                            "identity": identity_snapshot,
                            "effective_origin": effective_origin,
                            "prev_retries": int(fresh_state.get("retryCount") or 0),
                            "was_withdrawn": was_withdrawn,
                        }
            if not need_reprepare:
                break

        if prepared is None:
            next_retry_at = _compute_next_retry_at(0)
            return {
                "status": "retry",
                "reason": "content_changed",
                "tripId": trip_id,
                "origin": origin,
                "nextRetryAt": next_retry_at,
                "sent": False,
            }

        # Phase 2: transmit via DeskPort (shared path with send_trip; no lock held).
        eff_origin = prepared["effective_origin"]
        try:
            res = _send_via_port(app, trip_id, prepared["cli_payload"], port=desk)
        except DeskPortError as exc:
            _log.warning("trip_text_send deliver failed trip=%s code=%s", trip_id, exc.code)
            if _is_uncertain_delivery_error(exc):
                clear_reconcile_cooldown(state_dir, trip_id)
                server_wait = _extract_retry_after_seconds(exc)
                next_retry_at = _compute_next_retry_at(prepared["prev_retries"], server_wait_seconds=server_wait)
                reason = _classify_delivery_retry_reason(exc)
                retry_count, _ = _persist_delivery_failure_best_effort(
                    app,
                    trip_id,
                    expected_token=prepared["op_token"],
                    clear_sending=False,
                    pending_digest=prepared["payload_digest"],
                    next_retry_at=next_retry_at,
                    increment_retry=True,
                    last_error=exc.code or reason,
                    origin=eff_origin,
                    identity=prepared["identity"],
                )
                return {
                    "status": "retry",
                    "reason": reason,
                    "code": exc.code,
                    "tripId": trip_id,
                    "origin": eff_origin,
                    "payloadDigest": prepared["payload_digest"],
                    "nextRetryAt": next_retry_at,
                    "retryCount": retry_count,
                    "sent": False,
                }
            if isinstance(exc, DeskAway):
                server_wait = _extract_retry_after_seconds(exc)
                next_retry_at = _compute_next_retry_at(prepared["prev_retries"], server_wait_seconds=server_wait)
                reason = _classify_delivery_retry_reason(exc)
                retry_count, _ = _persist_delivery_failure_best_effort(
                    app,
                    trip_id,
                    expected_token=prepared["op_token"],
                    clear_sending=True,
                    pending_digest=prepared["payload_digest"],
                    next_retry_at=next_retry_at,
                    increment_retry=True,
                    last_error=exc.code or reason,
                    origin=eff_origin,
                    identity=prepared["identity"],
                    restore_withdrawn=bool(prepared.get("was_withdrawn")),
                )
                return {
                    "status": "retry",
                    "reason": reason,
                    "code": exc.code,
                    "tripId": trip_id,
                    "origin": eff_origin,
                    "payloadDigest": prepared["payload_digest"],
                    "nextRetryAt": next_retry_at,
                    "retryCount": retry_count,
                    "sent": False,
                }
            # Terminal refusal / auth / unsupported / definite failure -> clear sending, do NOT schedule retry.
            blocked_reason = _classify_delivery_blocked_reason(exc)
            _persist_delivery_failure_best_effort(
                app,
                trip_id,
                expected_token=prepared["op_token"],
                clear_sending=True,
                pending_digest=None,
                next_retry_at=None,
                increment_retry=False,
                last_error=exc.code or blocked_reason,
                origin=eff_origin,
                identity=prepared["identity"],
                restore_withdrawn=bool(prepared.get("was_withdrawn")),
            )
            return {
                "status": "blocked",
                "reason": blocked_reason,
                "code": exc.code,
                "message": (exc.say or "").strip(),
                "tripId": trip_id,
                "origin": eff_origin,
                "nextRetryAt": None,
                "sent": False,
            }

        receipt = res["receipt"]

        # Phase 3: commit local sent record (shared with send_trip; never clobber a concurrent withdraw).
        try:
            committed, fresh_after = _commit_send_receipt(
                app,
                trip_id,
                state_dir=state_dir,
                receipt=receipt,
                expected_name=prepared["expected_name"],
                sent_clips_meta=prepared["sent_clips_meta"],
                sent_rows_meta=prepared["sent_rows_meta"],
                payload_digest=prepared["payload_digest"],
                text_digest=prepared["text_digest"],
                op_token=prepared["op_token"],
                origin=eff_origin,
                with_thumb=prepared["with_thumb"],
                thumb_count=prepared["thumb_count"],
                failed_thumb_count=prepared["failed_thumb_count"],
                omitted_thumb_count=prepared["omitted_thumb_count"],
                identity=prepared["identity"],
                respect_withdraw=(eff_origin != "manual"),
            )
        except (trip_text.TripTextError, OSError):
            clear_reconcile_cooldown(state_dir, trip_id)
            _log.warning("trip_text_send deliver local record write failed trip=%s", trip_id)
            next_retry_at = _compute_next_retry_at(prepared["prev_retries"])
            return {
                "status": "retry",
                "reason": "local_write_failed",
                "tripId": trip_id,
                "origin": origin,
                "payloadDigest": prepared["payload_digest"],
                "nextRetryAt": next_retry_at,
                "sent": False,
            }

        if not committed:
            # User withdrew concurrently while send was in flight: withdraw wins.
            if (
                isinstance(fresh_after, Mapping)
                and fresh_after.get("withdrawnByUser") is True
                and not is_withdraw_preempted(state_dir, trip_id)
            ):
                try:
                    desk.footage_withdraw(trip_id)
                except DeskPortError:
                    _log.warning("trip_text_send post-withdraw cleanup failed trip=%s", trip_id)
            return {
                "status": "skipped",
                "reason": "withdrawn_by_user",
                "tripId": trip_id,
                "origin": origin,
                "sent": False,
            }

        return {
            "status": "sent",
            "reason": receipt["result"],
            "tripId": trip_id,
            "origin": eff_origin,
            "payloadDigest": prepared["payload_digest"],
            "textDigest": prepared["text_digest"],
            "receipt": receipt,
            "thumbCount": prepared["thumb_count"],
            "failedThumbCount": prepared["failed_thumb_count"],
            "omittedThumbCount": prepared["omitted_thumb_count"],
            "thumbFailures": prepared["thumb_failures"],
            "sent": True,
        }
    finally:
        end_footage_op(state_dir, trip_id)


def withdraw_trip(app: StudioApplication, trip_id: str) -> JsonRecord:
    trip_text._trip_state_path(app, trip_id)
    state_dir = trip_text._state_dir(app)
    preempted = False
    active, wait_event = request_withdraw_preempt(state_dir, trip_id)
    if active == "deliver" and wait_event is not None:
        preempted = True
        wait_event.wait(timeout=FOOTAGE_SEND_TIMEOUT_SECONDS + _PREEMPT_WAIT_EXTRA_SECONDS)

    running = try_begin_footage_op(state_dir, trip_id, "withdraw")
    if running is not None:
        if preempted:
            clear_withdraw_preempt(state_dir, trip_id)
        msg = "正在传，等这一次传完。" if running in ("send", "deliver") else "正在撤回，等这一次撤完。"
        raise trip_text.TripTextError(409, "desk_refused", msg)

    try:
        op_token = uuid.uuid4().hex
        # Persist sending marker before calling CLI.
        with trip_text._trip_lock(app, trip_id):
            state, existed = trip_text._read_trip_state_with_meta(app, trip_id)
            if not existed and "selectionMode" not in state:
                state["selectionMode"] = "auto"
            state["sending"] = {"op": "withdraw", "at": now_iso(), "token": op_token}
            state["pendingDigest"] = None
            state["nextRetryAt"] = None
            state["retryCount"] = 0
            try:
                trip_text._write_trip_state(app, trip_id, state)
            except (trip_text.TripTextError, OSError) as exc:
                _log.warning("trip_text_withdraw pre-write sending failed trip=%s", trip_id)
                raise trip_text.TripTextError(503, "trip_text_unreadable", "勾选记录写不进去，先没有撤回。") from exc

        try:
            port_for(app).footage_withdraw(trip_id)
        except DeskPortError as exc:
            _log.warning("trip_text_withdraw failed trip=%s code=%s", trip_id, exc.code)
            if _is_definite_failure(exc):
                _clear_sending_best_effort(app, trip_id, expected_token=op_token)
            else:
                clear_reconcile_cooldown(state_dir, trip_id)
            raise _map_desk_error(exc, for_withdraw=True) from exc

        try:
            with trip_text._trip_lock(app, trip_id):
                fresh_state = trip_text._read_trip_state(app, trip_id)
                fresh_state["sent"] = None
                fresh_state["sending"] = None
                fresh_state["sentDigest"] = None
                fresh_state["pendingDigest"] = None
                fresh_state["nextRetryAt"] = None
                fresh_state["retryCount"] = 0
                fresh_state["lastError"] = None
                fresh_state["withdrawnByUser"] = True
                fresh_state["withdrawnAt"] = now_iso()
                trip_text._write_trip_state(app, trip_id, fresh_state)
                clear_reconcile_cooldown(state_dir, trip_id)
        except (trip_text.TripTextError, OSError) as exc:
            clear_reconcile_cooldown(state_dir, trip_id)
            _log.warning("trip_text_withdraw local record clear failed trip=%s", trip_id)
            raise trip_text.TripTextError(
                503,
                "trip_text_unreadable",
                "已经从策划台撤回，这台电脑没记住，下次打开会自动补上。",
            ) from exc

        return {"sent": None}
    finally:
        if preempted:
            clear_withdraw_preempt(state_dir, trip_id)
        end_footage_op(state_dir, trip_id)


def _map_detail_error(exc: DeskPortError) -> trip_text.TripTextError:
    if isinstance(exc, DeskUnsupported):
        return trip_text.TripTextError(409, "desk_unsupported", "当前策划台版本不支持查看已传内容。")
    if isinstance(exc, DeskDenied):
        return trip_text.TripTextError(409, "desk_unlinked", "还没连策划台，先登录后再看。")
    if isinstance(exc, DeskRefused):
        say = (exc.say or "").strip() or "策划台拒绝返回这一趟的已传内容。"
        return trip_text.TripTextError(409, "desk_refused", say)
    if isinstance(exc, DeskAway):
        return trip_text.TripTextError(503, "upstream_unavailable", "策划台连不上，请稍后再试。")
    if isinstance(exc, DeskUnreadable):
        return trip_text.TripTextError(502, "desk_unreadable", "策划台返回的已传内容格式不对，暂时读不懂。")
    return trip_text.TripTextError(502, "desk_failed", "读取已传内容失败，请稍后再试。")


def _local_frame_context(app: StudioApplication) -> tuple[JsonRecord | None, dict[str, Path], list[Path], list[Path]]:
    try:
        index = trip_text._load_index(app)
    except (trip_text.TripTextError, asset_library_index.AssetIndexError, OSError):
        return None, {}, [], []
    roots_by_name, project_roots = inbox_frame._project_workspace_roots(app, asset_id="-")
    fallback_roots: list[Path] = []
    explicit_media = getattr(app, "media_root", None)
    if isinstance(explicit_media, (Path, str)) and str(explicit_media).strip():
        fallback_roots.append(Path(explicit_media).expanduser())
    media_root = local_media_root()
    if isinstance(media_root, Path):
        fallback_roots.append(media_root)
    idx_path = getattr(app, "asset_index_path", None)
    if isinstance(idx_path, Path):
        fallback_roots.append(idx_path.parent)
    else:
        try:
            fallback_roots.append(trip_text._index_path(app).parent)
        except trip_text.TripTextError:
            pass
    return index, roots_by_name, project_roots, fallback_roots


def _line_frame_ms(line: Mapping[str, JsonValue], duration_ms: int | None) -> int | None:
    start_ms = line.get("startMs")
    end_ms = line.get("endMs")
    best_ms = line.get("bestMs")
    chosen: int | None = None
    if line.get("kind") == "visual" and type(best_ms) is int and best_ms >= 0:
        if (type(start_ms) is not int or best_ms >= start_ms) and (type(end_ms) is not int or best_ms <= end_ms):
            chosen = best_ms
    if chosen is None and type(start_ms) is int and start_ms >= 0:
        chosen = start_ms
    if chosen is None:
        return None
    if duration_ms is not None and chosen >= duration_ms:
        return None
    return chosen


def sent_detail(app: StudioApplication, trip_id: str, *, port: DeskPort | None = None) -> JsonRecord:
    """Fetch the actual sent trip content from Planning Desk, pairing local frame URLs only when local media exists."""
    trip_text._trip_state_path(app, trip_id)
    desk = port if port is not None else port_for(app)
    try:
        shown = desk.footage_show(trip_id)
    except DeskPortError as exc:
        _log.warning("trip_text_sent_detail failed trip=%s code=%s", trip_id, exc.code)
        raise _map_detail_error(exc) from exc

    if shown is None:
        return {
            "tripId": trip_id,
            "exists": False,
            "title": "",
            "revision": None,
            "receivedAt": None,
            "clips": [],
        }

    index, roots_by_name, project_roots, fallback_roots = _local_frame_context(app)
    clips_out: list[dict[str, Any]] = []
    for clip in shown["clips"]:
        fp = clip["fingerprint"]
        local_aid: str | None = None
        local_ver: int | None = None
        local_dur: int | None = None
        if index is not None:
            matched = trip_text_open._match_version_by_fingerprint(index, fp)
            if matched is not None:
                asset, ver_num, ver_obj, _ = matched
                media_state = trip_text_open._check_version_media(
                    app,
                    asset,
                    ver_obj,
                    roots_by_name=roots_by_name,
                    project_roots=project_roots,
                    fallback_roots=fallback_roots,
                )
                if media_state == "ready":
                    aid_val = asset.get("assetId") or asset.get("asset_id")
                    if isinstance(aid_val, str) and aid_val:
                        local_aid = aid_val
                        local_ver = ver_num
                        local_dur = trip_text_open._duration_ms_of(asset, ver_obj)

        lines_out: list[dict[str, Any]] = []
        for line in clip["lines"]:
            frame_url: str | None = None
            if local_aid is not None and local_ver is not None:
                frame_ms = _line_frame_ms(line, local_dur)
                if frame_ms is not None:
                    frame_url = trip_text_open._frame_url_at(local_aid, local_ver, frame_ms)
            lines_out.append({
                "lineId": line["lineId"],
                "kind": line.get("kind") or "",
                "startMs": line.get("startMs"),
                "endMs": line.get("endMs"),
                "shot": line.get("shot") or "",
                "text": line.get("text") or "",
                "frame": frame_url,
            })

        clips_out.append({
            "fingerprint": fp,
            "displayName": clip["displayName"],
            "people": clip.get("people") or "",
            "sourcePresent": local_aid is not None,
            "lines": lines_out,
        })

    return {
        "tripId": shown["tripId"],
        "exists": True,
        "title": shown["title"],
        "revision": shown["revision"],
        "receivedAt": shown["receivedAt"],
        "clips": clips_out,
    }


def reconcile_sent(
    app: StudioApplication,
    trip_id: str,
    group: Mapping[str, JsonValue] | None,
    expected_sending: Mapping[str, JsonValue],
    *,
    allow_active_op: bool = False,
    ignore_cooldown: bool = False,
    port: DeskPort | None = None,
) -> bool:
    """Reconcile a persisted `sending` marker against Planning Desk via `footage show` (8s timeout, 60s cooldown)."""
    state_dir = trip_text._state_dir(app)
    if not allow_active_op and active_footage_op(state_dir, trip_id) is not None:
        return False
    if not ignore_cooldown and reconcile_in_cooldown(state_dir, trip_id):
        return False

    desk = port if port is not None else port_for(app)
    try:
        shown = desk.footage_show(trip_id, timeout=FOOTAGE_RECONCILE_TIMEOUT_SECONDS)
    except DeskPortError as exc:
        mark_reconcile_cooldown(state_dir, trip_id)
        _log.warning("trip_text_send reconcile show failed trip=%s code=%s", trip_id, exc.code)
        return False

    shown_digest: str | None = None
    if shown is None:
        sent_record: dict[str, Any] | None = None
    else:
        key_by_fp: dict[str, str] = {}
        for card, row in (group.get("entries") if isinstance(group, Mapping) else None) or []:
            ver = row.get("version")
            sha = _valid_sha64(row.get("sha256") or row.get("source_sha256"))
            if type(ver) is int and sha is not None:
                key_by_fp[sha] = trip_text._clip_key(card["assetId"], ver)

        sent_clips: dict[str, dict[str, str]] = {}
        sent_rows: dict[str, str] = {}
        for clip in shown["clips"]:
            fp = clip["fingerprint"].lower()
            ckey = key_by_fp.get(fp) or f"fp:{fp}"
            sent_clips[ckey] = {
                "fingerprint": fp,
                "sendTitle": clip["displayName"],
                "who": clip.get("people") or "",
            }
            for line in clip["lines"]:
                sent_rows[line["lineId"]] = line["contentDigest"]
        sent_record = {
            "at": shown["receivedAt"],
            "receipt": shown["receipt"],
            "name": shown["title"],
            "clips": sent_clips,
            "rows": sent_rows,
        }
        raw_shown_digest = shown.get("payloadDigest") or (shown.get("receipt") or {}).get("payloadDigest")
        shown_digest = _valid_sha64(raw_shown_digest)
        if shown_digest is None and expected_sending.get("hasThumbs") is False:
            exp_text_dig = expected_sending.get("textDigest")
            exp_pending_dig = _valid_sha64(expected_sending.get("pendingDigest"))
            if (
                isinstance(exp_text_dig, str)
                and exp_pending_dig is not None
                and footage_text_shape_digest(shown) == exp_text_dig
            ):
                shown_digest = exp_pending_dig
        if shown_digest is not None:
            sent_record["payloadDigest"] = shown_digest
            exp_pending_dig = _valid_sha64(expected_sending.get("pendingDigest"))
            if exp_pending_dig is not None and shown_digest == exp_pending_dig:
                if isinstance(expected_sending.get("textDigest"), str):
                    sent_record["textDigest"] = expected_sending["textDigest"]
                if type(expected_sending.get("withThumb")) is bool:
                    sent_record["withThumb"] = expected_sending["withThumb"]
                if type(expected_sending.get("thumbCount")) is int:
                    sent_record["thumbCount"] = expected_sending["thumbCount"]
                if type(expected_sending.get("failedThumbCount")) is int:
                    sent_record["failedThumbCount"] = expected_sending["failedThumbCount"]
                if type(expected_sending.get("omittedThumbCount")) is int:
                    sent_record["omittedThumbCount"] = expected_sending["omittedThumbCount"]
        if expected_sending.get("origin") in FOOTAGE_DELIVERY_ORIGINS:
            sent_record["origin"] = expected_sending["origin"]
        if isinstance(expected_sending.get("identity"), Mapping):
            sent_record["identity"] = dict(expected_sending["identity"])

    try:
        with trip_text._trip_lock(app, trip_id):
            if not allow_active_op and active_footage_op(state_dir, trip_id) is not None:
                return False
            fresh = trip_text._read_trip_state(app, trip_id)
            if fresh.get("sending") != dict(expected_sending):
                return False
            op = expected_sending.get("op")
            if op == "withdraw":
                if shown is None:
                    fresh["sent"] = None
                    fresh["sending"] = None
                    fresh["sentDigest"] = None
                    fresh["pendingDigest"] = None
                    fresh["nextRetryAt"] = None
                    fresh["retryCount"] = 0
                    fresh["lastError"] = None
                    fresh["withdrawnByUser"] = True
                    fresh["withdrawnAt"] = now_iso()
                else:
                    fresh["sent"] = sent_record
                    fresh["sending"] = None
                    if shown_digest is not None:
                        fresh["sentDigest"] = shown_digest
            else:
                if fresh.get("withdrawnByUser") is True and expected_sending.get("origin") != "manual":
                    fresh["sending"] = None
                    fresh["pendingDigest"] = None
                    fresh["nextRetryAt"] = None
                elif shown is None:
                    fresh["sent"] = None
                    fresh["sending"] = None
                    fresh["sentDigest"] = None
                else:
                    fresh["sent"] = sent_record
                    fresh["sending"] = None
                    if shown_digest is not None:
                        fresh["sentDigest"] = shown_digest
                        if fresh.get("pendingDigest") == shown_digest:
                            fresh["pendingDigest"] = None
                            fresh["nextRetryAt"] = None
                            fresh["retryCount"] = 0
                            fresh["lastError"] = None
                    elif fresh.get("sentDigest") is not None:
                        fresh["sentDigest"] = None
            trip_text._write_trip_state(app, trip_id, fresh)
            clear_reconcile_cooldown(state_dir, trip_id)
            return True
    except (trip_text.TripTextError, OSError):
        mark_reconcile_cooldown(state_dir, trip_id)
        _log.warning("trip_text_send reconcile write failed trip=%s", trip_id)
        return False


def show_trip(app: StudioApplication, trip_id: str) -> JsonRecord:
    """Reconcile any leftover `sending` marker when no in-process op is active, then return local trip view."""
    trip_text._trip_state_path(app, trip_id)
    state = trip_text._read_trip_state(app, trip_id)
    if state.get("sending") is not None and active_footage_op(trip_text._state_dir(app), trip_id) is None:
        index = trip_text._load_index(app)
        group = trip_text._group_trips(index).get(trip_id)
        if group is not None:
            reconcile_sent(app, trip_id, group, state["sending"])
    return trip_text.show_trip(app, trip_id)


def _handle(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "trip_text.show":
            return 200, {"ok": True, "data": show_trip(ctx.app, value["tripId"])}
        if op == "trip_text.sent_detail":
            return 200, {"ok": True, "data": sent_detail(ctx.app, value["tripId"])}
        if op == "trip_text.link":
            return 200, {"ok": True, "data": link_state(ctx.app)}
        if op == "trip_text.send":
            data = send_trip(ctx.app, value["tripId"], value["name"], value["clips"])
            return 200, {"ok": True, "data": data}
        return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在。"}}
    except trip_text.TripTextError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "素材或状态目录没有读写权限。"}}
    except (asset_library_index.AssetIndexError, OSError) as exc:
        if isinstance(exc.__cause__, PermissionError):
            return 403, {"ok": False, "error": {"code": "folder_denied", "message": "素材或状态目录没有读写权限。"}}
        return 503, {"ok": False, "error": {"code": "index_unreadable", "message": "素材索引读不到，原片没有动。"}}


def footage_bindings():
    """Yield (spec, handler) pairs for trip_text.{show,sent_detail,link,send}."""
    text = {"type": "string"}
    nonempty = {"type": "string", "minLength": 1}
    version_num = {"type": "integer", "minimum": 1}
    common = {
        "key": {"type": "string", "minLength": 1, "maxLength": 200},
        "revision": {"type": ["integer", "string"]},
    }
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}

    def ok(*names: str) -> JsonRecord:
        return {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {"ok": {"const": True}, "data": {"type": "object", "required": list(names)}},
        }

    err_responses = {code: failure for code in ("400", "403", "404", "409", "422", "502", "503")}
    show_err_responses = {code: failure for code in ("400", "403", "404", "409", "422", "503")}

    yield {
        "op": "trip_text.show",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["tripId"],
            "properties": {**common, "tripId": nonempty},
        },
        "responses": {"200": ok("trip", "name", "clips", "counts", "hidden", "unseen", "revision", "sent"), **show_err_responses},
    }, _handle

    yield {
        "op": "trip_text.sent_detail",
        "authorization": "browser",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["tripId"],
            "properties": {**common, "tripId": nonempty},
        },
        "responses": {"200": ok("tripId", "exists", "title", "clips"), **err_responses},
    }, _handle

    yield {
        "op": "trip_text.link",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": dict(common),
        },
        "responses": {"200": ok("state"), **err_responses},
    }, _handle

    yield {
        "op": "trip_text.send",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["tripId", "name", "clips"],
            "properties": {
                **common,
                "tripId": nonempty,
                "name": text,
                "clips": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["assetId", "version", "sendTitle", "who", "rows"],
                        "properties": {
                            "assetId": nonempty,
                            "version": version_num,
                            "sendTitle": text,
                            "who": text,
                            "rows": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": ["rowId", "digest"],
                                    "properties": {
                                        "rowId": nonempty,
                                        "digest": nonempty,
                                    },
                                },
                            },
                        },
                    },
                },
            },
        },
        "responses": {"200": ok("sent"), **err_responses},
    }, _handle


__all__ = [
    "FOOTAGE_MAX_PAYLOAD_BYTES",
    "FOOTAGE_MAX_THUMBS_PER_TRIP",
    "deliver_trip",
    "footage_bindings",
    "link_state",
    "reconcile_sent",
    "send_trip",
    "sent_detail",
    "show_trip",
    "withdraw_trip",
]

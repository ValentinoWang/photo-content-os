"""Storyboard-ordered roughcut arrangement without music beat snapping."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication


import copy
import math
from pathlib import Path
import re
from typing import Any, Mapping

from scripts.constants import TRIP_TEXT_OPEN_FINGERPRINT_PATTERN
from scripts.intake import asset_library_index, trip_text
from scripts.intake.trip_text_open import (
    _duration_ms_of,
    _match_version_by_fingerprint,
    _media_lookup_roots,
    _resolve_external_root_status,
    _resolve_version_media,
)
from scripts.media import cached_file_sha256
from scripts.runtime_paths import local_media_root
from studio._project_paths import ProjectStoreError
from studio.direct.handoff_contract import has_delivered_record, read_delivered_handoff
from studio.roughcut.store import RoughcutError, digest
from studio.script_sheet.constants import (
    BOARD_DOC,
    DESK_OWN_FOOTAGE_CONFIG_UNREADABLE_MESSAGE,
    DESK_OWN_FOOTAGE_INVALID_MESSAGE,
    DESK_OWN_FOOTAGE_KEYS,
    DESK_OWN_FOOTAGE_MISSING_MESSAGE,
    DESK_OWN_FOOTAGE_OFFLINE_MESSAGE,
    DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE,
    DESK_OWN_FOOTAGE_SUPERSEDED_MESSAGE,
    DESK_OWN_FOOTAGE_UNREGISTERED_MESSAGE,
    DESK_OWN_FOOTAGE_WITHDRAWN_MESSAGE,
)

BOARD_PLAN_SCHEMA_VERSION = "roughcut_board_plan_v1"
EMPTY_BOARD_MESSAGE = "还没有分镜"

_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff"})
_SAFE_MEDIA_ID_RE = re.compile(r"[^A-Za-z0-9_-]+")
_G7_REASON_CODES = frozenset({
    "withdrawn",
    "superseded",
    "out_of_range",
    "offline",
    "archive_config_unreadable",
    "location_unregistered",
    "missing",
    "invalid",
})
_BOARD_SYNC_STATUSES = frozenset({
    "synced",
    "pending",
    "conflict",
    "conflict_pending",
    "skipped",
    "error",
    "needs_confirm",
    "local_cleared",
})
_HANDOFF_READ_ERRORS = (ProjectStoreError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError)

_GAP_ACTIONS: dict[str, str] = {
    "withdrawn": "换一段",
    "superseded": "重选新版",
    "out_of_range": "改起止或重选",
    "offline": "接上硬盘再试",
    "archive_config_unreadable": "检查素材盘设置",
    "location_unregistered": "先在设置里登记这块盘",
    "missing": "找回原片或换一段",
    "invalid": "重新交接",
    "conflict": "去分镜表选一个",
    "unselected": "去分镜表选一段",
}

_FALLBACK_REASONS: dict[str, str] = {
    "withdrawn": DESK_OWN_FOOTAGE_WITHDRAWN_MESSAGE,
    "superseded": DESK_OWN_FOOTAGE_SUPERSEDED_MESSAGE,
    "out_of_range": DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE,
    "offline": DESK_OWN_FOOTAGE_OFFLINE_MESSAGE,
    "archive_config_unreadable": DESK_OWN_FOOTAGE_CONFIG_UNREADABLE_MESSAGE,
    "location_unregistered": DESK_OWN_FOOTAGE_UNREGISTERED_MESSAGE,
    "missing": DESK_OWN_FOOTAGE_MISSING_MESSAGE,
    "invalid": DESK_OWN_FOOTAGE_INVALID_MESSAGE,
    "conflict": "网页和电脑都改了这一镜，请先在分镜表里选一个",
    "unselected": "还没有选素材",
}


def _clean_text(value: JsonValue) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        if text:
            return text
    return None


def _is_int(value: JsonValue) -> bool:
    return type(value) is int


def _valid_span_ms(obj: JsonValue) -> tuple[int, int] | None:
    if not isinstance(obj, Mapping):
        return None
    start_ms = obj.get("startMs")
    end_ms = obj.get("endMs")
    if _is_int(start_ms) and _is_int(end_ms) and start_ms >= 0 and end_ms > start_ms:
        return start_ms, end_ms
    return None


def _storyboard_seconds_ms(row: Mapping[str, JsonValue]) -> int:
    raw = row.get("seconds")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 0
    if not math.isfinite(raw) or raw <= 0:
        return 0
    return int(round(float(raw) * 1000))


def _shot_no(row: Mapping[str, JsonValue], fallback: int) -> int:
    raw = row.get("no")
    if _is_int(raw) and raw >= 1:
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        parsed = int(raw.strip())
        if parsed >= 1:
            return parsed
    return fallback


def _has_unresolved_conflict(row: Mapping[str, JsonValue]) -> bool:
    if row.get("conflict"):
        return True
    if row.get("syncStatus") in ("conflict", "conflict_pending"):
        return True
    return False


def _shot_has_web_selection_or_invalidation(row: Mapping[str, JsonValue]) -> bool:
    if _clean_text(row.get("footageBindingId")) is not None:
        return True
    if _clean_text(row.get("footageInvalidReason")) is not None:
        return True
    if _clean_text(row.get("footageReason")) is not None:
        return True
    if row.get("ownFootage") is not None:
        return True
    if _has_unresolved_conflict(row):
        return True
    if row.get("syncStatus") in _BOARD_SYNC_STATUSES:
        return True
    asset = row.get("asset")
    if isinstance(asset, Mapping) and asset.get("by") == "desk":
        return True
    return False


def _read_board_safe(app: StudioApplication, project_id: str, *, project: JsonRecord | None = None) -> JsonRecord:
    reader = getattr(app, "read_storyboard_shots", None)
    if not callable(reader):
        raise RoughcutError("roughcut_state_unreadable")
    board = reader(project_id, project=project)
    if not isinstance(board, Mapping):
        raise RoughcutError("roughcut_state_unreadable")
    return dict(board)


def detect_board_default(app: StudioApplication, project_id: str, *, project: JsonRecord | None = None) -> bool:
    """Return True if an untouched project should default to board arrangement."""
    proj = project
    if proj is None:
        try:
            proj = app.store.get_project(project_id)
        except ProjectStoreError as exc:
            code = "project_not_found" if exc.code == "project_not_found" else "roughcut_state_unreadable"
            raise RoughcutError(code) from exc
    try:
        delivered = bool(has_delivered_record(app.store, proj["id"], device_id=None))
    except _HANDOFF_READ_ERRORS as exc:
        raise RoughcutError("roughcut_state_unreadable") from exc
    docs = proj.get("documents") if isinstance(proj, Mapping) else None
    if not delivered and (not isinstance(docs, Mapping) or BOARD_DOC not in docs):
        return False
    board = _read_board_safe(app, proj["id"], project=proj)
    shots = board.get("shots") if isinstance(board, Mapping) else None
    if not isinstance(shots, list) or not shots:
        return False
    return any(isinstance(row, Mapping) and _shot_has_web_selection_or_invalidation(row) for row in shots)


def _find_version_object(
    asset_entry: Mapping[str, JsonValue],
    requested_version: int | None,
) -> tuple[int, Mapping[str, JsonValue]] | None:
    versions = asset_entry.get("versions")
    if isinstance(versions, list) and versions:
        if requested_version is not None:
            for idx, ver in enumerate(versions, start=1):
                if not isinstance(ver, Mapping):
                    continue
                vnum = ver.get("version")
                actual = vnum if _is_int(vnum) and vnum >= 1 else idx
                if actual == requested_version:
                    return actual, ver
            return None
        last = versions[-1]
        if isinstance(last, Mapping):
            vnum = last.get("version")
            actual = vnum if _is_int(vnum) and vnum >= 1 else len(versions)
            return actual, last
        return None
    top_v = asset_entry.get("version")
    actual = top_v if _is_int(top_v) and top_v >= 1 else 1
    if requested_version is not None and requested_version != actual:
        return None
    return actual, asset_entry


def _infer_media_kind(asset_entry: Mapping[str, JsonValue], ver_obj: Mapping[str, JsonValue], path: Path) -> str:
    for obj in (ver_obj, asset_entry):
        mtype = str(obj.get("media_type") or obj.get("mediaType") or obj.get("type") or "").strip().lower()
        if mtype in ("image", "photo"):
            return "photo"
        if mtype == "video":
            return "video"
    if path.suffix.lower() in _IMAGE_SUFFIXES:
        return "photo"
    return "video"


def _reason_and_action(code: str, row_note: str | None) -> tuple[str, str]:
    action = _GAP_ACTIONS.get(code, _GAP_ACTIONS["missing"])
    if code in _FALLBACK_REASONS:
        return _FALLBACK_REASONS[code], action
    if row_note:
        return row_note, action
    return _FALLBACK_REASONS["missing"], action


def _gap_duration_ms(row: Mapping[str, JsonValue], *, reason_code: str) -> int:
    selected_span = _valid_span_ms(row.get("selectedSpan"))
    asset_span = _valid_span_ms(row.get("asset"))
    own_span = _valid_span_ms(row.get("ownFootage"))
    span = selected_span or asset_span or own_span
    board_ms = _storyboard_seconds_ms(row)
    if reason_code in ("out_of_range", "invalid"):
        if board_ms > 0:
            return board_ms
        if reason_code == "out_of_range" and span is not None:
            return span[1] - span[0]
        return 0
    if span is not None:
        return span[1] - span[0]
    return board_ms


def _authorized_roots_for_version(
    app: StudioApplication,
    ver_obj: Mapping[str, JsonValue],
    *,
    media_root: Path | None,
    workspace: Path | None,
) -> tuple[list[Path], list[Path]]:
    """Return (all_allowed_roots, external_drive_roots) for one asset version."""
    allowed: list[Path] = []
    external: list[Path] = []
    for base in (media_root, workspace):
        if isinstance(base, Path):
            resolved = base.expanduser().resolve()
            if resolved not in allowed:
                allowed.append(resolved)
    locations = ver_obj.get("locations")
    if isinstance(locations, list):
        for loc in locations:
            if not isinstance(loc, Mapping):
                continue
            loc_id = str(loc.get("locationId") or "local").strip() or "local"
            if loc_id in ("local", "cloud"):
                continue
            ext_status, ext_root = _resolve_external_root_status(app, loc_id)
            if ext_status == "ready" and ext_root is not None:
                resolved_ext = ext_root.expanduser().resolve()
                if resolved_ext not in allowed:
                    allowed.append(resolved_ext)
                if resolved_ext not in external:
                    external.append(resolved_ext)
    return allowed, external


def _media_key(asset_id: str, version: int) -> str:
    cleaned = _SAFE_MEDIA_ID_RE.sub("_", asset_id).strip("_") or "asset"
    return f"{cleaned}_v{version}"


def _read_handoff_identity(app: StudioApplication, project_id: str) -> tuple[str | None, int | None]:
    try:
        delivered = bool(has_delivered_record(app.store, project_id, device_id=None))
    except _HANDOFF_READ_ERRORS as exc:
        raise RoughcutError("roughcut_state_unreadable") from exc
    if not delivered:
        return None, None
    try:
        context = read_delivered_handoff(app.store, project_id, device_id=None)
    except _HANDOFF_READ_ERRORS as exc:
        raise RoughcutError("roughcut_state_unreadable") from exc
    if not isinstance(context, Mapping):
        raise RoughcutError("roughcut_state_unreadable")
    identity = context.get("identity") if isinstance(context.get("identity"), Mapping) else {}
    run_record = context.get("run_record") if isinstance(context.get("run_record"), Mapping) else {}
    job_id = (
        _clean_text(identity.get("jobId"))
        or _clean_text(run_record.get("job_id"))
        or _clean_text(context.get("job_id"))
    )
    descriptor = context.get("descriptor") if isinstance(context.get("descriptor"), Mapping) else {}
    rev = descriptor.get("storyboardRevision")
    handoff_rev = rev if _is_int(rev) and rev >= 1 else None
    return job_id, handoff_rev


def _validate_own_footage_shape(raw: JsonValue) -> str | None:
    """Return None if ownFootage is valid 4-key object, else 'invalid'."""
    if not isinstance(raw, Mapping):
        return "invalid"
    if set(raw.keys()) != DESK_OWN_FOOTAGE_KEYS:
        return "invalid"
    fp = raw.get("fingerprint")
    if not isinstance(fp, str) or not TRIP_TEXT_OPEN_FINGERPRINT_PATTERN.fullmatch(fp):
        return "invalid"
    if _valid_span_ms(raw) is None:
        return "invalid"
    title = raw.get("title")
    if not isinstance(title, str) or not title.strip():
        return "invalid"
    return None


def compile_board_plan(
    *,
    board_version: int,
    handoff_job_id: str | None,
    items: list[JsonRecord],
) -> JsonRecord:
    """Pure, deterministic storyboard timeline compiler using integer millisecond accumulation."""
    ordered = sorted(items, key=lambda item: (int(item["no"]), str(item["shot_id"])))
    cursor_ms = 0
    slots: list[dict[str, Any]] = []
    clips: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []

    for item in ordered:
        no = int(item["no"])
        shot_id = str(item["shot_id"])
        plan_item_ref = item.get("plan_item_ref")
        footage_binding_id = item.get("footage_binding_id")
        title = str(item.get("title") or "")

        if item["status"] == "clip":
            source_start_ms = int(item["source_start_ms"])
            source_end_ms = int(item["source_end_ms"])
            if source_start_ms < 0 or source_end_ms <= source_start_ms:
                raise RoughcutError("shots_invalid")
            duration_ms = source_end_ms - source_start_ms
            timeline_start_ms = cursor_ms
            timeline_end_ms = cursor_ms + duration_ms
            cursor_ms = timeline_end_ms

            start_sec = round(timeline_start_ms / 1000.0, 3)
            end_sec = round(timeline_end_ms / 1000.0, 3)
            dur_sec = round(duration_ms / 1000.0, 3)
            src_start_sec = round(source_start_ms / 1000.0, 3)
            src_end_sec = round(source_end_ms / 1000.0, 3)

            clip_index = len(clips) + 1
            clip_entry = {
                "shot_no": no,
                "shot_id": shot_id,
                "plan_item_ref": plan_item_ref,
                "footage_binding_id": footage_binding_id,
                "media_id": str(item["media_id"]),
                "asset_id": str(item["asset_id"]),
                "asset_version": int(item["asset_version"]),
                "fingerprint": item.get("fingerprint"),
                "kind": str(item["kind"]),
                "label": str(item.get("label") or title),
                "index": clip_index,
                "timeline_start_ms": timeline_start_ms,
                "timeline_end_ms": timeline_end_ms,
                "duration_ms": duration_ms,
                "source_start_ms": source_start_ms,
                "source_end_ms": source_end_ms,
                "start": start_sec,
                "end": end_sec,
                "duration": dur_sec,
                "source_start": src_start_sec,
                "source_end": src_end_sec,
            }
            clips.append(clip_entry)
            slots.append({
                "no": no,
                "shot_id": shot_id,
                "plan_item_ref": plan_item_ref,
                "footage_binding_id": footage_binding_id,
                "status": "clip",
                "title": title,
                "timeline_start_ms": timeline_start_ms,
                "timeline_end_ms": timeline_end_ms,
                "duration_ms": duration_ms,
                "start": start_sec,
                "end": end_sec,
                "duration": dur_sec,
                "media_id": clip_entry["media_id"],
                "asset_id": clip_entry["asset_id"],
                "asset_version": clip_entry["asset_version"],
                "fingerprint": clip_entry["fingerprint"],
                "kind": clip_entry["kind"],
                "label": clip_entry["label"],
                "source_start_ms": source_start_ms,
                "source_end_ms": source_end_ms,
                "source_start": src_start_sec,
                "source_end": src_end_sec,
                "reason_code": None,
                "reason": None,
                "action": None,
            })
        else:
            duration_ms = max(0, int(item["duration_ms"]))
            timeline_start_ms = cursor_ms
            timeline_end_ms = cursor_ms + duration_ms
            cursor_ms = timeline_end_ms

            start_sec = round(timeline_start_ms / 1000.0, 3)
            end_sec = round(timeline_end_ms / 1000.0, 3)
            dur_sec = round(duration_ms / 1000.0, 3)
            reason_code = str(item["reason_code"])
            reason = str(item["reason"])
            action = str(item["action"])

            gap_entry = {
                "shot_no": no,
                "shot_id": shot_id,
                "plan_item_ref": plan_item_ref,
                "footage_binding_id": footage_binding_id,
                "title": title,
                "timeline_start_ms": timeline_start_ms,
                "timeline_end_ms": timeline_end_ms,
                "duration_ms": duration_ms,
                "start": start_sec,
                "end": end_sec,
                "duration": dur_sec,
                "reason_code": reason_code,
                "reason": reason,
                "action": action,
            }
            gaps.append(gap_entry)
            slots.append({
                "no": no,
                "shot_id": shot_id,
                "plan_item_ref": plan_item_ref,
                "footage_binding_id": footage_binding_id,
                "status": "gap",
                "title": title,
                "timeline_start_ms": timeline_start_ms,
                "timeline_end_ms": timeline_end_ms,
                "duration_ms": duration_ms,
                "start": start_sec,
                "end": end_sec,
                "duration": dur_sec,
                "media_id": None,
                "asset_id": None,
                "asset_version": None,
                "fingerprint": None,
                "kind": None,
                "label": None,
                "source_start_ms": None,
                "source_end_ms": None,
                "source_start": None,
                "source_end": None,
                "reason_code": reason_code,
                "reason": reason,
                "action": action,
            })

    shot_count = len(slots)
    clip_count = len(clips)
    gap_count = len(gaps)
    empty = shot_count == 0
    all_missing = shot_count > 0 and clip_count == 0
    return {
        "schema_version": BOARD_PLAN_SCHEMA_VERSION,
        "mode": "board",
        "board_version": max(1, int(board_version)),
        "handoff_job_id": handoff_job_id,
        "empty": empty,
        "all_missing": all_missing,
        "empty_message": EMPTY_BOARD_MESSAGE if empty else None,
        "slots": slots,
        "clips": clips,
        "gaps": gaps,
        "songs": [],
        "metrics": {
            "total_duration_ms": cursor_ms,
            "duration_sec": round(cursor_ms / 1000.0, 3),
            "shot_count": shot_count,
            "clip_count": clip_count,
            "gap_count": gap_count,
            "song_count": 0,
        },
    }


def _make_gap_item(
    *,
    no: int,
    shot_id: str,
    plan_item_ref: str | None,
    footage_binding_id: str | None,
    title: str,
    row: Mapping[str, JsonValue],
    reason_code: str,
) -> JsonRecord:
    row_note = _clean_text(row.get("note"))
    reason, action = _reason_and_action(reason_code, row_note)
    return {
        "no": no,
        "shot_id": shot_id,
        "plan_item_ref": plan_item_ref,
        "footage_binding_id": footage_binding_id,
        "title": title,
        "status": "gap",
        "duration_ms": _gap_duration_ms(row, reason_code=reason_code),
        "reason_code": reason_code,
        "reason": reason,
        "action": action,
    }


def build_board_context(
    app: StudioApplication,
    project_id: str,
    *,
    project: JsonRecord | None = None,
    workspace: Path | None = None,
) -> JsonRecord:
    """Read storyboard once, resolve exact local versions/paths, and compile board plan."""
    board = _read_board_safe(app, project_id, project=project)
    try:
        asset_index = trip_text._load_index(app)
    except trip_text.TripTextError as exc:
        raise RoughcutError("roughcut_state_unreadable") from exc

    handoff_job_id, handoff_revision = _read_handoff_identity(app, project_id)
    if handoff_job_id is None:
        handoff_job_id = _clean_text(board.get("handoffJobId"))
    roots_by_name, project_roots, fallback_roots = _media_lookup_roots(app)
    if workspace is not None:
        resolved_ws = Path(workspace).expanduser().resolve()
        if resolved_ws not in project_roots:
            project_roots = [resolved_ws, *project_roots]
    media_root = local_media_root()

    raw_shots = list(board.get("shots") or [])
    indexed_shots = [
        (_shot_no(row, idx), idx, row)
        for idx, row in enumerate(raw_shots, start=1)
        if isinstance(row, Mapping)
    ]
    indexed_shots.sort(key=lambda pair: (pair[0], pair[1]))

    board_version = board.get("version")
    board_version_int = board_version if _is_int(board_version) and board_version >= 1 else 1

    items: list[dict[str, Any]] = []
    sources_by_media: dict[str, Path] = {}
    source_facts: dict[str, dict[str, Any]] = {}
    allowed_source_roots: list[Path] = []

    for no, _orig_idx, row in indexed_shots:
        shot_id = str(row.get("id") or f"shot-{no}")
        plan_item_ref = _clean_text(row.get("planItemRef"))
        footage_binding_id = _clean_text(row.get("footageBindingId"))
        footage_reason = _clean_text(row.get("footageReason"))
        title = str(row.get("title") or row.get("visual") or "")
        own_footage = row.get("ownFootage")
        asset = row.get("asset") if isinstance(row.get("asset"), Mapping) else None
        asset_missing = bool(row.get("assetMissing")) or bool(asset and asset.get("missing"))

        if _has_unresolved_conflict(row):
            items.append(_make_gap_item(
                no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                footage_binding_id=footage_binding_id, title=title, row=row,
                reason_code="conflict",
            ))
            continue

        if footage_reason in _G7_REASON_CODES:
            items.append(_make_gap_item(
                no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                footage_binding_id=footage_binding_id, title=title, row=row,
                reason_code=footage_reason,
            ))
            continue

        if asset is None and own_footage is not None:
            shape_err = _validate_own_footage_shape(own_footage)
            if shape_err is not None:
                items.append(_make_gap_item(
                    no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                    footage_binding_id=footage_binding_id, title=title, row=row,
                    reason_code="invalid",
                ))
                continue

        if asset_missing or (asset is None and own_footage is None):
            code = "missing" if asset_missing else "unselected"
            items.append(_make_gap_item(
                no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                footage_binding_id=footage_binding_id, title=title, row=row,
                reason_code=code,
            ))
            continue

        # Resolve exact asset version from index (prefer assetId/version, fallback to ownFootage fingerprint).
        asset_entry: Mapping[str, Any] | None = None
        ver_num: int | None = None
        ver_obj: Mapping[str, Any] | None = None

        if asset is not None and _clean_text(asset.get("assetId")):
            aid = str(asset["assetId"]).strip()
            try:
                found_asset = asset_library_index.get_asset(asset_index, aid)
            except (asset_library_index.AssetIndexError, ValueError, TypeError) as exc:
                raise RoughcutError("roughcut_state_unreadable") from exc
            if found_asset is not None:
                req_ver = asset.get("version") if _is_int(asset.get("version")) else None
                matched_ver = _find_version_object(found_asset, req_ver)
                if matched_ver is not None:
                    asset_entry = found_asset
                    ver_num, ver_obj = matched_ver

        if asset_entry is None and isinstance(own_footage, Mapping):
            fp = _clean_text(own_footage.get("fingerprint"))
            if fp and TRIP_TEXT_OPEN_FINGERPRINT_PATTERN.fullmatch(fp):
                matched_fp = _match_version_by_fingerprint(asset_index, fp)
                if matched_fp is not None:
                    asset_entry, ver_num, ver_obj, _ = matched_fp

        if asset_entry is None or ver_obj is None or ver_num is None:
            items.append(_make_gap_item(
                no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                footage_binding_id=footage_binding_id, title=title, row=row,
                reason_code="missing",
            ))
            continue

        expected_fp = _clean_text(
            ver_obj.get("sha256")
            or asset_entry.get("source_sha256")
            or asset_entry.get("sha256")
            or (own_footage.get("fingerprint") if isinstance(own_footage, Mapping) else None)
        )
        expected_sha = expected_fp.lower() if expected_fp else None
        allowed_roots, external_roots = _authorized_roots_for_version(
            app,
            ver_obj,
            media_root=media_root,
            workspace=workspace,
        )

        def _accept_candidate(cand: Path) -> bool:
            try:
                resolved_cand = cand.resolve(strict=True)
            except OSError:
                return False
            if allowed_roots and not any(resolved_cand.is_relative_to(r) for r in allowed_roots):
                return False
            if expected_sha:
                try:
                    if cached_file_sha256(resolved_cand).lower() != expected_sha:
                        return False
                except OSError:
                    return False
            return True

        media_status, media_path = _resolve_version_media(
            app,
            dict(asset_entry),
            dict(ver_obj),
            roots_by_name=roots_by_name,
            project_roots=project_roots,
            fallback_roots=fallback_roots,
            accept=_accept_candidate,
        )
        if media_status != "ready" or media_path is None:
            items.append(_make_gap_item(
                no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                footage_binding_id=footage_binding_id, title=title, row=row,
                reason_code=media_status,
            ))
            continue

        resolved_path = media_path.resolve()
        if allowed_roots and not any(resolved_path.is_relative_to(r) for r in allowed_roots):
            items.append(_make_gap_item(
                no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                footage_binding_id=footage_binding_id, title=title, row=row,
                reason_code="missing",
            ))
            continue

        kind = _infer_media_kind(asset_entry, ver_obj, resolved_path)
        span = _valid_span_ms(asset) or _valid_span_ms(own_footage)
        dur_ms = _duration_ms_of(dict(asset_entry), dict(ver_obj))

        if span is None:
            has_partial_span = (
                (asset is not None and (asset.get("startMs") is not None or asset.get("endMs") is not None))
                or (isinstance(own_footage, Mapping) and (own_footage.get("startMs") is not None or own_footage.get("endMs") is not None))
            )
            if has_partial_span:
                items.append(_make_gap_item(
                    no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                    footage_binding_id=footage_binding_id, title=title, row=row,
                    reason_code="invalid",
                ))
                continue
            if kind == "photo":
                photo_ms = _storyboard_seconds_ms(row) or 2500
                source_start_ms, source_end_ms = 0, photo_ms
            elif dur_ms is not None and dur_ms > 0:
                source_start_ms, source_end_ms = 0, dur_ms
            else:
                items.append(_make_gap_item(
                    no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                    footage_binding_id=footage_binding_id, title=title, row=row,
                    reason_code="invalid",
                ))
                continue
        else:
            source_start_ms, source_end_ms = span
            if kind == "video" and dur_ms is not None and source_end_ms > dur_ms:
                items.append(_make_gap_item(
                    no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                    footage_binding_id=footage_binding_id, title=title, row=row,
                    reason_code="out_of_range",
                ))
                continue

        aid = str(asset_entry.get("asset_id") or asset_entry.get("assetId") or "").strip()
        if not aid:
            raise RoughcutError("roughcut_state_unreadable")
        mkey = _media_key(aid, ver_num)
        if mkey in sources_by_media and sources_by_media[mkey] != resolved_path:
            raise RoughcutError("shots_invalid")
        if mkey not in source_facts:
            try:
                stat = resolved_path.stat()
                file_sha = cached_file_sha256(resolved_path)
            except OSError:
                items.append(_make_gap_item(
                    no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                    footage_binding_id=footage_binding_id, title=title, row=row,
                    reason_code="missing",
                ))
                continue
            if expected_sha and file_sha.lower() != expected_sha:
                items.append(_make_gap_item(
                    no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                    footage_binding_id=footage_binding_id, title=title, row=row,
                    reason_code="missing",
                ))
                continue
            source_facts[mkey] = {
                "path": str(resolved_path),
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "sha256": file_sha,
            }
        elif expected_sha and source_facts[mkey]["sha256"].lower() != expected_sha:
            items.append(_make_gap_item(
                no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                footage_binding_id=footage_binding_id, title=title, row=row,
                reason_code="missing",
            ))
            continue
        sources_by_media[mkey] = resolved_path
        if media_root is not None and not resolved_path.is_relative_to(media_root):
            for ext_root in external_roots:
                if resolved_path.is_relative_to(ext_root) and ext_root not in allowed_source_roots:
                    allowed_source_roots.append(ext_root)

        fingerprint = expected_sha
        label = (
            _clean_text(asset.get("label") if asset is not None else None)
            or _clean_text(own_footage.get("title") if isinstance(own_footage, Mapping) else None)
            or _clean_text(asset_entry.get("title"))
            or title
            or f"第 {no} 镜"
        )
        items.append({
            "no": no,
            "shot_id": shot_id,
            "plan_item_ref": plan_item_ref,
            "footage_binding_id": footage_binding_id,
            "title": title,
            "status": "clip",
            "media_id": mkey,
            "asset_id": aid,
            "asset_version": ver_num,
            "fingerprint": fingerprint.lower() if fingerprint else None,
            "kind": kind,
            "label": label,
            "source_start_ms": source_start_ms,
            "source_end_ms": source_end_ms,
        })

    board_inputs = {
        "board_version": board_version_int,
        "handoff_job_id": handoff_job_id,
        "items": copy.deepcopy(items),
    }
    plan = compile_board_plan(**copy.deepcopy(board_inputs))
    board_digest = digest({
        "mode": "board",
        "handoff_job_id": handoff_job_id,
        "handoff_revision": handoff_revision,
        "board_version": board_version_int,
        "items": items,
        "sources": source_facts,
    })
    return {
        "board_version": board_version_int,
        "handoff_job_id": handoff_job_id,
        "handoff_revision": handoff_revision,
        "plan": plan,
        "board_inputs": board_inputs,
        "sources_by_media": sources_by_media,
        "source_facts": source_facts,
        "allowed_source_roots": allowed_source_roots,
        "board_digest": board_digest,
        "raw_board": board,
    }

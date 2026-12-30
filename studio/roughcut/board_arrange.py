"""Storyboard-ordered roughcut arrangement without music beat snapping."""
from __future__ import annotations

import copy
import math
from pathlib import Path
import re
from typing import Any, Mapping

from scripts.constants import TRIP_TEXT_OPEN_FINGERPRINT_PATTERN
from scripts.intake import asset_library_index, inbox_frame
from scripts.intake.trip_text_open import _duration_ms_of, _match_version_by_fingerprint
from scripts.media import cached_file_sha256
from scripts.runtime_paths import local_media_root
from studio.direct.handoff_contract import has_delivered_record, read_delivered_handoff
from studio.roughcut.store import RoughcutError, digest
from studio.script_sheet.service import ScriptSheetError
from studio.script_tables import storyboard

BOARD_PLAN_SCHEMA_VERSION = "roughcut_board_plan_v1"
EMPTY_BOARD_MESSAGE = "还没有分镜"

_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff"})
_SAFE_MEDIA_ID_RE = re.compile(r"[^A-Za-z0-9_-]+")

_G7_REASON_MAP: dict[str, tuple[str, str]] = {
    "withdrawn": ("这段素材已撤回", "换一段"),
    "superseded": ("这段素材已换新版", "重选新版"),
    "out_of_range": ("这段超出了片长", "改起止或重选"),
    "offline": ("素材盘没插上", "接上硬盘再试"),
    "missing": ("这台电脑上没找到原片", "找回原片或换一段"),
    "invalid": ("策划台选的那段读不懂", "重新交接"),
    "conflict": ("网页和电脑都改了这一镜，请先在分镜表里选一个", "去分镜表选一个"),
    "unselected": ("还没有选素材", "去分镜表选一段"),
}

_DESK_FOOTAGE_NOTES = frozenset({
    storyboard.DESK_OWN_FOOTAGE_MISSING_MESSAGE,
    storyboard.DESK_OWN_FOOTAGE_INVALID_MESSAGE,
    "这段素材已撤回",
    "这段素材已换新版",
    "这段超出了片长",
    "素材盘没插上",
    "这台电脑上没找到原片",
})


def _clean_text(value: Any) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        if text:
            return text
    return None


def _is_int(value: Any) -> bool:
    return type(value) is int


def _valid_span_ms(obj: Any) -> tuple[int, int] | None:
    if not isinstance(obj, Mapping):
        return None
    start_ms = obj.get("startMs")
    end_ms = obj.get("endMs")
    if _is_int(start_ms) and _is_int(end_ms) and start_ms >= 0 and end_ms > start_ms:
        return start_ms, end_ms
    return None


def _storyboard_seconds_ms(row: Mapping[str, Any]) -> int:
    raw = row.get("seconds")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 0
    if not math.isfinite(raw) or raw <= 0:
        return 0
    return int(round(float(raw) * 1000))


def _shot_no(row: Mapping[str, Any], fallback: int) -> int:
    raw = row.get("no")
    if _is_int(raw) and raw >= 1:
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        parsed = int(raw.strip())
        if parsed >= 1:
            return parsed
    return fallback


def _has_unresolved_conflict(row: Mapping[str, Any]) -> bool:
    if row.get("conflict"):
        return True
    if row.get("hasConflict") is True:
        return True
    if row.get("syncStatus") == "conflict":
        return True
    return False


def _shot_has_web_selection_or_invalidation(row: Mapping[str, Any]) -> bool:
    if _clean_text(row.get("footageBindingId")) is not None:
        return True
    if _clean_text(row.get("footageInvalidReason")) is not None:
        return True
    if row.get("ownFootage") is not None:
        return True
    if _has_unresolved_conflict(row):
        return True
    asset = row.get("asset")
    if isinstance(asset, Mapping) and asset.get("by") == "desk":
        return True
    note = _clean_text(row.get("note"))
    if note in _DESK_FOOTAGE_NOTES:
        return True
    return False


def _read_board_safe(app: Any, project_id: str, *, project: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        return storyboard.read_shots(app, project_id, project=project)
    except ScriptSheetError as exc:
        if exc.code == "project_not_found":
            raise RoughcutError("project_not_found") from exc
        raise RoughcutError("roughcut_state_unreadable") from exc


def detect_board_default(app: Any, project_id: str, *, project: dict[str, Any] | None = None) -> bool:
    """Return True if an untouched project should default to board arrangement."""
    proj = project
    if proj is None:
        try:
            proj = app.store.get_project(project_id)
        except Exception:
            return False
    delivered = False
    try:
        delivered = bool(has_delivered_record(app.store, proj["id"], device_id=None))
    except Exception:
        delivered = False
    docs = proj.get("documents") if isinstance(proj, Mapping) else None
    if not delivered and (not isinstance(docs, Mapping) or storyboard.BOARD_DOC not in docs):
        return False
    board = _read_board_safe(app, proj["id"], project=proj)
    shots = board.get("shots") if isinstance(board, Mapping) else None
    if not isinstance(shots, list) or not shots:
        return False
    return any(isinstance(row, Mapping) and _shot_has_web_selection_or_invalidation(row) for row in shots)


def _find_version_object(
    asset_entry: Mapping[str, Any],
    requested_version: int | None,
) -> tuple[int, Mapping[str, Any]] | None:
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


def _locate_version_media(
    app: Any,
    asset: Mapping[str, Any],
    ver_obj: Mapping[str, Any],
    *,
    roots_by_name: dict[str, Path],
    project_roots: list[Path],
    fallback_roots: list[Path],
) -> tuple[str, Path | None]:
    """Return ('ready', path), ('offline', None), or ('missing', None) for one exact asset version."""
    sha256 = str(ver_obj.get("sha256") or asset.get("source_sha256") or asset.get("sha256") or "").strip().lower()
    raw_ver_size = ver_obj.get("size")
    ver_size = raw_ver_size if _is_int(raw_ver_size) and raw_ver_size >= 0 else None
    top_matches = (
        str(asset.get("source_sha256") or "").strip().lower() == sha256
        or str(asset.get("sha256") or "").strip().lower() == sha256
    )

    preferred_roots: list[Path] = []
    for key in (asset.get("source_project"), asset.get("source")):
        if isinstance(key, str) and key in roots_by_name:
            preferred_roots.append(roots_by_name[key])
    local_roots = [*preferred_roots, *project_roots, *fallback_roots]

    orig_candidates: list[tuple[str, str, int | None]] = []
    locations = ver_obj.get("locations")
    if isinstance(locations, list):
        for loc in locations:
            if not isinstance(loc, Mapping) or not isinstance(loc.get("path"), str):
                continue
            loc_id = str(loc.get("locationId") or "local").strip() or "local"
            if loc_id == "cloud":
                continue
            kind = str(loc.get("kind") or "original").strip().lower() or "original"
            if kind == "original":
                orig_candidates.append((loc["path"], loc_id, ver_size))

    if top_matches:
        raw_top_size = asset.get("source_size")
        top_size = raw_top_size if _is_int(raw_top_size) and raw_top_size >= 0 else ver_size
        for field in ("source_relative_path", "icloud_copy"):
            val = asset.get(field)
            if isinstance(val, str) and val:
                orig_candidates.append((val, "local", top_size))

    saw_offline = False
    for rel_raw, loc_id, size_hint in orig_candidates:
        try:
            safe_rel = asset_library_index.validate_relative_path(rel_raw, "asset_location")
        except asset_library_index.AssetIndexError:
            continue
        if loc_id != "local":
            ext_root = inbox_frame._resolve_external_root(app, loc_id)
            if ext_root is None:
                saw_offline = True
                continue
            found = inbox_frame._safe_regular_file(ext_root / safe_rel, [ext_root], expected_size=size_hint)
            if found is not None:
                return "ready", found
        else:
            for root in local_roots:
                found = inbox_frame._safe_regular_file(root / safe_rel, [root], expected_size=size_hint)
                if found is not None:
                    return "ready", found

    return ("offline" if saw_offline else "missing"), None


def _infer_media_kind(asset_entry: Mapping[str, Any], ver_obj: Mapping[str, Any], path: Path) -> str:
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
    default_reason, action = _G7_REASON_MAP.get(code, _G7_REASON_MAP["missing"])
    if row_note and code not in ("unselected",):
        return row_note, action
    return default_reason, action


def _gap_duration_ms(row: Mapping[str, Any], *, reason_code: str) -> int:
    asset_span = _valid_span_ms(row.get("asset"))
    own_span = _valid_span_ms(row.get("ownFootage"))
    span = asset_span or own_span
    board_ms = _storyboard_seconds_ms(row)
    if reason_code == "out_of_range":
        if board_ms > 0:
            return board_ms
        if span is not None:
            return span[1] - span[0]
        return 0
    if span is not None:
        return span[1] - span[0]
    return board_ms


def _media_key(asset_id: str, version: int) -> str:
    cleaned = _SAFE_MEDIA_ID_RE.sub("_", asset_id).strip("_") or "asset"
    return f"{cleaned}_v{version}"


def _prepare_lookup_roots(app: Any, workspace: Path | None) -> tuple[dict[str, Path], list[Path], list[Path]]:
    roots_by_name, project_roots = inbox_frame._project_workspace_roots(app, asset_id="-")
    fallback_roots: list[Path] = []
    if workspace is not None:
        resolved_ws = Path(workspace).expanduser().resolve()
        if resolved_ws not in project_roots:
            project_roots = [resolved_ws, *project_roots]
    media_root = local_media_root()
    if isinstance(media_root, Path):
        fallback_roots.append(media_root)
    idx_path = storyboard._asset_index_path(app)
    if idx_path is not None:
        fallback_roots.append(idx_path.parent)
    return roots_by_name, project_roots, fallback_roots


def _read_handoff_identity(app: Any, project_id: str) -> tuple[str | None, int | None]:
    try:
        if not has_delivered_record(app.store, project_id, device_id=None):
            return None, None
        context = read_delivered_handoff(app.store, project_id, device_id=None)
    except Exception:
        return None, None
    if not isinstance(context, Mapping):
        return None, None
    job_id = _clean_text(context.get("job_id")) or _clean_text((context.get("record") or {}).get("job_id"))
    descriptor = context.get("descriptor") if isinstance(context.get("descriptor"), Mapping) else {}
    rev = descriptor.get("storyboardRevision")
    handoff_rev = rev if _is_int(rev) and rev >= 1 else None
    return job_id, handoff_rev


def _validate_own_footage_shape(raw: Any) -> str | None:
    """Return None if ownFootage is valid 4-key object, else 'invalid'."""
    if not isinstance(raw, Mapping):
        return "invalid"
    if set(raw.keys()) != storyboard.DESK_OWN_FOOTAGE_KEYS:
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
    items: list[dict[str, Any]],
) -> dict[str, Any]:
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
    row: Mapping[str, Any],
    reason_code: str,
) -> dict[str, Any]:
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
    app: Any,
    project_id: str,
    *,
    project: dict[str, Any] | None = None,
    workspace: Path | None = None,
) -> dict[str, Any]:
    """Read storyboard once, resolve exact local versions/paths, and compile board plan."""
    board = _read_board_safe(app, project_id, project=project)
    try:
        asset_index = storyboard._load_asset_index(app)
    except ScriptSheetError as exc:
        raise RoughcutError("roughcut_state_unreadable") from exc

    handoff_job_id, handoff_revision = _read_handoff_identity(app, project_id)
    roots_by_name, project_roots, fallback_roots = _prepare_lookup_roots(app, workspace)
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

    for no, _orig_idx, row in indexed_shots:
        shot_id = str(row.get("id") or f"shot-{no}")
        plan_item_ref = _clean_text(row.get("planItemRef"))
        footage_binding_id = _clean_text(row.get("footageBindingId"))
        invalid_reason = _clean_text(row.get("footageInvalidReason"))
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

        if invalid_reason in ("withdrawn", "superseded", "out_of_range"):
            items.append(_make_gap_item(
                no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                footage_binding_id=footage_binding_id, title=title, row=row,
                reason_code=invalid_reason,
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
            row_note = _clean_text(row.get("note"))
            if row_note == storyboard.DESK_OWN_FOOTAGE_INVALID_MESSAGE:
                code = "invalid"
            elif row_note == "素材盘没插上":
                code = "offline"
            elif row_note == "这段超出了片长":
                code = "out_of_range"
            elif row_note == "这段素材已撤回":
                code = "withdrawn"
            elif row_note == "这段素材已换新版":
                code = "superseded"
            elif asset_missing or row_note in (storyboard.DESK_OWN_FOOTAGE_MISSING_MESSAGE, "这台电脑上没找到原片"):
                code = "missing"
            else:
                code = "unselected"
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

        if asset_index is None:
            items.append(_make_gap_item(
                no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                footage_binding_id=footage_binding_id, title=title, row=row,
                reason_code="missing",
            ))
            continue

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

        media_status, media_path = _locate_version_media(
            app,
            asset_entry,
            ver_obj,
            roots_by_name=roots_by_name,
            project_roots=project_roots,
            fallback_roots=fallback_roots,
        )
        if media_status != "ready" or media_path is None:
            items.append(_make_gap_item(
                no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                footage_binding_id=footage_binding_id, title=title, row=row,
                reason_code=media_status,
            ))
            continue

        if media_root is not None and not media_path.resolve().is_relative_to(media_root):
            items.append(_make_gap_item(
                no=no, shot_id=shot_id, plan_item_ref=plan_item_ref,
                footage_binding_id=footage_binding_id, title=title, row=row,
                reason_code="missing",
            ))
            continue

        kind = _infer_media_kind(asset_entry, ver_obj, media_path)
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
        resolved_path = media_path.resolve()
        if mkey in sources_by_media and sources_by_media[mkey] != resolved_path:
            raise RoughcutError("shots_invalid")
        sources_by_media[mkey] = resolved_path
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
                sources_by_media.pop(mkey, None)
                continue
            source_facts[mkey] = {
                "path": str(resolved_path),
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "sha256": file_sha,
            }

        fingerprint = _clean_text(
            ver_obj.get("sha256")
            or asset_entry.get("source_sha256")
            or asset_entry.get("sha256")
            or (own_footage.get("fingerprint") if isinstance(own_footage, Mapping) else None)
        )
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
        "board_digest": board_digest,
        "raw_board": board,
    }

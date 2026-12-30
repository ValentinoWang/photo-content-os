"""Storyboard table read/write, segment linking, due detection, and upstream overlay."""
from __future__ import annotations

from contextlib import contextmanager
import copy
import hashlib
import json
import logging
import math
from pathlib import Path
from typing import Any

from scripts.atomic_write import write_json_atomic
from scripts.constants import TRIP_TEXT_OPEN_FINGERPRINT_PATTERN
from scripts.intake.asset_library_index import (
    INDEX_NAME as ASSET_LIBRARY_INDEX_NAME,
    AssetIndexError,
    get_asset,
    load_index,
)
from scripts.intake.trip_text_open import (
    _duration_ms_of,
    _match_version_by_fingerprint,
)
from studio._project_paths import ProjectStoreError
from studio.constants import ASSET_LIBRARY_DIRNAME, PROJECT_STORE_SAFE_ID
from studio.project_store import _lock_file, _thread_lock, _unlock_file
from studio.direct.handoff_contract import (
    handoff_projection,
    has_delivered_record,
    read_delivered_handoff,
)
from studio.script_sheet import service
from studio.script_sheet.constants import SCRIPT_DOC
from studio.script_sheet.segments import estimate_seconds, runs, split_blocks
from studio.script_sheet.service import ScriptSheetError

BOARD_DOC = "storyboard"
OVERLAY_DIRNAME = "script-boards"
OVERLAY_SCHEMA = "script_board_overlay_v1"

FIELD_PREFIXES: tuple[tuple[str, str], ...] = (
    ("seconds", "时长："),
    ("visual", "画面："),
    ("narration", "旁白："),
    ("screenText", "屏幕字："),
    ("sound", "声音："),
)
FIELD_TO_PREFIX = dict(FIELD_PREFIXES)
TEXT_FIELDS = ("title", "visual", "narration", "screenText", "sound", "seconds")
BODY_TEXT_FIELDS = ("seconds", "visual", "narration", "screenText", "sound")
WRITABLE_FIELDS = (*TEXT_FIELDS, "asset", "reshoot")

ASSET_LOST_MESSAGE = "这段素材找不到了"
UNMATCHED_MESSAGE = "还没对上"
DESK_OWN_FOOTAGE_MISSING_MESSAGE = "策划台选的那段，这台电脑上没找到"
DESK_OWN_FOOTAGE_INVALID_MESSAGE = "策划台选的那段读不懂"
DESK_OWN_FOOTAGE_KEYS = frozenset({"fingerprint", "startMs", "endMs", "title"})

logger = logging.getLogger(__name__)


def _text_digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(str(text or "").strip().encode("utf-8")).hexdigest()


def _parse_seconds(raw: str) -> float | None:
    cleaned = str(raw or "").strip()
    if cleaned.endswith("秒"):
        cleaned = cleaned[:-1].strip()
    elif cleaned.lower().endswith("s"):
        cleaned = cleaned[:-1].strip()
    if not cleaned:
        return None
    try:
        value = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return round(value, 1)


def _format_seconds(value: float) -> str:
    return f"{round(float(value), 1):.1f}"


def _sum_seconds(shots: list[dict[str, Any]]) -> float:
    total_ms = sum(round(float(shot.get("seconds") or 0.0) * 1000) for shot in shots)
    return round(total_ms / 1000.0, 1)


def _parse_body(body: str) -> dict[str, Any]:
    raw_lines = str(body or "").splitlines(keepends=True)
    fields: dict[str, Any] = {
        "seconds": 0.0,
        "visual": "",
        "narration": "",
        "screenText": "",
        "sound": "",
    }
    field_line_idx: dict[str, int] = {}
    unread: list[str] = []
    for idx, raw_line in enumerate(raw_lines):
        content = raw_line.rstrip("\r\n")
        if not content.strip():
            continue
        matched = False
        for field, prefix in FIELD_PREFIXES:
            if content.startswith(prefix):
                matched = True
                if field in field_line_idx:
                    unread.append(content)
                    break
                value = content[len(prefix):]
                if field == "seconds":
                    parsed = _parse_seconds(value)
                    if parsed is None:
                        unread.append(content)
                    else:
                        fields["seconds"] = parsed
                        field_line_idx[field] = idx
                else:
                    fields[field] = value.strip()
                    field_line_idx[field] = idx
                break
        if not matched:
            unread.append(content)
    return {
        "fields": fields,
        "raw_lines": raw_lines,
        "field_line_idx": field_line_idx,
        "unread": unread,
    }


def _replace_body_fields(body: str, updates: dict[str, Any]) -> str:
    parsed = _parse_body(body)
    raw_lines: list[str] = list(parsed["raw_lines"])
    field_line_idx: dict[str, int] = dict(parsed["field_line_idx"])
    fields: dict[str, Any] = dict(parsed["fields"])
    eol = "\r\n" if any(line.endswith("\r\n") for line in raw_lines) else "\n"

    for field, value in updates.items():
        if field not in BODY_TEXT_FIELDS:
            continue
        if field == "seconds":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ScriptSheetError(422, "invalid_parameters", "时长必须是非负数字。")
            norm_sec = round(float(value), 1)
            if field in field_line_idx and norm_sec == round(float(fields["seconds"]), 1):
                continue
            new_content = f"时长：{_format_seconds(norm_sec)}"
        else:
            if not isinstance(value, str):
                raise ScriptSheetError(422, "invalid_parameters", "分镜文字必须是字符串。")
            if "\n" in value or "\r" in value:
                raise ScriptSheetError(422, "invalid_parameters", "分镜每一项只能写一行。")
            norm_text = value.strip()
            if field in field_line_idx and norm_text == fields[field]:
                continue
            new_content = f"{FIELD_TO_PREFIX[field]}{norm_text}"

        if field in field_line_idx:
            idx = field_line_idx[field]
            old_line = raw_lines[idx]
            line_eol = old_line[len(old_line.rstrip("\r\n")):]
            raw_lines[idx] = f"{new_content}{line_eol}"
        else:
            if raw_lines and not raw_lines[-1].endswith(("\n", "\r")):
                raw_lines[-1] = raw_lines[-1] + eol
            raw_lines.append(new_content)
            field_line_idx[field] = len(raw_lines) - 1
    return "".join(raw_lines)


def _normalize_asset(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ScriptSheetError(422, "invalid_parameters", "素材信息格式无效。")
    asset_id = str(raw.get("assetId") or "").strip()
    if not asset_id:
        raise ScriptSheetError(422, "invalid_parameters", "素材编号不能为空。")
    version = raw.get("version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ScriptSheetError(422, "invalid_parameters", "素材版本号无效。")
    start_ms = raw.get("startMs")
    end_ms = raw.get("endMs")
    for val in (start_ms, end_ms):
        if val is not None and (isinstance(val, bool) or not isinstance(val, int) or val < 0):
            raise ScriptSheetError(422, "invalid_parameters", "素材起止时间无效。")
    if start_ms is not None and end_ms is not None and end_ms < start_ms:
        raise ScriptSheetError(422, "invalid_parameters", "素材结束时间不能早于开始时间。")
    label_raw = raw.get("label") if raw.get("label") is not None else raw.get("name")
    return {
        "assetId": asset_id,
        "version": version,
        "label": str(label_raw or "").strip(),
        "startMs": start_ms,
        "endMs": end_ms,
    }


def _load_project(app: Any, project_id: str) -> dict[str, Any]:
    try:
        return app.store.get_project(project_id)
    except ProjectStoreError as exc:
        raise service._from_store_error(exc) from exc


def _asset_index_path(app: Any) -> Path | None:
    path = getattr(app, "asset_index_path", None)
    if path is not None:
        return Path(path)
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is not None:
        return Path(state_dir) / ASSET_LIBRARY_DIRNAME / ASSET_LIBRARY_INDEX_NAME
    return None


def _load_asset_index(app: Any) -> dict[str, Any] | None:
    """Return authoritative asset index, None when uninitialized, or raise 503 if unreadable."""
    path = _asset_index_path(app)
    loader = getattr(app, "load_asset_index", None)
    if callable(loader):
        try:
            index = loader()
        except (ProjectStoreError, AssetIndexError, OSError, ValueError, TypeError) as exc:
            raise ScriptSheetError(503, "asset_library_unavailable", "素材索引读不出来，请稍后再试。") from exc
        if not isinstance(index, dict):
            raise ScriptSheetError(503, "asset_library_unavailable", "素材索引读不出来，请稍后再试。")
        if (path is not None and path.is_file()) or int(index.get("revision") or 0) > 0 or index.get("assets"):
            return index
        return None
    if path is None or (not path.exists() and not path.is_symlink()):
        return None
    try:
        return load_index(path)
    except (AssetIndexError, OSError, ValueError, TypeError) as exc:
        raise ScriptSheetError(503, "asset_library_unavailable", "素材索引读不出来，请稍后再试。") from exc


def _resolve_asset(asset_raw: Any, index: dict[str, Any] | None) -> tuple[dict[str, Any] | None, bool, str | None]:
    """Return (public_asset, is_lost, note)."""
    if asset_raw is None:
        return None, False, None
    try:
        asset = _normalize_asset(asset_raw)
    except ScriptSheetError:
        return None, False, None
    if asset is None:
        return None, False, None
    if index is not None:
        try:
            found = get_asset(index, asset["assetId"])
        except (AssetIndexError, ValueError, TypeError) as exc:
            raise ScriptSheetError(503, "asset_library_unavailable", "素材索引读不出来，请稍后再试。") from exc
        if found is None:
            return {**asset, "missing": True, "message": ASSET_LOST_MESSAGE}, True, ASSET_LOST_MESSAGE
        if not asset["label"]:
            asset["label"] = str(found.get("title") or "").strip()
    return asset, False, None


def _resolve_desk_own_footage(
    raw: Any,
    index: dict[str, Any] | None,
    *,
    shot_id: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate and resolve a handoff shot's ownFootage against the local asset index without writes."""
    if not isinstance(raw, dict):
        logger.warning("storyboard.desk_own_footage_invalid shot_id=%s reason=not_object", shot_id)
        return None, DESK_OWN_FOOTAGE_INVALID_MESSAGE
    if raw.keys() != DESK_OWN_FOOTAGE_KEYS:
        logger.warning("storyboard.desk_own_footage_invalid shot_id=%s reason=keys_mismatch", shot_id)
        return None, DESK_OWN_FOOTAGE_INVALID_MESSAGE

    fingerprint = raw["fingerprint"]
    if not isinstance(fingerprint, str) or not TRIP_TEXT_OPEN_FINGERPRINT_PATTERN.fullmatch(fingerprint):
        logger.warning("storyboard.desk_own_footage_invalid shot_id=%s reason=invalid_fingerprint", shot_id)
        return None, DESK_OWN_FOOTAGE_INVALID_MESSAGE

    start_ms = raw["startMs"]
    end_ms = raw["endMs"]
    if type(start_ms) is not int or type(end_ms) is not int or start_ms < 0 or end_ms <= start_ms:
        logger.warning("storyboard.desk_own_footage_invalid shot_id=%s reason=invalid_span", shot_id)
        return None, DESK_OWN_FOOTAGE_INVALID_MESSAGE

    title = raw["title"]
    if not isinstance(title, str) or not title.strip():
        logger.warning("storyboard.desk_own_footage_invalid shot_id=%s reason=invalid_title", shot_id)
        return None, DESK_OWN_FOOTAGE_INVALID_MESSAGE

    if index is None:
        return None, DESK_OWN_FOOTAGE_MISSING_MESSAGE

    matched = _match_version_by_fingerprint(index, fingerprint)
    if matched is None:
        return None, DESK_OWN_FOOTAGE_MISSING_MESSAGE

    asset_entry, ver_num, ver_obj, _ = matched
    aid = str(asset_entry.get("assetId") or asset_entry.get("asset_id") or "").strip()
    if not aid:
        raise ScriptSheetError(503, "asset_library_unavailable", "素材索引读不出来，请稍后再试。")

    dur_ms = _duration_ms_of(asset_entry, ver_obj)
    if dur_ms is not None and end_ms > dur_ms:
        logger.warning("storyboard.desk_own_footage_invalid shot_id=%s reason=exceeds_duration", shot_id)
        return None, DESK_OWN_FOOTAGE_INVALID_MESSAGE

    return (
        {
            "assetId": aid,
            "version": ver_num,
            "label": title.strip(),
            "startMs": start_ms,
            "endMs": end_ms,
            "by": "desk",
        },
        None,
    )


def _overlay_path(app: Any, project_id: str) -> Path:
    if not isinstance(project_id, str) or not PROJECT_STORE_SAFE_ID.fullmatch(project_id):
        raise ScriptSheetError(422, "project_id_invalid", "项目编号无效。")
    boards_dir = (Path(app.store.state_dir) / OVERLAY_DIRNAME).resolve()
    target = (boards_dir / f"{project_id}.json").resolve()
    if not target.is_relative_to(boards_dir):
        raise ScriptSheetError(422, "project_id_invalid", "项目编号无效。")
    return target


@contextmanager
def overlay_lock(path: Path):
    """Hold thread and cross-process exclusive lock for an overlay JSON file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    with _thread_lock(lock_path), lock_path.open("a+b") as handle:
        _lock_file(handle)
        try:
            yield
        finally:
            _unlock_file(handle)


def _read_overlay(app: Any, project_id: str) -> dict[str, Any] | None:
    path = _overlay_path(app, project_id)
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file():
        raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。") from exc
    if not isinstance(data, dict) or not isinstance(data.get("shots"), dict):
        raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。")
    return data


def _write_overlay(app: Any, project_id: str, data: dict[str, Any]) -> None:
    path = _overlay_path(app, project_id)
    write_json_atomic(path, data, fsync=True, cleanup="always")


def _upstream_handoff(app: Any, project_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Return (context, projection) for delivered projects, None for local, or raise 503 if broken."""
    try:
        delivered = bool(has_delivered_record(app.store, project_id, device_id=None))
    except (ProjectStoreError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
        raise ScriptSheetError(503, "handoff_unreadable", "交稿记录没读到，请稍后再试。") from exc
    if not delivered:
        return None
    context = read_delivered_handoff(app.store, project_id, device_id=None)
    if context is None:
        raise ScriptSheetError(503, "handoff_unreadable", "交稿内容坏了或读不出来，请稍后再试。")
    projection = handoff_projection(context)
    if projection is None:
        raise ScriptSheetError(503, "handoff_unreadable", "交稿内容坏了或读不出来，请稍后再试。")
    return context, projection


def _read_script_segments(
    app: Any,
    project: dict[str, Any],
    *,
    is_upstream: bool,
    script_sheet: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    if isinstance(script_sheet, dict) and isinstance(script_sheet.get("script"), dict):
        segs = script_sheet["script"].get("segments")
        if isinstance(segs, list):
            return segs, int(script_sheet.get("version") or project["documents"][SCRIPT_DOC]["version"])
    if is_upstream:
        from importlib import import_module

        desk_sheet = import_module("studio.script_sheet.desk_sheet")
        source = desk_sheet.open_source(app, project["id"])
        if source is not None:
            data = source.read(page="script")
            script_part = data.get("script") if isinstance(data, dict) else None
            segs = script_part.get("segments") if isinstance(script_part, dict) else None
            if isinstance(segs, list):
                return segs, int(data.get("version") or 1)
    doc = project["documents"][SCRIPT_DOC]
    return split_blocks(doc["blocks"]), int(doc["version"])


def _compute_segment_state(
    *,
    narration: str,
    link: dict[str, Any] | None,
    script_segments: list[dict[str, Any]],
) -> tuple[list[str], bool, str | None, str | None, int | None]:
    """Return (segmentIds, due, nextNarration, note, dueFromVersion)."""
    seg_by_id = {str(s["id"]): str(s.get("text") or "").strip() for s in script_segments}
    link_segs = link.get("segments") if isinstance(link, dict) else None
    if isinstance(link_segs, list):
        seg_ids: list[str] = []
        changed = False
        next_parts: list[str] = []
        for entry in link_segs:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                continue
            sid = entry["id"]
            seg_ids.append(sid)
            if sid not in seg_by_id:
                changed = True
            else:
                current_text = seg_by_id[sid]
                next_parts.append(current_text)
                if _text_digest(current_text) != entry.get("digest"):
                    changed = True
        if changed:
            from_ver = link.get("scriptVersion") if isinstance(link.get("scriptVersion"), int) else None
            return seg_ids, True, "".join(next_parts), None, from_ver
        return seg_ids, False, None, None, None

    norm = str(narration or "").strip()
    if not norm:
        return [], False, None, None, None
    matches = [str(s["id"]) for s in script_segments if str(s.get("text") or "").strip() == norm]
    if len(matches) == 1:
        return matches, False, None, None, None
    return [], False, None, UNMATCHED_MESSAGE, None


def _is_placeholder_block(block: dict[str, Any]) -> bool:
    return not str(block.get("body") or "").strip() and not isinstance(block.get("link"), dict)


def _read_local_board(
    app: Any,
    project: dict[str, Any],
    *,
    script_segments: list[dict[str, Any]],
    script_version: int,
    asset_index: dict[str, Any] | None,
) -> dict[str, Any]:
    doc = project["documents"][BOARD_DOC]
    doc_version = int(doc["version"])
    shots: list[dict[str, Any]] = []
    missing: list[int] = []
    due: list[int] = []
    due_versions: list[int] = []

    no = 0
    for block in doc.get("blocks", []):
        if _is_placeholder_block(block):
            continue
        no += 1
        parsed = _parse_body(block.get("body") or "")
        fields = parsed["fields"]
        link = block.get("link") if isinstance(block.get("link"), dict) else None
        seg_ids, is_due, next_narration, match_note, from_ver = _compute_segment_state(
            narration=fields["narration"],
            link=link,
            script_segments=script_segments,
        )
        asset, asset_lost, asset_note = _resolve_asset(link.get("asset") if link else None, asset_index)
        if asset is None:
            missing.append(no)
        if is_due:
            due.append(no)
            if from_ver is not None:
                due_versions.append(from_ver)
        shot: dict[str, Any] = {
            "no": no,
            "id": str(block["id"]),
            "seconds": fields["seconds"],
            "title": str(block.get("title") or ""),
            "visual": fields["visual"],
            "narration": fields["narration"],
            "segmentIds": seg_ids,
            "nextNarration": next_narration,
            "due": is_due,
            "asset": asset,
            "image": None,
            "reshoot": bool(link.get("reshoot", False)) if link else False,
            "screenText": fields["screenText"],
            "sound": fields["sound"],
            "unread": parsed["unread"],
        }
        if asset_lost:
            shot["assetMissing"] = True
            shot["note"] = asset_note
        elif match_note:
            shot["note"] = match_note
        shots.append(shot)

    follows_script = min(due_versions) if due_versions else script_version
    return {
        "version": doc_version,
        "followsScript": follows_script,
        "seconds": _sum_seconds(shots),
        "missing": missing,
        "due": due,
        "shots": shots,
    }


def _read_upstream_board(
    app: Any,
    project: dict[str, Any],
    context: dict[str, Any],
    projection: dict[str, Any],
    *,
    script_segments: list[dict[str, Any]],
    script_version: int,
    asset_index: dict[str, Any] | None,
) -> dict[str, Any]:
    overlay = _read_overlay(app, project["id"])
    overlay_shots = overlay["shots"] if overlay else {}
    board_version = int(overlay.get("version") or 1) if overlay else int(projection.get("revision") or 1)

    descriptor = context.get("descriptor") if isinstance(context, dict) else None
    descriptor_shots = descriptor.get("shots") if isinstance(descriptor, dict) else None

    shots: list[dict[str, Any]] = []
    missing: list[int] = []
    due: list[int] = []
    due_versions: list[int] = []

    for idx, row in enumerate(projection.get("shots", [])):
        no = idx + 1
        sid = str(row["shotId"])
        raw_row = (
            descriptor_shots[idx]
            if (
                isinstance(descriptor_shots, list)
                and idx < len(descriptor_shots)
                and isinstance(descriptor_shots[idx], dict)
                and isinstance(descriptor_shots[idx].get("shot"), dict)
                and str(descriptor_shots[idx]["shot"].get("shotId") or "") == sid
            )
            else None
        )
        ov = overlay_shots.get(sid) if isinstance(overlay_shots.get(sid), dict) else {}
        base_seconds = round(float(row["endSeconds"]) - float(row["startSeconds"]), 1)
        seconds = round(float(ov["seconds"]), 1) if isinstance(ov.get("seconds"), (int, float)) and not isinstance(ov.get("seconds"), bool) else base_seconds
        narration = str(ov["narration"]) if isinstance(ov.get("narration"), str) else str(row.get("dialogue") or "")
        visual = str(row.get("visual") or "")
        image_obj = row.get("image")
        image_url = image_obj.get("url") if isinstance(image_obj, dict) else None
        link_for_match = {"segments": ov["segments"], "scriptVersion": ov.get("scriptVersion")} if isinstance(ov.get("segments"), list) else None
        seg_ids, is_due, next_narration, match_note, from_ver = _compute_segment_state(
            narration=narration,
            link=link_for_match,
            script_segments=script_segments,
        )
        desk_note: str | None = None
        if "asset" in ov:
            asset, asset_lost, asset_note = _resolve_asset(ov.get("asset"), asset_index)
        elif isinstance(raw_row, dict) and "ownFootage" in raw_row:
            asset, desk_note = _resolve_desk_own_footage(raw_row["ownFootage"], asset_index, shot_id=sid)
            asset_lost, asset_note = False, None
        else:
            asset, asset_lost, asset_note = None, False, None
        if asset is None:
            missing.append(no)
        if is_due:
            due.append(no)
            if from_ver is not None:
                due_versions.append(from_ver)
        shot: dict[str, Any] = {
            "no": no,
            "id": sid,
            "seconds": seconds,
            "title": visual,
            "visual": visual,
            "narration": narration,
            "segmentIds": seg_ids,
            "nextNarration": next_narration,
            "due": is_due,
            "asset": asset,
            "image": image_url,
            "reshoot": bool(ov.get("reshoot", False)),
            "screenText": str(row.get("subtitle") or ""),
            "sound": str(row.get("audio") or ""),
            "unread": [],
        }
        if asset_lost:
            shot["assetMissing"] = True
            shot["note"] = asset_note
        elif desk_note:
            shot["note"] = desk_note
        elif match_note:
            shot["note"] = match_note
        shots.append(shot)

    follows_script = min(due_versions) if due_versions else script_version
    return {
        "version": board_version,
        "followsScript": follows_script,
        "seconds": _sum_seconds(shots),
        "missing": missing,
        "due": due,
        "shots": shots,
    }


def read_shots(
    app: Any,
    project_id: str,
    *,
    project: dict[str, Any] | None = None,
    script_sheet: dict[str, Any] | None = None,
) -> dict[str, Any]:
    proj = project if project is not None else _load_project(app, project_id)
    upstream = _upstream_handoff(app, proj["id"])
    asset_index = _load_asset_index(app)
    script_segments, script_version = _read_script_segments(
        app, proj, is_upstream=upstream is not None, script_sheet=script_sheet,
    )
    if upstream is not None:
        context, projection = upstream
        return _read_upstream_board(
            app, proj, context, projection,
            script_segments=script_segments,
            script_version=script_version,
            asset_index=asset_index,
        )
    return _read_local_board(
        app, proj,
        script_segments=script_segments,
        script_version=script_version,
        asset_index=asset_index,
    )


def _read_shots_with_proposals(
    app: Any,
    project: dict[str, Any],
    *,
    sheet: dict[str, Any] | None = None,
    script_sheet: dict[str, Any] | None = None,
) -> dict[str, Any]:
    board = read_shots(app, project["id"], project=project, script_sheet=script_sheet)
    target = sheet if isinstance(sheet, dict) else {}
    target["board"] = board
    from studio.script_sheet import ai as script_ai

    script_ai.attach_table_proposals(app, project, "board", target)
    return target["board"]


def write_shot(
    app: Any,
    project_id: str,
    shot_id: str,
    change: dict[str, Any],
    *,
    base_version: int,
    actor: str = "user",
) -> dict[str, Any]:
    if not isinstance(change, dict) or not change:
        raise ScriptSheetError(400, "invalid_parameters", "改动内容不能为空。")
    unknown = set(change) - set(WRITABLE_FIELDS)
    if unknown:
        raise ScriptSheetError(400, "invalid_parameters", "分镜里没有这个字段。")
    if isinstance(base_version, bool) or not isinstance(base_version, int) or base_version < 1:
        raise ScriptSheetError(422, "version_invalid", "版本号必须是正整数。")

    proj = _load_project(app, project_id)
    upstream = _upstream_handoff(app, proj["id"])
    if upstream is not None:
        if any(field in change for field in TEXT_FIELDS):
            raise ScriptSheetError(423, "upstream_owned", "文字在策划台改，这里只能换素材或记补拍。")
        context, projection = upstream
        shot_ids = {str(r["shotId"]) for r in projection.get("shots", [])}
        if shot_id not in shot_ids:
            raise ScriptSheetError(404, "shot_not_found", "没找到这一镜。")
        overlay_path = _overlay_path(app, proj["id"])
        with overlay_lock(overlay_path):
            overlay = _read_overlay(app, proj["id"]) or {
                "schema": OVERLAY_SCHEMA,
                "projectId": proj["id"],
                "handoffJobId": context["identity"]["jobId"],
                "version": int(projection.get("revision") or 1),
                "shots": {},
            }
            if int(overlay.get("version") or 1) != base_version:
                raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")
            entry = dict(overlay["shots"].get(shot_id) or {})
            if "asset" in change:
                entry["asset"] = _normalize_asset(change["asset"])
            if "reshoot" in change:
                if not isinstance(change["reshoot"], bool):
                    raise ScriptSheetError(422, "invalid_parameters", "补拍标记必须是布尔值。")
                entry["reshoot"] = change["reshoot"]
            overlay["shots"][shot_id] = entry
            overlay["version"] = base_version + 1
            _write_overlay(app, proj["id"], overlay)
        return _read_shots_with_proposals(app, proj)

    doc = proj["documents"][BOARD_DOC]
    current_version = int(doc["version"])
    if base_version != current_version:
        raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")

    blocks = copy.deepcopy(doc.get("blocks", []))
    target_idx = next((i for i, b in enumerate(blocks) if b["id"] == shot_id), -1)
    if target_idx < 0:
        raise ScriptSheetError(404, "shot_not_found", "没找到这一镜。")
    target = blocks[target_idx]
    original = copy.deepcopy(target)
    if target.get("locked") and any(field in change for field in TEXT_FIELDS):
        raise ScriptSheetError(409, "block_locked", "这一镜已锁住，不能改文字。")

    if "title" in change:
        if not isinstance(change["title"], str):
            raise ScriptSheetError(422, "invalid_parameters", "标题必须是字符串。")
        target["title"] = change["title"].strip()

    body_updates = {k: change[k] for k in BODY_TEXT_FIELDS if k in change}
    if body_updates:
        target["body"] = _replace_body_fields(target.get("body") or "", body_updates)

    if "asset" in change or "reshoot" in change:
        link = copy.deepcopy(target["link"]) if isinstance(target.get("link"), dict) else {}
        if "asset" in change:
            link["asset"] = _normalize_asset(change["asset"])
        if "reshoot" in change:
            if not isinstance(change["reshoot"], bool):
                raise ScriptSheetError(422, "invalid_parameters", "补拍标记必须是布尔值。")
            link["reshoot"] = change["reshoot"]
        target["link"] = link

    if target == original:
        return _read_shots_with_proposals(app, proj)

    try:
        updated = app.store.save_blocks(
            proj["id"], BOARD_DOC, blocks,
            base_version=current_version, actor=actor, reason="storyboard_shot",
        )
    except ProjectStoreError as exc:
        raise service._from_store_error(exc) from exc
    return _read_shots_with_proposals(app, updated)


def follow_script(
    app: Any,
    project_id: str,
    *,
    shot_ids: list[str] | None = None,
    all_shots: bool = False,
    base_version: int,
    actor: str = "user",
) -> dict[str, Any]:
    if isinstance(base_version, bool) or not isinstance(base_version, int) or base_version < 1:
        raise ScriptSheetError(422, "version_invalid", "版本号必须是正整数。")
    if not all_shots and not shot_ids:
        raise ScriptSheetError(400, "invalid_parameters", "请选择要跟着换的镜。")

    proj = _load_project(app, project_id)
    upstream = _upstream_handoff(app, proj["id"])
    script_segments, script_version = _read_script_segments(app, proj, is_upstream=upstream is not None)
    seg_by_id = {str(s["id"]): str(s.get("text") or "").strip() for s in script_segments}

    if upstream is not None:
        if all_shots:
            raise ScriptSheetError(423, "upstream_owned", "策划台交来的分镜不能重排。")
        context, projection = upstream
        known_ids = {str(r["shotId"]) for r in projection.get("shots", [])}
        missing_ids = [sid for sid in (shot_ids or []) if sid not in known_ids]
        if missing_ids:
            raise ScriptSheetError(404, "shot_not_found", "没找到要换的镜。")
        overlay_path = _overlay_path(app, proj["id"])
        with overlay_lock(overlay_path):
            overlay = _read_overlay(app, proj["id"]) or {
                "schema": OVERLAY_SCHEMA,
                "projectId": proj["id"],
                "handoffJobId": context["identity"]["jobId"],
                "version": int(projection.get("revision") or 1),
                "shots": {},
            }
            if int(overlay.get("version") or 1) != base_version:
                raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")
            for sid in shot_ids or []:
                entry = dict(overlay["shots"].get(sid) or {})
                link_segs = entry.get("segments") if isinstance(entry.get("segments"), list) else None
                if link_segs is None:
                    continue
                new_links = []
                parts = []
                for item in link_segs:
                    if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                        continue
                    seg_id = item["id"]
                    if seg_id in seg_by_id:
                        text = seg_by_id[seg_id]
                        parts.append(text)
                        new_links.append({"id": seg_id, "digest": _text_digest(text)})
                next_narration = "".join(parts)
                entry["segments"] = new_links
                entry["narration"] = next_narration
                entry["seconds"] = estimate_seconds([next_narration])
                entry["scriptVersion"] = script_version
                overlay["shots"][sid] = entry
            overlay["version"] = base_version + 1
            _write_overlay(app, proj["id"], overlay)
        return _read_shots_with_proposals(app, proj)

    doc = proj["documents"][BOARD_DOC]
    current_version = int(doc["version"])
    if base_version != current_version:
        raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")

    existing_blocks = copy.deepcopy(doc.get("blocks", []))
    real_blocks = [b for b in existing_blocks if not _is_placeholder_block(b)]

    if all_shots:
        if real_blocks:
            raise ScriptSheetError(409, "shots_already_exist", "已经有分镜了，不能重排覆盖。")
        new_blocks: list[dict[str, Any]] = []
        for idx, seg in enumerate(script_segments, 1):
            text = str(seg.get("text") or "").strip()
            secs = estimate_seconds([text])
            body = "\n".join([
                f"时长：{_format_seconds(secs)}",
                "画面：",
                f"旁白：{text}",
                "屏幕字：",
                "声音：",
            ])
            new_blocks.append({
                "id": f"sh_{idx}",
                "title": "",
                "body": body,
                "locked": False,
                "link": {
                    "segments": [{"id": str(seg["id"]), "digest": _text_digest(text)}],
                    "asset": None,
                    "reshoot": False,
                    "scriptVersion": script_version,
                },
            })
        try:
            updated = app.store.save_blocks(
                proj["id"], BOARD_DOC, new_blocks,
                base_version=current_version, actor=actor, reason="storyboard_follow_all",
            )
        except ProjectStoreError as exc:
            raise service._from_store_error(exc) from exc
        return _read_shots_with_proposals(app, updated)

    target_set = set(shot_ids or [])
    by_id = {b["id"]: b for b in existing_blocks}
    missing_ids = [sid for sid in (shot_ids or []) if sid not in by_id]
    if missing_ids:
        raise ScriptSheetError(404, "shot_not_found", "没找到要换的镜。")

    for block in existing_blocks:
        if block["id"] not in target_set:
            continue
        if block.get("locked"):
            raise ScriptSheetError(409, "block_locked", "这一镜已锁住，不能改旁白。")
        link = copy.deepcopy(block["link"]) if isinstance(block.get("link"), dict) else {}
        link_segs = link.get("segments") if isinstance(link.get("segments"), list) else None
        if link_segs is None:
            continue
        new_links = []
        parts = []
        for item in link_segs:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            seg_id = item["id"]
            if seg_id in seg_by_id:
                text = seg_by_id[seg_id]
                parts.append(text)
                new_links.append({"id": seg_id, "digest": _text_digest(text)})
        next_narration = "".join(parts)
        block["body"] = _replace_body_fields(
            block.get("body") or "",
            {"narration": next_narration, "seconds": estimate_seconds([next_narration])},
        )
        link["segments"] = new_links
        link["scriptVersion"] = script_version
        block["link"] = link

    try:
        updated = app.store.save_blocks(
            proj["id"], BOARD_DOC, existing_blocks,
            base_version=current_version, actor=actor, reason="storyboard_follow",
        )
    except ProjectStoreError as exc:
        raise service._from_store_error(exc) from exc
    return _read_shots_with_proposals(app, updated)


def add_part(app: Any, project: dict[str, Any], page: str, sheet: dict[str, Any]) -> dict[str, Any]:
    if page == "board":
        board = _read_shots_with_proposals(app, project, sheet=sheet, script_sheet=sheet)
    else:
        board = read_shots(app, project["id"], project=project, script_sheet=sheet)
    tabs = sheet.setdefault("tabs", {})
    tabs["board"] = {
        "shots": len(board["shots"]),
        "missing": len(board["missing"]),
        "due": len(board["due"]),
    }
    if board["shots"]:
        plan_tab = tabs.setdefault("plan", {})
        plan_tab["seconds"] = board["seconds"]
    return sheet


def diff_ai_fields(
    base_body: str,
    cur_body: str,
    raw_value: Any,
    *,
    base_title: str = "",
    cur_title: str = "",
) -> dict[str, dict[str, Any]]:
    """Diff an AI storyboard suggestion against base/current using `_parse_body`."""
    base_parsed = _parse_body(base_body)
    cur_parsed = _parse_body(cur_body)
    updates: dict[str, Any] = {}

    if isinstance(raw_value, dict):
        if "title" in raw_value and isinstance(raw_value["title"], str):
            updates["title"] = raw_value["title"].strip()
        for field in BODY_TEXT_FIELDS:
            if field in raw_value:
                updates[field] = raw_value[field]
    elif isinstance(raw_value, str):
        new_parsed = _parse_body(raw_value)
        base_unread = set(base_parsed["unread"])
        extra_unread = [ln for ln in new_parsed["unread"] if ln not in base_unread]
        if not new_parsed["field_line_idx"] and new_parsed["unread"]:
            updates["visual"] = " ".join(ln.strip() for ln in raw_value.splitlines() if ln.strip())
        else:
            for field in BODY_TEXT_FIELDS:
                if field in new_parsed["field_line_idx"]:
                    updates[field] = new_parsed["fields"][field]
            if extra_unread:
                extra_text = " ".join(ln.strip() for ln in extra_unread if ln.strip())
                if extra_text:
                    if updates.get("visual"):
                        updates["visual"] = f"{updates['visual']} {extra_text}"
                    else:
                        updates["visual"] = extra_text
    else:
        return {}

    fields: dict[str, dict[str, Any]] = {}
    for field in TEXT_FIELDS:
        if field not in updates:
            continue
        new_val = updates[field]
        if field == "seconds":
            if isinstance(new_val, bool) or not isinstance(new_val, (int, float)) or not math.isfinite(new_val) or new_val < 0:
                continue
            new_sec = round(float(new_val), 1)
            base_sec = round(float(base_parsed["fields"]["seconds"]), 1)
            cur_sec = round(float(cur_parsed["fields"]["seconds"]), 1)
            if new_sec != base_sec:
                fields["seconds"] = {"was": cur_sec, "text": new_sec}
        elif field == "title":
            norm_new = str(new_val or "").strip()
            norm_base = str(base_title or "").strip()
            norm_cur = str(cur_title or "").strip()
            if norm_new != norm_base:
                fields["title"] = {"was": norm_cur, "text": norm_new, "runs": runs(norm_cur, norm_new)}
        else:
            norm_new = str(new_val or "").strip()
            norm_base = str(base_parsed["fields"][field]).strip()
            norm_cur = str(cur_parsed["fields"][field]).strip()
            if norm_new != norm_base:
                fields[field] = {"was": norm_cur, "text": norm_new, "runs": runs(norm_cur, norm_new)}
    return fields


def ai_blocks(app: Any, project: dict[str, Any]) -> list[dict[str, Any]]:
    upstream = _upstream_handoff(app, project["id"])
    if upstream is not None:
        _, projection = upstream
        return [
            {
                "id": str(row["shotId"]),
                "title": str(row.get("visual") or ""),
                "body": str(row.get("dialogue") or ""),
                "text": str(row.get("dialogue") or ""),
                "locked": True,
            }
            for row in projection.get("shots", [])
        ]
    doc = project["documents"][BOARD_DOC]
    return [
        {
            "id": str(block["id"]),
            "title": str(block.get("title") or ""),
            "body": str(block.get("body") or ""),
            "text": str(block.get("body") or ""),
            "locked": bool(block.get("locked", False)),
        }
        for block in doc.get("blocks", [])
        if not _is_placeholder_block(block)
    ]


def save_ai(
    app: Any,
    project_id: str,
    replacements: dict[str, Any],
    *,
    base_version: int,
    actor: str = "ai",
    reason: str = "ai_selected_blocks",
) -> dict[str, Any]:
    if not isinstance(replacements, dict) or not replacements:
        raise ScriptSheetError(400, "invalid_parameters", "没有要写入的改法。")
    proj = _load_project(app, project_id)
    if _upstream_handoff(app, proj["id"]) is not None:
        raise ScriptSheetError(423, "upstream_owned", "文字在策划台改，不能用 AI 改分镜。")

    doc = proj["documents"][BOARD_DOC]
    current_version = int(doc["version"])
    if base_version != current_version:
        raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")

    blocks = copy.deepcopy(doc.get("blocks", []))
    by_id = {b["id"]: b for b in blocks}
    unknown = [sid for sid in replacements if sid not in by_id]
    if unknown:
        raise ScriptSheetError(404, "shot_not_found", "没找到要改的镜。")

    for sid, value in replacements.items():
        block = by_id[sid]
        if block.get("locked"):
            raise ScriptSheetError(409, "block_locked", "这一镜已锁住，不能改。")
        if isinstance(value, dict):
            if "title" in value and isinstance(value["title"], str):
                block["title"] = value["title"].strip()
            body_updates = {k: value[k] for k in BODY_TEXT_FIELDS if k in value}
            if body_updates:
                block["body"] = _replace_body_fields(block.get("body") or "", body_updates)
        elif isinstance(value, str):
            block["body"] = value.strip()
        else:
            raise ScriptSheetError(422, "invalid_parameters", "AI 改法格式无效。")

    try:
        updated = app.store.save_blocks(
            proj["id"], BOARD_DOC, blocks,
            base_version=current_version, actor=actor, reason=reason,
        )
    except ProjectStoreError as exc:
        raise service._from_store_error(exc) from exc
    return _read_shots_with_proposals(app, updated)


def _handle(ctx, op: str, value: dict):
    from studio.routes.script import _actor, _failure

    app = ctx.app
    project_id = value["projectId"]
    actor = _actor(ctx)
    try:
        if op == "script.shot":
            data = write_shot(
                app, project_id, value["shotId"], value["change"],
                base_version=value["baseVersion"], actor=actor,
            )
        elif op == "script.follow":
            data = follow_script(
                app, project_id,
                shot_ids=value.get("shotIds"),
                all_shots=bool(value.get("all", False)),
                base_version=value["baseVersion"],
                actor=actor,
            )
        else:
            return _failure(404, "route_not_found", "接口不存在")
        return 200, {"ok": True, "data": data}
    except ScriptSheetError as exc:
        return _failure(exc.http_status, exc.code, exc.message)
    except ProjectStoreError as exc:
        mapped = service._from_store_error(exc)
        return _failure(mapped.http_status, mapped.code, mapped.message)


def script_bindings():
    text = {"type": "string"}
    nonempty = {"type": "string", "minLength": 1}
    version = {"type": "integer", "minimum": 1}
    common_props = {"key": text, "revision": {"type": ["integer", "string"]}}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    success = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {"ok": {"const": True}, "data": {"type": "object"}},
    }
    responses = {
        "200": success,
        **{code: failure for code in ("400", "403", "404", "409", "422", "423", "500", "503")},
    }
    asset_schema = {
        "oneOf": [
            {"type": "null"},
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["assetId"],
                "properties": {
                    "assetId": nonempty,
                    "version": {"type": "integer", "minimum": 1},
                    "label": text,
                    "startMs": {"type": ["integer", "null"], "minimum": 0},
                    "endMs": {"type": ["integer", "null"], "minimum": 0},
                },
            },
        ]
    }
    shot_spec = {
        "op": "script.shot",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "shotId", "change", "baseVersion"],
            "properties": {
                "projectId": nonempty,
                "shotId": nonempty,
                "baseVersion": version,
                "change": {
                    "type": "object",
                    "additionalProperties": False,
                    "minProperties": 1,
                    "properties": {
                        "title": text,
                        "visual": text,
                        "narration": text,
                        "screenText": text,
                        "sound": text,
                        "seconds": {"type": "number", "minimum": 0},
                        "asset": asset_schema,
                        "reshoot": {"type": "boolean"},
                    },
                },
                **common_props,
            },
        },
        "responses": responses,
    }
    follow_spec = {
        "op": "script.follow",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "baseVersion"],
            "oneOf": [{"required": ["shotIds"]}, {"required": ["all"]}],
            "properties": {
                "projectId": nonempty,
                "baseVersion": version,
                "shotIds": {"type": "array", "items": nonempty},
                "all": {"type": "boolean"},
                **common_props,
            },
        },
        "responses": responses,
    }
    yield shot_spec, _handle
    yield follow_spec, _handle

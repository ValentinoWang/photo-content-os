"""Edit plan table read/write with storyboard-derived timing and read-only EDL comparison."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication


import copy
import json
import logging
import math
import sys
from pathlib import Path
from typing import Any

from scripts.atomic_write import write_json_atomic
from studio._project_paths import ProjectStoreError
from studio.constants import DEFAULTS, PROJECT_STORE_SAFE_ID
from studio.edl_bridge import EDLBridgeError, read_edl_bridge
from studio.script_sheet import service
from studio.script_sheet.service import ScriptSheetError
from studio.script_tables import storyboard as sb

EDL_DOC = "edl"
FACT_MUSIC_ID = "fact-music"
FACT_SUBTITLE_ID = "fact-subtitle"
FACT_COVER_ID = "fact-cover"
FACT_BLOCK_IDS = (FACT_MUSIC_ID, FACT_SUBTITLE_ID, FACT_COVER_ID)
FACT_NAMES = ("music", "subtitle", "cover")
DEFAULT_LEGACY_IDS = frozenset(block_id for block_id, _ in DEFAULTS.get(EDL_DOC, ()))

EDL_DIFF_THRESHOLD_MS = 100
EDL_UNREADABLE_NOTE = "决策表读不出来"
EDL_OFFLINE_NOTE = "决策表在没插上的硬盘里，这次没对"
CHECKS_FALLBACK_TEXT = "出片时自动查"
OVERLAY_DIRNAME = "script-plans"
OVERLAY_SCHEMA = "script_plan_overlay_v1"

logger = logging.getLogger(__name__)


def _to_ms(value: float | int | None) -> int:
    if value is None or isinstance(value, bool):
        return 0
    num = float(value)
    if not math.isfinite(num) or num < 0:
        return 0
    return round(num * 1000)


def _ms_to_seconds(ms: int) -> float:
    return round(ms / 1000.0, 1)


def _ms_to_start(ms: int) -> int | float:
    return 0 if ms == 0 else _ms_to_seconds(ms)


def _format_seconds(value: float) -> str:
    return f"{round(float(value), 1):.1f}"


def _load_project(app: StudioApplication, project_id: str) -> JsonRecord:
    try:
        return app.store.get_project(project_id)
    except ProjectStoreError as exc:
        raise service._from_store_error(exc) from exc


def _overlay_path(app: StudioApplication, project_id: str) -> Path:
    if not isinstance(project_id, str) or not PROJECT_STORE_SAFE_ID.fullmatch(project_id):
        raise ScriptSheetError(422, "project_id_invalid", "项目编号无效。")
    plans_dir = (Path(app.store.state_dir) / OVERLAY_DIRNAME).resolve()
    target = (plans_dir / f"{project_id}.json").resolve()
    if not target.is_relative_to(plans_dir):
        raise ScriptSheetError(422, "project_id_invalid", "项目编号无效。")
    return target


def _read_overlay(app: StudioApplication, project_id: str) -> JsonRecord | None:
    path = _overlay_path(app, project_id)
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file():
        raise ScriptSheetError(503, "plan_overlay_unreadable", "剪辑方案记录读不出来，请稍后再试。")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise ScriptSheetError(503, "plan_overlay_unreadable", "剪辑方案记录读不出来，请稍后再试。") from exc
    if not isinstance(data, dict) or not isinstance(data.get("facts"), dict):
        raise ScriptSheetError(503, "plan_overlay_unreadable", "剪辑方案记录读不出来，请稍后再试。")
    return data


def _write_overlay(app: StudioApplication, project_id: str, data: JsonRecord) -> None:
    path = _overlay_path(app, project_id)
    write_json_atomic(path, data, fsync=True, cleanup="always")


def _load_output_checks_spec() -> tuple[tuple[str, ...], dict[str, str]]:
    from studio.roughcut.constants import FILM_CHECK_ORDER, FILM_CHECK_TITLES

    if not isinstance(FILM_CHECK_ORDER, (list, tuple)) or not FILM_CHECK_ORDER:
        raise ValueError("empty film check order")
    if not isinstance(FILM_CHECK_TITLES, dict):
        raise ValueError("invalid film check titles")
    return tuple(FILM_CHECK_ORDER), dict(FILM_CHECK_TITLES)


def _read_checks_fact() -> JsonRecord:
    try:
        order, titles = _load_output_checks_spec()
        names = [str(titles[key]).strip() for key in order if key in titles and str(titles[key]).strip()]
        if len(names) != len(order):
            raise ValueError("incomplete film check titles")
        preferred = [key for key in ("sound", "picture", "subtitles") if key in titles and str(titles[key]).strip()]
        preview_keys = preferred if len(preferred) == 3 else list(order[:3])
        preview = "、".join(str(titles[key]).strip() for key in preview_keys)
        return {
            "count": len(order),
            "text": f"{preview}等 {len(order)} 项，自动查",
        }
    except (ImportError, AttributeError, KeyError, TypeError, ValueError, OSError) as exc:
        logger.warning("无法读取出片前检查项目：%s", exc)
        return {
            "count": None,
            "text": CHECKS_FALLBACK_TEXT,
        }


def _block_shot_link(block: JsonRecord) -> str | None:
    link = block.get("link")
    if not isinstance(link, dict):
        return None
    shot_id = link.get("shotId")
    if isinstance(shot_id, str) and shot_id.strip():
        return shot_id.strip()
    return None


def _block_track_link(block: JsonRecord) -> str | None:
    link = block.get("link")
    if not isinstance(link, dict):
        return None
    track_id = link.get("trackId")
    if isinstance(track_id, str) and track_id.strip():
        return track_id.strip()
    return None


def _is_external_volume_missing(path: Path) -> bool:
    parts = path.parts
    if len(parts) < 3 or parts[0] != "/" or parts[1] != "Volumes":
        return False
    vol_root = Path(parts[0], parts[1], parts[2])
    try:
        return not vol_root.is_dir()
    except OSError:
        return True


def _stored_workspace_path(app: StudioApplication, project_id: str) -> tuple[Path | None, bool]:
    load = getattr(app.store, "_load", None)
    find = getattr(app.store, "_find", None)
    if not callable(load) or not callable(find):
        return None, True
    try:
        project = find(load(), project_id)
    except (ProjectStoreError, OSError, ValueError, TypeError, KeyError, AttributeError):
        return None, False
    value = str((project.get("local_workspace") or {}).get("local_path") or "")
    return (Path(value).expanduser(), True) if value else (None, True)


def _compare_with_edl_bridge(
    app: StudioApplication,
    project_id: str,
    shots: list[JsonRecord],
) -> tuple[dict[str, JsonRecord], str | None]:
    """Read-only comparison against workspace 06_edit_decision_list.json.

    Returns (differs_by_shot_id, plan_note). Never modifies the EDL file.
    """
    try:
        workspace = app.store.local_workspace_path(project_id)
    except ProjectStoreError as exc:
        if exc.code == "workspace_not_connected":
            return {}, None
        if exc.code == "workspace_offline":
            return {}, EDL_OFFLINE_NOTE
        if exc.code == "workspace_not_found":
            raw_path, ok = _stored_workspace_path(app, project_id)
            if not ok:
                return {}, EDL_UNREADABLE_NOTE
            if raw_path is not None and _is_external_volume_missing(raw_path):
                return {}, EDL_OFFLINE_NOTE
            return {}, None
        return {}, EDL_UNREADABLE_NOTE
    except OSError:
        return {}, EDL_UNREADABLE_NOTE

    try:
        bridge = read_edl_bridge(workspace)
    except EDLBridgeError as exc:
        if exc.code == "edl_source_missing":
            if _is_external_volume_missing(Path(workspace)):
                return {}, EDL_OFFLINE_NOTE
            return {}, None
        return {}, EDL_UNREADABLE_NOTE
    except OSError:
        if _is_external_volume_missing(Path(workspace)):
            return {}, EDL_OFFLINE_NOTE
        return {}, EDL_UNREADABLE_NOTE

    content = bridge.get("content") if isinstance(bridge, dict) else None
    clips = content.get("clips") if isinstance(content, dict) else None
    if not isinstance(clips, list):
        return {}, EDL_UNREADABLE_NOTE

    if len(clips) != len(shots):
        return {}, f"决策表有 {len(clips)} 镜，分镜有 {len(shots)} 镜，没逐镜对"

    if not shots:
        return {}, None

    from edl_contract import EDLContractError, parse_time_range

    try:
        ordered_clips = sorted(clips, key=lambda item: int(item["slot"]))
    except (KeyError, TypeError, ValueError):
        return {}, EDL_UNREADABLE_NOTE

    differs_by_id: dict[str, dict[str, Any]] = {}
    for shot, clip in zip(shots, ordered_clips):
        try:
            start_s, end_s = parse_time_range(clip.get("time_range"))
        except (EDLContractError, ValueError, TypeError):
            return {}, EDL_UNREADABLE_NOTE
        clip_ms = _to_ms(end_s) - _to_ms(start_s)
        shot_ms = _to_ms(shot.get("seconds"))
        if abs(clip_ms - shot_ms) >= EDL_DIFF_THRESHOLD_MS:
            edl_seconds = _ms_to_seconds(clip_ms)
            board_seconds = _ms_to_seconds(shot_ms)
            differs_by_id[str(shot["id"])] = {
                "boardSeconds": board_seconds,
                "edlSeconds": edl_seconds,
                "text": f"决策表里是 {_format_seconds(edl_seconds)} 秒",
            }
    return differs_by_id, None


def _partition_edl_blocks(
    blocks: list[JsonRecord],
    shot_ids: set[str],
    *,
    is_upstream: bool,
) -> tuple[dict[str, JsonRecord], dict[str, JsonRecord], list[JsonRecord]]:
    """Split documents.edl blocks into (shot_blocks, fact_blocks, unread)."""
    shot_blocks: dict[str, dict[str, Any]] = {}
    fact_blocks: dict[str, dict[str, Any]] = {}
    unread: list[dict[str, Any]] = []

    for block in blocks:
        if not isinstance(block, dict):
            continue
        block_id = str(block.get("id") or "")
        title = str(block.get("title") or "")
        body = str(block.get("body") or "")

        if block_id in FACT_BLOCK_IDS:
            fact_blocks[block_id] = block
            continue

        linked_shot = _block_shot_link(block)
        if not is_upstream and linked_shot is not None and linked_shot in shot_ids and linked_shot not in shot_blocks:
            shot_blocks[linked_shot] = block
            continue

        if block_id in DEFAULT_LEGACY_IDS and linked_shot is None and not body.strip():
            continue

        if title.strip() or body.strip():
            unread.append({
                "id": block_id,
                "shotId": linked_shot,
                "title": title,
                "body": body,
            })

    return shot_blocks, fact_blocks, unread


def _music_error_types() -> tuple[type[BaseException], ...]:
    errors: list[type[BaseException]] = []
    for mod_name in ("music_library.errors", "scripts.music_library.errors"):
        mod = sys.modules.get(mod_name)
        err = getattr(mod, "MusicError", None) if mod is not None else None
        if isinstance(err, type) and issubclass(err, BaseException) and err not in errors:
            errors.append(err)
    return tuple(errors)


def _resolve_music_fact(app: StudioApplication, track_id: JsonValue, text: str) -> JsonRecord:
    cleaned_id = str(track_id).strip() if isinstance(track_id, str) and track_id.strip() else None
    if cleaned_id is None:
        return {"text": text, "trackId": None, "title": "", "state": "none"}
    media_review = getattr(app, "media_review", None)
    music_lib = getattr(media_review, "music", None) if media_review is not None else None
    if music_lib is None or not callable(getattr(music_lib, "list_tracks", None)):
        logger.warning("无法取得音乐库实例，配乐状态标为读不到。")
        return {"text": text, "trackId": cleaned_id, "title": "", "state": "unreadable"}
    catch_types = (OSError, ValueError, TypeError, KeyError, AttributeError, *_music_error_types())
    try:
        tracks = music_lib.list_tracks()
    except catch_types as exc:
        logger.warning("音乐库读取失败：%s", exc)
        return {"text": text, "trackId": cleaned_id, "title": "", "state": "unreadable"}
    if not isinstance(tracks, list):
        logger.warning("音乐库返回格式异常：%s", type(tracks).__name__)
        return {"text": text, "trackId": cleaned_id, "title": "", "state": "unreadable"}
    track = next((t for t in tracks if isinstance(t, dict) and t.get("file_sha256") == cleaned_id), None)
    if track is None:
        return {"text": text, "trackId": cleaned_id, "title": "", "state": "missing"}
    return {
        "text": text,
        "trackId": cleaned_id,
        "title": str(track.get("title") or "").strip(),
        "state": "ok",
    }


def _build_facts(
    app: StudioApplication,
    fact_blocks: dict[str, JsonRecord],
    overlay_facts: JsonRecord | None = None,
) -> JsonRecord:
    music_block = fact_blocks.get(FACT_MUSIC_ID)
    subtitle_block = fact_blocks.get(FACT_SUBTITLE_ID)
    cover_block = fact_blocks.get(FACT_COVER_ID)
    ov_music = overlay_facts.get("music") if isinstance(overlay_facts, dict) and isinstance(overlay_facts.get("music"), dict) else None
    ov_cover = overlay_facts.get("cover") if isinstance(overlay_facts, dict) and isinstance(overlay_facts.get("cover"), dict) else None
    music_track_id = (
        ov_music.get("trackId")
        if ov_music is not None and "trackId" in ov_music
        else (_block_track_link(music_block) if music_block else None)
    )
    cover_shot_id = (
        ov_cover.get("shotId")
        if ov_cover is not None and "shotId" in ov_cover
        else (_block_shot_link(cover_block) if cover_block else None)
    )
    music_text = str(music_block.get("body") or "") if music_block else ""
    return {
        "music": _resolve_music_fact(app, music_track_id, music_text),
        "subtitle": {
            "text": str(subtitle_block.get("body") or "") if subtitle_block else "",
        },
        "cover": {
            "text": str(cover_block.get("body") or "") if cover_block else "",
            "shotId": cover_shot_id,
        },
        "checks": _read_checks_fact(),
    }


def _make_shot_block_id(blocks: list[JsonRecord], shot_id: str) -> str:
    used = {str(b.get("id") or "") for b in blocks}
    candidate = f"plan-{shot_id}"
    if candidate not in used:
        return candidate
    suffix = 2
    while f"{candidate}-{suffix}" in used:
        suffix += 1
    return f"{candidate}-{suffix}"


def _find_shot_block(blocks: list[JsonRecord], shot_id: str) -> JsonRecord | None:
    for block in blocks:
        if str(block.get("id") or "") in FACT_BLOCK_IDS:
            continue
        if _block_shot_link(block) == shot_id:
            return block
    return None


def _find_fact_block(blocks: list[JsonRecord], block_id: str) -> JsonRecord | None:
    for block in blocks:
        if str(block.get("id") or "") == block_id:
            return block
    return None


def _validate_single_line(value: JsonValue, label: str) -> str:
    if not isinstance(value, str):
        raise ScriptSheetError(422, "invalid_parameters", f"{label}必须是字符串。")
    if "\n" in value or "\r" in value:
        raise ScriptSheetError(422, "invalid_parameters", f"{label}只能写一行。")
    return value.strip()


def _validate_track_id(value: JsonValue) -> str | None:
    if value is None:
        return None
    cleaned = _validate_single_line(value, "曲目编号")
    if not cleaned:
        raise ScriptSheetError(422, "invalid_parameters", "曲目编号不能为空。")
    return cleaned


def _validate_text(value: JsonValue, label: str) -> str:
    if not isinstance(value, str):
        raise ScriptSheetError(422, "invalid_parameters", f"{label}必须是字符串。")
    return value.strip()


def read_plan(
    app: StudioApplication,
    project_id: str,
    *,
    project: JsonRecord | None = None,
    board: JsonRecord | None = None,
    script_sheet: JsonRecord | None = None,
) -> JsonRecord:
    proj = project if project is not None else _load_project(app, project_id)
    upstream = sb._upstream_handoff(app, proj["id"])
    board_data = board if isinstance(board, dict) else sb.read_shots(
        app, proj["id"], project=proj, script_sheet=script_sheet,
    )
    shots = list(board_data.get("shots") or [])
    shot_ids = {str(shot["id"]) for shot in shots}

    doc = proj["documents"][EDL_DOC]
    doc_version = int(doc["version"])
    overlay = _read_overlay(app, proj["id"]) if upstream is not None else None
    plan_version = int(overlay.get("version") or doc_version) if overlay else doc_version
    overlay_facts = overlay.get("facts") if overlay else None
    shot_blocks, fact_blocks, unread = _partition_edl_blocks(
        list(doc.get("blocks") or []),
        shot_ids,
        is_upstream=upstream is not None,
    )

    camera_by_id: dict[str, str] = {}
    if upstream is not None:
        _, projection = upstream
        camera_by_id = {
            str(item["shotId"]): str(item.get("camera") or "")
            for item in projection.get("shots", [])
        }

    differs_by_id, plan_note = _compare_with_edl_bridge(app, proj["id"], shots)

    rows: list[dict[str, Any]] = []
    cursor_ms = 0
    for idx, shot in enumerate(shots, 1):
        sid = str(shot["id"])
        shot_ms = _to_ms(shot.get("seconds"))
        start = _ms_to_start(cursor_ms)
        shot_seconds = _ms_to_seconds(shot_ms)
        cursor_ms += shot_ms

        if upstream is not None:
            how = camera_by_id.get(sid, "")
            how_note = ""
        else:
            block = shot_blocks.get(sid)
            how = str(block.get("title") or "") if block else ""
            how_note = str(block.get("body") or "") if block else ""

        narration = str(shot.get("narration") or "").strip()
        asset_missing = shot.get("asset") is None or bool(shot.get("assetMissing"))
        rows.append({
            "no": idx,
            "id": sid,
            "start": start,
            "seconds": shot_seconds,
            "how": how,
            "howNote": how_note,
            "screenText": str(shot.get("screenText") or ""),
            "subtitle": narration or None,
            "sound": str(shot.get("sound") or ""),
            "asset": shot.get("asset"),
            "image": shot.get("image"),
            "assetState": "missing" if asset_missing else "ok",
            "differs": differs_by_id.get(sid),
        })

    return {
        "version": plan_version,
        "seconds": _ms_to_seconds(cursor_ms),
        "rows": rows,
        "facts": _build_facts(app, fact_blocks, overlay_facts),
        "note": plan_note,
        "unread": unread,
    }


def _read_plan_with_proposals(
    app: StudioApplication,
    project: JsonRecord,
    *,
    board: JsonRecord | None = None,
    sheet: JsonRecord | None = None,
    script_sheet: JsonRecord | None = None,
) -> JsonRecord:
    plan = read_plan(
        app,
        project["id"],
        project=project,
        board=board,
        script_sheet=script_sheet,
    )
    target = sheet if isinstance(sheet, dict) else {}
    target["plan"] = plan
    from studio.script_sheet import ai as script_ai

    script_ai.attach_table_proposals(app, project, "plan", target)
    return target["plan"]


def write_row(
    app: StudioApplication,
    project_id: str,
    change: JsonRecord,
    *,
    shot_id: str | None = None,
    fact: str | None = None,
    base_version: int,
    actor: str = "user",
) -> JsonRecord:
    if not isinstance(change, dict) or not change:
        raise ScriptSheetError(400, "invalid_parameters", "改动内容不能为空。")
    if bool(shot_id) == bool(fact):
        raise ScriptSheetError(400, "invalid_parameters", "必须二选一指定镜号或固定格。")
    if isinstance(base_version, bool) or not isinstance(base_version, int) or base_version < 1:
        raise ScriptSheetError(422, "version_invalid", "版本号必须是正整数。")

    proj = _load_project(app, project_id)
    upstream = sb._upstream_handoff(app, proj["id"])
    doc = proj["documents"][EDL_DOC]
    current_version = int(doc["version"])

    if shot_id is not None:
        unknown = set(change) - {"how", "howNote"}
        if unknown:
            raise ScriptSheetError(400, "invalid_parameters", "剪辑方案这一行没有这个字段。")
        if upstream is not None:
            raise ScriptSheetError(423, "upstream_owned", "文字在策划台改，这里不能改。")
        if base_version != current_version:
            raise ScriptSheetError(409, "version_conflict", "剪辑方案版本已变化，请重新读取。")
        board_data = sb.read_shots(app, proj["id"], project=proj)
        shot_ids = {str(s["id"]) for s in board_data.get("shots", [])}
        if shot_id not in shot_ids:
            raise ScriptSheetError(404, "shot_not_found", "没找到这一镜。")

        blocks = copy.deepcopy(doc.get("blocks", []))
        target = _find_shot_block(blocks, shot_id)
        if target is not None and target.get("locked"):
            raise ScriptSheetError(409, "block_locked", "这一行已锁住，不能改。")
        original = copy.deepcopy(target)
        new_how = _validate_single_line(change["how"], "怎么剪") if "how" in change else None
        new_note = _validate_text(change["howNote"], "小字说明") if "howNote" in change else None

        if target is None:
            target = {
                "id": _make_shot_block_id(blocks, shot_id),
                "title": new_how if new_how is not None else "",
                "body": new_note if new_note is not None else "",
                "locked": False,
                "link": {"shotId": shot_id},
            }
            blocks.append(target)
        else:
            if new_how is not None:
                target["title"] = new_how
            if new_note is not None:
                target["body"] = new_note
            if target == original:
                return _read_plan_with_proposals(app, proj, board=board_data)

        try:
            updated = app.store.save_blocks(
                proj["id"], EDL_DOC, blocks,
                base_version=current_version, actor=actor, reason="edit_plan_row",
            )
        except ProjectStoreError as exc:
            raise service._from_store_error(exc) from exc
        return _read_plan_with_proposals(app, updated, board=board_data)

    # fact update
    if fact == "checks":
        raise ScriptSheetError(422, "fact_read_only", "出片前检查是自动算的，不能改。")
    if fact not in FACT_NAMES:
        raise ScriptSheetError(400, "invalid_parameters", "剪辑方案里没有这一格。")

    if fact == "music":
        unknown = set(change) - {"trackId"}
        if unknown:
            raise ScriptSheetError(422, "invalid_parameters", "改音乐只收曲目编号。")
        track_id = _validate_track_id(change["trackId"])
        if upstream is not None:
            context, _ = upstream
            overlay_path = _overlay_path(app, proj["id"])
            with sb.overlay_lock(overlay_path):
                overlay = _read_overlay(app, proj["id"]) or {
                    "schema": OVERLAY_SCHEMA,
                    "projectId": proj["id"],
                    "handoffJobId": context["identity"]["jobId"],
                    "version": current_version,
                    "facts": {},
                }
                ov_version = int(overlay.get("version") or current_version)
                if ov_version != base_version:
                    raise ScriptSheetError(409, "version_conflict", "剪辑方案版本已变化，请重新读取。")
                existing_music = overlay["facts"].get("music")
                if not (isinstance(existing_music, dict) and existing_music.get("trackId") == track_id and "trackId" in existing_music):
                    overlay["facts"]["music"] = {"trackId": track_id}
                    overlay["version"] = base_version + 1
                    _write_overlay(app, proj["id"], overlay)
            return _read_plan_with_proposals(app, proj)
        if base_version != current_version:
            raise ScriptSheetError(409, "version_conflict", "剪辑方案版本已变化，请重新读取。")
        blocks = copy.deepcopy(doc.get("blocks", []))
        target = _find_fact_block(blocks, FACT_MUSIC_ID)
        if target is not None and target.get("locked"):
            raise ScriptSheetError(409, "block_locked", "配乐已锁住，不能改。")
        original = copy.deepcopy(target)
        if target is None:
            target = {
                "id": FACT_MUSIC_ID,
                "title": "配乐",
                "body": "",
                "locked": False,
                "link": {"trackId": track_id},
            }
            blocks.append(target)
        else:
            link = copy.deepcopy(target["link"]) if isinstance(target.get("link"), dict) else {}
            link["trackId"] = track_id
            target["link"] = link
            if target == original:
                return _read_plan_with_proposals(app, proj)

    elif fact == "subtitle":
        unknown = set(change) - {"text"}
        if unknown:
            raise ScriptSheetError(400, "invalid_parameters", "字幕这一格没有这个字段。")
        if upstream is not None:
            raise ScriptSheetError(423, "upstream_owned", "文字在策划台改，这里不能改。")
        if base_version != current_version:
            raise ScriptSheetError(409, "version_conflict", "剪辑方案版本已变化，请重新读取。")
        new_text = _validate_text(change["text"], "字幕说明")
        blocks = copy.deepcopy(doc.get("blocks", []))
        target = _find_fact_block(blocks, FACT_SUBTITLE_ID)
        if target is not None and target.get("locked"):
            raise ScriptSheetError(409, "block_locked", "字幕已锁住，不能改。")
        original = copy.deepcopy(target)
        if target is None:
            target = {
                "id": FACT_SUBTITLE_ID,
                "title": "字幕",
                "body": new_text,
                "locked": False,
            }
            blocks.append(target)
        else:
            target["body"] = new_text
            if target == original:
                return _read_plan_with_proposals(app, proj)

    else:  # cover
        unknown = set(change) - {"text", "shotId"}
        if unknown:
            raise ScriptSheetError(400, "invalid_parameters", "封面这一格没有这个字段。")
        if upstream is not None and "text" in change:
            raise ScriptSheetError(423, "upstream_owned", "文字在策划台改，这里不能改。")
        cover_shot_id: str | None = None
        has_shot_id = "shotId" in change
        if has_shot_id and change["shotId"] is not None:
            cover_shot_id = _validate_single_line(change["shotId"], "封面镜号")
            if not cover_shot_id:
                raise ScriptSheetError(422, "invalid_parameters", "封面镜号不能为空。")
            board_data = sb.read_shots(app, proj["id"], project=proj)
            if cover_shot_id not in {str(s["id"]) for s in board_data.get("shots", [])}:
                raise ScriptSheetError(404, "shot_not_found", "没找到封面对应的镜。")
        if upstream is not None:
            context, _ = upstream
            overlay_path = _overlay_path(app, proj["id"])
            with sb.overlay_lock(overlay_path):
                overlay = _read_overlay(app, proj["id"]) or {
                    "schema": OVERLAY_SCHEMA,
                    "projectId": proj["id"],
                    "handoffJobId": context["identity"]["jobId"],
                    "version": current_version,
                    "facts": {},
                }
                ov_version = int(overlay.get("version") or current_version)
                if ov_version != base_version:
                    raise ScriptSheetError(409, "version_conflict", "剪辑方案版本已变化，请重新读取。")
                existing_cover = overlay["facts"].get("cover")
                if has_shot_id and not (isinstance(existing_cover, dict) and existing_cover.get("shotId") == cover_shot_id and "shotId" in existing_cover):
                    overlay["facts"]["cover"] = {"shotId": cover_shot_id}
                    overlay["version"] = base_version + 1
                    _write_overlay(app, proj["id"], overlay)
            return _read_plan_with_proposals(app, proj)
        if base_version != current_version:
            raise ScriptSheetError(409, "version_conflict", "剪辑方案版本已变化，请重新读取。")
        new_text = _validate_text(change["text"], "封面说明") if "text" in change else None
        blocks = copy.deepcopy(doc.get("blocks", []))
        target = _find_fact_block(blocks, FACT_COVER_ID)
        if target is not None and target.get("locked"):
            raise ScriptSheetError(409, "block_locked", "封面已锁住，不能改。")
        original = copy.deepcopy(target)
        if target is None:
            target = {
                "id": FACT_COVER_ID,
                "title": "封面",
                "body": new_text if new_text is not None else "",
                "locked": False,
                "link": {"shotId": cover_shot_id} if has_shot_id else {},
            }
            blocks.append(target)
        else:
            if new_text is not None:
                target["body"] = new_text
            if has_shot_id:
                link = copy.deepcopy(target["link"]) if isinstance(target.get("link"), dict) else {}
                link["shotId"] = cover_shot_id
                target["link"] = link
            if target == original:
                return _read_plan_with_proposals(app, proj)

    try:
        updated = app.store.save_blocks(
            proj["id"], EDL_DOC, blocks,
            base_version=current_version, actor=actor, reason="edit_plan_fact",
        )
    except ProjectStoreError as exc:
        raise service._from_store_error(exc) from exc
    return _read_plan_with_proposals(app, updated)


def add_part(app: StudioApplication, project: JsonRecord, page: str, sheet: JsonRecord) -> JsonRecord:
    board = sheet.get("board") if isinstance(sheet.get("board"), dict) else None
    if page == "plan":
        plan = _read_plan_with_proposals(app, project, board=board, sheet=sheet, script_sheet=sheet)
    else:
        plan = read_plan(
            app,
            project["id"],
            project=project,
            board=board,
            script_sheet=sheet,
        )
    tabs = sheet.setdefault("tabs", {})
    plan_tab = dict(tabs.get("plan") or {})
    plan_tab["seconds"] = plan["seconds"]
    tabs["plan"] = plan_tab
    return sheet


def diff_ai_fields(
    base_body: str,
    cur_body: str,
    raw_value: JsonValue,
    *,
    key: str = "",
    base_title: str = "",
    cur_title: str = "",
) -> dict[str, JsonRecord]:
    """Diff an AI edit-plan suggestion against base/current using save_ai's split."""
    from studio.script_sheet.segments import runs

    fields: dict[str, dict[str, Any]] = {}
    if key in (FACT_SUBTITLE_ID, FACT_COVER_ID):
        if isinstance(raw_value, dict):
            raw_text = raw_value.get("text") if "text" in raw_value else raw_value.get("body")
            if raw_text is None:
                return {}
            norm_new = str(raw_text).strip()
        elif isinstance(raw_value, str):
            norm_new = raw_value.strip()
        else:
            return {}
        norm_base = str(base_body or "").strip()
        norm_cur = str(cur_body or "").strip()
        if norm_new != norm_base:
            fields["text"] = {"was": norm_cur, "text": norm_new, "runs": runs(norm_cur, norm_new)}
        return fields

    new_how: str | None = None
    new_note: str | None = None
    if isinstance(raw_value, dict):
        if "how" in raw_value and isinstance(raw_value["how"], str):
            new_how = raw_value["how"].strip()
        elif "title" in raw_value and isinstance(raw_value["title"], str):
            new_how = raw_value["title"].strip()
        if "howNote" in raw_value and isinstance(raw_value["howNote"], str):
            new_note = raw_value["howNote"].strip()
        elif "body" in raw_value and isinstance(raw_value["body"], str):
            new_note = raw_value["body"].strip()
    elif isinstance(raw_value, str):
        new_note = raw_value.strip()
    else:
        return {}

    if new_how is not None and new_how != str(base_title or "").strip():
        cur_how = str(cur_title or "").strip()
        fields["how"] = {"was": cur_how, "text": new_how, "runs": runs(cur_how, new_how)}
    if new_note is not None and new_note != str(base_body or "").strip():
        cur_note = str(cur_body or "").strip()
        fields["howNote"] = {"was": cur_note, "text": new_note, "runs": runs(cur_note, new_note)}
    return fields


def ai_blocks(app: StudioApplication, project: JsonRecord) -> list[JsonRecord]:
    upstream = sb._upstream_handoff(app, project["id"])
    if upstream is not None:
        _, projection = upstream
        return [
            {
                "id": str(row["shotId"]),
                "title": str(row.get("camera") or ""),
                "body": "",
                "text": str(row.get("camera") or ""),
                "locked": True,
            }
            for row in projection.get("shots", [])
        ]

    board_data = sb.read_shots(app, project["id"], project=project)
    shots = list(board_data.get("shots") or [])
    shot_ids = {str(s["id"]) for s in shots}
    doc = project["documents"][EDL_DOC]
    shot_blocks, fact_blocks, _ = _partition_edl_blocks(
        list(doc.get("blocks") or []),
        shot_ids,
        is_upstream=False,
    )

    result: list[dict[str, Any]] = []
    for shot in shots:
        sid = str(shot["id"])
        block = shot_blocks.get(sid)
        how = str(block.get("title") or "") if block else ""
        how_note = str(block.get("body") or "") if block else ""
        result.append({
            "id": sid,
            "title": how,
            "body": how_note,
            "text": how_note or how,
            "locked": bool(block.get("locked", False)) if block else False,
        })

    for fact_id, default_title in ((FACT_SUBTITLE_ID, "字幕"), (FACT_COVER_ID, "封面")):
        block = fact_blocks.get(fact_id)
        body = str(block.get("body") or "") if block else ""
        result.append({
            "id": fact_id,
            "title": str(block.get("title") or default_title) if block else default_title,
            "body": body,
            "text": body,
            "locked": bool(block.get("locked", False)) if block else False,
        })
    return result


def save_ai(
    app: StudioApplication,
    project_id: str,
    replacements: JsonRecord,
    *,
    base_version: int,
    actor: str = "ai",
    reason: str = "ai_selected_blocks",
) -> JsonRecord:
    if not isinstance(replacements, dict) or not replacements:
        raise ScriptSheetError(400, "invalid_parameters", "没有要写入的改法。")
    if isinstance(base_version, bool) or not isinstance(base_version, int) or base_version < 1:
        raise ScriptSheetError(422, "version_invalid", "版本号必须是正整数。")

    proj = _load_project(app, project_id)
    if sb._upstream_handoff(app, proj["id"]) is not None:
        raise ScriptSheetError(423, "upstream_owned", "文字在策划台改，不能用 AI 改剪辑方案。")

    doc = proj["documents"][EDL_DOC]
    current_version = int(doc["version"])
    if base_version != current_version:
        raise ScriptSheetError(409, "version_conflict", "剪辑方案版本已变化，请重新读取。")

    board_data = sb.read_shots(app, proj["id"], project=proj)
    shot_ids = {str(s["id"]) for s in board_data.get("shots", [])}
    blocks = copy.deepcopy(doc.get("blocks", []))

    for key, value in replacements.items():
        if key == FACT_MUSIC_ID:
            raise ScriptSheetError(422, "invalid_parameters", "改音乐只收曲目编号。")
        if key in (FACT_SUBTITLE_ID, FACT_COVER_ID):
            target = _find_fact_block(blocks, key)
            if target is not None and target.get("locked"):
                raise ScriptSheetError(409, "block_locked", "这一格已锁住，不能改。")
            if isinstance(value, dict):
                raw_text = value.get("text") if "text" in value else value.get("body")
                if raw_text is None:
                    raise ScriptSheetError(422, "invalid_parameters", "AI 改法格式无效。")
                new_text = _validate_text(raw_text, "说明文字")
            elif isinstance(value, str):
                new_text = value.strip()
            else:
                raise ScriptSheetError(422, "invalid_parameters", "AI 改法格式无效。")
            if target is None:
                blocks.append({
                    "id": key,
                    "title": "字幕" if key == FACT_SUBTITLE_ID else "封面",
                    "body": new_text,
                    "locked": False,
                })
            else:
                target["body"] = new_text
            continue

        if key not in shot_ids:
            raise ScriptSheetError(404, "shot_not_found", "没找到要改的镜。")

        target = _find_shot_block(blocks, key)
        if target is not None and target.get("locked"):
            raise ScriptSheetError(409, "block_locked", "这一行已锁住，不能改。")
        new_how: str | None = None
        new_note: str | None = None
        if isinstance(value, dict):
            if "how" in value:
                new_how = _validate_single_line(value["how"], "怎么剪")
            elif "title" in value:
                new_how = _validate_single_line(value["title"], "怎么剪")
            if "howNote" in value:
                new_note = _validate_text(value["howNote"], "小字说明")
            elif "body" in value:
                new_note = _validate_text(value["body"], "小字说明")
            if new_how is None and new_note is None:
                raise ScriptSheetError(422, "invalid_parameters", "AI 改法格式无效。")
        elif isinstance(value, str):
            new_note = value.strip()
        else:
            raise ScriptSheetError(422, "invalid_parameters", "AI 改法格式无效。")

        if target is None:
            blocks.append({
                "id": _make_shot_block_id(blocks, key),
                "title": new_how if new_how is not None else "",
                "body": new_note if new_note is not None else "",
                "locked": False,
                "link": {"shotId": key},
            })
        else:
            if new_how is not None:
                target["title"] = new_how
            if new_note is not None:
                target["body"] = new_note

    try:
        updated = app.store.save_blocks(
            proj["id"], EDL_DOC, blocks,
            base_version=current_version, actor=actor, reason=reason,
        )
    except ProjectStoreError as exc:
        raise service._from_store_error(exc) from exc
    return _read_plan_with_proposals(app, updated, board=board_data)


def _handle(ctx, op: str, value: JsonRecord):
    from studio.routes.script import _actor, _failure

    app = ctx.app
    project_id = value["projectId"]
    actor = _actor(ctx)
    try:
        if op == "script.row":
            data = write_row(
                app,
                project_id,
                value["change"],
                shot_id=value.get("shotId"),
                fact=value.get("fact"),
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
    row_spec = {
        "op": "script.row",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "change", "baseVersion"],
            "oneOf": [{"required": ["shotId"]}, {"required": ["fact"]}],
            "properties": {
                "projectId": nonempty,
                "shotId": nonempty,
                "fact": {"enum": list(FACT_NAMES)},
                "baseVersion": version,
                "change": {
                    "type": "object",
                    "additionalProperties": False,
                    "minProperties": 1,
                    "properties": {
                        "how": text,
                        "howNote": text,
                        "text": text,
                        "trackId": {"type": ["string", "null"]},
                        "shotId": {"type": ["string", "null"]},
                    },
                },
                **common_props,
            },
        },
        "responses": responses,
    }
    yield row_spec, _handle

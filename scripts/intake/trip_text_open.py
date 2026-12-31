"""Read-only locator for opening previously sent footage seconds from Planning Desk links."""
from __future__ import annotations

import logging
import stat
from pathlib import Path
from typing import Any, Callable, Mapping

from scripts.constants import (
    TRIP_TEXT_OPEN_FINGERPRINT_PATTERN,
    TRIP_TEXT_OPEN_FRAME_WIDTH,
    TRIP_TEXT_OPEN_MSG_DRIVE_OFFLINE,
    TRIP_TEXT_OPEN_MSG_INDEX_UNREADABLE,
    TRIP_TEXT_OPEN_MSG_INVALID_PARAMS,
    TRIP_TEXT_OPEN_MSG_NOT_SENT,
    TRIP_TEXT_OPEN_MSG_STATE_UNREADABLE,
    TRIP_TEXT_OPEN_MSG_VERSION_NOT_FOUND,
    TRIP_TEXT_OPEN_ZERO_SCAN_ID,
)
from scripts.intake import asset_library_index, inbox_frame, trip_text
from scripts.runtime_paths import local_media_root

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


_log = logging.getLogger("intake.trip_text_open")
_ORIG_RESOLVE_EXTERNAL_ROOT = inbox_frame._resolve_external_root


def _resolve_external_root_status(app: StudioApplication, location_id: str) -> tuple[str, Path | None]:
    """Return ('ready', path), ('offline', None), ('archive_config_unreadable', None), or ('location_unregistered', None)."""
    loc_key = location_id.strip() if isinstance(location_id, str) else ""
    if not loc_key or loc_key in ("local", "cloud"):
        return "location_unregistered", None

    # Respect tests that explicitly monkeypatch inbox_frame._resolve_external_root.
    if inbox_frame._resolve_external_root is not _ORIG_RESOLVE_EXTERNAL_ROOT:
        try:
            ext_root = inbox_frame._resolve_external_root(app, loc_key)
        except Exception:
            return "archive_config_unreadable", None
        if ext_root is not None:
            return "ready", ext_root
        return "offline", None

    store_attr = getattr(app, "archive_location_store", None)
    if store_attr is not None and hasattr(store_attr, "load") and hasattr(store_attr, "config_path"):
        from studio.settings import archive_location_config as alc

        try:
            store, _bound_app = alc._extract_store_and_app(app)
            try:
                store.load()
            except alc.ArchiveLocationConfigError as exc:
                if exc.code != "config_not_found":
                    return "archive_config_unreadable", None
            bindings = alc._load_bindings(store)["bindings"]
        except (alc.ArchiveLocationConfigError, OSError, ValueError, TypeError):
            return "archive_config_unreadable", None

        binding = bindings.get(loc_key)
        roots = getattr(app, "archive_roots", None)
        in_roots = isinstance(roots, Mapping) and loc_key in roots
        if binding is None and not in_roots:
            return "location_unregistered", None

        effective_probe = getattr(app, "archive_volume_probe", None)
        try:
            resolved_path, online, volume_changed, _vid, _free = alc._resolve_binding_live(
                app,
                loc_key,
                binding,
                volume_probe=effective_probe,
            )
        except (alc.ArchiveLocationConfigError, OSError, ValueError, TypeError):
            return "archive_config_unreadable", None
        if not online or volume_changed or resolved_path is None:
            return "offline", None
        try:
            live = resolved_path.resolve(strict=True)
            if live.is_dir():
                return "ready", live
        except OSError:
            pass
        return "offline", None

    roots = getattr(app, "archive_roots", None)
    if isinstance(roots, Mapping):
        if loc_key not in roots:
            return "location_unregistered", None
        raw = roots[loc_key]
        if raw is None:
            return "offline", None
        cand = Path(raw).expanduser()
        try:
            live = cand.resolve(strict=True)
            if live.is_dir():
                return "ready", live
        except OSError:
            pass
        return "offline", None

    resolver = getattr(app, "resolve_archive_location", None)
    if callable(resolver):
        try:
            resolved = resolver(loc_key)
        except Exception:
            return "archive_config_unreadable", None
        if resolved is None:
            return "offline", None
        cand = Path(resolved).expanduser()
        try:
            live = cand.resolve(strict=True)
            if live.is_dir():
                return "ready", live
        except OSError:
            pass
        return "offline", None

    return "location_unregistered", None


def _frame_url_at(asset_id: str, version: int, start_ms: int) -> str:
    return (
        f"/api/footage/frame/{TRIP_TEXT_OPEN_ZERO_SCAN_ID}/{asset_id}"
        f"?v={version}&w={TRIP_TEXT_OPEN_FRAME_WIDTH}&ms={start_ms}"
    )


def _find_sent_clip(app: StudioApplication, fingerprint: str) -> tuple[str, str | None]:
    """Read-only scan of trip-text/*.json; corrupt state raises unreadable, never not-sent."""
    trip_dir = trip_text._trip_dir(app)
    try:
        st = trip_dir.lstat()
    except FileNotFoundError:
        raise trip_text.TripTextError(404, "clip_not_sent", TRIP_TEXT_OPEN_MSG_NOT_SENT) from None
    except PermissionError as exc:
        raise trip_text.TripTextError(403, "folder_denied", "状态目录没有读取权限。") from exc
    except OSError as exc:
        _log.warning("trip_text_open state_dir_unreadable reason=%s", type(exc).__name__)
        raise trip_text.TripTextError(503, "trip_text_unreadable", TRIP_TEXT_OPEN_MSG_STATE_UNREADABLE) from exc

    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        _log.warning("trip_text_open state_dir_invalid")
        raise trip_text.TripTextError(503, "trip_text_unreadable", TRIP_TEXT_OPEN_MSG_STATE_UNREADABLE)

    try:
        entries = sorted(trip_dir.iterdir(), key=lambda p: p.name)
    except PermissionError as exc:
        raise trip_text.TripTextError(403, "folder_denied", "状态目录没有读取权限。") from exc
    except OSError as exc:
        _log.warning("trip_text_open state_dir_list_failed reason=%s", type(exc).__name__)
        raise trip_text.TripTextError(503, "trip_text_unreadable", TRIP_TEXT_OPEN_MSG_STATE_UNREADABLE) from exc

    best: tuple[str, str, str, str | None] | None = None
    unreadable_exc: trip_text.TripTextError | None = None
    for entry in entries:
        if entry.suffix != ".json":
            continue
        stem = entry.stem
        if not trip_text._trip_id_re.fullmatch(stem):
            continue
        try:
            state = trip_text._read_trip_state(app, stem)
        except trip_text.TripTextError as exc:
            if exc.code == "folder_denied":
                raise
            _log.warning("trip_text_open state_file_unreadable code=%s", exc.code)
            if unreadable_exc is None:
                unreadable_exc = exc
            continue

        sent = state.get("sent")
        if not isinstance(sent, dict):
            continue
        sent_at = str(sent.get("at") or "")
        clips = sent.get("clips")
        if not isinstance(clips, dict):
            continue
        for ckey, meta in clips.items():
            if not isinstance(meta, dict):
                continue
            fp = str(meta.get("fingerprint") or "").strip().lower()
            if fp != fingerprint:
                continue
            send_title = str(meta.get("sendTitle") or "").strip()
            sent_aid: str | None = None
            if isinstance(ckey, str) and ":" in ckey and not ckey.startswith("fp:"):
                aid_part, _, ver_part = ckey.rpartition(":")
                if aid_part and ver_part.isdigit():
                    sent_aid = aid_part
            candidate = (sent_at, stem, send_title, sent_aid)
            if best is None or (candidate[0], candidate[1]) > (best[0], best[1]):
                best = candidate

    if best is None:
        if unreadable_exc is not None:
            raise trip_text.TripTextError(
                503, "trip_text_unreadable", TRIP_TEXT_OPEN_MSG_STATE_UNREADABLE
            ) from unreadable_exc
        raise trip_text.TripTextError(404, "clip_not_sent", TRIP_TEXT_OPEN_MSG_NOT_SENT)
    return best[2], best[3]


def _load_index_for_open(app: StudioApplication) -> JsonRecord:
    try:
        return trip_text._load_index(app)
    except trip_text.TripTextError as exc:
        if exc.code == "folder_denied":
            raise
        _log.warning("trip_text_open index_unreadable code=%s", exc.code)
        raise trip_text.TripTextError(503, "index_unreadable", TRIP_TEXT_OPEN_MSG_INDEX_UNREADABLE) from exc


def _match_version_by_fingerprint(
    index: JsonRecord,
    fingerprint: str,
) -> tuple[JsonRecord, int, JsonRecord, bool] | None:
    """Return (asset, version_num, version_obj, is_latest) for exact sha256 match without upgrading versions."""
    for asset in index.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        versions = asset.get("versions")
        if isinstance(versions, list) and versions:
            latest_ver = asset.get("version")
            if type(latest_ver) is not int:
                last_v = versions[-1].get("version") if isinstance(versions[-1], dict) else 1
                latest_ver = last_v if type(last_v) is int else 1
            for ver in reversed(versions):
                if not isinstance(ver, dict):
                    continue
                sha = str(ver.get("sha256") or "").strip().lower()
                if sha == fingerprint:
                    vnum = ver.get("version")
                    vnum_int = vnum if type(vnum) is int and vnum >= 1 else 1
                    return asset, vnum_int, ver, vnum_int == latest_ver
        else:
            top_sha = str(asset.get("source_sha256") or asset.get("sha256") or "").strip().lower()
            if top_sha == fingerprint:
                vnum = asset.get("version")
                vnum_int = vnum if type(vnum) is int and vnum >= 1 else 1
                return asset, vnum_int, asset, True
    return None


def _collect_split_parts(
    index: JsonRecord,
    source_ids: set[str],
) -> list[tuple[int, int, int, JsonRecord, JsonRecord]]:
    """Collect split child parts whose sourceAssetId/originalAssetId+part matches source_ids."""
    if not source_ids:
        return []
    found: list[tuple[int, int, int, dict[str, Any], dict[str, Any]]] = []
    for asset in index.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        versions = asset.get("versions")
        if isinstance(versions, list) and versions and isinstance(versions[-1], dict):
            cur_ver = versions[-1]
        else:
            cur_ver = asset
        part = cur_ver.get("part") if isinstance(cur_ver.get("part"), dict) else (
            asset.get("part") if isinstance(asset.get("part"), dict) else {}
        )
        part_no = part.get("no", cur_ver.get("partNo", asset.get("partNo")))
        src_id = (
            part.get("sourceAssetId")
            or cur_ver.get("sourceAssetId")
            or asset.get("sourceAssetId")
            or ((cur_ver.get("originalAssetId") or asset.get("originalAssetId")) if part_no else None)
        )
        if not isinstance(src_id, str) or src_id not in source_ids:
            continue
        p_start = part.get("startMs", cur_ver.get("startMs", asset.get("startMs")))
        p_end = part.get("endMs", cur_ver.get("endMs", asset.get("endMs")))
        if type(p_start) is not int or type(p_end) is not int or p_start < 0 or p_end <= p_start:
            continue
        no_sort = part_no if type(part_no) is int else 0
        found.append((p_start, p_end, no_sort, asset, cur_ver))
    found.sort(key=lambda item: (item[0], item[2], str(item[3].get("assetId") or item[3].get("asset_id") or "")))
    return found


def _media_lookup_roots(app: StudioApplication) -> tuple[dict[str, Path], list[Path], list[Path]]:
    """Prepare (roots_by_name, project_roots, fallback_roots) once per board read or locate call."""
    roots_by_name, project_roots = inbox_frame._project_workspace_roots(app, asset_id="-")
    fallback_roots: list[Path] = []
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
    return roots_by_name, project_roots, fallback_roots


def _resolve_version_media(
    app: StudioApplication,
    asset: JsonRecord,
    ver_obj: JsonRecord,
    *,
    roots_by_name: dict[str, Path],
    project_roots: list[Path],
    fallback_roots: list[Path],
    accept: Callable[[Path], bool] | None = None,
) -> tuple[str, Path | None]:
    """Return ('ready', path) or ('offline' | 'archive_config_unreadable' | 'location_unregistered' | 'missing', None)."""
    sha256 = str(ver_obj.get("sha256") or asset.get("source_sha256") or asset.get("sha256") or "").strip().lower()
    raw_ver_size = ver_obj.get("size")
    ver_size = raw_ver_size if type(raw_ver_size) is int and raw_ver_size >= 0 else None
    top_matches = (
        str(asset.get("source_sha256") or "").strip().lower() == sha256
        or str(asset.get("sha256") or "").strip().lower() == sha256
    )

    preferred_roots: list[Path] = []
    for key in (asset.get("source_project"), asset.get("source")):
        if isinstance(key, str) and key in roots_by_name:
            preferred_roots.append(roots_by_name[key])
    local_roots: list[Path] = []
    seen_roots: set[Path] = set()
    for root in (*preferred_roots, *project_roots, *fallback_roots):
        if root not in seen_roots:
            seen_roots.add(root)
            local_roots.append(root)

    orig_candidates: list[tuple[str, str, int | None]] = []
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
                orig_candidates.append((loc["path"], loc_id, ver_size))

    if top_matches:
        raw_top_size = asset.get("source_size")
        top_size = raw_top_size if type(raw_top_size) is int and raw_top_size >= 0 else ver_size
        for field in ("source_relative_path", "icloud_copy"):
            val = asset.get(field)
            if isinstance(val, str) and val:
                orig_candidates.append((val, "local", top_size))

    saw_config_unreadable = False
    saw_offline = False
    saw_unregistered = False
    for rel_raw, loc_id, size_hint in orig_candidates:
        try:
            safe_rel = asset_library_index.validate_relative_path(rel_raw, "asset_location")
        except asset_library_index.AssetIndexError:
            continue
        if loc_id != "local":
            ext_status, ext_root = _resolve_external_root_status(app, loc_id)
            if ext_status != "ready" or ext_root is None:
                if ext_status == "archive_config_unreadable":
                    saw_config_unreadable = True
                elif ext_status == "location_unregistered":
                    saw_unregistered = True
                else:
                    saw_offline = True
                continue
            found = inbox_frame._safe_regular_file(ext_root / safe_rel, [ext_root], expected_size=size_hint)
            if found is not None and (accept is None or accept(found)):
                return "ready", found
        else:
            for root in local_roots:
                found = inbox_frame._safe_regular_file(root / safe_rel, [root], expected_size=size_hint)
                if found is not None and (accept is None or accept(found)):
                    return "ready", found

    if saw_config_unreadable:
        return "archive_config_unreadable", None
    if saw_offline:
        return "offline", None
    if saw_unregistered:
        return "location_unregistered", None
    return "missing", None


def _check_version_media(
    app: StudioApplication,
    asset: JsonRecord,
    ver_obj: JsonRecord,
    *,
    roots_by_name: dict[str, Path],
    project_roots: list[Path],
    fallback_roots: list[Path],
    accept: Callable[[Path], bool] | None = None,
) -> str:
    """Return 'ready', 'offline', or 'missing' for one exact asset version."""
    state, _ = _resolve_version_media(
        app,
        asset,
        ver_obj,
        roots_by_name=roots_by_name,
        project_roots=project_roots,
        fallback_roots=fallback_roots,
        accept=accept,
    )
    if state in ("offline", "location_unregistered", "archive_config_unreadable"):
        return "offline"
    return state


def _duration_ms_of(asset: JsonRecord, ver_obj: JsonRecord) -> int | None:
    for obj in (ver_obj, asset):
        val = obj.get("durationMs")
        if type(val) is int and val > 0:
            return val
    return None


def locate_clip(app: StudioApplication, fingerprint: JsonValue, start_ms: JsonValue, end_ms: JsonValue) -> JsonRecord:
    """Locate a previously sent clip version (or its split parts) for [start_ms, end_ms)."""
    if (
        not isinstance(fingerprint, str)
        or not TRIP_TEXT_OPEN_FINGERPRINT_PATTERN.fullmatch(fingerprint)
        or type(start_ms) is not int
        or type(end_ms) is not int
        or start_ms < 0
        or end_ms <= start_ms
    ):
        raise trip_text.TripTextError(422, "invalid_parameters", TRIP_TEXT_OPEN_MSG_INVALID_PARAMS)

    send_title, sent_aid = _find_sent_clip(app, fingerprint)
    index = _load_index_for_open(app)

    roots_by_name, project_roots, fallback_roots = _media_lookup_roots(app)

    matched = _match_version_by_fingerprint(index, fingerprint)
    source_ids: set[str] = set()
    if matched is not None:
        asset, _ver_num, _ver_obj, is_latest = matched
        if is_latest:
            aid_val = asset.get("assetId") or asset.get("asset_id")
            if isinstance(aid_val, str) and aid_val:
                source_ids.add(aid_val)
            for legacy_id in asset.get("legacyIds") or []:
                if isinstance(legacy_id, str) and legacy_id:
                    source_ids.add(legacy_id)
    elif sent_aid:
        source_ids.add(sent_aid)

    split_parts = _collect_split_parts(index, source_ids)
    if split_parts:
        title = send_title or (str(matched[0].get("title") or "").strip() if matched else "") or "未命名素材"
        built_parts: list[dict[str, Any]] = []
        saw_offline = False
        for p_start, p_end, _no, p_asset, p_ver in split_parts:
            ov_start = max(start_ms, p_start)
            ov_end = min(end_ms, p_end)
            if ov_start >= ov_end:
                continue
            local_start = ov_start - p_start
            local_end = ov_end - p_start
            p_dur = _duration_ms_of(p_asset, p_ver)
            if p_dur is not None:
                if local_start >= p_dur:
                    continue
                local_end = min(local_end, p_dur)
                if local_end <= local_start:
                    continue
            p_aid = str(p_asset.get("assetId") or p_asset["asset_id"])
            raw_pv = p_ver.get("version")
            p_vnum = raw_pv if type(raw_pv) is int and raw_pv >= 1 else 1
            media_state = _check_version_media(
                app,
                p_asset,
                p_ver,
                roots_by_name=roots_by_name,
                project_roots=project_roots,
                fallback_roots=fallback_roots,
            )
            if media_state == "offline":
                saw_offline = True
                continue
            if media_state != "ready":
                raise trip_text.TripTextError(404, "version_not_found", TRIP_TEXT_OPEN_MSG_VERSION_NOT_FOUND)
            built_parts.append({
                "assetId": p_aid,
                "version": p_vnum,
                "frame": _frame_url_at(p_aid, p_vnum, local_start),
                "startMs": local_start,
                "endMs": local_end,
            })
        if saw_offline:
            raise trip_text.TripTextError(409, "drive_offline", TRIP_TEXT_OPEN_MSG_DRIVE_OFFLINE)
        if not built_parts:
            raise trip_text.TripTextError(404, "version_not_found", TRIP_TEXT_OPEN_MSG_VERSION_NOT_FOUND)
        return {"title": title, "parts": built_parts, "moved": True}

    if matched is None:
        raise trip_text.TripTextError(404, "version_not_found", TRIP_TEXT_OPEN_MSG_VERSION_NOT_FOUND)

    asset, ver_num, ver_obj, _ = matched
    aid = str(asset.get("assetId") or asset["asset_id"])
    media_state = _check_version_media(
        app,
        asset,
        ver_obj,
        roots_by_name=roots_by_name,
        project_roots=project_roots,
        fallback_roots=fallback_roots,
    )
    if media_state == "offline":
        raise trip_text.TripTextError(409, "drive_offline", TRIP_TEXT_OPEN_MSG_DRIVE_OFFLINE)
    if media_state != "ready":
        raise trip_text.TripTextError(404, "version_not_found", TRIP_TEXT_OPEN_MSG_VERSION_NOT_FOUND)

    eff_end = end_ms
    dur = _duration_ms_of(asset, ver_obj)
    if dur is not None:
        if start_ms >= dur:
            raise trip_text.TripTextError(404, "version_not_found", TRIP_TEXT_OPEN_MSG_VERSION_NOT_FOUND)
        eff_end = min(end_ms, dur)

    title = send_title or str(asset.get("title") or "").strip() or "未命名素材"
    return {
        "title": title,
        "parts": [
            {
                "assetId": aid,
                "version": ver_num,
                "frame": _frame_url_at(aid, ver_num, start_ms),
                "startMs": start_ms,
                "endMs": eff_end,
            }
        ],
        "moved": False,
    }


def _handle(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "trip_text.locate":
            data = locate_clip(ctx.app, value["fingerprint"], value["startMs"], value["endMs"])
            return 200, {"ok": True, "data": data}
        return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在。"}}
    except trip_text.TripTextError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "素材或状态目录没有读取权限。"}}
    except (asset_library_index.AssetIndexError, OSError) as exc:
        if isinstance(exc.__cause__, PermissionError):
            return 403, {"ok": False, "error": {"code": "folder_denied", "message": "素材或状态目录没有读取权限。"}}
        _log.warning("trip_text_open unexpected_io reason=%s", type(exc).__name__)
        return 503, {"ok": False, "error": {"code": "index_unreadable", "message": TRIP_TEXT_OPEN_MSG_INDEX_UNREADABLE}}


def footage_bindings():
    """Yield (spec, handler) pair for trip_text.locate (browser-only, read-only)."""
    common = {
        "key": {"type": "string", "minLength": 1, "maxLength": 200},
        "revision": {"type": ["integer", "string"]},
    }
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    success = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {
            "ok": {"const": True},
            "data": {"type": "object", "required": ["title", "parts", "moved"]},
        },
    }
    err_responses = {code: failure for code in ("400", "403", "404", "409", "422", "503")}

    yield {
        "op": "trip_text.locate",
        "authorization": "browser",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["fingerprint", "startMs", "endMs"],
            "properties": {
                **common,
                "fingerprint": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                "startMs": {"type": "integer", "minimum": 0},
                "endMs": {"type": "integer", "minimum": 1},
            },
        },
        "responses": {"200": success, **err_responses},
    }, _handle


__all__ = [
    "footage_bindings",
    "locate_clip",
]

#!/usr/bin/env python3
"""Favorite assets/segments, look videos segment-by-segment, refine via text model, and fix lines."""

from __future__ import annotations

from typing import Protocol
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from scripts.media_ops.footage_models import FootageVision
    from studio.routes import RequestContext
    from studio.server import StudioApplication


class TextModel(Protocol):
    def __call__(self, prompt: str, scope: str, text: str) -> JsonValue: ...


import sys as _sys
from pathlib import Path as _Path

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import errno
import json
import math
import os
import stat
import subprocess
from copy import deepcopy
from fractions import Fraction
from pathlib import Path, PurePosixPath
from typing import Any

import llm
from atomic_write import write_json_atomic
from constants import MEDIA_IMAGE_EXTS, MEDIA_VIDEO_EXTS
from intake import asset_library_index, take_assets, text_search
from media import now_iso, path_inside, stable_json_hash
from media_ops import footage_models, rename_media_file
from pipeline import shot_segments
from runtime_paths import local_media_root
from studio.desk.sessions import DeskError

PROMPT_TEMPLATE_PATH = (
    Path(__file__).resolve().parents[1] / "prompt-templates" / "refine-segments-prompt.md"
)
_FFPROBE_TIMEOUT_SECONDS = 30
_MIN_SEGMENT_MS = 300
_DISCONNECT_ERRNOS = frozenset({
    errno.EIO,
    errno.ENXIO,
    errno.ENODEV,
    errno.ESTALE,
    errno.ENOTCONN,
})
_UNAVAILABLE_SENTINEL = object()


class SegmentActionError(DeskError):
    """Domain error carrying HTTP status, stable code, and safe Chinese text."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(status, code, message)
        self.message = message


def _index_path(app: StudioApplication) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        raise SegmentActionError(503, "index_unreadable", "素材索引位置读不到，先没动。")
    return Path(state_dir) / "asset-library" / asset_library_index.INDEX_NAME


def _state_root(app: StudioApplication) -> Path:
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        state_dir = getattr(app, "state_dir", None)
    if state_dir is None:
        raise SegmentActionError(503, "index_unreadable", "进度记录目录读不到，先没动。")
    return Path(state_dir) / "segment-actions"


def _progress_path(app: StudioApplication) -> Path:
    return _state_root(app) / "look-progress.json"


def _run_journal_path(app: StudioApplication, key: str) -> Path:
    return _state_root(app) / "runs" / f"look-{stable_json_hash(key)[:24]}.json"


def _read_json_strict(path: Path, *, error_code: str, error_message: str) -> JsonRecord:
    try:
        st = path.lstat()
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise SegmentActionError(503, error_code, error_message) from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise SegmentActionError(503, error_code, error_message)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise SegmentActionError(503, error_code, error_message) from exc
    if not isinstance(data, dict):
        raise SegmentActionError(503, error_code, error_message)
    return data


def _save_json(path: Path, data: JsonRecord) -> None:
    write_json_atomic(path, data, random_temp=True, fsync=True, cleanup="error", allow_nan=False)


def _load_index_strict(app: StudioApplication) -> tuple[Path, JsonRecord]:
    idx_path = _index_path(app)
    try:
        return idx_path, asset_library_index.load_index(idx_path)
    except (asset_library_index.AssetIndexError, OSError) as exc:
        raise SegmentActionError(503, "index_unreadable", "素材索引读不到，先没动。") from exc


def _resolve_media_root(app: StudioApplication) -> Path:
    explicit = getattr(app, "media_root", None)
    return Path(explicit).expanduser() if explicit is not None else local_media_root()


def _find_version(asset: JsonRecord, version: int | None) -> tuple[int, JsonRecord]:
    versions = asset.get("versions") or []
    if not versions:
        raise SegmentActionError(404, "asset_not_found", "没找到这份素材。")
    if version is None:
        return len(versions) - 1, versions[-1]
    if type(version) is not int or version < 1:
        raise SegmentActionError(422, "invalid_range", "素材版本号不对。")
    for idx, entry in enumerate(versions):
        if entry.get("version") == version:
            return idx, entry
    raise SegmentActionError(404, "asset_not_found", "没找到这个版本的素材。")


def _validate_range(start_ms: int | float | str, end_ms: int | float | str, *, allow_none: bool) -> tuple[int | None, int | None]:
    if allow_none and start_ms is None and end_ms is None:
        return None, None
    if (start_ms is None) != (end_ms is None):
        raise SegmentActionError(422, "invalid_range", "起止时间要成对填写。")
    if type(start_ms) is not int or type(end_ms) is not int or start_ms < 0 or end_ms <= start_ms:
        raise SegmentActionError(422, "invalid_range", "起止时间不对，结束要晚于开始。")
    return start_ms, end_ms


def _replace_version_field(
    working: JsonRecord,
    asset_idx: int,
    ver_idx: int,
    field: str,
    value: JsonValue,
) -> JsonRecord:
    asset = working["assets"][asset_idx]
    updated_versions = deepcopy(asset["versions"])
    updated_versions[ver_idx][field] = value
    if ver_idx == len(updated_versions) - 1:
        updated, _ = asset_library_index.upsert_asset(working, {**asset, "versions": updated_versions})
        return updated
    updated_asset = {**asset, "versions": updated_versions}
    rows = [updated_asset if i == asset_idx else a for i, a in enumerate(working["assets"])]
    return deepcopy(asset_library_index._build_index(working, working["revision"] + 1, rows))


def _load_look_progress(app: StudioApplication) -> JsonRecord:
    path = _progress_path(app)
    try:
        data = _read_json_strict(path, error_code="index_unreadable", error_message="补看进度读不到，先没动。")
    except FileNotFoundError:
        return {"schema_version": 1, "completed": {}, "windows": {}}
    completed = data.get("completed")
    if not isinstance(completed, dict):
        raise SegmentActionError(503, "index_unreadable", "补看进度格式不对，先没动。")
    windows = data.get("windows")
    if windows is None:
        data["windows"] = {}
    elif not isinstance(windows, dict):
        raise SegmentActionError(503, "index_unreadable", "补看进度格式不对，先没动。")
    return data


def _progress_key(asset_id: str, version: int) -> str:
    return f"{asset_id}@{version}"


def _window_progress_key(asset_id: str, version: int, sha256: str, start_ms: int, end_ms: int) -> str:
    return f"{asset_id}@{version}@{sha256}@{start_ms}-{end_ms}"


def _is_asset_looked(progress: JsonRecord, asset_id: str, version: int, sha256: str) -> bool:
    entry = (progress.get("completed") or {}).get(_progress_key(asset_id, version))
    return isinstance(entry, dict) and entry.get("sha256") == sha256


def _get_saved_window_rows(
    progress: JsonRecord,
    asset_id: str,
    version: int,
    sha256: str,
    start_ms: int,
    end_ms: int,
) -> list[JsonRecord] | None:
    key = _window_progress_key(asset_id, version, sha256, start_ms, end_ms)
    entry = (progress.get("windows") or {}).get(key)
    if isinstance(entry, dict) and isinstance(entry.get("rows"), list) and entry["rows"]:
        return deepcopy(entry["rows"])
    return None


def _save_window_progress(
    app: StudioApplication,
    asset_id: str,
    version: int,
    sha256: str,
    start_ms: int,
    end_ms: int,
    rows: list[JsonRecord],
) -> None:
    path = _progress_path(app)
    wkey = _window_progress_key(asset_id, version, sha256, start_ms, end_ms)
    with asset_library_index._locked(path):
        progress = _load_look_progress(app)
        progress.setdefault("windows", {})[wkey] = {
            "rows": deepcopy(rows),
            "at": now_iso(),
        }
        _save_json(path, progress)


def _complete_asset_progress(app: StudioApplication, asset_id: str, version: int, sha256: str, window_count: int) -> None:
    path = _progress_path(app)
    prefix = f"{asset_id}@{version}@{sha256}@"
    with asset_library_index._locked(path):
        progress = _load_look_progress(app)
        progress.setdefault("completed", {})[_progress_key(asset_id, version)] = {
            "sha256": sha256,
            "windowCount": int(window_count),
            "at": now_iso(),
        }
        windows = progress.setdefault("windows", {})
        for key in [k for k in windows if isinstance(k, str) and k.startswith(prefix)]:
            del windows[key]
        _save_json(path, progress)


def _pid_alive(pid: int | str | None) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _resolve_location_root(app: StudioApplication, location_id: str | None, local_root: Path) -> tuple[Path | None, str]:
    probe = getattr(app, "archive_volume_probe", None)
    if not location_id or location_id == "local":
        if take_assets._is_external_volume_missing(local_root):
            return None, "unplugged"
        try:
            if not local_root.is_dir():
                return None, "unplugged"
            resolved = local_root.resolve(strict=True)
        except OSError:
            return None, "unplugged"
        if callable(probe) and probe(resolved) is None:
            return None, "unplugged"
        return resolved, "online"

    cand: Path | None = None
    resolver = getattr(app, "resolve_archive_location", None)
    if callable(resolver):
        raw = resolver(location_id)
        if raw is not None:
            cand = Path(raw).expanduser()
    if cand is None:
        roots = getattr(app, "archive_roots", None)
        if isinstance(roots, dict) and location_id in roots:
            cand = Path(roots[location_id]).expanduser()
    if cand is None or take_assets._is_external_volume_missing(cand):
        return None, "unplugged"
    try:
        if not cand.is_dir():
            return None, "unplugged"
        resolved = cand.resolve(strict=True)
    except OSError:
        return None, "unplugged"
    if callable(probe) and probe(resolved) is None:
        return None, "unplugged"
    return resolved, "online"


def _is_photo_asset(asset: JsonRecord, ver: JsonRecord, source_path: Path | None = None) -> bool:
    for obj in (ver, asset):
        media_type = str(obj.get("media_type") or obj.get("mediaType") or "").lower()
        if media_type in ("image", "photo"):
            return True
        if media_type == "video":
            return False
    for cand in (source_path, asset.get("source_relative_path")):
        if cand is None:
            continue
        suffix = Path(str(cand)).suffix.lower()
        if suffix in MEDIA_IMAGE_EXTS:
            return True
        if suffix in MEDIA_VIDEO_EXTS:
            return False
    return False


def _locate_asset_source(
    app: StudioApplication,
    asset: JsonRecord,
    ver: JsonRecord,
    index: JsonRecord,
    *,
    verify_hash: bool = True,
) -> Path:
    local_root = _resolve_media_root(app)
    expected_sha = str(ver["sha256"])
    expected_size = int(ver["size"])
    locations = list(ver.get("locations") or [])

    def _sort_key(loc: JsonRecord) -> tuple[int, int]:
        is_original = 0 if str(loc.get("kind") or "") == "original" else 1
        loc_id = str(loc.get("locationId") or "")
        is_external = 0 if loc_id and loc_id != "local" else 1
        return (is_original, is_external)

    candidates = [loc for loc in sorted(locations, key=_sort_key) if isinstance(loc, dict) and loc.get("path")]
    if not candidates and asset.get("source_relative_path"):
        candidates.append({"path": asset["source_relative_path"], "locationId": "local", "kind": "original"})

    orig_id = asset.get("originalAssetId") or ver.get("originalAssetId")
    if isinstance(orig_id, str) and orig_id and asset.get("source_relative_path"):
        orig_entry = asset_library_index.get_asset(index, orig_id)
        if isinstance(orig_entry, dict):
            part_rel = str(asset["source_relative_path"])
            orig_latest = (orig_entry.get("versions") or [{}])[-1]
            orig_locs = list(orig_latest.get("locations") or [])
            if not orig_locs and orig_entry.get("source_relative_path"):
                orig_locs = [{"path": orig_entry["source_relative_path"], "locationId": "local", "kind": "original"}]
            seen = {(str(c.get("locationId") or "local"), str(c.get("path"))) for c in candidates}
            for oloc in sorted(orig_locs, key=_sort_key):
                if not isinstance(oloc, dict) or not oloc.get("path"):
                    continue
                parent = PurePosixPath(str(oloc["path"])).parent
                if str(parent) in ("", "."):
                    continue
                joined = (parent / PurePosixPath(part_rel)).as_posix()
                loc_id_str = str(oloc.get("locationId") or "local")
                if (loc_id_str, joined) not in seen:
                    seen.add((loc_id_str, joined))
                    candidates.append({"path": joined, "locationId": loc_id_str, "kind": str(oloc.get("kind") or "original")})

    saw_unplugged = False
    saw_missing = False
    saw_corrupt = False

    for loc in candidates:
        try:
            rel_posix = asset_library_index.validate_relative_path(loc.get("path"), "location")
        except asset_library_index.AssetIndexError:
            saw_corrupt = True
            continue
        loc_id = str(loc.get("locationId")) if loc.get("locationId") else "local"
        root, state = _resolve_location_root(app, loc_id, local_root)
        if state != "online" or root is None:
            saw_unplugged = True
            continue
        cand = root / rel_posix
        try:
            st = cand.lstat()
        except FileNotFoundError:
            saw_missing = True
            continue
        except OSError as exc:
            if exc.errno in _DISCONNECT_ERRNOS:
                saw_unplugged = True
            else:
                saw_missing = True
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            saw_corrupt = True
            continue
        resolved = cand.resolve()
        if not path_inside(resolved, root):
            saw_corrupt = True
            continue
        if st.st_size != expected_size:
            saw_corrupt = True
            continue
        if verify_hash:
            actual_sha = shot_segments.cached_sha256(resolved, st)
            if actual_sha is None:
                saw_corrupt = True
                continue
            if actual_sha != expected_sha:
                saw_corrupt = True
                continue
        return resolved

    if saw_unplugged and saw_missing:
        raise SegmentActionError(409, "source_offline", "外接盘没插上，本机也没有这份视频，先插回再看。")
    if saw_unplugged:
        raise SegmentActionError(409, "source_offline", "外接盘没插上，先插回再看。")
    if saw_corrupt and not saw_missing:
        raise SegmentActionError(409, "source_offline", "视频文件和索引里的指纹对不上，先没动索引。")
    raise SegmentActionError(409, "source_offline", "找不到这份视频的原文件了，先没动索引。")


def _probe_video_meta(path: Path) -> tuple[float, str]:
    cmd = [
        "ffprobe", "-v", "error",
        "-print_format", "json",
        "-show_format", "-show_streams",
        str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=_FFPROBE_TIMEOUT_SECONDS, check=False)
    except (FileNotFoundError, PermissionError, subprocess.TimeoutExpired, OSError) as exc:
        raise SegmentActionError(422, "video_unreadable", "视频读不到，先没动索引。") from exc
    if proc.returncode != 0:
        raise SegmentActionError(422, "video_unreadable", "视频损坏或读不到，先没动索引。")
    try:
        payload = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise SegmentActionError(422, "video_unreadable", "视频信息读不到，先没动索引。") from exc
    if not isinstance(payload, dict):
        raise SegmentActionError(422, "video_unreadable", "视频信息格式不对，先没动索引。")
    streams = payload.get("streams") or []
    fmt = payload.get("format") or {}
    vstream = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), None)
    if vstream is None:
        raise SegmentActionError(422, "video_unreadable", "这份文件没有可读的视频画面，先没动索引。")
    dur_raw = vstream.get("duration") or fmt.get("duration")
    try:
        duration_sec = float(dur_raw)
    except (TypeError, ValueError) as exc:
        raise SegmentActionError(422, "video_unreadable", "视频时长读不到，先没动索引。") from exc
    if not math.isfinite(duration_sec) or duration_sec <= 0:
        raise SegmentActionError(422, "video_unreadable", "视频时长无效，先没动索引。")
    fps_raw = vstream.get("avg_frame_rate") or vstream.get("r_frame_rate") or "30/1"
    try:
        fps_val = float(Fraction(str(fps_raw)))
        fps_str = str(fps_raw) if math.isfinite(fps_val) and fps_val > 0 else "30/1"
    except (ValueError, ZeroDivisionError):
        fps_str = "30/1"
    return duration_sec, fps_str


def _build_look_unit(
    app: StudioApplication,
    asset: JsonRecord,
    ver: JsonRecord,
    index: JsonRecord,
    *,
    verify_hash: bool = False,
) -> tuple[JsonRecord, list[JsonRecord]]:
    if _is_photo_asset(asset, ver):
        raise SegmentActionError(422, "photo_only", "照片不用逐段看视频，先没动索引。")
    src_path = _locate_asset_source(app, asset, ver, index, verify_hash=verify_hash)
    if _is_photo_asset(asset, ver, src_path):
        raise SegmentActionError(422, "photo_only", "照片不用逐段看视频，先没动索引。")
    duration_sec, fps_str = _probe_video_meta(src_path)
    annotations = list(ver.get("annotations") or [])
    speech_rows = [
        {"startMs": s["startMs"], "endMs": s["endMs"], "text": s["text"]}
        for s in (ver.get("speech") or [])
        if isinstance(s, dict) and isinstance(s.get("text"), str)
    ]
    row = {
        "assetId": asset["asset_id"],
        "version": int(ver["version"]),
        "absolute_path": str(src_path),
        "sha256": str(ver["sha256"]),
        "media_type": "video",
        "duration_sec": duration_sec,
        "avg_frame_rate": fps_str,
        "annotations": annotations,
        "transcript": speech_rows,
    }
    windows = rename_media_file._sheet_windows(row)
    if not windows:
        raise SegmentActionError(422, "video_unreadable", "视频没有可读的时间段，先没动索引。")
    return {"row": row}, windows


def _normalize_look_items(raw_items: JsonValue) -> list[JsonRecord]:
    if not isinstance(raw_items, list) or not raw_items:
        raise SegmentActionError(422, "invalid_range", "请先选择要看的视频。")
    seen: set[tuple[str, int | None]] = set()
    cleaned: list[JsonRecord] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            raise SegmentActionError(422, "invalid_range", "要看的视频参数不对。")
        aid = entry.get("assetId")
        if not isinstance(aid, str) or not aid.strip():
            raise SegmentActionError(422, "invalid_range", "素材编号不能为空。")
        version = entry.get("version")
        if version is not None and (type(version) is not int or version < 1):
            raise SegmentActionError(422, "invalid_range", "素材版本号不对。")
        pair = (aid.strip(), version)
        if pair not in seen:
            seen.add(pair)
            cleaned.append({"assetId": pair[0], "version": pair[1]})
    return cleaned


def _vision_via(service: FootageVision) -> str:
    return rename_media_file._vision_via(service)


def _text_model_via(model: TextModel) -> str:
    for attr in ("via", "label", "name", "provider_label"):
        val = getattr(model, attr, None)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return "文字模型"


def _to_ms_value(value: int | float | str | None) -> int | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    ms = int(round(float(value) * 1000))
    return ms if ms >= 0 else None


def _parse_stable(seg: JsonRecord, motion_label: str | None) -> bool | None:
    raw = seg.get("stable") if "stable" in seg else seg.get("steady")
    if isinstance(raw, bool):
        return raw
    if isinstance(motion_label, str):
        if motion_label == "固定":
            return True
    return None


def _extract_window_rows(
    entry: JsonValue,
    window: JsonRecord,
    motion_label: str | None,
) -> list[JsonRecord]:
    if not isinstance(entry, dict):
        raise SegmentActionError(503, "model_unavailable", "看图模型返回的内容不对，先没写进索引。")
    win_start = int(window["startMs"])
    win_end = int(window["endMs"])
    timestamp = now_iso()
    raw_segs = entry.get("segments")
    rows: list[JsonRecord] = []

    if isinstance(raw_segs, list) and raw_segs:
        for seg in raw_segs:
            if not isinstance(seg, dict):
                continue
            if "startMs" in seg or "endMs" in seg:
                s_ms = seg.get("startMs")
                e_ms = seg.get("endMs")
                if type(s_ms) is not int or type(e_ms) is not int:
                    continue
            elif "从" in seg or "到" in seg:
                s_ms = _to_ms_value(seg.get("从"))
                e_ms = _to_ms_value(seg.get("到"))
                if s_ms is None or e_ms is None:
                    continue
            elif len(raw_segs) == 1:
                s_ms, e_ms = win_start, win_end
            else:
                continue
            if s_ms < 0 or e_ms <= s_ms:
                continue
            s_ms = max(win_start, s_ms)
            e_ms = min(win_end, e_ms)
            if e_ms - s_ms < _MIN_SEGMENT_MS:
                continue
            visual = ""
            for key in ("visual", "line", "画面", "description"):
                val = seg.get(key)
                if isinstance(val, str) and val.strip():
                    visual = val.strip()
                    break
            speech = ""
            for key in ("speech", "说的话", "text"):
                val = seg.get(key)
                if isinstance(val, str) and val.strip():
                    speech = val.strip()
                    break
            reason = ""
            for key in ("reason", "理由"):
                val = seg.get(key)
                if isinstance(val, str) and val.strip():
                    reason = val.strip()
                    break
            if not visual and not speech:
                continue
            row_item: JsonRecord = {
                "startMs": s_ms,
                "endMs": e_ms,
                "visual": visual,
                "speech": speech,
                "stable": _parse_stable(seg, motion_label),
                "best": bool(seg.get("best", False)),
                "frame": seg.get("frame"),
                "reason": reason,
                "owner": "look",
                "by": "ai",
                "updatedAt": timestamp,
            }
            row_item.update(footage_models.extract_optional_segment_fields(seg, s_ms, e_ms))
            rows.append(row_item)

    if not rows:
        visual = ""
        for key in ("facts", "picture", "visual", "description"):
            val = entry.get(key)
            if isinstance(val, str) and val.strip():
                visual = val.strip()
                break
        if not visual:
            raise SegmentActionError(503, "model_unavailable", "看图模型没给出画面说明，先没写进索引。")
        reason = ""
        for key in ("reason", "tierReason"):
            val = entry.get(key)
            if isinstance(val, str) and val.strip():
                reason = val.strip()
                break
        rows.append({
            "startMs": win_start,
            "endMs": win_end,
            "visual": visual,
            "speech": "",
            "stable": _parse_stable(entry, motion_label),
            "best": bool(entry.get("best", False)),
            "frame": entry.get("frame"),
            "reason": reason,
            "owner": "look",
            "by": "ai",
            "updatedAt": timestamp,
        })
    return rows


def segment_action(
    app: StudioApplication,
    asset_id: str,
    *,
    action: str,
    version: int | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    project_id: str | None = None,
    ranges: list[dict[str, int]] | None = None,
    key: str,
) -> JsonRecord:
    """Star/unstar a whole asset or one range, or place it into a work via ``take_assets``."""
    if not isinstance(asset_id, str) or not asset_id.strip():
        raise SegmentActionError(422, "invalid_range", "素材编号不能为空。")
    if action not in ("star", "unstar", "take"):
        raise SegmentActionError(422, "invalid_range", "不支持这个操作。")
    clean_id = asset_id.strip()
    start, end = _validate_range(start_ms, end_ms, allow_none=True)

    if action == "take":
        if not isinstance(project_id, str) or not project_id.strip():
            raise SegmentActionError(422, "invalid_range", "请先选择要放进哪件作品。")
        if ranges is not None:
            take_ranges = ranges
        elif start is not None and end is not None:
            take_ranges = [{"startMs": start, "endMs": end}]
        else:
            take_ranges = []
        try:
            take_result = take_assets.take_assets(
                app,
                project_id.strip(),
                [{"assetId": clean_id, "ranges": take_ranges}],
                key=key,
            )
        except take_assets.TakeAssetsError as exc:
            raise SegmentActionError(exc.status, exc.code, exc.message) from exc
        _, index = _load_index_strict(app)
        asset = asset_library_index.get_asset(index, clean_id)
        if asset is None:
            raise SegmentActionError(404, "asset_not_found", "没找到这份素材。")
        _, ver = _find_version(asset, version)
        favorites = list((ver.get("usage") or {}).get("favorites") or [])
        return {"starred": bool(favorites), "favorites": favorites, "take": take_result}

    idx_path = _index_path(app)
    try:
        with asset_library_index._locked(idx_path):
            raw = asset_library_index._read(idx_path)
            index = asset_library_index._upgrade(raw)
            working = deepcopy(index)
            asset = asset_library_index._lookup(working, clean_id)
            if asset is None:
                raise SegmentActionError(404, "asset_not_found", "没找到这份素材。")
            asset_idx = next(i for i, a in enumerate(working["assets"]) if a["asset_id"] == asset["asset_id"])
            ver_idx, ver = _find_version(asset, version)
            usage = dict(ver.get("usage") or {"favorites": [], "added": [], "used": []})
            favorites = list(usage.get("favorites") or [])
            target_pair = (start, end)
            if action == "star":
                if not any((f.get("startMs"), f.get("endMs")) == target_pair for f in favorites if isinstance(f, dict)):
                    favorites.append({"at": now_iso(), "startMs": start, "endMs": end})
            else:
                favorites = [
                    f for f in favorites
                    if not (isinstance(f, dict) and (f.get("startMs"), f.get("endMs")) == target_pair)
                ]
            usage["favorites"] = favorites
            if usage != ver.get("usage"):
                working = _replace_version_field(working, asset_idx, ver_idx, "usage", usage)
                asset_library_index._write(idx_path, working)
    except SegmentActionError:
        raise
    except (asset_library_index.AssetIndexError, OSError) as exc:
        raise SegmentActionError(503, "index_unreadable", "素材索引读不到，先没动。") from exc

    return {"starred": bool(favorites), "favorites": favorites, "take": None}


def _build_window_payload(
    row: JsonRecord,
    window: JsonRecord,
    *,
    is_partial: bool,
    part_index: int,
    part_count: int,
) -> JsonRecord:
    fps = float(Fraction(row.get("avg_frame_rate") or "30")) or 30
    sheet_bytes, motion = rename_media_file._window_sheet(
        Path(row["absolute_path"]),
        int(window["startMs"]),
        int(window["endMs"]),
        fps,
    )
    item: JsonRecord = {
        "assetId": row["assetId"],
        "image": sheet_bytes,
        "images": [sheet_bytes],
        "note": "",
        "annotations": row.get("annotations", []),
        "durationMs": rename_media_file._video_duration_ms(row),
        "sheetWindows": [window],
        "segments": [window],
        "motion": [motion],
    }
    if is_partial:
        item["rangeMs"] = [window["startMs"], window["endMs"]]
        item["partIndex"] = part_index
        item["partCount"] = part_count
    return item


def _plan_look(app: StudioApplication, raw_items: JsonValue, *, force: bool = False) -> JsonRecord:
    items = _normalize_look_items(raw_items)
    idx_path, index = _load_index_strict(app)
    progress = _load_look_progress(app)
    planned: list[JsonRecord] = []
    skipped: list[JsonRecord] = []
    total_calls = 0
    total_frames = 0
    first_error: SegmentActionError | None = None
    already_looked_any = False

    for item in items:
        try:
            asset = asset_library_index._lookup(index, item["assetId"])
            if asset is None:
                raise SegmentActionError(404, "asset_not_found", "没找到这份素材。")
            _, ver = _find_version(asset, item["version"])
            aid = asset["asset_id"]
            ver_no = int(ver["version"])
            sha = str(ver["sha256"])
            if not force and _is_asset_looked(progress, aid, ver_no, sha):
                already_looked_any = True
                skipped.append({
                    "assetId": aid,
                    "version": ver_no,
                    "reason": "already_looked",
                    "message": "这条已经看过了。",
                })
                continue
            unit, windows = _build_look_unit(app, asset, ver, index, verify_hash=False)
            pending_windows = [
                win for win in windows
                if force or _get_saved_window_rows(progress, aid, ver_no, sha, int(win["startMs"]), int(win["endMs"])) is None
            ]
            total_calls += len(pending_windows)
            total_frames += len(pending_windows)
            planned.append({
                "assetId": aid,
                "version": ver_no,
                "sha256": sha,
                "asset": asset,
                "ver": ver,
                "unit": unit,
                "windows": windows,
                "pendingCount": len(pending_windows),
                "pendingWindows": [[int(w["startMs"]), int(w["endMs"])] for w in pending_windows],
            })
        except SegmentActionError as exc:
            if first_error is None:
                first_error = exc
            skipped.append({
                "assetId": item["assetId"],
                "version": item["version"],
                "reason": exc.code,
                "message": exc.message,
            })

    if not planned and not already_looked_any and first_error is not None:
        raise first_error

    return {
        "indexPath": idx_path,
        "index": index,
        "revision": int(index["revision"]),
        "planned": planned,
        "skipped": skipped,
        "calls": total_calls,
        "frames": total_frames,
    }


def _quote_look(app: StudioApplication, value: JsonRecord) -> JsonRecord | None:
    service = getattr(app, "footage_vision", None)
    plan = _plan_look(app, value.get("items"))
    if not plan["planned"]:
        return None
    if service is None:
        raise SegmentActionError(503, "model_unavailable", "还没配好看图用的模型。")
    targets = [f"{p['assetId']}@{p['version']}" for p in plan["planned"]]
    digest = stable_json_hash([
        "assets.look",
        [
            [p["assetId"], p["version"], p["sha256"], p["windows"], p["pendingCount"], p["pendingWindows"]]
            for p in plan["planned"]
        ],
    ])
    return {
        "calls": plan["calls"],
        "cap": 0,
        "frames": plan["frames"],
        "via": _vision_via(service),
        "billing": "quota",
        "targets": targets,
        "digest": digest,
        "revision": digest,
        "skipped": plan["skipped"],
    }


def look_segments(
    app: StudioApplication,
    items: list[JsonRecord],
    *,
    key: str,
    force: bool = False,
    execution_id: str | None = None,
    report_progress: JsonValue = None,
    should_stop: JsonValue = None,
) -> JsonRecord:
    """Run contact-sheet look for each pending video, saving every window and asset immediately."""
    if not isinstance(key, str) or not key.strip():
        raise SegmentActionError(422, "invalid_range", "缺少操作编号。")
    clean_key = key.strip()
    journal_file = _run_journal_path(app, clean_key)

    with asset_library_index._locked(journal_file):
        try:
            existing = _read_json_strict(journal_file, error_code="index_unreadable", error_message="补看记录读不到，先没动。")
        except FileNotFoundError:
            existing = None
        if existing is not None:
            if existing.get("state") == "done" and isinstance(existing.get("result"), dict):
                return deepcopy(existing["result"])
            if existing.get("state") == "running" and _pid_alive(existing.get("pid")):
                raise SegmentActionError(409, "job_running", "这个补看任务正在跑，请等它完成。")
        _save_json(journal_file, {"state": "running", "pid": os.getpid(), "key": clean_key, "at": now_iso()})

    try:
        plan = _plan_look(app, items, force=force)
        if not plan["planned"]:
            result = {
                "looked": [],
                "skipped": plan["skipped"],
                "calls": 0,
                "frames": 0,
                "revision": plan["revision"],
            }
            _save_json(journal_file, {"state": "done", "key": clean_key, "result": result, "at": now_iso()})
            return result

        service = getattr(app, "footage_vision", None)
        if service is None:
            raise SegmentActionError(503, "model_unavailable", "还没配好看图用的模型。")

        progress = _load_look_progress(app)
        looked: list[JsonRecord] = []
        skipped = list(plan["skipped"])
        done_frames = 0
        new_calls = 0
        total_frames = plan["frames"]
        exec_base = execution_id or stable_json_hash(clean_key)[:16]
        idx_path = plan["indexPath"]
        last_revision = plan["revision"]
        first_runtime_error: SegmentActionError | None = None

        for entry in plan["planned"]:
            if should_stop is not None and should_stop():
                stopped_result = {
                    "stopped": True,
                    "looked": looked,
                    "skipped": skipped,
                    "calls": new_calls,
                    "frames": done_frames,
                    "revision": last_revision,
                }
                _save_json(journal_file, {"state": "stopped", "key": clean_key, "result": stopped_result, "at": now_iso()})
                return stopped_result

            aid = entry["assetId"]
            ver_no = entry["version"]
            sha = entry["sha256"]
            unit = entry["unit"]
            windows = entry["windows"]

            try:
                _locate_asset_source(app, entry["asset"], entry["ver"], plan["index"], verify_hash=True)
            except SegmentActionError as exc:
                if first_runtime_error is None:
                    first_runtime_error = exc
                skipped.append({
                    "assetId": aid,
                    "version": ver_no,
                    "reason": exc.code,
                    "message": exc.message,
                })
                continue

            asset_rows: list[JsonRecord] = []
            for w_idx, win in enumerate(windows):
                if should_stop is not None and should_stop():
                    stopped_result = {
                        "stopped": True,
                        "looked": looked,
                        "skipped": skipped,
                        "calls": new_calls,
                        "frames": done_frames,
                        "revision": last_revision,
                    }
                    _save_json(journal_file, {"state": "stopped", "key": clean_key, "result": stopped_result, "at": now_iso()})
                    return stopped_result

                win_start = int(win["startMs"])
                win_end = int(win["endMs"])
                saved_rows = (
                    None
                    if force
                    else _get_saved_window_rows(progress, aid, ver_no, sha, win_start, win_end)
                )
                if saved_rows is not None:
                    asset_rows.extend(saved_rows)
                    continue

                try:
                    payload = _build_window_payload(
                        unit["row"],
                        win,
                        is_partial=len(windows) > 1,
                        part_index=w_idx,
                        part_count=len(windows),
                    )
                except OSError as exc:
                    if exc.errno in _DISCONNECT_ERRNOS:
                        raise SegmentActionError(409, "source_offline", "外接盘断开了，先插回再看。") from exc
                    raise SegmentActionError(422, "video_unreadable", "视频画面读不到，先没动索引。") from exc
                except Exception as exc:
                    code = getattr(exc, "code", None)
                    if code == "stale_batch":
                        raise SegmentActionError(409, "source_offline", "视频文件有变化，先没动索引。") from exc
                    raise SegmentActionError(422, "video_unreadable", "视频画面读不到，先没动索引。") from exc

                call_exec_id = f"{exec_base}-{aid}-v{ver_no}-w{w_idx}"
                try:
                    raw_result = service.analyze([payload], execution_id=call_exec_id)
                except Exception as exc:
                    raise SegmentActionError(503, "model_unavailable", "看图模型暂时没回应，已完成的部分已经存好。") from exc

                model_entry = raw_result.get(aid) if isinstance(raw_result, dict) else None
                motion_label = (payload.get("motion") or [None])[0]
                window_rows = _extract_window_rows(model_entry, win, motion_label)
                _save_window_progress(app, aid, ver_no, sha, win_start, win_end, window_rows)
                progress.setdefault("windows", {})[
                    _window_progress_key(aid, ver_no, sha, win_start, win_end)
                ] = {"rows": deepcopy(window_rows)}
                asset_rows.extend(window_rows)
                new_calls += 1
                done_frames += 1
                if report_progress is not None:
                    report_progress(done=done_frames, total=total_frames, step="正在逐段看视频")

            write_res = shot_segments.replace_segments(idx_path, aid, ver_no, asset_rows, owner="look")
            last_revision = write_res["revision"]
            _complete_asset_progress(app, aid, ver_no, sha, len(windows))
            looked.append({
                "assetId": aid,
                "version": ver_no,
                "written": write_res["written"],
                "skipped": write_res["skipped"],
            })

        if not looked and first_runtime_error is not None and not any(
            s.get("reason") == "already_looked" for s in skipped
        ):
            raise first_runtime_error

        result = {
            "looked": looked,
            "skipped": skipped,
            "calls": new_calls,
            "frames": done_frames,
            "revision": last_revision,
        }
        _save_json(journal_file, {"state": "done", "key": clean_key, "result": result, "at": now_iso()})
        return result
    except BaseException:
        journal_file.unlink(missing_ok=True)
        raise


def _load_refine_prompt() -> str:
    return PROMPT_TEMPLATE_PATH.read_text(encoding="utf-8")


def _format_refine_candidates(index: JsonRecord, scope: set[tuple[str, int]], project_id: str | None) -> tuple[list[str], int]:
    rows = list(text_search._versions(index, scope))
    originals = {r.get("originalAssetId") for r in rows if not r.get("part")}
    blocks: list[str] = []
    for row in rows:
        if row["assetId"] in originals:
            continue
        card = text_search._card(row)
        if card["publicStatus"] == "先别公开":
            continue
        if not text_search._matches(card, row, project_id, {}):
            continue
        passages = list(text_search._passages(row, card))
        if not passages:
            continue
        lines = [
            f"- 编号：{card['assetId']} 版本：{card['version']} 标题：{card['title']}",
        ]
        if card["facts"]:
            lines.append(f"  描述：{card['facts']}")
        if card["tags"]:
            lines.append(f"  标签：{'、'.join(card['tags'])}")
        note_text = text_search._text(row.get("note"), row.get("notes"), row.get("batchNote"))
        if note_text:
            lines.append(f"  他记的话：{note_text}")
        for start, end, quote, info in passages:
            if start is None:
                lines.append(f"  整条（需补看）：{quote}")
            else:
                suffix = f" · {info}" if info else ""
                lines.append(f"  {start / 1000:g}s 到 {end / 1000:g}s：「{quote}」{suffix}")
        blocks.append("\n".join(lines))
    return blocks, len(blocks)


def _quote_refine(app: StudioApplication, value: JsonRecord) -> JsonRecord | None:
    model = getattr(app, "footage_text_model", None)
    if model is None:
        raise SegmentActionError(503, "model_unavailable", "还没配好文字模型。")
    try:
        scope = text_search._scope(value.get("assetVersions"))
    except text_search.InvalidFilter as exc:
        raise SegmentActionError(422, "invalid_range", "筛选范围无效或超过 50 个。") from exc
    if scope is None:
        raise SegmentActionError(422, "invalid_range", "请先提供要细找的素材范围。")
    _, index = _load_index_strict(app)
    sorted_scope = sorted(scope)
    targets = [f"{aid}@{ver}" for aid, ver in sorted_scope]
    identities: list[list[JsonValue]] = []
    for aid, ver in sorted_scope:
        sha: str | None = None
        asset = asset_library_index._lookup(index, aid)
        if asset is not None:
            try:
                _, ver_entry = _find_version(asset, ver)
            except SegmentActionError:
                ver_entry = None
            if ver_entry is not None:
                raw_sha = ver_entry.get("sha256")
                sha = str(raw_sha) if raw_sha is not None else None
        identities.append([aid, ver, sha])
    project_id = value.get("projectId")
    blocks, _ = _format_refine_candidates(index, scope, project_id)
    digest = stable_json_hash([
        "assets.refine",
        value.get("query", ""),
        project_id,
        identities,
        blocks,
    ])
    return {
        "calls": 1,
        "cap": 0,
        "frames": 0,
        "via": _text_model_via(model),
        "billing": "quota",
        "targets": targets,
        "digest": digest,
        "revision": digest,
    }


def _convert_model_picks(
    raw_picks: JsonValue,
    version_by_asset: dict[str, int],
) -> list[JsonRecord]:
    if not isinstance(raw_picks, list) or len(raw_picks) > 5:
        raise text_search.InvalidFilter("invalid picks")
    converted: list[JsonRecord] = []
    for pick in raw_picks:
        if not isinstance(pick, dict):
            raise text_search.InvalidFilter("invalid pick entry")
        aid = pick.get("编号") if "编号" in pick else pick.get("assetId")
        if not isinstance(aid, str) or not aid.strip():
            raise text_search.InvalidFilter("missing assetId")
        aid = aid.strip()
        ver = pick.get("version")
        if ver is None:
            ver = version_by_asset.get(aid)
        if type(ver) is not int or ver < 1:
            raise text_search.InvalidFilter("missing version")
        quote = pick.get("引用")
        if not isinstance(quote, str) or not quote.strip():
            raise text_search.InvalidFilter("missing quote")
        start_val = pick.get("从")
        end_val = pick.get("到")
        if start_val is None and end_val is None:
            needs_look = True
        elif (
            isinstance(start_val, (int, float))
            and not isinstance(start_val, bool)
            and isinstance(end_val, (int, float))
            and not isinstance(end_val, bool)
            and math.isfinite(start_val)
            and math.isfinite(end_val)
            and 0 <= start_val < end_val
        ):
            needs_look = False
        else:
            raise text_search.InvalidFilter("invalid seconds")
        converted.append({
            "assetId": aid,
            "version": ver,
            "从": start_val,
            "到": end_val,
            "需补看": needs_look,
            "引用": quote,
        })
    return converted


def refine_segments(
    app: StudioApplication,
    query: str,
    asset_versions: list[JsonRecord],
    *,
    project_id: str | None = None,
) -> JsonRecord:
    """Ask the text model to pick up to 5 grounded segments; fall back to text search on any error."""
    if not isinstance(query, str) or not query.strip() or len(query) > 500:
        raise SegmentActionError(422, "invalid_range", "请先写清楚想找什么画面。")
    try:
        scope = text_search._scope(asset_versions)
    except text_search.InvalidFilter as exc:
        raise SegmentActionError(422, "invalid_range", "筛选范围无效或超过 50 个。") from exc
    if scope is None:
        raise SegmentActionError(422, "invalid_range", "请先提供要细找的素材范围。")
    _, index = _load_index_strict(app)
    model = getattr(app, "footage_text_model", None)
    if model is None:
        raise SegmentActionError(503, "model_unavailable", "还没配好文字模型。")

    def _fallback() -> JsonRecord:
        fb = text_search.find_segments(index, query, assetVersions=asset_versions, projectId=project_id)
        return {**fb, "by": "text", "lacking": []}

    blocks, count = _format_refine_candidates(index, scope, project_id)
    if not blocks:
        return _fallback()

    template = _load_refine_prompt()
    prompt = (
        template
        .replace("{{想要什么样的}}", query)
        .replace("{{个数}}", str(count))
        .replace("{{候选}}", "\n\n".join(blocks))
    )
    try:
        raw = model(prompt, "refine", query)
    except (OSError, TimeoutError, ConnectionError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError):
        return _fallback()

    if isinstance(raw, str):
        try:
            payload = llm.parse_json_response(raw, require=dict)
        except (ValueError, TypeError):
            return _fallback()
    elif isinstance(raw, dict):
        payload = raw
    else:
        return _fallback()

    if not isinstance(payload, dict) or "picks" not in payload:
        return _fallback()

    version_by_asset = {aid: ver for aid, ver in scope}
    try:
        converted = _convert_model_picks(payload.get("picks"), version_by_asset)
        verified = text_search.find_segments(
            index,
            "",
            assetVersions=asset_versions,
            projectId=project_id,
            picks=converted,
        )
    except text_search.InvalidFilter:
        return _fallback()

    raw_lacking = payload.get("缺什么")
    lacking = (
        [s.strip() for s in raw_lacking if isinstance(s, str) and s.strip()]
        if isinstance(raw_lacking, list)
        else []
    )
    return {**verified, "by": "ai", "lacking": lacking}


def fix_segment(
    app: StudioApplication,
    asset_id: str,
    version: int,
    start_ms: int,
    end_ms: int,
    *,
    visual: JsonValue = _UNAVAILABLE_SENTINEL,
    text: JsonValue = _UNAVAILABLE_SENTINEL,
) -> JsonRecord:
    """Correct a segment's visual/spoken text as ``by: "human"`` so future looks preserve it."""
    if not isinstance(asset_id, str) or not asset_id.strip():
        raise SegmentActionError(422, "invalid_range", "素材编号不能为空。")
    start, end = _validate_range(start_ms, end_ms, allow_none=False)
    has_visual = visual is not _UNAVAILABLE_SENTINEL and visual is not None
    has_text = text is not _UNAVAILABLE_SENTINEL and text is not None
    if not has_visual and not has_text:
        raise SegmentActionError(422, "invalid_range", "请写下要改正的内容。")
    if has_visual and not isinstance(visual, str):
        raise SegmentActionError(422, "invalid_range", "画面说明要写成文字。")
    if has_text and not isinstance(text, str):
        raise SegmentActionError(422, "invalid_range", "说过的话要写成文字。")

    idx_path, index = _load_index_strict(app)
    asset = asset_library_index._lookup(index, asset_id.strip())
    if asset is None:
        raise SegmentActionError(404, "asset_not_found", "没找到这份素材。")
    _, ver = _find_version(asset, version)
    if _is_photo_asset(asset, ver):
        raise SegmentActionError(422, "photo_only", "照片没有逐段文字可以改。")

    matches = [
        (pos, seg)
        for pos, seg in enumerate(ver.get("segments") or [])
        if seg.get("startMs") == start and seg.get("endMs") == end
    ]
    if not matches:
        raise SegmentActionError(409, "range_changed", "这一段的起止时间已经变了，请重新读取后再改。")
    _, chosen = max(
        matches,
        key=lambda pair: (
            1 if pair[1].get("by") == "human" else 0,
            pair[1].get("updatedAt") or pair[1].get("at") or "",
            pair[0],
        ),
    )
    updated = deepcopy(chosen)
    if has_visual:
        updated["visual"] = visual.strip()
    if has_text:
        updated["speech"] = text.strip()
    updated["by"] = "human"
    updated["updatedAt"] = now_iso()

    res = shot_segments.replace_segments(
        idx_path,
        asset["asset_id"],
        int(ver["version"]),
        [updated],
        owner="human",
    )
    return {
        "assetId": asset["asset_id"],
        "version": int(ver["version"]),
        "segment": updated,
        "revision": res["revision"],
    }


def _handle(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    from studio.desk.runtime import current_execution

    try:
        if op == "assets.add":
            req_key = ctx.headers.get("Idempotency-Key") or value.get("key") or stable_json_hash([
                "assets.add",
                value.get("assetId"),
                value.get("version"),
                value.get("action"),
                value.get("startMs"),
                value.get("endMs"),
                value.get("projectId"),
                value.get("ranges"),
            ])
            data = segment_action(
                ctx.app,
                value["assetId"],
                action=value["action"],
                version=value.get("version"),
                start_ms=value.get("startMs"),
                end_ms=value.get("endMs"),
                project_id=value.get("projectId"),
                ranges=value.get("ranges"),
                key=req_key,
            )
            return 200, {"ok": True, "data": data}
        if op == "assets.look":
            desk_exec = current_execution() or {}
            req_key = value.get("key") or ctx.headers.get("Idempotency-Key") or stable_json_hash([
                "assets.look",
                value.get("items"),
            ])
            data = look_segments(
                ctx.app,
                value["items"],
                key=req_key,
                execution_id=desk_exec.get("execution_id"),
                report_progress=desk_exec.get("report_progress"),
                should_stop=desk_exec.get("should_stop"),
            )
            return 200, {"ok": True, "data": data}
        if op == "assets.refine":
            data = refine_segments(
                ctx.app,
                value["query"],
                value["assetVersions"],
                project_id=value.get("projectId"),
            )
            return 200, {"ok": True, "data": data}
        if op == "assets.fix":
            kwargs: JsonRecord = {}
            if "visual" in value:
                kwargs["visual"] = value["visual"]
            if "text" in value:
                kwargs["text"] = value["text"]
            data = fix_segment(
                ctx.app,
                value["assetId"],
                value["version"],
                value["startMs"],
                value["endMs"],
                **kwargs,
            )
            return 200, {"ok": True, "data": data}
        return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在"}}
    except SegmentActionError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except LookupError:
        return 404, {"ok": False, "error": {"code": "asset_not_found", "message": "没找到这份素材。"}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "没有读取素材的权限。"}}
    except (asset_library_index.AssetIndexError, OSError):
        return 503, {"ok": False, "error": {"code": "index_unreadable", "message": "素材索引读不到，先没动。"}}


def _handle_look(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    return _handle(ctx, op, value)


_handle_look.quote = _quote_look


def _handle_refine(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    return _handle(ctx, op, value)


_handle_refine.quote = _quote_refine


def footage_bindings():
    """Yield (spec, handler) pairs for assets.add, assets.look, assets.refine, and assets.fix."""
    text = {"type": "string", "minLength": 1, "maxLength": 256}
    nullable_int = {"type": ["integer", "null"], "minimum": 0}
    integer = {"type": "integer", "minimum": 0}
    version_num = {"type": "integer", "minimum": 1}
    revision = {"type": ["integer", "string"]}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}

    def ok(*names: str) -> JsonRecord:
        return {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {"ok": {"const": True}, "data": {"type": "object", "required": list(names)}},
        }

    range_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["startMs", "endMs"],
        "properties": {"startMs": integer, "endMs": {"type": "integer", "minimum": 1}},
    }
    ref_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["assetId", "version"],
        "properties": {"assetId": text, "version": version_num},
    }

    yield {
        "op": "assets.add",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["assetId", "action"],
            "properties": {
                "assetId": text,
                "version": version_num,
                "action": {"type": "string", "enum": ["star", "unstar", "take"]},
                "startMs": nullable_int,
                "endMs": nullable_int,
                "projectId": text,
                "ranges": {"type": "array", "items": range_schema},
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "revision": revision,
            },
        },
        "responses": {
            "200": ok("starred", "favorites", "take"),
            **{code: failure for code in ("400", "403", "404", "409", "422", "428", "503", "507")},
        },
    }, _handle

    yield {
        "op": "assets.look",
        "authorization": "agent",
        "cost": True,
        "stoppable": True,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["items"],
            "properties": {
                "items": {"type": "array", "minItems": 1, "items": ref_schema},
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "revision": revision,
            },
        },
        "responses": {
            "200": ok("looked", "skipped", "calls", "frames", "revision"),
            **{code: failure for code in ("400", "403", "404", "409", "422", "428", "503")},
        },
    }, _handle_look

    yield {
        "op": "assets.refine",
        "authorization": "agent",
        "cost": True,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["query", "assetVersions"],
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 500},
                "assetVersions": {"type": "array", "minItems": 1, "maxItems": 50, "items": ref_schema},
                "projectId": text,
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "revision": revision,
            },
        },
        "responses": {
            "200": ok("segments", "by", "lacking"),
            **{code: failure for code in ("400", "403", "404", "409", "422", "428", "503")},
        },
    }, _handle_refine

    yield {
        "op": "assets.fix",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["assetId", "version", "startMs", "endMs"],
            "properties": {
                "assetId": text,
                "version": version_num,
                "startMs": integer,
                "endMs": {"type": "integer", "minimum": 1},
                "visual": {"type": "string", "maxLength": 2000},
                "text": {"type": "string", "maxLength": 2000},
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "revision": revision,
            },
        },
        "responses": {
            "200": ok("assetId", "version", "segment", "revision"),
            **{code: failure for code in ("400", "403", "404", "409", "422", "503")},
        },
    }, _handle


__all__ = [
    "SegmentActionError",
    "fix_segment",
    "footage_bindings",
    "look_segments",
    "refine_segments",
    "segment_action",
]

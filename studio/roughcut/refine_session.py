"""Refine-session desk bindings: edit.show, edit.waves, cut.open, edit.export, edit.reset, edit.handoff."""
from __future__ import annotations

from datetime import datetime, timezone
import errno
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import quote
import xml.etree.ElementTree as ET

from studio.constants import SCENE_NAMES, SCRIPTS
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.roughcut.application import RoughcutService
    from studio.routes import RequestContext
    from studio.server import StudioApplication


if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from bridge.openclaw_product_contract import ProductContractError
from edit_backends import handoff_pack
from edit_backends.editors import concat_adapter, kdenlive_adapter, kdenlive_readback, relink_sources
from edit_backends.editors.kdenlive_render import timeline_tractor
from edit_backends.interface import BackendError
from intake import project_usage
from media import file_sha256
import runtime_paths
from scripts.atomic_write import atomic_write_text, write_json_atomic
from video_tools.video_candidate import waveform_peaks

from studio._project_paths import ProjectStoreError
from studio.desk.editor_choice import editor_choice as _store_editor_choice
from studio.roughcut.application import for_application
from studio.roughcut.desk_steps import desk_steps
from studio.roughcut.export_ticket import (
    ExportTicketError,
    _issued_headless_exports,
    _live_studio_origin,
    fail_export,
    issue_export,
    receive_export,
    tickets_for,
)
from studio.roughcut.film_store import clone_or_copy
from studio.roughcut.store import RoughcutError, safe_path

logger = logging.getLogger(__name__)

_DEFAULT_MODE_REL = Path(".photo-content-os") / "concat-embed" / "mode.json"
MODE_PATH: Path | None = None
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ROUGH_BUSY_STATUSES = frozenset({"queued", "running", "stopping"})
_EXPORT_TIMEOUT_SECONDS = 300.0
_OPEN_WAIT_SECONDS = 8.0
_AUTO_OPEN_POLL_SECONDS = 0.05
_AUTO_OPEN_MAX_WAIT_SECONDS = 180.0

_EDITOR_NAMES = {
    "concat": "Concat",
    "otio_kdenlive": "Kdenlive",
    "chatcut": "ChatCut",
    "openchatcut": "OpenChatCut",
    "openfilm": "OpenFilm",
}
_HANDOFF_EDITORS = ("otio_kdenlive", "chatcut", "openchatcut")
_HANDOFF_TARGETS = ("otio_kdenlive", "chatcut", "openchatcut", "list", "note")
_KDENLIVE_APP_BINARY = Path("/Applications/kdenlive.app/Contents/MacOS/kdenlive")

_locks_guard = threading.Lock()
_open_locks: dict[str, threading.RLock] = {}
_open_state_guard = threading.Lock()
_opening_tasks: dict[str, dict[str, Any]] = {}
_open_errors: dict[str, dict[str, Any]] = {}
_auto_open_guard = threading.Lock()
_auto_open_jobs: set[str] = set()
_export_guard = threading.Lock()
_active_exports: dict[str, tuple[threading.Thread, str]] = {}
_export_errors: dict[str, dict[str, Any]] = {}
_source_check_guard = threading.Lock()
_source_check_cache: dict[tuple[str, str, str], dict[str, Any]] = {}
_digest_cache_guard = threading.Lock()
_digest_cache: dict[tuple[str, int, int, int], str] = {}
_waves_guard = threading.Lock()
_waves_jobs: dict[str, dict[str, Any]] = {}
_AMBIENCE_WAVES_FILE = "ambience-waves.json"
_AMBIENCE_PEAKS_PER_SEC = 4
_AMBIENCE_PEAKS_MAX = 400


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso(raw: str) -> datetime | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _project_key(app: StudioApplication, project_id: str) -> str:
    return f"{Path(app.store.state_dir).resolve()}::{project_id}"


def _is_opening_active(app: StudioApplication, project_id: str) -> bool:
    key = _project_key(app, project_id)
    with _open_state_guard:
        task = _opening_tasks.get(key)
        return task is not None and not task["done"].is_set()


def _opening_view(app: StudioApplication, project_id: str) -> JsonRecord | None:
    key = _project_key(app, project_id)
    with _open_state_guard:
        task = _opening_tasks.get(key)
        if task is None or task["done"].is_set():
            return None
        return {"startedAt": task["startedAt"]}


def _open_error_view(app: StudioApplication, project_id: str) -> JsonRecord | None:
    key = _project_key(app, project_id)
    with _open_state_guard:
        err = _open_errors.get(key)
        return dict(err) if err is not None else None


def _set_open_error(app: StudioApplication, project_id: str, code: str, message: str) -> None:
    key = _project_key(app, project_id)
    with _open_state_guard:
        _open_errors[key] = {"code": code, "message": message, "at": _now_iso()}


def _clear_open_error(app: StudioApplication, project_id: str) -> None:
    key = _project_key(app, project_id)
    with _open_state_guard:
        _open_errors.pop(key, None)


def _finish_opening_task(
    app: StudioApplication,
    project_id: str,
    task: JsonRecord,
    result: tuple[int, JsonRecord],
) -> None:
    key = _project_key(app, project_id)
    with _open_state_guard:
        task["result"] = result
        if result[0] == 200:
            _open_errors.pop(key, None)
        else:
            err = (result[1] or {}).get("error") or {}
            _open_errors[key] = {
                "code": str(err.get("code") or "editor_unavailable"),
                "message": str(err.get("message") or "没法打开剪辑软件，请再试一次"),
                "at": _now_iso(),
            }
        if _opening_tasks.get(key) is task:
            _opening_tasks.pop(key, None)
        task["done"].set()


def _record_export_error(export_id: str, code: str, message: str) -> None:
    if not export_id:
        return
    with _export_guard:
        _export_errors[export_id] = {"code": code, "message": message, "at": _now_iso()}


def _active_export_thread_id(key: str) -> str | None:
    with _export_guard:
        entry = _active_exports.get(key)
        if entry is None:
            return None
        thread, export_id = entry
        if thread.is_alive():
            return export_id
        return None


def _volume_missing_reason(path: Path) -> dict[str, str]:
    parts = path.parts
    name = parts[2] if len(parts) >= 3 and parts[0] == "/" and parts[1] == "Volumes" else (path.name or str(path))
    return {"code": "volume_missing", "message": f"素材在移动硬盘「{name}」上，插上再试"}


def _file_sig(path: Path) -> tuple[str, int | None, int | None]:
    """Return ('ok', size, mtime_ns), ('missing', None, None), ('volume_missing', None, None), or ('unreadable', None, None)."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        if relink_sources._is_external_volume_missing(path):
            return "volume_missing", None, None
        return "missing", None, None
    except OSError:
        return "unreadable", None, None
    if stat.S_ISLNK(st.st_mode):
        try:
            target_st = path.stat()
        except FileNotFoundError:
            if relink_sources._is_external_volume_missing(path):
                return "volume_missing", None, None
            return "missing", None, None
        except OSError:
            return "unreadable", None, None
        if not stat.S_ISREG(target_st.st_mode):
            return "unreadable", None, None
        return "ok", int(target_st.st_size), int(target_st.st_mtime_ns)
    if not stat.S_ISREG(st.st_mode):
        return "unreadable", None, None
    return "ok", int(st.st_size), int(st.st_mtime_ns)


def _project_and_receipt_paths(project_dir: Path, editor: str) -> tuple[Path, Path]:
    if editor == "concat":
        outer = project_dir.parent if project_dir.name == concat_adapter._PROJECT else project_dir
        return outer / concat_adapter._PROJECT / "concat.json", outer / concat_adapter._RECEIPT
    return project_dir / "timeline.kdenlive", project_dir / "render-result.json"


def _read_light_concat_sources(project_dir: Path) -> tuple[list[JsonRecord] | None, dict[str, str] | None]:
    outer = project_dir.parent if project_dir.name == concat_adapter._PROJECT else project_dir
    receipt_path = outer / concat_adapter._RECEIPT
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None, {"code": "project_unreadable", "message": "工程收据读不到，先没去读工程"}
    if not isinstance(receipt, dict) or receipt.get("editor_backend") != "concat":
        return None, {"code": "project_unreadable", "message": "工程收据格式不对，先没去读工程"}
    raw_sources = receipt.get("sources")
    if not isinstance(raw_sources, list) or not raw_sources:
        return [], None
    entries: list[dict[str, Any]] = []
    for item in raw_sources:
        if not isinstance(item, dict):
            continue
        raw_path = item.get("path")
        if not isinstance(raw_path, str) or not raw_path:
            continue
        sha = item.get("sha256") if isinstance(item.get("sha256"), str) and item["sha256"] else None
        size = item.get("size") if type(item.get("size")) is int and item["size"] >= 0 else None
        entries.append({"path": raw_path, "sha256": sha, "size": size})
    return entries, None


def _read_light_kdenlive_sources(project_dir: Path) -> tuple[list[JsonRecord] | None, dict[str, str] | None]:
    directory = project_dir.expanduser()
    project = directory / "timeline.kdenlive"
    try:
        raw = project.read_bytes()
    except OSError:
        return None, {"code": "project_unreadable", "message": "工程文件读不到，先没去读工程"}
    if len(raw) > 10_000_000 or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        return None, {"code": "project_unreadable", "message": "工程文件内容不对，先没去读工程"}
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return None, {"code": "project_unreadable", "message": "工程文件读不懂，先没去读工程"}

    plan: dict[str, Any] = {}
    plan_path = directory / "render-plan.json"
    if plan_path.exists():
        try:
            loaded_plan = json.loads(plan_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None, {"code": "project_unreadable", "message": "工程计划读不到，先没去读工程"}
        if isinstance(loaded_plan, dict):
            plan = loaded_plan

    if plan.get("doc_type") == "edl_audio_kdenlive_plan":
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in plan.get("inputs") or []:
            if not isinstance(item, dict) or item.get("role") not in ("edl_media", "prepared_audio"):
                continue
            raw_path = item.get("path")
            if not isinstance(raw_path, str) or not raw_path or raw_path in seen:
                continue
            seen.add(raw_path)
            sha = item.get("sha256") if isinstance(item.get("sha256"), str) and item["sha256"] else None
            size = item.get("size") if type(item.get("size")) is int and item["size"] >= 0 else None
            entries.append({"path": raw_path, "sha256": sha, "size": size})
        return entries, None

    originals: dict[Path, dict[str, Any]] = {}
    for item in plan.get("inputs") or []:
        if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"]:
            try:
                originals[Path(item["path"]).expanduser().resolve()] = item
            except OSError:
                pass
    nodes = {n.get("id"): n for n in root if n.get("id")}
    try:
        sequence = timeline_tractor(root)
    except Exception:
        return None, {"code": "project_unreadable", "message": "工程时间线读不懂，先没去读工程"}

    base_root = Path(root.get("root") or directory)
    entries = []
    seen_paths: set[str] = set()
    visited_ids: set[str] = set()

    def _walk(node: ET.Element) -> None:
        nid = node.get("id")
        if nid:
            if nid in visited_ids:
                return
            visited_ids.add(nid)
        if node.tag == "tractor":
            for track in node.findall("track"):
                if track.get("hide") in ("video", "both"):
                    continue
                child = nodes.get(track.get("producer") or "")
                if child is not None:
                    _walk(child)
        elif node.tag == "playlist":
            for item in node:
                if item.tag != "entry":
                    continue
                producer = nodes.get(item.get("producer") or "")
                if producer is None or producer.tag not in ("producer", "chain"):
                    continue
                res = None
                for prop in producer.findall("property"):
                    if prop.get("name") == "resource":
                        res = (prop.text or "").strip()
                        break
                if not res:
                    continue
                p = Path(res).expanduser()
                try:
                    resolved = (base_root / p).resolve() if not p.is_absolute() else p.resolve()
                except OSError:
                    continue
                key = str(resolved)
                if key in seen_paths:
                    continue
                seen_paths.add(key)
                meta = originals.get(resolved) or {}
                sha = meta.get("sha256") if isinstance(meta.get("sha256"), str) and meta["sha256"] else None
                size = meta.get("size") if type(meta.get("size")) is int and meta["size"] >= 0 else None
                entries.append({"path": key, "sha256": sha, "size": size})

    _walk(sequence)
    return entries, None


def _read_light_sources(project_dir: Path, editor: str) -> tuple[list[JsonRecord] | None, dict[str, str] | None]:
    kind = str(editor or "").strip().lower()
    if kind == "concat":
        return _read_light_concat_sources(project_dir)
    if kind in ("kdenlive", "otio_kdenlive"):
        return _read_light_kdenlive_sources(project_dir)
    return None, {"code": "project_unreadable", "message": "不认识的剪辑器类型，先没去读工程"}


def _usage_maps_light(
    workspace: Path,
) -> tuple[dict[Path, JsonRecord], dict[tuple[str, int], list[Path]], dict[str, str] | None]:
    try:
        _, usage_doc = project_usage.load_material_usage(workspace)
    except project_usage.UsageUnreadable:
        return {}, {}, {"code": "project_unreadable", "message": "作品素材清单读不到，先没去读工程"}
    by_path: dict[Path, dict[str, Any]] = {}
    by_sha_size: dict[tuple[str, int], list[Path]] = {}
    for item in usage_doc.get("items") or []:
        if not isinstance(item, dict):
            continue
        rel = item.get("relPath")
        if not isinstance(rel, str) or not rel:
            continue
        try:
            full = (workspace / rel).resolve()
        except OSError:
            continue
        by_path[full] = item
        sha = item.get("sha256")
        size = item.get("size")
        if isinstance(sha, str) and sha and type(size) is int and size >= 0:
            by_sha_size.setdefault((sha, size), []).append(full)
    return by_path, by_sha_size, None


def _light_check_sources(
    project_dir: Path,
    *,
    editor: str,
    workspace: Path,
) -> tuple[list[str], bool, dict[str, str] | None]:
    """Stat-only source check using receipt/project paths and material-usage.json (never spawns Concat or hashes)."""
    entries, err = _read_light_sources(project_dir, editor)
    if err is not None:
        return [], False, err
    if not entries:
        return [], False, None

    by_path, by_sha_size, usage_err = _usage_maps_light(workspace)
    if usage_err is not None:
        return [], False, usage_err

    missing: list[str] = []
    for entry in entries:
        try:
            resolved = Path(entry["path"]).expanduser().resolve()
        except OSError:
            return [], False, {"code": "project_unreadable", "message": "素材路径读不懂，先没去读工程"}
        usage_item = by_path.get(resolved)
        expected_sha = entry.get("sha256") or (
            usage_item.get("sha256") if usage_item and isinstance(usage_item.get("sha256"), str) else None
        )
        expected_size = entry.get("size")
        if expected_size is None and usage_item and type(usage_item.get("size")) is int and usage_item["size"] >= 0:
            expected_size = usage_item["size"]

        state, actual_size, _ = _file_sig(resolved)
        if state == "volume_missing":
            return [], False, _volume_missing_reason(resolved)
        if state == "unreadable":
            return [], False, {"code": "project_unreadable", "message": "素材文件读不到，先没去读工程"}
        if state == "ok":
            if expected_size is not None and actual_size != expected_size:
                if resolved.name not in missing:
                    missing.append(resolved.name)
            continue

        moved_ok = False
        if isinstance(expected_sha, str) and expected_sha and expected_size is not None:
            for cand in by_sha_size.get((expected_sha, expected_size), ()):
                c_state, c_size, _ = _file_sig(cand)
                if c_state == "volume_missing":
                    return [], False, _volume_missing_reason(cand)
                if c_state == "unreadable":
                    return [], False, {"code": "project_unreadable", "message": "素材文件读不到，先没去读工程"}
                if c_state == "ok" and c_size == expected_size:
                    moved_ok = True
                    break
        if not moved_ok and resolved.name not in missing:
            missing.append(resolved.name)

    return missing, True, None


def _source_check_cache_key(app: StudioApplication, project_id: str, project_dir: Path) -> tuple[str, str, str]:
    return (str(Path(app.store.state_dir).resolve()), project_id, str(project_dir.resolve()))


def _collect_cached_media_paths(
    project_dir: Path,
    editor: str,
    check: JsonRecord | None = None,
) -> list[Path]:
    paths: list[Path] = []
    seen: set[str] = set()

    def _add(raw: JsonValue) -> None:
        if not isinstance(raw, str) or not raw:
            return
        try:
            resolved = Path(raw).expanduser().resolve()
        except OSError:
            return
        s = str(resolved)
        if s not in seen:
            seen.add(s)
            paths.append(resolved)

    entries, _ = _read_light_sources(project_dir, editor)
    for entry in entries or []:
        _add(entry.get("path"))
    if isinstance(check, dict):
        for group in ("missing", "moved", "ambiguous"):
            for item in check.get(group) or []:
                if not isinstance(item, dict):
                    continue
                _add(item.get("from"))
                _add(item.get("to"))
                for cand in item.get("candidates") or []:
                    _add(cand)
    return paths


def _record_source_check_cache(
    app: StudioApplication,
    project_id: str,
    project_dir: Path,
    editor: str,
    *,
    missing: list[str],
    check: JsonRecord | None = None,
) -> None:
    proj_file, receipt_file = _project_and_receipt_paths(project_dir, editor)
    media_paths = _collect_cached_media_paths(project_dir, editor, check)
    payload = {
        "project_file_sig": _file_sig(proj_file),
        "receipt_sig": _file_sig(receipt_file),
        "media_sigs": {str(p): _file_sig(p) for p in media_paths},
        "missing": list(missing),
    }
    key = _source_check_cache_key(app, project_id, project_dir)
    with _source_check_guard:
        _source_check_cache[key] = payload


def _invalidate_source_check_cache(app: StudioApplication, project_id: str, project_dir: Path) -> None:
    key = _source_check_cache_key(app, project_id, project_dir)
    with _source_check_guard:
        _source_check_cache.pop(key, None)


def _lookup_source_check_cache(
    app: StudioApplication,
    project_id: str,
    project_dir: Path,
    editor: str,
) -> list[str] | None:
    key = _source_check_cache_key(app, project_id, project_dir)
    with _source_check_guard:
        entry = _source_check_cache.get(key)
    if entry is None:
        return None
    proj_file, receipt_file = _project_and_receipt_paths(project_dir, editor)
    p_sig = _file_sig(proj_file)
    r_sig = _file_sig(receipt_file)
    if p_sig[0] in ("unreadable", "volume_missing") or r_sig[0] in ("unreadable", "volume_missing"):
        return None
    if p_sig != entry["project_file_sig"] or r_sig != entry["receipt_sig"]:
        return None
    for raw_path, expected_sig in entry["media_sigs"].items():
        cur_sig = _file_sig(Path(raw_path))
        if cur_sig[0] in ("unreadable", "volume_missing") or cur_sig != expected_sig:
            return None
    return list(entry["missing"])


def _failure(status: int, code: str, message: str) -> tuple[int, JsonRecord]:
    return status, {"ok": False, "error": {"code": code, "message": message}}


def _ok(status: int, data: JsonRecord) -> tuple[int, JsonRecord]:
    return status, {"ok": True, "data": data}


def _open_lock_for(app: StudioApplication, project_id: str) -> threading.RLock:
    key = f"{Path(app.store.state_dir).resolve()}::{project_id}"
    with _locks_guard:
        lock = _open_locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _open_locks[key] = lock
        return lock


def _app_build_digest(app_path: Path) -> str | None:
    """Return cached SHA-256 hex digest of the target app executable, or None if unreadable."""
    try:
        resolved = app_path.expanduser().resolve(strict=True)
    except OSError:
        return None
    binary = resolved / "Contents" / "MacOS" / "concat"
    target = binary if binary.is_file() else (resolved if resolved.is_file() else None)
    if target is None:
        return None
    try:
        st = target.stat()
    except OSError:
        return None
    cache_key = (str(target), int(st.st_size), int(st.st_mtime_ns), int(st.st_ino))
    with _digest_cache_guard:
        cached = _digest_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        digest_hex = file_sha256(target)
    except OSError:
        return None
    with _digest_cache_guard:
        _digest_cache[cache_key] = digest_hex
    return digest_hex


def _embed_mode_info() -> tuple[str, Path | None]:
    """Read concat-embed/mode.json strictly; anything invalid falls back to dual."""
    path = MODE_PATH if MODE_PATH is not None else (Path.home() / _DEFAULT_MODE_REL)
    try:
        st = os.lstat(path)
    except OSError:
        return "dual", None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return "dual", None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return "dual", None
    if not isinstance(data, dict) or data.get("mode") != "embedded":
        return "dual", None
    raw_app = data.get("app")
    expected_digest = data.get("buildDigest")
    if (
        not isinstance(raw_app, str)
        or not raw_app.strip()
        or not isinstance(expected_digest, str)
        or not _SHA256_RE.match(expected_digest.strip().lower())
    ):
        return "dual", None
    app_path = Path(raw_app.strip()).expanduser()
    actual_digest = _app_build_digest(app_path)
    if actual_digest is None or actual_digest != expected_digest.strip().lower():
        return "dual", None
    return "embedded", app_path.resolve()


def window_mode() -> str:
    """Return 'embedded' only when mode.json matches the target app digest; otherwise 'dual'."""
    mode, _ = _embed_mode_info()
    return mode


def _get_editor_choice(app: StudioApplication, project_id: str) -> JsonRecord:
    hook = getattr(app, "_video_editor_choice", None)
    if callable(hook):
        return hook(project_id)
    return _store_editor_choice(app.store, project_id)


def _set_editor_choice(app: StudioApplication, project_id: str, value: JsonRecord) -> JsonRecord:
    hook = getattr(app, "_video_editor_choice", None)
    if callable(hook):
        return hook(project_id, value)
    return _store_editor_choice(app.store, project_id, value)


def _project_open_state(project_dir: Path, editor: str) -> bool | None:
    if editor == "concat":
        return concat_adapter.project_open(project_dir)
    if editor == "otio_kdenlive":
        return kdenlive_adapter.project_open(project_dir)
    return False


def _studio_screen_url(app: StudioApplication, project_id: str) -> str | None:
    origin = _live_studio_origin(app)
    if not origin:
        return None
    return f"{origin}/#view=edit&projectId={quote(project_id, safe='')}"


def _headless_export_error(exc: Exception) -> tuple[str, str]:
    """Translate technical headless export errors to concise plain Chinese."""
    if isinstance(exc, subprocess.TimeoutExpired):
        return "export_timeout", "超过 5 分钟没导完，原来的草稿没有动，再试一次"
    if isinstance(exc, FileNotFoundError):
        return "missing_media", "素材找不到，原来的草稿没有动，检查后再试"
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return "no_space", "盘满了，腾出空间再试一次"
    text = str(exc)
    if any(tok in text for tok in ("concat_app_unavailable", "concat_app_not_executable", "concat_app_unreadable", "melt_unavailable")):
        return "editor_unavailable", "软件没装，先装好再导出"
    if "concat_timeout" in text or "timeout" in text.lower():
        return "export_timeout", "超过 5 分钟没导完，原来的草稿没有动，再试一次"
    if "no_space" in text or "enospc" in text.lower() or "no space" in text.lower():
        return "no_space", "盘满了，腾出空间再试一次"
    if any(tok in text for tok in ("concat_export_output_missing", "missing_media", "source_video_missing", "kdenlive_missing_media")):
        return "missing_media", "素材找不到，原来的草稿没有动，检查后再试"
    return "export_failed", "没导出来，原来的草稿没有动，再试一次"


def _inspect_headless_exports(app: StudioApplication, project_id: str) -> tuple[JsonRecord | None, list[JsonRecord]]:
    """Return (active_export, recovered_failures) for issued headless export tickets."""
    key = _project_key(app, project_id)
    my_pid = os.getpid()

    # Read tickets FIRST, then active thread: issuing a ticket and registering
    # _active_exports happen together under _export_guard, so this order never
    # mistakes a brand-new export for an orphaned ticket.
    try:
        issued = _issued_headless_exports(app, project_id)
    except ExportTicketError:
        active_thread_eid = _active_export_thread_id(key)
        if active_thread_eid is not None:
            return {"exportId": active_thread_eid, "startedAt": None}, []
        return None, []
    active_thread_eid = _active_export_thread_id(key)

    active: dict[str, Any] | None = None
    recovered: list[dict[str, Any]] = []
    for item in issued:
        eid = item["exportId"]
        owner_pid = item.get("pid")
        owner_alive = item.get("ownerAlive")
        if owner_pid == my_pid:
            if active_thread_eid == eid:
                if active is None:
                    active = {"exportId": eid, "startedAt": item.get("issuedAt")}
                continue
        elif owner_alive is True:
            if active is None:
                active = {"exportId": eid, "startedAt": item.get("issuedAt")}
            continue
        elif owner_alive is None:
            continue

        # Owner thread exited (same PID) or owner process died (other PID): recover as failed.
        with _export_guard:
            mem = dict(_export_errors[eid]) if eid in _export_errors else None
        code = mem["code"] if mem else "export_interrupted"
        message = mem["message"] if mem else "导出被打断了，再点一次"
        at = mem["at"] if mem else item.get("issuedAt")
        try:
            updated = fail_export(app, eid, code=code, message=message)
        except Exception:
            logger.warning("refine_session.fail_export_retry_failed export_id=%s", eid)
            recovered.append({
                "exportId": eid,
                "code": code,
                "message": message,
                "at": at,
            })
            continue
        if updated is None or updated.get("state") != "failed":
            continue
        recovered.append({
            "exportId": eid,
            "code": code,
            "message": message,
            "at": at,
        })

    return active, recovered


def _export_status_view(
    app: StudioApplication,
    project_id: str,
    tickets: list[JsonRecord],
) -> tuple[JsonRecord | None, JsonRecord | None, set[str]]:
    """Return (exporting, exportError, deadIssuedIds) derived from headless export tickets."""
    exporting, recovered = _inspect_headless_exports(app, project_id)
    dead_ids = {item["exportId"] for item in recovered}

    failures_by_id: dict[str, dict[str, Any]] = {}
    for item in tickets:
        if item.get("state") == "failed" and item.get("headless"):
            eid = item["exportId"]
            failures_by_id[eid] = {
                "exportId": eid,
                "message": item.get("errorMessage") or "没导出来，原来的草稿没有动，再试一次",
                "at": item.get("failedAt") or item.get("issuedAt"),
            }
    for rec in recovered:
        failures_by_id.setdefault(rec["exportId"], {
            "exportId": rec["exportId"],
            "message": rec["message"],
            "at": rec["at"],
        })

    latest_failure: dict[str, Any] | None = None
    latest_failure_dt: datetime | None = None
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    for fail in failures_by_id.values():
        dt = _parse_iso(fail.get("at"))
        sort_key = (dt or epoch, fail["exportId"])
        if latest_failure is None or sort_key > (latest_failure_dt or epoch, latest_failure["exportId"]):
            latest_failure = fail
            latest_failure_dt = dt

    latest_received_dt: datetime | None = None
    for item in tickets:
        if item.get("state") in ("received", "registered"):
            r_dt = _parse_iso(item.get("receivedAt"))
            if r_dt is not None and (latest_received_dt is None or r_dt > latest_received_dt):
                latest_received_dt = r_dt

    export_error: dict[str, Any] | None = None
    if latest_failure is not None:
        if latest_received_dt is not None and (latest_failure_dt is None or latest_received_dt > latest_failure_dt):
            export_error = None
        else:
            export_error = latest_failure
    return exporting, export_error, dead_ids


def _is_headless_export_active(app: StudioApplication, project_id: str) -> bool:
    active, _ = _inspect_headless_exports(app, project_id)
    return active is not None


def _editor_display_name(editor_id: str | None) -> str:
    return _EDITOR_NAMES.get(str(editor_id or ""), str(editor_id or "剪辑软件"))


def _format_mtime(mtime: float) -> str:
    return datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_project_and_workspace(app: StudioApplication, project_id: str) -> tuple[JsonRecord, Path | None]:
    project = app.store.get_project(project_id)
    workspace: Path | None = None
    try:
        ws = app.store.local_workspace_path(project_id)
        if ws.is_dir():
            workspace = ws
    except ProjectStoreError:
        workspace = None
    return project, workspace


def _locate_draft(
    workspace: Path | None,
    record: JsonRecord | None,
) -> tuple[JsonRecord | None, Path | None, Path | None, Path | None]:
    """Return (draft_published, attempt_dir, project_file, project_dir)."""
    if not isinstance(record, dict):
        return None, None, None, None
    draft_pub = record.get("draft_published")
    if not isinstance(draft_pub, dict):
        return None, None, None, None
    if workspace is None:
        return draft_pub, None, None, None
    artifact_id = draft_pub.get("project_artifact_id")
    index = draft_pub.get("artifact_index")
    if not isinstance(artifact_id, str) or not isinstance(index, dict):
        return draft_pub, None, None, None
    item = index.get(artifact_id)
    if not isinstance(item, dict):
        return draft_pub, None, None, None
    rel = item.get("relative_path")
    allowed = item.get("allowed_root")
    if not isinstance(rel, str) or not isinstance(allowed, str):
        return draft_pub, None, None, None
    try:
        project_file = safe_path(workspace / rel, workspace / allowed, "roughcut_inputs_stale")
        attempt_dir = (workspace / allowed).resolve()
    except (RoughcutError, OSError):
        return draft_pub, None, None, None
    return draft_pub, attempt_dir, project_file, project_file.parent


def _draft_changed_and_saved_at(
    draft_pub: JsonRecord | None,
    attempt_dir: Path | None,
    project_file: Path | None,
) -> tuple[bool, str | None]:
    """Compare project file against the draft-time receipt/stamp; never opens the editor."""
    if draft_pub is None or project_file is None:
        return False, None
    try:
        st = project_file.stat()
    except OSError:
        return False, None
    saved_at = _format_mtime(st.st_mtime)
    artifact_id = draft_pub.get("project_artifact_id")
    index = draft_pub.get("artifact_index") or {}
    item = index.get(artifact_id) if isinstance(artifact_id, str) else None

    if isinstance(item, dict) and isinstance(item.get("stamp"), list) and len(item["stamp"]) == 3:
        if [st.st_size, st.st_mtime_ns, st.st_ctime_ns] == item["stamp"]:
            return False, saved_at

    expected_sha: str | None = None
    if attempt_dir is not None:
        receipt_path = attempt_dir / "receipt.json"
        try:
            if receipt_path.is_file() and not receipt_path.is_symlink():
                receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                for art in receipt.get("artifacts") or []:
                    if isinstance(art, dict) and art.get("id") == artifact_id and isinstance(art.get("sha256"), str):
                        expected_sha = art["sha256"]
                        break
        except (OSError, ValueError, TypeError):
            expected_sha = None

    if expected_sha:
        cache_key = (str(project_file), int(st.st_size), int(st.st_mtime_ns), int(st.st_ino))
        with _digest_cache_guard:
            actual_sha = _digest_cache.get(cache_key)
        if actual_sha is None:
            try:
                actual_sha = file_sha256(project_file)
            except OSError:
                return False, saved_at
            with _digest_cache_guard:
                _digest_cache[cache_key] = actual_sha
        return actual_sha != expected_sha, saved_at

    if isinstance(item, dict) and isinstance(item.get("stamp"), list) and len(item["stamp"]) == 3:
        return [st.st_size, st.st_mtime_ns, st.st_ctime_ns] != item["stamp"], saved_at
    return False, saved_at


_STALE_BOARD_MESSAGE = "分镜改过了，先重新排一次"


def _uses_board(service: RoughcutService, record: JsonRecord | None, draft_pub: JsonRecord | None = None) -> bool:
    """True when the current arrangement or the saved draft follows the storyboard, not the music."""
    if isinstance(record, dict):
        if service._is_board_selection(record.get("selection")):
            return True
        published = record.get("published")
        pub_binding = published.get("binding") if isinstance(published, dict) else None
        if isinstance(pub_binding, dict) and pub_binding.get("mode") == "board":
            return True
        if draft_pub is None:
            draft_pub = record.get("draft_published")
    binding = draft_pub.get("binding") if isinstance(draft_pub, dict) else None
    return isinstance(binding, dict) and binding.get("mode") == "board"


def _retired_from_board(service: RoughcutService, record: JsonRecord | None) -> bool:
    """True when retired artifacts belong to a storyboard arrangement or a board-to-music switch."""
    if not isinstance(record, dict) or not record.get("retired_artifact_ids"):
        return False
    if _uses_board(service, record):
        return True
    job_id = record.get("job_id")
    if not isinstance(job_id, str) or not job_id:
        return False
    job = service.store.read_job(job_id)
    return isinstance(job, dict) and job.get("previous_mode") == "board"


def _board_inputs_stale(service: RoughcutService, project_id: str, record: JsonRecord | None) -> bool:
    if not isinstance(record, dict) or not service._is_board_selection(record.get("selection")):
        return False
    context = service._board_context(project_id)
    try:
        service._require_plan_current(record, context)
        return False
    except RoughcutError as exc:
        if exc.code == "roughcut_inputs_stale":
            return True
        raise


def _draft_stale(
    record: JsonRecord | None,
    draft_pub: JsonRecord | None,
    saved_choice: JsonRecord | None,
) -> bool:
    if not isinstance(record, dict) or not isinstance(draft_pub, dict):
        return False
    published = record.get("published")
    if not isinstance(published, dict):
        return True
    if draft_pub.get("plan_revision") != published.get("revision"):
        return True
    pub_binding = published.get("binding") if isinstance(published.get("binding"), dict) else {}
    draft_binding = draft_pub.get("binding") if isinstance(draft_pub.get("binding"), dict) else {}
    if draft_binding.get("mode") != pub_binding.get("mode"):
        return True
    if draft_binding.get("board_digest") != pub_binding.get("board_digest"):
        return True
    if draft_binding.get("edl_digest") != pub_binding.get("edl_digest"):
        return True
    if saved_choice is not None and isinstance(draft_pub.get("choice"), dict):
        if draft_pub["choice"] != saved_choice:
            return True
    return False


def _read_edl_from_attempt(attempt_dir: Path | None) -> JsonRecord | None:
    if attempt_dir is None:
        return None
    edl_path = attempt_dir / "06_edit_decision_list.json"
    try:
        if edl_path.is_file() and not edl_path.is_symlink():
            data = json.loads(edl_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
    except (OSError, ValueError, TypeError):
        return None
    return None


def _finite_number(value: JsonValue) -> float | None:
    if type(value) in (int, float) and math.isfinite(value):
        return float(value)
    return None


def _scene_label(raw: JsonValue) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or text == "unclassified":
        return None
    head = text.split("/", 1)[0].strip()
    if not head or head == "unclassified":
        return None
    if head == "sports-meet":
        return "运动会"
    if head in SCENE_NAMES:
        return SCENE_NAMES[head]
    if re.search(r"[\u4e00-\u9fff]", head):
        return head
    return None


def _positive_int(value: JsonValue) -> int | None:
    if type(value) is int and value > 0:
        return value
    if type(value) is float and math.isfinite(value) and value > 0 and value.is_integer():
        return int(value)
    return None


def _positive_number(value: JsonValue) -> int | float | None:
    if type(value) is int and value > 0:
        return value
    if type(value) is float and math.isfinite(value) and value > 0:
        return int(value) if value.is_integer() else round(value, 3)
    return None


def _read_json_dict(path: Path | None) -> JsonRecord | None:
    if path is None:
        return None
    try:
        if path.is_file() and not path.is_symlink():
            raw = json.loads(path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else None
    except (OSError, ValueError, TypeError):
        return None
    return None


def _load_song_peaks(music_root: Path | None, track_id: str) -> list[float] | None:
    """Read precomputed peaks.json for a track without spawning ffmpeg or reading audio."""
    if music_root is None or not isinstance(track_id, str):
        return None
    tid = track_id.strip()
    if not tid or "/" in tid or "\\" in tid or tid in (".", ".."):
        return None
    try:
        root_resolved = Path(music_root).resolve()
        folder = (root_resolved / tid).resolve()
        if folder.parent != root_resolved:
            return None
        peaks_path = folder / "peaks.json"
        if not peaks_path.is_file() or peaks_path.is_symlink():
            return None
        raw = json.loads(peaks_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(raw, list) or not raw:
        return None
    out: list[float] = []
    for item in raw:
        if type(item) not in (int, float) or not math.isfinite(item):
            return None
        out.append(float(item))
    return out


def _music_songs_from_plan(plan: JsonRecord | None, music_root: Path | None) -> list[JsonRecord]:
    """Build ordered music song entries with timeline spans and optional peaks from saved plan."""
    if not isinstance(plan, dict) or not isinstance(plan.get("songs"), list):
        return []
    songs: list[dict[str, Any]] = []
    for raw in plan["songs"]:
        if not isinstance(raw, dict):
            continue
        start = _finite_number(raw.get("start"))
        end = _finite_number(raw.get("end"))
        if start is None:
            start = 0.0
        if end is None or end <= start:
            continue
        offset = _finite_number(raw.get("offset"))
        if offset is None or offset < 0:
            offset = 0.0
        raw_dur = _finite_number(raw.get("duration_seconds"))
        if raw_dur is None:
            raw_dur = _finite_number(raw.get("duration"))
        if raw_dur is None and isinstance(raw.get("beat_map"), dict):
            raw_dur = _finite_number(raw["beat_map"].get("duration_seconds"))
        duration = raw_dur if (raw_dur is not None and raw_dur > 0) else None
        raw_title = raw.get("title")
        title = raw_title.strip() if isinstance(raw_title, str) and raw_title.strip() else "配乐"
        peaks = _load_song_peaks(music_root, raw.get("track_id"))
        songs.append({
            "title": title,
            "start": start,
            "end": end,
            "offset": offset,
            "duration": duration,
            "peaks": peaks,
        })
    return songs


def _spec_from_saved(
    record: JsonRecord | None,
    draft_pub: JsonRecord | None,
    attempt_dir: Path | None,
    project_file: Path | None = None,
) -> JsonRecord | None:
    """Read {width, height, fps} from saved project or plan JSON without spawning Concat."""
    candidates: list[dict[str, Any]] = []
    if project_file is not None and project_file.suffix.lower() == ".json":
        proj_doc = _read_json_dict(project_file)
        if isinstance(proj_doc, dict) and isinstance(proj_doc.get("project"), dict):
            candidates.append(proj_doc["project"])
    if attempt_dir is not None:
        receipt = _read_json_dict(attempt_dir / "concat" / concat_adapter._RECEIPT)
        if isinstance(receipt, dict):
            if isinstance(receipt.get("delivery_spec"), dict):
                candidates.append(receipt["delivery_spec"])
            candidates.append(receipt)
    published = record.get("published") if isinstance(record, dict) else None
    plan = published.get("plan") if isinstance(published, dict) else None
    if isinstance(plan, dict):
        for key in ("spec", "delivery_spec", "metrics"):
            if isinstance(plan.get(key), dict):
                candidates.append(plan[key])
        candidates.append(plan)
    edl = _read_edl_from_attempt(attempt_dir)
    if isinstance(edl, dict):
        if isinstance(edl.get("spec"), dict):
            candidates.append(edl["spec"])
        candidates.append(edl)
    if isinstance(draft_pub, dict) and isinstance(draft_pub.get("spec"), dict):
        candidates.append(draft_pub["spec"])

    width: int | None = None
    height: int | None = None
    fps: int | float | None = None
    for obj in candidates:
        if width is None:
            width = _positive_int(obj.get("width"))
        if height is None:
            height = _positive_int(obj.get("height"))
        if fps is None:
            fps = _positive_number(obj.get("fps"))
        if width is not None and height is not None and fps is not None:
            return {"width": width, "height": height, "fps": fps}
    return None


def _iter_audio_bed_rows(edl: JsonRecord | None) -> list[JsonRecord]:
    """Extract normalized audio bed rows matching edit.show ambience 1-to-1."""
    rows: list[dict[str, Any]] = []
    if not isinstance(edl, dict) or not isinstance(edl.get("audio_beds"), list):
        return rows
    for bed in edl["audio_beds"]:
        if not isinstance(bed, dict):
            continue
        b_start = _finite_number(bed.get("timeline_start_sec") if "timeline_start_sec" in bed else bed.get("start"))
        b_end = _finite_number(bed.get("timeline_end_sec") if "timeline_end_sec" in bed else bed.get("end"))
        if b_start is None or b_end is None or b_end <= b_start:
            continue
        raw_name = bed.get("name")
        if isinstance(raw_name, str) and raw_name.strip():
            b_name = raw_name.strip()
        else:
            raw_src = bed.get("source")
            b_name = Path(raw_src).name if isinstance(raw_src, str) and raw_src.strip() else "现场声"
        rows.append({
            "name": b_name,
            "start": b_start,
            "end": b_end,
            "bed": bed,
        })
    return rows


def _timeline_from_plan(
    record: JsonRecord | None,
    draft_pub: JsonRecord | None,
    attempt_dir: Path | None,
) -> tuple[list[JsonRecord], list[JsonRecord], JsonRecord | None, float, str | None, list[JsonRecord]]:
    """Return (clips, subtitles, music, duration, preview_url, ambience) from saved plan and draft artifacts."""
    published = record.get("published") if isinstance(record, dict) else None
    plan = published.get("plan") if isinstance(published, dict) else None
    edl = _read_edl_from_attempt(attempt_dir)

    thumb_by_shot: dict[str, str] = {}
    if isinstance(published, dict):
        for art in published.get("artifacts") or []:
            if (
                isinstance(art, dict)
                and art.get("kind") == "thumbnail"
                and isinstance(art.get("shot_id"), str)
                and isinstance(art.get("url"), str)
            ):
                thumb_by_shot[art["shot_id"]] = art["url"]

    preview_url: str | None = None
    for bucket in (draft_pub, published):
        if not isinstance(bucket, dict):
            continue
        for art in bucket.get("artifacts") or []:
            if isinstance(art, dict) and art.get("kind") == "preview" and isinstance(art.get("url"), str):
                preview_url = art["url"]
                break
        if preview_url:
            break

    edl_clips = edl.get("clips") if isinstance(edl, dict) and isinstance(edl.get("clips"), list) else []
    clips: list[dict[str, Any]] = []
    if isinstance(plan, dict) and isinstance(plan.get("clips"), list):
        for idx, clip in enumerate(plan["clips"]):
            if not isinstance(clip, dict):
                continue
            shot_id = str(clip.get("shot_id") or f"clip-{idx}")
            name = shot_id
            edl_clip = edl_clips[idx] if idx < len(edl_clips) and isinstance(edl_clips[idx], dict) else {}
            raw_src = edl_clip.get("source_file")
            if isinstance(raw_src, str) and raw_src:
                name = Path(raw_src).name
            scene = (
                _scene_label(clip.get("scene"))
                or _scene_label(edl_clip.get("scene"))
                or _scene_label(edl_clip.get("purpose"))
                or _scene_label(edl_clip.get("visual_need"))
            )
            raw_speed = _finite_number(clip.get("speed"))
            if raw_speed is None:
                raw_speed = _finite_number(edl_clip.get("speed"))
            speed = raw_speed if (raw_speed is not None and raw_speed > 0) else None
            gain_db: float | None = None
            for src_obj, keys in (
                (clip, ("gainDb", "gain_db")),
                (edl_clip, ("gainDb", "gain_db", "audio_gain_db")),
            ):
                for key in keys:
                    val = _finite_number(src_obj.get(key))
                    if val is not None:
                        gain_db = val
                        break
                if gain_db is not None:
                    break
            clips.append({
                "id": shot_id,
                "name": name,
                "frame": thumb_by_shot.get(shot_id),
                "start": float(clip.get("start") or 0.0),
                "end": float(clip.get("end") or 0.0),
                "scene": scene,
                "speed": speed,
                "gainDb": gain_db,
            })

    subtitles: list[dict[str, Any]] = []
    if isinstance(edl, dict) and isinstance(edl.get("captions"), list):
        for cue in edl["captions"]:
            if not isinstance(cue, dict):
                continue
            text = cue.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            subtitles.append({
                "text": text,
                "start": float(cue.get("start_sec") if "start_sec" in cue else cue.get("start") or 0.0),
                "end": float(cue.get("end_sec") if "end_sec" in cue else cue.get("end") or 0.0),
            })

    ambience: list[dict[str, Any]] = [
        {"name": row["name"], "start": row["start"], "end": row["end"]}
        for row in _iter_audio_bed_rows(edl)
    ]

    music: dict[str, Any] | None = None
    if isinstance(plan, dict) and isinstance(plan.get("songs"), list) and plan["songs"]:
        first = plan["songs"][0]
        if isinstance(first, dict) and isinstance(first.get("title"), str) and first["title"].strip():
            music = {"title": first["title"].strip()}

    duration = 0.0
    if isinstance(plan, dict) and isinstance(plan.get("metrics"), dict):
        raw_dur = plan["metrics"].get("duration_sec")
        if type(raw_dur) in (int, float) and math.isfinite(raw_dur) and raw_dur >= 0:
            duration = float(raw_dur)
    return clips, subtitles, music, duration, preview_url, ambience


def _capabilities_safe(service: RoughcutService, project_id: str, project: JsonRecord) -> JsonRecord | None:
    try:
        return service.capabilities(project_id, project=project)
    except Exception as exc:
        logger.warning("refine_session.capabilities_unreadable error=%s", type(exc).__name__)
        return None


def _editor_availability_from_caps(
    caps: JsonRecord | None,
    editor_id: str,
) -> tuple[bool, str | None]:
    name = _editor_display_name(editor_id)
    if caps is None:
        return False, f"检查不到 {name} 是否可用"
    for option in caps.get("editors") or []:
        if not isinstance(option, dict):
            continue
        choice = option.get("choice") or {}
        if choice.get("editor") == editor_id and choice.get("method") == "external":
            avail = option.get("availability") or {}
            cap = option.get("capability") or {}
            status = avail.get("status")
            if status == "absent":
                return False, f"没装 {name}"
            if status == "disconnected":
                return False, f"{name} 没连上"
            if status != "ready":
                return False, f"检查不到 {name} 是否可用"
            if not cap.get("can_generate"):
                return False, f"{name} 暂不支持直接生成这种工程"
            return True, None
    return False, f"没找到 {name} 的配置"


def _handoff_options(
    caps: JsonRecord | None,
    has_plan: bool,
) -> list[JsonRecord]:
    meta = (
        ("otio_kdenlive", "Kdenlive", "生成可编辑时间线并打开"),
        ("chatcut", "ChatCut", "交给 ChatCut 继续剪"),
        ("openchatcut", "OpenChatCut", "交给 OpenChatCut 继续剪"),
    )
    items: list[dict[str, Any]] = []
    for target, title, note in meta:
        available, reason = _editor_availability_from_caps(caps, target)
        items.append({
            "id": target,
            "title": title,
            "note": note,
            "available": available,
            "reason": reason,
        })
    items.append({
        "id": "list",
        "title": "剪辑清单",
        "note": "生成剪辑清单给任意软件",
        "available": has_plan,
        "reason": None if has_plan else "还没排好粗剪",
    })
    items.append({
        "id": "note",
        "title": "交接说明",
        "note": "查看手法与音乐时间码说明",
        "available": has_plan,
        "reason": None if has_plan else "还没排好粗剪",
    })
    return items


def _missing_names(check: JsonRecord) -> list[str]:
    names: list[str] = []
    for key in ("missing", "ambiguous"):
        for item in check.get(key) or []:
            if isinstance(item, dict) and isinstance(item.get("from"), str) and item["from"]:
                name = Path(item["from"]).name
                if name and name not in names:
                    names.append(name)
    return names


_JOB_UNREADABLE = object()


def _is_draft_job_active(service: RoughcutService, record: JsonRecord | None) -> str | object | None:
    if not isinstance(record, dict):
        return None
    job_id = record.get("job_id")
    if not isinstance(job_id, str) or not job_id:
        return None
    try:
        job = service.store.read_job(job_id)["public"]
    except (RoughcutError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        logger.warning("refine_session.draft_job_unreadable job=%s error=%s", job_id, type(exc).__name__)
        return _JOB_UNREADABLE
    if job.get("kind") == "draft" and job.get("status") in _ROUGH_BUSY_STATUSES:
        return job_id
    return None


def _read_draft_note_text(
    workspace: Path | None,
    record: JsonRecord | None,
    draft_pub: JsonRecord | None,
) -> str | None:
    if workspace is not None and isinstance(draft_pub, dict):
        guide_id = draft_pub.get("guide_artifact_id")
        index = draft_pub.get("artifact_index") or {}
        if isinstance(guide_id, str) and isinstance(index.get(guide_id), dict):
            item = index[guide_id]
            try:
                path = safe_path(workspace / item["relative_path"], workspace / item["allowed_root"], "roughcut_inputs_stale")
                if path.is_file():
                    return path.read_text(encoding="utf-8")
            except (RoughcutError, OSError):
                pass
    published = record.get("published") if isinstance(record, dict) else None
    plan = published.get("plan") if isinstance(published, dict) else None
    if not isinstance(plan, dict):
        return None
    lines = [
        "剪辑交接说明",
        "",
        f"镜头：{len(plan.get('clips') or [])} 个；总时长：{float((plan.get('metrics') or {}).get('duration_sec') or 0.0):.2f} 秒。",
        "",
    ]
    for idx, song in enumerate(plan.get("songs") or [], 1):
        if isinstance(song, dict):
            lines.append(f"第 {idx} 首 · {song.get('title') or '未命名曲目'}")
    return "\n".join(lines) + "\n"


def _verify_project_ownership(
    project_id: str,
    draft_pub: JsonRecord,
    project_dir: Path,
    editor: str,
) -> bool:
    expected_rev = (draft_pub.get("result") or {}).get("project_revision")
    if editor == "concat":
        try:
            _, receipt = concat_adapter._owned_project(project_dir)
        except BackendError:
            return False
        return (
            receipt.get("project_id") == project_id
            and receipt.get("project_revision") == expected_rev
        )
    if editor == "otio_kdenlive":
        receipt_path = project_dir / "render-result.json"
        if not (project_dir / "timeline.kdenlive").is_file() or not receipt_path.is_file():
            return False
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return False
        return (
            isinstance(receipt, dict)
            and receipt.get("editor_backend") == "otio_kdenlive"
            and receipt.get("project_id") == project_id
            and receipt.get("project_revision") == expected_rev
        )
    return False


def _open_kdenlive_project(project_dir: Path) -> JsonRecord:
    return kdenlive_adapter.Backend().open_for_refine(project_dir=project_dir)


def _open_editor_project(
    app: StudioApplication,
    service: RoughcutService,
    project_id: str,
    project: JsonRecord,
    workspace: Path,
    record: JsonRecord,
    draft_pub: JsonRecord,
    project_dir: Path,
    editor: str,
    choice: JsonRecord,
    *,
    relink_moves: JsonValue = None,
) -> tuple[int, JsonRecord]:
    mode, embed_app = _embed_mode_info()
    if _uses_board(service, record, draft_pub) and _draft_stale(record, draft_pub, choice):
        return _failure(409, "cut_not_ready", _STALE_BOARD_MESSAGE)
    try:
        if _board_inputs_stale(service, project_id, record):
            return _failure(409, "cut_not_ready", _STALE_BOARD_MESSAGE)
    except RoughcutError:
        return _failure(503, "editor_unavailable", "分镜状态暂时读不到，先没打开")
    is_open = _project_open_state(project_dir, editor)
    if is_open is None:
        return _failure(503, "editor_unavailable", "工程锁读不懂，先没打开")

    def _opener(*, project_dir: Path) -> JsonRecord:
        if editor == "concat":
            studio_url = _studio_screen_url(app, project_id) if mode == "embedded" else None
            target_app = embed_app if (mode == "embedded" and embed_app is not None) else None
            return concat_adapter.Backend().open_for_refine(
                project_dir=project_dir,
                app=target_app,
                studio_url=studio_url,
            )
        if editor == "otio_kdenlive":
            return _open_kdenlive_project(project_dir)
        raise BackendError("editor_unsupported")

    # Already open: focus existing window without re-running relink or launching a second copy.
    if is_open is True:
        try:
            _opener(project_dir=project_dir)
        except Exception as exc:
            logger.warning("refine_session.focus_failed editor=%s error=%s", editor, type(exc).__name__)
            return _failure(503, "editor_unavailable", f"切不到 {_editor_display_name(editor)} 窗口，请手动切过去")
        return _ok(200, {"opened": True, "alreadyOpen": True, "window": mode})

    # Verify editor binary availability before inspecting/opening.
    caps = _capabilities_safe(service, project_id, project)
    avail, reason = _editor_availability_from_caps(caps, editor)
    if not avail:
        return _failure(503, "editor_unavailable", f"{reason or '剪辑软件暂不可用'}，先装好再打开")

    # Backfill fingerprints for older Concat projects before checking sources.
    try:
        relink_sources.remember_sources(project_dir, editor=editor, workspace=workspace)
    except Exception as exc:
        logger.warning("refine_session.remember_sources_failed editor=%s error=%s", editor, type(exc).__name__)

    # Check source health before opening.
    try:
        check = relink_sources.check_sources(project_dir, editor=editor, workspace=workspace)
    except relink_sources.RelinkError as exc:
        _invalidate_source_check_cache(app, project_id, project_dir)
        if exc.code in ("missing_media", "ambiguous_source"):
            return _failure(409, exc.code, exc.message)
        return _failure(503, "editor_unavailable", exc.message)

    ambiguous_names = [
        Path(item["from"]).name
        for item in (check.get("ambiguous") or [])
        if isinstance(item, dict) and isinstance(item.get("from"), str)
    ]
    if ambiguous_names:
        _record_source_check_cache(app, project_id, project_dir, editor, missing=_missing_names(check), check=check)
        return _failure(409, "ambiguous_source", f"找到不止一份相同的素材，先没打开：{'、'.join(dict.fromkeys(ambiguous_names))}")

    missing_names = [
        Path(item["from"]).name
        for item in (check.get("missing") or [])
        if isinstance(item, dict) and isinstance(item.get("from"), str)
    ]
    if missing_names:
        _record_source_check_cache(app, project_id, project_dir, editor, missing=_missing_names(check), check=check)
        return _failure(409, "missing_media", f"找不到素材，先没打开：{'、'.join(dict.fromkeys(missing_names))}")

    if check.get("moved"):
        try:
            relink_sources.relink(
                project_dir,
                editor=editor,
                workspace=workspace,
                moves=relink_moves,
            )
        except relink_sources.RelinkError as exc:
            _invalidate_source_check_cache(app, project_id, project_dir)
            status = 409 if exc.code in ("missing_media", "ambiguous_source", "editor_open") else 503
            code = exc.code if exc.code in ("missing_media", "ambiguous_source") else "editor_unavailable"
            return _failure(status, code, exc.message)
        _record_source_check_cache(app, project_id, project_dir, editor, missing=[], check=None)
    else:
        _record_source_check_cache(app, project_id, project_dir, editor, missing=[], check=check)

    open_req = {
        "expectedRevision": record["revision"],
        "projectRevision": project["revision"],
        "editorChoiceRevision": choice["revision"],
        "edlDigest": (draft_pub.get("result") or {}).get("edl_digest", ""),
    }
    try:
        service.open_draft(project_id, open_req, opener=_opener)
    except RoughcutError as exc:
        board_stale = False
        if exc.code == "roughcut_inputs_stale":
            try:
                board_stale = _uses_board(service, record, draft_pub) and (
                    _draft_stale(record, draft_pub, choice) or _board_inputs_stale(service, project_id, record)
                )
            except RoughcutError:
                return _failure(503, "editor_unavailable", "分镜状态暂时读不到，先没打开")
        if board_stale:
            return _failure(409, "cut_not_ready", _STALE_BOARD_MESSAGE)
        if exc.code in ("roughcut_inputs_stale", "shots_invalid") and _verify_project_ownership(project_id, draft_pub, project_dir, editor):
            # application.open_draft rejects Concat projects whose receipt is render-result.json,
            # Kdenlive projects whose timestamp changed after relink/user save, or renamed files
            # before shots.json catches up with relinked material-usage.
            try:
                opened = _opener(project_dir=project_dir)
            except BackendError:
                return _failure(503, "editor_unavailable", f"没法打开 {_editor_display_name(editor)}，请确认已安装")
            if opened != {"editor_backend": editor, "opened": True, "local_only": True}:
                return _failure(503, "editor_unavailable", f"打开 {_editor_display_name(editor)} 没成功")
        elif exc.code in ("editor_not_ready", "editor_readiness_unknown", "runtime_unavailable", "draft_failed"):
            return _failure(503, "editor_unavailable", f"没法打开 {_editor_display_name(editor)}，请确认已安装")
        else:
            return _failure(409, "cut_not_ready", "草稿和当前排法对不上，请先重新生成草稿")
    return _ok(200, {"opened": True, "alreadyOpen": False, "window": mode})


def _watch_draft_then_open(app: StudioApplication, project_id: str, job_id: str, *, relink_moves: JsonValue = None) -> None:
    """Wait for a draft job to finish, then automatically open the resulting project once."""
    with _auto_open_guard:
        if job_id in _auto_open_jobs:
            return
        _auto_open_jobs.add(job_id)

    def _runner() -> None:
        try:
            service = for_application(app)
            deadline = time.monotonic() + _AUTO_OPEN_MAX_WAIT_SECONDS
            while time.monotonic() < deadline:
                try:
                    raw = service.store.read_job(job_id)["public"]
                except (RoughcutError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                    logger.warning(
                        "refine_session.watch_draft_job_unreadable project=%s job=%s error=%s",
                        project_id,
                        job_id,
                        type(exc).__name__,
                    )
                    _set_open_error(app, project_id, "job_unreadable", "草稿进度没读到，没法自动打开")
                    return
                status = raw.get("status")
                if status == "done":
                    break
                if status in ("failed", "stopped"):
                    return
                time.sleep(_AUTO_OPEN_POLL_SECONDS)
            else:
                return
            task: dict[str, Any] | None = None
            open_args: tuple[Any, ...] | None = None
            with _open_lock_for(app, project_id):
                if _is_opening_active(app, project_id):
                    return
                if _is_headless_export_active(app, project_id):
                    _set_open_error(app, project_id, "export_in_progress", "正在导出，等它完成再打开")
                    return
                try:
                    project, workspace = _safe_project_and_workspace(app, project_id)
                    if workspace is None:
                        return
                    record = service.store.read_state(project_id)
                    draft_pub, _, _, project_dir = _locate_draft(workspace, record)
                    if not draft_pub or not project_dir:
                        return
                    choice = _get_editor_choice(app, project_id)
                    editor = str(choice.get("editor") or "")
                except Exception as exc:
                    _set_open_error(app, project_id, "editor_unavailable", "没法打开剪辑软件，请再试一次")
                    logger.warning("refine_session.auto_open_failed project=%s error=%s", project_id, type(exc).__name__)
                    return
                _clear_open_error(app, project_id)
                task = {
                    "thread": threading.current_thread(),
                    "done": threading.Event(),
                    "startedAt": _now_iso(),
                    "result": None,
                }
                with _open_state_guard:
                    _opening_tasks[_project_key(app, project_id)] = task
                open_args = (app, service, project_id, project, workspace, record, draft_pub, project_dir, editor, choice)

            result = _failure(503, "editor_unavailable", "没法打开剪辑软件，请再试一次")
            try:
                assert open_args is not None
                result = _open_editor_project(*open_args, relink_moves=relink_moves)
                if result[0] != 200:
                    logger.warning(
                        "refine_session.auto_open_stopped project=%s code=%s",
                        project_id,
                        (result[1].get("error") or {}).get("code"),
                    )
            except Exception as exc:
                logger.warning("refine_session.auto_open_failed project=%s error=%s", project_id, type(exc).__name__)
            finally:
                assert task is not None
                _finish_opening_task(app, project_id, task, result)
        finally:
            with _auto_open_guard:
                _auto_open_jobs.discard(job_id)

    threading.Thread(target=_runner, name=f"refine-auto-open-{job_id[:12]}", daemon=True).start()


def _draft_request_payload(record: JsonRecord, project: JsonRecord, choice: JsonRecord) -> JsonRecord:
    published = record["published"]
    binding = published["binding"]
    return {
        "expectedRevision": record["revision"],
        "projectRevision": project["revision"],
        "editorChoiceRevision": choice["revision"],
        "edlDigest": binding["edl_digest"],
    }


def _handle_edit_show(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = ctx.app
    project_id = value["projectId"]
    try:
        project, workspace = _safe_project_and_workspace(app, project_id)
    except ProjectStoreError as exc:
        status = {"project_not_found": 404, "project_id_invalid": 422}.get(exc.code, 503)
        return _failure(status, exc.code, "没找到这个作品，请回到项目列表重试")

    desk = desk_steps(app, project)
    try:
        service = for_application(app)
        record = service.store.read_state(project_id)
    except Exception as exc:
        logger.warning("refine_session.state_unreadable error=%s", type(exc).__name__)
        return _failure(503, "edit_unreadable", "精修状态暂时读不到，请稍后再试")

    unreadable_reason: dict[str, str] | None = None
    saved_choice: dict[str, Any] | None = None
    try:
        saved_choice = _get_editor_choice(app, project_id)
    except ProjectStoreError as exc:
        logger.warning("refine_session.editor_choice_unreadable error=%s", exc.code)
        unreadable_reason = {"code": "editor_choice_unreadable", "message": "剪辑软件设置读不到，先没动"}

    editor_id = str((saved_choice or {}).get("editor") or "concat")
    caps = _capabilities_safe(service, project_id, project)
    editor_avail, editor_reason = _editor_availability_from_caps(caps, editor_id)
    if unreadable_reason is not None:
        editor_avail = False
        editor_reason = unreadable_reason["message"]

    draft_pub, attempt_dir, project_file, project_dir = _locate_draft(workspace, record)
    clips, subtitles, music, duration, preview_url, ambience = _timeline_from_plan(record, draft_pub, attempt_dir)
    published = record.get("published") if isinstance(record, dict) else None
    plan = published.get("plan") if isinstance(published, dict) else None
    music_root = getattr(getattr(getattr(app, "media_review", None), "music", None), "root", None)
    music_songs = _music_songs_from_plan(plan, music_root)
    spec = _spec_from_saved(record, draft_pub, attempt_dir, project_file=project_file)

    all_tickets: list[dict[str, Any]] = []
    pending_exports: list[dict[str, Any]] = []
    try:
        all_tickets = tickets_for(app, project_id)
        pending_exports = [
            item for item in all_tickets
            if item.get("state") in ("issued", "received")
        ]
    except ExportTicketError as exc:
        logger.warning("refine_session.exports_unreadable code=%s", exc.code)
        if unreadable_reason is None:
            unreadable_reason = {"code": exc.code, "message": exc.message}

    exporting_view, export_error_view, dead_issued_ids = _export_status_view(app, project_id, all_tickets)
    if dead_issued_ids:
        pending_exports = [item for item in pending_exports if item.get("exportId") not in dead_issued_ids]

    is_open: bool | None = False
    missing_list: list[str] = []
    media_checked = False
    draft_info: dict[str, Any] | None = None
    if draft_pub is not None and project_dir is not None and project_file is not None and project_file.exists():
        draft_editor = str((draft_pub.get("choice") or {}).get("editor") or editor_id)
        changed_by_user, saved_at = _draft_changed_and_saved_at(draft_pub, attempt_dir, project_file)
        stale = _draft_stale(record, draft_pub, saved_choice)
        if not stale:
            try:
                stale = _board_inputs_stale(service, project_id, record)
            except RoughcutError as exc:
                logger.warning("refine_session.board_state_unreadable project=%s code=%s", project_id, exc.code)
                if unreadable_reason is None:
                    unreadable_reason = {"code": exc.code, "message": "分镜状态暂时读不到，请稍后再试"}
        draft_info = {
            "label": f"第 {draft_pub.get('plan_revision')} 版草稿",
            "savedAt": saved_at,
            "changedByUser": changed_by_user,
            "stale": stale,
        }
        is_open = _project_open_state(project_dir, draft_editor)
        if is_open is None and unreadable_reason is None:
            unreadable_reason = {"code": "lock_unreadable", "message": "工程锁读不懂，先没去读工程"}
        # Never spawn Concat or hash media from edit.show: reuse fresh check cache or stat + small JSON only.
        if is_open is False and workspace is not None and editor_avail and unreadable_reason is None:
            cached_missing = _lookup_source_check_cache(app, project_id, project_dir, draft_editor)
            if cached_missing is not None:
                missing_list = cached_missing
                media_checked = True
            else:
                light_missing, light_checked, light_err = _light_check_sources(
                    project_dir,
                    editor=draft_editor,
                    workspace=workspace,
                )
                if light_err is not None and unreadable_reason is None:
                    unreadable_reason = light_err
                else:
                    missing_list = light_missing
                    media_checked = light_checked

    making_job = _is_draft_job_active(service, record)
    if making_job is _JOB_UNREADABLE:
        if unreadable_reason is None:
            unreadable_reason = {"code": "job_unreadable", "message": "草稿进度没读到，请再试一次"}
        making_job = None
    if unreadable_reason is not None:
        stage = "unreadable"
        reason = unreadable_reason
    elif making_job is not None:
        stage = "making"
        reason = None
    elif draft_info is None:
        stage = "no_draft"
        reason = None
    elif not editor_avail:
        stage = "editor_unavailable"
        reason = {"code": "editor_unavailable", "message": editor_reason or "剪辑软件暂不可用"}
    elif missing_list:
        stage = "missing_media"
        reason = {"code": "missing_media", "message": f"找不到素材：{'、'.join(missing_list)}"}
    else:
        stage = "ready"
        reason = None

    has_plan = bool(isinstance(record, dict) and isinstance(record.get("published"), dict))
    return _ok(200, {
        "desk": desk,
        "stage": stage,
        "window": window_mode(),
        "editor": {
            "id": editor_id,
            "name": _editor_display_name(editor_id),
            "available": editor_avail,
            "reason": editor_reason,
        },
        "draft": draft_info,
        "open": is_open,
        "clips": clips,
        "subtitles": subtitles,
        "ambience": ambience,
        "music": music,
        "musicSongs": music_songs,
        "spec": spec,
        "duration": duration,
        "preview": preview_url,
        "missing": missing_list,
        "mediaChecked": media_checked,
        "opening": _opening_view(app, project_id),
        "openError": _open_error_view(app, project_id),
        "exports": pending_exports,
        "exporting": exporting_view,
        "exportError": export_error_view,
        "handoff": _handoff_options(caps, has_plan),
        "reason": reason,
    })


def _resolve_bed_source(raw_source: str, *, workspace: Path | None, media_root: Path) -> Path | None:
    """Resolve an audio bed source path strictly inside local_media_root()."""
    if not isinstance(raw_source, str) or not raw_source.strip():
        return None
    p = Path(raw_source.strip()).expanduser()
    candidates: list[Path] = []
    if p.is_absolute():
        candidates.append(p)
    else:
        if workspace is not None:
            candidates.append(workspace / p)
        candidates.append(media_root / p)
    for cand in candidates:
        try:
            return safe_path(cand, media_root, "ambience_source_outside_root")
        except (RoughcutError, OSError, ValueError):
            continue
    return None


def _bed_decode_window(row: JsonRecord) -> tuple[float, float, int] | None:
    bed = row["bed"]
    span = float(row["end"]) - float(row["start"])
    if not math.isfinite(span) or span <= 0:
        return None
    raw_src_start = bed.get("source_start_sec") if "source_start_sec" in bed else bed.get("source_start")
    if raw_src_start is None:
        src_start = 0.0
    else:
        parsed_start = _finite_number(raw_src_start)
        if parsed_start is None or parsed_start < 0:
            return None
        src_start = float(parsed_start)
    raw_src_end = bed.get("source_end_sec") if "source_end_sec" in bed else bed.get("source_end")
    if raw_src_end is not None:
        parsed_end = _finite_number(raw_src_end)
        if parsed_end is None or parsed_end <= src_start:
            return None
        decode_dur = min(span, float(parsed_end) - src_start)
    else:
        decode_dur = span
    if not math.isfinite(decode_dur) or decode_dur <= 0:
        return None
    count = max(1, min(_AMBIENCE_PEAKS_MAX, round(decode_dur * _AMBIENCE_PEAKS_PER_SEC)))
    return src_start, decode_dur, count


def _bed_cache_key(resolved: Path, st: os.stat_result, src_start: float, decode_dur: float, count: int) -> str:
    return f"{resolved}|{int(st.st_size)}|{int(st.st_mtime_ns)}|{src_start:.3f}|{decode_dur:.3f}|{count}"


def _valid_peak_list(raw: JsonValue) -> list[float] | None:
    if not isinstance(raw, list) or not raw:
        return None
    out: list[float] = []
    for item in raw:
        if type(item) not in (int, float) or not math.isfinite(item):
            return None
        out.append(round(min(1.0, max(0.0, float(item))), 4))
    return out


def _read_ambience_waves_cache(cache_path: Path) -> dict[str, list[float]]:
    try:
        if not cache_path.is_file() or cache_path.is_symlink():
            return {}
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    entries = raw.get("entries") if isinstance(raw, dict) else None
    if not isinstance(entries, dict):
        return {}
    valid: dict[str, list[float]] = {}
    for k, v in entries.items():
        if not isinstance(k, str):
            continue
        peaks = _valid_peak_list(v)
        if peaks is not None:
            valid[k] = peaks
    return valid


def _write_ambience_waves_cache(cache_path: Path, entries: dict[str, list[float]]) -> None:
    if cache_path.is_symlink():
        return
    try:
        write_json_atomic(
            cache_path,
            {"version": 1, "entries": entries},
            ensure_ascii=False,
            allow_nan=False,
            cleanup="error",
        )
    except OSError as exc:
        logger.warning("refine_session.waves_cache_write_failed error=%s", type(exc).__name__)


def _handle_edit_waves(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = ctx.app
    project_id = value["projectId"]
    try:
        _project, workspace = _safe_project_and_workspace(app, project_id)
    except ProjectStoreError as exc:
        status = {"project_not_found": 404, "project_id_invalid": 422}.get(exc.code, 503)
        return _failure(status, exc.code, "没找到这个作品，请回到项目列表重试")

    try:
        service = for_application(app)
        record = service.store.read_state(project_id)
    except (RoughcutError, ProjectStoreError, OSError, ValueError) as exc:
        logger.warning("refine_session.waves_state_unreadable error=%s", type(exc).__name__)
        return _failure(503, "edit_unreadable", "精修状态暂时读不到，请稍后再试")

    draft_pub, attempt_dir, _project_file, _project_dir = _locate_draft(workspace, record)
    if draft_pub is None or attempt_dir is None:
        return _ok(200, {"status": "unreadable", "waves": []})
    edl = _read_edl_from_attempt(attempt_dir)
    if edl is None:
        return _ok(200, {"status": "unreadable", "waves": []})

    rows = _iter_audio_bed_rows(edl)
    if not rows:
        return _ok(200, {"status": "ready", "waves": []})

    media_root = runtime_paths.local_media_root()
    cache_path = attempt_dir / _AMBIENCE_WAVES_FILE
    cached = _read_ambience_waves_cache(cache_path)
    job_key = f"{_project_key(app, project_id)}::{attempt_dir.resolve()}"

    plan_items: list[dict[str, Any]] = []
    waves_out: list[dict[str, Any]] = []
    to_compute: list[dict[str, Any]] = []
    active_cache_keys: set[str] = set()
    active_sig_keys: set[str] = set()
    any_ok = False

    with _waves_guard:
        state = _waves_jobs.setdefault(job_key, {"running": False, "failed_sigs": {}, "mem_entries": {}})
        failed_sigs: dict[str, Any] = state["failed_sigs"]
        mem_entries: dict[str, list[float]] = state.setdefault("mem_entries", {})
        for idx, row in enumerate(rows):
            win = _bed_decode_window(row)
            raw_source = row["bed"].get("source")
            sig_key = f"{idx}|{row['start']:.3f}|{row['end']:.3f}|{raw_source!r}"
            active_sig_keys.add(sig_key)
            if win is None:
                waves_out.append({"start": row["start"], "end": row["end"], "peaks": None})
                continue
            src_start, decode_dur, count = win
            resolved = _resolve_bed_source(raw_source, workspace=workspace, media_root=media_root)
            if resolved is None:
                failed_sigs.pop(sig_key, None)
                waves_out.append({"start": row["start"], "end": row["end"], "peaks": None})
                continue
            try:
                st = resolved.stat()
            except OSError:
                failed_sigs.pop(sig_key, None)
                waves_out.append({"start": row["start"], "end": row["end"], "peaks": None})
                continue
            cache_key = _bed_cache_key(resolved, st, src_start, decode_dur, count)
            active_cache_keys.add(cache_key)
            peaks = cached.get(cache_key)
            if peaks is None:
                peaks = mem_entries.get(cache_key)
            if peaks is not None:
                failed_sigs.pop(sig_key, None)
                any_ok = True
                waves_out.append({"start": row["start"], "end": row["end"], "peaks": peaks})
                continue
            cur_sig = ("file", (str(resolved), int(st.st_size), int(st.st_mtime_ns), src_start, decode_dur, count))
            waves_out.append({"start": row["start"], "end": row["end"], "peaks": None})
            if failed_sigs.get(sig_key) == cur_sig:
                continue
            plan_item = {
                "sig_key": sig_key,
                "cur_sig": cur_sig,
                "cache_key": cache_key,
                "resolved": resolved,
                "src_start": src_start,
                "decode_dur": decode_dur,
                "count": count,
            }
            plan_items.append(plan_item)
            to_compute.append(plan_item)

        # Keep only entries belonging to the current draft's active beds.
        if mem_entries:
            state["mem_entries"] = {k: v for k, v in mem_entries.items() if k in active_cache_keys}
        if failed_sigs:
            state["failed_sigs"] = {k: v for k, v in failed_sigs.items() if k in active_sig_keys}

        if state["running"]:
            return _ok(200, {"status": "making", "waves": waves_out})

        if not to_compute:
            status_str = "ready" if any_ok else "unreadable"
            return _ok(200, {"status": status_str, "waves": waves_out})

        state["running"] = True

    def _worker() -> None:
        new_entries: dict[str, list[float]] = {}
        new_failed: dict[str, Any] = {}
        cleared_sigs: list[str] = []
        done_sigs: set[str] = set()
        try:
            for item in to_compute:
                try:
                    raw_peaks = waveform_peaks(
                        item["resolved"],
                        count=item["count"],
                        start_sec=item["src_start"],
                        duration_sec=item["decode_dur"],
                    )
                    peaks = _valid_peak_list(raw_peaks)
                except (ProductContractError, OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
                    logger.warning("refine_session.waves_decode_failed error=%s", type(exc).__name__)
                    peaks = None
                done_sigs.add(item["sig_key"])
                if peaks is not None:
                    new_entries[item["cache_key"]] = peaks
                    cleared_sigs.append(item["sig_key"])
                else:
                    new_failed[item["sig_key"]] = item["cur_sig"]
            if new_entries:
                existing = _read_ambience_waves_cache(cache_path)
                existing.update(new_entries)
                _write_ambience_waves_cache(cache_path, existing)
        finally:
            for item in to_compute:
                if item["sig_key"] not in done_sigs:
                    new_failed[item["sig_key"]] = item["cur_sig"]
            with _waves_guard:
                st_obj = _waves_jobs.setdefault(job_key, {"running": False, "failed_sigs": {}, "mem_entries": {}})
                if new_entries:
                    merged = dict(st_obj.get("mem_entries") or {})
                    merged.update(new_entries)
                    st_obj["mem_entries"] = {k: v for k, v in merged.items() if k in active_cache_keys}
                for sk in cleared_sigs:
                    st_obj["failed_sigs"].pop(sk, None)
                st_obj["failed_sigs"].update(new_failed)
                st_obj["running"] = False

    thread = threading.Thread(target=_worker, name=f"ambience-waves-{project_id}", daemon=True)
    thread.start()
    return _ok(200, {"status": "making", "waves": waves_out})


def _handle_cut_open(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = ctx.app
    project_id = value["projectId"]
    relink_moves = value.get("relink")
    task: dict[str, Any] | None = None
    with _open_lock_for(app, project_id):
        if _is_opening_active(app, project_id):
            return _ok(202, {"opening": True})

        _clear_open_error(app, project_id)
        try:
            project, workspace = _safe_project_and_workspace(app, project_id)
        except ProjectStoreError as exc:
            status = {"project_not_found": 404, "project_id_invalid": 422}.get(exc.code, 503)
            return _failure(status, exc.code, "没找到这个作品，请回到项目列表重试")
        if workspace is None:
            return _failure(409, "cut_not_ready", "作品素材目录还没连上，先没打开")

        if _is_headless_export_active(app, project_id):
            return _failure(409, "export_in_progress", "正在导出，等它完成再打开")

        try:
            service = for_application(app)
            record = service.store.read_state(project_id)
        except Exception:
            return _failure(503, "editor_unavailable", "精修状态暂时读不到，先没打开")

        try:
            choice = _get_editor_choice(app, project_id)
        except ProjectStoreError:
            return _failure(503, "editor_unavailable", "剪辑软件设置读不到，先没打开")
        editor = str(choice.get("editor") or "concat")

        if not isinstance(record, dict) or not isinstance(record.get("published"), dict):
            try:
                from_board = _retired_from_board(service, record)
            except (RoughcutError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                logger.warning("refine_session.retired_job_unreadable project=%s error=%s", project_id, type(exc).__name__)
                return _failure(503, "job_unreadable", "草稿进度没读到，先没打开")
            msg = _STALE_BOARD_MESSAGE if from_board else "还没排好粗剪，先选歌排一版再打开"
            return _failure(409, "cut_not_ready", msg)

        try:
            if _board_inputs_stale(service, project_id, record):
                return _failure(409, "cut_not_ready", _STALE_BOARD_MESSAGE)
        except RoughcutError:
            return _failure(503, "editor_unavailable", "分镜状态暂时读不到，先没打开")

        active_job = _is_draft_job_active(service, record)
        if active_job is _JOB_UNREADABLE:
            return _failure(503, "job_unreadable", "草稿进度没读到，先没再开新任务")
        if active_job is not None:
            _watch_draft_then_open(app, project_id, active_job, relink_moves=relink_moves)
            return _ok(202, {"jobId": active_job})

        draft_pub, _, project_file, project_dir = _locate_draft(workspace, record)
        stale = draft_pub is None or project_file is None or not project_file.exists() or _draft_stale(record, draft_pub, choice)
        if stale:
            caps = _capabilities_safe(service, project_id, project)
            avail, reason = _editor_availability_from_caps(caps, editor)
            if not avail:
                return _failure(503, "editor_unavailable", f"{reason or '剪辑软件暂不可用'}，先装好再打开")
            try:
                accepted = service.draft(project_id, _draft_request_payload(record, project, choice))
            except RoughcutError as exc:
                if exc.code in ("editor_not_ready", "editor_readiness_unknown", "runtime_unavailable", "draft_backend_unsupported"):
                    return _failure(503, "editor_unavailable", f"没法用 {_editor_display_name(editor)} 生成草稿，请先检查软件")
                return _failure(409, "cut_not_ready", "当前粗剪还不能生成草稿，请重新排一版")
            job_id = accepted["job_id"]
            _watch_draft_then_open(app, project_id, job_id, relink_moves=relink_moves)
            return _ok(202, {"jobId": job_id})

        assert project_dir is not None
        task = {
            "thread": None,
            "done": threading.Event(),
            "startedAt": _now_iso(),
            "result": None,
        }
        key = _project_key(app, project_id)
        with _open_state_guard:
            _opening_tasks[key] = task

        def _open_worker() -> None:
            result = _failure(503, "editor_unavailable", "没法打开剪辑软件，请再试一次")
            try:
                result = _open_editor_project(
                    app, service, project_id, project, workspace, record,
                    draft_pub, project_dir, editor, choice, relink_moves=relink_moves,
                )
            except Exception as exc:
                logger.warning("refine_session.open_worker_failed project=%s error=%s", project_id, type(exc).__name__)
            finally:
                assert task is not None
                _finish_opening_task(app, project_id, task, result)

        worker = threading.Thread(target=_open_worker, name=f"refine-open-{project_id[:12]}", daemon=True)
        task["thread"] = worker
        try:
            worker.start()
        except Exception:
            with _open_state_guard:
                if _opening_tasks.get(key) is task:
                    _opening_tasks.pop(key, None)
                task["done"].set()
            raise

    assert task is not None
    if task["done"].wait(timeout=_OPEN_WAIT_SECONDS) and task["result"] is not None:
        return task["result"]
    return _ok(202, {"opening": True})


def _prepare_export_sources(
    app: StudioApplication,
    project_id: str,
    project_dir: Path,
    workspace: Path,
    editor: str,
) -> tuple[str, str] | None:
    """Verify (and auto-relink if moved) media before headless export; cache result for edit.show."""
    try:
        relink_sources.remember_sources(project_dir, editor=editor, workspace=workspace)
    except Exception as exc:
        logger.warning("refine_session.export_remember_sources_failed editor=%s error=%s", editor, type(exc).__name__)

    try:
        check = relink_sources.check_sources(project_dir, editor=editor, workspace=workspace)
    except relink_sources.RelinkError as exc:
        _invalidate_source_check_cache(app, project_id, project_dir)
        return exc.code or "missing_media", exc.message

    ambiguous_names = [
        Path(item["from"]).name
        for item in (check.get("ambiguous") or [])
        if isinstance(item, dict) and isinstance(item.get("from"), str)
    ]
    if ambiguous_names:
        _record_source_check_cache(app, project_id, project_dir, editor, missing=_missing_names(check), check=check)
        return "ambiguous_source", f"找到不止一份相同的素材：{'、'.join(dict.fromkeys(ambiguous_names))}"

    missing_names = [
        Path(item["from"]).name
        for item in (check.get("missing") or [])
        if isinstance(item, dict) and isinstance(item.get("from"), str)
    ]
    if missing_names:
        _record_source_check_cache(app, project_id, project_dir, editor, missing=_missing_names(check), check=check)
        return "missing_media", f"找不到素材：{'、'.join(dict.fromkeys(missing_names))}"

    if check.get("moved"):
        try:
            relink_sources.relink(project_dir, editor=editor, workspace=workspace)
        except relink_sources.RelinkError as exc:
            _invalidate_source_check_cache(app, project_id, project_dir)
            return exc.code or "missing_media", exc.message
        _record_source_check_cache(app, project_id, project_dir, editor, missing=[], check=None)
    else:
        _record_source_check_cache(app, project_id, project_dir, editor, missing=[], check=check)
    return None


def _run_concat_headless_export(
    app: StudioApplication,
    project_id: str,
    project_dir: Path,
    workspace: Path,
    ticket: JsonRecord,
) -> None:
    key = f"{Path(app.store.state_dir).resolve()}::{project_id}"
    try:
        app_path = concat_adapter._app()
        concat_adapter._require_app(app_path)
        concat_adapter._owned_project(project_dir)
        src_err = _prepare_export_sources(app, project_id, project_dir, workspace, "concat")
        if src_err is not None:
            code, message = src_err
            _record_export_error(str(ticket.get("exportId") or ""), code, message)
            try:
                fail_export(app, ticket["exportId"], code=code, message=message)
            except Exception:
                logger.warning("refine_session.fail_export_write_failed export_id=%s", ticket.get("exportId"))
            return
        project, receipt = concat_adapter._owned_project(project_dir)
        roots = [project.parent, workspace, Path(ticket["outputPath"]).parent]
        with concat_adapter.ConcatMCP(app_path, roots, project.parent / concat_adapter._LOG) as mcp:
            state = concat_adapter._read_timeline(mcp, project, readonly=False)
            try:
                fps = concat_adapter._check_project_rate(state)
                src_raw = receipt.get("source")
                video: dict[str, Any]
                if isinstance(src_raw, str) and Path(src_raw).is_file():
                    video = concat_adapter._video_stream(Path(src_raw))
                else:
                    proj_meta = state.get("project") or {}
                    video = {
                        "width": proj_meta.get("width", 1920),
                        "height": proj_meta.get("height", 1080),
                        "r_frame_rate": str(fps),
                    }
                delivery_spec = concat_adapter._delivery_spec(receipt.get("delivery_spec"), video, fps)
                concat_adapter._export(
                    mcp,
                    project,
                    Path(ticket["outputPath"]),
                    state,
                    _EXPORT_TIMEOUT_SECONDS,
                    delivery_spec=delivery_spec,
                )
            finally:
                try:
                    mcp.call("project_close", {"path": str(project), "save": False})
                except BackendError:
                    pass
        receive_export(
            app,
            {"X-Concat-Return-Nonce": ticket["nonce"]},
            {
                "exportId": ticket["exportId"],
                "projectId": ticket["projectId"],
                "revision": ticket["revision"],
                "origin": ticket["origin"],
                "nonce": ticket["nonce"],
                "outputPath": ticket["outputPath"],
            },
        )
    except Exception as exc:
        code, message = _headless_export_error(exc)
        _record_export_error(str(ticket.get("exportId") or ""), code, message)
        try:
            fail_export(app, ticket["exportId"], code=code, message=message)
        except Exception:
            logger.warning("refine_session.fail_export_write_failed export_id=%s", ticket.get("exportId"))
        logger.warning("refine_session.concat_export_failed export_id=%s code=%s error=%s", ticket.get("exportId"), code, type(exc).__name__)
    finally:
        with _export_guard:
            entry = _active_exports.get(key)
            if entry is not None and entry[0] is threading.current_thread():
                _active_exports.pop(key, None)


def _run_kdenlive_headless_export(
    app: StudioApplication,
    project_id: str,
    project_dir: Path,
    workspace: Path,
    ticket: JsonRecord,
) -> None:
    key = _project_key(app, project_id)
    export_id = ticket["exportId"]
    try:
        src_err = _prepare_export_sources(app, project_id, project_dir, workspace, "otio_kdenlive")
        if src_err is not None:
            code, message = src_err
            _record_export_error(export_id, code, message)
            try:
                fail_export(app, export_id, code=code, message=message)
            except Exception:
                logger.warning("refine_session.fail_export_write_failed export_id=%s", export_id)
            return
        info = kdenlive_readback.read_project(project_dir)
        out_dir = project_dir.parent / f"export-{export_id}"
        result = kdenlive_readback.render_saved(
            project_dir=project_dir,
            expected_revision=info["engine_revision"],
            output_dir=out_dir,
            timeout_seconds=_EXPORT_TIMEOUT_SECONDS,
        )
        output_path = Path(result["output"])
        ticket_out = Path(ticket["outputPath"])
        if output_path.resolve() != ticket_out.resolve():
            clone_or_copy(output_path, ticket_out)
        receive_export(
            app,
            {"X-Concat-Return-Nonce": ticket["nonce"]},
            {
                "exportId": export_id,
                "projectId": ticket["projectId"],
                "revision": ticket["revision"],
                "origin": ticket["origin"],
                "nonce": ticket["nonce"],
                "outputPath": ticket["outputPath"],
            },
        )
    except Exception as exc:
        code, message = _headless_export_error(exc)
        _record_export_error(export_id, code, message)
        try:
            fail_export(app, export_id, code=code, message=message)
        except Exception:
            logger.warning("refine_session.fail_export_write_failed export_id=%s", export_id)
        logger.warning("refine_session.kdenlive_export_failed export_id=%s code=%s error=%s", export_id, code, type(exc).__name__)
    finally:
        with _export_guard:
            entry = _active_exports.get(key)
            if entry is not None and entry[0] is threading.current_thread():
                _active_exports.pop(key, None)


def _handle_edit_export(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = ctx.app
    project_id = value["projectId"]
    try:
        project, workspace = _safe_project_and_workspace(app, project_id)
    except ProjectStoreError as exc:
        status = {"project_not_found": 404, "project_id_invalid": 422}.get(exc.code, 503)
        return _failure(status, exc.code, "没找到这个作品，请回到项目列表重试")
    if workspace is None:
        return _failure(409, "cut_not_ready", "作品素材目录还没连上，先没导出")

    focus_concat_pid: int | None = None
    focus_concat_needed = False
    with _open_lock_for(app, project_id):
        if _is_opening_active(app, project_id):
            return _failure(409, "opening", "正在打开剪辑软件，等它开好再导出")

        try:
            service = for_application(app)
            record = service.store.read_state(project_id)
        except Exception:
            return _failure(503, "editor_unavailable", "精修状态暂时读不到，先没导出")

        draft_pub, _, project_file, project_dir = _locate_draft(workspace, record)
        if draft_pub is None or project_file is None or project_dir is None or not project_file.exists():
            try:
                from_board = _retired_from_board(service, record)
            except (RoughcutError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                logger.warning("refine_session.retired_job_unreadable project=%s error=%s", project_id, type(exc).__name__)
                return _failure(503, "job_unreadable", "草稿进度没读到，先没导出")
            msg = _STALE_BOARD_MESSAGE if from_board else "还没有粗剪草稿，先生成草稿再导出"
            return _failure(409, "cut_not_ready", msg)
        if _uses_board(service, record, draft_pub) and _draft_stale(record, draft_pub, None):
            return _failure(409, "cut_not_ready", _STALE_BOARD_MESSAGE)
        try:
            if _board_inputs_stale(service, project_id, record):
                return _failure(409, "cut_not_ready", _STALE_BOARD_MESSAGE)
        except RoughcutError:
            return _failure(503, "editor_unavailable", "分镜状态暂时读不到，先没导出")

        editor = str((draft_pub.get("choice") or {}).get("editor") or "concat")
        is_open = _project_open_state(project_dir, editor)
        if is_open is None:
            return _failure(503, "editor_unavailable", "工程锁读不懂，先没导出")
        if is_open is True:
            if editor == "concat":
                try:
                    _, focus_concat_pid = concat_adapter._lock_state(project_dir)
                    focus_concat_needed = True
                except Exception as exc:
                    logger.warning("refine_session.export_focus_failed error=%s", type(exc).__name__)
            elif editor == "otio_kdenlive":
                return _failure(409, "editor_open", "在 Kdenlive 里点导出并回到制作台")
            else:
                return _failure(409, "editor_open", "工程还在剪辑软件里开着，先在软件里导出")
        else:
            key = _project_key(app, project_id)
            if _is_headless_export_active(app, project_id):
                return _failure(409, "export_in_progress", "这个作品正在导出，请等它完成")

            with _export_guard:
                existing = _active_exports.get(key)
                if existing is not None and existing[0].is_alive():
                    return _failure(409, "export_in_progress", "这个作品正在导出，请等它完成")

                if editor == "concat":
                    try:
                        concat_adapter._require_app(concat_adapter._app())
                    except BackendError as exc:
                        code, message = _headless_export_error(exc)
                        try:
                            failed_ticket = issue_export(
                                app,
                                project_dir=project_dir,
                                project_id=project_id,
                                revision=project["revision"],
                                origin="cut",
                                headless=True,
                                write_manifest=False,
                            )
                            _export_errors[failed_ticket["exportId"]] = {"code": code, "message": message, "at": _now_iso()}
                            try:
                                fail_export(app, failed_ticket["exportId"], code=code, message=message)
                            except Exception:
                                logger.warning("refine_session.fail_export_write_failed export_id=%s", failed_ticket.get("exportId"))
                        except ExportTicketError:
                            pass
                        return _failure(503, "editor_unavailable", message)
                    try:
                        concat_adapter._owned_project(project_dir)
                    except BackendError:
                        return _failure(503, "editor_unavailable", "工程记录读不到，先没导出")
                    try:
                        ticket = issue_export(
                            app,
                            project_dir=project_dir,
                            project_id=project_id,
                            revision=project["revision"],
                            origin="cut",
                            headless=True,
                            write_manifest=False,
                        )
                    except ExportTicketError as exc:
                        return _failure(exc.status if exc.status in (403, 404, 409, 503) else 503, "editor_unavailable", exc.message)

                    worker = threading.Thread(
                        target=_run_concat_headless_export,
                        args=(app, project_id, project_dir, workspace, ticket),
                        name=f"concat-export-{ticket['exportId']}",
                        daemon=True,
                    )
                    _active_exports[key] = (worker, ticket["exportId"])
                    worker.start()
                    return _ok(202, {
                        "exportId": ticket["exportId"],
                        "outputPath": ticket["outputPath"],
                        "state": "exporting",
                    })

                if editor == "otio_kdenlive":
                    try:
                        ticket = issue_export(
                            app,
                            project_dir=project_dir,
                            project_id=project_id,
                            revision=project["revision"],
                            origin="cut",
                            headless=True,
                            write_manifest=False,
                        )
                    except ExportTicketError as exc:
                        return _failure(exc.status if exc.status in (403, 404, 409, 503) else 503, "editor_unavailable", exc.message)
                    worker = threading.Thread(
                        target=_run_kdenlive_headless_export,
                        args=(app, project_id, project_dir, workspace, ticket),
                        name=f"kdenlive-export-{ticket['exportId']}",
                        daemon=True,
                    )
                    _active_exports[key] = (worker, ticket["exportId"])
                    worker.start()
                    return _ok(202, {
                        "exportId": ticket["exportId"],
                        "outputPath": ticket["outputPath"],
                        "state": "exporting",
                    })

            return _failure(503, "editor_unavailable", "当前软件不支持在这里直接导出")

    if focus_concat_needed:
        try:
            concat_adapter._focus_existing_window(concat_adapter._app(), focus_concat_pid)
        except Exception as exc:
            logger.warning("refine_session.export_focus_failed error=%s", type(exc).__name__)
    return _failure(409, "editor_open", "在 Concat 里点导出并回到制作台")


def _handle_edit_reset(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = ctx.app
    project_id = value["projectId"]
    try:
        project, workspace = _safe_project_and_workspace(app, project_id)
    except ProjectStoreError as exc:
        status = {"project_not_found": 404, "project_id_invalid": 422}.get(exc.code, 503)
        return _failure(status, exc.code, "没找到这个作品，请回到项目列表重试")

    try:
        service = for_application(app)
        record = service.store.read_state(project_id)
    except Exception:
        return _failure(503, "editor_unavailable", "精修状态暂时读不到，先没重置")

    draft_pub, _, project_file, project_dir = _locate_draft(workspace, record)
    if (
        not isinstance(record, dict)
        or not isinstance(record.get("published"), dict)
        or draft_pub is None
        or project_file is None
        or project_dir is None
        or not project_file.exists()
    ):
        return _failure(409, "nothing_to_reset", "还没有草稿，不用重置")

    editor = str((draft_pub.get("choice") or {}).get("editor") or "concat")
    is_open = _project_open_state(project_dir, editor)
    if is_open is None:
        return _failure(503, "editor_unavailable", "工程锁读不懂，先没重置")
    if is_open is True:
        return _failure(409, "editor_open", "工程还在剪辑软件里开着，先关掉再重置")

    try:
        choice = _get_editor_choice(app, project_id)
    except ProjectStoreError:
        return _failure(503, "editor_unavailable", "剪辑软件设置读不到，先没重置")

    try:
        accepted = service.draft(project_id, _draft_request_payload(record, project, choice))
    except RoughcutError as exc:
        if exc.code in ("editor_not_ready", "editor_readiness_unknown", "runtime_unavailable", "draft_backend_unsupported"):
            return _failure(503, "editor_unavailable", "剪辑软件暂不可用，没法另出一份草稿")
        return _failure(409, "cut_not_ready", "当前粗剪还不能重新生成草稿")
    return _ok(202, {"jobId": accepted["job_id"]})


def _handle_edit_handoff(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = ctx.app
    project_id = value["projectId"]
    target = value["target"]
    if target not in _HANDOFF_TARGETS:
        return _failure(422, "target_invalid", "不支持的交接方式")

    try:
        project, workspace = _safe_project_and_workspace(app, project_id)
    except ProjectStoreError as exc:
        status = {"project_not_found": 404, "project_id_invalid": 422}.get(exc.code, 503)
        return _failure(status, exc.code, "没找到这个作品，请回到项目列表重试")

    try:
        service = for_application(app)
        record = service.store.read_state(project_id)
    except Exception:
        return _failure(503, "editor_unavailable", "精修状态暂时读不到，先没处理")

    draft_pub, attempt_dir, _, _ = _locate_draft(workspace, record)
    published = record.get("published") if isinstance(record, dict) else None

    if target == "note":
        note_text = _read_draft_note_text(workspace, record, draft_pub)
        if note_text is None:
            return _failure(409, "cut_not_ready", "还没排好粗剪，暂时没有交接说明")
        return _ok(200, {"target": "note", "text": note_text})

    if target == "list":
        if workspace is None or not isinstance(published, dict):
            return _failure(409, "cut_not_ready", "还没排好粗剪，出不了剪辑清单")
        edl_path = (attempt_dir / "06_edit_decision_list.json") if attempt_dir is not None else None
        if edl_path is None or not edl_path.is_file():
            return _failure(409, "cut_not_ready", "还没生成剪辑清单所用的粗剪方案")
        plan_rev = int(published.get("revision") or 1)
        out_root = workspace / "draft-project" / "roughcut" / str(plan_rev) / f"handoff-{secrets.token_hex(4)}"
        storyboard = out_root / "05_storyboard.md"
        try:
            edl = json.loads(edl_path.read_text(encoding="utf-8"))
            sb_lines = [
                f"- 第 {clip.get('slot', idx)} 镜：{clip.get('time_range', '')}"
                for idx, clip in enumerate(edl.get("clips") or [], 1)
                if isinstance(clip, dict)
            ]
            out_root.mkdir(parents=True, exist_ok=True)
            atomic_write_text(storyboard, ("\n".join(sb_lines) or "- 粗剪清单") + "\n", encoding="utf-8")
            handoff_pack.generate(
                project_id=project_id,
                project_revision=project["revision"],
                edl_path=edl_path,
                storyboard_path=storyboard,
                output_root=out_root / "edit-handoff",
                materials_path=None,
                revision_basis_path=None,
            )
            pack_dir = out_root / "edit-handoff" / str(project["revision"])
            handoff_pack.validate(pack_dir / "manifest.json")
            note_file = pack_dir / "剪辑交接说明.md"
            text = note_file.read_text(encoding="utf-8") if note_file.is_file() else ""
        except Exception as exc:
            logger.warning("refine_session.handoff_list_failed error=%s", type(exc).__name__)
            return _failure(503, "editor_unavailable", "剪辑清单没生成好，请稍后再试")
        return _ok(200, {"target": "list", "revision": plan_rev, "text": text})

    # Editor handoff: otio_kdenlive / chatcut / openchatcut (never silently substitute another editor).
    caps = _capabilities_safe(service, project_id, project)
    avail, reason = _editor_availability_from_caps(caps, target)
    if not avail:
        return _failure(503, "editor_unavailable", f"{reason or '软件暂不可用'}，没换成别的软件")

    if not isinstance(record, dict) or not isinstance(published, dict):
        return _failure(409, "cut_not_ready", "还没排好粗剪，先选歌排一版再交接")

    try:
        current_choice = _get_editor_choice(app, project_id)
        if current_choice.get("editor") != target or current_choice.get("method") != "external":
            current_choice = _set_editor_choice(app, project_id, {
                "editor": target,
                "method": "external",
                "revision": current_choice["revision"],
            })
    except ProjectStoreError:
        return _failure(503, "editor_unavailable", "剪辑软件设置保存失败，没换成别的软件")

    try:
        accepted = service.draft(project_id, _draft_request_payload(record, project, current_choice))
    except RoughcutError as exc:
        if exc.code in ("editor_not_ready", "editor_readiness_unknown", "runtime_unavailable", "draft_backend_unsupported"):
            return _failure(503, "editor_unavailable", f"{_editor_display_name(target)} 暂不支持生成当前工程，没换成别的软件")
        return _failure(409, "cut_not_ready", "当前粗剪还不能生成这种工程")

    job_id = accepted["job_id"]
    _watch_draft_then_open(app, project_id, job_id)
    return _ok(202, {"jobId": job_id, "target": target})


def edit_bindings():
    text = {"type": "string", "minLength": 1}
    revision = {"type": ["integer", "string"]}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    common_responses = {str(code): failure for code in (400, 403, 404, 409, 422, 500, 503)}
    ok_any = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {"ok": {"const": True}, "data": {"type": "object"}},
    }
    ok_job = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {
            "ok": {"const": True},
            "data": {"type": "object", "required": ["jobId"]},
        },
    }
    ok_export = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {
            "ok": {"const": True},
            "data": {"type": "object", "required": ["exportId"]},
        },
    }

    yield {
        "op": "edit.show",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {
                "projectId": text,
                "key": text,
                "revision": revision,
            },
        },
        "responses": {
            "200": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {
                    "ok": {"const": True},
                    "data": {
                        "type": "object",
                        "required": [
                            "desk", "stage", "window", "editor", "draft", "open",
                            "clips", "subtitles", "ambience", "music", "musicSongs", "spec", "duration", "preview",
                            "missing", "mediaChecked", "opening", "openError",
                            "exports", "exporting", "exportError", "handoff", "reason",
                        ],
                    },
                },
            },
            **common_responses,
        },
    }, _handle_edit_show

    yield {
        "op": "edit.waves",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {
                "projectId": text,
                "key": text,
                "revision": revision,
            },
        },
        "responses": {
            "200": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {
                    "ok": {"const": True},
                    "data": {
                        "type": "object",
                        "required": ["status", "waves"],
                        "properties": {
                            "status": {"enum": ["ready", "making", "unreadable"]},
                            "waves": {"type": "array"},
                        },
                    },
                },
            },
            **common_responses,
        },
    }, _handle_edit_waves

    yield {
        "op": "cut.open",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {
                "projectId": text,
                "revision": revision,
                "key": text,
                "relink": {"type": ["array", "object", "null"]},
            },
        },
        "responses": {
            "200": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {
                    "ok": {"const": True},
                    "data": {"type": "object", "required": ["opened", "alreadyOpen", "window"]},
                },
            },
            "202": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {
                    "ok": {"const": True},
                    "data": {
                        "anyOf": [
                            {"type": "object", "required": ["jobId"]},
                            {"type": "object", "required": ["opening"]},
                        ],
                    },
                },
            },
            **common_responses,
        },
    }, _handle_cut_open

    yield {
        "op": "edit.export",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {
                "projectId": text,
                "revision": revision,
                "key": text,
            },
        },
        "responses": {"200": ok_any, "202": ok_export, **common_responses},
    }, _handle_edit_export

    yield {
        "op": "edit.reset",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {
                "projectId": text,
                "revision": revision,
                "key": text,
            },
        },
        "responses": {"200": ok_any, "202": ok_job, **common_responses},
    }, _handle_edit_reset

    yield {
        "op": "edit.handoff",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "target"],
            "properties": {
                "projectId": text,
                "target": {"enum": list(_HANDOFF_TARGETS)},
                "revision": revision,
                "key": text,
            },
        },
        "responses": {"200": ok_any, "202": ok_job, **common_responses},
    }, _handle_edit_handoff

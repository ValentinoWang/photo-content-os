#!/usr/bin/env python3
"""Copy-verify-publish archive batches with checkpoint resume and immutable undo."""

from __future__ import annotations

from typing import Protocol
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


class DiskUsage(Protocol):
    total: int
    used: int
    free: int


import sys as _sys
from pathlib import Path as _Path

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import errno
import fcntl
import io
import json
import logging
import math
import os
import re
import secrets
import shutil
import stat as _stat
import subprocess
import threading
import time
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal

from atomic_write import write_bytes_atomic, write_json_atomic
from intake import asset_library_index, clone_copy, project_usage
from intake.archive_project import verify_target
from intake.batch_note import (
    BATCH_NOTE_FILENAME,
    BATCH_NOTE_MARKDOWN,
    build_batch_note,
    write_batch_note,
)
from intake.split_long_video import (
    _extract_rotation as _extract_video_rotation,
    _orientation_label,
)
from media import IMAGE_EXTS, VIDEO_EXTS, file_sha256, now_iso, path_inside, safe_slug, stable_json_hash
from runtime_paths import local_media_root

LOGGER = logging.getLogger(__name__)
_BACKFILL_INTERVAL_SECONDS = 0.2
_BACKFILL_BATCH_SIZE = 50
_BACKFILL_FLUSH_SECONDS = 10.0
_SF_DATALESS = getattr(_stat, "SF_DATALESS", 0x40000000)
_RETRY_ERRNOS = frozenset({
    errno.ENOENT,
    errno.EACCES,
    errno.EPERM,
    errno.EIO,
    errno.ENXIO,
    errno.ENODEV,
    errno.ESTALE,
    errno.ENOTCONN,
})
_PUBLIC_STATUS_DEFINITE = frozenset({"可以", "先别公开"})
_ORIENTATION_LABELS = frozenset({"横屏", "竖屏", "方形"})
_EXIF_SWAP_ORIENTATIONS = frozenset({5, 6, 7, 8})
_DATE_TIME_RE = re.compile(
    r"^(?P<y>\d{4})[-:/]?(?P<m>\d{2})[-:/]?(?P<d>\d{2})"
    r"(?:[T ](?P<H>\d{2}):(?P<M>\d{2})(?::(?P<S>\d{2}))?)?"
)

ARCHIVE_ROOT_DIRNAME = "素材归档"
ARCHIVE_MANIFEST_FILENAME = "archive_manifest.json"
DEFAULT_LOCAL_BEST_CAP_BYTES = 3 * 1024 * 1024 * 1024
DEFAULT_CHUNK_SIZE = 1024 * 1024
RECEIPT_SCHEMA_VERSION = 1
_SIDECAR_NAMES = frozenset({ARCHIVE_MANIFEST_FILENAME, BATCH_NOTE_FILENAME, BATCH_NOTE_MARKDOWN})
_DISCONNECT_ERRNOS = frozenset({
    errno.EIO,
    errno.ENXIO,
    errno.ENODEV,
    errno.ESTALE,
    errno.ENOTCONN,
})
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ORPHAN_PART_RE = re.compile(r"^\..+\.[0-9a-f]{16}\.part$")


class ArchiveBatchError(RuntimeError):
    """Structured domain error with HTTP status, stable code, and safe Chinese text."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _is_disconnect(exc: OSError) -> bool:
    return exc.errno in _DISCONNECT_ERRNOS


def _store_root(app: StudioApplication) -> Path:
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        raise ArchiveBatchError(503, "state_unavailable", "暂时无法读取归档记录目录。")
    return Path(state_dir) / "archive-batches"


def _index_path(app: StudioApplication) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        raise ArchiveBatchError(503, "index_unavailable", "暂时无法读取素材索引位置。")
    return Path(state_dir) / "asset-library" / asset_library_index.INDEX_NAME


def _receipt_path(app: StudioApplication, receipt_id: str) -> Path:
    if not isinstance(receipt_id, str) or not _SAFE_ID_RE.fullmatch(receipt_id):
        raise ArchiveBatchError(422, "invalid_receipt_id", "归档回执编号无效。")
    return _store_root(app) / "receipts" / f"{receipt_id}.json"


def _undo_path(app: StudioApplication, receipt_id: str) -> Path:
    if not isinstance(receipt_id, str) or not _SAFE_ID_RE.fullmatch(receipt_id):
        raise ArchiveBatchError(422, "invalid_receipt_id", "归档回执编号无效。")
    return _store_root(app) / "undos" / f"{receipt_id}.json"


def _journal_path(app: StudioApplication, batch_id: str) -> Path:
    if not isinstance(batch_id, str) or not _SAFE_ID_RE.fullmatch(batch_id):
        raise ArchiveBatchError(422, "invalid_batch_id", "批次编号无效。")
    return _store_root(app) / "journals" / f"{batch_id}.json"


def _batch_lock_path(app: StudioApplication, batch_id: str) -> Path:
    return _journal_path(app, batch_id).with_suffix(".lock")


@contextmanager
def _batch_locked(app: StudioApplication, batch_id: str, *, wait_seconds: float = 0.0):
    """Hold a per-batch flock under ``journals/<batch_id>.lock``.

    When ``wait_seconds > 0``, polls briefly for a concurrent background worker
    to release the lock before raising 409 ``batch_busy``.
    """
    lock_path = _batch_lock_path(app, batch_id)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    # Never unlink the lock file so every contender locks the same inode.
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        deadline = time.monotonic() + max(0.0, float(wait_seconds))
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise ArchiveBatchError(409, "batch_busy", "这一批正在入库。") from exc
                time.sleep(0.05)
        yield
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def _clean_orphan_staging_parts(staging_dir: Path) -> int:
    """Remove leftover ``.<name>.<16hex>.part`` files inside a locked staging dir."""
    if not staging_dir.is_dir() or staging_dir.is_symlink():
        return 0
    if not staging_dir.name.startswith(".staging-"):
        return 0
    removed = 0
    for dirpath, _dirnames, filenames in os.walk(staging_dir):
        dp = Path(dirpath)
        if dp.is_symlink():
            continue
        for fname in filenames:
            if not _ORPHAN_PART_RE.fullmatch(fname):
                continue
            cand = dp / fname
            if cand.is_symlink() or not cand.is_file():
                continue
            try:
                cand.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
    return removed


def _receipt_digest(data: JsonRecord) -> str:
    return stable_json_hash({k: v for k, v in data.items() if k != "digest"})


def _safe_asset_id(raw: object) -> str:
    text = str(raw or "").strip()
    if text and re.fullmatch(r"[A-Za-z0-9_-]+", text):
        return text
    return stable_json_hash(text)[:16]


def _check_volume(root: Path, *, allow_create: bool = False) -> Path:
    path = Path(root)
    try:
        if path.is_symlink():
            raise ArchiveBatchError(422, "invalid_target", "归档目标位置不能是快捷方式。")
        if not path.exists():
            if not allow_create:
                raise ArchiveBatchError(503, "disk_disconnected", "归档盘没接上或已拔出，插回后可以接着归档。")
            path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            raise ArchiveBatchError(503, "disk_disconnected", "归档盘位置不可用，请检查后再试。")
        resolved = path.resolve(strict=True)
        with os.scandir(resolved) as entries:
            next(entries, None)
        return resolved
    except ArchiveBatchError:
        raise
    except PermissionError as exc:
        raise ArchiveBatchError(403, "permission_denied", "没有写入这个归档位置的权限。") from exc
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) or _is_disconnect(exc):
            raise ArchiveBatchError(503, "disk_disconnected", "归档盘没接上或已拔出，插回后可以接着归档。") from exc
        raise ArchiveBatchError(503, "target_unreadable", "归档位置暂时读不到，请检查后再试。") from exc


def _resolve_target_root(
    app: StudioApplication,
    *,
    location_id: str | None,
    target_root: Path | None,
    local_root: Path,
) -> tuple[Path, list[str], bool]:
    """Return ``(resolved_root, missing_copies, is_external)``."""
    if target_root is not None:
        resolved = _check_volume(target_root, allow_create=False)
        is_external = resolved != local_root.resolve()
        missing = [] if is_external else ["external_disk"]
        return resolved, missing, is_external

    if not location_id:
        resolved = _check_volume(local_root, allow_create=True)
        return resolved, ["external_disk"], False

    resolver = getattr(app, "resolve_archive_location", None)
    if callable(resolver):
        resolved_loc = resolver(location_id)
        if resolved_loc is None:
            raise ArchiveBatchError(503, "disk_disconnected", "登记的归档盘没接上，请插回后再试。")
        resolved = _check_volume(Path(resolved_loc), allow_create=False)
        is_external = resolved != local_root.resolve()
        return resolved, ([] if is_external else ["external_disk"]), is_external

    store = getattr(app, "archive_location_store", None)
    if store is None:
        raise ArchiveBatchError(503, "disk_disconnected", "登记的归档盘暂时读不到，请插回后再试。")
    try:
        config = store.load()
    except Exception as exc:
        raise ArchiveBatchError(503, "location_unreadable", "无法读取已登记的归档盘配置。") from exc
    matched = next((loc for loc in config.locations if loc.location_id == location_id), None)
    if matched is None:
        raise ArchiveBatchError(404, "location_not_found", "找不到指定的归档位置。")
    roots = getattr(app, "archive_roots", None)
    if isinstance(roots, dict) and location_id in roots:
        resolved = _check_volume(Path(roots[location_id]), allow_create=False)
        is_external = resolved != local_root.resolve()
        return resolved, ([] if is_external else ["external_disk"]), is_external
    raise ArchiveBatchError(503, "disk_disconnected", "登记的归档盘没接上，请插回后再试。")


def _check_space(path: Path, needed_bytes: int, disk_usage_fn: Callable[[Path], DiskUsage] | None) -> None:
    if needed_bytes <= 0:
        return
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    usage_fn = disk_usage_fn or shutil.disk_usage
    try:
        free = int(usage_fn(probe).free)
    except OSError as exc:
        if _is_disconnect(exc):
            raise ArchiveBatchError(503, "disk_disconnected", "归档盘已拔出，插回后可以接着归档。") from exc
        raise ArchiveBatchError(503, "target_unreadable", "暂时无法检查归档盘剩余空间。") from exc
    if free < needed_bytes:
        raise ArchiveBatchError(507, "no_space", "目标盘空间不够了，已停在当前这一件。")


def _safe_rel_part(raw: str, fallback: str) -> str:
    cleaned = re.sub(r"[\\/\x00]+", "_", str(raw or "")).strip(" .")
    if not cleaned or cleaned in (".", "..", "~"):
        return fallback
    return safe_slug(cleaned, max_len=80)


def _archive_subdir(
    plan_entries: list[JsonRecord],
    batch_id: str,
    batch_note_place: str,
    *,
    roots: tuple[Path, ...] = (),
) -> str:
    """Build ``素材归档/<year>/<date>_<place>_<event>[_<batch_no>]`` avoiding occupied folders."""
    first = plan_entries[0]
    raw_dir = str(first.get("directory") or "").strip("/")
    parts = [p for p in raw_dir.split("/") if p and p not in (".", "..", "~")]
    if len(parts) >= 2 and re.fullmatch(r"\d{4}", parts[0]):
        year = parts[0]
        folder = _safe_rel_part(parts[1], f"batch_{batch_id[:8]}")
    else:
        date_str = str(first.get("date") or "").replace("-", "").strip()
        year = date_str[:4] if len(date_str) >= 4 and date_str[:4].isdigit() else "未定年份"
        day = date_str[:8] if len(date_str) >= 8 and date_str[:8].isdigit() else "未定日期"
        place = _safe_rel_part(batch_note_place or str(first.get("place") or ""), "")
        event = _safe_rel_part(str(first.get("event") or ""), "")
        folder = "_".join(filter(None, (day, place, event))) if place or event else f"{day}_{batch_id[:8]}"
    base_rel = f"{ARCHIVE_ROOT_DIRNAME}/{year}/{folder}"
    if not roots or not any((root / base_rel).exists() for root in roots):
        return base_rel
    for seq in range(2, 1000):
        candidate = f"{base_rel}_{seq:02d}"
        if not any((root / candidate).exists() for root in roots):
            return candidate
    return f"{base_rel}_{batch_id[:8]}"


def _entry_rel_path(entry: JsonRecord, *, rename: bool) -> str:
    """Compute target path relative to the batch published directory."""
    original = str(entry.get("original") or "").strip()
    planned = str(entry.get("name") or "").strip()
    filename = planned if rename else original
    if not filename or "/" in filename or "\\" in filename or filename in (".", "..") or "\x00" in filename:
        raise ArchiveBatchError(422, "invalid_filename", "归档文件名不合法。")
    raw_dir = str(entry.get("directory") or "").strip("/")
    parts = [p for p in raw_dir.split("/") if p and p not in (".", "..", "~")]
    # Preserve raw360 nested folder segment (year/date_place_event/<stem>) when present.
    if len(parts) >= 3:
        sub = _safe_rel_part(parts[2], "")
        if sub:
            return f"{sub}/{filename}"
    return filename


def _read_plan_and_scan(plan_id: str, app: StudioApplication) -> tuple[JsonRecord, JsonRecord]:
    if not isinstance(plan_id, str) or not _SHA256_RE.fullmatch(plan_id):
        raise ArchiveBatchError(422, "invalid_plan_id", "计划编号无效。")
    plan_loader = getattr(app, "plan_loader", None)
    if callable(plan_loader):
        plan = plan_loader(plan_id)
    else:
        from media_ops.rename_media_file import load_name_plan
        plan = load_name_plan(plan_id)
    if not isinstance(plan, dict):
        raise ArchiveBatchError(404, "plan_missing", "找不到这次改名计划，请重新读取。")

    scan_id = plan.get("scanId")
    if not isinstance(scan_id, str) or not _SHA256_RE.fullmatch(scan_id):
        raise ArchiveBatchError(422, "invalid_scan_id", "批次扫描编号无效。")
    scan_loader = getattr(app, "scan_loader", None)
    if callable(scan_loader):
        scan = scan_loader(scan_id)
    else:
        from studio.inbox_manifest import load_scan
        scan = load_scan(scan_id)
    if not isinstance(scan, dict) or not isinstance(scan.get("items"), list):
        raise ArchiveBatchError(404, "scan_missing", "找不到这批素材的扫描记录，请重新读取。")
    return plan, scan


def _make_batch_id(plan_id: str, batch_revision: int, members: list[str], rename: bool) -> str:
    digest = stable_json_hash([plan_id, batch_revision, sorted(members), bool(rename)])
    return f"batch-{digest[:16]}"


def _prepare_items(
    *,
    plan: JsonRecord,
    scan: JsonRecord,
    batch_revision: int,
    members: list[str] | tuple[str, ...],
    rename: bool,
    local_root: Path,
    kept_ids: set[str] | frozenset[str] | None = None,
) -> tuple[list[JsonRecord], list[JsonRecord]]:
    if not isinstance(members, (list, tuple)):
        raise ArchiveBatchError(422, "member_mismatch", "素材列表格式不正确。")
    if len(members) == 0:
        raise ArchiveBatchError(422, "empty_batch", "这一批没有要归档的素材。")
    if any(not isinstance(m, str) or not m for m in members):
        raise ArchiveBatchError(409, "member_mismatch", "素材列表里含有无效编号。")
    if len(set(members)) != len(members):
        raise ArchiveBatchError(409, "member_mismatch", "素材列表里有重复项，请重新核对。")

    if type(batch_revision) is not int or batch_revision < 1:
        raise ArchiveBatchError(422, "invalid_revision", "批次版本号无效。")
    if batch_revision != plan.get("revision"):
        raise ArchiveBatchError(409, "member_mismatch", "计划已经更新过，请重新核对这一批。")

    plan_members = list(plan.get("members") or [])
    if not plan_members:
        raise ArchiveBatchError(422, "empty_batch", "这一批没有要归档的素材。")
    if not set(members).issubset(set(plan_members)):
        raise ArchiveBatchError(409, "member_mismatch", "提交的素材和计划不一致，请重新核对。")

    kept_set = {str(x) for x in (kept_ids or ())}
    names_by_id = {str(item["assetId"]): item for item in (plan.get("names") or [])}
    scan_by_id = {str(item["assetId"]): item for item in (scan.get("items") or [])}
    facts_map = plan.get("facts") or {}
    story_map = plan.get("story") or {}
    fit_map = plan.get("fit") or {}

    items: list[JsonRecord] = []
    skipped: list[JsonRecord] = []
    used_rel_paths: set[str] = set()

    for asset_id in members:
        plan_entry = names_by_id.get(asset_id)
        scan_row = scan_by_id.get(asset_id)
        if plan_entry is None or scan_row is None:
            raise ArchiveBatchError(409, "member_mismatch", "有素材不在当前扫描或计划里。")
        tier = plan_entry.get("tier") or "可能有用"
        tier_reason = str(plan_entry.get("tierReason") or "")
        original = str(plan_entry.get("original") or scan_row.get("filename") or "")
        raw_tier_by = plan_entry.get("tierBy")
        raw_changed_by = plan_entry.get("changedBy")
        if tier == "建议删":
            if asset_id in kept_set:
                tier = "可能有用"
                tier_by = "human"
                tier_reason = ""
            else:
                skipped.append({
                    "asset_id": asset_id,
                    "original": original,
                    "tier": tier,
                    "reason": "建议删，先不归档",
                })
                continue
        else:
            from intake import photo_judgment
            if isinstance(raw_tier_by, str) and raw_tier_by.strip():
                tier_by = photo_judgment.normalize_tier_by(raw_tier_by, fallback=photo_judgment.TIER_BY_MODEL)
            elif raw_changed_by in ("manual", "human"):
                tier_by = photo_judgment.TIER_BY_HUMAN
            elif raw_changed_by == "photo_judge":
                tier_by = photo_judgment.TIER_BY_JUDGE
            elif raw_changed_by == "model" or tier_reason:
                tier_by = photo_judgment.TIER_BY_MODEL
            else:
                tier_by = photo_judgment.TIER_BY_METADATA

        rel_in_batch = _entry_rel_path(plan_entry, rename=rename)
        key = rel_in_batch.casefold()
        if key in used_rel_paths:
            raise ArchiveBatchError(409, "name_collision", "有两个文件同名，请先改名或分开归档。")
        used_rel_paths.add(key)

        abs_raw = scan_row.get("absolute_path")
        if not isinstance(abs_raw, str) or not abs_raw:
            raise ArchiveBatchError(404, "source_missing", "找不到原片位置，已停在这里。")
        source_path = Path(abs_raw)
        source_kind = "media_root" if path_inside(source_path, local_root) else "external"
        expected_sha = str(plan_entry.get("sha256") or scan_row.get("sha256") or "")
        if not _SHA256_RE.fullmatch(expected_sha):
            raise ArchiveBatchError(422, "invalid_metadata", "计划里的文件指纹不完整。")

        media_type = str(scan_row.get("media_type") or "file")
        facts_meta = _resolve_item_facts(plan_entry, scan_row, source_path, media_type)

        items.append({
            "asset_id": _safe_asset_id(asset_id),
            "raw_asset_id": asset_id,
            "original": original,
            "archived": Path(rel_in_batch).name,
            "rel_in_batch": rel_in_batch,
            "directory": str(plan_entry.get("directory") or ""),
            "date": str(plan_entry.get("date") or scan_row.get("captured_local") or ""),
            "captured_at": facts_meta["capturedAt"],
            "place": str(plan_entry.get("place", plan.get("place")) or ""),
            **({"event": plan_entry["event"]} if "event" in plan_entry else {}),
            "scene": str(plan_entry.get("scene") or plan.get("scene") or ""),
            "source_path": str(source_path),
            "source_kind": source_kind,
            "media_type": media_type,
            "duration_ms": facts_meta["durationMs"],
            "width": facts_meta["width"],
            "height": facts_meta["height"],
            "orientation": facts_meta["orientation"],
            "sha256": expected_sha,
            "size": int(scan_row["size"]) if isinstance(scan_row.get("size"), int) and scan_row["size"] >= 0 else None,
            "tier": tier,
            "tier_by": tier_by,
            "tier_reason": tier_reason,
            "picture": str(plan_entry.get("picture") or ""),
            "judge_prompt_version": str(plan_entry.get("judgePromptVersion") or ""),
            "facts_by": str(plan_entry.get("factsBy") or ""),
            "renamed": bool(rename and not plan_entry.get("directoryOnly")),
            "facts": str(facts_map.get(asset_id) or plan_entry.get("facts") or ""),
            "story": str(story_map.get(asset_id) or plan_entry.get("story") or ""),
            "fit": str(fit_map.get(asset_id) or plan_entry.get("fit") or ""),
            "tags": list(plan_entry.get("tags") or []),
            "tag_source": str(plan_entry.get("tagSource") or ""),
            "note": str(plan_entry.get("note") or ""),
        })

    if not items:
        raise ArchiveBatchError(422, "empty_batch", "这一批都是建议删的素材，没有需要归档的文件。")
    return items, skipped


def _source_anchor(source_path: Path, source_kind: str, local_root: Path) -> str:
    parts = source_path.parts
    if len(parts) >= 3 and parts[0] == "/" and parts[1] == "Volumes":
        return str(Path("/Volumes") / parts[2])
    if source_kind == "media_root":
        return str(local_root)
    return str(source_path.parent)


def _copy_and_verify_one(
    source: Path,
    destination: Path,
    *,
    expected_sha256: str,
    chunk_size: int,
    disk_usage_fn: Callable[[Path], DiskUsage] | None,
    copy_hook: Callable[[str, Path], None] | None = None,
    asset_id: str = "",
) -> tuple[int, str]:
    """Clone or stream-copy ``source`` to ``destination`` via temp file and read-back SHA-256."""
    try:
        if not source.exists() or not source.is_file():
            raise ArchiveBatchError(404, "source_missing", "找不到这件原片，已停在这里。")
        source_size = source.stat().st_size
    except ArchiveBatchError:
        raise
    except PermissionError as exc:
        raise ArchiveBatchError(403, "permission_denied", "没有读取原片的权限。") from exc
    except OSError as exc:
        if _is_disconnect(exc):
            raise ArchiveBatchError(503, "disk_disconnected", "原片所在的盘已拔出，插回后再试。") from exc
        raise ArchiveBatchError(503, "source_unreadable", "原片暂时读不到，已停在这里。") from exc

    try:
        actual_source_sha = file_sha256(source, chunk_size=chunk_size)
    except OSError as exc:
        if _is_disconnect(exc):
            raise ArchiveBatchError(503, "disk_disconnected", "原片所在的盘已拔出，插回后再试。") from exc
        raise ArchiveBatchError(503, "source_unreadable", "读取原片校验失败，已停在这里。") from exc

    if actual_source_sha != expected_sha256:
        raise ArchiveBatchError(409, "file_corrupted", "这件原片内容和计划时不一致，已停在这里。")

    destination.parent.mkdir(parents=True, exist_ok=True)
    needed_before = (
        clone_copy.CLONE_MIN_FREE_BYTES
        if clone_copy.can_same_device_clone(source, destination.parent)
        else source_size
    )
    _check_space(destination.parent, needed_before, disk_usage_fn)
    part_path = destination.parent / f".{destination.name}.{secrets.token_hex(8)}.part"

    try:
        transfer_mode = clone_copy.clone_or_copy(
            source,
            part_path,
            chunk_size=chunk_size,
            before_copy_check=lambda size: _check_space(destination.parent, size, disk_usage_fn),
        )
        if copy_hook is not None:
            copy_hook(asset_id, part_path)
        if not part_path.exists():
            raise ArchiveBatchError(503, "disk_disconnected", "归档盘已拔出，插回后可以接着归档。")
        written_size = part_path.stat().st_size
        if written_size != source_size:
            part_path.unlink(missing_ok=True)
            raise ArchiveBatchError(503, "file_corrupted", "复制后的文件大小不对，已清掉半截文件。")
        readback_sha = file_sha256(part_path, chunk_size=chunk_size)
        if readback_sha != expected_sha256:
            part_path.unlink(missing_ok=True)
            raise ArchiveBatchError(503, "file_corrupted", "复制后读回校验没通过，已清掉半截文件。")
        os.replace(part_path, destination)
        return written_size, transfer_mode
    except ArchiveBatchError:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    except PermissionError as exc:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise ArchiveBatchError(403, "permission_denied", "没有写入归档位置的权限。") from exc
    except OSError as exc:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        if exc.errno == errno.ENOSPC:
            raise ArchiveBatchError(507, "no_space", "目标盘空间不够了，已清掉半截文件。") from exc
        if _is_disconnect(exc):
            raise ArchiveBatchError(503, "disk_disconnected", "归档盘已拔出，插回后可以接着归档。") from exc
        raise ArchiveBatchError(503, "copy_failed", "复制没有完成，已清掉半截文件。") from exc


def _generate_thumbnail(item: JsonRecord, source: Path, out_path: Path) -> bool:
    """Create a <=256KB offline JPEG thumbnail compatible with studio.routes.footage._thumbnail."""
    if item["media_type"] == "metadata":
        return False
    out_path.parent.mkdir(parents=True, exist_ok=True)
    data: bytes | None = None
    try:
        if item["media_type"] == "image":
            from PIL import Image, ImageOps
            with Image.open(source) as photo:
                image = ImageOps.exif_transpose(photo).convert("RGB")
                image.thumbnail((240, 240))
                buf = io.BytesIO()
                image.save(buf, "JPEG", quality=80)
                data = buf.getvalue()
        elif item["media_type"] == "video":
            proc = subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
                    "-i", str(source), "-frames:v", "1",
                    "-vf", "scale=240:240:force_original_aspect_ratio=decrease",
                    "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1",
                ],
                check=True,
                capture_output=True,
                timeout=12,
            )
            data = proc.stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    if not data or not data.startswith(b"\xff\xd8\xff") or len(data) > 256 * 1024:
        return False
    write_bytes_atomic(out_path, data, random_temp=True, fsync=True, cleanup="error")
    return True


def _generate_proxy_sample(item: JsonRecord, source: Path, out_path: Path) -> bool:
    """Generate a smaller clear sample for older '特别好' items exceeding the local cap."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if item["media_type"] == "image":
            from PIL import Image, ImageOps
            with Image.open(source) as photo:
                image = ImageOps.exif_transpose(photo).convert("RGB")
                image.thumbnail((960, 960))
                buf = io.BytesIO()
                image.save(buf, "JPEG", quality=82)
                data = buf.getvalue()
            write_bytes_atomic(out_path, data, random_temp=True, fsync=True, cleanup="error")
            return True
        if item["media_type"] == "video":
            tmp_path = out_path.with_name(f".{out_path.name}.{secrets.token_hex(6)}.part")
            try:
                subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-v", "error", "-i", str(source),
                        "-vf", "scale=-2:720", "-c:v", "libx264", "-crf", "26",
                        "-preset", "veryfast", "-c:a", "aac", "-b:a", "96k",
                        "-y", str(tmp_path),
                    ],
                    check=True,
                    capture_output=True,
                    timeout=60,
                )
                os.replace(tmp_path, out_path)
                return True
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return False


def _save_journal(path: Path, state: JsonRecord) -> None:
    state["updated_at"] = now_iso()
    write_json_atomic(path, state, random_temp=True, fsync=True, cleanup="error", allow_nan=False)


def _save_immutable_receipt(path: Path, receipt: JsonRecord) -> None:
    if path.exists():
        existing = _load_immutable_receipt(path)
        if existing["digest"] != receipt["digest"]:
            raise ArchiveBatchError(409, "receipt_conflict", "这份归档回执已存在且内容不同。")
        return
    write_json_atomic(path, receipt, random_temp=True, fsync=True, cleanup="error", allow_nan=False, mode=0o444)


def _load_immutable_receipt(path: Path) -> JsonRecord:
    try:
        if path.is_symlink():
            raise ArchiveBatchError(503, "receipt_unreadable", "归档回执文件异常。")
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ArchiveBatchError(404, "receipt_not_found", "找不到这份归档回执。") from exc
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise ArchiveBatchError(503, "receipt_unreadable", "归档回执无法读取。") from exc
    if not isinstance(data, dict) or data.get("digest") != _receipt_digest(data):
        raise ArchiveBatchError(503, "receipt_unreadable", "归档回执校验失败，内容可能被改过。")
    return data


def _verified_existing(path: Path, expected_size: int | None, expected_sha256: str) -> bool:
    try:
        if path.is_symlink() or not path.is_file():
            return False
        if expected_size is not None and path.stat().st_size != expected_size:
            return False
        return file_sha256(path) == expected_sha256
    except OSError:
        return False


def _remove_empty_parents(start: Path, stop_at: Path) -> None:
    stop = stop_at.resolve()
    current = start.resolve()
    while current != stop and current.is_relative_to(stop):
        try:
            current.rmdir()
        except OSError:
            break
        current = current.parent


def _normalize_public_status(raw: object) -> str:
    if isinstance(raw, str) and raw in _PUBLIC_STATUS_DEFINITE:
        return raw
    return "还没定"


def _tag_source_from_plan(raw: object) -> str:
    if raw == "manual":
        return "human"
    if raw == "model":
        return "ai"
    return "program"


def _positive_int(raw: object) -> int | None:
    if type(raw) is int and raw > 0:
        return raw
    return None


def _duration_ms_from_sec(raw: object) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return int(round(value * 1000.0))


def _extract_date_and_time(raw: object) -> tuple[str | None, str | None]:
    if not isinstance(raw, str):
        return None, None
    text = raw.strip()
    if not text:
        return None, None
    match = _DATE_TIME_RE.match(text)
    if not match:
        return None, None
    date_part = f"{match.group('y')}-{match.group('m')}-{match.group('d')}"
    try:
        datetime.strptime(date_part, "%Y-%m-%d")
    except ValueError:
        return None, None
    hour = match.group("H")
    minute = match.group("M")
    second = match.group("S") or "00"
    if hour is None or minute is None:
        return date_part, None
    try:
        datetime.strptime(f"{date_part}T{hour}:{minute}:{second}", "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return date_part, None
    return date_part, f"{hour}:{minute}:{second}"


def _format_captured_at(
    plan_date: object,
    scan_captured_local: object,
    scan_captured_at: object,
) -> str:
    pd, pt = _extract_date_and_time(plan_date)
    if pd and pt:
        return f"{pd}T{pt}"
    for candidate in (scan_captured_local, scan_captured_at):
        sd, st = _extract_date_and_time(candidate)
        if sd and st and (pd is None or sd == pd):
            return f"{sd}T{st}"
    if pd:
        return pd
    for candidate in (scan_captured_local, scan_captured_at):
        sd, st = _extract_date_and_time(candidate)
        if sd:
            return f"{sd}T{st}" if st else sd
    return ""


def _infer_media_kind(path: Path, media_type: str | None = None) -> str | None:
    if media_type == "video":
        return "video"
    if media_type in ("image", "photo"):
        return "photo"
    ext = path.suffix.lower()
    if ext in VIDEO_EXTS:
        return "video"
    if ext in IMAGE_EXTS:
        return "photo"
    return None


def _is_dataless_placeholder(path: Path) -> bool:
    try:
        st = os.stat(path)
    except OSError:
        return False
    return bool(getattr(st, "st_flags", 0) & _SF_DATALESS)


def _probe_result(
    status: Literal["ok", "retry", "unreadable"],
    *,
    reason: str = "",
    width: int | None = None,
    height: int | None = None,
    orientation: str | None = None,
    duration_ms: int | None = None,
    captured_at: str = "",
) -> JsonRecord:
    return {
        "status": status,
        "reason": reason,
        "width": width,
        "height": height,
        "orientation": orientation,
        "durationMs": duration_ms,
        "capturedAt": captured_at,
    }


def _probe_media_facts(path: Path, media_type: str | None = None) -> JsonRecord:
    """Read only file headers and distinguish ok / unreadable / retry outcomes."""
    kind = _infer_media_kind(path, media_type)
    if kind is None:
        return _probe_result("unreadable", reason="unsupported_kind")
    if kind == "photo":
        try:
            from PIL import Image
        except ImportError:
            return _probe_result("retry", reason="pillow_missing")
        try:
            from pillow_heif import register_heif_opener
            register_heif_opener()
        except ImportError:
            pass
        try:
            with Image.open(path) as img:
                width, height = img.size
                if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
                    return _probe_result("unreadable", reason="invalid_dimensions")
                exif = img.getexif()
                exif_orient = exif.get(274) if exif else None
                if exif_orient in _EXIF_SWAP_ORIENTATIONS:
                    width, height = height, width
                captured_raw = None
                if exif:
                    try:
                        exif_ifd = exif.get_ifd(34665)
                        captured_raw = exif_ifd.get(36867) or exif.get(36867)
                    except (AttributeError, KeyError, ValueError, TypeError):
                        captured_raw = exif.get(36867)
                captured_at = _format_captured_at(None, captured_raw, None)
                return _probe_result(
                    "ok",
                    width=width,
                    height=height,
                    orientation=_orientation_label(width, height),
                    duration_ms=None,
                    captured_at=captured_at,
                )
        except OSError as exc:
            if exc.errno in _RETRY_ERRNOS or isinstance(exc, (FileNotFoundError, PermissionError)):
                return _probe_result("retry", reason="os_error")
            return _probe_result("unreadable", reason="image_unreadable")
        except Exception:
            return _probe_result("unreadable", reason="image_unreadable")

    # Video header probe via ffprobe (no decode).
    try:
        proc = subprocess.run(
            [
                "ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                "-show_entries",
                "format=duration:format_tags=creation_time,com.apple.quicktime.creationdate,date_time_original"
                ":stream=codec_type,width,height,duration,disposition:stream_tags=rotate,creation_time"
                ":stream_side_data=rotation",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, check=True, timeout=10,
        )
    except FileNotFoundError:
        return _probe_result("retry", reason="ffprobe_missing")
    except subprocess.TimeoutExpired:
        return _probe_result("retry", reason="timeout")
    except subprocess.CalledProcessError:
        return _probe_result("unreadable", reason="ffprobe_error")
    except OSError:
        return _probe_result("retry", reason="os_error")
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        return _probe_result("unreadable", reason="invalid_json")
    streams = payload.get("streams") if isinstance(payload, dict) else None
    if not isinstance(streams, list):
        return _probe_result("unreadable", reason="no_video_stream")
    stream = next(
        (
            s for s in streams
            if isinstance(s, dict)
            and s.get("codec_type") == "video"
            and not (isinstance(s.get("disposition"), dict) and s["disposition"].get("attached_pic"))
        ),
        None,
    )
    if stream is None:
        return _probe_result("unreadable", reason="no_video_stream")
    width = _positive_int(stream.get("width"))
    height = _positive_int(stream.get("height"))
    if width is not None and height is not None and _extract_video_rotation(stream) % 180 == 90:
        width, height = height, width
    fmt = payload.get("format") if isinstance(payload.get("format"), dict) else {}
    duration_ms = _duration_ms_from_sec(stream.get("duration") if stream.get("duration") is not None else fmt.get("duration"))
    if width is None and height is None and duration_ms is None:
        return _probe_result("unreadable", reason="empty_video_metadata")
    tags = {**(stream.get("tags") or {}), **(fmt.get("tags") or {})}
    captured_raw = (
        tags.get("com.apple.quicktime.creationdate")
        or tags.get("date_time_original")
        or tags.get("creation_time")
    )
    captured_at = _format_captured_at(None, captured_raw, None)
    return _probe_result(
        "ok",
        width=width,
        height=height,
        orientation=_orientation_label(width, height),
        duration_ms=duration_ms,
        captured_at=captured_at,
    )


def _resolve_item_facts(
    plan_entry: JsonRecord,
    scan_row: JsonRecord,
    source_path: Path,
    media_type: str,
) -> JsonRecord:
    kind = _infer_media_kind(source_path, media_type)
    duration_ms = None
    if kind == "video":
        duration_ms = _duration_ms_from_sec(scan_row.get("duration_sec"))
        if duration_ms is None:
            duration_ms = _duration_ms_from_sec(scan_row.get("durationSec"))
        if duration_ms is None and type(scan_row.get("durationMs")) is int and scan_row["durationMs"] >= 0:
            duration_ms = scan_row["durationMs"]

    width = _positive_int(scan_row.get("width"))
    height = _positive_int(scan_row.get("height"))
    raw_orient = plan_entry.get("orientation") or scan_row.get("orientation")
    orientation = raw_orient if isinstance(raw_orient, str) and raw_orient in _ORIENTATION_LABELS else None
    captured_at = _format_captured_at(
        plan_entry.get("date"),
        scan_row.get("captured_local"),
        scan_row.get("captured_at") or scan_row.get("capturedAt"),
    )

    need_probe = (
        orientation is None
        or width is None
        or height is None
        or (kind == "video" and duration_ms is None)
        or not captured_at
    )
    if need_probe and kind in ("image", "photo", "video") and source_path.is_file():
        probed = _probe_media_facts(source_path, kind)
        if orientation is None and probed["orientation"] is not None:
            width = probed["width"]
            height = probed["height"]
            orientation = probed["orientation"]
        else:
            if width is None:
                width = probed["width"]
            if height is None:
                height = probed["height"]
        if kind == "video" and duration_ms is None and probed["durationMs"] is not None:
            duration_ms = probed["durationMs"]
        if not captured_at and probed["capturedAt"]:
            captured_at = probed["capturedAt"]

    if orientation is None:
        orientation = _orientation_label(width, height)
    return {
        "durationMs": duration_ms if kind == "video" else None,
        "width": width,
        "height": height,
        "orientation": orientation,
        "capturedAt": captured_at,
    }


def _merged_tags_for_rearchive(
    incoming_values: list[str],
    incoming_source: str,
    existing: JsonRecord | None,
) -> list[dict[str, str]]:
    old_latest: JsonRecord = {}
    if isinstance(existing, dict):
        versions = existing.get("versions")
        if isinstance(versions, list) and versions and isinstance(versions[-1], dict):
            old_latest = versions[-1]
    old_tags = old_latest.get("tags") if isinstance(old_latest.get("tags"), list) else []
    edits: list[JsonValue] = []
    if isinstance(existing, dict) and isinstance(existing.get("tagEdits"), list):
        edits.extend(existing["tagEdits"])
    if isinstance(old_latest.get("tagEdits"), list):
        edits.extend(old_latest["tagEdits"])

    removed_values: set[str] = set()
    for edit in edits:
        if not isinstance(edit, dict):
            continue
        val = edit.get("value")
        action = edit.get("action")
        if not isinstance(val, str) or not val.strip():
            continue
        clean = val.strip()
        if action == "remove":
            removed_values.add(clean)
        elif action == "add":
            removed_values.discard(clean)

    result: list[dict[str, str]] = []
    human_values: set[str] = set()
    seen: set[tuple[str, str, str]] = set()
    for tag in old_tags:
        if not isinstance(tag, dict) or tag.get("source") != "human":
            continue
        cat = tag.get("category")
        val = tag.get("value")
        if isinstance(cat, str) and cat and isinstance(val, str) and val:
            key = (cat, val, "human")
            if key not in seen:
                seen.add(key)
                human_values.add(val)
                result.append(dict(tag))

    for val in incoming_values:
        if val in human_values or val in removed_values:
            continue
        key = ("free", val, incoming_source)
        if key not in seen:
            seen.add(key)
            result.append({"category": "free", "value": val, "source": incoming_source})

    result.sort(key=lambda t: (t["category"].casefold(), t["value"].casefold(), t["value"], t["source"]))
    return result


def _update_index_for_batch(
    app: StudioApplication,
    *,
    batch_id: str,
    published_rel: str,
    items: list[JsonRecord],
    copied_sizes: dict[str, int],
    thumb_refs: dict[str, str],
    local_copies: dict[str, JsonRecord],
    location_id: str | None,
    batch_note_text: str,
    rename: bool,
) -> tuple[int, int, list[JsonRecord]]:
    idx_path = _index_path(app)
    with asset_library_index._locked(idx_path):
        try:
            raw = asset_library_index._read(idx_path)
            index = asset_library_index._upgrade(raw)
        except FileNotFoundError:
            index = asset_library_index.empty_index()
        prev_rev = index["revision"]
        changes: list[JsonRecord] = []
        working = deepcopy(index)
        source_label = f"batch:{batch_id}"

        for item in items:
            asset_id = item["asset_id"]
            existing = asset_library_index.get_asset(working, asset_id)
            rel_full = f"{published_rel}/{item['rel_in_batch']}"
            locs = [{
                "path": rel_full,
                "verified": True,
                "sha256": item["sha256"],
                "locationId": location_id or "local",
                "kind": "original",
                "renamed": item["renamed"],
            }]
            local_info = local_copies.get(asset_id)
            if local_info and local_info.get("relative_path"):
                locs.append({
                    "path": local_info["relative_path"],
                    "verified": True,
                    "sha256": local_info["sha256"],
                    "locationId": "local",
                    "kind": local_info["kind"],
                    "renamed": item["renamed"],
                })
            thumbs = [thumb_refs[asset_id]] if asset_id in thumb_refs else []
            tag_values = sorted(
                {t.strip() for t in item["tags"] if isinstance(t, str) and t.strip()},
                key=lambda s: (s.casefold(), s),
            )
            tag_rows = _merged_tags_for_rearchive(
                tag_values,
                _tag_source_from_plan(item.get("tag_source")),
                existing,
            )
            category = "video" if item["media_type"] == "video" else "photo" if item["media_type"] == "image" else "media"
            note_text = item["note"] or batch_note_text
            annotations = [{"text": note_text, "source": "batch_note"}] if note_text else []
            public_status = _normalize_public_status(existing.get("public_status")) if existing else "还没定"
            captured_at = item.get("captured_at") or (existing.get("capturedAt") if existing else "") or ""
            scene = item.get("scene") or (existing.get("scene") if existing else "") or ""
            duration_ms = item.get("duration_ms")
            if duration_ms is None and existing is not None:
                duration_ms = existing.get("durationMs")
            width = item.get("width")
            if width is None and existing is not None:
                width = existing.get("width")
            height = item.get("height")
            if height is None and existing is not None:
                height = existing.get("height")
            orientation = item.get("orientation") or (existing.get("orientation") if existing else "") or ""
            old_latest: JsonRecord = {}
            if isinstance(existing, dict):
                old_versions = existing.get("versions")
                if isinstance(old_versions, list) and old_versions and isinstance(old_versions[-1], dict):
                    old_latest = old_versions[-1]
            existing_facts_by = (existing.get("factsBy") or old_latest.get("factsBy")) if isinstance(existing, dict) else None
            if existing_facts_by == "human":
                facts_value = str(old_latest.get("facts") or "")
                facts_by_value: str | None = "human"
            else:
                facts_value = item["facts"]
                facts_by_value = item.get("facts_by") or None

            existing_tier_by = old_latest.get("tierBy")
            existing_tier = old_latest.get("tier")
            if existing_tier_by == "human" and existing_tier and item.get("tier_by") != "human":
                tier_value = existing_tier
                tier_by_value = "human"
                tier_reason_value = old_latest.get("tierReason")
            else:
                tier_value = item["tier"]
                tier_by_value = item.get("tier_by") or "metadata"
                tier_reason_value = item["tier_reason"] or None

            asset_payload: JsonRecord = {
                "asset_id": asset_id,
                "title": item["archived"],
                "category": category,
                "public_status": public_status,
                "card_path": f"cards/{asset_id}.asset.md",
                "icloud_copy": None,
                "source_project": None,
                "source": existing["source"] if existing else source_label,
                "source_relative_path": rel_full,
                "source_sha256": item["sha256"],
                "source_size": copied_sizes[asset_id],
                "notes": note_text,
                "batchNote": batch_note_text,
                "batchId": batch_id,
                "renamed": bool(rename),
                "sourceKind": item["source_kind"],
                "originalFilename": item["original"],
                "place": item["place"],
                **({"event": item["event"]} if "event" in item else {}),
                "scene": scene,
                "capturedAt": captured_at,
                "tags": tag_rows,
                "uses": [],
                "cuts": [],
                "facts": facts_value,
                "story": item["story"],
                "fit": item["fit"],
                "annotations": annotations,
                "thumbnails": thumbs,
                "locations": locs,
                "tier": tier_value,
                "tierBy": tier_by_value,
                "tierReason": tier_reason_value,
            }
            if facts_by_value:
                asset_payload["factsBy"] = facts_by_value
            if item.get("picture"):
                asset_payload["picture"] = item["picture"]
            if item.get("judge_prompt_version"):
                asset_payload["judgePromptVersion"] = item["judge_prompt_version"]
            if duration_ms is not None:
                asset_payload["durationMs"] = duration_ms
            if width is not None:
                asset_payload["width"] = width
            if height is not None:
                asset_payload["height"] = height
            if orientation:
                asset_payload["orientation"] = orientation
            working, _changed = asset_library_index.upsert_asset(working, asset_payload)
            updated_entry = asset_library_index.get_asset(working, asset_id)
            if existing is None:
                changes.append({
                    "asset_id": asset_id,
                    "action": "created",
                    "previous_entry": None,
                    "new_sha256": updated_entry["sha256"],
                    "new_version": updated_entry["version"],
                })
            elif existing != updated_entry:
                changes.append({
                    "asset_id": asset_id,
                    "action": "updated",
                    "previous_entry": existing,
                    "new_sha256": updated_entry["sha256"],
                    "new_version": updated_entry["version"],
                })

        if working != index:
            asset_library_index._write(idx_path, working)
        return prev_rev, working["revision"], changes


def _execute_journal(
    journal: JsonRecord,
    *,
    app: StudioApplication,
    target_root: Path | None = None,
    local_root: Path | None = None,
    best_cap_bytes: int = DEFAULT_LOCAL_BEST_CAP_BYTES,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    _copy_hook: Callable[[str, Path], None] | None = None,
    _publish_hook: Callable[[Path, Path], None] | None = None,
    _disk_usage: Callable[[Path], DiskUsage] | None = None,
    _thumb_generator: Callable[[JsonRecord, Path, Path], bool] | None = None,
) -> JsonRecord:
    with _batch_locked(app, journal["batch_id"]):
        journal_file = _journal_path(app, journal["batch_id"])
        if journal_file.exists() and not journal_file.is_symlink():
            try:
                fresh = json.loads(journal_file.read_text(encoding="utf-8"))
                if isinstance(fresh, dict):
                    journal = fresh
            except (OSError, ValueError, UnicodeDecodeError):
                pass
        return _execute_journal_unlocked(
            journal,
            app=app,
            target_root=target_root,
            local_root=local_root,
            best_cap_bytes=best_cap_bytes,
            chunk_size=chunk_size,
            _copy_hook=_copy_hook,
            _publish_hook=_publish_hook,
            _disk_usage=_disk_usage,
            _thumb_generator=_thumb_generator,
        )


def _execute_journal_unlocked(
    journal: JsonRecord,
    *,
    app: StudioApplication,
    target_root: Path | None = None,
    local_root: Path | None = None,
    best_cap_bytes: int = DEFAULT_LOCAL_BEST_CAP_BYTES,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    _copy_hook: Callable[[str, Path], None] | None = None,
    _publish_hook: Callable[[Path, Path], None] | None = None,
    _disk_usage: Callable[[Path], DiskUsage] | None = None,
    _thumb_generator: Callable[[JsonRecord, Path, Path], bool] | None = None,
) -> JsonRecord:
    journal_file = _journal_path(app, journal["batch_id"])
    resolved_local = _check_volume(local_root or local_media_root(), allow_create=True)
    receipt_file = _receipt_path(app, journal["receipt_id"])

    if journal.get("state") == "undone":
        raise ArchiveBatchError(409, "batch_undone", "这一批已经撤回了，不能再接着归档。")
    if journal.get("state") == "published" and receipt_file.exists():
        receipt = _load_immutable_receipt(receipt_file)
        return _public_result(receipt, resumed=True)

    resolved_target, missing_copies, is_external = _resolve_target_root(
        app,
        location_id=journal.get("location_id"),
        target_root=target_root,
        local_root=resolved_local,
    )
    published_rel = journal["published_rel"]
    staging_rel = journal["staging_rel"]
    published_dir = resolved_target / published_rel
    staging_dir = resolved_target / staging_rel
    items: list[JsonRecord] = journal["items"]
    completed: dict[str, JsonRecord] = journal.setdefault("completed", {})
    idx_dir = _index_path(app).parent
    thumb_fn = _thumb_generator or _generate_thumbnail

    # If a previous attempt crashed right after switching staging -> published, avoid recopying.
    manifest_in_published = published_dir / ARCHIVE_MANIFEST_FILENAME
    already_switched = published_dir.exists() and manifest_in_published.is_file()

    skipped_existing: list[str] = []
    if not already_switched:
        try:
            staging_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            if _is_disconnect(exc):
                raise ArchiveBatchError(503, "disk_disconnected", "归档盘已拔出，插回后可以接着归档。") from exc
            if exc.errno == errno.ENOSPC:
                raise ArchiveBatchError(507, "no_space", "目标盘空间不够了。") from exc
            raise ArchiveBatchError(503, "target_unreadable", "无法建立归档暂存目录。") from exc

        # We hold the exclusive per-batch lock, so leftover temp parts are guaranteed orphaned.
        _clean_orphan_staging_parts(staging_dir)

        for item in items:
            asset_id = item["asset_id"]
            dst = staging_dir / item["rel_in_batch"]
            recorded = completed.get(asset_id)
            if recorded and _verified_existing(dst, recorded.get("size"), item["sha256"]):
                skipped_existing.append(asset_id)
                continue
            try:
                written_size, transfer_mode = _copy_and_verify_one(
                    Path(item["source_path"]),
                    dst,
                    expected_sha256=item["sha256"],
                    chunk_size=chunk_size,
                    disk_usage_fn=_disk_usage,
                    copy_hook=_copy_hook,
                    asset_id=asset_id,
                )
            except ArchiveBatchError as exc:
                journal["last_error"] = {"code": exc.code, "asset_id": asset_id, "at": now_iso()}
                journal["state"] = "interrupted"
                _save_journal(journal_file, journal)
                raise
            completed[asset_id] = {
                "size": written_size,
                "sha256": item["sha256"],
                "relative_path": f"{published_rel}/{item['rel_in_batch']}",
                "transfer_mode": transfer_mode,
                "verified_at": now_iso(),
            }
            journal.pop("last_error", None)
            journal["state"] = "copying"
            _save_journal(journal_file, journal)

        # Tier rule: keep most recent "特别好" originals locally up to cap when target is external.
        local_copies: dict[str, JsonRecord] = journal.setdefault("local_copies", {})
        if is_external:
            best_items = sorted(
                (it for it in items if it.get("tier") == "特别好"),
                key=lambda it: (it.get("date") or "", it["asset_id"]),
                reverse=True,
            )
            used_local = 0
            for item in best_items:
                asset_id = item["asset_id"]
                src = Path(item["source_path"])
                size = completed[asset_id]["size"]
                if used_local + size <= best_cap_bytes:
                    local_rel = f"{published_rel}/{item['rel_in_batch']}"
                    local_dst = resolved_local / local_rel
                    local_mode = "cloned"
                    if not _verified_existing(local_dst, size, item["sha256"]):
                        _, local_mode = _copy_and_verify_one(
                            src,
                            local_dst,
                            expected_sha256=item["sha256"],
                            chunk_size=chunk_size,
                            disk_usage_fn=_disk_usage,
                            asset_id=asset_id,
                        )
                    else:
                        local_mode = (local_copies.get(asset_id) or {}).get("transfer_mode", "copied")
                    used_local += size
                    local_copies[asset_id] = {
                        "kind": "original",
                        "relative_path": local_rel,
                        "sha256": item["sha256"],
                        "size": size,
                        "transfer_mode": local_mode,
                    }
                else:
                    proxy_ext = ".jpg" if item["media_type"] == "image" else ".mp4"
                    proxy_rel = f"{published_rel}/.proxies/{asset_id}_{item['sha256'][:12]}{proxy_ext}"
                    proxy_dst = resolved_local / proxy_rel
                    ok = _generate_proxy_sample(item, src, proxy_dst)
                    if ok and proxy_dst.is_file():
                        local_copies[asset_id] = {
                            "kind": "proxy",
                            "relative_path": proxy_rel,
                            "sha256": file_sha256(proxy_dst),
                            "size": proxy_dst.stat().st_size,
                        }
                    else:
                        local_copies[asset_id] = {"kind": "proxy_pending", "relative_path": None}
            _save_journal(journal_file, journal)

        # Offline local thumbnails under asset index directory.
        thumb_refs: dict[str, str] = journal.setdefault("thumb_refs", {})
        for item in items:
            asset_id = item["asset_id"]
            if asset_id in thumb_refs and (idx_dir / thumb_refs[asset_id]).is_file():
                continue
            rel_thumb = f"thumbs/{asset_id}_{item['sha256'][:12]}.jpg"
            out_thumb = idx_dir / rel_thumb
            if thumb_fn(item, Path(item["source_path"]), out_thumb):
                thumb_refs[asset_id] = rel_thumb
        _save_journal(journal_file, journal)

        # Build staging manifest & batch note.
        manifest_files = [
            {
                "path": item["rel_in_batch"],
                "size": completed[item["asset_id"]]["size"],
                "sha256": item["sha256"],
                "asset_id": item["asset_id"],
                "original": item["original"],
                "renamed": item["renamed"],
                "tier": item["tier"],
                "source_kind": item["source_kind"],
            }
            for item in items
        ]
        manifest_payload = {
            "schema_version": 1,
            "tool": "archive_batch",
            "batch_id": journal["batch_id"],
            "batch_revision": journal["batch_revision"],
            "plan_id": journal["plan_id"],
            "plan_revision": journal["plan_revision"],
            "renamed": journal["rename"],
            "generated_at": now_iso(),
            "missing_copies": missing_copies,
            "files": manifest_files,
        }
        staging_manifest = staging_dir / ARCHIVE_MANIFEST_FILENAME
        write_json_atomic(staging_manifest, manifest_payload, random_temp=True, fsync=True, cleanup="error", allow_nan=False)

        mappings = [
            {
                "asset_id": item["asset_id"],
                "original": item["original"],
                "archived": item["archived"],
                "place": item.get("place", ""),
                "event": item.get("event", ""),
                "relative_path": f"{published_rel}/{item['rel_in_batch']}",
                "sha256": item["sha256"],
                "size": completed[item["asset_id"]]["size"],
                "tier": item["tier"],
                "renamed": item["renamed"],
                "source_kind": item["source_kind"],
                "local_copy_kind": (journal.get("local_copies") or {}).get(item["asset_id"], {}).get("kind"),
                "thumb_ref": thumb_refs.get(item["asset_id"]),
                "facts": item["facts"],
                "story": item["story"],
                "fit": item["fit"],
                "tags": item["tags"],
                "note": item["note"],
            }
            for item in items
        ]
        note_doc = build_batch_note(
            batch_id=journal["batch_id"],
            batch_revision=journal["batch_revision"],
            plan_id=journal["plan_id"],
            plan_revision=journal["plan_revision"],
            renamed=journal["rename"],
            place=journal.get("place", ""),
            event=journal.get("event", ""),
            scene=journal.get("scene", ""),
            note=journal.get("note", ""),
            mappings=mappings,
            skipped=journal.get("skipped", []),
            missing_copies=missing_copies,
            authorization={
                "ask_id": journal.get("ask_id"),
                "location_id": journal.get("location_id"),
                "source_kinds": sorted({it["source_kind"] for it in items}),
            },
        )
        write_batch_note(staging_dir, note_doc)

        expected_members = [item["rel_in_batch"] for item in items]
        verification = verify_target(
            staging_manifest,
            staging_dir,
            expected_members=expected_members,
            allow_extra=False,
            ignore_paths=_SIDECAR_NAMES,
        )
        if verification["status"] != "passed":
            journal["last_error"] = {"code": verification.get("error_code") or "verify_failed", "at": now_iso()}
            journal["state"] = "interrupted"
            _save_journal(journal_file, journal)
            code = verification.get("error_code") or "verify_failed"
            status = 503 if code == "disk_disconnected" else 409 if code in ("member_mismatch", "file_corrupted") else 422
            raise ArchiveBatchError(status, code, "归档前整批核对没通过，没有发布目录。")

        # Atomic switch: staging_dir -> published_dir.
        journal["state"] = "publishing"
        _save_journal(journal_file, journal)
        try:
            published_dir.parent.mkdir(parents=True, exist_ok=True)
            if _publish_hook is not None:
                _publish_hook(staging_dir, published_dir)
            if published_dir.exists():
                raise ArchiveBatchError(409, "target_occupied", "目标归档目录已经存在，请核对后再试。")
            os.replace(staging_dir, published_dir)
        except ArchiveBatchError:
            journal["state"] = "interrupted"
            _save_journal(journal_file, journal)
            raise
        except OSError as exc:
            journal["state"] = "interrupted"
            journal["last_error"] = {"code": "disk_disconnected" if _is_disconnect(exc) else "publish_failed", "at": now_iso()}
            _save_journal(journal_file, journal)
            if _is_disconnect(exc):
                raise ArchiveBatchError(503, "disk_disconnected", "发布时归档盘断开了，插回后可以接着完成。") from exc
            raise ArchiveBatchError(503, "publish_failed", "发布归档目录没有成功，可以稍后重试。") from exc
    else:
        expected_members = [item["rel_in_batch"] for item in items]
        verification = verify_target(
            manifest_in_published,
            published_dir,
            expected_members=expected_members,
            allow_extra=False,
            ignore_paths=_SIDECAR_NAMES,
        )
        if verification["status"] != "passed":
            raise ArchiveBatchError(409, verification.get("error_code") or "verify_failed", "已发布目录核对没通过，请先检查。")

    # Atomic asset index update (persist index_changes in journal so a crash before receipt keeps rollback info).
    copied_sizes = {item["asset_id"]: completed[item["asset_id"]]["size"] for item in items}
    thumb_refs = journal.get("thumb_refs") or {}
    local_copies = journal.get("local_copies") or {}
    if "index_changes" in journal and "new_index_revision" in journal:
        prev_idx_rev = int(journal["previous_index_revision"])
        new_idx_rev = int(journal["new_index_revision"])
        index_changes = list(journal["index_changes"])
    else:
        prev_idx_rev, new_idx_rev, index_changes = _update_index_for_batch(
            app,
            batch_id=journal["batch_id"],
            published_rel=published_rel,
            items=items,
            copied_sizes=copied_sizes,
            thumb_refs=thumb_refs,
            local_copies=local_copies,
            location_id=journal.get("location_id"),
            batch_note_text=journal.get("note", ""),
            rename=journal["rename"],
        )
        journal["previous_index_revision"] = prev_idx_rev
        journal["new_index_revision"] = new_idx_rev
        journal["index_changes"] = index_changes
        _save_journal(journal_file, journal)

    items_by_id = {item["asset_id"]: item for item in items}
    local_files_list = [
        {
            "asset_id": aid,
            "relative_path": info["relative_path"],
            "sha256": info["sha256"],
            "size": info["size"],
            "kind": info["kind"],
            "transfer_mode": info.get("transfer_mode", "copied"),
            "source_path": items_by_id[aid]["source_path"],
            "source_anchor": _source_anchor(
                Path(items_by_id[aid]["source_path"]),
                items_by_id[aid]["source_kind"],
                resolved_local,
            ),
        }
        for aid, info in sorted(local_copies.items())
        if info.get("relative_path")
    ]
    thumb_files_list = [
        {"asset_id": aid, "relative_path": rel}
        for aid, rel in sorted(thumb_refs.items())
    ]
    copied_files_list = [
        {
            "asset_id": item["asset_id"],
            "original": item["original"],
            "archived": item["archived"],
            "relative_path": f"{published_rel}/{item['rel_in_batch']}",
            "sha256": item["sha256"],
            "size": copied_sizes[item["asset_id"]],
            "source_kind": item["source_kind"],
            "source_path": item["source_path"],
            "source_anchor": _source_anchor(Path(item["source_path"]), item["source_kind"], resolved_local),
            "transfer_mode": completed[item["asset_id"]].get("transfer_mode", "copied"),
            "renamed": item["renamed"],
        }
        for item in items
    ]
    cloned_count = sum(1 for item in copied_files_list if item["transfer_mode"] == "cloned") + sum(
        1 for item in local_files_list if item["transfer_mode"] == "cloned"
    )
    copied_count = sum(1 for item in copied_files_list if item["transfer_mode"] != "cloned") + sum(
        1 for item in local_files_list if item["transfer_mode"] != "cloned"
    )

    receipt: JsonRecord = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "receipt_id": journal["receipt_id"],
        "batch_id": journal["batch_id"],
        "batch_revision": journal["batch_revision"],
        "plan_id": journal["plan_id"],
        "plan_revision": journal["plan_revision"],
        "renamed": bool(journal["rename"]),
        "key": journal["key"],
        "ask_id": journal.get("ask_id"),
        "location_id": journal.get("location_id"),
        "target_root": str(resolved_target),
        "local_root": str(resolved_local),
        "published_dir": published_rel,
        "staging_dir": staging_rel,
        "copied_files": copied_files_list,
        "local_files": local_files_list,
        "thumbnail_files": thumb_files_list,
        "cloned": cloned_count,
        "copied": copied_count,
        "skipped": list(journal.get("skipped") or []),
        "missing_copies": missing_copies,
        "previous_index_revision": prev_idx_rev,
        "new_index_revision": new_idx_rev,
        "index_changes": index_changes,
        "created_at": now_iso(),
    }
    receipt["digest"] = _receipt_digest(receipt)
    _save_immutable_receipt(receipt_file, receipt)

    journal["state"] = "published"
    journal["skipped_existing"] = skipped_existing
    journal.pop("last_error", None)
    _save_journal(journal_file, journal)
    return _public_result(receipt, resumed=bool(skipped_existing), skipped_existing=skipped_existing)


def _public_result(
    receipt: JsonRecord,
    *,
    resumed: bool = False,
    skipped_existing: list[str] | None = None,
) -> JsonRecord:
    return {
        "receiptId": receipt["receipt_id"],
        "batchId": receipt["batch_id"],
        "revision": receipt["batch_revision"],
        "planId": receipt["plan_id"],
        "renamed": bool(receipt["renamed"]),
        "state": "published",
        "publishedDir": receipt["published_dir"],
        "verified": [item["asset_id"] for item in receipt["copied_files"]],
        "missingCopies": list(receipt["missing_copies"]),
        "thumbRefs": [item["relative_path"] for item in receipt["thumbnail_files"]],
        "skipped": list(receipt.get("skipped") or []),
        "resumed": resumed,
        "skippedExisting": list(skipped_existing or []),
        "cloned": int(receipt.get("cloned", 0)),
        "copied": int(receipt.get("copied", len(receipt.get("copied_files") or []))),
    }


def archive_batch(
    *,
    plan_id: str,
    batch_revision: int,
    members: list[str] | tuple[str, ...],
    app: StudioApplication,
    location_id: str | None = None,
    key: str = "",
    ask_id: str | None = None,
    rename: bool = True,
    note: str | None = None,
    place: str | None = None,
    scene: str | None = None,
    target_root: Path | None = None,
    local_root: Path | None = None,
    kept_ids: set[str] | frozenset[str] | None = None,
    best_cap_bytes: int = DEFAULT_LOCAL_BEST_CAP_BYTES,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    lock_wait_seconds: float = 0.0,
    _copy_hook: Callable[[str, Path], None] | None = None,
    _publish_hook: Callable[[Path, Path], None] | None = None,
    _disk_usage: Callable[[Path], DiskUsage] | None = None,
    _thumb_generator: Callable[[JsonRecord, Path, Path], bool] | None = None,
) -> JsonRecord:
    """Archive one planned batch via copy -> read-back SHA-256 -> atomic publish."""
    if type(rename) is not bool:
        raise ArchiveBatchError(422, "invalid_rename_mode", "改名选项必须是布尔值。")
    resolved_local = _check_volume(local_root or local_media_root(), allow_create=True)
    plan, scan = _read_plan_and_scan(plan_id, app)
    items, skipped = _prepare_items(
        plan=plan,
        scan=scan,
        batch_revision=batch_revision,
        members=members,
        rename=rename,
        local_root=resolved_local,
        kept_ids=kept_ids,
    )
    batch_id = _make_batch_id(plan_id, batch_revision, list(members), rename)
    journal_file = _journal_path(app, batch_id)
    if journal_file.exists():
        with _batch_locked(app, batch_id, wait_seconds=lock_wait_seconds):
            journal = json.loads(journal_file.read_text(encoding="utf-8"))
            # A fresh archive_batch call with a new key may re-archive after a prior undo;
            # resume_archive and same-key replays still fail closed with 409 batch_undone.
            if not (journal.get("state") == "undone" and key and journal.get("key") != key):
                return _execute_journal_unlocked(
                    journal,
                    app=app,
                    target_root=target_root,
                    local_root=resolved_local,
                    best_cap_bytes=best_cap_bytes,
                    chunk_size=chunk_size,
                    _copy_hook=_copy_hook,
                    _publish_hook=_publish_hook,
                    _disk_usage=_disk_usage,
                    _thumb_generator=_thumb_generator,
                )
        batch_id = f"batch-{stable_json_hash([plan_id, batch_revision, sorted(members), bool(rename), key])[:16]}"
        journal_file = _journal_path(app, batch_id)

    with _batch_locked(app, batch_id, wait_seconds=lock_wait_seconds):
        if journal_file.exists():
            journal = json.loads(journal_file.read_text(encoding="utf-8"))
            return _execute_journal_unlocked(
                journal,
                app=app,
                target_root=target_root,
                local_root=resolved_local,
                best_cap_bytes=best_cap_bytes,
                chunk_size=chunk_size,
                _copy_hook=_copy_hook,
                _publish_hook=_publish_hook,
                _disk_usage=_disk_usage,
                _thumb_generator=_thumb_generator,
            )

        batch_place = str(place if place is not None else (plan.get("place") or ""))
        batch_scene = str(scene if scene is not None else (plan.get("scene") or ""))
        batch_note_text = str(note if note is not None else (plan.get("note") or ""))
        probe_roots: tuple[Path, ...] = (resolved_local,)
        if target_root is not None and Path(target_root).exists():
            probe_roots = (Path(target_root).resolve(), resolved_local)
        elif location_id:
            try:
                t_root, _, _ = _resolve_target_root(app, location_id=location_id, target_root=None, local_root=resolved_local)
                probe_roots = (t_root, resolved_local)
            except ArchiveBatchError:
                pass
        published_rel = _archive_subdir(items, batch_id, batch_place, roots=probe_roots)
        staging_rel = f"{Path(published_rel).parent.as_posix()}/.staging-{batch_id}-r{batch_revision}"
        receipt_id = f"rcpt-{stable_json_hash([batch_id, key or batch_id, batch_revision])[:20]}"

        journal = {
            "schema_version": 1,
            "batch_id": batch_id,
            "batch_revision": batch_revision,
            "plan_id": plan_id,
            "plan_revision": plan["revision"],
            "receipt_id": receipt_id,
            "key": key or batch_id,
            "ask_id": ask_id,
            "location_id": location_id,
            "rename": rename,
            "place": batch_place or str(items[0].get("place") or ""),
            "event": str(items[0].get("event") or ""),
            "scene": batch_scene,
            "note": batch_note_text,
            "published_rel": published_rel,
            "staging_rel": staging_rel,
            "items": items,
            "skipped": skipped,
            "completed": {},
            "local_copies": {},
            "thumb_refs": {},
            "state": "planned",
            "created_at": now_iso(),
        }
        _save_journal(journal_file, journal)
        return _execute_journal_unlocked(
            journal,
            app=app,
            target_root=target_root,
            local_root=resolved_local,
            best_cap_bytes=best_cap_bytes,
            chunk_size=chunk_size,
            _copy_hook=_copy_hook,
            _publish_hook=_publish_hook,
            _disk_usage=_disk_usage,
            _thumb_generator=_thumb_generator,
        )


def resume_archive(
    batch_id: str,
    *,
    app: StudioApplication,
    target_root: Path | None = None,
    local_root: Path | None = None,
    best_cap_bytes: int = DEFAULT_LOCAL_BEST_CAP_BYTES,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    _copy_hook: Callable[[str, Path], None] | None = None,
    _publish_hook: Callable[[Path, Path], None] | None = None,
    _disk_usage: Callable[[Path], DiskUsage] | None = None,
    _thumb_generator: Callable[[JsonRecord, Path, Path], bool] | None = None,
) -> JsonRecord:
    """Resume an interrupted batch archive without rewriting verified files."""
    journal_file = _journal_path(app, batch_id)
    try:
        if journal_file.is_symlink():
            raise ArchiveBatchError(503, "journal_unreadable", "归档进度记录异常。")
        journal = json.loads(journal_file.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ArchiveBatchError(404, "batch_not_found", "找不到这批归档的进度记录。") from exc
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise ArchiveBatchError(503, "journal_unreadable", "无法读取这批归档的进度记录。") from exc
    return _execute_journal(
        journal,
        app=app,
        target_root=target_root,
        local_root=local_root,
        best_cap_bytes=best_cap_bytes,
        chunk_size=chunk_size,
        _copy_hook=_copy_hook,
        _publish_hook=_publish_hook,
        _disk_usage=_disk_usage,
        _thumb_generator=_thumb_generator,
    )


def _check_not_in_use(receipt: JsonRecord, index: JsonRecord, app: StudioApplication) -> None:
    asset_ids = {item["asset_id"] for item in receipt.get("copied_files") or []}
    for item in receipt.get("local_files") or []:
        if item.get("asset_id"):
            asset_ids.add(item["asset_id"])
    try:
        used_map = project_usage.assets_in_use(app)
    except project_usage.UsageUnreadable as exc:
        raise ArchiveBatchError(503, "usage_unreadable", "没读到作品用了哪些素材，先没动") from exc
    if any(aid in used_map for aid in asset_ids):
        raise ArchiveBatchError(409, "in_use", "这批素材已经被作品剪辑工程占用，不能撤回。")


def _save_undo_state(undo_file: Path, undo_state: JsonRecord) -> None:
    undo_state["updated_at"] = now_iso()
    write_json_atomic(undo_file, undo_state, random_temp=True, fsync=True, cleanup="error", allow_nan=False)


def _source_offline_error() -> ArchiveBatchError:
    return ArchiveBatchError(409, "source_offline", "原来那张卡没插着，没法确认原片还在。插上再撤回")


def _anchor_missing(source_path: Path, source_anchor: object) -> bool:
    if isinstance(source_anchor, str) and source_anchor.strip():
        try:
            if not Path(source_anchor).exists():
                return True
        except OSError:
            return True
    parts = source_path.parts
    if len(parts) >= 3 and parts[0] == "/" and parts[1] == "Volumes":
        try:
            if not (Path("/Volumes") / parts[2]).exists():
                return True
        except OSError:
            return True
    return False


def _verify_undo_sources(
    receipt: JsonRecord,
    undo_file: Path,
    undo_state: JsonRecord,
    *,
    verify_hook: Callable[[str, Path], None] | None = None,
) -> None:
    """Confirm every original source file still exists with matching size and SHA-256."""
    verified_sources: dict[str, JsonRecord] = undo_state.setdefault("verified_sources", {})
    gone_count = 0
    checked_keys: set[str] = set()
    entries = list(receipt.get("copied_files") or [])
    for local_item in receipt.get("local_files") or []:
        if local_item.get("asset_id") not in {e.get("asset_id") for e in entries}:
            entries.append(local_item)

    for item in entries:
        cache_key = str(item.get("asset_id") or item.get("relative_path") or "")
        if cache_key in checked_keys:
            continue
        checked_keys.add(cache_key)
        source_raw = item.get("source_path")
        if not isinstance(source_raw, str) or not source_raw.strip():
            gone_count += 1
            continue
        source_path = Path(source_raw)
        if _anchor_missing(source_path, item.get("source_anchor")):
            raise _source_offline_error()
        try:
            st = source_path.lstat()
        except FileNotFoundError:
            gone_count += 1
            continue
        except OSError as exc:
            if _is_disconnect(exc):
                raise _source_offline_error() from exc
            gone_count += 1
            continue

        if not os.path.isfile(source_path) or source_path.is_symlink():
            gone_count += 1
            continue
        expected_size = item.get("size")
        expected_sha = item.get("sha256")
        if expected_size is not None and st.st_size != int(expected_size):
            gone_count += 1
            continue

        cached = verified_sources.get(cache_key)
        if (
            isinstance(cached, dict)
            and cached.get("size") == st.st_size
            and cached.get("mtime_ns") == st.st_mtime_ns
            and cached.get("sha256") == expected_sha
        ):
            continue

        try:
            if verify_hook is not None:
                verify_hook("source", source_path)
            actual_sha = file_sha256(source_path)
        except FileNotFoundError:
            gone_count += 1
            continue
        except OSError as exc:
            if _is_disconnect(exc):
                raise _source_offline_error() from exc
            raise _source_offline_error() from exc

        if actual_sha != expected_sha:
            gone_count += 1
            continue

        verified_sources[cache_key] = {
            "size": st.st_size,
            "mtime_ns": st.st_mtime_ns,
            "sha256": actual_sha,
        }
        _save_undo_state(undo_file, undo_state)

    if gone_count > 0:
        raise ArchiveBatchError(
            409,
            "source_gone",
            f"有 {gone_count} 个原来的位置已经没有了，撤回会把唯一一份弄没，先没动",
        )


def _verify_one_target_copy(
    file_path: Path,
    *,
    cache_key: str,
    expected_size: int | None,
    expected_sha: str,
    phase: Literal["started", "index_reverted", "undone"],
    undo_file: Path,
    undo_state: JsonRecord,
    error_message: str,
    verify_hook: Callable[[str, Path], None] | None = None,
) -> None:
    verified_archives: dict[str, JsonRecord] = undo_state.setdefault("verified_archives", {})
    try:
        st = file_path.lstat()
    except FileNotFoundError:
        if phase == "started":
            raise ArchiveBatchError(409, "index_modified", error_message)
        return
    except OSError as exc:
        if _is_disconnect(exc):
            raise ArchiveBatchError(503, "disk_disconnected", "撤回时归档盘断开了，插回后可重试。") from exc
        raise ArchiveBatchError(409, "index_modified", error_message) from exc

    if file_path.is_symlink() or not os.path.isfile(file_path):
        raise ArchiveBatchError(409, "index_modified", error_message)
    if expected_size is not None and st.st_size != int(expected_size):
        raise ArchiveBatchError(409, "index_modified", error_message)

    cached = verified_archives.get(cache_key)
    if (
        isinstance(cached, dict)
        and cached.get("size") == st.st_size
        and cached.get("mtime_ns") == st.st_mtime_ns
        and cached.get("sha256") == expected_sha
    ):
        return

    try:
        if verify_hook is not None:
            verify_hook("archive", file_path)
        actual_sha = file_sha256(file_path)
    except OSError as exc:
        if _is_disconnect(exc):
            raise ArchiveBatchError(503, "disk_disconnected", "撤回时归档盘断开了，插回后可重试。") from exc
        raise ArchiveBatchError(409, "index_modified", error_message) from exc
    if actual_sha != expected_sha:
        raise ArchiveBatchError(409, "index_modified", error_message)

    verified_archives[cache_key] = {
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "sha256": actual_sha,
    }
    _save_undo_state(undo_file, undo_state)


def _verify_undo_targets(
    receipt: JsonRecord,
    undo_file: Path,
    undo_state: JsonRecord,
    *,
    verify_hook: Callable[[str, Path], None] | None = None,
) -> tuple[Path, Path, Path, Path]:
    phase = str(undo_state.get("phase") or "started")
    removed_files = set(undo_state.get("removed_files") or [])
    removed_local = set(undo_state.get("removed_local_files") or [])

    target_root = _check_volume(Path(receipt["target_root"]), allow_create=False)
    archive_base = (target_root / ARCHIVE_ROOT_DIRNAME).resolve()
    published_dir = (target_root / receipt["published_dir"]).resolve()
    if not published_dir.is_relative_to(archive_base):
        raise ArchiveBatchError(422, "invalid_receipt_path", "回执里的归档路径不合法。")

    for item in receipt.get("copied_files") or []:
        rel = item["relative_path"]
        if rel in removed_files:
            continue
        file_path = (target_root / rel).resolve()
        if not file_path.is_relative_to(published_dir):
            raise ArchiveBatchError(422, "invalid_receipt_path", "回执里的文件路径超出归档目录。")
        _verify_one_target_copy(
            file_path,
            cache_key=f"archive:{rel}",
            expected_size=item.get("size"),
            expected_sha=item["sha256"],
            phase=phase,
            undo_file=undo_file,
            undo_state=undo_state,
            error_message="归档的那份已经被改过了，先没删。",
            verify_hook=verify_hook,
        )

    local_root = Path(receipt.get("local_root") or local_media_root()).resolve()
    local_archive_base = (local_root / ARCHIVE_ROOT_DIRNAME).resolve()
    for item in receipt.get("local_files") or []:
        rel = item["relative_path"]
        if rel in removed_local:
            continue
        local_file = (local_root / rel).resolve()
        if not local_file.is_relative_to(local_archive_base):
            raise ArchiveBatchError(422, "invalid_receipt_path", "回执里的本机副本路径不合法。")
        _verify_one_target_copy(
            local_file,
            cache_key=f"local:{rel}",
            expected_size=item.get("size"),
            expected_sha=item["sha256"],
            phase=phase,
            undo_file=undo_file,
            undo_state=undo_state,
            error_message="电脑上留的那份已经被改过了，先没删。",
            verify_hook=verify_hook,
        )

    return target_root, archive_base, published_dir, local_root


def undo_archive_batch(
    receipt_id: str,
    *,
    app: StudioApplication,
    key: str,
    _unlink_hook: Callable[[Path], None] | None = None,
    _verify_hook: Callable[[str, Path], None] | None = None,
) -> JsonRecord:
    """Undo a published archive batch using its immutable receipt.

    Verifies every original source file and archived copy before touching the
    index or deleting files. Refuses with ``409 source_gone``,
    ``409 source_offline``, ``409 index_modified``, or ``409 in_use``. Safe to
    resume across interrupted verification or deletion.
    """
    if not isinstance(key, str) or not key.strip():
        raise ArchiveBatchError(422, "invalid_key", "缺少撤回幂等键。")
    receipt = _load_immutable_receipt(_receipt_path(app, receipt_id))
    with _batch_locked(app, receipt["batch_id"]):
        return _undo_archive_batch_unlocked(
            receipt_id,
            receipt=receipt,
            app=app,
            key=key,
            _unlink_hook=_unlink_hook,
            _verify_hook=_verify_hook,
        )


def cancel_or_undo_batch(
    batch_id: str,
    *,
    app: StudioApplication,
    key: str,
    lock_wait_seconds: float = 5.0,
) -> JsonRecord:
    """Cancel an unpublished archive batch or undo a published/switched one under lock.

    Waits up to ``lock_wait_seconds`` for an active background worker to release the
    per-batch lock, otherwise raises 409 ``batch_busy``.
    """
    if not isinstance(batch_id, str) or not batch_id.strip() or not re.fullmatch(r"[A-Za-z0-9._-]+", batch_id.strip()):
        raise ArchiveBatchError(422, "invalid_batch_id", "归档批次编号不对。")
    if not isinstance(key, str) or not key.strip():
        raise ArchiveBatchError(422, "invalid_key", "缺少撤回幂等键。")
    bid = batch_id.strip()
    journal_file = _journal_path(app, bid)
    if not journal_file.exists():
        raise ArchiveBatchError(404, "batch_not_found", "没找到这一批归档记录。")

    lock_path = _batch_lock_path(app, bid)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        deadline = time.monotonic() + max(0.0, float(lock_wait_seconds))
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise ArchiveBatchError(409, "batch_busy", "后台正在接着入这一批，等它做完再撤回。") from exc
                time.sleep(0.05)

        try:
            journal = json.loads(journal_file.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            raise ArchiveBatchError(503, "journal_unreadable", "归档记录读不到，没有改动任何文件。") from exc
        if not isinstance(journal, dict):
            raise ArchiveBatchError(503, "journal_unreadable", "归档记录读不到，没有改动任何文件。")

        state = str(journal.get("state") or "")
        if state == "undone":
            return {"batchId": bid, "state": "undone", "alreadyUndone": True}

        receipt_id = journal.get("receipt_id")
        receipt_file = _receipt_path(app, receipt_id) if isinstance(receipt_id, str) and receipt_id else None
        if state == "published" and receipt_file is not None and receipt_file.exists():
            receipt = _load_immutable_receipt(receipt_file)
            return _undo_archive_batch_unlocked(receipt_id, receipt=receipt, app=app, key=key)

        resolved_local = _check_volume(getattr(app, "media_root", None) or local_media_root(), allow_create=True)
        resolved_target, _missing, _is_external = _resolve_target_root(
            app,
            location_id=journal.get("location_id"),
            target_root=None,
            local_root=resolved_local,
        )
        published_rel = journal.get("published_rel")
        published_dir = (resolved_target / published_rel) if isinstance(published_rel, str) and published_rel.strip() else None
        manifest_in_published = (published_dir / ARCHIVE_MANIFEST_FILENAME) if published_dir is not None else None
        already_switched = bool(
            published_dir is not None
            and published_dir.exists()
            and manifest_in_published is not None
            and manifest_in_published.is_file()
        )
        if already_switched:
            res = _execute_journal_unlocked(journal, app=app, local_root=resolved_local)
            fin_receipt_id = res["receiptId"]
            receipt = _load_immutable_receipt(_receipt_path(app, fin_receipt_id))
            return _undo_archive_batch_unlocked(fin_receipt_id, receipt=receipt, app=app, key=key)

        # Not yet switched (planned / copying / interrupted / publishing before rename):
        # verify every source file is still present with matching size before removing staging/local copies.
        items = list(journal.get("items") or [])
        completed = journal.get("completed") if isinstance(journal.get("completed"), dict) else {}
        gone_count = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            source_raw = item.get("source_path")
            if not isinstance(source_raw, str) or not source_raw.strip():
                gone_count += 1
                continue
            source_path = Path(source_raw)
            source_anchor = _source_anchor(source_path, str(item.get("source_kind") or "local"), resolved_local)
            if _anchor_missing(source_path, source_anchor):
                raise _source_offline_error()
            try:
                st = source_path.lstat()
            except FileNotFoundError:
                gone_count += 1
                continue
            except OSError as exc:
                if _is_disconnect(exc):
                    raise _source_offline_error() from exc
                raise _source_offline_error() from exc
            if source_path.is_symlink() or not os.path.isfile(source_path):
                gone_count += 1
                continue
            aid = str(item.get("asset_id") or "")
            expected_size = (completed.get(aid) or {}).get("size") if isinstance(completed.get(aid), dict) else None
            if expected_size is None:
                expected_size = item.get("size")
            if expected_size is not None and st.st_size != int(expected_size):
                gone_count += 1
                continue
        if gone_count > 0:
            raise ArchiveBatchError(409, "source_gone", "来源文件不在或变了，没有删暂存文件。")

        staging_rel = journal.get("staging_rel")
        if isinstance(staging_rel, str) and staging_rel.strip():
            archive_base = (resolved_target / ARCHIVE_ROOT_DIRNAME).resolve()
            candidate = resolved_target / staging_rel
            if (
                not candidate.is_symlink()
                and candidate.name.startswith(".staging-")
                and candidate.resolve(strict=False).is_relative_to(archive_base)
                and candidate.is_dir()
            ):
                shutil.rmtree(candidate)

        local_copies = journal.get("local_copies") if isinstance(journal.get("local_copies"), dict) else {}
        resolved_local_abs = resolved_local.resolve()
        for info in local_copies.values():
            if not isinstance(info, dict):
                continue
            rel = info.get("relative_path")
            expected_sha = info.get("sha256")
            if not isinstance(rel, str) or not rel.strip() or not isinstance(expected_sha, str) or not expected_sha:
                continue
            try:
                safe_rel = asset_library_index.validate_relative_path(rel, "local_copy")
            except (asset_library_index.AssetIndexError, ValueError):
                continue
            cand = resolved_local / safe_rel
            if cand.is_symlink() or not cand.is_file():
                continue
            if not cand.resolve(strict=False).is_relative_to(resolved_local_abs):
                continue
            try:
                if file_sha256(cand) == expected_sha:
                    cand.unlink(missing_ok=True)
            except OSError:
                continue

        journal["state"] = "undone"
        journal["undone_at"] = now_iso()
        _save_journal(journal_file, journal)
        return {"batchId": bid, "state": "undone", "cancelled": True}
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def _undo_archive_batch_unlocked(
    receipt_id: str,
    *,
    receipt: JsonRecord,
    app: StudioApplication,
    key: str,
    _unlink_hook: Callable[[Path], None] | None = None,
    _verify_hook: Callable[[str, Path], None] | None = None,
) -> JsonRecord:
    undo_file = _undo_path(app, receipt_id)

    try:
        undo_state = json.loads(undo_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        undo_state = {
            "receipt_id": receipt_id,
            "batch_id": receipt["batch_id"],
            "key": key,
            "phase": "started",
            "removed_files": [],
            "removed_local_files": [],
            "removed_assets": [],
            "restored_assets": [],
            "removed_thumbnails": [],
            "verified_sources": {},
            "verified_archives": {},
            "updated_at": now_iso(),
        }
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise ArchiveBatchError(503, "undo_unreadable", "撤回进度记录无法读取。") from exc

    if undo_state.get("phase") == "undone":
        return {
            "receiptId": receipt_id,
            "batchId": receipt["batch_id"],
            "state": "undone",
            "alreadyUndone": True,
            "removedFiles": list(undo_state.get("removed_files") or []),
            "removedAssets": list(undo_state.get("removed_assets") or []),
            "restoredAssets": list(undo_state.get("restored_assets") or []),
            "removedThumbnails": list(undo_state.get("removed_thumbnails") or []),
        }

    # Refuse undo immediately (without touching anything) when any file in the batch was renamed.
    if _batch_has_renamed_asset(receipt, app):
        raise ArchiveBatchError(409, "index_modified", "先把名字改回去，再撤回")

    # Step 0: Verify every original source and archived/local copy BEFORE touching index or files.
    _verify_undo_sources(receipt, undo_file, undo_state, verify_hook=_verify_hook)
    target_root, archive_base, published_dir, local_root = _verify_undo_targets(
        receipt,
        undo_file,
        undo_state,
        verify_hook=_verify_hook,
    )

    # Step 1: check in_use and revert index entries atomically.
    idx_path = _index_path(app)
    with asset_library_index._locked(idx_path):
        try:
            index = asset_library_index._upgrade(asset_library_index._read(idx_path))
        except FileNotFoundError:
            index = asset_library_index.empty_index()
        _check_not_in_use(receipt, index, app)

        if undo_state.get("phase") == "started":
            rows_by_id = {row["asset_id"]: row for row in index["assets"]}
            removed_assets: list[str] = []
            restored_assets: list[str] = []
            dirty = False

            for change in receipt.get("index_changes") or []:
                aid = change["asset_id"]
                action = change["action"]
                current_row = rows_by_id.get(aid)
                if action == "created":
                    if current_row is None:
                        continue
                    if current_row["sha256"] != change["new_sha256"] or current_row["version"] != change["new_version"]:
                        raise ArchiveBatchError(409, "index_modified", "这条素材记录后来被改过，不能整批撤回。")
                    rows_by_id.pop(aid)
                    removed_assets.append(aid)
                    dirty = True
                elif action == "updated":
                    previous = change["previous_entry"]
                    if current_row == previous:
                        continue
                    if current_row is None or current_row["sha256"] != change["new_sha256"] or current_row["version"] != change["new_version"]:
                        raise ArchiveBatchError(409, "index_modified", "这条素材记录后来被改过，不能整批撤回。")
                    rows_by_id[aid] = deepcopy(previous)
                    restored_assets.append(aid)
                    dirty = True

            if dirty:
                rebuilt = asset_library_index._build_index(index, index["revision"] + 1, list(rows_by_id.values()))
                asset_library_index._write(idx_path, rebuilt)
            undo_state["removed_assets"] = removed_assets
            undo_state["restored_assets"] = restored_assets
            undo_state["phase"] = "index_reverted"
            _save_undo_state(undo_file, undo_state)

    # Step 2: remove ONLY copied archive files & sidecars under target_root/published_dir.
    removed_files = list(undo_state.get("removed_files") or [])
    for item in receipt.get("copied_files") or []:
        rel = item["relative_path"]
        file_path = (target_root / rel).resolve()
        if not file_path.is_relative_to(published_dir):
            raise ArchiveBatchError(422, "invalid_receipt_path", "回执里的文件路径超出归档目录。")
        if file_path.exists() or file_path.is_symlink():
            try:
                if _unlink_hook is not None:
                    _unlink_hook(file_path)
                file_path.unlink(missing_ok=True)
            except OSError as exc:
                if _is_disconnect(exc):
                    raise ArchiveBatchError(503, "disk_disconnected", "撤回时归档盘断开了，插回后可重试。") from exc
                raise ArchiveBatchError(503, "undo_failed", "移除归档副本没有成功，请重试。") from exc
            if rel not in removed_files:
                removed_files.append(rel)
            undo_state["removed_files"] = removed_files
            _save_undo_state(undo_file, undo_state)

    for sidecar in _SIDECAR_NAMES:
        sc_path = published_dir / sidecar
        if sc_path.exists() or sc_path.is_symlink():
            sc_path.unlink(missing_ok=True)

    # Remove empty proxy folders and empty published/year directories (keep ARCHIVE_ROOT_DIRNAME itself).
    if published_dir.exists():
        for dirpath, _dirnames, filenames in os.walk(published_dir, topdown=False):
            if not filenames:
                try:
                    Path(dirpath).rmdir()
                except OSError:
                    pass
        _remove_empty_parents(published_dir.parent, archive_base)

    staging_rel = receipt.get("staging_dir")
    if staging_rel:
        staging_dir = (target_root / staging_rel).resolve()
        if staging_dir.is_relative_to(archive_base) and staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=False)

    # Step 3: remove local best-tier copies created by this batch (if separate from target_root).
    local_archive_base = (local_root / ARCHIVE_ROOT_DIRNAME).resolve()
    removed_local_files = list(undo_state.get("removed_local_files") or [])
    for item in receipt.get("local_files") or []:
        rel = item["relative_path"]
        local_file = (local_root / rel).resolve()
        if local_file.is_relative_to(local_archive_base) and (local_file.exists() or local_file.is_symlink()):
            local_file.unlink(missing_ok=True)
            if rel not in removed_local_files:
                removed_local_files.append(rel)
            undo_state["removed_local_files"] = removed_local_files
            _save_undo_state(undo_file, undo_state)
            _remove_empty_parents(local_file.parent, local_archive_base)

    # Step 4: remove generated thumbnails strictly inside asset_index_dir.
    idx_dir = idx_path.parent.resolve()
    removed_thumbs = list(undo_state.get("removed_thumbnails") or [])
    for thumb in receipt.get("thumbnail_files") or []:
        rel = thumb["relative_path"]
        thumb_path = (idx_dir / rel).resolve()
        if thumb_path.is_relative_to(idx_dir) and (thumb_path.exists() or thumb_path.is_symlink()):
            thumb_path.unlink(missing_ok=True)
            if rel not in removed_thumbs:
                removed_thumbs.append(rel)

    # Mark batch journal as undone so resume_archive cannot republish it.
    j_path = _journal_path(app, receipt["batch_id"])
    if j_path.exists():
        try:
            j_data = json.loads(j_path.read_text(encoding="utf-8"))
            j_data["state"] = "undone"
            j_data["undone_at"] = now_iso()
            _save_journal(j_path, j_data)
        except (OSError, ValueError):
            pass

    undo_state["removed_files"] = removed_files
    undo_state["removed_local_files"] = removed_local_files
    undo_state["removed_thumbnails"] = removed_thumbs
    undo_state["phase"] = "undone"
    _save_undo_state(undo_file, undo_state)

    return {
        "receiptId": receipt_id,
        "batchId": receipt["batch_id"],
        "state": "undone",
        "alreadyUndone": False,
        "removedFiles": removed_files,
        "removedAssets": list(undo_state.get("removed_assets") or []),
        "restoredAssets": list(undo_state.get("restored_assets") or []),
        "removedThumbnails": removed_thumbs,
    }


def _handle_archive(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "footage.archive.undo":
            data = undo_archive_batch(value["receiptId"], app=ctx.app, key=value["key"])
            return 200, {"ok": True, "data": data}
        if value.get("resume") and value.get("batchId"):
            data = resume_archive(value["batchId"], app=ctx.app)
            return 200, {"ok": True, "data": data}
        data = archive_batch(
            plan_id=value["planId"],
            batch_revision=value["batchRevision"],
            members=value["members"],
            app=ctx.app,
            location_id=value.get("locationId"),
            key=value.get("key", ""),
            ask_id=value.get("askId"),
            rename=value.get("rename", True),
            note=value.get("note"),
            place=value.get("place"),
            scene=value.get("scene"),
        )
        return 200, {"ok": True, "data": data}
    except ArchiveBatchError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "permission_denied", "message": "没有读写归档位置的权限。"}}
    except OSError as exc:
        if _is_disconnect(exc):
            return 503, {"ok": False, "error": {"code": "disk_disconnected", "message": "归档盘已拔出，插回后再试。"}}
        if exc.errno == errno.ENOSPC:
            return 507, {"ok": False, "error": {"code": "no_space", "message": "目标盘空间不够了。"}}
        return 503, {"ok": False, "error": {"code": "archive_failed", "message": "归档暂时没有完成，原片没有动。"}}


def _collect_rename_asset_ids(record: JsonValue) -> set[str]:
    found: set[str] = set()
    if isinstance(record, dict):
        for key in ("assetId", "asset_id"):
            val = record.get(key)
            if isinstance(val, str) and val:
                found.add(val)
        for key in ("items", "members", "renames", "entries", "groups"):
            val = record.get(key)
            if isinstance(val, list):
                for child in val:
                    found.update(_collect_rename_asset_ids(child))
    elif isinstance(record, list):
        for child in record:
            found.update(_collect_rename_asset_ids(child))
    return found


def _batch_has_renamed_asset(receipt: JsonRecord, app: StudioApplication) -> bool:
    copied = [item for item in (receipt.get("copied_files") or []) if isinstance(item, dict)]
    expected_by_id = {
        str(item["asset_id"]): (str(item.get("relative_path") or ""), str(item.get("sha256") or ""))
        for item in copied
        if item.get("asset_id")
    }
    asset_ids = set(expected_by_id)
    for change in receipt.get("index_changes") or []:
        if isinstance(change, dict) and change.get("asset_id"):
            asset_ids.add(str(change["asset_id"]))
    if not asset_ids:
        return False

    # 1. Active rename records written by archive_rename under <state_dir>/archive-renames/.
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is not None:
        renames_dir = Path(state_dir) / "archive-renames"
        if renames_dir.is_dir():
            for path in renames_dir.glob("*.json"):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError, UnicodeDecodeError):
                    continue
                if not isinstance(data, dict):
                    continue
                state = str(data.get("state") or data.get("phase") or "")
                if state in {"undone", "reverted", "cancelled", "failed"}:
                    continue
                if _collect_rename_asset_ids(data) & asset_ids:
                    return True

    # 2. Index entry still has the same content hash but points to a different relative path.
    try:
        idx_path = _index_path(app)
        if idx_path.is_file():
            index = asset_library_index.load_index(idx_path)
            for aid, (expected_rel, expected_sha) in expected_by_id.items():
                if not expected_rel or not expected_sha:
                    continue
                row = asset_library_index.get_asset(index, aid)
                if (
                    row is not None
                    and row.get("sha256") == expected_sha
                    and row.get("source_relative_path") != expected_rel
                    and row.get("batchId") in (None, receipt.get("batch_id"))
                ):
                    return True
    except (ArchiveBatchError, asset_library_index.AssetIndexError, OSError, ValueError):
        pass
    return False


def _backfill_lock_path(app: StudioApplication) -> Path:
    return _store_root(app) / "backfill.lock"


def _backfill_progress_path(app: StudioApplication) -> Path:
    return _store_root(app) / "backfill-progress.json"


def _backfill_candidate_roots(app: StudioApplication, idx_path: Path) -> list[Path]:
    roots: list[Path] = []
    seen: set[Path] = set()

    def add(raw: object) -> None:
        if not raw:
            return
        try:
            resolved = Path(raw).resolve()
        except (OSError, ValueError, TypeError):
            return
        if resolved not in seen and resolved.is_dir():
            seen.add(resolved)
            roots.append(resolved)

    add(getattr(app, "media_root", None) or local_media_root())
    add(idx_path.parent)
    archive_roots = getattr(app, "archive_roots", None)
    if isinstance(archive_roots, dict):
        for path in archive_roots.values():
            add(path)
    loc_store = getattr(app, "archive_location_store", None)
    resolver = getattr(app, "resolve_archive_location", None)
    if loc_store is not None and callable(resolver):
        try:
            cfg = loc_store.load()
            for loc in getattr(cfg, "locations", ()):
                add(resolver(loc.location_id))
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
            LOGGER.warning("archive_batch backfill location roots unreadable: %s", type(exc).__name__)
    store = getattr(app, "store", None)
    if store is not None:
        try:
            for project in store.list_projects():
                if not isinstance(project, dict):
                    continue
                ws = project.get("local_workspace")
                pid = project.get("id")
                if isinstance(ws, dict) and ws.get("connected") and isinstance(pid, str) and pid:
                    try:
                        add(store.local_workspace_path(pid))
                    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
                        LOGGER.warning(
                            "archive_batch backfill workspace unreadable: project=%s error=%s",
                            pid,
                            type(exc).__name__,
                        )
                        continue
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
            LOGGER.warning("archive_batch backfill project list unreadable: %s", type(exc).__name__)
    return roots


def _resolve_backfill_file(asset: JsonRecord, roots: list[Path]) -> Path | None:
    versions = asset.get("versions") if isinstance(asset.get("versions"), list) else []
    latest = versions[-1] if versions and isinstance(versions[-1], dict) else {}
    rel_candidates: list[str] = []
    locations = latest.get("locations") if isinstance(latest.get("locations"), list) else []
    for loc in locations:
        if isinstance(loc, dict) and isinstance(loc.get("path"), str):
            rel_candidates.append(loc["path"])
    for field in ("source_relative_path", "icloud_copy"):
        val = asset.get(field)
        if isinstance(val, str):
            rel_candidates.append(val)
    for rel_raw in rel_candidates:
        try:
            safe_rel = asset_library_index.validate_relative_path(rel_raw, "asset_location")
        except (asset_library_index.AssetIndexError, ValueError):
            continue
        for root in roots:
            candidate = root / safe_rel
            try:
                if candidate.is_symlink():
                    continue
                resolved = candidate.resolve(strict=True)
                if resolved.is_relative_to(root) and resolved.is_file():
                    return resolved
            except (OSError, RuntimeError, ValueError):
                continue
    return None


def _asset_needs_backfill(asset: JsonRecord) -> str | None:
    kind = _infer_media_kind(Path(str(asset.get("source_relative_path") or "")), str(asset.get("category") or ""))
    if kind not in ("video", "photo"):
        return None
    missing_orient = not (isinstance(asset.get("orientation"), str) and asset["orientation"] in _ORIENTATION_LABELS)
    missing_dims = _positive_int(asset.get("width")) is None or _positive_int(asset.get("height")) is None
    missing_dur = kind == "video" and asset.get("durationMs") is None
    if missing_orient or missing_dims or missing_dur:
        return kind
    return None


def _load_backfill_progress(path: Path) -> JsonRecord | None:
    if not path.exists():
        return {"schema_version": 1, "done": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        LOGGER.warning("archive_batch backfill progress unreadable: %s", type(exc).__name__)
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("done"), dict):
        LOGGER.warning("archive_batch backfill progress invalid")
        return None
    return raw


def _flush_backfill_batch(
    idx_path: Path,
    progress_path: Path,
    progress: JsonRecord,
    pending_updates: list[tuple[str, str, str, JsonRecord]],
    pending_done: dict[str, dict[str, str]],
) -> bool:
    """Merge pending metadata into the index in a single write, then persist done."""
    if not pending_updates and not pending_done:
        return True
    skipped_keys: set[str] = set()
    if pending_updates:
        with asset_library_index._locked(idx_path):
            try:
                current_index = asset_library_index._upgrade(asset_library_index._read(idx_path))
            except FileNotFoundError:
                return False
            rows_by_id = {row["asset_id"]: row for row in current_index["assets"]}
            dirty = False
            for aid, sha, kind, probed in pending_updates:
                current = rows_by_id.get(aid)
                if current is None or (current.get("sha256") or current.get("source_sha256")) != sha:
                    # Asset was removed or modified mid-backfill; leave it untouched and retry later.
                    skipped_keys.add(f"{aid}:{sha}")
                    continue
                patch: JsonRecord = {}
                if not (isinstance(current.get("orientation"), str) and current["orientation"] in _ORIENTATION_LABELS):
                    if probed["orientation"] is not None:
                        patch["orientation"] = probed["orientation"]
                    if probed["width"] is not None:
                        patch["width"] = probed["width"]
                    if probed["height"] is not None:
                        patch["height"] = probed["height"]
                else:
                    if _positive_int(current.get("width")) is None and probed["width"] is not None:
                        patch["width"] = probed["width"]
                    if _positive_int(current.get("height")) is None and probed["height"] is not None:
                        patch["height"] = probed["height"]
                if kind == "video" and current.get("durationMs") is None and probed["durationMs"] is not None:
                    patch["durationMs"] = probed["durationMs"]
                if not current.get("capturedAt") and probed["capturedAt"]:
                    patch["capturedAt"] = probed["capturedAt"]
                if patch:
                    rows_by_id[aid] = {**current, **patch}
                    dirty = True
            if dirty:
                rebuilt = asset_library_index._build_index(
                    current_index,
                    current_index["revision"] + 1,
                    list(rows_by_id.values()),
                )
                asset_library_index._write(idx_path, rebuilt)

    # Record done ONLY after the index write succeeded.
    done: JsonRecord = progress["done"]
    wrote_done = False
    for key, info in pending_done.items():
        if key in skipped_keys:
            continue
        done[key] = info
        wrote_done = True
    if wrote_done:
        write_json_atomic(progress_path, progress, random_temp=True, cleanup="error", allow_nan=False)
    pending_updates.clear()
    pending_done.clear()
    return True


def _run_backfill_worker(app: StudioApplication, lock_fd: int) -> None:
    try:
        idx_path = _index_path(app)
        if not idx_path.is_file():
            return
        progress_path = _backfill_progress_path(app)
        progress = _load_backfill_progress(progress_path)
        if progress is None:
            return
        done: JsonRecord = progress["done"]
        index = asset_library_index.load_index(idx_path)
        roots = _backfill_candidate_roots(app, idx_path)

        candidates: list[tuple[str, str, str, JsonRecord]] = []
        for asset in index.get("assets") or []:
            if not isinstance(asset, dict):
                continue
            aid = asset.get("asset_id")
            sha = asset.get("sha256") or asset.get("source_sha256")
            if not isinstance(aid, str) or not isinstance(sha, str):
                continue
            key = f"{aid}:{sha}"
            if key in done:
                continue
            kind = _asset_needs_backfill(asset)
            if kind is None:
                continue
            candidates.append((aid, sha, kind, asset))

        pending_updates: list[tuple[str, str, str, JsonRecord]] = []
        pending_done: dict[str, dict[str, str]] = {}
        last_probe = 0.0
        last_flush = time.monotonic()
        skip_videos = False
        skip_photos = False

        for aid, sha, kind, asset in candidates:
            if (kind == "video" and skip_videos) or (kind == "photo" and skip_photos):
                continue
            file_path = _resolve_backfill_file(asset, roots)
            if file_path is None:
                # Offline or unreachable right now: do not permanently mark done.
                continue
            if _is_dataless_placeholder(file_path):
                # iCloud placeholder: never open it or mark it done.
                continue
            wait = _BACKFILL_INTERVAL_SECONDS - (time.monotonic() - last_probe)
            if wait > 0:
                time.sleep(wait)
            last_probe = time.monotonic()
            probed = _probe_media_facts(file_path, kind)
            status = probed.get("status")
            reason = probed.get("reason")
            if status == "retry":
                if kind == "video" and reason == "ffprobe_missing":
                    skip_videos = True
                    LOGGER.warning("archive_batch backfill: ffprobe not found, skipping videos")
                elif kind == "photo" and reason == "pillow_missing":
                    skip_photos = True
                    LOGGER.warning("archive_batch backfill: Pillow not found, skipping photos")
                continue

            key = f"{aid}:{sha}"
            if status == "ok":
                has_useful = (
                    probed["orientation"] is not None
                    or probed["width"] is not None
                    or probed["height"] is not None
                    or (kind == "video" and probed["durationMs"] is not None)
                    or bool(probed["capturedAt"])
                )
                if has_useful:
                    pending_updates.append((aid, sha, kind, probed))
                pending_done[key] = {"at": now_iso(), "status": "ok"}
            else:
                pending_done[key] = {"at": now_iso(), "status": "unreadable"}

            if len(pending_done) >= _BACKFILL_BATCH_SIZE or (time.monotonic() - last_flush) >= _BACKFILL_FLUSH_SECONDS:
                if not _flush_backfill_batch(idx_path, progress_path, progress, pending_updates, pending_done):
                    return
                last_flush = time.monotonic()

        if pending_updates or pending_done:
            _flush_backfill_batch(idx_path, progress_path, progress, pending_updates, pending_done)
    except Exception:
        LOGGER.exception("archive_batch backfill worker failed")
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(lock_fd)
        except OSError:
            pass


def footage_boot(app: StudioApplication) -> None:
    """Start at most one background metadata backfill worker per state_dir (<=5 files/sec)."""
    lock_fd: int | None = None
    try:
        lock_path = _backfill_lock_path(app)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(lock_fd)
            return
        thread = threading.Thread(
            target=_run_backfill_worker,
            args=(app, lock_fd),
            name=f"archive-backfill-{lock_path.parent.parent.name}",
            daemon=True,
        )
        lock_fd = None  # Ownership transferred to worker thread.
        thread.start()
    except Exception:
        LOGGER.exception("archive_batch footage_boot failed")
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(lock_fd)
            except OSError:
                pass


def footage_bindings():
    """Expose footage.archive and footage.archive.undo for studio.routes.footage."""
    text = {"type": "string", "minLength": 1}
    nullable_text = {"type": ["string", "null"]}
    error = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    archive_ok = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {
            "ok": {"const": True},
            "data": {
                "type": "object",
                "required": ["receiptId", "batchId", "revision", "verified", "missingCopies", "thumbRefs", "renamed"],
            },
        },
    }
    undo_ok = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {
            "ok": {"const": True},
            "data": {
                "type": "object",
                "required": ["receiptId", "batchId", "state", "alreadyUndone", "removedFiles", "removedAssets"],
            },
        },
    }
    yield {
        "op": "footage.archive",
        "authorization": "approval",
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "oneOf": [
                {"required": ["planId", "batchRevision", "members"]},
                {"required": ["batchId", "resume"]},
            ],
            "properties": {
                "planId": text,
                "batchRevision": {"type": "integer", "minimum": 1},
                "members": {"type": "array", "items": {"type": "string"}},
                "locationId": nullable_text,
                "key": {"type": "string"},
                "askId": nullable_text,
                "rename": {"type": "boolean"},
                "note": {"type": "string", "maxLength": 1000},
                "place": {"type": "string", "maxLength": 120},
                "scene": {"type": "string", "maxLength": 120},
                "batchId": text,
                "resume": {"type": "boolean"},
                "revision": {"type": ["integer", "string"]},
            },
        },
        "responses": {
            "200": archive_ok,
            **{code: error for code in ("400", "403", "404", "409", "422", "428", "503", "507")},
        },
    }, _handle_archive

    yield {
        "op": "footage.archive.undo",
        "authorization": "approval",
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["receiptId", "key"],
            "properties": {
                "receiptId": text,
                "key": text,
                "revision": {"type": ["integer", "string"]},
            },
        },
        "responses": {
            "200": undo_ok,
            **{code: error for code in ("400", "403", "404", "409", "422", "428", "503")},
        },
    }, _handle_archive

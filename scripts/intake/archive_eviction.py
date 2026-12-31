#!/usr/bin/env python3
"""Safe project-copy eviction, per-item library cleanup, and 30-day trash restore.

Two intentionally separate gates live here:
1. ``evict_copy`` (F06 legacy gate): strictly for freeing the local computer copy
   when two OTHER independent volumes hold fresh verified copies AND two distinct
   editors passed reopen checks. Writes an eviction manifest in the project folder
   before moving the local copy into recoverable trash.
2. ``list_cleanable`` / ``clean_redundant`` (inbox-clean): never uses the F06 dual-
   volume/dual-editor gate. Evaluates three categories (``exact_dup``, ``too_short``,
   ``proxy_has_master``) item-by-item, re-checks non-use and kept-file hash / master
   readability under lock, then moves selected items into recoverable trash for 30 days.
"""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


import sys as _sys
from pathlib import Path as _Path

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from atomic_write import write_json_atomic
from constants import (
    MIN_USABLE_VIDEO_DURATION_SECONDS,
    REASON_CAMERA_LOW_RES_PROXY,
    REASON_DURATION_TOO_SHORT,
    REASON_HASH_DUPLICATE,
)
from intake import asset_library_index
from media import file_sha256, media_id
from media_ops.media_delete_recommendations import (
    CANDIDATE_STATE,
    candidate_number_for_evidence,
    confirm_delete_selection,
)
from media_ops.media_trash_flow import (
    MediaTrashFlow,
    TrashBackend,
    MediaTrashFlowError,
    get_system_trash_backend,
)
from runtime_paths import local_media_root

RECEIPT_SCHEMA_VERSION = 1
MANIFEST_SCHEMA_VERSION = 1
DEFAULT_RETENTION_DAYS = 30
DEFAULT_VERIFICATION_MAX_AGE_DAYS = 30
DEFAULT_REOPEN_MAX_AGE_DAYS = 30
MANIFEST_FILENAME = "archive-eviction-manifest.json"
RECEIPTS_SUBPATH = Path("settings") / "archive-eviction" / "trash-receipts.json"
SYSTEM_TRASH_REGISTRY_SUBPATH = Path("settings") / "archive-eviction" / "system-trash.json"
MANIFESTS_DIR_SUBPATH = Path("settings") / "archive-eviction" / "manifests"

CLEAN_KIND_EXACT_DUP = "exact_dup"
CLEAN_KIND_TOO_SHORT = "too_short"
CLEAN_KIND_PROXY = "proxy_has_master"
CLEAN_KINDS = (CLEAN_KIND_EXACT_DUP, CLEAN_KIND_TOO_SHORT, CLEAN_KIND_PROXY)

_VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm"})
_HIGH_RES_EXTENSIONS = frozenset({".mp4", ".mov", ".m4v"})
_PAIRED_PROTECTED_EXTENSIONS = frozenset({".lrv", ".insv", ".osv"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MEDIA_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_LOGGER = logging.getLogger(__name__)

VolumeResolver = Callable[[Path], tuple[int | str, str]]
MasterProbe = Callable[[Path], bool]


class ArchiveEvictionError(Exception):
    """Fail-closed error carrying HTTP status, stable code, and safe Chinese text."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        details: Mapping[str, JsonValue] | None = None,
    ) -> None:
        self.status = status
        self.code = code
        self.error_code = code
        self.message = message
        self.details = dict(details or {})
        super().__init__(message)


def _utc_now(now: datetime | None = None) -> datetime:
    current = now if now is not None else datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        return current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return _utc_now(dt).isoformat().replace("+00:00", "Z")


def _parse_iso(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return _utc_now(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _state_dir(app: StudioApplication) -> Path:
    store = getattr(app, "store", None)
    if store is not None and getattr(store, "state_dir", None) is not None:
        return Path(store.state_dir).expanduser().resolve()
    settings_dir = getattr(app, "settings_dir", None)
    if settings_dir is not None:
        return Path(settings_dir).expanduser().resolve().parent
    raise ArchiveEvictionError(503, "state_unavailable", "制作台状态目录不可用，原来的文件没有动")


def _receipts_path(app: StudioApplication) -> Path:
    return _state_dir(app) / RECEIPTS_SUBPATH


def _index_path(app: StudioApplication) -> Path:
    path = getattr(app, "asset_index_path", None)
    if path is not None:
        return Path(path)
    return _state_dir(app) / "asset-library" / "index.json"


def _resolve_work_root(app: StudioApplication, work_root: Path | str | None = None) -> Path:
    if work_root is not None:
        return Path(work_root).expanduser().resolve()
    app_root = getattr(app, "media_root", None)
    if app_root is not None:
        return Path(app_root).expanduser().resolve()
    return local_media_root().resolve()


def _resolve_trash_backend(app: StudioApplication, trash_backend: TrashBackend | None = None) -> TrashBackend:
    if trash_backend is not None:
        return trash_backend
    registry_path = _state_dir(app) / SYSTEM_TRASH_REGISTRY_SUBPATH
    factory = getattr(app, "trash_backend_factory", None)
    if callable(factory):
        return factory(sys.platform, registry_path)
    return get_system_trash_backend(sys.platform, registry_path=registry_path)


@contextmanager
def _eviction_lock(app: StudioApplication):
    lock_target = _receipts_path(app)
    with asset_library_index._locked(lock_target):
        yield


def _load_receipt_ledger(app: StudioApplication) -> JsonRecord:
    path = _receipts_path(app)
    try:
        raw_text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"schema_version": RECEIPT_SCHEMA_VERSION, "receipts": {}, "keys": {}}
    except OSError as exc:
        raise ArchiveEvictionError(
            503, "receipts_unreadable", "最近删除记录读不到，原来的文件没有动"
        ) from exc
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ArchiveEvictionError(
            503, "receipts_unreadable", "最近删除记录已损坏，原来的文件没有动"
        ) from exc
    if (
        not isinstance(data, dict)
        or data.get("schema_version") != RECEIPT_SCHEMA_VERSION
        or not isinstance(data.get("receipts"), dict)
        or not isinstance(data.get("keys", {}), dict)
    ):
        raise ArchiveEvictionError(
            503, "receipts_unreadable", "最近删除记录格式无效，原来的文件没有动"
        )
    return {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "receipts": dict(data["receipts"]),
        "keys": dict(data.get("keys", {})),
    }


def _save_receipt_ledger(app: StudioApplication, ledger: Mapping[str, JsonValue]) -> None:
    path = _receipts_path(app)
    payload = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "receipts": dict(ledger["receipts"]),
        "keys": dict(ledger.get("keys", {})),
    }
    try:
        write_json_atomic(
            path,
            payload,
            random_temp=True,
            temp_prefix=f".{path.name}.",
            temp_suffix=".tmp",
            sort_keys=True,
            fsync=True,
            cleanup="error",
            ignore_cleanup_errors=True,
        )
    except OSError as exc:
        raise ArchiveEvictionError(
            503, "receipts_unwritable", "最近删除记录保存失败，已中止操作"
        ) from exc


def _load_index_or_error(app: StudioApplication) -> JsonRecord:
    path = _index_path(app)
    try:
        return asset_library_index.load_index(path)
    except PermissionError as exc:
        raise ArchiveEvictionError(403, "folder_denied", "素材库所在的文件夹不让读") from exc
    except (asset_library_index.AssetIndexError, OSError, ValueError, json.JSONDecodeError) as exc:
        if isinstance(exc.__cause__, PermissionError):
            raise ArchiveEvictionError(403, "folder_denied", "素材库所在的文件夹不让读") from exc
        raise ArchiveEvictionError(
            503, "index_unreadable", "素材索引读不到，原来的文件没有动"
        ) from exc


def _latest_version(asset: Mapping[str, JsonValue]) -> Mapping[str, JsonValue]:
    versions = asset.get("versions")
    if isinstance(versions, list) and versions and isinstance(versions[-1], Mapping):
        return versions[-1]
    return {}


def _asset_id(asset: Mapping[str, JsonValue]) -> str:
    return str(asset.get("assetId") or asset.get("asset_id") or "")


def _asset_sha256(asset: Mapping[str, JsonValue]) -> str:
    latest = _latest_version(asset)
    return str(asset.get("sha256") or asset.get("source_sha256") or latest.get("sha256") or "")


def _asset_size(asset: Mapping[str, JsonValue]) -> int:
    latest = _latest_version(asset)
    value = asset.get("source_size", asset.get("size", latest.get("size", 0)))
    return int(value) if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _asset_size_opt(asset: Mapping[str, JsonValue]) -> int | None:
    latest = _latest_version(asset)
    for container in (asset, latest):
        for field in ("source_size", "size"):
            if field in container:
                value = container.get(field)
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    return int(value)
    return None


def _asset_relpath(asset: Mapping[str, JsonValue]) -> str:
    return str(asset.get("source_relative_path") or asset.get("relative_path") or "")


def _asset_title(asset: Mapping[str, JsonValue]) -> str:
    title = asset.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    rel = _asset_relpath(asset)
    return PurePosixPath(rel).name if rel else _asset_id(asset)


def _asset_note(asset: Mapping[str, JsonValue]) -> str:
    note = asset.get("notes")
    if isinstance(note, str):
        return note
    return ""


def _asset_usage_refs(asset: Mapping[str, JsonValue], in_use_assets: Mapping[str, Sequence[str]] | set[str] | frozenset[str] | None = None) -> list[str]:
    refs: list[str] = []
    aid = _asset_id(asset)
    for raw in asset.get("uses") or ():
        if isinstance(raw, str) and raw.strip():
            refs.append(raw.strip())
    latest = _latest_version(asset)
    usage = latest.get("usage")
    if isinstance(usage, Mapping):
        for raw in usage.get("used") or ():
            if isinstance(raw, str) and raw.strip():
                refs.append(raw.strip())
            elif isinstance(raw, Mapping):
                label = raw.get("projectId") or raw.get("title") or raw.get("id")
                if isinstance(label, str) and label.strip():
                    refs.append(label.strip())
    if asset.get("inUse") is True:
        refs.append("active_project")
    if isinstance(in_use_assets, Mapping):
        for raw in in_use_assets.get(aid, ()):
            if isinstance(raw, str) and raw.strip():
                refs.append(raw.strip())
    elif in_use_assets is not None and aid in in_use_assets:
        refs.append("active_project")
    return sorted(set(refs))


def _asset_duration_sec(asset: Mapping[str, JsonValue]) -> float | None:
    latest = _latest_version(asset)
    for container in (asset, latest):
        for key in ("duration_sec", "durationSec"):
            value = container.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                return float(value)
        ms = container.get("durationMs")
        if isinstance(ms, (int, float)) and not isinstance(ms, bool) and ms >= 0:
            return float(ms) / 1000.0
    return None


def _is_video_asset(asset: Mapping[str, JsonValue]) -> bool:
    latest = _latest_version(asset)
    for container in (asset, latest):
        mtype = container.get("media_type") or container.get("mediaType")
        if isinstance(mtype, str):
            return mtype.lower() == "video"
    ext = PurePosixPath(_asset_relpath(asset)).suffix.lower()
    return ext in _VIDEO_EXTENSIONS


def _is_live_or_paired_protected(asset: Mapping[str, JsonValue], protected_stems: set[str]) -> bool:
    latest = _latest_version(asset)
    if (
        asset.get("group_id")
        or asset.get("live_group_id")
        or asset.get("live_photo_status")
        or asset.get("content_identifier")
        or latest.get("livePhotoId")
    ):
        return True
    rel = _asset_relpath(asset)
    if rel:
        path = PurePosixPath(rel)
        if path.suffix.lower() in _PAIRED_PROTECTED_EXTENSIONS:
            return True
        if path.with_suffix("").as_posix().casefold() in protected_stems:
            return True
    return False


def _resolve_inside_root(root: Path, relative_path: str) -> Path | None:
    try:
        validated = asset_library_index.validate_relative_path(relative_path, "path")
        candidate = (root / validated).resolve()
        candidate.relative_to(root.resolve())
        return candidate
    except (asset_library_index.AssetIndexError, ValueError, OSError, RuntimeError):
        return None


def _stable_media_id(asset: Mapping[str, JsonValue], relative_path: str) -> str:
    aid = _asset_id(asset)
    if _MEDIA_ID_RE.fullmatch(aid):
        return aid
    raw_mid = asset.get("media_id")
    if isinstance(raw_mid, str) and _MEDIA_ID_RE.fullmatch(raw_mid):
        return raw_mid
    return media_id(relative_path or aid)


def _parse_capture_local(value: object) -> datetime | None:
    """Parse capture dates with or without timezone into naive host-local time for ordering."""
    if isinstance(value, datetime):
        if value.tzinfo is not None and value.utcoffset() is not None:
            return value.astimezone().replace(tzinfo=None)
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if re.fullmatch(r"\d{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    elif text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None and parsed.utcoffset() is not None:
        return parsed.astimezone().replace(tzinfo=None)
    return parsed


def _earliest_sort_key(asset: Mapping[str, JsonValue]) -> tuple[int, str, str]:
    latest = _latest_version(asset)
    for container in (asset, latest):
        for field in ("capturedAt", "captured_at", "createdAt", "created_at", "recordedAt"):
            parsed = _parse_capture_local(container.get(field))
            if parsed is not None:
                return (0, parsed.isoformat(timespec="microseconds"), _asset_id(asset))
    return (1, _asset_relpath(asset), _asset_id(asset))


def _default_master_probe(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
        if path.stat().st_size <= 0:
            return False
        with path.open("rb") as handle:
            chunk = handle.read(64)
        return len(chunk) > 0
    except OSError:
        return False


def _probe_file_meta(path: Path, expected_size: int | None) -> tuple[bool, str | None, str | None]:
    try:
        info = path.stat()
    except FileNotFoundError:
        return False, "source_missing", "文件找不到了"
    except OSError:
        return False, "source_unreadable", "文件读不到，可能是权限或盘的问题"
    if not stat.S_ISREG(info.st_mode):
        return False, "source_unreadable", "文件没法读取"
    if expected_size is not None and info.st_size != expected_size:
        return False, "source_size_mismatch", "文件大小和记录对不上，暂不能移走"
    return True, None, None


def _probe_file_hash(path: Path, expected_sha256: str) -> tuple[bool, str | None, str | None]:
    if not path.exists():
        return False, "source_missing", "文件找不到了"
    if not path.is_file():
        return False, "source_unreadable", "文件没法读取"
    try:
        actual = file_sha256(path)
    except OSError:
        return False, "source_unreadable", "文件读不到，可能是权限或盘的问题"
    if expected_sha256 and actual != expected_sha256:
        return False, "source_hash_mismatch", "文件内容和记录对不上，暂不能移走"
    return True, None, None


def _probe_keep_file(
    keep_asset: Mapping[str, JsonValue],
    work_root: Path,
    *,
    verify_hash: bool = False,
) -> tuple[bool, str | None, str | None]:
    keep_path = _resolve_inside_root(work_root, _asset_relpath(keep_asset))
    if keep_path is None:
        return False, "keep_missing", "留存的那份找不到了，暂不能移走"
    try:
        info = keep_path.stat()
    except FileNotFoundError:
        return False, "keep_missing", "留存的那份找不到了，暂不能移走"
    except OSError:
        return False, "keep_unreadable", "留存的那份读不到，暂不能移走"
    if not stat.S_ISREG(info.st_mode):
        return False, "keep_unreadable", "留存的那份读不到，暂不能移走"
    if verify_hash:
        try:
            actual_keep_sha = file_sha256(keep_path)
        except OSError:
            return False, "keep_unreadable", "留存的那份读不到，暂不能移走"
        if actual_keep_sha != _asset_sha256(keep_asset):
            return False, "keep_hash_mismatch", "留存的那份指纹对不上，暂不能移走"
        return True, None, None
    expected_size = _asset_size_opt(keep_asset)
    if expected_size is not None and info.st_size != expected_size:
        return False, "keep_size_mismatch", "留存的那份大小对不上，暂不能移走"
    return True, None, None


def _probe_master_file(
    master_asset: Mapping[str, JsonValue],
    work_root: Path,
    master_probe: MasterProbe | None = None,
    *,
    verify_hash: bool = False,
) -> tuple[bool, str | None, str | None]:
    master_rel = _asset_relpath(master_asset)
    master_path = _resolve_inside_root(work_root, master_rel)
    if master_path is None:
        return False, "master_missing", "高清原件找不到了，小样不能移走"
    try:
        info = master_path.stat()
    except FileNotFoundError:
        return False, "master_missing", "高清原件找不到了，小样不能移走"
    except OSError:
        return False, "master_unreadable", "高清原件读不到，小样不能移走"
    if not stat.S_ISREG(info.st_mode) or info.st_size <= 0:
        return False, "master_unreadable", "高清原件打不开或已损坏，小样不能移走"
    expected_size = _asset_size_opt(master_asset)
    if expected_size is not None and info.st_size != expected_size:
        return False, "master_unreadable", "高清原件大小对不上，小样不能移走"
    probe = master_probe or _default_master_probe
    try:
        readable = probe(master_path)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        _LOGGER.warning("高清原件读取探测失败：%s", type(exc).__name__)
        readable = False
    if readable is not True:
        return False, "master_unreadable", "高清原件打不开或已损坏，小样不能移走"
    if verify_hash:
        expected = _asset_sha256(master_asset)
        if expected:
            try:
                actual = file_sha256(master_path)
            except OSError:
                return False, "master_unreadable", "高清原件读不到，小样不能移走"
            if actual != expected:
                return False, "master_unreadable", "高清原件指纹对不上，小样不能移走"
    return True, None, None


def _evaluate_cleanable_candidates(
    index: Mapping[str, JsonValue],
    work_root: Path,
    *,
    in_use_assets: Mapping[str, Sequence[str]] | set[str] | frozenset[str] | None = None,
    master_probe: MasterProbe | None = None,
    verify_hashes: bool = False,
) -> dict[str, list[JsonRecord]]:
    assets = list(index.get("assets") or [])
    by_id = {_asset_id(a): a for a in assets if _asset_id(a)}

    protected_stems = {
        PurePosixPath(_asset_relpath(a)).with_suffix("").as_posix().casefold()
        for a in assets
        if _asset_relpath(a) and PurePosixPath(_asset_relpath(a)).suffix.lower() in _PAIRED_PROTECTED_EXTENSIONS
    }

    originals_by_stem: dict[tuple[str, str], Mapping[str, JsonValue]] = {}
    by_sha: dict[str, list[Mapping[str, JsonValue]]] = {}
    for asset in assets:
        rel = _asset_relpath(asset)
        if not rel:
            continue
        p = PurePosixPath(rel)
        if p.suffix.lower() in _HIGH_RES_EXTENSIONS:
            originals_by_stem.setdefault((p.parent.as_posix(), p.stem), asset)
        sha = _asset_sha256(asset)
        if _SHA256_RE.fullmatch(sha):
            by_sha.setdefault(sha, []).append(asset)

    keep_by_sha: dict[str, Mapping[str, JsonValue]] = {
        sha: sorted(group, key=_earliest_sort_key)[0]
        for sha, group in by_sha.items()
        if len(group) > 1
    }

    groups: dict[str, list[JsonRecord]] = {
        CLEAN_KIND_EXACT_DUP: [],
        CLEAN_KIND_TOO_SHORT: [],
        CLEAN_KIND_PROXY: [],
    }

    for asset in sorted(assets, key=_asset_id):
        aid = _asset_id(asset)
        rel = _asset_relpath(asset)
        if not aid or not rel:
            continue
        if _is_live_or_paired_protected(asset, protected_stems):
            continue
        sha = _asset_sha256(asset)
        if not _SHA256_RE.fullmatch(sha):
            continue
        latest = _latest_version(asset)
        path_obj = PurePosixPath(rel)
        ext = str(asset.get("extension") or path_obj.suffix).lower()
        stem = str(asset.get("stem") or path_obj.stem)

        # Determine proxy master (skip split segments where `part` is set).
        master_asset: Mapping[str, JsonValue] | None = None
        is_proxy = False
        if latest.get("part") is None:
            orig_id = asset.get("masterAssetId") or asset.get("originalAssetId") or latest.get("originalAssetId")
            if isinstance(orig_id, str) and orig_id in by_id and orig_id != aid:
                master_asset = by_id[orig_id]
                is_proxy = True
            elif ext == ".lrf" or asset.get("role") == "proxy" or asset.get("isProxy") is True:
                is_proxy = True
                candidate = originals_by_stem.get((path_obj.parent.as_posix(), stem))
                if candidate is not None and _asset_id(candidate) != aid:
                    master_asset = candidate

        kind: str | None = None
        extra: JsonRecord = {}
        keep_asset: Mapping[str, JsonValue] | None = None
        duration: float | None = None

        if is_proxy and master_asset is not None:
            kind = CLEAN_KIND_PROXY
            extra = {
                "masterAssetId": _asset_id(master_asset),
                "masterRelativePath": _asset_relpath(master_asset),
            }
        elif sha in keep_by_sha and _asset_id(keep_by_sha[sha]) != aid:
            kind = CLEAN_KIND_EXACT_DUP
            keep_asset = keep_by_sha[sha]
            extra = {
                "keepAssetId": _asset_id(keep_asset),
                "keepSha256": _asset_sha256(keep_asset),
            }
        else:
            duration = _asset_duration_sec(asset)
            if _is_video_asset(asset) and duration is not None and 0 <= duration < MIN_USABLE_VIDEO_DURATION_SECONDS:
                kind = CLEAN_KIND_TOO_SHORT
                extra = {
                    "durationSec": float(duration),
                    "thresholdSec": float(MIN_USABLE_VIDEO_DURATION_SECONDS),
                }

        if kind is None:
            continue

        usage_refs = _asset_usage_refs(asset, in_use_assets)
        can_clean = True
        blocked_code: str | None = None
        blocked_reason: str | None = None

        src_path: Path | None = None
        if usage_refs:
            can_clean = False
            blocked_code = "in_use"
            blocked_reason = "还有作品在用这个素材，不能移走"
        else:
            src_path = _resolve_inside_root(work_root, rel)
            if src_path is None:
                can_clean = False
                blocked_code = "path_outside_work_root"
                blocked_reason = "文件不在素材目录内，暂不能移走"
            else:
                if verify_hashes:
                    ok, code, reason = _probe_file_hash(src_path, sha)
                else:
                    ok, code, reason = _probe_file_meta(src_path, _asset_size_opt(asset))
                if not ok:
                    can_clean = False
                    blocked_code = code
                    blocked_reason = reason

        if can_clean and kind == CLEAN_KIND_EXACT_DUP and keep_asset is not None:
            ok, code, reason = _probe_keep_file(keep_asset, work_root, verify_hash=verify_hashes)
            if not ok:
                can_clean = False
                blocked_code = code
                blocked_reason = reason

        if can_clean and kind == CLEAN_KIND_PROXY and master_asset is not None:
            ok, code, reason = _probe_master_file(
                master_asset, work_root, master_probe, verify_hash=verify_hashes
            )
            if not ok:
                can_clean = False
                blocked_code = code
                blocked_reason = reason

        entry: JsonRecord = {
            "assetId": aid,
            "kind": kind,
            "title": _asset_title(asset),
            "relativePath": rel,
            "sha256": sha,
            "size": _asset_size(asset),
            "canClean": can_clean,
            "blockedReason": blocked_reason,
            "blockedCode": blocked_code,
            **extra,
            "_asset": asset,
            "_src_path": src_path,
            "_keep_asset": keep_asset,
            "_master_asset": master_asset,
        }
        groups[kind].append(entry)

    return groups


def _public_clean_entry(entry: Mapping[str, JsonValue]) -> JsonRecord:
    return {k: v for k, v in entry.items() if not k.startswith("_")}


def list_cleanable(
    app: StudioApplication,
    *,
    work_root: Path | str | None = None,
    in_use_assets: Mapping[str, Sequence[str]] | set[str] | frozenset[str] | None = None,
    master_probe: MasterProbe | None = None,
) -> JsonRecord:
    """List redundant items in three categories with per-item ``canClean`` flags."""
    root = _resolve_work_root(app, work_root)
    index = _load_index_or_error(app)
    groups = _evaluate_cleanable_candidates(
        index, root, in_use_assets=in_use_assets, master_probe=master_probe, verify_hashes=False
    )
    public_groups = {
        kind: [_public_clean_entry(item) for item in groups[kind]]
        for kind in CLEAN_KINDS
    }
    all_items = [item for kind in CLEAN_KINDS for item in public_groups[kind]]
    cleanable = sum(1 for item in all_items if item["canClean"])
    return {
        **public_groups,
        "counts": {
            CLEAN_KIND_EXACT_DUP: len(public_groups[CLEAN_KIND_EXACT_DUP]),
            CLEAN_KIND_TOO_SHORT: len(public_groups[CLEAN_KIND_TOO_SHORT]),
            CLEAN_KIND_PROXY: len(public_groups[CLEAN_KIND_PROXY]),
            "cleanable": cleanable,
            "blocked": len(all_items) - cleanable,
            "total": len(all_items),
        },
    }


def _build_flow_confirmation(
    entry: Mapping[str, JsonValue],
    *,
    timestamp: str,
) -> tuple[JsonRecord, str]:
    asset = entry["_asset"]
    rel = entry["relativePath"]
    sha = entry["sha256"]
    mid = _stable_media_id(asset, rel)
    kind = entry["kind"]

    if kind == CLEAN_KIND_EXACT_DUP:
        keep_asset = entry["_keep_asset"]
        keep_mid = _stable_media_id(keep_asset, _asset_relpath(keep_asset))
        reason = REASON_HASH_DUPLICATE
        reason_evidence = {"duplicate_of_media_id": keep_mid, "sha256": sha}
        image_health = "healthy"
        image_readable: bool | None = True
    elif kind == CLEAN_KIND_TOO_SHORT:
        reason = REASON_DURATION_TOO_SHORT
        reason_evidence = {
            "duration_sec": float(entry["durationSec"]),
            "threshold_sec": float(entry["thresholdSec"]),
        }
        image_health = "not_applicable"
        image_readable = None
    else:
        master_asset = entry["_master_asset"]
        master_rel = _asset_relpath(master_asset)
        master_mid = _stable_media_id(master_asset, master_rel)
        reason = REASON_CAMERA_LOW_RES_PROXY
        reason_evidence = {
            "original_media_id": master_mid,
            "original_relative_path": master_rel,
        }
        image_health = "not_applicable"
        image_readable = None

    evidence = {
        "media_id": mid,
        "relative_path": rel,
        "sha256": sha,
        "image_health": image_health,
        "image_readable": image_readable,
        "reason": reason,
        "reason_evidence": reason_evidence,
    }
    candidate_number = candidate_number_for_evidence(evidence)
    candidate = {
        "candidate_number": candidate_number,
        "candidate_id": candidate_number,
        **evidence,
        "state": CANDIDATE_STATE,
    }
    confirmation = confirm_delete_selection([candidate], [candidate_number], operation_time=timestamp)
    return confirmation, candidate_number


def _public_receipt(record: Mapping[str, JsonValue], *, now_dt: datetime, retention_days: int = DEFAULT_RETENTION_DAYS) -> JsonRecord:
    trashed_at = _parse_iso(record.get("trashedAt"))
    expires_at = _parse_iso(record.get("expiresAt"))
    if expires_at is None and trashed_at is not None:
        expires_at = trashed_at + timedelta(days=retention_days)
    expired = bool(expires_at is not None and now_dt >= expires_at)
    has_online_replica = False
    if record.get("source") == "evict_copy":
        for replica in record.get("replicas") or ():
            if replica.get("online", True):
                has_online_replica = True
                break
    restorable = (
        record.get("status") == "trashed"
        and (not expired or has_online_replica)
    )
    days_left = max(0, (expires_at - now_dt).days) if expires_at is not None else 0
    return {
        "receiptId": str(record["receiptId"]),
        "assetId": str(record["assetId"]),
        "sha256": str(record["sha256"]),
        "title": str(record.get("title") or ""),
        "note": str(record.get("note") or ""),
        "restorable": restorable,
        "kind": str(record.get("kind") or ""),
        "source": str(record.get("source") or ""),
        "size": int(record.get("size") or 0),
        "trashedAt": record.get("trashedAt"),
        "expiresAt": _iso_utc(expires_at) if expires_at is not None else None,
        "daysLeft": days_left,
        "status": str(record.get("status") or ""),
        "blockedReason": "已超过 30 天保留期" if (record.get("status") == "trashed" and not restorable) else None,
    }


def _validate_asset_ids(asset_ids: object) -> list[str]:
    if isinstance(asset_ids, (str, bytes)) or not isinstance(asset_ids, Sequence):
        raise ArchiveEvictionError(400, "invalid_asset_ids", "请选择要处理的素材")
    items = list(asset_ids)
    if not items or any(not isinstance(item, str) or not item.strip() for item in items):
        raise ArchiveEvictionError(400, "invalid_asset_ids", "请选择要处理的素材")
    if len(items) != len(set(items)):
        raise ArchiveEvictionError(400, "duplicate_asset_ids", "素材编号有重复，请重新选择")
    return items


def clean_redundant(
    app: StudioApplication,
    asset_ids: Sequence[str],
    *,
    key: str,
    work_root: Path | str | None = None,
    in_use_assets: Mapping[str, Sequence[str]] | set[str] | frozenset[str] | None = None,
    trash_backend: TrashBackend | None = None,
    master_probe: MasterProbe | None = None,
    now: datetime | None = None,
    operator: str = "operator",
) -> JsonRecord:
    """Re-verify selected redundant items under lock and move eligible ones to trash."""
    selected_ids = _validate_asset_ids(asset_ids)
    if not isinstance(key, str) or not key.strip():
        raise ArchiveEvictionError(400, "missing_key", "缺少操作凭证，请重试")
    clean_key = key.strip()
    now_dt = _utc_now(now)
    timestamp = _iso_utc(now_dt)
    root = _resolve_work_root(app, work_root)
    backend = _resolve_trash_backend(app, trash_backend)

    with _eviction_lock(app):
        ledger = _load_receipt_ledger(app)
        key_digest = hashlib.sha256(
            json.dumps(sorted(selected_ids), separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        existing_key = ledger["keys"].get(clean_key)
        receipts_out: list[JsonRecord] = []
        done_asset_ids: set[str] = set()
        if existing_key is not None:
            if existing_key.get("digest") != key_digest:
                raise ArchiveEvictionError(409, "key_conflict", "这次操作内容和上次不一致，请重新发起")
            if existing_key.get("status") != "applying":
                return dict(existing_key["result"])
            receipts_out = list(existing_key.get("receipts") or ())
            done_asset_ids = set(
                existing_key.get("doneAssetIds") or (r["assetId"] for r in receipts_out)
            )

        index = _load_index_or_error(app)
        groups = _evaluate_cleanable_candidates(
            index, root, in_use_assets=in_use_assets, master_probe=master_probe, verify_hashes=False
        )
        candidate_by_id = {
            entry["assetId"]: entry
            for kind in CLEAN_KINDS
            for entry in groups[kind]
        }
        index_by_id = {_asset_id(a): a for a in index.get("assets") or [] if _asset_id(a)}

        flow = MediaTrashFlow(root, backend, content_hasher=file_sha256, clock=lambda: now_dt)
        blocked_out: list[JsonRecord] = []

        def _persist_applying() -> None:
            ledger["keys"][clean_key] = {
                "status": "applying",
                "digest": key_digest,
                "doneAssetIds": sorted(done_asset_ids),
                "receipts": list(receipts_out),
                "receiptIds": [r["receiptId"] for r in receipts_out],
                "blocked": list(blocked_out),
            }
            _save_receipt_ledger(app, ledger)

        if existing_key is None:
            _persist_applying()

        for aid in selected_ids:
            if aid in done_asset_ids:
                continue
            entry = candidate_by_id.get(aid)
            if entry is None:
                asset = index_by_id.get(aid)
                if asset is None:
                    blocked_out.append({
                        "assetId": aid,
                        "code": "asset_missing",
                        "blockedReason": "没找到这份素材",
                    })
                elif _asset_usage_refs(asset, in_use_assets):
                    blocked_out.append({
                        "assetId": aid,
                        "code": "in_use",
                        "blockedReason": "还有作品在用这个素材，不能移走",
                    })
                else:
                    blocked_out.append({
                        "assetId": aid,
                        "code": "not_cleanable",
                        "blockedReason": "这个素材不符合清理条件，没有动",
                    })
                continue

            if not entry["canClean"]:
                if entry["blockedCode"] == "keep_size_mismatch" and entry.get("_keep_asset") is not None:
                    ok, code, reason = _probe_keep_file(entry["_keep_asset"], root, verify_hash=True)
                    blocked_out.append({
                        "assetId": aid,
                        "code": code or "keep_hash_mismatch",
                        "blockedReason": reason or "留存的那份指纹对不上，暂不能移走",
                    })
                    continue
                if entry["blockedCode"] == "source_size_mismatch":
                    src_path = entry.get("_src_path") or _resolve_inside_root(root, entry["relativePath"])
                    if src_path is not None:
                        _, code, reason = _probe_file_hash(src_path, entry["sha256"])
                        blocked_out.append({
                            "assetId": aid,
                            "code": code or "source_hash_mismatch",
                            "blockedReason": reason or "文件内容和记录对不上，暂不能移走",
                        })
                        continue
                blocked_out.append({
                    "assetId": aid,
                    "code": entry["blockedCode"] or "blocked",
                    "blockedReason": entry["blockedReason"] or "当前不能移走",
                })
                continue

            # Under lock, re-verify full SHA-256 of ONLY this item and its kept/master copy right before moving.
            src_path = entry.get("_src_path") or _resolve_inside_root(root, entry["relativePath"])
            if src_path is None:
                blocked_out.append({
                    "assetId": aid,
                    "code": "path_outside_work_root",
                    "blockedReason": "文件不在素材目录内，暂不能移走",
                })
                continue
            ok, code, reason = _probe_file_hash(src_path, entry["sha256"])
            if not ok:
                blocked_out.append({
                    "assetId": aid,
                    "code": code or "source_hash_mismatch",
                    "blockedReason": reason or "文件内容和记录对不上，暂不能移走",
                })
                continue
            if entry["kind"] == CLEAN_KIND_EXACT_DUP and entry.get("_keep_asset") is not None:
                ok, code, reason = _probe_keep_file(entry["_keep_asset"], root, verify_hash=True)
                if not ok:
                    blocked_out.append({
                        "assetId": aid,
                        "code": code or "keep_hash_mismatch",
                        "blockedReason": reason or "留存的那份指纹对不上，暂不能移走",
                    })
                    continue
            if entry["kind"] == CLEAN_KIND_PROXY and entry.get("_master_asset") is not None:
                ok, code, reason = _probe_master_file(
                    entry["_master_asset"], root, master_probe, verify_hash=True
                )
                if not ok:
                    blocked_out.append({
                        "assetId": aid,
                        "code": code or "master_unreadable",
                        "blockedReason": reason or "高清原件打不开或已损坏，小样不能移走",
                    })
                    continue

            confirmation, _ = _build_flow_confirmation(entry, timestamp=timestamp)
            try:
                moved = flow.trash_confirmed_candidates(
                    confirmation,
                    operator=operator,
                    second_confirmation=True,
                    operation_time=timestamp,
                )
            except MediaTrashFlowError as exc:
                blocked_out.append({
                    "assetId": aid,
                    "code": exc.code,
                    "blockedReason": "移入最近删除失败，原文件没有动",
                })
                continue

            if not moved["receipts"]:
                failure = (moved["pending"] or [{}])[0]
                blocked_out.append({
                    "assetId": aid,
                    "code": str(failure.get("failure_code") or "trash_failed"),
                    "blockedReason": "移入最近删除失败，请检查文件状态",
                })
                continue

            flow_receipt = moved["receipts"][0]
            receipt_id = f"rcpt-{uuid.uuid4().hex[:16]}"
            asset = entry["_asset"]
            expires_at = now_dt + timedelta(days=DEFAULT_RETENTION_DAYS)
            record = {
                "receiptId": receipt_id,
                "assetId": aid,
                "sha256": entry["sha256"],
                "title": entry["title"],
                "note": _asset_note(asset),
                "size": entry["size"],
                "kind": entry["kind"],
                "source": "clean_redundant",
                "status": "trashed",
                "trashedAt": timestamp,
                "expiresAt": _iso_utc(expires_at),
                "originalRoot": str(root),
                "originalRelativePath": entry["relativePath"],
                "flowReceipt": flow_receipt,
                "replicas": [],
            }
            ledger["receipts"][receipt_id] = record
            receipts_out.append(_public_receipt(record, now_dt=now_dt))
            done_asset_ids.add(aid)
            _persist_applying()

        if receipts_out and not blocked_out:
            status = "completed"
        elif receipts_out and blocked_out:
            status = "partial"
        else:
            status = "blocked"

        result = {
            "key": clean_key,
            "status": status,
            "receipts": receipts_out,
            "receiptIds": [r["receiptId"] for r in receipts_out],
            "blocked": blocked_out,
        }
        if receipts_out:
            ledger["keys"][clean_key] = {
                "status": status,
                "digest": key_digest,
                "doneAssetIds": sorted(done_asset_ids),
                "result": result,
            }
            _save_receipt_ledger(app, ledger)
        elif clean_key in ledger["keys"]:
            del ledger["keys"][clean_key]
            _save_receipt_ledger(app, ledger)
        return result


def list_recent_trashed(
    app: StudioApplication,
    *,
    days: int = DEFAULT_RETENTION_DAYS,
    now: datetime | None = None,
) -> JsonRecord:
    """Return metadata-only trash receipts within ``days`` (no inline base64 images)."""
    if type(days) is not int or days < 1 or days > 365:
        raise ArchiveEvictionError(400, "invalid_days", "天数范围无效")
    now_dt = _utc_now(now)
    cutoff = now_dt - timedelta(days=days)
    ledger = _load_receipt_ledger(app)
    items: list[JsonRecord] = []
    for record in ledger["receipts"].values():
        if record.get("status") != "trashed":
            continue
        trashed_at = _parse_iso(record.get("trashedAt"))
        if trashed_at is None or trashed_at < cutoff:
            continue
        items.append(_public_receipt(record, now_dt=now_dt, retention_days=days))
    items.sort(key=lambda item: (item.get("trashedAt") or "", item["receiptId"]), reverse=True)
    return {"days": days, "items": items, "total": len(items)}


def _volume_identity(
    path: Path,
    *,
    volume_resolver: VolumeResolver | None = None,
) -> tuple[int | str, str]:
    if volume_resolver is not None:
        return volume_resolver(path)
    st = os.stat(path)
    return (st.st_dev, f"dev-{st.st_dev}")


def _validate_replicas_for_eviction(
    source_path: Path,
    expected_sha256: str,
    replicas: Sequence[Mapping[str, JsonValue]],
    *,
    now_dt: datetime,
    max_verification_age_days: int,
    volume_resolver: VolumeResolver | None = None,
) -> list[JsonRecord]:
    source_dev, _ = _volume_identity(source_path, volume_resolver=volume_resolver)
    valid_volumes: dict[int | str, JsonRecord] = {}
    saw_same_volume = False
    saw_expired = False
    offline_names: list[str] = []

    for raw in replicas:
        if not isinstance(raw, Mapping):
            continue
        vol_name = str(raw.get("volumeName") or raw.get("display_name") or raw.get("volumeId") or "外接盘")
        vol_id = str(raw.get("volumeId") or raw.get("volume_id") or vol_name)
        if raw.get("online") is False:
            offline_names.append(vol_name)
            continue
        raw_path = raw.get("path")
        replica_root = raw.get("root")
        replica_rel = raw.get("relativePath") or raw.get("relative_path") or ""
        if raw_path is not None:
            rpath = Path(raw_path)
        elif replica_root is not None and replica_rel:
            rpath = _resolve_inside_root(Path(replica_root).resolve(), str(replica_rel))
        else:
            rpath = None
        if rpath is None or not rpath.exists() or not rpath.is_file():
            offline_names.append(vol_name)
            continue

        rep_dev, _ = _volume_identity(rpath, volume_resolver=volume_resolver)
        if rep_dev == source_dev:
            saw_same_volume = True
            continue

        verified = raw.get("verified") is True or raw.get("status") == "verified"
        if not verified:
            continue

        verified_at = _parse_iso(raw.get("verifiedAt") or raw.get("verified_at"))
        if verified_at is None or (now_dt - verified_at) > timedelta(days=max_verification_age_days):
            saw_expired = True
            continue

        rep_sha = str(raw.get("sha256") or "")
        try:
            actual_sha = file_sha256(rpath)
        except OSError:
            offline_names.append(vol_name)
            continue
        if actual_sha != expected_sha256 or (rep_sha and rep_sha != expected_sha256):
            continue

        if vol_id not in valid_volumes and rep_dev not in {v["_dev"] for v in valid_volumes.values()}:
            valid_volumes[vol_id] = {
                "volumeId": vol_id,
                "volumeName": vol_name,
                "path": str(rpath),
                "relativePath": str(replica_rel or rpath.name),
                "sha256": actual_sha,
                "verifiedAt": _iso_utc(verified_at),
                "online": True,
                "_dev": rep_dev,
            }

    if len(valid_volumes) < 2:
        if saw_same_volume and not valid_volumes:
            raise ArchiveEvictionError(
                409,
                "same_volume",
                "副本和归档在同一块盘上，清了也腾不出空间",
                details={"reclaimableBytes": 0},
            )
        if saw_expired:
            raise ArchiveEvictionError(
                409,
                "verification_expired",
                "备份校验已过期，请先重新核对指纹后再移走",
            )
        if saw_same_volume:
            raise ArchiveEvictionError(
                409,
                "same_volume",
                "至少有一份副本和归档在同一块盘上，独立备份不足两份",
                details={"reclaimableBytes": 0},
            )
        if offline_names:
            names = "、".join(sorted(set(offline_names)))
            raise ArchiveEvictionError(
                409,
                "insufficient_copies",
                f"除了电脑这份以外独立备份不足两份（外接盘「{names}」没插或读不到）",
                details={"offlineVolumes": sorted(set(offline_names))},
            )
        raise ArchiveEvictionError(
            409,
            "insufficient_copies",
            "只有一份或独立备份不足两份，不能清掉电脑上这份",
        )

    return [{k: v for k, v in item.items() if k != "_dev"} for item in valid_volumes.values()]


def _validate_reopen_proofs(
    proof: Mapping[str, JsonValue] | None,
    expected_sha256: str,
    *,
    now_dt: datetime,
    max_reopen_age_days: int,
) -> list[JsonRecord]:
    if not isinstance(proof, Mapping):
        raise ArchiveEvictionError(
            409,
            "reopen_failed",
            "缺少剪辑软件重新打开演练证明，不能移走",
        )
    raw_proofs = proof.get("reopenProofs")
    if raw_proofs is None:
        raw_proofs = proof.get("reopen_proofs")
    if raw_proofs is None:
        raw_proofs = proof.get("editors")
    if isinstance(raw_proofs, (str, bytes)) or not isinstance(raw_proofs, Sequence):
        raise ArchiveEvictionError(
            409,
            "reopen_failed",
            "需要两个不同剪辑软件都通过重新打开演练后才能移走",
        )

    passed_by_editor: dict[str, JsonRecord] = {}
    for entry in raw_proofs:
        if not isinstance(entry, Mapping):
            continue
        editor = str(entry.get("editor") or "").strip().casefold()
        if not editor:
            continue
        passed = entry.get("passed") is True or entry.get("ok") is True or entry.get("status") == "passed"
        if not passed:
            raise ArchiveEvictionError(
                409,
                "reopen_failed",
                f"剪辑软件演练没通过，不能移走副本",
                details={"editor": editor},
            )
        checked_at = _parse_iso(entry.get("checkedAt") or entry.get("checked_at"))
        if checked_at is None or (now_dt - checked_at) > timedelta(days=max_reopen_age_days):
            raise ArchiveEvictionError(
                409,
                "verification_expired",
                "重新打开演练证明已过期，请先重新演练",
                details={"editor": editor},
            )
        proof_sha = entry.get("sha256")
        if proof_sha is not None and str(proof_sha) != expected_sha256:
            raise ArchiveEvictionError(
                409,
                "reopen_failed",
                "演练证明对应的文件和当前文件不一致，不能移走",
                details={"editor": editor},
            )
        passed_by_editor[editor] = {
            "editor": editor,
            "passed": True,
            "checkedAt": _iso_utc(checked_at),
            "sha256": expected_sha256,
        }

    if len(passed_by_editor) < 2:
        raise ArchiveEvictionError(
            409,
            "reopen_failed",
            "需要两个不同剪辑软件都通过重新打开演练后才能移走",
        )
    return list(passed_by_editor.values())


def evict_copy(
    app: StudioApplication,
    asset_ids: Sequence[str],
    *,
    kind: str = "project_copy",
    proof: Mapping[str, JsonValue] | None = None,
    ask_id: str | None = None,
    key: str | None = None,
    project_dir: Path | str | None = None,
    work_root: Path | str | None = None,
    replicas_by_asset: Mapping[str, Sequence[Mapping[str, JsonValue]]] | None = None,
    in_use_assets: Mapping[str, Sequence[str]] | set[str] | frozenset[str] | None = None,
    volume_resolver: VolumeResolver | None = None,
    trash_backend: TrashBackend | None = None,
    now: datetime | None = None,
    max_verification_age_days: int = DEFAULT_VERIFICATION_MAX_AGE_DAYS,
    max_reopen_age_days: int = DEFAULT_REOPEN_MAX_AGE_DAYS,
    operator: str = "operator",
) -> JsonRecord:
    """F06 legacy gate: evict local copy only with 2 other independent verified volumes and 2 editor proofs."""
    selected_ids = _validate_asset_ids(asset_ids)
    now_dt = _utc_now(now)
    timestamp = _iso_utc(now_dt)
    root = _resolve_work_root(app, work_root)
    backend = _resolve_trash_backend(app, trash_backend)

    with _eviction_lock(app):
        ledger = _load_receipt_ledger(app)
        if key is not None:
            if not isinstance(key, str) or not key.strip():
                raise ArchiveEvictionError(400, "invalid_key", "操作凭证格式无效")
            key = key.strip()
            key_digest = hashlib.sha256(
                json.dumps([kind, sorted(selected_ids)], separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            existing_key = ledger["keys"].get(key)
            if existing_key is not None:
                if existing_key.get("digest") != key_digest:
                    raise ArchiveEvictionError(409, "key_conflict", "这次操作内容和上次不一致，请重新发起")
                return dict(existing_key["result"])

        index = _load_index_or_error(app)
        by_id = {_asset_id(a): a for a in index.get("assets") or [] if _asset_id(a)}

        prepared: list[JsonRecord] = []
        total_bytes = 0
        for aid in selected_ids:
            asset = by_id.get(aid)
            if asset is None:
                raise ArchiveEvictionError(404, "asset_missing", "没找到要移走的副本")
            usage_refs = _asset_usage_refs(asset, in_use_assets)
            if usage_refs:
                raise ArchiveEvictionError(
                    409,
                    "in_use",
                    "还有作品或工程正在用这个副本，不能移走",
                    details={"assetId": aid, "usedBy": usage_refs},
                )
            rel = _asset_relpath(asset)
            src_path = _resolve_inside_root(root, rel)
            if src_path is None or not src_path.is_file():
                raise ArchiveEvictionError(409, "source_missing", "本机副本找不到了，没有移走")
            expected_sha = _asset_sha256(asset)
            try:
                actual_sha = file_sha256(src_path)
            except OSError as exc:
                raise ArchiveEvictionError(409, "source_unreadable", "本机副本读不到，没有移走") from exc
            if expected_sha and actual_sha != expected_sha:
                raise ArchiveEvictionError(409, "source_hash_mismatch", "本机副本指纹对不上，没有移走")
            sha = expected_sha or actual_sha

            replicas = (
                list(replicas_by_asset.get(aid, ()))
                if replicas_by_asset is not None
                else list(asset.get("replicas") or (_latest_version(asset).get("locations") or ()))
            )
            verified_replicas = _validate_replicas_for_eviction(
                src_path,
                sha,
                replicas,
                now_dt=now_dt,
                max_verification_age_days=max_verification_age_days,
                volume_resolver=volume_resolver,
            )
            asset_proof = proof
            if isinstance(proof, Mapping) and isinstance(proof.get("byAsset"), Mapping) and aid in proof["byAsset"]:
                asset_proof = proof["byAsset"][aid]
            reopen_proofs = _validate_reopen_proofs(
                asset_proof,
                sha,
                now_dt=now_dt,
                max_reopen_age_days=max_reopen_age_days,
            )
            size = src_path.stat().st_size
            total_bytes += size
            prepared.append({
                "asset": asset,
                "assetId": aid,
                "relativePath": rel,
                "sha256": sha,
                "size": size,
                "usedBy": usage_refs,
                "replicas": verified_replicas,
                "reopenProofs": reopen_proofs,
            })

        # Write the eviction manifest in the project folder BEFORE moving any file.
        batch_receipt_id = f"rcpt-{uuid.uuid4().hex[:16]}"
        manifest_dir = Path(project_dir).expanduser().resolve() if project_dir else (
            _state_dir(app) / MANIFESTS_DIR_SUBPATH
        )
        manifest_path = manifest_dir / (
            MANIFEST_FILENAME if project_dir else f"{batch_receipt_id}.json"
        )
        manifest_payload = {
            "schemaVersion": MANIFEST_SCHEMA_VERSION,
            "receiptId": batch_receipt_id,
            "createdAt": timestamp,
            "kind": kind,
            "askId": ask_id,
            "key": key,
            "reclaimableBytes": total_bytes,
            "entries": [
                {
                    "assetId": item["assetId"],
                    "originalRelativePath": item["relativePath"],
                    "sha256": item["sha256"],
                    "size": item["size"],
                    "usedByProjects": item["usedBy"],
                    "replicas": [
                        {
                            "volumeId": r["volumeId"],
                            "volumeName": r["volumeName"],
                            "relativePath": r["relativePath"],
                            "sha256": r["sha256"],
                            "verifiedAt": r["verifiedAt"],
                        }
                        for r in item["replicas"]
                    ],
                    "reopenProofs": item["reopenProofs"],
                }
                for item in prepared
            ],
        }
        try:
            write_json_atomic(
                manifest_path,
                manifest_payload,
                random_temp=True,
                temp_prefix=f".{manifest_path.name}.",
                temp_suffix=".tmp",
                sort_keys=True,
                fsync=True,
                cleanup="error",
                ignore_cleanup_errors=True,
            )
        except OSError as exc:
            raise ArchiveEvictionError(
                503, "manifest_write_failed", "清前清单写不出来，没有移走任何文件"
            ) from exc

        flow = MediaTrashFlow(root, backend, clock=lambda: now_dt)
        receipts_out: list[JsonRecord] = []
        for idx, item in enumerate(prepared):
            aid = item["assetId"]
            rel = item["relativePath"]
            sha = item["sha256"]
            mid = _stable_media_id(item["asset"], rel)
            # Reuse the verified duplicate evidence shape with the replica copy's identity.
            evidence = {
                "media_id": mid,
                "relative_path": rel,
                "sha256": sha,
                "image_health": "healthy",
                "image_readable": True,
                "reason": REASON_HASH_DUPLICATE,
                "reason_evidence": {
                    "duplicate_of_media_id": media_id(f"replica/{item['replicas'][0]['volumeId']}/{rel}"),
                    "sha256": sha,
                },
            }
            candidate_number = candidate_number_for_evidence(evidence)
            confirmation = confirm_delete_selection(
                [{
                    "candidate_number": candidate_number,
                    "candidate_id": candidate_number,
                    **evidence,
                    "state": CANDIDATE_STATE,
                }],
                [candidate_number],
                operation_time=timestamp,
            )
            try:
                moved = flow.trash_confirmed_candidates(
                    confirmation,
                    operator=operator,
                    second_confirmation=True,
                    operation_time=timestamp,
                )
            except MediaTrashFlowError as exc:
                if receipts_out:
                    _save_receipt_ledger(app, ledger)
                raise ArchiveEvictionError(
                    409, exc.code, "移入最近删除失败，请检查文件状态"
                ) from exc
            if not moved["receipts"]:
                if receipts_out:
                    _save_receipt_ledger(app, ledger)
                code = str((moved["pending"] or [{}])[0].get("failure_code") or "trash_failed")
                raise ArchiveEvictionError(409, code, "移入最近删除失败，请检查文件状态")

            receipt_id = batch_receipt_id if len(prepared) == 1 else f"{batch_receipt_id}-{idx + 1}"
            record = {
                "receiptId": receipt_id,
                "assetId": aid,
                "sha256": sha,
                "title": _asset_title(item["asset"]),
                "note": _asset_note(item["asset"]),
                "size": item["size"],
                "kind": kind,
                "source": "evict_copy",
                "status": "trashed",
                "trashedAt": timestamp,
                "expiresAt": _iso_utc(now_dt + timedelta(days=DEFAULT_RETENTION_DAYS)),
                "originalRoot": str(root),
                "originalRelativePath": rel,
                "manifestPath": str(manifest_path),
                "flowReceipt": moved["receipts"][0],
                "replicas": item["replicas"],
            }
            ledger["receipts"][receipt_id] = record
            receipts_out.append(_public_receipt(record, now_dt=now_dt))

        result = {
            "receiptId": receipts_out[0]["receiptId"] if len(receipts_out) == 1 else batch_receipt_id,
            "receiptIds": [r["receiptId"] for r in receipts_out],
            "receipts": receipts_out,
            "restored": [],
            "blockedReason": None,
            "manifestPath": str(manifest_path),
            "reclaimableBytes": total_bytes,
        }
        if key:
            key_digest = hashlib.sha256(
                json.dumps([kind, sorted(selected_ids)], separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            ledger["keys"][key] = {"digest": key_digest, "result": result}
        _save_receipt_ledger(app, ledger)
        return result


def restore_copy(
    app: StudioApplication,
    receipt_ref: str | Mapping[str, JsonValue],
    *,
    work_root: Path | str | None = None,
    trash_backend: TrashBackend | None = None,
    now: datetime | None = None,
    operator: str = "operator",
) -> JsonRecord:
    """Restore a trashed or evicted copy back to its exact original location with SHA-256 check."""
    receipt_id = receipt_ref.get("receiptId") if isinstance(receipt_ref, Mapping) else receipt_ref
    if not isinstance(receipt_id, str) or not receipt_id.strip():
        raise ArchiveEvictionError(400, "invalid_receipt_id", "缺少恢复凭证编号")
    if receipt_id.startswith("tier:"):
        from intake import footage_tiers
        try:
            return footage_tiers.restore_tier_trashed_item(
                receipt_id,
                app=app,
                trash_backend=trash_backend,
                operator=operator,
            )
        except footage_tiers.FootageTiersError as exc:
            raise ArchiveEvictionError(exc.status, exc.code, exc.message) from exc
    now_dt = _utc_now(now)
    timestamp = _iso_utc(now_dt)

    with _eviction_lock(app):
        ledger = _load_receipt_ledger(app)
        record = ledger["receipts"].get(receipt_id)
        if record is None:
            raise ArchiveEvictionError(404, "receipt_not_found", "没找到这条移走记录")
        if record.get("status") == "restored":
            raise ArchiveEvictionError(409, "already_restored", "这份文件已经放回原位了")

        root = Path(work_root).expanduser().resolve() if work_root is not None else Path(
            record.get("originalRoot") or _resolve_work_root(app)
        ).resolve()
        rel = str(record["originalRelativePath"])
        expected_sha = str(record["sha256"])
        destination = _resolve_inside_root(root, rel)
        if destination is None:
            raise ArchiveEvictionError(409, "restore_path_invalid", "原来的位置不合法，不能放回")
        if destination.exists():
            raise ArchiveEvictionError(409, "restore_target_not_empty", "原来的位置已经有文件了，没有覆盖")

        expires_at = _parse_iso(record.get("expiresAt"))
        expired = bool(expires_at is not None and now_dt >= expires_at)
        backend = _resolve_trash_backend(app, trash_backend)

        restored_from: str | None = None
        if not expired and isinstance(record.get("flowReceipt"), Mapping):
            flow = MediaTrashFlow(root, backend, clock=lambda: now_dt)
            try:
                outcome = flow.restore_receipt(
                    record["flowReceipt"],
                    operator=operator,
                    operation_time=timestamp,
                )
            except MediaTrashFlowError:
                outcome = {"status": "pending", "restore_result": {"failure_code": "trash_item_missing"}}
            if outcome.get("status") == "restored":
                restored_from = "trash"
            elif record.get("source") != "evict_copy":
                code = str((outcome.get("restore_result") or {}).get("failure_code") or "restore_failed")
                raise ArchiveEvictionError(409, code, "从最近删除放回失败，请检查文件状态")

        if restored_from is None:
            replicas = list(record.get("replicas") or ())
            if not replicas:
                if expired:
                    raise ArchiveEvictionError(409, "receipt_expired", "已经超过 30 天保留期，无法放回")
                raise ArchiveEvictionError(409, "trash_item_missing", "最近删除里找不到这份文件了")

            offline_names: list[str] = []
            for replica in replicas:
                vol_name = str(replica.get("volumeName") or replica.get("volumeId") or "外接盘")
                if replica.get("online") is False:
                    offline_names.append(vol_name)
                    continue
                src = Path(str(replica.get("path") or ""))
                if not src.is_file():
                    offline_names.append(vol_name)
                    continue
                try:
                    actual_src_sha = file_sha256(src)
                except OSError:
                    offline_names.append(vol_name)
                    continue
                if actual_src_sha != expected_sha:
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                tmp = destination.with_name(f".{destination.name}.{uuid.uuid4().hex[:8]}.tmp")
                try:
                    shutil.copy2(src, tmp)
                    if file_sha256(tmp) != expected_sha:
                        tmp.unlink(missing_ok=True)
                        continue
                    os.replace(tmp, destination)
                except OSError:
                    tmp.unlink(missing_ok=True)
                    raise ArchiveEvictionError(503, "restore_failed", "从外接盘复制回来失败，请检查磁盘空间")
                restored_from = vol_name
                break

            if restored_from is None:
                if offline_names:
                    names = "、".join(sorted(set(offline_names)))
                    raise ArchiveEvictionError(
                        409,
                        "volume_offline",
                        f"外接盘「{names}」没插，请插上后再放回原位",
                        details={"offlineVolumes": sorted(set(offline_names))},
                    )
                raise ArchiveEvictionError(409, "replica_hash_mismatch", "外接盘上的备份指纹对不上，没有放回")

        record["status"] = "restored"
        record["restoredAt"] = timestamp
        record["restoredFrom"] = restored_from
        ledger["receipts"][receipt_id] = record
        _save_receipt_ledger(app, ledger)
        return {
            "receiptId": receipt_id,
            "restored": [{
                "assetId": record["assetId"],
                "relativePath": rel,
                "sha256": expected_sha,
                "restoredFrom": restored_from,
            }],
            "sha256": expected_sha,
            "blockedReason": None,
        }


def _handle_binding(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    from intake import project_usage

    try:
        if op == "footage.clean.list":
            in_use_assets = project_usage.assets_in_use(ctx.app)
            data = list_cleanable(ctx.app, in_use_assets=in_use_assets)
            return 200, {"ok": True, "data": data}
        if op == "footage.clean.evict":
            in_use_assets = project_usage.assets_in_use(ctx.app)
            raw_key = value.get("key") or ctx.headers.get("Idempotency-Key")
            if not raw_key:
                raw_key = hashlib.sha256(
                    json.dumps(sorted(value["assetIds"]), separators=(",", ":")).encode("utf-8")
                ).hexdigest()
            data = clean_redundant(ctx.app, value["assetIds"], key=raw_key, in_use_assets=in_use_assets)
            if data["status"] == "blocked" and data["blocked"]:
                first = data["blocked"][0]
                return 409, {
                    "ok": False,
                    "error": {
                        "code": first["code"],
                        "message": first["blockedReason"],
                        "blocked": data["blocked"],
                    },
                }
            return 200, {"ok": True, "data": data}
        data = restore_copy(ctx.app, value["receiptId"])
        return 200, {"ok": True, "data": data}
    except project_usage.UsageUnreadable as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except ArchiveEvictionError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}


def footage_bindings():
    """Register footage.clean.list, footage.clean.evict (approval), and footage.trash.restore."""
    text = {"type": "string", "minLength": 1}
    revision = {"type": ["integer", "string"]}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}

    yield {
        "op": "footage.clean.list",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"key": text, "revision": revision},
        },
        "responses": {
            "200": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {
                    "ok": {"const": True},
                    "data": {
                        "type": "object",
                        "required": [CLEAN_KIND_EXACT_DUP, CLEAN_KIND_TOO_SHORT, CLEAN_KIND_PROXY, "counts"],
                    },
                },
            },
            **{code: failure for code in ("403", "503")},
        },
    }, _handle_binding

    yield {
        "op": "footage.clean.evict",
        "authorization": "approval",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "required": ["assetIds"],
            "additionalProperties": False,
            "properties": {
                "assetIds": {"type": "array", "minItems": 1, "uniqueItems": True, "items": text},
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
                        "required": ["receipts", "receiptIds", "blocked", "status"],
                    },
                },
            },
            **{code: failure for code in ("400", "403", "404", "409", "422", "428", "503")},
        },
    }, _handle_binding

    yield {
        "op": "footage.trash.restore",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "required": ["receiptId"],
            "additionalProperties": False,
            "properties": {"receiptId": text, "key": text, "revision": revision},
        },
        "responses": {
            "200": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {
                    "ok": {"const": True},
                    "data": {
                        "type": "object",
                        "required": ["receiptId", "restored", "sha256"],
                    },
                },
            },
            **{code: failure for code in ("400", "403", "404", "409", "422", "503")},
        },
    }, _handle_binding

    from intake import work_copies
    yield from work_copies.footage_bindings()


def footage_boot(app: StudioApplication) -> None:
    """Relay boot-time recovery to intake.work_copies."""
    from intake import work_copies
    work_copies.footage_boot(app)


__all__ = [
    "ArchiveEvictionError",
    "CLEAN_KINDS",
    "CLEAN_KIND_EXACT_DUP",
    "CLEAN_KIND_PROXY",
    "CLEAN_KIND_TOO_SHORT",
    "DEFAULT_RETENTION_DAYS",
    "MANIFEST_FILENAME",
    "clean_redundant",
    "evict_copy",
    "footage_bindings",
    "footage_boot",
    "list_cleanable",
    "list_recent_trashed",
    "restore_copy",
]

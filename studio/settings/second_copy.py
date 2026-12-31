"""Read-only second-copy counting, per-asset placement, and resumable verification.

Counts come strictly from the asset library index and immutable archive batch receipts.
Verification never copies, modifies, renames, or deletes any media file.
"""
from __future__ import annotations

import errno
import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.atomic_write import write_json_atomic
from scripts.intake import archive_batch, asset_library_index
from scripts.media import stable_json_hash
from studio.settings.archive_location_config import (
    ArchiveLocationConfigError,
    ReadbackResult,
    _extract_store_and_app,
    _load_bindings,
    _probe_path_volume,
    _resolve_binding_live,
    resolve_locations,
)
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from scripts.intake.asset_library_index import Asset, AssetIndex, AssetVersion, CopyLocation
    from studio.server import StudioApplication
    from studio.settings.archive_location_config import DiskProbe, LocationRecord, LocationView, ResolvedLocations, VolumeProbe
    from typing import Literal, NotRequired, TypedDict

    LoadError = Literal["denied", "unreadable"]

    class ReceiptFile(TypedDict, total=False):
        asset_id: str
        relative_path: str
        rel_in_batch: str
        archived: str
        kind: str
        sha256: str
        size: int

    class Receipt(TypedDict, total=False):
        location_id: str | None
        published_dir: str
        copied_files: list[ReceiptFile]
        local_files: list[ReceiptFile]


    class AssetCopies(TypedDict):
        assetId: str
        title: str
        sha256: str
        copies: dict[tuple[str, str], CopyLocation]


    JobState = Literal["running", "stopping", "stopped", "done", "interrupted"]

    class JobProgress(TypedDict, total=False):
        stopReason: str | None
        result: Literal["issues", "offline", "verified"] | None
        locationId: str | None
        totalCount: int
        checkedCount: int
        verifiedCount: int
        currentTitle: str | None
        mismatches: list[JsonRecord]
        missing: list[JsonRecord]
        unreadable: list[JsonRecord]
        offlineVolumes: list[dict[str, str]]
        volumeChangedVolumes: list[dict[str, str]]
        finishedAt: str | None

    class VerifyJob(JobProgress, total=False):
        schema_version: int
        jobId: str
        state: JobState
        targetDigest: str
        checkedKeys: list[str]
        startedAt: str
        updatedAt: str

    class PublicJob(JobProgress, total=False):
        jobId: str | None
        state: JobState | None
        startedAt: str | None
        updatedAt: str | None

    class LocalUsage(TypedDict):
        label: str
        volumeId: NotRequired[str]
        online: bool
        availableBytes: int | None
        inUseCount: int | None


    class Verification(TypedDict):
        job: PublicJob | None
        alreadyRunning: NotRequired[bool]
        resumed: NotRequired[bool]


    class CountedVolume(LocationView):
        storedCount: int

    class CopyCounts(TypedDict, total=False):
        state: Literal["ready", "unreadable", "denied"]
        counted: bool
        totalCount: int | None
        localCount: int | None
        hasSecondCopyCount: int | None
        missingSecondCopyCount: int | None
        unreadableReceiptsCount: int | None
        primaryExternal: CountedVolume | None
        locations: list[LocationView] | list[CountedVolume]
        local: LocalUsage
        verifyJob: PublicJob | None
        autoCopy: dict[str, str | int | None] | None
        autoCopyState: str
        revision: int
        lifecycle: str
        checkedAt: str


    class Placement(TypedDict):
        assetId: str
        title: str
        pc: dict[str, bool | str]
        disk: dict[str, bool | str | None]
        status: Literal["volume_changed", "both_online", "both_offline", "disk_only_online", "disk_only_offline", "pc_only", "missing"]
        autoCopy: dict[str, str | int | None] | None
        autoCopyState: str
        checkedAt: str


VERIFY_JOB_SCHEMA_VERSION = 1
logger = logging.getLogger(__name__)
VERIFY_JOB_SUBPATH = Path("settings") / "archive-verify" / "job.json"
_VERIFY_FLUSH_INTERVAL_SECONDS = 1.0
_VERIFY_CHUNK_SIZE = 1024 * 1024
_DISCONNECT_ERRNOS = frozenset({errno.EIO, errno.ENXIO, errno.ENODEV, errno.ESTALE, errno.ENOTCONN})
_STATE_LOCK = threading.Lock()
_ACTIVE_THREADS: dict[str, tuple[threading.Thread | None, threading.Event]] = {}


class SecondCopyError(Exception):
    """Fail-closed error carrying HTTP status, stable code, and safe Chinese text."""

    def __init__(self, status: int, code: str, message: str) -> None:
        self.status = status
        self.code = code
        self.error_code = code
        self.message = message
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _state_dir(app: StudioApplication) -> Path:
    store = getattr(app, "store", None)
    if store is not None and getattr(store, "state_dir", None) is not None:
        return Path(store.state_dir).expanduser().resolve()
    settings_dir = getattr(app, "settings_dir", None)
    if settings_dir is not None:
        return Path(settings_dir).expanduser().resolve().parent
    raise SecondCopyError(503, "state_unavailable", "制作台状态目录不可用")


def _verify_job_path(app: StudioApplication) -> Path:
    return _state_dir(app) / VERIFY_JOB_SUBPATH


def _index_path(app: StudioApplication) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    return _state_dir(app) / "asset-library" / "index.json"


def _receipts_dir(app: StudioApplication) -> Path:
    return _state_dir(app) / "archive-batches" / "receipts"


def _load_index_state(app: StudioApplication) -> tuple[AssetIndex | None, LoadError | None]:
    path = _index_path(app)
    try:
        return asset_library_index.load_index(path), None
    except FileNotFoundError:
        return {"assets": [], "revision": 0}, None
    except PermissionError:
        return None, "denied"
    except (asset_library_index.AssetIndexError, OSError, ValueError, json.JSONDecodeError) as exc:
        if isinstance(exc.__cause__, PermissionError):
            return None, "denied"
        return None, "unreadable"


def _load_receipts_state(app: StudioApplication) -> tuple[list[Receipt], int, LoadError | None]:
    """Return ``(valid_receipts, unreadable_count, error_state)``."""
    rdir = _receipts_dir(app)
    try:
        if not rdir.exists():
            return [], 0, None
        entries = sorted(p for p in rdir.iterdir() if p.suffix == ".json")
    except PermissionError:
        return [], 0, "denied"
    except OSError:
        return [], 0, "unreadable"

    receipts: list[Receipt] = []
    unreadable = 0
    for path in entries:
        try:
            receipt = archive_batch._load_immutable_receipt(path)
        except Exception:
            unreadable += 1
            continue
        receipts.append(cast("Receipt", receipt))
    return receipts, unreadable, None


def _latest_version(asset: Asset) -> AssetVersion:
    versions = asset.get("versions")
    if isinstance(versions, list) and versions and isinstance(versions[-1], Mapping):
        return versions[-1]
    return {}


def _asset_id(asset: Asset) -> str:
    return str(asset.get("assetId") or asset.get("asset_id") or "").strip()


def _asset_title(asset: Asset) -> str:
    raw = str(asset.get("title") or "").strip()
    if raw:
        return raw
    rel = str(asset.get("source_relative_path") or asset.get("relative_path") or "").strip()
    return Path(rel).name if rel else (_asset_id(asset) or "未命名素材")


def _asset_sha256(asset: Asset) -> str:
    latest = _latest_version(asset)
    return str(latest.get("sha256") or asset.get("source_sha256") or asset.get("sha256") or "").strip()


def _safe_rel_under_root(root: Path, rel: str) -> Path | None:
    try:
        safe_rel = asset_library_index.validate_relative_path(rel, "copy_path")
    except (asset_library_index.AssetIndexError, ValueError):
        return None
    candidate = root / safe_rel
    try:
        if candidate.is_symlink():
            return None
        resolved_root = root.resolve(strict=False)
        resolved = candidate.resolve(strict=False)
        if not resolved.is_relative_to(resolved_root):
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved


def _is_external_copy(
    loc_id: str,
    locations_by_id: Mapping[str, LocationView],
    local_volume_id: str,
) -> bool:
    if not loc_id or loc_id == "local":
        return False
    info = locations_by_id.get(loc_id)
    if info is None:
        return False
    vid = str(info.get("volumeId") or "")
    if local_volume_id and vid and vid == local_volume_id:
        return False
    return True


def _collect_asset_copies(
    index: AssetIndex,
    receipts: list[Receipt],
) -> dict[str, AssetCopies]:
    """Build ``asset_id -> {title, sha256, copies: {(loc_id, path): info}}`` from index + receipts."""
    records: dict[str, AssetCopies] = {}

    for asset in index.get("assets") or ():
        if not isinstance(asset, Mapping):
            continue
        aid = _asset_id(asset)
        if not aid:
            continue
        latest = _latest_version(asset)
        sha = _asset_sha256(asset)
        title = _asset_title(asset)
        entry = records.setdefault(aid, {"assetId": aid, "title": title, "sha256": sha, "copies": {}})
        for loc in latest.get("locations") or ():
            if not isinstance(loc, Mapping):
                continue
            rel = str(loc.get("path") or "").strip()
            if not rel:
                continue
            kind = str(loc.get("kind") or "original")
            if kind == "proxy":
                continue
            loc_id = str(loc.get("locationId") or "local").strip() or "local"
            copy_sha = str(loc.get("sha256") or sha).strip()
            entry["copies"][(loc_id, rel)] = {
                "locationId": loc_id,
                "path": rel,
                "sha256": copy_sha,
                "verified": loc.get("verified") is True,
                "kind": kind,
                "source": "index",
            }

    for receipt in receipts:
        published_dir = str(receipt.get("published_dir") or "").strip("/")
        target_loc_id = str(receipt.get("location_id") or "local").strip() or "local"
        for item in receipt.get("copied_files") or ():
            if not isinstance(item, Mapping):
                continue
            aid = str(item.get("asset_id") or "").strip()
            if not aid:
                continue
            rel_in_batch = str(item.get("rel_in_batch") or item.get("relative_path") or "").strip("/")
            rel = item.get("relative_path") or (f"{published_dir}/{rel_in_batch}" if published_dir and rel_in_batch else rel_in_batch)
            if not rel:
                continue
            copy_sha = str(item.get("sha256") or "").strip()
            title = str(item.get("archived") or Path(rel).name).strip()
            entry = records.setdefault(aid, {"assetId": aid, "title": title, "sha256": copy_sha, "copies": {}})
            if not entry["sha256"] and copy_sha:
                entry["sha256"] = copy_sha
            entry["copies"].setdefault((target_loc_id, rel), {
                "locationId": target_loc_id,
                "path": rel,
                "sha256": copy_sha,
                "verified": True,
                "kind": "original",
                "source": "receipt",
            })
        for item in receipt.get("local_files") or ():
            if not isinstance(item, Mapping):
                continue
            aid = str(item.get("asset_id") or "").strip()
            rel = str(item.get("relative_path") or "").strip()
            if not aid or not rel:
                continue
            copy_sha = str(item.get("sha256") or "").strip()
            entry = records.setdefault(aid, {"assetId": aid, "title": Path(rel).name, "sha256": copy_sha, "copies": {}})
            entry["copies"].setdefault(("local", rel), {
                "locationId": "local",
                "path": rel,
                "sha256": copy_sha,
                "verified": True,
                "kind": str(item.get("kind") or "working"),
                "source": "receipt",
            })

    return records


def _load_verify_job(app: StudioApplication) -> VerifyJob | None:
    path = _verify_job_path(app)
    try:
        if path.is_symlink():
            raise SecondCopyError(503, "verify_unreadable", "核对进度读不到")
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except PermissionError as exc:
        raise SecondCopyError(403, "folder_denied", "没有读取核对进度的权限") from exc
    except OSError as exc:
        raise SecondCopyError(503, "verify_unreadable", "核对进度读不到") from exc
    try:
        data: VerifyJob = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SecondCopyError(503, "verify_unreadable", "核对进度已损坏") from exc
    if not isinstance(data, dict) or data.get("schema_version") != VERIFY_JOB_SCHEMA_VERSION:
        raise SecondCopyError(503, "verify_unreadable", "核对进度格式不对")
    return data


def _save_verify_job(app: StudioApplication, job: VerifyJob) -> None:
    path = _verify_job_path(app)
    try:
        write_json_atomic(
            path,
            cast("JsonRecord", dict(job)),
            random_temp=True,
            temp_prefix=".job.",
            temp_suffix=".tmp",
            sort_keys=True,
            fsync=True,
            cleanup="error",
            ignore_cleanup_errors=True,
        )
    except OSError as exc:
        raise SecondCopyError(503, "verify_unwritable", "核对进度没能保存") from exc


def _public_verify_job(job: VerifyJob | None) -> PublicJob | None:
    if job is None:
        return None
    return {
        "jobId": job.get("jobId"),
        "state": job.get("state"),
        "stopReason": job.get("stopReason"),
        "result": job.get("result"),
        "locationId": job.get("locationId"),
        "totalCount": int(job.get("totalCount") or 0),
        "checkedCount": int(job.get("checkedCount") or 0),
        "verifiedCount": int(job.get("verifiedCount") or 0),
        "currentTitle": job.get("currentTitle"),
        "mismatches": list(job.get("mismatches") or []),
        "missing": list(job.get("missing") or []),
        "unreadable": list(job.get("unreadable") or []),
        "offlineVolumes": list(job.get("offlineVolumes") or []),
        "volumeChangedVolumes": list(job.get("volumeChangedVolumes") or []),
        "startedAt": job.get("startedAt"),
        "updatedAt": job.get("updatedAt"),
        "finishedAt": job.get("finishedAt"),
    }


def _normalize_stale_running_job(app: StudioApplication, job: VerifyJob | None, *, locked: bool = False) -> VerifyJob | None:
    if job is None or job.get("state") not in {"running", "stopping"}:
        return job
    state_key = str(_state_dir(app))
    if locked:
        active = _ACTIVE_THREADS.get(state_key)
    else:
        with _STATE_LOCK:
            active = _ACTIVE_THREADS.get(state_key)
    alive = active is not None and (active[0] is None or active[0].is_alive())
    if alive:
        return job
    updated = job.copy()
    updated["state"] = "stopped"
    updated["stopReason"] = updated.get("stopReason") or "interrupted"
    updated["result"] = None
    updated["currentTitle"] = None
    updated["updatedAt"] = _now_iso()
    try:
        _save_verify_job(app, updated)
    except SecondCopyError:
        pass
    return updated


def _chunked_file_sha256(
    path: Path,
    should_stop: Callable[[], bool],
    *,
    chunk_size: int = _VERIFY_CHUNK_SIZE,
) -> str | None:
    """Compute SHA-256 incrementally; return ``None`` as soon as stop is requested."""
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            if should_stop():
                return None
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            hasher.update(chunk)
            if should_stop():
                return None
    return hasher.hexdigest()


def _safe_load_locations(
    app: StudioApplication,
    *,
    volume_probe: VolumeProbe | None = None,
    disk_usage: DiskProbe | None = None,
    local_root: Path | str | None = None,
) -> ResolvedLocations:
    return resolve_locations(
        app,
        volume_probe=volume_probe,
        disk_usage=disk_usage,
        local_root=local_root,
    )


def _load_auto_copy_state(app: StudioApplication) -> tuple[dict[str, str | int | None] | None, str]:
    """Return (summarized replica status, state) where state is 'ready' or 'unreadable'."""
    try:
        from scripts.intake import archive_replica

        status = archive_replica.replica_status(app)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, ImportError) as exc:
        logger.warning("second_copy auto copy status unreadable: %s", type(exc).__name__)
        return None, "unreadable"
    if not isinstance(status, Mapping):
        logger.warning("second_copy auto copy status invalid")
        return None, "unreadable"
    disk = status.get("disk")
    label = str(disk.get("label")).strip() if isinstance(disk, Mapping) and disk.get("label") else None
    return {
        "state": status.get("state"),
        "label": label,
        "done": status.get("done"),
        "total": status.get("total"),
        "shortBytes": int(status.get("shortBytes") or 0),
    }, "ready"


def count_second_copy(
    app: StudioApplication,
    *,
    volume_probe: VolumeProbe | None = None,
    disk_usage: DiskProbe | None = None,
    local_root: Path | str | None = None,
    raise_on_error: bool = False,
) -> CopyCounts:
    """Count real local and external second copies from index + archive receipts."""
    checked_at = _now_iso()
    try:
        loc_info = _safe_load_locations(
            app,
            volume_probe=volume_probe,
            disk_usage=disk_usage,
            local_root=local_root,
        )
    except ArchiveLocationConfigError as exc:
        if raise_on_error:
            status = 403 if exc.code in {"denied", "browser_required", "folder_denied"} else 503
            raise SecondCopyError(status, exc.code, "存放位置读不到") from exc
        return {
            "state": "unreadable",
            "counted": False,
            "totalCount": None,
            "localCount": None,
            "hasSecondCopyCount": None,
            "missingSecondCopyCount": None,
            "unreadableReceiptsCount": None,
            "primaryExternal": None,
            "locations": [],
            "local": {"label": "这台电脑", "inUseCount": None, "online": False, "availableBytes": None},
            "verifyJob": None,
            "autoCopy": None,
            "autoCopyState": "unreadable",
            "checkedAt": checked_at,
        }

    index, idx_err = _load_index_state(app)
    receipts, unreadable_receipts, rcpt_err = _load_receipts_state(app)
    if idx_err is not None or rcpt_err is not None:
        state = idx_err or rcpt_err or "unreadable"
        if raise_on_error:
            if state == "denied":
                raise SecondCopyError(403, "folder_denied", "系统不让读素材索引或归档记录")
            raise SecondCopyError(503, "second_copy_unreadable", "第二份份数没数出来")
        return {
            "state": state,
            "counted": False,
            "totalCount": None,
            "localCount": None,
            "hasSecondCopyCount": None,
            "missingSecondCopyCount": None,
            "unreadableReceiptsCount": unreadable_receipts,
            "primaryExternal": None,
            "locations": loc_info["locations"],
            "local": {**loc_info["local"], "inUseCount": None},
            "verifyJob": None,
            "autoCopy": None,
            "autoCopyState": "unreadable",
            "checkedAt": checked_at,
        }

    try:
        verify_job = _public_verify_job(_normalize_stale_running_job(app, _load_verify_job(app)))
    except SecondCopyError:
        verify_job = None

    locations = loc_info["locations"]
    locations_by_id = {item["id"]: item for item in locations}
    local_volume_id = str(loc_info["local"].get("volumeId") or "")
    records = _collect_asset_copies(index or {"assets": []}, receipts)

    total_count = len(records)
    local_count = 0
    has_second = 0
    per_location_assets: dict[str, set[str]] = {item["id"]: set() for item in locations}

    for aid, rec in records.items():
        has_local = False
        has_ext = False
        for copy in rec["copies"].values():
            lid = copy["locationId"]
            if lid == "local":
                has_local = True
                continue
            if lid in per_location_assets:
                per_location_assets[lid].add(aid)
            if _is_external_copy(lid, locations_by_id, local_volume_id):
                loc_meta = locations_by_id[lid]
                if not loc_meta.get("volumeChanged"):
                    has_ext = True
        if has_local:
            local_count += 1
        if has_ext:
            has_second += 1

    missing_second = total_count - has_second
    enriched_locations: list[CountedVolume] = [
        {**item, "storedCount": len(per_location_assets.get(item["id"], set()))}
        for item in locations
    ]
    primary_external = enriched_locations[0] if enriched_locations else None

    auto_copy, auto_copy_state = _load_auto_copy_state(app)
    return {
        "state": "ready",
        "counted": True,
        "totalCount": total_count,
        "localCount": local_count,
        "hasSecondCopyCount": has_second,
        "missingSecondCopyCount": missing_second,
        "unreadableReceiptsCount": unreadable_receipts,
        "primaryExternal": primary_external,
        "locations": enriched_locations,
        "local": {**loc_info["local"], "inUseCount": local_count},
        "verifyJob": verify_job,
        "autoCopy": auto_copy,
        "autoCopyState": auto_copy_state,
        "revision": loc_info["revision"],
        "lifecycle": loc_info["lifecycle"],
        "checkedAt": checked_at,
    }


def where_for_asset(
    app: StudioApplication,
    asset_id: str,
    *,
    volume_probe: VolumeProbe | None = None,
    disk_usage: DiskProbe | None = None,
    local_root: Path | str | None = None,
) -> Placement:
    """Return honest per-asset placement (PC + external disk) without exposing paths."""
    if not isinstance(asset_id, str) or not asset_id.strip():
        raise SecondCopyError(422, "invalid_asset_id", "素材编号不对")
    aid = asset_id.strip()
    checked_at = _now_iso()

    loc_info = _safe_load_locations(app, volume_probe=volume_probe, disk_usage=disk_usage, local_root=local_root)
    index, idx_err = _load_index_state(app)
    receipts, _unreadable, rcpt_err = _load_receipts_state(app)
    if idx_err == "denied" or rcpt_err == "denied":
        raise SecondCopyError(403, "folder_denied", "没有读取素材记录的权限")
    if idx_err is not None or rcpt_err is not None:
        raise SecondCopyError(503, "where_unreadable", "外接盘里有没有，没读到")

    records = _collect_asset_copies(index or {"assets": []}, receipts)
    rec = records.get(aid)
    if rec is None:
        raise SecondCopyError(404, "asset_not_found", "没找到这份素材")

    locations = loc_info["locations"]
    locations_by_id = {item["id"]: item for item in locations}
    local_volume_id = str(loc_info["local"].get("volumeId") or "")

    pc_present = False
    ext_matches: list[dict[str, Any]] = []
    for copy in rec["copies"].values():
        lid = copy["locationId"]
        if lid == "local":
            pc_present = True
        elif _is_external_copy(lid, locations_by_id, local_volume_id):
            ext_matches.append({**locations_by_id[lid], "verified": copy["verified"]})

    primary_ext = locations[0] if locations else None
    if ext_matches:
        chosen = next((m for m in ext_matches if m.get("online")), ext_matches[0])
        disk_online = bool(chosen.get("online"))
        disk_changed = bool(chosen.get("volumeChanged"))
        disk_info = {
            "registered": True,
            "present": True,
            "online": disk_online,
            "volumeChanged": disk_changed,
            "label": chosen.get("label") or "外接盘",
            "locationId": chosen.get("id"),
            "verified": bool(chosen.get("verified")) and not disk_changed,
        }
        if disk_changed:
            status: Literal["volume_changed", "both_online", "both_offline", "disk_only_online", "disk_only_offline", "pc_only", "missing"] = "volume_changed"
        elif pc_present and disk_online:
            status = "both_online"
        elif pc_present and not disk_online:
            status = "both_offline"
        elif not pc_present and disk_online:
            status = "disk_only_online"
        else:
            status = "disk_only_offline"
    else:
        disk_info = {
            "registered": primary_ext is not None,
            "present": False,
            "online": bool(primary_ext.get("online")) if primary_ext else False,
            "volumeChanged": bool(primary_ext.get("volumeChanged")) if primary_ext else False,
            "label": primary_ext.get("label") if primary_ext else None,
            "locationId": primary_ext.get("id") if primary_ext else None,
            "verified": False,
        }
        status = "pc_only" if pc_present else "missing"

    auto_copy, auto_copy_state = _load_auto_copy_state(app)
    return {
        "assetId": aid,
        "title": rec["title"],
        "pc": {
            "present": pc_present,
            "online": bool(loc_info["local"].get("online")),
            "label": "这台电脑",
        },
        "disk": disk_info,
        "status": status,
        "autoCopy": auto_copy,
        "autoCopyState": auto_copy_state,
        "checkedAt": checked_at,
    }


def get_verify_status(app: StudioApplication) -> Verification:
    job = _normalize_stale_running_job(app, _load_verify_job(app))
    return {"job": _public_verify_job(job)}


def _build_verify_targets(
    app: StudioApplication,
    *,
    location_id: str | None = None,
    volume_probe: VolumeProbe | None = None,
    disk_usage: DiskProbe | None = None,
) -> tuple[list[dict[str, str]], dict[str, LocationView]]:
    loc_info = _safe_load_locations(app, volume_probe=volume_probe, disk_usage=disk_usage)
    locations = loc_info["locations"]
    locations_by_id = {item["id"]: item for item in locations}
    local_volume_id = str(loc_info["local"].get("volumeId") or "")

    index, idx_err = _load_index_state(app)
    receipts, _unreadable, rcpt_err = _load_receipts_state(app)
    if idx_err == "denied" or rcpt_err == "denied":
        raise SecondCopyError(403, "folder_denied", "没有读取素材记录的权限")
    if idx_err is not None or rcpt_err is not None:
        raise SecondCopyError(503, "verify_unreadable", "读不到要核对的素材清单")

    records = _collect_asset_copies(index or {"assets": []}, receipts)
    targets: list[dict[str, str]] = []
    for aid in sorted(records):
        rec = records[aid]
        for (_lid, _rel), copy in sorted(rec["copies"].items()):
            lid = copy["locationId"]
            if location_id and lid != location_id:
                continue
            if not _is_external_copy(lid, locations_by_id, local_volume_id):
                continue
            expected_sha = copy["sha256"] or rec["sha256"]
            if not expected_sha:
                continue
            target_key = f"{aid}:{lid}:{copy['path']}"
            targets.append({
                "key": target_key,
                "assetId": aid,
                "title": rec["title"],
                "locationId": lid,
                "relativePath": copy["path"],
                "expectedSha256": expected_sha,
            })
    return targets, locations_by_id


def _run_verify_worker(
    app: StudioApplication,
    job: VerifyJob,
    targets: list[dict[str, str]],
    locations_by_id: Mapping[str, LocationView],
    stop_event: threading.Event,
    *,
    volume_probe: VolumeProbe | None = None,
    per_item_hook: Callable[[int, Mapping[str, str]], None] | None = None,
    chunk_size: int = _VERIFY_CHUNK_SIZE,
) -> PublicJob:
    store, app_obj = _extract_store_and_app(app)
    effective_probe = volume_probe or getattr(app, "archive_volume_probe", None)
    bindings = _load_bindings(store)["bindings"]

    checked_keys = set(job.get("checkedKeys") or [])
    mismatches = list(job.get("mismatches") or [])
    missing = list(job.get("missing") or [])
    unreadable = list(job.get("unreadable") or [])
    offline_vols: dict[str, str] = {item["locationId"]: item["label"] for item in (job.get("offlineVolumes") or []) if isinstance(item, Mapping)}
    changed_vols: dict[str, str] = {item["locationId"]: item["label"] for item in (job.get("volumeChangedVolumes") or []) if isinstance(item, Mapping)}
    verified_count = int(job.get("verifiedCount") or 0)
    location_failed: set[str] = set()
    location_checked: set[str] = set()

    total = len(targets)
    stopped = False
    stop_reason: str | None = None
    last_flush = time.monotonic()

    def _sync_job_fields() -> None:
        job["checkedKeys"] = sorted(checked_keys)
        job["checkedCount"] = len(checked_keys)
        job["totalCount"] = total
        job["verifiedCount"] = verified_count
        job["mismatches"] = mismatches
        job["missing"] = missing
        job["unreadable"] = unreadable
        job["offlineVolumes"] = [{"locationId": k, "label": v} for k, v in sorted(offline_vols.items())]
        job["volumeChangedVolumes"] = [{"locationId": k, "label": v} for k, v in sorted(changed_vols.items())]
        job["updatedAt"] = _now_iso()

    def _flush(*, force: bool = False) -> None:
        nonlocal last_flush
        now_mono = time.monotonic()
        if force or (now_mono - last_flush) >= _VERIFY_FLUSH_INTERVAL_SECONDS:
            _sync_job_fields()
            _save_verify_job(app, job)
            last_flush = now_mono

    try:
        for idx, target in enumerate(targets):
            key = target["key"]
            if key in checked_keys:
                continue
            if stop_event.is_set():
                stopped = True
                stop_reason = "user_stopped"
                break

            lid = target["locationId"]
            loc_meta: LocationView | dict[str, str] = locations_by_id.get(lid, {})
            label = str(loc_meta.get("label") or "外接盘")
            binding = bindings.get(lid)

            job["currentTitle"] = target["title"]
            job["updatedAt"] = _now_iso()

            root, online, volume_changed, _actual_vid, _free = _resolve_binding_live(
                app_obj,
                lid,
                binding,
                volume_probe=effective_probe,
            )

            if volume_changed:
                changed_vols[lid] = label
                location_failed.add(lid)
                stopped = True
                stop_reason = "volume_changed"
                break

            if not online or root is None:
                offline_vols[lid] = label
                stopped = True
                stop_reason = "disk_unplugged"
                break

            file_path = _safe_rel_under_root(root, target["relativePath"])
            if file_path is None:
                unreadable.append({
                    "assetId": target["assetId"],
                    "title": target["title"],
                    "locationId": lid,
                    "reason": "invalid_location",
                })
                location_failed.add(lid)
            else:
                try:
                    actual_sha = _chunked_file_sha256(file_path, stop_event.is_set, chunk_size=chunk_size)
                except FileNotFoundError:
                    # Distinguish a single missing file from an unplugged volume mid-read.
                    still_online, _vid_after, _free_after = _probe_path_volume(root, volume_probe=effective_probe)
                    if not still_online:
                        offline_vols[lid] = label
                        stopped = True
                        stop_reason = "disk_unplugged"
                        break
                    missing.append({
                        "assetId": target["assetId"],
                        "title": target["title"],
                        "locationId": lid,
                        "reason": "missing_on_disk",
                    })
                    location_failed.add(lid)
                    location_checked.add(lid)
                except OSError as exc:
                    if exc.errno in _DISCONNECT_ERRNOS:
                        offline_vols[lid] = label
                        stopped = True
                        stop_reason = "disk_unplugged"
                        break
                    unreadable.append({
                        "assetId": target["assetId"],
                        "title": target["title"],
                        "locationId": lid,
                        "reason": "unreadable",
                    })
                    location_failed.add(lid)
                    location_checked.add(lid)
                else:
                    if actual_sha is None:
                        stopped = True
                        stop_reason = "user_stopped"
                        break
                    location_checked.add(lid)
                    offline_vols.pop(lid, None)
                    if actual_sha != target["expectedSha256"]:
                        mismatches.append({
                            "assetId": target["assetId"],
                            "title": target["title"],
                            "locationId": lid,
                            "reason": "checksum_mismatch",
                        })
                        location_failed.add(lid)
                    else:
                        verified_count += 1

            checked_keys.add(key)
            _flush(force=False)

            if per_item_hook is not None:
                per_item_hook(idx, target)
                if stop_event.is_set():
                    stopped = True
                    stop_reason = "user_stopped"
                    break
    except Exception:
        job["state"] = "stopped"
        job["stopReason"] = "error"
        job["result"] = None
        job["currentTitle"] = None
        _flush(force=True)
        raise

    if stopped:
        job["state"] = "stopped"
        job["stopReason"] = stop_reason or "user_stopped"
        job["result"] = None
        job["currentTitle"] = None
        _flush(force=True)
        # Never mark a location verified on a partial/unplugged run.
        if stop_reason == "volume_changed":
            for lid in sorted(changed_vols):
                try:
                    store.readback_location(
                        lid,
                        lambda _loc: ReadbackResult.failed("volume_changed"),
                        checked_at=_now_iso(),
                    )
                except ArchiveLocationConfigError:
                    pass
        return _public_verify_job(job) or {}

    finished_at = _now_iso()
    has_issues = bool(mismatches or missing or unreadable or changed_vols)
    if has_issues:
        result: Literal["issues", "offline", "verified"] = "issues"
    elif offline_vols:
        result = "offline"
    else:
        result = "verified"

    job["state"] = "done"
    job["stopReason"] = None
    job["result"] = result
    job["currentTitle"] = None
    job["finishedAt"] = finished_at
    _flush(force=True)

    # Persist real readback results onto ArchiveLocationConfig (never fake verified on offline).
    if not offline_vols:
        for lid in sorted(location_checked | location_failed):
            try:
                if lid in location_failed:
                    reason = "volume_changed" if lid in changed_vols else "checksum_mismatch"
                    def failed_readback(_loc: LocationRecord, _r: str = reason) -> ReadbackResult:
                        return ReadbackResult.failed(_r)

                    store.readback_location(
                        lid,
                        failed_readback,
                        checked_at=finished_at,
                    )
                else:
                    store.readback_location(
                        lid,
                        lambda _loc: ReadbackResult.verified(),
                        checked_at=finished_at,
                    )
            except ArchiveLocationConfigError:
                pass

    return _public_verify_job(job) or {}


def verify_second_copy(
    app: StudioApplication,
    *,
    location_id: str | None = None,
    resume: bool = True,
    background: bool = True,
    volume_probe: VolumeProbe | None = None,
    disk_usage: DiskProbe | None = None,
    per_item_hook: Callable[[int, Mapping[str, str]], None] | None = None,
    chunk_size: int = _VERIFY_CHUNK_SIZE,
) -> Verification:
    """Start or resume a strictly read-only verification run."""
    state_key = str(_state_dir(app))
    with _STATE_LOCK:
        active = _ACTIVE_THREADS.get(state_key)
        if active is not None and (active[0] is None or active[0].is_alive()):
            existing = _load_verify_job(app)
            return {"job": _public_verify_job(existing), "alreadyRunning": True}

        targets, locations_by_id = _build_verify_targets(
            app,
            location_id=location_id,
            volume_probe=volume_probe,
            disk_usage=disk_usage,
        )

        # Refuse to start an empty verification job when the target disk is offline or swapped.
        if location_id:
            loc_meta = locations_by_id.get(location_id)
            if loc_meta is not None:
                label = str(loc_meta.get("label") or "外接盘")
                if loc_meta.get("volumeChanged"):
                    raise SecondCopyError(
                        409,
                        "volume_changed",
                        "插着的是另一块同名的盘，不是登记的那块。插回原来那块，或者把这块另外添加进来",
                    )
                if not loc_meta.get("online"):
                    raise SecondCopyError(409, "disk_offline", f"先插上「{label}」，再点再核对")
        elif targets:
            target_locs = [locations_by_id.get(lid) for lid in {t["locationId"] for t in targets}]
            if all(loc is not None and not loc.get("online") for loc in target_locs):
                first = next(loc for loc in target_locs if loc is not None)
                label = str(first.get("label") or "外接盘")
                if first.get("volumeChanged"):
                    raise SecondCopyError(
                        409,
                        "volume_changed",
                        "插着的是另一块同名的盘，不是登记的那块。插回原来那块，或者把这块另外添加进来",
                    )
                raise SecondCopyError(409, "disk_offline", f"先插上「{label}」，再点再核对")

        target_digest = stable_json_hash([t["key"] + ":" + t["expectedSha256"] for t in targets])[:16]

        previous = _normalize_stale_running_job(app, _load_verify_job(app), locked=True)
        if (
            resume
            and previous is not None
            and previous.get("state") in {"stopped", "interrupted"}
            and previous.get("locationId") == location_id
            and previous.get("targetDigest") == target_digest
            and int(previous.get("checkedCount") or 0) < len(targets)
        ):
            job = previous.copy()
            job["state"] = "running"
            job["stopReason"] = None
            if previous.get("stopReason") == "disk_unplugged":
                job["offlineVolumes"] = []
            job["updatedAt"] = _now_iso()
            job["finishedAt"] = None
            resumed = True
        else:
            now = _now_iso()
            job_id = "vfy-" + hashlib.sha256(f"{state_key}:{now}:{target_digest}".encode("utf-8")).hexdigest()[:12]
            job = {
                "schema_version": VERIFY_JOB_SCHEMA_VERSION,
                "jobId": job_id,
                "state": "running",
                "stopReason": None,
                "result": None,
                "locationId": location_id,
                "targetDigest": target_digest,
                "totalCount": len(targets),
                "checkedCount": 0,
                "verifiedCount": 0,
                "checkedKeys": [],
                "currentTitle": None,
                "mismatches": [],
                "missing": [],
                "unreadable": [],
                "offlineVolumes": [],
                "volumeChangedVolumes": [],
                "startedAt": now,
                "updatedAt": now,
                "finishedAt": None,
            }
            resumed = False

        _save_verify_job(app, job)
        stop_event = threading.Event()

        if not background:
            _ACTIVE_THREADS[state_key] = (None, stop_event)
        else:
            def _runner() -> None:
                try:
                    _run_verify_worker(
                        app,
                        job,
                        targets,
                        locations_by_id,
                        stop_event,
                        volume_probe=volume_probe,
                        per_item_hook=per_item_hook,
                        chunk_size=chunk_size,
                    )
                finally:
                    with _STATE_LOCK:
                        cur = _ACTIVE_THREADS.get(state_key)
                        if cur is not None and cur[1] is stop_event:
                            _ACTIVE_THREADS.pop(state_key, None)

            thread = threading.Thread(target=_runner, name=f"second-copy-verify-{job['jobId']}", daemon=True)
            _ACTIVE_THREADS[state_key] = (thread, stop_event)
            thread.start()
            return {"job": _public_verify_job(job), "resumed": resumed}

    # Run synchronous verification outside _STATE_LOCK so stop_verify() cannot deadlock.
    try:
        pub = _run_verify_worker(
            app,
            job,
            targets,
            locations_by_id,
            stop_event,
            volume_probe=volume_probe,
            per_item_hook=per_item_hook,
            chunk_size=chunk_size,
        )
        return {"job": pub, "resumed": resumed}
    finally:
        with _STATE_LOCK:
            cur = _ACTIVE_THREADS.get(state_key)
            if cur is not None and cur[1] is stop_event:
                _ACTIVE_THREADS.pop(state_key, None)


def stop_verify(app: StudioApplication) -> Verification:
    """Request an active verification run to stop cleanly at its current checkpoint."""
    state_key = str(_state_dir(app))
    with _STATE_LOCK:
        active = _ACTIVE_THREADS.get(state_key)
        if active is not None:
            active[1].set()
        job = _load_verify_job(app)
        if job is not None and job.get("state") in {"running", "stopping"}:
            alive = active is not None and (active[0] is None or active[0].is_alive())
            job["state"] = "stopping" if alive else "stopped"
            job["updatedAt"] = _now_iso()
            _save_verify_job(app, job)
        return {"job": _public_verify_job(job)}


__all__ = [
    "SecondCopyError",
    "VERIFY_JOB_SCHEMA_VERSION",
    "count_second_copy",
    "where_for_asset",
    "verify_second_copy",
    "get_verify_status",
    "stop_verify",
]

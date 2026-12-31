"""Read-only frame extraction and media resolution for inbox footage previews."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication


import contextvars
import io
import json
import logging
import math
import os
import re
import stat
import subprocess
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any

from scripts.atomic_write import write_bytes_atomic
from scripts.intake.asset_library_index import AssetIndexError, validate_relative_path
from scripts.media import cached_file_sha256
from scripts.media_ops.scan_media_manifest import staging_root
from scripts.runtime_paths import local_media_root
from studio.constants import TRASH_RECEIPT_SCHEMA_VERSION
from studio.inbox_manifest import load_partial_scan, load_scan
from studio._project_paths import ProjectStoreError

LOGGER = logging.getLogger(__name__)

ALLOWED_WIDTHS = (320, 640, 1280)
QUEUE_TIMEOUT_SECONDS = 60.0
FRAME_TIMEOUT_SECONDS = 12.0
FRAME_CACHE_CONTROL = "private, max-age=31536000, immutable"

_SCAN_ID_RE = re.compile(r"^[a-f0-9]{64}$")
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_SHA_PREFIX_RE = re.compile(r"^[0-9a-fA-F]{8}$")
_VERSION_NUM_RE = re.compile(r"^[0-9]{1,7}$")
_ASSET_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_JPEG_SOI = b"\xff\xd8"
_SAMPLE_RATIOS = (0.25, 0.5, 0.75)

# Bound in-process decode concurrency so gallery bursts cannot saturate the host.
_RENDER_SEMAPHORE = threading.Semaphore(2)
_CURRENT_ASSET_ID: contextvars.ContextVar[str] = contextvars.ContextVar("_current_asset_id", default="-")


class FrameQueueTimeout(RuntimeError):
    """Raised when waiting for a frame render slot or in-flight leader exceeds the queue limit."""


class FrameVersionNotFound(LookupError):
    """Raised when an explicitly requested asset version or sha256 prefix does not match."""


def _parse_version_param(version: int | str | None) -> tuple[str, int | str | None]:
    if version is None or version == "":
        return ("none", None)
    if isinstance(version, int) and not isinstance(version, bool):
        if 1 <= version <= 9_999_999:
            return ("version", version)
        return ("invalid", None)
    if not isinstance(version, str):
        return ("invalid", None)
    if _SHA_PREFIX_RE.fullmatch(version):
        return ("sha_prefix", version.lower())
    if _VERSION_NUM_RE.fullmatch(version):
        num = int(version)
        return ("version", num) if num >= 1 else ("invalid", None)
    return ("invalid", None)


class _InflightFrame:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: Path | None = None
        self.error: BaseException | None = None


_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT: dict[tuple[str, int, int | None], _InflightFrame] = {}


def _validate_ids(scan_id: str, asset_id: str) -> None:
    if not isinstance(scan_id, str) or not _SCAN_ID_RE.fullmatch(scan_id):
        raise ValueError("invalid_scan_id")
    if not isinstance(asset_id, str) or not _ASSET_ID_RE.fullmatch(asset_id):
        raise ValueError("invalid_asset_id")


def _validate_width(width: int) -> int:
    if type(width) is not int or width not in ALLOWED_WIDTHS:
        raise ValueError("invalid_width")
    return width


def _normalize_ms(ms: int | None) -> int | None:
    if ms is None:
        return None
    if type(ms) is not int or ms < 0:
        raise ValueError("invalid_ms")
    return (ms // 100) * 100


def _no_symlink_below(root: Path, relative: PurePosixPath | Path) -> Path | None:
    current = root
    st: os.stat_result | None = None
    for part in relative.parts:
        if part in ("", ".", ".."):
            return None
        current = current / part
        try:
            st = current.lstat()
        except OSError:
            return None
        if stat.S_ISLNK(st.st_mode):
            return None
    if st is None or not stat.S_ISREG(st.st_mode):
        return None
    try:
        resolved = current.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved


def _safe_regular_file(candidate: Path, allowed_roots: list[Path], *, expected_size: int | None = None) -> Path | None:
    raw = str(candidate)
    if not candidate.is_absolute() or "\x00" in raw or ".." in candidate.parts:
        return None
    for raw_root in allowed_roots:
        try:
            root_resolved = raw_root.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        relative = None
        for base in (root_resolved, raw_root):
            try:
                relative = candidate.relative_to(base)
                break
            except ValueError:
                continue
        if relative is None:
            continue
        verified = _no_symlink_below(root_resolved, relative)
        if verified is not None and _matches_size(verified, expected_size):
            return verified
    return None


def _matches_size(path: Path, expected_size: int | None) -> bool:
    if expected_size is None:
        return True
    try:
        return path.stat().st_size == expected_size
    except OSError:
        return False


def _read_json_file(path: Path) -> JsonRecord | None:
    try:
        st = path.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _lookup_scan_row(scan_id: str, asset_id: str, app: StudioApplication | None = None) -> tuple[JsonRecord, JsonRecord] | None:
    try:
        manifest = load_scan(scan_id)
    except (OSError, ValueError):
        manifest = None
    if manifest is None and app is not None:
        try:
            manifest = load_partial_scan(app, scan_id)
        except (OSError, ValueError):
            manifest = None
    if not isinstance(manifest, dict):
        return None
    items = manifest.get("items")
    if not isinstance(items, list):
        return None
    for row in items:
        if isinstance(row, dict) and row.get("assetId") == asset_id:
            return manifest, row
    return None


def _expected_size(row: JsonRecord) -> int | None:
    signature = row.get("file_signature")
    if isinstance(signature, list) and len(signature) >= 2 and type(signature[1]) is int and signature[1] >= 0:
        return signature[1]
    return None


def _resolve_in_manifest(manifest: JsonRecord, row: JsonRecord, expected_size: int | None) -> Path | None:
    allowed_roots: list[Path] = []
    project_dir_raw = manifest.get("project_dir")
    project_dir: Path | None = None
    if isinstance(project_dir_raw, str) and project_dir_raw and "\x00" not in project_dir_raw:
        cand_dir = Path(project_dir_raw)
        if cand_dir.is_absolute() and ".." not in cand_dir.parts:
            project_dir = cand_dir
            allowed_roots.append(project_dir)
    if row.get("package"):
        try:
            allowed_roots.append(staging_root())
        except (OSError, ValueError):
            pass

    if project_dir is not None and not row.get("package"):
        rel = row.get("relative_path")
        if isinstance(rel, str):
            try:
                safe_rel = validate_relative_path(rel, "relative_path")
                found = _safe_regular_file(project_dir / safe_rel, [project_dir], expected_size=expected_size)
                if found is not None:
                    return found
            except AssetIndexError:
                pass

    abs_raw = row.get("absolute_path")
    if isinstance(abs_raw, str) and abs_raw and "\x00" not in abs_raw and allowed_roots:
        return _safe_regular_file(Path(abs_raw), allowed_roots, expected_size=expected_size)
    return None


def _project_workspace_roots(app: StudioApplication, *, asset_id: str = "-") -> tuple[dict[str, Path], list[Path]]:
    by_name: dict[str, Path] = {}
    all_roots: list[Path] = []
    store = getattr(app, "store", None)
    if store is None:
        return by_name, all_roots
    try:
        projects = store.list_projects()
    except (ProjectStoreError, OSError, ValueError, RuntimeError) as exc:
        LOGGER.warning("inbox_frame projects_unreadable asset=%s reason=%s", asset_id, type(exc).__name__)
        return by_name, all_roots
    for project in projects:
        if not isinstance(project, dict):
            continue
        workspace_info = project.get("local_workspace")
        if not isinstance(workspace_info, dict) or not workspace_info.get("connected"):
            continue
        pid = project.get("id")
        if not isinstance(pid, str) or not pid:
            continue
        try:
            root = store.local_workspace_path(pid)
        except (ProjectStoreError, OSError, ValueError, RuntimeError) as exc:
            LOGGER.warning("inbox_frame workspace_unreadable project=%s asset=%s reason=%s",
                           pid, asset_id, type(exc).__name__)
            continue
        if isinstance(root, Path):
            by_name[root.name] = root
            by_name[pid] = root
            all_roots.append(root)
    return by_name, all_roots


def _resolve_external_root(app: StudioApplication, location_id: str) -> Path | None:
    if not location_id or location_id in ("local", "cloud"):
        return None
    resolver = getattr(app, "resolve_archive_location", None)
    if callable(resolver):
        try:
            resolved = resolver(location_id)
        except (ProjectStoreError, AssetIndexError, OSError, ValueError, RuntimeError):
            return None
        if resolved is None:
            return None
        cand = Path(resolved).expanduser()
        try:
            return cand.resolve(strict=True) if cand.is_dir() else None
        except OSError:
            return None
    roots = getattr(app, "archive_roots", None)
    if isinstance(roots, dict) and location_id in roots:
        cand = Path(roots[location_id]).expanduser()
        try:
            return cand.resolve(strict=True) if cand.is_dir() else None
        except OSError:
            return None
    return None


def _matches_sha256(path: Path, expected_sha: str | None) -> bool:
    if not expected_sha:
        return True
    try:
        return cached_file_sha256(path) == expected_sha
    except OSError:
        return False


_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"})
_VIDEO_EXTS = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".lrf"})


def _resolve_in_asset_index(app: StudioApplication, sha256: str, *, version: int | str | None = None,
                            expected_size: int | None = None, asset_id: str = "-") -> Path | None:
    loader = getattr(app, "load_asset_index", None)
    if not callable(loader):
        return None
    try:
        index = loader()
    except (ProjectStoreError, AssetIndexError, OSError, ValueError, RuntimeError) as exc:
        LOGGER.warning("inbox_frame 读不到索引（不是没有这个素材） asset=%s sha256=%s reason=%s",
                       asset_id, sha256[:12], type(exc).__name__)
        return None
    if not isinstance(index, dict) or not isinstance(index.get("assets"), list):
        return None

    roots_by_name, project_roots = _project_workspace_roots(app, asset_id=asset_id)
    fallback_roots: list[Path] = []
    for cand in (local_media_root(),):
        if isinstance(cand, Path):
            fallback_roots.append(cand)
    index_path = getattr(app, "asset_index_path", None)
    if isinstance(index_path, Path):
        fallback_roots.append(index_path.parent)

    requested_ver: int | None = None
    if isinstance(version, int) and not isinstance(version, bool):
        requested_ver = version
    elif isinstance(version, str) and version.isascii() and version.isdecimal():
        requested_ver = int(version)

    for asset in index["assets"]:
        if not isinstance(asset, dict):
            continue
        versions = asset.get("versions")
        matched_versions: list[JsonRecord] = []
        if isinstance(versions, list):
            for ver in reversed(versions):
                if isinstance(ver, dict) and ver.get("sha256") == sha256:
                    matched_versions.append(ver)
            if requested_ver is not None:
                matched_versions.sort(key=lambda v: v.get("version") != requested_ver)

        top_matches = asset.get("sha256") == sha256 or asset.get("source_sha256") == sha256
        if not matched_versions and not top_matches:
            continue

        preferred_roots: list[Path] = []
        for key in (asset.get("source_project"), asset.get("source")):
            if isinstance(key, str) and key in roots_by_name:
                preferred_roots.append(roots_by_name[key])
        local_candidate_roots = [*preferred_roots, *project_roots, *fallback_roots]

        orig_candidates: list[tuple[str, str, int | None, str | None]] = []
        preview_candidates: list[tuple[str, str, int | None, str | None]] = []
        for ver in matched_versions:
            ver_size = ver.get("size") if type(ver.get("size")) is int and ver.get("size") >= 0 else expected_size
            locations = ver.get("locations")
            if isinstance(locations, list):
                for loc in locations:
                    if not isinstance(loc, dict) or not isinstance(loc.get("path"), str):
                        continue
                    loc_id = str(loc.get("locationId") or "local").strip() or "local"
                    if loc_id == "cloud":
                        continue
                    kind = str(loc.get("kind") or "original").strip().lower() or "original"
                    loc_sha = loc.get("sha256") if isinstance(loc.get("sha256"), str) and _SHA256_RE.fullmatch(loc["sha256"]) else None
                    if kind == "original":
                        orig_candidates.append((loc["path"], loc_id, ver_size, loc_sha))
                    else:
                        # Non-original previews have their own size and sha256; never compare against original size.
                        loc_size = loc.get("size") if type(loc.get("size")) is int and loc["size"] >= 0 else None
                        preview_candidates.append((loc["path"], loc_id, loc_size, loc_sha))
        if top_matches:
            top_size = asset.get("source_size") if type(asset.get("source_size")) is int and asset.get("source_size") >= 0 else expected_size
            for field in ("source_relative_path", "icloud_copy"):
                val = asset.get(field)
                if isinstance(val, str):
                    orig_candidates.append((val, "local", top_size, None))

        def _try_candidate(
            rel_raw: str,
            loc_id: str,
            size_hint: int | None,
            sha_hint: str | None,
            *,
            verify_sha: bool = True,
        ) -> Path | None:
            try:
                safe_rel = validate_relative_path(rel_raw, "asset_location")
            except AssetIndexError:
                return None
            if loc_id != "local":
                ext_root = _resolve_external_root(app, loc_id)
                if ext_root is None:
                    return None
                found = _safe_regular_file(ext_root / safe_rel, [ext_root], expected_size=size_hint)
                if found is not None and (not verify_sha or _matches_sha256(found, sha_hint)):
                    return found
                return None
            for root in local_candidate_roots:
                found = _safe_regular_file(root / safe_rel, [root], expected_size=size_hint)
                if found is not None and (not verify_sha or _matches_sha256(found, sha_hint)):
                    return found
            return None

        # Pass 1: originals (local or online external disk) — size and safe path only, never hash large originals.
        for rel_raw, loc_id, size_hint, sha_hint in orig_candidates:
            found = _try_candidate(rel_raw, loc_id, size_hint, sha_hint, verify_sha=False)
            if found is not None:
                return found

        # Pass 2: fallback to non-original preview/sample (prefer video previews before static images).
        preview_candidates.sort(key=lambda c: (0 if c[1] == "local" else 1, 0 if Path(c[0]).suffix.lower() in _VIDEO_EXTS else 1))
        for rel_raw, loc_id, size_hint, sha_hint in preview_candidates:
            found = _try_candidate(rel_raw, loc_id, size_hint, sha_hint, verify_sha=True)
            if found is not None:
                return found
    return None


def _resolve_in_trash_receipts(app: StudioApplication, sha256: str, *, expected_size: int | None = None) -> Path | None:
    settings_dir = getattr(app, "settings_dir", None)
    if not isinstance(settings_dir, Path):
        return None
    receipts_dir = settings_dir / "trash-receipts"
    system_trash_dir = settings_dir / "system-trash"
    if receipts_dir.is_symlink() or not receipts_dir.is_dir():
        return None
    if system_trash_dir.is_symlink() or not system_trash_dir.is_dir():
        return None

    for receipt_file in sorted(receipts_dir.glob("*.json")):
        payload = _read_json_file(receipt_file)
        if payload is None or payload.get("schema_version") != TRASH_RECEIPT_SCHEMA_VERSION:
            continue
        receipts = payload.get("receipts")
        if not isinstance(receipts, dict):
            continue
        matching_loc_ids = [
            rec.get("trash_location_id")
            for rec in receipts.values()
            if isinstance(rec, dict)
            and (rec.get("sha256") == sha256 or rec.get("content_sha256") == sha256)
            and isinstance(rec.get("trash_location_id"), str)
            and rec.get("trash_location_id")
        ]
        if not matching_loc_ids:
            continue
        registry = _read_json_file(system_trash_dir / receipt_file.name)
        if registry is None or registry.get("schema_version") != 1:
            continue
        locations = registry.get("locations")
        if not isinstance(locations, dict):
            continue
        for loc_id in matching_loc_ids:
            raw_target = locations.get(loc_id)
            if not isinstance(raw_target, str) or not raw_target or "\x00" in raw_target:
                continue
            target = Path(raw_target)
            if not target.is_absolute() or ".." in target.parts:
                continue
            try:
                st = target.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                continue
            if not _matches_size(target, expected_size):
                continue
            return target
    return None


def _resolve_in_asset_index_by_id(
    app: StudioApplication, asset_id: str, *, version: int | str | None = None
) -> tuple[Path | None, str, str] | None:
    if not isinstance(asset_id, str) or not _ASSET_ID_RE.fullmatch(asset_id):
        return None
    loader = getattr(app, "load_asset_index", None)
    if not callable(loader):
        return None
    try:
        index = loader()
    except (ProjectStoreError, AssetIndexError, OSError, ValueError, RuntimeError) as exc:
        LOGGER.warning("inbox_frame 读不到索引（不是没有这个素材） asset=%s reason=%s",
                       asset_id, type(exc).__name__)
        return None
    if not isinstance(index, dict) or not isinstance(index.get("assets"), list):
        return None

    matched = next(
        (a for a in index["assets"] if isinstance(a, dict) and a.get("asset_id") == asset_id),
        None,
    )
    if matched is None:
        return None

    versions = matched.get("versions") if isinstance(matched.get("versions"), list) else []
    version_kind, version_val = _parse_version_param(version)
    selected_ver: JsonRecord | None = None
    sha256: JsonValue = None
    top_size = matched.get("source_size")
    top_size_valid = top_size if type(top_size) is int and top_size >= 0 else None
    size_hint: int | None = None
    index_version_hint: int | str | None = version

    if version_kind == "invalid":
        raise FrameVersionNotFound("version_not_found")
    if version_kind == "none":
        if versions and isinstance(versions[-1], dict):
            selected_ver = versions[-1]
        sha256 = (selected_ver or {}).get("sha256") or matched.get("source_sha256") or matched.get("sha256")
        if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256):
            return None
        ver_size = (selected_ver or {}).get("size")
        size_hint = ver_size if type(ver_size) is int and ver_size >= 0 else top_size_valid
    elif version_kind == "version":
        has_version_numbers = any(
            isinstance(v, dict) and v.get("version") is not None
            for v in versions
        )
        if not has_version_numbers:
            raw_top_ver = matched.get("version")
            if isinstance(raw_top_ver, int) and not isinstance(raw_top_ver, bool):
                top_ver = raw_top_ver
            elif isinstance(raw_top_ver, str) and _VERSION_NUM_RE.fullmatch(raw_top_ver):
                top_ver = int(raw_top_ver)
            else:
                top_ver = 1
            if version_val != top_ver:
                raise FrameVersionNotFound("version_not_found")
            if versions and isinstance(versions[-1], dict):
                selected_ver = versions[-1]
            sha256 = (selected_ver or {}).get("sha256") or matched.get("source_sha256") or matched.get("sha256")
            if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256):
                return None
            ver_size = (selected_ver or {}).get("size")
            size_hint = ver_size if type(ver_size) is int and ver_size >= 0 else top_size_valid
        else:
            for v in reversed(versions):
                if isinstance(v, dict) and v.get("version") == version_val:
                    selected_ver = v
                    break
            if selected_ver is None:
                raise FrameVersionNotFound("version_not_found")
            sha256 = selected_ver.get("sha256")
            if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256):
                raise FrameVersionNotFound("version_not_found")
            ver_size = selected_ver.get("size")
            size_hint = ver_size if type(ver_size) is int and ver_size >= 0 else None
            index_version_hint = version_val
    else:
        prefix = str(version_val)
        for v in reversed(versions):
            if not isinstance(v, dict):
                continue
            cand = v.get("sha256")
            if isinstance(cand, str) and _SHA256_RE.fullmatch(cand) and cand.startswith(prefix):
                selected_ver = v
                sha256 = cand
                break
        if sha256 is None:
            for cand in (matched.get("sha256"), matched.get("source_sha256")):
                if isinstance(cand, str) and _SHA256_RE.fullmatch(cand) and cand.startswith(prefix):
                    sha256 = cand
                    break
        if sha256 is None:
            raise FrameVersionNotFound("version_not_found")
        if selected_ver is not None:
            ver_size = selected_ver.get("size")
            if type(ver_size) is int and ver_size >= 0:
                size_hint = ver_size
            elif sha256 == matched.get("source_sha256"):
                size_hint = top_size_valid
            else:
                size_hint = None
            ver_num = selected_ver.get("version")
            index_version_hint = ver_num if isinstance(ver_num, int) and not isinstance(ver_num, bool) else None
        else:
            size_hint = top_size_valid
            index_version_hint = None

    category = str(matched.get("category") or "").lower()
    rel_hint = str(matched.get("source_relative_path") or "").lower()
    if category == "video" or rel_hint.endswith((".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".lrf")):
        media_type = "video"
    elif category in ("photo", "image") or rel_hint.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")):
        media_type = "image"
    else:
        return None
    path = _resolve_in_asset_index(app, sha256, version=index_version_hint, expected_size=size_hint, asset_id=asset_id)
    if path is None:
        path = _resolve_in_trash_receipts(app, sha256, expected_size=size_hint)
    if path is not None and media_type == "video" and path.suffix.lower() in _IMAGE_EXTS:
        media_type = "image"
    return path, sha256, media_type


def _resolve_asset_entry(app: StudioApplication, scan_id: str, asset_id: str, *, version: int | str | None = None
                         ) -> tuple[Path | None, str, str] | None:
    _validate_ids(scan_id, asset_id)
    found_row = _lookup_scan_row(scan_id, asset_id, app=app)
    if found_row is None:
        return _resolve_in_asset_index_by_id(app, asset_id, version=version)
    manifest, row = found_row
    sha256 = row.get("sha256")
    media_type = row.get("media_type")
    if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256):
        return None
    if media_type not in ("image", "video"):
        return None
    size_hint = _expected_size(row)
    path = _resolve_in_manifest(manifest, row, size_hint)
    if path is None:
        path = _resolve_in_asset_index(app, sha256, version=version, expected_size=size_hint, asset_id=asset_id)
    if path is None:
        path = _resolve_in_trash_receipts(app, sha256, expected_size=size_hint)
    if path is not None and media_type == "video" and path.suffix.lower() in _IMAGE_EXTS:
        media_type = "image"
    return path, sha256, media_type


def resolve_asset_media(
    app: StudioApplication,
    scan_id: str,
    asset_id: str,
    *,
    version: int | str | None = None,
) -> Path | None:
    """Resolve an asset's readable local file strictly from scan manifest, index, or trash receipts."""
    entry = _resolve_asset_entry(app, scan_id, asset_id, version=version)
    return entry[0] if entry is not None else None


def _cache_path(sha256: str, width: int, ms: int | None = None) -> Path:
    root = staging_root().resolve()
    frames_dir = root / "frames"
    if frames_dir.is_symlink():
        raise ValueError("frames_cache_symlink")
    name = f"{sha256}_{width}.jpg" if ms is None else f"{sha256}_{width}_ms{ms}.jpg"
    if Path(name).name != name:
        raise ValueError("invalid_cache_name")
    path = frames_dir / name
    if path.is_symlink():
        raise ValueError("frames_cache_symlink")
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("frames_cache_escape")
    return path


def _read_valid_cache(path: Path) -> Path | None:
    try:
        st = path.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_size < 2:
        return None
    try:
        with path.open("rb") as handle:
            head = handle.read(2)
    except OSError:
        return None
    return path if head == _JPEG_SOI else None


def _render_image(path: Path, width: int, deadline: float) -> bytes | None:
    if time.monotonic() >= deadline:
        return None
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError:
        return None
    try:
        from pillow_heif import register_heif_opener
        register_heif_opener()
    except ImportError:
        pass
    try:
        with Image.open(path) as raw_img:
            img = ImageOps.exif_transpose(raw_img)
            if img.mode != "RGB":
                img = img.convert("RGB")
            img.thumbnail((width, width), Image.Resampling.LANCZOS)
            if time.monotonic() >= deadline:
                return None
            output = io.BytesIO()
            img.save(output, format="JPEG", quality=82)
            data = output.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError, SyntaxError, RuntimeError) as exc:
        LOGGER.warning("inbox_frame image_decode_failed asset=%s reason=%s",
                       _CURRENT_ASSET_ID.get(), type(exc).__name__)
        return None
    return data if data.startswith(_JPEG_SOI) else None


def _probe_video(path: Path, deadline: float) -> tuple[JsonRecord, float] | None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
             "-show_format", "-show_streams", "-of", "json", str(path)],
            capture_output=True, text=True, check=True, timeout=remaining,
        )
        payload = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    streams = payload.get("streams")
    if not isinstance(streams, list):
        return None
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
        return None
    raw_duration = stream.get("duration") or (payload.get("format") or {}).get("duration")
    try:
        duration = float(raw_duration)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(duration) or duration <= 0:
        return None
    return stream, duration


def _video_filter(stream: JsonRecord, width: int) -> tuple[str, bool]:
    """Reuse video_subtitles' HDR-to-SDR tonemapping filter for HLG/PQ/10-bit streams."""
    from scripts.video_tools.video_subtitles import _caption_encoding, _requires_hdr

    scale = f"scale={width}:{width}:force_original_aspect_ratio=decrease"
    if _requires_hdr(stream):
        hdr_filters, _, _ = _caption_encoding(stream, sdr=True)
        return ",".join([*hdr_filters, scale, "format=yuvj420p"]), True
    return scale, False


def _score_frame(data: bytes) -> tuple[bool, float]:
    """Prefer non-black frames, then rank by Laplacian variance sharpness."""
    try:
        from PIL import Image, ImageFilter, ImageStat, UnidentifiedImageError
    except ImportError:
        return (False, -1.0)
    try:
        with Image.open(io.BytesIO(data)) as img:
            gray = img.convert("L")
            luma = ImageStat.Stat(gray)
            mean_luma = luma.mean[0]
            std_luma = luma.stddev[0]
            is_black = mean_luma < 8.0 and std_luma < 8.0
            if min(gray.size) >= 3:
                edges = gray.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), 1, 128))
            else:
                edges = gray.filter(ImageFilter.FIND_EDGES)
            sharpness = ImageStat.Stat(edges).var[0]
            return (not is_black, float(sharpness))
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError, SyntaxError, RuntimeError) as exc:
        LOGGER.warning("inbox_frame frame_score_failed asset=%s reason=%s",
                       _CURRENT_ASSET_ID.get(), type(exc).__name__)
        return (False, -1.0)


def _extract_video_frame(path: Path, timestamp: float, vf: str, deadline: float) -> bytes | None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
        "-ss", f"{timestamp:.3f}", "-i", str(path), "-frames:v", "1",
        "-vf", vf, "-q:v", "4", "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1",
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, check=True, timeout=remaining)
    except (OSError, subprocess.SubprocessError):
        return None
    data = result.stdout
    return data if data.startswith(_JPEG_SOI) else None


def _render_video(path: Path, width: int, deadline: float, ms: int | None = None) -> bytes | None:
    probed = _probe_video(path, deadline)
    if probed is None:
        return None
    stream, duration = probed
    try:
        vf, _ = _video_filter(stream, width)
    except (ValueError, KeyError, TypeError, RuntimeError, ImportError) as exc:
        LOGGER.warning("inbox_frame video_filter_failed asset=%s reason=%s",
                       _CURRENT_ASSET_ID.get(), type(exc).__name__)
        return None
    if ms is not None:
        if time.monotonic() >= deadline:
            return None
        target_ts = min(ms / 1000.0, max(0.0, duration - 0.1))
        return _extract_video_frame(path, target_ts, vf, deadline)
    best_data: bytes | None = None
    best_score: tuple[bool, float] = (False, -1.0)
    for ratio in _SAMPLE_RATIOS:
        if time.monotonic() >= deadline:
            return None
        candidate = _extract_video_frame(path, duration * ratio, vf, deadline)
        if candidate is None:
            continue
        score = _score_frame(candidate)
        if best_data is None or score > best_score:
            best_data = candidate
            best_score = score
    return best_data


def _render_media(
    path: Path,
    media_type: str,
    width: int,
    deadline: float,
    ms: int | None = None,
) -> bytes | None:
    if media_type == "image":
        return _render_image(path, width, deadline)
    if media_type == "video":
        return _render_video(path, width, deadline, ms=ms)
    return None


def render_frame(
    app: StudioApplication,
    scan_id: str,
    asset_id: str,
    *,
    width: int,
    version: int | str | None = None,
    ms: int | None = None,
) -> Path | None:
    """Render and atomically cache a JPEG frame for the asset at width 320, 640, or 1280."""
    _validate_ids(scan_id, asset_id)
    _validate_width(width)
    ms_bucket = _normalize_ms(ms)

    found_row = _lookup_scan_row(scan_id, asset_id, app=app)
    if found_row is None:
        fallback = _resolve_in_asset_index_by_id(app, asset_id, version=version)
        if fallback is None:
            return None
        source_path, sha256, media_type = fallback
        effective_ms = ms_bucket if media_type == "video" else None
        cache_file = _cache_path(sha256, width, ms=effective_ms)
        cached = _read_valid_cache(cache_file)
        if cached is not None:
            return cached
        if source_path is None:
            return None
    else:
        manifest, row = found_row
        sha256 = row.get("sha256")
        media_type = row.get("media_type")
        if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256):
            return None
        if media_type not in ("image", "video"):
            return None

        effective_ms = ms_bucket if media_type == "video" else None
        cache_file = _cache_path(sha256, width, ms=effective_ms)
        cached = _read_valid_cache(cache_file)
        if cached is not None:
            return cached

        size_hint = _expected_size(row)
        source_path = _resolve_in_manifest(manifest, row, size_hint)
        if source_path is None:
            source_path = _resolve_in_asset_index(app, sha256, version=version, expected_size=size_hint, asset_id=asset_id)
        if source_path is None:
            source_path = _resolve_in_trash_receipts(app, sha256, expected_size=size_hint)
        if source_path is None:
            return None

    queue_deadline = time.monotonic() + QUEUE_TIMEOUT_SECONDS
    flight_key = (sha256, width, effective_ms)
    with _INFLIGHT_LOCK:
        cached = _read_valid_cache(cache_file)
        if cached is not None:
            return cached
        existing = _INFLIGHT.get(flight_key)
        if existing is None:
            flight = _InflightFrame()
            _INFLIGHT[flight_key] = flight
            is_leader = True
        else:
            flight = existing
            is_leader = False

    if not is_leader:
        wait_budget = queue_deadline - time.monotonic()
        if wait_budget <= 0 or not flight.event.wait(timeout=wait_budget):
            LOGGER.warning("inbox_frame queue_timeout asset=%s width=%d role=follower", asset_id, width)
            raise FrameQueueTimeout("frame_queue_timeout")
        if flight.error is not None:
            raise flight.error
        return flight.result

    acquired = False
    token = _CURRENT_ASSET_ID.set(asset_id)
    try:
        wait_budget = queue_deadline - time.monotonic()
        if wait_budget <= 0 or not _RENDER_SEMAPHORE.acquire(timeout=wait_budget):
            LOGGER.warning("inbox_frame queue_timeout asset=%s width=%d role=leader", asset_id, width)
            exc = FrameQueueTimeout("frame_queue_timeout")
            flight.error = exc
            raise exc
        acquired = True
        cached = _read_valid_cache(cache_file)
        if cached is not None:
            flight.result = cached
            return cached
        # Start the per-frame render budget only after acquiring a render slot.
        render_deadline = time.monotonic() + FRAME_TIMEOUT_SECONDS
        if effective_ms is None:
            data = _render_media(source_path, media_type, width, render_deadline)
        else:
            data = _render_media(source_path, media_type, width, render_deadline, ms=effective_ms)
        if not data or not data.startswith(_JPEG_SOI) or time.monotonic() >= render_deadline:
            flight.result = None
            return None
        write_bytes_atomic(cache_file, data, random_temp=True, cleanup="always", fsync=True)
        flight.result = cache_file
        return cache_file
    except BaseException as exc:
        flight.error = exc
        raise
    finally:
        _CURRENT_ASSET_ID.reset(token)
        if acquired:
            _RENDER_SEMAPHORE.release()
        with _INFLIGHT_LOCK:
            if _INFLIGHT.get(flight_key) is flight:
                _INFLIGHT.pop(flight_key, None)
            flight.event.set()

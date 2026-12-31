#!/usr/bin/env python3
"""Read-only local Mac folder photo scanner for the phone triage workflow."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import tzinfo
    from scripts.json_types import JsonRecord, JsonValue


_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
_REPO_ROOT_DIR = str(_Path(__file__).resolve().parents[2])
for _dir in (_REPO_ROOT_DIR, _SCRIPTS_ROOT_DIR):
    if _dir not in _sys.path:
        _sys.path.insert(0, _dir)

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat as file_stat
import subprocess
import tempfile
import uuid
from collections.abc import Callable, Collection, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

try:
    import pillow_heif
except ImportError:
    pillow_heif = None
else:
    pillow_heif.register_heif_opener()

from atomic_write import write_bytes_atomic
from intake import photos_album_pull, photos_triage
from media import file_sha256, image_info_for_image
from media_ops import scan_media_manifest
from runtime_paths import local_media_root


SUPPORTED_PHOTO_EXTS = frozenset({".jpg", ".jpeg", ".heic", ".png"})
MAX_PREVIEW_LONG_EDGE = 1600
MAX_TITLE_LENGTH = 80

_SCREENSHOT_CN_TOKENS = ("截屏", "截图")
_SCREENSHOT_EN_TOKENS = ("screenshot", "screen shot")
_PHOTOS_LIBRARY_SUFFIX = ".photoslibrary"
_CONTROL_OR_NEWLINE_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u200b-\u200f\ufeff]")
_EMBEDDED_PATH_RE = re.compile(
    r"(?:^|[\s'\"(])(?:/(?:Users|Volumes|private|var|tmp|home|etc|System|Library)/|[A-Za-z]:\\)"
)
_PHOTOS_ID_RE = re.compile(r"(?:PHAsset|localIdentifier|/L0/001\b|folder:sha256:[0-9a-f]{64})", re.IGNORECASE)


def _has_lone_surrogate(value: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)


def _validate_folder_title(raw: str | None, *, fallback_name: str) -> tuple[str | None, str | None]:
    """Validate optional --title or sanitize default folder basename without leaking paths."""
    if raw is not None:
        if not isinstance(raw, str):
            return None, "标题格式无效。"
        cleaned = raw.strip()
        if (
            not cleaned
            or len(cleaned) > MAX_TITLE_LENGTH
            or _has_lone_surrogate(cleaned)
            or _CONTROL_OR_NEWLINE_RE.search(cleaned)
            or "/" in cleaned
            or "\\" in cleaned
            or _EMBEDDED_PATH_RE.search(cleaned)
            or _PHOTOS_ID_RE.search(cleaned)
        ):
            return None, "标题格式无效或包含不允许的内容。"
        return cleaned, None

    default_title = fallback_name.strip()
    default_title = _CONTROL_OR_NEWLINE_RE.sub("", default_title).replace("/", " ").replace("\\", " ").strip()
    if len(default_title) > MAX_TITLE_LENGTH:
        default_title = default_title[:MAX_TITLE_LENGTH].strip()
    if not default_title or _has_lone_surrogate(default_title) or _PHOTOS_ID_RE.search(default_title):
        default_title = "文件夹照片"
    return default_title, None


def _is_photos_library_path(path: Path) -> bool:
    return any(part.lower().endswith(_PHOTOS_LIBRARY_SUFFIX) for part in path.parts)


def _validate_folder_root(folder: str | Path) -> tuple[Path | None, str | None, str | None]:
    """Validate folder argument read-only without following symlinks or entering .photoslibrary."""
    if not isinstance(folder, (str, Path)):
        return None, "invalid_argument", "文件夹参数无效。"
    raw_text = str(folder).strip()
    if not raw_text:
        return None, "invalid_argument", "文件夹路径不能为空。"
    expanded = Path(raw_text).expanduser()
    try:
        if expanded.is_symlink():
            return None, "symlink_not_allowed", "不支持扫描符号链接目录。"
    except OSError:
        return None, "folder_unreadable", "无法读取文件夹状态。"
    if _is_photos_library_path(expanded):
        return None, "photos_library_not_allowed", "不支持扫描照片图库包（.photoslibrary）。"
    try:
        if not expanded.exists():
            return None, "folder_not_found", "找不到指定的文件夹。"
        if not expanded.is_dir():
            return None, "not_a_directory", "指定的路径不是文件夹。"
        resolved = expanded.resolve()
        if _is_photos_library_path(resolved):
            return None, "photos_library_not_allowed", "不支持扫描照片图库包（.photoslibrary）。"
        os.listdir(resolved)
    except PermissionError:
        return None, "folder_unreadable", "没有权限读取指定的文件夹。"
    except OSError:
        return None, "folder_unreadable", "无法读取指定的文件夹。"
    return resolved, None, None


def _read_camera_model(path: Path) -> str | None:
    """只读 EXIF 相机型号（标签 272）。读不出按没有相机型号处理。

    这样 PNG 会被当成截屏，不发给模型，属于偏保守的处理。
    """
    try:
        with Image.open(path) as img:
            exif = img.getexif()
            if exif:
                model = exif.get(272)
                if isinstance(model, str):
                    cleaned = model.strip(" \x00")
                    if cleaned:
                        return cleaned
                elif isinstance(model, bytes):
                    cleaned = model.decode("utf-8", errors="ignore").strip(" \x00")
                    if cleaned:
                        return cleaned
    except (OSError, ValueError, SyntaxError):
        return None
    return None


def is_folder_screenshot(path: Path, *, camera_model: str | None = None) -> bool:
    """Identify screenshots by filename keywords or PNG lacking EXIF camera model."""
    name = path.name
    lower_name = name.lower()
    if any(tok in name for tok in _SCREENSHOT_CN_TOKENS):
        return True
    if any(tok in lower_name for tok in _SCREENSHOT_EN_TOKENS):
        return True
    if path.suffix.lower() == ".png":
        model = camera_model if camera_model is not None else _read_camera_model(path)
        if not (isinstance(model, str) and model.strip()):
            return True
    return False


def _decode_heic_fallback_jpeg(path: Path) -> bytes | None:
    """Fallback decoder for HEIC when Pillow lacks a HEIF plugin."""
    if path.suffix.lower() != ".heic":
        return None
    with tempfile.TemporaryDirectory(prefix="folder-heic-dec-") as tmp:
        out_jpg = Path(tmp) / "decoded.jpg"
        if shutil.which("sips"):
            try:
                proc = subprocess.run(
                    ["sips", "-s", "format", "jpeg", str(path), "--out", str(out_jpg)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                    check=False,
                )
                if proc.returncode == 0 and out_jpg.is_file():
                    return out_jpg.read_bytes()
            except (OSError, subprocess.TimeoutExpired):
                pass
        if shutil.which("ffmpeg"):
            try:
                proc = subprocess.run(
                    ["ffmpeg", "-v", "error", "-y", "-i", str(path), "-frames:v", "1", str(out_jpg)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                    check=False,
                )
                if proc.returncode == 0 and out_jpg.is_file():
                    return out_jpg.read_bytes()
            except (OSError, subprocess.TimeoutExpired):
                pass
    return None


def _render_preview_jpeg(src_path: Path, dest_path: Path) -> tuple[int, int, int, int] | None:
    """Create a metadata-stripped sRGB JPEG preview read-only from src_path.

    Returns (pixel_width, pixel_height, preview_width, preview_height) or None on decode failure.
    """
    def _encode_from_pil(img: Image.Image) -> tuple[int, int, int, int]:
        transposed = ImageOps.exif_transpose(img)
        orig_w, orig_h = int(transposed.size[0]), int(transposed.size[1])
        if orig_w < 1 or orig_h < 1:
            raise ValueError("invalid image dimensions")
        if transposed.mode in ("RGBA", "LA") or (transposed.mode == "P" and "transparency" in transposed.info):
            rgba = transposed.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[-1])
            rgb = bg
        else:
            rgb = transposed.convert("RGB")
        long_edge = max(rgb.size)
        if long_edge > MAX_PREVIEW_LONG_EDGE:
            scale = MAX_PREVIEW_LONG_EDGE / float(long_edge)
            new_w = max(1, int(round(rgb.size[0] * scale)))
            new_h = max(1, int(round(rgb.size[1] * scale)))
            rgb = rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)
        prev_w, prev_h = int(rgb.size[0]), int(rgb.size[1])
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=88, optimize=True)
        write_bytes_atomic(dest_path, buf.getvalue(), mode=0o600, fsync=True)
        return orig_w, orig_h, prev_w, prev_h

    decode_errors = (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError, EOFError)
    try:
        with Image.open(src_path) as img:
            return _encode_from_pil(img)
    except UnidentifiedImageError:
        fallback = _decode_heic_fallback_jpeg(src_path)
        if fallback is None:
            return None
        try:
            with Image.open(io.BytesIO(fallback)) as img:
                return _encode_from_pil(img)
        except decode_errors:
            return None
    except decode_errors:
        return None


def _resolve_capture_time(
    probe: Mapping[str, JsonValue],
    mtime_dt: datetime,
) -> tuple[str, str]:
    """Return (creationDate_iso, creationDateSource) preferring EXIF then file mtime."""
    captured_at = probe.get("captured_at")
    if isinstance(captured_at, str) and captured_at.strip():
        parsed = photos_triage._parse_datetime(captured_at)
        if parsed is not None:
            return parsed.isoformat(), "exif"
    captured_local = probe.get("captured_local")
    if isinstance(captured_local, str) and captured_local.strip():
        try:
            naive = datetime.fromisoformat(captured_local.strip())
            if naive.tzinfo is None:
                aware = naive.replace(tzinfo=mtime_dt.tzinfo)
            else:
                aware = naive
            return aware.isoformat(), "exif_local"
        except ValueError:
            pass
    return mtime_dt.isoformat(), "file_mtime"


def _preflight_walk_folder(root_folder: Path) -> tuple[list[Path], int, bool]:
    """Safely inspect folder tree without following symlinks or entering hidden/.photoslibrary dirs.

    Returns (readable_photo_paths, unreadable_count, has_scan_folder_hazard).
    has_scan_folder_hazard is True when scan_media_manifest.scan_folder would crash on PermissionError,
    traverse a .photoslibrary package, or unpack a .livp archive into local staging.
    """
    candidates: list[Path] = []
    unreadable_count = 0
    has_hazard = False

    def _on_walk_error(_exc: OSError) -> None:
        nonlocal unreadable_count, has_hazard
        unreadable_count += 1
        has_hazard = True

    for directory, dirs, files in os.walk(root_folder, followlinks=False, onerror=_on_walk_error):
        base = Path(directory)
        kept_dirs: list[str] = []
        for d in sorted(dirs):
            if d.startswith("."):
                continue
            dpath = base / d
            if d.lower().endswith(_PHOTOS_LIBRARY_SUFFIX):
                has_hazard = True
                continue
            try:
                if dpath.is_symlink():
                    continue
            except OSError:
                unreadable_count += 1
                has_hazard = True
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs

        for name in sorted(files):
            if name.startswith("."):
                continue
            fpath = base / name
            ext = fpath.suffix.lower()
            if ext == ".livp":
                has_hazard = True
                continue
            if ext not in SUPPORTED_PHOTO_EXTS:
                # Non-photo files (e.g. videos) are ignored in this unit.
                # If a non-photo media file is OS-unreadable, avoid scan_folder crashing on it.
                if not os.access(fpath, os.R_OK):
                    has_hazard = True
                continue
            try:
                st = fpath.lstat()
            except OSError:
                unreadable_count += 1
                has_hazard = True
                continue
            if not file_stat.S_ISREG(st.st_mode):
                # Skip symlinks, sockets, FIFOs, etc.
                continue
            if getattr(st, "st_flags", 0) & getattr(file_stat, "SF_DATALESS", 0x40000000):
                unreadable_count += 1
                has_hazard = True
                continue
            try:
                with fpath.open("rb") as fh:
                    fh.read(1)
            except OSError:
                unreadable_count += 1
                has_hazard = True
                continue
            candidates.append(fpath)

    return candidates, unreadable_count, has_hazard


def _probe_folder_photos(
    root_folder: Path,
    *,
    local_tz: tzinfo,
) -> tuple[list[JsonRecord], int]:
    """Scan folder photos reusing scan_media_manifest.scan_folder and media.file_sha256."""
    candidates, unreadable_count, has_hazard = _preflight_walk_folder(root_folder)
    candidate_set = {p.resolve() for p in candidates}
    folder_source = "folder:" + hashlib.sha256(str(root_folder).encode("utf-8")).hexdigest()[:12]

    manifest_by_resolved: dict[Path, dict[str, Any]] = {}
    if not has_hazard and candidates:
        try:
            manifest = scan_media_manifest.scan_folder(root_folder, source=folder_source)
            unreadable_count += int(manifest.get("disconnected") or 0)
            for row in manifest.get("items", []):
                if not isinstance(row, dict):
                    continue
                ext = str(row.get("extension") or "").lower()
                if ext not in SUPPORTED_PHOTO_EXTS:
                    continue
                abs_raw = row.get("absolute_path")
                if not isinstance(abs_raw, str) or not abs_raw:
                    continue
                p = Path(abs_raw)
                if p.is_symlink() or _is_photos_library_path(p):
                    continue
                resolved = p.resolve()
                if resolved in candidate_set:
                    manifest_by_resolved[resolved] = row
        except PermissionError:
            manifest_by_resolved = {}

    records: list[dict[str, Any]] = []
    for fpath in sorted(candidates):
        resolved = fpath.resolve()
        try:
            st = fpath.lstat()
            if not file_stat.S_ISREG(st.st_mode):
                continue
        except OSError:
            unreadable_count += 1
            continue

        row = manifest_by_resolved.get(resolved)
        if row is not None:
            if row.get("image_readable") is not True or row.get("image_health") != "healthy":
                unreadable_count += 1
                continue
            digest = row.get("sha256")
            if not isinstance(digest, str) or len(digest) != 64:
                try:
                    digest = file_sha256(fpath)
                except OSError:
                    unreadable_count += 1
                    continue
            probe = row
        else:
            try:
                digest = file_sha256(fpath)
            except OSError:
                unreadable_count += 1
                continue
            probe = image_info_for_image(fpath)
            if probe.get("image_readable") is not True or probe.get("image_health") != "healthy":
                unreadable_count += 1
                continue

        mtime_dt = datetime.fromtimestamp(st.st_mtime, tz=local_tz)
        creation_iso, creation_source = _resolve_capture_time(probe, mtime_dt)
        camera_model = _read_camera_model(fpath)
        is_shot = is_folder_screenshot(fpath, camera_model=camera_model)

        lat = probe.get("gps_latitude")
        lon = probe.get("gps_longitude")
        has_loc = isinstance(lat, (int, float)) and not isinstance(lat, bool) and isinstance(lon, (int, float)) and not isinstance(lon, bool)

        records.append({
            "path": resolved,
            "relative_path": resolved.relative_to(root_folder).as_posix(),
            "sha256": digest.lower(),
            "creation_date": creation_iso,
            "creation_date_source": creation_source,
            "modification_date": mtime_dt.isoformat(),
            "is_screenshot": is_shot,
            "has_location": has_loc,
            "latitude": float(lat) if has_loc else None,
            "longitude": float(lon) if has_loc else None,
            "pixel_width": probe.get("width"),
            "pixel_height": probe.get("height"),
        })

    return records, unreadable_count


def verify_folder_batch_hashes(
    batch_dir: Path,
    *,
    batch: Mapping[str, JsonValue] | None = None,
) -> JsonRecord:
    """Re-verify SHA-256 of every source file recorded in a local_folder batch (read-only)."""
    if batch is None:
        loaded, err = photos_triage._load_batch_file(batch_dir)
        if err or loaded is None:
            return {
                "ok": False,
                "code": err or "batch_unreadable",
                "message": "批次文件缺失或损坏，无法核对原文件摘要。",
            }
        batch = loaded

    if photos_triage.batch_source_kind(batch) != photos_triage.SOURCE_KIND_FOLDER:
        return {"ok": True, "code": "ok", "checked": 0}

    checked = 0
    for item in batch.get("items", []):
        if not isinstance(item, Mapping):
            return {"ok": False, "code": "batch_unreadable", "message": "批次条目格式无效。"}
        lid = item.get("localIdentifier")
        if not photos_triage.is_folder_local_id(lid):
            return {"ok": False, "code": "batch_unreadable", "message": "文件夹批次包含非法照片标识。"}
        expected_digest = str(lid)[len(photos_triage.FOLDER_ID_PREFIX):]
        source_paths = item.get("sourcePaths")
        if not isinstance(source_paths, list) or not source_paths or not all(isinstance(p, str) and p.strip() for p in source_paths):
            return {
                "ok": False,
                "code": "source_paths_unreadable",
                "message": "批次缺少原文件来源记录，无法核对原文件摘要。",
            }
        for raw_path in source_paths:
            src = Path(raw_path)
            try:
                if src.is_symlink() or not src.exists() or not src.is_file():
                    return {
                        "ok": False,
                        "code": "source_file_changed",
                        "message": "原文件已移动、删除或变成符号链接，已停止。",
                    }
                actual = file_sha256(src).lower()
            except OSError:
                return {
                    "ok": False,
                    "code": "source_file_changed",
                    "message": "核对原文件摘要时无法读取文件，已停止。",
                }
            if actual != expected_digest:
                return {
                    "ok": False,
                    "code": "source_file_changed",
                    "message": "原文件内容已发生变化，已停止。",
                }
            checked += 1

    return {"ok": True, "code": "ok", "checked": checked}


def scan_photo_folder(
    folder: str | Path,
    *,
    title: str | None = None,
    limit: int = photos_triage.DEFAULT_SCAN_LIMIT,
    exclude_local_ids: Collection[str] | None = None,
    model_opinions: Mapping[str, Mapping[str, JsonValue]] | None = None,
    model_name: str | None = None,
    floor_bytes: int = photos_album_pull.DEFAULT_FLOOR_BYTES,
    media_root: str | Path | None = None,
    free_bytes_fn: Callable[[Path], int | None] = photos_album_pull.disk_free_bytes,
    now_fn: Callable[[], datetime] = photos_triage._now_local,
    batch_id: str | None = None,
) -> JsonRecord:
    """Scan a read-only local Mac folder and produce a photos_triage batch with sourceKind=local_folder."""
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        return {"ok": False, "code": "invalid_argument", "message": "--limit 必须是大于 0 的整数。"}
    if not isinstance(floor_bytes, int) or isinstance(floor_bytes, bool) or floor_bytes < 0:
        return {"ok": False, "code": "invalid_argument", "message": "--floor-bytes 不能为负数。"}

    resolved_folder, folder_err_code, folder_err_msg = _validate_folder_root(folder)
    if folder_err_code or resolved_folder is None:
        return {
            "ok": False,
            "code": folder_err_code or "folder_unreadable",
            "message": folder_err_msg or "无法读取指定的文件夹。",
        }

    resolved_title, title_err = _validate_folder_title(title, fallback_name=resolved_folder.name)
    if title_err or resolved_title is None:
        return {"ok": False, "code": "invalid_argument", "message": title_err or "标题格式无效。"}

    excluded_local_set = {lid for lid in (exclude_local_ids or ()) if isinstance(lid, str) and lid}

    root = local_media_root(media_root)
    vol_identity, vol_err = photos_album_pull.capture_volume_identity(root)
    if vol_err or vol_identity is None:
        return {
            "ok": False,
            "code": "disk_disconnected",
            "message": "素材盘未挂载或已断开连接，已停止扫描且未退回写本机。",
        }

    free_bytes = free_bytes_fn(root)
    if free_bytes is None:
        return {
            "ok": False,
            "code": "space_unreadable",
            "message": "无法读取素材盘可用空间，已停止扫描。",
        }
    if free_bytes < floor_bytes:
        return {
            "ok": False,
            "code": "no_space",
            "available_bytes": free_bytes,
            "floor_bytes": floor_bytes,
            "message": "磁盘可用空间低于底线，已停止扫描。",
        }

    triage_root = photos_triage._triage_root(root)
    try:
        photos_album_pull.verify_volume_identity(root, vol_identity)
        photos_triage._ensure_private_dir(triage_root)
    except OSError as exc:
        if photos_album_pull.is_disk_disconnected_error(exc, root):
            return {"ok": False, "code": "disk_disconnected", "message": "素材盘已断开连接，已停止扫描。"}
        raise

    now_dt = now_fn()
    local_tz = now_dt.tzinfo or timezone.utc
    resolved_batch_id = batch_id or f"triage-{now_dt.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    if not photos_triage._validate_batch_id(resolved_batch_id):
        return {"ok": False, "code": "invalid_argument", "message": "批次编号格式无效。"}

    scan_lock_path = triage_root / ".scan.lock"
    with photos_album_pull.acquire_file_lock(scan_lock_path) as acquired:
        if not acquired:
            return {
                "ok": False,
                "code": "busy",
                "message": "已有另一个照片扫描任务正在运行，请稍后再试。",
            }

        batch_dir = photos_triage._resolve_batch_dir(resolved_batch_id, root)
        if batch_dir is None:
            return {"ok": False, "code": "invalid_argument", "message": "批次路径非法。"}
        if batch_dir.exists():
            return {"ok": False, "code": "batch_exists", "batch_id": resolved_batch_id, "message": "该批次目录已存在。"}

        probed_records, unreadable_count = _probe_folder_photos(resolved_folder, local_tz=local_tz)

        # Deduplicate identical content by sha256 while preserving all local sourcePaths.
        by_sha: dict[str, list[dict[str, Any]]] = {}
        for rec in probed_records:
            by_sha.setdefault(rec["sha256"], []).append(rec)

        duplicate_file_count = sum(max(0, len(group) - 1) for group in by_sha.values())
        deduped_entries: list[dict[str, Any]] = []
        for sha, copies in by_sha.items():
            copies_sorted = sorted(copies, key=lambda r: r["relative_path"])
            rep = next((c for c in copies_sorted if c["creation_date_source"] != "file_mtime"), copies_sorted[0])
            source_paths = sorted(str(c["path"]) for c in copies_sorted)
            lid = f"{photos_triage.FOLDER_ID_PREFIX}{sha}"
            deduped_entries.append({
                "localIdentifier": lid,
                "sha256": sha,
                "rep_path": rep["path"],
                "sourcePaths": source_paths,
                "creationDate": rep["creation_date"],
                "creationDateSource": rep["creation_date_source"],
                "modificationDate": rep["modification_date"],
                "isScreenshot": all(bool(c["is_screenshot"]) for c in copies_sorted),
                "hasLocation": bool(rep["has_location"]),
                "latitude": rep["latitude"],
                "longitude": rep["longitude"],
                "pixelWidth": rep["pixel_width"],
                "pixelHeight": rep["pixel_height"],
            })

        def _entry_sort_key(e: Mapping[str, JsonValue]) -> tuple[datetime, str]:
            dt = photos_triage._parse_datetime(e.get("creationDate"))
            return (dt if dt is not None else datetime.min.replace(tzinfo=timezone.utc), str(e["localIdentifier"]))

        deduped_entries.sort(key=_entry_sort_key)

        already_sent_count = 0
        unseen_entries: list[dict[str, Any]] = []
        for entry in deduped_entries:
            if entry["localIdentifier"] in excluded_local_set:
                already_sent_count += 1
                continue
            unseen_entries.append(entry)

        # BE-11: unreadable files must never be silently treated as an empty folder.
        if not unseen_entries and already_sent_count == 0 and unreadable_count > 0:
            return {
                "ok": False,
                "code": "folder_all_unreadable",
                "sourceKind": photos_triage.SOURCE_KIND_FOLDER,
                "title": resolved_title,
                "total_count": 0,
                "unreadable_count": unreadable_count,
                "already_sent_count": 0,
                "duplicate_file_count": duplicate_file_count,
                "message": f"文件夹里有 {unreadable_count} 个文件读不出来，没有可扫描的照片。",
            }

        truncated = len(unseen_entries) > limit
        page_entries = unseen_entries[:limit]
        deferred_count = max(0, len(unseen_entries) - len(page_entries))

        try:
            photos_album_pull.verify_volume_identity(root, vol_identity)
            photos_triage._ensure_private_dir(batch_dir)
        except OSError as exc:
            if photos_album_pull.is_disk_disconnected_error(exc, root):
                return {"ok": False, "code": "disk_disconnected", "message": "素材盘已断开连接，已停止扫描。"}
            raise

        cleanup_empty_dir = True
        try:
            valid_raw_items: list[dict[str, Any]] = []
            preview_idx = 0
            for entry in page_entries:
                preview_idx += 1
                fname = f"preview_{preview_idx:04d}.jpg"
                dest_preview = batch_dir / fname
                dims = _render_preview_jpeg(entry["rep_path"], dest_preview)
                if dims is None:
                    unreadable_count += 1
                    continue
                orig_w, orig_h, prev_w, prev_h = dims
                valid_raw_items.append({
                    "localIdentifier": entry["localIdentifier"],
                    "sourcePaths": entry["sourcePaths"],
                    "creationDate": entry["creationDate"],
                    "creationDateSource": entry["creationDateSource"],
                    "modificationDate": entry["modificationDate"],
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "isScreenshot": entry["isScreenshot"],
                    "albumsReadable": None,
                    "albums": None,
                    "inExcludedAlbum": False,
                    "hasLocation": entry["hasLocation"],
                    "latitude": entry["latitude"],
                    "longitude": entry["longitude"],
                    "pixelWidth": orig_w,
                    "pixelHeight": orig_h,
                    "previewWidth": prev_w,
                    "previewHeight": prev_h,
                    "durationSec": None,
                    "burstIdentifier": None,
                    "ok": True,
                    "code": "ok",
                    "message": "",
                    "previewFilename": fname,
                })

            if not valid_raw_items and already_sent_count == 0 and unreadable_count > 0:
                return {
                    "ok": False,
                    "code": "folder_all_unreadable",
                    "sourceKind": photos_triage.SOURCE_KIND_FOLDER,
                    "title": resolved_title,
                    "total_count": 0,
                    "unreadable_count": unreadable_count,
                    "already_sent_count": 0,
                    "duplicate_file_count": duplicate_file_count,
                    "message": f"文件夹里有 {unreadable_count} 个文件读不出来，没有可扫描的照片。",
                }

            dated_isos = [
                (photos_triage._parse_datetime(it.get("creationDate")), str(it["creationDate"]))
                for it in valid_raw_items
                if isinstance(it.get("creationDate"), str) and photos_triage._parse_datetime(it.get("creationDate")) is not None
            ]
            dated_isos.sort(key=lambda pair: pair[0])  # type: ignore[arg-type]
            since_iso = dated_isos[0][1] if dated_isos else now_dt.isoformat()
            until_iso = dated_isos[-1][1] if dated_isos else now_dt.isoformat()
            last_creation_date = dated_isos[-1][1] if dated_isos else None

            batch_payload, tier_counts = photos_triage._build_batch_payload(
                batch_id=resolved_batch_id,
                created_at=now_dt.isoformat(),
                since_iso=since_iso,
                until_iso=until_iso,
                limit=limit,
                exclude_albums=(),
                excluded_count=0,
                valid_raw_items=valid_raw_items,
                batch_dir=batch_dir,
                model_opinions=model_opinions,
                model_name=model_name,
                previews_cleaned_at=None,
                truncated=truncated,
                last_creation_date=last_creation_date,
                deferred_trip_id=None,
                next_since=last_creation_date if truncated else None,
                source_kind=photos_triage.SOURCE_KIND_FOLDER,
                batch_title=resolved_title,
                unreadable_count=unreadable_count,
            )

            raw_items_payload = {
                "schema_version": photos_triage.BATCH_SCHEMA_VERSION,
                "batch_id": resolved_batch_id,
                "sourceKind": photos_triage.SOURCE_KIND_FOLDER,
                "title": resolved_title,
                "unreadable_count": unreadable_count,
                "items": valid_raw_items,
            }
            photos_album_pull.write_json_checked(
                batch_dir / "raw-items.json",
                raw_items_payload,
                media_root=root,
                volume_identity=vol_identity,
            )
            os.chmod(batch_dir / "raw-items.json", 0o600)

            photos_album_pull.write_json_checked(
                batch_dir / "batch.json",
                batch_payload,
                media_root=root,
                volume_identity=vol_identity,
            )
            os.chmod(batch_dir / "batch.json", 0o600)
            cleanup_empty_dir = False

            batch_items = batch_payload["items"]
            trips = batch_payload["trips"]
            effective_model_name = batch_payload["model_name"]

            base_msg = (
                "文件夹里没有符合条件的新照片。"
                if not batch_items
                else f"已扫描 {len(batch_items)} 项，分为 {len(trips)} 趟，批次 {resolved_batch_id}。"
            )
            if unreadable_count > 0:
                base_msg = base_msg.rstrip("。") + f"，另有 {unreadable_count} 个文件读不出来。"

            return {
                "ok": True,
                "code": "no_matching_assets" if not batch_items else "ok",
                "sourceKind": photos_triage.SOURCE_KIND_FOLDER,
                "title": resolved_title,
                "batch_id": resolved_batch_id,
                "batch_dir": str(batch_dir),
                "batch_file": str(batch_dir / "batch.json"),
                "model_name": effective_model_name,
                "total_count": len(batch_items),
                "previewed_count": sum(1 for it in batch_items if it["previewOk"]),
                "preview_failed_count": sum(1 for it in batch_items if not it["previewOk"]),
                "excluded_count": 0,
                "already_sent_count": already_sent_count,
                "raw_returned_count": len(page_entries),
                "deferred_count": deferred_count,
                "duplicate_file_count": duplicate_file_count,
                "unreadable_count": unreadable_count,
                "truncated": truncated,
                "last_creation_date": last_creation_date,
                "deferred_trip_id": None,
                "next_since": last_creation_date if truncated else None,
                "trip_count": len(trips),
                "tier_counts": tier_counts,
                "message": base_msg,
            }
        except photos_album_pull.DiskDisconnectedError:
            cleanup_empty_dir = False
            return {
                "ok": False,
                "code": "disk_disconnected",
                "message": "写批次文件时素材盘已断开连接，已停止扫描且未退回写本机。",
            }
        except photos_album_pull.NoSpaceError:
            return {
                "ok": False,
                "code": "no_space",
                "message": "写批次文件时磁盘已满，已停止扫描。",
            }
        finally:
            if cleanup_empty_dir and batch_dir.exists():
                shutil.rmtree(batch_dir, ignore_errors=True)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="只读扫描本机文件夹中的照片并生成判图批次。")
    parser.add_argument("folder", type=Path, help="要扫描的本机文件夹路径")
    parser.add_argument("--title", default=None, help="批次标题（默认使用文件夹名）")
    parser.add_argument("--limit", type=int, default=photos_triage.DEFAULT_SCAN_LIMIT, help="单批最多扫描张数")
    parser.add_argument("--floor-bytes", type=int, default=photos_album_pull.DEFAULT_FLOOR_BYTES, help="磁盘最低保留字节数")
    parser.add_argument("--media-root", type=Path, default=None, help="本机素材根目录")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    result = scan_photo_folder(
        args.folder,
        title=args.title,
        limit=args.limit,
        floor_bytes=args.floor_bytes,
        media_root=args.media_root,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result.get("message") or ("完成。" if result.get("ok") else "失败。"))
    return 0 if result.get("ok") else 1


__all__ = [
    "SUPPORTED_PHOTO_EXTS",
    "is_folder_screenshot",
    "main",
    "scan_photo_folder",
    "verify_folder_batch_hashes",
]


if __name__ == "__main__":
    raise SystemExit(main())

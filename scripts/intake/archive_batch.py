#!/usr/bin/env python3
"""Copy-verify-publish archive batches with checkpoint resume and immutable undo."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import errno
import io
import json
import os
import re
import secrets
import shutil
import subprocess
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

from atomic_write import write_bytes_atomic, write_json_atomic
from intake import asset_library_index, clone_copy, project_usage
from intake.archive_project import verify_target
from intake.batch_note import (
    BATCH_NOTE_FILENAME,
    BATCH_NOTE_MARKDOWN,
    build_batch_note,
    write_batch_note,
)
from media import file_sha256, now_iso, path_inside, safe_slug, stable_json_hash
from runtime_paths import local_media_root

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


class ArchiveBatchError(RuntimeError):
    """Structured domain error with HTTP status, stable code, and safe Chinese text."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _is_disconnect(exc: OSError) -> bool:
    return exc.errno in _DISCONNECT_ERRNOS


def _store_root(app: Any) -> Path:
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        raise ArchiveBatchError(503, "state_unavailable", "暂时无法读取归档记录目录。")
    return Path(state_dir) / "archive-batches"


def _index_path(app: Any) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        raise ArchiveBatchError(503, "index_unavailable", "暂时无法读取素材索引位置。")
    return Path(state_dir) / "asset-library" / asset_library_index.INDEX_NAME


def _receipt_path(app: Any, receipt_id: str) -> Path:
    if not isinstance(receipt_id, str) or not _SAFE_ID_RE.fullmatch(receipt_id):
        raise ArchiveBatchError(422, "invalid_receipt_id", "归档回执编号无效。")
    return _store_root(app) / "receipts" / f"{receipt_id}.json"


def _undo_path(app: Any, receipt_id: str) -> Path:
    if not isinstance(receipt_id, str) or not _SAFE_ID_RE.fullmatch(receipt_id):
        raise ArchiveBatchError(422, "invalid_receipt_id", "归档回执编号无效。")
    return _store_root(app) / "undos" / f"{receipt_id}.json"


def _journal_path(app: Any, batch_id: str) -> Path:
    if not isinstance(batch_id, str) or not _SAFE_ID_RE.fullmatch(batch_id):
        raise ArchiveBatchError(422, "invalid_batch_id", "批次编号无效。")
    return _store_root(app) / "journals" / f"{batch_id}.json"


def _receipt_digest(data: dict[str, Any]) -> str:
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
    app: Any,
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


def _check_space(path: Path, needed_bytes: int, disk_usage_fn: Callable[[Path], Any] | None) -> None:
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
    plan_entries: list[dict[str, Any]],
    batch_id: str,
    batch_note_place: str,
    *,
    roots: tuple[Path, ...] = (),
) -> str:
    """Build ``素材归档/<year>/<date>_<place_or_event>[_<batch_no>]`` avoiding occupied folders."""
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
        folder = f"{day}_{place}" if place else f"{day}_{batch_id[:8]}"
    base_rel = f"{ARCHIVE_ROOT_DIRNAME}/{year}/{folder}"
    if not roots or not any((root / base_rel).exists() for root in roots):
        return base_rel
    for seq in range(2, 1000):
        candidate = f"{base_rel}_{seq:02d}"
        if not any((root / candidate).exists() for root in roots):
            return candidate
    return f"{base_rel}_{batch_id[:8]}"


def _entry_rel_path(entry: dict[str, Any], *, rename: bool) -> str:
    """Compute target path relative to the batch published directory."""
    original = str(entry.get("original") or "").strip()
    planned = str(entry.get("name") or "").strip()
    filename = planned if rename else original
    if not filename or "/" in filename or "\\" in filename or filename in (".", "..") or "\x00" in filename:
        raise ArchiveBatchError(422, "invalid_filename", "归档文件名不合法。")
    raw_dir = str(entry.get("directory") or "").strip("/")
    parts = [p for p in raw_dir.split("/") if p and p not in (".", "..", "~")]
    # Preserve raw360 nested folder segment (year/date_place/<stem>) when present.
    if len(parts) >= 3:
        sub = _safe_rel_part(parts[2], "")
        if sub:
            return f"{sub}/{filename}"
    return filename


def _read_plan_and_scan(plan_id: str, app: Any) -> tuple[dict[str, Any], dict[str, Any]]:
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
    plan: dict[str, Any],
    scan: dict[str, Any],
    batch_revision: int,
    members: list[str] | tuple[str, ...],
    rename: bool,
    local_root: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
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
    if set(members) != set(plan_members):
        raise ArchiveBatchError(409, "member_mismatch", "提交的素材和计划不一致，请重新核对。")

    names_by_id = {str(item["assetId"]): item for item in (plan.get("names") or [])}
    scan_by_id = {str(item["assetId"]): item for item in (scan.get("items") or [])}
    facts_map = plan.get("facts") or {}
    story_map = plan.get("story") or {}
    fit_map = plan.get("fit") or {}

    items: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    used_rel_paths: set[str] = set()

    for asset_id in members:
        plan_entry = names_by_id.get(asset_id)
        scan_row = scan_by_id.get(asset_id)
        if plan_entry is None or scan_row is None:
            raise ArchiveBatchError(409, "member_mismatch", "有素材不在当前扫描或计划里。")
        tier = plan_entry.get("tier") or "可能有用"
        original = str(plan_entry.get("original") or scan_row.get("filename") or "")
        if tier == "建议删":
            skipped.append({
                "asset_id": asset_id,
                "original": original,
                "tier": tier,
                "reason": "建议删，先不归档",
            })
            continue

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

        items.append({
            "asset_id": _safe_asset_id(asset_id),
            "raw_asset_id": asset_id,
            "original": original,
            "archived": Path(rel_in_batch).name,
            "rel_in_batch": rel_in_batch,
            "directory": str(plan_entry.get("directory") or ""),
            "date": str(plan_entry.get("date") or scan_row.get("captured_local") or ""),
            "place": str(plan_entry.get("place") or plan.get("place") or ""),
            "scene": str(plan_entry.get("scene") or plan.get("scene") or ""),
            "source_path": str(source_path),
            "source_kind": source_kind,
            "media_type": str(scan_row.get("media_type") or "file"),
            "sha256": expected_sha,
            "size": int(scan_row["size"]) if isinstance(scan_row.get("size"), int) and scan_row["size"] >= 0 else None,
            "tier": tier,
            "tier_reason": str(plan_entry.get("tierReason") or ""),
            "renamed": bool(rename and not plan_entry.get("directoryOnly")),
            "facts": str(facts_map.get(asset_id) or plan_entry.get("facts") or ""),
            "story": str(story_map.get(asset_id) or plan_entry.get("story") or ""),
            "fit": str(fit_map.get(asset_id) or plan_entry.get("fit") or ""),
            "tags": list(plan_entry.get("tags") or []),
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
    disk_usage_fn: Callable[[Path], Any] | None,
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


def _generate_thumbnail(item: dict[str, Any], source: Path, out_path: Path) -> bool:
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


def _generate_proxy_sample(item: dict[str, Any], source: Path, out_path: Path) -> bool:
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


def _save_journal(path: Path, state: dict[str, Any]) -> None:
    state["updated_at"] = now_iso()
    write_json_atomic(path, state, random_temp=True, fsync=True, cleanup="error", allow_nan=False)


def _save_immutable_receipt(path: Path, receipt: dict[str, Any]) -> None:
    if path.exists():
        existing = _load_immutable_receipt(path)
        if existing["digest"] != receipt["digest"]:
            raise ArchiveBatchError(409, "receipt_conflict", "这份归档回执已存在且内容不同。")
        return
    write_json_atomic(path, receipt, random_temp=True, fsync=True, cleanup="error", allow_nan=False, mode=0o444)


def _load_immutable_receipt(path: Path) -> dict[str, Any]:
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


def _update_index_for_batch(
    app: Any,
    *,
    batch_id: str,
    published_rel: str,
    items: list[dict[str, Any]],
    copied_sizes: dict[str, int],
    thumb_refs: dict[str, str],
    local_copies: dict[str, dict[str, Any]],
    location_id: str | None,
    batch_note_text: str,
    rename: bool,
) -> tuple[int, int, list[dict[str, Any]]]:
    idx_path = _index_path(app)
    with asset_library_index._locked(idx_path):
        try:
            raw = asset_library_index._read(idx_path)
            index = asset_library_index._upgrade(raw)
        except FileNotFoundError:
            index = asset_library_index.empty_index()
        prev_rev = index["revision"]
        changes: list[dict[str, Any]] = []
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
            category = "video" if item["media_type"] == "video" else "photo" if item["media_type"] == "image" else "media"
            note_text = item["note"] or batch_note_text
            annotations = [{"text": note_text, "source": "batch_note"}] if note_text else []
            asset_payload: dict[str, Any] = {
                "asset_id": asset_id,
                "title": item["archived"],
                "category": category,
                "public_status": "internal",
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
                "capturedAt": item["date"],
                "tags": tag_values,
                "uses": [],
                "cuts": [],
                "facts": item["facts"],
                "story": item["story"],
                "fit": item["fit"],
                "annotations": annotations,
                "thumbnails": thumbs,
                "locations": locs,
                "tier": item["tier"],
                "tierBy": "archive_batch",
                "tierReason": item["tier_reason"] or None,
            }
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
    journal: dict[str, Any],
    *,
    app: Any,
    target_root: Path | None = None,
    local_root: Path | None = None,
    best_cap_bytes: int = DEFAULT_LOCAL_BEST_CAP_BYTES,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    _copy_hook: Callable[[str, Path], None] | None = None,
    _publish_hook: Callable[[Path, Path], None] | None = None,
    _disk_usage: Callable[[Path], Any] | None = None,
    _thumb_generator: Callable[[dict[str, Any], Path, Path], bool] | None = None,
) -> dict[str, Any]:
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
    items: list[dict[str, Any]] = journal["items"]
    completed: dict[str, dict[str, Any]] = journal.setdefault("completed", {})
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
        local_copies: dict[str, dict[str, Any]] = journal.setdefault("local_copies", {})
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

    receipt: dict[str, Any] = {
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
    receipt: dict[str, Any],
    *,
    resumed: bool = False,
    skipped_existing: list[str] | None = None,
) -> dict[str, Any]:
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
    app: Any,
    location_id: str | None = None,
    key: str = "",
    ask_id: str | None = None,
    rename: bool = True,
    note: str | None = None,
    place: str | None = None,
    scene: str | None = None,
    target_root: Path | None = None,
    local_root: Path | None = None,
    best_cap_bytes: int = DEFAULT_LOCAL_BEST_CAP_BYTES,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    _copy_hook: Callable[[str, Path], None] | None = None,
    _publish_hook: Callable[[Path, Path], None] | None = None,
    _disk_usage: Callable[[Path], Any] | None = None,
    _thumb_generator: Callable[[dict[str, Any], Path, Path], bool] | None = None,
) -> dict[str, Any]:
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
    )
    batch_id = _make_batch_id(plan_id, batch_revision, list(members), rename)
    journal_file = _journal_path(app, batch_id)
    if journal_file.exists():
        journal = json.loads(journal_file.read_text(encoding="utf-8"))
        return _execute_journal(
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
        "place": batch_place,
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
    return _execute_journal(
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
    app: Any,
    target_root: Path | None = None,
    local_root: Path | None = None,
    best_cap_bytes: int = DEFAULT_LOCAL_BEST_CAP_BYTES,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    _copy_hook: Callable[[str, Path], None] | None = None,
    _publish_hook: Callable[[Path, Path], None] | None = None,
    _disk_usage: Callable[[Path], Any] | None = None,
    _thumb_generator: Callable[[dict[str, Any], Path, Path], bool] | None = None,
) -> dict[str, Any]:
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


def _check_not_in_use(receipt: dict[str, Any], index: dict[str, Any], app: Any) -> None:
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


def _save_undo_state(undo_file: Path, undo_state: dict[str, Any]) -> None:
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
    receipt: dict[str, Any],
    undo_file: Path,
    undo_state: dict[str, Any],
    *,
    verify_hook: Callable[[str, Path], None] | None = None,
) -> None:
    """Confirm every original source file still exists with matching size and SHA-256."""
    verified_sources: dict[str, dict[str, Any]] = undo_state.setdefault("verified_sources", {})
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
    phase: str,
    undo_file: Path,
    undo_state: dict[str, Any],
    error_message: str,
    verify_hook: Callable[[str, Path], None] | None = None,
) -> None:
    verified_archives: dict[str, dict[str, Any]] = undo_state.setdefault("verified_archives", {})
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
    receipt: dict[str, Any],
    undo_file: Path,
    undo_state: dict[str, Any],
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
    app: Any,
    key: str,
    _unlink_hook: Callable[[Path], None] | None = None,
    _verify_hook: Callable[[str, Path], None] | None = None,
) -> dict[str, Any]:
    """Undo a published archive batch using its immutable receipt.

    Verifies every original source file and archived copy before touching the
    index or deleting files. Refuses with ``409 source_gone``,
    ``409 source_offline``, ``409 index_modified``, or ``409 in_use``. Safe to
    resume across interrupted verification or deletion.
    """
    if not isinstance(key, str) or not key.strip():
        raise ArchiveBatchError(422, "invalid_key", "缺少撤回幂等键。")
    receipt = _load_immutable_receipt(_receipt_path(app, receipt_id))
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


def _handle_archive(ctx: Any, op: str, value: dict[str, Any]) -> tuple[int, dict[str, Any]]:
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

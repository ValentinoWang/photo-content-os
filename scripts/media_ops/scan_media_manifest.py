#!/usr/bin/env python3
"""Scan a project folder and write ai-analysis/media-manifest.json."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)
import argparse
import errno
import os
import re
import shutil
import stat as file_stat
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from atomic_write import atomic_write_stream
from runtime_paths import local_media_root

from media import (
    IMAGE_EXTS,
    MEDIA_EXTS,
    METADATA_EXTS,
    VIDEO_EXTS,
    RAW360_SUFFIXES,
    MediaIdentityError,
    media_identity,
    file_sha256,
    image_info_for_image,
    is_hidden_or_analysis,
    lifecycle_for,
    load_manifest,
    manifest_path,
    media_id,
    now_iso,
    project_path,
    relative_posix,
    save_manifest,
    source_type,
    video_info,
)


if __package__ and "." in __package__:
    from ..constants import (
        RAW_REASON_TOKENS,
        LOW_RESOLUTION_TOKENS,
        VAGUE_QUALITY_TOKENS,
    )
else:
    import sys as _sys
    from pathlib import Path as _Path
    _sdir = str(_Path(__file__).resolve().parents[1])
    if _sdir not in _sys.path:
        _sys.path.insert(0, _sdir)
    from constants import (
        RAW_REASON_TOKENS,
        LOW_RESOLUTION_TOKENS,
        VAGUE_QUALITY_TOKENS,
    )



def issue(severity: str, code: str, message: str, action: str) -> JsonRecord:
    return {"severity": severity, "code": code, "message": message, "action": action}


def measured_resolution_flag(width: object, height: object) -> str | None:
    if not isinstance(width, int) or not isinstance(height, int):
        return None
    short_side = min(width, height)
    if short_side < 720:
        return "low_resolution_below_720p"
    if short_side >= 1080:
        return "full_hd_or_better"
    return "hd_720p_or_better"


def assess_decision(item: JsonRecord) -> None:
    text = f"{item['filename']} {item['relative_path']}"
    resolution_flag = measured_resolution_flag(item.get("width"), item.get("height"))
    quality_flags: list[str] = []
    decision_issues: list[dict[str, str]] = []
    decision_notes: list[str] = []

    if resolution_flag:
        quality_flags.append(resolution_flag)
    if "模糊" in text:
        quality_flags.append("filename_says_blur_review")
    if "待截取" in text:
        quality_flags.append("filename_says_trim_needed")

    raw_tokens = [label for token, label in RAW_REASON_TOKENS.items() if token in text]

    if any(token in text for token in LOW_RESOLUTION_TOKENS):
        if resolution_flag is None:
            decision_issues.append(
                issue(
                    "ERROR",
                    "filename_low_resolution_without_probe_evidence",
                    "文件名使用了“低清/低分辨率”，但脚本没有读到可验证的分辨率。",
                    "先用 ffprobe / sips 读取分辨率；无法证明低清时改用“待截取、待防抖、模糊待选”等具体原因。",
                )
            )
        elif resolution_flag != "low_resolution_below_720p":
            decision_issues.append(
                issue(
                    "ERROR",
                    "filename_low_resolution_conflicts_with_metadata",
                    "文件名使用了“低清/低分辨率”，但素材短边达到 720p 或以上。",
                    "删除“低清”判断；如果只是开头/结尾不可用，改成“待截取”。如果画面抖，改成“待防抖”。",
                )
            )

    if any(token in text for token in VAGUE_QUALITY_TOKENS):
        decision_issues.append(
            issue(
                "ERROR",
                "filename_uses_vague_quality_label",
                "文件名使用了“低质/画质差”这类不可复核判断。",
                "改成可复核状态：低分辨率待选（仅短边 < 720p）、模糊待选、待截取、待防抖、待降噪、待修复或待转码。",
            )
        )

    raw_naming_exception = (
        item.get("source_type") in {"DJI", "Insta360", "Live Photo"}
        or bool(item.get("live_photo_status"))
        or any(part in str(item.get("relative_path", "")) for part in ("DJI360_原始全景", "Insta360_原始全景", "LivePhoto半组待补齐"))
    )

    if item["lifecycle"] == "raw_or_pending" and not raw_tokens and not raw_naming_exception:
        decision_issues.append(
            issue(
                "ERROR",
                "raw_pending_without_reason_token",
                "素材放在 raw-pending，但文件名没有写明不可直用原因。",
                "在文件名中加入具体原因，例如：原始、录屏、模糊待选、待截取、待修复、待防抖、待降噪、待转码或待重构。",
            )
        )
    elif item["lifecycle"] == "raw_or_pending" and not raw_tokens and raw_naming_exception:
        decision_notes.append("DJI / Insta360 / Live Photo 原始关联组可保持原名；不可直用原因应写在文件夹名或 readme。")

    if item["lifecycle"] == "primary" and "待截取" in text:
        decision_notes.append("素材保留在 L3 根部，但需要剪辑师截取可用片段。")

    item["quality_flags"] = quality_flags
    item["raw_decision_tokens"] = raw_tokens
    item["decision_issues"] = decision_issues
    item["decision_notes"] = decision_notes


def staging_root() -> Path:
    root = local_media_root()
    folder = root / ".inbox"
    if folder.resolve() != folder:
        raise ValueError("暂存区读不到")
    return folder


def _unpack(package: Path, progress=None) -> list[Path]:
    """Only materialize the bounded pair, never interpret ZIP names as paths."""
    folder = staging_root() / file_sha256(package, progress=progress)
    if folder.resolve() != folder:
        raise ValueError("暂存区读不到")
    with zipfile.ZipFile(package) as archive:
        files = [entry for entry in archive.infolist() if not entry.is_dir()
                 and Path(entry.filename).suffix.lower() in IMAGE_EXTS | {".mov", ".mp4"}]
        if (not 1 <= len(files) <= 2 or sum(f.file_size for f in files) > 512 * 1024**2
                or sum(Path(f.filename).suffix.lower() in IMAGE_EXTS for f in files) != 1
                or any(f.flag_bits & 1 or "\\" in f.filename for f in files)):
            raise ValueError("实况照片包读不到")
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        paths = []
        for entry in files:
            path = folder / Path(entry.filename).name
            if path.is_symlink():
                raise ValueError("暂存区读不到")
            with archive.open(entry) as src, atomic_write_stream(path, binary=True) as dst:
                shutil.copyfileobj(src, dst)
            paths.append(path)
        return paths


def _groups(items: list[JsonRecord]) -> None:
    siblings = defaultdict(list)
    live = defaultdict(list)
    chapters = defaultdict(list)
    packs = defaultdict(list)
    for row in items:
        if row.get("package"):
            packs[row["package"]].append(row)
            continue
        path = Path(row["relative_path"])
        siblings[(path.parent, path.stem.casefold())].append(row)
        # GoPro chapter 01/02/... and GOPRxxxx + GP01xxxx use the same recording number.
        match = re.fullmatch(r"(G[HXPL])(\d{2})(\d{4})|GOPR(\d{4})", path.stem.upper())
        if match and row["extension"] in {".mp4", ".lrv"}:
            prefix, part, number, first = match.groups()
            chapters[(path.parent, prefix or "GP", number or first)].append((int(part or 0), row))
        else:
            split = re.fullmatch(r"((?:DJI|VID|CAM|MOV)_.+?)[_-](?:PART)?(\d{3})", path.stem.upper())
            if split and row["extension"] in {".mp4", ".mov", ".lrv", ".lrf"}:
                chapters[(path.parent, split[1], "")].append((int(split[2]), row))

    for package, rows in packs.items():
        ids = {r["content_identifier"] for r in rows if r.get("content_identifier")}
        if len(ids) > 1:
            raise ValueError("实况照片的配对编号不一致")
        key = next(iter(ids), "pack:" + media_id(package))
        live[key].extend(rows)

    for (parent, stem), rows in siblings.items():
        if any(r["extension"] in RAW360_SUFFIXES for r in rows):
            for row in rows:
                if row["media_type"] == "video":
                    row["group_id"] = "raw:" + media_id(str(parent / stem))
        photos = [r for r in rows if r["media_type"] == "image"]
        motions = [r for r in rows if r["extension"] == ".mov"]
        ids = {r["content_identifier"] for r in photos + motions if r.get("content_identifier")}
        fallback = next(iter(ids)) if len(ids) == 1 else None
        if not ids and photos and motions:
            fallback = media_id(str(parent / stem))
        for row in rows:
            key = row.get("content_identifier") or fallback
            if key and (row in photos or row in motions or row["media_type"] == "metadata"):
                live[key].append(row)

    for key, rows in live.items():
        kinds = {r["media_type"] for r in rows}
        status = ("missing_motion" if "video" not in kinds else "missing_still" if "image" not in kinds
                  else "complete_heic_mov_xmp" if "metadata" in kinds else "heic_mov_missing_xmp")
        for row in rows:
            role = {"image": "still", "video": "motion", "metadata": "metadata"}[row["media_type"]]
            row.update(live_photo_role=role, live_photo_status=status, source_type="Live Photo",
                       live_group_id=key, group_id="live:" + key)
    for (parent, prefix, number), parts in chapters.items():
        if (not any(row.get("live_group_id") for _, row in parts)
                and len({part for part, row in parts if row["extension"] in {".mp4", ".mov"}}) > 1):
            for part, row in parts:
                row.update(group_id="recording:" + media_id(str(parent / (prefix + number))), part=part)


def _restore(items: list[JsonRecord], previous: JsonRecord) -> None:
    prior = previous.get("items", [])
    by_path = {row["relative_path"]: row for row in prior}
    by_hash = defaultdict(list)
    for row in prior:
        if row.get("sha256"):
            by_hash[row["sha256"]].append(row)
    current_paths = {row["relative_path"] for row in items}
    copies = Counter(row["sha256"] for row in items)
    for row in items:
        digest = row["sha256"]
        old = by_path.get(row["relative_path"])
        if not old or old.get("sha256") != digest:
            if not digest or not by_hash[digest]:
                continue
            if len(by_hash[digest]) != 1 or copies[digest] > 1:
                if any(p["relative_path"] not in current_paths for p in by_hash[digest]):
                    raise MediaIdentityError(409, "identity_ambiguous", "有多份相同的原片，无法认出是哪一份。")
                continue
            old = by_hash[digest][0]
        for key in ("assetId", "note", "place", "annotations"):
            if key in old:
                row[key] = old[key]
        if old.get("timeSource") == "manual":
            for key in ("captured_at", "captured_local", "timeSource"):
                row[key] = old.get(key)


class ScanStopped(Exception):
    """A chunk boundary was reached after cancellation."""


def _read_member(project, rel, path, source, signature, package, progress):
    ext = path.suffix.lower()
    stat = path.stat()
    identity = media_identity(path, source, progress=progress) if progress else media_identity(path, source)
    lifecycle = lifecycle_for(project / rel, project)
    if ext in VIDEO_EXTS:
        media_type = "video"
    elif ext in IMAGE_EXTS:
        media_type = "image"
    elif ext in METADATA_EXTS:
        media_type = "metadata"
    else:
        raise AssertionError(f"unexpected media extension: {path}")

    item: dict[str, object] = {
        "media_id": media_id(rel),
        "filename": path.name,
        "stem": path.stem,
        "relative_path": rel,
        "absolute_path": str(path),
        "extension": ext,
        "size_mb": round(stat.st_size / 1024 / 1024, 3),
        "media_type": media_type,
        "lifecycle": lifecycle,
        "analysis_eligible": lifecycle == "primary" and media_type in {"video", "image"},
        "source_type": source_type(path.name, rel),
        "live_photo_status": None,
        "live_photo_role": None,
        "duration_sec": None,
        "width": None,
        "height": None,
        "has_audio": None,
        "location_raw": None,
        "gps_latitude": None,
        "gps_longitude": None,
        "gps_altitude": None,
        "gps_horizontal_accuracy": None,
        **identity,
        "file_signature": signature,
        "image_readable": None,
        "image_health": "not_applicable",
        "image_health_reason": None,
        "exif_location": None,
    }

    if package:
        item["package"] = package
    if media_type == "video":
        item.update(video_info(path))
    elif media_type == "image":
        item.update(image_info_for_image(path))
        if isinstance(item.get("exif_location"), dict):
            location = item["exif_location"]
            item["gps_latitude"] = location["latitude"]
            item["gps_longitude"] = location["longitude"]
            item["gps_altitude"] = location["altitude"]
            item["gps_horizontal_accuracy"] = location["horizontal_accuracy"]

    if item["image_health"] == "unreadable" or (media_type == "video" and not item.get("video_codec")):
        path.stat()
    return item


def _reuse(rows, signature, path):
    restored = []
    for row in rows:
        if row.get("file_signature", [])[:3] != signature[:3] or row.get("image_health") == "unreadable":
            return []
        if row.get("package"):
            member = Path(row["absolute_path"])
            if not member.resolve().is_relative_to(staging_root()) or not member.is_file():
                return []
        else:
            member = path
        item = {k: v for k, v in row.items() if k not in {"group_id", "live_group_id", "part"}}
        item.update(live_photo_status=None, live_photo_role=None, absolute_path=str(member),
                    source_type=source_type(member.name, row["relative_path"]))
        restored.append(item)
    return restored


def _read_source(project, path, rel, source, signature, observer):
    progress = observer.progress if observer else None
    if path.suffix.lower() == ".livp":
        # The signature and progress unit belong to the package on the card, not its derivatives.
        return [_read_member(project, rel + "/" + member.name, member, source, signature, rel, None)
                for member in _unpack(path, progress)]
    return [_read_member(project, rel, path, source, signature, None, progress)]


def scan_folder(folder: Path, *, previous: JsonRecord | None = None, source: str | None = None, observer=None) -> JsonRecord:
    """Scan a resolved directory. Only LIVP derivatives may be written, under local staging."""
    project = project_path(str(folder))
    inbox = source is not None
    source = source or media_id(str(project))
    candidates = []
    problems = []
    placeholders = 0

    def failed(exc):
        if isinstance(exc, PermissionError):
            raise exc
        if exc.errno not in {errno.EIO, errno.ENOENT, errno.ENODEV, errno.ENXIO, errno.ESTALE, errno.ENOTCONN}:
            raise exc
        problems.append("disconnected")

    for directory, dirs, files in os.walk(project, onerror=failed):
        if observer and observer.cancelled():
            break
        base = Path(directory)
        dirs[:] = [d for d in dirs if not is_hidden_or_analysis(base/d, project) and not (base/d).is_symlink()]
        for name in files:
            if observer and observer.cancelled():
                break
            path = base/name
            if name.lower().endswith(".icloud") and Path(name[:-7]).suffix.lower() in MEDIA_EXTS | {".livp"}:
                placeholders += 1
            elif not is_hidden_or_analysis(path, project) and path.suffix.lower() in MEDIA_EXTS | {".livp"}:
                candidates.append(path)
    items = []
    resume = defaultdict(list)
    if previous and (inbox or previous.get("disconnected")):
        for row in previous["items"]:
            resume[row.get("package") or row["relative_path"]].append(row)
    if observer:
        resume.update(observer.checkpoints())
        observer.begin(len(candidates))
    for path in sorted(candidates):
        if observer and observer.cancelled():
            break
        rel = relative_posix(path, project)
        try:
            stat = path.lstat()
            if not file_stat.S_ISREG(stat.st_mode):
                if observer:
                    observer.total -= 1
                continue
            if getattr(stat, "st_flags", 0) & getattr(file_stat, "SF_DATALESS", 0x40000000):
                placeholders += 1
                if observer:
                    observer.total -= 1
                continue
            signature = [stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]
            cached = _reuse(resume.get(rel, []), signature, path)
            if observer:
                observer.size = stat.st_size
            rows = cached or _read_source(project, path, rel, source, signature, observer)
            if observer and not cached:
                after = path.lstat()
                if [after.st_ino, after.st_size, after.st_mtime_ns] != signature[:3]:
                    raise MediaIdentityError(409, "source_changed", "读取时文件有变化，请再试一次。")
        except ScanStopped:
            break
        except MediaIdentityError as exc:
            if not isinstance(exc.__cause__, OSError):
                raise
            failed(exc.__cause__)
            continue
        except OSError as exc:
            failed(exc)
            continue
        if observer:
            observer.complete(rel, rows, bool(cached))
        items.extend(rows)

    _restore(items, previous or {})
    _groups(items)
    for item in items:
        assess_decision(item)
    return {
        "placeholders": placeholders,
        "disconnected": len(problems),
        "project_dir": str(project),
        "generated_at": now_iso(),
        "manifest_version": 2,
        "notes": "analysis_eligible=false means the file is tracked but skipped by default to avoid duplicate analysis.",
        "items": items,
    }


def scan_project(project_dir: str) -> JsonRecord:
    project = project_path(project_dir)
    try:
        previous = load_manifest(project)
    except FileNotFoundError:
        previous = {}
    manifest = scan_folder(project, previous=previous)
    if manifest["disconnected"]:
        raise OSError("盘没插，原来的清单没有改")
    save_manifest(project, manifest)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="扫描项目素材并生成 media-manifest.json")
    parser.add_argument("project_dir", help="项目文件夹路径")
    args = parser.parse_args()

    manifest = scan_project(args.project_dir)
    project = Path(manifest["project_dir"])
    total = len(manifest["items"])
    eligible = sum(1 for item in manifest["items"] if item.get("analysis_eligible"))
    print(f"扫描完成：{manifest_path(project)}")
    print(f"共发现媒体/元数据：{total} 个；默认进入 AI 分析：{eligible} 个")


if __name__ == "__main__":
    main()

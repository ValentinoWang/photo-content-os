#!/usr/bin/env python3
"""Unit tests for scripts/intake/photos_folder.py (Unit B: local Mac folder photo intake)."""
from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = REPO_ROOT / "scripts"
for _p in (str(REPO_ROOT), str(SCRIPTS_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from intake import photos_folder, photos_triage
from media import file_sha256
from media_ops import scan_media_manifest

GIB = 1024**3


def _make_photo_image(seed: int = 1, size: tuple[int, int] = (960, 720)) -> Image.Image:
    img = Image.new("RGB", size, (35 + (seed * 23) % 180, 75 + (seed * 37) % 140, 120 + (seed * 41) % 110))
    draw = ImageDraw.Draw(img)
    for x in range(0, size[0], 64):
        draw.line([(x, 0), (x, size[1])], fill=(240, 240, 240), width=2)
    draw.rectangle([40 + seed * 7 % 120, 60, 260, 220], fill=(20, 40, 60))
    return img


def _save_jpeg(
    path: Path,
    seed: int = 1,
    *,
    exif_date: str | None = None,
    camera_model: str | None = None,
    size: tuple[int, int] = (960, 720),
) -> bytes:
    img = _make_photo_image(seed, size=size)
    exif = img.getexif()
    if camera_model is not None:
        exif[272] = camera_model
    if exif_date is not None:
        exif[36867] = exif_date
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90, exif=exif.tobytes() if len(exif) else b"")
    raw = buf.getvalue()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return raw


def _save_png(
    path: Path,
    seed: int = 1,
    *,
    camera_model: str | None = None,
    exif_date: str | None = None,
    size: tuple[int, int] = (960, 720),
) -> bytes:
    img = _make_photo_image(seed, size=size)
    exif = img.getexif()
    if camera_model is not None:
        exif[272] = camera_model
    if exif_date is not None:
        exif[36867] = exif_date
    buf = io.BytesIO()
    if len(exif):
        img.save(buf, format="PNG", exif=exif.tobytes())
    else:
        img.save(buf, format="PNG")
    raw = buf.getvalue()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return raw


def _fixed_now() -> datetime:
    return datetime(2026, 12, 30, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))


def test_scan_folder_extensions_recursive_skips_hidden_symlink_photoslibrary_video_and_counts_unreadable(
    tmp_path: Path,
) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    folder = tmp_path / "trip_album"
    folder.mkdir()

    # Supported photos across root & nested subfolder.
    p_jpg = folder / "IMG_001.jpg"
    p_jpeg = folder / "sub" / "IMG_002.JPEG"
    p_png_cam = folder / "sub" / "camera_shot.png"
    _save_jpeg(p_jpg, 1, exif_date="2026:12:20 09:00:00", camera_model="iPhone 15 Pro")
    _save_jpeg(p_jpeg, 2, camera_model="Sony A7M4")
    _save_png(p_png_cam, 3, camera_model="iPhone 15 Pro")

    # Optional HEIC support when pillow_heif is installed.
    has_heif = False
    p_heic = folder / "sub" / "IMG_003.heic"
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
        _make_photo_image(4).save(p_heic, format="HEIF")
        has_heif = True
    except Exception:
        has_heif = False

    # Hidden file & hidden dir -> skipped.
    _save_jpeg(folder / ".hidden.jpg", 10)
    _save_jpeg(folder / ".secret_dir" / "inside.jpg", 11)

    # Video -> skipped in this unit.
    (folder / "clip.mp4").write_bytes(b"not-a-photo-video-placeholder")

    # .photoslibrary package -> never entered.
    _save_jpeg(folder / "MyPhotos.photoslibrary" / "originals" / "trap.jpg", 12)

    # Symlink file & symlink dir -> never followed.
    outside = tmp_path / "outside"
    outside.mkdir()
    ext_photo = outside / "outside.jpg"
    _save_jpeg(ext_photo, 13)
    os.symlink(ext_photo, folder / "link_photo.jpg")
    os.symlink(outside, folder / "link_dir")

    # Unreadable/corrupt photo -> counted, not silently treated as absent.
    corrupt_jpg = folder / "corrupt_broken.jpg"
    corrupt_jpg.write_bytes(b"definitely-not-a-jpeg-image")

    # Snapshot originals before scan to guarantee read-only behavior.
    watched = [p_jpg, p_jpeg, p_png_cam] + ([p_heic] if has_heif else [])
    before_stats = {p: (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns) for p in watched}

    res = photos_folder.scan_photo_folder(
        folder,
        media_root=media_root,
        free_bytes_fn=lambda _: 50 * GIB,
        now_fn=_fixed_now,
        batch_id="folder-scan-01",
    )
    assert res["ok"] is True, res
    assert res["sourceKind"] == photos_triage.SOURCE_KIND_FOLDER
    assert res["title"] == "trip_album"
    expected_count = 4 if has_heif else 3
    assert res["total_count"] == expected_count
    assert res["unreadable_count"] == 1
    assert res["trip_count"] == 1
    assert str(folder) not in json.dumps(res, ensure_ascii=False)
    assert "另有 1 个文件读不出来" in res["message"]

    batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
    assert batch["sourceKind"] == photos_triage.SOURCE_KIND_FOLDER
    assert batch["title"] == "trip_album"
    assert batch["unreadable_count"] == 1
    assert len(batch["trips"]) == 1
    assert len(batch["items"]) == expected_count

    expected_lids = {f"folder:sha256:{file_sha256(p)}" for p in watched}
    actual_lids = {it["localIdentifier"] for it in batch["items"]}
    assert actual_lids == expected_lids
    for it in batch["items"]:
        assert it["albumsReadable"] is None
        assert it["albums"] is None
        assert it["modelAllowed"] is True
        assert it["isScreenshot"] is False
        assert it["previewOk"] is True
        assert isinstance(it["sourcePaths"], list) and len(it["sourcePaths"]) == 1

    # Originals strictly read-only.
    for p, snap in before_stats.items():
        assert (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns) == snap


def test_all_unreadable_folder_fails_loudly_not_empty_be11(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    folder = tmp_path / "broken_only"
    folder.mkdir()
    (folder / "bad1.jpg").write_bytes(b"corrupt-1")
    (folder / "bad2.png").write_bytes(b"corrupt-2")

    res = photos_folder.scan_photo_folder(
        folder,
        media_root=media_root,
        free_bytes_fn=lambda _: 50 * GIB,
        now_fn=_fixed_now,
    )
    assert res["ok"] is False
    assert res["code"] == "folder_all_unreadable"
    assert res["unreadable_count"] == 2
    assert str(folder) not in json.dumps(res, ensure_ascii=False)


def test_identical_content_dedup_keeps_all_source_paths_and_reuses_scan_folder(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    folder = tmp_path / "dup_folder"
    folder.mkdir()

    raw_a = _save_jpeg(folder / "copy_a.jpg", 7, exif_date="2026:12:21 10:00:00")
    copy_b = folder / "nested" / "copy_b.jpg"
    copy_b.parent.mkdir(parents=True, exist_ok=True)
    copy_b.write_bytes(raw_a)
    _save_jpeg(folder / "unique.jpg", 8, exif_date="2026:12:22 10:00:00")

    expected_sha = hashlib.sha256(raw_a).hexdigest()
    scan_calls = {"n": 0}
    real_scan_folder = scan_media_manifest.scan_folder

    def _spy_scan(*args: Any, **kwargs: Any) -> dict[str, Any]:
        scan_calls["n"] += 1
        return real_scan_folder(*args, **kwargs)

    with patch.object(scan_media_manifest, "scan_folder", side_effect=_spy_scan):
        res = photos_folder.scan_photo_folder(
            folder,
            title="周末徒步",
            media_root=media_root,
            free_bytes_fn=lambda _: 50 * GIB,
            now_fn=_fixed_now,
            batch_id="folder-dedup-01",
        )

    assert res["ok"] is True, res
    assert scan_calls["n"] == 1
    assert res["total_count"] == 2
    assert res["duplicate_file_count"] == 1
    assert res["title"] == "周末徒步"
    # Paths never leak in scan return dict or message.
    res_blob = json.dumps(res, ensure_ascii=False)
    assert "copy_a.jpg" not in res_blob
    assert "copy_b.jpg" not in res_blob
    assert str(folder) not in res_blob

    batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
    by_lid = {it["localIdentifier"]: it for it in batch["items"]}
    dup_item = by_lid[f"folder:sha256:{expected_sha}"]
    assert dup_item["sourcePaths"] == sorted([str((folder / "copy_a.jpg").resolve()), str(copy_b.resolve())])


def test_corrupt_png_is_treated_as_screenshot(tmp_path: Path) -> None:
    path = tmp_path / "broken.png"
    path.write_bytes(b"corrupt png")
    assert photos_folder.is_folder_screenshot(path) is True


def test_screenshot_detection_keywords_and_png_without_camera_model(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    folder = tmp_path / "shots"
    folder.mkdir()

    _save_jpeg(folder / "normal_photo.jpg", 1, camera_model="iPhone 15")
    _save_png(folder / "camera_png.png", 2, camera_model="Canon R5")
    _save_jpeg(folder / "截屏2026.jpg", 3, camera_model="iPhone 15")
    _save_jpeg(folder / "微信截图_01.jpg", 4)
    _save_jpeg(folder / "Screenshot_2026.jpg", 5)
    _save_jpeg(folder / "Screen Shot 2026-12-20.jpg", 6)
    _save_png(folder / "plain_no_camera.png", 7)  # PNG without camera model -> screenshot!

    res = photos_folder.scan_photo_folder(
        folder,
        media_root=media_root,
        free_bytes_fn=lambda _: 50 * GIB,
        now_fn=_fixed_now,
        batch_id="folder-shots-01",
    )
    assert res["ok"] is True, res
    batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
    by_name = {Path(it["sourcePaths"][0]).name: it for it in batch["items"]}

    for normal_name in ("normal_photo.jpg", "camera_png.png"):
        assert by_name[normal_name]["isScreenshot"] is False
        assert by_name[normal_name]["modelAllowed"] is True
        assert by_name[normal_name]["tripId"] is not None

    for shot_name in ("截屏2026.jpg", "微信截图_01.jpg", "Screenshot_2026.jpg", "Screen Shot 2026-12-20.jpg", "plain_no_camera.png"):
        assert by_name[shot_name]["isScreenshot"] is True, shot_name
        assert by_name[shot_name]["modelAllowed"] is False, shot_name
        assert by_name[shot_name]["tripId"] is None, shot_name

    # All non-screenshots belong to ONE single trip.
    assert len(batch["trips"]) == 1
    assert len(batch["trips"][0]["asset_ids"]) == 2


def test_capture_time_exif_vs_mtime_and_verify_folder_batch_hashes(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    folder = tmp_path / "times"
    folder.mkdir()

    p_exif = folder / "with_exif.jpg"
    p_mtime = folder / "no_exif.jpg"
    _save_jpeg(p_exif, 11, exif_date="2026:11:15 08:30:00")
    _save_jpeg(p_mtime, 12)
    fixed_ts = datetime(2026, 12, 1, 14, 20, 0, tzinfo=timezone.utc).timestamp()
    os.utime(p_mtime, (fixed_ts, fixed_ts))

    res = photos_folder.scan_photo_folder(
        folder,
        media_root=media_root,
        free_bytes_fn=lambda _: 50 * GIB,
        now_fn=_fixed_now,
        batch_id="folder-time-01",
    )
    assert res["ok"] is True, res
    batch_dir = Path(res["batch_dir"])
    batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
    by_name = {Path(it["sourcePaths"][0]).name: it for it in batch["items"]}

    assert by_name["with_exif.jpg"]["creationDate"].startswith("2026-11-15T08:30:00")
    assert by_name["with_exif.jpg"]["creationDateSource"] in {"exif", "exif_local"}
    assert by_name["no_exif.jpg"]["creationDateSource"] == "file_mtime"
    assert by_name["no_exif.jpg"]["creationDate"] == by_name["no_exif.jpg"]["modificationDate"]
    # Even across two different months, folder batch stays ONE trip.
    assert len(batch["trips"]) == 1

    # Hash check passes before mutation.
    ok_check = photos_folder.verify_folder_batch_hashes(batch_dir)
    assert ok_check["ok"] is True and ok_check["checked"] == 2

    # Mutate original file -> hash check fails without leaking path.
    p_mtime.write_bytes(p_mtime.read_bytes() + b"\x00")
    bad_check = photos_folder.verify_folder_batch_hashes(batch_dir)
    assert bad_check["ok"] is False
    assert bad_check["code"] == "source_file_changed"
    assert str(p_mtime) not in json.dumps(bad_check, ensure_ascii=False)


def test_rejects_symlink_and_photoslibrary_roots_and_paginates_by_limit(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    real_dir = tmp_path / "real_photos"
    real_dir.mkdir()
    for i in range(5):
        _save_jpeg(real_dir / f"p_{i:02d}.jpg", 20 + i, exif_date=f"2026:12:2{i} 10:00:00")

    link_root = tmp_path / "link_photos"
    os.symlink(real_dir, link_root)
    r_link = photos_folder.scan_photo_folder(link_root, media_root=media_root, free_bytes_fn=lambda _: 50 * GIB, now_fn=_fixed_now)
    assert r_link["ok"] is False and r_link["code"] == "symlink_not_allowed"

    lib_root = tmp_path / "System.photoslibrary"
    lib_root.mkdir()
    r_lib = photos_folder.scan_photo_folder(lib_root, media_root=media_root, free_bytes_fn=lambda _: 50 * GIB, now_fn=_fixed_now)
    assert r_lib["ok"] is False and r_lib["code"] == "photos_library_not_allowed"

    r_missing = photos_folder.scan_photo_folder(tmp_path / "nope", media_root=media_root, free_bytes_fn=lambda _: 50 * GIB, now_fn=_fixed_now)
    assert r_missing["ok"] is False and r_missing["code"] == "folder_not_found"

    # Paginate 5 photos with limit=2 -> 2 + 2 + 1.
    seen: set[str] = set()
    page_counts: list[tuple[int, bool, int]] = []
    for idx in range(3):
        r = photos_folder.scan_photo_folder(
            real_dir,
            limit=2,
            exclude_local_ids=seen,
            media_root=media_root,
            free_bytes_fn=lambda _: 50 * GIB,
            now_fn=_fixed_now,
            batch_id=f"folder-page-{idx}",
        )
        assert r["ok"] is True, r
        doc = json.loads(Path(r["batch_file"]).read_text(encoding="utf-8"))
        lids = {it["localIdentifier"] for it in doc["items"]}
        assert lids.isdisjoint(seen)
        seen.update(lids)
        page_counts.append((r["total_count"], r["truncated"], r["deferred_count"]))

    assert page_counts == [(2, True, 3), (2, True, 1), (1, False, 0)]
    assert len(seen) == 5

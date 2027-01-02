from __future__ import annotations

import base64
import fcntl
import hashlib
import io
import json
import os
import random
import re
import stat
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from PIL import Image, ImageCms, ImageDraw
from PIL.TiffImagePlugin import IFDRational

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from intake import footage_tiers
from intake import photos_triage as triage_mod

HEX32_RE = re.compile(r"^[0-9a-f]{32}$")
EXPECTED_BATCH_KEYS = frozenset({"batchId", "title", "shotFrom", "shotTo", "itemCount", "items", "sourceKind"})
EXPECTED_ITEM_KEYS = frozenset({
    "itemId",
    "ordinal",
    "kind",
    "tier",
    "group",
    "groupKey",
    "keepItemId",
    "reasonText",
    "judge",
    "thumbJpeg",
    "largeJpeg",
    "unsure",
})
FORBIDDEN_JPEG_MARKERS = frozenset({0xE1, 0xE2, 0xED, 0xFE})  # APP1(EXIF/XMP), APP2(ICC), APP13(IPTC), COM


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _make_jpeg_with_metadata(
    seed: int = 0,
    size: tuple[int, int] = (1600, 1200),
    *,
    orientation: int = 1,
    noisy: bool = False,
) -> bytes:
    w, h = size
    if noisy:
        rng = random.Random(seed + 1337)
        img = Image.frombytes("RGB", (w, h), rng.randbytes(w * h * 3))
    else:
        img = Image.new("RGB", (w, h), color=(30 + (seed * 41) % 180, 60 + (seed * 29) % 150, 90))
        draw = ImageDraw.Draw(img)
        step = max(16, w // 12)
        for x in range(10, w - 10, step):
            col = (240, 220, 40) if ((x // step + seed) % 2 == 0) else (20, 50, 210)
            draw.rectangle([x, 20, x + step // 2, h - 20], fill=col)

    exif = Image.Exif()
    exif[271] = "Apple"  # Make
    exif[272] = "iPhone 17 Pro SecretDevice"  # Model
    exif[274] = orientation  # Orientation
    exif[305] = "Photos 9.9 SecretSoftware"  # Software
    exif[34853] = {  # GPSInfo IFD
        1: "N",
        2: (IFDRational(39, 1), IFDRational(54, 1), IFDRational(12, 1)),
        3: "E",
        4: (IFDRational(116, 1), IFDRational(23, 1), IFDRational(45, 1)),
    }

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92, exif=exif.tobytes())
    raw_jpeg = buf.getvalue()
    # Inject a COM segment with a sensitive comment to prove stripping removes COM too.
    comment_payload = b"SecretCommentGPS39.9042DeviceSerial9988"
    com_seg = b"\xFF\xFE" + struct.pack(">H", len(comment_payload) + 2) + comment_payload
    assert raw_jpeg.startswith(b"\xFF\xD8")
    return raw_jpeg[:2] + com_seg + raw_jpeg[2:]


def _scan_jpeg_markers(raw: bytes) -> tuple[list[int], tuple[int, int] | None]:
    assert raw.startswith(b"\xFF\xD8") and raw.endswith(b"\xFF\xD9")
    markers: list[int] = []
    dims: tuple[int, int] | None = None
    idx = 2
    end = len(raw) - 2
    while idx < end:
        assert raw[idx] == 0xFF
        while idx < end and raw[idx] == 0xFF:
            idx += 1
        marker = raw[idx]
        idx += 1
        markers.append(marker)
        if marker == 0xDA:
            break
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        seg_len = struct.unpack(">H", raw[idx:idx + 2])[0]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3):
            h, w = struct.unpack(">HH", raw[idx + 3:idx + 7])
            dims = (w, h)
        idx += seg_len
    return markers, dims


def _write_synthetic_batch(
    media_root: Path,
    batch_id: str,
    *,
    items: list[dict[str, Any]],
    trips: list[dict[str, Any]],
    exclude_albums: list[str] | None = None,
    model_name: str = "local",
    previews: dict[str, bytes] | None = None,
    since: str = "2026-12-28T00:00:00+00:00",
    until: str = "2026-12-28T23:59:59+00:00",
) -> Path:
    batch_dir = media_root / ".desk-state" / "photos-triage" / batch_id
    batch_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if previews:
        for fname, data in previews.items():
            (batch_dir / fname).write_bytes(data)
    payload = {
        "schema_version": triage_mod.BATCH_SCHEMA_VERSION,
        "batch_id": batch_id,
        "created_at": "2026-12-28T20:00:00+08:00",
        "since": since,
        "until": until,
        "limit": 200,
        "exclude_albums": list(exclude_albums or []),
        "excluded_count": 0,
        "model_name": model_name,
        "previews_cleaned_at": None,
        "trips": trips,
        "items": items,
    }
    (batch_dir / "batch.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return batch_dir


def _make_batch_item(
    local_id: str,
    *,
    trip_id: str = "trip-20261228-01",
    creation_date: str | None = "2026-12-28T09:00:00+08:00",
    modification_date: str | None = "2026-12-28T09:05:00+08:00",
    media_type: str = "image",
    is_live: bool = False,
    is_screenshot: bool = False,
    albums_readable: bool = True,
    albums: list[str] | None = None,
    in_excluded_album: bool = False,
    model_allowed: bool | None = None,
    preview_ok: bool = True,
    preview_filename: str | None = "preview_0001.jpg",
    suggested_tier: str = footage_tiers.TIER_MAYBE,
    reason_code: str = "",
    reason_label: str = "",
    detail: str = "",
    keep_asset_id: str | None = None,
    dup_advisory: bool = False,
) -> dict[str, Any]:
    resolved_albums = ["旅行记录"] if (albums is None and albums_readable) else albums
    if model_allowed is None:
        model_allowed = (not is_screenshot) and albums_readable and (not in_excluded_album)
    row: dict[str, Any] = {
        "localIdentifier": local_id,
        "creationDate": creation_date,
        "modificationDate": modification_date,
        "mediaType": media_type,
        "isLivePhoto": is_live,
        "isScreenshot": is_screenshot,
        "albumsReadable": albums_readable,
        "albums": resolved_albums,
        "modelAllowed": model_allowed,
        "hasLocation": True,
        "latitude": 39.9042,
        "longitude": 116.4074,
        "pixelWidth": 4032,
        "pixelHeight": 3024,
        "previewWidth": 1600,
        "previewHeight": 1200,
        "judgedImageWidth": 1600,
        "judgedImageHeight": 1200,
        "judgedImageLongEdge": 1600,
        "durationSec": 12.5 if media_type == "video" else None,
        "burstIdentifier": None,
        "previewOk": preview_ok,
        "previewCode": "ok" if preview_ok else "preview_failed",
        "previewMessage": "" if preview_ok else "failed to fetch preview from /Users/secret/Library",
        "previewFilename": preview_filename,
        "tripId": trip_id,
        "suggestedTier": suggested_tier,
        "reasonCode": reason_code,
        "reasonLabel": reason_label,
        "detail": detail,
        "keepAssetId": keep_asset_id,
        "duplicateAdvisory": dup_advisory,
    }
    if in_excluded_album:
        row["inExcludedAlbum"] = True
    return row


class TestPhonePack(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test-phone-pack-")
        self.media_root = Path(self._tmp.name) / "media-root"
        self.media_root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _import_mod(self):
        from intake import phone_pack

        return phone_pack

    def test_synthetic_photo_live_video_screenshot_dup_stability_and_metadata_strip(self) -> None:
        phone_pack = self._import_mod()

        id_keeper = "ASSET-KEEP-001/L0/001"
        id_dup = "ASSET-DUP-002/L0/001"
        id_blur = "ASSET-BLUR-003/L0/001"
        id_dark = "ASSET-DARK-004/L0/001"
        id_video = "ASSET-VID-005/L0/001"
        id_shot = "ASSET-SHOT-006/L0/001"

        items = [
            _make_batch_item(
                id_keeper,
                trip_id="trip-20261228-01",
                creation_date="2026-12-28T08:10:00+08:00",
                modification_date="2026-12-28T08:12:00+08:00",
                is_live=True,
                preview_filename="preview_0001.jpg",
                suggested_tier=footage_tiers.TIER_MAYBE,
                detail="重复组优先保留实况照片。",
            ),
            _make_batch_item(
                id_dup,
                trip_id="trip-20261228-01",
                creation_date="2026-12-28T08:10:02+08:00",
                modification_date=None,
                preview_filename="preview_0002.jpg",
                suggested_tier=footage_tiers.TIER_CUT,
                reason_code="duplicate",
                reason_label="重复",
                detail=f"基于小图判出的疑似重复（仅供参考），建议保留 {id_keeper}。",
                keep_asset_id=id_keeper,
                dup_advisory=True,
            ),
            _make_batch_item(
                id_blur,
                trip_id="trip-20261228-01",
                creation_date="2026-12-28T09:00:00+08:00",
                preview_filename="preview_0003.jpg",
                suggested_tier=footage_tiers.TIER_CUT,
                reason_code="blur",
                reason_label="糊了",
                detail=f"模糊，原路径 /Users/secret/Photos/{id_blur}",
            ),
            _make_batch_item(
                id_dark,
                trip_id="trip-20261228-01",
                creation_date="2026-12-28T10:00:00+08:00",
                preview_filename="preview_0004.jpg",
                suggested_tier=footage_tiers.TIER_CUT,
                reason_code="dark",
                reason_label="全黑",
                detail="全黑，含敏感词 /Volumes/MyDisk/DCIM",
            ),
            _make_batch_item(
                id_video,
                trip_id="trip-20261228-01",
                creation_date="2026-12-28T11:30:00+08:00",
                media_type="video",
                preview_filename="preview_0005.jpg",
                suggested_tier=footage_tiers.TIER_MAYBE,
                detail=triage_mod.VIDEO_COVER_ONLY_DETAIL,
            ),
            _make_batch_item(
                id_shot,
                trip_id="group-screenshots",
                creation_date="2026-12-28T12:00:00+08:00",
                is_screenshot=True,
                preview_filename="preview_0006.jpg",
                suggested_tier=footage_tiers.TIER_MAYBE,
                detail="截屏单独归组，默认可能有用。",
            ),
        ]
        trips = [
            {
                "trip_id": "trip-20261228-01",
                "kind": "trip",
                "captured_at_start": "2026-12-28T08:10:00+08:00",
                "captured_at_end": "2026-12-28T11:30:00+08:00",
                "asset_ids": [id_keeper, id_dup, id_blur, id_dark, id_video],
            },
            {
                "trip_id": "group-screenshots",
                "kind": "screenshots",
                "captured_at_start": "2026-12-28T12:00:00+08:00",
                "captured_at_end": "2026-12-28T12:00:00+08:00",
                "asset_ids": [id_shot],
            },
        ]
        previews = {
            "preview_0001.jpg": _make_jpeg_with_metadata(1, (1600, 1200), orientation=6),
            "preview_0002.jpg": _make_jpeg_with_metadata(2, (1080, 810)),
            "preview_0003.jpg": _make_jpeg_with_metadata(3, (1200, 900)),
            "preview_0004.jpg": _make_jpeg_with_metadata(4, (1080, 1080)),
            "preview_0005.jpg": _make_jpeg_with_metadata(5, (1920, 1080)),
            "preview_0006.jpg": _make_jpeg_with_metadata(6, (1170, 2532)),
        }
        _write_synthetic_batch(
            self.media_root,
            "triage-20261228-01",
            items=items,
            trips=trips,
            previews=previews,
            model_name="local",
        )

        res1 = phone_pack.build_pack(
            "triage-20261228-01",
            trip_id="trip-20261228-01",
            media_root=self.media_root,
        )
        self.assertTrue(res1["ok"], res1)
        self.assertEqual(res1["code"], "ok")
        self.assertEqual(res1["counts"], {"cut": 3, "keep": 2, "good": 0, "total": 5})

        pack = res1["pack"]
        self.assertEqual(set(pack.keys()), EXPECTED_BATCH_KEYS)
        self.assertEqual(pack["sourceKind"], triage_mod.SOURCE_KIND_ICLOUD)
        self.assertRegex(pack["batchId"], HEX32_RE)
        self.assertEqual(pack["itemCount"], 5)
        self.assertEqual(pack["shotFrom"], "2026-12-28T08:10:00+08:00")
        self.assertEqual(pack["shotTo"], "2026-12-28T11:30:00+08:00")

        pack_items = pack["items"]
        self.assertEqual([it["ordinal"] for it in pack_items], [1, 2, 3, 4, 5])
        self.assertEqual([it["kind"] for it in pack_items], ["live", "photo", "photo", "photo", "video"])
        self.assertEqual([it["tier"] for it in pack_items], ["keep", "cut", "cut", "cut", "keep"])
        self.assertEqual([it["group"] for it in pack_items], ["dup", "dup", "blur", "dark", "none"])

        # Duplicate group points keeper and dup to the same opaque itemId & groupKey
        keeper_out, dup_out = pack_items[0], pack_items[1]
        self.assertIsNotNone(keeper_out["groupKey"])
        self.assertEqual(keeper_out["groupKey"], dup_out["groupKey"])
        self.assertEqual(keeper_out["keepItemId"], keeper_out["itemId"])
        self.assertEqual(dup_out["keepItemId"], keeper_out["itemId"])
        self.assertNotIn(id_keeper, dup_out["reasonText"])

        # Check every item's contract, image size/edge budgets, and metadata stripping
        digest_items = []
        for idx, it in enumerate(pack_items):
            self.assertEqual(set(it.keys()), EXPECTED_ITEM_KEYS)
            self.assertRegex(it["itemId"], HEX32_RE)
            self.assertEqual(it["judge"], "local")
            self.assertLessEqual(len(it["reasonText"]), 60)
            self.assertTrue(it["reasonText"])

            thumb_raw = base64.b64decode(it["thumbJpeg"], validate=True)
            large_raw = base64.b64decode(it["largeJpeg"], validate=True)
            self.assertEqual(base64.b64encode(thumb_raw).decode("ascii"), it["thumbJpeg"])
            self.assertEqual(base64.b64encode(large_raw).decode("ascii"), it["largeJpeg"])
            self.assertLessEqual(len(thumb_raw), 61440)
            self.assertLessEqual(len(large_raw), 300000)

            for raw_bytes in (thumb_raw, large_raw):
                markers, dims = _scan_jpeg_markers(raw_bytes)
                self.assertIsNotNone(dims)
                self.assertTrue(FORBIDDEN_JPEG_MARKERS.isdisjoint(markers), f"metadata marker found: {markers}")
                self.assertNotIn(b"SecretDevice", raw_bytes)
                self.assertNotIn(b"SecretSoftware", raw_bytes)
                self.assertNotIn(b"SecretComment", raw_bytes)
                self.assertNotIn(b"Exif", raw_bytes)
                with Image.open(io.BytesIO(raw_bytes)) as decoded_img:
                    self.assertEqual(len(decoded_img.getexif()), 0)
                    self.assertNotIn("exif", decoded_img.info)
                    self.assertNotIn("icc_profile", decoded_img.info)
                    self.assertNotIn("comment", decoded_img.info)

            _, large_dims = _scan_jpeg_markers(large_raw)
            assert large_dims is not None
            self.assertLessEqual(max(large_dims), 1080)
            # Item 0 was 1600x1200 with EXIF orientation 6 -> transposed to 810x1080!
            if idx == 0:
                self.assertEqual(max(large_dims), 1080)
                self.assertEqual(large_dims, (810, 1080))
            elif idx == 4:
                self.assertEqual(large_dims, (1080, 608))

            digest_items.append({
                "itemId": it["itemId"],
                "ordinal": it["ordinal"],
                "kind": it["kind"],
                "tier": it["tier"],
                "group": it["group"],
                "groupKey": it["groupKey"],
                "keepItemId": it["keepItemId"],
                "reasonText": it["reasonText"],
                "judge": it["judge"],
                "thumbSha256": hashlib.sha256(thumb_raw).hexdigest(),
                "largeSha256": hashlib.sha256(large_raw).hexdigest(),
                "unsure": it["unsure"],
            })

        # Verify batch digest matches Q1 canonical JSON specification
        expected_digest = hashlib.sha256(
            _canonical_json_bytes({
                "title": pack["title"],
                "sourceKind": triage_mod.SOURCE_KIND_ICLOUD,
                "shotFrom": pack["shotFrom"],
                "shotTo": pack["shotTo"],
                "itemCount": pack["itemCount"],
                "items": digest_items,
            })
        ).hexdigest()
        self.assertEqual(res1["digest"], expected_digest)

        # No local identifiers, paths, album names, or GPS coords in outgoing pack or summary/issues
        serialized_pack = json.dumps(pack, ensure_ascii=False)
        for secret in (id_keeper, id_dup, id_blur, id_dark, id_video, id_shot, "/Users/secret", "/Volumes/MyDisk", "旅行记录", "39.9042", "116.4074"):
            self.assertNotIn(secret, serialized_pack)
            self.assertNotIn(secret, res1["message"])
            self.assertNotIn(secret, json.dumps(res1["issues"], ensure_ascii=False))

        # Re-run MUST produce identical batchId, itemIds, groupKey, image bytes, and digest
        res2 = phone_pack.build_pack(
            "triage-20261228-01",
            trip_id="trip-20261228-01",
            media_root=self.media_root,
        )
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(res2["pack"], res1["pack"])
        self.assertEqual(res2["digest"], res1["digest"])

        # Private mapping permissions and reverse lookup contents
        mapping_path = Path(res1["mappingFile"])
        self.assertTrue(mapping_path.is_file())
        self.assertEqual(stat.S_IMODE(mapping_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(mapping_path.parent.stat().st_mode), 0o700)
        mapping_data = json.loads(mapping_path.read_text(encoding="utf-8"))
        self.assertEqual(mapping_data["batchId"], pack["batchId"])
        self.assertEqual(mapping_data["triageBatchId"], "triage-20261228-01")
        self.assertEqual(mapping_data["tripId"], "trip-20261228-01")
        self.assertEqual(
            mapping_data["itemsByItemId"][keeper_out["itemId"]]["localIdentifier"],
            id_keeper,
        )
        self.assertEqual(
            mapping_data["itemsByItemId"][dup_out["itemId"]]["modificationDate"],
            None,
        )
        self.assertEqual(
            mapping_data["itemsByItemId"][dup_out["itemId"]]["keepAssetId"],
            id_keeper,
        )

        # Screenshots stay out of all trips and are rejected if requested as a trip.
        res_shot = phone_pack.build_pack(
            "triage-20261228-01",
            trip_id="group-screenshots",
            media_root=self.media_root,
        )
        self.assertFalse(res_shot["ok"])
        self.assertEqual(res_shot["code"], "trip_not_found")
        self.assertEqual(pack["title"], "12 月 28 日")

    def test_display_p3_and_missing_or_bad_profile(self):
        # Display P3 uses the sRGB transfer curve with different D50-adapted primaries.
        srgb = ImageCms.createProfile("sRGB")
        profile = bytearray(ImageCms.ImageCmsProfile(srgb).tobytes())
        primaries = {b"rXYZ": (.51512, .24120, -.00105), b"gXYZ": (.29198, .69225, .04188),
                     b"bXYZ": (.15710, .06657, .78407)}
        for i in range(struct.unpack_from(">I", profile, 128)[0]):
            tag, offset = struct.unpack_from(">4sI", profile, 132 + 12 * i)
            if tag in primaries:
                struct.pack_into(">3i", profile, offset + 8, *(round(v * 65536) for v in primaries[tag]))
        image = Image.new("RGB", (80, 80), (200, 80, 55))
        p3 = ImageCms.ImageCmsProfile(io.BytesIO(profile))
        converted = ImageCms.profileToProfile(image, p3, srgb).getpixel((0, 0))
        path = self.media_root / "solid.png"
        for icc in (bytes(profile), None, b"bad profile"):
            with self.subTest(profile=bool(icc)):
                image.save(path, icc_profile=icc)
                expected = converted if icc == bytes(profile) else image.getpixel((0, 0))
                pair = self._import_mod()._reencode_preview_pair(path)
                self.assertIsNotNone(pair)
                for data in pair:
                    with Image.open(io.BytesIO(data)) as decoded:
                        actual = decoded.getpixel((0, 0))
                        self.assertLessEqual(max(abs(x-y) for x, y in zip(actual, expected)), 3, (actual, expected))
                        self.assertNotIn("icc_profile", decoded.info)

    def test_noisy_large_and_small_previews_respect_byte_and_dimension_budgets(self) -> None:
        phone_pack = self._import_mod()
        items = [
            _make_batch_item("NOISY-001/L0/001", preview_filename="preview_0001.jpg"),
            _make_batch_item("SMALL-002/L0/001", preview_filename="preview_0002.jpg"),
        ]
        trips = [{"trip_id": "trip-20261228-01", "kind": "trip", "asset_ids": ["NOISY-001/L0/001", "SMALL-002/L0/001"]}]
        previews = {
            "preview_0001.jpg": _make_jpeg_with_metadata(7, (2000, 1500), noisy=True),
            "preview_0002.jpg": _make_jpeg_with_metadata(8, (640, 480)),
        }
        _write_synthetic_batch(self.media_root, "triage-budget", items=items, trips=trips, previews=previews)

        res = phone_pack.build_pack("triage-budget", media_root=self.media_root)
        self.assertTrue(res["ok"], res)
        noisy_it, small_it = res["pack"]["items"]

        noisy_thumb = base64.b64decode(noisy_it["thumbJpeg"])
        noisy_large = base64.b64decode(noisy_it["largeJpeg"])
        self.assertLessEqual(len(noisy_thumb), 61440)
        self.assertLessEqual(len(noisy_large), 300000)
        _, noisy_dims = _scan_jpeg_markers(noisy_large)
        assert noisy_dims is not None
        self.assertLessEqual(max(noisy_dims), 1080)

        small_large = base64.b64decode(small_it["largeJpeg"])
        _, small_dims = _scan_jpeg_markers(small_large)
        self.assertEqual(small_dims, (640, 480))

    def test_bad_missing_and_symlink_previews_do_not_fabricate_images_or_cut_tier(self) -> None:
        phone_pack = self._import_mod()
        id_corrupt = "BAD-CORRUPT-001/L0/001"
        id_missing = "BAD-MISSING-002/L0/001"
        id_symlink = "BAD-SYMLINK-003/L0/001"
        id_dup_of_corrupt = "DUP-OF-BAD-004/L0/001"

        items = [
            _make_batch_item(
                id_corrupt,
                preview_ok=True,
                preview_filename="preview_0001.jpg",
                suggested_tier=footage_tiers.TIER_CUT,
                reason_code="blur",
                detail="坏图不应该保留糊了判定",
            ),
            _make_batch_item(
                id_missing,
                preview_ok=False,
                preview_filename=None,
                suggested_tier=footage_tiers.TIER_CUT,
                reason_code="dark",
            ),
            _make_batch_item(
                id_symlink,
                preview_ok=True,
                preview_filename="preview_0003.jpg",
                suggested_tier=footage_tiers.TIER_CUT,
                reason_code="accidental",
            ),
            _make_batch_item(
                id_dup_of_corrupt,
                preview_ok=True,
                preview_filename="preview_0004.jpg",
                suggested_tier=footage_tiers.TIER_CUT,
                reason_code="duplicate",
                keep_asset_id=id_corrupt,
                detail=f"建议保留 {id_corrupt}",
            ),
        ]
        trips = [{
            "trip_id": "trip-20261228-01",
            "kind": "trip",
            "asset_ids": [id_corrupt, id_missing, id_symlink, id_dup_of_corrupt],
        }]
        outside_file = self.media_root / "outside_original.jpg"
        outside_file.write_bytes(_make_jpeg_with_metadata(9, (1080, 810)))

        batch_dir = _write_synthetic_batch(
            self.media_root,
            "triage-bad",
            items=items,
            trips=trips,
            previews={
                "preview_0001.jpg": b"\xFF\xD8\xFF\xE0not-a-valid-jpeg-truncated",
                "preview_0004.jpg": _make_jpeg_with_metadata(10, (1080, 810)),
            },
        )
        os.symlink(outside_file, batch_dir / "preview_0003.jpg")

        res = phone_pack.build_pack("triage-bad", media_root=self.media_root)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["counts"], {"cut": 0, "keep": 4, "good": 0, "total": 4})

        out_items = res["pack"]["items"]
        # First 3 items have null images and forced keep/none
        for idx in (0, 1, 2):
            self.assertIsNone(out_items[idx]["thumbJpeg"])
            self.assertIsNone(out_items[idx]["largeJpeg"])
            self.assertEqual(out_items[idx]["tier"], "keep")
            self.assertEqual(out_items[idx]["group"], "none")
            self.assertIsNone(out_items[idx]["groupKey"])
            self.assertIsNone(out_items[idx]["keepItemId"])
            self.assertLessEqual(len(out_items[idx]["reasonText"]), 60)

        # 4th item had valid preview, but its duplicate keeper was unreadable -> downgraded safely to keep
        self.assertIsNotNone(out_items[3]["thumbJpeg"])
        self.assertEqual(out_items[3]["tier"], "keep")
        self.assertEqual(out_items[3]["group"], "none")
        self.assertIsNone(out_items[3]["keepItemId"])

        # Separate local issues reported without leaking localIdentifier or file paths
        issue_codes = sorted(i["code"] for i in res["issues"])
        self.assertEqual(issue_codes, ["preview_missing", "preview_unreadable", "preview_unreadable"])
        issues_blob = json.dumps(res["issues"], ensure_ascii=False)
        for secret in (id_corrupt, id_missing, id_symlink, "outside_original.jpg", str(self.media_root)):
            self.assertNotIn(secret, issues_blob)
            self.assertNotIn(secret, json.dumps(res["pack"], ensure_ascii=False))

    def test_picture_uses_reason_sanitizer_without_changing_reason_or_triage(self) -> None:
        phone_pack = self._import_mod()
        secret_album = "张三家庭相册"
        pictures = ["  湖边逆光  ", "/Users/synthetic/photo.jpg", secret_album, ""]
        items = [
            {**_make_batch_item(f"PHOTO-{i}/L0/001", detail="主体清晰"), "picture": picture}
            for i, picture in enumerate(pictures)
        ]
        batch_dir = _write_synthetic_batch(
            self.media_root,
            "triage-pictures",
            items=items,
            trips=[{
                "trip_id": "trip-20261228-01",
                "kind": "trip",
                "asset_ids": [row["localIdentifier"] for row in items],
            }],
            exclude_albums=[secret_album],
            model_name="gemini-helium-high",
            previews={"preview_0001.jpg": _make_jpeg_with_metadata(size=(960, 720))},
        )
        original = (batch_dir / "batch.json").read_bytes()
        result = phone_pack.build_pack("triage-pictures", media_root=self.media_root)
        self.assertTrue(result["ok"], result)
        kept, path, album, empty = result["pack"]["items"]
        self.assertEqual(kept["picture"], "湖边逆光")
        for row in (kept, path, album, empty):
            self.assertEqual(row["reasonText"], "主体清晰")
        for row in (path, album, empty):
            self.assertNotIn("picture", row)
        self.assertEqual((batch_dir / "batch.json").read_bytes(), original)

    def test_excluded_albums_and_unreadable_album_ownership_never_leak(self) -> None:
        phone_pack = self._import_mod()
        secret_album = "私密家庭相册XYZ"
        id_ok = "SAFE-001/L0/001"
        id_excl = "EXCL-002/L0/001"
        id_unreadable = "UNREAD-003/L0/001"
        id_dup_of_excl = "DUP-EXCL-004/L0/001"

        items = [
            _make_batch_item(
                id_ok,
                creation_date="2026-12-28T10:00:00+08:00",
                preview_filename="preview_0001.jpg",
            ),
            _make_batch_item(
                id_excl,
                creation_date="2026-12-28T07:00:00+08:00",
                albums=[secret_album],
                preview_filename="preview_0002.jpg",
            ),
            _make_batch_item(
                id_unreadable,
                creation_date="2026-12-28T19:00:00+08:00",
                albums_readable=False,
                albums=None,
                preview_filename="preview_0003.jpg",
            ),
            _make_batch_item(
                id_dup_of_excl,
                creation_date="2026-12-28T10:05:00+08:00",
                preview_filename="preview_0004.jpg",
                suggested_tier=footage_tiers.TIER_CUT,
                reason_code="duplicate",
                keep_asset_id=id_excl,
                detail=f"建议保留 {id_excl}",
            ),
        ]
        trips = [{
            "trip_id": "trip-20261228-01",
            "kind": "trip",
            "asset_ids": [id_ok, id_excl, id_unreadable, id_dup_of_excl],
        }]
        previews = {
            f"preview_000{i}.jpg": _make_jpeg_with_metadata(20 + i, (1080, 810))
            for i in range(1, 5)
        }
        _write_synthetic_batch(
            self.media_root,
            "triage-privacy",
            items=items,
            trips=trips,
            exclude_albums=[secret_album],
            previews=previews,
        )

        res = phone_pack.build_pack("triage-privacy", media_root=self.media_root)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["pack"]["itemCount"], 2)
        # Excluded timestamps (07:00 and 19:00) must NOT leak into shotFrom / shotTo!
        self.assertEqual(res["pack"]["shotFrom"], "2026-12-28T10:00:00+08:00")
        self.assertEqual(res["pack"]["shotTo"], "2026-12-28T10:05:00+08:00")
        self.assertEqual(res["omitted"], {"excludedAlbum": 1, "albumOwnershipUnreadable": 1})

        # Duplicate pointing to excluded keeper must be downgraded safely and not leak keepAssetId
        dup_item = res["pack"]["items"][1]
        self.assertEqual(dup_item["tier"], "keep")
        self.assertEqual(dup_item["group"], "none")
        self.assertIsNone(dup_item["keepItemId"])

        full_text = json.dumps(res, ensure_ascii=False)
        mapping_text = Path(res["mappingFile"]).read_text(encoding="utf-8")
        for forbidden in (secret_album, id_excl, id_unreadable):
            self.assertNotIn(forbidden, full_text)
            self.assertNotIn(forbidden, mapping_text)

        # Trip where ALL items have unreadable album ownership -> explicit local error, no leakage
        _write_synthetic_batch(
            self.media_root,
            "triage-all-unreadable",
            items=[_make_batch_item(id_unreadable, albums_readable=False, albums=None, preview_filename="preview_0001.jpg")],
            trips=[{"trip_id": "trip-1", "kind": "trip", "asset_ids": [id_unreadable]}],
            previews={"preview_0001.jpg": _make_jpeg_with_metadata(30, (1080, 810))},
        )
        err_unreadable = phone_pack.build_pack("triage-all-unreadable", media_root=self.media_root)
        self.assertFalse(err_unreadable["ok"])
        self.assertEqual(err_unreadable["code"], "album_ownership_unreadable")
        self.assertNotIn(id_unreadable, json.dumps(err_unreadable, ensure_ascii=False))

        # Trip where ALL items are in excluded albums -> explicit local error, no leakage
        _write_synthetic_batch(
            self.media_root,
            "triage-all-excluded",
            items=[_make_batch_item(id_excl, albums=[secret_album], preview_filename="preview_0001.jpg")],
            trips=[{"trip_id": "trip-1", "kind": "trip", "asset_ids": [id_excl]}],
            exclude_albums=[secret_album],
            previews={"preview_0001.jpg": _make_jpeg_with_metadata(31, (1080, 810))},
        )
        err_excl = phone_pack.build_pack("triage-all-excluded", media_root=self.media_root)
        self.assertFalse(err_excl["ok"])
        self.assertEqual(err_excl["code"], "no_packable_items")
        self.assertNotIn(secret_album, json.dumps(err_excl, ensure_ascii=False))
        self.assertNotIn(id_excl, json.dumps(err_excl, ensure_ascii=False))

    def test_no_model_forces_zero_good_and_model_opinions_respect_whitelist(self) -> None:
        phone_pack = self._import_mod()
        # Local mode with tampered 特别好 must be downgraded to keep (good == 0)
        _write_synthetic_batch(
            self.media_root,
            "triage-local-nogood",
            items=[
                _make_batch_item(
                    "LOCAL-GOOD-001/L0/001",
                    preview_filename="preview_0001.jpg",
                    suggested_tier=footage_tiers.TIER_BEST,
                ),
            ],
            trips=[{"trip_id": "trip-1", "kind": "trip", "asset_ids": ["LOCAL-GOOD-001/L0/001"]}],
            previews={"preview_0001.jpg": _make_jpeg_with_metadata(40, (1080, 810))},
            model_name="local",
        )
        res_local = phone_pack.build_pack("triage-local-nogood", media_root=self.media_root)
        self.assertTrue(res_local["ok"], res_local)
        self.assertEqual(res_local["counts"]["good"], 0)
        self.assertEqual(res_local["pack"]["items"][0]["tier"], "keep")
        self.assertEqual(res_local["pack"]["items"][0]["judge"], "local")

        # Named model allows good ONLY on modelAllowed=True non-screenshot items
        _write_synthetic_batch(
            self.media_root,
            "triage-with-model",
            items=[
                _make_batch_item(
                    "MODEL-GOOD-001/L0/001",
                    preview_filename="preview_0001.jpg",
                    suggested_tier=footage_tiers.TIER_BEST,
                    model_allowed=True,
                ),
                _make_batch_item(
                    "MODEL-SHOT-002/L0/001",
                    preview_filename="preview_0002.jpg",
                    is_screenshot=True,
                    suggested_tier=footage_tiers.TIER_BEST,
                    model_allowed=False,
                ),
            ],
            trips=[{"trip_id": "trip-1", "kind": "trip", "asset_ids": ["MODEL-GOOD-001/L0/001", "MODEL-SHOT-002/L0/001"]}],
            previews={
                "preview_0001.jpg": _make_jpeg_with_metadata(41, (1080, 810)),
                "preview_0002.jpg": _make_jpeg_with_metadata(42, (1080, 810)),
            },
            model_name="vision-v1",
        )
        res_model = phone_pack.build_pack("triage-with-model", media_root=self.media_root)
        self.assertTrue(res_model["ok"], res_model)
        self.assertEqual(res_model["counts"]["good"], 1)
        self.assertEqual(res_model["counts"]["total"], 1)
        self.assertEqual(res_model["pack"]["items"][0]["tier"], "good")
        self.assertEqual(res_model["pack"]["items"][0]["judge"], "vision-v1")

    def test_p09_unsure_flag_propagates_and_enters_digest(self) -> None:
        phone_pack = self._import_mod()
        base_items = [
            {
                **_make_batch_item(
                    "UNSURE-TRUE-001/L0/001",
                    preview_filename="preview_0001.jpg",
                    suggested_tier=footage_tiers.TIER_MAYBE,
                    model_allowed=True,
                ),
                "unsure": True,
            },
            {
                **_make_batch_item(
                    "UNSURE-FALSE-002/L0/001",
                    preview_filename="preview_0002.jpg",
                    suggested_tier=footage_tiers.TIER_BEST,
                    model_allowed=True,
                ),
                "unsure": False,
            },
            {
                **_make_batch_item(
                    "UNSURE-SHOT-003/L0/001",
                    preview_filename="preview_0003.jpg",
                    is_screenshot=True,
                    suggested_tier=footage_tiers.TIER_MAYBE,
                    model_allowed=False,
                ),
                "unsure": True,
            },
            {
                **_make_batch_item(
                    "UNSURE-BADPREV-004/L0/001",
                    preview_ok=False,
                    preview_filename=None,
                    suggested_tier=footage_tiers.TIER_MAYBE,
                    model_allowed=True,
                ),
                "unsure": True,
            },
        ]
        previews = {
            "preview_0001.jpg": _make_jpeg_with_metadata(51, (1080, 810)),
            "preview_0002.jpg": _make_jpeg_with_metadata(52, (1080, 810)),
            "preview_0003.jpg": _make_jpeg_with_metadata(53, (1080, 810)),
        }
        _write_synthetic_batch(
            self.media_root,
            "triage-unsure-model",
            items=base_items,
            trips=[{"trip_id": "trip-1", "kind": "trip", "asset_ids": [it["localIdentifier"] for it in base_items]}],
            previews=previews,
            model_name="gemini-helium-high",
        )
        res_model = phone_pack.build_pack("triage-unsure-model", media_root=self.media_root)
        self.assertTrue(res_model["ok"], res_model)
        items_out = res_model["pack"]["items"]
        self.assertEqual([it["unsure"] for it in items_out], [True, False, False])
        for it in items_out:
            self.assertEqual(set(it.keys()), EXPECTED_ITEM_KEYS)

        # Flipping unsure must change batch digest.
        flipped_items = [dict(it) for it in base_items]
        flipped_items[0]["unsure"] = False
        _write_synthetic_batch(
            self.media_root,
            "triage-unsure-flipped",
            items=flipped_items,
            trips=[{"trip_id": "trip-1", "kind": "trip", "asset_ids": [it["localIdentifier"] for it in flipped_items]}],
            previews=previews,
            model_name="gemini-helium-high",
        )
        res_flipped = phone_pack.build_pack("triage-unsure-flipped", media_root=self.media_root)
        self.assertTrue(res_flipped["ok"], res_flipped)
        self.assertEqual(res_flipped["pack"]["items"][0]["unsure"], False)
        self.assertNotEqual(res_model["digest"], res_flipped["digest"])

        # Without model, even tampered unsure=True must pack as False.
        _write_synthetic_batch(
            self.media_root,
            "triage-unsure-local",
            items=[base_items[0]],
            trips=[{"trip_id": "trip-1", "kind": "trip", "asset_ids": [base_items[0]["localIdentifier"]]}],
            previews={"preview_0001.jpg": previews["preview_0001.jpg"]},
            model_name="local",
        )
        res_local = phone_pack.build_pack("triage-unsure-local", media_root=self.media_root)
        self.assertTrue(res_local["ok"], res_local)
        self.assertEqual(res_local["pack"]["items"][0]["unsure"], False)

    def test_be11_errors_locking_mapping_corruption_and_undated_trip(self) -> None:
        phone_pack = self._import_mod()

        # 1. Disconnected media root (must NOT create directory)
        missing_root = Path(self._tmp.name) / "unmounted-disk"
        res_disc = phone_pack.build_pack("triage-x", media_root=missing_root)
        self.assertFalse(res_disc["ok"])
        self.assertEqual(res_disc["code"], "disk_disconnected")
        self.assertFalse(missing_root.exists())

        # 2. Missing batch vs corrupt batch.json (BE-11)
        res_missing = phone_pack.build_pack("triage-does-not-exist", media_root=self.media_root)
        self.assertFalse(res_missing["ok"])
        self.assertEqual(res_missing["code"], "batch_not_found")

        corrupt_dir = self.media_root / ".desk-state" / "photos-triage" / "triage-corrupt"
        corrupt_dir.mkdir(parents=True, exist_ok=True)
        (corrupt_dir / "batch.json").write_text("{broken json", encoding="utf-8")
        res_corrupt = phone_pack.build_pack("triage-corrupt", media_root=self.media_root)
        self.assertFalse(res_corrupt["ok"])
        self.assertEqual(res_corrupt["code"], "batch_unreadable")

        # 3. Empty batch
        _write_synthetic_batch(self.media_root, "triage-empty", items=[], trips=[])
        res_empty = phone_pack.build_pack("triage-empty", media_root=self.media_root)
        self.assertFalse(res_empty["ok"])
        self.assertEqual(res_empty["code"], "batch_empty")

        # 4. Multi-trip requires trip_id, unknown trip_id fails
        _write_synthetic_batch(
            self.media_root,
            "triage-multi",
            items=[
                _make_batch_item("M-1/L0/001", trip_id="trip-a", preview_filename="preview_0001.jpg"),
                _make_batch_item("M-2/L0/001", trip_id="trip-b", preview_filename="preview_0002.jpg"),
            ],
            trips=[
                {"trip_id": "trip-a", "kind": "trip", "asset_ids": ["M-1/L0/001"]},
                {"trip_id": "trip-b", "kind": "trip", "asset_ids": ["M-2/L0/001"]},
            ],
            previews={
                "preview_0001.jpg": _make_jpeg_with_metadata(50, (1080, 810)),
                "preview_0002.jpg": _make_jpeg_with_metadata(51, (1080, 810)),
            },
        )
        res_need_trip = phone_pack.build_pack("triage-multi", media_root=self.media_root)
        self.assertFalse(res_need_trip["ok"])
        self.assertEqual(res_need_trip["code"], "trip_required")
        self.assertEqual(res_need_trip["available_trips"], ["trip-a", "trip-b"])

        res_bad_trip = phone_pack.build_pack("triage-multi", trip_id="trip-nope", media_root=self.media_root)
        self.assertFalse(res_bad_trip["ok"])
        self.assertEqual(res_bad_trip["code"], "trip_not_found")

        # 5. Unsafe title rejected without echoing secret
        res_bad_title = phone_pack.build_pack(
            "triage-multi",
            trip_id="trip-a",
            title="导入 /Users/secret/PHAsset/M-1/L0/001",
            media_root=self.media_root,
        )
        self.assertFalse(res_bad_title["ok"])
        self.assertEqual(res_bad_title["code"], "invalid_argument")
        self.assertNotIn("/Users/secret", json.dumps(res_bad_title, ensure_ascii=False))

        # 6. Busy lock returns busy
        lock_file = self.media_root / ".desk-state" / "photos-triage" / "triage-multi" / ".triage.lock"
        lock_file.touch()
        with open(lock_file, "r+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                res_busy = phone_pack.build_pack("triage-multi", trip_id="trip-a", media_root=self.media_root)
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        self.assertFalse(res_busy["ok"])
        self.assertEqual(res_busy["code"], "busy")

        # 7. Corrupt persisted private mapping must fail explicitly (BE-11), never silently regenerate
        ok_first = phone_pack.build_pack("triage-multi", trip_id="trip-a", media_root=self.media_root)
        self.assertTrue(ok_first["ok"], ok_first)
        mapping_file = Path(ok_first["mappingFile"])
        mapping_file.write_text("{corrupt-mapping", encoding="utf-8")
        res_bad_map = phone_pack.build_pack("triage-multi", trip_id="trip-a", media_root=self.media_root)
        self.assertFalse(res_bad_map["ok"])
        self.assertEqual(res_bad_map["code"], "pack_mapping_unreadable")

        # 8. Undated trip falls back to valid timezone-aware shotFrom/shotTo
        _write_synthetic_batch(
            self.media_root,
            "triage-undated",
            items=[
                _make_batch_item(
                    "UNDATED-1/L0/001",
                    trip_id="trip-undated",
                    creation_date=None,
                    modification_date=None,
                    preview_filename="preview_0001.jpg",
                )
            ],
            trips=[{"trip_id": "trip-undated", "kind": "undated", "asset_ids": ["UNDATED-1/L0/001"]}],
            previews={"preview_0001.jpg": _make_jpeg_with_metadata(60, (800, 600))},
        )
        res_undated = phone_pack.build_pack("triage-undated", media_root=self.media_root)
        self.assertTrue(res_undated["ok"], res_undated)
        self.assertEqual(res_undated["pack"]["shotFrom"], "2026-12-28T00:00:00+00:00")
        self.assertEqual(res_undated["pack"]["shotTo"], "2026-12-28T23:59:59+00:00")
        self.assertEqual(res_undated["pack"]["title"], "没写日期的一趟")

        # 9. Over 1500 items rejected
        many_items = [
            _make_batch_item(f"MANY-{i:04d}/L0/001", preview_ok=False, preview_filename=None)
            for i in range(1501)
        ]
        _write_synthetic_batch(
            self.media_root,
            "triage-too-many",
            items=many_items,
            trips=[{"trip_id": "trip-20261228-01", "kind": "trip", "asset_ids": [it["localIdentifier"] for it in many_items]}],
        )
        res_many = phone_pack.build_pack("triage-too-many", media_root=self.media_root)
        self.assertFalse(res_many["ok"])
        self.assertEqual(res_many["code"], "batch_too_large")

    def test_end_to_end_from_scan_library_and_local_media_root_env(self) -> None:
        phone_pack = self._import_mod()

        sharp_a = _make_jpeg_with_metadata(101, (1200, 900))
        sharp_dup = sharp_a  # Identical preview guarantees scan_library duplicate grouping
        video_cover = _make_jpeg_with_metadata(102, (1280, 720))
        shot_img = _make_jpeg_with_metadata(103, (1170, 2532))
        unreadable_album_img = _make_jpeg_with_metadata(104, (1200, 900))

        id_still = "E2E-STILL-001/L0/001"
        id_live_dup = "E2E-LIVE-002/L0/001"
        id_video = "E2E-VID-003/L0/001"
        id_shot = "E2E-SHOT-004/L0/001"
        id_unreadable_album = "E2E-UNREAD-005/L0/001"

        def fake_launcher(_app: Path, args: list[str], _result_path: Path, _timeout: int | None) -> int:
            opts = {}
            i = 0
            while i < len(args):
                if args[i].startswith("--") and i + 1 < len(args):
                    opts[args[i][2:]] = args[i + 1]
                    i += 2
                else:
                    i += 1
            dest = Path(opts["dest"])
            (dest / "preview_0001.jpg").write_bytes(sharp_a)
            (dest / "preview_0002.jpg").write_bytes(sharp_dup)
            (dest / "preview_0003.jpg").write_bytes(video_cover)
            (dest / "preview_0004.jpg").write_bytes(shot_img)
            (dest / "preview_0005.jpg").write_bytes(unreadable_album_img)
            payload = {
                "ok": True,
                "mode": "preview",
                "authorization": "authorized",
                "limited": False,
                "excluded_count": 0,
                "items": [
                    {
                        "localIdentifier": id_still,
                        "creationDate": "2026-12-28T09:00:00+08:00",
                        "modificationDate": "2026-12-28T09:01:00+08:00",
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "isScreenshot": False,
                        "albumsReadable": True,
                        "albums": ["行程相册"],
                        "hasLocation": True,
                        "latitude": 31.2304,
                        "longitude": 121.4737,
                        "pixelWidth": 4032,
                        "pixelHeight": 3024,
                        "previewWidth": 1200,
                        "previewHeight": 900,
                        "ok": True,
                        "code": "ok",
                        "previewFilename": "preview_0001.jpg",
                    },
                    {
                        "localIdentifier": id_live_dup,
                        "creationDate": "2026-12-28T09:00:01+08:00",
                        "modificationDate": "2026-12-28T09:01:05+08:00",
                        "mediaType": "image",
                        "isLivePhoto": True,
                        "isScreenshot": False,
                        "albumsReadable": True,
                        "albums": ["行程相册"],
                        "hasLocation": True,
                        "latitude": 31.2304,
                        "longitude": 121.4737,
                        "pixelWidth": 4032,
                        "pixelHeight": 3024,
                        "previewWidth": 1200,
                        "previewHeight": 900,
                        "ok": True,
                        "code": "ok",
                        "previewFilename": "preview_0002.jpg",
                    },
                    {
                        "localIdentifier": id_video,
                        "creationDate": "2026-12-28T09:10:00+08:00",
                        "modificationDate": "2026-12-28T09:10:30+08:00",
                        "mediaType": "video",
                        "isLivePhoto": False,
                        "isScreenshot": False,
                        "albumsReadable": True,
                        "albums": ["行程相册"],
                        "durationSec": 8.0,
                        "pixelWidth": 1920,
                        "pixelHeight": 1080,
                        "previewWidth": 1280,
                        "previewHeight": 720,
                        "ok": True,
                        "code": "ok",
                        "previewFilename": "preview_0003.jpg",
                    },
                    {
                        "localIdentifier": id_shot,
                        "creationDate": "2026-12-28T09:15:00+08:00",
                        "modificationDate": None,
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "isScreenshot": True,
                        "albumsReadable": True,
                        "albums": ["截屏"],
                        "pixelWidth": 1170,
                        "pixelHeight": 2532,
                        "previewWidth": 1170,
                        "previewHeight": 2532,
                        "ok": True,
                        "code": "ok",
                        "previewFilename": "preview_0004.jpg",
                    },
                    {
                        "localIdentifier": id_unreadable_album,
                        "creationDate": "2026-12-28T09:20:00+08:00",
                        "modificationDate": None,
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "isScreenshot": False,
                        "albumsReadable": False,
                        "albums": None,
                        "pixelWidth": 4032,
                        "pixelHeight": 3024,
                        "previewWidth": 1200,
                        "previewHeight": 900,
                        "ok": True,
                        "code": "ok",
                        "previewFilename": "preview_0005.jpg",
                    },
                ],
            }
            Path(opts["result"]).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 0

        old_env = os.environ.get("LOCAL_MEDIA_ROOT")
        os.environ["LOCAL_MEDIA_ROOT"] = str(self.media_root)
        try:
            scan_res = triage_mod.scan_library(
                since="2026-12-28",
                until="2026-12-28",
                launcher=fake_launcher,
                free_bytes_fn=lambda _p: 100 * 1024 * 1024 * 1024,
                batch_id="triage-e2e-01",
            )
            self.assertTrue(scan_res["ok"], scan_res)
            batch_doc = json.loads(Path(scan_res["batch_file"]).read_text(encoding="utf-8"))
            main_trip = next(t["trip_id"] for t in batch_doc["trips"] if t["kind"] == "trip")

            # Call build_pack without explicit media_root -> resolves via runtime_paths.local_media_root()
            pack_res = phone_pack.build_pack("triage-e2e-01", trip_id=main_trip)
            self.assertTrue(pack_res["ok"], pack_res)
            self.assertEqual(pack_res["counts"]["good"], 0)
            self.assertEqual(pack_res["pack"]["itemCount"], 3)
            self.assertEqual(pack_res["omitted"], {"excludedAlbum": 0, "albumOwnershipUnreadable": 1})

            # scan_library prefers keeping Live Photo over still in duplicate pair
            by_kind = {it["kind"]: it for it in pack_res["pack"]["items"]}
            self.assertEqual(by_kind["live"]["tier"], "keep")
            self.assertEqual(by_kind["live"]["group"], "dup")
            self.assertEqual(by_kind["photo"]["tier"], "cut")
            self.assertEqual(by_kind["photo"]["group"], "dup")
            self.assertEqual(by_kind["photo"]["keepItemId"], by_kind["live"]["itemId"])
            self.assertEqual(by_kind["live"]["keepItemId"], by_kind["live"]["itemId"])
            self.assertEqual(by_kind["photo"]["groupKey"], by_kind["live"]["groupKey"])
            self.assertEqual(by_kind["video"]["tier"], "keep")

            # Verify zero leakage of localIdentifier, album names, or GPS coords from scan_library
            pack_json = json.dumps(pack_res["pack"], ensure_ascii=False)
            for secret in (id_still, id_live_dup, id_video, id_shot, id_unreadable_album, "行程相册", "31.2304", "121.4737"):
                self.assertNotIn(secret, pack_json)

            # Stability on rerun
            pack_res_2 = phone_pack.build_pack("triage-e2e-01", trip_id=main_trip)
            self.assertTrue(pack_res_2["ok"], pack_res_2)
            self.assertEqual(pack_res_2["pack"], pack_res["pack"])
            self.assertEqual(pack_res_2["digest"], pack_res["digest"])
        finally:
            if old_env is None:
                os.environ.pop("LOCAL_MEDIA_ROOT", None)
            else:
                os.environ["LOCAL_MEDIA_ROOT"] = old_env

    def test_p10_model_reason_and_similarity_label_with_sanitization_fallbacks(self) -> None:
        phone_pack = self._import_mod()
        secret_album = "私密家庭相册XYZ"
        lid_keeper = "KEEP-11111111/L0/001"
        lid_loser_closed = "LOSE-22222222/L0/001"
        lid_loser_dirty = "LOSE-33333333/L0/001"
        lid_good_ok = "GOOD-44444444/L0/001"
        lid_exact30 = "EX30-55555555/L0/001"
        lid_cut_ok = "CUTB-66666666/L0/001"

        thirty_chars = "光线自然构图舒服人像很清楚笑容自然背景虚化干净色彩很耐看啊哈"
        self.assertEqual(len(thirty_chars), 30)
        thirty_one_chars = thirty_chars + "多"
        self.assertEqual(len(thirty_one_chars), 31)

        bad_cases: list[tuple[str, str, str, str, str]] = [
            # (suffix, tier, reason_code, bad_reason, expected_fallback)
            ("PHONE", footage_tiers.TIER_BEST, "", "联系 13812345678", "模型建议标为特别好"),
            ("4DIG", footage_tiers.TIER_MAYBE, "", "尾号 1234 很清楚", "模型建议先留着"),
            ("FWDIG", footage_tiers.TIER_MAYBE, "", "号码１３８０拍到了", "模型建议先留着"),
            ("PATH1", footage_tiers.TIER_BEST, "", "见 /Users/me/a.jpg", "模型建议标为特别好"),
            ("PATH2", footage_tiers.TIER_MAYBE, "", "盘 /Volumes/d/1.heic", "模型建议先留着"),
            ("PATH3", footage_tiers.TIER_MAYBE, "", "文件 ~/Desktop/a.png", "模型建议先留着"),
            ("PATH4", footage_tiers.TIER_MAYBE, "", "相对 ../secret/a.jpg", "模型建议先留着"),
            ("URL", footage_tiers.TIER_MAYBE, "", "看 https://example.com", "模型建议先留着"),
            ("EMAIL", footage_tiers.TIER_MAYBE, "", "发 a@b.com 获取", "模型建议先留着"),
            ("ALBUM", footage_tiers.TIER_BEST, "", f"来自{secret_album}很美", "模型建议标为特别好"),
            ("LID", footage_tiers.TIER_MAYBE, "", f"对比 {lid_good_ok}", "模型建议先留着"),
            ("UUID", footage_tiers.TIER_MAYBE, "", "123e4567-e89b-12d3-a456-426614174000", "模型建议先留着"),
            ("NL", footage_tiers.TIER_BEST, "", "构图不错\n第二行", "模型建议标为特别好"),
            ("TRAILNL", footage_tiers.TIER_MAYBE, "", "构图不错\n", "模型建议先留着"),
            ("CTRL", footage_tiers.TIER_MAYBE, "", "构图不错\x07铃声", "模型建议先留着"),
            ("LEN31", footage_tiers.TIER_BEST, "", thirty_one_chars, "模型建议标为特别好"),
            ("EMPTY", footage_tiers.TIER_MAYBE, "", "   ", "模型建议先留着"),
            ("CUTBAD", footage_tiers.TIER_CUT, "blur", "模糊 13812345678", "画面明显模糊"),
        ]

        items = [
            _make_batch_item(
                lid_keeper,
                preview_filename="preview_0001.jpg",
                suggested_tier=footage_tiers.TIER_MAYBE,
                detail="人像清楚眼睛亮",
                model_allowed=True,
            ),
            _make_batch_item(
                lid_loser_closed,
                preview_filename="preview_0002.jpg",
                suggested_tier=footage_tiers.TIER_CUT,
                reason_code="duplicate",
                reason_label=triage_mod.REASON_CLOSED_EYES_KEPT_OPEN,
                keep_asset_id=lid_keeper,
                detail=f"基于小图判出的疑似重复（仅供参考），建议保留 {lid_keeper}。",
                model_allowed=True,
            ),
            _make_batch_item(
                lid_loser_dirty,
                preview_filename="preview_0003.jpg",
                suggested_tier=footage_tiers.TIER_CUT,
                reason_code="duplicate",
                reason_label=f"闭眼在{secret_album}里",
                keep_asset_id=lid_keeper,
                detail=f"基于小图判出的疑似重复（仅供参考），建议保留 {lid_keeper}。",
                model_allowed=True,
            ),
            _make_batch_item(
                lid_good_ok,
                preview_filename="preview_0004.jpg",
                suggested_tier=footage_tiers.TIER_BEST,
                detail="构图光线都很棒",
                model_allowed=True,
            ),
            _make_batch_item(
                lid_exact30,
                preview_filename="preview_0005.jpg",
                suggested_tier=footage_tiers.TIER_MAYBE,
                detail=thirty_chars,
                model_allowed=True,
            ),
            _make_batch_item(
                lid_cut_ok,
                preview_filename="preview_0006.jpg",
                suggested_tier=footage_tiers.TIER_CUT,
                reason_code="blur",
                detail="手抖糊了主体发虚",
                model_allowed=True,
            ),
        ]
        previews = {
            f"preview_{i:04d}.jpg": _make_jpeg_with_metadata(60 + i, (1080, 810))
            for i in range(1, 7)
        }
        for idx, (suffix, tier, rcode, bad_reason, _fallback) in enumerate(bad_cases, start=7):
            items.append(
                _make_batch_item(
                    f"BAD-{suffix}/L0/001",
                    preview_filename=f"preview_{idx:04d}.jpg",
                    suggested_tier=tier,
                    reason_code=rcode,
                    detail=bad_reason,
                    model_allowed=True,
                )
            )
            previews[f"preview_{idx:04d}.jpg"] = _make_jpeg_with_metadata(60 + idx, (1080, 810))

        _write_synthetic_batch(
            self.media_root,
            "triage-p10-reasons",
            items=items,
            trips=[{"trip_id": "trip-1", "kind": "trip", "asset_ids": [it["localIdentifier"] for it in items]}],
            exclude_albums=[secret_album],
            previews=previews,
            model_name="gemini-helium-high",
        )
        with self.assertNoLogs(level="INFO"):
            res = phone_pack.build_pack("triage-p10-reasons", media_root=self.media_root)
        self.assertTrue(res["ok"], res)
        out_items = res["pack"]["items"]

        # Valid reasons arrive verbatim; similarity losers use reasonLabel (or fallback when dirty).
        self.assertEqual(out_items[0]["reasonText"], "人像清楚眼睛亮")
        self.assertEqual(out_items[1]["reasonText"], triage_mod.REASON_CLOSED_EYES_KEPT_OPEN)
        self.assertEqual(out_items[2]["reasonText"], "疑似重复，同组另有建议保留项")
        self.assertEqual(out_items[3]["reasonText"], "构图光线都很棒")
        self.assertEqual(out_items[4]["reasonText"], thirty_chars)
        self.assertEqual(out_items[5]["reasonText"], "手抖糊了主体发虚")

        for offset, (suffix, _tier, _rcode, bad_reason, expected_fallback) in enumerate(bad_cases, start=6):
            self.assertEqual(out_items[offset]["reasonText"], expected_fallback, suffix)
            self.assertNotIn(bad_reason, json.dumps(res["issues"], ensure_ascii=False))
            self.assertNotIn(bad_reason, res["message"])

    def test_p14_default_title_date_ranges_timezone_and_screenshot_only(self) -> None:
        phone_pack = self._import_mod()
        # Same day, keeping local timezone date (23:30+08:00 stays Dec 15, not UTC Dec 16).
        self.assertEqual(
            phone_pack._resolve_default_title(
                "trip-a",
                "2026-12-15T23:30:00+08:00",
                True,
                shot_to="2026-12-15T23:59:00+08:00",
            ),
            "12 月 15 日",
        )
        # Same month range.
        self.assertEqual(
            phone_pack._resolve_default_title(
                "trip-a",
                "2026-12-15T09:00:00+08:00",
                True,
                shot_to="2026-12-21T18:00:00+08:00",
            ),
            "12 月 15 日到 21 日",
        )
        # Cross-month range.
        self.assertEqual(
            phone_pack._resolve_default_title(
                "trip-a",
                "2026-11-29T09:00:00+08:00",
                True,
                shot_to="2026-12-04T18:00:00+08:00",
            ),
            "11 月 29 日到 12 月 4 日",
        )
        # Missing dates.
        self.assertEqual(
            phone_pack._resolve_default_title("trip-a", None, False, shot_to=None),
            "没写日期的一趟",
        )

        # End-to-end build_pack title for cross-month items, plus screenshot-only batch returns no_packable_items.
        _write_synthetic_batch(
            self.media_root,
            "triage-p14-cross-month",
            items=[
                _make_batch_item(
                    "CM-1/L0/001",
                    trip_id="trip-cm",
                    creation_date="2026-11-29T10:00:00+08:00",
                    preview_filename="preview_0001.jpg",
                ),
                _make_batch_item(
                    "CM-2/L0/001",
                    trip_id="trip-cm",
                    creation_date="2026-12-04T10:00:00+08:00",
                    preview_filename="preview_0002.jpg",
                ),
            ],
            trips=[{"trip_id": "trip-cm", "kind": "trip", "asset_ids": ["CM-1/L0/001", "CM-2/L0/001"]}],
            previews={
                "preview_0001.jpg": _make_jpeg_with_metadata(71, (1080, 810)),
                "preview_0002.jpg": _make_jpeg_with_metadata(72, (1080, 810)),
            },
        )
        res_cm = phone_pack.build_pack("triage-p14-cross-month", media_root=self.media_root)
        self.assertTrue(res_cm["ok"], res_cm)
        self.assertEqual(res_cm["pack"]["title"], "11 月 29 日到 12 月 4 日")

        _write_synthetic_batch(
            self.media_root,
            "triage-p14-only-shot",
            items=[
                _make_batch_item(
                    "SHOT-ONLY/L0/001",
                    trip_id=None,
                    is_screenshot=True,
                    model_allowed=False,
                    preview_filename="preview_0001.jpg",
                ),
            ],
            trips=[],
            previews={"preview_0001.jpg": _make_jpeg_with_metadata(73, (1080, 810))},
        )
        res_only_shot = phone_pack.build_pack("triage-p14-only-shot", media_root=self.media_root)
        self.assertFalse(res_only_shot["ok"])
        self.assertEqual(res_only_shot["code"], "no_packable_items")

    def test_reencode_preview_pair_narrow_exceptions_and_redacted_warning(self) -> None:
        phone_pack = self._import_mod()
        secret_stem = "SECRET-ASSET-PACK999"
        bad_path = self.media_root / f"{secret_stem}-bad.jpg"
        bad_path.write_bytes(b"definitely-not-an-image")
        full_jpeg = _make_jpeg_with_metadata(11, (800, 600), noisy=True)
        trunc_path = self.media_root / f"{secret_stem}-trunc.jpg"
        trunc_path.write_bytes(full_jpeg[: max(32, len(full_jpeg) // 3)])

        for label, path, expected_exc in (
            ("bad_format", bad_path, "UnidentifiedImageError"),
            ("truncated_jpeg", trunc_path, "OSError"),
        ):
            with self.subTest(case=label):
                with self.assertLogs(phone_pack.__name__, level="WARNING") as cm:
                    self.assertIsNone(phone_pack._reencode_preview_pair(path))
                joined = "\n".join(cm.output)
                self.assertIn(expected_exc, joined)
                self.assertNotIn(secret_stem, joined)
                self.assertNotIn(path.name, joined)
                self.assertNotIn(str(self.media_root), joined)

        with mock.patch("intake.phone_pack.Image.open", side_effect=RuntimeError("unexpected-bug")):
            with self.assertRaises(RuntimeError):
                phone_pack._reencode_preview_pair(bad_path)

        # Caller still marks unreadable preview as preview_unreadable.
        items = [
            _make_batch_item(
                "SECRET-CALLER-BAD/L0/001",
                trip_id="trip-bad",
                preview_filename="preview_0001.jpg",
            ),
            _make_batch_item(
                "SECRET-CALLER-OK/L0/001",
                trip_id="trip-bad",
                preview_filename="preview_0002.jpg",
            ),
        ]
        _write_synthetic_batch(
            self.media_root,
            "triage-bad-decode-log",
            items=items,
            trips=[{"trip_id": "trip-bad", "kind": "trip", "asset_ids": ["SECRET-CALLER-BAD/L0/001", "SECRET-CALLER-OK/L0/001"]}],
            previews={
                "preview_0001.jpg": b"not-a-valid-jpeg",
                "preview_0002.jpg": _make_jpeg_with_metadata(12, (800, 600)),
            },
        )
        with self.assertLogs(phone_pack.__name__, level="WARNING") as cm:
            res = phone_pack.build_pack("triage-bad-decode-log", media_root=self.media_root)
        self.assertTrue(res["ok"], res)
        self.assertIn("preview_unreadable", {i["code"] for i in res["issues"]})
        joined = "\n".join(cm.output)
        self.assertIn("UnidentifiedImageError", joined)
        self.assertNotIn("preview_0001.jpg", joined)
        self.assertNotIn("SECRET-CALLER-BAD", joined)
        self.assertNotIn(str(self.media_root), joined)

    def test_unit_b_similarity_groups_assign_group_key_to_non_dup_and_folder_pack_no_leak(self) -> None:
        phone_pack = self._import_mod()
        from intake import photos_folder, photos_triage

        # 1) Similarity groups:
        #    Group A (burst-A): 3 photos -> 1 dup keeper, 1 dup cut, 1 non-dup kept (group="none", SAME groupKey!)
        #    Group B (burst-B): 2 photos -> both non-dup kept (group="none", share second groupKey!)
        #    Standalone: 1 photo -> group="none", groupKey=None
        id_a1, id_a2, id_a3 = "SIM-A1/L0/001", "SIM-A2/L0/001", "SIM-A3/L0/001"
        id_b1, id_b2 = "SIM-B1/L0/001", "SIM-B2/L0/001"
        id_solo = "SIM-SOLO/L0/001"
        items = [
            {**_make_batch_item(id_a1, trip_id="trip-sim", preview_filename="preview_0001.jpg", creation_date="2026-12-28T10:00:00+08:00"), "burstIdentifier": "burst-A"},
            {**_make_batch_item(id_a2, trip_id="trip-sim", preview_filename="preview_0002.jpg", creation_date="2026-12-28T10:00:01+08:00", suggested_tier=footage_tiers.TIER_CUT, reason_code="duplicate", keep_asset_id=id_a1), "burstIdentifier": "burst-A"},
            {**_make_batch_item(id_a3, trip_id="trip-sim", preview_filename="preview_0003.jpg", creation_date="2026-12-28T10:00:02+08:00"), "burstIdentifier": "burst-A"},
            {**_make_batch_item(id_b1, trip_id="trip-sim", preview_filename="preview_0004.jpg", creation_date="2026-12-28T10:10:00+08:00"), "burstIdentifier": "burst-B"},
            {**_make_batch_item(id_b2, trip_id="trip-sim", preview_filename="preview_0005.jpg", creation_date="2026-12-28T10:10:01+08:00"), "burstIdentifier": "burst-B"},
            _make_batch_item(id_solo, trip_id="trip-sim", preview_filename="preview_0006.jpg", creation_date="2026-12-28T10:30:00+08:00"),
        ]
        _write_synthetic_batch(
            self.media_root,
            "triage-sim-gkey",
            items=items,
            trips=[{"trip_id": "trip-sim", "kind": "trip", "asset_ids": [id_a1, id_a2, id_a3, id_b1, id_b2, id_solo]}],
            previews={f"preview_{i:04d}.jpg": _make_jpeg_with_metadata(20 + i, (960, 720)) for i in range(1, 7)},
        )
        res = phone_pack.build_pack("triage-sim-gkey", trip_id="trip-sim", media_root=self.media_root)
        self.assertTrue(res["ok"], res)
        out = res["pack"]["items"]
        self.assertEqual(out[0]["group"], "dup")
        self.assertEqual(out[1]["group"], "dup")
        self.assertEqual(out[2]["group"], "none")
        self.assertIsNone(out[2]["keepItemId"])
        self.assertIsNotNone(out[0]["groupKey"])
        self.assertEqual(out[0]["groupKey"], out[1]["groupKey"])
        self.assertEqual(out[0]["groupKey"], out[2]["groupKey"])

        self.assertEqual(out[3]["group"], "none")
        self.assertEqual(out[4]["group"], "none")
        self.assertIsNone(out[3]["keepItemId"])
        self.assertIsNone(out[4]["keepItemId"])
        self.assertIsNotNone(out[3]["groupKey"])
        self.assertEqual(out[3]["groupKey"], out[4]["groupKey"])
        self.assertNotEqual(out[3]["groupKey"], out[0]["groupKey"])

        self.assertEqual(out[5]["group"], "none")
        self.assertIsNone(out[5]["groupKey"])

        distinct_gkeys = {it["groupKey"] for it in out if it["groupKey"] is not None}
        self.assertEqual(len(distinct_gkeys), 2)

        # 2) Folder batch packing: uses batch title, writes sourceKind to mapping, never leaks sourcePaths or folder IDs.
        src_folder = Path(self._tmp.name) / "私密旅行目录"
        src_folder.mkdir()
        p1 = src_folder / "shot_01.jpg"
        p1.write_bytes(_make_jpeg_with_metadata(81, (960, 720)))
        scan = photos_folder.scan_photo_folder(
            src_folder,
            title="海边合集",
            media_root=self.media_root,
            free_bytes_fn=lambda _: 50 * 1024**3,
            batch_id="triage-folder-pack-1",
        )
        self.assertTrue(scan["ok"], scan)
        f_pack = phone_pack.build_pack("triage-folder-pack-1", media_root=self.media_root)
        self.assertTrue(f_pack["ok"], f_pack)
        self.assertEqual(f_pack["pack"]["title"], "海边合集")
        self.assertEqual(f_pack["pack"]["sourceKind"], photos_triage.SOURCE_KIND_FOLDER)
        blob = json.dumps(f_pack["pack"], ensure_ascii=False)
        for secret in (str(src_folder), "私密旅行目录", "shot_01.jpg", "folder:sha256:"):
            self.assertNotIn(secret, blob)
            self.assertNotIn(secret, f_pack["message"])
        mapping = json.loads(Path(f_pack["mappingFile"]).read_text(encoding="utf-8"))
        self.assertEqual(mapping["sourceKind"], photos_triage.SOURCE_KIND_FOLDER)

    def test_clean_info_relative_paths(self):
        phone_pack = self._import_mod()
        allowed = ["2026/12/31", "2/14", "和/或", "km/h", "www.example.com"]
        self.assertEqual(phone_pack.clean_info(allowed), allowed)
        self.assertEqual(phone_pack.clean_info(["https://example.com", "https://example.com/a/b"]), [])
        for value in ("路/私有/文件", "相册/IMG_1.jpg", "2026/私有/31"):
            with self.subTest(value=value):
                self.assertEqual(phone_pack.clean_info(["文字：前面 " + value + " 后面"]),
                                 ["文字：没有抄录"])

    def test_r4_four_tier_wire_mapping_never_emits_keep(self) -> None:
        """Ruling 3: four-tier batch packs good/fine/cold/cut and uses cold (never keep) for unreadable/screenshot."""
        phone_pack = self._import_mod()
        items = [
            _make_batch_item("R4-BEST", trip_id="trip-r4", preview_filename="preview_0001.jpg", suggested_tier="完美", detail="逆光好看"),
            _make_batch_item("R4-GOOD", trip_id="trip-r4", preview_filename="preview_0002.jpg", suggested_tier="不错", detail="可用配图"),
            _make_batch_item("R4-COLD", trip_id="trip-r4", preview_filename="preview_0003.jpg", suggested_tier="冷处理", detail="暂无用处"),
            _make_batch_item("R4-CUT", trip_id="trip-r4", preview_filename="preview_0004.jpg", suggested_tier="删除", detail="闭眼救不回"),
            _make_batch_item("R4-UNREAD", trip_id="trip-r4", preview_filename="preview_0005.jpg", suggested_tier="删除", preview_ok=False),
            _make_batch_item("R4-FAV", trip_id="trip-r4", preview_filename="preview_0006.jpg", suggested_tier="完美", detail="你收藏过"),
        ]
        meal = {"place": "厨老家社区厨房", "text": ["厨老家社区厨房"], "place_why": "餐盘上的字"}
        items[0].update(place="", info=meal)
        items[1].update(place="香港", info=meal)
        items[2].update(place="", info={"place": "屯门站", "text": ["屯门站"], "place_why": "站牌上的字"})
        items[3].update(dest="info_del", info={"place": "操场", "event": "运动会",
                          "text": ["密码：秘密", "路/私有/文件", "123456789012345"], "numbers": ["2026"]})
        items[5].update(priorSource="你收藏过", place="", info={
            "place": "青禾创新谷", "text": ["青禾创新谷"], "place_why": "白色大理石景石写有青禾创新谷",
        })
        bdir = _write_synthetic_batch(
            self.media_root,
            "triage-r4-pack",
            items=items,
            trips=[{"trip_id": "trip-r4", "kind": "trip", "asset_ids": [it["localIdentifier"] for it in items]}],
            model_name="gemini-helium-high",
            previews={f"preview_{i:04d}.jpg": _make_jpeg_with_metadata(40 + i, (960, 720)) for i in (1, 2, 3, 4, 6)},
        )
        bjson = json.loads((bdir / "batch.json").read_text(encoding="utf-8"))
        bjson["judgePromptVersion"] = "r4"
        (bdir / "batch.json").write_text(json.dumps(bjson, ensure_ascii=False), encoding="utf-8")

        res = phone_pack.build_pack("triage-r4-pack", trip_id="trip-r4", media_root=self.media_root)
        self.assertTrue(res["ok"], res)
        tiers = [it["tier"] for it in res["pack"]["items"]]
        self.assertEqual(tiers, ["good", "fine", "cold", "cut", "cold", "good"])
        self.assertNotIn("keep", tiers)
        self.assertEqual(res["counts"], {"cut": 1, "cold": 2, "fine": 1, "good": 2, "total": 6})
        self.assertEqual(res["pack"]["items"][5]["reasonText"], "你收藏过")
        # Also passes phone_port strict validation!
        from intake import phone_port
        norm_pack, _ = phone_port.validate_photo_batch_payload(res["pack"])
        self.assertEqual([it["tier"] for it in norm_pack["items"]], tiers)
        mapping = json.loads(Path(res["mappingFile"]).read_text(encoding="utf-8"))
        self.assertEqual(mapping["tierMode"], "four")
        self.assertEqual([it["naming"]["place"] for it in norm_pack["items"][:3]], ["", "香港", "屯门站"])
        self.assertEqual(norm_pack["items"][5]["naming"]["place"], "青禾创新谷")
        row = norm_pack["items"][3]
        self.assertIsNone(row["naming"]["seq"])
        self.assertEqual(phone_pack.clean_info(["密码：测试", "文字：/tmp/demo", "号码：" + "1" * 15]),
                         ["密码：没有抄录", "号码：没有抄录"])
        self.assertEqual(phone_pack.clean_info(["字" * 201]), ["字" * 200, "字"])
        self.assertEqual(len(phone_pack.clean_info(["项目：内容"] * 41)), 40)
        self.assertEqual(row["naming"]["place"], "操场")
        self.assertEqual(row["naming"]["event"], "运动会")
        self.assertEqual(row["dest"], "info_del")
        self.assertEqual(row["info"], ["文字：没有抄录", "文字：没有抄录", "文字：没有抄录", "号码：2026"])
        self.assertEqual(phone_port.validate_photo_batch_payload(res["pack"])[1], res["digest"])
        legacy = phone_port._strip_naming_fields(norm_pack)
        self.assertTrue(all(not {"info", "dest", "naming"}.intersection(i) for i in legacy["items"]))
        self.assertNotEqual(phone_port.validate_photo_batch_payload(legacy)[1], res["digest"])

    def test_r3_pack_missing_and_corrupt_archive(self) -> None:
        from unittest.mock import patch
        from intake import photos_viewing

        phone_pack = self._import_mod()
        mod = photos_viewing._load_rulebook_module()
        current = self.media_root / "rules.json"
        current.write_bytes(mod.RULES_PATH.read_bytes())
        item = _make_batch_item(
            "R4-FULL",
            trip_id="trip-meta",
            creation_date="2026-10-02T16:30:00Z",
            preview_filename="preview_0001.jpg",
            suggested_tier="完美",
            detail="光影好看",
        )
        item["rule"] = "完1"
        bdir_old_ed = _write_synthetic_batch(
            self.media_root,
            "triage-r3-meta",
            items=[item],
            trips=[{"trip_id": "trip-meta", "kind": "trip", "asset_ids": ["R4-FULL"]}],
            model_name="gemini-helium-high",
            previews={"preview_0001.jpg": b"preview"},
        )
        bjson_r3 = json.loads((bdir_old_ed / "batch.json").read_text(encoding="utf-8"))
        bjson_r3["judgePromptVersion"] = "r3"
        (bdir_old_ed / "batch.json").write_text(json.dumps(bjson_r3, ensure_ascii=False), encoding="utf-8")
        with patch.object(mod, "RULES_PATH", current):
            res_r3 = phone_pack.build_pack("triage-r3-meta", trip_id="trip-meta", media_root=self.media_root)
            self.assertTrue(res_r3["ok"], res_r3)
            r3_item = res_r3["pack"]["items"][0]
            self.assertEqual(r3_item["ruleId"], "完1")
            self.assertEqual(r3_item["ruleEdition"], 3)
            self.assertNotIn("ruleText", r3_item)

            current.with_name("rules-r3.json").write_text("{", encoding="utf-8")
            with self.assertRaises(json.JSONDecodeError):
                phone_pack.build_pack("triage-r3-meta", trip_id="trip-meta", media_root=self.media_root)

    def test_r4_rule_and_event_fields_and_three_tier_unchanged(self) -> None:
        phone_pack = self._import_mod()
        from intake import phone_port, photos_viewing

        rulebook_mod = photos_viewing._load_rulebook_module()
        book = rulebook_mod.load_rulebook()
        rules_by_id = {r["id"]: r for g in book["groups"] for r in g["rules"]}
        cur_edition = book["edition"]

        # 1. Four-tier batch: full fields, UTC+8 rollover, program-written rules, no place, coord place,
        #    no creationDate, overlong event, unknown rule, overlong ruleId.
        items = [
            {
                **_make_batch_item(
                    "R4-FULL",
                    trip_id="trip-meta",
                    creation_date="2026-10-02T16:30:00Z",  # UTC+8 -> 2026-10-03 00:30
                    preview_filename="preview_0001.jpg",
                    suggested_tier="完美",
                    detail="光影好看",
                ),
                "rule": "完1",
                "place": "大鹏",
            },
            {
                **_make_batch_item(
                    "R4-FAV-RULE",
                    trip_id="trip-meta",
                    creation_date="2026-10-03T09:00:00+08:00",
                    preview_filename="preview_0002.jpg",
                    suggested_tier="完美",
                    detail="你收藏过",
                ),
                "priorSource": "你收藏过",
                "rule": "完2",
                "place": "",
            },
            {
                **_make_batch_item(
                    "R4-ALBUM-RULE",
                    trip_id="trip-meta",
                    creation_date="2026-10-03T10:00:00+08:00",
                    preview_filename="preview_0003.jpg",
                    suggested_tier="不错",
                    detail="你修过或发过",
                ),
                "priorSource": "你修过或发过",
                "rule": "好3",
                "place": "22.5431, 114.0579",  # coordinates stripped -> date only
            },
            {
                **_make_batch_item(
                    "R4-NO-TIME",
                    trip_id="trip-meta",
                    creation_date=None,
                    preview_filename="preview_0004.jpg",
                    suggested_tier="删除",
                    detail="重复",
                ),
                "rule": "删3",
                "place": "大鹏",
            },
            {
                **_make_batch_item(
                    "R4-LONG-EVENT",
                    trip_id="trip-meta",
                    creation_date="2026-10-03T11:00:00+08:00",
                    preview_filename="preview_0005.jpg",
                    suggested_tier="删除",
                    detail="整组不合格",
                ),
                "rule": "删4",
                "place": "一个特别长特别长特别长特别长特别长的海边景区分区名",
            },
            {
                **_make_batch_item(
                    "R4-BAD-RULE",
                    trip_id="trip-meta",
                    creation_date="2026-10-03T12:00:00+08:00",
                    preview_filename="preview_0006.jpg",
                    suggested_tier="冷处理",
                    detail="一般",
                ),
                "rule": "不存在",
                "place": "操场",
            },
        ]
        previews = {f"preview_{i:04d}.jpg": _make_jpeg_with_metadata(100 + i, (960, 720)) for i in range(1, 7)}
        bdir = _write_synthetic_batch(
            self.media_root,
            "triage-r4-meta",
            items=items,
            trips=[{"trip_id": "trip-meta", "kind": "trip", "asset_ids": [it["localIdentifier"] for it in items]}],
            model_name="gemini-helium-high",
            previews=previews,
        )
        bjson = json.loads((bdir / "batch.json").read_text(encoding="utf-8"))
        bjson["judgePromptVersion"] = f"r{cur_edition}"
        (bdir / "batch.json").write_text(json.dumps(bjson, ensure_ascii=False), encoding="utf-8")

        res = phone_pack.build_pack("triage-r4-meta", trip_id="trip-meta", media_root=self.media_root)
        self.assertTrue(res["ok"], res)
        norm_pack, port_digest = phone_port.validate_photo_batch_payload(res["pack"])
        self.assertEqual(port_digest, res["digest"])
        p_items = norm_pack["items"]

        # Full item with UTC+8 date + place
        self.assertEqual(p_items[0]["ruleId"], "完1")
        self.assertEqual(p_items[0]["ruleEdition"], cur_edition)
        self.assertEqual(p_items[0]["ruleText"], f"{rules_by_id['完1']['title']}：{rules_by_id['完1']['body']}")
        self.assertEqual(p_items[0]["event"], "10 月 3 日 大鹏")

        # Program-written 完2 & no place -> date only
        self.assertEqual(p_items[1]["ruleId"], "完2")
        self.assertEqual(p_items[1]["ruleEdition"], cur_edition)
        self.assertEqual(p_items[1]["ruleText"], f"{rules_by_id['完2']['title']}：{rules_by_id['完2']['body']}")
        self.assertEqual(p_items[1]["event"], "10 月 3 日")

        # Program-written 好3 & coordinate place -> date only
        self.assertEqual(p_items[2]["ruleId"], "好3")
        self.assertEqual(p_items[2]["ruleEdition"], cur_edition)
        self.assertEqual(p_items[2]["event"], "10 月 3 日")

        # Program-written 删3 & no creationDate -> no event
        self.assertEqual(p_items[3]["ruleId"], "删3")
        self.assertEqual(p_items[3]["ruleEdition"], cur_edition)
        self.assertNotIn("event", p_items[3])

        # Program-written 删4 & overlong event -> drops place, keeps date
        self.assertEqual(p_items[4]["ruleId"], "删4")
        self.assertEqual(p_items[4]["ruleEdition"], cur_edition)
        self.assertEqual(p_items[4]["event"], "10 月 3 日")

        # Unknown rule -> no ruleId/ruleEdition/ruleText, still keeps event
        self.assertNotIn("ruleId", p_items[5])
        self.assertNotIn("ruleEdition", p_items[5])
        self.assertNotIn("ruleText", p_items[5])
        self.assertEqual(p_items[5]["event"], "10 月 3 日 操场")

        # 3. Overlong ruleText (>120 chars): falls back to title only!
        long_book = json.loads(json.dumps(book, ensure_ascii=False))
        for g in long_book["groups"]:
            for r in g["rules"]:
                if r["id"] == "完1":
                    r["body"] = "很长的规矩正文说明" * 20
        with mock.patch.object(rulebook_mod, "load_rulebook", return_value=long_book):
            res_long = phone_pack.build_pack("triage-r4-meta", trip_id="trip-meta", media_root=self.media_root)
        self.assertTrue(res_long["ok"], res_long)
        self.assertEqual(res_long["pack"]["items"][0]["ruleText"], rules_by_id["完1"]["title"])

        # 4. Old three-tier batch: payload & digest completely unchanged even when rule/place/creationDate present!
        v13_with_meta = [{
            **_make_batch_item(
                "V13-ITEM",
                trip_id="trip-v13",
                creation_date="2026-10-03T08:00:00+08:00",
                preview_filename="preview_0001.jpg",
                suggested_tier=footage_tiers.TIER_BEST,
                detail="画面通透",
            ),
            "rule": "完1",
            "place": "大鹏",
        }]
        v13_plain = [_make_batch_item(
            "V13-ITEM",
            trip_id="trip-v13",
            creation_date="2026-10-03T08:00:00+08:00",
            preview_filename="preview_0001.jpg",
            suggested_tier=footage_tiers.TIER_BEST,
            detail="画面通透",
        )]
        bdir_v13a = _write_synthetic_batch(
            self.media_root, "triage-v13-meta-a", items=v13_with_meta,
            trips=[{"trip_id": "trip-v13", "kind": "trip", "asset_ids": ["V13-ITEM"]}],
            model_name="gemini-helium-high", previews={"preview_0001.jpg": previews["preview_0001.jpg"]},
        )
        bdir_v13b = _write_synthetic_batch(
            self.media_root, "triage-v13-meta-b", items=v13_plain,
            trips=[{"trip_id": "trip-v13", "kind": "trip", "asset_ids": ["V13-ITEM"]}],
            model_name="gemini-helium-high", previews={"preview_0001.jpg": previews["preview_0001.jpg"]},
        )
        for bd in (bdir_v13a, bdir_v13b):
            bj = json.loads((bd / "batch.json").read_text(encoding="utf-8"))
            bj["judgePromptVersion"] = "v1.3"
            (bd / "batch.json").write_text(json.dumps(bj, ensure_ascii=False), encoding="utf-8")
        res_v13a = phone_pack.build_pack("triage-v13-meta-a", trip_id="trip-v13", media_root=self.media_root)
        res_v13b = phone_pack.build_pack("triage-v13-meta-b", trip_id="trip-v13", media_root=self.media_root)
        self.assertTrue(res_v13a["ok"] and res_v13b["ok"])
        v13_item = res_v13a["pack"]["items"][0]
        self.assertEqual(set(v13_item.keys()), EXPECTED_ITEM_KEYS)
        for k in ("ruleId", "ruleEdition", "ruleText", "event"):
            self.assertNotIn(k, v13_item)
        # Strip random IDs to prove payload content is identical.
        a_norm = {k: v for k, v in v13_item.items() if k != "itemId"}
        b_norm = {k: v for k, v in res_v13b["pack"]["items"][0].items() if k != "itemId"}
        self.assertEqual(a_norm, b_norm)

        # 5. phone_port validation rules: ruleEdition/ruleText require ruleId, and bounds are enforced.
        from studio.script_sheet.desk_port import DeskRefused

        def _mut_item(updates: dict[str, Any], remove: tuple[str, ...] = ()) -> dict[str, Any]:
            p = json.loads(json.dumps(norm_pack, ensure_ascii=False))
            for k in remove:
                p["items"][0].pop(k, None)
            p["items"][0].update(updates)
            return p

        for bad_pack in (
            _mut_item({"ruleEdition": 4}, remove=("ruleId", "ruleText")),
            _mut_item({"ruleText": "说明"}, remove=("ruleId", "ruleEdition")),
            _mut_item({"ruleEdition": 0}),
            _mut_item({"ruleEdition": True}),
            _mut_item({"ruleId": "五字超长了"}),
            _mut_item({"ruleText": "长" * 121}),
            _mut_item({"event": "长" * 31}),
        ):
            with self.assertRaises(DeskRefused):
                phone_port.validate_photo_batch_payload(bad_pack)

    def test_r5_info_never_leaks_into_phone_pack_output(self) -> None:
        """r5 info must stay in local batch files only; phone_pack output & mapping must contain zero info content."""
        phone_pack = self._import_mod()
        from intake import phone_port

        secret_tokens = [
            "CANARY_SCENE_X9",
            "CANARY_PLACE_WHY_Z2",
            "CANARY_SIGN_TEXT_Q7",
            "CANARY_BIB_99881",
            "CANARY_ADDR_ROAD_88",
            "CANARY_PERSON_NAME_WANG",
            "CANARY_LOOK_JACKET",
            "CANARY_OBJ_MEDAL",
            "CANARY_EVENT_RALLY",
            "CANARY_NOTE_PRIVATE",
        ]
        items = [
            {
                **_make_batch_item(
                    "R5-INFO-1",
                    trip_id="trip-r5-info",
                    creation_date="2026-12-31T09:00:00+08:00",
                    preview_filename="preview_0001.jpg",
                    suggested_tier="不错",
                    detail="光影自然适合配图",
                ),
                "rule": "好1",
                "place": "大鹏",
                "picture": "海边栈道散步",
                "info": {
                    "scene": "CANARY_SCENE_X9",
                    "place": "大鹏湾",
                    "place_why": "CANARY_PLACE_WHY_Z2",
                    "text": ["CANARY_SIGN_TEXT_Q7"],
                    "numbers": ["CANARY_BIB_99881"],
                    "address": "CANARY_ADDR_ROAD_88",
                    "people": [
                        {
                            "where": "画面中央",
                            "look": "CANARY_LOOK_JACKET",
                            "doing": "挥手",
                            "face": "微笑",
                            "name": "CANARY_PERSON_NAME_WANG",
                            "is_main": True,
                        }
                    ],
                    "count": "1人",
                    "objects": ["CANARY_OBJ_MEDAL"],
                    "time_hint": "上午晴",
                    "event": "CANARY_EVENT_RALLY",
                    "use": "配图",
                    "note": "CANARY_NOTE_PRIVATE",
                },
                "infoTruncated": True,
            },
        ]
        previews = {"preview_0001.jpg": _make_jpeg_with_metadata(201, (960, 720))}
        bdir = _write_synthetic_batch(
            self.media_root,
            "triage-r5-info-leak",
            items=items,
            trips=[{"trip_id": "trip-r5-info", "kind": "trip", "asset_ids": ["R5-INFO-1"]}],
            model_name="gemini-helium-high",
            previews=previews,
        )
        bjson = json.loads((bdir / "batch.json").read_text(encoding="utf-8"))
        bjson["judgePromptVersion"] = "r5"
        (bdir / "batch.json").write_text(json.dumps(bjson, ensure_ascii=False), encoding="utf-8")

        res = phone_pack.build_pack("triage-r5-info-leak", trip_id="trip-r5-info", media_root=self.media_root)
        self.assertTrue(res["ok"], res)
        norm_pack, port_digest = phone_port.validate_photo_batch_payload(res["pack"])
        self.assertEqual(port_digest, res["digest"])
        pack_blob = json.dumps(norm_pack, ensure_ascii=False)
        raw_pack_blob = json.dumps(res["pack"], ensure_ascii=False)
        mapping_blob = Path(res["mappingFile"]).read_text(encoding="utf-8")
        for p_item in res["pack"]["items"]:
            self.assertNotIn("info", p_item)
            self.assertNotIn("infoTruncated", p_item)
        for token in secret_tokens:
            self.assertNotIn(token, pack_blob)
            self.assertNotIn(token, raw_pack_blob)
            self.assertNotIn(token, mapping_blob)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import jsonschema
from PIL import Image
from PIL.TiffImagePlugin import IFDRational


SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
SCHEMA = SYSTEM / "schemas" / "media-manifest.schema.json"
sys.path.insert(0, str(SCRIPTS))


def load_scanner():
    source = SCRIPTS / "media_ops/scan_media_manifest.py"
    spec = importlib.util.spec_from_file_location("scan_media_manifest_contract", source)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load scanner: {source}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scanner = load_scanner()

import constants
import media
from media_ops.rename_media_file import raw_associated_group_for


def save_image(path: Path, *, gps: bool = False) -> None:
    image = Image.new("RGB", (12, 8), (10, 20, 30))
    if not gps:
        image.save(path, format="PNG")
        return
    exif = Image.Exif()
    exif[305] = "Test Editor 1.0"
    exif[34665] = {36867: "2024:02:29 23:45:10", 36881: "-03:30"}
    exif[34853] = {
        1: "N",
        2: (IFDRational(37, 1), IFDRational(30, 1), IFDRational(0, 1)),
        3: "W",
        4: (IFDRational(122, 1), IFDRational(15, 1), IFDRational(0, 1)),
        5: 0,
        6: IFDRational(12, 1),
    }
    image.save(path, format="JPEG", exif=exif.tobytes())


def only_item(manifest: dict[str, object], filename: str) -> dict[str, object]:
    items = [item for item in manifest["items"] if item["filename"] == filename]
    if len(items) != 1:
        raise AssertionError(f"expected one item for {filename}, got {items}")
    return items[0]


class MediaManifestContractTests(unittest.TestCase):
    def test_local_exif_identity_and_video_container_clock(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"local.jpg"
            tags = Image.Exif()
            tags[36867] = "2026:05:14 12:13:14"
            Image.new("RGB", (8, 8)).save(path, exif=tags)
            first = only_item(scanner.scan_project(tmp), path.name)
            self.assertEqual(first["captured_local"], "2026-05-14T12:13:14")
            self.assertEqual(first["timeSource"], "exif_local")
            self.assertIsNone(first["captured_at"])
            path = path.rename(path.with_name("new.jpg"))
            again = only_item(scanner.scan_project(tmp), path.name)
            self.assertEqual(first["assetId"], again["assetId"])
            tags = {"creation_time": "2026-05-14T02:13:14Z"}
            with patch.object(media, "ffprobe_json", return_value={"format": {"tags": tags}}):
                info = media.video_info(Path(tmp)/"part.mp4")
                self.assertEqual((info["timeSource"], info["captured_local"]),
                                 ("file_created", "2026-05-14T02:13:14"))
                tags["com.apple.quicktime.creationdate"] = "2026-05-14T12:13:14+1000"
                self.assertEqual(media.video_info(path)["captured_at"], "2026-05-14T12:13:14+10:00")

    def test_pair_id_across_folders_missing_motion_and_livp(self):
        from intake.plan_inbox_batches import build_units
        from media_ops.media_delete_recommendations import generate_delete_recommendations
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": tmp+"/media"}):
            root = Path(tmp)/"card"
            (root/"video").mkdir(parents=True)
            def save_live(filename, pair):
                tags = Image.Exif()
                value = pair.encode()+b"\0"
                tags[37500] = (b"Apple iOS\0\0\1MM" + struct.pack(">HHHII", 1, 17, 2, len(value), 32)
                               + bytes(4) + value)
                tags[36867] = "2026:05:14 12:13:14"
                Image.new("RGB", (10, 10)).save(root/filename, exif=tags)
            pair = "12345678-1234-1234-1234-123456789abc"
            save_live("a.jpg", pair)
            save_live("b.jpg", "22345678-1234-1234-1234-123456789abc")
            (root/"video/other.MOV").write_bytes(b"motion")
            for name in ("clip.mp4", "clip.LRV", "GH010012.MP4", "GH020012.MP4"):
                (root/name).write_bytes(b"small")
            with zipfile.ZipFile(root/"pack.livp", "w") as z:
                z.writestr("still.jpg", b"test")
                z.writestr("moving.mov", b"video")
            def info(path):
                return {"duration_sec": 0.1, "content_identifier": pair if path.name=="other.MOV" else None}
            with patch.object(scanner, "video_info", side_effect=info):
                manifest = scanner.scan_folder(root)
            rows = manifest["items"]
            self.assertEqual(only_item(manifest, "b.jpg")["live_photo_status"], "missing_motion")
            groups = [{i["filename"] for i in u["items"]} for u in build_units(rows)]
            for names in ({"a.jpg","other.MOV"}, {"clip.mp4","clip.LRV"}, {"still.jpg","moving.mov"},
                          {"GH010012.MP4","GH020012.MP4"}):
                self.assertIn(names, groups)
            self.assertTrue((root/"pack.livp").is_file())
            self.assertFalse((root/"still.jpg").exists())
            self.assertEqual(generate_delete_recommendations(manifest), [])
            jsonschema.validate(manifest, json.loads(SCHEMA.read_text()))

    def test_capture_and_software_survive_manifest_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            image = project / "original.jpg"
            save_image(image, gps=True)
            scanner.scan_project(str(project))
            manifest = media.load_manifest(project)
            item = only_item(manifest, image.name)
            self.assertEqual(item["captured_at"], "2024-02-29T23:45:10-03:30")
            self.assertEqual(item["timeSource"], "exif")
            self.assertEqual(item["software"], "Test Editor 1.0")
            self.assertEqual(item["gps_longitude"], -122.25)
            self.assertEqual(item["media_id"], media.media_id(image.name))
            jsonschema.validate(manifest, json.loads(SCHEMA.read_text(encoding="utf-8")))

    def test_unknown_time_never_uses_import_or_modification_time(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            save_image(project / "plain.png")
            (project / "bad.jpg").write_bytes(b"broken")
            for filename, offset in [("missing.jpg", None), ("invalid.jpg", "+25:77")]:
                tags = Image.Exif()
                tags[36867] = "2024:01:01 12:00:00"
                if offset:
                    tags[36881] = offset
                tags[305] = "Test Editor"
                Image.new("RGB", (2, 2)).save(project / filename, exif=tags)
            manifest = scanner.scan_project(str(project))
            for name in ("plain.png", "bad.jpg", "missing.jpg", "invalid.jpg"):
                with self.subTest(name=name):
                    item = only_item(manifest, name)
                    self.assertIsNone(item["captured_at"])
                    if name in ("missing.jpg", "invalid.jpg"):
                        self.assertEqual(item["captured_local"], "2024-01-01T12:00:00")
                        self.assertEqual(item["timeSource"], "exif_local")
                    else:
                        self.assertEqual(item["timeSource"], "unknown")
            self.assertEqual(only_item(manifest, "invalid.jpg")["software"], "Test Editor")
            self.assertEqual(only_item(manifest, "bad.jpg")["image_health"], "malformed")

    def test_identity_follows_prior_id_across_rename_and_content_change(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "original.jpg"
            save_image(image, gps=True)
            first = media.media_identity(image, "camera-a")
            self.assertEqual(first["source"], "camera-a")
            self.assertEqual(first["sha256"], hashlib.sha256(image.read_bytes()).hexdigest())
            self.assertNotEqual(first["assetId"], first["sha256"])
            self.assertNotEqual(first["assetId"], media.media_identity(image, "camera-b")["assetId"])
            renamed = image.rename(image.with_name("renamed.jpg"))
            save_image(renamed)
            changed = media.media_identity(renamed, "camera-a", priorId=first["assetId"])
            self.assertEqual(changed["assetId"], first["assetId"])
            self.assertNotEqual(changed["sha256"], first["sha256"])

    def test_identity_errors_distinguish_unreadable_and_ambiguous(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "missing.jpg"
            with self.assertRaises(ValueError) as failure:
                media.media_identity(image, "camera")
            self.assertEqual((failure.exception.status, failure.exception.code), (422, "invalid_metadata"))
            self.assertIsInstance(failure.exception.__cause__, FileNotFoundError)
            save_image(image)
            with self.assertRaises(ValueError) as failure:
                media.media_identity(image, "camera", priorId=["one", "two"])
            self.assertEqual((failure.exception.status, failure.exception.code), (409, "identity_ambiguous"))

    def test_raw_group_scan_includes_mixed_case_proxy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            members = {project / ("clip" + ext) for ext in (".OsV", ".LRf", ".InSv", ".lRv")}
            for path in members:
                path.write_bytes(b"test video")
            proxy = project / "clip.lRv"
            with patch.object(scanner, "video_info", return_value={}):
                manifest = scanner.scan_project(str(project))
            self.assertEqual({item["filename"] for item in manifest["items"]}, {p.name for p in members})
            self.assertEqual(set(raw_associated_group_for(proxy)), members)
            self.assertTrue(all(media.is_raw360_path(p) for p in members))
            self.assertEqual(only_item(manifest, proxy.name)["source_type"], "360相机原始组")
            jsonschema.validate(manifest, json.loads(SCHEMA.read_text(encoding="utf-8")))
            self.assertIn(".lrv", constants.PROHIBITED_SUFFIXES)
            self.assertNotIn(".lrv", constants.JIANYING_ROUGHCUT_VIDEO_EXTS)

    def test_valid_image_reports_content_hash_and_explicit_health(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            image = project / "valid.png"
            save_image(image)

            manifest = scanner.scan_project(str(project))
            item = only_item(manifest, image.name)

            self.assertEqual(item["sha256"], hashlib.sha256(image.read_bytes()).hexdigest())
            self.assertTrue(item["image_readable"])
            self.assertEqual(item["image_health"], "healthy")
            self.assertIsNone(item["image_health_reason"])

    def test_missing_exif_is_explicitly_unknown_without_coordinates(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            image = project / "without-exif.png"
            save_image(image)

            item = only_item(scanner.scan_project(str(project)), image.name)
            location = item["exif_location"]

            self.assertEqual(location["state"], "unknown")
            self.assertIsNone(location["latitude"])
            self.assertIsNone(location["longitude"])
            self.assertIsNone(location["altitude"])
            self.assertIsNone(item["gps_latitude"])
            self.assertIsNone(item["gps_longitude"])

    def test_valid_exif_location_is_bounded_and_projected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            image = project / "with-exif.jpg"
            save_image(image, gps=True)

            item = only_item(scanner.scan_project(str(project)), image.name)
            location = item["exif_location"]

            self.assertEqual(location["state"], "present")
            self.assertAlmostEqual(location["latitude"], 37.5)
            self.assertAlmostEqual(location["longitude"], -122.25)
            self.assertEqual(location["altitude"], 12.0)
            self.assertGreaterEqual(location["latitude"], -90)
            self.assertLessEqual(location["latitude"], 90)
            self.assertGreaterEqual(location["longitude"], -180)
            self.assertLessEqual(location["longitude"], 180)
            self.assertEqual(item["gps_latitude"], location["latitude"])
            self.assertEqual(item["gps_longitude"], location["longitude"])

    def test_malformed_image_remains_reportable_with_stable_nonhealthy_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            image = project / "corrupt.jpg"
            image.write_bytes(b"this is not a JPEG")

            manifest = scanner.scan_project(str(project))
            item = only_item(manifest, image.name)

            self.assertEqual(item["sha256"], hashlib.sha256(image.read_bytes()).hexdigest())
            self.assertFalse(item["image_readable"])
            self.assertEqual(item["image_health"], "malformed")
            self.assertEqual(item["image_health_reason"], "malformed_image")
            self.assertEqual(item["exif_location"]["state"], "unknown")

    def test_schema_declares_fail_closed_image_contract(self) -> None:
        schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        item_schema = schema["$defs"]["media_item"]
        required = set(item_schema["required"])

        self.assertEqual(schema["properties"]["manifest_version"]["const"], 2)
        self.assertTrue({"sha256", "image_readable", "image_health", "exif_location"} <= required)
        self.assertEqual(
            set(item_schema["properties"]["image_health"]["enum"]),
            {"healthy", "malformed", "unreadable", "probe_unavailable", "not_applicable"},
        )
        location_schema = schema["$defs"]["exif_location"]
        self.assertEqual(set(location_schema["properties"]["state"]["enum"]), {"present", "unknown"})
        self.assertEqual(
            set(location_schema["required"]),
            {"state", "latitude", "longitude", "altitude", "horizontal_accuracy"},
        )


if __name__ == "__main__":
    unittest.main()

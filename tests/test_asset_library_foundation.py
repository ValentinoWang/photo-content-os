"""Focused filesystem contracts for reusable-asset scripts 12, 14, and 15."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator

from _support import load_script


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SCHEMAS = Path(__file__).resolve().parents[1] / "schemas"
sys.path.insert(0, str(SCRIPTS))

repeat_photos = load_script("intake/select_repeat_photo_groups.py", "select_repeat_photo_groups")
group_distribution = load_script("media_ops/distribute_group_photos_by_name.py", "distribute_group_photos")
register_asset = load_script("intake/register_reusable_asset.py", "register_reusable_asset")
from intake import asset_library_index  # noqa: E402
from media import MediaIdentityError  # noqa: E402


class RepeatPhotoSelectionTests(unittest.TestCase):
    def make_project(self, root: Path) -> tuple[Path, Path]:
        project = root / "project"
        additions = project / "additions"
        additions.mkdir(parents=True)
        return project, additions

    def test_default_command_plans_without_moving_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project, additions = self.make_project(Path(directory))
            source = additions / "photo.jpg"
            source.write_bytes(b"source")
            argv = ["intake/select_repeat_photo_groups.py", str(project)]

            with patch.object(repeat_photos, "generate_contact_sheets", return_value=[]), patch.object(
                sys, "argv", argv
            ):
                repeat_photos.main()

            self.assertEqual(source.read_bytes(), b"source")
            self.assertTrue((repeat_photos.default_output_dir(project) / repeat_photos.PLAN_NAME).is_file())

    def test_apply_moves_only_selected_source_and_keeps_everything_else(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project, additions = self.make_project(Path(directory))
            selected = additions / "selected" / "one.jpg"
            selected.parent.mkdir()
            selected.write_bytes(b"selected")
            unselected = additions / "two.jpg"
            unselected.write_bytes(b"unselected")
            note = additions / "keep.txt"
            note.write_text("keep", encoding="utf-8")
            plan = {
                "items": [
                    {
                        "status": "pending",
                        "source_relative_path": "selected/one.jpg",
                        "action": "merge",
                        "target_relative_path": "03_Group/one.jpg",
                    },
                    {
                        "status": "ignored",
                        "source_relative_path": "two.jpg",
                        "action": None,
                    },
                ]
            }

            operations = repeat_photos.validate_operations(project, additions, plan)
            repeat_photos.apply_operations(operations)
            repeat_photos.prune_empty_addition_dirs(additions)

            self.assertEqual((project / "03_Group/one.jpg").read_bytes(), b"selected")
            self.assertFalse(selected.exists())
            self.assertFalse(selected.parent.exists())
            self.assertEqual(unselected.read_bytes(), b"unselected")
            self.assertEqual(note.read_text(encoding="utf-8"), "keep")

    def test_source_escape_is_rejected_before_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project, additions = self.make_project(Path(directory))
            outside = project / "outside.jpg"
            outside.write_bytes(b"outside")
            plan = {
                "items": [
                    {
                        "status": "pending",
                        "source_relative_path": "../outside.jpg",
                        "action": "merge",
                        "target_relative_path": "03_Group/outside.jpg",
                    }
                ]
            }

            with self.assertRaisesRegex(RuntimeError, "source escapes"):
                repeat_photos.validate_operations(project, additions, plan)

            self.assertEqual(outside.read_bytes(), b"outside")
            self.assertFalse((project / "03_Group/outside.jpg").exists())

    def test_duplicate_target_is_rejected_before_any_move(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project, additions = self.make_project(Path(directory))
            for name in ("one.jpg", "two.jpg"):
                (additions / name).write_bytes(name.encode("utf-8"))
            plan = {
                "items": [
                    {
                        "status": "pending",
                        "source_relative_path": name,
                        "action": "merge",
                        "target_relative_path": "03_Group/same.jpg",
                    }
                    for name in ("one.jpg", "two.jpg")
                ]
            }

            with self.assertRaisesRegex(RuntimeError, "duplicate target"):
                repeat_photos.validate_operations(project, additions, plan)

            self.assertTrue((additions / "one.jpg").is_file())
            self.assertTrue((additions / "two.jpg").is_file())


class GroupPhotoDistributionTests(unittest.TestCase):
    def make_project(self, root: Path) -> Path:
        project = root / "project"
        project.mkdir()
        return project

    def write_mapping(self, project: Path, rows: list[tuple[str, str, str]]) -> Path:
        mapping = project / "mapping.csv"
        lines = ["photo_path,names,note"]
        lines.extend(",".join(row) for row in rows)
        mapping.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return mapping

    def test_default_command_is_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = self.make_project(Path(directory))
            source = project / "source.jpg"
            source.write_bytes(b"source")
            mapping = self.write_mapping(project, [("source.jpg", "小王", "")])
            argv = [
                "media_ops/distribute_group_photos_by_name.py",
                str(project),
                "--mapping",
                str(mapping),
            ]

            with patch.object(sys, "argv", argv):
                group_distribution.main()

            self.assertEqual(source.read_bytes(), b"source")
            self.assertFalse((project / group_distribution.DISTRIBUTION_DIR).exists())

    def test_apply_preserves_source_and_repeated_apply_adds_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = self.make_project(Path(directory))
            source = project / "source.jpg"
            source.write_bytes(b"source")
            mapping = self.write_mapping(project, [("source.jpg", "小王", "")])

            group_distribution.distribute(str(project), str(mapping), None, dry_run=False)
            output_root = project / group_distribution.DISTRIBUTION_DIR
            target = output_root / "by-name" / "person-f5c982ae4094" / "source.jpg"
            first_files = sorted(path.relative_to(output_root) for path in output_root.rglob("*") if path.is_file())
            log_before = (output_root / "distribution-log.md").read_bytes()

            group_distribution.distribute(str(project), str(mapping), None, dry_run=False)

            second_files = sorted(path.relative_to(output_root) for path in output_root.rglob("*") if path.is_file())
            self.assertEqual(source.read_bytes(), b"source")
            self.assertEqual(target.read_bytes(), b"source")
            self.assertEqual(second_files, first_files)
            self.assertEqual((output_root / "distribution-log.md").read_bytes(), log_before)

    def test_same_filename_different_content_gets_stable_suffix(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = self.make_project(Path(directory))
            first = project / "one" / "photo.jpg"
            second = project / "two" / "photo.jpg"
            first.parent.mkdir()
            second.parent.mkdir()
            first.write_bytes(b"first")
            second.write_bytes(b"second")
            mapping = self.write_mapping(
                project,
                [("one/photo.jpg", "小王", ""), ("two/photo.jpg", "小王", "")],
            )

            group_distribution.distribute(str(project), str(mapping), None, dry_run=False)

            target_dir = project / group_distribution.DISTRIBUTION_DIR / "by-name" / "person-f5c982ae4094"
            suffix = group_distribution.media_id("two/photo.jpg")
            self.assertEqual((target_dir / "photo.jpg").read_bytes(), b"first")
            self.assertEqual((target_dir / f"photo_{suffix}.jpg").read_bytes(), b"second")

    def test_escape_and_external_output_are_rejected_without_output_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = self.make_project(root)
            outside = root / "outside.jpg"
            outside.write_bytes(b"outside")
            mapping = self.write_mapping(project, [("../outside.jpg", "小王", "")])
            output_root = project / group_distribution.DISTRIBUTION_DIR

            with self.assertRaisesRegex(RuntimeError, "photo_path must stay inside project"):
                group_distribution.distribute(str(project), str(mapping), None, dry_run=False)
            with self.assertRaisesRegex(RuntimeError, "output directory must stay inside project"):
                group_distribution.distribute(str(project), str(mapping), str(root / "external"), dry_run=True)

            self.assertFalse(output_root.exists())
            self.assertEqual(outside.read_bytes(), b"outside")


class ReusableAssetRegistrationTests(unittest.TestCase):
    def make_project(self, root: Path) -> tuple[Path, Path]:
        project = root / "project"
        project.mkdir()
        media = project / "source.mp4"
        media.write_bytes(b"source-media")
        return project, media

    def args(self, project: Path, media: Path, library: Path, **overrides: object) -> argparse.Namespace:
        values: dict[str, object] = {
            "project_dir": str(project),
            "media_path": str(media),
            "library_root": str(library),
            "category": "Reusable_校园",
            "title": "同名素材",
            "tags": "校园、人物",
            "uses": "开场、转场",
            "cuts": "00:00-00:03",
            "public_status": "待确认",
            "icloud_copy": "icloud-selected/source.mp4",
            "notes": "fixture",
        }
        values.update(overrides)
        return argparse.Namespace(**values)

    def test_default_command_is_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project, media = self.make_project(root)
            library = root / "library"
            argv = [
                "intake/register_reusable_asset.py",
                str(project),
                str(media),
                "--library-root",
                str(library),
            ]

            with patch.object(sys, "argv", argv):
                register_asset.main()

            self.assertEqual(media.read_bytes(), b"source-media")
            self.assertFalse(library.exists())

    def test_apply_writes_valid_queryable_index_and_preserves_media(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project, media = self.make_project(root)
            library = root / "library"

            markdown_path, card_path = register_asset.register_asset(
                self.args(project, media, library), apply=True
            )
            structured_path = library / asset_library_index.INDEX_NAME
            data = json.loads(structured_path.read_text(encoding="utf-8"))

            asset_library_index.validate_index(data)
            schema = json.loads((SCHEMAS / "asset-library-index.schema.json").read_text(encoding="utf-8"))
            self.assertEqual(schema["properties"]["schema_version"]["const"], data["schema_version"])
            self.assertEqual(data["revision"], 1)
            self.assertEqual(data["asset_count"], 1)
            self.assertEqual(data["categories"], [{"name": "Reusable_校园", "asset_count": 1}])
            self.assertEqual(len(asset_library_index.query_assets(data, category="Reusable_校园", tags=["人物", "校园"])), 1)
            self.assertEqual(asset_library_index.query_assets(data, tags=["不存在"]), [])
            self.assertNotIn(str(project), structured_path.read_text(encoding="utf-8"))
            self.assertTrue(markdown_path.is_file())
            self.assertTrue(card_path.is_file())
            self.assertEqual(media.read_bytes(), b"source-media")

    def test_same_asset_is_byte_idempotent_and_same_title_keeps_distinct_assets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project, first = self.make_project(root)
            second = project / "second.mp4"
            second.write_bytes(b"second-media")
            library = root / "library"
            first_args = self.args(project, first, library)

            markdown_path, first_card = register_asset.register_asset(first_args, apply=True)
            structured_path = library / asset_library_index.INDEX_NAME
            first_snapshot = {
                path: path.read_bytes() for path in (structured_path, markdown_path, first_card)
            }
            register_asset.register_asset(first_args, apply=True)
            self.assertEqual(
                {path: path.read_bytes() for path in (structured_path, markdown_path, first_card)},
                first_snapshot,
            )

            _, second_card = register_asset.register_asset(
                self.args(project, second, library, icloud_copy=None), apply=True
            )
            data = json.loads(structured_path.read_text(encoding="utf-8"))
            self.assertEqual(data["revision"], 2)
            self.assertEqual(data["asset_count"], 2)
            self.assertEqual(len({asset["asset_id"] for asset in data["assets"]}), 2)
            self.assertEqual(len({asset["card_path"] for asset in data["assets"]}), 2)
            self.assertNotEqual(first_card, second_card)
            self.assertEqual(markdown_path.read_text(encoding="utf-8").count("- [同名素材]("), 2)

            malformed = json.loads(structured_path.read_text(encoding="utf-8"))
            malformed["assets"][1]["card_path"] = malformed["assets"][0]["card_path"]
            with self.assertRaisesRegex(asset_library_index.AssetIndexError, "duplicate card_path"):
                asset_library_index.validate_index(malformed)

    def test_malformed_index_and_media_escape_fail_before_writes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project, media = self.make_project(root)
            library = root / "library"
            library.mkdir()
            structured_path = library / asset_library_index.INDEX_NAME
            structured_path.write_text("{invalid", encoding="utf-8")

            with self.assertRaises(asset_library_index.AssetIndexError):
                register_asset.register_asset(self.args(project, media, library), apply=True)

            self.assertEqual(sorted(path.name for path in library.iterdir()), [asset_library_index.INDEX_NAME])
            outside = root / "outside.mp4"
            outside.write_bytes(b"outside")
            empty_library = root / "empty-library"
            with self.assertRaisesRegex(RuntimeError, "media path must be inside project"):
                register_asset.register_asset(self.args(project, outside, empty_library), apply=True)
            self.assertFalse(empty_library.exists())


class ArchiveIndexTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "index.json"
        self.asset = {
            "asset_id": "a" * 32, "source": "batch", "source_project": None,
            "source_relative_path": "clips/1.mov", "source_sha256": "b" * 64,
            "source_size": 42, "title": "第一段", "category": "录像",
            "card_path": "cards/1.asset.md", "tags": ["夜景"], "uses": [],
            "public_status": "待确认", "cuts": [], "icloud_copy": None, "notes": "",
        }

    def create(self, **fields):
        index, changed = asset_library_index.upsert_asset(
            asset_library_index.empty_index(), dict(self.asset, **fields), expectedRevision=0)
        self.assertTrue(changed)
        asset_library_index.save_index(self.path, index, expectedRevision=0)
        return index

    def test_no_project_versions_and_legacy_projection(self):
        first = self.create(
            tags=[{"category": "光线", "value": "夜景", "source": "manual"}],
            facts="夜景", story="天黑", fit="片头", annotations=[{"text": "留"}],
            segments=[{"startMs": 0, "endMs": 500}], thumbnails=["thumb/a.jpg"],
            locations=[{"path": "clips/1.mov", "verified": True}],
            processing=[{"action": "切分"}], usage={"favorites": [{}], "added": [], "used": []},
            tier="keep", tierBy="manual", tierReason="清楚", livePhotoId="pair",
            originalAssetId="parent", part={"no": 1, "startMs": 1000, "endMs": 2000},
            speech=[{"startMs": 10, "endMs": 50, "text": "开场"}])
        tag = {"category": "光线", "value": "夜景", "source": "manual"}
        self.assertEqual(asset_library_index.query_assets(first, tags=[tag]), first["assets"])
        self.assertEqual(asset_library_index.query_assets(first, tags=[dict(tag, source="auto")]), [])
        second, _ = asset_library_index.upsert_asset(first, dict(self.asset, source_sha256="c" * 64))
        asset_library_index.save_index(self.path, second, expectedRevision=1)
        data = asset_library_index.load_index(self.path)
        schema = json.loads((SCHEMAS / "asset-library-index.schema.json").read_text())
        Draft202012Validator(schema).validate(data)
        self.assertEqual(data["facets"]["tags"], [{"name": "夜景", "asset_count": 1}])
        row, = asset_library_index.query_assets(data, tags=["夜景"])
        self.assertEqual((row["assetId"], row["version"], row["sha256"]), ("a" * 32, 2, "c" * 64))
        old, new = row["versions"]
        self.assertEqual(old, first["assets"][0]["versions"][0])
        self.assertEqual(old["speech"][0]["text"], "开场")
        self.assertEqual(old["part"]["startMs"], 1000)
        self.assertEqual(old["usage"]["used"], [])
        self.assertEqual(old["tags"][0]["category"], "光线")
        self.assertEqual(new["speech"], [])
        self.assertEqual(row["tags"], ["夜景"])

    def test_v1_alias_migration_and_unknown_nested_fields_survive_registration(self):
        media = self.root / "clip.mov"
        media.write_bytes(b"fixture")
        args = ReusableAssetRegistrationTests().args(self.root, media, self.root / "library")
        path = self.root / "library" / "index.json"
        old_id = asset_library_index.stable_asset_id(self.root.name, media.name)
        old = dict(self.asset, asset_id=old_id, source_project=self.root.name,
                   source_relative_path=media.name, source_size=media.stat().st_size,
                   source_sha256=register_asset.file_sha256(media), extra={"nested": [1]})
        del old["source"]
        legacy = {"schema_version": "asset_library_index_v1", "revision": 7, "asset_count": 1,
                  "categories": [{"name": "录像", "asset_count": 1}],
                  "tags": [{"name": "夜景", "asset_count": 1}], "uses": [], "assets": [old],
                  "future": {"x": ["y"]}}
        path.parent.mkdir()
        path.write_text(json.dumps(legacy))
        alias = {"source": self.root.name, "legacyId": old_id, "assetId": "d" * 32,
                 "sha256": old["source_sha256"], "legacyIds": [old_id, "previous"]}
        loaded = asset_library_index.load_index(path, aliases=[alias])
        self.assertEqual(json.loads(path.read_text()), legacy)
        version = loaded["assets"][0]["versions"][0]
        self.assertEqual(version["tags"], [{"category": "free", "value": "夜景", "source": "legacy"}])
        loaded["facets"]["tags"][0]["future"] = {"note": "保留"}
        version["future"] = {"notes": [{"x": 42}]}
        version["tags"][0]["future"] = True
        asset_library_index.save_index(path, loaded, expectedRevision=7)
        args.tags = "夜景、室外"
        register_asset.register_asset(args, apply=True)
        result = asset_library_index.load_index(path)
        row = asset_library_index.get_asset(result, "previous")
        self.assertEqual(result["asset_count"], 1)
        self.assertEqual(result["future"], legacy["future"])
        self.assertEqual(result["facets"]["tags"][0]["future"], {"note": "保留"})
        self.assertEqual(row["asset_id"], alias["assetId"])
        self.assertEqual(row["extra"], old["extra"])
        updated, = row["versions"]
        self.assertEqual(updated["future"], version["future"])
        self.assertIn(version["tags"][0], updated["tags"])
        self.assertEqual(row["tags"], ["夜景", "室外"])

    def test_card_symlink_cannot_overwrite_the_index(self):
        media = self.root / "clip.mov"
        media.write_bytes(b"fixture")
        library = self.root / "library"
        args = ReusableAssetRegistrationTests().args(self.root, media, library)
        _, card = register_asset.register_asset(args, apply=True)
        path = library / "index.json"
        before = path.read_bytes()
        card.unlink()
        card.symlink_to(path)
        args.title = "新说明"
        with self.assertRaises(asset_library_index.AssetIndexError):
            register_asset.register_asset(args, apply=True)
        self.assertEqual(path.read_bytes(), before)

    def test_no_project_registration_reuses_identity(self):
        media = self.root / "clip.mov"
        media.write_bytes(b"fixture")
        args = ReusableAssetRegistrationTests().args(self.root, media, self.root / "library")
        args.project_dir = None
        for _ in range(2):
            register_asset.register_asset(args, apply=True)
        index = asset_library_index.load_index(self.root / "library/index.json")
        self.assertEqual(index["revision"], 1)
        self.assertIsNone(index["assets"][0]["source_project"])

    def test_sidecars_recover_only_a_missing_or_corrupt_index(self):
        initial = self.create()
        path = self.root / "batch.json"
        asset_library_index.export_sidecar(path, initial)
        self.assertFalse(path.stat().st_mode & 0o222)
        current, _ = asset_library_index.upsert_asset(initial, dict(self.asset, title="新说明"))
        asset_library_index.save_index(self.path, current, expectedRevision=1)
        before = self.path.read_bytes()
        with self.assertRaises(asset_library_index.AssetIndexError) as stale:
            asset_library_index.rebuild_index(self.path, [path])
        self.assertEqual((stale.exception.status, stale.exception.code), (409, "stale_batch"))
        self.assertEqual(self.path.read_bytes(), before)
        asset_library_index.export_sidecar(path, current)
        altered = json.loads(path.read_text())
        altered["assets"][0]["title"] = "外部修改"
        with self.assertRaisesRegex(asset_library_index.AssetIndexError, "改过"):
            asset_library_index.rebuild_index(self.path, [altered])
        self.assertEqual(self.path.read_bytes(), before)
        self.path.unlink()
        self.assertEqual(asset_library_index.rebuild_index(self.path, [path]), current)
        self.assertEqual(asset_library_index.load_index(self.path), current)
        self.path.write_text("{broken")
        asset_library_index.rebuild_index(self.path, [path])
        self.assertEqual(asset_library_index.load_index(self.path), current)

    def test_ambiguous_frozen_identity_is_not_chosen_by_position(self):
        aliases = [{"source": "batch", "assetId": key * 32, "legacyId": "old",
                    "sha256": self.asset["source_sha256"]} for key in ("c", "d")]
        with self.assertRaises(MediaIdentityError) as ambiguous:
            asset_library_index.upsert_asset(asset_library_index.empty_index(),
                                             dict(self.asset, asset_id="old"), aliases=aliases)
        self.assertEqual(ambiguous.exception.code, "identity_ambiguous")

    def test_independent_batches_with_the_same_filename_and_digest_recover_together(self):
        first = self.create()
        other = dict(self.asset, source="second", asset_id="e" * 32, card_path="cards/2.asset.md")
        full, _ = asset_library_index.upsert_asset(first, other)
        asset_library_index.save_index(self.path, full, expectedRevision=1)
        snapshots = [asset_library_index.export_sidecar(self.root / f"{name}.json", full, batchId=name)
                     for name in ("second", "batch")]
        self.assertEqual([s["asset_count"] for s in snapshots], [1, 1])
        self.path.unlink()
        self.assertEqual(asset_library_index.rebuild_index(self.path, snapshots), full)
        self.assertEqual(asset_library_index.load_index(self.path), full)

    def test_bad_paths_and_ranges_never_replace_index(self):
        data = self.create()
        before = self.path.read_bytes()
        for patch in ({"locations": [{"path": "../outside"}]}, {"thumbnails": ["/tmp/a"]},
                      {"thumbnails": ["C:bad"]}, {"speech": [{"startMs": 8, "endMs": 2, "text": "话"}]}):
            bad = deepcopy(data)
            bad["assets"][0]["versions"][0].update(patch)
            with self.assertRaises(asset_library_index.AssetIndexError) as invalid:
                asset_library_index.save_index(self.path, bad, expectedRevision=1)
            self.assertEqual((invalid.exception.status, invalid.exception.code), (422, "index_invalid"))
            self.assertEqual(self.path.read_bytes(), before)

    def test_only_one_writer_can_commit_the_same_revision(self):
        data = self.create()

        def commit(title):
            newer, _ = asset_library_index.upsert_asset(data, dict(self.asset, title=title), expectedRevision=1)
            try:
                asset_library_index.save_index(self.path, newer, expectedRevision=1)
            except asset_library_index.AssetIndexError as exc:
                return exc.code
            return title

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(commit, ["一", "二"]))
        self.assertEqual(results.count("stale_batch"), 1)
        saved = asset_library_index.load_index(self.path)
        self.assertEqual(saved["revision"], 2)
        self.assertIn(saved["assets"][0]["title"], results)
        with self.assertRaises(asset_library_index.AssetIndexError):
            asset_library_index.upsert_asset(saved, self.asset, expectedRevision=1)


if __name__ == "__main__":
    unittest.main()

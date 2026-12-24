from pathlib import Path
import hashlib
import json
import unittest
from tempfile import TemporaryDirectory
from _support import load_script
import media
from intake.asset_aliases import resolve_asset
from intake.reconcile_assets import freeze_legacy

migration = load_script('media_ops/migrate_media_layout.py', 'media_layout_migration', register=True)

class MediaLayoutMigrationTests(unittest.TestCase):

    def test_freeze_four_manifests_preserves_original_links_and_bytes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manifests = []
            old = "legacy-" + media.media_id("original.mov")
            content = b"identical bytes from distinct sources"
            for i in range(4):
                project = root / "tree" / f"batch-{i}"
                manifest = media.manifest_path(project)
                manifest.parent.mkdir(parents=True)
                manifests.append(manifest)
                clip = project / "current.mov"
                clip.write_bytes(content)
                item = {"media_id": old, "relative_path": clip.name}
                self.assertNotEqual(media.media_id(clip.name), old)
                document = {"items": [item]} if i else [item]
                manifest.write_bytes((json.dumps(document, indent=1) + "\r\n").encode())
                for name in (f"summaries/asset-{old}-original.summary.md",
                             f"prompts/asset-{old}-original-prompt.md",
                             f"transcripts/{old}.transcript.json"):
                    sidecar = manifest.parent / name
                    sidecar.parent.mkdir()
                    sidecar.write_text("{}")
                shots = manifest.parent / "shots/shots.json"
                shots.parent.mkdir()
                shots.write_text(json.dumps({"shots": [
                    {"id": f"S{i}", "media_id": old, "source_relative_path": "original.mov"},
                    {"id": "other", "media_id": "another", "source_relative_path": clip.name},
                ]}))

            def tree():
                return {p: p.read_bytes() for p in (root / "tree").rglob("*") if p.is_file()}

            before = tree()
            plan = freeze_legacy(manifests)
            self.assertEqual(list(root.iterdir()), [root / "tree"])
            reports = root / "reports"
            self.assertEqual(freeze_legacy(manifests[::-1], report_dir=reports), plan)
            self.assertEqual(json.loads((reports / "reconcile-assets.json").read_bytes()), plan)
            self.assertEqual(before, tree())
            self.assertEqual(len(plan["include"]), 4)
            aliases = plan["aliases"]
            self.assertEqual(len({a["assetId"] for a in aliases}), 4)
            for i, path in enumerate(manifests):
                alias = resolve_asset(aliases, f"batch-{i}", legacy_id=old)
                self.assertEqual(alias["sha256"], hashlib.sha256(content).hexdigest())
                self.assertEqual(resolve_asset(aliases, asset_id=alias["assetId"]), alias)
                self.assertEqual(alias["references"], {
                    "summaries": [f"ai-analysis/summaries/asset-{old}-original.summary.md"],
                    "prompts": [f"ai-analysis/prompts/asset-{old}-original-prompt.md"],
                    "transcripts": [f"ai-analysis/transcripts/{old}.transcript.json"],
                    "shots": [f"S{i}"],
                })
                self.assertEqual(plan["frozen"][i]["sha256"], hashlib.sha256(before[path]).hexdigest())
            manifests[0].write_bytes(before[manifests[0]] + b" ")
            updated = freeze_legacy(manifests)
            self.assertNotEqual(updated["frozenDigest"], plan["frozenDigest"])
            self.assertEqual(updated["aliases"], aliases)

    def test_one_unavailable_original_keeps_its_links_and_99_other_identities(self):
        with TemporaryDirectory() as directory:
            project = Path(directory) / "batch"
            manifest = media.manifest_path(project)
            manifest.parent.mkdir(parents=True)
            items = [{"media_id": f"old{i}", "relative_path": f"{i}.jpg"} for i in range(100)]
            manifest.write_text(json.dumps(items))
            unavailable = items[42]
            others = [item for item in items if item != unavailable]
            for item in others:
                (project / item["relative_path"]).write_bytes(item["media_id"].encode())
            references = {
                "summaries": ["ai-analysis/summaries/asset-old42-original.summary.md"],
                "prompts": ["ai-analysis/prompts/asset-old42-original-prompt.md"],
                "transcripts": ["ai-analysis/transcripts/old42.transcript.json"],
                "shots": ["S42"],
            }
            for kind in ("summaries", "prompts", "transcripts"):
                sidecar = project / references[kind][0]
                sidecar.parent.mkdir()
                sidecar.write_text("{}")
            shots = manifest.parent / "shots/shots.json"
            shots.parent.mkdir()
            shots.write_text(json.dumps({"shots": [{"id": "S42", "media_id": "old42"}]}))

            for reason in ("file_missing", "file_unreadable"):
                with self.subTest(reason=reason):
                    if reason == "file_unreadable":
                        # Opening a directory as a file fails even for a privileged test user.
                        (project / unavailable["relative_path"]).mkdir()
                    reports = Path(directory) / "reports"
                    plan = freeze_legacy([manifest], report_dir=reports)
                    self.assertEqual(json.loads((reports / "reconcile-assets.json").read_bytes()), plan)
                    for group in ("include", "aliases"):
                        self.assertCountEqual([row["legacyId"] for row in plan[group]],
                                              [item["media_id"] for item in others])
                        self.assertEqual(len({row["assetId"] for row in plan[group]}), 99)
                    self.assertEqual(len(plan["ambiguous"]), 1)
                    held = resolve_asset(plan["ambiguous"], "batch", legacy_id="old42")
                    self.assertEqual(held["reason"], reason)
                    self.assertEqual(held["references"], references)

    def test_archive_plan_separates_copies_and_holds_edits_and_additions(self):
        with TemporaryDirectory() as directory:
            project = Path(directory) / "batch"
            manifest = media.manifest_path(project)
            manifest.parent.mkdir(parents=True)
            items = []
            for folder in ("raw", "draft-project", "output", "icloud-selected", "additions", "外修"):
                clip = project / folder / "clip.mov"
                clip.parent.mkdir()
                clip.write_bytes(folder.encode())
                items.append({"media_id": folder, "relative_path": f"{folder}/clip.mov"})
            manifest.write_text(json.dumps({"items": items}))
            plan = freeze_legacy([manifest])
            self.assertEqual([r["legacyId"] for r in plan["include"]], ["raw"])
            self.assertEqual({r["reason"] for r in plan["exclude"]},
                             {"draft_project", "output", "selected_copy"})
            self.assertEqual({r["legacyId"] for r in plan["ambiguous"]}, {"additions", "外修"})
            self.assertEqual([r["legacyId"] for r in plan["aliases"]], ["raw"])
            items[0]["sha256"] = "f" * 64
            manifest.write_text(json.dumps({"items": items}))
            changed = freeze_legacy([manifest])
            self.assertFalse(changed["include"])
            self.assertIn("content_changed", [r["reason"] for r in changed["ambiguous"]])

    def test_nested_moves_preserve_every_file_hash_and_dry_run_is_read_only(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            original = root / 'old'
            child = original / 'nested'
            child.mkdir(parents=True)
            media = child / 'IMG_1234.MOV'
            media.write_bytes(b'original media bytes')
            note = child / 'note.md'
            note.write_text('unchanged explanation')
            plan = {'roots': [str(original)], 'final_roots': [str(root / 'new')],
                    'moves': [{'from':str(original), 'to':str(root/'new')},
                              {'from':str(child), 'to':str(original/'renamed')},
                              {'from':str(note), 'to':str(child/'readme.md')}]}
            dry = migration.apply_plan(plan, execute=False, evidence=root/'evidence')
            self.assertTrue(media.exists())
            self.assertFalse((root/'new').exists())
            result = migration.apply_plan(plan, execute=True, evidence=root/'evidence')
            self.assertEqual(dry['before'], result['after'])
            self.assertTrue(result['hashes_equal'])
            self.assertEqual((root/'new/renamed/IMG_1234.MOV').read_bytes(), b'original media bytes')
            self.assertEqual((root/'new/renamed/readme.md').read_text(), 'unchanged explanation')

    def test_existing_target_is_rejected_before_any_moves(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root/'source'
            target = root/'target'
            source.mkdir(); target.mkdir()
            plan = {'roots':[str(source)], 'final_roots':[str(target)],
                    'moves':[{'from':str(source),'to':str(target)}]}
            with self.assertRaises(FileExistsError):
                migration.apply_plan(plan, execute=True, evidence=root/'evidence')
            self.assertTrue(source.exists())

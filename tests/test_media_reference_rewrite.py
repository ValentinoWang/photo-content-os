from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch
from _support import load_script
import media
from intake.asset_aliases import resolve_asset
from intake.reconcile_assets import freeze_legacy

rewrite = load_script('legacy_jianying/rewrite_media_references.py', 'media_reference_rewrite', register=True)

class MediaReferenceRewriteTests(unittest.TestCase):

    def test_only_unique_moves_inherit_identity_and_shot_history(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "batch"
            manifest = media.manifest_path(project)
            shots = manifest.parent / "shots/shots.json"
            shots.parent.mkdir(parents=True)
            shots.write_text(json.dumps({"shots": [{"id": "S1", "source_relative_path": "old.mov"}]}))

            def scan(names, snapshot=None, source="card"):
                items = []
                for name in names:
                    (project / name).write_bytes(b"same")
                    items.append({"media_id": media.media_id(name), "relative_path": name})
                manifest.write_text(json.dumps({"source": source, "items": items}))
                return freeze_legacy([manifest], snapshot=snapshot)

            initial = scan(["old.mov"])
            original = initial["aliases"][0]
            moved = scan(["new.mov"], initial)
            alias = resolve_asset(moved["aliases"], "card", original["sha256"])
            self.assertEqual(alias["assetId"], original["assetId"])
            self.assertEqual(alias["references"]["shots"], ["S1"])
            for name in ("old.mov", "new.mov"):
                self.assertEqual(resolve_asset(moved["aliases"], "card", legacy_id=media.media_id(name)), alias)
            other = scan(["new.mov"], initial, source="another")
            self.assertNotEqual(other["aliases"][0]["assetId"], original["assetId"])
            self.assertIsNone(resolve_asset(other["aliases"], "card", original["sha256"]))

            copies = scan(["a.mov", "b.mov"])
            self.assertEqual(len({a["assetId"] for a in copies["aliases"]}), 2)
            with self.assertRaises(media.MediaIdentityError) as conflict:
                resolve_asset(copies["aliases"], "card", original["sha256"])
            self.assertEqual((conflict.exception.status, conflict.exception.code), (409, "identity_ambiguous"))
            for names, prior in [(["a.mov", "b.mov"], initial), (["new.mov"], copies)]:
                uncertain = scan(names, prior)
                self.assertEqual(uncertain["include"], [])
                self.assertEqual(uncertain["aliases"], [])
                self.assertEqual(len(uncertain["ambiguous"]), len(names))

    def test_invalid_inputs_do_not_publish_a_partial_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "batch"
            manifest = media.manifest_path(project)
            manifest.parent.mkdir(parents=True)
            output = root / "reports"
            item = {"media_id": "old", "relative_path": "absent.mov"}
            invalid_digest = json.dumps([dict(item, sha256="invalid")]).encode()
            for raw in (None, b"{", b"{}", b'[{}]', invalid_digest):
                if raw is not None:
                    manifest.write_bytes(raw)
                with self.assertRaises(media.MediaIdentityError) as error:
                    freeze_legacy([manifest], report_dir=output)
                self.assertEqual((error.exception.status, error.exception.code), (422, "manifest_invalid"))
                self.assertNotIn(str(root), str(error.exception))
                self.assertFalse(output.exists())
                if raw is None:
                    self.assertIsInstance(error.exception.__cause__, FileNotFoundError)
            manifest.write_text(json.dumps([item]))
            (project / item["relative_path"]).write_bytes(b"found")
            broken = media.manifest_path(root / "invalid")
            broken.parent.mkdir(parents=True)
            broken.write_bytes(b"{")
            with patch.object(media, "media_identity") as hashing:
                with self.assertRaises(media.MediaIdentityError) as invalid:
                    freeze_legacy([manifest, broken], report_dir=output)
                self.assertIsInstance(invalid.exception.__cause__, json.JSONDecodeError)
                hashing.assert_not_called()
            self.assertFalse(output.exists())
            link = root / "link"
            link.symlink_to(project, target_is_directory=True)
            with self.assertRaises(media.MediaIdentityError):
                freeze_legacy([manifest], report_dir=link / "reports")
            self.assertFalse((project / "reports").exists())
            item["relative_path"] = "../outside.mov"
            (root / "outside.mov").write_bytes(b"outside")
            manifest.write_text(json.dumps([item]))
            with self.assertRaises(media.MediaIdentityError):
                freeze_legacy([manifest])

    def test_preserves_whitespace_numbers_and_nonpath_values(self):
        raw = b'{\r\n "materials" : [{ "path": "/old/clip.mp4", "description":"/old/clip.mp4" }], "rate":1.00, "enabled":true}\r\n'
        changes = [{'json_pointer':'/materials/0/path', 'before':'/old/clip.mp4', 'after':'/new/clip.mp4'}]
        updated = rewrite.replace_fields(raw, changes)
        self.assertEqual(updated, raw.replace(b'"path": "/old/', b'"path": "/new/'))
        self.assertEqual(json.loads(updated)['materials'][0]['description'], '/old/clip.mp4')

    def test_escaped_keys_unicode_and_source_drift(self):
        raw = '{"a/b":{"~key":"中文"},"empty":[],"object":{}}'.encode()
        updated = rewrite.replace_fields(raw, [{'json_pointer':'/a~1b/~0key','before':'中文','after':'新标题'}])
        self.assertEqual(json.loads(updated)['a/b']['~key'], '新标题')
        with self.assertRaisesRegex(ValueError, 'source field drift'):
            rewrite.replace_fields(raw, [{'json_pointer':'/a~1b/~0key','before':'错误','after':'新标题'}])

    def test_backups_and_missing_paths_are_kept_and_validator_detects_tampering(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); media=root/'media'; media.mkdir(); source=media/'old/clip.mp4'
            source.parent.mkdir(); source.write_bytes(b'original'); target=media/'new/clip.mp4'
            draft=root/'drafts/a'; draft.mkdir(parents=True); path=draft/'draft_content.json'
            missing=str(media/'old/missing.mp4'); raw=json.dumps({'materials':[{'path':str(source)},{'path':missing}],'tracks':[]}).encode()
            path.write_bytes(raw)
            plan={'roots':[str(media/'old')],'moves':[{'from':str(media/'old'),'to':str(media/'new')}]}
            dry=rewrite.rewrite_drafts(plan,draft_root=root/'drafts',backup_root=root/'backup',evidence=root/'evidence',execute=False)
            self.assertEqual(path.read_bytes(),raw); self.assertFalse((root/'backup').exists())
            result=rewrite.rewrite_drafts(plan,draft_root=root/'drafts',backup_root=root/'backup',evidence=root/'evidence',execute=True)
            record=result['records'][0]; self.assertEqual(Path(record['backup']).read_bytes(),raw)
            self.assertEqual(json.loads(path.read_bytes())['materials'][1]['path'],missing)
            self.assertEqual(len(result['unchanged_missing']),1)
            source.parent.rename(target.parent)
            self.assertTrue(rewrite.verify_rewrite(record)['targets_exist'])
            path.write_bytes(path.read_bytes().replace(b'"tracks": []', b'"tracks": [1]'))
            with self.assertRaisesRegex(ValueError,'bytes outside'):
                rewrite.verify_rewrite(record)

    def test_failed_atomic_write_preserves_source(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'draft.json'; path.write_bytes(b'original')
            with patch.object(rewrite.os,'replace',side_effect=OSError('No space left on device')):
                with self.assertRaises(OSError):rewrite.write_atomic(path,b'replacement')
            self.assertEqual(path.read_bytes(),b'original')
            self.assertEqual(list(path.parent.iterdir()),[path])

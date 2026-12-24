from pathlib import Path
import json
import tempfile
import unittest
from _support import load_script

layout=load_script('media_ops/migrate_media_layout.py','rollback_layout',register=True)
rollback=load_script('media_ops/rollback_media_migration.py','media_migration_rollback',register=True)

class MediaMigrationRollbackTests(unittest.TestCase):
    def test_reverse_moves_restore_every_original_byte(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);old=root/'旧\u2028\u0085';(old/'child').mkdir(parents=True)
            (old/'child/IMG_1234.MOV').write_bytes(b'original');(old/'child/note.md').write_bytes(b'old path')
            plan={'roots':[str(old)],'final_roots':[str(root/'new')], 'moves':[{'from':str(old),'to':str(root/'new')},{'from':str(old/'child'),'to':str(old/'renamed')}]}
            evidence=root/'evidence';layout.apply_plan(plan,execute=True,evidence=evidence/'rename')
            note=root/'new/renamed/note.md';backup=evidence/'note-before.md';backup.write_bytes(note.read_bytes());note.write_bytes(b'new path')
            created=root/'new/project-manifest.json';created.write_bytes(b'{"title":"test"}')
            record={'file':str(note),'backup':str(backup),'before_sha256':rollback.sha256(b'old path'),'after_sha256':rollback.sha256(b'new path')}
            (evidence/'metadata-migration.json').write_text(json.dumps({'records':[record]}));(evidence/'draft-rewrite.json').write_text(json.dumps({'records':[]}))
            (evidence/'final-verification.json').write_text(json.dumps({'created_files':[{'file':str(created),'sha256':rollback.sha256(created.read_bytes())}],'original_roots':[str(old)],'final_roots':[str(root/'new')]}))
            (evidence/'final-files.json').write_text(json.dumps(layout.inventory([root/'new'])))
            ledger=evidence/'rename/completed-moves.jsonl'
            ledger.write_bytes(ledger.read_bytes().rstrip(b'\n'))
            self.assertTrue(rollback.rollback(evidence,execute=False)['dry_run']);self.assertTrue(note.exists())
            note.write_bytes(b'user edit')
            with self.assertRaisesRegex(ValueError,'tree edited'):rollback.rollback(evidence,execute=False)
            self.assertEqual(note.read_bytes(),b'user edit')
            note.write_bytes(b'new path')
            self.assertTrue(rollback.rollback(evidence,execute=True)['original_file_hashes_restored'])
            self.assertEqual((old/'child/IMG_1234.MOV').read_bytes(),b'original');self.assertEqual((old/'child/note.md').read_bytes(),b'old path')
            self.assertFalse(created.exists())
            note=old/'child/note.md';note.write_bytes(b'user edit')
            with self.assertRaises((ValueError,FileNotFoundError)):rollback.rollback(evidence,execute=False)

    def test_invalid_physical_lines_prevent_all_rollback_changes(self):
        for suffix in (b'\n', b'{broken', b'{broken\n'):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as directory:
                root=Path(directory);old=root/'old';old.mkdir()
                (old/'media').write_bytes(b'original')
                evidence=root/'evidence';new=root/'new'
                plan={'roots':[str(old)],'final_roots':[str(new)],'moves':[{'from':str(old),'to':str(new)}]}
                layout.apply_plan(plan,execute=True,evidence=evidence/'rename')
                note=new/'note';note.write_bytes(b'changed')
                backup=evidence/'backup';backup.write_bytes(b'before')
                created=new/'created';created.write_bytes(b'created')
                record={'file':str(note),'backup':str(backup),'before_sha256':rollback.sha256(b'before'),'after_sha256':rollback.sha256(b'changed')}
                (evidence/'metadata-migration.json').write_text(json.dumps({'records':[record]}))
                (evidence/'draft-rewrite.json').write_text(json.dumps({'records':[]}))
                (evidence/'final-verification.json').write_text(json.dumps({'created_files':[{'file':str(created),'sha256':rollback.sha256(b'created')}],'original_roots':[str(old)],'final_roots':[str(new)]}))
                (evidence/'final-files.json').write_text(json.dumps(layout.inventory([new])))
                ledger=evidence/'rename/completed-moves.jsonl'
                ledger.write_bytes(ledger.read_bytes()+suffix)
                with self.assertRaises(json.JSONDecodeError):
                    rollback.rollback(evidence,execute=True)
                self.assertEqual(note.read_bytes(),b'changed')
                self.assertEqual(created.read_bytes(),b'created')
                self.assertEqual((new/'media').read_bytes(),b'original')
                self.assertFalse(old.exists())
                self.assertFalse((evidence/'rollback-result.json').exists())


class ArchiveEvictionRollbackTests(unittest.TestCase):
    def test_evict_restore_falls_back_to_external_volume_and_names_offline_disk(self):
        import hashlib
        import sys
        from datetime import datetime, timedelta, timezone
        from types import SimpleNamespace

        scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
        if str(scripts_dir) not in sys.path:
            sys.path.insert(0, str(scripts_dir))
        from intake import archive_eviction as ae, asset_library_index
        from test_media_trash_flow import FakeTrashBackend

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            state_dir = base / "state"
            media_root = base / "media"
            project_dir = base / "project"
            ext1 = base / "ext1"
            ext2 = base / "ext2"
            for folder in (state_dir, media_root, project_dir, ext1, ext2):
                folder.mkdir(parents=True)
            content = b"rollback-verified-bytes"
            sha = hashlib.sha256(content).hexdigest()
            src = media_root / "clips" / "scene.mov"
            src.parent.mkdir(parents=True)
            src.write_bytes(content)
            r1 = ext1 / "clips" / "scene.mov"
            r2 = ext2 / "clips" / "scene.mov"
            r1.parent.mkdir(parents=True)
            r2.parent.mkdir(parents=True)
            r1.write_bytes(content)
            r2.write_bytes(content)

            index_path = state_dir / "asset-library" / "index.json"
            asset = {
                "asset_id": "asset_rb",
                "assetId": "asset_rb",
                "version": 1,
                "title": "回滚测试",
                "category": "clip",
                "public_status": "local",
                "card_path": "cards/asset_rb.asset.md",
                "icloud_copy": None,
                "source_project": None,
                "source": "library",
                "source_relative_path": "clips/scene.mov",
                "source_sha256": sha,
                "sha256": sha,
                "source_size": len(content),
                "notes": "",
                "tags": [],
                "uses": [],
                "cuts": [],
                "versions": [{
                    "version": 1, "sha256": sha, "size": len(content), "tags": [],
                    "facts": "", "story": "", "fit": "", "annotations": [], "segments": [],
                    "thumbnails": [], "locations": [], "processing": [], "speech": [],
                    "usage": {"favorites": [], "added": [], "used": []},
                    "tier": None, "tierBy": None, "tierReason": None,
                    "livePhotoId": None, "originalAssetId": None, "part": None,
                }],
            }
            idx = asset_library_index._build_index(asset_library_index.empty_index(), 1, [asset])
            asset_library_index.save_index(index_path, idx)

            backend = FakeTrashBackend(base / "trash")
            app = SimpleNamespace(
                store=SimpleNamespace(state_dir=state_dir),
                asset_index_path=index_path,
                media_root=media_root,
                trash_backend_factory=lambda _p, _r: backend,
            )

            def resolver(path: Path):
                resolved = path.resolve()
                if resolved.is_relative_to(ext1.resolve()):
                    return ("vol-1", "备份盘甲")
                if resolved.is_relative_to(ext2.resolve()):
                    return ("vol-2", "备份盘乙")
                return ("vol-local", "本机")

            now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
            reps = {
                "asset_rb": [
                    {"volumeId": "vol-1", "volumeName": "备份盘甲", "path": str(r1), "relativePath": "clips/scene.mov", "sha256": sha, "verified": True, "verifiedAt": "2026-12-20T00:00:00Z"},
                    {"volumeId": "vol-2", "volumeName": "备份盘乙", "path": str(r2), "relativePath": "clips/scene.mov", "sha256": sha, "verified": True, "verifiedAt": "2026-12-20T00:00:00Z"},
                ]
            }
            proof = {
                "reopenProofs": [
                    {"editor": "concat", "passed": True, "sha256": sha, "checkedAt": "2026-12-20T00:00:00Z"},
                    {"editor": "kdenlive", "passed": True, "sha256": sha, "checkedAt": "2026-12-20T00:00:00Z"},
                ]
            }
            evicted = ae.evict_copy(
                app, ["asset_rb"], proof=proof, project_dir=project_dir,
                replicas_by_asset=reps, volume_resolver=resolver, now=now,
            )
            self.assertFalse(src.exists())

            # Simulate trash item gone & both external disks offline -> names disk in message
            for item in (base / "trash").iterdir():
                item.unlink()
            r1.unlink()
            r2.unlink()
            with self.assertRaises(ae.ArchiveEvictionError) as ctx:
                ae.restore_copy(app, evicted["receiptId"], now=now + timedelta(days=31))
            self.assertEqual(ctx.exception.status, 409)
            self.assertEqual(ctx.exception.code, "volume_offline")
            self.assertIn("备份盘甲", ctx.exception.message)

            # Reconnect external disk 2 -> restores exact bytes even after 30 days
            r2.write_bytes(content)
            restored = ae.restore_copy(app, evicted["receiptId"], now=now + timedelta(days=31))
            self.assertEqual(restored["sha256"], sha)
            self.assertEqual(src.read_bytes(), content)
            self.assertEqual(restored["restored"][0]["restoredFrom"], "备份盘乙")

    def test_corrupt_receipt_ledger_fails_closed_503(self):
        import sys
        from types import SimpleNamespace

        scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
        if str(scripts_dir) not in sys.path:
            sys.path.insert(0, str(scripts_dir))
        from intake import archive_eviction as ae

        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory) / "state"
            ledger_path = state_dir / ae.RECEIPTS_SUBPATH
            ledger_path.parent.mkdir(parents=True)
            ledger_path.write_text("{broken-json", encoding="utf-8")
            app = SimpleNamespace(store=SimpleNamespace(state_dir=state_dir))
            with self.assertRaises(ae.ArchiveEvictionError) as ctx:
                ae.list_recent_trashed(app)
            self.assertEqual(ctx.exception.status, 503)
            self.assertEqual(ctx.exception.code, "receipts_unreadable")

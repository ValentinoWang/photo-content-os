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

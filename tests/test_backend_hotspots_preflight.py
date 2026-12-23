from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from _support import load_script
from video_tools import ffmpeg_capabilities as caps
from video_tools import video_subtitles

preflight = load_script('quality/backend_hotspots_preflight', 'hotspots_preflight')


class FFmpegPreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='probe test ')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.binary = self.root / 'fake ffmpeg'
        self.font = self.root / 'font with space.ttc'
        self.font.write_bytes(b'font')
        self.count = self.root / 'calls'
        self.mode = self.root / 'mode'
        self.mode.write_text('ok')
        self.binary.write_text('''#!/usr/bin/env python3
import pathlib, sys
root = pathlib.Path(__file__).parent
if '-version' in sys.argv:
    print('fake build 1')
    raise SystemExit(0)
with (root / 'calls').open('a') as f: f.write('probe\\n')
mode = (root / 'mode').read_text()
if mode != 'ok':
    print({'filter':'No such filter: drawtext', 'font':'font missing', 'argument':'Unrecognized option /filter_complex', 'exit':'failed'}[mode], file=sys.stderr)
    raise SystemExit(4)
assert '-/filter_complex' in sys.argv
assert pathlib.Path('caption text.txt').read_text() == '中文 English'
assert pathlib.Path('caption-font.ttc').is_file()
''')
        self.binary.chmod(0o755)
        caps._probe.cache_clear()

    def probe(self):
        return caps.require_ffmpeg(self.font, executable=str(self.binary))

    def test_success_cached_and_binary_or_font_change_revalidates(self):
        self.assertEqual(self.probe(), str(self.binary.resolve()))
        self.probe()
        self.assertEqual(len(self.count.read_text().splitlines()), 1)
        self.font.write_bytes(b'other font')
        self.probe()
        self.binary.write_text(self.binary.read_text() + '\n# new build\n')
        self.probe()
        self.assertEqual(len(self.count.read_text().splitlines()), 3)

    def test_faults_and_missing_font_stop_before_work(self):
        for mode in ('filter', 'font', 'argument', 'exit'):
            with self.subTest(mode=mode):
                caps._probe.cache_clear()
                self.mode.write_text(mode)
                with self.assertRaises(caps.FFmpegCapabilityError):
                    self.probe()
        self.font.unlink()
        with self.assertRaises(caps.FFmpegCapabilityError):
            self.probe()
        self.assertEqual(len(self.count.read_text().splitlines()), 4)


    def test_burn_stops_before_transcode_when_probe_fails(self):
        stream = {'codec_type': 'video', 'width': 320, 'height': 180,
                  'avg_frame_rate': '30/1', 'nb_frames': '30', 'pix_fmt': 'yuv420p'}
        with patch.object(video_subtitles, 'probe_media', return_value={'streams': [stream]}), \
             patch.object(video_subtitles, '_render_cues', return_value=[{'lines':['中文']}]), \
             patch.object(video_subtitles, '_caption_font', return_value=self.font), \
             patch.object(video_subtitles, 'require_ffmpeg', side_effect=caps.FFmpegCapabilityError('missing drawtext')), \
             patch.object(video_subtitles.subprocess, 'run') as run:
            with self.assertRaises(caps.FFmpegCapabilityError):
                video_subtitles.burn_subtitles(self.root / 'input', self.root / 'subtitles', self.root / 'output')
            run.assert_not_called()


class ProfilesTests(unittest.TestCase):
    def test_wheel_missing_invalid_and_mismatch_then_success(self):
        with tempfile.TemporaryDirectory() as directory:
            wheel = Path(directory) / 'agent.whl'
            digest = hashlib.sha256(b'wheel').hexdigest()
            with patch.dict(os.environ, {'P1A_AGENT_WHEEL': str(wheel), 'P1A_AGENT_WHEEL_SHA256': digest}):
                self.assertEqual(preflight.installed(), 30)
                wheel.write_bytes(b'wheel')
                os.environ['P1A_AGENT_WHEEL_SHA256'] = 'bad'
                self.assertEqual(preflight.installed(), 30)
                os.environ['P1A_AGENT_WHEEL_SHA256'] = '0' * 64
                self.assertEqual(preflight.installed(), 31)
                os.environ['P1A_AGENT_WHEEL_SHA256'] = digest
                self.assertEqual(preflight.installed(), 0)

    def test_long_uses_original_checker_for_missing_and_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            local = root / 'local'; local.mkdir()
            vault = root / 'vault'; vault.mkdir()
            (local / 'scripts').symlink_to(preflight.ROOT / 'scripts', target_is_directory=True)
            (local / 'doc-sync-contract.json').write_text(json.dumps({'defaults': {'fail_if_source_newer_than_target': False}, 'pairs': [{'name':'test', 'source_paths':['$LOCAL_ROOT/source.md'], 'target_paths':[{'path':'$OBSIDIAN_ROOT/target.md', 'markers':['required']}]}]}))
            (local / 'source.md').write_text('source')
            with patch.object(preflight, 'ROOT', local), patch.object(preflight, '_caption_font', return_value='font'), patch.object(preflight, 'require_ffmpeg'), patch.dict(os.environ, {'OBSIDIAN_ROOT':str(vault)}):
                self.assertEqual(preflight.long_profile(), 20)
                (local / 'source.md').unlink()
                (vault / 'target.md').write_text('required')
                self.assertEqual(preflight.long_profile(), 20)
                (local / 'source.md').write_text('source')
                (vault / 'target.md').write_text('drift')
                self.assertEqual(preflight.long_profile(), 20)
                (vault / 'target.md').write_text('required')
                self.assertEqual(preflight.long_profile(), 0)

    def test_long_stops_before_doc_checker_when_ffmpeg_fails(self):
        with patch.object(preflight, '_caption_font', return_value='font'), patch.object(preflight, 'require_ffmpeg', side_effect=caps.FFmpegCapabilityError('missing drawtext')), patch.object(preflight.subprocess, 'run') as run:
            self.assertEqual(preflight.long_profile(), 10)
            run.assert_not_called()

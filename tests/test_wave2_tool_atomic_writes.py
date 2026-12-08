"""Failure and publication contracts for tool output. Test-Atom: REL-23."""
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from music_library.platforms import PlatformAdapter
from qa.verify_r227_real_audio import run
from tooling import export_studio_openapi


def test_openapi_replace_failure_preserves_link_target(tmp_path, monkeypatch):
    target = tmp_path / 'contract.json'
    target.write_text('old')
    link = tmp_path / 'link.json'
    link.symlink_to(target)
    monkeypatch.setattr('sys.argv', ['export', '--output', str(link)])
    with patch('atomic_write.os.replace', side_effect=OSError('replace failed')):
        with pytest.raises(OSError, match='replace failed'):
            export_studio_openapi.main()
    assert link.is_symlink()
    assert target.read_text() == 'old'
    assert sorted(p.name for p in tmp_path.iterdir()) == ['contract.json', 'link.json']


def test_failed_command_publishes_diagnostic_log(tmp_path):
    log = tmp_path / 'run.log'
    log.write_bytes(b'old')
    with pytest.raises(subprocess.CalledProcessError):
        run(['sh', '-c', 'printf failure; exit 7'], log)
    assert log.read_bytes() == b'failure'


def test_hls_segment_failure_preserves_target_and_cleans_segments(tmp_path):
    class HTTP:
        def fetch(self, url):
            if url.endswith('a.ts'):
                return url, 'video/mp2t', b'first'
            raise OSError('network failure')

    target = tmp_path / 'audio.m4a'
    target.write_bytes(b'old')
    with pytest.raises(Exception, match='分段音频无法合并'):
        PlatformAdapter(tmp_path, http=HTTP()).download_hls(
            'https://example.test/list.m3u8',
            b'#EXTM3U\n#EXTINF:1\na.ts\n#EXTINF:1\nb.ts\n#EXT-X-ENDLIST\n', target)
    assert target.read_bytes() == b'old'
    assert not target.with_suffix('.segments').exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ['audio.m4a']


def test_direct_download_preserves_permissions_and_replaces_bytes(tmp_path):
    class HTTP:
        def fetch(self, url):
            return url, 'audio/mpeg', b'new audio'

    target = tmp_path / 'audio.mp3'
    target.write_bytes(b'old')
    target.chmod(0o640)
    PlatformAdapter(tmp_path, http=HTTP()).download({'url': 'https://example.test/a.mp3'}, target)
    assert target.read_bytes() == b'new audio'
    assert target.stat().st_mode & 0o777 == 0o640


def test_hls_remux_failure_preserves_existing_output_and_removes_staging(tmp_path, monkeypatch):
    class HTTP:
        def fetch(self, url):
            return url, 'video/mp2t', b'segment'

    def failed_ffmpeg(command, **kwargs):
        assert '/dev/fd/' not in command[-1]
        assert 'pass_fds' not in kwargs
        staging = Path(command[-1])
        assert staging.parent == tmp_path and 'tmp' in staging.name
        staging.write_bytes(b'incomplete')
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr('music_library.platforms.subprocess.run', failed_ffmpeg)
    target = tmp_path / 'audio.m4a'
    target.write_bytes(b'previous')
    with pytest.raises(Exception, match='分段音频无法合并'):
        PlatformAdapter(tmp_path, http=HTTP()).download_hls(
            'https://example.test/list.m3u8', b'#EXTM3U\n#EXTINF:1\na.ts\n#EXT-X-ENDLIST\n', target)
    assert target.read_bytes() == b'previous'
    assert sorted(p.name for p in tmp_path.iterdir()) == ['audio.m4a']


def test_install_stamp_replace_failure_retains_previous_stamp(tmp_path, monkeypatch):
    from tooling import setup_edit_tools as setup

    third_party = tmp_path / 'third_party'
    browser = third_party / 'browser-runtime'
    browser.mkdir(parents=True)
    (third_party / 'edit-tools.lock.json').write_text('{}')
    for name in ('package.json', 'package-lock.json'):
        (browser / name).write_text('{}')
    tools = tmp_path / '.tools'
    tools.mkdir()
    stamp = tools / 'edit-tools-installed.json'
    stamp.write_text('previous stamp')
    monkeypatch.setattr(setup, 'read_lock', lambda root: {'node': {}, 'tools': {}})
    monkeypatch.setattr(setup, 'install_node', lambda root, spec: root / 'node')
    monkeypatch.setattr(setup, 'run', lambda *args, **kwargs: None)
    with patch('atomic_write.os.replace', side_effect=OSError('replace failed')):
        with pytest.raises(OSError, match='replace failed'):
            setup.install(tmp_path)
    assert stamp.read_text() == 'previous stamp'
    assert not list(tools.glob('.edit-tools-installed.json.*.tmp'))

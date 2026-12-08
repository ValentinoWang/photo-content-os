import os
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from scripts.atomic_write import atomic_write_bytes, atomic_write_stream, atomic_write_text


def test_text_newline_and_existing_permissions(tmp_path):
    target = tmp_path / 'text'
    target.write_text('old')
    target.chmod(0o640)
    atomic_write_text(target, '你好\nworld\n', newline='\r\n')
    assert target.read_bytes() == '你好\r\nworld\r\n'.encode()
    assert stat.S_IMODE(target.stat().st_mode) == 0o640


@pytest.mark.parametrize('exists', [True, False])
def test_symbolic_link_preserved_including_dangling(tmp_path, exists):
    target = tmp_path / 'target'
    if exists:
        target.write_bytes(b'old')
        target.chmod(0o604)
    link = tmp_path / 'link'
    link.symlink_to(target.name)
    atomic_write_bytes(link, b'new')
    assert link.is_symlink()
    assert target.read_bytes() == b'new'
    if exists:
        assert stat.S_IMODE(target.stat().st_mode) == 0o604


def test_new_file_permissions_match_normal_open(tmp_path):
    ordinary = tmp_path / 'ordinary'
    ordinary.write_bytes(b'')
    target = tmp_path / 'new'
    atomic_write_bytes(target, b'new')
    assert stat.S_IMODE(target.stat().st_mode) == stat.S_IMODE(ordinary.stat().st_mode)


def test_binary_stream_chunks_and_missing_parent(tmp_path):
    target = tmp_path / 'binary'
    with atomic_write_stream(target, binary=True, encoding='invalid', newline='invalid') as handle:
        handle.write(b'first')
        handle.write(b'\x00second')
        assert handle.fileno() >= 0
    assert target.read_bytes() == b'first\x00second'
    with pytest.raises(FileNotFoundError):
        atomic_write_text(tmp_path / 'missing' / 'file', 'x')


@pytest.mark.parametrize('failure', ['writer', 'fsync', 'replace'])
def test_failure_keeps_target_and_cleans_staging(tmp_path, failure):
    target = tmp_path / 'target'
    target.write_text('old')
    error = OSError(failure)
    with patch('scripts.atomic_write.os.fsync', side_effect=error if failure == 'fsync' else None, wraps=os.fsync), \
         patch('scripts.atomic_write.os.replace', side_effect=error if failure == 'replace' else None, wraps=os.replace):
        with pytest.raises(OSError) as raised:
            with atomic_write_stream(target) as handle:
                handle.write('new')
                if failure == 'writer':
                    raise error
    assert raised.value is error
    assert target.read_text() == 'old'
    assert list(tmp_path.iterdir()) == [target]


def test_concurrent_streams_publish_whole_values(tmp_path):
    target = tmp_path / 'target'
    barrier = threading.Barrier(2)
    def write(value):
        with atomic_write_stream(target) as handle:
            handle.write(value)
            barrier.wait(timeout=10)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(write, ('a' * 4096, 'b' * 4096)))
    assert target.read_text() in ('a' * 4096, 'b' * 4096)
    assert list(tmp_path.iterdir()) == [target]

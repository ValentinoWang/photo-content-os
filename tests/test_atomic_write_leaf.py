import os
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import atomic_write, media


def test_isolated_without_yaml():
    root = str(Path(__file__).resolve().parents[1])
    code = f"""import sys, builtins
sys.path.insert(0, {root!r})
old = builtins.__import__
def guarded(name, *args, **kwargs):
    if name == 'yaml': raise ImportError('blocked')
    return old(name, *args, **kwargs)
builtins.__import__ = guarded
import scripts.atomic_write
"""
    subprocess.run([sys.executable, '-I', '-c', code], check=True)
    assert media.write_text_atomic is atomic_write.write_text_atomic


def test_default_replaces_symlink_without_changing_target(tmp_path):
    target = tmp_path / 'target'
    target.write_text('old')
    target.chmod(0o640)
    link = tmp_path / 'link'
    link.symlink_to(target.name)
    atomic_write.write_text_atomic(link, 'new')
    assert not link.is_symlink() and link.read_text() == 'new'
    assert target.read_text() == 'old'
    assert target.stat().st_mode & 0o777 == 0o640


def test_replace_failure_cleans_temp(tmp_path):
    target = tmp_path / 'target'
    target.write_text('old')
    with patch('scripts.atomic_write.os.replace', side_effect=OSError('failure')):
        with pytest.raises(OSError):
            atomic_write.write_text_atomic(target, 'new', cleanup='error')
    assert target.read_text() == 'old'
    assert list(tmp_path.iterdir()) == [target]


def test_concurrent_writes_use_distinct_temps(tmp_path):
    target = tmp_path / 'target'
    barrier = threading.Barrier(2)
    errors = []
    def run(value):
        try:
            def content():
                barrier.wait(timeout=5)
                return value
            atomic_write.write_text_atomic(target, content, random_temp=True)
        except Exception as exc:
            errors.append(exc)
    threads = [threading.Thread(target=run, args=(value,)) for value in ('a', 'b')]
    for thread in threads: thread.start()
    for thread in threads: thread.join()
    assert not errors
    assert target.read_text() in ('a', 'b')
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize(('options', 'temp_name'), [({}, 'name.tmp'), ({'hidden_temp': True}, '.name.tmp')])
def test_json_failure_keeps_temp(tmp_path, options, temp_name):
    target = tmp_path / 'name'
    with pytest.raises(TypeError):
        atomic_write.write_json_atomic(target, {'x': object()}, **options)
    assert (tmp_path / temp_name).read_text() == '{\n  "x": '

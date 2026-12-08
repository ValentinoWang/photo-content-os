"""Log publication follows links and retains diagnostics on failure."""
from pathlib import Path
import stat
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import atomic_write


@pytest.mark.parametrize('linked', [False, True])
@pytest.mark.parametrize('fails', [False, True])
def test_log_publish_preserves_mode_and_link_on_success_and_failure(tmp_path, linked, fails):
    target = tmp_path / 'real.log'
    target.write_text('old')
    target.chmod(0o600)
    path = tmp_path / 'linked.log' if linked else target
    if linked:
        path.symlink_to(target.name)
    def write():
        with atomic_write.atomic_write_log_stream(path) as log:
            log.write('diagnostics')
            assert target.read_text() == 'old'
            if fails:
                raise ValueError('operation failed')
    if fails:
        with pytest.raises(ValueError, match='operation failed'):
            write()
    else:
        write()
    assert target.read_text() == 'diagnostics'
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert path.is_symlink() == linked
    assert not list(tmp_path.glob('*.tmp'))


def test_publication_error_only_suppressed_for_existing_failure(tmp_path, monkeypatch):
    path = tmp_path / 'log'
    def fail_replace(*args):
        raise OSError('publication failed')
    monkeypatch.setattr(atomic_write.os, 'replace', fail_replace)
    with pytest.raises(OSError, match='publication failed'):
        with atomic_write.atomic_write_log_stream(path) as log:
            log.write('text')
    with pytest.raises(ValueError, match='operation failed'):
        with atomic_write.atomic_write_log_stream(path) as log:
            log.write('text')
            raise ValueError('operation failed')
    assert not path.exists()
    assert not list(tmp_path.glob('*.tmp'))

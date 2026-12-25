"""Atomic editor artifacts retain the previous complete version on failure."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import atomic_write
from edit_backends import handoff_pack
from edit_backends.editors import concat_adapter, otio_kdenlive


def test_editor_artifacts_replay_and_failed_replace_preserves_old(tmp_path, monkeypatch):
    json_path = tmp_path / 'timeline.json'
    captions = tmp_path / 'captions.srt'
    rows = [{'start': 0, 'end': 1, 'text': '你好'}]
    otio_kdenlive.write_json(json_path, {'title': '你好'})
    concat_adapter._write_captions(captions, rows)
    assert json.loads(json_path.read_text()) == {'title': '你好'}
    assert captions.read_text() == '1\n00:00:00,000 --> 00:00:01,000\n你好\n'
    previous = json_path.read_bytes(), captions.read_bytes()
    def fail(*args):
        raise OSError('replace failed')
    monkeypatch.setattr(atomic_write.os, 'replace', fail)
    with pytest.raises(OSError):
        otio_kdenlive.write_json(json_path, {'title': 'changed'})
    with pytest.raises(OSError):
        concat_adapter._write_captions(captions, rows)
    assert (json_path.read_bytes(), captions.read_bytes()) == previous


def test_handoff_csv_keeps_complete_previous_file_on_failure(tmp_path, monkeypatch):
    path = tmp_path / 'clips.csv'
    handoff_pack.write_clips_csv(path, [{'caption': '你好,世界'}])
    old = path.read_bytes()
    assert '你好,世界' in old.decode()
    def fail(*args):
        raise OSError('replace failed')
    monkeypatch.setattr(atomic_write.os, 'replace', fail)
    with pytest.raises(OSError):
        handoff_pack.write_clips_csv(path, [{'caption': 'changed'}])
    assert path.read_bytes() == old


def test_openchatcut_job_publishes_success_and_failure(tmp_path, monkeypatch):
    from edit_backends.editors import openchatcut_adapter as occ
    backend = occ.Backend()
    monkeypatch.setattr(backend, '_environment', lambda *args: {})
    monkeypatch.setattr(backend, '_stop', lambda p: None)
    code = [0]
    class Process:
        def __init__(self, *args, stdout, **kwargs):
            stdout.write('job diagnostic\n')
            stdout.flush()
        def wait(self, timeout):
            if code[0] == 0:
                (tmp_path / 'reply-read.json').write_text('{"ok":true}')
            return code[0]
    monkeypatch.setattr(occ.subprocess, 'Popen', Process)
    assert backend._run({'mode': 'read'}, tmp_path, tmp_path, 2) == {'ok': True}
    assert (tmp_path / 'read.log').read_text() == 'job diagnostic\n'
    code[0] = 1
    with pytest.raises(occ.BackendError, match='see_local_log'):
        backend._run({'mode': 'read'}, tmp_path, tmp_path, 2)
    assert (tmp_path / 'read.log').read_text() == 'job diagnostic\n'
    assert not list(tmp_path.glob('*.tmp'))


@pytest.mark.parametrize('fails', [False, True])
def test_openfilm_once_publishes_diagnostics(tmp_path, monkeypatch, fails):
    from edit_backends.editors import openfilm_adapter as film
    backend = film.Backend()
    class Process:
        returncode = int(fails)
        def communicate(self, *args, **kwargs):
            return '{"ok":true,"value":42}', None
        def poll(self):
            return self.returncode
    class Home:
        def cleanup(self):
            pass
    def start(*, browser, log):
        log.write('film diagnostic\n')
        return Process(), Home()
    monkeypatch.setattr(backend, '_start', start)
    path = tmp_path / 'openfilm.log'
    if fails:
        with pytest.raises(film.BackendError, match='openfilm_bridge_failed'):
            backend._once({}, log_path=path)
    else:
        assert backend._once({}, log_path=path) == 42
    assert path.read_text() == 'film diagnostic\n'
    assert not list(tmp_path.glob('*.tmp'))


def test_openfilm_refine_retains_old_log_until_close(tmp_path, monkeypatch):
    import io
    from edit_backends.editors import openfilm_adapter as film
    backend = film.Backend()
    root = tmp_path / 'openfilm-project'
    root.mkdir()
    (root / 'adapter-project.json').write_text('{}')
    target = tmp_path / 'openfilm-refine.log'
    target.write_text('old complete\n')
    class Process:
        pid = 1234
        stdin = io.StringIO()
        stdout = io.StringIO()
        stderr = None
        def wait(self, timeout):
            return 0
    def start(*, browser, persistent, log):
        log.write('new diagnostic\n')
        log.flush()
        backend._session = Process()
        return backend._session, None
    monkeypatch.setattr(backend, '_start', start)
    monkeypatch.setattr(backend, '_rpc', lambda *args, **kwargs: {'ok': True})
    monkeypatch.setattr(film, '_descendants', lambda pid: set())
    monkeypatch.setattr(film, '_process_table', lambda: {})
    backend.open_for_refine(project_dir=tmp_path)
    assert target.read_text() == 'old complete\n'
    assert len(list(tmp_path.glob('*.tmp'))) == 1
    backend.close()
    assert target.read_text() == 'new diagnostic\n'
    assert not list(tmp_path.glob('*.tmp'))


def test_openchatcut_refine_failure_publishes_and_copies_evidence(tmp_path, monkeypatch):
    import io
    from edit_backends.editors import openchatcut_adapter as occ
    backend = occ.Backend()
    (tmp_path / 'openchatcut-project.json').write_text('{"library":"x"}')
    evidence = tmp_path / 'evidence'
    monkeypatch.setenv('EI_TEST_EVIDENCE', str(evidence))
    monkeypatch.setattr(backend, '_prepare', lambda: None)
    monkeypatch.setattr(backend, '_environment', lambda *args: {})
    monkeypatch.setattr(backend, '_owned_pids', lambda: set())
    monkeypatch.setattr(backend, '_stop', lambda p: None)
    class Process:
        pid = 123
        stdin = None
        stdout = None
        def __init__(self, *args, stdout, **kwargs):
            stdout.write('server failure\n')
            stdout.flush()
        def poll(self):
            return 1
    monkeypatch.setattr(occ.subprocess, 'Popen', Process)
    with pytest.raises(occ.BackendError, match='refine_server_failed'):
        backend.open_for_refine(project_dir=tmp_path)
    assert (tmp_path / 'refine-server.log').read_text() == 'server failure\n'
    assert (evidence / 'refine-server.log').read_text() == 'server failure\n'
    assert not list(tmp_path.glob('*.tmp'))


@pytest.mark.parametrize('saved', [False, True])
@pytest.mark.parametrize('timeout', [False, True])
def test_kdenlive_melt_failure_publishes_log(tmp_path, monkeypatch, saved, timeout):
    import subprocess
    from types import SimpleNamespace
    from edit_backends.editors import kdenlive_readback as readback, kdenlive_render as render
    suggestions = tmp_path / 'suggestions.json'
    suggestions.write_text('{}')
    project = tmp_path / 'project'
    project.mkdir()
    (project / 'timeline.kdenlive').write_text('timeline')
    if saved:
        (project / 'render-plan.json').write_text(json.dumps({'inputs': []}))
    monkeypatch.setattr(render, 'melt_executable', lambda: 'melt')
    monkeypatch.setattr(render, 'build_timeline', lambda **kw: {'inputs': [], 'duration': 1})
    monkeypatch.setattr(readback, 'read_project', lambda *args, **kwargs: {'frames': 30})
    def run(*args, stdout, **kwargs):
        stdout.write('melt diagnostic\n')
        if timeout:
            raise subprocess.TimeoutExpired('melt', 1)
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(subprocess, 'run', run)
    output = tmp_path / 'output'
    if saved:
        with pytest.raises(readback.BackendError):
            readback.render_saved(project_dir=project, expected_revision=readback.sha256_file(project / 'timeline.kdenlive'), output_dir=output, timeout_seconds=1)
    else:
        with pytest.raises(render.ContractError):
            render.render(source=tmp_path / 'source', suggestions_path=suggestions, output_dir=output)
    assert (output / 'melt.log').read_text() == 'melt diagnostic\n'
    assert not list(output.glob('*.tmp'))


def test_openchatcut_refine_two_logs_publish_on_close(tmp_path, monkeypatch):
    import io
    from contextlib import nullcontext
    import selectors
    from edit_backends.editors import openchatcut_adapter as occ
    backend = occ.Backend()
    (tmp_path / 'openchatcut-project.json').write_text(json.dumps({'library': 'x', 'occ_project_id': 'id', 'project_id': 'p', 'project_revision': 1}))
    server = tmp_path / 'refine-server.log'
    browser = tmp_path / 'refine-browser.log'
    server.write_text('old server')
    browser.write_text('old browser')
    evidence = tmp_path / 'evidence'
    monkeypatch.setenv('EI_TEST_BACKEND', 'openchatcut')
    monkeypatch.setenv('EI_TEST_EVIDENCE', str(evidence))
    monkeypatch.setattr(backend, '_prepare', lambda: None)
    monkeypatch.setattr(backend, '_environment', lambda *args: {})
    monkeypatch.setattr(backend, '_owned_pids', lambda: set())
    monkeypatch.setattr(backend, '_stop', lambda p: None)
    monkeypatch.setattr(backend, '_rpc', lambda *args, **kwargs: {})
    monkeypatch.setattr(backend, '_tool', lambda *args: 'id')
    monkeypatch.setattr(occ.urllib.request, 'urlopen', lambda *args, **kwargs: nullcontext())
    class Selector:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def register(self, *args): pass
        def select(self, *args): return [True]
    monkeypatch.setattr(selectors, 'DefaultSelector', Selector)
    class Process:
        pid = 123
        def __init__(self, *args, stdout, stderr, **kwargs):
            log = stderr
            log.write('browser' if stdout == occ.subprocess.PIPE else 'server')
            log.flush()
            self.stdin = io.StringIO() if stdout == occ.subprocess.PIPE else None
            self.stdout = io.StringIO('READY\nDONE\n') if stdout == occ.subprocess.PIPE else None
        def poll(self): return None
    monkeypatch.setattr(occ.subprocess, 'Popen', Process)
    backend.open_for_refine(project_dir=tmp_path)
    assert server.read_text() == 'old server'
    assert browser.read_text() == 'old browser'
    assert len(list(tmp_path.glob('*.tmp'))) == 2
    backend.close()
    assert server.read_text() == 'server'
    assert browser.read_text() == 'browser'
    assert (evidence / server.name).read_text() == 'server'
    assert (evidence / browser.name).read_text() == 'browser'
    assert not list(tmp_path.glob('*.tmp'))


def test_openfilm_refine_start_failure_publishes_log(tmp_path, monkeypatch):
    from edit_backends.editors import openfilm_adapter as film
    root = tmp_path / 'openfilm-project'
    root.mkdir()
    (root / 'adapter-project.json').write_text('{}')
    backend = film.Backend()
    def fail(*, browser, persistent, log):
        log.write('startup failure\n')
        raise OSError('spawn failed')
    monkeypatch.setattr(backend, '_start', fail)
    monkeypatch.setattr(film, '_process_table', lambda: {})
    with pytest.raises(OSError, match='spawn failed'):
        backend.open_for_refine(project_dir=tmp_path)
    assert (tmp_path / 'openfilm-refine.log').read_text() == 'startup failure\n'
    assert not list(tmp_path.glob('*.tmp'))


def test_openfilm_publication_error_does_not_mask_process_failure(tmp_path, monkeypatch):
    from edit_backends.editors import openfilm_adapter as film
    backend = film.Backend()
    class Process:
        returncode = 1
        def communicate(self, *args, **kwargs): return '', None
        def poll(self): return 1
    class Home:
        def cleanup(self): pass
    monkeypatch.setattr(backend, '_start', lambda **kwargs: (Process(), Home()))
    def fail(*args): raise OSError('cannot publish')
    monkeypatch.setattr(film.os, 'replace', fail)
    with pytest.raises(film.BackendError, match='openfilm_bridge_failed'):
        backend._once({}, log_path=tmp_path / 'openfilm.log')

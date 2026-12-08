import hashlib
import io
import wave
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from direct_video.generate import Generator, DirectVideoError
from direct_video import film_templates as film


def wav_data():
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as wav:
        wav.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        wav.writeframes(b'\0\0' * 8000)
    return buffer.getvalue()


def test_narration_stream_failure_and_success(tmp_path):
    old = tmp_path / 'narration.wav'
    old.write_bytes(b'old')
    data = wav_data()
    with pytest.raises(DirectVideoError):
        Generator.copy_narration(tmp_path, io.BytesIO(data[:20]), len(data), 1)
    assert old.read_bytes() == b'old'
    assert list(tmp_path.iterdir()) == [old]
    assert Generator.copy_narration(tmp_path, io.BytesIO(data), len(data), 1) == 1
    assert old.read_bytes() == data


@pytest.mark.parametrize('failure', ['truncated', 'dependency', None])
def test_download_publishes_only_verified_content(tmp_path, monkeypatch, failure):
    payload = b'fixture package'
    monkeypatch.setattr(film, 'OPEN_SIZE', len(payload))
    monkeypatch.setattr(film, 'OPEN_SHA256', hashlib.sha256(payload).hexdigest())
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def raise_for_status(self): pass
        def iter_content(self, chunk_size):
            yield payload[:3]
            if failure == 'dependency':
                raise OSError('stream failed')
            if failure is None:
                yield payload[3:]
    monkeypatch.setattr(film.requests, 'get', lambda *args, **kwargs: Response())
    destination = tmp_path / 'package'
    if failure:
        with pytest.raises((ValueError, OSError)):
            film.fetch_open(destination)
        assert list(tmp_path.iterdir()) == []
    else:
        assert film.fetch_open(destination).read_bytes() == payload
        assert list(tmp_path.iterdir()) == [destination]


def test_alignment_records_asr_error_separately_from_empty(tmp_path, monkeypatch):
    import threading
    from types import SimpleNamespace
    from direct_video import generate
    from pipeline.transcribe_audio import TranscriptionError

    class StopAfterTiming(Exception):
        pass

    events = []
    job = {'shots': [{'dialogue': '你好'}], 'narration': {'durationSeconds': 1}}
    generator = Generator.__new__(Generator)
    generator.path = lambda *args: tmp_path
    generator.read = lambda *args: job
    generator.record = lambda root, phase, **details: events.append(details)
    generator.lock = threading.RLock()
    monkeypatch.setattr(generate, 'dump', lambda *args: (_ for _ in ()).throw(StopAfterTiming()))
    def failed(path):
        raise TranscriptionError('local ASR unavailable')
    generator.media = SimpleNamespace(transcribe=failed)
    with pytest.raises(StopAfterTiming):
        generator._align('project', 'job')
    generator.media = SimpleNamespace(transcribe=lambda path: {'segments': []})
    with pytest.raises(StopAfterTiming):
        generator._align('project', 'job')
    assert [event['timingSource'] for event in events] == ['proportional', 'proportional']
    assert events[0]['asrErrorType'] == 'TranscriptionError'
    assert events[0]['asrError'] == 'local ASR unavailable'
    assert 'asrError' not in events[1]


def test_returned_upload_truncation_removes_output(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from studio import video_workflow
    from studio.project_store import ProjectStoreError
    source = tmp_path / 'source'
    source.write_bytes(b'source')
    ctx = {'source': source, 'run': tmp_path}
    workflow = video_workflow.VideoWorkflow.__new__(video_workflow.VideoWorkflow)
    workflow.context = lambda *args, **kwargs: ctx
    workflow.assert_identity = lambda *args: None
    workflow.app = SimpleNamespace(video_editor_choice=lambda *args: {'editor': 'other'})
    monkeypatch.setattr(video_workflow, 'RefineRun', lambda ctx: SimpleNamespace(read=lambda: None))
    with pytest.raises(ProjectStoreError) as error:
        workflow.receive('project', io.BytesIO(b'partial'), 100, {})
    assert error.value.code == 'body_invalid'
    assert list(tmp_path.iterdir()) == [source]


def test_shot_polish_scripts_import_from_script_entry():
    import os
    import subprocess

    repo = Path(__file__).resolve().parents[1]
    root = repo / 'scripts/direct_video/shot_recipes/upstream/shot-polish'
    env = os.environ.copy()
    env.pop('PYTHONPATH', None)
    code = ("import runpy, sys; "
            "sys.path.insert(0, sys.argv[1]); "
            "runpy.run_path(sys.argv[2], run_name='fixture_import')")
    for name in ('build-compare.py', 'build-final.py', 'serve.py'):
        result = subprocess.run([sys.executable, '-c', code, str(root), str(root / name)],
                                cwd=repo, env=env, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr

import json

import pytest

from scripts.creative import review_output_video as review
from scripts import run_analyze_project as runner
import atomic_write


def test_plan_preserves_old_file_when_replace_fails(tmp_path, monkeypatch):
    path = tmp_path / 'plan.json'
    original = json.dumps({'items': []})
    path.write_text(original, encoding='utf-8')
    def fail(*args):
        raise OSError('replace failed')
    monkeypatch.setattr(atomic_write.os, 'replace', fail)
    with pytest.raises(OSError, match='replace failed'):
        runner.apply_requested_tier(path, 'metadata')
    assert path.read_text(encoding='utf-8') == original


def test_yaml_writer_failure_keeps_existing_file(tmp_path, monkeypatch):
    path = tmp_path / 'result.yaml'
    path.write_bytes(b'old\n')
    def fail(data, handle, **kwargs):
        handle.write('partial')
        raise ValueError('writer failed')
    monkeypatch.setattr(review.yaml, 'safe_dump', fail)
    with pytest.raises(ValueError, match='writer failed'):
        review.write_result_yaml(path, {})
    assert path.read_bytes() == b'old\n'

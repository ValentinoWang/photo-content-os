"""Import order and shared project-record contracts."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

from studio import _project_paths, media_review, project_store, work_trash


ROOT = Path(__file__).resolve().parents[1]


# Test-Atom: ARCH-12 independent import order under both supported path setups.
@pytest.mark.parametrize('first', ['project_store', 'media_review', 'work_trash'])
@pytest.mark.parametrize('scripts_first', [False, True])
def test_independent_import_order(first, scripts_first):
    code = f"""
import importlib, sys
if {scripts_first!r}:
    sys.path.insert(0, {str(ROOT / 'scripts')!r})
for name in ({first!r}, 'project_store', 'media_review', 'work_trash'):
    importlib.import_module('studio.' + name)
"""
    result = subprocess.run([sys.executable, '-c', code], cwd=ROOT, env=os.environ.copy(),
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


# Test-Atom: shared symbols preserve identity, failure semantics and projections.
def test_shared_helpers_keep_old_entrypoints_and_behavior(tmp_path):
    assert project_store.ProjectStoreError is media_review.ProjectStoreError is work_trash.ProjectStoreError is _project_paths.ProjectStoreError
    for name in ('read_json', 'media_counts', 'piece_display_name'):
        assert getattr(media_review, name) is getattr(work_trash, name) is getattr(_project_paths, name)
    assert media_review.read_json(tmp_path / 'missing', optional=True) is None
    assert media_review.media_counts(tmp_path) == {'videos': 0, 'photos': 0}
    assert media_review.media_counts(tmp_path, manifest={'items': [{'type': 'video'}, {'media_type': 'image'}]}) == {'videos': 1, 'photos': 1}
    assert media_review.piece_display_name('20261207_my_work') == {'title': 'my · work', 'date': '2026/12/7'}
    (tmp_path / 'bad.json').write_text('{', encoding='utf-8')
    for call in (lambda: media_review.read_json(tmp_path / 'bad.json'),
                 lambda: media_review.media_counts(tmp_path, manifest={'items': [None]}),
                 lambda: media_review.piece_display_name('20261340_bad')):
        with pytest.raises(project_store.ProjectStoreError) as error:
            call()
        assert error.value.code == 'review_unreadable'

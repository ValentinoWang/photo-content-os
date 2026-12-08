"""Atomic video receipts preserve readable prior state and file semantics."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from studio.video_workflow import VideoWorkflow
from video_tools import video_candidate, video_subtitles
import studio.video_workflow as video_workflow


@pytest.mark.parametrize('module', [video_candidate, video_subtitles, video_workflow])
def test_receipt_replace_failure_retry_and_symlink_permissions(tmp_path, module):
    target = tmp_path / 'actual.json'
    target.write_text('old receipt', encoding='utf-8')
    target.chmod(0o640)
    link = tmp_path / 'receipt.json'
    link.symlink_to(target.name)
    with patch('media.os.replace', side_effect=OSError('replace failed')):
        with pytest.raises(OSError, match='replace failed'):
            module._write_receipt(link, '新收据\n')
    assert link.is_symlink() and link.read_text(encoding='utf-8') == 'old receipt'
    assert sorted(p.name for p in tmp_path.iterdir()) == ['actual.json', 'receipt.json']
    module._write_receipt(link, '新收据\n')
    assert link.is_symlink() and target.read_bytes() == '新收据\n'.encode()
    assert target.stat().st_mode & 0o777 == 0o640


def test_candidate_history_failure_retry_and_bound(tmp_path):
    class App:
        def _video_json(self, root, name):
            path = root / name
            return json.loads(path.read_text()) if path.exists() else {}

    workflow = VideoWorkflow(App())
    workflow.editors = lambda: [{'id': 'openfilm', 'display_name': 'OpenFilm'}]
    identity = {'photoProjectId': 'p'}
    ctx = {'run': tmp_path, 'identity': identity, 'data': {'suggestions': []}}
    history = tmp_path / 'studio-candidates.json'
    rows = [{'identity': identity, 'editingMethod': 'other', 'editor': {'toolId': str(i)}} for i in range(13)]
    old = json.dumps({'candidates': rows})
    history.write_text(old)
    def payload():
        return {'candidate': {'identity': identity, 'status': 'candidate', 'publicCandidateId': 'new'}, 'progress': {}, 'preview_ref': '预览'}
    with patch('media.os.replace', side_effect=OSError('replace failed')):
        with pytest.raises(OSError, match='replace failed'):
            workflow._record_candidate(ctx, {'public': {}}, payload(), editing_method='software_workflow', editor_id='openfilm')
    assert history.read_text() == old
    session = {'public': {}}
    workflow._record_candidate(ctx, session, payload(), editing_method='software_workflow', editor_id='openfilm')
    result = json.loads(history.read_text())
    assert len(result['candidates']) == 12
    assert result['candidates'][-1]['publicCandidateId'] == 'new'
    assert result['previews']['new'] == '预览'
    assert json.loads((tmp_path / 'studio-candidate.json').read_text())['candidate']['status'] == 'candidate'
    assert session['public']['state'] == 'returned'


def test_subtitle_sidecar_failure_then_retry(tmp_path):
    descriptor = json.loads((Path(__file__).parent / 'fixtures/direct-narration-r131.json').read_text())
    srt = tmp_path / 'subtitles.srt'
    sidecar = srt.with_suffix('.frames.json')
    sidecar.write_text('old sidecar')
    with patch('media.os.replace', side_effect=OSError('replace failed')):
        with pytest.raises(OSError, match='replace failed'):
            video_subtitles.write_direct_subtitles(descriptor, srt, fps=30, total_frames=4276)
    assert sidecar.read_text() == 'old sidecar'
    cues = video_subtitles.write_direct_subtitles(descriptor, srt, fps=30, total_frames=4276)
    raw = sidecar.read_text(encoding='utf-8')
    assert raw.endswith('\n') and len(json.loads(raw)['cues']) == len(cues) == 45

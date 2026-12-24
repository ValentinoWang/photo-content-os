"""Failure isolation and private diagnostics for generated revision rules."""
import json
import logging
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]

import llm
from direct_video.generate import Generator
from direct_video.revision_library import CATEGORIES


@pytest.mark.parametrize(('first', 'reason'), [
    ('gateway', 'model_failed'),
    ('parse', 'model_json_invalid'),
    ('field', 'model_json_invalid'),
])
def test_draft_failure_is_private_and_next_candidate_succeeds(tmp_path, caplog, first, reason):
    # Test-Atom: draft failures retain public state and never expose model input/output.
    secret = 'PRIVATE_REQUEST_AND_RAW_RESPONSE'
    replies = iter([first, 'success'])

    def model(**kwargs):
        mode = next(replies)
        if mode == 'gateway':
            raise llm.LLMError(secret)
        if mode == 'parse':
            return secret
        if mode == 'field':
            return json.dumps({'rule': secret * 1001})
        return json.dumps({'rule': '  有效规则  '}, ensure_ascii=False)

    gen = Generator(tmp_path, model_call=model)
    categories = list(dict.fromkeys(CATEGORIES.values()))[:2]
    state = gen.library.rules_state()
    state['issues'] = [{'category': category, 'text': secret} for category in categories for _ in range(3)]
    gen.library.save_rules(state)
    with caplog.at_level(logging.WARNING, logger='direct_video.revisions'):
        gen.draft_rules()
    failed, successful = gen.library.rules_state()['proposals']
    assert (failed['status'], failed['text'], failed['failureCode']) == ('failed', None, 'model_failed')
    assert (successful['status'], successful['text'], successful['failureCode']) == ('pending', '有效规则', None)
    assert len(caplog.records) == 1
    assert reason in caplog.text
    assert secret not in caplog.text


def test_unexpected_programming_error_is_not_swallowed(tmp_path):
    # Test-Atom: unexpected defects remain visible to the caller.
    def broken(**kwargs):
        raise RuntimeError('unexpected')

    gen = Generator(tmp_path, model_call=broken)
    category = next(iter(CATEGORIES.values()))
    state = gen.library.rules_state()
    state['issues'] = [{'category': category, 'text': 'request'} for _ in range(3)]
    gen.library.save_rules(state)
    with pytest.raises(RuntimeError, match='unexpected'):
        gen.draft_rules()


def test_only_authorized_version_can_be_read_and_pinned_bytes_are_immutable(tmp_path):
    from media_ops.media_project_selection import RefineRun, SelectionError

    run = RefineRun(dict(workspace=tmp_path.resolve(), identity={'jobId': 'job_fixture'},
                         descriptor={'public_account_id': 'account_fixture'},
                         run_record=dict(job_id='job_fixture', device_id='device_fixture',
                                         binding_id='binding_fixture', binding_generation=1,
                                         handoff_digest='sha256:fixture')))
    project = run.directory / 'editor/concat-project'
    project.mkdir(parents=True)
    (project / 'concat.json').write_text('{}')
    run.record_opened(project, {'editor_backend': 'concat', 'opened': True}, 'sha256:source')
    video = run.directory / 'returned.mp4'
    preview = run.directory / 'preview.mp4'
    payload = dict(candidate={'preview': {}}, progress={}, preview_ref=preview.relative_to(run.workspace).as_posix())
    for version in ('cut-1', 'cut-2'):
        video.write_bytes(version.encode())
        preview.write_bytes(version.encode())
        run.pin_candidate(payload, video, lambda: None, version_id=version)
    assert run.authorized_receipt(run.read()) is None
    run.pin_version('cut-1', lambda: None)
    receipt = run.authorized_receipt(run.read(), 'cut-1')
    assert (run.workspace / receipt['preview_ref']).read_bytes() == b'cut-1'
    with pytest.raises(SelectionError, match='video_identity_stale'):
        run.authorized_receipt(run.read(), 'cut-2')
    with pytest.raises(SelectionError, match='video_refine_candidate_changed'):
        run.pin_candidate(payload, video, lambda: None, version_id='cut-1')
    run.pin_version('cut-2', lambda: None)
    second = run.authorized_receipt(run.read())
    assert second['candidate_ref'] != receipt['candidate_ref']
    assert (run.workspace / second['preview_ref']).read_bytes() == b'cut-2'

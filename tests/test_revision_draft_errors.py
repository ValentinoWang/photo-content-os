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

"""Regression coverage for direct-video model failure classification."""

import json
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]

import llm
from direct_video.generate import Generator, failure_code
from direct_video.media import FPS
from test_r276_direct_video import FakeMedia, FakeModel, wait


def test_missing_claude_is_a_structured_startup_failure():
    with patch('llm.shutil.which', return_value=None):
        with pytest.raises(llm.LLMStartupError) as captured:
            llm.generate_text_with_claude_cli(system_prompt='', user_prompt='')
    assert isinstance(captured.value, llm.LLMError)
    assert failure_code(captured.value) == 'claude_cli_unavailable'


def test_content_error_is_not_a_shared_startup_failure():
    assert failure_code(llm.LLMError('required field missing')) == 'model_failed'
    assert failure_code(llm.LLMError('generation timed out')) == 'model_timeout'


def test_failed_exec_preserves_its_cause():
    cause = PermissionError('cannot execute')
    with patch('llm.shutil.which', return_value='/fake/claude'), \
            patch('llm.subprocess.run', side_effect=cause):
        with pytest.raises(llm.LLMStartupError) as captured:
            llm.generate_text_with_claude_cli(system_prompt='', user_prompt='')
    assert captured.value.__cause__ is cause


class SwitchingModel(FakeModel):
    def __init__(self):
        super().__init__()
        self.failures = 0
        self.write_ids = []
        self.timeout_id = None

    def __call__(self, **kwargs):
        value = json.loads(kwargs['user_prompt'])
        if 'shotId' in value and 'D' in value:
            sid = value['shotId']
            self.write_ids.append(sid)
            if self.failures:
                self.failures -= 1
                raise llm.LLMStartupError('injected startup failure')
            if sid == self.timeout_id:
                raise llm.LLMError('generation timed out')
        return super().__call__(**kwargs)


def make_job(tmp_path, model, *, workers=1, draft=True):
    gen = Generator(tmp_path, workers=workers, model_call=model, media=FakeMedia())
    job = gen.create('project1', {'script': '第一句很长一点。\n第二句很长一点。\n第三句很长一点。',
                                  'style': '浅底图解'}, background=False, draft=draft)
    return gen, job


def events(gen, job, name='dispatch-metrics.json'):
    return json.loads((gen.path('project1', job['jobId']) / name).read_text())


def test_fixed_clock_open_half_open_failure_and_recovery(tmp_path, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr('direct_video.generate.time.monotonic', lambda: clock[0])
    model = SwitchingModel()
    model.failures = 2
    gen, job = make_job(tmp_path, model)
    gen.generate('project1', job['jobId'])
    after = gen.read('project1', job['jobId'])
    assert model.write_ids == ['01']
    assert [s['failureCode'] for s in after['shots']] == ['claude_cli_unavailable'] * 3
    assert [s['attempts'] for s in after['shots']] == [1, 0, 0]
    gen.generate('project1', job['jobId'])
    assert model.write_ids == ['01']
    clock[0] += 30
    gen.generate('project1', job['jobId'])
    assert model.write_ids == ['01', '01']
    clock[0] += 30
    gen.generate('project1', job['jobId'])
    assert model.write_ids == ['01', '01', '01', '02', '03']
    assert gen.read('project1', job['jobId'])['status'] == 'ready'
    batches = [row for row in events(gen, job) if row['event'] == 'batch']
    assert [(row['submitted'], row['completed'], row['inFlight'], row['blocked']) for row in batches] == [
        (1, 1, 0, 2), (0, 0, 0, 3), (1, 1, 0, 2), (3, 3, 0, 0)]


def test_inflight_success_is_preserved_and_restart_resumes(tmp_path):
    entered = threading.Event()
    failed = threading.Event()
    model = SwitchingModel()
    original = model.__class__.__call__

    class ConcurrentModel(SwitchingModel):
        def __call__(self, **kwargs):
            value = json.loads(kwargs['user_prompt'])
            if value.get('shotId') == '01' and 'D' in value:
                self.write_ids.append('01')
                assert entered.wait(5)
                raise llm.LLMStartupError('injected startup failure')
            if value.get('shotId') == '02' and 'D' in value:
                entered.set()
                assert failed.wait(5)
            return original(self, **kwargs)

    model = ConcurrentModel()
    gen, job = make_job(tmp_path, model, workers=2)
    trip = gen._channel_failure

    def signal_failure(channel):
        trip(channel)
        failed.set()

    gen._channel_failure = signal_failure
    gen.generate('project1', job['jobId'])
    result = gen.read('project1', job['jobId'])
    assert [s['status'] for s in result['shots']] == ['failed', 'rendered', 'failed']
    assert sorted(model.write_ids) == ['01', '02']
    version = result['shots'][1]['currentVersion']
    resumed_model = SwitchingModel()
    resumed = Generator(tmp_path, workers=2, model_call=resumed_model, media=FakeMedia())
    resumed.generate('project1', job['jobId'])
    result = resumed.read('project1', job['jobId'])
    assert result['status'] == 'ready'
    assert sorted(resumed_model.write_ids) == ['01', '03']
    assert result['shots'][1]['currentVersion'] == version


@pytest.mark.parametrize('failure', ['lint', 'timeout'])
def test_single_shot_failure_does_not_stop_other_shots(tmp_path, failure):
    model = SwitchingModel()
    if failure == 'lint':
        model.bad = 2
    else:
        model.timeout_id = '01'
    gen, job = make_job(tmp_path, model)
    gen.generate('project1', job['jobId'])
    result = gen.read('project1', job['jobId'])
    assert result['shots'][0]['failureCode'] == ('lint_failed_after_retry' if failure == 'lint' else 'model_timeout')
    assert [shot['status'] for shot in result['shots'][1:]] == ['rendered', 'rendered']
    assert {'02', '03'} <= set(model.write_ids)
    if failure == 'timeout':
        from types import SimpleNamespace
        from studio.desk.jobs import JobError, resume_job, settle_job, show_job
        assert show_job(tmp_path, job['jobId'])['charged'] is None
        resumed = Generator(tmp_path, workers=1, model_call=model, media=FakeMedia())
        app = SimpleNamespace(store=SimpleNamespace(state_dir=tmp_path),
                              direct_video=SimpleNamespace(generator=resumed))
        before = list(model.write_ids)
        with pytest.raises(JobError, match='charge_unknown'):
            resume_job(app, job['jobId'])
        assert model.write_ids == before
        model.timeout_id = None
        assert settle_job(app, job['jobId'])['resumable']
        resume_job(app, job['jobId'])
        wait(resumed, job)
        assert model.write_ids == before + ['01']
        assert show_job(app, job['jobId'])['state'] == 'done'


def test_retiming_restart_keeps_completed_version_and_render_receipt(tmp_path):
    model = SwitchingModel()
    gen, job = make_job(tmp_path, model)
    gen.generate('project1', job['jobId'])
    root = gen.path('project1', job['jobId'])
    baseline = [row for row in events(gen, job, 'metrics.json') if row['phase'] == 'render']
    before = gen.read('project1', job['jobId'])
    before['narration'] = {'status': 'aligning', 'durationSeconds': 1.5}
    gen.save(root, before)
    model.failures = 1
    gen._align('project1', job['jobId'])
    interrupted = gen.read('project1', job['jobId'])
    assert interrupted['narration']['status'] == 'invalid'
    assert interrupted['_retiming']['rewrite'] == ['01', '02', '03']
    assert all(s['status'] == 'failed' for s in interrupted['shots'])
    resumed_model = SwitchingModel()
    resumed = Generator(tmp_path, workers=1, model_call=resumed_model, media=FakeMedia())
    resumed._align('project1', job['jobId'])
    result = resumed.read('project1', job['jobId'])
    assert result['status'] == 'ready' and result['narration']['status'] == 'ready'
    assert '_retiming' not in result
    assert resumed_model.write_ids == ['01', '02', '03']
    renders = [row for row in events(resumed, job, 'metrics.json') if row['phase'] == 'render']
    assert len(baseline) == 3 and len(renders) == 6
    assert all(row['frames'] == round(.5 * FPS) and row['timingSource'] == 'proportional'
               and (row['width'], row['height']) == (1080, 1920)
               and row['equivalence'] == 'unproven_recompute' for row in renders[3:])


def test_retiming_partial_success_is_not_rewritten_on_restart(tmp_path):
    class FailSecond(SwitchingModel):
        active = False

        def __call__(self, **kwargs):
            value = json.loads(kwargs['user_prompt'])
            if self.active and value.get('shotId') == '02' and 'D' in value:
                self.write_ids.append('02')
                raise llm.LLMStartupError('injected startup failure')
            return super().__call__(**kwargs)

    model = FailSecond()
    gen, job = make_job(tmp_path, model)
    gen.generate('project1', job['jobId'])
    root = gen.path('project1', job['jobId'])
    state = gen.read('project1', job['jobId'])
    state['narration'] = {'status': 'aligning', 'durationSeconds': 1.5}
    gen.save(root, state)
    model.active = True
    gen._align('project1', job['jobId'])
    state = gen.read('project1', job['jobId'])
    assert state['_retiming']['rewrite'] == ['02', '03']
    version = state['shots'][0]['currentVersion']
    replacement = SwitchingModel()
    resumed = Generator(tmp_path, workers=1, model_call=replacement, media=FakeMedia())
    resumed._align('project1', job['jobId'])
    state = resumed.read('project1', job['jobId'])
    assert replacement.write_ids == ['02', '03']
    assert state['shots'][0]['currentVersion'] == version
    assert state['status'] == 'ready'


def test_restart_after_written_snapshot_renders_without_new_model_call(tmp_path):
    model = SwitchingModel()
    gen, job = make_job(tmp_path, model)
    gen.generate('project1', job['jobId'])
    root = gen.path('project1', job['jobId'])
    state = gen.read('project1', job['jobId'])
    version = state['shots'][0]['currentVersion']
    state['status'] = 'rendering'
    state['shots'][0]['status'] = 'written'
    gen.save(root, state)
    replacement = SwitchingModel()
    resumed = Generator(tmp_path, workers=1, model_call=replacement, media=FakeMedia())
    assert resumed.read('project1', job['jobId'])['shots'][0]['status'] == 'interrupted'
    resumed.generate('project1', job['jobId'])
    state = resumed.read('project1', job['jobId'])
    assert state['status'] == 'ready'
    assert state['shots'][0]['currentVersion'] == version
    assert replacement.write_ids == []


def test_half_open_probe_is_single_and_other_channel_is_independent(tmp_path, monkeypatch):
    clock = [10.0]
    monkeypatch.setattr('direct_video.generate.time.monotonic', lambda: clock[0])
    gen, _ = make_job(tmp_path, SwitchingModel(), workers=3)
    gen._channel_failure('claude_cli')
    assert gen._channel_enter('other') is None
    with pytest.raises(llm.LLMStartupError):
        gen._channel_enter('claude_cli')
    clock[0] += 30
    probe = gen._channel_enter('claude_cli')
    with pytest.raises(llm.LLMStartupError):
        gen._channel_enter('claude_cli')
    gen._channel_failure('claude_cli')
    gen._channel_success('claude_cli', probe)
    with pytest.raises(llm.LLMStartupError):
        gen._channel_enter('claude_cli')


def test_same_input_receipts_are_comparable_but_do_not_authorize_reuse(tmp_path):
    gen, job = make_job(tmp_path, SwitchingModel())
    gen.generate('project1', job['jobId'])
    root = gen.path('project1', job['jobId'])
    shot = gen.read('project1', job['jobId'])['shots'][0]
    first = next(row for row in events(gen, job, 'metrics.json') if row['phase'] == 'render' and row['shotId'] == '01')
    gen.render(root, shot)
    second = [row for row in events(gen, job, 'metrics.json') if row['phase'] == 'render'][-1]
    keys = ('frames', 'fps', 'width', 'height', 'seconds', 'timingSource', 'htmlSha256')
    assert {key: first[key] for key in keys} == {key: second[key] for key in keys}
    assert first['equivalence'] == second['equivalence'] == 'unproven_recompute'


def test_existing_retry_entry_resumes_only_blocked_batch(tmp_path):
    model = SwitchingModel()
    model.failures = 1
    gen, job = make_job(tmp_path, model)
    gen.generate('project1', job['jobId'])
    replacement = SwitchingModel()
    resumed = Generator(tmp_path, workers=1, model_call=replacement, media=FakeMedia())
    resumed._rewrite('project1', job['jobId'], '01', None, [])
    state = resumed.read('project1', job['jobId'])
    assert state['status'] == 'ready'
    assert replacement.write_ids == ['01', '02', '03']
    assert all(not shot.get('_dispatchBlocked') for shot in state['shots'])


def test_draft_origin_and_completed_versions_are_skipped_on_resume(tmp_path):
    gen, job = make_job(tmp_path, SwitchingModel())
    gen.generate('project1', job['jobId'])
    root = gen.path('project1', job['jobId'])
    state = gen.read('project1', job['jobId'])
    state['shots'][0]['fromDraft'] = True
    state['shots'][1].update(status='failed', failureCode='claude_cli_unavailable')
    state['status'] = 'failed'
    versions = [s['currentVersion'] for s in state['shots']]
    gen.save(root, state)
    replacement = SwitchingModel()
    resumed = Generator(tmp_path, workers=1, model_call=replacement, media=FakeMedia())
    resumed.generate('project1', job['jobId'])
    state = resumed.read('project1', job['jobId'])
    assert replacement.write_ids == ['02']
    assert state['shots'][0]['fromDraft']
    assert state['shots'][0]['currentVersion'] == versions[0]
    assert state['shots'][2]['currentVersion'] == versions[2]


def test_desk_stop_during_dispatch_does_not_start_next_shot(tmp_path):
    from studio.desk.jobs import show_job, stop_job

    class StopAfterFirst(SwitchingModel):
        def __call__(self, **kwargs):
            result = super().__call__(**kwargs)
            if self.write_ids == ['01']:
                stop_job(tmp_path, job['jobId'])
            return result

    model = StopAfterFirst()
    gen, job = make_job(tmp_path, model)
    gen.generate('project1', job['jobId'])
    assert model.write_ids == ['01']
    view = show_job(tmp_path, job['jobId'])
    assert view['state'] == 'stopped'
    assert gen.read('project1', job['jobId'])['status'] != 'ready'
    assert stop_job(tmp_path, job['jobId']) == view
    assert view['charged'] is True
    request = dict(script='一句话。', style='浅底', inputRevision=3, key='one')
    created = gen.create('project1', request, background=False)
    assert gen.create('project1', request)['jobId'] == created['jobId']
    assert not gen.active


def test_invalid_json_answer_is_charged(tmp_path):
    from direct_video.generate import DirectVideoError
    from studio.desk.jobs import show_job

    gen, job = make_job(tmp_path, lambda **kwargs: '{')
    with pytest.raises(DirectVideoError, match='model_json_invalid'):
        gen.generate('project1', job['jobId'])
    assert show_job(tmp_path, job['jobId'])['charged'] is True


@pytest.mark.parametrize('action', ['rewrite', 'resume'])
def test_manual_rewrite_or_resume_clears_stop(tmp_path, action):
    from types import SimpleNamespace
    from studio.desk.jobs import resume_job, show_job, stop_job

    model = SwitchingModel()
    gen, job = make_job(tmp_path, model)
    job_id = job['jobId']
    gen.generate('project1', job_id)
    root = gen.path('project1', job_id)
    current = gen.read('project1', job_id)
    current.update(status='writing')
    current['shots'][0].update(status='interrupted')
    gen.save(root, current)
    assert stop_job(tmp_path, job_id)['state'] == 'stopped'
    if action == 'resume':
        gen = Generator(tmp_path, workers=1, model_call=model, media=FakeMedia())
        app = SimpleNamespace(store=SimpleNamespace(state_dir=tmp_path),
                              direct_video=SimpleNamespace(generator=gen))
        resume_job(app, job_id)
    else:
        gen.rewrite('project1', job_id, '01')
    wait(gen, job)
    assert model.write_ids == ['01', '02', '03', '01']
    assert show_job(tmp_path, job_id)['state'] == 'done'

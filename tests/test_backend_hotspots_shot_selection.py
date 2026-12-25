"""Equivalence of the batch motion grouping with the original open-interval scan."""
import math
from collections import Counter
import copy
import hashlib
import json
import logging
import os
import shutil
from pathlib import Path
import statistics
import subprocess
import sys
import time
import types

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import pipeline.select_shots as selector
import pipeline.shot_quality as quality
import pipeline.shot_previews as previews
from pipeline.select_shots import _interval_samples


def original(intervals, samples):
    return [[s for s in samples if start < s['time_sec'] < end]
            for start, end in intervals]


def summary(groups):
    return [(statistics.mean(s['flow'] for s in group),
             max(group, key=lambda s: s['flow'])) if group else None
            for group in groups]


@pytest.mark.parametrize('scale', [1, 2, 4, 8])
def test_scaled_ordered_open_intervals_match_original(scale):
    intervals = [(float(i), float(i + 1)) for i in range(123 * scale)]
    samples = [{'time_sec': i / 3, 'flow': float(i % 4)}
               for i in range(374 * scale)]
    expected = original(intervals, samples)
    actual = list(_interval_samples(intervals, samples))
    assert actual == expected
    assert summary(actual) == summary(expected)


@pytest.mark.parametrize('intervals,times', [
    ([(0, 3), (1, 4), (2, 2)], [0, 1, 1, 2, 3, 4]),
    ([(2, 4), (0, 3)], [0, 1, 2, 3, 4]),
    ([(0, 3)], [2, 1, 3, 0]),
    ([(0, 3)], [0, math.nan, 1, math.inf, 3]),
    ([(0, 3), (3, 2)], [0, 1, 2, 3]),
])
def test_overlapping_unsorted_and_invalid_match_original(intervals, times):
    samples = [{'time_sec': t, 'flow': 1.0} for t in times]
    actual = list(_interval_samples(intervals, samples))
    expected = original(intervals, samples)
    assert actual == expected
    assert summary(actual) == summary(expected)


class CountedFloat(float):
    comparisons = 0

    def __lt__(self, other):
        type(self).comparisons += 1
        return super().__lt__(other)

    def __le__(self, other):
        type(self).comparisons += 1
        return super().__le__(other)

    def __gt__(self, other):
        type(self).comparisons += 1
        return super().__gt__(other)

    def __ge__(self, other):
        type(self).comparisons += 1
        return super().__ge__(other)


def test_four_scale_comparison_counts_and_slopes(record_property, monkeypatch):
    measurements = []
    outputs = {}
    for scale in (1, 2, 4, 8):
        intervals = [(CountedFloat(i), CountedFloat(i + 1)) for i in range(123 * scale)]
        samples = [{'time_sec': CountedFloat(i / 3), 'flow': float(i % 4)}
                   for i in range(374 * scale)]
        CountedFloat.comparisons = 0
        started = time.perf_counter()
        expected = original(intervals, samples)
        baseline_seconds = time.perf_counter() - started
        baseline = CountedFloat.comparisons
        CountedFloat.comparisons = 0
        started = time.perf_counter()
        actual = list(_interval_samples(intervals, samples))
        optimized_seconds = time.perf_counter() - started
        optimized = CountedFloat.comparisons
        assert actual == expected
        assert summary(actual) == summary(expected)
        outputs[len(intervals)] = (expected, actual)
        measurements.append({'scale': scale, 'intervals': len(intervals),
                             'samples': len(samples), 'baseline_comparisons': baseline,
                             'optimized_comparisons': optimized,
                             'baseline_seconds': baseline_seconds,
                             'optimized_seconds': optimized_seconds})
    baseline_slope = math.log(measurements[-1]['baseline_comparisons'] /
                              measurements[0]['baseline_comparisons'], 8)
    optimized_slope = math.log(measurements[-1]['optimized_comparisons'] /
                               measurements[0]['optimized_comparisons'], 8)
    assert baseline_slope > 1.8
    assert optimized_slope < 1.1
    core = Path(os.environ['HARNESS_CORE']) if os.environ.get('HARNESS_CORE') else (
        Path(__file__).resolve().parents[1] / 'develop/harness/fullstack-ai-harness.md').resolve().parents[1]
    monkeypatch.syspath_prepend(str(core / 'scripts/quality'))
    from perf_budget import assert_algorithmic_improvement
    by_size = {entry['intervals']: entry for entry in measurements}
    baseline_fit, candidate_fit = assert_algorithmic_improvement(
        list(by_size),
        lambda n: (by_size[n]['baseline_comparisons'], outputs[n][0]),
        lambda n: (by_size[n]['optimized_comparisons'], outputs[n][1]))
    record_property('shot_grouping_evidence', json.dumps({'measurements': measurements,
                    'baseline_slope': baseline_slope, 'optimized_slope': optimized_slope,
                    'fitted_baseline_slope': baseline_fit.exponent,
                    'fitted_optimized_slope': candidate_fit.exponent}))


def test_exact_frame_cache_retries_failures_and_checks_versions(tmp_path, monkeypatch):
    source = tmp_path / 'source'; source.write_bytes(b'video-1')
    decoder = tmp_path / 'ffmpeg'; decoder.write_bytes(b'decoder-1')
    calls = []
    def read(path, timestamp, config):
        calls.append((path.read_bytes(), timestamp, dict(config)))
        return None if len(calls) == 1 else np.full((2, 2, 3), len(calls), np.uint8)
    monkeypatch.setattr(selector, 'read_frame', read)
    requests = Counter({'1.0': 6, '1.0000001': 1})
    cache = {}
    read_one = lambda t, config: selector._read_exact_frame(source, t, config, requests, cache, str(decoder))
    assert read_one(1.0, {'measurement_max_edge': 50}) is None
    frame = read_one(1.0, {'measurement_max_edge': 50})
    assert read_one(1.0, {'measurement_max_edge': 50}) is frame
    source.write_bytes(b'video-2')
    changed = read_one(1.0, {'measurement_max_edge': 50})
    assert changed is not frame
    decoder.write_bytes(b'decoder-2')
    assert read_one(1.0, {'measurement_max_edge': 50}) is not changed
    assert read_one(1.0, {'measurement_max_edge': 51}) is not changed
    read_one(1.0000001, {'measurement_max_edge': 50})
    assert len(calls) == 6
    assert calls[-1][1] == 1.0000001


def test_hash_failure_disables_reuse(tmp_path, monkeypatch):
    source = tmp_path / 'unavailable'
    calls = []
    monkeypatch.setattr(selector, 'read_frame', lambda *args: calls.append(args) or object())
    requests = Counter({'1.0': 2}); cache = {}
    first = selector._read_exact_frame(source, 1.0, {}, requests, cache, str(source))
    second = selector._read_exact_frame(source, 1.0, {}, requests, cache, str(source))
    assert first is not second and len(calls) == 2 and not cache


def test_synthetic_video_exact_seeks_cold_warm_counts(tmp_path, monkeypatch, caplog, record_property):
    core = Path(os.environ['HARNESS_CORE']) if os.environ.get('HARNESS_CORE') else (
        Path(__file__).resolve().parents[1] / 'develop/harness/fullstack-ai-harness.md').resolve().parents[1]
    monkeypatch.syspath_prepend(str(core / 'scripts/quality'))
    from perf_budget import RedundantCallProfiler
    decoder = shutil.which('ffmpeg')
    assert decoder, 'ffmpeg is required for the synthetic exact-seek test'
    source = tmp_path / 'synthetic.mp4'
    subprocess.run([decoder, '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    'testsrc=size=32x32:rate=10:duration=2', '-c:v', 'mpeg4',
                    '-pix_fmt', 'yuv420p', str(source)], check=True, capture_output=True)
    config = {'measurement_max_edge': 32}
    addresses = [0.15, 1.55, 0.15, 0.95, 1.55]
    outcomes = []
    caplog.set_level(logging.INFO, logger='pipeline.shot_cost')
    for mode in ('baseline_first', 'baseline_repeat', 'candidate_first', 'candidate_repeat'):
        profiler = RedundantCallProfiler()
        measured = profiler.wrap(quality.read_frame, name='read_frame')
        monkeypatch.setattr(selector, 'read_frame', measured)
        requests = Counter(map(str, addresses)); cache = {}
        begin = len(caplog.records); started = time.perf_counter()
        frames = [(selector._read_exact_frame(source, t, config, requests, cache, decoder)
                   if mode.startswith('candidate') else measured(source, t, config)) for t in addresses]
        elapsed = time.perf_counter() - started
        assert all(frame is not None for frame in frames)
        hashes = [hashlib.sha256(frame.tobytes()).hexdigest() for frame in frames]
        events = caplog.records[begin:]
        processes = sum(r.processes for r in events if r.msg == 'shot_process')
        decoded = sum(r.frames for r in events if r.msg == 'shot_decode')
        byte_count = sum(r.output_bytes for r in events if r.msg == 'shot_decode')
        assert processes == decoded == (3 if mode.startswith('candidate') else 5)
        assert profiler.redundant_calls == (0 if mode.startswith('candidate') else 2)
        outcomes.append(hashes)
        record_property('exact_seek_run', json.dumps({'mode': mode, 'seconds': elapsed,
                        'processes': processes, 'decoded_frames': decoded, 'decoded_bytes': byte_count,
                        'redundant_calls': profiler.redundant_calls,
                        'hash_bytes': sum(r.input_bytes for r in events if r.msg == 'shot_hash')}))
    assert outcomes.count(outcomes[0]) == len(outcomes)


def test_fresh_and_reused_process_costs(tmp_path, record_property):
    decoder = shutil.which('ffmpeg')
    assert decoder, 'ffmpeg is required for the synthetic process test'
    source = tmp_path / 'synthetic.mp4'
    subprocess.run([decoder, '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    'testsrc=size=32x32:rate=10:duration=2', '-c:v', 'mpeg4',
                    '-pix_fmt', 'yuv420p', str(source)], check=True, capture_output=True)
    worker = r'''
import collections, hashlib, json, logging, sys, time
from pathlib import Path
import pipeline.select_shots as selector
import pipeline.shot_quality as quality
source, decoder, mode = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
addresses = [0.15, 1.55, 0.15, 0.95, 1.55]
class Capture(logging.Handler):
    def __init__(self): super().__init__(); self.records = []
    def emit(self, record): self.records.append(record)
handler = Capture()
quality._cost_log.addHandler(handler)
quality._cost_log.setLevel(logging.INFO)
runs = []
for label in ('fresh_process_first_pass', 'same_process_repeat'):
    begin = len(handler.records); started = time.perf_counter()
    requests = collections.Counter(map(str, addresses)); cache = {}
    frames = [(selector._read_exact_frame(source, t, {'measurement_max_edge': 32}, requests, cache, decoder)
               if mode == 'candidate' else quality.read_frame(source, t, {'measurement_max_edge': 32}))
              for t in addresses]
    assert all(frame is not None for frame in frames)
    records = handler.records[begin:]
    runs.append({'label': label, 'seconds': time.perf_counter() - started,
                 'processes': sum(getattr(r, 'processes', 0) for r in records),
                 'decoded_frames': sum(getattr(r, 'frames', 0) for r in records if r.msg == 'shot_decode'),
                 'decoded_bytes': sum(getattr(r, 'output_bytes', 0) for r in records if r.msg == 'shot_decode'),
                 'hash_bytes': sum(getattr(r, 'input_bytes', 0) for r in records if r.msg == 'shot_hash'),
                 'hashes': [hashlib.sha256(frame.tobytes()).hexdigest() for frame in frames]})
print(json.dumps(runs))
'''
    env = dict(os.environ)
    scripts = str(Path(__file__).resolve().parents[1] / 'scripts')
    env['PYTHONPATH'] = scripts + os.pathsep + env.get('PYTHONPATH', '')
    env.pop('SHOT_COST_PROFILE', None)
    all_runs = []
    for mode in ('baseline', 'candidate'):
        completed = subprocess.run([sys.executable, '-c', worker, str(source), decoder, mode],
                                   check=True, capture_output=True, text=True, env=env)
        runs = json.loads(completed.stdout)
        assert len(runs) == 2
        for run in runs:
            assert run['processes'] == run['decoded_frames'] == (3 if mode == 'candidate' else 5)
            record_property('fresh_process_evidence', json.dumps({'mode': mode,
                            'worker_processes': 1, **run}))
            all_runs.append(run)
    assert all(run['hashes'] == all_runs[0]['hashes'] for run in all_runs)


def test_read_frame_reports_actual_decoder_bytes_and_failure(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger='pipeline.shot_cost')
    frame = np.zeros((4, 4, 3), dtype=np.uint8)
    ok, encoded = quality.cv2.imencode('.png', frame)
    assert ok
    outcomes = iter([types.SimpleNamespace(returncode=0, stdout=encoded.tobytes()),
                     types.SimpleNamespace(returncode=1, stdout=b'')])
    monkeypatch.setattr(quality.subprocess, 'run', lambda *args, **kwargs: next(outcomes))
    assert np.array_equal(quality.read_frame(Path('video'), 1.25, {'measurement_max_edge': 4}), frame)
    assert quality.read_frame(Path('video'), 1.25, {'measurement_max_edge': 4}) is None
    decodes = [r for r in caplog.records if r.msg == 'shot_decode']
    assert [(r.frames, r.output_bytes) for r in decodes] == [(1, len(encoded)), (0, 0)]
    assert sum(r.processes for r in caplog.records if r.msg == 'shot_process') == 2
    assert len([r for r in caplog.records if getattr(r, 'shot_stage', None) == 'read_frame']) == 2


def test_full_offline_selection_and_hooks_match_original(tmp_path, monkeypatch, caplog, record_property):
    """123 intervals, five photos, 374 frame requests; never invoke a real model."""
    project = tmp_path / 'project'; project.mkdir()
    source = project / 'video.mp4'; source.write_bytes(b'synthetic video')
    photos = []
    for i in range(5):
        path = project / f'photo-{i}.jpg'; path.write_bytes(bytes([i]))
        photos.append(path)
    selected = [('video', source)] + [('photo', p) for p in photos]
    monkeypatch.setattr(selector, 'resolve_project', lambda p: project)
    monkeypatch.setattr(selector, 'local_media_root', lambda: tmp_path)
    monkeypatch.setattr(selector, 'analysis_dir', lambda p: project / 'analysis')
    monkeypatch.setattr(selector, 'discover_media', lambda *args: (selected, {'video': 1, 'photo': 5}))
    monkeypatch.setattr(selector, 'video_info', lambda p: {'duration_sec': 246})
    monkeypatch.setattr(selector, 'make_proxy', lambda *args: None)
    monkeypatch.setattr(selector, 'progress', lambda *args: None)
    monkeypatch.setattr(selector, 'write_json', lambda *args: None)
    monkeypatch.setattr(selector, 'render_overview', lambda *args: None)
    monkeypatch.setattr(selector, 'validate_document', lambda *args: None)
    monkeypatch.setattr(selector, 'analyze_interval_motion', lambda *args: None)
    monkeypatch.setattr(selector, 'deduplicate', lambda *args: None)
    monkeypatch.setattr(selector, 'make_audit_sheets', lambda *args: [])
    monkeypatch.setattr(selector, 'selection_prompt', lambda project, rows: 'frozen prompt')
    monkeypatch.setattr(selector, 'load_creator_context', lambda project: {})
    monkeypatch.setattr(selector, 'split_long_scene', lambda a, b, flow, config: [(a, b)])
    monkeypatch.setattr(selector, 'frame_metrics', lambda frame, config: {
        'blur_variance': 2000.0, 'overexposed_fraction': 0.0, 'underexposed_fraction': 0.0})
    class Point:
        def __init__(self, value): self.value = value
        def get_seconds(self): return self.value
    class Manager:
        def add_detector(self, detector): pass
        def detect_scenes(self, **kwargs): pass
        def get_scene_list(self, **kwargs):
            return [(Point(2*i), Point(2*i+2)) for i in range(123)]
    monkeypatch.setitem(sys.modules, 'scenedetect', types.SimpleNamespace(
        open_video=lambda path: object(), SceneManager=Manager, ContentDetector=lambda **kw: object()))
    samples = [{'time_sec': i * 246 / 375, 'flow': float(i % 5)} for i in range(374)]
    motion = {'samples': samples, 'shake_high_frequency': None, 'tracking_fraction': 0.0}
    monkeypatch.setattr(selector, 'motion_series', quality._timed_stage(lambda *args: motion))
    counters = {'video_frames': 0, 'photo_frames': 0, 'decoded_bytes': 0}
    @quality._timed_stage
    def read_frame(path, timestamp, config):
        counters['video_frames'] += 1
        if timestamp == .4:  # A timeout stays attached to the first shot.
            raise subprocess.TimeoutExpired('offline-decoder', 1)
        frame = np.full((8, 8, 3), int(timestamp * 13) % 255, np.uint8)
        counters['decoded_bytes'] += frame.nbytes
        return frame
    def read_photo(path):
        counters['photo_frames'] += 1
        frame = np.full((8, 8, 3), path.read_bytes()[0], np.uint8)
        counters['decoded_bytes'] += frame.nbytes
        return frame
    monkeypatch.setattr(selector, 'read_frame', read_frame)
    monkeypatch.setattr(selector, 'read_photo', read_photo)
    def scores(rows, *args):
        for row in rows:
            row['aesthetic'].update(model='stub', score=1.0, frame_scores=[], frame_seconds=[])
        return {'model': 'stub'}, []
    monkeypatch.setattr(selector, 'score_aesthetics', scores)
    def sheets(rows, *args):
        ids = [r['id'] for r in rows if r['frames'] and not r['rejection_reasons']]
        return [{'ids': ids[i:i+8], 'path': f'sheet-{i}.jpg', 'detail_paths': []}
                for i in range(0, len(ids), 8)]
    monkeypatch.setattr(selector, 'make_sheets', sheets)
    calls = []
    @quality._timed_stage
    def fake_model(document, project, output, images, prompt, call_id, allowed, model, provider):
        calls.append((call_id, tuple(sorted(allowed)), tuple(images), prompt, model, provider))
        document['model_calls'].append({'id': call_id})
        if call_id == 'hooks':
            return {'hooks': [{'id': item, 'reason': '可见画面'}
                              for item in sorted(allowed)[:min(3, len(allowed))]]}
        return {'decisions': [{'id': item, 'decision': '精选', 'reason': '可见画面',
                               'has_title_or_sticker': False, 'has_watermark': False,
                               'has_occlusion': False} for item in sorted(allowed)]}
    monkeypatch.setattr(selector, 'call_model', fake_model)
    @quality._timed_stage
    def fake_previews(project, document): pass
    monkeypatch.setattr(previews, 'generate_previews', fake_previews)
    caplog.set_level(logging.INFO, logger='pipeline.shot_cost')
    config = dict(selector.DEFAULT_CONFIG, min_duration_sec=.5, hook_count=3)
    optimized_grouping = selector._interval_samples
    results = []
    for grouping in (original, optimized_grouping):
        monkeypatch.setattr(selector, '_interval_samples', grouping)
        calls.clear(); counters.update(video_frames=0, photo_frames=0, decoded_bytes=0)
        before = len(caplog.records)
        started = time.perf_counter()
        document = selector.run_selection(project, config=config, aesthetic_model='stub',
                                          model='offline-model', provider='offline-provider')
        elapsed = time.perf_counter() - started
        records = caplog.records[before:]
        snapshot = copy.deepcopy(document)
        snapshot.pop('created_at'); snapshot.pop('elapsed_seconds')
        hashes = [[hashlib.sha256((project / path).read_bytes()).hexdigest() for path in row['frames']]
                  for row in document['shots']]
        results.append((snapshot, hashes, list(calls), dict(counters)))
        stages = Counter(getattr(r, 'shot_stage', '') for r in records)
        record_property('offline_run', json.dumps({'full_seconds': elapsed,
                        'video_frames': counters['video_frames'], 'photo_frames': counters['photo_frames'],
                        'decoded_bytes': counters['decoded_bytes'], 'processes': 0,
                        'stage_calls': dict(stages)}))
        assert counters['video_frames'] == 369 and counters['photo_frames'] == 5
        assert 'frame_unavailable:0.4' in document['shots'][0]['unknown_reasons']
        assert document['shots'][0]['frame_measurements'][0]['status'] == 'unknown'
        assert len(document['shots']) == 128
        assert len(document['hook_candidates']) == 3
        assert {r['id'] for r in document['shots']} == {i for sheet in document['sheets'] for i in sheet['ids']}
        prior = len(calls)
        selector.model_selection(document, project, project / 'analysis/shots', config,
                                 'offline-model', 'offline-provider')
        assert calls[prior:] == []
        document['hook_candidates'] = []
        selector.model_selection(document, project, project / 'analysis/shots', config,
                                 'offline-model', 'offline-provider')
        assert [call[0] for call in calls[prior:]] == ['hooks']
    assert results[0] == results[1]

    def invalid_hooks(document, project, output, images, prompt, call_id, allowed, model, provider):
        return {'hooks': [{'id': 'not-a-candidate', 'reason': 'bad'}] * 3}
    monkeypatch.setattr(selector, 'call_model', invalid_hooks)
    document['hook_candidates'] = []
    with pytest.raises(ValueError, match='编号'):
        selector.model_selection(document, project, project / 'analysis/shots', config,
                                 'offline-model', 'offline-provider')


def test_invalid_page_does_not_resume_as_a_valid_answer(tmp_path, monkeypatch):
    rows = [selector.empty_row(f'S{i}', 'photo', f'{i}.jpg') for i in range(10)]
    for row in rows:
        row['status'] = 'usable'
        row['visual_flags'] = {'has_title_or_sticker': False, 'has_watermark': False, 'has_occlusion': False}
    sheets = [{'ids': [r['id'] for r in rows[:8]], 'path': 'a', 'detail_paths': []},
              {'ids': [r['id'] for r in rows[8:]], 'path': 'b', 'detail_paths': []}]
    document = {'shots': rows, 'sheets': sheets, 'model_calls': [], 'hook_candidates': []}
    monkeypatch.setattr(selector, 'progress', lambda *args: None)
    monkeypatch.setattr(selector, 'write_json', lambda *args: None)
    monkeypatch.setattr(selector, 'selection_prompt', lambda *args: 'same prompt')
    monkeypatch.setattr(selector, 'load_creator_context', lambda *args: {})
    calls = []
    def reply(doc, project, output, images, prompt, call_id, allowed, model, provider):
        calls.append(call_id); doc['model_calls'].append({'id': call_id, 'status': 'ok'})
        if call_id == 'select-002' and calls.count(call_id) == 1:
            return {'decisions': []}
        if call_id == 'hooks':
            return {'hooks': [{'id': item, 'reason': '可见'} for item in sorted(allowed)[:3]]}
        return {'decisions': [{'id': item, 'decision': '可用', 'reason': '可见',
                               'has_title_or_sticker': False, 'has_watermark': False,
                               'has_occlusion': False} for item in sorted(allowed)]}
    monkeypatch.setattr(selector, 'call_model', reply)
    config = dict(selector.DEFAULT_CONFIG, hook_count=3)
    with pytest.raises(ValueError):
        selector.model_selection(document, tmp_path, tmp_path, config, 'offline', 'offline')
    assert calls == ['select-001', 'select-002']
    assert document['model_calls'][-1]['status'] == 'invalid_answer'
    assert all(row['model_decision'] is None for row in rows[8:])
    selector.model_selection(document, tmp_path, tmp_path, config, 'offline', 'offline')
    assert calls == ['select-001', 'select-002', 'select-002', 'hooks']
    assert len(document['hook_candidates']) == 3


@pytest.mark.parametrize('phase', ['local', 'model'])
def test_desk_shot_progress_and_stop_are_bound_to_one_run(tmp_path, phase):
    import threading
    from studio.desk.jobs import show_job, stop_job
    from studio.review_jobs import ReviewJobs

    class Process:
        finished = threading.Event()

        def poll(self):
            return -15 if self.finished.is_set() else None

        def wait(self, timeout=5):
            assert self.finished.wait(timeout)
            return self.poll()

        def terminate(self):
            self.finished.set()

    store = types.SimpleNamespace(state_dir=tmp_path / 'state')
    review = types.SimpleNamespace(store=store, workspace=lambda _: tmp_path)
    commands = []

    def spawn(args, **kwargs):
        commands.append(args)
        return Process()

    app = types.SimpleNamespace(store=store, review_jobs=ReviewJobs(review, spawn=spawn))
    try:
        job = app.review_jobs.shots('piece', 'start', inputRevision=4, key='pick')
        job_id = job['jobId']
        assert app.review_jobs.shots('piece', 'start', inputRevision=4, key='pick')['jobId'] == job_id
        folder = tmp_path / 'ai-analysis/shots'
        if phase == 'model':
            (folder / 'shots.json').write_text(json.dumps(dict(sheets=[dict(ids=['a'])])))
            (folder / 'model-calls.json').write_text('[{"status":"running"}]')
        selector.progress(folder, phase, 2, 3)
        assert show_job(app, job_id)['step'] == phase
        stop_job(app, job_id)
        assert Process.finished.is_set()
    finally:
        app.review_jobs.close()
    view = show_job(store.state_dir, job_id)
    if phase == 'model':
        from studio.desk.jobs import JobError, resume_job, settle_job
        assert view['state'] == 'stopped' and view['charged'] is None
        with pytest.raises(JobError, match='charge_unknown'):
            resume_job(app, job_id)
        assert settle_job(app, job_id)['resumable']
        try:
            assert resume_job(app, job_id)['jobId'] == job_id
            assert len(commands) == 2 and commands[-1][-1] == '--resume'
        finally:
            app.review_jobs.close()
        return
    assert view['state'] == 'stopped' and view['restartOnly']
    assert not view['charged']

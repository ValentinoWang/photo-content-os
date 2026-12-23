"""Offline regression coverage for review evidence and derived preview lookup."""
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from studio import media_review
from studio.media_review import MediaReview
from studio.project_store import ProjectStore, ProjectStoreError


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


@pytest.fixture
def scene(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(tmp_path / 'media'))
    root = tmp_path / 'media/projects/trip/work'
    root.mkdir(parents=True)
    manifest = root / 'ai-analysis/media-manifest.json'
    write(manifest, {'items': [{'type': 'video', 'relative_path': 'a.mp4', 'created_at': '2026-01-01T00:00:00Z'}]})
    row = dict(id='S1', kind='video', scene='trip', source_relative_path='a.mp4',
               frames=[f'ai-analysis/shots/frames/{n}.jpg' for n in range(3)],
               status='selected', model_decision='yes', start_sec=0, duration_sec=3)
    evidence = root / 'ai-analysis/shots/shots.json'
    write(evidence, {'shots': [row], 'run_status': 'complete', 'hook_candidates': [{'id': 'S1'}]})
    for n in (0, 2):
        path = root / row['frames'][n]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'jpeg')
    store = ProjectStore(tmp_path / 'state')
    project = store.create_project(title='作品', local_workspace=str(root))
    return MediaReview(store), project, root, evidence, manifest


def test_sparse_frames_missing_preview_and_recovery(scene):
    service, project, root, _, _ = scene
    identity = project['id']
    row = service.shots(identity)['shots'][0]
    assert [url.rsplit('/', 1)[-1] for url in row['frames']] == ['S1-0', 'S1-2']
    assert row['preview'] is None
    assert service.media(identity, 'frame', 'S1-1') is None
    assert service.piece(project)['cover'].endswith('/S1-2')
    missing = root / 'ai-analysis/shots/frames/1.jpg'
    missing.write_bytes(b'jpeg')
    video = root / 'ai-analysis/shots/previews/S1.mp4'
    video.parent.mkdir()
    video.write_bytes(b'video')
    row = service.shots(identity)['shots'][0]
    assert row['frames'][1].endswith('/S1-1')
    assert row['preview'].endswith('/S1')
    assert service.media(identity, 'shot', 'S1') == video
    for path in (missing, root / 'ai-analysis/shots/frames/0.jpg', root / 'ai-analysis/shots/frames/2.jpg', video):
        path.unlink()
    assert service.shots(identity)['shots'][0]['frames'] == []
    assert service.piece(project)['cover'] is None


def test_manifest_missing_corrupt_and_unreadable(scene, monkeypatch):
    service, project, _, _, manifest = scene
    manifest.unlink()
    assert service.piece(project)['videos'] == 0
    manifest.write_text('{')
    with pytest.raises(ProjectStoreError):
        service.shots(project['id'])
    write(manifest, {'items': [None]})
    with pytest.raises(ProjectStoreError):
        service.piece(project)
    def failure(_):
        raise media_review.InboxManifestError('read_failed')
    monkeypatch.setattr(media_review, 'read_inbox_manifest', failure)
    with pytest.raises(ProjectStoreError):
        service.shots(project['id'])


def test_symlinks_and_authorization_are_rechecked(scene, tmp_path, monkeypatch):
    service, project, root, _, _ = scene
    frame = root / 'ai-analysis/shots/frames/0.jpg'
    frame.unlink()
    outside = tmp_path / 'private.jpg'
    outside.write_bytes(b'private')
    frame.symlink_to(outside)
    assert service.media(project['id'], 'frame', 'S1-0') is None
    assert all(not x.endswith('/S1-0') for x in service.shots(project['id'])['shots'][0]['frames'])
    def denied(_):
        raise ProjectStoreError('forbidden', 'denied')
    monkeypatch.setattr(service.store, 'local_workspace_path', denied)
    with pytest.raises(ProjectStoreError):
        service.media(project['id'], 'frame', 'S1-2')


def test_version_replacement_and_concurrent_readers(scene):
    service, project, root, evidence, _ = scene
    identity = project['id']
    service.shots(identity)
    doc = json.loads(evidence.read_text())
    doc['shots'][0]['id'] = 'S2'
    replacement = evidence.with_suffix('.new')
    write(replacement, doc)
    barrier = threading.Barrier(5)
    def read():
        barrier.wait()
        return service.shots(identity)['shots'][0]['id']
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(read) for _ in range(4)]
        barrier.wait()
        os.replace(replacement, evidence)
        assert set(f.result() for f in futures) <= {'S1', 'S2'}
    assert service.media(identity, 'frame', 'S1-0') is None
    assert service.media(identity, 'frame', 'S2-0') is not None


def test_repeated_reads_reuse_index_and_manifest_once_per_piece(scene, monkeypatch):
    service, project, root, _, _ = scene
    original = media_review.read_inbox_manifest
    calls = []
    def counted(workspace):
        result = original(workspace)
        calls.append(len(json.dumps(result[0]).encode()))
        return result
    monkeypatch.setattr(media_review, 'read_inbox_manifest', counted)
    service.piece(project)
    index = service._evidence_cache[root / 'ai-analysis/shots/shots.json'][2]
    timings = []
    for _ in range(20):
        start = time.perf_counter_ns()
        assert service.media(project['id'], 'frame', 'S1-0') is not None
        timings.append(time.perf_counter_ns() - start)
    assert len(calls) == 1
    assert service._evidence_cache[root / 'ai-analysis/shots/shots.json'][2] is index
    assert sorted(timings)[18] > 0  # P95 is available to the controller's benchmark.


def test_lookup_cost_against_linear_baseline_and_unrelated_projects(scene, monkeypatch):
    service, project, root, evidence, _ = scene
    doc = json.loads(evidence.read_text())
    template = doc['shots'][0]
    doc['shots'] = [{**template, 'id': f'S{i}'} for i in range(200)]
    write(evidence, doc)
    identity = project['id']
    original_read = media_review.read_json
    reads = []
    def observed(path, **kwargs):
        if Path(path) == evidence:
            reads.append(Path(path).stat().st_size)
        return original_read(path, **kwargs)
    monkeypatch.setattr(media_review, 'read_json', observed)
    assert service.media(identity, 'frame', 'S199-0') is not None
    index = service._evidence_cache[evidence][2]
    baseline_steps = sum(len(row['frames']) for row in doc['shots'])
    assert baseline_steps == 600 and len(index) == 800
    assert len(reads) == 1
    stats = []
    original_lstat = Path.lstat
    def counted_lstat(path, *args, **kwargs):
        stats.append(path)
        return original_lstat(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'lstat', counted_lstat)
    before = []
    after = []
    baseline = []
    lock_wait = []
    for phase in (before, after):
        if phase is after:
            for i in range(10):
                write(root.parent / f'unrelated-{i}' / 'ai-analysis/shots/shots.json', doc)
        for _ in range(20):
            start = time.perf_counter_ns()
            with service._evidence_lock:
                lock_wait.append(time.perf_counter_ns() - start)
            start = time.perf_counter_ns()
            assert service.media(identity, 'frame', 'S199-0') is not None
            phase.append(time.perf_counter_ns() - start)
            start = time.perf_counter_ns()
            assert next((frame for row in doc['shots'] for i, frame in enumerate(row['frames'])
                         if f"{row['id']}-{i}" == 'S199-0'), None)
            baseline.append(time.perf_counter_ns() - start)
    assert len(reads) == 1
    assert service._evidence_cache[evidence][2] is index
    # Report observations, not a flaky wall-clock threshold, for controller comparison.
    print({'baseline_frame_traversals': baseline_steps, 'indexed_lookup': 1,
           'evidence_opens': len(reads), 'evidence_bytes': sum(reads),
           'lstat_calls': len(stats), 'lock_wait_p95_ns': sorted(lock_wait)[37],
           'baseline_p95_ns': sorted(baseline)[37],
           'p95_ns_before': sorted(before)[18], 'p95_ns_after': sorted(after)[18]})


def test_intermediate_symlink_and_io_failure(scene, tmp_path, monkeypatch):
    service, project, root, _, _ = scene
    frames = root / 'ai-analysis/shots/frames'
    frames.rename(frames.with_name('actual-frames'))
    frames.symlink_to(frames.with_name('actual-frames'), target_is_directory=True)
    assert service.media(project['id'], 'frame', 'S1-0') is None
    assert service.shots(project['id'])['shots'][0]['frames'] == []
    frames.unlink()
    frames.with_name('actual-frames').rename(frames)
    original = Path.lstat
    def fail(path, *args, **kwargs):
        if path == frames:
            raise PermissionError('injected')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'lstat', fail)
    with pytest.raises(PermissionError):
        service.media(project['id'], 'frame', 'S1-0')


def test_output_cover_follows_poster_and_selected_frame_availability(scene):
    service, project, root, evidence, _ = scene
    document = json.loads(evidence.read_text())
    document['hook_candidates'] = []
    write(evidence, document)
    output = root / 'output/v1/preview.mp4'
    output.parent.mkdir(parents=True)
    output.write_bytes(b'video')
    identity = project['id']
    output_id = service.outputs(identity)[0]['id']
    assert service.piece(project)['cover'].endswith('/poster/' + output_id)
    frame = service.media(identity, 'poster', output_id)
    assert frame == root / 'ai-analysis/shots/frames/2.jpg'
    poster = root / 'ai-analysis/output-posters' / (output_id + '.jpg')
    poster.parent.mkdir()
    poster.write_bytes(b'poster')
    assert service.media(identity, 'poster', output_id) == poster
    poster.unlink()
    for path in frame.parent.glob('*.jpg'):
        path.unlink()
    assert service.piece(project)['cover'] is None
    assert service.media(identity, 'poster', output_id) is None

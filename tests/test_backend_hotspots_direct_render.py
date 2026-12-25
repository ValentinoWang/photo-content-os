"""Offline direct-render cache and boundary contract, using synthetic frames."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

import pytest
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]

from direct_video import media
from video_render import multi_shot


@pytest.fixture
def renderer(tmp_path, monkeypatch):
    font = tmp_path / 'font.ttf'
    font.write_bytes(b'font')
    monkeypatch.setenv('DIRECT_VIDEO_FONT', str(font))
    (tmp_path / 'shots').mkdir()
    monkeypatch.setattr(multi_shot, 'runtime_identity', lambda _: {'renderer': 'synthetic-v1'})
    monkeypatch.setattr(media.LocalMedia, '_render_derivatives', lambda self, root, shot, frames: {'frames': frames})
    calls = []
    modes = {}

    def render(request_file, frame_root, timeout, on_event):
        request = json.loads(request_file.read_text())
        sid = Path(request['html']).stem
        calls.append(sid)
        mode = modes.get(sid, 'normal')
        dark = Image.new('RGB', (64, 96), 'black')
        ImageDraw.Draw(dark).rectangle((8, 40, 55, 48), fill='white')
        blank = Image.new('RGB', (64, 96), 'black')
        for index in range(request['frames']):
            image = dark if mode == 'dark' else Image.new('RGB', (64, 96), (180, index % 256, int(sid) % 256))
            if (mode == 'first' and index == 0) or (mode == 'last' and index == request['frames'] - 1) or (mode == 'middle' and index == request['frames'] // 2):
                image = blank
            image.save(frame_root / f'frame-{index:06d}.png')
        (frame_root / 'boxes.json').write_text('{}')
        source = Path(request['html'])
        return {'status': 'completed', 'dependencies': [{'path': str(source), 'sha256': multi_shot.sha256(source)}]}

    monkeypatch.setattr(multi_shot, 'run_renderer', render)
    return calls, modes


def shot(root, sid='01', frames=6):
    (root / 'shots' / f'{sid}.html').write_text(f'<p>subtitle {sid}</p>')
    return {'shotId': sid, 'estimatedSeconds': frames / media.FPS, 'measuredSeconds': None}


@pytest.mark.parametrize('mode,index', [('first', 0), ('last', 5)])
def test_boundary_failure_names_shot_and_local_frame(tmp_path, renderer, mode, index):
    calls, modes = renderer
    value = shot(tmp_path)
    modes['01'] = mode
    with pytest.raises(multi_shot.RenderError, match=rf'Shot 01 local frame {index}') as error:
        media.LocalMedia().render(tmp_path, value)
    assert error.value.code == 'empty_shot_frame'
    assert calls == ['01']


def test_dark_visual_content_and_middle_frame_are_left_to_final_scan(tmp_path, renderer):
    calls, modes = renderer
    value = shot(tmp_path)
    modes['01'] = 'dark'
    assert media.LocalMedia().render(tmp_path, value)['frames'] == 6
    modes['01'] = 'middle'
    (tmp_path / 'shots/01.html').write_text('changed')
    assert media.LocalMedia().render(tmp_path, value)['frames'] == 6
    from video_tools.video_black_frames import frame_content
    with Image.open(tmp_path / 'cache/01/01/frames/frame-000003.png') as image:
        assert frame_content(image)['emptyDark']
    assert calls == ['01', '01']


def test_cache_rebuilds_on_corruption_clock_dependency_and_runtime(tmp_path, renderer, monkeypatch):
    calls, _ = renderer
    value = shot(tmp_path)
    instance = media.LocalMedia()
    instance.render(tmp_path, value)
    instance.render(tmp_path, value)
    assert calls == ['01']
    frame = tmp_path / 'cache/01/01/frames/frame-000002.png'
    frame.write_bytes(b'broken')
    instance.render(tmp_path, value)
    (tmp_path / 'cache/01/01/frames/boxes.json').write_text('{broken')
    instance.render(tmp_path, value)
    source = tmp_path / 'shots/01.html'
    stat = source.stat()
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1))
    instance.render(tmp_path, value)
    value['measuredSeconds'] = .21  # Same six frames, different final clock.
    instance.render(tmp_path, value)
    monkeypatch.setattr(multi_shot, 'runtime_identity', lambda _: {'renderer': 'synthetic-v2'})
    instance.render(tmp_path, value)
    assert calls == ['01'] * 6


@pytest.mark.parametrize('counts', [[219, 187, 200, 143, 194, 262, 169, 94, 112, 275], [612] * 7, [9]])
def test_full_and_incremental_frames_match_with_final_clock(tmp_path, renderer, monkeypatch, counts):
    calls, _ = renderer
    instance = media.LocalMedia()
    values = [shot(tmp_path, f'{index:02d}', count) for index, count in enumerate(counts, 1)]
    for value in values:
        instance.render(tmp_path, value)
    original = {value['shotId']: json.loads((tmp_path / 'cache' / value['shotId'] / 'shot-status.json').read_text())['shots'][0]['frame_hashes'] for value in values}
    before = media.manifest(tmp_path, values)
    (tmp_path / 'narration.wav').write_bytes(b'synthetic narration')
    compositions = []
    def compose(path, output):
        spec = json.loads(path.read_text())
        rows = []
        for row in spec['shots']:
            sid = row['id']
            entry = json.loads((output / 'render' / 'shot-status.json').read_text())['shots']
            hashes = next(item['frame_hashes'] for item in entry if item['id'] == sid)
            rows.append((sid, row['start_frame'], row['frames'], hashes, (tmp_path / 'shots' / row['html']).read_text()))
        payload = json.dumps({'shots': rows, 'audio': Path(spec['narration_wav']).read_bytes().decode(), 'fps': spec['fps']}).encode()
        candidate = output / 'candidate.mp4'
        candidate.write_bytes(payload)
        compositions.append(payload)
        return {'status': 'completed', 'candidate': str(candidate)}
    monkeypatch.setattr(media, 'compose', compose)
    import video_tools.video_candidate as candidate
    checked = []
    def check(path, *, frames, fps, narrated, diagnostic):
        checked.append((frames, fps, narrated))
        return {'playable': 'pass', 'frameCount': 'pass', 'blackFrames': 'pass', 'avOffsetSeconds': 0}
    monkeypatch.setattr(candidate, 'check_direct_output', check)
    job = {'shots': values, 'narration': {'status': 'ready'}}
    first_output = instance.compose(tmp_path, job)
    for value in values:
        instance.render(tmp_path, value)
    second_output = instance.compose(tmp_path, job)
    after = media.manifest(tmp_path, values)
    assert before == after
    assert first_output == second_output
    assert compositions[0] == compositions[1]
    assert checked == [(sum(counts), media.FPS, True)] * 2
    assert sum(row['frames'] for row in after['shots']) == sum(counts)
    assert [row['start_frame'] for row in after['shots']] == [sum(counts[:i]) for i in range(len(counts))]
    assert len(calls) == len(counts)
    for value in values:
        sid = value['shotId']
        assert json.loads((tmp_path / 'cache' / sid / 'shot-status.json').read_text())['shots'][0]['frame_hashes'] == original[sid]
    (tmp_path / 'shots' / f"{values[0]['shotId']}.html").write_text('edited subtitle')
    for value in values:
        instance.render(tmp_path, value)
    assert len(calls) == len(counts) + 1
    for value in values[1:]:
        sid = value['shotId']
        assert json.loads((tmp_path / 'cache' / sid / 'shot-status.json').read_text())['shots'][0]['frame_hashes'] == original[sid]


def test_silent_composition_runs_complete_final_check_and_rejects_middle_blank(tmp_path, renderer, monkeypatch):
    calls, modes = renderer
    value = shot(tmp_path)
    modes['01'] = 'middle'
    instance = media.LocalMedia()
    instance.render(tmp_path, value)
    encodes = []
    checked = []

    def ffmpeg(args):
        encodes.append(args)
        Path(args[-1]).write_bytes(b'synthetic video')

    def check(path, *, frames, fps, narrated, diagnostic):
        checked.append((frames, fps, narrated))
        return {'playable': 'pass', 'frameCount': 'pass', 'blackFrames': 'fail', 'avOffsetSeconds': None}

    monkeypatch.setattr(media, 'run_ffmpeg', ffmpeg)
    import video_tools.video_candidate as candidate
    monkeypatch.setattr(candidate, 'check_direct_output', check)
    with pytest.raises(media.OutputCheckError):
        instance.compose(tmp_path, {'shots': [value], 'narration': {'status': 'none'}})
    assert calls == ['01']
    assert len(encodes) == 2
    assert checked == [(6, media.FPS, False)]
    assert not (tmp_path / 'output.mp4').exists()


def test_cache_missing_frame_rebuilds_before_boundary_check(tmp_path, renderer):
    calls, _ = renderer
    value = shot(tmp_path)
    instance = media.LocalMedia()
    instance.render(tmp_path, value)
    (tmp_path / 'cache/01/01/frames/frame-000005.png').unlink()
    instance.render(tmp_path, value)
    assert calls == ['01', '01']


@pytest.mark.parametrize('narrated', [False, True])
def test_composition_repeats_complete_check_and_preserves_clock(tmp_path, renderer, monkeypatch, narrated):
    calls, _ = renderer
    values = [shot(tmp_path, f'{i:02d}', frames) for i, frames in enumerate([4, 7, 5], 1)]
    instance = media.LocalMedia()
    for value in values:
        instance.render(tmp_path, value)
    if narrated:
        (tmp_path / 'narration.wav').write_bytes(b'synthetic narration')
    records = []
    checks = []

    def ffmpeg(args):
        records.append(tuple(args))
        Path(args[-1]).write_bytes(b'synthetic candidate')

    def compose(path, output):
        spec = json.loads(path.read_text())
        records.append((tuple((s['id'], s['frames'], s['start_frame']) for s in spec['shots']), Path(spec['narration_wav']).read_bytes()))
        candidate = output / 'candidate.mp4'
        candidate.write_bytes(b'synthetic candidate')
        return {'status': 'completed', 'candidate': str(candidate)}

    def check(path, *, frames, fps, narrated, diagnostic):
        checks.append((frames, fps, narrated, path.read_bytes()))
        return {'playable': 'pass', 'frameCount': 'pass', 'blackFrames': 'pass', 'avOffsetSeconds': 0 if narrated else None}

    monkeypatch.setattr(media, 'run_ffmpeg', ffmpeg)
    monkeypatch.setattr(media, 'compose', compose)
    monkeypatch.setattr(media, '_has_audio_track', lambda path: True)
    import video_tools.video_candidate as candidate
    monkeypatch.setattr(candidate, 'check_direct_output', check)
    job = {'shots': values, 'narration': {'status': 'ready' if narrated else 'none'}}
    first = instance.compose(tmp_path, job)
    first_records = list(records)
    for value in values:
        instance.render(tmp_path, value)
    records.clear()
    second = instance.compose(tmp_path, job)
    assert first == second
    assert records == first_records
    assert checks == [(16, media.FPS, narrated, b'synthetic candidate')] * 2
    assert calls == ['01', '02', '03']


@pytest.mark.parametrize('damage', ['corrupt_frame', 'lost_clock'])
def test_composition_rebuilds_damaged_cached_frame(tmp_path, renderer, monkeypatch, damage):
    calls, _ = renderer
    value = shot(tmp_path)
    instance = media.LocalMedia()
    instance.render(tmp_path, value)
    if damage == 'lost_clock':
        (tmp_path / 'cache/01/direct-evidence.json').unlink()
        value['measuredSeconds'] = .21  # Same six frames, different narration clock.
    else:
        (tmp_path / 'cache/01/01/frames/frame-000002.png').write_bytes(b'corrupt')
    monkeypatch.setattr(media, 'run_ffmpeg', lambda args: Path(args[-1]).write_bytes(b'candidate'))
    monkeypatch.setattr(media, '_has_audio_track', lambda path: True)
    import video_tools.video_candidate as candidate
    monkeypatch.setattr(candidate, 'check_direct_output', lambda *args, **kwargs: {
        'playable': 'pass', 'frameCount': 'pass', 'blackFrames': 'pass', 'avOffsetSeconds': None})
    result = instance.compose(tmp_path, {'shots': [value], 'narration': {'status': 'none'}})
    assert result['frames'] == 6
    assert calls == ['01', '01']


def test_narrated_missing_av_offset_raises_output_check_error(tmp_path, renderer, monkeypatch):
    value = shot(tmp_path)
    instance = media.LocalMedia()
    instance.render(tmp_path, value)
    (tmp_path / 'narration.wav').write_bytes(b'synthetic narration')

    def compose(path, output):
        candidate_path = output / 'candidate.mp4'
        candidate_path.write_bytes(b'synthetic candidate')
        return {'status': 'completed', 'candidate': str(candidate_path)}

    monkeypatch.setattr(media, 'compose', compose)
    import video_tools.video_candidate as candidate
    monkeypatch.setattr(candidate, 'check_direct_output', lambda *args, **kwargs: {
        'playable': 'pass', 'frameCount': 'pass', 'blackFrames': 'pass', 'avOffsetSeconds': None})
    with pytest.raises(media.OutputCheckError) as exc_info:
        instance.compose(tmp_path, {'shots': [value], 'narration': {'status': 'ready'}})
    assert exc_info.value.checks['avOffsetSeconds'] is None


def test_silent_compose_real_ffmpeg_has_audio_track_and_stripped_fails(tmp_path, monkeypatch):
    import shutil
    from edit_backends.editors.kdenlive_render import probe_media
    from video_tools.video_candidate import ffmpeg as real_ffmpeg

    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('FFmpeg/FFprobe unavailable')

    font = tmp_path / 'font.ttf'
    font.write_bytes(b'synthetic font')
    monkeypatch.setenv('DIRECT_VIDEO_FONT', str(font))
    (tmp_path / 'shots').mkdir()
    sid = '01'
    frames_count = 6
    html_path = tmp_path / 'shots' / f'{sid}.html'
    html_path.write_text('<p>silent</p>')
    item = {'shotId': sid, 'estimatedSeconds': frames_count / media.FPS, 'measuredSeconds': None}
    manifest_path = tmp_path / 'manifests' / f'{sid}.json'
    multi_shot.write_json(manifest_path, media.manifest(tmp_path, [item]))
    loaded = multi_shot.load_manifest(manifest_path)
    frame_root = tmp_path / 'cache' / sid / sid / 'frames'
    frame_root.mkdir(parents=True)
    for i in range(frames_count):
        Image.new('RGB', (108, 192), (30, 120, 200)).save(frame_root / f'frame-{i:06d}.png')
    entry = {
        'id': sid,
        'status': 'completed',
        'frames_dir': str(frame_root),
        'attempts': 1,
        'fingerprint': multi_shot.fingerprint(
            multi_shot.request_for(loaded, loaded['shots'][0], transparent=False),
            {'synthetic': 'silent-track'},
        ),
        'frame_hashes': [multi_shot.sha256(frame_root / f'frame-{i:06d}.png') for i in range(frames_count)],
        'dependencies': [{'path': str(html_path), 'sha256': multi_shot.sha256(html_path)}],
    }
    multi_shot.write_json(tmp_path / 'cache' / sid / 'shot-status.json', {'shots': [entry]})

    monkeypatch.setattr(multi_shot, 'runtime_identity', lambda _: {'synthetic': 'silent-track'})
    monkeypatch.setattr(multi_shot, 'run_renderer', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('unexpected rerender')))
    job = {'shots': [item], 'narration': {'status': 'none'}}
    result = media.LocalMedia().compose(tmp_path, job)
    assert result['checks']['playable'] == 'pass'
    assert result['checks']['frameCount'] == 'pass'
    assert result['checks']['blackFrames'] == 'pass'
    assert result['checks']['avOffsetSeconds'] is None

    out = tmp_path / 'output.mp4'
    streams = probe_media(out)['streams']
    assert len([s for s in streams if s.get('codec_type') == 'audio']) == 1
    assert media._has_audio_track(out) is True

    # Negative case: stripping the silent audio track makes the check fail.
    stripped = tmp_path / 'stripped.mp4'
    real_ffmpeg(['-i', str(out), '-map', '0:v:0', '-an', '-c:v', 'copy', str(stripped)])
    assert media._has_audio_track(stripped) is False

    neg_dir = tmp_path / 'neg'
    neg_dir.mkdir()
    (neg_dir / 'shots').mkdir()
    (neg_dir / 'shots' / f'{sid}.html').write_text('<p>silent</p>')
    neg_manifest = neg_dir / 'manifests' / f'{sid}.json'
    multi_shot.write_json(neg_manifest, media.manifest(neg_dir, [item]))
    neg_loaded = multi_shot.load_manifest(neg_manifest)
    neg_frames = neg_dir / 'cache' / sid / sid / 'frames'
    neg_frames.mkdir(parents=True)
    for i in range(frames_count):
        Image.new('RGB', (108, 192), (30, 120, 200)).save(neg_frames / f'frame-{i:06d}.png')
    neg_entry = {
        'id': sid,
        'status': 'completed',
        'frames_dir': str(neg_frames),
        'attempts': 1,
        'fingerprint': multi_shot.fingerprint(
            multi_shot.request_for(neg_loaded, neg_loaded['shots'][0], transparent=False),
            {'synthetic': 'silent-track'},
        ),
        'frame_hashes': [multi_shot.sha256(neg_frames / f'frame-{i:06d}.png') for i in range(frames_count)],
        'dependencies': [{'path': str(neg_dir / 'shots' / f'{sid}.html'), 'sha256': multi_shot.sha256(neg_dir / 'shots' / f'{sid}.html')}],
    }
    multi_shot.write_json(neg_dir / 'cache' / sid / 'shot-status.json', {'shots': [neg_entry]})
    real_run_ffmpeg = media.run_ffmpeg

    def strip_audio_on_mux(args):
        if args[-1].endswith('output.pending.mp4'):
            import shutil as _sh
            _sh.copyfile(stripped, args[-1])
            return
        real_run_ffmpeg(args)

    monkeypatch.setattr(media, 'run_ffmpeg', strip_audio_on_mux)
    with pytest.raises(media.OutputCheckError) as exc_info:
        media.LocalMedia().compose(neg_dir, job)
    assert exc_info.value.checks['audioTrack'] == 'fail'
    assert not (neg_dir / 'output.mp4').exists()

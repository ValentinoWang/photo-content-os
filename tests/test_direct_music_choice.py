"""S05a tests: direct form drafts, atomic change_track, rollback, stop/progress, narration recovery, and landscape clips."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import http.client
import io
import json
import math
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import threading
import time
import uuid
import wave

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]

from direct_video import generate as gen_mod
from direct_video.generate import DirectVideoError, Generator
from direct_video.media import FPS, LocalMedia
from studio.direct.video import DirectVideo
from studio.server import serve
from test_r276_direct_video import FakeMedia, FakeModel, design, html, wav
from tests._studio_page import approve_ask, session_cookie


def _synth_wav(path: Path, freq: float, duration: float, rate: int = 48000) -> str:
    """Write a mono 16-bit PCM sine wave WAV and return its SHA-256 hex."""
    n = int(round(duration * rate))
    buf = bytearray(n * 2)
    amp = 16000
    for i in range(n):
        sample = int(amp * math.sin(2.0 * math.pi * freq * i / rate))
        struct.pack_into('<h', buf, i * 2, sample)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(bytes(buf))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _dominant_freq(wav_path: Path, start_s: float = 0.2, dur_s: float = 0.5) -> float:
    """Estimate dominant frequency via zero-crossing rate on a PCM WAV."""
    with wave.open(str(wav_path), 'rb') as wf:
        rate = wf.getframerate()
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        wf.setpos(int(start_s * rate))
        raw = wf.readframes(int(dur_s * rate))
    assert sw == 2
    samples = [
        struct.unpack_from('<h', raw, i * 2 * ch)[0]
        for i in range(len(raw) // (2 * ch))
    ]
    crossings = sum(
        1 for a, b in zip(samples, samples[1:])
        if (a < 0 <= b) or (a > 0 >= b)
    )
    return crossings / (2.0 * (len(samples) / rate))


def _make_track(media_root: Path, *, title: str, freq: float, bpm: int, bars: int = 12,
                track_id: str | None = None, write_audio: bool = True) -> dict:
    """Create a schema-v2 synthetic track + schema-valid analysis + library index entry."""
    beat_sec = 60.0 / bpm
    bar_sec = 4.0 * beat_sec
    duration = round(bars * bar_sec, 3)
    beats = [round(i * beat_sec, 3) for i in range(bars * 4)]
    downbeats = [beats[i] for i in range(0, len(beats), 4)]
    music_root = media_root / 'library' / 'music'
    if track_id is None:
        tmp = media_root / f'_tmp_{uuid.uuid4().hex}.wav'
        track_id = _synth_wav(tmp, freq, duration)
        folder = music_root / track_id
        folder.mkdir(parents=True, exist_ok=True)
        audio_path = folder / 'audio.wav'
        tmp.replace(audio_path)
    else:
        folder = music_root / track_id
        folder.mkdir(parents=True, exist_ok=True)
        audio_path = folder / 'audio.wav'
        if write_audio:
            _synth_wav(audio_path, freq, duration)
    imported_at = '2026-12-25T00:00:00Z'
    pid = f'synth_{track_id[:12]}'
    track_doc = {
        'schema_version': 2,
        'title': title,
        'artist': '合成测试',
        'album': None,
        'platform': 'local',
        'platform_id': pid,
        'original_url': f'local://{pid}',
        'imported_at': imported_at,
        'file_sha256': track_id,
        'audio_file': 'audio.wav',
        'sources': [{
            'platform': 'local',
            'platform_id': pid,
            'kind': 'file',
            'original_url': f'local://{pid}',
            'imported_at': imported_at,
        }],
        'duration_seconds': duration,
        'sample_rate_hz': 48000,
        'loudness_lufs': -14.0,
        'loudness_status': 'measured',
    }
    (folder / 'track.json').write_text(json.dumps(track_doc, ensure_ascii=False), encoding='utf-8')
    index_path = music_root / 'index.json'
    if index_path.exists():
        index_doc = json.loads(index_path.read_text(encoding='utf-8'))
        tracks = [t for t in index_doc.get('tracks', []) if t.get('file_sha256') != track_id]
    else:
        tracks = []
    tracks.append(track_doc)
    index_path.write_text(json.dumps({'schema_version': 2, 'tracks': tracks}, ensure_ascii=False), encoding='utf-8')
    analysis = {
        'schema_version': 1,
        'file_sha256': track_id,
        'duration_seconds': duration,
        'registry_version': 1,
        'beat': {
            'status': 'done',
            'beats': beats,
            'downbeats': downbeats,
            'beat_energy': [0.5] * len(beats),
            'sections': [{'start': 0, 'end': duration, 'kind': 'quiet'}],
            'package_versions': {'beat-this': '1.1.0'},
            'models': ['beat-this-final0'],
            'registry_version': 1,
        },
        'tags': {
            'status': 'failed',
            'failure': {
                'code': 'not_run',
                'retryable': True,
            },
        },
    }
    (folder / 'analysis.json').write_text(json.dumps(analysis), encoding='utf-8')
    return {'id': track_id, 'title': title, 'bpm': bpm, 'freq': freq, 'folder': folder, 'audio': audio_path}


class _PromoComposeMedia(FakeMedia):
    """Fake renderer that writes all 10 per-shot derived artifacts and preserves premix audio."""
    def __init__(self, *, fail_render_shot: str | None = None, on_render=None, tag: str = 'v1'):
        super().__init__()
        self.fail_render_shot = fail_render_shot
        self.on_render = on_render
        self.tag = tag

    def render(self, root, shot):
        if self.on_render is not None:
            self.on_render(root, shot)
        if self.fail_render_shot == shot['shotId']:
            raise RuntimeError('injected render failure')
        sid = shot['shotId']
        seconds = shot.get('measuredSeconds') or shot.get('estimatedSeconds')
        token = f'{self.tag}:{sid}:{seconds}:{(root / "shots" / (sid + ".html")).read_text(encoding="utf-8")}'
        digest = hashlib.sha256(token.encode('utf-8')).hexdigest()

        poster = root / 'posters' / f'{sid}.jpg'
        poster.parent.mkdir(parents=True, exist_ok=True)
        poster.write_bytes(f'poster:{digest}'.encode('utf-8'))

        boxes = root / 'boxes' / f'{sid}.json'
        boxes.parent.mkdir(parents=True, exist_ok=True)
        boxes.write_text(json.dumps([{'id': f'b-{digest[:8]}', 'name': self.tag, 'x': 0, 'y': 0, 'w': 10, 'h': 10}]), encoding='utf-8')

        rf = root / 'review-frames' / sid
        rf.mkdir(parents=True, exist_ok=True)
        for n in (3, 6, 9):
            (rf / f'{n}.jpg').write_bytes(f'rf:{n}:{digest}'.encode('utf-8'))

        clip = root / 'clips' / f'{sid}.mp4'
        clip.parent.mkdir(parents=True, exist_ok=True)
        clip.write_bytes(f'clip:{digest}'.encode('utf-8'))

        cache = root / 'cache' / sid
        cache.mkdir(parents=True, exist_ok=True)
        (cache / 'shot-status.json').write_text(json.dumps({'status': 'completed', 'digest': digest}), encoding='utf-8')

        manifest = root / 'manifests' / f'{sid}.json'
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps({'id': sid, 'seconds': seconds, 'digest': digest}), encoding='utf-8')

        self.rendered.append(sid)
        return {'status': 'measured', 'digest': digest, 'warnings': []}

    def compose(self, root, job):
        self.composed.append(copy.deepcopy(job))
        promo_comp = job.get('_promoComposition')
        if promo_comp and promo_comp.get('audio'):
            src = Path(promo_comp['audio'])
            if src.is_file():
                (root / 'output.audio.wav').write_bytes(src.read_bytes())
        (root / 'output.mp4').write_bytes(f'video:{job.get("promo", {}).get("trackId", "")}'.encode())
        return {
            'frames': 120,
            'durationSeconds': 4.0,
            'checks': {'playable': 'pass', 'frameCount': 'pass', 'blackFrames': 'pass', 'avOffsetSeconds': 0},
        }


def _snapshot_tree(root: Path, sids: list[str]) -> dict[str, str]:
    """Fingerprint job.json and all 10 per-shot derived artifact paths."""
    snap: dict[str, str] = {}
    rels = ['job.json']
    for sid in sids:
        rels.extend([
            f'shots/{sid}.html',
            f'posters/{sid}.jpg',
            f'boxes/{sid}.json',
            f'review-frames/{sid}',
            f'clips/{sid}.mp4',
            f'cache/{sid}',
            f'manifests/{sid}.json',
            f'checks/{sid}.json',
            f'checks/layout/{sid}.json',
            f'versions/{sid}',
        ])
    for rel in rels:
        p = root / rel
        if p.exists() or p.is_symlink():
            snap[rel] = gen_mod._path_digest(p)
        else:
            snap[rel] = 'MISSING'
    return snap


def _make_promo_job(state_dir: Path, track: dict, *, shots: list[dict] | None = None,
                    model=None, media=None) -> tuple[Generator, dict, FakeModel, FakeMedia]:
    from direct_video import recipe_library
    rid = recipe_library.load_index()[0]['id']
    if shots is None:
        shots = [
            {'visual': '展示产品主界面', 'text': '产品', 'recipeId': rid, 'bars': 2},
            {'visual': '展示核心指标', 'text': '指标', 'recipeId': rid, 'bars': 2},
        ]
    body = {
        'kind': 'promo',
        'style': '浅底图解',
        'promo': {
            'brief': '介绍产品',
            'trackId': track['id'],
            'startBar': 1,
            'fadeOutSeconds': 1,
            'shots': shots,
        },
    }
    model = model or FakeModel()
    media = media or _PromoComposeMedia()
    gen = Generator(state_dir, model_call=model, media=media)
    job = gen.create('project1', body, background=False)
    gen.generate('project1', job['jobId'])
    job = gen.read('project1', job['jobId'])
    assert job['status'] == 'ready'
    gen._compose('project1', job['jobId'])
    job = gen.read('project1', job['jobId'])
    assert job['status'] == 'done' and job['output']['status'] == 'ready'
    return gen, job, model, media


def _wait_done(gen: Generator, project_id: str, job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = gen.read(project_id, job_id)
        if (project_id, job_id) not in gen.active and job['status'] in {'ready', 'done', 'failed'}:
            return job
        time.sleep(0.02)
    return gen.read(project_id, job_id)


def _start_api(tmp_path: Path, *, media=None, model=None):
    server = serve(state_dir=tmp_path, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, 'direct_video')
    )
    app.direct_video.generator.model_call = model or FakeModel()
    app.direct_video.generator.media = media or _PromoComposeMedia()
    host = f'127.0.0.1:{server.server_address[1]}'
    cookie, origin = session_cookie(server, app)

    def send(path, method='GET', body=None, headers=None):
        conn = http.client.HTTPConnection(host, timeout=15)
        data = json.dumps(body, ensure_ascii=False).encode('utf-8') if isinstance(body, dict) else body
        hdrs = {'Host': host, 'Content-Type': 'application/json', **(headers or {})}
        conn.request(method, path, data, hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        parsed = json.loads(raw) if resp.getheader('Content-Type', '').startswith('application/json') else raw
        conn.close()
        return resp.status, dict(resp.getheaders()), parsed

    _, _, boot = send('/api/bootstrap')
    csrf = boot['csrfToken']
    base_hdrs = {'X-Content-OS-CSRF': csrf, 'Cookie': cookie, 'Origin': origin}

    def desk_run(op: str, body: dict, *, key: str | None = None):
        hdrs = {**base_hdrs, 'Idempotency-Key': key or uuid.uuid4().hex}
        return send(f'/api/desk/run/{op}', 'POST', body, hdrs)

    _, _, created = send('/api/projects', 'POST', {'title': '直出测试'}, {**base_hdrs, 'Idempotency-Key': uuid.uuid4().hex})
    pid = created['project']['id']

    def close():
        deadline = time.monotonic() + 10
        while app.direct_video.generator.active and time.monotonic() < deadline:
            time.sleep(0.01)
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    return {
        'server': server,
        'app': app,
        'pid': pid,
        'csrf': csrf,
        'base_hdrs': base_hdrs,
        'send': send,
        'desk_run': desk_run,
        'close': close,
    }


def _copy_state(src: Path, dst: Path) -> None:
    import shutil
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)


def _setup_mixed_rewrite_retime_job(state_dir: Path, media_root: Path):
    """2-shot job: shot 01 needs rewrite (D=4.0 > 3.2s), shot 02 only rerenders (D=2.0 <= 3.2s)."""
    from direct_video import recipe_library
    rid = recipe_library.load_index()[0]['id']
    track_a = _make_track(media_root, title='旧歌', freq=440.0, bpm=120, bars=12)  # 2 bars = 4.0s
    track_b = _make_track(media_root, title='新歌', freq=880.0, bpm=150, bars=12)  # 2 bars = 3.2s
    gen, job, model, media = _make_promo_job(
        state_dir,
        track_a,
        shots=[
            {'visual': '第一镜需要重写', 'text': '一', 'recipeId': rid, 'bars': 2},
            {'visual': '第二镜只重画', 'text': '二', 'recipeId': rid, 'bars': 2},
        ],
        media=_PromoComposeMedia(tag='old'),
    )
    root = gen.path('project1', job['jobId'])
    # Make shot 02 animation shorter (D=2.0) so 3.2s fits without rewriting.
    (root / 'shots' / '02.html').write_text(html(2.0, '第二镜短动画', (1920, 1080)), encoding='utf-8')
    # Re-render shot 02 with old media so snapshots match on disk.
    media.render(root, {**job['shots'][1], 'measuredSeconds': 4.0})
    with gen.lock:
        current = gen.read('project1', job['jobId'])
        current['shots'][0]['measuredSeconds'] = 4.0
        current['shots'][1]['measuredSeconds'] = 4.0
        gen.save(root, current)
        job = current
    return gen, job, track_a, track_b


def test_remix_same_bar_length_skips_claude_and_render_and_swaps_audio(tmp_path, monkeypatch):
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    track_a = _make_track(media_root, title='曲目A', freq=440.0, bpm=120, bars=12)
    track_b = _make_track(media_root, title='曲目B', freq=880.0, bpm=120, bars=12)

    gen, job, model, media = _make_promo_job(tmp_path / 'state', track_a)
    root = gen.path('project1', job['jobId'])
    freq_a = _dominant_freq(root / 'output.audio.wav')
    assert abs(freq_a - 440.0) < 15.0

    calls_before = len(model.calls)
    renders_before = len(media.rendered)

    updated, mode = gen.change_track('project1', job['jobId'], track_b['id'], 1, job['updatedAt'])
    assert mode == 'remix'
    assert updated['promo']['trackId'] == track_b['id']
    assert updated['promo']['trackTitle'] == '曲目B'
    assert updated['output']['status'] == 'none'
    assert len(model.calls) == calls_before
    assert len(media.rendered) == renders_before

    gen._compose('project1', job['jobId'])
    recomposed = gen.read('project1', job['jobId'])
    assert recomposed['output']['status'] == 'ready'
    assert len(model.calls) == calls_before
    assert len(media.rendered) == renders_before
    freq_b = _dominant_freq(root / 'output.audio.wav')
    assert abs(freq_b - 880.0) < 15.0


def test_retime_longer_bar_rerenders_only_changed_shots_and_updates_all_derived(tmp_path, monkeypatch):
    from direct_video import recipe_library
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    track_a = _make_track(media_root, title='曲目A', freq=440.0, bpm=120, bars=12)  # bar=2.0s
    track_b = _make_track(media_root, title='曲目B', freq=660.0, bpm=96, bars=12)   # bar=2.5s
    rid = recipe_library.load_index()[0]['id']

    media = _PromoComposeMedia(tag='old')
    gen, job, model, _ = _make_promo_job(
        tmp_path / 'state',
        track_a,
        shots=[
            {'visual': '固定小节镜头', 'text': '一', 'recipeId': rid, 'bars': 2},
            {'visual': '自动小节镜头', 'text': '二', 'recipeId': rid, 'bars': 'auto'},
        ],
        media=media,
    )
    root = gen.path('project1', job['jobId'])
    (root / 'shots' / '01.html').write_text(html(4.0, '镜头一', (1920, 1080)), encoding='utf-8')
    (root / 'shots' / '02.html').write_text(html(2.0, '镜头二', (1920, 1080)), encoding='utf-8')
    with gen.lock:
        current = gen.read('project1', job['jobId'])
        current['shots'][0]['measuredSeconds'] = 4.0
        current['shots'][1]['measuredSeconds'] = 2.5
        gen.save(root, current)
        job = current

    old_clip = (root / 'clips' / '01.mp4').read_bytes()
    old_rf = [(root / 'review-frames' / '01' / f'{n}.jpg').read_bytes() for n in (3, 6, 9)]
    old_ver_count = len(job['shots'][0]['versions'])

    calls_before = len(model.calls)
    media.rendered.clear()
    media.tag = 'new'

    updated, mode = gen.change_track('project1', job['jobId'], track_b['id'], 1, job['updatedAt'])
    assert mode == 'retime'
    assert len(model.calls) == calls_before
    assert media.rendered == ['01']
    assert updated['shots'][0]['measuredSeconds'] == 5.0
    assert updated['promo']['trackId'] == track_b['id']
    # All derived artifacts for shot 01 must reflect the new render + new version
    new_clip = (root / 'clips' / '01.mp4').read_bytes()
    new_rf = [(root / 'review-frames' / '01' / f'{n}.jpg').read_bytes() for n in (3, 6, 9)]
    assert new_clip != old_clip and b'new' not in new_clip or new_clip != old_clip
    assert all(n != o for n, o in zip(new_rf, old_rf))
    assert len(updated['shots'][0]['versions']) == old_ver_count + 1
    new_ver_dir = gen.version_dir(root, '01', updated['shots'][0]['currentVersion'])
    assert (new_ver_dir / 'clip.mp4').read_bytes() == new_clip
    assert (new_ver_dir / 'poster.jpg').read_bytes() == (root / 'posters' / '01.jpg').read_bytes()
    assert (new_ver_dir / 'code.html').is_file()
    assert (new_ver_dir / 'checks.json').is_file()


def test_shorter_bar_requires_428_approval_and_leaves_job_bytes_unchanged(tmp_path, monkeypatch):
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    track_a = _make_track(media_root, title='慢歌', freq=440.0, bpm=120, bars=12)  # 2 bars = 4.0s
    track_b = _make_track(media_root, title='快歌', freq=880.0, bpm=150, bars=12)  # 2 bars = 3.2s

    api = _start_api(tmp_path / 'state')
    try:
        from direct_video import recipe_library
        rid = recipe_library.load_index()[0]['id']
        gen = api['app'].direct_video.generator
        pid = api['pid']
        job = gen.create(pid, {
            'kind': 'promo',
            'style': '浅底图解',
            'promo': {
                'brief': '介绍产品',
                'trackId': track_a['id'],
                'startBar': 1,
                'fadeOutSeconds': 1,
                'shots': [
                    {'visual': '第一镜', 'text': '一', 'recipeId': rid, 'bars': 2},
                    {'visual': '第二镜', 'text': '二', 'recipeId': rid, 'bars': 2},
                ],
            },
        }, background=False)
        gen.generate(pid, job['jobId'])
        job = gen.read(pid, job['jobId'])
        gen._compose(pid, job['jobId'])
        job = gen.read(pid, job['jobId'])

        root = gen.path(pid, job['jobId'])
        job_path = root / 'job.json'
        before_bytes = job_path.read_bytes()

        with pytest.raises(DirectVideoError) as exc:
            gen.change_track(pid, job['jobId'], track_b['id'], 1, job['updatedAt'])
        assert exc.value.code == 'rewrite_approval_required'
        assert exc.value.details['count'] == 2
        assert exc.value.details['billing'] == 'quota'
        assert '重写 2 镜' in exc.value.details['message']
        assert job_path.read_bytes() == before_bytes

        status, _, parsed = api['desk_run']('direct.music', {
            'projectId': pid,
            'jobId': job['jobId'],
            'trackId': track_b['id'],
            'startBar': 1,
            'expectedUpdatedAt': job['updatedAt'],
        })
        assert status == 428, parsed
        assert parsed['ask']['billing'] == 'quota'
        assert parsed['ask']['calls'] == 2
        assert parsed['ask']['cap'] is None
        assert job_path.read_bytes() == before_bytes

        d_status, d_body = approve_ask(api['server'], parsed['askId'], api['csrf'], app=api['app'])
        assert d_status == 200, d_body
        exec_id = d_body['data']['executionId']
        desk_job_id = 'desk-' + exec_id
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            s_code, _, s_body = api['desk_run']('jobs.show', {'jobId': desk_job_id})
            if s_code == 200 and s_body['data']['state'] in {'done', 'failed'}:
                break
            time.sleep(0.05)
        assert s_body['data']['state'] == 'done', s_body
        after = gen.read(pid, job['jobId'])
        assert after['promo']['trackId'] == track_b['id']
        assert all(s['measuredSeconds'] == 3.2 for s in after['shots'])
        # Rewrite uses timed_call and leaves write records in metrics.json
        events = json.loads((root / 'metrics.json').read_text(encoding='utf-8'))
        requested_writes = [e for e in events if e['phase'] == 'write' and e.get('instructionKind') == 'requested']
        assert len(requested_writes) == 2
    finally:
        api['close']()


def test_exhaustive_kill_9_at_every_rename_and_before_journal_unlink(tmp_path, monkeypatch):
    """Kill child process at every rename #k and right after job.json swap before journal unlink."""
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    base_state = tmp_path / 'base_state'
    gen, job, _, track_b = _setup_mixed_rewrite_retime_job(base_state, media_root)
    job_id = job['jobId']
    sids = ['01', '02']
    old_snap = _snapshot_tree(gen.path('project1', job_id), sids)

    # First perform one dry run on a copy to record total rename count and exact new snapshot.
    ref_state = tmp_path / 'ref_state'
    _copy_state(base_state, ref_state)
    count = 0
    orig_rename = gen_mod._swap_rename

    def counting_rename(src, dst):
        nonlocal count
        count += 1
        orig_rename(src, dst)

    monkeypatch.setattr(gen_mod, '_swap_rename', counting_rename)
    ref_gen = Generator(ref_state, model_call=FakeModel(), media=_PromoComposeMedia(tag='new'))
    ref_gen.change_track('project1', job_id, track_b['id'], 1, job['updatedAt'], allow_rewrite=True)
    new_snap = _snapshot_tree(ref_gen.path('project1', job_id), sids)
    assert new_snap != old_snap
    assert count >= 10
    monkeypatch.setattr(gen_mod, '_swap_rename', orig_rename)

    # Test every k in 1..count (SIGKILL inside rename #k) plus 'post_job' (after job.json rename, before unlink)
    points = [*range(1, count + 1), 'post_job']

    def run_point(pt):
        run_state = tmp_path / f'kill_{pt}'
        _copy_state(base_state, run_state)
        if pt == 'post_job':
            trigger = """
_orig_unlink = Path.unlink
def _kill_on_journal(self, missing_ok=False):
    if self.name.startswith('.music-swap-') and self.name.endswith('.json'):
        os.kill(os.getpid(), signal.SIGKILL)
    return _orig_unlink(self, missing_ok=missing_ok)
Path.unlink = _kill_on_journal
"""
        else:
            trigger = f"""
_seen = 0
_orig_swap = gen_mod._swap_rename
def _kill_at(src, dst):
    global _seen
    _seen += 1
    if _seen == {pt}:
        os.kill(os.getpid(), signal.SIGKILL)
    return _orig_swap(src, dst)
gen_mod._swap_rename = _kill_at
"""
        script = f"""
import os, signal, sys
from pathlib import Path
sys.path[:0] = [{str(ROOT)!r}, {str(ROOT / 'scripts')!r}, {str(ROOT / 'tests')!r}]
from direct_video import generate as gen_mod
from direct_video.generate import Generator
from test_direct_music_choice import _PromoComposeMedia
from test_r276_direct_video import FakeModel
{trigger}
g = Generator(Path({str(run_state)!r}), model_call=FakeModel(), media=_PromoComposeMedia(tag='new'))
g.change_track('project1', {job_id!r}, {track_b['id']!r}, 1, {job['updatedAt']!r}, allow_rewrite=True)
"""
        env = {**os.environ, 'LOCAL_MEDIA_ROOT': str(media_root), 'PYTHONPATH': f'{ROOT}:{ROOT / "tests"}'}
        proc = subprocess.run([sys.executable, '-c', script], env=env, capture_output=True)
        assert proc.returncode == -signal.SIGKILL, f'point={pt} rc={proc.returncode} err={proc.stderr.decode()}'

        restarted = Generator(run_state, model_call=FakeModel(), media=_PromoComposeMedia(tag='after'))
        root = restarted.path('project1', job_id)
        snap = _snapshot_tree(root, sids)
        assert snap == old_snap or snap == new_snap, f'point={pt} mixed state!'
        assert snap == old_snap, f'point={pt} expected rollback to old before journal unlink'
        assert not gen_mod._music_swap_journals(root)
        assert not list(root.glob('.music-stage-*'))

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(run_point, points))


def test_enospc_at_rename_rolls_back_immediately_and_retries_cleanly(tmp_path, monkeypatch):
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    state_dir = tmp_path / 'state'
    gen, job, _, track_b = _setup_mixed_rewrite_retime_job(state_dir, media_root)
    root = gen.path('project1', job['jobId'])
    old_snap = _snapshot_tree(root, ['01', '02'])

    orig_rename = gen_mod._swap_rename
    seen = 0

    def fail_at_5(src, dst):
        nonlocal seen
        seen += 1
        if seen == 5:
            raise OSError(28, 'No space left on device')
        return orig_rename(src, dst)

    monkeypatch.setattr(gen_mod, '_swap_rename', fail_at_5)
    gen.media = _PromoComposeMedia(tag='new')
    with pytest.raises(DirectVideoError) as exc:
        gen.change_track('project1', job['jobId'], track_b['id'], 1, job['updatedAt'], allow_rewrite=True)
    assert exc.value.code == 'render_failed'

    assert _snapshot_tree(root, ['01', '02']) == old_snap
    assert not gen_mod._music_swap_journals(root)
    assert not list(root.glob('.music-stage-*'))

    # Retry succeeds cleanly once disk space is back
    monkeypatch.setattr(gen_mod, '_swap_rename', orig_rename)
    updated, mode = gen.change_track('project1', job['jobId'], track_b['id'], 1, job['updatedAt'], allow_rewrite=True)
    assert mode == 'retime'
    assert updated['promo']['trackId'] == track_b['id']


def test_unrecoverable_rollback_keeps_journal_marks_failed_and_blocks_compose(tmp_path, monkeypatch):
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    state_dir = tmp_path / 'state'
    gen, job, _, _ = _setup_mixed_rewrite_retime_job(state_dir, media_root)
    root = gen.path('project1', job['jobId'])

    # Simulate interrupted swap where old shots/01.html was swapped out and backup was deleted
    shot_path = root / 'shots' / '01.html'
    old_html = shot_path.read_text(encoding='utf-8')
    old_digest = gen_mod._path_digest(shot_path)
    stage_name = f'.music-stage-99999999-{uuid.uuid4().hex}'
    stage_dir = root / stage_name
    backup_dir = stage_dir / 'backup'
    backup_dir.mkdir(parents=True)
    job_backup = backup_dir / 'job.json'
    job_backup.write_bytes((root / 'job.json').read_bytes())
    # Overwrite target with new HTML and omit backup file (simulates deleted backup!)
    shot_path.write_text(html(3.2, '新半成品', (1920, 1080)), encoding='utf-8')
    assert shot_path.read_text(encoding='utf-8') != old_html

    journal_path = root / f'.music-swap-99999999-{uuid.uuid4().hex}.json'
    journal_path.write_text(json.dumps({
        'pid': 99999999,
        'stageDir': stage_name,
        'backupDir': f'{stage_name}/backup',
        'jobBackup': f'{stage_name}/backup/job.json',
        'entries': [{
            'target': 'shots/01.html',
            'backup': f'{stage_name}/backup/0__shots__01.html',
            'existed': True,
            'kind': 'file',
            'origDigest': old_digest,
        }],
    }), encoding='utf-8')

    restarted = Generator(state_dir, model_call=FakeModel(), media=_PromoComposeMedia())
    assert journal_path.is_file()
    assert stage_dir.is_dir()
    after = restarted.read('project1', job['jobId'])
    assert after['status'] == 'failed' and after['failureCode'] == 'process_interrupted'

    with pytest.raises(DirectVideoError, match='process_interrupted'):
        restarted.request_compose('project1', job['jobId'])
    with pytest.raises(DirectVideoError, match='process_interrupted'):
        restarted.resume('project1', job['jobId'])


def test_recover_ignores_live_process_music_swap_journal(tmp_path, monkeypatch):
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    state_dir = tmp_path / 'state'
    gen, job, _, _ = _setup_mixed_rewrite_retime_job(state_dir, media_root)
    root = gen.path('project1', job['jobId'])

    pid = os.getpid()
    token = uuid.uuid4().hex
    stage = root / f'.music-stage-{pid}-{token}'
    stage.mkdir(parents=True)
    journal = root / f'.music-swap-{pid}-{token}.json'
    journal.write_text(json.dumps({
        'pid': pid,
        'stageDir': stage.name,
        'backupDir': f'{stage.name}/backup',
        'jobBackup': f'{stage.name}/backup/job.json',
        'entries': [],
    }), encoding='utf-8')

    Generator(state_dir, model_call=FakeModel(), media=_PromoComposeMedia())
    assert journal.is_file()
    assert stage.is_dir()


def test_self_owned_failed_rollback_marks_failed_blocks_compose_then_recovers_to_old(tmp_path, monkeypatch):
    """ENOSPC in swap + ENOSPC restoring job.json marks job failed immediately; once disk recovers,
    request_compose rolls back the self-owned journal completely to the old song and files."""
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    state_dir = tmp_path / 'state'
    gen, job, track_a, track_b = _setup_mixed_rewrite_retime_job(state_dir, media_root)
    root = gen.path('project1', job['jobId'])
    old_snap = _snapshot_tree(root, ['01', '02'])

    orig_rename = gen_mod._swap_rename
    seen = 0
    block_job_rollback = True

    def failing_rename(src, dst):
        nonlocal seen
        seen += 1
        if seen == 5:
            raise OSError(28, 'No space left on device')
        if block_job_rollback and Path(dst) == root / 'job.json':
            raise OSError(28, 'No space left on device')
        return orig_rename(src, dst)

    monkeypatch.setattr(gen_mod, '_swap_rename', failing_rename)
    gen.media = _PromoComposeMedia(tag='new')
    with pytest.raises(DirectVideoError) as exc:
        gen.change_track('project1', job['jobId'], track_b['id'], 1, job['updatedAt'], allow_rewrite=True)
    assert exc.value.code == 'process_interrupted'

    # Immediately failed and journal + stage preserved
    after_fail = gen.read('project1', job['jobId'])
    assert after_fail['status'] == 'failed' and after_fail['failureCode'] == 'process_interrupted'
    assert gen_mod._music_swap_journals(root)
    assert list(root.glob('.music-stage-*'))

    # Compose while rollback still fails -> blocked with process_interrupted
    with pytest.raises(DirectVideoError) as c_exc:
        gen.request_compose('project1', job['jobId'])
    assert c_exc.value.code == 'process_interrupted'

    # Restore disk -> calling request_compose directly rolls back the self-owned journal cleanly
    # and restores all 10 per-shot files + job.json to the old snapshot before composing old song.
    block_job_rollback = False
    monkeypatch.setattr(gen_mod, '_swap_rename', orig_rename)
    snap_at_compose = {}
    orig_manual_action = gen._manual_action

    def capture_before_compose(jid):
        snap_at_compose.update(_snapshot_tree(root, ['01', '02']))
        return orig_manual_action(jid)

    monkeypatch.setattr(gen, '_manual_action', capture_before_compose)
    gen.request_compose('project1', job['jobId'])
    assert snap_at_compose == old_snap
    assert not gen_mod._music_swap_journals(root)
    assert not list(root.glob('.music-stage-*'))
    composed = _wait_done(gen, 'project1', job['jobId'])
    assert composed['status'] == 'done' and composed['output']['status'] == 'ready'
    assert composed['promo']['trackId'] == track_a['id']
    assert abs(_dominant_freq(root / 'output.audio.wav') - 440.0) < 15.0


def test_other_live_process_journal_returns_job_busy_without_touching_files(tmp_path, monkeypatch):
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    state_dir = tmp_path / 'state'
    gen, job, _, track_b = _setup_mixed_rewrite_retime_job(state_dir, media_root)
    root = gen.path('project1', job['jobId'])

    sleeper = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
    try:
        other_pid = sleeper.pid
        token = uuid.uuid4().hex
        stage = root / f'.music-stage-{other_pid}-{token}'
        stage.mkdir(parents=True)
        journal = root / f'.music-swap-{other_pid}-{token}.json'
        journal_bytes = json.dumps({
            'pid': other_pid,
            'stageDir': stage.name,
            'backupDir': f'{stage.name}/backup',
            'jobBackup': f'{stage.name}/backup/job.json',
            'jobOrigDigest': gen_mod._path_digest(root / 'job.json'),
            'entries': [],
        }).encode('utf-8')
        journal.write_bytes(journal_bytes)
        snap_before = _snapshot_tree(root, ['01', '02'])

        for fn in (
            lambda: gen.change_track('project1', job['jobId'], track_b['id'], 1, job['updatedAt'], allow_rewrite=True),
            lambda: gen.request_compose('project1', job['jobId']),
            lambda: gen.resume('project1', job['jobId']),
        ):
            with pytest.raises(DirectVideoError) as exc:
                fn()
            assert exc.value.code == 'job_busy'

        assert journal.read_bytes() == journal_bytes
        assert stage.is_dir()
        assert _snapshot_tree(root, ['01', '02']) == snap_before
    finally:
        sleeper.terminate()
        sleeper.wait(timeout=5)


def test_post_commit_checkpoint_error_still_returns_success_with_new_track(tmp_path, monkeypatch):
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    track_a = _make_track(media_root, title='旧歌', freq=440.0, bpm=120, bars=12)
    track_b = _make_track(media_root, title='新歌', freq=880.0, bpm=120, bars=12)

    gen, job, _, _ = _make_promo_job(tmp_path / 'state', track_a)
    root = gen.path('project1', job['jobId'])
    orig_checkpoint = gen._checkpoint

    def boom_after_commit(r, j, **kw):
        if j.get('promo', {}).get('trackId') == track_b['id']:
            raise RuntimeError('checkpoint unavailable')
        return orig_checkpoint(r, j, **kw)

    monkeypatch.setattr(gen, '_checkpoint', boom_after_commit)
    updated, mode = gen.change_track('project1', job['jobId'], track_b['id'], 1, job['updatedAt'])
    assert mode == 'remix'
    assert updated['promo']['trackId'] == track_b['id']
    assert gen.read('project1', job['jobId'])['promo']['trackId'] == track_b['id']
    assert not gen_mod._music_swap_journals(root)
    assert not list(root.glob('.music-stage-*'))


def test_change_track_stop_and_in_memory_track_change_progress(tmp_path, monkeypatch):
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    state_dir = tmp_path / 'state'
    gen, job, track_a, track_b = _setup_mixed_rewrite_retime_job(state_dir, media_root)
    root = gen.path('project1', job['jobId'])
    # Make both shots need rewrite so we stop after shot 01 finishes
    (root / 'shots' / '02.html').write_text(html(4.0, '第二镜长动画', (1920, 1080)), encoding='utf-8')
    old_job_bytes = (root / 'job.json').read_bytes()

    stop_flag = False
    progress_rows: list[dict] = []
    seen_during_run: list[dict | None] = []
    writes = 0
    orig_model = gen.model_call

    def stopping_model(**kwargs):
        nonlocal writes, stop_flag
        ctx = json.loads(kwargs['user_prompt'])
        if 'shots' not in ctx:
            writes += 1
            if writes == 1:
                seen_during_run.append(gen.track_change('project1', job['jobId']))
                stop_flag = True
        return orig_model(**kwargs)

    gen.model_call = stopping_model
    returned, mode = gen.change_track(
        'project1',
        job['jobId'],
        track_b['id'],
        1,
        job['updatedAt'],
        allow_rewrite=True,
        should_stop=lambda: stop_flag,
        on_progress=lambda **kw: progress_rows.append(kw),
    )
    assert mode == 'stopped'
    assert returned['promo']['trackId'] == track_a['id']
    assert (root / 'job.json').read_bytes() == old_job_bytes
    assert seen_during_run and seen_during_run[0] is not None
    assert seen_during_run[0]['trackId'] == track_b['id']
    assert seen_during_run[0]['total'] == 2
    assert gen.track_change('project1', job['jobId']) is None
    assert any(r['step'] == '正在重写第 1 镜' for r in progress_rows)


def test_project_job_exposes_track_change_only_while_active(tmp_path, monkeypatch):
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    api = _start_api(tmp_path / 'state')
    try:
        from direct_video import recipe_library
        rid = recipe_library.load_index()[0]['id']
        gen = api['app'].direct_video.generator
        pid = api['pid']
        track_a = _make_track(media_root, title='旧歌', freq=440.0, bpm=120, bars=12)
        track_b = _make_track(media_root, title='新歌', freq=880.0, bpm=96, bars=12)
        job = gen.create(pid, {
            'kind': 'promo',
            'style': '浅底图解',
            'promo': {
                'brief': '介绍产品',
                'trackId': track_a['id'],
                'startBar': 1,
                'fadeOutSeconds': 1,
                'shots': [{'visual': '一镜', 'text': '一', 'recipeId': rid, 'bars': 2}],
            },
        }, background=False)
        gen.generate(pid, job['jobId'])
        job = gen.read(pid, job['jobId'])

        dv = api['app'].direct_video
        assert 'trackChange' not in dv.project_job(job)

        entered = threading.Event()
        release = threading.Event()

        def slow_render(r, s):
            entered.set()
            release.wait(timeout=5.0)
            return _PromoComposeMedia(tag='new').render(r, s)

        gen.media = _PromoComposeMedia(on_render=slow_render)
        t = threading.Thread(
            target=lambda: gen.change_track(pid, job['jobId'], track_b['id'], 1, job['updatedAt']),
            daemon=True,
        )
        t.start()
        assert entered.wait(timeout=5.0)
        mid = dv.project_job(gen.read(pid, job['jobId']))
        assert mid['trackChange'] == {'trackId': track_b['id'], 'title': '新歌', 'done': 0, 'total': 1}
        release.set()
        t.join(timeout=5.0)
        after = dv.project_job(gen.read(pid, job['jobId']))
        assert 'trackChange' not in after
    finally:
        api['close']()


def test_stale_updated_at_missing_track_busy_and_not_promo_errors(tmp_path, monkeypatch):
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    track_a = _make_track(media_root, title='曲目A', freq=440.0, bpm=120, bars=12)
    track_b = _make_track(media_root, title='曲目B', freq=880.0, bpm=120, bars=12)

    api = _start_api(tmp_path / 'state')
    try:
        from direct_video import recipe_library
        rid = recipe_library.load_index()[0]['id']
        gen = api['app'].direct_video.generator
        pid = api['pid']
        job = gen.create(pid, {
            'kind': 'promo',
            'style': '浅底图解',
            'promo': {
                'brief': '介绍产品',
                'trackId': track_a['id'],
                'startBar': 1,
                'fadeOutSeconds': 1,
                'shots': [{'visual': '一镜', 'text': '一', 'recipeId': rid, 'bars': 2}],
            },
        }, background=False)
        gen.generate(pid, job['jobId'])
        job = gen.read(pid, job['jobId'])

        old_ts = job['updatedAt']
        s1, _, b1 = api['desk_run']('direct.music', {
            'projectId': pid, 'jobId': job['jobId'], 'trackId': track_b['id'],
            'startBar': 1, 'expectedUpdatedAt': '2020-01-01T00:00:00Z',
        })
        assert s1 == 409 and b1['error']['code'] == 'context_changed'
        assert gen.read(pid, job['jobId'])['promo']['trackId'] == track_a['id']

        missing_id = 'f' * 64
        s2, _, b2 = api['desk_run']('direct.music', {
            'projectId': pid, 'jobId': job['jobId'], 'trackId': missing_id,
            'startBar': 1, 'expectedUpdatedAt': old_ts,
        })
        assert s2 == 404 and b2['error']['code'] == 'track_missing'

        bad_track = _make_track(media_root, title='坏分析', freq=520.0, bpm=120, bars=12)
        (bad_track['folder'] / 'analysis.json').write_text('{broken', encoding='utf-8')
        s3, _, b3 = api['desk_run']('direct.music', {
            'projectId': pid, 'jobId': job['jobId'], 'trackId': bad_track['id'],
            'startBar': 1, 'expectedUpdatedAt': old_ts,
        })
        assert s3 == 503 and b3['error']['code'] == 'beat_map_unavailable'

        gen.active.add((pid, job['jobId']))
        try:
            s4, _, b4 = api['desk_run']('direct.music', {
                'projectId': pid, 'jobId': job['jobId'], 'trackId': track_b['id'],
                'startBar': 1, 'expectedUpdatedAt': old_ts,
            })
            assert s4 == 409 and b4['error']['code'] == 'job_busy'
        finally:
            gen.active.discard((pid, job['jobId']))

        talk = gen.create(pid, {'script': '一句话。', 'style': '浅底图解'}, background=False)
        gen.generate(pid, talk['jobId'])
        talk = gen.read(pid, talk['jobId'])
        s5, _, b5 = api['desk_run']('direct.music', {
            'projectId': pid, 'jobId': talk['jobId'], 'trackId': track_b['id'],
            'startBar': 1, 'expectedUpdatedAt': talk['updatedAt'],
        })
        assert s5 == 422 and b5['error']['code'] == 'not_promo'
    finally:
        api['close']()


def test_narration_accepted_while_generating_aligns_after_shots_finish(tmp_path):
    entered = threading.Event()
    release = threading.Event()

    class SlowModel(FakeModel):
        def __call__(self, **kwargs):
            ctx = json.loads(kwargs['user_prompt'])
            if 'shots' not in ctx and ctx.get('shotId') == '01' and not entered.is_set():
                entered.set()
                release.wait(timeout=5.0)
            return super().__call__(**kwargs)

    gen = Generator(tmp_path / 'state', workers=1, model_call=SlowModel(), media=FakeMedia())
    job = gen.create('project1', {'script': '第一句话长一点。\n第二句话长一点。', 'style': '浅底图解'}, background=True)
    assert entered.wait(timeout=5.0)

    payload = wav(2)
    accepted = gen.narration('project1', job['jobId'], io.BytesIO(payload), len(payload))
    assert accepted['narration']['status'] == 'aligning'
    assert accepted['narration']['durationSeconds'] == 2.0

    with pytest.raises(DirectVideoError, match='narration_invalid'):
        gen.narration('project1', job['jobId'], io.BytesIO(b'bad'), 3)
    assert gen.read('project1', job['jobId'])['narration']['status'] == 'aligning'

    release.set()
    after = _wait_done(gen, 'project1', job['jobId'])
    assert after['status'] == 'ready'
    assert after['narration']['status'] == 'ready'
    assert sum(s['measuredSeconds'] for s in after['shots']) == pytest.approx(2.0, abs=0.05)

    gen.request_compose('project1', job['jobId'])
    composed = _wait_done(gen, 'project1', job['jobId'])
    assert composed['output']['status'] == 'ready'
    assert composed['output']['kind'] == 'narrated'


def test_narration_survives_crash_and_aligns_on_resume(tmp_path):
    state_dir = tmp_path / 'state'
    gen = Generator(state_dir, workers=1, model_call=FakeModel(), media=FakeMedia())
    job = gen.create('project1', {'script': '第一句话。\n第二句话。', 'style': '浅底图解'}, background=False)
    root = gen.path('project1', job['jobId'])
    # Simulate real crash during shot writing (after design is done, narration uploaded)
    payload = wav(2)
    design_doc = design(job['shots'])
    (root / 'design.json').write_text(json.dumps(design_doc, ensure_ascii=False), encoding='utf-8')
    with gen.lock:
        current = gen.read('project1', job['jobId'])
        current['design'] = {'status': 'done', **{k: v for k, v in design_doc.items() if k != 'perShot'}, 'source': None}
        current['status'] = 'writing'
        current['shots'][0]['status'] = 'writing'
        current['_workerPid'] = 99999999
        gen.save(root, current)
    gen.copy_narration(root, io.BytesIO(payload), len(payload), 2)
    with gen.lock:
        current = gen.read('project1', job['jobId'])
        current['narration'] = {'status': 'aligning', 'durationSeconds': 2.0}
        gen.save(root, current)

    restarted = Generator(state_dir, workers=1, model_call=FakeModel(), media=FakeMedia())
    recovered = restarted.read('project1', job['jobId'])
    assert recovered['status'] == 'failed'
    assert recovered['narration']['status'] == 'invalid'
    assert recovered.get('_awaitingInitialAlignment') is True

    restarted.resume('project1', job['jobId'])
    after = _wait_done(restarted, 'project1', job['jobId'])
    assert after['status'] == 'ready'
    assert after['narration']['status'] == 'ready'
    restarted.request_compose('project1', job['jobId'])
    composed = _wait_done(restarted, 'project1', job['jobId'])
    assert composed['output']['status'] == 'ready'
    assert composed['output']['kind'] == 'narrated'


def test_narration_accepted_during_design_phase_not_overwritten(tmp_path):
    entered = threading.Event()
    release = threading.Event()

    class SlowDesignModel(FakeModel):
        def __call__(self, **kwargs):
            ctx = json.loads(kwargs['user_prompt'])
            if 'shots' in ctx and not entered.is_set():
                entered.set()
                release.wait(timeout=5.0)
            return super().__call__(**kwargs)

    gen = Generator(tmp_path / 'state', workers=1, model_call=SlowDesignModel(), media=FakeMedia())
    job = gen.create('project1', {'script': '第一句。\n第二句。', 'style': '浅底图解'}, background=True)
    assert entered.wait(timeout=5.0)

    payload = wav(2)
    accepted = gen.narration('project1', job['jobId'], io.BytesIO(payload), len(payload))
    assert accepted['narration']['status'] == 'aligning'

    release.set()
    after = _wait_done(gen, 'project1', job['jobId'])
    assert after['status'] == 'ready'
    assert after['narration']['status'] == 'ready'


def test_encode_clip_uses_landscape_640x360_for_promo(tmp_path):
    from PIL import Image
    root = tmp_path / 'job'
    frames = root / 'cache' / '01' / '01' / 'frames'
    frames.mkdir(parents=True)
    (root / 'job.json').write_text(json.dumps({'width': 1920, 'height': 1080}), encoding='utf-8')
    img = Image.new('RGB', (1920, 1080), (20, 40, 80))
    for i in range(6):
        img.save(frames / f'frame-{i:06d}.png')

    clip = LocalMedia().encode_clip(root, {'shotId': '01', 'measuredSeconds': 6 / FPS, 'estimatedSeconds': 1.0})
    probe = subprocess.check_output([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0',
        '-show_entries', 'stream=width,height', '-of', 'json', str(clip),
    ], text=True)
    stream = json.loads(probe)['streams'][0]
    assert (stream['width'], stream['height']) == (640, 360)


def test_form_draft_persists_across_restart_and_rejects_stale_and_oversized_and_corrupt(tmp_path):
    state_dir = tmp_path / 'state'
    api1 = _start_api(state_dir)
    pid = api1['pid']
    try:
        s0, _, b0 = api1['desk_run']('direct.form.show', {'projectId': pid})
        assert s0 == 200 and b0['data'] == {'form': None, 'savedAt': None, 'version': 0}

        draft_v1 = {
            'kind': 'promo',
            'shots': [{'visual': '写到一半的句'}],
            'product': '未完',
            'style': '',
            'recipe': None,
            'bars': 2,
            'trackId': None,
            'startBar': 1,
            'focus': {'screen': 'direct', 'shotId': '01', 'field': 'visual'},
            'voice': {'name': '配音.wav', 'seconds': 3.5},
        }
        s1, _, b1 = api1['desk_run']('direct.form.save', {
            'projectId': pid, 'form': draft_v1, 'baseVersion': 0,
        })
        assert s1 == 200 and b1['data']['version'] == 1
        assert b1['data']['savedAt']

        draft_path = state_dir / 'direct-drafts' / f'{pid}.json'
        assert draft_path.is_file()
        assert (draft_path.stat().st_mode & 0o777) == 0o600

        draft_v2 = {**draft_v1, 'product': '第二个标签页改过'}
        s2, _, b2 = api1['desk_run']('direct.form.save', {
            'projectId': pid, 'form': draft_v2, 'baseVersion': 1,
        })
        assert s2 == 200 and b2['data']['version'] == 2

        s3, _, b3 = api1['desk_run']('direct.form.save', {
            'projectId': pid, 'form': {**draft_v1, 'product': '旧页面覆盖'}, 'baseVersion': 1,
        })
        assert s3 == 409 and b3['error']['code'] == 'form_changed'
        assert b3['current']['version'] == 2
        assert b3['current']['form']['product'] == '第二个标签页改过'

        huge = {**draft_v2, 'product': '字' * (400 * 1024)}
        s4, _, b4 = api1['desk_run']('direct.form.save', {
            'projectId': pid, 'form': huge, 'baseVersion': 2,
        })
        assert s4 == 413 and b4['error']['code'] == 'form_too_large'

        s5, _, b5 = api1['desk_run']('direct.form.save', {
            'projectId': pid, 'form': {**draft_v2, 'startBar': True}, 'baseVersion': 2,
        })
        assert s5 == 400
    finally:
        api1['close']()

    api2 = _start_api(state_dir)
    try:
        s6, _, b6 = api2['desk_run']('direct.form.show', {'projectId': pid})
        assert s6 == 200
        assert b6['data']['version'] == 2
        assert b6['data']['form']['product'] == '第二个标签页改过'

        draft_path = state_dir / 'direct-drafts' / f'{pid}.json'
        draft_path.write_text('{corrupt', encoding='utf-8')
        s7, _, b7 = api2['desk_run']('direct.form.show', {'projectId': pid})
        assert s7 == 503 and b7['error']['code'] == 'form_unreadable'
        s8, _, b8 = api2['desk_run']('direct.form.save', {
            'projectId': pid, 'form': draft_v1, 'baseVersion': 0,
        })
        assert s8 == 503 and b8['error']['code'] == 'form_unreadable'
    finally:
        api2['close']()


def test_direct_music_http_remix_and_track_too_short(tmp_path, monkeypatch):
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    track_a = _make_track(media_root, title='旧歌', freq=440.0, bpm=120, bars=12)
    track_b = _make_track(media_root, title='新歌', freq=880.0, bpm=120, bars=12)

    api = _start_api(tmp_path / 'state')
    try:
        from direct_video import recipe_library
        rid = recipe_library.load_index()[0]['id']
        gen = api['app'].direct_video.generator
        pid = api['pid']
        job = gen.create(pid, {
            'kind': 'promo',
            'style': '浅底图解',
            'promo': {
                'brief': '介绍产品',
                'trackId': track_a['id'],
                'startBar': 1,
                'fadeOutSeconds': 1,
                'shots': [{'visual': '一镜', 'text': '一', 'recipeId': rid, 'bars': 2}],
            },
        }, background=False)
        gen.generate(pid, job['jobId'])
        job = gen.read(pid, job['jobId'])

        s_short, _, b_short = api['desk_run']('direct.music', {
            'projectId': pid, 'jobId': job['jobId'], 'trackId': track_b['id'],
            'startBar': 11, 'expectedUpdatedAt': job['updatedAt'],
        })
        assert s_short == 422 and b_short['error']['code'] == 'track_too_short'

        s_ok, _, b_ok = api['desk_run']('direct.music', {
            'projectId': pid, 'jobId': job['jobId'], 'trackId': track_b['id'],
            'startBar': 1, 'expectedUpdatedAt': job['updatedAt'],
        })
        assert s_ok == 200, b_ok
        assert b_ok['data']['mode'] == 'remix'
        assert b_ok['data']['job']['promo']['trackId'] == track_b['id']
        assert b_ok['data']['job']['output']['status'] == 'none'
    finally:
        api['close']()


def test_rollback_keeps_job_backup_until_journal_unlinked(tmp_path, monkeypatch):
    """When swap fails and journal unlink fails, outer writes failed into job.json;
    reopening and swapping tracks again must still roll back cleanly because job_backup
    was copied instead of renamed away."""
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    state_dir = tmp_path / 'state'
    gen, job, track_a, track_b = _setup_mixed_rewrite_retime_job(state_dir, media_root)
    root = gen.path('project1', job['jobId'])
    old_snap = _snapshot_tree(root, ['01', '02'])

    orig_rename = gen_mod._swap_rename
    orig_unlink = Path.unlink
    swap_calls = 0
    fail_unlink_once = True

    def failing_rename(src, dst):
        nonlocal swap_calls
        swap_calls += 1
        if swap_calls == 5:
            raise OSError(28, 'No space left on device')
        return orig_rename(src, dst)

    def failing_unlink(self, *args, **kwargs):
        nonlocal fail_unlink_once
        if fail_unlink_once and self.name.startswith('.music-swap-') and self.name.endswith('.json'):
            fail_unlink_once = False
            raise OSError(5, 'EIO removing journal')
        return orig_unlink(self, *args, **kwargs)

    monkeypatch.setattr(gen_mod, '_swap_rename', failing_rename)
    monkeypatch.setattr(Path, 'unlink', failing_unlink)

    with pytest.raises(DirectVideoError) as exc:
        gen.change_track('project1', job['jobId'], track_b['id'], 1, job['updatedAt'], allow_rewrite=True)
    assert exc.value.code == 'process_interrupted'

    after_fail = gen.read('project1', job['jobId'])
    assert after_fail['status'] == 'failed' and after_fail['failureCode'] == 'process_interrupted'
    assert gen_mod._music_swap_journals(root)
    assert list(root.glob('.music-stage-*'))

    # Restore FS -> simulate dead-owner restart and reopen: recovers cleanly with original files & track intact
    monkeypatch.setattr(gen_mod, '_swap_rename', orig_rename)
    monkeypatch.setattr(Path, 'unlink', orig_unlink)
    # 1) Self-owned journal while still in same process: _rollback_music_swap with ignore_pid=True
    #    must succeed because job_backup was copied instead of renamed away.
    journals = gen_mod._music_swap_journals(root)
    assert len(journals) == 1
    journal_path = journals[0]
    journal_data = json.loads(journal_path.read_text(encoding='utf-8'))
    assert (root / journal_data['jobBackup']).is_file()
    # Rewrite journal owner to a dead PID to exercise automatic Generator.recover() on restart
    dead_journal = root / journal_path.name.replace(f'-{os.getpid()}-', '-99999996-')
    journal_data['pid'] = 99999996
    dead_journal.write_text(json.dumps(journal_data), encoding='utf-8')
    journal_path.unlink()

    restarted = Generator(state_dir, model_call=FakeModel(), media=_PromoComposeMedia())
    assert not gen_mod._music_swap_journals(root)
    assert not list(root.glob('.music-stage-*'))
    assert _snapshot_tree(root, ['01', '02']) == old_snap

    # Swapping track again succeeds after recovery
    recovered = restarted.read('project1', job['jobId'])
    assert recovered['promo']['trackId'] == track_a['id']
    updated, mode = restarted.change_track(
        'project1', job['jobId'], track_b['id'], 1, recovered['updatedAt'], allow_rewrite=True,
    )
    assert mode == 'retime'
    assert updated['promo']['trackId'] == track_b['id']


def test_rollback_legacy_stuck_journal_allows_job_only_digest_mismatch(tmp_path, monkeypatch):
    """Legacy stuck journal: jobBackup is gone, every non-job entry matches origDigest,
    only job.json digest differs -> treat content as restored and delete journal."""
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    state_dir = tmp_path / 'state'
    gen, job, _, _ = _setup_mixed_rewrite_retime_job(state_dir, media_root)
    root = gen.path('project1', job['jobId'])

    shot_path = root / 'shots' / '01.html'
    orig_shot_digest = gen_mod._path_digest(shot_path)
    orig_job_digest = gen_mod._path_digest(root / 'job.json')
    # Simulate outer having written failed status into job.json after jobBackup was moved away
    job['status'] = 'failed'
    job['failureCode'] = 'process_interrupted'
    gen.save(root, job)
    assert gen_mod._path_digest(root / 'job.json') != orig_job_digest

    stage_name = f'.music-stage-99999998-{uuid.uuid4().hex}'
    stage_dir = root / stage_name
    stage_dir.mkdir(parents=True)
    journal_path = root / f'.music-swap-99999998-{uuid.uuid4().hex}.json'
    journal_path.write_text(json.dumps({
        'pid': 99999998,
        'stageDir': stage_name,
        'backupDir': f'{stage_name}/backup',
        'jobBackup': f'{stage_name}/backup/job.json',
        'jobOrigDigest': orig_job_digest,
        'entries': [{
            'target': 'shots/01.html',
            'backup': f'{stage_name}/backup/0__shots__01.html',
            'existed': True,
            'kind': 'file',
            'origDigest': orig_shot_digest,
        }],
    }), encoding='utf-8')

    assert gen_mod.Generator._rollback_music_swap(root, journal_path, ignore_pid=True) is True
    assert not journal_path.exists()
    assert not stage_dir.exists()


def test_rollback_legacy_stuck_journal_blocks_when_any_file_not_restored(tmp_path, monkeypatch):
    """If jobBackup is gone AND any entry file differs from origDigest, rollback must still block."""
    media_root = tmp_path / 'media'
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(media_root))
    state_dir = tmp_path / 'state'
    gen, job, _, _ = _setup_mixed_rewrite_retime_job(state_dir, media_root)
    root = gen.path('project1', job['jobId'])

    shot_path = root / 'shots' / '01.html'
    orig_shot_digest = gen_mod._path_digest(shot_path)
    orig_job_digest = gen_mod._path_digest(root / 'job.json')
    shot_path.write_text(html(3.2, '没放回的文件', (1920, 1080)), encoding='utf-8')
    job['status'] = 'failed'
    job['failureCode'] = 'process_interrupted'
    gen.save(root, job)

    stage_name = f'.music-stage-99999997-{uuid.uuid4().hex}'
    stage_dir = root / stage_name
    stage_dir.mkdir(parents=True)
    journal_path = root / f'.music-swap-99999997-{uuid.uuid4().hex}.json'
    journal_path.write_text(json.dumps({
        'pid': 99999997,
        'stageDir': stage_name,
        'backupDir': f'{stage_name}/backup',
        'jobBackup': f'{stage_name}/backup/job.json',
        'jobOrigDigest': orig_job_digest,
        'entries': [{
            'target': 'shots/01.html',
            'backup': f'{stage_name}/backup/0__shots__01.html',
            'existed': True,
            'kind': 'file',
            'origDigest': orig_shot_digest,
        }],
    }), encoding='utf-8')

    assert gen_mod.Generator._rollback_music_swap(root, journal_path, ignore_pid=True) is False
    assert journal_path.is_file()
    assert stage_dir.is_dir()


def test_narration_bad_wav_preserves_existing_ready_narration_and_compose(tmp_path):
    """When narration.status is already ready, uploading a corrupt WAV raises narration_invalid
    without flipping status to invalid or breaking compose. When status is none, it marks invalid."""
    gen = Generator(tmp_path / 'state', workers=1, model_call=FakeModel(), media=FakeMedia())
    job = gen.create('project1', {'script': '第一句话长一点。\n第二句话长一点。', 'style': '浅底图解'}, background=False)
    gen.generate('project1', job['jobId'])

    # Initially narration is none -> bad WAV marks invalid
    with pytest.raises(DirectVideoError, match='narration_invalid'):
        gen.narration('project1', job['jobId'], io.BytesIO(b'bad'), 3)
    assert gen.read('project1', job['jobId'])['narration']['status'] == 'invalid'

    # Upload good WAV -> ready
    good = wav(2)
    gen.narration('project1', job['jobId'], io.BytesIO(good), len(good))
    ready_job = _wait_done(gen, 'project1', job['jobId'])
    assert ready_job['narration']['status'] == 'ready'
    wav_path = gen.path('project1', job['jobId']) / 'narration.wav'
    original_bytes = wav_path.read_bytes()

    # Upload corrupt WAV while ready -> raises, preserves ready status and bytes, compose still works
    with pytest.raises(DirectVideoError, match='narration_invalid'):
        gen.narration('project1', job['jobId'], io.BytesIO(b'corrupt'), 7)
    after = gen.read('project1', job['jobId'])
    assert after['narration']['status'] == 'ready'
    assert wav_path.read_bytes() == original_bytes

    gen.request_compose('project1', job['jobId'])
    composed = _wait_done(gen, 'project1', job['jobId'])
    assert composed['output']['status'] == 'ready'
    assert composed['output']['kind'] == 'narrated'

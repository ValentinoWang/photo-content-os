"""Reuse Photo frame rendering, composition and candidate checks for direct jobs."""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import wave
from contextlib import contextmanager

from video_render.compose import compose, concat_schedule, run_ffmpeg
from video_render.multi_shot import RenderError, load_manifest, owned_workspace, render_shots, sha256, write_json
from direct_video.layout import inspect_layout
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.creative.schemas import TranscriptDocument
    from scripts.direct_video.generate import DirectJob, DirectShot
    from scripts.direct_video.layout import LayoutReport
    from scripts.json_types import JsonRecord
    from scripts.video_render.multi_shot import RenderManifest
    from typing import TypedDict

    class Composition(TypedDict):
        durationSeconds: float
        frames: int
        checks: JsonRecord


if __package__:
    from .constants import (
        FPS,
    )
else:
    try:
        from scripts.direct_video.constants import (
            FPS,
        )
    except ImportError:
        from constants import (
            FPS,
        )


class OutputCheckError(RenderError):
    def __init__(self, checks: JsonRecord):
        super().__init__('output_check_failed', 'Output checks failed')
        self.checks = checks


def _checks_ok(checks: JsonRecord, *, narrated: bool) -> bool:
    if checks.get('playable') != 'pass' or checks.get('frameCount') != 'pass' or checks.get('blackFrames') != 'pass':
        return False
    if not narrated:
        return True
    offset = checks.get('avOffsetSeconds')
    return (
        isinstance(offset, (int, float))
        and not isinstance(offset, bool)
        and math.isfinite(offset)
        and offset <= .1
    )


def _has_audio_track(path: Path) -> bool:
    from edit_backends.editors.kdenlive_render import probe_media
    try:
        metadata = probe_media(path)
    except (OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError):
        return False
    streams = metadata.get('streams') if isinstance(metadata, dict) else None
    if not isinstance(streams, list):
        return False
    return sum(1 for s in streams if isinstance(s, dict) and s.get('codec_type') == 'audio') == 1


def atomic_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def manifest(root: Path, shots: list[DirectShot]) -> RenderManifest:
    font = os.environ.get('DIRECT_VIDEO_FONT') or str(Path('/System/Library/Fonts/STHeiti Medium.ttc'))
    job_path = root / 'job.json'
    job = json.loads(job_path.read_text()) if job_path.exists() else {}
    value = {'width': job.get('width', 1080), 'height': job.get('height', 1920), 'fps': FPS, 'assets_dir': str(root / 'shots'),
             'fonts': [{'path': font}], 'shots': []}
    browser = os.environ.get('VIDEO_RENDER_BROWSER') or os.environ.get('VIDEO_RENDER_TEST_BROWSER')
    if browser:
        value['browser_executable'] = browser
    cursor = 0
    for shot in shots:
        frames = max(1, round((shot['measuredSeconds'] or shot['estimatedSeconds']) * FPS))
        value['shots'].append({'id': shot['shotId'], 'html': shot['shotId'] + '.html',
                               'frames': frames, 'start_frame': cursor})
        cursor += frames
    return value


@contextmanager
def _shot_lock(root: Path, sid: str):
    lock = root / 'manifests' / (sid + '.direct-render.lock')
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RenderError('render_busy', 'Shot already has an active render') from error
        yield


def _cache_evidence(cache: Path, sid: str, shot: DirectShot, loaded: JsonRecord, state: JsonRecord) -> JsonRecord:
    """Supplement the renderer's byte checks with file identity and exact timing."""
    entry = state['shots'][0]
    if state['status'] != 'completed' or entry['id'] != sid or entry['status'] != 'completed':
        raise ValueError('incomplete render')
    frame_root = cache / sid / 'frames'
    count = loaded['shots'][0]['frames']
    if len(entry['frame_hashes']) != count or not entry['dependencies']:
        raise ValueError('incomplete render evidence')
    # render_shots and cache_valid already hash each frame and dependency.
    # Bind those digests here without rereading gigabytes of frame data.
    paths = [(frame_root / f'frame-{i:06d}.png', digest)
             for i, digest in enumerate(entry['frame_hashes'])]
    paths.extend((Path(item['path']), item['sha256']) for item in entry['dependencies'])
    boxes = frame_root / 'boxes.json'
    json.loads(boxes.read_text())
    paths.append((boxes, sha256(boxes)))
    paths.append((Path(loaded['shots'][0]['html']), entry['fingerprint']))
    paths.extend((Path(font['path']), entry['fingerprint']) for font in loaded['fonts'])
    files = []
    for path, digest in paths:
        stat = path.stat()
        files.append((str(path), stat.st_mtime_ns, stat.st_size, digest))
    return {'version': 1, 'clock': [shot.get('measuredSeconds'), shot.get('estimatedSeconds')],
            'manifest': loaded, 'runtime': state['runtime'], 'fingerprint': entry['fingerprint'],
            'filesDigest': hashlib.sha256(json.dumps(files).encode()).hexdigest()}


def _boundary_check(frame_root: Path, sid: str, count: int) -> None:
    from PIL import Image
    from video_tools.video_black_frames import frame_content
    for index in sorted({0, count - 1}):
        path = frame_root / f'frame-{index:06d}.png'
        with Image.open(path) as image:
            width = min(320, image.width)
            height = max(4, round(image.height * width / image.width))
        try:
            raw = subprocess.check_output(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', str(path),
                                           '-vf', f'scale={width}:{height}:flags=area', '-pix_fmt', 'rgb24',
                                           '-f', 'rawvideo', '-'], timeout=30)
            if len(raw) != width * height * 3:
                raise ValueError('incomplete frame')
            metric = frame_content(Image.frombytes('RGB', (width, height), raw))
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            raise RenderError('shot_frame_unreadable', f'Shot {sid} local frame {index} could not be inspected') from error
        if metric['emptyDark']:
            raise RenderError('empty_shot_frame', f'Shot {sid} local frame {index} is empty')


class LocalMedia:
    def render(self, root: Path, shot: DirectShot) -> LayoutReport:
        sid = shot['shotId']
        if not isinstance(sid, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}', sid):
            raise RenderError('invalid_input', 'Invalid shot ID')
        path = root / 'manifests' / (sid + '.json')
        with _shot_lock(root, sid):
            write_json(path, manifest(root, [shot]))
            loaded = load_manifest(path)
            cache = root / 'cache' / sid
            status_path = cache / 'shot-status.json'
            evidence_path = cache / 'direct-evidence.json'
            try:
                previous = json.loads(status_path.read_text())
                evidence = json.loads(evidence_path.read_text())
                valid = evidence == _cache_evidence(cache, sid, shot, loaded, previous)
            except (OSError, ValueError, TypeError, KeyError, IndexError):
                valid = False
            if not valid and status_path.exists():
                # Keep the renderer's ownership marker, but force its normal rebuild path.
                atomic_bytes(status_path, b'{"shots": []}\n')
            state = render_shots(loaded, cache)
            if state['status'] != 'completed':
                raise RenderError('render_failed', 'Shot render failed')
            frames = loaded['shots'][0]['frames']
            frame_root = cache / sid / 'frames'
            try:
                _boundary_check(frame_root, sid, frames)
            except RenderError:
                if not state['shots'][0].get('cached'):
                    raise
                atomic_bytes(status_path, b'{"shots": []}\n')
                state = render_shots(loaded, cache)
                if state['status'] != 'completed':
                    raise RenderError('render_failed', 'Shot render failed')
                _boundary_check(frame_root, sid, frames)
            try:
                evidence = _cache_evidence(cache, sid, shot, loaded, state)
                atomic_bytes(evidence_path, json.dumps(evidence, sort_keys=True).encode())
            except (OSError, ValueError, TypeError, KeyError, IndexError):
                # Rendering remains usable, but an unverifiable result is never reused.
                evidence_path.unlink(missing_ok=True)
            return self._render_derivatives(root, shot, frames)

    def _render_derivatives(self, root: Path, shot: DirectShot, frames: int) -> LayoutReport:
        sid = shot['shotId']
        source = root / 'cache' / sid / sid / 'frames' / f'frame-{min(frames - 1, int(.8 * frames)):06d}.png'
        from video_tools.video_derivatives import jpeg_frame
        poster = root / 'posters' / (sid + '.jpg')
        poster.parent.mkdir(parents=True, exist_ok=True)
        pending = poster.with_name(sid + '.pending.jpg')
        try:
            jpeg_frame(source, pending)
            pending.replace(poster)
        finally:
            pending.unlink(missing_ok=True)
        frame_root = source.parent
        boxes = json.loads((frame_root / 'boxes.json').read_text())
        atomic_bytes(root / 'boxes' / (sid + '.json'), json.dumps(boxes, ensure_ascii=False).encode())
        for fraction in (.3, .6, .9):
            frame = frame_root / f'frame-{min(frames - 1, int(fraction * frames)):06d}.png'
            destination = root / 'review-frames' / sid / f'{int(fraction * 10)}.jpg'
            destination.parent.mkdir(parents=True, exist_ok=True)
            jpeg_frame(frame, destination)
        self.encode_clip(root, shot)
        return inspect_layout(poster)

    def encode_clip(self, root: Path, shot: DirectShot) -> Path:
        sid = shot['shotId']
        count = max(1, round((shot['measuredSeconds'] or shot['estimatedSeconds']) * FPS))
        frames = root / 'cache' / sid / sid / 'frames'
        if any(not (frames / f'frame-{index:06d}.png').is_file() for index in range(count)):
            raise FileNotFoundError('clip_frames_unavailable')
        job_path = root / 'job.json'
        job = json.loads(job_path.read_text(encoding='utf-8')) if job_path.is_file() else {}
        width = job.get('width', 1080)
        height = job.get('height', 1920)
        scale = '640:360' if width > height else '360:640'
        target = root / 'clips' / (sid + '.mp4')
        target.parent.mkdir(parents=True, exist_ok=True)
        pending = target.with_suffix('.pending.mp4')
        try:
            run_ffmpeg(['-framerate', str(FPS), '-start_number', '0', '-i', str(frames / 'frame-%06d.png'),
                        '-frames:v', str(count), '-vf', f'scale={scale}', '-an', '-c:v', 'libx264',
                        '-threads', '1', '-crf', '28', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(pending)])
            pending.replace(target)
        finally:
            pending.unlink(missing_ok=True)
        return target

    def review_frames(self, root: Path, shot: DirectShot) -> list[Path]:
        return [root / 'review-frames' / shot['shotId'] / f'{n}.jpg' for n in (3, 6, 9)]

    def transcribe(self, path: Path) -> TranscriptDocument:
        from pipeline.transcribe_audio import DEFAULT_FUNASR_MODEL, FunASRProvider
        return FunASRProvider(DEFAULT_FUNASR_MODEL).transcribe(path, language='zh')

    def compose(self, root: Path, job: DirectJob) -> Composition:
        value = manifest(root, job['shots'])
        promo = job.get('_promoComposition')
        if promo:
            value.update(promo['render'])
            value['assets_dir'] = str(root / 'shots')
            value['narration_wav'] = promo['audio']
            path = root / 'manifests' / 'compose.json'
            write_json(path, value)
            state = compose(path, root / 'composition')
            if state['status'] != 'completed':
                raise RenderError('compose_failed', 'Composition failed')
            pending = root / 'output.pending.mp4'
            shutil.copyfile(state['candidate'], pending)
            frames = sum(s['frames'] for s in value['shots'])
            from video_tools.video_candidate import check_direct_output
            checks = check_direct_output(pending, frames=frames, fps=FPS, narrated=True,
                                         diagnostic=root / 'checks' / 'output.json')
            if not _checks_ok(checks, narrated=True):
                raise OutputCheckError(checks)
            pending.replace(root / 'output.mp4')
            return {'durationSeconds': frames / FPS, 'frames': frames, 'checks': checks}
        # Composition can be invoked independently of render, including for
        # older jobs. Validate the renderer's original cache contract here too.
        from video_render import multi_shot
        for shot in job['shots']:
            sid = shot['shotId']
            shot_path = root / 'manifests' / (sid + '.json')
            write_json(shot_path, manifest(root, [shot]))
            loaded = load_manifest(shot_path)
            cache = root / 'cache' / sid
            frame_root = cache / sid / 'frames'
            try:
                state = json.loads((cache / 'shot-status.json').read_text())
                entry = state['shots'][0]
                runtime = multi_shot.runtime_identity(loaded)
                request = multi_shot.request_for(loaded, loaded['shots'][0], transparent=False)
                expected = multi_shot.fingerprint(request, runtime)
                valid = (entry.get('id') == sid and multi_shot.cache_valid(
                    entry, expected, frame_root, loaded['shots'][0]['frames']))
                evidence_path = cache / 'direct-evidence.json'
                if valid and (shot.get("measuredSeconds") is not None or evidence_path.exists()):
                    valid = json.loads(evidence_path.read_text()) == _cache_evidence(cache, sid, shot, loaded, state)
            except (OSError, ValueError, TypeError, KeyError, IndexError):
                valid = False
            if valid:
                try:
                    _boundary_check(frame_root, sid, loaded['shots'][0]['frames'])
                except RenderError:
                    valid = False
            if not valid:
                self.render(root, shot)
        frames = sum(s['frames'] for s in value['shots'])
        narrated = job['narration']['status'] == 'ready'
        pending = root / 'output.pending.mp4'
        if narrated:
            # Seed the composer's existing content-addressed cache from shots
            # rendered immediately after writing. Composition never needs to
            # regenerate an unaffected shot.
            with owned_workspace(root / 'composition', root / 'shots', 'compose') as workspace:
                destination = workspace / 'render'
                destination.mkdir(parents=True, exist_ok=True)
                entries = []
                for shot in value['shots']:
                    sid = shot['id']
                    cache = root / 'cache' / sid
                    entry = json.loads((cache / 'shot-status.json').read_text())['shots'][0]
                    target = destination / sid
                    if target.exists():
                        shutil.rmtree(target)
                    shutil.copytree(cache / sid, target, copy_function=os.link)
                    entry['frames_dir'] = str(target / 'frames')
                    entries.append(entry)
                write_json(destination / 'shot-status.json', {'shots': entries})
            value['narration_wav'] = str(root / 'narration.wav')
            path = root / 'manifests' / 'compose.json'
            write_json(path, value)
            state = compose(path, root / 'composition')
            if state['status'] != 'completed':
                raise RenderError('compose_failed', 'Composition failed')
            shutil.copyfile(state['candidate'], pending)
        else:
            segments = root / 'silent'
            segments.mkdir(exist_ok=True)
            for shot in value['shots']:
                sid = shot['id']
                run_ffmpeg(['-framerate', str(FPS), '-start_number', '0', '-i',
                            str(root / 'cache' / sid / sid / 'frames' / 'frame-%06d.png'),
                            '-frames:v', str(shot['frames']), '-an', '-c:v', 'libx264', '-threads', '1',
                            '-crf', '18', '-pix_fmt', 'yuv420p', str(segments / (sid + '.pending.mp4'))])
                (segments / (sid + '.pending.mp4')).replace(segments / (sid + '.mp4'))
            atomic_bytes(segments / 'concat.txt', concat_schedule(value['shots'], FPS).encode())
            duration = frames / FPS
            run_ffmpeg(['-f', 'concat', '-safe', '1', '-i', str(segments / 'concat.txt'),
                        '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo',
                        '-filter_complex', f'[1:a]atrim=duration={duration:.9f},asetpts=PTS-STARTPTS[audio]',
                        '-map', '0:v:0', '-map', '[audio]', '-c:v', 'copy',
                        '-c:a', 'aac', '-b:a', '128k', '-threads', '1',
                        '-map_metadata', '-1', '-movflags', '+faststart', str(pending)])
        from video_tools.video_candidate import check_direct_output
        checks = check_direct_output(pending, frames=frames, fps=FPS, narrated=narrated,
                                     diagnostic=root / 'checks' / 'output.json')
        if not _checks_ok(checks, narrated=narrated):
            raise OutputCheckError(checks)
        if not narrated and not _has_audio_track(pending):
            raise OutputCheckError({**checks, 'playable': 'fail', 'audioTrack': 'fail'})
        pending.replace(root / 'output.mp4')
        return {'durationSeconds': frames / FPS, 'frames': frames, 'checks': checks}


def wav_seconds(path: Path) -> float:
    with wave.open(str(path), 'rb') as audio:
        if audio.getcomptype() != 'NONE' or audio.getnframes() <= 0 or audio.getframerate() <= 0:
            raise ValueError('invalid WAV')
        expected = audio.getnframes() * audio.getnchannels() * audio.getsampwidth()
        actual = 0
        while block := audio.readframes(65536):
            actual += len(block)
        if actual != expected:
            raise ValueError('truncated WAV')
        return audio.getnframes() / audio.getframerate()

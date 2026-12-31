"""Measure native Photo output and produce the bounded MC candidate view."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.creative.schemas import AudioPlan, EDLDocument
    from scripts.json_types import JsonRecord
    from typing import TypedDict

    class PreviewVideo(TypedDict):
        artifact: str
        width: int
        height: int
        shortEdge: int
        longEdge: int

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)
import array
import copy
from datetime import datetime, timezone
from fractions import Fraction
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import uuid

SEGMENT_WAVEFORM_TIMEOUT_SECONDS = 30.0

from edit_backends.editors.kdenlive_render import probe_media, review_module
from media import file_sha256, write_text_atomic
from bridge.openclaw_product_contract import ProductContractError, load_snapshot, video_digest
from video_tools.video_subtitles import burn_subtitles, write_direct_subtitles


def _write_receipt(path, content):
    path = path.resolve()
    try:
        mode = path.stat().st_mode & 0o7777
    except FileNotFoundError:
        mode = None
    temporary = path.with_name(f'.{path.name}.{uuid.uuid4().hex}.tmp')
    write_text_atomic(path, content, temp_path=temporary, mode=mode, fsync=True,
                      cleanup='error', create_parent=False)


def ffmpeg(args, *, cwd=None):
    return subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-v', 'error', '-xerror', '-y', *args],
                          cwd=cwd, capture_output=True, timeout=1800, check=True)


def waveform_peaks(
    source: Path,
    *,
    count: int = 400,
    start_sec: float | None = None,
    duration_sec: float | None = None,
) -> list[float]:
    if type(count) is not int or not 1 <= count <= 400:
        raise ProductContractError('video_waveform_rejected')
    if start_sec is not None:
        if isinstance(start_sec, bool) or not isinstance(start_sec, (int, float)) or not math.isfinite(start_sec) or start_sec < 0:
            raise ProductContractError('video_waveform_rejected')
        start_sec = float(start_sec)
    if duration_sec is not None:
        if isinstance(duration_sec, bool) or not isinstance(duration_sec, (int, float)) or not math.isfinite(duration_sec) or duration_sec <= 0:
            raise ProductContractError('video_waveform_rejected')
        duration_sec = float(duration_sec)
    info = probe_media(source)
    audio = next((s for s in info['streams'] if s.get('codec_type') == 'audio'), None)
    if audio is None:
        raise ProductContractError('video_waveform_audio_missing')
    total_duration = float(audio.get('duration') or info['format']['duration'])
    if start_sec is not None:
        if start_sec >= total_duration:
            raise ProductContractError('video_waveform_decode_failed')
        available = total_duration - start_sec
    else:
        available = total_duration
    duration = min(duration_sec, available) if duration_sec is not None else available
    if not math.isfinite(duration) or duration <= 0:
        raise ProductContractError('video_waveform_decode_failed')
    samples_per_bin = max(1, math.ceil(duration * 8000 / count))
    peaks = [0.0] * count
    seen = 0
    cmd = ['ffmpeg', '-nostdin', '-v', 'error']
    if start_sec is not None:
        cmd += ['-ss', f'{start_sec:.6f}']
    if duration_sec is not None:
        cmd += ['-t', f'{duration_sec:.6f}']
    cmd += ['-i', str(source)]
    if duration_sec is not None:
        cmd += ['-vn']
    cmd += ['-map', '0:a:0', '-ac', '1', '-ar', '8000', '-f', 's16le', '-']
    timed_out = threading.Event()
    # Stream bounded PCM chunks; never hold an original audio file in memory.
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errors)
        timer: threading.Timer | None = None
        if duration_sec is not None:
            def _kill_on_timeout() -> None:
                timed_out.set()
                if process.poll() is None:
                    try:
                        process.kill()
                    except OSError:
                        pass

            timer = threading.Timer(SEGMENT_WAVEFORM_TIMEOUT_SECONDS, _kill_on_timeout)
            timer.daemon = True
            timer.start()
        try:
            pending = b''
            while chunk := process.stdout.read(8192):
                if pending:
                    chunk = pending + chunk
                    pending = b''
                if len(chunk) % 2:
                    pending = chunk[-1:]
                    chunk = chunk[:-1]
                if not chunk:
                    continue
                values = array.array('h', chunk)
                if sys.byteorder != 'little':
                    values.byteswap()
                for value in values:
                    index = min(count - 1, seen // samples_per_bin)
                    peaks[index] = max(peaks[index], abs(value) / 32768)
                    seen += 1
            if timed_out.is_set() or process.wait(timeout=30) or not seen:
                raise ProductContractError('video_waveform_decode_failed')
        finally:
            if timer is not None:
                timer.cancel()
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()
    return peaks[:min(count, math.ceil(seen / samples_per_bin))]


def preview_video(video: Path, output: Path, *, exact_480: bool = False) -> PreviewVideo:
    info = probe_media(video)
    v = next(s for s in info['streams'] if s.get('codec_type') == 'video')
    duration = float(v.get('duration') or info['format']['duration'])
    factor = min(1, 480 / min(v['width'], v['height']), 854 / max(v['width'], v['height']))
    width, height = max(2, int(v['width'] * factor) // 2 * 2), max(2, int(v['height'] * factor) // 2 * 2)
    if exact_480:
        short, long = sorted((v['width'], v['height']))
        long_edge = min(854, round(long * 240 / short) * 2)
        width, height = (long_edge, 480) if v['width'] >= v['height'] else (480, long_edge)
        scale = (f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                 f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1")
    else:
        scale = f"scale={width}:{height}"
    budget = int(20_000_000 * 8 * .94 / duration) - 128000
    if budget < 32000:
        raise ProductContractError('video_preview_budget_exceeded')
    ffmpeg(['-i', str(video), '-vf', scale, '-map', '0:v:0', '-map', '0:a:0',
            '-c:v', 'libx264', '-threads', '1', '-b:v', str(min(1_000_000, budget)), '-maxrate', str(min(1_000_000, budget)),
            '-bufsize', str(min(2_000_000, budget * 2)), '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '128k',
            '-map_metadata', '-1', '-movflags', '+faststart', str(output)])
    if not 0 < output.stat().st_size <= 20_000_000:
        output.unlink()
        raise ProductContractError('video_preview_size_rejected')
    actual = probe_media(output)
    videos = [s for s in actual['streams'] if s.get('codec_type') == 'video']
    audios = [s for s in actual['streams'] if s.get('codec_type') == 'audio']
    if len(videos) != 1 or len(audios) != 1 or videos[0]['codec_name'] != 'h264' or audios[0]['codec_name'] != 'aac':
        raise ProductContractError('video_preview_container_rejected')
    ffmpeg(['-i', str(output), '-f', 'null', '-'])
    return {'artifact': {'artifactId': 'art_' + file_sha256(output)[:32], 'sha256': 'sha256:' + file_sha256(output),
                         'mimeType': 'video/mp4', 'sizeBytes': output.stat().st_size,
                         'downloadPath': load_snapshot()['api_base'] + '/jobs/local/video-artifacts/art_' + file_sha256(output)[:32]},
            'width': width, 'height': height, 'shortEdge': min(width, height), 'longEdge': max(width, height)}


def mixed_edl_preview(video: Path, output: Path, *, edl: EDLDocument, project: Path) -> AudioPlan:
    """Replace embedded audio with the validated EDL mix on the same film clock."""
    from edl_contract import normalise_edl, parse_time_range
    from creative.render_preview import build_plan, execute_plan
    normalized = normalise_edl(edl)
    metadata = probe_media(video)
    stream = next(s for s in metadata['streams'] if s.get('codec_type') == 'video')
    duration = float(stream.get('duration') or metadata['format']['duration'])
    expected = max(parse_time_range(c['time_range'])[1] for c in normalized['clips'])
    # A frame-grid header can differ by less than one frame; another cut cannot.
    fps = float(Fraction(stream['avg_frame_rate']))
    if abs(duration - expected) > 1 / fps + 1e-6:
        raise ProductContractError('audio_preview_duration_mismatch')
    plan = build_plan(normalized, project=project, output=output, video=video)
    execute_plan(plan)
    return plan['audio_plan']


def cut_projection(plan: JsonRecord, source_duration: float) -> list[JsonRecord]:
    cuts, cursor = [], 0.0
    # The execution map uses the editor's frame grid. Resampling a source at
    # another rate can leave half a frame of header duration; that is no edit.
    planned_end = round(source_duration * plan['fps']) / plan['fps'] if plan.get('time_map') else source_duration
    for item in plan.get('time_map', []):
        if item['source_start'] > cursor:
            cuts.append({'kind': 'silence', 'startSeconds': cursor, 'endSeconds': item['source_start']})
        cursor = item['source_end']
    if plan.get('time_map') and cursor < planned_end - 1e-6:
        cuts.append({'kind': 'silence', 'startSeconds': cursor, 'endSeconds': planned_end})
    # Kind comes from executed, frame-aligned cut facts; never infer it from a gap.
    if cuts:
        executed = plan.get('executed_cuts')
        if not isinstance(executed, list) or len(executed) != len(cuts):
            raise ProductContractError('photo_cut_projection_missing')
        for cut, fact in zip(cuts, executed):
            if abs(cut['startSeconds'] - fact['startSeconds']) > 1e-6 or abs(cut['endSeconds'] - fact['endSeconds']) > 1e-6:
                raise ProductContractError('photo_cut_projection_missing')
            cut['kind'] = fact['kind']
            cut['endSeconds'] = min(cut['endSeconds'], source_duration)
    return cuts


def shot_poster(shot: JsonRecord, output_dir: Path, workspace: Path) -> dict[str, str | int]:
    from video_tools.video_derivatives import jpeg_frame
    poster = output_dir / ('poster-' + shot['id'] + '.jpg')
    measured = jpeg_frame(Path(shot['frames_dir']) / 'frame-000000.png', poster)
    return {'poster_ref': str(poster.resolve().relative_to(workspace.resolve())),
            'poster_width': measured['width'], 'poster_height': measured['height'],
            'poster_short_edge': measured['shortEdge']}


def failed_shot_progress(native: JsonRecord, descriptor: JsonRecord, fps: float, *,
                         output_dir: Path | None = None, workspace: Path | None = None) -> JsonRecord:
    """Project measured counters, a bounded line number and only an asset basename."""
    known = {row['shot']['shotId'] for row in descriptor['shots']}
    selected = {descriptor['retryShotId']} if descriptor.get('retryShotId') else set(descriptor.get('renderShotIds', known))
    progress = []
    for shot in native.get('shots', []):
        if shot.get('id') not in known or shot['id'] not in selected or shot.get('status') not in {'failed', 'completed'}:
            continue
        code = shot.get('code') if shot['status'] == 'failed' else None
        if code is not None and (not isinstance(code, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,127}', code)):
            code = 'photo_execution_failed'
        progress.append({'shotId': shot['id'], 'status': shot['status'], 'renderedFrames': shot.get('progress_frames', 0),
                         'totalFrames': shot['total_frames'], 'durationSeconds': shot['total_frames'] / fps,
                         'failureCode': code, 'lineNumber': None, 'assetName': None, 'timeoutSeconds': None, 'codeExcerpt': None})
        if shot['status'] == 'failed':
            line = shot.get('line')
            if type(line) is int and 1 <= line <= 2147483647:
                progress[-1]['failedLine'] = line
            asset = shot.get('file')
            if isinstance(asset, str):
                name = asset.replace('\\', '/').rsplit('/', 1)[-1]
                if name not in {'', '.', '..'} and len(name) <= 120 and not any(ord(c) < 32 or ord(c) == 127 or c in ':?#' for c in name):
                    progress[-1]['missingAsset'] = name
        elif output_dir is not None and workspace is not None:
            progress[-1].update(shot_poster(shot, output_dir, workspace))
    failed = [shot['shotId'] for shot in progress if shot['status'] == 'failed']
    return {'shotProgress': progress, 'failedShotId': failed[0] if len(failed) == 1 else None}


def project_candidate(*, native: JsonRecord, descriptor: JsonRecord, source: Path, original_hashes: dict[Path, str],
                      output_dir: Path, workspace: Path, edl: EDLDocument | None = None, project: Path | None = None,
                      exact_480: bool = False) -> JsonRecord:
    if native.get('status') not in {'candidate', 'completed'}:
        raise ProductContractError('photo_native_candidate_missing')
    video = Path(native.get('output') or native.get('candidate') or '')
    if not video.is_file() or video in original_hashes:
        raise ProductContractError('photo_native_candidate_missing')
    output_dir.mkdir(parents=True, exist_ok=True)
    plan = json.loads(Path(native['manifest']).read_text()) if native.get('manifest') else {}
    if plan and (plan['output']['sha256'] != file_sha256(video) or plan['output']['path'] != str(video)):
        raise ProductContractError('photo_native_candidate_changed')
    if plan:
        for item in plan['inputs']:
            path = Path(item['path'])
            if file_sha256(path) != item['sha256']:
                raise ProductContractError('photo_native_candidate_changed')
    if edl is not None:
        identity = descriptor['identity']
        revision = edl.get('project_revision')
        if (project is None or edl.get('project_id') != identity['photoProjectId']
                or type(revision) is not type(identity['photoProjectRevision'])
                or revision != identity['photoProjectRevision']):
            raise ProductContractError('audio_preview_identity_mismatch')
        mixed = output_dir / 'mixed.mp4'
        mixed_edl_preview(video, mixed, edl=edl, project=project)
        video = mixed
    metadata = probe_media(video)
    v = next(s for s in metadata['streams'] if s.get('codec_type') == 'video')
    duration = float(v['duration']); fps = float(Fraction(v['avg_frame_rate']))
    expected = native.get('frames') if plan else native['checks']['frames']
    source_info = probe_media(source)
    source_stream = next((s for s in source_info['streams'] if s.get('codec_type') == 'video'), None)
    source_duration = float((source_stream or {}).get('duration') or source_info['format']['duration'])
    cuts = cut_projection(plan, source_duration)
    subtitle_path = Path(plan['subtitles']) if plan.get('subtitles') else output_dir / 'subtitles.srt'
    if not plan.get('subtitles'):
        write_direct_subtitles(descriptor, subtitle_path, fps=fps, total_frames=expected)
    subtitle_text = subtitle_path.read_text(encoding='utf-8')
    if re.search(r"(?:^|[\s\"'=(:：])(?:/(?:[\w.-]+/)+[^\s\"']*|[A-Za-z]:[\\/][^\s\"']*)", subtitle_text):
        raise ProductContractError('photo_subtitle_projection_rejected')
    if len(subtitle_text.encode()) > 200000 or '\x00' in subtitle_text:
        raise ProductContractError('photo_subtitle_projection_rejected')
    # Validate timeline before burning; malformed/out-of-bounds cues never render.
    review = review_module().check_output_video(video, original_hashes=original_hashes, subtitles=subtitle_path,
                                               expected_duration=expected / fps, expected_frames=expected, expected_fps=fps)
    subtitle_check = next(c for c in review['checks'] if c['check'] == 'subtitles')
    if subtitle_check['status'] != 'passed':
        raise ProductContractError('photo_subtitle_projection_rejected')
    if plan.get('subtitle_burned_in'):
        captioned = video
        bottom = plan['subtitle_bottom_ratio']
    else:
        captioned = output_dir / 'captioned.mp4'
        bottom = burn_subtitles(video, subtitle_path, captioned)
    preview_path = output_dir / 'preview.mp4'
    preview = preview_video(captioned, preview_path, exact_480=exact_480)
    measured = review_module().check_output_video(captioned, original_hashes=original_hashes, subtitles=subtitle_path,
                                                 expected_duration=expected/fps, expected_frames=expected, expected_fps=fps)
    groups = {}
    for c in measured['checks']:
        groups.setdefault(c['check'], []).append(c)
    def status(names):
        values = [c['status'] for name in names for c in groups.get(name, [])]
        return 'fail' if 'failed' in values else ('pass' if values and len(values) >= len(names) and all(s == 'passed' for s in values) else 'unknown')
    frames = next(c for c in groups['frames'] if 'frames' in c['details'])['details']['frames']
    av = groups['av_duration'][0]['details'].get('stream_seconds')
    if av is None or len(av) != 2:
        raise ProductContractError('photo_av_projection_missing')
    from video_tools.video_black_frames import inspect_black_frames
    black = inspect_black_frames(video, output_dir / 'black-frame-check.json')
    checks = {'playable': status(['decode', 'tracks']), 'avSync': status(['av_duration']),
              'frameCount': status(['frames']), 'sourceUnchanged': status(['original_integrity']),
              'subtitles': status(['subtitles']), 'blackFrames': black['status'],
              'avOffsetSeconds': abs(av[0] - av[1]), 'avOffsetLimitSeconds': .1, 'expectedFrames': expected, 'actualFrames': frames}
    successful = all(checks[k] == 'pass' for k in ('playable', 'avSync', 'frameCount', 'sourceUnchanged', 'subtitles', 'blackFrames'))
    # Direct composition's source is the original narration, with no edit cuts.
    removed = sum(c['endSeconds'] - c['startSeconds'] for c in cuts)
    if abs(source_duration - removed - duration) > .1:
        raise ProductContractError('photo_source_timing_rejected')
    placements = {}
    executed_placements = plan.get('animation_placements', [])
    if not plan and descriptor['animations']:
        rendered = {s['id']: s for s in native.get('shots', []) if s['status'] == 'completed'}
        if len({a['shotId'] for a in descriptor['animations']}) != len(descriptor['animations']):
            raise ProductContractError('photo_animation_projection_missing')
        executed_placements = []
        for animation in descriptor['animations']:
            shot = rendered.get(animation['shotId'])
            if shot is None:
                raise ProductContractError('photo_animation_projection_missing')
            start = shot['start_frame'] / fps
            executed_placements.append({'animation_id': animation['animationId'], 'start': start,
                                        'end': start + shot.get('animation_frames', shot['total_frames']) / fps})
    for placement in executed_placements:
        aid = placement['animation_id']
        if aid in placements:
            if abs(placements[aid]['end'] - placement['start']) > 1e-6:
                raise ProductContractError('photo_animation_projection_missing')
            placements[aid]['end'] = placement['end']
        else:
            placements[aid] = copy.deepcopy(placement)
    if set(placements) != {a['animationId'] for a in descriptor['animations']}:
        raise ProductContractError('photo_animation_projection_missing')
    animations = []
    for original in descriptor['animations']:
        placement = placements[original['animationId']]
        animation = copy.deepcopy(original)
        animation.update(suggestedStartSeconds=placement['start'], durationSeconds=placement['end'] - placement['start'], timeBasis='edited')
        animations.append(animation)
    candidate = {'publicCandidateId': 'candidate_' + file_sha256(captioned)[:32], 'identity': copy.deepcopy(descriptor['identity']),
                 'status': 'candidate' if successful else 'check_failed', 'description': '', 'provenance': 'native_readback',
                 'durationSeconds': duration, 'sourceDurationSeconds': source_duration, 'frameCount': frames, 'fps': fps,
                 'removedSeconds': removed, 'cutCount': len(cuts), 'cuts': cuts, 'animations': animations, 'checks': checks,
                 'subtitles': subtitle_text, 'subtitleBurnedIn': True, 'subtitleBottomRatio': bottom, 'preview': preview,
                 'returnedAt': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'), 'waveformPeaks': waveform_peaks(source)}
    candidate['candidateDigest'] = video_digest(candidate)
    progress = {'shotProgress': [], 'waveformPeaks': candidate['waveformPeaks'], 'waveformSource': 'source' if plan else 'narration'}
    if plan:
        progress.update(precutCount=len(cuts), exported=True)
    for shot in native.get('shots', []):
        if shot['id'] not in {r['shot']['shotId'] for r in descriptor['shots']}:
            raise ProductContractError('photo_shot_identity_rejected')
        selected = [descriptor['retryShotId']] if descriptor.get('retryShotId') else descriptor.get('renderShotIds')
        if selected is not None and shot['id'] not in selected:
            continue
        shot_fps = native.get('shot_fps', fps)
        progress['shotProgress'].append({'shotId': shot['id'], 'status': 'completed' if shot['status'] == 'completed' else 'failed',
                                        'renderedFrames': shot.get('progress_frames', 0), 'totalFrames': shot['total_frames'],
                                        'durationSeconds': shot['total_frames'] / shot_fps, 'failureCode': None,
                                        'lineNumber': None, 'assetName': None, 'timeoutSeconds': None, 'codeExcerpt': None})
        if not plan and shot['status'] == 'completed':
            progress['shotProgress'][-1].update(shot_poster(shot, output_dir, workspace))
    payload = {'candidate': candidate, 'preview_ref': str(preview_path.resolve().relative_to(workspace.resolve())), 'progress': progress}
    if edl is not None:
        from edl_contract import normalise_edl
        payload['preview_edl_digest'] = video_digest(normalise_edl(edl))
    encoded = json.dumps(payload, ensure_ascii=True, allow_nan=False)
    if len(encoded.encode()) > 1_000_000:
        raise ProductContractError('video_candidate_size_rejected')
    _write_receipt(output_dir / 'candidate.json', encoded + '\n')
    return payload


def check_direct_output(video: Path, *, frames: int, fps: int, narrated: bool, diagnostic: Path) -> JsonRecord:
    """Apply existing decode/frame/black-frame checks to a local direct preview."""
    from video_tools.video_black_frames import inspect_black_frames
    measured = review_module().check_output_video(video, expected_duration=frames / fps,
                                                  expected_frames=frames, expected_fps=fps)
    groups = {}
    for check in measured['checks']:
        groups.setdefault(check['check'], []).append(check)
    metadata = probe_media(video)
    videos = [s for s in metadata['streams'] if s.get('codec_type') == 'video']
    audios = [s for s in metadata['streams'] if s.get('codec_type') == 'audio']
    tracks_ok = len(videos) == 1 and (len(audios) == 1 if narrated else len(audios) in (0, 1))
    def passed(name):
        return bool(groups.get(name)) and all(c['status'] == 'passed' for c in groups[name])
    offset = None
    if narrated and tracks_ok:
        try:
            v_dur = float(videos[0]['duration'])
            a_dur = float(audios[0]['duration'])
            if math.isfinite(v_dur) and math.isfinite(a_dur):
                offset = abs(v_dur - a_dur)
        except (KeyError, TypeError, ValueError):
            offset = None
    diagnostic.parent.mkdir(parents=True, exist_ok=True)
    black = inspect_black_frames(video, diagnostic.with_name('black-frames.json'))
    result = {'playable': 'pass' if tracks_ok and passed('decode') else 'fail',
              'frameCount': 'pass' if passed('frames') else 'fail',
              'avOffsetSeconds': offset, 'blackFrames': black['status']}
    from video_render.multi_shot import write_json
    write_json(diagnostic, {'checks': result, 'review': measured})
    return result

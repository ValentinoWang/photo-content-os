"""Generate a resumable, labelled avatar clip with DashScope videoretalk."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, NoReturn, TypedDict
from urllib.parse import parse_qsl, urlsplit

import requests
_SCRIPTS = Path(__file__).resolve().parents[1]
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))
from atomic_write import atomic_write_text
from media import ffprobe_json, write_json_atomic

if __package__:
    from .constants import (
        BASE,
        TIMEOUT,
    )
else:
    try:
        from scripts.avatar.constants import (
            BASE,
            TIMEOUT,
        )
    except ImportError:
        from constants import (
            BASE,
            TIMEOUT,
        )


CutReason = Literal['silence', 'hard', 'end']


class AudioSegment(TypedDict):
    start: float
    end: float
    cut: CutReason


class AvatarEstimate(TypedDict):
    segments: list[AudioSegment]
    total_seconds: float
    estimated_yuan: float


class AvatarResult(AvatarEstimate, total=False):
    output: str


class LedgerSegment(TypedDict, total=False):
    """Resume can read partial rows from earlier runs."""
    start: float
    end: float
    cut: CutReason
    audio_sha256: str
    video_sha256: str
    parameters_sha256: str
    status: Literal['ready', 'submitting', 'rejected', 'submitted', 'completed']
    task_id: str | None
    provider_code: str
    rejected_at: str
    forgotten_at: str
    forget_reason: str
    result_sha256: str


class _LedgerRows(TypedDict):
    segments: list[LedgerSegment]


class AvatarLedger(_LedgerRows, total=False):
    model: Literal['videoretalk']
    material: Literal['self', 'public-sample']
    owner_consent: str | None
    updated_at: str


class AvatarError(Exception):
    def __init__(self, code: str, *, provider_code: str | None = None, http_status: int | None = None):
        self.code = code
        self.provider_code = provider_code
        self.http_status = http_status
        message = code
        if code == 'avatar_account_arrears':
            message += ' 百炼账号欠费或状态异常，请到阿里云控制台处理后重试'
        if provider_code is not None:
            message += f' provider_code={provider_code}'
        super().__init__(message)


def fail(code: str) -> NoReturn:
    raise AvatarError(code) from None


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def utc():
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


def write_json(path, value):
    write_json_atomic(path, value, random_temp=True, trailing_newline=False,
                      fsync=True, cleanup='write_error')


def read_ledger(path: Path) -> AvatarLedger:
    try:
        ledger = json.loads(path.read_text(encoding='utf-8'))
        segments = ledger['segments']
        if not isinstance(segments, list) or any(not isinstance(row, dict) for row in segments):
            raise ValueError()
        return ledger
    except (ValueError, KeyError, OSError, TypeError):
        fail('avatar_input_invalid')


def forget_unknown(out_dir: Path, segment: int, reason: str) -> None:
    """Reset a single unknown submission after the operator checks the provider."""
    if not reason.strip() or segment < 0:
        fail('avatar_input_invalid')
    path = out_dir / 'avatar-ledger.json'
    ledger = read_ledger(path)
    if segment >= len(ledger['segments']):
        fail('avatar_input_invalid')
    row = ledger['segments'][segment]
    if row.get('status') != 'submitting' or row.get('task_id'):
        fail('avatar_input_invalid')
    now = utc()
    row.update(status='ready', task_id=None, forgotten_at=now, forget_reason=reason)
    ledger['updated_at'] = now
    write_json(path, ledger)


def command(args):
    try:
        return subprocess.run(args, check=True, capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError):
        fail('avatar_input_invalid')


def duration(path, stream_type):
    try:
        info = ffprobe_json(path)
        streams = [s for s in info['streams'] if not s.get('disposition', {}).get('attached_pic')]
        selected = next((s for s in streams if s.get('codec_type') == stream_type), None)
        if selected is None:
            fail('avatar_input_invalid')
        # In mixed containers the longest track sets the container duration.
        raw = selected.get('duration')
        if raw in (None, 'N/A') and (len(streams) == 1 or stream_type == 'video'):
            raw = info['format']['duration']
        value = float(raw)
        if not 0 < value < float('inf'):
            raise ValueError()
        return value
    except (KeyError, OSError, TypeError, ValueError):
        fail('avatar_input_invalid')


def plan_audio(audio, maximum) -> tuple[float, list[AudioSegment]]:
    total = duration(audio, 'audio')
    if total <= maximum:
        return total, [{'start': 0.0, 'end': total, 'cut': 'end'}]
    output = command(['ffmpeg', '-nostdin', '-hide_banner', '-i', str(audio), '-map', '0:a:0',
                      '-af', 'silencedetect=noise=-35dB:d=0.25', '-f', 'null', '-']).stderr
    starts = [float(x) for x in re.findall(r'silence_start: ([\d.]+)', output)]
    ends = [float(x) for x in re.findall(r'silence_end: ([\d.]+)', output)]
    intervals = list(zip(starts, ends))
    if len(starts) > len(ends):
        intervals.append((starts[-1], total))
    segments: list[AudioSegment] = []
    start = 0.0
    while total - start > maximum:
        lower = start + min(90, maximum * 0.8)
        upper = start + maximum
        choices = [(min(b, upper) - max(a, lower), (max(a, lower) + min(b, upper)) / 2) for a, b in intervals if min(b, upper) > max(a, lower)]
        end = max(choices)[1] if choices else upper
        segments.append({'start': start, 'end': end, 'cut': 'silence' if choices else 'hard'})
        start = end
    segments.append({'start': start, 'end': total, 'cut': 'end'})
    return total, segments


class Client:
    def __init__(self, key, transport=None):
        self.key = key
        self.http = transport or requests.Session()

    def check_response(self, response, fallback):
        status = response.status_code
        if 200 <= status < 300:
            return
        try:
            payload = response.json()
        except ValueError:
            payload = None
        code = payload.get('code') if isinstance(payload, dict) else None
        safe_code = None
        if isinstance(code, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', code):
            if not self.key or self.key not in code:
                safe_code = code
        error_code = 'avatar_account_arrears' if code == 'Arrearage' else fallback
        raise AvatarError(error_code, provider_code=safe_code, http_status=status)

    def upload(self, path):
        try:
            r = self.http.get(BASE + '/uploads', params={'action': 'getPolicy', 'model': 'videoretalk'}, headers={'Authorization': 'Bearer ' + self.key}, timeout=TIMEOUT, allow_redirects=False)
            self.check_response(r, 'avatar_upload_failed')
            p = r.json()['data']
            key = p['upload_dir'] + '/' + path.name
            fields = {'OSSAccessKeyId': p['oss_access_key_id'], 'Signature': p['signature'], 'policy': p['policy'], 'x-oss-object-acl': p['x_oss_object_acl'], 'x-oss-forbid-overwrite': p['x_oss_forbid_overwrite'], 'key': key, 'success_action_status': '200'}
            with path.open('rb') as f:
                r = self.http.post(p['upload_host'], data=fields, files={'file': (path.name, f)}, timeout=TIMEOUT, allow_redirects=False)
                self.check_response(r, 'avatar_upload_failed')
            return 'oss://' + key
        except (OSError, ValueError, KeyError, TypeError):
            fail('avatar_upload_failed')

    def submit(self, video, audio):
        try:
            r = self.http.post(BASE + '/services/aigc/image2video/video-synthesis', headers={'Authorization': 'Bearer ' + self.key, 'X-DashScope-Async': 'enable', 'X-DashScope-OssResourceResolve': 'enable'}, json={'model': 'videoretalk', 'input': {'video_url': video, 'audio_url': audio, 'ref_image_url': ''}, 'parameters': {'video_extension': True}}, timeout=TIMEOUT, allow_redirects=False)
        except requests.RequestException:
            fail('avatar_submit_unknown')
        fallback = 'avatar_submit_failed' if 400 <= r.status_code < 500 else 'avatar_submit_unknown'
        self.check_response(r, fallback)
        try:
            task_id = r.json()['output']['task_id']
        except (ValueError, KeyError, TypeError):
            fail('avatar_submit_unknown')
        if not isinstance(task_id, str) or not task_id.strip():
            fail('avatar_submit_unknown')
        return task_id

    def poll(self, task_id, deadline):
        while time.monotonic() < deadline:
            try:
                r = self.http.get(BASE + '/tasks/' + task_id, headers={'Authorization': 'Bearer ' + self.key}, timeout=TIMEOUT, allow_redirects=False)
                self.check_response(r, 'avatar_task_failed')
                output = r.json()['output']
                status = output['task_status']
            except (OSError, ValueError, KeyError, TypeError):
                fail('avatar_task_failed')
            if status == 'SUCCEEDED':
                return output.get('video_url', '')
            if status not in ('PENDING', 'RUNNING'):
                fail('avatar_task_failed')
            time.sleep(min(5, max(0, deadline - time.monotonic())))
        fail('avatar_timeout')

    def download(self, url, target):
        try:
            u = urlsplit(url)
            host = u.hostname or ''
            signed = any(k.lower() in ('signature', 'x-oss-signature') and v for k, v in parse_qsl(u.query))
            if u.scheme not in ('http', 'https') or (u.scheme == 'http' and not signed) or u.username or u.password or u.port not in (None, 443) or not host.startswith('dashscope-') or '.oss-' not in host or not host.endswith('.aliyuncs.com'):
                fail('avatar_result_url_invalid')
        except ValueError:
            fail('avatar_result_url_invalid')
        if u.scheme == 'http':
            url = 'https' + url[4:]
        try:
            r = self.http.get(url, timeout=TIMEOUT, stream=True, allow_redirects=False)
            r.raise_for_status()
            if not 200 <= r.status_code < 300:
                fail('avatar_download_failed')
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
                name = f.name
                try:
                    for chunk in r.iter_content(1024 * 1024):
                        f.write(chunk)
                except BaseException:
                    os.unlink(name)
                    raise
            os.replace(name, target)
        except AvatarError:
            raise
        except Exception:
            fail('avatar_download_failed')


def generate_avatar_clip(video: Path, audio: Path, out_dir: Path, *, material: str, owner_consent: str | None, api_key: str, live: bool, max_seconds: float = 110, wait_seconds: float = 900, transport=None) -> AvatarResult:
    video, audio, out_dir = Path(video), Path(audio), Path(out_dir)
    if not video.is_file() or not audio.is_file() or material not in ('self', 'public-sample') or (material == 'self' and not (owner_consent or '').strip()) or not 0 < max_seconds < 120 or not 0 < wait_seconds:
        fail('avatar_input_invalid')
    duration(video, 'video')
    total, segments = plan_audio(audio, max_seconds)
    result: AvatarResult = {'segments': segments, 'total_seconds': total, 'estimated_yuan': round(total * 0.08, 2)}
    if not live:
        return result
    if not api_key:
        fail('avatar_api_key_missing')
    out_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = out_dir / 'avatar-ledger.json'
    old = read_ledger(ledger_path)['segments'] if ledger_path.exists() else []
    ledger = {'model': 'videoretalk', 'material': material, 'owner_consent': owner_consent if material == 'self' else None, 'updated_at': utc(), 'segments': []}
    client = Client(api_key, transport)
    video_hash = digest(video)
    params_hash = hashlib.sha256(json.dumps({'model': 'videoretalk', 'video_extension': True, 'max_seconds': max_seconds}, sort_keys=True).encode()).hexdigest()
    deadline = time.monotonic() + wait_seconds
    with tempfile.TemporaryDirectory(prefix='avatar-audio-') as tmp:
        for index, seg in enumerate(segments):
            part = Path(tmp) / f'audio-{index:04d}.wav'
            command(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-ss', str(seg['start']), '-i', str(audio),
                     '-map', '0:a:0', '-t', str(seg['end'] - seg['start']), '-c:a', 'pcm_s16le', str(part)])
            identity = {'audio_sha256': digest(part), 'video_sha256': video_hash, 'parameters_sha256': params_hash}
            previous = old[index] if index < len(old) else {}
            row = dict(previous) if all(previous.get(k) == v for k, v in identity.items()) else {}
            row.update(identity, **seg)
            ledger['segments'].append(row)
            # Preserve untouched later rows until they are processed; a crash must not erase their task IDs.
            def save():
                ledger['updated_at'] = utc()
                snapshot = dict(ledger, segments=ledger['segments'] + old[len(ledger['segments']):])
                write_json(ledger_path, snapshot)
            target = out_dir / f'segment-{index:04d}.mp4'
            if row.get('status') == 'completed' and target.is_file() and row.get('result_sha256') == digest(target):
                save()
                continue
            if row.get('status') == 'submitting' and not row.get('task_id'):
                fail('avatar_submit_unknown')
            if not row.get('task_id'):
                v = client.upload(video)
                a = client.upload(part)
                row.update(status='submitting', task_id=None)
                row.pop('provider_code', None)
                row.pop('rejected_at', None)
                save()
                try:
                    task_id = client.submit(v, a)
                except AvatarError as error:
                    if error.http_status is not None and 400 <= error.http_status < 500:
                        row.update(status='rejected', rejected_at=utc())
                        if error.provider_code is not None:
                            row['provider_code'] = error.provider_code
                        save()
                    raise
                row.update(task_id=task_id, status='submitted')
                save()
            url = client.poll(row['task_id'], deadline)
            client.download(url, target)
            row.update(status='completed', result_sha256=digest(target))
            save()
    # Remove obsolete rows once every current segment is accounted for.
    ledger['updated_at'] = utc()
    write_json(ledger_path, ledger)
    concat = out_dir / 'avatar.concat.txt'
    atomic_write_text(concat, ''.join("file '" + str((out_dir / f'segment-{i:04d}.mp4').resolve()).replace("'", "'\\''") + "'\n" for i in range(len(segments))), encoding='utf-8')
    try:
        command(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', str(concat), '-c', 'copy', '-metadata', 'comment=AI生成', str(out_dir / 'avatar.mp4')])
    finally:
        concat.unlink(missing_ok=True)
    write_json(out_dir / 'avatar.ai-label.json', {'model': 'videoretalk', 'segments': len(segments), 'total_seconds': total, 'generated_at': utc()})
    return result | {'output': str(out_dir / 'avatar.mp4')}

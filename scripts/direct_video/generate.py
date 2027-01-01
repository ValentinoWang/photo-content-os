"""Persisted direct-video generation; all model traffic uses llm.

Shot instructions originate in the user's direct-video-shots skill; motion rules
partly derive from HeyGen HyperFrames (Apache-2.0).
"""
from __future__ import annotations

from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
import copy
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.creative.schemas import TranscriptDocument
    from scripts.direct_video.layout import LayoutReport
    from scripts.json_types import JsonRecord
    from typing import Literal, TypedDict

    class DirectShot(TypedDict, total=False):
        shotId: str
        dialogue: str
        visual: str | None
        subtitle: str | None
        camera: str | None
        audio: str | None
        text: str | None
        recipeId: str | None
        bars: int | Literal["auto"]
        estimatedSeconds: float
        measuredSeconds: float | None
        timingSource: str
        status: Literal["queued", "writing", "written", "rendering", "rendered", "failed", "interrupted"]
        failureCode: str | None
        attempts: int
        codeChars: int
        posterRevision: int
        checks: JsonRecord
        currentVersion: int
        versions: list[JsonRecord]
        boxes: list[JsonRecord]
        look: JsonRecord
        sample: bool
        fromDraft: bool


    class DirectJob(TypedDict, total=False):
        jobId: str
        projectId: str
        model: str
        style: str
        kind: Literal["promo", "talk"]
        createdAt: str
        updatedAt: str
        status: Literal["designing", "writing", "rendering", "ready", "composing", "done", "failed"]
        failureCode: str | None
        shots: list[DirectShot]
        design: JsonRecord
        narration: JsonRecord
        output: JsonRecord
        promo: JsonRecord
        _projectTitle: str
        _workerPid: int
        _awaitingInitialAlignment: bool

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from scripts.atomic_write import atomic_write_stream
from scripts.media import cached_file_sha256, stable_json_hash
from studio.desk.jobs import JobError, _begin, show_job, start_job
import re
import shutil
import threading
import time
import uuid
import wave

import llm
from direct_video.lint import declared_seconds, lint
from direct_video.media import FPS, LocalMedia, OutputCheckError, atomic_bytes, wav_seconds
from direct_video.revisions import RevisionMixin, empty_look
from direct_video.styles import StyleMixin
from direct_video.revision_library import RevisionLibrary, read_json

if __package__:
    from .constants import (
        FIRST_WRITE_EFFORT,
        MODEL,
        RULES,
        PROMO_RULES,
        SAFE_ID,
    )
else:
    try:
        from scripts.direct_video.constants import (
            FIRST_WRITE_EFFORT,
            MODEL,
            RULES,
            PROMO_RULES,
            SAFE_ID,
        )
    except ImportError:
        from constants import (
            FIRST_WRITE_EFFORT,
            MODEL,
            RULES,
            PROMO_RULES,
            SAFE_ID,
        )
# 宣传片横屏、按小节、没有口播：盖掉 shots.md 里竖屏画布、底部字幕线和「跟口播出现」几条。


class DirectVideoError(ValueError):
    def __init__(self, code: str, **details):
        self.code = code
        self.details = details
        super().__init__(code)


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


_MUSIC_SWAP_PATTERN = re.compile(r'^\.music-swap-(\d+)-[a-f0-9]+\.json$')
_MUSIC_STAGE_PATTERN = re.compile(r'^\.music-stage-(\d+)-[a-f0-9]+$')


def _fsync_dir(directory: Path) -> None:
    if sys.platform == 'win32':
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _swap_rename(src: Path, dst: Path) -> None:
    """Single rename seam used by atomic track-switch commit and rollback tests."""
    os.rename(src, dst)


def _path_digest(path: Path) -> str:
    """Content digest for files or directories so rollback can tell untouched vs lost backup."""
    h = hashlib.sha256()
    if path.is_symlink():
        h.update(b'L:')
        h.update(os.readlink(path).encode('utf-8', 'surrogateescape'))
        return h.hexdigest()
    if path.is_file():
        h.update(b'F:')
        with path.open('rb') as handle:
            while chunk := handle.read(65536):
                h.update(chunk)
        return h.hexdigest()
    if path.is_dir():
        h.update(b'D:')
        for child in sorted(path.rglob('*')):
            rel = child.relative_to(path).as_posix()
            h.update(rel.encode('utf-8', 'surrogateescape'))
            h.update(b'\0')
            if child.is_symlink():
                h.update(b'L:')
                h.update(os.readlink(child).encode('utf-8', 'surrogateescape'))
            elif child.is_file():
                h.update(b'F:')
                with child.open('rb') as handle:
                    while chunk := handle.read(65536):
                        h.update(chunk)
            elif child.is_dir():
                h.update(b'D')
            h.update(b'\n')
        return h.hexdigest()
    return 'MISSING'


def _copy_entry_bytes(src: Path, dst: Path) -> None:
    """Copy a file to backup with fsync."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    with src.open('rb') as reader, atomic_write_stream(dst, binary=True) as writer:
        while chunk := reader.read(65536):
            writer.write(chunk)


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path)


def _music_swap_journals(root: Path) -> list[Path]:
    found = [p for p in root.glob('.music-swap-*.json') if p.is_file()]
    legacy = root / 'music-swap.json'
    if legacy.is_file():
        found.append(legacy)
    return sorted(found)


def _journal_owner_pid(path: Path, data: JsonRecord | None = None) -> int | None:
    if isinstance(data, dict) and type(data.get('pid')) is int and data['pid'] > 0:
        return data['pid']
    match = _MUSIC_SWAP_PATTERN.match(path.name)
    return int(match.group(1)) if match else None


def _stage_owner_pid(path: Path) -> int | None:
    match = _MUSIC_STAGE_PATTERN.match(path.name)
    return int(match.group(1)) if match else None


def process_alive(pid) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def dump(path: Path, value) -> None:
    atomic_bytes(path, (json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + '\n').encode())


def validate_design(value: JsonRecord, shots: list[DirectShot], *, library_recipe=False) -> JsonRecord:
    if not isinstance(value, dict):
        raise DirectVideoError('design_invalid')
    palette = value.get('palette')
    scale, banned, rows = value.get('typeScale'), value.get('banned'), value.get('perShot')
    valid = (isinstance(palette, dict) and set(palette) == {'background', 'primary', 'accent', 'neutral'}
             and all(isinstance(c, str) and re.fullmatch(r'#[0-9a-fA-F]{6}', c) for c in palette.values())
             and isinstance(scale, list) and len(scale) == 3 and all(type(n) is int and 34 <= n <= 500 for n in scale)
             and scale[0] > scale[1] > scale[2]
             and isinstance(banned, list) and (len(banned) >= 1 if library_recipe else 3 <= len(banned) <= 6)
             and all(isinstance(b, str) and 0 < len(b.strip()) <= 500 for b in banned)
             and isinstance(value.get('motionRules'), str) and 0 < len(value['motionRules'].strip()) <= 1000
             and isinstance(rows, list) and len(rows) == len(shots))
    summary, short = value.get('motionSummary'), value.get('bannedShort')
    valid = (valid and isinstance(summary, str) and 0 < len(summary.strip()) <= 30
             and not re.search(r'\d+(?:\.\d+)?\s*(?:%|％|px|em|rem|秒|毫秒|帧|像素|厘米|毫米|米|度|倍|s\b|ms\b)|[（(]\s*\d+\s*[,，]\s*\d+|[xyXY]\s*[=:：]\s*\d+', summary)
             and isinstance(short, list) and 1 <= len(short) <= 8
             and all(isinstance(b, str) and 0 < len(b.strip()) <= 12 for b in short))
    if not valid:
        raise DirectVideoError('design_invalid')
    for row, shot in zip(rows, shots):
        if not isinstance(row, dict) or row.get('shotId') != shot['shotId'] or any(
            not isinstance(row.get(k), str) or not 0 < len(row[k].strip()) <= 1000 for k in ('mainAction', 'takeaway')
        ):
            raise DirectVideoError('design_invalid')
    return {**{k: value[k] for k in ('palette', 'typeScale', 'motionRules', 'banned', 'perShot')},
            'motionSummary': summary.strip(), 'bannedShort': [item.strip() for item in short]}


def validate_code(value) -> str:
    code = value.get('code') if isinstance(value, dict) else None
    if not isinstance(code, str) or len(code) >= 100000 or not code.lower().startswith('<!doctype html>') or 'window.seekFrame' not in code or not re.search(r'data-role\s*=\s*[\'"]header[\'"]', code):
        raise DirectVideoError('code_invalid')
    return code


def parse_shots(body: JsonRecord) -> list[DirectShot]:
    if body.get('model', MODEL) != MODEL:
        raise DirectVideoError('model_invalid')
    if not isinstance(body.get('style', ''), str) or len(body.get('style', '')) > 4000:
        raise DirectVideoError('style_invalid')
    kind = body.get('kind', 'talk')
    if kind not in ('talk', 'promo'):
        raise DirectVideoError('script_invalid')
    if kind == 'promo':
        promo = body.get('promo')
        if (not isinstance(promo, dict) or 'script' in body or 'storyboard' in body or 'handoff' in body
                or not isinstance(promo.get('brief'), str) or not 0 < len(promo['brief'].strip()) <= 2000
                or not isinstance(promo.get('trackId'), str) or not re.fullmatch(r'[a-f0-9]{64}', promo['trackId'])
                or type(promo.get('startBar')) is not int or promo['startBar'] < 1
                or type(promo.get('fadeOutSeconds')) not in (int, float) or promo['fadeOutSeconds'] != 1
                or not isinstance(promo.get('shots'), list) or not 1 <= len(promo['shots']) <= 99):
            raise DirectVideoError('script_invalid')
        rows = []
        for i, shot in enumerate(promo['shots'], 1):
            if not isinstance(shot, dict):
                raise DirectVideoError('script_invalid')
            visual, text, recipe, bars = (shot.get(k) for k in ('visual', 'text', 'recipeId', 'bars'))
            if (not isinstance(visual, str) or not 0 < len(visual.strip()) <= 2000
                    or (text is not None and (not isinstance(text, str) or len(text) > 2000))
                    or (recipe is not None and (not isinstance(recipe, str) or not SAFE_ID.fullmatch(recipe)))
                    or not (bars == 'auto' or type(bars) is int and 1 <= bars <= 8)):
                raise DirectVideoError('script_invalid')
            rows.append({'shotId': f'{i:02d}', 'dialogue': visual.strip(), 'visual': visual.strip(),
                         'subtitle': None, 'camera': None, 'audio': None, 'text': text,
                         'recipeId': recipe, 'bars': bars})
        return rows
    if ('script' in body) == ('storyboard' in body):
        raise DirectVideoError('script_invalid')
    if 'script' in body:
        if not isinstance(body['script'], str) or len(body['script']) > 20000:
            raise DirectVideoError('script_invalid')
        rows = [{'shotId': f'{i:02d}', 'dialogue': line.strip()}
                for i, line in enumerate((s for s in body['script'].splitlines() if s.strip()), 1)]
    else:
        storyboard = body['storyboard']
        rows = storyboard.get('shots') if isinstance(storyboard, dict) else None
    if not isinstance(rows, list) or not 1 <= len(rows) <= 99:
        raise DirectVideoError('script_invalid')
    result, ids = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise DirectVideoError('script_invalid')
        sid, dialogue = row.get('shotId'), row.get('dialogue')
        if not isinstance(sid, str) or not SAFE_ID.fullmatch(sid) or sid in ids or not isinstance(dialogue, str) or not 0 < len(dialogue.strip()) <= 2000:
            raise DirectVideoError('script_invalid')
        ids.add(sid)
        columns = {}
        for key in ('visual', 'subtitle', 'camera', 'audio'):
            if key in row and (not isinstance(row[key], str) or len(row[key].strip()) > 2000):
                raise DirectVideoError('script_invalid')
            columns[key] = row[key].strip() or None if key in row else None
        result.append({'shotId': sid, 'dialogue': dialogue, **columns})
    if sum(len(s['dialogue']) for s in result) > 20000:
        raise DirectVideoError('script_invalid')
    return result


def allocate_timing(shots: list[DirectShot], duration: float, transcript: TranscriptDocument | None) -> tuple[list[float], str]:
    """Use only exact acoustic-token boundaries; otherwise label proportional time."""
    def key(text):
        return ''.join(c.casefold() for c in text if c.isalnum())
    if not math.isfinite(duration):
        raise DirectVideoError('narration_invalid')
    total_frames = round(duration * FPS)
    if total_frames < len(shots):
        raise DirectVideoError('narration_invalid')
    boundaries = None
    if isinstance(transcript, dict):
        words = [w for s in transcript.get('segments', []) for w in s.get('words', [])]
        words = transcript.get('words') or words
        try:
            tokens = [key(w['text']) for w in words]
            expected = ''.join(key(s['dialogue']) for s in shots)
            if words and expected and ''.join(tokens) == expected:
                starts, previous_end = {}, 0.0
                offset = 0
                for word, token in zip(words, tokens):
                    start, end = float(word['start']), float(word['end'])
                    if not all(math.isfinite(t) for t in (start, end)) or start < previous_end or not start < end <= duration:
                        raise ValueError('invalid acoustic time')
                    if token:
                        starts[offset] = start
                    offset += len(token)
                    previous_end = end
                cursor = 0
                boundaries = [0]
                for shot in shots[:-1]:
                    cursor += len(key(shot['dialogue']))
                    boundaries.append(round(starts[cursor] * FPS))
                boundaries.append(total_frames)
                if any(b <= a for a, b in zip(boundaries, boundaries[1:])):
                    boundaries = None
        except (KeyError, TypeError, ValueError):
            boundaries = None
    source = 'narration' if boundaries is not None else 'proportional'
    if boundaries is None:
        weights = [len(s['dialogue']) for s in shots]
        cursor = 0
        boundaries = [0]
        for index, weight in enumerate(weights[:-1], 1):
            cursor += weight
            boundary = round(total_frames * cursor / sum(weights))
            boundaries.append(max(boundaries[-1] + 1, min(total_frames - (len(shots) - index), boundary)))
        boundaries.append(total_frames)
    return [(b - a) / FPS for a, b in zip(boundaries, boundaries[1:])], source


def failure_code(exc: Exception, default='generation_failed') -> str:
    if isinstance(exc, OutputCheckError):
        return 'output_check_failed'
    if isinstance(exc, DirectVideoError):
        return exc.code
    if isinstance(exc, llm.LLMStartupError):
        return 'claude_cli_unavailable'
    if isinstance(exc, llm.LLMError):
        text = str(exc).lower()
        return 'model_timeout' if 'timed out' in text else 'model_failed'
    return default


class Generator(StyleMixin, RevisionMixin):
    def __init__(self, state_dir: Path, *, workers: int | None = None, model_call=None, media=None):
        self.root = state_dir / 'direct-jobs'
        self.root.mkdir(parents=True, exist_ok=True)
        self.draft_root = state_dir / 'direct-style-drafts'
        workers = workers if workers is not None else int(os.environ.get('DIRECT_VIDEO_WORKERS', '3'))
        if type(workers) is not int or not 1 <= workers <= 3:
            raise ValueError('DIRECT_VIDEO_WORKERS must be between 1 and 3')
        self.workers = workers
        self.slots = threading.BoundedSemaphore(workers)
        self.lock = threading.RLock()
        self.active = set()
        # Circuit state is local to this process; a restart permits a fresh probe.
        self._channels = {}
        self._circuit_lock = threading.Lock()
        self._circuit_cooldown = 30.0
        self._dispatch_rows = {}
        self._track_changes = {}
        self.model_call = model_call or llm.generate_text
        self.media = media or LocalMedia()
        self.library = RevisionLibrary(state_dir)
        self.recover()

    def path(self, project_id: str, job_id: str) -> Path:
        if not isinstance(project_id, str) or not SAFE_ID.fullmatch(project_id) or not isinstance(job_id, str) or not re.fullmatch(r'(?:dv|ds)_[a-f0-9]{24}', job_id):
            raise DirectVideoError('job_not_found')
        base = self.draft_root if job_id.startswith('ds_') else self.root
        path = base / project_id / job_id
        if not path.resolve().is_relative_to(base.resolve()):
            raise DirectVideoError('job_not_found')
        return path

    def read(self, project_id: str, job_id: str) -> DirectJob:
        with self.lock:
            try:
                root = self.path(project_id, job_id)
                job = json.loads((root / 'job.json').read_text())
            except FileNotFoundError as exc:
                raise DirectVideoError('job_not_found') from exc
            if self.upgrade_versions(root, job):
                self.save(root, job, touch_updated_at=False)
            return job

    def _checkpoint(self, root, job, *, call_id=None, charged=None):
        step = job['status']
        state = {'ready': 'done', 'failed': 'failed', 'done': 'done'}.get(step, 'running')
        receipt = dict(step=step, state=state, resumable=job['design']['status'] == 'done')
        if call_id is not None:
            receipt.update(callId=call_id, charged=charged)
        return start_job(root.parents[2], 'direct', job.get('_inputRevision', job['createdAt']),
                         job['jobId'], jobId=job['jobId'], stepReceipt=receipt, owner=job['projectId'])

    @staticmethod
    def _stopped(root):
        try:
            return show_job(root.parents[2], root.name)['state'] == 'stopped'
        except JobError as exc:
            if exc.code != 'job_missing':
                raise
            return False

    def save(self, root: Path, job: DirectJob, *, touch_updated_at=True) -> None:
        if self._stopped(root):
            job.update(status='failed', failureCode='process_interrupted')
            if job['output']['status'] in ('composing', 'ready'):
                job['output'].update(status='failed', composedAt=None)
        if touch_updated_at:
            job['updatedAt'] = now()
        dump(root / 'job.json', job)
        self._checkpoint(root, job)

    def track_change(self, project_id: str, job_id: str) -> JsonRecord | None:
        with self.lock:
            row = self._track_changes.get((project_id, job_id))
            return copy.deepcopy(row) if row is not None else None

    @staticmethod
    def _preserve_initial_narration(root: Path, job: DirectJob) -> None:
        if job['narration']['status'] != 'aligning':
            return
        job['narration']['status'] = 'invalid'
        if not job.get('_retiming'):
            wav_path = root / 'narration.wav'
            try:
                if wav_path.is_file() and wav_seconds(wav_path) > 0:
                    job['_awaitingInitialAlignment'] = True
            except (OSError, ValueError, wave.Error, EOFError):
                pass

    def recover(self) -> None:
        logger = logging.getLogger(__name__)
        for path in (*self.root.glob('*/*/job.json'), *self.draft_root.glob('*/*/job.json')):
            try:
                swap_ok = self._recover_music_swap(path.parent)
                job = json.loads(path.read_text())
                if not isinstance(job, dict):
                    raise ValueError('job.json is not an object')
                if not swap_ok:
                    job.update(status='failed', failureCode='process_interrupted')
                    job.pop('_workerPid', None)
                    self.save(path.parent, job, touch_updated_at=True)
                    continue
                owner = job.get('_workerPid')
                if process_alive(owner):
                    continue
                shots = job.get('shots') if isinstance(job.get('shots'), list) else []
                narration = job.get('narration') if isinstance(job.get('narration'), dict) else {}
                design = job.get('design') if isinstance(job.get('design'), dict) else {}
                output = job.get('output') if isinstance(job.get('output'), dict) else {}
                interrupted_work = job.get('status') in {'designing', 'writing', 'rendering', 'composing'} or narration.get('status') == 'aligning'
                if (interrupted_work
                        or any(isinstance(s, dict) and (s.get('look') or {}).get('status') == 'running' for s in shots)):
                    if owner is not None:
                        # Only reclaim renderer locks belonging to this job after
                        # its recorded worker process is proven to have exited.
                        locks = list(path.parent.glob('cache/*/.render.lock'))
                        locks += [path.parent / 'composition/.export.lock', path.parent / 'composition/render/.render.lock']
                        for lock in locks:
                            lock.unlink(missing_ok=True)
                    for shot in shots:
                        retiming = job.get('_retiming') or {}
                        if shot['status'] in {'written', 'rendering'} and shot.get('currentVersion'):
                            shot['_resumeWritten'] = shot['currentVersion']
                        if (shot['status'] in {'queued', 'writing', 'written', 'rendering'}
                                or shot['shotId'] in retiming.get('rewrite', []) + retiming.get('render', [])):
                            shot.update(status='interrupted', failureCode='process_interrupted')
                        if shot.get('look', {}).get('status') == 'running':
                            shot['look'].update(status='failed', failureCode='look_failed')
                        for version in shot.get('versions', []):
                            if (version.get('look') or {}).get('status') == 'running':
                                version['look'].update(status='failed', failureCode='look_failed')
                            if (version.get('verify') or {}).get('status') == 'running':
                                version['verify'].update(status='failed', failureCode='verify_failed')
                    if design.get('status') == 'writing':
                        design['status'] = 'failed'
                    self._preserve_initial_narration(path.parent, job)
                    if output.get('status') == 'composing':
                        output.update(status='failed', composedAt=None)
                    if interrupted_work:
                        job.update(status='failed', failureCode='process_interrupted')
                    job.pop('_workerPid', None)
                    self.save(path.parent, job, touch_updated_at=interrupted_work)
            except Exception as exc:
                logger.warning('direct_video.recover skipped unreadable job %s: %s', path, exc)
                continue

    @staticmethod
    def _rollback_music_swap(root: Path, journal_path: Path, *, ignore_pid: bool = False) -> bool:
        """Idempotently roll back one track-switch journal.

        Returns True only when every entry and job.json are safely restored and
        the journal + stage dir have been removed. On any failure, preserves the
        journal and backups and logs the offending file path.
        """
        logger = logging.getLogger(__name__)
        root_resolved = root.resolve()
        if not ignore_pid:
            fname_pid = _journal_owner_pid(journal_path)
            if fname_pid is not None and process_alive(fname_pid):
                return True
        try:
            journal = json.loads(journal_path.read_text(encoding='utf-8'))
        except (OSError, UnicodeError, ValueError) as exc:
            logger.error('Track-switch journal unreadable (%s): %s', journal_path, exc)
            return False
        if not isinstance(journal, dict):
            logger.error('Track-switch journal malformed (%s)', journal_path)
            return False
        if not ignore_pid:
            pid = _journal_owner_pid(journal_path, journal)
            if pid is not None and process_alive(pid):
                return True

        stage_name = journal.get('stageDir')
        job_backup_rel = journal.get('jobBackup')
        entries = journal.get('entries')
        if (
            not isinstance(stage_name, str)
            or not stage_name.startswith('.music-stage-')
            or not isinstance(job_backup_rel, str)
            or not isinstance(entries, list)
        ):
            logger.error('Track-switch journal missing required fields (%s)', journal_path)
            return False
        stage_path = (root / stage_name).resolve()
        job_backup = (root / job_backup_rel).resolve()
        if not stage_path.is_relative_to(root_resolved) or not job_backup.is_relative_to(root_resolved):
            logger.error('Track-switch journal path escapes job root (%s)', journal_path)
            return False

        for entry in reversed(entries):
            if not isinstance(entry, dict):
                logger.error('Track-switch journal entry invalid (%s): %r', journal_path, entry)
                return False
            target_rel = entry.get('target')
            backup_rel = entry.get('backup')
            existed = entry.get('existed')
            if not isinstance(target_rel, str) or not isinstance(backup_rel, str) or type(existed) is not bool:
                logger.error('Track-switch journal entry malformed (%s): %r', journal_path, entry)
                return False
            target = (root / target_rel).resolve()
            backup = (root / backup_rel).resolve()
            if not target.is_relative_to(root_resolved) or not backup.is_relative_to(root_resolved):
                logger.error('Track-switch journal entry escapes job root (%s): %s', journal_path, target_rel)
                return False
            try:
                if existed:
                    if backup.exists() or backup.is_symlink():
                        if target.exists() or target.is_symlink():
                            _remove_path(target)
                        target.parent.mkdir(parents=True, exist_ok=True)
                        os.rename(backup, target)
                    else:
                        orig_digest = entry.get('origDigest')
                        if (
                            not isinstance(orig_digest, str)
                            or not (target.exists() or target.is_symlink())
                            or _path_digest(target) != orig_digest
                        ):
                            logger.error(
                                'Track-switch rollback failed: backup missing for %s (journal %s)',
                                target_rel,
                                journal_path,
                            )
                            return False
                else:
                    if target.exists() or target.is_symlink():
                        _remove_path(target)
            except OSError as exc:
                logger.error('Track-switch rollback failed on %s (journal %s): %s', target_rel, journal_path, exc)
                return False

        job_path = root / 'job.json'
        if job_backup.is_file():
            tmp_job = root / f'.job-restore-{os.getpid()}-{uuid.uuid4().hex}.tmp'
            try:
                _copy_entry_bytes(job_backup, tmp_job)
                _swap_rename(tmp_job, job_path)
                _fsync_dir(root)
            except OSError as exc:
                tmp_job.unlink(missing_ok=True)
                logger.error('Track-switch rollback failed restoring job.json (journal %s): %s', journal_path, exc)
                return False
        else:
            job_orig_digest = journal.get('jobOrigDigest')
            job_matches = (
                isinstance(job_orig_digest, str)
                and job_path.is_file()
                and _path_digest(job_path) == job_orig_digest
            )
            if not job_matches:
                def _entry_matches_original(entry: JsonRecord) -> bool:
                    target = (root / entry['target']).resolve()
                    if entry['existed']:
                        orig_digest = entry.get('origDigest')
                        return (
                            isinstance(orig_digest, str)
                            and (target.exists() or target.is_symlink())
                            and _path_digest(target) == orig_digest
                        )
                    return not (target.exists() or target.is_symlink())

                entries_all_restored = (
                    bool(entries)
                    and job_path.is_file()
                    and isinstance(job_orig_digest, str)
                    and all(_entry_matches_original(entry) for entry in entries)
                )
                if not entries_all_restored:
                    logger.error('Track-switch rollback failed: job backup missing (%s, journal %s)', job_backup_rel, journal_path)
                    return False

        try:
            journal_path.unlink(missing_ok=True)
            _fsync_dir(root)
        except OSError as exc:
            logger.error('Track-switch rollback failed removing journal %s: %s', journal_path, exc)
            return False
        if stage_path.is_dir():
            shutil.rmtree(stage_path, ignore_errors=True)
        return True

    @classmethod
    def _recover_music_swap(cls, root: Path, *, allow_self_pid: bool = False) -> bool:
        """Roll back pending track-switch journals and remove orphaned stage dirs.

        In recover() (allow_self_pid=False), never touch journals owned by any live process.
        In _ensure_no_pending_music_swap() (allow_self_pid=True), this job is already proven
        inactive in-process, so self-owned journals from a failed rollback are rolled back,
        while journals owned by another live process raise DirectVideoError('job_busy').
        """
        ok = True
        self_pid = os.getpid()
        referenced_stages: set[str] = set()
        for journal_path in _music_swap_journals(root):
            raw_data = None
            try:
                raw_data = json.loads(journal_path.read_text(encoding='utf-8'))
                if isinstance(raw_data, dict) and isinstance(raw_data.get('stageDir'), str):
                    referenced_stages.add(raw_data['stageDir'])
            except (OSError, UnicodeError, ValueError):
                pass
            owner_pid = _journal_owner_pid(journal_path, raw_data if isinstance(raw_data, dict) else None)
            if allow_self_pid:
                if owner_pid is not None and owner_pid != self_pid and process_alive(owner_pid):
                    raise DirectVideoError('job_busy')
                if not cls._rollback_music_swap(root, journal_path, ignore_pid=True):
                    ok = False
            else:
                if not cls._rollback_music_swap(root, journal_path):
                    ok = False
        if ok:
            for stale in root.glob('.music-stage-*'):
                if not stale.is_dir() or stale.name in referenced_stages:
                    continue
                pid = _stage_owner_pid(stale)
                if pid is not None and process_alive(pid) and (not allow_self_pid or pid != self_pid):
                    continue
                shutil.rmtree(stale, ignore_errors=True)
        return ok

    def _ensure_no_pending_music_swap(self, root: Path, job: DirectJob) -> bool:
        had_journals = bool(_music_swap_journals(root))
        if not self._recover_music_swap(root, allow_self_pid=True):
            job.update(status='failed', failureCode='process_interrupted')
            self.save(root, job, touch_updated_at=True)
            raise DirectVideoError('process_interrupted', message='上次换歌没退干净，请先检查。')
        return had_journals

    def latest(self, project_id: str) -> DirectJob | None:
        if not SAFE_ID.fullmatch(project_id):
            raise DirectVideoError('job_not_found')
        with self.lock:
            paths = list((self.root / project_id).glob('dv_*/job.json'))
            jobs = [json.loads(p.read_text()) for p in paths]
            latest = max(jobs, key=lambda j: j['createdAt']) if jobs else None
            return self.read(project_id, latest['jobId']) if latest else None

    def start(self, project_id: str, job_id: str, action, *args, touch_updated_at=True) -> None:
        key = (project_id, job_id)
        with self.lock:
            job = self.read(project_id, job_id)
            if key in self.active or process_alive(job.get('_workerPid')):
                raise DirectVideoError('job_busy')
            job['_workerPid'] = os.getpid()
            self.save(self.path(project_id, job_id), job, touch_updated_at=touch_updated_at)
            self.active.add(key)
        def run():
            root = self.path(project_id, job_id)
            try:
                action(project_id, job_id, *args)
            except Exception as exc:
                with self.lock:
                    job = self.read(project_id, job_id)
                    job.update(status='failed', failureCode=failure_code(exc))
                    if job['design']['status'] == 'writing':
                        job['design']['status'] = 'failed'
                    self._preserve_initial_narration(root, job)
                    if job['output']['status'] == 'composing':
                        job['output'].update(status='failed', composedAt=None)
                    self.save(root, job, touch_updated_at=touch_updated_at)
            finally:
                with self.lock:
                    job = self.read(project_id, job_id)
                    job.pop('_workerPid', None)
                    self.save(root, job, touch_updated_at=touch_updated_at)
                    self.active.discard(key)
        threading.Thread(target=run, daemon=True, name='direct-video-job').start()

    def create(self, project_id: str, body: JsonRecord, *, background=True, draft=False, narration_path=None) -> DirectJob:
        rows = parse_shots(body)
        kind = body.get('kind', 'talk')
        promo = None
        if kind == 'promo':
            if not isinstance(project_id, str) or not SAFE_ID.fullmatch(project_id):
                raise DirectVideoError('job_not_found')
            if draft or narration_path is not None:
                raise DirectVideoError('script_invalid')
            from studio.music_analysis import BeatMapUnavailable, load_beat_map
            from direct_video import recipe_library
            try:
                beat = load_beat_map(body['promo']['trackId'])
            except BeatMapUnavailable as exc:
                raise DirectVideoError('beat_map_unavailable') from exc
            need = sum(1 if row['bars'] == 'auto' else row['bars'] for row in rows)
            left = max(0, len(beat['downbeats']) - body['promo']['startBar'])
            if need > left:
                raise DirectVideoError('track_too_short', needBars=need, leftBars=left)
            for row in rows:
                if row['recipeId'] is not None:
                    try:
                        entry = recipe_library.get(row['recipeId'])
                    except KeyError as exc:
                        raise DirectVideoError('recipe_not_found') from exc
                    row['recipe'] = {'id': entry['id'], 'name': entry['name'], 'chosenBy': 'user'}
                else:
                    row['recipe'] = None
            promo = copy.deepcopy(body['promo'])
            promo.update(trackTitle=beat['title'], bpm=beat['bpm'], endBar=None, seconds=None)
        base = self.resolve_style_base(body)
        if base is None and not body.get('style', '').strip():
            raise DirectVideoError('style_required')
        key = body.get('key')
        if key is not None and (not isinstance(key, str) or not key.strip()):
            raise DirectVideoError('script_invalid')
        token = stable_json_hash([project_id, key]) if key else uuid.uuid4().hex
        job_id = ('ds_' if draft else 'dv_') + token[:24]
        root = self.path(project_id, job_id)
        revision = body.get('inputRevision', stable_json_hash(body))
        from contextlib import nullcontext
        from studio.desk.jobs import _locked
        with self.lock, (_locked(root) if key else nullcontext()):
            if key and (root / 'job.json').is_file():
                return self._replay(project_id, job_id, revision)
            job = self._create_record(root, project_id, job_id, body, rows, promo, beat if promo else None,
                                      base, draft, narration_path, revision)
        if background:
            self.start(project_id, job_id, self.generate)
        return copy.deepcopy(job)

    def _create_record(self, root, project_id, job_id, body, rows, promo, beat, base, draft, narration_path, revision):
        kind = body.get('kind', 'talk')
        timestamp = now()
        job = {'jobId': job_id, 'projectId': project_id, 'model': MODEL, 'style': body.get('style', ''), '_projectTitle': body.get('_projectTitle', project_id),
               'status': 'designing', 'createdAt': timestamp, 'updatedAt': timestamp, 'failureCode': None,
               'design': {'status': 'pending', 'palette': None, 'typeScale': None, 'motionRules': None, 'banned': []},
               'shots': [{**row, 'mainAction': None, 'estimatedSeconds': round(len(row['dialogue']) / 5.1, 1),
                          'measuredSeconds': None, 'timingSource': 'estimate', 'status': 'queued', 'failureCode': None,
                          'attempts': 0, 'lastInstruction': None, 'writingStartedAt': None, 'writtenAt': None, 'renderedAt': None,
                          'codeChars': 0, 'posterRevision': 0, 'checks': {'errors': [], 'warnings': []},
                          'currentVersion': 0, 'versions': [], 'boxes': [], 'look': empty_look(), 'sample': False, 'fromDraft': False} for row in rows],
               'narration': {'status': 'none', 'durationSeconds': None},
               'output': {'status': 'none', 'composedAt': None, 'kind': 'silent', 'durationSeconds': None, 'frames': None, 'revision': 0,
                          'checks': {'playable': 'unknown', 'avOffsetSeconds': None, 'blackFrames': None}}}
        if kind == 'promo':
            job.update(kind=kind, promo=promo, width=1920, height=1080)
            for shot in job['shots']:
                shot['barSeconds'] = round(240 / beat['bpm'], 6)
                shot['estimatedSeconds'] = round(shot['bars'] * shot['barSeconds'], 1) if isinstance(shot['bars'], int) else round(2 * shot['barSeconds'], 1)
            job['output']['kind'] = 'music'
        job['_inputRevision'] = revision
        job['handoff'] = copy.deepcopy(body.get('handoff'))
        if narration_path is not None:
            with narration_path.open('rb') as stream:
                duration = self.copy_narration(root, stream, narration_path.stat().st_size, len(rows))
            job['narration'] = {'status': 'aligning', 'durationSeconds': duration}
        job['design']['source'] = None
        if draft:
            job.update(_isDraft=True, text=body['style'], startedAt=timestamp, revisions=[])
        if base is not None:
            self.bind_style_base(root, job, base, body)
        with self.lock:
            self.save(root, job)
        return job

    def _replay(self, project_id, job_id, revision):
        job = self.read(project_id, job_id)
        if job.get('_inputRevision') != revision:
            raise JobError('version_changed', 409)
        receipt = show_job(self.root.parent, job_id)
        if receipt['state'] != 'done' and receipt['charged'] is None:
            raise JobError('charge_unknown', 409)
        return job

    def call(self, system: str, user: JsonRecord, *, effort=None, image_paths=None):
        options = {'image_paths': image_paths} if image_paths else {}
        if effort is not None:
            options['reasoning_effort'] = effort
        text = self.model_call(provider='claude_cli', model=MODEL, system_prompt=system,
                               user_prompt=json.dumps(user, ensure_ascii=False), **options)
        try:
            return llm.parse_json_response(text, require=dict)
        except ValueError as exc:
            raise DirectVideoError('model_json_invalid') from exc

    def record(self, root: Path, phase: str, **details) -> None:
        """Keep measured private evidence separate from the public job contract."""
        with self.lock:
            path = root / 'metrics.json'
            events = json.loads(path.read_text()) if path.exists() else []
            events.append({'phase': phase, 'recordedAt': now(), **details})
            dump(path, events)

    def timed_call(self, root: Path, phase: str, system: str, user: JsonRecord, *, effort=None, image_paths=None, **details):
        if phase == 'write':
            details['effort'] = effort or 'default'
        started = time.perf_counter()
        status, code = 'passed', None
        probe = None
        call_started = False
        call_id = uuid.uuid4().hex
        try:
            if phase in {'write', 'choose_recipe'}:
                probe = self._channel_enter('claude_cli')
            with self.lock:
                current = self.read(root.parent.name, root.name)
                if self._checkpoint(root, current, call_id=call_id)['state'] == 'stopped':
                    raise DirectVideoError('process_interrupted')
            call_started = True
            result = self.call(system, user, image_paths=image_paths, effort=effort)
            with self.lock:
                settled = self._checkpoint(root, self.read(root.parent.name, root.name),
                                           call_id=call_id, charged=True)
                if settled['state'] == 'stopped':
                    raise DirectVideoError('process_interrupted')
            if probe is not None:
                self._channel_success('claude_cli', probe)
            return result
        except llm.LLMStartupError as exc:
            if call_started:
                with self.lock:
                    self._checkpoint(root, self.read(root.parent.name, root.name),
                                     call_id=call_id, charged=False)
            if not getattr(exc, '_circuit_blocked', False):
                self._channel_failure('claude_cli')
            else:
                exc._write_not_started = phase == 'write'
            status, code = 'failed', failure_code(exc)
            raise
        except Exception as exc:
            if isinstance(exc, DirectVideoError) and exc.code == 'model_json_invalid':
                with self.lock:
                    self._checkpoint(root, self.read(root.parent.name, root.name),
                                     call_id=call_id, charged=True)
            if probe is not None:
                # A timeout or bad response proves the executable started.
                self._channel_success('claude_cli', probe)
            status, code = 'failed', failure_code(exc)
            raise
        finally:
            self.record(root, phase, elapsedSeconds=round(time.perf_counter() - started, 3),
                        status=status, failureCode=code, callStarted=call_started, **details)

    def _channel_enter(self, channel):
        with self._circuit_lock:
            state = self._channels.get(channel)
            if state is None:
                return None
            if time.monotonic() >= state['until'] and not state['probe']:
                state['probe'] = True
                return state
            exc = llm.LLMStartupError('writing channel temporarily unavailable')
            exc._circuit_blocked = True
            raise exc

    def _channel_failure(self, channel):
        with self._circuit_lock:
            self._channels[channel] = {'until': time.monotonic() + self._circuit_cooldown, 'probe': False}

    def _channel_success(self, channel, probe):
        with self._circuit_lock:
            state = self._channels.get(channel)
            if state is probe and state['probe']:
                self._channels.pop(channel, None)

    def _channel_capacity(self, channel):
        with self._circuit_lock:
            state = self._channels.get(channel)
            if state is None:
                return self.workers
            return 0 if state['probe'] or time.monotonic() < state['until'] else 1

    def dispatch_shots(self, project_id, job_id, shot_ids, instruction=None):
        """Bound submissions and stop filling the queue on a startup failure."""
        root = self.path(project_id, job_id)
        remaining = deque(shot_ids)
        submitted = completed = blocked = 0
        started = time.perf_counter()
        job = self.read(project_id, job_id)
        requested = set(remaining)
        resumed = sum(s['shotId'] in requested and s['status'] in {'failed', 'interrupted'} for s in job['shots'])

        def run_shot(sid, queued):
            self._dispatch_record(root, 'dequeue', shotId=sid,
                                  queueSeconds=round(time.perf_counter() - queued, 6))
            return self.write_shot(project_id, job_id, sid, instruction, _batch=True)

        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            running = {}
            while remaining or running:
                if self._stopped(root):
                    remaining.clear()
                while remaining and len(running) < self._channel_capacity('claude_cli'):
                    sid = remaining.popleft()
                    queued = time.perf_counter()
                    future = pool.submit(run_shot, sid, queued)
                    running[future] = sid
                    submitted += 1
                    self._dispatch_record(root, 'submit', shotId=sid)
                if not running:
                    break
                done, _ = wait(running, return_when=FIRST_COMPLETED)
                for future in done:
                    sid = running.pop(future)
                    outcome = future.result()
                    completed += 1
                    blocked += int(outcome == 'blocked')
                    self._dispatch_record(root, 'complete', shotId=sid, outcome=outcome)
        if remaining:
            waiting = set(remaining)
            with self.lock:
                job = self.read(project_id, job_id)
                for shot in job['shots']:
                    if shot['shotId'] in waiting:
                        shot.update(status='failed', failureCode='claude_cli_unavailable')
                        shot['_dispatchBlocked'] = True
                        blocked += 1
                self.save(root, job)
        self._dispatch_record(root, 'batch', flush=True, submitted=submitted, completed=completed,
                              inFlight=len(running), blocked=blocked, resumed=resumed,
                              elapsedSeconds=round(time.perf_counter() - started, 3))

    def _dispatch_record(self, root, event, *, flush=False, **details):
        """Record queue diagnostics. Rows stay in memory until the batch ends: a synced
        write under the shared lock while shots are running delays the next one."""
        with self.lock:
            rows = self._dispatch_rows.setdefault(root, [])
            rows.append({'event': event, 'recordedAt': now(), **details})
            if flush:
                path = root / 'dispatch-metrics.json'
                dump(path, (json.loads(path.read_text()) if path.exists() else []) + rows)
                del self._dispatch_rows[root]

    def render(self, root: Path, shot: DirectShot) -> LayoutReport | None:
        started = time.perf_counter()
        status = 'passed'
        receipt = {}
        try:
            if 'barSeconds' in shot:
                shot['measuredSeconds'] = self.promo_seconds(root, shot)
            # Record the actual arguments at the render seam; dependency and
            # renderer identity are not proven here, so this is not a cache key.
            try:
                job_path = root / 'job.json'
                job = json.loads(job_path.read_text()) if job_path.exists() else {}
                code = (root / 'shots' / (shot['shotId'] + '.html')).read_bytes()
                seconds = shot['measuredSeconds'] or shot['estimatedSeconds']
                receipt = {'frames': max(1, round(seconds * FPS)), 'fps': FPS,
                           'width': job.get('width', 1080), 'height': job.get('height', 1920),
                           'seconds': seconds, 'timingSource': shot.get('timingSource'),
                           'htmlSha256': hashlib.sha256(code).hexdigest(),
                           'equivalence': 'unproven_recompute'}
            except (OSError, ValueError, KeyError, TypeError):
                receipt = {'equivalence': 'unproven_recompute'}
            return self.media.render(root, shot)
        except Exception:
            status = 'failed'
            raise
        finally:
            self.record(root, 'render', shotId=shot['shotId'], status=status,
                        elapsedSeconds=round(time.perf_counter() - started, 3), **receipt)

    @staticmethod
    def promo_seconds(root: Path, shot: DirectShot) -> float:
        """宣传片单镜渲染长度：定了小节就按小节；「自动」按镜头代码声明的 const D 补足整小节，没声明按 2 小节。
        合成时由 promo_plan 按同样规则重排，这里只管单镜预览和封面不被截短。"""
        bar = shot['barSeconds']
        if isinstance(shot.get('bars'), int):
            return round(shot['bars'] * bar, 3)
        from video_render.animation_duration import declared_duration
        try:
            declared = declared_duration((root / 'shots' / (shot['shotId'] + '.html')).read_text(encoding='utf-8'))
        except (OSError, UnicodeError, ValueError):
            declared = None
        bars = max(1, math.ceil(declared / bar - 1e-9)) if declared else 2
        return round(bars * bar, 3)

    def record_layout(self, root: Path, shot: DirectShot, result: LayoutReport | None) -> None:
        if result is None:
            return
        dump(root / 'checks' / 'layout' / (shot['shotId'] + '.json'), result)
        if result['status'] != 'measured':
            return
        checks = shot['checks']
        checks['warnings'] = [warning for warning in checks['warnings'] if warning['code'] != 'layout_bottom_gap'] + result['warnings']
        dump(root / 'checks' / (shot['shotId'] + '.json'), checks)

    def _manual_action(self, job_id):
        _begin(self.root.parent, job_id, manual=True)

    def resume(self, project_id, job_id):
        with self.lock:
            job = self.read(project_id, job_id)
            if (project_id, job_id) in self.active or process_alive(job.get('_workerPid')):
                raise DirectVideoError('job_busy')
            root = self.path(project_id, job_id)
            if self._ensure_no_pending_music_swap(root, job):
                job = self.read(project_id, job_id)
            _begin(self.root.parent, job_id)
            job.update(status='writing', failureCode=None)
            self.save(self.path(project_id, job_id), job)
            self.start(project_id, job_id, self.generate)

    def generate(self, project_id: str, job_id: str) -> None:
        root = self.path(project_id, job_id)
        if self._stopped(root):
            return
        if self.read(project_id, job_id).get('_retiming'):
            self._align(project_id, job_id)
            return
        with self.lock:
            job = self.read(project_id, job_id)
            design_ready = job['design']['status'] == 'done' and (root / 'design.json').exists()
            if not design_ready:
                job['design']['status'] = 'writing'
                self.save(root, job)
        if design_ready:
            design = json.loads((root / 'design.json').read_text())
        else:
            design = (copy.deepcopy(job['_baseDesign']) if job.get('_baseDesign') is not None and not job['style'].strip()
                      else self.make_design(root, job))
            dump(root / 'design.json', design)
        with self.lock:
            current = self.read(project_id, job_id)
            source = current['design'].get('source')
            current['design'] = {'status': 'done', **{k: v for k, v in design.items() if k != 'perShot'}, 'source': source}
            for index, shot in enumerate(current['shots']):
                rows = design.get('perShot', [])
                shot['mainAction'] = rows[index]['mainAction'] if index < len(rows) else shot.get('visual') or shot['dialogue']
            current['status'] = 'writing'
            self.save(root, current)
            job = current
        self.dispatch_shots(project_id, job_id,
                            [s['shotId'] for s in job['shots'] if not s.get('fromDraft') and s['status'] != 'rendered'])
        self.finish_shots(project_id, job_id)
        if self._stopped(root):
            return
        job = self.read(project_id, job_id)
        if job['status'] == 'ready' and job.pop('_awaitingInitialAlignment', False):
            job['narration']['status'] = 'aligning'
            self.save(root, job)
        if job['narration']['status'] == 'aligning':
            if job['status'] == 'ready':
                self._align(project_id, job_id)
            else:
                job['narration']['status'] = 'invalid'
                job['_awaitingInitialAlignment'] = True
                self.save(root, job)

    def finish_shots(self, project_id, job_id):
        with self.lock:
            job = self.read(project_id, job_id)
            failed = next((s for s in job['shots'] if s['status'] != 'rendered'), None)
            job.update(status='failed' if failed else 'ready', failureCode=failed['failureCode'] if failed else None)
            self.save(self.path(project_id, job_id), job)

    def _shot_system_prompt(self, shot: DirectShot, *, promo: bool) -> str:
        return (
            '只输出 JSON {"code": "完整 HTML"}。严格遵守以下镜头规则，不改口播。'
            'visual 是编导写的画面；subtitle 是画面上要出现的字；camera 是景别 · 运镜（照着做；颜色、字号以全片设计为准）。'
            '若提供 styleSampleCode，它是同一风格的一镜样例，内容不同，只照画法；颜色、字号以全片设计为准。'
            'form_profile.visual_grammar 指定该风格的画法，与默认禁用冲突时照它。\n'
            + self.library.rules(RULES)
            + (PROMO_RULES.replace('{bar}', f"{shot['barSeconds']:g}") if promo else '')
        )

    def _shot_prompt_context(
        self,
        root: Path,
        job: DirectJob,
        index: int,
        *,
        design: JsonRecord,
        duration: float,
        timing_source: str,
        instruction: str | None = None,
        promo_context: JsonRecord | None = None,
        retry_errors: list | None = None,
        previous_code_path: Path | None = None,
    ) -> tuple[JsonRecord, list[Path]]:
        shot = job['shots'][index]
        sid = shot['shotId']
        context = {
            'design': design,
            'dialogue': shot['dialogue'],
            'D': duration,
            'timingSource': timing_source,
            'shotId': sid,
            'shotNumber': index + 1,
            'totalShots': len(job['shots']),
            'previousDialogue': job['shots'][index - 1]['dialogue'] if index else None,
            'nextDialogue': job['shots'][index + 1]['dialogue'] if index + 1 < len(job['shots']) else None,
            'instruction': instruction,
            **self.style_shot_context(job, shot),
            **(promo_context or {}),
        }
        with self.lock:
            samples = self.library.closest(shot)
            sample_images = []
            for row in samples:
                image = root / 'sample-context' / sid / (uuid.uuid4().hex + '.jpg')
                atomic_bytes(image, self.library.poster(row['sampleId']).read_bytes())
                sample_images.append(image)
            if samples:
                context['samples'] = samples
        if shot.get('_revisionRequest'):
            context['request'] = shot['_revisionRequest']
            context['boxes'] = shot['boxes']
        if retry_errors is not None:
            context['errors'] = retry_errors
        code_path = previous_code_path if previous_code_path is not None else (root / 'shots' / (sid + '.html'))
        if (instruction or retry_errors is not None) and code_path.exists():
            context['previousCode'] = code_path.read_text()
        return context, sample_images

    def write_shot(self, project_id: str, job_id: str, sid: str, instruction: str | None = None, *, retry_errors: list | None = None, _batch=False) -> str:
        root = self.path(project_id, job_id)
        queued = time.perf_counter()
        with self.slots:
            self._dispatch_record(root, 'start', flush=not _batch, shotId=sid,
                                  queueSeconds=round(time.perf_counter() - queued, 6))
            with self.lock:
                job = self.read(project_id, job_id)
                index = next(i for i, s in enumerate(job['shots']) if s['shotId'] == sid)
                shot = job['shots'][index]
                resume_version = shot.get('_resumeWritten')
                version_code = self.version_dir(root, sid, resume_version) / 'code.html' if resume_version else None
                code_path = root / 'shots' / (sid + '.html')
                resume_written = (retry_errors is None and resume_version == shot.get('currentVersion')
                                  and version_code is not None and version_code.is_file() and code_path.is_file()
                                  and not shot['checks']['errors']
                                  and version_code.read_bytes() == code_path.read_bytes())
                if resume_written:
                    shot.update(status='rendering', failureCode=None)
                    job['status'] = 'rendering'
                    self.save(root, job)
                else:
                    shot.pop('_resumeWritten', None)
                    shot.update(status='writing', failureCode=None, lastInstruction=instruction, writingStartedAt=now())
                    job['status'] = 'writing'
                    self.save(root, job)
            checks = copy.deepcopy(shot['checks']) if resume_written else {'errors': [], 'warnings': []}
            phase = 'writing'
            try:
                if resume_written:
                    phase = 'rendering'
                    layout = self.render(root, shot)
                    with self.lock:
                        current = self.read(project_id, job_id)
                        target = current['shots'][index]
                        self.record_layout(root, target, layout)
                        revision = max([target['posterRevision'], *[v['posterRevision'] for v in target['versions']]]) + 1
                        target.update(status='rendered', renderedAt=now(), posterRevision=revision, fromDraft=False)
                        target.pop('_resumeWritten', None)
                        target.pop('_dispatchBlocked', None)
                        target['boxes'] = read_json(root / 'boxes' / (sid + '.json'), [])
                        target['look'] = empty_look()
                        shutil.copyfile(root / 'posters' / (sid + '.jpg'), self.version_dir(root, sid, target['currentVersion']) / 'poster.jpg')
                        self.save_version(root, target)
                        self.retain_clip(root, target)
                        retiming = current.get('_retiming')
                        if retiming and sid in retiming['rewrite']:
                            retiming['rewrite'].remove(sid)
                        self.save(root, current)
                    if not current.get('_isDraft'):
                        self.review_shot(project_id, job_id, sid, False)
                    return 'completed'
                design = json.loads((root / 'design.json').read_text())
                promo_context = {}
                promo = job.get('kind') == 'promo'
                if promo:
                    from direct_video import recipe_library
                    recipe = shot.get('recipe')
                    if recipe is None:
                        catalog = [{k: entry[k] for k in ('id', 'name', 'category', 'summary', 'use', 'seconds')}
                                   for entry in recipe_library.load_index()]
                        by_id = {entry['id']: entry for entry in catalog}
                        selection = {'recipes': catalog, 'brief': job['promo']['brief'],
                                     'visual': shot['visual'], 'text': shot.get('text')}
                        for attempt in range(2):
                            choice = self.timed_call(root, 'choose_recipe', '从目录选一张配方，只输出 JSON {"recipeId": "目录中的 id"}。', selection, shotId=sid, attempt=attempt + 1)
                            entry = by_id.get(choice.get('recipeId')) if isinstance(choice.get('recipeId'), str) else None
                            if entry:
                                break
                            selection['error'] = 'recipe_not_found'
                        else:
                            raise DirectVideoError('recipe_not_found')
                        recipe = {'id': entry['id'], 'name': entry['name'], 'chosenBy': 'opus'}
                        with self.lock:
                            current = self.read(project_id, job_id)
                            current['shots'][index]['recipe'] = recipe
                            self.save(root, current)
                    entry = recipe_library.get(recipe['id'])
                    card = (recipe_library.ROOT / entry['path']).resolve()
                    if not card.is_relative_to(recipe_library.ROOT.resolve()):
                        raise DirectVideoError('recipe_not_found')
                    promo_context = {'recipeCard': card.read_text(encoding='utf-8'), 'brief': job['promo']['brief'],
                                     'visual': shot['visual'], 'text': shot.get('text')}
                duration = shot['measuredSeconds'] or shot['estimatedSeconds']
                context, sample_images = self._shot_prompt_context(
                    root, job, index, design=design, duration=duration, timing_source=shot['timingSource'],
                    instruction=instruction, promo_context=promo_context, retry_errors=retry_errors,
                )
                for attempt in range(2):
                    with self.lock:
                        current = self.read(project_id, job_id)
                        current['shots'][index]['attempts'] += 1
                        current['shots'][index]['writingStartedAt'] = now()
                        self.save(root, current)
                    value = {}
                    try:
                        kind = 'retry' if retry_errors is not None else 'requested' if instruction else 'initial'
                        value = self.timed_call(root, 'write', self._shot_system_prompt(shot, promo=promo), context,
                                                image_paths=sample_images,
                                                shotId=sid, attempt=attempt + 1, instructionKind=kind,
                                                effort=FIRST_WRITE_EFFORT if kind == 'initial' and attempt == 0 else None)
                        if isinstance(value.get('code'), str):
                            atomic_bytes(root / 'checks' / 'code-attempts' / f'{sid}-{uuid.uuid4().hex}.html', value['code'].encode())
                        code = validate_code(value)
                        if promo:
                            # 「自动」小节：渲染时按 D 补足整小节，这里不按估算长度判截短。
                            lint_seconds = duration if isinstance(shot.get('bars'), int) else (declared_seconds(code) or duration)
                            checks = lint(code, shot['dialogue'], lint_seconds, canvas=(job['width'], job['height']))
                        else:
                            checks = lint(code, shot['dialogue'], duration)
                    except DirectVideoError:
                        checks = {'errors': [{'code': 'code_invalid', 'message': '请输出完整 HTML、逐帧入口和页眉标记，且少于十万字。'}], 'warnings': []}
                    dump(root / 'checks' / (sid + '.json'), checks)
                    self.record(root, 'lint', shotId=sid, attempt=attempt + 1, checks=checks)
                    if not checks['errors']:
                        break
                    if attempt:
                        raise DirectVideoError('lint_failed_after_retry')
                    context['errors'] = checks['errors']
                    context['previousCode'] = value.get('code')
                atomic_bytes(root / 'shots' / (sid + '.html'), code.encode())
                with self.lock:
                    current = self.read(project_id, job_id)
                    current['shots'][index].update(status='written', writtenAt=now(), codeChars=len(code), checks=checks)
                    target = current['shots'][index]
                    target.update(boxes=[], look=empty_look())
                    request = target.pop('_revisionRequest', None)
                    self.snapshot_version(root, target, request, include_poster=False)
                    self.save(root, current)
                    current['shots'][index]['status'] = 'rendering'
                    current['status'] = 'rendering'
                    self.save(root, current)
                phase = 'rendering'
                layout = self.render(root, current['shots'][index])
                with self.lock:
                    current = self.read(project_id, job_id)
                    target = current['shots'][index]
                    self.record_layout(root, target, layout)
                    revision = max([target['posterRevision'], *[v['posterRevision'] for v in target['versions']]]) + 1
                    target.update(status='rendered', renderedAt=now(), posterRevision=revision, fromDraft=False)
                    target.pop('_resumeWritten', None)
                    target.pop('_dispatchBlocked', None)
                    target['boxes'] = read_json(root / 'boxes' / (sid + '.json'), [])
                    target['look'] = empty_look()
                    shutil.copyfile(root / 'posters' / (sid + '.jpg'),
                                    self.version_dir(root, sid, target['currentVersion']) / 'poster.jpg')
                    self.save_version(root, target)
                    self.retain_clip(root, target)
                    retiming = current.get('_retiming')
                    if retiming and sid in retiming['rewrite']:
                        retiming['rewrite'].remove(sid)
                    self.save(root, current)
                if not current.get('_isDraft'):
                    self.review_shot(project_id, job_id, sid, bool(request))
                return 'completed'
            except Exception as exc:
                with self.lock:
                    current = self.read(project_id, job_id)
                    if getattr(exc, '_write_not_started', False):
                        current['shots'][index]['attempts'] -= 1
                    current['shots'][index].update(status='failed', failureCode=failure_code(exc, 'render_failed' if phase == 'rendering' else 'generation_failed'), checks=checks)
                    if _batch and isinstance(exc, llm.LLMStartupError):
                        current['shots'][index]['_dispatchBlocked'] = True
                    if phase == 'rendering':
                        current['shots'][index]['_resumeWritten'] = current['shots'][index]['currentVersion']
                        self.save_version(root, current['shots'][index])
                    self.save(root, current)
                return 'blocked' if getattr(exc, '_circuit_blocked', False) else 'failed'

    def rewrite(self, project_id: str, job_id: str, sid: str, instruction: str | None = None, *, recipe_id=None) -> DirectJob:
        if recipe_id is None and isinstance(instruction, str) and instruction.strip() and len(instruction) <= 200:
            return self.revise(project_id, job_id, sid, [{'text': instruction, 'own': True}])
        with self.lock:
            job = self.read(project_id, job_id)
            target = next((s for s in job['shots'] if s['shotId'] == sid), None)
            if target is None:
                raise DirectVideoError('shot_not_found')
            if instruction is not None and (not isinstance(instruction, str) or len(instruction) > 200):
                raise DirectVideoError('instruction_invalid')
            if recipe_id is not None:
                from direct_video import recipe_library
                if job.get('kind') != 'promo' or not isinstance(recipe_id, str):
                    raise DirectVideoError('recipe_not_found')
                try:
                    entry = recipe_library.get(recipe_id)
                except KeyError as exc:
                    raise DirectVideoError('recipe_not_found') from exc
                target['recipe'] = {'id': entry['id'], 'name': entry['name'], 'chosenBy': 'user'}
                target['recipeId'] = entry['id']
            opinion = instruction.strip() if instruction is not None else ''
            retrying = target['status'] in {'interrupted', 'failed'}
            if not opinion and not retrying and recipe_id is None:
                raise DirectVideoError('instruction_invalid')
            retry_errors = copy.deepcopy(target['checks']['errors']) if retrying else None
            effective = opinion or target.get('lastInstruction')
            if effective:
                target['_revisionRequest'] = {'lines': [{'text': effective, 'own': True}]}
            if job['design']['status'] != 'done':
                raise DirectVideoError('design_not_ready')
            if (project_id, job_id) in self.active or process_alive(job.get('_workerPid')) or job['output']['status'] == 'composing':
                raise DirectVideoError('job_busy')
            self._manual_action(job_id)
            job['status'] = 'writing'
            target.update(status='writing', lastInstruction=effective, writingStartedAt=now())
            self.invalidate_output(self.path(project_id, job_id), job)
            self.start(project_id, job_id, self._rewrite, sid, effective, retry_errors)
            return job

    def invalidate_output(self, root, job, *, preserve_composed_at=False):
        if not preserve_composed_at:
            job['output']['composedAt'] = None
        job['output'].update(status='none', durationSeconds=None, frames=None,
                             checks={'playable': 'unknown', 'avOffsetSeconds': None, 'blackFrames': None})
        self.save(root, job)

    def _rewrite(self, project_id, job_id, sid, instruction, retry_errors=None):
        job = self.read(project_id, job_id)
        if job.get('_retiming') and sid in job['_retiming']['render']:
            self._align(project_id, job_id)
            return
        self.write_shot(project_id, job_id, sid, instruction, retry_errors=retry_errors)
        job = self.read(project_id, job_id)
        if job.get('_retiming'):
            if next(s for s in job['shots'] if s['shotId'] == sid)['status'] == 'rendered':
                self._align(project_id, job_id)
            else:
                self.finish_shots(project_id, job_id)
            return
        if next(s for s in job['shots'] if s['shotId'] == sid)['status'] == 'rendered':
            pending = [s['shotId'] for s in job['shots'] if s.get('_dispatchBlocked') and s['failureCode'] == 'claude_cli_unavailable']
            if pending:
                self.dispatch_shots(project_id, job_id, pending)
        self.finish_shots(project_id, job_id)
        with self.lock:
            job = self.read(project_id, job_id)
            align = job['status'] == 'ready' and (
                job.pop('_awaitingInitialAlignment', False) or job['narration']['status'] == 'aligning'
            )
            if align:
                job['narration']['status'] = 'aligning'
                self.save(self.path(project_id, job_id), job)
        if align:
            self._align(project_id, job_id)

    @staticmethod
    def copy_narration(root, stream, length, shot_count):
        if type(length) is not int or not 0 < length <= 100 * 1024 * 1024:
            raise DirectVideoError('narration_invalid')
        root.mkdir(parents=True, exist_ok=True)
        pending = root / f'.narration.{uuid.uuid4().hex}.pending.wav'
        try:
            with atomic_write_stream(pending, binary=True) as handle:
                remaining = length
                while remaining:
                    block = stream.read(min(remaining, 256 * 1024))
                    if not block:
                        raise DirectVideoError('narration_invalid')
                    handle.write(block)
                    remaining -= len(block)
            duration = wav_seconds(pending)
            if round(duration * FPS) < shot_count:
                raise DirectVideoError('narration_invalid')
            os.replace(pending, root / 'narration.wav')
            return duration
        except (OSError, ValueError, wave.Error, EOFError) as exc:
            raise DirectVideoError('narration_invalid') from exc
        finally:
            pending.unlink(missing_ok=True)

    def narration(self, project_id, job_id, stream, length: int) -> DirectJob:
        if type(length) is not int or not 0 < length <= 100 * 1024 * 1024:
            raise DirectVideoError('narration_invalid')
        with self.lock:
            job = self.read(project_id, job_id)
            root = self.path(project_id, job_id)
            busy = (project_id, job_id) in self.active or process_alive(job.get('_workerPid'))
            writing_shots = job['status'] in {'designing', 'writing', 'rendering'} and job['output']['status'] != 'composing' and not job.get('_retiming')
            if busy and not writing_shots:
                raise DirectVideoError('job_busy')
            if not busy and (job['design']['status'] != 'done' or not all(s['status'] == 'rendered' for s in job['shots'])):
                raise DirectVideoError('shots_not_ready')
            try:
                duration = self.copy_narration(root, stream, length, len(job['shots']))
            except DirectVideoError:
                if not busy and job.get('narration', {}).get('status') != 'ready':
                    job['narration']['status'] = 'invalid'
                    self.save(root, job)
                raise
            job['narration'] = {'status': 'aligning', 'durationSeconds': duration}
            if busy:
                job.pop('_awaitingInitialAlignment', None)
                self.save(root, job)
                return job
            self.invalidate_output(root, job, preserve_composed_at=True)
            self.start(project_id, job_id, self._align)
            return job

    def _compute_track_plan(
        self,
        root: Path,
        job: DirectJob,
        track_id: str,
        start_bar: int | None,
        expected_updated_at: str,
        *,
        expected_digest: str | None = None,
        ignore_active: bool = False,
    ) -> JsonRecord:
        if expected_digest is None and expected_updated_at != job['updatedAt']:
            raise DirectVideoError('context_changed')
        if (not ignore_active and (job['projectId'], job['jobId']) in self.active) or process_alive(job.get('_workerPid')) or job['output']['status'] == 'composing':
            raise DirectVideoError('job_busy')
        if job.get('kind') != 'promo':
            raise DirectVideoError('not_promo')
        effective_start = job['promo']['startBar'] if start_bar is None else start_bar
        if type(effective_start) is not int or effective_start < 1:
            raise DirectVideoError('script_invalid')
        from studio.music_analysis import BeatMapUnavailable, load_beat_map
        try:
            beat = load_beat_map(track_id)
        except BeatMapUnavailable as exc:
            if exc.code == 'unknown_track':
                raise DirectVideoError('track_missing') from exc
            raise DirectVideoError('beat_map_unavailable') from exc
        need = sum(1 if row['bars'] == 'auto' else row['bars'] for row in job['shots'])
        left = max(0, len(beat['downbeats']) - effective_start)
        if need > left:
            raise DirectVideoError('track_too_short', needBars=need, leftBars=left)
        new_bar_seconds = round(240 / beat['bpm'], 6)
        rewrite: list[str] = []
        rewrite_details: list[dict] = []
        render: list[str] = []
        planned_shots: list[dict] = []
        for shot in job['shots']:
            sid = shot['shotId']
            old_seconds = shot.get('measuredSeconds') or self.promo_seconds(root, shot)
            old_frames = max(1, round(old_seconds * FPS))
            new_shot = {**shot, 'barSeconds': new_bar_seconds}
            new_seconds = self.promo_seconds(root, new_shot)
            new_frames = max(1, round(new_seconds * FPS))
            code_path = root / 'shots' / f'{sid}.html'
            if code_path.is_symlink():
                raise DirectVideoError('shot_unreadable')
            code_sha: str | None = None
            if code_path.exists():
                if not code_path.is_file():
                    raise DirectVideoError('shot_unreadable')
                try:
                    code_sha = cached_file_sha256(code_path)
                    code_text = code_path.read_text(encoding='utf-8')
                except (OSError, UnicodeError) as exc:
                    raise DirectVideoError('shot_unreadable') from exc
                declared = declared_seconds(code_text)
            else:
                declared = None
            limit = declared if declared is not None else shot['estimatedSeconds']
            if new_seconds + 1e-6 < limit:
                rewrite.append(sid)
                rewrite_details.append({
                    'shotId': sid,
                    'codeSha256': code_sha,
                    'visual': shot.get('visual'),
                    'text': shot.get('text'),
                    'dialogue': shot.get('dialogue'),
                    'subtitle': shot.get('subtitle'),
                    'camera': shot.get('camera'),
                    'bars': shot.get('bars'),
                    'estimatedSeconds': shot.get('estimatedSeconds'),
                    'recipe': shot.get('recipe'),
                })
            elif new_frames != old_frames:
                render.append(sid)
            planned_shots.append({
                'shotId': sid,
                'oldFrames': old_frames,
                'newFrames': new_frames,
                'newSeconds': new_seconds,
            })
        mode = 'remix' if not rewrite and not render else 'retime'
        digest = stable_json_hash([
            'direct.music',
            job['jobId'],
            track_id,
            effective_start,
            new_bar_seconds,
            rewrite_details,
            render,
            [(s['shotId'], s['newFrames']) for s in planned_shots],
        ])
        if expected_digest is not None and digest != expected_digest:
            raise DirectVideoError('context_changed')
        return {
            'beat': beat,
            'trackId': track_id,
            'startBar': effective_start,
            'barSeconds': new_bar_seconds,
            'mode': mode,
            'rewrite': rewrite,
            'render': render,
            'shots': planned_shots,
            'digest': digest,
        }

    def plan_track_change(
        self,
        project_id: str,
        job_id: str,
        track_id: str,
        start_bar: int | None,
        expected_updated_at: str,
        *,
        expected_digest: str | None = None,
    ) -> JsonRecord:
        with self.lock:
            job = self.read(project_id, job_id)
            root = self.path(project_id, job_id)
            for jpath in _music_swap_journals(root):
                pid = _journal_owner_pid(jpath)
                if pid is not None and pid != os.getpid() and process_alive(pid):
                    raise DirectVideoError('job_busy')
                raise DirectVideoError('process_interrupted', message='上次换歌没退干净，请先检查。')
            plan = self._compute_track_plan(
                root, job, track_id, start_bar, expected_updated_at, expected_digest=expected_digest,
            )
            return {k: v for k, v in plan.items() if k != 'beat'}

    def _rewrite_staged_shot(self, root: Path, stage: Path, job: DirectJob, index: int, new_seconds: float) -> tuple[str, JsonRecord]:
        from direct_video import recipe_library
        shot = job['shots'][index]
        sid = shot['shotId']
        instruction = '配乐变短，放不下原动画，请按新的实测 D 重排，保持结尾完整。'
        with self.slots:
            design = json.loads((root / 'design.json').read_text(encoding='utf-8'))
            recipe = shot.get('recipe')
            if recipe is None:
                raise DirectVideoError('recipe_not_found')
            entry = recipe_library.get(recipe['id'])
            card = (recipe_library.ROOT / entry['path']).resolve()
            if not card.is_relative_to(recipe_library.ROOT.resolve()):
                raise DirectVideoError('recipe_not_found')
            promo_context = {
                'recipeCard': card.read_text(encoding='utf-8'),
                'brief': job['promo']['brief'],
                'visual': shot['visual'],
                'text': shot.get('text'),
            }
            context, sample_images = self._shot_prompt_context(
                root, job, index, design=design, duration=new_seconds, timing_source='music',
                instruction=instruction, promo_context=promo_context,
                previous_code_path=root / 'shots' / f'{sid}.html',
            )
            system = self._shot_system_prompt(shot, promo=True)
            checks = {'errors': [], 'warnings': []}
            for attempt in range(2):
                value = {}
                try:
                    value = self.timed_call(
                        root, 'write', system, context,
                        image_paths=sample_images,
                        shotId=sid, attempt=attempt + 1, instructionKind='requested',
                    )
                    if isinstance(value.get('code'), str):
                        atomic_bytes(stage / 'checks' / 'code-attempts' / f'{sid}-{uuid.uuid4().hex}.html', value['code'].encode('utf-8'))
                    code = validate_code(value)
                    lint_seconds = new_seconds if isinstance(shot.get('bars'), int) else (declared_seconds(code) or new_seconds)
                    checks = lint(code, shot['dialogue'], lint_seconds, canvas=(job['width'], job['height']))
                except DirectVideoError:
                    checks = {'errors': [{'code': 'code_invalid', 'message': '请输出完整 HTML、逐帧入口和页眉标记，且少于十万字。'}], 'warnings': []}
                dump(stage / 'checks' / f'{sid}.json', checks)
                self.record(root, 'lint', shotId=sid, attempt=attempt + 1, checks=checks)
                if not checks['errors']:
                    atomic_bytes(stage / 'shots' / f'{sid}.html', code.encode('utf-8'))
                    return code, checks
                if attempt:
                    raise DirectVideoError('lint_failed_after_retry')
                context['errors'] = checks['errors']
                context['previousCode'] = value.get('code')
            raise DirectVideoError('generation_failed')

    def _collect_swap_entries(self, root: Path, stage: Path, *, rewrite_set: set[str], render_set: set[str], new_versions: dict[str, int]) -> list[JsonRecord]:
        """Build ordered list of all derived paths to swap for changed shots."""
        rels: list[str] = []
        for sid in sorted(rewrite_set | render_set):
            if sid in rewrite_set:
                rels.append(f'shots/{sid}.html')
            rels.extend([
                f'posters/{sid}.jpg',
                f'boxes/{sid}.json',
                f'review-frames/{sid}',
                f'clips/{sid}.mp4',
                f'cache/{sid}',
                f'manifests/{sid}.json',
                f'checks/{sid}.json',
                f'checks/layout/{sid}.json',
            ])
            ver = new_versions.get(sid)
            if ver is not None:
                rels.append(f'versions/{sid}/{ver}')
        entries: list[dict] = []
        for idx, rel in enumerate(rels):
            target = root / rel
            staged = stage / rel
            existed = target.exists() or target.is_symlink()
            has_staged = staged.exists() or staged.is_symlink()
            if not existed and not has_staged:
                continue
            backup_name = f'{idx}__{rel.replace("/", "__")}'
            entry: dict = {
                'target': rel,
                'backup': f'{stage.name}/backup/{backup_name}',
                'existed': existed,
                'kind': 'dir' if (target.is_dir() and not target.is_symlink()) or (staged.is_dir() and not staged.is_symlink()) else 'file',
            }
            if existed:
                entry['origDigest'] = _path_digest(target)
            if has_staged:
                entry['staged'] = f'{stage.name}/{rel}'
            entries.append(entry)
        return entries

    def change_track(self, project_id: str, job_id: str, track_id: str, start_bar: int | None,
                     expected_updated_at: str, *, allow_rewrite: bool = False,
                     should_stop=None, on_progress=None, expected_digest: str | None = None) -> tuple[DirectJob, str]:
        with self.lock:
            job = self.read(project_id, job_id)
            root = self.path(project_id, job_id)
            if (project_id, job_id) in self.active or process_alive(job.get('_workerPid')):
                raise DirectVideoError('job_busy')
            if self._ensure_no_pending_music_swap(root, job):
                job = self.read(project_id, job_id)
            plan = self._compute_track_plan(
                root, job, track_id, start_bar, expected_updated_at, expected_digest=expected_digest,
            )
            if plan['rewrite'] and not allow_rewrite:
                count = len(plan['rewrite'])
                raise DirectVideoError(
                    'rewrite_approval_required',
                    count=count,
                    shots=list(plan['rewrite']),
                    billing='quota',
                    message=f'重写 {count} 镜，用你的 Claude 额度，不另外扣钱',
                )
            key = (project_id, job_id)
            base_snapshot = copy.deepcopy(job)
            beat = plan['beat']
            total = len(plan['rewrite']) + len(plan['render'])
            self.active.add(key)
            self._track_changes[key] = {'trackId': track_id, 'title': beat['title'], 'done': 0, 'total': total}

        token = uuid.uuid4().hex
        pid = os.getpid()
        stage = root / f'.music-stage-{pid}-{token}'
        journal_path = root / f'.music-swap-{pid}-{token}.json'
        committed = False
        try:
            mode = plan['mode']
            new_bar_seconds = plan['barSeconds']
            new_job = copy.deepcopy(base_snapshot)
            new_job['promo'].update(
                trackId=track_id,
                trackTitle=beat['title'],
                bpm=beat['bpm'],
                startBar=plan['startBar'],
                endBar=None,
                seconds=None,
            )
            planned_by_id = {row['shotId']: row for row in plan['shots']}
            rewrite_set = set(plan['rewrite'])
            render_set = set(plan['render'])
            new_versions: dict[str, int] = {}
            done = 0

            def stopped() -> bool:
                return bool(callable(should_stop) and should_stop())

            def report(step: str) -> None:
                with self.lock:
                    row = self._track_changes.get(key)
                    if row is not None:
                        row['done'] = done
                if callable(on_progress):
                    on_progress(step=step, done=done, total=total)

            if mode == 'retime':
                (stage / 'shots').mkdir(parents=True, exist_ok=True)
                (stage / 'backup').mkdir(parents=True, exist_ok=True)
                for src in (root / 'shots').glob('*.html'):
                    shutil.copyfile(src, stage / 'shots' / src.name)
                dump(stage / 'job.json', new_job)
                if (root / 'design.json').is_file():
                    shutil.copyfile(root / 'design.json', stage / 'design.json')

                for index, shot in enumerate(new_job['shots']):
                    sid = shot['shotId']
                    row = planned_by_id[sid]
                    shot['barSeconds'] = new_bar_seconds
                    if sid in rewrite_set:
                        if stopped():
                            return copy.deepcopy(base_snapshot), 'stopped'
                        report(f'正在重写第 {index + 1} 镜')
                        instruction = '配乐变短，放不下原动画，请按新的实测 D 重排，保持结尾完整。'
                        code, checks = self._rewrite_staged_shot(root, stage, new_job, index, row['newSeconds'])
                        shot.update(
                            codeChars=len(code),
                            checks=checks,
                            status='written',
                            writtenAt=now(),
                            lastInstruction=instruction,
                            measuredSeconds=row['newSeconds'],
                            timingSource='music',
                            boxes=[],
                            look=empty_look(),
                        )
                        shot['attempts'] += 1
                        self.snapshot_version(stage, shot, {'lines': [{'text': instruction, 'own': True}]}, include_poster=False)
                        shot['status'] = 'rendering'
                        layout = self.render(stage, shot)
                        self.record_layout(stage, shot, layout)
                        revision = max([shot['posterRevision'], *[v['posterRevision'] for v in shot['versions']]]) + 1
                        shot.update(
                            status='rendered',
                            renderedAt=now(),
                            posterRevision=revision,
                            fromDraft=False,
                            boxes=read_json(stage / 'boxes' / (sid + '.json'), []),
                            look=empty_look(),
                        )
                        poster_file = stage / 'posters' / (sid + '.jpg')
                        if poster_file.is_file():
                            shutil.copyfile(poster_file, self.version_dir(stage, sid, shot['currentVersion']) / 'poster.jpg')
                        self.save_version(stage, shot)
                        self.retain_clip(stage, shot)
                        new_versions[sid] = shot['currentVersion']
                        done += 1
                        with self.lock:
                            if key in self._track_changes:
                                self._track_changes[key]['done'] = done
                    elif sid in render_set:
                        if stopped():
                            return copy.deepcopy(base_snapshot), 'stopped'
                        report(f'正在重画第 {index + 1} 镜')
                        shot.update(measuredSeconds=row['newSeconds'], timingSource='music')
                        layout = self.render(stage, shot)
                        self.record_layout(stage, shot, layout)
                        shot.update(
                            status='rendered',
                            renderedAt=now(),
                            posterRevision=shot['posterRevision'] + 1,
                            boxes=read_json(stage / 'boxes' / (sid + '.json'), []),
                            look=empty_look(),
                        )
                        self.snapshot_version(stage, shot, None)
                        self.retain_clip(stage, shot)
                        new_versions[sid] = shot['currentVersion']
                        done += 1
                        with self.lock:
                            if key in self._track_changes:
                                self._track_changes[key]['done'] = done
            else:
                for shot in new_job['shots']:
                    shot['barSeconds'] = new_bar_seconds

            if stopped():
                return copy.deepcopy(base_snapshot), 'stopped'

            # Mark output stale without deleting the old output.mp4 on disk.
            new_job['output'].update(
                status='none', composedAt=None, durationSeconds=None, frames=None,
                checks={'playable': 'unknown', 'avOffsetSeconds': None, 'blackFrames': None},
            )
            new_job['status'] = 'ready'
            new_job['failureCode'] = None
            new_job['updatedAt'] = now()

            with self.lock:
                latest = self.read(project_id, job_id)
                latest_plan = self._compute_track_plan(
                    root, latest, track_id, start_bar, expected_updated_at,
                    expected_digest=plan['digest'], ignore_active=True,
                )
                if latest_plan['digest'] != plan['digest']:
                    raise DirectVideoError('context_changed')
                if stopped():
                    return copy.deepcopy(base_snapshot), 'stopped'

                (stage / 'backup').mkdir(parents=True, exist_ok=True)
                job_orig_digest = _path_digest(root / 'job.json')
                _copy_entry_bytes(root / 'job.json', stage / 'backup' / 'job.json')
                entries = self._collect_swap_entries(
                    root, stage, rewrite_set=rewrite_set, render_set=render_set, new_versions=new_versions
                )
                journal = {
                    'pid': pid,
                    'stageDir': stage.name,
                    'backupDir': f'{stage.name}/backup',
                    'jobBackup': f'{stage.name}/backup/job.json',
                    'jobOrigDigest': job_orig_digest,
                    'entries': entries,
                }
                dump(journal_path, journal)
                _fsync_dir(root)
                try:
                    for entry in entries:
                        target = root / entry['target']
                        backup = root / entry['backup']
                        if entry['existed']:
                            backup.parent.mkdir(parents=True, exist_ok=True)
                            _swap_rename(target, backup)
                        staged_rel = entry.get('staged')
                        if staged_rel:
                            staged = root / staged_rel
                            target.parent.mkdir(parents=True, exist_ok=True)
                            _swap_rename(staged, target)
                    new_job_stage = stage / 'new-job.json'
                    dump(new_job_stage, new_job)
                    _swap_rename(new_job_stage, root / 'job.json')
                    _fsync_dir(root)
                    # Commit point: deleting the journal finalizes the switch.
                    journal_path.unlink(missing_ok=True)
                    _fsync_dir(root)
                    committed = True
                except BaseException as swap_exc:
                    if not committed and journal_path.exists():
                        if not self._rollback_music_swap(root, journal_path, ignore_pid=True):
                            failed_job = copy.deepcopy(base_snapshot)
                            failed_job.update(status='failed', failureCode='process_interrupted')
                            failed_job.pop('_workerPid', None)
                            try:
                                self.save(root, failed_job, touch_updated_at=True)
                            except Exception as save_exc:
                                logging.getLogger(__name__).error(
                                    'Track-switch failed to persist failed state (%s/%s): %s',
                                    project_id, job_id, save_exc,
                                )
                            raise DirectVideoError('process_interrupted', message='上次换歌没退干净，请先检查。') from swap_exc
                    raise
            if committed:
                try:
                    self._checkpoint(root, new_job)
                except Exception as exc:
                    logging.getLogger(__name__).warning(
                        'Track-switch checkpoint failed after commit (%s/%s): %s',
                        project_id, job_id, exc,
                    )
            return copy.deepcopy(new_job), mode
        except DirectVideoError:
            raise
        except Exception as exc:
            raise DirectVideoError('render_failed') from exc
        finally:
            if not journal_path.exists() and stage.is_dir():
                shutil.rmtree(stage, ignore_errors=True)
            with self.lock:
                self._track_changes.pop(key, None)
                self.active.discard(key)

    def _align(self, project_id, job_id):
        root = self.path(project_id, job_id)
        job = self.read(project_id, job_id)
        if not job.get('_retiming'):
            started = time.perf_counter()
            from pipeline.transcribe_audio import TranscriptionError
            diagnostic = {}
            try:
                transcript = self.media.transcribe(root / 'narration.wav')
            except TranscriptionError as exc:
                diagnostic = {'asrError': str(exc), 'asrErrorType': type(exc).__name__}
                transcript = None
            except Exception as exc:
                diagnostic = {'asrError': str(exc), 'asrErrorType': type(exc).__name__}
                transcript = None
            durations, source = allocate_timing(job['shots'], job['narration']['durationSeconds'], transcript)
            self.record(root, 'alignment', timingSource=source, elapsedSeconds=round(time.perf_counter() - started, 3),
                        frames=[max(1, round(d * FPS)) for d in durations], fps=FPS, **diagnostic)
            dump(root / 'checks' / 'timing.json', {'timingSource': source, 'seconds': durations})
            rewrite, render = [], []
            with self.lock:
                job = self.read(project_id, job_id)
                for shot, duration in zip(job['shots'], durations):
                    code = (root / 'shots' / (shot['shotId'] + '.html')).read_text()
                    (rewrite if duration + 1e-6 < (declared_seconds(code) or shot['estimatedSeconds']) else render).append(shot['shotId'])
                    shot.update(measuredSeconds=duration, timingSource=source)
                job['_retiming'] = {'rewrite': rewrite, 'render': render}
                job['status'] = 'rendering'
                self.save(root, job)
        job = self.read(project_id, job_id)
        rewrite = list(job['_retiming']['rewrite'])
        self.dispatch_shots(project_id, job_id, rewrite, '配音短于原动画，请按新的实测 D 重排，保持结尾完整。')
        job = self.read(project_id, job_id)
        for shot in job['shots']:
            if shot['shotId'] in job['_retiming']['render']:
                try:
                    layout = self.render(root, shot)
                    with self.lock:
                        current = self.read(project_id, job_id)
                        target = next(s for s in current['shots'] if s['shotId'] == shot['shotId'])
                        self.record_layout(root, target, layout)
                        target.update(status='rendered', renderedAt=now(), posterRevision=target['posterRevision'] + 1)
                        target['boxes'] = read_json(root / 'boxes' / (shot['shotId'] + '.json'), [])
                        target['look'] = empty_look()
                        self.snapshot_version(root, target, None)
                        self.retain_clip(root, target)
                        current['_retiming']['render'].remove(shot['shotId'])
                        self.save(root, current)
                    self.review_shot(project_id, job_id, shot['shotId'])
                except Exception:
                    with self.lock:
                        current = self.read(project_id, job_id)
                        target = next(s for s in current['shots'] if s['shotId'] == shot['shotId'])
                        target.update(status='failed', failureCode='render_failed')
                        self.save(root, current)
        with self.lock:
            current = self.read(project_id, job_id)
            pending = current['_retiming']['rewrite'] or current['_retiming']['render']
            current['narration']['status'] = 'invalid' if pending else 'ready'
            if not pending:
                current.pop('_retiming', None)
            self.save(root, current)
        self.finish_shots(project_id, job_id)

    def request_compose(self, project_id, job_id):
        with self.lock:
            job = self.read(project_id, job_id)
            if (project_id, job_id) in self.active or process_alive(job.get('_workerPid')):
                raise DirectVideoError('job_busy')
            root = self.path(project_id, job_id)
            if self._ensure_no_pending_music_swap(root, job):
                job = self.read(project_id, job_id)
            if not all(s['status'] == 'rendered' for s in job['shots']) or job['narration']['status'] in {'aligning', 'invalid'}:
                raise DirectVideoError('shots_not_ready')
            self._manual_action(job_id)
            job['status'] = 'composing'
            job['output'].update(status='composing', composedAt=None, kind='music' if job.get('kind') == 'promo' else 'narrated' if job['narration']['status'] == 'ready' else 'silent')
            self.save(self.path(project_id, job_id), job)
            self.start(project_id, job_id, self._compose)
            return job

    @staticmethod
    def premix_peak_db(path):
        import audioop
        with wave.open(str(path), 'rb') as source:
            peak = 0
            while block := source.readframes(65536):
                peak = max(peak, audioop.max(block, source.getsampwidth()))
            maximum = (1 << (8 * source.getsampwidth() - 1)) - 1
        return round(20 * math.log10(peak / maximum), 2) if peak else None

    def _compose(self, project_id, job_id):
        root = self.path(project_id, job_id)
        with self.lock:
            job = self.read(project_id, job_id)
            job['status'] = 'composing'
            job['output'].update(status='composing', composedAt=None, kind='music' if job.get('kind') == 'promo' else 'narrated' if job['narration']['status'] == 'ready' else 'silent')
            self.save(root, job)
        started = time.perf_counter()
        try:
            if job.get('kind') == 'promo':
                from direct_video import promo_plan
                from runtime_paths import local_media_root
                from studio.music_analysis import BeatMapUnavailable
                spec = {'track_id': job['promo']['trackId'], 'fps': FPS, 'width': job['width'],
                        'height': job['height'], 'start_bar': job['promo']['startBar'],
                        'fade_out_seconds': job['promo']['fadeOutSeconds'], 'assets_dir': 'shots',
                        'shots': [{'id': s['shotId'], 'html': s['shotId'] + '.html', 'bars': s['bars']} for s in job['shots']]}
                try:
                    render_plan, composition, plan = promo_plan.create_plan(spec, local_media_root(), root / 'promo-plan', spec_dir=root)
                except BeatMapUnavailable as exc:
                    raise DirectVideoError('beat_map_unavailable') from exc
                except promo_plan.PlanError as exc:
                    raise DirectVideoError(exc.code) from exc
                job['_promoComposition'] = {'render': render_plan, 'audio': composition['narration_wav']}
                job['promo']['endBar'] = plan['shots'][-1]['end_bar']
                job['promo']['seconds'] = sum(s['frames'] for s in render_plan['shots']) / FPS
                peak = self.premix_peak_db(composition['narration_wav'])
            for shot in job['shots']:
                if shot.get('_cacheVersion') != shot.get('currentVersion'):
                    self.render(root, shot)
                    shot['_cacheVersion'] = shot['currentVersion']
            if self._stopped(root):
                raise DirectVideoError('process_interrupted')
            result = self.media.compose(root, job)
            if job.get('kind') == 'promo':
                origin = plan['shots'][0]['start_seconds']
                aligned = sum(abs((frame['start_frame'] + frame['frames']) / FPS - (scheduled['end_seconds'] - origin)) <= .5 / FPS + 1e-9
                              for frame, scheduled in zip(render_plan['shots'], plan['shots']))
                result['checks'].update(barsAligned={'aligned': aligned, 'total': len(plan['shots'])}, peakDb=peak)
                job.pop('_promoComposition', None)
            self.record(root, 'compose', status='passed', elapsedSeconds=round(time.perf_counter() - started, 3))
            with self.lock:
                job['output'].update(result, status='ready', composedAt=now(), kind='music' if job.get('kind') == 'promo' else 'narrated' if job['narration']['status'] == 'ready' else 'silent', revision=job['output']['revision'] + 1)
                job.update(status='done', failureCode=None)
                self.save(root, job)
        except Exception as exc:
            self.record(root, 'compose', status='failed', elapsedSeconds=round(time.perf_counter() - started, 3), failureCode=failure_code(exc, 'compose_failed'))
            with self.lock:
                job['output'].update(status='failed', composedAt=None)
                if isinstance(exc, OutputCheckError):
                    job['output']['checks'] = exc.checks
                job.update(status='failed', failureCode=failure_code(exc, 'compose_failed'))
                self.save(root, job)

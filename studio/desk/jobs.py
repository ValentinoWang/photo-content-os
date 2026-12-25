"""Durable job receipts shared by Studio and desk commands.

Only workers supply stepReceipt. A replay without a receipt is a lookup, never
permission to run the effect again. Native roughcut jobs own their own ledger.
"""
from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
import logging
import os
import re
import subprocess
import sys
import threading

from scripts.media import stable_json_hash
from studio._project_paths import ProjectStoreError, read_json
from studio.project_store import _atomic, _thread_lock, _lock_file, _unlock_file


@contextmanager
def _locked(folder):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / '.lock'
    with _thread_lock(path), path.open('a+b') as handle:
        _lock_file(handle)
        try:
            yield
        finally:
            _unlock_file(handle)


class JobError(ValueError):
    def __init__(self, code, status):
        self.code = code
        self.http_status = status
        super().__init__(code)


def _root(context):
    return Path(context.store.state_dir if hasattr(context, 'store') else context)


def _path(context, job_id):
    if not isinstance(job_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', job_id):
        raise JobError('job_missing', 404)
    return _root(context) / 'desk-jobs' / (job_id + '.json')


def _read(path):
    try:
        if path.is_symlink():
            raise JobError('job_unreadable', 503)
        value = read_json(path, optional=True)
        if value is None and not path.exists():
            return None
        if (not isinstance(value, dict) or value.get('jobId') != path.stem
                or not all(name in value for name in ('kind', 'keyHash', 'inputRevision', 'step',
                                                      'state', 'charged', 'resumable', 'restartOnly'))
                or type(value['charged']) not in (bool, type(None))
                or type(value['resumable']) is not bool or type(value['restartOnly']) is not bool):
            raise JobError('job_unreadable', 503)
        return value
    except (ProjectStoreError, OSError) as exc:
        raise JobError('job_unreadable', 503) from exc


def _public(record):
    view = {name: record[name] for name in ('jobId', 'kind', 'inputRevision', 'step', 'state',
                                             'charged', 'resumable', 'restartOnly')}
    if 'progress' in record:
        view['progress'] = record['progress']
    if record['kind'] == 'desk' and 'result' in record:
        view['receipt'] = record['result']
    return view


def _flags(record):
    available = record['charged'] is not None and record['state'] != 'done'
    record['resumable'] = available and record.get('canResume', record['resumable'])
    record['restartOnly'] = available and not record['resumable']


def _update(record, receipt):
    # Settle only the matching call. One success cannot clear another timeout.
    if 'callId' in receipt:
        pending = record.setdefault('pending', [])
        call_id = receipt['callId']
        if receipt['charged'] is None:
            if call_id not in pending:
                pending.append(call_id)
        elif call_id in pending:
            pending.remove(call_id)
        if receipt['charged'] is True:
            record['hasCharge'] = True
        record['charged'] = None if pending else record.get('hasCharge', False)
        if record['state'] == 'stopped':
            _flags(record)
            return
        receipt = dict(receipt, charged=record['charged'])
    if record['state'] == 'stopping' and receipt.get('state') == 'running':
        return
    if record['state'] == 'stopped' or (record['state'] == 'done' and record['kind'] != 'direct'):
        return
    state = receipt.get('state', record['state'])
    step = receipt.get('step', record['step'])
    charged = receipt.get('charged', record['charged'])
    resume = receipt.get('resumable', record.get('canResume', record['resumable']))
    if (state not in ('queued', 'running', 'stopping', 'stopped', 'failed', 'interrupted', 'done')
            or not isinstance(step, str) or not step or type(resume) is not bool
            or type(charged) not in (bool, type(None))):
        raise JobError('receipt_invalid', 422)
    if charged is False and record['charged'] is True:
        charged = True
    if 'callCount' in receipt:
        record['callCount'] = receipt['callCount']
        if charged is None and receipt['unknownThrough'] <= record.get('settledThrough', -1):
            charged = True
    if record['kind'] == 'desk' and 'result' in receipt:
        record['result'] = receipt['result']
    if 'progress' in receipt:
        record['progress'] = receipt['progress']
    if 'canStop' in receipt:
        record['canStop'] = bool(receipt['canStop'])
    record.update(state=state, step=step, charged=charged, canResume=resume)
    _flags(record)


_log = logging.getLogger(__name__)
_handlers = {}
_handler_lock = threading.Lock()
_resumers = {}


def register_resumer(kind, handler):
    """Installed command owners supply their resume entry point at startup."""
    _resumers[kind] = handler


def _started(pid):
    """Use the OS creation stamp, never signal a process named in a receipt."""
    if type(pid) is not int or pid <= 0:
        return None
    try:
        if sys.platform.startswith('linux'):
            # comm may contain spaces and parentheses. Field 22 is ticks since boot.
            stat = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
            boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
            return boot + ':' + stat[19] if stat[0] != 'Z' else None
        if sys.platform == 'win32':
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.windll.kernel32
            kernel.OpenProcess.restype = wintypes.HANDLE
            handle = kernel.OpenProcess(0x1000, False, pid)
            if not handle:
                return None
            try:
                times = [wintypes.FILETIME() for _ in range(4)]
                if kernel.GetProcessTimes(wintypes.HANDLE(handle), *map(ctypes.byref, times)):
                    return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
                return None
            finally:
                kernel.CloseHandle(wintypes.HANDLE(handle))
        proc = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'lstart='], check=False,
                              timeout=3, capture_output=True, text=True, env={'LC_ALL': 'C', 'TZ': 'UTC'})
        return proc.stdout.strip() or None
    except (FileNotFoundError, ProcessLookupError):
        return None
    except (IndexError, OSError, subprocess.SubprocessError) as exc:
        raise JobError('worker_unavailable', 503) from exc


@lru_cache(maxsize=1)
def _own_start(pid):
    start = _started(pid)
    if not start:
        raise JobError('worker_unavailable', 503)
    return start


def _owner(owner):
    pid = owner.get('pid')
    start = _own_start(pid) if pid == os.getpid() else _started(pid)
    return dict(owner, startedAt=start)


def _live(owner):
    if not isinstance(owner, dict) or not owner.get('startedAt'):
        return False
    pid = owner.get('pid')
    current = _own_start(pid) if pid == os.getpid() else _started(pid)
    return current == owner['startedAt']


def _deliver(path, name, handler):
    # Claim only while this process is alive. Never hold a file lock around user code.
    with _locked(path.parent):
        record = _read(path)
        if not record or record['state'] != 'done' or name in record.get('delivered', []):
            return
        running = record.setdefault('delivering', {})
        if _live(running.get(name)):
            return
        claim = running[name] = _owner(dict(pid=os.getpid(), generation=record.get('generation', 0)))
        _atomic(path, record)
    succeeded = False
    try:
        handler(_public(record))
        succeeded = True
    except Exception:
        _log.exception('Completion handler failed: %s', name)
    finally:
        with _locked(path.parent):
            record = _read(path)
            if record.get('delivering', {}).get(name) == claim:
                record['delivering'].pop(name)
                if succeeded:
                    record.setdefault('delivered', []).append(name)
                _atomic(path, record)


def _notify(path, kind):
    with _handler_lock:
        handlers = _handlers.get((path.parent.resolve(), kind), {}).copy()
    for name, handler in handlers.items():
        try:
            _deliver(path, name, handler)
        except (JobError, OSError, ProjectStoreError):
            _log.exception('Cannot record completion for %s', path.stem)


def on_done(context, kind, name, handler):
    """Register a stable subscriber name and replay completions missing its acknowledgement."""
    folder = _root(context) / 'desk-jobs'
    with _handler_lock:
        _handlers.setdefault((folder.resolve(), kind), {})[name] = handler
    matched = errors = 0
    for path in folder.glob('*.json'):
        try:
            record = _read(path)
            if record and record['kind'] == kind and record['state'] == 'done':
                matched += 1
                _deliver(path, name, handler)
        except (JobError, OSError, ProjectStoreError):
            errors += 1
            _log.exception('Cannot replay completion for %s', path.stem)
    _log.info('Completion replay %s: %d completed, %d unreadable', kind, matched, errors)


def start_job(context, kind, inputRevision, key, jobId=None, stepReceipt=None, *, owner=None, _after_unlock=None):
    """Allocate once per key, or checkpoint a worker with its native job ID."""
    if (not isinstance(kind, str) or not kind.strip() or not isinstance(key, str) or not key.strip()
            or type(inputRevision) not in (int, str) or inputRevision == ''
            or (stepReceipt is not None and not isinstance(stepReceipt, dict))):
        raise JobError('job_invalid', 422)
    if isinstance(owner, dict) and 'pid' in owner:
        owner = _owner(owner)
    key_hash = stable_json_hash([kind, key])
    path = _path(context, jobId if jobId is not None else 'job-' + key_hash)
    with _locked(path.parent):
        record = _read(path)
        if record is None:
            record = dict(jobId=path.stem, kind=kind, inputRevision=inputRevision, keyHash=key_hash,
                          step='queued', state='queued', charged=False, resumable=False,
                          restartOnly=True, owner=owner)
        elif (record['kind'], record['inputRevision'], record['keyHash']) != (kind, inputRevision, key_hash):
            raise JobError('version_changed', 409)
        elif stepReceipt is None:
            if record['state'] != 'done' and record['charged'] is None:
                raise JobError('charge_unknown', 409)
            return _public(record)
        was_done = record['state'] == 'done'
        if owner is not None:
            record['owner'] = owner
        if stepReceipt is not None:
            if stepReceipt.get('callId') and stepReceipt.get('charged') is None and record['state'] == 'stopped':
                return _public(record)
            _update(record, stepReceipt)
        _atomic(path, record)
    if not was_done and record['state'] == 'done':
        if _after_unlock is None:
            _notify(path, kind)
        else:
            _after_unlock.callback(_notify, path, kind)
    return _public(record)


def _lookup(context, job_id):
    record = _read(_path(context, job_id))
    if record is None:
        raise JobError('job_missing', 404)
    return record


def desk_roughcut(context, job_id, *, stop=False):
    """Keep the native revision check and the stop/write rollback together."""
    from studio.roughcut.store import RoughcutError, RoughcutStore

    service = getattr(context, 'roughcut', None)
    try:
        if service is None:
            record = RoughcutStore(context).read_job(job_id)['public']
        else:
            record = service.job(job_id)
        if stop and record['status'] not in ('stopping', 'stopped', 'done', 'failed'):
            if service is None:
                raise JobError('worker_unavailable', 503)
            service.stop(job_id, dict(action='stop', expectedRevision=record['revision']))
            record = service.job(job_id)
    except RoughcutError as exc:
        if exc.code == 'roughcut_job_not_found':
            raise JobError('job_missing', 404) from exc
        raise
    return dict(jobId=job_id, inputRevision=record['revision'], kind=record['kind'],
                state=record['status'], step=record['progress']['phase'], charged=False,
                resumable=False, restartOnly=record['status'] != 'done')


def _publish_completion(context, job_id):
    """Mirror the terminal receipt only. The native job remains authoritative."""
    try:
        view = desk_roughcut(context.store.state_dir, job_id)
        if view['state'] == 'done':
            start_job(context, view['kind'], view['inputRevision'], job_id, jobId=job_id,
                      stepReceipt=dict(state='done', step=view['step'], charged=False))
    except Exception:
        logging.getLogger(__name__).exception('Cannot publish roughcut completion')


def show_job(context, jobId):
    if isinstance(jobId, str) and jobId.startswith('cut-'):
        return desk_roughcut(context, jobId)
    record = _lookup(context, jobId)
    if record['kind'] in ('footage', 'desk', 'speech') and record['state'] in ('running', 'stopping'):
        if not _live(record.get('owner')):
            path = _path(context, jobId)
            with _locked(path.parent):
                record = _lookup(context, jobId)
                if record['state'] in ('running', 'stopping') and not _live(record.get('owner')):
                    _update(record, dict(state='interrupted'))
                    _atomic(path, record)
    if record['kind'] == 'shots' and record.get('owner') and hasattr(context, 'review_jobs'):
        context.review_jobs.shot_progress(record['owner'], jobId)
        record = _lookup(context, jobId)
    return _public(record)


def is_stopping(context, job_id):
    record = _read(_path(context, job_id))
    return bool(record and record['state'] in ('stopping', 'stopped'))


def stop_job(context, jobId):
    """Route cancellation to the owner. Never signal a pid read from disk."""
    if isinstance(jobId, str) and jobId.startswith('cut-'):
        return desk_roughcut(context, jobId, stop=True)
    record = _lookup(context, jobId)
    if record['state'] in ('stopped', 'done', 'failed', 'stopping'):
        return _public(record)
    if record['kind'] == 'shots' and record.get('owner'):
        if not hasattr(context, 'review_jobs'):
            raise JobError('worker_unavailable', 503)
        context.review_jobs.shots(record['owner'], 'stop', jobId=jobId)
        return show_job(context, jobId)
    path = _path(context, jobId)
    with _locked(path.parent):
        record = _lookup(context, jobId)
        if record['state'] not in ('stopping', 'stopped', 'done', 'failed'):
            state = 'stopping' if record['state'] == 'running' and (
                record['kind'] == 'footage' or record.get('canStop')
            ) else 'stopped'
            _update(record, {'state': state})
            _atomic(path, record)
        return _public(record)


def _settle(record):
    if record['charged'] is None:
        record.update(charged=True, hasCharge=True, pending=[])
        if record['kind'] == 'shots':
            record['settledThrough'] = record.get('callCount', 0)
        _flags(record)


def settle_job(context, jobId):
    """B12 calls this only after explicit web confirmation to count unknown calls as paid."""
    if isinstance(jobId, str) and jobId.startswith('cut-'):
        return show_job(context, jobId)
    path = _path(context, jobId)
    with _locked(path.parent):
        record = _lookup(context, jobId)
        _settle(record)
        _atomic(path, record)
        return _public(record)


def _check_resume(record):
    if record['charged'] is None:
        raise JobError('charge_unknown', 409)
    if (record['kind'] not in ('direct', 'shots', *_resumers) or not record.get('owner')
            or not record['resumable'] or record['state'] not in ('stopped', 'failed', 'interrupted')):
        raise JobError('not_resumable', 409)


def _begin(context, job_id, *, manual=False, retained_calls=None):
    """Reopen under the ledger lock, after the native worker's busy checks."""
    path = _path(context, job_id)
    with _locked(path.parent):
        record = _read(path)
        if manual:
            if record is None:  # A native direct job created before the ledger.
                return
            _settle(record)
        else:
            if record is None:
                raise JobError('job_missing', 404)
            _check_resume(record)
            if retained_calls is not None:
                record['settledThrough'] = min(record.get('settledThrough', 0), retained_calls)
        record['state'] = 'running'
        record['generation'] = record.get('generation', 0) + 1
        record.pop('delivered', None)
        record.pop('delivering', None)
        _flags(record)
        _atomic(path, record)


def resume_job(context, jobId):
    """Resume the same native job without granting permission for uncertain charges."""
    view = show_job(context, jobId)
    if isinstance(jobId, str) and jobId.startswith('cut-'):
        raise JobError('not_resumable', 409)
    record = _lookup(context, jobId)
    _check_resume(record)
    if view['kind'] in _resumers:
        return _resumers[view['kind']](context, record)
    if view['kind'] == 'shots':
        worker = getattr(context, 'review_jobs', None)
        if worker is None:
            raise JobError('worker_unavailable', 503)
        worker.shots(record['owner'], 'resume', jobId=jobId)
    else:
        worker = getattr(getattr(context, 'direct_video', None), 'generator', None)
        if worker is None:
            raise JobError('worker_unavailable', 503)
        worker.resume(record['owner'], jobId)
    return show_job(context, jobId)

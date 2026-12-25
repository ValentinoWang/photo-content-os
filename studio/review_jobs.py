"""Owned background jobs for shot selection and the existing R210 importer."""
from __future__ import annotations

from contextlib import ExitStack
import subprocess
import os
import signal
import secrets
import sys
import threading
from pathlib import Path

from studio.project_store import ProjectStoreError, _atomic
from studio.desk.jobs import JobError, _begin, start_job
from scripts.media import stable_json_hash
from studio.media_review import now, read_json, directory_lock
from music_library.errors import MusicError, MemberRequired, import_failure_message
from music_library.links import parse_link
from music_library.egress import read_target
from music_library.sources.netease import read_session


class ReviewJobs:
    def __init__(self, review, *, spawn=subprocess.Popen):
        self.review, self.spawn = review, spawn
        self.lock = threading.RLock()
        self.shot_processes = {}
        self.imports = {}
        self.threads = []
        self.counter = 0
        self.preparation = None

    def _checkpoint(self, identity, folder, progress, after_unlock):
        phase = progress['phase']
        state = {'complete': 'done'}.get(progress['status'], progress['status'])
        receipt = dict(step=phase, state=state, charged=False, resumable=False)
        if phase in ('model', 'hooks'):
            # A started provider request is not evidence of either success or free usage.
            calls = read_json(folder / 'model-calls.json', optional=True)
            receipt['resumable'] = (folder / 'shots.json').is_file()
            if isinstance(calls, list) and calls:
                receipt['callCount'] = len(calls)
                receipt['unknownThrough'] = max(
                    (index for index, call in enumerate(calls, 1)
                     if not isinstance(call, dict) or (call.get('status') not in ('ok', 'invalid_answer')
                       and not (call.get('status') == 'failed' and call.get('response_path')))), default=0)
                receipt['charged'] = None if receipt['unknownThrough'] else True
            else:
                receipt['charged'] = None
        return start_job(self.review.store.state_dir, 'shots', progress['inputRevision'],
                         progress['requestHash'], jobId=progress['job_id'], stepReceipt=receipt,
                         owner=identity, _after_unlock=after_unlock)

    def shot_progress(self, identity, job_id):
        folder = self.review.workspace(identity) / 'ai-analysis/shots'
        with ExitStack() as after_unlock, self.lock, directory_lock(folder):
            progress = read_json(folder / 'progress.json', optional=True)
            if progress and progress.get('job_id') == job_id:
                pid = progress.get('pid')
                if progress.get('status') == 'running' and type(pid) is int and pid > 1:
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        progress['status'] = 'interrupted'
                    except PermissionError:
                        pass
                self._checkpoint(identity, folder, progress, after_unlock)

    def shots(self, identity, action, *, inputRevision=None, key=None, jobId=None, assetIndex=None, approvedLook=None):
        if action not in ('start', 'restart', 'resume', 'stop', 'local', 'look'):
            raise ProjectStoreError('review_action_invalid', '挑镜头操作无效')
        index_path = (
            Path(assetIndex)
            if assetIndex is not None
            else (self.review.store.state_dir / 'asset-library' / 'index.json')
        )
        if action == 'look':
            from studio.roughcut.shots import register_shots_on_done
            register_shots_on_done(self.review.store.state_dir, index_path, media_review=self.review)
        folder = self.review.workspace(identity) / 'ai-analysis/shots'
        path = folder / 'progress.json'
        with ExitStack() as after_unlock, self.lock, directory_lock(folder):
            running = self.shot_processes.get(folder)
            saved = read_json(path, optional=True) or {}
            if jobId is not None and saved.get('job_id') != jobId:
                raise JobError('job_missing', 404)
            job_id = secrets.token_hex(12)
            if key is not None and action != 'stop':
                request_hash = stable_json_hash([identity, key])
                job_id = request_hash[:24]
                if saved.get('requestHash') == request_hash:
                    if saved['inputRevision'] != (job_id if inputRevision is None else inputRevision):
                        raise JobError('version_changed', 409)
                    view = self._checkpoint(identity, folder, saved, after_unlock)
                    if view['state'] != 'done' and view['charged'] is None:
                        raise JobError('charge_unknown', 409)
                    return dict(status=saved['status'], jobId=saved['job_id'])
                from studio.desk.jobs import show_job
                try:
                    prior = show_job(self.review.store.state_dir, job_id)
                except JobError as exc:
                    if exc.code != 'job_missing':
                        raise
                else:
                    if prior['inputRevision'] != (job_id if inputRevision is None else inputRevision):
                        raise JobError('version_changed', 409)
                    if prior['state'] != 'done' and prior['charged'] is None:
                        raise JobError('charge_unknown', 409)
                    return dict(status=prior['state'], jobId=job_id)
            if saved.get('status') == 'running' and not (running and running.poll() is None):
                pid = saved.get('pid')
                live = pid is None
                if type(pid) is int and pid > 1:
                    try:
                        os.kill(pid, 0)
                        live = True
                    except ProcessLookupError:
                        live = False
                    except PermissionError:
                        live = True
                if live:
                    raise ProjectStoreError('revision_conflict', '正在挑镜头')
            if action == 'stop':
                if running and running.poll() is None:
                    self.terminate(running)
                    if 'requestHash' in saved:
                        self._checkpoint(identity, folder, dict(saved, status='stopping'), after_unlock)
                return {'status': 'stopping'}
            if running and running.poll() is None:
                raise ProjectStoreError('revision_conflict', '正在挑镜头')
            script = Path(__file__).resolve().parents[1] / 'scripts/pipeline/select_shots.py'
            venv_python = Path(__file__).resolve().parents[1] / '.venv/bin/python'
            python = venv_python if venv_python.is_file() else Path(sys.executable)
            if not python.is_file():
                raise ProjectStoreError('runtime_unavailable', '本机运行环境不可用')
            args = [str(python), str(script), str(self.review.workspace(identity))]
            if action == 'resume':
                args.append('--resume')
            elif action == 'local':
                args.extend(['--skip-llm', '--asset-index', str(index_path)])
            elif action == 'look':
                args.extend(['--resume', '--asset-index', str(index_path)])
            folder.mkdir(parents=True, exist_ok=True)
            initial = dict(status='running', phase='model' if action == 'look' else 'local', completed=0, total=0, started_at=now(),
                           job_id=job_id, inputRevision=job_id if inputRevision is None else inputRevision,
                           requestHash=stable_json_hash([identity, key if key is not None else job_id]))
            if action == 'look' and isinstance(approvedLook, dict):
                initial['approved_look'] = approvedLook
            if action == 'resume' and jobId is not None:
                document = read_json(folder / 'shots.json', optional=True)
                if not isinstance(document, dict) or not document.get('sheets'):
                    raise JobError('not_resumable', 409)
                # The subprocess appends to the calls saved in shots.json. A killed
                # request can exist only in model-calls.json, so its index may be reused.
                _begin(self.review.store.state_dir, jobId, retained_calls=len(document.get('model_calls', [])))
                job_id = jobId
                initial.update(job_id=job_id, inputRevision=saved['inputRevision'],
                               requestHash=saved['requestHash'])
            self._checkpoint(identity, folder, initial, after_unlock)
            _atomic(path, initial)
            try:
                process = self.spawn(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError as exc:
                initial.update(status='failed', reason='本机运行环境不可用')
                _atomic(path, initial)
                self._checkpoint(identity, folder, initial, after_unlock)
                raise ProjectStoreError('runtime_unavailable', '本机运行环境不可用') from exc
            initial['pid'] = getattr(process, 'pid', None)
            _atomic(path, initial)
            self.shot_processes[folder] = process
            def monitor():
                code = process.wait()
                with ExitStack() as after_unlock, self.lock, directory_lock(folder):
                    current = read_json(path, optional=True) or {}
                    if current.get('job_id') != job_id:
                        return
                    current.update(status='complete' if code == 0 else 'stopped' if code < 0 else 'failed', finished_at=now())
                    if code != 0:
                        current['reason'] = f'挑选进程因信号 {-code} 停止。' if code < 0 else f'挑选进程退出，退出码 {code}。'
                    _atomic(path, current)
                    self._checkpoint(identity, folder, current, after_unlock)
            thread = threading.Thread(target=monitor, daemon=True); thread.start(); self.threads.append(thread)
            return {'status': 'running', 'jobId': job_id}

    def import_music(self, value):
        folder = value.get('folder')
        if folder is not None:
            directory = Path(folder).expanduser().resolve()
            if not directory.is_relative_to(Path.home().resolve()) or not directory.is_dir():
                raise ProjectStoreError('music_folder_invalid', '文件夹位置必须在用户主目录内')
        else:
            parse_link(str(value.get('text', '')))
        with self.lock:
            self.counter += 1
            identity = str(self.counter)
            self.imports[identity] = {'id': identity, 'state': 'importing'}
        def worker():
            platform = None
            try:
                if folder is not None:
                    from video_tools.import_music import import_folder
                    results = import_folder(self.review.music, directory)
                    if not results:
                        raise MusicError('文件夹里没有可导入的音频')
                    errors = [r['reason'] for r in results if r.get('reason')]
                    result = dict(state='error' if errors else 'complete', results=results, reason='、'.join(errors))
                else:
                    platform = parse_link(value['text']).platform
                    status, track = self.review.music.import_link(value['text'], search_elsewhere=value.get('searchElsewhere') is True)
                    result = dict(state='duplicate' if status == '已在库里' else 'complete', trackId=track['file_sha256'], title=track['title'])
                self.review.prepare_peaks()
            except MemberRequired as exc:
                result = dict(state='member', title=exc.title, artist=exc.artist)
            except MusicError as exc:
                result = dict(state='error', reason=import_failure_message(platform, exc))
            except (OSError, ValueError, subprocess.SubprocessError):
                result = dict(state='error', reason='导入数据或本地写入失败，未完成入库')
            with self.lock:
                self.imports[identity].update(result)
        thread = threading.Thread(target=worker, daemon=True); thread.start(); self.threads.append(thread)
        return self.imports[identity].copy()

    def import_status(self, identity):
        with self.lock:
            return self.imports.get(identity, {}).copy() or None

    def music_settings(self):
        result = {}
        for name, reader in [('egress', read_target), ('account', read_session)]:
            try:
                result[name] = {'state': 'configured' if reader() else 'absent'}
            except MusicError as exc:
                result[name] = {'state': 'unreadable', 'reason': str(exc)}
        return result

    @staticmethod
    def terminate(process, *, kill=False):
        if hasattr(process, 'pid'):
            try:
                os.killpg(process.pid, signal.SIGKILL if kill else signal.SIGTERM)
            except ProcessLookupError:
                pass
        elif kill:
            process.kill()
        else:
            process.terminate()

    def prepare(self):
        repo_root = Path(__file__).resolve().parents[1]
        script = repo_root / 'scripts/pipeline/prepare_studio_media.py'
        venv_python = repo_root / '.venv/bin/python'
        python = venv_python if venv_python.is_file() else Path(sys.executable)
        self.preparation = self.spawn([str(python), str(script), '--state-dir', str(self.review.store.state_dir)],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def close(self):
        for process in [*self.shot_processes.values(), *([self.preparation] if self.preparation else [])]:
            if process.poll() is None:
                self.terminate(process)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.terminate(process, kill=True); process.wait(timeout=5)
        for thread in self.threads:
            thread.join(timeout=5)

"""Project grouping, immutable shot evidence and ID-addressed derived media."""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import sys
import stat
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

if __package__:
    from .constants import (
        SCRIPTS,
        SCENE_NAMES,
        STATES,
        DECISIONS,
    )
else:
    try:
        from studio.constants import (
            SCRIPTS,
            SCENE_NAMES,
            STATES,
            DECISIONS,
        )
    except ImportError:
        from constants import (
            SCRIPTS,
            SCENE_NAMES,
            STATES,
            DECISIONS,
        )
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from studio._project_paths import ProjectStoreError, manifest_summary as _manifest_summary, media_counts, piece_display_name, read_json
from studio.project_store import _atomic, _thread_lock
from studio.inbox_manifest import InboxManifestError, read_inbox_manifest
from media import utc_now_iso as now
from runtime_paths import local_media_root
from music_library.library import MusicLibrary



def promo_beat(track_id, media_root):
    from studio.music_analysis import BeatMapUnavailable, load_beat_map
    try:
        beat = load_beat_map(track_id, media_root=media_root)
    except BeatMapUnavailable as exc:
        status = 'missing' if exc.code in ('queued', 'analyzing') else 'failed'
        result = {'status': status, 'bars': None, 'bpm': None, 'sections': [], 'firstBuildBar': None}
        if status == 'failed':
            result['reason'] = exc.code
        return result
    sections = []
    for index, start in enumerate(beat['downbeats'][:-1], 1):
        source = next((section for section in beat['sections'] if section['start'] <= start < section['end']), None)
        if source is None:
            # 节拍图的段落没盖住这一小节：只把这一首标成读取失败，不拖垮整个音乐库接口。
            return {'status': 'failed', 'bars': None, 'bpm': None, 'sections': [], 'firstBuildBar': None,
                    'reason': 'sections_incomplete'}
        if sections and sections[-1]['kind'] == source['kind']:
            sections[-1]['endBar'] = index
        else:
            sections.append({'startBar': index, 'endBar': index, 'kind': source['kind']})
    return {'status': 'ready', 'bars': len(beat['downbeats']) - 1, 'bpm': beat['bpm'],
            'sections': sections, 'firstBuildBar': next((s['startBar'] for s in sections if s['kind'] == 'build'), None)}


def _manifest(root):
    try:
        manifest, _ = read_inbox_manifest(root)
    except InboxManifestError as exc:
        if exc.reason == 'missing':
            return None
        raise ProjectStoreError('review_unreadable', '无法读取素材清单') from exc
    return manifest


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def waveform(samples, segments=180):
    import numpy as np
    samples = np.asarray(samples, dtype=float)
    values = [float(np.sqrt(np.mean(part * part))) if len(part) else 0.0 for part in np.array_split(samples, segments)]
    maximum = max(values, default=0)
    return [v / maximum if maximum else 0 for v in values]


def scene_name(scene):
    return ' · '.join('待选素材' if part == 'raw-pending' else SCENE_NAMES.get(part, part) for part in scene.split('/'))


def _shot_display_name(file_name):
    from media_ops.project_files import _parse_title_and_no
    raw_name, no = _parse_title_and_no(file_name)
    name = raw_name.strip() or Path(file_name).stem
    if re.fullmatch(r'\d+', name):
        label = f'镜头 {name}'
        return label, label
    title = name[:-(len(no) + 1)].rstrip() if no and name.endswith(f' {no}') else name
    return name, (title or name)


def safe_file(path, root):
    # Check every component without following symlinks; do not hide I/O errors.
    path, root = Path(path), Path(root)
    try:
        relative = path.relative_to(root)
        if not relative.parts or '..' in relative.parts:
            return None
        current = root
        if stat.S_ISLNK(current.lstat().st_mode):
            return None
        for part in relative.parts:
            current = current / part
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode):
                return None
        return path if stat.S_ISREG(info.st_mode) else None
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return None


def _derived_file(path, workspace, allowed_root):
    try:
        path.relative_to(allowed_root)
    except ValueError:
        return None
    return safe_file(path, workspace)


@contextmanager
def directory_lock(path):
    path.mkdir(parents=True, exist_ok=True)
    with _thread_lock(path):
        fd = os.open(path, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


class MediaReview:
    def __init__(self, store):
        self.store = store
        self.music = MusicLibrary()
        from studio.music_analysis import AnalysisQueue
        self.analysis_queue = AnalysisQueue(self.music)
        self.music.on_import = self.queue_imported_music
        self._evidence_cache = {}
        self._evidence_lock = threading.RLock()

    def workspace(self, identity):
        path = self.store.local_workspace_path(identity)
        try:
            path.relative_to(local_media_root())
        except ValueError as exc:
            raise ProjectStoreError('workspace_outside_media', '素材位置不在素材根内') from exc
        return path

    def evidence_document(self, folder):
        path = folder / 'shots.json'
        try:
            stat = path.stat()
        except FileNotFoundError:
            return read_json(path, optional=True)
        key = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        with self._evidence_lock:
            cached = self._evidence_cache.get(path)
            if cached and cached[0] == key:
                return cached[1]
            document = read_json(path)
            self._evidence_cache[path] = (key, document, None)
            return document

    def _evidence_index(self, folder, document):
        # Only the immutable document projection is cached. File presence is checked
        # on every use, since preview generators can add or remove files independently.
        with self._evidence_lock:
            cached = self._evidence_cache.get(folder / 'shots.json')
            if cached and cached[1] is document and cached[2] is not None:
                return cached[2]
            index = {}
            for row in document['shots']:
                if row['kind'] == 'video':
                    index.setdefault(('shot', row['id']), folder / 'previews' / (row['id'] + '.mp4'))
                for i, frame in enumerate(row['frames']):
                    index.setdefault(('frame', f"{row['id']}-{i}"), frame)
            if cached and cached[1] is document:
                self._evidence_cache[folder / 'shots.json'] = (cached[0], document, index)
            return index

    def _shot_file(self, root, folder, index, kind, identifier):
        locator = index.get((kind, identifier))
        if locator is None:
            return None
        path = root / locator if kind == 'frame' else locator
        return _derived_file(path, root, folder / ('frames' if kind == 'frame' else 'previews'))

    def shots(self, identity, *, _capture_times=...):
        root = self.workspace(identity)
        folder = root / 'ai-analysis/shots'
        document = self.evidence_document(folder)
        decisions = read_json(folder / 'decisions.json', optional=True) or {'version': 0, 'shots': {}, 'confirmation': None}
        if not isinstance(decisions, dict) or type(decisions.get('version')) is not int or not isinstance(decisions.get('shots'), dict):
            raise ProjectStoreError('review_unreadable', '无法读取镜头决定')
        if decisions['version'] < 0 or any(not isinstance(entry, dict) or entry.get('status') not in STATES[:3]
                                          or not isinstance(entry.get('decided_at'), str) for entry in decisions['shots'].values()):
            raise ProjectStoreError('review_unreadable', '无法读取镜头决定')
        confirmation_record = decisions.get('confirmation')
        if confirmation_record is not None and (not isinstance(confirmation_record, dict)
                or any(not isinstance(confirmation_record.get(key), str) for key in ('confirmed_at', 'selection_digest', 'evidence_digest'))):
            raise ProjectStoreError('review_unreadable', '无法读取确认信息')
        if document is not None and (not isinstance(document, dict) or not isinstance(document.get('shots'), list)):
            raise ProjectStoreError('review_unreadable', '无法读取挑镜头结果')
        document = document or {'shots': [], 'hook_candidates': [], 'run_status': 'not_started'}
        evidence_digest = digest(document)
        if document['shots']:
            from intake.project_usage import UsageUnreadable
            from pipeline.shot_segments import relocate
            try:
                relocated_document, missing_ids = relocate(document, root)
            except UsageUnreadable as exc:
                raise ProjectStoreError('usage_unreadable', '没读到作品用了哪些素材，先没动') from exc
        else:
            relocated_document, missing_ids = document, set()
        index = self._evidence_index(folder, document)
        capture_times = _manifest_summary(_manifest(root))[1] if _capture_times is ... else _capture_times
        rows = []
        scenes = {row['scene'] for row in relocated_document['shots']}
        partial = document['run_status'] not in ('complete', 'not_started')
        for raw_row, row in zip(document['shots'], relocated_document['shots']):
            status = row['status']
            if status != 'rejected':
                status = decisions['shots'].get(row['id'], {}).get('status')
                if not status and (row.get('model_decision') or not partial):
                    status = row['status'] if row['status'] in STATES else None
            if status not in (*STATES, None):
                raise ProjectStoreError('review_unreadable', '无法读取镜头结论')
            file_name = Path(row['source_relative_path']).name
            shot_name, shot_title = _shot_display_name(file_name)
            identifier = row['id']
            frame_ids = [f'/api/review/pieces/{identity}/media/frame/{identifier}-{i}'
                         for i in range(len(row['frames']))
                         if self._shot_file(root, folder, index, 'frame', f'{identifier}-{i}')]
            source = root / row['source_relative_path']
            try:
                timestamp = capture_times.get(row['source_relative_path']) or capture_times.get(raw_row['source_relative_path'])
                captured = datetime.fromisoformat(timestamp.replace('Z', '+00:00')).timestamp() if timestamp else source.stat().st_mtime
            except FileNotFoundError:
                captured = 0
            rows.append({**{key: value for key, value in row.items() if key not in ('frames', 'source_relative_path')},
                         'status': status, 'name': shot_name, 'title': shot_title, 'scene_name': scene_name(row['scene']),
                         'filename': file_name, 'captured': captured,
                         'frames': frame_ids, 'duration': 2.5 if row['kind'] == 'photo' else (row.get('duration_sec') or 0),
                         'visual': row.get('visual'), 'speaking': row.get('speaking'), 'missing': identifier in missing_ids,
                         'preview': (f'/api/review/pieces/{identity}/media/shot/{identifier}' if self._shot_file(root, folder, index, 'shot', identifier) else None) if row['kind'] == 'video' else (frame_ids[0] if frame_ids else None)})
        earliest = {scene: min(r['captured'] for r in rows if r['scene'] == scene) for scene in scenes}
        # Preserve legacy filename order for selected and selection_digest so confirmed projects stay valid.
        rows.sort(key=lambda r: (earliest[r['scene']], r['scene'], r['filename'], r.get('start_sec') or 0))
        selected = [row['id'] for row in rows if row['status'] == 'selected']
        selection_digest = digest(selected)
        # Page display order within each scene: capture time ascending (missing last), then filename and start_sec.
        rows.sort(key=lambda r: (
            earliest[r['scene']],
            r['scene'],
            r['captured'] <= 0,
            r['captured'] if r['captured'] > 0 else 0,
            r['filename'],
            r.get('start_sec') or 0,
        ))
        confirmation = decisions.get('confirmation')
        confirmed = bool(confirmation and confirmation.get('selection_digest') == selection_digest and confirmation.get('evidence_digest') == evidence_digest)
        return dict(shots=rows, counts={s: sum(r['status'] == s for r in rows) for s in STATES},
                    duration=sum(r['duration'] for r in rows if r['status'] == 'selected'),
                    selected=selected, version=decisions['version'], confirmed=confirmed,
                    confirmation=confirmation if confirmed else None, partial=partial,
                    run_status=document['run_status'], hook_candidates=document.get('hook_candidates', []),
                    median=document.get('blur_project_median'), model_progress={'completed': sum(c.get('status') == 'ok' and c.get('id', '').startswith('select-') for c in document.get('model_calls', [])), 'total': len(document.get('sheets', []))}, selection_digest=selection_digest,
                    evidence_digest=evidence_digest, progress=read_json(folder / 'progress.json', optional=True))

    def decide(self, identity, value):
        folder = self.workspace(identity) / 'ai-analysis/shots'
        with directory_lock(folder):
            current = self.shots(identity)
            if type(value.get('expectedVersion')) is not int or value['expectedVersion'] != current['version']:
                raise ProjectStoreError('revision_conflict', '镜头决定已变动，请刷新后再试')
            decisions = read_json(folder / 'decisions.json', optional=True) or {'schema_version': 1, 'version': 0, 'shots': {}}
            if value.get('confirm'):
                if current['partial'] or not current['shots']:
                    raise ProjectStoreError('review_incomplete', '看图做完之前不能确认。已看完的部分可以先播一遍。')
                decisions['confirmation'] = dict(confirmed_at=now(), selection_digest=current['selection_digest'], evidence_digest=current['evidence_digest'])
            else:
                row = next((r for r in current['shots'] if r['id'] == value.get('shotId')), None)
                if row is None or row['status'] == 'rejected' or value.get('status') not in STATES[:3]:
                    raise ProjectStoreError('review_decision_invalid', '这个镜头不能修改结论')
                decisions['shots'][row['id']] = dict(status=value['status'], decided_at=now())
                decisions['confirmation'] = None
            decisions['version'] += 1
            _atomic(folder / 'decisions.json', decisions)
        return self.shots(identity)

    def outputs(self, identity):
        root = self.workspace(identity)
        result = []
        for path in sorted((root / 'output').glob('v*/*.mp4'), key=lambda p: (int(p.parent.name[1:]) if p.parent.name[1:].isdigit() else float('inf'), p.parent.name, p.name)):
            if _derived_file(path, root, root / 'output'):
                result.append(dict(id=digest(path.relative_to(root).as_posix())[:24], version=path.parent.name, name=path.stem))
        return result

    def piece(self, project):
        identity = project['id']
        piece = dict(id=identity, **piece_display_name(project['title']), connected=bool(project.get('local_workspace', {}).get('connected')), updated_at=project.get('updated_at'), created_at=project.get('created_at'), folder_name='', revision=project['revision'], videos=0, photos=0,
                     outputs=[], versions=0, cover=None, pending=False, group_id='other', status='not_started')
        if not project.get('local_workspace', {}).get('connected'):
            return piece
        root = self.workspace(identity)
        work_manifest = read_json(root / 'project-manifest.json', optional=True)
        if work_manifest is not None:
            if not isinstance(work_manifest, dict) or not isinstance(work_manifest.get('title'), str) or not work_manifest['title'].strip():
                raise ProjectStoreError('review_unreadable', '无法读取作品名称')
            piece.update(piece_display_name(work_manifest['title']))
        piece['workspace_key'] = root.name
        piece['folder_name'] = root.name
        parent = read_json(root.parent / 'project-manifest.json', optional=True)
        if parent is not None:
            if not isinstance(parent, dict) or not isinstance(parent.get('title'), str) or not parent['title'].strip():
                raise ProjectStoreError('review_unreadable', '无法读取项目名称')
            piece.update(group_id=digest(str(root.parent))[:20], group_title=parent['title'])
        manifest = _manifest(root)
        counts, capture_times = _manifest_summary(manifest)
        piece.update(counts)
        shots = self.shots(identity, _capture_times=capture_times)
        outputs = self.outputs(identity)
        running = (shots['progress'] or {}).get('status') == 'running'
        piece.update(outputs=outputs, versions=len({o['version'] for o in outputs}),
                     pending=bool(shots['shots'] and not shots['partial'] and not shots['confirmed'] and not running),
                     status='running' if running else 'confirmed' if shots['confirmed'] else 'partial' if shots['partial'] else 'review' if shots['shots'] else 'not_started',
                     selected=shots['counts']['selected'])
        hook = next((r for h in shots['hook_candidates'] for r in shots['shots'] if r['id'] == h['id'] and r['frames']), None)
        if hook:
            piece['cover'] = hook['frames'][len(hook['frames']) // 2]
        elif outputs and self._poster(identity, root, outputs[-1]['id'], shots):
            piece['cover'] = f'/api/review/pieces/{identity}/media/poster/{outputs[-1]["id"]}'
        elif manifest:
            photo = next((x for x in manifest['items'] if x.get('media_type', x.get('type')) == 'image'), None)
            if photo and safe_file(self.store.state_dir / 'media-previews' / (identity + '-' + digest(photo)[:24] + '.jpg'), self.store.state_dir / 'media-previews'):
                piece['cover'] = f'/api/review/pieces/{identity}/media/photo/{digest(photo)[:24]}'
        return piece

    def catalog(self):
        pieces = [self.piece(p) for p in self.store.list_projects()]
        groups = {}
        for piece in pieces:
            group = groups.setdefault(piece['group_id'], dict(id=piece['group_id'], title=piece.get('group_title', '其他作品'), pieces=[]))
            group['pieces'].append(piece)
        for group in groups.values():
            group.update(count=len(group['pieces']), pending=sum(p['pending'] for p in group['pieces']), produced=sum(p['versions'] > 0 for p in group['pieces']))
        return dict(pieces=pieces, groups=sorted(groups.values(), key=lambda g: g['id'] == 'other'))

    def queue_imported_music(self, track):
        self.analysis_queue.enqueue_if_missing(track)

    def music_payload(self):
        from studio.music_analysis import registry, taxonomy
        reg = registry()
        return dict(tracks=self.tracks(reg), registry_version=reg['registry_version'], taxonomy=taxonomy(reg))

    def tracks(self, reg=None):
        from studio.music_analysis import registry, read_analysis, derive, beat_metrics, failure
        reg = registry() if reg is None else reg
        def analysis(track):
            data = read_analysis(self.music.root / track['file_sha256'], track)
            projected = {}
            for part in ('beat', 'tags'):
                value = dict(data[part]) if data else failure('analysis_missing')
                if value['status'] == 'done':
                    value = {**value, **beat_metrics(value)} if part == 'beat' else dict(status='done', **derive(value['scores'], reg))
                projected[part] = value
            projected.update(self.analysis_queue.state(track['file_sha256']))
            projected['promoBeat'] = promo_beat(track['file_sha256'], self.music.root.parent.parent)
            return projected
        return [{**{k: v for k, v in track.items() if k not in ('sources', 'original_url', 'audio_file')},
                 'original_url': track['original_url'] if track['original_url'].startswith(('https://', 'http://')) else None,
                 'audio': f'/api/review/music/{track["file_sha256"]}/audio',
                 'peaks': read_json(self.music.root / track['file_sha256'] / 'peaks.json', optional=True),
                 **analysis(track)}
                for track in self.music.list_tracks()]

    def prepare_peaks(self):
        import numpy as np
        for track in self.music.list_tracks():
            folder = self.music.root / track['file_sha256']
            path = folder / 'peaks.json'
            if path.exists():
                read_json(path)
                continue
            result = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(folder / track['audio_file']), '-ac', '1', '-ar', '8000', '-f', 'f32le', '-'], capture_output=True, check=True)
            _atomic(path, waveform(np.frombuffer(result.stdout, dtype='<f4')))

    def _poster(self, identity, root, output_id, shots=None):
        posters = root / 'ai-analysis/output-posters'
        poster = _derived_file(posters / (output_id + '.jpg'), root, posters)
        if poster:
            return poster
        # Until the output poster is ready, use an existing selected frame
        # from this project. Never open the original media in a list request.
        if shots is None:
            shots = self.shots(identity)
        for row in shots['shots']:
            if row['status'] == 'selected' and row['frames']:
                frame = row['frames'][len(row['frames']) // 2]
                return self.media(identity, 'frame', frame.rsplit('/', 1)[-1])
        return None

    def _safe_film_file(self, stored):
        if not isinstance(stored, str) or not stored:
            return None
        candidate = Path(stored)
        films_root = self.store.state_dir / 'films'
        for root in (films_root, films_root.resolve()):
            try:
                candidate.relative_to(root)
            except ValueError:
                continue
            found = safe_file(candidate, root)
            if found is not None:
                return found
        return None

    def _film_file(self, identity, version_id):
        from studio.roughcut import film_store
        try:
            record = film_store.show_film(
                self.store.state_dir,
                project_id=identity,
                version_id=version_id,
                include_stored_path=True,
            )
        except film_store.FilmStoreError as exc:
            if exc.status == 404 or exc.code in ('film_not_found', 'film_invalid'):
                return None
            raise ProjectStoreError('review_unreadable', '无法读取成片记录') from exc
        return self._safe_film_file(record.get('storedPath'))

    def _film_poster(self, film_path):
        poster = film_path.parent / 'poster.jpg'
        cached = safe_file(poster, film_path.parent)
        if cached is not None:
            return cached
        fd, staging = tempfile.mkstemp(dir=film_path.parent, suffix='.jpg')
        os.close(fd)
        try:
            for seek in ('1', '0'):
                proc = subprocess.run(
                    ['ffmpeg', '-v', 'error', '-y', '-ss', seek, '-i', str(film_path),
                     '-frames:v', '1', '-vf', 'scale=540:-2', staging],
                    capture_output=True,
                    check=False,
                    timeout=30,
                )
                if proc.returncode == 0 and Path(staging).is_file() and Path(staging).stat().st_size > 0:
                    os.replace(staging, poster)
                    return safe_file(poster, film_path.parent)
            return None
        except (OSError, subprocess.SubprocessError):
            return None
        finally:
            Path(staging).unlink(missing_ok=True)

    def media(self, identity, kind, identifier):
        if not re.fullmatch(r'[A-Za-z0-9_-]+', identifier):
            return None
        if kind in ('film', 'filmposter'):
            film_path = self._film_file(identity, identifier)
            if film_path is None:
                return None
            if kind == 'film':
                return film_path
            return self._film_poster(film_path)
        root = self.workspace(identity)
        folder = root / 'ai-analysis/shots'
        if kind in ('frame', 'shot'):
            document = self.evidence_document(folder) or {'shots': []}
            if not isinstance(document, dict) or not isinstance(document.get('shots'), list):
                raise ProjectStoreError('review_unreadable', '无法读取挑镜头结果')
            return self._shot_file(root, folder, self._evidence_index(folder, document), kind, identifier)
        if kind in ('output', 'poster'):
            for path in sorted((root / 'output').glob('v*/*.mp4')):
                if digest(path.relative_to(root).as_posix())[:24] == identifier and _derived_file(path, root, root / 'output'):
                    if kind == 'output':
                        return path
                    return self._poster(identity, root, identifier)
        if kind == 'photo':
            manifest = _manifest(root) or {'items': []}
            _manifest_summary(manifest)
            if not any(item.get('media_type', item.get('type')) == 'image' and digest(item)[:24] == identifier for item in manifest['items']):
                return None
            return safe_file(self.store.state_dir / 'media-previews' / (identity + '-' + identifier + '.jpg'), self.store.state_dir / 'media-previews')
        return None

    def music_audio(self, identifier):
        for track in self.music.list_tracks():
            if track['file_sha256'] == identifier:
                return safe_file(self.music.root / identifier / track['audio_file'], self.music.root / identifier)
        return None

    def asset_preview(self, asset):
        return safe_file(self.store.state_dir / 'media-previews' / (asset['asset_id'] + '.mp4'), self.store.state_dir / 'media-previews')

    def prepare_asset(self, asset):
        project = next((p for p in self.store.list_projects() if p['local_workspace']['connected']
                        and self.workspace(p['id']).name == asset['source_project']), None)
        if project is None:
            return
        root = self.workspace(project['id'])
        source = (root / asset['source_relative_path']).resolve()
        if not source.is_relative_to(root) or not source.is_file():
            return
        output = self.store.state_dir / 'media-previews' / (asset['asset_id'] + '.mp4')
        if output.exists():
            return
        output.parent.mkdir(parents=True, exist_ok=True)
        fd, staging = tempfile.mkstemp(dir=output.parent, suffix='.mp4')
        os.close(fd)
        try:
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(source), '-vf', 'scale=540:-2',
                            '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-movflags', '+faststart', staging], check=True, capture_output=True)
            os.replace(staging, output)
        finally:
            Path(staging).unlink(missing_ok=True)

    def prepare_posters(self, *, rebuild=False):
        from PIL import Image
        from pillow_heif import register_heif_opener
        register_heif_opener()
        for project in self.store.list_projects():
            if not project.get('local_workspace', {}).get('connected'):
                continue
            identity = project['id']; root = self.workspace(identity)
            for path in (root / 'output').glob('v*/*.mp4'):
                if not safe_file(path, root / 'output'):
                    continue
                out = root / 'ai-analysis/output-posters' / (digest(path.relative_to(root).as_posix())[:24] + '.jpg')
                if rebuild or not out.exists():
                    out.parent.mkdir(parents=True, exist_ok=True)
                    probe = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                                            '-of', 'default=noprint_wrappers=1:nokey=1', str(path)],
                                           check=True, capture_output=True, text=True)
                    duration = float(probe.stdout.strip())
                    if not math.isfinite(duration) or duration <= 0:
                        raise ProjectStoreError('review_unreadable', '无法读取成片时长')
                    fd, staging = tempfile.mkstemp(dir=out.parent, suffix='.jpg')
                    os.close(fd)
                    try:
                        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-ss', str(duration / 3), '-i', str(path),
                                        '-frames:v', '1', '-vf', 'scale=540:-2', staging], check=True, capture_output=True)
                        os.replace(staging, out)
                    finally:
                        Path(staging).unlink(missing_ok=True)
            manifest = read_json(root / 'ai-analysis/media-manifest.json', optional=True)
            if not manifest:
                continue
            for item in manifest['items']:
                if item.get('media_type', item.get('type')) != 'image':
                    continue
                source = root / (item.get('relative_path') or item.get('path') or '')
                if not source.is_file() or not source.resolve().is_relative_to(root):
                    continue
                out = self.store.state_dir / 'media-previews' / (identity + '-' + digest(item)[:24] + '.jpg')
                if not out.exists():
                    out.parent.mkdir(parents=True, exist_ok=True)
                    with Image.open(source) as image:
                        image.thumbnail((540, 540)); image.convert('RGB').save(out)
                break

"""Freeze project-local inputs and compare binding generations before delivery."""
from __future__ import annotations

import json
import re
from pathlib import Path

from scripts.constants import VIDEO_SUFFIXES
from scripts.media import file_sha256, stable_json_hash, write_json_atomic
from studio.constants import ASSET_LIBRARY_DIRNAME
from studio.direct.handoff_contract import local_file


class SelectionError(RuntimeError, ValueError):
    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.message = message
        self.status = 409 if code in ('video_identity_stale', 'video_selection_expired') else 422


def binding_ref(binding):
    if binding is None:
        return None
    return {key: binding[key] for key in ('bindingId', 'bindingGeneration')}


def check_expected(expected, current):
    if (expected != binding_ref(current)
            or (expected is not None and type(expected['bindingGeneration']) is not int)):
        raise SelectionError('video_identity_stale')


class BindingHistory:
    """One atomic receipt history per device, account and work. Call under the selection lock."""

    def __init__(self, root, request, device_id):
        scope = [device_id, request['public_account_id'], request['public_variant_id']]
        self.path = root / 'bindings' / (stable_json_hash(scope) + '.json')
        try:
            if self.path.is_symlink():
                raise ValueError('linked receipt')
            self.records = json.loads(self.path.read_text(encoding='utf-8'))
            if not isinstance(self.records, dict) or not self.records:
                raise ValueError('invalid binding history')
            self.receipts = {key: record['binding'] for key, record in self.records.items()}
            for row in self.receipts.values():
                if (not isinstance(row, dict) or not re.fullmatch(r'[A-Za-z0-9_-]{8,160}', row['bindingId'])
                        or not re.fullmatch(r'[A-Za-z0-9_-]{8,160}', row['projectId'])
                        or not re.fullmatch(r'sha256:[0-9a-f]{64}', row['sourceDigest'])
                        or any(type(row[k]) is not int or row[k] < 1 for k in ('projectRevision', 'bindingGeneration'))):
                    raise ValueError('invalid binding')
            generations = {r['bindingGeneration'] for r in self.receipts.values()}
            if len(generations) != len(self.receipts):
                raise ValueError('duplicate binding generation')
        except FileNotFoundError:
            self.records = {}
            self.receipts = {}
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise SelectionError('video_selection_store_invalid') from exc
        latest = max(self.records.values(), key=lambda r: r['binding']['bindingGeneration'], default=None)
        self.current = latest['binding'] if latest else None
        self.job_id = latest.get('jobId') if latest else None
        if latest and (not isinstance(self.job_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', self.job_id)):
            raise SelectionError('video_selection_store_invalid')

    def check(self, request_id, expected, binding):
        if request_id in self.receipts:
            if binding != self.receipts[request_id] or binding != self.current:
                raise SelectionError('video_identity_stale')
            return
        check_expected(expected, self.current)
        if self.current and (
                binding['projectId'] != self.current['projectId']
                or binding['projectRevision'] <= self.current['projectRevision']
                or binding['bindingGeneration'] != self.current['bindingGeneration'] + 1
                or any(binding['bindingId'] == old['bindingId'] for old in self.receipts.values())):
            raise SelectionError('video_identity_stale')

    def commit(self, request_id, binding, job_id):
        if self.job_id != job_id or request_id not in self.receipts:
            record = dict(binding=binding, jobId=job_id)
            write_json_atomic(self.path, {**self.records, request_id: record}, random_temp=True, fsync=True)


def _assets(state_dir):
    from intake.asset_library_index import AssetIndexError, INDEX_NAME, load_index
    try:
        index = load_index(state_dir / ASSET_LIBRARY_DIRNAME / INDEX_NAME)
    except AssetIndexError as exc:
        raise SelectionError('video_selection_store_invalid') from exc
    return {(asset['assetId'], version['version']): version['sha256']
            for asset in index['assets'] for version in asset['versions']}


def _digest(root, ref):
    path = local_file(root, ref)
    if path is None or path != root / ref or not path.stat().st_size:
        raise SelectionError('video_source_unavailable')
    return file_sha256(path)


def _take(item, root, assets, digests):
    item = {'ref': item} if isinstance(item, str) else item
    if (not isinstance(item, dict) or not isinstance(item.get('ref'), str)
            or Path(item['ref']).suffix.lower() not in VIDEO_SUFFIXES
            or item.keys() - {'ref', 'assetId', 'version', 'sha256', 'startMs', 'endMs'}):
        raise SelectionError('video_source_unavailable')
    if 'startMs' in item or 'endMs' in item:
        start, end = item.get('startMs'), item.get('endMs')
        if type(start) is not int or type(end) is not int or not 0 <= start < end:
            raise SelectionError('video_source_unavailable')
    ref = item['ref']
    if ref not in digests:
        digests[ref] = _digest(root, ref)
    digest = digests[ref]
    if 'assetId' in item or 'version' in item:
        if (not isinstance(item.get('assetId'), str) or type(item.get('version')) is not int
                or assets.get((item['assetId'], item['version'])) != digest):
            raise SelectionError('video_identity_stale')
    if item.get('sha256', digest) != digest:
        raise SelectionError('video_identity_stale')
    return dict(item, sha256=digest)


def freeze_selection(project_root: Path, takes=None, *, state_dir=None):
    """Only an unambiguous legacy workspace may omit the ordered list of copies."""
    try:
        files = [p for p in project_root.iterdir() if p.is_file()]
        if takes is None:
            takes = [p.name for p in files if p.suffix.lower() in VIDEO_SUFFIXES]
            if len(takes) != 1:
                raise SelectionError('video_source_unavailable')
        if not isinstance(takes, list):
            raise SelectionError('video_source_unavailable')
        indexed = any(isinstance(t, dict) and 'assetId' in t for t in takes)
        assets = _assets(state_dir) if indexed and state_dir is not None else {}
        digests = {}
        ordered = [_take(t, project_root, assets, digests) for t in takes]
        subtitles = [p.name for p in files if p.suffix.lower() == '.srt']
        if len(subtitles) > 1:
            raise SelectionError('video_source_unavailable')
        extras = {'subtitles': subtitles[0]} if subtitles else {}
        suggestions = 'ai-analysis/edit_suggestions.json'
        if (project_root / suggestions).is_file():
            extras['suggestions_path'] = suggestions
        hashes = {name: _digest(project_root, ref) for name, ref in extras.items()}
    except FileNotFoundError as exc:
        raise SelectionError('video_source_unavailable') from exc
    except OSError as exc:
        raise SelectionError('video_source_unreadable') from exc
    sources = dict(takes=ordered, extras=extras, hashes=hashes)
    return dict(sources, sourceDigest='sha256:' + stable_json_hash(sources))


def source_plan(project_root: Path, takes=None, *, state_dir=None, frozen=None):
    """Re-hash copies in selection order. Keep ranges for the multi-take handoff consumer."""
    current = freeze_selection(project_root, takes, state_dir=state_dir)
    if frozen is not None and current != frozen:
        raise SelectionError('video_identity_stale')
    refs = [take['ref'] for take in current['takes']]
    kwargs = {'output_dir': '$output_root'}
    if refs:
        kwargs['source'] = {'local_ref': refs[0]}
    for name, ref in current['extras'].items():
        kwargs[name] = {'local_ref': ref}
        if name == 'subtitles':
            refs.append(ref)
    step = {'action': 'editor', 'function': 'render', 'kwargs': kwargs}
    # Agent steps have a closed schema. Ranges live in the committed handoff event.
    return refs, [step]

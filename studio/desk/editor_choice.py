"""Studio's per-project preference, shared by the desk hook and the selection port."""
from __future__ import annotations

import hashlib
from pathlib import Path

from scripts.media import write_json_atomic
from studio.constants import SETTINGS_DIRNAME
from studio.desk.jobs import _locked
from studio.project_store import ProjectStoreError


def editor_choice(store, project_id: str, value=None, *, created=False, require_saved=False):
    """Initialize only a missing choice. Reading a damaged choice must never replace it."""
    from edit_backends.registry import BACKENDS, local_editor_choice

    folder = Path(store.state_dir) / SETTINGS_DIRNAME / 'video-editors'
    path = folder / (hashlib.sha256(project_id.encode()).hexdigest() + '.json')
    with _locked(folder):
        try:
            if path.is_symlink():
                raise ValueError('linked editor choice')
            try:
                path.stat()
            except FileNotFoundError:
                if require_saved:
                    raise ProjectStoreError('revision_conflict', '剪辑软件选择已变化')
                current = dict(editor='concat' if created else 'otio_kdenlive', method='external', revision=1)
                initialize = True
            else:
                current = local_editor_choice(store.state_dir, project_id)
                if current is None:
                    raise ValueError('missing editor choice')
                current.setdefault('method', 'external')
                initialize = False
        except ProjectStoreError:
            raise
        except (AttributeError, TypeError, ValueError, OSError) as exc:
            raise ProjectStoreError('editor_choice_unreadable', '无法读取本机记录') from exc
        if value is not None:
            if (not isinstance(value, dict) or not isinstance(value.get('editor'), str)
                    or value['editor'] not in BACKENDS
                    or value.get('method', current['method']) not in ('external', 'guide', 'self')):
                raise ProjectStoreError('editor_invalid', '剪辑软件选择无效')
            if type(value.get('revision')) is not int or value['revision'] != current['revision']:
                raise ProjectStoreError('revision_conflict', '剪辑软件选择已变化')
            current = dict(editor=value['editor'], method=value.get('method', current['method']),
                           revision=current['revision'] + 1)
        if initialize or value is not None:
            write_json_atomic(path, current, random_temp=True, fsync=True)
        return current

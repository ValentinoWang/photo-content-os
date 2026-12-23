"""Shared project record helpers without Studio business dependencies."""
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re


@dataclass
class ProjectStoreError(ValueError):
    code: str
    message: str
    def __str__(self) -> str: return f"{self.code}: {self.message}"


def read_json(path, *, optional=False):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except FileNotFoundError:
        if optional and not Path(path).is_symlink():
            return None
        raise ProjectStoreError('review_unreadable', '无法读取本机记录')
    except (OSError, ValueError, UnicodeError) as exc:
        raise ProjectStoreError('review_unreadable', '无法读取本机记录') from exc


def manifest_summary(manifest):
    """Count videos and photos and index capture times in one pass."""
    if manifest is None:
        return dict(videos=0, photos=0), {}
    if (not isinstance(manifest, dict) or not isinstance(manifest.get('items'), list)
            or any(not isinstance(item, dict) for item in manifest['items'])):
        raise ProjectStoreError('review_unreadable', '无法读取素材清单')
    counts = dict(videos=0, photos=0)
    captures = {}
    for item in manifest['items']:
        kind = item.get('media_type', item.get('type'))
        counts['videos'] += kind == 'video'
        counts['photos'] += kind == 'image'
        captures[item.get('relative_path')] = item.get('created_at')
    return counts, captures


def media_counts(root, *, manifest=...):
    if manifest is ...:
        manifest = read_json(root / 'ai-analysis/media-manifest.json', optional=True)
    return manifest_summary(manifest)[0]


def piece_display_name(title):
    """The catalog owns display names; every browser surface consumes this projection."""
    match = re.match(r'^(\d{4})(\d{2})(\d{2})_(.*)$', title)
    if not match:
        return dict(title=title.replace('_', ' · '), date=None)
    year, month, day, name = match.groups()
    try:
        date = datetime(int(year), int(month), int(day))
    except ValueError as exc:
        raise ProjectStoreError('review_unreadable', '无法读取作品日期') from exc
    return dict(title=name.replace('_', ' · '), date=f'{date.year}/{date.month}/{date.day}')



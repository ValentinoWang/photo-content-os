"""Finite page and music-link kinds retain their published values."""

import sys
from pathlib import Path
from typing import get_args, get_type_hints

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from constants import PAGE_SPECS_BY_ID, PageSpec
from music_library.links import Link, parse_link
from qa.capture_nfd_gallery import build_manifest_record


@pytest.mark.parametrize('page_id,kind', [
    ('studio-home', '页面'),
    ('studio-project-detail', '子页面'),
])
def test_page_kind_is_preserved_in_manifest(page_id, kind):
    spec = PAGE_SPECS_BY_ID[page_id]
    record = build_manifest_record(
        spec, relative_file='page.png', width=390, height=900,
        scroll_height=900, sha256_hex='a' * 64, captured_at='2026-12-07T00:00:00Z',
    )
    assert spec.kind == record['kind'] == kind
    assert kind in get_args(get_type_hints(PageSpec)['kind'])


@pytest.mark.parametrize('text,platform,kind,identity,url', [
    ('https://music.163.com/song?id=123', 'netease', 'song', '123', 'https://music.163.com/song?id=123'),
    ('https://163cn.tv/abc/', 'netease', 'share', None, 'https://163cn.tv/abc'),
    ('https://www.douyin.com/music/123', 'douyin', 'music', '123', 'https://www.douyin.com/music/123'),
    ('https://www.iesdouyin.com/share/video/123/', 'douyin', 'video', '123', 'https://www.douyin.com/video/123'),
    ('https://www.iesdouyin.com/share/note/123/', 'douyin', 'note', '123', 'https://www.douyin.com/note/123'),
])
def test_link_kind_preserves_parsing_and_key(text, platform, kind, identity, url):
    link = parse_link(text)
    assert link == Link(platform, kind, identity, url)
    assert link.key == f'{platform}:{kind}:{identity or url}'
    assert kind in get_args(get_type_hints(Link)['kind'])

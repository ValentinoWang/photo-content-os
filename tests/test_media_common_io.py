from datetime import datetime, timezone
from pathlib import Path
import sys
import json
import os
import pytest
import time
import builtins
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

import media
from legacy_jianying import jianying_roughcut
from media_ops import media_project_selection


def test_time_entry_points_preserve_local_and_utc_types(monkeypatch):
    class FixedDatetime:
        @staticmethod
        def now(tz=None):
            if tz is None:
                return datetime(2026, 11, 28, 1, 2, 3)
            assert tz is timezone.utc
            return datetime(2026, 11, 28, 1, 2, 3, 456789, tzinfo=tz)

    monkeypatch.setattr(media, 'datetime', FixedDatetime)
    assert jianying_roughcut.now_compact() == '20261128_090203'
    assert media_project_selection._now() == datetime(2026, 11, 28, 1, 2, 3, 456789, tzinfo=timezone.utc)


@pytest.mark.parametrize('host_tz', ['UTC', 'America/New_York', 'Asia/Shanghai'])
@pytest.mark.parametrize('instant,expected', [
    (datetime(2026, 1, 1, 15, 59, 59, tzinfo=timezone.utc), '20260101_235959'),
    (datetime(2026, 1, 1, 16, 0, 0, tzinfo=timezone.utc), '20260102_000000'),
    (datetime(2026, 1, 2, 0, 0, 0, tzinfo=timezone.utc), '20260102_080000'),
])
def test_compact_time_uses_shanghai_independent_of_host(monkeypatch, host_tz, instant, expected):
    class FixedDatetime:
        @staticmethod
        def now(tz):
            assert tz is timezone.utc
            return instant
    monkeypatch.setattr(media, 'datetime', FixedDatetime)
    previous_tz = os.environ.get('TZ')
    monkeypatch.setenv('TZ', host_tz)
    time.tzset()
    try:
        assert media.local_now_compact() == expected
    finally:
        if previous_tz is None:
            monkeypatch.delenv('TZ', raising=False)
        else:
            monkeypatch.setenv('TZ', previous_tz)
        time.tzset()


def test_still_preview_success_and_sips_fallback(tmp_path, monkeypatch):
    from PIL import Image
    source = tmp_path / 'input.png'
    Image.new('RGB', (4, 4), 'red').save(source)
    monkeypatch.setattr(media.shutil, 'which', lambda name: '/sips')
    monkeypatch.setattr(media.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=1))
    output = media.extract_still_frame_preview(source, tmp_path)[0]
    with Image.open(output) as image:
        assert image.format == 'JPEG'
    def sips_success(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b'new preview')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(media.subprocess, 'run', sips_success)
    assert media.extract_still_frame_preview(source, tmp_path) == [output]
    assert output.read_bytes() == b'new preview'


def test_still_preview_failures_do_not_return_stale_output(tmp_path, monkeypatch):
    source = tmp_path / 'broken.png'
    source.write_bytes(b'not an image')
    old = tmp_path / 'frame_0001_image.jpg'
    old.write_bytes(b'old')
    monkeypatch.setattr(media.shutil, 'which', lambda name: None)
    with pytest.raises(media.StillPreviewError, match='read or decode'):
        media.extract_still_frame_preview(source, tmp_path)
    assert old.read_bytes() == b'old'
    original_import = builtins.__import__
    def missing_pillow(name, *args, **kwargs):
        if name == 'PIL':
            raise ImportError('unavailable')
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', missing_pillow)
    with pytest.raises(media.StillPreviewError, match='Pillow unavailable'):
        media.extract_still_frame_preview(source, tmp_path)


def test_still_preview_write_failure_and_callers_propagate(tmp_path, monkeypatch):
    from PIL import Image
    from media_ops import rename_media_file
    from intake import plan_additions_merge
    source = tmp_path / 'input.png'
    Image.new('RGB', (4, 4)).save(source)
    monkeypatch.setattr(media.shutil, 'which', lambda name: None)
    def fail_save(*args, **kwargs):
        raise PermissionError('denied')
    monkeypatch.setattr(Image.Image, 'save', fail_save)
    with pytest.raises(media.StillPreviewError, match='write failed'):
        media.extract_still_frame_preview(source, tmp_path)
    with pytest.raises(media.StillPreviewError):
        rename_media_file.extract_content_frames(tmp_path, source)
    with pytest.raises(media.StillPreviewError):
        plan_additions_merge.visual_media_classification(source, tmp_path, {'media_type': 'image', 'media_id': 'sample'})
    assert plan_additions_merge.visual_media_classification(source, tmp_path, {'media_type': 'other'})['frames'] == []


def test_shared_writers_support_format_random_name_fsync_and_mode(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(os, 'fsync', lambda fd: calls.append(fd))
    path = tmp_path / 'nested' / 'value.json'
    media.write_json_atomic(path, {'中文': 1}, random_temp=True,
        temp_prefix='.value.', temp_suffix='.tmp', fsync=True, mode=0o600,
        cleanup='always', ensure_ascii=True, sort_keys=True)
    assert path.read_bytes() == b'{\n  "\\u4e2d\\u6587": 1\n}\n'
    assert path.stat().st_mode & 0o777 == 0o600
    assert len(calls) == 1
    assert list(path.parent.iterdir()) == [path]
    media.write_text_atomic(path, '文字', hidden_temp=True)
    assert path.read_text(encoding='utf-8') == '文字'
    media.write_bytes_atomic(path, b'\x00\xff', random_temp=True, cleanup='always')
    assert path.read_bytes() == b'\x00\xff'
    media.write_json_atomic(path, {'中文': 1}, atomic=False)
    assert path.read_text(encoding='utf-8') == json.dumps({'中文': 1}, ensure_ascii=False, indent=2) + '\n'
    jianying_roughcut.write_json(path, {'中文': 1})
    assert path.read_text(encoding='utf-8') == json.dumps({'中文': 1}, ensure_ascii=False, indent=2) + '\n'


def test_shared_writer_preserves_destination_and_selected_cleanup_on_failure(tmp_path):
    path = tmp_path / 'state.json'
    path.write_bytes(b'old')
    with pytest.raises(ValueError):
        media.write_json_atomic(path, {'bad': float('nan')}, allow_nan=False,
                                       random_temp=True, cleanup='always')
    assert path.read_bytes() == b'old'
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize('policy,remaining', [('never', 1), ('write_error', 0), ('replace_error', 1), ('error', 0)])
def test_random_temp_cleanup_when_serialization_fails(tmp_path, policy, remaining):
    with pytest.raises(TypeError):
        media.write_json_atomic(tmp_path / 'state.json', {'bad': object()},
                                       random_temp=True, cleanup=policy)
    assert len(list(tmp_path.iterdir())) == remaining


@pytest.mark.parametrize('policy,remaining', [('never', 1), ('write_error', 1), ('replace_error', 0), ('error', 0)])
def test_random_temp_cleanup_when_replace_fails(tmp_path, monkeypatch, policy, remaining):
    def fail(*args):
        raise OSError('replace failed')
    monkeypatch.setattr(os, 'replace', fail)
    with pytest.raises(OSError, match='replace failed'):
        media.write_bytes_atomic(tmp_path / 'state', b'data', random_temp=True, cleanup=policy)
    assert len(list(tmp_path.iterdir())) == remaining


def test_budget_storage_wraps_replace_failure_and_keeps_old_state(tmp_path, monkeypatch):
    from studio.settings.analysis_budget import AnalysisBudgetError, AnalysisBudgetStore
    store = AnalysisBudgetStore(tmp_path)
    store._atomic_write({'old': True})
    old = store.path.read_bytes()
    def fail(*args):
        raise OSError('replace failed')
    monkeypatch.setattr(os, 'replace', fail)
    with pytest.raises(AnalysisBudgetError) as exc:
        store._atomic_write({'new': True})
    assert exc.value.code == 'analysis_budget_unavailable'
    assert store.path.read_bytes() == old
    assert list(tmp_path.iterdir()) == [store.path]


def test_json_callers_keep_direct_and_cache_behavior(tmp_path):
    from music_library.cache import write_json as cache_write
    from creative.review_output_video import write_metrics_json

    path = tmp_path / 'data.json'
    for writer in (jianying_roughcut.write_json, write_metrics_json, cache_write):
        writer(path, {'中文': 3})
        expected = json.dumps({'中文': 3}, ensure_ascii=False, indent=2)
        assert path.read_text(encoding='utf-8') == expected + ('' if writer is cache_write else '\n')
    with pytest.raises(ValueError):
        cache_write(path, {'bad': float('nan')})
    assert json.loads(path.read_text(encoding='utf-8')) == {'中文': 3}
    assert not path.with_suffix('.tmp').exists()


def test_budget_store_serializes_concurrent_updates_and_rejects_stale_or_nonfinite(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from studio.settings.analysis_budget import AnalysisBudgetError, AnalysisBudgetStore, DEFAULT_BUDGET

    store_a = AnalysisBudgetStore(tmp_path)
    store_b = AnalysisBudgetStore(tmp_path)
    bad = dict(DEFAULT_BUDGET, max_audio_minutes=float('nan'))
    with pytest.raises(AnalysisBudgetError) as exc:
        store_a.update(bad, expected_revision=1)
    assert exc.value.code == 'analysis_budget_invalid'
    assert not store_a.path.exists()

    def attempt(pair):
        store, preview = pair
        return store.update(dict(DEFAULT_BUDGET, max_preview_assets=preview), expected_revision=1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt, (store_a, 70)), pool.submit(attempt, (store_b, 80))]
        outcomes = []
        errors = []
        for fut in futures:
            try:
                outcomes.append(fut.result())
            except AnalysisBudgetError as err:
                errors.append(err.code)

    assert len(outcomes) == 1
    assert errors == ['revision_conflict']
    reloaded = AnalysisBudgetStore(tmp_path).load()
    assert reloaded['revision'] == 2
    assert reloaded['budget'] == outcomes[0]['budget']
    assert list(tmp_path.iterdir()) == [store_a.path]

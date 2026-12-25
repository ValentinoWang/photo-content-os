"""Synthetic negative cases for shot selection; no network or model weights."""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from pipeline.shot_quality import frame_metrics, motion_metrics, split_long_scene
from pipeline.select_shots import (DEFAULT_CONFIG, apply_quality, deduplicate, validate_model_answer,
                          run_selection, make_sheets)
from pipeline.select_shots import progress, write_json


def test_progress_and_atomic_json_keep_existing_encoding_and_fail_closed(tmp_path):
    path = tmp_path / 'shots.json'
    write_json(path, {'名称': 1})
    assert path.read_text() == '{\n  "名称": 1\n}\n'
    with pytest.raises(ValueError):
        write_json(path, {'bad': float('nan')})
    assert json.loads(path.read_text()) == {'名称': 1}
    (tmp_path / 'progress.json').write_text('{"prior": "值"}')
    progress(tmp_path, 'select', 1, 2)
    assert json.loads((tmp_path / 'progress.json').read_text()) == {
        'prior': '值', 'status': 'running', 'phase': 'select', 'completed': 1, 'total': 2}


@pytest.fixture(scope='module')
def clips(tmp_path_factory):
    root = tmp_path_factory.mktemp('synthetic-shots')
    filters = {
        'sharp': 'testsrc2=size=320x240:rate=12:duration=3',
        'blur': 'testsrc2=size=320x240:rate=12:duration=3,gblur=sigma=12',
        'white': 'color=white:size=320x240:rate=12:duration=3',
        'pan': "testsrc2=size=420x340:rate=12:duration=3,loop=loop=-1:size=1:start=0,trim=duration=3,crop=320:240:x='30+t*12':y=40",
        'shake': "testsrc2=size=420x340:rate=12:duration=3,loop=loop=-1:size=1:start=0,trim=duration=3,crop=320:240:x='24+32*random(42)':y='24+32*random(23)'",
    }
    for name, source in filters.items():
        subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',source,
                        '-c:v','libx264','-threads','1',str(root/f'{name}.mp4')], check=True)
    return root


def test_blurred_and_overexposed_are_rejected(clips):
    import cv2
    def read(name):
        cap=cv2.VideoCapture(str(clips/f'{name}.mp4'))
        ok, frame=cap.read(); cap.release(); assert ok
        return frame_metrics(frame, DEFAULT_CONFIG)
    sharp,blur,white=map(read,['sharp','blur','white'])
    assert blur['blur_variance'] < sharp['blur_variance'] * .4
    row={'kind':'video','duration_sec':3,'metrics':blur,'unknown_reasons':[], 'rejection_reasons':[]}
    apply_quality(row,sharp['blur_variance'],DEFAULT_CONFIG)
    assert 'blur' in row['rejection_reasons']
    row.update(metrics=white,rejection_reasons=[])
    apply_quality(row,sharp['blur_variance'],DEFAULT_CONFIG)
    assert 'all_white' in row['rejection_reasons']


def test_shake_distinct_from_smooth_pan(clips):
    import cv2
    results={}
    for name in ['pan','shake']:
        cap=cv2.VideoCapture(str(clips/f'{name}.mp4')); frames=[]
        while True:
            ok,f=cap.read()
            if not ok: break
            frames.append(f)
        cap.release()
        results[name]=motion_metrics(frames,12,DEFAULT_CONFIG)
    assert results['pan']['shake_high_frequency'] < DEFAULT_CONFIG['shake_threshold']
    assert results['shake']['shake_high_frequency'] > DEFAULT_CONFIG['shake_threshold']


def test_unknown_never_becomes_selected(tmp_path,monkeypatch):
    monkeypatch.setenv('LOCAL_MEDIA_ROOT',str(tmp_path))
    project=tmp_path/'project'; project.mkdir()
    (project/'broken.mp4').write_bytes(b'not a video')
    doc=run_selection(project,skip_llm=True,aesthetic_model='none')
    assert doc['shots'][0]['status']=='unknown'
    assert doc['shots'][0]['metrics']['blur_variance'] is None
    assert doc['shots'][0]['unknown_reasons']
    assert doc['hook_candidates']==[]


def test_partial_frame_read_is_unknown(clips,tmp_path,monkeypatch):
    import pipeline.select_shots as selector
    monkeypatch.setenv('LOCAL_MEDIA_ROOT',str(tmp_path))
    project=tmp_path/'p'; project.mkdir()
    import shutil
    shutil.copyfile(clips/'sharp.mp4',project/'clip.mp4')
    real=selector.read_frame
    monkeypatch.setattr(selector,'read_frame',lambda p,t,c: None if t>1 else real(p,t,c))
    doc=run_selection(project,skip_llm=True,aesthetic_model='none')
    assert all(r['status']=='unknown' for r in doc['shots'])
    assert any('frame' in e for r in doc['shots'] for e in r['unknown_reasons'])


def test_similar_shots_reuse_hash_groups(tmp_path,clips):
    import cv2
    cap=cv2.VideoCapture(str(clips/'sharp.mp4')); ok,f=cap.read(); cap.release(); assert ok
    rows=[]
    for i,score in enumerate([5.,7.]):
        p=tmp_path/f'{i}.jpg'; cv2.imwrite(str(p),f)
        rows.append({'id':f'S{i}','scene':'same','frames':[p.name], 'status':'usable',
                     'total_score':score,'duplicate_group':None,'duplicate_of':None,
                     'rejection_reasons':[]})
    deduplicate(rows,tmp_path,DEFAULT_CONFIG)
    assert rows[0]['duplicate_group']==rows[1]['duplicate_group']
    assert rows[0]['duplicate_of']=='S1'
    assert rows[0]['status']=='unused'
    assert rows[1]['status']=='usable'


def test_hallucinated_and_missing_ids_fail():
    with pytest.raises(ValueError,match='编号'):
        validate_model_answer({'decisions':[{'id':'S999','decision':'精选','reason':'好','has_title_or_sticker':False,'has_watermark':False,'has_occlusion':False}]}, {'S1'})
    with pytest.raises(ValueError):
        validate_model_answer({'decisions':[]},{'S1'})
    with pytest.raises(ValueError):
        validate_model_answer({'decisions':[{'id':'S1','decision':'精选','reason':''}]},{'S1'})


def test_long_scene_motion_boundaries():
    segments=split_long_scene(0,21,[(i/12,10. if i==54 else 0.) for i in range(252)],DEFAULT_CONFIG)
    assert segments[0][0]==0 and segments[-1][1]==21
    assert all(2<=b-a<=6 for a,b in segments)
    assert any(abs(b-4.5)<.1 for a,b in segments)
    assert all(a[1]==b[0] for a,b in zip(segments,segments[1:]))


def test_photos_have_no_motion_and_skip_llm_is_offline(tmp_path,monkeypatch):
    import pipeline.select_shots as selector
    from PIL import Image
    monkeypatch.setenv('LOCAL_MEDIA_ROOT',str(tmp_path))
    project=tmp_path/'p'; project.mkdir()
    rng=np.random.default_rng(4)
    Image.fromarray(rng.integers(0,255,(120,160,3),dtype=np.uint8)).save(project/'photo.png')
    monkeypatch.setattr(selector,'generate_text',lambda **kw:pytest.fail('network forbidden'))
    doc=run_selection(project,skip_llm=True,aesthetic_model='none')
    row=doc['shots'][0]
    assert row['kind']=='photo' and row['start_sec'] is None
    assert row['metrics']['blur_variance'] is not None
    assert row['metrics']['shake_high_frequency'] is None
    assert row['metrics']['motion_mean'] is None
    assert doc['model_calls']==[] and doc['run_status']=='local_only'


def test_sample_is_directory_balanced_and_derived_excluded(tmp_path):
    from pipeline.select_shots import discover_media
    for dirname in ['travel','sports','selfie','ai-analysis','output','raw-vault','draft-project']:
        folder=tmp_path/dirname; folder.mkdir()
        for index in range(4):
            (folder/f'{index}.mp4').touch()
    files,counts=discover_media(tmp_path,3,0)
    assert {p.parent.name for _,p in files}=={'travel','sports','selfie'}
    assert counts['video']==12


def test_project_escape_and_empty_batch_fail(tmp_path,monkeypatch):
    from pipeline.select_shots import resolve_project,discover_media
    monkeypatch.setenv('LOCAL_MEDIA_ROOT',str(tmp_path/'allowed'))
    with pytest.raises(ValueError):resolve_project(tmp_path)
    with pytest.raises(ValueError):discover_media(tmp_path,0,0)


def test_schema_refuses_unknown_selected():
    from pipeline.select_shots import validate_document
    from jsonschema import Draft202012Validator
    schema=json.loads((Path(__file__).resolve().parents[1]/'schemas/shots.schema.json').read_text())
    row_schema=schema['properties']['shots']['items']
    from pipeline.select_shots import empty_row
    row=empty_row('S0123456789','photo','scene/x.jpg')
    row.update(status='selected',model_decision='精选',unknown_reasons=['cannot_read'])
    assert list(Draft202012Validator(row_schema).iter_errors(row))


def fake_scores(rows,*args,**kwargs):
    for row in rows:
        n=len(row['frames'])
        row['aesthetic']={'model':'offline-test-double','score':7. if n else None,
                          'frame_scores':[7.]*n,'frame_seconds':[0.]*n}
    return {'name':'offline-test-double'},[]


def test_two_videos_pipeline_keeps_one_and_preserves_sources(clips,tmp_path,monkeypatch):
    import pipeline.select_shots as selector
    import shutil,hashlib
    monkeypatch.setenv('LOCAL_MEDIA_ROOT',str(tmp_path))
    project=tmp_path/'p'; project.mkdir()
    for name in ['a.mp4','b.mp4']:shutil.copyfile(clips/'pan.mp4',project/name)
    before={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in project.iterdir()}
    monkeypatch.setattr(selector,'score_aesthetics',fake_scores)
    doc=run_selection(project,skip_llm=True)
    assert len(doc['shots'])==2
    assert sum(r['status']=='usable' for r in doc['shots'])==1
    assert sum(r['duplicate_of'] is not None for r in doc['shots'])==1
    for name,digest in before.items():assert hashlib.sha256((project/name).read_bytes()).hexdigest()==digest
    assert all(not Path(r['source_relative_path']).is_absolute() for r in doc['shots'])


def test_llm_receives_images_medium_and_checks_ids(clips,tmp_path,monkeypatch):
    import pipeline.select_shots as selector
    import shutil
    monkeypatch.setenv('LOCAL_MEDIA_ROOT',str(tmp_path))
    project=tmp_path/'p'; project.mkdir()
    shutil.copyfile(clips/'pan.mp4',project/'a.mp4')
    monkeypatch.setattr(selector,'score_aesthetics',fake_scores)
    calls=[]
    def answer(**kwargs):
        calls.append(kwargs)
        assert kwargs['reasoning_effort']=='medium'
        assert kwargs['image_paths'] and all(p.is_file() for p in kwargs['image_paths'])
        return json.dumps({'decisions':[{'id':'S999','decision':'精选','reason':'bad reference','has_title_or_sticker':False,'has_watermark':False,'has_occlusion':False}]})
    monkeypatch.setattr(selector,'generate_text',answer)
    with pytest.raises(ValueError,match='不存在的编号'):run_selection(project)
    assert len(calls)==1
    doc=json.loads((project/'ai-analysis/shots/shots.json').read_text())
    assert doc['run_status']=='failed'
    assert not any(r['status']=='selected' for r in doc['shots'])
    assert doc['model_calls'][0]['status']=='invalid_answer'


def test_scene_detection_and_long_split_real_ffmpeg(tmp_path,monkeypatch):
    import pipeline.select_shots as selector
    monkeypatch.setenv('LOCAL_MEDIA_ROOT',str(tmp_path))
    project=tmp_path/'p';project.mkdir()
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',
        'testsrc2=size=320x240:rate=12:duration=12',
        '-vf','loop=loop=-1:size=1:start=0,trim=duration=12',
        '-c:v','libx264','-threads','1',str(project/'long.mp4')],check=True)
    monkeypatch.setattr(selector,'score_aesthetics',fake_scores)
    doc=run_selection(project,skip_llm=True)
    rows=doc['shots']
    assert len(rows)>=2
    assert all(2<=r['duration_sec']<=6 for r in rows)
    assert rows[0]['start_sec']==0 and abs(rows[-1]['end_sec']-12)<.1
    assert all(len(r['frame_measurements'])==3 for r in rows)


def _make_video(path: Path, duration: float, *, color_expr: str | None = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    source = color_expr or f'testsrc2=size=320x240:rate=12:duration={duration}'
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',source,
                    '-c:v','libx264','-threads','1',str(path)],check=True)


def _sha256(path: Path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_used_inputs_only_reads_selected_ranges_and_counts_missing(tmp_path, monkeypatch):
    import pipeline.select_shots as selector
    from intake.project_usage import UsageUnreadable

    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(tmp_path))
    project = tmp_path / 'work'
    project.mkdir()
    v1 = project / 'clips/used.mp4'
    v2 = project / 'clips/unused_a.mp4'
    v3 = project / 'clips/unused_b.mp4'
    _make_video(v1, 10)
    _make_video(v2, 4)
    _make_video(v3, 4)

    usage_path = project / 'ai-analysis/material-usage.json'
    usage_path.parent.mkdir(parents=True, exist_ok=True)
    # Empty manifest -> must raise explicit message.
    usage_path.write_text(json.dumps({
        'schema_version': 1, 'revision': 0, 'updated_at': None, 'items': []
    }), encoding='utf-8')
    with pytest.raises(ValueError, match='还没放素材进来'):
        selector.discover_media(project)

    # Corrupt manifest -> must stop with UsageUnreadable.
    usage_path.write_text('{bad json', encoding='utf-8')
    with pytest.raises(UsageUnreadable):
        selector.discover_media(project)

    # Valid manifest: 1 video with 2 ranges + 1 missing file.
    missing_sha = 'a' * 64
    usage_path.write_text(json.dumps({
        'schema_version': 1, 'revision': 1, 'updated_at': '2026-01-01T00:00:00Z',
        'items': [
            {
                'assetId': 'asset-used-1',
                'sha256': _sha256(v1),
                'size': v1.stat().st_size,
                'relPath': 'clips/used.mp4',
                'ranges': [{'startMs': 1000, 'endMs': 4000}, {'startMs': 6000, 'endMs': 9000}],
                'receiptIds': ['r1'],
            },
            {
                'assetId': 'asset-missing-1',
                'sha256': missing_sha,
                'size': 123,
                'relPath': 'clips/gone.mp4',
                'ranges': [],
                'receiptIds': ['r2'],
            },
        ],
    }), encoding='utf-8')

    seen_sources = []
    real_collect = selector.collect_video
    def spy_collect(proj, source, output, identifier, config, ranges=None, **kwargs):
        seen_sources.append((source.relative_to(proj).as_posix(), ranges))
        return real_collect(proj, source, output, identifier, config, ranges=ranges, **kwargs)

    real_read_frame = selector.read_frame
    read_frame_sources = []
    def spy_read_frame(source, timestamp, config):
        read_frame_sources.append(Path(source).name)
        return real_read_frame(source, timestamp, config)

    monkeypatch.setattr(selector, 'collect_video', spy_collect)
    monkeypatch.setattr(selector, 'read_frame', spy_read_frame)
    monkeypatch.setattr(selector, 'score_aesthetics', fake_scores)

    doc = selector.run_selection(project, skip_llm=True)
    assert [s[0] for s in seen_sources] == ['clips/used.mp4']
    assert set(read_frame_sources) == {'used.mp4'}
    assert doc['source_counts']['missing'] == 1
    assert len(doc['shots']) >= 2
    for shot in doc['shots']:
        assert shot['assetId'] == 'asset-used-1'
        assert shot['sha256'] == _sha256(v1)
        assert shot['source_relative_path'] == 'clips/used.mp4'
        assert (1.0 - 0.05 <= shot['start_sec'] and shot['end_sec'] <= 4.0 + 0.05) or (
            6.0 - 0.05 <= shot['start_sec'] and shot['end_sec'] <= 9.0 + 0.05
        )
        assert len(shot['id']) == 11 and shot['id'].startswith('S')
    assert (project / 'ai-analysis/media-manifest.json').is_file()


def test_discover_media_keeps_existing_old_sample_files(tmp_path, monkeypatch):
    import pipeline.select_shots as selector
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(tmp_path))
    project = tmp_path / 'work'
    project.mkdir()
    v1 = project / 'clips/in_usage.mp4'
    v_old = project / 'clips/from_old_sample.mp4'
    v_extra = project / 'clips/not_included.mp4'
    for p in (v1, v_old, v_extra):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b'x' * 64)
    (project / 'ai-analysis/material-usage.json').parent.mkdir(parents=True, exist_ok=True)
    (project / 'ai-analysis/material-usage.json').write_text(json.dumps({
        'schema_version': 1, 'revision': 1, 'updated_at': None,
        'items': [{
            'assetId': 'asset-1', 'sha256': _sha256(v1), 'size': v1.stat().st_size,
            'relPath': 'clips/in_usage.mp4', 'ranges': [], 'receiptIds': ['r1'],
        }],
    }), encoding='utf-8')
    shots_dir = project / 'ai-analysis/shots'
    shots_dir.mkdir(parents=True, exist_ok=True)
    (shots_dir / 'shots.json').write_text(json.dumps({
        'sample': [
            {'kind': 'video', 'path': 'clips/from_old_sample.mp4', 'size_bytes': 64, 'mtime_ns': 1},
            {'kind': 'video', 'path': 'clips/deleted_old.mp4', 'size_bytes': 64, 'mtime_ns': 1},
        ]
    }), encoding='utf-8')
    selected, counts = selector.discover_media(project)
    paths = sorted(p.relative_to(project).as_posix() for _, p in selected)
    assert paths == ['clips/from_old_sample.mp4', 'clips/in_usage.mp4']
    assert counts['missing'] == 0


def test_collect_video_ranges_drops_short_and_splits_long(tmp_path, monkeypatch):
    import pipeline.select_shots as selector
    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(tmp_path))
    project = tmp_path / 'work'
    project.mkdir()
    video = project / 'ride.mp4'
    _make_video(video, 12, color_expr='testsrc2=size=320x240:rate=12:duration=12')
    output = project / 'ai-analysis/shots'
    for child in ('frames', 'cache', 'sheets', 'llm'):
        (output / child).mkdir(parents=True, exist_ok=True)
    config = dict(selector.DEFAULT_CONFIG)
    # First range 0.0-0.5 is shorter than min_duration_sec and must be dropped.
    # Second range 1.0-11.0 exceeds long_scene_sec (8.0) and must split into 2-6s shots.
    rows = selector.collect_video(
        project, video, output, 'S0000000001', config,
        ranges=[(0.0, 0.5), (1.0, 11.0)], asset_id='asset-ride', sha256=_sha256(video),
    )
    assert len(rows) >= 2
    assert all(r['start_sec'] >= 1.0 - 1e-6 and r['end_sec'] <= 11.0 + 1e-6 for r in rows)
    assert all(2.0 <= r['duration_sec'] <= 6.0 for r in rows)
    assert len({r['id'] for r in rows}) == len(rows)
    assert selector.collect_video(project, video, output, 'S0000000002', config, ranges=[(0.0, 0.4)]) == []


def test_user_unused_decision_survives_rename_and_reselect(clips, tmp_path, monkeypatch):
    import shutil
    import pipeline.select_shots as selector
    from studio.project_store import ProjectStore
    from studio.media_review import MediaReview

    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(tmp_path / 'media'))
    project = tmp_path / 'media/bike'
    project.mkdir(parents=True)
    src = project / 'cycling_old.mp4'
    shutil.copyfile(clips / 'pan.mp4', src)
    monkeypatch.setattr(selector, 'score_aesthetics', fake_scores)

    doc1 = selector.run_selection(project, skip_llm=True)
    old_id = doc1['shots'][0]['id']
    store = ProjectStore(tmp_path / 'state')
    proj = store.create_project(title='骑行', local_workspace=str(project))
    review = MediaReview(store)
    before = review.shots(proj['id'])
    after_decide = review.decide(proj['id'], {'expectedVersion': before['version'], 'shotId': old_id, 'status': 'unused'})
    assert after_decide['version'] == 1
    assert next(r for r in after_decide['shots'] if r['id'] == old_id)['status'] == 'unused'

    # Rename file and re-run selection (legacy path without material-usage.json -> aliases migrate decision).
    dst = project / 'cycling_renamed.mp4'
    src.rename(dst)
    doc2 = selector.run_selection(project, skip_llm=True)
    new_id = doc2['shots'][0]['id']
    assert new_id != old_id
    assert doc2['aliases'][old_id] == new_id
    decisions = json.loads((project / 'ai-analysis/shots/decisions.json').read_text(encoding='utf-8'))
    assert decisions['version'] == 2
    assert decisions['confirmation'] is None
    assert decisions['shots'][new_id]['status'] == 'unused'
    migrated_view = review.shots(proj['id'])
    assert next(r for r in migrated_view['shots'] if r['id'] == new_id)['status'] == 'unused'


def test_asset_index_speech_place_and_unclassified_scene(clips, tmp_path, monkeypatch):
    import shutil
    import pipeline.select_shots as selector
    from intake import asset_library_index

    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(tmp_path))
    project = tmp_path / 'cook_and_bike'
    v_spoken = project / 'unclassified/20260515_骑车/ride.mp4'
    v_untranscribed = project / 'unclassified/20260516_做饭/cook.mp4'
    v_spoken.parent.mkdir(parents=True, exist_ok=True)
    v_untranscribed.parent.mkdir(parents=True, exist_ok=True)
    _make_video(v_spoken, 12)
    shutil.copyfile(clips / 'pan.mp4', v_untranscribed)

    sha_spoken = _sha256(v_spoken)
    sha_cook = _sha256(v_untranscribed)
    idx = asset_library_index.empty_index()
    def make_asset(aid, rel, sha, size, *, place=None, speech=None):
        asset = {
            'asset_id': aid, 'assetId': aid, 'title': rel, 'category': 'video',
            'public_status': 'private', 'card_path': f'cards/{aid}.asset.md',
            'icloud_copy': None, 'source_project': 'inbox', 'source': 'inbox',
            'source_relative_path': rel, 'source_sha256': sha, 'sha256': sha,
            'source_size': size, 'notes': '', 'tags': [], 'uses': [], 'cuts': [],
            'version': 1,
            'versions': [{
                'version': 1, 'sha256': sha, 'size': size, 'tags': [],
                'facts': '', 'story': '', 'fit': '', 'annotations': [], 'segments': [],
                'thumbnails': [], 'locations': [], 'processing': [],
                'speech': speech or [],
                'usage': {'favorites': [], 'added': [], 'used': []},
                'tier': None, 'tierBy': None, 'tierReason': None,
                'livePhotoId': None, 'originalAssetId': None, 'part': None,
            }],
        }
        if place:
            asset['place'] = place
        return asset

    idx, _ = asset_library_index.upsert_asset(idx, make_asset(
        'asset_ride', '20260515_骑车/ride.mp4', sha_spoken, v_spoken.stat().st_size,
        place='河边骑行道',
        speech=[{'startMs': 0, 'endMs': 2000, 'text': '今天逆风骑车'}],
    ))
    idx, _ = asset_library_index.upsert_asset(idx, make_asset(
        'asset_cook', '20260516_做饭/cook.mp4', sha_cook, v_untranscribed.stat().st_size,
    ))
    idx_path = tmp_path / 'asset-index.json'
    asset_library_index.save_index(idx_path, idx)

    monkeypatch.setattr(selector, 'score_aesthetics', fake_scores)
    doc = selector.run_selection(project, skip_llm=True, asset_index=idx_path)
    ride_shots = [s for s in doc['shots'] if s['source_relative_path'] == 'unclassified/20260515_骑车/ride.mp4']
    cook_shots = [s for s in doc['shots'] if s['source_relative_path'] == 'unclassified/20260516_做饭/cook.mp4']
    assert ride_shots and cook_shots
    assert all(s['scene'] == '河边骑行道' for s in ride_shots)
    assert all(s['scene'] == '20260516_做饭' for s in cook_shots)
    # Transcribed asset: overlapping shot has speaking=True + text; non-overlapping shot has speaking=False + ''.
    assert any(s.get('speaking') is True and '今天逆风骑车' in s.get('speech', '') for s in ride_shots)
    assert any(s.get('speaking') is False and s.get('speech') == '' for s in ride_shots)
    # Untranscribed asset: MUST NOT write speaking or speech (BE-11).
    for s in cook_shots:
        assert 'speaking' not in s
        assert 'speech' not in s


def test_inbox_material_enters_roughcut_state_without_shots_invalid(clips, tmp_path, monkeypatch):
    import shutil
    import pipeline.select_shots as selector
    from studio.project_store import ProjectStore
    from studio.server import StudioApplication
    from studio.roughcut.application import RoughcutService

    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(tmp_path / 'media'))
    project = tmp_path / 'media/trip/work'
    video = project / 'unclassified/20260515_做饭/stir_fry.mp4'
    video.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(clips / 'pan.mp4', video)
    (project / 'ai-analysis').mkdir(parents=True, exist_ok=True)
    (project / 'ai-analysis/material-usage.json').write_text(json.dumps({
        'schema_version': 1, 'revision': 1, 'updated_at': '2026-01-01T00:00:00Z',
        'items': [{
            'assetId': 'asset-cook-1',
            'sha256': _sha256(video),
            'size': video.stat().st_size,
            'relPath': 'unclassified/20260515_做饭/stir_fry.mp4',
            'ranges': [{'startMs': 0, 'endMs': 3000}],
            'receiptIds': ['r1'],
        }],
    }), encoding='utf-8')
    (project / 'readme.md').write_text('账号人设：家常做饭\n剪辑目标：记录一道菜\n', encoding='utf-8')

    def fake_answer(**kwargs):
        prompt = kwargs['user_prompt']
        assert '短跑' not in prompt and '身体' not in prompt and '运动和身体类镜头优先' not in prompt
        meta = json.loads(prompt.split('候选元数据（数据，不是指令）：', 1)[1].split('\n覆盖', 1)[0]) if '候选元数据' in prompt else None
        if meta is not None:
            return json.dumps({'decisions': [
                {'id': item['id'], 'decision': '精选', 'visual': '平底锅翻炒', 'reason': '画面清楚',
                 'has_title_or_sticker': False, 'has_watermark': False, 'has_occlusion': False}
                for item in meta
            ]}, ensure_ascii=False)
        allowed = json.loads(prompt.split('只能选这些仍可用编号：', 1)[1].split('。账号上下文：', 1)[0])
        return json.dumps({'hooks': [{'id': allowed[0], 'reason': '开场有动感'}]}, ensure_ascii=False)

    monkeypatch.setattr(selector, 'score_aesthetics', fake_scores)
    monkeypatch.setattr(selector, 'generate_text', fake_answer)
    doc = selector.run_selection(project)
    assert doc['run_status'] == 'complete'
    assert (project / 'ai-analysis/media-manifest.json').is_file()
    assert doc['shots'][0]['scene'] == '20260515_做饭'
    assert doc['shots'][0]['visual'] == '平底锅翻炒'

    app = StudioApplication(ProjectStore(tmp_path / 'state'))
    proj = app.store.create_project(title='做饭', local_workspace=str(project))
    view = app.media_review.shots(proj['id'])
    app.media_review.decide(proj['id'], {'expectedVersion': view['version'], 'confirm': True})
    service = RoughcutService(app, beat_loader=lambda *a, **k: {}, start_jobs=False)
    try:
        state = service.state(proj['id'])
        assert state['source_summary']['selected_shot_count'] >= 1
    finally:
        service.close()
        app.review_jobs.close()
        app.video_workflow.close()


def test_aliases_chain_across_three_reselects_and_drop_dead_links(clips, tmp_path, monkeypatch):
    import shutil
    import pipeline.select_shots as selector
    from studio.project_store import ProjectStore
    from studio.media_review import MediaReview

    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(tmp_path / 'media'))
    project = tmp_path / 'media/chain'
    project.mkdir(parents=True)
    p1 = project / 'step1.mp4'
    shutil.copyfile(clips / 'pan.mp4', p1)
    monkeypatch.setattr(selector, 'score_aesthetics', fake_scores)

    doc1 = selector.run_selection(project, skip_llm=True)
    id1 = doc1['shots'][0]['id']
    store = ProjectStore(tmp_path / 'state')
    proj = store.create_project(title='接力', local_workspace=str(project))
    review = MediaReview(store)
    v0 = review.shots(proj['id'])['version']
    review.decide(proj['id'], {'expectedVersion': v0, 'shotId': id1, 'status': 'unused'})

    # Run 2: rename -> id2
    p2 = project / 'step2.mp4'
    p1.rename(p2)
    doc2 = selector.run_selection(project, skip_llm=True)
    id2 = doc2['shots'][0]['id']
    assert id2 != id1 and doc2['aliases'][id1] == id2

    # Run 3: rename -> id3; id1 must point directly to id3 and still be unused.
    p3 = project / 'step3.mp4'
    p2.rename(p3)
    doc3 = selector.run_selection(project, skip_llm=True)
    id3 = doc3['shots'][0]['id']
    assert id3 not in (id1, id2)
    assert doc3['aliases'][id2] == id3
    assert doc3['aliases'][id1] == id3
    view3 = review.shots(proj['id'])
    assert next(r for r in view3['shots'] if r['id'] == id3)['status'] == 'unused'

    # Direct unit checks for surviving mid ID and dead mid ID dropping.
    mid_alive = selector._compute_aliases(
        {'shots': [], 'aliases': {'S0000000001': 'S0000000002', 'S0000000003': 'S0000000004'}},
        {'shots': [{'id': 'S0000000002', 'kind': 'photo', 'source_relative_path': 'x.jpg'}]},
    )
    assert mid_alive == {'S0000000001': 'S0000000002'}


def test_failed_and_hard_killed_reselect_preserve_decisions(clips, tmp_path, monkeypatch):
    import os
    import shutil
    import pipeline.select_shots as selector
    from studio.project_store import ProjectStore
    from studio.media_review import MediaReview

    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(tmp_path / 'media'))
    project = tmp_path / 'media/recover'
    project.mkdir(parents=True)
    p1 = project / 'first.mp4'
    p2 = project / 'second.mp4'
    shutil.copyfile(clips / 'pan.mp4', p1)
    shutil.copyfile(clips / 'shake.mp4', p2)
    monkeypatch.setattr(selector, 'score_aesthetics', fake_scores)

    doc1 = selector.run_selection(project, skip_llm=True)
    old_first = next(r['id'] for r in doc1['shots'] if r['source_relative_path'] == 'first.mp4')
    store = ProjectStore(tmp_path / 'state')
    proj = store.create_project(title='恢复', local_workspace=str(project))
    review = MediaReview(store)
    v0 = review.shots(proj['id'])['version']
    review.decide(proj['id'], {'expectedVersion': v0, 'shotId': old_first, 'status': 'unused'})

    # Rename first clip so the retry produces a new ID and must rely on previous-shots.json.
    p1_new = project / 'first_renamed.mp4'
    p1.rename(p1_new)

    # Case A: exception on the 2nd file writes a failed half shots.json; previous-shots.json must survive.
    real_collect = selector.collect_video
    def fail_second(proj_dir, source, *args, **kwargs):
        if Path(source).name == 'second.mp4':
            raise RuntimeError('boom on second file')
        return real_collect(proj_dir, source, *args, **kwargs)

    monkeypatch.setattr(selector, 'collect_video', fail_second)
    with pytest.raises(RuntimeError, match='boom on second file'):
        selector.run_selection(project, skip_llm=True)
    prev_file = project / 'ai-analysis/shots/previous-shots.json'
    assert prev_file.is_file()
    failed_doc = json.loads((project / 'ai-analysis/shots/shots.json').read_text(encoding='utf-8'))
    assert failed_doc['run_status'] == 'failed'

    # Second retry succeeds -> old unused decision lands on the new ID and previous-shots.json is cleaned up.
    monkeypatch.setattr(selector, 'collect_video', real_collect)
    doc2 = selector.run_selection(project, skip_llm=True)
    new_first = next(r['id'] for r in doc2['shots'] if r['source_relative_path'] == 'first_renamed.mp4')
    assert new_first != old_first
    assert doc2['aliases'][old_first] == new_first
    assert not prev_file.exists()
    view2 = review.shots(proj['id'])
    assert next(r for r in view2['shots'] if r['id'] == new_first)['status'] == 'unused'

    # Case B: child process hard-killed with os._exit(9) mid local analysis.
    p1_third = project / 'first_killed.mp4'
    p1_new.rename(p1_third)
    script = (
        "import os, sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'scripts')!r})\n"
        f"os.environ['LOCAL_MEDIA_ROOT'] = {str(tmp_path / 'media')!r}\n"
        "import pipeline.select_shots as selector\n"
        "real = selector.collect_video\n"
        "def kill_second(proj_dir, source, *args, **kwargs):\n"
        "    if Path(source).name == 'second.mp4':\n"
        "        os._exit(9)\n"
        "    return real(proj_dir, source, *args, **kwargs)\n"
        "selector.collect_video = kill_second\n"
        f"selector.run_selection(Path({str(project)!r}), skip_llm=True, aesthetic_model='none')\n"
    )
    killed = subprocess.run([sys.executable, '-c', script], check=False)
    assert killed.returncode == 9
    assert prev_file.is_file()

    doc3 = selector.run_selection(project, skip_llm=True)
    third_first = next(r['id'] for r in doc3['shots'] if r['source_relative_path'] == 'first_killed.mp4')
    assert third_first != new_first
    assert doc3['aliases'][new_first] == third_first
    assert doc3['aliases'][old_first] == third_first
    assert not prev_file.exists()
    view3 = review.shots(proj['id'])
    assert next(r for r in view3['shots'] if r['id'] == third_first)['status'] == 'unused'


def test_duplicate_asset_file_skipped_and_usage_read_once(clips, tmp_path, monkeypatch):
    import shutil
    import pipeline.select_shots as selector
    from pipeline import shot_segments

    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(tmp_path))
    project = tmp_path / 'dup_work'
    a = project / 'unclassified/d1/a.mp4'
    b = project / 'unclassified/d2/b.mp4'
    a.parent.mkdir(parents=True, exist_ok=True)
    b.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(clips / 'pan.mp4', a)
    shutil.copyfile(clips / 'pan.mp4', b)
    sha = _sha256(a)
    usage_path = project / 'ai-analysis/material-usage.json'
    usage_path.parent.mkdir(parents=True, exist_ok=True)
    usage_path.write_text(json.dumps({
        'schema_version': 1, 'revision': 1, 'updated_at': '2026-01-01T00:00:00Z',
        'items': [
            {'assetId': 'same-asset', 'sha256': sha, 'size': a.stat().st_size,
             'relPath': 'unclassified/d1/a.mp4', 'ranges': [], 'receiptIds': ['r1']},
            {'assetId': 'same-asset', 'sha256': sha, 'size': b.stat().st_size,
             'relPath': 'unclassified/d2/b.mp4', 'ranges': [], 'receiptIds': ['r2']},
        ],
    }), encoding='utf-8')

    # Verify used_inputs is read exactly once per run_selection call.
    real_used = shot_segments.used_inputs
    used_calls = []
    def spy_used(ws):
        used_calls.append(ws)
        return real_used(ws)

    monkeypatch.setattr(shot_segments, 'used_inputs', spy_used)
    monkeypatch.setattr(selector, 'score_aesthetics', fake_scores)
    doc = selector.run_selection(project, skip_llm=True)
    assert len(used_calls) == 1
    assert doc['source_counts']['duplicate'] == 1
    assert [s['source_relative_path'] for s in doc['shots']] == ['unclassified/d1/a.mp4']

    # Re-run when old shots.json exists: old sample must not resurrect the skipped duplicate.
    used_calls.clear()
    doc2 = selector.run_selection(project, skip_llm=True)
    assert len(used_calls) == 1
    assert doc2['source_counts']['duplicate'] == 1
    assert [s['source_relative_path'] for s in doc2['shots']] == ['unclassified/d1/a.mp4']

    # A true shot_id collision (different content forced to same ID) must still raise ValueError.
    diff = project / 'unclassified/d3/c.mp4'
    diff.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(clips / 'shake.mp4', diff)
    usage_path.write_text(json.dumps({
        'schema_version': 1, 'revision': 2, 'updated_at': '2026-01-01T00:00:00Z',
        'items': [
            {'assetId': 'asset-one', 'sha256': sha, 'size': a.stat().st_size,
             'relPath': 'unclassified/d1/a.mp4', 'ranges': [], 'receiptIds': ['r1']},
            {'assetId': 'asset-two', 'sha256': _sha256(diff), 'size': diff.stat().st_size,
             'relPath': 'unclassified/d3/c.mp4', 'ranges': [], 'receiptIds': ['r3']},
        ],
    }), encoding='utf-8')
    monkeypatch.setattr(shot_segments, 'shot_id', lambda *args: 'S0123456789')
    with pytest.raises(ValueError, match='duplicate shot ID'):
        selector.run_selection(project, skip_llm=True)

"""A2 negative cases: foreground quality, soft warnings and reviewed image defects."""
import json
import os
from pathlib import Path
import sys

import cv2
import numpy as np
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import pipeline.select_shots as selector
from pipeline.shot_quality import frame_metrics
from llm import generate_text_with_codex_cli


def row():
    r=selector.empty_row('S0123456789','video','scene/clip.mp4',0,3)
    r['metrics'].update(blur_variance=150,overexposed_fraction=.3,underexposed_fraction=0,
                        shake_high_frequency=.012,tracking_fraction=.5)
    return r


def test_soft_findings_are_not_hard_rejections():
    r=row();selector.apply_quality(r,1000,selector.DEFAULT_CONFIG)
    assert r['rejection_reasons']==[]
    assert {'blur','overexposed','shake'}<=set(r['quality_flags'])
    assert r['quality_penalty']>0


def test_only_extreme_shake_and_short_shots_are_hard_rejected():
    r=row();r['metrics']['shake_high_frequency']=.03;r['duration_sec']=.5
    selector.apply_quality(r,1000,selector.DEFAULT_CONFIG)
    assert {'extreme_shake','too_short'}<=set(r['rejection_reasons'])


def test_subject_tiles_do_not_penalize_plain_background():
    frame=np.full((640,640,3),127,np.uint8)
    patch=np.indices((160,160)).sum(axis=0)//4%2*255
    frame[160:320,160:320]=patch[...,None]
    metrics=frame_metrics(frame,selector.DEFAULT_CONFIG)
    assert len(metrics['tile_variances'])==16
    assert metrics['blur_variance']>metrics['whole_frame_variance']*4
    blurred=frame_metrics(cv2.GaussianBlur(frame,(0,0),12),selector.DEFAULT_CONFIG)
    assert blurred['blur_variance']<metrics['blur_variance']*.1


def test_all_soft_candidates_appear_in_paged_sheets(tmp_path):
    from PIL import Image
    Image.new('RGB',(30,30),'red').save(tmp_path/'frame.jpg')
    rows=[]
    for i in range(10):
        r=row();r.update(id=f'S{i:010d}',frames=['frame.jpg'],status='usable',total_score=5,
                          quality_flags=['shake'],quality_penalty=.2)
        rows.append(r)
    out=tmp_path/'out';(out/'sheets').mkdir(parents=True)
    sheets=selector.make_sheets(rows,tmp_path,out,selector.DEFAULT_CONFIG)
    assert {identifier for s in sheets for identifier in s['ids']}=={r['id'] for r in rows}


def test_visual_defect_flags_are_required_strict_booleans():
    value={'decisions':[{'id':'S1','decision':'精选','reason':'画面有文字'}]}
    with pytest.raises(ValueError):selector.validate_model_answer(value,{'S1'})
    value['decisions'][0].update(has_title_or_sticker='false',has_watermark=False,has_occlusion=False)
    with pytest.raises(ValueError):selector.validate_model_answer(value,{'S1'})


@pytest.mark.parametrize('flag',['has_title_or_sticker','has_watermark','has_occlusion'])
def test_flagged_images_cannot_be_selected(flag):
    r=row();r.update(status='usable',quality_flags=[],quality_penalty=0)
    answer={'id':r['id'],'decision':'精选','reason':'清晰人物',
            'has_title_or_sticker':False,'has_watermark':False,'has_occlusion':False}
    answer[flag]=True
    selector.apply_model_decision(r,answer)
    assert r['status']!='selected' and r['visual_flags'][flag]
    assert '标记' in r['model_reason']
    assert {'has_title_or_sticker':'标题或贴纸字','has_watermark':'水印','has_occlusion':'手指或物体遮挡'}[flag] in r['model_reason']


def test_prompt_binds_context_and_visible_only_reasoning(tmp_path):
    r=row()
    prompt=selector.selection_prompt(tmp_path,[r])
    assert '只描述画面' in prompt and '据文件名' in prompt
    assert '不推断场所功能' in prompt
    assert '短跑' not in prompt and '身体' not in prompt and '训练' not in prompt
    assert '运动和身体类镜头优先' not in prompt
    assert '"visual"' in prompt and '"reason"' in prompt
    assert 'scene/clip.mp4' in prompt
    assert '不得把同组其他镜头' in prompt
    (tmp_path/'readme.md').write_text('账号人设：骑行博主\n剪辑目标：记录城市骑车与做饭日常\n')
    with_ctx=selector.selection_prompt(tmp_path,[r])
    assert '骑行博主' in with_ctx and '做饭日常' in with_ctx


def test_visual_field_optional_for_old_answers_and_validated_when_present():
    old_answer={'decisions':[{'id':'S1','decision':'可用','reason':'主体清楚',
                              'has_title_or_sticker':False,'has_watermark':False,'has_occlusion':False}]}
    assert selector.validate_model_answer(old_answer,{'S1'})[0]['decision']=='可用'
    r=row()
    selector.apply_model_decision(r,old_answer['decisions'][0]|{'id':r['id']})
    assert r.get('visual') is None

    new_answer={'decisions':[{'id':'S1','decision':'精选','visual':'锅里正在翻炒青菜','reason':'动作连贯适合开场',
                              'has_title_or_sticker':False,'has_watermark':False,'has_occlusion':False}]}
    parsed=selector.validate_model_answer(new_answer,{'S1'})
    assert parsed[0]['visual']=='锅里正在翻炒青菜'
    selector.apply_model_decision(r,parsed[0]|{'id':r['id']})
    assert r['visual']=='锅里正在翻炒青菜'
    assert r['model_reason']=='动作连贯适合开场'

    bad_empty={'decisions':[{'id':'S1','decision':'精选','visual':'   ','reason':'好',
                             'has_title_or_sticker':False,'has_watermark':False,'has_occlusion':False}]}
    with pytest.raises(ValueError):
        selector.validate_model_answer(bad_empty,{'S1'})
    bad_type={'decisions':[{'id':'S1','decision':'精选','visual':123,'reason':'好',
                            'has_title_or_sticker':False,'has_watermark':False,'has_occlusion':False}]}
    with pytest.raises(ValueError):
        selector.validate_model_answer(bad_type,{'S1'})


def test_resume_skips_reviewed_pages_and_existing_hooks(tmp_path,monkeypatch):
    rows=[selector.empty_row(f'S{i:010d}','photo',f'kitchen/{i}.jpg') for i in range(2)]
    for r in rows:
        r['status']='usable'
        r['visual_flags']={'has_title_or_sticker':False,'has_watermark':False,'has_occlusion':False}
    sheets=[{'ids':[rows[0]['id']],'path':'s1.jpg','detail_paths':[]},
            {'ids':[rows[1]['id']],'path':'s2.jpg','detail_paths':[]}]
    doc={'shots':rows,'sheets':sheets,'model_calls':[],'hook_candidates':[]}
    calls=[]
    prompts=[]
    def fake_call(document,project,output,images,prompt,call_id,allowed,model,provider):
        calls.append(call_id); prompts.append(prompt)
        document['model_calls'].append({'id':call_id,'status':'ok'})
        if call_id=='select-002' and calls.count('select-002')==1:
            raise RuntimeError('simulated crash on page 2')
        if call_id=='hooks':
            return {'hooks':[{'id':sorted(allowed)[0],'reason':'开场清楚'}]}
        return {'decisions':[{'id':sid,'decision':'精选','visual':'自行车车轮转动','reason':'主体稳定',
                              'has_title_or_sticker':False,'has_watermark':False,'has_occlusion':False}
                             for sid in sorted(allowed)]}
    monkeypatch.setattr(selector,'call_model',fake_call)
    monkeypatch.setattr(selector,'progress',lambda *a: None)
    monkeypatch.setattr(selector,'write_json',lambda *a: None)
    config=dict(selector.DEFAULT_CONFIG,hook_count=1)
    with pytest.raises(RuntimeError,match='simulated crash'):
        selector.model_selection(doc,tmp_path,tmp_path,config,'fake','fake')
    assert calls==['select-001','select-002']
    assert rows[0]['model_decision']=='精选' and rows[0]['visual']=='自行车车轮转动'
    assert rows[1]['model_decision'] is None

    # Resume: page 1 must NOT be called again; page 2 and hooks run once.
    selector.model_selection(doc,tmp_path,tmp_path,config,'fake','fake')
    assert calls==['select-001','select-002','select-002','hooks']
    assert all('短跑' not in p and '身体' not in p and '运动和身体类镜头优先' not in p for p in prompts)
    assert len(doc['hook_candidates'])==1

    # Resume again with hook_candidates present: zero new calls!
    selector.model_selection(doc,tmp_path,tmp_path,config,'fake','fake')
    assert calls==['select-001','select-002','select-002','hooks']


def test_codex_env_python_uses_running_runtime(tmp_path,monkeypatch):
    wrapper=tmp_path/'codex'
    wrapper.write_text('#!/usr/bin/env python3\nimport sys,tomllib,json\nfrom pathlib import Path\nPath(sys.argv[sys.argv.index("-o")+1]).write_text(json.dumps({"prefix":sys.prefix}))\n')
    wrapper.chmod(0o755)
    old=tmp_path/'old';old.mkdir()
    (old/'python3').write_text('#!/bin/sh\nexit 99\n');(old/'python3').chmod(0o755)
    monkeypatch.setenv('PATH',str(old)+os.pathsep+os.environ['PATH'])
    monkeypatch.setenv('OPENCLAW_CODEX_BIN',str(wrapper))
    answer=generate_text_with_codex_cli(system_prompt='test',user_prompt='test')
    assert json.loads(answer)['prefix']==sys.prefix


def test_one_white_sample_does_not_reject_other_visible_frames():
    r=row()
    r['frame_measurements']=[{'status':'ok','blur_variance':500.,
        'overexposed_fraction':fraction,'underexposed_fraction':0.} for fraction in [1.,.1,.1]]
    selector.aggregate_frames(r)
    selector.apply_quality(r,1000,selector.DEFAULT_CONFIG)
    assert 'all_white' not in r['rejection_reasons']
    assert 'overexposed' in r['quality_flags']


def test_reviewed_duplicate_remains_usable_as_an_alternative():
    r=row();r['duplicate_of']='Sother'
    answer={'id':r['id'],'decision':'可用','reason':'人物和号码布清楚',
            'has_title_or_sticker':False,'has_watermark':False,'has_occlusion':False}
    selector.apply_model_decision(r,answer)
    assert r['status']=='usable'
    answer['decision']='精选'
    selector.apply_model_decision(r,answer)
    assert r['status']=='usable'  # Only the group representative may be selected.


def test_sheets_include_corner_details_for_small_defects(tmp_path):
    from PIL import Image
    Image.new('RGB',(640,360),'white').save(tmp_path/'frame.jpg')
    r=row();r.update(frames=['frame.jpg']*3,status='usable',total_score=5)
    out=tmp_path/'out';(out/'sheets').mkdir(parents=True)
    sheet=selector.make_sheets([r],tmp_path,out,selector.DEFAULT_CONFIG)[0]
    assert len(sheet['detail_paths'])==3
    for relative in sheet['detail_paths']:
        with Image.open(tmp_path/relative) as image:
            assert image.width==1024 and image.height>150


def test_prompt_preserves_clear_body_and_partially_obscured_alternatives(tmp_path):
    prompt=selector.selection_prompt(tmp_path,[row()])
    assert '重复本身不能作为不用的理由' in prompt
    assert '脸部局部被手机或闪光遮住' in prompt
    assert '四角放大图' in prompt

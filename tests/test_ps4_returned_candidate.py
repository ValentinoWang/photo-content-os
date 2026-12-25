"""Upload provenance and saved-project cross-checks use actual media bytes."""
import io,json,unittest
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from edit_backends.editors.kdenlive_adapter import Backend
from test_ps4_kdenlive_readback import saved_project
import test_ps_studio_handoff as fixture_module

class ReturnedProjectTests(unittest.TestCase):
    setUp=fixture_module.StudioHandoffTests.setUp
    write=staticmethod(fixture_module.StudioHandoffTests.write)
    projection=fixture_module.StudioHandoffTests.projection

    def test_native_duration_mismatch_is_failed_not_manual(self):
        source,directory,_=saved_project(self.media,self.project['id'])
        self.identity = fixture_module.deliver_fixture(self.app, self.media, self.identity)
        ctx=self.app.video_workflow.context(self.project['id']);session=self.app.video_workflow._session(ctx)
        session.update(backend=Backend(),project_dir=directory)
        # A real 4-second upload mismatches the saved 3.6-second project.
        raw=source.read_bytes()
        data=self.app.video_workflow.receive(self.project['id'],io.BytesIO(raw),len(raw),{'identity':self.identity,'expectedRevision':1})
        assert data['state']=='check-failed'
        c=json.loads((self.run/'studio-candidate.json').read_text())['candidate']
        assert c['provenance']=='native_readback' and c['checks']['frameCount']=='fail'
        assert c['checks']['expectedFrames']==108 and c['checks']['actualFrames']==120
        assert next(self.run.glob('returned-*/returned.mp4')).read_bytes()==raw

    def test_matching_native_return_has_actual_saved_subtitle_and_cut(self):
        source,directory,_=saved_project(self.media,self.project['id'])
        backend=Backend();readback=backend.read_back(project_dir=directory)
        rendered=backend.render(**readback['render_kwargs'],output_dir=self.media/'saved-export')
        assert rendered['status']=='candidate' and rendered['frames']==108
        exported=Path(rendered['output'])
        self.identity = fixture_module.deliver_fixture(self.app, self.media, self.identity)
        ctx=self.app.video_workflow.context(self.project['id']);self.app.video_workflow._session(ctx).update(backend=Backend(),project_dir=directory)
        raw=exported.read_bytes()
        data=self.app.video_workflow.receive(self.project['id'],io.BytesIO(raw),len(raw),{'identity':self.identity,'expectedRevision':1})
        assert data['state']=='returned'
        c=json.loads((self.run/'studio-candidate.json').read_text())['candidate']
        assert c['provenance']=='native_readback' and c['cutCount']==1
        assert c['editor']['status']=='unknown' and c['editor']['evidenceKind']=='none'
        assert c['checks']['subtitles']=='pass' and c['checks']['frameCount']=='pass'
        assert '00:00:03,600' in c['subtitles']

    def test_native_subtitle_position_is_a_failed_check_when_outside_bottom_fifth(self):
        source,directory,_=saved_project(self.media,self.project['id'])
        project=directory/'timeline.kdenlive'
        import xml.etree.ElementTree as ET
        tree=ET.parse(project)
        tree.getroot().find(".//filter/property[@name='geometry']").text='0%/50%:100%x20%:100'
        tree.write(project,encoding='unicode')
        backend=Backend();plan=backend.read_back(project_dir=directory)
        assert plan['subtitle_bottom_ratio']==.5
        from studio.returned_candidate import project_returned
        from studio.video_workflow import review_projection
        from creative.review_output_video import check_output_video
        from edit_backends.editors.kdenlive_render import sha256_file
        rendered=backend.render(**plan['render_kwargs'],output_dir=self.media/'position-export')
        video=Path(rendered['output'])
        output=self.run/'position';output.mkdir()
        inspected=check_output_video(video,original_hashes={source:sha256_file(source)},subtitles=Path(plan['subtitles']),expected_frames=108,expected_duration=3.6,expected_fps=30)
        ctx={'source':source,'identity':self.identity,'descriptor':{'animations':[]},'workspace':self.media.resolve()}
        c=project_returned(ctx,video,output,inspected,review_projection(inspected),plan)['candidate']
        assert c['status']=='check_failed' and c['checks']['subtitles']=='fail'
        assert c['subtitleBottomRatio']==.5


class FilmStoreAndRoutesTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.temp = tempfile.TemporaryDirectory(prefix='e06-film-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.media = self.root / 'media'
        self.media.mkdir()
        self.state = self.root / 'state'
        self.state.mkdir()

    def _make_file(self, name: str, content: bytes) -> tuple[Path, str]:
        import hashlib
        path = self.media / name
        path.write_bytes(content)
        return path, hashlib.sha256(content).hexdigest()

    @staticmethod
    def _passing_runner(video, **kwargs):
        return {
            'state': 'ready',
            'checks': [
                {'id': 'sound', 'title': '声音', 'status': 'pass', 'detail': '音画同步', 'errorCodes': []},
                {'id': 'picture', 'title': '画面', 'status': 'pass', 'detail': '横屏 1920 × 1080，60 帧', 'errorCodes': []},
                {'id': 'duration', 'title': '时长', 'status': 'pass', 'detail': '共 54.0 秒', 'errorCodes': []},
                {'id': 'cuts', 'title': '剪点', 'status': 'pass', 'detail': '17 处，没有切断的话', 'errorCodes': []},
                {'id': 'subtitles', 'title': '字幕', 'status': 'pass', 'detail': '8 句，和说的一致', 'errorCodes': []},
            ],
            'summary': {'playable': 'pass', 'avSync': 'pass', 'frameCount': 'pass', 'sourceUnchanged': 'pass'},
            'meta': {'durationSeconds': 54.0, 'width': 1920, 'height': 1080, 'fps': 60.0, 'frameCount': 3240},
            'errorCodes': [],
        }

    @staticmethod
    def _failing_runner(video, **kwargs):
        return {
            'state': 'check_failed',
            'checks': [
                {'id': 'sound', 'title': '声音', 'status': 'fail', 'detail': '画面和声音时长对不上', 'errorCodes': ['av_duration_mismatch']},
            ],
            'summary': {'playable': 'pass', 'avSync': 'fail', 'frameCount': 'unknown', 'sourceUnchanged': 'unknown'},
            'meta': {'durationSeconds': 12.0},
            'errorCodes': ['av_duration_mismatch'],
        }

    def test_receive_film_without_handoff_identity_stores_local_only(self):
        from studio.roughcut.film_store import list_films, receive_film, show_film
        for idx, kind in enumerate(('manual', 'direct', 'native'), 1):
            src, sha = self._make_file(f'{kind}.mp4', f'video-bytes-{kind}'.encode())
            rec = receive_film(
                self.state, project_id='proj_local', revision=1,
                source_kind=kind, export_id=f'exp_{idx}', local_ref=src, sha256=sha,
                check_runner=self._passing_runner,
            )
            self.assertEqual(rec['state'], 'ready')
            self.assertEqual(rec['sourceKind'], kind)
            self.assertFalse(rec['bound'])
            self.assertEqual(rec['origin']['mode'], 'local_only')
            self.assertFalse(rec['uploaded'])
            self.assertFalse(rec['deduped'])
        listed = list_films(self.state, project_id='proj_local')
        self.assertEqual(len(listed['versions']), 3)
        fetched = show_film(self.state, project_id='proj_local', version_id=listed['versions'][0]['versionId'])
        self.assertEqual(fetched['versionId'], listed['versions'][0]['versionId'])
        self.assertNotIn('storedPath', fetched)

    def test_receive_film_dedupes_same_sha256_and_rejects_export_changed(self):
        from studio.roughcut.film_store import FilmStoreError, list_films, receive_film
        src1, sha1 = self._make_file('v1.mp4', b'same-bytes-12345')
        src2, sha2 = self._make_file('v2.mp4', b'different-bytes-67890')
        first = receive_film(
            self.state, project_id='proj_dup', revision=1,
            source_kind='native', export_id='exp_same', local_ref=src1, sha256=sha1,
            check_runner=self._passing_runner,
        )
        dup = receive_film(
            self.state, project_id='proj_dup', revision=1,
            source_kind='native', export_id='exp_same', local_ref=src1, sha256=sha1,
            check_runner=self._passing_runner,
        )
        self.assertTrue(dup['deduped'])
        self.assertEqual(dup['versionId'], first['versionId'])
        with self.assertRaises(FilmStoreError) as cm:
            receive_film(
                self.state, project_id='proj_dup', revision=1,
                source_kind='native', export_id='exp_same', local_ref=src2, sha256=sha2,
                check_runner=self._passing_runner,
            )
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual(cm.exception.code, 'export_changed')
        # Different exportId with different bytes creates version 2.
        second = receive_film(
            self.state, project_id='proj_dup', revision=2,
            source_kind='manual', export_id='exp_new', local_ref=src2, sha256=sha2,
            check_runner=self._passing_runner,
        )
        self.assertNotEqual(second['versionId'], first['versionId'])
        self.assertEqual(second['versionNumber'], 2)
        listed = list_films(self.state, project_id='proj_dup')
        self.assertEqual(len(listed['versions']), 2)
        stored_files = list((self.state / 'films').rglob('film.mp4'))
        self.assertEqual(len(stored_files), 2)

    def test_receive_film_rejects_bad_sha256_and_missing_file(self):
        from studio.roughcut.film_store import FilmStoreError, receive_film
        src, _ = self._make_file('bad.mp4', b'actual-content')
        with self.assertRaises(FilmStoreError) as cm:
            receive_film(
                self.state, project_id='proj_bad', revision=1,
                source_kind='manual', export_id='exp_1', local_ref=src, sha256='0' * 64,
                check_runner=self._passing_runner,
            )
        self.assertEqual(cm.exception.status, 422)
        self.assertEqual(cm.exception.code, 'film_invalid')
        with self.assertRaises(FilmStoreError) as cm_missing:
            receive_film(
                self.state, project_id='proj_bad', revision=1,
                source_kind='manual', export_id='exp_2', local_ref=self.media / 'nope.mp4', sha256='0' * 64,
                check_runner=self._passing_runner,
            )
        self.assertEqual(cm_missing.exception.status, 422)
        self.assertEqual(cm_missing.exception.code, 'film_invalid')

    def test_open_check_closed_and_failure_details_preserved_on_recheck(self):
        from studio.roughcut.film_store import receive_film
        src, sha = self._make_file('recheck.mp4', b'recheck-video')
        failed = receive_film(
            self.state, project_id='proj_rc', revision=1,
            source_kind='direct', export_id='exp_rc', local_ref=src, sha256=sha,
            check_runner=self._failing_runner,
        )
        self.assertEqual(failed['state'], 'check_failed')
        self.assertFalse(failed['checkOpen'])
        self.assertIn('av_duration_mismatch', failed['errorCodes'])
        passed = receive_film(
            self.state, project_id='proj_rc', revision=1,
            source_kind='direct', export_id='exp_rc', local_ref=src, sha256=sha,
            recheck=True, check_runner=self._passing_runner,
        )
        self.assertEqual(passed['versionId'], failed['versionId'])
        self.assertEqual(passed['state'], 'ready')
        self.assertFalse(passed['checkOpen'])
        self.assertEqual(len(passed['checkHistory']), 2)
        self.assertIn('av_duration_mismatch', passed['checkHistory'][0]['errorCodes'])

    def test_film_checks_route_specific_tracks(self):
        from studio.roughcut.film_checks import build_checks_list, evaluate_plan_tracks
        multi = evaluate_plan_tracks('manual', {'kind': 'multi_asset', 'clips': ['a', 'b'], 'expectedClips': 3})
        self.assertEqual(multi['cuts']['status'], 'fail')
        self.assertIn('plan_clips_mismatch', multi['cuts']['errorCodes'])

        spoken = evaluate_plan_tracks(
            'native',
            {'kind': 'spoken', 'executed_cuts': [{'start': 1, 'end': 2}], 'expectedCutCount': 2,
             'subtitle_bottom_ratio': 0.5, 'subtitles': '1\n00:00:00,000 --> 00:00:02,000\n你好\n'},
        )
        self.assertEqual(spoken['cuts']['status'], 'fail')
        self.assertEqual(spoken['subtitles']['status'], 'fail')

        direct = evaluate_plan_tracks(
            'direct',
            {'kind': 'direct', 'shots': [1, 2], 'expectedShotCount': 2,
             'narration': {'required': True, 'present': False}},
        )
        self.assertEqual(direct['cuts']['status'], 'pass')
        self.assertEqual(direct['sound']['status'], 'fail')

        priv = evaluate_plan_tracks(
            'native',
            {'kind': 'spoken', 'subtitles': '1\n00:00:00,000 --> 00:00:02,000\n/Users/secret/file.mp4\n'},
        )
        self.assertEqual(priv['subtitles']['status'], 'fail')
        self.assertIn('subtitle_privacy_rejected', priv['subtitles']['errorCodes'])

        inspected = {'status': 'unknown', 'checks': []}
        checks, _ = build_checks_list(inspected, source_kind='direct', plan={'kind': 'direct', 'narration': {'present': False}})
        self.assertEqual(len(checks), 5)
        self.assertEqual(checks[0]['status'], 'fail')

    def test_edit_routes_register_and_dispatch_with_boundary_checks(self):
        import os
        from unittest.mock import patch
        from studio.desk.registry import Registry
        from studio.project_store import ProjectStore
        from studio.routes import RequestContext, edit as edit_routes
        from studio.server import StudioApplication

        with patch.dict(os.environ, {'LOCAL_MEDIA_ROOT': str(self.media)}):
            app = StudioApplication(ProjectStore(self.state))
            project = app.store.create_project(title='路线测试', local_workspace=str(self.media))
            reg = Registry()
            edit_routes.register(reg)
            ops = {item['op'] for item in reg.catalog()['operations']}
            self.assertTrue({'film.add', 'film.list', 'film.show'}.issubset(ops))

            ctx = RequestContext(app=app, headers={}, method='POST', path='/api/desk/run/film.add', params={}, query='')
            # Empty list reads cleanly as []
            status, body = reg.dispatch(ctx, 'film.list', {'projectId': project['id']})
            self.assertEqual(status, 200)
            self.assertEqual(body['data']['versions'], [])

            # Outside allowed roots is rejected with 403 outside_allowed
            outside = self.root / 'outside.mp4'
            outside.write_bytes(b'outside')
            status, body = reg.dispatch(ctx, 'film.add', {
                'projectId': project['id'], 'revision': 1, 'sourceKind': 'manual',
                'exportId': 'exp_out', 'localRef': str(outside), 'sha256': '0' * 64,
            })
            self.assertEqual(status, 403)
            self.assertEqual(body['error']['code'], 'outside_allowed')

            # Inside allowed root with mock checker succeeds & supports version:<id> recheck
            src, sha = self._make_file('ok.mp4', b'route-video')
            with patch('studio.roughcut.film_store.run_film_checks', self._failing_runner):
                status, body = reg.dispatch(ctx, 'film.add', {
                    'projectId': project['id'], 'revision': 1, 'sourceKind': 'manual',
                    'exportId': 'exp_ok', 'localRef': str(src), 'sha256': sha,
                })
            self.assertEqual(status, 200)
            vid = body['data']['versionId']
            self.assertEqual(body['data']['state'], 'check_failed')
            with patch('studio.roughcut.film_store.run_film_checks', self._passing_runner):
                status, body = reg.dispatch(ctx, 'film.add', {
                    'projectId': project['id'], 'revision': 1, 'sourceKind': 'manual',
                    'exportId': 'exp_ok', 'localRef': f'version:{vid}', 'sha256': sha, 'recheck': True,
                })
            self.assertEqual(status, 200)
            self.assertEqual(body['data']['state'], 'ready')
            self.assertEqual(body['data']['versionId'], vid)

    def test_film_page_static_contract(self):
        import re
        js_path = Path(__file__).resolve().parents[1] / 'studio/static/pages/film.js'
        text = js_path.read_text(encoding='utf-8')
        for design_id in ('film-head', 'film-steps', 'film-sub', 'film-player', 'film-versions'):
            self.assertIn(f'data-design-id="{design_id}"', text)
        self.assertNotIn('data-design-id="film-checks"', text)
        self.assertNotIn('data-design-id="film-bar"', text)
        self.assertIn('data-slot="checks"', text)
        self.assertIn('data-slot="bar"', text)
        self.assertIsNone(re.search(r'font-size\s*:\s*\d', text))
        self.assertIsNone(re.search(r'#[0-9a-fA-F]{3,8}\b', text))
        # Ensure :hover rules live inside @media (hover:hover)
        outside_hover = re.sub(r'@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}', '', text)
        self.assertNotIn(':hover', outside_hover)

    def test_edit_film_add_binds_delivered_handoff_and_repairs_unreadable(self):
        import os
        from unittest.mock import patch
        from studio.desk.registry import Registry
        from studio.project_store import ProjectStore
        from studio.routes import RequestContext, edit as edit_routes
        from studio.roughcut.film_store import list_films
        from studio.server import StudioApplication

        with patch.dict(os.environ, {'LOCAL_MEDIA_ROOT': str(self.media), 'PHOTO_STUDIO_VIDEO_WORKSPACE': str(self.media), 'PHOTO_STUDIO_VIDEO_BINDING': ''}):
            app = StudioApplication(ProjectStore(self.state))
            project = app.store.create_project(title='绑定测试', local_workspace=str(self.media))
            (self.media / 'source.mp4').write_bytes(b'source-fixture-video')
            exports = self.media / 'exports'
            exports.mkdir()
            identity = {'jobId': 'job_e06b', 'photoProjectId': project['id'], 'photoProjectRevision': 1}
            delivered_identity = fixture_module.deliver_fixture(app, self.media, identity)

            reg = Registry()
            edit_routes.register(reg)
            ctx = RequestContext(app=app, headers={}, method='POST', path='/api/desk/run/film.add', params={}, query='')

            # ① Valid delivered handoff -> bound_identity with matching jobId
            src1, sha1 = self._make_file('exports/bound.mp4', b'bound-video-bytes')
            with patch('studio.roughcut.film_store.run_film_checks', self._passing_runner):
                status, body = reg.dispatch(ctx, 'film.add', {
                    'projectId': project['id'], 'revision': 1, 'sourceKind': 'direct',
                    'exportId': 'exp_bound', 'localRef': str(src1), 'sha256': sha1,
                })
            self.assertEqual(status, 200)
            self.assertTrue(body['data']['bound'])
            self.assertEqual(body['data']['origin']['mode'], 'bound_identity')
            self.assertEqual(body['data']['origin']['identity']['jobId'], delivered_identity['jobId'])

            # ② Corrupt delivered handoff file -> binding_unreadable, film still saved
            handoff_file = self.media / 'video-inputs' / delivered_identity['jobId'] / 'video.json'
            good_bytes = handoff_file.read_bytes()
            handoff_file.write_text('{corrupt json', encoding='utf-8')
            src2, sha2 = self._make_file('exports/unreadable.mp4', b'unreadable-video-bytes')
            with self.assertLogs('studio.routes.edit', level='WARNING') as logs:
                with patch('studio.roughcut.film_store.run_film_checks', self._passing_runner):
                    status, body = reg.dispatch(ctx, 'film.add', {
                        'projectId': project['id'], 'revision': 1, 'sourceKind': 'direct',
                        'exportId': 'exp_unreadable', 'localRef': str(src2), 'sha256': sha2,
                    })
            self.assertEqual(status, 200)
            unreadable_vid = body['data']['versionId']
            self.assertFalse(body['data']['bound'])
            self.assertEqual(body['data']['origin']['mode'], 'binding_unreadable')
            joined_logs = '\n'.join(logs.output)
            self.assertNotIn(str(self.media), joined_logs)
            self.assertNotIn('绑定测试', joined_logs)

            # ③ Repair handoff and re-receive the same file -> upgraded in place to bound_identity
            handoff_file.write_bytes(good_bytes)
            with patch('studio.roughcut.film_store.run_film_checks', self._passing_runner):
                status, body = reg.dispatch(ctx, 'film.add', {
                    'projectId': project['id'], 'revision': 1, 'sourceKind': 'direct',
                    'exportId': 'exp_unreadable', 'localRef': str(src2), 'sha256': sha2,
                })
            self.assertEqual(status, 200)
            self.assertTrue(body['data']['deduped'])
            self.assertEqual(body['data']['versionId'], unreadable_vid)
            self.assertTrue(body['data']['bound'])
            self.assertEqual(body['data']['origin']['mode'], 'bound_identity')
            self.assertEqual(body['data']['origin']['identity']['jobId'], delivered_identity['jobId'])
            listed = list_films(self.state, project_id=project['id'])
            self.assertEqual(len(listed['versions']), 2)
            self.assertEqual(len(list((self.state / 'films').rglob('film.mp4'))), 2)

    def test_project_meta_and_film_steps_surface_unreadable(self):
        import os
        import shutil
        import subprocess
        from unittest.mock import patch
        from studio.desk.registry import Registry
        from studio.project_store import ProjectStore
        from studio.routes import RequestContext, edit as edit_routes
        from studio.server import StudioApplication

        with patch.dict(os.environ, {'LOCAL_MEDIA_ROOT': str(self.media)}):
            app = StudioApplication(ProjectStore(self.state))
            project = app.store.create_project(title='五步读不到', local_workspace=str(self.media))
            project['sourceMode'] = 'workspace'
            reg = Registry()
            edit_routes.register(reg)
            ctx = RequestContext(app=app, headers={}, method='POST', path='/api/desk/run/film.list', params={}, query='')
            with patch.object(app.store, 'get_project', return_value=project):
                with patch.object(app.media_review, 'piece', side_effect=OSError('disk offline')):
                    with self.assertLogs('studio.routes.edit', level='WARNING'):
                        status, body = reg.dispatch(ctx, 'film.list', {'projectId': project['id']})
            self.assertEqual(status, 200)
            self.assertEqual(body['data']['steps'], {'state': 'unreadable'})

        root = Path(__file__).resolve().parents[1]
        js_path = root / 'studio/static/pages/film.js'
        js_src = js_path.read_text(encoding='utf-8')
        workframe_path = root / 'studio/static/ui/workframe.js'
        workframe_src = workframe_path.read_text(encoding='utf-8')
        self.assertIn('workSteps(', js_src)
        node = shutil.which('node')
        if node:
            workframe_url = workframe_path.as_uri()
            script = (
                f"import {{workSteps}} from {workframe_url!r};\n"
                "const desk = {\n"
                "  steps: [\n"
                "    {id: 'assets', title: '素材', note: '没读到', state: 'unreadable'},\n"
                "    {id: 'shots', title: '挑镜头', note: '没读到', state: 'unreadable'},\n"
                "    {id: 'cut', title: '配乐卡点', note: '没读到', state: 'unreadable'},\n"
                "    {id: 'edit', title: '精修', note: '没读到', state: 'unreadable'},\n"
                "    {id: 'film', title: '成片', note: '没读到', state: 'unreadable'},\n"
                "  ],\n"
                "};\n"
                "console.log(workSteps(desk, {screen: 'film'}));\n"
            )
            res = subprocess.run(
                [node, '--input-type=module', '-e', script],
                check=True,
                capture_output=True,
                text=True,
            )
            html = res.stdout
            for label in ('素材', '挑镜头', '配乐卡点', '精修', '成片'):
                self.assertIn(label, html)
            self.assertEqual(html.count('没读到'), 5)
            self.assertEqual(html.count('wf-unreadable'), 5)
            self.assertNotIn('wf-done', html)
            self.assertNotIn('class="done"', html)
        else:
            self.assertIn("'unreadable'", workframe_src)
            self.assertIn('wf-unreadable', workframe_src)

    def test_extract_video_meta_unreadable_marks_picture_and_duration_not_checked(self):
        from studio.roughcut.film_checks import extract_video_meta, run_film_checks

        src, _ = self._make_file('meta_fail.mp4', b'not-a-real-video')

        def bad_probe(_path):
            raise OSError('ffprobe boom')

        with self.assertLogs('studio.roughcut.film_checks', level='WARNING'):
            meta = extract_video_meta(src, probe=bad_probe)
        self.assertEqual(meta, {'unreadable': True})

        def pass_decode_inspector(_video, **_kwargs):
            return {
                'status': 'passed',
                'checks': [
                    {'check': 'decode', 'status': 'passed', 'error_codes': [], 'details': {}},
                    {'check': 'tracks', 'status': 'passed', 'error_codes': [], 'details': {'video_tracks': 1, 'audio_tracks': 1}},
                ],
            }

        with self.assertLogs('studio.roughcut.film_checks', level='WARNING'):
            checked = run_film_checks(
                src,
                source_kind='manual',
                inspector=pass_decode_inspector,
                probe=bad_probe,
            )
        by_id = {row['id']: row for row in checked['checks']}
        for check_id in ('picture', 'duration'):
            self.assertNotEqual(by_id[check_id]['status'], 'pass')
            self.assertIn('没查成', by_id[check_id]['detail'])

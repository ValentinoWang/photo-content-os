"""Studio reads identity-bound PF results and stores an explicit local preference."""
import hashlib
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from studio.project_store import ProjectStore, ProjectStoreError
from studio.server import StudioApplication


def deliver_fixture(app, workspace, identity, **content):
    """Stage the same package the installed watch delivers, with synthetic inputs."""
    from media_ops.media_project_selection import StudioSelectionPort
    from test_p1a_installed_watch import DEVICE, build_package
    from bridge.openclaw_product_contract import video_digest

    descriptor, _, _, _ = build_package(identity['photoProjectId'], identity['photoProjectRevision'],
                                        job_id=identity['jobId'])
    descriptor.update(content)
    descriptor['identity']['confirmedContentDigest'] = video_digest({
        'script': descriptor['script'], 'shots': descriptor['shots'], 'animations': descriptor['animations'],
        'documentRef': descriptor['documentRef'], 'narrationCacheKey': None,
    })
    project_id = identity['photoProjectId']
    request = {'request_id': 'request_' + identity['jobId'], 'public_variant_id': descriptor['identity']['publicVariantId'],
               'public_account_id': descriptor['public_account_id'], 'public_session_id': 'session_fixture',
               'expected_work_revision': 1, 'expires_at': '2099-01-01T00:00:00+00:00', 'revision': 1}
    port = StudioSelectionPort(app.store, device_id=DEVICE, workspace=workspace,
                               confirm=lambda _: {'confirmed': True, 'selection_mode': 'existing', 'project_id': project_id})
    selection = port.select_project(request)['local_selection']
    ref = f"video-inputs/{identity['jobId']}/video.json"
    StudioHandoffTests.write(workspace / ref, descriptor)
    StudioHandoffTests.write((workspace / ref).with_name('handoff.json'), descriptor['mxHandoff'])
    port.stage_handoff(descriptor, ref, selection)
    return descriptor['identity']


class StudioHandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ps-studio-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.media = self.root / 'media'
        self.media.mkdir()
        self.app = StudioApplication(ProjectStore(self.root / 'state'))
        from edit_backends.registry import describe_backends
        self.app.video_workflow.probes = [{**r, 'probe': {'id':r['id'],'installed':False,'version':None,'runnable':False,'status':'unavailable','reason':'fixture'}} for r in describe_backends()]
        self.project = self.app.store.create_project(title='交接测试', local_workspace=str(self.media))
        self.identity = {'jobId': 'job_ps', 'photoProjectId': self.project['id'], 'photoProjectRevision': 1}
        self.write(self.media / 'video.json', {'scope': 'video_handoff_v1', 'identity': self.identity, 'shots': [], 'animations': []})
        self.run = self.media / 'runs' / hashlib.sha256(b'job_ps').hexdigest()[:32]
        self.run.mkdir(parents=True)
        self.write(self.run / 'native-suggest.json', {'duration': 10, 'precision': 'word', 'auto_cut_allowed': True, 'suggestions': [
            {'type':'repetition', 'start':1, 'end':2, 'evidence_text':'重说', 'auto_cut_allowed':True},
            {'type':'repetition', 'start':3, 'end':4, 'evidence_text':'只复核', 'auto_cut_allowed':False}]})
        self.env = patch.dict(os.environ, {'LOCAL_MEDIA_ROOT': str(self.media), 'PHOTO_STUDIO_VIDEO_WORKSPACE': str(self.media), 'PHOTO_STUDIO_VIDEO_BINDING':'', 'MEDIAPILOT_VIDEO_TOOLS_REPORT':'', 'OPENCLAW_MEDIA_VIDEO_TOOLS_REPORT':''})
        self.env.start()
        self.addCleanup(self.env.stop)

    @staticmethod
    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding='utf-8')

    def projection(self):
        return self.app.video_handoff_projection(self.project['id'])

    def tool_report(self, **changes):
        now = datetime.now(timezone.utc)
        editor = {'toolId':'chatcut', 'installed':True, 'version':'0.6.9', 'status':'unavailable', 'reasonCode':'not_logged_in', 'evidenceKind':'none', 'checkedAt':now.isoformat(), 'expiresAt':(now+timedelta(minutes=5)).isoformat()}
        editor.update(changes)
        path=self.root/'tools.json'
        self.write(path, {'editor':editor})
        os.environ['MEDIAPILOT_VIDEO_TOOLS_REPORT']=str(path)

    def test_studio_url_always_identifies_the_root(self):
        for origin in ('http://127.0.0.1:8765', 'http://127.0.0.1:8765/', 'http://localhost:8765'):
            with self.subTest(origin=origin):
                self.app.video_workflow.origin = origin
                self.assertEqual(self.projection()['studioUrl'], origin.rstrip('/') + '/')
        self.app.video_workflow.origin = None
        self.assertIsNone(self.projection()['studioUrl'])

    def test_installation_does_not_prove_login_or_handshake(self):
        data=self.projection()
        self.assertIsNone(data['tools']['chatcut']['login'])
        self.assertFalse(data['tools']['chatcut']['handshake'])
        self.assertIsNone(data['tools']['chatcut']['projectUrl'])

    def test_five_tool_levels_and_expiry(self):
        self.app.video_editor_choice(self.project['id'], {'editor':'chatcut','revision':1})
        self.tool_report(installed=False)
        self.assertFalse(self.projection()['tools']['chatcut']['installed'])
        self.tool_report()
        self.assertFalse(self.projection()['tools']['chatcut']['login'])
        self.tool_report(reasonCode='logged_in', evidenceKind='command_probe')
        self.assertTrue(self.projection()['tools']['chatcut']['login'])
        self.assertFalse(self.projection()['tools']['chatcut']['handshake'])
        self.tool_report(status='online', reasonCode='probe_ok', evidenceKind='mcp_handshake')
        self.assertEqual(self.projection()['state'],'connected')
        self.assertIsNone(self.projection()['tools']['chatcut']['projectRef'])
        self.tool_report(status='online', evidenceKind='process_probe')
        self.assertFalse(self.projection()['tools']['chatcut']['handshake'])
        self.tool_report(status='online', evidenceKind='mcp_handshake', expiresAt='2000-01-01T00:00:00+00:00')
        self.assertFalse(self.projection()['tools']['chatcut']['handshake'])

    def test_review_only_and_sentence_precision(self):
        data=self.projection()
        self.assertEqual([s['automatic'] for s in data['suggestions']],[True,False])
        self.write(self.run/'native-suggest.json', {'duration':10,'precision':'sentence','suggestions':[{'type':'repetition','start':1,'end':2,'auto_cut_allowed':True}]})
        self.assertFalse(self.projection()['suggestions'][0]['automatic'])

    def test_choice_persists_without_changing_project_or_receipts(self):
        before=self.app.store.get_project(self.project['id'])
        self.write(self.run/'handoff_manifest.json', {'private':'unchanged'})
        old=(self.run/'handoff_manifest.json').read_bytes()
        # Legacy unsaved-preference fixture (P27: new-work Concat default is owned by B10).
        self.assertEqual(self.app.video_editor_choice(self.project['id']), {'editor':'otio_kdenlive','method':'external','revision':1})
        chosen=self.app.video_editor_choice(self.project['id'], {'editor':'openfilm','method':'external','revision':1})
        self.assertEqual(chosen, {'editor':'openfilm','method':'external','revision':2})
        restarted=StudioApplication(ProjectStore(self.root/'state'))
        self.assertEqual(restarted.video_editor_choice(self.project['id']),chosen)
        self.assertEqual(before,self.app.store.get_project(self.project['id']))
        self.assertEqual(old,(self.run/'handoff_manifest.json').read_bytes())
        with self.assertRaises(ProjectStoreError):
            self.app.video_editor_choice(self.project['id'],{'editor':'otio_kdenlive','method':'external','revision':1})
        with self.assertRaises(ProjectStoreError):
            self.app.video_editor_choice(self.project['id'],{'editor':'unknown','revision':2})

    def test_candidate_identity_and_waveform_source_are_required(self):
        def candidate(identity,source='source',peaks=None):
            self.write(self.media/'candidate.json', {'candidate':{'identity':identity,'durationSeconds':9,'sourceDurationSeconds':10,'frameCount':270,'checks':{'playable':'pass'}}, 'progress':{'waveformSource':source,'waveformPeaks':[0,.5,1] if peaks is None else peaks}})
        candidate(self.identity)
        self.assertEqual(self.projection()['state'],'returned')
        self.assertEqual(self.projection()['waveformPeaks'],[0,.5,1])
        candidate(self.identity,'narration')
        self.assertEqual(self.projection()['waveformPeaks'],[])
        candidate(self.identity,peaks=[1.2])
        self.assertEqual(self.projection()['waveformPeaks'],[])
        candidate({**self.identity,'photoProjectRevision':2})
        self.assertEqual(self.projection()['candidate'],{})

    def test_uploaded_requires_existing_agent_journal(self):
        self.write(self.media/'candidate.json', {'candidate':{'identity':self.identity,'sourceDurationSeconds':10}})
        self.assertFalse(self.projection()['uploaded'])
        self.write(self.run/'video-result-1.json', {'result_status':'succeeded','video_result':{'identity':self.identity,'candidateArtifact':{'artifactId':'c'},'previewArtifact':{'artifact':{'artifactId':'p'}},'subtitleArtifact':{'artifactId':'s'}}})
        self.assertTrue(self.projection()['uploaded'])

    def test_stale_project_and_symlink_escape_fail_closed(self):
        self.app.store.update_project(self.project['id'],{'title':'新版本'},expected_revision=1)
        self.assertIsNone(self.projection())
        outside=self.root/'outside.json'
        self.write(outside,{'private':'secret'})
        link=self.media/'leak.json';link.symlink_to(outside)
        self.assertEqual(self.app._video_json(self.media,'leak.json'),{})
        self.assertNotIn(str(self.root),json.dumps(self.app.video_editor_choice(self.project['id'])))

    def test_empty_source_refs_direct_handoff_projects_without_missing_error(self):
        from media_ops.media_project_selection import StudioSelectionPort
        from test_p1a_installed_watch import DEVICE, build_package
        from bridge.openclaw_product_contract import video_digest

        empty_dir = self.media / 'direct-empty'
        empty_dir.mkdir(parents=True, exist_ok=True)
        project = self.app.store.create_project(title='无录像直出', local_workspace=str(empty_dir))
        descriptor, _, _, _ = build_package(project['id'], project['revision'], job_id='job_ps_direct_empty')
        descriptor['line'] = 'direct'
        descriptor['identity']['confirmedContentDigest'] = video_digest({
            'script': descriptor['script'], 'shots': descriptor['shots'], 'animations': descriptor['animations'],
            'documentRef': descriptor['documentRef'], 'narrationCacheKey': None,
        })
        request = {'request_id': 'request_ps_direct_empty', 'public_variant_id': descriptor['identity']['publicVariantId'],
                   'public_account_id': descriptor['public_account_id'], 'public_session_id': 'session_fixture',
                   'expected_work_revision': 1, 'expires_at': '2099-01-01T00:00:00+00:00', 'revision': 1}
        port = StudioSelectionPort(
            self.app.store, device_id=DEVICE, workspace=self.media,
            confirm=lambda _: {'confirmed': True, 'selection_mode': 'existing', 'project_id': project['id'], 'takes': []},
        )
        chosen = port.select_project(request)['local_selection']
        ref = 'video-inputs/job_ps_direct_empty/video.json'
        self.write(self.media / ref, descriptor)
        self.write((self.media / ref).with_name('handoff.json'), descriptor['mxHandoff'])
        port.stage_handoff(descriptor, ref, chosen)

        ctx = self.app.video_workflow.context(project['id'])
        self.assertIsNone(ctx['source'])
        self.assertEqual(ctx['binding']['source_refs'], [])
        proj = self.app.video_handoff_projection(project['id'])
        self.assertEqual(proj['line'], 'direct')
        self.assertEqual([m for m in proj['materials'] if m['role'] == 'original'], [])
        full = self.app.video_workflow.projection(project['id'], proj, ctx=ctx)
        self.assertEqual(full['line'], 'direct')


if __name__ == '__main__':
    unittest.main()

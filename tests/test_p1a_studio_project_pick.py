"""The real Studio routes and installed watch share a durable project selection."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import subprocess
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
import test_p1a_installed_watch as watch
from test_p1a_installed_watch import installed, world  # noqa: F401

import media_ops.media_project_selection as selection
from studio.server import serve


ROOT = '/api/project-selections'


def read_request(**fields):
    return {
        'request_id': 'request_local',
        'public_variant_id': 'variant_local',
        'public_account_id': 'account_local',
        'public_session_id': 'session_local',
        'expected_work_revision': 3,
        'revision': 1,
        'expires_at': (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
        **fields,
    }


@contextmanager
def studio(world):
    server = serve(state_dir=world.state_dir, port=0)
    thread = Thread(target=server.serve_forever)
    thread.start()
    origin = f'http://127.0.0.1:{server.server_port}'
    csrf = None

    def call(path, body=None):
        from tests._studio_page import approve_ask, session_cookie

        def send():
            kwargs = {}
            if body is not None:
                cookie, page_origin = session_cookie(server)
                kwargs = {'data': json.dumps(body).encode(), 'headers': {
                    'Content-Type': 'application/json', 'X-Content-OS-CSRF': csrf,
                    'Origin': page_origin, 'Cookie': cookie,
                }}
            try:
                with urlopen(Request(origin + path, **kwargs), timeout=5) as response:
                    return response.status, json.load(response)
            except HTTPError as error:
                with error:
                    return error.code, json.load(error)

        status, parsed = send()
        if status == 428 and body is not None and isinstance(parsed, dict) and parsed.get('askId'):
            d_status, d_body = approve_ask(server, parsed['askId'], csrf)
            assert d_status == 200, d_body
            return send()
        return status, parsed

    try:
        csrf = call('/api/bootstrap')[1]['csrfToken']
        yield call
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def agent_port(world):
    inbox = selection.StudioConfirmationStore(selection.selection_root(world.media))
    return selection.StudioSelectionPort(world.store, device_id=watch.DEVICE, workspace=world.workspace,
                                         confirm=inbox.provider, media_root=world.media)


def test_project_id_is_kept_for_each_same_named_project_after_studio_restart(world, monkeypatch):
    anchor = datetime(2026, 11, 26, 3, 5, tzinfo=timezone.utc)
    monkeypatch.setattr(selection, '_now', lambda: anchor)
    first = read_request(expires_at=(anchor + timedelta(hours=24)).isoformat())
    second = read_request(request_id='request_local_two', expected_work_revision=4,
                          expires_at=(anchor + timedelta(hours=24, minutes=1)).isoformat())
    port = agent_port(world)
    assert port.select_project(first) == port.select_project(second) == {'status': 'pending'}
    with studio(world) as call:
        status, inbox = call(ROOT)
        assert status == 200
        assert [item['requestId'] for item in inbox['requests']] == [second['request_id'], first['request_id']]
        assert inbox['requests'][1]['defaultTitle'] == '策划台作品 11-26 11:05'
        assert inbox['requests'][1]['workRevision'] == 3
        assert inbox['projects'][0]['updatedAt'] >= inbox['projects'][1]['updatedAt']
        assert world.project['title'] == world.twin['title']
        for item, project in ((first, world.project), (second, world.twin)):
            assert call(f"{ROOT}/{item['request_id']}/confirm", world.decision(project))[0] == 200
        assert call(f"{ROOT}/{first['request_id']}/confirm", world.decision(world.twin))[0] == 409
        assert call(ROOT)[1]['requests'] == []
    with studio(world) as call:
        port = agent_port(world)
        for item, project in ((first, world.project), (second, world.twin)):
            result = port.select_project(item)['local_selection']
            assert result['project_id'] == project['id']
            assert call(f"/api/projects/{project['id']}")[1]['planningSource'] == {
                'workRevision': item['expected_work_revision'],
            }


def test_double_submit_and_parallel_watch_create_one_project(world):
    item = read_request()
    assert agent_port(world).select_project(item) == {'status': 'pending'}
    decision = {'confirmed': True, 'selection_mode': 'created', 'title': '新项目'}
    folder = world.media / 'p1a-projects' / item['request_id']
    folder.mkdir(parents=True)
    (folder / 'source.mp4').write_bytes(b'new take')
    with studio(world) as call, ThreadPoolExecutor(max_workers=2) as workers:
        path = f"{ROOT}/{item['request_id']}/confirm"
        assert list(workers.map(lambda _: call(path, decision)[0], range(2))) == [200, 200]
        results = list(workers.map(lambda _: agent_port(world).select_project(item), range(2)))
    assert results[0] == results[1]
    assert agent_port(world).select_project(item) == results[0]
    from edit_backends.registry import local_editor_choice
    assert local_editor_choice(world.state_dir, results[0]['local_selection']['project_id'])['editor'] == 'concat'
    assert [p['id'] for p in world.store.list_projects() if p['title'] == '新项目'] == [
        results[0]['local_selection']['project_id'],
    ]


def test_expired_request_is_hidden_and_confirmation_is_rejected(world):
    item = read_request(expires_at=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
    assert agent_port(world).select_project(item) == {'status': 'pending'}
    with studio(world) as call:
        assert call(ROOT)[1]['requests'] == []
        status, body = call(f"{ROOT}/{item['request_id']}/confirm", world.decision())
        assert status == 409
        assert body['error']['code'] == 'video_selection_expired'
        assert call(f"/api/projects/{world.project['id']}")[1]['planningSource'] is None


@pytest.mark.parametrize('contents', ['{', 'null'])
def test_damaged_request_is_a_read_failure(world, contents):
    item = read_request()
    port = agent_port(world)
    port.select_project(item)
    (port.root / 'pending' / f"{item['request_id']}.json").write_text(contents)
    with studio(world) as call:
        status, body = call(ROOT)
        assert status == 500
        assert body['error']['code'] == 'video_selection_store_invalid'


def test_installed_watch_confirms_the_real_studio_decision(installed, world, monkeypatch):
    # Reuse the installed-wheel harness and its Media/render doubles, without
    # supplying its confirmation substitute to the production CLI.
    # The project page probes the handed-off source, so give it a playable
    # synthetic clip. The older watch tests use placeholder bytes instead.
    source = world.store.local_workspace_path(world.twin['id']) / 'source.mp4'
    subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi',
                    '-i', 'color=c=black:s=32x32:r=30', '-t', '1', '-c:v', 'mpeg4', str(source)],
                   check=True, capture_output=True)
    call_with_double = 'wrapper.main(argv, confirmation_provider=provider)'
    assert watch._DRIVER.count(call_with_double) == 1
    monkeypatch.setattr(watch, '_DRIVER', watch._DRIVER.replace(call_with_double, 'wrapper.main(argv)'))
    started = world.watch(installed, cycles=1)
    assert started.returncode == 0, started.stderr
    assert world.lines('codes.jsonl') == ['video_selection_pending']
    with studio(world) as call:
        pending = call(ROOT)[1]['requests']
        assert [item['requestId'] for item in pending] == [world.request['request_id']]
        assert call(f"{ROOT}/{pending[0]['requestId']}/confirm", world.decision(world.twin))[0] == 200
        assert call(ROOT)[1]['requests'] == []
    confirmed = world.watch(installed, cycles=3)
    assert confirmed.returncode == 0, confirmed.stderr
    remote = world.remote()
    assert remote['consumed'] is True and len(remote['confirmations']) == 1
    assert remote['confirmations'][0]['project_id'] == world.twin['id']
    cards = selection.StudioConfirmationStore(agent_port(world).root).list_cards()
    assert cards[0]['cardState'] == 'confirmed'
    assert cards[0]['bindingId'] == remote['binding']['bindingId']
    with studio(world) as call:
        status, project = call(f"/api/projects/{world.twin['id']}")
        assert status == 200, project
        assert project['planningSource']['workRevision'] == pending[0]['workRevision']


def test_existing_work_persists_kdenlive_before_confirmation_and_rejects_broken_choice(world):
    from edit_backends.registry import local_editor_choice

    port, selected = watch.confirmed(world)
    assert local_editor_choice(world.state_dir, selected['project_id']) == {
        'editor': 'otio_kdenlive', 'method': 'external', 'revision': 1,
    }
    path, = (world.state_dir / 'settings/video-editors').glob('*.json')
    for content in ('null', '{', '{"editor":"unknown","revision":1}'):
        path.write_text(content)
        with pytest.raises(selection.SelectionError, match='editor_choice_unreadable'):
            port.select_project(dict(world.request, request_id='request_new'))
        assert path.read_text() == content
        assert not port._request_path('request_new').exists()


def test_missing_copy_does_not_create_a_project_or_confirm(world):
    decision = dict(confirmed=True, selection_mode='created', title='未备好')
    port = watch.new_port(world, decision)
    with pytest.raises(selection.SelectionError, match='video_source_unavailable'):
        port.select_project(world.request)
    assert not port._request_path(world.request['request_id']).exists()
    assert len(world.store.list_projects()) == 2


def test_expired_card_survives_and_reissue_can_be_confirmed(world, monkeypatch):
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(selection, '_now', lambda: now)
    port = agent_port(world)
    inbox = selection.StudioConfirmationStore(port.root)
    first = read_request(expires_at=(now + timedelta(hours=24)).isoformat())
    port.select_project(first)
    assert inbox.list_cards()[0]['cardState'] == 'pending'
    now += timedelta(hours=24)
    assert inbox.list_pending() == []
    assert inbox.list_cards()[0]['cardState'] == 'expired'
    with pytest.raises(selection.SelectionError, match='video_selection_expired'):
        inbox.submit(first['request_id'], world.decision())
    second = read_request(request_id='request_again', expires_at=(now + timedelta(hours=24)).isoformat())
    port.select_project(second)
    with pytest.raises(selection.SelectionError, match='video_identity_stale'):
        inbox.submit(second['request_id'], dict(world.decision(), selectionRevision=2))
    inbox.submit(second['request_id'], dict(world.decision(), selectionRevision=1))
    assert port.select_project(second)['status'] == 'confirmed'
    assert [card['cardState'] for card in inbox.list_cards()] == ['awaitingAck', 'expired']


def test_ordered_copies_are_frozen_and_rechecked_before_publication(world):
    folder = world.store.local_workspace_path(world.project['id'])
    second = folder / 'another.mov'
    second.write_bytes(b'second')
    decision = dict(world.decision(), takes=['source.mp4', 'another.mov'], projectRevision=1)
    port = watch.new_port(world, decision)
    events = []
    port.on_handoff = events.append
    _, chosen = watch.confirmed(world, port)
    descriptor, ref = watch.package(world, chosen)
    second.write_bytes(b'change')
    with pytest.raises(selection.SelectionError, match='video_identity_stale'):
        port.stage_handoff(descriptor, ref, chosen)
    assert not events and selection.read_run_record(port.root, watch.JOB) is None
    second.write_bytes(b'second')
    result = port.stage_handoff(descriptor, ref, chosen)
    assert port.stage_handoff(descriptor, ref, chosen) == result
    assert selection.read_run_record(port.root, watch.JOB)['source_refs'] == decision['takes']
    event, = events
    assert [take['ref'] for take in event['takes']] == decision['takes']
    assert event['binding']['sourceDigest'] == port.current_binding(world.request)['sourceDigest']
    assert event['binding']['sourceDigest'] != selection.freeze_selection(folder, decision['takes'][::-1])['sourceDigest']


def test_indexed_copy_keeps_repeated_ranges_and_editor_revision(world):
    from intake import asset_library_index as library
    from media import file_sha256
    from studio.desk.editor_choice import editor_choice

    source = world.store.local_workspace_path(world.project['id']) / 'source.mp4'
    index, _ = library.upsert_asset(library.empty_index(), dict(
        asset_id='a' * 32, source='batch', source_project=None, source_relative_path='original.mov',
        source_sha256=file_sha256(source), source_size=source.stat().st_size, title='片段', category='录像',
        card_path='cards/1.asset.md', tags=[], uses=[], public_status='待确认', cuts=[], icloud_copy=None, notes=''))
    library.save_index(world.state_dir / 'asset-library/index.json', index, expectedRevision=0)
    takes = [dict(assetId='a' * 32, version=1, ref='source.mp4', startMs=start, endMs=start + 100)
             for start in (500, 0)]
    decision = dict(world.decision(), takes=takes)
    port = watch.new_port(world, decision)
    takes[0]['version'] = 2
    with pytest.raises(selection.SelectionError, match='video_identity_stale'):
        port.select_project(world.request)
    takes[0]['version'] = 1
    _, chosen = watch.confirmed(world, port)
    saved = json.loads(port._request_path(chosen['request_id']).read_text())
    assert [t['startMs'] for t in saved['frozen']['sources']['takes']] == [500, 0]
    editor_choice(world.store, chosen['project_id'], dict(editor='concat', revision=1))
    desc, ref = watch.package(world, chosen)
    with pytest.raises(selection.SelectionError, match='video_identity_stale'):
        port.stage_handoff(desc, ref, chosen)
    assert port.current_binding(world.request) is None


def test_binding_update_must_match_old_project_and_generation_until_success(world, monkeypatch):
    port, chosen = watch.confirmed(world)
    descriptor, ref = watch.package(world, chosen)
    port.stage_handoff(descriptor, ref, chosen)
    before = port.current_binding(world.request)
    expected = {k: before[k] for k in ('bindingId', 'bindingGeneration')}
    update = dict(world.request, request_id='request_update', expectedBinding=expected)
    with pytest.raises(selection.SelectionError, match='video_identity_stale'):
        port.select_project(update)
    project = world.store.update_project(world.project['id'], {'title': '新版本'}, expected_revision=1)
    for wrong in (dict(expected, bindingId='binding_wrong'), dict(expected, bindingGeneration=2)):
        with pytest.raises(selection.SelectionError, match='video_identity_stale'):
            port.select_project(dict(update, expectedBinding=wrong))
    with pytest.raises(selection.SelectionError, match='video_identity_stale'):
        watch.new_port(world, world.decision(world.twin)).select_project(update)
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(selection, '_now', lambda: now)
    expired = dict(update, request_id='request_timeout', expires_at=(now + timedelta(hours=24)).isoformat())
    old = port.select_project(expired)['local_selection']
    now += timedelta(hours=24)
    desc, ref = watch.package(world, old, project=project, job_id='job_update', generation=4)
    desc['binding_id'] = 'binding_updated'
    (world.workspace / ref).write_bytes(watch.canonical(desc))
    with pytest.raises(selection.SelectionError, match='video_selection_expired'):
        port.stage_handoff(desc, ref, old)
    new = port.select_project(update)['local_selection']
    for bad in (dict(desc, binding_generation=5), dict(desc, binding_id=expected['bindingId'])):
        (world.workspace / ref).write_bytes(watch.canonical(bad))
        with pytest.raises(selection.SelectionError, match='video_identity_stale'):
            port.stage_handoff(bad, ref, new)
    assert port.current_binding(update) == before
    (world.workspace / ref).write_bytes(watch.canonical(desc))
    port.stage_handoff(desc, ref, new)
    assert port.current_binding(update) == dict(before, bindingId='binding_updated',
                                                bindingGeneration=4, projectRevision=2)
    assert selection.read_run_record(port.root, watch.JOB)['project_revision'] == 1
    run = selection.RefineRun(selection.delivered_context(world.store, project['id'], desc['identity']))
    run._begin_open()
    world.store.update_project(project['id'], {'title': '精修中'}, expected_revision=2)
    with pytest.raises(selection.SelectionError, match='video_identity_stale'):
        port.select_project(dict(world.request, request_id='request_refining'))
    assert run.opening_path.exists()
    assert port.current_binding(update)['bindingGeneration'] == 4


def _package_with_line(world, chosen, line_value, *, job_id='job_line_l26'):
    descriptor, data, meta, job = watch.build_package(
        chosen['project_id'], chosen['project_revision'], job_id=job_id, generation=3,
    )
    if line_value is not ...:
        descriptor['line'] = line_value
    ref = f'video-inputs/{job_id}/video.json'
    path = world.workspace / ref
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(watch.canonical(descriptor))
    (path.parent / 'handoff.json').write_bytes(watch.canonical(descriptor['mxHandoff']))
    return descriptor, ref, job


def test_explicit_empty_takes_distinguished_from_omitted_and_line_checked(world):
    folder = world.media / 'projects/empty'
    folder.mkdir(parents=True, exist_ok=True)
    empty_project = world.store.create_project(title='无录像直出', local_workspace=str(folder))

    # Omitted takes still requires exactly one video.
    with pytest.raises(selection.SelectionError, match='video_source_unavailable'):
        selection.freeze_selection(folder, None, state_dir=world.state_dir)

    # Explicit non-list takes is rejected.
    with pytest.raises(selection.SelectionError, match='video_source_unavailable'):
        watch.new_port(world, dict(confirmed=True, selection_mode='existing', project_id=empty_project['id'],
                                   takes='bad')).select_project(dict(world.request, request_id='request_bad_takes'))

    # Explicit empty takes freezes cleanly with a stable digest.
    first = selection.freeze_selection(folder, [], state_dir=world.state_dir)
    second = selection.freeze_selection(folder, [], state_dir=world.state_dir)
    assert first == second and first['takes'] == [] and first['sourceDigest'].startswith('sha256:')

    # Non-direct, missing, and unknown line values must all fail closed with video_source_unavailable.
    for idx, bad_line in enumerate(('spoken', 'teaching', ..., 'unknown_mode', 123)):
        req_id = f'request_bad_line_{idx}'
        job_id = f'job_bad_line_{idx}'
        decision = dict(confirmed=True, selection_mode='existing', project_id=empty_project['id'], takes=[])
        port = watch.new_port(world, decision)
        chosen = port.select_project(dict(world.request, request_id=req_id))['local_selection']
        desc, ref, _ = _package_with_line(world, chosen, bad_line, job_id=job_id)
        with pytest.raises(selection.SelectionError, match='video_source_unavailable') as raised:
            port.stage_handoff(desc, ref, chosen)
        assert raised.value.message == '这件要用录像，去制作台选一段'
        assert selection.read_run_record(port.root, job_id) is None
        assert port.current_binding(dict(world.request, request_id=req_id)) is None

    # Direct line stages cleanly with empty source_refs and no source kwarg in steps.
    decision = dict(confirmed=True, selection_mode='existing', project_id=empty_project['id'], takes=[])
    port = watch.new_port(world, decision)
    chosen = port.select_project(dict(world.request, request_id='request_direct_empty'))['local_selection']
    desc, ref, _ = _package_with_line(world, chosen, 'direct', job_id='job_direct_empty')
    result = port.stage_handoff(desc, ref, chosen)
    record = selection.read_run_record(port.root, 'job_direct_empty')
    assert result['job_id'] == 'job_direct_empty'
    assert record['source_refs'] == []
    assert 'source' not in record['steps'][0]['kwargs']
    assert port.current_binding(dict(world.request, request_id='request_direct_empty'))['sourceDigest'] == first['sourceDigest']


def test_created_work_with_explicit_empty_takes_stages_direct_and_waits(world, monkeypatch):
    import bridge.openclaw_video_execution as execution
    from media_ops.first_cut_gate import FirstCutPending
    from types import SimpleNamespace

    decision = dict(confirmed=True, selection_mode='created', title='新建直出', takes=[])
    port = watch.new_port(world, decision)
    req = dict(world.request, request_id='request_created_direct')
    chosen = port.select_project(req)['local_selection']
    desc, ref, _ = _package_with_line(world, chosen, 'direct', job_id='job_created_direct')
    run_binding = port.stage_handoff(desc, ref, chosen)
    record = selection.read_run_record(port.root, 'job_created_direct')
    assert record['source_refs'] == []

    # Without direct-deliver.json, execute() pauses on waiting message and never invokes editor steps.
    invoked = []
    catalog = SimpleNamespace(manifest={'catalog_digest': desc['identity']['catalogDigest']})
    registry = execution.PhotoNodeRegistry(
        catalog, None,
        binding_source=lambda: selection.resolve_run_binding(run_binding, store=world.store, device_id=watch.DEVICE),
    )
    monkeypatch.setattr(registry, '_invoke', lambda *a, **kw: invoked.append(a))
    monkeypatch.setattr(execution, '_component', lambda mod, name: RuntimeError)
    from pathlib import Path
    run_ref = 'runs/' + __import__('hashlib').sha256(b'job_created_direct').hexdigest()[:32]
    handoff_ref = Path(ref).with_name('handoff.json').as_posix()
    with pytest.raises(FirstCutPending, match='等你在制作台做好交回来'):
        registry.execute(
            {'type': 'edit.handoff', 'version': '1.0.0', 'outputs': ['handoff_manifest']},
            {'workspace_root': str(world.workspace), 'run_ref': run_ref, 'inputs': {'workspace_ref': handoff_ref}},
        )
    assert invoked == []


def test_compose_only_without_video_runs_for_all_lines(world, monkeypatch):
    import copy
    import hashlib
    from pathlib import Path
    from types import SimpleNamespace
    import bridge.openclaw_video_execution as execution
    from scripts.atomic_write import write_bytes_atomic

    project_root = world.media / 'projects/voice-only-compose'
    project_root.mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(project_root / 'voice.wav', b'RIFF-voice-only-compose')
    project = world.store.create_project(title='配音合成作品', local_workspace=str(project_root))

    for idx, line_value in enumerate((..., 'spoken', 'direct')):
        job_id = f'job_compose_only_{idx}'
        chosen = {'project_id': project['id'], 'project_revision': project['revision']}
        desc, ref, _ = _package_with_line(world, chosen, line_value, job_id=job_id)
        handoff = desc['mxHandoff']
        binding = {
            'identity': handoff['identity'],
            'handoff_digest': handoff['handoff_digest'],
            'creative_store': str(world.store.path),
            'project_root': str(project_root),
            'steps': [{'action': 'compose', 'function': 'compose', 'kwargs': {}}],
            'candidate_ref': 'outputs/candidate.json',
            'source_refs': ['voice.wav'],
        }
        invoked = []
        catalog = SimpleNamespace(manifest={'catalog_digest': desc['identity']['catalogDigest']})
        registry = execution.PhotoNodeRegistry(
            catalog, None, binding_source=lambda b=binding: copy.deepcopy(b),
        )
        monkeypatch.setattr(
            registry, '_invoke',
            lambda step, **kw: (invoked.append(step['action']), {'status': 'candidate', 'output': str(project_root / 'out.mp4')})[1],
        )
        monkeypatch.setattr(
            registry, '_candidate',
            lambda b, d, r, w, before, native, out, **kw: {
                'identity': b['identity'],
                'handoff_digest': b['handoff_digest'],
                'status': 'succeeded',
                'description': None,
                'checks': [],
                'subtitles': '',
                'preview': None,
            },
        )
        monkeypatch.setattr(execution, '_component', lambda mod, name: RuntimeError)
        run_ref = 'runs/' + hashlib.sha256(job_id.encode()).hexdigest()[:32]
        handoff_ref = Path(ref).with_name('handoff.json').as_posix()
        result = registry.execute(
            {'type': 'edit.handoff', 'version': '1.0.0', 'outputs': ['handoff_manifest']},
            {'workspace_root': str(world.workspace), 'run_ref': run_ref, 'inputs': {'workspace_ref': handoff_ref}},
        )
        assert invoked == ['compose']
        manifest = json.loads(Path(result['handoff_manifest']['local_path']).read_text(encoding='utf-8'))
        assert manifest['status'] == 'succeeded'
        assert manifest.get('failure_code') != 'video_source_unavailable'
        assert 'video_source_unavailable' not in json.dumps(manifest)


def test_editor_without_video_and_spoken_line_fails_with_video_source_unavailable(world, monkeypatch):
    import copy
    import hashlib
    from pathlib import Path
    from types import SimpleNamespace
    import bridge.openclaw_video_execution as execution
    from scripts.atomic_write import write_bytes_atomic

    project_root = world.media / 'projects/voice-only-editor'
    project_root.mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(project_root / 'voice.wav', b'RIFF-voice-only-editor')
    project = world.store.create_project(title='口播缺录像作品', local_workspace=str(project_root))

    for action in ('editor', 'kdenlive'):
        job_id = f'job_{action}_no_video_spoken'
        chosen = {'project_id': project['id'], 'project_revision': project['revision']}
        desc, ref, _ = _package_with_line(world, chosen, 'spoken', job_id=job_id)
        handoff = desc['mxHandoff']
        binding = {
            'identity': handoff['identity'],
            'handoff_digest': handoff['handoff_digest'],
            'creative_store': str(world.store.path),
            'project_root': str(project_root),
            'steps': [{'action': action, 'function': 'render', 'kwargs': {}}],
            'candidate_ref': 'outputs/candidate.json',
            'source_refs': ['voice.wav'],
        }
        invoked = []
        catalog = SimpleNamespace(manifest={'catalog_digest': desc['identity']['catalogDigest']})
        registry = execution.PhotoNodeRegistry(
            catalog, None, binding_source=lambda b=binding: copy.deepcopy(b),
        )
        monkeypatch.setattr(registry, '_invoke', lambda step, **kw: invoked.append(step['action']))
        monkeypatch.setattr(execution, '_component', lambda mod, name: RuntimeError)
        run_ref = 'runs/' + hashlib.sha256(job_id.encode()).hexdigest()[:32]
        handoff_ref = Path(ref).with_name('handoff.json').as_posix()
        with pytest.raises(RuntimeError, match='video_source_unavailable'):
            registry.execute(
                {'type': 'edit.handoff', 'version': '1.0.0', 'outputs': ['handoff_manifest']},
                {'workspace_root': str(world.workspace), 'run_ref': run_ref, 'inputs': {'workspace_ref': handoff_ref}},
            )
        assert invoked == []
        manifest_path = world.workspace / run_ref / 'handoff_manifest.json'
        assert manifest_path.is_file()
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        assert manifest['status'] == 'failed'
        assert manifest['failure_code'] == 'video_source_unavailable'


def test_inbox_submit_route_accepts_empty_takes_array():
    from studio.routes import base as base_routes

    submit_spec = next(spec for spec, _ in base_routes._bindings() if spec['op'] == 'inbox.submit')
    takes_schema = submit_spec['parameters']['properties']['takes']
    assert takes_schema['type'] == 'array'
    assert 'minItems' not in takes_schema


def test_direct_empty_takes_end_to_end_and_spoken_blocked_with_new_wheel(installed, world, tmp_path):
    import hashlib
    import os
    import subprocess
    from studio.roughcut import film_submit
    from test_direct_deliver import (
        _add_direct_film, _jid, _make_app_with_browser, _make_direct_mp4,
        _persist_direct_job, _probe_duration, _submit_via_browser, _wait_deliver_settled,
    )
    from unittest.mock import patch
    from scripts.atomic_write import atomic_write_text

    # Only run the descriptor-line wire check on a wheel that supports video_handoff_line_v1.
    probe = subprocess.run(
        [str(installed.python), '-c', 'import mediapilot.video_exchange as v; print(int(hasattr(v, "HANDOFF_LINE_CAPABILITY")))'],
        capture_output=True, text=True, check=True,
    )
    if probe.stdout.strip() != '1':
        pytest.skip('old mediapilot wheel does not support video_handoff_line_v1')

    driver = r"""
import base64, hashlib, json, os, sys
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

cfg = json.loads(sys.argv[1])
os.environ['LOCAL_MEDIA_ROOT'] = str(Path(cfg['workspace']).parent)
sys.path[:0] = [cfg['repo'], cfg['scripts'], cfg['tests']]
from mediapilot import cli
from mediapilot.agent import Agent, AgentState, AgentStateStore
from mediapilot.catalog import InstalledCatalog
from mediapilot.device_credentials import DeviceCredentialStore
from mediapilot.remote_client import RemoteClient
from media_ops.first_cut_gate import FirstCutPending
import bridge.openclaw_media_agent as wrapper
import bridge.openclaw_video_execution as execution
import test_p1a_installed_watch as watch
from test_p1a_installed_concat_return import DEVICE, Media as BaseMedia

class LineMedia(BaseMedia):
    def video_project_selection_confirm(self, device_id, request_id, **body):
        assert (device_id, request_id) == (DEVICE, self.state['request']['request_id'])
        descriptor, _, meta, self.job = watch.build_package(
            body['project_id'], body['project_revision'], job_id=cfg['job_id'], generation=3,
        )
        descriptor['line'] = cfg['line']
        data = watch.canonical(descriptor)
        meta = {**meta, 'sha256': 'sha256:' + hashlib.sha256(data).hexdigest(), 'sizeBytes': len(data)}
        self.job['video_handoff_artifact'] = meta
        self.state.update(consumed=True, job=self.job, descriptor=descriptor, meta=meta,
                          data=base64.b64encode(data).decode())
        self.save()
        return {'binding': {'bindingId': 'binding_fixture', 'bindingGeneration': 3, 'deviceId': DEVICE,
                            'publicAccountId': self.job['public_account_id'], 'photoProjectId': body['project_id'],
                            'photoProjectRevision': body['project_revision']}, 'selectionRevision': 2}

    def check(self, job, body):
        assert job == self.job['job_id'] and self.job['state'] == 'running'
        if 'lease_id' in body:
            assert body['lease_id'] == self.job['lease_id']
        if 'expected_revision' in body:
            assert body['expected_revision'] == self.job['revision']

    def video_artifact_upload(self, job, **body):
        self.check(job, body)
        raw = base64.b64decode(body['contentBase64'], validate=True)
        meta = {k: body[k] for k in ('artifactId', 'sha256', 'mimeType', 'sizeBytes')}
        meta['downloadPath'] = f"/media/api/jobs/{job}/video-artifacts/{meta['artifactId']}"
        self.state.setdefault('artifacts', {})[body['kind']] = {'meta': meta, 'content': body['contentBase64']}
        self.save()
        return {'artifact': meta}

    def job_result(self, job, **body):
        if body['result_status'] != 'succeeded':
            self.state['blocked'] = body
            return self.advance('blocked')
        self.check(job, body)
        artifacts = self.state['artifacts']
        candidate = json.loads(base64.b64decode(artifacts['candidate_json']['content']))
        self.state['works'] = {job: [candidate]}
        self.state['completed'] = body
        return self.advance('succeeded')

state = AgentStateStore(Path(cfg['agent_dir']) / 'state.json')
if not state.path.exists():
    state.save(AgentState(remote_base_url='https://fixture.invalid', device_id=DEVICE,
                          catalog_digest=InstalledCatalog().manifest['catalog_digest'], workspace=cfg['workspace']))

class Keyring:
    def __init__(self): self.values = {}
    def set_password(self, s, u, p): self.values[(s, u)] = p
    def get_password(self, s, u): return self.values.get((s, u))
    def delete_password(self, s, u): self.values.pop((s, u), None)

creds = DeviceCredentialStore(backend=Keyring())
creds.put_device(DEVICE, 'fixture-secret')
media = LineMedia(Path(cfg['remote']))
step_calls, pending_hits = [], []
real_invoke = execution.PhotoNodeRegistry._invoke

def spy_invoke(self, step, *args, **kwargs):
    step_calls.append(step.get('action'))
    return real_invoke(self, step, *args, **kwargs)

def run_cycles(self, **kwargs):
    for _ in range(cfg['cycles']):
        try:
            self.run_once()
        except FirstCutPending as exc:
            pending_hits.append(exc.reason)

with ExitStack() as stack:
    stack.enter_context(patch.object(execution.PhotoNodeRegistry, '_invoke', spy_invoke))
    stack.enter_context(patch.object(cli, 'RemoteClient', side_effect=lambda url, **_: RemoteClient(url, transport=media, retries=0)))
    stack.enter_context(patch.object(cli, 'DeviceCredentialStore', return_value=creds))
    stack.enter_context(patch.object(Agent, 'run_forever', run_cycles))
    rc = wrapper.main(['watch', '--agent-dir', cfg['agent_dir'], '--workspace', cfg['workspace'],
                       '--state-dir', cfg['state_dir']], confirmation_provider=lambda _: cfg['decision'])
print('L26_RESULT ' + json.dumps({'rc': rc, 'step_calls': step_calls, 'pending_hits': pending_hits}))
"""

    def run_line(w, line_value, job_id, proj_id, cycles=2):
        payload = {
            'repo': str(watch.ROOT), 'scripts': str(watch.ROOT / 'scripts'), 'tests': str(watch.ROOT / 'tests'),
            'agent_dir': str(w.agent_dir), 'workspace': str(w.workspace), 'state_dir': str(w.state_dir),
            'remote': str(w.remote_file), 'line': line_value, 'job_id': job_id, 'cycles': cycles,
            'decision': {'confirmed': True, 'selection_mode': 'existing', 'project_id': proj_id, 'takes': []},
        }
        env = {k: v for k, v in os.environ.items() if k != 'PYTHONPATH'}
        env.update(LOCAL_MEDIA_ROOT=str(w.media), HOME=str(w.home), PYTHONDONTWRITEBYTECODE='1')
        proc = subprocess.run([str(installed.python), '-c', driver, json.dumps(payload)],
                              capture_output=True, text=True, timeout=90, env=env)
        assert proc.returncode == 0, (proc.stdout[-1500:], proc.stderr[-1500:])
        line = next(l for l in proc.stdout.splitlines() if l.startswith('L26_RESULT '))
        return json.loads(line.split(' ', 1)[1])

    def build_world(sub):
        w = watch.World(tmp_path / sub)
        empty_dir = w.media / 'projects/empty'
        empty_dir.mkdir(parents=True, exist_ok=True)
        empty_project = w.store.create_project(title=f'空录像-{sub}', local_workspace=str(empty_dir))
        w.project = empty_project
        atomic_write_text(w.remote_file, json.dumps({
            'device_revision': 1, 'request': w.request, 'consumed': False, 'job': None,
        }), encoding='utf-8')
        return w, empty_project

    # 1) line=direct with takes=[] delivers end-to-end.
    w_direct, proj_direct = build_world('e2e-direct')
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv('LOCAL_MEDIA_ROOT', str(w_direct.media))
        wait_res = run_line(w_direct, 'direct', 'job_l26_direct', proj_direct['id'])
        assert wait_res['step_calls'] == [] and wait_res['pending_hits']
        app, browser, _ = _make_app_with_browser(w_direct.store)
        dj_id = _jid('l26direct')
        _persist_direct_job(app, proj_direct['id'], dj_id, kind='silent',
                            shots=[{'shotId': '01', 'dialogue': '', 'measuredSeconds': 1.2, 'estimatedSeconds': 1.2}])
        film_src = _make_direct_mp4(tmp_path / 'l26-silent.mp4', kind='silent', duration=1.2, size='288x512')
        v1 = _add_direct_film(app, project_id=proj_direct['id'], src_path=film_src, job_id=dj_id,
                              duration=_probe_duration(film_src))
        with patch('studio.desk.device.device_status', return_value={'running': True}):
            st, body = _submit_via_browser(
                app, browser,
                {'projectId': proj_direct['id'], 'versionId': v1['versionId'], 'deliver': True, 'key': 'k-l26-direct'},
            )
            assert st == 200, body
            settled = _wait_deliver_settled(app, proj_direct['id'])
        assert settled['state'] == 'sending', settled
        done = run_line(w_direct, 'direct', 'job_l26_direct', proj_direct['id'])
        assert done['step_calls'] == []
        remote = w_direct.remote()
        assert remote['job']['state'] == 'succeeded', remote.get('blocked')
        [candidate] = remote['works']['job_l26_direct']
        assert candidate['status'] == 'candidate'
        assert candidate['checks']['sourceUnchanged'] == 'pass'
        assert film_submit.deliver_state(app, proj_direct['id'])['state'] == 'delivered'

    # 2) line=spoken with takes=[] is blocked at stage with video_source_unavailable.
    w_spoken, proj_spoken = build_world('e2e-spoken')
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv('LOCAL_MEDIA_ROOT', str(w_spoken.media))
        run_line(w_spoken, 'spoken', 'job_l26_spoken', proj_spoken['id'])
        remote = w_spoken.remote()
        assert remote.get('blocked') is not None
        # Note: StudioSelectionPort._stage raises SelectionError('video_source_unavailable', '这件要用录像，去制作台选一段');
        # mediapilot 0.3.0 ProjectSelections.stage_handoff maps codes outside its 6-code allowlist to
        # video_studio_stage_failed, whereas mediapilot 0.4.0, 0.4.1, 0.5.0, 0.6.0, 0.7.0, 0.8.0 and 0.9.0 pass video_source_unavailable through directly.
        installed_version = installed.evidence['version']
        if installed_version == '0.3.0':
            assert remote['blocked']['failure_code'] == 'video_studio_stage_failed'
        elif installed_version in ('0.4.0', '0.4.1', '0.5.0', '0.6.0', '0.7.0', '0.8.0', '0.9.0'):
            assert remote['blocked']['failure_code'] == 'video_source_unavailable'
        else:
            pytest.fail(f'unexpected installed mediapilot version: {installed_version}')
        assert remote['job']['state'] == 'blocked'
        assert selection.read_run_record(selection.selection_root(w_spoken.media), 'job_l26_spoken') is None

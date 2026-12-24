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

"""Failure boundaries for Studio response streaming and inbox reads."""
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from studio.inbox_manifest import InboxManifestError, read_inbox_manifest
from studio.server import StudioApplication, _ResponseAborted


def studio_request(app, method, path, body=b'', **headers):
    request = object.__new__(app.handler())
    lines = {'Host': 'localhost', 'Content-Length': len(body), **headers}
    head = ''.join(f'{name}: {value}\r\n' for name, value in lines.items())
    request.rfile = io.BytesIO(f'{method} {path} HTTP/1.0\r\n{head}\r\n'.encode() + body)
    request.wfile = io.BytesIO()
    request.client_address = ('127.0.0.1', 12345)
    request.handle_one_request()
    head, result = request.wfile.getvalue().split(b'\r\n\r\n', 1)
    assert int(head.split(b'Content-Length: ')[1].splitlines()[0]) == len(result)
    return int(head.split()[1]), json.loads(result) if b'application/json' in head else result


def test_desk_http_startup_and_legacy_dispatch(tmp_path, monkeypatch):
    from studio import routes
    from studio.api_contract import build_openapi
    from studio.project_store import ProjectStore

    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(tmp_path))
    calls = []
    starts = []

    def handle(ctx, op, value):
        calls.append((ctx.path, op, value))
        return 202, {'ok': True, 'asks': [value['count']]}

    def startup(app):
        starts.append(app)
        app.registry.register('base', {
            'op': 'asks.preview', 'legacy': 'commandRoughcut', 'authorization': 'browser',
            'cost': False, 'stoppable': True, 'resumable': False,
            'parameters': {'type': 'object', 'required': ['count'],
                           'properties': {'count': {'type': 'integer'}}},
            'responses': {'202': {'type': 'object', 'required': ['ok', 'asks']}},
        }, handle)

    def authorize(ctx, op):
        if ctx.headers.get('X-Deny'):
            return 403, {'ok': False, 'error': {'code': 'denied'}}

    app = StudioApplication(ProjectStore(tmp_path / 'state'),
                            desk_hooks=routes.DeskHooks(startup=startup, authorize=authorize))
    status, catalog = studio_request(app, 'GET', '/api/desk/catalog')
    run = build_openapi(app.registry)['paths']['/api/desk/run/{op}']['post']
    assert status == 200 and catalog['operations'] == run['x-operations']
    assert '202' in run['responses'] and '200' not in run['responses']
    path = catalog['operations'][0]['path']
    old = '/api/review/pieces/example/roughcut/commands'
    headers = {'X-Content-OS-CSRF': app.csrf_token}
    body = b'{"count":2}'
    assert studio_request(app, 'POST', path, body)[0] == 403
    assert studio_request(app, 'POST', path, body, Origin='http://localhost:81', **headers)[0] == 403
    assert studio_request(app, 'POST', old, body, **headers, **{'X-Deny': '1'})[0] == 403
    assert studio_request(app, 'POST', path, b'{}', **headers)[0] == 400
    assert studio_request(app, 'GET', path)[0] == 404
    status, error = studio_request(app, 'POST', '/api/desk/run/missing', b'{}', **headers)
    assert status == 404 and error['error']['code'] == 'route_not_found'
    assert calls == []
    for target in (path, old):
        assert studio_request(app, 'POST', target, body, **headers) == (202, {'ok': True, 'asks': [2]})
    assert calls == [(target, 'asks.preview', {'count': 2}) for target in (path, old)]
    assert starts == [app]
    assert studio_request(app, 'GET', '/api/health')[1]['status'] == 'ready'
    assert studio_request(app, 'GET', '/api/projects')[1]['projects'] == []


def test_desk_guard_preserves_media_and_static_paths(tmp_path, monkeypatch):
    import studio.server as server
    from studio.routes import DeskHooks
    from studio.project_store import ProjectStore

    monkeypatch.setenv('LOCAL_MEDIA_ROOT', str(tmp_path))
    checked = []
    hooks = DeskHooks(authorize=lambda ctx, op: checked.append(op))
    app = StudioApplication(ProjectStore(tmp_path / 'state'), desk_hooks=hooks)
    headers = {'X-Content-OS-CSRF': app.csrf_token, 'X-Video-Identity': '{}'}
    data = b'\x00\xffsample'

    def receive(project, stream, length, identity):
        assert (project, stream.read(length), identity) == ('example', data, {})
        return {'received': length}

    app.video_workflow.receive = receive
    status, result = studio_request(app, 'POST', '/api/projects/example/video-return', data, **headers)
    assert status == 200 and result['videoHandoff']['received'] == len(data)
    preview = tmp_path / 'preview.mp4'
    preview.write_bytes(data)
    app.video_workflow.preview = lambda *_: preview
    assert studio_request(app, 'GET', '/api/projects/example/video-preview/one',
                          Range='bytes=2-4') == (206, b'sam')
    callback = b'{"projectId":"example","projectRevision":1,"outputPath":"unused"}'
    status, result = studio_request(app, 'POST', '/api/concat/return', callback)
    assert status == 403 and result['error']['code'] == 'invalid_ticket'
    assert checked == ['returnLocalVideo', 'getLocalVideoPreview', 'returnFromConcatDesktop']

    static = tmp_path / 'static'
    (static / 'js').mkdir(parents=True)
    (static / 'js/app.js').write_bytes(b'example')
    (static / 'index.html').write_bytes(b'index')
    (static / 'link').symlink_to(preview)
    monkeypatch.setattr(server, 'STATIC_ROOT', static)
    assert studio_request(app, 'GET', '/js/app.js')[1] == b'example'
    assert studio_request(app, 'GET', '/%2e%2e/preview.mp4')[0] == 404
    assert studio_request(app, 'GET', '/link')[0] == 404


class FailingWriter(io.BytesIO):
    def __init__(self, fail_at):
        super().__init__()
        self.calls = 0
        self.fail_at = fail_at

    def write(self, data):
        self.calls += 1
        if self.calls == self.fail_at:
            raise BrokenPipeError()
        return super().write(data)


def handler(writer):
    app = object.__new__(StudioApplication)
    app.video_workflow = SimpleNamespace(allowed_origin=lambda origin: False)
    instance = object.__new__(app.handler())
    instance.wfile = writer
    instance.headers = {}
    instance.request_version = 'HTTP/1.1'
    instance.command = 'GET'
    instance.requestline = 'GET / HTTP/1.1'
    instance._request_id = 'test'
    instance._response_started = False
    instance._response_bytes = 0
    return instance


@pytest.mark.parametrize('fail_at', [1, 2, 3])
def test_disconnect_never_sends_second_response(fail_at, caplog):
    writer = FailingWriter(fail_at)
    request = handler(writer)
    with pytest.raises(_ResponseAborted):
        request._stream_response(io.BytesIO(b'x' * (256 * 1024 + 1)), 200, 256 * 1024 + 1, 'video/mp4')
    assert request.close_connection
    assert writer.calls == fail_at
    assert 'client_disconnect' in caplog.text
    with pytest.raises(_ResponseAborted):
        request._handle_error(ValueError('failed'))
    assert writer.calls == fail_at
    assert handler(io.BytesIO())._response_started is False


def test_short_source_is_diagnosed_and_closed(caplog):
    request = handler(io.BytesIO())
    with pytest.raises(_ResponseAborted):
        request._stream_response(io.BytesIO(b'x'), 206, 2, 'video/mp4')
    assert 'source_short_read' in caplog.text
    assert 'client_disconnect' not in caplog.text
    assert request._response_bytes == 1


def test_inbox_read_digest_and_failure_reasons(tmp_path):
    path = tmp_path / 'ai-analysis' / 'media-manifest.json'
    with pytest.raises(InboxManifestError, match='missing'):
        read_inbox_manifest(tmp_path)
    path.parent.mkdir()
    raw = b'{"manifest_version": 1, "items": []}'
    path.write_bytes(raw)
    manifest, digest = read_inbox_manifest(tmp_path)
    assert manifest == json.loads(raw)
    assert digest == hashlib.sha256(raw).hexdigest()
    path.write_bytes(b'not json')
    with pytest.raises(InboxManifestError, match='malformed'):
        read_inbox_manifest(tmp_path)
    with pytest.raises(InboxManifestError, match='path_invalid'):
        read_inbox_manifest(Path('relative'))


@pytest.mark.parametrize(('header', 'status', 'body', 'content_range'), [
    ('bytes=1-2', 206, b'bc', b'Content-Range: bytes 1-2/4'),
    ('bytes=-2', 206, b'cd', b'Content-Range: bytes 2-3/4'),
    ('bytes=8-9', 416, b'', b'Content-Range: bytes */4'),
])
def test_media_range(tmp_path, header, status, body, content_range):
    path = tmp_path / 'media.mp4'
    path.write_bytes(b'abcd')
    writer = io.BytesIO()
    request = handler(writer)
    request.headers = {'Range': header}
    request._media(path)
    headers, actual_body = writer.getvalue().split(b'\r\n\r\n', 1)
    assert f' {status} '.encode() in headers
    assert content_range in headers
    assert f'Content-Length: {len(body)}'.encode() in headers
    assert actual_body == body


def _roughcut_request(monkeypatch, result=None, error=None, writer=None, method='GET'):
    import studio.server as server
    import studio.roughcut.application as roughcut

    monkeypatch.setattr(server, 'is_roughcut_route', lambda path: True)
    monkeypatch.setattr(server, 'is_registered_route', lambda method, path: True)

    def dispatch(*args):
        if error is not None:
            raise error
        return result

    monkeypatch.setattr(roughcut, 'dispatch', dispatch)
    out = writer if writer is not None else io.BytesIO()
    request = handler(out)
    request.path = '/api/synthetic'
    request.headers = {'Host': 'localhost'}
    request.rfile = io.BytesIO(b'')
    return request, out


def test_roughcut_open_failure_is_diagnosed_without_path(monkeypatch, tmp_path, caplog):
    from studio.roughcut.application import MediaSlice
    missing = tmp_path / 'private-name.mp4'
    result = MediaSlice(missing, 206, 'video/mp4', 0, 8, {})
    request, out = _roughcut_request(monkeypatch, result)
    assert request._roughcut_request('GET')
    assert out.getvalue().count(b'HTTP/1.0 ') == 1
    assert 'source_open_failed' in caplog.text
    assert str(missing) not in caplog.text


def test_roughcut_business_503_is_preserved(monkeypatch):
    from studio.roughcut.store import RoughcutError
    request, out = _roughcut_request(monkeypatch, error=RoughcutError('result_unreadable'))
    assert request._roughcut_request('GET')
    headers, body = out.getvalue().split(b'\r\n\r\n', 1)
    assert b' 503 ' in headers
    assert json.loads(body)['error']['code'] == 'result_unreadable'
    assert f'Content-Length: {len(body)}'.encode() in headers


def test_roughcut_auth_denial_never_calls_dispatch(monkeypatch):
    request, out = _roughcut_request(monkeypatch, result=(200, {'ok': True}))
    request.headers['Host'] = 'attacker.example'
    assert request._roughcut_request('GET')
    headers, body = out.getvalue().split(b'\r\n\r\n', 1)
    assert b' 403 ' in headers
    assert json.loads(body)['error']['code'] == 'host_forbidden'


@pytest.mark.parametrize('fail_at', [1, 2, 3])
def test_roughcut_disconnect_closes_file_and_does_not_retry(monkeypatch, tmp_path, fail_at):
    from studio.roughcut.application import MediaSlice
    path = tmp_path / 'sample.mp4'
    path.write_bytes(b'x' * (256 * 1024 + 1))
    result = MediaSlice(path, 206, 'video/mp4', 0, path.stat().st_size, {})
    writer = FailingWriter(fail_at)
    request, _ = _roughcut_request(monkeypatch, result, writer=writer)
    opened = []
    original = request._open_source
    def track_open(path, start):
        source = original(path, start)
        opened.append(source)
        return source
    request._open_source = track_open
    with pytest.raises(_ResponseAborted):
        request._roughcut_request('GET')
    assert writer.calls == fail_at
    assert len(opened) == 1 and opened[0].closed
    assert request.close_connection


def test_json_response_disconnect_cannot_start_error_response():
    writer = FailingWriter(2)
    request = handler(writer)
    with pytest.raises(_ResponseAborted):
        request._json(200, {'ok': True})
    with pytest.raises(_ResponseAborted):
        request._handle_error(ValueError('failure'))
    assert writer.calls == 2


def test_request_state_resets_on_same_connection():
    app = object.__new__(StudioApplication)
    app.video_workflow = SimpleNamespace(allowed_origin=lambda origin: False)
    class SyntheticHandler(app.handler()):
        protocol_version = 'HTTP/1.1'
        def do_GET(self):
            self._send(200, self.path.encode(), 'text/plain')
    request = object.__new__(SyntheticHandler)
    request.rfile = io.BytesIO(b'GET /one HTTP/1.1\r\nHost: localhost\r\n\r\nGET /two HTTP/1.1\r\nHost: localhost\r\n\r\n')
    request.wfile = io.BytesIO()
    request.client_address = ('127.0.0.1', 12345)
    request.server = SimpleNamespace(server_name='localhost', server_port=80)
    request.close_connection = False
    request.handle_one_request()
    first_id = request._request_id
    request.handle_one_request()
    assert first_id != request._request_id
    assert request.wfile.getvalue().count(b'HTTP/1.1 200 OK') == 2
    assert b'/oneHTTP/1.1 200 OK' in request.wfile.getvalue()
    assert request._response_bytes == len(b'/two')


def test_inbox_read_failures_are_distinct_and_path_confined(tmp_path, monkeypatch):
    root = tmp_path / 'workspace'
    root.mkdir()
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'media-manifest.json').write_text('{}')
    (root / 'ai-analysis').symlink_to(outside, target_is_directory=True)
    with pytest.raises(InboxManifestError, match='path_invalid'):
        read_inbox_manifest(root)
    (root / 'ai-analysis').unlink()
    (root / 'ai-analysis').mkdir()
    path = root / 'ai-analysis' / 'media-manifest.json'
    path.write_text('{}')
    original = Path.read_bytes
    def denied(self):
        if self == path:
            raise PermissionError('private path')
        return original(self)
    monkeypatch.setattr(Path, 'read_bytes', denied)
    with pytest.raises(InboxManifestError, match='read_failed'):
        read_inbox_manifest(root)


def test_source_error_is_not_a_disconnect(caplog):
    class BrokenSource:
        def read(self, size):
            raise OSError('private path')
    request = handler(io.BytesIO())
    with pytest.raises(_ResponseAborted):
        request._stream_response(BrokenSource(), 200, 10, 'video/mp4')
    assert 'source_read_failed' in caplog.text
    assert 'client_disconnect' not in caplog.text
    assert 'private path' not in caplog.text


def test_manifest_diagnostics_preserve_each_rejection_and_revision(tmp_path, caplog):
    from studio.project_store import ProjectStoreError
    root = tmp_path / 'workspace'
    root.mkdir()
    project = {'revision': 3}
    store = SimpleNamespace(local_workspace_path=lambda _: root, get_project=lambda _: project)
    app = object.__new__(StudioApplication)
    app.store = store
    for request_id in ('req-one', 'req-two'):
        with pytest.raises(ProjectStoreError) as exc:
            app.media_manifest('private-project', request_id)
        assert exc.value.code == 'inbox_manifest_missing'
    project['revision'] = 4
    with pytest.raises(ProjectStoreError):
        app.media_manifest('private-project', 'req-three')
    assert caplog.text.count('reason=missing') == 3
    assert 'revision=3' in caplog.text and 'revision=4' in caplog.text
    assert all('request=' + name in caplog.text for name in ('req-one', 'req-two', 'req-three'))
    assert str(root) not in caplog.text and 'private-project' not in caplog.text


def test_synthetic_streams_release_handles_threads_and_memory(tmp_path):
    import gc
    import os
    import threading
    import tracemalloc

    class DiscardWriter:
        def write(self, data):
            return len(data)
    path = tmp_path / 'sample.mp4'
    path.write_bytes(b'x' * (256 * 1024 + 1))
    request = handler(DiscardWriter())
    request.log_message = lambda *args: None
    opened = []
    open_source = request._open_source
    def track_open(path, start):
        source = open_source(path, start)
        opened.append(source)
        return source
    request._open_source = track_open
    def batch():
        for _ in range(100):
            request._response_started = False
            request._response_bytes = 0
            request._media(path)
        assert all(source.closed for source in opened)
        opened.clear()
    batch()
    gc.collect()
    fd_dir = '/proc/self/fd' if os.path.isdir('/proc/self/fd') else '/dev/fd'
    baseline_fds = len(os.listdir(fd_dir))
    baseline_threads = {t.ident for t in threading.enumerate()}
    already_tracing = tracemalloc.is_tracing()
    if not already_tracing:
        tracemalloc.start()
    try:
        gc.collect()
        before = tracemalloc.get_traced_memory()[0]
        batch()
        gc.collect()
        after = tracemalloc.get_traced_memory()[0]
        assert after - before < 2 * 1024 * 1024
        assert len(os.listdir(fd_dir)) == baseline_fds
        assert {t.ident for t in threading.enumerate()} == baseline_threads
    finally:
        if not already_tracing:
            tracemalloc.stop()


@pytest.mark.parametrize('fail_at', [1, 2, 3])
def test_media_disconnect_closes_file_and_next_connection_succeeds(tmp_path, fail_at):
    path = tmp_path / 'sample.mp4'
    path.write_bytes(b'x' * (256 * 1024 + 1))
    request = handler(FailingWriter(fail_at))
    opened = []
    original = request._open_source
    def track_open(path, start):
        source = original(path, start)
        opened.append(source)
        return source
    request._open_source = track_open
    with pytest.raises(_ResponseAborted):
        request._media(path)
    assert request.wfile.calls == fail_at
    assert len(opened) == 1 and opened[0].closed
    next_request = handler(io.BytesIO())
    next_request._json(200, {'ok': True})
    assert next_request.wfile.getvalue().count(b'HTTP/1.0 200 OK') == 1


def test_write_auth_denies_missing_csrf(monkeypatch):
    request, out = _roughcut_request(monkeypatch, result=(200, {'ok': True}))
    # The handler captures the application, so the token can be supplied by a
    # minimal application when constructing the handler for this request.
    app = object.__new__(StudioApplication)
    app.video_workflow = SimpleNamespace(allowed_origin=lambda origin: False)
    app.csrf_token = 'expected-token'
    request = object.__new__(app.handler())
    request.wfile = out
    request.rfile = io.BytesIO()
    request.path = '/api/synthetic'
    request.headers = {'Host': 'localhost', 'Content-Length': '0'}
    request.request_version = 'HTTP/1.1'
    request.command = 'POST'
    request.requestline = 'POST /api/synthetic HTTP/1.1'
    request._request_id = 'test'
    request._response_started = False
    request._response_bytes = 0
    assert request._roughcut_request('POST')
    headers, body = out.getvalue().split(b'\r\n\r\n', 1)
    assert b' 403 ' in headers
    assert json.loads(body)['error']['code'] == 'csrf_invalid'


def test_manifest_planner_validation_logs_version_and_digest(tmp_path, caplog):
    from studio.project_store import ProjectStoreError
    root = tmp_path / 'workspace'
    path = root / 'ai-analysis' / 'media-manifest.json'
    path.parent.mkdir(parents=True)
    raw = b'{"manifest_version": 1, "items": []}'
    path.write_bytes(raw)
    app = object.__new__(StudioApplication)
    app.store = SimpleNamespace(local_workspace_path=lambda _: root,
                                get_project=lambda _: {'revision': 9})
    plan = app.inbox_batch_plan('project-a', 'request-a')
    assert plan['input_manifest']['manifest_sha256'] == 'sha256:' + hashlib.sha256(raw).hexdigest()
    path.write_bytes(b'{"manifest_version": 1, "items": "bad"}')
    with pytest.raises(ProjectStoreError) as exc:
        app.inbox_batch_plan('project-a', 'request-b')
    assert exc.value.code == 'inbox_manifest_invalid'
    assert 'reason=validation_failed' in caplog.text
    assert 'revision=9' in caplog.text and 'request=request-b' in caplog.text
    assert str(root) not in caplog.text


def test_seek_failure_closes_source_and_is_diagnosed(caplog):
    class FailingSeek(io.BytesIO):
        def seek(self, offset, whence=0):
            raise OSError('private source')
    source = FailingSeek(b'abc')
    path = SimpleNamespace(open=lambda mode: source)
    request = handler(io.BytesIO())
    with pytest.raises(OSError):
        request._open_source(path, 0)
    assert source.closed
    assert 'source_seek_failed' in caplog.text
    assert 'private source' not in caplog.text

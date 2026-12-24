"""Work operations shared by the desk page and the local CLI."""
from __future__ import annotations

from contextlib import contextmanager

from studio.desk.sessions import DeskError
from studio.project_store import ProjectStore, ProjectStoreError, _public
from studio.settings.folders import FolderError, _inspect, _resolve, pick_folder


def _changed():
    return DeskError(409, 'version_changed', '作品或交来的稿子有变化，请重新读取。')


def _selection_title(app, selection_id):
    if not selection_id:
        return None
    for item in app.project_selection.list_pending():
        if item['requestId'] == selection_id:
            title = item.get('title') or item['defaultTitle']
            if not isinstance(title, str) or not title.strip():
                raise DeskError(503, 'selection_unreadable', '交来的稿子没读到。')
            return title.strip()
    raise _changed()


class _WorkWrite(ProjectStore):
    """Use the application's store lock and publish only after editor setup succeeds."""

    def __init__(self, app, folder, project_id=None, selection_id=None):
        self.app = app
        self.folder = folder
        self.project_id = project_id
        self.selection_id = selection_id

    @contextmanager
    def _transaction(self):
        with self.app.store._transaction() as data:
            yield data
            project = self._find(data, self.project_id) if self.project_id else data['projects'][-1]
            # The store lock may have been contended while the volume changed.
            if self.folder:
                local_path = project['local_workspace']['local_path']
                if _inspect(self.folder.path, self.app.store.state_dir) != self.folder:
                    raise FolderError()
                if not self.folder.external and local_path != str(self.folder.path):
                    raise FolderError()
                # An external selection never replaces a previously connected workspace.
                if not self.folder.external or not local_path:
                    project['sourceMode'] = self.folder.mode
            else:
                project['sourceMode'] = 'script'
            if self.selection_id:
                # Only a local association. Confirmation belongs to the approval page.
                project['selectionId'] = self.selection_id
            if self.project_id:
                self.choice = self.app._video_editor_choice(self.project_id)
            else:
                current = self.app._video_editor_choice(project['id'])
                self.choice = self.app._video_editor_choice(project['id'], {
                    'editor': 'concat', 'method': 'external', 'revision': current['revision'],
                })


def _detail(app, project, choice=None):
    workspace = project['local_workspace']
    if choice is None:
        choice = app._video_editor_choice(project['id'])
    mode = project.get('sourceMode', 'workspace' if workspace['connected'] else 'script')
    if mode not in {'selection', 'workspace', 'script'}:
        raise DeskError(503, 'works_unreadable', '项目没读到。')
    return dict(projectId=project['id'], revision=project['revision'], title=project['title'],
                workspaceLabel=workspace['label'], connected=workspace['connected'],
                editor=choice['editor'], fromDesk=bool(project.get('selectionId')),
                sourceMode=mode)


def connect_work(app, *, project_id, revision, folder_ref, selection_id=None):
    if type(revision) is not int:
        raise _changed()
    _selection_title(app, selection_id)
    folder = _resolve(app, folder_ref)
    writer = _WorkWrite(app, folder, project_id, selection_id)
    try:
        if folder.external:
            with writer._transaction() as data:
                project = writer._find(data, project_id)
                writer._revision(project, revision)
                writer._touch(project, 'user', 'source_selected', {})
            return dict(_detail(app, _public(project), writer.choice), sourceMode='selection')
        project = writer.connect_workspace(project_id, str(folder.path), expected_revision=revision)
    except ProjectStoreError as exc:
        if exc.code == 'revision_conflict':
            raise _changed() from exc
        raise
    return _detail(app, project, writer.choice)


def add_work(app, *, title=None, selection_id=None, folder_ref=None, project_id=None, revision=None):
    if project_id is not None:
        return connect_work(app, project_id=project_id, revision=revision, folder_ref=folder_ref,
                            selection_id=selection_id)
    default = _selection_title(app, selection_id)
    folder = _resolve(app, folder_ref) if folder_ref is not None else None
    name = (title or '').strip() or default or (folder.label if folder else '')
    writer = _WorkWrite(app, folder, selection_id=selection_id)
    workspace = str(folder.path) if folder and not folder.external else None
    project = writer.create_project(title=name, local_workspace=workspace)
    return _detail(app, project, writer.choice)


def _list(app, selection_id):
    rows = []
    for project in app.store.list_projects():
        row = _detail(app, project)
        # A new source is not an old project. Do not inspect unselected media.
        if row['sourceMode'] == 'workspace':
            piece = app.media_review.piece(project)
            row.update(groupId=piece['group_id'], groupTitle=piece.get('group_title', '其他作品'),
                       **{key: piece[key] for key in ('videos', 'photos', 'cover', 'pending', 'versions', 'status')})
        rows.append(row)
    return {'works': rows, 'defaultTitle': _selection_title(app, selection_id)}


def _handle(ctx, op, value):
    app = ctx.app
    try:
        if op == 'folders.pick':
            session = ctx.approval_session()
            if session is None:
                raise DeskError(403, 'denied', '请在本机制作台选择文件夹。')
            session.browser(ctx.headers)
            data = pick_folder(app, value.get('droppedPath'))
        elif op == 'works.list':
            data = _list(app, value.get('selectionId'))
        elif op == 'works.show':
            project = app.store.get_project(value['projectId'])
            data = _detail(app, project)
            if data['sourceMode'] == 'selection' and data['connected']:
                path = app.store.local_workspace_path(project['id'])
                grant = pick_folder(app, str(path))
                if grant['sourceMode'] != 'selection':
                    raise _changed()
                data['folderRef'] = grant['folderRef']
        else:
            data = add_work(app, title=value.get('title'), selection_id=value.get('selectionId'),
                            folder_ref=value.get('folderRef'), project_id=value.get('projectId'),
                            revision=value.get('revision'))
        return 200, {'ok': True, 'data': data}
    except FolderError as exc:
        error = {'code': exc.code, 'message': str(exc)}
        if exc.permission:
            error['action'] = 'open_system_settings'
        return exc.status, {'ok': False, 'error': error}
    except DeskError as exc:
        status, code = exc.status, exc.code
    except ProjectStoreError as exc:
        status, code = {
            'workspace_not_found': (403, 'folder_denied'), 'workspace_outside_media': (403, 'folder_denied'),
            'revision_conflict': (409, 'version_changed'), 'project_not_found': (404, exc.code),
            'title_required': (422, exc.code), 'title_too_long': (422, exc.code),
            'project_id_invalid': (422, exc.code),
        }.get(exc.code, (503, exc.code))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        status, code = 503, getattr(exc, 'code', 'works_unreadable')
    return status, {'ok': False, 'error': {'code': code}}


def bindings():
    text = {'type': 'string', 'minLength': 1}
    common = {'key': text, 'revision': {'type': 'integer'}}
    for op, fields, required in (
        ('folders.pick', {'droppedPath': text}, []),
        ('works.list', {'selectionId': text}, []),
        ('works.show', {'projectId': text}, ['projectId']),
        ('works.add', {'projectId': text, 'title': {**text, 'maxLength': 120},
                       'selectionId': text, 'folderRef': text}, []),
    ):
        params = {'type': 'object', 'additionalProperties': False, 'required': required,
                  'properties': {**common, **fields}}
        if op == 'works.add':
            params['dependentRequired'] = {'projectId': ['revision', 'folderRef']}
        spec = {
            'op': op, 'authorization': 'browser' if op == 'folders.pick' else 'agent',
            'cost': False, 'stoppable': False, 'resumable': False, 'parameters': params,
            'responses': {
                '200': {'type': 'object', 'required': ['ok', 'data'],
                        'properties': {'ok': {'const': True}, 'data': {'type': 'object'}}},
                **{code: {'type': 'object', 'required': ['ok', 'error'],
                          'properties': {'ok': {'const': False}}}
                   for code in ('403', '404', '409', '422', '503')},
            },
        }
        yield spec, _handle


def register(registry):
    for spec, handler in bindings():
        status, result = registry.register('shell', spec, handler)
        if status != 200:
            raise ValueError(result['error']['code'])

"""Read-only home projection shared by the browser and desk status."""
from __future__ import annotations

import json

from scripts.media import utc_now_datetime
from studio._project_paths import ProjectStoreError
from studio.desk import approvals
from studio.desk.device import device_status
from studio.desk.sessions import DeskError


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('invalid status text')
    return value


def _count(value):
    if type(value) is not int or value < 0:
        raise ValueError('invalid count')
    return value


def _pending(asks, selections):
    if not isinstance(asks, list) or not isinstance(selections, list):
        raise ValueError('invalid decision list')
    pending = set()
    for ask in asks:
        if ask['state'] not in ('pending', 'completed', 'expired', 'rejected', 'charge_unknown'):
            raise ValueError('invalid ask state')
        if ask['state'] == 'pending':
            pending.add(_text(ask.get('requestId') or ask['askId']))
    for card in selections:
        if card['cardState'] not in ('pending', 'awaitingAck', 'confirmed', 'expired', 'rejected'):
            raise ValueError('invalid selection state')
        if card['cardState'] == 'pending':
            pending.add(_text(card['requestId']))
    return len(pending)


def _action(piece, review, job, versions, handoff):
    status = piece['status']
    if status not in ('running', 'confirmed', 'partial', 'review', 'not_started'):
        raise ValueError('invalid work state')
    state = job['state'] if job is not None else None
    if state not in (None, 'queued', 'running', 'stopping', 'stopped', 'failed', 'interrupted', 'done'):
        raise ValueError('invalid job state')
    ids = set()
    if review is not None:
        selected = review['selected']
        if (not isinstance(selected, list) or type(review['confirmed']) is not bool
                or type(review['partial']) is not bool):
            raise ValueError('invalid shot decision')
        ids = {_text(identifier) for identifier in selected}
        status = ('partial' if review['partial'] else 'confirmed' if review['confirmed']
                  else 'review' if ids or review.get('shots') else 'not_started')
    elif status == 'review' or piece.get('pending'):
        # The aggregate selected count cannot prove which shots still belong to this cut.
        raise ValueError('missing shot decisions')

    def step(group, number, screen, action, count=0):
        return group, number, dict(screen=screen, projectId=piece['id'], action=action, count=count)

    if state in ('queued', 'running', 'stopping') or (state is None and piece['status'] == 'running'):
        return step('active', 2, 'shots', '查看挑镜头进度')
    if state in ('failed', 'interrupted', 'stopped') or status == 'partial':
        return step('waiting', 2, 'shots', '继续挑镜头')
    if status == 'review' and ids:
        return step('waiting', 2, 'shots', f'确认 {len(ids)} 个精选', len(ids))
    if versions:
        return step('active', 5, 'film', '看成片')
    if handoff is not None:
        if handoff['state'] == 'check-failed':
            return step('waiting', 4, 'relay', '查看交来的稿子')
        if handoff['candidate']:
            return step('waiting', 4, 'direct' if handoff.get('line') == 'direct' else 'edit', '去精修')
        return step('active', 1, 'relay', '查看交来的稿子')
    if status == 'confirmed':
        return step('active', 3, 'cut', '去配乐卡点')
    if status == 'review' or piece['videos'] or piece['photos']:
        return step('active', 2, 'shots', '去挑镜头')
    return step('empty', 1, 'shots', '选文件夹')


def work_status(catalog, jobStates, decisions, versions, selections, *, asks, handoffs=None):
    """Use the catalog's recency order inside each priority group. Never publish raw records."""
    groups = {key: [] for key in ('waiting', 'active', 'empty')}
    seen = set()
    if not isinstance(catalog['pieces'], list):
        raise ValueError('invalid catalog')
    for piece in catalog['pieces']:
        pid = _text(piece['id'])
        if pid in seen:
            raise ValueError('duplicate work')
        seen.add(pid)
        work = dict(projectId=pid, title=_text(piece['title']), videos=_count(piece['videos']),
                    photos=_count(piece['photos']), versions=_count(versions[pid] if pid in versions else piece['versions']),
                    cover=piece.get('cover'))
        if work['cover'] is not None and not _text(work['cover']).startswith('/api/review/pieces/'):
            raise ValueError('invalid cover')
        review = decisions.get(pid)
        group, number, action = _action(piece, review, jobStates.get(pid), work['versions'],
                                        (handoffs or {}).get(pid))
        if group == 'waiting' and action['count']:
            frames = {}
            for shot in review.get('shots', []):
                if shot['status'] == 'selected' and shot.get('frames'):
                    frame = _text(shot['frames'][0])
                    if frame.startswith('/api/review/pieces/'):
                        frames.setdefault(shot['id'], frame)
                    if len(frames) == 18:
                        break
            work['frames'] = list(frames.values())
            if frames and not work['cover']:
                work['cover'] = work['frames'][0]
        work.update(step=number, next=action)
        groups[group].append(work)
    first = next((work['next'] for key in ('waiting', 'active') for work in groups[key]), None)
    return dict(groups=[dict(id=key, works=items) for key, items in groups.items() if items],
                next=first, askCount=_pending(asks, selections))


def _asks(state_dir):
    directory = state_dir / 'asks'
    try:
        paths = list(directory.iterdir())
    except FileNotFoundError:
        return []
    now = utc_now_datetime().timestamp()
    result = []
    for path in paths:
        if path.suffix != '.json':
            continue
        record = approvals._read(path)
        if record['state'] != 'pending' or record['expiresAt'] <= now:
            continue
        quote = json.loads(record['quote'])
        approvals._quote(quote)
        targets = quote['targets']
        request = next((t['requestId'] for t in targets if isinstance(t, dict) and 'requestId' in t), None)
        result.append(dict(askId=record['askId'], state='pending', requestId=request))
    return result


def _snapshot(app):
    catalog = app.review_catalog_projection()
    cards = app.project_selection.list_cards()
    bound = {card['projectId'] for card in cards if card['cardState'] == 'confirmed'}
    reviews, jobs, handoffs = {}, {}, {}
    for piece in catalog['pieces']:
        pid = piece['id']
        if pid in bound:
            handoffs[pid] = app.video_handoff_projection(pid)
        if piece['status'] in ('review', 'partial', 'running') or piece['pending']:
            review = reviews[pid] = app.media_review.shots(pid)
            progress = review['progress']
            if progress is not None:
                state = progress['status']
                jobs[pid] = dict(state='done' if state == 'complete' else state)
    versions = {p['id']: p['versions'] for p in catalog['pieces']}
    result = work_status(catalog, jobs, reviews, versions, cards, asks=_asks(app.store.state_dir),
                         handoffs=handoffs)
    try:
        running = device_status(app.store.state_dir)['running']
    except DeskError as exc:
        if exc.code != 'device_offline':
            raise
        running = None
    return dict(result, studioRunning=True, agentRunning=running)


def _handle(ctx, op, value):
    try:
        return 200, {'ok': True, 'data': _snapshot(ctx.app)}
    except (DeskError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        if isinstance(exc, PermissionError) or (isinstance(exc, ProjectStoreError)
                and exc.code in ('workspace_not_found', 'workspace_outside_media')):
            return 403, {'ok': False, 'error': {'code': 'folder_denied'}}
        return 503, {'ok': False, 'error': {'code': 'status_unreadable'}}


def bindings():
    yield {
        'op': 'status', 'authorization': 'agent', 'cost': False, 'stoppable': False, 'resumable': False,
        'parameters': {'type': 'object', 'additionalProperties': False, 'properties': {
            'key': {'type': 'string'}, 'revision': {'type': 'integer'}, 'limit': {'type': 'integer', 'minimum': 1}
        }},
        'responses': {
            '200': {'type': 'object', 'required': ['ok', 'data'], 'properties': {
                'ok': {'const': True}, 'data': {'type': 'object', 'required': [
                    'groups', 'next', 'askCount', 'studioRunning', 'agentRunning']}}},
            **{code: {'type': 'object', 'required': ['ok', 'error'], 'properties': {'ok': {'const': False}}}
               for code in ('403', '503')},
        },
    }, _handle


def register(registry):
    for spec, handler in bindings():
        status, result = registry.register('shell', spec, handler)
        if status != 200:
            raise ValueError(result['error']['code'])

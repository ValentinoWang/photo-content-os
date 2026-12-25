"""Read-only home projection shared by the browser and desk status."""
from __future__ import annotations

import math

from studio._project_paths import ProjectStoreError
from studio.desk.device import device_status
from studio.desk.sessions import DeskError
from studio.settings import work_facts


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


def _action(piece, review, job, versions, handoff, **kwargs):
    group, number, action, _facts = work_facts.evaluate_work(
        piece, review, job, versions, handoff, **kwargs
    )
    return group, number, action


def work_status(catalog, jobStates, decisions, versions, selections, *, asks, handoffs=None,
                fromDesk=None, sourceModes=None, films=None, filmSecs=None, cutSecs=None, unreadable=None,
                inboxPending=False):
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
        piece_flags = frozenset((unreadable or {}).get(pid, ()))
        eval_piece = dict(piece, sourceMode=sourceModes[pid]) if sourceModes and pid in sourceModes else piece
        pending_ask = work_facts.find_pending_ask(asks, pid)
        group, number, action, facts = work_facts.evaluate_work(
            eval_piece,
            review,
            jobStates.get(pid),
            work['versions'],
            (handoffs or {}).get(pid),
            pending_ask=pending_ask,
            from_desk=bool((fromDesk or {}).get(pid, piece.get('fromDesk', False))),
            films=(films or {}).get(pid),
            film_sec=(filmSecs or {}).get(pid),
            cut_sec=(cutSecs or {}).get(pid),
            unreadable=piece_flags,
        )
        if group == 'waiting' and action['count']:
            frames = {}
            frame_durations = {}
            for shot in review.get('shots', []):
                if shot['status'] == 'selected' and shot.get('frames'):
                    frame = _text(shot['frames'][0])
                    if frame.startswith('/api/review/pieces/') and shot['id'] not in frames:
                        frames[shot['id']] = frame
                        dur = shot.get('duration')
                        frame_durations[shot['id']] = (
                            round(float(dur), 3)
                            if not isinstance(dur, bool) and isinstance(dur, (int, float))
                            and math.isfinite(dur) and dur > 0
                            else None
                        )
                    if len(frames) == 18:
                        break
            work['frames'] = list(frames.values())
            work['frameDurations'] = [frame_durations[k] for k in frames]
            raw_total = review.get('duration')
            if (not isinstance(raw_total, bool) and isinstance(raw_total, (int, float))
                    and math.isfinite(raw_total) and raw_total > 0):
                work['selectedDurationSec'] = round(float(raw_total), 3)
            else:
                summed = 0.0
                for shot in review.get('shots', []):
                    if shot['status'] == 'selected':
                        d = shot.get('duration')
                        if (not isinstance(d, bool) and isinstance(d, (int, float))
                                and math.isfinite(d) and d > 0):
                            summed += float(d)
                work['selectedDurationSec'] = round(summed, 3) if summed > 0 else None
            progress = review.get('progress')
            finished = (
                progress.get('finished_at')
                if isinstance(progress, dict) and progress.get('status') in ('complete', 'done')
                else None
            )
            work['pickFinishedAt'] = finished.strip() if isinstance(finished, str) and finished.strip() else None
            if frames and not work['cover']:
                work['cover'] = work['frames'][0]
        work.update(step=number, next=action, facts=facts)
        groups[group].append(work)
    # Keep the first non-pending-ask work as the hero card, followed by pending-ask works, then remaining waiting works.
    non_ask = [work for work in groups['waiting'] if not work['facts']['note'].startswith('等你点头，再')]
    ask_items = [work for work in groups['waiting'] if work['facts']['note'].startswith('等你点头，再')]
    if non_ask:
        groups['waiting'] = [non_ask[0], *ask_items, *non_ask[1:]]
    else:
        groups['waiting'] = ask_items
    first = next((work['next'] for key in ('waiting', 'active') for work in groups[key]), None)
    return dict(groups=[dict(id=key, works=items) for key, items in groups.items() if items],
                next=first, askCount=_pending(asks, selections) + (1 if inboxPending else 0))


def _asks(state_dir):
    return work_facts.read_pending_asks(state_dir)


def _snapshot(app):
    catalog = app.review_catalog_projection()
    if not isinstance(catalog, dict) or not isinstance(catalog.get('pieces'), list):
        raise ValueError('invalid catalog')
    cards = app.project_selection.list_cards()
    bound = {card['projectId'] for card in cards if card['cardState'] == 'confirmed'}
    from_desk = {}
    source_modes = {}
    list_projects = getattr(getattr(app, 'store', None), 'list_projects', None)
    if callable(list_projects):
        try:
            projects = list_projects()
            if isinstance(projects, list):
                for p in projects:
                    if isinstance(p, dict) and isinstance(p.get('id'), str):
                        from_desk[p['id']] = bool(p.get('selectionId'))
                        ws_conn = bool((p.get('local_workspace') or {}).get('connected'))
                        mode = p.get('sourceMode', 'workspace' if ws_conn else 'script')
                        if mode in ('selection', 'workspace', 'script'):
                            source_modes[p['id']] = mode
        except (ProjectStoreError, OSError, ValueError, TypeError):
            from_desk = {}
            source_modes = {}
    reviews, jobs, handoffs = {}, {}, {}
    films_map, film_secs, cut_secs, unreadable = {}, {}, {}, {}
    for piece in catalog['pieces']:
        pid = piece['id']
        flags = set()
        if pid in bound:
            try:
                handoffs[pid] = app.video_handoff_projection(pid)
            except (ProjectStoreError, OSError, ValueError, TypeError, KeyError):
                flags.add('handoff')
        if piece['status'] in ('review', 'partial', 'running') or piece['pending']:
            try:
                review = reviews[pid] = app.media_review.shots(pid)
                progress = review['progress']
                if progress is not None:
                    state = progress['status']
                    jobs[pid] = dict(state='done' if state == 'complete' else state)
            except (ProjectStoreError, OSError):
                flags.add('review')
        film_count, film_sec, film_bad = work_facts.read_films_summary(app, pid)
        if film_bad:
            flags.add('films')
        elif film_count is not None:
            films_map[pid] = film_count
            film_secs[pid] = film_sec
        cut_sec, cut_bad = work_facts.read_cut_sec(app, pid)
        if cut_bad:
            flags.add('cut')
        else:
            cut_secs[pid] = cut_sec
        if flags:
            unreadable[pid] = frozenset(flags)
    versions = {p['id']: p['versions'] for p in catalog['pieces']}
    from scripts.intake import inbox_desk
    inbox_pending, inbox_unreadable = inbox_desk.cached_inbox_pending(app)
    result = work_status(
        catalog, jobs, reviews, versions, cards, asks=_asks(app.store.state_dir),
        handoffs=handoffs, fromDesk=from_desk, sourceModes=source_modes,
        films=films_map, filmSecs=film_secs, cutSecs=cut_secs, unreadable=unreadable,
        inboxPending=inbox_pending,
    )
    if inbox_unreadable:
        result['inboxUnreadable'] = True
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

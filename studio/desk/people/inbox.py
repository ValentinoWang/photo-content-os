"""Project a snapshot onto a single phone batch. Feature vectors live only here."""
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import sqlite3
from types import SimpleNamespace
from uuid import uuid4

import numpy as np

from . import constants as c, gallery, roster
from .format import require


def _vector(data):
    header = c.PRINT_HEADER
    if not isinstance(data, bytes) or not data.startswith(header) or len(data) != len(header) + 512:
        return None
    v = np.frombuffer(data, "<f4", 128, len(header))
    length = np.linalg.norm(v)
    if not np.isfinite(length) or length <= 0:
        return None
    return v / length


def _questions(photos, details, mine, ids, corrections, skipped, today):
    refs, other, todo = [], [], []
    counts = defaultdict(int)
    for photo in photos.values():
        for g, size, _, _ in photo["faces"]:
            if g and size:
                counts[g] += 1
    for asset, photo in photos.items():
        with_me = any(g in mine and size for g, size, _, _ in photo["faces"])
        for g, size, _, sample in photo["faces"]:
            if not size:
                continue
            if gallery.face_key(sample) in skipped:
                continue
            key = tuple(sample)
            w, h, _, data = details[key]
            if not w or not h or size * max(w, h) < c.FACE_MIN_PIXELS:
                continue
            v = _vector(data)
            if v is None:
                continue
            day = photo["day"]
            if g in mine:
                refs.append((day, v))
            elif (g and counts[g] >= c.SELF_NEIGHBOURS) or gallery.face_key(sample) in corrections:
                other.append((day, v))
            if asset in ids and gallery.face_key(sample) not in corrections and (g in mine or not with_me and day < today):
                todo.append((key, day, v, g in mine))
    if not todo or len(refs) < c.SELF_NEIGHBOURS:
        return {}

    def score(rows, k):
        if len(rows) < k:
            return np.full(len(todo), -1.)
        days, vectors = zip(*rows)
        days, vectors = np.asarray(days), np.asarray(vectors)
        scores = []
        for start in range(0, len(todo), 64):
            batch = todo[start:start+64]
            sim = np.array([r[2] for r in batch]) @ vectors.T
            sim[np.array([r[1] for r in batch])[:, None] == days] = -1
            sim.partition(-k, axis=1)
            scores.extend(sim[:, -k])
        return scores

    groups, result = defaultdict(list), {}
    for (key, _, v, own), s, o in zip(todo, score(refs, c.SELF_NEIGHBOURS), score(other, c.OTHER_NEIGHBOURS)):
        if s < 0:
            continue
        if own and o >= 0 and s - o < c.SELF_MARGIN:
            label = "可能认错"
        elif not own and s >= c.SELF_SIMILARITY and s > o:
            label = "可能漏认"
        else:
            continue
        for anchor, assets, group in groups[label]:
            if key[0] not in assets and v @ anchor >= c.QUESTION_SIMILARITY:
                assets.add(key[0])
                break
        else:
            group = uuid4().hex
            groups[label].append((v, {key[0]}, group))
        result[key] = dict(question=label, group=group)
    return result


def _box(sample, w, h):
    _, x, y, size = sample
    require(0 <= x <= 1 and 0 <= y <= 1)
    # 照片库的 ZCENTERY 从底边向上量，网页脸框从顶边向下量。
    y = 1 - y
    edge = size * max(w, h) if w and h else size
    dx, dy = edge / (2*(w or 1)), edge / (2*(h or 1))
    left, top = max(0., x-dx), max(0., y-dy)
    return [left, top, min(1., x+dx)-left, min(1., y+dy)-top]


def _guest(db, face, ref, event, day, ids, links, history):
    face["person"] = ids.setdefault(ref, uuid4().hex)
    pid = db["guests"].get(ref, ref)
    face.update(history.get(pid, {"days": 0}))
    if pid not in db["people"]:
        return
    face["name"] = db["people"][pid]["name"]
    relations = []
    for r in roster.related(db, pid):
        token = ids.setdefault(r["id"], uuid4().hex)
        links[token] = r["id"]
        row = {"id": token, "kind": roster.label(r), "from": r["from"],
               "to": r.get("display_to", r["to"]), "ended": r.get("ended")}
        relations.append({k: v for k,v in row.items() if v is not None})
    face["relations"] = relations
    context = db["events"].get(event, dict(roles=[], topic=""))
    selected = roster.selected(db, context, pid, day)
    if selected:
        face["role"] = roster.label(selected)


def prepare(db, path, assets, *, today=None, offset=480, events=None):
    blank = {a: dict(wire=dict(presence="不知道", faces=[]), stack="none") for a in assets}
    details, co_days = {}, defaultdict(set)
    try:
        photos, groups = gallery._read(path, offset, details)
        if not groups:
            return dict(items=blank, why="没有可用的人脸分组")
        state = deepcopy(db.get("gallery", {}))
        mine, _, indexes, mixed = gallery._identity(groups, state, SimpleNamespace(skip=False, confirm=None))
        if not mine:
            largest = max(groups, key=lambda k: len(groups[k]))
            mine = {largest}
            if state.get("samples"):
                # 同图多脸会让 _identity 停用副本，是否仍启用以原名册为准。
                if not db["gallery"].get("active") or not all(
                    samples and all(indexes[tuple(s)] == mine for s in samples)
                    for samples in state["samples"]
                ):
                    return dict(items=blank, why="需重新核对本人样本")
            else:
                state["samples"] = [gallery._samples(groups[largest])]
            state["active"] = True
        corrections = db.get("faceAnswers", {})
        guests = gallery._guests(groups, photos, mine, state, indexes, mixed, co_days, corrections)
        for ref in guests.values():
            if ref in db["guests"]:
                co_days[db["guests"][ref]].update(co_days.pop(ref, ()))
        history = {ref: dict(days=len(dates), since=min(dates)[:7])
                   for ref, dates in co_days.items() if dates}
        day = today or datetime.now(timezone(timedelta(minutes=offset))).date()
        questions = _questions(photos, details, mine, set(assets), corrections,
                               db.get("unclear", {}), day.isoformat())
        result, ids = blank.copy(), {}
        for asset in assets:
            p = photos.get(asset)
            if not p:
                continue
            saved = db["photos"].get(asset, {})
            event = saved.get("event") or (events or {}).get(asset)
            if saved.get("set_by") == "user":
                # A manual tag describes the photo, without a verified box-to-person mapping.
                # Never guess that its order matches the gallery's face order.
                result[asset]["stack"] = gallery.stack(saved)
                continue
            tag = gallery._classify(p, mine, guests, {})
            faces, private, links, eyes, main = [], {}, {}, [], []
            maybe = False
            for idx, (g, size, body, sample) in enumerate(p["faces"]):
                if not size:
                    tag["people"][idx]["presence"] = "maybe"
                    maybe |= g in mine and bool(body)
                    continue
                key = tuple(sample)
                w, h, eye, _ = details[key]
                face = dict(id=uuid4().hex, box=_box(sample, w, h), **questions.get(key, {}))
                ref = corrections.get(gallery.face_key(sample), tag["people"][idx]["person"])
                tag["people"][idx]["person"] = ref
                if ref == "me":
                    face["person"] = "me"
                elif ref.startswith("常客") or ref in db["people"]:
                    _guest(db, face, ref, event, p["day"], ids, links, history)
                private[face["id"]] = dict(key=gallery.face_key(sample), ref=ref, index=idx)
                faces.append(face)
                eyes.append(eye == 1)
                if "person" in face:
                    main.append(eye == 1)
            own = any(f.get("person") == "me" for f in faces)
            stack = gallery.stack(tag)
            wire = dict(presence="有你" if own else "可能有你" if maybe else "不知道", faces=faces)
            position = db["events"].get(event, {}).get("my_position")
            if position:
                wire["position"] = position
            result[asset] = dict(wire=wire, stack=stack, event=event, refs=private, links=links, day=p["day"],
                                 tag=tag, eyes=(bool(eyes) and all(eyes), bool(main) and all(main)))
        state["unreadable"] = False
        db["gallery"] = state
        return dict(items=result, why=None)
    except (ValueError, TypeError, KeyError, OverflowError, OSError, sqlite3.Error) as exc:
        return dict(items=blank, why=f"无法核对图库（{type(exc).__name__}）")

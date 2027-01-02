"""Project a snapshot onto a single phone batch."""
from collections import defaultdict
from copy import deepcopy
import sqlite3
from uuid import uuid4

from . import constants as c, gallery, roster
from .format import require


def _candidates(options, answers):
    ranked = sorted(options.items(), key=lambda pair: (-pair[1]["days"], -pair[1]["count"]))
    selected = {}
    for group, row in ranked:
        if answers.get(row["key"], {}).get("is") is False:
            continue
        selected[group] = (uuid4().hex, row["samples"])
        if len(selected) == 3:
            break
    return selected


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


def prepare(db, path, assets, *, offset=480, events=None):
    blank = {a: dict(wire=dict(presence="不知道", faces=[]), stack="none") for a in assets}
    details, co_days = {}, defaultdict(set)
    try:
        photos, groups = gallery._read(path, offset, details)
        state = deepcopy(db.get("gallery", {}))
        answers = db.get("selfGroups", {})
        mine, options, indexes, mixed = gallery._identity(groups, state, answers)
        candidates = {} if mine else _candidates(options, answers)
        corrections = db.get("faceAnswers", {})
        guests = gallery._guests(groups, photos, mine, state, indexes, mixed, co_days, corrections)
        for ref in guests.values():
            if ref in db["guests"]:
                co_days[db["guests"][ref]].update(co_days.pop(ref, ()))
        history = {ref: dict(days=len(dates), since=min(dates)[:7])
                   for ref, dates in co_days.items() if dates}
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
            asked = set()
            maybe = False
            for idx, (g, size, body, sample) in enumerate(p["faces"]):
                if not size:
                    tag["people"][idx]["presence"] = "maybe"
                    maybe |= g in mine and bool(body)
                    continue
                key = gallery.face_key(sample)
                w, h, eye = details[tuple(sample)]
                face = dict(id=uuid4().hex, box=_box(sample, w, h))
                ref = corrections.get(key, tag["people"][idx]["person"])
                if not mine and ref == "me":
                    ref = "unknown"
                tag["people"][idx]["person"] = ref
                if ref == "me":
                    face["person"] = "me"
                elif ref.startswith("常客") or ref in db["people"]:
                    _guest(db, face, ref, event, p["day"], ids, links, history)
                private[face["id"]] = dict(key=key, ref=ref, index=idx)
                if (g in candidates and g not in asked and w and h and size * max(w, h) >= c.FACE_MIN_PIXELS
                        and key not in db.get("unclear", {})):
                    token, samples = candidates[g]
                    face.update(question="可能漏认", group=token)
                    private[face["id"]]["samples"] = samples
                    asked.add(g)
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
        return dict(items=result, why=None if mine else "还没确认哪个是你")
    except (ValueError, TypeError, KeyError, OverflowError, OSError, sqlite3.Error) as exc:
        return dict(items=blank, unavailable=True, why=f"无法核对图库（{type(exc).__name__}）")

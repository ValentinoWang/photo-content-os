"""Local facts. Rendered labels and meeting suggestions are computed on demand."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from .constants import FIELDS, KINDS, REVERSE, SCHEMA
from .format import bound, display, require, text, validate


def empty():
    return {key: {} for key in ("people", "relations", "events", "photos", "guests", "confirmed",
                                "excluded", "selfGroups", "manual", "versions", "plugins", "delivery", "withdrawals")}


def uid(prefix):
    return prefix + "_" + uuid4().hex


def add(db, name, aliases=None):
    require(text(name))
    person = dict(type="person", id=uid("p"), name=name, aliases=aliases or [], links={})
    db["people"][person["id"]] = person
    return person


def resolve(db, value):
    if value in db["people"]:
        return value
    if value in db["guests"]:
        return db["guests"][value]
    matches = [p["id"] for p in db["people"].values() if value in [p["name"], *p["aliases"]]]
    require(len(matches) == 1, "找不到唯一的人，请用人物编号。")
    return matches[0]


def kind_fields(name, direction=None, label=None):
    names = {v: k for k, v in {**KINDS}.items()}
    names.update({v: k for k, v in REVERSE.items()})
    kind = names.get(name, name)
    if name == "老师":
        kind, label = "other", name
    require(kind in KINDS and kind != "former_colleague")
    fields = dict(kind=kind, label=label)
    if kind in REVERSE:
        fields["direction"] = direction or ("from_me" if name in REVERSE.values() else "to_me")
    else:
        require(direction is None)
    return fields


def label(row):
    if row.get("direction") == "from_me":
        return REVERSE[row["kind"]]
    return row["label"] or KINDS[row["kind"]]


def related(db, pid):
    return [r for r in db["relations"].values() if r["person"] == pid and not r.get("event_only") and not r.get("hidden")]


def choose(db, pid, name):
    candidates = [r for r in related(db, pid) if name in (r["id"], r["kind"], label(r))]
    require(len(candidates) == 1, "请指定唯一的关系编号。")
    return candidates[0]


def relation(db, args):
    if args.action == "fix":
        row = db["relations"][args.ref]
        require(not row.get("source"), "外部关系只读，请切换关系。")
        if args.kind:
            row.pop("direction", None)
            row.update(kind_fields(args.kind, args.direction, args.label))
        elif args.direction:
            row["direction"] = args.direction
        if args.label:
            row["label"] = args.label
    else:
        pid = resolve(db, args.ref)
        if args.action == "switch" and args.end:
            old = choose(db, pid, args.end)
            previous = bound(args.start) - timedelta(days=1)
            require(not old.get("to") and not old.get("ended"))
            if old.get("source"):
                # Keep the external record intact, end its local display only.
                old["display_to"] = previous.isoformat()
            else:
                old["to"] = previous.isoformat()[:len(args.start)]
        row = {"type": "relation", "id": uid("r"), "person": pid, "links": {}, "from": None,
               "to": None, **kind_fields(args.kind, args.direction, args.label)}
        db["relations"][row["id"]] = row
    if args.start is not None:
        row["from"] = args.start or None
    if args.to is not None or args.ended:
        row["to"] = args.to or None
        row["ended"] = args.ended
    return row


def role(db, args):
    event = db["events"][args.event]
    pid = resolve(db, args.person)
    matches = [r for r in related(db, pid) if args.kind in (r["id"], label(r), r["kind"])]
    require(len(matches) <= 1)
    if matches:
        row = matches[0]
    else:
        row = {"type": "relation", "id": uid("r"), "person": pid, "links": {},
               "event_only": args.event, "from": event["from"], "to": event["to"],
               **kind_fields(args.kind)}
        db["relations"][row["id"]] = row
    replaced = {r["relation"] for r in event["roles"] if r["person"] == pid}
    event["roles"] = [r for r in event["roles"] if r["person"] != pid]
    event["roles"].append(dict(person=pid, relation=row["id"], set_by="user"))
    for rid in replaced:
        if (db["relations"][rid].get("event_only") == args.event
                and not any(r["relation"] == rid for r in event["roles"])):
            del db["relations"][rid]
    return event


def selected(db, event, pid, day):
    override = next((r["relation"] for r in event["roles"]
                     if r["person"] == pid and r["set_by"] == "user"), None)
    if override and not db["relations"][override].get("hidden"):
        return dict(db["relations"][override], suggested=False)
    rows = [dict(r, to=r.get("display_to", r["to"])) for r in related(db, pid)]
    return display(rows, day, event["topic"])


def members(db, photo):
    result = {}
    for item in photo["people"] or ():
        ref = item["person"]
        pid = db["guests"].get(ref, ref)
        if result.get(pid) != "lead":
            result[pid] = item["presence"]
    return result


def _suspended(db, photo):
    identity = db.get("gallery", {})
    return photo.get("origin") == "gallery" and (identity.get("unreadable") or not identity.get("active"))


def show(db, photo):
    if _suspended(db, photo):
        photo = dict(photo, people=None, me="unknown", scene="unknown", shutter="unknown", leads=None)
    event = db["events"][photo["event"]]
    people = []
    for pid, presence in members(db, photo).items():
        r = selected(db, event, pid, photo["date"])
        people.append(dict(person=pid, name="我" if pid == "me" else db["people"].get(pid, {}).get("name", pid),
                           presence=presence, label=label(r) if r else None, suggested=bool(r and r["suggested"])))
    return dict(photo, people=people if photo["people"] is not None else None,
                title=event["title"], my_position=event["my_position"])


def candidates(db, include_large=False, preserve=False):
    found = {}
    for photo in db["photos"].values():
        if not preserve and _suspended(db, photo):
            continue
        leads = {p for p, role in members(db, photo).items() if role == "lead"}
        if "me" not in leads or (len(leads) > 4 and not include_large):
            continue
        event = db["events"][photo["event"]]
        for pid in leads.intersection(db["people"]):
            key = event["id"] + ":" + pid
            if key in found and found[key]["date"] <= photo["date"]:
                continue
            r = selected(db, event, pid, photo["date"])
            found[key] = dict(type="meeting", key=key, person=pid, date=photo["date"], place=event.get("place"),
                              event=event["title"], relation=r["id"] if r and not r["suggested"] and r["kind"] != "former_colleague" and not r.get("hidden") and not r.get("event_only") else None,
                              basis="same_frame")
    return found


def reconcile(db):
    all_rows = candidates(db, True, preserve=True)
    return {**{k: row for k, row in all_rows.items() if k in db["confirmed"]}, **db["manual"]}


def pending(db):
    return {k: v for k, v in candidates(db).items()
            if k not in db["excluded"] and k not in db["confirmed"] and k not in db["manual"]}


def meetings(db, args):
    if args.cmd == "meetings":
        return {"items": list(pending(db).values())}
    if args.cmd == "exclude":
        require(args.key in candidates(db, True))
        db["excluded"][args.key] = True
        db["confirmed"].pop(args.key, None)
        return {"key": args.key}
    pid = resolve(db, args.person)
    if args.cmd == "meet":
        key = (args.event or uid("evt")) + ":" + pid
        row = dict(type="meeting", key=key, person=pid, date=args.date, place=args.place,
                   event=args.event_name, relation=None, basis="manual")
        db["withdrawals"].pop(key, None)
        db["manual"][key] = row
        return row
    if args.event:
        keys = [args.event + ":" + pid]
        require(keys[0] in candidates(db, True))
    else:
        keys = [k for k, row in pending(db).items() if row["person"] == pid]
    for key in keys:
        db["excluded"].pop(key, None)
        db["withdrawals"].pop(key, None)
        db["confirmed"][key] = True
    return {"confirmed": keys}


def head():
    return dict(type="head", schema=SCHEMA, made_by="photo-desk", made_at=datetime.now(timezone.utc).isoformat())


def clean(row):
    return {k: row[k] for k in FIELDS[row["type"]].split() if k in row}


def records(db):
    rows = [head()]
    rows.extend(clean(p) for p in db["people"].values())
    rows.extend(clean(r) for r in db["relations"].values() if r["kind"] != "former_colleague" and not r.get("hidden") and not r.get("event_only"))
    rows.extend(clean(m) for m in reconcile(db).values())
    rows.extend(db["withdrawals"].values())
    validate(rows)
    for row in rows[1:]:
        key = row.get("id") or row["key"]
        row["revision"] = db["versions"].get(key, 1)
    return rows


def advance(db, previous):
    # File export and every destination must agree on the same timeline.
    def index(rows):
        return {r.get("id") or r["key"]: {k: v for k, v in r.items() if k not in ("revision", "links")}
                for r in rows[1:]}
    old, new = index(previous), index(records(db))
    for key in old.keys() | new.keys():
        if old.get(key) != new.get(key):
            db["versions"][key] = db["versions"].get(key, 0) + 1

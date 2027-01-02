import argparse

from . import exchange, plugins, roster, store
from .format import bound, require, text


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("请检查人物命令和参数。")


def _parser():
    parser = Parser(add_help=False)
    commands = parser.add_subparsers(dest="cmd", required=True)

    def command(name, *fields, group=commands):
        p = group.add_parser(name, add_help=False)
        for field in fields:
            p.add_argument(field, required=True) if field.startswith("--") else p.add_argument(field)
        return p

    command("undo", "decision").add_argument("item", nargs="?")
    exam = command("certify", "--errors")
    exam.add_argument("photos", nargs="+")
    command("add", "name")
    command("rename", "person", "name")
    link = command("link", "guest")
    link.add_argument("person", nargs="?")
    link.add_argument("--to")
    link.add_argument("--external")
    link.add_argument("--choose", choices=("local", "remote"))
    group = command("plugin").add_subparsers(dest="action", required=True)
    for action in ("install", "check", "remove", "people"):
        command(action, "name", group=group)
    command("pending", "--to")
    command("send", "--to").add_argument("--dry-run", action="store_true")
    command("list")
    albums = command("albums")
    albums.add_argument("--db")
    albums.add_argument("--apply", action="store_true")
    rel = command("relation").add_subparsers(dest="action", required=True)
    for action in ("add", "switch", "fix"):
        p = command(action, "ref", group=rel)
        p.add_argument("--kind" if action == "fix" else "kind")
        p.add_argument("--from", dest="start")
        p.add_argument("--to")
        p.add_argument("--ended", action="store_true")
        p.add_argument("--label")
        p.add_argument("--direction")
        if action == "switch":
            p.add_argument("--end")
    command("role", "person", "kind", "--event")
    p = command("event", "id", "--title", "--from")
    p.add_argument("--to")
    p.add_argument("--place")
    p.add_argument("--topic")
    p.add_argument("--position", choices=("lead", "together", "shooting", "watching"))
    p.add_argument("--ai", action="store_true")
    p = command("tag", "photo", "--event", "--people")
    p.add_argument("--date")
    p.add_argument("--scene", default="unknown")
    p.add_argument("--shutter", default="unknown")
    p.add_argument("--ai", action="store_true")
    command("show", "photo")
    command("meetings")
    command("confirm", "person").add_argument("--event")
    command("exclude", "key")
    p = command("meet", "person", "--date", "--event-name")
    p.add_argument("--event")
    p.add_argument("--place")
    for name in ("import", "validate"):
        p = command(name)
        p.add_argument("file", nargs="?")
        p.add_argument("--stdin", action="store_true")
        p.set_defaults(format="jsonl", yes=False)
        if name == "import":
            p.add_argument("--format", default=None)
            p.add_argument("--yes", action="store_true")
            p.set_defaults(format=None)
    command("export").add_argument("--format", choices=("jsonl", "csv", "vcf", "ics"), default="jsonl")
    p = command("scan", "--db")
    p.add_argument("--event")
    p.add_argument("--review")
    p.add_argument("--offset", type=int, default=0)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--confirm", action="append")
    group.add_argument("--skip", action="store_true")
    return parser


def _event(db, a):
    old = db["events"].get(a.id, {})
    if old.get("set_by") == "user" and a.ai:
        return old
    start = getattr(a, "from")
    end = a.to or start
    require(text(a.title) and text(a.id) and ":" not in a.id)
    require(bound(start, exact=True) <= bound(end, exact=True))
    row = {"type": "event", "id": a.id, "title": a.title, "from": start, "to": end,
           "topic": a.topic or a.title, "my_position": a.position, "roles": old.get("roles", []),
           "place": a.place, "set_by": "ai" if a.ai else "user"}
    db["events"][a.id] = row
    return row


def _tag(db, a):
    old = db["photos"].get(a.photo, {})
    if a.ai and old.get("set_by") == "user":
        return old
    event = db["events"][a.event]
    day = a.date or event["from"]
    require(bound(event["from"]) <= bound(day, exact=True) <= bound(event["to"]))
    people = None
    if a.people != "null":
        people = []
        for pair in a.people.split(",") if a.people else ():
            ref, presence = pair.rsplit(":", 1)
            require(text(ref) and presence in ("lead", "background", "maybe", "unknown", "unsure"))
            if any(ref in [p["name"], *p["aliases"]] for p in db["people"].values()):
                ref = roster.resolve(db, ref)
            require(all(x["person"] != ref for x in people))
            people.append(dict(person=ref, presence=presence))
    row = dict(type="photo_tag", event=a.event, date=day, photo=a.photo, people=people,
               scene=a.scene, shutter=a.shutter, set_by="ai" if a.ai else "user")
    db["photos"][a.photo] = row
    return row


def _apply(db, a):
    if a.cmd == "undo":
        from .answers import undo
        return undo(db, a.decision, a.item)
    if a.cmd == "certify":
        from .ranking import certify
        return certify(db, a.photos, errors=int(a.errors))
    if a.cmd == "scan":
        from .gallery import scan
        return scan(db, a)
    if a.cmd == "add":
        return roster.add(db, a.name)
    if a.cmd == "rename":
        person = db["people"][roster.resolve(db, a.person)]
        person["name"] = a.name
        return person
    if a.cmd == "list":
        return dict(people=list(db["people"].values()), relations=list(db["relations"].values()), guests=db["guests"])
    if a.cmd == "plugin":
        return plugins.manage(db, a)
    if a.cmd in ("send", "pending"):
        return plugins.send(db, a)
    if a.cmd == "link":
        if a.to or a.external:
            require(a.to and a.external)
            return plugins.claim(db, a)
        require(a.guest.startswith("常客"))
        db["guests"][a.guest] = roster.resolve(db, a.person)
        return {"person": db["guests"][a.guest]}
    if a.cmd == "relation":
        return roster.relation(db, a)
    if a.cmd == "role":
        event = roster.role(db, a)
        role = event["roles"][-1]
        pins = db.setdefault("localEdits", {})
        pins.setdefault("roles", {})[event["id"] + ":" + role["person"]] = True
        pins.setdefault("people", {})[role["person"]] = True
        pins.setdefault("relations", {})[role["relation"]] = True
        return event
    if a.cmd == "event":
        return _event(db, a)
    if a.cmd == "tag":
        return _tag(db, a)
    if a.cmd == "show":
        return roster.show(db, db["photos"][a.photo])
    if a.cmd in ("import", "validate"):
        return exchange.read(db, a)
    if a.cmd == "export":
        return {"content": exchange.export(db, a.format)}
    return roster.meetings(db, a)


def run(state, argv):
    def execute(db):
        args = _parser().parse_args(argv)
        if args.cmd == "albums":
            from .albums import _sync
            return _sync(state, db, args.db, args.apply)
        if args.cmd == "undo" or not db.get("peopleSerial"):
            return _apply(db, args)
        from .answers import track_local_changes
        return track_local_changes(db, lambda: _apply(db, args))
    return store.update(state, execute)

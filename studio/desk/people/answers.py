"""Apply validated phone edits under the same lock as local roster commands."""
from copy import deepcopy
from itertools import groupby
from types import SimpleNamespace

from scripts.intake import people_wire
from . import gallery, roster, store
from .format import require

_TABLES = ("people", "relations", "guests", "events", "photos", "confirmed", "excluded",
           "withdrawals", "faceAnswers", "unclear", "selfGroups")


def _snapshot(book):
    return {table: deepcopy(book.get(table, {})) for table in _TABLES}


def _changes(before, book):
    for table, old in before.items():
        new = book.get(table, {})
        for key in old.keys() | new.keys():
            if old.get(key) != new.get(key):
                yield table, key, old.get(key), new.get(key)


def track_local_changes(db, operation):
    before = _snapshot(db)
    data = operation()
    for table, key, _, row in _changes(before, db):
        if table == "selfGroups" or (table in ("photos", "events") and row and row.get("set_by") == "ai"):
            continue
        pins = db.setdefault("localEdits", {})
        pins.setdefault(table, {})[key] = True
        if table in ("relations", "guests") and row:
            pid = row if table == "guests" else row["person"]
            pins.setdefault("people", {})[pid] = True
    return data


def _pinned(db, table, key):
    return key in db.get("localEdits", {}).get(table, {})


def _stable(db, table, row, edit):
    # Replaying a surviving edit must preserve its local ID and dependent links.
    key = edit.setdefault(table, row["id"])
    if key != row["id"]:
        del db[table][row["id"]]
        row["id"] = key
        db[table][key] = row
    return key


def _name(db, edit, ref, key):
    pid = db["guests"].get(ref, ref)
    if pid in db["people"]:
        if pid != edit.get("people") and db["people"][pid]["name"] != edit["name"]:
            return None
        edit["people"] = pid
        return pid
    # A locally renamed person keeps the original ID and the other parts of this answer.
    pid = edit.get("people")
    if pid not in db["people"]:
        matches = [p["id"] for p in db["people"].values() if edit["name"] in [p["name"], *p["aliases"]]]
        require(len(matches) <= 1)
        pid = matches[0] if matches else _stable(db, "people", roster.add(db, edit["name"]), edit)
        edit["people"] = pid
    if ref.startswith("常客"):
        db["guests"][ref] = pid
    else:
        db["faceAnswers"][key] = pid
    return pid


def _relationship(db, edit, row, pid, event):
    op, kind = edit["op"], edit["kind"]
    rid = row["links"][edit["relation"]] if "relation" in edit else None
    if rid and (_pinned(db, "relations", rid) or rid not in db["relations"]):
        return
    if rid:
        require(db["relations"][rid]["person"] == pid)
    if op == "once":
        if (event.get("set_by") == "user" or _pinned(db, "events", event["id"])
                or _pinned(db, "roles", event["id"] + ":" + pid)):
            return
        roster.role(db, SimpleNamespace(event=event["id"], person=pid, kind=kind))
        role = event["roles"][-1]
        rel = db["relations"][role["relation"]]
        if rel.get("event_only"):
            role["relation"] = _stable(db, "relations", rel, edit)
        return
    if op == "name" and (_pinned(db, "relations", edit.get("relations")) or any(roster.label(r) == kind for r in roster.related(db, pid))):
        return
    args = SimpleNamespace(action="add" if op == "name" else op, ref=rid if op == "fix" else pid,
                           kind=kind, start=edit.get("from"), to=None, ended=False, end=rid,
                           direction=None, label=None)
    rel = roster.relation(db, args)
    if op != "fix":
        _stable(db, "relations", rel, edit)


def _apply_item(db, item, votes, serial):
    row, asset = item["row"], item["asset"]
    photo = db["photos"].get(asset, {})
    if photo.get("set_by") == "user" or _pinned(db, "photos", asset):
        return
    day, eid = row["day"], row["event"]
    event = db["events"].setdefault(eid, {
        "type": "event", "id": eid, "title": "照片", "topic": "", "roles": [], "place": None,
        "from": day, "to": day, "my_position": None, "set_by": "ai", "origin": "phone"})
    if event.get("origin") == "phone":
        event["from"], event["to"] = min(event["from"], day), max(event["to"], day)
    if not photo or photo.get("origin") != "phone":
        photo = dict(type="photo_tag", photo=asset, date=day, event=eid, origin="phone",
                     set_by="ai", **deepcopy(row["tag"]))
        db["photos"][asset] = photo
    for edit in item["edits"]:
        op = edit["op"]
        if op == "position":
            if event.get("set_by") != "user" and not _pinned(db, "events", eid):
                event["my_position"] = edit["position"]
            continue
        face = row["refs"][edit["face"]]
        key = face["key"]
        member = photo["people"][face["index"]]
        ref = db["faceAnswers"].get(key, face["ref"])
        if op == "name" and _pinned(db, "guests", ref):
            continue
        if op in ("self", "assign"):
            samples = face.get("samples") if op == "self" else None
            if samples and edit["answer"] == "是我" and serial <= db.get("gallery", {}).get("overrideSerial", -1):
                continue  # A later local confirmation or skip supersedes this group.
            if edit.get("answer") == "看不清":
                db["unclear"][key] = True
                db["faceAnswers"].pop(key, None)
                member["person"] = face["ref"]
            else:
                if op == "self":
                    ref = "me" if edit["answer"] == "是我" else "unknown"
                else:
                    ref = item["persons"].get(edit["person"], "unknown")
                db["unclear"].pop(key, None)
                member["person"] = ref
                if samples and ref == "me":
                    votes[gallery._sample_key(samples)] = {"samples": samples, "is": True}
                    # A group choice must not survive a switch as a single-face correction.
                    db["faceAnswers"].pop(key, None)
                else:
                    if samples:
                        votes.setdefault(gallery._sample_key(samples), {"samples": samples, "is": False})
                    db["faceAnswers"][key] = ref
            photo["me"] = roster.members(db, photo).get("me", "unknown")
            continue
        pid = db["guests"].get(ref, ref)
        if op == "name":
            pid = _name(db, edit, ref, key)
            if pid and not ref.startswith("常客"):
                member["person"] = pid
        if pid not in db["people"]:
            continue
        if "kind" in edit:
            _relationship(db, edit, row, pid, event)
        elif op in ("meet", "skip"):
            target = eid + ":" + pid
            if (target in db["manual"] or _pinned(db, "confirmed", target)
                    or _pinned(db, "excluded", target)):
                continue
            if target in roster.candidates(db, True):
                roster.meetings(db, SimpleNamespace(cmd="confirm" if op == "meet" else "exclude",
                                                     person=pid, event=eid, key=target))


def _restore_event(db, eid, old, written):
    current = db["events"][eid]
    local = {r["person"]: r for r in current["roles"] if _pinned(db, "roles", eid + ":" + r["person"])}
    if not local or dict(current, roles=written["roles"]) != written:
        return False
    base = old or dict(current, roles=[], my_position=None)
    roles = [r for r in base["roles"] if r["person"] not in local]
    db["events"][eid] = dict(base, roles=roles + list(local.values()))
    return True


def _rebuild(db):
    # Remove just our previous changes. A later local edit always owns its row.
    manual = {row["person"] for row in db["manual"].values()}
    for table, key, old, written in db.get("phoneChanges", []):
        if _pinned(db, table, key) or (table == "people" and key in manual):
            continue
        if table == "events" and key in db[table] and _restore_event(db, key, old, written):
            continue
        if db[table].get(key) != written:
            continue
        if old is None:
            db[table].pop(key, None)
        else:
            db[table][key] = old
    before = _snapshot(db)
    db.setdefault("faceAnswers", {})
    db.setdefault("unclear", {})
    history = sorted((v for v in db["phoneAnswers"].values() if not v.get("undone")),
                     key=lambda v: (v["serial"], v["revision"]))
    pending = []
    for decision in history:
        for item in decision["items"]:
            if item.get("undone"):
                continue
            if item["edits"]:
                pending.append(((decision["serial"], decision["revision"]), item))
            else:
                pending = [x for x in pending if x[1]["id"] != item["id"]]
    groups = db.setdefault("selfGroups", {})
    for (serial, _), items in groupby(pending, key=lambda pair: pair[0]):
        # Resolve exclusions within one reply before applying later decisions.
        votes = {}
        for _, item in items:
            _apply_item(db, item, votes, serial)
        if any(row["is"] for row in votes.values()):
            gallery._clear_selected(groups)
        groups.update(votes)
    db["phoneChanges"] = list(_changes(before, db))


def undo(db, decision, item_id=None):
    record = db["phoneAnswers"][decision]
    target = record
    if item_id is not None:
        target = next((item for item in record["items"] if item["id"] == item_id), None)
        require(target is not None)
    if not record.get("undone") and not target.get("undone"):
        target["undone"] = True
        _rebuild(db)
    return {"undone": decision}


def _decode(mapping, items, *, stale_groups):
    rows = mapping["people"]["rows"]
    persons = {face["person"]: row["refs"][face["id"]]["ref"]
               for row in rows.values() for face in row["wire"]["faces"]
               if face.get("person") not in (None, "me")}
    decoded = []
    for item in items:
        if "people" not in item:
            continue
        iid = item["itemId"]
        lid = mapping["itemsByItemId"][iid]["localIdentifier"]
        row = rows[lid]
        edits = people_wire.answers(item["people"], row["wire"], persons)
        if stale_groups and edits:
            # Keep other edits from an old batch, without turning a stale vote into a clear.
            edits = [e for e in edits if e["op"] != "self" or "samples" not in row["refs"][e["face"]]]
            if not edits:
                continue
        assigned = {e["person"]: persons[e["person"]] for e in edits
                    if e["op"] == "assign" and e["person"] != "unknown"}
        decoded.append(dict(id=iid, asset=lid.split("/", 1)[0], row=row,
                            persons=assigned, edits=deepcopy(edits)))
    return decoded


def receive(state, mapping, decision, revision, items):
    def apply(db):
        history = db.setdefault("phoneAnswers", {})
        batch = mapping["batchId"]
        source = [{"itemId": i["itemId"], "people": i["people"]} for i in items if "people" in i]
        if decision in history:
            prior = history[decision]
            require((prior["batch"], prior["revision"], prior["source"]) == (batch, revision, source))
            return {"duplicate": True}
        if any(v["batch"] == batch and v["revision"] >= revision for v in history.values()):
            return {"stale": True}
        serial = mapping["people"]["serial"]
        stale_groups = serial <= db.get("gallery", {}).get("overrideSerial", -1)
        history[decision] = dict(batch=batch, serial=serial, revision=revision,
                                 source=source, items=_decode(mapping, items, stale_groups=stale_groups))
        _rebuild(db)
        return {"received": decision}
    return store.update(state, apply)[1]["data"]

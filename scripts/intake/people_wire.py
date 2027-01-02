"""desk-people-v1. Byte-identical in the agent, API and offline desk."""
import re
from datetime import date


def _require(ok):
    if not ok:
        raise ValueError("人物字段无效")


def _keys(row, required, optional=""):
    _require(isinstance(row, dict))
    keys = set(required.split())
    _require(keys <= row.keys() <= keys.union(optional.split()))


def _id(value):
    _require(isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value))


def _name(value):
    _require(isinstance(value, str) and 0 < len(value) <= 40 and value.strip() == value)
    _require(all(c.isalpha() or c in " ·-'’" for c in value) and any(c.isalpha() for c in value))
    _require(not re.search(r"phasset|localidentifier|zperson|zuuid|faceprint|[a-f]{32}", value, re.I))


def _date(raw, *, month_only=False):
    pattern = r"[0-9]{4}-[0-9]{2}" if month_only else r"[0-9]{4}(-[0-9]{2}(-[0-9]{2})?)?"
    _require(isinstance(raw, str) and re.fullmatch(pattern, raw))
    date.fromisoformat(raw + "-01" * (2 - raw.count("-")))


def _relation(row):
    _require(row["kind"] in ("伴侣", "朋友", "家人", "暧昧", "非恋爱亲密", "同事", "同学", "上级",
                            "下级", "合作伙伴", "客户", "介绍人", "被介绍人", "队友", "教练", "学员", "老师"))
    for key in ("from", "to"):
        if key in row:
            _date(row[key])


def _position(row):
    _require(row["position"] in ("lead", "together", "shooting", "watching"))


def photo(row, kind, tier):
    _keys(row, "presence faces", "position")
    _require(tier != "keep" and row["presence"] in ("有你", "可能有你", "不知道"))
    if "position" in row:
        _position(row)
    faces = row["faces"]
    _require(isinstance(faces, list) and len(faces) <= 128)
    _require(kind != "video" or row == {"presence": "不知道", "faces": []})
    seen = set()
    for face in faces:
        _keys(face, "id box", "person days since name relations role question group")
        _id(face["id"])
        _require(face["id"] not in seen)
        seen.add(face["id"])
        box = face["box"]
        _require(isinstance(box, list) and len(box) == 4)
        _require(all(type(n) in (int, float) and 0 <= n <= 1 for n in box))
        _require(0 < box[2] <= 1 - box[0] + 1e-9 and 0 < box[3] <= 1 - box[1] + 1e-9)
        if "person" in face and face["person"] != "me":
            _id(face["person"])
        if "days" in face:
            _require("person" in face and type(face["days"]) is int and 0 <= face["days"] <= 100000)
        if "since" in face:
            _date(face["since"], month_only=True)
        if "name" in face:
            _name(face["name"])
        if "role" in face:
            _relation({"kind": face["role"]})
        relations = face.get("relations", [])
        _require(isinstance(relations, list) and len(relations) <= 64)
        for rel in relations:
            _keys(rel, "id kind", "from to ended")
            _id(rel["id"])
            _relation(rel)
            _require(type(rel.get("ended", False)) is bool)
        if "question" in face or "group" in face:
            _require(face.get("question") in ("可能认错", "可能漏认"))
            _id(face.get("group"))
    _require((row["presence"] == "有你") == any(f.get("person") == "me" for f in faces))
    return row


def answers(rows, source=None, persons=None):
    """An item's complete ordered edits. An empty list explicitly clears the draft."""
    _require(isinstance(rows, list) and len(rows) <= 256)
    faces = {f["id"]: f for f in source["faces"]} if source is not None else None
    for row in rows:
        _require(isinstance(row, dict) and isinstance(row.get("op"), str))
        op = row["op"]
        if op == "position":
            _keys(row, "op position")
            _position(row)
            continue
        _id(row.get("face"))
        if faces is not None:
            _require(row["face"] in faces)
        if op == "self":
            _keys(row, "op face answer")
            _require(row["answer"] in ("是我", "不是我", "看不清"))
        elif op == "assign":
            _keys(row, "op face person")
            if row["person"] != "unknown":
                _id(row["person"])
                if persons is not None:
                    _require(row["person"] in persons)
                elif faces is not None:
                    _require(any(f.get("person") == row["person"] for f in faces.values()))
        elif op == "name":
            _keys(row, "op face name", "kind from")
            _name(row["name"])
            if "kind" in row or "from" in row:
                _require("kind" in row)
                _relation(row)
        elif op in ("fix", "switch", "once"):
            if op == "once":
                _keys(row, "op face kind")
            else:
                _keys(row, "op face kind" + (" relation" if op == "fix" else ""), "from relation")
                if "relation" in row:
                    _id(row["relation"])
                    _require(op == "fix" or "from" in row)
                    if faces is not None:
                        _require(any(r["id"] == row["relation"] for r in faces[row["face"]].get("relations", [])))
            _relation(row)
        else:
            _require(op in ("meet", "skip"))
            _keys(row, "op face")
    return rows

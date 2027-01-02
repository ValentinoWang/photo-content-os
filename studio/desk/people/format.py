"""Validate exchange rows independently of the local roster."""
import json
import re
import sys
from calendar import monthrange
from datetime import date, datetime
from pathlib import Path

from .constants import FIELDS, KINDS, REVERSE, SCHEMA, TOPICS


def require(ok, message="人物记录格式错误"):
    if not ok:
        raise ValueError(message)


def text(value):
    return isinstance(value, str) and bool(value.strip()) and not re.search(r"[\x00-\x1f]", value)


def bound(value, end=False, exact=False):
    require(isinstance(value, str) and re.fullmatch(r"[0-9]{4}(-[0-9]{2}){0,2}", value))
    parts = list(map(int, value.split("-")))
    require(not exact or len(parts) == 3)
    year = parts[0]
    month = parts[1] if len(parts) > 1 else (12 if end else 1)
    day = parts[2] if len(parts) > 2 else (monthrange(year, month)[1] if end else 1)
    return date(year, month, day)


def display(relations, day, topic="", override=None):
    when = bound(day, exact=True)
    active, possible = [], False
    for row in relations:
        if row["id"] == override:
            return dict(row, suggested=False)
        if row["from"] and bound(row["from"]) > when:
            continue
        if row["to"] and bound(row["to"], True) < when:
            continue
        if row.get("ended") and not row["to"]:
            possible = True
        else:
            active.append(row)
    if len(active) == 1 and not possible:
        return dict(active[0], suggested=not active[0]["from"])
    kinds = {k for terms, keys in TOPICS if any(t in topic for t in terms) for k in keys}
    matches = [r for r in active if (r["label"] if r["kind"] == "other" else r["kind"]) in kinds]
    if len(matches) == 1:
        return dict(matches[0], suggested=True)


def _relation(row, reading):
    kind = row["kind"]
    require(text(kind) and kind in KINDS and (reading or kind != "former_colleague"))
    require(text(row["label"]) or (kind != "other" and row["label"] is None))
    if kind in REVERSE:
        require(row.get("direction") in ("to_me", "from_me"))
    else:
        require(row.get("direction") is None)
    require(type(row.get("ended", False)) is bool)
    start = date.min if row["from"] is None else bound(row["from"])
    end = date.max if row["to"] is None else bound(row["to"], True)
    require(start <= end)


def validate(rows, *, reading=False):
    persons, relations, seen = set(), {}, set()
    last, unknown = -1, 0
    for i, row in enumerate(rows):
        require(isinstance(row, dict) and text(row.get("type")))
        typ = row["type"]
        require((i == 0) == (typ == "head"))
        if typ not in FIELDS:
            unknown += 1
            continue
        idx = list(FIELDS).index(typ)
        require(idx >= last, "记录顺序不对")
        last = idx
        required = set(FIELDS[typ].split())
        if typ == "relation":
            required -= {"links", "ended", "direction"}
        require(required <= row.keys(), "字段不完整")
        if typ == "head":
            require(row["schema"] == SCHEMA and text(row["made_by"]) and text(row["made_at"]))
            require(datetime.fromisoformat(row["made_at"].replace("Z", "+00:00")).tzinfo)
            continue
        key = row["id"] if typ in ("person", "relation") else row["key"]
        require(text(key) and (typ, key) not in seen)
        seen.add((typ, key))
        require("revision" not in row or (type(row["revision"]) is int and row["revision"] > 0))
        if typ in ("person", "relation"):
            links = row.get("links", {})
            require(isinstance(links, dict) and all(text(k) and text(v) for k, v in links.items()))
        if typ in ("relation", "meeting"):
            require(text(row["person"]) and row["person"] in persons)
        if typ == "person":
            require(text(row["name"]) and isinstance(row["aliases"], list) and all(map(text, row["aliases"])))
            persons.add(key)
        elif typ == "relation":
            _relation(row, reading)
            relations[key] = row["person"]
        elif typ == "meeting":
            bound(row["date"], exact=True)
            require(row["basis"] in ("same_frame", "manual") and text(row["event"]))
            require(row["place"] is None or (text(row["place"]) and not re.search(
                r"(?:[南北]纬|[东西]经|[0-9]°|[-+]?\d{1,3}\.\d+[^0-9]{1,12}[-+]?\d{1,3}\.\d+)", row["place"])))
            require(key.endswith(":" + row["person"]) and len(key) > len(row["person"]) + 1)
            rid = row["relation"]
            require(rid is None or (text(rid) and relations.get(rid) == row["person"]))
        else:
            require(row["target"] in ("relation", "meeting") and text(row["reason"]))
    require(last >= 0, "缺少文件头")
    return unknown


if __name__ == "__main__":
    try:
        data = [json.loads(line) for line in Path(sys.argv[1]).read_text(encoding="utf8").splitlines()]
        print(json.dumps({"ok": True, "unknown": validate(data)}))
    except (OSError, ValueError, IndexError):
        print(json.dumps({"ok": False}))
        sys.exit(2)

"""Contact import is an explicit preview. Never merge people on a name."""
import csv
import io
import json
import re
import sys
from pathlib import Path

from .format import require, text, validate
from .roster import add, clean, label, records


def encode(rows):
    return "".join(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n" for row in rows)


def _escape(value):
    return value.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;")


def export(db, fmt):
    rows = records(db)
    if fmt == "jsonl":
        return encode(rows)
    people = {r["id"]: r["name"] for r in rows if r["type"] == "person"}
    if fmt == "vcf":
        return "".join(f"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:{_escape(n)}\r\nEND:VCARD\r\n" for n in people.values())
    if fmt == "ics":
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Photo Desk//People//ZH"]
        for r in rows:
            if r["type"] == "meeting":
                lines.extend(["BEGIN:VEVENT", "UID:" + _escape(r["key"]),
                              "DTSTART;VALUE=DATE:" + r["date"].replace("-", ""),
                              "SUMMARY:" + _escape(people[r["person"]] + " " + r["event"]), "END:VEVENT"])
        return "\r\n".join([*lines, "END:VCALENDAR", ""])
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["name", "id", "relations"])
    for pid, name in people.items():
        names = [label(r) for r in rows if r["type"] == "relation" and r["person"] == pid]
        writer.writerow([name, pid, "、".join(names)])
    return out.getvalue()


def _contacts(raw, fmt):
    if fmt == "csv":
        for row in csv.DictReader(io.StringIO(raw)):
            yield row.get("name") or row.get("姓名")
    else:
        for part in re.split("(?im)^BEGIN:VCARD", re.sub(r"\r?\n[ \t]", "", raw))[1:]:
            match = re.search(r"(?im)^FN(?:;[^:]*)?:(.*)$", part)
            yield re.sub(r"\\([,;\\])", r"\1", match[1].strip()) if match and "END:VCARD" in part.upper() else None


def _import_records(db, rows):
    for row in rows:
        typ = row["type"]
        if typ in ("person", "relation", "head"):
            continue
        if typ == "meeting" and row["key"] not in db["confirmed"]:
            if row["key"] not in db["withdrawals"]:
                db["manual"].setdefault(row["key"], clean(row))
        elif typ == "withdraw":
            key = row["key"]
            if row["target"] == "meeting":
                db["manual"].pop(key, None)
                db["confirmed"].pop(key, None)
            else:
                old = db["relations"].get(key)
                require(not old or not old.get("source"))
                db["relations"].pop(key, None)
                for event in db["events"].values():
                    event["roles"] = [r for r in event["roles"] if r["relation"] != key]
                for item in db["manual"].values():
                    if item["relation"] == key:
                        item["relation"] = None
            db["withdrawals"][key] = clean(row)


def read(db, args):
    require(bool(args.file) != args.stdin)
    raw = sys.stdin.read() if args.stdin else Path(args.file).read_text(encoding="utf-8-sig")
    fmt = args.format or ("jsonl" if args.stdin else Path(args.file).suffix.lower()[1:])
    require(fmt in ("jsonl", "vcf", "csv"))
    result = dict(new=0, duplicates=0, skipped=[], unknown=0)
    names = {r["name"] for r in db["people"].values()}
    if fmt == "jsonl":
        rows = [json.loads(s) for s in raw.splitlines()]
        result["unknown"] = validate(rows)
        if args.cmd == "validate":
            return result
        contacts = [(i, r["name"], clean(r)) for i, r in enumerate(rows, 1) if r["type"] == "person"]
    else:
        contacts = [(i, n, None) for i, n in enumerate(_contacts(raw, fmt), 1)]
        require(contacts or not raw.strip(), "通讯录中没有可读的条目。")
    for i, name, person in contacts:
        if not text(name):
            result["skipped"].append(dict(line=i, reason="缺少有效姓名"))
            continue
        if name in names:
            result["duplicates"] += 1
        names.add(name)
        if person and person["id"] in db["people"]:
            result["skipped"].append(dict(line=i, reason="编号已有，保留本机内容"))
            continue
        result["new"] += 1
        if args.yes:
            if person:
                db["people"][person["id"]] = person
            else:
                add(db, name)
    if fmt == "jsonl" and args.yes:
        for r in rows:
            if r["type"] == "relation":
                db["relations"].setdefault(r["id"], {"links": {}, **clean(r)})
        _import_records(db, rows)
    return result

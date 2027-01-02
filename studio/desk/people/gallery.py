"""Read a consistent database snapshot. Never retain library cluster IDs."""
import hashlib
import json
import sqlite3
import time
from bisect import bisect_left
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .format import require


def _snapshot(path, details=None):
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    deadline = time.monotonic() + 60

    def progress(status, remaining, total):
        if time.monotonic() > deadline:
            raise TimeoutError("snapshot")

    with closing(sqlite3.connect(uri, uri=True)) as source, closing(sqlite3.connect(":memory:")) as copy:
        source.execute("PRAGMA query_only = ON")
        source.backup(copy, pages=512, progress=progress)
        copy.execute("PRAGMA trusted_schema = OFF")
        tables = {}
        for name, required in {
            "ZASSET": "Z_PK ZUUID ZDATECREATED",
            "ZDETECTEDFACE": "ZASSETFORFACE ZPERSONFORFACE ZCENTERX ZCENTERY ZSIZE ZBODYWIDTH",
            "ZEXTENDEDATTRIBUTES": "ZASSET ZLENSMODEL",
        }.items():
            tables[name] = {col[1] for col in copy.execute(f"PRAGMA table_info({name})")}
            if not set(required.split()) <= tables[name]:
                raise ValueError("照片库结构不支持：" + name)
        assets = tables["ZASSET"]
        filters = [sql for field, sql in (("ZKIND", "a.ZKIND=0"), ("ZTRASHEDSTATE", "a.ZTRASHEDSTATE=0"),
                                          ("ZKINDSUBTYPE", "coalesce(a.ZKINDSUBTYPE,0)<>10")) if field in assets]
        where = " AND ".join(filters) or "1"
        camera = "x.ZCAMERAMODEL" if "ZCAMERAMODEL" in tables["ZEXTENDEDATTRIBUTES"] else "NULL"
        sql = f"""SELECT a.ZUUID,a.ZDATECREATED,x.ZLENSMODEL,f.ZPERSONFORFACE,
                  f.ZCENTERX,f.ZCENTERY,f.ZSIZE,f.ZBODYWIDTH,{camera}
                  FROM ZASSET a LEFT JOIN ZEXTENDEDATTRIBUTES x ON x.ZASSET=a.Z_PK
                  LEFT JOIN ZDETECTEDFACE f ON f.ZASSETFORFACE=a.Z_PK WHERE {where}
                  ORDER BY a.ZDATECREATED,a.ZUUID,f.ZCENTERX"""
        if details is not None:
            face_columns = tables["ZDETECTEDFACE"]
            geometry = {"ZWIDTH", "ZHEIGHT"} <= assets
            dims = "a.ZWIDTH,a.ZHEIGHT" if geometry else "NULL,NULL"
            eyes = "f.ZEYESSTATE" if "ZEYESSTATE" in face_columns else "NULL"
            extra = f"""SELECT a.ZUUID,f.ZCENTERX,f.ZCENTERY,f.ZSIZE,{dims},{eyes}
                        FROM ZASSET a JOIN ZDETECTEDFACE f ON f.ZASSETFORFACE=a.Z_PK
                        WHERE {where} AND f.ZSIZE>0"""
            for asset, x, y, size, width, height, eye in copy.execute(extra):
                details[(asset, x, y, size)] = (width, height, eye)
        return list(copy.execute(sql))


def _read(path, offset, details=None):
    photos, groups = {}, defaultdict(list)
    epoch = datetime(2001, 1, 1, tzinfo=timezone.utc)
    zone = timezone(timedelta(minutes=offset))
    for asset, ts, lens, group, x, y, size, body, camera in _snapshot(path, details):
        require(isinstance(asset, str) and asset)
        day = (epoch + timedelta(seconds=ts)).astimezone(zone).date().isoformat()
        photo = photos.setdefault(asset, dict(day=day, ts=ts, camera=camera, faces=[],
                                               front="front" in (lens or "").lower()))
        if size is None and body is None and group is None:
            continue
        size, body = float(size or 0), float(body or 0)
        require(0 <= size <= 1 and 0 <= body < 2)
        body = min(body, 1.0)  # 画面外的身体也可能计入估宽。
        sample = None
        if size:
            require(x is not None and y is not None)
            sample = [asset, x, y, size]
            if group:
                groups[group].append((photo, sample))
        photo["faces"].append((group, size, body, sample))
    return photos, groups


def _samples(group):
    by_year = {}
    for photo, sample in group:
        by_year.setdefault(photo["day"][:4], sample)
    return list(by_year.values())


def _sample_key(samples):
    return hashlib.sha256(json.dumps(samples).encode()).hexdigest()[:16]


def _clear_selected(answers):
    for key in [key for key, row in answers.items() if row["is"]]:
        del answers[key]


def _identity(groups, state, answers, *, confirm=None, skip=False):
    options = {}
    indexes = defaultdict(set)
    mixed = set()
    for group, entries in groups.items():
        samples = _samples(entries)
        days = {p["day"] for p, _ in entries if p["front"]}
        count = len({sample[0] for _, sample in entries})
        options[group] = dict(key=_sample_key(samples), days=len(days), count=count, samples=samples)
        for _, sample in entries:
            indexes[tuple(sample)].add(group)
        if count != len(entries):
            mixed.add(group)

    if confirm:
        lookup = {row["key"]: row["samples"] for row in options.values()}
        require(all(key in lookup for key in confirm))
        state.update(confirmed=True, samples=[lookup[key] for key in confirm])
    elif skip:
        state["confirmed"] = False
    if confirm or skip:
        _clear_selected(answers)
    chosen = (state["samples"] if state.get("confirmed") else
              [row["samples"] for row in answers.values() if row["is"]])
    mine = set()
    for samples in chosen:
        ids = set().union(*(indexes[tuple(s)] for s in samples))
        if len(ids) != 1:
            state["confirmed"] = False
            mine.clear()
            break
        mine.update(ids)
    state["active"] = bool(mine)
    return mine, options, indexes, mixed


def face_key(sample):
    return "|".join(map(str, sample))


def apply_answers(photos, mine, guests, answers):
    """Apply local face corrections before counting days and classifying photos."""
    if not answers or not mine:
        return
    groups = {ref: group for group, ref in guests.items()}
    groups["me"] = next(iter(mine))
    for photo in photos.values():
        for i, (_, size, body, sample) in enumerate(photo["faces"]):
            if sample and (ref := answers.get(face_key(sample))) is not None:
                photo["faces"][i] = (groups.get(ref), size, body, sample)


def _guests(groups, photos, mine, state, indexes, mixed, co_days=None, answers=None):
    known = state.setdefault("guests", {})
    guests = {}
    for ref, samples in known.items():
        ids = [indexes[tuple(s)] for s in samples]
        if all(ids) and len(set().union(*ids)) == 1:
            group = next(iter(ids[0]))
            if group not in mixed and group not in mine:
                guests[group] = ref
    apply_answers(photos, mine, guests, answers)
    days = defaultdict(set)
    for p in photos.values():
        faces = {g for g, size, _, _ in p["faces"] if size and g}
        if faces & mine:
            for group in faces - mine - mixed:
                days[group].add(p["day"])
            # A directly named face can have a roster ID but no gallery group.
            if co_days is not None and answers:
                for group, size, _, sample in p["faces"]:
                    if not group and size:
                        ref = answers.get(face_key(sample))
                        if ref and ref != "unknown":
                            co_days[ref].add(p["day"])
    for group, dates in days.items():
        if len(dates) >= 3 and group not in guests:
            ref = f"常客{len(known)+1:02d}"
            known[ref] = _samples(groups[group])
            guests[group] = ref
        if co_days is not None and group in guests:
            co_days[guests[group]].update(dates)
    return guests


def _classify(photo, mine, guests, review):
    faces = [f for i, f in enumerate(photo["faces"]) if i not in review.get("ignore", [])]
    size_max = max((f[1] for f in faces), default=0)
    body_max = max((f[2] for f in faces), default=0)
    mismatch = review.get("count", len(faces)) != len(faces)
    presence = "absent" if mine else "unknown"
    people, leads = [], 0
    for i, (group, size, body, _) in enumerate(faces):
        lead = size >= .6 * size_max if size else body and body >= .6 * body_max
        if lead:
            leads += 1
        ref = "me" if group in mine else guests.get(group, f"路人{i+1}")
        role = "lead" if lead else "background"
        if mismatch or not (size or body):
            role = "unsure"
        if not size and (ref == "me" or group in guests):
            role = "maybe"
        if ref == "me":
            presence = role
        people.append(dict(person=ref, presence=role))
    if presence == "absent" and (mismatch or not faces or any(not g for g, *_ in faces)):
        presence = "unknown"
    if presence in ("maybe", "unknown"):
        shutter = "unknown"
    elif presence != "absent":
        shutter = "me" if photo["front"] or review.get("mirror_self") else "other"
    elif photo["front"]:
        shutter = "other"
    else:
        shutter = "unknown"
    if mismatch:
        scene = "unknown"
    elif not faces:
        scene = "empty" if review.get("count") == 0 else "unknown"
    elif leads >= 2 and review.get("posed"):
        scene = "group"
    elif presence == "lead":
        scene = "frame" if leads >= 2 else "selfie" if shutter == "me" else "solo"
    elif presence in ("background", "unsure"):
        scene = "present"
    elif presence == "absent":
        scene = "other" if leads else "passers"
    else:
        scene = "unknown"
    return dict(people=people, me=presence, scene=scene, shutter=shutter, leads=leads)


def stack(tag):
    visible = {p["person"] for p in tag["people"] or () if p["presence"] not in ("unknown", "maybe")}
    if "me" in visible:
        return "us" if len(visible) > 1 else "me"
    return "they" if visible else "none"


def scan(db, a):
    try:
        photos, groups = _read(a.db, a.offset)
    except (ValueError, TypeError, OverflowError, OSError, sqlite3.Error) as exc:
        db.setdefault("gallery", {})["unreadable"] = True
        return dict(me="unknown", why=f"无法核对图库（{type(exc).__name__}），本人在不在不知道。")
    state = db.setdefault("gallery", {})
    state["unreadable"] = False
    mine, options, indexes, mixed = _identity(groups, state, db["selfGroups"], confirm=a.confirm, skip=a.skip)
    if a.confirm or a.skip:
        state["overrideSerial"] = db.get("peopleSerial", 0)
    candidates = sorted(options.values(), key=lambda row: -row["days"])[:8]
    answer = dict(me="confirmed" if mine else "unknown", candidates=candidates, guests=[], photos=len(photos))
    if not mine:
        answer["why"] = "还没确认哪个是你"
        return answer
    guests = _guests(groups, photos, mine, state, indexes, mixed, answers=db.get("faceAnswers"))
    answer["guests"] = sorted(guests.values())
    if not a.event:
        return answer
    event = db["events"][a.event]
    reviews = json.loads(Path(a.review).read_text()) if a.review else {}
    require(isinstance(reviews, dict))
    days, seen = defaultdict(set), defaultdict(list)
    tags = {}
    for asset, p in photos.items():
        info = _classify(p, mine, guests, reviews.get(asset, {}))
        if p["camera"]:
            days[p["camera"]].add(p["day"])
            if info["shutter"] == "other" and info["me"] in ("lead", "background", "unsure"):
                seen[p["camera"]].append(p["ts"])
        if event["from"] <= p["day"] <= event["to"] and (not a.review or asset in reviews):
            tags[asset] = info
    for asset, info in tags.items():
        p = photos[asset]
        camera = p["camera"]
        if camera and info["me"] == "absent" and not p["front"] and len(days[camera]) >= 15:
            times = seen[camera]
            idx = bisect_left(times, p["ts"] - 600)
            if idx == len(times) or times[idx] > p["ts"] + 600:
                info["shutter"] = "likely_me"
        if db["photos"].get(asset, {}).get("set_by") != "user":
            db["photos"][asset] = dict(type="photo_tag", photo=asset, event=a.event, date=p["day"],
                                       set_by="ai", origin="gallery", **info)
    return answer

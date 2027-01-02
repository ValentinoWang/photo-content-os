"""Mirror confirmed faces into regular albums, tracking only our own additions."""
import json
import os
import sqlite3
import time
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from scripts.atomic_write import write_json_atomic
from scripts.intake import photos_album_pull as helper

from . import gallery, roster
from .constants import ALBUM_BATCH, ALBUM_PREFIX, ALBUM_RECORD
from .format import require


class _Unavailable(Exception):
    pass


def _wanted(db, path):
    state = deepcopy(db.get("gallery", {}))
    if not state.get("confirmed") and not any(r["is"] for r in db["selfGroups"].values()):
        return {}
    path = path or os.environ.get("PHOTOS_DB") or Path.home() / "Pictures/Photos Library.photoslibrary/database/Photos.sqlite"
    photos, groups = gallery._read(path, 480)
    mine, _, indexes, mixed = gallery._identity(groups, state, db["selfGroups"])
    if not mine:
        return {}
    corrections = db.get("faceAnswers", {})
    guests = gallery._guests(groups, photos, mine, state, indexes, mixed, answers=corrections)
    wanted = {"me": set(), **{pid: set() for pid, p in db["people"].items() if p["name"].strip()}}
    for asset, photo in photos.items():
        for group, _, _, sample in photo["faces"]:
            if not sample:
                continue
            key = gallery.face_key(sample)
            if key in db.get("unclear", {}):
                continue
            ref = corrections.get(key, "me" if group in mine else guests.get(group))
            pid = db["guests"].get(ref, ref)
            if pid in wanted:
                wanted[pid].add(asset + "/L0/001")
    return wanted


def _titles(db, wanted):
    titles, blocked, names = {}, {}, {}
    for pid in wanted:
        name = "我" if pid == "me" else db["people"][pid]["name"].strip()
        title = ALBUM_PREFIX + name
        if name in names:
            def relation(person):
                return next((roster.label(r) for r in reversed(roster.related(db, person))
                             if not (r.get("ended") or r.get("to") or r.get("display_to"))), "")
            label = relation(pid)
            if not label or label == relation(names[name]):
                blocked[pid] = title
                continue
            title += f"（{label}）"
        if title in titles.values():
            blocked[pid] = title
            continue
        names.setdefault(name, pid)
        titles[pid] = title
    return titles, blocked


def _ids(values):
    require(isinstance(values, list) and all(isinstance(v, str) and v for v in values))
    require(len(set(values)) == len(values))
    return set(values)


def _load(path):
    try:
        data = json.loads(path.read_text(encoding="utf8"))
        require(data["version"] == 1 and isinstance(data["people"], dict))
        seen = set()
        for person, row in data["people"].items():
            require(person and isinstance(row["id"], str) and row["id"] and row["id"] not in seen)
            seen.add(row["id"])
            require(not _ids(row["owned"]) & _ids(row["excluded"]))
        plan = data["pending"]
        if plan is not None:
            row = data["people"].get(plan["person"])
            require(plan["action"] == "write" and plan["person"] and plan["id"] == (row and row["id"]))
            require(plan["title"].startswith(ALBUM_PREFIX) and plan["target"].startswith(ALBUM_PREFIX))
            require(plan["id"] or plan["title"].startswith(ALBUM_PREFIX + "同步中·"))
            add, remove = _ids(plan["add"]), _ids(plan["remove"])
            require(len(add | remove) <= ALBUM_BATCH and not add & remove)
            require(remove <= set(row["owned"] if row else []))
        return data
    except FileNotFoundError:
        return dict(version=1, people={}, pending=None)
    except (OSError, ValueError, AttributeError, TypeError, KeyError) as exc:
        raise _Unavailable("人物相册记录读不了，请先检查记录。") from exc


def _save(path, data):
    try:
        write_json_atomic(path, data, random_temp=True, mode=0o600, fsync=True, allow_nan=False)
    except OSError as exc:
        raise _Unavailable("没能保存相册记录，请检查磁盘后重试。") from exc


def _call(path, request):
    with TemporaryDirectory() as directory:
        source, result = Path(directory) / "request.json", Path(directory) / "result.json"
        write_json_atomic(source, request, mode=0o600)
        count = len(request.get("add", [])) + len(request.get("remove", []))
        timeout = helper.compute_helper_timeout(count)
        reply = helper.invoke_helper(
            ["--mode", "people-album", "--ids-file", str(source), "--result", str(result),
             "--app-lock", str(path.with_name(".people-albums.app.lock")), "--deadline", str(time.time() + timeout)],
            result_path=result, timeout=timeout)
    if reply.get("ok") is not True:
        reasons = {
            "authorization_denied": "没有访问照片的权限，请在系统设置里允许访问全部照片。",
            "album_conflict": "已有同名相册，请先改名。",
            "album_missing": "找不到原来的人物相册，请先检查相册。",
            "helper_timeout": "核对相册超时，下次同步会重试。",
            "album_busy": "正在同步人物相册，请稍后再试。",
        }
        raise _Unavailable(reasons.get(reply.get("code"), "没能核对人物相册，下次同步会重试。"))
    return reply


def _album(row):
    require(isinstance(row["id"], str) and row["id"] and isinstance(row["title"], str))
    _ids(row["assets"])
    return row


def _settle(data, plan, actual):
    person = plan["person"]
    row = data["people"].setdefault(person, dict(id=actual["id"], owned=[], excluded=[]))
    present = set(actual["assets"])
    # Missing planned removals are ours. Other missing owned photos are user edits.
    row["excluded"] = sorted(set(row["excluded"]) | (set(row["owned"]) - present - set(plan["remove"])))
    row["owned"] = sorted((set(row["owned"]) | set(plan["add"])) & present)
    data["pending"] = None


def _recover(data, albums, path, apply):
    plan = data["pending"]
    if not plan:
        return
    if plan["id"]:
        actual = albums.get(plan["id"])
        if not actual or not actual["title"].startswith(ALBUM_PREFIX):
            raise _Unavailable("找不到上次写入的人物相册，请先检查相册。")
    else:
        matches = [a for a in albums.values() if a["title"] == plan["title"]]
        if len(matches) > 1:
            raise _Unavailable("上次同步的临时相册有同名，请先改名。")
        actual = matches[0] if matches else None
    if actual:
        _settle(data, plan, actual)
    else:
        data["pending"] = None
    if apply:
        _save(path, data)


def _write(path, data, person, album, target, add, remove):
    while not album or album["title"] != target or add or remove:
        # A unique staging title makes a lost create reply recoverable without
        # taking ownership of somebody else's album with the requested name.
        title = target if album else ALBUM_PREFIX + "同步中·" + uuid4().hex
        chunk = add[:ALBUM_BATCH]
        drop = remove[:ALBUM_BATCH - len(chunk)]
        plan = dict(action="write", person=person, id=album and album["id"], title=title,
                    target=target, add=chunk, remove=drop)
        data["pending"] = plan
        _save(path, data)
        actual = _album(_call(path, plan)["album"])
        if (actual["title"] != title or (album and actual["id"] != album["id"])
                or not set(chunk) <= set(actual["assets"]) or set(drop) & set(actual["assets"])):
            raise _Unavailable("写完后相册内容没有对上，下次同步会重新核对。")
        _settle(data, plan, actual)
        _save(path, data)
        album = actual
        add, remove = add[len(chunk):], remove[len(drop):]


def _reconcile(path, db, wanted, apply):
    data = _load(path)
    people = data["people"]
    titles, blocked = _titles(db, wanted)
    request = dict(action="read", ids=[r["id"] for r in people.values()],
                   titles=list(titles.values()), assets=sorted(set().union(*wanted.values())))
    if data["pending"]:
        request["titles"].append(data["pending"]["title"])
    result = _call(path, request)
    visible = _ids(result["visible"])
    albums = {a["id"]: _album(a) for a in result["albums"]}
    require(len(albums) == len(result["albums"]))
    _recover(data, albums, path, apply)
    summary = []
    warnings = [f"「{name}」重名了，关系也区分不开，请先改名。" for name in blocked.values()]
    for pid in dict.fromkeys([*titles, *people]):
        if pid in blocked:
            continue
        row = people.get(pid)
        album = albums.get(row["id"]) if row else None
        if row and (not album or not album["title"].startswith(ALBUM_PREFIX)):
            warnings.append(f"找不到原来的「{titles.get(pid, '人物相册')}」，请先检查相册。")
            continue
        title = titles.get(pid) or album["title"]
        if any(a["title"] == title and a is not album for a in albums.values()):
            warnings.append(f"「{title}」已有同名相册，请先改名。")
            continue
        present = set(album["assets"]) if album else set()
        desired = wanted.get(pid, set()) & visible
        excluded = set()
        if row:
            excluded = set(row["excluded"]) | (set(row["owned"]) - present)
            if excluded != set(row["excluded"]):
                row.update(excluded=sorted(excluded), owned=sorted(set(row["owned"]) & present))
                if apply:
                    _save(path, data)
        add = sorted(desired - present - excluded)
        remove = sorted(set(row["owned"]) - desired) if row else []
        action = "新建" if not album else ("改名" if album["title"] != title else "同步")
        summary.append(dict(title=title, action=action, added=len(add), removed=len(remove)))
        if apply:
            _write(path, data, pid, album, title, add, remove)
    return dict(ok=not warnings, albums=summary, why="".join(warnings))


def _sync(state, db, path, apply):
    try:
        wanted = _wanted(db, path)
        if not wanted:
            return dict(ok=False, albums=[], why="还没确认哪个是你")
        with helper.acquire_file_lock(state / ".people-albums.lock") as acquired:
            if not acquired:
                raise _Unavailable("正在同步人物相册，请稍后再试。")
            return _reconcile(state / ALBUM_RECORD, db, wanted, apply)
    except _Unavailable as exc:
        return dict(ok=False, albums=[], why=str(exc))
    except (OSError, ValueError, KeyError, AttributeError, TypeError, OverflowError, sqlite3.Error):
        return dict(ok=False, albums=[], why="无法核对照片库或相册内容，请检查后重试。")

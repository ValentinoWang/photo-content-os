"""A local, explicitly installed command. Transport state is per destination."""
import hashlib
import json
import re
import subprocess
from pathlib import Path

from . import constants, roster
from .exchange import encode
from .format import require, text, validate


def _fingerprint(command):
    return hashlib.sha256(json.dumps(command).encode()).hexdigest()


def _manifest(folder):
    manifest = json.loads((folder / "plugin.json").read_text(encoding="utf8"))
    require(isinstance(manifest, dict) and manifest.get("schema") == constants.SCHEMA)
    require(text(manifest.get("name")) and re.fullmatch(r"[\w.-]+", manifest["name"]))
    require(text(manifest.get("version")))
    cmd = manifest.get("command")
    require(isinstance(cmd, list) and cmd and all(map(text, cmd)))
    return manifest


class NotStarted(ValueError):
    """The adapter was never invoked, so there is nothing to retract."""


def invoke(db, name, action, rows=(), dry=False):
    try:
        entry = db["plugins"][name]
        folder = Path(entry["folder"])
        manifest = _manifest(folder)
        require(manifest["name"] == name and _fingerprint(manifest["command"]) == entry["fingerprint"])
    except (OSError, KeyError, ValueError) as exc:
        raise NotStarted("无法启动插件。") from exc
    try:
        result = subprocess.run([*manifest["command"], action, *(["--dry-run"] if dry else [])],
                                cwd=folder, input=encode(rows), capture_output=True, check=True,
                                encoding="utf8", timeout=constants.TIMEOUT)
        lines = result.stdout.splitlines()
        replies = []
        for line in lines:
            try:
                replies.append(json.loads(line))
            except ValueError:
                if action != "push":
                    raise
        return replies
    except OSError as exc:
        raise NotStarted("无法启动插件。") from exc
    except (ValueError, subprocess.SubprocessError) as exc:
        raise ValueError("插件不可用，请检查安装目录和连接。") from exc


def directory(db, name):
    rows = invoke(db, name, "people")
    validate([roster.head(), *rows], reading=True)
    require(all(r["type"] in ("person", "relation") for r in rows))
    return rows


def manage(db, a):
    if a.action == "install":
        folder = Path(a.name).expanduser().resolve(strict=True)
        m = _manifest(folder)
        db["plugins"][m["name"]] = dict(folder=str(folder), fingerprint=_fingerprint(m["command"]))
        return {"name": m["name"]}
    if a.action == "remove":
        db["plugins"].pop(a.name)
        return {"removed": a.name}
    if a.action == "people":
        return {"items": directory(db, a.name)}
    if a.name not in db["plugins"]:
        return dict(status="not_connected", why="未安装这个插件。")
    try:
        reply, = invoke(db, a.name, "check")
        require(isinstance(reply, dict) and reply.get("status") in ("ready", "not_connected", "unreadable")
                and text(reply.get("why")))
        return reply
    except NotStarted as exc:
        return dict(status="unreadable", why=str(exc))
    except ValueError as exc:
        if isinstance(exc.__cause__, subprocess.CalledProcessError):
            return dict(status="unreadable", why="插件异常退出，请检查插件安装和依赖。")
        return dict(status="unreadable", why="无法读取插件状态，请检查目录和连接。")


def _external(row, name):
    value = row.get("links", {}).get(name) or row["id"].removeprefix(name + ":")
    require(text(value))
    return value


def claim(db, a):
    rows = directory(db, a.to)
    remote = next((r for r in rows if r["type"] == "person" and r["id"] == a.external), None)
    require(remote and a.guest.startswith("常客"))
    external = _external(remote, a.to)
    match = next((p for p in db["people"].values() if p["links"].get(a.to) == external), None)
    if a.person:
        person = db["people"][roster.resolve(db, a.person)]
        require((not match or match == person) and person["links"].get(a.to, external) == external)
    else:
        person = match or roster.add(db, remote["name"], remote["aliases"])
    pid = person["id"]
    local = roster.related(db, pid)
    incoming = [r for r in rows if r["type"] == "relation" and r["person"] == a.external]
    if local and incoming and not a.choose:
        return dict(conflict={"local": local, "remote": incoming})
    if person["links"].get(a.to) != external:
        history = db["delivery"].get(a.to, {})
        for key, item in list(history.items()):
            if item["result"] == "rejected" and (key == pid or item["content"].get("person") == pid):
                del history[key]
    person["links"][a.to] = external
    db["guests"][a.guest] = pid
    if a.choose != "local":
        for remote_row in incoming:
            ext = _external(remote_row, a.to)
            old = next((r for r in local if r["links"].get(a.to) == ext), None)

            rid = old["id"] if old else roster.uid("r")
            db["relations"][rid] = dict(roster.clean(remote_row), id=rid, person=pid,
                                        links={a.to: ext}, source=a.to)
        if a.choose == "remote":
            for row in local:
                if not db["relations"][row["id"]].get("source"):
                    row["hidden"] = True
    return person


def _key(row):
    return row.get("id") or row["key"]


def _content(row):
    return {k: v for k, v in row.items() if k not in ("revision", "links")}


def _batch(db, name):
    history = db["delivery"].get(name, {})
    current = {_key(row): row for row in roster.records(db)[1:]}
    for key, state in history.items():
        if key not in current and state["content"].get("basis") == "same_frame" and state["result"] != "rejected":
            current[key] = dict(type="withdraw", target="meeting", key=key, reason="认错人")
        if key not in current and state["content"]["type"] == "withdraw" and state["result"] == "failed":
            current[key] = state["content"]
    pending, blocked = {}, set()
    for key, row in current.items():
        state = history.get(key, {})
        same = state.get("content") == _content(row)
        if same and state["result"] == "rejected":
            blocked.add(key)
        if row.get("person") in blocked or row.get("relation") in blocked:
            blocked.add(key)
        if key in blocked or (same and state["result"] != "failed"):
            continue
        if row["type"] == "withdraw" and (not state or state["result"] == "rejected"):
            continue
        pending[key] = row
    # A retry still needs the referenced records in the same document.
    include = set(pending)
    for row in pending.values():
        include.update((row.get("person"), row.get("relation")))
    batch = []
    for key, row in current.items():
        if key not in include:
            continue
        prev = history.get(key, {})
        revision = max(db["versions"].get(key, 1), prev.get("revision", 0) + int(prev.get("content") != _content(row)))
        sent = dict(row, revision=revision)
        if "links" in row:
            sent["links"] = {name: row["links"][name]} if name in row["links"] else {}
        batch.append(sent)
    validate([roster.head(), *batch])
    return batch, list(pending.values())


def _receipt(row, replies):
    key = _key(row)
    matches = [x for x in replies if isinstance(x, dict) and x.get("key") == key]
    if len(matches) == 1:
        x = matches[0]
        if (x.get("type") == "receipt" and x.get("result") in ("new", "updated", "same", "rejected", "failed")
                and (x.get("withdrawn") is True) == (row["type"] == "withdraw")
                and (text(x.get("why")) if x["result"] in ("rejected", "failed") else text(x.get("external_id")))):
            return x
    return dict(type="receipt", key=key, result="failed", why="没有收到有效回执。")


def send(db, a):
    rows, pending = _batch(db, a.to)
    if a.cmd == "pending":
        return {"items": pending}
    replies = []
    started = True
    if rows:
        try:
            replies = invoke(db, a.to, "push", [roster.head(), *rows], a.dry_run)
        except NotStarted:
            started = False
        except ValueError:
            pass
    receipts = [_receipt(row, replies) for row in rows]
    if started and not a.dry_run and a.to in db["plugins"] and rows:
        history = db["delivery"].setdefault(a.to, {})
        for row, receipt in zip(rows, receipts):
            key, result = _key(row), receipt["result"]
            if key in history and result == "failed" and history[key]["content"] == _content(row) and history[key]["result"] != "failed":
                continue
            history[key] = dict(content=_content(row), result=result, revision=row["revision"],
                                why=receipt.get("why"), external_id=receipt.get("external_id"))
            if result in ("new", "updated", "same") and row["type"] in ("person", "relation"):
                table = "people" if row["type"] == "person" else "relations"
                db[table][key].setdefault("links", {})[a.to] = receipt["external_id"]
    return dict(rows=rows, receipts=receipts, failed=sum(r["result"] == "failed" for r in receipts))

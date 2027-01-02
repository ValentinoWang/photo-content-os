import json
import sqlite3
from functools import partial
from pathlib import Path

import pytest
from test_people_inbox import confirm, fake
from scripts.intake import photos_album_pull
from studio.desk.people import commands, store


class Library:
    """Only the app boundary is fake. Keep changes even when its reply is lost."""

    def __init__(self, root, monkeypatch):
        self.root = root
        self.path = fake(root / "gallery")
        self.record = root / "people-albums.json"
        self.rows = {}
        self.writes = []
        self.denied = self.interrupt = False
        self.calls = 0
        invoke = partial(photos_album_pull.invoke_helper, launcher=self.launch)
        monkeypatch.setattr(photos_album_pull, "invoke_helper", invoke)

    def run(self, apply=True):
        args = ["albums", "--db", str(self.path)]
        return commands.run(self.root, args + (["--apply"] if apply else []))[1]["data"]

    def launch(self, app, args, result, timeout):
        self.calls += 1
        assert args[:2] == ["--mode", "people-album"] and timeout
        req = json.loads(Path(args[args.index("--ids-file") + 1]).read_text())
        if self.denied:
            reply = dict(ok=False, code="authorization_denied")
        elif req["action"] == "read":
            visible = sorted(set(req["assets"]) - {"asset5/L0/001"})
            reply = dict(ok=True, albums=list(self.rows.values()), visible=visible)
        else:
            assert json.loads(self.record.read_text())["pending"] == req
            assert len(req["add"]) + len(req["remove"]) <= 500
            self.writes.append(req)
            key = req["id"]
            if not key:
                key = str(len(self.rows) + 1)
                self.rows[key] = dict(id=key, title=req["title"], assets=[])
            row = self.rows[key]
            row.update(title=req["title"], assets=sorted(
                (set(row["assets"]) | set(req["add"])) - set(req["remove"])))
            if self.interrupt:
                self.interrupt = False
                raise KeyboardInterrupt
            reply = dict(ok=True, album=row)
        result.write_text(json.dumps(reply))
        return 0

    def row(self, name):
        return next(r for r in self.rows.values() if r["title"] == "人物·" + name)


@pytest.fixture
def library(tmp_path, monkeypatch):
    lib = Library(tmp_path, monkeypatch)
    with sqlite3.connect(lib.path) as sql:
        sql.execute("UPDATE ZASSET SET ZTRASHEDSTATE=1 WHERE Z_PK=6")
    confirm(tmp_path, lib.path)
    lib.pid = commands.run(tmp_path, ["add", "小林"])[1]["data"]["id"]
    commands.run(tmp_path, ["link", "常客01", lib.pid])
    return lib


def test_preview_first_sync_and_replay(library):
    lib = library
    before = (lib.root / "people.json").read_bytes()
    preview = lib.run(False)
    assert not lib.writes and not lib.record.exists()
    assert [a["action"] for a in preview["albums"]] == ["新建", "新建"], preview
    assert lib.run()["ok"] and len(lib.rows) == 2
    assert set(lib.row("我")["assets"]) == {f"asset{n}/L0/001" for n in (*range(16), 27) if n not in (5, 6)}
    assert set(lib.row("小林")["assets"]) == {f"asset{n}/L0/001" for n in (*range(3), *range(16, 27))}
    lib.writes.clear()
    assert all(a["added"] == a["removed"] == 0 for a in lib.run()["albums"])
    assert not lib.writes and (lib.root / "people.json").read_bytes() == before


def test_face_correction_undo_and_user_edits(library):
    lib = library
    lib.run()
    mine = lib.row("我")
    mine["assets"].extend(["manual", "asset30/L0/001"])
    mine["assets"].remove("asset4/L0/001")
    store.update(lib.root, lambda db: db.update(faceAnswers={
        "asset3|0.3|0.5|0.2": "unknown", "asset29|0.4|0.5|0.2": lib.pid, "asset30|0.4|0.5|0.2": "me"}))
    assert lib.run()["albums"][0]["removed"] == 1
    assert "asset3/L0/001" not in mine["assets"] and "asset29/L0/001" in lib.row("小林")["assets"]
    store.update(lib.root, lambda db: db["faceAnswers"].clear())
    assert lib.run()["albums"][0]["added"] == 1
    assert {"manual", "asset30/L0/001", "asset3/L0/001"} <= set(mine["assets"])
    assert "asset4/L0/001" not in mine["assets"] and "asset29/L0/001" not in lib.row("小林")["assets"]


def test_conflict_missing_permission_and_damaged_record(library):
    lib = library
    lib.run()
    before = lib.record.read_bytes()
    lib.writes.clear()
    mine = lib.row("我")
    del lib.rows[mine["id"]]
    lib.rows["other"] = dict(mine, id="other")
    assert "找不到" in lib.run()["why"]
    lib.rows[mine["id"]] = mine
    assert "同名" in lib.run(False)["why"] and "同名" in lib.run()["why"]
    lib.denied = True
    assert "权限" in lib.run()["why"]
    assert not lib.writes and lib.record.read_bytes() == before
    lib.record.write_text("{}")
    assert "记录" in lib.run()["why"] and lib.record.read_text() == "{}"


def test_resume_interrupted_creation_and_removal(library):
    lib = library
    lib.interrupt = True
    with pytest.raises(KeyboardInterrupt):
        lib.run()
    assert len(lib.rows) == 1 and lib.run()["ok"] and len(lib.rows) == 2
    assert json.loads(lib.record.read_text())["pending"] is None
    store.update(lib.root, lambda db: db.update(faceAnswers={"asset4|0.3|0.5|0.2": "unknown"}))
    lib.interrupt = True
    with pytest.raises(KeyboardInterrupt):
        lib.run()
    store.update(lib.root, lambda db: db["faceAnswers"].clear())
    assert lib.run()["ok"] and "asset4/L0/001" in lib.row("我")["assets"]


def test_rename_duplicate_and_withdraw(library):
    lib = library
    lib.run()
    row = lib.row("小林")
    row["assets"].append("manual")
    commands.run(lib.root, ["rename", lib.pid, "阿林"])
    assert lib.run()["ok"] and lib.row("阿林") is row
    commands.run(lib.root, ["relation", "add", lib.pid, "朋友"])
    for kind in ("家人", "朋友"):
        pid = commands.run(lib.root, ["add", "阿林"])[1]["data"]["id"]
        commands.run(lib.root, ["relation", "add", pid, kind])
        lib.run()
    assert "改名" in lib.run(False)["why"]
    assert len(lib.rows) == 3 and lib.row("阿林（家人）")
    store.update(lib.root, lambda db: db.update(people={}, relations={}, guests={}))
    assert lib.run()["ok"] and row["assets"] == ["manual"] and len(lib.rows) == 3


def test_no_identity_no_launch(tmp_path, monkeypatch):
    lib = Library(tmp_path, monkeypatch)
    assert lib.run()["why"] == "还没确认哪个是你"
    assert not lib.calls and not lib.record.exists()


def test_preexisting_album_and_batch_limit(library):
    lib = library
    lib.rows["user"] = dict(id="user", title="人物·小林", assets=["manual"])
    with sqlite3.connect(lib.path) as sql:
        for n in range(40, 541):
            sql.execute("INSERT INTO ZASSET VALUES(?,?,?,1000,800,0,0)", (n, f"asset{n}", n*86400))
            sql.execute("INSERT INTO ZDETECTEDFACE VALUES(?,?,91,.3,.5,.2,.2,1)", (n+200, n))
    assert "同名" in lib.run()["why"]
    assert len(lib.row("我")["assets"]) == 516
    assert lib.row("小林")["assets"] == ["manual"]
    assert lib.pid not in json.loads(lib.record.read_text())["people"]

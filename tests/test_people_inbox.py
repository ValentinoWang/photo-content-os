import json
import sqlite3

import pytest
from studio.desk.people import commands, roster


def fake(path):
    with sqlite3.connect(path) as sql:
        sql.executescript("""
            CREATE TABLE ZASSET(Z_PK INTEGER PRIMARY KEY, ZUUID TEXT, ZDATECREATED REAL,
                                ZWIDTH INT,ZHEIGHT INT,ZKIND INT,ZTRASHEDSTATE INT);
            CREATE TABLE ZEXTENDEDATTRIBUTES(ZASSET INT,ZLENSMODEL TEXT);
            CREATE TABLE ZDETECTEDFACE(Z_PK INTEGER PRIMARY KEY,ZASSETFORFACE INT,
                ZPERSONFORFACE INT,ZCENTERX REAL,ZCENTERY REAL,ZSIZE REAL,ZBODYWIDTH REAL,ZEYESSTATE INT);
        """)
        for n in range(37):
            sql.execute("INSERT INTO ZASSET VALUES(?,?,?,1000,800,?,0)",
                        (n, f"asset{n}", n*86400, int(n == 33)))
            if n == 35:
                continue
            def add(key, group, x, size=.2):
                sql.execute("INSERT INTO ZDETECTEDFACE VALUES(?,?,?,?,?,?,.2,1)", (key,n,group,x,.5,size))
            if n < 16:
                add(n, 91, .3)
                if n < 3:
                    add(n+100, 82, .7)
            elif n < 27:
                add(n, 82, .7)
            elif n in (27, 28):
                add(n, 91, .3, 0 if n == 28 else .2)
            else:
                add(n, None, .4, .059 if n == 31 else .2)
    return path


def confirm(state, path):
    scan = ["scan", "--db", str(path)]
    options = commands.run(state, scan)[1]["data"]["candidates"]
    key = next(o["key"] for o in options if o["samples"][0][:2] == ["asset0", .3])
    assert commands.run(state, [*scan, "--confirm", key])[1]["data"]["me"] == "confirmed"
    return json.loads((state / "people.json").read_text())


def test_scope_presence_stacks_guest_and_questions(tmp_path):
    from studio.desk.people.inbox import prepare
    ids = [0,4,16,27,28,29,30,31,32,33,35,36]
    path = fake(tmp_path / "sample")
    with sqlite3.connect(path) as sql:
        sql.executemany("UPDATE ZDETECTEDFACE SET ZCENTERX=?, ZCENTERY=?, ZSIZE=? WHERE Z_PK=?", [
            (.3, .9, .08, 4), (.3, .1, .08, 16), (.02, .98, .2, 32), (.98, .02, .2, 36),
        ])
    db = confirm(tmp_path, path)
    result = prepare(db, path, [f"asset{i}" for i in ids])
    rows = result["items"]
    assert len(rows) == len(ids)
    assert [rows[f"asset{i}"]["stack"] for i in (4,0,16,35)] == ["me","us","they","none"]
    assert rows["asset28"]["wire"] == {"presence":"可能有你","faces":[]}
    assert rows["asset35"]["wire"]["presence"] == "不知道"
    assert rows["asset0"]["wire"]["faces"][1]["days"] == 3
    assert rows["asset0"]["wire"]["presence"] == "有你"
    assert "asset" not in json.dumps([r["wire"] for r in rows.values()])
    assert rows["asset33"]["wire"]["faces"] == []
    face = lambda n: rows[f"asset{n}"]["wire"]["faces"][0]
    assert face(4)["box"] == pytest.approx([.26, .05, .08, .1])
    assert face(16)["box"] == pytest.approx([.26, .85, .08, .1])
    assert face(32)["box"] == pytest.approx([0, 0, .12, .145])
    assert face(36)["box"] == pytest.approx([.88, .855, .12, .145])
    assert all("question" not in f for row in rows.values() for f in row["wire"]["faces"])
    assert all("question" not in face(i) for i in (31,32,36))
    assert "question" not in rows["asset0"]["wire"]["faces"][1]


@pytest.mark.parametrize("problem", ["missing","columns","corrupt"])
def test_unknown(tmp_path, problem):
    from studio.desk.people.inbox import prepare
    path = tmp_path/"bad"
    if problem == "columns":
        with sqlite3.connect(path) as sql:
            sql.execute("CREATE TABLE ZASSET(other INT)")
    if problem == "corrupt":
        path.write_bytes(b"broken")
    out = prepare(roster.empty(), path, ["a"])
    assert out["why"] and out["items"]["a"]["wire"] == {"presence":"不知道","faces":[]}


def test_exam_and_tier_rules(tmp_path):
    from studio.desk.people.ranking import certify, passed, rank
    db = roster.empty()
    rows = {str(i):dict(me="lead", people=[dict(person="me",presence="lead")]) for i in range(300)}
    db["photos"].update(rows)
    assert not passed(db)
    with pytest.raises(ValueError):
        certify(db, list(rows)[:-1], errors=0)
    with pytest.raises(ValueError):
        certify(db, ["0"]*300, errors=0)
    with pytest.raises(ValueError):
        certify(db, list(rows), errors=1)
    certify(db, list(rows), errors=0)
    assert passed(db)
    samples = {
        "a":dict(event="e", me=True, guests=["g"], eyes=(False,False), score=1, usable=True),
        "b":dict(event="e", me=True, guests=[], eyes=(True,True), score=5, usable=True),
        "c":dict(event="x", me=False, guests=[], eyes=(True,True), score=2, usable=True),
        "d":dict(event="y", me=True, guests=[], eyes=(True,True), score=2, usable=False),
        "e":dict(event="z", me=True, guests=[], eyes=(True,True), score=3, usable=True),
    }
    tiers = dict(a="fine", b="cut", c="cold", d="cut", e="cold")
    assert rank(db,samples,tiers,{"b":"a"}) == (dict(a="cold", b="fine", c="cold", d="cut", e="fine"), {"a":"b"})
    roster.add(db,"甲")
    assert not passed(db)
    assert rank(db,samples,tiers,{"b":"a"}) == (tiers,{"b":"a"})
    db["exam"] = "bad"
    assert not passed(db)


def test_small_faces_and_permission_retry(tmp_path, monkeypatch):
    from studio.desk.people import gallery, inbox
    path = fake(tmp_path / "gallery")
    db = roster.empty()
    with monkeypatch.context() as patch:
        def denied(*args):
            raise PermissionError
        patch.setattr(gallery, "_snapshot", denied)
        failure = inbox.prepare(db, path, ["asset29"])
        assert "PermissionError" in failure["why"] and db == roster.empty()
    with sqlite3.connect(path) as sql:
        sql.execute("UPDATE ZDETECTEDFACE SET ZPERSONFORFACE=55 WHERE Z_PK IN (31,34)")
    result = inbox.prepare(db, path, ["asset29", "asset30", "asset31", "asset32", "asset34"])
    assert result["why"] == "还没确认哪个是你" and not result.get("unavailable")
    for n in (29, 30, 31, 32):
        assert "question" not in result["items"][f"asset{n}"]["wire"]["faces"][0]
    assert result["items"]["asset34"]["wire"]["faces"][0]["question"] == "可能漏认"


def test_references_and_capture_day(tmp_path):
    from studio.desk.people import inbox
    from types import SimpleNamespace
    path = fake(tmp_path / "gallery")
    with sqlite3.connect(path) as sql:
        # 同一张照片有两张本人的脸，跨年再留一份样本。
        sql.execute("INSERT INTO ZDETECTEDFACE VALUES(200,5,91,.7,.5,.2,.2,1)")
        sql.execute("UPDATE ZASSET SET ZDATECREATED=370*86400 WHERE Z_PK=15")
    db = confirm(tmp_path, path)
    pid = roster.add(db, "甲")["id"]
    db["guests"]["常客01"] = pid
    for kind, start, end in [("同学", "2000", "2001-01-01"), ("朋友", "2001-01-02", None)]:
        roster.relation(db, SimpleNamespace(action="add", ref=pid, kind=kind, start=start, to=end,
                                           direction=None, label=None, ended=False))
    assets = ["asset0", "asset1", "asset27", "asset29"]
    rows = inbox.prepare(db, path, assets)["items"]
    assert [rows[a]["wire"]["faces"][1]["role"] for a in assets[:2]] == ["同学", "朋友"]
    samples = db["gallery"]["samples"]
    assert [s[0] for s in samples[0]] == ["asset0", "asset15"]
    with sqlite3.connect(path) as sql:
        # 重选样本会选到更早的 asset14。
        sql.execute("UPDATE ZASSET SET ZDATECREATED=366*86400 WHERE Z_PK=14")
    def key(asset):
        return next(iter(rows[asset]["refs"].values()))["key"]
    db["faceAnswers"] = {key("asset0"): "unknown", key("asset29"): "me"}
    db["unclear"] = {key("asset27"): True}
    result = inbox.prepare(db, path, assets)
    assert result["why"] is None
    assert db["gallery"]["active"] and db["gallery"]["samples"] == samples
    updated = result["items"]
    assert updated["asset1"]["wire"]["presence"] == "有你"
    assert updated["asset1"]["wire"]["faces"][1]["days"] == 2
    assert updated["asset29"]["wire"]["presence"] == "有你"
    assert all("question" not in updated[a]["wire"]["faces"][0] for a in assets)

    # A surviving sample still identifies one group, even with a mirror in the frame.
    with sqlite3.connect(path) as sql:
        sql.execute("UPDATE ZDETECTEDFACE SET ZPERSONFORFACE=NULL WHERE Z_PK=15")
    assert inbox.prepare(db, path, assets)["why"] is None
    for first, second in ((91, 82), (None, None)):
        with sqlite3.connect(path) as sql:
            sql.execute("UPDATE ZDETECTEDFACE SET ZPERSONFORFACE=? WHERE Z_PK=0", (first,))
            sql.execute("UPDATE ZDETECTEDFACE SET ZPERSONFORFACE=? WHERE Z_PK=15", (second,))
        db = json.loads((tmp_path / "people.json").read_text())
        result = inbox.prepare(db, path, assets)
        assert result["why"] == "还没确认哪个是你"
        assert not db["gallery"]["active"] and db["gallery"]["samples"] == samples
        assert result["items"]["asset1"]["wire"]["faces"][0]["question"] == "可能漏认"


def test_manual_tag_and_named_single_face(tmp_path):
    from studio.desk.people import inbox
    path = fake(tmp_path / "gallery")
    db = roster.empty()
    assets = ["asset0", "asset29"]
    row = inbox.prepare(db, path, assets)["items"]["asset29"]
    pid = roster.add(db, "甲")["id"]
    db["faceAnswers"] = {next(iter(row["refs"].values()))["key"]: pid}
    db["photos"]["asset0"] = dict(set_by="user", people=[dict(person=pid, presence="lead")])
    out = inbox.prepare(db, path, assets)["items"]
    assert out["asset0"]["stack"] == "they" and out["asset0"]["wire"]["faces"] == []
    face = out["asset29"]["wire"]["faces"][0]
    assert face["name"] == "甲" and face["person"] != pid and "question" not in face


def test_guest_dates_after_corrections(tmp_path, monkeypatch):
    from studio.desk.people import gallery, inbox
    from unittest.mock import Mock
    path = fake(tmp_path / "gallery")
    with sqlite3.connect(path) as sql:
        sql.execute("UPDATE ZASSET SET ZDATECREATED=-86400 WHERE Z_PK=0")
    db = confirm(tmp_path, path)
    assets = ["asset0", "asset1", "asset2", "asset16", "asset29"]
    rows = inbox.prepare(db, path, assets)["items"]
    guest = rows["asset16"]["wire"]["faces"][0]
    assert (guest["days"], guest["since"]) == (3, "2000-12")
    db["guests"]["常客01"] = roster.add(db, "甲")["id"]
    pid = roster.add(db, "乙")["id"]

    def key(asset):
        row = rows[asset]
        return row["refs"][row["wire"]["faces"][-1]["id"]]["key"]

    db["faceAnswers"] = {key("asset0"): pid, key("asset29"): pid}
    read = Mock(wraps=gallery._read)
    monkeypatch.setattr(gallery, "_read", read)
    updated = inbox.prepare(db, path, assets)["items"]
    read.assert_called_once()
    for asset, expected in [("asset16", ("甲", 2, "2001-01")), ("asset29", ("乙", 1, "2000-12"))]:
        face = updated[asset]["wire"]["faces"][-1]
        assert (face["name"], face["days"], face["since"]) == expected
    db["faceAnswers"][key("asset0")] = "unknown"
    face = inbox.prepare(db, path, assets)["items"]["asset29"]["wire"]["faces"][0]
    assert face["days"] == 0 and "since" not in face

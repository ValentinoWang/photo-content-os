import json
import sqlite3

import pytest

from studio.desk import cli
from studio.desk.people import gallery


def test_read_failure_unknown(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_state", lambda: tmp_path)
    path = tmp_path / "unavailable"
    for kind in ("missing", "wrong", "corrupt"):
        if kind == "wrong":
            with sqlite3.connect(path) as conn:
                conn.execute("CREATE TABLE ZASSET (id INT)")
        if kind == "corrupt":
            path.write_text("broken")
        assert cli.main(["people", "scan", "--db", str(path)]) == 0
        result = json.loads(capsys.readouterr().out)["data"]
        assert result["me"] == "unknown" and result["why"]
        if kind == "missing":
            assert not path.exists()


def test_wal_claim_days_split_mix_and_priority(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_state", lambda: tmp_path)
    path = tmp_path / "sample.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE ZASSET (Z_PK INT, ZUUID TEXT, ZDATECREATED REAL);
        CREATE TABLE ZEXTENDEDATTRIBUTES (ZASSET INT, ZLENSMODEL TEXT);
        CREATE TABLE ZDETECTEDFACE (ZASSETFORFACE INT, ZPERSONFORFACE INT,
                   ZCENTERX REAL, ZCENTERY REAL, ZSIZE REAL, ZBODYWIDTH REAL);
    """)
    for i, day in enumerate((0, 0, 1, 366, 369, 370)):
        conn.execute("INSERT INTO ZASSET VALUES (?,?,?)", (i, f"img{i}", 86400 * day))
        conn.execute("INSERT INTO ZEXTENDEDATTRIBUTES VALUES (?,?)", (i, "back camera" if i == 4 else "front camera"))
        conn.execute("INSERT INTO ZDETECTEDFACE VALUES (?,99,.3,.3,?,.2)", (i, 0 if i == 4 else .2))
        conn.execute("INSERT INTO ZDETECTEDFACE VALUES (?,88,.5,.4,.12,.2)", (i,))
        if i < 3:
            conn.execute("INSERT INTO ZDETECTEDFACE VALUES (?,77,.7,.4,.03,.1)", (i,))
    conn.execute("UPDATE ZDETECTEDFACE SET ZBODYWIDTH=1.03 WHERE ZASSETFORFACE=4 AND ZPERSONFORFACE=99")
    conn.commit()
    photos, _ = gallery._read(path, 0)
    assert photos["img4"]["faces"][0][2] == 1
    assert photos["img3"]["faces"][0][2] == .2

    def run(*args):
        rc = cli.main(["people", *args])
        body = json.loads(capsys.readouterr().out)
        assert rc == 0, body
        return body["data"]
    run("event", "e", "--from", "2001-01-01", "--to", "2002-02-01", "--title", "云谷巡游")
    scan = ("scan", "--db", str(path), "--event", "e")
    initial = run(*scan)
    assert initial["me"] == "unknown" and not run("meetings")["items"]
    sample = initial["candidates"][0]
    assert len(sample["samples"]) >= 2
    answer = run(*scan, "--confirm", sample["key"])
    assert answer["guests"] == ["常客01"]
    assert run("show", "img4")["me"] == "maybe"
    assert not run("meetings")["items"]
    pid = run("add", "云团")["id"]
    run("link", "常客01", pid)
    assert len(run("meetings")["items"]) == 1
    run("tag", "img2", "--event", "e", "--people", "me:background")
    run(*scan)
    assert run("show", "img2")["people"][0]["presence"] == "background"
    conn.execute("UPDATE ZDETECTEDFACE SET ZPERSONFORFACE=90 WHERE ZPERSONFORFACE=99 AND ZASSETFORFACE>=3")
    conn.commit()
    assert run(*scan)["me"] == "unknown"
    conn.execute("UPDATE ZDETECTEDFACE SET ZPERSONFORFACE=99 WHERE ZPERSONFORFACE=90")
    conn.commit()
    assert run(*scan)["me"] == "unknown"  # no automatic reactivation
    run(*scan, "--confirm", sample["key"])
    conn.execute("UPDATE ZDETECTEDFACE SET ZPERSONFORFACE=99 WHERE ZPERSONFORFACE=77")
    conn.commit()
    assert run(*scan)["me"] == "confirmed"  # Two reflections do not split the samples.
    conn.execute("UPDATE ZDETECTEDFACE SET ZPERSONFORFACE=NULL WHERE ZPERSONFORFACE=99")
    conn.commit()
    assert run(*scan)["me"] == "unknown"
    conn.execute("UPDATE ZDETECTEDFACE SET ZPERSONFORFACE=99 WHERE ZPERSONFORFACE IS NULL")
    for size, width in ((.2, 2), (.2, 2.5), (.2, -.1), (1.2, .2)):
        conn.execute("UPDATE ZDETECTEDFACE SET ZSIZE=?, ZBODYWIDTH=? WHERE ZASSETFORFACE=4 AND ZPERSONFORFACE=99",
                     (size, width))
        conn.commit()
        with pytest.raises(ValueError, match="人物记录格式错误"):
            gallery._read(path, 0)
    conn.close()


def test_classify_uncertain_and_staged():
    from studio.desk.people.gallery import _classify

    photo = dict(front=False, faces=[(1, .1, 0, None), (2, .2, 0, None), (3, .12, 0, None)])
    info = _classify(photo, {1}, {}, {"posed": True})
    assert (info["me"], info["scene"], info["leads"]) == ("background", "group", 2)
    assert _classify(photo, {1}, {}, {"count": 4})["me"] == "unsure"
    assert _classify(photo, {2}, {}, {"ignore": [0, 2]})["scene"] == "solo"
    assert _classify(photo, {2}, {}, {"ignore": [0, 2], "mirror_self": True})["scene"] == "selfie"
    assert _classify(photo, {4}, {}, {"posed": True})["scene"] == "group"

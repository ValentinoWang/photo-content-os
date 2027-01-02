import io
import json

import pytest

from studio.desk import cli


@pytest.fixture
def desk(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_state", lambda: tmp_path)
    monkeypatch.setattr(cli, "_ensure_studio", lambda _: pytest.fail("offline command started server"))

    def run(*args, code=0, stdin=""):
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        actual = cli.main(["people", *args])
        body = json.loads(capsys.readouterr().out)
        assert actual == code, body
        return body["data"]

    return run


def test_no_plugin_switch_fix_and_event(desk):
    p = desk("add", "云团")["id"]
    desk("link", "常客01", "云团")
    first = desk("relation", "add", "云团", "同学", "--from", "2024-09")["id"]
    desk("event", "e", "--title", "夏日", "--from", "2026-06-01", "--to", "2026-07-01")
    for n, day in enumerate(("06-20", "06-30", "07-01")):
        desk("tag", str(n), "--event", "e", "--date", "2026-" + day, "--people", "me:lead,常客01:lead")
    def label(n):
        return desk("show", str(n))["people"][1]["label"]
    assert [label(i) for i in range(3)] == ["同学"] * 3
    desk("relation", "switch", p, "同事", "--from", "2026-07", "--end", "同学")
    assert [label(i) for i in range(3)] == ["同学", "同学", "同事"]
    desk("relation", "fix", first, "--kind", "队友")
    assert [label(i) for i in range(3)] == ["队友", "队友", "同事"]
    desk("role", p, "教练", "--event", "e")
    assert label(0) == label(2) == "教练"
    assert "云团" in desk("export", "--format", "csv")["content"]
    assert "FN:云团" in desk("export", "--format", "vcf")["content"]
    assert "常客01" not in desk("export")["content"]


def test_eligibility_and_corrections(desk):
    p = desk("add", "云团")["id"]
    desk("event", "e", "--title", "小聚", "--from", "2026-01-01", "--position", "shooting")
    def tag(index, people, *args):
        desk("tag", str(index), "--event", "e", "--people", people, *args)
    def rows():
        return [r for r in map(json.loads, desk("export")["content"].splitlines()) if r["type"] == "meeting"]
    for s in ["background", "maybe", "unknown", "unsure"]:
        tag(s, "me:lead,云团:" + s)
    tag("solo", "云团:lead")
    tag("large", "me:lead,云团:lead,a:lead,b:lead,c:lead")
    assert not desk("meetings")["items"]
    tag(1, "me:lead,云团:lead,a:background,b:background,c:background")
    key = "e:" + p
    assert desk("meetings")["items"][0]["key"] == key
    assert not rows()
    desk("exclude", key)
    desk("confirm", p)
    assert not rows()
    desk("confirm", p, "--event", "e")
    assert rows()[0]["key"] == key
    tag(1, "me:lead", "--ai")
    assert len(desk("show", "1")["people"]) == 5
    tag(1, "me:lead")
    assert rows()  # large group still counts
    tag("large", "me:lead")
    assert not rows()
    tag(1, "me:lead,云团:lead")
    assert rows()[0]["key"] == key
    desk("meet", p, "--date", "2026-03-02", "--event-name", "聚会")
    tag(1, "me:lead")
    assert [r["basis"] for r in rows()] == ["manual"]
    assert "20260302" in desk("export", "--format", "ics")["content"]


def test_preview_duplicate_roundtrip_and_bad_input(desk):
    data = "name\n云团\n云团\n,\n"
    args = ("import", "--stdin", "--format", "csv")
    result = desk(*args, stdin=data)
    assert (result["new"], result["duplicates"], len(result["skipped"])) == (2, 1, 1)
    assert "云团" not in desk("export")["content"]
    desk(*args, "--yes", stdin=data)
    desk("relation", "add", "云团", "朋友", code=2)
    desk("import", "--stdin", "--format", "vcf", "--yes", stdin="BEGIN:VCARD\nFN:飞星\nEND:VCARD")
    desk("relation", "add", "飞星", "学员")
    content = desk("export")["content"]
    assert '"from_me"' in content
    result = desk("import", "--stdin", "--yes", stdin=content)
    assert result["new"] == 0
    assert len(desk("export")["content"].splitlines()) == 5
    desk("relation", "fix", "r_bad", "--kind", "同学", code=2)
    desk("relation", "add", "飞星", "前同事", code=2)
    desk("relation", "add", "飞星", "同事", "--from", "2026-13", code=2)
    desk("validate", "--stdin", stdin=content + '{"type":"future"}\n')

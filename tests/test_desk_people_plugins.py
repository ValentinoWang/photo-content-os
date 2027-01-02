import json
import shutil
import sys
from pathlib import Path

import pytest

from studio.desk import cli
from studio.desk.people import constants

SCRIPT = """
import sys, json, time
from pathlib import Path
mode = Path('mode').read_text()
if mode == 'crash':
    sys.exit(3)
if mode == 'timeout':
    time.sleep(5)
if sys.argv[1] == 'check':
    print(json.dumps(dict(status='ready', why='已连接')))
elif sys.argv[1] == 'people':
    print(json.dumps(dict(type='person', id='leaf:1', name='云团', aliases=[], links={})))
    print(json.dumps({'type':'relation','id':'leaf:2','person':'leaf:1','kind':'friend',
                      'from':None,'to':None,'label':None}))
else:
    rows = [json.loads(line) for line in sys.stdin]
    if '--dry-run' not in sys.argv:
        with open('sent', 'a') as output:
            print(json.dumps(rows), file=output)
    for r in reversed(rows[1:]):
        if mode == 'short' and r['type']=='meeting':
            continue
        key = r.get('id') or r['key']
        result = 'rejected' if mode=='reject' and r['type']=='person' else 'new'
        print(json.dumps(dict(type='receipt', key=key, external_id=r.get('links',{}).get('leaf', 'ex'+key),
                              result=result, why='对方改过' if result=='rejected' else None,
                              withdrawn=r['type']=='withdraw')))
"""


@pytest.fixture
def plugin(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "leaf"
    folder.mkdir()
    (folder / "plugin.json").write_text(json.dumps(dict(name="leaf", version="1", schema="people-events/v1",
                                                        command=[sys.executable, "run.py"])))
    (folder / "run.py").write_text(SCRIPT)
    (folder / "mode").write_text("ok")
    monkeypatch.setattr(cli, "_state", lambda: tmp_path)
    def run(*args, code=0):
        rc = cli.main(["people", *args])
        body = json.loads(capsys.readouterr().out)
        assert rc == code, body
        return body["data"]
    run("plugin", "install", str(folder))
    return run, folder


def test_check_failure_retry_and_switch(plugin):
    run, folder = plugin
    check = ("plugin", "check", "leaf")
    (folder / "mode").write_text("crash")
    assert run(*check) == {"status": "unreadable", "why": "插件异常退出，请检查插件安装和依赖。"}
    assert run("plugin", "check", "other")["status"] == "not_connected"
    (folder / "mode").write_text("ok")
    assert run(*check)["status"] == "ready"
    moved = folder.rename(folder.with_name("moved"))
    assert run(*check) == {"status": "unreadable", "why": "无法启动插件。"}
    moved.rename(folder)
    assert run(*check)["status"] == "ready"


def test_process_failure_retry_withdraw_restore(plugin, monkeypatch):
    run, folder = plugin
    pid = run("add", "小云")["id"]
    run("event", "e", "--from", "2026-01-01", "--title", "云谷之约")
    def tag(i, include):
        run("tag", "private-" + str(i), "--event", "e", "--people", "me:lead,小云:lead" if include else "me:lead")
    for i in range(3):
        tag(i, True)
    send = ("send", "--to", "leaf")
    assert [r["type"] for r in run(*send, "--dry-run")["rows"]] == ["person"]
    assert not (folder / "sent").exists()
    run("confirm", pid)
    for mode in ("crash", "timeout", "short"):
        monkeypatch.setattr(constants, "TIMEOUT", 0.3 if mode == "timeout" else 5)
        (folder / "mode").write_text(mode)
        assert run(*send, code=6)["failed"]
        assert run("show", "private-1")["title"] == "云谷之约"
    (folder / "mode").write_text("ok")
    assert len(run("pending", "--to", "leaf")["items"]) == 1
    result = run(*send)
    assert "private-" not in (folder / "sent").read_text()
    assert result["rows"][-1]["key"] == "e:" + pid
    tag(0, False)
    tag(1, False)
    assert not run(*send)["rows"]
    tag(2, False)
    assert run(*send)["rows"][-1]["type"] == "withdraw"
    tag(0, True)
    assert run(*send)["rows"][-1]["key"] == "e:" + pid
    shutil.rmtree(folder)
    assert run("plugin", "check", "leaf")["status"] == "unreadable"
    assert run("plugin", "check", "other")["status"] == "not_connected"
    assert run("list")["people"][0]["name"] == "小云"


def test_rejected_only_after_change(plugin):
    run, folder = plugin
    pid = run("add", "云团")["id"]
    (folder / "mode").write_text("reject")
    args = ("send", "--to", "leaf")
    assert run(*args)["receipts"][0]["why"] == "对方改过"
    assert not run(*args)["rows"]
    run("rename", pid, "飞星")
    assert run(*args)["rows"][0]["name"] == "飞星"
    assert len((folder / "sent").read_text().splitlines()) == 2


def test_claim_external_conflict_and_unplug(plugin):
    run, folder = plugin
    assert run("plugin", "check", "leaf")["status"] == "ready"
    assert run("plugin", "people", "leaf")["items"][0]["id"] == "leaf:1"
    pid = run("add", "云团")["id"]
    run("relation", "add", pid, "队友")
    args = ("link", "常客01", pid, "--to", "leaf", "--external", "leaf:1")
    assert run(*args)["conflict"]
    assert not run("list")["guests"]
    run(*args, "--choose", "remote")
    relation = next(r for r in run("list")["relations"] if r["kind"] == "friend")
    assert relation["id"].startswith("r_") and relation["links"]["leaf"] == "2"
    run("relation", "fix", relation["id"], "--kind", "教练", code=2)
    run("relation", "switch", pid, "同事", "--from", "2026-08", "--end", relation["id"])
    run("plugin", "remove", "leaf")
    assert run("list")["guests"]["常客01"] == pid


def test_no_provider_dependency():
    root = Path(__file__).parents[1]
    files = list((root / "studio/desk").rglob("*.py")) + list((root / "tests").glob("test_desk_people*.py"))
    assert files
    for path in files:
        source = path.read_text().lower()
        for name in ("cun" + "mu", "寸" + "木"):
            assert name not in source, path


def test_late_wrong_receipt_and_destination_switch(plugin):
    run, folder = plugin
    pid = run("add", "飞星")["id"]
    script = folder / "run.py"
    original = script.read_text()
    script.write_text(original.replace("key=key,", "key='old',"))
    run("send", "--to", "leaf", code=6)
    assert run("pending", "--to", "leaf")["items"][0]["id"] == pid
    script.write_text(original)
    run("send", "--to", "leaf")
    assert not run("pending", "--to", "leaf")["items"]
    assert run("pending", "--to", "second")["items"][0]["id"] == pid
    run("send", "--to", "second", code=6)
    assert not run("pending", "--to", "leaf")["items"]


def test_import_reconfirm_and_revision(plugin):
    run, folder = plugin
    sample = Path(__file__).parents[1] / "studio/desk/people/example.jsonl"
    run("import", str(sample), "--yes")
    send = ("send", "--to", "leaf")
    assert len(run(*send)["receipts"]) == 6
    assert not run(*send)["rows"]
    run("event", "evt_a", "--title", "云谷赛", "--from", "2026-12-05")
    run("tag", "local", "--event", "evt_a", "--people", "me:lead,p_01:lead")
    run("confirm", "p_01")
    rows = list(map(json.loads, run("export")["content"].splitlines()))
    assert rows[-1]["type"] == "meeting" and rows[-1]["revision"] > 0
    assert run(*send)["rows"][-1]["revision"] == rows[-1]["revision"]
    run("tag", "local", "--event", "evt_a", "--people", "me:lead")
    assert run(*send)["rows"][-1]["revision"] > rows[-1]["revision"]


def test_claim_after_rejection_and_refresh(plugin):
    run, folder = plugin
    pid = run("add", "云团")["id"]
    (folder / "mode").write_text("reject")
    send = ("send", "--to", "leaf")
    run(*send)
    (folder / "mode").write_text("ok")
    rid = run("relation", "add", pid, "队友")["id"]
    args = ("link", "常客01", pid, "--to", "leaf", "--external", "leaf:1")
    run(*args, "--choose", "local")
    assert run(*send)["rows"][0]["links"] == {"leaf": "1"}
    script = folder / "run.py"
    script.write_text(script.read_text().replace("leaf:2", "leaf:ex" + rid))
    run(*args, "--choose", "remote")
    run("event", "e", "--from", "2026-12-05", "--title", "练习")
    run("tag", "a", "--event", "e", "--people", "me:lead,云团:lead")
    assert run("show", "a")["people"][1]["label"] == "朋友"
    run("relation", "fix", rid, "--kind", "同事", code=2)


def test_no_phantom_withdraw_or_event_role(plugin):
    run, folder = plugin
    pid = run("add", "云团")["id"]
    run("event", "e", "--from", "2026-12-05", "--title", "练习")
    run("role", pid, "教练", "--event", "e")
    assert [r["type"] for r in run("send", "--to", "leaf")["rows"]] == ["person"]
    run("meet", pid, "--date", "2026-12-05", "--event-name", "练习", "--place", "北纬22.5431° 东经114.0579°", code=2)
    shutil.rmtree(folder)
    run("tag", "a", "--event", "e", "--people", "me:lead,云团:lead")
    run("confirm", pid)
    run("send", "--to", "leaf", code=6)
    run("tag", "a", "--event", "e", "--people", "me:lead")
    assert not run("pending", "--to", "leaf")["items"]

import json
import sqlite3
from pathlib import Path
from unittest.mock import Mock

import pytest

from test_people_inbox import confirm, fake
from test_phone_pack import _make_batch_item, _make_jpeg_with_metadata, _write_synthetic_batch
from intake import phone_pack, phone_port
from studio.desk.people import commands, store
from studio.desk.sessions import DeskError


def batch(root, state, path, name="triage-people"):
    lid = "asset0/L0/001"
    item = _make_batch_item(lid, trip_id="trip-a", suggested_tier="不错")
    folder = _write_synthetic_batch(root, name, items=[item],
        trips=[{"trip_id":"trip-a","kind":"trip","asset_ids":[lid]}],
        previews={"preview_0001.jpg":_make_jpeg_with_metadata(12,(960,720))})
    file = folder/"batch.json"
    file.write_text(json.dumps(dict(json.loads(file.read_text()),judgePromptVersion="r4")))
    kwargs = dict(media_root=root,trip_id="trip-a",people_db=path,people_state=state)
    result = phone_pack.build_pack(name, **kwargs)
    assert result["ok"], result
    return result, kwargs


def test_retry_and_local_preview(tmp_path, monkeypatch, capsys):
    from intake import phone_people
    state = tmp_path/"state"
    state.mkdir()
    path = fake(tmp_path/"db")
    confirm(state, path)
    result, args = batch(tmp_path,state,path)
    raw = result["pack"]
    assert "asset0" not in json.dumps(raw)
    assert phone_port.validate_photo_batch_payload(raw)[1] == result["digest"]
    assert raw["items"][0]["people"]["presence"] == "有你"
    assert len(raw["items"][0]["people"]["faces"]) == 2
    send = Mock(side_effect=[OSError("offline"), {"ok":True}])
    monkeypatch.setattr(phone_people.phone_transfer,"send_pack",send)
    monkeypatch.setattr(phone_people, "_state", lambda:state)
    opts = ["triage-people","--trip","trip-a","--db",str(path),"--media-root",str(tmp_path)]
    assert phone_people.main(["preview",*opts]) == 0
    assert "有你" in capsys.readouterr().out
    send.assert_not_called()
    assert phone_people.main(["send",*opts]) != 0
    assert phone_people.main(["send",*opts]) == 0
    assert [a.args[0]["digest"] for a in send.call_args_list] == [result["digest"]]*2


def test_replay_late_undo_meeting(tmp_path):
    from studio.desk.people import answers
    state = tmp_path/"state"
    state.mkdir()
    path = fake(tmp_path/"db")
    confirm(state, path)
    result, args = batch(tmp_path,state,path)
    item = result["pack"]["items"][0]
    me, guest = item["people"]["faces"]
    mapping = json.loads(Path(result["mappingFile"]).read_text())
    edits = [dict(op="name",face=guest["id"],name="甲",kind="同学"),dict(op="meet",face=guest["id"])]
    def put(did, edits, rev=2):
        answers.receive(state,mapping,did,rev,[dict(itemId=item["itemId"],people=edits)])
    def db():
        return json.loads((state/"people.json").read_text())
    put("a"*32,edits)
    before = db()
    put("a"*32,edits)
    assert db() == before and len(before["confirmed"]) == 1 and not before["plugins"]
    assert len(before["people"]) == 1 and len(before["relations"]) == 1
    put("b"*32,[dict(op="self",face=me["id"],answer="不是我")],3)
    assert "unknown" in db()["faceAnswers"].values()
    put("c"*32,[dict(op="self",face=me["id"],answer="是我")],1)
    assert "unknown" in db()["faceAnswers"].values()
    commands.run(state,["undo","b"*32])
    assert not db().get("faceAnswers")
    put("d"*32,[dict(op="self",face=me["id"],answer="看不清")],4)
    assert not db().get("faceAnswers")
    commands.run(state,["undo","a"*32])
    assert not db()["confirmed"] and not db()["people"] and not db()["relations"]


def test_manual_changes_win(tmp_path):
    from studio.desk.people import answers
    state = tmp_path/"state"
    state.mkdir()
    path = fake(tmp_path/"db")
    confirm(state, path)
    result, args = batch(tmp_path,state,path)
    item = result["pack"]["items"][0]
    guest = item["people"]["faces"][1]
    mapping = json.loads(Path(result["mappingFile"]).read_text())
    commands.run(state, ["add","乙"])
    commands.run(state, ["link","常客01","乙"])
    answers.receive(state,mapping,"a"*32,2,[dict(itemId=item["itemId"],people=[dict(op="name",face=guest["id"],name="甲")])])
    db = json.loads((state/"people.json").read_text())
    assert [p["name"] for p in db["people"].values()] == ["乙"]


def _data(tmp_path, *, confirmed=True):
    state = tmp_path / "state"
    state.mkdir()
    path = fake(tmp_path / "gallery")
    if confirmed:
        confirm(state, path)
    result, args = batch(tmp_path, state, path)
    return state, result, args, json.loads(Path(result["mappingFile"]).read_text())


def _port():
    port = Mock()
    port.whoami.return_value = dict(tenantId="t", userId="u", accountKey="t:u", grantId="g", deviceName="甲")
    return port


def test_pending_send_and_sync_retry(tmp_path, monkeypatch):
    from intake import phone_people, phone_transfer, phone_sync
    state, result, args, mapping = _data(tmp_path, confirmed=False)
    monkeypatch.setattr(phone_people, "_state", lambda: state)
    bid = result["batchId"]
    port = _port()
    port.send_photo_batch.side_effect = [
        phone_transfer.DeskAway("断线", code="timeout"),
        dict(batchId=bid, revision=1, state="sent"),
    ]
    with pytest.raises(phone_transfer.PhoneTransferError) as error:
        phone_transfer.send_pack(result, port=port, media_root=tmp_path)
    assert error.value.code == "send_unsure"
    assert not phone_pack.build_pack("triage-people", trip_id="trip-a", media_root=tmp_path)["ok"]
    commands.run(state, ["add", "乙"])
    rebuilt = phone_pack.build_pack("triage-people", **args)
    sent = phone_transfer.send_pack(rebuilt, port=port, media_root=tmp_path)
    assert sent["resumedFromPending"] and sent["digest"] == result["digest"]
    first, second = port.send_photo_batch.call_args_list
    assert first == second and "peopleSerial" not in json.dumps(first.args[0])
    item = result["pack"]["items"][0]
    edit = dict(op="self", face="f"*32, answer="不是我")
    decision = dict(itemId=item["itemId"], tier="fine", reviewed="viewed", reason=None, toEdit=False, people=[edit])
    port.list_photo_decisions.return_value = [dict(batchId=bid, decisionId="b"*32, revision=2, items=[decision])]
    def sync():
        return phone_sync.sync_once(port=port, media_root=tmp_path)
    assert sync()["code"] == "people_unreadable"
    assert "phoneAnswers" not in json.loads((state / "people.json").read_text())
    edit["face"] = item["people"]["faces"][0]["id"]
    record_decisions = phone_sync.photos_triage.record_decisions
    # Stop at the following stage, before any album or archive work, then retry.
    monkeypatch.setattr(phone_sync.photos_triage, "record_decisions", lambda *a, **k: {"ok": False, "code": "record_failed"})
    assert sync()["code"] == "record_failed"
    before = (state / "people.json").read_bytes()
    assert "unknown" in json.loads(before)["faceAnswers"].values()
    assert [row["is"] for row in json.loads(before)["selfGroups"].values()] == [False]
    assert sync()["code"] == "record_failed" and (state / "people.json").read_bytes() == before
    port.list_photo_decisions.return_value[0].update(decisionId="c"*32, revision=1)
    assert sync()["code"] == "stale_revision"
    assert (state / "people.json").read_bytes() == before
    port.list_photo_decisions.return_value[0].update(decisionId="b"*32, revision=2)
    record = Mock(wraps=record_decisions)
    albums = Mock(return_value={"ok": False, "code": "album_write_failed"})
    monkeypatch.setattr(phone_sync.photos_triage, "record_decisions", record)
    monkeypatch.setattr(phone_sync.photos_triage, "apply_batch", albums)
    monkeypatch.setattr(phone_transfer, "report_result", Mock())
    sync()
    record.assert_called_once()
    albums.assert_called_once()
    assert (state / "people.json").read_bytes() == before


def test_clear_and_undo_recompute(tmp_path):
    from studio.desk.people import answers
    from studio.desk.people.inbox import prepare
    state, result, args, mapping = _data(tmp_path)
    item = result["pack"]["items"][0]
    face = item["people"]["faces"][0]["id"]
    def put(n, answer):
        edits = [dict(op="self", face=face, answer=answer)] if answer else []
        answers.receive(state, mapping, str(n)*32, n, [dict(itemId=item["itemId"], people=edits)])
    def presence():
        db = json.loads((state / "people.json").read_text())
        return prepare(db, args["people_db"], ["asset0"])["items"]["asset0"]["wire"]["presence"]
    put(1, "不是我")
    assert presence() == "不知道"
    put(2, "是我")
    assert presence() == "有你"
    commands.run(state, ["undo", "2"*32])
    assert presence() == "不知道"
    put(3, None)
    assert presence() == "有你"
    commands.run(state, ["undo", "3"*32])
    assert presence() == "不知道"
    commands.run(state, ["undo", "1"*32])
    put(1, "不是我")
    assert presence() == "有你"


def test_relationship_switch_and_manual_priority(tmp_path):
    from studio.desk.people import answers
    state, result, args, mapping = _data(tmp_path)
    def put(n, pack, source, ops):
        item = pack["pack"]["items"][0]
        guest = item["people"]["faces"][1]
        edits = [dict(face=guest["id"], **op) if op["op"] != "position" else op for op in ops]
        answers.receive(state, source, str(n)*32, n, [dict(itemId=item["itemId"], people=edits)])
    def db():
        return json.loads((state / "people.json").read_text())
    put(1, result, mapping, [dict(op="name", name="甲", kind="同学", **{"from":"2000"})])
    new, _ = batch(tmp_path, state, args["people_db"], "triage-second")
    other = json.loads(Path(new["mappingFile"]).read_text())
    guest = new["pack"]["items"][0]["people"]["faces"][1]
    assert guest["role"] == "同学"
    relation = guest["relations"][0]["id"]
    put(2, new, other, [dict(op="switch", relation=relation, kind="朋友", **{"from":"2001-01-01"}),
                        dict(op="position", position="together"), dict(op="once", kind="队友")])
    current = db()
    event = current["events"][result["batchId"]]
    assert event["my_position"] == "together" and len(event["roles"]) == 1
    assert any(r["to"] == "2000-12-31" for r in current["relations"].values())
    commands.run(state, ["undo", "2"*32])
    assert len(db()["relations"]) == 1
    rid = next(iter(db()["relations"]))
    commands.run(state, ["relation", "fix", rid, "--kind", "家人"])
    put(3, new, other, [dict(op="fix", relation=relation, kind="同事")])
    assert db()["relations"][rid]["kind"] == "family"
    commands.run(state, ["undo", "1"*32])
    assert db()["relations"][rid]["kind"] == "family"


def test_new_batch_wins_and_no_private_metadata(tmp_path):
    from studio.desk.people import answers
    state, result, args, mapping = _data(tmp_path, confirmed=False)
    new, _ = batch(tmp_path, state, args["people_db"], "triage-second")
    other = json.loads(Path(new["mappingFile"]).read_text())
    def put(n, result, mapping, answer):
        item = result["pack"]["items"][0]
        edit = dict(op="self", face=item["people"]["faces"][0]["id"], answer=answer)
        answers.receive(state, mapping, str(n)*32, n, [dict(itemId=item["itemId"], people=[edit])])
    put(1, new, other, "不是我")
    put(2, result, mapping, "是我")
    assert list(json.loads((state / "people.json").read_text())["faceAnswers"].values()) == ["unknown"]

    def first_face():
        return _wires(state, args["people_db"], 4)[4]["faces"][0]
    assert "question" not in first_face() and "person" not in first_face()
    assert [row["is"] for row in _read(state)["selfGroups"].values()] == [False]
    commands.run(state, ["undo", "1"*32])
    assert first_face()["person"] == "me"
    commands.run(state, ["undo", "2"*32])
    assert first_face()["question"] == "可能漏认" and not _read(state)["selfGroups"]
    raw = json.dumps(new["pack"], ensure_ascii=False)
    for blocked in ("asset0", "ZPERSON", "faceprint", "latitude", "longitude", "localIdentifier", str(tmp_path), "常客01"):
        assert blocked not in raw
    assert "people" not in new["pack"]["items"][0]["naming"]


def test_one_trip_receive_and_send_by_id(tmp_path, monkeypatch):
    from intake import phone_port, phone_people, phone_transfer, phone_sync
    state, result, args, mapping = _data(tmp_path, confirmed=False)
    monkeypatch.setattr(phone_people, "_state", lambda: state)
    port = _port()
    monkeypatch.setattr(phone_port, "PhonePort", lambda *a, **kw: port)
    port.send_photo_batch.return_value = dict(batchId=result["batchId"], revision=1, state="sent")
    sent = phone_transfer.send_pack("triage-people", trip_id="trip-a", media_root=tmp_path,
                                    people_db=args["people_db"], port=port)
    assert sent["digest"] == result["digest"]
    other = dict(batchId="d"*32, decisionId="e"*32, revision=1, items=[])
    port.list_photo_decisions.return_value = [other]
    opts = ["receive", "triage-people", "--trip", "trip-a", "--media-root", str(tmp_path)]
    assert phone_people.main(opts) == 0
    assert "phoneAnswers" not in json.loads((state / "people.json").read_text())
    item = result["pack"]["items"][0]
    edit = dict(op="self", face=item["people"]["faces"][0]["id"], answer="不是我")
    decision = dict(itemId=item["itemId"], tier="fine", reviewed="viewed", reason=None, toEdit=False, people=[edit])
    port.list_photo_decisions.return_value.append(dict(batchId=result["batchId"], decisionId="a"*32,
                                                       revision=2, items=[decision]))
    record = Mock(return_value={"ok": False, "code": "record_failed"})
    monkeypatch.setattr(phone_sync.photos_triage, "record_decisions", record)
    assert phone_people.main(opts) == 1
    record.assert_called_once()
    assert list(json.loads((state / "people.json").read_text())["phoneAnswers"]) == ["a"*32]


def test_video_and_unchanged_legacy_digest(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    path = fake(tmp_path / "gallery")
    confirm(state, path)
    lids = ["asset0/L0/001", "asset1/L0/001"]
    items = [_make_batch_item(lid, trip_id="trip-a", media_type="video" if i else "image",
                              suggested_tier="冷处理", preview_filename=f"preview_{i+1:04d}.jpg") for i, lid in enumerate(lids)]
    folder = _write_synthetic_batch(tmp_path, "triage-video", items=items,
        trips=[dict(trip_id="trip-a", kind="trip", asset_ids=lids)],
        previews={f"preview_{i+1:04d}.jpg":_make_jpeg_with_metadata(12+i, (960,720)) for i in range(2)})
    file = folder / "batch.json"
    file.write_text(json.dumps(dict(json.loads(file.read_text()), judgePromptVersion="r4")))
    def build(**kwargs):
        return phone_pack.build_pack("triage-video", trip_id="trip-a", media_root=tmp_path, **kwargs)
    base = build()
    assert base["ok"] and build()["digest"] == base["digest"]
    failed = build(people_db=tmp_path / "missing", people_state=state)
    assert failed["code"] == "gallery_unavailable" and not _read(state).get("peopleSerial")
    result = build(people_db=path, people_state=state)
    assert result["ok"], result
    pack = result["pack"]
    assert not result["issues"] and all(item["thumbJpeg"] for item in pack["items"])
    assert [item["kind"] for item in pack["items"]] == ["photo", "video"]
    assert "people" not in pack["items"][1]
    assert pack["items"][0].pop("people")["presence"] == "有你"
    assert pack == base["pack"] and phone_port.validate_photo_batch_payload(pack)[1] == base["digest"]


def test_bad_roster_recovery_and_hand_tag(tmp_path):
    from studio.desk.people import answers
    state, result, args, mapping = _data(tmp_path)
    path = state / "people.json"
    item = result["pack"]["items"][0]
    edit = dict(op="self", face=item["people"]["faces"][0]["id"], answer="是我")
    def put():
        answers.receive(state, mapping, "a"*32, 1, [dict(itemId=item["itemId"], people=[edit])])
    prior = path.read_bytes()
    path.write_bytes(b"broken")
    with pytest.raises(DeskError):
        put()
    assert path.read_bytes() == b"broken"
    path.write_bytes(prior)
    commands.run(state, ["event", "e", "--title", "甲", "--from", "2001-01-01"])
    commands.run(state, ["tag", "asset0", "--event", "e", "--people", "乙:lead"])
    old = json.loads(path.read_text())["photos"]
    put()
    commands.run(state, ["undo", "a"*32])
    assert json.loads(path.read_text())["photos"] == old


def _trip(root, numbers, *, fields=None, setup=None, baseline=None, confirmed=True):
    state = root / "state"
    state.mkdir()
    path = fake(root / "gallery")
    if confirmed:
        confirm(state, path)
    if setup:
        setup(state, path)
    items, previews = [], {}
    for n in numbers:
        filename = f"preview_{n+1:04d}.jpg"
        item = _make_batch_item(f"asset{n}/L0/001", trip_id="trip-a", suggested_tier="冷处理",
                                preview_filename=filename)
        item.update(creationDate="2001-01-01T00:00:00Z")
        item.update((fields or {}).get(n, {}))
        items.append(item)
        previews[filename] = _make_jpeg_with_metadata(n+12, (960, 720))
    folder = _write_synthetic_batch(root, "triage-many", items=items, previews=previews,
        trips=[dict(trip_id="trip-a", kind="trip", asset_ids=[i["localIdentifier"] for i in items])])
    file = folder / "batch.json"
    file.write_text(json.dumps(dict(json.loads(file.read_text()), judgePromptVersion="r4")))
    args = dict(media_root=root, trip_id="trip-a", people_db=path, people_state=state)
    if baseline is not None:
        baseline.update(phone_pack.build_pack("triage-many", media_root=root, trip_id="trip-a"))
    result = phone_pack.build_pack("triage-many", **args)
    assert result["ok"], result
    mapping = json.loads(Path(result["mappingFile"]).read_text())
    return state, result, args, mapping


def _read(state):
    return json.loads((state / "people.json").read_text())


def _reply(item, *edits):
    face = item["people"]["faces"][-1]["id"]
    return dict(itemId=item["itemId"], people=[dict(face=face, **edit) for edit in edits])


def _wires(state, path, *numbers):
    from studio.desk.people import inbox
    rows = inbox.prepare(_read(state), path, [f"asset{n}" for n in numbers])["items"]
    return {n: rows[f"asset{n}"]["wire"] for n in numbers}


@pytest.mark.parametrize("reverse", [False, True])
def test_first_group_exceptions_switch_and_single_correction(tmp_path, reverse):
    from studio.desk.people import answers
    legacy = {}
    state, result, args, mapping = _trip(tmp_path, [4, 16, 17], confirmed=False, baseline=legacy)
    path = args["people_db"]
    large, small, excluded = items = result["pack"]["items"]
    assert all(item["people"]["presence"] == "不知道" for item in items)
    faces = [item["people"]["faces"][0] for item in items]
    assert all(f["question"] == "可能漏认" and "person" not in f for f in faces)
    assert faces[0]["group"] != faces[1]["group"] == faces[2]["group"]
    assert all(len(f["group"]) == 32 for f in faces)
    wire = json.dumps([item["people"] for item in items])
    assert all(secret not in wire for secret in ("asset", "samples", "selfGroups", "ZPERSON", '"91"', '"82"'))
    assert phone_port.validate_photo_batch_payload(result["pack"])[1] == result["digest"]
    clean = [dict(item) for item in items]
    for item in clean:
        item.pop("people")
    assert json.dumps(dict(result["pack"], items=clean)).encode() == json.dumps(legacy["pack"]).encode()
    assert phone_pack.build_pack("triage-many", **args)["digest"] == result["digest"]

    replies = [_reply(small, dict(op="self", answer="是我")), _reply(excluded, dict(op="self", answer="不是我"))]
    if reverse:
        replies.reverse()
    answers.receive(state, mapping, "a"*32, 1, replies)
    before = _read(state)
    assert answers.receive(state, mapping, "a"*32, 1, replies) == {"duplicate": True}
    assert _read(state) == before
    assert [row["is"] for row in before["selfGroups"].values()] == [True]
    rows = _wires(state, path, 4, 16, 17, 18)
    assert [row["presence"] for row in rows.values()] == ["不知道", "有你", "不知道", "有你"]
    assert all("question" not in f for row in rows.values() for f in row["faces"])

    new, _ = batch(tmp_path, state, path, "triage-correction")
    source = json.loads(Path(new["mappingFile"]).read_text())
    item = new["pack"]["items"][0]
    face = item["people"]["faces"][0]
    assert "samples" not in source["people"]["rows"]["asset0/L0/001"]["refs"][face["id"]]
    edit = dict(op="self", face=face["id"], answer="是我")
    answers.receive(state, source, "b"*32, 1, [dict(itemId=item["itemId"], people=[edit])])
    rows = _wires(state, path, 0, 4)
    assert rows[0]["faces"][0]["person"] == "me" and rows[4]["presence"] == "不知道"
    assert _read(state)["selfGroups"] == before["selfGroups"]
    commands.run(state, ["undo", "b"*32])
    assert _wires(state, path, 0)[0]["faces"][0].get("person") != "me"

    answers.receive(state, mapping, "c"*32, 2, [_reply(large, dict(op="self", answer="是我"))])
    rows = _wires(state, path, 4, 16, 18)
    assert [r["presence"] for r in rows.values()] == ["有你", "不知道", "不知道"]
    commands.run(state, ["undo", "c"*32])
    assert _wires(state, path, 18)[18]["presence"] == "有你"
    commands.run(state, ["undo", "a"*32])
    assert all(r["faces"][0]["question"] == "可能漏认" for r in _wires(state, path, 4, 16).values())


def test_old_roster_candidate_priority_refill_and_cli(tmp_path):
    from studio.desk.people import answers, roster

    def setup(state, path):
        with sqlite3.connect(path) as sql:
            sql.execute("INSERT INTO ZDETECTEDFACE VALUES(200,4,91,.7,.5,.2,.2,1)")
            sql.execute("UPDATE ZDETECTEDFACE SET ZPERSONFORFACE=55 WHERE Z_PK IN (29,30)")
            sql.execute("UPDATE ZDETECTEDFACE SET ZPERSONFORFACE=66 WHERE Z_PK=32")
            sql.executemany("INSERT INTO ZEXTENDEDATTRIBUTES VALUES (?, 'front')", [(29,), (30,), (32,)])
        old = roster.empty()
        del old["selfGroups"]
        old["gallery"] = dict(active=True, samples=[[["asset0", .3, .5, .2]]])
        (state / "people.json").write_text(json.dumps(old))

    numbers = [4, 16, 29, 30, 32]
    state, result, args, mapping = _trip(tmp_path, numbers, setup=setup, confirmed=False)
    path = args["people_db"]
    items = result["pack"]["items"]
    assert all(i["people"]["presence"] == "不知道" for i in items)
    assert _read(state)["gallery"]["samples"] == [[["asset0", .3, .5, .2]]]
    assert [sum("question" in f for f in i["people"]["faces"]) for i in items] == [1, 0, 1, 1, 1]
    assert items[2]["people"]["faces"][0]["group"] == items[3]["people"]["faces"][0]["group"]
    replies = [_reply(items[2], dict(op="self", answer="不是我")),
               _reply(items[4], dict(op="self", answer="看不清"))]
    answers.receive(state, mapping, "d"*32, 1, replies)
    assert [row["is"] for row in _read(state)["selfGroups"].values()] == [False]
    rows = _wires(state, path, *numbers)
    assert [n for n, row in rows.items() if "question" in row["faces"][0]] == [4, 16]
    commands.run(state, ["undo", "d"*32])
    assert _wires(state, path, 30)[30]["faces"][0]["question"] == "可能漏认"
    confirm(state, path)
    face = items[0]["people"]["faces"][0]["id"]
    late = [dict(itemId=items[0]["itemId"], people=[dict(op="self", face=face, answer="不是我")]),
            _reply(items[1], dict(op="name", name="甲", kind="同学"))]
    answers.receive(state, mapping, "f"*32, 2, late)
    rows = _wires(state, path, 4, 16)
    assert rows[16]["faces"][0]["name"] == "甲" and rows[16]["faces"][0]["role"] == "同学"
    assert [f["person"] for f in rows[4]["faces"]] == ["me", "me"]
    assert "question" not in rows[16]["faces"][0]
    scan = ["scan", "--db", str(path)]
    assert commands.run(state, scan + ["--skip"])[1]["data"]["me"] == "unknown"
    answers.receive(state, mapping, "e"*32, 3, [_reply(items[2], dict(op="self", answer="是我"))])
    assert _wires(state, path, 30)[30]["faces"][0]["question"] == "可能漏认"
    assert not _read(state)["selfGroups"]


def test_phone_sample_split_reconfirm_and_skip(tmp_path):
    from studio.desk.people import answers

    def setup(state, path):
        with sqlite3.connect(path) as sql:
            sql.execute("UPDATE ZASSET SET ZDATECREATED=370*86400 WHERE Z_PK=15")

    state, result, args, mapping = _trip(tmp_path, [4], setup=setup, confirmed=False)
    path = args["people_db"]
    reply = _reply(result["pack"]["items"][0], dict(op="self", answer="是我"))
    answers.receive(state, mapping, "a"*32, 1, [reply])
    scan = ["scan", "--db", str(path)]
    assert commands.run(state, scan)[1]["data"]["me"] == "confirmed"
    assert _wires(state, path, 5)[5]["presence"] == "有你"
    with sqlite3.connect(path) as sql:
        sql.execute("UPDATE ZDETECTEDFACE SET ZPERSONFORFACE=82 WHERE Z_PK=15")
    rows = _wires(state, path, 4, 16)
    assert all(row["presence"] == "不知道" and row["faces"][0]["question"] == "可能漏认"
               for row in rows.values())
    again, _ = batch(tmp_path, state, path, "triage-reconfirm")
    source = json.loads(Path(again["mappingFile"]).read_text())
    choice = _reply(again["pack"]["items"][0], dict(op="self", answer="是我"))
    answers.receive(state, source, "b"*32, 1, [choice])
    assert [r["presence"] for r in _wires(state, path, 4, 16).values()] == ["不知道", "有你"]
    assert commands.run(state, scan + ["--skip"])[1]["data"]["me"] == "unknown"
    commands.run(state, ["undo", "b"*32])
    assert _wires(state, path, 4)[4]["faces"][0]["question"] == "可能漏认"


def test_undo_item(tmp_path):
    from studio.desk.people import answers
    state, result, _, mapping = _trip(tmp_path, [4, 5])
    a, b = result["pack"]["items"]
    replies = [_reply(a, dict(op="self", answer="不是我")), _reply(b, dict(op="self", answer="看不清"))]
    answers.receive(state, mapping, "a"*32, 1, replies)
    before = _read(state)
    assert before["unclear"] and before["faceAnswers"]
    with pytest.raises(DeskError):
        commands.run(state, ["undo", "a"*32, "f"*32])
    assert _read(state) == before
    for _ in range(2):
        commands.run(state, ["undo", "a"*32, a["itemId"]])
        assert answers.receive(state, mapping, "a"*32, 1, replies) == {"duplicate": True}
        assert not _read(state)["faceAnswers"] and _read(state)["unclear"] == before["unclear"]
    answers.receive(state, mapping, "b"*32, 2, [dict(itemId=b["itemId"], people=[])])
    assert not _read(state)["unclear"]
    commands.run(state, ["undo", "b"*32, b["itemId"]])
    assert _read(state)["unclear"] == before["unclear"]
    commands.run(state, ["undo", "a"*32])
    assert not _read(state)["unclear"] and not _read(state)["photos"]


def test_local_role(tmp_path):
    from studio.desk.people import answers, roster
    state, result, _, mapping = _trip(tmp_path, [0, 29])
    a, b = result["pack"]["items"]
    replies = [_reply(item, dict(op="name", name=name), dict(op="once", kind="同学"))
               for item, name in [(a, "甲"), (b, "乙")]]
    answers.receive(state, mapping, "a"*32, 1, replies)
    eid = _read(state)["photos"]["asset0"]["event"]
    commands.run(state, ["role", "甲", "队友", "--event", eid])
    def roles():
        db = _read(state)
        return {db["people"][r["person"]]["name"]: roster.label(db["relations"][r["relation"]])
                for r in db["events"][eid]["roles"]}
    late = [_reply(item, dict(op="once", kind="朋友")) for item in (a, b)]
    answers.receive(state, mapping, "b"*32, 2, late)
    assert roles() == {"甲": "队友", "乙": "朋友"}
    assert len(_read(state)["relations"]) == 2
    commands.run(state, ["undo", "b"*32])
    assert roles() == {"甲": "队友", "乙": "同学"}
    commands.run(state, ["undo", "a"*32])
    assert roles() == {"甲": "队友"} and len(_read(state)["relations"]) == 1


@pytest.mark.parametrize("n, existing", [(0, False), (29, False), (29, True)])
def test_rename_replay(tmp_path, n, existing):
    from studio.desk.people import answers
    state, result, args, mapping = _trip(tmp_path, [n])
    if existing:
        commands.run(state, ["add", "甲"])
    item = result["pack"]["items"][0]
    reply = _reply(item, dict(op="name", name="甲", kind="同学"))
    answers.receive(state, mapping, "a"*32, 1, [reply])
    commands.run(state, ["rename", "甲", "乙"])
    before = _read(state)
    new, _ = batch(tmp_path, state, args["people_db"], "triage-later")
    source = json.loads(Path(new["mappingFile"]).read_text())
    other = new["pack"]["items"][0]
    answers.receive(state, source, "b"*32, 1, [dict(itemId=other["itemId"], people=[dict(op="position", position="lead")])])
    after = _read(state)
    for key in ("people", "relations", "faceAnswers", "guests"):
        assert after[key] == before[key]
    assert after["photos"][f"asset{n}"]["people"] == before["photos"][f"asset{n}"]["people"]
    commands.run(state, ["undo", "a"*32])
    assert _read(state)["people"] == before["people"] and not _read(state)["relations"]


@pytest.mark.parametrize("cmd", [["meet", "甲", "--event-name", "乙", "--date", "2001-01-02"],
                                  ["relation", "add", "甲", "朋友"], ["link", "常客02", "甲"]])
def test_undo_reference(tmp_path, cmd):
    from studio.desk.people import answers
    state, result, _, mapping = _data(tmp_path)
    item = result["pack"]["items"][0]
    reply = _reply(item, dict(op="name", name="甲", kind="同学"))
    answers.receive(state, mapping, "a"*32, 1, [reply])
    commands.run(state, cmd)
    before = _read(state)
    commands.run(state, ["undo", "a"*32])
    db = _read(state)
    assert db["people"] == before["people"] and db["manual"] == before["manual"]
    assert len(db["relations"]) == int(cmd[0] == "relation")
    assert len(db["guests"]) == int(cmd[0] == "link") and not db["photos"]


def test_event_keys(tmp_path):
    from studio.desk.people import answers
    def setup(state, path):
        commands.run(state, ["event", "evt_private_01", "--title", "丙", "--from", "2001-01-01"])
        commands.run(state, ["tag", "asset0", "--event", "evt_private_01", "--people", "me:lead", "--ai"])
    fields = {0: dict(info=dict(event="活动甲")), 1: dict(info=dict(event="活动甲")),
              2: dict(info=dict(event="活动甲"), creationDate="2001-01-02T00:00:00Z"),
              3: dict(info=dict(event="活动乙")), 4: dict(place="甲地"), 5: dict(place="乙地"),
              6: dict(place="甲地"), 7: dict(creationDate=None), 8: dict(creationDate=None)}
    state, result, args, mapping = _trip(tmp_path, range(9), fields=fields, setup=setup)
    rows = mapping["people"]["rows"]
    ids = [rows[f"asset{i}/L0/001"]["event"] for i in range(9)]
    assert ids[0] == "evt_private_01" and ids[1] == ids[2] and ids[4] == ids[6] and ids[7] == ids[8]
    assert len(set(ids)) == 6
    assert all(eid not in json.dumps(result["pack"]) for eid in ids)
    again = phone_pack.build_pack("triage-many", **args)
    assert again["digest"] == result["digest"]
    assert json.loads(Path(again["mappingFile"]).read_text())["people"]["rows"] == rows
    items = result["pack"]["items"]
    replies = [_reply(i, dict(op="name", name="甲"), dict(op="meet")) for i in items[:3]]
    answers.receive(state, mapping, "a"*32, 1, replies)
    assert len(_read(state)["confirmed"]) == 2


def test_defect_and_rescue(tmp_path, monkeypatch):
    from studio.desk.people import inbox, ranking

    def setup(state, path):
        with sqlite3.connect(path) as sql:
            sql.execute("UPDATE ZDETECTEDFACE SET ZEYESSTATE=0 WHERE ZASSETFORFACE IN (5, 7)")
        def certify(db):
            inbox.prepare(db, path, ["asset4"])
            ids = [str(n) for n in range(300)]
            db["events"]["checked"] = dict(id="checked", title="甲", roles=[], topic="")
            db["photos"].update({i: dict(event="checked", date="2001-01-01", me="lead",
                                         people=[dict(person="me", presence="lead")]) for i in ids})
            ranking.certify(db, ids, errors=0)
        store.update(state, certify)

    fields = {4: dict(suggestedTier="删除", flaw="跑焦", info=dict(event="活动甲")),
              5: dict(info=dict(event="活动乙")),
              6: dict(suggestedTier="删除", reasonCode="duplicate", keepAssetId="asset5/L0/001",
                      flaw="跑焦", info=dict(event="活动乙")),
              7: dict(info=dict(event="活动丙")), 8: dict(info=dict(event="活动丙"), suggestedTier="删除"),
              9: dict(info=dict(event="活动丙")), 10: dict(info=dict(event="活动丙")),
              11: dict(info=dict(event="活动丙"))}
    sharpness = iter([100, 50, 100, 100, 100, 1, 3, 3])
    monkeypatch.setattr(phone_pack.footage_probe, "_probe_image_file",
                        lambda path: dict(probeStatus="ok", sharpness=next(sharpness)))
    state, result, _, mapping = _trip(tmp_path, range(4, 12), fields=fields, setup=setup)
    assert ranking.passed(_read(state))
    projection = mapping["people"]
    assert list(projection["tiers"][f"asset{n}/L0/001"] for n in range(4, 12)) == [
        "cut", "fine", "cut", "cold", "cut", "cold", "fine", "cold"]
    assert projection["duplicates"] == {"asset6/L0/001": "asset5/L0/001"}
    assert [item["tier"] for item in result["pack"]["items"]] == [
        "cut", "fine", "cut", "cold", "cut", "cold", "fine", "cold"]


def test_trip_assign_replay(tmp_path):
    from studio.desk.people import answers
    state, result, _, mapping = _trip(tmp_path, [0, 29])
    donor, target = result["pack"]["items"]
    token = donor["people"]["faces"][-1]["person"]
    assign = dict(op="assign", person=token)

    def put(n, *edits):
        return answers.receive(state, mapping, str(n)*32, n, [_reply(target, *edits)])

    before = _read(state)
    with pytest.raises(DeskError):
        put(1, dict(assign, person="f"*32))
    assert _read(state) == before
    edits = (assign, dict(op="name", name="甲", kind="朋友"))
    put(1, *edits)
    db = _read(state)
    pid = db["guests"]["常客01"]
    assert db["people"][pid]["name"] == "甲"
    assert list(db["faceAnswers"].values()) == ["常客01"]
    assert [r["person"] for r in db["relations"].values()] == [pid]
    assert put(1, *edits) == {"duplicate": True}
    assert _read(state) == db
    put(3, dict(assign, person="unknown"), dict(op="name", name="乙", kind="同学"))
    changed = _read(state)
    other = changed["photos"]["asset29"]["people"][0]["person"]
    assert other != pid and changed["people"][other]["name"] == "乙"
    assert {r["person"] for r in changed["relations"].values()} == {pid, other}
    assert put(2, assign) == {"stale": True}
    assert _read(state) == changed
    commands.run(state, ["undo", "3"*32, target["itemId"]])
    restored = _read(state)
    for key in ("people", "guests", "relations", "photos", "faceAnswers"):
        assert restored[key] == db[key]


def test_unexamined_pack_bytes(tmp_path):
    fields = {0: dict(suggestedTier="不错"), 4: dict(suggestedTier="删除"), 16: {}}
    legacy = {}
    state, result, _, _ = _trip(tmp_path, [0, 4, 16], fields=fields, baseline=legacy)
    assert not _read(state).get("exam")
    assert legacy["ok"]
    pack = result["pack"]
    people = [item.pop("people") for item in pack["items"]]
    assert json.dumps(pack).encode() == json.dumps(legacy["pack"]).encode()
    assert phone_port.validate_photo_batch_payload(pack)[1] == legacy["digest"]
    assert people[0]["faces"][-1]["since"] == "2001-01"


def test_trip_assign_sync_retry(tmp_path, monkeypatch):
    from intake import phone_people, phone_sync, phone_transfer

    def setup(state, path):
        commands.run(state, ["add", "甲"])
        commands.run(state, ["link", "常客01", "甲"])

    state, result, args, _ = _trip(tmp_path, [0, 29], setup=setup)
    monkeypatch.setenv("PHOTOS_DB", str(args["people_db"]))
    monkeypatch.setattr("studio.desk.people.albums._call", Mock(side_effect=OSError("offline")))
    monkeypatch.setattr(phone_people, "_state", lambda: state)
    port = _port()
    bid = result["batchId"]
    port.send_photo_batch.return_value = dict(batchId=bid, revision=1, state="sent")
    phone_transfer.send_pack(result, port=port, media_root=tmp_path)
    donor, target = result["pack"]["items"]
    token = donor["people"]["faces"][-1]["person"]
    reply = _reply(target, dict(op="assign", person=token), dict(op="switch", kind="朋友"))
    base = dict(tier="fine", reviewed="viewed", reason=None, toEdit=False)
    decisions = [dict(base, itemId=donor["itemId"]), dict(base, **reply)]
    port.list_photo_decisions.return_value = [dict(batchId=bid, decisionId="a"*32, revision=2, items=decisions)]
    monkeypatch.setattr(phone_sync.photos_triage, "record_decisions",
                        lambda *a, **k: {"ok": False, "code": "record_failed"})
    assert phone_sync.sync_once(port=port, media_root=tmp_path)["code"] == "record_failed"
    db = _read(state)
    assert [r["person"] for r in db["relations"].values()] == [db["guests"]["常客01"]]
    assert phone_sync.sync_once(port=port, media_root=tmp_path)["code"] == "record_failed"
    assert _read(state) == db


def test_trip_assign_after_local_rename(tmp_path):
    from studio.desk.people import answers, inbox, roster

    def setup(state, path):
        def identify(db):
            pid = roster.add(db, "甲")["id"]
            row = inbox.prepare(db, path, ["asset29"])["items"]["asset29"]
            db["faceAnswers"] = {next(iter(row["refs"].values()))["key"]: pid}
        store.update(state, identify)

    state, result, _, mapping = _trip(tmp_path, [0, 29], setup=setup)
    target, donor = result["pack"]["items"]
    token = donor["people"]["faces"][0]["person"]
    commands.run(state, ["rename", "甲", "乙"])
    before = _read(state)
    pid = next(iter(before["people"]))
    reply = _reply(target, dict(op="assign", person=token), dict(op="name", name="甲"),
                   dict(op="switch", kind="朋友"))
    answers.receive(state, mapping, "a"*32, 1, [reply])
    db = _read(state)
    assert db["people"] == before["people"]
    assert db["photos"]["asset0"]["people"][1]["person"] == pid
    assert [r["person"] for r in db["relations"].values()] == [pid]
    commands.run(state, ["undo", "a"*32])
    restored = _read(state)
    for key in ("people", "faceAnswers", "relations"):
        assert restored[key] == before[key]


def test_people_album_retry_without_new_phone_decisions(tmp_path, monkeypatch):
    from test_desk_people_albums import Library
    from intake import phone_people, phone_sync, phone_transfer

    state, result, args, _ = _trip(tmp_path, [4])
    library = Library(state, monkeypatch)
    library.denied = True
    monkeypatch.setenv("PHOTOS_DB", str(args["people_db"]))
    monkeypatch.setattr(phone_people, "_state", lambda: state)
    port = _port()
    bid, did = result["batchId"], "a"*32
    port.send_photo_batch.return_value = dict(batchId=bid, revision=1, state="sent")
    phone_transfer.send_pack(result, port=port, media_root=tmp_path)
    item = result["pack"]["items"][0]
    decision = dict(_reply(item, dict(op="self", answer="不是我")),
                    tier="fine", reviewed="viewed", reason=None, toEdit=False)
    port.list_photo_decisions.return_value = [dict(batchId=bid, decisionId=did, revision=2, items=[decision])]
    later = Mock(return_value={"ok": False, "code": "record_failed"})
    monkeypatch.setattr(phone_sync.photos_triage, "record_decisions", later)
    root = phone_sync._sync_state_root(tmp_path)

    def receipt():
        return phone_sync._read_decision_receipt(root, bid, did)["peopleAlbums"]

    assert phone_sync.sync_once(port=port, media_root=tmp_path)["code"] == "record_failed"
    later.assert_called_once()
    saved = _read(state)
    assert did in saved["phoneAnswers"] and "unknown" in saved["faceAnswers"].values()
    assert not library.writes and "权限" in receipt()["why"]
    port.list_photo_decisions.return_value = []
    library.denied = False
    assert phone_sync.sync_once(port=port, media_root=tmp_path)["ok"]
    assert receipt()["ok"] and _read(state) == saved
    assert "asset4/L0/001" not in library.row("我")["assets"]
    assert "asset3/L0/001" in library.row("我")["assets"]
    calls = library.calls
    assert phone_sync.sync_once(port=port, media_root=tmp_path)["ok"]
    assert library.calls == calls
    later.assert_called_once()

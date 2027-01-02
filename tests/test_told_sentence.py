"""F27 tests for told_sentence: read-only parsing, guarded apply, undo, bindings, and CLI."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.atomic_write import write_bytes_atomic, write_json_atomic
from scripts.intake import told_sentence as ts
from scripts.media import file_sha256, stable_json_hash
from scripts.media_ops import rename_media_file as naming
from studio.desk.registry import Registry
from studio.desk.sessions import DeskError, issue_session
from studio.inbox_manifest import _cache
from studio.routes import footage


def _snapshot_tree(root: Path) -> dict[str, tuple[bytes, int]]:
    if not root.exists():
        return {}
    snap: dict[str, tuple[bytes, int]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            snap[p.relative_to(root).as_posix()] = (p.read_bytes(), p.stat().st_mtime_ns)
    return snap


def _ask_target() -> dict:
    fields = {
        str(i): {"key": str(i), "no": i, "name": f"第 {i} 题", "kind": "place" if i in (5, 9) else "what", "value": f"原值{i}"}
        for i in range(1, 11)
    }
    fields["8"].update({"name": "微信截图", "kind": "date", "refType": "wechat", "value": ""})
    fields["9"].update({"name": "第 9 题", "kind": "place", "value": "原第9题"})
    fields["10"].update({"name": "旧视频", "kind": "date", "refType": "old_video", "value": ""})
    fields["d9"] = {
        "key": "d9",
        "name": "5 月 9 日",
        "kind": "day",
        "month": 5,
        "day": 9,
        "date": "2026-05-09",
        "value": "原5月9日",
    }
    fields["s1"] = {
        "key": "s1",
        "name": "截图日期",
        "kind": "date",
        "refType": "screenshot",
        "value": "",
    }
    return {
        "targetRef": "ask-batch-1",
        "scope": "ask",
        "month": 5,
        "revision": 3,
        "fields": fields,
        "by": {k: "ai" for k in fields},
        "options": {"places": ["隧道口", "老城区", "跨海桥"]},
    }


def _put_target() -> dict:
    return {
        "targetRef": "put-all",
        "scope": "put",
        "revision": 1,
        "batches": [
            {
                "id": "b1",
                "label": "湖边",
                "aliases": ["湖边", "14日", "5月14日"],
                "month": 5,
                "day": 14,
                "to": "",
                "place": "",
                "memo": "",
                "options": ["湖边骑行", "夜骑", "只入库，不放进作品"],
            },
            {
                "id": "b2",
                "label": "山路",
                "aliases": ["山路", "15日", "5月15日"],
                "month": 5,
                "day": 15,
                "to": "",
                "place": "",
                "memo": "",
                "options": ["进山短片", "只入库，不放进作品"],
            },
        ],
        "options": {"projects": ["湖边骑行", "夜骑", "进山短片", "只入库，不放进作品"]},
        "fields": {},
        "by": {},
    }


def _one_target() -> dict:
    return {
        "targetRef": "clip-001",
        "scope": "one",
        "revision": 2,
        "fields": {
            "what": {"key": "what", "name": "画面", "kind": "what", "value": "旧画面"},
            "place": {"key": "place", "name": "地点", "kind": "place", "value": "旧地点"},
            "scene": {"key": "scene", "name": "场景", "kind": "scene", "value": "01 开场", "options": ["01 开场", "02 进山", "03 湖边"]},
            "tags": {"key": "tags", "name": "标签", "kind": "tags", "value": ["空镜", "模糊"]},
            "memo": {"key": "memo", "name": "备注", "kind": "memo", "value": ""},
        },
        "options": {"scenes": ["01 开场", "02 进山", "03 湖边"], "tags": ["空镜", "模糊", "逆光", "剪影"]},
        "by": {"what": "ai", "place": "ai", "scene": "ai", "tags": "ai"},
    }


def _tags_target() -> dict:
    return {
        "targetRef": "lib-tags",
        "scope": "tags",
        "revision": 5,
        "fields": {
            "tags": {"key": "tags", "name": "标签", "kind": "tags", "value": ["日落", "模糊"]},
        },
        "options": {"tags": ["日落", "模糊", "逆光", "人物", "空镜"]},
        "by": {"tags": "ai"},
    }


def test_ask_sentence_table_cn_nums_refs_rest_and_hard_date_distinction(tmp_path):
    state = tmp_path / "told"
    ts.save_target("ask-batch-1", _ask_target(), state_dir=state)
    before = _snapshot_tree(state)

    calls = []
    def fake_model(**kwargs):
        calls.append(kwargs)
        return "{}"

    # 1. Complex ask sentence: Arabic + Chinese numerals + ref + rest + out-of-range
    res = ts.hear_sentence(
        "ask",
        "ask-batch-1",
        "1 是隧道口，五在老城区，八是 16 日拍的，99 是海边，其余都对",
        state_dir=state,
        text_model=fake_model,
    )
    assert res["modelCalls"] == 0 and not calls
    by_key = {f["key"]: f for f in res["fields"]}
    assert by_key["1"]["to"] == "隧道口"
    assert by_key["5"]["to"] == "老城区"
    assert by_key["8"]["to"] == "5 月 16 日"
    assert by_key["rest"]["to"] == "按虚线那个来"
    assert by_key["rest"]["fixed"] is True
    assert "没有第 99 个" in res["unheard"]
    assert res["revision"] == 3
    assert _snapshot_tree(state) == before  # zero disk writes

    # 2. Hard distinction: "9 在..." MUST hit question 9; "9 日在..." / "5 月 9 号在..." MUST hit d9
    r_num = ts.hear_sentence("ask", "ask-batch-1", "9 在老城区", state_dir=state, text_model=fake_model)
    assert {f["key"]: f["to"] for f in r_num["fields"]} == {"9": "老城区"}
    assert "d9" not in {f["key"] for f in r_num["fields"]}

    r_day = ts.hear_sentence("ask", "ask-batch-1", "9 日在跨海桥", state_dir=state, text_model=fake_model)
    assert {f["key"]: f["to"] for f in r_day["fields"]} == {"d9": "跨海桥"}
    assert "9" not in {f["key"] for f in r_day["fields"]}

    r_full_day = ts.hear_sentence("ask", "ask-batch-1", "5 月 9 号在隧道口", state_dir=state, text_model=fake_model)
    assert {f["key"]: f["to"] for f in r_full_day["fields"]} == {"d9": "隧道口"}
    assert "9" not in {f["key"] for f in r_full_day["fields"]}

    # 3. Missing date card goes to unheard instead of falling through to question number
    r_miss_day = ts.hear_sentence("ask", "ask-batch-1", "28 日在海边", state_dir=state, text_model=fake_model)
    assert r_miss_day["fields"] == []
    assert r_miss_day["unheard"] == ["没有 5 月 28 日要说的"]

    # 4. Wechat / screenshot / old_video refs
    r_refs = ts.hear_sentence(
        "ask",
        "ask-batch-1",
        "微信是 16 号，截图的是 17 日，旧视频是 5 月 15 号",
        state_dir=state,
        text_model=fake_model,
    )
    ref_map = {f["key"]: f["to"] for f in r_refs["fields"]}
    assert ref_map == {"8": "5 月 16 日", "s1": "5 月 17 日", "10": "5 月 15 日"}

    # 5. Legacy scope aliases days/dates normalize to ask
    for old_scope in ("days", "dates"):
        legacy = ts.hear_sentence(old_scope, "ask-batch-1", "一在隧道口", state_dir=state, text_model=fake_model)
        assert legacy["scope"] == "ask"
        assert {f["key"]: f["to"] for f in legacy["fields"]} == {"1": "隧道口"}

    # 6. Conflict: later clause wins
    r_conflict = ts.hear_sentence(
        "ask", "ask-batch-1", "1 是隧道口，1 是跨海桥，五在老城区，五在湖边", state_dir=state, text_model=fake_model
    )
    cmap = {f["key"]: f["to"] for f in r_conflict["fields"]}
    assert cmap == {"1": "跨海桥", "5": "湖边"}
    assert len(r_conflict["conflicts"]) == 2
    assert r_conflict["modelCalls"] == 0
    assert _snapshot_tree(state) == before


def test_put_batch_routing_carryover_and_missing_batch_rejection(tmp_path):
    state = tmp_path / "told"
    ts.save_target("put-all", _put_target(), state_dir=state)

    # Carry-over: second clause inherits 湖边那批
    res = ts.hear_sentence(
        "put",
        "put-all",
        "湖边那批放进骑行，地点在东湖，15 日只入库，在山顶拍的",
        state_dir=state,
    )
    assert res["modelCalls"] == 0
    fmap = {f["key"]: f["to"] for f in res["fields"]}
    assert fmap == {
        "b1:to": "湖边骑行",
        "b1:place": "东湖",
        "b2:to": "只入库，不放进作品",
        "b2:place": "山顶",
    }
    assert res["unheard"] == []

    # Missing batch -> unheard with exact message, zero fields modified
    miss = ts.hear_sentence("put", "put-all", "放进骑行", state_dir=state)
    assert miss["fields"] == []
    assert miss["unheard"] == ["「放进骑行」没说是哪一批"]

    # Identified batch + unrecognized action -> stored as memo (not lost)
    memo_res = ts.hear_sentence("put", "put-all", "湖边那批明天再挑", state_dir=state)
    assert {f["key"]: f["to"] for f in memo_res["fields"]} == {"b1:memo": "明天再挑"}
    assert memo_res["memo"] == "明天再挑"


def test_one_and_tags_scopes_and_unknown_terms(tmp_path):
    state = tmp_path / "told"
    ts.save_target("clip-001", _one_target(), state_dir=state)
    ts.save_target("lib-tags", _tags_target(), state_dir=state)

    one = ts.hear_sentence(
        "one",
        "clip-001",
        "放进湖边，在东湖拍的晚霞，加上逆光、剪影，去掉模糊，光线不错",
        state_dir=state,
    )
    assert one["modelCalls"] == 0
    omap = {f["key"]: f["to"] for f in one["fields"]}
    assert omap["scene"] == "03 湖边"
    assert omap["place"] == "东湖"
    assert omap["what"] == "晚霞"
    assert omap["tags"] == ["空镜", "逆光", "剪影"]
    assert omap["memo"] == "光线不错"

    # Legacy alias "item" -> "one"
    legacy_one = ts.hear_sentence("item", "clip-001", "改成桥边日落", state_dir=state)
    assert legacy_one["scope"] == "one"
    assert {f["key"]: f["to"] for f in legacy_one["fields"]} == {"what": "桥边日落"}

    # Tags add/remove + conflict later wins + unknown phrase in unheard
    tags = ts.hear_sentence(
        "tags",
        "lib-tags",
        "加上逆光，去掉逆光，加上人物，去掉模糊，老地方",
        state_dir=state,
    )
    assert tags["modelCalls"] == 0
    assert {f["key"]: f["to"] for f in tags["fields"]} == {"tags": ["日落", "人物"]}
    assert tags["unheard"] == ["「老地方」没听懂"]

    # Known bare tag name accepted without verb
    known = ts.hear_sentence("tags", "lib-tags", "空镜", state_dir=state)
    assert {f["key"]: f["to"] for f in known["fields"]} == {"tags": ["日落", "模糊", "空镜"]}


def test_model_fallback_and_offline_resilience_be11(tmp_path):
    state = tmp_path / "told"
    ts.save_target("ask-batch-1", _ask_target(), state_dir=state)

    captured = []
    def fake_ok_model(prompt, scope, text):
        captured.append((prompt, scope, text))
        # Ensure prompt never leaks absolute paths or image payloads
        assert str(tmp_path) not in prompt
        assert "data:image" not in prompt
        return json.dumps({
            "fields": [
                {"key": "2", "to": "桥头"},
                {"key": "1", "to": "会被后说覆盖"},
                {"key": "nonexistent_key", "to": "忽略"},
            ],
            "unheard": [],
        }, ensure_ascii=False)

    # Default allow_model=False: do NOT call model even when leftover exists & model is configured
    res_wait = ts.hear_sentence(
        "ask",
        "ask-batch-1",
        "1 是隧道口，老地方那个随便",
        state_dir=state,
        text_model=fake_ok_model,
    )
    assert res_wait["modelCalls"] == 0 and not captured
    assert res_wait["needsModel"] is True
    assert res_wait["leftover"] == ["老地方那个随便"]
    assert {f["key"]: f["to"] for f in res_wait["fields"]} == {"1": "隧道口"}

    # No model configured -> needsModel is False, unrecognized goes to unheard
    res_nomodel = ts.hear_sentence(
        "ask",
        "ask-batch-1",
        "1 是隧道口，老地方那个随便",
        state_dir=state,
    )
    assert res_nomodel["modelCalls"] == 0
    assert res_nomodel["needsModel"] is False
    assert res_nomodel["leftover"] == []
    assert res_nomodel["unheard"] == ["「老地方那个随便」没听懂"]

    # allow_model=True -> call model at most once
    res = ts.hear_sentence(
        "ask",
        "ask-batch-1",
        "模糊那句算第二题桥头，1 是隧道口",
        state_dir=state,
        text_model=fake_ok_model,
        allow_model=True,
    )
    assert res["modelCalls"] == 1 and res["modelState"] == "ok"
    assert res["needsModel"] is False and res["leftover"] == []
    assert len(captured) == 1
    fmap = {f["key"]: f["to"] for f in res["fields"]}
    assert fmap["2"] == "桥头"
    assert fmap["1"] == "隧道口"  # later local clause beats model
    assert "nonexistent_key" not in fmap

    # Offline / failing model with allow_model=True: locally recognized fields preserved, no 500
    def offline_model(**kwargs):
        raise ConnectionError("offline")

    res_off = ts.hear_sentence(
        "ask",
        "ask-batch-1",
        "1 是隧道口，老地方那个随便",
        state_dir=state,
        text_model=offline_model,
        allow_model=True,
    )
    assert res_off["modelCalls"] == 1 and res_off["modelState"] == "unavailable"
    assert res_off["needsModel"] is False
    assert {f["key"]: f["to"] for f in res_off["fields"]} == {"1": "隧道口"}
    assert res_off["unheard"] == ["「老地方那个随便」没听懂"]

    # Empty input returns 422 nothing_heard
    with pytest.raises(DeskError) as exc:
        ts.hear_sentence("ask", "ask-batch-1", " ，。 ", state_dir=state)
    assert exc.value.status == 422 and exc.value.code == "nothing_heard"

    # Invalid scope returns 422
    with pytest.raises(DeskError) as exc:
        ts.hear_sentence("invalid", "ask-batch-1", "1 是桥", state_dir=state)
    assert exc.value.status == 422 and exc.value.code == "invalid_scope"


def test_apply_stale_409_human_priority_undo_and_zero_media_mutation(tmp_path):
    state = tmp_path / "told"
    media_file = tmp_path / "IMG_0001.jpg"
    write_bytes_atomic(media_file, b"synthetic-media-bytes")
    media_sha = file_sha256(media_file)
    media_mtime = media_file.stat().st_mtime_ns

    original = _ask_target()
    ts.save_target("ask-batch-1", original, state_dir=state)

    preview = ts.hear_sentence("ask", "ask-batch-1", "1 是隧道口，其余都对", state_dir=state)
    assert ts.load_target("ask-batch-1", state_dir=state) == original

    # Stale revision -> 409 zero writes
    with pytest.raises(DeskError) as exc:
        ts.apply_sentence(
            "ask",
            "ask-batch-1",
            [{"key": f["key"], "to": f["to"], "by": "ai"} for f in preview["fields"]],
            expected_revision=2,
            state_dir=state,
        )
    assert exc.value.status == 409 and exc.value.code == "stale_revision"
    assert ts.load_target("ask-batch-1", state_dir=state)["revision"] == 3

    # Confirm apply only selected field + rest -> revision increments, by='human'
    applied = ts.apply_sentence(
        "ask",
        "ask-batch-1",
        [{"key": "1", "to": "隧道口", "by": "ai"}, {"key": "rest", "to": "按虚线那个来", "by": "ai"}],
        expected_revision=3,
        key="idem-1",
        state_dir=state,
    )
    assert applied["revision"] == 4
    assert all(item["by"] == "human" for item in applied["applied"])
    after = ts.load_target("ask-batch-1", state_dir=state)
    assert after["fields"]["1"]["value"] == "隧道口"
    assert after["by"]["1"] == "human"
    assert after["by"]["2"] == "ai"  # untouched field keeps old author
    assert after["rest"] == "按虚线那个来"

    # Idempotent replay returns same result without bumping revision
    replay = ts.apply_sentence(
        "ask",
        "ask-batch-1",
        [{"key": "1", "to": "隧道口"}],
        expected_revision=3,
        key="idem-1",
        state_dir=state,
    )
    assert replay == applied
    assert ts.load_target("ask-batch-1", state_dir=state)["revision"] == 4

    # Undo restores EVERY field and revision
    undone = ts.undo_sentence(applied["undoToken"], state_dir=state)
    assert undone["revision"] == 3
    restored = ts.load_target("ask-batch-1", state_dir=state)
    assert restored["fields"] == original["fields"]
    assert restored["by"] == original["by"]
    assert restored["revision"] == original["revision"]
    assert "rest" not in restored

    # Double undo fails with 409
    with pytest.raises(DeskError) as exc:
        ts.undo_sentence(applied["undoToken"], state_dir=state)
    assert exc.value.status == 409 and exc.value.code == "undo_used"

    # Disk media file completely untouched
    assert file_sha256(media_file) == media_sha
    assert media_file.stat().st_mtime_ns == media_mtime


def test_linked_name_plan_blocks_vision_overwrite_and_undo_restores(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path))
    scan_id = "b" * 64
    rows = [
        dict(filename="IMG_1.jpg", extension=".jpg", media_id="1", assetId="1", relative_path="IMG_1.jpg",
             captured_local="2026-05-15T13:00:00", sha256="1" * 64, media_type="image"),
        dict(filename="IMG_2.jpg", extension=".jpg", media_id="2", assetId="2", relative_path="IMG_2.jpg",
             captured_local="2026-05-15T13:05:00", sha256="2" * 64, media_type="image"),
    ]
    write_json_atomic(_cache(scan_id + ".json"), dict(manifest_version=1, items=rows))
    plan = naming.draft_names(scan_id, place="湖边", scene="01 开场")
    plan_id = plan["planId"]
    plan_before = naming.load_name_plan(plan_id)

    preview = ts.hear_sentence("ask", plan_id, "1 是隧道口", state_dir=tmp_path / "told")
    assert preview["revision"] == plan_before["revision"]
    assert naming.load_name_plan(plan_id) == plan_before

    applied = ts.apply_sentence(
        "ask",
        plan_id,
        [{"key": "1", "to": "隧道口", "by": "ai"}],
        expected_revision=plan_before["revision"],
        state_dir=tmp_path / "told",
    )
    updated = naming.load_name_plan(plan_id)
    assert updated["revision"] == plan_before["revision"] + 1
    assert updated["manual"]["1"]["picture"] == "隧道口"
    assert updated["manual"]["1"]["by"]["picture"] == "human"
    assert updated["changedBy"] == "manual"

    # Subsequent draft_names keeps human picture
    re_draft = naming.draft_names(scan_id, place="湖边", scene="01 开场")
    assert re_draft["names"][0]["picture"] == "隧道口"

    # Restore plan directly to applied snapshot and test undo? Here re_draft didn't change revision if unchanged.
    assert naming.load_name_plan(plan_id)["revision"] == applied["revision"]
    undone = ts.undo_sentence(applied["undoToken"], state_dir=tmp_path / "told")
    assert undone["revision"] == plan_before["revision"]
    assert naming.load_name_plan(plan_id) == plan_before


def test_footage_bindings_registry_and_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path))
    state = tmp_path / "desk"
    session = issue_session(state, "http://127.0.0.1:8765")
    app = SimpleNamespace(state_dir=state)
    ctx = SimpleNamespace(app=app, headers={}, approval_session=lambda: session)

    told_dir = state / "told_sentence"
    ts.save_target("ask-batch-1", _ask_target(), state_dir=told_dir)

    registry = Registry()
    footage.register(registry)

    s, body = registry.dispatch(ctx, "footage.tell", {
        "scope": "ask", "targetRef": "ask-batch-1", "text": "1 是隧道口，其余都对", "revision": 3,
    })
    assert s == 200 and body["ok"] is True
    assert body["data"]["modelCalls"] == 0

    # Stale apply via registry returns 409
    s409, b409 = registry.dispatch(ctx, "footage.tell.apply", {
        "scope": "ask", "targetRef": "ask-batch-1",
        "fields": [{"key": "1", "to": "隧道口"}], "expectedRevision": 1,
    })
    assert s409 == 409 and b409["error"]["code"] == "stale_revision"

    # Valid apply + undo via registry
    s2, b2 = registry.dispatch(ctx, "footage.tell.apply", {
        "scope": "ask", "targetRef": "ask-batch-1",
        "fields": [{"key": "1", "to": "隧道口", "by": "ai"}], "expectedRevision": 3,
    })
    assert s2 == 200 and b2["data"]["revision"] == 4
    s3, b3 = registry.dispatch(ctx, "footage.tell.undo", {"undoToken": b2["data"]["undoToken"]})
    assert s3 == 200 and b3["data"]["revision"] == 3

    # Registry allowModel flag: default False does not call footage_text_model, True calls once
    model_calls = []
    def fake_app_model(prompt, scope, text):
        model_calls.append(text)
        return json.dumps({"fields": [{"key": "2", "to": "桥头"}], "unheard": []}, ensure_ascii=False)

    app.footage_text_model = fake_app_model
    s_wait, b_wait = registry.dispatch(ctx, "footage.tell", {
        "scope": "ask", "targetRef": "ask-batch-1", "text": "1 是隧道口，老地方那个随便", "revision": 3,
    })
    assert s_wait == 200 and b_wait["data"]["needsModel"] is True
    assert b_wait["data"]["leftover"] == ["老地方那个随便"]
    assert b_wait["data"]["modelCalls"] == 0 and not model_calls

    s_ai, b_ai = registry.dispatch(ctx, "footage.tell", {
        "scope": "ask", "targetRef": "ask-batch-1", "text": "1 是隧道口，老地方那个随便",
        "revision": 3, "allowModel": True,
    })
    assert s_ai == 200 and b_ai["data"]["modelCalls"] == 1
    assert b_ai["data"]["needsModel"] is False
    assert len(model_calls) == 1
    assert {f["key"]: f["to"] for f in b_ai["data"]["fields"]} == {"1": "隧道口", "2": "桥头"}
    del app.footage_text_model

    # CLI: default read-only preview, --yes confirms, no --ai shows hint when leftover exists
    cli_dir = tmp_path / ".inbox" / "told_sentence"
    ts.save_target("cli-ask", _ask_target(), state_dir=cli_dir)
    rc = ts.main(["desk", "footage", "tell", "cli-ask", "1 是隧道口"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and "applied" not in out
    assert ts.load_target("cli-ask", state_dir=cli_dir)["revision"] == 3

    rc_hint = ts.main(["desk", "footage", "tell", "cli-ask", "1 是隧道口，老地方那个随便"])
    assert rc_hint == 0
    out_hint = json.loads(capsys.readouterr().out)
    assert out_hint["preview"]["modelCalls"] == 0
    assert "老地方那个随便" in out_hint["hint"]
    assert "加 --ai 让模型听，会花一点钱" in out_hint["hint"]

    rc2 = ts.main(["desk", "footage", "tell", "cli-ask", "1 是隧道口", "--yes"])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["ok"] is True and out2["applied"]["revision"] == 4
    assert ts.load_target("cli-ask", state_dir=cli_dir)["fields"]["1"]["value"] == "隧道口"


def test_one_scope_from_question_answers_and_undoes(tmp_path, monkeypatch):
    """F41: opening scope='one' from a '说几句' question supports tell/apply/undo."""
    from scripts.intake import inbox_desk
    from tests.test_inbox_desk_api import _write_148_fixture

    media_root = tmp_path / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    scan_id, plan_id, _ = _write_148_fixture(media_root)

    state = tmp_path / "desk"
    session = issue_session(state, "http://127.0.0.1:8765")
    app = SimpleNamespace(state_dir=state, store=None, asset_index_path=None)
    ctx = SimpleNamespace(app=app, headers={}, approval_session=lambda: session)

    desk0 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    name_q = next(q for q in desk0["questions"] if q["kind"] == "name")
    qid = name_q["id"]
    aid = name_q["assetIds"][0]
    target_ref = f"{plan_id}/{aid}"

    # 1) _told_target recognizes question asset instead of raising 404 target_missing.
    heard = ts.hear_sentence("one", target_ref, "是隧道口，加上逆光", ctx=ctx)
    assert heard["modelCalls"] == 0
    fmap = {f["key"]: f["to"] for f in heard["fields"]}
    assert fmap["what"] == "隧道口"

    # 2) Applying what answers the name question via _answer_op, and tags go into name plan.
    applied = ts.apply_sentence(
        "one",
        target_ref,
        [
            {"key": "what", "to": "隧道口", "by": "human"},
            {"key": "tags", "to": ["山路", "逆光"], "by": "human"},
        ],
        expected_revision=desk0["revision"],
        ctx=ctx,
    )
    assert applied["undoToken"]
    desk1 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    q1 = next(q for q in desk1["questions"] if q["id"] == qid)
    assert q1["answer"] == "隧道口"
    assert q1["answeredBy"] == "human"
    plan1 = naming.load_name_plan(plan_id)
    assert (plan1.get("manual") or {}).get(aid, {}).get("tags") == ["山路", "逆光"]

    # 3) Undo reverts both the question answer and the manual plan edit.
    undone = ts.undo_sentence(applied["undoToken"], ctx=ctx)
    assert undone["revision"] > desk1["revision"]
    desk2 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    q2 = next(q for q in desk2["questions"] if q["id"] == qid)
    assert q2["answer"] is None
    plan2 = naming.load_name_plan(plan_id)
    assert (plan2.get("manual") or {}).get(aid, {}).get("tags") != ["山路", "逆光"]

    # 4) Updating only place/tags does NOT falsely answer the name question.
    applied_other = ts.apply_sentence(
        "one",
        target_ref,
        [{"key": "place", "to": "隧道外", "by": "human"}],
        expected_revision=desk2["revision"],
        ctx=ctx,
    )
    desk3 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
    q3 = next(q for q in desk3["questions"] if q["id"] == qid)
    assert q3["answer"] is None
    plan3 = naming.load_name_plan(plan_id)
    assert (plan3.get("manual") or {}).get(aid, {}).get("place") == "隧道外"
    ts.undo_sentence(applied_other["undoToken"], ctx=ctx)
    plan4 = naming.load_name_plan(plan_id)
    assert (plan4.get("manual") or {}).get(aid, {}).get("place") != "隧道外"



def test_scoped_album_and_one_naming(tmp_path):
    album = _put_target()
    album["batches"] = album["batches"][:1]
    album["selectedBatch"] = "b1"
    album["options"] = {"places": ["东湖"]}
    for scope, target, text, expected in [
        ("put", album, "在湖边村帮朋友修车坐垫，放进骑行周记", {"b1:place": "湖边村", "b1:event": "帮朋友修车坐垫", "b1:to": "骑行周记"}),
        ("put", album, "在东湖", {"b1:place": "东湖"}),
        ("one", _one_target(), "校运会一百米，02 号冲线，加上夜景", {"event": "校运会一百米", "what": "02 号冲线", "tags": ["空镜", "模糊", "夜景"]}),
    ]:
        result = ts.hear_sentence(scope, target["targetRef"], text, target=target, state_dir=tmp_path)
        assert {f["key"]: f["to"] for f in result["fields"]} == expected


def test_ambiguous_action_uses_authorized_model(tmp_path):
    album = _put_target()
    album["selectedBatch"] = "b1"

    # Shared rule now resolves "在大鹏海边看日出" locally without a model
    local_put = ts.hear_sentence("put", album["targetRef"], "在大鹏海边看日出", target=album, state_dir=tmp_path)
    assert local_put["modelCalls"] == 0
    assert {f["key"]: f["to"] for f in local_put["fields"]} == {"b1:place": "大鹏海边", "b1:event": "看日出"}
    local_one = ts.hear_sentence("one", "clip-001", "在大鹏海边看日出", target=_one_target(), state_dir=tmp_path)
    assert local_one["modelCalls"] == 0
    assert {f["key"]: f["to"] for f in local_one["fields"]} == {"place": "大鹏海边", "event": "看日出"}

    # Phrase that cannot be resolved structurally (only hits fallback) uses model when allowed
    phrase = "大鹏海边日出那段"
    for scope, target, prefix in [("put", album, "b1:"), ("one", _one_target(), "")]:
        def fake(**kwargs):
            assert kwargs["text"] == phrase
            return {"fields": [{"key": prefix + "place", "to": "大鹏海边"},
                               {"key": prefix + "event", "to": "看日出"}]}

        def broken(**kwargs):
            raise ConnectionError("offline")

        def hear(**kwargs):
            return ts.hear_sentence(scope, target["targetRef"], phrase,
                                    target=target, state_dir=tmp_path, **kwargs)

        offline = hear()
        if scope == "put":
            assert offline["unheard"] and not offline["fields"]
        else:
            # one scope falls back to picture (what) when no model is available or model fails
            assert {f["key"]: f["to"] for f in offline["fields"]} == {"what": phrase}
            failed_model = hear(text_model=broken, allow_model=True)
            assert {f["key"]: f["to"] for f in failed_model["fields"]} == {"what": phrase}
        assert hear(text_model=fake)["needsModel"]
        result = hear(text_model=fake, allow_model=True)
        assert {f["key"]: f["to"] for f in result["fields"]} == {
            prefix + "place": "大鹏海边", prefix + "event": "看日出"}


def test_one_and_put_three_fields_and_clear_undo(tmp_path):
    state = tmp_path / "told"
    one_t = _one_target()
    one_t["fields"]["date"] = {"key": "date", "name": "拍摄日期", "kind": "date", "value": "2026-05-15"}
    one_t["fields"]["time"] = {"key": "time", "name": "拍摄时间", "kind": "time", "value": ""}
    one_t["fields"]["seq"] = {"key": "seq", "name": "序号", "kind": "seq", "value": None}
    ts.save_target("clip-three", one_t, state_dir=state)

    heard = ts.hear_sentence(
        "one",
        "clip-three",
        "早上六点半在大鹏海边看日出，她踩着浪走，排第 3 张，放进湖边，加上逆光",
        today="2026-12-31",
        state_dir=state,
    )
    fmap = {f["key"]: f["to"] for f in heard["fields"]}
    assert fmap == {
        "time": "06:30",
        "place": "大鹏海边",
        "event": "看日出",
        "what": "她踩着浪走",
        "seq": 3,
        "scene": "03 湖边",
        "tags": ["空镜", "模糊", "逆光"],
    }

    applied = ts.apply_sentence(
        "one",
        "clip-three",
        [
            {"key": "date", "to": "2026-06-01", "by": "human"},
            {"key": "time", "to": "06:30", "by": "human"},
            {"key": "seq", "to": 3, "by": "human"},
        ],
        expected_revision=2,
        state_dir=state,
    )
    after = ts.load_target("clip-three", state_dir=state)
    assert after["fields"]["date"]["value"] == "2026-06-01"
    assert after["fields"]["time"]["value"] == "06:30"
    assert after["fields"]["seq"]["value"] == 3

    # Clear commands must not be hijacked by tag-removal regex
    cleared_preview = ts.hear_sentence(
        "one", "clip-three", "不要时间，序号按顺序排，去掉拍摄日期", state_dir=state
    )
    cmap = {f["key"]: f["to"] for f in cleared_preview["fields"]}
    assert cmap == {"time": None, "seq": None, "date": None}

    # Undo restores all three fields
    ts.undo_sentence(applied["undoToken"], state_dir=state)
    restored = ts.load_target("clip-three", state_dir=state)
    assert restored["fields"]["date"]["value"] == "2026-05-15"
    assert restored["fields"]["time"]["value"] == ""
    assert restored["fields"]["seq"]["value"] is None


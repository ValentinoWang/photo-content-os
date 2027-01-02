"""Tests for shared desk_naming interpreter, validation, numbering, and humanNaming precedence."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

import pytest

from scripts.atomic_write import write_json_atomic
from scripts.media import stable_json_hash
from scripts.media_ops import rename_media_file as naming
from studio.inbox_manifest import _cache

ROOT = Path(__file__).resolve().parents[1]
RULES_PATH = ROOT / "scripts/intake/desk_naming_rules.json"
SHA_PATH = ROOT / "tests/fixtures/desk-naming.source.sha256"


def _load_cases():
    doc = json.loads(RULES_PATH.read_text(encoding="utf-8"))
    return doc["cases"]


def test_rules_file_matches_locked_sha256():
    expected = SHA_PATH.read_text(encoding="utf-8").strip().split()[0]
    actual = hashlib.sha256(RULES_PATH.read_bytes()).hexdigest()
    assert actual == expected


@pytest.mark.parametrize("case", _load_cases(), ids=lambda c: c["text"] or "<blank>")
def test_shared_36_cases(case):
    from scripts.intake import desk_naming

    out = desk_naming.parse_sentence(
        case["text"],
        today=case["today"],
        base=case.get("base") or {},
    )
    assert out["set"] == case["set"], f"text={case['text']!r} got={out['set']!r}"
    assert out["unheard"] == case["unheard"], f"text={case['text']!r} unheard={out['unheard']!r}"


def test_rules_loading_errors_never_fallback_be11(tmp_path):
    from scripts.intake import desk_naming

    missing = tmp_path / "missing.json"
    with pytest.raises(desk_naming.DeskNamingRulesError) as exc_missing:
        desk_naming.load_rules(missing)
    assert exc_missing.value.code == "rules_missing"

    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(desk_naming.DeskNamingRulesError) as exc_broken:
        desk_naming.load_rules(broken)
    assert exc_broken.value.code == "rules_invalid"

    wrong_ver = tmp_path / "wrong-ver.json"
    raw = json.loads(RULES_PATH.read_text(encoding="utf-8"))
    raw["schemaVersion"] = "desk-naming-v999"
    wrong_ver.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(desk_naming.DeskNamingRulesError) as exc_ver:
        desk_naming.load_rules(wrong_ver)
    assert exc_ver.value.code == "rules_version_mismatch"


def test_field_validation_rules():
    from scripts.intake import desk_naming

    # Multi-digit numbers allowed (bib numbers, year, distance)
    for ok_text in ("2026 年校运会", "02 号选手冲线", "10000 米决赛"):
        ok, val = desk_naming.validate_field("picture", f"  {ok_text}  ")
        assert ok is True and val == ok_text

    # Single line, max 30 chars, reject paths/urls/emails/<>/\/photo IDs
    for bad in (
        "一" * 31,
        "第一行\n第二行",
        "/Users/demo/pic.jpg",
        "https://example.com/a",
        "a@b.com",
        "a<b",
        "a>b",
        "a/b",
        "a\\b",
        "PHAsset/L0/001",
        "folder:sha256:" + "a" * 64,
    ):
        ok, _ = desk_naming.validate_field("place", bad)
        assert ok is False, f"should reject {bad!r}"

    # Date, time, seq validation and None clear
    assert desk_naming.validate_field("date", "2026-05-09") == (True, "2026-05-09")
    assert desk_naming.validate_field("date", None) == (True, None)
    assert desk_naming.validate_field("date", "2026-02-30")[0] is False
    assert desk_naming.validate_field("time", "06:30") == (True, "06:30")
    assert desk_naming.validate_field("time", None) == (True, None)
    assert desk_naming.validate_field("time", "25:00")[0] is False
    assert desk_naming.validate_field("seq", 1) == (True, 1)
    assert desk_naming.validate_field("seq", 999) == (True, 999)
    assert desk_naming.validate_field("seq", None) == (True, None)
    assert desk_naming.validate_field("seq", 0)[0] is False
    assert desk_naming.validate_field("seq", 1000)[0] is False


def _unit(asset_id: str, *, stamp="2026-05-15T13:00:00", place="", burst=None):
    row = {
        "assetId": asset_id,
        "filename": f"IMG_{asset_id}.jpg",
        "extension": ".jpg",
        "media_type": "image",
        "sha256": f"{int(asset_id):064x}" if asset_id.isdigit() else "a" * 64,
        "captured_local": stamp,
    }
    if place:
        row["place"] = place
    return {
        "row": row,
        "files": [row],
        "leader": asset_id,
        "stamp": datetime.fromisoformat(stamp) if stamp else None,
        "burst": burst,
        "raw": False,
        "sections": [],
        "thumbnail": None,
    }


def test_content_decision_four_tier_precedence_and_human_naming_null():
    u = _unit("1", place="行地点")
    analysis = {
        "1": {
            "place": "模型地点",
            "event": "模型事件",
            "picture": "模型画面",
            "confidence": "high",
            "tags": [],
        }
    }
    judgment = {
        "place": "判图地点",
        "event": "判图事件",
        "picture": "判图画面",
        "tier": "可能有用",
        "decidedBy": "human",
        "humanNaming": {
            "place": "手机地点",
            "event": "手机事件",
            "picture": "手机画面",
            "date": "2026-06-01",
            "time": "07:15",
            "seq": 5,
        },
    }

    # Phone humanNaming overrides row.place, batch place, judgment, and model
    rec_phone = naming.content_decision(u, {}, analysis, "批次地点", "", judgment=judgment)
    assert rec_phone["place"] == "手机地点"
    assert rec_phone["event"] == "手机事件"
    assert rec_phone["picture"] == "手机画面"
    assert rec_phone["date"] == "20260601"
    assert rec_phone["time"] == "07:15"
    assert rec_phone["manualSeq"] == 5

    # Desk manual overrides phone humanNaming per field independently
    manual = {"1": {"place": "整理台地点", "time": "08:40", "seq": 9}}
    rec_desk = naming.content_decision(u, manual, analysis, "批次地点", "", judgment=judgment)
    assert rec_desk["place"] == "整理台地点"
    assert rec_desk["event"] == "手机事件"
    assert rec_desk["picture"] == "手机画面"
    assert rec_desk["date"] == "20260601"
    assert rec_desk["time"] == "08:40"
    assert rec_desk["manualSeq"] == 9

    # Null in humanNaming clears back to automatic
    judgment_clear = {
        **judgment,
        "humanNaming": {
            "place": None,
            "event": None,
            "picture": None,
            "date": None,
            "time": None,
            "seq": None,
        },
    }
    rec_clear = naming.content_decision(u, {}, analysis, "批次地点", "", judgment=judgment_clear)
    assert rec_clear["place"] == "行地点"
    assert rec_clear["event"] == "判图事件"
    assert rec_clear["picture"] == "判图画面"
    assert rec_clear["date"] == "20260515"
    assert rec_clear["time"] == ""
    assert rec_clear["manualSeq"] is None

    meal = {"place": "厨老家社区厨房", "text": ["厨老家社区厨房"], "place_why": "餐盘上的字"}
    unlocated = _unit("1")
    for judge, model in ((meal, {}), ({}, {"1": meal}), ({"place": ""}, {"1": {"place": meal["place"]}})):
        missing = naming.content_decision(unlocated, {}, model, "", "", judgment=judge)
        assert missing["place"] == ""
        assert "缺地点" in missing["tags"]
        corrected = naming.content_decision(unlocated, manual, model, "", "", judgment=judge)
        assert corrected["place"] == "整理台地点"
        assert "缺地点" not in corrected["tags"]
    confirmed = dict(meal, humanNaming={"place": meal["place"]})
    assert naming.content_decision(unlocated, {}, {}, "", "", judgment=confirmed)["place"] == meal["place"]

    places = {
        "青禾大学": "讲台校徽及发言台印有青禾大学",
        "青禾创新谷": "白色大理石景石写有青禾创新谷",
        "青禾社区": "玻璃幕墙外立面竖向大字招牌写明青禾社区",
        "青禾大学 C2 栋": "海报写明活动举办地点为青禾大学 C2 栋",
        "某市某区": "营业执照公章显示某市某区",
    }
    kept = []
    for place, why in places.items():
        info = {"place": place, "text": [place], "place_why": why}
        kept.append(naming.content_decision(unlocated, {}, {}, "", "", judgment=info)["place"])
    assert kept == list(places)

    for why in ("", None, "餐盘和门口招牌都有店名", "没有拍到门头，但墙面有店名，另有餐具"):
        assert naming._photo_place(dict(meal, place_why=why)) == meal["place"]
    for why in ("餐盘上的字，不是门头", "桌贴显示店名，没有拍到招牌", "纸袋上的标志和标识"):
        assert naming._photo_place(dict(meal, place_why=why)) == ""


def test_sequence_allocation_shift_skip_burst_and_time_excluded_from_filename():
    u1 = _unit("1")
    u2 = _unit("2")
    u3 = _unit("3")
    u4 = _unit("4", burst="b1")
    u5 = _unit("5", burst="b1")
    u6 = _unit("6", burst="b1")
    units = [u1, u2, u3, u4, u5, u6]

    manual = {
        "2": {"picture": "日出", "event": "看日出", "place": "海边", "time": "06:30", "seq": 1},
        "3": {"picture": "日出", "event": "看日出", "place": "海边", "seq": 1},
        "1": {"picture": "日出", "event": "看日出", "place": "海边"},
        "4": {"picture": "浪花", "event": "看日出", "place": "海边"},
        "5": {"picture": "浪花", "event": "看日出", "place": "海边", "seq": 7},
        "6": {"picture": "浪花", "event": "看日出", "place": "海边"},
    }
    records = [naming.content_decision(u, manual, {}, "海边", "") for u in units]
    names = naming._render_names(units, records, {}, existing=["20260515_海边_看日出_日出_02.jpg"])
    by_id = {n["assetId"]: n for n in names}

    # u2 requested 01 (free) -> 01; time is stored on entry, NOT in filename
    assert by_id["2"]["name"] == "20260515_海边_看日出_日出_01.jpg"
    assert by_id["2"]["time"] == "06:30"
    assert "0630" not in by_id["2"]["name"] and "06:30" not in by_id["2"]["name"]
    assert not by_id["2"].get("seqNotice")

    # u3 requested 01 (taken by u2) and 02 is in existing -> shifts to 03 with notice
    assert by_id["3"]["name"] == "20260515_海边_看日出_日出_03.jpg"
    assert by_id["3"]["seqNotice"] == "01 已经有了，排到 03"

    # u1 is automatic -> existing max is 02, 03 taken by manual u3 -> skips to 04
    assert by_id["1"]["name"] == "20260515_海边_看日出_日出_04.jpg"

    # Burst group: u5 manually set seq=7 -> two-digit 07 (not G); u4 & u6 remain G01-01, G01-02
    assert by_id["5"]["name"] == "20260515_海边_看日出_浪花_07.jpg"
    assert by_id["4"]["name"] == "20260515_海边_看日出_浪花_G01-01.jpg"
    assert by_id["6"]["name"] == "20260515_海边_看日出_浪花_G01-02.jpg"


def test_human_three_fields_survive_relook_rejudge_and_rebatch(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path))
    scan_id = "c" * 64
    rows = [
        {
            "filename": "IMG_1.jpg",
            "extension": ".jpg",
            "media_id": "1",
            "assetId": "1",
            "relative_path": "IMG_1.jpg",
            "captured_local": "2026-05-15T13:00:00",
            "sha256": "1" * 64,
            "media_type": "image",
        },
        {
            "filename": "IMG_2.jpg",
            "extension": ".jpg",
            "media_id": "2",
            "assetId": "2",
            "relative_path": "IMG_2.jpg",
            "captured_local": "2026-05-15T13:05:00",
            "sha256": "2" * 64,
            "media_type": "image",
        },
    ]
    write_json_atomic(_cache(scan_id + ".json"), {"manifest_version": 1, "items": rows})

    # Desk human edits date, time, seq
    plan1 = naming.draft_names(
        scan_id,
        place="湖边",
        manual=[{"assetId": "1", "event": "散步", "picture": "晚霞", "date": "2026-05-20", "time": "18:30", "seq": 4}],
    )
    e1 = next(n for n in plan1["names"] if n["assetId"] == "1")
    assert e1["date"] == "20260520" and e1["time"] == "18:30" and e1["name"].endswith("_04.jpg")

    # 1) Re-judge: even a new judgment with humanNaming cannot overwrite desk manual three fields
    monkeypatch.setattr(
        naming,
        "_load_judgments_for_rows",
        lambda _rows: (
            {
                "1" * 64: {
                    "picture": "新判图",
                    "place": "新地点",
                    "event": "新事件",
                    "tier": "特别好",
                    "decidedBy": "human",
                    "humanNaming": {"date": "2026-01-01", "time": "01:00", "seq": 9},
                }
            },
            0,
        ),
    )
    plan2 = naming.draft_names(scan_id, place="湖边")
    e2 = next(n for n in plan2["names"] if n["assetId"] == "1")
    assert e2["date"] == "20260520" and e2["time"] == "18:30" and e2["name"].endswith("_04.jpg")

    # 2) Re-look: new model analysis cannot overwrite desk manual three fields
    plan_path = _cache("names-" + plan2["planId"] + ".json")
    raw_plan = json.loads(plan_path.read_text(encoding="utf-8"))
    raw_plan["analysis"]["1"] = {"picture": "模型重看", "event": "模型事件", "place": "模型地点", "confidence": "high"}
    write_json_atomic(plan_path, raw_plan, random_temp=True)
    plan3 = naming.draft_names(scan_id, place="湖边")
    e3 = next(n for n in plan3["names"] if n["assetId"] == "1")
    assert e3["date"] == "20260520" and e3["time"] == "18:30" and e3["name"].endswith("_04.jpg")

    # 3) Re-batch: regroup into a new scan batch with asset 1 preserved -> carry_forward keeps all three fields
    rows_rebatched = [rows[0]]
    write_json_atomic(_cache(scan_id + ".json"), {"manifest_version": 1, "items": rows_rebatched})
    new_batch_id = stable_json_hash(["1"])
    plan4 = naming.draft_names(scan_id, batchId=new_batch_id, place="湖边")
    e4 = next(n for n in plan4["names"] if n["assetId"] == "1")
    assert e4["date"] == "20260520" and e4["time"] == "18:30" and e4["name"].endswith("_04.jpg")

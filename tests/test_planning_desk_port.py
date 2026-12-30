"""Tests for studio.script_sheet.desk_port matching the finalized 2026-12-25 06:45 contract."""
from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from studio.script_sheet import desk_port as dp
from studio.script_sheet.desk_port import (
    CLI_CONTRACT,
    DeskAway,
    DeskChanged,
    DeskDenied,
    DeskForeign,
    DeskPort,
    DeskRefused,
    DeskUnreadable,
    DeskUnsupported,
    port_for,
)
from tests import fake_planning_desk as fake

FAKE_SCRIPT = str(Path(fake.__file__).resolve())

SHOW_KEYS = {
    "version",
    "copyText",
    "segments",
    "versions",
    "finalVersion",
    "refs",
    "refsError",
    "openUrl",
    "conversationTurns",
    "pendingCandidate",
    "nods",
}
REVISE_KEYS = {
    "state",
    "reason",
    "pendingId",
    "expiresAt",
    "candidate",
    "items",
    "reply",
    "actualCny",
    "estimateCny",
    "dailySpentCny",
    "dailyCapCny",
    "openUrl",
}


def _make_port(tmp_path: Path, *, timeout: float = 20.0, **state_overrides) -> tuple[DeskPort, Path]:
    state_path = tmp_path / "desk_state.json"
    state = fake.default_state()
    state.update(state_overrides)
    fake.write_state(state_path, state)
    app = SimpleNamespace(planning_command=[sys.executable, FAKE_SCRIPT, "--state", str(state_path)])
    port = port_for(app)
    if timeout != dp.DEFAULT_TIMEOUT_SECONDS:
        port = DeskPort(port.command, timeout=timeout)
    return port, state_path


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _write_large_image(path: Path, *, fmt: str = "PNG", size: tuple[int, int] = (1800, 1200)) -> Path:
    img = Image.effect_noise(size, 64.0).convert("RGB")
    img.save(path, format=fmt)
    return path


def _raw_fake_call(state_path: Path, args: list[str], payload: dict) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, FAKE_SCRIPT, "--state", str(state_path), *args, "--input", "-"],
        input=json.dumps(payload, ensure_ascii=False),
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )


def test_cli_contract_table_is_complete_without_pending_details():
    source = Path(dp.__file__).read_text(encoding="utf-8")
    assert "照约定先写，等策划台 5:U10" not in source
    assert "pending_cli_wire_details" not in CLI_CONTRACT
    assert CLI_CONTRACT["commands"]["accounts_list"] == ("accounts", "list")
    assert CLI_CONTRACT["commands"]["show"] == ("works", "show")
    assert CLI_CONTRACT["commands"]["patch"] == ("works", "draft")
    assert CLI_CONTRACT["commands"]["quote"] == ("works", "quote")
    assert CLI_CONTRACT["commands"]["revise"] == ("works", "draft")
    assert "add_link_ref" not in CLI_CONTRACT["commands"]
    assert CLI_CONTRACT["commands"]["add_image_ref"] == ("works", "add")
    assert CLI_CONTRACT["commands"]["create"] == ("works", "new")
    assert CLI_CONTRACT["patch_kind"] == "patch"
    assert CLI_CONTRACT["based_on_flag"] == "--based-on"
    assert CLI_CONTRACT["account_flag"] == "--account"
    assert CLI_CONTRACT["studio_clicked_field"] == "studioUserClicked"

    # key 参数已全部去掉
    for method_name in ("save", "revise", "add_ref", "create"):
        assert "key" not in inspect.signature(getattr(DeskPort, method_name)).parameters


def test_port_for_default_and_custom_command():
    default_port = port_for(SimpleNamespace())
    assert default_port.command == [sys.executable, "-m", "mediapilot.cli"]
    assert default_port.timeout == 20.0

    custom = [sys.executable, FAKE_SCRIPT, "--state", "/tmp/x.json"]
    assert port_for(SimpleNamespace(planning_command=custom)).command == custom
    assert port_for(SimpleNamespace(planning_command=None)).command == [sys.executable, "-m", "mediapilot.cli"]


def test_show_reads_finalized_fields_and_refs_error_never_becomes_empty_list(tmp_path: Path):
    port, _ = _make_port(tmp_path)
    data = port.show("w_demo")
    assert set(data.keys()) == SHOW_KEYS
    assert data["version"] == 1
    assert data["segments"][0]["id"].startswith("p_")
    assert len(data["segments"][0]["id"]) == 14
    assert data["copyText"].startswith("断更一个月")
    assert data["versions"][0]["editSource"] == "planning_desk"
    assert data["versions"][0]["isFinal"] is False
    assert data["refs"] == []
    assert data["refsError"] is None
    assert data["conversationTurns"] == []
    assert data["pendingCandidate"] is None
    assert data["nods"] == []

    err_port, _ = _make_port(tmp_path / "ref_err", refsError="参考暂时读不到")
    err_data = err_port.show("w_demo")
    assert err_data["refs"] is None
    assert err_data["refsError"] == "参考暂时读不到"

    port.save("w_demo", 1, [{"id": "p_222222222222", "text": "新版第二段"}])
    old = port.show("w_demo", version=1)
    assert old["version"] == 1
    assert old["segments"][1]["text"] != "新版第二段"


def test_save_mixed_edits_returns_added_indices_and_keeps_body_out_of_argv(tmp_path: Path):
    port, state_path = _make_port(tmp_path)
    secret_body = "秘密口播稿正文绝不进入命令行参数_XYZ123"
    edits = [
        {"id": "p_222222222222", "text": secret_body},
        {"after": "p_222222222222", "text": "新插的段_ABC789"},
        {"id": "p_333333333333", "drop": True},
        {"after": "", "text": "插到最前面_TOP111"},
    ]

    first = port.save("w_demo", 1, edits)
    assert first["version"] == 2
    assert first["unchanged"] is False
    assert [a["index"] for a in first["added"]] == [1, 3]
    assert all(a["id"].startswith("p_") for a in first["added"])

    shown = port.show("w_demo")
    assert shown["version"] == 2
    assert shown["versions"][0]["editSource"] == "studio"
    assert len(shown["versions"]) == 2
    assert shown["segments"][0]["text"] == "插到最前面_TOP111"

    state = fake.read_state(state_path)
    for call in state["calls"]:
        joined = " ".join(call["argv"])
        assert secret_body not in joined
        assert "ABC789" not in joined
        assert "TOP111" not in joined


def test_save_same_text_twice_returns_unchanged_without_new_version(tmp_path: Path):
    port, _ = _make_port(tmp_path)
    first = port.save("w_demo", 1, [{"id": "p_222222222222", "text": "改过的第二段"}])
    assert first["version"] == 2
    assert first["unchanged"] is False
    before_versions = port.show("w_demo")["versions"]

    second = port.save("w_demo", 2, [{"id": "p_222222222222", "text": "改过的第二段"}])
    assert second["version"] == 2
    assert second["unchanged"] is True
    assert second["added"] == []
    assert port.show("w_demo")["versions"] == before_versions


def test_insert_multiple_at_same_anchor_and_create_three_segments_keep_order(tmp_path: Path):
    port, _ = _make_port(tmp_path)
    created = port.create("三段测试", ["第一段", "第二段", "第三段"])
    assert [s["text"] for s in created["segments"]] == ["第一段", "第二段", "第三段"]
    shown = port.show(created["work"])
    assert [s["text"] for s in shown["segments"]] == ["第一段", "第二段", "第三段"]

    anchor = created["segments"][0]["id"]
    inserted = port.save(
        created["work"],
        created["version"],
        [
            {"after": anchor, "text": "插入甲"},
            {"after": anchor, "text": "插入乙"},
        ],
    )
    assert [s["text"] for s in inserted["segments"]] == ["第一段", "插入甲", "插入乙", "第二段", "第三段"]


def test_save_merges_non_overlapping_and_returns_full_desk_changed_payload(tmp_path: Path):
    port, state_path = _make_port(tmp_path)
    fake.edit_on_desk(state_path, "w_demo", [{"id": "p_111111111111", "text": "策划台改的第一段"}])

    merged = port.save("w_demo", 1, [{"id": "p_333333333333", "text": "制作台改的第三段"}])
    assert merged["version"] == 3
    by_id = {s["id"]: s["text"] for s in merged["segments"]}
    assert by_id["p_111111111111"] == "策划台改的第一段"
    assert by_id["p_333333333333"] == "制作台改的第三段"

    fake.edit_on_desk(state_path, "w_demo", [{"id": "p_222222222222", "drop": True}])
    with pytest.raises(DeskChanged) as exc_info:
        port.save("w_demo", 3, [{"id": "p_222222222222", "text": "制作台改第二段"}])
    err = exc_info.value
    assert err.code == "version_changed"
    assert err.current_version == 4
    assert isinstance(err.current_segments, list)
    assert len(err.conflicts) == 1
    assert err.conflicts[0]["id"] == "p_222222222222"
    assert err.conflicts[0]["current_text"] is None
    assert err.conflicts[0]["incoming_text"] == "制作台改第二段"


def test_quote_is_readonly_and_does_not_spend(tmp_path: Path, monkeypatch):
    port, _ = _make_port(tmp_path)
    q = port.quote("w_demo", "更口语一点", ["p_222222222222"], base=1)
    assert q["estimateCny"] == "0.02"
    assert q["calls"] == 1
    assert q["dailyCapCny"] == "5.00"
    assert q["dailySpentCny"] == "0.34"
    assert port.quote("w_demo")["dailySpentCny"] == "0.34"
    with pytest.raises(DeskChanged) as changed:
        port.quote("w_demo", base=2)
    assert changed.value.current_version == 1

    data = {"estimate_cny": 0, "daily_spent_cny": 0, "daily_cost_cap_cny": 0}
    monkeypatch.setattr(port, "_run", lambda args, payload: ({"ok": True, "data": data}, 0))
    fields = ("estimateCny", "dailySpentCny", "dailyCapCny")
    zero = port.quote("w_demo")
    assert all(zero[key] == "0" for key in fields)
    data.clear()
    missing = port.quote("w_demo")
    assert all(missing[key] is None for key in fields)



def test_revise_direct_done_has_actual_cny_and_no_invented_field(tmp_path: Path):
    port, state_path = _make_port(tmp_path, askPolicy="auto")
    secret_say = "秘密改稿要求_SAY999"
    res = port.revise("w_demo", 1, secret_say, ["p_222222222222"], by_hand=True)
    assert set(res.keys()) == REVISE_KEYS
    assert "invented" not in res
    assert res["state"] == "done"
    assert res["actualCny"] == "0.02"
    assert res["dailySpentCny"] == "0.36"
    assert len(res["items"]) == 3
    for item in res["items"]:
        assert set(item.keys()) == {"id", "text"}
        assert "invented" not in item
    by_id = {it["id"]: it["text"] for it in res["items"]}
    assert "秘密改稿要求" in by_id["p_222222222222"]

    shown = port.show("w_demo")
    assert shown["pendingCandidate"] is not None
    assert len(shown["conversationTurns"]) == 2

    state = fake.read_state(state_path)
    for call in state["calls"]:
        assert secret_say not in " ".join(call["argv"])


def test_revise_four_waiting_reasons_and_poll_nods_via_ask_state(tmp_path: Path, caplog):
    p1, s1 = _make_port(tmp_path / "ask", askPolicy="ask")
    r1 = p1.revise("w_demo", 1, "口语一点", ["p_222222222222"], by_hand=True)
    assert r1["state"] == "ask"
    assert r1["reason"] == "ask_each_time"
    assert r1["pendingId"]
    assert r1["expiresAt"]
    assert r1["openUrl"]
    assert p1.ask_state("w_demo", r1["pendingId"])["state"] == "ask"
    fake.approve_nod(s1, "w_demo", r1["pendingId"])
    done = p1.ask_state("w_demo", r1["pendingId"])
    assert done["state"] == "done"
    assert done["actualCny"] == "0.02"
    assert len(done["items"]) == 3
    assert all("invented" not in item for item in done["items"])
    assert any(item["id"] == "p_222222222222" and "口语一点" in item["text"] for item in done["items"])

    p2, _ = _make_port(tmp_path / "cap", askPolicy="auto", dailyCapCny="0.35", dailySpentCny="0.34")
    r2 = p2.revise("w_demo", 1, "改写", ["p_333333333333"], by_hand=True)
    assert r2["state"] == "cap"
    assert r2["reason"] == "daily_cap"
    assert r2["dailyCapCny"] == "0.35"
    assert r2["dailySpentCny"] == "0.34"

    p3, _ = _make_port(tmp_path / "noclick", askPolicy="auto")
    with caplog.at_level("WARNING"):
        r3 = p3.revise("w_demo", 1, "没带标记", ["p_222222222222"], by_hand=False)
    assert r3["state"] == "ask"
    assert r3["reason"] == "not_clicked"
    assert any("not_clicked" in rec.message for rec in caplog.records)

    p4, _ = _make_port(tmp_path / "agent", askPolicy="agent")
    r4 = p4.revise("w_demo", 1, "外部助手", ["p_222222222222"], by_hand=True)
    assert r4["state"] == "ask"
    assert r4["reason"] == "agent"


def test_add_ref_link_and_image_thumbnail_shrinking_and_exact_fields(tmp_path: Path):
    port, state_path = _make_port(tmp_path)

    with pytest.raises(DeskUnsupported) as link_exc:
        port.add_ref(
            "w_demo",
            {"kind": "link", "title": "对标", "note": "开头不错", "url": "https://example.com/v/1"},
        )
    assert link_exc.value.say == "策划台暂时不能从这里加链接参考，请在策划台里加。"
    assert fake.read_state(state_path)["calls"] == []

    large_png = _write_large_image(tmp_path / "big.png", fmt="PNG", size=(1800, 1200))
    assert large_png.stat().st_size > 256 * 1024
    img_ref = port.add_ref("w_demo", {"kind": "image", "path": large_png})
    assert img_ref["kind"] == "image"
    assert img_ref["id"]
    assert len(port.show("w_demo")["refs"]) == 1

    port.save("w_demo", 1, [{"id": "p_111111111111", "text": "存字检查字段"}])
    created = port.create("新建检查字段", ["甲", "乙"])

    # 校验调用发出的字段完全干净、没有多余字段
    state = fake.read_state(state_path)
    keys_by_cmd = [(c["argv"][2:4], set(c["payloadKeys"])) for c in state["calls"] if "payloadKeys" in c]
    assert not any(cmd == ["links", "add"] for cmd, _ in keys_by_cmd)
    # 传图没有 title/note 时不带这两个键，更不带 width/height/sizeBytes/idempotencyKey
    assert (["works", "add"], {"kind", "mimeType", "dataBase64"}) in keys_by_cmd
    assert (["works", "draft"], {"edits"}) in keys_by_cmd
    assert (["works", "new"], {"title"}) in keys_by_cmd
    for _, pkeys in keys_by_cmd:
        assert "idempotencyKey" not in pkeys
        assert "width" not in pkeys
        assert "height" not in pkeys
        assert "sizeBytes" not in pkeys

    # 假策划台收到不认识的字段直接报 invalid_arguments、退出码 2
    bad_img = _raw_fake_call(
        state_path,
        ["works", "add", created["work"]],
        {"kind": "image", "mimeType": "image/jpeg", "dataBase64": "", "width": 800},
    )
    assert bad_img.returncode == 2
    assert json.loads(bad_img.stdout)["error"]["code"] == "invalid_arguments"

    bad_patch = _raw_fake_call(
        state_path,
        ["works", "draft", "w_demo", "--kind", "patch", "--based-on", "2"],
        {"edits": [], "idempotencyKey": "nope"},
    )
    assert bad_patch.returncode == 2
    assert json.loads(bad_patch.stdout)["error"]["code"] == "invalid_arguments"

    bad_new = _raw_fake_call(state_path, ["works", "new"], {"title": "x", "extra": 1})
    assert bad_new.returncode == 2
    assert json.loads(bad_new.stdout)["error"]["code"] == "invalid_arguments"

    # 不支持的图片格式在本地拒收
    bmp_path = tmp_path / "bad.bmp"
    Image.new("RGB", (64, 64), (10, 20, 30)).save(bmp_path, format="BMP")
    with pytest.raises(ValueError):
        port.add_ref("w_demo", {"kind": "image", "path": bmp_path})


def test_create_calls_new_then_draft_and_handoff_works(tmp_path: Path):
    port, state_path = _make_port(tmp_path)
    secret_title = "新作品秘密标题_NEW777"
    created = port.create(secret_title, ["第一段_C1", "第二段_C2"])
    assert created["work"]
    assert created["version"] == 2
    assert len(created["segments"]) == 2
    assert [s["text"] for s in created["segments"]] == ["第一段_C1", "第二段_C2"]
    assert created["openUrl"] is None

    ho = port.handoff(created["work"])
    assert ho["work"] == created["work"]
    assert ho["version"] == 2
    assert ho["state"] == "accepted"

    state = fake.read_state(state_path)
    verbs = [c["argv"][2:4] for c in state["calls"]]
    assert verbs[:3] == [["accounts", "list"], ["works", "new"], ["works", "draft"]]
    for call in state["calls"]:
        assert secret_title not in " ".join(call["argv"])


def test_error_away_denied_foreign_timeout_and_unreadable(tmp_path: Path):
    with pytest.raises(DeskAway):
        DeskPort(["/definitely/missing/mediapilot-bin-xyz"]).show("w_demo")
    with pytest.raises(DeskAway):
        DeskPort([sys.executable, "-m", "nonexistent_mediapilot_xyz_999"]).show("w_demo")

    away_port, _ = _make_port(tmp_path / "away", mode="away")
    with pytest.raises(DeskAway) as a_exc:
        away_port.show("w_demo")
    assert a_exc.value.retry == "later"

    pid_file = tmp_path / "timeout_child.pid"
    slow_port, _ = _make_port(
        tmp_path / "timeout",
        timeout=0.5,
        mode="timeout",
        sleepSeconds=10.0,
        pidFile=str(pid_file),
    )
    t0 = time.monotonic()
    with pytest.raises(DeskAway) as t_exc:
        slow_port.show("w_demo")
    assert time.monotonic() - t0 < 3.0
    assert t_exc.value.code == "timeout"
    pid = int(pid_file.read_text(encoding="utf-8").strip())
    deadline = time.monotonic() + 2.0
    while _pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _pid_alive(pid)

    denied_port, _ = _make_port(tmp_path / "denied", mode="denied")
    with pytest.raises(DeskDenied):
        denied_port.show("w_demo")

    foreign_port, _ = _make_port(tmp_path / "foreign", mode="foreign")
    with pytest.raises(DeskForeign) as f_exc:
        foreign_port.show("w_demo")
    assert "这篇没有交到这台电脑" in f_exc.value.say


@pytest.mark.parametrize(
    "mode",
    ["bad_json", "missing_ok", "missing_version", "dup_segment_id", "empty_segment_id"],
)
def test_error_unreadable_never_returns_empty_draft(tmp_path: Path, mode: str):
    port, _ = _make_port(tmp_path / mode, mode=mode)
    with pytest.raises(DeskUnreadable):
        port.show("w_demo")


def test_small_image_reencoded_strips_gps_exif_and_accepts_heic(tmp_path: Path):
    import base64
    import io

    # Small JPEG carrying GPS EXIF metadata
    exif = Image.Exif()
    gps_ifd = {
        1: "N",
        2: (31.0, 14.0, 0.0),
        3: "E",
        4: (121.0, 28.0, 0.0),
    }
    exif[34853] = gps_ifd
    img = Image.new("RGB", (64, 64), (30, 90, 180))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    orig_bytes = buf.getvalue()
    with Image.open(io.BytesIO(orig_bytes)) as check:
        assert 34853 in check.getexif(), "夹具应带 GPS EXIF"

    payload = dp._prepare_image_thumbnail({"kind": "image", "dataBytes": orig_bytes, "title": "小图"})
    out_bytes = base64.b64decode(payload["dataBase64"])
    assert out_bytes != orig_bytes
    assert payload["mimeType"] == "image/jpeg"
    with Image.open(io.BytesIO(out_bytes)) as cleaned:
        cleaned_exif = cleaned.getexif()
        assert 34853 not in cleaned_exif
        assert len(cleaned_exif) == 0

    # HEIC image should be accepted via pillow-heif and re-encoded without EXIF
    pillow_heif = pytest.importorskip("pillow_heif")
    pillow_heif.register_heif_opener()
    heic_path = tmp_path / "photo.heic"
    heif_file = pillow_heif.from_pillow(img)
    heif_file.save(str(heic_path))
    heic_payload = dp._prepare_image_thumbnail({"kind": "image", "path": heic_path, "title": "heic"})
    assert heic_payload["mimeType"] in ("image/jpeg", "image/png", "image/webp")
    heic_out = base64.b64decode(heic_payload["dataBase64"])
    assert heic_out != heic_path.read_bytes()
    with Image.open(io.BytesIO(heic_out)) as opened_out:
        assert len(opened_out.getexif()) == 0


def test_fake_desk_rejects_unknown_after_and_unknown_id(tmp_path: Path):
    _, state_path = _make_port(tmp_path)

    bad_after = _raw_fake_call(
        state_path,
        ["works", "draft", "w_demo", "--kind", "patch"],
        {"version": 1, "edits": [{"after": "p_does_not_exist", "text": "插段"}]},
    )
    assert bad_after.returncode == 2
    assert json.loads(bad_after.stdout)["error"]["code"] == "invalid_arguments"

    bad_edit_id = _raw_fake_call(
        state_path,
        ["works", "draft", "w_demo", "--kind", "patch"],
        {"version": 1, "edits": [{"id": "p_does_not_exist", "text": "改字"}]},
    )
    assert bad_edit_id.returncode == 2
    assert json.loads(bad_edit_id.stdout)["error"]["code"] == "invalid_arguments"

    bad_drop_id = _raw_fake_call(
        state_path,
        ["works", "draft", "w_demo", "--kind", "patch"],
        {"version": 1, "edits": [{"id": "p_does_not_exist", "drop": True}]},
    )
    assert bad_drop_id.returncode == 2
    assert json.loads(bad_drop_id.stdout)["error"]["code"] == "invalid_arguments"


def _sample_footage_payload(trip_id: str = "0a1b2c3d4e5f6071") -> dict:
    return {
        "tripId": trip_id,
        "title": "周末两场短跑",
        "clips": [
            {
                "fingerprint": "a" * 64,
                "displayName": "看台短跑甲",
                "durationMs": 35700,
                "orientation": "横屏",
                "people": "我",
                "derivedFrom": None,
                "lines": [
                    {
                        "lineId": "b" * 32,
                        "kind": "visual",
                        "startMs": 1000,
                        "endMs": 5000,
                        "text": "人从镜头前跑过",
                        "shot": "近景",
                        "bestMs": 3200,
                        "authoredBy": "human",
                        "contentDigest": "c" * 32,
                    },
                    {
                        "lineId": "d" * 32,
                        "kind": "speech",
                        "startMs": 6000,
                        "endMs": 8000,
                        "text": "接下来去休息",
                        "shot": "",
                        "bestMs": None,
                        "authoredBy": "ai",
                        "contentDigest": "e" * 32,
                    },
                ],
            }
        ],
    }


def test_footage_state_capability_and_ttl_caches_and_states(tmp_path: Path, monkeypatch):
    from tests.test_trip_text_send import make_fake_footage_cli, read_fake_cli_state, update_fake_cli_state

    dp.clear_footage_caches()
    try:
        # 1. Missing binary -> unsupported
        assert DeskPort(["/definitely/missing/mediapilot-xyz"]).footage_state() == "unsupported"

        # 2. Old CLI without --json or without footage_text_v1 -> unsupported
        cmd_old, _, _ = make_fake_footage_cli(tmp_path / "old_text", versionMode="old_text")
        assert DeskPort(cmd_old).footage_state() == "unsupported"

        cmd_badflag, _, _ = make_fake_footage_cli(tmp_path / "bad_flag", versionMode="bad_flag")
        assert DeskPort(cmd_badflag).footage_state() == "unsupported"

        cmd_nocap, _, _ = make_fake_footage_cli(tmp_path / "no_cap", versionMode="no_cap")
        assert DeskPort(cmd_nocap).footage_state() == "unsupported"

        # 3. Supported CLI: capability cached by file path+mtime; state cached for 60s.
        fake_now = [1000.0]
        monkeypatch.setattr(dp.time, "monotonic", lambda: fake_now[0])

        cmd, st_path, script_path = make_fake_footage_cli(tmp_path / "ok_cli")
        port = DeskPort(cmd)
        assert port.footage_state() == "ready"
        calls1 = read_fake_cli_state(st_path)["calls"]
        assert [c["argv"] for c in calls1] == [["--version", "--json"], ["footage", "list", "--json"]]

        # Within 60s -> cached, zero new processes!
        fake_now[0] += 30.0
        assert port.footage_state() == "ready"
        assert len(read_fake_cli_state(st_path)["calls"]) == 2

        # After 60s -> re-checks footage list, STILL reuses cached --version --json!
        fake_now[0] += 35.0
        update_fake_cli_state(st_path, listMode="unlinked")
        assert port.footage_state() == "unlinked"
        calls3 = read_fake_cli_state(st_path)["calls"]
        assert [c["argv"] for c in calls3] == [
            ["--version", "--json"],
            ["footage", "list", "--json"],
            ["footage", "list", "--json"],
        ]

        # unlinked only caches for 5 seconds: cached at +3s, re-checked at +6s!
        fake_now[0] += 3.0
        assert port.footage_state() == "unlinked"
        assert len(read_fake_cli_state(st_path)["calls"]) == 3
        fake_now[0] += 3.0
        update_fake_cli_state(st_path, listMode="offline")
        assert port.footage_state() == "offline"
        assert len(read_fake_cli_state(st_path)["calls"]) == 4

        # offline only caches for 5 seconds too: cached at +3s, re-checked at +6s!
        fake_now[0] += 3.0
        assert port.footage_state() == "offline"
        assert len(read_fake_cli_state(st_path)["calls"]) == 4
        fake_now[0] += 3.0
        update_fake_cli_state(st_path, listMode="ok")
        assert port.footage_state() == "ready"
        assert len(read_fake_cli_state(st_path)["calls"]) == 5

        # Touching CLI script changes mtime -> re-probes --version --json!
        st = script_path.stat()
        os.utime(script_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        update_fake_cli_state(st_path, listMode="offline")
        assert port.footage_state() == "offline"
        calls4 = read_fake_cli_state(st_path)["calls"]
        assert calls4[-2]["argv"] == ["--version", "--json"]
        assert calls4[-1]["argv"] == ["footage", "list", "--json"]

        # Server doesn't know footage list -> unsupported (cached 60s)
        fake_now[0] += 6.0
        update_fake_cli_state(st_path, listMode="unsupported")
        assert port.footage_state() == "unsupported"
        calls_u = len(read_fake_cli_state(st_path)["calls"])
        fake_now[0] += 30.0
        assert port.footage_state() == "unsupported"
        assert len(read_fake_cli_state(st_path)["calls"]) == calls_u
    finally:
        dp.clear_footage_caches()


def test_footage_send_withdraw_timeout_and_errors(tmp_path: Path):
    from tests.test_trip_text_send import make_fake_footage_cli, read_fake_cli_state, update_fake_cli_state

    dp.clear_footage_caches()
    try:
        cmd, st_path, _ = make_fake_footage_cli(tmp_path / "send_cli")
        port = DeskPort(cmd)
        payload = _sample_footage_payload()

        # Created -> unchanged -> replaced
        r1 = port.footage_send(payload)
        assert r1["state"] == "done" and r1["receipt"]["result"] == "created" and r1["receipt"]["revision"] == 1
        r2 = port.footage_send(payload)
        assert r2["receipt"]["result"] == "unchanged" and r2["receipt"]["revision"] == 1
        p2 = _sample_footage_payload()
        p2["title"] = "改过标题的一趟"
        r3 = port.footage_send(p2)
        assert r3["receipt"]["result"] == "replaced" and r3["receipt"]["revision"] == 2

        # Body stays on stdin, never in argv
        for call in read_fake_cli_state(st_path)["calls"]:
            joined = " ".join(call["argv"])
            assert "人从镜头前跑过" not in joined
            assert "改过标题的一趟" not in joined

        # Withdraw succeeds, and second withdraw (alreadyWithdrawn=True) also succeeds
        w1 = port.footage_withdraw(payload["tripId"])
        assert w1 == {"state": "done", "alreadyWithdrawn": False}
        w2 = port.footage_withdraw(payload["tripId"])
        assert w2 == {"state": "done", "alreadyWithdrawn": True}

        # Withdraw when server returns trip_not_found still succeeds
        update_fake_cli_state(st_path, withdrawMode="not_found")
        assert port.footage_withdraw(payload["tripId"]) == {"state": "done", "alreadyWithdrawn": True}

        # Refused error preserves Chinese say
        update_fake_cli_state(st_path, sendMode="refused_other_computer")
        with pytest.raises(dp.DeskRefused) as ref_exc:
            port.footage_send(payload)
        assert "另一台电脑" in ref_exc.value.say

        # footage_studio_required -> DeskDenied
        update_fake_cli_state(st_path, sendMode="studio_required")
        with pytest.raises(DeskDenied):
            port.footage_send(payload)

        # Definite failure envelope -> DeskFailed (distinct from DeskUnreadable)
        update_fake_cli_state(st_path, sendMode="server_error")
        with pytest.raises(dp.DeskFailed):
            port.footage_send(payload)

        # Malformed JSON -> DeskUnreadable (uncertain outcome)
        update_fake_cli_state(st_path, sendMode="bad_json")
        with pytest.raises(DeskUnreadable):
            port.footage_send(payload)

        # Timeout with child process killed & footage show verification
        pid_file = tmp_path / "footage_timeout.pid"
        cmd_to, st_to, _ = make_fake_footage_cli(
            tmp_path / "timeout_cli",
            sendMode="timeout_landed",
            sleepSeconds=10.0,
            pidFile=str(pid_file),
        )
        fast_port = DeskPort(cmd_to, timeout=0.5)
        t0 = time.monotonic()
        landed = fast_port.footage_send(payload)
        assert time.monotonic() - t0 < 4.0
        assert landed["state"] == "done" and landed["receipt"]["clipCount"] == 1
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        deadline = time.monotonic() + 2.0
        while _pid_alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _pid_alive(pid)

        # Timeout where content does NOT match -> DeskUnreadable (never treated as not-sent or success)
        p_diff = _sample_footage_payload()
        p_diff["title"] = "还没落盘的新标题"
        update_fake_cli_state(st_to, sendMode="timeout_unlanded")
        with pytest.raises(DeskUnreadable):
            fast_port.footage_send(p_diff)
    finally:
        dp.clear_footage_caches()


def _make_scripted_port(tmp_path: Path, responses: list[tuple[int, dict]]) -> DeskPort:
    queue_path = tmp_path / "scripted_queue.json"
    queue_path.write_text(
        json.dumps([{"rc": rc, "env": env} for rc, env in responses], ensure_ascii=False),
        encoding="utf-8",
    )
    script_path = tmp_path / "scripted_cli.py"
    script_path.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "qpath = Path(sys.argv[1])\n"
        "items = json.loads(qpath.read_text(encoding='utf-8'))\n"
        "item = items.pop(0)\n"
        "qpath.write_text(json.dumps(items, ensure_ascii=False), encoding='utf-8')\n"
        "print(json.dumps(item['env'], ensure_ascii=False))\n"
        "sys.exit(int(item['rc']))\n",
        encoding="utf-8",
    )
    return DeskPort([sys.executable, str(script_path), str(queue_path)])


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (0, 0),
        (1, 1),
        (42, 42),
        ("0", 0),
        ("1", 1),
        ("10", 10),
        ("42", 42),
    ],
)
def test_validate_version_accepts_nonneg_int_and_canonical_digit_text(raw, expected: int):
    result = dp._validate_version(raw)
    assert result == expected
    assert type(result) is int


@pytest.mark.parametrize(
    "bad_value",
    [
        True,
        False,
        -1,
        "-1",
        1.0,
        1.5,
        "1.0",
        "1.5",
        "",
        " ",
        " 1",
        "1 ",
        " 1 ",
        "1\n",
        "01",
        "00",
        "007",
        "1a",
        "+1",
        "1_0",
        "a1",
        "１",
        "١",
        "²",
        None,
        [],
        {},
        "9" * 5000,
    ],
)
def test_validate_version_rejects_bad_values(bad_value):
    with pytest.raises(DeskUnreadable) as exc_info:
        dp._validate_version(bad_value)
    assert exc_info.value.code == "invalid_version"


def test_works_text_version_wire_shapes_for_show_save_create_handoff_and_conflict(tmp_path: Path):
    base_segments = [
        {"id": "p_111111111111", "text": "第一段台词"},
        {"id": "p_222222222222", "text": "第二段台词"},
    ]
    edited_segments = [
        {"id": "p_111111111111", "text": "第一段台词"},
        {"id": "p_222222222222", "text": "改后的第二段"},
        {"id": "p_333333333333", "text": "新增第三段"},
    ]

    responses: list[tuple[int, dict]] = [
        # 1. show: top-level version as text, versions[].version as int
        (
            0,
            {
                "ok": True,
                "data": {
                    "version": "2",
                    "copyText": "第一段台词\n第二段台词",
                    "segments": base_segments,
                    "versions": [
                        {
                            "version": 2,
                            "at": "2026-12-27T01:00:00+00:00",
                            "editSource": "studio",
                            "editSourceName": None,
                            "what": "改了几段",
                            "isFinal": False,
                        },
                        {
                            "version": 1,
                            "at": "2026-12-27T00:00:00+00:00",
                            "editSource": "planning_desk",
                            "editSourceName": None,
                            "what": "初稿",
                            "isFinal": True,
                        },
                    ],
                    "refs": [],
                    "openUrl": "/works/w_demo",
                    "nods": [],
                },
                "next": [],
                "waiting": None,
                "cost": None,
            },
        ),
        # 2. show with explicit text finalVersion (_validate_optional_version)
        (
            0,
            {
                "ok": True,
                "data": {
                    "version": "2",
                    "finalVersion": "1",
                    "copyText": "第一段台词\n第二段台词",
                    "segments": base_segments,
                    "versions": [],
                    "refs": [],
                    "openUrl": "/works/w_demo",
                    "nods": [],
                },
                "next": [],
                "waiting": None,
                "cost": None,
            },
        ),
        # 3. save (works draft --kind patch): top-level version as text
        (
            0,
            {
                "ok": True,
                "data": {
                    "version": "3",
                    "segments": edited_segments,
                    "added": [{"index": 1, "id": "p_333333333333"}],
                    "unchanged": False,
                },
                "next": [],
                "waiting": None,
                "cost": None,
            },
        ),
        # 4. save conflict (version_changed): current_version as text
        (
            5,
            {
                "ok": False,
                "error": {"code": "version_changed", "say": "有几段文字已经被改过", "retry": "reread"},
                "data": {
                    "conflicts": [
                        {
                            "id": "p_222222222222",
                            "base_text": "第二段台词",
                            "current_text": "线上改过的第二段",
                            "incoming_text": "重试前的新第二段",
                        }
                    ],
                    "current_segments": [
                        {"id": "p_111111111111", "text": "第一段台词"},
                        {"id": "p_222222222222", "text": "线上改过的第二段"},
                    ],
                    "current_version": "4",
                },
                "next": [],
                "waiting": None,
                "cost": None,
            },
        ),
        # 5. retry save after conflict: top-level version as text
        (
            0,
            {
                "ok": True,
                "data": {
                    "version": "5",
                    "segments": [
                        {"id": "p_111111111111", "text": "第一段台词"},
                        {"id": "p_222222222222", "text": "重试后保存的第二段"},
                    ],
                    "added": [],
                    "unchanged": False,
                },
                "next": [],
                "waiting": None,
                "cost": None,
            },
        ),
        # 6a. create accounts list
        (
            0,
            {
                "ok": True,
                "data": {"items": [{"publicAccountId": "acct_1"}], "next_cursor": None},
                "next": [],
                "waiting": None,
                "cost": None,
            },
        ),
        # 6. create step 1 (works new): top-level version as text
        (
            0,
            {
                "ok": True,
                "data": {
                    "id": "w_new_1",
                    "version": "1",
                    "state": "draft",
                },
                "next": [],
                "waiting": None,
                "cost": None,
            },
        ),
        # 7. create step 2 (works draft --kind patch): top-level version as text
        (
            0,
            {
                "ok": True,
                "data": {
                    "version": "2",
                    "segments": base_segments,
                    "added": [
                        {"index": 0, "id": "p_111111111111"},
                        {"index": 1, "id": "p_222222222222"},
                    ],
                    "unchanged": False,
                },
                "next": [],
                "waiting": None,
                "cost": None,
            },
        ),
        # 8a. create empty accounts list
        (
            0,
            {
                "ok": True,
                "data": {"items": [{"publicAccountId": "acct_1"}], "next_cursor": None},
                "next": [],
                "waiting": None,
                "cost": None,
            },
        ),
        # 8. create empty segments with "0" version text
        (
            0,
            {
                "ok": True,
                "data": {
                    "id": "w_empty_1",
                    "version": "0",
                    "state": "draft",
                },
                "next": [],
                "waiting": None,
                "cost": None,
            },
        ),
        # 9. handoff: top-level version and finalVersion as text
        (
            0,
            {
                "ok": True,
                "data": {
                    "version": "2",
                    "finalVersion": "2",
                },
                "next": [],
                "waiting": None,
                "cost": None,
            },
        ),
    ]

    port = _make_scripted_port(tmp_path, responses)

    shown = port.show("w_demo")
    assert shown["version"] == 2
    assert type(shown["version"]) is int
    assert [v["version"] for v in shown["versions"]] == [2, 1]
    assert all(type(v["version"]) is int for v in shown["versions"])
    assert shown["finalVersion"] == 1
    assert type(shown["finalVersion"]) is int

    shown_final = port.show("w_demo")
    assert shown_final["version"] == 2
    assert shown_final["finalVersion"] == 1
    assert type(shown_final["finalVersion"]) is int

    saved = port.save(
        "w_demo",
        2,
        [
            {"id": "p_222222222222", "text": "改后的第二段"},
            {"after": "p_222222222222", "text": "新增第三段"},
        ],
    )
    assert saved["version"] == 3
    assert type(saved["version"]) is int
    assert saved["unchanged"] is False
    assert saved["added"] == [{"index": 1, "id": "p_333333333333"}]

    with pytest.raises(DeskChanged) as conflict_exc:
        port.save("w_demo", 3, [{"id": "p_222222222222", "text": "重试前的新第二段"}])
    assert conflict_exc.value.current_version == 4
    assert type(conflict_exc.value.current_version) is int

    retried = port.save("w_demo", 4, [{"id": "p_222222222222", "text": "重试后保存的第二段"}])
    assert retried["version"] == 5
    assert type(retried["version"]) is int

    created = port.create("新稿", ["第一段台词", "第二段台词"])
    assert created["work"] == "w_new_1"
    assert created["version"] == 2
    assert type(created["version"]) is int
    assert [s["text"] for s in created["segments"]] == ["第一段台词", "第二段台词"]

    created_empty = port.create("空稿", [])
    assert created_empty["work"] == "w_empty_1"
    assert created_empty["version"] == 0
    assert type(created_empty["version"]) is int
    assert created_empty["segments"] == []

    ho = port.handoff("w_demo")
    assert ho["version"] == 2
    assert type(ho["version"]) is int
    assert ho["finalVersion"] == 2
    assert type(ho["finalVersion"]) is int


@pytest.mark.parametrize(
    ("action", "data"),
    [
        ("show", {"version": "01", "segments": [], "versions": [], "refs": [], "nods": []}),
        ("show", {"version": "1a", "segments": [], "versions": [], "refs": [], "nods": []}),
        ("show", {"version": "", "segments": [], "versions": [], "refs": [], "nods": []}),
        ("show", {"version": True, "segments": [], "versions": [], "refs": [], "nods": []}),
        ("show", {"version": "1", "segments": [], "versions": [{"version": "01"}], "refs": [], "nods": []}),
        ("save", {"version": "1 ", "segments": [], "added": [], "unchanged": False}),
        ("create", {"id": "w_bad", "version": "-1"}),
        ("handoff", {"version": "1.0"}),
    ],
)
def test_works_rejects_bad_text_version_through_port_entries(tmp_path: Path, action: str, data: dict):
    queue: list[tuple[int, dict]] = []
    if action == "create":
        queue.append((
            0,
            {
                "ok": True,
                "data": {"items": [{"publicAccountId": "acct_1"}], "next_cursor": None},
                "next": [],
                "waiting": None,
                "cost": None,
            },
        ))
    queue.append((0, {"ok": True, "data": data, "next": [], "waiting": None, "cost": None}))
    port = _make_scripted_port(tmp_path, queue)
    with pytest.raises(DeskUnreadable) as exc_info:
        if action == "show":
            port.show("w_demo")
        elif action == "save":
            port.save("w_demo", 1, [{"id": "p_111111111111", "text": "改一句"}])
        elif action == "create":
            port.create("测试", [])
        else:
            port.handoff("w_demo")
    assert exc_info.value.code == "invalid_version"


# ---------------------------------------------------------------------------
# W1: real wire alignment tests
# ---------------------------------------------------------------------------


def test_w1_show_historical_version_uses_creative_revision_and_tolerates_unknown_refs(tmp_path: Path):
    port, state_path = _make_port(tmp_path)
    fake.edit_on_desk(state_path, "w_demo", [{"id": "p_111111111111", "text": "第二版第一段"}])
    fake.edit_on_desk(state_path, "w_demo", [{"id": "p_111111111111", "text": "第三版第一段"}])

    latest = port.show("w_demo")
    assert latest["version"] == 3
    hist2 = port.show("w_demo", version=2)
    assert hist2["version"] == 2
    assert hist2["segments"][0]["text"] == "第二版第一段"

    # Unrecognized ref entries in `refs` must not prevent reading the whole script
    weird_dir = tmp_path / "weird_refs"
    weird_dir.mkdir()
    scripted = _make_scripted_port(
        weird_dir,
        [(
            0,
            {
                "ok": True,
                "data": {
                    "publicSessionId": "session_weird_refs",
                    "version": "1",
                    "creativeRevision": "2",
                    "copyText": "正文一段",
                    "segments": [{"id": "p_111111111111", "text": "正文一段"}],
                    "versions": [],
                    "refs": [
                        {"id": "ref_ok", "kind": "image", "title": "图一", "note": None, "url": None},
                        {"publicSourceId": "src_2", "category": "context", "displayName": "素材二"},
                        {"unexpected": "no_id_here"},
                        "not_a_dict",
                    ],
                    "openUrl": None,
                    "nods": [],
                },
                "next": [],
                "waiting": None,
                "cost": None,
            },
        )],
    )
    shown_weird = scripted.show("session_weird_refs")
    assert shown_weird["version"] == 2
    assert shown_weird["refsError"] is None
    assert [r["id"] for r in shown_weird["refs"]] == ["ref_ok", "src_2"]
    assert dp._validate_refs([{"unrecognized": True}]) == (None, "参考暂时读不到")


def test_w1_save_uses_based_on_and_conflict_without_conflicts_field(tmp_path: Path):
    port, state_path = _make_port(tmp_path)
    saved = port.save("w_demo", 1, [{"id": "p_222222222222", "text": "改后第二段"}])
    assert saved["version"] == 2

    state = fake.read_state(state_path)
    draft_calls = [c for c in state["calls"] if c["argv"][2:4] == ["works", "draft"]]
    assert len(draft_calls) == 1
    assert "--based-on" in draft_calls[0]["argv"]
    idx = draft_calls[0]["argv"].index("--based-on")
    assert draft_calls[0]["argv"][idx + 1] == "1"
    assert "version" not in draft_calls[0].get("payloadKeys", [])

    # Old version conflict without `conflicts` key must still raise DeskChanged cleanly
    no_conf_port, _ = _make_port(tmp_path / "no_conf", mode="version_changed_no_conflicts")
    with pytest.raises(DeskChanged) as exc_info:
        no_conf_port.save("w_demo", 1, [{"id": "p_222222222222", "text": "冲突测试"}])
    assert exc_info.value.code == "version_changed"
    assert exc_info.value.conflicts == []
    assert exc_info.value.current_version == 1


def test_w1_create_single_account_uses_account_flag_and_public_session_id(tmp_path: Path):
    port, state_path = _make_port(tmp_path)
    created = port.create("单账号新建稿", ["第一段正文", "第二段正文"])
    assert created["work"] == "w_1"
    assert created["version"] == 2
    assert [s["text"] for s in created["segments"]] == ["第一段正文", "第二段正文"]

    calls = fake.read_state(state_path)["calls"]
    verbs = [c["argv"][2:4] for c in calls]
    assert verbs == [["accounts", "list"], ["works", "new"], ["works", "draft"]]
    new_argv = calls[1]["argv"]
    draft_argv = calls[2]["argv"]
    assert new_argv[new_argv.index("--account") + 1] == "acct_demo_1"
    assert draft_argv[draft_argv.index("--account") + 1] == "acct_demo_1"
    assert draft_argv[draft_argv.index("--based-on") + 1] == "1"


def test_w1_create_stops_before_new_on_zero_multiple_or_paginated_accounts(tmp_path: Path):
    p0, s0 = _make_port(tmp_path / "zero", accounts=[])
    with pytest.raises(DeskRefused) as exc0:
        p0.create("零账号", ["一段"])
    assert exc0.value.say == "策划台里还没有账号，先去策划台加一个。"
    assert all(c["argv"][2:4] != ["works", "new"] for c in fake.read_state(s0)["calls"])

    p2, s2 = _make_port(
        tmp_path / "two",
        accounts=[
            {"publicAccountId": "acct_1", "displayName": "号一"},
            {"publicAccountId": "acct_2", "displayName": "号二"},
        ],
    )
    with pytest.raises(DeskRefused) as exc2:
        p2.create("双账号", ["一段"])
    assert exc2.value.say == "策划台里有 2 个账号，分不清放到哪个。先在策划台建好这篇，再到这里写。"
    assert all(c["argv"][2:4] != ["works", "new"] for c in fake.read_state(s2)["calls"])

    pp, sp = _make_port(
        tmp_path / "paged",
        accounts=[{"publicAccountId": "acct_1", "displayName": "号一"}],
        accountsNextCursor="cursor_page_2",
    )
    with pytest.raises(DeskRefused) as excp:
        pp.create("分页多账号", ["一段"])
    assert "分不清放到哪个" in excp.value.say
    assert all(c["argv"][2:4] != ["works", "new"] for c in fake.read_state(sp)["calls"])


def test_w1_create_accounts_list_error_propagates_reason_not_no_account(tmp_path: Path):
    port, state_path = _make_port(
        tmp_path / "acct_err",
        accountsError={"code": "retry_later", "say": "账号服务暂时连不上，请稍后再试", "retry": "later", "exit_code": 5},
    )
    with pytest.raises(DeskAway) as exc_info:
        port.create("账号列表报错", ["一段"])
    assert "还没有账号" not in exc_info.value.say
    assert "账号服务暂时连不上" in exc_info.value.say
    assert all(c["argv"][2:4] != ["works", "new"] for c in fake.read_state(state_path)["calls"])


def test_w1_create_request_ref_separates_same_title_and_dedups_retry(tmp_path: Path):
    port, state_path = _make_port(tmp_path)
    first = port.create("同名项目", [], request_ref="a" * 32)
    retry_first = port.create("同名项目", [], request_ref="a" * 32)
    second = port.create("同名项目", [], request_ref="b" * 32)

    assert first["work"] == retry_first["work"]
    assert second["work"] != first["work"]

    new_calls = [c for c in fake.read_state(state_path)["calls"] if c["argv"][2:4] == ["works", "new"]]
    assert new_calls
    for call in new_calls:
        assert set(call["payloadKeys"]) == {"title", "requestRef"}
        assert "request_ref" not in call["payloadKeys"]

    bad_snake = _raw_fake_call(
        state_path,
        ["works", "new", "--account", "acct_demo_1"],
        {"title": "同名项目", "request_ref": "ref_bad"},
    )
    assert bad_snake.returncode == 2
    assert json.loads(bad_snake.stdout)["error"]["code"] == "invalid_arguments"
    bad_ref = _raw_fake_call(state_path, ["works", "new", "--account", "acct_demo_1"],
                             {"title": "同名项目", "requestRef": "ref_proj_a"})
    assert bad_ref.returncode == 2
    assert json.loads(bad_ref.stdout)["error"]["code"] == "invalid_arguments"


def test_w1_create_title_replaces_newlines_and_control_chars_and_strips(tmp_path: Path):
    port, state_path = _make_port(tmp_path)
    created = port.create("  第一行\n第二行\r\n\t\x00第三行\x1f  ", [])
    sent_title = fake.read_state(state_path)["works"][created["work"]]["title"]
    assert sent_title == "第一行 第二行    第三行"
    assert "\n" not in sent_title
    assert "\r" not in sent_title
    assert "\x00" not in sent_title
    assert "\x1f" not in sent_title


def test_w1_create_title_truncates_to_200_chars(tmp_path: Path):
    port, state_path = _make_port(tmp_path)
    long_title = "甲" * 180 + "乙" * 50
    created = port.create(long_title, [])
    sent_title = fake.read_state(state_path)["works"][created["work"]]["title"]
    assert len(sent_title) == 200
    assert sent_title == long_title[:200]


def test_w1_create_title_empty_becomes_unnamed(tmp_path: Path):
    port, state_path = _make_port(tmp_path)
    c1 = port.create("", [], request_ref="c" * 32)
    c2 = port.create("   \n\r\t\x00\x0b  ", [], request_ref="d" * 32)
    works = fake.read_state(state_path)["works"]
    assert works[c1["work"]]["title"] == "未命名稿子"
    assert works[c2["work"]]["title"] == "未命名稿子"


def test_w1_revise_reads_candidate_revision_and_rejects_missing_target_before_paid_call(tmp_path: Path):
    port, state_path = _make_port(tmp_path, askPolicy="auto")
    # Missing target segment must fail BEFORE calling paid `works draft --kind revise`
    with pytest.raises(DeskRefused):
        port.revise("w_demo", 1, "改一下", ["p_not_exist_999"], by_hand=True)
    calls_after_err = fake.read_state(state_path)["calls"]
    assert not any(c["argv"][2:4] == ["works", "draft"] and "--kind" in c["argv"] and "revise" in c["argv"] for c in calls_after_err)

    res = port.revise("w_demo", 1, "更口语化一点", ["p_222222222222"], by_hand=True)
    assert res["state"] == "done"
    assert res["actualCny"] == "0.02"
    assert res["dailySpentCny"] == "0.36"
    assert res["dailyCapCny"] == "5.00"
    assert len(res["items"]) == 3
    by_id = {it["id"]: it["text"] for it in res["items"]}
    assert "更口语化一点" in by_id["p_222222222222"]
    assert by_id["p_111111111111"] == "断更一个月，我以为是懒。"

    # Check revise call args & payload keys
    revise_calls = [c for c in fake.read_state(state_path)["calls"] if c["argv"][2:4] == ["works", "draft"] and "revise" in c["argv"]]
    assert len(revise_calls) == 1
    assert "--based-on" in revise_calls[0]["argv"]
    assert set(revise_calls[0]["payloadKeys"]) == {"instruction", "studioUserClicked"}


def test_w1_revise_candidate_readback_fails_three_times_never_retries_paid_call_and_keeps_cost(tmp_path: Path):
    port, state_path = _make_port(tmp_path / "fail3", askPolicy="auto", candidateShowFailRemaining=3)
    res = port.revise("w_demo", 1, "改写第二段", ["p_222222222222"], by_hand=True)
    assert res["state"] == "failed"
    assert res["reply"] == "AI 改好了，正文暂时没读回来。候选留在策划台，打开就能看。"
    assert res["actualCny"] == "0.02"
    assert res["dailySpentCny"] == "0.36"

    calls = fake.read_state(state_path)["calls"]
    revise_calls = [c for c in calls if c["argv"][2:4] == ["works", "draft"] and "revise" in c["argv"]]
    cand_show_calls = [c for c in calls if c["argv"][2:4] == ["works", "show"] and "--version" in c["argv"] and c["argv"][c["argv"].index("--version") + 1] != "1"]
    assert len(revise_calls) == 1
    assert len(cand_show_calls) == 3

    # Failing twice then succeeding on 3rd attempt returns done with 1 paid call
    port2, state_path2 = _make_port(tmp_path / "fail2", askPolicy="auto", candidateShowFailRemaining=2)
    res2 = port2.revise("w_demo", 1, "改写第二段", ["p_222222222222"], by_hand=True)
    assert res2["state"] == "done"
    assert len(res2["items"]) == 3
    calls2 = fake.read_state(state_path2)["calls"]
    assert len([c for c in calls2 if c["argv"][2:4] == ["works", "draft"] and "revise" in c["argv"]]) == 1


def test_w1_add_ref_link_sends_zero_commands_and_image_reads_public_resource_id(tmp_path: Path):
    port, state_path = _make_port(tmp_path)
    with pytest.raises(DeskUnsupported) as exc_info:
        port.add_ref("w_demo", {"kind": "link", "url": "https://example.invalid/ref", "title": "对标"})
    assert exc_info.value.say == "策划台暂时不能从这里加链接参考，请在策划台里加。"
    assert fake.read_state(state_path)["calls"] == []

    small_png = tmp_path / "small.png"
    Image.new("RGB", (120, 80), (40, 80, 120)).save(small_png, format="PNG")
    img_ref = port.add_ref("w_demo", {"kind": "image", "path": small_png, "title": "光线图", "note": "暖光"})
    assert img_ref["id"].startswith("cr_")
    assert img_ref["kind"] == "image"
    assert img_ref["title"] == "光线图"
    assert img_ref["note"] == "暖光"


def test_w1_handoff_and_quote_real_wire_shapes(tmp_path: Path):
    port, state_path = _make_port(tmp_path)
    q = port.quote("w_demo", "更短一点", ["p_111111111111"], base=1)
    assert q["estimateCny"] == "0.02"
    assert q["dailyCapCny"] == "5.00"
    assert q["dailySpentCny"] == "0.34"
    assert q["autoCostMode"] == "studio_daily_cap"
    quote_calls = [c for c in fake.read_state(state_path)["calls"] if c["argv"][2:4] == ["works", "quote"]]
    assert len(quote_calls) == 1
    assert "--based-on" not in quote_calls[0]["argv"]
    assert set(quote_calls[0]["payloadKeys"]) == {"kind", "instruction"}

    ho = port.handoff("w_demo")
    assert ho["work"] == "w_demo"
    assert ho["state"] == "accepted"
    assert ho["version"] == 1
    assert ho["finalVersion"] == 1

    st = fake.read_state(state_path)
    st["works"]["w_demo"]["productionStatus"] = "running"
    fake.write_state(state_path, st)
    ho_prod = port.handoff("w_demo")
    assert ho_prod["state"] == "running"


def test_w1_revise_invalid_candidate_revision_returns_failed_and_keeps_cost(tmp_path: Path):
    show_ok = (
        0,
        {
            "ok": True,
            "data": {
                "publicSessionId": "session_bad_cand",
                "version": "1",
                "creativeRevision": "1",
                "copyText": "第一段台词",
                "segments": [{"id": "p_111111111111", "text": "第一段台词"}],
                "versions": [],
                "refs": [],
                "openUrl": "https://desk.example/works/session_bad_cand",
                "nods": [],
            },
            "next": [],
            "waiting": None,
            "cost": None,
        },
    )
    revise_bad_rev = (
        0,
        {
            "ok": True,
            "data": {
                "publicSessionId": "session_bad_cand",
                "auto_run": True,
                "candidate": {"candidateRevision": "not-a-number"},
            },
            "next": [],
            "waiting": None,
            "cost": {
                "estimate_cny": "0.03",
                "actual_cny": "0.03",
                "daily_used_cny": "0.37",
                "daily_cap_cny": "5.00",
                "calls": 1,
            },
        },
    )
    port = _make_scripted_port(tmp_path, [show_ok, revise_bad_rev])
    res = port.revise("session_bad_cand", 1, "润色一下", ["p_111111111111"], by_hand=True)
    assert res["state"] == "failed"
    assert res["reply"] == "AI 改好了，正文暂时没读回来。候选留在策划台，打开就能看。"
    assert res["actualCny"] == "0.03"
    assert res["dailySpentCny"] == "0.37"
    assert res["dailyCapCny"] == "5.00"
    assert res["openUrl"] == "https://desk.example/works/session_bad_cand"

    show_no_url = (0, {**show_ok[1], "data": {**show_ok[1]["data"], "openUrl": None}})
    no_url = tmp_path / "no_url"
    no_url.mkdir()
    port = _make_scripted_port(no_url, [show_no_url, revise_bad_rev])
    result = port.revise("session_bad_cand", 1, "润色一下", ["p_111111111111"], by_hand=True)
    assert result["state"] == "failed" and result["actualCny"] == "0.03"
    assert not result["openUrl"] and "打开就能看" not in result["reply"]



def test_w1_revise_done_without_items_or_candidate_revision_returns_failed_and_keeps_cost(tmp_path: Path):
    show_ok = (
        0,
        {
            "ok": True,
            "data": {
                "publicSessionId": "session_empty_cand",
                "version": "1",
                "creativeRevision": "1",
                "copyText": "第一段台词",
                "segments": [{"id": "p_111111111111", "text": "第一段台词"}],
                "versions": [],
                "refs": [],
                "openUrl": "https://desk.example/works/session_empty_cand",
                "nods": [],
            },
            "next": [],
            "waiting": None,
            "cost": None,
        },
    )
    revise_empty_cand = (
        0,
        {
            "ok": True,
            "data": {
                "publicSessionId": "session_empty_cand",
                "state": "done",
                "candidate": {},
            },
            "next": [],
            "waiting": None,
            "cost": {
                "estimate_cny": "0.04",
                "actual_cny": "0.04",
                "daily_used_cny": "0.40",
                "daily_cap_cny": "5.00",
                "calls": 1,
            },
        },
    )
    revise_bad_items_after_charge = (
        0,
        {
            "ok": True,
            "data": {
                "publicSessionId": "session_empty_cand",
                "state": "done",
                "items": "broken_not_a_list",
            },
            "next": [],
            "waiting": None,
            "cost": {
                "estimate_cny": "0.05",
                "actual_cny": "0.05",
                "daily_used_cny": "0.45",
                "daily_cap_cny": "5.00",
                "calls": 1,
            },
        },
    )
    port = _make_scripted_port(tmp_path, [show_ok, revise_empty_cand, show_ok, revise_bad_items_after_charge])

    res1 = port.revise("session_empty_cand", 1, "润色一下", ["p_111111111111"], by_hand=True)
    assert res1["state"] == "failed"
    assert res1["reply"] == "AI 改好了，正文暂时没读回来。候选留在策划台，打开就能看。"
    assert res1["actualCny"] == "0.04"
    assert res1["dailySpentCny"] == "0.40"
    assert res1["openUrl"] == "https://desk.example/works/session_empty_cand"

    res2 = port.revise("session_empty_cand", 1, "再润色", ["p_111111111111"], by_hand=True)
    assert res2["state"] == "failed"
    assert res2["reply"] == "AI 改好了，正文暂时没读回来。候选留在策划台，打开就能看。"
    assert res2["actualCny"] == "0.05"
    assert res2["dailySpentCny"] == "0.45"
    assert res2["openUrl"] == "https://desk.example/works/session_empty_cand"


def test_w1_revise_backfills_open_url_from_initial_show_when_missing(tmp_path: Path):
    port, _ = _make_port(tmp_path / "ok", askPolicy="auto")
    res_ok = port.revise("w_demo", 1, "口语化", ["p_222222222222"], by_hand=True)
    assert res_ok["state"] == "done"
    assert res_ok["openUrl"] == "https://desk.example/works/w_demo"

    port_fail, _ = _make_port(tmp_path / "fail", askPolicy="auto", candidateShowFailRemaining=3)
    res_fail = port_fail.revise("w_demo", 1, "口语化", ["p_222222222222"], by_hand=True)
    assert res_fail["state"] == "failed"
    assert res_fail["reply"] == "AI 改好了，正文暂时没读回来。候选留在策划台，打开就能看。"
    assert res_fail["openUrl"] == "https://desk.example/works/w_demo"
    assert res_fail["actualCny"] == "0.02"


# ---------------------------------------------------------------------------
# C1: writeBackCreationShotFootage & publicSourceId validation
# ---------------------------------------------------------------------------

_WB_PUB_REF = "ftg_" + "a" * 32
_WB_FP1 = "1" * 64
_WB_FP2 = "2" * 64
_WB_SRC1 = f"{_WB_PUB_REF}_{_WB_FP1[:32]}"
_WB_SRC2 = f"{_WB_PUB_REF}_{_WB_FP2[:32]}"
_WB_BIND1 = "bind_shot_0000000001"
_WB_BIND2 = "bind_shot_0000000002"
_WB_TRIP_ID = "0123456789abcdef"


def _make_recording_port(tmp_path: Path, responses: list[tuple[int, dict]]) -> tuple[DeskPort, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    queue_path = tmp_path / "rec_queue.json"
    calls_path = tmp_path / "rec_calls.json"
    queue_path.write_text(
        json.dumps([{"rc": rc, "env": env} for rc, env in responses], ensure_ascii=False),
        encoding="utf-8",
    )
    calls_path.write_text("[]", encoding="utf-8")
    script_path = tmp_path / "rec_cli.py"
    script_path.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "qpath = Path(sys.argv[1])\n"
        "cpath = Path(sys.argv[2])\n"
        "argv = sys.argv[3:]\n"
        "raw_stdin = sys.stdin.read() if '--input' in argv else None\n"
        "calls = json.loads(cpath.read_text(encoding='utf-8'))\n"
        "calls.append({'argv': argv, 'stdin': raw_stdin})\n"
        "cpath.write_text(json.dumps(calls, ensure_ascii=False), encoding='utf-8')\n"
        "items = json.loads(qpath.read_text(encoding='utf-8'))\n"
        "item = items.pop(0)\n"
        "qpath.write_text(json.dumps(items, ensure_ascii=False), encoding='utf-8')\n"
        "print(json.dumps(item['env'], ensure_ascii=False))\n"
        "sys.exit(int(item['rc']))\n",
        encoding="utf-8",
    )
    return DeskPort([sys.executable, str(script_path), str(queue_path), str(calls_path)]), calls_path


def _read_calls(calls_path: Path) -> list[dict]:
    return json.loads(calls_path.read_text(encoding="utf-8"))


def _wb_item(
    ref: str = "plan_ref_1",
    *,
    base_binding_id: str | None = _WB_BIND1,
    public_source_id: str | None = _WB_SRC1,
    start_ms: int = 1000,
    end_ms: int = 3500,
    source: str = "manual",
) -> dict:
    return {
        "planItemRef": ref,
        "baseBindingId": base_binding_id,
        "publicSourceId": public_source_id,
        "startMs": start_ms,
        "endMs": end_ms,
        "source": source,
    }


def _wb_side(
    *,
    public_source_id: str | None = _WB_SRC2,
    title: str | None = "咖啡拉花",
    start_ms: int | None = 500,
    end_ms: int | None = 2500,
    thumb_url: str | None = "/media/api/thumb/1",
    decided_by: str = "person",
    decided_on: str = "web",
    updated_at: str | None = "2026-12-29T10:00:00Z",
) -> dict:
    return {
        "publicSourceId": public_source_id,
        "title": title,
        "startMs": start_ms,
        "endMs": end_ms,
        "thumbUrl": thumb_url,
        "decidedBy": decided_by,
        "decidedOn": decided_on,
        "updatedAt": updated_at,
    }


def _version_ok_env() -> tuple[int, dict]:
    return (
        0,
        {
            "version": "0.5.0",
            "capabilities": ["footage_text_v1"],
        },
    )


def test_writeback_manual_payload_and_replay(tmp_path: Path):
    assert CLI_CONTRACT["commands"]["writeBackCreationShotFootage"] == ("handoff", "draft")
    reply_env = (
        0,
        {
            "ok": True,
            "data": {
                "applied": [{"planItemRef": "plan_ref_1", "footageBindingId": _WB_BIND2}],
                "skipped": [],
                "conflicts": [],
            },
        },
    )
    port, calls_path = _make_recording_port(tmp_path, [reply_env, reply_env])

    items = [_wb_item("plan_ref_1", base_binding_id=None)]
    first = port.write_back_shot_footage("w_demo", "job_123", items, account_id="acct_1")
    second = port.write_back_shot_footage("w_demo", "job_123", items, account_id="acct_1")
    assert first == second == {
        "applied": [{"planItemRef": "plan_ref_1", "footageBindingId": _WB_BIND2}],
        "skipped": [],
        "conflicts": [],
    }

    calls = _read_calls(calls_path)
    assert len(calls) == 2
    for call in calls:
        assert call["argv"] == ["handoff", "draft", "w_demo", "--account", "acct_1", "--input", "-"]
        assert "plan_ref_1" not in " ".join(call["argv"])
        assert _WB_SRC1 not in " ".join(call["argv"])
        parsed = json.loads(call["stdin"])
        assert set(parsed.keys()) == {"handoffJobId", "items"}
        assert parsed["handoffJobId"] == "job_123"
        assert parsed["items"] == items
    # Byte-identical replay payload preserves deterministic idempotency key in mediapilot.
    assert calls[0]["stdin"] == calls[1]["stdin"]

    # Client-side guards must reject auto/mixed/invalid inputs without invoking CLI.
    guard_port, guard_calls_path = _make_recording_port(tmp_path / "guard", [])
    with pytest.raises(DeskRefused) as exc_auto:
        guard_port.write_back_shot_footage("w_demo", "job_123", [_wb_item(source="auto")])
    assert exc_auto.value.code == "manual_source_required"

    with pytest.raises(DeskRefused) as exc_mixed:
        guard_port.write_back_shot_footage(
            "w_demo",
            "job_123",
            [_wb_item("r1", source="manual"), _wb_item("r2", source="auto")],
        )
    assert exc_mixed.value.code == "manual_source_required"

    no_source = _wb_item("r1")
    del no_source["source"]
    with pytest.raises(DeskRefused) as exc_missing_src:
        guard_port.write_back_shot_footage("w_demo", "job_123", [no_source])
    assert exc_missing_src.value.code == "manual_source_required"

    no_base = _wb_item("r1")
    del no_base["baseBindingId"]
    with pytest.raises(DeskUnreadable):
        guard_port.write_back_shot_footage("w_demo", "job_123", [no_base])

    extra_key = _wb_item("r1")
    extra_key["decidedBy"] = "person"
    with pytest.raises(DeskUnreadable):
        guard_port.write_back_shot_footage("w_demo", "job_123", [extra_key])

    with pytest.raises(DeskUnreadable) as exc_dup:
        guard_port.write_back_shot_footage(
            "w_demo",
            "job_123",
            [_wb_item("dup_ref"), _wb_item("dup_ref", start_ms=2000, end_ms=4000)],
        )
    assert exc_dup.value.code == "duplicate_plan_item_ref"

    with pytest.raises(DeskUnreadable) as exc_no_psid:
        guard_port.write_back_shot_footage("w_demo", "job_123", [_wb_item(public_source_id=None)])
    assert exc_no_psid.value.code == "missing_public_source_id"
    assert exc_no_psid.value.say == "还没拿到这段素材的编号"

    with pytest.raises(DeskUnreadable):
        guard_port.write_back_shot_footage("w_demo", "job_123", [_wb_item(start_ms=True, end_ms=2000)])  # type: ignore[arg-type]
    with pytest.raises(DeskUnreadable):
        guard_port.write_back_shot_footage("w_demo", "job_123", [_wb_item(start_ms=2000, end_ms=2000)])

    assert _read_calls(guard_calls_path) == []


def test_writeback_mixed_applied_skipped_conflicts(tmp_path: Path):
    web_with_binding = _wb_side(decided_by="person", decided_on="web")
    web_with_binding["footageBindingId"] = _WB_BIND1
    web_cleared = _wb_side(
        public_source_id=None,
        title=None,
        start_ms=None,
        end_ms=None,
        thumb_url=None,
        decided_by="person",
        decided_on="web",
        updated_at="2026-12-29T10:05:00Z",
    )
    desk_cand = _wb_side(
        public_source_id=_WB_SRC1,
        title="山顶日出",
        start_ms=1000,
        end_ms=3500,
        thumb_url=None,
        decided_by="person",
        decided_on="desk",
        updated_at="2026-12-29T10:06:00Z",
    )
    web_eight_keys = _wb_side(decided_by="ai", decided_on="web")

    mixed_env = (
        0,
        {
            "ok": True,
            "data": {
                "applied": [{"planItemRef": "shot_1", "footageBindingId": _WB_BIND2}],
                "skipped": [{"planItemRef": "shot_2", "reason": "out_of_range"}],
                "conflicts": [
                    {"planItemRef": "shot_3", "web": web_with_binding, "desk": desk_cand},
                    {"planItemRef": "shot_4", "web": web_cleared, "desk": desk_cand},
                ],
            },
        },
    )
    eight_key_env = (
        0,
        {
            "ok": True,
            "data": {
                "applied": [],
                "skipped": [],
                "conflicts": [
                    {"planItemRef": "shot_5", "web": web_eight_keys, "desk": desk_cand},
                ],
            },
        },
    )
    port = _make_scripted_port(tmp_path, [mixed_env, eight_key_env])
    res = port.write_back_shot_footage(
        "w_demo",
        "job_123",
        [
            _wb_item("shot_1"),
            _wb_item("shot_2"),
            _wb_item("shot_3"),
            _wb_item("shot_4", base_binding_id=None),
        ],
    )
    assert res["applied"] == [{"planItemRef": "shot_1", "footageBindingId": _WB_BIND2}]
    assert res["skipped"] == [{"planItemRef": "shot_2", "reason": "out_of_range"}]
    assert len(res["conflicts"]) == 2
    assert res["conflicts"][0]["web"]["footageBindingId"] == _WB_BIND1
    assert res["conflicts"][1]["web"]["publicSourceId"] is None
    assert res["conflicts"][1]["desk"]["thumbUrl"] is None
    assert set(res["conflicts"][1]["desk"].keys()) == {
        "publicSourceId",
        "title",
        "startMs",
        "endMs",
        "thumbUrl",
        "decidedBy",
        "decidedOn",
        "updatedAt",
    }

    res_eight = port.write_back_shot_footage("w_demo", "job_123", [_wb_item("shot_5")])
    assert set(res_eight["conflicts"][0]["web"].keys()) == {
        "publicSourceId",
        "title",
        "startMs",
        "endMs",
        "thumbUrl",
        "decidedBy",
        "decidedOn",
        "updatedAt",
    }


def test_writeback_denied_or_malformed(tmp_path: Path):
    valid_desk = _wb_side(
        public_source_id=_WB_SRC1,
        title="山顶日出",
        start_ms=1000,
        end_ms=3500,
        thumb_url=None,
        decided_by="person",
        decided_on="desk",
        updated_at="2026-12-29T10:06:00Z",
    )
    valid_web = _wb_side()

    cases: list[tuple[tuple[int, dict], type[Exception]]] = [
        ((3, {"ok": False, "error": {"code": "forbidden", "say": "权限已收回"}}), DeskDenied),
        ((5, {"ok": False, "error": {"code": "retry_later", "say": "稍后重试", "retry": "later"}}), DeskAway),
        ((5, {"ok": False, "error": {"code": "result_unknown", "say": "结果待确认", "retry": "reread"}}), DeskUnreadable),
        ((5, {"ok": False, "error": {"code": "foreign_work", "say": "这篇没有交到这台电脑"}}), DeskForeign),
        # Missing top-level key
        ((0, {"ok": True, "data": {"applied": [], "skipped": []}}), DeskUnreadable),
        # Extra top-level key
        ((0, {"ok": True, "data": {"applied": [], "skipped": [], "conflicts": [], "extra": 1}}), DeskUnreadable),
        # Overlapping ref across applied and skipped
        (
            (
                0,
                {
                    "ok": True,
                    "data": {
                        "applied": [{"planItemRef": "s1", "footageBindingId": _WB_BIND1}],
                        "skipped": [{"planItemRef": "s1", "reason": "out_of_range"}],
                        "conflicts": [],
                    },
                },
            ),
            DeskUnreadable,
        ),
        # Missing sent ref
        ((0, {"ok": True, "data": {"applied": [], "skipped": [], "conflicts": []}}), DeskUnreadable),
        # Unexpected ref
        (
            (
                0,
                {
                    "ok": True,
                    "data": {
                        "applied": [{"planItemRef": "other_ref", "footageBindingId": _WB_BIND1}],
                        "skipped": [],
                        "conflicts": [],
                    },
                },
            ),
            DeskUnreadable,
        ),
        # Invalid binding id
        (
            (
                0,
                {
                    "ok": True,
                    "data": {
                        "applied": [{"planItemRef": "s1", "footageBindingId": "bad"}],
                        "skipped": [],
                        "conflicts": [],
                    },
                },
            ),
            DeskUnreadable,
        ),
        # Empty skip reason
        (
            (
                0,
                {
                    "ok": True,
                    "data": {
                        "applied": [],
                        "skipped": [{"planItemRef": "s1", "reason": "  "}],
                        "conflicts": [],
                    },
                },
            ),
            DeskUnreadable,
        ),
        # Desk side extra key
        (
            (
                0,
                {
                    "ok": True,
                    "data": {
                        "applied": [],
                        "skipped": [],
                        "conflicts": [{"planItemRef": "s1", "web": valid_web, "desk": {**valid_desk, "extra": 1}}],
                    },
                },
            ),
            DeskUnreadable,
        ),
        # Desk side wrong decidedOn
        (
            (
                0,
                {
                    "ok": True,
                    "data": {
                        "applied": [],
                        "skipped": [],
                        "conflicts": [{"planItemRef": "s1", "web": valid_web, "desk": {**valid_desk, "decidedOn": "web"}}],
                    },
                },
            ),
            DeskUnreadable,
        ),
        # Web side half-null span
        (
            (
                0,
                {
                    "ok": True,
                    "data": {
                        "applied": [],
                        "skipped": [],
                        "conflicts": [{"planItemRef": "s1", "web": {**valid_web, "startMs": 100, "endMs": None}, "desk": valid_desk}],
                    },
                },
            ),
            DeskUnreadable,
        ),
        # Web side missing key
        (
            (
                0,
                {
                    "ok": True,
                    "data": {
                        "applied": [],
                        "skipped": [],
                        "conflicts": [
                            {
                                "planItemRef": "s1",
                                "web": {k: v for k, v in valid_web.items() if k != "updatedAt"},
                                "desk": valid_desk,
                            }
                        ],
                    },
                },
            ),
            DeskUnreadable,
        ),
    ]

    port = _make_scripted_port(tmp_path, [env for env, _ in cases])
    for _, expected_exc in cases:
        with pytest.raises(expected_exc):
            port.write_back_shot_footage("w_demo", "job_123", [_wb_item("s1")])


def test_writeback_empty_result(tmp_path: Path):
    port, calls_path = _make_recording_port(tmp_path, [])
    result = port.write_back_shot_footage("w_demo", "job_123", [])
    assert result == {"applied": [], "skipped": [], "conflicts": []}
    assert _read_calls(calls_path) == []


def test_public_source_id_requires_unique_trip_and_version(tmp_path: Path):
    dp.clear_footage_caches()

    def _clip(fp: str, *, pub_id: str | None = None, live: bool | None = None) -> dict:
        out: dict = {
            "fingerprint": fp,
            "displayName": "素材",
            "people": None,
            "lines": [],
        }
        if pub_id is not None:
            out["publicSourceId"] = pub_id
        if live is not None:
            out["live"] = live
        return out

    def _show_env(clips: list[dict], *, public_ref: str | None = None, revision: int = 2) -> tuple[int, dict]:
        data: dict = {
            "tripId": _WB_TRIP_ID,
            "title": "海边日落",
            "clips": clips,
            "revision": revision,
            "receivedAt": "2026-12-29T09:00:00Z",
        }
        if public_ref is not None:
            data["publicRef"] = public_ref
        return (0, {"ok": True, "data": data})

    responses = [
        _version_ok_env(),
        _show_env([_clip(_WB_FP1, pub_id=_WB_SRC1, live=True)], revision=2),
        _show_env([_clip(_WB_FP1)], public_ref=_WB_PUB_REF, revision=3),
        _show_env([_clip(_WB_FP1)], revision=2),
        _show_env([_clip(_WB_FP1, pub_id=_WB_SRC1, live=True), _clip(_WB_FP1, pub_id=_WB_SRC1, live=True)], revision=2),
        _show_env([_clip(_WB_FP1, pub_id=_WB_SRC1, live=False), _clip(_WB_FP1, pub_id=_WB_SRC1, live=True)], revision=2),
        _show_env([_clip(_WB_FP1, pub_id=_WB_SRC1, live=True)], revision=1),
        _show_env([_clip(_WB_FP1, pub_id=_WB_SRC2, live=True)], revision=2),
        _show_env([_clip(_WB_FP1, pub_id="ftg_bad")], revision=2),
    ]
    port = _make_scripted_port(tmp_path, responses)

    # 1. Explicit publicSourceId preserved and returned.
    assert port.resolve_public_source_id(_WB_TRIP_ID, _WB_FP1, expected_revision=2) == _WB_SRC1
    # 2. Combined from server-issued 32-hex publicRef + fingerprint[:32].
    assert port.resolve_public_source_id(_WB_TRIP_ID, _WB_FP1, expected_revision=3) == _WB_SRC1
    # 3. Missing both publicSourceId and publicRef -> never fabricate from 16-hex tripId.
    with pytest.raises(DeskUnreadable) as exc_missing:
        port.resolve_public_source_id(_WB_TRIP_ID, _WB_FP1)
    assert exc_missing.value.code == "missing_public_source_id"
    assert exc_missing.value.say == "还没拿到这段素材的编号"
    # 4. Two matching live clips -> ambiguous -> refuse to guess.
    with pytest.raises(DeskUnreadable) as exc_ambig:
        port.resolve_public_source_id(_WB_TRIP_ID, _WB_FP1)
    assert exc_ambig.value.code == "missing_public_source_id"
    assert exc_ambig.value.say == "还没拿到这段素材的编号"
    # 5. Retired copy ignored when exactly one live copy matches.
    assert port.resolve_public_source_id(_WB_TRIP_ID, _WB_FP1) == _WB_SRC1
    # 6. Revision mismatch rejected.
    with pytest.raises(DeskUnreadable) as exc_rev:
        port.resolve_public_source_id(_WB_TRIP_ID, _WB_FP1, expected_revision=2)
    assert exc_rev.value.code == "missing_public_source_id"
    assert exc_rev.value.say == "还没拿到这段素材的编号"
    # 7. publicSourceId fingerprint suffix mismatch rejected in _validate_footage_show.
    with pytest.raises(DeskUnreadable) as exc_mismatch:
        port.resolve_public_source_id(_WB_TRIP_ID, _WB_FP1)
    assert exc_mismatch.value.code == "mismatched_public_source_id"
    # 8. Malformed publicSourceId rejected in _validate_footage_show.
    with pytest.raises(DeskUnreadable) as exc_bad:
        port.resolve_public_source_id(_WB_TRIP_ID, _WB_FP1)
    assert exc_bad.value.code == "invalid_public_source_id"


def test_r329_fix08_footage_show_rejects_missing_trip_id_and_missing_revision(tmp_path: Path):
    dp.clear_footage_caches()
    clip = {
        "fingerprint": _WB_FP1,
        "displayName": "素材",
        "people": None,
        "lines": [],
        "publicSourceId": _WB_SRC1,
        "live": True,
    }
    responses = [
        _version_ok_env(),
        # Missing tripId must NOT be backfilled with expected_trip_id.
        (0, {"ok": True, "data": {"title": "无趟号", "clips": [clip], "revision": 1, "receivedAt": "2026-12-29T09:00:00Z"}}),
        # Missing receipt AND missing revision must NOT default revision to 1.
        (0, {"ok": True, "data": {"tripId": _WB_TRIP_ID, "title": "无修订号", "clips": [clip], "receivedAt": "2026-12-29T09:00:00Z"}}),
    ]
    port = _make_scripted_port(tmp_path, responses)
    with pytest.raises(DeskUnreadable):
        port.resolve_public_source_id(_WB_TRIP_ID, _WB_FP1, expected_revision=1)
    with pytest.raises(DeskUnreadable):
        port.resolve_public_source_id(_WB_TRIP_ID, _WB_FP1, expected_revision=1)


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
    DeskUnreadable,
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
    assert CLI_CONTRACT["commands"]["show"] == ("works", "show")
    assert CLI_CONTRACT["commands"]["patch"] == ("works", "draft")
    assert CLI_CONTRACT["commands"]["quote"] == ("works", "quote")
    assert CLI_CONTRACT["commands"]["revise"] == ("works", "draft")
    assert CLI_CONTRACT["commands"]["add_link_ref"] == ("links", "add")
    assert CLI_CONTRACT["commands"]["add_image_ref"] == ("works", "add")
    assert CLI_CONTRACT["commands"]["create"] == ("works", "new")
    assert CLI_CONTRACT["patch_kind"] == "patch"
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


def test_quote_is_readonly_and_does_not_spend(tmp_path: Path):
    port, _ = _make_port(tmp_path)
    q = port.quote("w_demo", "更口语一点", ["p_222222222222"], base=1)
    assert q["estimateCny"] == "0.02"
    assert q["calls"] == 1
    assert q["dailyCapCny"] == "5.00"
    assert q["dailySpentCny"] == "0.34"
    assert port.quote("w_demo")["dailySpentCny"] == "0.34"


def test_revise_direct_done_has_actual_cny_and_no_invented_field(tmp_path: Path):
    port, state_path = _make_port(tmp_path, askPolicy="auto")
    secret_say = "秘密改稿要求_SAY999"
    res = port.revise("w_demo", 1, secret_say, ["p_222222222222"], by_hand=True)
    assert set(res.keys()) == REVISE_KEYS
    assert "invented" not in res
    assert res["state"] == "done"
    assert res["actualCny"] == "0.02"
    assert res["dailySpentCny"] == "0.36"
    assert len(res["items"]) == 1
    assert set(res["items"][0].keys()) == {"id", "text"}
    assert "invented" not in res["items"][0]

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
    assert len(done["items"]) == 1
    assert "invented" not in done["items"][0]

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

    link_ref = port.add_ref(
        "w_demo",
        {"kind": "link", "title": "对标", "note": "开头不错", "url": "https://example.com/v/1"},
    )
    assert link_ref["kind"] == "link"
    assert link_ref["url"] == "https://example.com/v/1"

    large_png = _write_large_image(tmp_path / "big.png", fmt="PNG", size=(1800, 1200))
    assert large_png.stat().st_size > 256 * 1024
    img_ref = port.add_ref("w_demo", {"kind": "image", "path": large_png})
    assert img_ref["kind"] == "image"
    assert img_ref["id"]
    assert len(port.show("w_demo")["refs"]) == 2

    port.save("w_demo", 1, [{"id": "p_111111111111", "text": "存字检查字段"}])
    created = port.create("新建检查字段", ["甲", "乙"])

    # 校验四种调用发出的字段完全干净、没有多余字段
    state = fake.read_state(state_path)
    keys_by_cmd = [(c["argv"][2:4], set(c["payloadKeys"])) for c in state["calls"] if "payloadKeys" in c]
    assert (["links", "add"], {"url", "work", "title", "note"}) in keys_by_cmd
    # 传图没有 title/note 时不带这两个键，更不带 width/height/sizeBytes/idempotencyKey
    assert (["works", "add"], {"kind", "mimeType", "dataBase64"}) in keys_by_cmd
    assert (["works", "draft"], {"version", "edits"}) in keys_by_cmd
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
        ["works", "draft", "w_demo", "--kind", "patch"],
        {"version": 1, "edits": [], "idempotencyKey": "nope"},
    )
    assert bad_patch.returncode == 2
    assert json.loads(bad_patch.stdout)["error"]["code"] == "invalid_arguments"

    bad_new = _raw_fake_call(state_path, ["works", "new"], {"title": "x", "extra": 1})
    assert bad_new.returncode == 2
    assert json.loads(bad_new.stdout)["error"]["code"] == "invalid_arguments"

    bad_link = _raw_fake_call(state_path, ["links", "add", "https://example.com"], {"url": "https://example.com", "extra": 1})
    assert bad_link.returncode == 2
    assert json.loads(bad_link.stdout)["error"]["code"] == "invalid_arguments"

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
    assert created["openUrl"]

    ho = port.handoff(created["work"])
    assert ho["work"] == created["work"]
    assert ho["version"] == 2

    state = fake.read_state(state_path)
    verbs = [c["argv"][2:4] for c in state["calls"]]
    assert verbs[:2] == [["works", "new"], ["works", "draft"]]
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

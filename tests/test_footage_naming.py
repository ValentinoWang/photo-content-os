"""F02. Only generated pixels, a temporary media root and a local fake reviewer."""
from __future__ import annotations

import base64
import io
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from PIL import Image

from scripts.atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic
from scripts.media import file_sha256, stable_json_hash
from scripts.media_ops import rename_media_file as naming
from studio.desk.registry import Registry
from studio.desk.sessions import issue_session
from studio.inbox_manifest import _cache
from studio.routes import footage

ROOT = Path(__file__).resolve().parents[1]
SCAN = "a" * 64


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path))
    session = issue_session(tmp_path / "desk", "http://127.0.0.1:8765")
    cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
    headers = {"Origin": session.origin, "Host": session.host, "Cookie": cookie}
    calls = []

    def analyze(inputs, execution_id):
        calls.append((execution_id, inputs))
        return {item["assetId"]: dict(
            picture="林间路", facts="路边有树", story="进山", fit="旅行短片", tags=["树林", "空镜"],
            tier="特别好", tierReason="主体清楚", confidence="low" if i == 0 else "high",
            reason="太暗，看不清路口", scene="02 山路",
            segments=[{"description": f"经过第 {s['no']} 座桥"} for s in item["segments"]])
                for i, item in enumerate(inputs)}

    app = SimpleNamespace(footage_vision=SimpleNamespace(analyze=analyze, price=lambda frames: frames * .01))
    ctx = SimpleNamespace(app=app, headers=headers, approval_session=lambda: session, calls=calls)
    registry = Registry()
    footage.register(registry)
    ctx.run = lambda **kwargs: registry.dispatch(ctx, "footage.draft", {"scanId": SCAN, **kwargs})
    return ctx


def member(i, ext=".jpg", **values):
    name = f"IMG_{i}{ext}"
    data = dict(filename=name, extension=ext, media_id=str(i), assetId=str(i), relative_path=name,
                captured_local="2026-05-15T13:00:00", sha256=f"{i:064x}",
                media_type="image" if ext == ".jpg" else "video")
    return {**data, **values}


def scan(rows, **values):
    write_json_atomic(_cache(SCAN + ".json"), dict(manifest_version=1, items=rows, **values))
    return stable_json_hash(sorted(r["assetId"] for r in rows))


def test_preview_no_apply_manual_precedence_and_reread(desk):
    batch = scan([member(1), member(2)], incomplete=True)
    manual = [{"assetId": str(i), "picture": "合影_待防抖", "tags": ["人物"]} for i in (1, 2)]
    status, body = desk.run(batchId=batch, place="湖边", scene="03 湖边", manual=manual)
    assert status == 200, body
    plan = body["data"]
    assert plan["incomplete"] and not plan["uncertain"]
    assert [n["name"] for n in plan["names"]] == ["20260515_湖边_合影_01.jpg", "20260515_湖边_合影_02.jpg"]
    assert plan["tags"] == ["人物", "待防抖"]
    updated = naming.draft_names(SCAN, place="山路", batchId=batch, planRevision=plan["revision"],
                                 manual=[{"assetId": "2", "scene": "04 铁路"}])
    assert updated["names"][1]["scene"] == "04 铁路"
    assert updated["names"][0]["scene"] == "03 湖边"
    assert all("_山路_" in n["name"] for n in updated["names"])
    assert updated["revision"] == plan["revision"] + 1 and updated["changedBy"] == "manual"
    assert naming.draft_names(SCAN, batchId=batch)["names"] == updated["names"]
    assert naming.load_name_plan(plan["planId"])["revision"] == updated["revision"]
    assert desk.run(batchId=batch, planRevision=plan["revision"], manual=manual)[0] == 409
    assert not desk.calls


def test_resume_keeps_only_unchanged_member_edits(desk):
    batch = scan([member(1), member(2)], incomplete=True)
    naming.draft_names(SCAN, batchId=batch, manual=[dict(assetId="1", picture="山顶"), dict(assetId="2", picture="河边")])
    batch = scan([member(1), member(2, sha256="e"*64), member(3)])
    after = naming.draft_names(SCAN, batchId=batch)
    assert not after["incomplete"] and after["uncertain"] == ["2", "3"]
    assert after["names"][0]["picture"] == "山顶"


def test_paired_originals_missing_fields_and_cross_destination_numbers(desk):
    scan([member(1, group_id="live:1"), member(2, ".mov", group_id="live:1"),
          member(3, ".insv", group_id="raw:1"), member(4, ".lrv", group_id="raw:1"),
          member(5, captured_local=None)])
    data = naming.draft_names(SCAN, manual=[dict(assetId="1", picture="桥"), dict(assetId="5", picture="落日")],
                              existing=["甲/20260515_桥_07.png", "乙/20260515_桥_05.mov"])
    a,b,c,d,e = data["names"]
    assert a["name"] == "20260515_桥_08.jpg" and Path(b["name"]).stem == Path(a["name"]).stem
    assert c["directoryOnly"] and c["directory"] == d["directory"]
    assert (c["name"], d["name"]) == ("IMG_3.insv", "IMG_4.lrv")
    assert e["name"] == "落日_01.jpg" and set(e["tags"]) == {"缺日期", "缺地点"}
    scan([member(6, group_id="live:same"), member(7, group_id="live:same")])
    status, body = desk.run()
    assert status == 409 and body["error"]["code"] == "name_collision"


def test_approval_binding_one_pass_cache_and_tiers(desk, tmp_path):
    photos = [member(i) for i in range(1, 12)]
    for i, row in enumerate(photos):
        path = tmp_path / row["filename"]
        output = io.BytesIO()
        Image.new("RGB", (24, 24), (i*20, 0, 100)).save(output, "PNG")
        write_bytes_atomic(path, output.getvalue())
        row.update(absolute_path=str(path), sha256=file_sha256(path))
    for photo in photos[:2]:
        photo.update(nearDuplicateId="pair", burstId="group")
    scan(photos)
    manual = [{"assetId": "11", "picture": "自己写的"}]
    plan = naming.draft_names(SCAN, note="开头要留", manual=manual)
    assert len(plan["uncertain"]) == 10 and not desk.calls
    status, body = desk.run(quote={"approved": True})
    assert status == 428 and body["error"]["code"] == "approval_required"
    offer = desk.run(quote={"action": "request"})[1]["data"]["quote"]
    assert offer["frames"] == 9 and offer["calls"] == 1 and not desk.calls
    approval = {"action": "approve", "askId": offer["askId"]}
    assert desk.run(note="内容改了", quote=approval)[0] == 428 and not desk.calls
    status, body = desk.run(quote=approval)
    assert status == 200, body
    result = body["data"]
    assert len(desk.calls) == 1 and len(desk.calls[0][1]) == 9
    assert all(i["note"] == "开头要留" for i in desk.calls[0][1])
    names = result["names"]
    assert names[0]["name"].endswith("_G01-01.jpg") and names[1]["name"].endswith("_G01-02.jpg")
    assert names[-1]["picture"] == "自己写的"
    assert names[0]["tier"] == "可能有用" and result["uncertain"] == ["1", "2"]
    assert sum(n["tier"] == "特别好" for n in names) == 1
    assert all(n["tierReason"] for n in names)
    assert result["facts"]["1"] == "路边有树" and result["story"]["1"] == "进山"
    assert result["fit"]["1"] == "旅行短片" and "树林" in result["tags"]
    assert desk.run(quote=approval)[1]["data"]["revision"] == result["revision"]
    assert desk.run(manual=[dict(assetId="1", picture="隧道口", tags=["入口"])])[1]["data"]["names"][0]["tags"][0] == "入口"
    assert len(desk.calls) == 1
    assert all(file_sha256(Path(row["absolute_path"])) == row["sha256"] for row in photos)


def test_segment_frames_and_motion(desk, monkeypatch, tmp_path):
    import numpy as np
    from pipeline import shot_quality

    seconds = []

    def frame(path, second, config):
        seconds.append(second)
        return np.zeros((64, 96, 3), np.uint8)

    def analyze(inputs, execution_id):
        desk.calls.append((execution_id, inputs))
        return {item["assetId"]: dict(
            picture="山路骑行", facts="沿山路骑行", story="进山", fit="旅行短片", tags=["山路"],
            tier="可能有用", tierReason="正常", confidence="high", scene="02 山路",
            segments=[
                {"startMs": 0, "endMs": 20_000, "line": "出发准备"},
                {"startMs": 20_000, "endMs": 120_000, "line": "沿山路上坡"},
                {"startMs": 120_000, "endMs": 180_000, "line": "山顶远眺"},
            ]) for item in inputs}

    desk.app.footage_vision.analyze = analyze
    monkeypatch.setattr(shot_quality, "read_frame", frame)
    path = tmp_path / "long.mov"
    write_bytes_atomic(path, b"synthetic")
    transcript = [{"startMs": 10_000, "endMs": 15_000, "text": "今天从山脚出发"}]
    scan([member(1, ".mov", duration_sec=180, avg_frame_rate="25/1", absolute_path=str(path),
                 sha256=file_sha256(path), transcript=transcript,
                 annotations=[dict(kind="pause", startMs=119_120, startFrame=2978)])])
    before = desk.run()[1]["data"]["names"][0]
    assert before["segments"] == [] and before["segmentReason"] == "还没看图，没切"
    offer = desk.run(quote={"action": "request"})[1]["data"]["quote"]
    assert offer["frames"] == 2 and not seconds
    status, body = desk.run(quote=dict(action="approve", askId=offer["askId"]))
    assert status == 200, body
    video = body["data"]["names"][0]
    sections = video["segments"]
    assert len(sections) == 3
    assert sections[0]["endMs"] == sections[1]["startMs"] == 20_000
    assert sections[1]["endMs"] == sections[2]["startMs"] == 119_120
    assert sections[1]["endFrame"] == sections[2]["startFrame"] == 2978
    assert sections[-1]["endMs"] == 180_000
    assert all(s["endMs"] - s["startMs"] <= 120_000 and s["description"] in s["name"] for s in sections)
    assert [s["description"] for s in sections] == ["出发准备", "沿山路上坡", "山顶远眺"]
    assert len(seconds) == 32
    assert any(abs(b - a - .04) < 1e-6 for a, b in zip(seconds, seconds[1:]))
    assert video["motion"] == ["固定"] * 2
    sent = desk.calls[0][1][0]
    assert len(sent["images"]) == 2
    assert sent["sheetWindows"][0]["transcript"] == transcript
    assert "transcript" not in sent["sheetWindows"][1]
    assert max(Image.open(io.BytesIO(sent["images"][0])).size) <= 1536


def _setup_video(monkeypatch, tmp_path, duration_sec, *, annotations=(), transcript=None):
    import numpy as np
    from pipeline import shot_quality

    monkeypatch.setattr(shot_quality, "read_frame",
                        lambda path, second, config: np.zeros((64, 96, 3), np.uint8))
    path = tmp_path / f"clip_{duration_sec}.mov"
    write_bytes_atomic(path, f"video-{duration_sec}".encode())
    row = member(1, ".mov", duration_sec=duration_sec, avg_frame_rate="25/1",
                 absolute_path=str(path), sha256=file_sha256(path),
                 annotations=list(annotations))
    if transcript is not None:
        row["transcript"] = transcript
    scan([row])
    return path


def test_short_video_1m52s_not_split(desk, monkeypatch, tmp_path):
    _setup_video(monkeypatch, tmp_path, 112)
    desk.app.footage_vision.analyze = lambda inputs, execution_id: {
        item["assetId"]: dict(
            picture="溪边", facts="流水", story="", fit="", tags=["溪边"],
            tier="可能有用", tierReason="正常", confidence="high", scene="01 溪边",
            segments=[{"startMs": 0, "endMs": 60_000, "line": "前半"},
                      {"startMs": 60_000, "endMs": 112_000, "line": "后半"}])
        for item in inputs}
    offer = desk.run(quote={"action": "request"})[1]["data"]["quote"]
    assert offer["frames"] == 1
    video = desk.run(quote=dict(action="approve", askId=offer["askId"]))[1]["data"]["names"][0]
    assert video["segments"] == [] and video["segmentReason"] == ""


@pytest.mark.parametrize("bad_segments", [
    [{"startMs": 0, "endMs": 100_000, "line": "前段"}, {"startMs": 90_000, "endMs": 180_000, "line": "重叠"}],
    [{"startMs": 0, "endMs": 80_000, "line": "前段"}, {"startMs": 90_000, "endMs": 180_000, "line": "空隙"}],
    [{"startMs": 0, "endMs": 190_000, "line": "越界"}],
    [{"startMs": -1_000, "endMs": 180_000, "line": "负起点"}],
    [],
    None,
])
def test_invalid_or_missing_model_segments_report_reason(desk, monkeypatch, tmp_path, bad_segments):
    _setup_video(monkeypatch, tmp_path, 180)
    def analyze(inputs, execution_id):
        payload = dict(picture="山路", facts="", story="", fit="", tags=[],
                       tier="可能有用", tierReason="正常", confidence="high", scene="02 山路")
        if bad_segments is not None:
            payload["segments"] = bad_segments
        return {inputs[0]["assetId"]: payload}

    desk.app.footage_vision.analyze = analyze
    offer = desk.run(quote={"action": "request"})[1]["data"]["quote"]
    video = desk.run(quote=dict(action="approve", askId=offer["askId"]))[1]["data"]["names"][0]
    assert video["segments"] == []
    assert video["segmentReason"] == "没看懂在哪切"
    assert video["splitMode"] == "unparsed"
    # Repeat read keeps the explicit unparsed reason and never fakes an equal split.
    again = desk.run()[1]["data"]["names"][0]
    assert again["segments"] == [] and again["segmentReason"] == "没看懂在哪切"


def test_overlong_segment_reasks_once_then_falls_back(desk, monkeypatch, tmp_path):
    # Subcase A: re-ask succeeds only for the >120s range.
    _setup_video(monkeypatch, tmp_path, 180)
    seen = []

    def analyze_ok(inputs, execution_id):
        seen.append(inputs[0])
        if inputs[0].get("resplit"):
            assert inputs[0]["rangeMs"] == [0, 150_000]
            return {inputs[0]["assetId"]: dict(
                segments=[{"startMs": 0, "endMs": 70_000, "line": "林间上坡"},
                          {"startMs": 70_000, "endMs": 150_000, "line": "拐弯出林"}])}
        return {inputs[0]["assetId"]: dict(
            picture="山路", facts="", story="", fit="", tags=[],
            tier="可能有用", tierReason="正常", confidence="high", scene="02 山路",
            segments=[{"startMs": 0, "endMs": 150_000, "line": "一路上坡"},
                      {"startMs": 150_000, "endMs": 180_000, "line": "到顶"}])}

    desk.app.footage_vision.analyze = analyze_ok
    offer = desk.run(quote={"action": "request"})[1]["data"]["quote"]
    video = desk.run(quote=dict(action="approve", askId=offer["askId"]))[1]["data"]["names"][0]
    assert len(seen) == 2 and seen[1]["resplit"]
    assert [(s["startMs"], s["endMs"], s["description"]) for s in video["segments"]] == [
        (0, 70_000, "林间上坡"), (70_000, 150_000, "拐弯出林"), (150_000, 180_000, "到顶")]
    assert video["splitMode"] == "semantic"

    # Subcase B: re-ask still >120s -> falls back to nearest pause inside [30s, 120s].
    import numpy as np
    from pipeline import shot_quality

    monkeypatch.setattr(shot_quality, "read_frame",
                        lambda path, second, config: np.zeros((64, 96, 3), np.uint8))
    def make_reask_bad(inputs, execution_id):
        if inputs[0].get("resplit"):
            return {inputs[0]["assetId"]: dict(segments=[{"startMs": 0, "endMs": 150_000, "line": "还是太长"}])}
        return {inputs[0]["assetId"]: dict(
            picture="山路", facts="", story="", fit="", tags=[],
            tier="可能有用", tierReason="正常", confidence="high", scene="02 山路",
            segments=[{"startMs": 0, "endMs": 150_000, "line": "一路上坡"},
                      {"startMs": 150_000, "endMs": 180_000, "line": "到顶"}])}

    desk.app.footage_vision.analyze = make_reask_bad
    path_b = tmp_path / "clip_b.mov"
    write_bytes_atomic(path_b, b"video-b")
    scan([member(2, ".mov", duration_sec=180, avg_frame_rate="25/1",
                 absolute_path=str(path_b), sha256=file_sha256(path_b),
                 annotations=[dict(kind="pause", startMs=72_000, startFrame=1800)])])
    offer = desk.run(quote={"action": "request"})[1]["data"]["quote"]
    video = desk.run(quote=dict(action="approve", askId=offer["askId"]))[1]["data"]["names"][0]
    assert video["splitMode"] == "fallback"
    assert video["segments"][0]["endMs"] == video["segments"][1]["startMs"] == 72_000
    assert video["segments"][0]["endFrame"] == video["segments"][1]["startFrame"] == 1800
    assert all(s["endMs"] - s["startMs"] <= 120_000 for s in video["segments"])

    # Subcase C: re-ask still >120s and no pause -> splits at exact midpoint.
    path_c = tmp_path / "clip_c.mov"
    write_bytes_atomic(path_c, b"video-c")
    scan([member(3, ".mov", duration_sec=180, avg_frame_rate="25/1",
                 absolute_path=str(path_c), sha256=file_sha256(path_c))])
    offer = desk.run(quote={"action": "request"})[1]["data"]["quote"]
    video = desk.run(quote=dict(action="approve", askId=offer["askId"]))[1]["data"]["names"][0]
    assert video["splitMode"] == "fallback"
    assert video["segments"][0]["endMs"] == video["segments"][1]["startMs"] == 75_000
    assert video["segments"][0]["splitMode"] == "midpoint"
    assert all(s["endMs"] - s["startMs"] <= 120_000 for s in video["segments"])


def test_tiny_same_topic_merges_and_time_split_is_explicit(desk, monkeypatch, tmp_path):
    _setup_video(monkeypatch, tmp_path, 180)
    # Without vision approval, explicit splitByTime marks result as time-based.
    by_time = desk.run(splitByTime=True)[1]["data"]["names"][0]
    assert by_time["splitMode"] == "time" and by_time["segmentReason"] == "按时间分的"
    assert len(by_time["segments"]) >= 2
    assert all(s["endMs"] - s["startMs"] <= 120_000 for s in by_time["segments"])

    # Tiny 3s piece with the same line folds back into neighbor; 20s different piece stays.
    merged = naming._resolve_video_segments(
        {"row": {"duration_sec": 180, "annotations": []}},
        [{"startMs": 0, "endMs": 3_000, "line": "开场"},
         {"startMs": 3_000, "endMs": 60_000, "line": "开场"},
         {"startMs": 60_000, "endMs": 80_000, "line": "过桥"},
         {"startMs": 80_000, "endMs": 180_000, "line": "山顶"}],
        lambda _s: None)
    assert [(s["startMs"], s["endMs"], s["description"]) for s in merged[0]] == [
        (0, 60_000, "开场"), (60_000, 80_000, "过桥"), (80_000, 180_000, "山顶")]


def test_unreadable_is_not_an_empty_plan(desk):
    assert desk.run()[0] == 404
    scan([])
    assert desk.run()[1]["data"]["names"] == []
    write_text_atomic(_cache(SCAN + ".json"), "{")
    status, body = desk.run()
    assert status == 503 and "data" not in body
    assert "Traceback" not in str(body) and "/" not in str(body)


def _make_photo_rows(tmp_path, ids, *, color=(40, 80, 120)):
    output = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(output, "PNG")
    raw = output.getvalue()
    rows = []
    for i in ids:
        # Distinct bytes per photo so near-duplicate dedup does not collapse them.
        blob = raw + f"-{i}".encode()
        name = f"IMG_{i:04d}.jpg"
        path = tmp_path / name
        write_bytes_atomic(path, blob)
        rows.append(member(i, filename=name, relative_path=name,
                           captured_local=f"2026-05-15T13:{(i // 60) % 60:02d}:{i % 60:02d}",
                           absolute_path=str(path), sha256=file_sha256(path),
                           nearDuplicateId=f"unique-{i}"))
    return rows


def test_large_batch_148_mixed_splits_into_three_calls_single_quote(desk, monkeypatch, tmp_path):
    import numpy as np
    from pipeline import shot_quality

    monkeypatch.setattr(shot_quality, "read_frame",
                        lambda path, second, config: np.zeros((64, 96, 3), np.uint8))
    monkeypatch.setattr(shot_quality, "read_photo",
                        lambda path: np.zeros((16, 16, 3), np.uint8))
    rows = _make_photo_rows(tmp_path, range(1, 141))
    for i in range(141, 149):
        path = tmp_path / f"VID_{i:04d}.mov"
        write_bytes_atomic(path, f"short-video-{i}".encode())
        rows.append(member(i, ".mov", filename=f"VID_{i:04d}.mov", relative_path=f"VID_{i:04d}.mov",
                           duration_sec=60, avg_frame_rate="25/1",
                           absolute_path=str(path), sha256=file_sha256(path)))
    scan(rows)
    recorded = []

    def analyze(inputs, execution_id):
        count = sum(len(item.get("images") or [item["image"]]) for item in inputs)
        recorded.append((len(recorded) + 1, count, [item["assetId"] for item in inputs]))
        return {item["assetId"]: dict(
            picture=f"画面{item['assetId']}", facts="", story="", fit="", tags=[],
            tier="可能有用", tierReason="正常", confidence="high", scene="01 测试",
            segments=[]) for item in inputs}

    desk.app.footage_vision.analyze = analyze
    status, body = desk.run(quote={"action": "request"})
    assert status == 200, body
    offer = body["data"]["quote"]
    assert offer["frames"] == 148
    assert offer["calls"] == 3
    assert offer["cap"] == pytest.approx(148 * 0.01)
    assert not recorded
    status, body = desk.run(quote={"action": "approve", "askId": offer["askId"]})
    assert status == 200, body
    assert [c[1] for c in recorded] == [64, 64, 20]
    assert all(c[1] <= 64 for c in recorded)
    seen_ids = [aid for _, _, aids in recorded for aid in aids]
    assert len(seen_ids) == 148 and set(seen_ids) == {str(i) for i in range(1, 149)}


def test_interrupted_second_call_keeps_first_and_resumes_remaining(desk, monkeypatch, tmp_path):
    import numpy as np
    from pipeline import shot_quality

    monkeypatch.setattr(shot_quality, "read_photo",
                        lambda path: np.zeros((16, 16, 3), np.uint8))
    scan(_make_photo_rows(tmp_path, range(1, 149)))
    attempts = []
    fail_second = [True]

    def analyze(inputs, execution_id):
        ids = [item["assetId"] for item in inputs]
        count = sum(len(item.get("images") or [item["image"]]) for item in inputs)
        attempts.append((len(attempts) + 1, count, ids))
        if fail_second[0] and len(attempts) == 2:
            raise RuntimeError("simulated drop")
        return {item["assetId"]: dict(
            picture=f"第{len(attempts)}次-{item['assetId']}", facts="", story="", fit="", tags=[],
            tier="可能有用", tierReason="正常", confidence="high", scene="01 测试",
            segments=[]) for item in inputs}

    desk.app.footage_vision.analyze = analyze
    offer = desk.run(quote={"action": "request"})[1]["data"]["quote"]
    assert offer["calls"] == 3
    approval = {"action": "approve", "askId": offer["askId"]}
    status, body = desk.run(quote=approval)
    assert status == 409 and body["error"]["code"] == "charge_unknown"
    assert body["error"]["message"] == "上一次看图还没有结果，请先核对。"
    expected_recovery = {
        "state": "charge_unknown",
        "askId": offer["askId"],
        "completedCalls": 1,
        "totalCalls": 3,
        "completedFrames": 64,
        "totalFrames": 148,
        "message": "上次断了，不知道扣没扣费，接着看可能多花一次",
    }
    assert body["error"]["reviewRecovery"] == expected_recovery
    assert len(attempts) == 2
    first_ids = set(attempts[0][2])
    progress_path = desk.approval_session().state_dir / "asks" / f"{offer['askId']}.progress.json"
    assert progress_path.exists()
    # Before resume completes, draft must not pretend all items are reviewed.
    mid_status, mid_body = desk.run()
    assert mid_status == 200, mid_body
    mid = mid_body["data"]
    assert len(mid["uncertain"]) == 148
    assert mid["reviewRecovery"] == expected_recovery
    fail_second[0] = False
    # Without explicit ackDoubleCharge, approve and resume must stay blocked at 409.
    for blocked_quote in (
        approval,
        {"action": "resume", "askId": offer["askId"]},
        {"action": "resume", "askId": offer["askId"], "ackDoubleCharge": False},
    ):
        st, bd = desk.run(quote=blocked_quote)
        assert st == 409 and bd["error"]["code"] == "charge_unknown", bd
        assert bd["error"]["message"] == expected_recovery["message"]
        assert bd["error"]["reviewRecovery"] == expected_recovery
    assert len(attempts) == 2
    status, body = desk.run(quote={"action": "resume", "askId": offer["askId"], "ackDoubleCharge": True})
    assert status == 200, body
    assert not progress_path.exists()
    resumed_calls = attempts[2:]
    assert len(resumed_calls) == 2
    resumed_ids = [aid for _, _, ids in resumed_calls for aid in ids]
    assert not (first_ids & set(resumed_ids))
    assert len(resumed_ids) == 84
    all_seen = attempts[0][2] + resumed_ids
    assert len(all_seen) == 148 and set(all_seen) == {str(i) for i in range(1, 149)}
    by_id = {n["assetId"]: n for n in body["data"]["names"]}
    assert all(by_id[aid]["picture"] == f"第1次-{aid}" for aid in first_ids)
    assert not body["data"]["uncertain"]
    assert desk.run()[1]["data"]["reviewRecovery"] is None


def test_single_call_interrupted_first_attempt_can_resume_with_ack(desk, monkeypatch, tmp_path):
    import numpy as np
    from pipeline import shot_quality

    monkeypatch.setattr(shot_quality, "read_photo",
                        lambda path: np.zeros((16, 16, 3), np.uint8))
    scan(_make_photo_rows(tmp_path, range(1, 4)))
    attempts = []
    fail_first = [True]

    def analyze(inputs, execution_id):
        attempts.append([item["assetId"] for item in inputs])
        if fail_first[0]:
            raise RuntimeError("drop on first call")
        return {item["assetId"]: dict(
            picture=f"单批-{item['assetId']}", facts="", story="", fit="", tags=[],
            tier="可能有用", tierReason="正常", confidence="high", scene="01 测试",
            segments=[]) for item in inputs}

    desk.app.footage_vision.analyze = analyze
    offer = desk.run(quote={"action": "request"})[1]["data"]["quote"]
    assert offer["calls"] == 1 and offer["frames"] == 3
    approval = {"action": "approve", "askId": offer["askId"]}
    status, body = desk.run(quote=approval)
    expected_recovery = {
        "state": "charge_unknown",
        "askId": offer["askId"],
        "completedCalls": 0,
        "totalCalls": 1,
        "completedFrames": 0,
        "totalFrames": 3,
        "message": "上次断了，不知道扣没扣费，接着看可能多花一次",
    }
    assert status == 409 and body["error"]["code"] == "charge_unknown"
    assert body["error"]["reviewRecovery"] == expected_recovery
    assert len(attempts) == 1
    # Read-only preview does not crash and reports accurate recovery counts.
    mid_status, mid_body = desk.run()
    assert mid_status == 200, mid_body
    assert mid_body["data"]["reviewRecovery"] == expected_recovery
    assert len(mid_body["data"]["uncertain"]) == 3
    fail_first[0] = False
    for blocked_quote in (
        approval,
        {"action": "resume", "askId": offer["askId"]},
        {"action": "resume", "askId": offer["askId"], "ackDoubleCharge": False},
    ):
        st, bd = desk.run(quote=blocked_quote)
        assert st == 409 and bd["error"]["code"] == "charge_unknown", bd
        assert bd["error"]["reviewRecovery"] == expected_recovery
    assert len(attempts) == 1
    # Explicit resume completes the single call and clears any stale progress file.
    progress_path = desk.approval_session().state_dir / "asks" / f"{offer['askId']}.progress.json"
    status, body = desk.run(quote={"action": "resume", "askId": offer["askId"], "ackDoubleCharge": True})
    assert status == 200, body
    assert len(attempts) == 2
    assert set(attempts[1]) == {"1", "2", "3"}
    assert body["data"]["revision"] >= 1
    assert not body["data"]["uncertain"]
    assert not progress_path.exists()
    assert desk.run()[1]["data"]["reviewRecovery"] is None


def _setup_interrupted_three_call(desk, monkeypatch, tmp_path):
    import numpy as np
    from pipeline import shot_quality

    monkeypatch.setattr(shot_quality, "read_photo",
                        lambda path: np.zeros((16, 16, 3), np.uint8))
    scan(_make_photo_rows(tmp_path, range(1, 149)))
    attempts = []

    def analyze(inputs, execution_id):
        attempts.append([item["assetId"] for item in inputs])
        if len(attempts) == 2:
            raise RuntimeError("drop on call 2")
        return {item["assetId"]: dict(
            picture=f"第{len(attempts)}次-{item['assetId']}", facts="", story="", fit="", tags=[],
            tier="可能有用", tierReason="正常", confidence="high", scene="01 测试",
            segments=[]) for item in inputs}

    desk.app.footage_vision.analyze = analyze
    offer = desk.run(quote={"action": "request"})[1]["data"]["quote"]
    return offer, attempts


def test_corrupted_progress_bad_json_resets_after_ack(desk, monkeypatch, tmp_path):
    offer, attempts = _setup_interrupted_three_call(desk, monkeypatch, tmp_path)
    # Calling resume on a pending ask (not yet started) is rejected cleanly.
    st_pending, bd_pending = desk.run(quote={"action": "resume", "askId": offer["askId"], "ackDoubleCharge": True})
    assert st_pending == 409 and bd_pending["error"]["code"] == "ask_changed"
    # Invalid ackDoubleCharge type fails schema validation.
    st_schema, bd_schema = desk.run(quote={"action": "resume", "askId": offer["askId"], "ackDoubleCharge": "true"})
    assert st_schema == 400 and bd_schema["error"]["code"] == "invalid_parameters"
    assert not attempts
    st, _ = desk.run(quote={"action": "approve", "askId": offer["askId"]})
    assert st == 409 and len(attempts) == 2
    progress_path = desk.approval_session().state_dir / "asks" / f"{offer['askId']}.progress.json"
    bad_path = progress_path.with_name(progress_path.name + ".bad")
    write_text_atomic(progress_path, "{broken json")
    expected_recovery = {
        "state": "charge_unknown",
        "askId": offer["askId"],
        "completedCalls": 0,
        "totalCalls": 3,
        "completedFrames": 0,
        "totalFrames": 148,
        "progressError": "progress_unreadable",
        "message": "上次断了，看到哪也读不出来，要从头看，可能多花一次",
    }
    mid_status, mid_body = desk.run()
    assert mid_status == 200, mid_body
    assert mid_body["data"]["reviewRecovery"] == expected_recovery
    for blocked in (
        {"action": "approve", "askId": offer["askId"]},
        {"action": "resume", "askId": offer["askId"]},
        {"action": "resume", "askId": offer["askId"], "ackDoubleCharge": False},
    ):
        st_blk, bd_blk = desk.run(quote=blocked)
        assert st_blk == 409 and bd_blk["error"]["code"] == "progress_unreadable", bd_blk
        assert bd_blk["error"]["reviewRecovery"] == expected_recovery
    assert len(attempts) == 2 and not bad_path.exists()
    st_res, bd_res = desk.run(quote={"action": "resume", "askId": offer["askId"], "ackDoubleCharge": True})
    assert st_res == 200, bd_res
    assert bad_path.exists() and bad_path.read_text(encoding="utf-8") == "{broken json"
    assert not progress_path.exists()
    resumed_ids = [aid for ids in attempts[2:] for aid in ids]
    assert len(attempts[2:]) == 3
    assert len(resumed_ids) == 148 and set(resumed_ids) == {str(i) for i in range(1, 149)}
    assert not bd_res["data"]["uncertain"]
    assert desk.run()[1]["data"]["reviewRecovery"] is None


def test_corrupted_progress_wrong_ask_id_resets_after_ack(desk, monkeypatch, tmp_path):
    offer, attempts = _setup_interrupted_three_call(desk, monkeypatch, tmp_path)
    st, _ = desk.run(quote={"action": "approve", "askId": offer["askId"]})
    assert st == 409 and len(attempts) == 2
    progress_path = desk.approval_session().state_dir / "asks" / f"{offer['askId']}.progress.json"
    bad_path = progress_path.with_name(progress_path.name + ".bad")
    wrong_ask = "0" * 64
    write_json_atomic(progress_path, {
        "askId": wrong_ask,
        "executionId": "stale",
        "completedCalls": {"0": {}},
        "completedMotions": {"0": {}},
    })
    expected_recovery = {
        "state": "charge_unknown",
        "askId": offer["askId"],
        "completedCalls": 0,
        "totalCalls": 3,
        "completedFrames": 0,
        "totalFrames": 148,
        "progressError": "progress_unreadable",
        "message": "上次断了，看到哪也读不出来，要从头看，可能多花一次",
    }
    mid_status, mid_body = desk.run()
    assert mid_status == 200, mid_body
    assert mid_body["data"]["reviewRecovery"] == expected_recovery
    st_blk, bd_blk = desk.run(quote={"action": "approve", "askId": offer["askId"]})
    assert st_blk == 409 and bd_blk["error"]["code"] == "progress_unreadable", bd_blk
    assert bd_blk["error"]["reviewRecovery"] == expected_recovery
    assert len(attempts) == 2 and not bad_path.exists()
    st_res, bd_res = desk.run(quote={"action": "resume", "askId": offer["askId"], "ackDoubleCharge": True})
    assert st_res == 200, bd_res
    assert bad_path.exists() and wrong_ask in bad_path.read_text(encoding="utf-8")
    assert not progress_path.exists()
    resumed_ids = [aid for ids in attempts[2:] for aid in ids]
    assert len(attempts[2:]) == 3
    assert len(resumed_ids) == 148 and set(resumed_ids) == {str(i) for i in range(1, 149)}
    assert not bd_res["data"]["uncertain"]
    assert desk.run()[1]["data"]["reviewRecovery"] is None


def test_symlink_progress_is_rejected_without_renaming(desk, monkeypatch, tmp_path):
    offer, attempts = _setup_interrupted_three_call(desk, monkeypatch, tmp_path)
    st, _ = desk.run(quote={"action": "approve", "askId": offer["askId"]})
    assert st == 409 and len(attempts) == 2
    progress_path = desk.approval_session().state_dir / "asks" / f"{offer['askId']}.progress.json"
    bad_path = progress_path.with_name(progress_path.name + ".bad")
    target_path = tmp_path / "decoy-progress.json"
    write_text_atomic(target_path, progress_path.read_text(encoding="utf-8"))
    progress_path.unlink()
    progress_path.symlink_to(target_path)
    mid_status, mid_body = desk.run()
    assert mid_status == 200, mid_body
    rec = mid_body["data"]["reviewRecovery"]
    assert rec["progressError"] == "progress_unreadable"
    assert rec["completedCalls"] == 0 and rec["completedFrames"] == 0
    assert rec["message"] == "上次断了，看到哪也读不出来，要从头看，可能多花一次"
    st_res, bd_res = desk.run(quote={"action": "resume", "askId": offer["askId"], "ackDoubleCharge": True})
    assert st_res == 409 and bd_res["error"]["code"] == "progress_unreadable", bd_res
    assert len(attempts) == 2
    assert progress_path.is_symlink()
    assert not bad_path.exists()
    assert target_path.exists()


def test_long_video_split_resume_merges_segments_and_clears_progress(desk, monkeypatch, tmp_path):
    _setup_video(monkeypatch, tmp_path, 9000)
    recorded = []
    fail_second = [True]

    def analyze(inputs, execution_id):
        item = inputs[0]
        windows = item["sheetWindows"]
        recorded.append((len(recorded) + 1, len(item["images"]), windows[0]["startMs"], windows[-1]["endMs"]))
        if fail_second[0] and len(recorded) == 2:
            raise RuntimeError("drop on video part 2")
        segs = [{"startMs": w["startMs"], "endMs": w["endMs"], "line": f"第{w['no']}段画面"} for w in windows]
        return {item["assetId"]: dict(
            picture="长途骑行", facts="全程记录", story="长骑", fit="长片", tags=["骑行"],
            tier="可能有用", tierReason="正常", confidence="high", scene="01 骑行",
            segments=segs)}

    desk.app.footage_vision.analyze = analyze
    offer = desk.run(quote={"action": "request"})[1]["data"]["quote"]
    assert offer["frames"] == 75 and offer["calls"] == 2
    st, bd = desk.run(quote={"action": "approve", "askId": offer["askId"]})
    assert st == 409 and bd["error"]["code"] == "charge_unknown"
    assert bd["error"]["reviewRecovery"]["completedCalls"] == 1
    assert bd["error"]["reviewRecovery"]["completedFrames"] == 64
    progress_path = desk.approval_session().state_dir / "asks" / f"{offer['askId']}.progress.json"
    assert progress_path.exists()
    mid = desk.run()[1]["data"]
    assert mid["reviewRecovery"] == bd["error"]["reviewRecovery"]
    fail_second[0] = False
    st, bd = desk.run(quote={"action": "resume", "askId": offer["askId"], "ackDoubleCharge": True})
    assert st == 200, bd
    assert not progress_path.exists()
    assert len(recorded) == 3
    assert recorded[2][1:] == (11, 7_680_000, 9_000_000)
    segs = bd["data"]["names"][0]["segments"]
    assert len(segs) == 75
    assert segs[0]["startMs"] == 0 and segs[-1]["endMs"] == 9_000_000
    assert all(a["endMs"] == b["startMs"] for a, b in zip(segs, segs[1:]))
    assert [s["description"] for s in segs] == [f"第{i}段画面" for i in range(1, 76)]


def test_two_and_half_hour_video_splits_across_two_calls_and_stitches(desk, monkeypatch, tmp_path):
    _setup_video(monkeypatch, tmp_path, 9000)
    recorded = []

    def analyze(inputs, execution_id):
        item = inputs[0]
        windows = item["sheetWindows"]
        recorded.append((len(recorded) + 1, len(item["images"]), windows[0]["startMs"], windows[-1]["endMs"]))
        segs = [{"startMs": w["startMs"], "endMs": w["endMs"], "line": f"第{w['no']}段画面"} for w in windows]
        return {item["assetId"]: dict(
            picture="长途骑行", facts="全程记录", story="长骑", fit="长片", tags=["骑行"],
            tier="可能有用", tierReason="正常", confidence="high", scene="01 骑行",
            segments=segs)}

    desk.app.footage_vision.analyze = analyze
    offer = desk.run(quote={"action": "request"})[1]["data"]["quote"]
    assert offer["frames"] == 75
    assert offer["calls"] == 2
    assert offer["cap"] == pytest.approx((75 + 3) * 0.01)
    status, body = desk.run(quote={"action": "approve", "askId": offer["askId"]})
    assert status == 200, body
    assert recorded == [(1, 64, 0, 7_680_000), (2, 11, 7_680_000, 9_000_000)]
    video = body["data"]["names"][0]
    segs = video["segments"]
    assert len(segs) == 75
    assert segs[0]["startMs"] == 0 and segs[-1]["endMs"] == 9_000_000
    assert all(a["endMs"] == b["startMs"] for a, b in zip(segs, segs[1:]))
    assert all(s["endMs"] - s["startMs"] <= 120_000 for s in segs)
    assert [s["description"] for s in segs] == [f"第{i}段画面" for i in range(1, 76)]
    assert len(video["motion"]) == 75


def test_five_overlong_segments_reask_capped_at_three_and_included_in_cap(desk, monkeypatch, tmp_path):
    _setup_video(monkeypatch, tmp_path, 900,
                 annotations=[dict(kind="pause", startMs=620_000, startFrame=15500)])
    calls = []
    reasks = []

    def analyze(inputs, execution_id):
        item = inputs[0]
        calls.append((len(calls) + 1, len(item["images"]), bool(item.get("resplit"))))
        if item.get("resplit"):
            start, end = item["rangeMs"]
            reasks.append((start, end))
            mid = (start + end) // 2
            return {item["assetId"]: dict(segments=[
                {"startMs": start, "endMs": mid, "line": f"细切前{start}"},
                {"startMs": mid, "endMs": end, "line": f"细切后{end}"},
            ])}
        return {item["assetId"]: dict(
            picture="漫长旅途", facts="", story="", fit="", tags=[],
            tier="可能有用", tierReason="正常", confidence="high", scene="01 旅途",
            segments=[{"startMs": i * 180_000, "endMs": (i + 1) * 180_000, "line": f"大段{i+1}"}
                      for i in range(5)])}

    desk.app.footage_vision.analyze = analyze
    offer = desk.run(quote={"action": "request"})[1]["data"]["quote"]
    assert offer["frames"] == 8
    assert offer["calls"] == 1
    assert offer["cap"] == pytest.approx((8 + 3) * 0.01)
    status, body = desk.run(quote={"action": "approve", "askId": offer["askId"]})
    assert status == 200, body
    assert len(reasks) == 3
    assert reasks == [(0, 180_000), (180_000, 360_000), (360_000, 540_000)]
    video = body["data"]["names"][0]
    segs = video["segments"]
    assert video["splitMode"] == "fallback"
    assert segs[0]["startMs"] == 0 and segs[-1]["endMs"] == 900_000
    assert all(a["endMs"] == b["startMs"] for a, b in zip(segs, segs[1:]))
    assert all(s["endMs"] - s["startMs"] <= 120_000 for s in segs)
    # 4th segment (540..720s) has pause at 620s; 5th (720..900s) has no pause -> midpoint 810s.
    pause_pair = [s for s in segs if s["startMs"] >= 540_000 and s["endMs"] <= 720_000]
    assert [(s["startMs"], s["endMs"]) for s in pause_pair] == [(540_000, 620_000), (620_000, 720_000)]
    assert pause_pair[0]["splitMode"] == "pause" and pause_pair[0]["endFrame"] == 15500
    mid_pair = [s for s in segs if s["startMs"] >= 720_000]
    assert [(s["startMs"], s["endMs"]) for s in mid_pair] == [(720_000, 810_000), (810_000, 900_000)]
    assert mid_pair[0]["splitMode"] == "midpoint"


def test_photos_only_cap_has_no_reask_reserve(desk, monkeypatch, tmp_path):
    import numpy as np
    from pipeline import shot_quality

    monkeypatch.setattr(shot_quality, "read_photo",
                        lambda path: np.zeros((16, 16, 3), np.uint8))
    scan(_make_photo_rows(tmp_path, [1, 2, 3]))
    recorded = []

    def analyze(inputs, execution_id):
        recorded.append(len(inputs))
        return {item["assetId"]: dict(
            picture="风景", facts="", story="", fit="", tags=[],
            tier="可能有用", tierReason="正常", confidence="high", scene="01 风景",
            segments=[]) for item in inputs}

    desk.app.footage_vision.analyze = analyze
    offer = desk.run(quote={"action": "request"})[1]["data"]["quote"]
    assert offer["frames"] == 3
    assert offer["calls"] == 1
    assert offer["cap"] == pytest.approx(3 * 0.01)
    status, body = desk.run(quote={"action": "approve", "askId": offer["askId"]})
    assert status == 200, body
    assert recorded == [3]


@pytest.mark.skipif(not os.getenv("PLAYWRIGHT_MODULE"), reason="需要开发机浏览器")
def test_browser_draft_readback_and_states(capfd, request):
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    node, module = _resolve_node_and_playwright()
    browser = _resolve_browser_executable() or shutil.which("chromium")
    js = r"""
import {readFile} from 'node:fs/promises';
import assert from 'node:assert/strict';
const runtime = await import(process.argv[1]);
const browser = await (runtime.default || runtime).chromium.launch({executablePath:process.argv[2] || undefined});
try {
  const page=await browser.newPage({reducedMotion:'reduce'});
  page.setDefaultTimeout(6000);
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  let scan, mode, names, release;
  await page.route('**/*',async route=>{
    const req=route.request(), url=new URL(req.url()).pathname;
    if(url==='/') return route.fulfill({contentType:'text/html',body:
      '<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/typography-tokens.css">'+
      '<link rel="stylesheet" href="/styles.css"><link rel="stylesheet" href="/workflow.css">'+
      '<link rel="stylesheet" href="/review.css"><div id="banner" hidden></div><div id="status"></div><main id="desk-page"></main>'});
    if(!url.startsWith('/api/desk/run/')){
      if(!/^\/[\w/-]+\.(css|js)$/.test(url)) return route.abort();
      const file=url==='/typography-tokens.css'?'../../design/generated/typography-tokens.css':url.slice(1);
      return route.fulfill({contentType:url.endsWith('js')?'text/javascript':'text/css',body:await readFile(file)});
    }
    const ok=data=>route.fulfill({json:{ok:true,data}});
    const input=req.postDataJSON();
    if(url.endsWith('works.list')) return ok({works:[]});
    if(url.endsWith('folders.pick')) return ok({folderRef:'test'});
    if(url.endsWith('footage.list')) return ok(scan);
    if(url.endsWith('footage.add')){
      if(!input.batchId) return ok({jobId:'test',state:'done',step:'读完了'});
      const b=[...scan.batches,...scan.pending].find(b=>b.id===input.batchId);
      b.place=input.placeOrEvent ?? b.place;
      b.note=input.note ?? b.note;
      return ok(scan);
    }
    if(mode==='error') return ok({});
    if(mode==='offline') return route.abort();
    if(mode==='denied') return route.fulfill({status:403,json:{ok:false,error:{code:'folder_denied'}}});
    if(mode==='loading') await new Promise(resolve=>{release=resolve});
    const list=names[input.batchId];
    for(const edit of input.manual) Object.assign(list.find(n=>n.assetId===edit.assetId),edit,{uncertain:false});
    for(const n of list){
      n.place=input.place;
      n.name=[n.date,n.place,n.picture,'01.jpg'].filter(Boolean).join('_');
    }
    return ok({planId:'p',batchId:input.batchId,place:input.place,revision:1,names:mode==='empty'?[]:list,
      uncertain:list.filter(n=>n.uncertain).map(n=>n.assetId)});
  });
  for(const width of [390,1440,1710]){
    await page.setViewportSize({width,height:width===390?844:900});
    await page.goto('http://127.0.0.1:8765/');
    const image=await page.evaluate(async()=>{
      const {mountPage,configureDesk}=await import('/ui/desk.js');
      const ops=['folders.pick','works.list','footage.add','footage.list','footage.draft'].map(op=>({op}));
      ops.push({op:'assets.list',slots:[{screen:'inbox',name:'names',module:'inbox-names'}]});
      configureDesk('test',ops);
      const handle=mountPage('inbox',{root:document.querySelector('main'),draft:{},status:document.querySelector('#status'),
        onFailure:e=>{
          const banner=document.getElementById('banner');
          banner.textContent=e.message;banner.hidden=false;
          if(e.state==='offline') document.querySelectorAll('button').forEach(b=>b.disabled=true);
        }});
      await handle.ready;
      const canvas=document.createElement('canvas'), c=canvas.getContext('2d');
      c.fillStyle='#b3ced7';c.fillRect(0,0,300,150);
      c.fillStyle='#4d7055';c.beginPath();c.moveTo(0,150);c.lineTo(100,35);c.lineTo(250,150);c.fill();
      return canvas.toDataURL('image/jpeg');
    });
    const time='2026-05-15T13:00:00';
    const batch=(id,place,start=time)=>({id,place,start,end:start,note:'',thumbnails:[image],members:[id],
      groups:[{kind:'image',members:[id]}]});
    scan={scanId:'s',sourceLabel:'存储卡',counts:{total:9,batches:3,pending:1,incomplete:true},places:[],
      batches:[batch('a','山路'),batch('b','湖边'),batch('c','')],pending:[batch('d','山路',null)]};
    names={};
    const pics=['林间路','天黑的人影','农舍日落','铁路桥','山脊背影','山谷和河','盘山公路','山顶草坡','公路转弯','河边弯道','树影路','山坡石阶'];
    for(const b of [...scan.batches,...scan.pending]){
      names[b.id]=Array.from({length:b.id==='a'?pics.length:1},(_,i)=>({
        assetId:String(i),representative:String(i),original:'IMG_0'+i+'.JPG',date:b.start?'20260515':'',
        picture:pics[i],scene:'02 山路',thumbnail:image,
        uncertain:b.id==='a'&&i<4,reason:'光线暗，路口看不清',tags:['空镜','树林']}));
    }
    const button=name=>page.getByRole('button',{name,exact:true});
    const block=id=>page.locator('[data-design-id="inbox-'+id+'"]');
    const state=id=>page.locator('[data-slot=names] [data-design-state="'+id+'"]');
    const capture=async id=>{
      await page.evaluate(async()=>{
        await document.fonts.ready;
        for(let top=0;top<document.documentElement.scrollHeight;top+=innerHeight*.75){
          scrollTo(0,top);
          await new Promise(requestAnimationFrame);
        }
        scrollTo(0,0);
        await new Promise(requestAnimationFrame);
      });
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),id+' overflow at '+width);
      const data=await page.screenshot({type:'jpeg',quality:74,fullPage:true});
      console.log(width+'-'+id+' '+data.toString('base64'));
    };
    mode='loading';
    await button('导入').click();
    await state('loading').waitFor();
    await capture('loading');
    mode='ok';release();
    await block('fix').waitFor();
    assert.equal(await block('fix').locator('.fixrow').count(),4);
    assert.equal(await block('fix').locator('input').count(),0);
    assert.equal(await page.locator('[data-filter]').count(),0);
    const fixCardStyle=await block('fix').evaluate(el=>{
      const s=getComputedStyle(el);
      const idn=getComputedStyle(el.querySelector('.fix-thumb .idn'));
      const old=getComputedStyle(el.querySelector('.old'));
      return {bg:s.backgroundColor,shadow:s.boxShadow,idnPos:idn.position,oldLine:old.textDecorationLine};
    });
    assert.equal(fixCardStyle.bg,'rgb(255, 255, 255)');
    assert.match(fixCardStyle.shadow,/inset/);
    assert.equal(fixCardStyle.idnPos,'absolute');
    assert.equal(fixCardStyle.oldLine,'line-through');
    const sceneCheck=await block('scenes').evaluate(el=>{
      const s=getComputedStyle(el);
      return {bg:s.backgroundColor,more:el.querySelector('.scene-more')?.textContent,
        cellText:el.querySelector('.scene-cell')?.textContent?.trim()};
    });
    assert.equal(sceneCheck.bg,'rgb(255, 255, 255)');
    assert.equal(sceneCheck.more,'还有 3 个');
    assert.doesNotMatch(sceneCheck.cellText,/\.jpg/i);
    assert.match(await page.locator('[data-title]').innerText(),/13:00 拍的/);
    assert.doesNotMatch(await page.locator('[data-title]').innerText(),/到 13:00/);
    await capture('fix');
    await block('scenes').locator('.scene-more').click();
    assert.equal(await block('scenes').locator('.scene-cell').count(),8);
    await block('scenes').locator('.scene-more').click();
    assert.equal(await block('scenes').locator('.scene-cell').count(),5);
    await button('查看第 1 个').click();
    await block('peek').waitFor();
    assert.match(await block('peek').innerText(),/搜空镜、树林都能找到它/);
    assert(await block('peek').evaluate(el=>{
      const bg=getComputedStyle(el.closest('dialog')).backgroundColor;
      return bg!=='transparent' && !bg.startsWith('rgba(');
    }));
    await capture('peek');
    await block('peek').locator('summary').click();
    await block('peek').locator('[name=scene]').fill('04 铁路');
    await block('peek').locator('[name=picture]').fill('铁路桥');
    await block('peek').locator('[data-action=save]').click();
    await page.getByText('04 铁路',{exact:true}).waitFor();
    assert.match(await block('scenes').innerText(),/04 铁路/);
    await block('fix').locator('[data-confirm]').first().click();
    await page.getByText('先看这 2 个，名字拿不准').waitFor();
    await button('都对').click();
    await block('good').waitFor();
    const location=page.locator('[data-batchplace]');
    await location.fill('新地点');
    assert.match(await page.locator('[data-example]').innerText(),/新地点_铁路桥/);
    await location.press('Tab');
    await page.waitForFunction(()=>document.querySelector('[data-full-name]')?.title.includes('新地点'));
    const pick=async id=>page.locator('[data-batch="'+id+'"]').click();
    await pick('b');
    await block('scenes-lake').waitFor();
    await capture('good');
    await pick('c');await block('where').waitFor();
    await block('where').locator('button').click();
    await block('where').locator('input').first().fill('老城');
    assert.match(await block('where').innerText(),/老城/);
    await capture('where');
    await pick('d');await block('when').waitFor();
    await capture('when');
    mode='empty';await pick('a');await state('empty').waitFor();await capture('empty');
    mode='ok';await pick('a');await block('good').waitFor();
    for(const value of ['error','denied','offline']){
      mode=value;
      await pick('a');
      if(value==='offline') await page.locator('#banner').waitFor();
      else {
        await state(value).waitFor();
        assert.match(await state(value).innerText(),/这是 .* 读到的/);
      }
      assert.equal(await location.inputValue(),'新地点');
      assert.match(await block('scenes').innerText(),/铁路桥/);
      await capture(value);
    }
  }
  assert.deepEqual(errors,[]);
} finally {await browser.close();}
"""
    run = subprocess.run([node, "--input-type=module", "-e", js, module, browser or ""],
                         text=True, capture_output=True, timeout=120, cwd=ROOT / "studio/static")
    folder = Path.home() / ".photo-content-os/evidence/pdesk-solid-f02/r2"
    for line in run.stdout.splitlines():
        label, data = line.split(" ", 1)
        write_bytes_atomic(folder / f"{label}.jpg", base64.b64decode(data))
    # Targeted runs use an ephemeral machine. Return only this test's synthetic captures.
    if os.getenv("RBOX_RUN_LOG") and len(request.config.args) <= 2:
        with capfd.disabled():
            print("\nF02-CAPTURES " + "|".join(run.stdout.splitlines()), flush=True)
    assert run.returncode == 0, run.stderr[-2000:]


def test_reask_error_keeps_segment_sets_reason_and_logs_without_path(desk, monkeypatch, tmp_path, caplog):
    _setup_video(monkeypatch, tmp_path, 180)
    calls = []

    def analyze_fail_reask(inputs, execution_id):
        calls.append(inputs[0])
        if inputs[0].get("resplit"):
            raise RuntimeError(f"reask failed for {tmp_path}/secret_clip.mov")
        return {inputs[0]["assetId"]: dict(
            picture="山路", facts="", story="", fit="", tags=[],
            tier="可能有用", tierReason="正常", confidence="high", scene="02 山路",
            segments=[{"startMs": 0, "endMs": 150_000, "line": "一路上坡"},
                      {"startMs": 150_000, "endMs": 180_000, "line": "到顶"}])}

    desk.app.footage_vision.analyze = analyze_fail_reask
    with caplog.at_level("WARNING"):
        offer = desk.run(quote={"action": "request"})[1]["data"]["quote"]
        video = desk.run(quote=dict(action="approve", askId=offer["askId"]))[1]["data"]["names"][0]

    assert len(calls) == 2 and calls[1]["resplit"]
    # The failing 0..150s range is preserved and the other segment (150s..180s) stays intact.
    assert video["segments"][0]["startMs"] == 0
    assert any(s["endMs"] == 150_000 for s in video["segments"])
    assert (video["segments"][-1]["startMs"], video["segments"][-1]["endMs"], video["segments"][-1]["description"]) == (
        150_000, 180_000, "到顶"
    )
    assert video["segmentReason"] == "有一段没能再切细，先整段留着"
    warnings = [rec.getMessage() for rec in caplog.records if rec.levelname == "WARNING"]
    assert any("RuntimeError" in msg and "0" in msg and "150000" in msg for msg in warnings), warnings
    assert all(str(tmp_path) not in msg and "secret_clip" not in msg for msg in warnings), warnings

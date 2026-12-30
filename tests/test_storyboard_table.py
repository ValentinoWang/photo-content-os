"""Tests for S17: storyboard table read/write, segment linking, due detection, and upstream read-only."""
from __future__ import annotations

import copy
import hashlib
import json
import types
from pathlib import Path

import pytest

from scripts.atomic_write import write_json_atomic
from scripts.bridge.openclaw_product_contract import video_digest
from scripts.intake import asset_library_index
from studio.desk.registry import Registry
from studio.media_review import MediaReview
from studio.project_store import ProjectStore
from studio.routes import RequestContext, script as script_routes
from studio.script_sheet import service
from studio.script_tables import storyboard as sb

EXPECTED_BOARD_KEYS = {"version", "followsScript", "seconds", "missing", "due", "shots"}
EXPECTED_SHOT_KEYS = {
    "no", "id", "seconds", "title", "visual", "narration",
    "segmentIds", "nextNarration", "due", "asset", "image",
    "reshoot", "screenText", "sound", "unread",
}

def _sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def _make_app(tmp_path: Path, monkeypatch, *, with_asset_index: bool = False):
    media_root = tmp_path / "media"
    media_root.mkdir(exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    store = ProjectStore(tmp_path / "state")
    asset_index_path = store.state_dir / "asset-library" / "index.json"
    app = types.SimpleNamespace(
        store=store,
        asset_index_path=asset_index_path,
        media_review=MediaReview(store),
        desk_hooks=types.SimpleNamespace(approval_session=None),
    )
    if with_asset_index:
        _write_asset_index(asset_index_path, [])
    return app, store, media_root


def _write_asset_index(path: Path, assets: list[dict], *, revision: int = 1) -> None:
    index = asset_library_index.empty_index()
    for asset in assets:
        index, _ = asset_library_index.upsert_asset(index, asset)
    index["revision"] = max(int(index["revision"]), revision)
    write_json_atomic(path, index, fsync=True, cleanup="always")


def _asset_entry(asset_id: str, title: str) -> dict:
    digest = hashlib.sha256(asset_id.encode()).hexdigest()
    return {
        "asset_id": asset_id,
        "source": "demo",
        "source_project": None,
        "source_relative_path": f"clips/{asset_id}.mp4",
        "source_sha256": digest,
        "source_size": 1024,
        "title": title,
        "category": "broll",
        "public_status": "internal",
        "card_path": f"cards/{asset_id}.asset.md",
        "icloud_copy": None,
        "notes": "",
        "tags": [],
        "uses": [],
        "cuts": [],
    }


def _script_segments():
    return [
        {"id": "sg_a1", "title": "开头钩子", "body": "断更一个月，我以为是懒。", "locked": False},
        {"id": "sg_b2", "title": "", "body": "其实是怕：怕发出去没人看。", "locked": False},
        {"id": "sg_c3", "title": "主体推进", "body": "后来我翻了后台，最差的那条也有八百人看过。", "locked": False},
        {"id": "sg_d4", "title": "", "body": "八百人，坐满一个小剧场。", "locked": False},
        {"id": "sg_e5", "title": "结尾与行动", "body": "所以这个月我只定一条规矩：周三录，周四发。", "locked": False},
        {"id": "sg_f6", "title": "", "body": "做得不好，也先发出去。", "locked": False},
    ]


def _board_blocks(seg_blocks: list[dict] | None = None, *, with_unread: bool = False):
    seg_by_id = {b["id"]: b["body"] for b in (seg_blocks or _script_segments())}
    specs = [
        ("sh_1", "一开口就认", 4.2, "坐在窗边没动，屏幕慢慢暗下去", seg_by_id["sg_a1"], "断更 31 天", "现场声，先不放音乐",
         ["sg_a1"], {"assetId": "a-1", "version": 1, "label": "窗边 02", "startMs": 3000, "endMs": 7200}),
        ("sh_2", "把「怕」说具体", 6.0, "俯拍桌面，标题打了又删", seg_by_id["sg_b2"], "改了 9 遍", "键盘声，音乐轻轻进",
         ["sg_b2"], {"assetId": "a-2", "version": 1, "label": "改稿的桌面 01", "startMs": 5000, "endMs": 11000}),
        ("sh_3", "拿数字打脸", 5.1, "后台曲线推近，最低点停一下", seg_by_id["sg_c3"], "最差的一条：800", "音乐压低",
         ["sg_c3"], {"assetId": "a-3", "version": 1, "label": "后台数字 01", "startMs": 2000, "endMs": 7100}),
        ("sh_4", "让八百人看得见", 3.8, "满场灯光，前排有人举手", seg_by_id["sg_d4"], "800 人", "人声推高再落下",
         ["sg_d4"], {"assetId": "a-4", "version": 1, "label": "满场灯光 02", "startMs": 4000, "endMs": 7800}),
        ("sh_5", "立一条规矩", 4.6, "拿起相机，挂到脖子上", seg_by_id["sg_e5"], "周三录，周四发", "鼓点进",
         ["sg_e5"], {"assetId": "a-5", "version": 1, "label": "手里的相机 01", "startMs": None, "endMs": None}),
        ("sh_6", "按下去", 5.0, "手机近景，拇指按下「发布」", seg_by_id["sg_f6"], "发出去了", "按下的一声",
         ["sg_f6"], None),
        ("sh_7", "出门", 3.4, "坐在草地上伸直腿，起身走出画面", "", "周四见", "音乐收尾",
         [], {"assetId": "a-7", "version": 1, "label": "草地歇脚 01", "startMs": 0, "endMs": 3400}),
    ]
    blocks = []
    for sid, title, secs, visual, narration, screen_text, sound, seg_ids, asset in specs:
        lines = [
            f"时长：{secs}",
            f"画面：{visual}",
            f"旁白：{narration}",
            f"屏幕字：{screen_text}",
            f"声音：{sound}",
        ]
        if with_unread and sid == "sh_2":
            lines.insert(3, "备注：保留原声呼吸感")
            lines.append("机位：肩扛微晃")
        blocks.append({
            "id": sid,
            "title": title,
            "body": "\n".join(lines),
            "locked": False,
            "link": {
                "segments": [{"id": x, "digest": _sha(seg_by_id[x])} for x in seg_ids],
                "asset": asset,
                "reshoot": False,
            },
        })
    return blocks


def _seed_local(store: ProjectStore, *, with_board: bool = True, with_unread: bool = False):
    project = store.create_project(title="断更一个月的复盘", platform="抖音")
    segs = _script_segments()
    project = store.save_blocks(
        project["id"], "script", segs,
        base_version=project["documents"]["script"]["version"],
        actor="user", reason="seed_script",
    )
    if with_board:
        project = store.save_blocks(
            project["id"], "storyboard", _board_blocks(segs, with_unread=with_unread),
            base_version=project["documents"]["storyboard"]["version"],
            actor="user", reason="seed_board",
        )
    return project


def _seed_delivered_handoff(
    store: ProjectStore,
    media_root: Path,
    *,
    corrupt_descriptor: bool = False,
    device_id: str = "dev-1",
    job_id: str = "job-board-01",
    shots: list[dict] | None = None,
    delivered_at: str = "2026-12-25T10:00:00Z",
    storyboard_revision: int = 2,
    project: dict | None = None,
):
    if project is None:
        workspace = media_root / f"ws-{job_id}"
        workspace.mkdir(parents=True, exist_ok=True)
        project = store.create_project(title="策划台交来的片子", platform="抖音", local_workspace=str(workspace))
        segs = _script_segments()[:2]
        project = store.save_blocks(
            project["id"], "script", segs,
            base_version=project["documents"]["script"]["version"],
            actor="user", reason="seed_script",
        )
    else:
        workspace = store.local_workspace_path(project["id"])
        project = store.get_project(project["id"])
    workspace_ref = str(workspace.resolve().relative_to(media_root.resolve()))
    revision = project["revision"]
    identity = {
        "job_id": job_id,
        "work_id": "work-1",
        "work_revision": 3,
        "project_id": project["id"],
        "project_revision": revision,
        "catalog_digest": "sha256:" + "a" * 64,
        "confirmation_ref": "conf-1",
    }
    mx_payload = {"identity": identity, "kind": "video_handoff"}
    handoff_digest = video_digest(mx_payload)
    mx = {**mx_payload, "handoff_digest": handoff_digest}

    shot_dir = workspace / "video-inputs" / job_id
    (shot_dir / "shot-images").mkdir(parents=True, exist_ok=True)
    img_bytes = b"\xff\xd8\xff\xe0fakejpeg"
    (shot_dir / "shot-images" / "hs_1.jpg").write_bytes(img_bytes)

    default_shots = [
        {
            "shot": {"shotId": "hs_1", "startSeconds": 0.0, "endSeconds": 4.2},
            "dialogue": "断更一个月，我以为是懒。",
            "subtitle": "断更 31 天",
            "camera": "中景固定",
            "audio": "现场声，先不放音乐",
            "visual": {
                "text": "坐在窗边没动，屏幕慢慢暗下去",
                "image": {"source": "ref", "rightsStatus": "confirmed", "sourceTimeSeconds": 1.0},
            },
        },
        {
            "shot": {"shotId": "hs_2", "startSeconds": 4.2, "endSeconds": 10.2},
            "dialogue": "其实是怕：怕发出去没人看。",
            "subtitle": "改了 9 遍",
            "camera": "俯拍快切",
            "audio": "键盘声",
            "visual": {"text": "俯拍桌面，标题打了又删", "image": None},
        },
    ]

    descriptor = {
        "scope": "video_handoff_v1",
        "storyboardRevision": storyboard_revision,
        "handedAt": delivered_at,
        "binding_id": "bind-1",
        "binding_generation": 1,
        "identity": {
            "jobId": job_id,
            "publicVariantId": "work-1",
            "workRevision": 3,
            "photoProjectId": project["id"],
            "photoProjectRevision": revision,
            "catalogDigest": identity["catalog_digest"],
            "confirmationRef": "conf-1",
        },
        "mxHandoff": mx,
        "shots": shots if shots is not None else default_shots,
    }
    if corrupt_descriptor:
        (shot_dir / "video.json").write_text("{not-json", encoding="utf-8")
    else:
        (shot_dir / "video.json").write_text(json.dumps(descriptor, ensure_ascii=False), encoding="utf-8")

    journal = media_root / ".openclaw-p1a" / "runs"
    journal.mkdir(parents=True, exist_ok=True)
    record = {
        "schema": "p1a_run_record_v1",
        "job_id": job_id,
        "device_id": device_id,
        "project_id": project["id"],
        "project_revision": revision,
        "binding_id": "bind-1",
        "binding_generation": 1,
        "confirmation_ref": "conf-1",
        "handoff_digest": handoff_digest,
        "input_ref": f"video-inputs/{job_id}/video.json",
        "catalog_digest": identity["catalog_digest"],
        "identity": identity,
        "workspace_ref": workspace_ref,
        "project_root_ref": workspace_ref,
        "source_refs": [],
        "steps": [],
        "candidate_ref": None,
        "request_id": "req-1",
        "delivered_at": delivered_at,
    }
    rec_name = hashlib.sha256(job_id.encode()).hexdigest()[:32] + ".json"
    (journal / rec_name).write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    return project, revision


def test_read_shots_matches_example_shape_and_roundtrips_unread_byte_for_byte(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_local(store, with_unread=True)
    before_blocks = copy.deepcopy(store.get_project(project["id"])["documents"]["storyboard"]["blocks"])

    board = sb.read_shots(app, project["id"])
    assert EXPECTED_BOARD_KEYS <= set(board.keys())
    assert len(board["shots"]) == 7
    assert board["seconds"] == 32.1
    assert board["missing"] == [6]
    assert board["due"] == []
    for shot in board["shots"]:
        assert EXPECTED_SHOT_KEYS <= set(shot.keys())

    # Unrecognized lines kept verbatim in unread without breaking other fields (BE-12)
    s2 = board["shots"][1]
    assert s2["unread"] == ["备注：保留原声呼吸感", "机位：肩扛微晃"]
    assert s2["visual"] == "俯拍桌面，标题打了又删"
    assert s2["narration"] == "其实是怕：怕发出去没人看。"
    assert s2["screenText"] == "改了 9 遍"
    assert s2["sound"] == "键盘声，音乐轻轻进"

    # Round-trip rewrite of shot 2 with the exact same visual text leaves every block byte-for-byte identical
    sb.write_shot(
        app, project["id"], "sh_2",
        {"visual": s2["visual"]},
        base_version=board["version"],
    )
    after_blocks = store.get_project(project["id"])["documents"]["storyboard"]["blocks"]
    assert json.dumps(after_blocks, ensure_ascii=False, sort_keys=True) == json.dumps(
        before_blocks, ensure_ascii=False, sort_keys=True
    )


def test_write_shot_only_changes_target_line_and_other_shots_untouched(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_local(store, with_unread=True)
    before_blocks = copy.deepcopy(store.get_project(project["id"])["documents"]["storyboard"]["blocks"])
    board = sb.read_shots(app, project["id"])

    updated = sb.write_shot(
        app, project["id"], "sh_3",
        {"visual": "新画面：后台曲线停在最低点"},
        base_version=board["version"],
    )
    after_blocks = store.get_project(project["id"])["documents"]["storyboard"]["blocks"]

    for idx in (0, 1, 3, 4, 5, 6):
        assert json.dumps(after_blocks[idx], ensure_ascii=False, sort_keys=True) == json.dumps(
            before_blocks[idx], ensure_ascii=False, sort_keys=True
        )
    assert after_blocks[2]["title"] == before_blocks[2]["title"]
    assert after_blocks[2]["link"] == before_blocks[2]["link"]
    before_lines = before_blocks[2]["body"].splitlines()
    after_lines = after_blocks[2]["body"].splitlines()
    assert len(before_lines) == len(after_lines)
    changed_indices = [i for i, (a, b) in enumerate(zip(before_lines, after_lines)) if a != b]
    assert changed_indices == [1]
    assert after_lines[1] == "画面：新画面：后台曲线停在最低点"
    assert updated["shots"][2]["visual"] == "新画面：后台曲线停在最低点"


def test_no_link_exact_match_only_and_never_guesses(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_local(store, with_board=False)
    blocks = [
        {
            "id": "sh_1",
            "title": "精准对上",
            "body": "时长：4.2\n画面：窗边\n旁白：断更一个月，我以为是懒。\n屏幕字：\n声音：",
            "locked": False,
        },
        {
            "id": "sh_2",
            "title": "对不上",
            "body": "时长：3.0\n画面：桌子\n旁白：断更一个月，其实只是懒了一点点\n屏幕字：\n声音：",
            "locked": False,
        },
    ]
    store.save_blocks(project["id"], "storyboard", blocks, base_version=1, actor="user", reason="no_link")

    board = sb.read_shots(app, project["id"])
    assert board["shots"][0]["segmentIds"] == ["sg_a1"]
    assert board["shots"][1]["segmentIds"] == []
    assert board["shots"][1].get("note") == "还没对上"
    assert board["due"] == []


def test_script_edit_marks_only_affected_shots_due_and_insert_does_not_cascade(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_local(store)
    p = store.get_project(project["id"])
    segs = copy.deepcopy(p["documents"]["script"]["blocks"])
    segs[1]["body"] = "其实是怕。上周我录好一条，改了九遍，最后没发。"
    segs[2]["body"] = "后来我去翻后台。最差的那条，也有八百个人看完了开头。"
    segs.insert(3, {"id": "sg_inserted1", "title": "", "body": "这一段是新插在中间的。", "locked": False})
    store.save_blocks(
        project["id"], "script", segs,
        base_version=p["documents"]["script"]["version"],
        actor="user", reason="edit_2_3_insert",
    )

    board = sb.read_shots(app, project["id"])
    assert board["due"] == [2, 3]
    for shot in board["shots"]:
        if shot["no"] in (2, 3):
            assert shot["due"] is True
        else:
            assert shot["due"] is False
            assert shot["nextNarration"] is None
    assert board["shots"][1]["nextNarration"] == "其实是怕。上周我录好一条，改了九遍，最后没发。"
    assert board["shots"][2]["nextNarration"] == "后来我去翻后台。最差的那条，也有八百个人看完了开头。"

    # Follow ONLY shot 2 -> shot 2 clears, shot 3 stays due
    after_one = sb.follow_script(app, project["id"], shot_ids=["sh_2"], base_version=board["version"])
    assert after_one["due"] == [3]
    assert after_one["shots"][1]["due"] is False
    assert after_one["shots"][1]["narration"] == "其实是怕。上周我录好一条，改了九遍，最后没发。"
    assert after_one["shots"][2]["due"] is True

    # Follow shot 3 -> all cleared
    after_both = sb.follow_script(app, project["id"], shot_ids=["sh_3"], base_version=after_one["version"])
    assert after_both["due"] == []
    assert after_both["shots"][2]["due"] is False
    assert after_both["shots"][2]["narration"] == "后来我去翻后台。最差的那条，也有八百个人看完了开头。"


def test_follow_all_creates_one_shot_per_segment_when_empty(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_local(store, with_board=False)
    # Clear default 3 empty storyboard blocks so board has 0 shots
    store.save_blocks(
        project["id"], "storyboard", [],
        base_version=project["documents"]["storyboard"]["version"],
        actor="user", reason="empty_board",
    )
    empty = sb.read_shots(app, project["id"])
    assert empty["shots"] == []

    created = sb.follow_script(app, project["id"], all_shots=True, base_version=empty["version"])
    assert len(created["shots"]) == 6
    assert [s["narration"] for s in created["shots"]] == [b["body"] for b in _script_segments()]
    assert [s["segmentIds"] for s in created["shots"]] == [[b["id"]] for b in _script_segments()]
    assert created["due"] == []
    assert created["missing"] == [1, 2, 3, 4, 5, 6]

    # Refuses all=True when shots already exist
    with pytest.raises(service.ScriptSheetError) as exc_info:
        sb.follow_script(app, project["id"], all_shots=True, base_version=created["version"])
    assert exc_info.value.http_status == 409


def test_upstream_handoff_readonly_text_423_and_overlay_preserves_revision(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch)
    project, rev_before = _seed_delivered_handoff(store, media_root)

    board = sb.read_shots(app, project["id"])
    assert len(board["shots"]) == 2
    s1 = board["shots"][0]
    assert s1["title"] == "坐在窗边没动，屏幕慢慢暗下去"
    assert s1["visual"] == "坐在窗边没动，屏幕慢慢暗下去"
    assert s1["narration"] == "断更一个月，我以为是懒。"
    assert s1["screenText"] == "断更 31 天"
    assert s1["sound"] == "现场声，先不放音乐"
    assert s1["seconds"] == 4.2
    assert isinstance(s1["image"], str) and "/direct/handoff/images/hs_1?v=" in s1["image"]

    # Editing text on upstream board returns 423 upstream_owned
    for field, val in (
        ("title", "改标题"),
        ("visual", "改画面"),
        ("narration", "改旁白"),
        ("screenText", "改字"),
        ("sound", "改声音"),
        ("seconds", 9.0),
    ):
        with pytest.raises(service.ScriptSheetError) as exc_info:
            sb.write_shot(app, project["id"], "hs_1", {field: val}, base_version=board["version"])
        assert exc_info.value.http_status == 423
        assert exc_info.value.code == "upstream_owned"

    # Replacing asset & reshoot writes script-boards/<project>.json and does NOT bump project revision
    new_asset = {"assetId": "a-9", "version": 1, "label": "窗边 09", "startMs": 1000, "endMs": 5200}
    updated = sb.write_shot(
        app, project["id"], "hs_1",
        {"asset": new_asset, "reshoot": True},
        base_version=board["version"],
    )
    assert updated["shots"][0]["asset"] == new_asset
    assert updated["shots"][0]["reshoot"] is True
    assert store.get_project(project["id"])["revision"] == rev_before
    overlay_path = store.state_dir / "script-boards" / f"{project['id']}.json"
    assert overlay_path.is_file()

    # Handoff still readable through read_delivered_handoff
    from studio.direct.handoff_contract import read_delivered_handoff
    assert read_delivered_handoff(store, project["id"], device_id=None) is not None


def test_deleted_asset_message_and_corrupt_index_and_handoff_are_distinct(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    # Only keep a-1..a-5, a-7 is deleted!
    _write_asset_index(
        app.asset_index_path,
        [_asset_entry(f"a-{i}", f"素材 {i}") for i in (1, 2, 3, 4, 5)],
        revision=2,
    )
    project = _seed_local(store)

    board = sb.read_shots(app, project["id"])
    assert board["missing"] == [6]
    assert board["shots"][5]["asset"] is None
    assert board["shots"][6]["asset"] is not None
    assert board["shots"][6].get("note") == "这段素材找不到了"
    assert board["shots"][6].get("assetMissing") is True

    # BE-11: corrupt asset index raises 503 asset_library_unavailable, NOT missing footage
    app.asset_index_path.write_text("{corrupt json", encoding="utf-8")
    with pytest.raises(service.ScriptSheetError) as exc_info:
        sb.read_shots(app, project["id"])
    assert exc_info.value.http_status == 503
    assert exc_info.value.code == "asset_library_unavailable"

    # BE-11: corrupt delivered handoff raises 503 handoff_unreadable, NOT local_only
    up_project, _ = _seed_delivered_handoff(store, media_root, corrupt_descriptor=True, device_id="dev-2", job_id="job-board-bad")
    with pytest.raises(service.ScriptSheetError) as exc_info2:
        sb.read_shots(app, up_project["id"])
    assert exc_info2.value.http_status == 503
    assert exc_info2.value.code == "handoff_unreadable"

    # BE-11: corrupt script-boards overlay raises 503 board_overlay_unreadable
    _write_asset_index(app.asset_index_path, [], revision=3)
    ok_up, _ = _seed_delivered_handoff(store, media_root, job_id="job-board-overlay-bad")
    overlay_path = store.state_dir / "script-boards" / f"{ok_up['id']}.json"
    overlay_path.parent.mkdir(parents=True, exist_ok=True)
    overlay_path.write_text("{broken", encoding="utf-8")
    with pytest.raises(service.ScriptSheetError) as exc_info3:
        sb.read_shots(app, ok_up["id"])
    assert exc_info3.value.http_status == 503
    assert exc_info3.value.code == "board_overlay_unreadable"


def test_upstream_follow_updates_overlay_only_and_bad_duration_goes_to_unread(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch)
    # Local bad duration line goes into unread without breaking other fields (BE-12)
    project = _seed_local(store, with_board=False)
    store.save_blocks(
        project["id"], "storyboard",
        [{
            "id": "sh_bad",
            "title": "坏时长",
            "body": "时长：大约三秒\n画面：窗边\n旁白：断更一个月，我以为是懒。\n屏幕字：hi\n声音：静音",
            "locked": False,
        }],
        base_version=1, actor="user", reason="bad_duration",
    )
    board = sb.read_shots(app, project["id"])
    assert board["shots"][0]["seconds"] == 0.0
    assert board["shots"][0]["unread"] == ["时长：大约三秒"]
    assert board["shots"][0]["visual"] == "窗边"

    # Upstream follow_script writes narration/seconds into overlay and preserves project revision
    up_project, rev_before = _seed_delivered_handoff(store, media_root, job_id="job-board-follow")
    up_before = sb.read_shots(app, up_project["id"])
    # Simulate desk_sheet returning edited script segment 1 (without writing creative-projects.json)
    import importlib.machinery
    import sys

    class FakeSource:
        def read(self, page="script"):
            return {
                "projectId": up_project["id"],
                "version": 5,
                "script": {
                    "segments": [
                        {"id": "sg_a1", "text": "断更一个月，其实只是不敢发。"},
                        {"id": "sg_b2", "text": "其实是怕：怕发出去没人看。"},
                    ]
                },
            }

    parent = types.ModuleType("studio.script_sheet.desk_sheet")
    parent.__spec__ = importlib.machinery.ModuleSpec("studio.script_sheet.desk_sheet", loader=None)
    parent.open_source = lambda a, pid: FakeSource() if pid == up_project["id"] else None
    monkeypatch.setitem(sys.modules, "studio.script_sheet.desk_sheet", parent)

    # First link hs_1 to sg_a1 via overlay using old text digest
    overlay_path = store.state_dir / "script-boards" / f"{up_project['id']}.json"
    overlay_path.parent.mkdir(parents=True, exist_ok=True)
    overlay_path.write_text(json.dumps({
        "schema": "script_board_overlay_v1",
        "projectId": up_project["id"],
        "handoffJobId": "job-board-follow",
        "version": 2,
        "shots": {
            "hs_1": {
                "segments": [{"id": "sg_a1", "digest": _sha("断更一个月，我以为是懒。")}],
                "scriptVersion": 4,
            }
        },
    }, ensure_ascii=False), encoding="utf-8")

    due_board = sb.read_shots(app, up_project["id"])
    assert due_board["due"] == [1]
    assert due_board["shots"][0]["nextNarration"] == "断更一个月，其实只是不敢发。"

    followed = sb.follow_script(app, up_project["id"], shot_ids=["hs_1"], base_version=due_board["version"])
    assert followed["due"] == []
    assert followed["shots"][0]["narration"] == "断更一个月，其实只是不敢发。"
    assert store.get_project(up_project["id"])["revision"] == rev_before
    from studio.direct.handoff_contract import read_delivered_handoff
    assert read_delivered_handoff(store, up_project["id"], device_id=None) is not None


def test_routes_registration_add_part_and_ai_blocks(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch)
    project = _seed_local(store)

    # read_sheet integrates add_part cleanly
    script_view = service.read_sheet(app, project["id"], "script")
    assert script_view["board"] is None
    assert script_view["tabs"]["board"] == {"shots": 7, "missing": 1, "due": 0}
    assert script_view["tabs"]["plan"]["seconds"] == 32.1

    board_view = service.read_sheet(app, project["id"], "board")
    assert board_view["board"] is not None
    assert len(board_view["board"]["shots"]) == 7

    # Routes registered as browser, cost=False
    registry = Registry()
    script_routes.register(registry)
    ops = {o["op"]: o for o in registry.catalog()["operations"]}
    for op in ("script.shot", "script.follow"):
        assert op in ops
        assert ops[op]["authorization"] == "browser"
        assert ops[op]["cost"] is False

    # HTTP-level dispatch for upstream 423 passes Registry response validator
    up_project, _ = _seed_delivered_handoff(store, media_root)
    up_board = sb.read_shots(app, up_project["id"])
    ctx = RequestContext(app=app, headers={}, method="POST", path="/api/desk/run/script.shot", params={}, query="")
    status, body = registry.dispatch(ctx, "script.shot", {
        "projectId": up_project["id"],
        "shotId": "hs_1",
        "baseVersion": up_board["version"],
        "change": {"narration": "不许改"},
    })
    assert status == 423
    assert body["error"]["code"] == "upstream_owned"

    # ai_blocks and save_ai for S14
    blocks = sb.ai_blocks(app, store.get_project(project["id"]))
    assert len(blocks) == 7
    assert blocks[0]["id"] == "sh_1"
    saved_board = sb.save_ai(
        app, project["id"],
        {"sh_1": {"visual": "AI 建议的新画面"}},
        base_version=board_view["board"]["version"],
    )
    assert saved_board["shots"][0]["visual"] == "AI 建议的新画面"


def test_upstream_overlay_concurrent_writes_preserve_both_and_versions(tmp_path, monkeypatch):
    import threading
    import time

    app, store, media_root = _make_app(tmp_path, monkeypatch)
    up_project, _ = _seed_delivered_handoff(store, media_root, job_id="job-board-race")
    pid = up_project["id"]
    start_version = sb.read_shots(app, pid)["version"]

    orig_read = sb._read_overlay
    orig_write = sb._write_overlay
    recorded_versions: list[int] = []
    rec_lock = threading.Lock()

    def slow_read(a, project_id):
        res = orig_read(a, project_id)
        time.sleep(0.002)
        return res

    def spy_write(a, project_id, data):
        with rec_lock:
            recorded_versions.append(int(data["version"]))
        return orig_write(a, project_id, data)

    monkeypatch.setattr(sb, "_read_overlay", slow_read)
    monkeypatch.setattr(sb, "_write_overlay", spy_write)

    # Part A: 20 threads race on the exact same base_version -> 1 wins, 19 get 409
    barrier = threading.Barrier(20)
    race_ok: list[int] = []
    race_conflict: list[int] = []
    res_lock = threading.Lock()

    def race_worker(idx: int):
        barrier.wait()
        shot_id = "hs_1" if idx < 10 else "hs_2"
        asset = {"assetId": f"race-{idx}", "version": 1, "label": f"L{idx}", "startMs": 0, "endMs": 1000}
        try:
            sb.write_shot(app, pid, shot_id, {"asset": asset, "reshoot": idx % 2 == 0}, base_version=start_version)
            with res_lock:
                race_ok.append(idx)
        except service.ScriptSheetError as exc:
            if exc.http_status == 409:
                with res_lock:
                    race_conflict.append(idx)
            else:
                raise

    threads = [threading.Thread(target=race_worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(race_ok) == 1
    assert len(race_conflict) == 19
    assert recorded_versions == [start_version + 1]

    # Part B: 20 threads (10 on hs_1, 10 on hs_2) retry on 409 -> both shots kept, versions consecutive
    sb._overlay_path(app, pid).unlink(missing_ok=True)
    recorded_versions.clear()
    start_v = sb.read_shots(app, pid)["version"]
    barrier2 = threading.Barrier(20)
    errors: list[BaseException] = []

    def retry_worker(idx: int):
        shot_id = "hs_1" if idx < 10 else "hs_2"
        asset = {"assetId": f"a-{idx}", "version": 1, "label": f"L{idx}", "startMs": 0, "endMs": 1000}
        try:
            barrier2.wait()
            for _ in range(200):
                cur = sb.read_shots(app, pid)["version"]
                try:
                    sb.write_shot(app, pid, shot_id, {"asset": asset, "reshoot": True}, base_version=cur)
                    return
                except service.ScriptSheetError as exc:
                    if exc.http_status != 409:
                        raise
            raise AssertionError(f"worker {idx} exceeded retry budget")
        except BaseException as exc:
            with res_lock:
                errors.append(exc)

    threads2 = [threading.Thread(target=retry_worker, args=(i,)) for i in range(20)]
    for t in threads2:
        t.start()
    for t in threads2:
        t.join()

    assert not errors, f"worker errors: {errors!r}"
    assert recorded_versions == list(range(start_v + 1, start_v + 21))
    final_board = sb.read_shots(app, pid)
    assert final_board["version"] == start_v + 20
    by_id = {s["id"]: s for s in final_board["shots"]}
    assert by_id["hs_1"]["asset"]["assetId"] in {f"a-{i}" for i in range(10)}
    assert by_id["hs_2"]["asset"]["assetId"] in {f"a-{i}" for i in range(10, 20)}


def _collect_keys_by_layer(obj, prefix: str = ""):
    out = {}
    if isinstance(obj, dict):
        out[prefix] = sorted(obj.keys())
        for k, v in obj.items():
            if k == "proposal":
                continue
            out.update(_collect_keys_by_layer(v, f"{prefix}.{k}" if prefix else k))
    elif isinstance(obj, list) and obj:
        out.update(_collect_keys_by_layer(obj[0], f"{prefix}[]"))
    return out


def test_write_shot_and_follow_return_exact_same_keys_and_keep_proposals(tmp_path, monkeypatch):
    """S20 r2 item 11: script.shot and script.follow match script.show keys and preserve proposals."""
    from scripts.atomic_write import write_json_atomic

    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_local(store)
    pid = project["id"]
    asks_path = store.state_dir / "script-asks" / f"{pid}.json"
    asks_path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        asks_path,
        {
            "schema": "script_asks_v1",
            "projectId": pid,
            "asks": [
                {
                    "askId": "ask_board_keep",
                    "page": "board",
                    "state": "done",
                    "stopped": False,
                    "items": [
                        {
                            "id": "sh_2",
                            "baseTitle": "把「怕」说具体",
                            "baseText": store.get_project(pid)["documents"]["storyboard"]["blocks"][1]["body"],
                            "text": {"visual": "俯拍桌面，手指停在发送键上"},
                            "used": None,
                            "invented": [],
                        },
                    ],
                }
            ],
        },
        fsync=True,
        cleanup="always",
    )

    show_before = service.read_sheet(app, pid, "board")["board"]
    assert show_before["shots"][1]["proposal"] is not None

    written = sb.write_shot(
        app, pid, "sh_1", {"visual": "坐在窗边抬头看镜头"},
        base_version=show_before["version"],
    )
    show_after_shot = service.read_sheet(app, pid, "board")["board"]
    assert _collect_keys_by_layer(written) == _collect_keys_by_layer(show_after_shot)
    assert written["shots"][1]["proposal"] == show_after_shot["shots"][1]["proposal"]
    assert written["shots"][1]["proposal"] is not None

    followed = sb.follow_script(
        app, pid, shot_ids=["sh_3"], base_version=written["version"],
    )
    show_after_follow = service.read_sheet(app, pid, "board")["board"]
    assert _collect_keys_by_layer(followed) == _collect_keys_by_layer(show_after_follow)
    assert followed["shots"][1]["proposal"] == show_after_follow["shots"][1]["proposal"]
    assert followed["shots"][1]["proposal"] is not None


def _handoff_shot(
    shot_id: str,
    start_s: float,
    end_s: float,
    dialogue: str,
    visual_text: str,
    *,
    own_footage: Any = ...,
) -> dict:
    row = {
        "shot": {"shotId": shot_id, "startSeconds": start_s, "endSeconds": end_s},
        "dialogue": dialogue,
        "subtitle": "",
        "camera": "中景",
        "audio": "现场声",
        "visual": {"text": visual_text, "image": None},
    }
    if own_footage is not ...:
        row["ownFootage"] = own_footage
    return row


def _asset_entry_with_versions(
    asset_id: str,
    title: str,
    versions: list[dict],
) -> dict:
    latest = versions[-1]
    base = _asset_entry(asset_id, title)
    base["source_sha256"] = latest["sha256"]
    base["source_size"] = latest["size"]
    base["versions"] = versions
    return base


def _version_entry(version: int, sha256: str, *, duration_ms: int | None = 12000, size: int = 1024) -> dict:
    entry = {
        **copy.deepcopy(asset_library_index._VERSION_DEFAULTS),
        "version": version,
        "sha256": sha256,
        "size": size,
        "tags": [],
    }
    if duration_ms is not None:
        entry["durationMs"] = duration_ms
    return entry


def test_desk_own_footage_preselects_shot_and_edit_plan_without_writing_overlay(tmp_path, monkeypatch):
    from studio.script_tables import edit_plan

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp1 = hashlib.sha256(b"clip-sample-1").hexdigest()
    a1 = _asset_entry_with_versions("clip-1", "索引原名 01", [_version_entry(1, fp1, duration_ms=10000)])
    _write_asset_index(app.asset_index_path, [a1], revision=2)

    shots = [
        _handoff_shot(
            "hs_1", 0.0, 4.2, "断更一个月，我以为是懒。", "窗边停顿",
            own_footage={"fingerprint": fp1, "startMs": 1200, "endMs": 5400, "title": "窗边原片 01"},
        ),
        _handoff_shot("hs_2", 4.2, 10.2, "其实是怕：怕发出去没人看。", "桌面近景"),
    ]
    project, _ = _seed_delivered_handoff(store, media_root, job_id="job-own-01", shots=shots)
    plain_project, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-own-plain",
        shots=[
            _handoff_shot("hs_1", 0.0, 4.2, "断更一个月，我以为是懒。", "窗边停顿"),
            _handoff_shot("hs_2", 4.2, 10.2, "其实是怕：怕发出去没人看。", "桌面近景"),
        ],
    )

    overlay_path = sb._overlay_path(app, project["id"])
    assert not overlay_path.exists()

    board = sb.read_shots(app, project["id"])
    plain_board = sb.read_shots(app, plain_project["id"])
    assert not overlay_path.exists()

    expected_asset = {
        "assetId": "clip-1",
        "version": 1,
        "label": "窗边原片 01",
        "startMs": 1200,
        "endMs": 5400,
        "by": "desk",
    }
    assert board["shots"][0]["asset"] == expected_asset
    assert board["shots"][0].get("note") is None
    assert board["missing"] == [2]
    # Shot without ownFootage is byte-for-byte identical to existing behavior
    assert json.dumps(board["shots"][1], ensure_ascii=False, sort_keys=True) == json.dumps(
        plain_board["shots"][1], ensure_ascii=False, sort_keys=True
    )

    # edit_plan.read_plan surfaces the desk-preselected asset cleanly
    plan = edit_plan.read_plan(app, project["id"])
    assert plan["rows"][0]["asset"] == expected_asset
    assert plan["rows"][0]["assetState"] == "ok"
    assert plan["rows"][1]["asset"] is None
    assert plan["rows"][1]["assetState"] == "missing"
    assert not overlay_path.exists()


def test_desk_own_footage_matches_exact_old_version_not_latest(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp_v1 = hashlib.sha256(b"clip-ver-1").hexdigest()
    fp_v2 = hashlib.sha256(b"clip-ver-2").hexdigest()
    entry = _asset_entry_with_versions(
        "clip-multi",
        "多版本素材",
        [
            _version_entry(1, fp_v1, duration_ms=10000, size=1000),
            _version_entry(2, fp_v2, duration_ms=20000, size=2000),
        ],
    )
    _write_asset_index(app.asset_index_path, [entry], revision=3)

    shots = [
        _handoff_shot(
            "hs_1", 0.0, 4.0, "断更一个月，我以为是懒。", "旧版片段",
            own_footage={"fingerprint": fp_v1, "startMs": 1000, "endMs": 5000, "title": "旧版标题"},
        ),
        _handoff_shot(
            "hs_2", 4.0, 8.0, "其实是怕：怕发出去没人看。", "超旧版片长",
            own_footage={"fingerprint": fp_v1, "startMs": 8000, "endMs": 15000, "title": "超长旧版"},
        ),
    ]
    project, _ = _seed_delivered_handoff(store, media_root, job_id="job-own-ver", shots=shots)
    board = sb.read_shots(app, project["id"])

    assert board["shots"][0]["asset"] == {
        "assetId": "clip-multi",
        "version": 1,
        "label": "旧版标题",
        "startMs": 1000,
        "endMs": 5000,
        "by": "desk",
    }
    assert board["shots"][1]["asset"] is None
    assert board["shots"][1].get("note") == sb.DESK_OWN_FOOTAGE_INVALID_MESSAGE
    assert board["missing"] == [2]


def test_desk_own_footage_user_override_clear_reshoot_follow_and_rehandoff(tmp_path, monkeypatch):
    import importlib.machinery
    import sys

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp_old_1 = hashlib.sha256(b"desk-old-1").hexdigest()
    fp_old_2 = hashlib.sha256(b"desk-old-2").hexdigest()
    fp_old_3 = hashlib.sha256(b"desk-old-3").hexdigest()
    fp_new = hashlib.sha256(b"desk-new-1").hexdigest()
    fp_user = hashlib.sha256(b"user-picked-1").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [
            _asset_entry_with_versions("desk-a", "素材 A", [_version_entry(1, fp_old_1, duration_ms=12000)]),
            _asset_entry_with_versions("desk-b", "素材 B", [_version_entry(1, fp_old_2, duration_ms=12000)]),
            _asset_entry_with_versions("desk-c", "素材 C", [_version_entry(1, fp_old_3, duration_ms=12000)]),
            _asset_entry_with_versions("desk-d", "素材 D", [_version_entry(1, fp_new, duration_ms=12000)]),
            _asset_entry_with_versions("user-u", "自选素材", [_version_entry(1, fp_user, duration_ms=12000)]),
        ],
        revision=4,
    )

    shots_v1 = [
        _handoff_shot(
            "hs_1", 0.0, 4.0, "断更一个月，我以为是懒。", "镜一",
            own_footage={"fingerprint": fp_old_1, "startMs": 0, "endMs": 4000, "title": "旧选一"},
        ),
        _handoff_shot(
            "hs_2", 4.0, 8.0, "其实是怕：怕发出去没人看。", "镜二",
            own_footage={"fingerprint": fp_old_2, "startMs": 1000, "endMs": 5000, "title": "旧选二"},
        ),
        _handoff_shot(
            "hs_3", 8.0, 12.0, "断更一个月，我以为是懒。", "镜三",
            own_footage={"fingerprint": fp_old_3, "startMs": 2000, "endMs": 6000, "title": "旧选三"},
        ),
    ]
    project, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-re-01", shots=shots_v1,
        delivered_at="2026-12-25T10:00:00Z", storyboard_revision=2,
    )
    pid = project["id"]
    board = sb.read_shots(app, pid)
    assert [s["asset"]["assetId"] for s in board["shots"]] == ["desk-a", "desk-b", "desk-c"]
    assert all(s["asset"]["by"] == "desk" for s in board["shots"])

    # User replaces hs_1 (no "by" key)
    user_asset = {"assetId": "user-u", "version": 1, "label": "我换的片", "startMs": 500, "endMs": 3500}
    board = sb.write_shot(app, pid, "hs_1", {"asset": user_asset}, base_version=board["version"])
    assert board["shots"][0]["asset"] == user_asset
    assert "by" not in board["shots"][0]["asset"]

    # User clears hs_2 (asset: None kept in overlay; does NOT bounce back to ownFootage)
    board = sb.write_shot(app, pid, "hs_2", {"asset": None}, base_version=board["version"])
    assert board["shots"][1]["asset"] is None
    assert board["missing"] == [2]

    # User only marks reshoot on hs_3 -> desk ownFootage stays AND is not persisted into overlay
    board = sb.write_shot(app, pid, "hs_3", {"reshoot": True}, base_version=board["version"])
    assert board["shots"][2]["reshoot"] is True
    assert board["shots"][2]["asset"]["assetId"] == "desk-c"
    assert board["shots"][2]["asset"]["by"] == "desk"
    overlay_path = sb._overlay_path(app, pid)
    overlay_raw = json.loads(overlay_path.read_text(encoding="utf-8"))
    assert "asset" not in overlay_raw["shots"]["hs_3"]

    # follow_script only updates narration/seconds on hs_3 without persisting desk ownFootage
    overlay_raw["shots"]["hs_3"]["segments"] = [{"id": "sg_a1", "digest": _sha("断更一个月，我以为是懒。")}]
    overlay_raw["shots"]["hs_3"]["scriptVersion"] = 1
    overlay_path.write_text(json.dumps(overlay_raw, ensure_ascii=False), encoding="utf-8")

    class FakeSource:
        def read(self, page="script"):
            return {
                "projectId": pid,
                "version": 5,
                "script": {
                    "segments": [
                        {"id": "sg_a1", "text": "更新后的开头一句。"},
                        {"id": "sg_b2", "text": "其实是怕：怕发出去没人看。"},
                    ]
                },
            }

    parent = types.ModuleType("studio.script_sheet.desk_sheet")
    parent.__spec__ = importlib.machinery.ModuleSpec("studio.script_sheet.desk_sheet", loader=None)
    parent.open_source = lambda a, p: FakeSource() if p == pid else None
    monkeypatch.setitem(sys.modules, "studio.script_sheet.desk_sheet", parent)

    due_board = sb.read_shots(app, pid)
    followed = sb.follow_script(app, pid, shot_ids=["hs_3"], base_version=due_board["version"])
    assert followed["shots"][2]["asset"]["assetId"] == "desk-c"
    assert followed["shots"][2]["asset"]["by"] == "desk"
    overlay_after_follow = json.loads(overlay_path.read_text(encoding="utf-8"))
    assert "asset" not in overlay_after_follow["shots"]["hs_3"]

    # Re-handoff with new ownFootage on all 3 shots:
    # hs_1 keeps user's pick, hs_2 stays cleared, hs_3 follows new ownFootage
    shots_v2 = [
        _handoff_shot(
            "hs_1", 0.0, 4.0, "断更一个月，我以为是懒。", "镜一",
            own_footage={"fingerprint": fp_new, "startMs": 100, "endMs": 4100, "title": "新交接一"},
        ),
        _handoff_shot(
            "hs_2", 4.0, 8.0, "其实是怕：怕发出去没人看。", "镜二",
            own_footage={"fingerprint": fp_new, "startMs": 200, "endMs": 4200, "title": "新交接二"},
        ),
        _handoff_shot(
            "hs_3", 8.0, 12.0, "断更一个月，我以为是懒。", "镜三",
            own_footage={"fingerprint": fp_new, "startMs": 300, "endMs": 4300, "title": "新交接三"},
        ),
    ]
    _seed_delivered_handoff(
        store, media_root, job_id="job-re-02", shots=shots_v2,
        delivered_at="2026-12-25T11:00:00Z", storyboard_revision=3, project=project,
    )
    overlay_bytes_before = overlay_path.read_bytes()
    after_re = sb.read_shots(app, pid)
    assert after_re["shots"][0]["asset"] == user_asset
    assert "by" not in after_re["shots"][0]["asset"]
    assert after_re["shots"][1]["asset"] is None
    assert after_re["missing"] == [2]
    assert after_re["shots"][2]["asset"] == {
        "assetId": "desk-d",
        "version": 1,
        "label": "新交接三",
        "startMs": 300,
        "endMs": 4300,
        "by": "desk",
    }
    assert after_re["shots"][2]["reshoot"] is True
    assert overlay_path.read_bytes() == overlay_bytes_before


def test_desk_own_footage_missing_uninitialized_invalid_and_corrupt_index(tmp_path, monkeypatch, caplog):
    import logging

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=False)
    fp_ok = hashlib.sha256(b"clip-ok-1").hexdigest()
    fp_absent = hashlib.sha256(b"clip-absent-1").hexdigest()
    secret_title = "绝密私标题TOKEN991"

    # 1. Index not initialized yet -> missing message, no exception, other shot intact
    p_no_idx, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-no-idx",
        shots=[
            _handoff_shot(
                "hs_1", 0.0, 4.0, "断更一个月，我以为是懒。", "镜一",
                own_footage={"fingerprint": fp_ok, "startMs": 0, "endMs": 3000, "title": "正常标题"},
            ),
            _handoff_shot("hs_2", 4.0, 8.0, "其实是怕：怕发出去没人看。", "镜二"),
        ],
    )
    b_no_idx = sb.read_shots(app, p_no_idx["id"])
    assert b_no_idx["shots"][0]["asset"] is None
    assert b_no_idx["shots"][0].get("note") == sb.DESK_OWN_FOOTAGE_MISSING_MESSAGE
    assert b_no_idx["shots"][1]["asset"] is None
    assert b_no_idx["shots"][1].get("note") is None
    assert b_no_idx["missing"] == [1, 2]
    assert not sb._overlay_path(app, p_no_idx["id"]).exists()

    # 2. Index exists with clip-ok-1 (duration 8000ms) -> absent clip + all invalid variants + good neighbor shot
    _write_asset_index(
        app.asset_index_path,
        [_asset_entry_with_versions("clip-ok", "正常素材", [_version_entry(1, fp_ok, duration_ms=8000)])],
        revision=2,
    )
    bad_cases = [
        ("missing_key", {"fingerprint": fp_ok, "startMs": 0, "endMs": 3000}),
        ("extra_key", {"fingerprint": fp_ok, "startMs": 0, "endMs": 3000, "title": secret_title, "extra": 1}),
        ("reversed_span", {"fingerprint": fp_ok, "startMs": 5000, "endMs": 2000, "title": secret_title}),
        ("equal_span", {"fingerprint": fp_ok, "startMs": 2000, "endMs": 2000, "title": secret_title}),
        ("bad_fingerprint", {"fingerprint": "A" * 64, "startMs": 0, "endMs": 3000, "title": secret_title}),
        ("exceeds_duration", {"fingerprint": fp_ok, "startMs": 1000, "endMs": 8001, "title": secret_title}),
        ("bool_ms", {"fingerprint": fp_ok, "startMs": False, "endMs": 3000, "title": secret_title}),
    ]
    mixed_shots = [
        _handoff_shot(
            "hs_absent", 0.0, 2.0, "断更一个月，我以为是懒。", "缺片",
            own_footage={"fingerprint": fp_absent, "startMs": 0, "endMs": 2000, "title": "本地无此片"},
        ),
    ]
    for idx_case, (case_name, bad_payload) in enumerate(bad_cases, 1):
        mixed_shots.append(
            _handoff_shot(
                f"hs_bad_{idx_case}", 2.0 * idx_case, 2.0 * (idx_case + 1),
                "断更一个月，我以为是懒。", f"坏样例 {case_name}",
                own_footage=bad_payload,
            )
        )
    mixed_shots.append(
        _handoff_shot(
            "hs_good", 20.0, 24.0, "其实是怕：怕发出去没人看。", "好镜",
            own_footage={"fingerprint": fp_ok, "startMs": 1000, "endMs": 5000, "title": "正常命中"},
        )
    )

    p_mixed, _ = _seed_delivered_handoff(store, media_root, job_id="job-mixed", shots=mixed_shots)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=sb.__name__):
        b_mixed = sb.read_shots(app, p_mixed["id"])

    by_id = {s["id"]: s for s in b_mixed["shots"]}
    assert by_id["hs_absent"]["asset"] is None
    assert by_id["hs_absent"].get("note") == sb.DESK_OWN_FOOTAGE_MISSING_MESSAGE
    for idx_case in range(1, len(bad_cases) + 1):
        shot_bad = by_id[f"hs_bad_{idx_case}"]
        assert shot_bad["asset"] is None
        assert shot_bad.get("note") == sb.DESK_OWN_FOOTAGE_INVALID_MESSAGE
    assert by_id["hs_good"]["asset"] == {
        "assetId": "clip-ok",
        "version": 1,
        "label": "正常命中",
        "startMs": 1000,
        "endMs": 5000,
        "by": "desk",
    }
    assert b_mixed["missing"] == list(range(1, len(bad_cases) + 2))
    assert len(caplog.records) == len(bad_cases)
    assert all(secret_title not in rec.getMessage() for rec in caplog.records)

    # 3. Corrupt index still raises 503 asset_library_unavailable (BE-11)
    app.asset_index_path.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(service.ScriptSheetError) as exc_info:
        sb.read_shots(app, p_mixed["id"])
    assert exc_info.value.http_status == 503
    assert exc_info.value.code == "asset_library_unavailable"


def test_desk_own_footage_note_priority_order(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp_ok = hashlib.sha256(b"prio-ok").hexdigest()
    fp_absent = hashlib.sha256(b"prio-absent").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [_asset_entry_with_versions("clip-prio", "优先级素材", [_version_entry(1, fp_ok, duration_ms=10000)])],
        revision=2,
    )

    unmatched_line = "这句旁白在口播稿里完全对不上。"
    shots = [
        _handoff_shot(
            "hs_1", 0.0, 3.0, unmatched_line, "镜一：本人选片丢了",
            own_footage={"fingerprint": fp_absent, "startMs": 0, "endMs": 3000, "title": "不会被用到"},
        ),
        _handoff_shot(
            "hs_2", 3.0, 6.0, unmatched_line, "镜二：策划台没找到",
            own_footage={"fingerprint": fp_absent, "startMs": 0, "endMs": 3000, "title": "本地缺失"},
        ),
        _handoff_shot(
            "hs_3", 6.0, 9.0, unmatched_line, "镜三：策划台读不懂",
            own_footage={"fingerprint": "bad", "startMs": 0, "endMs": 3000, "title": "坏指纹"},
        ),
        _handoff_shot(
            "hs_4", 9.0, 12.0, unmatched_line, "镜四：策划台命中但旁白没对上",
            own_footage={"fingerprint": fp_ok, "startMs": 0, "endMs": 3000, "title": "命中片"},
        ),
    ]
    project, _ = _seed_delivered_handoff(store, media_root, job_id="job-prio", shots=shots)
    pid = project["id"]
    b0 = sb.read_shots(app, pid)
    # Put a deleted user asset on hs_1
    sb.write_shot(
        app, pid, "hs_1",
        {"asset": {"assetId": "deleted-clip", "version": 1, "label": "已删", "startMs": 0, "endMs": 2000}},
        base_version=b0["version"],
    )

    board = sb.read_shots(app, pid)
    assert board["shots"][0].get("assetMissing") is True
    assert board["shots"][0].get("note") == sb.ASSET_LOST_MESSAGE
    assert board["shots"][1].get("note") == sb.DESK_OWN_FOOTAGE_MISSING_MESSAGE
    assert board["shots"][2].get("note") == sb.DESK_OWN_FOOTAGE_INVALID_MESSAGE
    assert board["shots"][3]["asset"]["by"] == "desk"
    assert board["shots"][3].get("note") == sb.UNMATCHED_MESSAGE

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
    public_account_id: str | None = "acct_demo_1",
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
    if public_account_id is not None:
        descriptor["public_account_id"] = public_account_id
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
    plan_item_ref: Any = ...,
    footage_binding_id: Any = ...,
    footage_invalid_reason: Any = ...,
) -> dict:
    row = {
        "shot": {"shotId": shot_id, "startSeconds": start_s, "endSeconds": end_s},
        "dialogue": dialogue,
        "subtitle": "",
        "camera": "中景",
        "audio": "现场声",
        "visual": {"text": visual_text, "image": None},
    }
    if plan_item_ref is not ...:
        row["planItemRef"] = plan_item_ref
    if footage_binding_id is not ...:
        row["footageBindingId"] = footage_binding_id
    if footage_invalid_reason is not ...:
        row["footageInvalidReason"] = footage_invalid_reason
    if own_footage is not ...:
        row["ownFootage"] = own_footage
    return row


def _write_media_clip(media_root: Path, rel_path: str, size: int = 1024) -> Path:
    target = media_root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"v" * size)
    return target


def _asset_entry_with_versions(
    asset_id: str,
    title: str,
    versions: list[dict],
    *,
    media_root: Path | None = None,
) -> dict:
    latest = versions[-1]
    base = _asset_entry(asset_id, title)
    base["source_sha256"] = latest["sha256"]
    base["source_size"] = latest["size"]
    base["versions"] = versions
    if media_root is not None:
        _write_media_clip(media_root, base["source_relative_path"], size=latest["size"])
    return base


def _version_entry(
    version: int,
    sha256: str,
    *,
    duration_ms: int | None = 12000,
    size: int = 1024,
    locations: list[dict] | None = None,
) -> dict:
    entry = {
        **copy.deepcopy(asset_library_index._VERSION_DEFAULTS),
        "version": version,
        "sha256": sha256,
        "size": size,
        "tags": [],
    }
    if locations is not None:
        entry["locations"] = locations
    if duration_ms is not None:
        entry["durationMs"] = duration_ms
    return entry


def _seed_sent_trip(
    app,
    *,
    trip_id: str,
    revision: int,
    clips: dict[str, dict[str, str]],
    withdrawn: bool = False,
) -> None:
    from scripts.intake import trip_text

    state = {
        "version": 1,
        "name": "测试趟次",
        "picks": {},
        "clips": {},
        "edits": {},
        "sent": {
            "at": "2026-12-28T10:00:00Z",
            "name": "测试趟次",
            "receipt": {
                "tripId": trip_id,
                "result": "ok",
                "revision": revision,
                "clipCount": len(clips),
                "lineCount": 1,
                "receivedAt": "2026-12-28T10:00:01Z",
            },
            "clips": clips,
            "rows": {},
        },
        "sending": None,
        "withdrawnByUser": withdrawn,
    }
    trip_text._write_trip_state(app, trip_id, state)


def _side(
    public_source_id: str | None,
    title: str | None,
    start_ms: int | None,
    end_ms: int | None,
    *,
    decided_by: str = "person",
    decided_on: str = "web",
    updated_at: str | None = "2026-12-28T11:00:00Z",
    thumb_url: str | None = None,
    footage_binding_id: Any = ...,
) -> dict:
    out: dict[str, Any] = {
        "publicSourceId": public_source_id,
        "title": title,
        "startMs": start_ms,
        "endMs": end_ms,
        "thumbUrl": thumb_url,
        "decidedBy": decided_by,
        "decidedOn": decided_on,
        "updatedAt": updated_at,
    }
    if footage_binding_id is not ...:
        out["footageBindingId"] = footage_binding_id
    return out


class _FakeWritebackPort:
    """In-memory DeskPort double using real resolve_public_source_id validation."""

    def __init__(self, *, shows: dict[str, dict] | None = None, handler=None) -> None:
        self.shows = dict(shows or {})
        self.handler = handler
        self.show_calls: list[str] = []
        self.writeback_calls: list[dict[str, Any]] = []

    def show(self, work: str, *, version: int | None = None, timeout: float | None = None):
        from studio.script_sheet import desk_port as dp

        raise dp.DeskAway("测试未启用策划台文稿通道", code="not_installed")

    def footage_show(self, trip_id: str, *, timeout: float | None = None):
        self.show_calls.append(trip_id)
        return copy.deepcopy(self.shows.get(trip_id))

    def resolve_public_source_id(
        self,
        trip_id: str,
        fingerprint: str,
        *,
        shown=None,
        expected_revision: int | None = None,
        timeout: float | None = None,
    ) -> str:
        from studio.script_sheet import desk_port as dp

        return dp.DeskPort().resolve_public_source_id(
            trip_id,
            fingerprint,
            shown=shown if shown is not None else self.footage_show(trip_id, timeout=timeout),
            expected_revision=expected_revision,
            timeout=timeout,
        )

    def write_back_shot_footage(
        self,
        work: str,
        handoff_job_id: str,
        items,
        *,
        account_id: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        call = {
            "work": work,
            "handoffJobId": handoff_job_id,
            "items": copy.deepcopy(list(items)),
            "accountId": account_id,
        }
        self.writeback_calls.append(call)
        if not items:
            return {"applied": [], "skipped": [], "conflicts": []}
        if self.handler is not None:
            return self.handler(call)
        return {
            "applied": [
                {
                    "planItemRef": item["planItemRef"],
                    "footageBindingId": f"bind_applied_{len(self.writeback_calls):04d}_{idx:04d}",
                }
                for idx, item in enumerate(items, 1)
            ],
            "skipped": [],
            "conflicts": [],
        }


def test_desk_own_footage_preselects_shot_and_edit_plan_without_writing_overlay(tmp_path, monkeypatch):
    from studio.script_tables import edit_plan

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp1 = hashlib.sha256(b"clip-sample-1").hexdigest()
    a1 = _asset_entry_with_versions(
        "clip-1", "索引原名 01", [_version_entry(1, fp1, duration_ms=10000)], media_root=media_root,
    )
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
    _write_media_clip(media_root, "clips/clip-multi-v1.mp4", size=1000)
    _write_media_clip(media_root, "clips/clip-multi-v2.mp4", size=2000)
    entry = _asset_entry_with_versions(
        "clip-multi",
        "多版本素材",
        [
            _version_entry(
                1, fp_v1, duration_ms=10000, size=1000,
                locations=[{"locationId": "local", "kind": "original", "path": "clips/clip-multi-v1.mp4"}],
            ),
            _version_entry(
                2, fp_v2, duration_ms=20000, size=2000,
                locations=[{"locationId": "local", "kind": "original", "path": "clips/clip-multi-v2.mp4"}],
            ),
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
    assert board["shots"][1].get("note") == sb.DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE
    assert board["missing"] == [2]


def test_desk_own_footage_user_override_clear_reshoot_follow_and_rehandoff(tmp_path, monkeypatch):
    import importlib.machinery
    import sys
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp_old_1 = hashlib.sha256(b"desk-old-1").hexdigest()
    fp_old_2 = hashlib.sha256(b"desk-old-2").hexdigest()
    fp_old_3 = hashlib.sha256(b"desk-old-3").hexdigest()
    fp_new = hashlib.sha256(b"desk-new-1").hexdigest()
    fp_user = hashlib.sha256(b"user-picked-1").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [
            _asset_entry_with_versions("desk-a", "素材 A", [_version_entry(1, fp_old_1, duration_ms=12000)], media_root=media_root),
            _asset_entry_with_versions("desk-b", "素材 B", [_version_entry(1, fp_old_2, duration_ms=12000)], media_root=media_root),
            _asset_entry_with_versions("desk-c", "素材 C", [_version_entry(1, fp_old_3, duration_ms=12000)], media_root=media_root),
            _asset_entry_with_versions("desk-d", "素材 D", [_version_entry(1, fp_new, duration_ms=12000)], media_root=media_root),
            _asset_entry_with_versions("user-u", "自选素材", [_version_entry(1, fp_user, duration_ms=12000)], media_root=media_root),
        ],
        revision=4,
    )
    trip_id = "1111222233334444"
    trip_pub = "ftg_" + "a" * 32
    _seed_sent_trip(
        app,
        trip_id=trip_id,
        revision=2,
        clips={
            "desk-a:1": {"fingerprint": fp_old_1, "sendTitle": "旧选一", "who": ""},
            "desk-b:1": {"fingerprint": fp_old_2, "sendTitle": "旧选二", "who": ""},
            "desk-c:1": {"fingerprint": fp_old_3, "sendTitle": "旧选三", "who": ""},
            "desk-d:1": {"fingerprint": fp_new, "sendTitle": "新交接", "who": ""},
            "user-u:1": {"fingerprint": fp_user, "sendTitle": "自选素材", "who": ""},
        },
    )
    show_payload = {
        "tripId": trip_id,
        "publicRef": trip_pub,
        "revision": 2,
        "clips": [
            {"fingerprint": fp, "publicSourceId": f"{trip_pub}_{fp[:32]}", "live": True}
            for fp in (fp_old_1, fp_old_2, fp_old_3, fp_new, fp_user)
        ],
    }

    def offline_handler(_call):
        raise dp.DeskAway("策划台暂时连不上", code="offline", retry="later")

    fake_port = _FakeWritebackPort(shows={trip_id: show_payload}, handler=offline_handler)
    monkeypatch.setattr(dp, "port_for", lambda _app: fake_port)

    shots_v1 = [
        _handoff_shot(
            "hs_1", 0.0, 4.0, "断更一个月，我以为是懒。", "镜一",
            plan_item_ref="pi_1", footage_binding_id="bind_v1_0000000001",
            own_footage={"fingerprint": fp_old_1, "startMs": 0, "endMs": 4000, "title": "旧选一"},
        ),
        _handoff_shot(
            "hs_2", 4.0, 8.0, "其实是怕：怕发出去没人看。", "镜二",
            plan_item_ref="pi_2", footage_binding_id="bind_v1_0000000002",
            own_footage={"fingerprint": fp_old_2, "startMs": 1000, "endMs": 5000, "title": "旧选二"},
        ),
        _handoff_shot(
            "hs_3", 8.0, 12.0, "断更一个月，我以为是懒。", "镜三",
            plan_item_ref="pi_3", footage_binding_id="bind_v1_0000000003",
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

    # Shot 1: manual edit stays unsent while offline, preserving baseBindingId
    user_asset = {"assetId": "user-u", "version": 1, "label": "我换的片", "startMs": 500, "endMs": 3500}
    board = sb.write_shot(
        app, pid, "hs_1", {"asset": user_asset},
        base_version=board["version"], plan_item_ref="pi_1", handoff_job_id="job-re-01",
    )
    assert board["shots"][0]["asset"] == user_asset
    assert "by" not in board["shots"][0]["asset"]
    assert board["shots"][0]["syncStatus"] == "error"
    assert len(fake_port.writeback_calls) == 1

    # Shot 2: explicit clear (asset: None) kept locally, never sent, never treated as choose_web
    board = sb.write_shot(
        app, pid, "hs_2", {"asset": None},
        base_version=board["version"], plan_item_ref="pi_2", handoff_job_id="job-re-01",
    )
    assert board["shots"][1]["asset"] is None
    assert board["shots"][1]["syncStatus"] == "local_cleared"
    assert board["missing"] == [2]
    assert len(fake_port.writeback_calls) == 1

    # Shot 3: reshoot only -> desk ownFootage stays, NOT persisted in overlay, zero writeback
    board = sb.write_shot(
        app, pid, "hs_3", {"reshoot": True},
        base_version=board["version"], plan_item_ref="pi_3", handoff_job_id="job-re-01",
    )
    assert board["shots"][2]["reshoot"] is True
    assert board["shots"][2]["asset"]["assetId"] == "desk-c"
    assert board["shots"][2]["asset"]["by"] == "desk"
    assert len(fake_port.writeback_calls) == 1
    overlay_path = sb._overlay_path(app, pid)
    overlay_raw = json.loads(overlay_path.read_text(encoding="utf-8"))
    assert "asset" not in overlay_raw["shots"]["pi_3"]

    # Shot 3: follow_script updates narration/seconds without persisting desk ownFootage or calling writeback
    overlay_raw["shots"]["pi_3"]["segments"] = [{"id": "sg_a1", "digest": _sha("断更一个月，我以为是懒。")}]
    overlay_raw["shots"]["pi_3"]["scriptVersion"] = 1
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
    followed = sb.follow_script(
        app, pid, shot_ids=["hs_3"], base_version=due_board["version"],
        handoff_job_id="job-re-01", plan_item_refs={"hs_3": "pi_3"},
    )
    assert followed["shots"][2]["asset"]["assetId"] == "desk-c"
    assert followed["shots"][2]["asset"]["by"] == "desk"
    assert len(fake_port.writeback_calls) == 1
    overlay_after_follow = json.loads(overlay_path.read_text(encoding="utf-8"))
    assert "asset" not in overlay_after_follow["shots"]["pi_3"]

    # Re-handoff v2 with new binding + DIFFERENT span on all 3 shots:
    # pi_1 -> explicit conflict_pending (NOT silent local-wins), original baseBindingId & candidate preserved;
    # pi_2 -> stays explicitly cleared;
    # pi_3 -> follows new ownFootage and keeps reshoot=True.
    shots_v2 = [
        _handoff_shot(
            "hs_1", 0.0, 4.0, "断更一个月，我以为是懒。", "镜一",
            plan_item_ref="pi_1", footage_binding_id="bind_v2_0000000001",
            own_footage={"fingerprint": fp_new, "startMs": 100, "endMs": 4100, "title": "新交接一"},
        ),
        _handoff_shot(
            "hs_2", 4.0, 8.0, "其实是怕：怕发出去没人看。", "镜二",
            plan_item_ref="pi_2", footage_binding_id="bind_v2_0000000002",
            own_footage={"fingerprint": fp_new, "startMs": 200, "endMs": 4200, "title": "新交接二"},
        ),
        _handoff_shot(
            "hs_3", 8.0, 12.0, "断更一个月，我以为是懒。", "镜三",
            plan_item_ref="pi_3", footage_binding_id="bind_v2_0000000003",
            own_footage={"fingerprint": fp_new, "startMs": 300, "endMs": 4300, "title": "新交接三"},
        ),
    ]
    _seed_delivered_handoff(
        store, media_root, job_id="job-re-02", shots=shots_v2,
        delivered_at="2026-12-25T11:00:00Z", storyboard_revision=3, project=project,
    )
    after_re = sb.read_shots(app, pid)
    assert len(fake_port.writeback_calls) == 1  # opening page never sends writeback
    assert after_re["shots"][0]["asset"] == user_asset
    assert after_re["shots"][0]["syncStatus"] == "conflict_pending"
    assert after_re["shots"][0]["conflict"] is None  # never fabricates 8-key sides locally
    assert after_re["shots"][0]["note"] == sb.REHANDOFF_DIVERGED_MESSAGE
    ov_v2 = json.loads(overlay_path.read_text(encoding="utf-8"))
    assert ov_v2["shots"]["pi_1"]["baseBindingId"] == "bind_v1_0000000001"
    assert after_re["shots"][1]["asset"] is None
    assert after_re["shots"][1]["syncStatus"] == "local_cleared"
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

    # Re-handoff v3 where web converges to the EXACT same verified (publicSourceId, 500, 3500) on pi_1:
    # clears ONLY asset override on pi_1; second read after convergence does not rewrite overlay bytes.
    shots_v3 = [
        _handoff_shot(
            "hs_1", 0.0, 4.0, "断更一个月，我以为是懒。", "镜一",
            plan_item_ref="pi_1", footage_binding_id="bind_v3_0000000001",
            own_footage={"fingerprint": fp_user, "startMs": 500, "endMs": 3500, "title": "网页新标题"},
        ),
        shots_v2[1],
        shots_v2[2],
    ]
    _seed_delivered_handoff(
        store, media_root, job_id="job-re-03", shots=shots_v3,
        delivered_at="2026-12-25T12:00:00Z", storyboard_revision=4, project=project,
    )
    converged = sb.read_shots(app, pid)
    assert converged["shots"][0]["syncStatus"] is None
    assert converged["shots"][0]["asset"] == {
        "assetId": "user-u",
        "version": 1,
        "label": "网页新标题",
        "startMs": 500,
        "endMs": 3500,
        "by": "desk",
    }
    ov_v3 = json.loads(overlay_path.read_text(encoding="utf-8"))
    assert "pi_1" not in ov_v3["shots"]

    overlay_bytes_before = overlay_path.read_bytes()
    sb.read_shots(app, pid)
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
        [_asset_entry_with_versions("clip-ok", "正常素材", [_version_entry(1, fp_ok, duration_ms=8000)], media_root=media_root)],
        revision=2,
    )
    bad_cases = [
        ("missing_key", {"fingerprint": fp_ok, "startMs": 0, "endMs": 3000}, sb.DESK_OWN_FOOTAGE_INVALID_MESSAGE),
        ("extra_key", {"fingerprint": fp_ok, "startMs": 0, "endMs": 3000, "title": secret_title, "extra": 1}, sb.DESK_OWN_FOOTAGE_INVALID_MESSAGE),
        ("reversed_span", {"fingerprint": fp_ok, "startMs": 5000, "endMs": 2000, "title": secret_title}, sb.DESK_OWN_FOOTAGE_INVALID_MESSAGE),
        ("equal_span", {"fingerprint": fp_ok, "startMs": 2000, "endMs": 2000, "title": secret_title}, sb.DESK_OWN_FOOTAGE_INVALID_MESSAGE),
        ("bad_fingerprint", {"fingerprint": "A" * 64, "startMs": 0, "endMs": 3000, "title": secret_title}, sb.DESK_OWN_FOOTAGE_INVALID_MESSAGE),
        ("exceeds_duration", {"fingerprint": fp_ok, "startMs": 1000, "endMs": 8001, "title": secret_title}, sb.DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE),
        ("bool_ms", {"fingerprint": fp_ok, "startMs": False, "endMs": 3000, "title": secret_title}, sb.DESK_OWN_FOOTAGE_INVALID_MESSAGE),
    ]
    mixed_shots = [
        _handoff_shot(
            "hs_absent", 0.0, 2.0, "断更一个月，我以为是懒。", "缺片",
            own_footage={"fingerprint": fp_absent, "startMs": 0, "endMs": 2000, "title": "本地无此片"},
        ),
    ]
    for idx_case, (case_name, bad_payload, _expected_msg) in enumerate(bad_cases, 1):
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
    for idx_case, (_case_name, _bad_payload, expected_msg) in enumerate(bad_cases, 1):
        shot_bad = by_id[f"hs_bad_{idx_case}"]
        assert shot_bad["asset"] is None
        assert shot_bad.get("note") == expected_msg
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
        [_asset_entry_with_versions("clip-prio", "优先级素材", [_version_entry(1, fp_ok, duration_ms=10000)], media_root=media_root)],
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


# ---------------------------------------------------------------------------
# PG_R329 C2: migration, planItemRef sync, writeback, conflicts, G7 reasons
# ---------------------------------------------------------------------------


def test_migrate_legacy_overlay_by_position_once(tmp_path, monkeypatch):
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp1 = hashlib.sha256(b"mig-clip-1").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [_asset_entry_with_versions("clip-m1", "迁移片", [_version_entry(1, fp1, duration_ms=10000)], media_root=media_root)],
        revision=2,
    )
    fake_port = _FakeWritebackPort()
    monkeypatch.setattr(dp, "port_for", lambda _app: fake_port)

    shots = [
        _handoff_shot("hs_1", 0.0, 4.0, "断更一个月，我以为是懒。", "镜一", plan_item_ref="pi_m1", footage_binding_id="bind_m_000000000001"),
        _handoff_shot("hs_2", 4.0, 8.0, "其实是怕：怕发出去没人看。", "镜二", plan_item_ref="pi_m2", footage_binding_id="bind_m_000000000002"),
        _handoff_shot("hs_3", 8.0, 12.0, "第三句。", "镜三", plan_item_ref="pi_m3", footage_binding_id=None),
    ]
    # Project with no overlay does not create a file
    p_clean, _ = _seed_delivered_handoff(store, media_root, job_id="job-mig-clean", shots=shots)
    sb.read_shots(app, p_clean["id"])
    assert not sb._overlay_path(app, p_clean["id"]).exists()

    # Project with legacy v1 overlay keyed by shotId
    project, _ = _seed_delivered_handoff(store, media_root, job_id="job-mig-01", shots=shots)
    pid = project["id"]
    overlay_path = sb._overlay_path(app, pid)
    overlay_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_asset = {"assetId": "clip-m1", "version": 1, "label": "旧自选", "startMs": 500, "endMs": 2500}
    overlay_path.write_text(
        json.dumps({
            "schema": sb.OVERLAY_SCHEMA_V1,
            "projectId": pid,
            "handoffJobId": "job-mig-01",
            "version": 4,
            "shots": {
                "hs_1": {"asset": legacy_asset, "reshoot": True},
                "hs_2": {"asset": None},
                "hs_3": {
                    "narration": "改过的旁白",
                    "seconds": 3.5,
                    "segments": [{"id": "sg_a1", "digest": _sha("改过的旁白")}],
                    "scriptVersion": 2,
                },
            },
        }, ensure_ascii=False),
        encoding="utf-8",
    )

    board = sb.read_shots(app, pid)
    assert board["version"] == 5
    assert board["unmatched"] == []
    assert fake_port.writeback_calls == []  # never auto-sends after migration
    assert board["shots"][0]["asset"] == legacy_asset
    assert board["shots"][0]["reshoot"] is True
    assert board["shots"][0]["syncStatus"] == "needs_confirm"
    assert board["shots"][1]["asset"] is None
    assert board["shots"][1]["syncStatus"] == "local_cleared"
    assert board["shots"][2]["narration"] == "改过的旁白"
    assert board["shots"][2]["seconds"] == 3.5

    migrated_disk = json.loads(overlay_path.read_text(encoding="utf-8"))
    assert migrated_disk["schema"] == sb.OVERLAY_SCHEMA
    assert set(migrated_disk["shots"].keys()) == {"pi_m1", "pi_m2", "pi_m3"}
    assert migrated_disk["shots"]["pi_m1"]["needsConfirmation"] is True
    assert migrated_disk["shots"]["pi_m1"]["pendingWriteback"] is False

    # Second open is byte-for-byte identical
    bytes_after_first = overlay_path.read_bytes()
    board2 = sb.read_shots(app, pid)
    assert board2["version"] == 5
    assert overlay_path.read_bytes() == bytes_after_first


def test_report_unmatched_legacy_rows_without_loss(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    # Part A: same handoff with missing row, empty ref, duplicate ref
    shots_a = [
        _handoff_shot("hs_empty", 0.0, 3.0, "第一句", "空引用", plan_item_ref=None, footage_binding_id=None),
        _handoff_shot("hs_dup1", 3.0, 6.0, "第二句", "重一", plan_item_ref="pi_dup", footage_binding_id=None),
        _handoff_shot("hs_dup2", 6.0, 9.0, "第三句", "重二", plan_item_ref="pi_dup", footage_binding_id=None),
        _handoff_shot("hs_ok", 9.0, 12.0, "第四句", "正常", plan_item_ref="pi_ok", footage_binding_id=None),
    ]
    proj_a, _ = _seed_delivered_handoff(store, media_root, job_id="job-unm-a", shots=shots_a)
    pid_a = proj_a["id"]
    ov_a = sb._overlay_path(app, pid_a)
    ov_a.parent.mkdir(parents=True, exist_ok=True)
    saved_asset = {"assetId": "a-lost", "version": 1, "label": "珍贵手改", "startMs": 100, "endMs": 2000}
    ov_a.write_text(
        json.dumps({
            "schema": sb.OVERLAY_SCHEMA_V1,
            "projectId": pid_a,
            "handoffJobId": "job-unm-a",
            "version": 2,
            "shots": {
                "hs_gone": {"asset": saved_asset},
                "hs_empty": {"reshoot": True},
                "hs_dup1": {"asset": saved_asset},
            },
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    board_a = sb.read_shots(app, pid_a)
    unmatched_by_key = {item["legacyKey"]: item for item in board_a["unmatched"]}
    assert set(unmatched_by_key.keys()) == {"hs_gone", "hs_empty", "hs_dup1"}
    assert unmatched_by_key["hs_gone"]["reason"] == "shot_missing"
    assert unmatched_by_key["hs_gone"]["asset"] == saved_asset
    assert unmatched_by_key["hs_empty"]["reason"] == "empty_plan_item_ref"
    assert unmatched_by_key["hs_empty"]["reshoot"] is True
    assert unmatched_by_key["hs_dup1"]["reason"] == "duplicate_plan_item_ref"

    # Reassign hs_gone onto hs_ok (pi_ok) and dismiss hs_empty
    after_reassign = sb.write_shot(
        app, pid_a, "hs_ok",
        base_version=board_a["version"],
        action="reassign_unmatched",
        legacy_key="hs_gone",
        plan_item_ref="pi_ok",
        handoff_job_id="job-unm-a",
    )
    assert after_reassign["shots"][3]["asset"]["assetId"] == "a-lost"
    assert after_reassign["shots"][3]["syncStatus"] == "needs_confirm"
    assert "hs_gone" not in {item["legacyKey"] for item in after_reassign["unmatched"]}

    after_dismiss = sb.write_shot(
        app, pid_a, "hs_ok",
        base_version=after_reassign["version"],
        action="dismiss_unmatched",
        legacy_key="hs_empty",
        handoff_job_id="job-unm-a",
    )
    assert {item["legacyKey"] for item in after_dismiss["unmatched"]} == {"hs_dup1"}

    # Part B: changed handoff -> key collision & unverifiable content match stay in unmatched, never guessed by position
    shots_old = [
        _handoff_shot("hs_1", 0.0, 3.0, "相同台词", "相同画面"),
        _handoff_shot("hs_2", 3.0, 6.0, "相同台词", "相同画面"),
        _handoff_shot("hs_3", 6.0, 9.0, "唯一台词", "唯一画面"),
    ]
    proj_b, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-unm-b1", shots=shots_old,
        delivered_at="2026-12-25T10:00:00Z", storyboard_revision=1,
    )
    pid_b = proj_b["id"]
    ov_b = sb._overlay_path(app, pid_b)
    ov_b.parent.mkdir(parents=True, exist_ok=True)
    ov_b.write_text(
        json.dumps({
            "schema": sb.OVERLAY_SCHEMA_V1,
            "projectId": pid_b,
            "handoffJobId": "job-unm-b1",
            "version": 2,
            "shots": {
                "hs_1": {"reshoot": True},
                "hs_2": {"asset": saved_asset},
                "hs_3": {"reshoot": True},
            },
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    # New handoff has 1 shot matching "相同台词" (so hs_1 and hs_2 collide on pi_col!) and changes hs_3's text
    shots_new = [
        _handoff_shot("hs_1", 0.0, 3.0, "相同台词", "相同画面", plan_item_ref="pi_col", footage_binding_id=None),
        _handoff_shot("hs_2", 3.0, 6.0, "改过的台词", "改过的画面", plan_item_ref="pi_other", footage_binding_id=None),
    ]
    _seed_delivered_handoff(
        store, media_root, job_id="job-unm-b2", shots=shots_new,
        delivered_at="2026-12-25T11:00:00Z", storyboard_revision=2, project=proj_b,
    )
    board_b = sb.read_shots(app, pid_b)
    unm_b = {item["legacyKey"]: item for item in board_b["unmatched"]}
    assert unm_b["hs_1"]["reason"] == "key_collision"
    assert unm_b["hs_2"]["reason"] == "key_collision"
    assert unm_b["hs_3"]["reason"] == "cannot_verify_match"
    assert all(s["reshoot"] is False and s["asset"] is None for s in board_b["shots"])


def test_reorder_follows_plan_item_ref(tmp_path, monkeypatch):
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp1 = hashlib.sha256(b"reord-1").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [_asset_entry_with_versions("clip-r1", "重排素材", [_version_entry(1, fp1, duration_ms=10000)], media_root=media_root)],
        revision=2,
    )
    fake_port = _FakeWritebackPort(handler=lambda _c: (_ for _ in ()).throw(dp.DeskAway("离线", code="offline")))
    monkeypatch.setattr(dp, "port_for", lambda _app: fake_port)

    shots_v1 = [
        _handoff_shot("hs_1", 0.0, 3.0, "一", "镜一", plan_item_ref="pi_1", footage_binding_id="bind_r_000000000001"),
        _handoff_shot("hs_2", 3.0, 6.0, "二", "镜二", plan_item_ref="pi_2", footage_binding_id="bind_r_000000000002"),
        _handoff_shot("hs_3", 6.0, 9.0, "三", "镜三", plan_item_ref="pi_3", footage_binding_id="bind_r_000000000003"),
    ]
    project, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-reord-1", shots=shots_v1,
        delivered_at="2026-12-25T10:00:00Z", storyboard_revision=1,
    )
    pid = project["id"]
    b0 = sb.read_shots(app, pid)
    picked = {"assetId": "clip-r1", "version": 1, "label": "我选的", "startMs": 100, "endMs": 2100}
    b1 = sb.write_shot(
        app, pid, "hs_1", {"asset": picked, "reshoot": True},
        base_version=b0["version"], plan_item_ref="pi_1", handoff_job_id="job-reord-1",
    )
    assert len(fake_port.writeback_calls) == 0  # missing trip -> pre_error, no network call

    # Reorder: pi_1 moves from hs_1 to hs_3 while hs_1 now holds pi_2
    shots_v2 = [
        _handoff_shot("hs_1", 0.0, 3.0, "二", "镜二", plan_item_ref="pi_2", footage_binding_id="bind_r_000000000002"),
        _handoff_shot("hs_2", 3.0, 6.0, "三", "镜三", plan_item_ref="pi_3", footage_binding_id="bind_r_000000000003"),
        _handoff_shot("hs_3", 6.0, 9.0, "一", "镜一", plan_item_ref="pi_1", footage_binding_id="bind_r_000000000001"),
    ]
    _seed_delivered_handoff(
        store, media_root, job_id="job-reord-2", shots=shots_v2,
        delivered_at="2026-12-25T11:00:00Z", storyboard_revision=2, project=project,
    )
    b2 = sb.read_shots(app, pid)
    assert b2["shots"][0]["planItemRef"] == "pi_2" and b2["shots"][0]["asset"] is None and b2["shots"][0]["reshoot"] is False
    assert b2["shots"][2]["planItemRef"] == "pi_1" and b2["shots"][2]["asset"] == picked and b2["shots"][2]["reshoot"] is True

    # Stale browser tab sending old (hs_1, pi_1) or old handoffJobId gets 409
    with pytest.raises(service.ScriptSheetError) as exc_ref:
        sb.write_shot(
            app, pid, "hs_1", {"reshoot": True},
            base_version=b2["version"], plan_item_ref="pi_1", handoff_job_id="job-reord-2",
        )
    assert exc_ref.value.http_status == 409
    assert exc_ref.value.code == "shot_ref_mismatch"

    with pytest.raises(service.ScriptSheetError) as exc_job:
        sb.write_shot(
            app, pid, "hs_3", {"reshoot": False},
            base_version=b2["version"], plan_item_ref="pi_1", handoff_job_id="job-reord-1",
        )
    assert exc_job.value.http_status == 409
    assert exc_job.value.code == "handoff_changed"


def test_same_span_clears_only_asset_override(tmp_path, monkeypatch):
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp1 = hashlib.sha256(b"same-span-1").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [_asset_entry_with_versions("clip-s1", "同段素材", [_version_entry(1, fp1, duration_ms=10000)], media_root=media_root)],
        revision=2,
    )
    trip_a = "aaaa1111bbbb2222"
    pub_a = "ftg_" + "1" * 32
    psid_a = f"{pub_a}_{fp1[:32]}"
    _seed_sent_trip(app, trip_id=trip_a, revision=1, clips={"clip-s1:1": {"fingerprint": fp1, "sendTitle": "同段素材", "who": ""}})

    # Part A: manual confirmation on same span still goes to server (in case web was AI), clears only asset override, keeps reshoot
    fake_port = _FakeWritebackPort(
        shows={trip_a: {"tripId": trip_a, "publicRef": pub_a, "revision": 1, "clips": [{"fingerprint": fp1, "publicSourceId": psid_a, "live": True}]}},
        handler=lambda call: {
            "applied": [{"planItemRef": "pi_s1", "footageBindingId": "bind_same_00000001"}],
            "skipped": [],
            "conflicts": [],
        },
    )
    monkeypatch.setattr(dp, "port_for", lambda _app: fake_port)

    shots = [
        _handoff_shot(
            "hs_1", 0.0, 4.0, "第一句", "镜一",
            plan_item_ref="pi_s1", footage_binding_id="bind_same_00000001",
            own_footage={"fingerprint": fp1, "startMs": 1000, "endMs": 4000, "title": "网页名"},
        ),
    ]
    project, _ = _seed_delivered_handoff(store, media_root, job_id="job-same-1", shots=shots)
    pid = project["id"]
    b0 = sb.read_shots(app, pid)
    b1 = sb.write_shot(
        app, pid, "hs_1", {"reshoot": True},
        base_version=b0["version"], plan_item_ref="pi_s1", handoff_job_id="job-same-1",
    )
    b2 = sb.write_shot(
        app, pid, "hs_1",
        {"asset": {"assetId": "clip-s1", "version": 1, "label": "不同标签名", "startMs": 1000, "endMs": 4000}},
        base_version=b1["version"], plan_item_ref="pi_s1", handoff_job_id="job-same-1",
    )
    assert len(fake_port.writeback_calls) == 1
    assert fake_port.writeback_calls[0]["items"][0]["publicSourceId"] == psid_a
    ov = json.loads(sb._overlay_path(app, pid).read_text(encoding="utf-8"))
    assert "asset" not in ov["shots"]["pi_s1"]
    assert ov["shots"]["pi_s1"]["reshoot"] is True
    assert b2["shots"][0]["reshoot"] is True

    # Part B: two trips with same fingerprint -> ambiguous publicSourceId -> never falsely treated as same span
    trip_b = "cccc3333dddd4444"
    _seed_sent_trip(app, trip_id=trip_b, revision=1, clips={"clip-s1:1": {"fingerprint": fp1, "sendTitle": "二趟同名", "who": ""}})
    b3 = sb.write_shot(
        app, pid, "hs_1",
        {"asset": {"assetId": "clip-s1", "version": 1, "label": "网页名", "startMs": 1000, "endMs": 4000}},
        base_version=b2["version"], plan_item_ref="pi_s1", handoff_job_id="job-same-1",
    )
    assert b3["shots"][0]["syncStatus"] == "error"
    assert b3["shots"][0]["syncError"]["code"] == "missing_public_source_id"
    assert b3["shots"][0]["syncError"]["message"] == sb.MISSING_PUBLIC_SOURCE_ID_MESSAGE


def test_writeback_applied_clears_overlay(tmp_path, monkeypatch):
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp1 = hashlib.sha256(b"wb-clip-1").hexdigest()
    fp2 = hashlib.sha256(b"wb-clip-2").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [
            _asset_entry_with_versions("clip-w1", "素材一", [_version_entry(1, fp1, duration_ms=10000)], media_root=media_root),
            _asset_entry_with_versions("clip-w2", "素材二", [_version_entry(1, fp2, duration_ms=10000)], media_root=media_root),
        ],
        revision=2,
    )
    trip_id = "2222333344445555"
    pub_ref = "ftg_" + "b" * 32
    psid1 = f"{pub_ref}_{fp1[:32]}"
    psid2 = f"{pub_ref}_{fp2[:32]}"
    _seed_sent_trip(
        app, trip_id=trip_id, revision=1,
        clips={
            "clip-w1:1": {"fingerprint": fp1, "sendTitle": "素材一", "who": ""},
            "clip-w2:1": {"fingerprint": fp2, "sendTitle": "素材二", "who": ""},
        },
    )
    attempts = {"n": 0}

    def flaky_then_ok(call):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise dp.DeskAway("请求超时", code="timeout", retry="later")
        return {
            "applied": [{"planItemRef": call["items"][0]["planItemRef"], "footageBindingId": f"bind_new_000000000{attempts['n']}"}],
            "skipped": [],
            "conflicts": [],
        }

    fake_port = _FakeWritebackPort(
        shows={
            trip_id: {
                "tripId": trip_id,
                "publicRef": pub_ref,
                "revision": 1,
                "clips": [
                    {"fingerprint": fp1, "publicSourceId": psid1, "live": True},
                    {"fingerprint": fp2, "publicSourceId": psid2, "live": True},
                ],
            }
        },
        handler=flaky_then_ok,
    )
    monkeypatch.setattr(dp, "port_for", lambda _app: fake_port)

    shots = [
        _handoff_shot(
            "hs_1", 0.0, 4.0, "第一句", "镜一",
            plan_item_ref="pi_w1", footage_binding_id="bind_old_0000000001",
            own_footage={"fingerprint": fp1, "startMs": 0, "endMs": 3000, "title": "旧选"},
        ),
    ]
    project, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-wb-1", shots=shots,
        delivered_at="2026-12-25T10:00:00Z", storyboard_revision=1,
    )
    pid = project["id"]
    b0 = sb.read_shots(app, pid)

    # No-change batch produces zero writeback calls
    assert sb._send_writeback_batch(app, pid, []) == {}
    assert sb._send_writeback_batch(app, pid, ["pi_w1"]) == {}
    assert fake_port.writeback_calls == []

    # First attempt times out -> local edit preserved; retry sends byte-identical payload
    picked = {"assetId": "clip-w2", "version": 1, "label": "新选", "startMs": 500, "endMs": 3500}
    b_err = sb.write_shot(
        app, pid, "hs_1", {"asset": picked},
        base_version=b0["version"], plan_item_ref="pi_w1", handoff_job_id="job-wb-1",
    )
    assert b_err["shots"][0]["syncStatus"] == "error"
    assert b_err["shots"][0]["syncError"]["code"] == "timeout"
    assert b_err["shots"][0]["asset"] == picked

    b_ok = sb.write_shot(
        app, pid, "hs_1", base_version=b_err["version"], action="retry",
        plan_item_ref="pi_w1", handoff_job_id="job-wb-1",
    )
    assert len(fake_port.writeback_calls) == 2
    assert fake_port.writeback_calls[0]["items"] == fake_port.writeback_calls[1]["items"]
    assert fake_port.writeback_calls[0]["items"][0]["source"] == "manual"
    assert fake_port.writeback_calls[0]["items"][0]["baseBindingId"] == "bind_old_0000000001"

    # Immediate response shows applied candidate; overlay cleared of asset override, keeps only confirmation marker
    assert b_ok["shots"][0]["asset"] == picked
    assert b_ok["shots"][0]["footageBindingId"] == "bind_new_0000000002"
    assert b_ok["shots"][0]["syncStatus"] == "synced"
    ov_after = json.loads(sb._overlay_path(app, pid).read_text(encoding="utf-8"))
    assert "asset" not in ov_after["shots"]["pi_w1"]
    assert ov_after["shots"]["pi_w1"]["confirmedBindingId"] == "bind_new_0000000002"
    assert ov_after["shots"]["pi_w1"]["confirmedAsset"] == picked
    assert "confirmedSpan" not in ov_after["shots"]["pi_w1"]

    # Reopen before handoff refresh: keeps confirmed asset and span as synced, does NOT revert to old ownFootage, zero resend
    reopen = sb.read_shots(app, pid)
    assert len(fake_port.writeback_calls) == 2
    assert reopen["shots"][0]["asset"] == picked
    assert reopen["shots"][0]["selectedSpan"] == {"startMs": 500, "endMs": 3500}
    assert reopen["shots"][0]["syncStatus"] == "synced"
    assert reopen["shots"][0].get("note") is None
    assert reopen["missing"] == []
    assert reopen["shots"][0]["footageBindingId"] == "bind_new_0000000002"

    # Subsequent manual edit chains baseBindingId from the newly applied binding id
    picked2 = {"assetId": "clip-w2", "version": 1, "label": "再改起止", "startMs": 1000, "endMs": 4000}
    b_next = sb.write_shot(
        app, pid, "hs_1", {"asset": picked2},
        base_version=reopen["version"], plan_item_ref="pi_w1", handoff_job_id="job-wb-1",
    )
    assert fake_port.writeback_calls[2]["items"][0]["baseBindingId"] == "bind_new_0000000002"
    assert b_next["shots"][0]["footageBindingId"] == "bind_new_0000000003"

    # Refreshed handoff catches up -> confirmation marker removed & empty entry deleted
    shots_refreshed = [
        _handoff_shot(
            "hs_1", 0.0, 4.0, "第一句", "镜一",
            plan_item_ref="pi_w1", footage_binding_id="bind_new_0000000003",
            own_footage={"fingerprint": fp2, "startMs": 1000, "endMs": 4000, "title": "网页同步后"},
        ),
    ]
    _seed_delivered_handoff(
        store, media_root, job_id="job-wb-2", shots=shots_refreshed,
        delivered_at="2026-12-25T11:00:00Z", storyboard_revision=2, project=project,
    )
    after_refresh = sb.read_shots(app, pid)
    assert after_refresh["shots"][0]["syncStatus"] is None
    assert after_refresh["shots"][0]["asset"]["by"] == "desk"
    ov_clean = json.loads(sb._overlay_path(app, pid).read_text(encoding="utf-8"))
    assert ov_clean["shots"] == {}


def test_conflict_keeps_local_and_other_shot_applies(tmp_path, monkeypatch):
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp1 = hashlib.sha256(b"mix-1").hexdigest()
    fp2 = hashlib.sha256(b"mix-2").hexdigest()
    fp3 = hashlib.sha256(b"mix-3").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [
            _asset_entry_with_versions("c-1", "一", [_version_entry(1, fp1, duration_ms=10000)], media_root=media_root),
            _asset_entry_with_versions("c-2", "二", [_version_entry(1, fp2, duration_ms=10000)], media_root=media_root),
            _asset_entry_with_versions("c-3", "三", [_version_entry(1, fp3, duration_ms=10000)], media_root=media_root),
        ],
        revision=2,
    )
    trip_id = "3333444455556666"
    pub_ref = "ftg_" + "c" * 32
    _seed_sent_trip(
        app, trip_id=trip_id, revision=1,
        clips={
            "c-1:1": {"fingerprint": fp1, "sendTitle": "一", "who": ""},
            "c-2:1": {"fingerprint": fp2, "sendTitle": "二", "who": ""},
            "c-3:1": {"fingerprint": fp3, "sendTitle": "三", "who": ""},
        },
    )
    show_data = {
        "tripId": trip_id,
        "publicRef": pub_ref,
        "revision": 1,
        "clips": [
            {"fingerprint": fp, "publicSourceId": f"{pub_ref}_{fp[:32]}", "live": True}
            for fp in (fp1, fp2, fp3)
        ],
    }

    # First deny all edits so all 3 stay pending for a mixed batch test
    deny_port = _FakeWritebackPort(
        shows={trip_id: show_data},
        handler=lambda _c: (_ for _ in ()).throw(dp.DeskDenied("授权失效", code="auth_denied")),
    )
    monkeypatch.setattr(dp, "port_for", lambda _app: deny_port)

    shots = [
        _handoff_shot("hs_1", 0.0, 3.0, "一", "镜一", plan_item_ref="pi_1", footage_binding_id="bind_mix_00000001"),
        _handoff_shot("hs_2", 3.0, 6.0, "二", "镜二", plan_item_ref="pi_2", footage_binding_id="bind_mix_00000002"),
        _handoff_shot("hs_3", 6.0, 9.0, "三", "镜三", plan_item_ref="pi_3", footage_binding_id="bind_mix_00000003"),
    ]
    project, _ = _seed_delivered_handoff(store, media_root, job_id="job-mix-1", shots=shots)
    pid = project["id"]
    b = sb.read_shots(app, pid)
    for sid, cid, pref in (("hs_1", "c-1", "pi_1"), ("hs_2", "c-2", "pi_2"), ("hs_3", "c-3", "pi_3")):
        b = sb.write_shot(
            app, pid, sid,
            {"asset": {"assetId": cid, "version": 1, "label": cid, "startMs": 100, "endMs": 2100}},
            base_version=b["version"], plan_item_ref=pref, handoff_job_id="job-mix-1",
        )
    assert all(s["syncStatus"] == "error" and s["syncError"]["code"] == "auth_denied" for s in b["shots"])

    # Now send all 3 in one batch: pi_1 conflict, pi_2 applied, pi_3 skipped
    web_side = _side(f"{pub_ref}_{fp2[:32]}", "网页改的", 200, 2200, decided_by="person", decided_on="web")
    desk_side = _side(f"{pub_ref}_{fp1[:32]}", "c-1", 100, 2100, decided_by="person", decided_on="desk")
    mixed_port = _FakeWritebackPort(
        shows={trip_id: show_data},
        handler=lambda _c: {
            "applied": [{"planItemRef": "pi_2", "footageBindingId": "bind_mix_applied2"}],
            "skipped": [{"planItemRef": "pi_3", "reason": "shot_deleted"}],
            "conflicts": [{"planItemRef": "pi_1", "web": web_side, "desk": desk_side}],
        },
    )
    monkeypatch.setattr(dp, "port_for", lambda _app: mixed_port)
    applied_now = sb._send_writeback_batch(app, pid, ["pi_1", "pi_2", "pi_3"])
    assert set(applied_now.keys()) == {"pi_2"}
    assert len(mixed_port.show_calls) == 1  # one footage_show per trip for the whole batch

    after = sb.read_shots(app, pid, _just_applied=applied_now)
    s1, s2, s3 = after["shots"]
    assert s1["syncStatus"] == "conflict"
    assert s1["asset"]["assetId"] == "c-1"
    assert s1["conflict"] == {"web": web_side, "desk": desk_side}
    assert s2["syncStatus"] == "synced"
    assert s2["footageBindingId"] == "bind_mix_applied2"
    assert s3["syncStatus"] == "skipped"
    assert s3["asset"]["assetId"] == "c-3"
    assert s3["syncError"]["code"] == "shot_deleted"
    # Fresh read without _just_applied keeps s2 synced with c-2 (0 missing shots); only s1 conflict counts -> tab reports 1.
    fresh_board = sb.read_shots(app, pid)
    assert fresh_board["missing"] == []
    assert fresh_board["shots"][1]["syncStatus"] == "synced"
    assert fresh_board["shots"][1]["asset"]["assetId"] == "c-2"
    assert fresh_board["shots"][1]["selectedSpan"] == {"startMs": 100, "endMs": 2100}
    tab_sheet = sb.add_part(app, store.get_project(pid), "board", {})
    assert tab_sheet["tabs"]["board"] == {"shots": 3, "missing": 1, "due": 0}


def test_choose_web_clears_without_writeback(tmp_path, monkeypatch):
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp_web = hashlib.sha256(b"cw-web").hexdigest()
    fp_desk = hashlib.sha256(b"cw-desk").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [
            _asset_entry_with_versions("c-web", "网页片", [_version_entry(1, fp_web, duration_ms=10000)], media_root=media_root),
            _asset_entry_with_versions("c-desk", "电脑片", [_version_entry(1, fp_desk, duration_ms=10000)], media_root=media_root),
        ],
        revision=2,
    )
    trip_id = "4444555566667777"
    pub_ref = "ftg_" + "d" * 32
    _seed_sent_trip(
        app, trip_id=trip_id, revision=1,
        clips={
            "c-web:1": {"fingerprint": fp_web, "sendTitle": "网页片", "who": ""},
            "c-desk:1": {"fingerprint": fp_desk, "sendTitle": "电脑片", "who": ""},
        },
    )
    fake_port = _FakeWritebackPort(
        shows={
            trip_id: {
                "tripId": trip_id, "publicRef": pub_ref, "revision": 1,
                "clips": [
                    {"fingerprint": fp_web, "publicSourceId": f"{pub_ref}_{fp_web[:32]}", "live": True},
                    {"fingerprint": fp_desk, "publicSourceId": f"{pub_ref}_{fp_desk[:32]}", "live": True},
                ],
            }
        },
        handler=lambda _c: {
            "applied": [],
            "skipped": [],
            "conflicts": [{
                "planItemRef": "pi_cw",
                "web": _side(f"{pub_ref}_{fp_web[:32]}", "网页片", 0, 3000),
                "desk": _side(f"{pub_ref}_{fp_desk[:32]}", "电脑片", 500, 2500, decided_on="desk"),
            }],
        },
    )
    monkeypatch.setattr(dp, "port_for", lambda _app: fake_port)

    shots = [
        _handoff_shot(
            "hs_1", 0.0, 3.0, "一", "镜一",
            plan_item_ref="pi_cw", footage_binding_id="bind_cw_0000000001",
            own_footage={"fingerprint": fp_web, "startMs": 0, "endMs": 3000, "title": "网页片"},
        ),
    ]
    project, _ = _seed_delivered_handoff(store, media_root, job_id="job-cw-1", shots=shots)
    pid = project["id"]
    b0 = sb.read_shots(app, pid)
    b1 = sb.write_shot(
        app, pid, "hs_1",
        {"asset": {"assetId": "c-desk", "version": 1, "label": "电脑片", "startMs": 500, "endMs": 2500}, "reshoot": True},
        base_version=b0["version"], plan_item_ref="pi_cw", handoff_job_id="job-cw-1",
    )
    assert b1["shots"][0]["syncStatus"] == "conflict"
    assert len(fake_port.writeback_calls) == 1

    # Choose web -> clears asset override & conflict, adopts web clip, preserves reshoot, ZERO extra writeback calls
    b2 = sb.write_shot(
        app, pid, "hs_1", base_version=b1["version"], action="choose_web",
        plan_item_ref="pi_cw", handoff_job_id="job-cw-1",
    )
    assert len(fake_port.writeback_calls) == 1
    assert b2["shots"][0]["syncStatus"] is None
    assert b2["shots"][0]["conflict"] is None
    assert b2["shots"][0]["asset"]["assetId"] == "c-web"
    assert b2["shots"][0]["asset"]["by"] == "desk"
    assert b2["shots"][0]["reshoot"] is True


def test_choose_desk_retries_current_binding_and_new_key(tmp_path, monkeypatch):
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp_web1 = hashlib.sha256(b"cd-web-1").hexdigest()
    fp_web2 = hashlib.sha256(b"cd-web-2").hexdigest()
    fp_desk = hashlib.sha256(b"cd-desk").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [
            _asset_entry_with_versions("c-w1", "网一", [_version_entry(1, fp_web1, duration_ms=10000)], media_root=media_root),
            _asset_entry_with_versions("c-w2", "网二", [_version_entry(1, fp_web2, duration_ms=10000)], media_root=media_root),
            _asset_entry_with_versions("c-dk", "电一", [_version_entry(1, fp_desk, duration_ms=10000)], media_root=media_root),
        ],
        revision=2,
    )
    trip_id = "5555666677778888"
    pub_ref = "ftg_" + "e" * 32
    psid_w1 = f"{pub_ref}_{fp_web1[:32]}"
    psid_w2 = f"{pub_ref}_{fp_web2[:32]}"
    psid_dk = f"{pub_ref}_{fp_desk[:32]}"
    _seed_sent_trip(
        app, trip_id=trip_id, revision=1,
        clips={
            "c-w1:1": {"fingerprint": fp_web1, "sendTitle": "网一", "who": ""},
            "c-w2:1": {"fingerprint": fp_web2, "sendTitle": "网二", "who": ""},
            "c-dk:1": {"fingerprint": fp_desk, "sendTitle": "电一", "who": ""},
        },
    )
    show_data = {
        "tripId": trip_id, "publicRef": pub_ref, "revision": 1,
        "clips": [
            {"fingerprint": fp_web1, "publicSourceId": psid_w1, "live": True},
            {"fingerprint": fp_web2, "publicSourceId": psid_w2, "live": True},
            {"fingerprint": fp_desk, "publicSourceId": psid_dk, "live": True},
        ],
    }

    def conflict_then_apply(call):
        item = call["items"][0]
        if item["baseBindingId"] == "bind_cd_0000000001":
            return {
                "applied": [],
                "skipped": [],
                "conflicts": [{
                    "planItemRef": "pi_cd",
                    "web": _side(psid_w1, "网一", 200, 3200),
                    "desk": _side(psid_dk, "电一", 500, 2500, decided_on="desk"),
                }],
            }
        return {
            "applied": [{"planItemRef": "pi_cd", "footageBindingId": "bind_cd_0000000003"}],
            "skipped": [],
            "conflicts": [],
        }

    fake_port = _FakeWritebackPort(shows={trip_id: show_data}, handler=conflict_then_apply)
    monkeypatch.setattr(dp, "port_for", lambda _app: fake_port)

    shots_v1 = [
        _handoff_shot(
            "hs_1", 0.0, 3.0, "一", "镜一",
            plan_item_ref="pi_cd", footage_binding_id="bind_cd_0000000001",
            own_footage={"fingerprint": fp_web1, "startMs": 0, "endMs": 3000, "title": "旧网"},
        ),
    ]
    project, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-cd-1", shots=shots_v1,
        delivered_at="2026-12-25T10:00:00Z", storyboard_revision=1,
    )
    pid = project["id"]
    b0 = sb.read_shots(app, pid)
    b1 = sb.write_shot(
        app, pid, "hs_1",
        {"asset": {"assetId": "c-dk", "version": 1, "label": "电一", "startMs": 500, "endMs": 2500}},
        base_version=b0["version"], plan_item_ref="pi_cd", handoff_job_id="job-cd-1",
    )
    assert b1["shots"][0]["syncStatus"] == "conflict"
    ov_before = json.loads(sb._overlay_path(app, pid).read_text(encoding="utf-8"))
    old_req_key = ov_before["shots"]["pi_cd"]["requestKey"]

    # 1. Stale handoff snapshot -> refuses to force-write, keeps conflict & local candidate, prompts refresh
    b_stale = sb.write_shot(
        app, pid, "hs_1", base_version=b1["version"], action="choose_desk",
        plan_item_ref="pi_cd", handoff_job_id="job-cd-1",
    )
    assert len(fake_port.writeback_calls) == 1
    assert b_stale["shots"][0]["syncStatus"] == "conflict"
    assert b_stale["shots"][0]["conflict"] is not None
    assert b_stale["shots"][0]["syncError"]["code"] == "refresh_handoff_required"
    assert b_stale["shots"][0]["syncError"]["message"] == sb.REFRESH_HANDOFF_FOR_DESK_MESSAGE

    # 2. Handoff refreshed to a DIFFERENT web segment (changed again) -> refuses to auto-force-write
    shots_changed_again = [
        _handoff_shot(
            "hs_1", 0.0, 3.0, "一", "镜一",
            plan_item_ref="pi_cd", footage_binding_id="bind_cd_0000000099",
            own_footage={"fingerprint": fp_web2, "startMs": 100, "endMs": 2100, "title": "又改了"},
        ),
    ]
    _seed_delivered_handoff(
        store, media_root, job_id="job-cd-2", shots=shots_changed_again,
        delivered_at="2026-12-25T11:00:00Z", storyboard_revision=2, project=project,
    )
    b_after_cd2 = sb.read_shots(app, pid)
    b_again = sb.write_shot(
        app, pid, "hs_1", base_version=b_after_cd2["version"], action="choose_desk",
        plan_item_ref="pi_cd", handoff_job_id="job-cd-2",
    )
    assert len(fake_port.writeback_calls) == 1
    assert b_again["shots"][0]["syncError"]["code"] == "web_changed_again"

    # 3. Handoff refreshed to exact matching web segment -> sends ONLY this shot with current binding id + new requestKey
    shots_matching = [
        _handoff_shot(
            "hs_1", 0.0, 3.0, "一", "镜一",
            plan_item_ref="pi_cd", footage_binding_id="bind_cd_0000000002",
            own_footage={"fingerprint": fp_web1, "startMs": 200, "endMs": 3200, "title": "网一"},
        ),
    ]
    _seed_delivered_handoff(
        store, media_root, job_id="job-cd-3", shots=shots_matching,
        delivered_at="2026-12-25T12:00:00Z", storyboard_revision=3, project=project,
    )
    b_after_cd3 = sb.read_shots(app, pid)
    seen_req_keys: list[str] = []
    orig_send = sb._send_writeback_batch

    def spy_send(*args, **kwargs):
        ov_mid = json.loads(sb._overlay_path(app, pid).read_text(encoding="utf-8"))
        seen_req_keys.append(ov_mid["shots"]["pi_cd"]["requestKey"])
        return orig_send(*args, **kwargs)

    monkeypatch.setattr(sb, "_send_writeback_batch", spy_send)
    b_done = sb.write_shot(
        app, pid, "hs_1", base_version=b_after_cd3["version"], action="choose_desk",
        plan_item_ref="pi_cd", handoff_job_id="job-cd-3",
    )
    assert len(fake_port.writeback_calls) == 2
    assert len(fake_port.writeback_calls[1]["items"]) == 1
    assert fake_port.writeback_calls[1]["items"][0]["baseBindingId"] == "bind_cd_0000000002"
    assert seen_req_keys and seen_req_keys[0] != old_req_key
    assert b_done["shots"][0]["syncStatus"] == "synced"
    assert b_done["shots"][0]["footageBindingId"] == "bind_cd_0000000003"

    # 4. Confirmed null binding: web cleared (publicSourceId=None), refreshed handoff has footageBindingId=None -> sends None
    monkeypatch.setattr(sb, "_send_writeback_batch", orig_send)
    null_calls: list[dict[str, Any]] = []

    def null_conflict_then_apply(call):
        null_calls.append(call)
        if len(null_calls) == 1:
            return {
                "applied": [],
                "skipped": [],
                "conflicts": [{
                    "planItemRef": "pi_cd_null",
                    "web": _side(None, None, None, None, decided_by="person", decided_on="web"),
                    "desk": _side(psid_dk, "电一", 500, 2500, decided_on="desk"),
                }],
            }
        return {
            "applied": [{"planItemRef": "pi_cd_null", "footageBindingId": "bind_cd_null_00001"}],
            "skipped": [],
            "conflicts": [],
        }

    null_port = _FakeWritebackPort(shows={trip_id: show_data}, handler=null_conflict_then_apply)
    monkeypatch.setattr(dp, "port_for", lambda _app: null_port)
    proj_null, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-cdn-1",
        shots=[_handoff_shot(
            "hs_1", 0.0, 3.0, "一", "镜一",
            plan_item_ref="pi_cd_null", footage_binding_id="bind_old_null_0001",
            own_footage={"fingerprint": fp_web1, "startMs": 0, "endMs": 3000, "title": "旧网"},
        )],
        delivered_at="2026-12-25T10:00:00Z", storyboard_revision=1,
    )
    bn0 = sb.read_shots(app, proj_null["id"])
    bn1 = sb.write_shot(
        app, proj_null["id"], "hs_1",
        {"asset": {"assetId": "c-dk", "version": 1, "label": "电一", "startMs": 500, "endMs": 2500}},
        base_version=bn0["version"], plan_item_ref="pi_cd_null", handoff_job_id="job-cdn-1",
    )
    assert bn1["shots"][0]["syncStatus"] == "conflict"
    _seed_delivered_handoff(
        store, media_root, job_id="job-cdn-2",
        shots=[_handoff_shot(
            "hs_1", 0.0, 3.0, "一", "镜一",
            plan_item_ref="pi_cd_null", footage_binding_id=None,
        )],
        delivered_at="2026-12-25T11:00:00Z", storyboard_revision=2, project=proj_null,
    )
    bn_refreshed = sb.read_shots(app, proj_null["id"])
    bn2 = sb.write_shot(
        app, proj_null["id"], "hs_1",
        base_version=bn_refreshed["version"], action="choose_desk",
        plan_item_ref="pi_cd_null", handoff_job_id="job-cdn-2",
    )
    assert len(null_calls) == 2
    assert null_calls[1]["items"][0]["baseBindingId"] is None
    assert bn2["shots"][0]["syncStatus"] == "synced"
    assert bn2["shots"][0]["footageBindingId"] == "bind_cd_null_00001"


def test_stale_reply_or_missing_current_binding_preserves_edit(tmp_path, monkeypatch):
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp1 = hashlib.sha256(b"sr-1").hexdigest()
    fp2 = hashlib.sha256(b"sr-2").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [
            _asset_entry_with_versions("c-sr1", "片一", [_version_entry(1, fp1, duration_ms=10000)], media_root=media_root),
            _asset_entry_with_versions("c-sr2", "片二", [_version_entry(1, fp2, duration_ms=10000)], media_root=media_root),
        ],
        revision=2,
    )
    trip_id = "6666777788889999"
    pub_ref = "ftg_" + "f" * 32
    _seed_sent_trip(
        app, trip_id=trip_id, revision=1,
        clips={
            "c-sr1:1": {"fingerprint": fp1, "sendTitle": "片一", "who": ""},
            "c-sr2:1": {"fingerprint": fp2, "sendTitle": "片二", "who": ""},
        },
    )
    show_data = {
        "tripId": trip_id, "publicRef": pub_ref, "revision": 1,
        "clips": [
            {"fingerprint": fp1, "publicSourceId": f"{pub_ref}_{fp1[:32]}", "live": True},
            {"fingerprint": fp2, "publicSourceId": f"{pub_ref}_{fp2[:32]}", "live": True},
        ],
    }

    # Part A: late reply arriving after a newer edit (and reorder) must NOT clear the newer edit
    shots_a = [
        _handoff_shot("hs_1", 0.0, 3.0, "一", "镜一", plan_item_ref="pi_sr1", footage_binding_id="bind_sr_0000000001"),
        _handoff_shot("hs_2", 3.0, 6.0, "二", "镜二", plan_item_ref="pi_sr2", footage_binding_id="bind_sr_0000000002"),
    ]
    proj_a, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-sr-1", shots=shots_a,
        delivered_at="2026-12-25T10:00:00Z", storyboard_revision=1,
    )
    pid_a = proj_a["id"]
    edit_b_asset = {"assetId": "c-sr2", "version": 1, "label": "后改的新段", "startMs": 300, "endMs": 3300}

    def slow_first_reply(_call):
        # While reply 1 is in flight (outside overlay_lock), user makes edit 2 and handoff reorders!
        ov_path = sb._overlay_path(app, pid_a)
        with sb.overlay_lock(ov_path):
            ov_now = sb._read_overlay(app, pid_a)
            ov_now["shots"]["pi_sr1"]["asset"] = edit_b_asset
            ov_now["shots"]["pi_sr1"]["editGen"] = int(ov_now["shots"]["pi_sr1"]["editGen"]) + 1
            ov_now["version"] = int(ov_now["version"]) + 1
            sb._write_overlay(app, pid_a, ov_now)
        reordered = [
            _handoff_shot("hs_1", 0.0, 3.0, "二", "镜二", plan_item_ref="pi_sr2", footage_binding_id="bind_sr_0000000002"),
            _handoff_shot("hs_2", 3.0, 6.0, "一", "镜一", plan_item_ref="pi_sr1", footage_binding_id="bind_sr_0000000001"),
        ]
        _seed_delivered_handoff(
            store, media_root, job_id="job-sr-2", shots=reordered,
            delivered_at="2026-12-25T11:00:00Z", storyboard_revision=2, project=proj_a,
        )
        return {
            "applied": [{"planItemRef": "pi_sr1", "footageBindingId": "bind_sr_applied_01"}],
            "skipped": [],
            "conflicts": [],
        }

    monkeypatch.setattr(dp, "port_for", lambda _app: _FakeWritebackPort(shows={trip_id: show_data}, handler=slow_first_reply))
    b0 = sb.read_shots(app, pid_a)
    sb.write_shot(
        app, pid_a, "hs_1",
        {"asset": {"assetId": "c-sr1", "version": 1, "label": "先改的旧段", "startMs": 100, "endMs": 2100}},
        base_version=b0["version"], plan_item_ref="pi_sr1", handoff_job_id="job-sr-1",
    )
    # Newer edit_b_asset is preserved on pi_sr1 (now at hs_2), and its baseBindingId chained to bind_sr_applied_01
    ov_after = json.loads(sb._overlay_path(app, pid_a).read_text(encoding="utf-8"))
    assert ov_after["shots"]["pi_sr1"]["asset"] == edit_b_asset
    assert ov_after["shots"]["pi_sr1"]["pendingWriteback"] is True
    assert ov_after["shots"]["pi_sr1"]["baseBindingId"] == "bind_sr_applied_01"
    assert "pi_sr2" not in ov_after["shots"]

    # Part B: missing footageBindingId field (distinct from explicit null) preserves edit without sending
    shots_missing_bid = [
        _handoff_shot("hs_1", 0.0, 3.0, "一", "镜一", plan_item_ref="pi_nobid"),  # footageBindingId omitted!
    ]
    proj_b, _ = _seed_delivered_handoff(store, media_root, job_id="job-nobid-1", shots=shots_missing_bid)
    pid_b = proj_b["id"]
    port_b = _FakeWritebackPort(shows={trip_id: show_data})
    monkeypatch.setattr(dp, "port_for", lambda _app: port_b)
    bb0 = sb.read_shots(app, pid_b)
    bb1 = sb.write_shot(
        app, pid_b, "hs_1",
        {"asset": {"assetId": "c-sr1", "version": 1, "label": "缺基线保留", "startMs": 100, "endMs": 2100}},
        base_version=bb0["version"], plan_item_ref="pi_nobid", handoff_job_id="job-nobid-1",
    )
    assert port_b.writeback_calls == []
    assert bb1["shots"][0]["asset"]["assetId"] == "c-sr1"
    assert bb1["shots"][0]["syncStatus"] == "error"
    assert bb1["shots"][0]["syncError"]["code"] == "missing_base_binding"


def test_auto_match_never_overwrites_manual(tmp_path, monkeypatch):
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp1 = hashlib.sha256(b"auto-1").hexdigest()
    fp2 = hashlib.sha256(b"auto-2").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [
            _asset_entry_with_versions("c-a1", "手选", [_version_entry(1, fp1, duration_ms=10000)], media_root=media_root),
            _asset_entry_with_versions("c-a2", "自动候选", [_version_entry(1, fp2, duration_ms=10000)], media_root=media_root),
        ],
        revision=2,
    )
    fake_port = _FakeWritebackPort()
    monkeypatch.setattr(dp, "port_for", lambda _app: fake_port)

    shots = [
        _handoff_shot(
            "hs_1", 0.0, 3.0, "一", "已交接选段",
            plan_item_ref="pi_a1", footage_binding_id="bind_a_00000000001",
            own_footage={"fingerprint": fp1, "startMs": 0, "endMs": 3000, "title": "网页选"},
        ),
        _handoff_shot(
            "hs_2", 3.0, 6.0, "二", "失效仍有绑定",
            plan_item_ref="pi_a2", footage_binding_id="bind_a_00000000002",
            footage_invalid_reason="withdrawn",
        ),
        _handoff_shot("hs_3", 6.0, 9.0, "三", "明确留空", plan_item_ref="pi_a3", footage_binding_id=None),
    ]
    project, _ = _seed_delivered_handoff(store, media_root, job_id="job-auto-1", shots=shots)
    pid = project["id"]
    b0 = sb.read_shots(app, pid)
    b1 = sb.write_shot(
        app, pid, "hs_3", {"asset": None},
        base_version=b0["version"], plan_item_ref="pi_a3", handoff_job_id="job-auto-1",
    )

    auto_candidate = {"assetId": "c-a2", "version": 1, "label": "自动候选", "startMs": 0, "endMs": 2000}
    for sid, pref in (("hs_1", "pi_a1"), ("hs_2", "pi_a2"), ("hs_3", "pi_a3")):
        with pytest.raises(service.ScriptSheetError) as exc_src:
            sb.write_shot(
                app, pid, sid, {"asset": auto_candidate},
                base_version=b1["version"], plan_item_ref=pref, handoff_job_id="job-auto-1", source="auto",
            )
        assert exc_src.value.http_status == 403
        assert exc_src.value.code == "manual_source_required"

        with pytest.raises(service.ScriptSheetError) as exc_actor:
            sb.write_shot(
                app, pid, sid, {"asset": auto_candidate},
                base_version=b1["version"], plan_item_ref=pref, handoff_job_id="job-auto-1", actor="ai",
            )
        assert exc_actor.value.http_status == 403
        assert exc_actor.value.code == "manual_source_required"

    # save_ai stays blocked on upstream handoff
    with pytest.raises(service.ScriptSheetError) as exc_ai:
        sb.save_ai(app, pid, {"hs_1": {"visual": "AI 改文字"}}, base_version=b1["version"])
    assert exc_ai.value.http_status == 423
    assert fake_port.writeback_calls == []

    # Verify all protected states are recognized by _is_auto_protected
    up_ctx, up_proj = sb._upstream_handoff(app, pid)
    parsed = sb._parse_handoff_shots(up_ctx, up_proj)
    ov = sb._read_overlay(app, pid)
    assert sb._is_auto_protected(parsed["byRef"]["pi_a1"], None) is True
    assert sb._is_auto_protected(parsed["byRef"]["pi_a2"], None) is True
    assert sb._is_auto_protected(parsed["byRef"]["pi_a3"], ov["shots"]["pi_a3"]) is True


def test_g7_withdrawn_note(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    shots = [
        _handoff_shot(
            "hs_1", 0.0, 4.0, "第一句", "已撤回镜",
            plan_item_ref="pi_w", footage_binding_id="bind_wd_0000000001",
            footage_invalid_reason="withdrawn",
        ),
    ]
    project, _ = _seed_delivered_handoff(store, media_root, job_id="job-g7-wd", shots=shots)
    board = sb.read_shots(app, project["id"])
    assert board["shots"][0]["asset"] is None
    assert board["shots"][0]["footageInvalidReason"] == "withdrawn"
    assert board["shots"][0]["footageReason"] == "withdrawn"
    assert board["shots"][0]["note"] == "这段素材已撤回"


def test_g7_superseded_note(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    shots = [
        _handoff_shot(
            "hs_1", 0.0, 4.0, "第一句", "已换新版镜",
            plan_item_ref="pi_s", footage_binding_id="bind_sp_0000000001",
            footage_invalid_reason="superseded",
        ),
    ]
    project, _ = _seed_delivered_handoff(store, media_root, job_id="job-g7-sp", shots=shots)
    board = sb.read_shots(app, project["id"])
    assert board["shots"][0]["asset"] is None
    assert board["shots"][0]["footageInvalidReason"] == "superseded"
    assert board["shots"][0]["footageReason"] == "superseded"
    assert board["shots"][0]["note"] == "这段素材已换新版"


def test_g7_out_of_range_note(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp = hashlib.sha256(b"g7-oor-clip").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [_asset_entry_with_versions("clip-oor", "短片", [_version_entry(1, fp, duration_ms=5000)], media_root=media_root)],
        revision=2,
    )
    shots = [
        _handoff_shot(
            "hs_1", 0.0, 4.0, "第一句", "服务端标超长",
            plan_item_ref="pi_oor1", footage_binding_id="bind_or_0000000001",
            footage_invalid_reason="out_of_range",
        ),
        _handoff_shot(
            "hs_2", 4.0, 8.0, "第二句", "本机片长超长",
            plan_item_ref="pi_oor2", footage_binding_id="bind_or_0000000002",
            own_footage={"fingerprint": fp, "startMs": 1000, "endMs": 6500, "title": "超长原片"},
        ),
    ]
    project, _ = _seed_delivered_handoff(store, media_root, job_id="job-g7-oor", shots=shots)
    board = sb.read_shots(app, project["id"])
    assert board["shots"][0]["asset"] is None
    assert board["shots"][0]["note"] == "选的这段超出片长"
    assert board["shots"][0]["footageReason"] == "out_of_range"
    assert "footageTrim" not in board["shots"][0]
    assert board["shots"][1]["asset"] is None
    assert board["shots"][1]["note"] == "选的这段超出片长"
    assert board["shots"][1]["footageReason"] == "out_of_range"
    assert board["shots"][1]["footageTrim"] == {
        "assetId": "clip-oor",
        "version": 1,
        "label": "超长原片",
        "durationMs": 5000,
    }

    # Saving a trimmed span within duration restores the shot to normal and removes footageTrim.
    updated = sb.write_shot(
        app,
        project["id"],
        "hs_2",
        {
            "asset": {
                "assetId": "clip-oor",
                "version": 1,
                "label": "超长原片",
                "startMs": 1000,
                "endMs": 5000,
            }
        },
        base_version=board["version"],
        handoff_job_id=board["handoffJobId"],
        plan_item_ref="pi_oor2",
    )
    assert updated["shots"][1]["asset"]["assetId"] == "clip-oor"
    assert updated["shots"][1]["asset"]["endMs"] == 5000
    assert updated["shots"][1]["footageReason"] is None
    assert "footageTrim" not in updated["shots"][1]

    # add_part tab missing count includes both asset-missing and unresolved conflict shots.
    sheet_out = sb.add_part(app, project, "board", {})
    assert sheet_out["tabs"]["board"] == {"shots": 2, "missing": 1, "due": 0}


def test_g7_offline_missing_malformed_and_duration_are_distinct(tmp_path, monkeypatch):
    from scripts.intake import inbox_frame

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp_multi = hashlib.sha256(b"g7-multi-copy").hexdigest()
    fp_offline = hashlib.sha256(b"g7-offline-only").hexdigest()
    fp_missing = hashlib.sha256(b"g7-missing-file").hexdigest()
    fp_short = hashlib.sha256(b"g7-short-clip").hexdigest()

    # Multi-copy clip: one copy on offline external drive + one valid local copy -> ready!
    _write_media_clip(media_root, "clips/multi-local.mp4", size=1024)
    _write_media_clip(media_root, "clips/short.mp4", size=1024)
    # Note: clips/missing-file.mp4 is intentionally NOT created on disk!

    app.archive_roots = {"ext-drive-1": tmp_path / "unplugged-ext-drive-1"}

    assets = [
        _asset_entry_with_versions(
            "clip-multi", "多副本素材",
            [_version_entry(1, fp_multi, duration_ms=10000, size=1024, locations=[
                {"locationId": "ext-drive-1", "kind": "original", "path": "ext/multi.mp4"},
                {"locationId": "local", "kind": "original", "path": "clips/multi-local.mp4"},
            ])],
        ),
        _asset_entry_with_versions(
            "clip-off", "外接盘素材",
            [_version_entry(1, fp_offline, duration_ms=10000, size=1024, locations=[
                {"locationId": "ext-drive-1", "kind": "original", "path": "ext/offline.mp4"},
            ])],
        ),
        _asset_entry_with_versions(
            "clip-miss", "丢文件素材",
            [_version_entry(1, fp_missing, duration_ms=10000, size=1024, locations=[
                {"locationId": "local", "kind": "original", "path": "clips/missing-file.mp4"},
            ])],
        ),
        _asset_entry_with_versions(
            "clip-short", "短素材",
            [_version_entry(1, fp_short, duration_ms=3000, size=1024, locations=[
                {"locationId": "local", "kind": "original", "path": "clips/short.mp4"},
            ])],
        ),
    ]
    # Neither clips/clip-off.mp4 nor clips/clip-miss.mp4 exists on disk
    _write_asset_index(app.asset_index_path, assets, revision=2)

    fp_unknown = hashlib.sha256(b"g7-never-indexed").hexdigest()
    shots = [
        _handoff_shot(
            "hs_1", 0.0, 3.0, "一", "多副本命中", plan_item_ref="pi_1", footage_binding_id="bind_g7_0000000001",
            own_footage={"fingerprint": fp_multi, "startMs": 0, "endMs": 3000, "title": "多副本命中"},
        ),
        _handoff_shot(
            "hs_2", 3.0, 6.0, "二", "外接盘离线", plan_item_ref="pi_2", footage_binding_id="bind_g7_0000000002",
            own_footage={"fingerprint": fp_offline, "startMs": 0, "endMs": 3000, "title": "外接盘"},
        ),
        _handoff_shot(
            "hs_3", 6.0, 9.0, "三", "原片文件丢失", plan_item_ref="pi_3", footage_binding_id="bind_g7_0000000003",
            own_footage={"fingerprint": fp_missing, "startMs": 0, "endMs": 3000, "title": "丢文件"},
        ),
        _handoff_shot(
            "hs_4", 9.0, 12.0, "四", "指纹未命中", plan_item_ref="pi_4", footage_binding_id="bind_g7_0000000004",
            own_footage={"fingerprint": fp_unknown, "startMs": 0, "endMs": 3000, "title": "无指纹"},
        ),
        _handoff_shot(
            "hs_5", 12.0, 15.0, "五", "超出片长", plan_item_ref="pi_5", footage_binding_id="bind_g7_0000000005",
            own_footage={"fingerprint": fp_short, "startMs": 1000, "endMs": 4500, "title": "超长"},
        ),
        _handoff_shot(
            "hs_6", 15.0, 18.0, "六", "结构损坏", plan_item_ref="pi_6", footage_binding_id="bind_g7_0000000006",
            own_footage={"fingerprint": fp_multi, "startMs": 2000, "endMs": 1000, "title": "倒挂"},
        ),
    ]
    project, _ = _seed_delivered_handoff(store, media_root, job_id="job-g7-all", shots=shots)
    board = sb.read_shots(app, project["id"])

    assert board["shots"][0]["asset"]["assetId"] == "clip-multi"
    assert board["shots"][0].get("note") is None
    assert board["shots"][1]["asset"] is None and board["shots"][1]["note"] == "素材盘没插上" and board["shots"][1]["footageReason"] == "offline" and "footageTrim" not in board["shots"][1]
    assert board["shots"][2]["asset"] is None and board["shots"][2]["note"] == "原片不在这台电脑" and board["shots"][2]["footageReason"] == "missing" and "footageTrim" not in board["shots"][2]
    assert board["shots"][3]["asset"] is None and board["shots"][3]["note"] == "原片不在这台电脑" and board["shots"][3]["footageReason"] == "missing" and "footageTrim" not in board["shots"][3]
    assert board["shots"][4]["asset"] is None and board["shots"][4]["note"] == "选的这段超出片长" and board["shots"][4]["footageReason"] == "out_of_range" and board["shots"][4]["footageTrim"] == {"assetId": "clip-short", "version": 1, "label": "超长", "durationMs": 3000}
    assert board["shots"][5]["asset"] is None and board["shots"][5]["note"] == "选的这段读不出来" and board["shots"][5]["footageReason"] == "invalid" and "footageTrim" not in board["shots"][5]

    # Distinctness across all 6 G7 reasons
    all_notes = {
        sb.DESK_OWN_FOOTAGE_WITHDRAWN_MESSAGE,
        sb.DESK_OWN_FOOTAGE_SUPERSEDED_MESSAGE,
        sb.DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE,
        sb.DESK_OWN_FOOTAGE_OFFLINE_MESSAGE,
        sb.DESK_OWN_FOOTAGE_MISSING_MESSAGE,
        sb.DESK_OWN_FOOTAGE_INVALID_MESSAGE,
    }
    assert len(all_notes) == 6

    # Corrupt index still raises 503 asset_library_unavailable instead of claiming all clips missing
    app.asset_index_path.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(service.ScriptSheetError) as exc_503:
        sb.read_shots(app, project["id"])
    assert exc_503.value.http_status == 503
    assert exc_503.value.code == "asset_library_unavailable"


# ---------------------------------------------------------------------------
# PG_R329 C2-fix: 13 review regression tests
# ---------------------------------------------------------------------------


def test_r329_fix01_writeback_uses_descriptor_public_account_id_and_rejects_missing(tmp_path, monkeypatch):
    import sys
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp1 = hashlib.sha256(b"fix01-clip-1").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [_asset_entry_with_versions("c-f1", "账号测试片", [_version_entry(1, fp1, duration_ms=10000)], media_root=media_root)],
        revision=2,
    )
    trip_id = "1010202030304040"
    pub_ref = "ftg_" + "1" * 32
    psid1 = f"{pub_ref}_{fp1[:32]}"
    _seed_sent_trip(app, trip_id=trip_id, revision=1, clips={"c-f1:1": {"fingerprint": fp1, "sendTitle": "账号片", "who": ""}})

    # Recording CLI subprocess so we verify real DeskPort argv carries `--account <public_account_id>`.
    cli_dir = tmp_path / "fake-cli"
    cli_dir.mkdir(parents=True, exist_ok=True)
    calls_path = cli_dir / "calls.jsonl"
    script_path = cli_dir / "cli.py"
    script_path.write_text(
        "\n".join([
            "import json, sys",
            f"calls_path = {str(calls_path)!r}",
            "argv = sys.argv[1:]",
            "stdin_text = sys.stdin.read() if '--input' in argv else ''",
            "with open(calls_path, 'a', encoding='utf-8') as fh:",
            "    fh.write(json.dumps({'argv': argv, 'stdin': stdin_text}, ensure_ascii=False) + '\\n')",
            "if argv[:1] == ['--version'] or argv[:1] == ['version']:",
            "    print(json.dumps({'version': '1.3.4', 'capabilities': ['footage_text_v1']}))",
            "elif argv[:2] == ['works', 'show']:",
            "    print(json.dumps({'ok': True, 'data': {'version': 1, 'segments': [{'id': 'p_111111111111', 'text': '一'}], 'versions': [], 'refs': [], 'nods': []}}))",
            "elif argv[:2] == ['footage', 'show']:",
            f"    print(json.dumps({{'ok': True, 'data': {{'tripId': {trip_id!r}, 'title': 't', 'publicRef': {pub_ref!r}, 'revision': 1, 'receivedAt': '2026-12-28T10:00:00Z', 'clips': [{{'fingerprint': {fp1!r}, 'displayName': '账号片', 'people': None, 'lines': [], 'publicSourceId': {psid1!r}, 'live': True}}]}}}}))",
            "elif argv[:2] == ['handoff', 'draft']:",
            "    print(json.dumps({'ok': True, 'data': {'applied': [{'planItemRef': 'pi_acct_1', 'footageBindingId': 'bind_acct_00000002'}], 'skipped': [], 'conflicts': []}}))",
            "else:",
            "    print(json.dumps({'ok': False, 'error': {'code': 'unknown', 'say': 'unknown'}}))",
            "    sys.exit(2)",
        ]),
        encoding="utf-8",
    )
    real_port = dp.DeskPort([sys.executable, str(script_path)])
    dp.clear_footage_caches()
    monkeypatch.setattr(dp, "port_for", lambda _app: real_port)

    shots = [_handoff_shot("hs_1", 0.0, 4.0, "一", "镜一", plan_item_ref="pi_acct_1", footage_binding_id="bind_acct_00000001")]
    proj_ok, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-fix01-ok", shots=shots, public_account_id="acct_real_01",
    )
    b0 = sb.read_shots(app, proj_ok["id"])
    b1 = sb.write_shot(
        app, proj_ok["id"], "hs_1",
        {"asset": {"assetId": "c-f1", "version": 1, "label": "账号片", "startMs": 100, "endMs": 2100}},
        base_version=b0["version"],
        plan_item_ref="pi_acct_1",
        handoff_job_id="job-fix01-ok",
    )
    assert b1["shots"][0]["syncStatus"] == "synced"
    recorded = [json.loads(line) for line in calls_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    draft_calls = [c for c in recorded if c["argv"][:2] == ["handoff", "draft"]]
    assert len(draft_calls) == 1
    assert "--account" in draft_calls[0]["argv"]
    idx = draft_calls[0]["argv"].index("--account")
    assert draft_calls[0]["argv"][idx + 1] == "acct_real_01"

    # Missing descriptor.public_account_id -> refuse to send, and never guess camelCase/identity/run_record keys!
    assert sb._handoff_writeback_target({
        "identity": {"jobId": "j1", "publicVariantId": "w1", "publicAccountId": "guessed_id", "accountId": "guessed_id2"},
        "descriptor": {"publicAccountId": "guessed_camel", "accountId": "guessed_desc"},
        "run_record": {"public_account_id": "guessed_run", "account_id": "guessed_run2"},
    }) == ("w1", "j1", None)

    proj_no_acct, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-fix01-noacct", shots=shots, public_account_id=None,
    )
    bn0 = sb.read_shots(app, proj_no_acct["id"])
    bn1 = sb.write_shot(
        app, proj_no_acct["id"], "hs_1",
        {"asset": {"assetId": "c-f1", "version": 1, "label": "账号片", "startMs": 100, "endMs": 2100}},
        base_version=bn0["version"],
        plan_item_ref="pi_acct_1",
        handoff_job_id="job-fix01-noacct",
    )
    assert bn1["shots"][0]["syncStatus"] == "error"
    assert bn1["shots"][0]["syncError"]["code"] == "missing_account_id"
    recorded2 = [json.loads(line) for line in calls_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len([c for c in recorded2 if c["argv"][:2] == ["handoff", "draft"]]) == 1


def test_r329_fix02_write_and_follow_require_ref_and_job_and_bump_version_on_rehandoff(tmp_path, monkeypatch):
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp1 = hashlib.sha256(b"fix02-1").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [_asset_entry_with_versions("c-f2", "片二", [_version_entry(1, fp1, duration_ms=10000)], media_root=media_root)],
        revision=2,
    )
    fake_port = _FakeWritebackPort(handler=lambda _c: (_ for _ in ()).throw(dp.DeskAway("离线", code="offline")))
    monkeypatch.setattr(dp, "port_for", lambda _app: fake_port)

    shots_v1 = [
        _handoff_shot("hs_1", 0.0, 3.0, "一", "镜一", plan_item_ref="pi_1", footage_binding_id="bind_f2_0000000001"),
        _handoff_shot("hs_2", 3.0, 6.0, "二", "镜二", plan_item_ref="pi_2", footage_binding_id="bind_f2_0000000002"),
    ]
    project, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-f2-1", shots=shots_v1,
        delivered_at="2026-12-25T10:00:00Z", storyboard_revision=1,
    )
    pid = project["id"]
    b0 = sb.read_shots(app, pid)
    # Create an overlay entry so overlay exists before re-handoff.
    b1 = sb.write_shot(
        app, pid, "hs_1", {"reshoot": True},
        base_version=b0["version"], plan_item_ref="pi_1", handoff_job_id="job-f2-1",
    )
    old_ver = b1["version"]

    # Re-handoff reorders hs_1 <-> hs_2 with NO cleanup triggered.
    shots_v2 = [
        _handoff_shot("hs_1", 0.0, 3.0, "二", "镜二", plan_item_ref="pi_2", footage_binding_id="bind_f2_0000000002"),
        _handoff_shot("hs_2", 3.0, 6.0, "一", "镜一", plan_item_ref="pi_1", footage_binding_id="bind_f2_0000000001"),
    ]
    _seed_delivered_handoff(
        store, media_root, job_id="job-f2-2", shots=shots_v2,
        delivered_at="2026-12-25T11:00:00Z", storyboard_revision=2, project=project,
    )

    # Stale board.js-shaped request (omitting plan_item_ref & handoff_job_id) MUST be rejected with 409, NOT written to pi_2!
    picked = {"assetId": "c-f2", "version": 1, "label": "误写片", "startMs": 100, "endMs": 2100}
    with pytest.raises(service.ScriptSheetError) as exc_stale:
        sb.write_shot(app, pid, "hs_1", {"asset": picked}, base_version=old_ver)
    assert exc_stale.value.http_status == 409

    # Reading after re-handoff MUST bump board version even when no cleanup occurred!
    b2 = sb.read_shots(app, pid)
    assert b2["version"] != old_ver
    assert b2["shots"][0]["planItemRef"] == "pi_2" and b2["shots"][0]["asset"] is None

    # Every write op on ref-enabled handoff board requires BOTH plan_item_ref and handoff_job_id.
    for kwargs in (
        {"change": {"asset": picked}, "base_version": b2["version"]},
        {"change": {"asset": picked}, "base_version": b2["version"], "plan_item_ref": "pi_2"},
        {"change": {"asset": picked}, "base_version": b2["version"], "handoff_job_id": "job-f2-2"},
        {"change": {"reshoot": True}, "base_version": b2["version"]},
        {"change": {"visual": "试图改字"}, "base_version": b2["version"]},
        {"action": "choose_web", "base_version": b2["version"], "plan_item_ref": "pi_2"},
        {"action": "choose_desk", "base_version": b2["version"], "handoff_job_id": "job-f2-2"},
        {"action": "retry", "base_version": b2["version"]},
    ):
        with pytest.raises(service.ScriptSheetError) as exc_req:
            sb.write_shot(app, pid, "hs_1", **kwargs)
        assert exc_req.value.http_status == 409

    # follow_script also requires handoff_job_id + plan_item_refs on ref-enabled handoff board.
    with pytest.raises(service.ScriptSheetError) as exc_fl1:
        sb.follow_script(app, pid, shot_ids=["hs_1"], base_version=b2["version"])
    assert exc_fl1.value.http_status == 409
    with pytest.raises(service.ScriptSheetError) as exc_fl2:
        sb.follow_script(app, pid, shot_ids=["hs_1"], base_version=b2["version"], handoff_job_id="job-f2-2")
    assert exc_fl2.value.http_status == 409
    with pytest.raises(service.ScriptSheetError) as exc_fl3:
        sb.follow_script(
            app, pid, shot_ids=["hs_1"], base_version=b2["version"],
            handoff_job_id="job-f2-2", plan_item_refs={"hs_1": "pi_1"},
        )
    assert exc_fl3.value.http_status == 409


def test_r329_fix03_choose_web_keeps_conflict_web_span_and_empty_until_refresh(tmp_path, monkeypatch):
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp_web = hashlib.sha256(b"fix03-web").hexdigest()
    fp_desk = hashlib.sha256(b"fix03-desk").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [
            _asset_entry_with_versions("c-f3w", "网页片", [_version_entry(1, fp_web, duration_ms=10000)], media_root=media_root),
            _asset_entry_with_versions("c-f3d", "电脑片", [_version_entry(1, fp_desk, duration_ms=10000)], media_root=media_root),
        ],
        revision=2,
    )
    trip_id = "4040505060607070"
    pub_ref = "ftg_" + "3" * 32
    psid_w = f"{pub_ref}_{fp_web[:32]}"
    psid_d = f"{pub_ref}_{fp_desk[:32]}"
    _seed_sent_trip(
        app, trip_id=trip_id, revision=1,
        clips={
            "c-f3w:1": {"fingerprint": fp_web, "sendTitle": "网页片", "who": ""},
            "c-f3d:1": {"fingerprint": fp_desk, "sendTitle": "电脑片", "who": ""},
        },
    )
    show_data = {
        "tripId": trip_id, "publicRef": pub_ref, "revision": 1,
        "clips": [
            {"fingerprint": fp_web, "publicSourceId": psid_w, "live": True},
            {"fingerprint": fp_desk, "publicSourceId": psid_d, "live": True},
        ],
    }

    # Case A: frozen handoff has 0..3000, server conflict web side has 500..2500.
    port_a = _FakeWritebackPort(
        shows={trip_id: show_data},
        handler=lambda _c: {
            "applied": [], "skipped": [],
            "conflicts": [{
                "planItemRef": "pi_f3a",
                "web": _side(psid_w, "网页改后段", 500, 2500, footage_binding_id="bind_f3_web_00002"),
                "desk": _side(psid_d, "电脑片", 1000, 4000, decided_on="desk"),
            }],
        },
    )
    monkeypatch.setattr(dp, "port_for", lambda _app: port_a)
    proj_a, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-f3a-1",
        shots=[_handoff_shot(
            "hs_1", 0.0, 3.0, "一", "镜一",
            plan_item_ref="pi_f3a", footage_binding_id="bind_f3_old_00001",
            own_footage={"fingerprint": fp_web, "startMs": 0, "endMs": 3000, "title": "旧冻结段"},
        )],
    )
    b0 = sb.read_shots(app, proj_a["id"])
    b1 = sb.write_shot(
        app, proj_a["id"], "hs_1",
        {"asset": {"assetId": "c-f3d", "version": 1, "label": "电脑片", "startMs": 1000, "endMs": 4000}},
        base_version=b0["version"], plan_item_ref="pi_f3a", handoff_job_id="job-f3a-1",
    )
    b2 = sb.write_shot(
        app, proj_a["id"], "hs_1",
        base_version=b1["version"], action="choose_web", plan_item_ref="pi_f3a", handoff_job_id="job-f3a-1",
    )
    assert b2["shots"][0]["asset"]["startMs"] == 500
    assert b2["shots"][0]["asset"]["endMs"] == 2500
    assert b2["shots"][0]["selectedSpan"] == {"startMs": 500, "endMs": 2500}
    # Reopen before refresh still shows 500..2500, never falls back to 0..3000!
    b2_reopen = sb.read_shots(app, proj_a["id"])
    assert b2_reopen["shots"][0]["asset"]["startMs"] == 500
    assert b2_reopen["shots"][0]["asset"]["endMs"] == 2500

    # Refresh to newer handoff -> adoptedWeb clears cleanly.
    _seed_delivered_handoff(
        store, media_root, job_id="job-f3a-2", project=proj_a,
        delivered_at="2026-12-25T11:00:00Z", storyboard_revision=3,
        shots=[_handoff_shot(
            "hs_1", 0.0, 3.0, "一", "镜一",
            plan_item_ref="pi_f3a", footage_binding_id="bind_f3_web_00002",
            own_footage={"fingerprint": fp_web, "startMs": 500, "endMs": 2500, "title": "刷新后段"},
        )],
    )
    b3 = sb.read_shots(app, proj_a["id"])
    assert b3["shots"][0]["asset"]["label"] == "刷新后段"
    ov_a = json.loads(sb._overlay_path(app, proj_a["id"]).read_text(encoding="utf-8"))
    assert "pi_f3a" not in ov_a["shots"]

    # Case B: web cleared (empty side) while frozen handoff still has 0..3000 -> choose_web must stay empty!
    port_b = _FakeWritebackPort(
        shows={trip_id: show_data},
        handler=lambda _c: {
            "applied": [], "skipped": [],
            "conflicts": [{
                "planItemRef": "pi_f3b",
                "web": _side(None, None, None, None),
                "desk": _side(psid_d, "电脑片", 1000, 4000, decided_on="desk"),
            }],
        },
    )
    monkeypatch.setattr(dp, "port_for", lambda _app: port_b)
    proj_b, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-f3b-1",
        shots=[_handoff_shot(
            "hs_1", 0.0, 3.0, "一", "镜一",
            plan_item_ref="pi_f3b", footage_binding_id="bind_f3b_old_0001",
            own_footage={"fingerprint": fp_web, "startMs": 0, "endMs": 3000, "title": "旧冻结段"},
        )],
    )
    bb0 = sb.read_shots(app, proj_b["id"])
    bb1 = sb.write_shot(
        app, proj_b["id"], "hs_1",
        {"asset": {"assetId": "c-f3d", "version": 1, "label": "电脑片", "startMs": 1000, "endMs": 4000}},
        base_version=bb0["version"], plan_item_ref="pi_f3b", handoff_job_id="job-f3b-1",
    )
    bb2 = sb.write_shot(
        app, proj_b["id"], "hs_1",
        base_version=bb1["version"], action="choose_web", plan_item_ref="pi_f3b", handoff_job_id="job-f3b-1",
    )
    assert bb2["shots"][0]["asset"] is None
    assert bb2["shots"][0]["selectedSpan"] is None
    assert sb.read_shots(app, proj_b["id"])["shots"][0]["asset"] is None


def test_r329_fix04_late_reply_after_row_delete_and_recreate_never_clears_new_edit(tmp_path, monkeypatch):
    import threading
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp1 = hashlib.sha256(b"fix04-1").hexdigest()
    fp2 = hashlib.sha256(b"fix04-2").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [
            _asset_entry_with_versions("c-f4a", "片一", [_version_entry(1, fp1, duration_ms=10000)], media_root=media_root),
            _asset_entry_with_versions("c-f4b", "片二", [_version_entry(1, fp2, duration_ms=10000)], media_root=media_root),
        ],
        revision=2,
    )
    trip_id = "5050606070708080"
    pub_ref = "ftg_" + "4" * 32
    _seed_sent_trip(
        app, trip_id=trip_id, revision=1,
        clips={
            "c-f4a:1": {"fingerprint": fp1, "sendTitle": "片一", "who": ""},
            "c-f4b:1": {"fingerprint": fp2, "sendTitle": "片二", "who": ""},
        },
    )
    show_data = {
        "tripId": trip_id, "publicRef": pub_ref, "revision": 1,
        "clips": [
            {"fingerprint": fp1, "publicSourceId": f"{pub_ref}_{fp1[:32]}", "live": True},
            {"fingerprint": fp2, "publicSourceId": f"{pub_ref}_{fp2[:32]}", "live": True},
        ],
    }

    proj, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-f4-1",
        shots=[_handoff_shot("hs_1", 0.0, 3.0, "一", "镜一", plan_item_ref="pi_f4", footage_binding_id="bind_f4_0000000001")],
        delivered_at="2026-12-25T10:00:00Z", storyboard_revision=1,
    )
    pid = proj["id"]
    first_in_flight = threading.Event()
    release_first = threading.Event()
    call_count = {"n": 0}

    def aba_handler(call):
        call_count["n"] += 1
        if call_count["n"] == 1:
            first_in_flight.set()
            assert release_first.wait(timeout=5.0)
            return {"applied": [{"planItemRef": "pi_f4", "footageBindingId": "bind_f4_0000000002"}], "skipped": [], "conflicts": []}
        return {"applied": [{"planItemRef": "pi_f4", "footageBindingId": "bind_f4_0000000003"}], "skipped": [], "conflicts": []}

    fake_port = _FakeWritebackPort(shows={trip_id: show_data}, handler=aba_handler)
    monkeypatch.setattr(dp, "port_for", lambda _app: fake_port)

    b0 = sb.read_shots(app, pid)
    asset1 = {"assetId": "c-f4a", "version": 1, "label": "首改", "startMs": 100, "endMs": 2100}
    asset2 = {"assetId": "c-f4b", "version": 1, "label": "后改", "startMs": 300, "endMs": 3300}
    errors: list[Exception] = []

    def run_first():
        try:
            sb.write_shot(
                app, pid, "hs_1", {"asset": asset1},
                base_version=b0["version"], plan_item_ref="pi_f4", handoff_job_id="job-f4-1",
            )
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    t1 = threading.Thread(target=run_first)
    t1.start()
    assert first_in_flight.wait(timeout=5.0)

    # Refresh handoff to same span + new binding -> read_shots converges and DELETES row pi_f4!
    _seed_delivered_handoff(
        store, media_root, job_id="job-f4-2", project=proj,
        delivered_at="2026-12-25T11:00:00Z", storyboard_revision=2,
        shots=[_handoff_shot(
            "hs_1", 0.0, 3.0, "一", "镜一",
            plan_item_ref="pi_f4", footage_binding_id="bind_f4_0000000002",
            own_footage={"fingerprint": fp1, "startMs": 100, "endMs": 2100, "title": "首改已同步"},
        )],
    )
    b_mid = sb.read_shots(app, pid)
    ov_mid = json.loads(sb._overlay_path(app, pid).read_text(encoding="utf-8"))
    assert "pi_f4" not in ov_mid["shots"]

    # Second real write_shot recreates row pi_f4 (saves under overlay_lock, then waits on send lock).
    t2_result: dict[str, Any] = {}

    def run_second():
        try:
            t2_result["board"] = sb.write_shot(
                app, pid, "hs_1", {"asset": asset2},
                base_version=b_mid["version"], plan_item_ref="pi_f4", handoff_job_id="job-f4-2",
            )
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    t2 = threading.Thread(target=run_second)
    t2.start()

    # Wait until t2 has persisted asset2 to overlay before releasing t1's reply.
    import time
    deadline = time.monotonic() + 5.0
    recreated_gen = None
    while time.monotonic() < deadline:
        ov_now = json.loads(sb._overlay_path(app, pid).read_text(encoding="utf-8"))
        if "pi_f4" in ov_now["shots"] and ov_now["shots"]["pi_f4"].get("asset") == asset2:
            recreated_gen = ov_now["shots"]["pi_f4"]["editGen"]
            break
        time.sleep(0.01)
    assert recreated_gen is not None and recreated_gen >= 2

    release_first.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert not errors
    # Second edit MUST NOT be cleared by first reply; second call must have sent asset2!
    assert len(fake_port.writeback_calls) == 2
    assert fake_port.writeback_calls[1]["items"][0]["startMs"] == 300
    assert t2_result["board"]["shots"][0]["footageBindingId"] == "bind_f4_0000000003"


def test_r329_fix05_frozen_snapshot_never_converges_pending_edit_back_to_old_span(tmp_path, monkeypatch):
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp_a = hashlib.sha256(b"fix05-a").hexdigest()
    fp_b = hashlib.sha256(b"fix05-b").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [
            _asset_entry_with_versions("c-f5a", "片A", [_version_entry(1, fp_a, duration_ms=10000)], media_root=media_root),
            _asset_entry_with_versions("c-f5b", "片B", [_version_entry(1, fp_b, duration_ms=10000)], media_root=media_root),
        ],
        revision=2,
    )
    trip_id = "6060707080809090"
    pub_ref = "ftg_" + "5" * 32
    _seed_sent_trip(
        app, trip_id=trip_id, revision=1,
        clips={
            "c-f5a:1": {"fingerprint": fp_a, "sendTitle": "片A", "who": ""},
            "c-f5b:1": {"fingerprint": fp_b, "sendTitle": "片B", "who": ""},
        },
    )
    show_data = {
        "tripId": trip_id, "publicRef": pub_ref, "revision": 1,
        "clips": [
            {"fingerprint": fp_a, "publicSourceId": f"{pub_ref}_{fp_a[:32]}", "live": True},
            {"fingerprint": fp_b, "publicSourceId": f"{pub_ref}_{fp_b[:32]}", "live": True},
        ],
    }
    step = {"n": 0}

    def ok_then_refuse(_call):
        step["n"] += 1
        if step["n"] == 1:
            return {"applied": [{"planItemRef": "pi_f5", "footageBindingId": "bind_f5_B_0000002"}], "skipped": [], "conflicts": []}
        raise dp.DeskDenied("权限被拒", code="auth_denied")

    monkeypatch.setattr(dp, "port_for", lambda _app: _FakeWritebackPort(shows={trip_id: show_data}, handler=ok_then_refuse))
    proj, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-f5-1",
        shots=[_handoff_shot(
            "hs_1", 0.0, 4.0, "一", "镜一",
            plan_item_ref="pi_f5", footage_binding_id="bind_f5_A_0000001",
            own_footage={"fingerprint": fp_a, "startMs": 0, "endMs": 3000, "title": "原A"},
        )],
    )
    pid = proj["id"]
    b0 = sb.read_shots(app, pid)
    # 1. Edit A -> B succeeds (handoff still frozen at job-f5-1 with A).
    b1 = sb.write_shot(
        app, pid, "hs_1",
        {"asset": {"assetId": "c-f5b", "version": 1, "label": "改B", "startMs": 500, "endMs": 3500}},
        base_version=b0["version"], plan_item_ref="pi_f5", handoff_job_id="job-f5-1",
    )
    assert b1["shots"][0]["syncStatus"] == "synced"
    # 2. Edit back to A while handoff still frozen at job-f5-1, and writeback is DENIED!
    asset_a_back = {"assetId": "c-f5a", "version": 1, "label": "改回A", "startMs": 0, "endMs": 3000}
    b2 = sb.write_shot(
        app, pid, "hs_1", {"asset": asset_a_back},
        base_version=b1["version"], plan_item_ref="pi_f5", handoff_job_id="job-f5-1",
    )
    # 3. Re-read on frozen snapshot job-f5-1 MUST preserve candidate A and auth_denied error (never converge!).
    b3 = sb.read_shots(app, pid)
    assert b2["shots"][0]["syncStatus"] == "error"
    assert b2["shots"][0]["syncError"]["code"] == "auth_denied"
    assert b3["shots"][0]["asset"] == asset_a_back
    assert b3["shots"][0]["syncStatus"] == "error"
    assert b3["shots"][0]["syncError"]["code"] == "auth_denied"


def test_r329_fix06_legacy_duplicate_content_single_override_goes_unmatched(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    saved_asset = {"assetId": "a-dup", "version": 1, "label": "第二镜手改", "startMs": 100, "endMs": 2000}
    shots_old = [
        _handoff_shot("hs_1", 0.0, 3.0, "一模一样", "相同画面"),
        _handoff_shot("hs_2", 3.0, 6.0, "一模一样", "相同画面"),
    ]
    proj, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-f6-1", shots=shots_old,
        delivered_at="2026-12-25T10:00:00Z", storyboard_revision=1,
    )
    pid = proj["id"]
    ov_path = sb._overlay_path(app, pid)
    ov_path.parent.mkdir(parents=True, exist_ok=True)
    # Only hs_2 was modified in legacy overlay!
    ov_path.write_text(
        json.dumps({
            "schema": sb.OVERLAY_SCHEMA_V1,
            "projectId": pid,
            "handoffJobId": "job-f6-1",
            "version": 2,
            "shots": {"hs_2": {"asset": saved_asset}},
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    # New handoff deletes hs_2 and keeps only hs_1 (now pi_1).
    shots_new = [
        _handoff_shot("hs_1", 0.0, 3.0, "一模一样", "相同画面", plan_item_ref="pi_1", footage_binding_id=None),
    ]
    _seed_delivered_handoff(
        store, media_root, job_id="job-f6-2", shots=shots_new,
        delivered_at="2026-12-25T11:00:00Z", storyboard_revision=2, project=proj,
    )
    board = sb.read_shots(app, pid)
    assert board["shots"][0]["asset"] is None
    assert len(board["unmatched"]) == 1
    assert board["unmatched"][0]["legacyKey"] == "hs_2"
    assert board["unmatched"][0]["reason"] == "cannot_verify_match"
    assert board["unmatched"][0]["asset"] == saved_asset


def test_r329_fix07_corrupt_overlay_row_unknown_schema_and_foreign_project_rejected(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    shots = [_handoff_shot("hs_1", 0.0, 3.0, "一", "镜一", plan_item_ref="pi_f7", footage_binding_id=None)]
    proj, _ = _seed_delivered_handoff(store, media_root, job_id="job-f7-1", shots=shots)
    pid = proj["id"]
    ov_path = sb._overlay_path(app, pid)
    ov_path.parent.mkdir(parents=True, exist_ok=True)

    # 1. v1 overlay with a non-dict shot row -> 503 and file NOT overwritten by migration.
    bad_row_bytes = json.dumps({
        "schema": sb.OVERLAY_SCHEMA_V1,
        "projectId": pid,
        "handoffJobId": "job-f7-1",
        "version": 2,
        "shots": {"hs_1": ["corrupt_array"]},
    }, ensure_ascii=False).encode("utf-8")
    ov_path.write_bytes(bad_row_bytes)
    with pytest.raises(service.ScriptSheetError) as exc_row:
        sb.read_shots(app, pid)
    assert exc_row.value.http_status == 503
    assert exc_row.value.code == "board_overlay_unreadable"
    assert ov_path.read_bytes() == bad_row_bytes

    # 2. Unknown schema -> 503 and file NOT overwritten.
    unknown_schema_bytes = json.dumps({
        "schema": "script_board_overlay_v99",
        "projectId": pid,
        "handoffJobId": "job-f7-1",
        "version": 2,
        "shots": {},
    }, ensure_ascii=False).encode("utf-8")
    ov_path.write_bytes(unknown_schema_bytes)
    with pytest.raises(service.ScriptSheetError) as exc_schema:
        sb.read_shots(app, pid)
    assert exc_schema.value.http_status == 503
    assert ov_path.read_bytes() == unknown_schema_bytes

    # 3. Foreign project's v2 overlay placed at this project's path -> 503, never displays foreign edits!
    foreign_bytes = json.dumps({
        "schema": sb.OVERLAY_SCHEMA,
        "projectId": "other_project_id",
        "handoffJobId": "job-f7-1",
        "version": 3,
        "shots": {"pi_f7": {"reshoot": True}},
        "unmatched": [],
    }, ensure_ascii=False).encode("utf-8")
    ov_path.write_bytes(foreign_bytes)
    with pytest.raises(service.ScriptSheetError) as exc_foreign:
        sb.read_shots(app, pid)
    assert exc_foreign.value.http_status == 503
    assert ov_path.read_bytes() == foreign_bytes


def test_r329_fix08_corrupt_second_trip_blocks_unique_match_and_convergence(tmp_path, monkeypatch):
    from scripts.intake import trip_text
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp1 = hashlib.sha256(b"fix08-clip-1").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [_asset_entry_with_versions("c-f8", "趟次坏片", [_version_entry(1, fp1, duration_ms=10000)], media_root=media_root)],
        revision=2,
    )
    trip_a = "aaaa1111bbbb2222"
    trip_b = "cccc3333dddd4444"
    pub_a = "ftg_" + "8" * 32
    psid_a = f"{pub_a}_{fp1[:32]}"
    _seed_sent_trip(app, trip_id=trip_a, revision=1, clips={"c-f8:1": {"fingerprint": fp1, "sendTitle": "一", "who": ""}})
    # Corrupt (truncated) second trip JSON file!
    bad_trip_path = trip_text._trip_dir(app) / f"{trip_b}.json"
    bad_trip_path.write_text('{"version": 1, "sent": ', encoding="utf-8")

    fake_port = _FakeWritebackPort(
        shows={trip_a: {"tripId": trip_a, "publicRef": pub_a, "revision": 1, "clips": [{"fingerprint": fp1, "publicSourceId": psid_a, "live": True}]}},
    )
    monkeypatch.setattr(dp, "port_for", lambda _app: fake_port)

    proj, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-f8-1",
        shots=[_handoff_shot("hs_1", 0.0, 4.0, "一", "镜一", plan_item_ref="pi_f8", footage_binding_id="bind_f8_0000000001")],
        delivered_at="2026-12-25T10:00:00Z", storyboard_revision=1,
    )
    pid = proj["id"]
    b0 = sb.read_shots(app, pid)
    picked = {"assetId": "c-f8", "version": 1, "label": "手选", "startMs": 1000, "endMs": 4000}
    b1 = sb.write_shot(
        app, pid, "hs_1", {"asset": picked},
        base_version=b0["version"], plan_item_ref="pi_f8", handoff_job_id="job-f8-1",
    )
    assert fake_port.writeback_calls == []
    assert b1["shots"][0]["syncStatus"] == "error"
    assert b1["shots"][0]["syncError"]["code"] == "trip_text_unreadable"

    # Re-handoff with same span MUST NOT converge while trip_b is unreadable!
    _seed_delivered_handoff(
        store, media_root, job_id="job-f8-2", project=proj,
        delivered_at="2026-12-25T11:00:00Z", storyboard_revision=2,
        shots=[_handoff_shot(
            "hs_1", 0.0, 4.0, "一", "镜一",
            plan_item_ref="pi_f8", footage_binding_id="bind_f8_0000000002",
            own_footage={"fingerprint": fp1, "startMs": 1000, "endMs": 4000, "title": "同段"},
        )],
    )
    b2 = sb.read_shots(app, pid)
    assert b2["shots"][0]["asset"] == picked
    assert b2["shots"][0]["syncStatus"] is not None


def test_r329_fix09_missing_base_binding_becomes_conflict_on_refreshed_handoff(tmp_path, monkeypatch):
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp_web = hashlib.sha256(b"fix09-web").hexdigest()
    fp_desk = hashlib.sha256(b"fix09-desk").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [
            _asset_entry_with_versions("c-f9w", "网片", [_version_entry(1, fp_web, duration_ms=10000)], media_root=media_root),
            _asset_entry_with_versions("c-f9d", "电片", [_version_entry(1, fp_desk, duration_ms=10000)], media_root=media_root),
        ],
        revision=2,
    )
    trip_id = "707080809090a0a0"
    pub_ref = "ftg_" + "9" * 32
    psid_w = f"{pub_ref}_{fp_web[:32]}"
    psid_d = f"{pub_ref}_{fp_desk[:32]}"
    _seed_sent_trip(
        app, trip_id=trip_id, revision=1,
        clips={
            "c-f9w:1": {"fingerprint": fp_web, "sendTitle": "网片", "who": ""},
            "c-f9d:1": {"fingerprint": fp_desk, "sendTitle": "电片", "who": ""},
        },
    )
    show_data = {
        "tripId": trip_id, "publicRef": pub_ref, "revision": 1,
        "clips": [
            {"fingerprint": fp_web, "publicSourceId": psid_w, "live": True},
            {"fingerprint": fp_desk, "publicSourceId": psid_d, "live": True},
        ],
    }
    fake_port = _FakeWritebackPort(shows={trip_id: show_data})
    monkeypatch.setattr(dp, "port_for", lambda _app: fake_port)

    # Case A: missing footageBindingId -> refresh arrives with real binding -> turns into conflict (0 auto sends), choose_desk succeeds!
    proj_a, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-f9a-1",
        shots=[_handoff_shot("hs_1", 0.0, 3.0, "一", "镜一", plan_item_ref="pi_f9a")],
        delivered_at="2026-12-25T10:00:00Z", storyboard_revision=1,
    )
    b0 = sb.read_shots(app, proj_a["id"])
    b1 = sb.write_shot(
        app, proj_a["id"], "hs_1",
        {"asset": {"assetId": "c-f9d", "version": 1, "label": "手选电片", "startMs": 200, "endMs": 2200}},
        base_version=b0["version"], plan_item_ref="pi_f9a", handoff_job_id="job-f9a-1",
    )
    assert fake_port.writeback_calls == []
    assert b1["shots"][0]["syncError"]["code"] == "missing_base_binding"

    _seed_delivered_handoff(
        store, media_root, job_id="job-f9a-2", project=proj_a,
        delivered_at="2026-12-25T11:00:00Z", storyboard_revision=2,
        shots=[_handoff_shot(
            "hs_1", 0.0, 3.0, "一", "镜一",
            plan_item_ref="pi_f9a", footage_binding_id="bind_f9_new_00001",
            own_footage={"fingerprint": fp_web, "startMs": 0, "endMs": 3000, "title": "网页新段"},
        )],
    )
    b2 = sb.read_shots(app, proj_a["id"])
    assert fake_port.writeback_calls == []  # never auto-sends!
    assert b2["shots"][0]["syncStatus"] == "conflict"
    assert b2["shots"][0]["conflict"]["web"]["startMs"] == 0
    assert b2["shots"][0]["conflict"]["web"]["endMs"] == 3000
    assert b2["shots"][0]["conflict"]["desk"]["startMs"] == 200
    assert b2["shots"][0]["conflict"]["desk"]["endMs"] == 2200

    b3 = sb.write_shot(
        app, proj_a["id"], "hs_1",
        base_version=b2["version"], action="choose_desk", plan_item_ref="pi_f9a", handoff_job_id="job-f9a-2",
    )
    assert len(fake_port.writeback_calls) == 1
    assert fake_port.writeback_calls[0]["items"][0]["baseBindingId"] == "bind_f9_new_00001"
    assert b3["shots"][0]["syncStatus"] == "synced"

    # Case B: missing footageBindingId -> refresh arrives with explicit null binding -> conflict -> choose_web adopts empty with 0 sends!
    proj_b, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-f9b-1",
        shots=[_handoff_shot("hs_1", 0.0, 3.0, "一", "镜一", plan_item_ref="pi_f9b")],
        delivered_at="2026-12-25T10:00:00Z", storyboard_revision=1,
    )
    bb0 = sb.read_shots(app, proj_b["id"])
    bb1 = sb.write_shot(
        app, proj_b["id"], "hs_1",
        {"asset": {"assetId": "c-f9d", "version": 1, "label": "手选电片", "startMs": 200, "endMs": 2200}},
        base_version=bb0["version"], plan_item_ref="pi_f9b", handoff_job_id="job-f9b-1",
    )
    assert bb1["shots"][0]["syncError"]["code"] == "missing_base_binding"
    _seed_delivered_handoff(
        store, media_root, job_id="job-f9b-2", project=proj_b,
        delivered_at="2026-12-25T11:00:00Z", storyboard_revision=2,
        shots=[_handoff_shot("hs_1", 0.0, 3.0, "一", "镜一", plan_item_ref="pi_f9b", footage_binding_id=None)],
    )
    bb2 = sb.read_shots(app, proj_b["id"])
    assert len(fake_port.writeback_calls) == 1  # still 0 sends for proj_b
    assert bb2["shots"][0]["syncStatus"] == "conflict"
    assert bb2["shots"][0]["conflict"]["web"]["publicSourceId"] is None
    bb3 = sb.write_shot(
        app, proj_b["id"], "hs_1",
        base_version=bb2["version"], action="choose_web", plan_item_ref="pi_f9b", handoff_job_id="job-f9b-2",
    )
    assert len(fake_port.writeback_calls) == 1
    assert bb3["shots"][0]["asset"] is None
    assert bb3["shots"][0]["syncStatus"] is None


def test_r329_fix11_malformed_footage_invalid_reason_type_does_not_crash_board(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    fp_ok = hashlib.sha256(b"fix11-ok").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [_asset_entry_with_versions("c-f11", "好片", [_version_entry(1, fp_ok, duration_ms=10000)], media_root=media_root)],
        revision=2,
    )
    shots = [
        _handoff_shot("hs_1", 0.0, 3.0, "一", "坏数组", plan_item_ref="pi_1", footage_binding_id="bind_11_000000001", footage_invalid_reason=[]),
        _handoff_shot("hs_2", 3.0, 6.0, "二", "坏对象", plan_item_ref="pi_2", footage_binding_id="bind_11_000000002", footage_invalid_reason={"x": 1}),
        _handoff_shot("hs_3", 6.0, 9.0, "三", "正常", plan_item_ref="pi_3", footage_binding_id="bind_11_000000003", own_footage={"fingerprint": fp_ok, "startMs": 100, "endMs": 2100, "title": "好片"}),
    ]
    proj, _ = _seed_delivered_handoff(store, media_root, job_id="job-f11-1", shots=shots)
    board = sb.read_shots(app, proj["id"])
    assert board["shots"][0]["asset"] is None
    assert board["shots"][0]["note"] == "选的这段读不出来"
    assert board["shots"][0]["footageReason"] == "invalid"
    assert board["shots"][0]["footageInvalidReason"] is None
    assert board["shots"][1]["note"] == "选的这段读不出来"
    assert board["shots"][2]["asset"]["assetId"] == "c-f11"
    assert board["shots"][2]["selectedSpan"] == {"startMs": 100, "endMs": 2100}


def test_r329_fix12_external_drive_offline_config_unreadable_and_unregistered_distinct(tmp_path, monkeypatch):
    from studio.settings import archive_location_config as alc

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    alc_store = alc.ArchiveLocationConfigStore(store.state_dir / "archive-cfg")
    app.archive_location_store = alc_store
    app.archive_roots = {}
    app.resolve_archive_location = lambda loc_id: alc.resolve_archive_location_path(app, loc_id)

    # Register ext-offline in bindings pointing to a non-existent (unplugged) mount path.
    alc_store.initialize()
    alc._save_bindings(
        alc_store,
        {
            "schema_version": alc.BINDINGS_SCHEMA_VERSION,
            "revision": 1,
            "bindings": {
                "ext-offline": {
                    "location_id": "ext-offline",
                    "bound_path": str(tmp_path / "unplugged-disk"),
                    "volume_id": "VOL-OFFLINE-1",
                }
            },
        },
    )

    fp_off = hashlib.sha256(b"fix12-off").hexdigest()
    fp_unreg = hashlib.sha256(b"fix12-unreg").hexdigest()
    fp_wd = hashlib.sha256(b"fix12-wd").hexdigest()
    _write_asset_index(
        app.asset_index_path,
        [
            _asset_entry_with_versions("c-off", "离线盘片", [_version_entry(1, fp_off, duration_ms=10000, size=1024, locations=[{"locationId": "ext-offline", "kind": "original", "path": "ext/off.mp4"}])]),
            _asset_entry_with_versions("c-unreg", "未登记盘片", [_version_entry(1, fp_unreg, duration_ms=10000, size=1024, locations=[{"locationId": "ext-unregistered", "kind": "original", "path": "ext/unreg.mp4"}])]),
        ],
        revision=2,
    )
    shots = [
        _handoff_shot("hs_1", 0.0, 3.0, "一", "盘没插上", plan_item_ref="pi_1", footage_binding_id="bind_12_000000001", own_footage={"fingerprint": fp_off, "startMs": 200, "endMs": 2700, "title": "离线"}),
        _handoff_shot("hs_2", 3.0, 6.0, "二", "盘没登记", plan_item_ref="pi_2", footage_binding_id="bind_12_000000002", own_footage={"fingerprint": fp_unreg, "startMs": 500, "endMs": 3000, "title": "未登记"}),
        _handoff_shot("hs_3", 6.0, 9.0, "三", "撤回带合法区间", plan_item_ref="pi_3", footage_binding_id="bind_12_000000003", footage_invalid_reason="withdrawn", own_footage={"fingerprint": fp_wd, "startMs": 1000, "endMs": 4500, "title": "已撤回"}),
    ]
    proj, _ = _seed_delivered_handoff(store, media_root, job_id="job-f12-1", shots=shots)
    b1 = sb.read_shots(app, proj["id"])
    assert b1["shots"][0]["note"] == "素材盘没插上"
    assert b1["shots"][0]["footageReason"] == "offline"
    assert b1["shots"][0]["selectedSpan"] == {"startMs": 200, "endMs": 2700}
    assert b1["shots"][1]["note"] == "这块盘还没登记"
    assert b1["shots"][1]["footageReason"] == "location_unregistered"
    assert b1["shots"][1]["selectedSpan"] == {"startMs": 500, "endMs": 3000}
    assert b1["shots"][2]["note"] == "这段素材已撤回"
    assert b1["shots"][2]["footageReason"] == "withdrawn"
    assert b1["shots"][2]["selectedSpan"] == {"startMs": 1000, "endMs": 4500}

    # Corrupt bindings file -> MUST report "素材盘的记录读不了", NOT "素材盘没插上"!
    alc._bindings_path(alc_store).write_text("{broken-bindings", encoding="utf-8")
    b2 = sb.read_shots(app, proj["id"])
    assert b2["shots"][0]["note"] == "素材盘的记录读不了"
    assert b2["shots"][0]["footageReason"] == "archive_config_unreadable"
    assert b2["shots"][0]["selectedSpan"] == {"startMs": 200, "endMs": 2700}


def test_r329_fix13_skipped_reasons_localized_and_unknown_hides_english_code(tmp_path, monkeypatch):
    from studio.script_sheet import desk_port as dp

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    reasons = ["auto", "row_deleted", "clip_unavailable", "out_of_range", "span_unavailable", "brand_new_server_code"]
    fps = [hashlib.sha256(f"fix13-{i}".encode()).hexdigest() for i in range(len(reasons))]
    _write_asset_index(
        app.asset_index_path,
        [_asset_entry_with_versions(f"c-13-{i}", f"片{i}", [_version_entry(1, fp, duration_ms=10000)], media_root=media_root) for i, fp in enumerate(fps)],
        revision=2,
    )
    trip_id = "80809090a0a0b0b0"
    pub_ref = "ftg_" + "d" * 32
    _seed_sent_trip(
        app, trip_id=trip_id, revision=1,
        clips={f"c-13-{i}:1": {"fingerprint": fp, "sendTitle": f"片{i}", "who": ""} for i, fp in enumerate(fps)},
    )
    show_data = {
        "tripId": trip_id, "publicRef": pub_ref, "revision": 1,
        "clips": [{"fingerprint": fp, "publicSourceId": f"{pub_ref}_{fp[:32]}", "live": True} for fp in fps],
    }

    reason_by_ref = {f"pi_13_{i}": r for i, r in enumerate(reasons)}
    fake_port = _FakeWritebackPort(
        shows={trip_id: show_data},
        handler=lambda call: {
            "applied": [],
            "skipped": [{"planItemRef": it["planItemRef"], "reason": reason_by_ref[it["planItemRef"]]} for it in call["items"]],
            "conflicts": [],
        },
    )
    monkeypatch.setattr(dp, "port_for", lambda _app: fake_port)
    shots = [
        _handoff_shot(f"hs_{i+1}", float(i * 3), float((i + 1) * 3), f"句{i}", f"镜{i}", plan_item_ref=f"pi_13_{i}", footage_binding_id=f"bind_13_00000000{i}")
        for i in range(len(reasons))
    ]
    proj, _ = _seed_delivered_handoff(store, media_root, job_id="job-f13-1", shots=shots)
    pid = proj["id"]
    b = sb.read_shots(app, pid)
    for i, reason in enumerate(reasons):
        b = sb.write_shot(
            app, pid, f"hs_{i+1}",
            {"asset": {"assetId": f"c-13-{i}", "version": 1, "label": f"片{i}", "startMs": 100, "endMs": 2100}},
            base_version=b["version"], plan_item_ref=f"pi_13_{i}", handoff_job_id="job-f13-1",
        )
        msg = b["shots"][i]["note"]
        assert reason not in msg
        assert b["shots"][i]["syncError"]["message"] == msg
        if reason == "span_unavailable":
            assert msg == "这一段在策划台没有可用画面"
        elif reason == "brand_new_server_code":
            assert msg == "策划台没收这一段"


def test_c8_confirmed_asset_persists_across_reopen_rehandoff_and_missing_local_file(tmp_path, monkeypatch):
    from studio.script_sheet import desk_port as dp
    from studio.settings import archive_location_config as alc

    app, store, media_root = _make_app(tmp_path, monkeypatch, with_asset_index=True)
    alc_store = alc.ArchiveLocationConfigStore(store.state_dir / "archive-cfg")
    app.archive_location_store = alc_store
    app.archive_roots = {}
    app.resolve_archive_location = lambda loc_id: alc.resolve_archive_location_path(app, loc_id)
    alc_store.initialize()
    alc._save_bindings(
        alc_store,
        {
            "schema_version": alc.BINDINGS_SCHEMA_VERSION,
            "revision": 1,
            "bindings": {
                "ext-c8-off": {
                    "location_id": "ext-c8-off",
                    "bound_path": str(tmp_path / "unmounted-c8-drive"),
                    "volume_id": "VOL-C8-OFF-1",
                },
            },
        },
    )

    fp1 = hashlib.sha256(b"c8-clip-1").hexdigest()
    fp2 = hashlib.sha256(b"c8-clip-2").hexdigest()
    fp3 = hashlib.sha256(b"c8-clip-3").hexdigest()
    clip1 = _asset_entry_with_versions("clip-c8-1", "旧素材", [_version_entry(1, fp1, duration_ms=10000)], media_root=media_root)
    clip2 = _asset_entry_with_versions("clip-c8-2", "新换素材", [_version_entry(1, fp2, duration_ms=10000)], media_root=media_root)
    clip3 = _asset_entry_with_versions("clip-c8-3", "网页新交接", [_version_entry(1, fp3, duration_ms=10000)], media_root=media_root)
    _write_asset_index(app.asset_index_path, [clip1, clip2, clip3], revision=2)

    trip_id = "c8c8c8c8c8c8c8c8"
    pub_ref = "ftg_" + "e" * 32
    _seed_sent_trip(
        app, trip_id=trip_id, revision=1,
        clips={
            "clip-c8-1:1": {"fingerprint": fp1, "sendTitle": "旧素材", "who": ""},
            "clip-c8-2:1": {"fingerprint": fp2, "sendTitle": "新换素材", "who": ""},
            "clip-c8-3:1": {"fingerprint": fp3, "sendTitle": "网页新交接", "who": ""},
        },
    )
    fake_port = _FakeWritebackPort(
        shows={
            trip_id: {
                "tripId": trip_id, "publicRef": pub_ref, "revision": 1,
                "clips": [
                    {"fingerprint": fp1, "publicSourceId": f"{pub_ref}_{fp1[:32]}", "live": True},
                    {"fingerprint": fp2, "publicSourceId": f"{pub_ref}_{fp2[:32]}", "live": True},
                    {"fingerprint": fp3, "publicSourceId": f"{pub_ref}_{fp3[:32]}", "live": True},
                ],
            }
        },
        handler=lambda _call: {
            "applied": [{"planItemRef": "pi_c8_1", "footageBindingId": "bind_c8_new_000001"}],
            "skipped": [],
            "conflicts": [],
        },
    )
    monkeypatch.setattr(dp, "port_for", lambda _app: fake_port)

    shots_v1 = [
        _handoff_shot(
            "hs_1", 0.0, 4.0, "第一句", "镜一",
            plan_item_ref="pi_c8_1", footage_binding_id="bind_c8_old_000001",
            own_footage={"fingerprint": fp1, "startMs": 0, "endMs": 3000, "title": "旧素材"},
        ),
    ]
    project, _ = _seed_delivered_handoff(
        store, media_root, job_id="job-c8-1", shots=shots_v1,
        delivered_at="2026-12-25T10:00:00Z", storyboard_revision=1,
    )
    pid = project["id"]
    b0 = sb.read_shots(app, pid)

    picked = {"assetId": "clip-c8-2", "version": 1, "label": "新换素材", "startMs": 500, "endMs": 3500}
    b_written = sb.write_shot(
        app, pid, "hs_1", {"asset": picked},
        base_version=b0["version"], plan_item_ref="pi_c8_1", handoff_job_id="job-c8-1",
    )
    assert len(fake_port.writeback_calls) == 1
    assert b_written["shots"][0]["asset"] == picked
    assert b_written["shots"][0]["syncStatus"] == "synced"

    ov = json.loads(sb._overlay_path(app, pid).read_text(encoding="utf-8"))
    ov_shot = ov["shots"]["pi_c8_1"]
    assert ov_shot["confirmedBindingId"] == "bind_c8_new_000001"
    assert ov_shot["confirmedAsset"] == picked
    assert "confirmedSpan" not in ov_shot

    # Fresh read TWICE without _just_applied: asset, span, synced intact; not missing; 0 extra writebacks
    for _ in range(2):
        reopened = sb.read_shots(app, pid)
        assert len(fake_port.writeback_calls) == 1
        s0 = reopened["shots"][0]
        assert s0["asset"] == picked
        assert s0["selectedSpan"] == {"startMs": 500, "endMs": 3500}
        assert s0["syncStatus"] == "synced"
        assert s0["footageBindingId"] == "bind_c8_new_000001"
        assert s0.get("note") is None
        assert s0.get("assetMissing") is None
        assert reopened["missing"] == []
    tab_sheet = sb.add_part(app, store.get_project(pid), "board", {})
    assert tab_sheet["tabs"]["board"] == {"shots": 1, "missing": 0, "due": 0}

    # Superseded stale snapshot arrives with old binding -> must NOT overwrite confirmed writeback
    _seed_delivered_handoff(
        store, media_root, job_id="job-c8-stale-replay", shots=shots_v1,
        delivered_at="2026-12-25T10:05:00Z", storyboard_revision=1, project=project,
    )
    after_stale = sb.read_shots(app, pid)
    assert after_stale["shots"][0]["asset"] == picked
    assert after_stale["shots"][0]["syncStatus"] == "synced"
    assert after_stale["shots"][0]["footageBindingId"] == "bind_c8_new_000001"

    # Local original file moved away -> assetMissing + clear local-missing reason
    clip2_file = media_root / "clips" / "clip-c8-2.mp4"
    saved_bytes = clip2_file.read_bytes()
    clip2_file.unlink()
    moved_board = sb.read_shots(app, pid)
    s_moved = moved_board["shots"][0]
    assert s_moved.get("assetMissing") is True
    assert s_moved["asset"]["missing"] is True
    assert s_moved["note"] == sb.DESK_OWN_FOOTAGE_MISSING_MESSAGE
    assert s_moved["footageReason"] == "missing"
    assert s_moved["selectedSpan"] == {"startMs": 500, "endMs": 3500}
    assert s_moved["syncStatus"] == "synced"
    clip2_file.write_bytes(saved_bytes)

    # Version removed from index -> assetMissing + lost message
    clip2_v2_only = _asset_entry_with_versions(
        "clip-c8-2", "新换素材", [_version_entry(2, fp2, duration_ms=10000)], media_root=media_root,
    )
    _write_asset_index(app.asset_index_path, [clip1, clip2_v2_only, clip3], revision=3)
    ver_gone = sb.read_shots(app, pid)
    assert ver_gone["shots"][0].get("assetMissing") is True
    assert ver_gone["shots"][0]["note"] == sb.ASSET_LOST_MESSAGE
    assert ver_gone["shots"][0]["footageReason"] == "missing"

    # Offline external drive -> distinct offline reason (BE-11)
    clip2_offline = _asset_entry_with_versions(
        "clip-c8-2", "新换素材",
        [_version_entry(1, fp2, duration_ms=10000, locations=[{"locationId": "ext-c8-off", "kind": "original", "path": "ext/c8.mp4"}])],
    )
    clip2_offline["source_relative_path"] = "clips/nonexistent-c8.mp4"
    _write_asset_index(app.asset_index_path, [clip1, clip2_offline, clip3], revision=4)
    off_board = sb.read_shots(app, pid)
    assert off_board["shots"][0].get("assetMissing") is True
    assert off_board["shots"][0]["footageReason"] == "offline"
    assert off_board["shots"][0]["note"] == sb.DESK_OWN_FOOTAGE_OFFLINE_MESSAGE

    # Restore clip2 index, then new handoff arrives -> new handoff wins & confirmed fields cleared
    _write_asset_index(app.asset_index_path, [clip1, clip2, clip3], revision=5)
    shots_v2 = [
        _handoff_shot(
            "hs_1", 0.0, 4.0, "第一句", "镜一",
            plan_item_ref="pi_c8_1", footage_binding_id="bind_c8_web_000002",
            own_footage={"fingerprint": fp3, "startMs": 1000, "endMs": 4000, "title": "网页新交接"},
        ),
    ]
    _seed_delivered_handoff(
        store, media_root, job_id="job-c8-2", shots=shots_v2,
        delivered_at="2026-12-25T11:00:00Z", storyboard_revision=2, project=project,
    )
    after_new = sb.read_shots(app, pid)
    assert after_new["shots"][0]["syncStatus"] is None
    assert after_new["shots"][0]["footageBindingId"] == "bind_c8_web_000002"
    assert after_new["shots"][0]["asset"] == {
        "assetId": "clip-c8-3",
        "version": 1,
        "label": "网页新交接",
        "startMs": 1000,
        "endMs": 4000,
        "by": "desk",
    }
    ov_clean = json.loads(sb._overlay_path(app, pid).read_text(encoding="utf-8"))
    assert ov_clean["shots"] == {}


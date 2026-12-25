"""Tests for S18: edit plan table read/write, storyboard-derived timing, and EDL bridge checks."""
from __future__ import annotations

import hashlib
import json
import sys
import types
from pathlib import Path

import pytest

_SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from scripts.atomic_write import write_json_atomic
from scripts.bridge.openclaw_product_contract import video_digest
from studio._project_paths import ProjectStoreError
from studio.desk.registry import Registry
from studio.media_review import MediaReview
from studio.project_store import ProjectStore
from studio.routes import RequestContext, script as script_routes
from studio.script_sheet import service
from studio.script_tables import storyboard as sb

from studio.script_tables import edit_plan as ep


def _sha_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def _sha_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_app(tmp_path: Path, monkeypatch):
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
    return app, store, media_root


def _seed_music_library(media_root: Path, tracks: list[tuple[str, str]]) -> None:
    lib_root = media_root / "library" / "music"
    lib_root.mkdir(parents=True, exist_ok=True)
    entries = []
    for sha, title in tracks:
        track = {
            "schema_version": 2,
            "title": title,
            "artist": "示例歌手",
            "album": None,
            "platform": "local",
            "platform_id": sha[:12],
            "original_url": f"file:///{sha[:12]}.mp3",
            "imported_at": "2026-12-25T10:00:00Z",
            "file_sha256": sha,
            "audio_file": "audio.mp3",
            "sources": [
                {
                    "platform": "local",
                    "platform_id": sha[:12],
                    "kind": "file",
                    "original_url": f"file:///{sha[:12]}.mp3",
                    "imported_at": "2026-12-25T10:00:00Z",
                }
            ],
            "duration_seconds": 120.0,
            "sample_rate_hz": 44100,
            "loudness_lufs": -14.0,
            "loudness_status": "measured",
        }
        track_dir = lib_root / sha
        track_dir.mkdir(parents=True, exist_ok=True)
        (track_dir / "audio.mp3").write_bytes(b"fake-audio")
        write_json_atomic(track_dir / "track.json", track, fsync=True, cleanup="always")
        entries.append(track)
    write_json_atomic(lib_root / "index.json", {"schema_version": 2, "tracks": entries}, fsync=True, cleanup="always")


def _script_segments():
    return [
        {"id": "sg_a1", "title": "开头钩子", "body": "断更一个月，我以为是懒。", "locked": False},
        {"id": "sg_b2", "title": "", "body": "其实是怕：怕发出去没人看。", "locked": False},
        {"id": "sg_c3", "title": "主体推进", "body": "后来我翻了后台，最差的那条也有八百人看过。", "locked": False},
        {"id": "sg_d4", "title": "", "body": "八百人，坐满一个小剧场。", "locked": False},
        {"id": "sg_e5", "title": "结尾与行动", "body": "所以这个月我只定一条规矩：周三录，周四发。", "locked": False},
        {"id": "sg_f6", "title": "", "body": "做得不好，也先发出去。", "locked": False},
    ]


def _board_blocks(seg_blocks: list[dict] | None = None):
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
        blocks.append({
            "id": sid,
            "title": title,
            "body": "\n".join([
                f"时长：{secs}",
                f"画面：{visual}",
                f"旁白：{narration}",
                f"屏幕字：{screen_text}",
                f"声音：{sound}",
            ]),
            "locked": False,
            "link": {
                "segments": [{"id": x, "digest": _sha_text(seg_by_id[x])} for x in seg_ids],
                "asset": asset,
                "reshoot": False,
            },
        })
    return blocks


def _plan_blocks(*, with_legacy: bool = False):
    blocks = [
        {"id": "plan-sh_1", "title": "直接进，不要片头", "body": "说完停半拍", "locked": False, "link": {"shotId": "sh_1"}},
        {"id": "plan-sh_2", "title": "切近，三刀快切", "body": "每刀约 1.5 秒，跟着键盘声", "locked": False, "link": {"shotId": "sh_2"}},
        {"id": "plan-sh_3", "title": "推近到数字", "body": "数字出来时停一下", "locked": False, "link": {"shotId": "sh_3"}},
        {"id": "plan-sh_4", "title": "硬切全景", "body": "踩着鼓点进", "locked": False, "link": {"shotId": "sh_4"}},
        {"id": "plan-sh_5", "title": "接上一镜举手的动作", "body": "中间不加转场", "locked": False, "link": {"shotId": "sh_5"}},
        {"id": "plan-sh_6", "title": "近景，按下去就切黑", "body": "黑场留半秒", "locked": False, "link": {"shotId": "sh_6"}},
        {"id": "plan-sh_7", "title": "慢慢拉远", "body": "最后一秒留给标题", "locked": False, "link": {"shotId": "sh_7"}},
        {"id": "fact-music", "title": "配乐", "body": "夏夜公路，说话时自动压低", "locked": False, "link": {"trackId": "demo-track"}},
        {"id": "fact-subtitle", "title": "字幕", "body": "跟着口播出，一行不超过 14 个字", "locked": False},
        {"id": "fact-cover", "title": "封面", "body": "用第 4 镜，写「断更一个月」", "locked": False, "link": {"shotId": "sh_4"}},
    ]
    if with_legacy:
        blocks.insert(0, {"id": "edl-plan", "title": "剪辑顺序", "body": "旧稿里留下的剪辑备注", "locked": False})
    return blocks


def _seed_local(store: ProjectStore, *, workspace: Path | None = None, with_plan: bool = True, with_legacy: bool = False):
    kwargs = {"title": "断更一个月的复盘", "platform": "抖音"}
    if workspace is not None:
        kwargs["local_workspace"] = str(workspace)
    project = store.create_project(**kwargs)
    segs = _script_segments()
    project = store.save_blocks(
        project["id"], "script", segs,
        base_version=project["documents"]["script"]["version"],
        actor="user", reason="seed_script",
    )
    project = store.save_blocks(
        project["id"], "storyboard", _board_blocks(segs),
        base_version=project["documents"]["storyboard"]["version"],
        actor="user", reason="seed_board",
    )
    if with_plan:
        project = store.save_blocks(
            project["id"], "edl", _plan_blocks(with_legacy=with_legacy),
            base_version=project["documents"]["edl"]["version"],
            actor="user", reason="seed_plan",
        )
    return project


def _make_edl_payload(durations_s: list[float]) -> dict:
    clips = []
    cursor_ms = 0
    for slot, dur_s in enumerate(durations_s, 1):
        dur_ms = round(dur_s * 1000)
        clips.append({
            "slot": slot,
            "time_range": {"timeline_in": cursor_ms / 1000.0, "timeline_out": (cursor_ms + dur_ms) / 1000.0},
            "source_start_sec": 0,
            "purpose": f"shot-{slot}",
            "visual_need": f"visual-{slot}",
            "caption": f"caption-{slot}",
            "candidate_files": [f"01_Media/clip_{slot}.mp4"],
            "edit_note": "cut",
        })
        cursor_ms += dur_ms
    return {
        "schema_version": "edit_decision_list_v1",
        "doc_type": "edit_decision_list",
        "source_script_used": True,
        "generation_model": "fixture-model",
        "generation_reasoning": "fixture-reasoning",
        "clips": clips,
        "missing_materials": [],
    }


def _seed_delivered_handoff(store: ProjectStore, media_root: Path, *, job_id: str = "job-plan-01"):
    workspace = media_root / f"ws-{job_id}"
    workspace.mkdir(parents=True, exist_ok=True)
    project = store.create_project(title="策划台交来的片子", platform="抖音", local_workspace=str(workspace))
    segs = _script_segments()[:2]
    project = store.save_blocks(
        project["id"], "script", segs,
        base_version=project["documents"]["script"]["version"],
        actor="user", reason="seed_script",
    )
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
    mx = {**mx_payload, "handoff_digest": video_digest(mx_payload)}
    descriptor = {
        "scope": "video_handoff_v1",
        "storyboardRevision": 2,
        "handedAt": "2026-12-25T10:00:00Z",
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
        "shots": [
            {
                "shot": {"shotId": "hs_1", "startSeconds": 0.0, "endSeconds": 4.2},
                "dialogue": "断更一个月，我以为是懒。",
                "subtitle": "断更 31 天",
                "camera": "中景固定，直接切入",
                "audio": "现场声，先不放音乐",
                "visual": {"text": "窗边坐着"},
            },
            {
                "shot": {"shotId": "hs_2", "startSeconds": 4.2, "endSeconds": 10.2},
                "dialogue": "其实是怕：怕发出去没人看。",
                "subtitle": "改了 9 遍",
                "camera": "俯拍推近",
                "audio": "键盘声",
                "visual": {"text": "俯拍桌面"},
            },
        ],
    }
    shot_dir = workspace / "video-inputs" / job_id
    shot_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(shot_dir / "video.json", descriptor, fsync=True, cleanup="always")

    journal = media_root / ".openclaw-p1a" / "runs"
    journal.mkdir(parents=True, exist_ok=True)
    record = {
        "schema": "p1a_run_record_v1",
        "job_id": job_id,
        "device_id": "dev-1",
        "project_id": project["id"],
        "project_revision": revision,
        "binding_id": "bind-1",
        "binding_generation": 1,
        "confirmation_ref": "conf-1",
        "handoff_digest": mx["handoff_digest"],
        "input_ref": f"video-inputs/{job_id}/video.json",
        "catalog_digest": identity["catalog_digest"],
        "identity": identity,
        "workspace_ref": f"ws-{job_id}",
        "project_root_ref": f"ws-{job_id}",
        "source_refs": [],
        "steps": [],
        "candidate_ref": None,
        "request_id": "req-1",
        "delivered_at": "2026-12-25T10:01:00Z",
    }
    rec_name = hashlib.sha256(job_id.encode()).hexdigest()[:32] + ".json"
    write_json_atomic(journal / rec_name, record, fsync=True, cleanup="always")
    return project, workspace


def test_read_plan_matches_example_and_tracks_storyboard_timing(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_local(store)

    plan = ep.read_plan(app, project["id"])
    assert plan["version"] == project["documents"]["edl"]["version"]
    assert plan["seconds"] == 32.1
    assert plan["note"] is None
    assert plan["unread"] == []
    assert [r["no"] for r in plan["rows"]] == [1, 2, 3, 4, 5, 6, 7]
    assert [r["start"] for r in plan["rows"]] == [0, 4.2, 10.2, 15.3, 19.1, 23.7, 28.7]
    assert [r["seconds"] for r in plan["rows"]] == [4.2, 6.0, 5.1, 3.8, 4.6, 5.0, 3.4]
    assert plan["rows"][0]["how"] == "直接进，不要片头"
    assert plan["rows"][0]["howNote"] == "说完停半拍"
    assert plan["rows"][0]["screenText"] == "断更 31 天"
    assert plan["rows"][0]["subtitle"] == "断更一个月，我以为是懒。"
    assert plan["rows"][0]["sound"] == "现场声，先不放音乐"
    assert plan["rows"][0]["assetState"] == "ok"
    assert plan["rows"][0]["differs"] is None
    # Missing asset still has a computed start
    assert plan["rows"][5]["id"] == "sh_6"
    assert plan["rows"][5]["assetState"] == "missing"
    assert plan["rows"][5]["asset"] is None
    assert plan["rows"][5]["image"] is None
    assert plan["rows"][5]["start"] == 23.7
    # Rows carry storyboard asset and image directly
    assert plan["rows"][0]["asset"] == {
        "assetId": "a-1", "version": 1, "label": "窗边 02", "startMs": 3000, "endMs": 7200,
    }
    assert plan["rows"][0]["image"] is None
    # Empty narration maps to None subtitle
    assert plan["rows"][6]["subtitle"] is None

    assert plan["facts"]["music"] == {
        "text": "夏夜公路，说话时自动压低",
        "trackId": "demo-track",
        "title": "",
        "state": "missing",
    }
    assert plan["facts"]["subtitle"] == {"text": "跟着口播出，一行不超过 14 个字"}
    assert plan["facts"]["cover"] == {"text": "用第 4 镜，写「断更一个月」", "shotId": "sh_4"}
    assert plan["facts"]["checks"] == {"count": 5, "text": "声音、画面、字幕等 5 项，自动查"}

    # Change shot 2 to 8.0s in storyboard WITHOUT touching documents.edl
    edl_ver_before = store.get_project(project["id"])["documents"]["edl"]["version"]
    board = sb.read_shots(app, project["id"])
    sb.write_shot(app, project["id"], "sh_2", {"seconds": 8.0}, base_version=board["version"])

    plan_after = ep.read_plan(app, project["id"])
    assert plan_after["version"] == edl_ver_before
    assert plan_after["seconds"] == 34.1
    assert [r["start"] for r in plan_after["rows"]] == [0, 4.2, 12.2, 17.3, 21.1, 25.7, 30.7]


def test_ms_rounding_accumulates_without_per_shot_drift(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = store.create_project(title="毫秒累加", platform="抖音")
    # 10 shots of 1.24s each -> per-shot 0.1 rounding gives 12.0s, exact ms sum gives 12.4s
    fake_board = {
        "version": 1,
        "followsScript": 1,
        "seconds": 12.4,
        "missing": [],
        "due": [],
        "shots": [
            {
                "no": i, "id": f"sh_{i}", "seconds": 1.24, "title": "", "visual": "",
                "narration": "", "segmentIds": [], "nextNarration": None, "due": False,
                "asset": {"assetId": "a-1", "version": 1, "label": "x", "startMs": 0, "endMs": 1240},
                "image": None, "reshoot": False, "screenText": "", "sound": "", "unread": [],
            }
            for i in range(1, 11)
        ],
    }
    plan = ep.read_plan(app, project["id"], board=fake_board)
    assert plan["seconds"] == 12.4
    assert plan["rows"][5]["start"] == 6.2
    assert plan["rows"][9]["start"] == 11.2


def test_deleted_shot_moves_to_unread_without_shifting_other_rows(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_local(store, with_legacy=True)

    # Delete sh_3 from storyboard
    board_doc = store.get_project(project["id"])["documents"]["storyboard"]
    kept = [b for b in board_doc["blocks"] if b["id"] != "sh_3"]
    store.save_blocks(project["id"], "storyboard", kept, base_version=board_doc["version"])

    plan = ep.read_plan(app, project["id"])
    assert [r["id"] for r in plan["rows"]] == ["sh_1", "sh_2", "sh_4", "sh_5", "sh_6", "sh_7"]
    # Other rows kept their own how text, not shifted!
    by_id = {r["id"]: r for r in plan["rows"]}
    assert by_id["sh_2"]["how"] == "切近，三刀快切"
    assert by_id["sh_4"]["how"] == "硬切全景"

    unread_text = json.dumps(plan["unread"], ensure_ascii=False)
    assert "推近到数字" in unread_text
    assert "数字出来时停一下" in unread_text
    assert "旧稿里留下的剪辑备注" in unread_text

    # Writing another row must NOT drop unread blocks
    updated = ep.write_row(
        app, project["id"], {"how": "慢慢推进"}, shot_id="sh_4", base_version=plan["version"],
    )
    assert next(r for r in updated["rows"] if r["id"] == "sh_4")["how"] == "慢慢推进"
    unread_after = json.dumps(updated["unread"], ensure_ascii=False)
    assert "推近到数字" in unread_after
    assert "旧稿里留下的剪辑备注" in unread_after


def test_edl_bridge_missing_corrupt_mismatch_and_differs_without_modifying_file(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch)
    workspace = media_root / "ws-edl"
    workspace.mkdir()
    project = _seed_local(store, workspace=workspace)
    edl_path = workspace / "06_edit_decision_list.json"

    # 1. Missing file is normal
    plan_missing = ep.read_plan(app, project["id"])
    assert plan_missing["note"] is None
    assert all(r["differs"] is None for r in plan_missing["rows"])

    # 2. Corrupt JSON -> distinct "决策表读不出来"
    edl_path.write_bytes(b'{"clips":')
    corrupt_hash = _sha_file(edl_path)
    plan_corrupt = ep.read_plan(app, project["id"])
    assert plan_corrupt["note"] == "决策表读不出来"
    assert all(r["differs"] is None for r in plan_corrupt["rows"])
    assert _sha_file(edl_path) == corrupt_hash

    # 3. Shot count mismatch -> note only, no row differs
    write_json_atomic(edl_path, _make_edl_payload([4.2, 6.0, 5.1]), fsync=True, cleanup="always")
    mismatch_hash = _sha_file(edl_path)
    plan_mismatch = ep.read_plan(app, project["id"])
    assert plan_mismatch["note"] is not None
    assert "3" in plan_mismatch["note"] and "7" in plan_mismatch["note"]
    assert all(r["differs"] is None for r in plan_mismatch["rows"])
    assert _sha_file(edl_path) == mismatch_hash

    # 4. Same shot count, shot 2 differs by 0.3s (6.0 vs 6.3), shot 3 differs by 0.05s (5.1 vs 5.15)
    write_json_atomic(edl_path, _make_edl_payload([4.2, 6.3, 5.15, 3.8, 4.6, 5.0, 3.4]), fsync=True, cleanup="always")
    valid_hash = _sha_file(edl_path)
    plan_diff = ep.read_plan(app, project["id"])
    assert plan_diff["note"] is None
    assert plan_diff["rows"][0]["differs"] is None
    assert plan_diff["rows"][1]["seconds"] == 6.0
    diff2 = plan_diff["rows"][1]["differs"]
    assert diff2 is not None
    assert diff2["boardSeconds"] == 6.0
    assert diff2["edlSeconds"] == 6.3
    assert "6.3" in diff2["text"]
    assert plan_diff["rows"][2]["differs"] is None
    assert _sha_file(edl_path) == valid_hash

    # Writing a row never modifies 06_edit_decision_list.json
    ep.write_row(app, project["id"], {"how": "改一下剪法"}, shot_id="sh_2", base_version=plan_diff["version"])
    assert _sha_file(edl_path) == valid_hash


def test_checks_fallback_and_facts_write_rules(tmp_path, monkeypatch, caplog):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_local(store)
    plan = ep.read_plan(app, project["id"])

    # Music only accepts trackId
    with pytest.raises(service.ScriptSheetError) as exc_info:
        ep.write_row(app, project["id"], {"text": "不许改文字"}, fact="music", base_version=plan["version"])
    assert exc_info.value.http_status == 422

    plan = ep.write_row(app, project["id"], {"trackId": "track-42"}, fact="music", base_version=plan["version"])
    assert plan["facts"]["music"]["trackId"] == "track-42"
    assert plan["facts"]["music"]["text"] == "夏夜公路，说话时自动压低"
    assert plan["facts"]["music"]["state"] == "missing"
    assert plan["facts"]["music"]["title"] == ""

    # Subtitle and cover editable
    plan = ep.write_row(app, project["id"], {"text": "一行最多 12 字"}, fact="subtitle", base_version=plan["version"])
    assert plan["facts"]["subtitle"]["text"] == "一行最多 12 字"

    plan = ep.write_row(app, project["id"], {"text": "用第 2 镜当封面", "shotId": "sh_2"}, fact="cover", base_version=plan["version"])
    assert plan["facts"]["cover"] == {"text": "用第 2 镜当封面", "shotId": "sh_2", "proposal": None}

    # Invalid cover shotId -> 404
    with pytest.raises(service.ScriptSheetError) as exc_bad_cover:
        ep.write_row(app, project["id"], {"shotId": "sh_nope"}, fact="cover", base_version=plan["version"])
    assert exc_bad_cover.value.http_status == 404

    # checks is read-only
    with pytest.raises(service.ScriptSheetError) as exc_checks:
        ep.write_row(app, project["id"], {"text": "不许改"}, fact="checks", base_version=plan["version"])
    assert exc_checks.value.http_status == 422

    # Stale baseVersion -> 409
    with pytest.raises(service.ScriptSheetError) as exc_ver:
        ep.write_row(app, project["id"], {"how": "过期的"}, shot_id="sh_1", base_version=plan["version"] - 1)
    assert exc_ver.value.http_status == 409

    # checks unreadable fallback logs warning and catches real exceptions
    monkeypatch.setattr(ep, "_load_output_checks_spec", lambda: (_ for _ in ()).throw(ValueError("broken-checks")))
    with caplog.at_level("WARNING", logger=ep.__name__):
        fallback_plan = ep.read_plan(app, project["id"])
    assert fallback_plan["facts"]["checks"] == {"count": None, "text": "出片时自动查"}
    assert any("broken-checks" in rec.getMessage() for rec in caplog.records)

    # Unexpected RuntimeError is not swallowed silently
    monkeypatch.setattr(ep, "_load_output_checks_spec", lambda: (_ for _ in ()).throw(RuntimeError("unexpected")))
    with pytest.raises(RuntimeError, match="unexpected"):
        ep.read_plan(app, project["id"])


def test_upstream_camera_as_how_text_edits_423_and_route_dispatch(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch)
    up_project, _ = _seed_delivered_handoff(store, media_root)

    up_plan = ep.read_plan(app, up_project["id"])
    assert [r["id"] for r in up_plan["rows"]] == ["hs_1", "hs_2"]
    assert up_plan["rows"][0]["how"] == "中景固定，直接切入"
    assert up_plan["rows"][1]["how"] == "俯拍推近"
    assert [r["start"] for r in up_plan["rows"]] == [0, 4.2]
    assert up_plan["seconds"] == 10.2

    # Routes registered as browser, cost=False
    registry = Registry()
    script_routes.register(registry)
    ops = {o["op"]: o for o in registry.catalog()["operations"]}
    assert "script.row" in ops
    assert ops["script.row"]["authorization"] == "browser"
    assert ops["script.row"]["cost"] is False

    ctx = RequestContext(app=app, headers={}, method="POST", path="/api/desk/run/script.row", params={}, query="")
    status, body = registry.dispatch(ctx, "script.row", {
        "projectId": up_project["id"],
        "shotId": "hs_1",
        "baseVersion": up_plan["version"],
        "change": {"how": "不许改"},
    })
    assert status == 423
    assert body["error"]["code"] == "upstream_owned"

    for fact in ("subtitle", "cover"):
        status, body = registry.dispatch(ctx, "script.row", {
            "projectId": up_project["id"],
            "fact": fact,
            "baseVersion": up_plan["version"],
            "change": {"text": "不许改"},
        })
        assert status == 423
        assert body["error"]["code"] == "upstream_owned"

    # Changing music trackId is allowed even on upstream projects and keeps project revision intact
    rev_before = store.get_project(up_project["id"])["revision"]
    status, body = registry.dispatch(ctx, "script.row", {
        "projectId": up_project["id"],
        "fact": "music",
        "baseVersion": up_plan["version"],
        "change": {"trackId": "up-track-1"},
    })
    assert status == 200
    assert body["data"]["facts"]["music"]["trackId"] == "up-track-1"
    assert store.get_project(up_project["id"])["revision"] == rev_before
    from studio.direct.handoff_contract import read_delivered_handoff
    assert read_delivered_handoff(store, up_project["id"], device_id=None) is not None

    # Local project via script.row route
    local = _seed_local(store)
    local_plan = ep.read_plan(app, local["id"])
    status, body = registry.dispatch(ctx, "script.row", {
        "projectId": local["id"],
        "shotId": "sh_1",
        "baseVersion": local_plan["version"],
        "change": {"how": "快进开场", "howNote": "前 0.5 秒留白"},
    })
    assert status == 200
    assert body["data"]["rows"][0]["how"] == "快进开场"
    assert body["data"]["rows"][0]["howNote"] == "前 0.5 秒留白"


def test_add_part_ai_blocks_and_save_ai(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch)
    project = _seed_local(store)

    script_view = service.read_sheet(app, project["id"], "script")
    assert script_view["plan"] is None
    assert script_view["tabs"]["plan"]["seconds"] == 32.1

    plan_view = service.read_sheet(app, project["id"], "plan")
    assert plan_view["plan"] is not None
    assert len(plan_view["plan"]["rows"]) == 7

    blocks = ep.ai_blocks(app, store.get_project(project["id"]))
    by_id = {b["id"]: b for b in blocks}
    assert "sh_1" in by_id and "fact-subtitle" in by_id and "fact-cover" in by_id
    assert "fact-music" not in by_id

    saved = ep.save_ai(
        app, project["id"],
        {"sh_1": {"how": "AI 建议：硬切开场"}, "fact-subtitle": {"text": "一行不超过 12 字"}},
        base_version=plan_view["plan"]["version"],
    )
    assert saved["rows"][0]["how"] == "AI 建议：硬切开场"
    assert saved["facts"]["subtitle"]["text"] == "一行不超过 12 字"

    # Locked block rejected by save_ai
    store.set_block_lock(project["id"], "edl", "plan-sh_2", True)
    with pytest.raises(service.ScriptSheetError) as exc_locked:
        ep.save_ai(
            app, project["id"],
            {"sh_2": {"how": "不许改"}},
            base_version=saved["version"],
        )
    assert exc_locked.value.http_status == 409
    assert exc_locked.value.code == "block_locked"

    # Upstream ai_blocks are locked and save_ai returns 423
    up_project, _ = _seed_delivered_handoff(store, media_root)
    up_blocks = ep.ai_blocks(app, store.get_project(up_project["id"]))
    assert len(up_blocks) == 2
    assert all(b["locked"] is True for b in up_blocks)
    with pytest.raises(service.ScriptSheetError) as exc_up:
        ep.save_ai(app, up_project["id"], {"hs_1": {"how": "不许改"}}, base_version=1)
    assert exc_up.value.http_status == 423
    assert exc_up.value.code == "upstream_owned"


def test_music_fact_resolves_title_states_and_keeps_user_note(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch)
    sha_a = "a" * 64
    sha_b = "b" * 64
    _seed_music_library(media_root, [(sha_a, "夏夜公路"), (sha_b, "凌晨便利店")])

    project = _seed_local(store)
    plan = ep.read_plan(app, project["id"])

    # Select track A -> title comes from library, user note kept
    plan = ep.write_row(app, project["id"], {"trackId": sha_a}, fact="music", base_version=plan["version"])
    assert plan["facts"]["music"] == {
        "text": "夏夜公路，说话时自动压低",
        "trackId": sha_a,
        "title": "夏夜公路",
        "state": "ok",
    }

    # Switch to track B -> title changes, user note does NOT change
    plan = ep.write_row(app, project["id"], {"trackId": sha_b}, fact="music", base_version=plan["version"])
    assert plan["facts"]["music"] == {
        "text": "夏夜公路，说话时自动压低",
        "trackId": sha_b,
        "title": "凌晨便利店",
        "state": "ok",
    }

    # Clear selection -> state is none, title empty, user note kept
    plan = ep.write_row(app, project["id"], {"trackId": None}, fact="music", base_version=plan["version"])
    assert plan["facts"]["music"] == {
        "text": "夏夜公路，说话时自动压低",
        "trackId": None,
        "title": "",
        "state": "none",
    }

    # Re-select B, then delete B from the music library -> state missing, empty title
    plan = ep.write_row(app, project["id"], {"trackId": sha_b}, fact="music", base_version=plan["version"])
    import shutil
    shutil.rmtree(media_root / "library" / "music" / sha_b)
    _seed_music_library(media_root, [(sha_a, "夏夜公路")])
    missing_plan = ep.read_plan(app, project["id"])
    assert missing_plan["facts"]["music"] == {
        "text": "夏夜公路，说话时自动压低",
        "trackId": sha_b,
        "title": "",
        "state": "missing",
    }

    # Corrupt library index -> state unreadable, empty title (no old title fallback)
    (media_root / "library" / "music" / "index.json").write_text("{broken", encoding="utf-8")
    unreadable_plan = ep.read_plan(app, project["id"])
    assert unreadable_plan["facts"]["music"] == {
        "text": "夏夜公路，说话时自动压低",
        "trackId": sha_b,
        "title": "",
        "state": "unreadable",
    }

    # Upstream project without body note still gets live title from library
    _seed_music_library(media_root, [(sha_a, "夏夜公路")])
    up_project, _ = _seed_delivered_handoff(store, media_root, job_id="job-music-up")
    up_plan = ep.read_plan(app, up_project["id"])
    up_plan = ep.write_row(app, up_project["id"], {"trackId": sha_a}, fact="music", base_version=up_plan["version"])
    assert up_plan["facts"]["music"] == {
        "text": "",
        "trackId": sha_a,
        "title": "夏夜公路",
        "state": "ok",
    }

    # App without media_review.music -> state unreadable, empty title
    no_music_app = types.SimpleNamespace(
        store=store,
        asset_index_path=app.asset_index_path,
        desk_hooks=app.desk_hooks,
    )
    assert ep.read_plan(no_music_app, up_project["id"])["facts"]["music"] == {
        "text": "",
        "trackId": sha_a,
        "title": "",
        "state": "unreadable",
    }


def test_edl_bridge_external_drive_offline_distinct_from_missing_and_unreadable(tmp_path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch)

    # 1. No workspace connected -> treated as absent (None)
    p_none = _seed_local(store)
    assert ep.read_plan(app, p_none["id"])["note"] is None

    # 2. Local directory existed when connected, then deleted (not under /Volumes/) -> absent (None)
    import shutil
    local_ws = media_root / "ws-deleted-local"
    local_ws.mkdir()
    p_deleted = _seed_local(store, workspace=local_ws)
    shutil.rmtree(local_ws)
    assert ep.read_plan(app, p_deleted["id"])["note"] is None

    # 3. Connected workspace on an unplugged external drive under /Volumes/ -> offline note
    ext_ws = media_root / "ws-ext-placeholder"
    ext_ws.mkdir()
    p_ext = _seed_local(store, workspace=ext_ws)
    raw_store = store._load()
    for proj in raw_store["projects"]:
        if proj["id"] == p_ext["id"]:
            proj["local_workspace"]["local_path"] = "/Volumes/UnpluggedDiskTestS18/project-a"
    write_json_atomic(store.path, raw_store, fsync=True, cleanup="always")
    offline_note = ep.read_plan(app, p_ext["id"])["note"]
    assert offline_note == "决策表在没插上的硬盘里，这次没对"
    assert offline_note != "决策表读不出来"

    # 4. Unexpected ProjectStoreError -> unreadable note
    orig_ws_path = store.local_workspace_path
    monkeypatch.setattr(
        store,
        "local_workspace_path",
        lambda pid: (_ for _ in ()).throw(ProjectStoreError("store_corrupt", "坏了")) if pid == p_none["id"] else orig_ws_path(pid),
    )
    assert ep.read_plan(app, p_none["id"])["note"] == "决策表读不出来"


def test_upstream_overlay_concurrent_music_and_cover_preserve_both_and_versions(tmp_path, monkeypatch):
    import threading
    import time

    app, store, media_root = _make_app(tmp_path, monkeypatch)
    up_project, _ = _seed_delivered_handoff(store, media_root, job_id="job-plan-race")
    pid = up_project["id"]
    start_version = ep.read_plan(app, pid)["version"]

    # Force a deterministic read-modify-write overlap if locking is missing
    orig_read = ep._read_overlay
    orig_write = ep._write_overlay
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

    monkeypatch.setattr(ep, "_read_overlay", slow_read)
    monkeypatch.setattr(ep, "_write_overlay", spy_write)

    # Part A: 20 threads race with the exact same base_version -> exactly 1 wins, 19 get 409
    barrier = threading.Barrier(20)
    race_ok: list[int] = []
    race_conflict: list[int] = []
    res_lock = threading.Lock()

    def race_worker(idx: int):
        barrier.wait()
        try:
            if idx % 2 == 0:
                ep.write_row(app, pid, {"trackId": f"race-t-{idx}"}, fact="music", base_version=start_version)
            else:
                ep.write_row(app, pid, {"shotId": "hs_1" if (idx // 2) % 2 == 0 else "hs_2"}, fact="cover", base_version=start_version)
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

    # Part B: 20 threads (10 music, 10 cover) retry on 409 -> both stay, versions consecutive
    # Ensure cover changes always toggle to avoid no-op skipping by resetting overlay cleanly
    overlay_path = ep._overlay_path(app, pid)
    overlay_path.unlink(missing_ok=True)
    recorded_versions.clear()

    start_v = ep.read_plan(app, pid)["version"]
    # Expand delivered descriptor to 10 shots so every cover thread sets a distinct shotId
    desc_path = media_root / "ws-job-plan-race" / "video-inputs" / "job-plan-race" / "video.json"
    desc = json.loads(desc_path.read_text(encoding="utf-8"))
    desc["shots"] = [
        {
            "shot": {"shotId": f"hs_{i}", "startSeconds": float(i - 1), "endSeconds": float(i)},
            "dialogue": f"d{i}",
            "subtitle": f"s{i}",
            "camera": "固定",
            "audio": "",
            "visual": {"text": f"v{i}"},
        }
        for i in range(1, 11)
    ]
    write_json_atomic(desc_path, desc, fsync=True, cleanup="always")

    barrier2 = threading.Barrier(20)
    errors: list[BaseException] = []

    def retry_worker(idx: int):
        try:
            barrier2.wait()
            for _ in range(200):
                cur = ep.read_plan(app, pid)["version"]
                try:
                    if idx < 10:
                        ep.write_row(app, pid, {"trackId": f"t-{idx}"}, fact="music", base_version=cur)
                    else:
                        ep.write_row(app, pid, {"shotId": f"hs_{idx - 9}"}, fact="cover", base_version=cur)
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
    final_plan = ep.read_plan(app, pid)
    assert final_plan["version"] == start_v + 20
    assert final_plan["facts"]["music"]["trackId"] in {f"t-{i}" for i in range(10)}
    assert final_plan["facts"]["cover"]["shotId"] in {f"hs_{i}" for i in range(1, 11)}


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


def test_write_row_returns_exact_same_keys_and_preserves_proposals(tmp_path, monkeypatch):
    """S20 r2 item 11: script.row response matches script.show keys at every layer and keeps proposals."""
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
                    "askId": "ask_plan_keep",
                    "page": "plan",
                    "state": "done",
                    "stopped": False,
                    "items": [
                        {
                            "id": "sh_2",
                            "baseTitle": "切近，三刀快切",
                            "baseText": "每刀约 1.5 秒，跟着键盘声",
                            "text": {"how": "切近，三刀快切", "howNote": "每刀约 1 秒，跟着键盘声"},
                            "used": None,
                            "invented": [],
                        },
                        {
                            "id": "fact-subtitle",
                            "baseText": "跟着口播出，一行不超过 14 个字",
                            "text": {"text": "一行不超过 12 个字"},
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

    show_before = service.read_sheet(app, pid, "plan")["plan"]
    assert show_before["rows"][1]["proposal"] is not None
    assert show_before["facts"]["subtitle"]["proposal"] is not None

    written = ep.write_row(
        app,
        pid,
        {"how": "直接切入"},
        shot_id="sh_1",
        base_version=show_before["version"],
    )
    show_after = service.read_sheet(app, pid, "plan")["plan"]

    assert _collect_keys_by_layer(written) == _collect_keys_by_layer(show_after)
    assert written["rows"][1]["proposal"] == show_after["rows"][1]["proposal"]
    assert written["rows"][1]["proposal"] is not None
    assert written["facts"]["subtitle"]["proposal"] == show_after["facts"]["subtitle"]["proposal"]
    assert written["facts"]["subtitle"]["proposal"] is not None


"""Server contract tests for trip_text.{list,show,mark,label,fix,unfix}."""
from __future__ import annotations

import builtins
import hashlib
import json
import logging
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.intake import asset_library_index as ali
from scripts.intake import local_speech, text_search
from scripts.pipeline import shot_segments
from studio.desk import cli
from studio.desk.sessions import agent_token
from tests.test_desk_runtime import _live_studio, _raw_http


def _agent_headers(state_dir: Path, csrf: str, identity: str = "helper-bot") -> dict[str, str]:
    token = agent_token(state_dir, identity)
    return {
        "X-Desk-Agent": identity,
        "Authorization": f"Bearer {token}",
        "X-Content-OS-CSRF": csrf,
    }


def _sha(tag: str) -> str:
    return hashlib.sha256(tag.encode("utf-8")).hexdigest()


def _trip_id(archive_dir: str) -> str:
    return hashlib.sha256(archive_dir.encode("utf-8")).hexdigest()[:16]


def _row_id(file_sha: str, start_ms: int, end_ms: int, kind: str) -> str:
    return hashlib.sha256(f"{file_sha}:{start_ms}:{end_ms}:{kind}".encode("utf-8")).hexdigest()[:32]


def _digest(kind: str, *, text: str, shot: str = "", best_ms: int | None = None) -> str:
    payload = {"bestMs": best_ms, "shot": shot, "text": text} if kind == "visual" else {"text": text}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _post(port: int, headers: dict[str, str], op: str, body: dict) -> tuple[int, dict]:
    return _raw_http(port, "POST", f"/api/desk/run/{op}", body=body, headers=headers)


def _make_asset(
    *,
    asset_id: str,
    rel_path: str,
    title: str,
    sha_tag: str | None = None,
    category: str = "video",
    public_status: str = "可以",
    captured_at: str = "2026-10-05T08:00:00Z",
    place: str = "",
    orientation: str = "横屏",
    duration_ms: int = 12000,
    segments: list[dict] | None = None,
    speech: list[dict] | None = None,
    tier: str | None = None,
    original_asset_id: str | None = None,
    part: dict | None = None,
) -> dict:
    file_sha = _sha(sha_tag or asset_id)
    entry: dict = {
        "asset_id": asset_id,
        "title": title,
        "category": category,
        "public_status": public_status,
        "card_path": f"cards/{asset_id}.asset.md",
        "icloud_copy": None,
        "source_project": "trip-src",
        "source": "trip-src",
        "source_relative_path": rel_path,
        "source_sha256": file_sha,
        "source_size": 1024,
        "notes": "",
        "tags": [],
        "uses": [],
        "cuts": [],
        "capturedAt": captured_at,
        "place": place,
        "orientation": orientation,
        "durationMs": duration_ms,
        "segments": list(segments or []),
        "speech": list(speech or []),
        "tier": tier,
        "originalAssetId": original_asset_id,
        "part": part,
    }
    return entry


def _seed_index(index_path: Path, entries: list[dict]) -> dict:
    index = ali.empty_index()
    for entry in entries:
        index, _ = ali.upsert_asset(index, entry)
    ali.save_index(index_path, index)
    return index


@pytest.fixture
def env(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    index_path = state_dir / "asset-library" / ali.INDEX_NAME
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))
    monkeypatch.setattr(cli, "_state", lambda: state_dir)
    return SimpleNamespace(
        root=tmp_path,
        media_root=media_root,
        state_dir=state_dir,
        index_path=index_path,
    )


def test_list_show_filtering_sorting_flags_fields_and_empty_trip(env):
    """Covers rules 1, 2, 7 plus rowId/digest/ordering/shot/bestMs/people/sendTitle/unseen/empty library."""
    with _live_studio(env.state_dir) as (_srv, app, port, csrf, web, _local):
        app.asset_index_path = env.index_path
        agent = _agent_headers(env.state_dir, csrf)
        # Empty library first.
        st0, body0 = _post(port, web, "trip_text.list", {})
        assert st0 == 200, body0
        assert body0["data"]["trips"] == []
        assert body0["data"]["latest"] is None
        assert body0["data"]["summary"] == {
            "autoSend": None,
            "autoSendSource": "unknown",
            "paused": False,
            "pauseReason": None,
            "pauseMessage": "",
            "eligibleLegacyCount": 0,
            "backfill": {
                "active": False,
                "batchId": None,
                "counts": {"sent": 0, "skipped": 0, "retry": 0, "waiting": 0},
            },
        }

        # Populate two dated trips and one ungrouped trip, plus excluded items.
        entries = [
            # Trip A (newer: 2026-10-12): 1 normal video with visual + speech, 1 unseen video,
            # 1 private video, 1 photo, 1 cut-tier video, 1 old video + its repaired replacement,
            # 1 split long video original + its part.
            _make_asset(
                asset_id="vid_a1",
                rel_path="素材归档/2026-10-12_山谷行程/2026-10-12_山谷_云海日出.mp4",
                title="2026-10-12_山谷_云海日出",
                place="山谷",
                captured_at="2026-10-12T07:30:00Z",
                segments=[
                    {
                        "startMs": 3000,
                        "endMs": 6000,
                        "visual": "小孩在小区楼下跑过，正脸看镜头",
                        "shot": "近景",
                        "bestMs": 4200,
                        "people": True,
                        "by": "ai",
                    },
                    {
                        "startMs": 0,
                        "endMs": 3000,
                        "visual": "远山云海慢慢散开",
                        "shot": "远景",
                        "bestMs": 1500,
                        "people": False,
                        "by": "ai",
                    },
                ],
                speech=[
                    {"startMs": 0, "endMs": 2500, "text": "太阳刚露头", "source": "local"},
                    {"startMs": 3500, "endMs": 5500, "text": "今天风挺舒服", "source": "local"},
                ],
            ),
            _make_asset(
                asset_id="vid_a_unseen1",
                rel_path="素材归档/2026-10-12_山谷行程/IMG_0099.mp4",
                title="IMG_0099",
                captured_at="2026-10-12T08:00:00Z",
                segments=[],
                speech=[],
            ),
            _make_asset(
                asset_id="vid_a_priv",
                rel_path="素材归档/2026-10-12_山谷行程/私密标题不应出现.mp4",
                title="私密标题不应出现",
                public_status="先别公开",
                captured_at="2026-10-12T08:10:00Z",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "不应泄露"}],
            ),
            _make_asset(
                asset_id="img_a_photo",
                rel_path="素材归档/2026-10-12_山谷行程/photo01.jpg",
                title="一张照片",
                category="photo",
                captured_at="2026-10-12T08:12:00Z",
            ),
            _make_asset(
                asset_id="vid_a_cut",
                rel_path="素材归档/2026-10-12_山谷行程/建议删的视频.mp4",
                title="建议删的视频",
                tier="建议删",
                captured_at="2026-10-12T08:15:00Z",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "全糊了"}],
            ),
            _make_asset(
                asset_id="vid_a_old",
                rel_path="素材归档/2026-10-12_山谷行程/旧文件.mp4",
                title="旧文件",
                captured_at="2026-10-12T08:20:00Z",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "旧的抖动画面"}],
            ),
            _make_asset(
                asset_id="vid_a_repaired",
                rel_path="素材归档/2026-10-12_山谷行程/修好版本.mp4",
                title="修好版本",
                original_asset_id="vid_a_old",
                captured_at="2026-10-12T08:20:00Z",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "稳住后的山路", "shot": "中景", "bestMs": 2000}],
            ),
            _make_asset(
                asset_id="vid_a_long_orig",
                rel_path="素材归档/2026-10-12_山谷行程/长视频原件.mp4",
                title="长视频原件",
                captured_at="2026-10-12T08:25:00Z",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "完整长视频"}],
            ),
            _make_asset(
                asset_id="vid_a_long_p1",
                rel_path="素材归档/2026-10-12_山谷行程/长视频_p1.mp4",
                title="长视频_p1",
                original_asset_id="vid_a_long_orig",
                part={"no": 1, "startMs": 0, "endMs": 5000},
                captured_at="2026-10-12T08:25:00Z",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "切出的第一段", "shot": "无效景别", "bestMs": 9999}],
            ),
            # Trip B (older: 2026-09-01)
            _make_asset(
                asset_id="vid_b1",
                rel_path="素材归档/2026-09-01_海岸/浪花.mp4",
                title="浪花拍岸",
                captured_at="2026-09-01T16:00:00Z",
                segments=[{"startMs": 0, "endMs": 4000, "visual": "海浪打在礁石上"}],
            ),
            # Ungrouped trip (archiveDir == "")
            _make_asset(
                asset_id="vid_u1",
                rel_path="solo.mp4",
                title="未分目录片段",
                captured_at="2026-08-01T10:00:00Z",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "窗外雨滴"}],
            ),
        ]
        _seed_index(env.index_path, entries)

        # Agent can call list and show.
        st_list, list_body = _post(port, agent, "trip_text.list", {})
        assert st_list == 200, list_body
        trips = list_body["data"]["trips"]
        assert [t["tripId"] for t in trips] == [
            _trip_id("2026-10-12_山谷行程"),
            _trip_id("2026-09-01_海岸"),
            _trip_id(""),
        ]
        assert list_body["data"]["latest"] == _trip_id("2026-10-12_山谷行程")
        assert trips[2]["label"] == "没分趟的"
        assert trips[0]["date"] == "2026-10-12"
        assert trips[0]["clips"] == 4  # vid_a1, vid_a_unseen, vid_a_repaired, vid_a_long_p1
        assert trips[0]["unseen"] == 1
        assert trips[0]["pickedRows"] == 0

        # Show Trip A via agent.
        tid_a = _trip_id("2026-10-12_山谷行程")
        st_show, show_body = _post(port, agent, "trip_text.show", {"tripId": tid_a})
        assert st_show == 200, show_body
        data = show_body["data"]
        raw_dump = json.dumps(data, ensure_ascii=False)
        assert "私密标题不应出现" not in raw_dump
        assert "vid_a_priv" not in raw_dump
        assert "img_a_photo" not in raw_dump
        assert "vid_a_cut" not in raw_dump
        assert "vid_a_old" not in raw_dump
        assert "vid_a_long_orig" not in raw_dump

        assert data["hidden"] == {"private": 1, "photos": 1}
        assert data["unseen"] == {"count": 1, "assetVersions": [{"assetId": "vid_a_unseen1", "version": 1}]}

        clips_by_id = {c["assetId"]: c for c in data["clips"]}
        assert set(clips_by_id) == {"vid_a1", "vid_a_unseen1", "vid_a_repaired", "vid_a_long_p1"}

        c1 = clips_by_id["vid_a1"]
        assert c1["sendTitle"] == "云海日出"
        assert c1["asksWho"] is True
        assert c1["who"] == ""
        assert c1["sha256"] == _sha("vid_a1")
        assert c1["frame"] == text_search._frame_url("vid_a1", 1)

        # Ordering: startMs ascending, visual before speech on ties.
        assert [(r["startMs"], r["kind"]) for r in c1["rows"]] == [
            (0, "visual"),
            (0, "speech"),
            (3000, "visual"),
            (3500, "speech"),
        ]
        # Verify rowId, digest, default picked=False, sent="no", flags.
        r0, r1, r2, r3 = c1["rows"]
        assert r0["rowId"] == _row_id(_sha("vid_a1"), 0, 3000, "visual")
        assert r0["digest"] == _digest("visual", text="远山云海慢慢散开", shot="远景", best_ms=1500)
        assert r0["shot"] == "远景" and r0["bestMs"] == 1500 and r0["flags"] == []
        assert r1["rowId"] == _row_id(_sha("vid_a1"), 0, 2500, "speech")
        assert r1["digest"] == _digest("speech", text="太阳刚露头")
        assert r2["flags"] == ["child", "looks", "place"]
        assert all(r["picked"] is False and r["sent"] == "no" and r["edited"] is False and r["original"] is None for r in c1["rows"])

        # Invalid shot and out-of-range bestMs fall back to "" and None; bestMs == endMs is kept; IMG_0099 gets "第 N 条".
        c_rep = clips_by_id["vid_a_repaired"]
        assert c_rep["rows"][0]["bestMs"] == 2000
        assert c_rep["rows"][0]["shot"] == "中景"
        c_p1 = clips_by_id["vid_a_long_p1"]
        assert c_p1["rows"][0]["shot"] == ""
        assert c_p1["rows"][0]["bestMs"] is None
        assert c_p1["asksWho"] is False
        c_unseen = clips_by_id["vid_a_unseen1"]
        assert c_unseen["sendTitle"].startswith("第 ") and c_unseen["sendTitle"].endswith(" 条")

        assert data["counts"] == {
            "clips": 4,
            "withSpeech": 1,
            "asksWho": 1,
            "flagged": 1,
            "pickedRows": 0,
            "pickedClips": 0,
            "unreadable": 0,
        }


def test_real_auth_mark_label_and_stale_handling(env):
    """Real Desk authorization: agent denied on mark/label; browser succeeds; flagged rows still pickable; stale reported."""
    _seed_index(
        env.index_path,
        [
            _make_asset(
                asset_id="vid_m1",
                rel_path="素材归档/2026-11-01_秋游/2026-11-01_秋游_落叶步道.mp4",
                title="2026-11-01_秋游_落叶步道",
                captured_at="2026-11-01T09:00:00Z",
                segments=[
                    {"startMs": 0, "endMs": 3000, "visual": "小孩在公园跑", "shot": "中景", "bestMs": 1000, "people": True},
                    {"startMs": 3000, "endMs": 6000, "visual": "落叶铺满石阶", "shot": "远景", "bestMs": 4000},
                ],
            ),
            _make_asset(
                asset_id="vid_m2",
                rel_path="素材归档/2026-11-02_另一趟/clip_other.mp4",
                title="另一趟片段",
                captured_at="2026-11-02T09:00:00Z",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "湖面起雾"}],
            ),
        ],
    )
    tid = _trip_id("2026-11-01_秋游")
    tid_other = _trip_id("2026-11-02_另一趟")
    with _live_studio(env.state_dir) as (_srv, app, port, csrf, web, _local):
        app.asset_index_path = env.index_path
        agent = _agent_headers(env.state_dir, csrf)
        st, show = _post(port, web, "trip_text.show", {"tripId": tid})
        assert st == 200
        rows = show["data"]["clips"][0]["rows"]
        assert "child" in rows[0]["flags"]

        # Agent calling mark or label MUST be rejected with real 403 denied.
        st_am, body_am = _post(
            port, agent, "trip_text.mark",
            {"tripId": tid, "rows": [{"rowId": rows[0]["rowId"], "digest": rows[0]["digest"]}], "on": True},
        )
        assert st_am == 403 and body_am["error"]["code"] == "denied"

        st_al, body_al = _post(port, agent, "trip_text.label", {"tripId": tid, "name": "助手想改名"})
        assert st_al == 403 and body_al["error"]["code"] == "denied"

        # Browser marks one valid flagged row and one stale digest row; no 428 approval gate.
        st_m, body_m = _post(
            port, web, "trip_text.mark",
            {
                "tripId": tid,
                "rows": [
                    {"rowId": rows[0]["rowId"], "digest": rows[0]["digest"]},
                    {"rowId": rows[1]["rowId"], "digest": "0" * 32},
                ],
                "on": True,
            },
        )
        assert st_m == 200, body_m
        assert body_m["data"]["pickedRows"] == 1
        assert body_m["data"]["stale"] == [rows[1]["rowId"]]

        # State file exists under trip-text/<tripId>.json with 0o600 permissions.
        state_file = env.state_dir / "trip-text" / f"{tid}.json"
        assert state_file.is_file()
        assert stat.S_IMODE(state_file.stat().st_mode) == 0o600

        # Browser updates trip name, sendTitle, and who (trimmed); asksWho becomes False.
        st_l1, b_l1 = _post(port, web, "trip_text.label", {"tripId": tid, "name": "  深秋散步  "})
        assert st_l1 == 200 and b_l1["data"]["name"] == "深秋散步"

        st_l2, b_l2 = _post(
            port, web, "trip_text.label",
            {"tripId": tid, "assetId": "vid_m1", "version": 1, "title": "  金色小路  ", "who": "  朋友甲  "},
        )
        assert st_l2 == 200 and b_l2["data"]["who"] == "朋友甲" and b_l2["data"]["title"] == "金色小路"

        st_s2, show2 = _post(port, web, "trip_text.show", {"tripId": tid})
        assert st_s2 == 200
        assert show2["data"]["name"] == "深秋散步"
        assert show2["data"]["clips"][0]["sendTitle"] == "金色小路"
        assert show2["data"]["clips"][0]["who"] == "朋友甲"
        assert show2["data"]["clips"][0]["asksWho"] is False
        assert show2["data"]["counts"]["pickedRows"] == 1
        assert show2["data"]["counts"]["pickedClips"] == 1

        # Label without tripId resolves the trip from (assetId, version); switching to another trip stays isolated.
        st_l3, b_l3 = _post(port, web, "trip_text.label", {"assetId": "vid_m1", "version": 1, "who": "朋友乙"})
        assert st_l3 == 200 and b_l3["data"]["who"] == "朋友乙"
        st_other, show_other = _post(port, web, "trip_text.show", {"tripId": tid_other})
        assert st_other == 200 and show_other["data"]["counts"]["pickedRows"] == 0

        # Unmarking a row turns pickedRows back to 0.
        st_um, b_um = _post(
            port, web, "trip_text.mark",
            {"tripId": tid, "rows": [{"rowId": rows[0]["rowId"], "digest": rows[0]["digest"]}], "on": False},
        )
        assert st_um == 200 and b_um["data"]["pickedRows"] == 0 and b_um["data"]["stale"] == []

        # Length limits -> 422 too_long.
        st_tl1, b_tl1 = _post(port, web, "trip_text.label", {"tripId": tid, "name": "字" * 31})
        assert st_tl1 == 422 and b_tl1["error"]["code"] == "too_long"
        st_tl2, b_tl2 = _post(port, web, "trip_text.label", {"tripId": tid, "assetId": "vid_m1", "version": 1, "who": "人" * 13})
        assert st_tl2 == 422 and b_tl2["error"]["code"] == "too_long"
        st_tl3, b_tl3 = _post(port, web, "trip_text.label", {"tripId": tid, "assetId": "vid_m1", "version": 1, "title": "标" * 31})
        assert st_tl3 == 422 and b_tl3["error"]["code"] == "too_long"


def test_fix_unfix_pick_ownership_and_rescan_preservation(env):
    """Covers rules 3 & 4: browser keeps pick, agent drops pick, relook drops pick & preserves human visual,
    re-transcribe preserves human speech, unfix restores initial original."""
    _seed_index(
        env.index_path,
        [
            _make_asset(
                asset_id="vid_f1",
                rel_path="素材归档/2026-11-10_测试/clip1.mp4",
                title="第一段",
                captured_at="2026-11-10T10:00:00Z",
                segments=[
                    {"startMs": 0, "endMs": 3000, "visual": "原画面一", "shot": "中景", "bestMs": 1000, "by": "ai", "owner": "look"},
                    {"startMs": 3000, "endMs": 6000, "visual": "原画面二", "shot": "远景", "bestMs": 4000, "by": "ai", "owner": "look"},
                ],
                speech=[
                    {"startMs": 0, "endMs": 2000, "text": "原口播一句", "source": "local"},
                ],
            )
        ],
    )
    tid = _trip_id("2026-11-10_测试")
    with _live_studio(env.state_dir) as (_srv, app, port, csrf, web, _local):
        app.asset_index_path = env.index_path
        agent = _agent_headers(env.state_dir, csrf)
        _, show = _post(port, web, "trip_text.show", {"tripId": tid})
        rows = show["data"]["clips"][0]["rows"]
        v0 = next(r for r in rows if r["kind"] == "visual" and r["startMs"] == 0)
        s0 = next(r for r in rows if r["kind"] == "speech" and r["startMs"] == 0)
        v1 = next(r for r in rows if r["kind"] == "visual" and r["startMs"] == 3000)

        # Pick all three rows as browser.
        st_m, bm = _post(
            port, web, "trip_text.mark",
            {"tripId": tid, "rows": [{"rowId": r["rowId"], "digest": r["digest"]} for r in (v0, s0, v1)], "on": True},
        )
        assert st_m == 200 and bm["data"]["pickedRows"] == 3

        # 1) Browser fixes visual v0 twice -> pick stays on; original remains initial "原画面一".
        st_f1, bf1 = _post(
            port, web, "trip_text.fix",
            {"tripId": tid, "rowId": v0["rowId"], "digest": v0["digest"], "text": "  本人改后一  "},
        )
        assert st_f1 == 200, bf1
        assert bf1["data"]["row"]["text"] == "本人改后一"
        assert bf1["data"]["row"]["edited"] is True
        assert bf1["data"]["row"]["original"] == "原画面一"
        assert bf1["data"]["row"]["picked"] is True
        assert bf1["data"]["pickedRows"] == 3

        # Stale digest on fix -> 409 row_changed, retry with fresh digest succeeds.
        st_stale, b_stale = _post(
            port, web, "trip_text.fix",
            {"tripId": tid, "rowId": v0["rowId"], "digest": v0["digest"], "text": "旧指纹重发"},
        )
        assert st_stale == 409 and b_stale["error"]["code"] == "row_changed"

        fresh_digest = bf1["data"]["row"]["digest"]
        st_f2, bf2 = _post(
            port, web, "trip_text.fix",
            {"tripId": tid, "rowId": v0["rowId"], "digest": fresh_digest, "text": "本人再改一次"},
        )
        assert st_f2 == 200
        assert bf2["data"]["row"]["original"] == "原画面一"
        assert bf2["data"]["row"]["picked"] is True

        # 2) Agent fixes speech s0 -> pick MUST drop automatically; written to index with by="human" and original.
        st_af, baf = _post(
            port, agent, "trip_text.fix",
            {"tripId": tid, "rowId": s0["rowId"], "digest": s0["digest"], "text": "助手改后的口播"},
        )
        assert st_af == 200, baf
        assert baf["data"]["row"]["text"] == "助手改后的口播"
        assert baf["data"]["row"]["edited"] is True
        assert baf["data"]["row"]["original"] == "原口播一句"
        assert baf["data"]["row"]["picked"] is False
        assert baf["data"]["pickedRows"] == 2

        # Re-look (owner="look") overwrites unedited v1 (dropping its pick!) but preserves human-edited v0.
        shot_segments.replace_segments(
            env.index_path,
            "vid_f1",
            1,
            [
                {"startMs": 0, "endMs": 3000, "visual": "重看试图覆盖v0", "shot": "中景", "bestMs": 1000},
                {"startMs": 3000, "endMs": 6000, "visual": "重看更新后的画面二", "shot": "远景", "bestMs": 4000},
            ],
            owner="look",
        )
        # Re-transcribe via local_speech._write_asset_speech (both overlapping rows and empty no_voice).
        local_speech._write_asset_speech(
            app,
            "vid_f1",
            _sha("vid_f1"),
            state="done",
            has_voice=True,
            new_rows=[
                {"startMs": 0, "endMs": 2000, "text": "重转写试图覆盖", "source": "local"},
                {"startMs": 2500, "endMs": 4000, "text": "新增的一句口播", "source": "local"},
            ],
        )
        # Even if whisper later produces empty rows (no_voice), human speech row must remain intact & status stay done.
        local_speech._write_asset_speech(
            app,
            "vid_f1",
            _sha("vid_f1"),
            state="no_voice",
            has_voice=False,
            new_rows=[],
        )

        _, show_after = _post(port, web, "trip_text.show", {"tripId": tid})
        after_rows = show_after["data"]["clips"][0]["rows"]
        v0_after = next(r for r in after_rows if r["rowId"] == v0["rowId"])
        v1_after = next(r for r in after_rows if r["rowId"] == v1["rowId"])
        s0_after = next(r for r in after_rows if r["rowId"] == s0["rowId"])

        assert v0_after["text"] == "本人再改一次" and v0_after["picked"] is True
        assert v1_after["text"] == "重看更新后的画面二" and v1_after["picked"] is False
        assert s0_after["text"] == "助手改后的口播" and s0_after["edited"] is True and s0_after["original"] == "原口播一句"
        assert local_speech.speech_of(app, "vid_f1")["state"] == "done"

        # 3) Unfix visual v0 and speech s0 -> restores original texts and clears edited/original.
        st_uv, buv = _post(port, web, "trip_text.unfix", {"tripId": tid, "rowId": v0["rowId"]})
        assert st_uv == 200, buv
        assert buv["data"]["row"]["text"] == "原画面一"
        assert buv["data"]["row"]["edited"] is False
        assert buv["data"]["row"]["original"] is None

        st_us, bus = _post(port, agent, "trip_text.unfix", {"tripId": tid, "rowId": s0["rowId"]})
        assert st_us == 200, bus
        assert bus["data"]["row"]["text"] == "原口播一句"
        assert bus["data"]["row"]["edited"] is False
        assert bus["data"]["row"]["original"] is None

        # Unfix on an unedited row is idempotent.
        st_us2, bus2 = _post(port, agent, "trip_text.unfix", {"tripId": tid, "rowId": s0["rowId"]})
        assert st_us2 == 200 and bus2["data"]["row"]["text"] == "原口播一句"

        # Fix text > 2000 -> 422 too_long.
        st_long, b_long = _post(
            port, web, "trip_text.fix",
            {"tripId": tid, "rowId": v0["rowId"], "digest": buv["data"]["row"]["digest"], "text": "长" * 2001},
        )
        assert st_long == 422 and b_long["error"]["code"] == "too_long"


def test_errors_unreadable_rows_and_safe_logs(env, caplog):
    """Covers rule 6 error codes, BE-11 unreadable vs missing vs denied, and unreadable row warnings without leaks."""
    _seed_index(
        env.index_path,
        [
            _make_asset(
                asset_id="vid_e1",
                rel_path="素材归档/2026-11-20_查错/机密标题不可入日志.mp4",
                title="机密标题不可入日志",
                captured_at="2026-11-20T10:00:00Z",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "正常一句"}],
                speech=[{"startMs": 0, "endMs": 1500, "text": "机密口播不可入日志", "source": "local"}],
            )
        ],
    )
    tid = _trip_id("2026-11-20_查错")

    with _live_studio(env.state_dir) as (_srv, app, port, _csrf, web, _agent):
        app.asset_index_path = env.index_path

        # trip_missing -> 404
        st, body = _post(port, web, "trip_text.show", {"tripId": "deadbeefdeadbeef"})
        assert st == 404 and body["error"]["code"] == "trip_missing"
        assert str(env.root) not in body["error"]["message"]

        # row_missing -> 404 (on mark, fix, unfix)
        st, body = _post(port, web, "trip_text.fix", {"tripId": tid, "rowId": "a" * 32, "digest": "b" * 32, "text": "改"})
        assert st == 404 and body["error"]["code"] == "row_missing"
        st, body = _post(port, web, "trip_text.unfix", {"tripId": tid, "rowId": "a" * 32})
        assert st == 404 and body["error"]["code"] == "row_missing"
        st, body = _post(
            port, web, "trip_text.mark",
            {"tripId": tid, "rows": [{"rowId": "a" * 32, "digest": "b" * 32}], "on": True},
        )
        assert st == 404 and body["error"]["code"] == "row_missing"

        # Corrupt trip-text/<tripId>.json -> 503 trip_text_unreadable (NEVER silently treated as empty picks).
        state_file = env.state_dir / "trip-text" / f"{tid}.json"
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text("{broken json", encoding="utf-8")
        st, body = _post(port, web, "trip_text.show", {"tripId": tid})
        assert st == 503 and body["error"]["code"] == "trip_text_unreadable"
        assert str(env.root) not in body["error"]["message"]
        st_l, body_l = _post(port, web, "trip_text.list", {})
        assert st_l == 503 and body_l["error"]["code"] == "trip_text_unreadable"
        state_file.unlink()

        # Permission denied on state file -> 403 folder_denied.
        state_file.write_text('{"picks":{}}', encoding="utf-8")
        state_file.chmod(0o000)
        try:
            if os.geteuid() != 0:
                st, body = _post(port, web, "trip_text.show", {"tripId": tid})
                assert st == 403 and body["error"]["code"] == "folder_denied"
                assert str(env.root) not in body["error"]["message"]
        finally:
            state_file.chmod(0o600)
            state_file.unlink()

        # Inject unreadable rows (bad startMs/endMs and missing sha256) directly via patched load_index.
        from scripts.intake import trip_text

        bad_index = ali.load_index(env.index_path)
        ver = bad_index["assets"][0]["versions"][0]
        ver["segments"].append({"startMs": "bad", "endMs": 3000, "visual": "坏起止不该返回"})
        ver["speech"].append({"startMs": 5000, "endMs": 4000, "text": "机密口播不可入日志"})
        bad_index["assets"].append({
            "asset_id": "vid_bad_sha",
            "assetId": "vid_bad_sha",
            "title": "机密标题不可入日志",
            "category": "video",
            "public_status": "可以",
            "source_relative_path": "素材归档/2026-11-20_查错/bad.mp4",
            "versions": [{"version": 1, "sha256": "", "segments": [{"startMs": 0, "endMs": 1000, "visual": "无指纹"}]}],
        })
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="intake.trip_text"):
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(ali, "load_index", lambda _path: bad_index)
                st, body = _post(port, web, "trip_text.show", {"tripId": tid})
        assert st == 200, body
        assert body["data"]["counts"]["unreadable"] == 3
        all_texts = [r["text"] for c in body["data"]["clips"] for r in c["rows"]]
        assert "坏起止不该返回" not in all_texts and "无指纹" not in all_texts
        log_blob = "\n".join(rec.getMessage() for rec in caplog.records)
        assert log_blob  # warning logged
        assert "机密标题不可入日志" not in log_blob
        assert "机密口播不可入日志" not in log_blob
        assert str(env.root) not in log_blob

        # Corrupt index.json -> 503 index_unreadable.
        env.index_path.write_text("{not-json", encoding="utf-8")
        st, body = _post(port, web, "trip_text.show", {"tripId": tid})
        assert st == 503 and body["error"]["code"] == "index_unreadable"
        assert str(env.root) not in body["error"]["message"]


def test_show_300_clips_6_rows_does_not_read_per_clip_files(env, monkeypatch):
    """300 clips x 6 rows: show must not read disk files per clip."""
    entries = []
    for i in range(300):
        entries.append(
            _make_asset(
                asset_id=f"clip_{i:04d}",
                rel_path=f"素材归档/2026-12-01_大趟/clip_{i:04d}.mp4",
                title=f"2026-12-01_大趟_画面{i:04d}",
                captured_at="2026-12-01T12:00:00Z",
                segments=[
                    {"startMs": k * 2000, "endMs": (k + 1) * 2000, "visual": f"第{k}段画面", "shot": "中景", "bestMs": k * 2000 + 500}
                    for k in range(4)
                ],
                speech=[
                    {"startMs": k * 3000, "endMs": k * 3000 + 1500, "text": f"第{k}句口播", "source": "local"}
                    for k in range(2)
                ],
            )
        )
    _seed_index(env.index_path, entries)
    tid = _trip_id("2026-12-01_大趟")

    with _live_studio(env.state_dir) as (_srv, app, port, _csrf, web, _agent):
        app.asset_index_path = env.index_path
        open_count = 0
        real_open = builtins.open

        def counting_open(file, *args, **kwargs):
            nonlocal open_count
            if isinstance(file, (str, os.PathLike)):
                open_count += 1
            return real_open(file, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", counting_open)
        st, body = _post(port, web, "trip_text.show", {"tripId": tid})
        monkeypatch.undo()

        assert st == 200, body
        assert body["data"]["counts"]["clips"] == 300
        assert sum(len(c["rows"]) for c in body["data"]["clips"]) == 1800
        # Only index + terms + trip state (plus HTTP/session overhead), never O(300).
        assert open_count < 20, f"too many file opens: {open_count}"


def test_flags_precision_and_flagged_clip_count(env):
    """Positive & negative cases for child/looks/place, dynamic place rules, and clip-level counts.flagged."""
    _seed_index(
        env.index_path,
        [
            # Clip 1: TWO flagged rows (visual + speech) -> must contribute only 1 to counts.flagged.
            _make_asset(
                asset_id="vid_flg1",
                rel_path="素材归档/2026-12-10_词表/c1.mp4",
                title="词表一",
                place="蓝湖/东岸，北",
                captured_at="2026-12-10T09:00:00Z",
                segments=[
                    {"startMs": 0, "endMs": 2000, "visual": "小孩在草坪上玩"},
                    {"startMs": 2000, "endMs": 4000, "visual": "大人们安静聊天"},
                    {"startMs": 4000, "endMs": 6000, "visual": "戴眼镜的长发路人走过"},
                    {"startMs": 6000, "endMs": 8000, "visual": "背影慢慢走远"},
                ],
                speech=[
                    {"startMs": 0, "endMs": 2000, "text": "沿着东岸慢慢走", "source": "local"},
                    {"startMs": 2000, "endMs": 4000, "text": "往北看风景", "source": "local"},
                ],
            ),
            # Clip 2: Place positive (词表 + 专名后缀) and negative (学校/公司/地铁站等泛称不报).
            _make_asset(
                asset_id="vid_flg2",
                rel_path="素材归档/2026-12-10_词表/c2.mp4",
                title="词表二",
                place="",
                captured_at="2026-12-10T09:10:00Z",
                segments=[
                    {"startMs": 0, "endMs": 2000, "visual": "他在学校门口等车"},
                    {"startMs": 2000, "endMs": 4000, "visual": "去公司办公室和地铁站公交站"},
                    {"startMs": 4000, "endMs": 6000, "visual": "路过青松大学南门"},
                    {"startMs": 6000, "endMs": 8000, "visual": "拍到家门口门牌"},
                ],
            ),
            # Clip 3: Completely clean clip -> not counted in counts.flagged.
            _make_asset(
                asset_id="vid_flg3",
                rel_path="素材归档/2026-12-10_词表/c3.mp4",
                title="词表三",
                place="",
                captured_at="2026-12-10T09:20:00Z",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "阳光照在树叶上"}],
            ),
        ],
    )
    tid = _trip_id("2026-12-10_词表")
    with _live_studio(env.state_dir) as (_srv, app, port, _csrf, web, _local):
        app.asset_index_path = env.index_path
        st, body = _post(port, web, "trip_text.show", {"tripId": tid})
        assert st == 200, body
        data = body["data"]
        by_id = {c["assetId"]: c for c in data["clips"]}

        r1 = {r["text"]: r["flags"] for r in by_id["vid_flg1"]["rows"]}
        assert r1["小孩在草坪上玩"] == ["child"]
        assert r1["大人们安静聊天"] == []
        assert r1["戴眼镜的长发路人走过"] == ["looks"]
        assert r1["背影慢慢走远"] == []
        assert r1["沿着东岸慢慢走"] == ["place"]
        assert r1["往北看风景"] == []  # 1-char split fragment "北" must not trigger place

        r2 = {r["text"]: r["flags"] for r in by_id["vid_flg2"]["rows"]}
        assert r2["他在学校门口等车"] == []
        assert r2["去公司办公室和地铁站公交站"] == []
        assert r2["路过青松大学南门"] == ["place"]
        assert r2["拍到家门口门牌"] == ["place"]

        # 5 flagged rows across 2 clips -> counts.flagged MUST count clips (2), not rows (5).
        assert data["counts"]["flagged"] == 2


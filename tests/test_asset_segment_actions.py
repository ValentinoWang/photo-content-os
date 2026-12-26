"""F12a: star/unstar/take, look segments with crash resume, AI refine with grounded verification, and fix."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from scripts.atomic_write import write_bytes_atomic, write_json_atomic
from scripts.intake import asset_library_index as ali
from scripts.intake import project_usage, segment_actions, text_search
from scripts.media import file_sha256
from scripts.pipeline import shot_segments
from studio.desk import cli
from studio.desk.sessions import agent_token
from tests.test_desk_runtime import _live_studio, _raw_http, _wait_job_terminal


def _ffmpeg_clip(dest: Path, *, color: str = "blue", duration_s: float = 1.5) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg is required")
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg, "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s=160x90:r=10:d={duration_s}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(dest),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    return dest


def _make_jpeg(dest: Path, color: tuple[int, int, int] = (40, 120, 200)) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (64, 48), color)
    img.save(dest, "JPEG", quality=85)
    return dest


def _make_asset_entry(
    *,
    asset_id: str,
    rel_path: str,
    sha256: str,
    size: int,
    title: str,
    media_type: str | None = None,
    location_id: str = "local",
    public_status: str = "可公开",
    facts: str = "",
    segments: list[dict] | None = None,
    usage: dict | None = None,
) -> dict:
    entry: dict = {
        "asset_id": asset_id,
        "title": title,
        "category": "video" if media_type == "video" else "photo" if media_type == "image" else "general",
        "public_status": public_status,
        "card_path": f"cards/{asset_id}.asset.md",
        "icloud_copy": None,
        "source_project": "p-src",
        "source": "p-src",
        "source_relative_path": rel_path,
        "source_sha256": sha256,
        "source_size": size,
        "notes": "",
        "tags": [],
        "uses": [],
        "cuts": [],
        "facts": facts,
        "segments": list(segments or []),
        "locations": [{"path": rel_path, "locationId": location_id, "kind": "original"}],
        "usage": usage or {"favorites": [], "added": [], "used": []},
    }
    return entry


def _seed_index(index_path: Path, entries: list[dict]) -> dict:
    index = ali.empty_index()
    for entry in entries:
        index, _ = ali.upsert_asset(index, entry)
    ali.save_index(index_path, index)
    return index


def _post(port: int, headers: dict[str, str], op: str, body: dict) -> tuple[int, dict]:
    return _raw_http(port, "POST", f"/api/desk/run/{op}", body=body, headers=headers)


def _approve_and_wait(port: int, headers: dict[str, str], op: str, body: dict) -> tuple[dict, dict]:
    st, pending = _post(port, headers, op, body)
    assert st == 428, (op, st, pending)
    ask_id = pending["askId"]
    st2, decided = _post(port, headers, "asks.decide", {"askId": ask_id, "decision": "approve"})
    assert st2 == 200, (st2, decided)
    job_id = decided["data"]["receipt"]["jobId"]
    job = _wait_job_terminal(port, job_id, headers)
    return pending, job


@pytest.fixture
def env_root(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))
    monkeypatch.setattr(cli, "_state", lambda: state_dir)
    return SimpleNamespace(tmp=tmp_path, media_root=media_root, state_dir=state_dir, index_path=state_dir / "asset-library" / ali.INDEX_NAME)


def test_star_and_unstar_independent_segments_and_approval(env_root):
    clip = _ffmpeg_clip(env_root.media_root / "2026" / "v1.mp4", color="blue", duration_s=4.0)
    _seed_index(
        env_root.index_path,
        [_make_asset_entry(asset_id="vid1", rel_path="2026/v1.mp4", sha256=file_sha256(clip), size=clip.stat().st_size, title="测试视频", media_type="video")],
    )

    with _live_studio(env_root.state_dir) as (server, app, port, csrf, web, agent):
        app.asset_index_path = env_root.index_path
        app.media_root = env_root.media_root

        # Agent calling action="star" MUST get 428 approval gate.
        st_agent, body_agent = _post(
            port, agent, "assets.add",
            {"assetId": "vid1", "version": 1, "action": "star", "startMs": 0, "endMs": 1500, "key": "agent-star-1"},
        )
        assert st_agent == 428, (st_agent, body_agent)

        # Web stars two distinct segments directly on the same video.
        st1, r1 = _post(
            port, web, "assets.add",
            {"assetId": "vid1", "version": 1, "action": "star", "startMs": 0, "endMs": 1500, "key": "star-a"},
        )
        assert st1 == 200 and r1["data"]["starred"] is True
        assert len(r1["data"]["favorites"]) == 1

        st2, r2 = _post(
            port, web, "assets.add",
            {"assetId": "vid1", "version": 1, "action": "star", "startMs": 2000, "endMs": 3500, "key": "star-b"},
        )
        assert st2 == 200 and r2["data"]["starred"] is True
        assert len(r2["data"]["favorites"]) == 2

        # Whole-asset star stays separate from both segment stars.
        st_whole, r_whole = _post(
            port, web, "assets.add",
            {"assetId": "vid1", "version": 1, "action": "star", "key": "star-whole"},
        )
        assert st_whole == 200 and len(r_whole["data"]["favorites"]) == 3

        # Unstarring segment A leaves segment B and whole-asset star intact.
        st3, r3 = _post(
            port, web, "assets.add",
            {"assetId": "vid1", "version": 1, "action": "unstar", "startMs": 0, "endMs": 1500, "key": "unstar-a"},
        )
        assert st3 == 200 and r3["data"]["starred"] is True
        pairs = {(f["startMs"], f["endMs"]) for f in r3["data"]["favorites"]}
        assert pairs == {(2000, 3500), (None, None)}

        # Unstarring remaining entries leaves favorites empty and usage.used untouched.
        st4, _ = _post(
            port, web, "assets.add",
            {"assetId": "vid1", "version": 1, "action": "unstar", "startMs": 2000, "endMs": 3500, "key": "unstar-b"},
        )
        st5, r5 = _post(
            port, web, "assets.add",
            {"assetId": "vid1", "version": 1, "action": "unstar", "key": "unstar-whole"},
        )
        assert st4 == 200 and st5 == 200 and r5["data"]["starred"] is False
        assert r5["data"]["favorites"] == []

        # Read back index from disk: usage.used is strictly empty.
        loaded = ali.load_index(env_root.index_path)
        usage = ali.get_asset(loaded, "vid1")["versions"][-1]["usage"]
        assert usage["used"] == []
        assert usage["favorites"] == []

        # Invalid half-range rejected with 422.
        st_bad, bad = _post(
            port, web, "assets.add",
            {"assetId": "vid1", "action": "star", "startMs": 1000, "key": "bad-range"},
        )
        assert st_bad == 422 and bad["error"]["code"] == "invalid_range"


def test_look_two_videos_quote_approval_idempotency_fix_and_search(env_root):
    v1 = _ffmpeg_clip(env_root.media_root / "2026" / "lake.mp4", color="cyan", duration_s=2.0)
    v2 = _ffmpeg_clip(env_root.media_root / "2026" / "ridge.mp4", color="orange", duration_s=2.0)
    _seed_index(
        env_root.index_path,
        [
            _make_asset_entry(asset_id="vid1", rel_path="2026/lake.mp4", sha256=file_sha256(v1), size=v1.stat().st_size, title="湖边", media_type="video"),
            _make_asset_entry(asset_id="vid2", rel_path="2026/ridge.mp4", sha256=file_sha256(v2), size=v2.stat().st_size, title="山脊", media_type="video"),
        ],
    )

    calls: list[str] = []

    def analyze(inputs, execution_id):
        item = inputs[0]
        aid = item["assetId"]
        calls.append(aid)
        win = item["sheetWindows"][0]
        if aid == "vid1":
            return {
                aid: {
                    "segments": [
                        {
                            "startMs": win["startMs"],
                            "endMs": win["endMs"],
                            "visual": "蓝天下的平静湖面微风拂过芦苇",
                            "speech": "",
                            "reason": "适合作为安静收尾",
                            "stable": True,
                        }
                    ]
                }
            }
        return {
            aid: {
                "segments": [
                    {
                        "startMs": win["startMs"],
                        "endMs": win["endMs"],
                        "visual": "橙色夕阳映照山脊远景缓缓推进",
                        "speech": "快到山顶了",
                        "reason": "节奏舒缓",
                        "steady": False,
                    }
                ]
            }
        }

    with _live_studio(env_root.state_dir) as (server, app, port, csrf, web, _):
        app.asset_index_path = env_root.index_path
        app.media_root = env_root.media_root
        app.footage_vision = SimpleNamespace(analyze=analyze, via="Codex", price=lambda n: 0)

        items = [{"assetId": "vid1", "version": 1}, {"assetId": "vid2", "version": 1}]
        req = {"items": items, "key": "look-batch-1"}

        # First call returns 428 with exact count, frames, cap=0, billing="quota"; model not called.
        st, pending = _post(port, web, "assets.look", req)
        assert st == 428, (st, pending)
        assert pending["ask"]["calls"] == 2
        assert pending["ask"]["frames"] == 2
        assert pending["ask"]["cap"] == 0
        assert pending["ask"]["billing"] == "quota"
        assert calls == []

        # Approve and wait for completion.
        st_dec, dec = _post(port, web, "asks.decide", {"askId": pending["askId"], "decision": "approve"})
        assert st_dec == 200, dec
        job = _wait_job_terminal(port, dec["data"]["receipt"]["jobId"], web)
        assert job["state"] == "done", job
        assert calls == ["vid1", "vid2"]

        # Same key sent a second time does NOT call model again.
        st_dup, dup = _post(port, web, "assets.look", req)
        assert st_dup == 200, dup
        assert calls == ["vid1", "vid2"]

        # Verify persisted segments use `stable` (never `steady`) and separate `visual` from `reason`.
        loaded = ali.load_index(env_root.index_path)
        s1 = ali.get_asset(loaded, "vid1")["versions"][-1]["segments"][0]
        s2 = ali.get_asset(loaded, "vid2")["versions"][-1]["segments"][0]
        assert s1["stable"] is True and "steady" not in s1
        assert s2["stable"] is False and "steady" not in s2
        assert s1["visual"] == "蓝天下的平静湖面微风拂过芦苇"
        assert s1["reason"] == "适合作为安静收尾"
        assert "适合作为安静收尾" not in s1["visual"]

        # Searchable via assets.segments using a phrase from visual.
        st_seg, seg_res = _post(
            port, web, "assets.segments",
            {"query": "芦苇", "assetVersions": items},
        )
        assert st_seg == 200 and len(seg_res["data"]["segments"]) == 1
        assert seg_res["data"]["segments"][0]["assetId"] == "vid1"
        assert seg_res["data"]["segments"][0]["startMs"] == s1["startMs"]
        assert seg_res["data"]["segments"][0]["endMs"] == s1["endMs"]

        # Human fixes vid1's sentence via assets.fix.
        st_fix, fix_res = _post(
            port, web, "assets.fix",
            {
                "assetId": "vid1",
                "version": 1,
                "startMs": s1["startMs"],
                "endMs": s1["endMs"],
                "visual": "人改过的湖边晚霞倒影",
                "text": "人补的一句话",
                "key": "fix-1",
            },
        )
        assert st_fix == 200, fix_res
        assert fix_res["data"]["segment"]["by"] == "human"

        # Mismatched range returns 409 range_changed.
        st_rc, rc = _post(
            port, web, "assets.fix",
            {"assetId": "vid1", "version": 1, "startMs": 123, "endMs": 456, "visual": "错范围", "key": "fix-rc"},
        )
        assert st_rc == 409 and rc["error"]["code"] == "range_changed"

        # Re-looking forcibly must preserve the human-fixed segment.
        def analyze_new(inputs, execution_id):
            aid = inputs[0]["assetId"]
            win = inputs[0]["sheetWindows"][0]
            return {aid: {"segments": [{"startMs": win["startMs"], "endMs": win["endMs"], "visual": "重新看图覆盖尝试"}]}}

        app.footage_vision = SimpleNamespace(analyze=analyze_new, via="Codex", price=lambda n: 0)
        segment_actions.look_segments(app, [{"assetId": "vid1", "version": 1}], key="look-force-1", force=True)
        loaded_after = ali.load_index(env_root.index_path)
        s1_after = ali.get_asset(loaded_after, "vid1")["versions"][-1]["segments"]
        assert len(s1_after) == 1
        assert s1_after[0]["by"] == "human"
        assert s1_after[0]["visual"] == "人改过的湖边晚霞倒影"
        assert s1_after[0]["speech"] == "人补的一句话"


def test_look_crash_after_first_video_resumes_only_second(env_root):
    v1 = _ffmpeg_clip(env_root.media_root / "2026" / "c1.mp4", color="green", duration_s=1.5)
    v2 = _ffmpeg_clip(env_root.media_root / "2026" / "c2.mp4", color="yellow", duration_s=1.5)
    _seed_index(
        env_root.index_path,
        [
            _make_asset_entry(asset_id="c1", rel_path="2026/c1.mp4", sha256=file_sha256(v1), size=v1.stat().st_size, title="第一条", media_type="video"),
            _make_asset_entry(asset_id="c2", rel_path="2026/c2.mp4", sha256=file_sha256(v2), size=v2.stat().st_size, title="第二条", media_type="video"),
        ],
    )
    log_path = env_root.tmp / "model_calls.jsonl"
    items = [{"assetId": "c1", "version": 1}, {"assetId": "c2", "version": 1}]

    # Child process runs look_segments and dies with os._exit(9) during the second video.
    script = (
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "from types import SimpleNamespace\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'scripts')!r})\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
        "from intake import segment_actions\n"
        f"log_file = Path({str(log_path)!r})\n"
        "def analyze(inputs, execution_id):\n"
        "    aid = inputs[0]['assetId']\n"
        "    with log_file.open('a', encoding='utf-8') as f:\n"
        "        f.write(json.dumps({'assetId': aid}) + '\\n')\n"
        "        f.flush()\n"
        "    if aid == 'c2':\n"
        "        os._exit(9)\n"
        "    win = inputs[0]['sheetWindows'][0]\n"
        "    return {aid: {'segments': [{'startMs': win['startMs'], 'endMs': win['endMs'], 'visual': '第一条绿色画面'}]}}\n"
        f"app = SimpleNamespace(store=SimpleNamespace(state_dir=Path({str(env_root.state_dir)!r})), asset_index_path=Path({str(env_root.index_path)!r}), media_root=Path({str(env_root.media_root)!r}), footage_vision=SimpleNamespace(analyze=analyze, via='Codex', price=lambda n: 0))\n"
        f"segment_actions.look_segments(app, {items!r}, key='crash-run-1')\n"
    )
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, check=False)
    assert proc.returncode == 9, proc.stderr.decode("utf-8", errors="replace")

    # Verify c1 is already persisted in the index while c2 has no segments yet.
    mid = ali.load_index(env_root.index_path)
    assert len(ali.get_asset(mid, "c1")["versions"][-1]["segments"]) == 1
    assert ali.get_asset(mid, "c2")["versions"][-1]["segments"] == []

    # Restart live server and re-request [c1, c2] with a new key: quote and calls ONLY cover c2!
    second_calls: list[str] = []

    def analyze_resume(inputs, execution_id):
        aid = inputs[0]["assetId"]
        second_calls.append(aid)
        win = inputs[0]["sheetWindows"][0]
        return {aid: {"segments": [{"startMs": win["startMs"], "endMs": win["endMs"], "visual": "第二条黄色画面"}]}}

    with _live_studio(env_root.state_dir) as (server, app, port, csrf, web, _):
        app.asset_index_path = env_root.index_path
        app.media_root = env_root.media_root
        app.footage_vision = SimpleNamespace(analyze=analyze_resume, via="Codex", price=lambda n: 0)

        pending, job = _approve_and_wait(port, web, "assets.look", {"items": items, "key": "crash-run-2"})
        assert pending["ask"]["calls"] == 1
        assert pending["ask"]["frames"] == 1
        assert job["state"] == "done", job
        assert second_calls == ["c2"]

    first_calls = [json.loads(line)["assetId"] for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert first_calls == ["c1", "c2"]
    final_idx = ali.load_index(env_root.index_path)
    assert ali.get_asset(final_idx, "c1")["versions"][-1]["segments"][0]["visual"] == "第一条绿色画面"
    assert ali.get_asset(final_idx, "c2")["versions"][-1]["segments"][0]["visual"] == "第二条黄色画面"


def test_refine_grounded_picks_and_fallbacks(env_root):
    _seed_index(
        env_root.index_path,
        [
            _make_asset_entry(
                asset_id="a1",
                rel_path="2026/a1.mp4",
                sha256="a" * 64,
                size=100,
                title="湖边黄昏",
                media_type="video",
                segments=[{"startMs": 0, "endMs": 4000, "visual": "空旷湖面夕阳慢慢沉入远山，芦苇随风轻轻摇晃"}],
            ),
            _make_asset_entry(
                asset_id="a2",
                rel_path="2026/a2.mp4",
                sha256="b" * 64,
                size=200,
                title="夜幕营地",
                media_type="video",
                segments=[{"startMs": 1000, "endMs": 5000, "visual": "暖黄灯光亮起，帐篷外只剩虫鸣和远处树影"}],
            ),
            _make_asset_entry(
                asset_id="secret",
                rel_path="2026/secret.mp4",
                sha256="c" * 64,
                size=300,
                title="私密画面",
                media_type="video",
                public_status="先别公开",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "不应给模型的文字"}],
            ),
        ],
    )
    query = "收尾用，安静一点"
    asset_versions = [{"assetId": "a1", "version": 1}, {"assetId": "a2", "version": 1}, {"assetId": "secret", "version": 1}]
    idx = ali.load_index(env_root.index_path)
    # Baseline plain-text search is empty for this query.
    assert text_search.find_segments(idx, query, assetVersions=asset_versions)["segments"] == []

    seen_prompts: list[str] = []

    def good_model(prompt, scope, text):
        assert scope == "refine" and text == query
        seen_prompts.append(prompt)
        return json.dumps({
            "picks": [
                {"编号": "a1", "从": 0, "到": 4, "理由": "夕阳沉下适合结尾", "引用": "空旷湖面夕阳慢慢沉入远山"},
                {"编号": "a2", "从": 1, "到": 5, "理由": "暮色静谧", "引用": "帐篷外只剩虫鸣和远处树影"},
            ],
            "缺什么": ["缺少一段黑场淡出的空镜"],
        }, ensure_ascii=False)

    with _live_studio(env_root.state_dir) as (server, app, port, csrf, web, _):
        app.asset_index_path = env_root.index_path
        app.media_root = env_root.media_root
        app.footage_text_model = good_model
        app.footage_text_model.via = "Codex"

        pending, job = _approve_and_wait(
            port, web, "assets.refine",
            {"query": query, "assetVersions": asset_versions, "key": "refine-good"},
        )
        assert pending["ask"]["billing"] == "quota"
        assert pending["ask"]["cap"] == 0
        assert job["state"] == "done", job
        data = job["receipt"]
        assert data["by"] == "ai"
        assert data["lacking"] == ["缺少一段黑场淡出的空镜"]
        assert len(data["segments"]) == 2
        # Never leak "先别公开" items into the prompt!
        assert "不应给模型的文字" not in seen_prompts[0]
        assert "私密画面" not in seen_prompts[0]
        # Every returned quote exists in stored text.
        for seg in data["segments"]:
            stored_seg = ali.get_asset(idx, seg["assetId"])["versions"][-1]["segments"][0]
            assert seg["引用"] in stored_seg["visual"]

        # 4 failure modes MUST all fall back to by="text":
        bad_models = [
            # Fabricated quote
            lambda p, s, t: json.dumps({"picks": [{"编号": "a1", "从": 0, "到": 4, "理由": "编的", "引用": "根本不存在的原话"}]}),
            # Wrong seconds
            lambda p, s, t: json.dumps({"picks": [{"编号": "a1", "从": 0, "到": 99, "理由": "秒数错了", "引用": "空旷湖面"}]}),
            # Bad JSON
            lambda p, s, t: "{broken json",
            # Timeout
            lambda p, s, t: (_ for _ in ()).throw(TimeoutError("model timed out")),
        ]
        for idx_num, bad_fn in enumerate(bad_models):
            app.footage_text_model = bad_fn
            _, fb_job = _approve_and_wait(
                port, web, "assets.refine",
                {"query": query, "assetVersions": asset_versions, "key": f"refine-bad-{idx_num}"},
            )
            assert fb_job["state"] == "done", fb_job
            assert fb_job["receipt"]["by"] == "text", idx_num
            assert fb_job["receipt"]["segments"] == []

        # Missing text model -> 503 model_unavailable
        app.footage_text_model = None
        st_no, body_no = _post(
            port, web, "assets.refine",
            {"query": query, "assetVersions": asset_versions, "key": "refine-none"},
        )
        assert st_no == 503 and body_no["error"]["code"] == "model_unavailable"


def test_look_distinct_errors_for_photo_unreadable_and_offline_drive(env_root):
    photo = _make_jpeg(env_root.media_root / "2026" / "p1.jpg")
    broken = env_root.media_root / "2026" / "broken.mp4"
    write_bytes_atomic(broken, b"not-a-valid-video-file")

    ext_base = Path("/dev/shm") if Path("/dev/shm").is_dir() else env_root.tmp
    ext_dir = ext_base / f"pdesk-f12a-ext-{os.getpid()}-{int(time.time() * 1000)}"
    ext_video = _ffmpeg_clip(ext_dir / "2026" / "ext.mp4", color="red", duration_s=1.0)
    ext_sha = file_sha256(ext_video)
    ext_size = ext_video.stat().st_size
    ext_moved = ext_base / f"pdesk-f12a-ext-moved-{os.getpid()}-{int(time.time() * 1000)}"

    _seed_index(
        env_root.index_path,
        [
            _make_asset_entry(asset_id="ph1", rel_path="2026/p1.jpg", sha256=file_sha256(photo), size=photo.stat().st_size, title="照片", media_type="image"),
            _make_asset_entry(asset_id="bad1", rel_path="2026/broken.mp4", sha256=file_sha256(broken), size=broken.stat().st_size, title="坏视频", media_type="video"),
            _make_asset_entry(asset_id="ext1", rel_path="2026/ext.mp4", sha256=ext_sha, size=ext_size, title="外接盘视频", media_type="video", location_id="ext-disk"),
        ],
    )
    index_before = env_root.index_path.read_bytes()
    model_called = False

    def should_not_call(inputs, execution_id):
        nonlocal model_called
        model_called = True
        return {}

    try:
        with _live_studio(env_root.state_dir) as (server, app, port, csrf, web, _):
            app.asset_index_path = env_root.index_path
            app.media_root = env_root.media_root
            app.archive_roots = {"ext-disk": ext_dir}
            app.archive_volume_probe = lambda p: {"volumeId": "vol-ext"} if Path(p).resolve() == ext_dir.resolve() else {"volumeId": "vol-local"}
            app.footage_vision = SimpleNamespace(analyze=should_not_call, via="Codex", price=lambda n: 0)

            # Photo -> 422 photo_only
            st_ph, body_ph = _post(port, web, "assets.look", {"items": [{"assetId": "ph1", "version": 1}], "key": "err-ph"})
            assert st_ph == 422 and body_ph["error"]["code"] == "photo_only"

            # Unreadable/corrupt video -> 422 video_unreadable
            st_bad, body_bad = _post(port, web, "assets.look", {"items": [{"assetId": "bad1", "version": 1}], "key": "err-bad"})
            assert st_bad == 422 and body_bad["error"]["code"] == "video_unreadable"

            # Unplug external drive (rename away + probe returns None) -> 409 source_offline
            ext_dir.rename(ext_moved)
            app.archive_volume_probe = lambda p: None if Path(p) == ext_dir else {"volumeId": "vol-local"}
            st_off, body_off = _post(port, web, "assets.look", {"items": [{"assetId": "ext1", "version": 1}], "key": "err-off"})
            assert st_off == 409 and body_off["error"]["code"] == "source_offline"

            # Distinct messages, model never called, index byte-for-byte unchanged!
            msgs = {body_ph["error"]["message"], body_bad["error"]["message"], body_off["error"]["message"]}
            assert len(msgs) == 3
            assert not model_called
            assert env_root.index_path.read_bytes() == index_before
    finally:
        for d in (ext_dir, ext_moved):
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)


def test_cli_assets_add_take_matches_web(env_root, monkeypatch):
    v1 = _ffmpeg_clip(env_root.media_root / "2026" / "cli_a.mp4", color="blue", duration_s=1.0)
    v2 = _ffmpeg_clip(env_root.media_root / "2026" / "web_b.mp4", color="red", duration_s=1.0)
    _seed_index(
        env_root.index_path,
        [
            _make_asset_entry(asset_id="cli_a", rel_path="2026/cli_a.mp4", sha256=file_sha256(v1), size=v1.stat().st_size, title="CLI视频", media_type="video"),
            _make_asset_entry(asset_id="web_b", rel_path="2026/web_b.mp4", sha256=file_sha256(v2), size=v2.stat().st_size, title="Web视频", media_type="video"),
        ],
    )

    with _live_studio(env_root.state_dir) as (server, app, port, csrf, web, _):
        app.asset_index_path = env_root.index_path
        app.media_root = env_root.media_root
        proj = app.store.create_project(title="对比作品")
        pid = proj["id"]
        ws = env_root.media_root / "works" / pid
        ws.mkdir(parents=True, exist_ok=True)
        app.store.connect_workspace(pid, str(ws), expected_revision=proj["revision"])

        # CLI call: assets add cli_a --action take --project-id <pid>
        monkeypatch.setenv("CLAUDECODE", "1")
        token = agent_token(env_root.state_dir, "claude-code")
        assert token
        st_cli, res_cli = cli._run(port, ["assets", "add", "cli_a", "--action", "take", "--project-id", pid])
        assert st_cli == 200, (st_cli, res_cli)
        cli_take = res_cli["data"]["take"]
        assert cli_take is not None and cli_take["copies"]

        # Web call: assets.add web_b action=take
        st_web, res_web = _post(
            port, web, "assets.add",
            {"assetId": "web_b", "action": "take", "projectId": pid, "key": "web-take-1"},
        )
        assert st_web == 200, (st_web, res_web)
        web_take = res_web["data"]["take"]
        assert web_take is not None and web_take["copies"]

        # Both placed in workspace unclassified dir with identical shape, registered in material-usage.json, usage.used stays empty!
        assert set(cli_take.keys()) == set(web_take.keys())
        cli_rel = cli_take["copies"][0]["path"]
        web_rel = web_take["copies"][0]["path"]
        assert (ws / cli_rel).is_file() and (ws / web_rel).is_file()
        assert file_sha256(ws / cli_rel) == file_sha256(v1)
        assert file_sha256(ws / web_rel) == file_sha256(v2)
        existed, usage_doc = project_usage.load_material_usage(ws)
        assert existed is True
        assert {item["assetId"] for item in usage_doc["items"]} == {"cli_a", "web_b"}

        idx = ali.load_index(env_root.index_path)
        for aid in ("cli_a", "web_b"):
            u = ali.get_asset(idx, aid)["versions"][-1]["usage"]
            assert u["used"] == []
            assert any(ref["projectId"] == pid for ref in u["added"])


def test_replace_segments_keeps_both_owners_and_search_dedups(env_root):
    _seed_index(
        env_root.index_path,
        [_make_asset_entry(asset_id="dup1", rel_path="2026/d.mp4", sha256="d" * 64, size=50, title="双写测试", media_type="video")],
    )
    shot_segments.replace_segments(
        env_root.index_path,
        "dup1",
        1,
        [{
            "startMs": 0,
            "endMs": 3000,
            "visual": "挑镜头写的画面",
            "speech": "",
            "stable": True,
            "decision": "精选",
            "by": "ai",
            "shotId": "S1",
            "projectId": "proj1",
            "updatedAt": "2026-12-25T10:00:00Z",
        }],
        owner="shots:proj1",
    )
    shot_segments.replace_segments(
        env_root.index_path,
        "dup1",
        1,
        [{
            "startMs": 0,
            "endMs": 3000,
            "visual": "补看最新写的画面",
            "speech": "",
            "stable": True,
            "by": "ai",
            "owner": "look",
            "updatedAt": "2026-12-25T11:00:00Z",
        }],
        owner="look",
    )
    loaded = ali.load_index(env_root.index_path)
    segs = ali.get_asset(loaded, "dup1")["versions"][-1]["segments"]
    # Both owners stay stored on disk.
    assert len(segs) == 2
    # Search returns only ONE entry for (0, 3000): the most recently written one.
    found = text_search.find_segments(loaded, "", assetVersions=[{"assetId": "dup1", "version": 1}])
    assert len(found["segments"]) == 1
    assert "补看最新写的画面" in found["segments"][0]["引用"]

    # Human edit wins over a newer AI timestamp.
    shot_segments.replace_segments(
        env_root.index_path,
        "dup1",
        1,
        [{
            "startMs": 0,
            "endMs": 3000,
            "visual": "人改的优先画面",
            "speech": "",
            "stable": True,
            "by": "human",
            "updatedAt": "2026-12-24T00:00:00Z",
        }],
        owner="human",
    )
    loaded2 = ali.load_index(env_root.index_path)
    found2 = text_search.find_segments(loaded2, "", assetVersions=[{"assetId": "dup1", "version": 1}])
    assert len(found2["segments"]) == 1
    assert "人改的优先画面" in found2["segments"][0]["引用"]


def test_quote_does_not_hash_and_run_hashes_once_per_asset(env_root, monkeypatch):
    clips = []
    entries = []
    for idx in range(10):
        clip = _ffmpeg_clip(env_root.media_root / "2026" / f"q{idx}.mp4", color="blue", duration_s=1.0)
        clips.append(clip)
        entries.append(
            _make_asset_entry(
                asset_id=f"qv{idx}",
                rel_path=f"2026/q{idx}.mp4",
                sha256=file_sha256(clip),
                size=clip.stat().st_size,
                title=f"报价视频{idx}",
                media_type="video",
            )
        )
    _seed_index(env_root.index_path, entries)
    items = [{"assetId": f"qv{idx}", "version": 1} for idx in range(10)]

    import media as media_mod

    target_ss = segment_actions.shot_segments
    cached_calls: list[Path] = []
    file_sha_calls: list[Path] = []
    orig_cached = target_ss.cached_sha256
    orig_file_sha = media_mod.file_sha256

    def spy_cached(resolved, st):
        cached_calls.append(Path(resolved))
        return orig_cached(resolved, st)

    def spy_file_sha(path, **kwargs):
        file_sha_calls.append(Path(path))
        return orig_file_sha(path, **kwargs)

    media_mod._SHA256_CACHE.clear()
    monkeypatch.setattr(target_ss, "cached_sha256", spy_cached)
    monkeypatch.setattr(media_mod, "file_sha256", spy_file_sha)

    def analyze(inputs, execution_id):
        item = inputs[0]
        win = item["sheetWindows"][0]
        return {item["assetId"]: {"segments": [{"startMs": win["startMs"], "endMs": win["endMs"], "visual": "蓝色测试画面"}]}}

    app = SimpleNamespace(
        store=SimpleNamespace(state_dir=env_root.state_dir),
        asset_index_path=env_root.index_path,
        media_root=env_root.media_root,
        footage_vision=SimpleNamespace(analyze=analyze, via="Codex", price=lambda n: 0),
    )

    quote = segment_actions._quote_look(app, {"items": items})
    assert quote is not None
    assert quote["calls"] == 10 and quote["frames"] == 10
    assert cached_calls == [] and file_sha_calls == [], (
        f"quote must not hash videos, got cached={len(cached_calls)} file_sha={len(file_sha_calls)}"
    )

    res = segment_actions.look_segments(app, items, key="quote-hash-run")
    assert len(res["looked"]) == 10
    from collections import Counter
    counts = Counter(p.name for p in file_sha_calls)
    assert len(counts) == 10
    assert all(c == 1 for c in counts.values()), counts
    assert Counter(p.name for p in cached_calls) == counts


def test_partial_bad_items_skipped_while_good_videos_quoted_and_looked(env_root):
    photo = _make_jpeg(env_root.media_root / "2026" / "mix_p.jpg")
    broken = env_root.media_root / "2026" / "mix_bad.mp4"
    write_bytes_atomic(broken, b"not-a-valid-video")
    good = _ffmpeg_clip(env_root.media_root / "2026" / "mix_good.mp4", color="green", duration_s=1.2)
    ext_base = Path("/dev/shm") if Path("/dev/shm").is_dir() else env_root.tmp
    ext_dir = ext_base / f"pdesk-f12a-mix-ext-{os.getpid()}-{int(time.time() * 1000)}"
    ext_video = _ffmpeg_clip(ext_dir / "2026" / "mix_ext.mp4", color="red", duration_s=1.0)
    ext_sha = file_sha256(ext_video)
    ext_size = ext_video.stat().st_size
    ext_moved = ext_base / f"pdesk-f12a-mix-moved-{os.getpid()}-{int(time.time() * 1000)}"

    _seed_index(
        env_root.index_path,
        [
            _make_asset_entry(asset_id="mph", rel_path="2026/mix_p.jpg", sha256=file_sha256(photo), size=photo.stat().st_size, title="照片", media_type="image"),
            _make_asset_entry(asset_id="mbad", rel_path="2026/mix_bad.mp4", sha256=file_sha256(broken), size=broken.stat().st_size, title="坏视频", media_type="video"),
            _make_asset_entry(asset_id="mext", rel_path="2026/mix_ext.mp4", sha256=ext_sha, size=ext_size, title="离线盘视频", media_type="video", location_id="ext-disk"),
            _make_asset_entry(asset_id="mgood", rel_path="2026/mix_good.mp4", sha256=file_sha256(good), size=good.stat().st_size, title="好视频", media_type="video"),
        ],
    )
    try:
        ext_dir.rename(ext_moved)
        calls: list[str] = []

        def analyze(inputs, execution_id):
            aid = inputs[0]["assetId"]
            calls.append(aid)
            win = inputs[0]["sheetWindows"][0]
            return {aid: {"segments": [{"startMs": win["startMs"], "endMs": win["endMs"], "visual": "绿色可用画面"}]}}

        app = SimpleNamespace(
            store=SimpleNamespace(state_dir=env_root.state_dir),
            asset_index_path=env_root.index_path,
            media_root=env_root.media_root,
            archive_roots={"ext-disk": ext_dir},
            archive_volume_probe=lambda p: None if Path(p) == ext_dir else {"volumeId": "vol-local"},
            footage_vision=SimpleNamespace(analyze=analyze, via="Codex", price=lambda n: 0),
        )
        items = [
            {"assetId": "mph", "version": 1},
            {"assetId": "mbad", "version": 1},
            {"assetId": "mext", "version": 1},
            {"assetId": "mgood", "version": 1},
        ]
        quote = segment_actions._quote_look(app, {"items": items})
        assert quote is not None
        assert quote["calls"] == 1 and quote["frames"] == 1
        assert quote["targets"] == ["mgood@1"]
        skip_by_id = {s["assetId"]: s for s in quote["skipped"]}
        assert skip_by_id["mph"]["reason"] == "photo_only" and skip_by_id["mph"]["message"]
        assert skip_by_id["mbad"]["reason"] == "video_unreadable" and skip_by_id["mbad"]["message"]
        assert skip_by_id["mext"]["reason"] == "source_offline" and skip_by_id["mext"]["message"]

        res = segment_actions.look_segments(app, items, key="mix-run-1")
        assert calls == ["mgood"]
        assert [x["assetId"] for x in res["looked"]] == ["mgood"]
        assert {s["assetId"] for s in res["skipped"]} == {"mph", "mbad", "mext"}

        # When ALL selected items fail, raise the error (single or multiple).
        with pytest.raises(segment_actions.SegmentActionError) as exc_info:
            segment_actions._quote_look(app, {"items": items[:3]})
        assert exc_info.value.status == 422 and exc_info.value.code == "photo_only"
    finally:
        for d in (ext_dir, ext_moved):
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)


def test_three_window_video_crash_after_window_2_resumes_only_window_3(env_root, monkeypatch):
    clip = _ffmpeg_clip(env_root.media_root / "2026" / "long3.mp4", color="cyan", duration_s=3.0)
    _seed_index(
        env_root.index_path,
        [_make_asset_entry(asset_id="w3", rel_path="2026/long3.mp4", sha256=file_sha256(clip), size=clip.stat().st_size, title="三窗视频", media_type="video")],
    )
    three_windows = [
        {"no": 1, "startMs": 0, "endMs": 1000},
        {"no": 2, "startMs": 1000, "endMs": 2000},
        {"no": 3, "startMs": 2000, "endMs": 3000},
    ]
    log_path = env_root.tmp / "window_calls.jsonl"
    script = (
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "from types import SimpleNamespace\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'scripts')!r})\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
        "from intake import segment_actions\n"
        "from media_ops import rename_media_file\n"
        f"rename_media_file._sheet_windows = lambda row: {three_windows!r}\n"
        f"log_file = Path({str(log_path)!r})\n"
        "def analyze(inputs, execution_id):\n"
        "    win = inputs[0]['sheetWindows'][0]\n"
        "    with log_file.open('a', encoding='utf-8') as f:\n"
        "        f.write(json.dumps(win) + '\\n')\n"
        "        f.flush()\n"
        "    if win['no'] == 3:\n"
        "        os._exit(9)\n"
        "    return {'w3': {'segments': [{'startMs': win['startMs'], 'endMs': win['endMs'], 'visual': f'第{win[\"no\"]}窗画面'}]}}\n"
        f"app = SimpleNamespace(store=SimpleNamespace(state_dir=Path({str(env_root.state_dir)!r})), asset_index_path=Path({str(env_root.index_path)!r}), media_root=Path({str(env_root.media_root)!r}), footage_vision=SimpleNamespace(analyze=analyze, via='Codex', price=lambda n: 0))\n"
        "segment_actions.look_segments(app, [{'assetId': 'w3', 'version': 1}], key='win-crash-1')\n"
    )
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, check=False)
    assert proc.returncode == 9, proc.stderr.decode("utf-8", errors="replace")

    # Progress file saved windows 1 & 2 before crashing at window 3; index not yet finalized.
    progress = json.loads((env_root.state_dir / "segment-actions" / "look-progress.json").read_text(encoding="utf-8"))
    assert len(progress["windows"]) == 2

    from media_ops import rename_media_file
    monkeypatch.setattr(rename_media_file, "_sheet_windows", lambda row: list(three_windows))
    resume_calls: list[int] = []

    def analyze_resume(inputs, execution_id):
        win = inputs[0]["sheetWindows"][0]
        resume_calls.append(win["no"])
        return {"w3": {"segments": [{"startMs": win["startMs"], "endMs": win["endMs"], "visual": f"第{win['no']}窗画面"}]}}

    app = SimpleNamespace(
        store=SimpleNamespace(state_dir=env_root.state_dir),
        asset_index_path=env_root.index_path,
        media_root=env_root.media_root,
        footage_vision=SimpleNamespace(analyze=analyze_resume, via="Codex", price=lambda n: 0),
    )
    quote = segment_actions._quote_look(app, {"items": [{"assetId": "w3", "version": 1}]})
    assert quote is not None and quote["calls"] == 1 and quote["frames"] == 1

    res = segment_actions.look_segments(app, [{"assetId": "w3", "version": 1}], key="win-crash-2")
    assert resume_calls == [3]
    assert res["calls"] == 1

    # Index has all 3 segments and window scratch entries are cleaned up.
    idx = ali.load_index(env_root.index_path)
    segs = ali.get_asset(idx, "w3")["versions"][-1]["segments"]
    assert [(s["startMs"], s["endMs"], s["visual"]) for s in segs] == [
        (0, 1000, "第1窗画面"),
        (1000, 2000, "第2窗画面"),
        (2000, 3000, "第3窗画面"),
    ]
    progress_after = json.loads((env_root.state_dir / "segment-actions" / "look-progress.json").read_text(encoding="utf-8"))
    assert progress_after["windows"] == {}


def test_stopped_resumes_on_same_key_while_done_replays_cached(env_root):
    v1 = _ffmpeg_clip(env_root.media_root / "2026" / "st1.mp4", color="blue", duration_s=1.0)
    v2 = _ffmpeg_clip(env_root.media_root / "2026" / "st2.mp4", color="orange", duration_s=1.0)
    _seed_index(
        env_root.index_path,
        [
            _make_asset_entry(asset_id="st1", rel_path="2026/st1.mp4", sha256=file_sha256(v1), size=v1.stat().st_size, title="停下1", media_type="video"),
            _make_asset_entry(asset_id="st2", rel_path="2026/st2.mp4", sha256=file_sha256(v2), size=v2.stat().st_size, title="停下2", media_type="video"),
        ],
    )
    calls: list[str] = []

    def analyze(inputs, execution_id):
        aid = inputs[0]["assetId"]
        calls.append(aid)
        win = inputs[0]["sheetWindows"][0]
        return {aid: {"segments": [{"startMs": win["startMs"], "endMs": win["endMs"], "visual": f"{aid}画面"}]}}

    app = SimpleNamespace(
        store=SimpleNamespace(state_dir=env_root.state_dir),
        asset_index_path=env_root.index_path,
        media_root=env_root.media_root,
        footage_vision=SimpleNamespace(analyze=analyze, via="Codex", price=lambda n: 0),
    )
    items = [{"assetId": "st1", "version": 1}, {"assetId": "st2", "version": 1}]

    # Stop right after asset 1 completes.
    r_stop = segment_actions.look_segments(
        app, items, key="stop-resume-key",
        should_stop=lambda: len(calls) >= 1,
    )
    assert r_stop["stopped"] is True
    assert calls == ["st1"]
    journal_path = segment_actions._run_journal_path(app, "stop-resume-key")
    assert json.loads(journal_path.read_text(encoding="utf-8"))["state"] == "stopped"

    # Same key MUST resume and only call st2.
    r_done = segment_actions.look_segments(app, items, key="stop-resume-key")
    assert not r_done.get("stopped")
    assert calls == ["st1", "st2"]
    assert json.loads(journal_path.read_text(encoding="utf-8"))["state"] == "done"

    # Same key after state="done" MUST replay cached result without calling model.
    r_replay = segment_actions.look_segments(app, items, key="stop-resume-key")
    assert r_replay == r_done
    assert calls == ["st1", "st2"]


def test_extract_window_rows_clamps_bounds_and_drops_under_300ms():
    win = {"no": 1, "startMs": 2000, "endMs": 5000}
    rows = segment_actions._extract_window_rows(
        {
            "segments": [
                {"startMs": 0, "endMs": 9999000, "visual": "超界画面"},
                {"startMs": 2000, "endMs": 2200, "visual": "太短被丢"},
                {"startMs": 4800, "endMs": 9000, "visual": "裁完200ms也丢"},
            ]
        },
        win,
        "固定",
    )
    assert len(rows) == 1
    assert rows[0]["startMs"] == 2000 and rows[0]["endMs"] == 5000
    assert rows[0]["visual"] == "超界画面"

    # All segments dropped -> fall back to full window with the window's description.
    fb_rows = segment_actions._extract_window_rows(
        {
            "picture": "整窗备用画面",
            "segments": [{"startMs": 2000, "endMs": 2200, "visual": "太短"}],
        },
        win,
        "固定",
    )
    assert len(fb_rows) == 1
    assert fb_rows[0]["startMs"] == 2000 and fb_rows[0]["endMs"] == 5000
    assert fb_rows[0]["visual"] == "整窗备用画面"


def test_extract_window_rows_and_detail_segments_optional_fields(caplog):
    import logging

    win = {"no": 1, "startMs": 2000, "endMs": 5000}

    # Valid fields; best stays False and independent of bestMs
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        valid_rows = segment_actions._extract_window_rows(
            {
                "segments": [
                    {
                        "startMs": 2000,
                        "endMs": 4500,
                        "line": "海边转身",
                        "shot": "中景",
                        "bestMs": 3200,
                        "people": True,
                        "best": False,
                    }
                ]
            },
            win,
            "固定",
        )
    assert len(valid_rows) == 1
    assert valid_rows[0]["shot"] == "中景"
    assert valid_rows[0]["bestMs"] == 3200
    assert valid_rows[0]["people"] is True
    assert valid_rows[0]["best"] is False
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    # Legacy segment without the three fields keeps the exact legacy key set
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        legacy_rows = segment_actions._extract_window_rows(
            {"segments": [{"startMs": 2000, "endMs": 4500, "line": "旧版段"}]},
            win,
            "固定",
        )
    assert len(legacy_rows) == 1
    assert set(legacy_rows[0].keys()) == {
        "startMs", "endMs", "visual", "speech", "stable", "best", "frame", "reason", "owner", "by", "updatedAt",
    }
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    # Invalid values (wrong shot word, bestMs outside clamped bounds, string bestMs, wrong people type)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        bad_rows = segment_actions._extract_window_rows(
            {
                "segments": [
                    {"startMs": 1000, "endMs": 4000, "line": "裁后越界", "shot": "特写", "bestMs": 1500, "people": "yes"},
                    {"startMs": 2000, "endMs": 5000, "line": "字符串毫秒", "bestMs": "3000", "people": 1},
                ]
            },
            win,
            "固定",
        )
    assert len(bad_rows) == 2
    for row in bad_rows:
        assert "shot" not in row
        assert "bestMs" not in row
        assert "people" not in row
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 5
    assert any("field=shot" in m and "type=str" in m and "startMs=2000" in m and "endMs=4000" in m for m in warnings)
    assert any("field=bestMs" in m and "type=int" in m and "startMs=2000" in m and "endMs=4000" in m for m in warnings)
    assert any("field=bestMs" in m and "type=str" in m and "startMs=2000" in m and "endMs=5000" in m for m in warnings)
    assert any("field=people" in m and "type=str" in m for m in warnings)
    assert any("field=people" in m and "type=int" in m for m in warnings)
    for m in warnings:
        assert "value=" not in m
        for leaked in ("特写", "1500", "3000", "yes"):
            assert leaked not in m

    # _detail_segments includes shot, bestMs, people with "", None, None defaults
    details = text_search._detail_segments(
        {
            "segments": [
                {"startMs": 0, "endMs": 2000, "visual": "新段", "shot": "近景", "bestMs": 1200, "people": False},
                {"startMs": 2000, "endMs": 4000, "visual": "老段"},
                {"startMs": 4000, "endMs": 6000, "visual": "坏段", "shot": "大全景", "bestMs": "5000", "people": 1},
            ]
        },
        "横屏",
    )
    assert (details[0]["shot"], details[0]["bestMs"], details[0]["people"]) == ("近景", 1200, False)
    assert (details[1]["shot"], details[1]["bestMs"], details[1]["people"]) == ("", None, None)
    assert (details[2]["shot"], details[2]["bestMs"], details[2]["people"]) == ("", None, None)


def test_look_preserves_shot_best_ms_people_on_human_segment(env_root):
    clip = _ffmpeg_clip(env_root.media_root / "2026" / "h1.mp4", color="blue", duration_s=1.5)
    _seed_index(
        env_root.index_path,
        [
            _make_asset_entry(
                asset_id="h1",
                rel_path="2026/h1.mp4",
                sha256=file_sha256(clip),
                size=clip.stat().st_size,
                title="人改保留三字段",
                media_type="video",
            )
        ],
    )

    def analyze_first(inputs, execution_id):
        win = inputs[0]["sheetWindows"][0]
        return {
            "h1": {
                "segments": [
                    {
                        "startMs": win["startMs"],
                        "endMs": win["endMs"],
                        "line": "初看画面",
                        "shot": "中景",
                        "bestMs": win["startMs"] + 500,
                        "people": True,
                    }
                ]
            }
        }

    app = SimpleNamespace(
        store=SimpleNamespace(state_dir=env_root.state_dir),
        asset_index_path=env_root.index_path,
        media_root=env_root.media_root,
        footage_vision=SimpleNamespace(analyze=analyze_first, via="Codex", price=lambda n: 0),
    )
    segment_actions.look_segments(app, [{"assetId": "h1", "version": 1}], key="h1-look-1")
    loaded = ali.load_index(env_root.index_path)
    first_seg = ali.get_asset(loaded, "h1")["versions"][-1]["segments"][0]
    assert first_seg["shot"] == "中景"
    assert first_seg["bestMs"] == first_seg["startMs"] + 500
    assert first_seg["people"] is True

    # Human edits the text; shot, bestMs, people must stay
    fix_res = segment_actions.fix_segment(
        app,
        "h1",
        1,
        first_seg["startMs"],
        first_seg["endMs"],
        visual="人改后的描述",
    )
    assert fix_res["segment"]["by"] == "human"
    assert fix_res["segment"]["shot"] == "中景"
    assert fix_res["segment"]["bestMs"] == first_seg["startMs"] + 500
    assert fix_res["segment"]["people"] is True

    # Re-looking forcibly with different fields must preserve human segment and its three fields
    def analyze_second(inputs, execution_id):
        win = inputs[0]["sheetWindows"][0]
        return {
            "h1": {
                "segments": [
                    {
                        "startMs": win["startMs"],
                        "endMs": win["endMs"],
                        "line": "重看试图覆盖",
                        "shot": "远景",
                        "bestMs": win["startMs"],
                        "people": False,
                    }
                ]
            }
        }

    app.footage_vision = SimpleNamespace(analyze=analyze_second, via="Codex", price=lambda n: 0)
    segment_actions.look_segments(app, [{"assetId": "h1", "version": 1}], key="h1-look-2", force=True)
    loaded_after = ali.load_index(env_root.index_path)
    after_seg = ali.get_asset(loaded_after, "h1")["versions"][-1]["segments"][0]
    assert after_seg["by"] == "human"
    assert after_seg["visual"] == "人改后的描述"
    assert after_seg["shot"] == "中景"
    assert after_seg["bestMs"] == first_seg["startMs"] + 500
    assert after_seg["people"] is True


def test_refine_accepts_single_json_code_fence(env_root):
    _seed_index(
        env_root.index_path,
        [
            _make_asset_entry(
                asset_id="f1",
                rel_path="2026/f1.mp4",
                sha256="f" * 64,
                size=100,
                title="围栏测试",
                media_type="video",
                segments=[{"startMs": 0, "endMs": 3000, "visual": "安静水面映着晚霞余光"}],
            )
        ],
    )
    fenced = '```json\n{"picks":[{"编号":"f1","从":0,"到":3,"理由":"适合结尾","引用":"安静水面映着晚霞"}],"缺什么":[]}\n```'
    app = SimpleNamespace(
        store=SimpleNamespace(state_dir=env_root.state_dir),
        asset_index_path=env_root.index_path,
        media_root=env_root.media_root,
        footage_text_model=lambda p, s, t: fenced,
    )
    res = segment_actions.refine_segments(app, "收尾用", [{"assetId": "f1", "version": 1}])
    assert res["by"] == "ai"
    assert len(res["segments"]) == 1
    assert res["segments"][0]["assetId"] == "f1"


def test_handle_does_not_mask_programming_errors_as_index_unreadable(env_root, monkeypatch):
    def boom(*args, **kwargs):
        raise ValueError("internal bug")

    monkeypatch.setattr(segment_actions, "fix_segment", boom)
    ctx = SimpleNamespace(app=SimpleNamespace(), headers={})
    with pytest.raises(ValueError, match="internal bug"):
        segment_actions._handle(
            ctx,
            "assets.fix",
            {"assetId": "x", "version": 1, "startMs": 0, "endMs": 1000, "visual": "测试"},
        )


def test_write_segments_100_assets_writes_index_once(env_root, monkeypatch):
    entries = []
    shots = []
    for i in range(100):
        aid = f"bulk{i:03d}"
        sha = f"{i:064x}"
        entries.append(
            _make_asset_entry(
                asset_id=aid,
                rel_path=f"2026/{aid}.mp4",
                sha256=sha,
                size=100 + i,
                title=f"批量视频{i}",
                media_type="video",
            )
        )
        shots.append({
            "id": f"S{i:010d}",
            "assetId": aid,
            "sha256": sha,
            "kind": "video",
            "start_sec": 0.0,
            "end_sec": 2.0,
            "metrics": {"shake_high_frequency": 0.002},
            "model_decision": "精选",
            "visual": f"第{i}个镜头画面",
            "speech": "",
        })
    _seed_index(env_root.index_path, entries)

    target_ali = shot_segments.asset_library_index
    write_count = 0
    orig_write = target_ali._write

    def spy_write(path, data, **kwargs):
        nonlocal write_count
        write_count += 1
        return orig_write(path, data, **kwargs)

    monkeypatch.setattr(target_ali, "_write", spy_write)
    res = shot_segments.write_segments(
        env_root.index_path,
        {"config": {"shake_threshold": 0.008}, "shots": shots},
        project_id="proj-bulk-100",
    )
    assert res["written"] == 100 and res["skipped"] == []
    assert write_count == 1, f"expected 1 index write, got {write_count}"

    loaded = ali.load_index(env_root.index_path)
    for i in range(100):
        segs = ali.get_asset(loaded, f"bulk{i:03d}")["versions"][-1]["segments"]
        assert len(segs) == 1 and segs[0]["visual"] == f"第{i}个镜头画面"


def test_look_and_refine_survive_unrelated_asset_change(env_root):
    v1 = _ffmpeg_clip(env_root.media_root / "2026" / "keep1.mp4", color="cyan", duration_s=1.5)
    other = _ffmpeg_clip(env_root.media_root / "2026" / "other1.mp4", color="red", duration_s=1.5)
    _seed_index(
        env_root.index_path,
        [
            _make_asset_entry(
                asset_id="k1",
                rel_path="2026/keep1.mp4",
                sha256=file_sha256(v1),
                size=v1.stat().st_size,
                title="要看的视频",
                media_type="video",
                segments=[{"startMs": 0, "endMs": 1500, "visual": "湖面泛着青色微光"}],
            ),
            _make_asset_entry(
                asset_id="other1",
                rel_path="2026/other1.mp4",
                sha256=file_sha256(other),
                size=other.stat().st_size,
                title="别的视频",
                media_type="video",
                segments=[{"startMs": 0, "endMs": 1500, "visual": "红色背景"}],
            ),
        ],
    )
    look_calls: list[str] = []
    refine_calls: list[str] = []

    def analyze(inputs, execution_id):
        aid = inputs[0]["assetId"]
        look_calls.append(aid)
        win = inputs[0]["sheetWindows"][0]
        return {aid: {"segments": [{"startMs": win["startMs"], "endMs": win["endMs"], "visual": "青色安静湖面"}]}}

    def text_model(prompt, scope, query):
        refine_calls.append(query)
        return json.dumps({
            "picks": [{"编号": "k1", "从": 0, "到": 1.5, "理由": "安静", "引用": "湖面泛着青色微光"}],
            "缺什么": [],
        }, ensure_ascii=False)

    with _live_studio(env_root.state_dir) as (server, app, port, csrf, web, _):
        app.asset_index_path = env_root.index_path
        app.media_root = env_root.media_root
        app.footage_vision = SimpleNamespace(analyze=analyze, via="Codex", price=lambda n: 0)
        app.footage_text_model = text_model
        app.footage_text_model.via = "Codex"

        # Quote look on k1, then mutate other1 via real index write (bumps global revision).
        st_l, pend_l = _post(port, web, "assets.look", {"items": [{"assetId": "k1", "version": 1}], "key": "unrel-look"})
        assert st_l == 428, (st_l, pend_l)
        idx_before_l = ali.load_index(env_root.index_path)
        other_asset = ali.get_asset(idx_before_l, "other1")
        idx_after_l, changed_l = ali.upsert_asset(idx_before_l, {**other_asset, "notes": "无关改动-1"})
        assert changed_l is True and idx_after_l["revision"] > idx_before_l["revision"]
        ali.save_index(env_root.index_path, idx_after_l)

        st_dl, dec_l = _post(port, web, "asks.decide", {"askId": pend_l["askId"], "decision": "approve"})
        assert st_dl == 200, (st_dl, dec_l)
        job_l = _wait_job_terminal(port, dec_l["data"]["receipt"]["jobId"], web)
        assert job_l["state"] == "done", job_l
        assert look_calls == ["k1"]

        # Quote refine on k1, then mutate other1 via real index write (bumps global revision).
        st_r, pend_r = _post(
            port, web, "assets.refine",
            {"query": "安静收尾", "assetVersions": [{"assetId": "k1", "version": 1}], "key": "unrel-refine"},
        )
        assert st_r == 428, (st_r, pend_r)
        idx_before_r = ali.load_index(env_root.index_path)
        other_asset2 = ali.get_asset(idx_before_r, "other1")
        idx_after_r, changed_r = ali.upsert_asset(idx_before_r, {**other_asset2, "notes": "无关改动-2"})
        assert changed_r is True and idx_after_r["revision"] > idx_before_r["revision"]
        ali.save_index(env_root.index_path, idx_after_r)

        st_dr, dec_r = _post(port, web, "asks.decide", {"askId": pend_r["askId"], "decision": "approve"})
        assert st_dr == 200, (st_dr, dec_r)
        job_r = _wait_job_terminal(port, dec_r["data"]["receipt"]["jobId"], web)
        assert job_r["state"] == "done", job_r
        assert refine_calls == ["安静收尾"]


def test_look_and_refine_survive_real_backfill_metadata(env_root, monkeypatch):
    from intake import archive_batch

    orig_boot = archive_batch.footage_boot
    monkeypatch.setattr(archive_batch, "footage_boot", lambda _app: None)
    monkeypatch.setattr(archive_batch, "_BACKFILL_FLUSH_SECONDS", 0.0)
    monkeypatch.setattr(archive_batch, "_BACKFILL_INTERVAL_SECONDS", 0.0)

    v1 = _ffmpeg_clip(env_root.media_root / "2026" / "bf1.mp4", color="blue", duration_s=1.5)
    _seed_index(
        env_root.index_path,
        [
            _make_asset_entry(
                asset_id="bf1",
                rel_path="2026/bf1.mp4",
                sha256=file_sha256(v1),
                size=v1.stat().st_size,
                title="待补齐视频",
                media_type="video",
                segments=[{"startMs": 0, "endMs": 1500, "visual": "蓝色测试湖景"}],
            ),
        ],
    )
    # Confirm bf1 starts without durationMs / orientation.
    seed_asset = ali.get_asset(ali.load_index(env_root.index_path), "bf1")
    assert seed_asset.get("durationMs") is None and seed_asset.get("orientation") is None

    look_calls: list[str] = []
    refine_calls: list[str] = []

    def analyze(inputs, execution_id):
        aid = inputs[0]["assetId"]
        look_calls.append(aid)
        win = inputs[0]["sheetWindows"][0]
        return {aid: {"segments": [{"startMs": win["startMs"], "endMs": win["endMs"], "visual": "蓝色安静湖景"}]}}

    def text_model(prompt, scope, query):
        refine_calls.append(query)
        return json.dumps({
            "picks": [{"编号": "bf1", "从": 0, "到": 1.5, "理由": "合适", "引用": "蓝色测试湖景"}],
            "缺什么": [],
        }, ensure_ascii=False)

    with _live_studio(env_root.state_dir) as (server, app, port, csrf, web, _):
        app.asset_index_path = env_root.index_path
        app.media_root = env_root.media_root
        app.footage_vision = SimpleNamespace(analyze=analyze, via="Codex", price=lambda n: 0)
        app.footage_text_model = text_model
        app.footage_text_model.via = "Codex"

        # Quote BEFORE backfill runs.
        st_l, pend_l = _post(port, web, "assets.look", {"items": [{"assetId": "bf1", "version": 1}], "key": "bf-look"})
        st_r, pend_r = _post(
            port, web, "assets.refine",
            {"query": "蓝色湖景", "assetVersions": [{"assetId": "bf1", "version": 1}], "key": "bf-refine"},
        )
        assert st_l == 428 and st_r == 428
        rev_before = ali.load_index(env_root.index_path)["revision"]

        # Start real background backfill and wait until bf1's durationMs/orientation are written.
        orig_boot(app)
        deadline = time.monotonic() + 10.0
        backfilled = False
        while time.monotonic() < deadline:
            cur = ali.load_index(env_root.index_path)
            bf_asset = ali.get_asset(cur, "bf1")
            if cur["revision"] > rev_before and bf_asset.get("durationMs") is not None and bf_asset.get("orientation"):
                backfilled = True
                break
            time.sleep(0.05)
        assert backfilled is True, "background backfill did not update bf1 metadata in time"

        # Both approvals MUST still succeed despite backfill bumping index revision & adding metadata.
        # Approve refine first because look will legitimately replace bf1's segment visual text.
        st_dr, dec_r = _post(port, web, "asks.decide", {"askId": pend_r["askId"], "decision": "approve"})
        assert st_dr == 200, (st_dr, dec_r)
        job_r = _wait_job_terminal(port, dec_r["data"]["receipt"]["jobId"], web)
        assert job_r["state"] == "done", job_r
        assert refine_calls == ["蓝色湖景"]

        st_dl, dec_l = _post(port, web, "asks.decide", {"askId": pend_l["askId"], "decision": "approve"})
        assert st_dl == 200, (st_dl, dec_l)
        job_l = _wait_job_terminal(port, dec_l["data"]["receipt"]["jobId"], web)
        assert job_l["state"] == "done", job_l
        assert look_calls == ["bf1"]


def test_look_and_refine_reject_target_changes(env_root, monkeypatch):
    from media_ops import rename_media_file

    v1 = _ffmpeg_clip(env_root.media_root / "2026" / "tg1.mp4", color="green", duration_s=2.0)
    sha1 = file_sha256(v1)
    two_windows = [
        {"no": 1, "startMs": 0, "endMs": 1000},
        {"no": 2, "startMs": 1000, "endMs": 2000},
    ]
    monkeypatch.setattr(rename_media_file, "_sheet_windows", lambda row: list(two_windows))

    _seed_index(
        env_root.index_path,
        [
            _make_asset_entry(
                asset_id="tg1",
                rel_path="2026/tg1.mp4",
                sha256=sha1,
                size=v1.stat().st_size,
                title="目标视频",
                media_type="video",
                segments=[{"startMs": 0, "endMs": 1000, "visual": "原始绿色镜头"}],
            ),
        ],
    )
    look_calls: list[str] = []
    refine_calls: list[str] = []

    def analyze(inputs, execution_id):
        look_calls.append(inputs[0]["assetId"])
        return {}

    def text_model(prompt, scope, query):
        refine_calls.append(query)
        return json.dumps({"picks": [], "缺什么": []}, ensure_ascii=False)

    def _swap_version_sha(aid: str, new_sha: str) -> None:
        idx = ali.load_index(env_root.index_path)
        rows = []
        for asset in idx["assets"]:
            if asset["asset_id"] == aid:
                updated = dict(asset)
                versions = [dict(v) for v in updated["versions"]]
                versions[0]["sha256"] = new_sha
                updated["versions"] = versions
                updated["sha256"] = new_sha
                updated["source_sha256"] = new_sha
                rows.append(updated)
            else:
                rows.append(asset)
        rebuilt = ali._build_index(idx, idx["revision"] + 1, rows)
        ali.save_index(env_root.index_path, rebuilt)

    with _live_studio(env_root.state_dir) as (server, app, port, csrf, web, _):
        app.asset_index_path = env_root.index_path
        app.media_root = env_root.media_root
        app.footage_vision = SimpleNamespace(analyze=analyze, via="Codex", price=lambda n: 0)
        app.footage_text_model = text_model
        app.footage_text_model.via = "Codex"

        # A: look pending windows increase (window 1 progress cleared -> calls 1 -> 2)
        segment_actions._save_window_progress(
            app, "tg1", 1, sha1, 0, 1000,
            [{"startMs": 0, "endMs": 1000, "visual": "已看第一窗"}],
        )
        st_w, pend_w = _post(port, web, "assets.look", {"items": [{"assetId": "tg1", "version": 1}], "key": "rej-win"})
        assert st_w == 428 and pend_w["ask"]["calls"] == 1
        prog_path = segment_actions._progress_path(app)
        write_json_atomic(prog_path, {"schema_version": 1, "completed": {}, "windows": {}})
        st_dw, dec_w = _post(port, web, "asks.decide", {"askId": pend_w["askId"], "decision": "approve"})
        assert st_dw == 409 and dec_w["error"]["code"] == "ask_changed", (st_dw, dec_w)
        assert look_calls == []

        # B: refine text changes
        st_rt, pend_rt = _post(
            port, web, "assets.refine",
            {"query": "找绿色镜头", "assetVersions": [{"assetId": "tg1", "version": 1}], "key": "rej-ref-text"},
        )
        assert st_rt == 428
        shot_segments.replace_segments(
            env_root.index_path, "tg1", 1,
            [{"startMs": 0, "endMs": 1000, "visual": "改过的镜头描述", "by": "human"}],
            owner="human",
        )
        st_drt, dec_rt = _post(port, web, "asks.decide", {"askId": pend_rt["askId"], "decision": "approve"})
        assert st_drt == 409 and dec_rt["error"]["code"] == "ask_changed", (st_drt, dec_rt)
        assert refine_calls == []

        # C: look & refine target content (sha256) changes
        st_lc, pend_lc = _post(port, web, "assets.look", {"items": [{"assetId": "tg1", "version": 1}], "key": "rej-look-sha"})
        st_rc, pend_rc = _post(
            port, web, "assets.refine",
            {"query": "找修改后的", "assetVersions": [{"assetId": "tg1", "version": 1}], "key": "rej-ref-sha"},
        )
        assert st_lc == 428 and st_rc == 428
        _swap_version_sha("tg1", "e" * 64)
        st_dlc, dec_lc = _post(port, web, "asks.decide", {"askId": pend_lc["askId"], "decision": "approve"})
        st_drc, dec_rc = _post(port, web, "asks.decide", {"askId": pend_rc["askId"], "decision": "approve"})
        assert st_dlc == 409 and dec_lc["error"]["code"] == "ask_changed", (st_dlc, dec_lc)
        assert st_drc == 409 and dec_rc["error"]["code"] == "ask_changed", (st_drc, dec_rc)
        assert look_calls == []
        assert refine_calls == []
        # Verify refine quote changes when query changes.
        q1 = segment_actions._quote_refine(app, {"query": "A", "assetVersions": [{"assetId": "tg1", "version": 1}]})
        q2 = segment_actions._quote_refine(app, {"query": "B", "assetVersions": [{"assetId": "tg1", "version": 1}]})
        assert q1 is not None and q2 is not None
        assert q1["digest"] != q2["digest"]
        assert q1["revision"] != q2["revision"]


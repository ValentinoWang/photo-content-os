"""Tests for trending topic snapshots, local text matching, API routes, and inbox hints."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from atomic_write import write_text_atomic  # noqa: E402
from intake import asset_library_index, inbox_desk, text_search, topic_matches  # noqa: E402
from studio.desk import cli  # noqa: E402
from studio.desk.sessions import agent_token  # noqa: E402
from studio.server import serve  # noqa: E402


def _make_fake_mediapilot(root: Path, mode: str = "ok") -> Path:
    """Write a fake mediapilot package onto a directory intended for PYTHONPATH."""
    pkg = root / "mediapilot"
    pkg.mkdir(parents=True, exist_ok=True)
    write_text_atomic(pkg / "__init__.py", "")
    cli_code = f'''
import json, sys, time

MODE = {mode!r}
args = sys.argv[1:]
platform = ""
if "--input" in args:
    payload = json.loads(args[args.index("--input") + 1])
    platform = payload.get("platform", "")

if MODE == "timeout":
    time.sleep(5)
    sys.exit(0)
if MODE == "handler_missing":
    print(json.dumps({{
        "ok": False,
        "error": {{"code": "handler_missing", "message": "handler missing"}},
        "data": None,
        "next": [],
        "waiting": [],
        "cost": 0,
    }}))
    sys.exit(1)
if MODE == "exit_two":
    sys.stderr.write("unknown command radar\\n")
    sys.exit(2)
if MODE == "bad_json":
    print("{{not valid json")
    sys.exit(0)

labels = {{
    "douyin": "抖音",
    "weibo": "微博",
    "bilibili": "B 站",
    "zhihu": "知乎",
    "baidu": "百度",
    "toutiao": "头条",
}}
envelope = {{
    "ok": True,
    "data": {{
        "board": {{
            "platform": platform,
            "fetchedAt": "2026-12-25T10:00:00Z",
            "stale": False,
            "items": [
                {{
                    "itemId": f"{{platform}}-1",
                    "rank": 1,
                    "title": f"{{labels.get(platform, platform)}}热榜第一：海边日落",
                    "heat": 987654,
                    "url": f"https://example.invalid/{{platform}}/1",
                }},
                {{
                    "itemId": f"{{platform}}-2",
                    "rank": 2,
                    "title": f"{{labels.get(platform, platform)}}热榜第二：城市夜跑",
                    "heat": 543210,
                }},
            ],
        }}
    }},
    "next": [],
    "waiting": [],
    "cost": 0,
}}
print(json.dumps(envelope, ensure_ascii=False))
'''
    write_text_atomic(pkg / "cli.py", cli_code)
    return root


def _seed_asset(
    index: dict,
    *,
    name: str,
    title: str,
    facts: str = "",
    tags: list[str] | None = None,
    segments: list[dict] | None = None,
    place: str = "厦门",
    public_status: str = "能公开",
) -> tuple[dict, str]:
    rel = f"素材归档/2026/20261225_{place}/{name}.mp4"
    asset_id = asset_library_index.stable_asset_id("fixture-project", rel)
    asset = {
        "asset_id": asset_id,
        "title": title,
        "category": "video",
        "card_path": f"Reusable_风景/{name}.asset.md",
        "source_project": "fixture-project",
        "source_relative_path": rel,
        "source_sha256": hashlib.sha256(rel.encode("utf-8")).hexdigest(),
        "source_size": 1024,
        "public_status": public_status,
        "tags": asset_library_index.normalize_values(tags or []),
        "uses": [],
        "cuts": [],
        "icloud_copy": None,
        "notes": "",
    }
    index, _ = asset_library_index.upsert_asset(index, asset)
    # Attach version-level text fields directly so text_search reads them without any model.
    for row in index["assets"]:
        if (row.get("assetId") or row.get("asset_id")) == asset_id:
            row["place"] = place
            row["facts"] = facts
            row["segments"] = list(segments or [])
            if "versions" in row and row["versions"]:
                ver = row["versions"][-1]
                ver["facts"] = facts
                ver["segments"] = list(segments or [])
                ver["tags"] = [{"category": "拍的什么", "value": t, "source": "human"} for t in (tags or [])]
            break
    return index, asset_id


class AssetTopicsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state_dir = self.root / "state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.root / "index" / "index.json"
        self.app = SimpleNamespace(
            store=SimpleNamespace(state_dir=self.state_dir),
            asset_index_path=self.index_path,
        )
        index = asset_library_index.empty_index()
        index, self.sunset_id = _seed_asset(
            index,
            name="sunset_01",
            title="海边日落",
            facts="海边日落慢镜头",
            tags=["日落", "海边"],
            segments=[{"startMs": 1000, "endMs": 5000, "visual": "海边日落 金色海面 慢镜头", "stable": True}],
        )
        index, self.run_id = _seed_asset(
            index,
            name="night_run_01",
            title="城市夜跑",
            facts="霓虹街头夜跑背影",
            tags=["夜跑", "城市"],
            segments=[{"startMs": 0, "endMs": 4000, "visual": "城市夜跑 霓虹灯 街头", "stable": True}],
        )
        asset_library_index.save_index(self.index_path, index)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _run_with_pythonpath(self, fake_dir: Path, fn):
        old = os.environ.get("PYTHONPATH")
        env_val = str(fake_dir) if not old else f"{fake_dir}{os.pathsep}{old}"
        with patch.dict(os.environ, {"PYTHONPATH": env_val}, clear=False):
            return fn()

    def test_reads_all_six_boards_from_fake_mediapilot_envelope(self) -> None:
        fake_dir = _make_fake_mediapilot(self.root / "fake_ok", mode="ok")
        for platform, expected_label in topic_matches.BOARDS.items():
            board = self._run_with_pythonpath(fake_dir, lambda p=platform: topic_matches.read_board(p))
            self.assertEqual(board["platform"], platform)
            self.assertEqual(board["label"], expected_label)
            self.assertFalse(board["stale"])
            self.assertEqual(len(board["items"]), 2)
            first = board["items"][0]
            self.assertEqual(first["rank"], 1)
            self.assertIn(expected_label, first["title"])
            self.assertEqual(first["heat"], 987654)

    def test_radar_failures_map_codes_and_manual_topic_still_matches(self) -> None:
        # 1) command missing (FileNotFoundError)
        with self.assertRaises(topic_matches.TopicError) as ctx:
            topic_matches.read_board("douyin", command=["nonexistent-mediapilot-bin-xyz"])
        self.assertEqual((ctx.exception.status, ctx.exception.code), (503, "radar_missing"))

        # 2) timeout
        fake_timeout = _make_fake_mediapilot(self.root / "fake_timeout", mode="timeout")
        with self.assertRaises(topic_matches.TopicError) as ctx:
            self._run_with_pythonpath(
                fake_timeout,
                lambda: topic_matches.read_board("weibo", timeout=0.2),
            )
        self.assertEqual((ctx.exception.status, ctx.exception.code), (503, "radar_offline"))

        # 3) handler_missing envelope
        fake_missing = _make_fake_mediapilot(self.root / "fake_missing", mode="handler_missing")
        with self.assertRaises(topic_matches.TopicError) as ctx:
            self._run_with_pythonpath(fake_missing, lambda: topic_matches.read_board("bilibili"))
        self.assertEqual((ctx.exception.status, ctx.exception.code), (503, "radar_missing"))

        # 4) exit code 2
        fake_exit2 = _make_fake_mediapilot(self.root / "fake_exit2", mode="exit_two")
        with self.assertRaises(topic_matches.TopicError) as ctx:
            self._run_with_pythonpath(fake_exit2, lambda: topic_matches.read_board("zhihu"))
        self.assertEqual((ctx.exception.status, ctx.exception.code), (503, "radar_missing"))

        # 5) bad JSON
        fake_bad = _make_fake_mediapilot(self.root / "fake_bad", mode="bad_json")
        with self.assertRaises(topic_matches.TopicError) as ctx:
            self._run_with_pythonpath(fake_bad, lambda: topic_matches.read_board("baidu"))
        self.assertEqual((ctx.exception.status, ctx.exception.code), (503, "radar_offline"))

        # Manual topic still saves and matches even when radar is unavailable.
        topic = topic_matches.save_topic(
            self.app,
            title="手写海边主题",
            wanted=["海边日落"],
            days=7,
            source=None,
        )
        matched = topic_matches.match_topic(self.app, topic)
        self.assertEqual(len(matched["segments"]), 1)
        self.assertEqual(matched["segments"][0]["assetId"], self.sunset_id)
        self.assertEqual(matched["lacking"], [])

    def test_saved_board_snapshot_is_immutable_when_board_changes(self) -> None:
        board_v1_dir = _make_fake_mediapilot(self.root / "fake_v1", mode="ok")
        board_v1 = self._run_with_pythonpath(board_v1_dir, lambda: topic_matches.read_board("douyin"))
        first_item = board_v1["items"][0]
        source_snapshot = {
            "platform": board_v1["platform"],
            "label": board_v1["label"],
            "rank": first_item["rank"],
            "title": first_item["title"],
            "heat": first_item["heat"],
            "url": first_item.get("url"),
            "fetchedAt": board_v1["fetchedAt"],
        }
        topic = topic_matches.save_topic(
            self.app,
            title="跟着拍日落",
            wanted=["海边日落"],
            days=7,
            source=source_snapshot,
        )
        # Mutate the caller dict and replace the board response on disk.
        source_snapshot["rank"] = 99
        source_snapshot["title"] = "完全不同的新标题"
        source_snapshot["fetchedAt"] = "2027-01-01T00:00:00Z"

        saved_path = self.state_dir / "topics" / f"{topic['topicId']}.json"
        reloaded = json.loads(saved_path.read_text(encoding="utf-8"))
        self.assertEqual(reloaded["source"]["rank"], 1)
        self.assertEqual(reloaded["source"]["title"], "抖音热榜第一：海边日落")
        self.assertEqual(reloaded["source"]["fetchedAt"], "2026-12-25T10:00:00Z")

    def test_match_three_lines_finds_two_marks_lacking_and_zero_model_calls(self) -> None:
        topic = topic_matches.save_topic(
            self.app,
            title="日落到夜跑",
            wanted=["海边日落", "城市夜跑", "雪山极光"],
            days=7,
            source=None,
        )
        with patch("llm.call_text", side_effect=AssertionError("must not call model"), create=True):
            matched = topic_matches.match_topic(self.app, topic)
        matched_ids = {s["assetId"] for s in matched["segments"]}
        self.assertEqual(matched_ids, {self.sunset_id, self.run_id})
        self.assertEqual(matched["lacking"], ["雪山极光"])

        # Mark lacking line into reshoot and verify persistence across reload.
        fake_ctx = SimpleNamespace(app=self.app)
        status, body = topic_matches._handle_topic(
            fake_ctx,
            "topics.mark",
            {"topicId": topic["topicId"], "line": "雪山极光", "on": True},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        status_show, show_body = topic_matches._handle_topic(
            fake_ctx,
            "topics.show",
            {"topicId": topic["topicId"]},
        )
        self.assertEqual(status_show, 200)
        self.assertEqual(show_body["data"]["reshoot"], ["雪山极光"])

        # Record a take and confirm topic_refs surfaces it.
        status_take, take_body = topic_matches._handle_topic(
            fake_ctx,
            "topics.mark",
            {
                "topicId": topic["topicId"],
                "take": {
                    "assetId": self.sunset_id,
                    "startMs": 1000,
                    "endMs": 5000,
                    "projectId": "proj-demo",
                    "receiptId": "rcpt-1",
                },
            },
        )
        self.assertEqual(status_take, 200)
        self.assertTrue(take_body["ok"])
        refs = topic_matches.topic_refs(self.app, "proj-demo")
        self.assertEqual(refs, [{
            "topicId": topic["topicId"],
            "title": "日落到夜跑",
            "assetId": self.sunset_id,
            "startMs": 1000,
            "endMs": 5000,
        }])

    def test_match_topic_deduplicates_segments_and_prefers_strict_match_beyond_50(self) -> None:
        # Build a fresh 61-asset index in one initial save (avoids revision delta != 1 CAS error).
        big_index_path = self.root / "index-61" / "index.json"
        big_app = SimpleNamespace(
            store=SimpleNamespace(state_dir=self.state_dir),
            asset_index_path=big_index_path,
        )
        index = asset_library_index.empty_index()
        # First 60 assets only match loosely via a split keyword ("海边"), never the full phrase.
        for i in range(60):
            index, _ = _seed_asset(
                index,
                name=f"loose_{i:02d}",
                title=f"海边杂景 {i}",
                facts="海边风很大",
                tags=["海边"],
                segments=[{"startMs": 0, "endMs": 2000, "visual": "海边 礁石 波浪"}],
            )
        # Asset #61 matches the full phrase "海边日落慢镜" strictly.
        index, strict_id = _seed_asset(
            index,
            name="strict_61",
            title="第61个真日落",
            facts="海边日落慢镜 金色海面",
            tags=["日落", "海边"],
            segments=[{"startMs": 1000, "endMs": 5000, "visual": "海边日落慢镜 金色海面"}],
        )
        asset_library_index.save_index(big_index_path, index)

        # Ensure the old 50-item cap on find_segments without whole=True is preserved.
        over_50 = [{"assetId": f"a{i}", "version": 1} for i in range(51)]
        with self.assertRaises(text_search.InvalidFilter):
            text_search.find_segments(index, "海边", assetVersions=over_50)
        with self.assertRaises(text_search.InvalidFilter):
            text_search.find_segments(index, "海边", assetVersions=[{"assetId": strict_id, "version": 1}], whole=True)

        topic = topic_matches.save_topic(
            big_app,
            title="第61个优先命中",
            wanted=["海边日落慢镜", "金色海面", "不存在的极光冰川"],
            days=3,
        )
        matched = topic_matches.match_topic(big_app, topic)
        self.assertTrue(matched["segments"])
        # The strict match at asset #61 must be first, not crowded out by the 60 loose matches.
        self.assertEqual(matched["segments"][0]["assetId"], strict_id)
        # Same segment matched by both line 1 and line 2 must appear only once.
        keys = [(s["assetId"], s["version"], s["startMs"], s["endMs"]) for s in matched["segments"]]
        self.assertEqual(len(keys), len(set(keys)))
        # Line with zero matches across the entire library goes into lacking.
        self.assertEqual(matched["lacking"], ["不存在的极光冰川"])

        # Card and show expose frame from first matched segment, or null when nothing matches.
        ctx = SimpleNamespace(app=big_app)
        s_list, listed = topic_matches._handle_topic(ctx, "topics.list", {})
        self.assertEqual(s_list, 200)
        card = listed["data"]["active"][0]
        self.assertEqual(card["frame"], matched["segments"][0]["frame"])
        s_show, shown = topic_matches._handle_topic(ctx, "topics.show", {"topicId": topic["topicId"]})
        self.assertEqual(s_show, 200)
        self.assertEqual(shown["data"]["frame"], matched["segments"][0]["frame"])

        empty_topic = topic_matches.save_topic(
            big_app,
            title="一个都没有",
            wanted=["完全不存在的镜头内容"],
            days=3,
        )
        _, empty_shown = topic_matches._handle_topic(ctx, "topics.show", {"topicId": empty_topic["topicId"]})
        self.assertIsNone(empty_shown["data"]["frame"])

    def test_topics_add_is_idempotent_concurrently_and_rejects_conflicting_payload(self) -> None:
        results: list[tuple[str, object]] = []
        lock = threading.Lock()
        barrier = threading.Barrier(2)

        def worker() -> None:
            barrier.wait()
            try:
                rec = topic_matches.save_topic(
                    self.app,
                    title="并发创建主题",
                    wanted=["海边日落"],
                    days=7,
                    key="same-add-key-1",
                )
                with lock:
                    results.append(("ok", rec["topicId"]))
            except Exception as exc:  # pragma: no cover - surfaced by assertions below
                with lock:
                    results.append(("err", exc))

        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

        self.assertEqual(len(results), 2)
        self.assertTrue(all(kind == "ok" for kind, _ in results), results)
        self.assertEqual(results[0][1], results[1][1])
        files = [p for p in (self.state_dir / "topics").glob("*.json") if not p.name.startswith(".")]
        self.assertEqual(len(files), 1)

        # Same key with different content must fail with 409.
        with self.assertRaises(topic_matches.TopicError) as ctx:
            topic_matches.save_topic(
                self.app,
                title="改了标题的同 key",
                wanted=["海边日落"],
                days=7,
                key="same-add-key-1",
            )
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "key_conflict")
        files_after = [p for p in (self.state_dir / "topics").glob("*.json") if not p.name.startswith(".")]
        self.assertEqual(len(files_after), 1)

    def test_topics_list_1000_assets_6_topics_5_lines_under_2_seconds(self) -> None:
        perf_state = self.root / "perf-state"
        perf_index_path = self.root / "perf-index" / "index.json"
        perf_app = SimpleNamespace(
            store=SimpleNamespace(state_dir=perf_state),
            asset_index_path=perf_index_path,
        )
        rows = []
        for i in range(1000):
            tag = ("日落", "夜跑", "咖啡", "山路", "海浪")[i % 5]
            rel = f"素材归档/2026/20261225_厦门/perf_{i:04d}.mp4"
            aid = asset_library_index.stable_asset_id("fixture-project", rel)
            raw = {
                "asset_id": aid,
                "title": f"素材 {i} {tag}",
                "category": "video",
                "card_path": f"Reusable_风景/perf_{i:04d}.asset.md",
                "source_project": "fixture-project",
                "source_relative_path": rel,
                "source_sha256": hashlib.sha256(rel.encode("utf-8")).hexdigest(),
                "source_size": 1024,
                "public_status": "能公开",
                "tags": asset_library_index.normalize_values([tag]),
                "uses": [],
                "cuts": [],
                "icloud_copy": None,
                "notes": "",
            }
            canon = asset_library_index._canonical_asset(raw, None)
            segs = [{"startMs": 0, "endMs": 3000, "visual": f"{tag} 画面 稳定 {i}"}]
            facts = f"{tag} 实拍片段 {i}"
            canon["place"] = "厦门"
            canon["facts"] = facts
            canon["segments"] = segs
            ver = canon["versions"][-1]
            ver["facts"] = facts
            ver["segments"] = segs
            ver["tags"] = [{"category": "拍的什么", "value": tag, "source": "human"}]
            rows.append(canon)
        index = asset_library_index._build_index(asset_library_index.empty_index(), 1, rows)
        asset_library_index.save_index(perf_index_path, index)

        # 6 topics x 5 wanted lines (some shared across topics, some lacking).
        for idx in range(6):
            topic_matches.save_topic(
                perf_app,
                title=f"性能主题 {idx}",
                wanted=[
                    "日落 画面",
                    "夜跑 稳定",
                    "咖啡",
                    "山路",
                    f"不存在主题词{idx}",
                ],
                days=7,
            )

        ctx = SimpleNamespace(app=perf_app)
        t0 = time.perf_counter()
        status, listed = topic_matches._handle_topic(ctx, "topics.list", {})
        elapsed = time.perf_counter() - t0
        print(f"TOPICS_LIST_1000_MS={elapsed * 1000.0:.2f}")
        self.assertEqual(status, 200)
        self.assertEqual(len(listed["data"]["active"]), 6)
        self.assertLess(elapsed, 2.0, f"topics.list took {elapsed:.3f}s (>2.0s)")

    def test_expire_extend_and_remove_leaves_assets_and_tags_intact(self) -> None:
        past = datetime.now(timezone.utc) - timedelta(days=4)
        topic = topic_matches.save_topic(
            self.app,
            title="三天过期测试",
            wanted=["海边日落"],
            days=3,
            now=past,
        )
        ctx = SimpleNamespace(app=self.app)
        status, listed = topic_matches._handle_topic(ctx, "topics.list", {})
        self.assertEqual(status, 200)
        self.assertEqual(listed["data"]["active"], [])
        self.assertEqual([t["topicId"] for t in listed["data"]["expired"]], [topic["topicId"]])

        status_ext, extended = topic_matches._handle_topic(
            ctx,
            "topics.extend",
            {"topicId": topic["topicId"], "days": 7},
        )
        self.assertEqual(status_ext, 200)
        self.assertGreaterEqual(extended["data"]["daysLeft"], 6)
        _, listed_after = topic_matches._handle_topic(ctx, "topics.list", {})
        self.assertEqual([t["topicId"] for t in listed_after["data"]["active"]], [topic["topicId"]])
        self.assertEqual(listed_after["data"]["expired"], [])

        before_index = json.loads(self.index_path.read_text(encoding="utf-8"))
        status_rm, removed = topic_matches._handle_topic(ctx, "topics.remove", {"topicId": topic["topicId"]})
        self.assertEqual(status_rm, 200)
        self.assertEqual(removed["data"], {"removed": True})
        after_index = json.loads(self.index_path.read_text(encoding="utf-8"))
        self.assertEqual(before_index, after_index)
        self.assertFalse((self.state_dir / "topics" / f"{topic['topicId']}.json").exists())

    def test_topic_hint_finds_sunset_match_and_returns_none_when_no_match(self) -> None:
        sunset_topic = topic_matches.save_topic(
            self.app,
            title="本周日落专辑",
            wanted=["海边日落", "晚霞"],
            days=7,
        )
        topic_matches.save_topic(
            self.app,
            title="做饭教程",
            wanted=["煎牛排", "切洋葱"],
            days=7,
        )
        topic_matches.footage_boot(self.app)
        sunset_albums = [{
            "id": "a1",
            "place": "厦门海边",
            "scenes": [{
                "name": "黄昏",
                "items": [
                    {"what": "海边日落慢镜头", "tags": ["日落"]},
                    {"what": "海面晚霞", "tags": ["晚霞"]},
                ],
            }],
        }]
        hint = inbox_desk._build_topic_hint(self.app, sunset_albums)
        self.assertEqual(hint, {"title": "本周日落专辑", "topicId": sunset_topic["topicId"], "count": 2})

        unrelated_albums = [{
            "id": "a2",
            "place": "地铁站",
            "scenes": [{"name": "通勤", "items": [{"what": "早高峰进站刷卡", "tags": ["通勤"]}]}],
        }]
        self.assertIsNone(inbox_desk._build_topic_hint(self.app, unrelated_albums))

    def test_corrupt_topic_file_reports_unreadable_instead_of_empty(self) -> None:
        bad_path = self.state_dir / "topics" / "deadbeef01020304.json"
        bad_path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(bad_path, "{corrupt json")
        ctx = SimpleNamespace(app=self.app)
        status, body = topic_matches._handle_topic(ctx, "topics.list", {})
        self.assertEqual(status, 503)
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"]["code"], "topics_unreadable")

    def test_http_routes_register_and_agent_remove_requires_approval(self) -> None:
        server = serve(
            state_dir=self.state_dir,
            host="127.0.0.1",
            port=0,
            asset_index_path=self.index_path,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            port = server.server_address[1]
            csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
            token = agent_token(self.state_dir, "test-agent")

            def post(op: str, value: dict) -> tuple[int, dict]:
                req = urllib.request.Request(
                    f"{base}/api/desk/run/{op}",
                    data=json.dumps(value).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "X-Content-OS-CSRF": csrf,
                        "X-Desk-Agent": "test-agent",
                        "Authorization": f"Bearer {token}",
                    },
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    return exc.code, json.loads(exc.read().decode("utf-8"))

            status_add, added = post("topics.add", {
                "title": "接口测试主题",
                "wanted": ["海边日落"],
                "days": 7,
                "key": "topic-add-1",
            })
            self.assertEqual(status_add, 200, (status_add, added))
            topic_id = added["data"]["topicId"]
            self.assertIsNotNone(added["data"]["frame"])

            # Retry with same key returns same topicId and only one file on disk.
            status_retry, retried = post("topics.add", {
                "title": "接口测试主题",
                "wanted": ["海边日落"],
                "days": 7,
                "key": "topic-add-1",
            })
            self.assertEqual(status_retry, 200, (status_retry, retried))
            self.assertEqual(retried["data"]["topicId"], topic_id)
            self.assertEqual(len([p for p in (self.state_dir / "topics").glob("*.json") if not p.name.startswith(".")]), 1)

            # Same key with different body returns 409.
            status_conflict, conflict = post("topics.add", {
                "title": "不同的主题名",
                "wanted": ["海边日落"],
                "days": 7,
                "key": "topic-add-1",
            })
            self.assertEqual(status_conflict, 409, (status_conflict, conflict))

            status_list, listed = post("topics.list", {})
            self.assertEqual(status_list, 200, (status_list, listed))
            self.assertEqual([t["topicId"] for t in listed["data"]["active"]], [topic_id])
            self.assertEqual(listed["data"]["active"][0]["frame"], added["data"]["frame"])

            status_rm, rm_body = post("topics.remove", {"topicId": topic_id, "key": "topic-rm-1"})
            self.assertEqual(status_rm, 428, (status_rm, rm_body))
            self.assertFalse(rm_body["ok"])
            self.assertTrue((self.state_dir / "topics" / f"{topic_id}.json").exists())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_topic_label_formats_board_rank_with_spaces(self) -> None:
        self.assertEqual(
            topic_matches._topic_label({"source": {"platform": "douyin", "label": "抖音", "rank": 1}}),
            "抖音热榜第 1 名",
        )
        self.assertEqual(
            topic_matches._topic_label({"source": {"platform": "bilibili", "label": "B 站", "rank": 2}}),
            "B 站热榜第 2 名",
        )
        self.assertEqual(
            topic_matches._topic_label({"source": {"platform": "douyin", "label": "抖音热榜", "rank": 3}}),
            "抖音热榜第 3 名",
        )
        self.assertEqual(
            topic_matches._topic_label({"source": {"platform": "weibo", "rank": 5}}),
            "微博热榜第 5 名",
        )
        self.assertEqual(topic_matches._topic_label({"source": None}), "手写")


if __name__ == "__main__":
    unittest.main()

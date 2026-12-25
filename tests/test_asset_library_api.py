"""Focused HTTP contracts for the read-only reusable asset library API."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from intake import asset_library_index  # noqa: E402
from intake.text_search import InvalidFilter, find_assets, find_segments  # noqa: E402
from studio.desk import cli  # noqa: E402
from studio.desk.registry import Registry  # noqa: E402
from studio.routes import footage  # noqa: E402
from studio.server import serve  # noqa: E402


class AssetLibraryApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.index_path = self.root / "outside-state" / "index.json"
        self.write_index()
        self.server = serve(
            state_dir=self.root / "state",
            host="127.0.0.1",
            port=0,
            asset_index_path=self.index_path,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, path: str) -> tuple[int, dict]:
        request = urllib.request.Request(self.base + path, headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def write_index(self) -> None:
        assets = [
            self.asset("0123456789ab", "Reusable_人物", ["人物", "开场"], ["开场"]),
            self.asset("abcdef012345", "Reusable_校园", ["校园", "转场"], ["转场"]),
        ]
        index = asset_library_index.empty_index()
        for asset in assets:
            index, changed = asset_library_index.upsert_asset(index, asset)
            self.assertTrue(changed)
        asset_library_index.save_index(self.index_path, index)

    @staticmethod
    def asset(asset_id: str, category: str, tags: list[str], uses: list[str]) -> dict:
        source_relative_path = f"media/{asset_id}.mp4"
        source_project = "fixture-project"
        return {
            "asset_id": asset_library_index.stable_asset_id(source_project, source_relative_path),
            "title": f"素材 {asset_id}",
            "category": category,
            "card_path": f"{category}/{asset_id}.asset.md",
            "source_project": source_project,
            "source_relative_path": source_relative_path,
            "source_sha256": "a" * 64,
            "source_size": 42,
            "public_status": "待确认",
            "tags": asset_library_index.normalize_values(tags),
            "uses": asset_library_index.normalize_values(uses),
            "cuts": ["00:00-00:03"],
            "icloud_copy": None,
            "notes": "fixture",
        }

    def test_lists_filtered_assets_and_never_exposes_index_path(self) -> None:
        status, payload = self.request("/api/assets?category=Reusable_%E4%BA%BA%E7%89%A9&tags=%E4%BA%BA%E7%89%A9&tags=%E5%BC%80%E5%9C%BA")

        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["query"], {"category": "Reusable_人物", "tags": ["人物", "开场"]})
        self.assertEqual(len(payload["assets"]), 1)
        self.assertEqual(payload["assets"][0]["category"], "Reusable_人物")
        self.assertNotIn(str(self.root), json.dumps(payload, ensure_ascii=False))
        self.assertNotIn(str(self.index_path), json.dumps(payload, ensure_ascii=False))

    def test_unavailable_index_does_not_disclose_its_absolute_location(self) -> None:
        self.index_path.write_text("{", encoding="utf-8")

        status, payload = self.request("/api/assets")

        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], "asset_library_unavailable")
        self.assertNotIn(str(self.root), json.dumps(payload, ensure_ascii=False))
        self.assertNotIn(str(self.index_path), json.dumps(payload, ensure_ascii=False))

    def test_statistics_and_asset_detail_are_read_only_public_index_projections(self) -> None:
        status, statistics = self.request("/api/assets/statistics")
        self.assertEqual(status, 200)
        self.assertEqual(statistics["statistics"]["asset_count"], 2)
        self.assertEqual(statistics["statistics"]["categories"], [
            {"name": "Reusable_人物", "asset_count": 1},
            {"name": "Reusable_校园", "asset_count": 1},
        ])

        asset_id = asset_library_index.stable_asset_id("fixture-project", "media/0123456789ab.mp4")
        status, detail = self.request(f"/api/assets/{asset_id}")
        self.assertEqual(status, 200)
        self.assertEqual(detail["asset"]["asset_id"], asset_id)
        self.assertNotIn(str(self.root), json.dumps(detail, ensure_ascii=False))

        status, missing = self.request("/api/assets/000000000000")
        self.assertEqual(status, 404)
        self.assertEqual(missing["error"]["code"], "asset_not_found")

    def test_default_index_path_is_state_scoped_and_missing_index_is_empty(self) -> None:
        server = serve(state_dir=self.root / "missing-state", host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with urllib.request.urlopen(base + "/api/assets/statistics") as response:
                payload = json.loads(response.read().decode("utf-8"))
            self.assertEqual(payload["statistics"]["asset_count"], 0)
            self.assertFalse((self.root / "missing-state" / "asset-library" / "index.json").exists())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


def _asset(number, **fields):
    return {"assetId": f"{number:012x}", "title": f"灯影 {number}",
            "versions": [{"version": 1, **fields}]}


def _index(*assets):
    return {"revision": 9, "schema_version": "asset_library_index_v2", "assets": list(assets)}


def _refs(index):
    return [{"assetId": a["assetId"], "version": a["versions"][-1]["version"]} for a in index["assets"]]


def _night():
    return _asset(99, facts="夜景里的水面倒影", tags=[{"category": "画面", "value": "街道", "source": "manual"}],
                  note="等车时拍的", place="码头", capturedAt="2026-05-06T18:04:00",
                  orientation="portrait", durationMs=12000, projectId="p", projectName="沿河散步",
                  speech=[{"startMs": 2000, "endMs": 3000, "text": "骑了30公里"}],
                  segments=[{"startMs": 1200, "endMs": 4300, "visual": "灯串亮起",
                             "speech": "骑了30公里", "stable": True, "use": "收尾", "decision": "保留"}])


class TextLibraryTests(unittest.TestCase):
    def test_twenty_questions_across_more_than_one_page(self):
        questions = {
            99: ["夜景", "晚上 竖屏", "水面", "街灯", "等车", "码头", "12秒", "三十公里"],
            98: ["黄昏", "夕阳", "5 月 山路", "合影", "横屏", "2025年"],
            97: ["清早", "水边", "背影", "过渡", "倒影 清晨", "30公里"],
        }
        joined = {
            "海边日落": 98, "湖边的日落": 97, "山路合影": 98,
            "沿河散步的夜景": 99, "码头和街灯": 99, "在湖边看背影": 97,
        }
        index = _index(*(_asset(i, facts="雪景") for i in range(68)), _night(),
                       _asset(98, facts="日落时合照", place="山路", orientation="landscape",
                              tags=["海边"], capturedAt="2025-05-08T17:00:00"),
                       _asset(97, facts="清晨的湖边有倒影", annotations=[{"text": "后背入镜，适合转场，晚霞"}],
                              speech=[{"startMs": 0, "endMs": 500, "text": "三十公里"}]))
        with patch("subprocess.run", side_effect=AssertionError("不得解码或启动模型")), \
                patch("urllib.request.urlopen", side_effect=AssertionError("不得联网")):
            misses = [q for n, prompts in questions.items() for q in prompts
                      if not any(h["assetId"] == f"{n:012x}" for h in find_assets(index, q)["hits"])]
            joined_misses = [q for q, n in joined.items()
                             if not any(h["assetId"] == f"{n:012x}" for h in find_assets(index, q)["hits"])]
        self.assertLessEqual(len(misses), 2, misses)
        self.assertLessEqual(len(joined_misses), 1, joined_misses)
        self.assertEqual(find_assets(index, "湖边的日落")["reason"], "按「湖边」「日落」找到")
        self.assertEqual(find_assets(index, "沿河散步的夜景")["reason"], "按「沿河散步」「夜景」找到")
        self.assertFalse(find_assets(index, "山路夜景")["hits"])
        spoken = find_assets(index, "三十公里", filters={"orientation": "竖屏"})["hits"]
        self.assertEqual(spoken[0]["speech"]["startMs"], 2000)
        self.assertFalse(find_assets(index, "雪景 码头")["hits"])
        self.assertTrue(find_assets(index, "鲸鱼")["suggestions"])
        first = find_assets(index, limit=500)
        second = find_assets(index, cursor=first["cursor"])
        self.assertEqual(len(first["hits"]), 50)
        self.assertEqual(len({h["assetId"] for h in first["hits"] + second["hits"]}), 71)

    def test_preference_lineage_and_exact_version_scope(self):
        source = _night()
        edited = _asset(100, originalAssetId=source["assetId"], tier="特别好", facts="雨滴")
        index = _index(_asset(7, tier="可能有用"), _asset(5, usage={"favorites": [{}], "added": [{}], "used": []}),
                       source, edited, _asset(4, tier="建议删"))
        hits = find_assets(index)["hits"]
        self.assertEqual([h["title"] for h in hits], ["灯影 100", "灯影 5", "灯影 7"])
        self.assertEqual(hits[0]["original"]["assetId"], source["assetId"])
        aliases = _index(_asset(1, tier="keep"), _asset(2, tier="best"), _asset(3, tier="delete"))
        self.assertEqual([h["best"] for h in find_assets(aliases)["hits"]], [False, False, False])
        source["versions"].append({"version": 2, "facts": "修好的倒影", "projectId": "p",
                                   "segments": [{"startMs": 50, "endMs": 60, "visual": "新倒影"}]})
        index = _index(source, _asset(8, facts="倒影"))
        old = [{"assetId": source["assetId"], "version": 1}]
        picked = find_segments(index, "稳定 收尾 保留", assetVersions=old)["segments"]
        self.assertEqual([(p["version"], p["startMs"], p["endMs"]) for p in picked], [(1, 1200, 4300)])
        self.assertIn("收尾", picked[0]["reason"])
        self.assertFalse(find_segments(index, "新倒影", assetVersions=old)["segments"])
        self.assertFalse(find_segments(index, "倒影", assetVersions=[])["segments"])
        self.assertEqual(find_segments(index, "新倒影", projectId="p")["segments"][0]["version"], 2)

    def test_whole_phrase_before_longest_words_in_both_searches(self):
        exact = _asset(1, facts="海边日落", projectId="a")
        sunset = _asset(2, facts="晚霞照着船", place="海边", tags=["海", "小帆船"], projectId="b",
                        segments=[{"startMs": 10, "endMs": 50, "visual": "晚霞照着船"},
                                  {"startMs": 50, "endMs": 90, "visual": "清晨出发"}])
        index = _index(exact, sunset, _asset(3, facts="夕阳", projectId="b"))
        for search, key, scope in ((find_assets, "hits", {}),
                                   (find_segments, "segments", {"assetVersions": _refs(index)})):
            with self.subTest(search=key):
                direct = search(index, "海边日落", **scope)
                self.assertEqual([h["assetId"] for h in direct[key]], [exact["assetId"]])
                self.assertNotIn("按「", direct["reason"])
                split = search(index, "海边日落", projectId="b", **scope)
                self.assertEqual([h["assetId"] for h in split[key]], [sunset["assetId"]])
                self.assertEqual(split["reason"], "按「海边」「日落」找到")
                self.assertEqual(search(index, "小帆船的日落", **scope)["reason"], "按「小帆船」「日落」找到")
                self.assertFalse(search(index, "海边夜景", **scope)[key])
                self.assertFalse(search(index, "鲸鱼", **scope)[key])
                if key == "segments":
                    self.assertIn(split["reason"], split[key][0]["reason"])
                    self.assertEqual(split[key][0]["引用"], "晚霞照着船")

    def test_unseen_rank_quotes_no_invented_seconds_and_refresh(self):
        fresh = _asset(8, facts="安静的湖面倒影")
        scene = fresh["versions"][0]
        index = _index(_night(), fresh, *(_asset(i, facts="倒影") for i in range(7)))
        picks = find_segments(index, "安静 倒影", assetVersions=[{"assetId": fresh["assetId"], "version": 1},
                              {"assetId": _night()["assetId"], "version": 1}])["segments"]
        self.assertEqual(picks[0]["引用"], scene["facts"])
        self.assertEqual((picks[0]["从"], picks[0]["到"], picks[0]["需补看"]), (None, None, True))
        self.assertEqual(len(find_segments(index, "倒影", assetVersions=_refs(index))["segments"]), 5)
        self.assertEqual(len(find_segments(index, "倒影", limit=6, assetVersions=_refs(index))["segments"]), 6)
        self.assertEqual(len(find_segments(index, "倒影", limit=10, assetVersions=_refs(index))["segments"]), 8)
        many = _index(*(_asset(i, facts="倒影") for i in range(15)))
        self.assertEqual(len(find_segments(many, "倒影", limit=20, assetVersions=_refs(many))["segments"]), 12)
        with self.assertRaises(InvalidFilter):
            find_segments(index, "倒影", assetVersions=_refs(index), picks=[dict(picks[0], 从=1, 到=4)])
        scene["segments"] = [{"startMs": 321, "endMs": 987, "visual": scene["facts"]}]
        result = find_segments(index, "安静 倒影", assetVersions=_refs(index))["segments"][0]
        self.assertEqual((result["从"], result["到"], result["需补看"]), (0.321, 0.987, False))

    def test_chapters_and_siblings_do_not_turn_into_precise_shots(self):
        parts = [_asset(i, originalAssetId="parent", part={"no": i, "startMs": 60000*(i-1),
                        "endMs": 60000*i}, facts=f"第{i}处风景") for i in range(1, 4)]
        index = _index(*parts, _asset(9, chapters=[{"startMs": 60000, "endMs": 180000, "text": "穿过山谷"}]))
        middle = find_assets(index, "第2处")["hits"][0]
        self.assertEqual([a["partNo"] for a in middle["adjacent"]], [1, 3])
        self.assertEqual(middle["sourceAssetId"], "parent")
        hit = find_assets(index, "山谷")["hits"][0]
        self.assertEqual(hit["chapter"]["endMs"], 180000)
        self.assertTrue(find_segments(index, "山谷", assetVersions=_refs(index))["segments"][0]["需补看"])

    def test_catalog_cli_and_failures(self):
        registry = Registry()
        footage.register(registry)
        ctx = SimpleNamespace(app=SimpleNamespace(asset_index_path=Path("synthetic.json")))
        specs = {o["op"]: o for o in registry.catalog()["operations"]}
        modules = {"inbox-tiers", "inbox-long", "library-said", "library-where", "settings-speech"}
        with tempfile.TemporaryDirectory() as temp, patch.object(footage, "STATIC_ROOT", Path(temp)):
            pages = Path(temp) / "pages"
            pages.mkdir()
            self.assertEqual(footage._slots(), [])
            for name in modules:
                (pages / f"{name}.js").touch()
            self.assertEqual({slot["module"] for slot in footage._slots()}, modules)
        args, _ = cli._parse(cli.command_spec(specs["assets.list"]),
                             ["--find", "夜景", "--unused", "--starred", "--project", "p"])
        night = _night()
        night["versions"][0]["starred"] = True
        with patch.object(asset_library_index, "load_index", return_value=_index(night, _asset(0))):
            status, body = registry.dispatch(ctx, "assets.list", args)
            self.assertEqual(status, 200)
            hit, = body["data"]["hits"]
            show, _ = cli._parse(cli.command_spec(specs["assets.show"]), [hit["assetId"]])
            detail = registry.dispatch(ctx, "assets.show", show)[1]["data"]
            self.assertEqual(detail["asset"]["version"], 1)
            self.assertEqual(detail["segments"][0]["endMs"], 4300)
            status, body = registry.dispatch(ctx, "assets.segments", {"assetVersions": [show | {"version": 1}],
                                                                      "query": "灯串", "includePrompt": True})
            self.assertIn("只看合不合适", body["data"]["prompt"])
            self.assertEqual(body["data"]["segments"][0]["startMs"], 1200)
            for bad in ({"filters": {"unknown": True}}, {"limit": 0}, {"cursor": "-1"}):
                status, body = registry.dispatch(ctx, "assets.list", bad)
                self.assertEqual((status, body["error"]["code"]), (422, "invalid_filter"))
        with tempfile.TemporaryDirectory() as temp:
            ctx.app.asset_index_path = Path(temp) / "index.json"
            thumb = Path(temp) / "thumb.jpg"
            thumb.write_bytes(b"\xff\xd8\xffsample")
            night["versions"][0]["thumbnails"] = ["thumb.jpg"]
            with patch.object(asset_library_index, "load_index", return_value=_index(night)):
                request = {"assetVersions": [dict(show, version=1)]}
                result = registry.dispatch(ctx, "assets.thumbnail", request)[1]["data"]
                self.assertTrue(result["images"][0]["src"].startswith("data:image/jpeg;base64,"))
                night["versions"][0]["thumbnails"] = ["../thumb.jpg"]
                result = registry.dispatch(ctx, "assets.thumbnail", request)[1]["data"]
                self.assertEqual(result["images"][0]["state"], "unreadable")
        with patch.object(asset_library_index, "load_index", side_effect=OSError("/private/bad")):
            status, body = registry.dispatch(ctx, "assets.list", {})
            self.assertEqual((status, body["error"]["code"]), (503, "index_unreadable"))
            self.assertNotIn("/private", str(body))

    def test_facets_card_fields_detail_and_public_status(self):
        source = _asset(10, category="video", source_relative_path="素材归档/2026/20260515_山路/orig.mp4",
                        orientation="竖屏", durationMs=8000, facts="原片")
        edited = _asset(11, category="video", originalAssetId=source["assetId"],
                        source_relative_path="素材归档/2026/20260515_山路/edit.mp4",
                        orientation="portrait", durationMs=6000, public_status="internal",
                        tags=[{"category": "free", "value": "片尾", "source": "manual"},
                              {"category": "free", "value": "山路", "source": "legacy"},
                              {"category": "拍的什么", "value": "老友", "source": "human"}],
                        usage={"favorites": [{}], "added": [{"projectId": "p1", "projectName": "春游"}],
                               "used": [{"projectId": "p2", "projectName": "年终总结"}]},
                        segments=[{"startMs": 3000, "endMs": 5000, "visual": "晚霞", "stable": False, "decision": "特别好"},
                                  {"startMs": 1000, "endMs": 2000, "visual": "出发", "stable": True}],
                        speech=[{"startMs": 4000, "endMs": 4500, "text": "收工", "source": "whisper"},
                                {"startMs": 500, "endMs": 1200, "text": "开拍", "source": "human"}])
        photo = _asset(12, category="photo", source_relative_path="素材归档/2026/20260516_海边/pic.jpg",
                       orientation="横屏", public_status="待确认",
                       tags=[{"category": "free", "value": "山路", "source": "program"}])
        ok_item = _asset(13, category="photo", source_relative_path="素材归档/2026/20260516_海边/ok.jpg",
                         orientation="横屏", public_status="可以", tags=[])
        no_item = _asset(14, category="photo", source_relative_path="素材归档/2026/20260516_海边/no.jpg",
                         orientation="方形", public_status="先别公开", tags=[])
        deleted = _asset(15, category="video", tier="建议删", orientation="竖屏", tags=["删"])
        index = _index(source, edited, photo, ok_item, no_item, deleted)

        full = find_assets(index)
        self.assertNotIn("internal", json.dumps(full, ensure_ascii=False))
        facets = full["facets"]
        # 建议删 and original with repaired version are excluded: 11, 12, 13, 14 = 4
        self.assertEqual(facets["total"], find_assets(index)["total"])
        self.assertEqual(facets["total"], 4)
        self.assertEqual(facets["inWork"], find_assets(index, filters={"inWork": True})["total"])
        self.assertEqual(facets["starred"], find_assets(index, filters={"starred": True})["total"])
        self.assertEqual(facets["unused"], find_assets(index, filters={"unused": True})["total"])
        for tag in facets["tags"]:
            self.assertEqual(tag["count"], find_assets(index, filters={"tags": [tag["value"]]})["total"])
        for orient in facets["orientation"]:
            self.assertEqual(orient["count"], find_assets(index, filters={"orientation": orient["value"]})["total"])
        # Filtering does not alter facets.
        filtered = find_assets(index, filters={"inWork": True})
        self.assertEqual(filtered["facets"], facets)
        self.assertEqual([h["assetId"] for h in filtered["hits"]], [edited["assetId"]])

        by_id = {h["assetId"]: h for h in full["hits"]}
        self.assertEqual(by_id[edited["assetId"]]["kind"], "video")
        self.assertEqual(by_id[edited["assetId"]]["fileName"], "edit.mp4")
        self.assertEqual(by_id[edited["assetId"]]["archiveDir"], "2026/20260515_山路")
        self.assertEqual(by_id[edited["assetId"]]["frame"], f"/api/footage/frame/{'0' * 64}/{edited['assetId']}?v=1&w=640")
        self.assertEqual(by_id[edited["assetId"]]["clipUrl"], f"/api/footage/clip/{'0' * 64}/{edited['assetId']}")
        self.assertEqual(by_id[edited["assetId"]]["useIn"], ["春游", "年终总结"])
        self.assertTrue(by_id[edited["assetId"]]["inWork"])
        self.assertEqual(by_id[edited["assetId"]]["publicStatus"], "还没定")
        self.assertEqual(by_id[photo["assetId"]]["kind"], "photo")
        self.assertIsNone(by_id[photo["assetId"]]["clipUrl"])
        self.assertEqual(by_id[photo["assetId"]]["publicStatus"], "还没定")
        self.assertEqual(by_id[ok_item["assetId"]]["publicStatus"], "可以")
        self.assertEqual(by_id[no_item["assetId"]]["publicStatus"], "先别公开")

        detail = find_assets(index, assetId=edited["assetId"])["hits"][0]
        self.assertEqual([(s["startMs"], s["endMs"], s["steady"], s["best"]) for s in detail["segments"]],
                         [(1000, 2000, True, False), (3000, 5000, False, True)])
        self.assertEqual([(s["startMs"], s["endMs"], s["text"], s["source"]) for s in detail["speechRows"]],
                         [(500, 1200, "开拍", "human"), (4000, 4500, "收工", "whisper")])
        self.assertEqual(detail["tagRows"], [
            {"category": "能用在哪", "value": "片尾", "source": "ai"},
            {"category": "拍的什么", "value": "山路", "source": "ai"},
            {"category": "拍的什么", "value": "老友", "source": "human"},
        ])

    def test_facets_scoped_to_project_and_library_total_preserved(self):
        # p1: a1 (starred, added to p2 -> inWork=True AND unused=True), a2 (plain unused)
        a1 = _asset(21, source_project="p1", orientation="横屏", tags=["山", "开场"],
                    usage={"favorites": [{}], "added": [{"projectId": "p2", "projectName": "城市夜晚"}], "used": []})
        a2 = _asset(22, source_project="p1", orientation="竖屏", tags=["山"],
                    usage={"favorites": [], "added": [], "used": []})
        # p2: a3 (used in p2 -> inWork=True, unused=False). Plus a1 is added to p2.
        a3 = _asset(23, source_project="p2", orientation="横屏", tags=["夜景"],
                    usage={"favorites": [], "added": [], "used": [{"projectId": "p2", "projectName": "城市夜晚"}]})
        # Repaired original should stay excluded from both facets and libraryTotal.
        orig = _asset(24, source_project="p1", tags=["旧"])
        fixed = _asset(25, source_project="p1", tags=["新"], originalAssetId=orig["assetId"])
        index = _index(a1, a2, a3, orig, fixed)

        full = find_assets(index)
        self.assertEqual(full["libraryTotal"], 4)
        self.assertEqual(full["facets"]["total"], 4)
        # By definition: added without used counts as BOTH inWork and unused.
        self.assertEqual(full["facets"]["inWork"], 2)  # a1 (added), a3 (used)
        self.assertEqual(full["facets"]["unused"], 3)  # a1, a2, fixed

        for pid, expected_total, expected_in_work, expected_starred, expected_unused in (
            ("p1", 3, 1, 1, 3),  # a1, a2, fixed
            ("p2", 2, 2, 1, 1),  # a3 + a1 (added to p2)
            ("p-empty", 0, 0, 0, 0),
        ):
            res = find_assets(index, projectId=pid)
            self.assertEqual(res["libraryTotal"], 4, pid)
            facets = res["facets"]
            self.assertEqual(facets["total"], expected_total, pid)
            self.assertEqual(facets["total"], res["total"], pid)
            self.assertEqual(facets["inWork"], expected_in_work, pid)
            self.assertEqual(facets["starred"], expected_starred, pid)
            self.assertEqual(facets["unused"], expected_unused, pid)
            self.assertEqual(facets["inWork"], find_assets(index, projectId=pid, filters={"inWork": True})["total"], pid)
            self.assertEqual(facets["starred"], find_assets(index, projectId=pid, filters={"starred": True})["total"], pid)
            self.assertEqual(facets["unused"], find_assets(index, projectId=pid, filters={"unused": True})["total"], pid)
            for tag in facets["tags"]:
                self.assertEqual(tag["count"], find_assets(index, projectId=pid, filters={"tags": [tag["value"]]})["total"], (pid, tag))
            for orient in facets["orientation"]:
                self.assertEqual(orient["count"], find_assets(index, projectId=pid, filters={"orientation": orient["value"]})["total"], (pid, orient))
            # Non-project filters do not alter the project's facets.
            if expected_total:
                with_filter = find_assets(index, projectId=pid, filters={"inWork": True})
                self.assertEqual(with_filter["facets"], facets, pid)
                self.assertEqual(with_filter["libraryTotal"], 4, pid)

    @unittest.skipUnless(os.environ.get("PLAYWRIGHT_MODULE"), "需要开发机浏览器")
    def test_library_click_and_recovery(self):
        source = _asset(111, facts="原片里的水面")
        edited = _night()
        edited["versions"][0]["originalAssetId"] = source["assetId"]
        index = _index(source, edited, *(_asset(i, facts="日落") for i in range(10)))
        unseen = _night()
        unseen["versions"][0]["segments"] = []
        unseen["versions"][0]["facts"] = "适合安静收尾"
        fixture = {"unseen": find_segments(_index(unseen), "收尾", projectId="p"),
                   "original": find_assets(index, assetId=source["assetId"])["hits"][0],
                   "all": find_assets(index), "match": find_assets(index, "三十公里"),
                   "none": find_assets(index, "鲸鱼"), "empty": find_assets(_index()),
                   "fine": find_segments(index, "收尾", projectId="p")}
        result = subprocess.run(["node", "--input-type=module"], cwd=SYSTEM / "studio/static",
                                input="const fixture = " + json.dumps(fixture) + ";\n" + BROWSER,
                                text=True, capture_output=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])


BROWSER = r"""
const {chromium} = await import(process.env.PLAYWRIGHT_MODULE.replace(/index\.js$/, 'index.mjs'));
import {readFile, mkdir} from 'node:fs/promises';
import {homedir} from 'node:os';
import {join} from 'node:path';
import assert from 'node:assert/strict';
const dir = join(homedir(), '.photo-content-os/evidence/pdesk-solid-f10');
await mkdir(dir, {recursive:true});
const browser = await chromium.launch({executablePath:process.env.VIDEO_RENDER_BROWSER || undefined});
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(4000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', async r => {
    const path = new URL(r.request().url()).pathname;
    if (path === '/') return r.fulfill({contentType:'text/html',body:
      '<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/typography-tokens.css">'+
      '<link rel="stylesheet" href="/styles.css"><main id="desk-page"></main>'});
    if (!['/styles.css','/pages/library.js','/ui/clipview.js','/typography-tokens.css'].includes(path)) return r.abort();
    const file = path === '/typography-tokens.css' ? '../../design/generated/typography-tokens.css' : path.slice(1);
    await r.fulfill({body:await readFile(file),contentType:path.endsWith('js')?'text/javascript':'text/css'});
  });
  for (const width of [1440,1710,390]) {
    await page.setViewportSize({width,height:width===390?844:width===1710?1050:900});
    await page.goto('http://127.0.0.1:8765/');
    await page.evaluate(async fixture => {
      const {mount} = await import('/pages/library.js');
      const root = document.querySelector('main');
      const labels = {loading:'正在找素材',empty:'还没有归档的素材',filtered:'没有符合条件的结果',
        error:'素材没读到，归档的原片没有动。硬盘没插也能搜',denied:'素材库所在的文件夹不让读',
        offline:'制作台停了。填过的都还在，重新打开就接着用。'};
      const stateBlock = (state,options={}) => '<div class="desk-state" data-design-state="'+state+'">'+
        (options.title || labels[state])+(options.lastSuccess?' 这是 '+options.lastSuccess+' 读到的':'')+
        '<button class="btn" data-state-action="'+({filtered:'clear',empty:'continue'}[state] || 'retry')+'">'+
        ({filtered:'清掉条件',empty:'去整理台'}[state] || '再试一次')+'</button></div>';
      const signal = new AbortController().signal;
      const ctx = {root,signal,draft:{},stateBlock,onDispose(){},go(){},catalog:[],
        run:async (op,args) => {
          if (window.mode==='loading') return new Promise(()=>{});
          if (['error','denied','offline'].includes(window.mode)) throw {state:window.mode};
          if (op==='assets.show') {
            if (args.assetId!==fixture.original.assetId || args.version!==fixture.original.version) throw Error();
            return {data:{asset:fixture.original}};
          }
          const data = window.mode==='empty'?fixture.empty:op==='assets.segments'?(window.reviewed?fixture.fine:fixture.unseen):
            args.query==='鲸鱼'?fixture.none:args.query?fixture.match:fixture.all;
          return {data:structuredClone(data)};
        }};
      await mount(ctx);
      ctx.library.requestReview = (refs,done)=>{
        window.reviewed=refs;
        done();
      };
    },fixture);
    const capture = async name => {
      assert(await page.evaluate(() => document.documentElement.scrollWidth<=innerWidth));
      await page.screenshot({path:join(dir,width+'-'+name+'.png'),fullPage:true});
    };
    const search = page.locator('[data-poolfind]');
    const submit = async word => {await search.fill(word); await search.press('Enter');};
    await page.locator('[data-asset]').first().waitFor();
    await capture('wall');
    await submit('三十公里');
    await page.getByRole('button',{name:/灯影 99/}).first().click();
    const side = page.locator('[data-assetside]');
    const orig = side.locator('[data-design-id="library-orig"]');
    await side.getByText(/骑了30公里/).first().waitFor();
    assert.match(await orig.innerText(),/这是已修版，原片也留着，没改名/);
    const where = side.locator('[data-slot="where"]'), said = side.locator('[data-slot="said"]');
    for (const slot of [where,said]) assert.equal(await slot.evaluate(el=>el.offsetHeight),0);
    await capture('original');
    await where.evaluate(el=>el.textContent='电脑 有');
    await said.evaluate(el=>{const box=document.createElement('div');box.className='lsd-root';box.textContent='说的话 从这里放';el.replaceChildren(box);});
    assert.equal((await side.innerText()).match(/说的话/g)?.length,1);
    assert.doesNotMatch(await side.innerText(),/骑了30公里/);
    await said.evaluate(el=>el.replaceChildren());
    await side.getByText(/骑了30公里/).first().waitFor();
    await orig.getByRole('button',{name:'看原片'}).click();
    await side.getByText('原片里的水面').waitFor();
    assert.equal(await orig.count(),0);
    assert.equal(await where.innerText(),'电脑 有');
    await where.evaluate(el=>el.replaceChildren());
    await page.locator('[data-close]').click();
    await page.locator('[data-finefind]').fill('收尾');
    await page.locator('[data-finego]').click();
    assert.equal(await page.evaluate(()=>!!window.reviewed),false);
    await page.locator('[data-review]').click();
    assert.deepEqual(await page.evaluate(()=>window.reviewed),[{assetId:fixture.match.hits[0].assetId,version:1}]);
    await page.locator('[data-pick]').first().click();
    assert.match(await page.locator('[data-assetside]').innerText(),/0:01 到 0:04/);
    await capture('detail');
    await page.keyboard.press('Escape');
    for (const state of ['loading','error','denied','filtered','empty','offline']) {
      await page.evaluate(s=>window.mode=s,state);
      await submit(state==='filtered'?'鲸鱼':state==='empty'?'':'夜景');
      await page.locator('[data-design-state="'+state+'"]').first().waitFor();
      if(state==='error'){
        assert.equal(await search.inputValue(),'夜景');
        assert.equal(await page.locator('[data-asset]').count(),1);
        assert.match(await page.locator('[data-feedback]').innerText(),/读到的/);
      }
      await capture(state);
      if(state==='error'){
        await page.evaluate(()=>window.mode='ready');
        await page.locator('[data-state-action=retry]').click();
        await page.locator('[data-design-state=error]').waitFor({state:'detached'});
      }
    }
  }
  assert.deepEqual(errors,[]);
} finally { await browser.close(); }
"""


if __name__ == "__main__":
    unittest.main()

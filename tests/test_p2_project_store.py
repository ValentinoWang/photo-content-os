from __future__ import annotations

import copy
import json
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

SYSTEM = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SYSTEM))

from studio.project_store import ProjectStore, ProjectStoreError, _text  # noqa: E402


class ProjectStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = self.root / "本地素材"
        self.workspace.mkdir()
        self.store = ProjectStore(self.root / "state")
        self.project = self.store.create_project(title="中文项目", platform="小红书", local_workspace=str(self.workspace))

    def tearDown(self):
        self.temp.cleanup()

    def test_chinese_title_still_produces_safe_id_and_redacted_projection(self):
        self.assertRegex(self.project["id"], r"^[a-z0-9][a-z0-9_-]+$")
        encoded = json.dumps(self.project, ensure_ascii=False)
        self.assertNotIn(str(self.workspace.resolve()), encoded)
        self.assertTrue(self.project["local_workspace"]["connected"])
        self.assertIn("sha256:", self.project["local_workspace"]["path_digest"])

    def test_patch_only_selected_unlocked_blocks(self):
        revision = self.project["revision"]
        updated = self.store.patch_document(
            self.project["id"], "brief", {"brief-goal": "新的目标"},
            selected_block_ids=["brief-goal"], expected_revision=revision,
        )
        brief = updated["documents"]["brief"]
        self.assertEqual(brief["version"], 2)
        self.assertEqual(brief["blocks"][0]["body"], "新的目标")
        self.assertTrue(updated["documents"]["script"]["stale"])
        self.assertTrue(updated["delivery"]["stale"])

        locked = self.store.set_block_lock(updated["id"], "brief", "brief-audience", True, expected_revision=updated["revision"])
        with self.assertRaisesRegex(ProjectStoreError, "block_locked"):
            self.store.patch_document(
                locked["id"], "brief", {"brief-audience": "越权修改"},
                selected_block_ids=["brief-audience"], expected_revision=locked["revision"],
            )

        with self.assertRaisesRegex(ProjectStoreError, "selection_invalid"):
            self.store.patch_document(
                locked["id"], "brief", {"brief-goal": "重复选区"},
                selected_block_ids=["brief-goal", "brief-goal"], expected_revision=locked["revision"],
            )
        with self.assertRaisesRegex(ProjectStoreError, "patch_contract_invalid"):
            self.store.patch_document(
                locked["id"], "brief", {"brief-goal": "允许", "brief-angle": "越界"},
                selected_block_ids=["brief-goal"], expected_revision=locked["revision"],
            )

    def test_diff_rollback_and_optimistic_lock(self):
        updated = self.store.patch_document(
            self.project["id"], "script", {"script-hook": "第一版"},
            selected_block_ids=["script-hook"], expected_revision=self.project["revision"],
        )
        diff = self.store.document_diff(updated["id"], "script", 1, 2)
        self.assertIn("+第一版", diff)
        rolled = self.store.rollback_document(updated["id"], "script", 1, expected_revision=updated["revision"])
        self.assertEqual(rolled["documents"]["script"]["version"], 3)
        self.assertEqual(rolled["documents"]["script"]["history"][-1]["reason"], "rollback_from_v1")
        with self.assertRaisesRegex(ProjectStoreError, "revision_conflict"):
            self.store.update_project(rolled["id"], {"title": "冲突"}, expected_revision=1)
        with self.assertRaisesRegex(ProjectStoreError, "revision_invalid"):
            self.store.update_project(rolled["id"], {"title": "bool 不是 revision"}, expected_revision=True)

    def test_concurrent_project_writes_use_one_cas_winner(self):
        second_store = ProjectStore(self.root / "state")
        barrier = Barrier(2)

        def update(store, title):
            barrier.wait()
            try:
                return "ok", store.update_project(
                    self.project["id"], {"title": title}, expected_revision=self.project["revision"],
                )
            except ProjectStoreError as exc:
                return exc.code, None

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(lambda args: update(*args), ((self.store, "并发 A"), (second_store, "并发 B"))))

        self.assertEqual(sorted(code for code, _ in outcomes), ["ok", "revision_conflict"])
        final = self.store.get_project(self.project["id"])
        self.assertEqual(final["revision"], self.project["revision"] + 1)
        self.assertIn(final["title"], {"并发 A", "并发 B"})
        persisted = json.loads(self.store.path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["revision"], 3)
        self.assertEqual(list(self.store.path.parent.glob("creative-projects.json.*.tmp")), [])

    def test_stale_requires_exact_upstream_version_and_consumer_digest(self):
        brief_changed = self.store.patch_document(
            self.project["id"], "brief", {"brief-goal": "有证据的目标"},
            selected_block_ids=["brief-goal"], expected_revision=self.project["revision"],
        )
        script = brief_changed["documents"]["script"]
        source = script["stale_sources"][0]
        self.assertEqual(source["document"], "brief")
        self.assertEqual(source["document_version"], 2)
        self.assertEqual(
            source["consumer_surface_digest"],
            brief_changed["documents"]["brief"]["history"][-1]["consumer_surface_digest"],
        )

        wrong = {"brief": {"document_version": 2, "consumer_surface_digest": "sha256:" + "0" * 64}}
        with self.assertRaisesRegex(ProjectStoreError, "stale_provenance_mismatch"):
            self.store.patch_document(
                brief_changed["id"], "script", {"script-hook": "错误确认"},
                selected_block_ids=["script-hook"], consumed_upstream=wrong,
                expected_revision=brief_changed["revision"],
            )

        still_stale = self.store.patch_document(
            brief_changed["id"], "script", {"script-hook": "仅编辑，未确认上游"},
            selected_block_ids=["script-hook"], expected_revision=brief_changed["revision"],
        )
        self.assertTrue(still_stale["documents"]["script"]["stale"])
        consumed = {"brief": {"document_version": source["document_version"], "consumer_surface_digest": source["consumer_surface_digest"]}}
        reconciled = self.store.patch_document(
            still_stale["id"], "script", {"script-hook": "已消费 Brief v2"},
            selected_block_ids=["script-hook"], consumed_upstream=consumed,
            expected_revision=still_stale["revision"],
        )
        self.assertFalse(reconciled["documents"]["script"]["stale"])
        self.assertEqual(reconciled["documents"]["script"]["stale_sources"], [])
        self.assertEqual(reconciled["documents"]["script"]["consumed_inputs"]["brief"]["document_version"], 2)
        storyboard_sources = {item["document"] for item in reconciled["documents"]["storyboard"]["stale_sources"]}
        self.assertEqual(storyboard_sources, {"brief", "script"})

    def test_reference_ids_are_rejected_from_editing_candidates(self):
        project = self.store.add_reference(
            self.project["id"], title="公开样本", url="https://example.com/reference", platform="小红书",
            note="只用于研究", expected_revision=self.project["revision"],
        )
        reference = project["references"][0]
        self.assertEqual(reference["asset_role"], "reference")
        self.assertFalse(reference["editing_eligible"])
        with self.assertRaisesRegex(ProjectStoreError, "reference_asset_forbidden"):
            self.store.reject_known_reference_ids(project["id"], ["owned-asset-1", reference["id"]])
        self.assertEqual(self.store.reject_known_reference_ids(project["id"], ["owned-asset-1"]), ["owned-asset-1"])

    def test_brief_and_script_bridge_metadata_is_cas_bound(self):
        brief_bridge = self.project["documents"]["brief"]["authority_bridge"]
        script_bridge = self.project["documents"]["script"]["authority_bridge"]
        self.assertEqual(brief_bridge["target_relative_path"], "02_project_brief.md")
        self.assertEqual(script_bridge["target_relative_path"], "04_script.md")
        self.assertEqual(brief_bridge["export_state"], "pending_export")

        exported = self.store.record_document_bridge_export(
            self.project["id"], "brief",
            source_document_version=brief_bridge["source_document_version"],
            source_consumer_surface_digest=brief_bridge["source_consumer_surface_digest"],
            target_content_digest=brief_bridge["source_consumer_surface_digest"],
            expected_revision=self.project["revision"],
        )
        self.assertEqual(exported["documents"]["brief"]["authority_bridge"]["export_state"], "current")

        changed = self.store.patch_document(
            exported["id"], "brief", {"brief-goal": "新版 Brief"},
            selected_block_ids=["brief-goal"], expected_revision=exported["revision"],
        )
        changed_bridge = changed["documents"]["brief"]["authority_bridge"]
        self.assertEqual(changed_bridge["export_state"], "pending_export")
        self.assertEqual(changed_bridge["exported_source_document_version"], 1)
        with self.assertRaisesRegex(ProjectStoreError, "bridge_source_conflict"):
            self.store.record_document_bridge_export(
                changed["id"], "brief",
                source_document_version=brief_bridge["source_document_version"],
                source_consumer_surface_digest=brief_bridge["source_consumer_surface_digest"],
                target_content_digest=brief_bridge["source_consumer_surface_digest"],
                expected_revision=changed["revision"],
            )

    def test_record_publishing_is_versioned_and_only_accepts_public_metadata(self):
        recorded = self.store.record_publishing(
            self.project["id"],
            {
                "publishedAt": "2026-08-28T09:30:00Z",
                "links": ["https://example.com/post/1"],
                "metrics": {"views": 1200, "likes": 80, "saves": 12},
                "reviewConclusion": "开头直接给结果，完播更稳定。",
                "nextConstraint": "下次前两句先给可验证的结论。",
            },
            expected_revision=self.project["revision"],
        )
        publishing = recorded["publishing"]
        self.assertEqual(publishing["state"], "published")
        self.assertEqual(publishing["metrics"], {"views": 1200, "likes": 80, "saves": 12})
        self.assertEqual(publishing["snapshot_version"], 1)
        self.assertEqual(len(recorded["publishing_history"]), 1)
        self.assertEqual(recorded["audit"][-1]["action"], "publishing_recorded")
        self.assertNotIn("review_conclusion", recorded["audit"][-1]["detail"])
        with self.assertRaisesRegex(ProjectStoreError, "revision_conflict"):
            self.store.record_publishing(
                self.project["id"],
                {"reviewConclusion": "过期写入"},
                expected_revision=self.project["revision"],
            )
        with self.assertRaisesRegex(ProjectStoreError, "publishing_field_invalid"):
            self.store.record_publishing(
                recorded["id"],
                {"metrics": {"views": 1}, "local_workspace": "/private/media"},
                expected_revision=recorded["revision"],
            )
        with self.assertRaisesRegex(ProjectStoreError, "publishing_review_private"):
            self.store.record_publishing(
                recorded["id"],
                {"reviewConclusion": "素材在 /Users/example/private.mp4"},
                expected_revision=recorded["revision"],
            )
        with self.assertRaisesRegex(ProjectStoreError, "publishing_link_invalid"):
            self.store.record_publishing(
                recorded["id"],
                {"links": ["https://"]},
                expected_revision=recorded["revision"],
            )

        first_snapshot = copy.deepcopy(recorded["publishing_history"][0])
        second = self.store.record_publishing(
            recorded["id"],
            {"metrics": {"views": 1400}, "reviewConclusion": "第二次复盘"},
            expected_revision=recorded["revision"],
        )
        self.assertEqual(second["publishing"]["snapshot_version"], 2)
        self.assertEqual(len(second["publishing_history"]), 2)
        self.assertEqual(second["publishing_history"][0], first_snapshot)
        self.assertNotEqual(second["publishing_history"][0]["snapshot_digest"], second["publishing_history"][1]["snapshot_digest"])
        second["publishing_history"][0]["review_conclusion"] = "篡改返回值"
        self.assertEqual(self.store.get_project(second["id"])["publishing_history"][0], first_snapshot)

    def test_review_context_uses_snapshot_account_and_platform(self):
        same = self.store.create_project(title="同账号同平台", platform="小红书", account="账号 A")
        other_platform = self.store.create_project(title="同账号其他平台", platform="抖音", account="账号 A")
        target = self.store.create_project(title="当前项目", platform="小红书", account="账号 A")
        same = self.store.record_publishing(same["id"], {"reviewConclusion": "同平台结论"}, expected_revision=same["revision"])
        self.store.record_publishing(other_platform["id"], {"reviewConclusion": "其他平台结论"}, expected_revision=other_platform["revision"])

        context = self.store.account_review_context(target["id"])
        self.assertEqual([item["review_conclusion"] for item in context], ["同平台结论"])
        self.assertEqual(context[0]["snapshot_id"], same["publishing"]["snapshot_id"])
        self.assertEqual(context[0]["snapshot_digest"], same["publishing"]["snapshot_digest"])

    def test_legacy_store_is_normalized_without_schema_bump(self):
        persisted = json.loads(self.store.path.read_text(encoding="utf-8"))
        project = persisted["projects"][0]
        project.pop("publishing_history")
        project["delivery"].pop("stale_sources")
        project["delivery"].pop("consumed_inputs")
        for document in project["documents"].values():
            document.pop("stale_sources")
            document.pop("consumed_inputs")
            document.pop("authority_bridge", None)
            for history in document["history"]:
                history.pop("consumer_surface_digest")
        self.store.path.write_text(json.dumps(persisted, ensure_ascii=False), encoding="utf-8")

        compatible = ProjectStore(self.root / "state").get_project(self.project["id"])
        self.assertEqual(compatible["publishing_history"], [])
        self.assertEqual(compatible["documents"]["brief"]["stale_sources"], [])
        self.assertIn("consumer_surface_digest", compatible["documents"]["brief"]["history"][0])
        self.assertEqual(compatible["documents"]["brief"]["authority_bridge"]["export_state"], "pending_export")


    def test_text_omits_heading_for_untitled_blocks(self):
        blocks = [
            {"id": "a", "title": "开头钩子", "body": "第一段", "locked": False},
            {"id": "b", "title": "", "body": "第二段", "locked": False},
            {"id": "c", "title": "   ", "body": "第三段", "locked": False},
        ]
        rendered = _text(blocks)
        self.assertEqual(rendered, "## 开头钩子\n\n第一段\n\n第二段\n\n第三段\n")
        self.assertNotIn("## \n", rendered)
        self.assertNotIn("sg_", rendered)

    def test_save_blocks_checks_base_version_and_protects_locks(self):
        script_v1 = self.project["documents"]["script"]
        blocks = [
            {"id": "sg_1", "title": "开头钩子", "body": "第一段", "locked": False},
            {"id": "sg_2", "title": "", "body": "第二段", "locked": False},
            {"id": "sg_3", "title": "", "body": "第三段", "locked": False},
        ]
        saved = self.store.save_blocks(
            self.project["id"], "script", blocks,
            base_version=script_v1["version"], actor="user", reason="split_init",
        )
        doc = saved["documents"]["script"]
        self.assertEqual(doc["version"], 2)
        self.assertEqual([b["id"] for b in doc["blocks"]], ["sg_1", "sg_2", "sg_3"])
        self.assertTrue(saved["documents"]["storyboard"]["stale"])
        self.assertEqual(doc["history"][-1]["reason"], "split_init")

        # Stale base_version rejected
        with self.assertRaisesRegex(ProjectStoreError, "version_conflict"):
            self.store.save_blocks(
                self.project["id"], "script", blocks,
                base_version=1, actor="user", reason="stale",
            )

        # Lock block 2
        locked = self.store.set_block_lock(self.project["id"], "script", "sg_2", True)

        # Modifying locked block fails
        tampered = copy.deepcopy(locked["documents"]["script"]["blocks"])
        tampered[1]["body"] = "篡改内容"
        with self.assertRaisesRegex(ProjectStoreError, "block_locked"):
            self.store.save_blocks(
                self.project["id"], "script", tampered,
                base_version=2, actor="user", reason="tamper",
            )

        # Dropping locked block fails
        dropped = [b for b in locked["documents"]["script"]["blocks"] if b["id"] != "sg_2"]
        with self.assertRaisesRegex(ProjectStoreError, "block_locked"):
            self.store.save_blocks(
                self.project["id"], "script", dropped,
                base_version=2, actor="user", reason="drop",
            )

        # Editing unlocked block keeps locked block intact
        edited = copy.deepcopy(locked["documents"]["script"]["blocks"])
        edited[0]["body"] = "改过第一段"
        after = self.store.save_blocks(
            self.project["id"], "script", edited,
            base_version=2, actor="agent", reason="edit_unlocked",
        )
        self.assertEqual(after["documents"]["script"]["version"], 3)
        self.assertEqual(after["documents"]["script"]["blocks"][1]["body"], "第二段")
        self.assertTrue(after["documents"]["script"]["blocks"][1]["locked"])

    def test_rollback_preserves_current_locks_and_drops_old_locks(self):
        # v1: default 3 blocks (script-hook, script-body, script-ending), all unlocked
        # v2: patch script-hook + script-body
        v2 = self.store.patch_document(
            self.project["id"], "script",
            {"script-hook": "旧版开头", "script-body": "旧版正文"},
            selected_block_ids=["script-hook", "script-body"],
            expected_revision=self.project["revision"],
        )
        # Lock script-hook in v2 snapshot (history records locked=True)
        locked_v2 = self.store.set_block_lock(v2["id"], "script", "script-hook", True)
        # Save v3 with script-hook still locked, plus a new block sg_extra between hook and body
        v3_blocks = [
            {"id": "script-hook", "title": "开头钩子", "body": "旧版开头", "locked": True},
            {"id": "sg_extra", "title": "", "body": "新增锁定段", "locked": False},
            {"id": "script-body", "title": "主体推进", "body": "新版正文", "locked": False},
            {"id": "script-ending", "title": "结尾与行动", "body": "新版结尾", "locked": False},
        ]
        v3 = self.store.save_blocks(
            locked_v2["id"], "script", v3_blocks, base_version=2, actor="user", reason="add_extra",
        )
        # Unlock script-hook, lock script-ending (in v1) and sg_extra (not in v1)
        u = self.store.set_block_lock(v3["id"], "script", "script-hook", False)
        u = self.store.set_block_lock(u["id"], "script", "script-ending", True)
        u = self.store.set_block_lock(u["id"], "script", "sg_extra", True)

        # Rollback to v2 (where script-hook was locked=True, script-ending was empty, sg_extra absent)
        rolled = self.store.rollback_document(u["id"], "script", 2)
        blocks = rolled["documents"]["script"]["blocks"]
        by_id = {b["id"]: b for b in blocks}

        # Old lock on script-hook must NOT come back
        self.assertFalse(by_id["script-hook"]["locked"])
        # Current lock on script-ending keeps both text and lock
        self.assertTrue(by_id["script-ending"]["locked"])
        self.assertEqual(by_id["script-ending"]["body"], "新版结尾")
        # Current lock on sg_extra (absent from v2) stays in place with text and lock
        self.assertTrue(by_id["sg_extra"]["locked"])
        self.assertEqual(by_id["sg_extra"]["body"], "新增锁定段")
        self.assertEqual(blocks[1]["id"], "sg_extra")
        # Unlocked script-body rolled back to v2 text
        self.assertEqual(by_id["script-body"]["body"], "旧版正文")

    def test_export_state_becomes_pending_export_immediately_after_document_edit(self):
        brief_bridge = self.project["documents"]["brief"]["authority_bridge"]
        exported = self.store.record_document_bridge_export(
            self.project["id"], "brief",
            source_document_version=brief_bridge["source_document_version"],
            source_consumer_surface_digest=brief_bridge["source_consumer_surface_digest"],
            target_content_digest=brief_bridge["source_consumer_surface_digest"],
            expected_revision=self.project["revision"],
        )
        self.assertEqual(exported["documents"]["brief"]["authority_bridge"]["export_state"], "current")

        self.store.patch_document(
            exported["id"], "brief", {"brief-goal": "导出后立刻改写"},
            selected_block_ids=["brief-goal"], expected_revision=exported["revision"],
        )
        reloaded = self.store.get_project(self.project["id"])
        bridge = reloaded["documents"]["brief"]["authority_bridge"]
        self.assertEqual(bridge["export_state"], "pending_export")
        self.assertEqual(bridge["source_document_version"], 2)

    def test_mutating_returned_project_or_list_does_not_affect_snapshot_or_file(self):
        before_bytes = self.store.path.read_bytes()
        got = self.store.get_project(self.project["id"])
        got["title"] = "篡改标题"
        got["documents"]["script"]["blocks"][0]["body"] = "篡改脚本"

        listed = self.store.list_projects()
        listed[0]["title"] = "篡改列表标题"
        listed[0]["documents"]["brief"]["blocks"][0]["body"] = "篡改列表正文"

        again = self.store.get_project(self.project["id"])
        listed_again = self.store.list_projects()
        self.assertEqual(again["title"], "中文项目")
        self.assertEqual(again["documents"]["script"]["blocks"][0]["body"], "")
        self.assertEqual(listed_again[0]["title"], "中文项目")
        self.assertEqual(listed_again[0]["documents"]["brief"]["blocks"][0]["body"], "")
        self.assertEqual(self.store.path.read_bytes(), before_bytes)

    def test_get_project_does_not_block_while_another_thread_holds_transaction(self):
        # Warm snapshot before holding transaction.
        self.assertEqual(self.store.get_project(self.project["id"])["title"], "中文项目")
        entered = threading.Event()
        release = threading.Event()

        def hold_tx():
            with self.store._transaction() as data:
                data["projects"][0]["title"] = "事务中未提交标题"
                entered.set()
                release.wait(timeout=5)

        writer = threading.Thread(target=hold_tx, daemon=True)
        writer.start()
        self.assertTrue(entered.wait(timeout=2))

        result: dict[str, object] = {}

        def read_once():
            t0 = time.monotonic()
            result["project"] = self.store.get_project(self.project["id"])
            result["elapsed"] = time.monotonic() - t0

        reader = threading.Thread(target=read_once, daemon=True)
        try:
            reader.start()
            reader.join(timeout=1.0)
            finished_in_time = not reader.is_alive()
        finally:
            release.set()
            writer.join(timeout=5)
            reader.join(timeout=5)

        self.assertTrue(finished_in_time, "get_project blocked while another thread held _transaction")
        self.assertLess(result["elapsed"], 1.0)
        self.assertEqual(result["project"]["title"], "中文项目")

    def test_external_store_instance_write_is_visible_on_next_read(self):
        self.assertEqual(self.store.get_project(self.project["id"])["title"], "中文项目")
        other = ProjectStore(self.root / "state")
        other.update_project(self.project["id"], {"title": "另一实例写入"}, expected_revision=self.project["revision"])

        reloaded = self.store.get_project(self.project["id"])
        self.assertEqual(reloaded["title"], "另一实例写入")
        self.assertEqual(reloaded["revision"], self.project["revision"] + 1)


class WorkspaceManifestTitleTests(unittest.TestCase):
    def test_original_title_is_displayed_independently_of_directory_identifier(self):
        import json
        from studio.project_store import workspace_label
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "2026-tsinghua-graduation"
            workspace.mkdir()
            (workspace / "project-manifest.json").write_text(json.dumps({"title": "2026年清华毕业典礼内容创作"}, ensure_ascii=False))
            self.assertEqual(workspace_label(workspace), "2026年清华毕业典礼内容创作")


if __name__ == "__main__":
    unittest.main()

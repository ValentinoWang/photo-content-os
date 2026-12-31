#!/usr/bin/env python3
"""Ensure v0.2 protocol pages and the seven archive docs stay accurate and linked."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from scripts.atomic_write import write_bytes_atomic
from scripts.intake import archive_batch, archive_replica, asset_library_index
from studio.settings.archive_location_config import (
    ArchiveLocationConfigStore,
    register_location,
)
from studio.settings.second_copy import count_second_copy


LOCAL_ROOT = Path(__file__).resolve().parents[1]
SYSTEM_ROOT = LOCAL_ROOT
OBSIDIAN_ROOT = Path("~/Library/Mobile Documents/iCloud~md~obsidian/Documents/自媒体").expanduser()

LOCAL_DOCUMENTS = [
    SYSTEM_ROOT / "AGENTS.md",
    SYSTEM_ROOT / "docs/media-workflow.md",
    SYSTEM_ROOT / "docs/editing-and-hyperframes.md",
    SYSTEM_ROOT / "docs/usage-guides/editing-handoff-review.md",
    SYSTEM_ROOT / "docs/README.md",
    SYSTEM_ROOT / "scripts/README.md",
]
TERMINOLOGY_MANIFEST = SYSTEM_ROOT / "docs/terminology-manifest.json"
ARCHIVE_MARKDOWN_DOCUMENTS = [
    SYSTEM_ROOT / "docs/project-materials.md",
    SYSTEM_ROOT / "docs/terminology-and-layout.md",
    SYSTEM_ROOT / "docs/platform-and-cloud-boundaries.md",
    SYSTEM_ROOT / "docs/icloud-photos.md",
    SYSTEM_ROOT / "docs/automation-checklist.md",
    SYSTEM_ROOT / "docs/decision-tables/frequent-decisions.md",
]
SEVEN_ARCHIVE_DOCUMENTS = ARCHIVE_MARKDOWN_DOCUMENTS + [TERMINOLOGY_MANIFEST]

ARCHIVE_REL_DIR_PATTERN = re.compile(r"^素材归档/\d{4}/\d{8}_[^/_]+_[^/_]+$")
ARCHIVE_FILENAME_PATTERN = re.compile(r"^\d{8}_[^/_]+_[^/_]+_[^/_]+_\d{2,}\.[A-Za-z0-9]+$")
FORBIDDEN_STATUS_TOKENS = (
    "_待防抖",
    "_待修复",
    "_待截取",
    "_待降噪",
    "_模糊待选",
    "_未修",
)

OBSIDIAN_DOCUMENTS = [
    OBSIDIAN_ROOT / "00_入口与总览/剪辑交接与可编辑时间线.md",
    OBSIDIAN_ROOT / "00_入口与总览/Jianying_Roughcut_Draft_Pipeline.md",
    OBSIDIAN_ROOT / "00_入口与总览/Feishu_Tag_Router_Collaboration.md",
    OBSIDIAN_ROOT / "00_入口与总览/Media_Bot_Content_OS_Bridge_Audit.md",
    OBSIDIAN_ROOT / "06_技术栈与自动化/腾讯云OpenClaw与MAC_OpenClaw本地素材协同流转规范.md",
    OBSIDIAN_ROOT / "06_技术栈与自动化/媒体Bot创作提示词内容/00-主索引.md",
    OBSIDIAN_ROOT / "06_技术栈与自动化/媒体Bot创作提示词内容/00-总览与运行边界.md",
    OBSIDIAN_ROOT / "06_技术栈与自动化/媒体Bot创作提示词内容/01-入口模板与请求解析.md",
    OBSIDIAN_ROOT / "06_技术栈与自动化/媒体Bot创作提示词内容/08-项目修改入口.md",
]
OPERATOR_DOCUMENTS = [
    OBSIDIAN_ROOT / "00_入口与总览/Feishu_Tag_Router_Collaboration.md",
    OBSIDIAN_ROOT / "06_技术栈与自动化/媒体Bot创作提示词内容/08-项目修改入口.md",
]
OPERATOR_FORBIDDEN_TERMS = (
    "/Users/",
    "task_",
    ".yaml",
    "handoff_pack",
    "otio_kdenlive",
    "OTIO",
    "Kdenlive",
    "Traceback",
    "exception",
)
MARKDOWN_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)]+)\)")
WIKILINK = re.compile(r"\[\[([^\]]+)\]\]")


def is_external(target: str) -> bool:
    return target.startswith(("#", "http://", "https://", "mailto:", "data:"))


def resolve_markdown_target(document: Path, raw_target: str) -> Path | None:
    target = raw_target.strip().strip("<>").split(maxsplit=1)[0].split("#", 1)[0]
    if not target or is_external(target):
        return None
    return (document.parent / target).resolve()


def resolve_wikilink_target(document: Path, raw_target: str) -> Path | None:
    target = raw_target.split("|", 1)[0].split("#", 1)[0].strip()
    if not target or is_external(target):
        return None
    direct = (document.parent / target).resolve()
    markdown = direct if direct.suffix else direct.with_suffix(".md")
    if markdown.is_file():
        return markdown
    # Obsidian WikiLinks may omit the folder and resolve from the vault root.
    filename = markdown.name
    matches = list(OBSIDIAN_ROOT.rglob(filename))
    return matches[0] if len(matches) == 1 else markdown


def load_retired_phrases(manifest_path: Path = TERMINOLOGY_MANIFEST) -> list[str]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    claims = manifest.get("retired_claims") or []
    phrases = [str(item["phrase"]).strip() for item in claims if str(item.get("phrase") or "").strip()]
    if not phrases:
        raise AssertionError("terminology-manifest.json is missing retired_claims")
    return phrases


def manifest_narrative_text(manifest_path: Path = TERMINOLOGY_MANIFEST) -> str:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    body = {k: v for k, v in manifest.items() if k != "retired_claims"}
    return json.dumps(body, ensure_ascii=False)


def find_retired_claims(texts: dict[str, str], phrases: list[str]) -> list[str]:
    hits: list[str] = []
    for label, text in texts.items():
        for phrase in phrases:
            if phrase in text:
                hits.append(f"{label}: {phrase}")
    return hits


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ContentOsV2DocumentLinksTest(unittest.TestCase):
    def require_obsidian_vault(self) -> None:
        if not OBSIDIAN_ROOT.is_dir():
            self.skipTest(f"Obsidian vault is unavailable: {OBSIDIAN_ROOT}")

    def assert_documents_exist(self, documents: list[Path]) -> None:
        for document in documents:
            self.assertTrue(document.is_file(), document)

    def assert_links_resolve(self, documents: list[Path]) -> None:
        broken: list[str] = []
        for document in documents:
            text = document.read_text(encoding="utf-8")
            for raw_target in MARKDOWN_LINK.findall(text):
                target = resolve_markdown_target(document, raw_target)
                if target is not None and not target.exists():
                    broken.append(f"{document}: Markdown link -> {raw_target}")
            for raw_target in WIKILINK.findall(text):
                target = resolve_wikilink_target(document, raw_target)
                if target is not None and not target.is_file():
                    broken.append(f"{document}: WikiLink -> {raw_target}")
        self.assertEqual([], broken, "\n".join(broken))

    def test_local_protocol_documents_exist(self) -> None:
        self.assert_documents_exist(LOCAL_DOCUMENTS)

    def test_local_markdown_and_wikilinks_resolve(self) -> None:
        self.assert_links_resolve(LOCAL_DOCUMENTS)

    def test_obsidian_protocol_documents_exist(self) -> None:
        self.require_obsidian_vault()
        self.assert_documents_exist(OBSIDIAN_DOCUMENTS)

    def test_obsidian_markdown_and_wikilinks_resolve(self) -> None:
        self.require_obsidian_vault()
        self.assert_links_resolve(OBSIDIAN_DOCUMENTS)

    def test_operator_documents_do_not_expose_internal_implementation(self) -> None:
        self.require_obsidian_vault()
        leaked: list[str] = []
        for document in OPERATOR_DOCUMENTS:
            text = document.read_text(encoding="utf-8")
            for term in OPERATOR_FORBIDDEN_TERMS:
                if term in text:
                    leaked.append(f"{document}: {term}")
        self.assertEqual([], leaked, "\n".join(leaked))

    def test_seven_archive_documents_exist_and_links_resolve(self) -> None:
        self.assert_documents_exist(SEVEN_ARCHIVE_DOCUMENTS)
        self.assert_links_resolve(ARCHIVE_MARKDOWN_DOCUMENTS)

    def test_seven_archive_documents_have_no_retired_claims(self) -> None:
        phrases = load_retired_phrases()
        texts = {
            str(doc.relative_to(SYSTEM_ROOT)): doc.read_text(encoding="utf-8")
            for doc in ARCHIVE_MARKDOWN_DOCUMENTS
        }
        texts[str(TERMINOLOGY_MANIFEST.relative_to(SYSTEM_ROOT))] = manifest_narrative_text()
        self.assertEqual([], find_retired_claims(texts, phrases))

    def test_retired_claim_check_fails_when_phrase_reintroduced(self) -> None:
        phrases = load_retired_phrases()
        for sample in ("原始文件不改名", "把状态写进文件名", "全部源素材迁出", "以后会", "还没做"):
            self.assertIn(sample, phrases)
            hits = find_retired_claims({"injected.md": f"旧规则：{sample}。"}, phrases)
            self.assertEqual([f"injected.md: {sample}"], hits)

    def test_seven_archive_documents_agree_on_second_copy_and_cleanup(self) -> None:
        for doc in ARCHIVE_MARKDOWN_DOCUMENTS:
            text = doc.read_text(encoding="utf-8")
            self.assertIn("外接盘", text, f"{doc}: 缺少第二份存放位置（外接盘）")
            self.assertIn("还差一份", text, f"{doc}: 缺少没插外接盘的「还差一份」说明")
            self.assertIn("发布满一个月只提醒清作品副本", text, f"{doc}: 缺少统一清理口径")
            self.assertNotIn("以后会", text, f"{doc}: 不应出现「以后会」")
            self.assertNotIn("还没做", text, f"{doc}: 不应出现「还没做」")

        manifest_text = manifest_narrative_text()
        self.assertIn("外接盘", manifest_text)
        self.assertIn("还差一份", manifest_text)
        self.assertIn("发布满一个月只提醒清作品副本", manifest_text)

    def test_archive_batch_and_replica_match_documented_layout_and_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            settings_dir = state_dir / "settings"
            source_dir = root / "card"
            local_root = root / "local-media"
            ext_root = root / "ext-disk"
            for directory in (settings_dir, source_dir, local_root, ext_root):
                directory.mkdir(parents=True, exist_ok=True)

            source_name = "IMG_0001.jpg"
            planned_name = "20260515_海边_海岸徒步_日落背影_01.jpg"
            payload = (b"f14-archive-doc-test-" * 128)
            digest = _sha256(payload)
            source_path = source_dir / source_name
            write_bytes_atomic(source_path, payload)

            scan_id = _sha256(b"f14-scan")
            plan_id = _sha256(b"f14-plan")
            asset_id = "asset_0001"
            scan_doc = {
                "manifest_version": 1,
                "items": [{
                    "assetId": asset_id,
                    "media_id": asset_id,
                    "filename": source_name,
                    "relative_path": source_name,
                    "absolute_path": str(source_path),
                    "media_type": "image",
                    "sha256": digest,
                    "size": len(payload),
                    "captured_local": "2026-05-15T18:30:00",
                }],
            }
            plan_doc = {
                "planId": plan_id,
                "scanId": scan_id,
                "revision": 1,
                "members": [asset_id],
                "names": [{
                    "assetId": asset_id,
                    "original": source_name,
                    "name": planned_name,
                    "directory": "2026/20260515_海边_海岸徒步",
                    "directoryOnly": False,
                    "date": "2026-05-15",
                    "place": "海边",
                    "event": "海岸徒步",
                    "scene": "风景",
                    "sha256": digest,
                    "tier": "可能有用",
                    "tierReason": "",
                    "tags": ["待防抖"],
                    "note": "",
                }],
                "place": "海边",
                "scene": "风景",
                "note": "文档契约自检",
                "facts": {asset_id: "日落背影"},
                "story": {asset_id: ""},
                "fit": {asset_id: ""},
            }

            index_path = state_dir / "asset-library" / asset_library_index.INDEX_NAME
            store = ArchiveLocationConfigStore(settings_dir)

            def probe(p: Path):
                rp = p.resolve(strict=False)
                if rp == local_root.resolve(strict=False):
                    return {"volumeId": "vol-local-f14", "availableBytes": 50 * 1024**3}
                if rp == ext_root.resolve(strict=False):
                    return {"volumeId": "vol-ext-f14", "availableBytes": 50 * 1024**3}
                return None

            reg = register_location(
                store,
                folder_ref="ext-f14-ref",
                volume_id="vol-ext-f14",
                label="外接备份盘",
                is_browser=True,
                volume_probe=probe,
                folder_resolver=lambda _a, _r: ext_root,
                local_root=local_root,
            )
            ext_loc_id = reg["location"]["id"]

            app = SimpleNamespace(
                store=SimpleNamespace(state_dir=state_dir),
                settings_dir=settings_dir,
                asset_index_path=index_path,
                media_root=local_root,
                archive_location_store=store,
                archive_roots={ext_loc_id: ext_root},
                archive_volume_probe=probe,
                scan_loader=lambda sid: scan_doc if sid == scan_id else None,
                plan_loader=lambda pid: plan_doc if pid == plan_id else None,
            )

            old_env = os.environ.get("LOCAL_MEDIA_ROOT")
            os.environ["LOCAL_MEDIA_ROOT"] = str(local_root)
            try:
                # 1. Archive locally without external disk: still succeeds and marks 还差一份.
                res = archive_batch.archive_batch(
                    plan_id=plan_id,
                    batch_revision=1,
                    members=[asset_id],
                    app=app,
                    key="f14-local-archive",
                    rename=True,
                    local_root=local_root,
                    _thumb_generator=lambda *a, **k: False,
                )
                self.assertEqual(["external_disk"], res["missingCopies"])

                published_rel = res["publishedDir"]
                self.assertRegex(published_rel, ARCHIVE_REL_DIR_PATTERN)
                self.assertEqual(published_rel, "素材归档/2026/20260515_海边_海岸徒步")
                archived = asset_library_index.load_index(index_path)["assets"][0]
                self.assertEqual((archived["place"], archived["event"]), ("海边", "海岸徒步"))
                local_file = local_root / published_rel / planned_name
                self.assertTrue(local_file.is_file())
                self.assertRegex(local_file.name, ARCHIVE_FILENAME_PATTERN)
                for bad_suffix in FORBIDDEN_STATUS_TOKENS:
                    self.assertNotIn(bad_suffix, local_file.name)
                note_md = (local_root / published_rel / "batch-note.md").read_text(encoding="utf-8")
                self.assertIn("还差一份：外接盘副本", note_md)

                # Confirm layout and format are documented.
                materials_doc = (SYSTEM_ROOT / "docs/project-materials.md").read_text(encoding="utf-8")
                self.assertIn("素材归档/<年份>/<日期>_<地点>_<事件>/", materials_doc)
                self.assertIn("日期_地点_事件_画面_序号", materials_doc)

                # 2. Automatic second copy to external disk (temp directory simulating another volume).
                sync_res = archive_replica.sync_replicas(app)
                self.assertEqual("done", sync_res["state"])
                self.assertEqual(1, sync_res["copied"])

                ext_file = ext_root / published_rel / planned_name
                self.assertTrue(ext_file.is_file())
                self.assertEqual(payload, ext_file.read_bytes())
                self.assertEqual(digest, _sha256(ext_file.read_bytes()))

                status = archive_replica.replica_status(app)
                self.assertEqual("done", status["state"])
                self.assertEqual([], archive_replica.missing_replicas(app)["items"])

                counts = count_second_copy(app, volume_probe=probe, local_root=local_root)
                self.assertEqual(1, counts["hasSecondCopyCount"])
                self.assertEqual(0, counts["missingSecondCopyCount"])
            finally:
                if old_env is None:
                    os.environ.pop("LOCAL_MEDIA_ROOT", None)
                else:
                    os.environ["LOCAL_MEDIA_ROOT"] = old_env


if __name__ == "__main__":
    unittest.main()

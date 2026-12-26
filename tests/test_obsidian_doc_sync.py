from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from _support import load_script


check_obsidian_doc_sync = load_script("check_obsidian_doc_sync.py", "check_obsidian_doc_sync")
sync_obsidian_docs = load_script("tooling/sync_obsidian_docs.py", "sync_obsidian_docs")


class ObsidianDocSyncTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.local_root = self.base / "local"
        self.obsidian_root = self.base / "obsidian"
        self.local_root.mkdir()
        self.obsidian_root.mkdir()
        self.source = self.local_root / "source.md"
        self.target = self.obsidian_root / "target.md"
        self.contract = self.local_root / "contract.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write_contract(self, common_markers: list[str] | None = None, target_markers: list[str] | None = None) -> None:
        contract = {
            "spec_version": "content_os_doc_sync_v0.1",
            "defaults": {
                "fail_if_source_newer_than_target": True,
                "mtime_grace_seconds": 0,
            },
            "pairs": [
                {
                    "name": "sample_pair",
                    "source_paths": ["$LOCAL_ROOT/source.md"],
                    "target_paths": [
                        {
                            "path": "$OBSIDIAN_ROOT/target.md",
                            "markers": target_markers or ["target-only"],
                        }
                    ],
                    "common_markers": common_markers or ["shared-rule"],
                }
            ],
        }
        self.contract.write_text(json.dumps(contract, ensure_ascii=False, indent=2), encoding="utf-8")

    def run_sync_check(self) -> list[str]:
        return check_obsidian_doc_sync.run_checks(self.contract, self.local_root, self.obsidian_root)

    def test_passes_when_source_and_target_contain_required_markers(self) -> None:
        self.write_contract()
        self.source.write_text("shared-rule\nsource note\n", encoding="utf-8")
        self.target.write_text("shared-rule\ntarget-only\n", encoding="utf-8")
        os.utime(self.source, (100, 100))
        os.utime(self.target, (200, 200))

        self.assertEqual([], self.run_sync_check())

    def test_fails_when_target_is_missing_marker(self) -> None:
        self.write_contract()
        self.source.write_text("shared-rule\n", encoding="utf-8")
        self.target.write_text("shared-rule\n", encoding="utf-8")
        os.utime(self.source, (100, 100))
        os.utime(self.target, (200, 200))

        errors = self.run_sync_check()

        self.assertTrue(any("missing target markers: target-only" in error for error in errors))

    def test_fails_when_source_is_newer_than_target(self) -> None:
        self.write_contract()
        self.source.write_text("shared-rule\n", encoding="utf-8")
        self.target.write_text("shared-rule\ntarget-only\n", encoding="utf-8")
        os.utime(self.source, (300, 300))
        os.utime(self.target, (200, 200))

        errors = self.run_sync_check()

        self.assertTrue(any("source doc is newer than Obsidian target" in error for error in errors))

    def test_document_contract_commands_run_with_system_python_without_media_dependencies(self) -> None:
        obsidian_dir = check_obsidian_doc_sync.default_obsidian_root()
        if not obsidian_dir.is_dir():
            self.skipTest(f"缺少本地 Obsidian 知识库目录：{obsidian_dir}")
        root = Path(__file__).resolve().parents[1]
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        for script, extra_args in (
            ("check_obsidian_doc_sync.py", []),
            ("check_outline_contract.py", ["."]),
        ):
            result = subprocess.run(
                ["python3", str(root / "scripts" / script), *extra_args],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def _populate_contract_vault(self, vault: Path, *, marker_extra: str = "旧路径占位", mtime: float = 100.0) -> list[Path]:
        root = Path(__file__).resolve().parents[1]
        contract = json.loads((root / "doc-sync-contract.json").read_text(encoding="utf-8"))
        targets: list[Path] = []
        for pair in contract["pairs"]:
            common = pair.get("common_markers", [])
            for raw in pair["target_paths"]:
                rel = raw["path"].replace("$OBSIDIAN_ROOT/", "")
                target = vault / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                lines = [*common, *raw.get("markers", []), f"内容行：{marker_extra}"]
                target.write_text("\n".join(lines) + "\n", encoding="utf-8")
                os.utime(target, (mtime, mtime))
                targets.append(target)
        return targets

    def test_sync_dry_run_lists_changed_lines_without_writing_files(self) -> None:
        self.write_contract()
        target_b = self.obsidian_root / "target-b.md"
        contract = json.loads(self.contract.read_text(encoding="utf-8"))
        contract["pairs"][0]["target_paths"].append({"path": "$OBSIDIAN_ROOT/target-b.md", "markers": []})
        self.contract.write_text(json.dumps(contract, ensure_ascii=False, indent=2), encoding="utf-8")
        self.source.write_text("shared-rule\n", encoding="utf-8")
        self.target.write_text("shared-rule\ntarget-only\n旧路径-A\n", encoding="utf-8")
        target_b.write_text("unchanged\n旧路径-B\n", encoding="utf-8")
        os.utime(self.source, (200, 200))
        os.utime(self.target, (100, 100))
        os.utime(target_b, (100, 100))
        orig_a = self.target.read_bytes()
        orig_b = target_b.read_bytes()
        evidence = self.base / "evidence"

        with (
            patch.object(sync_obsidian_docs, "repository_root", return_value=self.local_root),
            patch.object(sync_obsidian_docs, "load_contract", return_value=contract),
        ):
            result = sync_obsidian_docs.sync(
                {"旧路径": "新路径"},
                vault=self.obsidian_root,
                evidence=evidence,
                dry_run=True,
            )

        self.assertEqual(self.target.read_bytes(), orig_a)
        self.assertEqual(target_b.read_bytes(), orig_b)
        self.assertFalse(evidence.exists())
        by_path = {item["path"]: item["lines"] for item in result}
        self.assertEqual(set(by_path.keys()), {str(self.target), str(target_b)})
        self.assertEqual(by_path[str(self.target)][0]["line"], 3)
        self.assertIn("旧路径-A", by_path[str(self.target)][0]["before"])
        self.assertIn("新路径-A", by_path[str(self.target)][0]["after"])

    def test_sync_cli_only_writes_named_target_and_rejects_unknown_target(self) -> None:
        root = Path(__file__).resolve().parents[1]
        targets = self._populate_contract_vault(self.obsidian_root)
        mapping_file = self.base / "mapping.json"
        mapping_file.write_text(json.dumps({"旧路径占位": "新路径已同步"}, ensure_ascii=False), encoding="utf-8")
        evidence = self.base / "evidence"
        selected_rel = "00_入口与总览/剪辑交接与可编辑时间线.md"
        selected_path = self.obsidian_root / selected_rel
        before = {path: path.read_bytes() for path in targets}
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", OBSIDIAN_ROOT=str(self.obsidian_root))
        script = str(root / "scripts" / "tooling" / "sync_obsidian_docs.py")

        dry = subprocess.run(
            [sys.executable, script, "--mapping", str(mapping_file), "--evidence", str(evidence), "--only", selected_rel, "--dry-run"],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(dry.returncode, 0, dry.stderr or dry.stdout)
        self.assertIn(selected_rel, dry.stdout)
        for path in targets:
            self.assertEqual(path.read_bytes(), before[path])

        bad = subprocess.run(
            [sys.executable, script, "--mapping", str(mapping_file), "--evidence", str(evidence), "--only", "不存在的页面.md"],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(bad.returncode, 0)
        for path in targets:
            self.assertEqual(path.read_bytes(), before[path])

        real = subprocess.run(
            [sys.executable, script, "--mapping", str(mapping_file), "--evidence", str(evidence), "--only", selected_rel],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(real.returncode, 0, real.stderr or real.stdout)
        self.assertIn("新路径已同步", selected_path.read_text(encoding="utf-8"))
        for path in targets:
            if path != selected_path:
                self.assertEqual(path.read_bytes(), before[path])

    def test_sync_then_check_passes_and_missing_marker_fails(self) -> None:
        root = Path(__file__).resolve().parents[1]
        self._populate_contract_vault(self.obsidian_root)
        mapping_file = self.base / "mapping.json"
        mapping_file.write_text(json.dumps({"旧路径占位": "新路径已同步"}, ensure_ascii=False), encoding="utf-8")
        evidence = self.base / "evidence"
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", OBSIDIAN_ROOT=str(self.obsidian_root))

        sync_result = subprocess.run(
            [sys.executable, str(root / "scripts" / "tooling" / "sync_obsidian_docs.py"), "--mapping", str(mapping_file), "--evidence", str(evidence)],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(sync_result.returncode, 0, sync_result.stderr or sync_result.stdout)

        check_ok = subprocess.run(
            [sys.executable, str(root / "scripts" / "check_obsidian_doc_sync.py"), "--local-root", str(root), "--obsidian-root", str(self.obsidian_root)],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(check_ok.returncode, 0, check_ok.stderr or check_ok.stdout)

        target = self.obsidian_root / "00_入口与总览" / "剪辑交接与可编辑时间线.md"
        target.write_text(target.read_text(encoding="utf-8").replace("timeline.otio", ""), encoding="utf-8")
        check_fail = subprocess.run(
            [sys.executable, str(root / "scripts" / "check_obsidian_doc_sync.py"), "--local-root", str(root), "--obsidian-root", str(self.obsidian_root)],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(check_fail.returncode, 0)

    def test_sync_refuses_target_stale_without_overwriting(self) -> None:
        self.write_contract()
        target_b = self.obsidian_root / "target-b.md"
        contract = json.loads(self.contract.read_text(encoding="utf-8"))
        contract["pairs"][0]["target_paths"].append({"path": "$OBSIDIAN_ROOT/target-b.md", "markers": []})
        self.contract.write_text(json.dumps(contract, ensure_ascii=False, indent=2), encoding="utf-8")
        self.source.write_text("shared-rule\n", encoding="utf-8")
        self.target.write_text("shared-rule\ntarget-only\n旧路径\n", encoding="utf-8")
        target_b.write_text("旧路径-新编辑\n", encoding="utf-8")
        os.utime(self.source, (100, 100))
        os.utime(self.target, (50, 50))
        os.utime(target_b, (200, 200))
        orig_a = self.target.read_bytes()
        orig_b = target_b.read_bytes()

        with (
            patch.object(sync_obsidian_docs, "repository_root", return_value=self.local_root),
            patch.object(sync_obsidian_docs, "load_contract", return_value=contract),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                sync_obsidian_docs.sync(
                    {"旧路径": "新路径"},
                    vault=self.obsidian_root,
                    evidence=self.base / "evidence",
                )

        self.assertIn("target_stale", str(ctx.exception))
        self.assertEqual(self.target.read_bytes(), orig_a)
        self.assertEqual(target_b.read_bytes(), orig_b)

        root = Path(__file__).resolve().parents[1]
        targets = self._populate_contract_vault(self.base / "vault-cli", mtime=time.time() + 3600)
        cli_before = {path: path.read_bytes() for path in targets}
        mapping_file = self.base / "mapping-stale.json"
        mapping_file.write_text(json.dumps({"旧路径占位": "不应覆盖"}, ensure_ascii=False), encoding="utf-8")
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", OBSIDIAN_ROOT=str(self.base / "vault-cli"))
        stale_cli = subprocess.run(
            [sys.executable, str(root / "scripts" / "tooling" / "sync_obsidian_docs.py"), "--mapping", str(mapping_file), "--evidence", str(self.base / "evidence-stale")],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(stale_cli.returncode, 0)
        self.assertIn("target_stale", stale_cli.stderr + stale_cli.stdout)
        for path in targets:
            self.assertEqual(path.read_bytes(), cli_before[path])


if __name__ == "__main__":
    unittest.main()

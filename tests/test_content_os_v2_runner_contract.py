#!/usr/bin/env python3
"""Regression tests for Content OS v0.2 Mac task identity and dispatch guards."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bridge.mac_openclaw_runner as runner  # noqa: E402
from runtime_paths import runtime_python  # noqa: E402
import validate_content_os_task as task_validator  # noqa: E402


PROJECT_ID = "project_v2_test"
CHANGE_ID = "change_20260710_001"


def capabilities() -> dict:
    return {
        "editor_backends": {
            "supported": {
                "handoff_pack": {"implemented": True},
                "otio_kdenlive": {"implemented": True},
            }
        },
        "supported_actions": {
            "apply_confirmed_revision": {"implemented": True},
            "generate_edit_handoff_pack": {"implemented": True},
            "validate_edit_handoff_pack": {"implemented": True},
            "generate_otio_timeline": {"implemented": True},
            "create_kdenlive_timeline": {"implemented": True},
            "validate_kdenlive_timeline": {"implemented": True},
            "analyze_project": {"implemented": True},
            "match_materials_to_brief": {"implemented": True},
            "generate_storyboard_edl": {"implemented": True},
            "write_local_assets": {"implemented": True},
            "review_output_video": {"implemented": True},
            "generate_ai_edit_log": {"implemented": True},
        },
    }


class ContentOsV2RunnerContractTest(unittest.TestCase):
    def test_runner_uses_shared_runtime_path_helper(self) -> None:
        self.assertEqual(runner.OTIO_KDENLIVE_PYTHON, runtime_python(ROOT))

    def test_runtime_check_passes_fixed_runtime_to_shell_gate(self) -> None:
        with patch.object(runner, "run_command") as run_command:
            runner.run_runtime_check(False, "local_material_match")

        command = run_command.call_args.args[0]
        self.assertEqual(command[:3], ["env", f"PYTHON_BIN={runner.OTIO_KDENLIVE_PYTHON}", "bash"])
        self.assertEqual(command[3], str(ROOT / "scripts/check_runtime_contract.sh"))
        self.assertIn("--skip-package-pins", command)

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.vault = self.root / "vault"
        self.project_dir = self.vault / "08_内容项目" / PROJECT_ID
        self.project_dir.mkdir(parents=True)
        (self.project_dir / "output").mkdir()
        (self.project_dir / "00_项目总览.md").write_text(
            "---\n"
            "spec_version: content_os_v0.2\n"
            f"project_id: {PROJECT_ID}\n"
            "status: editing\n"
            "project_revision: 3\n"
            "editor_backend: handoff_pack\n"
            "---\n\n# 项目\n",
            encoding="utf-8",
        )
        self.change_dir = self.vault / "98_Agent任务队列" / "00_change_requests"
        self.change_dir.mkdir(parents=True)
        self.write_change_request()
        self.capabilities = capabilities()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write_change_request(self, **overrides: object) -> None:
        data: dict[str, object] = {
            "spec_version": "content_os_v0.2",
            "doc_type": "content_revision_request",
            "change_id": CHANGE_ID,
            "project_id": PROJECT_ID,
            "base_revision": 2,
            "target_revision": 3,
            "request_status": "executing",
            "execution_intent": "execute_now",
            "assigned_owner": "mac_openclaw",
            "execution_confirmed_at": "2026-07-10T12:00:00+08:00",
        }
        data.update(overrides)
        (self.change_dir / f"{CHANGE_ID}.yaml").write_text(
            yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )

    def task(self, **overrides: object) -> dict:
        data: dict[str, object] = {
            "spec_version": "content_os_v0.2",
            "task_id": "task_20260710_001",
            "task_type": "revise_local_edit_artifacts",
            "project_id": PROJECT_ID,
            "project_revision": 3,
            "change_request_id": CHANGE_ID,
            "editor_backend": "handoff_pack",
            "human_confirmed_impact": True,
            "idea_id": "idea_001",
            "owner": "mac_openclaw",
            "status": "ready",
            "inputs": {
                "change_summary": {
                    "requested_location": "片尾",
                    "requested_change": "缩短停顿",
                    "reason": "人工确认节奏需要更紧凑",
                }
            },
            "expected_outputs": [f"08_内容项目/{PROJECT_ID}/output/result.md"],
            "allowed_actions": ["apply_confirmed_revision"],
        }
        data.update(overrides)
        return data

    def enqueue(self, task: dict) -> tuple[runner.RunnerConfig, Path]:
        config = runner.RunnerConfig(vault_root=self.vault, workspace_root=self.root)
        config.task_inbox.mkdir(parents=True, exist_ok=True)
        config.capabilities_path.parent.mkdir(parents=True, exist_ok=True)
        runner.write_yaml(config.capabilities_path, self.capabilities)
        path = config.task_inbox / f"{task['task_id']}_{task['task_type']}.yaml"
        runner.write_yaml(path, task)
        return config, path

    def execute(self, config: runner.RunnerConfig, path: Path) -> Path:
        return runner.run_task(
            config, str(path), execute=True, allow_replace_result=False, allow_replace_generated=False,
            skip_runtime_check=False, skip_analyze=False,
        )

    def test_all_six_valid_tasks_pass_preflight_before_dispatch(self) -> None:
        (self.project_dir / "04_script.md").write_text("合成脚本", encoding="utf-8")
        overview = self.project_dir / "00_项目总览.md"
        original = overview.read_text(encoding="utf-8")
        handlers = {
            "local_material_match": "run_local_material_match",
            "generate_edit_handoff_pack": "run_edit_handoff_pack",
            "generate_otio_kdenlive_timeline": "run_otio_kdenlive_timeline",
            "revise_local_edit_artifacts": "run_revision_task",
            "generate_ai_edit_log": "run_ai_edit_log",
            "local_output_review": "run_output_review",
        }
        for kind, handler in handlers.items():
            with self.subTest(kind=kind):
                backend = "otio_kdenlive" if kind == "generate_otio_kdenlive_timeline" else "handoff_pack"
                overview.write_text(original.replace("handoff_pack", backend), encoding="utf-8")
                task = self.task(task_type=kind, editor_backend=backend, allowed_actions=runner.REQUIRED_ACTIONS[kind],
                                 change_request_id=CHANGE_ID if kind == "revise_local_edit_artifacts" else "")
                config, path = self.enqueue(task)
                with patch.object(runner, "run_command") as gate, patch.object(runner, handler) as dispatch:
                    self.execute(config, path)
                gate.assert_called_once()
                self.assertEqual("--skip-package-pins" in gate.call_args.args[0], backend != "otio_kdenlive")
                dispatch.assert_called_once()
                self.assertEqual(dispatch.call_args.args[1], task)

    def test_preflight_failure_writes_blocked_result_without_switching_backend(self) -> None:
        task = self.task()
        config, path = self.enqueue(task)
        result_path = runner.result_path_for(config, path, task)
        with patch.object(runner, "run_revision_task") as dispatch, patch.object(runner, "run_command") as gate:
            with patch.object(runner, "OTIO_KDENLIVE_PYTHON", self.root / "missing"):
                with self.assertRaises(runner.RunnerError):
                    self.execute(config, path)
            gate.assert_not_called()
            blocked = runner.load_yaml(result_path)
            self.assertEqual((blocked["status"], blocked["blocked_reason"]), ("blocked", "runtime_unavailable"))
            self.assertEqual(blocked["change_request_id"], CHANGE_ID)
            gate.side_effect = runner.RunnerError("gate failed")
            with self.assertRaises(runner.RunnerError):
                self.execute(config, path)
            gate.assert_called_once()
            dispatch.assert_not_called()
        result = runner.load_yaml(result_path)
        self.assertEqual((result["status"], result["blocked_reason"]), ("blocked", "runtime_unavailable"))
        self.assertFalse(result["fallback_used"])
        self.assertEqual({key: result[key] for key in runner.task_identity(task)}, runner.task_identity(task))
        self.assertEqual(runner.load_yaml(path), task)

    def test_accepts_confirmed_current_revision_with_matching_backend(self) -> None:
        summary = task_validator.validate_task(self.task(), self.capabilities, self.vault)

        self.assertEqual(summary["project_revision"], 3)
        self.assertEqual(summary["change_request_id"], CHANGE_ID)
        self.assertEqual(summary["editor_backend"], "handoff_pack")

    def test_blocks_stale_revision_before_mac_can_write(self) -> None:
        with self.assertRaisesRegex(task_validator.ValidationError, "stale project_revision"):
            task_validator.validate_task(self.task(project_revision=2), self.capabilities, self.vault)

        stale = self.task(project_revision=2)
        config, path = self.enqueue(stale)
        with patch.object(runner, "run_command") as command, self.assertRaises(runner.RunnerError):
            self.execute(config, path)
        command.assert_not_called()
        result = runner.load_yaml(runner.result_path_for(config, path, stale))
        self.assertEqual((result["status"], result["blocked_reason"]), ("blocked", "invalid_task_contract"))
        self.assertEqual((result["project_revision"], result["editor_backend"]), (2, "handoff_pack"))

    def test_blocks_revision_without_structured_change_summary(self) -> None:
        with self.assertRaisesRegex(task_validator.ValidationError, "inputs.change_summary"):
            task_validator.validate_task(self.task(inputs={}), self.capabilities, self.vault)

    def test_blocks_change_request_owned_by_cloud(self) -> None:
        self.write_change_request(assigned_owner="cloud_openclaw")

        with self.assertRaisesRegex(task_validator.ValidationError, "not assigned to mac_openclaw"):
            task_validator.validate_task(self.task(), self.capabilities, self.vault)

    def test_blocks_unknown_backend_even_if_overview_matches_it(self) -> None:
        overview = self.project_dir / "00_项目总览.md"
        overview.write_text(
            overview.read_text(encoding="utf-8").replace("handoff_pack", "unknown_backend"), encoding="utf-8"
        )

        with self.assertRaisesRegex(task_validator.ValidationError, "unknown editor_backend"):
            task_validator.validate_task(self.task(editor_backend="unknown_backend"), self.capabilities, self.vault)

    def test_blocks_unknown_action_and_backend_fallback(self) -> None:
        with self.assertRaisesRegex(task_validator.ValidationError, "unsupported action"):
            task_validator.validate_task(self.task(allowed_actions=["invent_a_shell_command"]), self.capabilities, self.vault)
        with self.assertRaisesRegex(task_validator.ValidationError, "fallback fields are forbidden"):
            task_validator.validate_task(self.task(fallback_editor_backend="otio_kdenlive"), self.capabilities, self.vault)

    def test_result_identity_and_revision_invalidation_are_not_optional(self) -> None:
        tenant_id = "11111111-1111-4111-8111-111111111111"
        task = self.task(
            inputs={"invalidated_artifacts": ["06_edit_decision_list.json"]},
            tenant_id=tenant_id,
        )

        self.assertEqual(
            runner.task_identity(task),
            {
                "spec_version": "content_os_v0.2",
                "doc_type": "mac_result",
                "task_id": "task_20260710_001",
                "task_type": "revise_local_edit_artifacts",
                "completed_by": "mac_openclaw",
                "project_id": PROJECT_ID,
                "project_revision": 3,
                "change_request_id": CHANGE_ID,
                "editor_backend": "handoff_pack",
                "idempotency_key": "task_20260710_001",
                "request_fingerprint": runner.request_fingerprint(task),
                "tenant_id": tenant_id,
            },
        )
        self.assertEqual(
            runner.revision_invalidation(task),
            {
                "superseded_revision": 2,
                "superseded_artifacts": ["06_edit_decision_list.json"],
                "preserved_for_comparison": True,
            },
        )

    def test_revision_basis_is_written_with_confirmed_identity(self) -> None:
        local_project = self.root / "local-project-revision"
        local_project.mkdir()
        task = self.task(inputs={
            "local_project_path": str(local_project),
            "change_summary": {
                "requested_location": "开场",
                "requested_change": "替换成已确认镜头",
                "reason": "避免与当前脚本不一致",
            },
        })

        path = runner.write_confirmed_revision_basis(
            runner.RunnerConfig(vault_root=self.vault, workspace_root=self.root), task
        )

        self.assertEqual(path, local_project / "draft-project/revision_basis/3" / f"{CHANGE_ID}.json")
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["doc_type"], "confirmed_revision_basis")
        self.assertEqual(payload["change_request_id"], CHANGE_ID)
        self.assertEqual(payload["change_summary"]["requested_change"], "替换成已确认镜头")

    def test_backend_result_identity_mismatch_is_blocked(self) -> None:
        result = self.root / "backend-result.json"
        result.write_text(
            json.dumps(
                {
                    "spec_version": "content_os_v0.2",
                    "doc_type": "edit_handoff_manifest",
                    "project_id": PROJECT_ID,
                    "project_revision": 2,
                    "editor_backend": "handoff_pack",
                }
            ),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(runner.RunnerError, "project_revision"):
            runner.require_json_identity(result, self.task(), "edit_handoff_manifest")

    def test_runner_has_no_legacy_native_draft_dispatch_or_fallback(self) -> None:
        self.assertNotIn("create_jianying_native_import_pack", runner.REQUIRED_ACTIONS)
        config = runner.RunnerConfig(vault_root=self.vault, workspace_root=self.root)
        invalid_backend_task = self.task(editor_backend="unexpected")
        with self.assertRaisesRegex(runner.RunnerError, "no fallback"):
            runner.run_revision_task(config, invalid_backend_task, self.root / "result.yaml", execute=False)

    def test_runner_executes_only_selected_handoff_backend_and_writes_identity(self) -> None:
        local_project = self.root / "local-project"
        local_project.mkdir()
        media = local_project / "clip.mp4"
        media.write_bytes(b"fixture-media")
        edl = self.project_dir / "06_edit_decision_list.json"
        edl.write_text(
            json.dumps(
                {
                    "doc_type": "edit_decision_list",
                    "project_id": PROJECT_ID,
                    "clips": [
                        {
                            "slot": 1,
                            "time_range": "0s-1s",
                            "candidate_files": [str(media)],
                            "caption": "测试字幕",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        storyboard = self.project_dir / "05_storyboard.md"
        storyboard.write_text("# Storyboard\n", encoding="utf-8")
        handoff_task = self.task(
            task_type="generate_edit_handoff_pack",
            change_request_id="",
            inputs={
                "edl_path": f"08_内容项目/{PROJECT_ID}/06_edit_decision_list.json",
                "storyboard_path": f"08_内容项目/{PROJECT_ID}/05_storyboard.md",
                "local_project_path": str(local_project),
            },
            expected_outputs=["draft-project/edit-handoff/3/manifest.json"],
            allowed_actions=["generate_edit_handoff_pack", "validate_edit_handoff_pack"],
        )
        inbox = self.vault / "98_Agent任务队列" / "01_cloud_to_mac_ready"
        inbox.mkdir(parents=True)
        task_path = inbox / "task_20260710_001_handoff.yaml"
        task_path.write_text(yaml.safe_dump(handoff_task, allow_unicode=True, sort_keys=False), encoding="utf-8")
        capabilities_path = self.vault / "00_入口与总览" / "mac_runner_capabilities.yaml"
        capabilities_path.parent.mkdir(parents=True)
        capabilities_path.write_text(yaml.safe_dump(self.capabilities, allow_unicode=True, sort_keys=False), encoding="utf-8")
        config = runner.RunnerConfig(vault_root=self.vault, workspace_root=self.root)

        result_path = runner.run_task(
            config,
            str(task_path),
            execute=True,
            allow_replace_result=False,
            allow_replace_generated=False,
            skip_runtime_check=True,
            skip_analyze=True,
        )

        result = yaml.safe_load(result_path.read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["project_revision"], 3)
        self.assertEqual(result["editor_backend"], "handoff_pack")
        self.assertFalse(result["fallback_used"])
        manifest_path = Path(result["outputs"]["handoff_manifest"])
        self.assertTrue(manifest_path.is_file())
        self.assertEqual(json.loads(manifest_path.read_text(encoding="utf-8")), result["backend_result"])
        self.assertEqual(result["backend_validation"]["project_revision"], handoff_task["project_revision"])
        self.assertEqual(self.execute(config, task_path), result_path)
        result["project_revision"] = 2
        runner.write_yaml(result_path, result)
        with patch.object(runner, "run_command") as command, self.assertRaises(runner.RunnerError):
            self.execute(config, task_path)
        command.assert_not_called()

    def test_otio_runner_uses_fixed_venv_from_regular_python(self) -> None:
        local_project = self.root / "local-project-otio"
        local_project.mkdir()
        edl = self.project_dir / "06_edit_decision_list.json"
        edl.write_text(
            json.dumps(
                {
                    "doc_type": "edit_decision_list",
                    "project_id": PROJECT_ID,
                    "clips": [
                        {
                            "slot": 1,
                            "time_range": "0-1s",
                            "candidate_files": ["缺失素材.mp4"],
                            "caption": "时间线字幕",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        storyboard = self.project_dir / "05_storyboard.md"
        storyboard.write_text("# Storyboard\n", encoding="utf-8")
        overview = self.project_dir / "00_项目总览.md"
        overview.write_text(
            overview.read_text(encoding="utf-8").replace("handoff_pack", "otio_kdenlive"), encoding="utf-8"
        )
        otio_task = self.task(
            task_type="generate_otio_kdenlive_timeline",
            change_request_id="",
            editor_backend="otio_kdenlive",
            inputs={
                "edl_path": f"08_内容项目/{PROJECT_ID}/06_edit_decision_list.json",
                "storyboard_path": f"08_内容项目/{PROJECT_ID}/05_storyboard.md",
                "local_project_path": str(local_project),
            },
            expected_outputs=["draft-project/edit-handoff/3/timeline.otio"],
            allowed_actions=["generate_otio_timeline", "create_kdenlive_timeline", "validate_kdenlive_timeline"],
        )
        inbox = self.vault / "98_Agent任务队列" / "01_cloud_to_mac_ready"
        inbox.mkdir(parents=True)
        task_path = inbox / "task_20260710_002_otio.yaml"
        task_path.write_text(yaml.safe_dump(otio_task, allow_unicode=True, sort_keys=False), encoding="utf-8")
        capabilities_path = self.vault / "00_入口与总览" / "mac_runner_capabilities.yaml"
        capabilities_path.parent.mkdir(parents=True)
        capabilities_path.write_text(yaml.safe_dump(self.capabilities, allow_unicode=True, sort_keys=False), encoding="utf-8")
        # 找一个本机存在、且没有装 opentimelineio 的“普通 python”，证明 runner 会切到固定 venv。
        # macOS 上优先 Homebrew（保持原行为），其他机器回退到系统 python。
        regular_python = next(
            (
                path
                for path in (
                    Path("/opt/homebrew/bin/python3"),
                    Path("/usr/bin/python3"),
                    Path("/usr/local/bin/python3"),
                )
                if path.is_file()
            ),
            None,
        )
        if regular_python is None:
            self.skipTest("no non-venv python3 is available on this machine")
        self.assertTrue(runner.OTIO_KDENLIVE_PYTHON.is_file())
        self.assertNotEqual(regular_python, runner.OTIO_KDENLIVE_PYTHON)
        regular_probe = subprocess.run(
            [str(regular_python), "-c", "import opentimelineio"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertNotEqual(regular_probe.returncode, 0)

        fake_bin = self.root / "fake-kdenlive-bin"
        fake_bin.mkdir()
        fake_kdenlive = fake_bin / "kdenlive"
        fake_kdenlive.write_text(
            "#!/bin/sh\n"
            "if [ \"${1:-}\" = \"--version\" ]; then echo 'kdenlive 25.04.3-test'; exit 0; fi\n"
            "exec /bin/sleep 60\n",
            encoding="utf-8",
        )
        fake_kdenlive.chmod(0o755)
        subprocess_env = os.environ.copy()
        subprocess_env["PATH"] = f"{fake_bin}:{subprocess_env.get('PATH', '')}"
        subprocess_env.pop("CONTENT_OS_KDENLIVE_EXECUTABLE", None)

        completed = subprocess.run(
            [
                str(regular_python),
                str(ROOT / "scripts" / "bridge/mac_openclaw_runner.py"),
                "--vault-root",
                str(self.vault),
                "--workspace-root",
                str(self.root),
                "run-task",
                str(task_path),
                "--skip-runtime-check",
            ],
            cwd=ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            env=subprocess_env,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result_path = self.vault / "98_Agent任务队列" / "02_mac_to_cloud_results" / "result_20260710_002_otio.yaml"
        result = yaml.safe_load(result_path.read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["editor_backend"], "otio_kdenlive")
        self.assertTrue(Path(result["outputs"]["otio_timeline"]).is_file())
        validation = json.loads(Path(result["outputs"]["timeline_validation"]).read_text(encoding="utf-8"))
        self.assertEqual(validation, result["backend_validation"])
        self.assertEqual(result["project_revision"], otio_task["project_revision"])
        self.assertEqual(validation["project_revision"], result["project_revision"])
        self.assertFalse(result["fallback_used"])

    def test_missing_fixed_otio_runtime_blocks_without_interpreter_fallback(self) -> None:
        original = runner.OTIO_KDENLIVE_PYTHON
        runner.OTIO_KDENLIVE_PYTHON = self.root / "missing-otio-runtime"
        try:
            with self.assertRaisesRegex(runner.RunnerError, "no fallback backend"):
                runner.otio_kdenlive_python()
        finally:
            runner.OTIO_KDENLIVE_PYTHON = original


if __name__ == "__main__":
    unittest.main()

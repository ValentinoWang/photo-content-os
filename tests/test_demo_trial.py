from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "tooling/create_demo_project.py"


class DemoTrialTest(unittest.TestCase):
    def test_default_project_name_uses_shared_local_clock(self) -> None:
        from unittest.mock import patch
        sys.path.insert(0, str(ROOT / 'scripts'))
        from tooling import create_demo_project
        with patch.object(create_demo_project, 'local_now_compact', return_value='20260102_000000'), \
             patch.object(create_demo_project, 'create_demo', return_value={}) as create, \
             patch.object(sys, 'argv', ['create_demo_project', '--workspace-root', '/tmp']):
            create_demo_project.main()
        self.assertEqual(create.call_args.args[1], '20260102_000000_照片整理试用')

    def test_creates_scannable_synthetic_project(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            project_name = "20260814_照片整理协作测试"
            subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--workspace-root",
                    str(workspace),
                    "--project-name",
                    project_name,
                ],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

            project = workspace / "projects" / "demo" / project_name
            manifest_path = project / "ai-analysis" / "media-manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

            self.assertEqual(3, len(manifest["items"]))
            self.assertTrue(all(item["analysis_eligible"] for item in manifest["items"]))
            self.assertTrue((project / "icloud-selected").is_dir())
            self.assertTrue((project / "draft-project" / "edit-handoff").is_dir())
            self.assertTrue((project / "output" / "final").is_dir())

    def test_refuses_to_overwrite_existing_demo(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            project_name = "existing_demo"
            project = workspace / "projects" / "demo" / project_name
            project.mkdir(parents=True)

            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--workspace-root",
                    str(workspace),
                    "--project-name",
                    project_name,
                ],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

            self.assertNotEqual(0, result.returncode)
            self.assertIn("demo project already exists", result.stderr)


if __name__ == "__main__":
    unittest.main()

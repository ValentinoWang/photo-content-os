from __future__ import annotations

import ast
import json
import hashlib
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import bridge.openclaw_product_contract as contract  # noqa: E402


def direct_media_imports(repository_root: Path) -> list[str]:
    git_probe = subprocess.run(['git', 'ls-files', '-t', '-z', '--', '*.py'], cwd=repository_root,
                               check=False, capture_output=True, text=True)
    if git_probe.returncode == 0:
        paths = [(record[0], repository_root / record[2:]) for record in git_probe.stdout.split('\0') if record]
    else:
        skip_dirs = {'.git', '.venv', '.tools', 'node_modules', '__pycache__', 'third_party', 'agents-results', '.pytest_cache'}
        paths = []
        for path in sorted(repository_root.rglob('*.py')):
            rel_parts = path.relative_to(repository_root).parts
            # A full run leaves a whole copy of the sources in scripts/.suite-<random>.
            if any(part in skip_dirs or part.startswith('.suite-') for part in rel_parts[:-1]):
                continue
            paths.append(('H', path))
    if not paths:
        raise AssertionError('no Git-tracked Python sources')
    direct_imports = []
    for state, path in paths:
        rel = path.relative_to(repository_root)
        if rel.parts and rel.parts[0] == 'tests':
            continue
        try:
            source = path.read_text(encoding='utf-8')
        except FileNotFoundError:
            if state != 'S':
                raise
            # Sparse checkout omits tracked files; inspect their real index content instead.
            source = subprocess.run(['git', 'show', ':' + rel.as_posix()],
                                    cwd=repository_root, check=True, capture_output=True, text=True).stdout
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            if any(name.partition(".")[0] in {"openclaw_media", "mediapilot"} for name in names):
                direct_imports.append(str(rel))
    return direct_imports


class OpenClawBridgeTests(unittest.TestCase):
    def test_core_has_no_mandatory_openclaw_media_dependency(self):
        requirements = (REPOSITORY_ROOT / "requirements-dev.txt").read_text(encoding="utf-8").lower()
        self.assertNotIn("openclaw-media", requirements)
        self.assertNotIn("openclaw_media", requirements)
        self.assertNotIn("mediapilot", requirements)

        direct_imports = direct_media_imports(REPOSITORY_ROOT)
        self.assertEqual(direct_imports, [])

    def test_untracked_python2_file_is_not_core_source(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(['git', 'init', '-q', str(root)], check=True)
            tracked = root / 'core.py'
            tracked.write_text('import json\n', encoding='utf-8')
            subprocess.run(['git', 'add', '--', 'core.py'], cwd=root, check=True)
            vendor = root / '.tools/music-analysis/vendor.py'
            vendor.parent.mkdir(parents=True)
            vendor.write_text('print "Python 2 vendor code"\n', encoding='utf-8')
            with self.assertRaises(SyntaxError):
                ast.parse(vendor.read_text(encoding='utf-8'))
            self.assertEqual(direct_media_imports(root), [])
            # The same guard still detects a prohibited import in tracked project code.
            for statement in ('import openclaw_media', 'from mediapilot.agent import Agent'):
                tracked.write_text(statement + '\n', encoding='utf-8')
                self.assertEqual(direct_media_imports(root), ['core.py'])
            subprocess.run(['git', 'add', '--', 'core.py'], cwd=root, check=True)
            subprocess.run(['git', 'update-index', '--skip-worktree', 'core.py'], cwd=root, check=True)
            tracked.unlink()
            self.assertEqual(direct_media_imports(root), ['core.py'])

    def test_missing_optional_package_is_reported_without_breaking_core(self):
        with patch.object(contract.metadata, "distribution", side_effect=contract.metadata.PackageNotFoundError):
            self.assertEqual(contract.pipeline_id("match"), "media.material.match.v1")
            result = contract.compatibility()
        self.assertFalse(result.available)
        self.assertFalse(result.compatible)
        self.assertEqual(result.reason, "mediapilot_not_installed")

    def test_unreadable_wheel_is_distinct_from_absence(self):
        with patch.object(contract.metadata, "distribution", side_effect=PermissionError("private path")):
            result = contract.compatibility()
            self.assertFalse(result.compatible)
            self.assertEqual(result.reason, "wheel_unreadable_PermissionError")
            with self.assertRaises(contract.ProductContractError) as caught:
                contract.assert_compatible()
        self.assertEqual((caught.exception.status, caught.exception.code), (503, "package_incompatible"))
        self.assertNotIn("private path", str(caught.exception))

    def test_snapshot_has_valid_reviewed_commit_and_supported_identity(self):
        snapshot = contract.load_snapshot()
        self.assertRegex(snapshot["upstream_commit"], r"^[0-9a-f]{40}$")
        self.assertRegex(snapshot["catalog_digest"], r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(snapshot["upstream_contract_id"], "openclaw_media_product_v1")
        self.assertEqual(len(snapshot["pipelines"]), 9)

    def test_pipeline_allowlist(self):
        self.assertEqual(contract.pipeline_id("match"), "media.material.match.v1")
        with self.assertRaisesRegex(contract.ProductContractError, "pipeline_not_allowed"):
            contract.pipeline_id("shell.exec")

    def test_workspace_ref_is_posix_relative(self):
        self.assertEqual(contract.safe_workspace_ref("projects/demo"), "projects/demo")
        for bad in ("../secret", "/absolute", "C:\\media", "https://example.com"):
            with self.subTest(bad=bad), self.assertRaises(contract.ProductContractError):
                contract.safe_workspace_ref(bad)

    def test_windows_local_compatibility_but_cloud_pairing_fails_closed(self):
        snapshot = contract.load_snapshot()
        pipelines = [{"pipeline_id": p, "version": "1.0.0"} for p in sorted(snapshot["pipelines"].values())]
        raw = json.dumps(pipelines, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        digest = "sha256:" + hashlib.sha256(raw.encode()).hexdigest()
        snapshot["catalog_digest"] = digest
        catalog = {"catalog_digest": digest, "pipeline_count": len(pipelines),
                   "contract_id": snapshot["upstream_contract_id"], "contract_version": 1,
                   "pipelines": [dict(item, catalog_digest=digest) for item in pipelines]}
        with patch.object(contract, "load_snapshot", return_value=snapshot), patch.object(contract, "_installed_catalog", return_value=("0.3.0", catalog)), patch.object(contract, "platform_contract_name", return_value="windows"):
            self.assertTrue(contract.compatibility(require_cloud_platform=False).compatible)
            result = contract.compatibility(require_cloud_platform=True)
            self.assertFalse(result.compatible)
            self.assertEqual(result.reason, "upstream_platform_unsupported")


if __name__ == "__main__":
    unittest.main()

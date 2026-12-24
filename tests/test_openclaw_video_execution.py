from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from _support import load_script

contract = load_script("bridge/openclaw_product_contract", "mx_video_contract", register=True)
adapter = load_script("bridge/openclaw_video_execution", "mx_video_execution", register=True)


class VideoExecutionContractTests(unittest.TestCase):
    def handoff(self):
        identity = {"job_id": "job_mx_fixture", "tenant_id": "11111111-1111-4111-8111-111111111111", "work_id": "work_mx_fixture", "work_revision": 3, "project_id": "project-mx-fixture", "project_revision": 2, "catalog_digest": contract.load_snapshot()["catalog_digest"], "confirmation_ref": "confirm_mx_fixture"}
        payload = {"identity": identity, "script": "确认稿件", "storyboard": [{"shot": "01", "visual": "画面", "dialogue": "台词", "subtitle": "字幕", "camera": "全屏", "audio": "配音"}], "animations": [], "tts_ref": "audio/tts.wav"}
        return {**payload, "handoff_digest": contract.video_digest(payload)}

    def test_valid_handoff_is_a_copy_bound_to_confirmed_content(self):
        payload = self.handoff()
        result = contract.validate_video_handoff(payload, payload["identity"], expected_handoff_digest=payload["handoff_digest"])
        result["identity"]["work_id"] = "other"
        self.assertEqual(payload["identity"]["work_id"], "work_mx_fixture")

    def test_recomputed_digest_does_not_replace_confirmed_content(self):
        payload = self.handoff(); expected = payload["handoff_digest"]
        payload["script"] = "被替换的稿件"
        payload["handoff_digest"] = contract.video_digest({k: v for k, v in payload.items() if k != "handoff_digest"})
        with self.assertRaises(contract.ProductContractError):
            contract.validate_video_handoff(payload, payload["identity"], expected_handoff_digest=expected)

    def test_changed_identity_and_unknown_columns_are_rejected(self):
        payload = self.handoff()
        for key, value in (("work_revision", 2), ("project_revision", True), ("tenant_id", "22222222-2222-4222-8222-222222222222"), ("catalog_digest", "sha256:" + "0" * 64), ("confirmation_ref", "other")):
            current = copy.deepcopy(payload["identity"]); current[key] = value
            with self.subTest(key=key), self.assertRaises(contract.ProductContractError):
                contract.validate_video_handoff(payload, current, expected_handoff_digest=payload["handoff_digest"])
        payload["storyboard"][0]["path"] = "/Users/operator/raw.mp4"
        payload["handoff_digest"] = contract.video_digest({k: v for k, v in payload.items() if k != "handoff_digest"})
        with self.assertRaises(contract.ProductContractError):
            contract.validate_video_handoff(payload, payload["identity"], expected_handoff_digest=payload["handoff_digest"])

    def test_refs_reject_aliases_escape_and_symlinks(self):
        for ref in (".", "a//b", "a/./b", "a/../b", "C:media", "a\\b", "/raw.mp4"):
            with self.subTest(ref=ref), self.assertRaises(contract.ProductContractError):
                contract.safe_workspace_ref(ref)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root / "workspace").mkdir(); (root / "outside").write_text("raw")
            (root / "workspace/link").symlink_to(root / "outside")
            with self.assertRaises(adapter.ProductContractError):
                adapter.local_path(root / "workspace", "link")

    def test_catalog_stamp_cannot_hide_changed_definitions(self):
        pipelines = [{"pipeline_id": "media.fixture.v1", "version": "1.0.0"}]
        digest = "sha256:" + hashlib.sha256(json.dumps(pipelines, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        snapshot = contract.load_snapshot(); snapshot["catalog_digest"] = digest
        pipelines[0]["catalog_digest"] = digest
        catalog = {"catalog_digest": digest, "pipelines": pipelines, "pipeline_count": 1,
                   "contract_id": snapshot["upstream_contract_id"], "contract_version": 1}
        with patch.object(contract, "load_snapshot", return_value=snapshot), patch.object(contract, "_installed_catalog", return_value=("0.3.0", catalog)):
            self.assertTrue(contract.compatibility().compatible)
            pipelines[0]["version"] = "2.0.0"
            self.assertEqual(contract.compatibility().reason, "catalog_definitions_mismatch")
            with self.assertRaises(contract.ProductContractError) as caught:
                contract.assert_compatible()
            self.assertEqual((caught.exception.status, caught.exception.code), (409, "catalog_mismatch"))

    def test_runtime_refuses_a_different_catalog_before_reading_a_binding(self):
        factory = adapter.installed_runtime_factory(SimpleNamespace(), device_id="dev_fixture")
        with self.assertRaises(adapter.ProductContractError) as caught:
            factory(Path("."), SimpleNamespace(manifest={"catalog_digest": "changed"}), run_binding={})
        self.assertEqual((caught.exception.status, caught.exception.code), (409, "catalog_mismatch"))

    def test_whitelist_executes_real_local_function_and_rejects_unknowns(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root / "video_render").mkdir()
            (root / "video_render/compose.py").write_text("import sys\ndef fixture(project_root):\n    (project_root / 'ran').write_text('yes')\n    (project_root / 'python').write_text(sys.executable)\n    return {'status': 'completed'}\n")
            registry = adapter.PhotoNodeRegistry(SimpleNamespace(), root / "binding.json")
            with patch.object(adapter, "SCRIPTS", root):
                registry._invoke({"action": "compose", "function": "fixture", "kwargs": {"project_root": "$project_root"}}, root=root, handoff={}, output_root=root)
                self.assertEqual((root / "ran").read_text(), "yes")
                self.assertEqual(Path((root / "python").read_text()).resolve(), adapter.PHOTO_PYTHON.resolve())
                for step in ({"action": "shell", "function": "fixture", "kwargs": {}}, {"action": "compose", "function": "missing", "kwargs": {}}, {"action": "transcribe", "function": "main", "kwargs": {}}):
                    with self.subTest(step=step), self.assertRaises(adapter.ProductContractError):
                        registry._invoke(step, root=root, handoff={}, output_root=root)

    def test_candidate_uses_photo_interpreter_when_agent_cannot_import_imaging(self):
        import builtins
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / 'video_tools').mkdir()
            (root / 'video_tools/video_candidate.py').write_text(
                "from PIL import ImageFont\n"
                "from pathlib import Path\n"
                "import sys\n"
                "def project_candidate(*, native, descriptor, source, original_hashes, output_dir, workspace):\n"
                "    assert isinstance(source, Path) and source in original_hashes\n"
                "    assert output_dir == workspace / 'run/return'\n"
                "    return {'status': 'candidate', 'python': sys.executable, 'imagingAvailable': bool(ImageFont), 'sourceDigest': original_hashes[source]}\n")
            source = root / 'audio.wav'; source.write_bytes(b'fixture')
            registry = adapter.PhotoNodeRegistry(SimpleNamespace(), root / 'binding.json')
            real_import = builtins.__import__
            def agent_import(name, *args, **kwargs):
                if name in {'video_candidate', 'PIL'} or name.startswith('PIL.'):
                    raise ModuleNotFoundError('Agent must not import Photo imaging dependencies')
                return real_import(name, *args, **kwargs)
            with patch.object(adapter, 'SCRIPTS', root), patch('builtins.__import__', side_effect=agent_import):
                result = registry._candidate({'candidate_ref': 'candidate.json'},
                    {'narration': {}, 'mxHandoff': {'tts_ref': 'audio.wav'}},
                    root, root, {source: 'fixture-digest'}, {'status': 'completed'}, root / 'run')
            self.assertEqual(result['status'], 'candidate')
            self.assertTrue(result['imagingAvailable'])
            self.assertEqual(Path(result['python']).resolve(), adapter.PHOTO_PYTHON.resolve())
            self.assertEqual(result['sourceDigest'], 'fixture-digest')
            self.assertEqual(json.loads((root / 'candidate.json').read_text()), result)

    def test_failed_candidate_subprocess_cannot_reuse_a_stale_projection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve(); output = root / 'run'; output.mkdir()
            stale = output / 'native-candidate.json'; stale.write_text('{"status":"candidate"}')
            source = root / 'audio.wav'; source.write_bytes(b'fixture')
            registry = adapter.PhotoNodeRegistry(SimpleNamespace(), root / 'binding.json')
            with patch.object(adapter.subprocess, 'run', return_value=SimpleNamespace(returncode=1, stdout='', stderr='projection failed')):
                with self.assertRaises(adapter.ProductContractError):
                    registry._candidate({'candidate_ref': 'candidate.json'},
                        {'narration': {}, 'mxHandoff': {'tts_ref': 'audio.wav'}}, root, root,
                        {source: 'fixture-digest'}, {'status': 'completed'}, output)
            self.assertFalse(stale.exists())
            self.assertFalse((root / 'candidate.json').exists())
            self.assertIn('projection failed', (output / 'candidate.log').read_text())

    def test_suggest_receives_validated_descriptor_instead_of_binding_script(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry = adapter.PhotoNodeRegistry(SimpleNamespace(), root / 'binding.json')
            confirmed = {'script': '已确认口播稿', 'documentRef': {'revision': 7}}
            registry.descriptor = confirmed
            observed = []

            def run(*args, **kwargs):
                request = json.loads(kwargs['input'])
                observed.append(request['kwargs'])
                Path(request['result_path']).write_text('{}')
                return SimpleNamespace(returncode=0, stdout='', stderr='')

            with patch.object(adapter.subprocess, 'run', side_effect=run):
                registry._invoke({'action': 'suggest', 'function': 'generate_suggestions',
                                  'kwargs': {'handoff': '$handoff'}}, root=root,
                                 handoff={'script': '绑定里的另一份稿'}, output_root=root)
                self.assertEqual(observed[0]['handoff'], confirmed)
                with self.assertRaises(adapter.ProductContractError):
                    registry._invoke({'action': 'suggest', 'function': 'main', 'kwargs': {}},
                                     root=root, handoff={}, output_root=root)


if __name__ == "__main__":
    unittest.main()

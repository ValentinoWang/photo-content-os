import json
import sys
import tempfile
import unittest
from pathlib import Path

from _support import load_script


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))


def load(name: str):
    return load_script(name, register=True)


review = load("creative/review_output_video")
bootstrap = load("intake/project_bootstrap")
native = load("legacy_jianying/create_native_import_pack")


class P2PhotoRegressionTests(unittest.TestCase):
    def test_repeat_photo_name_does_not_follow_repair_queue(self):
        from intake.select_repeat_photo_groups import role_filename
        item = {"scene": "合影", "group_id": "G01", "role": "补充01"}
        for state in ("未修", "待修复", "待防抖"):
            self.assertEqual(role_filename(dict(item, state=state), Path("IMG_1.jpg")), "合影_G01-01.JPG")

    def test_repair_queue_is_neither_a_destination_nor_a_required_suffix(self):
        from intake.plan_additions_merge import classify_target
        from media_ops.validate_media_decisions import collect_issues
        sections = {"raw": "原始", "llm_pending": "待核对"}
        self.assertEqual(classify_target("林子_待防抖", ".mov", sections, {})[0], "待核对")
        self.assertEqual(classify_target("录屏", ".mov", sections, {})[0], "原始")
        warning = {"code": "raw_pending_without_reason_token"}
        other = {"code": "invalid_resolution"}
        item = {"decision_issues": [warning, other]}
        self.assertEqual(collect_issues({"items": [item]}), [(item, other)])

    def test_platform_aliases_and_unknown_platform_are_explicit(self):
        self.assertEqual(review.normalize_platforms("发布平台：B 站、快手、YouTube"), ["B站", "快手", "YouTube"])
        context = review.load_project_context(self._readme("发布平台：未知平台\n剪辑目标：旅行记录"))
        self.assertTrue(any("未识别发布平台" in note for note in context.notes))

    def test_personal_title_replacement_is_not_global(self):
        self.assertNotIn("清华大学深圳国际研究生院", bootstrap.TITLE_REPLACEMENTS)

    def test_raw360_filter_requires_supported_configured_lens(self):
        self.assertIn("crop=iw/2:ih:0:0", native.raw360_lrf_filter(1080, 1920, 30, lens="left"))
        with self.assertRaises(native.ContractError):
            native.raw360_lrf_filter(1080, 1920, 30, lens="center")

    def test_runner_and_analysis_contracts_consume_audio_and_context(self):
        runner = (SCRIPTS / "bridge/mac_openclaw_runner.py").read_text(encoding="utf-8")
        analysis = (SCRIPTS / "run_analyze_project.py").read_text(encoding="utf-8")
        helper = (SCRIPTS / "pipeline/extract_audio.py").read_text(encoding="utf-8")
        self.assertIn("--audio", runner)
        self.assertIn("--transcript-provider", runner)
        self.assertIn("OPENCLAW_TRANSCRIPTION_PROVIDER", analysis)
        self.assertIn("audio_seconds_budget", helper)

    def _readme(self, text: str) -> Path:
        directory = Path(tempfile.mkdtemp())
        path = directory / "readme.md"
        from atomic_write import write_text_atomic
        write_text_atomic(path, text)
        self.addCleanup(lambda: directory.rmdir())
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        return directory


if __name__ == "__main__":
    unittest.main()

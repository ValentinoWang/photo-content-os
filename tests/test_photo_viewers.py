"""Tests for intake.photo_viewers registry, adapters, and photos_viewing integration."""
from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from intake import photo_viewers, photos_triage, photos_viewing
from media import stable_json_hash

MAIN_MD = SCRIPTS / "prompt-templates" / "photo-judge" / "v1.3.md"

FAKE_VIEWER_CLI = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    """Fake viewer CLI for ags/ccs/cdx tests: logs argv/env/cwd and writes 结果.json."""
    from __future__ import annotations

    import csv
    import json
    import os
    import sys
    import time
    from pathlib import Path

    from PIL import Image

    def _detect_color(rgb: tuple[int, int, int]) -> str:
        palette = {
            "红": (220, 38, 38),
            "蓝": (30, 90, 230),
            "绿": (28, 165, 65),
            "黄": (240, 205, 20),
            "紫": (148, 52, 202),
        }
        return min(palette.items(), key=lambda kv: sum((kv[1][i] - rgb[i]) ** 2 for i in range(3)))[0]

    def _detect_shape(img: Image.Image) -> str:
        w, h = img.size
        px = img.load()
        fg = [
            (x, y)
            for y in range(0, h, 4)
            for x in range(0, w, 4)
            if abs(px[x, y][0] - 245) + abs(px[x, y][1] - 245) + abs(px[x, y][2] - 245) > 45
        ]
        if not fg:
            return "圆"
        xs, ys = [p[0] for p in fg], [p[1] for p in fg]
        bw, bh = max(1, max(xs) - min(xs)), max(1, max(ys) - min(ys))
        ratio = (len(fg) * 16.0) / float(bw * bh)
        top_w = len({x for x, y in fg if y < min(ys) + bh * 0.2})
        bot_w = len({x for x, y in fg if y > max(ys) - bh * 0.2})
        if ratio > 0.90:
            return "方"
        if ratio > 0.65:
            return "圆"
        if bot_w > top_w * 2.5 and ratio > 0.42:
            return "三角"
        return "星"

    def _is_canary(img: Image.Image) -> bool:
        px = img.load()
        return abs(px[5, 5][0] - 245) < 12 and abs(px[5, 5][1] - 245) < 12 and abs(px[5, 5][2] - 245) < 12

    def main() -> int:
        cwd = Path.cwd()
        log_path = Path(os.environ["FAKE_VIEWER_LOG"])
        mode = os.environ.get("FAKE_VIEWER_MODE", "normal")
        calls = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else []
        calls.append({
            "argv": sys.argv[1:],
            "cwd": str(cwd),
            "home": os.environ.get("HOME"),
            "claudeConfigDir": os.environ.get("CLAUDE_CONFIG_DIR"),
            "codexHome": os.environ.get("CODEX_HOME"),
            "tool": os.environ.get("HARNESS_AGENT_TOOL"),
            "account": os.environ.get("HARNESS_AGENT_ACCOUNT"),
            "hasAnthropicKey": "ANTHROPIC_API_KEY" in os.environ,
            "hasOpenAiKey": "OPENAI_API_KEY" in os.environ,
            "codexFast": os.environ.get("CODEX_FAST"),
            "hasLocalMediaRoot": "LOCAL_MEDIA_ROOT" in os.environ,
        })
        log_path.write_text(json.dumps(calls, ensure_ascii=False, indent=2), encoding="utf-8")

        if mode == "timeout":
            time.sleep(10.0)
            return 0
        if mode == "standalone_ok":
            (cwd / "结果.json").write_text(json.dumps([{"ok": True}], ensure_ascii=False), encoding="utf-8")
            return 0
        if mode == "quota_exhausted":
            sys.stderr.write("429 rate limit exceeded\\n")
            return 1

        with (cwd / "清单.csv").open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))

        if mode == "bad_schema":
            (cwd / "结果.json").write_text(
                json.dumps([{"n": r["编号"]} for r in rows], ensure_ascii=False),
                encoding="utf-8",
            )
            return 0

        out = []
        for r in rows:
            code = r["编号"]
            with Image.open(cwd / "图" / f"{code}.jpg") as img:
                img.load()
                if _is_canary(img):
                    cname = _detect_color(img.getpixel((img.width // 2, img.height // 2)))
                    sname = _detect_shape(img)
                    if mode == "canary_wrong":
                        cname = "黑"
                    out.append({
                        "n": code,
                        "seen": f"{cname}色{sname}形",
                        "tier": "可能有用",
                        "score": 50,
                        "reason": "纯色测试图形",
                        "uncertain": False,
                        "flaw": "无",
                        "picture": "彩色测试图",
                    })
                else:
                    out.append({
                        "n": code,
                        "seen": "户外风景照",
                        "tier": "可能有用",
                        "score": 72,
                        "reason": "光线清楚画面自然",
                        "uncertain": False,
                        "flaw": "无",
                        "picture": "阳光草地小路",
                    })
        (cwd / "结果.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return 0

    if __name__ == "__main__":
        raise SystemExit(main())
    '''
)


def _make_sample_jpeg(seed: int = 1) -> bytes:
    img = Image.new("RGB", (800, 600), (40 + seed * 30, 90, 140))
    draw = ImageDraw.Draw(img)
    draw.rectangle([100, 100, 400, 400], fill=(220, 180, 60))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


class PhotoViewersTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.media_root = self.tmp / "media-root"
        self.media_root.mkdir(mode=0o700)
        self.temp_root = self.tmp / "viewing-temp"
        self.real_home = self.tmp / "fake-home"
        (self.real_home / ".agy-account4").mkdir(parents=True)
        (self.real_home / ".claude-account3").mkdir(parents=True)
        (self.real_home / ".codex-account2").mkdir(parents=True)
        self.fake_cli = self.tmp / "fake_viewer_cli.py"
        self.fake_cli.write_text(FAKE_VIEWER_CLI, encoding="utf-8")
        self.fake_cli.chmod(0o755)
        self.log_path = self.tmp / "viewer_log.json"
        self.batch_id = "batch-pv-01"
        self._write_batch(self.batch_id, count=2)

    def tearDown(self) -> None:
        self._td.cleanup()

    def _write_batch(self, batch_id: str, *, count: int = 2) -> Path:
        bdir = self.media_root / ".desk-state" / "photos-triage" / batch_id
        bdir.mkdir(parents=True, mode=0o700)
        items = []
        for idx in range(1, count + 1):
            pname = f"preview_{idx:04d}.jpg"
            (bdir / pname).write_bytes(_make_sample_jpeg(idx))
            items.append({
                "localIdentifier": f"PV-ASSET-{idx:03d}/L0/001",
                "creationDate": f"2026-12-28T09:{idx:02d}:00+08:00",
                "modificationDate": f"2026-12-28T09:{idx:02d}:00+08:00",
                "mediaType": "image",
                "isLivePhoto": False,
                "isScreenshot": False,
                "albumsReadable": True,
                "albums": ["日常"],
                "modelAllowed": True,
                "previewOk": True,
                "previewFilename": pname,
                "tripId": "trip-2026-12-28-01",
                "suggestedTier": "可能有用",
                "reasonCode": "",
                "reasonLabel": "",
                "detail": "",
                "keepAssetId": None,
            })
        doc = {
            "schema_version": photos_triage.BATCH_SCHEMA_VERSION,
            "batch_id": batch_id,
            "created_at": "2026-12-28T20:00:00+08:00",
            "since": "2026-12-28T00:00:00+00:00",
            "until": "2026-12-28T23:59:59+00:00",
            "limit": count,
            "exclude_albums": [],
            "excluded_count": 0,
            "model_name": "local",
            "previews_cleaned_at": None,
            "trips": [{"tripId": "trip-2026-12-28-01", "count": count}],
            "items": items,
        }
        (bdir / "batch.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        return bdir

    def test_registry_entries_frozen_and_resolve_rules(self) -> None:
        self.assertEqual(set(photo_viewers.VIEWERS.keys()), {"ags-4", "ccs-3", "cdx-2"})

        ags = photo_viewers.VIEWERS["ags-4"]
        ccs = photo_viewers.VIEWERS["ccs-3"]
        cdx = photo_viewers.VIEWERS["cdx-2"]

        self.assertEqual((ags.viewer_id, ags.tool, ags.account, ags.model, ags.enabled), ("ags-4", "ags", 4, "gemini-helium-high", True))
        self.assertEqual((ccs.viewer_id, ccs.tool, ccs.account, ccs.model, ccs.enabled), ("ccs-3", "ccs", 3, "claude-opus-5-6", False))
        self.assertEqual((cdx.viewer_id, cdx.tool, cdx.account, cdx.model, cdx.enabled), ("cdx-2", "cdx", 2, "gpt-6.3-astra", False))
        for spec in (ags, ccs, cdx):
            self.assertTrue(dataclasses.is_dataclass(spec))
            self.assertIsInstance(spec.authorization, str)
            self.assertTrue(spec.authorization.strip())
            with self.assertRaises(dataclasses.FrozenInstanceError):
                spec.enabled = True  # type: ignore[misc]
        with self.assertRaises(TypeError):
            photo_viewers.VIEWERS["ccs-3"] = dataclasses.replace(ccs, enabled=True)  # type: ignore[index]

        resolved_default, err_default = photo_viewers.resolve_viewer(None)
        self.assertIsNone(err_default)
        self.assertEqual(resolved_default, ags)

        resolved_ags, err_ags = photo_viewers.resolve_viewer("ags-4")
        self.assertIsNone(err_ags)
        self.assertEqual(resolved_ags, ags)

        for disabled_id in ("ccs-3", "cdx-2"):
            spec, err = photo_viewers.resolve_viewer(disabled_id)
            self.assertIsNone(spec)
            self.assertEqual(err, "viewer_not_authorized")

        for bad_id in ("", "  ", "unknown-1", 4):
            spec, err = photo_viewers.resolve_viewer(bad_id)  # type: ignore[arg-type]
            self.assertIsNone(spec)
            self.assertEqual(err, "invalid_argument")

    def test_disabled_viewers_blocked_before_opening_images_temp_dir_or_process(self) -> None:
        for disabled_id, expected_tool, expected_account, expected_model in (
            ("ccs-3", "ccs", 3, "claude-opus-5-6"),
            ("cdx-2", "cdx", 2, "gpt-6.3-astra"),
        ):
            with self.subTest(viewer_id=disabled_id):
                with (
                    mock.patch("intake.photos_viewing.Image.open", side_effect=AssertionError("must not open image")),
                    mock.patch("intake.photos_viewing._create_run_dir", side_effect=AssertionError("must not create temp dir")),
                    mock.patch("intake.photo_viewers.subprocess.Popen", side_effect=AssertionError("must not spawn process")),
                ):
                    res = photos_viewing.view_batch(
                        self.batch_id,
                        viewer_id=disabled_id,
                        media_root=self.media_root,
                        cli_command=[sys.executable, str(self.fake_cli)],
                        real_home=self.real_home,
                        temp_root=self.temp_root,
                    )
                self.assertFalse(res["ok"])
                self.assertEqual(res["code"], "viewer_not_authorized")
                self.assertIn("这家还没开放看照片", res["message"])
                self.assertEqual(res["viewer_id"], disabled_id)
                self.assertEqual(res["tool"], expected_tool)
                self.assertEqual(res["account"], expected_account)
                self.assertEqual(res["model_name"], expected_model)
                self.assertFalse(self.temp_root.exists())
                self.assertFalse(self.log_path.exists())

        # Direct run_in_dir also rejects disabled viewers without spawning.
        plain_dir = self.tmp / "plain-disabled"
        plain_dir.mkdir(mode=0o700)
        for disabled_id in ("ccs-3", "cdx-2"):
            with mock.patch("intake.photo_viewers.subprocess.Popen", side_effect=AssertionError("must not spawn")):
                err = photo_viewers.run_in_dir(
                    photo_viewers.VIEWERS[disabled_id],
                    plain_dir,
                    prompt="测试",
                    env=os.environ,
                    timeout_sec=5.0,
                    cli_command=[sys.executable, str(self.fake_cli)],
                )
            self.assertEqual(err, "viewer_not_authorized")

    def test_ags4_command_and_env_unchanged(self) -> None:
        ags = photo_viewers.VIEWERS["ags-4"]
        run_dir = self.tmp / "ags-run"
        run_dir.mkdir(mode=0o700)
        cmd = photo_viewers.build_command(
            ags,
            run_dir=run_dir,
            prompt=photos_viewing.CLI_PROMPT,
            timeout_sec=480.0,
        )
        self.assertEqual(
            cmd,
            [
                "agy",
                "-p",
                photos_viewing.CLI_PROMPT,
                "--model",
                "gemini-helium-high",
                "--output-format",
                "text",
                "--disable-slash-commands",
                "--dangerously-skip-permissions",
                "--print-timeout",
                "480s",
            ],
        )

        with mock.patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": "/should-not-leak"}, clear=False):
            env, err = photo_viewers.prepare_env(ags, self.real_home, use_agent_proxy=False)
        self.assertIsNone(err)
        assert env is not None
        self.assertNotIn("LOCAL_MEDIA_ROOT", env)
        self.assertEqual(env["HOME"], str(self.real_home / ".agy-account4"))
        self.assertEqual(env["HARNESS_AGENT_TOOL"], "ags")
        self.assertEqual(env["HARNESS_AGENT_ACCOUNT"], "4")
        self.assertEqual(env["BROWSER"], "true")
        self.assertEqual(env["FREEFALL_OFF"], "1")
        self.assertTrue(env["PATH"].startswith(str(photo_viewers._no_browser_dir()) + os.pathsep))

    def test_ccs_and_cdx_commands_envs_and_pay_key_stripping(self) -> None:
        ccs = photo_viewers.VIEWERS["ccs-3"]
        cdx = photo_viewers.VIEWERS["cdx-2"]
        run_dir = self.tmp / "adapter-run"
        run_dir.mkdir(mode=0o700)

        ccs_cmd = photo_viewers.build_command(ccs, run_dir=run_dir, prompt="看图", timeout_sec=120.0)
        self.assertEqual(ccs_cmd[:2], ["claude", "-p"])
        self.assertIn("--model", ccs_cmd)
        self.assertEqual(ccs_cmd[ccs_cmd.index("--model") + 1], "claude-opus-5-6")
        self.assertIn("--no-session-persistence", ccs_cmd)
        self.assertIn("--strict-mcp-config", ccs_cmd)

        cdx_cmd = photo_viewers.build_command(cdx, run_dir=run_dir, prompt="看图", timeout_sec=120.0)
        self.assertEqual(cdx_cmd[:2], ["codex", "exec"])
        self.assertIn("--ephemeral", cdx_cmd)
        self.assertIn("--skip-git-repo-check", cdx_cmd)
        self.assertIn("--model", cdx_cmd)
        self.assertEqual(cdx_cmd[cdx_cmd.index("--model") + 1], "gpt-6.3-astra")
        self.assertIn("-C", cdx_cmd)
        self.assertEqual(cdx_cmd[cdx_cmd.index("-C") + 1], str(run_dir))
        # 本机 codex 包装脚本见到 service_tier 就拒绝启动，常速只能靠 CODEX_FAST=0。
        self.assertNotIn("service_tier", " ".join(cdx_cmd))
        self.assertIn('web_search="disabled"', cdx_cmd)
        self.assertIn('sandbox_mode="workspace-write"', cdx_cmd)
        self.assertIn(f"sandbox_workspace_write.writable_roots={json.dumps([str(run_dir)])}", cdx_cmd)
        self.assertIn("sandbox_workspace_write.network_access=false", cdx_cmd)
        self.assertIn("sandbox_workspace_write.exclude_tmpdir_env_var=true", cdx_cmd)
        self.assertIn("sandbox_workspace_write.exclude_slash_tmp=true", cdx_cmd)

        # Disabled agy file must NOT affect ccs or cdx.
        disabled_file = self.real_home / ".config" / "claude-accounts" / "agy-disabled.txt"
        disabled_file.parent.mkdir(parents=True)
        disabled_file.write_text("2 3 4\n", encoding="utf-8")

        dirty_env = {
            "LOCAL_MEDIA_ROOT": "/secret/media",
            "CLAUDECODE": "1",
            "CODEX_FAST": "1",
            "CODEX_FAST_REASON": "test",
            "ANTHROPIC_API_KEY": "sk-ant-secret",
            "ANTHROPIC_AUTH_TOKEN": "tok-secret",
            "OPENAI_API_KEY": "sk-openai-secret",
            "CODEX_API_KEY": "sk-codex-secret",
            "GEMINI_API_KEY": "gem-secret",
            "GOOGLE_API_KEY": "goog-secret",
        }
        with mock.patch.dict(os.environ, dirty_env, clear=False):
            ccs_env, ccs_err = photo_viewers.prepare_env(ccs, self.real_home, use_agent_proxy=False)
            cdx_env, cdx_err = photo_viewers.prepare_env(cdx, self.real_home, use_agent_proxy=False)

        self.assertIsNone(ccs_err)
        assert ccs_env is not None
        self.assertEqual(ccs_env["CLAUDE_CONFIG_DIR"], str(self.real_home / ".claude-account3"))
        self.assertEqual(ccs_env["HARNESS_AGENT_TOOL"], "ccs")
        self.assertEqual(ccs_env["HARNESS_AGENT_ACCOUNT"], "3")
        for key in ("LOCAL_MEDIA_ROOT", "CLAUDECODE", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
            self.assertNotIn(key, ccs_env)

        self.assertIsNone(cdx_err)
        assert cdx_env is not None
        self.assertEqual(cdx_env["CODEX_HOME"], str(self.real_home / ".codex-account2"))
        self.assertEqual(cdx_env["HARNESS_AGENT_TOOL"], "cdx")
        self.assertEqual(cdx_env["HARNESS_AGENT_ACCOUNT"], "2")
        self.assertEqual(cdx_env["CODEX_FAST"], "0")
        for key in ("LOCAL_MEDIA_ROOT", "CODEX_FAST_REASON", "OPENAI_API_KEY", "CODEX_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
            self.assertNotIn(key, cdx_env)

        # Missing account dir -> not_logged_in for ccs and cdx.
        empty_home = self.tmp / "empty-home"
        empty_home.mkdir()
        self.assertEqual(photo_viewers.prepare_env(ccs, empty_home, use_agent_proxy=False), (None, "not_logged_in"))
        self.assertEqual(photo_viewers.prepare_env(cdx, empty_home, use_agent_proxy=False), (None, "not_logged_in"))

    def test_run_in_dir_standalone_for_all_three_adapters_and_timeout(self) -> None:
        for base_id in ("ags-4", "ccs-3", "cdx-2"):
            with self.subTest(viewer_id=base_id):
                spec = dataclasses.replace(photo_viewers.VIEWERS[base_id], enabled=True)
                work_dir = self.tmp / f"standalone-{base_id}"
                work_dir.mkdir(mode=0o700)
                (work_dir / "任务.md").write_text("独立目录看图说明", encoding="utf-8")
                self.log_path.unlink(missing_ok=True)
                env, env_err = photo_viewers.prepare_env(spec, self.real_home, use_agent_proxy=False)
                self.assertIsNone(env_err)
                assert env is not None
                env["FAKE_VIEWER_LOG"] = str(self.log_path)
                env["FAKE_VIEWER_MODE"] = "standalone_ok"

                err = photo_viewers.run_in_dir(
                    spec,
                    work_dir,
                    prompt="请看当前目录",
                    env=env,
                    timeout_sec=10.0,
                    cli_command=[sys.executable, str(self.fake_cli)],
                )
                self.assertIsNone(err)
                # Result file remains in work_dir for caller to parse.
                self.assertEqual(json.loads((work_dir / "结果.json").read_text(encoding="utf-8")), [{"ok": True}])
                calls = json.loads(self.log_path.read_text(encoding="utf-8"))
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0]["cwd"], str(work_dir))
                self.assertEqual(calls[0]["tool"], spec.tool)
                self.assertEqual(calls[0]["account"], str(spec.account))

                # Timeout stops promptly.
                env["FAKE_VIEWER_MODE"] = "timeout"
                t_err = photo_viewers.run_in_dir(
                    spec,
                    work_dir,
                    prompt="请看当前目录",
                    env=env,
                    timeout_sec=0.4,
                    cli_command=[sys.executable, str(self.fake_cli)],
                )
                self.assertEqual(t_err, "timeout")

    def test_ccs_and_cdx_go_through_same_strict_parsing_and_canary_checks(self) -> None:
        for base_id in ("ccs-3", "cdx-2"):
            enabled_spec = dataclasses.replace(photo_viewers.VIEWERS[base_id], enabled=True)
            patched = dict(photo_viewers.VIEWERS)
            patched[base_id] = enabled_spec
            with mock.patch.object(photo_viewers, "VIEWERS", patched):
                # 1) Normal pass succeeds and records viewerId/tool in run.json, id-map.json, return value.
                bid_ok = f"batch-ok-{base_id}"
                bdir_ok = self._write_batch(bid_ok, count=2)
                self.log_path.unlink(missing_ok=True)
                with mock.patch.dict(
                    os.environ,
                    {
                        "FAKE_VIEWER_LOG": str(self.log_path),
                        "FAKE_VIEWER_MODE": "normal",
                        "ANTHROPIC_API_KEY": "must-strip",
                        "OPENAI_API_KEY": "must-strip",
                        "CODEX_FAST": "1",
                    },
                ):
                    res = photos_viewing.view_batch(
                        bid_ok,
                        viewer_id=base_id,
                        media_root=self.media_root,
                        timeout_sec=10.0,
                        cli_command=[sys.executable, str(self.fake_cli)],
                        real_home=self.real_home,
                        temp_root=self.temp_root,
                        rng=random.Random(7),
                    )
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["viewer_id"], base_id)
                self.assertEqual(res["tool"], enabled_spec.tool)
                self.assertEqual(res["account"], enabled_spec.account)
                self.assertEqual(res["model_name"], enabled_spec.model)
                run_doc = json.loads((bdir_ok / "viewing" / "run.json").read_text(encoding="utf-8"))
                self.assertEqual(run_doc["viewerId"], base_id)
                self.assertEqual(run_doc["tool"], enabled_spec.tool)
                id_map_doc = json.loads((bdir_ok / "viewing" / "id-map.json").read_text(encoding="utf-8"))
                self.assertEqual(id_map_doc["viewerId"], base_id)
                self.assertEqual(id_map_doc["tool"], enabled_spec.tool)
                calls = json.loads(self.log_path.read_text(encoding="utf-8"))
                self.assertEqual(len(calls), 1)
                self.assertFalse(calls[0]["hasAnthropicKey"])
                self.assertFalse(calls[0]["hasOpenAiKey"])
                self.assertFalse(calls[0]["hasLocalMediaRoot"])
                if enabled_spec.tool == "ccs":
                    self.assertEqual(calls[0]["claudeConfigDir"], str(self.real_home / ".claude-account3"))
                else:
                    self.assertEqual(calls[0]["codexHome"], str(self.real_home / ".codex-account2"))
                    self.assertEqual(calls[0]["codexFast"], "0")

                # 2) Canary failure & schema failure rejected by same strict checks without fallback.
                for fail_mode, expected_code in (("canary_wrong", "canary_failed"), ("bad_schema", "output_schema_invalid"), ("quota_exhausted", "quota_exhausted")):
                    bid_f = f"batch-{base_id}-{fail_mode}"
                    self._write_batch(bid_f, count=2)
                    self.log_path.unlink(missing_ok=True)
                    with mock.patch.dict(os.environ, {"FAKE_VIEWER_LOG": str(self.log_path), "FAKE_VIEWER_MODE": fail_mode}):
                        res_f = photos_viewing.view_batch(
                            bid_f,
                            viewer_id=base_id,
                            media_root=self.media_root,
                            timeout_sec=10.0,
                            cli_command=[sys.executable, str(self.fake_cli)],
                            real_home=self.real_home,
                            temp_root=self.temp_root,
                            rng=random.Random(7),
                        )
                    self.assertFalse(res_f["ok"])
                    self.assertEqual(res_f["code"], expected_code)
                    self.assertEqual(res_f["viewer_id"], base_id)
                    self.assertEqual(res_f["tool"], enabled_spec.tool)
                    # Every call stayed on the requested tool, never fell back.
                    calls_f = json.loads(self.log_path.read_text(encoding="utf-8"))
                    self.assertTrue(all(c["tool"] == enabled_spec.tool for c in calls_f))

    def test_legacy_progress_without_viewer_id_resumes_for_ags4_only(self) -> None:
        batch_id = "batch-legacy-resume"
        bdir = self._write_batch(batch_id, count=2)
        vdir = bdir / "viewing"
        vdir.mkdir(parents=True, mode=0o700)

        prompt_sha = hashlib.sha256(MAIN_MD.read_bytes()).hexdigest()
        legacy_run = {
            "schemaVersion": 1,
            "batchId": batch_id,
            "promptVersion": "v1.3",
            "promptSha256": prompt_sha,
            "rules": [],
            "rulesSha256": stable_json_hash([]),
            "account": 4,
            "modelName": "gemini-helium-high",
            "startedAt": "2026-12-30T10:00:00+00:00",
        }
        run_hash = stable_json_hash(legacy_run)
        legacy_progress = {
            "schemaVersion": photos_viewing.PROGRESS_SCHEMA_VERSION,
            "runSha256": run_hash,
            "batchId": batch_id,
            "account": 4,
            "modelName": "gemini-helium-high",
            "eligibleIds": ["PV-ASSET-001/L0/001", "PV-ASSET-002/L0/001"],
            "mainChunks": [["PV-ASSET-001/L0/001"], ["PV-ASSET-002/L0/001"]],
            "mainChunksDone": 1,
            "mainOpinions": {
                "PV-ASSET-001/L0/001": {
                    "flaw": "无",
                    "picture": "草地小路",
                    "tier": "可能有用",
                    "score": 70,
                    "reason": "画面清楚",
                    "uncertain": False,
                    "seen": "户外草地",
                    "confidence": "high",
                }
            },
            "mainIdMap": {"1:001": "PV-ASSET-001/L0/001"},
            "simPlanned": True,
            "simGroups": [],
            "simChunks": [],
            "simChunksDone": 0,
            "simFacts": {},
            "simIdMap": {},
            "recheckPlanned": False,
            "recheckMainCandidates": [],
            "recheckMainDistractors": [],
            "recheckMainChunks": [],
            "recheckMainChunksDone": 0,
            "recheckMainOpinions": {},
            "recheckMainIdMap": {},
            "recheckSimGroups": [],
            "recheckSimYieldIds": [],
            "recheckSimDistractorIds": [],
            "recheckSimChunks": [],
            "recheckSimChunksDone": 0,
            "recheckSimFacts": {},
            "recheckSimIdMap": {},
        }
        (vdir / "run.json").write_text(json.dumps(legacy_run, ensure_ascii=False), encoding="utf-8")
        (vdir / "progress.json").write_text(json.dumps(legacy_progress, ensure_ascii=False), encoding="utf-8")

        # 1) Legacy progress with mismatched model fails closed.
        bad_prog = dict(legacy_progress, modelName="other-model")
        (vdir / "progress.json").write_text(json.dumps(bad_prog, ensure_ascii=False), encoding="utf-8")
        with mock.patch.dict(os.environ, {"FAKE_VIEWER_LOG": str(self.log_path), "FAKE_VIEWER_MODE": "normal"}):
            res_bad = photos_viewing.view_batch(
                batch_id,
                media_root=self.media_root,
                cli_command=[sys.executable, str(self.fake_cli)],
                real_home=self.real_home,
                temp_root=self.temp_root,
                rng=random.Random(1),
            )
        self.assertFalse(res_bad["ok"])
        self.assertEqual(res_bad["code"], "viewing_progress_unreadable")
        self.assertFalse(self.log_path.exists())

        # 2) Restored legacy progress cannot be resumed by another viewer (ccs-3).
        (vdir / "progress.json").write_text(json.dumps(legacy_progress, ensure_ascii=False), encoding="utf-8")
        patched = dict(photo_viewers.VIEWERS)
        patched["ccs-3"] = dataclasses.replace(photo_viewers.VIEWERS["ccs-3"], enabled=True)
        with mock.patch.object(photo_viewers, "VIEWERS", patched):
            with mock.patch.dict(os.environ, {"FAKE_VIEWER_LOG": str(self.log_path), "FAKE_VIEWER_MODE": "normal"}):
                res_other = photos_viewing.view_batch(
                    batch_id,
                    viewer_id="ccs-3",
                    media_root=self.media_root,
                    cli_command=[sys.executable, str(self.fake_cli)],
                    real_home=self.real_home,
                    temp_root=self.temp_root,
                    rng=random.Random(1),
                )
        self.assertFalse(res_other["ok"])
        self.assertEqual(res_other["code"], "viewing_progress_unreadable")
        self.assertFalse(self.log_path.exists())

        # 3) Legacy progress resumes cleanly on ags-4, running only chunk 2.
        with mock.patch.dict(os.environ, {"FAKE_VIEWER_LOG": str(self.log_path), "FAKE_VIEWER_MODE": "normal"}):
            res_ok = photos_viewing.view_batch(
                batch_id,
                media_root=self.media_root,
                cli_command=[sys.executable, str(self.fake_cli)],
                real_home=self.real_home,
                temp_root=self.temp_root,
                rng=random.Random(1),
            )
        self.assertTrue(res_ok["ok"], res_ok)
        self.assertEqual(res_ok["viewer_id"], "ags-4")
        self.assertEqual(res_ok["tool"], "ags")
        calls = json.loads(self.log_path.read_text(encoding="utf-8"))
        self.assertEqual(len(calls), 1)
        self.assertFalse((vdir / "progress.json").exists())

    def test_untested_adapters_documented(self) -> None:
        src = (SCRIPTS / "intake" / "photo_viewers.py").read_text(encoding="utf-8")
        readme = (SCRIPTS / "README.md").read_text(encoding="utf-8")
        self.assertIn("没有实测过", src)
        self.assertIn("没有实测过", readme)

    def test_all_three_adapters_strip_all_pay_per_use_and_suffix_env_vars(self) -> None:
        dirty_env = {
            "ANTHROPIC_API_KEY": "sk-ant-1",
            "ANTHROPIC_AUTH_TOKEN": "tok-ant-1",
            "ANTHROPIC_BASE_URL": "https://relay.example/ant",
            "OPENAI_API_KEY": "sk-oa-1",
            "OPENAI_BASE_URL": "https://relay.example/oa",
            "OPENAI_ORG_ID": "org-1",
            "OPENAI_PROJECT": "proj-1",
            "CODEX_API_KEY": "sk-cdx-1",
            "GEMINI_API_KEY": "sk-gem-1",
            "GOOGLE_API_KEY": "sk-goog-1",
            "HARNESS_API_KEY": "sk-harness-1",
            "HARNESS_RELAY_API_KEY": "sk-relay-1",
            "CUSTOM_VENDOR_API_KEY": "sk-custom-1",
            "THIRD_PARTY_AUTH_TOKEN": "tok-custom-1",
            "ANY_PROVIDER_BASE_URL": "https://override.example/v1",
            "lowercase_api_key": "sk-lower-1",
            "SAFE_NON_SECRET_FLAG": "keep-me",
        }
        for viewer_id in ("ags-4", "ccs-3", "cdx-2"):
            with self.subTest(viewer_id=viewer_id):
                spec = photo_viewers.VIEWERS[viewer_id]
                with mock.patch.dict(os.environ, dirty_env, clear=False):
                    env, err = photo_viewers.prepare_env(spec, self.real_home, use_agent_proxy=False)
                self.assertIsNone(err)
                assert env is not None
                for forbidden_key in (
                    "ANTHROPIC_API_KEY",
                    "ANTHROPIC_AUTH_TOKEN",
                    "ANTHROPIC_BASE_URL",
                    "OPENAI_API_KEY",
                    "OPENAI_BASE_URL",
                    "OPENAI_ORG_ID",
                    "OPENAI_PROJECT",
                    "CODEX_API_KEY",
                    "GEMINI_API_KEY",
                    "GOOGLE_API_KEY",
                    "HARNESS_API_KEY",
                    "HARNESS_RELAY_API_KEY",
                    "CUSTOM_VENDOR_API_KEY",
                    "THIRD_PARTY_AUTH_TOKEN",
                    "ANY_PROVIDER_BASE_URL",
                    "lowercase_api_key",
                ):
                    self.assertNotIn(forbidden_key, env, f"{viewer_id} leaked {forbidden_key}")
                self.assertEqual(env.get("SAFE_NON_SECRET_FLAG"), "keep-me")
                if viewer_id == "ags-4":
                    self.assertEqual(env["HOME"], str(self.real_home / ".agy-account4"))
                    self.assertEqual(env["FREEFALL_OFF"], "1")

    def test_disabled_accounts_file_be11_unreadable_corrupt_symlink_stops_closed(self) -> None:
        ags = photo_viewers.VIEWERS["ags-4"]
        disabled_file = self.real_home / ".config" / "claude-accounts" / "agy-disabled.txt"
        disabled_file.parent.mkdir(parents=True, exist_ok=True)

        # 1) Truly absent file -> allowed.
        self.assertFalse(disabled_file.exists())
        env_ok, err_ok = photo_viewers.prepare_env(ags, self.real_home, use_agent_proxy=False)
        self.assertIsNone(err_ok)
        self.assertIsNotNone(env_ok)

        # 2) Valid file without 4 -> allowed; with 4 -> account_disabled.
        disabled_file.write_text("# comment\n1 2\n", encoding="utf-8")
        env_ok2, err_ok2 = photo_viewers.prepare_env(ags, self.real_home, use_agent_proxy=False)
        self.assertIsNone(err_ok2)
        self.assertIsNotNone(env_ok2)
        disabled_file.write_text("4 # disabled\n", encoding="utf-8")
        self.assertEqual(photo_viewers.prepare_env(ags, self.real_home, use_agent_proxy=False), (None, "account_disabled"))

        # 3) Corrupt text / non-UTF8 / symlink / directory / read OSError -> account_status_unreadable.
        for label, setup_fn in (
            ("corrupt_token", lambda p: p.write_text("4 four\n", encoding="utf-8")),
            ("zero_account", lambda p: p.write_text("0\n", encoding="utf-8")),
            ("invalid_utf8", lambda p: p.write_bytes(b"\xff\xfe\xfd")),
            ("directory", lambda p: p.mkdir()),
        ):
            with self.subTest(case=label):
                if disabled_file.is_symlink() or disabled_file.is_file():
                    disabled_file.unlink()
                elif disabled_file.is_dir():
                    disabled_file.rmdir()
                setup_fn(disabled_file)
                self.assertEqual(
                    photo_viewers.prepare_env(ags, self.real_home, use_agent_proxy=False),
                    (None, "account_status_unreadable"),
                )

        # Symlink case
        if disabled_file.is_dir():
            disabled_file.rmdir()
        else:
            disabled_file.unlink(missing_ok=True)
        sym_target = self.tmp / "disabled-target.txt"
        sym_target.write_text("1\n", encoding="utf-8")
        disabled_file.symlink_to(sym_target)
        self.assertEqual(
            photo_viewers.prepare_env(ags, self.real_home, use_agent_proxy=False),
            (None, "account_status_unreadable"),
        )
        disabled_file.unlink()

        # Permission / I/O error on disabled_file read_bytes -> account_status_unreadable and view_batch stops without calling CLI.
        disabled_file.write_text("1\n", encoding="utf-8")
        orig_read_bytes = Path.read_bytes

        def _deny_disabled(path_obj: Path) -> bytes:
            if path_obj == disabled_file:
                raise PermissionError("denied")
            return orig_read_bytes(path_obj)

        with mock.patch.object(Path, "read_bytes", autospec=True, side_effect=_deny_disabled):
            res = photos_viewing.view_batch(
                self.batch_id,
                media_root=self.media_root,
                cli_command=[sys.executable, str(self.fake_cli)],
                real_home=self.real_home,
                temp_root=self.temp_root,
            )
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "account_status_unreadable")
        self.assertFalse(self.log_path.exists())


if __name__ == "__main__":
    unittest.main()

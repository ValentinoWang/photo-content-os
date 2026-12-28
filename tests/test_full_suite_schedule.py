"""Existing renderer scheduling tests do not exercise the CI adapter or its receipts."""
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tarfile
import zipfile
from unittest.mock import Mock

import pytest
import yaml

from scripts.atomic_write import atomic_write_bytes, atomic_write_stream, atomic_write_text
from scripts.tooling import full_suite as suite

SHA = "a" * 40
ROOT = suite.ROOT
GREEN = '<testsuites><testsuite><testcase name="ok"/></testsuite></testsuites>'


def test_registration_and_manual_workflows():
    config = yaml.safe_load((ROOT / ".harness/overlays/project-harness-adapter.yaml").read_text())
    commands = config["full_suite"]
    assert commands["interval_hours"] == 6
    for key, action in (("start_cmd", "start {commit}"), ("publish", "publish {commit}"),
                        ("collect", "collect"), ("status", "status")):
        assert commands[key] == f"python3 scripts/tooling/full_suite.py photo {action}"
    for file in ("ci.yml", "review-capabilities.yml"):
        workflow = ROOT / ".github/workflows" / file
        data = yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)
        assert list(data["on"]) == ["workflow_dispatch"]
        assert data["jobs"]


def test_timer_only_previews(tmp_path):
    proc = subprocess.run([sys.executable, ROOT / "scripts/tooling/install_full_suite_timer.py"],
                          cwd=tmp_path, env=dict(os.environ, HOME=str(tmp_path)), check=True,
                          capture_output=True, timeout=15)
    path, xml = proc.stdout.split(b"\n", 1)
    config = plistlib.loads(xml)
    assert path.decode() == str(tmp_path / "Library/LaunchAgents" / (config["Label"] + ".plist"))
    assert config["WorkingDirectory"] == str(ROOT)
    assert config["ProgramArguments"][1:] == ["scripts/tooling/full_suite.py", "photo", "tick"]
    assert config["StartCalendarInterval"] == [{"Minute": 0}, {"Minute": 30}]
    assert not list(tmp_path.iterdir())


def test_engine_collects_only_new_head(tmp_path, monkeypatch):
    # Exercise Schedule's real slot and lock handling, with a fake ref, clock and worker.
    core = Path(os.environ.get("HARNESS_CORE", suite.HARNESS / "Core"))
    path = core / "skills/remote-dev-box/scripts/scheduled_suite.py"
    if not path.is_file():
        pytest.skip("Harness scheduler is supplied by rbox")
    spec = importlib.util.spec_from_file_location("scheduled_suite", path)
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    monkeypatch.setitem(sys.modules, "scheduled_suite", engine)
    monkeypatch.setattr(suite, "STATE", tmp_path)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    at = datetime(2026, 12, 24, 6, tzinfo=timezone.utc)
    monkeypatch.setattr(engine, "now", lambda: at)
    current = SHA

    def fake_head(self, fetch=False):
        assert self.ref == "origin/dev" and fetch
        assert self.prepare is suite.prepare and self.result is suite.result
        return current

    monkeypatch.setattr(engine.Schedule, "head", fake_head)
    start = Mock()
    monkeypatch.setattr(engine.subprocess, "Popen", start)
    state = tmp_path / "photo.json"
    engine.save(state, dict(commit=SHA, started_at=at.replace(hour=0).isoformat(), state="completed"))
    suite._main(["photo", "tick"])
    start.assert_not_called()
    current = "b" * 40
    suite._main(["photo", "tick"])
    suite._main(["photo", "collect"])
    start.assert_called_once()
    assert start.call_args.args[0][2:5] == ["photo", "worker", current]
    assert engine.read(state)["state"] == "running"


def _wheel_cache(tmp_path, monkeypatch):
    cache = tmp_path / "wheels"
    cache.mkdir()
    monkeypatch.setattr(suite, "WHEELS", cache)
    old = cache / "mediapilot-9.0-py3-none-any.whl"
    atomic_write_bytes(old, b"older")
    os.utime(old, (1, 1))
    wheel = cache / "mediapilot-0.3.0-py3-none-any.whl"
    info = "mediapilot-0.3.0.dist-info"
    with atomic_write_stream(wheel, binary=True) as stream, zipfile.ZipFile(stream, "w") as z:
        z.writestr("mediapilot/__init__.py", "fixture = True")
        z.writestr(f"{info}/METADATA", "Metadata-Version: 2.1\nName: mediapilot\nVersion: 0.3.0\n")
        z.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        z.writestr(f"{info}/RECORD", "".join(f"{name},,\n" for name in [*z.namelist(), f"{info}/RECORD"]))
    return wheel


def test_missing_wheel_stops_before_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr(suite, "WHEELS", tmp_path)
    with pytest.raises(ValueError, match="找不到策划台安装包"):
        suite.prepare(tmp_path, SHA)
    assert not (tmp_path / "run.sh").exists()


def test_prepare_uses_only_committed_inputs(tmp_path, monkeypatch):
    wheel = _wheel_cache(tmp_path, monkeypatch)
    repo, stage = tmp_path / "repo", tmp_path / "stage"
    repo.mkdir()
    stage.mkdir()

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, timeout=15).decode().strip()

    git("init", "-q", "--template=")
    blocked = ["private/x", "dir/private/y", ".env", "dir/.env.local", "secret.key",
               "dir/id.p12", "token.pem", "camera.mov", "dir/secret.KEY", "auth.json",
               "docs/unregistered.png", "agents-results/2026-12-26/card/shot.png"]
    checker = [suite.CHECKER, "tools/console/atomic_io.py",
               "Core/skills/ui-copy-quality/assets/ui-copy-lexicon.default.json",
               "Core/skills/ui-copy-quality/references/placeholder-entities.json"]
    worker = """import hashlib, os, sys
from pathlib import Path
import mediapilot
assert mediapilot.fixture and Path(sys.prefix).resolve() == Path(".venv").resolve()
wheel = Path(os.environ["P1A_AGENT_WHEEL"])
assert wheel.is_absolute() and hashlib.sha256(wheel.read_bytes()).hexdigest() == os.environ["P1A_AGENT_WHEEL_SHA256"]
print("worker", *sys.argv[1:])
"""
    for name in blocked + checker + ["requirements-dev.txt", "scripts/tooling/full_suite.py"]:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, worker if name.endswith("full_suite.py") else "committed")
    (repo / "scripts/repository-safety-media-allowlist.json").write_text('{"files":{}}')
    git("add", "-f", ".")
    git("-c", "user.name=CI", "-c", "user.email=ci@localhost", "commit", "-qm", "snapshot")
    sha = git("rev-parse", "HEAD")
    (repo / "requirements-dev.txt").write_text("changed")
    (repo / "untracked").touch()
    monkeypatch.setattr(suite, "ROOT", repo)
    monkeypatch.setattr(suite, "HARNESS", repo)
    suite.prepare(stage, sha)
    assert (stage / "requirements-dev.txt").read_text() == "committed"
    with tarfile.open(stage / "source.tar.gz") as source:
        assert not set(source.getnames()).intersection(blocked + ["untracked"])
        assert source.extractfile("scripts/tooling/full_suite.py").read() == worker.encode()
    unregistered_lines = (stage / "unregistered-media.txt").read_text(encoding="utf-8").splitlines()
    assert unregistered_lines == [
        "agents-results/2026-12-26/card/shot.png",
        "camera.mov",
        "docs/unregistered.png",
    ]
    with tarfile.open(stage / "checker.tar.gz") as tools:
        assert {p.name for p in tools if p.isfile()} == set(checker)
    assert git("-C", str(stage), "rev-parse", "--show-toplevel") == str(stage.resolve())
    subprocess.run(["bash", "-n", stage / "run.sh"], check=True, timeout=10)
    run_sh = (stage / "run.sh").read_text()
    assert "git update-ref refs/remotes/origin/main HEAD" in run_sh
    assert "musicdl==" in run_sh
    staged, = stage.glob("*.whl")
    assert staged.name == wheel.name and staged.read_bytes() == wheel.read_bytes()
    assert hashlib.sha256(wheel.read_bytes()).hexdigest() in run_sh
    if sys.platform.startswith("linux"):  # The generated runner uses GNU cp, timeout and sha256sum.
        _exercise_worker(stage, staged, wheel, sha)


def _exercise_worker(stage, staged, wheel, sha):
    command = ["bash", "run.sh", sha]
    atomic_write_bytes(staged, b"tampered")
    failed = subprocess.run(command, cwd=stage, capture_output=True, text=True, timeout=10)
    assert failed.returncode == 96 and "SHA256" in failed.stderr
    assert not (stage / "source").exists()

    atomic_write_bytes(staged, wheel.read_bytes())
    shared = stage.parent / "shared"
    subprocess.run([sys.executable, "-m", "venv", shared], check=True, timeout=60)
    (stage / ".venv").symlink_to(shared, target_is_directory=True)
    result = subprocess.run(command, cwd=stage, capture_output=True, text=True, timeout=60,
                            env=dict(os.environ, UV_OFFLINE="1", PIP_NO_INDEX="1"))
    assert result.returncode == 0, result.stderr
    assert f"worker --remote {sha}" in result.stdout
    assert not (stage / "source/.venv").samefile(shared)
    assert not list(shared.glob("lib/python*/site-packages/mediapilot*"))


def _receipt(folder, xml=GREEN, **codes):
    steps = [dict(name=name, exit_code=codes.get(name, 0), tail="log") for name in (*suite.CHECKS, "media")]
    (folder / "steps.json").write_text(json.dumps(dict(commit=SHA, steps=steps)))
    (folder / "finished_at").write_text("2026-12-24T06:10:00+08:00")
    if xml is not None:
        (folder / "junit.xml").write_text(xml)


def test_steps_continue_after_failure_report_real_exit_and_nodeids(tmp_path, monkeypatch):
    xml = """<testsuite failures="1" errors="1" skipped="1">
      <testcase name="ok"/><testcase name="skip"><skipped/></testcase>
      <testcase classname="tests.test_api.Case" file="tests/test_api.py" name="test_one[1]">
        <failure message="failed assertion">trace</failure></testcase>
      <testcase classname="tests.test_jobs" name="test_two">
        <error message="failed on setup with fixture"/></testcase></testsuite>"""
    out = tmp_path / "output"
    out.mkdir()
    (out / "junit.xml").write_text(xml)
    (tmp_path / "unregistered-media.txt").write_text("", encoding="utf-8")
    assert set(suite.CHECKS) >= {"compile", "pytest", "outline", "review", "safety", "demo", "runtime", "music"}
    assert "--skip-obsidian-sync" in suite.CHECKS["outline"]
    assert "tests" in suite.CHECKS["pytest"]
    commands = {name: [sys.executable, "-c", f"print('end {name}'); exit({rc})"]
                for name, rc in (("compile", 7), ("pytest", 1), ("music", 0))}
    monkeypatch.setattr(suite, "CHECKS", commands)
    suite._run_checks(out, SHA)
    result = suite.result(out, SHA)
    assert result["state"] == "completed"
    assert [row["exit_code"] for row in result["steps"]] == [7, 1, 0, 0]
    assert result["steps"][2]["tail"] == "end music"
    assert result["steps"][-1]["name"] == "media"
    assert (result["passed"], result["failed"], result["skipped"]) == (3, 3, 1)
    assert [row["nodeid"] for row in result["failures"]] == [
        "tests/test_api.py::Case::test_one[1]", "tests/test_jobs.py::test_two", "qa::compile"]
    assert result["failures"][1]["phase"] == "setup"

    green_out = tmp_path / "with_media" / "output"
    green_out.mkdir(parents=True)
    (green_out / "junit.xml").write_text(GREEN, encoding="utf-8")
    unregistered = [f"docs/shot-{idx:02d}.png" for idx in range(12)]
    (green_out.parent / "unregistered-media.txt").write_text(
        "".join(f"{item}\n" for item in unregistered), encoding="utf-8"
    )
    ok_commands = {name: [sys.executable, "-c", "exit(0)"] for name in ("compile", "pytest", "music")}
    monkeypatch.setattr(suite, "CHECKS", ok_commands)
    suite._run_checks(green_out, SHA)
    media_failed = suite.result(green_out, SHA)
    assert media_failed["state"] == "completed"
    media_step = media_failed["steps"][-1]
    assert media_step["name"] == "media" and media_step["exit_code"] == 1
    assert all(item in media_step["tail"] for item in unregistered[:10])
    assert unregistered[10] not in media_step["tail"]
    assert "12" in media_step["tail"]
    assert media_failed["failed"] == 1
    assert [row["nodeid"] for row in media_failed["failures"]] == ["qa::media"]

    missing_out = tmp_path / "missing_media" / "output"
    missing_out.mkdir(parents=True)
    (missing_out / "junit.xml").write_text(GREEN, encoding="utf-8")
    suite._run_checks(missing_out, SHA)
    media_missing = suite.result(missing_out, SHA)
    assert media_missing["state"] == "completed"
    missing_step = media_missing["steps"][-1]
    assert missing_step["name"] == "media" and missing_step["exit_code"] == 1
    assert "读不到" in missing_step["tail"]
    assert media_missing["failed"] == 1
    assert [row["nodeid"] for row in media_missing["failures"]] == ["qa::media"]


@pytest.mark.parametrize("xml,rc", [(None, 0), ("<broken", 1), ("<testsuite/>", 0), (GREEN, 1),
                                    ('<testsuite failures="1"><testcase name="ok"/></testsuite>', 0)])
def test_unreadable_junit_never_completes(tmp_path, xml, rc):
    _receipt(tmp_path, xml, pytest=rc)
    result = suite.result(tmp_path, SHA)
    assert result["state"] == "collection_error" and "JUnit" in result["reason"]


@pytest.mark.parametrize("codes", [{"compile": -15}, {"pytest": 2}, {"runtime": 137}, {"demo": 124}])
def test_interrupted_steps_never_pass(tmp_path, codes):
    _receipt(tmp_path, **codes)
    result = suite.result(tmp_path, SHA)
    assert result["state"] == "incomplete" and "没跑完" in result["reason"]


def test_receipt_requires_matching_commit_and_completion(tmp_path):
    _receipt(tmp_path)
    assert suite.result(tmp_path, SHA)["state"] == "completed"
    assert suite.result(tmp_path, "d" * 40)["state"] == "incomplete"
    (tmp_path / "finished_at").unlink()
    assert suite.result(tmp_path, SHA)["state"] == "incomplete"
    (tmp_path / "steps.json").write_text("{")
    assert suite.result(tmp_path, SHA)["state"] == "incomplete"


def test_subtests_junit_completes(tmp_path, monkeypatch):
    src = tmp_path / "src"
    tests_dir = src / "tests"
    tests_dir.mkdir(parents=True)
    (src / ".venv").symlink_to(sys.prefix, target_is_directory=True)
    (tests_dir / "test_sub.py").write_text(
        "import unittest\n"
        "class SubTests(unittest.TestCase):\n"
        "    def test_items(self):\n"
        "        for i in range(2):\n"
        "            with self.subTest(i=i):\n"
        "                self.assertGreaterEqual(i, 0)\n",
        encoding="utf-8",
    )
    out = tmp_path / "output"
    out.mkdir()
    (tmp_path / "unregistered-media.txt").write_text("", encoding="utf-8")
    monkeypatch.setattr(suite, "CHECKS", {"pytest": suite.CHECKS["pytest"]})
    monkeypatch.chdir(src)
    suite._run_checks(out, SHA)
    result = suite.result(out, SHA)
    assert result["state"] == "completed", result
    assert result["failed"] == 0, result
    assert result["counts_by_kind"]["backend"] == {"passed": 1, "skipped": 0, "failed": 0}


def test_junit_subtest_count_mismatch_rejected(tmp_path):
    cases = '<testcase name="ok"/>' * 3907
    xml = tmp_path / "junit.xml"
    xml.write_text(f'<testsuites><testsuite tests="6026">{cases}</testsuite></testsuites>', encoding="utf-8")
    assert suite._junit(xml, subtests=2119) == (3907, 0, [], [])
    for wrong in (0, 2118, 2120):
        with pytest.raises(ValueError, match="JUnit 测试明细不全"):
            suite._junit(xml, subtests=wrong)
    _receipt(tmp_path, xml=xml.read_text(encoding="utf-8"))
    result = suite.result(tmp_path, SHA)
    assert result["state"] == "collection_error"
    assert "JUnit 测试明细不全" in result["reason"]
    log = tmp_path / "summary.log"
    log.write_text("1 failed, 2 passed, 2 subtests passed, 1 subtest failed in 0.02s\n", encoding="utf-8")
    assert suite._subtests(log) == 3


def test_missing_per_file_junit_reports_incomplete_with_filename(tmp_path):
    pytest_dir = tmp_path / "pytest"
    pytest_dir.mkdir()
    (pytest_dir / "0000-test_ok.xml").write_text(GREEN, encoding="utf-8")
    (pytest_dir / "0000-test_ok.log").write_text("1 passed in 0.01s\n", encoding="utf-8")
    (pytest_dir / "0001-test_no_xml.log").write_text("1 passed in 0.01s\n", encoding="utf-8")
    _receipt(tmp_path, xml=None)
    files = [
        dict(file="tests/test_ok.py", exit_code=0, xml="pytest/0000-test_ok.xml", log="pytest/0000-test_ok.log"),
        dict(file="tests/test_no_xml.py", exit_code=0, xml="pytest/0001-test_no_xml.xml", log="pytest/0001-test_no_xml.log"),
    ]
    (tmp_path / suite.PYTEST_MANIFEST).write_text(json.dumps(dict(files=files)), encoding="utf-8")
    missing = suite.result(tmp_path, SHA)
    assert missing["state"] == "incomplete"
    assert "没跑完" in missing["reason"] and "tests/test_no_xml.py" in missing["reason"]

    files[1]["exit_code"] = 124
    (tmp_path / suite.PYTEST_MANIFEST).write_text(json.dumps(dict(files=files)), encoding="utf-8")
    timed_out = suite.result(tmp_path, SHA)
    assert timed_out["state"] == "incomplete"
    assert "没跑完" in timed_out["reason"] and "tests/test_no_xml.py" in timed_out["reason"]

    files[1]["exit_code"] = 5
    (tmp_path / suite.PYTEST_MANIFEST).write_text(json.dumps(dict(files=files)), encoding="utf-8")
    empty = suite.result(tmp_path, SHA)
    assert empty["state"] == "completed"
    assert empty["counts_by_kind"]["backend"] == {"passed": 1, "skipped": 0, "failed": 0}


def test_junit_skips_record_details_and_empty_list(tmp_path):
    xml = """<testsuites><testsuite name="pytest" tests="5" errors="0" failures="0" skipped="4">
      <testcase classname="tests.test_browser" file="tests/test_browser.py" line="10" name="test_pass" time="0.01"/>
      <testcase classname="tests.test_browser" file="tests/test_browser.py" line="20" name="test_with_reason" time="0.00">
        <skipped type="pytest.skip" message="缺少 Chromium">/repo/tests/test_browser.py:21: 缺少 Chromium</skipped>
      </testcase>
      <testcase classname="tests.test_browser" file="tests/test_browser.py" line="30" name="test_body_fallback" time="0.00">
        <skipped type="pytest.skip">
          正文第一行原因
          第二行忽略
        </skipped>
      </testcase>
      <testcase classname="tests.test_browser" file="tests/test_browser.py" line="40" name="test_no_reason" time="0.00">
        <skipped/>
      </testcase>
      <testcase classname="tests.test_browser.DesktopCase" file="tests/test_browser.py" line="50" name="test_in_class[win]" time="0.00">
        <skipped type="pytest.skip" message="未安装桌面浏览器">/repo/tests/test_browser.py:52: 未安装桌面浏览器</skipped>
      </testcase>
    </testsuite></testsuites>"""
    _receipt(tmp_path, xml=xml)
    res = suite.result(tmp_path, SHA)
    assert res["state"] == "completed"
    assert res["failed"] == 0
    assert res["passed"] == len(suite.CHECKS) + 1
    assert res["counts_by_kind"]["backend"] == {"passed": 1, "skipped": 4, "failed": 0}
    assert res["skipped"] == 4
    assert res["skips"] == [
        dict(nodeid="tests/test_browser.py::test_with_reason", file="tests/test_browser.py", reason="缺少 Chromium"),
        dict(nodeid="tests/test_browser.py::test_body_fallback", file="tests/test_browser.py", reason="正文第一行原因"),
        dict(nodeid="tests/test_browser.py::test_no_reason", file="tests/test_browser.py", reason="没写原因"),
        dict(nodeid="tests/test_browser.py::DesktopCase::test_in_class[win]", file="tests/test_browser.py", reason="未安装桌面浏览器"),
    ]

    empty_dir = tmp_path / "empty_skips"
    empty_dir.mkdir()
    _receipt(empty_dir, xml=GREEN)
    empty_res = suite.result(empty_dir, SHA)
    assert empty_res["state"] == "completed"
    assert empty_res["skipped"] == 0
    assert empty_res["skips"] == []


def test_junit_skip_count_mismatch_rejected(tmp_path, monkeypatch):
    xml = """<testsuite skipped="2">
      <testcase classname="tests.test_browser" file="tests/test_browser.py" name="test_one">
        <skipped message="缺少浏览器"/>
      </testcase>
    </testsuite>"""
    _receipt(tmp_path, xml=xml)
    bad_xml = suite.result(tmp_path, SHA)
    assert bad_xml["state"] == "collection_error"
    assert "skipped" in bad_xml["reason"]

    single = tmp_path / "single_mismatch"
    single.mkdir()
    _receipt(single, xml=GREEN)
    monkeypatch.setattr(suite, "_junit", lambda path, subtests=0: (1, 2, [], [
        dict(nodeid="tests/test_browser.py::test_one", file="tests/test_browser.py", reason="缺少浏览器"),
    ]))
    bad_single = suite.result(single, SHA)
    assert bad_single["state"] == "collection_error"
    assert "跳过清单和跳过数不符" in bad_single["reason"]

    per_file = tmp_path / "per_file_mismatch"
    pytest_dir = per_file / "pytest"
    pytest_dir.mkdir(parents=True)
    (pytest_dir / "0000-test_browser.xml").write_text(GREEN, encoding="utf-8")
    (pytest_dir / "0000-test_browser.log").write_text("1 passed in 0.01s\n", encoding="utf-8")
    _receipt(per_file, xml=None)
    files = [dict(file="tests/test_browser.py", exit_code=0,
                  xml="pytest/0000-test_browser.xml", log="pytest/0000-test_browser.log")]
    (per_file / suite.PYTEST_MANIFEST).write_text(json.dumps(dict(files=files)), encoding="utf-8")
    bad_per_file = suite.result(per_file, SHA)
    assert bad_per_file["state"] == "collection_error"
    assert "跳过清单和跳过数不符" in bad_per_file["reason"]


def test_scheduled_test_lists_exist_and_do_not_overlap():
    solo = set(suite.SOLO_TESTS)
    long_running = set(suite.LONG_TESTS)
    assert len(solo) == len(suite.SOLO_TESTS)
    assert len(long_running) == len(suite.LONG_TESTS)
    assert solo.isdisjoint(long_running)
    for rel in (*suite.SOLO_TESTS, *suite.LONG_TESTS):
        assert (ROOT / rel).is_file(), rel

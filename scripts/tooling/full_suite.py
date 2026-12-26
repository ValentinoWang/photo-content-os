#!/usr/bin/env python3
"""Harness schedules on the Mac. Only the archived worker runs checks on the dev box."""
from __future__ import annotations

from fnmatch import fnmatchcase
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
SUITE = "photo"
HOURS = (0, 6, 12, 18)
STATE = Path.home() / ".local/share/production-desk-full-suite"
RBOX = ROOT / ".agents/skills/photo-remote-dev-box/scripts/rbox"
HARNESS = Path(os.environ.get("HARNESS_ROOT") or os.environ.get("HARNESS_ENGINEERING_HOME")
               or (ROOT / ".agents/skills/remote-dev-box").resolve().parents[2])
CHECKER = "Core/skills/ui-copy-quality/scripts/check_ui_copy_quality.py"
WHEELS = Path.home() / ".local/share/photo-rbox/wheels"
PYTHON = ".venv/bin/python"
CHECKS = {
    "compile": [PYTHON, "-m", "compileall", "-q", "scripts"],
    "pytest": [PYTHON, "-m", "pytest", "-q", "--continue-on-collection-errors",
               "-o", "junit_family=xunit1", "--junitxml=../output/junit.xml", "tests"],
    "outline": [PYTHON, "scripts/check_outline_contract.py", ".", "--skip-obsidian-sync"],
    "review": [PYTHON, "scripts/tooling/validate_review_capability_registry.py"],
    "safety": [PYTHON, "scripts/check_repository_safety.py"],
    "demo": [PYTHON, "scripts/tooling/create_demo_project.py",
             "--workspace-root", "../demo", "--project-name", "ci_demo"],
    "runtime": ["bash", "scripts/check_runtime_contract.sh"],
    "music": [PYTHON, "scripts/validate_music_analysis_registry.py"],
    "task_help": [PYTHON, "scripts/validate_content_os_task.py", "--help"],
    "draft_help": [PYTHON, "scripts/legacy_jianying/validate_jianying_draft.py", "--help"],
}


UNREGISTERED_MEDIA_MANIFEST = "unregistered-media.txt"


def _archive_source(stage, target):
    from scripts.atomic_write import write_bytes_atomic, write_text_atomic
    from scripts.constants import MEDIA_ALLOWLIST, MEDIA_SUFFIXES, PROHIBITED_NAMES, PROHIBITED_TOP_LEVELS

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, timeout=180)

    policy = json.loads(git("show", f"{target}:{MEDIA_ALLOWLIST}"))["files"]
    exclude = {"private", "secrets", ".env*", "*.key", "*.p12", "*.pem", "*.pfx",
               "*.local.*", ".credentials.json", "auth.json", ".claude*", ".codex*",
               "credentials.json", *PROHIBITED_NAMES}
    # A tarball bypasses rbox's per-file filters. Apply them to every path component.
    blocked = set()
    unregistered = []
    for raw in git("ls-tree", "-rz", "--name-only", target).split(b"\0"):
        if not raw:
            continue
        path = os.fsdecode(raw)
        parts = Path(path).parts
        is_unregistered_media = Path(path).suffix.lower() in MEDIA_SUFFIXES and path not in policy
        if is_unregistered_media:
            unregistered.append(path)
        if parts and (parts[0] in PROHIBITED_TOP_LEVELS or parts[0] == "agents-results"):
            blocked.add(parts[0])
        elif any(fnmatchcase(part.lower(), pattern) for part in parts for pattern in exclude):
            blocked.add(path)
        elif is_unregistered_media:
            blocked.add(path)
    write_text_atomic(
        stage / UNREGISTERED_MEDIA_MANIFEST,
        "".join(f"{path}\n" for path in sorted(unregistered)),
    )
    filters = [":(exclude,literal)" + path for path in sorted(blocked)]
    archive = stage / "source.tar.gz"
    git("archive", "--format=tar.gz", "-o", archive, target, "--", ".", *filters)
    with tarfile.open(archive, "r:gz") as source:
        for item in source:
            if item.name in blocked or item.name.split("/")[0] in blocked:
                raise ValueError(f"归档含禁止上传的路径 {item.name}")
            if item.name == "requirements-dev.txt" or item.name in policy:
                if not item.isfile():
                    raise ValueError(f"归档文件类型错误 {item.name}")
                content = source.extractfile(item).read()
                if item.name == "requirements-dev.txt":
                    write_bytes_atomic(stage / item.name, content)
                elif hashlib.sha256(content).hexdigest() != policy[item.name]["sha256"]:
                    raise ValueError(f"公开测试素材与登记不符 {item.name}")
    if not (stage / "requirements-dev.txt").is_file():
        raise ValueError("归档缺少 requirements-dev.txt")


def _stage_wheel(stage):
    from scripts.atomic_write import write_bytes_atomic

    try:
        candidates = (p for p in WHEELS.iterdir() if p.match("mediapilot-*.whl") and p.is_file())
        wheel = max(candidates, key=lambda p: (p.stat().st_mtime_ns, p.name), default=None)
        if wheel is None:
            raise ValueError(f"找不到策划台安装包 {WHEELS}/mediapilot-*.whl")
        if not re.fullmatch(r"mediapilot-[a-zA-Z0-9_.+!-]+\.whl", wheel.name):
            raise ValueError(f"策划台安装包文件名无效 {wheel.name}")
        content = wheel.read_bytes()
    except OSError as exc:
        raise ValueError(f"读不到策划台安装包 {WHEELS}，{exc}") from exc
    write_bytes_atomic(stage / wheel.name, content)
    return wheel.name, hashlib.sha256(content).hexdigest()


def prepare(stage, target):
    from scripts.atomic_write import write_text_atomic

    wheel, digest = _stage_wheel(stage)
    # photo rbox installs dependencies at git --show-toplevel before invoking run.sh.
    # The empty local .git directory stays out of Schedule's files-only manifest.
    subprocess.run(["git", "init", "-q", "--template=", stage], check=True, timeout=30)
    _archive_source(stage, target)
    subprocess.run(["git", "archive", "--format=tar.gz", "-o", stage / "checker.tar.gz",
                    "HEAD", "--", CHECKER, "tools/console/atomic_io.py",
                    "Core/skills/ui-copy-quality/assets/ui-copy-lexicon.default.json",
                    "Core/skills/ui-copy-quality/references/placeholder-entities.json"],
                   cwd=HARNESS, check=True, timeout=60)
    # Give git ls-files and the safety guard a snapshot index without sending Git history.
    write_text_atomic(stage / "run.sh", f"""set -eu
export P1A_AGENT_WHEEL="$PWD/{wheel}" P1A_AGENT_WHEEL_SHA256="{digest}"
echo "$P1A_AGENT_WHEEL_SHA256  {wheel}" | sha256sum -c - || {{
  echo '策划台安装包缺失或 SHA256 校验失败' >&2
  exit 96
}}
mkdir source checker output
tar -xzf source.tar.gz -C source
tar -xzf checker.tar.gz -C checker
export UI_COPY_QUALITY_CHECKER="$PWD/checker/{CHECKER}"
cd source
git init -q --template=
git add -f .
git -c user.name=CI -c user.email=ci@localhost commit -qm "$1"
# Keep both pytest and the fixed Photo interpreter inside this run's private copy.
if [ -e .venv ] || [ -L .venv ]; then echo '全量源码中已有 .venv，无法安全复制环境' >&2; exit 96; fi
cp -a --reflink=auto "$(readlink -f ../.venv)" .venv
export PATH="$PWD/.venv/bin:$HOME/.local/bin:$PATH"
export UV_INDEX_URL="${{RBOX_MIRROR_PIP:-${{UV_INDEX_URL:-https://repo.huaweicloud.com/repository/pypi/simple}}}}"
if command -v uv >/dev/null; then
  timeout 300 uv pip install --python .venv/bin/python --reinstall-package mediapilot "$P1A_AGENT_WHEEL"
else
  PIP_INDEX_URL="$UV_INDEX_URL" timeout 300 .venv/bin/python -m pip install --disable-pip-version-check --force-reinstall "$P1A_AGENT_WHEEL"
fi || {{ echo '策划台安装包安装失败' >&2; exit 96; }}
.venv/bin/python -I -c 'import mediapilot, sys; from pathlib import Path
if not Path(mediapilot.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()):
    sys.exit("策划台安装包没有装进本次全量的独立环境")'
exec .venv/bin/python scripts/tooling/full_suite.py --remote "$1"
""")


def _media_step(folder):
    manifest = folder.parent / UNREGISTERED_MEDIA_MANIFEST
    try:
        content = manifest.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return dict(name="media", exit_code=1, tail=f"读不到未登记媒体清单 {UNREGISTERED_MEDIA_MANIFEST}：{exc}")
    paths = [line.strip() for line in content.splitlines() if line.strip()]
    if paths:
        lines = [*paths[:10], f"未登记媒体共 {len(paths)} 个"]
        return dict(name="media", exit_code=1, tail="\n".join(lines))
    return dict(name="media", exit_code=0, tail="")


def _run_checks(folder, target):
    from scripts.atomic_write import write_json_atomic, write_text_atomic
    from scripts.media import utc_now_iso

    records = []
    for name, command in CHECKS.items():
        with tempfile.TemporaryFile() as log:
            try:
                code = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT,
                                      timeout=7200 if name == "pytest" else 600).returncode
            except subprocess.TimeoutExpired:
                code = 124
                log.write("\n检查超时".encode())
            except OSError as exc:
                code = 127
                log.write(str(exc).encode())
            log.seek(max(0, log.tell() - 8192))
            last = "\n".join(log.read().decode(errors="replace").splitlines()[-10:])
        records.append(dict(name=name, exit_code=code, tail=last))
        write_json_atomic(folder / "steps.json", dict(commit=target, steps=records))
    records.append(_media_step(folder))
    write_json_atomic(folder / "steps.json", dict(commit=target, steps=records))
    write_text_atomic(folder / "finished_at", utc_now_iso())


def _junit(path):
    report = ET.parse(path).getroot()
    cases = list(report.iter("testcase"))
    if report.tag not in ("testsuites", "testsuite") or not cases:
        raise ValueError("JUnit 没有可用的测试记录")
    failures = {}
    passed = skipped = 0
    for suite in report.iter("testsuite"):
        if "tests" in suite.attrib and int(suite.get("tests")) > len(list(suite.iter("testcase"))):
            raise ValueError("JUnit 测试明细不全")
        for key, tag in (("failures", "failure"), ("errors", "error"), ("skipped", "skipped")):
            if key in suite.attrib and int(suite.get(key)) != len(list(suite.iter(tag))):
                raise ValueError(f"JUnit {key} 与明细不符")
    for case in cases:
        if not case.get("name"):
            raise ValueError("JUnit 缺少测试名")
        bad = next((child for child in case if child.tag in ("failure", "error")), None)
        if bad is None:
            if case.find("skipped") is None:
                passed += 1
            else:
                skipped += 1
            continue
        file = case.get("file")
        if not file:
            match = re.fullmatch(r"(.*?\btest_[^.]+)(?:\.(.*))?", case.get("classname", ""))
            if not match:
                raise ValueError("JUnit 失败项缺少测试文件")
            file = match[1].replace(".", "/") + ".py"
            if "/" not in file:
                file = "tests/" + file
        module = Path(file).stem
        classes = case.get("classname", "").split(".")
        suffix = classes[classes.index(module) + 1:] if module in classes else []
        nodeid = "::".join([file, *suffix, case.get("name")])
        message = bad.get("message") or (bad.text or "").strip() or "测试失败"
        phase = re.match(r"failed on (setup|teardown) with", message)
        failures[nodeid] = dict(nodeid=nodeid, file=file, message=message,
                                traceback=bad.text or "", phase=phase[1] if phase else "call",
                                kind="backend")
    return passed, skipped, list(failures.values())


def result(folder, target):
    from datetime import datetime, timezone

    data = dict(commit=target, state="incomplete", finished_at=datetime.now(timezone.utc).isoformat(),
                passed=0, failed=0, skipped=0, failures=[], steps=[])
    try:
        receipt = json.loads((folder / "steps.json").read_text())
        if receipt["commit"] != target:
            raise ValueError("回执提交号不匹配")
        steps = receipt["steps"]
        if not isinstance(steps, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("tail"), str) for row in steps
        ):
            raise ValueError("步骤记录无效")
        data["steps"] = steps
        if [row["name"] for row in steps] != [*CHECKS, "media"]:
            raise ValueError("步骤缺失或顺序错误")
        codes = {row["name"]: row["exit_code"] for row in steps}
        if any(type(code) is not int or code < 0 or code >= 124 for code in codes.values()):
            raise ValueError("检查中断、超时或无法启动")
        if codes["pytest"] not in (0, 1):
            raise ValueError(f'pytest 退出码 {codes["pytest"]}')
        finished = (folder / "finished_at").read_text().strip()
        if datetime.fromisoformat(finished).tzinfo is None:
            raise ValueError("缺少完成时区")
        data["finished_at"] = finished
    except (KeyError, TypeError, ValueError, OSError) as exc:
        return dict(data, reason=f"没跑完，{exc}")
    try:
        passed, skipped, failures = _junit(folder / "junit.xml")
        if bool(failures) != bool(codes["pytest"]):
            raise ValueError("失败清单和 pytest 退出码不符")
    except (ValueError, OSError, LookupError, ET.ParseError) as exc:
        return dict(data, state="collection_error", reason=f"JUnit 读不到，{exc}")
    backend = dict(passed=passed, skipped=skipped, failed=len(failures))
    for row in steps:
        name = row["name"]
        if name != "pytest" and row["exit_code"]:
            if name == "compile":
                file = "scripts/tooling/full_suite.py"
            elif name == "media":
                file = "scripts/repository-safety-media-allowlist.json"
            else:
                file = CHECKS[name][1]
            failures.append(dict(nodeid="qa::" + name, file=file, kind="qa", phase="call",
                                 message=row["tail"] or f'{name} 退出码 {row["exit_code"]}'))
    bad = len(failures) - backend["failed"]
    qa = dict(passed=len(steps) - 1 - bad, skipped=0, failed=bad)
    return dict(data, state="completed", passed=passed + qa["passed"], skipped=skipped,
                failed=len(failures), failures=failures, counts_by_kind=dict(backend=backend, qa=qa))


def _main(args):
    if len(args) == 2 and args[0] == "--remote":
        _run_checks(ROOT.parent / "output", args[1])
        return
    if not args or args[0] != SUITE:
        raise SystemExit("用法：full_suite.py photo collect | status | publish 提交 | start 提交")
    sys.path.insert(0, str(HARNESS / "Core/skills/remote-dev-box/scripts"))
    from scheduled_suite import Schedule
    schedule = Schedule(Path(__file__).resolve(), ROOT, RBOX, "origin/dev", STATE, SUITE,
                        HOURS, 0, prepare, result)
    if args[1:] == ["tick"]:
        # Match the launchd bootstrap window and keep the job alive while the worker holds the lock.
        import fcntl
        from scheduled_suite import now
        at = now()
        if not schedule.path.exists() and (at.hour not in HOURS or at.minute >= 5):
            return
        schedule.cli(["collect"])
        with schedule.lock.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
    else:
        schedule.cli(args[1:])


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    _main(sys.argv[1:])

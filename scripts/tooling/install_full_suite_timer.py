#!/usr/bin/env python3
"""Preview the Production Desk LaunchAgent. Installation is explicit."""
import argparse
import os
from pathlib import Path
import plistlib
import subprocess
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.tooling.full_suite import HARNESS, ROOT, SUITE

LABEL = "com.vsiyo.harness-scheduled-suite.photo-content-os-" + SUITE


def _plist(log):
    runtime = HARNESS / ".venv/bin"
    return plistlib.dumps({
        "Label": LABEL,
        "WorkingDirectory": str(ROOT),
        "ProgramArguments": [str(runtime / "python"), "scripts/tooling/full_suite.py", SUITE, "tick"],
        "EnvironmentVariables": {
            "HARNESS_ROOT": str(HARNESS),
            "PATH": f"{runtime}:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "PYTHONDONTWRITEBYTECODE": "1",
            "RBOX_CORE_ENTRY": str(HARNESS / "Core/skills/remote-dev-box/scripts/rbox"),
        },
        "StartCalendarInterval": [{"Minute": 0}, {"Minute": 30}],
        "StandardErrorPath": str(log),
        "StandardOutPath": str(log),
    })


def _main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="写入并加载当前用户的定时项")
    args = parser.parse_args()
    library = Path.home() / "Library"
    target = library / "LaunchAgents" / (LABEL + ".plist")
    log = library / "Logs/harness-scheduled-suite" / (LABEL + ".log")
    content = _plist(log)
    if not args.apply:
        print(target)
        print(content.decode())
        return

    from scripts.atomic_write import atomic_write_bytes

    for path in (HARNESS / ".venv/bin/python", HARNESS / "Core/skills/remote-dev-box/scripts/scheduled_suite.py"):
        if not path.is_file():
            raise SystemExit(f"找不到 Harness 运行环境 {path}")
    domain = f"gui/{os.getuid()}"
    service = domain + "/" + LABEL
    launchctl = "/bin/launchctl"
    loaded = subprocess.run([launchctl, "print", service], capture_output=True, timeout=10)
    if loaded.returncode == 0:
        if target.is_file() and target.read_bytes() == content:
            print(f"已加载 {target}")
            return
        if b"state = running" in loaded.stdout:
            raise SystemExit("全量正在运行，请在结束后更新定时项")
        subprocess.run([launchctl, "bootout", service], check=True, timeout=30)
    target.parent.mkdir(parents=True, exist_ok=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(target, content)
    subprocess.run([launchctl, "bootstrap", domain, target], check=True, timeout=30)
    print(f"已加载 {target}")


if __name__ == "__main__":
    _main()

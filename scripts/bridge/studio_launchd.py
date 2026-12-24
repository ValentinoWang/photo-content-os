"""Own the package's launchd label, including upgrades from its previous name."""
from __future__ import annotations

import os
import plistlib
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

from scripts.media import write_bytes_atomic
from studio.desk.sessions import _locked

LABEL = "cloud.mediapilot.agent"
_OLD = "com.openclaw.media.agent"
ROOT = Path(__file__).resolve().parents[2]


def command(verb, state_dir, agent_dir, workspace):
    return [sys.executable, "-m", "scripts.bridge.studio_agent", verb,
            "--state-dir", str(state_dir), "--agent-dir", str(agent_dir), "--workspace", str(workspace)]


class Launchd:
    def __init__(self, directory=None):
        self.directory = directory or Path.home() / "Library" / "LaunchAgents"
        self.domain = f"gui/{os.getuid()}"

    def _ctl(self, action, *args):
        result = subprocess.run(["/bin/launchctl", action, *args], capture_output=True,
                                text=True, timeout=20, check=False)
        if action == "print" and result.returncode == 113:
            return None
        if result.returncode:
            raise OSError(f"launchctl {action} ({result.returncode})")
        return result.stdout

    def pid(self):
        report = self._ctl("print", f"{self.domain}/{LABEL}")
        if report is None:
            return None
        match = re.search(r"(?m)^\s*pid = ([1-9]\d*)\s*$", report)
        if not match and "state = running" in report:
            raise ValueError("missing launchd pid")
        return int(match[1]) if match else None

    def _unload(self, label):
        service = f"{self.domain}/{label}"
        if self._ctl("print", service) is None:
            return False
        self._ctl("bootout", service)
        if self._ctl("print", service) is not None:
            raise OSError("service still loaded")
        return True

    def _install(self, path, data, start):
        write_bytes_atomic(path, data, random_temp=True, cleanup="always", mode=0o600, fsync=True)
        if start:
            self._ctl("enable", f"{self.domain}/{path.stem}")
            self._ctl("bootstrap", self.domain, str(path))

    @contextmanager
    def replace(self, args):
        """Serialize across Studio state roots. Restore the previous job if activation fails."""
        with _locked(self.directory / "studio-agent"):
            saved = {}
            try:
                for label in (_OLD, LABEL):
                    path = self.directory / f"{label}.plist"
                    try:
                        data = path.read_bytes()
                    except FileNotFoundError:
                        data = None
                    loaded = self._unload(label)
                    saved[path] = data, loaded
                    if data is not None:
                        path.unlink()
                if args:
                    env = {key: os.environ[key] for key in ("LOCAL_MEDIA_ROOT", "MEDIAPILOT_VIDEO_TOOLS_REPORT")
                           if os.environ.get(key)}
                    self._install(self.directory / f"{LABEL}.plist", plistlib.dumps({
                        "Label": LABEL, "ProgramArguments": args, "WorkingDirectory": str(ROOT),
                        "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 10,
                        "ProcessType": "Background", "EnvironmentVariables": env,
                    }), True)
                yield
            except Exception:
                for path, (data, loaded) in reversed(saved.items()):
                    self._unload(path.stem)
                    if data is None:
                        path.unlink(missing_ok=True)
                    else:
                        self._install(path, data, loaded)
                raise

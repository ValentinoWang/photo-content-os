from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch


SYSTEM_ROOT = Path(__file__).resolve().parents[1]
if str(SYSTEM_ROOT) not in sys.path:
    sys.path.insert(0, str(SYSTEM_ROOT))

from studio.settings.upstream_identity import (  # noqa: E402
    UpstreamIdentityDiagnosisState,
    diagnose_upstream_identity,
)


@dataclass(frozen=True)
class CompatibilityFixture:
    available: bool
    compatible: bool
    platform: str = "macos"
    reason: str | None = None


class DesktopUpstreamIdentityTests(unittest.TestCase):
    def test_windows_and_linux_are_explicitly_unsupported_without_probe_calls(self) -> None:
        for platform in ("windows", "linux"):
            with self.subTest(platform=platform):
                calls: list[bool] = []
                diagnosis = diagnose_upstream_identity(
                    platform,
                    lambda **kwargs: calls.append(kwargs["require_cloud_platform"]),
                )

                self.assertEqual(diagnosis.state, UpstreamIdentityDiagnosisState.UNSUPPORTED)
                self.assertEqual(diagnosis.reason_code, "upstream_platform_unsupported")
                self.assertTrue(diagnosis.local_features_available)
                self.assertFalse(diagnosis.pairing_available)
                self.assertEqual(calls, [])

    def test_compatible_macos_probe_is_ready_and_requests_cloud_contract(self) -> None:
        calls: list[bool] = []

        def checker(*, require_cloud_platform: bool) -> CompatibilityFixture:
            calls.append(require_cloud_platform)
            return CompatibilityFixture(available=True, compatible=True)

        diagnosis = diagnose_upstream_identity("macos", checker)

        self.assertEqual(diagnosis.state, UpstreamIdentityDiagnosisState.READY)
        self.assertTrue(diagnosis.pairing_available)
        self.assertTrue(diagnosis.local_features_available)
        self.assertEqual(calls, [True])

    def test_unavailable_dependency_and_probe_error_remain_distinct(self) -> None:
        unavailable = diagnose_upstream_identity(
            "macos",
            lambda **_: CompatibilityFixture(
                available=False,
                compatible=False,
                reason="openclaw_media_not_installed",
            ),
        )
        error = diagnose_upstream_identity(
            "macos",
            lambda **_: (_ for _ in ()).throw(RuntimeError("provider credential")),
        )

        self.assertEqual(unavailable.state, UpstreamIdentityDiagnosisState.UNAVAILABLE)
        self.assertEqual(error.state, UpstreamIdentityDiagnosisState.ERROR)
        self.assertEqual(error.reason_code, "upstream_probe_error")
        self.assertNotIn("credential", str(error.to_dict()))
        self.assertTrue(unavailable.local_features_available)
        self.assertTrue(error.local_features_available)

    def test_missing_probe_is_unavailable_and_projection_has_no_session_material(self) -> None:
        diagnosis = diagnose_upstream_identity("macos")

        self.assertEqual(diagnosis.state, UpstreamIdentityDiagnosisState.UNAVAILABLE)
        self.assertEqual(
            set(diagnosis.to_dict()),
            {
                "state",
                "platform",
                "reason_code",
                "local_features_available",
                "pairing_available",
            },
        )


class DeviceIsolationTests(unittest.TestCase):
    def test_failed_probe_keeps_binding_and_revoke_leaves_local_authorizations(self):
        from studio.desk import device
        from studio.desk.sessions import DeskError, issue_session

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = issue_session(root, "http://localhost:8765")
            cookie = sessions.exchange(sessions.link.split("#")[1]).split(";")[0]
            headers = {"Cookie": cookie, "Origin": sessions.origin, "Host": sessions.host}
            actor = sessions.browser(headers)
            token = sessions.agent_token("local")
            folders = []
            target = "https://first.invalid"

            def child(argv, **options):
                self.assertNotIn("one-time", " ".join(argv))
                self.assertGreater(options["timeout"], 0)
                folder = Path(argv[argv.index("--agent-dir") + 1])
                verb = argv[3]
                if verb == "pair":
                    self.assertEqual(options["input"], "one-time")
                    folders.append(folder)
                    if len(folders) > 1:
                        return subprocess.CompletedProcess(argv, 1, "bad reply", "/private/one-time")
                    (folder / "heartbeat.json").write_text(json.dumps(dict(
                        deviceId="dev_first", lastContact="2026-01-01T00:00:00+00:00", pid=1,
                        running=False, canReceive=False)))
                else:
                    self.assertEqual(folder, folders[0])
                answer = {"deviceId": "dev_first", "destination": target, "refining": False,
                          "revision": 2, "revoked": verb == "revoke", "status": "stopped"}
                return subprocess.CompletedProcess(argv, 0, json.dumps(answer), "")

            with patch.object(device, "Launchd") as service, patch.object(subprocess, "run", child):
                service.return_value.pid.return_value = None
                opts = dict(workspace=root, isolatedState=root / "pairs")
                with self.assertRaises(DeskError) as missing:
                    device.pair_device(root, target=target, **opts)
                self.assertEqual((missing.exception.status, missing.exception.code), (403, "grant_required"))
                self.assertFalse(folders)
                device.pair_device(root, target=target, deviceGrant="one-time", **opts)
                initial = device.device_status(root)
                self.assertEqual(initial["destination"], target)
                with self.assertRaises(DeskError) as failed:
                    device.pair_device(root, target="https://second.invalid", deviceGrant="one-time", **opts)
                self.assertEqual((failed.exception.status, failed.exception.code), (503, "device_offline"))
                self.assertNotIn("one-time", str(failed.exception))
                self.assertNotEqual(folders[0], folders[1])
                self.assertEqual(device.device_status(root), initial)
                self.assertFalse(any(b"one-time" in f.read_bytes() for f in root.rglob("*") if f.is_file()))
                stopped = device.control_agent(root, verb="stop")
                self.assertFalse(stopped["running"] or stopped["canReceive"])
                service.return_value.replace.assert_called_with(None)
                service.return_value.pid.return_value = 12
                started = device.control_agent(root, verb="start")
                self.assertTrue(started["running"])
                self.assertFalse(started["canReceive"])
                self.assertIn(str(folders[0]), service.return_value.replace.call_args.args[0])
                device.control_agent(root, verb="revoke")
                self.assertIsNone(device.device_status(root)["destination"])
                self.assertIs(sessions.browser(headers), actor)
                self.assertTrue(sessions.verify_agent("local", token))

    def test_corrupt_binding_is_not_an_invitation_to_pair(self):
        from studio.desk import device
        from studio.desk.sessions import DeskError

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "device" / "binding.json"
            path.parent.mkdir()
            path.write_text("{")
            with self.assertRaises(DeskError) as error:
                device.device_status(root)
            self.assertEqual((error.exception.status, error.exception.code), (503, "device_offline"))
            self.assertNotIn(tmp, str(error.exception))
            self.assertIsNotNone(error.exception.__cause__)


if __name__ == "__main__":
    unittest.main()

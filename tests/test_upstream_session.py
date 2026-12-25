from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any


SYSTEM_ROOT = Path(__file__).resolve().parents[1]
if str(SYSTEM_ROOT) not in sys.path:
    sys.path.insert(0, str(SYSTEM_ROOT))

from studio.settings.upstream_session import (  # noqa: E402
    UpstreamSessionConsumer,
    UpstreamSessionContractError,
)


def paired_result(
    *,
    principal_id: str = "principal-1",
    roles: list[str] | None = None,
    session_ref: str = "session-ref-1",
    revoked: bool = False,
) -> dict[str, Any]:
    return {
        "upstream_principal_id": principal_id,
        "roles": list(roles or ["creator"]),
        "revoked": revoked,
        "pairing_status": "paired",
        "session_ref": session_ref,
    }


def inactive_result(status: str) -> dict[str, Any]:
    return {
        "upstream_principal_id": None,
        "roles": [],
        "revoked": None,
        "pairing_status": status,
        "session_ref": None,
    }


class UpstreamSessionConsumerTests(unittest.TestCase):
    def test_default_state_keeps_all_local_features_available(self) -> None:
        consumer = UpstreamSessionConsumer()

        state = consumer.snapshot()

        self.assertTrue(state["local_features_available"])
        self.assertFalse(state["upstream_features_available"])
        self.assertIsNone(state["session_ref"])
        self.assertEqual(state["session_state"], "default")

    def test_accepts_safe_pairing_projection_and_enables_upstream_features(self) -> None:
        consumer = UpstreamSessionConsumer()

        state = consumer.consume(paired_result(roles=["creator", "reviewer"]))

        self.assertTrue(state["local_features_available"])
        self.assertTrue(state["upstream_features_available"])
        self.assertEqual(state["upstream_principal_id"], "principal-1")
        self.assertEqual(state["roles"], ["creator", "reviewer"])
        self.assertEqual(state["session_ref"], "session-ref-1")

    def test_missing_unknown_and_secret_fields_are_rejected_without_echoing_values(self) -> None:
        consumer = UpstreamSessionConsumer()
        secret = "super-secret-token-value"

        for malformed in (
            {key: value for key, value in paired_result().items() if key != "session_ref"},
            {**paired_result(), "unexpected": "ignored"},
            {**paired_result(), "access_token": secret},
        ):
            with self.subTest(malformed_keys=sorted(malformed)):
                with self.assertRaises(UpstreamSessionContractError) as raised:
                    consumer.consume(malformed)
                self.assertNotIn(secret, str(raised.exception))
                self.assertFalse(consumer.snapshot()["upstream_features_available"])
                self.assertIsNone(consumer.snapshot()["session_ref"])

    def test_rejected_and_unavailable_results_keep_local_workbench_complete(self) -> None:
        consumer = UpstreamSessionConsumer()

        for status, expected_state in (
            ("rejected", "unpaired"),
            ("unavailable", "unavailable"),
            ("unsupported", "unsupported"),
        ):
            with self.subTest(status=status):
                state = consumer.consume(inactive_result(status))
                self.assertTrue(state["local_features_available"])
                self.assertFalse(state["upstream_features_available"])
                self.assertEqual(state["session_state"], expected_state)
                self.assertIsNone(state["session_ref"])

    def test_refresh_uses_injected_reader_and_replaces_old_session(self) -> None:
        consumer = UpstreamSessionConsumer()
        consumer.consume(paired_result(session_ref="old-ref"))
        calls: list[str] = []

        def reader(session_ref: str) -> dict[str, Any]:
            calls.append(session_ref)
            return paired_result(principal_id="principal-2", session_ref="new-ref", roles=["publisher"])

        state = consumer.refresh(reader)

        self.assertEqual(calls, ["old-ref"])
        self.assertEqual(state["upstream_principal_id"], "principal-2")
        self.assertEqual(state["session_ref"], "new-ref")
        self.assertEqual(state["roles"], ["publisher"])

    def test_expiry_revocation_and_reader_failure_remove_session_reference(self) -> None:
        consumer = UpstreamSessionConsumer()
        consumer.consume(paired_result())

        expired = consumer.expire()
        self.assertEqual(expired["session_state"], "expired")
        self.assertTrue(expired["local_features_available"])
        self.assertFalse(expired["upstream_features_available"])
        self.assertIsNone(expired["session_ref"])

        consumer.consume(paired_result())
        revoked = consumer.refresh(lambda _ref: paired_result(revoked=True))
        self.assertEqual(revoked["session_state"], "revoked")
        self.assertTrue(revoked["local_features_available"])
        self.assertFalse(revoked["upstream_features_available"])
        self.assertIsNone(revoked["session_ref"])

        consumer.consume(paired_result())
        failed = consumer.refresh(lambda _ref: (_ for _ in ()).throw(RuntimeError("provider secret")))
        self.assertEqual(failed["session_state"], "invalid")
        self.assertTrue(failed["local_features_available"])
        self.assertFalse(failed["upstream_features_available"])
        self.assertIsNone(failed["session_ref"])

    def test_logout_clears_all_upstream_state(self) -> None:
        consumer = UpstreamSessionConsumer()
        consumer.consume(paired_result())

        state = consumer.logout()

        self.assertEqual(state["session_state"], "signed_out")
        self.assertTrue(state["local_features_available"])
        self.assertFalse(state["upstream_features_available"])
        self.assertIsNone(state["upstream_principal_id"])
        self.assertEqual(state["roles"], [])
        self.assertIsNone(state["session_ref"])

    def test_refresh_does_not_call_reader_without_a_current_session(self) -> None:
        consumer = UpstreamSessionConsumer()
        calls: list[str] = []

        state = consumer.refresh(lambda ref: calls.append(ref) or paired_result())

        self.assertEqual(calls, [])
        self.assertEqual(state["session_state"], "default")
        self.assertTrue(state["local_features_available"])


class DeskDeviceViewTests(unittest.TestCase):
    def test_agent_view_distinguishes_unpaired_idle_stopped_refining_queued_and_stale(self) -> None:
        import json
        import subprocess
        import tempfile
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch

        from scripts.atomic_write import write_json_atomic, write_text_atomic
        from studio.desk import device
        from studio.settings import desk_device

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            unpaired = desk_device.agent_view(root)
            self.assertIsNone(unpaired["destination"])
            self.assertFalse(unpaired["online"])
            self.assertFalse(unpaired["running"])
            self.assertFalse(unpaired["canReceive"])

            target = "https://desk.example.invalid"
            folders: list[Path] = []
            reply_state = {"status": "stopped", "refining": False}

            def fake_run(argv, **options):
                folder = Path(argv[argv.index("--agent-dir") + 1])
                verb = argv[3]
                if verb == "pair":
                    folders.append(folder)
                    if argv[argv.index("--target") + 1] != target:
                        return subprocess.CompletedProcess(argv, 1, "", "remote_unavailable")
                    now_iso = datetime.now(timezone.utc).isoformat()
                    write_json_atomic(folder / "heartbeat.json", {
                        "deviceId": "dev_h07",
                        "lastContact": now_iso,
                        "pid": 42,
                        "running": True,
                        "canReceive": True,
                    })
                return subprocess.CompletedProcess(argv, 0, json.dumps({
                    "deviceId": "dev_h07",
                    "destination": target,
                    "refining": reply_state["refining"],
                    "revision": 3,
                    "revoked": False,
                    "status": reply_state["status"],
                }), "")

            with patch.object(device, "Launchd") as service, patch.object(subprocess, "run", fake_run):
                service.return_value.pid.return_value = 42
                paired = desk_device.agent_view(
                    root,
                    verb="pair",
                    target=target,
                    device_grant="one-time-grant",
                    isolated_state=root / "pairs",
                    workspace=root,
                )
                self.assertEqual(paired["destination"], target)
                self.assertTrue(paired["online"])
                self.assertTrue(paired["running"])
                self.assertTrue(paired["canReceive"])

                # Failed re-pair returns 503 agent_unavailable and preserves old target.
                from studio.desk.sessions import DeskError

                with self.assertRaises(DeskError) as failed:
                    desk_device.agent_view(
                        root,
                        verb="pair",
                        target="https://bad.example.invalid",
                        device_grant="one-time-grant",
                        isolated_state=root / "pairs",
                        workspace=root,
                    )
                self.assertEqual((failed.exception.status, failed.exception.code), (503, "agent_unavailable"))
                self.assertEqual(desk_device.agent_view(root)["destination"], target)

                # Missing grant returns 403 grant_required and preserves old target.
                with self.assertRaises(DeskError) as denied:
                    desk_device.agent_view(
                        root,
                        verb="pair",
                        target="https://other.example.invalid",
                        device_grant="",
                        isolated_state=root / "pairs",
                        workspace=root,
                    )
                self.assertEqual((denied.exception.status, denied.exception.code), (403, "grant_required"))
                self.assertEqual(desk_device.agent_view(root)["destination"], target)

                # Stop with queued pending progress -> paused (enabled=False, running=False), still reachable.
                pending = folders[0] / "progress.json"
                write_json_atomic(pending, {
                    "deviceId": "dev_h07",
                    "job": "job-queued-1",
                    "request": {"step": "deliver"},
                })
                service.return_value.pid.return_value = None
                stopped = desk_device.agent_view(root, verb="stop")
                self.assertFalse(stopped["enabled"])
                self.assertFalse(stopped["running"])
                self.assertFalse(stopped["canReceive"])
                self.assertTrue(stopped["online"])
                self.assertEqual(stopped["queued"], 1)

                # Restart reuses the same agentDir and sees the queued progress waiting to be reclaimed.
                service.return_value.pid.return_value = 42
                restarted = desk_device.agent_view(root, verb="start")
                self.assertTrue(restarted["enabled"])
                self.assertTrue(restarted["running"])
                self.assertFalse(restarted["canReceive"])
                self.assertEqual(restarted["queued"], 1)
                self.assertIn(str(folders[0]), service.return_value.replace.call_args.args[0])

                # Enabled but process missing -> not-running (distinct from user-paused).
                service.return_value.pid.return_value = None
                not_running = desk_device.agent_view(root)
                self.assertTrue(not_running["enabled"])
                self.assertFalse(not_running["running"])
                self.assertFalse(not_running["canReceive"])
                service.return_value.pid.return_value = 42

                # Refining state blocks new jobs while running.
                pending.unlink()
                reply_state["refining"] = True
                refining = desk_device.agent_view(root)
                self.assertTrue(refining["running"])
                self.assertTrue(refining["refining"])
                self.assertFalse(refining["canReceive"])

                # Stale heartbeat while running reports offline.
                reply_state["refining"] = False
                old_iso = (datetime.now(timezone.utc) - timedelta(seconds=300)).isoformat()
                write_json_atomic(folders[0] / "heartbeat.json", {
                    "deviceId": "dev_h07",
                    "lastContact": old_iso,
                    "pid": 42,
                    "running": True,
                    "canReceive": True,
                })
                stale = desk_device.agent_view(root)
                self.assertTrue(stale["running"])
                self.assertFalse(stale["online"])
                self.assertFalse(stale["canReceive"])

    def test_agents_list_activity_and_revoke_blocks_next_http_request(self) -> None:
        import json
        import tempfile
        from threading import Thread

        from scripts.atomic_write import write_json_atomic, write_text_atomic
        from studio.desk import approvals, cli
        from studio.desk.sessions import DeskError, agent_token
        from studio.server import serve
        from studio.settings import desk_device

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            self.assertEqual(desk_device.list_agents(root), [])

            claude_token = agent_token(root, "claude-code")
            codex_token = agent_token(root, "codex")
            cli_token = agent_token(root, "mediapilot-desk")
            # Optional lastUsedAt only for codex; NO expiresAt anywhere.
            write_json_atomic(
                root / "agents" / "codex.meta.json",
                {"lastUsedAt": "2026-12-25T03:00:00+00:00"},
                mode=0o600,
            )
            # Corrupt token file must be reported unreadable rather than hidden.
            bad_path = root / "agents" / "broken-agent.token"
            write_text_atomic(bad_path, "short", mode=0o600, encoding="ascii")

            approvals.request_ask(
                root,
                actor="agent:claude-code",
                op="footage.draft",
                targets=["batch-1"],
                digest="d1",
                revision=1,
                key="k-1",
                calls=1,
                cap=0.1,
            )

            items = desk_device.list_agents(root)
            by_id = {item["id"]: item for item in items}
            self.assertEqual(by_id["claude-code"]["label"], "Claude Code")
            self.assertIsNone(by_id["claude-code"]["lastUsedAt"])
            self.assertNotIn("expiresAt", by_id["claude-code"])
            self.assertEqual(by_id["claude-code"]["activityCount"], 1)
            self.assertEqual(by_id["codex"]["lastUsedAt"], "2026-12-25T03:00:00+00:00")
            self.assertNotIn("expiresAt", by_id["codex"])
            self.assertEqual(by_id["mediapilot-desk"]["label"], "命令行")
            self.assertEqual(by_id["broken-agent"]["status"], "unreadable")
            self.assertNotIn(claude_token, json.dumps(items))
            self.assertNotIn(codex_token, json.dumps(items))
            self.assertNotIn(cli_token, json.dumps(items))

            activity = desk_device.agent_activity(root, "claude-code")
            self.assertEqual(len(activity), 1)
            self.assertEqual(activity[0]["label"], "看图起名")
            self.assertEqual(activity[0]["state"], "pending")

            server = serve(state_dir=root, port=0)
            worker = Thread(target=server.serve_forever, args=(0.02,))
            worker.start()
            port = server.server_port
            try:
                session = server.desk_sessions
                cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
                csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
                web = {"Cookie": cookie, "Origin": session.origin, "X-Content-OS-CSRF": csrf}
                claude_hdr = {
                    "X-Content-OS-CSRF": csrf,
                    "X-Desk-Agent": "claude-code",
                    "Authorization": f"Bearer {claude_token}",
                }

                # Before revoke: agent can call agent.show and records real lastUsedAt (throttled 1/min).
                status, show = cli._request(port, "/api/desk/run/agent.show", body={}, headers=claude_hdr)
                self.assertEqual(status, 200)
                self.assertIn("online", show["data"])
                meta_path = root / "agents" / "claude-code.meta.json"
                self.assertTrue(meta_path.is_file())
                first_meta_mtime = meta_path.stat().st_mtime_ns
                first_used = json.loads(meta_path.read_text(encoding="utf-8"))["lastUsedAt"]
                self.assertTrue(session.verify_agent("claude-code", claude_token))
                self.assertEqual(meta_path.stat().st_mtime_ns, first_meta_mtime)
                self.assertEqual(json.loads(meta_path.read_text(encoding="utf-8"))["lastUsedAt"], first_used)

                # Browser-only guard: agent cannot list, revoke, or allow assistants.
                self.assertEqual(
                    cli._request(port, "/api/desk/run/settings.device.agents", body={}, headers=claude_hdr)[0],
                    403,
                )
                self.assertEqual(
                    cli._request(port, "/api/desk/run/settings.device.revoke", body={"id": "codex"}, headers=claude_hdr)[0],
                    403,
                )
                self.assertEqual(
                    cli._request(port, "/api/desk/run/settings.device.allow", body={"id": "codex"}, headers=claude_hdr)[0],
                    403,
                )

                # Browser revokes claude-code -> next request with its token MUST return 403,
                # agent_token MUST refuse to re-provision, and claude-code stays in list as revoked.
                status, revoked = cli._request(
                    port, "/api/desk/run/settings.device.revoke", body={"id": "claude-code"}, headers=web
                )
                self.assertEqual(status, 200)
                self.assertTrue(revoked["data"]["revoked"])
                self.assertFalse((root / "agents" / "claude-code.token").exists())
                self.assertEqual(
                    cli._request(port, "/api/desk/run/agent.show", body={}, headers=claude_hdr)[0],
                    403,
                )
                with self.assertRaises(DeskError) as re_issue:
                    agent_token(root, "claude-code")
                self.assertEqual((re_issue.exception.status, re_issue.exception.code), (403, "agent_revoked"))
                self.assertIn("重新允许", str(re_issue.exception))
                self.assertFalse((root / "agents" / "claude-code.token").exists())

                listed_after = {row["id"]: row for row in desk_device.list_agents(root)}
                self.assertEqual(listed_after["claude-code"]["status"], "revoked")

                # Idempotent second revoke succeeds.
                status, again = cli._request(
                    port, "/api/desk/run/settings.device.revoke", body={"id": "claude-code"}, headers=web
                )
                self.assertEqual(status, 200)
                self.assertTrue(again["data"]["alreadyRevoked"])
                # Revocation ledger written atomically and codex remains unaffected.
                self.assertTrue((root / "agents" / "revoked.json").is_file())
                self.assertTrue(session.verify_agent("codex", codex_token))

                # Corrupt revoked.json MUST fail closed (503) and leave both ledger and codex token untouched.
                ledger = root / "agents" / "revoked.json"
                saved_ledger = ledger.read_text(encoding="utf-8")
                write_text_atomic(ledger, "{corrupt", mode=0o600, encoding="utf-8")
                with self.assertRaises(DeskError) as corrupt_revoke:
                    desk_device.revoke_agent(root, "codex")
                self.assertEqual(corrupt_revoke.exception.status, 503)
                self.assertEqual(ledger.read_text(encoding="utf-8"), "{corrupt")
                self.assertTrue((root / "agents" / "codex.token").is_file())
                with self.assertRaises(DeskError) as corrupt_issue:
                    agent_token(root, "fresh-agent")
                self.assertEqual(corrupt_issue.exception.status, 503)
                self.assertFalse((root / "agents" / "fresh-agent.token").exists())
                write_text_atomic(ledger, saved_ledger, mode=0o600, encoding="utf-8")

                # Browser allows claude-code again -> removed from revoked.json and can re-provision.
                status, allowed = cli._request(
                    port, "/api/desk/run/settings.device.allow", body={"id": "claude-code"}, headers=web
                )
                self.assertEqual(status, 200)
                self.assertTrue(allowed["data"]["allowed"])
                self.assertNotIn("claude-code", json.loads(ledger.read_text(encoding="utf-8")))
                new_token = agent_token(root, "claude-code")
                self.assertTrue(session.verify_agent("claude-code", new_token))
            finally:
                server.shutdown()
                worker.join()
                server.server_close()

    def test_concurrent_revokes_do_not_drop_entries(self) -> None:
        import json
        import tempfile
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        from studio.desk.sessions import agent_token
        from studio.settings import desk_device

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            agent_token(root, "claude-code")
            agent_token(root, "codex")
            barrier = Barrier(2)

            def do_revoke(agent_id: str) -> None:
                barrier.wait(timeout=5)
                desk_device.revoke_agent(root, agent_id)

            with ThreadPoolExecutor(2) as pool:
                list(pool.map(do_revoke, ("claude-code", "codex")))

            revoked = json.loads((root / "agents" / "revoked.json").read_text(encoding="utf-8"))
            self.assertEqual(set(revoked.keys()), {"claude-code", "codex"})
            self.assertFalse((root / "agents" / "claude-code.token").exists())
            self.assertFalse((root / "agents" / "codex.token").exists())

    def test_cli_subprocess_revoke_blocks_and_allow_restores(self) -> None:
        import json
        import os
        import subprocess
        import tempfile
        from threading import Thread

        from studio.desk import cli
        from studio.desk.sessions import REVOKED_ERROR_MESSAGE
        from studio.server import serve

        repo_root = Path(__file__).resolve().parents[1]
        cli_bin = repo_root / "scripts" / "mediapilot-desk"

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            root = home / ".photo-content-os" / "studio"
            server = serve(state_dir=root, port=8765)
            worker = Thread(target=server.serve_forever, args=(0.02,))
            worker.start()
            env = {
                **os.environ,
                "HOME": str(home),
                "USERPROFILE": str(home),
                "CLAUDECODE": "1",
            }
            env.pop("CODEX_THREAD_ID", None)
            token_path = root / "agents" / "claude-code.token"
            try:
                first = subprocess.run(
                    [str(cli_bin), "agent", "show", "--json"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
                self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
                self.assertTrue(json.loads(first.stdout)["ok"])
                self.assertTrue(token_path.is_file())

                session = server.desk_sessions
                cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
                csrf = cli._request(8765, "/api/bootstrap")[1]["csrfToken"]
                web = {"Cookie": cookie, "Origin": session.origin, "X-Content-OS-CSRF": csrf}

                status, revoked = cli._request(
                    8765, "/api/desk/run/settings.device.revoke", body={"id": "claude-code"}, headers=web
                )
                self.assertEqual(status, 200)
                self.assertTrue(revoked["data"]["revoked"])
                self.assertFalse(token_path.exists())

                blocked = subprocess.run(
                    [str(cli_bin), "agent", "show", "--json"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
                self.assertNotEqual(blocked.returncode, 0)
                payload = json.loads(blocked.stdout)
                self.assertFalse(payload["ok"])
                self.assertEqual(payload["error"]["code"], "agent_revoked")
                self.assertEqual(payload["error"]["say"], REVOKED_ERROR_MESSAGE)
                self.assertFalse(token_path.exists())

                status, allowed = cli._request(
                    8765, "/api/desk/run/settings.device.allow", body={"id": "claude-code"}, headers=web
                )
                self.assertEqual(status, 200)
                self.assertTrue(allowed["data"]["allowed"])

                restored = subprocess.run(
                    [str(cli_bin), "agent", "show", "--json"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
                self.assertEqual(restored.returncode, 0, restored.stdout + restored.stderr)
                self.assertTrue(json.loads(restored.stdout)["ok"])
                self.assertTrue(token_path.is_file())
            finally:
                server.shutdown()
                worker.join()
                server.server_close()


if __name__ == "__main__":
    unittest.main()

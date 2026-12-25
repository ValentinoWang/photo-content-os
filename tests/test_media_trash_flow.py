#!/usr/bin/env python3
"""Contract tests for the injected, fail-closed media trash flow."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Any
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from media_ops.media_delete_recommendations import (
    confirm_delete_selection,
    generate_delete_recommendations,
)
from media_ops.media_trash_flow import (
    MacOSSystemTrashBackend,
    MediaTrashFlow,
    MediaTrashFlowError,
    UnavailableSystemTrashBackend,
    get_system_trash_backend,
)
from media_ops import media_trash_flow


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


class FakeTrashBackend:
    available = True
    recovery_proven = True

    def __init__(self, trash_root: Path) -> None:
        self.trash_root = trash_root
        self.trash_root.mkdir()
        self.fail_move: set[str] = set()
        self.fail_move_verification: set[str] = set()
        self.fail_restore_verification: set[str] = set()
        self.locations: dict[str, Path] = {}

    def move_to_trash(self, source: Path, *, candidate_number: str) -> str:
        if candidate_number in self.fail_move:
            raise RuntimeError("simulated backend move failure")
        location_id = f"fake-location-{candidate_number}"
        target = self.trash_root / candidate_number
        source.rename(target)
        self.locations[location_id] = target
        return location_id

    def verify_in_trash(self, trash_location_id: str, expected_sha256: str) -> bool:
        if trash_location_id.split("fake-location-", 1)[-1] in self.fail_move_verification:
            return False
        path = self.locations[trash_location_id]
        return path.is_file() and sha256_file(path) == expected_sha256

    def restore_from_trash(
        self,
        trash_location_id: str,
        destination: Path,
        *,
        candidate_number: str,
    ) -> object:
        source = self.locations[trash_location_id]
        source.rename(destination)
        return destination

    def verify_restored(self, restored_path: Path, expected_sha256: str) -> bool:
        candidate_number = restored_path.name
        if candidate_number in self.fail_restore_verification:
            return False
        return restored_path.is_file() and sha256_file(restored_path) == expected_sha256


class FakeMacOSRunner:
    """Move a temporary fixture as Foundation would, without calling macOS."""

    def __init__(self, trash_root: Path) -> None:
        self.trash_root = trash_root
        self.trash_root.mkdir()
        self.calls: list[tuple[tuple[str, ...], float]] = []

    def __call__(self, command: Any, timeout_seconds: float) -> SimpleNamespace:
        self.calls.append((tuple(command), timeout_seconds))
        source = Path(command[-1])
        target = self.trash_root / f"system-{source.name}"
        source.replace(target)
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"trash_path": str(target)}),
        )


class MediaTrashFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name) / "work-root"
        self.root.mkdir()
        self.trash = Path(self.temp_dir.name) / "fake-trash"
        self.backend = FakeTrashBackend(self.trash)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write_media(self, name: str, content: bytes) -> tuple[str, dict[str, Any]]:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        item = {
            "media_id": hashlib.sha1(name.encode("utf-8")).hexdigest()[:12],
            "relative_path": name,
            "sha256": sha256_file(path),
            "media_type": "video",
            "duration_sec": 0.4,
            "image_health": "not_applicable",
            "image_readable": None,
        }
        return name, item

    def confirmation_for(self, *items: dict[str, Any]) -> dict[str, Any]:
        candidates = generate_delete_recommendations({"items": list(items)})
        return confirm_delete_selection(
            candidates,
            [candidate["candidate_number"] for candidate in candidates],
            operation_time="2026-09-02T00:00:00Z",
        )

    def flow(self) -> MediaTrashFlow:
        return MediaTrashFlow(self.root, self.backend)

    def assert_flow_error(self, code: str, callback: Any) -> None:
        with self.assertRaises(MediaTrashFlowError) as context:
            callback()
        self.assertEqual(context.exception.code, code)

    def test_unconfirmed_and_missing_second_confirmation_are_rejected(self) -> None:
        _, item = self.write_media("one.jpg", b"one")
        confirmation = self.confirmation_for(item)
        suggested = dict(confirmation)
        suggested["state"] = "suggested"
        self.assert_flow_error(
            "confirmation_not_confirmed",
            lambda: self.flow().trash_confirmed_candidates(
                suggested,
                operator="operator-a",
                second_confirmation=True,
            ),
        )
        self.assert_flow_error(
            "second_confirmation_required",
            lambda: self.flow().trash_confirmed_candidates(
                confirmation,
                operator="operator-a",
                second_confirmation=False,
            ),
        )
        self.assertTrue((self.root / "one.jpg").is_file())

    def test_path_resolving_outside_explicit_work_root_is_rejected(self) -> None:
        outside = Path(self.temp_dir.name) / "outside.jpg"
        outside.write_bytes(b"outside")
        link = self.root / "linked.jpg"
        try:
            link.symlink_to(outside)
        except OSError as exc:
            self.skipTest(f"symlink unavailable: {exc}")
        _, item = self.write_media("placeholder.jpg", b"placeholder")
        item["relative_path"] = "linked.jpg"
        item["sha256"] = sha256_file(outside)
        confirmation = self.confirmation_for(item)
        self.assert_flow_error(
            "path_outside_work_root",
            lambda: self.flow().trash_confirmed_candidates(
                confirmation,
                operator="operator-a",
                second_confirmation=True,
            ),
        )
        self.assertTrue(outside.is_file())

    def test_successful_move_retains_a_complete_receipt(self) -> None:
        _, item = self.write_media("one.jpg", b"one")
        result = self.flow().trash_confirmed_candidates(
            self.confirmation_for(item),
            operator="operator-a",
            second_confirmation=True,
            operation_time="2026-09-02T01:00:00Z",
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(result["receipts"]), 1)
        receipt = result["receipts"][0]
        for field in (
            "candidate_number",
            "original_relative_path",
            "sha256",
            "operator",
            "operation_time",
            "trash_location_id",
            "post_move_verification",
            "restore_result",
        ):
            self.assertIn(field, receipt)
        self.assertEqual(receipt["original_relative_path"], "one.jpg")
        self.assertEqual(receipt["post_move_verification"]["verified"], True)
        self.assertFalse((self.root / "one.jpg").exists())

    def test_post_move_verification_failure_is_pending(self) -> None:
        _, item = self.write_media("one.jpg", b"one")
        candidate = generate_delete_recommendations({"items": [item]})[0]
        self.backend.fail_move_verification.add(candidate["candidate_number"])
        result = self.flow().trash_confirmed_candidates(
            self.confirmation_for(item),
            operator="operator-a",
            second_confirmation=True,
        )
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["receipts"], [])
        self.assertEqual(result["pending"][0]["failure_code"], "post_move_verification_failed")
        self.assertEqual(result["pending"][0]["original_relative_path"], "one.jpg")

    def test_partial_failure_keeps_failed_source_in_place(self) -> None:
        _, first = self.write_media("first.jpg", b"first")
        _, second = self.write_media("second.jpg", b"second")
        candidates = generate_delete_recommendations({"items": [first, second]})
        self.backend.fail_move.add(candidates[1]["candidate_number"])
        result = self.flow().trash_confirmed_candidates(
            self.confirmation_for(first, second),
            operator="operator-a",
            second_confirmation=True,
        )
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(result["receipts"]), 1)
        self.assertEqual(len(result["pending"]), 1)
        self.assertEqual(result["pending"][0]["candidate_number"], candidates[1]["candidate_number"])
        self.assertTrue((self.root / "second.jpg").is_file())

    def test_restore_success_is_verified_and_recorded(self) -> None:
        _, item = self.write_media("one.jpg", b"one")
        flow = self.flow()
        result = flow.trash_confirmed_candidates(
            self.confirmation_for(item),
            operator="operator-a",
            second_confirmation=True,
        )
        restored = flow.restore_receipt(result["receipts"][0], operation_time="2026-09-02T02:00:00Z")
        self.assertEqual(restored["status"], "restored")
        self.assertTrue(restored["restore_result"]["verified"])
        self.assertEqual(sha256_file(self.root / "one.jpg"), item["sha256"])

    def test_restore_verification_failure_is_pending(self) -> None:
        _, item = self.write_media("one.jpg", b"one")
        flow = self.flow()
        result = flow.trash_confirmed_candidates(
            self.confirmation_for(item),
            operator="operator-a",
            second_confirmation=True,
        )
        self.backend.fail_restore_verification.add("one.jpg")
        restored = flow.restore_receipt(result["receipts"][0])
        self.assertEqual(restored["status"], "pending")
        self.assertEqual(restored["restore_result"]["failure_code"], "restore_verification_failed")
        self.assertTrue((self.root / "one.jpg").is_file())

    def test_unavailable_backend_fails_closed(self) -> None:
        _, item = self.write_media("one.jpg", b"one")
        flow = MediaTrashFlow(self.root, UnavailableSystemTrashBackend("linux"))
        self.assert_flow_error(
            "unsupported_backend",
            lambda: flow.trash_confirmed_candidates(
                self.confirmation_for(item),
                operator="operator-a",
                second_confirmation=True,
            ),
        )
        self.assertTrue((self.root / "one.jpg").is_file())

    def test_macos_backend_uses_system_trash_receipt_and_recovers_after_restart(self) -> None:
        _, item = self.write_media("one.jpg", b"one")
        registry = Path(self.temp_dir.name) / "private-state" / "trash-receipts.json"
        runner = FakeMacOSRunner(Path(self.temp_dir.name) / "system-trash")
        with patch.object(media_trash_flow.sys, "platform", "darwin"):
            backend = MacOSSystemTrashBackend(registry_path=registry, runner=runner)
            flow = MediaTrashFlow(self.root, backend)
            result = flow.trash_confirmed_candidates(
                self.confirmation_for(item),
                operator="operator-a",
                second_confirmation=True,
            )
            receipt = result["receipts"][0]
            self.assertTrue(receipt["trash_location_id"].startswith("macos-"))
            self.assertNotIn(str(Path(self.temp_dir.name)), json.dumps(receipt))
            self.assertFalse((self.root / "one.jpg").exists())
            self.assertEqual(runner.calls[0][0], (sys.executable, "-I", "-c", media_trash_flow._MACOS_TRASH_SCRIPT, str((self.root / "one.jpg").resolve())))

            restarted = MacOSSystemTrashBackend(registry_path=registry, runner=runner)
            restored = MediaTrashFlow(self.root, restarted).restore_receipt(receipt)

        self.assertEqual(restored["status"], "restored")
        self.assertEqual(sha256_file(self.root / "one.jpg"), item["sha256"])
        self.assertEqual(json.loads(registry.read_text(encoding="utf-8"))["locations"], {})

    @unittest.skipUnless(sys.platform == "darwin", "requires the macOS system Trash")
    def test_macos_real_system_trash_moves_and_verifies_synthetic_file(self) -> None:
        name = f"photo-trash-test-{uuid.uuid4().hex}.mov"
        source = self.root / name
        source.write_bytes(b"synthetic system trash fixture")
        expected = sha256_file(source)
        output = []
        def real_runner(command: Any, timeout: float) -> Any:
            result = MacOSSystemTrashBackend._run_foundation_trash(command, timeout)
            output.append(result.stdout)
            return result

        backend = MacOSSystemTrashBackend(registry_path=Path(self.temp_dir.name) / "trash-registry.json", runner=real_runner)
        location = None
        try:
            location = backend.move_to_trash(source, candidate_number="synthetic")
            self.assertFalse(source.exists())
            self.assertTrue(backend.verify_in_trash(location, expected))
            self.assertEqual(Path(json.loads(output[0])["trash_path"]).name, name)
        finally:
            if location is not None:
                trash_path = backend._locations[location]
                self.assertEqual(trash_path.name, name)
                self.assertTrue(backend.verify_in_trash(location, expected))
                backend.restore_from_trash(location, source, candidate_number="synthetic")
                self.assertEqual(sha256_file(source), expected)
            elif not source.exists():
                # A failed receipt parse may still follow a successful move.
                trash_path = Path.home() / ".Trash" / name
                self.assertEqual(trash_path.name, name)
                self.assertEqual(sha256_file(trash_path), expected)
                trash_path.rename(source)

    def test_macos_factory_is_available_only_on_macos(self) -> None:
        registry = Path(self.temp_dir.name) / "private-state" / "trash-receipts.json"
        with patch.object(media_trash_flow.sys, "platform", "darwin"):
            self.assertIsInstance(get_system_trash_backend("macos", registry_path=registry), MacOSSystemTrashBackend)
        with patch.object(media_trash_flow.sys, "platform", "linux"):
            self.assertIsInstance(get_system_trash_backend("macos", registry_path=registry), UnavailableSystemTrashBackend)

    def test_crashed_trash_process_after_move_is_unverified(self) -> None:
        _, item = self.write_media("synthetic.mov", b"synthetic crash fixture")

        def crashed_runner(command: Any, _timeout: float) -> SimpleNamespace:
            Path(command[-1]).rename(self.trash / "synthetic.mov")
            return SimpleNamespace(returncode=-11, stdout="")

        with patch.object(media_trash_flow.sys, "platform", "darwin"):
            backend = MacOSSystemTrashBackend(runner=crashed_runner)
            result = MediaTrashFlow(self.root, backend).trash_confirmed_candidates(
                self.confirmation_for(item), operator="operator-a", second_confirmation=True
            )
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["receipts"], [])
        self.assertEqual(result["pending"][0]["failure_code"], "post_move_verification_failed")
        self.assertFalse((self.root / "synthetic.mov").exists())
        self.assertTrue((self.trash / "synthetic.mov").is_file())


class ArchiveEvictionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.state_dir = self.base / "state"
        self.state_dir.mkdir(parents=True)
        self.media_root = self.base / "media"
        self.media_root.mkdir(parents=True)
        self.project_dir = self.base / "project"
        self.project_dir.mkdir(parents=True)
        self.ext1 = self.base / "ext1"
        self.ext1.mkdir(parents=True)
        self.ext2 = self.base / "ext2"
        self.ext2.mkdir(parents=True)
        self.index_path = self.state_dir / "asset-library" / "index.json"
        self.trash = self.base / "trash"
        self.backend = FakeTrashBackend(self.trash)
        self.app = SimpleNamespace(
            store=SimpleNamespace(state_dir=self.state_dir),
            asset_index_path=self.index_path,
            media_root=self.media_root,
            trash_backend_factory=lambda _platform, _reg: self.backend,
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _volume_resolver(self, path: Path) -> tuple[str, str]:
        resolved = path.resolve()
        if resolved.is_relative_to(self.ext1.resolve()):
            return ("dev-ext1", "备份盘甲")
        if resolved.is_relative_to(self.ext2.resolve()):
            return ("dev-ext2", "备份盘乙")
        return ("dev-local", "本机硬盘")

    def _write_asset_file(self, root: Path, rel: str, content: bytes) -> tuple[Path, str]:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return target, sha256_file(target)

    def _build_asset(
        self,
        asset_id: str,
        rel: str,
        sha: str,
        size: int,
        *,
        title: str = "素材",
        notes: str = "",
        uses: list[str] | None = None,
        used: list[str] | None = None,
        duration_sec: float | None = None,
        media_type: str | None = None,
        captured_at: str | None = None,
        original_asset_id: str | None = None,
    ) -> dict[str, Any]:
        norm_uses = sorted(set(uses or ()), key=lambda v: (v.casefold(), v))
        version: dict[str, Any] = {
            "version": 1,
            "sha256": sha,
            "size": size,
            "tags": [],
            "facts": "",
            "story": "",
            "fit": "",
            "annotations": [],
            "segments": [],
            "thumbnails": [],
            "locations": [],
            "processing": [],
            "speech": [],
            "usage": {"favorites": [], "added": [], "used": list(used or ())},
            "tier": None,
            "tierBy": None,
            "tierReason": None,
            "livePhotoId": None,
            "originalAssetId": original_asset_id,
            "part": None,
        }
        if duration_sec is not None:
            version["durationSec"] = duration_sec
        if media_type is not None:
            version["mediaType"] = media_type
        if captured_at is not None:
            version["capturedAt"] = captured_at
        return {
            "asset_id": asset_id,
            "assetId": asset_id,
            "version": 1,
            "title": title,
            "category": "clip",
            "public_status": "local",
            "card_path": f"cards/{asset_id}.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "library",
            "source_relative_path": rel,
            "source_sha256": sha,
            "sha256": sha,
            "source_size": size,
            "notes": notes,
            "tags": [],
            "uses": norm_uses,
            "cuts": [],
            "versions": [version],
        }

    def _save_assets(self, assets: list[dict[str, Any]]) -> None:
        from intake import asset_library_index
        index = asset_library_index.empty_index()
        index = asset_library_index._build_index(index, 1, sorted(assets, key=lambda a: a["asset_id"]))
        asset_library_index.save_index(self.index_path, index)

    def _valid_proof(self, sha: str, checked_at: str = "2026-12-20T00:00:00Z") -> dict[str, Any]:
        return {
            "reopenProofs": [
                {"editor": "concat", "passed": True, "sha256": sha, "checkedAt": checked_at},
                {"editor": "kdenlive", "passed": True, "sha256": sha, "checkedAt": checked_at},
            ]
        }

    def _make_replicas(self, rel: str, content: bytes, verified_at: str = "2026-12-20T00:00:00Z") -> list[dict[str, Any]]:
        p1, s1 = self._write_asset_file(self.ext1, rel, content)
        p2, s2 = self._write_asset_file(self.ext2, rel, content)
        return [
            {"volumeId": "vol-ext1", "volumeName": "备份盘甲", "path": str(p1), "relativePath": rel, "sha256": s1, "verified": True, "verifiedAt": verified_at},
            {"volumeId": "vol-ext2", "volumeName": "备份盘乙", "path": str(p2), "relativePath": rel, "sha256": s2, "verified": True, "verifiedAt": verified_at},
        ]

    def test_evict_copy_rejects_lone_same_volume_expired_in_use_and_reopen_fail(self) -> None:
        from datetime import datetime, timezone
        from intake import archive_eviction as ae

        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        content = b"copy-payload-0123456789"
        _, sha = self._write_asset_file(self.media_root, "clip/a.mov", content)
        asset = self._build_asset("asset_a", "clip/a.mov", sha, len(content), title="海边")
        self._save_assets([asset])

        # 孤本 (0 and 1 replica) -> 409 insufficient_copies
        for reps in ([], self._make_replicas("clip/a.mov", content)[:1]):
            with self.assertRaises(ae.ArchiveEvictionError) as ctx:
                ae.evict_copy(
                    self.app, ["asset_a"],
                    proof=self._valid_proof(sha),
                    replicas_by_asset={"asset_a": reps},
                    volume_resolver=self._volume_resolver,
                    now=now,
                )
            self.assertEqual(ctx.exception.status, 409)
            self.assertEqual(ctx.exception.code, "insufficient_copies")

        # 同卷 (no volume_resolver -> real OS st_dev collides) -> 409 same_volume
        reps = self._make_replicas("clip/a.mov", content)
        with self.assertRaises(ae.ArchiveEvictionError) as ctx:
            ae.evict_copy(
                self.app, ["asset_a"],
                proof=self._valid_proof(sha),
                replicas_by_asset={"asset_a": reps},
                now=now,
            )
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "same_volume")
        self.assertEqual(ctx.exception.details.get("reclaimableBytes"), 0)

        # 校验过期 -> 409 verification_expired
        old_reps = self._make_replicas("clip/a.mov", content, verified_at="2026-10-01T00:00:00Z")
        with self.assertRaises(ae.ArchiveEvictionError) as ctx:
            ae.evict_copy(
                self.app, ["asset_a"],
                proof=self._valid_proof(sha),
                replicas_by_asset={"asset_a": old_reps},
                volume_resolver=self._volume_resolver,
                now=now,
            )
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "verification_expired")

        # 演练失败 (single editor / failed editor) -> 409 reopen_failed
        bad_proofs = [
            {"reopenProofs": [{"editor": "concat", "passed": True, "sha256": sha, "checkedAt": "2026-12-20T00:00:00Z"}]},
            {"reopenProofs": [
                {"editor": "concat", "passed": True, "sha256": sha, "checkedAt": "2026-12-20T00:00:00Z"},
                {"editor": "kdenlive", "passed": False, "sha256": sha, "checkedAt": "2026-12-20T00:00:00Z"},
            ]},
        ]
        for bad_proof in bad_proofs:
            with self.assertRaises(ae.ArchiveEvictionError) as ctx:
                ae.evict_copy(
                    self.app, ["asset_a"],
                    proof=bad_proof,
                    replicas_by_asset={"asset_a": reps},
                    volume_resolver=self._volume_resolver,
                    now=now,
                )
            self.assertEqual(ctx.exception.status, 409)
            self.assertEqual(ctx.exception.code, "reopen_failed")

        # 在用 -> 409 in_use
        with self.assertRaises(ae.ArchiveEvictionError) as ctx:
            ae.evict_copy(
                self.app, ["asset_a"],
                proof=self._valid_proof(sha),
                replicas_by_asset={"asset_a": reps},
                in_use_assets={"asset_a"},
                volume_resolver=self._volume_resolver,
                now=now,
            )
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "in_use")
        self.assertTrue((self.media_root / "clip/a.mov").is_file())

    def test_evict_copy_allows_three_volumes_and_two_editors_then_restores(self) -> None:
        from datetime import datetime, timezone
        from intake import archive_eviction as ae

        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        content = b"three-volume-copy"
        src, sha = self._write_asset_file(self.media_root, "clip/ok.mov", content)
        asset = self._build_asset("asset_ok", "clip/ok.mov", sha, len(content), title="日落")
        self._save_assets([asset])
        reps = self._make_replicas("clip/ok.mov", content)

        result = ae.evict_copy(
            self.app, ["asset_ok"],
            proof=self._valid_proof(sha),
            ask_id="ask-1",
            key="evict-key-1",
            project_dir=self.project_dir,
            replicas_by_asset={"asset_ok": reps},
            volume_resolver=self._volume_resolver,
            now=now,
        )
        self.assertFalse(src.exists())
        manifest_path = self.project_dir / ae.MANIFEST_FILENAME
        self.assertTrue(manifest_path.is_file())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["entries"][0]["sha256"], sha)
        self.assertEqual(manifest["entries"][0]["originalRelativePath"], "clip/ok.mov")

        # Idempotent replay with same key
        replay = ae.evict_copy(
            self.app, ["asset_ok"],
            proof=self._valid_proof(sha),
            key="evict-key-1",
            now=now,
        )
        self.assertEqual(replay["receiptId"], result["receiptId"])

        restored = ae.restore_copy(self.app, result["receiptId"], now=now)
        self.assertEqual(restored["sha256"], sha)
        self.assertEqual(sha256_file(src), sha)

    def test_cleanable_and_clean_redundant_all_three_categories_and_restore(self) -> None:
        from datetime import datetime, timedelta, timezone
        from intake import archive_eviction as ae

        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        dup_bytes = b"exact-dup-content"
        _, dup_sha = self._write_asset_file(self.media_root, "dup/early.jpg", dup_bytes)
        self._write_asset_file(self.media_root, "dup/late.jpg", dup_bytes)
        self._write_asset_file(self.media_root, "dup/inuse.jpg", dup_bytes)

        _, short_sha = self._write_asset_file(self.media_root, "short/tiny.mp4", b"tiny-video")
        _, master_sha = self._write_asset_file(self.media_root, "cam/DJI_0001.mp4", b"hd-master-bytes")
        _, proxy_sha = self._write_asset_file(self.media_root, "cam/DJI_0001.lrf", b"low-res-proxy")

        assets = [
            self._build_asset("dup_early", "dup/early.jpg", dup_sha, len(dup_bytes), title="早拍", captured_at="2026-12-01T00:00:00Z"),
            self._build_asset("dup_late", "dup/late.jpg", dup_sha, len(dup_bytes), title="重拍", notes="重复", captured_at="2026-12-02T00:00:00Z"),
            self._build_asset("dup_inuse", "dup/inuse.jpg", dup_sha, len(dup_bytes), title="在用重拍", used=["proj-1"], captured_at="2026-12-03T00:00:00Z"),
            self._build_asset("vid_short", "short/tiny.mp4", short_sha, len(b"tiny-video"), title="误触", duration_sec=0.4, media_type="video"),
            self._build_asset("cam_master", "cam/DJI_0001.mp4", master_sha, len(b"hd-master-bytes"), title="原片"),
            self._build_asset("cam_proxy", "cam/DJI_0001.lrf", proxy_sha, len(b"low-res-proxy"), title="小样"),
        ]
        self._save_assets(assets)

        listing = ae.list_cleanable(self.app)
        self.assertNotIn("canEvict", listing)
        dup_map = {item["assetId"]: item for item in listing["exact_dup"]}
        self.assertEqual(dup_map["dup_late"]["keepAssetId"], "dup_early")
        self.assertTrue(dup_map["dup_late"]["canClean"])
        self.assertIsNone(dup_map["dup_late"]["blockedReason"])
        self.assertFalse(dup_map["dup_inuse"]["canClean"])
        self.assertEqual(dup_map["dup_inuse"]["blockedCode"], "in_use")
        self.assertTrue(listing["too_short"][0]["canClean"])
        self.assertTrue(listing["proxy_has_master"][0]["canClean"])

        # Corrupt kept file -> dup_late rejected; corrupt master -> cam_proxy rejected
        (self.media_root / "dup/early.jpg").write_bytes(b"tampered-bytes")
        (self.media_root / "cam/DJI_0001.mp4").write_bytes(b"corrupt")
        blocked_res = ae.clean_redundant(
            self.app, ["dup_late", "cam_proxy", "dup_inuse", "vid_short"], key="clean-1", now=now
        )
        blocked_codes = {item["assetId"]: item["code"] for item in blocked_res["blocked"]}
        self.assertEqual(blocked_codes["dup_late"], "keep_hash_mismatch")
        self.assertEqual(blocked_codes["cam_proxy"], "master_unreadable")
        self.assertEqual(blocked_codes["dup_inuse"], "in_use")
        self.assertEqual(blocked_res["status"], "partial")
        self.assertEqual([r["assetId"] for r in blocked_res["receipts"]], ["vid_short"])
        self.assertTrue((self.media_root / "dup/late.jpg").is_file())
        self.assertTrue((self.media_root / "cam/DJI_0001.lrf").is_file())
        self.assertFalse((self.media_root / "short/tiny.mp4").exists())

        # Fix kept & master -> both clean cleanly
        (self.media_root / "dup/early.jpg").write_bytes(dup_bytes)
        (self.media_root / "cam/DJI_0001.mp4").write_bytes(b"hd-master-bytes")
        ok_res = ae.clean_redundant(self.app, ["dup_late", "cam_proxy"], key="clean-2", now=now)
        self.assertEqual(ok_res["status"], "completed")
        self.assertEqual(len(ok_res["receipts"]), 2)

        # list_recent_trashed returns metadata without base64
        recent = ae.list_recent_trashed(self.app, days=30, now=now + timedelta(days=5))
        self.assertEqual(recent["total"], 3)
        serialized = json.dumps(recent, ensure_ascii=False)
        self.assertNotIn("data:image/", serialized)
        for item in recent["items"]:
            for field in ("receiptId", "assetId", "sha256", "title", "note", "restorable"):
                self.assertIn(field, item)
            self.assertTrue(item["restorable"])

        # Restore within 30 days verifies SHA-256
        short_rcpt = blocked_res["receipts"][0]
        restored = ae.restore_copy(self.app, short_rcpt["receiptId"], now=now + timedelta(days=5))
        self.assertEqual(restored["sha256"], short_sha)
        self.assertEqual(sha256_file(self.media_root / "short/tiny.mp4"), short_sha)

    def test_footage_bindings_and_approval_policy(self) -> None:
        from intake import archive_eviction as ae
        from studio.desk.policy import needs_approval
        from studio.desk.registry import Registry

        registry = Registry()
        bindings = list(ae.footage_bindings())
        specs = {spec["op"]: spec for spec, _ in bindings}
        self.assertEqual(
            set(specs),
            {
                "footage.clean.list",
                "footage.clean.evict",
                "footage.trash.restore",
                "footage.copies.show",
                "footage.copies.evict",
                "footage.restore",
            },
        )
        self.assertEqual(specs["footage.clean.list"]["authorization"], "agent")
        self.assertIs(specs["footage.clean.list"]["cost"], False)
        self.assertEqual(specs["footage.clean.evict"]["authorization"], "approval")
        self.assertIs(specs["footage.clean.evict"]["cost"], False)
        self.assertEqual(specs["footage.trash.restore"]["authorization"], "agent")
        self.assertIs(specs["footage.trash.restore"]["cost"], False)
        self.assertEqual(specs["footage.copies.show"]["authorization"], "agent")
        self.assertIs(specs["footage.copies.show"]["readOnly"], True)
        self.assertEqual(specs["footage.copies.evict"]["authorization"], "approval")
        self.assertEqual(specs["footage.restore"]["authorization"], "agent")

        for spec, handler in bindings:
            status, body = registry.register("footage", spec, handler)
            self.assertEqual(status, 200, body)

        self.assertFalse(needs_approval("footage.clean.list", {}, specs["footage.clean.list"]))
        self.assertTrue(needs_approval("footage.clean.evict", {"assetIds": ["a"]}, specs["footage.clean.evict"]))
        self.assertFalse(needs_approval("footage.trash.restore", {"receiptId": "r"}, specs["footage.trash.restore"]))
        self.assertFalse(needs_approval("footage.copies.show", {"projectId": "p"}, specs["footage.copies.show"]))
        self.assertTrue(needs_approval("footage.copies.evict", {"projectId": "p", "assetIds": ["a"], "revision": 1, "key": "k"}, specs["footage.copies.evict"]))
        self.assertFalse(needs_approval("footage.restore", {"projectId": "p"}, specs["footage.restore"]))

    def test_clean_redundant_persists_per_item_and_resumes_same_key_after_crash(self) -> None:
        from datetime import datetime, timezone
        from intake import archive_eviction as ae

        class SimulatedPowerLoss(BaseException):
            pass

        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        assets = []
        for idx in (1, 2, 3):
            content = f"short-video-{idx}".encode("utf-8")
            _, sha = self._write_asset_file(self.media_root, f"short/s{idx}.mp4", content)
            assets.append(
                self._build_asset(
                    f"short_{idx}", f"short/s{idx}.mp4", sha, len(content),
                    title=f"短片{idx}", duration_sec=0.4, media_type="video",
                )
            )
        self._save_assets(assets)

        orig_move = self.backend.move_to_trash
        move_calls: list[str] = []

        def crashing_move(source: Path, *, candidate_number: str) -> str:
            move_calls.append(source.name)
            if len(move_calls) == 3:
                raise SimulatedPowerLoss("simulated power loss before 3rd move")
            return orig_move(source, candidate_number=candidate_number)

        self.backend.move_to_trash = crashing_move  # type: ignore[method-assign]
        with self.assertRaises(SimulatedPowerLoss):
            ae.clean_redundant(
                self.app, ["short_1", "short_2", "short_3"], key="resume-key-1", now=now
            )

        # First 2 moved items must already be visible in recent trashed
        mid_recent = ae.list_recent_trashed(self.app, days=30, now=now)
        self.assertEqual({item["assetId"] for item in mid_recent["items"]}, {"short_1", "short_2"})
        ledger_path = self.state_dir / ae.RECEIPTS_SUBPATH
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        self.assertEqual(ledger["keys"]["resume-key-1"]["status"], "applying")
        self.assertEqual(set(ledger["keys"]["resume-key-1"]["doneAssetIds"]), {"short_1", "short_2"})

        # Resume with the same key: only short_3 moves, no duplicates
        move_calls.clear()

        def recording_move(source: Path, *, candidate_number: str) -> str:
            move_calls.append(source.name)
            return orig_move(source, candidate_number=candidate_number)

        self.backend.move_to_trash = recording_move  # type: ignore[method-assign]
        resumed = ae.clean_redundant(
            self.app, ["short_1", "short_2", "short_3"], key="resume-key-1", now=now
        )
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(move_calls, ["s3.mp4"])
        self.assertEqual(len(resumed["receipts"]), 3)
        self.assertEqual({r["assetId"] for r in resumed["receipts"]}, {"short_1", "short_2", "short_3"})

        final_recent = ae.list_recent_trashed(self.app, days=30, now=now)
        self.assertEqual(final_recent["total"], 3)
        self.assertEqual(len({item["receiptId"] for item in final_recent["items"]}), 3)

    def test_list_cleanable_skips_hashing_and_clean_redundant_hashes_only_selected_and_keep(self) -> None:
        from datetime import datetime, timezone
        from intake import archive_eviction as ae

        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        dup_bytes = b"exact-dup-50-payload"
        keep_path, dup_sha = self._write_asset_file(self.media_root, "dup50/keep.jpg", dup_bytes)
        assets = [
            self._build_asset(
                "dup_keep", "dup50/keep.jpg", dup_sha, len(dup_bytes),
                title="原图", captured_at="2026-12-01T00:00:00Z",
            )
        ]
        dup_paths: dict[str, Path] = {}
        for i in range(50):
            rel = f"dup50/copy_{i:02d}.jpg"
            p, _ = self._write_asset_file(self.media_root, rel, dup_bytes)
            dup_paths[f"dup_{i:02d}"] = p
            assets.append(
                self._build_asset(
                    f"dup_{i:02d}", rel, dup_sha, len(dup_bytes),
                    title=f"副本{i:02d}", captured_at=f"2026-12-02T00:{i:02d}:00Z",
                )
            )
        self._save_assets(assets)

        hashed: list[Path] = []
        orig_hash = ae.file_sha256

        def counting_hash(path: Path, *args: Any, **kwargs: Any) -> str:
            hashed.append(Path(path).resolve())
            return orig_hash(path, *args, **kwargs)

        with patch.object(ae, "file_sha256", side_effect=counting_hash):
            listing = ae.list_cleanable(self.app)
            self.assertEqual(len(listing["exact_dup"]), 50)
            self.assertTrue(all(item["canClean"] for item in listing["exact_dup"]))
            self.assertEqual(hashed, [])

            # Size mismatch is still caught on listing without hashing
            dup_paths["dup_05"].write_bytes(b"different-size")
            listing2 = ae.list_cleanable(self.app)
            item_05 = next(x for x in listing2["exact_dup"] if x["assetId"] == "dup_05")
            self.assertFalse(item_05["canClean"])
            self.assertEqual(item_05["blockedCode"], "source_size_mismatch")
            self.assertEqual(hashed, [])
            dup_paths["dup_05"].write_bytes(dup_bytes)

            # Moving 2 items hashes only those 2 items and their kept file
            hashed.clear()
            res = ae.clean_redundant(self.app, ["dup_00", "dup_01"], key="hash-count-1", now=now)
            self.assertEqual(res["status"], "completed")
            expected = {dup_paths["dup_00"].resolve(), dup_paths["dup_01"].resolve(), keep_path.resolve()}
            self.assertEqual(set(hashed), expected)

    def test_load_index_permission_error_direct_and_chained_returns_folder_denied(self) -> None:
        from intake import archive_eviction as ae
        from intake import asset_library_index, project_usage

        ctx = SimpleNamespace(app=self.app, headers={})

        with (
            patch.object(project_usage, "assets_in_use", return_value={}),
            patch.object(asset_library_index, "load_index", side_effect=PermissionError("direct")),
        ):
            status, body = ae._handle_binding(ctx, "footage.clean.list", {})
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "folder_denied")
        self.assertEqual(body["error"]["message"], "素材库所在的文件夹不让读")

        def _raise_chained(_path: Path):
            try:
                raise PermissionError("chained")
            except PermissionError as exc:
                raise asset_library_index.AssetIndexError("unreadable index") from exc

        with (
            patch.object(project_usage, "assets_in_use", return_value={}),
            patch.object(asset_library_index, "load_index", side_effect=_raise_chained),
        ):
            status2, body2 = ae._handle_binding(ctx, "footage.clean.list", {})
        self.assertEqual(status2, 403)
        self.assertEqual(body2["error"]["code"], "folder_denied")
        self.assertEqual(body2["error"]["message"], "素材库所在的文件夹不让读")


if __name__ == "__main__":
    unittest.main()

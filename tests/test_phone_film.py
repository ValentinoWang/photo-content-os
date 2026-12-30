#!/usr/bin/env python3
"""Tests for P04: safe Mac-side import of finalized film into Photos library."""
from __future__ import annotations

import fcntl
import hashlib
import io
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from studio.roughcut import film_store

SWIFT_SOURCE = ROOT / "scripts" / "intake" / "photos_album" / "PhotosAlbumExport.swift"

# Patterns that must never leak into logs, errors, CLI output, or public receipts.
_PHOTOS_ID_RE = re.compile(r"(?:FAKE-FILM-ASSET-[A-Za-z0-9_-]+|/L0/001\b|\bPHAsset\b)")
_ALBUM_NAME_RE = re.compile(r"(?:特别好|建议删|进制作台)")
_PATH_PREFIX_RE = re.compile(r"/(?:Users|Volumes|private|tmp|var|home|root)/")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_fake_mp4_bytes(tag: str) -> bytes:
    """Create deterministic synthetic MP4-like bytes (starts with valid ftyp box)."""
    header = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
    body = f"synthetic-film-payload-{tag}-".encode("utf-8") * 32
    return header + body


def _receive_synthetic_film(
    state_dir: Path,
    *,
    project_id: str,
    src_path: Path,
    export_id: str,
    state: str = "ready",
    checks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    sha = _sha256_bytes(src_path.read_bytes())

    def fake_checker(video: Path, **kwargs: Any) -> dict[str, Any]:
        return {
            "state": state,
            "checks": checks
            if checks is not None
            else [
                {"id": "sound", "title": "声音", "status": "pass", "detail": "音画同步", "errorCodes": []},
                {"id": "picture", "title": "画面", "status": "pass", "detail": "正常", "errorCodes": []},
                {"id": "duration", "title": "时长", "status": "pass", "detail": "正常", "errorCodes": []},
                {"id": "cuts", "title": "剪点", "status": "unknown", "detail": "未核对", "errorCodes": []},
                {"id": "subtitles", "title": "字幕", "status": "unknown", "detail": "未核对", "errorCodes": []},
            ],
            "summary": {},
            "meta": {"durationSeconds": 12.5, "width": 1080, "height": 1920, "fps": 30.0},
            "errorCodes": [],
        }

    return film_store.receive_film(
        state_dir,
        project_id=project_id,
        revision=1,
        source_kind="manual",
        export_id=export_id,
        local_ref=src_path,
        sha256=sha,
        check_runner=fake_checker,
    )


def _write_project_store(state_dir: Path, project_ids: list[str]) -> Path:
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / "creative-projects.json"
    payload = {
        "schema_version": 1,
        "revision": 1,
        "projects": [
            {"id": pid, "title": f"作品-{pid}", "revision": 1}
            for pid in project_ids
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


class FakePhotosLibrary:
    """In-memory PhotoKit stand-in for testing Mac film import without touching real Photos."""

    def __init__(self, *, authorization: str = "authorized") -> None:
        self.authorization = authorization
        self.assets: list[dict[str, Any]] = []
        self.albums_created: list[str] = []
        self.calls: list[dict[str, Any]] = []
        self.import_calls = 0
        self.check_calls = 0
        self._seq = 0
        # Fault injection hooks
        self.next_import_fault: str | None = None
        self.next_check_override: dict[str, Any] | None = None

    def _parse_args(self, args: list[str]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        i = 0
        while i < len(args):
            k = args[i]
            if k == "--prompt":
                out["prompt"] = True
                i += 1
            elif k.startswith("--") and i + 1 < len(args):
                out[k[2:]] = args[i + 1]
                i += 2
            else:
                i += 1
        return out

    def launcher(self, app_path: Path, helper_args: list[str], result_path: Path, timeout: int | None) -> int:
        parsed = self._parse_args(helper_args)
        mode = parsed.get("mode", "")
        self.calls.append({"mode": mode, "args": list(helper_args), "timeout": timeout})

        if mode == "status":
            if self.authorization == "timeout":
                payload = {
                    "ok": False,
                    "mode": "status",
                    "code": "auth_timeout",
                    "authorization": "not_determined",
                    "message": "等待照片授权超时。",
                }
                result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                return 1
            payload = {
                "ok": self.authorization == "authorized",
                "mode": "status",
                "code": "ok" if self.authorization == "authorized" else f"auth_{self.authorization}",
                "authorization": self.authorization,
                "limited": self.authorization == "limited",
                "album": parsed.get("album", ""),
                "album_found": None,
                "album_count": None,
                "asset_count": None,
            }
            result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 0 if payload["ok"] else 1

        if mode == "film-check":
            self.check_calls += 1
            if self.next_check_override is not None:
                override = self.next_check_override
                self.next_check_override = None
                if override.get("_raise_timeout"):
                    raise subprocess.TimeoutExpired(cmd="fake-helper", timeout=timeout or 1)
                if override.get("_no_result"):
                    return 1
                result_path.write_text(json.dumps(override, ensure_ascii=False), encoding="utf-8")
                return 0 if override.get("ok") else 1

            if self.authorization == "timeout":
                payload = {
                    "ok": False,
                    "mode": "film-check",
                    "code": "auth_timeout",
                    "authorization": "not_determined",
                    "message": "等待照片授权超时。",
                }
                result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                return 1
            if self.authorization != "authorized":
                payload = {
                    "ok": False,
                    "mode": "film-check",
                    "code": f"auth_{self.authorization}",
                    "authorization": self.authorization,
                    "limited": self.authorization == "limited",
                    "message": "未获得完整照片库访问权限。",
                }
                result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                return 1

            asset_id = parsed.get("asset-id")
            if asset_id:
                matches = [a for a in self.assets if a["localIdentifier"] == asset_id]
            else:
                exp_name = parsed.get("expected-filename", "")
                exp_size = int(parsed["expected-size"]) if "expected-size" in parsed else None
                matches = [
                    a
                    for a in self.assets
                    if a["originalFilename"] == exp_name and (exp_size is None or a["byteSize"] == exp_size)
                ]
            if len(matches) == 1:
                payload = {
                    "ok": True,
                    "mode": "film-check",
                    "code": "ok",
                    "authorization": "authorized",
                    "state": "present",
                    "matched_count": 1,
                    "localIdentifier": matches[0]["localIdentifier"],
                }
            elif len(matches) > 1:
                payload = {
                    "ok": True,
                    "mode": "film-check",
                    "code": "ok",
                    "authorization": "authorized",
                    "state": "ambiguous",
                    "matched_count": len(matches),
                }
            else:
                payload = {
                    "ok": True,
                    "mode": "film-check",
                    "code": "ok",
                    "authorization": "authorized",
                    "state": "absent",
                    "matched_count": 0,
                }
            result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 0

        if mode == "film-import":
            self.import_calls += 1
            fault = self.next_import_fault
            self.next_import_fault = None

            # Verify lock and deadline arguments are always passed by Python.
            app_lock_path = parsed.get("app-lock", "")
            if Path(app_lock_path).name != ".film-import.app.lock":
                result_path.write_text(
                    json.dumps({"ok": False, "mode": "film-import", "code": "invalid_argument", "message": "缺少导入锁。"}),
                    encoding="utf-8",
                )
                return 1
            if "deadline" not in parsed:
                result_path.write_text(
                    json.dumps({"ok": False, "mode": "film-import", "code": "invalid_argument", "message": "缺少截止时间。"}),
                    encoding="utf-8",
                )
                return 1

            # Check flock contention on .film-import.app.lock.
            lock_fd = os.open(app_lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    result_path.write_text(
                        json.dumps({
                            "ok": False,
                            "mode": "film-import",
                            "code": "previous_write_running",
                            "message": "上一次导入还未结束。",
                        }),
                        encoding="utf-8",
                    )
                    return 1

                if self.authorization == "timeout":
                    result_path.write_text(
                        json.dumps({
                            "ok": False,
                            "mode": "film-import",
                            "code": "auth_timeout",
                            "authorization": "not_determined",
                            "message": "等待照片授权超时。",
                        }),
                        encoding="utf-8",
                    )
                    return 1

                if self.authorization != "authorized":
                    result_path.write_text(
                        json.dumps({
                            "ok": False,
                            "mode": "film-import",
                            "code": f"auth_{self.authorization}",
                            "authorization": self.authorization,
                            "limited": self.authorization == "limited",
                            "message": "未获得完整照片库访问权限。",
                        }),
                        encoding="utf-8",
                    )
                    return 1

                if fault == "crash_before_write":
                    # Simulates power loss before Photos commits anything.
                    return 137

                if fault == "timeout_before_write":
                    raise subprocess.TimeoutExpired(cmd="fake-helper", timeout=timeout or 1)

                video_path = Path(parsed["video"])
                raw_bytes = video_path.read_bytes()
                self._seq += 1
                lid = f"FAKE-FILM-ASSET-{self._seq:04d}/L0/001"
                self.assets.append(
                    {
                        "localIdentifier": lid,
                        "mediaType": "video",
                        "originalFilename": video_path.name,
                        "byteSize": len(raw_bytes),
                        "sha256": _sha256_bytes(raw_bytes),
                    }
                )

                if fault == "crash_after_write_no_result":
                    # Simulates power loss right after Photos committed, before result.json is written.
                    return 137

                if fault == "timeout_after_write":
                    raise subprocess.TimeoutExpired(cmd="fake-helper", timeout=timeout or 1)

                payload = {
                    "ok": True,
                    "mode": "film-import",
                    "code": "ok",
                    "authorization": "authorized",
                    "limited": False,
                    "localIdentifier": lid,
                    "readback_verified": True,
                    "byteSize": len(raw_bytes),
                }
                result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

                if fault == "crash_after_result_written":
                    # Simulate caller crash between result.json written and ledger receipt update.
                    raise RuntimeError("simulated_power_loss_after_result_written")

                return 0
            finally:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                finally:
                    os.close(lock_fd)

        raise AssertionError(f"unexpected helper mode: {mode}")


class TestPhoneFilmImport(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test-phone-film-")
        self.tmp_dir = Path(self._tmp.name)
        self.media_root = self.tmp_dir / "media"
        self.media_root.mkdir(parents=True, exist_ok=True)
        self.state_dir = self.tmp_dir / "studio-state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.src_dir = self.tmp_dir / "sources"
        self.src_dir.mkdir(parents=True, exist_ok=True)
        self.project_id = "proj-p04-demo"
        _write_project_store(self.state_dir, [self.project_id])

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_video(self, name: str, tag: str) -> Path:
        p = self.src_dir / name
        p.write_bytes(_make_fake_mp4_bytes(tag))
        return p

    def _assert_privacy_clean(self, obj: Any, *, forbidden_extra: list[str] | None = None) -> None:
        text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
        self.assertIsNone(_PHOTOS_ID_RE.search(text), f"Photos ID leaked: {text}")
        self.assertIsNone(_ALBUM_NAME_RE.search(text), f"Album name leaked: {text}")
        self.assertIsNone(_PATH_PREFIX_RE.search(text), f"Filesystem path leaked: {text}")
        self.assertNotIn("synthetic-film-payload-", text, "Raw video content leaked")
        self.assertNotIn(str(self.media_root), text, "media_root leaked")
        self.assertNotIn(str(self.state_dir), text, "state_dir leaked")
        for extra in forbidden_extra or []:
            self.assertNotIn(extra, text, f"Forbidden token {extra!r} leaked")

    def test_happy_path_imports_only_current_final_once_and_preserves_original_video(self) -> None:
        from scripts.intake import phone_film

        v1_src = self._make_video("draft-v1.mp4", "v1-draft")
        v2_src = self._make_video("final-v2.mp4", "v2-final")
        _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v1_src, export_id="exp-v1")
        rec_v2 = _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v2_src, export_id="exp-v2")
        film_store.set_final(self.state_dir, project_id=self.project_id, version_id=rec_v2["versionId"])

        stored_v2 = Path(
            film_store.show_film(
                self.state_dir, project_id=self.project_id, version_id=rec_v2["versionId"], include_stored_path=True
            )["storedPath"]
        )
        before_bytes = stored_v2.read_bytes()
        before_sha = _sha256_bytes(before_bytes)

        fake_lib = FakePhotosLibrary()

        # Without explicit confirm -> rejected, zero writes.
        res_no_confirm = phone_film.import_final(
            self.project_id,
            confirm=False,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(res_no_confirm["ok"])
        self.assertEqual(res_no_confirm["code"], "confirm_required")
        self.assertEqual(fake_lib.import_calls, 0)
        self.assertEqual(len(fake_lib.assets), 0)
        self._assert_privacy_clean(res_no_confirm)

        # Confirmed import -> imports current final once.
        log_buf = io.StringIO()
        handler = logging.StreamHandler(log_buf)
        logger = logging.getLogger("scripts.intake.phone_film")
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
        try:
            res1 = phone_film.import_final(
                self.project_id,
                confirm=True,
                state_dir=self.state_dir,
                media_root=self.media_root,
                launcher=fake_lib.launcher,
            )
            # Duplicate click -> deduped, zero extra helper calls.
            res2 = phone_film.import_final(
                self.project_id,
                confirm=True,
                state_dir=self.state_dir,
                media_root=self.media_root,
                launcher=fake_lib.launcher,
            )
        finally:
            logger.removeHandler(handler)

        self.assertTrue(res1["ok"], res1)
        self.assertEqual(res1["code"], "imported")
        self.assertTrue(res1["imported"])
        self.assertFalse(res1["deduped"])
        self.assertEqual(res1["versionId"], rec_v2["versionId"])
        self.assertEqual(res1["finalVersionId"], rec_v2["versionId"])
        self.assertEqual(res1["sha256"], before_sha)
        self.assertFalse(res1["uploaded"])
        self.assertFalse(res1["albumCreated"])
        self.assertRegex(res1["receiptId"], r"^[0-9a-f]{32}$")

        self.assertTrue(res2["ok"], res2)
        self.assertEqual(res2["code"], "already_imported")
        self.assertFalse(res2["imported"])
        self.assertTrue(res2["deduped"])
        self.assertEqual(res2["receiptId"], res1["receiptId"])

        # Only current final imported once, no third album, original file untouched.
        self.assertEqual(fake_lib.import_calls, 1)
        self.assertEqual(len(fake_lib.assets), 1)
        self.assertEqual(fake_lib.assets[0]["sha256"], before_sha)
        self.assertEqual(fake_lib.albums_created, [])
        self.assertEqual(stored_v2.read_bytes(), before_bytes)

        # Privacy check on public receipts and logs.
        self._assert_privacy_clean(res1, forbidden_extra=[fake_lib.assets[0]["localIdentifier"]])
        self._assert_privacy_clean(res2, forbidden_extra=[fake_lib.assets[0]["localIdentifier"]])
        self._assert_privacy_clean(log_buf.getvalue(), forbidden_extra=[fake_lib.assets[0]["localIdentifier"]])

        # Private local ledger keeps mapping with 0600 permissions inside 0700 dir.
        state_root = self.media_root / ".desk-state" / "phone-film"
        ledger_path = state_root / "film-import-ledger.json"
        self.assertEqual(stat.S_IMODE(state_root.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(ledger_path.stat().st_mode), 0o600)
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        rec_key = f"{self.project_id}:{rec_v2['versionId']}"
        self.assertEqual(ledger["imports"][rec_key]["assetLocalIdentifier"], fake_lib.assets[0]["localIdentifier"])

    def test_rejects_draft_unfinalized_non_final_and_failed_check_versions(self) -> None:
        from scripts.intake import phone_film

        fake_lib = FakePhotosLibrary()
        v1_src = self._make_video("draft.mp4", "draft-only")
        rec_v1 = _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v1_src, export_id="exp-draft")

        # 1. Draft (no finalVersionId) rejected.
        r_draft = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_draft["ok"])
        self.assertEqual(r_draft["code"], "not_final")
        self.assertEqual(fake_lib.import_calls, 0)
        self._assert_privacy_clean(r_draft)

        # 2. Finalize v2, then explicitly ask to import draft v1 -> rejected.
        v2_src = self._make_video("v2.mp4", "v2-good")
        rec_v2 = _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v2_src, export_id="exp-v2")
        film_store.set_final(self.state_dir, project_id=self.project_id, version_id=rec_v2["versionId"])

        r_old = phone_film.import_final(
            self.project_id,
            version_id=rec_v1["versionId"],
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_old["ok"])
        self.assertEqual(r_old["code"], "version_mismatch")
        self.assertEqual(fake_lib.import_calls, 0)
        self._assert_privacy_clean(r_old)

        # 3. Tamper final version's state in ledger to check_failed -> rejected.
        ledger_path = film_store._safe_project_dir(self.state_dir, self.project_id) / "films.json"
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        for row in ledger["versions"]:
            if row["versionId"] == rec_v2["versionId"]:
                row["state"] = "check_failed"
        ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")

        r_failed = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_failed["ok"])
        self.assertEqual(r_failed["code"], "version_failed")
        self.assertEqual(fake_lib.import_calls, 0)
        self._assert_privacy_clean(r_failed)

    def test_rejects_missing_project_wrong_ownership_and_unreadable_stores_be11(self) -> None:
        from scripts.intake import phone_film

        fake_lib = FakePhotosLibrary()

        # 1. Invalid project ID format.
        r_bad_id = phone_film.import_final(
            "../escape",
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_bad_id["ok"])
        self.assertEqual(r_bad_id["code"], "film_invalid")
        self._assert_privacy_clean(r_bad_id)

        # 2. Project absent in creative-projects.json.
        r_missing_proj = phone_film.import_final(
            "proj-does-not-exist",
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_missing_proj["ok"])
        self.assertEqual(r_missing_proj["code"], "project_not_found")
        self._assert_privacy_clean(r_missing_proj)

        # 3. Corrupt creative-projects.json -> BE-11 unreadable, NOT absent.
        proj_store_path = self.state_dir / "creative-projects.json"
        original_store_text = proj_store_path.read_text(encoding="utf-8")
        proj_store_path.write_text("{corrupt-json", encoding="utf-8")
        r_store_corrupt = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_store_corrupt["ok"])
        self.assertEqual(r_store_corrupt["code"], "project_store_unreadable")
        self._assert_privacy_clean(r_store_corrupt)
        proj_store_path.write_text(original_store_text, encoding="utf-8")

        # 4. Version ownership mismatch (version record claims another projectId).
        v_src = self._make_video("owned.mp4", "owned-1")
        rec = _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v_src, export_id="exp-own")
        film_store.set_final(self.state_dir, project_id=self.project_id, version_id=rec["versionId"])

        ledger_path = film_store._safe_project_dir(self.state_dir, self.project_id) / "films.json"
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        ledger["versions"][0]["projectId"] = "other-project-id"
        ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")

        r_owner = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_owner["ok"])
        self.assertEqual(r_owner["code"], "version_ownership_mismatch")
        self._assert_privacy_clean(r_owner)

        # 5. Corrupt films.json -> BE-11 films_unreadable.
        ledger_path.write_text("{broken-films-json", encoding="utf-8")
        r_films_corrupt = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_films_corrupt["ok"])
        self.assertEqual(r_films_corrupt["code"], "films_unreadable")
        self.assertEqual(fake_lib.import_calls, 0)
        self._assert_privacy_clean(r_films_corrupt)

    def test_rejects_path_out_of_bounds_symlink_missing_and_tampered_content(self) -> None:
        from scripts.intake import phone_film

        fake_lib = FakePhotosLibrary()
        v_src = self._make_video("managed.mp4", "managed-1")
        rec = _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v_src, export_id="exp-m1")
        film_store.set_final(self.state_dir, project_id=self.project_id, version_id=rec["versionId"])

        ledger_path = film_store._safe_project_dir(self.state_dir, self.project_id) / "films.json"
        orig_ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        managed_path = Path(orig_ledger["versions"][0]["storedPath"])
        orig_bytes = managed_path.read_bytes()

        # 1. storedPath points outside managed directory (same content hash!).
        outside_file = self.tmp_dir / "outside-film.mp4"
        outside_file.write_bytes(orig_bytes)
        tampered_ledger = json.loads(json.dumps(orig_ledger))
        tampered_ledger["versions"][0]["storedPath"] = str(outside_file)
        ledger_path.write_text(json.dumps(tampered_ledger, ensure_ascii=False, indent=2), encoding="utf-8")

        r_oob = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_oob["ok"])
        self.assertEqual(r_oob["code"], "path_out_of_bounds")
        self.assertEqual(fake_lib.import_calls, 0)
        self._assert_privacy_clean(r_oob)

        # Restore ledger.
        ledger_path.write_text(json.dumps(orig_ledger, ensure_ascii=False, indent=2), encoding="utf-8")

        # 2. Managed path replaced by symlink to outside file -> path_out_of_bounds.
        managed_path.unlink()
        managed_path.symlink_to(outside_file)
        r_sym = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_sym["ok"])
        self.assertEqual(r_sym["code"], "path_out_of_bounds")
        self.assertEqual(fake_lib.import_calls, 0)
        self._assert_privacy_clean(r_sym)

        # 3. Managed file missing -> film_missing.
        managed_path.unlink()
        r_miss = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_miss["ok"])
        self.assertEqual(r_miss["code"], "film_missing")
        self.assertEqual(fake_lib.import_calls, 0)
        self._assert_privacy_clean(r_miss)

        # 4. Content tampered (same size or different size) -> film_content_mismatch.
        managed_path.write_bytes(b"X" * len(orig_bytes))
        r_hash = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_hash["ok"])
        self.assertEqual(r_hash["code"], "film_content_mismatch")
        self.assertEqual(fake_lib.import_calls, 0)
        self._assert_privacy_clean(r_hash)

    def test_version_swap_imports_new_final_and_blocks_old_version(self) -> None:
        from scripts.intake import phone_film

        fake_lib = FakePhotosLibrary()
        v1_src = self._make_video("swap-v1.mp4", "swap-v1")
        v2_src = self._make_video("swap-v2.mp4", "swap-v2")
        rec_v1 = _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v1_src, export_id="exp-s1")
        film_store.set_final(self.state_dir, project_id=self.project_id, version_id=rec_v1["versionId"])

        r1 = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["code"], "imported")
        self.assertEqual(len(fake_lib.assets), 1)

        # Swap finalVersionId to v2.
        rec_v2 = _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v2_src, export_id="exp-s2")
        film_store.set_final(self.state_dir, project_id=self.project_id, version_id=rec_v2["versionId"])

        # Requesting old version v1 explicitly is rejected.
        r_old = phone_film.import_final(
            self.project_id,
            version_id=rec_v1["versionId"],
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_old["ok"])
        self.assertEqual(r_old["code"], "version_mismatch")
        self.assertEqual(len(fake_lib.assets), 1)

        # Importing current final v2 succeeds once, then dedupes.
        r2 = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["code"], "imported")
        self.assertEqual(r2["versionId"], rec_v2["versionId"])
        self.assertEqual(len(fake_lib.assets), 2)

        r2_dup = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertTrue(r2_dup["ok"])
        self.assertEqual(r2_dup["code"], "already_imported")
        self.assertEqual(len(fake_lib.assets), 2)

    def test_auth_denied_limited_restricted_not_determined_and_timeout_zero_writes(self) -> None:
        from scripts.intake import phone_film

        v_src = self._make_video("auth.mp4", "auth-case")
        rec = _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v_src, export_id="exp-auth")
        film_store.set_final(self.state_dir, project_id=self.project_id, version_id=rec["versionId"])

        for auth_state, expected_code in (
            ("denied", "auth_denied"),
            ("limited", "auth_limited"),
            ("restricted", "auth_restricted"),
            ("not_determined", "auth_not_determined"),
            ("timeout", "auth_timeout"),
        ):
            fake_lib = FakePhotosLibrary(authorization=auth_state)
            res = phone_film.import_final(
                self.project_id,
                confirm=True,
                state_dir=self.state_dir,
                media_root=self.media_root,
                launcher=fake_lib.launcher,
            )
            self.assertFalse(res["ok"], f"auth={auth_state} unexpectedly succeeded: {res}")
            self.assertEqual(res["code"], expected_code)
            self.assertEqual(len(fake_lib.assets), 0)
            self._assert_privacy_clean(res)

        # Once user grants full access, import succeeds cleanly without getting stuck on prior auth failure.
        ok_lib = FakePhotosLibrary(authorization="authorized")
        res_ok = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=ok_lib.launcher,
        )
        self.assertTrue(res_ok["ok"], res_ok)
        self.assertEqual(res_ok["code"], "imported")
        self.assertEqual(len(ok_lib.assets), 1)

    def test_power_loss_after_write_reconciles_without_reimporting(self) -> None:
        from scripts.intake import phone_film

        v_src = self._make_video("power-after.mp4", "power-after")
        rec = _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v_src, export_id="exp-pa")
        film_store.set_final(self.state_dir, project_id=self.project_id, version_id=rec["versionId"])

        # Subcase A: Crash after Photos committed, before result.json was written.
        fake_lib = FakePhotosLibrary()
        fake_lib.next_import_fault = "crash_after_write_no_result"
        r_crash = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_crash["ok"])
        self.assertEqual(r_crash["code"], "import_outcome_unknown")
        self.assertEqual(len(fake_lib.assets), 1)
        self.assertEqual(fake_lib.import_calls, 1)
        self._assert_privacy_clean(r_crash, forbidden_extra=[fake_lib.assets[0]["localIdentifier"]])

        # Retry: must reconcile via film-check and NOT call film-import again!
        r_retry = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertTrue(r_retry["ok"], r_retry)
        self.assertEqual(r_retry["code"], "reconciled")
        self.assertFalse(r_retry["imported"])
        self.assertTrue(r_retry["deduped"])
        self.assertEqual(fake_lib.import_calls, 1)
        self.assertEqual(fake_lib.check_calls, 1)
        self.assertEqual(len(fake_lib.assets), 1)
        self._assert_privacy_clean(r_retry, forbidden_extra=[fake_lib.assets[0]["localIdentifier"]])

        # Third call is now already_imported with 0 helper calls.
        r_third = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertTrue(r_third["ok"])
        self.assertEqual(r_third["code"], "already_imported")
        self.assertEqual(fake_lib.import_calls, 1)
        self.assertEqual(fake_lib.check_calls, 1)

    def test_power_loss_after_result_json_written_recovers_exact_asset_without_reimport(self) -> None:
        from scripts.intake import phone_film

        v_src = self._make_video("power-result.mp4", "power-result")
        rec = _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v_src, export_id="exp-pr")
        film_store.set_final(self.state_dir, project_id=self.project_id, version_id=rec["versionId"])

        fake_lib = FakePhotosLibrary()
        fake_lib.next_import_fault = "crash_after_result_written"
        r_crash = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_crash["ok"])
        self.assertEqual(r_crash["code"], "import_outcome_unknown")
        self.assertEqual(len(fake_lib.assets), 1)
        self._assert_privacy_clean(r_crash, forbidden_extra=[fake_lib.assets[0]["localIdentifier"]])

        # Restart recovers from deterministic intent result.json + read-only --asset-id verify -> 0 extra imports.
        r_rec = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertTrue(r_rec["ok"], r_rec)
        self.assertEqual(r_rec["code"], "reconciled")
        self.assertFalse(r_rec["imported"])
        self.assertEqual(fake_lib.import_calls, 1)
        self.assertEqual(fake_lib.check_calls, 1)
        self.assertIn("--asset-id", fake_lib.calls[-1]["args"])
        self.assertEqual(len(fake_lib.assets), 1)
        self._assert_privacy_clean(r_rec, forbidden_extra=[fake_lib.assets[0]["localIdentifier"]])

    def test_power_loss_unknown_or_ambiguous_check_blocks_blind_reimport(self) -> None:
        from scripts.intake import phone_film

        v_src = self._make_video("power-unknown.mp4", "power-unknown")
        rec = _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v_src, export_id="exp-pu")
        film_store.set_final(self.state_dir, project_id=self.project_id, version_id=rec["versionId"])

        fake_lib = FakePhotosLibrary()
        fake_lib.next_import_fault = "timeout_after_write"
        r1 = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["code"], "import_outcome_unknown")
        self.assertEqual(len(fake_lib.assets), 1)

        # If film-check returns unknown or ambiguous -> MUST NOT blindly re-import!
        for check_state in ("unknown", "ambiguous"):
            fake_lib.next_check_override = {
                "ok": True,
                "mode": "film-check",
                "code": "ok",
                "authorization": "authorized",
                "state": check_state,
                "matched_count": 2 if check_state == "ambiguous" else 0,
            }
            r_blk = phone_film.import_final(
                self.project_id,
                confirm=True,
                state_dir=self.state_dir,
                media_root=self.media_root,
                launcher=fake_lib.launcher,
            )
            self.assertFalse(r_blk["ok"])
            self.assertEqual(r_blk["code"], "import_outcome_unknown")
            self.assertEqual(fake_lib.import_calls, 1)
            self.assertEqual(len(fake_lib.assets), 1)
            self._assert_privacy_clean(r_blk)

        # Corrupt local ledger -> BE-11 ledger_unreadable, zero writes.
        ledger_path = self.media_root / ".desk-state" / "phone-film" / "film-import-ledger.json"
        ledger_path.write_text("{corrupt-ledger", encoding="utf-8")
        r_corrupt = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r_corrupt["ok"])
        self.assertEqual(r_corrupt["code"], "ledger_unreadable")
        self.assertEqual(fake_lib.import_calls, 1)
        self._assert_privacy_clean(r_corrupt)

    def test_power_loss_before_write_reconciles_absent_and_imports_once(self) -> None:
        from scripts.intake import phone_film

        v_src = self._make_video("power-before.mp4", "power-before")
        rec = _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v_src, export_id="exp-pb")
        film_store.set_final(self.state_dir, project_id=self.project_id, version_id=rec["versionId"])

        fake_lib = FakePhotosLibrary()
        fake_lib.next_import_fault = "crash_before_write"
        r1 = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["code"], "import_outcome_unknown")
        self.assertEqual(len(fake_lib.assets), 0)

        # Retry: film-check proves absent -> proceeds to import once!
        r2 = phone_film.import_final(
            self.project_id,
            confirm=True,
            state_dir=self.state_dir,
            media_root=self.media_root,
            launcher=fake_lib.launcher,
        )
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(r2["code"], "imported")
        self.assertTrue(r2["imported"])
        self.assertEqual(fake_lib.check_calls, 1)
        self.assertEqual(len(fake_lib.assets), 1)

    def test_concurrent_click_and_previous_helper_lock_block_extra_write(self) -> None:
        from scripts.intake import phone_film

        v_src = self._make_video("lock.mp4", "lock-case")
        rec = _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v_src, export_id="exp-lock")
        film_store.set_final(self.state_dir, project_id=self.project_id, version_id=rec["versionId"])

        state_root = self.media_root / ".desk-state" / "phone-film"
        state_root.mkdir(parents=True, exist_ok=True)
        fake_lib = FakePhotosLibrary()

        # 1. Outer Python lock held (double-click while in flight).
        lock_file = state_root / ".phone-film.lock"
        fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            r_busy = phone_film.import_final(
                self.project_id,
                confirm=True,
                state_dir=self.state_dir,
                media_root=self.media_root,
                launcher=fake_lib.launcher,
            )
            self.assertFalse(r_busy["ok"])
            self.assertEqual(r_busy["code"], "busy")
            self.assertEqual(fake_lib.import_calls, 0)
            self._assert_privacy_clean(r_busy)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        # 2. Helper process .film-import.app.lock still held -> previous_write_running.
        app_lock = state_root / ".film-import.app.lock"
        afd = os.open(str(app_lock), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(afd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            r_prev = phone_film.import_final(
                self.project_id,
                confirm=True,
                state_dir=self.state_dir,
                media_root=self.media_root,
                launcher=fake_lib.launcher,
            )
            self.assertFalse(r_prev["ok"])
            self.assertEqual(r_prev["code"], "previous_write_running")
            self.assertEqual(fake_lib.import_calls, 0)
            self._assert_privacy_clean(r_prev)
        finally:
            fcntl.flock(afd, fcntl.LOCK_UN)
            os.close(afd)

    def test_non_darwin_without_fake_launcher_fails_closed_cannot_spoof_real_import(self) -> None:
        from scripts.intake import phone_film

        v_src = self._make_video("linux-check.mp4", "linux-check")
        rec = _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v_src, export_id="exp-lin")
        film_store.set_final(self.state_dir, project_id=self.project_id, version_id=rec["versionId"])

        with mock.patch("scripts.intake.photos_album_pull.sys.platform", "linux"):
            res = phone_film.import_final(
                self.project_id,
                confirm=True,
                state_dir=self.state_dir,
                media_root=self.media_root,
                launcher=None,
            )
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "unsupported_platform")
        self._assert_privacy_clean(res)

    def test_cli_import_and_status_with_privacy_clean_output(self) -> None:
        from scripts.intake import phone_film

        v_src = self._make_video("cli.mp4", "cli-case")
        rec = _receive_synthetic_film(self.state_dir, project_id=self.project_id, src_path=v_src, export_id="exp-cli")
        film_store.set_final(self.state_dir, project_id=self.project_id, version_id=rec["versionId"])
        fake_lib = FakePhotosLibrary()

        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with mock.patch("scripts.intake.photos_album_pull.launch_helper_app", side_effect=fake_lib.launcher):
            with mock.patch("scripts.intake.photos_album_pull.build_app", return_value={"ok": True, "app_path": str(self.tmp_dir / "Fake.app")}):
                with mock.patch("scripts.intake.photos_album_pull.sys.platform", "darwin"):
                    with redirect_stdout(out_buf), redirect_stderr(err_buf):
                        rc = phone_film.main(
                            [
                                "import",
                                "--project",
                                self.project_id,
                                "--state-dir",
                                str(self.state_dir),
                                "--media-root",
                                str(self.media_root),
                                "--confirm",
                            ]
                        )
        self.assertEqual(rc, 0, out_buf.getvalue() + err_buf.getvalue())
        parsed = json.loads(out_buf.getvalue())
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["code"], "imported")
        self._assert_privacy_clean(out_buf.getvalue(), forbidden_extra=[fake_lib.assets[0]["localIdentifier"]])
        self._assert_privacy_clean(err_buf.getvalue())

        # status subcommand returns receipt state cleanly.
        status_buf = io.StringIO()
        with redirect_stdout(status_buf):
            rc_st = phone_film.main(
                [
                    "status",
                    "--project",
                    self.project_id,
                    "--state-dir",
                    str(self.state_dir),
                    "--media-root",
                    str(self.media_root),
                ]
            )
        self.assertEqual(rc_st, 0)
        st_parsed = json.loads(status_buf.getvalue())
        self.assertTrue(st_parsed["ok"])
        self.assertEqual(st_parsed["state"], "imported")
        self._assert_privacy_clean(status_buf.getvalue(), forbidden_extra=[fake_lib.assets[0]["localIdentifier"]])

    def test_swift_source_film_import_guard_and_background_thread_contract(self) -> None:
        from tests.test_photos_album_pull import PhotosAlbumPullTests

        source = SWIFT_SOURCE.read_text(encoding="utf-8")
        # Must pass the unified strict write policy guard.
        self.assertEqual(PhotosAlbumPullTests._check_swift_photokit_write_policy(source), [])

        # Must run main() on a background queue and leave main thread for PhotoKit callbacks (f22f359).
        self.assertIn("DispatchQueue.global(qos: .userInitiated).async { exit(main()) }", source)
        self.assertIn("dispatchMain()", source)

        # Must expose restricted film-import and read-only film-check modes.
        self.assertIn('"film-import"', source)
        self.assertIn('"film-check"', source)
        self.assertIn("private func handleFilmImport(", source)
        self.assertIn("private func handleFilmCheck(", source)
        self.assertIn(".film-import.app.lock", source)
        self.assertIn("PHAssetChangeRequest.creationRequestForAssetFromVideo(atFileURL:", source)

        # handleFilmCheck must be strictly read-only (zero performChanges, zero requestData).
        code = PhotosAlbumPullTests._strip_swift_comments(source)
        check_start = code.index("private func handleFilmCheck(")
        next_fn = code.find("private func ", check_start + 10)
        check_body = code[check_start:next_fn] if next_fn > 0 else code[check_start:]
        self.assertNotIn("performChanges", check_body)
        self.assertNotIn("requestData(", check_body)
        self.assertNotIn("PHAssetCollectionChangeRequest", check_body)

        # handleFilmImport must NOT create or touch any album.
        imp_start = code.index("private func handleFilmImport(")
        imp_next = code.find("private func ", imp_start + 10)
        imp_body = code[imp_start:imp_next] if imp_next > 0 else code[imp_start:]
        self.assertNotIn("PHAssetCollectionChangeRequest", imp_body)
        self.assertNotIn("addAssets(", imp_body)

        # Negative counter-examples inside film-import MUST be blocked by the source write guard.
        bad_variants = {
            "modify_existing_asset": source + "\nlet _ = PHAssetChangeRequest(for: asset)\n",
            "import_arbitrary_image": source.replace(
                "PHAssetChangeRequest.creationRequestForAssetFromVideo(atFileURL: videoURL)",
                "PHAssetChangeRequest.creationRequestForAssetFromImage(atFileURL: videoURL)",
                1,
            ),
            "mutate_favorite_in_film_import": source.replace(
                "createdAssetID = request?.placeholderForCreatedAsset?.localIdentifier",
                "request?.isFavorite = true\n                createdAssetID = request?.placeholderForCreatedAsset?.localIdentifier",
                1,
            ),
            "create_third_album_in_film_import": source.replace(
                "createdAssetID = request?.placeholderForCreatedAsset?.localIdentifier",
                'let col = PHAssetCollectionChangeRequest.creationRequestForAssetCollection(withTitle: "成片")\n                _ = col\n                createdAssetID = request?.placeholderForCreatedAsset?.localIdentifier',
                1,
            ),
        }
        for label, bad_src in bad_variants.items():
            violations = PhotosAlbumPullTests._check_swift_photokit_write_policy(bad_src)
            self.assertTrue(violations, f"counter-example {label} unexpectedly passed write policy guard")

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("swift"), "requires Linux Swift")
    def test_linux_swift_standin_film_import_lock_deadline_and_symlink_guards(self) -> None:
        """Linux Swift stand-in exercising real pre-write guards only (does NOT replace macOS PhotoKit)."""
        source = SWIFT_SOURCE.read_text(encoding="utf-8")

        def section(start: str, end: str) -> str:
            idx = source.index(start)
            return source[idx : source.index(end, idx)]

        swift = (
            r"""
import Foundation
import Glibc
typealias PHAssetResourceDataRequestID = Int32
typealias PHImageRequestID = Int32
let PHInvalidAssetResourceDataRequestID: Int32 = -1
let PHInvalidImageRequestID: Int32 = -1
enum PHAuthorizationStatus { case authorized, denied, limited, restricted, notDetermined }
func authorizationString(_ s: PHAuthorizationStatus) -> String { "authorized" }
func resolveAuthorization(prompt: Bool) -> (status: PHAuthorizationStatus, timedOut: Bool) { (.authorized, false) }
"""
            + section("@_silgen_name", "private func authorizationString")
            + section("private struct CodedError", "private struct PreviewItemResult")
            + section("private func handleFilmImport(", "        try PHPhotoLibrary.shared().performChangesAndWait")
            + r"""
        return ["ok": true, "code": "would_import"]
    } catch {
        return ["ok": false, "code": "import_failed"]
    }
}

func probe() {
    let dir = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
    let realFile = dir.appendingPathComponent("real.mp4")
    try! Data(repeating: 7, count: 64).write(to: realFile)
    let symFile = dir.appendingPathComponent("sym.mp4")
    try! FileManager.default.createSymbolicLink(at: symFile, withDestinationURL: realFile)

    var opts = CLIOptions()
    opts.mode = "film-import"
    opts.videoPath = symFile.path
    opts.expectedSize = 64
    opts.appLockPath = dir.appendingPathComponent(".film-import.app.lock").path
    opts.deadline = Date().timeIntervalSince1970 + 30
    print(handleFilmImport(opts)["code"]!)

    opts.videoPath = realFile.path
    opts.expectedSize = 999
    print(handleFilmImport(opts)["code"]!)

    opts.expectedSize = 64
    opts.deadline = 1
    print(handleFilmImport(opts)["code"]!)

    // Acquire lock from first call (held until exit) -> second call must report previous_write_running!
    opts.deadline = Date().timeIntervalSince1970 + 30
    print(handleFilmImport(opts)["code"]!)
    print(handleFilmImport(opts)["code"]!)
}
probe()
"""
        )
        swift = swift.replace("Darwin.", "Glibc.")
        proc = subprocess.run(
            ["swift", "-"],
            input=swift,
            text=True,
            cwd=self.tmp_dir,
            capture_output=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            proc.stdout.splitlines(),
            ["path_out_of_bounds", "film_content_mismatch", "helper_timeout", "would_import", "previous_write_running"],
        )


if __name__ == "__main__":
    unittest.main()

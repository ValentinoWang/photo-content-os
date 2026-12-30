from __future__ import annotations

import base64
import errno
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from intake import phone_originals as orig_mod
from intake import photos_album_pull as pull_mod
from media_ops import scan_media_manifest as scanner

GIB = 1024 * 1024 * 1024
FROZEN_ORIGINAL_STATES = frozenset(
    {"queued", "downloading", "done", "failed", "disk_missing", "disk_full"}
)
SECRET_ALBUM_NAME = "私密家庭相册-绝密2026"
PHOTO_CONTENT_MARKER = b"SECRET-RAW-PHOTO-PAYLOAD-MARKER-9981"


def _make_jpeg_bytes(color: tuple[int, int, int]) -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".jpg") as tmp:
        Image.new("RGB", (16, 16), color=color).save(tmp.name, format="JPEG")
        return Path(tmp.name).read_bytes()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _named(orig: str, local_id: str, *, edited: bool = False) -> str:
    p = Path(orig)
    suffix = hashlib.sha256(local_id.encode("utf-8")).hexdigest()[:8]
    tag = "_已修" if edited else ""
    return f"{p.stem}{tag}_{suffix}{p.suffix}"


def _make_item_id(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]


def _make_local_id(index: int) -> str:
    return f"AAAABBBB-CCCC-DDDD-EEEE-{index:012d}/L0/001"


def _flatten_strings(obj: Any) -> list[str]:
    out: list[str] = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            out.append(str(k))
            out.extend(_flatten_strings(v))
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            out.extend(_flatten_strings(item))
    return out


def _assert_sanitized_output(
    test_case: unittest.TestCase,
    payload: Any,
    *,
    forbidden_local_ids: list[str],
    forbidden_substrings: list[str] | None = None,
    allow_paths: bool = False,
) -> None:
    text = json.dumps(payload, ensure_ascii=False)
    for lid in forbidden_local_ids:
        test_case.assertNotIn(lid, text, f"leaked localIdentifier {lid!r} in {text}")
    test_case.assertNotIn("/L0/001", text, f"leaked Photos asset identifier in {text}")
    test_case.assertNotIn(SECRET_ALBUM_NAME, text, f"leaked album name in {text}")
    test_case.assertNotIn(
        PHOTO_CONTENT_MARKER.decode("ascii"),
        text,
        f"leaked raw photo bytes in {text}",
    )
    test_case.assertNotIn(
        _b64(PHOTO_CONTENT_MARKER),
        text,
        f"leaked base64 photo bytes in {text}",
    )
    for sub in forbidden_substrings or []:
        test_case.assertNotIn(sub, text, f"leaked forbidden token {sub!r} in {text}")

    if isinstance(payload, dict) and isinstance(payload.get("originals"), list):
        for entry in payload["originals"]:
            test_case.assertEqual(
                set(entry.keys()),
                {"itemId", "state"},
                f"originals entry must only contain itemId and state, got {entry}",
            )
            test_case.assertIn(
                entry["state"],
                FROZEN_ORIGINAL_STATES,
                f"originals state {entry['state']!r} not in frozen enum",
            )
            test_case.assertRegex(entry["itemId"], r"^[0-9a-f]{32}$")

    if not allow_paths:
        for s in _flatten_strings(payload):
            test_case.assertIsNone(
                re.search(r"/(?:Users|Volumes|private|tmp|var)/", s),
                f"unexpected path leak in sanitized output: {s!r}",
            )


FAKE_SELECTIVE_HELPER = r"""#!/usr/bin/env python3
import base64
import fcntl
import json
import os
import sys
from pathlib import Path


def main() -> int:
    args = sys.argv[1:]
    opts = {}
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--prompt":
            opts["prompt"] = True
            i += 1
        elif a.startswith("--") and i + 1 < len(args):
            opts[a[2:]] = args[i + 1]
            i += 2
        else:
            i += 1

    scenario = json.loads(Path(opts["scenario"]).read_text(encoding="utf-8"))
    mode = opts.get("mode")
    result_path = Path(opts["result"])

    if mode != "export":
        result_path.write_text(
            json.dumps(
                {
                    "ok": False,
                    "mode": mode,
                    "code": "unexpected_mode",
                    "message": f"unexpected mode {mode}",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return 1

    if scenario.get("auth_override"):
        auth = scenario["auth_override"]
        result_path.write_text(
            json.dumps(
                {
                    "ok": False,
                    "mode": "export",
                    "code": f"auth_{auth}",
                    "authorization": auth,
                    "limited": auth == "limited",
                    "message": "auth override",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return 1

    if scenario.get("return_limited_ok"):
        result_path.write_text(
            json.dumps(
                {
                    "ok": True,
                    "mode": "export",
                    "code": "ok",
                    "authorization": "limited",
                    "limited": True,
                    "items": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return 0

    ids_obj = json.loads(Path(opts["ids-file"]).read_text(encoding="utf-8"))
    ids = ids_obj["ids"] if isinstance(ids_obj, dict) else ids_obj
    dest = Path(opts["dest"])
    if not dest.is_dir():
        return 1

    lock_fd = os.open(str(dest / ".app.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        result_path.write_text(
            json.dumps({"ok": False, "mode": "export", "code": "busy", "message": "locked"}),
            encoding="utf-8",
        )
        return 1

    try:
        exports = scenario.get("exports", {})
        items = []
        stopped_reason = None
        serial = 0

        for asset_id in ids:
            spec = exports.get(asset_id)
            if not spec:
                items.append(
                    {
                        "localIdentifier": asset_id,
                        "ok": False,
                        "code": "asset_not_found",
                        "message": "missing in fake library",
                        "resources": [],
                    }
                )
                continue
            if not spec.get("ok", True):
                code = spec.get("code", "export_failed")
                items.append(
                    {
                        "localIdentifier": asset_id,
                        "creationDate": spec.get("creationDate"),
                        "modificationDate": spec.get("modificationDate"),
                        "mediaType": spec.get("mediaType", "image"),
                        "isLivePhoto": spec.get("isLivePhoto", False),
                        "ok": False,
                        "code": code,
                        "message": spec.get("message", "export failed"),
                        "resources": [],
                    }
                )
                if code in {"no_space", "space_unreadable"}:
                    stopped_reason = code
                    break
                continue

            rows = []
            for res in spec.get("resources", []):
                staged = f"{serial:06d}"
                serial += 1
                raw = base64.b64decode(res["content_b64"])
                part_path = dest / f"{staged}.part"
                final_path = dest / staged
                with open(part_path, "wb") as fh:
                    fh.write(raw)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(part_path, final_path)
                rows.append(
                    {
                        "type": res["type"],
                        "originalFilename": res["originalFilename"],
                        "stagedFilename": staged,
                        "bytesWritten": len(raw),
                        "fileSize": len(raw),
                    }
                )
            items.append(
                {
                    "localIdentifier": asset_id,
                    "creationDate": spec.get("creationDate"),
                    "modificationDate": spec.get("modificationDate"),
                    "mediaType": spec.get("mediaType", "image"),
                    "isLivePhoto": spec.get("isLivePhoto", False),
                    "ok": True,
                    "code": "ok",
                    "message": "ok",
                    "resources": rows,
                }
            )

        ok_count = sum(1 for row in items if row.get("ok"))
        fail_count = len(items) - ok_count
        overall_ok = stopped_reason is None and fail_count == 0
        overall_code = stopped_reason or ("partial_failed" if fail_count else "ok")
        payload = {
            "ok": overall_ok,
            "mode": "export",
            "code": overall_code,
            "authorization": "authorized",
            "limited": False,
            "stopped_reason": stopped_reason,
            "requested_count": len(ids),
            "exported_count": ok_count,
            "failed_count": fail_count,
            "items": items,
        }
        result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return 0 if overall_ok else 1
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


if __name__ == "__main__":
    raise SystemExit(main())
"""


class FakeVolumeHarness:
    """Simulates a mountable external disk with controllable mount state and volume UUID."""

    def __init__(
        self,
        root: Path,
        *,
        volume_uuid: str = "UUID-DISK-ALPHA-0001",
        device_id: int = 1001,
        connected: bool = True,
    ) -> None:
        self.root = root
        self.volume_uuid = volume_uuid
        self.device_id = device_id
        self.connected = connected
        self.probe_calls = 0

    def probe(self, path: Path) -> dict[str, Any]:
        self.probe_calls += 1
        resolved = Path(os.path.abspath(str(path)))
        if not self.connected or not resolved.is_dir():
            return {"connected": False, "code": "disk_disconnected"}
        return {
            "connected": True,
            "mountRoot": str(self.root),
            "deviceId": self.device_id,
            "fsid": self.device_id,
            "volumeUuid": self.volume_uuid,
        }


class PhoneOriginalsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test-phone-originals-")
        self.base = Path(self._tmp.name)
        self.state_dir = self.base / "private-state"
        self.local_disk_dir = self.base / "local-disk"
        self.local_disk_dir.mkdir(parents=True, exist_ok=True)
        self.ext_disk_a = self.base / "fake-volumes" / "WorkSSD"
        self.ext_disk_a.mkdir(parents=True, exist_ok=True)
        self.ext_disk_b = self.base / "fake-volumes" / "BackupSSD"
        self.ext_disk_b.mkdir(parents=True, exist_ok=True)

        self.helper_script = self.base / "fake_helper.py"
        self.helper_script.write_text(FAKE_SELECTIVE_HELPER, encoding="utf-8")
        self.helper_script.chmod(0o755)
        self.fixed_now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_launcher(self, scenario: dict[str, Any]):
        scenario_path = self.base / f"scenario-{abs(hash(json.dumps(scenario, sort_keys=True)))}.json"
        scenario_path.write_text(json.dumps(scenario, ensure_ascii=False), encoding="utf-8")
        calls: list[list[str]] = []

        def launcher(app_path: Path, helper_args: list[str], result_path: Path, timeout: int | None) -> int:
            calls.append(list(helper_args))
            cmd = [sys.executable, str(self.helper_script), "--scenario", str(scenario_path), *helper_args]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            return proc.returncode

        return launcher, calls

    def _always_plenty_space(self, _path: Path) -> int:
        return 50 * GIB

    def _assert_private_state_has_no_media_or_staging(self) -> None:
        allowed_names = {"target.json", "queue.json", "queue.lock"}
        if not self.state_dir.exists():
            return
        for entry in self.state_dir.rglob("*"):
            self.assertIn(
                entry.name,
                allowed_names,
                f"unexpected file/dir in local private state: {entry}",
            )
            self.assertTrue(entry.is_file(), f"unexpected subdir in local private state: {entry}")

    def test_target_set_show_change_and_volume_identity_be11(self) -> None:
        vol_a = FakeVolumeHarness(self.ext_disk_a, volume_uuid="UUID-DISK-A", device_id=101)
        vol_b = FakeVolumeHarness(self.ext_disk_b, volume_uuid="UUID-DISK-B", device_id=202)

        # Missing target is explicitly distinguished from unreadable config (BE-11).
        shown_empty = orig_mod.show_target(
            state_dir=self.state_dir,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
        )
        self.assertTrue(shown_empty["ok"])
        self.assertFalse(shown_empty["configured"])
        self.assertEqual(shown_empty["code"], "target_not_configured")

        # Unmounted / nonexistent fake mount point is rejected and NEVER created.
        unmounted_target = self.base / "fake-volumes" / "NotMountedSSD"
        self.assertFalse(unmounted_target.exists())
        bad_set = orig_mod.set_target(
            unmounted_target,
            state_dir=self.state_dir,
            volume_probe_fn=FakeVolumeHarness(unmounted_target, connected=False).probe,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(bad_set["ok"])
        self.assertEqual(bad_set["code"], "disk_disconnected")
        self.assertFalse(unmounted_target.exists(), "must never create fake mount point")

        # Set target A: records volume identity & enforces 0700/0600 permissions.
        res_set = orig_mod.set_target(
            self.ext_disk_a,
            state_dir=self.state_dir,
            volume_probe_fn=vol_a.probe,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res_set["ok"], res_set)
        self.assertEqual(res_set["code"], "ok")
        self.assertEqual(stat.S_IMODE(self.state_dir.stat().st_mode), 0o700)
        target_cfg_path = self.state_dir / "target.json"
        self.assertEqual(stat.S_IMODE(target_cfg_path.stat().st_mode), 0o600)
        vol_marker = self.ext_disk_a / ".desk-state" / "originals-volume-id.json"
        self.assertTrue(vol_marker.is_file())
        self.assertEqual(stat.S_IMODE(vol_marker.stat().st_mode), 0o600)
        first_volume_id = res_set["volumeId"]

        # Setting the exact same mounted target again is idempotent and preserves volumeId.
        res_set_again = orig_mod.set_target(
            self.ext_disk_a,
            state_dir=self.state_dir,
            volume_probe_fn=vol_a.probe,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res_set_again["ok"])
        self.assertEqual(res_set_again["volumeId"], first_volume_id)

        # Calling set_target on a different disk without change_target refuses accidental overwrite with zero side effects.
        res_conflict = orig_mod.set_target(
            self.ext_disk_b,
            state_dir=self.state_dir,
            volume_probe_fn=vol_b.probe,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(res_conflict["ok"])
        self.assertEqual(res_conflict["code"], "target_already_configured")
        self.assertEqual(list(self.ext_disk_b.iterdir()), [], "rejected set_target must not touch disk B")

        # Show target reports connected and healthy dual-disk space.
        shown = orig_mod.show_target(
            state_dir=self.state_dir,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
        )
        self.assertTrue(shown["ok"], shown)
        self.assertTrue(shown["configured"])
        self.assertTrue(shown["connected"])
        self.assertEqual(shown["volumeStatus"], "matched")

        # Queue one item, then change_target to disk B: queue is preserved across target change.
        lid = _make_local_id(1)
        iid = _make_item_id("target-change-1")
        q_res = orig_mod.queue_originals(
            [{"itemId": iid, "localIdentifier": lid, "modificationDate": "2026-12-28T01:00:00Z", "toEdit": True}],
            batch_id="a" * 32,
            decision_id="b" * 32,
            state_dir=self.state_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(q_res["ok"], q_res)
        changed = orig_mod.change_target(
            self.ext_disk_b,
            state_dir=self.state_dir,
            volume_probe_fn=vol_b.probe,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(changed["ok"], changed)
        self.assertNotEqual(changed["volumeId"], first_volume_id)
        status_after = orig_mod.get_status(
            state_dir=self.state_dir,
            volume_probe_fn=vol_b.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
        )
        self.assertEqual(status_after["counts"]["queued"], 1)
        self.assertEqual(status_after["originals"], [{"itemId": iid, "state": "queued"}])

        # Corrupt target.json -> BE-11 must report config_unreadable, never treat as missing.
        target_cfg_path.write_text("{corrupted-json", encoding="utf-8")
        shown_bad = orig_mod.show_target(
            state_dir=self.state_dir,
            volume_probe_fn=vol_b.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
        )
        self.assertFalse(shown_bad["ok"])
        self.assertEqual(shown_bad["code"], "config_unreadable")
        self.assertIsNone(shown_bad["configured"])

        drain_bad = orig_mod.drain_originals(
            state_dir=self.state_dir,
            volume_probe_fn=vol_b.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
        )
        self.assertFalse(drain_bad["ok"])
        self.assertEqual(drain_bad["code"], "config_unreadable")

    def test_selective_queue_never_pulls_full_album_and_privacy_scan(self) -> None:
        vol_a = FakeVolumeHarness(self.ext_disk_a, volume_uuid="UUID-SELECTIVE-1", device_id=301)
        orig_mod.set_target(
            self.ext_disk_a,
            state_dir=self.state_dir,
            volume_probe_fn=vol_a.probe,
            now_fn=lambda: self.fixed_now,
        )

        # Fake library has 5 assets (simulating a full album), only 2 are selected toEdit=True.
        lids = [_make_local_id(i) for i in range(1, 6)]
        iids = [_make_item_id(f"sel-{i}") for i in range(1, 6)]
        raw_photo = _make_jpeg_bytes((120, 40, 200)) + PHOTO_CONTENT_MARKER
        exports = {}
        for idx, lid in enumerate(lids, start=1):
            exports[lid] = {
                "creationDate": f"2026-12-28T0{idx}:00:00Z",
                "modificationDate": f"2026-12-28T0{idx}:00:00Z",
                "mediaType": "image",
                "isLivePhoto": False,
                "resources": [
                    {
                        "type": "photo",
                        "originalFilename": f"IMG_{idx:04d}.JPG",
                        "content_b64": _b64(raw_photo),
                    }
                ],
            }

        launcher, calls = self._make_launcher({"exports": exports})

        # Queue 3 items where item 3 has toEdit=False (items 4 and 5 are not even queued).
        q_res = orig_mod.queue_originals(
            [
                {"itemId": iids[0], "localIdentifier": lids[0], "modificationDate": "2026-12-28T01:00:00Z", "toEdit": True},
                {"itemId": iids[1], "localIdentifier": lids[1], "modificationDate": "2026-12-28T02:00:00Z", "toEdit": True},
                {"itemId": iids[2], "localIdentifier": lids[2], "modificationDate": "2026-12-28T03:00:00Z", "toEdit": False},
            ],
            batch_id="1" * 32,
            decision_id="2" * 32,
            state_dir=self.state_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(q_res["ok"], q_res)
        self.assertEqual(q_res["queuedCount"], 2)
        self.assertEqual(q_res["skippedNotToEdit"], 1)
        _assert_sanitized_output(self, q_res, forbidden_local_ids=lids)

        d_res = orig_mod.drain_originals(
            state_dir=self.state_dir,
            launcher=launcher,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(d_res["ok"], d_res)
        self.assertEqual(d_res["code"], "ok")
        self.assertEqual(
            d_res["originals"],
            [
                {"itemId": iids[0], "state": "done"},
                {"itemId": iids[1], "state": "done"},
            ],
        )
        _assert_sanitized_output(self, d_res, forbidden_local_ids=lids)

        # Must invoke ONLY --mode export without --album or --mode list.
        self.assertEqual(len(calls), 1)
        self.assertIn("--mode", calls[0])
        self.assertEqual(calls[0][calls[0].index("--mode") + 1], "export")
        self.assertNotIn("--album", calls[0])
        self.assertNotIn("list", calls[0])

        # Only the 2 selected assets landed on the external disk.
        inbox_dir = self.ext_disk_a / "inbox" / "手机相册_2026-12-29"
        self.assertEqual(
            {p.name for p in inbox_dir.iterdir()},
            {_named("IMG_0001.JPG", lids[0]), _named("IMG_0002.JPG", lids[1])},
        )
        self._assert_private_state_has_no_media_or_staging()

        st_res = orig_mod.get_status(
            state_dir=self.state_dir,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
        )
        _assert_sanitized_output(self, st_res, forbidden_local_ids=lids, allow_paths=True)

    def test_disk_missing_and_same_name_different_volume_preserve_queue_no_mount_creation(self) -> None:
        vol_a = FakeVolumeHarness(self.ext_disk_a, volume_uuid="UUID-ORIG-DISK", device_id=401)
        orig_mod.set_target(
            self.ext_disk_a,
            state_dir=self.state_dir,
            volume_probe_fn=vol_a.probe,
            now_fn=lambda: self.fixed_now,
        )

        lid = _make_local_id(10)
        iid = _make_item_id("vol-check-10")
        jpg = _make_jpeg_bytes((40, 180, 90))
        launcher, calls = self._make_launcher(
            {
                "exports": {
                    lid: {
                        "creationDate": "2026-12-28T05:00:00Z",
                        "modificationDate": "2026-12-28T05:00:00Z",
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "resources": [{"type": "photo", "originalFilename": "IMG_0010.JPG", "content_b64": _b64(jpg)}],
                    }
                }
            }
        )

        orig_mod.queue_originals(
            [{"itemId": iid, "localIdentifier": lid, "modificationDate": "2026-12-28T05:00:00Z", "toEdit": True}],
            batch_id="3" * 32,
            decision_id="4" * 32,
            state_dir=self.state_dir,
            now_fn=lambda: self.fixed_now,
        )

        # Case 1: Fake disk unplugged (directory moved away so path does not exist).
        parked_disk = self.base / "fake-volumes" / "WorkSSD.unplugged"
        self.ext_disk_a.rename(parked_disk)
        vol_a.connected = False

        res_missing = orig_mod.drain_originals(
            state_dir=self.state_dir,
            launcher=launcher,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(res_missing["ok"])
        self.assertEqual(res_missing["code"], "disk_disconnected")
        self.assertEqual(res_missing["originals"], [{"itemId": iid, "state": "disk_missing"}])
        self.assertFalse(self.ext_disk_a.exists(), "must never create substitute mount dir")
        self.assertEqual(calls, [])
        _assert_sanitized_output(self, res_missing, forbidden_local_ids=[lid])

        # Case 2A: Different disk mounted at the exact same path (no original volume marker).
        self.ext_disk_a.mkdir(parents=True)
        impostor_vol = FakeVolumeHarness(self.ext_disk_a, volume_uuid="UUID-IMPOSTOR-DISK", device_id=999)
        res_impostor_a = orig_mod.drain_originals(
            state_dir=self.state_dir,
            launcher=launcher,
            volume_probe_fn=impostor_vol.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(res_impostor_a["ok"])
        self.assertEqual(res_impostor_a["code"], "volume_mismatch")
        self.assertEqual(res_impostor_a["originals"], [{"itemId": iid, "state": "disk_missing"}])
        self.assertEqual(list(self.ext_disk_a.iterdir()), [], "must write nothing to impostor disk")
        self.assertEqual(calls, [])

        # Case 2B: Impostor disk even copied the marker file, but has a different VolumeUUID.
        (self.ext_disk_a / ".desk-state").mkdir(parents=True)
        (self.ext_disk_a / ".desk-state" / "originals-volume-id.json").write_bytes(
            (parked_disk / ".desk-state" / "originals-volume-id.json").read_bytes()
        )
        res_impostor_b = orig_mod.drain_originals(
            state_dir=self.state_dir,
            launcher=launcher,
            volume_probe_fn=impostor_vol.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(res_impostor_b["ok"])
        self.assertEqual(res_impostor_b["code"], "volume_mismatch")
        self.assertFalse((self.ext_disk_a / "inbox").exists())
        self.assertEqual(calls, [])

        # Case 2C: Volume marker file corrupted -> BE-11 volume_identity_unreadable.
        same_uuid_vol = FakeVolumeHarness(self.ext_disk_a, volume_uuid="UUID-ORIG-DISK", device_id=401)
        (self.ext_disk_a / ".desk-state" / "originals-volume-id.json").write_text("not-json", encoding="utf-8")
        res_unreadable = orig_mod.drain_originals(
            state_dir=self.state_dir,
            launcher=launcher,
            volume_probe_fn=same_uuid_vol.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(res_unreadable["ok"])
        self.assertEqual(res_unreadable["code"], "volume_identity_unreadable")
        self.assertEqual(calls, [])

        # Remove impostor and plug original disk back in -> resumes seamlessly!
        import shutil

        shutil.rmtree(self.ext_disk_a)
        parked_disk.rename(self.ext_disk_a)
        vol_a.connected = True

        res_ok = orig_mod.drain_originals(
            state_dir=self.state_dir,
            launcher=launcher,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res_ok["ok"], res_ok)
        self.assertEqual(res_ok["originals"], [{"itemId": iid, "state": "done"}])
        self.assertEqual(len(calls), 1)
        self._assert_private_state_has_no_media_or_staging()

    def test_dual_disk_8gb_floor_external_local_and_unreadable_space(self) -> None:
        vol_a = FakeVolumeHarness(self.ext_disk_a, volume_uuid="UUID-SPACE-1", device_id=501)
        orig_mod.set_target(
            self.ext_disk_a,
            state_dir=self.state_dir,
            volume_probe_fn=vol_a.probe,
            now_fn=lambda: self.fixed_now,
        )

        lid = _make_local_id(20)
        iid = _make_item_id("space-20")
        jpg = _make_jpeg_bytes((20, 20, 220))
        launcher, calls = self._make_launcher(
            {
                "exports": {
                    lid: {
                        "creationDate": "2026-12-28T06:00:00Z",
                        "modificationDate": "2026-12-28T06:00:00Z",
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "resources": [{"type": "photo", "originalFilename": "IMG_0020.JPG", "content_b64": _b64(jpg)}],
                    }
                }
            }
        )
        orig_mod.queue_originals(
            [{"itemId": iid, "localIdentifier": lid, "modificationDate": "2026-12-28T06:00:00Z", "toEdit": True}],
            state_dir=self.state_dir,
            now_fn=lambda: self.fixed_now,
        )

        # External disk below 8 GiB floor (7.5 GiB).
        ext_avail = int(7.5 * GIB)
        def free_ext_low(p: Path) -> int | None:
            return ext_avail if str(p).startswith(str(self.ext_disk_a)) else 40 * GIB

        r1 = orig_mod.drain_originals(
            state_dir=self.state_dir,
            launcher=launcher,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=free_ext_low,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["code"], "no_space")
        self.assertEqual(r1["disk"], "external")
        self.assertEqual(r1["floorBytes"], 8 * GIB)
        self.assertEqual(r1["shortfallBytes"], 8 * GIB - ext_avail)
        self.assertEqual(r1["originals"], [{"itemId": iid, "state": "disk_full"}])
        self.assertEqual(calls, [])

        # Local disk below 8 GiB floor (7.0 GiB), external plenty.
        local_avail = 7 * GIB
        def free_local_low(p: Path) -> int | None:
            return 40 * GIB if str(p).startswith(str(self.ext_disk_a)) else local_avail

        r2 = orig_mod.drain_originals(
            state_dir=self.state_dir,
            launcher=launcher,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=free_local_low,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["code"], "no_space")
        self.assertEqual(r2["disk"], "local")
        self.assertEqual(r2["shortfallBytes"], 1 * GIB)
        self.assertEqual(r2["originals"], [{"itemId": iid, "state": "disk_full"}])
        self.assertEqual(calls, [])

        # Unreadable disk space -> space_unreadable, queue preserved, zero writes.
        r3 = orig_mod.drain_originals(
            state_dir=self.state_dir,
            launcher=launcher,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=lambda _: None,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(r3["ok"])
        self.assertEqual(r3["code"], "space_unreadable")
        self.assertEqual(calls, [])

        # Both disks >= 8 GiB -> succeeds and drains queued item.
        r4 = orig_mod.drain_originals(
            state_dir=self.state_dir,
            launcher=launcher,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(r4["ok"], r4)
        self.assertEqual(r4["originals"], [{"itemId": iid, "state": "done"}])
        self.assertEqual(len(calls), 1)

        # Mid-export no_space from helper: first item lands, second triggers disk_full, remaining preserved & resumable.
        lid_m1 = _make_local_id(21)
        lid_m2 = _make_local_id(22)
        iid_m1 = _make_item_id("mid-nospace-21")
        iid_m2 = _make_item_id("mid-nospace-22")
        orig_mod.queue_originals(
            [
                {"itemId": iid_m1, "localIdentifier": lid_m1, "modificationDate": "2026-12-28T06:10:00Z", "toEdit": True},
                {"itemId": iid_m2, "localIdentifier": lid_m2, "modificationDate": "2026-12-28T06:11:00Z", "toEdit": True},
            ],
            batch_id="c" * 32,
            state_dir=self.state_dir,
            now_fn=lambda: self.fixed_now,
        )
        launcher_mid_full, _ = self._make_launcher(
            {
                "exports": {
                    lid_m1: {
                        "creationDate": "2026-12-28T06:10:00Z",
                        "modificationDate": "2026-12-28T06:10:00Z",
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "resources": [{"type": "photo", "originalFilename": "IMG_0021.JPG", "content_b64": _b64(jpg)}],
                    },
                    lid_m2: {"ok": False, "code": "no_space", "message": "disk full mid export"},
                }
            }
        )
        r5 = orig_mod.drain_originals(
            batch_id="c" * 32,
            state_dir=self.state_dir,
            launcher=launcher_mid_full,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(r5["ok"])
        self.assertEqual(r5["code"], "no_space")
        self.assertEqual(
            {row["itemId"]: row["state"] for row in r5["originals"]},
            {iid_m1: "done", iid_m2: "disk_full"},
        )
        launcher_mid_ok, calls_mid_ok = self._make_launcher(
            {
                "exports": {
                    lid_m2: {
                        "creationDate": "2026-12-28T06:11:00Z",
                        "modificationDate": "2026-12-28T06:11:00Z",
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "resources": [{"type": "photo", "originalFilename": "IMG_0022.JPG", "content_b64": _b64(jpg)}],
                    }
                }
            }
        )
        r6 = orig_mod.drain_originals(
            batch_id="c" * 32,
            state_dir=self.state_dir,
            launcher=launcher_mid_ok,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(r6["ok"], r6)
        self.assertEqual(
            {row["itemId"]: row["state"] for row in r6["originals"]},
            {iid_m1: "done", iid_m2: "done"},
        )
        self.assertEqual(len(calls_mid_ok), 1)

    def test_disconnect_mid_write_then_reconnect_completes_10_live_and_video_groups_zero_overwrite(self) -> None:
        vol_a = FakeVolumeHarness(self.ext_disk_a, volume_uuid="UUID-10-GROUPS", device_id=601)
        orig_mod.set_target(
            self.ext_disk_a,
            state_dir=self.state_dir,
            volume_probe_fn=vol_a.probe,
            now_fn=lambda: self.fixed_now,
        )

        # Build 10 groups: 8 Live Photos (2 edited Live Photos + 6 standard Live Photos) + 2 Videos.
        # Plus verify total 10 groups complete as cohesive groups in scan_media_manifest.
        exports: dict[str, Any] = {}
        queue_items: list[dict[str, Any]] = []
        all_lids: list[str] = []
        live_group_specs: list[tuple[str, str, bool]] = []
        video_specs: list[tuple[str, str]] = []

        for idx in range(1, 11):
            lid = _make_local_id(100 + idx)
            iid = _make_item_id(f"group-{idx}")
            all_lids.append(lid)
            mod_ts = f"2026-12-28T10:{idx:02d}:00Z"
            queue_items.append(
                {
                    "itemId": iid,
                    "localIdentifier": lid,
                    "modificationDate": mod_ts,
                    "toEdit": True,
                }
            )
            if idx <= 8:
                is_edited = idx <= 2
                still_name = f"IMG_{1000 + idx}.JPG"
                mov_name = f"IMG_{1000 + idx}_PAIR.MOV"
                resources = [
                    {
                        "type": "photo",
                        "originalFilename": still_name,
                        "content_b64": _b64(_make_jpeg_bytes((20 * idx, 100, 150))),
                    },
                    {
                        "type": "pairedVideo",
                        "originalFilename": mov_name,
                        "content_b64": _b64(f"live-motion-{idx}".encode("ascii")),
                    },
                ]
                if is_edited:
                    resources.extend(
                        [
                            {
                                "type": "fullSizePhoto",
                                "originalFilename": "FullSizeRender.JPG",
                                "content_b64": _b64(_make_jpeg_bytes((250 - 15 * idx, 200, 30))),
                            },
                            {
                                "type": "fullSizePairedVideo",
                                "originalFilename": "FullSizeRender.MOV",
                                "content_b64": _b64(f"edited-live-motion-{idx}".encode("ascii")),
                            },
                        ]
                    )
                exports[lid] = {
                    "creationDate": mod_ts,
                    "modificationDate": mod_ts,
                    "mediaType": "image",
                    "isLivePhoto": True,
                    "resources": resources,
                }
                live_group_specs.append((still_name, lid, is_edited))
            else:
                vid_name = f"VID_{1000 + idx}.MOV"
                exports[lid] = {
                    "creationDate": mod_ts,
                    "modificationDate": mod_ts,
                    "mediaType": "video",
                    "isLivePhoto": False,
                    "resources": [
                        {
                            "type": "video",
                            "originalFilename": vid_name,
                            "content_b64": _b64(f"standalone-video-{idx}".encode("ascii")),
                        }
                    ],
                }
                video_specs.append((vid_name, lid))

        launcher, calls = self._make_launcher({"exports": exports})
        orig_mod.queue_originals(
            queue_items,
            batch_id="5" * 32,
            decision_id="6" * 32,
            state_dir=self.state_dir,
            now_fn=lambda: self.fixed_now,
        )

        # Simulate mid-write disk unplug right after 4 items have committed to the ledger!
        committed_count = {"n": 0}

        def unplug_after_four() -> None:
            committed_count["n"] += 1
            if committed_count["n"] == 4:
                vol_a.connected = False

        res_mid = orig_mod.drain_originals(
            state_dir=self.state_dir,
            launcher=launcher,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
            on_before_ledger_write=unplug_after_four,
        )
        self.assertFalse(res_mid["ok"])
        self.assertEqual(res_mid["code"], "disk_disconnected")
        mid_by_id = {row["itemId"]: row["state"] for row in res_mid["originals"]}
        done_mid = [iid for iid, st in mid_by_id.items() if st == "done"]
        missing_mid = [iid for iid, st in mid_by_id.items() if st == "disk_missing"]
        self.assertGreaterEqual(len(done_mid), 3)
        self.assertGreaterEqual(len(missing_mid), 6)
        self.assertEqual(len(done_mid) + len(missing_mid), 10)
        _assert_sanitized_output(self, res_mid, forbidden_local_ids=all_lids)

        # Plug the exact same disk back in and resume!
        vol_a.connected = True
        res_resume = orig_mod.drain_originals(
            state_dir=self.state_dir,
            launcher=launcher,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res_resume["ok"], res_resume)
        self.assertEqual(res_resume["code"], "ok")
        self.assertEqual(len(res_resume["originals"]), 10)
        self.assertTrue(all(row["state"] == "done" for row in res_resume["originals"]))
        _assert_sanitized_output(self, res_resume, forbidden_local_ids=all_lids)

        # Verify all 10 groups landed intact and scan cleanly into the production desk!
        inbox_dir = self.ext_disk_a / "inbox" / "手机相册_2026-12-29"
        with patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(self.ext_disk_a)}), patch.object(
            scanner, "video_info", return_value={"duration_sec": 2.0, "video_codec": "hevc"}
        ):
            manifest = scanner.scan_folder(inbox_dir)
        by_name = {row["filename"]: row for row in manifest["items"]}

        seen_live_group_ids: set[str] = set()
        for still_name, lid, is_edited in live_group_specs:
            still_file = _named(still_name, lid)
            mov_file = _named(Path(still_name).with_suffix(".MOV").name, lid)
            self.assertIn(still_file, by_name)
            self.assertIn(mov_file, by_name)
            gid = by_name[still_file].get("live_group_id")
            self.assertIsNotNone(gid)
            self.assertEqual(gid, by_name[mov_file].get("live_group_id"))
            self.assertEqual(by_name[still_file].get("live_photo_role"), "still")
            self.assertEqual(by_name[mov_file].get("live_photo_role"), "motion")
            seen_live_group_ids.add(gid)

            if is_edited:
                ed_still = _named(still_name, lid, edited=True)
                ed_mov = _named(Path(still_name).with_suffix(".MOV").name, lid, edited=True)
                self.assertIn(ed_still, by_name)
                self.assertIn(ed_mov, by_name)
                ed_gid = by_name[ed_still].get("live_group_id")
                self.assertIsNotNone(ed_gid)
                self.assertEqual(ed_gid, by_name[ed_mov].get("live_group_id"))
                self.assertNotEqual(ed_gid, gid)
                seen_live_group_ids.add(ed_gid)

        self.assertEqual(len(seen_live_group_ids), 10)  # 8 orig + 2 edited live groups
        for vid_name, lid in video_specs:
            vid_file = _named(vid_name, lid)
            self.assertIn(vid_file, by_name)
            self.assertEqual(by_name[vid_file].get("media_type"), "video")

        # Snapshot inodes, mtimes, and digests, then re-run drain & re-queue -> ZERO overwrite!
        snapshot_before = {}
        for f in sorted(inbox_dir.iterdir()):
            st = f.stat()
            snapshot_before[f.name] = (st.st_ino, st.st_mtime_ns, hashlib.sha256(f.read_bytes()).hexdigest())
        calls_before_repeat = len(calls)

        orig_mod.queue_originals(
            queue_items,
            batch_id="5" * 32,
            decision_id="6" * 32,
            state_dir=self.state_dir,
            now_fn=lambda: self.fixed_now,
        )
        res_repeat = orig_mod.drain_originals(
            state_dir=self.state_dir,
            launcher=launcher,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res_repeat["ok"])
        self.assertEqual(res_repeat["code"], "nothing_pending")
        self.assertEqual(len(calls), calls_before_repeat, "repeat drain must not re-export")

        snapshot_after = {}
        for f in sorted(inbox_dir.iterdir()):
            st = f.stat()
            snapshot_after[f.name] = (st.st_ino, st.st_mtime_ns, hashlib.sha256(f.read_bytes()).hexdigest())
        self.assertEqual(snapshot_after, snapshot_before, "repeat run must achieve zero overwrite")
        self._assert_private_state_has_no_media_or_staging()

    def test_exfat_rename_fallback_and_restart_recovery(self) -> None:
        vol_a = FakeVolumeHarness(self.ext_disk_a, volume_uuid="UUID-EXFAT-1", device_id=701)
        orig_mod.set_target(
            self.ext_disk_a,
            state_dir=self.state_dir,
            volume_probe_fn=vol_a.probe,
            now_fn=lambda: self.fixed_now,
        )

        lid = _make_local_id(30)
        iid = _make_item_id("exfat-30")
        jpg = _make_jpeg_bytes((90, 210, 60))
        mov = b"exfat-live-motion-bytes-30"
        launcher, calls = self._make_launcher(
            {
                "exports": {
                    lid: {
                        "creationDate": "2026-12-28T07:00:00Z",
                        "modificationDate": "2026-12-28T07:00:00Z",
                        "mediaType": "image",
                        "isLivePhoto": True,
                        "resources": [
                            {"type": "photo", "originalFilename": "IMG_0030.JPG", "content_b64": _b64(jpg)},
                            {"type": "pairedVideo", "originalFilename": "IMG_0030.MOV", "content_b64": _b64(mov)},
                        ],
                    }
                }
            }
        )
        orig_mod.queue_originals(
            [{"itemId": iid, "localIdentifier": lid, "modificationDate": "2026-12-28T07:00:00Z", "toEdit": True}],
            state_dir=self.state_dir,
            now_fn=lambda: self.fixed_now,
        )

        # Simulate exFAT (os.link raises ENOTSUP) AND crash right after landing before ledger/queue update!
        class SimulatedCrash(RuntimeError):
            pass

        def crash_now() -> None:
            raise SimulatedCrash("simulated process crash before ledger write")

        with patch("os.link", side_effect=OSError(errno.ENOTSUP, "Operation not supported")):
            with self.assertRaises(SimulatedCrash):
                orig_mod.drain_originals(
                    state_dir=self.state_dir,
                    launcher=launcher,
                    volume_probe_fn=vol_a.probe,
                    free_bytes_fn=self._always_plenty_space,
                    local_disk_path=self.local_disk_dir,
                    now_fn=lambda: self.fixed_now,
                    on_before_ledger_write=crash_now,
                )

        # After crash: files already landed via exFAT rename, queue still shows downloading, staging intent kept.
        inbox_dir = self.ext_disk_a / "inbox" / "手机相册_2026-12-29"
        still_path = inbox_dir / _named("IMG_0030.JPG", lid)
        mov_path = inbox_dir / _named("IMG_0030.MOV", lid)
        self.assertTrue(still_path.is_file())
        self.assertTrue(mov_path.is_file())
        inode_before = (still_path.stat().st_ino, mov_path.stat().st_ino)

        status_crashed = orig_mod.get_status(
            state_dir=self.state_dir,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
        )
        self.assertEqual(status_crashed["originals"], [{"itemId": iid, "state": "downloading"}])

        # Restart and drain again under exFAT: forward recovery finishes ledger without re-exporting!
        with patch("os.link", side_effect=OSError(errno.ENOTSUP, "Operation not supported")):
            res_recovered = orig_mod.drain_originals(
                state_dir=self.state_dir,
                launcher=launcher,
                volume_probe_fn=vol_a.probe,
                free_bytes_fn=self._always_plenty_space,
                local_disk_path=self.local_disk_dir,
                now_fn=lambda: self.fixed_now,
            )
        self.assertTrue(res_recovered["ok"], res_recovered)
        self.assertEqual(res_recovered["originals"], [{"itemId": iid, "state": "done"}])
        self.assertEqual(len(calls), 1, "forward recovery must not re-export already landed files")
        self.assertEqual((still_path.stat().st_ino, mov_path.stat().st_ino), inode_before)
        staging_root = self.ext_disk_a / ".photos-album-staging"
        self.assertEqual(list(staging_root.iterdir()), [])

    def test_download_failure_retry_partial_status_and_stale_request_guard(self) -> None:
        vol_a = FakeVolumeHarness(self.ext_disk_a, volume_uuid="UUID-FAIL-1", device_id=801)
        orig_mod.set_target(
            self.ext_disk_a,
            state_dir=self.state_dir,
            volume_probe_fn=vol_a.probe,
            now_fn=lambda: self.fixed_now,
        )

        lid_ok = _make_local_id(41)
        lid_fail = _make_local_id(42)
        lid_missing = _make_local_id(43)
        iid_ok = _make_item_id("fail-41")
        iid_fail = _make_item_id("fail-42")
        iid_missing = _make_item_id("fail-43")
        all_lids = [lid_ok, lid_fail, lid_missing]

        jpg_ok = _make_jpeg_bytes((10, 120, 210))
        jpg_fixed = _make_jpeg_bytes((210, 120, 10))
        jpg_found = _make_jpeg_bytes((120, 210, 10))

        launcher_fail, calls_fail = self._make_launcher(
            {
                "exports": {
                    lid_ok: {
                        "creationDate": "2026-12-28T08:01:00Z",
                        "modificationDate": "2026-12-28T08:01:00Z",
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "resources": [{"type": "photo", "originalFilename": "IMG_0041.JPG", "content_b64": _b64(jpg_ok)}],
                    },
                    lid_fail: {
                        "ok": False,
                        "code": "export_failed",
                        "message": f"network glitch for {lid_fail}",
                    },
                    # lid_missing omitted -> asset_not_found
                }
            }
        )

        orig_mod.queue_originals(
            [
                {"itemId": iid_ok, "localIdentifier": lid_ok, "modificationDate": "2026-12-28T08:01:00Z", "revision": 2, "toEdit": True},
                {"itemId": iid_fail, "localIdentifier": lid_fail, "modificationDate": "2026-12-28T08:02:00Z", "revision": 2, "toEdit": True},
                {"itemId": iid_missing, "localIdentifier": lid_missing, "modificationDate": "2026-12-28T08:03:00Z", "revision": 2, "toEdit": True},
            ],
            batch_id="7" * 32,
            decision_id="8" * 32,
            state_dir=self.state_dir,
            now_fn=lambda: self.fixed_now,
        )

        # Limited authorization must be refused with zero landing.
        launcher_limited, _ = self._make_launcher({"return_limited_ok": True})
        res_limited = orig_mod.drain_originals(
            state_dir=self.state_dir,
            launcher=launcher_limited,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(res_limited["ok"])
        self.assertEqual(res_limited["code"], "auth_limited")
        self.assertFalse((self.ext_disk_a / "inbox").exists())

        # Partial download failure: 1 done, 2 failed; queryable & sanitized!
        res_partial = orig_mod.drain_originals(
            state_dir=self.state_dir,
            launcher=launcher_fail,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(res_partial["ok"])
        self.assertEqual(res_partial["code"], "partial_failed")
        by_id = {row["itemId"]: row["state"] for row in res_partial["originals"]}
        self.assertEqual(by_id, {iid_ok: "done", iid_fail: "failed", iid_missing: "failed"})
        _assert_sanitized_output(self, res_partial, forbidden_local_ids=all_lids)

        # Late/stale queue request (revision=1 < 2) must NOT revert done or failed items.
        res_stale = orig_mod.queue_originals(
            [
                {"itemId": iid_ok, "localIdentifier": lid_ok, "modificationDate": "2026-12-28T08:01:00Z", "revision": 1, "toEdit": True},
                {"itemId": iid_fail, "localIdentifier": lid_fail, "modificationDate": "2026-12-28T08:02:00Z", "revision": 1, "toEdit": True},
            ],
            batch_id="7" * 32,
            decision_id="9" * 32,
            state_dir=self.state_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res_stale["ok"])
        self.assertEqual(res_stale["skippedStale"], 2)
        st_mid = orig_mod.get_status(
            batch_id="7" * 32,
            state_dir=self.state_dir,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
        )
        self.assertEqual(st_mid["counts"]["done"], 1)
        self.assertEqual(st_mid["counts"]["failed"], 2)

        # Helper timeout preserves queue as failed, and subsequent retry succeeds cleanly.
        def timeout_launcher(_app: Path, _args: list[str], _res: Path, _to: int | None) -> int:
            raise subprocess.TimeoutExpired(cmd="fake-helper", timeout=1)

        res_timeout = orig_mod.drain_originals(
            batch_id="7" * 32,
            retry_failed=True,
            state_dir=self.state_dir,
            launcher=timeout_launcher,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(res_timeout["ok"])
        self.assertEqual(res_timeout["code"], "helper_timeout")
        _assert_sanitized_output(self, res_timeout, forbidden_local_ids=all_lids)

        # drain with retry_failed=False does nothing on failed items.
        res_no_retry = orig_mod.drain_originals(
            retry_failed=False,
            state_dir=self.state_dir,
            launcher=launcher_fail,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res_no_retry["ok"])
        self.assertEqual(res_no_retry["code"], "nothing_pending")
        self.assertEqual(len(calls_fail), 1)

        # Fix the failed assets in fake library and retry -> only the 2 failed items export and complete!
        launcher_fixed, calls_fixed = self._make_launcher(
            {
                "exports": {
                    lid_fail: {
                        "creationDate": "2026-12-28T08:02:00Z",
                        "modificationDate": "2026-12-28T08:02:00Z",
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "resources": [{"type": "photo", "originalFilename": "IMG_0042.JPG", "content_b64": _b64(jpg_fixed)}],
                    },
                    lid_missing: {
                        "creationDate": "2026-12-28T08:03:00Z",
                        "modificationDate": "2026-12-28T08:03:00Z",
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "resources": [{"type": "photo", "originalFilename": "IMG_0043.JPG", "content_b64": _b64(jpg_found)}],
                    },
                }
            }
        )
        res_retry = orig_mod.drain_originals(
            retry_failed=True,
            state_dir=self.state_dir,
            launcher=launcher_fixed,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res_retry["ok"], res_retry)
        self.assertEqual(
            {row["itemId"]: row["state"] for row in res_retry["originals"]},
            {iid_ok: "done", iid_fail: "done", iid_missing: "done"},
        )
        self.assertEqual(len(calls_fixed), 1)

        # Busy queue lock returns busy without mutating queue.
        lock_path = self.state_dir / "queue.lock"
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            res_busy = orig_mod.drain_originals(
                state_dir=self.state_dir,
                launcher=launcher_fixed,
                volume_probe_fn=vol_a.probe,
                free_bytes_fn=self._always_plenty_space,
                local_disk_path=self.local_disk_dir,
            )
            self.assertFalse(res_busy["ok"])
            self.assertEqual(res_busy["code"], "busy")
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        # Corrupted queue.json -> BE-11 queue_unreadable.
        (self.state_dir / "queue.json").write_text("corrupt!", encoding="utf-8")
        res_qbad = orig_mod.get_status(
            state_dir=self.state_dir,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
        )
        self.assertFalse(res_qbad["ok"])
        self.assertEqual(res_qbad["code"], "queue_unreadable")

    def test_cli_target_queue_and_status_commands(self) -> None:
        # Exercise CLI end-to-end (set-target, show-target, change-target, queue, status).
        lid = _make_local_id(99)
        iid = _make_item_id("cli-99")
        items_file = self.base / "selected.json"
        items_file.write_text(
            json.dumps(
                [
                    {
                        "itemId": iid,
                        "localIdentifier": lid,
                        "modificationDate": "2026-12-28T09:00:00Z",
                        "toEdit": True,
                    }
                ]
            ),
            encoding="utf-8",
        )

        def run_cli(*args: str) -> tuple[int, dict[str, Any]]:
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "intake" / "phone_originals.py"), "--state-dir", str(self.state_dir), *args, "--json"],
                capture_output=True,
                text=True,
            )
            return proc.returncode, json.loads(proc.stdout)

        rc1, out1 = run_cli("set-target", str(self.ext_disk_a))
        self.assertEqual(rc1, 0, out1)
        self.assertTrue(out1["ok"])

        rc2, out2 = run_cli("show-target")
        self.assertEqual(rc2, 0, out2)
        self.assertTrue(out2["configured"])
        self.assertTrue(out2["connected"])

        rc3, out3 = run_cli("queue", "--items-file", str(items_file), "--batch-id", "a" * 32)
        self.assertEqual(rc3, 0, out3)
        self.assertEqual(out3["queuedCount"], 1)
        _assert_sanitized_output(self, out3, forbidden_local_ids=[lid])

        rc4, out4 = run_cli("change-target", str(self.ext_disk_b))
        self.assertEqual(rc4, 0, out4)
        self.assertTrue(out4["ok"])

        rc5, out5 = run_cli("status", "--batch-id", "a" * 32)
        self.assertEqual(rc5, 0, out5)
        self.assertEqual(out5["originals"], [{"itemId": iid, "state": "queued"}])
        _assert_sanitized_output(self, out5, forbidden_local_ids=[lid], allow_paths=True)

    def test_mid_write_volume_swap_and_change_target_resume(self) -> None:
        vol_a = FakeVolumeHarness(self.ext_disk_a, volume_uuid="UUID-SWAP-ORIG", device_id=901)
        vol_b = FakeVolumeHarness(self.ext_disk_b, volume_uuid="UUID-SWAP-NEWB", device_id=902)
        orig_mod.set_target(
            self.ext_disk_a,
            state_dir=self.state_dir,
            volume_probe_fn=vol_a.probe,
            now_fn=lambda: self.fixed_now,
        )

        lid1, lid2 = _make_local_id(81), _make_local_id(82)
        iid1, iid2 = _make_item_id("swap-81"), _make_item_id("swap-82")
        jpg1 = _make_jpeg_bytes((15, 215, 115))
        jpg2 = _make_jpeg_bytes((215, 15, 115))
        launcher, _ = self._make_launcher(
            {
                "exports": {
                    lid1: {
                        "creationDate": "2026-12-28T11:01:00Z",
                        "modificationDate": "2026-12-28T11:01:00Z",
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "resources": [{"type": "photo", "originalFilename": "IMG_0081.JPG", "content_b64": _b64(jpg1)}],
                    },
                    lid2: {
                        "creationDate": "2026-12-28T11:02:00Z",
                        "modificationDate": "2026-12-28T11:02:00Z",
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "resources": [{"type": "photo", "originalFilename": "IMG_0082.JPG", "content_b64": _b64(jpg2)}],
                    },
                }
            }
        )
        orig_mod.queue_originals(
            [
                {"itemId": iid1, "localIdentifier": lid1, "modificationDate": "2026-12-28T11:01:00Z", "toEdit": True},
                {"itemId": iid2, "localIdentifier": lid2, "modificationDate": "2026-12-28T11:02:00Z", "toEdit": True},
            ],
            batch_id="d" * 32,
            state_dir=self.state_dir,
            now_fn=lambda: self.fixed_now,
        )

        # Simulate mid-write volume swap (same path, suddenly different VolumeUUID) on item 2.
        calls_seen = {"n": 0}

        def swap_uuid_on_second() -> None:
            calls_seen["n"] += 1
            if calls_seen["n"] == 2:
                vol_a.volume_uuid = "UUID-IMPOSTOR-MIDWRITE"

        res_swap = orig_mod.drain_originals(
            batch_id="d" * 32,
            state_dir=self.state_dir,
            launcher=launcher,
            volume_probe_fn=vol_a.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
            on_before_ledger_write=swap_uuid_on_second,
        )
        self.assertFalse(res_swap["ok"])
        self.assertEqual(res_swap["code"], "volume_mismatch")
        self.assertEqual(
            {row["itemId"]: row["state"] for row in res_swap["originals"]},
            {iid1: "done", iid2: "disk_missing"},
        )
        _assert_sanitized_output(self, res_swap, forbidden_local_ids=[lid1, lid2])

        # Switch target to disk B via change_target -> remaining disk_missing item resumes on disk B!
        res_change = orig_mod.change_target(
            self.ext_disk_b,
            state_dir=self.state_dir,
            volume_probe_fn=vol_b.probe,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res_change["ok"], res_change)

        res_resume_b = orig_mod.drain_originals(
            batch_id="d" * 32,
            state_dir=self.state_dir,
            launcher=launcher,
            volume_probe_fn=vol_b.probe,
            free_bytes_fn=self._always_plenty_space,
            local_disk_path=self.local_disk_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res_resume_b["ok"], res_resume_b)
        self.assertEqual(
            {row["itemId"]: row["state"] for row in res_resume_b["originals"]},
            {iid1: "done", iid2: "done"},
        )
        inbox_b = self.ext_disk_b / "inbox" / "手机相册_2026-12-29"
        self.assertEqual({p.name for p in inbox_b.iterdir()}, {_named("IMG_0082.JPG", lid2)})

    def test_unit_b_rejects_folder_local_id_from_queue_originals(self) -> None:
        folder_lid = "folder:sha256:" + ("a" * 64)
        iid = _make_item_id("folder-orig-1")
        res = orig_mod.queue_originals(
            [
                {
                    "itemId": iid,
                    "localIdentifier": folder_lid,
                    "modificationDate": "2026-12-29T10:00:00+08:00",
                    "revision": 1,
                    "toEdit": True,
                }
            ],
            batch_id="e" * 32,
            decision_id="f" * 32,
            state_dir=self.state_dir,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "folder_item_no_original")
        self.assertNotIn(folder_lid, json.dumps(res, ensure_ascii=False))
        self.assertFalse((self.state_dir / "queue.json").exists())


if __name__ == "__main__":
    unittest.main()

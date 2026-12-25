#!/usr/bin/env python3
"""Focused tests for the local archive location configuration fixture."""

from __future__ import annotations

import copy
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DESKTOP_DIR = PROJECT_ROOT / "studio"
if str(DESKTOP_DIR) not in sys.path:
    sys.path.insert(0, str(DESKTOP_DIR))

from studio.settings.archive_location_config import (  # noqa: E402
    ArchiveLocationConfig,
    ArchiveLocationConfigError,
    ArchiveLocationConfigStore,
    BINDINGS_FILE_NAME,
    LifecycleState,
    MediaManifestEntry,
    ReadbackResult,
    ReadbackState,
    create_config,
    register_location,
    resolve_locations,
)


HASH_A = "a" * 64
HASH_B = "b" * 64
OBSERVED_A = "2026-09-01T01:02:03Z"
OBSERVED_B = "2026-09-01T02:03:04Z"


def manifest(path: str, digest: str = HASH_A) -> list[dict[str, str]]:
    return [{"relative_path": path, "sha256": digest}]


class ArchiveLocationConfigTests(unittest.TestCase):
    def configured(self) -> ArchiveLocationConfig:
        return (
            create_config()
            .add_location(
                location_id="disk-a",
                display_name="Primary archive",
                location_ref="local/disk-a",
                media_manifest=manifest("camera/a.jpg"),
                observed_at=OBSERVED_A,
            )
            .add_location(
                location_id="disk-b",
                display_name="Secondary archive",
                location_ref="local/disk-b",
                media_manifest=manifest("camera/b.jpg", HASH_B),
                observed_at=OBSERVED_B,
            )
        )

    def test_multiple_locations_keep_independent_manifests_and_readback(self) -> None:
        config = self.configured()
        checked = config.with_readback(
            "disk-a",
            lambda location: location.media_manifest[0].sha256 == HASH_A,
            checked_at="2026-09-01T03:04:05Z",
        )
        failed = checked.with_readback(
            "disk-b",
            lambda location: ReadbackResult.failed("fixture_unavailable"),
            checked_at="2026-09-01T03:05:05Z",
        )

        first = failed.location("disk-a")
        second = failed.location("disk-b")
        self.assertEqual(first.readback_state, ReadbackState.VERIFIED)
        self.assertEqual(second.readback_state, ReadbackState.FAILED)
        self.assertEqual(first.media_manifest[0].sha256, HASH_A)
        self.assertEqual(second.media_manifest[0].sha256, HASH_B)
        self.assertEqual(first.observed_at, OBSERVED_A)
        self.assertEqual(second.observed_at, OBSERVED_B)
        self.assertIsNone(config.location("disk-b").readback_at)

    def test_lifecycle_is_separate_from_location_and_readback_state(self) -> None:
        before = self.configured().with_readback(
            "disk-a",
            lambda _location: True,
            checked_at="2026-09-01T04:05:06Z",
        )
        after = before.with_lifecycle(LifecycleState.ARCHIVED)

        self.assertEqual(after.lifecycle, LifecycleState.ARCHIVED)
        self.assertEqual(after.locations, before.locations)
        self.assertEqual(after.location("disk-a").readback_state, ReadbackState.VERIFIED)
        self.assertEqual(after.location("disk-a").observed_at, OBSERVED_A)
        self.assertEqual(after.location("disk-b").readback_state, ReadbackState.UNKNOWN)

    def test_invalid_content_hashes_are_rejected(self) -> None:
        for digest in ("a" * 63, "A" * 64, "g" * 64):
            with self.subTest(digest=digest):
                with self.assertRaises(ArchiveLocationConfigError):
                    MediaManifestEntry(relative_path="clip.jpg", sha256=digest)

    def test_path_escape_absolute_path_and_url_are_rejected(self) -> None:
        bad_manifest_paths = ("../clip.jpg", "/clip.jpg", "C:\\clip.jpg", "camera/../clip.jpg")
        for path in bad_manifest_paths:
            with self.subTest(path=path):
                with self.assertRaises(ArchiveLocationConfigError):
                    MediaManifestEntry(relative_path=path, sha256=HASH_A)

        for location_ref in ("../disk", "/Volumes/archive", "https://example.invalid/archive", "local/../disk"):
            with self.subTest(location_ref=location_ref):
                with self.assertRaises(ArchiveLocationConfigError):
                    self.configured().add_location(
                        location_id="disk-c",
                        display_name="Third archive",
                        location_ref=location_ref,
                        media_manifest=manifest("clip.jpg"),
                    )

    def test_unknown_fields_duplicate_locations_and_invalid_records_are_rejected(self) -> None:
        raw = self.configured().to_dict()

        unknown_root = copy.deepcopy(raw)
        unknown_root["unexpected"] = True
        with self.assertRaises(ArchiveLocationConfigError):
            ArchiveLocationConfig.from_dict(unknown_root)

        unknown_entry = copy.deepcopy(raw)
        unknown_entry["locations"][0]["unexpected"] = True
        with self.assertRaises(ArchiveLocationConfigError):
            ArchiveLocationConfig.from_dict(unknown_entry)

        duplicate = copy.deepcopy(raw)
        duplicate["locations"].append(copy.deepcopy(duplicate["locations"][0]))
        with self.assertRaises(ArchiveLocationConfigError):
            ArchiveLocationConfig.from_dict(duplicate)

        invalid_state = copy.deepcopy(raw)
        invalid_state["locations"][0]["readback_state"] = "verified"
        with self.assertRaises(ArchiveLocationConfigError):
            ArchiveLocationConfig.from_dict(invalid_state)

    def test_persistence_and_atomic_write_keep_readback_result(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            work_dir = Path(directory) / "fixture-work"
            store = ArchiveLocationConfigStore(work_dir)
            initial = store.initialize()
            initial = initial.add_location(
                location_id="disk-a",
                display_name="Fixture archive",
                location_ref="fixture/disk-a",
                media_manifest=[MediaManifestEntry("clip.jpg", HASH_A)],
                observed_at=OBSERVED_A,
            )
            store.save(initial)
            persisted = store.readback_location(
                "disk-a",
                lambda location: location.media_manifest == (MediaManifestEntry("clip.jpg", HASH_A),),
                checked_at="2026-09-01T05:06:07Z",
            )
            reloaded = ArchiveLocationConfigStore(work_dir).load()

            self.assertEqual(reloaded, persisted)
            self.assertEqual(reloaded.location("disk-a").readback_state, ReadbackState.VERIFIED)
            self.assertEqual(reloaded.location("disk-a").readback_at, "2026-09-01T05:06:07Z")
            self.assertEqual(list(work_dir.glob("*.tmp")), [])
            payload = json.loads(store.config_path.read_text(encoding="utf-8"))
            self.assertNotIn(str(work_dir), json.dumps(payload, ensure_ascii=False))

    def test_reader_is_the_only_update_route_for_verified_state(self) -> None:
        config = self.configured()
        lifecycle_changed = config.with_lifecycle("archived")
        self.assertEqual(lifecycle_changed.location("disk-a").readback_state, ReadbackState.UNKNOWN)

        reader_calls: list[str] = []

        class FakeReader:
            def readback(self, location):
                reader_calls.append(location.location_id)
                return ReadbackResult.verified()

        verified = lifecycle_changed.with_readback(
            "disk-a",
            FakeReader(),
            checked_at="2026-09-01T06:07:08Z",
        )
        self.assertEqual(reader_calls, ["disk-a"])
        self.assertEqual(verified.location("disk-a").readback_state, ReadbackState.VERIFIED)

    def test_two_volumes_same_name_and_two_dirs_same_volume_register_separately(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            work_dir = root / "settings"
            vol1_dir = root / "vol1" / "archive"
            vol2_dir = root / "vol2" / "archive"
            vol1_dir2 = root / "vol1" / "extra"
            for d in (vol1_dir, vol2_dir, vol1_dir2):
                d.mkdir(parents=True)
            store = ArchiveLocationConfigStore(work_dir)
            volumes = {
                vol1_dir.resolve(): {"volumeId": "vol-aaa", "availableBytes": 510 * 1024**3},
                vol1_dir2.resolve(): {"volumeId": "vol-aaa", "availableBytes": 510 * 1024**3},
                vol2_dir.resolve(): {"volumeId": "vol-bbb", "availableBytes": 200 * 1024**3},
            }
            refs = {"r1": vol1_dir, "r2": vol2_dir, "r3": vol1_dir2}
            probe = lambda p: volumes.get(p.resolve())
            resolver = lambda _a, ref: refs[ref]

            res1 = register_location(
                store, folder_ref="r1", volume_id="vol-aaa", label="素材一号",
                revision=0, is_browser=True, volume_probe=probe, folder_resolver=resolver,
            )
            res2 = register_location(
                store, folder_ref="r2", volume_id="vol-bbb", label="素材一号",
                revision=res1["revision"], is_browser=True, volume_probe=probe, folder_resolver=resolver,
            )
            res3 = register_location(
                store, folder_ref="r3", volume_id="vol-aaa", label="素材一号备份",
                revision=res2["revision"], is_browser=True, volume_probe=probe, folder_resolver=resolver,
            )

            ids = [loc["id"] for loc in res3["locations"]]
            self.assertEqual(len(ids), 3)
            self.assertEqual(len(set(ids)), 3)
            self.assertEqual(res3["locations"][0]["label"], "素材一号")
            self.assertEqual(res3["locations"][1]["label"], "素材一号")
            self.assertNotEqual(res3["locations"][0]["volumeId"], res3["locations"][1]["volumeId"])
            self.assertEqual(res3["locations"][0]["volumeId"], res3["locations"][2]["volumeId"])
            # Host absolute paths must never leak in API output.
            serialized = json.dumps(res3, ensure_ascii=False)
            self.assertNotIn(str(root), serialized)

            # Duplicate directory on same volume is rejected.
            with self.assertRaises(ArchiveLocationConfigError) as dup_err:
                register_location(
                    store, folder_ref="r1", volume_id="vol-aaa",
                    revision=res3["revision"], is_browser=True, volume_probe=probe, folder_resolver=resolver,
                )
            self.assertEqual(dup_err.exception.code, "duplicate_location")

    def test_offline_is_not_lost_and_same_name_volume_swap_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = ArchiveLocationConfigStore(root / "settings")
            disk = root / "disk"
            disk.mkdir()
            state = {"vol": "vol-orig", "online": True}

            def probe(_p: Path):
                if not state["online"]:
                    return None
                return {"volumeId": state["vol"], "availableBytes": 12345}

            reg = register_location(
                store, folder_ref="f1", volume_id="vol-orig", label="素材一号",
                is_browser=True, volume_probe=probe, folder_resolver=lambda _a, _r: disk,
            )
            loc_id = reg["location"]["id"]

            # Unplug disk: still registered, marked offline, NOT lost.
            state["online"] = False
            offline_view = resolve_locations(store, volume_probe=probe)
            self.assertEqual(len(offline_view["locations"]), 1)
            self.assertEqual(offline_view["locations"][0]["id"], loc_id)
            self.assertFalse(offline_view["locations"][0]["online"])
            self.assertFalse(offline_view["locations"][0]["volumeChanged"])
            self.assertEqual(offline_view["locations"][0]["status"], "offline")

            # Swap another physical disk with the same display name.
            state["online"] = True
            state["vol"] = "vol-impostor"
            swapped_view = resolve_locations(store, volume_probe=probe)
            self.assertFalse(swapped_view["locations"][0]["online"])
            self.assertTrue(swapped_view["locations"][0]["volumeChanged"])
            self.assertEqual(swapped_view["locations"][0]["status"], "volume_changed")
            self.assertIsNone(swapped_view["locations"][0]["availableBytes"])

            # Attempting to register with stale expected volumeId must fail with volume_changed.
            with self.assertRaises(ArchiveLocationConfigError) as err:
                register_location(
                    store, folder_ref="f2", volume_id="vol-orig", label="素材一号",
                    is_browser=True, volume_probe=probe, folder_resolver=lambda _a, _r: disk,
                )
            self.assertEqual(err.exception.code, "volume_changed")

    def test_volume_uuid_uses_diskutil_not_st_dev_and_relocates_mount(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            state_file = root / "diskutil_state.json"
            fake_diskutil = bin_dir / "diskutil"
            fake_diskutil.write_text(
                f"""#!/usr/bin/env python3
import json, plistlib, sys
from pathlib import Path
state = json.loads(Path({str(state_file)!r}).read_text(encoding='utf-8'))
target = sys.argv[3] if len(sys.argv) > 3 else '/'
entry = state[target] if target in state else state.get('__default__', {{}})
if entry.get('fail'):
    sys.exit(1)
plist = {{'MountPoint': target}}
if entry.get('uuid'):
    plist['VolumeUUID'] = entry['uuid']
if entry.get('mount_from'):
    plist['MountFromName'] = entry['mount_from']
sys.stdout.buffer.write(plistlib.dumps(plist))
""",
                encoding="utf-8",
            )
            fake_diskutil.chmod(fake_diskutil.stat().st_mode | stat.S_IXUSR)

            fake_mount = bin_dir / "mount"
            mount_out_file = root / "mount_out.txt"
            mount_out_file.write_text("", encoding="utf-8")
            fake_mount.write_text(
                f"""#!/usr/bin/env python3
from pathlib import Path
print(Path({str(mount_out_file)!r}).read_text(encoding='utf-8'))
""",
                encoding="utf-8",
            )
            fake_mount.chmod(fake_mount.stat().st_mode | stat.S_IXUSR)

            from studio.settings import archive_location_config as alc

            store = ArchiveLocationConfigStore(root / "settings")
            mount_root = (root / "volumes").resolve()
            vol_a = mount_root / "素材一号"
            sub_a = vol_a / "archive"
            vol_a_relocated = mount_root / "素材一号 1"
            sub_a_relocated = vol_a_relocated / "archive"
            net_vol = mount_root / "nas"
            net_sub = net_vol / "archive"
            bad_vol = mount_root / "mystery"
            bad_sub = bad_vol / "archive"
            for d in (sub_a, sub_a_relocated, net_sub, bad_sub):
                d.mkdir(parents=True)

            fake_mounts = {vol_a, vol_a_relocated, net_vol, bad_vol}
            fake_paths = {vol_a, sub_a, vol_a_relocated, sub_a_relocated, net_vol, net_sub, bad_vol, bad_sub}

            env_patch = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}
            orig_stat = os.stat
            orig_is_mount = Path.is_mount

            def fake_is_mount(self: Path) -> bool:
                if self in fake_mounts:
                    return True
                return orig_is_mount(self)

            fake_dev = {"value": 101}

            def fake_stat(p, *args, **kwargs):
                st = orig_stat(p, *args, **kwargs)
                if not isinstance(p, int) and Path(p) in fake_paths:
                    return os.stat_result((
                        st.st_mode, st.st_ino, fake_dev["value"], st.st_nlink,
                        st.st_uid, st.st_gid, st.st_size, st.st_atime, st.st_mtime, st.st_ctime,
                    ))
                return st

            state_file.write_text(json.dumps({
                str(vol_a): {"uuid": "AAAA-BBBB-1111"},
                str(vol_a_relocated): {"uuid": "AAAA-BBBB-1111"},
                "__default__": {"uuid": "LOCAL-UUID-0001"},
            }), encoding="utf-8")

            alc.clear_volume_id_cache()
            with (
                mock.patch.dict(os.environ, env_patch),
                mock.patch("sys.platform", "darwin"),
                mock.patch.object(Path, "is_mount", fake_is_mount),
                mock.patch("os.stat", fake_stat),
            ):
                # 1. Register disk with st_dev=101 -> uuid:AAAA-BBBB-1111
                reg = register_location(
                    store,
                    folder_ref="ref-a",
                    label="素材一号",
                    is_browser=True,
                    folder_resolver=lambda _a, _r: sub_a,
                )
                loc_id = reg["location"]["id"]
                self.assertEqual(reg["location"]["volumeId"], "uuid:AAAA-BBBB-1111")

                # 2. Same disk, DIFFERENT st_dev=202 -> still recognized as SAME disk!
                fake_dev["value"] = 202
                same_view = resolve_locations(store)
                self.assertTrue(same_view["locations"][0]["online"])
                self.assertFalse(same_view["locations"][0]["volumeChanged"])

                # 3. Different disk with SAME st_dev=202 and DIFFERENT UUID -> detected as volume_changed!
                state_file.write_text(json.dumps({
                    str(vol_a): {"uuid": "IMPOSTOR-9999"},
                    "__default__": {"uuid": "LOCAL-UUID-0001"},
                }), encoding="utf-8")
                alc.clear_volume_id_cache()
                swapped = resolve_locations(store)
                self.assertFalse(swapped["locations"][0]["online"])
                self.assertTrue(swapped["locations"][0]["volumeChanged"])

                # 4. Relocated mount point (素材一号 1) with matching UUID -> found automatically!
                state_file.write_text(json.dumps({
                    str(vol_a): {"uuid": "IMPOSTOR-9999"},
                    str(vol_a_relocated): {"uuid": "AAAA-BBBB-1111"},
                    "__default__": {"uuid": "LOCAL-UUID-0001"},
                }), encoding="utf-8")
                alc.clear_volume_id_cache()
                relocated_path = alc.resolve_archive_location_path(store, loc_id, mount_roots=[mount_root])
                self.assertEqual(relocated_path, sub_a_relocated.resolve())

                # 5. Network mount with no VolumeUUID falls back to //host/share source.
                state_file.write_text(json.dumps({
                    str(net_vol): {"mount_from": "//nas.local/media"},
                    "__default__": {"uuid": "LOCAL-UUID-0001"},
                }), encoding="utf-8")
                mount_out_file.write_text(f"//nas.local/media on {net_vol} (smbfs, nodev)\n", encoding="utf-8")
                alc.clear_volume_id_cache()
                net_reg = register_location(
                    store,
                    folder_ref="ref-net",
                    label="群晖",
                    is_browser=True,
                    folder_resolver=lambda _a, _r: net_sub,
                )
                self.assertTrue(net_reg["location"]["volumeId"].startswith("net:"))

                # 6. Neither VolumeUUID nor network source -> rejects registration with Chinese message.
                state_file.write_text(json.dumps({
                    str(bad_vol): {},
                    "__default__": {"uuid": "LOCAL-UUID-0001"},
                }), encoding="utf-8")
                alc.clear_volume_id_cache()
                with self.assertRaises(ArchiveLocationConfigError) as err:
                    register_location(
                        store,
                        folder_ref="ref-bad",
                        label="未知盘",
                        is_browser=True,
                        folder_resolver=lambda _a, _r: bad_sub,
                    )
                self.assertEqual(err.exception.code, "volume_identity_unavailable")
                self.assertIn("认不出这是哪块盘，换一个文件夹", str(err.exception))

    def test_linux_findmnt_volume_identity(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            fake_findmnt = bin_dir / "findmnt"
            out_file = root / "findmnt.txt"
            fake_findmnt.write_text(
                f"""#!/usr/bin/env python3
from pathlib import Path
print(Path({str(out_file)!r}).read_text(encoding='utf-8'))
""",
                encoding="utf-8",
            )
            fake_findmnt.chmod(fake_findmnt.stat().st_mode | stat.S_IXUSR)

            from studio.settings import archive_location_config as alc

            target = root / "disk"
            target.mkdir()
            env_patch = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}
            with mock.patch.dict(os.environ, env_patch), mock.patch("sys.platform", "linux"):
                out_file.write_text("1234-5678-ABCD /dev/sdb1\n", encoding="utf-8")
                alc.clear_volume_id_cache()
                self.assertEqual(alc._native_volume_id(target), "uuid:1234-5678-ABCD")

                out_file.write_text("//server/share\n", encoding="utf-8")
                alc.clear_volume_id_cache()
                self.assertTrue((alc._native_volume_id(target) or "").startswith("net:"))

                out_file.write_text("/dev/loop0\n", encoding="utf-8")
                alc.clear_volume_id_cache()
                self.assertIsNone(alc._native_volume_id(target))

    def test_rejects_non_browser_forged_fields_escape_and_stale_revision(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = ArchiveLocationConfigStore(root / "settings")
            disk = root / "disk"
            disk.mkdir()
            probe = lambda _p: {"volumeId": "vol-1", "availableBytes": 4096}
            resolver = lambda _a, _r: disk

            with self.assertRaises(ArchiveLocationConfigError) as err:
                register_location(
                    store, folder_ref="f1", is_browser=False, volume_probe=probe, folder_resolver=resolver,
                )
            self.assertEqual(err.exception.code, "browser_required")

            for bad_field in (
                {"readback_state": "verified"},
                {"verified": True},
                {"checksum": HASH_A},
                {"sha256": HASH_A},
                {"command": "rm -rf /"},
                {"path": "/Volumes/fake"},
            ):
                with self.subTest(bad_field=bad_field):
                    with self.assertRaises(ArchiveLocationConfigError) as ferr:
                        register_location(
                            store, folder_ref="f1", is_browser=True, extra_fields=bad_field,
                            volume_probe=probe, folder_resolver=resolver,
                        )
                    self.assertEqual(ferr.exception.code, "invalid_registration")

            for bad_ref in ("../escape", "/Volumes/disk", "file:///tmp/x", "a/b"):
                with self.subTest(bad_ref=bad_ref):
                    with self.assertRaises(ArchiveLocationConfigError) as rerr:
                        register_location(
                            store, folder_ref=bad_ref, is_browser=True, volume_probe=probe, folder_resolver=resolver,
                        )
                    self.assertEqual(rerr.exception.code, "invalid_folder_ref")

            # Stale revision fails with revision_conflict.
            with self.assertRaises(ArchiveLocationConfigError) as rev_err:
                register_location(
                    store, folder_ref="f1", revision=99, is_browser=True,
                    volume_probe=probe, folder_resolver=resolver,
                )
            self.assertEqual(rev_err.exception.code, "revision_conflict")

    def test_corrupt_bindings_is_unreadable_not_empty(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = ArchiveLocationConfigStore(Path(directory) / "settings")
            store.initialize()
            (store.work_dir / BINDINGS_FILE_NAME).write_text("{not-json", encoding="utf-8")
            with self.assertRaises(ArchiveLocationConfigError) as err:
                resolve_locations(store)
            self.assertEqual(err.exception.code, "bindings_unreadable")


if __name__ == "__main__":
    unittest.main()

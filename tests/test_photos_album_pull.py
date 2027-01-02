from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from intake import photos_album_pull as pull_mod
from media_ops import scan_media_manifest as scanner

SWIFT_SOURCE = ROOT / "scripts" / "intake" / "photos_album" / "PhotosAlbumExport.swift"
INFO_PLIST = ROOT / "scripts" / "intake" / "photos_album" / "Info.plist"


def _make_jpeg_bytes(color: tuple[int, int, int]) -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".jpg") as tmp:
        Image.new("RGB", (8, 8), color=color).save(tmp.name, format="JPEG")
        return Path(tmp.name).read_bytes()


FAKE_HELPER_SCRIPT = r"""#!/usr/bin/env python3
import base64
import fcntl
import json
import os
import sys
from pathlib import Path

def main():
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

    if mode == "status":
        payload = dict(scenario["status"])
        if opts.get("prompt") and scenario.get("status_after_prompt"):
            payload = dict(scenario["status_after_prompt"])
        result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return 0 if payload.get("ok") else 1

    if mode == "list":
        payload = dict(scenario["list"])
        result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return 0 if payload.get("ok") else 1

    if mode == "export":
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
            result_path.write_text(json.dumps({
                "ok": False,
                "mode": "export",
                "code": "busy",
                "message": "export dir locked",
            }, ensure_ascii=False), encoding="utf-8")
            return 1

        try:
            exports = scenario.get("exports", {})
            items = []
            stopped_reason = None

            for idx, asset_id in enumerate(ids):
                spec = exports.get(asset_id)
                if not spec:
                    items.append({
                        "localIdentifier": asset_id,
                        "ok": False,
                        "code": "asset_not_found",
                        "message": "missing in scenario",
                        "resources": [],
                    })
                    continue
                if not spec.get("ok", True):
                    code = spec.get("code", "export_failed")
                    items.append({
                        "localIdentifier": asset_id,
                        "creationDate": spec.get("creationDate"),
                        "modificationDate": spec.get("modificationDate"),
                        "mediaType": spec.get("mediaType", "image"),
                        "isLivePhoto": spec.get("isLivePhoto", False),
                        "ok": False,
                        "code": code,
                        "message": spec.get("message", code),
                        "resources": [],
                    })
                    if code in {"no_space", "space_unreadable"}:
                        stopped_reason = code
                        break
                    continue

                out_resources = []
                for ridx, rspec in enumerate(spec.get("resources", [])):
                    raw_name = rspec["originalFilename"]
                    staged = f"{idx:06d}{ridx:04d}"
                    raw = base64.b64decode(rspec["content_b64"])
                    part_file = dest / (staged + ".part")
                    final_file = dest / staged
                    part_file.write_bytes(raw)
                    os.rename(part_file, final_file)
                    out_resources.append({
                        "type": rspec["type"],
                        "originalFilename": raw_name,
                        "stagedFilename": staged,
                        "bytesWritten": len(raw),
                        "fileSize": len(raw),
                    })

                items.append({
                    "localIdentifier": asset_id,
                    "creationDate": spec.get("creationDate"),
                    "modificationDate": spec.get("modificationDate"),
                    "mediaType": spec.get("mediaType", "image"),
                    "isLivePhoto": spec.get("isLivePhoto", False),
                    "ok": True,
                    "code": "ok",
                    "message": "ok",
                    "resources": out_resources,
                })

            ok_count = sum(1 for it in items if it.get("ok"))
            fail_count = len(items) - ok_count
            payload = {
                "ok": stopped_reason is None and fail_count == 0,
                "mode": "export",
                "code": stopped_reason or ("partial_failed" if fail_count else "ok"),
                "authorization": scenario.get("list", {}).get("authorization", "authorized"),
                "limited": False,
                "album": opts.get("album", ""),
                "stopped_reason": stopped_reason,
                "requested_count": len(ids),
                "exported_count": ok_count,
                "failed_count": fail_count,
                "items": items,
            }
            result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 0 if payload["ok"] else 1
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    return 2

if __name__ == "__main__":
    raise SystemExit(main())
"""


def _b64(data: bytes) -> str:
    import base64

    return base64.b64encode(data).decode("ascii")


def _write_run_marker(run_dir: Path) -> None:
    (run_dir / "run.json").write_text(
        json.dumps(
            {
                "marker": "photos-album-pull-run",
                "version": 1,
                "run_id": run_dir.name,
            }
        ),
        encoding="utf-8",
    )


def _named(name, identifier):
    path = Path(name)
    digest = hashlib.sha256(identifier.encode()).hexdigest()[:8]
    return f"{path.stem}_{digest}{path.suffix}"


class PhotosAlbumPullTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test-photos-album-")
        self.tmp_dir = Path(self._tmp.name)
        self.media_root = self.tmp_dir / "media"
        self.media_root.mkdir(parents=True, exist_ok=True)
        self.fake_helper = self.tmp_dir / "fake_helper.py"
        self.fake_helper.write_text(FAKE_HELPER_SCRIPT, encoding="utf-8")
        self.fake_helper.chmod(self.fake_helper.stat().st_mode | stat.S_IXUSR)
        self.fixed_now = datetime(2026, 12, 29, 10, 30, 0, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_launcher(
        self, scenario: dict
    ) -> tuple[pull_mod.HelperLauncher, list[dict]]:
        scenario_file = self.tmp_dir / f"scenario-{len(list(self.tmp_dir.glob('scenario-*.json')))}.json"
        scenario_file.write_text(json.dumps(scenario, ensure_ascii=False), encoding="utf-8")
        calls: list[dict] = []

        def launcher(app_path: Path, helper_args: list[str], result_path: Path, timeout: int | None) -> int:
            calls.append({"args": list(helper_args), "timeout": timeout})
            proc = subprocess.run(
                [sys.executable, str(self.fake_helper), "--scenario", str(scenario_file), *helper_args],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return proc.returncode

        return launcher, calls

    @staticmethod
    def _strip_swift_comments(source: str) -> str:
        import re

        no_block = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
        return re.sub(r"//[^\n]*", "", no_block)

    @classmethod
    def _check_swift_photokit_write_policy(cls, source: str) -> list[str]:
        import re

        violations: list[str] = []
        # Unconditionally forbidden APIs anywhere in source (including comments).
        for forbidden in (
            "deleteAssets",
            "removeAssets",
            "deleteAssetCollections",
            "removeAssetCollections",
            "moveAssets",
            "replaceAssets",
            "insertAssets",
            "PHCollectionListChangeRequest",
            "PHAssetCreationRequest",
            "PHAssetResourceCreationOptions",
            "addResource(",
            "creationRequestForAssetFromImage",
        ):
            if forbidden in source:
                violations.append(f"forbidden_token:{forbidden}")

        code = cls._strip_swift_comments(source)

        # Every PHAssetChangeRequest usage must be strictly video import creationRequestForAssetFromVideo(atFileURL:).
        for m in re.finditer(r"PHAssetChangeRequest\b([^\n]*)", code):
            tail = m.group(1)
            if not tail.startswith(".creationRequestForAssetFromVideo(atFileURL:"):
                violations.append(f"disallowed_asset_request:{m.group(0).strip()}")

        # Every PHAssetCollectionChangeRequest usage must be either album creation or
        # PHAssetCollectionChangeRequest(for: ...) followed only by addAssets.
        for m in re.finditer(r"PHAssetCollectionChangeRequest\b([^\n]*)", code):
            tail = m.group(1)
            if not (
                tail.startswith(".creationRequestForAssetCollection(withTitle:")
                or tail.startswith("(for:")
            ):
                violations.append(f"disallowed_collection_request:{m.group(0).strip()}")

        # Inspect every performChanges / performChangesAndWait block.
        # Only two blocks are allowed: album-add in handleAlbumAdd, and video import in handleFilmImport.
        perf_matches = list(re.finditer(r"\bperformChanges(?:AndWait)?\s*\{", code))
        if len(perf_matches) > 2:
            violations.append(f"too_many_perform_changes:{len(perf_matches)}")

        handle_add_pos = code.find("private func handleAlbumAdd(")
        handle_add_end = code.find("private func ", handle_add_pos + 10) if handle_add_pos >= 0 else -1
        handle_film_pos = code.find("private func handleFilmImport(")
        handle_film_end = code.find("private func ", handle_film_pos + 10) if handle_film_pos >= 0 else -1

        album_allowed_stmt_patterns = (
            re.compile(r"^if\s+let\s+[A-Za-z_]\w*\s*=\s*[A-Za-z_]\w*\s*\{$"),
            re.compile(r"^\}\s*else\s*\{$"),
            re.compile(r"^\}$"),
            re.compile(r"^return$"),
            re.compile(r"^(?:changeRequestMissing|albumCreated)\s*=\s*true$"),
            re.compile(r"^guard\s+let\s+[A-Za-z_]\w*\s*=\s*PHAssetCollectionChangeRequest\(for:\s*[A-Za-z_]\w*\)\s+else\s*\{$"),
            re.compile(r"^let\s+[A-Za-z_]\w*\s*=\s*PHAssetCollectionChangeRequest\.creationRequestForAssetCollection\(withTitle:\s*[A-Za-z_][\w.]*\)$"),
            re.compile(r"^[A-Za-z_]\w*\.addAssets\([^()]+\)$"),
        )
        film_allowed_stmt_patterns = (
            re.compile(r"^let\s+[A-Za-z_]\w*\s*=\s*PHAssetChangeRequest\.creationRequestForAssetFromVideo\(atFileURL:\s*[A-Za-z_]\w*\)$"),
            re.compile(r"^[A-Za-z_]\w*\s*=\s*[A-Za-z_]\w*\?\.placeholderForCreatedAsset\?\.localIdentifier$"),
        )

        album_blocks = 0
        film_blocks = 0
        for pm in perf_matches:
            in_album_add = (
                handle_add_pos >= 0
                and pm.start() >= handle_add_pos
                and (handle_add_end < 0 or pm.start() < handle_add_end)
            )
            in_film_import = (
                handle_film_pos >= 0
                and pm.start() >= handle_film_pos
                and (handle_film_end < 0 or pm.start() < handle_film_end)
            )
            if in_album_add:
                album_blocks += 1
                allowed_stmt_patterns = album_allowed_stmt_patterns
            elif in_film_import:
                film_blocks += 1
                allowed_stmt_patterns = film_allowed_stmt_patterns
            else:
                violations.append("perform_changes_outside_allowed_handlers")
                continue

            # Extract balanced brace block.
            depth = 0
            idx = pm.end() - 1
            end_idx = len(code)
            while idx < len(code):
                ch = code[idx]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        end_idx = idx
                        break
                idx += 1
            block = code[pm.end() : end_idx]
            # Item 15 + P04: Restrict every statement inside performChanges/performChangesAndWait strictly
            # to allowed album-add or finalized-video-import statements.
            for raw_stmt in re.split(r"[\n;]", block):
                stmt = raw_stmt.strip()
                if not stmt:
                    continue
                if not any(pat.fullmatch(stmt) for pat in allowed_stmt_patterns):
                    violations.append(f"disallowed_write_block_statement:{stmt}")

        if album_blocks > 1:
            violations.append(f"too_many_album_perform_changes:{album_blocks}")
        if film_blocks > 1:
            violations.append(f"too_many_film_perform_changes:{film_blocks}")

        # Verify preview implementation never calls requestData( (no original downloads).
        preview_start = code.find("private func exportSinglePreview(")
        album_add_start = code.find("private func handleAlbumAdd(")
        if preview_start >= 0 and album_add_start > preview_start:
            preview_section = code[preview_start:album_add_start]
            if "requestData(" in preview_section:
                violations.append("preview_calls_requestData")

        return violations

    def test_people_album_write_boundary(self):
        import re

        def safe(source):
            forbidden = ("deleteAssets", "deleteAssetCollections", "removeAssetCollections",
                         "replaceAssets", "insertAssets", "PHCollectionListChangeRequest",
                         "PHAssetChangeRequest", "PHAssetCreationRequest", "PHAssetResourceCreationOptions",
                         "addResource", "creationRequestForAssetFrom", "setTitle", "setValue(")
            if re.search(r"\bmoveAssets\b", source) or any(token in source for token in forbidden):
                return False
            code = self._strip_swift_comments(source)
            block = """
                try PHPhotoLibrary.shared().performChangesAndWait {
                    if let album = album {
                        guard let change = PHAssetCollectionChangeRequest(for: album) else { return }
                        change.title = title
                        if !add.isEmpty { change.addAssets(add as NSArray) }
                        if !remove.isEmpty { change.removeAssets(remove as NSArray) }
                    } else {
                        let change = PHAssetCollectionChangeRequest.creationRequestForAssetCollection(withTitle: title)
                        if !add.isEmpty { change.addAssets(add as NSArray) }
                    }
                }
            """
            start = code.find("private func commitPeopleAlbum(")
            if start < 0:
                return False
            end = code.index("\n}", start)
            if " ".join(block.split()) not in " ".join(code[start:end].split()):
                return False
            return (code.count("performChanges") == 1 and code.count("PHAssetCollectionChangeRequest") == 2
                    and code.count("removeAssets") == 1 and code.count("addAssets") == 2
                    and len(re.findall(r"\.title\s*=(?!=)", code)) == 1)

        source = SWIFT_SOURCE.with_name("PeopleAlbum.swift").read_text()
        self.assertTrue(safe(source))
        for extra in ("PHAssetChangeRequest(for: asset)", "PHAssetCollectionChangeRequest.deleteAssetCollections([])",
                      "change.moveAssets([])", "change.removeAssets([])", "change.title = name", "change.addAssets([])",
                      "PHPhotoLibrary.shared().performChanges {}", "PHAssetCreationRequest.forAsset()"):
            self.assertFalse(safe(source + "\n" + extra), extra)
        self.assertFalse(safe(source.replace("change.title = title", "change.title = other")))
        self.assertIn('case "people-album":', SWIFT_SOURCE.read_text())
        for guard in ('hasPrefix("人物·")', "add.count + remove.count <= 500", ".localIdentifier == id",
                      "authorizationStatus(for: .readWrite) == .authorized", "includeHiddenAssets"):
            self.assertIn(guard, source)

    def test_people_album_build_hash_tracks_both_sources(self):
        other = self.tmp_dir / "PeopleAlbum.swift"
        other.write_text("first")
        with patch.object(pull_mod, "PEOPLE_SWIFT_SOURCE", other):
            first = pull_mod._compute_build_hash(SWIFT_SOURCE, INFO_PLIST, "key")
            other.write_text("second")
            self.assertNotEqual(first, pull_mod._compute_build_hash(SWIFT_SOURCE, INFO_PLIST, "key"))

    def test_swift_source_allows_only_album_create_and_add_writes(self) -> None:
        source = SWIFT_SOURCE.read_text(encoding="utf-8")
        self.assertEqual(self._check_swift_photokit_write_policy(source), [])

        # Confirm the two allowed album-write APIs and whitelist are present.
        self.assertIn("PHAssetCollectionChangeRequest.creationRequestForAssetCollection(withTitle:", source)
        self.assertIn("PHAssetCollectionChangeRequest(for:", source)
        self.assertIn(".addAssets(", source)
        self.assertIn('"特别好"', source)
        self.assertIn('"建议删"', source)

        # Negative counter-examples MUST fail the source write policy guard.
        counter_examples = {
            "deleteAssets": source + "\n// bad\nPHAssetChangeRequest.deleteAssets([] as NSArray)\n",
            "removeAssets": source.replace(
                "request.addAssets(assetsToAdd as NSArray)",
                "request.removeAssets(assetsToAdd as NSArray)",
                1,
            ),
            "deleteAssetCollections": source + "\nPHAssetCollectionChangeRequest.deleteAssetCollections([] as NSArray)\n",
            "rename_title": source.replace(
                "request.addAssets(assetsToAdd as NSArray)",
                'request.title = "renamed"\n                    request.addAssets(assetsToAdd as NSArray)',
                1,
            ),
            "alias_rename_title": source.replace(
                "request.addAssets(assetsToAdd as NSArray)",
                'let alias = request\n                    alias.title = "renamed"\n                    request.addAssets(assetsToAdd as NSArray)',
                1,
            ),
            "creation_request": source + "\n_ = PHAssetCreationRequest.forAsset()\n",
            "modify_asset_request": source + "\n_ = PHAssetChangeRequest(for: asset)\n",
            "import_image_request": source.replace(
                "PHAssetChangeRequest.creationRequestForAssetFromVideo(atFileURL: videoURL)",
                "PHAssetChangeRequest.creationRequestForAssetFromImage(atFileURL: videoURL)",
                1,
            ),
            "film_mutate_favorite": source.replace(
                "createdAssetID = request?.placeholderForCreatedAsset?.localIdentifier",
                "request?.isFavorite = true\n            createdAssetID = request?.placeholderForCreatedAsset?.localIdentifier",
                1,
            ),
            "extra_performChanges": "PHPhotoLibrary.shared().performChangesAndWait {}\n" + source,
            "preview_requestData": source.replace(
                "manager.requestImage(",
                "manager.requestData(for: r, options: nil); manager.requestImage(",
                1,
            ),
        }
        for label, bad_src in counter_examples.items():
            violations = self._check_swift_photokit_write_policy(bad_src)
            self.assertTrue(violations, f"counter-example {label} unexpectedly passed write policy guard")

        plist_text = INFO_PLIST.read_text(encoding="utf-8")
        self.assertIn("local.production-desk.photos-album-export", plist_text)
        self.assertIn("<key>LSUIElement</key>", plist_text)
        self.assertIn("特别好", plist_text)
        self.assertIn("建议删", plist_text)
        self.assertIn("不删除、不修改照片", plist_text)

    @staticmethod
    def _check_swift_preview_seen_and_truncated_policy(source: str) -> list[str]:
        violations: list[str] = []
        if "var excludeIDsFilePath: String = \"\"" not in source:
            violations.append("missing_exclude_ids_option")
        if 'case "--exclude-ids-file":' not in source:
            violations.append("missing_exclude_ids_flag_parse")

        start = source.find("private func handlePreview(")
        end = source.find("private struct AlbumAddItemSpec", start)
        if start < 0 or end <= start:
            return ["missing_handle_preview"]
        body = source[start:end]

        if "loadIDs(from: opts.excludeIDsFilePath)" not in body:
            violations.append("missing_load_ids_call")
        if '"code": "invalid_exclude_ids_file"' not in body:
            violations.append("missing_invalid_exclude_ids_error")

        enum_start = body.find("fetched.enumerateObjects")
        enum_end = body.find("var itemResults:", enum_start)
        if enum_start < 0 or enum_end <= enum_start:
            violations.append("missing_enumerate_loop")
        else:
            loop = body[enum_start:enum_end]
            pos_seen = loop.find("excludedAssetIDs.contains(asset.localIdentifier)")
            pos_limit = loop.find("candidates.count >= opts.limit")
            pos_more = loop.find("hasMoreUnseen = true")
            pos_stop = loop.find("stop.pointee = true")
            if pos_seen < 0:
                violations.append("missing_seen_skip")
            if pos_limit < 0:
                violations.append("missing_limit_check")
            if pos_seen >= 0 and pos_limit >= 0 and pos_seen > pos_limit:
                violations.append("seen_checked_after_limit")
            if pos_more < 0 or pos_stop < 0 or pos_more > pos_stop:
                violations.append("missing_has_more_before_stop")

        if "let truncated = hasMoreUnseen || (stoppedReason != nil)" not in body:
            violations.append("truncated_missing_stopped_reason")
        if '"truncated": truncated' not in body:
            violations.append("truncated_not_returned")
        if '"already_seen_count": alreadySeenCount' not in body:
            violations.append("already_seen_count_not_returned")
        return violations

    def test_swift_source_preview_exclude_ids_and_truncated_policy(self) -> None:
        source = SWIFT_SOURCE.read_text(encoding="utf-8")
        self.assertEqual(self._check_swift_preview_seen_and_truncated_policy(source), [])

        counter_examples = {
            "missing_flag": source.replace('case "--exclude-ids-file":', 'case "--removed-flag":', 1),
            "swallow_load_error": source.replace('"code": "invalid_exclude_ids_file"', '"code": "ok"', 1),
            "limit_before_seen": source.replace(
                "        if excludedAssetIDs.contains(asset.localIdentifier) {\n"
                "            alreadySeenCount += 1\n"
                "            return\n"
                "        }\n"
                "        if candidates.count >= opts.limit {\n"
                "            hasMoreUnseen = true\n"
                "            stop.pointee = true\n"
                "            return\n"
                "        }",
                "        if candidates.count >= opts.limit {\n"
                "            hasMoreUnseen = true\n"
                "            stop.pointee = true\n"
                "            return\n"
                "        }\n"
                "        if excludedAssetIDs.contains(asset.localIdentifier) {\n"
                "            alreadySeenCount += 1\n"
                "            return\n"
                "        }",
                1,
            ),
            "drop_stopped_reason": source.replace(
                "let truncated = hasMoreUnseen || (stoppedReason != nil)",
                "let truncated = hasMoreUnseen",
                1,
            ),
            "omit_truncated": source.replace('"truncated": truncated,', "", 1),
        }
        for label, bad_src in counter_examples.items():
            violations = self._check_swift_preview_seen_and_truncated_policy(bad_src)
            self.assertTrue(violations, f"counter-example {label} unexpectedly passed preview policy guard")

    def test_photo_video_live_pair_scan_and_edited_live(self) -> None:
        jpg_plain = _make_jpeg_bytes((200, 10, 10))
        jpg_live = _make_jpeg_bytes((10, 200, 10))
        jpg_edited_orig = _make_jpeg_bytes((10, 10, 200))
        jpg_edited_full = _make_jpeg_bytes((200, 200, 10))
        mov_plain = b"fake-video-bytes-01"
        mov_live = b"fake-live-motion-01"
        mov_edited_orig = b"fake-live-motion-orig"
        mov_edited_full = b"fake-live-motion-full"

        scenario = {
            "status": {"ok": True, "authorization": "authorized", "album_found": True, "album_count": 1, "asset_count": 4},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "limited": False,
                "album": "进制作台",
                "assets": [
                    {
                        "localIdentifier": "ID-EDITED-LIVE",
                        "creationDate": "2026-12-28T03:00:00Z",
                        "modificationDate": "2026-12-28T04:00:00Z",
                        "mediaType": "image",
                        "isLivePhoto": True,
                        "resources": [],
                    },
                    {
                        "localIdentifier": "ID-PHOTO",
                        "creationDate": "2026-12-28T01:00:00Z",
                        "modificationDate": "2026-12-28T01:00:00Z",
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "resources": [],
                    },
                    {
                        "localIdentifier": "ID-LIVE",
                        "creationDate": "2026-12-28T02:00:00Z",
                        "modificationDate": "2026-12-28T02:00:00Z",
                        "mediaType": "image",
                        "isLivePhoto": True,
                        "resources": [],
                    },
                    {
                        "localIdentifier": "ID-VIDEO",
                        "creationDate": "2026-12-28T02:30:00Z",
                        "modificationDate": "2026-12-28T02:30:00Z",
                        "mediaType": "video",
                        "isLivePhoto": False,
                        "resources": [],
                    },
                ],
            },
            "exports": {
                "ID-PHOTO": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-28T01:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [
                        {"type": "photo", "originalFilename": "IMG_0001.JPG", "content_b64": _b64(jpg_plain)},
                        {"type": "adjustmentData", "originalFilename": "ignore.plist", "content_b64": _b64(b"x")},
                    ],
                },
                "ID-LIVE": {
                    "creationDate": "2026-12-28T02:00:00Z",
                    "modificationDate": "2026-12-28T02:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": True,
                    "resources": [
                        {"type": "photo", "originalFilename": "IMG_0002.JPG", "content_b64": _b64(jpg_live)},
                        {"type": "pairedVideo", "originalFilename": "IMG_0002_PAIR.MOV", "content_b64": _b64(mov_live)},
                    ],
                },
                "ID-VIDEO": {
                    "creationDate": "2026-12-28T02:30:00Z",
                    "modificationDate": "2026-12-28T02:30:00Z",
                    "mediaType": "video",
                    "isLivePhoto": False,
                    "resources": [
                        {"type": "video", "originalFilename": "VID_0003.MOV", "content_b64": _b64(mov_plain)},
                    ],
                },
                "ID-EDITED-LIVE": {
                    "creationDate": "2026-12-28T03:00:00Z",
                    "modificationDate": "2026-12-28T04:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": True,
                    "resources": [
                        {"type": "photo", "originalFilename": "IMG_0004.JPG", "content_b64": _b64(jpg_edited_orig)},
                        {"type": "pairedVideo", "originalFilename": "IMG_0004.MOV", "content_b64": _b64(mov_edited_orig)},
                        {"type": "fullSizePhoto", "originalFilename": "FullSizeRender.JPG", "content_b64": _b64(jpg_edited_full)},
                        {"type": "fullSizePairedVideo", "originalFilename": "FullSizeRender.MOV", "content_b64": _b64(mov_edited_full)},
                    ],
                },
            },
        }
        launcher, _ = self._make_launcher(scenario)
        res = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["code"], "ok")
        self.assertEqual(
            [p["localIdentifier"] for p in res["pulled"]],
            ["ID-PHOTO", "ID-LIVE", "ID-VIDEO", "ID-EDITED-LIVE"],
        )

        inbox_dir = self.media_root / "inbox" / "手机相册_2026-12-29"
        expected_files = {
            _named("IMG_0001.JPG", "ID-PHOTO"),
            _named("IMG_0002.JPG", "ID-LIVE"),
            _named("IMG_0002.MOV", "ID-LIVE"),
            _named("VID_0003.MOV", "ID-VIDEO"),
            _named("IMG_0004.JPG", "ID-EDITED-LIVE"),
            _named("IMG_0004.MOV", "ID-EDITED-LIVE"),
            _named("IMG_0004_已修.JPG", "ID-EDITED-LIVE"),
            _named("IMG_0004_已修.MOV", "ID-EDITED-LIVE"),
        }
        self.assertEqual({p.name for p in inbox_dir.iterdir()}, expected_files)

        with patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(self.media_root)}), patch.object(
            scanner, "video_info", return_value={"duration_sec": 1.5, "video_codec": "hevc"}
        ):
            manifest = scanner.scan_folder(inbox_dir)
        by_name = {row["filename"]: row for row in manifest["items"]}

        self.assertIsNotNone(by_name[_named("IMG_0002.JPG", "ID-LIVE")].get("live_group_id"))
        self.assertEqual(
            by_name[_named("IMG_0002.JPG", "ID-LIVE")]["live_group_id"],
            by_name[_named("IMG_0002.MOV", "ID-LIVE")]["live_group_id"],
        )
        self.assertEqual(by_name[_named("IMG_0002.JPG", "ID-LIVE")]["live_photo_role"], "still")
        self.assertEqual(by_name[_named("IMG_0002.MOV", "ID-LIVE")]["live_photo_role"], "motion")

        self.assertIsNotNone(by_name[_named("IMG_0004.JPG", "ID-EDITED-LIVE")].get("live_group_id"))
        self.assertEqual(
            by_name[_named("IMG_0004.JPG", "ID-EDITED-LIVE")]["live_group_id"],
            by_name[_named("IMG_0004.MOV", "ID-EDITED-LIVE")]["live_group_id"],
        )
        self.assertIsNotNone(by_name[_named("IMG_0004_已修.JPG", "ID-EDITED-LIVE")].get("live_group_id"))
        self.assertEqual(
            by_name[_named("IMG_0004_已修.JPG", "ID-EDITED-LIVE")]["live_group_id"],
            by_name[_named("IMG_0004_已修.MOV", "ID-EDITED-LIVE")]["live_group_id"],
        )
        self.assertNotEqual(
            by_name[_named("IMG_0004.JPG", "ID-EDITED-LIVE")]["live_group_id"],
            by_name[_named("IMG_0004_已修.JPG", "ID-EDITED-LIVE")]["live_group_id"],
        )

        res2 = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["code"], "nothing_new")
        self.assertEqual(res2["skipped_already_pulled"], 4)
        self.assertEqual({p.name for p in inbox_dir.iterdir()}, expected_files)

        staging_dir = self.media_root / ".photos-album-staging"
        self.assertEqual(list(staging_dir.iterdir()), [])

    def test_modification_date_change_skips_same_sha256_files(self) -> None:
        orig_jpg = _make_jpeg_bytes((50, 60, 70))
        edited_jpg = _make_jpeg_bytes((80, 90, 100))

        scenario_v1 = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {
                        "localIdentifier": "ID-EDIT-LATER",
                        "creationDate": "2026-12-28T01:00:00Z",
                        "modificationDate": "2026-12-28T01:00:00Z",
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "resources": [],
                    }
                ],
            },
            "exports": {
                "ID-EDIT-LATER": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-28T01:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [
                        {"type": "photo", "originalFilename": "IMG_5000.JPG", "content_b64": _b64(orig_jpg)},
                    ],
                }
            },
        }
        launcher1, _ = self._make_launcher(scenario_v1)
        res1 = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=launcher1,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res1["ok"])

        scenario_v2 = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {
                        "localIdentifier": "ID-EDIT-LATER",
                        "creationDate": "2026-12-28T01:00:00Z",
                        "modificationDate": "2026-12-29T02:00:00Z",
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "resources": [],
                    }
                ],
            },
            "exports": {
                "ID-EDIT-LATER": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-29T02:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [
                        {"type": "photo", "originalFilename": "IMG_5000.JPG", "content_b64": _b64(orig_jpg)},
                        {"type": "fullSizePhoto", "originalFilename": "IMG_5000.JPG", "content_b64": _b64(edited_jpg)},
                    ],
                }
            },
        }
        launcher2, _ = self._make_launcher(scenario_v2)
        res2 = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=launcher2,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["pulled"][0]["landedFiles"], ["inbox/手机相册_2026-12-29/" + _named("IMG_5000_已修.JPG", "ID-EDIT-LATER")])
        self.assertEqual(res2["pulled"][0]["skippedSameHashFiles"], ["inbox/手机相册_2026-12-29/" + _named("IMG_5000.JPG", "ID-EDIT-LATER")])
        inbox_dir = self.media_root / "inbox" / "手机相册_2026-12-29"
        self.assertEqual({p.name for p in inbox_dir.iterdir()}, {_named("IMG_5000.JPG", "ID-EDIT-LATER"), _named("IMG_5000_已修.JPG", "ID-EDIT-LATER")})

    def test_same_name_collision_incomplete_live_and_path_separator_rejection(self) -> None:
        jpg1 = _make_jpeg_bytes((1, 2, 3))
        jpg2 = _make_jpeg_bytes((4, 5, 6))
        mov1 = b"live-mov-a"
        mov2 = b"live-mov-b"

        scenario = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {"localIdentifier": "ID-DUP-1", "creationDate": "2026-12-28T01:00:00Z", "modificationDate": "2026-12-28T01:00:00Z", "mediaType": "image", "isLivePhoto": True},
                    {"localIdentifier": "ID-DUP-2", "creationDate": "2026-12-28T02:00:00Z", "modificationDate": "2026-12-28T02:00:00Z", "mediaType": "image", "isLivePhoto": True},
                    {"localIdentifier": "ID-HALF-LIVE", "creationDate": "2026-12-28T03:00:00Z", "modificationDate": "2026-12-28T03:00:00Z", "mediaType": "image", "isLivePhoto": True},
                    {"localIdentifier": "ID-BAD-PATH", "creationDate": "2026-12-28T04:00:00Z", "modificationDate": "2026-12-28T04:00:00Z", "mediaType": "image", "isLivePhoto": False},
                    {"localIdentifier": "ID-BAD-CTRL", "creationDate": "2026-12-28T05:00:00Z", "modificationDate": "2026-12-28T05:00:00Z", "mediaType": "image", "isLivePhoto": False},
                ],
            },
            "exports": {
                "ID-DUP-1": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-28T01:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": True,
                    "resources": [
                        {"type": "photo", "originalFilename": "img_1000.jpg", "content_b64": _b64(jpg1)},
                        {"type": "pairedVideo", "originalFilename": "img_1000.mov", "content_b64": _b64(mov1)},
                    ],
                },
                "ID-DUP-2": {
                    "creationDate": "2026-12-28T02:00:00Z",
                    "modificationDate": "2026-12-28T02:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": True,
                    "resources": [
                        {"type": "photo", "originalFilename": "IMG_1000.JPG", "content_b64": _b64(jpg2)},
                        {"type": "pairedVideo", "originalFilename": "IMG_1000.MOV", "content_b64": _b64(mov2)},
                    ],
                },
                "ID-HALF-LIVE": {
                    "creationDate": "2026-12-28T03:00:00Z",
                    "modificationDate": "2026-12-28T03:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": True,
                    "resources": [
                        {"type": "photo", "originalFilename": "HALF_LIVE.JPG", "content_b64": _b64(jpg1)},
                    ],
                },
                "ID-BAD-PATH": {
                    "creationDate": "2026-12-28T04:00:00Z",
                    "modificationDate": "2026-12-28T04:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [
                        {"type": "photo", "originalFilename": "../escape.jpg", "content_b64": _b64(jpg1)},
                    ],
                },
                "ID-BAD-CTRL": {
                    "creationDate": "2026-12-28T05:00:00Z",
                    "modificationDate": "2026-12-28T05:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [
                        {"type": "photo", "originalFilename": "bad\nname.jpg", "content_b64": _b64(jpg1)},
                    ],
                },
            },
        }
        launcher, _ = self._make_launcher(scenario)
        res = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "partial_failed")
        self.assertEqual([p["localIdentifier"] for p in res["pulled"]], ["ID-DUP-1", "ID-DUP-2"])

        failed_by_id = {f["localIdentifier"]: f["code"] for f in res["failed"]}
        self.assertEqual(failed_by_id["ID-HALF-LIVE"], "live_pair_incomplete")
        self.assertEqual(failed_by_id["ID-BAD-PATH"], "invalid_filename")
        self.assertEqual(failed_by_id["ID-BAD-CTRL"], "invalid_filename")

        inbox_dir = self.media_root / "inbox" / "手机相册_2026-12-29"
        self.assertEqual(
            {p.name for p in inbox_dir.iterdir()},
            {_named("img_1000.jpg", "ID-DUP-1"), _named("img_1000.mov", "ID-DUP-1"), _named("IMG_1000.JPG", "ID-DUP-2"), _named("IMG_1000.MOV", "ID-DUP-2")},
        )
        self.assertFalse((self.media_root / "inbox" / "escape.jpg").exists())
        self.assertFalse((self.media_root / "escape.jpg").exists())

    def test_empty_missing_ambiguous_unauthorized_and_limited_states(self) -> None:
        l_empty, _ = self._make_launcher(
            {
                "status": {"ok": True, "authorization": "authorized", "album_found": True, "album_count": 1, "asset_count": 0},
                "list": {"ok": True, "code": "ok", "authorization": "authorized", "limited": False, "album": "进制作台", "assets": []},
            }
        )
        r_empty = pull_mod.pull_album(media_root=self.media_root, launcher=l_empty)
        self.assertTrue(r_empty["ok"])
        self.assertEqual(r_empty["code"], "album_empty")

        l_missing, _ = self._make_launcher(
            {
                "status": {"ok": True, "authorization": "authorized", "album_found": False, "album_count": 0, "asset_count": 0},
                "list": {"ok": False, "code": "album_not_found", "authorization": "authorized", "limited": False, "album": "进制作台"},
            }
        )
        r_missing = pull_mod.pull_album(media_root=self.media_root, launcher=l_missing)
        self.assertFalse(r_missing["ok"])
        self.assertEqual(r_missing["code"], "album_not_found")

        l_ambig, _ = self._make_launcher(
            {
                "status": {"ok": True, "authorization": "authorized", "album_found": False, "album_count": 2},
                "list": {"ok": False, "code": "album_ambiguous", "authorization": "authorized", "limited": False, "album": "进制作台"},
            }
        )
        r_ambig = pull_mod.pull_album(media_root=self.media_root, launcher=l_ambig)
        self.assertFalse(r_ambig["ok"])
        self.assertEqual(r_ambig["code"], "album_ambiguous")

        for auth_state in ("not_determined", "denied", "restricted"):
            l_unauth, _ = self._make_launcher(
                {
                    "status": {"ok": False, "code": f"auth_{auth_state}", "authorization": auth_state, "limited": False},
                    "list": {"ok": False, "code": f"auth_{auth_state}", "authorization": auth_state, "limited": False},
                }
            )
            st = pull_mod.check_status(launcher=l_unauth)
            self.assertFalse(st["ok"])
            self.assertEqual(st["code"], f"auth_{auth_state}")
            self.assertEqual(st["authorization"], auth_state)

            pl = pull_mod.pull_album(media_root=self.media_root, launcher=l_unauth)
            self.assertFalse(pl["ok"])
            self.assertEqual(pl["code"], f"auth_{auth_state}")
            self.assertNotEqual(pl["code"], "album_empty")

        l_limited, _ = self._make_launcher(
            {
                "status": {"ok": False, "code": "auth_limited", "authorization": "limited", "limited": True, "album_found": True, "album_count": 1, "asset_count": 1},
                "list": {"ok": True, "code": "auth_limited", "authorization": "limited", "limited": True, "album": "进制作台", "assets": []},
            }
        )
        st_lim = pull_mod.check_status(launcher=l_limited)
        self.assertFalse(st_lim["ok"])
        self.assertEqual(st_lim["code"], "auth_limited")
        self.assertEqual(st_lim["authorization"], "limited")
        self.assertTrue(st_lim["limited"])

        pl_lim = pull_mod.pull_album(media_root=self.media_root, launcher=l_limited)
        self.assertFalse(pl_lim["ok"])
        self.assertEqual(pl_lim["code"], "auth_limited")
        self.assertEqual(pl_lim["authorization"], "limited")
        self.assertTrue(pl_lim["limited"])

    def test_low_disk_space_stops_and_unreadable_space_refuses_write(self) -> None:
        jpg = _make_jpeg_bytes((11, 22, 33))
        scenario = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {"localIdentifier": "ID-1", "creationDate": "2026-12-28T01:00:00Z", "modificationDate": "2026-12-28T01:00:00Z", "mediaType": "image", "isLivePhoto": False},
                    {"localIdentifier": "ID-2", "creationDate": "2026-12-28T02:00:00Z", "modificationDate": "2026-12-28T02:00:00Z", "mediaType": "image", "isLivePhoto": False},
                ],
            },
            "exports": {
                "ID-1": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-28T01:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [{"type": "photo", "originalFilename": "A.JPG", "content_b64": _b64(jpg)}],
                },
                "ID-2": {
                    "ok": False,
                    "code": "no_space",
                    "message": "disk floor reached",
                },
            },
        }
        launcher, calls = self._make_launcher(scenario)

        r_unread = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: None,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(r_unread["ok"])
        self.assertEqual(r_unread["code"], "space_unreadable")
        self.assertFalse(any("--mode" in c["args"] and "export" in c["args"] for c in calls))

        r_low = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=launcher,
            floor_bytes=8 * 1024**3,
            free_bytes_fn=lambda _: 4 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(r_low["ok"])
        self.assertEqual(r_low["code"], "no_space")
        self.assertFalse(any("--mode" in c["args"] and "export" in c["args"] for c in calls))

        r_mid = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(r_mid["ok"])
        self.assertEqual(r_mid["code"], "no_space")
        self.assertEqual([p["localIdentifier"] for p in r_mid["pulled"]], ["ID-1"])
        self.assertEqual(r_mid["failed"][0]["code"], "no_space")

    def test_corrupted_ledger_stops_without_treating_as_empty(self) -> None:
        state_dir = self.media_root / ".desk-state"
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "photos-album-pull.json").write_text("{corrupt json", encoding="utf-8")

        launcher, calls = self._make_launcher(
            {
                "status": {"ok": True, "authorization": "authorized"},
                "list": {"ok": True, "code": "ok", "authorization": "authorized", "assets": []},
            }
        )
        res = pull_mod.pull_album(media_root=self.media_root, launcher=launcher)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "ledger_unreadable")
        self.assertEqual(calls, [])

    def test_crash_after_landing_before_ledger_recovers_without_duplicate(self) -> None:
        jpg = _make_jpeg_bytes((77, 88, 99))
        scenario = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {"localIdentifier": "ID-CRASH", "creationDate": "2026-12-28T01:00:00Z", "modificationDate": "2026-12-28T01:00:00Z", "mediaType": "image", "isLivePhoto": False},
                ],
            },
            "exports": {
                "ID-CRASH": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-28T01:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [
                        {"type": "photo", "originalFilename": "CRASH_01.JPG", "content_b64": _b64(jpg)},
                    ],
                }
            },
        }
        unrelated = self.media_root / ".photos-album-staging" / "keep-other-dir"
        unrelated.mkdir(parents=True, exist_ok=True)
        (unrelated / "note.txt").write_text("do not delete", encoding="utf-8")

        launcher, _ = self._make_launcher(scenario)

        class SimulatedCrash(RuntimeError):
            pass

        def crash_before_ledger() -> None:
            raise SimulatedCrash("power lost after move before ledger write")

        with self.assertRaises(SimulatedCrash):
            pull_mod.pull_album(
                media_root=self.media_root,
                launcher=launcher,
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: self.fixed_now,
                on_before_ledger_write=crash_before_ledger,
            )

        inbox_dir = self.media_root / "inbox" / "手机相册_2026-12-29"
        self.assertTrue((inbox_dir / _named("CRASH_01.JPG", "ID-CRASH")).is_file())
        self.assertFalse((self.media_root / ".desk-state" / "photos-album-pull.json").exists())

        res = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["code"], "nothing_new")
        self.assertEqual(res["skipped_already_pulled"], 1)
        self.assertEqual(len(res["recovered"]), 1)
        self.assertEqual({p.name for p in inbox_dir.iterdir()}, {_named("CRASH_01.JPG", "ID-CRASH")})
        self.assertTrue((unrelated / "note.txt").is_file())

    def test_concurrent_flock_returns_busy(self) -> None:
        state_dir = self.media_root / ".desk-state"
        state_dir.mkdir(parents=True, exist_ok=True)
        lock_path = state_dir / "photos-album-pull.lock"
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            launcher, calls = self._make_launcher(
                {
                    "status": {"ok": True, "authorization": "authorized"},
                    "list": {"ok": True, "code": "ok", "authorization": "authorized", "assets": []},
                }
            )
            res = pull_mod.pull_album(media_root=self.media_root, launcher=launcher)
            self.assertFalse(res["ok"])
            self.assertEqual(res["code"], "busy")
            self.assertEqual(calls, [])
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def test_dry_run_and_limit_respect_oldest_first_without_writing(self) -> None:
        scenario = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {"localIdentifier": "ID-NEW", "creationDate": "2026-12-28T03:00:00Z", "modificationDate": "2026-12-28T03:00:00Z", "mediaType": "image", "isLivePhoto": False},
                    {"localIdentifier": "ID-OLD", "creationDate": "2026-12-28T01:00:00Z", "modificationDate": "2026-12-28T01:00:00Z", "mediaType": "image", "isLivePhoto": False},
                    {"localIdentifier": "ID-MID", "creationDate": "2026-12-28T02:00:00Z", "modificationDate": "2026-12-28T02:00:00Z", "mediaType": "image", "isLivePhoto": False},
                ],
            },
        }
        launcher, calls = self._make_launcher(scenario)
        res = pull_mod.pull_album(
            media_root=self.media_root,
            limit=2,
            dry_run=True,
            launcher=launcher,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["code"], "dry_run")
        self.assertEqual([p["localIdentifier"] for p in res["planned"]], ["ID-OLD", "ID-MID"])
        self.assertEqual(len(calls), 1)
        self.assertFalse((self.media_root / "inbox").exists())

    def test_non_darwin_build_returns_unsupported_platform(self) -> None:
        with patch.object(pull_mod.sys, "platform", "linux"):
            res = pull_mod.build_app(build_root=self.tmp_dir / "build")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "unsupported_platform")

    def test_build_refuses_ad_hoc_when_no_sign_identity(self) -> None:
        with patch.object(pull_mod.sys, "platform", "darwin"), patch.object(
            pull_mod.shutil, "which", return_value="/usr/bin/swiftc"
        ), patch.object(pull_mod.Path, "is_file", return_value=True), patch.object(
            pull_mod, "_list_codesign_fingerprints", return_value=([], "")
        ), patch.dict(os.environ, {}, clear=False):
            os.environ.pop(pull_mod.SIGN_IDENTITY_ENV, None)
            res = pull_mod.build_app(build_root=self.tmp_dir / "build")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "no_sign_identity")

    # --- Review round 1 fixes (points 1 to 9) ---

    def test_p1_recovery_keeps_inbox_and_stops_on_unreadable_or_modified_target(self) -> None:
        jpg = _make_jpeg_bytes((15, 25, 35))
        mov = b"live-motion-p1"
        inbox_dir = self.media_root / "inbox" / "手机相册_2026-12-29"
        inbox_dir.mkdir(parents=True, exist_ok=True)
        jpg_path = inbox_dir / "P1_LIVE.JPG"
        mov_path = inbox_dir / "P1_LIVE.MOV"
        jpg_path.write_bytes(jpg)
        mov_path.write_bytes(mov)
        jpg_sha = pull_mod.file_sha256(jpg_path)
        mov_sha = pull_mod.file_sha256(mov_path)

        crashed_run = self.media_root / ".photos-album-staging" / "run-20261229-000001-aaaa1111"
        crashed_run.mkdir(parents=True, exist_ok=True)
        _write_run_marker(crashed_run)
        intent_path = crashed_run / "commit-intent.json"
        intent_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "run_dir": crashed_run.name,
                    "localIdentifier": "ID-P1",
                    "modificationDate": "2026-12-28T01:00:00Z",
                    "creationDate": "2026-12-28T01:00:00Z",
                    "album": "进制作台",
                    "ledgerKey": "ID-P1||2026-12-28T01:00:00Z",
                    "pulledAt": "2026-12-29T00:00:00+00:00",
                    "moves": [
                        {
                            "stagedPath": str(crashed_run / "item_0000_00_photo.JPG"),
                            "destRelPath": "inbox/手机相册_2026-12-29/P1_LIVE.JPG",
                            "sha256": jpg_sha,
                            "resourceType": "photo",
                            "originalFilename": "P1_LIVE.JPG",
                        },
                        {
                            "stagedPath": str(crashed_run / "item_0000_01_pairedVideo.MOV"),
                            "destRelPath": "inbox/手机相册_2026-12-29/P1_LIVE.MOV",
                            "sha256": mov_sha,
                            "resourceType": "pairedVideo",
                            "originalFilename": "P1_LIVE.MOV",
                        },
                    ],
                    "skippedExisting": [],
                }
            ),
            encoding="utf-8",
        )

        launcher, calls = self._make_launcher(
            {
                "status": {"ok": True, "authorization": "authorized"},
                "list": {"ok": True, "code": "ok", "authorization": "authorized", "assets": []},
            }
        )

        # Case A: reading MOV raises PermissionError -> recovery_unreadable, NEVER deletes JPG or intent
        real_sha = pull_mod.file_sha256

        def flaky_sha(path: Path) -> str:
            if path.name == "P1_LIVE.MOV":
                raise PermissionError("cannot read MOV")
            return real_sha(path)

        with patch.object(pull_mod, "file_sha256", side_effect=flaky_sha):
            res_perm = pull_mod.pull_album(media_root=self.media_root, launcher=launcher)
        self.assertFalse(res_perm["ok"])
        self.assertEqual(res_perm["code"], "recovery_unreadable")
        self.assertTrue(jpg_path.is_file())
        self.assertTrue(mov_path.is_file())
        self.assertTrue(intent_path.is_file())
        self.assertEqual(calls, [])

        # Case B: target MOV modified by user -> recovery_unreadable, NEVER deletes JPG or MOV or intent
        mov_path.write_bytes(b"user-edited-mov-bytes")
        res_mod = pull_mod.pull_album(media_root=self.media_root, launcher=launcher)
        self.assertFalse(res_mod["ok"])
        self.assertEqual(res_mod["code"], "recovery_unreadable")
        self.assertTrue(jpg_path.is_file())
        self.assertEqual(mov_path.read_bytes(), b"user-edited-mov-bytes")
        self.assertTrue(intent_path.is_file())

    def test_p1_recovery_ignores_unowned_run_dir_and_symlinks(self) -> None:
        staging = self.media_root / ".photos-album-staging"
        unowned = staging / "run-foreign-dir"
        unowned.mkdir(parents=True, exist_ok=True)
        keep_file = unowned / "keep.txt"
        keep_file.write_text("foreign data", encoding="utf-8")
        # Even if it contains a parseable commit-intent.json, no run.json means DO NOT TOUCH
        (unowned / "commit-intent.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "run_dir": unowned.name,
                    "localIdentifier": "ID-X",
                    "modificationDate": "2026-12-28T01:00:00Z",
                    "ledgerKey": "ID-X||2026-12-28T01:00:00Z",
                    "moves": [],
                }
            ),
            encoding="utf-8",
        )

        # Also a symlink named run-symlink pointing outside staging
        outside = self.tmp_dir / "outside-target"
        outside.mkdir(parents=True, exist_ok=True)
        (outside / "important.txt").write_text("must survive", encoding="utf-8")
        _write_run_marker(outside)
        symlink_run = staging / "run-symlink"
        symlink_run.symlink_to(outside)

        launcher, _ = self._make_launcher(
            {
                "status": {"ok": True, "authorization": "authorized"},
                "list": {"ok": True, "code": "ok", "authorization": "authorized", "assets": []},
            }
        )
        res = pull_mod.pull_album(media_root=self.media_root, launcher=launcher)
        self.assertTrue(res["ok"], res)
        self.assertTrue(keep_file.is_file())
        self.assertTrue((outside / "important.txt").is_file())
        self.assertTrue(symlink_run.is_symlink())

    def test_p1_recovery_stops_on_corrupt_commit_intent(self) -> None:
        crashed_run = self.media_root / ".photos-album-staging" / "run-20261229-000002-bbbb2222"
        crashed_run.mkdir(parents=True, exist_ok=True)
        _write_run_marker(crashed_run)
        (crashed_run / "commit-intent.json").write_text("{truncated", encoding="utf-8")

        launcher, calls = self._make_launcher(
            {
                "status": {"ok": True, "authorization": "authorized"},
                "list": {"ok": True, "code": "ok", "authorization": "authorized", "assets": []},
            }
        )
        res = pull_mod.pull_album(media_root=self.media_root, launcher=launcher)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "recovery_unreadable")
        self.assertTrue((crashed_run / "commit-intent.json").is_file())
        self.assertEqual(calls, [])

    def test_p1_recovery_forward_completes_half_moved_and_move_incomplete_no_rollback(self) -> None:
        jpg = _make_jpeg_bytes((15, 25, 35))
        mov = b"live-motion-forward"
        jpg_other = _make_jpeg_bytes((99, 88, 77))

        scenario = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {"localIdentifier": "ID-HALF-MOVE", "creationDate": "2026-12-28T01:00:00Z", "modificationDate": "2026-12-28T01:00:00Z", "mediaType": "image", "isLivePhoto": True},
                    {"localIdentifier": "ID-NEXT", "creationDate": "2026-12-28T02:00:00Z", "modificationDate": "2026-12-28T02:00:00Z", "mediaType": "image", "isLivePhoto": False},
                ],
            },
            "exports": {
                "ID-HALF-MOVE": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-28T01:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": True,
                    "resources": [
                        {"type": "photo", "originalFilename": "FWD_LIVE.JPG", "content_b64": _b64(jpg)},
                        {"type": "pairedVideo", "originalFilename": "FWD_LIVE.MOV", "content_b64": _b64(mov)},
                    ],
                },
                "ID-NEXT": {
                    "creationDate": "2026-12-28T02:00:00Z",
                    "modificationDate": "2026-12-28T02:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [
                        {"type": "photo", "originalFilename": "NEXT.JPG", "content_b64": _b64(jpg_other)},
                    ],
                },
            },
        }
        launcher, _ = self._make_launcher(scenario)

        real_link = os.link
        link_calls = {"n": 0}

        def fail_second_link(src, dst):
            link_calls["n"] += 1
            if link_calls["n"] == 2:
                raise OSError(errno.EACCES, "simulated permission error on second file")
            return real_link(src, dst)

        with patch.object(pull_mod.os, "link", side_effect=fail_second_link):
            res1 = pull_mod.pull_album(
                media_root=self.media_root,
                launcher=launcher,
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: self.fixed_now,
            )

        self.assertFalse(res1["ok"])
        self.assertEqual(res1["code"], "move_incomplete")
        inbox_dir = self.media_root / "inbox" / "手机相册_2026-12-29"
        # First file MUST remain in inbox (no rollback!), second item must NOT have landed
        self.assertTrue((inbox_dir / _named("FWD_LIVE.JPG", "ID-HALF-MOVE")).is_file())
        self.assertFalse((inbox_dir / _named("FWD_LIVE.MOV", "ID-HALF-MOVE")).exists())
        self.assertFalse((inbox_dir / _named("NEXT.JPG", "ID-NEXT")).exists())
        # Staging run dir and commit-intent preserved
        run_dirs = [p for p in (self.media_root / ".photos-album-staging").iterdir() if p.name.startswith("run-")]
        self.assertEqual(len(run_dirs), 1)
        self.assertTrue((run_dirs[0] / "commit-intent.json").is_file())

        # Next run finishes MOV forward without deleting JPG, backfills ledger, then pulls ID-NEXT
        res2 = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(res2["recovered"][0]["action"], "recovered_forward")
        self.assertEqual({p.name for p in inbox_dir.iterdir()}, {_named("FWD_LIVE.JPG", "ID-HALF-MOVE"), _named("FWD_LIVE.MOV", "ID-HALF-MOVE"), _named("NEXT.JPG", "ID-NEXT")})
        self.assertEqual([p["localIdentifier"] for p in res2["pulled"]], ["ID-NEXT"])
        self.assertEqual(list((self.media_root / ".photos-album-staging").iterdir()), [])

    def test_p1_recovery_cleans_unused_owned_run_without_intent(self) -> None:
        unused_run = self.media_root / ".photos-album-staging" / "run-20261229-000003-cccc3333"
        unused_run.mkdir(parents=True, exist_ok=True)
        _write_run_marker(unused_run)
        (unused_run / "ids.json").write_text('{"ids":["A"]}', encoding="utf-8")
        (unused_run / "item_0000_00_video.MOV.part").write_bytes(b"partial-download")

        launcher, _ = self._make_launcher(
            {
                "status": {"ok": True, "authorization": "authorized"},
                "list": {"ok": True, "code": "ok", "authorization": "authorized", "assets": []},
            }
        )
        res = pull_mod.pull_album(media_root=self.media_root, launcher=launcher)
        self.assertTrue(res["ok"], res)
        self.assertFalse(unused_run.exists())
        self.assertEqual(res["recovered"][0]["action"], "cleaned_unused_run")

    def test_p2_atomic_link_conflict_and_interrupted_unlink_recovery(self) -> None:
        jpg = _make_jpeg_bytes((40, 50, 60))
        scenario = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {"localIdentifier": "ID-RACE", "creationDate": "2026-12-28T01:00:00Z", "modificationDate": "2026-12-28T01:00:00Z", "mediaType": "image", "isLivePhoto": False},
                ],
            },
            "exports": {
                "ID-RACE": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-28T01:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [{"type": "photo", "originalFilename": "RACE.JPG", "content_b64": _b64(jpg)}],
                }
            },
        }
        launcher, _ = self._make_launcher(scenario)

        real_link = os.link
        injected = {"done": False}

        def race_link(src, dst):
            dst_path = Path(dst)
            if not injected["done"]:
                injected["done"] = dst_path
                dst_path.write_bytes(b"external-user-file-do-not-overwrite")
            return real_link(src, dst)

        with patch.object(pull_mod.os, "link", side_effect=race_link):
            res = pull_mod.pull_album(
                media_root=self.media_root,
                launcher=launcher,
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: self.fixed_now,
            )
        self.assertEqual(res["code"], "move_incomplete", res)
        inbox_dir = self.media_root / "inbox" / "手机相册_2026-12-29"
        self.assertEqual(injected["done"].read_bytes(), b"external-user-file-do-not-overwrite")
        intent = next((self.media_root / ".photos-album-staging").glob("*/commit-intent.json"))
        self.assertEqual(Path(json.loads(intent.read_text())["moves"][0]["stagedPath"]).read_bytes(), jpg)
        # Restore the expected contents to exercise recovery with both paths present.
        injected["done"].write_bytes(jpg)

        # Same-inode recovery (crash between os.link and os.unlink)
        same_run = self.media_root / ".photos-album-staging" / "run-20261229-000004-dddd4444"
        same_run.mkdir(parents=True, exist_ok=True)
        _write_run_marker(same_run)
        src_file = same_run / "item_0000_00_photo.JPG"
        src_file.write_bytes(jpg)
        dst_file = inbox_dir / "INODE.JPG"
        os.link(src_file, dst_file)
        sha = pull_mod.file_sha256(dst_file)
        (same_run / "commit-intent.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "run_dir": same_run.name,
                    "localIdentifier": "ID-INODE",
                    "modificationDate": "2026-12-28T09:00:00Z",
                    "creationDate": "2026-12-28T09:00:00Z",
                    "album": "进制作台",
                    "ledgerKey": "ID-INODE||2026-12-28T09:00:00Z",
                    "pulledAt": "2026-12-29T00:00:00+00:00",
                    "moves": [
                        {
                            "stagedPath": str(src_file),
                            "destRelPath": "inbox/手机相册_2026-12-29/INODE.JPG",
                            "sha256": sha,
                            "resourceType": "photo",
                            "originalFilename": "INODE.JPG",
                        }
                    ],
                    "skippedExisting": [],
                }
            ),
            encoding="utf-8",
        )
        res_inode = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res_inode["ok"], res_inode)
        self.assertFalse(same_run.exists())
        self.assertTrue(dst_file.is_file())
        self.assertEqual(dst_file.read_bytes(), jpg)

        # Partial collision (2nd file of a Live Photo collides after 1st already landed) -> move_incomplete, no rollback
        mov = b"live-mov-partial-collision"
        s_half = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {"localIdentifier": "ID-HALF-COL", "creationDate": "2026-12-28T10:00:00Z", "modificationDate": "2026-12-28T10:00:00Z", "mediaType": "image", "isLivePhoto": True},
                ],
            },
            "exports": {
                "ID-HALF-COL": {
                    "creationDate": "2026-12-28T10:00:00Z",
                    "modificationDate": "2026-12-28T10:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": True,
                    "resources": [
                        {"type": "photo", "originalFilename": "HALF_COL.JPG", "content_b64": _b64(jpg)},
                        {"type": "pairedVideo", "originalFilename": "HALF_COL.MOV", "content_b64": _b64(mov)},
                    ],
                }
            },
        }
        l_half, _ = self._make_launcher(s_half)

        def race_second_file(src, dst):
            dst_path = Path(dst)
            if dst_path.name == _named("HALF_COL.MOV", "ID-HALF-COL"):
                dst_path.write_bytes(b"external-mov-do-not-overwrite")
            return real_link(src, dst)

        with patch.object(pull_mod.os, "link", side_effect=race_second_file):
            res_half = pull_mod.pull_album(
                media_root=self.media_root,
                launcher=l_half,
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: self.fixed_now,
            )
        self.assertFalse(res_half["ok"])
        self.assertEqual(res_half["code"], "move_incomplete")
        self.assertEqual((inbox_dir / _named("HALF_COL.JPG", "ID-HALF-COL")).read_bytes(), jpg)
        self.assertEqual((inbox_dir / _named("HALF_COL.MOV", "ID-HALF-COL")).read_bytes(), b"external-mov-do-not-overwrite")

    def test_p3_intra_group_duplicate_fails_fast_and_strips_leading_dots(self) -> None:
        jpg1 = _make_jpeg_bytes((11, 22, 33))
        jpg2 = _make_jpeg_bytes((44, 55, 66))
        scenario = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {"localIdentifier": "ID-INTRA-DUP", "creationDate": "2026-12-28T01:00:00Z", "modificationDate": "2026-12-28T01:00:00Z", "mediaType": "image", "isLivePhoto": False},
                    {"localIdentifier": "ID-DOT-NAME", "creationDate": "2026-12-28T02:00:00Z", "modificationDate": "2026-12-28T02:00:00Z", "mediaType": "image", "isLivePhoto": False},
                    {"localIdentifier": "ID-ONLY-DOTS", "creationDate": "2026-12-28T03:00:00Z", "modificationDate": "2026-12-28T03:00:00Z", "mediaType": "image", "isLivePhoto": False},
                ],
            },
            "exports": {
                "ID-INTRA-DUP": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-28T01:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [
                        {"type": "photo", "originalFilename": "A.JPG", "content_b64": _b64(jpg1)},
                        {"type": "photo", "originalFilename": "B.jpg", "content_b64": _b64(jpg2)},
                    ],
                },
                "ID-DOT-NAME": {
                    "creationDate": "2026-12-28T02:00:00Z",
                    "modificationDate": "2026-12-28T02:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [
                        {"type": "photo", "originalFilename": ".IMG_DOT.JPG", "content_b64": _b64(jpg1)},
                    ],
                },
                "ID-ONLY-DOTS": {
                    "creationDate": "2026-12-28T03:00:00Z",
                    "modificationDate": "2026-12-28T03:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [
                        {"type": "photo", "originalFilename": "...", "content_b64": _b64(jpg1)},
                    ],
                },
            },
        }
        launcher, _ = self._make_launcher(scenario)
        res = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(res["ok"])
        failed_by_id = {f["localIdentifier"]: f["code"] for f in res["failed"]}
        self.assertEqual(failed_by_id["ID-INTRA-DUP"], "invalid_filename")
        self.assertEqual(failed_by_id["ID-ONLY-DOTS"], "invalid_filename")
        self.assertEqual([p["localIdentifier"] for p in res["pulled"]], ["ID-DOT-NAME"])

        inbox_dir = self.media_root / "inbox" / "手机相册_2026-12-29"
        self.assertEqual({p.name for p in inbox_dir.iterdir()}, {_named("IMG_DOT.JPG", "ID-DOT-NAME")})
        with patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(self.media_root)}):
            manifest = scanner.scan_folder(inbox_dir)
        self.assertEqual([row["filename"] for row in manifest["items"]], [_named("IMG_DOT.JPG", "ID-DOT-NAME")])

    def test_p4_active_app_lock_blocks_recovery_and_export_timeout(self) -> None:
        jpg = _make_jpeg_bytes((1, 1, 1))
        running_dir = self.media_root / ".photos-album-staging" / "run-20261229-000005-eeee5555"
        running_dir.mkdir(parents=True, exist_ok=True)
        _write_run_marker(running_dir)
        lock_file = running_dir / ".app.lock"
        fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            launcher, calls = self._make_launcher(
                {
                    "status": {"ok": True, "authorization": "authorized"},
                    "list": {"ok": True, "code": "ok", "authorization": "authorized", "assets": []},
                }
            )
            res = pull_mod.pull_album(media_root=self.media_root, launcher=launcher)
            self.assertFalse(res["ok"])
            self.assertEqual(res["code"], "busy")
            self.assertTrue(running_dir.is_dir())
            self.assertEqual(calls, [])
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        # Once unlocked, export runs with timeout=None
        scenario = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {"localIdentifier": "ID-NOTO", "creationDate": "2026-12-28T01:00:00Z", "modificationDate": "2026-12-28T01:00:00Z", "mediaType": "image", "isLivePhoto": False},
                ],
            },
            "exports": {
                "ID-NOTO": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-28T01:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [{"type": "photo", "originalFilename": "T.JPG", "content_b64": _b64(jpg)}],
                }
            },
        }
        launcher2, calls2 = self._make_launcher(scenario)
        res2 = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=launcher2,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(res2["ok"], res2)
        self.assertFalse(running_dir.exists())
        export_calls = [c for c in calls2 if "--mode" in c["args"] and "export" in c["args"]]
        self.assertEqual(len(export_calls), 1)
        self.assertEqual(export_calls[0]["timeout"], 180)

    def test_p5_group_level_dedup_keeps_edited_live_pair_together(self) -> None:
        orig_jpg = _make_jpeg_bytes((10, 20, 30))
        orig_mov = b"orig-live-mov"
        edit_jpg_v1 = _make_jpeg_bytes((40, 50, 60))
        edit_jpg_v2 = _make_jpeg_bytes((70, 80, 90))
        edit_mov_same = b"edited-live-mov-unchanged"

        s1 = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {"localIdentifier": "ID-G5", "creationDate": "2026-12-28T01:00:00Z", "modificationDate": "2026-12-28T02:00:00Z", "mediaType": "image", "isLivePhoto": True},
                ],
            },
            "exports": {
                "ID-G5": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-28T02:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": True,
                    "resources": [
                        {"type": "photo", "originalFilename": "LIVE_G5.JPG", "content_b64": _b64(orig_jpg)},
                        {"type": "pairedVideo", "originalFilename": "LIVE_G5.MOV", "content_b64": _b64(orig_mov)},
                        {"type": "fullSizePhoto", "originalFilename": "FullSizeRender.JPG", "content_b64": _b64(edit_jpg_v1)},
                        {"type": "fullSizePairedVideo", "originalFilename": "FullSizeRender.MOV", "content_b64": _b64(edit_mov_same)},
                    ],
                }
            },
        }
        l1, _ = self._make_launcher(s1)
        r1 = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=l1,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: datetime(2026, 12, 28, 10, 0, 0, tzinfo=timezone.utc),
        )
        self.assertTrue(r1["ok"], r1)

        # T2: edited photo changed, edited MOV unchanged -> entire edited group lands together in day 2 folder
        s2 = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {"localIdentifier": "ID-G5", "creationDate": "2026-12-28T01:00:00Z", "modificationDate": "2026-12-29T05:00:00Z", "mediaType": "image", "isLivePhoto": True},
                ],
            },
            "exports": {
                "ID-G5": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-29T05:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": True,
                    "resources": [
                        {"type": "photo", "originalFilename": "LIVE_G5.JPG", "content_b64": _b64(orig_jpg)},
                        {"type": "pairedVideo", "originalFilename": "LIVE_G5.MOV", "content_b64": _b64(orig_mov)},
                        {"type": "fullSizePhoto", "originalFilename": "FullSizeRender.JPG", "content_b64": _b64(edit_jpg_v2)},
                        {"type": "fullSizePairedVideo", "originalFilename": "FullSizeRender.MOV", "content_b64": _b64(edit_mov_same)},
                    ],
                }
            },
        }
        l2, _ = self._make_launcher(s2)
        r2 = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=l2,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(r2["ok"], r2)
        day2 = self.media_root / "inbox" / "手机相册_2026-12-29"
        # Original group skipped completely; edited group landed BOTH halves together!
        self.assertEqual({p.name for p in day2.iterdir()}, {_named("LIVE_G5_已修.JPG", "ID-G5"), _named("LIVE_G5_已修.MOV", "ID-G5")})
        with patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(self.media_root)}), patch.object(
            scanner, "video_info", return_value={"duration_sec": 1.2, "video_codec": "hevc"}
        ):
            manifest = scanner.scan_folder(day2)
        by_name = {row["filename"]: row for row in manifest["items"]}
        self.assertIsNotNone(by_name[_named("LIVE_G5_已修.JPG", "ID-G5")].get("live_group_id"))
        self.assertEqual(
            by_name[_named("LIVE_G5_已修.JPG", "ID-G5")]["live_group_id"],
            by_name[_named("LIVE_G5_已修.MOV", "ID-G5")]["live_group_id"],
        )

    def test_p6_strict_ledger_validation_rejects_malformed_entries(self) -> None:
        state_dir = self.media_root / ".desk-state"
        state_dir.mkdir(parents=True, exist_ok=True)
        ledger_path = state_dir / "photos-album-pull.json"
        valid_sha = "a" * 64
        valid_entry = {
            "localIdentifier": "ID-1",
            "modificationDate": "T1",
            "creationDate": "T0",
            "album": "进制作台",
            "pulledAt": "2026-12-29T00:00:00+00:00",
            "files": [
                {
                    "relativePath": "inbox/手机相册_2026-12-29/A.JPG",
                    "sha256": valid_sha,
                    "resourceType": "photo",
                    "originalFilename": "A.JPG",
                }
            ],
        }
        bad_ledgers = [
            # Wrong version
            {"version": 2, "entries": {}},
            # Missing required fields & empty files
            {"version": 1, "entries": {"ID-1||T1": {"files": []}}},
            # Key does not match entry content
            {"version": 1, "entries": {"WRONG||T1": valid_entry}},
            # Non-64-hex sha256
            {
                "version": 1,
                "entries": {
                    "ID-1||T1": {
                        **valid_entry,
                        "files": [{**valid_entry["files"][0], "sha256": "not-a-sha"}],
                    }
                },
            },
            # Relative path outside inbox/
            {
                "version": 1,
                "entries": {
                    "ID-1||T1": {
                        **valid_entry,
                        "files": [{**valid_entry["files"][0], "relativePath": "projects/escape/A.JPG"}],
                    }
                },
            },
        ]
        launcher, _ = self._make_launcher(
            {
                "status": {"ok": True, "authorization": "authorized"},
                "list": {"ok": True, "code": "ok", "authorization": "authorized", "assets": []},
            }
        )
        for idx, bad in enumerate(bad_ledgers):
            ledger_path.write_text(json.dumps(bad), encoding="utf-8")
            res = pull_mod.pull_album(media_root=self.media_root, launcher=launcher)
            self.assertFalse(res["ok"], f"case {idx} should fail")
            self.assertEqual(res["code"], "ledger_unreadable", f"case {idx} wrong code: {res}")

    def test_p7_enospc_during_python_write_maps_to_no_space_and_swift_guards(self) -> None:
        jpg = _make_jpeg_bytes((5, 15, 25))
        scenario = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {"localIdentifier": "ID-FULL", "creationDate": "2026-12-28T01:00:00Z", "modificationDate": "2026-12-28T01:00:00Z", "mediaType": "image", "isLivePhoto": False},
                ],
            },
            "exports": {
                "ID-FULL": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-28T01:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [{"type": "photo", "originalFilename": "FULL.JPG", "content_b64": _b64(jpg)}],
                }
            },
        }
        launcher, _ = self._make_launcher(scenario)
        real_write = pull_mod.write_json_atomic

        def enospc_on_ledger(path: Path, *args, **kwargs):
            if path.name == "photos-album-pull.json":
                raise OSError(errno.ENOSPC, "No space left on device")
            return real_write(path, *args, **kwargs)

        with patch.object(pull_mod, "write_json_atomic", side_effect=enospc_on_ledger):
            res = pull_mod.pull_album(
                media_root=self.media_root,
                launcher=launcher,
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: self.fixed_now,
            )
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "no_space")

        swift_src = SWIFT_SOURCE.read_text(encoding="utf-8")
        self.assertIn("TransferTerminationGate", swift_src)
        self.assertIn("uptimeNanoseconds", swift_src)
        self.assertIn("ENOSPC", swift_src)
        self.assertIn("NSFileWriteOutOfSpaceError", swift_src)
        self.assertIn(".app.lock", swift_src)
        self.assertIn("O_EXCL", swift_src)

    def test_p8_edited_half_pair_behaviors(self) -> None:
        orig_jpg = _make_jpeg_bytes((10, 10, 10))
        orig_mov = b"orig-live-mov-p8"
        edit_jpg = _make_jpeg_bytes((200, 200, 200))
        edit_mov = b"edit-live-mov-only"

        scenario = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {"localIdentifier": "ID-EDIT-STILL-ONLY", "creationDate": "2026-12-28T01:00:00Z", "modificationDate": "2026-12-28T01:00:00Z", "mediaType": "image", "isLivePhoto": True},
                    {"localIdentifier": "ID-EDIT-MOV-ONLY", "creationDate": "2026-12-28T02:00:00Z", "modificationDate": "2026-12-28T02:00:00Z", "mediaType": "image", "isLivePhoto": True},
                    {"localIdentifier": "ID-ORIG-HALF", "creationDate": "2026-12-28T03:00:00Z", "modificationDate": "2026-12-28T03:00:00Z", "mediaType": "image", "isLivePhoto": True},
                ],
            },
            "exports": {
                "ID-EDIT-STILL-ONLY": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-28T01:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": True,
                    "resources": [
                        {"type": "photo", "originalFilename": "P8A.JPG", "content_b64": _b64(orig_jpg)},
                        {"type": "pairedVideo", "originalFilename": "P8A.MOV", "content_b64": _b64(orig_mov)},
                        {"type": "fullSizePhoto", "originalFilename": "FullSizeRender.JPG", "content_b64": _b64(edit_jpg)},
                    ],
                },
                "ID-EDIT-MOV-ONLY": {
                    "creationDate": "2026-12-28T02:00:00Z",
                    "modificationDate": "2026-12-28T02:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": True,
                    "resources": [
                        {"type": "photo", "originalFilename": "P8B.JPG", "content_b64": _b64(orig_jpg)},
                        {"type": "pairedVideo", "originalFilename": "P8B.MOV", "content_b64": _b64(orig_mov)},
                        {"type": "fullSizePairedVideo", "originalFilename": "FullSizeRender.MOV", "content_b64": _b64(edit_mov)},
                    ],
                },
                "ID-ORIG-HALF": {
                    "creationDate": "2026-12-28T03:00:00Z",
                    "modificationDate": "2026-12-28T03:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": True,
                    "resources": [
                        {"type": "photo", "originalFilename": "P8C.JPG", "content_b64": _b64(orig_jpg)},
                    ],
                },
            },
        }
        launcher, _ = self._make_launcher(scenario)
        res = pull_mod.pull_album(
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "partial_failed")
        pulled_by_id = {p["localIdentifier"]: p for p in res["pulled"]}
        self.assertIn("ID-EDIT-STILL-ONLY", pulled_by_id)
        self.assertIn("ID-EDIT-MOV-ONLY", pulled_by_id)
        self.assertIn("edited_pair_incomplete", pulled_by_id["ID-EDIT-MOV-ONLY"].get("warnings", []))

        failed_by_id = {f["localIdentifier"]: f["code"] for f in res["failed"]}
        self.assertEqual(failed_by_id, {"ID-ORIG-HALF": "live_pair_incomplete"})

        inbox_dir = self.media_root / "inbox" / "手机相册_2026-12-29"
        self.assertEqual(
            {p.name for p in inbox_dir.iterdir()},
            {_named(name, "ID-EDIT-STILL-ONLY") for name in ("P8A.JPG", "P8A.MOV", "P8A_已修.JPG")}
            | {_named(name, "ID-EDIT-MOV-ONLY") for name in ("P8B.JPG", "P8B.MOV")},
        )

    def test_p9_failures_deprioritize_repeat_failures_and_clear_on_success(self) -> None:
        jpg = _make_jpeg_bytes((33, 66, 99))
        assets = [
            {"localIdentifier": "ID-FAIL-OLDEST", "creationDate": "2026-12-28T01:00:00Z", "modificationDate": "2026-12-28T01:00:00Z", "mediaType": "image", "isLivePhoto": False},
            {"localIdentifier": "ID-GOOD-NEWER", "creationDate": "2026-12-28T02:00:00Z", "modificationDate": "2026-12-28T02:00:00Z", "mediaType": "image", "isLivePhoto": False},
        ]
        # Run 1 (limit=1): picks oldest ID-FAIL-OLDEST, which fails with timeout
        s1 = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {"ok": True, "code": "ok", "authorization": "authorized", "assets": assets},
            "exports": {
                "ID-FAIL-OLDEST": {"ok": False, "code": "timeout", "message": "timed out"},
                "ID-GOOD-NEWER": {
                    "creationDate": "2026-12-28T02:00:00Z",
                    "modificationDate": "2026-12-28T02:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [{"type": "photo", "originalFilename": "GOOD.JPG", "content_b64": _b64(jpg)}],
                },
            },
        }
        l1, _ = self._make_launcher(s1)
        r1 = pull_mod.pull_album(
            media_root=self.media_root,
            limit=1,
            launcher=l1,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(r1["ok"])
        ledger_path = self.media_root / ".desk-state" / "photos-album-pull.json"
        ledger1 = json.loads(ledger_path.read_text(encoding="utf-8"))
        fail_key = "ID-FAIL-OLDEST||2026-12-28T01:00:00Z"
        self.assertIn(fail_key, ledger1["failures"])
        self.assertEqual(ledger1["failures"][fail_key]["count"], 1)
        self.assertEqual(ledger1["failures"][fail_key]["code"], "timeout")

        # Run 2 (limit=1): ID-GOOD-NEWER (0 failures) MUST be selected ahead of ID-FAIL-OLDEST (1 failure)!
        r2 = pull_mod.pull_album(
            media_root=self.media_root,
            limit=1,
            launcher=l1,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(r2["ok"], r2)
        self.assertEqual([p["localIdentifier"] for p in r2["pulled"]], ["ID-GOOD-NEWER"])

        # Run 3 (limit=1): ID-FAIL-OLDEST now succeeds -> failure key MUST be deleted from failures!
        s3 = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {"ok": True, "code": "ok", "authorization": "authorized", "assets": assets},
            "exports": {
                "ID-FAIL-OLDEST": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-28T01:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "resources": [{"type": "photo", "originalFilename": "RECOVERED.JPG", "content_b64": _b64(jpg)}],
                }
            },
        }
        l3, _ = self._make_launcher(s3)
        r3 = pull_mod.pull_album(
            media_root=self.media_root,
            limit=1,
            launcher=l3,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(r3["ok"], r3)
        ledger3 = json.loads(ledger_path.read_text(encoding="utf-8"))
        self.assertNotIn(fail_key, ledger3["failures"])

    def test_req6_exfat_rename_fallback_recovery_and_disk_disconnected(self) -> None:
        jpg = _make_jpeg_bytes((40, 80, 120))
        mov = b"exfat-live-mov-bytes"
        pre_existing = _make_jpeg_bytes((200, 10, 10))

        # On exFAT the staged pair moves directly into the inbox without touching other files.
        inbox_dir = self.media_root / "inbox" / "手机相册_2026-12-29"
        inbox_dir.mkdir(parents=True, exist_ok=True)
        (inbox_dir / "EXFAT_01.JPG").write_bytes(pre_existing)

        scenario = {
            "status": {"ok": True, "authorization": "authorized"},
            "list": {
                "ok": True,
                "code": "ok",
                "authorization": "authorized",
                "assets": [
                    {
                        "localIdentifier": "ID-EXFAT-LIVE",
                        "creationDate": "2026-12-28T01:00:00Z",
                        "modificationDate": "2026-12-28T01:00:00Z",
                        "mediaType": "image",
                        "isLivePhoto": True,
                    }
                ],
            },
            "exports": {
                "ID-EXFAT-LIVE": {
                    "creationDate": "2026-12-28T01:00:00Z",
                    "modificationDate": "2026-12-28T01:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": True,
                    "resources": [
                        {"type": "photo", "originalFilename": "EXFAT_01.JPG", "content_b64": _b64(jpg)},
                        {"type": "pairedVideo", "originalFilename": "EXFAT_01.MOV", "content_b64": _b64(mov)},
                    ],
                }
            },
        }
        launcher, _ = self._make_launcher(scenario)
        renamed = []
        def checked_rename(src, dst):
            self.assertFalse(Path(dst).exists(), "target occupied before rename")
            self.assertEqual(Path(src).parent.parent.name, ".photos-album-staging")
            renamed.append(Path(dst))
            real_rename(src, dst)
        real_rename = os.rename

        def fail_enotsup(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
            raise OSError(errno.ENOTSUP, "Operation not supported")

        with patch.object(pull_mod.os, "link", side_effect=fail_enotsup), patch.object(
            pull_mod.os, "rename", side_effect=checked_rename
        ):
            res = pull_mod.pull_album(
                media_root=self.media_root,
                launcher=launcher,
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: self.fixed_now,
            )
        self.assertTrue(res["ok"], res)
        self.assertEqual(set(renamed), set(inbox_dir.iterdir()) - {inbox_dir / "EXFAT_01.JPG"})
        # The untagged original remains untouched.
        self.assertEqual((inbox_dir / "EXFAT_01.JPG").read_bytes(), pre_existing)
        self.assertEqual((inbox_dir / _named("EXFAT_01.JPG", "ID-EXFAT-LIVE")).read_bytes(), jpg)
        self.assertEqual((inbox_dir / _named("EXFAT_01.MOV", "ID-EXFAT-LIVE")).read_bytes(), mov)

        # 2. Forward recovery on exFAT (EPERM on os.link) after partial landing completes cleanly!
        crashed_run = self.media_root / ".photos-album-staging" / "run-20261229-090001-exfat01"
        crashed_run.mkdir(parents=True, exist_ok=True)
        _write_run_marker(crashed_run)
        rec_jpg = _make_jpeg_bytes((11, 99, 55))
        rec_mov = b"exfat-recover-mov"
        (inbox_dir / "REC_EXFAT.JPG").write_bytes(rec_jpg)
        staged_mov = crashed_run / "item_0000_01_pairedVideo.MOV"
        staged_mov.write_bytes(rec_mov)
        (crashed_run / "commit-intent.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "run_dir": crashed_run.name,
                    "localIdentifier": "ID-EXFAT-REC",
                    "modificationDate": "2026-12-28T02:00:00Z",
                    "creationDate": "2026-12-28T02:00:00Z",
                    "album": "进制作台",
                    "ledgerKey": "ID-EXFAT-REC||2026-12-28T02:00:00Z",
                    "pulledAt": "2026-12-29T09:00:01Z",
                    "moves": [
                        {
                            "stagedPath": str(crashed_run / "item_0000_00_photo.JPG"),
                            "destRelPath": "inbox/手机相册_2026-12-29/REC_EXFAT.JPG",
                            "sha256": pull_mod.file_sha256(inbox_dir / "REC_EXFAT.JPG"),
                            "resourceType": "photo",
                            "originalFilename": "REC_EXFAT.JPG",
                        },
                        {
                            "stagedPath": str(staged_mov),
                            "destRelPath": "inbox/手机相册_2026-12-29/REC_EXFAT.MOV",
                            "sha256": pull_mod.file_sha256(staged_mov),
                            "resourceType": "pairedVideo",
                            "originalFilename": "REC_EXFAT.MOV",
                        },
                    ],
                    "skippedExisting": [],
                }
            ),
            encoding="utf-8",
        )
        l_empty, _ = self._make_launcher(
            {
                "status": {"ok": True, "authorization": "authorized"},
                "list": {"ok": True, "code": "ok", "authorization": "authorized", "assets": []},
            }
        )

        def fail_eperm(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
            raise OSError(errno.EPERM, "Operation not permitted")

        with patch.object(pull_mod.os, "link", side_effect=fail_eperm):
            r_rec = pull_mod.pull_album(media_root=self.media_root, launcher=l_empty)
        self.assertTrue(r_rec["ok"], r_rec)
        self.assertEqual((inbox_dir / "REC_EXFAT.MOV").read_bytes(), rec_mov)
        self.assertFalse(crashed_run.exists())

        # 3. Disconnected external disk: missing media_root (ENOENT) -> disk_disconnected, NEVER creates dir!
        missing_root = self.tmp_dir / "unmounted-exfat-volume"
        self.assertFalse(missing_root.exists())
        r_gone = pull_mod.pull_album(media_root=missing_root, launcher=l_empty)
        self.assertFalse(r_gone["ok"])
        self.assertEqual(r_gone["code"], "disk_disconnected")
        self.assertFalse(missing_root.exists())

        # 4. Mid-operation ENXIO / EIO -> disk_disconnected!
        for disc_err in (errno.ENXIO, errno.EIO):
            def fail_disconnect(src: str | os.PathLike[str], dst: str | os.PathLike[str], _e: int = disc_err) -> None:
                raise OSError(_e, "Device not configured / I/O error")

            s_disc = {
                "status": {"ok": True, "authorization": "authorized"},
                "list": {
                    "ok": True,
                    "code": "ok",
                    "authorization": "authorized",
                    "assets": [
                        {
                            "localIdentifier": f"ID-DISC-{disc_err}",
                            "creationDate": "2026-12-28T05:00:00Z",
                            "modificationDate": "2026-12-28T05:00:00Z",
                            "mediaType": "image",
                            "isLivePhoto": False,
                        }
                    ],
                },
                "exports": {
                    f"ID-DISC-{disc_err}": {
                        "creationDate": "2026-12-28T05:00:00Z",
                        "modificationDate": "2026-12-28T05:00:00Z",
                        "mediaType": "image",
                        "isLivePhoto": False,
                        "resources": [
                            {"type": "photo", "originalFilename": f"DISC_{disc_err}.JPG", "content_b64": _b64(jpg)},
                        ],
                    }
                },
            }
            l_disc, _ = self._make_launcher(s_disc)
            with patch.object(pull_mod.os, "link", side_effect=fail_disconnect):
                r_disc = pull_mod.pull_album(
                    media_root=self.media_root,
                    launcher=l_disc,
                    free_bytes_fn=lambda _: 50 * 1024**3,
                    now_fn=lambda: self.fixed_now,
                )
            self.assertFalse(r_disc["ok"])
            self.assertEqual(r_disc["code"], "disk_disconnected")

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("swift"), "requires Linux Swift")
    def test_swift_staging_timeout_and_album_guard(self):
        # Run production transfer, flock and commit logic against a synchronous PhotoKit stand-in.
        source = SWIFT_SOURCE.read_text()
        def section(start, end):
            return source[source.index(start):source.index(end, source.index(start))]

        swift = r"""
import Foundation
import Glibc
typealias PHAssetResourceDataRequestID = Int32
typealias PHImageRequestID = Int32
let PHInvalidAssetResourceDataRequestID: Int32 = -1
let PHInvalidImageRequestID: Int32 = -1
struct PHAssetResource {}
final class PHAssetResourceRequestOptions { var isNetworkAccessAllowed = false }
struct PHAssetResourceManager {
    static func `default`() -> Self { Self() }
    func cancelDataRequest(_ id: Int32) {}
    func requestData(for: PHAssetResource, options: PHAssetResourceRequestOptions,
                     dataReceivedHandler: (Data) -> Void, completionHandler: (Error?) -> Void) -> Int32 {
        dataReceivedHandler(Data([42]))
        completionHandler(nil)
        return 1
    }
}
func resourceFileSize(_ resource: PHAssetResource) -> Int64? { 1 }
func availableCapacityBytes(at url: URL) -> Int64? { 1024 }
func autoreleasepool(_ body: () -> Void) { body() }
var stall = ""
var events = [String]()
func syncFile(_ fd: Int32) -> Int32 {
    events.append("sync")
    return Glibc.fsync(fd)
}
func closeFile(_ file: FileHandle) throws {
    if stall == "close" { usleep(500000) }
    try file.close()
    events.append("close")
}
func renameFile(_ src: String, _ dst: String) -> Int32 {
    if stall == "rename" { usleep(500000) }
    events.append("rename")
    return Glibc.rename(src, dst)
}
""" + section("@_silgen_name", "private func authorizationString") + section(
            "private struct ExportedResourceResult", "private struct PreviewItemResult")
        swift = swift.replace("Darwin.fsync(", "syncFile(").replace("Darwin.rename(", "renameFile(")
        swift = swift.replace("try handle.close()", "try closeFile(handle)").replace("Darwin.", "Glibc.")
        swift = swift.replace("= 180.0", "= 0.1").replace(".now() + 1.0, repeating: 1.0", ".now() + 0.02, repeating: 0.02")
        # Keep acquisition and deadline checks, substitute the library lookup and actual write.
        for mode in ("Export", "Preview"):
            body = section("private func handle" + mode + "(", "    defer { releaseDirLock(lockFD) }")
            swift += f'private func check{mode}(_ opts: CLIOptions) -> [String: Any] {{ let authStr = "authorized"\n'
            swift += body[body.index("    let destURL = "):].replace("Darwin.", "Glibc.")
            swift += '    releaseDirLock(lockFD)\n    return ["ok": true]\n}\n'
        swift += section("private func handleAlbumAdd(", "    let specs: [AlbumAddItemSpec]")
        swift += "    let assetsToAdd = [1]\n"
        swift += section("    var albumCreated = false", "            try PHPhotoLibrary.shared().performChangesAndWait")
        swift += r"""
            return ["code": "wrote"]
        }
    }
    return ["code": "empty"]
}
func probe() {
    let dir = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
    var opts = CLIOptions()
    opts.destPath = "missing/export"
    print(checkExport(opts)["ok"]!)
    opts.destPath = "missing/preview"
    print(checkPreview(opts)["ok"]!)
    opts.album = "建议删"
    opts.idsFilePath = "ids"
    opts.appLockPath = dir.appendingPathComponent(".cut-album.app.lock").path
    opts.deadline = 1
    print(handleAlbumAdd(opts)["code"]!)
    opts.deadline = Date().timeIntervalSince1970 + 10
    print(handleAlbumAdd(opts)["code"]!)
    opts.album = "特别好"
    print(handleAlbumAdd(opts)["code"]!)
    print(writeJSONAtomic([:], to: "missing/result.json").ok)
    for step in ["normal", "close", "rename"] {
        stall = step
        let result = exportSingleResource(PHAssetResource(), destURL: dir, stagedFilename: step, floorBytes: 0)
        print(result.code)
        if step == "normal" { print(events.joined(separator: ",")) }
        else { usleep(600000) }
    }
}
probe()
"""
        result = subprocess.run(["swift", "-"], input=swift, text=True, cwd=self.tmp_dir,
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["false", "false", "helper_timeout", "previous_write_running", "wrote",
                                                     "false", "ok", "sync,close,rename", "timeout", "timeout"])
        self.assertEqual((self.tmp_dir / "normal").read_bytes(), bytes([42]))
        self.assertFalse((self.tmp_dir / "missing").exists())

    def test_existing_destination_by_digest(self):
        for unsupported in (False, True):
            for same in (False, True):
                with self.subTest(unsupported=unsupported, same=same):
                    root = self.tmp_dir / f"media-{unsupported}-{same}"
                    root.mkdir()
                    stage = root / "run"
                    stage.mkdir()
                    source = stage / "000001"
                    source.write_bytes(b"source")
                    inbox = root / "inbox" / "day"
                    inbox.mkdir(parents=True)
                    existing = b"source" if same else b"foreign"
                    real_link = os.link
                    def link(src, dst):
                        if not list(inbox.iterdir()):
                            dst.write_bytes(existing)
                            os.utime(dst, (100, 100))
                        if unsupported:
                            raise OSError(errno.ENOTSUP, "unsupported")
                        real_link(src, dst)

                    item = {"localIdentifier": "A", "resources": [
                        {"type": "photo", "stagedFilename": source.name, "originalFilename": "photo.jpg"}]}
                    with patch("os.link", side_effect=link):
                        result = pull_mod._commit_single_item(
                            item=item, album="test", run_dir=stage, media_root=root, inbox_batch_dir=inbox,
                            ledger={"entries": {}, "failures": {}}, ledger_path=root / "ledger.json", prior_hashes={})
                    self.assertEqual(result["ok"], same, result)
                    target = min(inbox.iterdir(), key=lambda p: p.stat().st_mtime)
                    self.assertEqual(target.read_bytes(), existing)
                    self.assertEqual(target.stat().st_mtime, 100)
                    if same:
                        self.assertEqual(list(inbox.iterdir()), [target])
                        self.assertTrue((root / "ledger.json").is_file())
                    else:
                        self.assertEqual(source.read_bytes(), b"source")
                        self.assertFalse((root / "ledger.json").exists())
                        self.assertTrue((stage / "commit-intent.json").is_file())

    def test_r11_failure_ledger_rechecks_volume(self):
        launcher, _ = self._make_launcher({
            "list": {"ok": True, "authorization": "authorized", "assets": [{"localIdentifier": "FAIL"}]},
            "exports": {"FAIL": {"ok": False, "code": "export_failed"}},
        })
        disconnected = False
        def unplug(app, args, result, timeout):
            nonlocal disconnected
            rc = launcher(app, args, result, timeout)
            disconnected = "export" in args
            return rc

        verify = pull_mod.verify_volume_identity
        def verify_connected(root, identity):
            if disconnected:
                raise pull_mod.DiskDisconnectedError(errno.ENXIO, "unmounted")
            verify(root, identity)

        with patch.object(pull_mod, "verify_volume_identity", verify_connected):
            result = pull_mod.pull_album(media_root=self.media_root, launcher=unplug, free_bytes_fn=lambda _: 50 * 1024**3)
        self.assertTrue(disconnected, result)
        self.assertEqual(result["code"], "disk_disconnected", result)
        self.assertFalse((self.media_root / ".desk-state" / "photos-album-pull.json").exists())

    def test_r11_volumes_mount_point_and_device_change_detection(self) -> None:
        # Simulate /Volumes/FakeExFAT without touching real /Volumes via mocked os.path.ismount & os.stat.
        fake_vol_root = Path("/Volumes/FakeExFAT/Photos")
        real_stat = os.stat

        # Case A: /Volumes/FakeExFAT is NOT a mount point (leftover dir on local disk) -> disk_disconnected!
        with patch.object(pull_mod.os.path, "ismount", return_value=False), patch.object(
            pull_mod.os, "stat", return_value=real_stat(self.media_root)
        ):
            vol_id, err = pull_mod.capture_volume_identity(fake_vol_root)
        self.assertIsNone(vol_id)
        self.assertEqual(err, "disk_disconnected")

        # Case B: Initially mounted with st_dev=100, then device changes to st_dev=200 -> disk_disconnected!
        class FakeStat:
            def __init__(self, dev: int) -> None:
                self.st_dev = dev
                self.st_mode = stat.S_IFDIR | 0o755

        with patch.object(pull_mod.os.path, "ismount", return_value=True), patch.object(
            pull_mod.os, "stat", return_value=FakeStat(100)
        ):
            vol_id, err = pull_mod.capture_volume_identity(fake_vol_root)
        self.assertIsNone(err)
        self.assertEqual(vol_id, (Path("/Volumes/FakeExFAT"), 100))

        with patch.object(pull_mod.os.path, "ismount", return_value=True), patch.object(
            pull_mod.os, "stat", return_value=FakeStat(200)
        ):
            with self.assertRaises(pull_mod.DiskDisconnectedError):
                pull_mod.verify_volume_identity(fake_vol_root, vol_id)


if __name__ == "__main__":
    unittest.main()

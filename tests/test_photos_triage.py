from __future__ import annotations

import base64
import fcntl
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from intake import photos_album_pull as pull_mod
from intake import photos_triage as triage_mod


def _make_sharp_jpeg(seed: int = 0, size: tuple[int, int] = (1080, 810)) -> bytes:
    w, h = size
    img = Image.new("RGB", (w, h), color=(20 + (seed * 37) % 180, 40 + (seed * 53) % 160, 80))
    draw = ImageDraw.Draw(img)
    # High-contrast geometric pattern guarantees high Laplacian sharpness and distinct dHash per seed.
    step = max(12, w // 15)
    for x in range(10, w - 10, step):
        color = (250, 240, 30) if ((x // step + seed) % 2 == 0) else (15, 25, 220)
        draw.rectangle([x, 15 + (seed * 7) % max(10, h // 4), x + step // 2, h - 15], fill=color)
    draw.line([(0, 10 + (seed * 11) % max(10, h - 20)), (w - 1, h - 10 - (seed * 13) % max(10, h - 20))], fill=(255, 255, 255), width=4)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _make_sharp_variant_jpeg(seed: int = 0, *, blur_radius: float = 0.0, size: tuple[int, int] = (1080, 810)) -> bytes:
    """Create visually identical (same dHash) JPEGs with controlled decreasing sharpness."""
    raw = _make_sharp_jpeg(seed, size)
    if blur_radius <= 0:
        return raw
    with Image.open(io.BytesIO(raw)) as img:
        softened = img.convert("RGB").filter(ImageFilter.GaussianBlur(radius=blur_radius))
    buf = io.BytesIO()
    softened.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _make_dark_jpeg(size: tuple[int, int] = (1080, 810)) -> bytes:
    img = Image.new("RGB", size, color=(2, 2, 2))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _make_blur_jpeg(size: tuple[int, int] = (1080, 810)) -> bytes:
    # Uniform smooth fill has near-zero Laplacian variance -> blur defect when >= 800px.
    img = Image.new("RGB", size, color=(140, 150, 160))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


FAKE_TRIAGE_HELPER = r"""#!/usr/bin/env python3
import base64
import json
import sys
from pathlib import Path

ALLOWED_WRITE_ALBUMS = {"特别好", "建议删"}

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

    state_path = Path(opts["state"])
    state = json.loads(state_path.read_text(encoding="utf-8"))
    mode = opts.get("mode")
    result_path = Path(opts["result"])

    if mode == "status":
        auth = state.get("authorization", "authorized")
        album = opts.get("album", "")
        if auth != "authorized":
            payload = {
                "ok": False,
                "mode": "status",
                "code": f"auth_{auth}",
                "authorization": auth,
                "limited": auth == "limited",
                "album": album,
                "album_found": None,
                "album_count": None,
                "asset_count": None,
            }
            result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 1
        if album in set(state.get("ambiguous_albums", [])):
            payload = {
                "ok": True,
                "mode": "status",
                "code": "ok",
                "authorization": auth,
                "limited": False,
                "album": album,
                "album_found": False,
                "album_count": 2,
                "asset_count": None,
            }
        else:
            albums_map = state.get("write_albums", {})
            found = album in albums_map
            payload = {
                "ok": True,
                "mode": "status",
                "code": "ok",
                "authorization": auth,
                "limited": False,
                "album": album,
                "album_found": found,
                "album_count": 1 if found else 0,
                "asset_count": len(albums_map.get(album, [])) if found else 0,
            }
        result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return 0

    if mode == "preview":
        if state.get("preview_override"):
            payload = dict(state["preview_override"])
            result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 0 if payload.get("ok") else 1
        auth = state.get("authorization", "authorized")
        if auth != "authorized":
            payload = {
                "ok": False,
                "mode": "preview",
                "code": f"auth_{auth}",
                "authorization": auth,
                "limited": auth == "limited",
                "message": f"auth {auth}",
            }
            result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 1

        dest = Path(opts["dest"])
        if not dest.is_dir():
            return 1
        excluded_names = set()
        if "exclude-albums-file" in opts:
            ex_obj = json.loads(Path(opts["exclude-albums-file"]).read_text(encoding="utf-8"))
            excluded_names = set(ex_obj["albums"] if isinstance(ex_obj, dict) else ex_obj)
        excluded_ids = set()
        if "exclude-ids-file" in opts:
            ex_id_path = Path(opts["exclude-ids-file"])
            try:
                ex_id_obj = json.loads(ex_id_path.read_text(encoding="utf-8"))
                raw_ids = ex_id_obj["ids"] if isinstance(ex_id_obj, dict) else ex_id_obj
                if not isinstance(raw_ids, list) or not all(isinstance(x, str) for x in raw_ids):
                    raise ValueError("bad ids schema")
                excluded_ids = {x for x in raw_ids if x}
            except Exception as exc:
                payload = {
                    "ok": False,
                    "mode": "preview",
                    "code": "invalid_exclude_ids_file",
                    "authorization": auth,
                    "message": f"failed to read exclude-ids-file: {exc}",
                }
                result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                return 1

        limit = int(opts.get("limit", "200"))
        assets = list(state.get("assets", []))
        excluded_count = 0
        already_seen_count = 0
        has_more_unseen = False
        selected = []
        for a in assets:
            if a.get("hidden") or a.get("recentlyDeleted"):
                continue
            albums = set(a.get("albums", []) or [])
            if (albums & excluded_names) and not a.get("forceIncludeExcluded"):
                excluded_count += 1
                continue
            if a["localIdentifier"] in excluded_ids:
                already_seen_count += 1
                continue
            if len(selected) >= limit:
                has_more_unseen = True
                break
            selected.append(a)

        items = []
        stopped_reason = None
        for idx, a in enumerate(selected):
            if a.get("previewStopCode"):
                stopped_reason = a["previewStopCode"]
                albums_readable = a.get("albumsReadable", True)
                items.append({
                    "localIdentifier": a["localIdentifier"],
                    "creationDate": a.get("creationDate"),
                    "modificationDate": a.get("modificationDate"),
                    "mediaType": a.get("mediaType", "image"),
                    "favorite": bool(a.get("favorite", False)),
                    "isLivePhoto": bool(a.get("isLivePhoto", False)),
                    "albumsReadable": albums_readable,
                    "albums": a.get("albums", []) if albums_readable is True else a.get("albums", None),
                    "hasLocation": bool(a.get("hasLocation", False)),
                    "latitude": a.get("latitude"),
                    "longitude": a.get("longitude"),
                    "pixelWidth": a.get("pixelWidth", 4032),
                    "pixelHeight": a.get("pixelHeight", 3024),
                    "durationSec": a.get("durationSec"),
                    "burstIdentifier": a.get("burstIdentifier"),
                    "previewFilename": None,
                    "previewWidth": None,
                    "previewHeight": None,
                    "bytesWritten": 0,
                    "ok": False,
                    "code": stopped_reason,
                    "message": stopped_reason,
                })
                break

            if not a.get("previewOk", True):
                albums_readable = a.get("albumsReadable", True)
                items.append({
                    "localIdentifier": a["localIdentifier"],
                    "creationDate": a.get("creationDate"),
                    "modificationDate": a.get("modificationDate"),
                    "mediaType": a.get("mediaType", "image"),
                    "favorite": bool(a.get("favorite", False)),
                    "isLivePhoto": bool(a.get("isLivePhoto", False)),
                    "albumsReadable": albums_readable,
                    "albums": a.get("albums", []) if albums_readable is True else a.get("albums", None),
                    "hasLocation": bool(a.get("hasLocation", False)),
                    "latitude": a.get("latitude"),
                    "longitude": a.get("longitude"),
                    "pixelWidth": a.get("pixelWidth", 4032),
                    "pixelHeight": a.get("pixelHeight", 3024),
                    "durationSec": a.get("durationSec"),
                    "burstIdentifier": a.get("burstIdentifier"),
                    "previewFilename": None,
                    "previewWidth": None,
                    "previewHeight": None,
                    "bytesWritten": 0,
                    "ok": False,
                    "code": a.get("previewErrorCode", "preview_failed"),
                    "message": a.get("previewErrorMessage", "download failed"),
                })
                continue

            fname = f"preview_{idx:04d}.jpg"
            raw_bytes = base64.b64decode(a["preview_b64"]) if a.get("preview_b64") is not None else b""
            if not a.get("skipWritingFile"):
                (dest / fname).write_bytes(raw_bytes)
            albums_readable = a.get("albumsReadable", True)
            items.append({
                "localIdentifier": a["localIdentifier"],
                "creationDate": a.get("creationDate"),
                "modificationDate": a.get("modificationDate"),
                "mediaType": a.get("mediaType", "image"),
                "favorite": bool(a.get("favorite", False)),
                "isLivePhoto": bool(a.get("isLivePhoto", False)),
                "isScreenshot": bool(a.get("isScreenshot", False)),
                "albumsReadable": albums_readable,
                "albums": a.get("albums", []) if albums_readable is True else a.get("albums", None),
                "inExcludedAlbum": bool(a.get("inExcludedAlbum", False)),
                "hasLocation": bool(a.get("hasLocation", False)),
                "latitude": a.get("latitude"),
                "longitude": a.get("longitude"),
                "pixelWidth": a.get("pixelWidth", 4032),
                "pixelHeight": a.get("pixelHeight", 3024),
                "durationSec": a.get("durationSec"),
                "burstIdentifier": a.get("burstIdentifier"),
                "previewFilename": fname,
                "previewWidth": a.get("previewWidth", 1080),
                "previewHeight": a.get("previewHeight", 810),
                "bytesWritten": len(raw_bytes),
                "ok": True,
                "code": "ok",
                "message": "ok",
            })

        ok_count = sum(1 for it in items if it.get("ok"))
        fail_count = len(items) - ok_count
        payload = {
            "ok": stopped_reason is None,
            "mode": "preview",
            "code": stopped_reason or ("partial_failed" if fail_count else "ok"),
            "authorization": auth,
            "limited": False,
            "excluded_count": excluded_count,
            "already_seen_count": already_seen_count,
            "truncated": bool(has_more_unseen or stopped_reason is not None),
            "stopped_reason": stopped_reason,
            "total_count": len(items),
            "previewed_count": ok_count,
            "failed_count": fail_count,
            "items": items,
        }
        result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return 0 if payload["ok"] else 1

    if mode == "album-add":
        album = opts.get("album", "")
        if album not in ALLOWED_WRITE_ALBUMS:
            payload = {
                "ok": False,
                "mode": "album-add",
                "code": "album_not_allowed",
                "album": album,
                "message": "album not in whitelist",
            }
            result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 1

        auth = state.get("authorization", "authorized")
        if auth != "authorized":
            payload = {
                "ok": False,
                "mode": "album-add",
                "code": f"auth_{auth}",
                "authorization": auth,
                "limited": auth == "limited",
                "album": album,
                "message": f"auth {auth}",
            }
            result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 1

        if album in set(state.get("ambiguous_albums", [])):
            payload = {
                "ok": False,
                "mode": "album-add",
                "code": "album_ambiguous",
                "authorization": auth,
                "limited": False,
                "album": album,
                "album_count": 2,
                "message": "multiple albums with same name",
            }
            result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 1

        ids_obj = json.loads(Path(opts["ids-file"]).read_text(encoding="utf-8"))
        if not (isinstance(ids_obj, dict) and isinstance(ids_obj.get("items"), list)):
            payload = {
                "ok": False,
                "mode": "album-add",
                "code": "invalid_ids_file",
                "album": album,
                "message": "ids-file must be {\"items\": [{\"localIdentifier\": ..., \"modificationDate\": ...}]}",
            }
            result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 1
        specs = ids_obj["items"]
        for sp in specs:
            if not isinstance(sp, dict) or not sp.get("localIdentifier") or "modificationDate" not in sp:
                payload = {
                    "ok": False,
                    "mode": "album-add",
                    "code": "invalid_ids_file",
                    "album": album,
                    "message": "every item must include modificationDate",
                }
                result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                return 1

        lib_by_id = {
            a["localIdentifier"]: a
            for a in state.get("assets", [])
            if not a.get("deleted") and not a.get("hidden") and not a.get("recentlyDeleted")
        }
        albums_map = state.setdefault("write_albums", {})
        album_created = album not in albums_map
        existing_set = set(albums_map.get(album, []))

        # Item 2: For 建议删, reject if existing album has ANY member outside this request list.
        if album == "建议删" and existing_set:
            req_id_set = {sp["localIdentifier"] for sp in specs}
            foreign = existing_set - req_id_set
            if foreign:
                payload = {
                    "ok": False,
                    "mode": "album-add",
                    "code": "cut_album_not_empty",
                    "authorization": auth,
                    "limited": False,
                    "album": album,
                    "existing_count": len(existing_set),
                    "foreign_count": len(foreign),
                    "message": "cut album has foreign items",
                }
                result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                return 1

        added_ids = []
        skipped_existing_ids = []
        skipped_modified_ids = []
        not_found_ids = []
        item_rows = []
        seen = set()

        for spec in specs:
            lid = spec["localIdentifier"]
            if lid in seen:
                continue
            seen.add(lid)
            asset = lib_by_id.get(lid)
            if asset is None:
                not_found_ids.append(lid)
                item_rows.append({"localIdentifier": lid, "status": "not_found", "code": "asset_not_found"})
                continue
            if spec["modificationDate"] != asset.get("modificationDate"):
                skipped_modified_ids.append(lid)
                item_rows.append({
                    "localIdentifier": lid,
                    "status": "skipped_modified",
                    "code": "asset_modified",
                    "expectedModificationDate": spec["modificationDate"],
                    "actualModificationDate": asset.get("modificationDate"),
                })
                continue
            if lid in existing_set:
                skipped_existing_ids.append(lid)
                item_rows.append({"localIdentifier": lid, "status": "skipped_existing", "code": "already_in_album"})
                continue
            added_ids.append(lid)
            existing_set.add(lid)
            item_rows.append({"localIdentifier": lid, "status": "added", "code": "ok"})

        if added_ids:
            import time
            if time.time() >= float(opts.get("deadline", "inf")):
                result_path.write_text(json.dumps({"ok": False, "code": "helper_timeout"}))
                return 1
            albums_map[album] = sorted(existing_set)
            state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        else:
            album_created = False

        # Item 6: Post-write readback verification
        if state.get("inject_readback_mismatch"):
            payload = {
                "ok": False,
                "mode": "album-add",
                "code": "readback_mismatch",
                "authorization": auth,
                "limited": False,
                "album": album,
                "message": "injected readback mismatch",
            }
            result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 1

        member_ids = sorted(albums_map.get(album, []))
        payload = {
            "ok": True,
            "mode": "album-add",
            "code": "ok",
            "authorization": auth,
            "limited": False,
            "album": album,
            "album_created": album_created,
            "readback_verified": True,
            "album_total_count": len(member_ids),
            "album_member_ids": member_ids,
            "requested_count": len(seen),
            "added_count": len(added_ids),
            "skipped_count": len(skipped_existing_ids) + len(skipped_modified_ids),
            "skipped_existing_count": len(skipped_existing_ids),
            "skipped_modified_count": len(skipped_modified_ids),
            "not_found_count": len(not_found_ids),
            "added_ids": added_ids,
            "skipped_existing_ids": skipped_existing_ids,
            "skipped_modified_ids": skipped_modified_ids,
            "not_found_ids": not_found_ids,
            "items": item_rows,
        }
        result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return 0

    return 2

if __name__ == "__main__":
    raise SystemExit(main())
"""


class PhotosTriageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test-photos-triage-")
        self.tmp_dir = Path(self._tmp.name)
        self.media_root = self.tmp_dir / "media"
        self.media_root.mkdir(parents=True, exist_ok=True)
        self.fake_helper = self.tmp_dir / "fake_triage_helper.py"
        self.fake_helper.write_text(FAKE_TRIAGE_HELPER, encoding="utf-8")
        self.fake_helper.chmod(self.fake_helper.stat().st_mode | stat.S_IXUSR)
        self.fixed_now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)
        self._state_counter = 0

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_launcher(self, state: dict) -> tuple[pull_mod.HelperLauncher, Path, list[dict]]:
        self._state_counter += 1
        state_file = self.tmp_dir / f"state-{self._state_counter}.json"
        state_file.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        calls: list[dict] = []

        def launcher(app_path: Path, helper_args: list[str], result_path: Path, timeout: int | None) -> int:
            calls.append({"args": list(helper_args), "timeout": timeout})
            proc = subprocess.run(
                [sys.executable, str(self.fake_helper), "--state", str(state_file), *helper_args],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return proc.returncode

        return launcher, state_file, calls

    def test_scan_trips_three_tiers_live_photo_excluded_and_permissions(self) -> None:
        sharp_a = _make_sharp_jpeg(1)
        sharp_b = _make_sharp_jpeg(2)
        dark_img = _make_dark_jpeg()
        blur_img = _make_blur_jpeg()

        state = {
            "authorization": "authorized",
            "assets": [
                # Trip 1 (Beijing, morning)
                {
                    "localIdentifier": "A-LIVE",
                    "creationDate": "2026-12-20T09:00:00Z",
                    "modificationDate": "2026-12-20T09:00:00Z",
                    "mediaType": "image",
                    "isLivePhoto": True,
                    "hasLocation": True,
                    "latitude": 39.9042,
                    "longitude": 116.4074,
                    "preview_b64": _b64(sharp_a),
                },
                {
                    "localIdentifier": "A-DARK",
                    "creationDate": "2026-12-20T09:05:00Z",
                    "modificationDate": "2026-12-20T09:05:00Z",
                    "mediaType": "image",
                    "isLivePhoto": False,
                    "hasLocation": True,
                    "latitude": 39.9043,
                    "longitude": 116.4075,
                    "preview_b64": _b64(dark_img),
                },
                # Excluded album item must not enter batch
                {
                    "localIdentifier": "A-EXCLUDED",
                    "creationDate": "2026-12-20T09:06:00Z",
                    "modificationDate": "2026-12-20T09:06:00Z",
                    "mediaType": "image",
                    "albums": ["进制作台"],
                    "preview_b64": _b64(sharp_b),
                },
                # Hidden & recently deleted items must not enter batch
                {
                    "localIdentifier": "A-HIDDEN",
                    "creationDate": "2026-12-20T09:07:00Z",
                    "modificationDate": "2026-12-20T09:07:00Z",
                    "hidden": True,
                    "preview_b64": _b64(sharp_b),
                },
                {
                    "localIdentifier": "A-TRASHED",
                    "creationDate": "2026-12-20T09:08:00Z",
                    "modificationDate": "2026-12-20T09:08:00Z",
                    "recentlyDeleted": True,
                    "preview_b64": _b64(sharp_b),
                },
                # Trip 2 (Shanghai -> far GPS location on same day!)
                {
                    "localIdentifier": "B-SHARP",
                    "creationDate": "2026-12-20T09:20:00Z",
                    "modificationDate": "2026-12-20T09:20:00Z",
                    "mediaType": "image",
                    "hasLocation": True,
                    "latitude": 31.2304,
                    "longitude": 121.4737,
                    "preview_b64": _b64(sharp_b),
                },
                {
                    "localIdentifier": "B-BLUR",
                    "creationDate": "2026-12-20T09:21:00Z",
                    "modificationDate": "2026-12-20T09:21:00Z",
                    "mediaType": "image",
                    "hasLocation": True,
                    "latitude": 31.2305,
                    "longitude": 121.4738,
                    "preview_b64": _b64(blur_img),
                },
                {
                    "localIdentifier": "B-SHORT-VID",
                    "creationDate": "2026-12-20T09:22:00Z",
                    "modificationDate": "2026-12-20T09:22:00Z",
                    "mediaType": "video",
                    "durationSec": 0.4,
                    "hasLocation": True,
                    "latitude": 31.2305,
                    "longitude": 121.4738,
                    "preview_b64": _b64(sharp_b),
                },
            ],
        }

        launcher, _, _ = self._make_launcher(state)
        res = triage_mod.scan_library(
            since="2026-12-20",
            until="2026-12-21",
            exclude_albums=["进制作台"],
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-local-01",
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["total_count"], 5)  # Live Photo counts as 1; excluded/hidden/trashed omitted
        self.assertEqual(res["excluded_count"], 1)
        self.assertEqual(res["trip_count"], 1)
        self.assertEqual(res["model_name"], "local")
        # Without model opinions, NEVER produce 特别好.
        self.assertEqual(res["tier_counts"]["特别好"], 0)
        self.assertEqual(res["tier_counts"]["可能有用"], 2)
        self.assertEqual(res["tier_counts"]["建议删"], 3)

        # Directory permission must be 0700.
        triage_root = self.media_root / ".desk-state" / "photos-triage"
        batch_dir = triage_root / "batch-local-01"
        self.assertEqual(stat.S_IMODE(triage_root.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(batch_dir.stat().st_mode), 0o700)

        batch = json.loads((batch_dir / "batch.json").read_text(encoding="utf-8"))
        by_id = {it["localIdentifier"]: it for it in batch["items"]}
        self.assertTrue(by_id["A-LIVE"]["isLivePhoto"])
        self.assertEqual(by_id["A-LIVE"]["suggestedTier"], "可能有用")
        self.assertEqual(by_id["A-DARK"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["A-DARK"]["reasonCode"], "dark")
        self.assertEqual(by_id["B-BLUR"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["B-BLUR"]["reasonCode"], "blur")
        self.assertEqual(by_id["B-SHORT-VID"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["B-SHORT-VID"]["reasonCode"], "short")
        self.assertEqual(by_id["A-LIVE"]["tripId"], by_id["B-SHARP"]["tripId"])

        # Model opinion input hook (no external API called) enables 特别好 within <=10% cap.
        ten_assets = [
            {
                "localIdentifier": f"M-{i:02d}",
                "creationDate": f"2026-12-20T10:{i:02d}:00Z",
                "modificationDate": f"2026-12-20T10:{i:02d}:00Z",
                "mediaType": "image",
                "preview_b64": _b64(_make_sharp_jpeg(i + 10)),
            }
            for i in range(10)
        ]
        launcher_m, _, _ = self._make_launcher({"authorization": "authorized", "assets": ten_assets})
        res_m = triage_mod.scan_library(
            since="2026-12-20",
            until="2026-12-21",
            model_opinions={"M-00": {"tier": "特别好", "reason": "光线构图俱佳", "confidence": "high"}},
            model_name="vlm-stub",
            media_root=self.media_root,
            launcher=launcher_m,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-model-01",
        )
        self.assertTrue(res_m["ok"], res_m)
        self.assertEqual(res_m["model_name"], "vlm-stub")
        self.assertEqual(res_m["tier_counts"]["特别好"], 1)

    def test_unreadable_missing_or_corrupt_preview_always_stays_maybe(self) -> None:
        state = {
            "authorization": "authorized",
            "assets": [
                {
                    "localIdentifier": "P-DOWNLOAD-FAIL",
                    "creationDate": "2026-12-21T08:00:00Z",
                    "modificationDate": "2026-12-21T08:00:00Z",
                    "previewOk": False,
                    "previewErrorCode": "preview_failed",
                },
                {
                    "localIdentifier": "P-MISSING-FILE",
                    "creationDate": "2026-12-21T08:01:00Z",
                    "modificationDate": "2026-12-21T08:01:00Z",
                    "previewOk": True,
                    "skipWritingFile": True,
                    "preview_b64": _b64(_make_sharp_jpeg(1)),
                },
                {
                    "localIdentifier": "P-CORRUPT-BYTES",
                    "creationDate": "2026-12-21T08:02:00Z",
                    "modificationDate": "2026-12-21T08:02:00Z",
                    "previewOk": True,
                    "preview_b64": _b64(b"not-a-valid-jpeg-stream"),
                },
                {
                    "localIdentifier": "P-ZERO-BYTES",
                    "creationDate": "2026-12-21T08:03:00Z",
                    "modificationDate": "2026-12-21T08:03:00Z",
                    "previewOk": True,
                    "preview_b64": _b64(b""),
                },
            ],
        }
        launcher, _, _ = self._make_launcher(state)
        res = triage_mod.scan_library(
            since="2026-12-21",
            until="2026-12-22",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-unreadable-01",
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["tier_counts"]["建议删"], 0)
        self.assertEqual(res["tier_counts"]["可能有用"], 4)

    def test_duplicate_is_advisory_and_burst_group_always_keeps_at_least_one(self) -> None:
        dup_img = _make_sharp_jpeg(5)
        blur_burst = _make_blur_jpeg()

        state = {
            "authorization": "authorized",
            "assets": [
                # Exact duplicate pair
                {
                    "localIdentifier": "DUP-1",
                    "creationDate": "2026-12-22T10:00:00Z",
                    "modificationDate": "2026-12-22T10:00:00Z",
                    "preview_b64": _b64(dup_img),
                },
                {
                    "localIdentifier": "DUP-2",
                    "creationDate": "2026-12-22T10:00:02Z",
                    "modificationDate": "2026-12-22T10:00:02Z",
                    "preview_b64": _b64(dup_img),
                },
                # All-blurry burst group -> must still keep at least 1!
                {
                    "localIdentifier": "BURST-1",
                    "creationDate": "2026-12-22T10:05:00Z",
                    "modificationDate": "2026-12-22T10:05:00Z",
                    "burstIdentifier": "BURST-UUID-1",
                    "preview_b64": _b64(blur_burst),
                },
                {
                    "localIdentifier": "BURST-2",
                    "creationDate": "2026-12-22T10:05:01Z",
                    "modificationDate": "2026-12-22T10:05:01Z",
                    "burstIdentifier": "BURST-UUID-1",
                    "preview_b64": _b64(blur_burst),
                },
            ],
        }
        launcher, _, _ = self._make_launcher(state)
        res = triage_mod.scan_library(
            since="2026-12-22",
            until="2026-12-23",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-dup-burst-01",
        )
        self.assertTrue(res["ok"], res)
        batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
        by_id = {it["localIdentifier"]: it for it in batch["items"]}

        self.assertEqual(by_id["DUP-1"]["suggestedTier"], "可能有用")
        self.assertEqual(by_id["DUP-2"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["DUP-2"]["reasonCode"], "duplicate")
        self.assertTrue(by_id["DUP-2"]["duplicateAdvisory"])
        self.assertEqual(by_id["DUP-2"]["keepAssetId"], "DUP-1")
        self.assertIn("DUP-1", by_id["DUP-2"]["detail"])

        burst_tiers = [by_id["BURST-1"]["suggestedTier"], by_id["BURST-2"]["suggestedTier"]]
        self.assertIn("可能有用", burst_tiers)

    def test_record_idempotency_append_only_report_split_apply_and_clean(self) -> None:
        state = {
            "authorization": "authorized",
            "assets": [
                {
                    "localIdentifier": "ID-1",
                    "creationDate": "2026-12-23T09:00:00Z",
                    "modificationDate": "2026-12-23T09:00:00Z",
                    "preview_b64": _b64(_make_sharp_jpeg(1)),
                },
                {
                    "localIdentifier": "ID-2",
                    "creationDate": "2026-12-23T09:01:00Z",
                    "modificationDate": "2026-12-23T09:01:00Z",
                    "preview_b64": _b64(_make_dark_jpeg()),
                },
                {
                    "localIdentifier": "ID-3",
                    "creationDate": "2026-12-23T09:02:00Z",
                    "modificationDate": "2026-12-23T09:02:00Z",
                    "preview_b64": _b64(_make_blur_jpeg()),
                },
                {
                    "localIdentifier": "ID-4",
                    "creationDate": "2026-12-23T09:03:00Z",
                    "modificationDate": "2026-12-23T09:03:00Z",
                    "preview_b64": _b64(_make_sharp_jpeg(4)),
                },
                {
                    "localIdentifier": "ID-5",
                    "creationDate": "2026-12-23T09:04:00Z",
                    "modificationDate": "2026-12-23T09:04:00Z",
                    "preview_b64": _b64(_make_dark_jpeg()),
                },
            ],
        }
        launcher, state_file, calls = self._make_launcher(state)
        scan_res = triage_mod.scan_library(
            since="2026-12-23",
            until="2026-12-24",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-flow-01",
        )
        self.assertTrue(scan_res["ok"], scan_res)

        # Apply without --confirm -> refused, helper not called again.
        calls_before = len(calls)
        r_noconf = triage_mod.apply_batch("batch-flow-01", confirm=False, media_root=self.media_root, launcher=launcher)
        self.assertFalse(r_noconf["ok"])
        self.assertEqual(r_noconf["code"], "confirm_required")
        self.assertEqual(len(calls), calls_before)

        # Partial decisions (only 3 of 5) -> apply --confirm refused with incomplete_decisions.
        partial_decisions = {
            "batchId": "batch-flow-01",
            "submissionId": "f1000000000000000000000000000001",
            "decisions": [
                {"localIdentifier": "ID-1", "modificationDate": "2026-12-23T09:00:00Z", "humanTier": "特别好", "overrideReason": "构图极佳", "reviewMode": "viewed"},
                {"localIdentifier": "ID-2", "modificationDate": "2026-12-23T09:01:00Z", "humanTier": "可能有用", "overrideReason": "暗但能拉回", "reviewMode": "viewed"},
                {"localIdentifier": "ID-3", "modificationDate": "2026-12-23T09:02:00Z", "humanTier": "建议删", "overrideReason": "", "reviewMode": "batch"},
            ],
        }
        rec1 = triage_mod.record_decisions("batch-flow-01", partial_decisions, media_root=self.media_root, now_fn=lambda: self.fixed_now)
        self.assertTrue(rec1["ok"], rec1)
        self.assertEqual(rec1["recorded_count"], 3)
        self.assertEqual(rec1["skipped_duplicate_count"], 0)

        # Submitting the exact same submission again is idempotent (0 appended, file unchanged).
        decisions_path = Path(rec1["decisions_file"])
        bytes_before = decisions_path.read_bytes()
        rec1_dup = triage_mod.record_decisions("batch-flow-01", partial_decisions, media_root=self.media_root, now_fn=lambda: self.fixed_now)
        self.assertTrue(rec1_dup["ok"])
        self.assertEqual(rec1_dup["recorded_count"], 0)
        self.assertEqual(rec1_dup["skipped_duplicate_count"], 3)
        self.assertEqual(decisions_path.read_bytes(), bytes_before)

        r_incomp = triage_mod.apply_batch("batch-flow-01", confirm=True, media_root=self.media_root, launcher=launcher)
        self.assertFalse(r_incomp["ok"])
        self.assertEqual(r_incomp["code"], "incomplete_decisions")
        self.assertEqual(r_incomp["missing_ids"], ["ID-4", "ID-5"])
        self.assertEqual(len(calls), calls_before)

        # Finish remaining decisions with a new submissionId.
        rest_decisions = {
            "batchId": "batch-flow-01",
            "submissionId": "f1000000000000000000000000000002",
            "decisions": [
                {"localIdentifier": "ID-4", "modificationDate": "2026-12-23T09:03:00Z", "humanTier": "可能有用", "overrideReason": "", "reviewMode": "batch"},
                {"localIdentifier": "ID-5", "modificationDate": "2026-12-23T09:04:00Z", "humanTier": "建议删", "overrideReason": "", "reviewMode": "batch"},
            ],
        }
        rec2 = triage_mod.record_decisions("batch-flow-01", rest_decisions, media_root=self.media_root, now_fn=lambda: self.fixed_now)
        self.assertTrue(rec2["ok"])
        self.assertEqual(rec2["recorded_count"], 2)
        self.assertEqual(rec2["total_records"], 5)

        files = sorted(decisions_path.parent.glob("*.json"))
        self.assertEqual([p.name for p in files], [f"00000{i}-{sub['submissionId']}.json"
                                                   for i, sub in enumerate((partial_decisions, rest_decisions), 1)])
        logged_lines = [row for path in files for row in json.loads(path.read_text())["decisions"]]
        self.assertEqual(len(logged_lines), 5)
        for rec in logged_lines:
            for key in (
                "localIdentifier",
                "modificationDate",
                "modelName",
                "suggestedTier",
                "suggestedReason",
                "humanTier",
                "overrideReason",
                "reviewMode",
                "decidedAt",
            ):
                self.assertIn(key, rec)
            self.assertEqual(rec["modelName"], "local")

        # Report separates viewed vs batch!
        rep = triage_mod.report_batch("batch-flow-01", media_root=self.media_root)
        self.assertTrue(rep["ok"], rep)
        self.assertTrue(rep["complete"])
        # viewed: ID-1 (可能有用->特别好: override), ID-2 (建议删->可能有用: override + rescued)
        self.assertEqual(rep["viewed"]["decided_count"], 2)
        self.assertEqual(rep["viewed"]["agreed_count"], 0)
        self.assertEqual(rep["viewed"]["overridden_count"], 2)
        self.assertEqual(rep["viewed"]["rescued_from_delete_count"], 1)
        # batch: ID-3 (建议删->建议删: agree), ID-4 (可能有用->可能有用: agree), ID-5 (建议删->建议删: agree)
        self.assertEqual(rep["batch"]["decided_count"], 3)
        self.assertEqual(rep["batch"]["agreed_count"], 3)
        self.assertEqual(rep["batch"]["overridden_count"], 0)
        self.assertEqual(rep["batch"]["rescued_from_delete_count"], 0)
        # overall
        self.assertEqual(rep["overall"]["agreed_count"], 3)
        self.assertIn("不知道实发档", rep["message"])
        self.assertEqual(rep["overall"]["unknown_shown_count"], rep["overall"]["decided_count"])
        self.assertEqual(rep["overall"]["overridden_count"], 2)
        self.assertEqual(rep["overall"]["rescued_from_delete_count"], 1)

        # Simulate library mutations before apply:
        # - ID-3 was edited after scan (modificationDate changed) -> must be skipped!
        # - ID-5 was deleted after scan -> must be reported not_found!
        live_state = json.loads(state_file.read_text(encoding="utf-8"))
        for a in live_state["assets"]:
            if a["localIdentifier"] == "ID-3":
                a["modificationDate"] = "2026-12-29T11:59:59Z"
            if a["localIdentifier"] == "ID-5":
                a["deleted"] = True
        state_file.write_text(json.dumps(live_state, ensure_ascii=False), encoding="utf-8")

        app1 = triage_mod.apply_batch("batch-flow-01", confirm=True, media_root=self.media_root, launcher=launcher, now_fn=lambda: self.fixed_now)
        self.assertTrue(app1["ok"], app1)
        self.assertEqual(app1["added_ids"], ["ID-1"])
        self.assertEqual(app1["skipped_modified_ids"], ["ID-3"])
        self.assertEqual(app1["not_found_ids"], ["ID-5"])
        self.assertEqual(app1["kept_count"], 2)  # ID-2 and ID-4 stayed 可能有用

        # Repeat apply --confirm is idempotent: ID-1 already in album -> added_count == 0, skipped_existing == 1!
        app2 = triage_mod.apply_batch("batch-flow-01", confirm=True, media_root=self.media_root, launcher=launcher, now_fn=lambda: self.fixed_now)
        self.assertTrue(app2["ok"], app2)
        self.assertEqual(app2["added_count"], 0)
        self.assertEqual(app2["skipped_existing_ids"], ["ID-1"])
        self.assertEqual(app2["skipped_modified_ids"], ["ID-3"])
        self.assertEqual(app2["not_found_ids"], ["ID-5"])

        # Clean removes only previews, preserving batch.json, decisions/, apply-result.json.
        batch_dir = self.media_root / ".desk-state" / "photos-triage" / "batch-flow-01"
        self.assertTrue(list(batch_dir.glob("preview_*.jpg")))
        cleaned = triage_mod.clean_batch("batch-flow-01", media_root=self.media_root, now_fn=lambda: self.fixed_now)
        self.assertTrue(cleaned["ok"], cleaned)
        self.assertEqual(cleaned["removed_count"], 5)
        self.assertEqual(list(batch_dir.glob("preview_*.jpg")), [])
        self.assertTrue((batch_dir / "batch.json").is_file())
        self.assertEqual(sorted((batch_dir / "decisions").iterdir()), files)
        self.assertTrue((batch_dir / "apply-result.json").is_file())
        self.assertEqual(triage_mod.report_batch("batch-flow-01", media_root=self.media_root)["total_decision_records"], 5)

    def test_album_whitelist_ambiguous_empty_unauth_errors_and_linux_guard(self) -> None:
        launcher_ok, _, calls = self._make_launcher({"authorization": "authorized", "assets": []})

        # Non-whitelisted album name rejected before even calling helper.
        r_bad_album = triage_mod.add_assets_to_album(
            "进制作台",
            [{"localIdentifier": "ID-1", "modificationDate": None}],
            launcher=launcher_ok,
        )
        self.assertFalse(r_bad_album["ok"])
        self.assertEqual(r_bad_album["code"], "album_not_allowed")
        self.assertEqual(calls, [])

        # Fake helper also enforces whitelist independently.
        with tempfile.TemporaryDirectory() as td:
            ids_f = Path(td) / "ids.json"
            res_f = Path(td) / "res.json"
            ids_f.write_text(json.dumps({"ids": ["ID-1"]}), encoding="utf-8")
            rc = launcher_ok(
                Path("/fake"),
                ["--mode", "album-add", "--album", "随便相册", "--ids-file", str(ids_f), "--result", str(res_f)],
                res_f,
                30,
            )
            self.assertNotEqual(rc, 0)
            self.assertEqual(json.loads(res_f.read_text(encoding="utf-8"))["code"], "album_not_allowed")

        # Ambiguous album error
        l_ambig, _, _ = self._make_launcher({
            "authorization": "authorized",
            "ambiguous_albums": ["特别好"],
            "assets": [{"localIdentifier": "ID-1", "modificationDate": None}],
        })
        r_ambig = triage_mod.add_assets_to_album("特别好", [{"localIdentifier": "ID-1", "modificationDate": None}], launcher=l_ambig)
        self.assertFalse(r_ambig["ok"])
        self.assertEqual(r_ambig["code"], "album_ambiguous")

        # Empty scan (TEST-04: empty case)
        r_empty = triage_mod.scan_library(
            since="2026-12-25",
            until="2026-12-26",
            media_root=self.media_root,
            launcher=launcher_ok,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-empty-01",
        )
        self.assertTrue(r_empty["ok"])
        self.assertEqual(r_empty["code"], "no_matching_assets")
        self.assertEqual(r_empty["total_count"], 0)

        # Unauthorized & limited states (BE-11 / TEST-04: never mistaken for empty)
        for auth in ("not_determined", "denied", "restricted", "limited"):
            l_unauth, _, _ = self._make_launcher({"authorization": auth, "assets": []})
            r_u = triage_mod.scan_library(
                since="2026-12-25",
                until="2026-12-26",
                media_root=self.media_root,
                launcher=l_unauth,
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: self.fixed_now,
                batch_id=f"batch-auth-{auth}",
            )
            self.assertFalse(r_u["ok"])
            self.assertEqual(r_u["code"], f"auth_{auth}")
            self.assertNotEqual(r_u["code"], "no_matching_assets")

        # Disk space unreadable / low space (BE-11 / TEST-04)
        r_unread = triage_mod.scan_library(
            since="2026-12-25",
            until="2026-12-26",
            media_root=self.media_root,
            launcher=launcher_ok,
            free_bytes_fn=lambda _: None,
            batch_id="batch-space-unread",
        )
        self.assertFalse(r_unread["ok"])
        self.assertEqual(r_unread["code"], "space_unreadable")

        r_low = triage_mod.scan_library(
            since="2026-12-25",
            until="2026-12-26",
            media_root=self.media_root,
            launcher=launcher_ok,
            floor_bytes=8 * 1024**3,
            free_bytes_fn=lambda _: 1 * 1024**3,
            batch_id="batch-space-low",
        )
        self.assertFalse(r_low["ok"])
        self.assertEqual(r_low["code"], "no_space")

        # Corrupted submission refuses to overwrite or proceed (BE-11)
        bdir = self.media_root / ".desk-state" / "photos-triage" / "batch-empty-01"
        (bdir / "decisions").mkdir()
        (bdir / "decisions" / ("000001-" + "a"*32 + ".json")).write_text("{corrupt\n", encoding="utf-8")
        r_corrupt = triage_mod.record_decisions(
            "batch-empty-01",
            {"batchId": "batch-empty-01", "submissionId": "e0000000000000000000000000000001", "decisions": []},
            media_root=self.media_root,
        )
        self.assertFalse(r_corrupt["ok"])
        self.assertEqual(r_corrupt["code"], "decisions_unreadable")

        # Busy lock detection
        lock_path = self.media_root / ".desk-state" / "photos-triage" / ".scan.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            r_busy = triage_mod.scan_library(
                since="2026-12-25",
                until="2026-12-26",
                media_root=self.media_root,
                launcher=launcher_ok,
                free_bytes_fn=lambda _: 50 * 1024**3,
                batch_id="batch-busy-01",
            )
            self.assertFalse(r_busy["ok"])
            self.assertEqual(r_busy["code"], "busy")
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        # OPS-07: on Linux without fake launcher, refuses cleanly without calling swiftc/open.
        with patch.object(pull_mod.sys, "platform", "linux"):
            r_linux = triage_mod.scan_library(
                since="2026-12-25",
                until="2026-12-26",
                media_root=self.media_root,
                free_bytes_fn=lambda _: 50 * 1024**3,
                batch_id="batch-linux-01",
            )
            self.assertFalse(r_linux["ok"])
            self.assertEqual(r_linux["code"], "unsupported_platform")

    def test_req1_live_photo_downgrades_blur_accidental_model_eye_and_prefers_live_in_dup(self) -> None:
        blur_1080 = _make_blur_jpeg((1080, 810))
        dark_1080 = _make_dark_jpeg((1080, 810))
        sharp_dup = _make_sharp_jpeg(77, (1080, 810))
        sharp_live = _make_sharp_jpeg(78, (1080, 810))
        sharp_live2 = _make_sharp_jpeg(79, (1080, 810))

        state = {
            "authorization": "authorized",
            "assets": [
                {
                    "localIdentifier": "LIVE-BLUR",
                    "creationDate": "2026-12-26T09:00:00Z",
                    "modificationDate": "2026-12-26T09:00:00Z",
                    "isLivePhoto": True,
                    "preview_b64": _b64(blur_1080),
                },
                {
                    "localIdentifier": "LIVE-EYE",
                    "creationDate": "2026-12-26T09:01:00Z",
                    "modificationDate": "2026-12-26T09:01:00Z",
                    "isLivePhoto": True,
                    "preview_b64": _b64(sharp_live),
                },
                {
                    "localIdentifier": "LIVE-ACCIDENTAL",
                    "creationDate": "2026-12-26T09:02:00Z",
                    "modificationDate": "2026-12-26T09:02:00Z",
                    "isLivePhoto": True,
                    "preview_b64": _b64(sharp_live2),
                },
                {
                    "localIdentifier": "LIVE-DARK",
                    "creationDate": "2026-12-26T09:03:00Z",
                    "modificationDate": "2026-12-26T09:03:00Z",
                    "isLivePhoto": True,
                    "preview_b64": _b64(dark_1080),
                },
                # Exact duplicate group: STILL comes earlier, LIVE comes second -> must prefer keeping LIVE!
                {
                    "localIdentifier": "DUP-STILL-FIRST",
                    "creationDate": "2026-12-26T09:04:00Z",
                    "modificationDate": "2026-12-26T09:04:00Z",
                    "isLivePhoto": False,
                    "preview_b64": _b64(sharp_dup),
                },
                {
                    "localIdentifier": "DUP-LIVE-SECOND",
                    "creationDate": "2026-12-26T09:04:02Z",
                    "modificationDate": "2026-12-26T09:04:02Z",
                    "isLivePhoto": True,
                    "preview_b64": _b64(sharp_dup),
                },
            ],
        }
        launcher, _, _ = self._make_launcher(state)
        res = triage_mod.scan_library(
            since="2026-12-26",
            until="2026-12-27",
            model_opinions={
                "LIVE-EYE": {"tier": "建议删", "reason": "人物闭眼、微糊", "confidence": "high"},
                "LIVE-ACCIDENTAL": {"tier": "建议删", "reason": "误触拍到地面", "confidence": "high"},
            },
            model_name="vlm-stub",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-req1",
        )
        self.assertTrue(res["ok"], res)
        batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
        by_id = {it["localIdentifier"]: it for it in batch["items"]}

        for lid in ("LIVE-BLUR", "LIVE-EYE", "LIVE-ACCIDENTAL"):
            self.assertEqual(by_id[lid]["suggestedTier"], "可能有用", lid)
            self.assertEqual(by_id[lid]["detail"], "封面不清楚，动态可能有用", lid)

        self.assertEqual(by_id["LIVE-DARK"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["LIVE-DARK"]["reasonCode"], "dark")

        # Duplicate group keeps LIVE-SECOND and suggests deleting STILL-FIRST!
        self.assertEqual(by_id["DUP-LIVE-SECOND"]["suggestedTier"], "可能有用")
        self.assertEqual(by_id["DUP-STILL-FIRST"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["DUP-STILL-FIRST"]["reasonCode"], "duplicate")
        self.assertEqual(by_id["DUP-STILL-FIRST"]["keepAssetId"], "DUP-LIVE-SECOND")

    def test_req2_screenshot_separate_group_default_maybe_and_model_disallowed(self) -> None:
        swift_src = (ROOT / "scripts" / "intake" / "photos_album" / "PhotosAlbumExport.swift").read_text(encoding="utf-8")
        self.assertIn("isScreenshot", swift_src)
        self.assertIn(".photoScreenshot", swift_src)

        state = {
            "authorization": "authorized",
            "assets": [
                {
                    "localIdentifier": "NORMAL-1",
                    "creationDate": "2026-12-26T10:00:00Z",
                    "modificationDate": "2026-12-26T10:00:00Z",
                    "isScreenshot": False,
                    "preview_b64": _b64(_make_sharp_jpeg(10, (1080, 810))),
                },
                {
                    "localIdentifier": "SHOT-DARK-UI",
                    "creationDate": "2026-12-26T10:01:00Z",
                    "modificationDate": "2026-12-26T10:01:00Z",
                    "isScreenshot": True,
                    "preview_b64": _b64(_make_dark_jpeg((1080, 810))),
                },
                {
                    "localIdentifier": "SHOT-FLAT-UI",
                    "creationDate": "2026-12-26T10:02:00Z",
                    "modificationDate": "2026-12-26T10:02:00Z",
                    "isScreenshot": True,
                    "preview_b64": _b64(_make_blur_jpeg((1080, 810))),
                },
            ],
        }
        launcher, _, _ = self._make_launcher(state)
        res = triage_mod.scan_library(
            since="2026-12-26",
            until="2026-12-27",
            model_opinions={"SHOT-DARK-UI": {"tier": "特别好", "reason": "模型误判", "confidence": "high"}},
            model_name="vlm-stub",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-req2",
        )
        self.assertTrue(res["ok"], res)
        batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
        by_id = {it["localIdentifier"]: it for it in batch["items"]}

        self.assertIsNone(by_id["SHOT-DARK-UI"]["tripId"])
        self.assertIsNone(by_id["SHOT-FLAT-UI"]["tripId"])
        self.assertIsNotNone(by_id["NORMAL-1"]["tripId"])
        self.assertEqual(len(batch["trips"]), 1)
        self.assertNotIn("group-screenshots", [t["trip_id"] for t in batch["trips"]])
        for sid in ("SHOT-DARK-UI", "SHOT-FLAT-UI"):
            self.assertTrue(by_id[sid]["isScreenshot"])
            self.assertEqual(by_id[sid]["suggestedTier"], "可能有用")
            self.assertFalse(by_id[sid]["modelAllowed"])
        self.assertTrue(by_id["NORMAL-1"]["modelAllowed"])

    def test_req3_model_allowed_whitelist_excludes_screenshot_excluded_and_unreadable_albums(self) -> None:
        state = {
            "authorization": "authorized",
            "assets": [
                {
                    "localIdentifier": "OK-NORMAL",
                    "creationDate": "2026-12-26T11:00:00Z",
                    "modificationDate": "2026-12-26T11:00:00Z",
                    "albumsReadable": True,
                    "albums": ["旅行"],
                    "preview_b64": _b64(_make_sharp_jpeg(20, (1080, 810))),
                },
                {
                    "localIdentifier": "NO-SCREENSHOT",
                    "creationDate": "2026-12-26T11:01:00Z",
                    "modificationDate": "2026-12-26T11:01:00Z",
                    "isScreenshot": True,
                    "albumsReadable": True,
                    "albums": [],
                    "preview_b64": _b64(_make_sharp_jpeg(21, (1080, 810))),
                },
                {
                    "localIdentifier": "NO-EXCLUDED",
                    "creationDate": "2026-12-26T11:02:00Z",
                    "modificationDate": "2026-12-26T11:02:00Z",
                    "albumsReadable": True,
                    "albums": ["隐私相册"],
                    "forceIncludeExcluded": True,
                    "preview_b64": _b64(_make_sharp_jpeg(22, (1080, 810))),
                },
                {
                    "localIdentifier": "NO-UNREADABLE-ALBUMS",
                    "creationDate": "2026-12-26T11:03:00Z",
                    "modificationDate": "2026-12-26T11:03:00Z",
                    "albumsReadable": False,
                    "albums": None,
                    "preview_b64": _b64(_make_sharp_jpeg(23, (1080, 810))),
                },
            ],
        }
        launcher, _, _ = self._make_launcher(state)
        res = triage_mod.scan_library(
            since="2026-12-26",
            until="2026-12-27",
            exclude_albums=["隐私相册"],
            model_opinions={
                "NO-EXCLUDED": {"tier": "特别好", "reason": "不该进模型", "confidence": "high"},
                "NO-UNREADABLE-ALBUMS": {"tier": "特别好", "reason": "读不到相册不该进模型", "confidence": "high"},
            },
            model_name="vlm-stub",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-req3",
        )
        self.assertTrue(res["ok"], res)
        batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
        by_id = {it["localIdentifier"]: it for it in batch["items"]}

        self.assertTrue(by_id["OK-NORMAL"]["modelAllowed"])
        self.assertFalse(by_id["NO-SCREENSHOT"]["modelAllowed"])
        self.assertFalse(by_id["NO-EXCLUDED"]["modelAllowed"])
        self.assertFalse(by_id["NO-UNREADABLE-ALBUMS"]["modelAllowed"])
        self.assertEqual(by_id["NO-EXCLUDED"]["suggestedTier"], "可能有用")
        self.assertEqual(by_id["NO-UNREADABLE-ALBUMS"]["suggestedTier"], "可能有用")

        eligible = triage_mod.model_eligible_items(batch)
        self.assertEqual([it["localIdentifier"] for it in eligible], ["OK-NORMAL"])

    def test_req4_cut_album_single_trip_check_total_count_and_expected_count(self) -> None:
        swift_src = (ROOT / "scripts" / "intake" / "photos_album" / "PhotosAlbumExport.swift").read_text(encoding="utf-8")
        self.assertIn("album_total_count", swift_src)

        state = {
            "authorization": "authorized",
            "assets": [
                {
                    "localIdentifier": "T1-BEST",
                    "creationDate": "2026-12-26T12:00:00Z",
                    "modificationDate": "2026-12-26T12:00:00Z",
                    "preview_b64": _b64(_make_sharp_jpeg(30, (1080, 810))),
                },
                {
                    "localIdentifier": "T1-CUT-1",
                    "creationDate": "2026-12-26T12:01:00Z",
                    "modificationDate": "2026-12-26T12:01:00Z",
                    "preview_b64": _b64(_make_dark_jpeg((1080, 810))),
                },
                {
                    "localIdentifier": "T1-CUT-2",
                    "creationDate": "2026-12-26T12:02:00Z",
                    "modificationDate": "2026-12-26T12:02:00Z",
                    "preview_b64": _b64(_make_blur_jpeg((1080, 810))),
                },
            ],
        }
        launcher, state_file, _ = self._make_launcher(state)
        self.assertTrue(
            triage_mod.scan_library(
                since="2026-12-26",
                until="2026-12-27",
                media_root=self.media_root,
                launcher=launcher,
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: self.fixed_now,
                batch_id="batch-req4-a",
            )["ok"]
        )
        self.assertTrue(
            triage_mod.record_decisions(
                "batch-req4-a",
                {
                    "batchId": "batch-req4-a",
                    "submissionId": "44444444444444444444444444444441",
                    "decisions": [
                        {"localIdentifier": "T1-BEST", "modificationDate": "2026-12-26T12:00:00Z", "humanTier": "特别好", "reviewMode": "viewed"},
                        {"localIdentifier": "T1-CUT-1", "modificationDate": "2026-12-26T12:01:00Z", "humanTier": "建议删", "reviewMode": "batch"},
                        {"localIdentifier": "T1-CUT-2", "modificationDate": "2026-12-26T12:02:00Z", "humanTier": "建议删", "reviewMode": "batch"},
                    ],
                },
                media_root=self.media_root,
                now_fn=lambda: self.fixed_now,
            )["ok"]
        )
        app_a = triage_mod.apply_batch(
            "batch-req4-a",
            confirm=True,
            media_root=self.media_root,
            launcher=launcher,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(app_a["ok"], app_a)
        self.assertEqual(app_a["cutExpectedCount"], 2)
        self.assertEqual(app_a["albums"]["建议删"]["album_total_count"], 2)
        self.assertEqual(app_a["albums"]["特别好"]["album_total_count"], 1)

        # Second trip while 建议删 still has 2 photos: 特别好 MUST still be added, 建议删 blocked with cut_album_not_empty!
        live_state = json.loads(state_file.read_text(encoding="utf-8"))
        live_state["assets"] = [
            {
                "localIdentifier": "T2-BEST",
                "creationDate": "2026-12-27T12:00:00Z",
                "modificationDate": "2026-12-27T12:00:00Z",
                "preview_b64": _b64(_make_sharp_jpeg(31, (1080, 810))),
            },
            {
                "localIdentifier": "T2-CUT",
                "creationDate": "2026-12-27T12:01:00Z",
                "modificationDate": "2026-12-27T12:01:00Z",
                "preview_b64": _b64(_make_dark_jpeg((1080, 810))),
            },
        ]
        state_file.write_text(json.dumps(live_state, ensure_ascii=False), encoding="utf-8")

        self.assertTrue(
            triage_mod.scan_library(
                since="2026-12-27",
                until="2026-12-28",
                media_root=self.media_root,
                launcher=launcher,
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: self.fixed_now,
                batch_id="batch-req4-b",
            )["ok"]
        )
        self.assertTrue(
            triage_mod.record_decisions(
                "batch-req4-b",
                {
                    "batchId": "batch-req4-b",
                    "submissionId": "44444444444444444444444444444442",
                    "decisions": [
                        {"localIdentifier": "T2-BEST", "modificationDate": "2026-12-27T12:00:00Z", "humanTier": "特别好", "reviewMode": "viewed"},
                        {"localIdentifier": "T2-CUT", "modificationDate": "2026-12-27T12:01:00Z", "humanTier": "建议删", "reviewMode": "batch"},
                    ],
                },
                media_root=self.media_root,
                now_fn=lambda: self.fixed_now,
            )["ok"]
        )
        app_b_blocked = triage_mod.apply_batch(
            "batch-req4-b",
            confirm=True,
            media_root=self.media_root,
            launcher=launcher,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(app_b_blocked["ok"])
        self.assertEqual(app_b_blocked["code"], "cut_album_not_empty")
        self.assertEqual(app_b_blocked["existing_count"], 2)
        self.assertTrue(app_b_blocked["albums"]["特别好"]["ok"])
        self.assertEqual(app_b_blocked["albums"]["特别好"]["added_ids"], ["T2-BEST"])
        self.assertEqual(app_b_blocked["albums"]["特别好"]["album_total_count"], 2)
        self.assertEqual(app_b_blocked["albums"]["建议删"]["code"], "cut_album_not_empty")

        # After user clears 建议删 on phone, re-running apply_batch succeeds cleanly!
        live_state = json.loads(state_file.read_text(encoding="utf-8"))
        live_state["write_albums"]["建议删"] = []
        state_file.write_text(json.dumps(live_state, ensure_ascii=False), encoding="utf-8")

        app_b_ok = triage_mod.apply_batch(
            "batch-req4-b",
            confirm=True,
            media_root=self.media_root,
            launcher=launcher,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(app_b_ok["ok"], app_b_ok)
        self.assertEqual(app_b_ok["albums"]["特别好"]["skipped_existing_ids"], ["T2-BEST"])
        self.assertEqual(app_b_ok["albums"]["建议删"]["added_ids"], ["T2-CUT"])
        self.assertEqual(app_b_ok["cutExpectedCount"], 1)

    def test_req5_judged_dimensions_recorded_and_under_800px_skips_blur(self) -> None:
        state = {
            "authorization": "authorized",
            "assets": [
                {
                    "localIdentifier": "BLUR-1080",
                    "creationDate": "2026-12-26T13:00:00Z",
                    "modificationDate": "2026-12-26T13:00:00Z",
                    "previewWidth": 1080,
                    "previewHeight": 810,
                    "preview_b64": _b64(_make_blur_jpeg((1080, 810))),
                },
                {
                    "localIdentifier": "BLUR-SMALL-640",
                    "creationDate": "2026-12-26T13:01:00Z",
                    "modificationDate": "2026-12-26T13:01:00Z",
                    "previewWidth": 640,
                    "previewHeight": 480,
                    "preview_b64": _b64(_make_blur_jpeg((640, 480))),
                },
                {
                    "localIdentifier": "DARK-SMALL-640",
                    "creationDate": "2026-12-26T13:02:00Z",
                    "modificationDate": "2026-12-26T13:02:00Z",
                    "previewWidth": 640,
                    "previewHeight": 480,
                    "preview_b64": _b64(_make_dark_jpeg((640, 480))),
                },
            ],
        }
        launcher, _, _ = self._make_launcher(state)
        res = triage_mod.scan_library(
            since="2026-12-26",
            until="2026-12-27",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-req5",
        )
        self.assertTrue(res["ok"], res)
        batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
        by_id = {it["localIdentifier"]: it for it in batch["items"]}

        self.assertEqual(by_id["BLUR-1080"]["judgedImageWidth"], 1080)
        self.assertEqual(by_id["BLUR-1080"]["judgedImageHeight"], 810)
        self.assertEqual(by_id["BLUR-1080"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["BLUR-1080"]["reasonCode"], "blur")

        self.assertEqual(by_id["BLUR-SMALL-640"]["judgedImageWidth"], 640)
        self.assertEqual(by_id["BLUR-SMALL-640"]["judgedImageHeight"], 480)
        self.assertEqual(by_id["BLUR-SMALL-640"]["suggestedTier"], "可能有用")
        self.assertEqual(by_id["BLUR-SMALL-640"]["reasonCode"], "")

        # < 800px still detects full black (only blur is skipped).
        self.assertEqual(by_id["DARK-SMALL-640"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["DARK-SMALL-640"]["reasonCode"], "dark")

    # ------------------------------------------------------------------
    # Blind-review fix tests (Items 1-7, 12-14, A, B) - TDD RED first
    # ------------------------------------------------------------------

    def test_r1_apply_trip_required_and_single_trip_scope(self) -> None:
        base_t1 = datetime(2026, 12, 20, 9, 0, 0, tzinfo=timezone.utc)
        trip1_assets = [
            {
                "localIdentifier": "TRIP1-A",
                "creationDate": base_t1.isoformat(),
                "modificationDate": base_t1.isoformat(),
                "hasLocation": True,
                "latitude": 39.9,
                "longitude": 116.4,
                "preview_b64": _b64(_make_dark_jpeg((1080, 810))),
            }
        ]
        # Pad trip 1 to 60 items so trip merging keeps trip 1 and trip 2 separate.
        for i in range(1, 60):
            ts = (base_t1 + timedelta(seconds=i)).isoformat()
            trip1_assets.append(
                {
                    "localIdentifier": f"TRIP1-PAD-{i:02d}",
                    "creationDate": ts,
                    "modificationDate": ts,
                    "hasLocation": True,
                    "latitude": 39.9,
                    "longitude": 116.4,
                    "preview_b64": _b64(_make_sharp_jpeg(i, (1080, 810))),
                }
            )
        base_t2 = datetime(2026, 12, 22, 9, 0, 0, tzinfo=timezone.utc)
        trip2_assets = [
            {
                "localIdentifier": f"TRIP2-{i:02d}",
                "creationDate": (base_t2 + timedelta(seconds=i)).isoformat(),
                "modificationDate": (base_t2 + timedelta(seconds=i)).isoformat(),
                "hasLocation": True,
                "latitude": 31.2,
                "longitude": 121.4,
                "preview_b64": _b64(_make_dark_jpeg((1080, 810))),
            }
            for i in range(20)
        ]
        state = {
            "authorization": "authorized",
            "assets": [
                *trip1_assets,
                *trip2_assets,
                {
                    "localIdentifier": "SHOT-C",
                    "creationDate": "2026-12-22T09:05:00Z",
                    "modificationDate": "2026-12-22T09:05:00Z",
                    "isScreenshot": True,
                    "preview_b64": _b64(_make_sharp_jpeg(9, (1080, 810))),
                },
            ],
        }
        launcher, _, calls = self._make_launcher(state)
        scan = triage_mod.scan_library(
            since="2026-12-20",
            until="2026-12-23",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-r1",
        )
        self.assertTrue(scan["ok"], scan)
        batch = json.loads(Path(scan["batch_file"]).read_text(encoding="utf-8"))
        by_lid = {it["localIdentifier"]: it for it in batch["items"]}
        trip1 = by_lid["TRIP1-A"]["tripId"]
        self.assertIsNone(by_lid["SHOT-C"]["tripId"])
        self.assertEqual(len(batch["trips"]), 2)

        # Decide only TRIP1 items first.
        trip1_decisions = [
            {
                "localIdentifier": a["localIdentifier"],
                "modificationDate": a["modificationDate"],
                "humanTier": "建议删" if a["localIdentifier"] == "TRIP1-A" else "可能有用",
                "reviewMode": "viewed",
            }
            for a in trip1_assets
        ]
        rec = triage_mod.record_decisions(
            "batch-r1",
            {
                "batchId": "batch-r1",
                "submissionId": "11111111111111111111111111111111",
                "decisions": trip1_decisions,
            },
            media_root=self.media_root,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(rec["ok"], rec)

        calls_before = len(calls)
        r_no_trip = triage_mod.apply_batch(
            "batch-r1", confirm=True, media_root=self.media_root, launcher=launcher
        )
        self.assertFalse(r_no_trip["ok"])
        self.assertEqual(r_no_trip["code"], "trip_required")
        self.assertEqual(len(calls), calls_before)

        # Specifying --trip=trip1 only requires trip1's decisions and only writes trip1.
        r_t1 = triage_mod.apply_batch(
            "batch-r1", confirm=True, trip=trip1, media_root=self.media_root, launcher=launcher
        )
        self.assertTrue(r_t1["ok"], r_t1)
        self.assertEqual(r_t1["albums"]["建议删"]["added_ids"], ["TRIP1-A"])

        # Screenshot group no longer exists as a trip.
        r_shot = triage_mod.apply_batch(
            "batch-r1",
            confirm=True,
            trip="group-screenshots",
            media_root=self.media_root,
            launcher=launcher,
        )
        self.assertFalse(r_shot["ok"])
        self.assertEqual(r_shot["code"], "trip_not_found")

    def test_r2_cut_album_cross_batch_lock_and_subset_resume(self) -> None:
        state = {
            "authorization": "authorized",
            "write_albums": {"建议删": ["C-1"]},
            "assets": [
                {
                    "localIdentifier": "C-1",
                    "creationDate": "2026-12-20T09:00:00Z",
                    "modificationDate": "2026-12-20T09:00:00Z",
                    "preview_b64": _b64(_make_dark_jpeg((1080, 810))),
                },
                {
                    "localIdentifier": "C-2",
                    "creationDate": "2026-12-20T09:01:00Z",
                    "modificationDate": "2026-12-20T09:01:00Z",
                    "preview_b64": _b64(_make_dark_jpeg((1080, 810))),
                },
            ],
        }
        launcher, state_file, _ = self._make_launcher(state)
        self.assertTrue(
            triage_mod.scan_library(
                since="2026-12-20",
                until="2026-12-21",
                media_root=self.media_root,
                launcher=launcher,
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: self.fixed_now,
                batch_id="batch-r2",
            )["ok"]
        )
        self.assertTrue(
            triage_mod.record_decisions(
                "batch-r2",
                {
                    "batchId": "batch-r2",
                    "submissionId": "22222222222222222222222222222222",
                    "decisions": [
                        {
                            "localIdentifier": "C-1",
                            "modificationDate": "2026-12-20T09:00:00Z",
                            "humanTier": "建议删",
                            "reviewMode": "batch",
                        },
                        {
                            "localIdentifier": "C-2",
                            "modificationDate": "2026-12-20T09:01:00Z",
                            "humanTier": "建议删",
                            "reviewMode": "batch",
                        },
                    ],
                },
                media_root=self.media_root,
                now_fn=lambda: self.fixed_now,
            )["ok"]
        )

        # Cross-batch lock .cut-album.lock held -> apply returns busy!
        cut_lock = self.media_root / ".desk-state" / "photos-triage" / ".cut-album.lock"
        fd = os.open(str(cut_lock), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            r_busy = triage_mod.apply_batch(
                "batch-r2", confirm=True, media_root=self.media_root, launcher=launcher
            )
            self.assertFalse(r_busy["ok"])
            self.assertEqual(r_busy["code"], "busy")
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        # Existing member C-1 is a subset of [C-1, C-2] -> resume completes C-2!
        r_resume = triage_mod.apply_batch(
            "batch-r2", confirm=True, media_root=self.media_root, launcher=launcher
        )
        self.assertTrue(r_resume["ok"], r_resume)
        self.assertEqual(r_resume["albums"]["建议删"]["skipped_existing_ids"], ["C-1"])
        self.assertEqual(r_resume["albums"]["建议删"]["added_ids"], ["C-2"])
        self.assertEqual(r_resume["cutExpectedCount"], 2)

        # If album contains a foreign asset not in current trip -> cut_album_not_empty!
        st_data = json.loads(state_file.read_text(encoding="utf-8"))
        st_data["write_albums"]["建议删"] = ["FOREIGN-99"]
        state_file.write_text(json.dumps(st_data, ensure_ascii=False), encoding="utf-8")
        r_foreign = triage_mod.apply_batch(
            "batch-r2", confirm=True, media_root=self.media_root, launcher=launcher
        )
        self.assertFalse(r_foreign["ok"])
        self.assertEqual(r_foreign["code"], "cut_album_not_empty")

    def test_r3_r5_decision_submission_idempotency_based_on_and_required_mod_date(self) -> None:
        state = {
            "authorization": "authorized",
            "assets": [
                {
                    "localIdentifier": "D-1",
                    "creationDate": "2026-12-20T09:00:00Z",
                    "modificationDate": "2026-12-20T09:00:00Z",
                    "preview_b64": _b64(_make_dark_jpeg((1080, 810))),
                },
                {
                    "localIdentifier": "D-NULL-MOD",
                    "creationDate": "2026-12-20T09:01:00Z",
                    "modificationDate": None,
                    "preview_b64": _b64(_make_sharp_jpeg(3, (1080, 810))),
                },
            ],
        }
        launcher, _, _ = self._make_launcher(state)
        self.assertTrue(
            triage_mod.scan_library(
                since="2026-12-20",
                until="2026-12-21",
                media_root=self.media_root,
                launcher=launcher,
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: self.fixed_now,
                batch_id="batch-r3",
            )["ok"]
        )

        # Bare list without batchId / submissionId rejected.
        r_bare = triage_mod.record_decisions(
            "batch-r3",
            [{"localIdentifier": "D-1", "modificationDate": "2026-12-20T09:00:00Z", "humanTier": "建议删", "reviewMode": "batch"}],
            media_root=self.media_root,
        )
        self.assertFalse(r_bare["ok"])

        # Missing modificationDate (even for null-mod asset!) rejected (Item 5).
        r_nomod = triage_mod.record_decisions(
            "batch-r3",
            {
                "batchId": "batch-r3",
                "submissionId": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                "decisions": [{"localIdentifier": "D-NULL-MOD", "humanTier": "可能有用", "reviewMode": "viewed"}],
            },
            media_root=self.media_root,
        )
        self.assertFalse(r_nomod["ok"])
        self.assertEqual(r_nomod["code"], "missing_modification_date")

        # Initial submission S1: D-1 -> 建议删, D-NULL-MOD (explicit None) -> 可能有用.
        sub1 = {
            "batchId": "batch-r3",
            "submissionId": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "decisions": [
                {"localIdentifier": "D-1", "modificationDate": "2026-12-20T09:00:00Z", "humanTier": "建议删", "reviewMode": "batch"},
                {"localIdentifier": "D-NULL-MOD", "modificationDate": None, "humanTier": "可能有用", "reviewMode": "viewed"},
            ],
        }
        r1 = triage_mod.record_decisions("batch-r3", sub1, media_root=self.media_root, now_fn=lambda: self.fixed_now)
        self.assertTrue(r1["ok"], r1)
        lines1 = json.loads(Path(r1["decisions_file"]).read_text())["decisions"]
        fp_d1_v1 = [l["decisionFingerprint"] for l in lines1 if l["localIdentifier"] == "D-1"][-1]

        # Same submissionId with DIFFERENT content -> submission_conflict!
        sub1_tampered = {
            "batchId": "batch-r3",
            "submissionId": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "decisions": [
                {"localIdentifier": "D-1", "modificationDate": "2026-12-20T09:00:00Z", "humanTier": "可能有用", "reviewMode": "viewed"},
            ],
        }
        r_conf = triage_mod.record_decisions("batch-r3", sub1_tampered, media_root=self.media_root)
        self.assertFalse(r_conf["ok"])
        self.assertEqual(r_conf["code"], "submission_conflict")

        # Override D-1 with new submissionId WITHOUT basedOn -> stale_decision!
        r_stale_missing = triage_mod.record_decisions(
            "batch-r3",
            {
                "batchId": "batch-r3",
                "submissionId": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                "decisions": [
                    {"localIdentifier": "D-1", "modificationDate": "2026-12-20T09:00:00Z", "humanTier": "可能有用", "reviewMode": "viewed"}
                ],
            },
            media_root=self.media_root,
        )
        self.assertFalse(r_stale_missing["ok"])
        self.assertEqual(r_stale_missing["code"], "stale_decision")

        # Override D-1 WITH matching basedOn -> succeeds (rescued to 可能有用)!
        r2 = triage_mod.record_decisions(
            "batch-r3",
            {
                "batchId": "batch-r3",
                "submissionId": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                "decisions": [
                    {
                        "localIdentifier": "D-1",
                        "modificationDate": "2026-12-20T09:00:00Z",
                        "humanTier": "可能有用",
                        "overrideReason": "救回",
                        "reviewMode": "viewed",
                        "basedOn": fp_d1_v1,
                    }
                ],
            },
            media_root=self.media_root,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(r2["ok"], r2)

        # Now replay old S1 -> MUST be skipped completely and MUST NOT overwrite the rescue!
        r_replay = triage_mod.record_decisions("batch-r3", sub1, media_root=self.media_root)
        self.assertTrue(r_replay["ok"], r_replay)
        self.assertEqual(r_replay["recorded_count"], 0)
        rep = triage_mod.report_batch("batch-r3", media_root=self.media_root)
        self.assertEqual(rep["overall"]["rescued_from_delete_count"], 1)

        # Trying another override using outdated fp_d1_v1 -> stale_decision!
        r_stale_old = triage_mod.record_decisions(
            "batch-r3",
            {
                "batchId": "batch-r3",
                "submissionId": "cccccccccccccccccccccccccccccccc",
                "decisions": [
                    {
                        "localIdentifier": "D-1",
                        "modificationDate": "2026-12-20T09:00:00Z",
                        "humanTier": "建议删",
                        "reviewMode": "viewed",
                        "basedOn": fp_d1_v1,
                    }
                ],
            },
            media_root=self.media_root,
        )
        self.assertFalse(r_stale_old["ok"])
        self.assertEqual(r_stale_old["code"], "stale_decision")

    def test_r4_clean_rejects_invalid_preview_filename_and_protects_decisions(self) -> None:
        state = {
            "authorization": "authorized",
            "assets": [
                {
                    "localIdentifier": "CLN-1",
                    "creationDate": "2026-12-20T09:00:00Z",
                    "modificationDate": "2026-12-20T09:00:00Z",
                    "preview_b64": _b64(_make_sharp_jpeg(1, (1080, 810))),
                }
            ],
        }
        launcher, _, _ = self._make_launcher(state)
        scan = triage_mod.scan_library(
            since="2026-12-20",
            until="2026-12-21",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-r4",
        )
        self.assertTrue(scan["ok"], scan)
        batch_dir = Path(scan["batch_dir"])
        decisions_path = batch_dir / "decisions" / ("000001-" + "a"*32 + ".json")
        decisions_path.parent.mkdir()
        decisions_path.write_text('{"keep":"me"}\n', encoding="utf-8")

        # Tamper previewFilename in batch.json to a submission -> clean MUST refuse and delete NOTHING!
        batch_path = batch_dir / "batch.json"
        bdata = json.loads(batch_path.read_text(encoding="utf-8"))
        bdata["items"][0]["previewFilename"] = str(decisions_path.relative_to(batch_dir))
        batch_path.write_text(json.dumps(bdata, ensure_ascii=False), encoding="utf-8")

        r_clean = triage_mod.clean_batch("batch-r4", media_root=self.media_root)
        self.assertFalse(r_clean["ok"])
        self.assertEqual(r_clean["code"], "invalid_preview_filename")
        self.assertTrue(decisions_path.is_file())
        self.assertTrue((batch_dir / "preview_0000.jpg").is_file())

    def test_r6_cut_failure_omits_expected_count_and_readback_mismatch(self) -> None:
        state = {
            "authorization": "authorized",
            "write_albums": {"建议删": ["OLD-1", "OLD-2"]},
            "assets": [
                {
                    "localIdentifier": "R6-CUT",
                    "creationDate": "2026-12-20T09:00:00Z",
                    "modificationDate": "2026-12-20T09:00:00Z",
                    "preview_b64": _b64(_make_dark_jpeg((1080, 810))),
                }
            ],
        }
        launcher, state_file, _ = self._make_launcher(state)
        self.assertTrue(
            triage_mod.scan_library(
                since="2026-12-20",
                until="2026-12-21",
                media_root=self.media_root,
                launcher=launcher,
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: self.fixed_now,
                batch_id="batch-r6",
            )["ok"]
        )
        self.assertTrue(
            triage_mod.record_decisions(
                "batch-r6",
                {
                    "batchId": "batch-r6",
                    "submissionId": "66666666666666666666666666666666",
                    "decisions": [
                        {
                            "localIdentifier": "R6-CUT",
                            "modificationDate": "2026-12-20T09:00:00Z",
                            "humanTier": "建议删",
                            "reviewMode": "batch",
                        }
                    ],
                },
                media_root=self.media_root,
                now_fn=lambda: self.fixed_now,
            )["ok"]
        )
        r_blocked = triage_mod.apply_batch(
            "batch-r6", confirm=True, media_root=self.media_root, launcher=launcher
        )
        self.assertFalse(r_blocked["ok"])
        self.assertEqual(r_blocked["code"], "cut_album_not_empty")
        self.assertEqual(r_blocked["existing_count"], 2)
        self.assertNotIn("cutExpectedCount", r_blocked)

        # Simulate readback mismatch (album contains extra unexpected member after write).
        st = json.loads(state_file.read_text(encoding="utf-8"))
        st["write_albums"]["建议删"] = []
        st["inject_readback_mismatch"] = True
        state_file.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")

        r_mm = triage_mod.apply_batch(
            "batch-r6", confirm=True, media_root=self.media_root, launcher=launcher
        )
        self.assertFalse(r_mm["ok"])
        self.assertEqual(r_mm["code"], "readback_mismatch")
        self.assertNotIn("cutExpectedCount", r_mm)

    def test_r7_unreadable_album_title_and_members_fail_closed(self) -> None:
        swift_src = (ROOT / "scripts" / "intake" / "photos_album" / "PhotosAlbumExport.swift").read_text(encoding="utf-8")
        self.assertIn("unreadableAlbumAssets", swift_src)
        self.assertIn("album_members_unreadable", swift_src)

        launcher, _, _ = self._make_launcher(
            {
                "authorization": "authorized",
                "preview_override": {
                    "ok": False,
                    "mode": "preview",
                    "code": "album_members_unreadable",
                    "authorization": "authorized",
                    "limited": False,
                    "message": "无法读取相册成员",
                },
            }
        )
        r_unr = triage_mod.scan_library(
            since="2026-12-20",
            until="2026-12-21",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            batch_id="batch-r7",
        )
        self.assertFalse(r_unr["ok"])
        self.assertEqual(r_unr["code"], "album_members_unreadable")

    def _decision_batch(self, batch="dec", ids="AB"):
        directory = self.media_root / ".desk-state" / "photos-triage" / batch
        directory.mkdir(parents=True)
        items = [
            {"localIdentifier": lid, "modificationDate": None, "suggestedTier": "建议删",
             "albumsReadable": True, "albums": []}
            for lid in ids
        ]
        (directory / "batch.json").write_text(json.dumps({"schema_version": 1, "batch_id": batch, "items": items}))
        return directory

    def _submit(self, number, ids, tier="可能有用", based_on=None, batch="dec"):
        rows = [{"localIdentifier": lid, "modificationDate": None, "humanTier": tier,
                 "reviewMode": "viewed", "basedOn": based_on} for lid in ids]
        return triage_mod.record_decisions(batch, {"batchId": batch, "submissionId": f"{number:032x}",
                                                   "decisions": rows}, media_root=self.media_root)

    def test_r3_aba_rejects_original_fingerprint(self):
        self._decision_batch()

        def decide(number, tier, base=None):
            result = self._submit(number, "A", tier, base)
            self.assertTrue(result["ok"], result)
            return json.loads(Path(result["decisions_file"]).read_text())["decisions"][0]["decisionFingerprint"]

        first = decide(1, "可能有用")
        second = decide(2, "建议删", first)
        decide(3, "可能有用", second)
        self.assertEqual(self._submit(4, "A", "特别好", first)["code"], "stale_decision")

    def test_r12_history_survives_stat_failure(self):
        self._decision_batch(ids="ABC")
        for n, lid in enumerate("AB", 1):
            self.assertTrue(self._submit(n, lid)["ok"])
        with patch("os.fstat", side_effect=OSError("cannot stat file")):
            result = self._submit(3, "C")
        report = triage_mod.report_batch("dec", media_root=self.media_root)
        self.assertEqual(report["decided_assets"], 2 + int(result["ok"]))

    def test_r12_atomic_failures_preserve_all_submissions(self):
        for operation in ("json.dump", "os.fsync", "os.replace"):
            with self.subTest(operation=operation):
                directory = self._decision_batch(operation, ids="ABCD") / "decisions"
                for n, lid in enumerate("ABC", 1):
                    self.assertTrue(self._submit(n, lid, batch=operation)["ok"])
                before = {p.name: p.read_bytes() for p in directory.iterdir()}
                with patch(operation, side_effect=OSError("failed")):
                    result = self._submit(4, "D", batch=operation)
                self.assertEqual({p.name: p.read_bytes() for p in directory.iterdir()}, before)
                report = triage_mod.report_batch(operation, media_root=self.media_root)
                self.assertEqual(report["decided_assets"], 3)
                self.assertEqual(result["code"], "write_failed")

    def test_r3_invalid_earlier_submission_blocks_all_readers(self):
        self._decision_batch()
        first = Path(self._submit(1, "A")["decisions_file"])
        self.assertTrue(self._submit(2, "B")["ok"])
        doc = json.loads(first.read_text())
        doc["decisions"].clear()
        first.write_text(json.dumps(doc))
        for result in (triage_mod.report_batch("dec", media_root=self.media_root),
                       triage_mod.apply_batch("dec", confirm=True, media_root=self.media_root),
                       self._submit(3, "A")):
            self.assertEqual(result["code"], "decisions_unreadable")

    def test_r12_exit_mid_submission_then_retry(self):
        self._decision_batch()
        pid = os.fork()
        if pid == 0:
            try:
                def interrupt(doc, handle, **kwargs):
                    handle.write(json.dumps(doc["decisions"][0]))
                    handle.flush()
                    os._exit(73)
                with patch("json.dump", interrupt):
                    self._submit(1, "AB")
            finally:
                os._exit(74)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 73)
        self.assertTrue(self._submit(1, "AB")["ok"])
        report = triage_mod.report_batch("dec", media_root=self.media_root)
        self.assertEqual(report["overall"]["rescued_from_delete_count"], 2)

    def test_r6_empty_cut_unverified(self):
        self._decision_batch()
        self.assertTrue(self._submit(1, "AB")["ok"])
        result = triage_mod.apply_batch("dec", confirm=True, media_root=self.media_root)
        self.assertTrue(result["ok"], result)
        self.assertIsNone(result["cutExpectedCount"])

    def test_r2_expired_before_commit(self):
        launcher, state, _ = self._make_launcher({"assets": [{"localIdentifier": "A"}]})
        before = state.read_bytes()
        with patch("time.time", return_value=1.0):
            result = triage_mod.add_assets_to_album(
                "特别好", [{"localIdentifier": "A", "modificationDate": None}], launcher=launcher)
        self.assertEqual(state.read_bytes(), before)
        self.assertEqual(result["code"], "helper_timeout")

    def test_r2_previous_write_running(self):
        for batch in ("first", "next"):
            directory = self._decision_batch(batch)
            self.assertTrue(self._submit(1, "A", "建议删", batch=batch)["ok"])
            self.assertTrue(self._submit(2, "B", "特别好" if batch == "next" else "可能有用", batch=batch)["ok"])
        launcher, state, calls = self._make_launcher({"assets": [{"localIdentifier": x} for x in "AB"]})
        before = state.read_bytes()
        child = None

        def delayed(app, args, result, timeout):
            nonlocal child
            if "album-add" not in args:
                return launcher(app, args, result, timeout)
            lock = directory.parent / ".cut-album.app.lock"
            if "--app-lock" in args:
                lock = Path(args[args.index("--app-lock") + 1])
            code = ("import fcntl,sys; f=open(sys.argv[1],'a'); fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB); "
                    "print('locked',flush=True); sys.stdin.read()")
            child = subprocess.Popen([sys.executable, "-c", code, str(lock)], text=True,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            self.assertEqual(child.stdout.readline().strip(), "locked")
            raise subprocess.TimeoutExpired("open", timeout)

        try:
            first = triage_mod.apply_batch("first", confirm=True, media_root=self.media_root, launcher=delayed)
            self.assertEqual(first["code"], "helper_timeout")
            result = triage_mod.apply_batch("next", confirm=True, media_root=self.media_root, launcher=launcher)
            self.assertEqual(result["code"], "previous_write_running")
            self.assertEqual(state.read_bytes(), before)
            self.assertFalse(any("album-add" in call["args"] for call in calls))
        finally:
            if child:
                child.communicate(timeout=5)
        resumed = triage_mod.apply_batch("next", confirm=True, media_root=self.media_root, launcher=launcher)
        self.assertEqual(resumed["cutExpectedCount"], 1)
        self.assertEqual(resumed["added_count"], 2)

    def test_r13_rA_final_stage_under_800_live_photo_and_video_cover_protection(self) -> None:
        state = {
            "authorization": "authorized",
            "assets": [
                {
                    "localIdentifier": "SMALL-640-MODEL-BLUR",
                    "creationDate": "2026-12-20T09:00:00Z",
                    "modificationDate": "2026-12-20T09:00:00Z",
                    "previewWidth": 640,
                    "previewHeight": 480,
                    "preview_b64": _b64(_make_sharp_jpeg(11, (640, 480))),
                },
                {
                    "localIdentifier": "LIVE-BRIGHT-MODEL-DARK-BLUR",
                    "creationDate": "2026-12-20T09:01:00Z",
                    "modificationDate": "2026-12-20T09:01:00Z",
                    "isLivePhoto": True,
                    "preview_b64": _b64(_make_sharp_jpeg(12, (1080, 810))),
                },
                {
                    "localIdentifier": "VID-DARK-COVER",
                    "creationDate": "2026-12-20T09:02:00Z",
                    "modificationDate": "2026-12-20T09:02:00Z",
                    "mediaType": "video",
                    "durationSec": 8.5,
                    "preview_b64": _b64(_make_dark_jpeg((1080, 810))),
                },
                {
                    "localIdentifier": "VID-BLUR-COVER",
                    "creationDate": "2026-12-20T09:03:00Z",
                    "modificationDate": "2026-12-20T09:03:00Z",
                    "mediaType": "video",
                    "durationSec": 6.0,
                    "preview_b64": _b64(_make_blur_jpeg((1080, 810))),
                },
                {
                    "localIdentifier": "VID-SHORT",
                    "creationDate": "2026-12-20T09:04:00Z",
                    "modificationDate": "2026-12-20T09:04:00Z",
                    "mediaType": "video",
                    "durationSec": 0.4,
                    "preview_b64": _b64(_make_sharp_jpeg(13, (1080, 810))),
                },
            ],
        }
        launcher, _, _ = self._make_launcher(state)
        res = triage_mod.scan_library(
            since="2026-12-20",
            until="2026-12-21",
            model_opinions={
                "SMALL-640-MODEL-BLUR": {"tier": "建议删", "reason": "画面模糊", "confidence": "high"},
                "LIVE-BRIGHT-MODEL-DARK-BLUR": {"tier": "建议删", "reason": "太暗、微糊", "confidence": "high"},
            },
            model_name="vlm-stub",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-r13",
        )
        self.assertTrue(res["ok"], res)
        by_id = {it["localIdentifier"]: it for it in json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))["items"]}

        self.assertEqual(by_id["SMALL-640-MODEL-BLUR"]["suggestedTier"], "可能有用")
        self.assertEqual(by_id["LIVE-BRIGHT-MODEL-DARK-BLUR"]["suggestedTier"], "可能有用")
        self.assertEqual(by_id["LIVE-BRIGHT-MODEL-DARK-BLUR"]["detail"], "封面不清楚，动态可能有用")
        self.assertEqual(by_id["VID-DARK-COVER"]["suggestedTier"], "可能有用")
        self.assertEqual(by_id["VID-DARK-COVER"]["detail"], "只看了封面")
        self.assertEqual(by_id["VID-BLUR-COVER"]["suggestedTier"], "可能有用")
        self.assertEqual(by_id["VID-BLUR-COVER"]["detail"], "只看了封面")
        self.assertEqual(by_id["VID-SHORT"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["VID-SHORT"]["reasonCode"], "short")

    def test_r14_helper_timeout_cap_and_preserves_staging(self) -> None:
        self.assertEqual(pull_mod.compute_helper_timeout(1), 180)
        self.assertEqual(pull_mod.compute_helper_timeout(10), 1800)
        self.assertEqual(pull_mod.compute_helper_timeout(200), 7200)

        observed_timeouts: list[int | None] = []

        def timeout_launcher(app_path: Path, helper_args: list[str], result_path: Path, timeout: int | None) -> int:
            observed_timeouts.append(timeout)
            # Simulate partial preview already written before timeout.
            dest_idx = helper_args.index("--dest") + 1
            (Path(helper_args[dest_idx]) / "preview_0000.jpg").write_bytes(b"partial")
            raise subprocess.TimeoutExpired(cmd=["fake"], timeout=timeout or 1)

        r_to = triage_mod.scan_library(
            since="2026-12-20",
            until="2026-12-21",
            limit=5,
            media_root=self.media_root,
            launcher=timeout_launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            batch_id="batch-r14-timeout",
        )
        self.assertFalse(r_to["ok"])
        self.assertEqual(r_to["code"], "helper_timeout")
        self.assertEqual(observed_timeouts, [900])
        # Staging directory preserved on timeout!
        self.assertTrue((self.media_root / ".desk-state" / "photos-triage" / "batch-r14-timeout" / "preview_0000.jpg").is_file())

    def test_rB_album_add_requires_modification_date_rejects_plain_ids(self) -> None:
        swift_src = (ROOT / "scripts" / "intake" / "photos_album" / "PhotosAlbumExport.swift").read_text(encoding="utf-8")
        add_fn_start = swift_src.index("private func loadAlbumAddSpecs(")
        add_fn_end = swift_src.index("private func handleAlbumAdd(")
        load_specs_body = swift_src[add_fn_start:add_fn_end]
        self.assertNotIn("obj as? [String]", load_specs_body)
        self.assertNotIn('dict["ids"]', load_specs_body)

        launcher, _, calls = self._make_launcher({"authorization": "authorized", "assets": []})
        r_no_mod = triage_mod.add_assets_to_album(
            "特别好",
            [{"localIdentifier": "ONLY-ID"}],
            launcher=launcher,
        )
        self.assertFalse(r_no_mod["ok"])
        self.assertEqual(r_no_mod["code"], "invalid_argument")
        self.assertEqual(calls, [])

    def test_p08_real_device_dup_groups_closed_eyes_and_best_kept(self) -> None:
        """Reproduce the 2 real-device duplicate groups: sharpest closed-eye and sharpest overriding 特别好."""
        # Group 1: G1-CLOSED is sharpest (blur 0.0), G1-OPEN-BEST (blur 0.7) and G1-OPEN-2 (blur 1.1) are better.
        # Group 2: G2-KEEP is sharpest (blur 0.0), G2-BEST (blur 0.7) is rated 特别好.
        assets = [
            {
                "localIdentifier": "G1-CLOSED",
                "creationDate": "2026-12-28T10:00:00Z",
                "modificationDate": "2026-12-28T10:00:00Z",
                "burstIdentifier": "BURST-REAL-1",
                "preview_b64": _b64(_make_sharp_variant_jpeg(10, blur_radius=0.0)),
            },
            {
                "localIdentifier": "G1-OPEN-BEST",
                "creationDate": "2026-12-28T10:00:01Z",
                "modificationDate": "2026-12-28T10:00:01Z",
                "burstIdentifier": "BURST-REAL-1",
                "preview_b64": _b64(_make_sharp_variant_jpeg(10, blur_radius=0.7)),
            },
            {
                "localIdentifier": "G1-OPEN-2",
                "creationDate": "2026-12-28T10:00:02Z",
                "modificationDate": "2026-12-28T10:00:02Z",
                "burstIdentifier": "BURST-REAL-1",
                "preview_b64": _b64(_make_sharp_variant_jpeg(10, blur_radius=1.1)),
            },
            {
                "localIdentifier": "G2-KEEP",
                "creationDate": "2026-12-28T10:05:00Z",
                "modificationDate": "2026-12-28T10:05:00Z",
                "burstIdentifier": "BURST-REAL-2",
                "preview_b64": _b64(_make_sharp_variant_jpeg(20, blur_radius=0.0)),
            },
            {
                "localIdentifier": "G2-BEST",
                "creationDate": "2026-12-28T10:05:01Z",
                "modificationDate": "2026-12-28T10:05:01Z",
                "burstIdentifier": "BURST-REAL-2",
                "preview_b64": _b64(_make_sharp_variant_jpeg(20, blur_radius=0.7)),
            },
        ]
        # Pad to 12 items so the 10% cap allows 1 特别好.
        for i in range(7):
            assets.append({
                "localIdentifier": f"PAD-{i}",
                "creationDate": f"2026-12-28T11:{i:02d}:00Z",
                "modificationDate": f"2026-12-28T11:{i:02d}:00Z",
                "preview_b64": _b64(_make_sharp_jpeg(40 + i)),
            })

        opinions = {
            "G1-CLOSED": {"tier": "可能有用", "score": 65, "reason": "人闭眼了", "uncertain": False, "eyes": "有人闭眼", "action": "A", "sure": True},
            "G1-OPEN-BEST": {"tier": "可能有用", "score": 84, "reason": "表情自然", "uncertain": False, "eyes": "都睁眼", "action": "A", "sure": True},
            "G1-OPEN-2": {"tier": "可能有用", "score": 76, "reason": "清楚可用", "uncertain": False, "eyes": "都睁眼", "action": "A", "sure": True},
            "G2-KEEP": {"tier": "可能有用", "score": 74, "reason": "构图一般", "uncertain": False, "eyes": "都睁眼", "action": "A", "sure": True},
            "G2-BEST": {"tier": "特别好", "score": 92, "reason": "光线构图极佳", "uncertain": False, "eyes": "都睁眼", "action": "A", "sure": True},
        }
        launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": assets})
        res = triage_mod.scan_library(
            since="2026-12-28",
            until="2026-12-29",
            model_opinions=opinions,
            model_name="gemini-helium-high",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-p08-real-dups",
        )
        self.assertTrue(res["ok"], res)
        batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
        by_id = {it["localIdentifier"]: it for it in batch["items"]}

        # Group 1 keeps G1-OPEN-BEST, cuts G1-CLOSED and same-action loser G1-OPEN-2 (Ruling 4: 删3).
        self.assertEqual(by_id["G1-OPEN-BEST"]["suggestedTier"], "可能有用")
        self.assertEqual(by_id["G1-CLOSED"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["G1-CLOSED"]["keepAssetId"], "G1-OPEN-BEST")
        self.assertEqual(by_id["G1-CLOSED"]["reasonLabel"], "有人闭眼，留了都睁眼的")
        self.assertEqual(by_id["G1-CLOSED"]["rule"], "删3")
        self.assertEqual(by_id["G1-OPEN-2"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["G1-OPEN-2"]["keepAssetId"], "G1-OPEN-BEST")
        self.assertEqual(by_id["G1-OPEN-2"]["reasonLabel"], "动作一样，留了更好的一张")
        self.assertEqual(by_id["G1-OPEN-2"]["rule"], "删3")

        # Group 2 keeps G2-BEST as 特别好 and cuts same-action loser G2-KEEP (Ruling 4: 删3).
        self.assertEqual(by_id["G2-BEST"]["suggestedTier"], "特别好")
        self.assertEqual(by_id["G2-KEEP"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["G2-KEEP"]["keepAssetId"], "G2-BEST")
        self.assertEqual(by_id["G2-KEEP"]["reasonLabel"], "动作一样，留了更好的一张")
        self.assertEqual(by_id["G2-KEEP"]["rule"], "删3")

    def test_p08_resolve_similarity_group_all_cases(self) -> None:
        resolve = triage_mod.resolve_similarity_group

        # 1. 一人闭眼一张睁眼
        r1 = resolve([
            {"id": "a", "eyes": "有人闭眼", "action": "A", "sure": True, "tier": "可能有用", "score": 90, "is_live": False, "sharpness": 99, "order": 0},
            {"id": "b", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "可能有用", "score": 60, "is_live": False, "sharpness": 50, "order": 1},
        ])
        self.assertEqual(r1["b"]["decision"], "keep")
        self.assertEqual(r1["a"]["decision"], "cut")
        self.assertEqual(r1["a"]["keepAssetId"], "b")
        self.assertEqual(r1["a"]["rule"], "删3")
        self.assertEqual(r1["a"]["reasonLabel"], "有人闭眼，留了都睁眼的")

        # 2. 三张动作各不同全留
        r2 = resolve([
            {"id": "a", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "可能有用", "score": 80, "is_live": False, "sharpness": 80, "order": 0},
            {"id": "b", "eyes": "都睁眼", "action": "B", "sure": True, "tier": "可能有用", "score": 60, "is_live": False, "sharpness": 60, "order": 1},
            {"id": "c", "eyes": "都睁眼", "action": "C", "sure": True, "tier": "可能有用", "score": 40, "is_live": False, "sharpness": 40, "order": 2},
        ])
        self.assertTrue(all(v["decision"] == "keep" for v in r2.values()))

        # 3. 两张动作一样留高分，普通落选判删（删3，指向留下的那张）
        r3 = resolve([
            {"id": "low", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "可能有用", "score": 65, "is_live": False, "sharpness": 95, "order": 0},
            {"id": "high", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "可能有用", "score": 88, "is_live": False, "sharpness": 70, "order": 1},
        ])
        self.assertEqual(r3["high"]["decision"], "keep")
        self.assertEqual(r3["low"]["decision"], "cut")
        self.assertEqual(r3["low"]["rule"], "删3")
        self.assertEqual(r3["low"]["keepAssetId"], "high")
        self.assertEqual(r3["low"]["reasonLabel"], "动作一样，留了更好的一张")

        # 4. 整组都闭眼无合格替代（且拿得准）：全部判删（删4），不指向任何一张
        r4 = resolve([
            {"id": "c1", "eyes": "有人闭眼", "action": "A", "sure": True, "tier": "可能有用", "score": 60, "is_live": False, "sharpness": 90, "order": 0},
            {"id": "c2", "eyes": "有人闭眼", "action": "A", "sure": True, "tier": "特别好", "score": 82, "is_live": False, "sharpness": 70, "order": 1},
        ])
        self.assertEqual(r4["c2"]["decision"], "cut")
        self.assertEqual(r4["c2"]["rule"], "删4")
        self.assertIsNone(r4["c2"]["keepAssetId"])
        self.assertEqual(r4["c1"]["decision"], "cut")
        self.assertEqual(r4["c1"]["rule"], "删4")
        self.assertIsNone(r4["c1"]["keepAssetId"])

        # 5. 某个动作只有一张不算「整组」，沿用 AI 自己给的档：AI 给特别好就留着，AI 判删就用它自己的规矩（绝不硬判删4）
        r5 = resolve([
            {"id": "openA", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "特别好", "score": 90, "is_live": False, "sharpness": 80, "order": 0},
            {"id": "closedB", "eyes": "有人闭眼", "action": "B", "sure": True, "tier": "特别好", "score": 85, "is_live": False, "sharpness": 80, "order": 1},
        ])
        self.assertEqual(r5["openA"]["decision"], "keep")
        self.assertIsNone(r5["openA"]["capTier"])
        self.assertEqual(r5["closedB"]["decision"], "keep")
        self.assertEqual(r5["closedB"]["rule"], "")
        self.assertIsNone(r5["closedB"]["keepAssetId"])

        r5b = resolve([
            {"id": "openA", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "不错", "rule": "好1", "score": 80, "is_live": False, "sharpness": 80, "order": 0},
            {"id": "closedCutB", "eyes": "有人闭眼", "action": "B", "sure": True, "tier": "删除", "flaw": "闭眼", "rule": "删1", "score": 25, "is_live": False, "sharpness": 80, "order": 1},
        ])
        self.assertEqual(r5b["openA"]["decision"], "keep")
        self.assertEqual(r5b["closedCutB"]["decision"], "cut")
        self.assertEqual(r5b["closedCutB"]["rule"], "删1")
        self.assertIsNone(r5b["closedCutB"]["keepAssetId"])

        # 6. 多人里一人闭眼 -> 留都睁眼
        r6 = resolve([
            {"id": "grp_one_closed", "eyes": "有人闭眼", "action": "A", "sure": True, "tier": "可能有用", "score": 88, "is_live": False, "sharpness": 99, "order": 0},
            {"id": "grp_all_open", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "可能有用", "score": 72, "is_live": False, "sharpness": 70, "order": 1},
        ])
        self.assertEqual(r6["grp_all_open"]["decision"], "keep")
        self.assertEqual(r6["grp_one_closed"]["decision"], "cut")
        self.assertEqual(r6["grp_one_closed"]["rule"], "删3")
        self.assertEqual(r6["grp_one_closed"]["reasonLabel"], "有人闭眼，留了都睁眼的")

        # 7. 看不清、没有人不当闭眼
        r7 = resolve([
            {"id": "open", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "可能有用", "score": 75, "is_live": False, "sharpness": 70, "order": 0},
            {"id": "unclear", "eyes": "看不清", "action": "A", "sure": True, "tier": "可能有用", "score": 86, "is_live": False, "sharpness": 70, "order": 1},
        ])
        self.assertEqual(r7["unclear"]["decision"], "keep")
        self.assertEqual(r7["open"]["decision"], "cut")
        self.assertEqual(r7["open"]["rule"], "删3")
        self.assertEqual(r7["open"]["reasonLabel"], "动作一样，留了更好的一张")

        r7b = resolve([
            {"id": "nobody", "eyes": "没有人", "action": "A", "sure": True, "tier": "可能有用", "score": 60, "is_live": False, "sharpness": 70, "order": 0},
            {"id": "closed", "eyes": "有人闭眼", "action": "A", "sure": True, "tier": "可能有用", "score": 90, "is_live": False, "sharpness": 90, "order": 1},
        ])
        self.assertEqual(r7b["nobody"]["decision"], "keep")
        self.assertEqual(r7b["closed"]["decision"], "cut")
        self.assertEqual(r7b["closed"]["rule"], "删3")
        self.assertEqual(r7b["closed"]["reasonLabel"], "有人闭眼，留了都睁眼的")

        # 8. sure 为假时不参与比较（标 unsure），也不迫使别人让位
        r8 = resolve([
            {"id": "unsure_closed", "eyes": "有人闭眼", "action": "A", "sure": False, "tier": "可能有用", "score": 40, "is_live": False, "sharpness": 40, "order": 0},
            {"id": "sure_open", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "可能有用", "score": 80, "is_live": False, "sharpness": 80, "order": 1},
        ])
        self.assertEqual(r8["unsure_closed"]["decision"], "keep")
        self.assertTrue(r8["unsure_closed"]["unsure"])
        self.assertEqual(r8["sure_open"]["decision"], "keep")

        r8b = resolve([
            {"id": "unsure_high", "eyes": "都睁眼", "action": "A", "sure": False, "tier": "特别好", "score": 99, "is_live": False, "sharpness": 99, "order": 0},
            {"id": "sure_low", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "可能有用", "score": 60, "is_live": False, "sharpness": 60, "order": 1},
        ])
        self.assertEqual(r8b["unsure_high"]["decision"], "keep")
        self.assertTrue(r8b["unsure_high"]["unsure"])
        self.assertEqual(r8b["sure_low"]["decision"], "keep")

        # 9. 实况和照片混在一组：同档同分都睁眼时实况优先（照片按删3判删）；闭眼实况让位于睁眼照片（删3）
        r9 = resolve([
            {"id": "still_sharp", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "可能有用", "score": 80, "is_live": False, "sharpness": 99, "order": 0},
            {"id": "live_tie", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "可能有用", "score": 80, "is_live": True, "sharpness": 60, "order": 1},
        ])
        self.assertEqual(r9["live_tie"]["decision"], "keep")
        self.assertEqual(r9["still_sharp"]["decision"], "cut")
        self.assertEqual(r9["still_sharp"]["rule"], "删3")
        self.assertEqual(r9["still_sharp"]["reasonLabel"], "动作一样，留了更好的一张")

        r9b = resolve([
            {"id": "live_closed", "eyes": "有人闭眼", "action": "A", "sure": True, "tier": "可能有用", "score": 85, "is_live": True, "sharpness": 90, "order": 0},
            {"id": "still_open", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "可能有用", "score": 75, "is_live": False, "sharpness": 70, "order": 1},
        ])
        self.assertEqual(r9b["still_open"]["decision"], "keep")
        self.assertEqual(r9b["live_closed"]["decision"], "cut")
        self.assertEqual(r9b["live_closed"]["reasonLabel"], "有人闭眼，留了都睁眼的")

    def test_p09_sole_closed_eye_action_rescued_from_cut_but_blur_dark_still_cut(self) -> None:
        # Case 1: Model rated 建议删 solely because of 有人闭眼 on the sole shot of action B -> rescue to 可能有用.
        template_items = [
            {
                "localIdentifier": "A-OPEN",
                "creationDate": "2026-12-28T10:00:00Z",
                "burstIdentifier": "BURST-P09-1",
                "isLivePhoto": False,
                "isScreenshot": False,
                "modelAllowed": True,
                "previewOk": True,
                "suggestedTier": "可能有用",
                "reasonCode": "",
                "reasonLabel": "",
                "detail": "",
                "keepAssetId": None,
                "duplicateAdvisory": False,
            },
            {
                "localIdentifier": "B-CLOSED-ONLY",
                "creationDate": "2026-12-28T10:00:01Z",
                "burstIdentifier": "BURST-P09-1",
                "isLivePhoto": False,
                "isScreenshot": False,
                "modelAllowed": True,
                "previewOk": True,
                "suggestedTier": "建议删",
                "reasonCode": "",
                "reasonLabel": "",
                "detail": "有人闭眼了",
                "keepAssetId": None,
                "duplicateAdvisory": False,
            },
        ]
        items_closed_only = [dict(template_items[0]), dict(template_items[1])]
        probes_1 = {
            "A-OPEN": {"probeStatus": "ok", "sharpness": 80.0},
            "B-CLOSED-ONLY": {"probeStatus": "ok", "sharpness": 80.0},
        }
        ops_1 = {
            "A-OPEN": {"tier": "可能有用", "score": 82, "reason": "表情自然", "uncertain": False, "eyes": "都睁眼", "action": "A", "sure": True},
            "B-CLOSED-ONLY": {"tier": "建议删", "score": 30, "reason": "有人闭眼了", "uncertain": False, "eyes": "有人闭眼", "action": "B", "sure": True},
        }
        triage_mod._ensure_group_keeps_one(items_closed_only, probes_1, model_opinions=ops_1)
        by_id_1 = {it["localIdentifier"]: it for it in items_closed_only}
        self.assertEqual(by_id_1["A-OPEN"]["suggestedTier"], "可能有用")
        # Singleton action B: AI judged cut -> stays cut by its own judgment (NOT 删4), no keepAssetId.
        self.assertEqual(by_id_1["B-CLOSED-ONLY"]["suggestedTier"], "建议删")
        self.assertEqual(by_id_1["B-CLOSED-ONLY"].get("rule", ""), "")
        self.assertIsNone(by_id_1["B-CLOSED-ONLY"]["keepAssetId"])
        self.assertEqual(by_id_1["B-CLOSED-ONLY"]["reasonCode"], "")

        # Case 2: Sole shot of action B is closed eyes BUT has blur/dark defect -> STILL cut!
        for defect_code, defect_reason in (
            ("blur", "画面模糊"),
            ("dark", "画面几乎全黑"),
            ("", "闭眼且模糊"),
        ):
            with self.subTest(defect=defect_code or defect_reason):
                items_def = [
                    dict(template_items[0]),
                    {
                        **template_items[1],
                        "suggestedTier": "建议删",
                        "reasonCode": defect_code,
                        "detail": defect_reason,
                    },
                ]
                ops_def = {
                    **ops_1,
                    "B-CLOSED-ONLY": {
                        **ops_1["B-CLOSED-ONLY"],
                        "reason": defect_reason,
                    },
                }
                triage_mod._ensure_group_keeps_one(items_def, probes_1, model_opinions=ops_def)
                by_id_def = {it["localIdentifier"]: it for it in items_def}
                self.assertEqual(by_id_def["B-CLOSED-ONLY"]["suggestedTier"], "建议删")
                self.assertEqual(by_id_def["B-CLOSED-ONLY"]["reasonCode"], defect_code)

        # Case 3: scan_library writes unsure=True for uncertain=True or sure=False, else False.
        assets = [
            {
                "localIdentifier": "UNSURE-MAIN",
                "creationDate": "2026-12-28T12:00:00Z",
                "modificationDate": "2026-12-28T12:00:00Z",
                "preview_b64": _b64(_make_sharp_jpeg(61)),
            },
            {
                "localIdentifier": "UNSURE-SIM",
                "creationDate": "2026-12-28T12:01:00Z",
                "modificationDate": "2026-12-28T12:01:00Z",
                "preview_b64": _b64(_make_sharp_jpeg(62)),
            },
            {
                "localIdentifier": "SURE-ITEM",
                "creationDate": "2026-12-28T12:02:00Z",
                "modificationDate": "2026-12-28T12:02:00Z",
                "preview_b64": _b64(_make_sharp_jpeg(63)),
            },
        ]
        launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": assets})
        res = triage_mod.scan_library(
            since="2026-12-28",
            until="2026-12-29",
            model_opinions={
                "UNSURE-MAIN": {"tier": "可能有用", "score": 60, "reason": "拿不准", "uncertain": True},
                "UNSURE-SIM": {"tier": "可能有用", "score": 70, "reason": "动作 unclear", "uncertain": False, "eyes": "看不清", "action": "A", "sure": False},
                "SURE-ITEM": {"tier": "可能有用", "score": 80, "reason": "清楚", "uncertain": False, "eyes": "都睁眼", "action": "A", "sure": True},
            },
            model_name="gemini-helium-high",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-p09-unsure",
        )
        self.assertTrue(res["ok"], res)
        batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
        by_id = {it["localIdentifier"]: it for it in batch["items"]}
        self.assertIs(by_id["UNSURE-MAIN"]["unsure"], True)
        self.assertIs(by_id["UNSURE-SIM"]["unsure"], True)
        self.assertIs(by_id["SURE-ITEM"]["unsure"], False)


    def test_p10_phone_best_cap_min_three_and_asset_library_unchanged(self) -> None:
        from intake import footage_tiers

        cases = [
            (4, 3, 0),
            (9, 3, 0),
            (10, 3, 1),
            (35, 3, 3),
            (200, 20, 20),
        ]
        for total, expected_phone, expected_lib in cases:
            # 1) Default asset-library cap (min_best_cap=0) is completely unchanged.
            lib_items = [
                {"assetId": f"LIB-{i:03d}", "mediaType": "image", "capturedDate": f"2026-12-28", "place": "trip-1"}
                for i in range(total)
            ]
            lib_opinions = {
                f"LIB-{i:03d}": {"tier": "特别好", "reason": "光线构图俱佳", "confidence": "high"}
                for i in range(total)
            }
            lib_res = footage_tiers.suggest_tiers(lib_items, model_opinions=lib_opinions)
            lib_best = sum(1 for r in lib_res if r["tier"] == footage_tiers.TIER_BEST)
            self.assertEqual(lib_best, expected_lib, f"asset-lib total={total}")

            # 2) Phone line no longer truncates by 10% cap (Ruling 2: 去掉按比例截断).
            assets = [
                {
                    "localIdentifier": f"PH-{total}-{i:03d}",
                    "creationDate": f"2026-12-28T{10 + i // 60:02d}:{i % 60:02d}:00Z",
                    "modificationDate": f"2026-12-28T{10 + i // 60:02d}:{i % 60:02d}:00Z",
                    "mediaType": "image",
                    "preview_b64": _b64(_make_sharp_jpeg(100 + i)),
                }
                for i in range(total)
            ]
            opinions = {
                a["localIdentifier"]: {"tier": "特别好", "reason": "构图通透好看", "confidence": "high"}
                for a in assets
            }
            launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": assets})
            res = triage_mod.scan_library(
                since="2026-12-28",
                until="2026-12-29",
                limit=max(200, total),
                model_opinions=opinions,
                model_name="gemini-helium-high",
                media_root=self.media_root,
                launcher=launcher,
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: self.fixed_now,
                batch_id=f"batch-p10-cap-{total}",
            )
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["tier_counts"]["特别好"], total, f"phone total={total}")

        # 3) Never promote non-特别好 items: if model rated only 1 of 4, result has 1.
        four_assets = [
            {
                "localIdentifier": f"ONLY1-{i}",
                "creationDate": f"2026-12-28T10:0{i}:00Z",
                "modificationDate": f"2026-12-28T10:0{i}:00Z",
                "mediaType": "image",
                "preview_b64": _b64(_make_sharp_jpeg(20 + i)),
            }
            for i in range(4)
        ]
        launcher_one, _, _ = self._make_launcher({"authorization": "authorized", "assets": four_assets})
        res_one = triage_mod.scan_library(
            since="2026-12-28",
            until="2026-12-29",
            model_opinions={
                "ONLY1-0": {"tier": "特别好", "reason": "唯一一张好片", "confidence": "high"},
                "ONLY1-1": {"tier": "可能有用", "reason": "普通", "confidence": "high"},
                "ONLY1-2": {"tier": "可能有用", "reason": "普通", "confidence": "high"},
                "ONLY1-3": {"tier": "可能有用", "reason": "普通", "confidence": "high"},
            },
            model_name="gemini-helium-high",
            media_root=self.media_root,
            launcher=launcher_one,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-p10-cap-only1",
        )
        self.assertTrue(res_one["ok"], res_one)
        self.assertEqual(res_one["tier_counts"]["特别好"], 1)

    def test_p10_apply_batch_skips_excluded_and_unreadable_albums_same_trip(self) -> None:
        secret_album = "私密不给看相册"
        state = {
            "authorization": "authorized",
            "assets": [
                {
                    "localIdentifier": "ELIG-GOOD",
                    "creationDate": "2026-12-28T10:00:00Z",
                    "modificationDate": "2026-12-28T10:00:00Z",
                    "albumsReadable": True,
                    "albums": ["普通相册"],
                    "preview_b64": _b64(_make_sharp_jpeg(10)),
                },
                {
                    "localIdentifier": "ELIG-CUT",
                    "creationDate": "2026-12-28T10:01:00Z",
                    "modificationDate": "2026-12-28T10:01:00Z",
                    "albumsReadable": True,
                    "albums": [],
                    "preview_b64": _b64(_make_sharp_jpeg(11)),
                },
                {
                    "localIdentifier": "OMIT-EXCL",
                    "creationDate": "2026-12-28T10:02:00Z",
                    "modificationDate": "2026-12-28T10:02:00Z",
                    "albumsReadable": True,
                    "albums": [secret_album],
                    "forceIncludeExcluded": True,
                    "preview_b64": _b64(_make_sharp_jpeg(12)),
                },
                {
                    "localIdentifier": "OMIT-FLAG-ONLY",
                    "creationDate": "2026-12-28T10:03:00Z",
                    "modificationDate": "2026-12-28T10:03:00Z",
                    "albumsReadable": True,
                    "albums": [],
                    "inExcludedAlbum": True,
                    "preview_b64": _b64(_make_sharp_jpeg(13)),
                },
                {
                    "localIdentifier": "OMIT-UNREAD",
                    "creationDate": "2026-12-28T10:04:00Z",
                    "modificationDate": "2026-12-28T10:04:00Z",
                    "albumsReadable": False,
                    "albums": None,
                    "preview_b64": _b64(_make_sharp_jpeg(14)),
                },
            ],
        }
        launcher, state_file, _ = self._make_launcher(state)
        scan_res = triage_mod.scan_library(
            since="2026-12-28",
            until="2026-12-29",
            exclude_albums=[secret_album],
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-p10-omit",
        )
        self.assertTrue(scan_res["ok"], scan_res)
        batch_doc = json.loads(Path(scan_res["batch_file"]).read_text(encoding="utf-8"))
        trip_ids = {it["tripId"] for it in batch_doc["items"]}
        self.assertEqual(len(trip_ids), 1)
        trip_id = next(iter(trip_ids))

        # Only 1 of 2 eligible decided -> still refused with incomplete_decisions.
        r1 = triage_mod.record_decisions(
            "batch-p10-omit",
            {
                "batchId": "batch-p10-omit",
                "submissionId": "1" * 32,
                "decisions": [
                    {
                        "localIdentifier": "ELIG-GOOD",
                        "modificationDate": "2026-12-28T10:00:00Z",
                        "humanTier": "特别好",
                        "reviewMode": "viewed",
                    }
                ],
            },
            media_root=self.media_root,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(r1["ok"], r1)
        app_miss = triage_mod.apply_batch(
            "batch-p10-omit",
            confirm=True,
            trip=trip_id,
            media_root=self.media_root,
            launcher=launcher,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(app_miss["ok"])
        self.assertEqual(app_miss["code"], "incomplete_decisions")
        self.assertEqual(app_miss["missing_ids"], ["ELIG-CUT"])

        # Complete eligible decision -> succeeds even though 3 omitted items have NO decisions.
        r2 = triage_mod.record_decisions(
            "batch-p10-omit",
            {
                "batchId": "batch-p10-omit",
                "submissionId": "2" * 32,
                "decisions": [
                    {
                        "localIdentifier": "ELIG-CUT",
                        "modificationDate": "2026-12-28T10:01:00Z",
                        "humanTier": "建议删",
                        "reviewMode": "viewed",
                    }
                ],
            },
            media_root=self.media_root,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(r2["ok"], r2)
        app_ok = triage_mod.apply_batch(
            "batch-p10-omit",
            confirm=True,
            trip=trip_id,
            media_root=self.media_root,
            launcher=launcher,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(app_ok["ok"], app_ok)
        self.assertEqual(app_ok["omitted_count"], 3)
        self.assertEqual(app_ok["cutExpectedCount"], 1)
        self.assertEqual(app_ok["added_count"], 2)
        self.assertEqual(app_ok["kept_count"], 0)
        blob = json.dumps(app_ok, ensure_ascii=False)
        for forbidden in (secret_album, "OMIT-EXCL", "OMIT-FLAG-ONLY", "OMIT-UNREAD"):
            self.assertNotIn(forbidden, blob)
        persisted_state = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(persisted_state["write_albums"].get("特别好"), ["ELIG-GOOD"])
        self.assertEqual(persisted_state["write_albums"].get("建议删"), ["ELIG-CUT"])

        # All-excluded trip refuses cleanly without touching albums.
        excl_only_state = {
            "authorization": "authorized",
            "assets": [
                {
                    "localIdentifier": "ONLY-EXCL",
                    "creationDate": "2026-12-28T12:00:00Z",
                    "modificationDate": "2026-12-28T12:00:00Z",
                    "albumsReadable": True,
                    "albums": [secret_album],
                    "forceIncludeExcluded": True,
                    "preview_b64": _b64(_make_sharp_jpeg(15)),
                }
            ],
        }
        excl_launcher, _, _ = self._make_launcher(excl_only_state)
        self.assertTrue(triage_mod.scan_library(
            since="2026-12-28",
            until="2026-12-29",
            exclude_albums=[secret_album],
            media_root=self.media_root,
            launcher=excl_launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-p10-all-excl",
        )["ok"])
        app_all_excl = triage_mod.apply_batch(
            "batch-p10-all-excl",
            confirm=True,
            media_root=self.media_root,
            launcher=excl_launcher,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(app_all_excl["ok"])
        self.assertEqual(app_all_excl["code"], "no_packable_items")
        self.assertEqual(app_all_excl["omitted_count"], 1)

    def test_p11_apply_opinions_matches_scan_with_opinions_field_for_field(self) -> None:
        secret_album = "私密不给看"
        state = {
            "authorization": "authorized",
            "assets": [
                {
                    "localIdentifier": "P11-GOOD",
                    "creationDate": "2026-12-28T09:00:00Z",
                    "modificationDate": "2026-12-28T09:00:00Z",
                    "albumsReadable": True,
                    "albums": ["日常"],
                    "preview_b64": _b64(_make_sharp_jpeg(21)),
                },
                {
                    "localIdentifier": "P11-CUT",
                    "creationDate": "2026-12-28T09:01:00Z",
                    "modificationDate": "2026-12-28T09:01:00Z",
                    "albumsReadable": True,
                    "albums": ["日常"],
                    "preview_b64": _b64(_make_sharp_jpeg(22)),
                },
                {
                    "localIdentifier": "P11-SMALL",
                    "creationDate": "2026-12-28T09:02:00Z",
                    "modificationDate": "2026-12-28T09:02:00Z",
                    "albumsReadable": True,
                    "albums": [],
                    "preview_b64": _b64(_make_sharp_jpeg(23, size=(600, 450))),
                },
                {
                    "localIdentifier": "P11-SCREENSHOT",
                    "creationDate": "2026-12-28T09:03:00Z",
                    "modificationDate": "2026-12-28T09:03:00Z",
                    "isScreenshot": True,
                    "albumsReadable": True,
                    "albums": [],
                    "preview_b64": _b64(_make_sharp_jpeg(24)),
                },
                {
                    "localIdentifier": "P11-EXCL",
                    "creationDate": "2026-12-28T09:04:00Z",
                    "modificationDate": "2026-12-28T09:04:00Z",
                    "albumsReadable": True,
                    "albums": [secret_album],
                    "forceIncludeExcluded": True,
                    "preview_b64": _b64(_make_sharp_jpeg(25)),
                },
            ],
        }
        opinions = {
            "P11-GOOD": {"picture": "跑道旁系鞋带", "tier": "特别好", "score": 92, "reason": "光线好构图稳", "uncertain": False},
            "P11-CUT": {"flaw": "糊", "tier": "建议删", "score": 18, "reason": "手抖模糊了", "uncertain": False},
            "P11-SMALL": {"tier": "建议删", "score": 25, "reason": "有点模糊", "uncertain": True},
            "P11-EXCL": {"tier": "特别好", "score": 99, "reason": "不能用这条", "uncertain": False},
        }
        launcher, _, _ = self._make_launcher(state)

        # 1) Direct scan WITH opinions (reference).
        direct = triage_mod.scan_library(
            since="2026-12-28",
            until="2026-12-29",
            exclude_albums=[secret_album],
            model_opinions=opinions,
            model_name="gemini-helium-high",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-p11-direct",
        )
        self.assertTrue(direct["ok"], direct)
        direct_batch = json.loads(Path(direct["batch_file"]).read_text(encoding="utf-8"))

        # 2) Scan WITHOUT opinions, then write viewing/opinions.json + id-map.json and apply_opinions.
        initial = triage_mod.scan_library(
            since="2026-12-28",
            until="2026-12-29",
            exclude_albums=[secret_album],
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-p11-apply",
        )
        self.assertTrue(initial["ok"], initial)
        batch_dir = Path(initial["batch_dir"])
        raw_items_path = batch_dir / "raw-items.json"
        self.assertTrue(raw_items_path.is_file())
        self.assertEqual(raw_items_path.stat().st_mode & 0o777, 0o600)

        viewing_dir = batch_dir / "viewing"
        viewing_dir.mkdir(mode=0o700)
        (viewing_dir / "opinions.json").write_text(json.dumps(opinions, ensure_ascii=False), encoding="utf-8")
        (viewing_dir / "id-map.json").write_text(
            json.dumps({"account": 4, "modelName": "gemini-helium-high", "main": {}, "similarity": {}}),
            encoding="utf-8",
        )

        applied = triage_mod.apply_opinions("batch-p11-apply", media_root=self.media_root)
        self.assertTrue(applied["ok"], applied)
        self.assertEqual(applied["model_name"], "gemini-helium-high")
        self.assertEqual(applied["tier_counts"], direct["tier_counts"])

        applied_batch = json.loads(Path(applied["batch_file"]).read_text(encoding="utf-8"))
        pictures = {it["localIdentifier"]: it["picture"] for it in applied_batch["items"]}
        self.assertEqual(pictures["P11-GOOD"], "跑道旁系鞋带")
        self.assertEqual(pictures["P11-CUT"], "")
        self.assertEqual(next(it["flaw"] for it in applied_batch["items"] if it["localIdentifier"] == "P11-CUT"), "糊")
        self.assertEqual(applied_batch["judgePromptVersion"], "")
        self.assertEqual(applied_batch["judgeRulesSha256"], "")
        # Normalize only batch_id for full field-for-field equality.
        direct_norm = dict(direct_batch)
        applied_norm = dict(applied_batch)
        direct_norm.pop("batch_id")
        applied_norm.pop("batch_id")
        self.assertEqual(applied_norm, direct_norm)

        run = {
            "batchId": "batch-p11-apply", "promptVersion": "v1.1",
            "rules": [], "rulesSha256": triage_mod.stable_json_hash([]),
        }
        (viewing_dir / "run.json").write_text(json.dumps(run), encoding="utf-8")
        mapping_path = viewing_dir / "id-map.json"
        mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
        mapping["runSha256"] = triage_mod.stable_json_hash(run)
        mapping["opinionsSha256"] = triage_mod.stable_json_hash(opinions)
        mapping_path.write_text(json.dumps(mapping), encoding="utf-8")
        current = triage_mod.apply_opinions("batch-p11-apply", media_root=self.media_root)
        self.assertTrue(current["ok"], current)
        saved = Path(current["batch_file"]).read_bytes()
        self.assertEqual(json.loads(saved)["judgePromptVersion"], "v1.1")
        self.assertEqual(json.loads(saved)["judgeRulesSha256"], run["rulesSha256"])
        opinions["P11-GOOD"]["picture"] = "过期意见"
        (viewing_dir / "opinions.json").write_text(json.dumps(opinions), encoding="utf-8")
        late = triage_mod.apply_opinions("batch-p11-apply", media_root=self.media_root)
        self.assertEqual(late["code"], "model_opinions_unreadable")
        self.assertEqual(Path(current["batch_file"]).read_bytes(), saved)

    def test_flaw_group_rescue(self) -> None:
        for other in ("可能有用", "建议删"):
            items = [{"localIdentifier": lid, "suggestedTier": tier, "flaw": flaw,
                      "unsure": False, "detail": "原理由"} for lid, tier, flaw in (
                          ("a", "建议删", "闭眼"), ("b", other, "无" if other == "可能有用" else "没拍到人"),
                          ("c", "建议删", "没拍到人"))]
            with patch.object(triage_mod, "find_similarity_groups", return_value=[("a", "b")]):
                triage_mod._ensure_group_keeps_one(items, {})
            if other == "可能有用":
                self.assertEqual(items[0]["suggestedTier"], "建议删")
                self.assertFalse(items[0]["unsure"])
                self.assertEqual(items[1]["suggestedTier"], "可能有用")
                self.assertTrue(all(it["detail"] == "原理由" for it in items))
            else:
                # Without AI similarity facts, local fallback rescues one in ("a", "b"); solo "c" stays cut.
                self.assertEqual(items[0]["suggestedTier"], "可能有用")
                self.assertFalse(items[0]["unsure"])
                self.assertEqual(items[1]["suggestedTier"], "建议删")
                self.assertEqual(items[1]["detail"], "原理由")
            # Solo item "c" was rated cut by AI -> stays cut (Ruling 4: singleton keeps AI's own tier).
            self.assertFalse(items[2]["unsure"])
            self.assertEqual(items[2]["suggestedTier"], "建议删")
            self.assertEqual(items[2]["detail"], "原理由")

    def test_old_batch_picture_default_is_read_only(self) -> None:
        batch_dir = self.media_root / "legacy"
        batch_dir.mkdir(parents=True)
        path = batch_dir / "batch.json"
        original = json.dumps({
            "schema_version": triage_mod.BATCH_SCHEMA_VERSION,
            "batch_id": "legacy",
            "items": [{"localIdentifier": "old"}],
        })
        path.write_text(original, encoding="utf-8")
        batch, error = triage_mod._load_batch_file(batch_dir)
        self.assertIsNone(error)
        self.assertEqual(batch["items"][0]["flaw"], "")
        self.assertEqual(batch["items"][0]["picture"], "")
        self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_p11_apply_opinions_refuses_sent_or_decided_or_corrupt(self) -> None:
        state = {
            "authorization": "authorized",
            "assets": [
                {
                    "localIdentifier": "P11-GUARD",
                    "creationDate": "2026-12-28T10:00:00Z",
                    "modificationDate": "2026-12-28T10:00:00Z",
                    "albumsReadable": True,
                    "albums": ["日常"],
                    "preview_b64": _b64(_make_sharp_jpeg(31)),
                }
            ],
        }
        launcher, _, _ = self._make_launcher(state)
        scan_res = triage_mod.scan_library(
            since="2026-12-28",
            until="2026-12-29",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-p11-guard",
        )
        self.assertTrue(scan_res["ok"], scan_res)
        batch_dir = Path(scan_res["batch_dir"])
        batch_file = Path(scan_res["batch_file"])
        orig_text = batch_file.read_text(encoding="utf-8")

        # Missing opinions.json -> refused.
        miss_op = triage_mod.apply_opinions("batch-p11-guard", media_root=self.media_root)
        self.assertFalse(miss_op["ok"])
        self.assertEqual(miss_op["code"], "model_opinions_unreadable")
        self.assertEqual(batch_file.read_text(encoding="utf-8"), orig_text)

        # Write valid opinions, then corrupt id-map.json -> refused.
        viewing_dir = batch_dir / "viewing"
        viewing_dir.mkdir(mode=0o700)
        (viewing_dir / "opinions.json").write_text(
            json.dumps({"P11-GUARD": {"tier": "特别好", "score": 90, "reason": "很好"}}),
            encoding="utf-8",
        )
        (viewing_dir / "id-map.json").write_text("{bad-json", encoding="utf-8")
        bad_map = triage_mod.apply_opinions("batch-p11-guard", media_root=self.media_root)
        self.assertFalse(bad_map["ok"])
        self.assertEqual(bad_map["code"], "model_opinions_unreadable")
        (viewing_dir / "id-map.json").unlink()

        # Corrupt raw-items.json -> refused.
        raw_path = batch_dir / "raw-items.json"
        raw_backup = raw_path.read_text(encoding="utf-8")
        raw_path.write_text("{bad", encoding="utf-8")
        bad_raw = triage_mod.apply_opinions("batch-p11-guard", media_root=self.media_root)
        self.assertFalse(bad_raw["ok"])
        self.assertEqual(bad_raw["code"], "raw_items_unreadable")
        raw_path.write_text(raw_backup, encoding="utf-8")

        # Sent transfer record -> refused.
        transfer_batches = self.media_root / ".desk-state" / "phone-transfers" / "batches"
        transfer_batches.mkdir(parents=True, mode=0o700)
        sent_bid = "a" * 32
        sent_path = transfer_batches / f"{sent_bid}.json"
        sent_path.write_text(
            json.dumps({
                "schemaVersion": 1,
                "batchId": sent_bid,
                "triageBatchId": "batch-p11-guard",
                "tripId": "trip-2026-12-28-01",
                "accountKey": "t1:u1",
                "digest": "0" * 64,
                "state": "sent",
                "pending": None,
                "sentReceipt": {"batchId": sent_bid, "revision": 1},
                "resultReceipts": {},
            }),
            encoding="utf-8",
        )
        sent_refused = triage_mod.apply_opinions("batch-p11-guard", media_root=self.media_root)
        self.assertFalse(sent_refused["ok"])
        self.assertEqual(sent_refused["code"], "batch_already_sent")
        self.assertEqual(batch_file.read_text(encoding="utf-8"), orig_text)
        sent_path.unlink()

        # Existing human decision -> refused.
        rec = triage_mod.record_decisions(
            "batch-p11-guard",
            {
                "batchId": "batch-p11-guard",
                "submissionId": "b" * 32,
                "decisions": [
                    {
                        "localIdentifier": "P11-GUARD",
                        "modificationDate": "2026-12-28T10:00:00Z",
                        "humanTier": "特别好",
                        "reviewMode": "viewed",
                    }
                ],
            },
            media_root=self.media_root,
            now_fn=lambda: self.fixed_now,
        )
        self.assertTrue(rec["ok"], rec)
        dec_refused = triage_mod.apply_opinions("batch-p11-guard", media_root=self.media_root)
        self.assertFalse(dec_refused["ok"])
        self.assertEqual(dec_refused["code"], "batch_has_decisions")
        self.assertEqual(batch_file.read_text(encoding="utf-8"), orig_text)

    def test_p12_recheck_inconsistent_and_local_dark_accidental_protected(self) -> None:
        # Local dark + accidental stay 建议删 even if model says 特别好; inconsistent recheck keeps first reason.
        dark_img = Image.new("RGB", (1080, 810), (2, 2, 2))
        dark_buf = io.BytesIO()
        dark_img.save(dark_buf, format="JPEG", quality=85)
        assets = [
            {
                "localIdentifier": "P12-LOCAL-DARK",
                "creationDate": "2026-12-28T10:00:00Z",
                "modificationDate": "2026-12-28T10:00:00Z",
                "mediaType": "image",
                "preview_b64": _b64(dark_buf.getvalue()),
            },
            {
                "localIdentifier": "P12-LOCAL-ACC",
                "creationDate": "2026-12-28T10:01:00Z",
                "modificationDate": "2026-12-28T10:01:00Z",
                "mediaType": "image",
                "preview_b64": _b64(_make_sharp_jpeg(71)),
            },
            {
                "localIdentifier": "P12-CUT-KEEP",
                "creationDate": "2026-12-28T10:02:00Z",
                "modificationDate": "2026-12-28T10:02:00Z",
                "mediaType": "image",
                "preview_b64": _b64(_make_sharp_jpeg(72)),
            },
            {
                "localIdentifier": "P12-DIST-KEEP",
                "creationDate": "2026-12-28T10:03:00Z",
                "modificationDate": "2026-12-28T10:03:00Z",
                "mediaType": "image",
                "burstIdentifier": "B-P12-DIST",
                "preview_b64": _b64(_make_sharp_jpeg(73)),
            },
            {
                "localIdentifier": "P12-DIST-OTHER",
                "creationDate": "2026-12-28T10:03:01Z",
                "modificationDate": "2026-12-28T10:03:01Z",
                "mediaType": "image",
                "burstIdentifier": "B-P12-DIST",
                "preview_b64": _b64(_make_sharp_jpeg(74)),
            },
        ]
        launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": assets})
        scan_res = triage_mod.scan_library(
            since="2026-12-28",
            until="2026-12-29",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-p12-triage",
        )
        self.assertTrue(scan_res["ok"], scan_res)
        bdir = Path(scan_res["batch_dir"])

        # Mark P12-LOCAL-ACC as accidental in raw-items.json (local rule output).
        raw_path = bdir / "raw-items.json"
        raw_doc = json.loads(raw_path.read_text(encoding="utf-8"))
        for entry in raw_doc["items"]:
            if entry["localIdentifier"] == "P12-LOCAL-ACC":
                entry["isAccidental"] = True
        # Note: footage_tiers checks defect via probe or explicit raw fields; verify via direct _build_batch_payload test too.
        opinions = {
            "P12-LOCAL-DARK": {
                "tier": "特别好",
                "score": 95,
                "reason": "模型误评夜景好看",
                "uncertain": False,
                "firstPass": {"tier": "特别好", "reason": "模型误评夜景好看"},
                "secondPass": {"tier": "可能有用", "reason": "一般"},
            },
            "P12-LOCAL-ACC": {
                "tier": "特别好",
                "score": 90,
                "reason": "模型误评构图好看",
                "uncertain": False,
            },
            "P12-CUT-KEEP": {
                "tier": "建议删",
                "score": 30,
                "reason": "第一遍嫌糊",
                "uncertain": False,
                "recheckConsistent": False,
                "firstPass": {"tier": "建议删", "score": 30, "reason": "第一遍嫌糊", "uncertain": False},
                "secondPass": {"tier": "可能有用", "score": 72, "reason": "第二遍觉得还行", "uncertain": False},
            },
            # Real distractor: no recheckConsistent key, eyes changed from 有人闭眼 to 看不清 -> must NOT be mutated!
            "P12-DIST-KEEP": {
                "tier": "可能有用",
                "score": 70,
                "reason": "陪衬原理由",
                "uncertain": False,
                "eyes": "有人闭眼",
                "action": "A",
                "sure": True,
                "firstPass": {"tier": "可能有用", "reason": "陪衬原理由", "eyes": "有人闭眼", "action": "A", "sure": True},
                "secondPass": {"tier": "可能有用", "reason": "二遍", "eyes": "看不清", "action": "A", "sure": True},
            },
            "P12-DIST-OTHER": {
                "tier": "可能有用",
                "score": 75,
                "reason": "另一张",
                "uncertain": False,
                "eyes": "都睁眼",
                "action": "B",
                "sure": True,
            },
        }
        viewing_dir = bdir / "viewing"
        viewing_dir.mkdir(parents=True, mode=0o700)
        (viewing_dir / "opinions.json").write_text(json.dumps(opinions, ensure_ascii=False), encoding="utf-8")

        applied = triage_mod.apply_opinions("batch-p12-triage", media_root=self.media_root)
        self.assertTrue(applied["ok"], applied)
        self.assertEqual(applied["recheck_inconsistent_count"], 1)
        self.assertEqual(applied["recheck_consistent_count"], 0)
        batch = json.loads((bdir / "batch.json").read_text(encoding="utf-8"))
        by_id = {it["localIdentifier"]: it for it in batch["items"]}

        # Local dark stays 建议删 even when model says 特别好.
        self.assertEqual(by_id["P12-LOCAL-DARK"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["P12-LOCAL-DARK"]["reasonCode"], "dark")

        # Inconsistent recheck becomes 可能有用 + unsure=True with first pass reason.
        self.assertEqual(by_id["P12-CUT-KEEP"]["suggestedTier"], "可能有用")
        self.assertIs(by_id["P12-CUT-KEEP"]["unsure"], True)
        self.assertEqual(by_id["P12-CUT-KEEP"]["detail"], "第一遍嫌糊")

        # Real distractor untouched (unsure remains False).
        self.assertEqual(by_id["P12-DIST-KEEP"]["suggestedTier"], "可能有用")
        self.assertIs(by_id["P12-DIST-KEEP"]["unsure"], False)

        # Verify local accidental cannot be turned into 留 by model opinions in footage_tiers.
        from intake import footage_tiers
        acc_res = footage_tiers.suggest_tiers(
            [{"assetId": "ACC-1", "mediaType": "image", "capturedDate": "2026-12-28", "place": "trip-1", "isAccidental": True}],
            model_opinions={"ACC-1": {"tier": "特别好", "reason": "模型误评", "confidence": "high"}},
        )
        self.assertEqual(acc_res[0]["tier"], "建议删")
        self.assertEqual(acc_res[0]["reasonCode"], "accidental")

    def test_p13_exclude_ids_file_permissions_cleanup_and_outdated_helper(self) -> None:
        sharp = base64.b64encode(_make_sharp_jpeg()).decode("ascii")
        assets = [
            {
                "localIdentifier": f"P13-ID-{i:03d}",
                "creationDate": f"2026-12-28T10:00:{i:02d}+08:00",
                "modificationDate": f"2026-12-28T10:00:{i:02d}+08:00",
                "preview_b64": sharp,
            }
            for i in range(4)
        ]
        base_launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": assets})

        captured: dict[str, Any] = {}

        def _inspect_launcher(app_path: Path, helper_args: list[str], result_path: Path, timeout: int | None = None) -> int:
            idx = helper_args.index("--exclude-ids-file")
            ex_path = Path(helper_args[idx + 1])
            captured["path"] = ex_path
            captured["parent_mode"] = ex_path.parent.stat().st_mode & 0o777
            captured["file_mode"] = ex_path.stat().st_mode & 0o777
            captured["ids"] = json.loads(ex_path.read_text(encoding="utf-8"))["ids"]
            return base_launcher(app_path, helper_args, result_path, timeout)

        # 1) Already-seen IDs passed in 0600 file inside 0700 dir, deleted afterwards, never in batch.json.
        res = triage_mod.scan_library(
            since="2026-12-28T00:00:00+08:00",
            until="2026-12-28T23:59:59+08:00",
            limit=2,
            exclude_local_ids={"P13-ID-000", "P13-ID-001"},
            media_root=self.media_root,
            launcher=_inspect_launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            batch_id="batch-p13-seen",
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(captured["parent_mode"], 0o700)
        self.assertEqual(captured["file_mode"], 0o600)
        self.assertEqual(captured["ids"], ["P13-ID-000", "P13-ID-001"])
        self.assertFalse(captured["path"].exists())
        self.assertEqual(res["total_count"], 2)
        self.assertEqual(res["already_sent_count"], 2)
        # Exactly 2 unseen left -> helper reports truncated=False even though len == limit.
        self.assertIs(res["truncated"], False)
        batch_text = (self.media_root / ".desk-state" / "photos-triage" / "batch-p13-seen" / "batch.json").read_text(encoding="utf-8")
        self.assertNotIn("P13-ID-000", batch_text)
        self.assertNotIn("P13-ID-001", batch_text)

        # 2) Empty exclude_local_ids still passes --exclude-ids-file so old helper is detected on run 1.
        captured.clear()
        res_empty = triage_mod.scan_library(
            since="2026-12-28T00:00:00+08:00",
            until="2026-12-28T23:59:59+08:00",
            limit=2,
            exclude_local_ids=set(),
            media_root=self.media_root,
            launcher=_inspect_launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            batch_id="batch-p13-empty-ids",
        )
        self.assertTrue(res_empty["ok"], res_empty)
        self.assertEqual(captured["ids"], [])
        self.assertFalse(captured["path"].exists())
        self.assertIs(res_empty["truncated"], True)

        # 3) Old helper rejecting --exclude-ids-file reports helper_outdated with recompile hint.
        def _old_reject_launcher(app_path: Path, helper_args: list[str], result_path: Path, timeout: int | None = None) -> int:
            captured["reject_path"] = Path(helper_args[helper_args.index("--exclude-ids-file") + 1])
            result_path.write_text(json.dumps({
                "ok": False,
                "code": "invalid_argument",
                "message": "unknown argument: --exclude-ids-file",
            }), encoding="utf-8")
            return 2

        res_old_reject = triage_mod.scan_library(
            since="2026-12-28T00:00:00+08:00",
            until="2026-12-28T23:59:59+08:00",
            exclude_local_ids={"P13-ID-000"},
            media_root=self.media_root,
            launcher=_old_reject_launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            batch_id="batch-p13-old-reject",
        )
        self.assertFalse(res_old_reject["ok"])
        self.assertEqual(res_old_reject["code"], "helper_outdated")
        self.assertIn("重新编译", res_old_reject["message"])
        self.assertFalse(captured["reject_path"].exists())

        # 4) Old helper omitting truncated reports helper_outdated.
        def _old_no_truncated_launcher(app_path: Path, helper_args: list[str], result_path: Path, timeout: int | None = None) -> int:
            result_path.write_text(json.dumps({
                "ok": True,
                "authorization": "authorized",
                "items": [],
            }), encoding="utf-8")
            return 0

        res_old_trunc = triage_mod.scan_library(
            since="2026-12-28T00:00:00+08:00",
            until="2026-12-28T23:59:59+08:00",
            exclude_local_ids=set(),
            media_root=self.media_root,
            launcher=_old_no_truncated_launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            batch_id="batch-p13-old-notrunc",
        )
        self.assertFalse(res_old_trunc["ok"])
        self.assertEqual(res_old_trunc["code"], "helper_outdated")

        # 5) Non-bool truncated reports helper_result_unreadable.
        def _bad_trunc_launcher(app_path: Path, helper_args: list[str], result_path: Path, timeout: int | None = None) -> int:
            result_path.write_text(json.dumps({
                "ok": True,
                "authorization": "authorized",
                "truncated": "yes",
                "items": [],
            }), encoding="utf-8")
            return 0

        res_bad_trunc = triage_mod.scan_library(
            since="2026-12-28T00:00:00+08:00",
            until="2026-12-28T23:59:59+08:00",
            exclude_local_ids=set(),
            media_root=self.media_root,
            launcher=_bad_trunc_launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            batch_id="batch-p13-bad-trunc",
        )
        self.assertFalse(res_bad_trunc["ok"])
        self.assertEqual(res_bad_trunc["code"], "helper_result_unreadable")

        # 6) Helper returning invalid_exclude_ids_file fails loudly instead of treating as empty.
        def _bad_ids_file_launcher(app_path: Path, helper_args: list[str], result_path: Path, timeout: int | None = None) -> int:
            result_path.write_text(json.dumps({
                "ok": False,
                "authorization": "authorized",
                "code": "invalid_exclude_ids_file",
                "message": "failed to read exclude-ids-file",
            }), encoding="utf-8")
            return 1

        res_bad_ids = triage_mod.scan_library(
            since="2026-12-28T00:00:00+08:00",
            until="2026-12-28T23:59:59+08:00",
            exclude_local_ids={"P13-ID-000"},
            media_root=self.media_root,
            launcher=_bad_ids_file_launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            batch_id="batch-p13-bad-ids-file",
        )
        self.assertFalse(res_bad_ids["ok"])
        self.assertEqual(res_bad_ids["code"], "invalid_exclude_ids_file")

        # 7) Mid-export no_space returns truncated=True and cleans up partial batch dir.
        space_assets = [dict(a) for a in assets]
        space_assets[1]["previewStopCode"] = "no_space"
        space_launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": space_assets})
        res_space = triage_mod.scan_library(
            since="2026-12-28T00:00:00+08:00",
            until="2026-12-28T23:59:59+08:00",
            exclude_local_ids=set(),
            media_root=self.media_root,
            launcher=space_launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            batch_id="batch-p13-nospace",
        )
        self.assertFalse(res_space["ok"])
        self.assertEqual(res_space["code"], "no_space")
        self.assertIs(res_space["truncated"], True)
        self.assertFalse((self.media_root / ".desk-state" / "photos-triage" / "batch-p13-nospace").exists())

    def _make_raw_segments(self, counts: list[tuple[int, bool]]) -> list[dict[str, Any]]:
        """Build synthetic items across distinct days; each tuple is (count, is_screenshot)."""
        items: list[dict[str, Any]] = []
        base_day = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        seq = 0
        for day_idx, (count, is_shot) in enumerate(counts):
            day_dt = base_day + timedelta(days=day_idx)
            for j in range(count):
                seq += 1
                ts = (day_dt + timedelta(seconds=j)).isoformat()
                items.append({
                    "localIdentifier": f"P14-{'S' if is_shot else 'P'}-{day_idx:02d}-{j:03d}",
                    "creationDate": ts,
                    "modificationDate": ts,
                    "mediaType": "image",
                    "isScreenshot": is_shot,
                })
        return items

    def test_p14_trip_merging_real_counts_large_kept_and_tail_absorbed(self) -> None:
        # 1) Real-world fragmented sequence with 7 screenshots -> 1 merged trip of 52 non-screenshots.
        real_counts = [
            (4, False), (1, False), (11, False), (1, False), (2, False),
            (10, False), (1, False), (7, True), (2, False), (1, False),
            (10, False), (5, False), (1, False), (3, False),
        ]
        real_items = self._make_raw_segments(real_counts)
        trips, by_asset = triage_mod._group_trips(real_items)
        self.assertEqual(len(trips), 1)
        self.assertEqual(len(trips[0]["asset_ids"]), 52)
        self.assertEqual(len(by_asset), 52)
        for it in real_items:
            if it["isScreenshot"]:
                self.assertNotIn(it["localIdentifier"], by_asset)
            else:
                self.assertEqual(by_asset[it["localIdentifier"]], trips[0]["trip_id"])

        # 2) One large 112-item trip followed by small fragments totaling 25 (>=20) -> 2 trips: 112 (unsplit) and 25.
        big_then_small = self._make_raw_segments([
            (112, False), (1, False), (2, False), (1, False), (2, False),
            (10, False), (2, False), (1, False), (6, False),
        ])
        trips_bs, _ = triage_mod._group_trips(big_then_small)
        self.assertEqual([len(t["asset_ids"]) for t in trips_bs], [112, 25])

        # 3) Tail smaller than 20 (5 items) merges back into previous trip.
        tail_5 = self._make_raw_segments([(70, False), (2, False), (3, False)])
        trips_t5, _ = triage_mod._group_trips(tail_5)
        self.assertEqual([len(t["asset_ids"]) for t in trips_t5], [75])

        # 4) Single tiny trip stays untouched.
        single_tiny = self._make_raw_segments([(5, False)])
        trips_tiny, _ = triage_mod._group_trips(single_tiny)
        self.assertEqual([len(t["asset_ids"]) for t in trips_tiny], [5])

        # 5) Undated items attach to the last dated trip without wiping its date range.
        with_undated = self._make_raw_segments([(30, False), (35, False), (20, False)])
        with_undated.append({"localIdentifier": "P14-UNDATED-1", "mediaType": "image", "isScreenshot": False})
        trips_u, by_asset_u = triage_mod._group_trips(with_undated)
        self.assertEqual([len(t["asset_ids"]) for t in trips_u], [65, 21])
        self.assertEqual(by_asset_u["P14-UNDATED-1"], trips_u[-1]["trip_id"])
        self.assertIsNotNone(trips_u[-1]["captured_at_start"])
        self.assertIsNotNone(trips_u[-1]["captured_at_end"])

        # 6) All-undated items still produce a single undated trip with deterministic member-based ID.
        only_undated = [
            {"localIdentifier": "U-1", "mediaType": "image", "isScreenshot": False},
            {"localIdentifier": "U-2", "mediaType": "image", "isScreenshot": False},
        ]
        trips_only_u, _ = triage_mod._group_trips(only_undated)
        self.assertEqual(len(trips_only_u), 1)
        self.assertEqual(trips_only_u[0]["kind"], "undated")
        trips_only_u_rev, _ = triage_mod._group_trips(list(reversed(only_undated)))
        self.assertEqual(trips_only_u[0]["trip_id"], trips_only_u_rev[0]["trip_id"])

    def test_p14_trip_id_member_stable_across_order_and_apply_opinions(self) -> None:
        raw_items = self._make_raw_segments([(4, False), (10, False), (3, False)])
        trips_a, _ = triage_mod._group_trips(raw_items)
        trips_b, _ = triage_mod._group_trips(list(reversed(raw_items)))
        self.assertEqual(len(trips_a), 1)
        self.assertEqual(trips_a[0]["trip_id"], trips_b[0]["trip_id"])

        # Apply opinions on a scanned batch: tripId stays identical before and after.
        assets = []
        base_dt = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        for day_offset, cnt in ((0, 3), (2, 4), (4, 2)):
            for j in range(cnt):
                ts = (base_dt + timedelta(days=day_offset, seconds=j)).isoformat()
                assets.append({
                    "localIdentifier": f"P14-OP-{day_offset}-{j}",
                    "creationDate": ts,
                    "modificationDate": ts,
                    "preview_b64": _b64(_make_sharp_jpeg(day_offset * 10 + j, (960, 720))),
                })
        launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": assets})
        scan = triage_mod.scan_library(
            since="2026-12-19",
            until="2026-12-26",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-p14-stable",
        )
        self.assertTrue(scan["ok"], scan)
        batch_before = json.loads(Path(scan["batch_file"]).read_text(encoding="utf-8"))
        trip_id_before = batch_before["trips"][0]["trip_id"]
        map_before = {it["localIdentifier"]: it["tripId"] for it in batch_before["items"]}

        view_dir = Path(scan["batch_dir"]) / "viewing"
        view_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        opinions = {
            a["localIdentifier"]: {"tier": "可能有用", "reason": "还不错", "score": 65, "uncertain": False}
            for a in assets
        }
        (view_dir / "opinions.json").write_text(
            json.dumps(opinions, ensure_ascii=False),
            encoding="utf-8",
        )
        (view_dir / "id-map.json").write_text(
            json.dumps({"account": 4, "modelName": "gemini-helium-high", "main": {}, "similarity": {}}),
            encoding="utf-8",
        )
        applied = triage_mod.apply_opinions("batch-p14-stable", media_root=self.media_root)
        self.assertTrue(applied["ok"], applied)
        batch_after = json.loads(Path(scan["batch_file"]).read_text(encoding="utf-8"))
        self.assertEqual(batch_after["trips"][0]["trip_id"], trip_id_before)
        self.assertEqual({it["localIdentifier"]: it["tripId"] for it in batch_after["items"]}, map_before)

    def test_p14_truncation_defers_only_last_raw_segment_before_merging(self) -> None:
        # Three small raw segments across 3 days (20 + 20 + 10 = 50 < 60).
        # If merging happened before deferring, the whole 50-item trip would be deferred!
        assets = []
        base_dt = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        seg_specs = [(0, 20), (2, 20), (4, 10)]
        for day_offset, cnt in seg_specs:
            for j in range(cnt):
                ts = (base_dt + timedelta(days=day_offset, seconds=j)).isoformat()
                assets.append({
                    "localIdentifier": f"P14-TR-{day_offset}-{j:02d}",
                    "creationDate": ts,
                    "modificationDate": ts,
                    "preview_b64": _b64(_make_sharp_jpeg(day_offset * 10 + j, (960, 720))),
                })

        def _trunc_launcher(app_path: Path, helper_args: list[str], result_path: Path, timeout: int | None = None) -> int:
            dest = Path(helper_args[helper_args.index("--dest") + 1])
            out_items = []
            for idx, a in enumerate(assets, start=1):
                fname = f"preview_{idx:04d}.jpg"
                (dest / fname).write_bytes(base64.b64decode(a["preview_b64"]))
                out_items.append({
                    "localIdentifier": a["localIdentifier"],
                    "creationDate": a["creationDate"],
                    "modificationDate": a["modificationDate"],
                    "mediaType": "image",
                    "isScreenshot": False,
                    "albumsReadable": True,
                    "albums": [],
                    "previewWidth": 960,
                    "previewHeight": 720,
                    "ok": True,
                    "code": "ok",
                    "previewFilename": fname,
                })
            result_path.write_text(
                json.dumps({
                    "ok": True,
                    "authorization": "authorized",
                    "truncated": True,
                    "items": out_items,
                }),
                encoding="utf-8",
            )
            return 0

        res = triage_mod.scan_library(
            since="2026-12-19",
            until="2026-12-26",
            media_root=self.media_root,
            launcher=_trunc_launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-p14-trunc",
        )
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["truncated"])
        self.assertEqual(res["deferred_count"], 10)
        self.assertEqual(res["total_count"], 40)
        self.assertEqual(res["trip_count"], 1)

    def test_p14_similarity_group_respects_burst_window_after_merge(self) -> None:
        # Two visually identical images 1 hour apart merged into the same tripId must NOT share a similarity group.
        t0 = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        t1 = t0 + timedelta(hours=1)
        items = [
            {
                "localIdentifier": "SIM-A",
                "tripId": "trip-merged-same",
                "isScreenshot": False,
                "mediaType": "image",
                "creationDate": t0.isoformat(),
            },
            {
                "localIdentifier": "SIM-B",
                "tripId": "trip-merged-same",
                "isScreenshot": False,
                "mediaType": "image",
                "creationDate": t1.isoformat(),
            },
        ]
        probes = {
            "SIM-A": {"dhash": 0},
            "SIM-B": {"dhash": 0},
        }
        self.assertEqual(triage_mod.find_similarity_groups(items, probes), [])
        # Control: within 10s window they DO group together.
        items[1]["creationDate"] = (t0 + timedelta(seconds=5)).isoformat()
        self.assertEqual(triage_mod.find_similarity_groups(items, probes), [["SIM-A", "SIM-B"]])

    def test_unit_b_folder_batch_source_kind_apply_rejected_and_opinions_hash_guard(self) -> None:
        from intake import photos_folder

        folder = self.tmp_dir / "src_folder"
        folder.mkdir()
        src_img = folder / "day1.jpg"
        src_img.write_bytes(_make_sharp_jpeg(31, (960, 720)))

        scan = photos_folder.scan_photo_folder(
            folder,
            title="雪山试拍",
            media_root=self.media_root,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-folder-b1",
        )
        self.assertTrue(scan["ok"], scan)
        self.assertEqual(scan["sourceKind"], triage_mod.SOURCE_KIND_FOLDER)

        batch_dir = Path(scan["batch_dir"])
        batch_doc = json.loads(Path(scan["batch_file"]).read_text(encoding="utf-8"))
        self.assertEqual(batch_doc["sourceKind"], triage_mod.SOURCE_KIND_FOLDER)
        self.assertEqual(batch_doc["title"], "雪山试拍")
        lid = batch_doc["items"][0]["localIdentifier"]
        self.assertTrue(triage_mod.is_folder_local_id(lid))

        # apply_batch MUST reject folder batches with folder_batch_no_album without launching helper.
        launcher_called = {"n": 0}

        def _forbid_launcher(*_args: Any, **_kwargs: Any) -> int:
            launcher_called["n"] += 1
            return 0

        app_res = triage_mod.apply_batch(
            "batch-folder-b1",
            confirm=True,
            media_root=self.media_root,
            launcher=_forbid_launcher,
            now_fn=lambda: self.fixed_now,
        )
        self.assertFalse(app_res["ok"])
        self.assertEqual(app_res["code"], "folder_batch_no_album")
        self.assertEqual(launcher_called["n"], 0)

        # Legacy batch without sourceKind defaults to icloud_photos when loaded.
        legacy_dir = triage_mod._triage_root(self.media_root) / "batch-legacy-no-kind"
        legacy_dir.mkdir(parents=True, mode=0o700)
        legacy_doc = {
            "schema_version": triage_mod.BATCH_SCHEMA_VERSION,
            "batch_id": "batch-legacy-no-kind",
            "items": [],
        }
        (legacy_dir / "batch.json").write_text(json.dumps(legacy_doc), encoding="utf-8")
        loaded_legacy, legacy_err = triage_mod._load_batch_file(legacy_dir)
        self.assertIsNone(legacy_err)
        assert loaded_legacy is not None
        self.assertEqual(loaded_legacy["sourceKind"], triage_mod.SOURCE_KIND_ICLOUD)

        # apply_opinions succeeds when original file unchanged and preserves sourceKind/title/sourcePaths.
        viewing_dir = batch_dir / "viewing"
        viewing_dir.mkdir(mode=0o700)
        opinions = {
            lid: {"flaw": "无", "picture": "雪山阳光", "tier": "特别好", "score": 91, "reason": "光线通透", "uncertain": False}
        }
        (viewing_dir / "opinions.json").write_text(json.dumps(opinions, ensure_ascii=False), encoding="utf-8")
        (viewing_dir / "id-map.json").write_text(
            json.dumps({"account": 4, "modelName": "gemini-helium-high", "main": {}, "similarity": {}}),
            encoding="utf-8",
        )
        applied_ok = triage_mod.apply_opinions("batch-folder-b1", media_root=self.media_root)
        self.assertTrue(applied_ok["ok"], applied_ok)
        after_doc = json.loads(Path(scan["batch_file"]).read_text(encoding="utf-8"))
        self.assertEqual(after_doc["sourceKind"], triage_mod.SOURCE_KIND_FOLDER)
        self.assertEqual(after_doc["title"], "雪山试拍")
        self.assertEqual(after_doc["items"][0]["sourcePaths"], [str(src_img.resolve())])

        # Mutate source file -> apply_opinions stops with source_file_changed.
        src_img.write_bytes(src_img.read_bytes() + b"\x01")
        applied_changed = triage_mod.apply_opinions("batch-folder-b1", media_root=self.media_root)
        self.assertFalse(applied_changed["ok"])
        self.assertEqual(applied_changed["code"], "source_file_changed")

    def test_a2_similarity_yield_six_categories(self) -> None:
        """A2: cover ordinary yield, closed-with-alt, closed-no-alt, diff-action, live photo, hard defect."""
        resolve = triage_mod.resolve_similarity_group

        # 1) 普通落选: same action, open eyes -> losers cut with 删3 pointing to winner (Ruling 4).
        r_ord = resolve([
            {"id": "W", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "特别好", "score": 92, "is_live": False, "sharpness": 80, "order": 0},
            {"id": "L1", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "特别好", "score": 86, "is_live": False, "sharpness": 95, "order": 1},
            {"id": "L2", "eyes": "都睁眼", "action": "A", "sure": True, "tier": "可能有用", "score": 70, "is_live": False, "sharpness": 70, "order": 2},
        ])
        self.assertEqual(r_ord["W"]["decision"], "keep")
        for lid in ("L1", "L2"):
            self.assertEqual(r_ord[lid]["decision"], "cut")
            self.assertEqual(r_ord[lid]["rule"], "删3")
            self.assertEqual(r_ord[lid]["keepAssetId"], "W")
            self.assertEqual(r_ord[lid]["reasonLabel"], triage_mod.REASON_SAME_ACTION_KEPT_BETTER)

        # End-to-end scan_library with burst group covering all 6 categories.
        dark_img = Image.new("RGB", (1080, 810), (2, 2, 2))
        dark_buf = io.BytesIO()
        dark_img.save(dark_buf, format="JPEG", quality=85)

        assets = [
            # Group A (same burst): winner + ordinary loser (特别好 -> 可能有用) + closed-with-alt (建议删)
            # + no-person-with-alt (建议删) + different action (keep) + hard defects (local dark + model 挡住/糊)
            {
                "localIdentifier": "A2-WIN",
                "creationDate": "2026-12-28T10:00:00Z",
                "modificationDate": "2026-12-28T10:00:00Z",
                "burstIdentifier": "B-A2-1",
                "preview_b64": _b64(_make_sharp_variant_jpeg(11, blur_radius=0.5)),
            },
            {
                "localIdentifier": "A2-ORD-LOSE",
                "creationDate": "2026-12-28T10:00:01Z",
                "modificationDate": "2026-12-28T10:00:01Z",
                "burstIdentifier": "B-A2-1",
                "preview_b64": _b64(_make_sharp_variant_jpeg(11, blur_radius=0.0)),
            },
            {
                "localIdentifier": "A2-CLOSED-ALT",
                "creationDate": "2026-12-28T10:00:02Z",
                "modificationDate": "2026-12-28T10:00:02Z",
                "burstIdentifier": "B-A2-1",
                "preview_b64": _b64(_make_sharp_variant_jpeg(11, blur_radius=0.2)),
            },
            {
                "localIdentifier": "A2-NOPERSON-ALT",
                "creationDate": "2026-12-28T10:00:03Z",
                "modificationDate": "2026-12-28T10:00:03Z",
                "burstIdentifier": "B-A2-1",
                "preview_b64": _b64(_make_sharp_variant_jpeg(11, blur_radius=0.4)),
            },
            {
                "localIdentifier": "A2-DIFF-ACT",
                "creationDate": "2026-12-28T10:00:04Z",
                "modificationDate": "2026-12-28T10:00:04Z",
                "burstIdentifier": "B-A2-1",
                "preview_b64": _b64(_make_sharp_variant_jpeg(11, blur_radius=0.6)),
            },
            {
                "localIdentifier": "A2-DARK-HARD",
                "creationDate": "2026-12-28T10:00:05Z",
                "modificationDate": "2026-12-28T10:00:05Z",
                "burstIdentifier": "B-A2-1",
                "preview_b64": _b64(dark_buf.getvalue()),
            },
            {
                "localIdentifier": "A2-BLOCKED-HARD",
                "creationDate": "2026-12-28T10:00:06Z",
                "modificationDate": "2026-12-28T10:00:06Z",
                "burstIdentifier": "B-A2-1",
                "preview_b64": _b64(_make_sharp_variant_jpeg(11, blur_radius=0.8)),
            },
            # Group B: all closed eyes (闭眼无替代) -> both stay 可能有用, winner unsure=True when rated 建议删
            {
                "localIdentifier": "A2-ALLCLOSED-1",
                "creationDate": "2026-12-28T10:05:00Z",
                "modificationDate": "2026-12-28T10:05:00Z",
                "burstIdentifier": "B-A2-2",
                "preview_b64": _b64(_make_sharp_variant_jpeg(22, blur_radius=0.0)),
            },
            {
                "localIdentifier": "A2-ALLCLOSED-2",
                "creationDate": "2026-12-28T10:05:01Z",
                "modificationDate": "2026-12-28T10:05:01Z",
                "burstIdentifier": "B-A2-2",
                "preview_b64": _b64(_make_sharp_variant_jpeg(22, blur_radius=0.4)),
            },
            # Group C: Live Photo vs still (实况照片)
            {
                "localIdentifier": "A2-LIVE-WIN",
                "creationDate": "2026-12-28T10:10:00Z",
                "modificationDate": "2026-12-28T10:10:00Z",
                "burstIdentifier": "B-A2-3",
                "isLivePhoto": True,
                "preview_b64": _b64(_make_sharp_variant_jpeg(33, blur_radius=0.5)),
            },
            {
                "localIdentifier": "A2-STILL-LOSE",
                "creationDate": "2026-12-28T10:10:01Z",
                "modificationDate": "2026-12-28T10:10:01Z",
                "burstIdentifier": "B-A2-3",
                "isLivePhoto": False,
                "preview_b64": _b64(_make_sharp_variant_jpeg(33, blur_radius=0.0)),
            },
            {
                "localIdentifier": "A2-LIVE-CLOSED",
                "creationDate": "2026-12-28T10:10:02Z",
                "modificationDate": "2026-12-28T10:10:02Z",
                "burstIdentifier": "B-A2-3",
                "isLivePhoto": True,
                "preview_b64": _b64(_make_sharp_variant_jpeg(33, blur_radius=0.2)),
            },
            # Standalone closed eyes without alternative (闭眼无替代)
            {
                "localIdentifier": "A2-SOLO-CLOSED",
                "creationDate": "2026-12-28T10:15:00Z",
                "modificationDate": "2026-12-28T10:15:00Z",
                "preview_b64": _b64(_make_sharp_jpeg(44)),
            },
        ]
        opinions = {
            "A2-WIN": {"tier": "特别好", "flaw": "无", "score": 92, "reason": "光线自然", "uncertain": False, "eyes": "都睁眼", "action": "A", "sure": True},
            "A2-ORD-LOSE": {"tier": "特别好", "flaw": "无", "score": 84, "reason": "构图不错", "uncertain": False, "eyes": "都睁眼", "action": "A", "sure": True},
            "A2-CLOSED-ALT": {"tier": "可能有用", "flaw": "无", "score": 78, "reason": "眨眼了", "uncertain": False, "eyes": "有人闭眼", "action": "A", "sure": True},
            "A2-NOPERSON-ALT": {"tier": "建议删", "flaw": "没拍到人", "score": 25, "reason": "人走出画面了", "uncertain": False, "eyes": "没有人", "action": "A", "sure": True},
            "A2-DIFF-ACT": {"tier": "可能有用", "flaw": "无", "score": 74, "reason": "换了动作", "uncertain": False, "eyes": "都睁眼", "action": "B", "sure": True},
            "A2-DARK-HARD": {"tier": "建议删", "flaw": "误拍", "score": 5, "reason": "几乎全黑", "uncertain": False, "eyes": "看不清", "action": "A", "sure": True},
            "A2-BLOCKED-HARD": {"tier": "建议删", "flaw": "挡住", "score": 18, "reason": "脸被路人挡住一大半", "uncertain": False, "eyes": "看不清", "action": "A", "sure": True},
            "A2-ALLCLOSED-1": {"tier": "建议删", "flaw": "闭眼", "score": 45, "reason": "有人闭眼", "uncertain": False, "eyes": "有人闭眼", "action": "A", "sure": True},
            "A2-ALLCLOSED-2": {"tier": "建议删", "flaw": "闭眼", "score": 60, "reason": "有人闭眼", "uncertain": False, "eyes": "有人闭眼", "action": "A", "sure": True},
            "A2-LIVE-WIN": {"tier": "可能有用", "flaw": "无", "score": 80, "reason": "清楚自然", "uncertain": False, "eyes": "都睁眼", "action": "A", "sure": True},
            "A2-STILL-LOSE": {"tier": "可能有用", "flaw": "无", "score": 80, "reason": "清楚自然", "uncertain": False, "eyes": "都睁眼", "action": "A", "sure": True},
            "A2-LIVE-CLOSED": {"tier": "可能有用", "flaw": "无", "score": 85, "reason": "眨眼了", "uncertain": False, "eyes": "有人闭眼", "action": "A", "sure": True},
            "A2-SOLO-CLOSED": {"tier": "建议删", "flaw": "闭眼", "score": 30, "reason": "人物闭眼", "uncertain": False},
        }
        launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": assets})
        res = triage_mod.scan_library(
            since="2026-12-28",
            until="2026-12-29",
            model_opinions=opinions,
            model_name="gemini-helium-high",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-a2-six-cats",
        )
        self.assertTrue(res["ok"], res)
        batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
        by_id = {it["localIdentifier"]: it for it in batch["items"]}

        # 1) 普通落选: Ruling 4 cuts same-action duplicates with rule=删3 pointing to winner.
        self.assertEqual(by_id["A2-WIN"]["suggestedTier"], "特别好")
        self.assertEqual(by_id["A2-ORD-LOSE"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["A2-ORD-LOSE"]["keepAssetId"], "A2-WIN")
        self.assertEqual(by_id["A2-ORD-LOSE"]["reasonCode"], "duplicate")
        self.assertEqual(by_id["A2-ORD-LOSE"]["rule"], "删3")
        self.assertEqual(by_id["A2-ORD-LOSE"]["reasonLabel"], triage_mod.REASON_SAME_ACTION_KEPT_BETTER)
        self.assertTrue(by_id["A2-ORD-LOSE"]["duplicateAdvisory"])

        # 2) 闭眼有替代 & 没拍到人有替代: still 建议删 (rule=删3).
        self.assertEqual(by_id["A2-CLOSED-ALT"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["A2-CLOSED-ALT"]["keepAssetId"], "A2-WIN")
        self.assertEqual(by_id["A2-CLOSED-ALT"]["rule"], "删3")
        self.assertEqual(by_id["A2-CLOSED-ALT"]["reasonLabel"], triage_mod.REASON_CLOSED_EYES_KEPT_OPEN)
        self.assertEqual(by_id["A2-NOPERSON-ALT"]["suggestedTier"], "建议删")

        # 3) 整组闭眼且拿得准 -> Ruling 4 cuts whole group with rule=删4, no keepAssetId; solo closed cut by own defect.
        self.assertEqual(by_id["A2-ALLCLOSED-2"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["A2-ALLCLOSED-2"]["rule"], "删4")
        self.assertIsNone(by_id["A2-ALLCLOSED-2"]["keepAssetId"])
        self.assertEqual(by_id["A2-ALLCLOSED-1"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["A2-ALLCLOSED-1"]["rule"], "删4")
        self.assertIsNone(by_id["A2-ALLCLOSED-1"]["keepAssetId"])
        self.assertEqual(by_id["A2-SOLO-CLOSED"]["suggestedTier"], "建议删")

        # 4) 不同动作: kept without yielding.
        self.assertEqual(by_id["A2-DIFF-ACT"]["suggestedTier"], "可能有用")
        self.assertIsNone(by_id["A2-DIFF-ACT"]["keepAssetId"])
        self.assertEqual(by_id["A2-DIFF-ACT"]["reasonCode"], "")

        # 5) 实况照片: Live wins tie, still cut with 删3; closed Live with open alt -> 建议删.
        self.assertEqual(by_id["A2-LIVE-WIN"]["suggestedTier"], "可能有用")
        self.assertIsNone(by_id["A2-LIVE-WIN"]["keepAssetId"])
        self.assertEqual(by_id["A2-STILL-LOSE"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["A2-STILL-LOSE"]["keepAssetId"], "A2-LIVE-WIN")
        self.assertEqual(by_id["A2-STILL-LOSE"]["rule"], "删3")
        self.assertEqual(by_id["A2-STILL-LOSE"]["reasonLabel"], triage_mod.REASON_SAME_ACTION_KEPT_BETTER)
        self.assertEqual(by_id["A2-LIVE-CLOSED"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["A2-LIVE-CLOSED"]["keepAssetId"], "A2-LIVE-WIN")

        # 6) 硬缺陷: stay 建议删 even inside similarity group.
        self.assertEqual(by_id["A2-DARK-HARD"]["suggestedTier"], "建议删")
        self.assertEqual(by_id["A2-BLOCKED-HARD"]["suggestedTier"], "建议删")

    def test_rework_whole_group_no_qualified_alt_never_cuts_and_no_defective_keeper(self) -> None:
        """Rework item 2: whole group with no qualified alternative -> all 可能有用 + unsure, no defective keepAssetId."""
        cases = [
            (
                "all_no_person_dup_higher_score",
                [
                    ("NP-1", 0.0, {"tier": "建议删", "flaw": "没拍到人", "score": 30, "reason": "人不在画面里", "uncertain": False, "eyes": "没有人", "action": "A", "sure": True}),
                    ("NP-2", 0.6, {"tier": "建议删", "flaw": "没拍到人", "score": 65, "reason": "只剩衣角", "uncertain": False, "eyes": "没有人", "action": "A", "sure": True}),
                ],
            ),
            (
                "all_no_person_swapped_sharpness",
                [
                    ("NP-1", 0.6, {"tier": "建议删", "flaw": "没拍到人", "score": 30, "reason": "人不在画面里", "uncertain": False, "eyes": "没有人", "action": "A", "sure": True}),
                    ("NP-2", 0.0, {"tier": "建议删", "flaw": "没拍到人", "score": 65, "reason": "只剩衣角", "uncertain": False, "eyes": "没有人", "action": "A", "sure": True}),
                ],
            ),
            (
                "all_closed_eyes",
                [
                    ("CL-1", 0.0, {"tier": "建议删", "flaw": "闭眼", "score": 45, "reason": "闭眼了", "uncertain": False, "eyes": "有人闭眼", "action": "A", "sure": True}),
                    ("CL-2", 0.5, {"tier": "建议删", "flaw": "闭眼", "score": 70, "reason": "闭眼了", "uncertain": False, "eyes": "有人闭眼", "action": "A", "sure": True}),
                ],
            ),
            (
                "closed_and_no_person_mixed",
                [
                    ("MX-1", 0.0, {"tier": "建议删", "flaw": "闭眼", "score": 50, "reason": "闭眼", "uncertain": False, "eyes": "有人闭眼", "action": "A", "sure": True}),
                    ("MX-2", 0.5, {"tier": "建议删", "flaw": "没拍到人", "score": 40, "reason": "没拍到人", "uncertain": False, "eyes": "没有人", "action": "A", "sure": True}),
                ],
            ),
        ]
        for label, specs in cases:
            with self.subTest(case=label):
                assets = [
                    {
                        "localIdentifier": lid,
                        "creationDate": f"2026-12-28T10:00:0{idx}Z",
                        "modificationDate": f"2026-12-28T10:00:0{idx}Z",
                        "burstIdentifier": f"B-NOALT-{label}",
                        "preview_b64": _b64(_make_sharp_variant_jpeg(51, blur_radius=blur)),
                    }
                    for idx, (lid, blur, _) in enumerate(specs)
                ]
                opinions = {lid: op for lid, _, op in specs}
                launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": assets})
                res = triage_mod.scan_library(
                    since="2026-12-28",
                    until="2026-12-29",
                    model_opinions=opinions,
                    model_name="gemini-helium-high",
                    media_root=self.media_root,
                    launcher=launcher,
                    free_bytes_fn=lambda _: 50 * 1024**3,
                    now_fn=lambda: self.fixed_now,
                    batch_id=f"batch-noalt-{label}",
                )
                self.assertTrue(res["ok"], res)
                batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
                for it in batch["items"]:
                    # Ruling 4: whole action unqualified & AI sure -> all cut with 删4, no keepAssetId.
                    self.assertEqual(it["suggestedTier"], "建议删", f"{label}: {it}")
                    self.assertEqual(it["rule"], "删4", f"{label}: {it}")
                    self.assertIsNone(it["keepAssetId"], f"{label}: {it}")
                    self.assertFalse(it["duplicateAdvisory"], f"{label}: {it}")

    def test_rework_hard_defect_sharpness_invariant_and_flaw_first(self) -> None:
        """Rework item 3: swapping local sharpness must not change confirmed hard-defect outcome; flaw comes first."""
        for flaw_tag, flaw_val, reason_text in (
            ("blocked", "挡住", "脸被路人挡住一大半"),
            ("accidental", "误拍", "镜头盖没摘拍到一片灰"),
            ("blur", "糊", "主体对焦偏了"),
        ):
            results_by_order = []
            for order_name, def_blur, ok_blur in (("defect_sharper", 0.0, 0.7), ("ok_sharper", 0.7, 0.0)):
                assets = [
                    {
                        "localIdentifier": "HD-DEF",
                        "creationDate": "2026-12-28T10:00:00Z",
                        "modificationDate": "2026-12-28T10:00:00Z",
                        "burstIdentifier": f"B-HD-{flaw_tag}-{order_name}",
                        "preview_b64": _b64(_make_sharp_variant_jpeg(61, blur_radius=def_blur)),
                    },
                    {
                        "localIdentifier": "HD-OK",
                        "creationDate": "2026-12-28T10:00:01Z",
                        "modificationDate": "2026-12-28T10:00:01Z",
                        "burstIdentifier": f"B-HD-{flaw_tag}-{order_name}",
                        "preview_b64": _b64(_make_sharp_variant_jpeg(61, blur_radius=ok_blur)),
                    },
                ]
                opinions = {
                    "HD-DEF": {
                        "tier": "建议删",
                        "flaw": flaw_val,
                        "score": 18,
                        "reason": reason_text,
                        "uncertain": False,
                        "recheckConsistent": True,
                        "eyes": "看不清",
                        "action": "A",
                        "sure": True,
                    },
                    "HD-OK": {
                        "tier": "可能有用",
                        "flaw": "无",
                        "score": 82,
                        "reason": "主体清楚",
                        "uncertain": False,
                        "eyes": "都睁眼",
                        "action": "A",
                        "sure": True,
                    },
                }
                launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": assets})
                res = triage_mod.scan_library(
                    since="2026-12-28",
                    until="2026-12-29",
                    model_opinions=opinions,
                    model_name="gemini-helium-high",
                    media_root=self.media_root,
                    launcher=launcher,
                    free_bytes_fn=lambda _: 50 * 1024**3,
                    now_fn=lambda: self.fixed_now,
                    batch_id=f"batch-hd-{flaw_tag}-{order_name}",
                )
                self.assertTrue(res["ok"], res)
                batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
                by_id = {it["localIdentifier"]: it for it in batch["items"]}
                def_it = by_id["HD-DEF"]
                ok_it = by_id["HD-OK"]
                self.assertEqual(def_it["suggestedTier"], "建议删", f"{flaw_val}/{order_name}: {def_it}")
                self.assertNotEqual(def_it["reasonCode"], "duplicate")
                self.assertIsNone(def_it["keepAssetId"])
                self.assertFalse(def_it["duplicateAdvisory"])
                self.assertNotIn("重复", def_it["detail"])
                self.assertIn(reason_text, def_it["detail"])
                self.assertEqual(ok_it["suggestedTier"], "可能有用")
                self.assertIsNone(ok_it["keepAssetId"])
                results_by_order.append((
                    def_it["suggestedTier"],
                    def_it["reasonCode"],
                    def_it["keepAssetId"],
                    def_it["detail"],
                    ok_it["suggestedTier"],
                ))
            self.assertEqual(results_by_order[0], results_by_order[1], f"{flaw_val} varied by sharpness")

        # flaw == "无" is never treated as a model hard defect even if reason contains a keyword.
        fake_item = {"localIdentifier": "F-NONE", "suggestedTier": "可能有用", "reasonCode": "", "flaw": "无", "isLivePhoto": False}
        fake_op = {"tier": "建议删", "flaw": "无", "reason": "略模糊", "uncertain": False}
        self.assertFalse(triage_mod._has_hard_defect(fake_item, fake_op))

    def test_r4_similarity_groups_and_prior_labels_end_to_end(self) -> None:
        """Rulings 4 & 5: four-tier 删3/删4/singleton/unsure, favorite & albums-based madeAlbum via helper."""
        assets = [
            # Group 1: same action A with qualified winner + duplicate loser (删3) + unsure member (冷处理+unsure)
            {
                "localIdentifier": "R4-G1-WIN",
                "creationDate": "2026-12-31T10:00:00Z",
                "modificationDate": "2026-12-31T10:00:00Z",
                "burstIdentifier": "B-R4-1",
                "preview_b64": _b64(_make_sharp_variant_jpeg(71, blur_radius=0.0)),
            },
            {
                "localIdentifier": "R4-G1-DUP",
                "creationDate": "2026-12-31T10:00:01Z",
                "modificationDate": "2026-12-31T10:00:01Z",
                "burstIdentifier": "B-R4-1",
                "preview_b64": _b64(_make_sharp_variant_jpeg(71, blur_radius=0.2)),
            },
            {
                "localIdentifier": "R4-G1-UNSURE",
                "creationDate": "2026-12-31T10:00:02Z",
                "modificationDate": "2026-12-31T10:00:02Z",
                "burstIdentifier": "B-R4-1",
                "preview_b64": _b64(_make_sharp_variant_jpeg(71, blur_radius=0.3)),
            },
            # Group 2: 2+ same action all unqualified (closed eyes) and AI sure -> all 删除 with rule=删4, keepAssetId=None
            {
                "localIdentifier": "R4-G2-BAD1",
                "creationDate": "2026-12-31T10:05:00Z",
                "modificationDate": "2026-12-31T10:05:00Z",
                "burstIdentifier": "B-R4-2",
                "preview_b64": _b64(_make_sharp_variant_jpeg(72, blur_radius=0.0)),
            },
            {
                "localIdentifier": "R4-G2-BAD2",
                "creationDate": "2026-12-31T10:05:01Z",
                "modificationDate": "2026-12-31T10:05:01Z",
                "burstIdentifier": "B-R4-2",
                "preview_b64": _b64(_make_sharp_variant_jpeg(72, blur_radius=0.2)),
            },
            # Group 3: two distinct singleton actions -> never treated as whole-group 删4
            {
                "localIdentifier": "R4-G3-SOLO-KEEP",
                "creationDate": "2026-12-31T10:08:00Z",
                "modificationDate": "2026-12-31T10:08:00Z",
                "burstIdentifier": "B-R4-3",
                "preview_b64": _b64(_make_sharp_variant_jpeg(79, blur_radius=0.0)),
            },
            {
                "localIdentifier": "R4-G3-SOLO-CUT",
                "creationDate": "2026-12-31T10:08:01Z",
                "modificationDate": "2026-12-31T10:08:01Z",
                "burstIdentifier": "B-R4-3",
                "preview_b64": _b64(_make_sharp_variant_jpeg(79, blur_radius=0.2)),
            },
            # Prior labels via real helper output shape: favorite + albums (never hand-stuffed madeAlbum)
            {
                "localIdentifier": "R4-FAV",
                "creationDate": "2026-12-31T10:10:00Z",
                "modificationDate": "2026-12-31T10:10:00Z",
                "favorite": True,
                "albumsReadable": True,
                "albums": ["日常"],
                "preview_b64": _b64(_make_sharp_jpeg(73)),
            },
            {
                "localIdentifier": "R4-ALBUM",
                "creationDate": "2026-12-31T10:11:00Z",
                "modificationDate": "2026-12-31T10:11:00Z",
                "favorite": False,
                "albumsReadable": True,
                "albums": ["日常", "醒图"],
                "preview_b64": _b64(_make_sharp_jpeg(74)),
            },
            {
                "localIdentifier": "R4-ALBUM-BEST",
                "creationDate": "2026-12-31T10:12:00Z",
                "modificationDate": "2026-12-31T10:12:00Z",
                "favorite": False,
                "albumsReadable": True,
                "albums": ["封面图"],
                "preview_b64": _b64(_make_sharp_jpeg(75)),
            },
            {
                "localIdentifier": "R4-ALBUM-PLAIN",
                "creationDate": "2026-12-31T10:13:00Z",
                "modificationDate": "2026-12-31T10:13:00Z",
                "favorite": False,
                "albumsReadable": True,
                "albums": ["日常"],
                "preview_b64": _b64(_make_sharp_jpeg(76)),
            },
            {
                "localIdentifier": "R4-ALBUM-UNREADABLE",
                "creationDate": "2026-12-31T10:14:00Z",
                "modificationDate": "2026-12-31T10:14:00Z",
                "favorite": False,
                "albumsReadable": False,
                "albums": None,
                "preview_b64": _b64(_make_sharp_jpeg(77)),
            },
            {
                "localIdentifier": "R4-ALBUM-UNREADABLE-SPOOF",
                "creationDate": "2026-12-31T10:15:00Z",
                "modificationDate": "2026-12-31T10:15:00Z",
                "favorite": False,
                "albumsReadable": False,
                "albums": ["醒图"],
                "preview_b64": _b64(_make_sharp_jpeg(78)),
            },
        ]
        opinions = {
            "R4-G1-WIN": {"tier": "完美", "flaw": "无", "rule": "完1", "fix": "无", "hit": "光影好看", "score": 92, "reason": "光线好", "uncertain": False, "eyes": "都睁眼", "action": "A", "sure": True},
            "R4-G1-DUP": {"tier": "不错", "flaw": "无", "rule": "好1", "fix": "无", "hit": "无", "score": 78, "reason": "清楚", "uncertain": False, "eyes": "都睁眼", "action": "A", "sure": True},
            "R4-G1-UNSURE": {"tier": "删除", "flaw": "闭眼", "rule": "删1", "fix": "无", "hit": "无", "score": 40, "reason": "看不清是否闭眼", "uncertain": False, "eyes": "有人闭眼", "action": "A", "sure": False},
            "R4-G2-BAD1": {"tier": "删除", "flaw": "闭眼", "rule": "删1", "fix": "无", "hit": "无", "score": 30, "reason": "闭眼", "uncertain": False, "eyes": "有人闭眼", "action": "A", "sure": True},
            "R4-G2-BAD2": {"tier": "删除", "flaw": "闭眼", "rule": "删1", "fix": "无", "hit": "无", "score": 35, "reason": "闭眼", "uncertain": False, "eyes": "有人闭眼", "action": "A", "sure": True},
            "R4-G3-SOLO-KEEP": {"tier": "不错", "flaw": "无", "rule": "好2", "fix": "无", "hit": "无", "score": 76, "reason": "动作独特先留", "uncertain": False, "eyes": "有人闭眼", "action": "A", "sure": True},
            "R4-G3-SOLO-CUT": {"tier": "删除", "flaw": "闭眼", "rule": "删1", "fix": "无", "hit": "无", "score": 25, "reason": "单张闭眼救不回", "uncertain": False, "eyes": "有人闭眼", "action": "B", "sure": True},
            "R4-FAV": {"tier": "不错", "flaw": "无", "rule": "好1", "fix": "无", "hit": "无", "score": 72, "reason": "画面平稳", "uncertain": False},
            "R4-ALBUM": {"tier": "冷处理", "flaw": "无", "rule": "冷1", "fix": "无", "hit": "无", "score": 55, "reason": "一般", "uncertain": False},
            "R4-ALBUM-BEST": {"tier": "完美", "flaw": "无", "rule": "完1", "fix": "无", "hit": "故事感佳", "score": 95, "reason": "很有故事感", "uncertain": False},
            "R4-ALBUM-PLAIN": {"tier": "冷处理", "flaw": "无", "rule": "冷1", "fix": "无", "hit": "无", "score": 50, "reason": "普通", "uncertain": False},
            "R4-ALBUM-UNREADABLE": {"tier": "冷处理", "flaw": "无", "rule": "冷1", "fix": "无", "hit": "无", "score": 50, "reason": "相册不可读", "uncertain": False},
            "R4-ALBUM-UNREADABLE-SPOOF": {"tier": "冷处理", "flaw": "无", "rule": "冷1", "fix": "无", "hit": "无", "score": 50, "reason": "相册不可读", "uncertain": False},
        }
        launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": assets})
        res = triage_mod.scan_library(
            since="2026-12-31",
            until="2026-12-31",
            model_opinions=opinions,
            model_name="gemini-helium-high",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-r4-sim-prior",
        )
        self.assertTrue(res["ok"], res)
        batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
        by_id = {it["localIdentifier"]: it for it in batch["items"]}

        # Group 1
        self.assertEqual(by_id["R4-G1-WIN"]["suggestedTier"], "完美")
        self.assertEqual(by_id["R4-G1-DUP"]["suggestedTier"], "删除")
        self.assertEqual(by_id["R4-G1-DUP"]["rule"], "删3")
        self.assertEqual(by_id["R4-G1-DUP"]["keepAssetId"], "R4-G1-WIN")
        self.assertEqual(by_id["R4-G1-UNSURE"]["suggestedTier"], "冷处理")
        self.assertTrue(by_id["R4-G1-UNSURE"]["unsure"])
        self.assertIsNone(by_id["R4-G1-UNSURE"]["keepAssetId"])

        # Group 2: 2+ same action all unqualified -> 删除 with 删4, no keepAssetId
        for bid in ("R4-G2-BAD1", "R4-G2-BAD2"):
            self.assertEqual(by_id[bid]["suggestedTier"], "删除")
            self.assertEqual(by_id[bid]["rule"], "删4")
            self.assertIsNone(by_id[bid]["keepAssetId"])

        # Group 3: singleton actions keep AI's own tier & rule (never forced to 删4)
        self.assertEqual(by_id["R4-G3-SOLO-KEEP"]["suggestedTier"], "不错")
        self.assertEqual(by_id["R4-G3-SOLO-KEEP"]["rule"], "好2")
        self.assertEqual(by_id["R4-G3-SOLO-CUT"]["suggestedTier"], "删除")
        self.assertEqual(by_id["R4-G3-SOLO-CUT"]["rule"], "删1")
        self.assertIsNone(by_id["R4-G3-SOLO-CUT"]["keepAssetId"])

        # Prior labels: favorite -> 完美 + 你收藏过 (完2); albums matching 好3 -> at least 不错 (好3)
        self.assertTrue(by_id["R4-FAV"].get("favorite"))
        self.assertEqual(by_id["R4-FAV"]["suggestedTier"], "完美")
        self.assertEqual(by_id["R4-FAV"]["rule"], "完2")
        self.assertEqual(by_id["R4-FAV"]["priorSource"], "你收藏过")
        self.assertEqual(by_id["R4-FAV"]["detail"], "你收藏过")

        self.assertTrue(by_id["R4-ALBUM"].get("madeAlbum"))
        self.assertEqual(by_id["R4-ALBUM"]["suggestedTier"], "不错")
        self.assertEqual(by_id["R4-ALBUM"]["rule"], "好3")
        self.assertEqual(by_id["R4-ALBUM"]["priorSource"], "你修过或发过")

        self.assertTrue(by_id["R4-ALBUM-BEST"].get("madeAlbum"))
        self.assertEqual(by_id["R4-ALBUM-BEST"]["suggestedTier"], "完美")
        self.assertEqual(by_id["R4-ALBUM-BEST"]["hit"], "故事感佳")

        # Non-matching album & unreadable albums must NOT gain madeAlbum / priorSource (BE-11)
        self.assertNotIn("madeAlbum", by_id["R4-ALBUM-PLAIN"])
        self.assertNotIn("priorSource", by_id["R4-ALBUM-PLAIN"])
        self.assertEqual(by_id["R4-ALBUM-PLAIN"]["suggestedTier"], "冷处理")
        for unreadable_id in ("R4-ALBUM-UNREADABLE", "R4-ALBUM-UNREADABLE-SPOOF"):
            self.assertNotIn("madeAlbum", by_id[unreadable_id])
            self.assertNotIn("priorSource", by_id[unreadable_id])
            self.assertEqual(by_id[unreadable_id]["suggestedTier"], "冷处理")

        # apply_opinions path reads raw-items.json and produces identical favorite/madeAlbum outcomes
        scan_only = triage_mod.scan_library(
            since="2026-12-31",
            until="2026-12-31",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-r4-sim-prior-apply",
        )
        self.assertTrue(scan_only["ok"], scan_only)
        vdir = Path(scan_only["batch_dir"]) / "viewing"
        vdir.mkdir(parents=True, mode=0o700)
        (vdir / "opinions.json").write_text(json.dumps(opinions, ensure_ascii=False), encoding="utf-8")
        applied = triage_mod.apply_opinions(
            "batch-r4-sim-prior-apply",
            model_name="gemini-helium-high",
            media_root=self.media_root,
        )
        self.assertTrue(applied["ok"], applied)
        applied_batch = json.loads(Path(applied["batch_file"]).read_text(encoding="utf-8"))
        applied_by_id = {it["localIdentifier"]: it for it in applied_batch["items"]}
        self.assertEqual(applied_by_id["R4-FAV"]["suggestedTier"], "完美")
        self.assertEqual(applied_by_id["R4-FAV"]["rule"], "完2")
        self.assertEqual(applied_by_id["R4-ALBUM"]["suggestedTier"], "不错")
        self.assertEqual(applied_by_id["R4-ALBUM"]["rule"], "好3")
        self.assertNotIn("madeAlbum", applied_by_id["R4-ALBUM-UNREADABLE-SPOOF"])

    def test_r4_dup_guard_orphan_del3_demotes_to_cold_and_prior_wins(self) -> None:
        """Four-tier 删3 guard (case 1): orphan AI 删3 not in any similarity group -> 冷处理/冷3/unsure; priors still win."""
        assets = [
            {
                "localIdentifier": "DG-ORPHAN-DEL3",
                "creationDate": "2026-12-31T10:00:00Z",
                "modificationDate": "2026-12-31T10:00:00Z",
                "preview_b64": _b64(_make_sharp_jpeg(101)),
            },
            {
                "localIdentifier": "DG-ORPHAN-DEL1",
                "creationDate": "2026-12-31T10:30:00Z",
                "modificationDate": "2026-12-31T10:30:00Z",
                "preview_b64": _b64(_make_sharp_jpeg(102)),
            },
            {
                "localIdentifier": "DG-ORPHAN-FAV",
                "creationDate": "2026-12-31T11:00:00Z",
                "modificationDate": "2026-12-31T11:00:00Z",
                "favorite": True,
                "albumsReadable": True,
                "albums": ["日常"],
                "preview_b64": _b64(_make_sharp_jpeg(103)),
            },
            {
                "localIdentifier": "DG-ORPHAN-ALBUM",
                "creationDate": "2026-12-31T11:30:00Z",
                "modificationDate": "2026-12-31T11:30:00Z",
                "favorite": False,
                "albumsReadable": True,
                "albums": ["醒图"],
                "preview_b64": _b64(_make_sharp_jpeg(104)),
            },
        ]
        opinions = {
            "DG-ORPHAN-DEL3": {"tier": "删除", "flaw": "无", "rule": "删3", "fix": "无", "hit": "无", "score": 68, "reason": "和前面那张很像", "uncertain": False},
            "DG-ORPHAN-DEL1": {"tier": "删除", "flaw": "闭眼", "rule": "删1", "fix": "无", "hit": "无", "score": 32, "reason": "主角闭眼", "uncertain": False},
            "DG-ORPHAN-FAV": {"tier": "删除", "flaw": "无", "rule": "删3", "fix": "无", "hit": "无", "score": 60, "reason": "疑似重复", "uncertain": False},
            "DG-ORPHAN-ALBUM": {"tier": "删除", "flaw": "无", "rule": "删3", "fix": "无", "hit": "无", "score": 60, "reason": "疑似重复", "uncertain": False},
        }
        launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": assets})
        res = triage_mod.scan_library(
            since="2026-12-31",
            until="2026-12-31",
            model_opinions=opinions,
            model_name="gemini-helium-high",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-r4-dg-orphan",
        )
        self.assertTrue(res["ok"], res)
        batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
        by_id = {it["localIdentifier"]: it for it in batch["items"]}

        orphan = by_id["DG-ORPHAN-DEL3"]
        self.assertEqual(orphan["suggestedTier"], "冷处理")
        self.assertEqual(orphan["rule"], "冷3")
        self.assertTrue(orphan["unsure"])
        self.assertEqual(orphan["detail"], "AI 说重复，但没找到像的那张")
        self.assertIsNone(orphan["keepAssetId"])
        self.assertFalse(orphan["duplicateAdvisory"])

        # Non-删3 orphan stays cut untouched.
        self.assertEqual(by_id["DG-ORPHAN-DEL1"]["suggestedTier"], "删除")
        self.assertEqual(by_id["DG-ORPHAN-DEL1"]["rule"], "删1")
        self.assertFalse(by_id["DG-ORPHAN-DEL1"]["unsure"])

        # Prior labels still take precedence over orphan 删3 demotion.
        self.assertEqual(by_id["DG-ORPHAN-FAV"]["suggestedTier"], "完美")
        self.assertEqual(by_id["DG-ORPHAN-FAV"]["rule"], "完2")
        self.assertFalse(by_id["DG-ORPHAN-FAV"]["unsure"])
        self.assertEqual(by_id["DG-ORPHAN-ALBUM"]["suggestedTier"], "不错")
        self.assertEqual(by_id["DG-ORPHAN-ALBUM"]["rule"], "好3")
        self.assertFalse(by_id["DG-ORPHAN-ALBUM"]["unsure"])

    def test_r4_dup_guard_all_cut_group_rescues_best_flawless_to_good(self) -> None:
        """Four-tier 删3 guard (case 2): all-cut group with >=1 删3 rescues highest-score flaw=无 to 不错+unsure; whole-group 删4 untouched."""
        assets = [
            # Group A: both 删3 and flaw=无; LOW has sharper preview & earlier order, HIGH has higher AI score -> rescue HIGH.
            {
                "localIdentifier": "DG-A-LOW",
                "creationDate": "2026-12-31T10:00:00Z",
                "modificationDate": "2026-12-31T10:00:00Z",
                "burstIdentifier": "B-DG-A",
                "preview_b64": _b64(_make_sharp_variant_jpeg(111, blur_radius=0.0)),
            },
            {
                "localIdentifier": "DG-A-HIGH",
                "creationDate": "2026-12-31T10:00:01Z",
                "modificationDate": "2026-12-31T10:00:01Z",
                "burstIdentifier": "B-DG-A",
                "preview_b64": _b64(_make_sharp_variant_jpeg(111, blur_radius=0.4)),
            },
            # Group B: higher score member has flaw=闭眼, lower score member has flaw=无 -> only flaw=无 member rescued.
            {
                "localIdentifier": "DG-B-FLAWED",
                "creationDate": "2026-12-31T10:10:00Z",
                "modificationDate": "2026-12-31T10:10:00Z",
                "burstIdentifier": "B-DG-B",
                "preview_b64": _b64(_make_sharp_variant_jpeg(112, blur_radius=0.0)),
            },
            {
                "localIdentifier": "DG-B-CLEAN",
                "creationDate": "2026-12-31T10:10:01Z",
                "modificationDate": "2026-12-31T10:10:01Z",
                "burstIdentifier": "B-DG-B",
                "preview_b64": _b64(_make_sharp_variant_jpeg(112, blur_radius=0.2)),
            },
            # Group C: whole-group 删4 -> must NOT be rescued even if flaw=无.
            {
                "localIdentifier": "DG-C-DEL4-1",
                "creationDate": "2026-12-31T10:20:00Z",
                "modificationDate": "2026-12-31T10:20:00Z",
                "burstIdentifier": "B-DG-C",
                "preview_b64": _b64(_make_sharp_variant_jpeg(113, blur_radius=0.0)),
            },
            {
                "localIdentifier": "DG-C-DEL4-2",
                "creationDate": "2026-12-31T10:20:01Z",
                "modificationDate": "2026-12-31T10:20:01Z",
                "burstIdentifier": "B-DG-C",
                "preview_b64": _b64(_make_sharp_variant_jpeg(113, blur_radius=0.2)),
            },
        ]
        opinions = {
            "DG-A-LOW": {"tier": "删除", "flaw": "无", "rule": "删3", "fix": "无", "hit": "无", "score": 65, "reason": "重复", "uncertain": False},
            "DG-A-HIGH": {"tier": "删除", "flaw": "无", "rule": "删3", "fix": "无", "hit": "无", "score": 88, "reason": "重复", "uncertain": False},
            "DG-B-FLAWED": {"tier": "删除", "flaw": "闭眼", "rule": "删3", "fix": "无", "hit": "无", "score": 91, "reason": "闭眼且重复", "uncertain": False},
            "DG-B-CLEAN": {"tier": "删除", "flaw": "无", "rule": "删3", "fix": "无", "hit": "无", "score": 72, "reason": "重复", "uncertain": False},
            "DG-C-DEL4-1": {"tier": "删除", "flaw": "无", "rule": "删4", "fix": "无", "hit": "无", "score": 60, "reason": "整组不合格", "uncertain": False},
            "DG-C-DEL4-2": {"tier": "删除", "flaw": "无", "rule": "删4", "fix": "无", "hit": "无", "score": 75, "reason": "整组不合格", "uncertain": False},
        }
        launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": assets})
        res = triage_mod.scan_library(
            since="2026-12-31",
            until="2026-12-31",
            model_opinions=opinions,
            model_name="gemini-helium-high",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-r4-dg-rescue",
        )
        self.assertTrue(res["ok"], res)
        batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
        by_id = {it["localIdentifier"]: it for it in batch["items"]}

        # Group A: DG-A-HIGH rescued to 不错 + unsure; DG-A-LOW stays 删除/删3.
        self.assertEqual(by_id["DG-A-HIGH"]["suggestedTier"], "不错")
        self.assertTrue(by_id["DG-A-HIGH"]["unsure"])
        self.assertNotEqual(by_id["DG-A-HIGH"].get("rule"), "删3")
        self.assertEqual(by_id["DG-A-LOW"]["suggestedTier"], "删除")
        self.assertEqual(by_id["DG-A-LOW"]["rule"], "删3")

        # Group B: DG-B-CLEAN rescued to 不错 + unsure; DG-B-FLAWED stays 删除.
        self.assertEqual(by_id["DG-B-CLEAN"]["suggestedTier"], "不错")
        self.assertTrue(by_id["DG-B-CLEAN"]["unsure"])
        self.assertEqual(by_id["DG-B-FLAWED"]["suggestedTier"], "删除")

        # Group C: whole-group 删4 stays 删除.
        for cid in ("DG-C-DEL4-1", "DG-C-DEL4-2"):
            self.assertEqual(by_id[cid]["suggestedTier"], "删除")
            self.assertEqual(by_id[cid]["rule"], "删4")

        # apply_opinions path (and retry) yields identical counts and rescued items.
        vdir = Path(res["batch_dir"]) / "viewing"
        vdir.mkdir(parents=True, mode=0o700)
        (vdir / "opinions.json").write_text(json.dumps(opinions, ensure_ascii=False), encoding="utf-8")
        for _ in range(2):
            reapplied = triage_mod.apply_opinions(
                "batch-r4-dg-rescue",
                model_name="gemini-helium-high",
                media_root=self.media_root,
            )
            self.assertTrue(reapplied["ok"], reapplied)
            re_batch = json.loads(Path(reapplied["batch_file"]).read_text(encoding="utf-8"))
            re_by_id = {it["localIdentifier"]: it for it in re_batch["items"]}
            self.assertEqual(re_by_id["DG-A-HIGH"]["suggestedTier"], "不错")
            self.assertTrue(re_by_id["DG-A-HIGH"]["unsure"])
            self.assertEqual(re_by_id["DG-B-CLEAN"]["suggestedTier"], "不错")
            self.assertTrue(re_by_id["DG-B-CLEAN"]["unsure"])
            self.assertEqual(re_by_id["DG-C-DEL4-1"]["suggestedTier"], "删除")

    def test_r4_dup_guard_all_flawed_group_stays_cut(self) -> None:
        """Four-tier 删3 guard (case 3): all-cut group with >=1 删3 where EVERY member has flaw != 无 stays 删除."""
        assets = [
            {
                "localIdentifier": "DG-FLAW-1",
                "creationDate": "2026-12-31T10:00:00Z",
                "modificationDate": "2026-12-31T10:00:00Z",
                "burstIdentifier": "B-DG-FLAW",
                "preview_b64": _b64(_make_sharp_variant_jpeg(121, blur_radius=0.0)),
            },
            {
                "localIdentifier": "DG-FLAW-2",
                "creationDate": "2026-12-31T10:00:01Z",
                "modificationDate": "2026-12-31T10:00:01Z",
                "burstIdentifier": "B-DG-FLAW",
                "preview_b64": _b64(_make_sharp_variant_jpeg(121, blur_radius=0.2)),
            },
        ]
        opinions = {
            "DG-FLAW-1": {"tier": "删除", "flaw": "闭眼", "rule": "删3", "fix": "无", "hit": "无", "score": 70, "reason": "闭眼且重复", "uncertain": False},
            "DG-FLAW-2": {"tier": "删除", "flaw": "糊", "rule": "删3", "fix": "无", "hit": "无", "score": 55, "reason": "模糊且重复", "uncertain": False},
        }
        launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": assets})
        res = triage_mod.scan_library(
            since="2026-12-31",
            until="2026-12-31",
            model_opinions=opinions,
            model_name="gemini-helium-high",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-r4-dg-flawed",
        )
        self.assertTrue(res["ok"], res)
        batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
        by_id = {it["localIdentifier"]: it for it in batch["items"]}

        for lid in ("DG-FLAW-1", "DG-FLAW-2"):
            self.assertEqual(by_id[lid]["suggestedTier"], "删除")
            self.assertEqual(by_id[lid]["rule"], "删3")
            self.assertFalse(by_id[lid]["unsure"])

    def test_r4_dup_guard_kept_group_and_resolved_group_untouched(self) -> None:
        """Four-tier 删3 guard (case 4): group already keeping one OR judged by resolve_similarity_group is untouched."""
        assets = [
            # Group 1 (no similarity facts): already keeps one (不错) + one 删3 -> neither touched.
            {
                "localIdentifier": "DG-K-KEEP",
                "creationDate": "2026-12-31T10:00:00Z",
                "modificationDate": "2026-12-31T10:00:00Z",
                "burstIdentifier": "B-DG-KEEP",
                "preview_b64": _b64(_make_sharp_variant_jpeg(131, blur_radius=0.0)),
            },
            {
                "localIdentifier": "DG-K-DUP",
                "creationDate": "2026-12-31T10:00:01Z",
                "modificationDate": "2026-12-31T10:00:01Z",
                "burstIdentifier": "B-DG-KEEP",
                "preview_b64": _b64(_make_sharp_variant_jpeg(131, blur_radius=0.2)),
            },
            # Group 2 (has similarity facts -> judged by resolve_similarity_group):
            # distinct singleton actions both AI-cut with 删3/flaw=无 -> guard must NOT override resolve_similarity_group.
            {
                "localIdentifier": "DG-R-SOLO1",
                "creationDate": "2026-12-31T10:10:00Z",
                "modificationDate": "2026-12-31T10:10:00Z",
                "burstIdentifier": "B-DG-RES",
                "preview_b64": _b64(_make_sharp_variant_jpeg(132, blur_radius=0.0)),
            },
            {
                "localIdentifier": "DG-R-SOLO2",
                "creationDate": "2026-12-31T10:10:01Z",
                "modificationDate": "2026-12-31T10:10:01Z",
                "burstIdentifier": "B-DG-RES",
                "preview_b64": _b64(_make_sharp_variant_jpeg(132, blur_radius=0.4)),
            },
        ]
        opinions = {
            "DG-K-KEEP": {"tier": "不错", "flaw": "无", "rule": "好2", "fix": "无", "hit": "无", "score": 86, "reason": "动作清楚", "uncertain": False},
            "DG-K-DUP": {"tier": "删除", "flaw": "无", "rule": "删3", "fix": "无", "hit": "无", "score": 70, "reason": "同动作重复", "uncertain": False},
            "DG-R-SOLO1": {"tier": "删除", "flaw": "无", "rule": "删3", "fix": "无", "hit": "无", "score": 80, "reason": "重复", "uncertain": False, "eyes": "都睁眼", "action": "A", "sure": True},
            "DG-R-SOLO2": {"tier": "删除", "flaw": "闭眼", "rule": "删1", "fix": "无", "hit": "无", "score": 30, "reason": "闭眼", "uncertain": False, "eyes": "有人闭眼", "action": "B", "sure": True},
        }
        launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": assets})
        res = triage_mod.scan_library(
            since="2026-12-31",
            until="2026-12-31",
            model_opinions=opinions,
            model_name="gemini-helium-high",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-r4-dg-untouched",
        )
        self.assertTrue(res["ok"], res)
        batch = json.loads(Path(res["batch_file"]).read_text(encoding="utf-8"))
        by_id = {it["localIdentifier"]: it for it in batch["items"]}

        # Group 1: normal kept group untouched.
        self.assertEqual(by_id["DG-K-KEEP"]["suggestedTier"], "不错")
        self.assertEqual(by_id["DG-K-KEEP"]["rule"], "好2")
        self.assertFalse(by_id["DG-K-KEEP"]["unsure"])
        self.assertEqual(by_id["DG-K-DUP"]["suggestedTier"], "删除")
        self.assertEqual(by_id["DG-K-DUP"]["rule"], "删3")
        self.assertFalse(by_id["DG-K-DUP"]["unsure"])

        # Group 2: already resolved by resolve_similarity_group -> not re-processed by 删3 guard.
        self.assertEqual(by_id["DG-R-SOLO1"]["suggestedTier"], "删除")
        self.assertEqual(by_id["DG-R-SOLO1"]["rule"], "删3")
        self.assertFalse(by_id["DG-R-SOLO1"]["unsure"])
        self.assertEqual(by_id["DG-R-SOLO2"]["suggestedTier"], "删除")
        self.assertEqual(by_id["DG-R-SOLO2"]["rule"], "删1")
        self.assertFalse(by_id["DG-R-SOLO2"]["unsure"])

    def test_r5_info_stored_locally_and_archive_stem_for_item(self) -> None:
        """r5 stores info locally in batch.json (0600); archive_stem_for_item formats & deduplicates via rename_media_file without PII."""
        sample_info = {
            "scene": "校园田径赛",
            "place": "操场北看台",
            "place_why": "横幅标牌",
            "text": ["第18届运动会", "严禁翻越"],
            "numbers": ["号码布 A1023", "车牌 京A88888"],
            "address": "海淀区学院路99号",
            "people": [
                {
                    "where": "前景中央",
                    "look": "短发蓝衣",
                    "doing": "系鞋带",
                    "face": "专注",
                    "name": "张三丰",
                    "is_main": True,
                }
            ],
            "count": "约 4 人",
            "objects": ["钉鞋"],
            "time_hint": "上午晴",
            "event": "校园春季运动会",
            "use": "封面",
            "note": "光线好",
        }
        assets = [
            {
                "localIdentifier": "R5-ITEM-1",
                "creationDate": "2026-12-30T17:30:00Z",  # 2026-12-31 01:30 UTC+8
                "modificationDate": "2026-12-30T17:30:00Z",
                "place": "北操场",
                "preview_b64": _b64(_make_sharp_jpeg(141)),
            },
        ]
        opinions = {
            "R5-ITEM-1": {
                "tier": "完美",
                "flaw": "无",
                "rule": "完1",
                "fix": "无",
                "hit": "光影好看",
                "score": 93,
                "reason": "光影动作俱佳",
                "uncertain": False,
                "picture": "起跑线前俯身系鞋带",
                "info": sample_info,
                "infoTruncated": True,
            },
        }
        launcher, _, _ = self._make_launcher({"authorization": "authorized", "assets": assets})
        res = triage_mod.scan_library(
            since="2026-12-30",
            until="2026-12-31",
            model_opinions=opinions,
            model_name="gemini-helium-high",
            media_root=self.media_root,
            launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: self.fixed_now,
            batch_id="batch-r5-info-local",
        )
        self.assertTrue(res["ok"], res)
        batch_path = Path(res["batch_file"])
        self.assertEqual(stat.S_IMODE(batch_path.stat().st_mode), 0o600)
        batch = json.loads(batch_path.read_text(encoding="utf-8"))
        item = batch["items"][0]
        self.assertEqual(item["info"]["event"], "校园春季运动会")
        self.assertTrue(item.get("infoTruncated"))

        # Read-only archive naming: UTC+8 date + place + info.event + picture; no names/numbers/addresses.
        item_before = json.loads(json.dumps(item, ensure_ascii=False))
        existing = ["20261231_操场北看台_校园春季运动会_起跑线前俯身系鞋带_01.jpg"]
        existing_before = list(existing)

        base_stem = triage_mod.archive_stem_for_item(item)
        self.assertEqual(base_stem, ("20261231_操场北看台_校园春季运动会_起跑线前俯身系鞋带", ()))
        dedup_stem = triage_mod.archive_stem_for_item(item, existing=existing)
        self.assertEqual(dedup_stem, ("20261231_操场北看台_校园春季运动会_起跑线前俯身系鞋带_02", ()))
        burst_stem = triage_mod.archive_stem_for_item(item, existing=[], burst="BURST-1")
        self.assertEqual(burst_stem, ("20261231_操场北看台_校园春季运动会_起跑线前俯身系鞋带_G01-01", ()))
        self.assertEqual(item, item_before)
        self.assertEqual(existing, existing_before)
        for forbidden in ("张三丰", "A1023", "京A88888", "学院路99号", "严禁翻越"):
            self.assertNotIn(forbidden, base_stem[0])
            self.assertNotIn(forbidden, dedup_stem[0])

        # Keep the place when info.event is empty; coordinates & unsafe path chars stripped.
        no_event_item = {
            **item,
            "info": dict(sample_info, event="", place=""),
            "place": "深圳/大鹏湾",
            "picture": "海边/逆光:冲刺",
        }
        self.assertEqual(triage_mod.archive_stem_for_item(no_event_item), ("20261231_深圳_大鹏湾_海边_逆光_冲刺", ("缺事件",)))

        coord_place_item = {
            **item,
            "info": dict(sample_info, event="", place=""),
            "place": "22.5431, 114.0579",
            "picture": "操场跑步",
        }
        self.assertEqual(triage_mod.archive_stem_for_item(coord_place_item), ("20261231_操场跑步", ("缺地点", "缺事件")))

        for shop, text, why in (
            ("厨老家社区厨房", ["厨老家社区厨房"], "餐盘上的字"),
            ("绝味卤肉饭店", ["午餐", "绝味卤肉饭店外卖"], "餐盒上的招牌"),
            ("某某社区厨房", ["某某社区厨房"], "盘边印有“某某社区厨房”，无法确定具体分店地址"),
            ("某某卤肉饭", ["某某卤肉饭"], "餐具和桌贴显示某某卤肉饭"),
            ("某某卤肉饭", ["卤肉饭"], "餐具和桌贴显示某某卤肉饭"),
        ):
            with self.subTest(shop=shop, text=text):
                info = dict(sample_info, place=shop, text=text, place_why=why, event="去屯门")
                meal = dict(item, place="", info=info, picture="吃午饭")
                self.assertEqual(triage_mod.archive_stem_for_item(meal),
                                 ("20261231_去屯门_吃午饭", ("缺地点",)))
                self.assertEqual(triage_mod.archive_stem_for_item(dict(meal, place="香港")),
                                 ("20261231_香港_去屯门_吃午饭", ()))
        for landmark in ("门头", "站牌", "路牌", "建筑名", "站台", "导视"):
            info = dict(sample_info, place="屯门站", text=["屯门站"], place_why=f"拍到了{landmark}", event="去屯门")
            self.assertEqual(triage_mod.archive_stem_for_item(dict(item, place="", info=info, picture="换乘")),
                             ("20261231_屯门站_去屯门_换乘", ()))

        for event in (" ", "日常", "资料留存", "随拍", "记录", "打卡", "留档", " / "):
            with self.subTest(event=event):
                draft = {**item, "place": "北操场", "info": {"event": event}, "picture": "系鞋带"}
                self.assertEqual(triage_mod.archive_stem_for_item(draft),
                                 ("20261231_北操场_系鞋带", ("缺事件",)))
        self.assertEqual(
            triage_mod.archive_stem_for_item({
                **coord_place_item, "info": {"event": "第18届青禾田径赛"}, "picture": "A1023冲线",
            }, existing=[]),
            ("20261231_第18届青禾田径赛_A1023冲线_01", ("缺地点",)),
        )
        self.assertEqual(
            triage_mod.archive_stem_for_item({
                **coord_place_item, "info": {"place": "手机截图", "event": "核对报名结果"},
            }),
            ("20261231_手机截图_核对报名结果_操场跑步", ()),
        )

        # apply_opinions preserves info/infoTruncated across retries, and drops info when switching back to r4.
        vdir = Path(res["batch_dir"]) / "viewing"
        vdir.mkdir(parents=True, mode=0o700)
        (vdir / "opinions.json").write_text(json.dumps(opinions, ensure_ascii=False), encoding="utf-8")
        applied_r5 = triage_mod.apply_opinions("batch-r5-info-local", model_name="gemini-helium-high", media_root=self.media_root)
        self.assertTrue(applied_r5["ok"], applied_r5)
        r5_item = json.loads(Path(applied_r5["batch_file"]).read_text(encoding="utf-8"))["items"][0]
        self.assertEqual(r5_item["info"]["event"], "校园春季运动会")
        self.assertTrue(r5_item.get("infoTruncated"))

        opinions["R5-ITEM-1"]["info"] = dict(
            sample_info, place="厨老家社区厨房", text=["厨老家社区厨房"], place_why="餐盘上的字",
        )
        (vdir / "opinions.json").write_text(json.dumps(opinions, ensure_ascii=False), encoding="utf-8")
        retry = triage_mod.apply_opinions("batch-r5-info-local", model_name="gemini-helium-high", media_root=self.media_root)
        self.assertTrue(retry["ok"], retry)
        retried = json.loads(Path(retry["batch_file"]).read_text(encoding="utf-8"))["items"][0]
        self.assertEqual(retried["info"]["text"], ["厨老家社区厨房"])
        self.assertEqual(triage_mod.archive_stem_for_item(retried)[1], ("缺地点",))

        opinions["R5-ITEM-1"]["info"] = dict(
            sample_info, place="青禾大学", text=["青禾大学"], place_why="讲台校徽及发言台印有青禾大学",
        )
        (vdir / "opinions.json").write_text(json.dumps(opinions, ensure_ascii=False), encoding="utf-8")
        restored = triage_mod.apply_opinions("batch-r5-info-local", model_name="gemini-helium-high", media_root=self.media_root)
        self.assertTrue(restored["ok"], restored)
        restored_item = json.loads(Path(restored["batch_file"]).read_text(encoding="utf-8"))["items"][0]
        self.assertEqual(triage_mod.archive_stem_for_item(restored_item),
                         ("20261231_青禾大学_校园春季运动会_起跑线前俯身系鞋带", ()))

        r4_opinions = {"R5-ITEM-1": {k: v for k, v in opinions["R5-ITEM-1"].items() if k not in ("info", "infoTruncated")}}
        (vdir / "opinions.json").write_text(json.dumps(r4_opinions, ensure_ascii=False), encoding="utf-8")
        applied_r4 = triage_mod.apply_opinions("batch-r5-info-local", model_name="gemini-helium-high", media_root=self.media_root)
        self.assertTrue(applied_r4["ok"], applied_r4)
        r4_item = json.loads(Path(applied_r4["batch_file"]).read_text(encoding="utf-8"))["items"][0]
        self.assertNotIn("info", r4_item)
        self.assertNotIn("infoTruncated", r4_item)
        self.assertEqual(triage_mod.archive_stem_for_item(r4_item)[1], ("缺地点", "缺事件"))


if __name__ == "__main__":
    unittest.main()


def test_shown_keep_matches_human_despite_cut_suggestion():
    bucket = triage_mod._empty_stats_bucket()
    triage_mod._add_to_stats(bucket, {"suggestedTier": "建议删", "shownTier": "可能有用",
                                      "humanTier": "可能有用", "toEdit": True})
    assert bucket["overridden_count"] == bucket["rescued_from_delete_count"] == 0
    assert bucket["unknown_shown_count"] == 0


def test_phone_naming_validation_and_fingerprint():
    row = dict.fromkeys(("submissionId", "localIdentifier", "modificationDate", "modelName",
                         "suggestedTier", "suggestedReason", "humanTier", "overrideReason", "reviewMode"), "")
    assert triage_mod._decision_fingerprint(row) == triage_mod.stable_json_hash(row)
    changed = dict(row, naming={"picture": "号码布2026", "seq": None})
    assert triage_mod._valid_phone_fields(changed)
    assert triage_mod._decision_fingerprint(changed) != triage_mod._decision_fingerprint(row)
    for bad in ({}, {"seq": True}, {"seq": 1000}, {"time": "24:00"}, {"date": "2026-02-29"},
                {"event": "路径/文件"}, {"place": "a@b.test"}, {"picture": "坏\n名"}, {"dest": "photo"}):
        assert not triage_mod._valid_phone_fields({"naming": bad})

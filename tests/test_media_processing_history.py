"""End-to-end tests for media_ops.processing_history (F09).

Uses real Pillow images, real ffmpeg videos, real temp archive/work/external-disk
directories, _TempTrashBackend, and real subprocess os._exit(9) crash tests.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atomic_write import write_json_atomic, write_text_atomic
from intake import asset_library_index as ali
from intake import project_usage
from media import file_sha256, now_iso
from media_ops import processing_history as ph
from studio.desk import jobs
from studio.desk.registry import Registry
from studio.project_store import ProjectStore
from studio.routes import footage
from tests.test_inbox_walkthrough import _TempTrashBackend


def _make_distinct_photo(
    path: Path,
    pattern: int,
    *,
    size: tuple[int, int] = (240, 180),
    exif_dt: str | None = None,
    software: str | None = None,
) -> Path:
    """Generate a visually distinct synthetic photo whose dHash differs strongly by pattern."""
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = size
    img = Image.new("RGB", size, (40, 40, 40))
    draw = ImageDraw.Draw(img)

    # Strong low-frequency structural layouts so dHash distances between patterns are large.
    if pattern == 0:
        draw.rectangle([0, 0, w // 2, h], fill=(235, 220, 190))
        draw.rectangle([w // 2, 0, w, h], fill=(25, 45, 95))
        draw.ellipse([w // 4, h // 4, 3 * w // 4, 3 * h // 4], fill=(180, 70, 50))
    elif pattern == 1:
        draw.rectangle([0, 0, w, h // 2], fill=(30, 160, 220))
        draw.rectangle([0, h // 2, w, h], fill=(220, 180, 60))
        draw.polygon([(0, h), (w // 2, h // 6), (w, h)], fill=(40, 90, 40))
    elif pattern == 2:
        for i in range(4):
            color = (240, 240, 240) if i % 2 == 0 else (20, 20, 60)
            draw.rectangle([0, i * h // 4, w, (i + 1) * h // 4], fill=color)
        draw.rectangle([w // 3, 0, 2 * w // 3, h], fill=(200, 60, 120))
    elif pattern == 3:
        draw.rectangle([0, 0, w, h], fill=(20, 30, 50))
        draw.polygon([(0, 0), (w, 0), (0, h)], fill=(240, 200, 80))
        draw.rectangle([w // 2, h // 2, w, h], fill=(60, 200, 160))
    elif pattern == 4:
        draw.rectangle([0, 0, w, h], fill=(230, 230, 235))
        draw.rectangle([0, 0, w // 3, h // 2], fill=(25, 25, 35))
        draw.rectangle([2 * w // 3, h // 2, w, h], fill=(180, 40, 40))
        draw.ellipse([w // 4, h // 5, w // 2 + 20, 4 * h // 5], fill=(40, 120, 210))
    elif pattern == 5:
        for x in range(0, w, w // 4):
            color = (230, 90, 30) if (x // (w // 4)) % 2 == 0 else (30, 40, 100)
            draw.rectangle([x, 0, x + w // 4, h], fill=color)
        draw.rectangle([0, h // 3, w, 2 * h // 3], fill=(240, 240, 220))
    else:
        # Pattern 6+: deterministic asymmetric blocks
        rng_col = ((pattern * 73) % 200 + 30, (pattern * 41) % 200 + 30, (pattern * 109) % 200 + 30)
        draw.rectangle([0, 0, w, h], fill=rng_col)
        draw.rectangle([0, 0, w // 2, h // 2], fill=(245 - rng_col[0], 245 - rng_col[1], rng_col[2]))
        draw.polygon([(w, 0), (w, h), (w // 3, h)], fill=(25, 25, 25))

    exif = img.getexif()
    if exif_dt:
        exif[306] = exif_dt
        exif[36867] = exif_dt
    if software:
        exif[305] = software
    exif_bytes = exif.tobytes() if (exif_dt or software) else None
    fmt = "PNG" if path.suffix.lower() == ".png" else "JPEG"
    save_kwargs = {"quality": 92} if fmt == "JPEG" else {}
    if exif_bytes and fmt == "JPEG":
        save_kwargs["exif"] = exif_bytes
    if software and fmt == "PNG":
        from PIL import PngImagePlugin

        pnginfo = PngImagePlugin.PngInfo()
        pnginfo.add_text("Software", software)
        save_kwargs["pnginfo"] = pnginfo
    img.save(path, fmt, **save_kwargs)
    return path


def _retouch_photo(
    src: Path,
    dest: Path,
    *,
    brightness: float = 1.22,
    blur_radius: float = 0.8,
    exif_dt: str | None = None,
    software: str | None = "Wink",
    crop_box: tuple[int, int, int, int] | None = None,
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as img:
        out = img.convert("RGB")
        if crop_box is not None:
            out = out.crop(crop_box)
        out = ImageEnhance.Brightness(out).enhance(brightness)
        if blur_radius > 0:
            out = out.filter(ImageFilter.GaussianBlur(radius=blur_radius))
        fmt = "PNG" if dest.suffix.lower() == ".png" else "JPEG"
        save_kwargs = {"quality": 90} if fmt == "JPEG" else {}
        if fmt == "JPEG":
            exif = img.getexif()
            if exif_dt is not None:
                exif[306] = exif_dt
                exif[36867] = exif_dt
            if software is not None:
                exif[305] = software
            elif 305 in exif:
                del exif[305]
            save_kwargs["exif"] = exif.tobytes()
        elif software:
            from PIL import PngImagePlugin

            pnginfo = PngImagePlugin.PngInfo()
            pnginfo.add_text("Software", software)
            save_kwargs["pnginfo"] = pnginfo
        out.save(dest, fmt, **save_kwargs)
    return dest


def _make_video(
    path: Path,
    *,
    duration_s: float = 2.0,
    creation_time: str = "2026-12-01T10:00:00Z",
    software: str | None = None,
    brightness: float = 0.0,
) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required for test_media_processing_history")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Use testsrc2 pattern so frames at 10%/50%/90% have rich distinct structure.
    vf = f"eq=brightness={brightness:.2f}" if brightness else "null"
    cmd = [
        ffmpeg, "-nostdin", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=size=160x120:rate=10:duration={duration_s}",
        "-vf", vf,
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28", "-pix_fmt", "yuv420p",
        "-metadata", f"creation_time={creation_time}",
    ]
    if software:
        cmd.extend(["-metadata", f"software={software}"])
    cmd.extend(["-movflags", "use_metadata_tags"])
    cmd.append(str(path))
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0 or not path.is_file():
        raise RuntimeError(f"ffmpeg failed ({res.returncode}): {res.stderr}")
    return path


def _make_return_id(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]


def _write_receipt(state_dir: Path, path: Path, *, seed: str, from_kind: str = "drop", project_id: str | None = None) -> str:
    rid = _make_return_id(seed)
    receipt = {
        "returnId": rid,
        "name": path.name,
        "path": str(path),
        "sha256": file_sha256(path),
        "bytes": path.stat().st_size,
        "from": from_kind,
        "projectId": project_id,
        "at": now_iso(),
    }
    write_json_atomic(state_dir / "returned" / f"{rid}.json", receipt, fsync=True)
    return rid


def _wait_job(app: SimpleNamespace, job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        view = jobs.show_job(app, job_id)
        if view["state"] in ("done", "failed", "stopped", "interrupted"):
            return view
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish within {timeout}s")


def _build_env(base: Path) -> tuple[SimpleNamespace, Path, Path, Path, Path, _TempTrashBackend]:
    media_root = base / "media-root"
    archive_root = base / "archive"
    state_dir = base / "state"
    trash_dir = base / "trash"
    for d in (media_root, archive_root, state_dir, trash_dir):
        d.mkdir(parents=True, exist_ok=True)
    (archive_root / "2026-12").mkdir(parents=True, exist_ok=True)
    store = ProjectStore(state_dir)
    trash = _TempTrashBackend(trash_dir)
    index_path = state_dir / "asset-library" / ali.INDEX_NAME
    app = SimpleNamespace(
        store=store,
        media_root=media_root,
        asset_index_path=index_path,
        trash_backend=trash,
        resolve_archive_location=lambda loc_id: archive_root if loc_id == "ext-1" else None,
    )
    return app, media_root, archive_root, state_dir, index_path, trash


def _add_asset_to_index(
    index_path: Path,
    *,
    asset_id: str,
    title: str,
    rel_path: str,
    disk_path: Path,
    location_id: str = "ext-1",
    captured_at: str | None = None,
    place: str | None = "上海",
    facts: str = "蓝天下的街道",
    tags: list[dict] | None = None,
    live_photo_id: str | None = None,
    category: str = "photo",
) -> str:
    sha = file_sha256(disk_path)
    size = disk_path.stat().st_size
    with ali._locked(index_path):
        index = ali.load_index(index_path)
        record = {
            "asset_id": asset_id,
            "title": title,
            "category": category,
            "public_status": "private",
            "card_path": f"cards/{asset_id}.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "archive",
            "source_relative_path": rel_path,
            "source_sha256": sha,
            "source_size": size,
            "notes": "",
            "uses": [],
            "cuts": [],
            "tags": tags if tags is not None else [{"category": "what", "value": "街景", "source": "human"}],
            "facts": facts,
            "locations": [{"locationId": location_id, "path": rel_path, "kind": "original", "verified": True, "sha256": sha}],
            "processing": [],
            "livePhotoId": live_photo_id,
            "originalFilename": disk_path.name,
        }
        if place is not None:
            record["place"] = place
        if captured_at is not None:
            record["capturedAt"] = captured_at
        updated, _ = ali.upsert_asset(index, record)
        ali._write(index_path, updated)
    return sha


def _create_project_with_copy(
    app: SimpleNamespace,
    base: Path,
    *,
    project_id: str,
    title: str,
    asset_id: str,
    src_path: Path,
    copy_rel: str,
) -> tuple[str, Path, Path]:
    ws = base / "works" / project_id
    ws.mkdir(parents=True, exist_ok=True)
    proj = app.store.create_project(title=title, local_workspace=str(ws))
    real_pid = str(proj["id"])
    copy_path = ws / copy_rel
    copy_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_path, copy_path)
    sha = file_sha256(copy_path)
    usage_doc = {
        "schema_version": 1,
        "revision": 1,
        "updated_at": now_iso(),
        "items": [
            {
                "relPath": copy_rel,
                "assetId": asset_id,
                "sha256": sha,
                "size": copy_path.stat().st_size,
                "ranges": [],
                "receiptIds": ["rcpt-1"],
            }
        ],
    }
    write_json_atomic(ws / project_usage.MATERIAL_USAGE_RELPATH, usage_doc, fsync=True)
    return real_pid, ws, copy_path


def _register_footage_registry() -> Registry:
    reg = Registry()
    footage.register(reg)
    return reg


def _call_op(reg: Registry, app: SimpleNamespace, op: str, body: dict) -> tuple[int, dict]:
    ctx = SimpleNamespace(app=app, headers={"Idempotency-Key": str(body.get("key") or "k-test")})
    return reg.dispatch(ctx, op, body)


def _crash_subprocess(base: Path, action: str, target_id: str, crash_at: str) -> int:
    code = r"""
import os, sys
from pathlib import Path
from types import SimpleNamespace
base = Path(sys.argv[1])
action = sys.argv[2]
target_id = sys.argv[3]
crash_at = sys.argv[4]
sys.path.insert(0, str(Path(sys.argv[5])))
sys.path.insert(0, str(Path(sys.argv[6])))
from intake import asset_library_index as ali
from media_ops import processing_history as ph
from studio.project_store import ProjectStore
from tests.test_inbox_walkthrough import _TempTrashBackend

state_dir = base / "state"
archive_root = base / "archive"
media_root = base / "media-root"
trash = _TempTrashBackend(base / "trash")
store = ProjectStore(state_dir)
app = SimpleNamespace(
    store=store,
    media_root=media_root,
    asset_index_path=state_dir / "asset-library" / ali.INDEX_NAME,
    trash_backend=trash,
    resolve_archive_location=lambda loc_id: archive_root if loc_id == "ext-1" else None,
)
def hook(step, ident):
    if step == crash_at:
        os._exit(9)
if action == "swap":
    ph.swap_in(app, [target_id], key=f"crash-{crash_at}", _after_step=hook)
elif action == "undo":
    ph.undo_swap(app, target_id, _after_step=hook)
"""
    proc = subprocess.run(
        [sys.executable, "-c", code, str(base), action, target_id, crash_at, str(SCRIPTS), str(ROOT)],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode


class ProcessingHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.app, self.media_root, self.archive_root, self.state_dir, self.index_path, self.trash = _build_env(self.base)
        self.repaired_dir = self.media_root / "修好的"
        self.repaired_dir.mkdir(parents=True, exist_ok=True)

    def test_match_six_photos_and_video_burst_and_same_name_mismatch(self) -> None:
        # 6 distinct photos + 1 real video
        photo_ids: list[str] = []
        exif_times = [f"2026:12:01 10:0{i}:00" for i in range(6)]
        iso_times = [f"2026-12-01T10:0{i}:00Z" for i in range(6)]
        orig_paths: list[Path] = []
        for i in range(6):
            p = self.archive_root / "2026-12" / f"IMG_100{i}.jpg"
            _make_distinct_photo(p, i, exif_dt=exif_times[i])
            aid = f"asset_photo_{i}"
            _add_asset_to_index(self.index_path, asset_id=aid, title=f"照片{i}", rel_path=f"2026-12/{p.name}", disk_path=p, captured_at=iso_times[i])
            photo_ids.append(aid)
            orig_paths.append(p)

        vid_orig = self.archive_root / "2026-12" / "CLIP_001.mp4"
        _make_video(vid_orig, duration_s=2.0, creation_time="2026-12-01T11:00:00Z")
        _add_asset_to_index(
            self.index_path, asset_id="asset_vid_1", title="视频1",
            rel_path="2026-12/CLIP_001.mp4", disk_path=vid_orig,
            captured_at="2026-12-01T11:00:00Z", category="video",
        )

        # 5 photos: brighten, denoise, rename -> all must match back as ready with picture + time evidence
        return_ids: list[str] = []
        for i in range(5):
            ret_p = self.repaired_dir / f"renamed_out_{i}.jpg"
            _retouch_photo(orig_paths[i], ret_p, brightness=1.2, blur_radius=0.8, exif_dt=exif_times[i], software="Wink" if i < 3 else None)
            return_ids.append(_write_receipt(self.state_dir, ret_p, seed=f"ret-p-{i}"))

        # 1 video: brightened + renamed -> ready
        vid_ret = self.repaired_dir / "clip_final_wink.mp4"
        _make_video(vid_ret, duration_s=2.0, creation_time="2026-12-01T11:00:00Z", software="Wink", brightness=0.12)
        return_ids.append(_write_receipt(self.state_dir, vid_ret, seed="ret-vid-1"))

        # Same name as photo 5, completely different picture (horizontal bright-to-dark gradient,
        # Hamming distance 52-58 from all 6 photos; avoids high-frequency checkerboard aliasing to flat gray)
        # -> MUST NOT match ready
        mismatch_p = self.repaired_dir / "IMG_1005_已修.jpg"
        img = Image.new("RGB", (240, 180), (10, 10, 10))
        d = ImageDraw.Draw(img)
        for x in range(240):
            val = int(250 * (239 - x) / 239)
            d.line([(x, 0), (x, 179)], fill=(val, val, val))
        exif = img.getexif()
        exif[306] = "2026:12:05 12:00:00"
        exif[36867] = "2026:12:05 12:00:00"
        img.save(mismatch_p, "JPEG", quality=92, exif=exif.tobytes())
        mismatch_rid = _write_receipt(self.state_dir, mismatch_p, seed="ret-mismatch")
        return_ids.append(mismatch_rid)

        res = ph.match_returned(self.app, return_ids)
        pairs = res["pairs"]
        self.assertEqual(len(pairs), 7)

        for i in range(5):
            pair = pairs[i]
            self.assertEqual(pair["state"], "ready", pair)
            self.assertEqual(pair["original"]["assetId"], photo_ids[i])
            self.assertIn("picture", pair["evidence"])
            self.assertIn("time", pair["evidence"])
            if i < 3:
                self.assertEqual(pair["returned"]["software"], "Wink")
            else:
                # Missing metadata must stay None, never guessed.
                self.assertIsNone(pair["returned"]["software"])

        vid_pair = pairs[5]
        self.assertEqual(vid_pair["state"], "ready", vid_pair)
        self.assertEqual(vid_pair["original"]["assetId"], "asset_vid_1")
        self.assertIn("picture", vid_pair["evidence"])
        self.assertEqual(vid_pair["returned"]["software"], "Wink")

        mismatch_pair = pairs[6]
        self.assertNotEqual(mismatch_pair["state"], "ready", mismatch_pair)
        self.assertEqual(mismatch_pair["state"], "unknown", mismatch_pair)
        self.assertIsNone(mismatch_pair["original"])

        # Burst pair: two nearly identical photos captured within 1 second -> unsure with up to 3 candidates
        burst_a = self.archive_root / "2026-12" / "IMG_2001.jpg"
        burst_b = self.archive_root / "2026-12" / "IMG_2002.jpg"
        _make_distinct_photo(burst_a, 10, exif_dt="2026:12:02 09:00:00")
        _retouch_photo(burst_a, burst_b, brightness=1.03, blur_radius=0.3, exif_dt="2026:12:02 09:00:01", software=None)
        _add_asset_to_index(self.index_path, asset_id="asset_burst_a", title="连拍A", rel_path="2026-12/IMG_2001.jpg", disk_path=burst_a, captured_at="2026-12-02T09:00:00Z")
        _add_asset_to_index(self.index_path, asset_id="asset_burst_b", title="连拍B", rel_path="2026-12/IMG_2002.jpg", disk_path=burst_b, captured_at="2026-12-02T09:00:01Z")

        burst_ret = self.repaired_dir / "burst_out.jpg"
        _retouch_photo(burst_a, burst_ret, brightness=1.08, blur_radius=0.4, exif_dt="2026:12:02 09:00:00", software="Wink")
        burst_rid = _write_receipt(self.state_dir, burst_ret, seed="ret-burst")
        burst_pair = ph.match_returned(self.app, [burst_rid])["pairs"][0]
        self.assertEqual(burst_pair["state"], "unsure", burst_pair)
        self.assertGreaterEqual(len(burst_pair["candidates"]), 2)
        self.assertLessEqual(len(burst_pair["candidates"]), 3)

        # Cropped aspect ratio downgrades ready -> unsure
        cropped_ret = self.repaired_dir / "IMG_1000_cropped.jpg"
        _retouch_photo(orig_paths[0], cropped_ret, brightness=1.05, blur_radius=0.0, crop_box=(0, 0, 120, 180), exif_dt=exif_times[0])
        cropped_rid = _write_receipt(self.state_dir, cropped_ret, seed="ret-cropped")
        cropped_pair = ph.match_returned(self.app, [cropped_rid])["pairs"][0]
        self.assertNotEqual(cropped_pair["state"], "ready", cropped_pair)

    def test_swap_twice_undo_and_double_hash_budget(self) -> None:
        orig_p = self.archive_root / "2026-12" / "IMG_3001.jpg"
        _make_distinct_photo(orig_p, 2, exif_dt="2026:12:01 12:00:00")
        orig_sha = _add_asset_to_index(
            self.index_path, asset_id="asset_orig_3001", title="咖啡店",
            rel_path="2026-12/IMG_3001.jpg", disk_path=orig_p,
            captured_at="2026-12-01T12:00:00Z", place="杭州", facts="窗边光",
            tags=[{"category": "what", "value": "咖啡", "source": "human"}],
        )
        orig_mtime_ns = orig_p.stat().st_mtime_ns
        pid1, ws, copy_path = _create_project_with_copy(
            self.app, self.base, project_id="proj-1", title="咖啡Vlog",
            asset_id="asset_orig_3001", src_path=orig_p, copy_rel="media/IMG_3001.jpg",
        )

        # First edit
        ret1 = self.repaired_dir / "IMG_3001_wink.jpg"
        _retouch_photo(orig_p, ret1, brightness=1.18, blur_radius=0.5, exif_dt="2026:12:01 12:00:00", software="Wink")
        ret1_sha = file_sha256(ret1)
        rid1 = _write_receipt(self.state_dir, ret1, seed="swap-1")
        pair1 = ph.match_returned(self.app, [rid1])["pairs"][0]
        self.assertEqual(pair1["state"], "ready")
        self.assertEqual(pair1["usedIn"], [{"projectId": pid1, "title": "咖啡Vlog"}])

        # Verify file_sha256 is not redundantly called on ret1 during swap_in
        hash_calls: list[str] = []
        real_sha = ph.file_sha256

        def spy_sha(p, *a, **kw):
            hash_calls.append(str(Path(p).name))
            return real_sha(p, *a, **kw)

        with mock.patch.object(ph, "file_sha256", side_effect=spy_sha):
            res1 = ph.swap_in(self.app, [pair1["pairId"]], key="k-swap-1")

        self.assertEqual(hash_calls.count(ret1.name), 0, "returned file should be hashed once during streaming copy, not via extra file_sha256")
        sw1 = res1["swapped"][0]
        self.assertEqual(sw1["fileName"], "IMG_3001_已修.jpg")
        self.assertTrue((self.archive_root / "2026-12" / "IMG_3001_已修.jpg").is_file())
        self.assertEqual(file_sha256(copy_path), ret1_sha)
        # Original untouched
        self.assertEqual(file_sha256(orig_p), orig_sha)
        self.assertEqual(orig_p.stat().st_mtime_ns, orig_mtime_ns)

        # Index carries original fields + facts note
        idx = ali.load_index(self.index_path)
        repaired1_asset = ali.get_asset(idx, sw1["assetId"])
        self.assertIsNotNone(repaired1_asset)
        self.assertEqual(repaired1_asset["place"], "杭州")
        self.assertEqual(repaired1_asset["capturedAt"], "2026-12-01T12:00:00Z")
        self.assertEqual(repaired1_asset["versions"][-1]["originalAssetId"], "asset_orig_3001")
        self.assertIn("照原片写的", repaired1_asset["versions"][-1]["facts"])
        self.assertEqual(repaired1_asset["tags"], ["咖啡"])

        # Usage updated
        _, usage_doc = project_usage.load_material_usage(ws)
        self.assertEqual(usage_doc["items"][0]["assetId"], sw1["assetId"])
        self.assertEqual(usage_doc["items"][0]["sha256"], ret1_sha)

        # Second edit -> IMG_3001_已修02.jpg, usedIn finds proj-1 via lineage, work copy updates to ret2
        ret2 = self.repaired_dir / "IMG_3001_meitu.jpg"
        _retouch_photo(orig_p, ret2, brightness=1.32, blur_radius=0.8, exif_dt="2026:12:01 12:00:00", software="美图秀秀")
        ret2_sha = file_sha256(ret2)
        rid2 = _write_receipt(self.state_dir, ret2, seed="swap-2")
        pair2 = ph.match_returned(self.app, [rid2])["pairs"][0]
        self.assertEqual(pair2["state"], "ready")
        self.assertEqual(pair2["usedIn"], [{"projectId": pid1, "title": "咖啡Vlog"}])
        res2 = ph.swap_in(self.app, [pair2["pairId"]], key="k-swap-2")
        sw2 = res2["swapped"][0]
        self.assertEqual(sw2["fileName"], "IMG_3001_已修02.jpg")
        self.assertTrue((self.archive_root / "2026-12" / "IMG_3001_已修02.jpg").is_file())
        self.assertEqual(file_sha256(copy_path), ret2_sha)
        _, usage_doc2 = project_usage.load_material_usage(ws)
        self.assertEqual(usage_doc2["items"][0]["assetId"], sw2["assetId"])
        self.assertEqual(usage_doc2["items"][0]["sha256"], ret2_sha)

        # Studio own processing record + history check = 4 entries (original + studio + edit1 + edit2)
        ph.record_processing(
            self.app,
            asset_id="asset_orig_3001",
            software="制作台",
            action="去暗角",
            result_sha256=orig_sha,
            at="2026-12-01T12:05:00Z",
        )
        hist = ph.history(self.app, "asset_orig_3001")
        self.assertEqual(len(hist), 4, hist)
        self.assertEqual(hist[0]["action"], "原片")
        self.assertEqual(sum(1 for h in hist if h["current"]), 1)
        self.assertTrue(hist[-1]["current"])

        # Undo swap 1 while swap 2 is still active -> blocked with "先撤回后面那一次"
        with self.assertRaises(ph.ProcessingHistoryError) as undo_block:
            ph.undo_swap(self.app, sw1["swapId"])
        self.assertEqual(undo_block.exception.status, 409)
        self.assertIn("先撤回后面那一次", undo_block.exception.message)
        self.assertEqual(file_sha256(copy_path), ret2_sha)

        # Undo swap 2 -> work copy restored to swap 1 (NOT original!), index removes repaired2, _已修02 trashed
        undo_res2 = ph.undo_swap(self.app, sw2["swapId"])
        self.assertEqual(len(undo_res2["restored"]), 1)
        self.assertEqual(file_sha256(copy_path), ret1_sha)
        _, usage_after2 = project_usage.load_material_usage(ws)
        self.assertEqual(usage_after2["items"][0]["assetId"], sw1["assetId"])
        self.assertEqual(usage_after2["items"][0]["sha256"], ret1_sha)
        idx_after2 = ali.load_index(self.index_path)
        self.assertIsNone(ali.get_asset(idx_after2, sw2["assetId"]))
        self.assertIsNotNone(ali.get_asset(idx_after2, sw1["assetId"]))
        self.assertFalse((self.archive_root / "2026-12" / "IMG_3001_已修02.jpg").exists())

        # Now undo swap 1 -> work copy restored to original, index removes repaired1, _已修 trashed
        undo_res = ph.undo_swap(self.app, sw1["swapId"])
        self.assertEqual(len(undo_res["restored"]), 1)
        self.assertEqual(file_sha256(copy_path), orig_sha)
        _, usage_after = project_usage.load_material_usage(ws)
        self.assertEqual(usage_after["items"][0]["assetId"], "asset_orig_3001")
        self.assertEqual(usage_after["items"][0]["sha256"], orig_sha)
        idx_after = ali.load_index(self.index_path)
        self.assertIsNone(ali.get_asset(idx_after, sw1["assetId"]))
        self.assertFalse((self.archive_root / "2026-12" / "IMG_3001_已修.jpg").exists())
        self.assertTrue(len(self.trash.remaining_files()) >= 2)

    def test_crash_recovery_swap_and_undo(self) -> None:
        orig_p = self.archive_root / "2026-12" / "IMG_4001.jpg"
        _make_distinct_photo(orig_p, 3, exif_dt="2026:12:03 10:00:00")
        orig_sha = _add_asset_to_index(
            self.index_path, asset_id="asset_crash", title="断电测试",
            rel_path="2026-12/IMG_4001.jpg", disk_path=orig_p, captured_at="2026-12-03T10:00:00Z",
        )
        crash_pid, ws, copy_path = _create_project_with_copy(
            self.app, self.base, project_id="proj-crash", title="断电作品",
            asset_id="asset_crash", src_path=orig_p, copy_rel="media/IMG_4001.jpg",
        )
        ret = self.repaired_dir / "IMG_4001_edited.jpg"
        _retouch_photo(orig_p, ret, brightness=1.15, exif_dt="2026:12:03 10:00:00", software="Wink")
        ret_sha = file_sha256(ret)
        rid = _write_receipt(self.state_dir, ret, seed="crash-swap")
        pair = ph.match_returned(self.app, [rid])["pairs"][0]

        for crash_at in ("after_prepare", "after_archive_copy", "after_index_write_before_journal", "after_index_update", f"after_project_file:{crash_pid}"):
            rc = _crash_subprocess(self.base, "swap", pair["pairId"], crash_at)
            self.assertEqual(rc, 9, f"expected crash exit 9 at {crash_at}, got {rc}")
            ph.recover_swaps(self.app)
            idx = ali.load_index(self.index_path)
            repaired_children = [a for a in idx["assets"] if a["versions"][-1].get("originalAssetId") == "asset_crash"]
            _, usage_doc = project_usage.load_material_usage(ws)
            copy_sha = file_sha256(copy_path)
            self.assertEqual(list((self.archive_root / "2026-12").glob("*.mend.tmp")), [], crash_at)
            self.assertEqual(list((ws / "media").glob("*.mend.tmp")), [], crash_at)
            if crash_at in ("after_prepare", "after_archive_copy"):
                # Must be completely rolled back
                self.assertEqual(repaired_children, [], crash_at)
                self.assertEqual(copy_sha, orig_sha, crash_at)
                self.assertEqual(usage_doc["items"][0]["sha256"], orig_sha, crash_at)
                self.assertFalse((self.archive_root / "2026-12" / "IMG_4001_已修.jpg").exists(), crash_at)
            else:
                # Must be completely finished (including after_index_write_before_journal!)
                self.assertEqual(len(repaired_children), 1, crash_at)
                self.assertEqual(copy_sha, ret_sha, crash_at)
                self.assertEqual(usage_doc["items"][0]["sha256"], ret_sha, crash_at)
                self.assertTrue((self.archive_root / "2026-12" / "IMG_4001_已修.jpg").is_file(), crash_at)
                # Undo cleanly before next crash test
                pair_now = json.loads((self.state_dir / "returned-swaps" / "pairs" / f"{pair['pairId']}.json").read_text())
                ph.undo_swap(self.app, pair_now["swapId"])
                self.assertEqual(file_sha256(copy_path), orig_sha)

        # Now do a full swap and crash during undo
        res = ph.swap_in(self.app, [pair["pairId"]], key="k-for-undo-crash")
        swap_id = res["swapped"][0]["swapId"]
        rc = _crash_subprocess(self.base, "undo", swap_id, f"after_undo_project_file:{crash_pid}")
        self.assertEqual(rc, 9)
        ph.recover_swaps(self.app)
        self.assertEqual(file_sha256(copy_path), orig_sha)
        _, usage_doc = project_usage.load_material_usage(ws)
        self.assertEqual(usage_doc["items"][0]["sha256"], orig_sha)
        idx = ali.load_index(self.index_path)
        self.assertEqual([a for a in idx["assets"] if a["versions"][-1].get("originalAssetId") == "asset_crash"], [])

    def test_extension_mismatch_video_shorter_copy_changed_and_busy(self) -> None:
        # 1. Extension mismatch (.jpg -> .png) -> alongside, needsRelink=True
        orig_img = self.archive_root / "2026-12" / "IMG_5001.jpg"
        _make_distinct_photo(orig_img, 4, exif_dt="2026:12:04 10:00:00")
        orig_img_sha = _add_asset_to_index(
            self.index_path, asset_id="asset_ext", title="扩展名测试",
            rel_path="2026-12/IMG_5001.jpg", disk_path=orig_img, captured_at="2026-12-04T10:00:00Z",
        )
        _pid_g, ws, img_copy = _create_project_with_copy(
            self.app, self.base, project_id="proj-guard", title="保护测试",
            asset_id="asset_ext", src_path=orig_img, copy_rel="media/IMG_5001.jpg",
        )
        ret_png = self.repaired_dir / "IMG_5001_已修.png"
        _retouch_photo(orig_img, ret_png, brightness=1.1, software="Wink")
        rid_png = _write_receipt(self.state_dir, ret_png, seed="ext-png")
        pair_png = ph.match_returned(self.app, [rid_png])["pairs"][0]
        # PNG loses EXIF dt in our helper so choose manually if unsure
        if pair_png["state"] != "ready":
            pair_png = ph.choose_pair(self.app, pair_png["pairId"], "asset_ext")
        res_png = ph.swap_in(self.app, [pair_png["pairId"]], key="k-ext-png")["swapped"][0]
        self.assertTrue(res_png["needsRelink"])
        self.assertEqual(file_sha256(img_copy), orig_img_sha)
        self.assertTrue((ws / "media" / "IMG_5001_已修.png").is_file())

        # 2. Video shorter by 1 second -> alongside, needsRelink=True
        orig_vid = self.archive_root / "2026-12" / "CLIP_5002.mp4"
        _make_video(orig_vid, duration_s=3.0, creation_time="2026-12-04T11:00:00Z")
        orig_vid_sha = _add_asset_to_index(
            self.index_path, asset_id="asset_short_vid", title="短视频测试",
            rel_path="2026-12/CLIP_5002.mp4", disk_path=orig_vid, captured_at="2026-12-04T11:00:00Z", category="video",
        )
        _pid_v, ws_v, vid_copy = _create_project_with_copy(
            self.app, self.base, project_id="proj-vid", title="视频作品",
            asset_id="asset_short_vid", src_path=orig_vid, copy_rel="media/CLIP_5002.mp4",
        )
        short_vid = self.repaired_dir / "CLIP_5002_short.mp4"
        _make_video(short_vid, duration_s=2.0, creation_time="2026-12-04T11:00:00Z", software="Wink")
        rid_sv = _write_receipt(self.state_dir, short_vid, seed="short-vid")
        pair_sv = ph.match_returned(self.app, [rid_sv])["pairs"][0]
        pair_sv = ph.choose_pair(self.app, pair_sv["pairId"], "asset_short_vid")
        res_sv = ph.swap_in(self.app, [pair_sv["pairId"]], key="k-short-vid")["swapped"][0]
        self.assertTrue(res_sv["needsRelink"])
        self.assertEqual(file_sha256(vid_copy), orig_vid_sha)
        self.assertTrue((ws_v / "media" / "CLIP_5002_已修.mp4").is_file())

        # 3. Copy modified by user -> skipped with copy_changed
        orig_mod = self.archive_root / "2026-12" / "IMG_5003.jpg"
        _make_distinct_photo(orig_mod, 5, exif_dt="2026:12:04 12:00:00")
        _add_asset_to_index(
            self.index_path, asset_id="asset_mod", title="已改副本",
            rel_path="2026-12/IMG_5003.jpg", disk_path=orig_mod, captured_at="2026-12-04T12:00:00Z",
        )
        _pid_m, ws_m, mod_copy = _create_project_with_copy(
            self.app, self.base, project_id="proj-mod", title="修改作品",
            asset_id="asset_mod", src_path=orig_mod, copy_rel="media/IMG_5003.jpg",
        )
        _retouch_photo(mod_copy, mod_copy, brightness=0.8)  # user modified copy
        ret_mod = self.repaired_dir / "IMG_5003_wink.jpg"
        _retouch_photo(orig_mod, ret_mod, brightness=1.15, exif_dt="2026:12:04 12:00:00")
        rid_mod = _write_receipt(self.state_dir, ret_mod, seed="mod-copy")
        pair_mod = ph.match_returned(self.app, [rid_mod])["pairs"][0]
        res_mod = ph.swap_in(self.app, [pair_mod["pairId"]], key="k-mod-copy")["swapped"][0]
        self.assertEqual(res_mod["skippedProjects"][0]["code"], "copy_changed")

        # 4. Busy project -> skipped with in_use
        draft_dir = ws_m / "draft-project"
        draft_dir.mkdir(parents=True, exist_ok=True)
        write_text_atomic(draft_dir / "concat.lock", "busy")
        orig_busy = self.archive_root / "2026-12" / "IMG_5004.jpg"
        _make_distinct_photo(orig_busy, 6, exif_dt="2026:12:04 13:00:00")
        _add_asset_to_index(
            self.index_path, asset_id="asset_busy", title="正开着",
            rel_path="2026-12/IMG_5004.jpg", disk_path=orig_busy, captured_at="2026-12-04T13:00:00Z",
        )
        _pid_b, ws_b, _ = _create_project_with_copy(
            self.app, self.base, project_id="proj-busy", title="占用作品",
            asset_id="asset_busy", src_path=orig_busy, copy_rel="media/IMG_5004.jpg",
        )
        (ws_b / "draft-project").mkdir(parents=True, exist_ok=True)
        write_text_atomic(ws_b / "draft-project" / "concat.lock", "busy")
        ret_busy = self.repaired_dir / "IMG_5004_wink.jpg"
        _retouch_photo(orig_busy, ret_busy, brightness=1.15, exif_dt="2026:12:04 13:00:00")
        rid_busy = _write_receipt(self.state_dir, ret_busy, seed="busy-copy")
        pair_busy = ph.match_returned(self.app, [rid_busy])["pairs"][0]
        res_busy = ph.swap_in(self.app, [pair_busy["pairId"]], key="k-busy-copy")["swapped"][0]
        self.assertEqual(res_busy["skippedProjects"][0]["code"], "in_use")

        # 5. Undo when project copy was modified AFTER swap -> NOT overwritten
        orig_u = self.archive_root / "2026-12" / "IMG_5005.jpg"
        _make_distinct_photo(orig_u, 7, exif_dt="2026:12:04 14:00:00")
        _add_asset_to_index(
            self.index_path, asset_id="asset_undo_guard", title="撤回保护",
            rel_path="2026-12/IMG_5005.jpg", disk_path=orig_u, captured_at="2026-12-04T14:00:00Z",
        )
        _pid_u, _, u_copy = _create_project_with_copy(
            self.app, self.base, project_id="proj-undo-g", title="撤回保护作品",
            asset_id="asset_undo_guard", src_path=orig_u, copy_rel="media/IMG_5005.jpg",
        )
        ret_u = self.repaired_dir / "IMG_5005_wink.jpg"
        _retouch_photo(orig_u, ret_u, brightness=1.15, exif_dt="2026:12:04 14:00:00")
        rid_u = _write_receipt(self.state_dir, ret_u, seed="undo-guard")
        pair_u = ph.match_returned(self.app, [rid_u])["pairs"][0]
        sw_u = ph.swap_in(self.app, [pair_u["pairId"]], key="k-undo-guard")["swapped"][0]
        _retouch_photo(u_copy, u_copy, brightness=0.7)  # edited after swap!
        modified_sha = file_sha256(u_copy)
        undo_res = ph.undo_swap(self.app, sw_u["swapId"])
        self.assertEqual(undo_res["skipped"][0]["code"], "copy_changed")
        self.assertEqual(undo_res["stillInUseCount"], 1)
        self.assertTrue(undo_res["keptArchive"])
        self.assertEqual(file_sha256(u_copy), modified_sha)
        # Repaired archive file and index entry MUST remain intact!
        self.assertTrue((self.archive_root / "2026-12" / sw_u["fileName"]).is_file())
        self.assertIsNotNone(ali.get_asset(ali.load_index(self.index_path), sw_u["assetId"]))

        # Archive original corrupted -> swap refused, work copy untouched
        orig_bad = self.archive_root / "2026-12" / "IMG_5006.jpg"
        _make_distinct_photo(orig_bad, 13, exif_dt="2026:12:04 15:00:00")
        _add_asset_to_index(
            self.index_path, asset_id="asset_bad_arch", title="损坏归档",
            rel_path="2026-12/IMG_5006.jpg", disk_path=orig_bad, captured_at="2026-12-04T15:00:00Z",
        )
        _pid_ba, _, ba_copy = _create_project_with_copy(
            self.app, self.base, project_id="proj-bad-arch", title="归档损坏作品",
            asset_id="asset_bad_arch", src_path=orig_bad, copy_rel="media/IMG_5006.jpg",
        )
        ba_copy_sha = file_sha256(ba_copy)
        ret_ba = self.repaired_dir / "IMG_5006_wink.jpg"
        _retouch_photo(orig_bad, ret_ba, brightness=1.15, exif_dt="2026:12:04 15:00:00")
        rid_ba = _write_receipt(self.state_dir, ret_ba, seed="bad-arch")
        pair_ba = ph.match_returned(self.app, [rid_ba])["pairs"][0]
        _retouch_photo(orig_bad, orig_bad, brightness=0.5)  # corrupt archive original
        with self.assertRaises(ph.ProcessingHistoryError) as bad_ctx:
            ph.swap_in(self.app, [pair_ba["pairId"]], key="k-bad-arch")
        self.assertEqual(bad_ctx.exception.status, 409)
        self.assertEqual(file_sha256(ba_copy), ba_copy_sha)

    def test_live_photo_only_photo_and_choose_none(self) -> None:
        photo_p = self.archive_root / "2026-12" / "LIVE_001.jpg"
        video_p = self.archive_root / "2026-12" / "LIVE_001.mov"
        _make_distinct_photo(photo_p, 8, exif_dt="2026:12:05 10:00:00")
        _make_video(video_p, duration_s=1.5, creation_time="2026-12-05T10:00:00Z")
        _add_asset_to_index(
            self.index_path, asset_id="asset_live_p", title="实况照片",
            rel_path="2026-12/LIVE_001.jpg", disk_path=photo_p,
            captured_at="2026-12-05T10:00:00Z", live_photo_id="lp-001",
        )
        vid_sha_before = _add_asset_to_index(
            self.index_path, asset_id="asset_live_v", title="实况视频",
            rel_path="2026-12/LIVE_001.mov", disk_path=video_p,
            captured_at="2026-12-05T10:00:00Z", live_photo_id="lp-001", category="video",
        )

        ret_p = self.repaired_dir / "LIVE_001_wink.jpg"
        _retouch_photo(photo_p, ret_p, brightness=1.18, exif_dt="2026:12:05 10:00:00", software="Wink")
        rid = _write_receipt(self.state_dir, ret_p, seed="live-ret")
        pair = ph.match_returned(self.app, [rid])["pairs"][0]
        sw = ph.swap_in(self.app, [pair["pairId"]], key="k-live")["swapped"][0]

        idx = ali.load_index(self.index_path)
        new_asset = ali.get_asset(idx, sw["assetId"])
        self.assertEqual(new_asset["versions"][-1]["processing"][0]["action"], "只修了照片")
        self.assertEqual(file_sha256(video_p), vid_sha_before)

        # Choose "都不是" -> state="new", no relationship created
        new_p = self.repaired_dir / "unrelated.jpg"
        _make_distinct_photo(new_p, 19, exif_dt="2026:12:06 10:00:00")
        rid_none = _write_receipt(self.state_dir, new_p, seed="choose-none")
        pair_none = ph.match_returned(self.app, [rid_none])["pairs"][0]
        chosen = ph.choose_pair(self.app, pair_none["pairId"], None)
        self.assertEqual(chosen["state"], "new")
        self.assertIsNone(chosen["original"])
        self.assertEqual(len(ali.load_index(self.index_path)["assets"]), len(idx["assets"]))

    def test_batch_stops_after_three_consecutive_failures_and_bindings_jobs(self) -> None:
        # 1 good pair + 4 missing/bad pair IDs + 1 more good pair -> stops after 3 consecutive failures
        p1 = self.archive_root / "2026-12" / "BATCH_1.jpg"
        _make_distinct_photo(p1, 11, exif_dt="2026:12:07 10:00:00")
        _add_asset_to_index(self.index_path, asset_id="asset_b1", title="批1", rel_path="2026-12/BATCH_1.jpg", disk_path=p1, captured_at="2026-12-07T10:00:00Z")
        r1 = self.repaired_dir / "BATCH_1_wink.jpg"
        _retouch_photo(p1, r1, brightness=1.1, exif_dt="2026:12:07 10:00:00")
        pair1 = ph.match_returned(self.app, [_write_receipt(self.state_dir, r1, seed="b1")])["pairs"][0]

        p2 = self.archive_root / "2026-12" / "BATCH_2.jpg"
        _make_distinct_photo(p2, 12, exif_dt="2026:12:07 11:00:00")
        _add_asset_to_index(self.index_path, asset_id="asset_b2", title="批2", rel_path="2026-12/BATCH_2.jpg", disk_path=p2, captured_at="2026-12-07T11:00:00Z")
        r2 = self.repaired_dir / "BATCH_2_wink.jpg"
        _retouch_photo(p2, r2, brightness=1.1, exif_dt="2026-12-07T11:00:00")
        pair2 = ph.match_returned(self.app, [_write_receipt(self.state_dir, r2, seed="b2")])["pairs"][0]

        res = ph.swap_in(self.app, [pair1["pairId"], "pair-bad1", "pair-bad2", "pair-bad3", pair2["pairId"]], key="k-batch-stop")
        self.assertEqual(len(res["swapped"]), 1)
        self.assertEqual(len(res["skipped"]), 3)
        self.assertEqual(res["stoppedAt"], "pair-bad3")
        self.assertEqual(res["remaining"], [pair2["pairId"]])

        # Bindings return jobId for swap & undo
        reg = _register_footage_registry()
        st, body = _call_op(reg, self.app, "footage.mend.swap", {"pairIds": [pair2["pairId"]], "key": "k-job-swap"})
        self.assertEqual(st, 200, body)
        job_id = body["data"]["jobId"]
        done = _wait_job(self.app, job_id)
        self.assertEqual(done["state"], "done", done)

        swap_id = done["receipt"]["swapped"][0]["swapId"]
        st_show, body_show = _call_op(reg, self.app, "footage.show", {"assetId": "asset_b2"})
        self.assertEqual(st_show, 200, body_show)
        self.assertGreaterEqual(len(body_show["data"]["history"]), 2)

        st_u, body_u = _call_op(reg, self.app, "footage.mend.undo", {"swapId": swap_id})
        self.assertEqual(st_u, 200, body_u)
        done_u = _wait_job(self.app, body_u["data"]["jobId"])
        self.assertEqual(done_u["state"], "done", done_u)

        # Verify footage.mend.show and footage.mend.choose through Registry.dispatch
        st_mshow, body_mshow = _call_op(reg, self.app, "footage.mend.show", {})
        self.assertEqual(st_mshow, 200, body_mshow)
        self.assertIn("pairs", body_mshow["data"])
        self.assertIn("swappedCount", body_mshow["data"])

        # BE-11: corrupt receipt returns 503 mend_unreadable
        bad_rid = _make_return_id("corrupt-receipt")
        write_json_atomic(self.state_dir / "returned" / f"{bad_rid}.json", {"broken": True})
        with self.assertRaises(ph.ProcessingHistoryError) as ctx:
            ph.match_returned(self.app, [bad_rid])
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(ctx.exception.code, "mend_unreadable")

    def test_stop_mid_copy_and_resume_same_journal_no_duplicate_file(self) -> None:
        orig1 = self.archive_root / "2026-12" / "STOP_1.jpg"
        orig2 = self.archive_root / "2026-12" / "STOP_2.jpg"
        _make_distinct_photo(orig1, 14, exif_dt="2026:12:08 10:00:00")
        _make_distinct_photo(orig2, 15, exif_dt="2026:12:08 10:05:00")
        _add_asset_to_index(self.index_path, asset_id="asset_stop_1", title="停1", rel_path="2026-12/STOP_1.jpg", disk_path=orig1, captured_at="2026-12-08T10:00:00Z")
        _add_asset_to_index(self.index_path, asset_id="asset_stop_2", title="停2", rel_path="2026-12/STOP_2.jpg", disk_path=orig2, captured_at="2026-12-08T10:05:00Z")
        _create_project_with_copy(self.app, self.base, project_id="proj-stop-1", title="停作品", asset_id="asset_stop_1", src_path=orig1, copy_rel="media/STOP_1.jpg")
        _create_project_with_copy(self.app, self.base, project_id="proj-stop-2", title="停作品2", asset_id="asset_stop_2", src_path=orig2, copy_rel="media/STOP_2.jpg")

        r1 = self.repaired_dir / "STOP_1_wink.jpg"
        r2 = self.repaired_dir / "STOP_2_wink.jpg"
        _retouch_photo(orig1, r1, brightness=1.1, exif_dt="2026:12:08 10:00:00")
        _retouch_photo(orig2, r2, brightness=1.1, exif_dt="2026:12:08 10:05:00")
        p1 = ph.match_returned(self.app, [_write_receipt(self.state_dir, r1, seed="stop-1")])["pairs"][0]
        p2 = ph.match_returned(self.app, [_write_receipt(self.state_dir, r2, seed="stop-2")])["pairs"][0]

        # 1. Stop right after archive copy (before index write) -> rolls back cleanly, retry yields ONLY one _已修
        stop_flag = {"on": False}

        def hook_stop_early(step: str, _sid: str) -> None:
            if step == "after_archive_copy":
                stop_flag["on"] = True

        res_stop = ph.swap_in(self.app, [p1["pairId"]], key="k-stop-early", _after_step=hook_stop_early, _should_stop=lambda: stop_flag["on"])
        self.assertEqual(res_stop["swapped"], [])
        self.assertEqual(res_stop["remaining"], [p1["pairId"]])
        self.assertEqual(list((self.archive_root / "2026-12").glob("STOP_1_已修*")), [])
        self.assertEqual(list((self.archive_root / "2026-12").glob("*.mend.tmp")), [])

        # Retry -> creates ONLY STOP_1_已修.jpg (never _已修02)
        res_retry = ph.swap_in(self.app, [p1["pairId"]], key="k-stop-retry")
        self.assertEqual(res_retry["swapped"][0]["fileName"], "STOP_1_已修.jpg")
        self.assertEqual(len(list((self.archive_root / "2026-12").glob("STOP_1_已修*"))), 1)

        # 2. Simulate crashed archive_copied journal left behind -> retry reuses same journal, no _已修02
        rc = _crash_subprocess(self.base, "swap", p2["pairId"], "after_archive_copy")
        self.assertEqual(rc, 9)
        journals_before = list((self.state_dir / "returned-swaps").glob("swap-*.json"))
        res_resume = ph.swap_in(self.app, [p2["pairId"]], key="k-resume-p2")
        journals_after = list((self.state_dir / "returned-swaps").glob("swap-*.json"))
        self.assertEqual(len(journals_after), len(journals_before))
        self.assertEqual(res_resume["swapped"][0]["fileName"], "STOP_2_已修.jpg")
        self.assertEqual(len(list((self.archive_root / "2026-12").glob("STOP_2_已修*"))), 1)

    def test_stop_after_index_write_finishes_current_pair_then_stops(self) -> None:
        orig1 = self.archive_root / "2026-12" / "FIN_1.jpg"
        orig2 = self.archive_root / "2026-12" / "FIN_2.jpg"
        _make_distinct_photo(orig1, 16, exif_dt="2026:12:08 11:00:00")
        _make_distinct_photo(orig2, 17, exif_dt="2026:12:08 11:05:00")
        _add_asset_to_index(self.index_path, asset_id="asset_fin_1", title="完1", rel_path="2026-12/FIN_1.jpg", disk_path=orig1, captured_at="2026-12-08T11:00:00Z")
        _add_asset_to_index(self.index_path, asset_id="asset_fin_2", title="完2", rel_path="2026-12/FIN_2.jpg", disk_path=orig2, captured_at="2026-12-08T11:05:00Z")
        _, _, copy1 = _create_project_with_copy(self.app, self.base, project_id="proj-fin-1", title="完作品", asset_id="asset_fin_1", src_path=orig1, copy_rel="media/FIN_1.jpg")
        r1 = self.repaired_dir / "FIN_1_wink.jpg"
        r2 = self.repaired_dir / "FIN_2_wink.jpg"
        _retouch_photo(orig1, r1, brightness=1.1, exif_dt="2026:12:08 11:00:00")
        _retouch_photo(orig2, r2, brightness=1.1, exif_dt="2026:12:08 11:05:00")
        r1_sha = file_sha256(r1)
        p1 = ph.match_returned(self.app, [_write_receipt(self.state_dir, r1, seed="fin-1")])["pairs"][0]
        p2 = ph.match_returned(self.app, [_write_receipt(self.state_dir, r2, seed="fin-2")])["pairs"][0]

        stop_flag = {"on": False}

        def hook_after_idx(step: str, _sid: str) -> None:
            if step == "after_index_write_before_journal":
                stop_flag["on"] = True

        res = ph.swap_in(self.app, [p1["pairId"], p2["pairId"]], key="k-fin-stop", _after_step=hook_after_idx, _should_stop=lambda: stop_flag["on"])
        self.assertEqual(len(res["swapped"]), 1)
        self.assertEqual(res["swapped"][0]["pairId"], p1["pairId"])
        self.assertEqual(res["remaining"], [p2["pairId"]])
        self.assertEqual(file_sha256(copy1), r1_sha)
        self.assertFalse((self.archive_root / "2026-12" / "FIN_2_已修.jpg").exists())

    def test_copy_changed_and_busy_during_copy_not_overwritten(self) -> None:
        orig = self.archive_root / "2026-12" / "RACE_1.jpg"
        _make_distinct_photo(orig, 18, exif_dt="2026:12:08 12:00:00")
        _add_asset_to_index(self.index_path, asset_id="asset_race_1", title="竞态1", rel_path="2026-12/RACE_1.jpg", disk_path=orig, captured_at="2026-12-08T12:00:00Z")
        _, ws, copy_p = _create_project_with_copy(self.app, self.base, project_id="proj-race", title="竞态作品", asset_id="asset_race_1", src_path=orig, copy_rel="media/RACE_1.jpg")
        ret = self.repaired_dir / "RACE_1_wink.jpg"
        _retouch_photo(orig, ret, brightness=1.2, exif_dt="2026:12:08 12:00:00")
        pair = ph.match_returned(self.app, [_write_receipt(self.state_dir, ret, seed="race-1")])["pairs"][0]

        # Modify project copy right after staging, before replace inside lock
        real_copy = ph._copy_verified_atomic
        user_edit_sha: dict[str, str] = {}

        def hijack_copy(src: Path, dest: Path, **kw):
            if dest == copy_p and kw.get("overwrite"):
                orig_before = kw.get("before_replace")

                def tamper_then_check():
                    _retouch_photo(copy_p, copy_p, brightness=0.5)
                    user_edit_sha["sha"] = file_sha256(copy_p)
                    if orig_before is not None:
                        orig_before()

                kw["before_replace"] = tamper_then_check
            return real_copy(src, dest, **kw)

        with mock.patch.object(ph, "_copy_verified_atomic", side_effect=hijack_copy):
            res = ph.swap_in(self.app, [pair["pairId"]], key="k-race-edit")["swapped"][0]

        self.assertEqual(file_sha256(copy_p), user_edit_sha["sha"])
        self.assertEqual(res["skippedProjects"][0]["code"], "copy_changed")
        self.assertIn("换的时候这份被改过", res["skippedProjects"][0]["message"])
        self.assertEqual(list((ws / "media").glob("*.mend.tmp")), [])

        # Also test editor opening project mid-copy
        orig2 = self.archive_root / "2026-12" / "RACE_2.jpg"
        _make_distinct_photo(orig2, 20, exif_dt="2026:12:08 12:10:00")
        orig2_sha = _add_asset_to_index(self.index_path, asset_id="asset_race_2", title="竞态2", rel_path="2026-12/RACE_2.jpg", disk_path=orig2, captured_at="2026-12-08T12:10:00Z")
        _, ws2, copy_p2 = _create_project_with_copy(self.app, self.base, project_id="proj-race-2", title="竞态作品2", asset_id="asset_race_2", src_path=orig2, copy_rel="media/RACE_2.jpg")
        ret2 = self.repaired_dir / "RACE_2_wink.jpg"
        _retouch_photo(orig2, ret2, brightness=1.2, exif_dt="2026:12:08 12:10:00")
        pair2 = ph.match_returned(self.app, [_write_receipt(self.state_dir, ret2, seed="race-2")])["pairs"][0]

        def hijack_busy(src: Path, dest: Path, **kw):
            if dest == copy_p2 and kw.get("overwrite"):
                orig_before = kw.get("before_replace")

                def open_editor():
                    (ws2 / "draft-project").mkdir(parents=True, exist_ok=True)
                    write_text_atomic(ws2 / "draft-project" / "concat.lock", "busy")
                    if orig_before is not None:
                        orig_before()

                kw["before_replace"] = open_editor
            return real_copy(src, dest, **kw)

        with mock.patch.object(ph, "_copy_verified_atomic", side_effect=hijack_busy):
            res2 = ph.swap_in(self.app, [pair2["pairId"]], key="k-race-busy")["swapped"][0]
        self.assertEqual(file_sha256(copy_p2), orig2_sha)
        self.assertEqual(res2["skippedProjects"][0]["code"], "in_use")

        # Undo with unreadable workspace -> entire undo rejected naming the project, archive untouched
        (ws2 / "draft-project" / "concat.lock").unlink(missing_ok=True)
        orig3 = self.archive_root / "2026-12" / "RACE_3.jpg"
        _make_distinct_photo(orig3, 21, exif_dt="2026:12:08 12:20:00")
        _add_asset_to_index(self.index_path, asset_id="asset_race_3", title="撤回不可读", rel_path="2026-12/RACE_3.jpg", disk_path=orig3, captured_at="2026-12-08T12:20:00Z")
        _pid3, ws3, _copy3 = _create_project_with_copy(self.app, self.base, project_id="proj-undo-off", title="离线作品甲", asset_id="asset_race_3", src_path=orig3, copy_rel="media/RACE_3.jpg")
        ret3 = self.repaired_dir / "RACE_3_wink.jpg"
        _retouch_photo(orig3, ret3, brightness=1.2, exif_dt="2026:12:08 12:20:00")
        pair3 = ph.match_returned(self.app, [_write_receipt(self.state_dir, ret3, seed="race-3")])["pairs"][0]
        sw3 = ph.swap_in(self.app, [pair3["pairId"]], key="k-race-3")["swapped"][0]
        shutil.move(str(ws3), str(ws3.with_name(ws3.name + ".offline")))
        with self.assertRaises(ph.ProcessingHistoryError) as undo_off:
            ph.undo_swap(self.app, sw3["swapId"])
        self.assertEqual(undo_off.exception.status, 409)
        self.assertIn("离线作品甲", undo_off.exception.message)
        self.assertTrue((self.archive_root / "2026-12" / sw3["fileName"]).is_file())
        self.assertIsNotNone(ali.get_asset(ali.load_index(self.index_path), sw3["assetId"]))

    def test_concurrent_take_assets_and_swap_preserve_both_usage_entries(self) -> None:
        import threading
        from intake import take_assets

        orig_swap = self.archive_root / "2026-12" / "CONC_SWAP.jpg"
        orig_take = self.archive_root / "2026-12" / "CONC_TAKE.jpg"
        _make_distinct_photo(orig_swap, 22, exif_dt="2026:12:09 10:00:00")
        _make_distinct_photo(orig_take, 23, exif_dt="2026:12:09 10:05:00")
        _add_asset_to_index(self.index_path, asset_id="asset_conc_swap", title="并发换", rel_path="2026-12/CONC_SWAP.jpg", disk_path=orig_swap, captured_at="2026-12-09T10:00:00Z")
        _add_asset_to_index(self.index_path, asset_id="asset_conc_take", title="并发放", rel_path="2026-12/CONC_TAKE.jpg", disk_path=orig_take, captured_at="2026-12-09T10:05:00Z")
        pid, ws, _ = _create_project_with_copy(self.app, self.base, project_id="proj-conc", title="并发作品", asset_id="asset_conc_swap", src_path=orig_swap, copy_rel="media/CONC_SWAP.jpg")
        ret = self.repaired_dir / "CONC_SWAP_wink.jpg"
        _retouch_photo(orig_swap, ret, brightness=1.18, exif_dt="2026:12:09 10:00:00")
        pair = ph.match_returned(self.app, [_write_receipt(self.state_dir, ret, seed="conc-swap")])["pairs"][0]

        errors: list[BaseException] = []
        results: dict[str, dict] = {}
        barrier = threading.Barrier(2)

        def do_swap() -> None:
            try:
                barrier.wait(timeout=5)
                results["swap"] = ph.swap_in(self.app, [pair["pairId"]], key="k-conc-swap")
            except BaseException as exc:
                errors.append(exc)

        def do_take() -> None:
            try:
                barrier.wait(timeout=5)
                results["take"] = take_assets.take_assets(self.app, pid, [{"assetId": "asset_conc_take"}], key="k-conc-take")
            except BaseException as exc:
                errors.append(exc)

        t1 = threading.Thread(target=do_swap)
        t2 = threading.Thread(target=do_take)
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)
        self.assertEqual(errors, [], errors)

        _, usage_doc = project_usage.load_material_usage(ws)
        ids = {it["assetId"] for it in usage_doc["items"]}
        self.assertIn(results["swap"]["swapped"][0]["assetId"], ids)
        self.assertIn("asset_conc_take", ids)

    def test_match_3000_assets_async_fast_and_choose_returns_409_while_swapping(self) -> None:
        import threading

        # Build a 3000-asset index with 1 real archived photo and 2999 dummies.
        real_p = self.archive_root / "2026-12" / "REAL_TARGET.jpg"
        _make_distinct_photo(real_p, 24, exif_dt="2026:12:10 10:00:00")
        real_sha = file_sha256(real_p)
        assets = []
        for i in range(2999):
            aid = f"asset_dummy_{i:04d}"
            dsha = hashlib.sha256(f"d-{i}".encode()).hexdigest()
            assets.append({
                "asset_id": aid,
                "title": f"素材{i}",
                "category": "photo",
                "public_status": "private",
                "card_path": f"cards/{aid}.asset.md",
                "icloud_copy": None,
                "source_project": None,
                "source": "archive",
                "source_relative_path": f"2026-12/DUMMY_{i:04d}.jpg",
                "source_sha256": dsha,
                "source_size": 100,
                "notes": "",
                "uses": [],
                "cuts": [],
                "tags": [],
                "locations": [{"locationId": "ext-1", "path": f"2026-12/DUMMY_{i:04d}.jpg", "kind": "original", "verified": True, "sha256": dsha}],
                "capturedAt": f"2025-01-{(i % 28) + 1:02d}T00:00:00Z",
                "originalFilename": f"DUMMY_{i:04d}.jpg",
            })
        assets.append({
            "asset_id": "asset_real_target",
            "title": "目标照片",
            "category": "photo",
            "public_status": "private",
            "card_path": "cards/asset_real_target.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "archive",
            "source_relative_path": "2026-12/REAL_TARGET.jpg",
            "source_sha256": real_sha,
            "source_size": real_p.stat().st_size,
            "notes": "",
            "uses": [],
            "cuts": [],
            "tags": [],
            "locations": [{"locationId": "ext-1", "path": "2026-12/REAL_TARGET.jpg", "kind": "original", "verified": True, "sha256": real_sha}],
            "capturedAt": "2026-12-10T10:00:00Z",
            "originalFilename": "REAL_TARGET.jpg",
        })
        with ali._locked(self.index_path):
            idx = ali.empty_index()
            normalized = [ali._canonical_asset(a, None) for a in assets]
            idx = ali._build_index(idx, 1, normalized)
            ali._write(self.index_path, idx)

        ret_p = self.repaired_dir / "REAL_TARGET_wink.jpg"
        _retouch_photo(real_p, ret_p, brightness=1.15, exif_dt="2026:12:10 10:00:00", software="Wink")
        rid = _write_receipt(self.state_dir, ret_p, seed="match-3000")

        reg = _register_footage_registry()
        probe_calls = 0
        real_probe = ph._probe_image

        def spy_probe(path: Path, **kw):
            nonlocal probe_calls
            if Path(path) != ret_p:
                probe_calls += 1
            return real_probe(path, **kw)

        with mock.patch.object(ph, "_probe_image", side_effect=spy_probe):
            t0 = time.monotonic()
            st, body = _call_op(reg, self.app, "footage.mend.match", {"returnIds": [rid]})
            elapsed = time.monotonic() - t0
            self.assertEqual(st, 200, body)
            self.assertIn("jobId", body["data"])
            self.assertLess(elapsed, 1.0)
            done = _wait_job(self.app, body["data"]["jobId"], timeout=10.0)

        self.assertEqual(done["state"], "done", done)
        pair = done["receipt"]["pairs"][0]
        self.assertEqual(pair["state"], "ready")
        self.assertEqual(pair["original"]["assetId"], "asset_real_target")
        self.assertEqual(probe_calls, 1, "priority hit should probe only the matching asset, not all 3000")

        # While swap_in is running (holding _swaps_lock), choose_pair MUST return 409 in < 1s
        entered = threading.Event()
        release = threading.Event()

        def hold_swap() -> None:
            with ph._swaps_lock(self.app):
                entered.set()
                release.wait(timeout=5)

        holder = threading.Thread(target=hold_swap)
        holder.start()
        self.assertTrue(entered.wait(timeout=2))
        try:
            t_choose = time.monotonic()
            with self.assertRaises(ph.ProcessingHistoryError) as choose_ctx:
                ph.choose_pair(self.app, pair["pairId"], None)
            self.assertLess(time.monotonic() - t_choose, 1.0)
            self.assertEqual(choose_ctx.exception.status, 409)
            self.assertIn("正在换上，等它做完再选", choose_ctx.exception.message)
        finally:
            release.set()
            holder.join(timeout=5)

    def test_used_in_unreadable_and_show_mend_todo_rules_and_clone_first(self) -> None:
        # 1. Corrupt project manifest shows up in usedInUnreadable
        orig = self.archive_root / "2026-12" / "TODO_1.jpg"
        _make_distinct_photo(orig, 25, exif_dt="2026:12:11 10:00:00")
        _add_asset_to_index(
            self.index_path, asset_id="asset_todo_shaky", title="防抖1",
            rel_path="2026-12/TODO_1.jpg", disk_path=orig, captured_at="2026-12-11T10:00:00Z",
            tags=[{"category": "quality", "value": "待防抖", "source": "human"}, {"category": "quality", "value": "画面抖", "source": "human"}],
        )
        pid_good, _ws_good, _ = _create_project_with_copy(
            self.app, self.base, project_id="proj-good", title="正常作品",
            asset_id="asset_todo_shaky", src_path=orig, copy_rel="media/TODO_1.jpg",
        )
        bad_ws = self.base / "works" / "proj-bad-usage"
        bad_ws.mkdir(parents=True, exist_ok=True)
        (bad_ws / "ai-analysis").mkdir(parents=True, exist_ok=True)
        write_text_atomic(bad_ws / project_usage.MATERIAL_USAGE_RELPATH, "{not-json")
        self.app.store.create_project(title="坏清单作品", local_workspace=str(bad_ws))

        ret = self.repaired_dir / "TODO_1_wink.jpg"
        _retouch_photo(orig, ret, brightness=1.15, exif_dt="2026:12:11 10:00:00")
        pair = ph.match_returned(self.app, [_write_receipt(self.state_dir, ret, seed="unreadable-1")])["pairs"][0]
        self.assertEqual(pair["usedIn"], [{"projectId": pid_good, "title": "正常作品"}])
        self.assertIn("坏清单作品", pair["usedInUnreadable"])

        # 2. show_mend todo rules
        p_blur = self.archive_root / "2026-12" / "BLUR.jpg"
        p_fix = self.archive_root / "2026-12" / "FIX.jpg"
        p_ledger = self.archive_root / "2026-12" / "LEDGER.jpg"
        p_other = self.archive_root / "2026-12" / "OTHER.jpg"
        for p, pat in ((p_blur, 26), (p_fix, 27), (p_ledger, 28), (p_other, 29)):
            _make_distinct_photo(p, pat)
        _add_asset_to_index(self.index_path, asset_id="asset_blur", title="模糊不抖", rel_path="2026-12/BLUR.jpg", disk_path=p_blur, tags=[{"category": "quality", "value": "模糊", "source": "human"}])
        _add_asset_to_index(self.index_path, asset_id="asset_fix", title="太暗待修", rel_path="2026-12/FIX.jpg", disk_path=p_fix, tags=[{"category": "quality", "value": "待修", "source": "human"}, {"category": "quality", "value": "太暗", "source": "human"}])
        ledger_sha = _add_asset_to_index(self.index_path, asset_id="asset_ledger", title="发灰台账", rel_path="2026-12/LEDGER.jpg", disk_path=p_ledger, tags=[{"category": "quality", "value": "发灰", "source": "human"}])
        _add_asset_to_index(self.index_path, asset_id="asset_other", title="别的作品", rel_path="2026-12/OTHER.jpg", disk_path=p_other, tags=[{"category": "quality", "value": "待修", "source": "human"}])
        write_json_atomic(self.state_dir / "returned" / "to-fix.json", {"LEDGER.jpg": {"bytes": p_ledger.stat().st_size, "mtimeNs": p_ledger.stat().st_mtime_ns, "sha256": ledger_sha}})

        all_mend = ph.show_mend(self.app)
        todo_map = {t["assetId"]: t for t in all_mend["todo"]}
        self.assertNotIn("asset_blur", todo_map)
        self.assertEqual(todo_map["asset_todo_shaky"]["why"], "shaky")
        self.assertEqual(todo_map["asset_todo_shaky"]["note"], "画面抖")
        self.assertEqual(todo_map["asset_fix"]["why"], "toFix")
        self.assertEqual(todo_map["asset_fix"]["note"], "太暗")
        self.assertEqual(todo_map["asset_ledger"]["why"], "toFix")
        self.assertEqual(todo_map["asset_ledger"]["note"], "发灰")
        self.assertEqual(todo_map["asset_other"]["note"], "要修")

        # Filter by projectId
        filtered = ph.show_mend(self.app, project_id=pid_good)
        self.assertEqual([t["assetId"] for t in filtered["todo"]], ["asset_todo_shaky"])

        # After swapping asset_todo_shaky, it disappears from todo
        ph.swap_in(self.app, [pair["pairId"]], key="k-todo-swap")
        after_mend = ph.show_mend(self.app)
        self.assertNotIn("asset_todo_shaky", {t["assetId"] for t in after_mend["todo"]})

        # 3. _copy_verified_atomic tries clone_copy._try_clone first on same device
        clone_dst = self.base / "cloned-out.jpg"
        with mock.patch.object(ph.clone_copy, "can_same_device_clone", return_value=True), \
             mock.patch.object(ph.clone_copy, "_try_clone", side_effect=lambda s, d: shutil.copyfile(s, d)) as mock_clone:
            ph._copy_verified_atomic(
                orig,
                clone_dst,
                expected_sha=file_sha256(orig),
                expected_size=orig.stat().st_size,
                overwrite=False,
            )
        mock_clone.assert_called_once()
        self.assertEqual(file_sha256(clone_dst), file_sha256(orig))

    def test_second_swap_skips_project_when_first_repaired_archive_missing(self) -> None:
        orig_p = self.archive_root / "2026-12" / "IMG_8001.jpg"
        _make_distinct_photo(orig_p, 31, exif_dt="2026:12:12 10:00:00")
        _add_asset_to_index(
            self.index_path, asset_id="asset_orig_8001", title="山坡",
            rel_path="2026-12/IMG_8001.jpg", disk_path=orig_p,
            captured_at="2026-12-12T10:00:00Z",
        )
        _pid_a, ws_a, copy_a = _create_project_with_copy(
            self.app, self.base, project_id="proj-swap-a", title="作品A",
            asset_id="asset_orig_8001", src_path=orig_p, copy_rel="media/IMG_8001.jpg",
        )

        # First swap updates proj-swap-a to ret1
        ret1 = self.repaired_dir / "IMG_8001_wink.jpg"
        _retouch_photo(orig_p, ret1, brightness=1.15, exif_dt="2026:12:12 10:00:00", software="Wink")
        ret1_sha = file_sha256(ret1)
        rid1 = _write_receipt(self.state_dir, ret1, seed="second-swap-1")
        pair1 = ph.match_returned(self.app, [rid1])["pairs"][0]
        res1 = ph.swap_in(self.app, [pair1["pairId"]], key="k-second-1")
        sw1 = res1["swapped"][0]
        self.assertEqual(file_sha256(copy_a), ret1_sha)

        # Create a second project still referencing the intact original
        _pid_b, ws_b, copy_b = _create_project_with_copy(
            self.app, self.base, project_id="proj-swap-b", title="作品B",
            asset_id="asset_orig_8001", src_path=orig_p, copy_rel="media/IMG_8001.jpg",
        )

        # Move away the first repaired archive file before the second swap
        first_repaired_arch = self.archive_root / "2026-12" / sw1["fileName"]
        moved_away = self.base / "moved-away" / sw1["fileName"]
        moved_away.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(first_repaired_arch), str(moved_away))

        # Second swap: proj-swap-a must be skipped (missing prev repaired archive); proj-swap-b swaps cleanly
        ret2 = self.repaired_dir / "IMG_8001_meitu.jpg"
        _retouch_photo(orig_p, ret2, brightness=1.28, exif_dt="2026:12:12 10:00:00", software="美图秀秀")
        ret2_sha = file_sha256(ret2)
        rid2 = _write_receipt(self.state_dir, ret2, seed="second-swap-2")
        pair2 = ph.match_returned(self.app, [rid2])["pairs"][0]
        res2 = ph.swap_in(self.app, [pair2["pairId"]], key="k-second-2")
        sw2 = res2["swapped"][0]

        self.assertEqual(file_sha256(copy_a), ret1_sha, "project A must stay untouched when first repaired archive is missing")
        _, usage_a = project_usage.load_material_usage(ws_a)
        self.assertEqual(usage_a["items"][0]["assetId"], sw1["assetId"])
        skipped_ids = {s["projectId"] for s in sw2["skippedProjects"]}
        self.assertIn(_pid_a, skipped_ids)

        self.assertEqual(file_sha256(copy_b), ret2_sha, "project B referencing intact original must swap cleanly")
        _, usage_b = project_usage.load_material_usage(ws_b)
        self.assertEqual(usage_b["items"][0]["assetId"], sw2["assetId"])

    def test_match_returned_preserves_human_choice_and_none(self) -> None:
        orig1 = self.archive_root / "2026-12" / "IMG_8101.jpg"
        orig2 = self.archive_root / "2026-12" / "IMG_8102.jpg"
        _make_distinct_photo(orig1, 32, exif_dt="2026:12:13 09:00:00")
        _make_distinct_photo(orig2, 33, exif_dt="2026:12:13 09:05:00")
        _add_asset_to_index(self.index_path, asset_id="asset_8101", title="湖边A", rel_path="2026-12/IMG_8101.jpg", disk_path=orig1)
        _add_asset_to_index(self.index_path, asset_id="asset_8102", title="湖边B", rel_path="2026-12/IMG_8102.jpg", disk_path=orig2)

        ret = self.repaired_dir / "edited_unknown_name.jpg"
        _retouch_photo(orig1, ret, brightness=1.18, software="美图秀秀")
        rid = _write_receipt(self.state_dir, ret, seed="human-choice-1")
        pair = ph.match_returned(self.app, [rid])["pairs"][0]

        # Human chooses asset_8102 -> rematch must keep it
        chosen = ph.choose_pair(self.app, pair["pairId"], "asset_8102")
        self.assertEqual(chosen["chosenBy"], "human")
        self.assertEqual(chosen["original"]["assetId"], "asset_8102")
        rematched = ph.match_returned(self.app, [rid])["pairs"][0]
        self.assertEqual(rematched["chosenBy"], "human")
        self.assertEqual(rematched["state"], "ready")
        self.assertEqual(rematched["original"]["assetId"], "asset_8102")

        # Human chooses "都不是" (None) -> rematch must keep state="new"
        chosen_none = ph.choose_pair(self.app, pair["pairId"], None)
        self.assertEqual(chosen_none["state"], "new")
        self.assertEqual(chosen_none["chosenBy"], "human")
        rematched_none = ph.match_returned(self.app, [rid])["pairs"][0]
        self.assertEqual(rematched_none["state"], "new")
        self.assertEqual(rematched_none["chosenBy"], "human")
        self.assertIsNone(rematched_none["original"])

    def test_show_mend_project_id_includes_same_group(self) -> None:
        p_a = self.archive_root / "2026-12" / "GRP_A.jpg"
        p_b = self.archive_root / "2026-12" / "GRP_B.jpg"
        p_o = self.archive_root / "2026-12" / "GRP_O.jpg"
        for p, pat in ((p_a, 34), (p_b, 35), (p_o, 36)):
            _make_distinct_photo(p, pat, exif_dt="2026:12:14 10:00:00")
        sha_a = _add_asset_to_index(self.index_path, asset_id="asset_grp_a", title="组内A", rel_path="2026-12/GRP_A.jpg", disk_path=p_a, tags=[{"category": "quality", "value": "待修", "source": "human"}])
        sha_b = _add_asset_to_index(self.index_path, asset_id="asset_grp_b", title="组内B", rel_path="2026-12/GRP_B.jpg", disk_path=p_b, tags=[{"category": "quality", "value": "待防抖", "source": "human"}])
        sha_o = _add_asset_to_index(self.index_path, asset_id="asset_grp_o", title="组外O", rel_path="2026-12/GRP_O.jpg", disk_path=p_o, tags=[{"category": "quality", "value": "待修", "source": "human"}])

        group_dir = self.base / "groups" / "mountain-trip"
        ws_a = group_dir / "piece-a"
        ws_b = group_dir / "piece-b"
        other_dir = self.base / "groups" / "other-trip"
        ws_o = other_dir / "piece-o"
        for ws in (ws_a, ws_b, ws_o):
            ws.mkdir(parents=True, exist_ok=True)
        write_json_atomic(group_dir / "project-manifest.json", {"title": "周末去山里"})
        write_json_atomic(other_dir / "project-manifest.json", {"title": "别的一趟"})

        def _register_piece(title: str, ws: Path, aid: str, src: Path, sha: str) -> str:
            proj = self.app.store.create_project(title=title, local_workspace=str(ws))
            copy_p = ws / "media" / src.name
            copy_p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, copy_p)
            write_json_atomic(ws / project_usage.MATERIAL_USAGE_RELPATH, {
                "schema_version": 1, "revision": 1, "updated_at": now_iso(),
                "items": [{"relPath": f"media/{src.name}", "assetId": aid, "sha256": sha, "size": copy_p.stat().st_size, "ranges": [], "receiptIds": ["r1"]}],
            })
            return str(proj["id"])

        pid_a = _register_piece("第一集", ws_a, "asset_grp_a", p_a, sha_a)
        _pid_b = _register_piece("第二集", ws_b, "asset_grp_b", p_b, sha_b)
        _pid_o = _register_piece("外组集", ws_o, "asset_grp_o", p_o, sha_o)

        # Pair used in sibling piece-b and pair used in unrelated piece-o
        ret_b = self.repaired_dir / "GRP_B_wink.jpg"
        ret_o = self.repaired_dir / "GRP_O_wink.jpg"
        _retouch_photo(p_b, ret_b, brightness=1.15, exif_dt="2026:12:14 10:00:00")
        _retouch_photo(p_o, ret_o, brightness=1.15, exif_dt="2026:12:14 10:00:00")
        rid_b = _write_receipt(self.state_dir, ret_b, seed="grp-b")
        rid_o = _write_receipt(self.state_dir, ret_o, seed="grp-o")
        matched = ph.match_returned(self.app, [rid_b, rid_o])["pairs"]
        pair_b_id = next(p["pairId"] for p in matched if p["returned"]["returnId"] == rid_b)
        pair_o_id = next(p["pairId"] for p in matched if p["returned"]["returnId"] == rid_o)

        data = ph.show_mend(self.app, project_id=pid_a)
        todo_ids = {t["assetId"] for t in data["todo"]}
        self.assertEqual(todo_ids, {"asset_grp_a", "asset_grp_b"})
        pair_ids = {p["pairId"] for p in data["pairs"]}
        self.assertIn(pair_b_id, pair_ids)
        self.assertNotIn(pair_o_id, pair_ids)

    def test_save_preview_jpeg_uses_1280_max_side(self) -> None:
        rid = "a" * 32
        large = Image.new("RGB", (1600, 1200), (60, 110, 140))
        rel = ph._save_preview_jpeg(self.app, rid, large)
        self.assertEqual(rel, f"returned-frames/{rid}.jpg")
        saved_path = self.state_dir / rel
        self.assertTrue(saved_path.is_file())
        with Image.open(saved_path) as out:
            self.assertEqual(out.size, (1280, 960))

    def test_match_returned_preserves_local_pair(self) -> None:
        orig = self.archive_root / "2026-12" / "LOCAL_01.jpg"
        _make_distinct_photo(orig, 41, exif_dt="2026:12:15 08:00:00")
        _add_asset_to_index(self.index_path, asset_id="asset_local_01", title="本机修原片", rel_path="2026-12/LOCAL_01.jpg", disk_path=orig)
        ret = self.repaired_dir / "LOCAL_01.jpg"
        _retouch_photo(orig, ret, brightness=1.2, software="这台电脑")
        rid = "b" * 32
        write_json_atomic(self.state_dir / "returned" / f"{rid}.json", {
            "returnId": rid,
            "name": ret.name,
            "path": str(ret),
            "sha256": file_sha256(ret),
            "bytes": ret.stat().st_size,
            "from": "local",
            "origAssetId": "asset_local_01",
            "did": "调亮、去噪点",
            "projectId": None,
            "at": now_iso(),
        })
        pair_id = ph._pair_id_for_return(rid)
        saved_pair = {
            "pairId": pair_id,
            "state": "ready",
            "returned": {
                "returnId": rid,
                "name": ret.name,
                "frame": None,
                "software": "这台电脑",
                "action": "调亮、去噪点",
                "did": "调亮、去噪点",
                "width": 240,
                "height": 180,
                "durationMs": None,
                "capturedAt": "2026:12:15 08:00:00",
            },
            "original": {
                "assetId": "asset_local_01",
                "version": 1,
                "title": "本机修原片",
                "fileName": "LOCAL_01.jpg",
                "frame": None,
            },
            "evidence": ["local"],
            "candidates": [],
            "usedIn": [],
            "usedInUnreadable": [],
            "swapId": None,
        }
        ph._save_json(ph._pair_path(self.app, pair_id), saved_pair)

        rematched = ph.match_returned(self.app, [rid])["pairs"][0]
        self.assertEqual(rematched, saved_pair)
        self.assertEqual(rematched["evidence"], ["local"])
        self.assertEqual(rematched["returned"]["software"], "这台电脑")

    def test_swap_transfers_usage_only_for_swapped_works_and_restores_on_undo(self) -> None:
        arch_dir = self.archive_root / "2026"
        arch_dir.mkdir(parents=True, exist_ok=True)
        orig_path = arch_dir / "IMG_USAGE.JPG"
        _make_distinct_photo(orig_path, 42, exif_dt="2026:12:15 09:00:00")
        orig_sha = _add_asset_to_index(
            self.index_path,
            asset_id="asset_u2",
            title="山路雾气",
            rel_path="2026/IMG_USAGE.JPG",
            disk_path=orig_path,
            captured_at="2026-12-15T09:00:00Z",
        )
        pid_a, ws_a, copy_a = _create_project_with_copy(
            self.app, self.base, project_id="work-a", title="作品甲",
            asset_id="asset_u2", src_path=orig_path, copy_rel="clips/IMG_USAGE.JPG",
        )
        pid_b, ws_b, copy_b = _create_project_with_copy(
            self.app, self.base, project_id="work-b", title="作品乙",
            asset_id="asset_u2", src_path=orig_path, copy_rel="clips/IMG_USAGE.JPG",
        )
        # Seed both works into orig asset's usage.added and usage.used.
        with ali._locked(self.index_path):
            idx = ali.load_index(self.index_path)
            orig = ali.get_asset(idx, "asset_u2")
            assert orig is not None
            usage = {
                "favorites": [],
                "added": [
                    {"projectId": pid_a, "title": "作品甲"},
                    {"projectId": pid_b, "title": "作品乙"},
                ],
                "used": [
                    {"projectId": pid_a, "projectTitle": "作品甲", "startMs": 0, "endMs": 2000, "planRevision": 1, "at": "2026-12-15T09:10:00Z"},
                    {"projectId": pid_b, "projectTitle": "作品乙", "startMs": 0, "endMs": 3000, "planRevision": 1, "at": "2026-12-15T09:12:00Z"},
                ],
            }
            updated, _ = ali.upsert_asset(idx, {**orig, "usage": usage})
            ali._write(self.index_path, updated)

        # Modify work B's copy so only work A swaps cleanly while work B is skipped.
        _retouch_photo(orig_path, copy_b, brightness=1.08, exif_dt="2026:12:15 09:00:00")
        copy_b_sha = file_sha256(copy_b)
        self.assertNotEqual(copy_b_sha, orig_sha)

        ret_path = self.repaired_dir / "IMG_USAGE_wink.JPG"
        _retouch_photo(orig_path, ret_path, brightness=1.18, exif_dt="2026:12:15 09:00:00", software="Wink")
        rid = _write_receipt(self.state_dir, ret_path, seed="u2-ret")
        matched = ph.match_returned(self.app, [rid])["pairs"]
        pair_id = matched[0]["pairId"]

        res = ph.swap_in(self.app, [pair_id], key="k-usage-split")
        self.assertEqual(len(res["swapped"]), 1)
        swapped = res["swapped"][0]
        repaired_id = swapped["assetId"]
        swap_id = swapped["swapId"]
        self.assertEqual([p["projectId"] for p in swapped["projects"]], [pid_a])
        self.assertEqual([p["projectId"] for p in swapped["skippedProjects"]], [pid_b])

        idx_after = ali.load_index(self.index_path)
        orig_after = ali.get_asset(idx_after, "asset_u2")
        rep_after = ali.get_asset(idx_after, repaired_id)
        assert orig_after is not None and rep_after is not None
        orig_usage = orig_after["versions"][-1]["usage"]
        rep_usage = rep_after["versions"][-1]["usage"]
        self.assertEqual({x["projectId"] for x in rep_usage["used"]}, {pid_a})
        self.assertEqual({x["projectId"] for x in rep_usage["added"]}, {pid_a})
        self.assertEqual({x["projectId"] for x in orig_usage["used"]}, {pid_b})
        self.assertEqual({x["projectId"] for x in orig_usage["added"]}, {pid_b})

        # Confirm files on disk match: A replaced, B untouched.
        self.assertEqual(file_sha256(copy_a), file_sha256(ret_path))
        self.assertEqual(file_sha256(copy_b), copy_b_sha)

        # Undo swap restores work A's usage back to the original asset alongside work B.
        ph.undo_swap(self.app, swap_id)
        idx_undone = ali.load_index(self.index_path)
        orig_undone = ali.get_asset(idx_undone, "asset_u2")
        assert orig_undone is not None
        self.assertIsNone(ali.get_asset(idx_undone, repaired_id))
        undone_usage = orig_undone["versions"][-1]["usage"]
        self.assertEqual({x["projectId"] for x in undone_usage["used"]}, {pid_a, pid_b})
        self.assertEqual({x["projectId"] for x in undone_usage["added"]}, {pid_a, pid_b})
        self.assertEqual(file_sha256(copy_a), orig_sha)
        self.assertEqual(file_sha256(copy_b), copy_b_sha)

    def test_check_stop_treats_error_as_stop_and_logs(self) -> None:
        def _boom_os() -> bool:
            raise OSError("secret/path/cannot-read")

        with self.assertLogs("media_ops.processing_history", level="WARNING") as cm:
            self.assertTrue(ph._check_stop(_boom_os))
        joined = "\n".join(cm.output)
        self.assertIn("OSError", joined)
        self.assertNotIn("secret/path", joined)

        def _boom_val() -> bool:
            raise ValueError("bad flag")

        with self.assertLogs("media_ops.processing_history", level="WARNING") as cm2:
            self.assertTrue(ph._check_stop(_boom_val))
        self.assertIn("ValueError", "\n".join(cm2.output))

    def test_save_preview_jpeg_and_exif_ifd_errors_log_and_continue(self) -> None:
        rid = "c" * 32
        img_obj = Image.new("RGB", (64, 64), (10, 20, 30))
        with mock.patch.object(Image.Image, "save", side_effect=OSError("disk full /private/path")):
            with self.assertLogs("media_ops.processing_history", level="WARNING") as cm:
                self.assertIsNone(ph._save_preview_jpeg(self.app, rid, img_obj))
        log_txt = "\n".join(cm.output)
        self.assertIn("OSError", log_txt)
        self.assertNotIn("/private/path", log_txt)

        photo = self.archive_root / "2026-12" / "EXIF_BAD.jpg"
        _make_distinct_photo(photo, 43, exif_dt="2026:12:16 10:00:00")
        with mock.patch.object(Image.Exif, "get_ifd", side_effect=KeyError("bad ifd")):
            with self.assertLogs("media_ops.processing_history", level="WARNING") as cm2:
                probed = ph._probe_image(photo)
        self.assertEqual(probed["kind"], "image")
        self.assertIn("KeyError", "\n".join(cm2.output))
        self.assertNotIn(str(photo), "\n".join(cm2.output))

    def test_workspace_for_project_distinguishes_missing_vs_unreadable(self) -> None:
        from studio._project_paths import ProjectStoreError

        real_ws_fn = self.app.store.local_workspace_path
        with mock.patch.object(
            self.app.store,
            "local_workspace_path",
            side_effect=ProjectStoreError("project_not_found", "项目不存在"),
        ):
            self.assertIsNone(ph._workspace_for_project(self.app, "gone-id"))

        with mock.patch.object(
            self.app.store,
            "local_workspace_path",
            side_effect=ProjectStoreError("store_unavailable", "项目存储无法读取"),
        ):
            with self.assertRaises(ph.ProcessingHistoryError) as ctx:
                ph._workspace_for_project(self.app, "broken-id")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (503, "mend_unreadable"))

        # Swap must NOT silently omit a project whose workspace cannot be read or usage is corrupt.
        orig = self.archive_root / "2026-12" / "WS_UNREAD.jpg"
        _make_distinct_photo(orig, 44, exif_dt="2026:12:16 11:00:00")
        _add_asset_to_index(
            self.index_path,
            asset_id="asset_ws_unread",
            title="读坏作品测试",
            rel_path="2026-12/WS_UNREAD.jpg",
            disk_path=orig,
            captured_at="2026-12-16T11:00:00Z",
        )
        pid_ok, _ws_ok, _copy_ok = _create_project_with_copy(
            self.app, self.base, project_id="proj-ws-ok", title="好作品",
            asset_id="asset_ws_unread", src_path=orig, copy_rel="media/WS_UNREAD.jpg",
        )
        bad_ws = self.base / "works" / "proj-ws-bad"
        (bad_ws / "ai-analysis").mkdir(parents=True, exist_ok=True)
        write_text_atomic(bad_ws / project_usage.MATERIAL_USAGE_RELPATH, "{broken-json")
        bad_proj = self.app.store.create_project(title="清单读坏的作品", local_workspace=str(bad_ws))
        pid_bad_usage = str(bad_proj["id"])
        unavail_ws = self.base / "works" / "proj-ws-unavail"
        unavail_ws.mkdir(parents=True, exist_ok=True)
        unavail_proj = self.app.store.create_project(title="目录读不到的作品", local_workspace=str(unavail_ws))
        pid_unavail = str(unavail_proj["id"])

        ret = self.repaired_dir / "WS_UNREAD_wink.jpg"
        _retouch_photo(orig, ret, brightness=1.16, exif_dt="2026:12:16 11:00:00")
        rid = _write_receipt(self.state_dir, ret, seed="ws-unread")
        pair = ph.match_returned(self.app, [rid])["pairs"][0]

        def _fake_ws(pid: str):
            if pid == pid_unavail:
                raise ProjectStoreError("store_unavailable", "项目存储无法读取")
            return real_ws_fn(pid)

        with mock.patch.object(self.app.store, "local_workspace_path", side_effect=_fake_ws):
            swap_res = ph.swap_in(self.app, [pair["pairId"]], key="k-ws-unread")
        skipped_by_id = {s["projectId"]: s for s in swap_res["swapped"][0]["skippedProjects"]}
        self.assertIn(pid_bad_usage, skipped_by_id)
        self.assertIn("清单读坏的作品", skipped_by_id[pid_bad_usage]["message"])
        self.assertIn(pid_unavail, skipped_by_id)
        self.assertIn("目录读不到的作品", skipped_by_id[pid_unavail]["message"])
        self.assertEqual([p["projectId"] for p in swap_res["swapped"][0]["projects"]], [pid_ok])

    def test_find_in_trash_distinguishes_absent_vs_unreadable_registry(self) -> None:
        # 1. Corrupt trash-registry.json must raise instead of pretending item is missing
        reg_path = self.state_dir / "trash-registry.json"
        write_text_atomic(reg_path, "{corrupt-registry")

        class _RegTrash:
            def __init__(self, path: Path) -> None:
                self.registry_path = path
                self._locations = {}

            def verify_in_trash(self, loc_id: str, expected_sha: str) -> bool:
                return False

        with self.assertLogs("media_ops.processing_history", level="WARNING"):
            with self.assertRaises(ph.ProcessingHistoryError) as ctx:
                ph._find_in_trash(_RegTrash(reg_path), "a" * 64, "macos-1")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (503, "mend_unreadable"))

        # 2. verify_in_trash raising OSError must stop instead of returning None
        class _FailVerifyTrash:
            def __init__(self) -> None:
                self._locations = {"macos-1": Path("/nonexistent")}

            def verify_in_trash(self, loc_id: str, expected_sha: str) -> bool:
                raise OSError("trash permission denied /secret/trash")

        with self.assertLogs("media_ops.processing_history", level="WARNING") as cm:
            with self.assertRaises(ph.ProcessingHistoryError) as ctx2:
                ph._find_in_trash(_FailVerifyTrash(), "b" * 64, "macos-1")
        self.assertEqual((ctx2.exception.status, ctx2.exception.code), (503, "mend_unreadable"))
        self.assertNotIn("/secret/trash", "\n".join(cm.output))

        # 3. Healthy backend returning False means genuinely absent -> None
        class _AbsentTrash:
            def __init__(self) -> None:
                self._locations = {"macos-1": Path("/nonexistent")}

            def verify_in_trash(self, loc_id: str, expected_sha: str) -> bool:
                return False

        self.assertIsNone(ph._find_in_trash(_AbsentTrash(), "c" * 64, "macos-1"))

    def test_cleanup_mend_temps_logs_on_unlink_failure(self) -> None:
        tmp_dir = self.base / "tmp-clean"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        stale = tmp_dir / ".mend-swap.abc.mend.tmp"
        write_text_atomic(stale, "temp")
        with mock.patch.object(Path, "unlink", side_effect=OSError("busy /secret/file")):
            with self.assertLogs("media_ops.processing_history", level="WARNING") as cm:
                ph._cleanup_mend_temps(tmp_dir)
        joined = "\n".join(cm.output)
        self.assertIn("OSError", joined)
        self.assertNotIn("/secret/file", joined)

    def test_undo_disk_failure_keeps_undoing_records_reason_and_resumes_cleanly(self) -> None:
        orig = self.archive_root / "2026-12" / "UNDO_RETRY.jpg"
        _make_distinct_photo(orig, 45, exif_dt="2026:12:17 09:00:00")
        orig_sha = _add_asset_to_index(
            self.index_path,
            asset_id="asset_undo_retry",
            title="撤回断点",
            rel_path="2026-12/UNDO_RETRY.jpg",
            disk_path=orig,
            captured_at="2026-12-17T09:00:00Z",
        )
        _pid_a, ws_a, copy_a = _create_project_with_copy(
            self.app, self.base, project_id="proj-ur-a", title="甲作品",
            asset_id="asset_undo_retry", src_path=orig, copy_rel="media/UNDO_RETRY.jpg",
        )
        _pid_b, ws_b, copy_b = _create_project_with_copy(
            self.app, self.base, project_id="proj-ur-b", title="乙作品",
            asset_id="asset_undo_retry", src_path=orig, copy_rel="media/UNDO_RETRY.jpg",
        )
        ret = self.repaired_dir / "UNDO_RETRY_wink.jpg"
        _retouch_photo(orig, ret, brightness=1.18, exif_dt="2026:12:17 09:00:00")
        rid = _write_receipt(self.state_dir, ret, seed="undo-retry")
        pair = ph.match_returned(self.app, [rid])["pairs"][0]
        swapped = ph.swap_in(self.app, [pair["pairId"]], key="k-undo-retry")["swapped"][0]
        swap_id = swapped["swapId"]

        # Fail mid-undo after first project file is restored by making second work dir read-only.
        real_copy = ph._copy_verified_atomic
        calls = {"n": 0}

        def _fail_second_copy(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("read-only filesystem")
            return real_copy(*args, **kwargs)

        with mock.patch.object(ph, "_copy_verified_atomic", side_effect=_fail_second_copy):
            with self.assertRaises(OSError):
                ph.undo_swap(self.app, swap_id)

        jpath = ph._swap_path(self.app, swap_id)
        journal_mid = json.loads(jpath.read_text(encoding="utf-8"))
        self.assertEqual(journal_mid["status"], "undoing")
        self.assertTrue(journal_mid.get("undoError"))

        shown_mid = ph.show_mend(self.app)
        pair_mid = next(p for p in shown_mid["pairs"] if p["pairId"] == pair["pairId"])
        self.assertTrue(pair_mid.get("undoError"))

        # Retry undo once disk error clears -> completes cleanly and restores all hashes; archive untouched.
        ph.undo_swap(self.app, swap_id)
        journal_done = json.loads(jpath.read_text(encoding="utf-8"))
        self.assertEqual(journal_done["status"], "undone")
        self.assertNotIn("undoError", journal_done)
        self.assertEqual(file_sha256(copy_a), orig_sha)
        self.assertEqual(file_sha256(copy_b), orig_sha)
        self.assertEqual(file_sha256(orig), orig_sha)

    def test_early_swap_rollback_failure_logs_and_records_undo_error(self) -> None:
        orig = self.archive_root / "2026-12" / "EARLY_RB.jpg"
        _make_distinct_photo(orig, 46, exif_dt="2026:12:17 10:00:00")
        _add_asset_to_index(
            self.index_path,
            asset_id="asset_early_rb",
            title="提前回滚",
            rel_path="2026-12/EARLY_RB.jpg",
            disk_path=orig,
            captured_at="2026-12-17T10:00:00Z",
        )
        ret = self.repaired_dir / "EARLY_RB_wink.jpg"
        _retouch_photo(orig, ret, brightness=1.18, exif_dt="2026:12:17 10:00:00")
        rid = _write_receipt(self.state_dir, ret, seed="early-rb")
        pair = ph.match_returned(self.app, [rid])["pairs"][0]

        def _stop_after_archive_copy(step: str, _sid: str) -> None:
            if step == "after_archive_copy":
                raise ph._OperationStopped("stop now")

        with mock.patch.object(ph, "_rollback_early_swap", side_effect=OSError("disk locked")):
            with self.assertLogs("media_ops.processing_history", level="WARNING") as cm:
                with self.assertRaises(ph._OperationStopped):
                    ph._swap_single_pair(self.app, pair["pairId"], key="k-early-rb", after_step=_stop_after_archive_copy)
        self.assertIn("OSError", "\n".join(cm.output))
        active = ph._find_active_swap_for_pair(self.app, pair["pairId"])
        self.assertIsNotNone(active)
        assert active is not None
        self.assertEqual(active["status"], "archive_copied")
        self.assertTrue(active.get("undoError"))
        shown = ph.show_mend(self.app)
        pair_view = next(p for p in shown["pairs"] if p["pairId"] == pair["pairId"])
        self.assertTrue(pair_view.get("undoError"))

    def test_show_mend_marks_works_unreadable_when_list_projects_fails(self) -> None:
        from studio._project_paths import ProjectStoreError

        group_dir = self.base / "groups" / "unreadable-grp"
        ws_a = group_dir / "piece-1"
        ws_a.mkdir(parents=True, exist_ok=True)
        write_json_atomic(group_dir / "project-manifest.json", {"title": "一组测试"})
        proj = self.app.store.create_project(title="第一集", local_workspace=str(ws_a))
        pid = str(proj["id"])

        with mock.patch.object(
            self.app.store,
            "list_projects",
            side_effect=ProjectStoreError("store_unavailable", "项目存储无法读取"),
        ):
            with self.assertLogs("media_ops.processing_history", level="WARNING"):
                data = ph.show_mend(self.app, project_id=pid)
        self.assertTrue(data.get("worksUnreadable"))
        self.assertIn("pairs", data)
        self.assertIn("todo", data)


if __name__ == "__main__":
    unittest.main()

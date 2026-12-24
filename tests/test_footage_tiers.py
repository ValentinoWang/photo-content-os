"""Tests for F25 three-tier footage triage, trash/skip apply, undo, and Desk bindings."""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from atomic_write import write_bytes_atomic, write_text_atomic
from intake import asset_library_index
from intake import footage_tiers as ft
from studio.desk.registry import Registry
from studio.routes import footage


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


class FakeTrashBackend:
    """In-tempdir recoverable trash backend matching media_trash_flow.TrashBackend."""

    available = True
    recovery_proven = True

    def __init__(self, trash_dir: Path) -> None:
        self.trash_dir = trash_dir
        self.trash_dir.mkdir(parents=True, exist_ok=True)
        self.locations: dict[str, Path] = {}
        self.move_calls: list[Path] = []
        self.restore_calls: list[str] = []
        self.corrupt_next_restore = False
        self.fail_move_names: set[str] = set()
        self.fail_restore_times: int = 0
        self.on_before_move = None

    def move_to_trash(self, source: Path, *, candidate_number: str) -> str:
        if self.on_before_move is not None:
            self.on_before_move(source)
        self.move_calls.append(source)
        if source.name in self.fail_move_names:
            raise RuntimeError(f"simulated move failure for {source.name}")
        target = self.trash_dir / f"{candidate_number}-{source.name}"
        shutil.move(str(source), str(target))
        loc = f"fake-{candidate_number}"
        self.locations[loc] = target
        return loc

    def verify_in_trash(self, trash_location_id: str, expected_sha256: str) -> bool:
        path = self.locations.get(trash_location_id)
        return bool(path and path.is_file() and _sha256(path) == expected_sha256)

    def restore_from_trash(self, trash_location_id: str, destination: Path, *, candidate_number: str) -> Path:
        self.restore_calls.append(trash_location_id)
        if self.fail_restore_times > 0:
            self.fail_restore_times -= 1
            raise RuntimeError("simulated restore failure")
        path = self.locations.get(trash_location_id)
        if path is None or not path.is_file():
            raise FileNotFoundError(trash_location_id)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(destination))
        if self.corrupt_next_restore:
            self.corrupt_next_restore = False
            write_bytes_atomic(destination, b"corrupted-bytes-on-restore")
        self.locations.pop(trash_location_id, None)
        return destination

    def verify_restored(self, restored_path: Path, expected_sha256: str) -> bool:
        return restored_path.is_file() and _sha256(restored_path) == expected_sha256


def _save_jpeg(path: Path, image: Image.Image) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="JPEG", quality=92)
    return path


def _make_sharp_image(path: Path, *, seed: int = 0) -> Path:
    img = Image.new("RGB", (320, 240), (220, 230, 240))
    draw = ImageDraw.Draw(img)
    for i in range(0, 320, 16):
        color = ((i * 3 + seed * 37) % 200, (i * 5 + seed * 17) % 180, (i * 7 + seed * 29) % 190)
        draw.rectangle([i, 0, i + 8, 240], fill=color)
    for j in range(0, 240, 20):
        draw.line([0, j, 320, j], fill=(10, 10, 10), width=2)
    draw.rectangle([80 + (seed % 5) * 8, 60, 220, 180], outline=(255, 0, 0), width=4)
    return _save_jpeg(path, img)


def _make_blur_image(path: Path) -> Path:
    img = Image.new("RGB", (320, 240), (140, 150, 160))
    draw = ImageDraw.Draw(img)
    draw.ellipse([60, 40, 260, 200], fill=(180, 140, 120))
    blurred = img.filter(ImageFilter.GaussianBlur(radius=18))
    return _save_jpeg(path, blurred)


def _make_dark_image(path: Path) -> Path:
    img = Image.new("RGB", (320, 240), (3, 3, 4))
    return _save_jpeg(path, img)


def _make_corrupt_image(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(path, b"\xff\xd8\xff\xe0not-a-real-jpeg-corrupted-payload")
    return path


def _make_video(path: Path, *, duration_sec: float, color: str = "blue", size: str = "320x180", fps: int = 24) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if color == "pattern":
        src = f"testsrc2=size={size}:rate={fps}:duration={duration_sec}"
    else:
        src = f"color=c={color}:size={size}:rate={fps}:duration={duration_sec}"
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", src,
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration_sec}",
        "-vf", "format=yuv420p",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
        "-g", "24", "-keyint_min", "24", "-sc_threshold", "0",
        "-c:a", "aac", "-b:a", "64k",
        "-movflags", "+faststart",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    return path


def test_single_copy_defects_enter_suggested_cut(tmp_path: Path):
    """Boundary 1: corrupt/dark/blur/short/accidental may enter 建议删 even as the only file."""
    corrupt = _make_corrupt_image(tmp_path / "bad.jpg")
    dark = _make_dark_image(tmp_path / "dark.jpg")
    blur = _make_blur_image(tmp_path / "blur.jpg")
    short_vid = _make_video(tmp_path / "short.mp4", duration_sec=0.5, color="pattern")
    accidental = _make_sharp_image(tmp_path / "acc.jpg", seed=1)

    items = [
        {"assetId": "a-corrupt", "path": str(corrupt), "capturedDate": "2026-06-01", "place": "A"},
        {"assetId": "a-dark", "path": str(dark), "capturedDate": "2026-06-02", "place": "B"},
        {"assetId": "a-blur", "path": str(blur), "capturedDate": "2026-06-03", "place": "C"},
        {"assetId": "a-short", "path": str(short_vid), "capturedDate": "2026-06-04", "place": "D"},
        {"assetId": "a-acc", "path": str(accidental), "capturedDate": "2026-06-05", "place": "E", "isAccidental": True},
    ]

    result = ft.suggest_tiers(items)
    by_id = {r["assetId"]: r for r in result}

    for aid, expected_code, expected_look in [
        ("a-corrupt", "corrupt", ""),
        ("a-dark", "dark", "dim"),
        ("a-blur", "blur", "soft"),
        ("a-short", "short", ""),
        ("a-acc", "accidental", ""),
    ]:
        row = by_id[aid]
        assert row["tier"] == ft.TIER_CUT
        assert row["reasonCode"] == expected_code
        assert row["reasonLabel"]
        assert row["detail"]
        assert row["look"] == expected_look
        assert isinstance(row["bytes"], int) and row["bytes"] > 0

    # suggest_tiers never deletes or modifies files.
    for p in (corrupt, dark, blur, short_vid, accidental):
        assert p.is_file()


def test_single_day_single_place_stays_maybe_with_reason(tmp_path: Path):
    """Boundary 2: sole shot for a (day, place) must NOT enter 建议删; says '这天只有这一个'."""
    lone = _make_sharp_image(tmp_path / "lone.jpg", seed=1)
    pair1 = _make_sharp_image(tmp_path / "p1.jpg", seed=2)
    pair2 = _make_sharp_image(tmp_path / "p2.jpg", seed=3)

    items = [
        {
            "assetId": "lone-1",
            "path": str(lone),
            "capturedDate": "2026-07-01",
            "place": "西湖",
            "modelOpinion": {"tier": ft.TIER_CUT, "confidence": "high", "reason": "模型觉得一般"},
        },
        {"assetId": "pair-1", "path": str(pair1), "capturedDate": "2026-07-02", "place": "海边"},
        {"assetId": "pair-2", "path": str(pair2), "capturedDate": "2026-07-02", "place": "海边"},
    ]
    by_id = {r["assetId"]: r for r in ft.suggest_tiers(items)}
    assert by_id["lone-1"]["tier"] == ft.TIER_MAYBE
    assert "这天只有这一个" in by_id["lone-1"]["detail"]
    assert by_id["lone-1"]["reasonCode"] == ""
    assert by_id["pair-1"]["tier"] == ft.TIER_MAYBE
    assert by_id["pair-2"]["tier"] == ft.TIER_MAYBE


def test_duplicate_live_sha256_check_and_tamper_protection(tmp_path: Path):
    """Boundary 3: exact and burst duplicates require live keeper SHA-256 verification."""
    orig = _make_sharp_image(tmp_path / "orig.jpg", seed=5)
    dup = tmp_path / "dup.jpg"
    shutil.copy2(orig, dup)
    orig_sha = _sha256(orig)

    # Normal verified exact duplicate -> only second enters 建议删.
    items = [
        {"assetId": "d-keep", "path": str(orig), "sha256": orig_sha, "capturedAt": "2026-08-01T10:00:00Z"},
        {"assetId": "d-dup", "path": str(dup), "sha256": orig_sha, "capturedAt": "2026-08-01T10:00:01Z"},
    ]
    by_id = {r["assetId"]: r for r in ft.suggest_tiers(items)}
    assert by_id["d-keep"]["tier"] == ft.TIER_MAYBE
    assert by_id["d-dup"]["tier"] == ft.TIER_CUT
    assert by_id["d-dup"]["reasonCode"] == "duplicate"
    assert by_id["d-dup"]["keepAssetId"] == "d-keep"
    assert by_id["d-dup"]["keepSha256"] == orig_sha

    # Tamper orig bytes on disk so keeper's live sha256 mismatches dup's sha256!
    assert _sha256(orig) == orig_sha
    write_bytes_atomic(orig, orig.read_bytes() + b"\x00")
    assert _sha256(orig) != orig_sha
    tampered_by_id = {r["assetId"]: r for r in ft.suggest_tiers(items)}
    assert tampered_by_id["d-dup"]["tier"] == ft.TIER_MAYBE
    assert tampered_by_id["d-dup"]["reasonCode"] == ""

    # Burst near-duplicate with tampered expectedSha256 on keeper stays 可能有用.
    b1 = _make_sharp_image(tmp_path / "b1.jpg", seed=7)
    b2 = _make_sharp_image(tmp_path / "b2.jpg", seed=7)
    # Slightly change b2 so SHA differs while perceptual dhash stays near-identical.
    img_b2 = Image.open(b2)
    img_b2.putpixel((1, 1), (0, 0, 0))
    _save_jpeg(b2, img_b2)
    burst_items = [
        {"assetId": "b-1", "path": str(b1), "burstGroup": "bg1", "expectedSha256": _sha256(b1)},
        {"assetId": "b-2", "path": str(b2), "burstGroup": "bg1", "expectedSha256": _sha256(b2)},
    ]
    burst_res = {r["assetId"]: r for r in ft.suggest_tiers(burst_items)}
    assert sum(1 for r in burst_res.values() if r["tier"] == ft.TIER_CUT and r["reasonCode"] == "duplicate") == 1

    # Tamper keeper expectedSha256 -> burst duplicate blocked from 建议删.
    keeper_id = next(aid for aid, r in burst_res.items() if r["tier"] == ft.TIER_MAYBE)
    for row in burst_items:
        if row["assetId"] == keeper_id:
            row["expectedSha256"] = "f" * 64
    burst_tampered = {r["assetId"]: r for r in ft.suggest_tiers(burst_items)}
    assert all(r["tier"] == ft.TIER_MAYBE for r in burst_tampered.values())

    # apply_tiers re-verifies keeper SHA-256 on the spot and refuses 409 keeper_mismatch.
    orig2 = _make_sharp_image(tmp_path / "orig2.jpg", seed=9)
    dup2 = tmp_path / "dup2.jpg"
    shutil.copy2(orig2, dup2)
    orig2_sha = _sha256(orig2)
    write_bytes_atomic(orig2, orig2.read_bytes() + b"\x00")
    trash = FakeTrashBackend(tmp_path / "trash")
    with pytest.raises(ft.FootageTiersError) as exc_info:
        ft.apply_tiers(
            "batch-dup",
            [{"assetId": "dup2", "tier": ft.TIER_CUT, "reasonCode": "duplicate", "keepAssetId": "orig2", "keepSha256": orig2_sha}],
            items=[{"assetId": "orig2", "path": str(orig2)}, {"assetId": "dup2", "path": str(dup2)}],
            cut_mode="trash",
            work_root=tmp_path,
            media_root=tmp_path,
            trash_backend=trash,
            state_dir=tmp_path / "state",
        )
    assert exc_info.value.status == 409
    assert exc_info.value.code == "keeper_mismatch"
    assert dup2.is_file()
    assert not trash.move_calls


def test_in_use_never_cut_and_apply_returns_409(tmp_path: Path):
    """Boundary 4: in-use assets never enter 建议删; forced apply returns 409 in_use."""
    dark = _make_dark_image(tmp_path / "in_use_dark.jpg")
    asset_id = asset_library_index.stable_asset_id("proj-a", "in_use_dark.jpg")
    idx_path = tmp_path / "asset-index.json"
    idx = asset_library_index.empty_index()
    idx, _ = asset_library_index.upsert_asset(
        idx,
        {
            "asset_id": asset_id,
            "title": "在用暗镜头",
            "category": "image",
            "public_status": "internal",
            "card_path": f"cards/{asset_id}.asset.md",
            "icloud_copy": None,
            "source_project": "proj-a",
            "source": "proj-a",
            "source_relative_path": "in_use_dark.jpg",
            "source_sha256": _sha256(dark),
            "source_size": dark.stat().st_size,
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "usage": {"favorites": [], "added": [], "used": ["proj-a"]},
        },
    )
    asset_library_index.save_index(idx_path, idx)

    suggested = ft.suggest_tiers(
        [{"assetId": asset_id, "path": str(dark)}],
        asset_index_path=idx_path,
    )
    assert suggested[0]["tier"] == ft.TIER_MAYBE
    assert "在用" in suggested[0]["detail"]

    trash = FakeTrashBackend(tmp_path / "trash")
    with pytest.raises(ft.FootageTiersError) as exc_info:
        ft.apply_tiers(
            "batch-inuse",
            [{"assetId": asset_id, "tier": ft.TIER_CUT, "reasonCode": "dark", "path": str(dark)}],
            cut_mode="trash",
            work_root=tmp_path,
            media_root=tmp_path,
            asset_index_path=idx_path,
            trash_backend=trash,
            state_dir=tmp_path / "state",
        )
    assert exc_info.value.status == 409
    assert exc_info.value.code == "in_use"
    assert dark.is_file()
    assert not trash.move_calls


def test_probe_failure_stays_maybe(tmp_path: Path):
    """BE-11: probe failure or unavailable tool must yield 可能有用, never 建议删."""
    img = _make_sharp_image(tmp_path / "probe_err.jpg", seed=3)

    def _boom(_path: Path, _media_type: str):
        raise RuntimeError("simulated probe crash")

    res = ft.suggest_tiers(
        [{"assetId": "p-err", "path": str(img)}],
        probe_fn=_boom,
    )
    assert res[0]["tier"] == ft.TIER_MAYBE
    assert res[0]["reasonCode"] == ""

    res_unavail = ft.suggest_tiers(
        [{"assetId": "p-unavail", "path": str(img), "image_health": "probe_unavailable"}],
    )
    assert res_unavail[0]["tier"] == ft.TIER_MAYBE


def test_best_tier_capped_at_ten_percent_and_uncertain_stays_maybe(tmp_path: Path):
    """特别好 is capped at <=10% (floor(N/10)); uncertain model opinion stays 可能有用."""
    paths = [_make_sharp_image(tmp_path / f"img_{i:02d}.jpg", seed=i) for i in range(20)]
    items = [
        {
            "assetId": f"img-{i:02d}",
            "path": str(p),
            "capturedDate": "2026-09-01",
            "place": "山顶",
            "modelOpinion": {
                "tier": ft.TIER_BEST,
                "confidence": "high" if i < 5 else "low",
                "uncertain": (i == 0),
                "reason": "构图不错",
            },
        }
        for i, p in enumerate(paths)
    ]
    result = ft.suggest_tiers(items)
    best = [r for r in result if r["tier"] == ft.TIER_BEST]
    assert len(best) == 2  # floor(20 / 10)
    by_id = {r["assetId"]: r for r in result}
    assert by_id["img-00"]["tier"] == ft.TIER_MAYBE  # uncertain must stay 可能有用
    assert by_id["img-01"]["tier"] == ft.TIER_BEST
    assert by_id["img-02"]["tier"] == ft.TIER_BEST


def test_live_photo_pair_moves_together(tmp_path: Path):
    """Live Photo still + video halves share tier and move/undo together."""
    lib = tmp_path / "lib"
    img = _make_sharp_image(lib / "LIVE_0001.JPG", seed=4)
    mov = _make_video(lib / "LIVE_0001.MOV", duration_sec=0.6, color="pattern")
    items = [
        {"assetId": "lp-img", "path": str(img), "contentIdentifier": "cid-abc"},
        {"assetId": "lp-mov", "path": str(mov), "contentIdentifier": "cid-abc"},
    ]
    by_id = {r["assetId"]: r for r in ft.suggest_tiers(items)}
    assert by_id["lp-img"]["pairAssetId"] == "lp-mov"
    assert by_id["lp-mov"]["pairAssetId"] == "lp-img"
    # Still photo is healthy -> both halves stay 可能有用 (even though mov is <1s).
    assert by_id["lp-img"]["tier"] == ft.TIER_MAYBE
    assert by_id["lp-mov"]["tier"] == ft.TIER_MAYBE

    # Explicitly deleting only one half auto-pulls the partner into trash together and undo restores both.
    img_sha, mov_sha = _sha256(img), _sha256(mov)
    trash = FakeTrashBackend(tmp_path / "trash")
    applied = ft.apply_tiers(
        "batch-lp",
        [{"assetId": "lp-img", "tier": ft.TIER_CUT, "reasonCode": "accidental"}],
        items=items,
        cut_mode="trash",
        work_root=lib,
        media_root=lib,
        trash_backend=trash,
        state_dir=tmp_path / "state",
    )
    assert set(applied["trashed"]) == {"lp-img", "lp-mov"}
    assert not img.exists() and not mov.exists()

    undone = ft.undo_tiers(applied["receiptId"], trash_backend=trash, state_dir=tmp_path / "state")
    assert undone["undone"] is True
    assert _sha256(img) == img_sha
    assert _sha256(mov) == mov_sha

    # Conflicting decisions for the two halves fail closed with 422 live_pair_mismatch.
    with pytest.raises(ft.FootageTiersError) as exc_info:
        ft.apply_tiers(
            "batch-lp-conflict",
            [
                {"assetId": "lp-img", "tier": ft.TIER_CUT, "reasonCode": "accidental"},
                {"assetId": "lp-mov", "tier": ft.TIER_MAYBE},
            ],
            items=items,
            cut_mode="trash",
            work_root=lib,
            media_root=lib,
            trash_backend=trash,
            state_dir=tmp_path / "state",
        )
    assert exc_info.value.status == 422
    assert exc_info.value.code == "live_pair_mismatch"


def test_trash_mode_and_undo_verifies_sha256(tmp_path: Path):
    """cut_mode='trash' moves to recoverable trash (30 days); undo restores with SHA-256 verification."""
    lib = tmp_path / "library"
    dark = _make_dark_image(lib / "dark.jpg")
    good = _make_sharp_image(lib / "good.jpg", seed=1)
    dark_sha = _sha256(dark)
    dark_bytes = dark.stat().st_size

    trash = FakeTrashBackend(tmp_path / "trash")
    state = tmp_path / "state"
    applied = ft.apply_tiers(
        "batch-trash",
        [
            {"assetId": "good-1", "tier": ft.TIER_BEST, "path": str(good)},
            {"assetId": "dark-1", "tier": ft.TIER_CUT, "reasonCode": "dark", "path": str(dark)},
        ],
        key="idem-key-1",
        work_root=lib,
        media_root=lib,
        trash_backend=trash,
        state_dir=state,
    )
    assert applied["cutMode"] == "trash"
    assert applied["kept"] == ["good-1"]
    assert applied["trashed"] == ["dark-1"]
    assert applied["skipped"] == []
    assert applied["freedBytes"] == dark_bytes
    assert applied["retentionDays"] == 30
    assert not dark.exists() and good.is_file()

    # Idempotent replay with same key does not move again.
    replay = ft.apply_tiers(
        "batch-trash",
        [{"assetId": "dark-1", "tier": ft.TIER_CUT, "reasonCode": "dark", "path": str(dark)}],
        key="idem-key-1",
        work_root=lib,
        media_root=lib,
        trash_backend=trash,
        state_dir=state,
    )
    assert replay["idempotentReplay"] is True
    assert replay["receiptId"] == applied["receiptId"]

    # Undo restores original file and verifies SHA-256.
    undone = ft.undo_tiers(applied["receiptId"], trash_backend=trash, state_dir=state)
    assert undone["undone"] is True
    assert undone["cutMode"] == "trash"
    assert dark.is_file() and _sha256(dark) == dark_sha

    # Corrupt-on-restore fails SHA-256 check.
    dark2 = _make_dark_image(lib / "dark2.jpg")
    applied2 = ft.apply_tiers(
        "batch-trash-2",
        [{"assetId": "dark-2", "tier": ft.TIER_CUT, "reasonCode": "dark", "path": str(dark2)}],
        work_root=lib,
        media_root=lib,
        trash_backend=trash,
        state_dir=state,
    )
    trash.corrupt_next_restore = True
    with pytest.raises(ft.FootageTiersError) as exc_info:
        ft.undo_tiers(applied2["receiptId"], trash_backend=trash, state_dir=state)
    assert exc_info.value.status in (422, 503)


def test_skip_mode_never_touches_card_and_is_undoable(tmp_path: Path):
    """External/camera-card files auto-select skip mode, never call trash backend, and undo clears receipt."""
    lib = tmp_path / "library"
    lib.mkdir(parents=True, exist_ok=True)
    sd_card = tmp_path / "sd_card" / "DCIM"
    bad_card = _make_dark_image(sd_card / "IMG_0001.JPG")
    good_card = _make_sharp_image(sd_card / "IMG_0002.JPG", seed=2)
    bad_sha = _sha256(bad_card)
    good_sha = _sha256(good_card)

    trash = FakeTrashBackend(tmp_path / "trash")
    state = tmp_path / "state"

    # Auto-resolved to "skip" because sd_card is outside media_root.
    applied = ft.apply_tiers(
        "batch-card",
        [
            {"assetId": "c-bad", "tier": ft.TIER_CUT, "reasonCode": "dark", "path": str(bad_card)},
            {"assetId": "c-good", "tier": ft.TIER_BEST, "path": str(good_card)},
        ],
        media_root=lib,
        trash_backend=trash,
        state_dir=state,
    )
    assert applied["cutMode"] == "skip"
    assert applied["skipped"] == ["c-bad"]
    assert applied["trashed"] == []
    assert bad_card.is_file() and _sha256(bad_card) == bad_sha
    assert good_card.is_file() and _sha256(good_card) == good_sha
    assert trash.move_calls == []

    # Forced cut_mode="trash" on external card refuses without touching file or trash.
    with pytest.raises(ft.FootageTiersError) as exc_info:
        ft.apply_tiers(
            "batch-card-force",
            [{"assetId": "c-bad", "tier": ft.TIER_CUT, "reasonCode": "dark", "path": str(bad_card)}],
            cut_mode="trash",
            media_root=lib,
            trash_backend=trash,
            state_dir=state,
        )
    assert exc_info.value.status == 422
    assert exc_info.value.code == "external_source_skip_only"
    assert bad_card.is_file()
    assert trash.move_calls == []

    # Undo clears the skip receipt without touching card files.
    undone = ft.undo_tiers(applied["receiptId"], state_dir=state)
    assert undone["undone"] is True
    assert undone["cutMode"] == "skip"
    assert undone["clearedSkipped"] == ["c-bad"]
    assert bad_card.is_file() and _sha256(bad_card) == bad_sha


def test_single_usable_segment_calls_f24_split_and_undo(tmp_path: Path):
    """Long video with a single usable segment delegates to F24 split_long_video and undoes cleanly."""
    lib = tmp_path / "library"
    out_dir = tmp_path / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    src = _make_video(lib / "long.mp4", duration_sec=6.0, color="pattern", size="320x180", fps=24)
    src_sha = _sha256(src)

    items = [
        {
            "assetId": "long-1",
            "path": str(src),
            "usableRanges": [{"startFrame": 48, "endFrame": 96}],
        }
    ]
    suggested = ft.suggest_tiers(items)
    assert suggested[0]["tier"] == ft.TIER_MAYBE
    assert "usableRanges" in suggested[0]

    trash = FakeTrashBackend(tmp_path / "trash")
    state = tmp_path / "state"
    applied = ft.apply_tiers(
        "batch-split",
        [{"assetId": "long-1", "tier": ft.TIER_MAYBE, "usableRanges": [{"startFrame": 48, "endFrame": 96}]}],
        items=items,
        cut_mode="trash",
        work_root=lib,
        media_root=lib,
        output_dir=out_dir,
        trash_backend=trash,
        state_dir=state,
    )
    assert len(applied["splitParts"]) == 1
    kept_part = Path(applied["splitParts"][0]["path"])
    assert kept_part.is_file()
    assert len(applied["trashed"]) == 2  # leading [0,48] and trailing [96,end] unusable parts
    assert not src.exists()

    undone = ft.undo_tiers(applied["receiptId"], trash_backend=trash, state_dir=state)
    assert undone["undone"] is True
    assert len(undone["undoneSplits"]) == 1
    assert src.is_file() and _sha256(src) == src_sha
    assert not kept_part.exists()


def test_partial_move_failure_rolls_back_first_item(tmp_path: Path):
    """If item 2 of 3 fails to move, item 1 is restored to original path with no trash leftovers."""
    lib = tmp_path / "library"
    f1 = _make_dark_image(lib / "bad1.jpg")
    f2 = _make_dark_image(lib / "bad2.jpg")
    f3 = _make_dark_image(lib / "bad3.jpg")
    sha1, sha2, sha3 = _sha256(f1), _sha256(f2), _sha256(f3)

    trash = FakeTrashBackend(tmp_path / "trash")
    trash.fail_move_names = {"bad2.jpg"}
    state = tmp_path / "state"

    with pytest.raises(ft.FootageTiersError) as exc_info:
        ft.apply_tiers(
            "batch-partial-fail",
            [
                {"assetId": "b1", "tier": ft.TIER_CUT, "reasonCode": "dark", "path": str(f1)},
                {"assetId": "b2", "tier": ft.TIER_CUT, "reasonCode": "dark", "path": str(f2)},
                {"assetId": "b3", "tier": ft.TIER_CUT, "reasonCode": "dark", "path": str(f3)},
            ],
            work_root=lib,
            media_root=lib,
            trash_backend=trash,
            state_dir=state,
        )
    assert exc_info.value.status == 503
    assert f1.is_file() and _sha256(f1) == sha1
    assert f2.is_file() and _sha256(f2) == sha2
    assert f3.is_file() and _sha256(f3) == sha3
    assert trash.locations == {}


def test_keeper_without_path_rejected_in_trash_and_skip(tmp_path: Path):
    """A duplicate keeper with no file path must be rejected with 409 keeper_mismatch in both modes."""
    lib = tmp_path / "library"
    dup = _make_sharp_image(lib / "dup.jpg", seed=12)
    dup_sha = _sha256(dup)
    trash = FakeTrashBackend(tmp_path / "trash")
    state = tmp_path / "state"

    for mode in ("trash", "skip"):
        with pytest.raises(ft.FootageTiersError) as exc_info:
            ft.apply_tiers(
                f"batch-nopath-{mode}",
                [
                    {
                        "assetId": "dup-no-path",
                        "tier": ft.TIER_CUT,
                        "reasonCode": "duplicate",
                        "keepAssetId": "ghost-keeper",
                        "keepSha256": dup_sha,
                        "path": str(dup),
                    }
                ],
                items=[
                    {"assetId": "ghost-keeper", "sha256": dup_sha, "expectedSha256": dup_sha},
                    {"assetId": "dup-no-path", "path": str(dup), "sha256": dup_sha},
                ],
                cut_mode=mode,
                work_root=lib,
                media_root=lib,
                trash_backend=trash,
                state_dir=state,
            )
        assert exc_info.value.status == 409
        assert exc_info.value.code == "keeper_mismatch"
        assert dup.is_file()
        assert trash.locations == {}


def test_interrupted_apply_persists_receipt_and_recovers(tmp_path: Path):
    """Simulating power loss after item 1 moved leaves an 'applying' receipt; re-entry and undo_tiers both recover."""
    import json as _json

    lib = tmp_path / "library"
    f1 = _make_dark_image(lib / "c1.jpg")
    f2 = _make_dark_image(lib / "c2.jpg")
    sha1, sha2 = _sha256(f1), _sha256(f2)

    trash = FakeTrashBackend(tmp_path / "trash")
    state = tmp_path / "state"
    receipts_dir = state / "tier-receipts"
    captured: dict[str, object] = {}

    def _on_before_move(src: Path) -> None:
        if src.name == "c2.jpg":
            files = list(receipts_dir.glob("*.json")) if receipts_dir.is_dir() else []
            assert files, "expected applying receipt on disk before item 2 moves"
            raw = _json.loads(files[0].read_text(encoding="utf-8"))
            assert raw["status"] == "applying"
            assert len(raw["trashReceipts"]) == 1
            captured["receipt_id"] = raw["receiptId"]
            captured["receipt_text"] = files[0].read_text(encoding="utf-8")
            keys_file = state / "tier-keys.json"
            captured["keys_text"] = keys_file.read_text(encoding="utf-8") if keys_file.is_file() else ""
            # Save item 1's trash copy to simulate the post-crash disk state without running rollback.
            captured["trash_locs"] = dict(trash.locations)
            captured["trash_copy"] = tmp_path / "crash-trash"
            shutil.copytree(trash.trash_dir, captured["trash_copy"])
            raise RuntimeError("simulated power loss")

    trash.on_before_move = _on_before_move
    trash.fail_move_names = {"c2.jpg"}

    with pytest.raises(ft.FootageTiersError):
        ft.apply_tiers(
            "batch-crash",
            [
                {"assetId": "c1", "tier": ft.TIER_CUT, "reasonCode": "dark", "path": str(f1)},
                {"assetId": "c2", "tier": ft.TIER_CUT, "reasonCode": "dark", "path": str(f2)},
            ],
            key="crash-key-1",
            work_root=lib,
            media_root=lib,
            trash_backend=trash,
            state_dir=state,
        )

    # Normal exception path already restored f1.
    assert f1.is_file() and _sha256(f1) == sha1

    # Reconstruct exact post-crash state (f1 missing on disk, sitting in trash, status="applying" receipt persisted).
    crash_lib = tmp_path / "crash-lib"
    crash_lib.mkdir(parents=True, exist_ok=True)
    crash_f1 = crash_lib / "c1.jpg"
    crash_f2 = crash_lib / "c2.jpg"
    shutil.copy2(f2, crash_f2)
    crash_trash = FakeTrashBackend(tmp_path / "crash-trash-live")
    orig_loc_id, orig_loc_path = next(iter(captured["trash_locs"].items()))
    live_copy = crash_trash.trash_dir / orig_loc_path.name
    shutil.copy2(captured["trash_copy"] / orig_loc_path.name, live_copy)
    crash_trash.locations[orig_loc_id] = live_copy

    crash_state = tmp_path / "crash-state"
    (crash_state / "tier-receipts").mkdir(parents=True, exist_ok=True)
    receipt_json = _json.loads(captured["receipt_text"])
    receipt_json["workRoot"] = str(crash_lib)
    for item in receipt_json["trashReceipts"]:
        item["workRoot"] = str(crash_lib)
    write_text_atomic(
        crash_state / "tier-receipts" / f"{captured['receipt_id']}.json",
        _json.dumps(receipt_json, ensure_ascii=False),
        encoding="utf-8",
    )
    if captured["keys_text"]:
        write_text_atomic(crash_state / "tier-keys.json", captured["keys_text"], encoding="utf-8")

    # Re-entering apply_tiers with same key rolls back the interrupted item cleanly.
    with pytest.raises(ft.FootageTiersError) as exc_info:
        ft.apply_tiers(
            "batch-crash",
            [
                {"assetId": "c1", "tier": ft.TIER_CUT, "reasonCode": "dark", "path": str(crash_f1)},
                {"assetId": "c2", "tier": ft.TIER_CUT, "reasonCode": "dark", "path": str(crash_f2)},
            ],
            key="crash-key-1",
            work_root=crash_lib,
            media_root=crash_lib,
            trash_backend=crash_trash,
            state_dir=crash_state,
        )
    assert exc_info.value.status == 409
    assert crash_f1.is_file() and _sha256(crash_f1) == sha1
    assert crash_f2.is_file() and _sha256(crash_f2) == sha2
    assert crash_trash.locations == {}

    # Also verify undo_tiers directly restores an 'applying' receipt.
    shutil.move(str(crash_f1), str(live_copy))
    crash_trash.locations[orig_loc_id] = live_copy
    write_text_atomic(
        crash_state / "tier-receipts" / f"{captured['receipt_id']}.json",
        _json.dumps(receipt_json, ensure_ascii=False),
        encoding="utf-8",
    )
    undone = ft.undo_tiers(captured["receipt_id"], trash_backend=crash_trash, state_dir=crash_state)
    assert undone["undone"] is True
    assert crash_f1.is_file() and _sha256(crash_f1) == sha1


def test_rollback_failure_marks_needs_attention_and_undo_rescues(tmp_path: Path):
    """Rollback failure marks receipt 'needs_attention', returns 503 with N and receiptId, and later undo_tiers rescues."""
    import json as _json

    lib = tmp_path / "library"
    f1 = _make_dark_image(lib / "r1.jpg")
    f2 = _make_dark_image(lib / "r2.jpg")
    sha1, sha2 = _sha256(f1), _sha256(f2)

    trash = FakeTrashBackend(tmp_path / "trash")
    trash.fail_move_names = {"r2.jpg"}
    trash.fail_restore_times = 1
    state = tmp_path / "state"

    with pytest.raises(ft.FootageTiersError) as exc_info:
        ft.apply_tiers(
            "batch-needs-attn",
            [
                {"assetId": "r1", "tier": ft.TIER_CUT, "reasonCode": "dark", "path": str(f1)},
                {"assetId": "r2", "tier": ft.TIER_CUT, "reasonCode": "dark", "path": str(f2)},
            ],
            work_root=lib,
            media_root=lib,
            trash_backend=trash,
            state_dir=state,
        )
    err = exc_info.value
    assert err.status == 503
    assert err.code == "needs_attention"
    assert "1" in err.message
    receipt_id = err.details["receiptId"]
    assert err.details["remainingCount"] == 1
    assert not f1.exists() and f2.is_file()

    saved = _json.loads((state / "tier-receipts" / f"{receipt_id}.json").read_text(encoding="utf-8"))
    assert saved["status"] == "needs_attention"
    assert len(saved["trashReceipts"]) == 1

    # Once backend recovers, undo_tiers rescues the remaining item with SHA-256 verification.
    rescued = ft.undo_tiers(receipt_id, trash_backend=trash, state_dir=state)
    assert rescued["undone"] is True
    assert f1.is_file() and _sha256(f1) == sha1
    assert f2.is_file() and _sha256(f2) == sha2
    assert trash.locations == {}


def test_registry_has_no_footage_tiers_operations():
    """External Desk registry must NOT expose any footage.tiers.* operation."""
    reg = Registry()
    footage.register(reg)
    ops = {op["op"] for op in reg.catalog()["operations"]}
    assert not any(op.startswith("footage.tiers") for op in ops)
    assert not hasattr(ft, "footage_bindings") or list(ft.footage_bindings()) == []

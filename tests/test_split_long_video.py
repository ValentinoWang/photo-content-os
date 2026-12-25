"""Tests for F24 lossless frame-exact long-video splitting (synthetic media only)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic
from intake import asset_library_index
from intake import split_long_video as slv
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
        self.fail_move = False
        self.fail_verify = False

    def move_to_trash(self, source: Path, *, candidate_number: str) -> str:
        if self.fail_move:
            raise RuntimeError("simulated trash move failure")
        target = self.trash_dir / f"{candidate_number}-{source.name}"
        shutil.move(str(source), str(target))
        loc = f"fake-{candidate_number}"
        self.locations[loc] = target
        return loc

    def verify_in_trash(self, trash_location_id: str, expected_sha256: str) -> bool:
        if self.fail_verify:
            return False
        path = self.locations.get(trash_location_id)
        return bool(path and path.is_file() and _sha256(path) == expected_sha256)

    def restore_from_trash(self, trash_location_id: str, destination: Path, *, candidate_number: str) -> Path:
        path = self.locations.get(trash_location_id)
        if path is None or not path.is_file():
            raise FileNotFoundError(trash_location_id)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(destination))
        self.locations.pop(trash_location_id, None)
        return destination

    def verify_restored(self, restored_path: Path, expected_sha256: str) -> bool:
        return restored_path.is_file() and _sha256(restored_path) == expected_sha256


def _make_barcode_video(
    out_path: Path,
    *,
    duration_sec: int = 22,
    fps: int = 30,
    gop: int = 60,
    width: int = 704,
    height: int = 128,
    creation_time: str = "2026-06-15T08:00:00Z",
    silence_windows: list[tuple[float, float]] | None = None,
) -> Path:
    """Create a synthetic H.264 video with an 11-bit frame-number barcode + 48kHz audio."""
    bars = "drawbox=x=0:y=0:w=704:h=64:color=black:t=fill"
    for k in range(11):
        bars += (
            f",drawbox=x={k * 64}:y=0:w=64:h=64:color=white:t=fill"
            f":enable='eq(mod(floor(n/{1 << k}),2),1)'"
        )
    if silence_windows:
        muted = "+".join(f"between(t,{a},{b})" for a, b in silence_windows)
        af = ["-af", f"volume=0:enable='{muted}'"]
    else:
        af = []
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate={fps}:duration={duration_sec}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration_sec}",
        "-vf", f"{bars},format=yuv420p",
        *af,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
        "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0", "-bf", "2",
        "-c:a", "aac", "-b:a", "96k",
        "-metadata", f"creation_time={creation_time}",
        "-movflags", "+faststart",
        str(out_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    return out_path


def _read_barcode_frames(path: Path) -> list[int]:
    proc = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-i", str(path),
            "-vf", "crop=704:64:0:0,scale=11:1:flags=area,format=gray",
            "-fps_mode", "passthrough", "-f", "rawvideo", "-",
        ],
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    buf = proc.stdout
    return [sum((buf[i + k] > 128) << k for k in range(11)) for i in range(0, len(buf) - 10, 11)]


def _make_over_2min_video(out_path: Path) -> Path:
    """Create a tiny synthetic 125s H.264 clip quickly (160x120, 4 fps)."""
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=navy:s=160x120:r=4:d=125",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "35", "-g", "16",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(out_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    return out_path


@pytest.fixture
def env_dirs(tmp_path: Path):
    src_dir = tmp_path / "source"
    out_dir = tmp_path / "published"
    state_dir = tmp_path / "state"
    trash_dir = tmp_path / "trash"
    src_dir.mkdir()
    out_dir.mkdir()
    state_dir.mkdir()
    return SimpleNamespace(
        root=tmp_path,
        src_dir=src_dir,
        out_dir=out_dir,
        state_dir=state_dir,
        trash=FakeTrashBackend(trash_dir),
    )


def _seed_asset_index(index_path: Path, asset_id: str, sha: str, size: int, *, used: list[str] | None = None) -> None:
    index = asset_library_index.empty_index()
    entry = {
        "asset_id": asset_id,
        "title": "长口播原片",
        "category": "video",
        "public_status": "internal",
        "card_path": f"cards/{asset_id}.asset.md",
        "icloud_copy": None,
        "source_project": "demo",
        "source": "demo",
        "source_relative_path": "long.mp4",
        "source_sha256": sha,
        "source_size": size,
        "notes": "",
        "tags": [],
        "uses": [],
        "cuts": [],
        "usage": {"favorites": [], "added": [], "used": list(used or [])},
    }
    updated, _ = asset_library_index.upsert_asset(index, entry)
    asset_library_index.save_index(index_path, updated)


# ---------------------------------------------------------------------------
# 1. Choice persistence (default cut, whole, withdraw, stale_revision, corrupt)
# ---------------------------------------------------------------------------


def test_split_choices_default_whole_withdraw_and_optimistic_lock(env_dirs):
    initial = slv.get_split_choices("plan-01", state_dir=env_dirs.state_dir)
    assert initial == {"planId": "plan-01", "revision": 0, "defaultMode": "cut", "choices": {}}

    # Explicit whole
    r1 = slv.set_split_choice("plan-01", "asset_a", "whole", expected_revision=0, state_dir=env_dirs.state_dir)
    assert r1["mode"] == "whole"
    assert r1["effectiveMode"] == "whole"
    assert r1["revision"] == 1
    assert r1["choices"] == {"asset_a": "whole"}

    # Stale revision rejected with 409
    with pytest.raises(slv.SplitLongVideoError) as exc:
        slv.set_split_choice("plan-01", "asset_a", "cut", expected_revision=0, state_dir=env_dirs.state_dir)
    assert exc.value.status == 409
    assert exc.value.code == "stale_revision"

    # Explicit cut
    r2 = slv.set_split_choice("plan-01", "asset_a", "cut", expected_revision=1, state_dir=env_dirs.state_dir)
    assert r2["effectiveMode"] == "cut"
    assert r2["revision"] == 2
    assert r2["choices"] == {"asset_a": "cut"}

    # Withdraw ("default") clears override back to implicit default cut
    r3 = slv.set_split_choice("plan-01", "asset_a", "default", expected_revision=2, state_dir=env_dirs.state_dir)
    assert r3["mode"] == "default"
    assert r3["effectiveMode"] == "cut"
    assert r3["revision"] == 3
    assert r3["choices"] == {}

    # Re-read matches persisted state
    assert slv.get_split_choices("plan-01", state_dir=env_dirs.state_dir)["choices"] == {}

    # Invalid mode rejected with 422
    with pytest.raises(slv.SplitLongVideoError) as exc_bad:
        slv.set_split_choice("plan-01", "asset_a", "maybe", expected_revision=3, state_dir=env_dirs.state_dir)
    assert exc_bad.value.status == 422

    # Unreadable/corrupted file fails with 503 (never masquerades as empty)
    bad_path = env_dirs.state_dir / "choices" / "plan-bad.json"
    write_text_atomic(bad_path, "{not-json", random_temp=True, cleanup="error")
    with pytest.raises(slv.SplitLongVideoError) as exc_corrupt:
        slv.get_split_choices("plan-bad", state_dir=env_dirs.state_dir)
    assert exc_corrupt.value.status == 503
    assert exc_corrupt.value.code == "choices_unreadable"


def test_whole_choice_skips_split_without_touching_source(env_dirs):
    src = _make_barcode_video(env_dirs.src_dir / "long_skip.mp4", duration_sec=6, fps=30, gop=30)
    orig_sha = _sha256(src)
    slv.set_split_choice("plan-skip", "asset_skip", "whole", expected_revision=0, state_dir=env_dirs.state_dir)

    result = slv.split_long_video(
        src,
        [(0, 90), (90, 180)],
        output_dir=env_dirs.out_dir,
        asset_id="asset_skip",
        plan_id="plan-skip",
        state_dir=env_dirs.state_dir,
        trash_backend=env_dirs.trash,
        backend="ffmpeg",
    )
    assert result["skipped"] is True
    assert result["mode"] == "whole"
    assert result["parts"] == []
    assert result["trashId"] is None
    assert src.is_file() and _sha256(src) == orig_sha
    assert list(env_dirs.out_dir.iterdir()) == []


# ---------------------------------------------------------------------------
# 2. >2-minute rejection (422 cut_mismatch, zero disk writes)
# ---------------------------------------------------------------------------


def test_over_two_minutes_rejected_with_zero_writes(env_dirs):
    src = _make_over_2min_video(env_dirs.src_dir / "too_long.mp4")
    orig_sha = _sha256(src)

    with pytest.raises(slv.SplitLongVideoError) as exc_plan:
        slv.plan_split(src, [(0, 500)], asset_id="asset_long", state_dir=env_dirs.state_dir)
    assert exc_plan.value.status == 422
    assert exc_plan.value.code == "cut_mismatch"

    with pytest.raises(slv.SplitLongVideoError) as exc_split:
        slv.split_long_video(
            src,
            [(0, 500)],
            output_dir=env_dirs.out_dir,
            asset_id="asset_long",
            state_dir=env_dirs.state_dir,
            trash_backend=env_dirs.trash,
            backend="ffmpeg",
        )
    assert exc_split.value.status == 422
    assert exc_split.value.code == "cut_mismatch"
    assert src.is_file() and _sha256(src) == orig_sha
    assert list(env_dirs.out_dir.iterdir()) == []
    assert env_dirs.trash.locations == {}


# ---------------------------------------------------------------------------
# 3. Exact 4-segment non-keyframe cut (ffmpeg + elst/tkhd/mvhd) & undo_split
# ---------------------------------------------------------------------------


def test_exact_four_segment_non_keyframe_cut_and_undo(env_dirs):
    # 22s @ 30fps = 660 frames, GOP=60. Cuts 137, 293, 479 are ALL non-keyframes.
    src = _make_barcode_video(env_dirs.src_dir / "long_clip.mp4", duration_sec=22, fps=30, gop=60)
    orig_sha = _sha256(src)
    orig_size = src.stat().st_size
    index_path = env_dirs.state_dir / "asset_index.json"
    source_id = asset_library_index.stable_asset_id("demo", "long.mp4")
    _seed_asset_index(index_path, source_id, orig_sha, orig_size)

    cuts = [(0, 137), (137, 293), (293, 479), (479, 660)]
    plan = slv.plan_split(src, cuts, asset_id=source_id, plan_id="plan-main", snap_to_pause=False, state_dir=env_dirs.state_dir)
    assert plan["segmentCount"] == 4
    assert plan["mode"] == "cut"  # unclicked defaults to cut

    # Also plant a stale staging directory to confirm retry cleans leftovers.
    stale_stage = env_dirs.out_dir / f".split-staging-{source_id}-stale000"
    stale_stage.mkdir()
    write_bytes_atomic(stale_stage / "partial.mp4", b"half-written", random_temp=True, cleanup="error")

    result = slv.split_long_video(
        src,
        cuts,
        output_dir=env_dirs.out_dir,
        asset_id=source_id,
        plan_id="plan-main",
        state_dir=env_dirs.state_dir,
        asset_index_path=index_path,
        trash_backend=env_dirs.trash,
        backend="ffmpeg",
        key="k-four-parts",
    )
    assert result["verified"] is True
    assert result["verification"]["wholeClipOnce"] is True
    assert result["verification"]["frameCount"] == 660
    assert len(result["parts"]) == 4
    assert result["trashId"] == result["receiptId"]
    assert not src.exists()
    assert not stale_stage.exists()
    assert not list(env_dirs.out_dir.glob(".split-staging-*"))

    # Verify frame barcode accuracy across all 4 parts AND exact concatenation.
    all_seen: list[int] = []
    for part, (sf, ef) in zip(result["parts"], cuts):
        p_path = Path(part["path"])
        assert p_path.is_file()
        assert part["startFrame"] == sf
        assert part["endFrame"] == ef
        assert part["frameCount"] == ef - sf
        assert part["leadMs"] <= plan["maxGopMs"] + 1
        assert part["capturedAt"] is not None
        shown = _read_barcode_frames(p_path)
        assert shown[0] == sf, f"part {part['no']} first frame {shown[0]} != {sf}"
        assert shown[-1] == ef - 1, f"part {part['no']} last frame {shown[-1]} != {ef - 1}"
        assert shown == list(range(sf, ef))
        all_seen.extend(shown)
    assert all_seen == list(range(660))
    # First segment starts at 08:00:00Z, later segments advance monotonically.
    assert result["parts"][0]["capturedAt"] == "2026-06-15T08:00:00Z"
    assert result["parts"][1]["capturedAt"] > result["parts"][0]["capturedAt"]

    # Index contains the 4 new part entries linked to originalAssetId.
    idx_after = asset_library_index.load_index(index_path)
    part_ids = [p["assetId"] for p in result["parts"]]
    for pid in part_ids:
        item = asset_library_index.get_asset(idx_after, pid)
        assert item is not None
        assert item["versions"][-1]["originalAssetId"] == source_id

    # Undo restores original byte-for-byte, deletes part files and index entries.
    app = SimpleNamespace(
        store=SimpleNamespace(state_dir=env_dirs.root / "app-state"),
        trash_backend=env_dirs.trash,
        asset_index_path=index_path,
    )
    undone = slv.undo_split(result["receiptId"], app=app, state_dir=env_dirs.state_dir)
    assert undone["undone"] is True
    assert undone["alreadyUndone"] is False
    assert src.is_file()
    assert _sha256(src) == orig_sha
    assert undone["sha256"] == orig_sha
    for part in result["parts"]:
        assert not Path(part["path"]).exists()
    idx_restored = asset_library_index.load_index(index_path)
    for pid in part_ids:
        assert asset_library_index.get_asset(idx_restored, pid) is None
    assert asset_library_index.get_asset(idx_restored, source_id) is not None

    # Repeat undo is idempotent.
    undone_again = slv.undo_split(result["receiptId"], app=app, state_dir=env_dirs.state_dir)
    assert undone_again["alreadyUndone"] is True

    # Unknown receipt returns 404.
    with pytest.raises(slv.SplitLongVideoError) as exc_404:
        slv.undo_split("split-doesnotexist", app=app, state_dir=env_dirs.state_dir)
    assert exc_404.value.status == 404


# ---------------------------------------------------------------------------
# 4. Pause snapping
# ---------------------------------------------------------------------------


def test_plan_split_snaps_internal_cut_into_audio_pause(env_dirs):
    # 12s clip with a clear silence pause around 5.4s..6.2s; request loose cut near 6.0s.
    src = _make_barcode_video(
        env_dirs.src_dir / "with_pause.mp4",
        duration_sec=12,
        fps=30,
        gop=30,
        silence_windows=[(5.4, 6.2)],
    )
    plan = slv.plan_split(
        src,
        [{"startMs": 0, "endMs": 6350, "exact": False}, {"startMs": 6350, "endMs": 12000, "exact": False}],
        asset_id="asset_pause",
        snap_to_pause=True,
        pause_window_seconds=1.2,
        state_dir=env_dirs.state_dir,
    )
    assert plan["pausesFound"] >= 1
    cut_ms = plan["segments"][1]["startMs"]
    assert 5400 <= cut_ms <= 6200, f"expected cut inside pause 5400..6200ms, got {cut_ms}ms"
    assert plan["segments"][0]["endFrame"] == plan["segments"][1]["startFrame"]
    assert plan["segments"][1]["snappedToPause"] is True


# ---------------------------------------------------------------------------
# 5. Crash recovery, in_use (409), no_space (507), droppedTracks, trash failure
# ---------------------------------------------------------------------------


def test_interrupted_cut_leaves_no_partial_files(env_dirs):
    src = _make_barcode_video(env_dirs.src_dir / "crash_test.mp4", duration_sec=8, fps=30, gop=30)
    orig_sha = _sha256(src)

    def boom(count: int, staging_dir: Path) -> None:
        assert count == 2
        assert staging_dir.is_dir()
        raise RuntimeError("simulated power loss")

    with pytest.raises(RuntimeError, match="simulated power loss"):
        slv.split_long_video(
            src,
            [(0, 107), (107, 240)],
            output_dir=env_dirs.out_dir,
            asset_id="asset_crash",
            state_dir=env_dirs.state_dir,
            trash_backend=env_dirs.trash,
            backend="ffmpeg",
            on_before_publish=boom,
        )
    assert src.is_file() and _sha256(src) == orig_sha
    assert list(env_dirs.out_dir.iterdir()) == []
    assert env_dirs.trash.locations == {}


def test_in_use_and_no_space_leave_source_untouched(env_dirs):
    src = _make_barcode_video(env_dirs.src_dir / "guard_test.mp4", duration_sec=8, fps=30, gop=30)
    orig_sha = _sha256(src)
    orig_size = src.stat().st_size

    # In use via index usage.used
    index_path = env_dirs.state_dir / "index_in_use.json"
    busy_id = asset_library_index.stable_asset_id("demo", "long.mp4")
    _seed_asset_index(index_path, busy_id, orig_sha, orig_size, used=["proj-active"])
    with pytest.raises(slv.SplitLongVideoError) as exc_busy:
        slv.split_long_video(
            src,
            [(0, 107), (107, 240)],
            output_dir=env_dirs.out_dir,
            asset_id=busy_id,
            asset_index_path=index_path,
            state_dir=env_dirs.state_dir,
            trash_backend=env_dirs.trash,
            backend="ffmpeg",
        )
    assert exc_busy.value.status == 409
    assert exc_busy.value.code == "in_use"
    assert src.is_file() and _sha256(src) == orig_sha
    assert list(env_dirs.out_dir.iterdir()) == []

    # Insufficient disk space (507) with exact shortfall bytes
    with pytest.raises(slv.SplitLongVideoError) as exc_space:
        slv.split_long_video(
            src,
            [(0, 107), (107, 240)],
            output_dir=env_dirs.out_dir,
            asset_id="asset_space",
            state_dir=env_dirs.state_dir,
            trash_backend=env_dirs.trash,
            disk_usage_fn=lambda _p: SimpleNamespace(total=10_000_000, used=9_999_000, free=1000),
            backend="ffmpeg",
        )
    assert exc_space.value.status == 507
    assert exc_space.value.code == "no_space"
    assert exc_space.value.details["shortfallBytes"] > 0
    assert src.is_file() and _sha256(src) == orig_sha
    assert list(env_dirs.out_dir.iterdir()) == []


def test_trash_failure_rolls_back_published_parts(env_dirs):
    src = _make_barcode_video(env_dirs.src_dir / "trash_fail.mp4", duration_sec=6, fps=30, gop=30)
    orig_sha = _sha256(src)
    env_dirs.trash.fail_move = True

    with pytest.raises(slv.SplitLongVideoError) as exc:
        slv.split_long_video(
            src,
            [(0, 77), (77, 180)],
            output_dir=env_dirs.out_dir,
            asset_id="asset_tfail",
            state_dir=env_dirs.state_dir,
            trash_backend=env_dirs.trash,
            backend="ffmpeg",
        )
    assert exc.value.status == 503
    assert exc.value.code == "trash_failed"
    assert src.is_file() and _sha256(src) == orig_sha
    assert list(env_dirs.out_dir.iterdir()) == []


def test_dropped_tracks_reported_without_blocking():
    base_stream = dict(
        pix_fmt="", color_space="", color_primaries="", color_transfer="", color_range="",
        width=None, height=None, rotation=0, has_dovi=False, time_base=None, start_time=None,
        duration=None, creation_time=None,
    )
    src_streams = [
        slv._StreamInfo(index=0, codec_type="video", codec_name="hevc", handler_name="Core Media Video", **base_stream),
        slv._StreamInfo(index=1, codec_type="audio", codec_name="aac", handler_name="Core Media Audio", **base_stream),
        slv._StreamInfo(index=2, codec_type="data", codec_name="bin_data", handler_name="Core Media Metadata", **base_stream),
        slv._StreamInfo(index=3, codec_type="data", codec_name="mebx", handler_name="Core Media Metadata", **base_stream),
    ]
    part_streams = src_streams[:2]
    dropped = slv._dropped_tracks(src_streams, part_streams)
    assert len(dropped) == 2
    assert {d["codecName"] for d in dropped} == {"bin_data", "mebx"}
    assert all(d["reason"] == "container_unsupported" for d in dropped)


# ---------------------------------------------------------------------------
# 6. footage_bindings() integrates with studio.routes.footage.Registry
# ---------------------------------------------------------------------------


def test_footage_bindings_register_and_dispatch(env_dirs):
    """Only footage.split.choice is registered externally; split/undo stay internal for F30."""
    app = SimpleNamespace(
        store=SimpleNamespace(state_dir=env_dirs.state_dir),
        trash_backend=env_dirs.trash,
        asset_index_path=env_dirs.state_dir / "missing-index.json",
    )
    ctx = SimpleNamespace(app=app, headers={})
    registry = Registry()
    footage.register(registry)

    registered_ops = {item["op"] for item in registry.catalog()["operations"]}
    assert "footage.split.choice" in registered_ops
    assert "footage.split" not in registered_ops
    assert "footage.split.undo" not in registered_ops

    code, set_resp = registry.dispatch(ctx, "footage.split.choice", {
        "planId": "plan-desk", "assetId": "asset_desk", "mode": "whole", "expectedRevision": 0,
    })
    assert code == 200, set_resp
    assert set_resp["data"]["choices"] == {"asset_desk": "whole"}

    code, get_resp = registry.dispatch(ctx, "footage.split.choice", {"planId": "plan-desk"})
    assert code == 200, get_resp
    assert get_resp["data"]["choices"] == {"asset_desk": "whole"}

    code, denied_split = registry.dispatch(ctx, "footage.split", {
        "sourcePath": "/tmp/any.mp4",
        "ranges": [{"startFrame": 0, "endFrame": 90}],
    })
    assert code == 404, denied_split

    code, denied_undo = registry.dispatch(ctx, "footage.split.undo", {"splitReceiptId": "split-0001"})
    assert code == 404, denied_undo


# ---------------------------------------------------------------------------
# 7. Crash/rollback safety after trash, journal recovery, no-overwrite, fast verify
# ---------------------------------------------------------------------------


def test_receipt_write_failure_after_trash_restores_or_keeps_parts(env_dirs, monkeypatch):
    """If writing the receipt fails after moving the original to trash:
    - When restore succeeds: original is back intact and published parts are removed.
    - When restore ALSO fails: parts stay intact, needs_attention receipt is recorded, 503 raised.
    """
    src = _make_barcode_video(env_dirs.src_dir / "receipt_fail.mp4", duration_sec=6, fps=30, gop=30)
    orig_sha = _sha256(src)
    orig_write_json = slv.write_json_atomic

    # Case A: receipt write fails, restore succeeds -> original restored, parts cleaned up.
    def fail_receipt_once(path: Path, data, **kwargs):
        if Path(path).parent.name == "receipts":
            raise OSError("simulated disk full on receipt write")
        return orig_write_json(path, data, **kwargs)

    monkeypatch.setattr(slv, "write_json_atomic", fail_receipt_once)
    with pytest.raises(OSError, match="simulated disk full on receipt write"):
        slv.split_long_video(
            src,
            [(0, 77), (77, 180)],
            output_dir=env_dirs.out_dir,
            asset_id="asset_rfail1",
            state_dir=env_dirs.state_dir,
            trash_backend=env_dirs.trash,
            backend="ffmpeg",
        )
    assert src.is_file() and _sha256(src) == orig_sha
    assert list(env_dirs.out_dir.iterdir()) == []

    # Case B: receipt write fails once (completed), restore ALSO fails -> parts KEPT + needs_attention 503.
    failed_completed = False

    def fail_completed_receipt(path: Path, data, **kwargs):
        nonlocal failed_completed
        if Path(path).parent.name == "receipts" and data.get("status") == "completed" and not failed_completed:
            failed_completed = True
            raise OSError("simulated receipt write failure")
        return orig_write_json(path, data, **kwargs)

    def fail_restore(_loc, _dest, *, candidate_number):
        raise RuntimeError("simulated trash restore failure")

    monkeypatch.setattr(slv, "write_json_atomic", fail_completed_receipt)
    monkeypatch.setattr(env_dirs.trash, "restore_from_trash", fail_restore)

    with pytest.raises(slv.SplitLongVideoError) as exc:
        slv.split_long_video(
            src,
            [(0, 77), (77, 180)],
            output_dir=env_dirs.out_dir,
            asset_id="asset_rfail2",
            state_dir=env_dirs.state_dir,
            trash_backend=env_dirs.trash,
            backend="ffmpeg",
        )
    assert exc.value.status == 503
    assert exc.value.code == "needs_attention"
    assert "原片在最近删除里" in exc.value.message
    assert "都留着" in exc.value.message
    # Both published parts MUST remain on disk!
    kept_parts = sorted(p.name for p in env_dirs.out_dir.glob("*.mp4"))
    assert len(kept_parts) == 2
    # needs_attention receipt MUST exist on disk.
    receipt_files = list((env_dirs.state_dir / "receipts").glob("*.json"))
    assert len(receipt_files) == 1
    saved = json.loads(receipt_files[0].read_text(encoding="utf-8"))
    assert saved["status"] == "needs_attention"


def test_trashing_journal_recovery_never_deletes_parts(env_dirs):
    """A journal stuck in phase='trashing' must be reconciled on re-entry without deleting parts."""
    src = _make_barcode_video(env_dirs.src_dir / "journal_clip.mp4", duration_sec=6, fps=30, gop=30)
    orig_sha = _sha256(src)
    orig_size = src.stat().st_size

    # Produce two real valid part files and move original into trash to mimic a crash right after move_to_trash.
    part1 = env_dirs.out_dir / "journal_clip_part01.mp4"
    part2 = env_dirs.out_dir / "journal_clip_part02.mp4"
    write_bytes_atomic(part1, b"fake-part-1-data", random_temp=True, cleanup="error")
    write_bytes_atomic(part2, b"fake-part-2-data", random_temp=True, cleanup="error")
    trash_loc = env_dirs.trash.move_to_trash(src, candidate_number="SPLIT-split-crash0001")

    journal_path = env_dirs.state_dir / "journals" / "asset_jrec01.json"
    write_json_atomic(journal_path, {
        "schemaVersion": 1,
        "receiptId": "split-crash0001",
        "phase": "trashing",
        "planId": "plan-jrec",
        "askId": None,
        "key": "k-jrec",
        "originalAssetId": "asset_jrec01",
        "originalVersion": 1,
        "originalPath": str(src),
        "originalSha256": orig_sha,
        "originalBytes": orig_size,
        "outputDir": str(env_dirs.out_dir),
        "candidateNumber": "SPLIT-split-crash0001",
        "trashLocationId": None,  # simulate crash before persisting trashLocationId
        "retentionDays": 30,
        "assetIndexPath": None,
        "addedIndexAssetIds": [],
        "parts": [
            {"assetId": "part1id00001", "no": 1, "path": str(part1), "relativePath": part1.name, "sha256": _sha256(part1), "bytes": part1.stat().st_size},
            {"assetId": "part2id00002", "no": 2, "path": str(part2), "relativePath": part2.name, "sha256": _sha256(part2), "bytes": part2.stat().st_size},
        ],
        "droppedTracks": [],
        "createdAt": "2026-06-15T08:00:00Z",
        "updatedAt": "2026-06-15T08:00:01Z",
    }, random_temp=True, fsync=True, cleanup="error")

    # Case A: original IS found in trash by fingerprint -> completes receipt, keeps parts.
    res = slv.split_long_video(
        src,
        [(0, 90), (90, 180)],
        output_dir=env_dirs.out_dir,
        asset_id="asset_jrec01",
        state_dir=env_dirs.state_dir,
        trash_backend=env_dirs.trash,
        backend="ffmpeg",
    )
    assert res["recovered"] is True
    assert res["receiptId"] == "split-crash0001"
    assert res["trashLocationId"] == trash_loc
    assert part1.is_file() and part2.is_file()
    r_saved = json.loads((env_dirs.state_dir / "receipts" / "split-crash0001.json").read_text(encoding="utf-8"))
    assert r_saved["status"] == "completed"

    # Case B: journal stuck in trashing and original NOT found in trash -> keeps parts + needs_attention 503.
    part3 = env_dirs.out_dir / "missing_part01.mp4"
    write_bytes_atomic(part3, b"keep-me-safe", random_temp=True, cleanup="error")
    journal_miss = env_dirs.state_dir / "journals" / "asset_jmiss1.json"
    write_json_atomic(journal_miss, {
        "schemaVersion": 1,
        "receiptId": "split-miss0001",
        "phase": "trashing",
        "planId": None,
        "askId": None,
        "key": "k-jmiss",
        "originalAssetId": "asset_jmiss1",
        "originalVersion": 1,
        "originalPath": str(env_dirs.src_dir / "gone.mp4"),
        "originalSha256": "0" * 64,
        "originalBytes": 123,
        "outputDir": str(env_dirs.out_dir),
        "candidateNumber": "SPLIT-split-miss0001",
        "trashLocationId": None,
        "retentionDays": 30,
        "assetIndexPath": None,
        "addedIndexAssetIds": [],
        "parts": [
            {"assetId": "part3id00003", "no": 1, "path": str(part3), "relativePath": part3.name, "sha256": _sha256(part3), "bytes": part3.stat().st_size},
        ],
        "droppedTracks": [],
        "createdAt": "2026-06-15T08:00:00Z",
        "updatedAt": "2026-06-15T08:00:01Z",
    }, random_temp=True, fsync=True, cleanup="error")

    with pytest.raises(slv.SplitLongVideoError) as exc_miss:
        slv.split_long_video(
            env_dirs.src_dir / "gone.mp4",
            [(0, 90), (90, 180)],
            output_dir=env_dirs.out_dir,
            asset_id="asset_jmiss1",
            state_dir=env_dirs.state_dir,
            trash_backend=env_dirs.trash,
            backend="ffmpeg",
        )
    assert exc_miss.value.status == 503
    assert exc_miss.value.code == "needs_attention"
    assert part3.is_file() and part3.read_bytes() == b"keep-me-safe"


def test_existing_target_different_content_returns_409_without_writing(env_dirs):
    """If ANY destination filename already exists with different bytes, return 409 name_taken and write nothing."""
    src = _make_barcode_video(env_dirs.src_dir / "conflict_clip.mp4", duration_sec=6, fps=30, gop=30)
    orig_sha = _sha256(src)
    # Conflict specifically on part 2 to prove part 1 is NOT published either!
    conflict_file = env_dirs.out_dir / "conflict_clip_part02.mp4"
    write_bytes_atomic(conflict_file, b"user-existing-video-content", random_temp=True, cleanup="error")

    with pytest.raises(slv.SplitLongVideoError) as exc:
        slv.split_long_video(
            src,
            [(0, 77), (77, 180)],
            output_dir=env_dirs.out_dir,
            asset_id="asset_conflict",
            state_dir=env_dirs.state_dir,
            trash_backend=env_dirs.trash,
            backend="ffmpeg",
        )
    assert exc.value.status == 409
    assert exc.value.code == "name_taken"
    # Part 1 must NOT have been published; part 2 must be untouched; original untouched.
    assert not (env_dirs.out_dir / "conflict_clip_part01.mp4").exists()
    assert conflict_file.read_bytes() == b"user-existing-video-content"
    assert src.is_file() and _sha256(src) == orig_sha


def test_existing_target_same_content_reruns_cleanly_without_overwrite(env_dirs):
    """If all destination files already exist with identical SHA-256, re-run succeeds without overwriting."""
    src = _make_barcode_video(env_dirs.src_dir / "same_clip.mp4", duration_sec=6, fps=30, gop=30)
    orig_bytes = src.read_bytes()
    cuts = [(0, 77), (77, 180)]

    first = slv.split_long_video(
        src,
        cuts,
        output_dir=env_dirs.out_dir,
        asset_id="asset_same01",
        state_dir=env_dirs.state_dir,
        trash_backend=env_dirs.trash,
        backend="ffmpeg",
    )
    assert first["verified"] is True
    inodes_before = {p["path"]: Path(p["path"]).stat().st_ino for p in first["parts"]}

    # Restore original bytes (simulating re-running split when outputs already landed identically).
    write_bytes_atomic(src, orig_bytes, random_temp=True, cleanup="error")
    second = slv.split_long_video(
        src,
        cuts,
        output_dir=env_dirs.out_dir,
        asset_id="asset_same01",
        state_dir=env_dirs.state_dir,
        trash_backend=env_dirs.trash,
        backend="ffmpeg",
    )
    assert second["verified"] is True
    assert second["alreadyExisted"] is True
    # Original files MUST NOT have been replaced (inode unchanged).
    for p in second["parts"]:
        assert Path(p["path"]).stat().st_ino == inodes_before[p["path"]]


def test_42min_synthetic_verification_fast_and_edge_decode_only(env_dirs):
    """42-minute low-res synthetic clip verifies in <60s decoding only head/tail GOP windows."""
    import time

    duration_sec = 42 * 60  # 2520s = 42 minutes
    fps = 5
    gop = 10  # 2-second GOP
    src = env_dirs.src_dir / "long_42m.mp4"
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc=size=160x120:rate={fps}:duration={duration_sec}",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "36",
        "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(src),
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")

    total_frames = duration_sec * fps  # 12600 frames
    # 21 segments of 120s (600 frames each); shift interior boundaries off keyframes.
    bounds = [0] + [i * 600 + 3 for i in range(1, 21)] + [total_frames]
    # Keep every segment <= 120s: shift back 3 instead so max segment is 600 frames (120.0s exact) or use 22 segments.
    bounds = [0] + [i * 573 + 3 for i in range(1, 22)] + [total_frames]
    cuts = [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]

    t0 = time.monotonic()
    res = slv.split_long_video(
        src,
        cuts,
        output_dir=env_dirs.out_dir,
        asset_id="asset_42min",
        state_dir=env_dirs.state_dir,
        trash_backend=env_dirs.trash,
        backend="ffmpeg",
    )
    elapsed = time.monotonic() - t0
    assert res["verified"] is True
    assert elapsed < 60.0, f"42-min split + verify took {elapsed:.1f}s (limit 60s)"
    ver = res["verification"]
    assert ver["wholeClipOnce"] is True
    assert ver["frameCount"] == total_frames
    assert ver["method"] == "packet_md5_plus_edge_decode"
    # Decoded frames across ALL 22 segments must stay strictly within head/tail windows (well below total_frames).
    max_edge_budget = len(cuts) * 4 * gop  # at most 2 GOP head/tail + 1 GOP seek slack each
    assert ver["decodedFrames"] <= max_edge_budget, f"decoded {ver['decodedFrames']} > budget {max_edge_budget}"
    assert ver["decodedFrames"] < total_frames // 5


def test_index_rollback_failure_keeps_parts_and_records_needs_attention(env_dirs, monkeypatch):
    """If rolling back index entries fails after trash fails: keep parts, keep original, record needs_attention."""
    src = _make_barcode_video(env_dirs.src_dir / "idx_rb_fail.mp4", duration_sec=6, fps=30, gop=30)
    orig_sha = _sha256(src)
    orig_size = src.stat().st_size
    index_path = env_dirs.state_dir / "index_rb.json"
    source_id = asset_library_index.stable_asset_id("demo", "long.mp4")
    _seed_asset_index(index_path, source_id, orig_sha, orig_size)
    env_dirs.trash.fail_move = True

    def fail_remove(_idx_path, _ids):
        raise OSError("simulated index rollback failure")

    monkeypatch.setattr(slv, "_remove_index_assets", fail_remove)

    with pytest.raises(slv.SplitLongVideoError) as exc:
        slv.split_long_video(
            src,
            [(0, 77), (77, 180)],
            output_dir=env_dirs.out_dir,
            asset_id=source_id,
            asset_index_path=index_path,
            state_dir=env_dirs.state_dir,
            trash_backend=env_dirs.trash,
            backend="ffmpeg",
        )
    assert exc.value.status == 503
    assert exc.value.code == "needs_attention"
    assert "索引没退干净" in exc.value.message
    # Original is still untouched at source AND published parts are kept (no dangling index entries).
    assert src.is_file() and _sha256(src) == orig_sha
    kept_parts = sorted(p.name for p in env_dirs.out_dir.glob("*.mp4"))
    assert len(kept_parts) == 2
    receipt_files = list((env_dirs.state_dir / "receipts").glob("*.json"))
    assert len(receipt_files) == 1
    assert json.loads(receipt_files[0].read_text(encoding="utf-8"))["status"] == "needs_attention"
    journal_data = json.loads((env_dirs.state_dir / "journals" / f"{source_id}.json").read_text(encoding="utf-8"))
    assert journal_data["phase"] == "needs_attention"


def test_partial_publish_failure_cleans_new_parts_keeps_existing(env_dirs, monkeypatch):
    """If placing part 3 fails: clean newly placed part 2, leave pre-existing identical part 1 untouched."""
    src = _make_barcode_video(env_dirs.src_dir / "partial_pub.mp4", duration_sec=9, fps=30, gop=30)
    orig_bytes = src.read_bytes()
    cuts = [(0, 77), (77, 163), (163, 270)]

    # First run creates all 3 parts cleanly; keep ONLY part 1 on disk as pre-existing identical file.
    first = slv.split_long_video(
        src,
        cuts,
        output_dir=env_dirs.out_dir,
        asset_id="asset_ppub01",
        state_dir=env_dirs.state_dir,
        trash_backend=env_dirs.trash,
        backend="ffmpeg",
    )
    assert len(first["parts"]) == 3
    part1 = Path(first["parts"][0]["path"])
    part2 = Path(first["parts"][1]["path"])
    part3 = Path(first["parts"][2]["path"])
    part1_ino = part1.stat().st_ino
    part2.unlink()
    part3.unlink()
    write_bytes_atomic(src, orig_bytes, random_temp=True, cleanup="error")

    real_link = os.link

    def fail_on_part3(src_p, dst_p):
        if Path(dst_p).resolve() == part3.resolve():
            raise PermissionError("simulated failure placing part 3")
        return real_link(src_p, dst_p)

    monkeypatch.setattr(slv.os, "link", fail_on_part3)
    # Also ensure fallback os.replace fails ONLY on the final publish target part3.
    real_replace = os.replace

    def fail_replace_on_part3(src_p, dst_p):
        if Path(dst_p).resolve() == part3.resolve():
            raise PermissionError("simulated failure replacing part 3")
        return real_replace(src_p, dst_p)

    monkeypatch.setattr(slv.os, "replace", fail_replace_on_part3)

    with pytest.raises(PermissionError, match="simulated failure"):
        slv.split_long_video(
            src,
            cuts,
            output_dir=env_dirs.out_dir,
            asset_id="asset_ppub01",
            state_dir=env_dirs.state_dir,
            trash_backend=env_dirs.trash,
            backend="ffmpeg",
        )
    # Pre-existing identical part 1 MUST remain untouched (same inode).
    assert part1.is_file() and part1.stat().st_ino == part1_ino
    # Newly placed part 2 MUST have been cleaned up; part 3 never created; original intact.
    assert not part2.exists()
    assert not part3.exists()
    assert src.is_file() and _sha256(src) == hashlib.sha256(orig_bytes).hexdigest()


def test_update_index_for_split_writes_part_facts_and_shifts_speech_and_segments(env_dirs):
    """Splitting into 3 parts records each part's duration/capturedAt/facts/place/orientation and shifts part 2 speech within <=1ms."""
    index_path = env_dirs.state_dir / "asset-library" / asset_library_index.INDEX_NAME
    index = asset_library_index.empty_index()
    src_entry = {
        "asset_id": "longsrc00001",
        "title": "长口播原片",
        "category": "video",
        "public_status": "internal",
        "card_path": "cards/longsrc00001.asset.md",
        "icloud_copy": None,
        "source_project": None,
        "source": "batch:b1",
        "source_relative_path": "素材归档/2026/20260515_山路/long.mp4",
        "source_sha256": "a" * 64,
        "source_size": 1000,
        "notes": "",
        "tags": [{"category": "free", "value": "开场", "source": "ai"}],
        "uses": [],
        "cuts": [],
        "place": "山路",
        "facts": "全程边走边聊",
        "width": 1080,
        "height": 1920,
        "orientation": "竖屏",
        "capturedAt": "2026-05-15T18:50:00",
        "segments": [
            {"startMs": 1000, "endMs": 3000, "visual": "出发"},
            {"startMs": 5500, "endMs": 8200, "visual": "转弯"},
            {"startMs": 11000, "endMs": 13000, "visual": "到达"},
        ],
        "speech": [
            {"startMs": 500, "endMs": 2000, "text": "第一段话", "source": "whisper"},
            {"startMs": 6000, "endMs": 8500, "text": "第二段话", "source": "human"},
            {"startMs": 12000, "endMs": 14000, "text": "第三段话", "source": "whisper"},
        ],
    }
    index, _ = asset_library_index.upsert_asset(index, src_entry)
    asset_library_index.save_index(index_path, index)

    parts = [
        {"assetId": "part00000001", "no": 1, "relativePath": "p1.mp4", "sha256": "1" * 64, "bytes": 300,
         "startMs": 0, "endMs": 5000, "durationMs": 5000},
        {"assetId": "part00000002", "no": 2, "relativePath": "p2.mp4", "sha256": "2" * 64, "bytes": 350,
         "startMs": 5000, "endMs": 10000, "durationMs": 5000},
        {"assetId": "part00000003", "no": 3, "relativePath": "p3.mp4", "sha256": "3" * 64, "bytes": 350,
         "startMs": 10000, "endMs": 15000, "durationMs": 5000},
    ]
    added, _ = slv._update_index_for_split(index_path, "longsrc00001", parts)
    assert added == ["part00000001", "part00000002", "part00000003"]

    reloaded = asset_library_index.load_index(index_path)
    p1 = asset_library_index.get_asset(reloaded, "part00000001")
    p2 = asset_library_index.get_asset(reloaded, "part00000002")
    p3 = asset_library_index.get_asset(reloaded, "part00000003")
    assert p1["durationMs"] == 5000 and p1["capturedAt"] == "2026-05-15T18:50:00"
    assert p2["durationMs"] == 5000 and p2["capturedAt"] == "2026-05-15T18:50:05"
    assert p3["durationMs"] == 5000 and p3["capturedAt"] == "2026-05-15T18:50:10"
    for p in (p1, p2, p3):
        assert p["orientation"] == "竖屏"
        assert (p["width"], p["height"]) == (1080, 1920)
        assert p["place"] == "山路"
        assert p["versions"][-1]["facts"] == "全程边走边聊"
        assert p["public_status"] == "还没定"

    p2_speech = p2["versions"][-1]["speech"]
    assert len(p2_speech) == 1
    assert p2_speech[0]["text"] == "第二段话"
    assert p2_speech[0]["source"] == "human"
    assert abs(p2_speech[0]["startMs"] - 1000) <= 1
    assert abs(p2_speech[0]["endMs"] - 3500) <= 1
    p2_segs = p2["versions"][-1]["segments"]
    assert len(p2_segs) == 1
    assert abs(p2_segs[0]["startMs"] - 500) <= 1
    assert abs(p2_segs[0]["endMs"] - 3200) <= 1


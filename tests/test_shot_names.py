"""Unit tests for shot display naming in studio.media_review.MediaReview.shots."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from scripts.atomic_write import write_bytes_atomic, write_json_atomic
from studio.media_review import MediaReview
from studio.project_store import ProjectStore


def _build_review_shots(tmp_path: Path, monkeypatch, files: list[tuple[str, str]]) -> dict[str, dict]:
    """Create a real workspace with shots.json for (scene, relative_name) pairs and call MediaReview.shots."""
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    music_root = tmp_path / "music"
    media_root.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    music_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music_root))

    store = ProjectStore(state_dir)
    project = store.create_project(title="命名测试作品")
    workspace = media_root / "naming-work"
    workspace.mkdir(parents=True, exist_ok=True)
    store.connect_workspace(project["id"], str(workspace))

    shots_dir = workspace / "ai-analysis" / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    doc_shots = []
    for idx, (scene, rel_path) in enumerate(files, 1):
        src = workspace / rel_path
        write_bytes_atomic(src, b"fake")
        doc_shots.append({
            "id": f"s{idx:02d}",
            "scene": scene,
            "source_relative_path": rel_path,
            "kind": "photo",
            "status": "selected",
            "model_decision": "selected",
            "frames": [],
            "start_sec": 0.0,
            "end_sec": 2.5,
            "duration_sec": 2.5,
        })

    write_json_atomic(
        shots_dir / "shots.json",
        {"shots": doc_shots, "hook_candidates": [], "run_status": "complete"},
    )
    review = MediaReview(store)
    result = review.shots(project["id"], _capture_times={})
    return {row["filename"]: row for row in result["shots"]}


def test_shot_names_all_cases(tmp_path: Path, monkeypatch):
    files = [
        ("mountain", "山路/20250515_山路_山脊背影_01.mp4"),
        ("repaired", "修过/20250515_山路_山脊背影_01_已修.mp4"),
        ("repaired_no_seq", "修过/20250515_山路_山脊背影_已修.mp4"),
        ("camera", "相机/IMG_1234.mp4"),
        ("camera", "相机/DJI_0001.mp4"),
        ("camera", "相机/DJI_0002.mp4"),
        ("digits", "数字/2.mp4"),
        ("dup_scene", "同名/20250515_山路_山脊背影_1.mp4"),
        ("dup_scene", "同名/20250515_山路_山脊背影_2.mp4"),
        ("mixed", "混排/20250515_山路_Vlog开场_02.mp4"),
    ]
    by_file = _build_review_shots(tmp_path, monkeypatch, files)

    # 1. 标准名：日期_地点_画面_序号
    row_std = by_file["20250515_山路_山脊背影_01.mp4"]
    assert row_std["name"] == "山脊背影 01"
    assert row_std["title"] == "山脊背影"

    # 2. 带「_已修」：状态不进名字
    row_rep = by_file["20250515_山路_山脊背影_01_已修.mp4"]
    assert row_rep["name"] == "山脊背影 01"
    assert row_rep["title"] == "山脊背影"
    assert "已修" not in row_rep["name"]
    row_rep_no_seq = by_file["20250515_山路_山脊背影_已修.mp4"]
    assert row_rep_no_seq["name"] == "山脊背影"
    assert row_rep_no_seq["title"] == "山脊背影"

    # 3. 相机原名：原样保留，不去共同前缀、不把下划线换成点
    for cam in ("IMG_1234.mp4", "DJI_0001.mp4", "DJI_0002.mp4"):
        stem = Path(cam).stem
        assert by_file[cam]["name"] == stem
        assert by_file[cam]["title"] == stem
        assert " · " not in by_file[cam]["name"]

    # 4. 只有数字：不允许出现裸「2」
    row_digit = by_file["2.mp4"]
    assert row_digit["name"] != "2"
    assert not row_digit["name"].isdigit()
    assert row_digit["name"] == "镜头 2"
    assert row_digit["title"] == "镜头 2"

    # 5. 同一场景里两段同名：各自保留画面与序号，不退化成「1」「2」
    row_dup1 = by_file["20250515_山路_山脊背影_1.mp4"]
    row_dup2 = by_file["20250515_山路_山脊背影_2.mp4"]
    assert row_dup1["name"] == "山脊背影 1"
    assert row_dup1["title"] == "山脊背影"
    assert row_dup2["name"] == "山脊背影 2"
    assert row_dup2["title"] == "山脊背影"

    # 6. 中文加英文混排
    row_mixed = by_file["20250515_山路_Vlog开场_02.mp4"]
    assert row_mixed["name"] == "Vlog开场 02"
    assert row_mixed["title"] == "Vlog开场"


def test_scene_sort_by_captured_preserves_legacy_confirmation(tmp_path: Path, monkeypatch):
    """Within each scene shots sort by capture time (missing last), while selected & selection_digest stay on legacy order."""
    from datetime import datetime
    from studio.media_review import digest

    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    music_root = tmp_path / "music"
    for d in (media_root, state_dir, music_root):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music_root))

    store = ProjectStore(state_dir)
    project = store.create_project(title="旧确认兼容")
    workspace = media_root / "compat-work"
    workspace.mkdir(parents=True, exist_ok=True)
    store.connect_workspace(project["id"], str(workspace))

    shots_dir = workspace / "ai-analysis" / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    # Filenames intentionally sort opposite to capture time: 丙 < 丁 < 乙 < 甲 in Unicode.
    specs = [
        ("s-late-a", "山路/20250515_山路_甲_01.mp4", 0.0, "2025-05-15T19:00:00+08:00", True),
        ("s-early", "山路/20250515_山路_乙_02.mp4", 0.0, "2025-05-15T18:42:00+08:00", True),
        ("s-tie-b", "山路/20250515_山路_丙_03.mp4", 0.0, "2025-05-15T19:00:00+08:00", True),
        ("s-tie-b2", "山路/20250515_山路_丙_03.mp4", 3.0, "2025-05-15T19:00:00+08:00", True),
        ("s-missing", "山路/20250515_山路_丁_04.mp4", 0.0, None, False),
    ]
    doc_shots = []
    capture_times = {}
    for sid, rel, start_sec, ts, exists in specs:
        if exists:
            write_bytes_atomic(workspace / rel, b"fake")
        if ts:
            capture_times[rel] = ts
        doc_shots.append({
            "id": sid,
            "scene": "山路",
            "source_relative_path": rel,
            "kind": "photo",
            "status": "selected",
            "model_decision": "selected",
            "frames": [],
            "start_sec": start_sec,
            "end_sec": start_sec + 2.5,
            "duration_sec": 2.5,
        })
    document = {"shots": doc_shots, "hook_candidates": [], "run_status": "complete"}
    write_json_atomic(shots_dir / "shots.json", document)

    # Build legacy order and confirmation record before calling MediaReview.shots.
    def _cap(rel):
        ts = capture_times.get(rel)
        return datetime.fromisoformat(ts).timestamp() if ts else 0

    earliest = min(_cap(s[1]) for s in specs)
    legacy_ordered = sorted(specs, key=lambda s: (earliest, "山路", Path(s[1]).name, s[2]))
    old_selected = [s[0] for s in legacy_ordered]
    old_digest = digest(old_selected)
    write_json_atomic(
        shots_dir / "decisions.json",
        {
            "version": 1,
            "shots": {},
            "confirmation": {
                "confirmed_at": "2025-05-15T20:00:00+00:00",
                "selection_digest": old_digest,
                "evidence_digest": digest(document),
            },
        },
    )

    result = MediaReview(store).shots(project["id"], _capture_times=capture_times)
    # Confirmation and selected/selection_digest must match legacy order exactly.
    assert result["confirmed"] is True
    assert result["selection_digest"] == old_digest
    assert result["selected"] == old_selected
    # Display order: captured ascending, tie broken by filename then start_sec, missing time last.
    assert [row["id"] for row in result["shots"]] == [
        "s-early",    # 18:42
        "s-tie-b",    # 19:00, 丙, start 0.0
        "s-tie-b2",   # 19:00, 丙, start 3.0
        "s-late-a",   # 19:00, 甲
        "s-missing",  # captured == 0 (missing last)
    ]

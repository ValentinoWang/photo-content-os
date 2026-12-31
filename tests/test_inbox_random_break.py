"""F40-r2: 60-round randomized break/resume/undo walkthrough test (real disk, zero stubs)."""
from __future__ import annotations

import json
import os
import random
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from intake import archive_batch, asset_library_index, inbox_desk, split_long_video, take_assets  # noqa: E402
from media_ops import rename_media_file  # noqa: E402
from scripts.atomic_write import write_json_atomic  # noqa: E402
from scripts.media import file_sha256  # noqa: E402
from scripts.media_ops.scan_media_manifest import staging_root  # noqa: E402
from studio.project_store import ProjectStore  # noqa: E402

SEED = 20261225
ROUNDS = 60


class _TempTrash:
    available = True
    recovery_proven = True

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.locations: dict[str, Path] = {}

    def move_to_trash(self, source: Path, *, candidate_number: str) -> str:
        loc = f"rt-{candidate_number}-{len(self.locations) + 1}"
        target = self.root / f"{loc}__{source.name}"
        shutil.move(str(source), str(target))
        self.locations[loc] = target
        return loc

    def verify_in_trash(self, trash_location_id: str, expected_sha256: str) -> bool:
        p = self.locations.get(trash_location_id)
        return bool(p and p.is_file() and file_sha256(p) == expected_sha256)

    def restore_from_trash(self, trash_location_id: str, destination: Path, *, candidate_number: str) -> Path:
        p = self.locations.get(trash_location_id)
        if p is None or not p.is_file():
            raise FileNotFoundError(trash_location_id)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(p), str(destination))
        self.locations.pop(trash_location_id, None)
        return destination

    def verify_restored(self, restored_path: Path, expected_sha256: str) -> bool:
        return restored_path.is_file() and file_sha256(restored_path) == expected_sha256

    def remaining(self) -> list[Path]:
        return [p for p in self.root.rglob("*") if p.is_file()]


def _dir_snap(root: Path, *, skip_names: frozenset[str] = frozenset()) -> dict[str, str]:
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): file_sha256(p)
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.name.startswith(".") and p.name not in skip_names
    }


_ARCH_SKIP = frozenset({"archive_manifest.json", "batch_note.json", "batch_note.md", "batch-note.json", "batch-note.md"})


def _make_jpg(path: Path, color: tuple[int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (48, 32), color).save(path, "JPEG", quality=85)


def _make_mp4(path: Path, color: str, secs: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s=48x32:r=5:d={secs}",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "42", "-pix_fmt", "yuv420p", "-g", "5",
        "-metadata", "creation_time=2026-05-15T10:00:00Z",
        str(path),
    ]
    subprocess.run(cmd, check=True, timeout=60)


def _make_long_mp4(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-v", "error",
        "-f", "lavfi", "-i", "color=c=red:s=48x32:r=5:d=40",
        "-f", "lavfi", "-i", "color=c=green:s=48x32:r=5:d=45",
        "-f", "lavfi", "-i", "color=c=blue:s=48x32:r=5:d=45",
        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
        "-map", "[v]",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "42", "-pix_fmt", "yuv420p", "-g", "5",
        "-metadata", "creation_time=2026-05-15T11:00:00Z",
        str(path),
    ]
    subprocess.run(cmd, check=True, timeout=90)


@pytest.fixture(scope="module")
def media_templates(tmp_path_factory):
    root = tmp_path_factory.mktemp("f40_r2_rand_tpl")
    _make_jpg(root / "lake_a.jpg", (10, 90, 200))
    _make_jpg(root / "lake_b.jpg", (30, 120, 210))
    _make_jpg(root / "road_a.jpg", (180, 140, 60))
    _make_mp4(root / "road_v.mp4", "yellow", 2)
    _make_long_mp4(root / "long_v.mp4")
    return root


def _seed_round(media_root: Path, state_dir: Path, templates: Path, round_no: int) -> tuple[object, str, str, dict, Path, _TempTrash]:
    raw_dir = media_root / "inbox-raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    for f in templates.iterdir():
        shutil.copy2(f, raw_dir / f.name)

    store = ProjectStore(state_dir)
    ws_dir = media_root / "projects" / "existing"
    ws_dir.mkdir(parents=True, exist_ok=True)
    existing_work = store.create_project(title="已有山路", local_workspace=str(ws_dir))
    trash = _TempTrash(state_dir / "trash")
    app = SimpleNamespace(
        store=store,
        trash_backend=trash,
        media_root=media_root,
        asset_index_path=state_dir / "asset-library" / asset_library_index.INDEX_NAME,
    )

    scan_id = f"{round_no:064x}"
    rows = []
    meta = [
        ("lake_a.jpg", "2026-05-15", "湖边", "image", 0),
        ("lake_b.jpg", "2026-05-15", "湖边", "image", 0),
        ("road_a.jpg", "2026-05-16", "山路", "image", 0),
        ("road_v.mp4", "2026-05-16", "山路", "video", 2),
        ("long_v.mp4", "2026-05-16", "山路", "video", 130),
    ]
    manual = []
    for fname, date_s, place, mtype, dur in meta:
        p = raw_dir / fname
        sha = file_sha256(p)
        aid = f"a_{fname.replace('.', '_')}_{round_no}"
        sz = p.stat().st_size
        row = {
            "assetId": aid,
            "path": str(p),
            "absolute_path": str(p),
            "relative_path": fname,
            "filename": fname,
            "extension": p.suffix.lower(),
            "media_type": mtype,
            "size": sz,
            "size_bytes": sz,
            "sha256": sha,
            "capturedDate": date_s,
            "captured_at": f"{date_s}T10:00:00Z",
            "place": place,
            "duration_sec": float(dur),
            "duration_ms": dur * 1000,
        }
        rows.append(row)
        manual.append({
            "assetId": aid,
            "picture": fname.rsplit(".", 1)[0],
            "place": place,
            "event": "郊游",
            "date": date_s,
            "scene": "01 测试",
            "confirmed": True,
            "tier": "可能有用",
        })

    sroot = staging_root()
    sroot.mkdir(parents=True, exist_ok=True)
    write_json_atomic(sroot / f"{scan_id}.json", {
        "scanId": scan_id,
        "sourceKind": "local",
        "sourceLabel": "测试目录",
        "source_root": str(raw_dir),
        "items": rows,
        "incomplete": False,
        "cutMode": "trash",
    }, random_temp=True, fsync=True)
    drafted = rename_media_file.draft_names(scan_id, manual=manual)
    plan_id = drafted["planId"]
    plan_path = sroot / f"names-{plan_id}.json"
    plan_doc = json.loads(plan_path.read_text(encoding="utf-8"))
    analysis = dict(plan_doc.get("analysis") or {})
    long_segs = [
        {"startMs": 0, "endMs": 40_000},
        {"startMs": 40_000, "endMs": 85_000},
        {"startMs": 85_000, "endMs": 130_000},
    ]
    for row in rows:
        aid = row["assetId"]
        if row["filename"] == "long_v.mp4":
            analysis[aid] = {
                "picture": "长骑行",
                "scene": "01 测试",
                "confidence": "high",
                "tier": "可能有用",
                "segments": list(long_segs),
            }
        else:
            analysis[aid] = {
                "picture": row["filename"].rsplit(".", 1)[0],
                "scene": "01 测试",
                "confidence": "high",
                "tier": "可能有用",
                "segments": [],
            }
    for n_entry in plan_doc.get("names") or []:
        if isinstance(n_entry, dict) and str(n_entry.get("assetId") or "").startswith("a_long_v_mp4_"):
            n_entry["segments"] = list(long_segs)
    plan_doc["analysis"] = analysis
    plan_doc["changedBy"] = "model"
    write_json_atomic(plan_path, plan_doc, random_temp=True, fsync=True)
    return app, scan_id, plan_id, existing_work, ws_dir.resolve(), trash


def test_random_60_rounds_break_resume_or_undo(tmp_path, monkeypatch, media_templates):
    rng = random.Random(SEED)
    for r in range(1, ROUNDS + 1):
        rdir = tmp_path / f"round-{r}"
        media_root = rdir / "media"
        state_dir = rdir / "state"
        music_root = rdir / "music"
        for d in (media_root, state_dir, music_root):
            d.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
        monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music_root))

        app, scan_id, plan_id, existing_work, existing_ws, trash = _seed_round(
            media_root, state_dir, media_templates, r
        )
        existing_ws_before = _dir_snap(existing_ws)

        desk0 = inbox_desk.read_desk(app, scan_id=scan_id, plan_id=plan_id)
        road_alb = next(a for a in desk0["albums"] if a["place"] == "山路")
        lake_alb = next(a for a in desk0["albums"] if a["place"] == "湖边")

        road_choice = rng.choice(["none", "existing", "new_a"])
        lake_choice = rng.choice(["none", "existing", "new_a", "new_b"])
        cut_mode = rng.choice(["cut", "whole"])
        break_at = rng.choice(["after_archive", "after_split_unlogged", "unwritable_take"])
        action_after = rng.choice(["resume", "undo"])
        cfg = {
            "seed": SEED,
            "round": r,
            "road_choice": road_choice,
            "lake_choice": lake_choice,
            "cut_mode": cut_mode,
            "break_at": break_at,
            "action_after": action_after,
        }

        def _tw(choice: str):
            if choice == "existing":
                return {"id": existing_work["id"]}
            if choice == "new_a":
                return {"newTitle": "随机作品A"}
            if choice == "new_b":
                return {"newTitle": "随机作品B"}
            return None

        rev = desk0["revision"]
        d = inbox_desk._album_op(app, {
            "scanId": scan_id, "planId": plan_id, "albumId": road_alb["id"],
            "toWork": _tw(road_choice), "expectedRevision": rev,
            "longVideo": {"assetId": f"a_long_v_mp4_{r}", "mode": cut_mode},
        })
        d = inbox_desk._album_op(app, {
            "scanId": scan_id, "planId": plan_id, "albumId": lake_alb["id"],
            "toWork": _tw(lake_choice), "expectedRevision": d["revision"],
        })

        # Ensure fresh albums reflect chosen toWork/longMode.
        road_cur = next(a for a in d["albums"] if a["id"] == road_alb["id"])
        run_id = f"rand-{r}"
        batch_key = f"{run_id}-archive-{road_alb['id']}"
        fresh_plan = inbox_desk._load_plan_fresh(plan_id)
        arch_res = archive_batch.archive_batch(
            plan_id=plan_id,
            batch_revision=int(fresh_plan.get("revision") or 1),
            members=list(road_cur["memberIds"]),
            app=app,
            key=batch_key,
            rename=True,
            place="山路",
            kept_ids=set(),
        )
        long_snaps = inbox_desk._snapshot_long_videos(road_cur)
        entry = {
            "albumId": road_alb["id"],
            "planId": plan_id,
            "batchKey": batch_key,
            "title": "山路",
            "receiptId": arch_res["receiptId"],
            "batchId": arch_res["batchId"],
            "archivedCount": len(arch_res.get("verified") or road_cur["memberIds"]),
            "toWork": dict(road_cur["toWork"]) if isinstance(road_cur.get("toWork"), dict) else None,
            "longVideos": long_snaps,
            "next": "split" if cut_mode == "cut" else ("take" if road_cur.get("toWork") else "done"),
        }
        if break_at == "after_split_unlogged" and cut_mode == "cut":
            lv = long_snaps[0]
            arch_path = inbox_desk._find_archived_copy_path(app, arch_res["receiptId"], lv["assetId"])
            assert arch_path is not None and arch_path.is_file(), cfg
            sres = split_long_video.split_long_video(
                arch_path, lv["ranges"], asset_id=lv["assetId"], plan_id=plan_id,
                key=f"{batch_key}-split-{lv['assetId']}", app=app,
            )
            assert sres.get("receiptId"), cfg

        j_path = inbox_desk._apply_all_path(plan_id)
        write_json_atomic(j_path, {
            "schemaVersion": 1,
            "runId": run_id,
            "key": run_id,
            "planId": plan_id,
            "scanId": scan_id,
            "baseRevision": d["revision"],
            "cutMode": "trash",
            "state": "failed",
            "steps": {
                "answer": {"status": "done", "priorAnswers": {}, "priorAskComplete": False, "priorAnswerUndo": {}},
                "archive": {
                    "status": "failed",
                    "archiveReceipts": [entry],
                    "splitReceipts": [],
                    "notSplit": [],
                    "takeReceipts": [],
                    "notTaken": [],
                    "createdWorks": {},
                    "takeKeys": {},
                },
                "trash": {"status": "pending"},
            },
            "revertedSteps": [],
            "createdAt": "2026-12-25T00:00:00Z",
            "updatedAt": "2026-12-25T00:00:00Z",
        }, random_temp=True, fsync=True)
        st_path, st_doc = inbox_desk._load_desk_state(plan_id, scan_id)
        st_doc["commits"] = [{
            "commitId": f"{run_id}-commit",
            "archiveReceipts": [entry],
            "splitReceipts": [],
            "notSplit": [],
            "takeReceipts": [],
            "notTaken": [],
            "createdWorks": {},
            "takeKeys": {},
            "createdAt": "2026-12-25T00:00:00Z",
        }]
        inbox_desk._sync_flat_receipts(st_doc)
        inbox_desk._bump_and_save(st_path, st_doc)

        if break_at == "unwritable_take" and os.geteuid() != 0 and (road_choice == "existing" or lake_choice == "existing"):
            ex_inbox = existing_ws / "unclassified"
            ex_inbox.mkdir(parents=True, exist_ok=True)
            orig_m = stat.S_IMODE(ex_inbox.stat().st_mode)
            try:
                ex_inbox.chmod(0o555)
                done_mid = inbox_desk.apply_desk_all(app, scan_id=scan_id, plan_id=plan_id, run_id=run_id, resume=True)
                assert done_mid["desk"]["lastCommit"]["notTaken"], cfg
            finally:
                ex_inbox.chmod(orig_m)
            if action_after == "resume":
                _, cur_st = inbox_desk._load_desk_state(plan_id, scan_id)
                ret = inbox_desk._commit_op(app, {
                    "scanId": scan_id, "planId": plan_id, "action": "take", "expectedRevision": cur_st["revision"],
                })
                assert ret["notTaken"] == [], (cfg, ret)
        elif action_after == "resume":
            done_r = inbox_desk.apply_desk_all(app, scan_id=scan_id, plan_id=plan_id, run_id=run_id, resume=True)
            assert not done_r["desk"]["lastCommit"]["notTaken"], (cfg, done_r["desk"]["lastCommit"])
            assert not done_r["desk"]["lastCommit"]["notSplit"], (cfg, done_r["desk"]["lastCommit"])

        if action_after == "undo":
            _, cur_st = inbox_desk._load_desk_state(plan_id, scan_id)
            inbox_desk.undo_desk_all(app, plan_id=plan_id, run_id=run_id, expected_revision=cur_st["revision"])
            assert _dir_snap(media_root / archive_batch.ARCHIVE_ROOT_DIRNAME, skip_names=_ARCH_SKIP) == {}, cfg
            assert trash.remaining() == [], (cfg, trash.remaining())
            assert _dir_snap(existing_ws) == existing_ws_before, cfg
            assert [p["id"] for p in app.store.list_projects()] == [existing_work["id"]], cfg
            assert app.store.deleted_projects() == [], cfg
        else:
            # Verify expected counts in archive and every target work.
            arch_snap = _dir_snap(media_root / archive_batch.ARCHIVE_ROOT_DIRNAME, skip_names=_ARCH_SKIP)
            expected_arch = 7 if cut_mode == "cut" else 5  # 2 lake + 2 road + (3 parts | 1 whole)
            assert len(arch_snap) == expected_arch, (cfg, list(arch_snap.keys()))

            def _expected_count(target_choice: str) -> int:
                cnt = 0
                if road_choice == target_choice:
                    cnt += 5 if cut_mode == "cut" else 3
                if lake_choice == target_choice:
                    cnt += 2
                return cnt

            ex_inbox_files = list((existing_ws / "unclassified").rglob("*")) if (existing_ws / "unclassified").exists() else []
            ex_inbox_files = [p for p in ex_inbox_files if p.is_file()]
            assert len(ex_inbox_files) == _expected_count("existing"), (cfg, ex_inbox_files)
            for label, title in (("new_a", "随机作品A"), ("new_b", "随机作品B")):
                want = _expected_count(label)
                projs = [p for p in app.store.list_projects() if p["title"] == title]
                if want == 0:
                    assert projs == [], (cfg, projs)
                else:
                    assert len(projs) == 1, (cfg, projs)
                    ws_p = app.store.local_workspace_path(projs[0]["id"])
                    p_files = [p for p in (ws_p / "unclassified").rglob("*") if p.is_file()]
                    assert len(p_files) == want, (cfg, p_files)
                    if road_choice == label:
                        part_names = [p.name for p in p_files if "_part0" in p.name]
                        assert len(part_names) == (3 if cut_mode == "cut" else 0), (cfg, part_names)

        # Clean up per-round directory to stay light on disk.
        shutil.rmtree(rdir, ignore_errors=True)

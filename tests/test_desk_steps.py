"""Tests for studio.roughcut.desk_steps and MediaReview film/filmposter media kinds."""
from __future__ import annotations

import hashlib
import http.client
import json
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from scripts.atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic
from studio._project_paths import ProjectStoreError
from studio.project_store import ProjectStore
from studio.roughcut import film_store
from studio.roughcut.desk_steps import desk_steps
from studio.server import StudioApplication


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_mp4(path: Path, duration: float = 2.0, color: str = "teal") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=24:d={duration}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-movflags", "+faststart", str(path),
        ],
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    return path


def _steps_by_id(result: dict) -> dict[str, dict]:
    return {step["id"]: step for step in result["steps"]}


def _assert_single_now_and_no_done_after(result: dict) -> None:
    nows = [i for i, step in enumerate(result["steps"]) if step["state"] == "now"]
    assert len(nows) <= 1, f"expected at most one now step, got {nows}"
    if nows:
        first_now = nows[0]
        for step in result["steps"][first_now + 1:]:
            assert step["state"] in ("todo", "unreadable"), (
                f"step {step['id']} after now had state {step['state']}"
            )


def _make_app(tmp_path: Path, monkeypatch) -> tuple[StudioApplication, Path, dict]:
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    workspace = media_root / "projects/trip/work"
    workspace.mkdir(parents=True)
    write_json_atomic(workspace.parent / "project-manifest.json", {"title": "周末去山里"})
    write_json_atomic(workspace / "project-manifest.json", {"title": "20261225_两天一夜_进山"})
    store = ProjectStore(tmp_path / "state")
    project = store.create_project(title="20261225_两天一夜_进山", local_workspace=str(workspace))
    app = StudioApplication(store)
    return app, workspace, project


def _write_shots(
    workspace: Path,
    count: int,
    *,
    run_status: str = "complete",
    status: str = "selected",
    progress: dict | None = None,
) -> list[dict]:
    shots_dir = workspace / "ai-analysis/shots"
    frames_dir = shots_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for i in range(count):
        sid = f"S{i:04d}"
        frame_rel = f"ai-analysis/shots/frames/{sid}.jpg"
        write_bytes_atomic(workspace / frame_rel, b"\xff\xd8\xff\xd9")
        rows.append({
            "id": sid,
            "kind": "video",
            "scene": "travel",
            "source_relative_path": f"travel/clip_{i:02d}.mp4",
            "start_sec": 0,
            "end_sec": 3,
            "duration_sec": 3,
            "frames": [frame_rel],
            "status": status,
            "model_decision": "精选" if status == "selected" else None,
            "rejection_reasons": [],
            "model_reason": "画面清楚",
        })
    write_json_atomic(shots_dir / "shots.json", {"shots": rows, "run_status": run_status, "hook_candidates": []})
    if progress is not None:
        write_json_atomic(shots_dir / "progress.json", progress)
    elif (shots_dir / "progress.json").exists():
        (shots_dir / "progress.json").unlink()
    return rows


def _pass_checks(_video, **_kwargs):
    return {
        "state": "ready",
        "checks": [{"id": "picture", "title": "画面", "status": "pass", "detail": "正常", "errorCodes": []}],
        "errorCodes": [],
        "summary": {"ok": True},
        "meta": {"durationSeconds": 2.0, "width": 320, "height": 180, "fps": 24.0, "frameCount": 48},
    }


class _StubRoughcut:
    def __init__(self, state_payload: dict):
        self.payload = state_payload

    def state(self, _project_id: str) -> dict:
        return self.payload


def _patch_ledger(app: StudioApplication, project_id: str, updater) -> None:
    proj_dir = film_store._safe_project_dir(app.store.state_dir, project_id)
    path = proj_dir / "films.json"
    ledger = json.loads(path.read_text(encoding="utf-8"))
    updater(ledger)
    write_json_atomic(path, ledger)


def test_desk_steps_full_progression_and_labels(tmp_path, monkeypatch):
    app, workspace, project = _make_app(tmp_path, monkeypatch)
    pid = project["id"]

    # 1. Empty workspace
    res = desk_steps(app, project)
    assert res["projectId"] == pid
    assert res["title"] == "两天一夜 · 进山"
    assert res["workspaceLabel"] == "周末去山里"
    assert res["sourceMode"] == "workspace"
    assert res["filmLabel"] is None
    _assert_single_now_and_no_done_after(res)
    s = _steps_by_id(res)
    assert s["assets"] == {"id": "assets", "title": "素材", "note": "还没有素材", "state": "now"}
    assert "thumb" not in s["assets"]
    assert s["shots"] == {"id": "shots", "title": "挑镜头", "note": "还没挑", "state": "todo"}
    assert s["cut"] == {"id": "cut", "title": "配乐卡点", "note": "还没选歌", "state": "todo"}
    assert s["edit"] == {"id": "edit", "title": "精修", "note": "还没开始", "state": "todo"}
    assert s["film"] == {"id": "film", "title": "成片", "note": "还没有", "state": "todo"}

    # 2. Assets imported, shots running
    write_json_atomic(
        workspace / "ai-analysis/media-manifest.json",
        {"items": [{"type": "video"}, {"type": "video"}, {"type": "image"}]},
    )
    _write_shots(workspace, 0, run_status="running", progress={"status": "running"})
    res = desk_steps(app, project)
    _assert_single_now_and_no_done_after(res)
    s = _steps_by_id(res)
    assert s["assets"]["note"] == "2 段视频，1 张照片"
    assert s["assets"]["state"] == "done"
    assert s["shots"]["note"] == "正在挑"
    assert s["shots"]["state"] == "now"

    # 3. Shots waiting for review -> thumb from first selected shot
    _write_shots(workspace, 4, run_status="complete", status="selected")
    res = desk_steps(app, project)
    _assert_single_now_and_no_done_after(res)
    s = _steps_by_id(res)
    assert s["shots"]["note"] == "4 个等你过目"
    assert s["shots"]["state"] == "now"
    assert s["shots"]["thumb"].startswith(f"/api/review/pieces/{pid}/media/frame/S0000-")

    # 4. Shots confirmed
    current = app.media_review.shots(pid)
    app.media_review.decide(pid, {"expectedVersion": current["version"], "confirm": True})
    res = desk_steps(app, project)
    _assert_single_now_and_no_done_after(res)
    s = _steps_by_id(res)
    assert s["shots"]["note"] == "4 个，已确认"
    assert s["shots"]["state"] == "done"
    assert s["cut"]["note"] == "还没选歌"
    assert s["cut"]["state"] == "now"

    # 5. Cut arranging -> ready with song doneNote; edit stale -> draft ready (no film)
    app.roughcut = _StubRoughcut({
        "status": "arranging",
        "plan": None,
        "plan_revision": None,
        "draft": {"status": "none"},
    })
    s = _steps_by_id(desk_steps(app, project))
    assert s["cut"]["note"] == "正在排"
    assert s["cut"]["state"] == "now"
    assert "doneNote" not in s["cut"]
    assert s["edit"]["note"] == "还没开始"
    assert s["edit"]["state"] == "todo"

    app.roughcut = _StubRoughcut({
        "status": "ready",
        "plan": {"songs": [{"title": "夏夜公路"}]},
        "plan_revision": 2,
        "draft": {"status": "stale"},
    })
    res = desk_steps(app, project)
    _assert_single_now_and_no_done_after(res)
    s = _steps_by_id(res)
    assert s["cut"]["note"] == "按拍子排好了"
    assert s["cut"]["doneNote"] == "夏夜公路"
    assert s["cut"]["state"] == "done"
    assert s["edit"]["note"] == "草稿是上一版"
    assert s["edit"]["state"] == "now"

    # 6. Manual drop-in film WITHOUT revision must NOT mark edit done; film stays todo
    v1_src = _make_mp4(tmp_path / "src1.mp4", duration=1.5, color="teal")
    rec_manual = film_store.receive_film(
        app.store.state_dir,
        project_id=pid,
        revision=project["revision"],
        source_kind="manual",
        export_id="exp-manual",
        local_ref=v1_src,
        sha256=_sha256(v1_src),
        check_runner=_pass_checks,
    )
    _patch_ledger(app, pid, lambda l: l["versions"][0].__setitem__("revision", None))
    app.roughcut = _StubRoughcut({
        "status": "ready",
        "plan": {"songs": [{"title": "夏夜公路"}]},
        "plan_revision": 2,
        "draft": {"status": "ready"},
    })
    res = desk_steps(app, project)
    _assert_single_now_and_no_done_after(res)
    s = _steps_by_id(res)
    assert s["edit"]["note"] == "有草稿"
    assert s["edit"]["state"] == "now"
    assert s["film"]["note"] == "已出 1 版"
    assert s["film"]["state"] == "todo"
    assert s["film"]["thumb"] == f"/api/review/pieces/{pid}/media/filmposter/{rec_manual['versionId']}"
    assert res["filmLabel"] == "第 1 版"

    # 7. Exported film WITH matching revision=2 (today) -> edit done ("HH:MM 导出"), film now ("第 2 版等你看")
    v2_src = _make_mp4(tmp_path / "src2.mp4", duration=1.5, color="navy")
    rec_v2 = film_store.receive_film(
        app.store.state_dir,
        project_id=pid,
        revision=2,
        source_kind="native",
        export_id="exp-2",
        local_ref=v2_src,
        sha256=_sha256(v2_src),
        check_runner=_pass_checks,
    )
    today_dt = datetime.now().astimezone().replace(hour=21, minute=36, second=0, microsecond=0)
    today_iso = today_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    _patch_ledger(app, pid, lambda l: l["versions"][-1].__setitem__("createdAt", today_iso))
    res = desk_steps(app, project)
    _assert_single_now_and_no_done_after(res)
    s = _steps_by_id(res)
    assert s["edit"]["state"] == "done"
    assert s["edit"]["note"] == "21:36 导出"
    assert s["edit"]["thumb"] == f"/api/review/pieces/{pid}/media/filmposter/{rec_v2['versionId']}"
    assert s["film"]["state"] == "now"
    assert s["film"]["note"] == "第 2 版等你看"
    assert res["filmLabel"] == "第 2 版"

    # 8. Non-today export formats as MM-DD HH:MM 导出
    old_dt = (today_dt - timedelta(days=1))
    old_iso = old_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    _patch_ledger(app, pid, lambda l: l["versions"][-1].__setitem__("createdAt", old_iso))
    s = _steps_by_id(desk_steps(app, project))
    assert s["edit"]["note"] == f"{old_dt.strftime('%m-%d %H:%M')} 导出"

    # 9. finalVersionId matching latest version marks film done ("第 2 版，定了")
    _patch_ledger(app, pid, lambda l: l.__setitem__("finalVersionId", rec_v2["versionId"]))
    res = desk_steps(app, project)
    _assert_single_now_and_no_done_after(res)
    s = _steps_by_id(res)
    assert s["film"]["state"] == "done"
    assert s["film"]["note"] == "第 2 版，定了"


def test_no_done_after_now_and_unreadable_is_skipped(tmp_path, monkeypatch):
    app, workspace, project = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    write_json_atomic(workspace / "ai-analysis/media-manifest.json", {"items": [{"type": "video"}]})
    _write_shots(workspace, 2, run_status="complete", status="selected")
    cur = app.media_review.shots(pid)
    app.media_review.decide(pid, {"expectedVersion": cur["version"], "confirm": True})

    src = _make_mp4(tmp_path / "final.mp4", duration=1.2)
    rec = film_store.receive_film(
        app.store.state_dir,
        project_id=pid,
        revision=5,
        source_kind="native",
        export_id="exp-final",
        local_ref=src,
        sha256=_sha256(src),
        check_runner=_pass_checks,
    )
    _patch_ledger(app, pid, lambda l: l.__setitem__("finalVersionId", rec["versionId"]))

    # Cut is NOT done -> cut is now, edit and film MUST be todo even though finalVersionId is set
    app.roughcut = _StubRoughcut({"status": "no_music", "plan": None, "plan_revision": None, "draft": {"status": "none"}})
    res = desk_steps(app, project)
    _assert_single_now_and_no_done_after(res)
    s = _steps_by_id(res)
    assert s["assets"]["state"] == "done"
    assert s["shots"]["state"] == "done"
    assert s["cut"]["state"] == "now"
    assert s["edit"]["state"] == "todo"
    assert s["film"]["state"] == "todo"

    # Shots becomes unreadable -> skip unreadable when choosing now; cut stays done, edit becomes now, film stays todo
    write_text_atomic(workspace / "ai-analysis/shots/shots.json", "{broken")
    app.roughcut = _StubRoughcut({
        "status": "ready",
        "plan": {"songs": [{"title": "夏夜公路"}]},
        "plan_revision": 5,
        "draft": {"status": "ready"},
    })
    # Make film revision mismatch plan_revision so edit is incomplete
    _patch_ledger(app, pid, lambda l: l["versions"][0].__setitem__("revision", 4))
    res = desk_steps(app, project)
    _assert_single_now_and_no_done_after(res)
    s = _steps_by_id(res)
    assert s["assets"]["state"] == "done"
    assert s["shots"]["state"] == "unreadable"
    assert s["shots"]["note"] == "没读到"
    assert s["cut"]["state"] == "done"
    assert s["edit"]["state"] == "now"
    assert s["film"]["state"] == "todo"


def test_corrupt_shots_json_only_marks_shots_unreadable(tmp_path, monkeypatch):
    app, workspace, project = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    write_json_atomic(
        workspace / "ai-analysis/media-manifest.json",
        {"items": [{"type": "video"}, {"type": "image"}]},
    )
    src = _make_mp4(tmp_path / "film.mp4", duration=1.2)
    film_store.receive_film(
        app.store.state_dir,
        project_id=pid,
        revision=project["revision"],
        source_kind="manual",
        export_id="exp-only",
        local_ref=src,
        sha256=_sha256(src),
        check_runner=_pass_checks,
    )
    shots_path = workspace / "ai-analysis/shots/shots.json"
    shots_path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(shots_path, "{not valid json")

    res = desk_steps(app, project)
    s = _steps_by_id(res)
    assert s["shots"]["state"] == "unreadable"
    assert s["shots"]["note"] == "没读到"
    assert s["assets"]["state"] == "done"
    assert s["assets"]["note"] == "1 段视频，1 张照片"
    assert s["cut"]["state"] == "now"
    assert s["cut"]["note"] == "还没选歌"
    assert s["edit"]["state"] == "todo"
    assert s["edit"]["note"] == "还没开始"
    assert s["film"]["state"] == "todo"
    assert s["film"]["note"] == "已出 1 版"
    assert res["filmLabel"] == "第 1 版"
    _assert_single_now_and_no_done_after(res)


def test_corrupt_manifest_films_and_roughcut_are_isolated(tmp_path, monkeypatch):
    app, workspace, project = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    _write_shots(workspace, 3, run_status="complete", status="selected")

    film_dir = film_store._safe_project_dir(app.store.state_dir, pid)
    film_dir.mkdir(parents=True, exist_ok=True)
    write_text_atomic(film_dir / "films.json", "{broken")
    res = desk_steps(app, project)
    s = _steps_by_id(res)
    assert s["film"]["state"] == "unreadable"
    assert s["film"]["note"] == "没读到"
    assert res["filmLabel"] is None
    assert s["shots"]["state"] != "unreadable"
    assert s["assets"]["state"] != "unreadable"
    assert s["cut"]["state"] != "unreadable"
    assert s["edit"]["state"] != "unreadable"

    write_text_atomic(workspace / "ai-analysis/media-manifest.json", "{broken")
    res = desk_steps(app, project)
    s = _steps_by_id(res)
    assert s["assets"]["state"] == "unreadable"
    assert s["assets"]["note"] == "没读到"
    assert s["film"]["state"] == "unreadable"

    from studio.roughcut.application import for_application
    rc = for_application(app)
    rc_path = rc.store.state_path(pid)
    rc_path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(rc_path, "{broken")
    res = desk_steps(app, project)
    s = _steps_by_id(res)
    assert s["cut"]["state"] == "unreadable"
    assert s["cut"]["note"] == "没读到"
    assert s["edit"]["state"] == "unreadable"
    assert s["edit"]["note"] == "没读到"


def test_desk_steps_50_shots_under_200ms(tmp_path, monkeypatch):
    app, workspace, project = _make_app(tmp_path, monkeypatch)
    write_json_atomic(
        workspace / "ai-analysis/media-manifest.json",
        {"items": [{"type": "video"} for _ in range(50)]},
    )
    _write_shots(workspace, 50, run_status="complete", status="selected")
    desk_steps(app, project)
    start = time.perf_counter()
    res = desk_steps(app, project)
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    assert elapsed_ms < 200.0, f"desk_steps took {elapsed_ms:.1f}ms for 50 shots"
    assert _steps_by_id(res)["shots"]["note"] == "50 个等你过目"


def test_media_film_range_poster_cache_and_isolation(tmp_path, monkeypatch):
    app, workspace, proj_a = _make_app(tmp_path, monkeypatch)
    proj_b = app.store.create_project(title="另一作品")
    pid_a, pid_b = proj_a["id"], proj_b["id"]

    film_a = _make_mp4(tmp_path / "film_a.mp4", duration=2.0, color="teal")
    film_b = _make_mp4(tmp_path / "film_b.mp4", duration=2.0, color="maroon")
    rec_a = film_store.receive_film(
        app.store.state_dir,
        project_id=pid_a,
        revision=proj_a["revision"],
        source_kind="manual",
        export_id="exp-a",
        local_ref=film_a,
        sha256=_sha256(film_a),
        check_runner=_pass_checks,
    )
    rec_b = film_store.receive_film(
        app.store.state_dir,
        project_id=pid_b,
        revision=proj_b["revision"],
        source_kind="manual",
        export_id="exp-b",
        local_ref=film_b,
        sha256=_sha256(film_b),
        check_runner=_pass_checks,
    )
    vid_a, vid_b = rec_a["versionId"], rec_b["versionId"]
    total_size = film_a.stat().st_size
    mid = total_size // 2

    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def get(path: str, headers: dict | None = None):
        conn = http.client.HTTPConnection(*server.server_address)
        conn.request("GET", path, headers=headers or {})
        resp = conn.getresponse()
        body = resp.read()
        result = (resp.status, dict(resp.getheaders()), body)
        conn.close()
        return result

    try:
        status, headers, body = get(
            f"/api/review/pieces/{pid_a}/media/film/{vid_a}",
            {"Range": f"bytes={mid}-{mid + 63}"},
        )
        assert status == 206
        assert headers["Accept-Ranges"] == "bytes"
        assert headers["Content-Range"] == f"bytes {mid}-{mid + 63}/{total_size}"
        assert len(body) == 64

        assert get(f"/api/review/pieces/{pid_a}/media/film/{vid_b}")[0] == 404
        assert get(f"/api/review/pieces/{pid_a}/media/filmposter/{vid_b}")[0] == 404

        status_b, _, body_b = get(f"/api/review/pieces/{pid_b}/media/film/{vid_b}")
        assert status_b == 200
        assert len(body_b) == film_b.stat().st_size

        status_p, headers_p, body_p = get(f"/api/review/pieces/{pid_a}/media/filmposter/{vid_a}")
        assert status_p == 200
        assert "jpeg" in headers_p.get("Content-Type", "").lower()
        assert body_p[:2] == b"\xff\xd8"
        poster_path = app.media_review.media(pid_a, "filmposter", vid_a)
        assert poster_path is not None and poster_path.is_file()
        mtime = poster_path.stat().st_mtime_ns
        assert app.media_review.media(pid_a, "filmposter", vid_a) == poster_path
        assert poster_path.stat().st_mtime_ns == mtime

        outside = tmp_path / "outside.mp4"
        write_bytes_atomic(outside, b"secret")
        proj_dir = film_store._safe_project_dir(app.store.state_dir, pid_a)
        ledger = json.loads((proj_dir / "films.json").read_text(encoding="utf-8"))
        ledger["versions"][0]["storedPath"] = str(outside)
        write_json_atomic(proj_dir / "films.json", ledger)
        assert get(f"/api/review/pieces/{pid_a}/media/film/{vid_a}")[0] == 404

        write_text_atomic(proj_dir / "films.json", "{bad")
        with pytest.raises(ProjectStoreError) as exc_info:
            app.media_review.media(pid_a, "film", vid_a)
        assert exc_info.value.code == "review_unreadable"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_cut_failed_with_selected_music_reports_not_arranged(tmp_path, monkeypatch):
    from studio.roughcut.desk_steps import _cut_edit_from_record

    song_sel = {"playlist": [{"id": "s1", "track_id": "t1"}]}
    empty_sel = {"playlist": []}

    cut_step, _ = _cut_edit_from_record({"status": "failed", "selection": song_sel, "published": None}, None)
    assert cut_step == ("没排出来", False, False, None)

    cut_step_no_song, _ = _cut_edit_from_record({"status": "failed", "selection": empty_sel, "published": None}, None)
    assert cut_step_no_song == ("还没选歌", False, False, None)

    cut_step_prev_plan, _ = _cut_edit_from_record(
        {
            "status": "failed",
            "selection": song_sel,
            "published": {"revision": 2, "plan": {"songs": [{"title": "夏夜公路"}]}},
        },
        None,
    )
    assert cut_step_prev_plan == ("按拍子排好了", False, False, "夏夜公路")

    app, workspace, project = _make_app(tmp_path, monkeypatch)
    write_json_atomic(
        workspace / "ai-analysis/media-manifest.json",
        {"items": [{"type": "video"}]},
    )
    _write_shots(workspace, 2, run_status="complete", status="selected")
    current = app.media_review.shots(project["id"])
    app.media_review.decide(project["id"], {"expectedVersion": current["version"], "confirm": True})

    app.roughcut = _StubRoughcut({"status": "failed", "selection": song_sel, "plan": None, "plan_revision": None, "draft": {"status": "none"}})
    s = _steps_by_id(desk_steps(app, project))
    assert s["cut"]["note"] == "没排出来"
    assert s["cut"]["state"] == "now"

    app.roughcut = _StubRoughcut({"status": "failed", "selection": empty_sel, "plan": None, "plan_revision": None, "draft": {"status": "none"}})
    s = _steps_by_id(desk_steps(app, project))
    assert s["cut"]["note"] == "还没选歌"
    assert s["cut"]["state"] == "now"

    app.roughcut = _StubRoughcut({
        "status": "failed",
        "selection": song_sel,
        "plan": {"songs": [{"title": "夏夜公路"}]},
        "plan_revision": 2,
        "draft": {"status": "none"},
    })
    s = _steps_by_id(desk_steps(app, project))
    assert s["cut"]["note"] == "按拍子排好了"
    assert s["cut"]["state"] == "now"

    # Also verify the shots_invalid fallback path calls _cut_edit_from_record properly.
    from studio.roughcut.application import for_application

    class _ShotsBrokenRoughcut:
        def __init__(self, record: dict):
            self.record = record
            self.store = self

        def state(self, _pid: str):
            exc = RuntimeError("shots invalid")
            exc.code = "shots_invalid"
            raise exc

        def read_state(self, _pid: str):
            return self.record

    assert for_application is not None
    app.roughcut = _ShotsBrokenRoughcut({"status": "failed", "selection": song_sel, "published": None})
    s = _steps_by_id(desk_steps(app, project))
    assert s["cut"]["note"] == "没排出来"
    assert s["cut"]["state"] == "now"


def test_film_permission_errors_return_folder_denied(tmp_path, monkeypatch):
    from studio.routes import RequestContext
    from studio.roughcut import film_submit

    app, workspace, project = _make_app(tmp_path, monkeypatch)
    project_dir = film_store._safe_project_dir(tmp_path / "state", project["id"])
    ledger_path = project_dir / film_store.FILM_LEDGER_FILENAME
    write_json_atomic(
        ledger_path,
        {
            "schema": "studio.films.v1",
            "projectId": project["id"],
            "currentVersionId": None,
            "finalVersionId": None,
            "lastUpdatedAt": None,
            "versions": [],
        },
    )
    orig_read_text = Path.read_text

    def _deny_ledger(self_path: Path, *args, **kwargs):
        if self_path == ledger_path:
            raise PermissionError("ledger denied")
        return orig_read_text(self_path, *args, **kwargs)

    ctx = RequestContext(app=app, headers={}, method="POST", path="/api/desk/run/film.list", params={}, query="")
    with monkeypatch.context() as mp:
        mp.setattr(Path, "read_text", _deny_ledger)
        status, body = app.registry.dispatch(ctx, "film.list", {"projectId": project["id"]})
    assert status == 403
    assert body["error"]["code"] == "folder_denied"

    # Film file PermissionError on receive_film -> 403 folder_denied
    denied_src = workspace / "export.mp4"
    write_bytes_atomic(denied_src, b"fake")
    orig_resolve = Path.resolve

    def _deny_resolve(self_path: Path, *args, **kwargs):
        if self_path == denied_src:
            raise PermissionError("export file denied")
        return orig_resolve(self_path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "resolve", _deny_resolve)
        with pytest.raises(film_store.FilmStoreError) as exc_file:
            film_store.receive_film(
                tmp_path / "state",
                project_id=project["id"],
                revision=project["revision"],
                source_kind="native",
                export_id="exp-1",
                local_ref=denied_src,
                sha256="a" * 64,
            )
    assert (exc_file.value.status, exc_file.value.code) == (403, "folder_denied")

    # film_submit top-level PermissionError handler -> 403 folder_denied
    with monkeypatch.context() as mp:
        mp.setattr(film_submit, "show_film", lambda *_a, **_kw: (_ for _ in ()).throw(PermissionError("dir denied")))
        status_sub, body_sub = film_submit._handle(
            ctx,
            "film.submit",
            {"projectId": project["id"], "versionId": "v1", "deliver": False},
        )
    assert status_sub == 403
    assert body_sub["error"]["code"] == "folder_denied"

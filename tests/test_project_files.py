"""F08b backend tests for scripts/media_ops/project_files.py using a real Studio server."""
from __future__ import annotations

import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Thread

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from intake import archive_batch, asset_library_index, project_usage  # noqa: E402
from media_ops import project_files  # noqa: E402
from scripts.atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic  # noqa: E402
from scripts.media import file_sha256, stable_json_hash  # noqa: E402
from studio.desk import cli, policy  # noqa: E402
from studio.desk.registry import Registry  # noqa: E402
from studio.server import serve  # noqa: E402
from tests.test_desk_runtime import _raw_http  # noqa: E402


def _make_jpg(path: Path, color: tuple[int, int, int]) -> tuple[str, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (160, 100), color)
    import io
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    raw = buf.getvalue()
    write_bytes_atomic(path, raw, random_temp=True, cleanup="always")
    return hashlib.sha256(raw).hexdigest(), len(raw)


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _archive_specs_via_batch(app, media_root: Path, specs: list[dict]) -> dict[str, tuple[str, int]]:
    """Archive synthetic media through the real archive_batch pipeline, then apply flat metadata updates."""
    inbox_dir = media_root / "_inbox_seed"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    scan_id = "1" * 64
    revision = 1
    scan_items = []
    plan_names = []
    facts: dict[str, str] = {}
    story: dict[str, str] = {}
    fit: dict[str, str] = {}
    shas: dict[str, tuple[str, int]] = {}
    for idx, spec in enumerate(specs, start=1):
        aid = spec["asset_id"]
        file_name = spec["file_name"]
        src_file = inbox_dir / file_name
        sha, size = _make_jpg(src_file, spec["color"])
        shas[aid] = (sha, size)
        captured = spec.get("captured_at") or "2026-05-15T10:00:00"
        date_part = captured[:10]
        scan_items.append({
            "assetId": aid,
            "media_id": aid,
            "filename": file_name,
            "relative_path": file_name,
            "absolute_path": str(src_file),
            "media_type": "video" if spec.get("category") == "video" else "image",
            "sha256": sha,
            "size": size,
            "captured_local": captured,
            **({"duration_sec": spec["duration_ms"] / 1000.0} if spec.get("duration_ms") else {}),
        })
        plan_names.append({
            "assetId": aid,
            "original": file_name,
            "name": file_name,
            "directory": spec["directory"],
            "directoryOnly": False,
            "date": date_part,
            "place": spec.get("place", "山路"),
            "scene": spec.get("scene") or "未分场景",
            "sha256": sha,
            "tier": "可能有用",
            "tierReason": "测试素材",
            "tags": [t["value"] for t in (spec.get("tags") or [])],
            "note": "",
        })
        facts[aid] = spec.get("title", file_name)
        story[aid] = "测试"
        fit[aid] = "测试"

    plan_id = stable_json_hash([scan_id, revision, [s["asset_id"] for s in specs]])
    plan = {
        "planId": plan_id,
        "scanId": scan_id,
        "revision": revision,
        "members": [s["asset_id"] for s in specs],
        "place": specs[0].get("place", "山路"),
        "scene": specs[0].get("scene") or "未分场景",
        "note": "test",
        "names": plan_names,
        "facts": facts,
        "story": story,
        "fit": fit,
    }
    prev_scan = getattr(app, "scan_loader", None)
    prev_plan = getattr(app, "plan_loader", None)
    app.scan_loader = lambda sid: {"manifest_version": 1, "items": scan_items} if sid == scan_id else None
    app.plan_loader = lambda pid: plan if pid == plan_id else None
    try:
        archive_batch.archive_batch(
            plan_id=plan_id,
            batch_revision=revision,
            members=[s["asset_id"] for s in specs],
            app=app,
            local_root=media_root,
            rename=False,
            key=f"archive-{plan_id[:12]}",
        )
    finally:
        app.scan_loader = prev_scan
        app.plan_loader = prev_plan

    # Update post-archive flat fields (title, processing, originalAssetId, usage, tags) via real upsert_asset.
    idx_path = app.asset_index_path
    with asset_library_index._locked(idx_path):
        current = asset_library_index._upgrade(asset_library_index._read(idx_path))
        working = json.loads(json.dumps(current))
        for spec in specs:
            existing = asset_library_index.get_asset(working, spec["asset_id"])
            assert existing is not None
            latest = existing["versions"][-1]
            payload = {**existing}
            if "title" in spec:
                payload["title"] = spec["title"]
            if "category" in spec:
                payload["category"] = spec["category"]
            if "tags" in spec:
                payload["tags"] = spec["tags"]
            if "processing" in spec:
                payload["processing"] = spec["processing"]
            if "original_asset_id" in spec:
                payload["originalAssetId"] = spec["original_asset_id"]
            if "captured_at" in spec:
                payload["capturedAt"] = spec["captured_at"]
            if "duration_ms" in spec:
                payload["durationMs"] = spec["duration_ms"]
            if "scene" in spec:
                payload["scene"] = spec["scene"]
            usage = dict(latest.get("usage") or {"favorites": [], "added": [], "used": []})
            if "favorites" in spec:
                usage["favorites"] = spec["favorites"]
            if "added" in spec:
                usage["added"] = spec["added"]
            if "used" in spec:
                usage["used"] = spec["used"]
            payload["usage"] = usage
            working, _ = asset_library_index.upsert_asset(working, payload)
        asset_library_index._write(idx_path, working)
    return shas


@contextmanager
def _live_server(state_dir: Path, media_root: Path):
    server = serve(state_dir=state_dir, port=0)
    worker = Thread(target=server.serve_forever, args=(0.02,))
    worker.start()
    port = server.server_port
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )
    app.media_root = media_root
    try:
        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        headers = {"Cookie": cookie, "Origin": session.origin, "X-Content-OS-CSRF": csrf}
        yield server, app, port, headers
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def _post_op(port: int, headers: dict[str, str], op: str, body: dict) -> tuple[int, dict]:
    return _raw_http(port, "POST", f"/api/desk/run/{op}", body=body, headers=headers)


def _setup_group(tmp_path: Path, monkeypatch):
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    group_dir = media_root / "weekend_mountain"
    work_a = group_dir / "work_a"
    work_b = group_dir / "work_b"
    work_a.mkdir(parents=True, exist_ok=True)
    work_b.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    write_json_atomic(group_dir / "project-manifest.json", {"title": "周末去山里"})
    write_json_atomic(work_a / "project-manifest.json", {"title": "两天一夜"})
    write_json_atomic(work_b / "project-manifest.json", {"title": "湖边骑行"})

    return media_root, state_dir, group_dir, work_a, work_b


def _create_connected_project(app, title: str, workspace: Path) -> str:
    proj = app.store.create_project(title=title, local_workspace=str(workspace))
    return proj["id"]


def test_bindings_register_and_mark_requires_approval_for_agents():
    reg = Registry()
    for spec, handler in project_files.footage_bindings():
        status, res = reg.register("footage", spec, handler)
        assert status == 200, res

    show_spec = reg.specification("footage.files.show")
    mark_spec = reg.specification("footage.files.mark")
    scene_spec = reg.specification("footage.files.scene")
    reveal_spec = reg.specification("footage.files.reveal")
    assert show_spec["readOnly"] is True
    assert "428" in mark_spec["responses"]
    assert policy.needs_approval("footage.files.mark", {"action": "star"}, mark_spec) is True
    assert policy.needs_approval("footage.files.show", {}, show_spec) is False
    assert reveal_spec["authorization"] == "browser"
    assert scene_spec["authorization"] == "agent"


def test_group_listing_dedup_unregistered_states_and_filters(tmp_path: Path, monkeypatch):
    media_root, state_dir, _, work_a, work_b = _setup_group(tmp_path, monkeypatch)

    with _live_server(state_dir, media_root) as (_srv, app, port, headers):
        pid_a = _create_connected_project(app, "两天一夜", work_a)
        pid_b = _create_connected_project(app, "湖边骑行", work_b)

        # Archive 5 registered assets via the real archive_batch pipeline
        specs = [
            {"asset_id": "asset0000001", "file_name": "20260515_山路_山谷和河_01.jpg", "title": "山谷和河 01",
             "directory": "2026/20260515_山路", "place": "山路", "color": (80, 120, 140),
             "scene": "02 山路", "captured_at": "2026-05-15T16:12:00", "duration_ms": 22000, "category": "video",
             "tags": [{"category": "拍的什么", "value": "山", "source": "ai"}],
             "used": [{"projectId": pid_a, "projectTitle": "两天一夜", "startMs": 0, "endMs": 3000, "planRevision": 1, "at": "2026-05-15T20:00:00Z"}],
             "favorites": [{"at": "2026-05-15T21:00:00Z", "startMs": None, "endMs": None}]},
            {"asset_id": "asset0000002", "file_name": "20260515_山路_盘山公路_01_已修.jpg", "title": "盘山公路 01",
             "directory": "2026/20260515_山路", "place": "山路", "color": (90, 130, 110),
             "scene": "02 山路", "captured_at": "2026-05-15T16:31:00",
             "processing": [{"label": "在这里防抖"}], "original_asset_id": "asset0000000"},
            {"asset_id": "asset0000003", "file_name": "20260515_山路_公路转弯_01.jpg", "title": "公路转弯 01",
             "directory": "2026/20260515_山路", "place": "山路", "color": (100, 110, 90),
             "scene": "02 山路", "captured_at": "2026-05-15T16:48:00",
             "tags": [{"category": "状态", "value": "待防抖", "source": "ai"}]},
            {"asset_id": "asset0000004", "file_name": "20260515_山路_山顶草坡_01.jpg", "title": "山顶草坡 01",
             "directory": "2026/20260515_山路", "place": "山路", "color": (120, 100, 80),
             "scene": "02 山路", "captured_at": "2026-05-15T17:20:00",
             "tags": [{"category": "状态", "value": "待修", "source": "ai"}, {"category": "问题", "value": "太暗", "source": "ai"}],
             "processing": [{"label": "Wink 去噪"}]},
            {"asset_id": "asset0000005", "file_name": "20260514_湖边_农舍日落_01.jpg", "title": "农舍日落 01",
             "directory": "2026/20260514_湖边", "place": "湖边", "color": (180, 110, 60),
             "scene": "03 湖边", "captured_at": "2026-05-14T18:50:00",
             "tags": [{"category": "拍的什么", "value": "日落", "source": "ai"}]},
        ]
        shas = _archive_specs_via_batch(app, media_root, specs)
        sha1, sz1 = shas["asset0000001"]
        sha2, sz2 = shas["asset0000002"]
        sha3, sz3 = shas["asset0000003"]
        sha4, sz4 = shas["asset0000004"]
        sha5, sz5 = shas["asset0000005"]

        # Create work copies matching archived hashes (asset1 shared across work_a and work_b)
        _make_jpg(work_a / "road/20260515_山路_山谷和河_01.jpg", (80, 120, 140))
        _make_jpg(work_a / "road/20260515_山路_盘山公路_01_已修.jpg", (90, 130, 110))
        _make_jpg(work_a / "road/20260515_山路_公路转弯_01.jpg", (100, 110, 90))
        _make_jpg(work_a / "road/20260515_山路_山顶草坡_01.jpg", (120, 100, 80))
        _make_jpg(work_b / "lake/20260514_湖边_农舍日落_01.jpg", (180, 110, 60))
        _make_jpg(work_b / "road/20260515_山路_山谷和河_01.jpg", (80, 120, 140))

        # 2 unregistered old media files (1 with preview cache)
        unreg_photo = work_a / "old_scene/IMG_1234.jpg"
        _make_jpg(unreg_photo, (60, 70, 80))
        unreg_360 = work_b / "raw360/VID_9001.insv"
        write_bytes_atomic(unreg_360, b"fake360", random_temp=True, cleanup="always")

        manifest_item = {"relative_path": "old_scene/IMG_1234.jpg", "media_type": "image", "created_at": "2026-05-12T08:30:00"}
        write_json_atomic(work_a / "ai-analysis/media-manifest.json", {"items": [manifest_item]})
        preview_dir = state_dir / "media-previews"
        preview_dir.mkdir(parents=True, exist_ok=True)
        item_digest = _digest(manifest_item)[:24]
        _make_jpg(preview_dir / f"{pid_a}-{item_digest}.jpg", (100, 100, 100))

        # material-usage.json for both works
        write_json_atomic(work_a / project_usage.MATERIAL_USAGE_RELPATH, {
            "schema_version": 1,
            "revision": 1,
            "updated_at": "2026-05-15T19:00:00Z",
            "items": [
                {"relPath": "road/20260515_山路_山谷和河_01.jpg", "assetId": "asset0000001", "sha256": sha1, "size": sz1, "ranges": [], "receiptIds": ["r1"]},
                {"relPath": "road/20260515_山路_盘山公路_01_已修.jpg", "assetId": "asset0000002", "sha256": sha2, "size": sz2, "ranges": [], "receiptIds": ["r1"]},
                {"relPath": "road/20260515_山路_公路转弯_01.jpg", "assetId": "asset0000003", "sha256": sha3, "size": sz3, "ranges": [], "receiptIds": ["r1"]},
                {"relPath": "road/20260515_山路_山顶草坡_01.jpg", "assetId": "asset0000004", "sha256": sha4, "size": sz4, "ranges": [], "receiptIds": ["r1"]},
            ],
        })
        write_json_atomic(work_b / project_usage.MATERIAL_USAGE_RELPATH, {
            "schema_version": 1,
            "revision": 1,
            "updated_at": "2026-05-15T19:00:00Z",
            "items": [
                {"relPath": "road/20260515_山路_山谷和河_01.jpg", "assetId": "asset0000001", "sha256": sha1, "size": sz1, "ranges": [], "receiptIds": ["r2"]},
                {"relPath": "lake/20260514_湖边_农舍日落_01.jpg", "assetId": "asset0000005", "sha256": sha5, "size": sz5, "ranges": [], "receiptIds": ["r2"]},
            ],
        })

        status, resp = _post_op(port, headers, "footage.files.show", {"projectId": pid_a})
        assert status == 200, resp
        data = resp["data"]
        assert data["groupTitle"] == "周末去山里"
        assert data["workCount"] == 2
        assert data["total"] == 7
        assert data["shown"] == 7
        assert sum(s["count"] for s in data["scenes"]) == data["total"]
        assert data["unreadable"] == []
        assert data["states"] == {"shaky": 1, "toFix": 1, "fixed": 1, "raw360": 1, "unnamed": 2}
        # unusedCount must match rows with empty useIn (only asset1 is in usage.used for pid_a)
        assert data["unusedCount"] == 6
        assert data["unusedCount"] == sum(1 for r in data["rows"] if not r["useIn"])
        assert data["span"] == {"from": "2026-05-12T08:30:00", "to": "2026-05-15T17:20:00"}

        by_title = {r["title"]: r for r in data["rows"]}
        # Shared asset appears ONCE; useIn only lists works actually in usage.used (pid_a, NOT pid_b)
        shared = [r for r in data["rows"] if r["assetId"] == "asset0000001"]
        assert len(shared) == 1
        assert [u["title"] for u in shared[0]["useIn"]] == ["两天一夜"]
        assert all(u["stage"] == "还没开始" for u in shared[0]["useIn"])
        assert shared[0]["starred"] is True

        assert by_title["盘山公路 01"]["state"] == "fixed"
        assert by_title["盘山公路 01"]["stateNote"] == "在这里防抖"
        assert by_title["公路转弯 01"]["state"] == "shaky"
        assert by_title["公路转弯 01"]["fixNote"] == "抖"
        assert by_title["山顶草坡 01"]["state"] == "toFix"
        assert by_title["山顶草坡 01"]["fixNote"] == "太暗"
        assert by_title["山顶草坡 01"]["stateNote"] == "Wink 去噪"

        # Unregistered old photo uses existing review preview URL
        unreg_row = next(r for r in data["rows"] if r["fileName"] == "IMG_1234.jpg")
        assert unreg_row["registered"] is False
        assert unreg_row["assetId"] is None
        assert unreg_row["frame"] == f"/api/review/pieces/{pid_a}/media/photo/{item_digest}"

        # Unregistered 360 file without preview has frame=None (never broken URL)
        unreg_360_row = next(r for r in data["rows"] if r["fileName"] == "VID_9001.insv")
        assert unreg_360_row["registered"] is False
        assert unreg_360_row["frame"] is None

        # Filter by query
        s_q, r_q = _post_op(port, headers, "footage.files.show", {"projectId": pid_a, "query": "日落"})
        assert s_q == 200
        assert r_q["data"]["shown"] == 1
        assert r_q["data"]["rows"][0]["title"] == "农舍日落 01"
        assert r_q["data"]["span"] == {"from": "2026-05-14T18:50:00", "to": "2026-05-14T18:50:00"}

        # Filter by work
        s_w, r_w = _post_op(port, headers, "footage.files.show", {"projectId": pid_a, "work": pid_b})
        assert s_w == 200
        assert r_w["data"]["shown"] == 3  # shared + asset5 + VID_9001.insv

        # Filter by state
        s_st, r_st = _post_op(port, headers, "footage.files.show", {"projectId": pid_a, "state": "shaky"})
        assert s_st == 200
        assert r_st["data"]["shown"] == 1
        assert r_st["data"]["rows"][0]["title"] == "公路转弯 01"

        # Star and unstar via API and verify index on disk
        row_id_3 = by_title["公路转弯 01"]["rowId"]
        s_m, r_m = _post_op(port, headers, "footage.files.mark", {"projectId": pid_a, "rowIds": [row_id_3], "action": "star"})
        assert s_m == 200, r_m
        reloaded_idx = asset_library_index.load_index(app.asset_index_path)
        favs = asset_library_index.get_asset(reloaded_idx, "asset0000003")["versions"][-1]["usage"]["favorites"]
        assert len(favs) == 1 and favs[0]["startMs"] is None and favs[0]["endMs"] is None

        # Reject starring unregistered row
        s_un, r_un = _post_op(port, headers, "footage.files.mark", {"projectId": pid_a, "rowIds": [unreg_row["rowId"]], "action": "star"})
        assert s_un == 422 and r_un["error"]["code"] == "not_registered"

        # Reject stale revision when explicitly supplied as files revision
        s_stale, r_stale = _post_op(port, headers, "footage.files.mark", {
            "projectId": pid_a, "rowIds": [row_id_3], "action": "unstar", "expectedRevision": "fl-0000000000000000",
        })
        assert s_stale == 409 and r_stale["error"]["code"] == "stale_revision"

        # Move scene without moving files on disk
        src_path = work_a / "road/20260515_山路_公路转弯_01.jpg"
        src_sha_before = file_sha256(src_path)
        s_mv, r_mv = _post_op(port, headers, "footage.files.scene", {
            "projectId": pid_a, "rowIds": [row_id_3, unreg_row["rowId"]], "scene": "03 湖边",
        })
        assert s_mv == 200, r_mv
        assert src_path.is_file() and file_sha256(src_path) == src_sha_before
        assert unreg_photo.is_file()
        saved_scenes = json.loads((work_a / project_files.FILE_SCENES_RELPATH).read_text(encoding="utf-8"))
        assert saved_scenes["schema"] == 1
        assert saved_scenes["items"]["road/20260515_山路_公路转弯_01.jpg"] == "03 湖边"
        assert saved_scenes["items"]["old_scene/IMG_1234.jpg"] == "03 湖边"

        # Reveal runner hook: single, multi, and >20 limit
        revealed_batches: list[list[Path]] = []
        app.files_reveal_runner = lambda paths: revealed_batches.append(list(paths))
        s_rv, r_rv = _post_op(port, headers, "footage.files.reveal", {"projectId": pid_a, "rowId": row_id_3})
        assert s_rv == 200 and r_rv["data"]["revealed"] is True and r_rv["data"]["count"] == 1
        assert revealed_batches == [[src_path.resolve()]]

        s_rv2, r_rv2 = _post_op(port, headers, "footage.files.reveal", {
            "projectId": pid_a, "rowIds": [row_id_3, unreg_row["rowId"]],
        })
        assert s_rv2 == 200 and r_rv2["data"]["count"] == 2
        assert revealed_batches[-1] == [src_path.resolve(), unreg_photo.resolve()]

        s_rv_many, r_rv_many = _post_op(port, headers, "footage.files.reveal", {
            "projectId": pid_a, "rowIds": [f"a-item{i:06d}" for i in range(21)],
        })
        assert s_rv_many == 422 and r_rv_many["error"]["code"] == "too_many_files"
        assert "20" in r_rv_many["error"]["message"]


def test_corrupt_sibling_manifest_is_reported_and_other_work_still_lists(tmp_path: Path, monkeypatch):
    media_root, state_dir, _, work_a, work_b = _setup_group(tmp_path, monkeypatch)
    with _live_server(state_dir, media_root) as (_srv, app, port, headers):
        pid_a = _create_connected_project(app, "两天一夜", work_a)
        _create_connected_project(app, "湖边骑行", work_b)

        _make_jpg(work_a / "scene1/a.jpg", (50, 90, 120))
        write_text_atomic(work_b / project_usage.MATERIAL_USAGE_RELPATH, "{broken json")

        status, resp = _post_op(port, headers, "footage.files.show", {"projectId": pid_a})
        assert status == 200, resp
        data = resp["data"]
        assert data["total"] == 1
        assert data["rows"][0]["fileName"] == "a.jpg"
        assert data["unreadable"] == [{"title": "湖边骑行", "code": "usage_unreadable"}]


def test_corrupt_asset_index_returns_503_and_missing_project_returns_404(tmp_path: Path, monkeypatch):
    media_root, state_dir, _, work_a, _ = _setup_group(tmp_path, monkeypatch)
    with _live_server(state_dir, media_root) as (_srv, app, port, headers):
        pid_a = _create_connected_project(app, "两天一夜", work_a)
        s_404, r_404 = _post_op(port, headers, "footage.files.show", {"projectId": "missing-id"})
        assert s_404 == 404 and r_404["error"]["code"] == "project_not_found"

        write_text_atomic(app.asset_index_path, "{corrupt index")
        s_503, r_503 = _post_op(port, headers, "footage.files.show", {"projectId": pid_a})
        assert s_503 == 503 and r_503["error"]["code"] == "files_unreadable"


def test_pagination_returns_60_per_page(tmp_path: Path, monkeypatch):
    media_root, state_dir, _, work_a, _ = _setup_group(tmp_path, monkeypatch)
    with _live_server(state_dir, media_root) as (_srv, app, port, headers):
        pid_a = _create_connected_project(app, "两天一夜", work_a)
        for i in range(65):
            _make_jpg(work_a / f"01_出发/photo_{i:03d}.jpg", (i * 3 % 255, 100, 150))

        s1, r1 = _post_op(port, headers, "footage.files.show", {"projectId": pid_a})
        assert s1 == 200
        assert r1["data"]["total"] == 65
        assert r1["data"]["shown"] == 65
        assert len(r1["data"]["rows"]) == 60
        assert r1["data"]["cursor"] == "60"

        s2, r2 = _post_op(port, headers, "footage.files.show", {"projectId": pid_a, "cursor": "60"})
        assert s2 == 200
        assert len(r2["data"]["rows"]) == 5
        assert r2["data"]["cursor"] is None


def test_corrupt_file_scenes_blocks_write_without_overwriting(tmp_path: Path, monkeypatch):
    media_root, state_dir, _, work_a, _ = _setup_group(tmp_path, monkeypatch)
    with _live_server(state_dir, media_root) as (_srv, app, port, headers):
        pid_a = _create_connected_project(app, "两天一夜", work_a)
        _make_jpg(work_a / "s1/a.jpg", (50, 50, 50))
        bad_path = work_a / project_files.FILE_SCENES_RELPATH
        write_text_atomic(bad_path, "not json")

        s, r = _post_op(port, headers, "footage.files.show", {"projectId": pid_a})
        assert s == 200
        row_id = r["data"]["rows"][0]["rowId"]
        assert any(u["code"] == "scenes_unreadable" for u in r["data"]["unreadable"])

        s_mv, r_mv = _post_op(port, headers, "footage.files.scene", {
            "projectId": pid_a, "rowIds": [row_id], "scene": "新场景",
        })
        assert s_mv == 503 and r_mv["error"]["code"] == "scenes_unreadable"
        assert bad_path.read_text(encoding="utf-8") == "not json"


def test_concurrent_scene_moves_do_not_lose_updates(tmp_path: Path, monkeypatch):
    media_root, state_dir, _, work_a, _ = _setup_group(tmp_path, monkeypatch)
    with _live_server(state_dir, media_root) as (_srv, app, _port, _headers):
        pid_a = _create_connected_project(app, "两天一夜", work_a)
        for i in range(12):
            _make_jpg(work_a / f"s0/p_{i:02d}.jpg", (i * 15 % 255, 80, 120))
        shown = project_files.show_project_files(app, project_id=pid_a)
        row_ids = [r["rowId"] for r in shown["rows"]]
        assert len(row_ids) == 12

        def move_one(idx: int) -> None:
            project_files.move_project_files_scene(
                app, project_id=pid_a, row_ids=[row_ids[idx]], scene=f"场景{idx:02d}",
            )

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(move_one, range(12)))

        saved = json.loads((work_a / project_files.FILE_SCENES_RELPATH).read_text(encoding="utf-8"))
        assert len(saved["items"]) == 12
        for idx in range(12):
            assert saved["items"][f"s0/p_{idx:02d}.jpg"] == f"场景{idx:02d}"


def test_summary_binding_validation_scenes_needs_mosaic_and_isolation(tmp_path: Path, monkeypatch):
    reg = Registry()
    for spec, handler in project_files.footage_bindings():
        status, res = reg.register("footage", spec, handler)
        assert status == 200, res
    summary_spec = reg.specification("footage.files.summary")
    assert summary_spec["readOnly"] is True
    assert policy.needs_approval("footage.files.summary", {"projectIds": ["p1"]}, summary_spec) is False

    media_root, state_dir, _, work_a, work_b = _setup_group(tmp_path, monkeypatch)
    with _live_server(state_dir, media_root) as (_srv, app, port, headers):
        pid_a = _create_connected_project(app, "两天一夜", work_a)
        pid_b = _create_connected_project(app, "湖边骑行", work_b)
        bad_dir = media_root / "standalone_bad"
        bad_dir.mkdir(parents=True)
        pid_bad = _create_connected_project(app, "坏项目", bad_dir)
        write_text_atomic(bad_dir / project_usage.MATERIAL_USAGE_RELPATH, "{broken")

        # Validate bounds (0 and 13 rejected by JSON Schema)
        s0, _ = _post_op(port, headers, "footage.files.summary", {"projectIds": []})
        s13, _ = _post_op(port, headers, "footage.files.summary", {"projectIds": [f"p{i}" for i in range(13)]})
        assert s0 == 400 and s13 == 400

        specs = [
            {"asset_id": "sum000000001", "file_name": "20260515_山路_a1.jpg", "title": "山路 01",
             "directory": "2026/山路", "color": (80, 100, 120), "scene": "02 山路", "category": "video",
             "tags": [{"category": "状态", "value": "待防抖", "source": "ai"}]},
            {"asset_id": "sum000000002", "file_name": "20260515_山路_a2.jpg", "title": "山路 02",
             "directory": "2026/山路", "color": (85, 105, 125), "scene": "02 山路", "category": "photo"},
            {"asset_id": "sum000000003", "file_name": "20260515_山路_a3.jpg", "title": "山路 03",
             "directory": "2026/山路", "color": (90, 110, 130), "scene": "02 山路", "category": "photo"},
            {"asset_id": "sum000000004", "file_name": "20260515_湖边_b1.jpg", "title": "湖边 01",
             "directory": "2026/湖边", "color": (40, 120, 160), "scene": "03 湖边", "category": "photo",
             "tags": [{"category": "状态", "value": "待修", "source": "ai"}]},
            {"asset_id": "sum000000005", "file_name": "20260515_湖边_b2.jpg", "title": "湖边 02",
             "directory": "2026/湖边", "color": (45, 125, 165), "scene": "03 湖边", "category": "photo"},
            {"asset_id": "sum000000006", "file_name": "20260515_营地_c1.jpg", "title": "营地 01",
             "directory": "2026/营地", "color": (120, 80, 60), "scene": "04 营地", "category": "photo"},
            {"asset_id": "sum000000007", "file_name": "20260515_未分_d1.jpg", "title": "未分 01",
             "directory": "2026/未分", "color": (100, 100, 100), "scene": "未分场景", "category": "photo"},
        ]
        shas = _archive_specs_via_batch(app, media_root, specs)
        for spec in specs[:4]:
            _make_jpg(work_a / spec["file_name"], spec["color"])
        for spec in specs[4:]:
            _make_jpg(work_b / spec["file_name"], spec["color"])
        # One unregistered raw file -> unnamed=1
        _make_jpg(work_a / "IMG_9001.jpg", (70, 70, 70))

        def usage_entry(spec):
            sha, sz = shas[spec["asset_id"]]
            return {
                "assetId": spec["asset_id"],
                "relPath": spec["file_name"],
                "sha256": sha,
                "size": sz,
                "ranges": [],
                "receiptIds": [],
            }

        write_json_atomic(work_a / project_usage.MATERIAL_USAGE_RELPATH, {
            "schema_version": 1, "revision": 1, "updated_at": None,
            "items": [usage_entry(s) for s in specs[:4]],
        })
        write_json_atomic(work_b / project_usage.MATERIAL_USAGE_RELPATH, {
            "schema_version": 1, "revision": 1, "updated_at": None,
            "items": [usage_entry(s) for s in specs[4:]],
        })

        status, resp = _post_op(port, headers, "footage.files.summary", {
            "projectIds": [pid_a, pid_bad, "missing-proj"],
        })
        assert status == 200, resp
        items = resp["data"]["items"]
        assert [i["projectId"] for i in items] == [pid_a, pid_bad, "missing-proj"]
        good = items[0]
        assert good["error"] is None
        assert good["total"] == 8
        assert good["videos"] == 1
        assert good["photos"] == 7
        assert good["scenes"] == [{"name": "山路", "count": 3}, {"name": "湖边", "count": 2}]
        # shaky(1) + toFix(1) + unnamed(IMG_9001 = 1) = 3
        assert good["needs"] == 3
        assert len(good["mosaic"]) == 4
        # First 3 frames come from distinct scenes (山路, 湖边, 营地)
        assert "sum000000001" in good["mosaic"][0]
        assert "sum000000004" in good["mosaic"][1]
        assert "sum000000006" in good["mosaic"][2]

        assert items[1]["error"] == "usage_unreadable"
        assert items[1]["total"] is None
        assert items[2]["error"] == "project_not_found"


def test_summary_300_assets_12_projects_reads_index_once_and_fast(tmp_path: Path, monkeypatch):
    import time
    from intake import asset_library_index

    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    with _live_server(state_dir, media_root) as (_srv, app, _port, _headers):
        pids = []
        assets = []
        for p_idx in range(12):
            proj_dir = media_root / f"proj_{p_idx:02d}"
            proj_dir.mkdir(parents=True)
            pid = _create_connected_project(app, f"项目 {p_idx:02d}", proj_dir)
            pids.append(pid)
            usage_items = []
            for a_idx in range(25):
                scene = f"0{(a_idx % 3) + 1} 场景{(a_idx % 3) + 1}"
                rel = f"{scene}/clip_{a_idx:02d}.jpg"
                aid = asset_library_index.stable_asset_id(f"proj_{p_idx:02d}", rel)
                sha = hashlib.sha256(aid.encode("utf-8")).hexdigest()
                full = proj_dir / rel
                full.parent.mkdir(parents=True, exist_ok=True)
                full.write_bytes(b"img")
                raw_asset = {
                    "asset_id": aid,
                    "assetId": aid,
                    "title": f"片段 {p_idx}-{a_idx}",
                    "category": "video" if a_idx % 2 == 0 else "photo",
                    "card_path": f"assets/{aid}.asset.md",
                    "source": f"proj_{p_idx:02d}",
                    "source_project": f"proj_{p_idx:02d}",
                    "source_relative_path": rel,
                    "source_sha256": sha,
                    "source_size": 3,
                    "public_status": "internal",
                    "tags": [],
                    "uses": [],
                    "cuts": [],
                    "icloud_copy": None,
                    "notes": "",
                    "sha256": sha,
                    "size": 3,
                    "scene": scene,
                }
                assets.append(asset_library_index._canonical_asset(raw_asset))
                usage_items.append({
                    "assetId": aid,
                    "relPath": rel,
                    "sha256": sha,
                    "size": 3,
                    "ranges": [],
                    "receiptIds": [],
                })
            write_json_atomic(proj_dir / project_usage.MATERIAL_USAGE_RELPATH, {
                "schema_version": 1, "revision": 1, "updated_at": None, "items": usage_items,
            })

        idx_data = asset_library_index._build_index({}, 1, sorted(assets, key=lambda a: a["asset_id"]))
        asset_library_index._write(app.asset_index_path, idx_data)

        read_count = 0
        orig_read = asset_library_index._read

        def counting_read(path):
            nonlocal read_count
            read_count += 1
            return orig_read(path)

        monkeypatch.setattr(asset_library_index, "_read", counting_read)

        t0 = time.monotonic()
        result = project_files.summarize_project_files(app, project_ids=pids)
        elapsed = time.monotonic() - t0

        assert read_count == 1, f"expected single index read, got {read_count}"
        assert elapsed < 2.0, f"summary too slow: {elapsed:.3f}s"
        assert len(result["items"]) == 12
        assert sum(item["total"] for item in result["items"]) == 300
        assert all(item["error"] is None for item in result["items"])


def test_reveal_outside_media_root_returns_outside_allowed(tmp_path: Path, monkeypatch):
    media_root, state_dir, _, work_a, _ = _setup_group(tmp_path, monkeypatch)
    outside = tmp_path / "outside-secret.jpg"
    _make_jpg(outside, (20, 40, 60))

    with _live_server(state_dir, media_root) as (_srv, app, port, headers):
        pid_a = _create_connected_project(app, "越界打开", work_a)
        app.files_reveal_runner = lambda paths: None
        fake_rows = (
            [],
            [],
            {"row-out": {"diskPath": outside, "workIds": {pid_a}}},
            [],
            1,
        )
        monkeypatch.setattr(project_files, "_build_group_rows", lambda *a, **kw: fake_rows)
        status, body = _post_op(
            port, headers, "footage.files.reveal", {"projectId": pid_a, "rowId": "row-out"}
        )
        assert status == 403, body
        assert body["error"]["code"] == "outside_allowed"
        assert body["error"]["message"] == "不能打开素材目录外面的文件"


def test_handle_files_and_summary_permission_error_return_folder_denied(tmp_path: Path, monkeypatch):
    media_root, state_dir, _, work_a, _ = _setup_group(tmp_path, monkeypatch)

    with _live_server(state_dir, media_root) as (_srv, app, port, headers):
        pid_a = _create_connected_project(app, "权限拒读", work_a)

        monkeypatch.setattr(
            project_files,
            "show_project_files",
            lambda *a, **kw: (_ for _ in ()).throw(PermissionError("denied folder")),
        )
        status, body = _post_op(port, headers, "footage.files.show", {"projectId": pid_a})
        assert status == 403, body
        assert body["error"]["code"] == "folder_denied"
        assert body["error"]["message"] == "这个文件夹不让读"

        monkeypatch.setattr(
            project_files,
            "_build_group_rows",
            lambda *a, **kw: (_ for _ in ()).throw(PermissionError("denied summary")),
        )
        summary = project_files.summarize_project_files(app, project_ids=[pid_a])
        assert summary["items"][0]["error"] == "folder_denied"

"""End-to-end tests for F08a: archive metadata facts, tag protection, backfill, rename-undo message, publicStatus, and media URLs."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from atomic_write import write_bytes_atomic, write_json_atomic  # noqa: E402
from intake import archive_batch as ab  # noqa: E402
from intake import archive_eviction  # noqa: E402
from intake import asset_library_index  # noqa: E402
from intake import footage_tiers  # noqa: E402
from intake import inbox_desk  # noqa: E402
from intake import split_long_video  # noqa: E402
from intake.text_search import find_assets, find_segments  # noqa: E402
from media import file_sha256  # noqa: E402
from studio.desk import cli  # noqa: E402
from studio.server import serve  # noqa: E402


def _make_video(path: Path, *, width: int, height: int, duration_sec: float, rotate: int = 0) -> None:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    path.parent.mkdir(parents=True, exist_ok=True)
    target = path.with_suffix(".raw.mp4") if rotate else path
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c=steelblue:s={width}x{height}:r=24:d={duration_sec}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(target),
        ],
        check=True,
        timeout=60,
    )
    if rotate:
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-v", "error", "-y",
                "-display_rotation", str(rotate), "-i", str(target),
                "-c", "copy", str(path),
            ],
            check=True,
            timeout=60,
        )
        target.unlink(missing_ok=True)


def _make_photo(path: Path, *, width: int, height: int, exif_orientation: int | None = None) -> None:
    PIL_Image = pytest.importorskip("PIL.Image")
    path.parent.mkdir(parents=True, exist_ok=True)
    img = PIL_Image.new("RGB", (width, height), (40, 120, 190))
    kwargs = {}
    if exif_orientation is not None:
        exif = img.getexif()
        exif[274] = exif_orientation
        kwargs["exif"] = exif.tobytes()
    img.save(path, format="JPEG", quality=85, **kwargs)


def _seed_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    index_path = state_dir / "asset-library" / asset_library_index.INDEX_NAME
    state_dir.mkdir(parents=True, exist_ok=True)
    media_root.mkdir(parents=True, exist_ok=True)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("STUDIO_STATE_DIR", str(state_dir))
    return SimpleNamespace(
        store=SimpleNamespace(state_dir=state_dir),
        media_root=media_root,
        asset_index_path=index_path,
        load_asset_index=lambda: asset_library_index.load_index(index_path),
    )


def _install_plan_loader(app: SimpleNamespace, plan: dict, scan: dict) -> None:
    plans = {plan["planId"]: plan}
    scans = {scan["scan_id"]: scan}
    app.plan_loader = lambda pid: plans.get(pid)
    app.scan_loader = lambda sid: scans.get(sid)


def _make_scan_and_plan(
    *,
    plan_id: str,
    revision: int,
    entries: list[dict],
    scene: str = "山路",
    place: str = "山路",
) -> tuple[dict, dict]:
    scan_items = []
    plan_names = []
    for e in entries:
        src: Path = e["path"]
        sha = file_sha256(src)
        size = src.stat().st_size
        scan_row = {
            "assetId": e["assetId"],
            "filename": src.name,
            "absolute_path": str(src),
            "media_type": e["media_type"],
            "sha256": sha,
            "size": size,
            "captured_local": e.get("captured_local", ""),
        }
        if "duration_sec" in e:
            scan_row["duration_sec"] = e["duration_sec"]
        if "width" in e:
            scan_row["width"] = e["width"]
        if "height" in e:
            scan_row["height"] = e["height"]
        scan_items.append(scan_row)
        plan_entry = {
            "assetId": e["assetId"],
            "original": src.name,
            "name": e["planned"],
            "directory": e.get("directory", "2026/20260515_山路"),
            "date": e.get("date", "20260515"),
            "place": e.get("place", place),
            "scene": e.get("scene", scene),
            "sha256": sha,
            "tier": e.get("tier", "可能有用"),
            "tags": e.get("tags", []),
            "tagSource": e.get("tagSource", "model"),
            "facts": e.get("facts", ""),
        }
        plan_names.append(plan_entry)
    plan = {
        "planId": plan_id,
        "scanId": "2" * 64,
        "revision": revision,
        "place": place,
        "scene": scene,
        "members": [e["assetId"] for e in entries],
        "names": plan_names,
        "facts": {e["assetId"]: e.get("facts", "") for e in entries},
        "story": {},
        "fit": {},
    }
    scan = {"scan_id": "2" * 64, "items": scan_items}
    return plan, scan


def test_archive_writes_facts_orientation_captured_at_and_keeps_folder_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _seed_app(tmp_path, monkeypatch)
    src_dir = tmp_path / "card"
    vid_path = src_dir / "IMG_V8.mp4"
    pic_path = src_dir / "IMG_P1.jpg"
    _make_video(vid_path, width=180, height=320, duration_sec=8.0)
    _make_photo(pic_path, width=640, height=480)

    rot_vid = src_dir / "IMG_ROT.mp4"
    rot_pic = src_dir / "IMG_EXIF.jpg"
    _make_video(rot_vid, width=320, height=180, duration_sec=2.0, rotate=-90)
    _make_photo(rot_pic, width=640, height=480, exif_orientation=6)

    plan_id = "a" * 64
    plan, scan = _make_scan_and_plan(
        plan_id=plan_id,
        revision=1,
        entries=[
            {
                "assetId": "vid800000001",
                "path": vid_path,
                "media_type": "video",
                "planned": "20260515_山路_竖拍_01.mp4",
                "date": "20260515",
                "captured_local": "2026-05-15T18:50:00",
                "duration_sec": 8.0,
                "tags": ["开场"],
                "tagSource": "model",
            },
            {
                "assetId": "pic640000001",
                "path": pic_path,
                "media_type": "image",
                "planned": "20260515_山路_横拍_02.jpg",
                "date": "20260515",
                "captured_local": "2026-05-15T09:12:00",
                "tags": ["山路"],
                "tagSource": "manual",
            },
            {
                "assetId": "vidrot000001",
                "path": rot_vid,
                "media_type": "video",
                "planned": "20260515_山路_旋转_03.mp4",
                "date": "20260515",
                "captured_local": "2026-05-15",
                "duration_sec": 2.0,
                "tags": ["日落"],
                "tagSource": "metadata",
            },
            {
                "assetId": "picexif00001",
                "path": rot_pic,
                "media_type": "image",
                "planned": "20260515_山路_exif_04.jpg",
                "date": "20260515",
                "captured_local": "",
                "tags": ["背影"],
                "tagSource": "other",
            },
        ],
    )
    _install_plan_loader(app, plan, scan)

    res = ab.archive_batch(
        plan_id=plan_id,
        batch_revision=1,
        members=["vid800000001", "pic640000001", "vidrot000001", "picexif00001"],
        app=app,
        key="facts-batch-1",
        scene="山路",
        place="山路",
    )
    assert res["publishedDir"] == "素材归档/2026/20260515_山路"

    index = asset_library_index.load_index(app.asset_index_path)
    vid = asset_library_index.get_asset(index, "vid800000001")
    pic = asset_library_index.get_asset(index, "pic640000001")
    rv = asset_library_index.get_asset(index, "vidrot000001")
    rp = asset_library_index.get_asset(index, "picexif00001")

    assert vid is not None and abs(vid["durationMs"] - 8000) <= 40
    assert vid["orientation"] == "竖屏"
    assert vid["width"] < vid["height"]
    assert vid["capturedAt"] == "2026-05-15T18:50:00"
    assert vid["scene"] == "山路"
    assert vid["public_status"] == "还没定"
    assert vid["versions"][-1]["tags"][0]["source"] == "ai"

    assert pic is not None and pic["orientation"] == "横屏"
    assert pic["width"] > pic["height"]
    assert pic.get("durationMs") is None
    assert pic["capturedAt"] == "2026-05-15T09:12:00"
    assert pic["public_status"] == "还没定"
    assert pic["versions"][-1]["tags"][0]["source"] == "human"

    assert rv is not None and rv["orientation"] == "竖屏" and rv["width"] < rv["height"]
    assert rv["capturedAt"] == "2026-05-15"
    assert rv["versions"][-1]["tags"][0]["source"] == "program"

    assert rp is not None and rp["orientation"] == "竖屏" and rp["width"] < rp["height"]
    assert rp["versions"][-1]["tags"][0]["source"] == "program"

    # Never leak "internal" in API responses.
    listed = find_assets(index)
    assert "internal" not in json.dumps(listed, ensure_ascii=False)
    for hit in listed["hits"]:
        assert hit["publicStatus"] in ("可以", "先别公开", "还没定")


def test_rearchive_preserves_human_tags_tag_edits_and_public_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _seed_app(tmp_path, monkeypatch)
    pic_path = tmp_path / "card" / "IMG_RE.jpg"
    _make_photo(pic_path, width=640, height=480)
    plan_id1 = "b" * 64
    plan, scan = _make_scan_and_plan(
        plan_id=plan_id1,
        revision=1,
        entries=[
            {
                "assetId": "rearch000001",
                "path": pic_path,
                "media_type": "image",
                "planned": "20260515_山路_重归_01.jpg",
                "tags": ["山路", "夕阳"],
                "tagSource": "model",
            }
        ],
    )
    _install_plan_loader(app, plan, scan)
    ab.archive_batch(plan_id=plan_id1, batch_revision=1, members=["rearch000001"], app=app, key="re-1")

    # Simulate human editing tags, removing "夕阳", and deciding public_status = "可以".
    index = asset_library_index.load_index(app.asset_index_path)
    existing = asset_library_index.get_asset(index, "rearch000001")
    assert existing is not None
    existing["public_status"] = "可以"
    existing["tagEdits"] = [
        {"category": "free", "value": "夕阳", "action": "remove", "at": "2026-05-16T10:00:00Z"},
        {"category": "拍的什么", "value": "老友", "action": "add", "at": "2026-05-16T10:01:00Z"},
    ]
    existing["tags"] = [
        {"category": "free", "value": "山路", "source": "ai"},
        {"category": "拍的什么", "value": "老友", "source": "human"},
    ]
    updated, changed = asset_library_index.upsert_asset(index, existing)
    assert changed
    asset_library_index.save_index(app.asset_index_path, updated)

    # Re-archive same batch with a new batch key/revision; AI tries to re-add "夕阳" and overwrite "老友".
    plan_id2 = "c" * 64
    plan2, scan2 = _make_scan_and_plan(
        plan_id=plan_id2,
        revision=2,
        entries=[
            {
                "assetId": "rearch000001",
                "path": pic_path,
                "media_type": "image",
                "planned": "20260515_山路_重归_01.jpg",
                "tags": ["山路", "夕阳", "老友", "晚霞"],
                "tagSource": "model",
            }
        ],
    )
    _install_plan_loader(app, plan2, scan2)
    ab.archive_batch(plan_id=plan_id2, batch_revision=2, members=["rearch000001"], app=app, key="re-2")

    after = asset_library_index.get_asset(asset_library_index.load_index(app.asset_index_path), "rearch000001")
    assert after is not None
    assert after["public_status"] == "可以"
    tag_map = {t["value"]: t for t in after["versions"][-1]["tags"]}
    assert "夕阳" not in tag_map
    assert tag_map["老友"]["source"] == "human"
    assert tag_map["老友"]["category"] == "拍的什么"
    assert tag_map["晚霞"]["source"] == "ai"


def test_undo_after_rename_says_rename_back_first_and_touches_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _seed_app(tmp_path, monkeypatch)
    pic_path = tmp_path / "card" / "IMG_RN.jpg"
    _make_photo(pic_path, width=640, height=480)
    plan_id = "d" * 64
    plan, scan = _make_scan_and_plan(
        plan_id=plan_id,
        revision=1,
        entries=[
            {
                "assetId": "rename000001",
                "path": pic_path,
                "media_type": "image",
                "planned": "20260515_山路_原归_01.jpg",
                "tags": ["山路"],
                "tagSource": "model",
            }
        ],
    )
    _install_plan_loader(app, plan, scan)
    res = ab.archive_batch(plan_id=plan_id, batch_revision=1, members=["rename000001"], app=app, key="rn-1")

    # Simulate archive_rename moving the file & updating index source_relative_path.
    old_rel = f"{res['publishedDir']}/20260515_山路_原归_01.jpg"
    new_rel = f"{res['publishedDir']}/20260515_山路_新名_01.jpg"
    old_file = app.media_root / old_rel
    new_file = app.media_root / new_rel
    old_file.rename(new_file)
    idx = asset_library_index.load_index(app.asset_index_path)
    row = asset_library_index.get_asset(idx, "rename000001")
    assert row is not None
    row["source_relative_path"] = new_rel
    row["title"] = new_file.name
    idx, _ = asset_library_index.upsert_asset(idx, row)
    asset_library_index.save_index(app.asset_index_path, idx)
    renames_dir = Path(app.store.state_dir) / "archive-renames"
    renames_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        renames_dir / "rn-001.json",
        {"renameId": "rn-001", "state": "done", "items": [{"assetId": "rename000001", "from": old_rel, "to": new_rel}]},
        random_temp=True,
        cleanup="error",
    )
    saved_index = app.asset_index_path.read_bytes()

    with pytest.raises(ab.ArchiveBatchError) as exc:
        ab.undo_archive_batch(res["receiptId"], app=app, key="undo-rn-1")
    assert exc.value.status == 409
    assert exc.value.code == "index_modified"
    assert exc.value.message == "先把名字改回去，再撤回"
    assert new_file.is_file()
    assert app.asset_index_path.read_bytes() == saved_index


def test_footage_boot_backfills_old_index_non_blocking_and_rate_limited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _seed_app(tmp_path, monkeypatch)
    rel_vid = "素材归档/2026/20260515_旧/old.mp4"
    rel_pic = "素材归档/2026/20260515_旧/old.jpg"
    rel_bad = "素材归档/2026/20260515_旧/bad.mp4"
    _make_video(app.media_root / rel_vid, width=180, height=320, duration_sec=3.0)
    _make_photo(app.media_root / rel_pic, width=640, height=480)
    write_bytes_atomic(app.media_root / rel_bad, b"not-a-real-video", random_temp=True, cleanup="error")

    idx = asset_library_index.empty_index()
    for aid, rel, cat in (
        ("oldvid000001", rel_vid, "video"),
        ("oldpic000001", rel_pic, "photo"),
        ("oldbad000001", rel_bad, "video"),
    ):
        fp = app.media_root / rel
        idx, _ = asset_library_index.upsert_asset(idx, {
            "asset_id": aid,
            "title": fp.name,
            "category": cat,
            "public_status": "internal",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "legacy",
            "source_relative_path": rel,
            "source_sha256": file_sha256(fp),
            "source_size": fp.stat().st_size,
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
        })
    asset_library_index.save_index(app.asset_index_path, idx)

    t0 = time.monotonic()
    ab.footage_boot(app)
    ab.footage_boot(app)  # Second call must be a no-op via flock.
    assert time.monotonic() - t0 < 1.0

    # Reading the library while backfill runs stays fast and error-free.
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        rt0 = time.monotonic()
        res = find_assets(asset_library_index.load_index(app.asset_index_path))
        assert time.monotonic() - rt0 < 2.0
        assert "internal" not in json.dumps(res, ensure_ascii=False)
        cur = asset_library_index.load_index(app.asset_index_path)
        ov = asset_library_index.get_asset(cur, "oldvid000001")
        op = asset_library_index.get_asset(cur, "oldpic000001")
        progress_path = Path(app.store.state_dir) / "archive-batches" / "backfill-progress.json"
        if ov and ov.get("orientation") == "竖屏" and op and op.get("orientation") == "横屏" and progress_path.is_file():
            prog = json.loads(progress_path.read_text(encoding="utf-8"))
            if len(prog.get("done", {})) >= 3:
                break
        time.sleep(0.1)

    cur = asset_library_index.load_index(app.asset_index_path)
    ov = asset_library_index.get_asset(cur, "oldvid000001")
    op = asset_library_index.get_asset(cur, "oldpic000001")
    ob = asset_library_index.get_asset(cur, "oldbad000001")
    assert ov is not None and ov["orientation"] == "竖屏" and abs(ov["durationMs"] - 3000) <= 40
    assert op is not None and op["orientation"] == "横屏" and op.get("durationMs") is None
    # Unreadable video must NOT fabricate durationMs = 0 (BE-11).
    assert ob is not None and ob.get("durationMs") is None


def test_frame_and_clip_urls_serve_200_from_live_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _seed_app(tmp_path, monkeypatch)
    rel_vid = "素材归档/2026/20260515_测/demo.mp4"
    rel_pic = "素材归档/2026/20260515_测/demo.jpg"
    _make_video(app.media_root / rel_vid, width=180, height=320, duration_sec=2.0)
    _make_photo(app.media_root / rel_pic, width=640, height=480)

    idx = asset_library_index.empty_index()
    for aid, rel, cat, orient, dur in (
        ("livevid00001", rel_vid, "video", "竖屏", 2000),
        ("livepic00001", rel_pic, "photo", "横屏", None),
    ):
        fp = app.media_root / rel
        entry = {
            "asset_id": aid,
            "title": fp.name,
            "category": cat,
            "public_status": "还没定",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "batch:test",
            "source_relative_path": rel,
            "source_sha256": file_sha256(fp),
            "source_size": fp.stat().st_size,
            "notes": "",
            "tags": [{"category": "free", "value": "开场", "source": "ai"}],
            "uses": [],
            "cuts": [],
            "orientation": orient,
            "capturedAt": "2026-05-15T18:50:00",
        }
        if dur is not None:
            entry["durationMs"] = dur
        idx, _ = asset_library_index.upsert_asset(idx, entry)
    asset_library_index.save_index(app.asset_index_path, idx)

    server = serve(state_dir=app.store.state_dir, host="127.0.0.1", port=0, asset_index_path=app.asset_index_path)
    worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    worker.start()
    try:
        port = server.server_port
        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        headers = {"Cookie": cookie, "Origin": session.origin, "X-Content-OS-CSRF": csrf}

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/desk/run/assets.list",
            data=json.dumps({}).encode("utf-8"),
            headers={**headers, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            assert resp.status == 200
            payload = json.loads(resp.read().decode("utf-8"))
        assert "internal" not in json.dumps(payload, ensure_ascii=False)
        hits = {h["assetId"]: h for h in payload["data"]["hits"]}
        vid_card = hits["livevid00001"]
        pic_card = hits["livepic00001"]
        assert vid_card["kind"] == "video" and vid_card["clipUrl"]
        assert pic_card["kind"] == "photo" and pic_card["clipUrl"] is None
        assert vid_card["archiveDir"] == "2026/20260515_测"

        # Fetch frame (video & photo) -> 200 JPEG
        for card in (vid_card, pic_card):
            f_req = urllib.request.Request(f"http://127.0.0.1:{port}{card['frame']}", headers={"Cookie": cookie})
            with urllib.request.urlopen(f_req, timeout=20) as f_resp:
                body = f_resp.read()
                assert f_resp.status == 200
                assert f_resp.headers.get_content_type() == "image/jpeg"
                assert body.startswith(b"\xff\xd8")

        # Fetch clip -> 200 video bytes
        c_req = urllib.request.Request(f"http://127.0.0.1:{port}{vid_card['clipUrl']}", headers={"Cookie": cookie})
        with urllib.request.urlopen(c_req, timeout=20) as c_resp:
            body = c_resp.read()
            assert c_resp.status == 200
            assert "video" in c_resp.headers.get_content_type()
            assert len(body) > 100
    finally:
        server.shutdown()
        worker.join(timeout=2)
        server.server_close()


def test_date_formats_supported_by_readers() -> None:
    # Owned readers: text_search, split_long_video must accept both YYYYMMDD and YYYY-MM-DDTHH:MM:SS.
    assert split_long_video._parse_iso_datetime("20260515") is not None
    assert split_long_video._parse_iso_datetime("2026-05-15T18:50:00") is not None

    idx = {
        "revision": 1,
        "schema_version": "asset_library_index_v2",
        "assets": [
            {"assetId": "00000000000a", "title": "旧格式", "versions": [{"version": 1, "capturedAt": "20260515", "facts": "日落"}]},
            {"assetId": "00000000000b", "title": "新格式", "versions": [{"version": 1, "capturedAt": "2026-05-16T18:50:00", "facts": "日落"}]},
        ],
    }
    res_new = find_assets(idx, filters={"capturedAt": "2026-05-16"})
    assert [h["assetId"] for h in res_new["hits"]] == ["00000000000b"]
    res_old = find_assets(idx, filters={"capturedAt": "2026-05-15"})
    assert [h["assetId"] for h in res_old["hits"]] == ["00000000000a"]
    res_all = find_assets(idx)
    assert [h["assetId"] for h in res_all["hits"]] == ["00000000000b", "00000000000a"]

    # All readers now accept both old YYYYMMDD and new YYYY-MM-DDTHH:MM:SS formats.
    assert footage_tiers._captured_day({"capturedAt": "2026-05-15T18:50:00"}) == "2026-05-15"
    assert inbox_desk._item_date({"capturedAt": "2026-05-15T18:50:00"}) == "20260515"
    assert inbox_desk._item_date({"capturedAt": "20260515"}) == "20260515"
    assert archive_eviction._earliest_sort_key({"asset_id": "a", "capturedAt": "2026-05-15T18:50:00"})[0] == 0
    assert archive_eviction._earliest_sort_key({"asset_id": "a", "capturedAt": "2026-05-15"})[0] == 0
    assert archive_eviction._earliest_sort_key({"asset_id": "a", "capturedAt": "20260515"})[0] == 0
    assert archive_eviction._earliest_sort_key({"asset_id": "a", "capturedAt": "2026-05-15T18:50:00Z"})[0] == 0
    # _parse_iso itself stays strict (tz-aware only).
    assert archive_eviction._parse_iso("2026-05-15T18:50:00") is None
    assert archive_eviction._parse_iso("20260515") is None
    # Verify publicStatus warning text uses "还没定" instead of "待确认".
    seg_res = find_segments(
        {"revision": 1, "schema_version": "asset_library_index_v2", "assets": [
            {"assetId": "00000000000c", "title": "待定", "public_status": "internal",
             "versions": [{"version": 1, "facts": "湖面倒影", "projectId": "p"}]}
        ]},
        "湖面",
        projectId="p",
    )
    assert "internal" not in json.dumps(seg_res, ensure_ascii=False)
    assert "能否公开还要确认" in seg_res["segments"][0]["reason"]


def _seed_old_assets(app: SimpleNamespace, items: list[tuple[str, str, str]]) -> None:
    idx = asset_library_index.empty_index()
    for aid, rel, cat in items:
        fp = app.media_root / rel
        idx, _ = asset_library_index.upsert_asset(idx, {
            "asset_id": aid,
            "title": fp.name,
            "category": cat,
            "public_status": "internal",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "legacy",
            "source_relative_path": rel,
            "source_sha256": file_sha256(fp),
            "source_size": fp.stat().st_size,
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
        })
    asset_library_index.save_index(app.asset_index_path, idx)


def _run_backfill_sync(app: SimpleNamespace) -> None:
    lock_path = ab._backfill_lock_path(app)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    import fcntl
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    ab._run_backfill_worker(app, fd)


def test_backfill_skips_dataless_placeholder_without_opening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _seed_app(tmp_path, monkeypatch)
    rel_vid = "素材归档/2026/20260515_云/cloud.mp4"
    rel_pic = "素材归档/2026/20260515_云/cloud.jpg"
    vid_fp = app.media_root / rel_vid
    pic_fp = app.media_root / rel_pic
    _make_video(vid_fp, width=180, height=320, duration_sec=2.0)
    _make_photo(pic_fp, width=640, height=480)
    _seed_old_assets(app, [("cldvid000001", rel_vid, "video"), ("cldpic000001", rel_pic, "photo")])

    monkeypatch.setattr(ab, "_BACKFILL_INTERVAL_SECONDS", 0.0)
    real_stat = os.stat
    real_run = subprocess.run
    from PIL import Image as PIL_Image
    real_open = PIL_Image.open
    sf_dataless = getattr(__import__("stat"), "SF_DATALESS", 0x40000000)
    flagged = {str(vid_fp.resolve()), str(pic_fp.resolve()), str(vid_fp), str(pic_fp)}
    touched: list[str] = []

    def fake_stat(p, *args, **kwargs):
        st = real_stat(p, *args, **kwargs)
        try:
            key = os.fspath(p)
        except TypeError:
            return st
        if key in flagged:
            return SimpleNamespace(st_mode=st.st_mode, st_flags=getattr(st, "st_flags", 0) | sf_dataless)
        return st

    def spy_run(cmd, *args, **kwargs):
        if cmd and cmd[0] == "ffprobe":
            touched.append(str(cmd[-1]))
        return real_run(cmd, *args, **kwargs)

    def spy_open(p, *args, **kwargs):
        touched.append(str(p))
        return real_open(p, *args, **kwargs)

    monkeypatch.setattr(os, "stat", fake_stat)
    monkeypatch.setattr(subprocess, "run", spy_run)
    monkeypatch.setattr(PIL_Image, "open", spy_open)

    _run_backfill_sync(app)
    assert touched == []
    progress_path = Path(app.store.state_dir) / "archive-batches" / "backfill-progress.json"
    assert not progress_path.exists()

    # Remove SF_DATALESS and re-run: both assets must now be backfilled.
    flagged.clear()
    _run_backfill_sync(app)
    cur = asset_library_index.load_index(app.asset_index_path)
    assert asset_library_index.get_asset(cur, "cldvid000001")["orientation"] == "竖屏"
    assert asset_library_index.get_asset(cur, "cldpic000001")["orientation"] == "横屏"
    prog = json.loads(progress_path.read_text(encoding="utf-8"))
    assert len(prog["done"]) == 2


def test_backfill_missing_ffprobe_retries_videos_while_photos_complete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _seed_app(tmp_path, monkeypatch)
    rel_vid1 = "素材归档/2026/20260515_缺/v1.mp4"
    rel_vid2 = "素材归档/2026/20260515_缺/v2.mp4"
    rel_pic = "素材归档/2026/20260515_缺/p1.jpg"
    _make_video(app.media_root / rel_vid1, width=180, height=320, duration_sec=2.0)
    _make_video(app.media_root / rel_vid2, width=320, height=180, duration_sec=2.0)
    _make_photo(app.media_root / rel_pic, width=640, height=480)
    _seed_old_assets(app, [
        ("noprobev0001", rel_vid1, "video"),
        ("noprobev0002", rel_vid2, "video"),
        ("noprobep0001", rel_pic, "photo"),
    ])

    monkeypatch.setattr(ab, "_BACKFILL_INTERVAL_SECONDS", 0.0)
    orig_path = os.environ.get("PATH", "")
    monkeypatch.setenv("PATH", "")
    _run_backfill_sync(app)

    cur = asset_library_index.load_index(app.asset_index_path)
    assert asset_library_index.get_asset(cur, "noprobep0001")["orientation"] == "横屏"
    assert asset_library_index.get_asset(cur, "noprobev0001").get("orientation") is None
    assert asset_library_index.get_asset(cur, "noprobev0002").get("orientation") is None
    progress_path = Path(app.store.state_dir) / "archive-batches" / "backfill-progress.json"
    prog = json.loads(progress_path.read_text(encoding="utf-8"))
    assert len(prog["done"]) == 1
    assert all(k.startswith("noprobep0001:") for k in prog["done"])

    # Restore PATH and re-run: both videos now complete.
    monkeypatch.setenv("PATH", orig_path)
    _run_backfill_sync(app)
    cur = asset_library_index.load_index(app.asset_index_path)
    assert asset_library_index.get_asset(cur, "noprobev0001")["orientation"] == "竖屏"
    assert asset_library_index.get_asset(cur, "noprobev0002")["orientation"] == "横屏"
    prog = json.loads(progress_path.read_text(encoding="utf-8"))
    assert len(prog["done"]) == 3


def test_backfill_corrupt_file_marked_done_and_not_reread(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _seed_app(tmp_path, monkeypatch)
    rel_bad = "素材归档/2026/20260515_坏/corrupt.mp4"
    write_bytes_atomic(app.media_root / rel_bad, b"definitely-not-a-valid-mp4", random_temp=True, cleanup="error")
    _seed_old_assets(app, [("corrupt00001", rel_bad, "video")])

    monkeypatch.setattr(ab, "_BACKFILL_INTERVAL_SECONDS", 0.0)
    calls: list[str] = []
    real_probe = ab._probe_media_facts

    def spy_probe(path: Path, media_type: str | None = None):
        calls.append(str(path))
        return real_probe(path, media_type)

    monkeypatch.setattr(ab, "_probe_media_facts", spy_probe)
    _run_backfill_sync(app)
    assert len(calls) == 1
    progress_path = Path(app.store.state_dir) / "archive-batches" / "backfill-progress.json"
    prog = json.loads(progress_path.read_text(encoding="utf-8"))
    assert len(prog["done"]) == 1
    assert next(iter(prog["done"].values()))["status"] == "unreadable"

    # Second run must skip it completely.
    _run_backfill_sync(app)
    assert len(calls) == 1


def test_backfill_batches_writes_and_recovers_after_mid_batch_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _seed_app(tmp_path, monkeypatch)
    items: list[tuple[str, str, str]] = []
    for i in range(120):
        rel = f"素材归档/2026/20260515_批/p{i:03d}.jpg"
        fp = app.media_root / rel
        write_bytes_atomic(fp, f"fake-img-{i}".encode("utf-8"), random_temp=True, cleanup="error")
        items.append((f"batchimg{i:04d}", rel, "photo"))
    _seed_old_assets(app, items)

    monkeypatch.setattr(ab, "_BACKFILL_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(
        ab,
        "_probe_media_facts",
        lambda _p, _k=None: {
            "status": "ok",
            "reason": "",
            "width": 640,
            "height": 480,
            "orientation": "横屏",
            "durationMs": None,
            "capturedAt": "",
        },
    )

    real_write = asset_library_index._write
    write_attempts = {"count": 0}
    fail_once = {"armed": True}

    def flaky_write(path: Path, data: dict) -> None:
        write_attempts["count"] += 1
        if fail_once["armed"] and write_attempts["count"] == 2:
            fail_once["armed"] = False
            raise OSError("simulated disk error on batch 2")
        return real_write(path, data)

    monkeypatch.setattr(asset_library_index, "_write", flaky_write)

    # First run: batch 1 (50) succeeds, batch 2 raises -> done stays at 50.
    _run_backfill_sync(app)
    progress_path = Path(app.store.state_dir) / "archive-batches" / "backfill-progress.json"
    prog = json.loads(progress_path.read_text(encoding="utf-8"))
    assert len(prog["done"]) == 50

    # Second run: resumes remaining 70 (writes #3 for 50, #4 for 20 -> total <= 4 writes).
    _run_backfill_sync(app)
    prog = json.loads(progress_path.read_text(encoding="utf-8"))
    assert len(prog["done"]) == 120
    assert write_attempts["count"] <= 4
    cur = asset_library_index.load_index(app.asset_index_path)
    assert all(asset_library_index.get_asset(cur, f"batchimg{i:04d}")["orientation"] == "横屏" for i in range(120))


def test_archive_eviction_earliest_sort_key_respects_local_timezone(monkeypatch: pytest.MonkeyPatch) -> None:
    if not hasattr(time, "tzset"):
        pytest.skip("time.tzset not available")
    monkeypatch.setenv("TZ", "Asia/Shanghai")
    time.tzset()
    try:
        a = {"asset_id": "000000000001", "source_relative_path": "a.jpg", "capturedAt": "20260516"}
        b = {"asset_id": "000000000002", "source_relative_path": "z.jpg", "capturedAt": "2026-05-15T18:50:00"}
        c = {"asset_id": "000000000003", "source_relative_path": "m.jpg", "capturedAt": "2026-05-15T12:00:00Z"}
        ordered = sorted([a, b, c], key=archive_eviction._earliest_sort_key)
        assert [x["asset_id"] for x in ordered] == ["000000000002", "000000000003", "000000000001"]
    finally:
        monkeypatch.undo()
        time.tzset()


def test_inbox_desk_item_date_accepts_compact_yyyymmdd() -> None:
    assert inbox_desk._item_date({"capturedAt": "20260515"}) == "20260515"
    assert inbox_desk._item_date({"capturedAt": "2026-05-15T18:50:00"}) == "20260515"
    assert inbox_desk._item_date({"capturedAt": "2026-05-15"}) == "20260515"

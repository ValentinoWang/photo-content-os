#!/usr/bin/env python3
"""Tests for scripts.intake.phone_archive and phone_sync auto-archive integration (U2)."""
from __future__ import annotations

import hashlib
import json
import sys
from collections import namedtuple
from datetime import timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = REPO_ROOT / "scripts"
for p in (str(REPO_ROOT), str(SCRIPTS_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from intake import (  # noqa: E402
    archive_batch,
    asset_library_index,
    info_archive,
    phone_archive,
    phone_desk,
    phone_pack,
    phone_sync,
    phone_transfer,
    photos_album_pull,
    photos_folder,
    photos_triage,
)
from studio.project_store import ProjectStore  # noqa: E402
from studio.server import StudioApplication  # noqa: E402
from tests.test_phone_sync import (  # noqa: E402
    GIB,
    _SyncHarness,
    _assert_no_sensitive_leaks,
    _fixed_now,
    _make_hex32,
    _make_jpeg_bytes,
    _make_local_id,
)


_DiskUsage = namedtuple("_DiskUsage", ["total", "used", "free"])
_UTC8 = timezone(timedelta(hours=8))

_ALLOWED_PUBLIC_ARCHIVE_KEYS = frozenset({
    "infoStoredCount",
    "infoUpdatedCount",
    "infoUnchangedCount",
    "archivedCount",
    "alreadyArchivedCount",
    "infoIncompleteCount",
    "pendingOriginals",
    "skippedAsk",
    "infoIncomplete",
})
_FORBIDDEN_PUBLIC_ARCHIVE_KEYS = frozenset({
    "sha256",
    "verifiedInfoSha256s",
    "filename",
    "archivedName",
    "archivedNames",
    "original",
    "tier",
    "publishedDir",
    "directory",
    "batches",
    "receiptId",
    "pendingBatchIds",
    "resumed",
    "skippedExisting",
})


def _collect_keys(obj: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(str(k))
            keys.update(_collect_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            keys.update(_collect_keys(item))
    return keys


def _assert_public_sync_outcome_clean(batch_out: dict[str, Any]) -> None:
    """Req 2: _batch_outcome exposes only allowlisted summary fields, no internal IDs/names/paths."""
    if "archive" in batch_out:
        arch = batch_out["archive"]
        assert isinstance(arch, dict)
        assert set(arch.keys()) <= _ALLOWED_PUBLIC_ARCHIVE_KEYS, set(arch.keys())
        nested_keys = _collect_keys(arch)
        assert not (nested_keys & _FORBIDDEN_PUBLIC_ARCHIVE_KEYS), nested_keys & _FORBIDDEN_PUBLIC_ARCHIVE_KEYS
    if "deletable" in batch_out:
        assert isinstance(batch_out["deletable"], list)
        for row in batch_out["deletable"]:
            assert set(row.keys()) == {"itemId", "infoStored"}, row
            assert not (_collect_keys(row) & _FORBIDDEN_PUBLIC_ARCHIVE_KEYS)
    _assert_no_sensitive_leaks(batch_out, local_ids=[])


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _setup_four_tier_folder_batch(
    tmp_path: Path,
    *,
    triage_batch_id: str = "triage-auto-arch-1",
    items_spec: list[dict[str, Any]],
) -> dict[str, Any]:
    h = _SyncHarness(tmp_path)
    src_folder = tmp_path / "私密源文件夹"
    src_folder.mkdir()

    src_files: dict[str, Path] = {}
    orig_bytes: dict[str, bytes] = {}
    for idx, spec in enumerate(items_spec):
        fname = spec["filename"]
        color = spec.get("color", (30 + idx * 31, 80 + idx * 23, 150 + idx * 13))
        raw = _make_jpeg_bytes(color)
        fpath = src_folder / fname
        fpath.write_bytes(raw)
        src_files[fname] = fpath
        orig_bytes[fname] = raw

    scan = photos_folder.scan_photo_folder(
        src_folder,
        title="自动入库合成批次",
        media_root=h.media_root,
        free_bytes_fn=lambda _: 50 * GIB,
        now_fn=_fixed_now,
        batch_id=triage_batch_id,
    )
    assert scan["ok"] is True, scan

    bpath = h.media_root / ".desk-state" / "photos-triage" / triage_batch_id / "batch.json"
    bdoc = json.loads(bpath.read_text(encoding="utf-8"))
    bdoc["judgePromptVersion"] = "r5"
    bdoc["model_name"] = "gemini-helium-high"

    spec_by_sha = {_sha256_file(src_files[s["filename"]]): s for s in items_spec}
    for idx, item in enumerate(bdoc["items"]):
        sha = item["localIdentifier"].removeprefix("folder:sha256:")
        spec = spec_by_sha[sha]
        item["suggestedTier"] = spec["suggestedTier"]
        item["rule"] = spec.get("rule", "完1")
        item["dest"] = spec.get("aiDest", "photo")
        item["place"] = spec.get("aiPlace", "大鹏")
        item["picture"] = spec.get("aiPicture", f"画面{idx + 1}")
        item["creationDate"] = spec.get("creationDate", f"2026-12-28T09:0{idx}:00+08:00")
        item["modelAllowed"] = True
        if "info" in spec:
            item["info"] = spec["info"]
        if "infoTruncated" in spec:
            item["infoTruncated"] = spec["infoTruncated"]
    bpath.write_text(json.dumps(bdoc, ensure_ascii=False, indent=2), encoding="utf-8")

    pack_res = phone_pack.build_pack(triage_batch_id, media_root=h.media_root, now_fn=_fixed_now)
    assert pack_res["ok"] is True, pack_res
    send_res = phone_transfer.send_pack(pack_res, port=h.make_port(), media_root=h.media_root, now_fn=_fixed_now)
    assert send_res["ok"] is True, send_res

    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iid_by_fname: dict[str, str] = {}
    sha_by_fname: dict[str, str] = {}
    for fname, fpath in src_files.items():
        sha = _sha256_file(fpath)
        sha_by_fname[fname] = sha
        lid = f"folder:sha256:{sha}"
        iid_by_fname[fname] = mapping["itemByLocalId"][lid]

    return {
        "harness": h,
        "src_folder": src_folder,
        "src_files": src_files,
        "orig_bytes": orig_bytes,
        "triage_batch_id": triage_batch_id,
        "batch_id": send_res["batchId"],
        "iid_by_fname": iid_by_fname,
        "sha_by_fname": sha_by_fname,
        "mapping": mapping,
    }


def _archived_files(root: Path) -> list[Path]:
    arch_dir = root / archive_batch.ARCHIVE_ROOT_DIRNAME
    if not arch_dir.exists():
        return []
    return sorted(
        p
        for p in arch_dir.rglob("*")
        if p.is_file()
        and not any(part.startswith(".") for part in p.relative_to(arch_dir).parts)
        and p.name not in (
            archive_batch.ARCHIVE_MANIFEST_FILENAME,
            archive_batch.BATCH_NOTE_FILENAME,
            archive_batch.BATCH_NOTE_MARKDOWN,
        )
    )


def test_folder_auto_archive_full_matrix_human_naming_cold_ask_info_and_deletable(tmp_path: Path) -> None:
    """Folder decision archives non-cut/non-ask with human names, stores info, leaves originals untouched."""
    setup = _setup_four_tier_folder_batch(
        tmp_path,
        items_spec=[
            {
                "filename": "p1_best.jpg",
                "suggestedTier": "完美",
                "rule": "完1",
                "aiDest": "photo",
                "aiPlace": "旧地点",
                "aiPicture": "旧画面",
                "info": {"place": "旧地点", "event": "旧事件"},
            },
            {
                "filename": "p2_cold_info.jpg",
                "suggestedTier": "冷处理",
                "rule": "冷1",
                "aiDest": "info_keep",
                "aiPlace": "",
                "aiPicture": "告示牌",
                "info": {
                    "place": "海滨广场",
                    "place_why": "玻璃幕墙外立面竖向大字招牌写明海滨广场",
                    "event": "办事",
                    "text": ["WiFi密码：topsecret88", "窗口时间：9:00-17:00", "海滨广场"],
                    "address": "海滨路 66 号",
                },
            },
            {
                "filename": "p3_cold_ask.jpg",
                "suggestedTier": "冷处理",
                "rule": "冷2",
                "aiDest": "ask",
                "aiPlace": "海滨广场",
                "aiPicture": "待定合影",
            },
            {
                "filename": "p4_cut_info.jpg",
                "suggestedTier": "删除",
                "rule": "删1",
                "aiDest": "info_del",
                "aiPlace": "车站",
                "aiPicture": "班次表",
                "info": {
                    "place": "车站",
                    "event": "乘车",
                    "text": ["末班车：22:30"],
                    "numbers": ["0755-88990011"],
                },
            },
            {
                "filename": "p5_cut_temp.jpg",
                "suggestedTier": "删除",
                "rule": "删2",
                "aiDest": "temp_del",
                "aiPlace": "车站",
                "aiPicture": "随手拍",
            },
        ],
    )
    h: _SyncHarness = setup["harness"]
    iid = setup["iid_by_fname"]
    sha = setup["sha_by_fname"]
    dec_id = _make_hex32("dec-full-matrix")

    h.enqueue_confirmed_decision(
        batch_id=setup["batch_id"],
        decision_id=dec_id,
        revision=2,
        items=[
            {
                "itemId": iid["p1_best.jpg"],
                "tier": "good",
                "reason": "构图好",
                "naming": {
                    "place": "大鹏海边",
                    "event": "看日出",
                    "picture": "踩浪笑",
                    "date": "2026-12-28",
                    "seq": 3,
                },
                "reviewed": "viewed",
                "toEdit": False,
            },
            {
                "itemId": iid["p2_cold_info.jpg"],
                "tier": "cold",
                "reason": None,
                "reviewed": "viewed",
                "toEdit": False,
            },
            {
                "itemId": iid["p3_cold_ask.jpg"],
                "tier": "cold",
                "reason": None,
                "reviewed": "viewed",
                "toEdit": False,
            },
            {
                "itemId": iid["p4_cut_info.jpg"],
                "tier": "cut",
                "reason": None,
                "reviewed": "viewed",
                "toEdit": False,
            },
            {
                "itemId": iid["p5_cut_temp.jpg"],
                "tier": "cut",
                "reason": None,
                "reviewed": "viewed",
                "toEdit": False,
            },
        ],
    )

    res = h.sync_once()
    assert res["ok"] is True, res
    b = res["batches"][0]
    assert b["status"] == "done"
    assert b["stages"]["decisionsRecorded"] is True
    assert b["stages"]["infoStored"] is True
    assert b["stages"]["archived"] is True
    assert b["stages"]["doneReported"] is True

    # 0. External sync outcome exposes strictly allowlisted summary fields only (Req 2).
    _assert_public_sync_outcome_clean(b)
    assert b["archive"]["archivedCount"] == 2
    assert b["archive"]["infoStoredCount"] == 2

    # 1. Original files completely untouched.
    for fname, fpath in setup["src_files"].items():
        assert fpath.is_file()
        assert fpath.read_bytes() == setup["orig_bytes"][fname]

    # 2. Archived files: ONLY p1_best and p2_cold_info (p3 ask, p4 cut, p5 cut excluded).
    archived = _archived_files(h.media_root)
    archived_names = [p.name for p in archived]
    assert len(archived) == 2, archived_names
    assert "20261228_大鹏海边_看日出_踩浪笑_03.jpg" in archived_names
    assert any("海滨广场" in name and "告示牌" in name for name in archived_names), archived_names
    archived_shas = {_sha256_file(p) for p in archived}
    assert archived_shas == {sha["p1_best.jpg"], sha["p2_cold_info.jpg"]}

    # 3. Full archive record stays in local receipt; cold item carries tier="冷处理" and is NOT uploaded.
    receipt_path = h.media_root / ".desk-state" / "phone-sync" / "decisions" / f"{setup['batch_id']}-{dec_id}.json"
    local_receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    arch_info = local_receipt["archive"]
    all_arch_items = [it for batch_row in arch_info["batches"] for it in batch_row["items"]]
    by_item_id = {it["itemId"]: it for it in all_arch_items}
    assert by_item_id[iid["p2_cold_info.jpg"]]["tier"] == "冷处理"
    assert "uploaded" not in by_item_id[iid["p2_cold_info.jpg"]]
    assert "已上传" not in json.dumps(arch_info, ensure_ascii=False)

    idx = asset_library_index.load_index(h.studio_state_dir / "asset-library" / "index.json")
    idx_by_sha = {a["sha256"]: a for a in idx["assets"]}
    assert idx_by_sha[sha["p2_cold_info.jpg"]]["versions"][-1]["tier"] == "冷处理"
    assert idx_by_sha[sha["p2_cold_info.jpg"]]["place"] == "海滨广场"
    assert "缺地点" not in idx_by_sha[sha["p2_cold_info.jpg"]]["tags"]
    assert idx_by_sha[sha["p1_best.jpg"]]["versions"][-1]["tier"] == "完美"

    # 4. Ask item recorded in skippedAsk and NOT archived, NOT deletable.
    assert [row["itemId"] for row in b["archive"]["skippedAsk"]] == [iid["p3_cold_ask.jpg"]]

    # 5. Info archive contains p2_cold_info (sensitive redacted!) and p4_cut_info.
    stored_all = info_archive.search_info("", media_root=h.media_root)
    assert stored_all["ok"] is True
    stored_by_sha = {e["sha256"]: e for e in stored_all["entries"]}
    assert set(stored_by_sha.keys()) == {sha["p2_cold_info.jpg"], sha["p4_cut_info.jpg"]}
    assert "文字：没有抄录" in stored_by_sha[sha["p2_cold_info.jpg"]]["items"]
    assert "topsecret88" not in json.dumps(stored_by_sha, ensure_ascii=False)
    assert "文字：末班车：22:30" in stored_by_sha[sha["p4_cut_info.jpg"]]["items"]

    # 6. Deletable list contains ONLY cut items (p4_cut_info with infoStored=True, p5_cut_temp with infoStored=False).
    deletable = b["deletable"]
    del_by_iid = {row["itemId"]: row for row in deletable}
    assert set(del_by_iid.keys()) == {iid["p4_cut_info.jpg"], iid["p5_cut_temp.jpg"]}
    assert del_by_iid[iid["p4_cut_info.jpg"]] == {"itemId": iid["p4_cut_info.jpg"], "infoStored": True}
    assert del_by_iid[iid["p5_cut_temp.jpg"]] == {"itemId": iid["p5_cut_temp.jpg"], "infoStored": False}

    # 7. Receipt & outcome never leak local paths or source folder names.
    for blob in (
        receipt_path.read_text(encoding="utf-8"),
        json.dumps(res, ensure_ascii=False),
        json.dumps(h.read_desk_state()["calls"], ensure_ascii=False),
    ):
        assert str(setup["src_folder"]) not in blob
        assert "私密源文件夹" not in blob
        _assert_no_sensitive_leaks(blob, local_ids=[f"folder:sha256:{s}" for s in sha.values()])


def test_phone_desk_sync_writes_to_studio_asset_index_dedups_and_increments_seq(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Req 1: production path phone_desk.sync -> sync_once (no archive_state_dir) writes Studio's own asset index."""
    fake_home = tmp_path / "fake_home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("STUDIO_STATE_DIR", raising=False)

    studio_state_dir = fake_home / ".photo-content-os" / "studio"
    studio_app = StudioApplication(ProjectStore(studio_state_dir))
    studio_index_path = studio_app.asset_index_path

    setup = _setup_four_tier_folder_batch(
        tmp_path,
        triage_batch_id="triage-studio-idx-1",
        items_spec=[
            {
                "filename": "dup_in_studio.jpg",
                "suggestedTier": "完美",
                "rule": "完1",
                "aiDest": "photo",
                "aiPlace": "海边",
                "aiPicture": "旧图",
                "info": {"place": "海边", "event": "看日出"},
            },
            {
                "filename": "new_same_base.jpg",
                "suggestedTier": "完美",
                "rule": "完1",
                "aiDest": "photo",
                "aiPlace": "海边",
                "aiPicture": "日出",
                "info": {"place": "海边", "event": "看日出"},
            },
        ],
    )
    h: _SyncHarness = setup["harness"]
    iid = setup["iid_by_fname"]
    sha = setup["sha_by_fname"]

    # Pre-seed Studio's own asset-library/index.json with:
    # (a) dup_in_studio.jpg's SHA-256 already archived, and
    # (b) an existing file occupying 20261228_海边_看日出_日出_01.jpg.
    existing_idx = asset_library_index.empty_index()
    existing_idx, _ = asset_library_index.upsert_asset(
        existing_idx,
        {
            "asset_id": "studio_existing_dup",
            "title": "20261228_海边_看日出_旧图_01.jpg",
            "category": "photo",
            "public_status": "还没定",
            "card_path": "cards/studio_existing_dup.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "batch:studio-prev",
            "source_relative_path": "素材归档/2026/20261228_海边_看日出/20261228_海边_看日出_旧图_01.jpg",
            "source_sha256": sha["dup_in_studio.jpg"],
            "source_size": len(setup["orig_bytes"]["dup_in_studio.jpg"]),
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "locations": [{
                "path": "素材归档/2026/20261228_海边_看日出/20261228_海边_看日出_旧图_01.jpg",
                "verified": True,
                "sha256": sha["dup_in_studio.jpg"],
                "locationId": "local",
                "kind": "original",
            }],
        },
    )
    existing_idx, _ = asset_library_index.upsert_asset(
        existing_idx,
        {
            "asset_id": "studio_existing_name",
            "title": "20261228_海边_看日出_日出_01.jpg",
            "category": "photo",
            "public_status": "还没定",
            "card_path": "cards/studio_existing_name.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "batch:studio-prev",
            "source_relative_path": "素材归档/2026/20261228_海边_看日出/20261228_海边_看日出_日出_01.jpg",
            "source_sha256": hashlib.sha256(b"other-photo-already-numbered-01").hexdigest(),
            "source_size": 123,
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "locations": [{
                "path": "素材归档/2026/20261228_海边_看日出/20261228_海边_看日出_日出_01.jpg",
                "verified": True,
                "sha256": hashlib.sha256(b"other-photo-already-numbered-01").hexdigest(),
                "locationId": "local",
                "kind": "original",
            }],
        },
    )
    asset_library_index._write(studio_index_path, existing_idx)

    dec_id = _make_hex32("dec-studio-idx")
    h.enqueue_confirmed_decision(
        batch_id=setup["batch_id"],
        decision_id=dec_id,
        revision=2,
        items=[
            {"itemId": iid["dup_in_studio.jpg"], "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": iid["new_same_base.jpg"], "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False},
        ],
    )

    # Invoke production entry phone_desk.sync -> phone_sync.sync_once WITHOUT passing archive_state_dir.
    desk_res = phone_desk.sync(
        media_root=h.media_root,
        port=h.make_port(),
        originals_state_dir=h.originals_state_dir,
        launcher=h.launcher,
        volume_probe_fn=h.volume_probe,
        free_bytes_fn=h.free_bytes,
        now_fn=_fixed_now,
    )
    assert desk_res["ok"] is True, desk_res
    b = desk_res["detail"]["batches"][0]
    _assert_public_sync_outcome_clean(b)
    assert b["archive"]["alreadyArchivedCount"] == 1
    assert b["archive"]["archivedCount"] == 1

    # Must NOT write asset-library index under media_root/.desk-state!
    assert not (h.media_root / ".desk-state" / "asset-library" / "index.json").exists()

    # Must write directly into StudioApplication's asset_index_path!
    updated_studio_idx = asset_library_index.load_index(studio_index_path)
    by_sha = {a["sha256"]: a for a in updated_studio_idx["assets"]}
    assert sha["new_same_base.jpg"] in by_sha
    assert by_sha[sha["new_same_base.jpg"]]["title"] == "20261228_海边_看日出_日出_02.jpg"
    # Existing dup photo was NOT duplicated in archive files.
    archived = _archived_files(h.media_root)
    assert [p.name for p in archived] == ["20261228_海边_看日出_日出_02.jpg"]


def test_video_media_type_and_live_photo_paired_archive_and_half_missing_pending(tmp_path: Path) -> None:
    """Req 3: video gets media_type='video'; Live Photo archives still+pairedVideo together or marks whole item pending."""
    h = _SyncHarness(tmp_path)
    lid_vid = _make_local_id(301)
    lid_live = _make_local_id(302)
    h.add_synthetic_assets([
        {"localIdentifier": lid_vid, "creationDate": "2026-12-10T10:00:00Z", "modificationDate": "2026-12-10T10:05:00Z", "originalFilename": "CLIP_301.MOV"},
        {"localIdentifier": lid_live, "creationDate": "2026-12-10T10:02:00Z", "modificationDate": "2026-12-10T10:06:00Z", "originalFilename": "IMG_302.HEIC"},
    ])
    pack_res, send_res = h.scan_pack_and_send(triage_batch_id="triage-video-live")
    # Mark batch items as video and live photo in batch.json (matching real Photos scan metadata).
    bpath = h.triage_batch_dir("triage-video-live") / "batch.json"
    bdoc = json.loads(bpath.read_text(encoding="utf-8"))
    for it in bdoc["items"]:
        if it["localIdentifier"] == lid_vid:
            it["mediaType"] = "video"
            it["isLivePhoto"] = False
            it["picture"] = "海浪空镜"
            it["place"] = "海边"
        elif it["localIdentifier"] == lid_live:
            it["mediaType"] = "image"
            it["isLivePhoto"] = True
            it["picture"] = "挥手实况"
            it["place"] = "海边"
    bpath.write_text(json.dumps(bdoc, ensure_ascii=False, indent=2), encoding="utf-8")

    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iid_vid = mapping["itemByLocalId"][lid_vid]
    iid_live = mapping["itemByLocalId"][lid_live]
    dec_id = _make_hex32("dec-video-live")

    # Stage A: video arrived completely, Live Photo only has its still half (pairedVideo missing!).
    pull_dir = h.media_root / "inbox" / "icloud-pull"
    pull_dir.mkdir(parents=True, exist_ok=True)
    vid_bytes = b"\x00\x00\x00\x18ftypqt  synthetic-video-payload-301"
    vid_path = pull_dir / "CLIP_301.MOV"
    vid_path.write_bytes(vid_bytes)
    vid_sha = hashlib.sha256(vid_bytes).hexdigest()

    live_still_bytes = _make_jpeg_bytes((90, 160, 220))
    live_still_path = pull_dir / "IMG_302.HEIC"
    live_still_path.write_bytes(live_still_bytes)
    live_still_sha = hashlib.sha256(live_still_bytes).hexdigest()

    ledger_path = h.media_root / ".desk-state" / "photos-album-pull.json"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    vid_key = photos_album_pull._ledger_key(lid_vid, "2026-12-10T10:05:00Z")
    live_key = photos_album_pull._ledger_key(lid_live, "2026-12-10T10:06:00Z")
    ledger_doc = {
        "version": photos_album_pull.LEDGER_VERSION,
        "entries": {
            vid_key: {
                "localIdentifier": lid_vid,
                "modificationDate": "2026-12-10T10:05:00Z",
                "creationDate": "2026-12-10T10:00:00Z",
                "album": "测试相册",
                "pulledAt": _fixed_now().isoformat(),
                "files": [{
                    "relativePath": "inbox/icloud-pull/CLIP_301.MOV",
                    "sha256": vid_sha,
                    "resourceType": "video",
                    "originalFilename": "CLIP_301.MOV",
                }],
            },
            live_key: {
                "localIdentifier": lid_live,
                "modificationDate": "2026-12-10T10:06:00Z",
                "creationDate": "2026-12-10T10:02:00Z",
                "album": "测试相册",
                "pulledAt": _fixed_now().isoformat(),
                "files": [{
                    "relativePath": "inbox/icloud-pull/IMG_302.HEIC",
                    "sha256": live_still_sha,
                    "resourceType": "photo",
                    "originalFilename": "IMG_302.HEIC",
                }],
            },
        },
        "failures": {},
    }
    ledger_path.write_text(json.dumps(ledger_doc, ensure_ascii=False), encoding="utf-8")

    h.enqueue_confirmed_decision(
        batch_id=send_res["batchId"],
        decision_id=dec_id,
        revision=2,
        items=[
            {"itemId": iid_vid, "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": iid_live, "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False},
        ],
        force_replay=True,
    )

    r1 = h.sync_once()
    assert r1["ok"] is True, r1
    b1 = r1["batches"][0]
    _assert_public_sync_outcome_clean(b1)
    assert b1["status"] == "done"
    # Half-arrived Live Photo MUST NOT be archived half-way; whole item marked 原件还没到.
    assert b1["archive"]["archivedCount"] == 1
    assert b1["archive"]["pendingOriginals"] == [{"itemId": iid_live, "reason": "原件还没到"}]

    archived_1 = _archived_files(h.media_root)
    assert len(archived_1) == 1
    assert archived_1[0].suffix == ".mov"
    assert _sha256_file(archived_1[0]) == vid_sha

    idx_1 = asset_library_index.load_index(h.studio_state_dir / "asset-library" / "index.json")
    idx_1_by_sha = {a["sha256"]: a for a in idx_1["assets"]}
    assert idx_1_by_sha[vid_sha]["category"] == "video"
    assert live_still_sha not in idx_1_by_sha

    # Stage B: pairedVideo half arrives -> next sync archives BOTH halves together with same stem, diff ext!
    live_mov_bytes = b"\x00\x00\x00\x18ftypqt  synthetic-live-paired-video-302"
    live_mov_path = pull_dir / "IMG_302.MOV"
    live_mov_path.write_bytes(live_mov_bytes)
    live_mov_sha = hashlib.sha256(live_mov_bytes).hexdigest()
    ledger_doc["entries"][live_key]["files"].append({
        "relativePath": "inbox/icloud-pull/IMG_302.MOV",
        "sha256": live_mov_sha,
        "resourceType": "pairedVideo",
        "originalFilename": "IMG_302.MOV",
    })
    ledger_path.write_text(json.dumps(ledger_doc, ensure_ascii=False), encoding="utf-8")

    r2 = h.sync_once()
    assert r2["ok"] is True, r2
    b2 = r2["batches"][0]
    _assert_public_sync_outcome_clean(b2)
    assert b2["archive"]["pendingOriginals"] == []

    archived_2 = _archived_files(h.media_root)
    assert len(archived_2) == 3
    by_sha_file = {_sha256_file(p): p for p in archived_2}
    still_archived = by_sha_file[live_still_sha]
    mov_archived = by_sha_file[live_mov_sha]
    assert still_archived.parent == mov_archived.parent
    assert still_archived.stem == mov_archived.stem
    assert still_archived.suffix == ".heic"
    assert mov_archived.suffix == ".mov"

    idx_2 = asset_library_index.load_index(h.studio_state_dir / "asset-library" / "index.json")
    idx_2_by_sha = {a["sha256"]: a for a in idx_2["assets"]}
    assert idx_2_by_sha[live_still_sha]["category"] == "photo"
    assert idx_2_by_sha[live_mov_sha]["category"] == "video"


def test_empty_truncated_and_redacted_only_info_excluded_from_deletable(tmp_path: Path) -> None:
    """Req 4: empty, truncated (even with lines), or redacted-only ('没有抄录') info never enters deletable."""
    setup = _setup_four_tier_folder_batch(
        tmp_path,
        triage_batch_id="triage-info-incomplete",
        items_spec=[
            {
                "filename": "empty_info.jpg",
                "suggestedTier": "删除",
                "rule": "删1",
                "aiDest": "info_del",
                "info": {},
            },
            {
                "filename": "trunc_info.jpg",
                "suggestedTier": "删除",
                "rule": "删1",
                "aiDest": "info_del",
                "info": {"text": ["营业时间：9:00-18:00"]},
                "infoTruncated": True,
            },
            {
                "filename": "redacted_only.jpg",
                "suggestedTier": "删除",
                "rule": "删1",
                "aiDest": "info_del",
                "info": {
                    "text": ["WiFi密码：secret123"],
                    "numbers": ["110101199001011234"],
                },
            },
            {
                "filename": "cold_empty_info.jpg",
                "suggestedTier": "冷处理",
                "rule": "冷1",
                "aiDest": "info_keep",
                "info": {},
            },
            {
                "filename": "valid_info.jpg",
                "suggestedTier": "删除",
                "rule": "删1",
                "aiDest": "info_del",
                "info": {
                    "text": ["WiFi密码：secret123", "门店地址：松湖路 1 号"],
                },
            },
        ],
    )
    h: _SyncHarness = setup["harness"]
    iid = setup["iid_by_fname"]
    sha = setup["sha_by_fname"]
    dec_id = _make_hex32("dec-info-incomplete")

    h.enqueue_confirmed_decision(
        batch_id=setup["batch_id"],
        decision_id=dec_id,
        revision=2,
        items=[
            {"itemId": iid["empty_info.jpg"], "tier": "cut", "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": iid["trunc_info.jpg"], "tier": "cut", "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": iid["redacted_only.jpg"], "tier": "cut", "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": iid["cold_empty_info.jpg"], "tier": "cold", "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": iid["valid_info.jpg"], "tier": "cut", "reason": None, "reviewed": "viewed", "toEdit": False},
        ],
    )

    res = h.sync_once()
    assert res["ok"] is True, res
    b = res["batches"][0]
    _assert_public_sync_outcome_clean(b)

    # ONLY valid_info.jpg enters deletable!
    assert b["deletable"] == [{"itemId": iid["valid_info.jpg"], "infoStored": True}]

    # All 4 incomplete info items recorded in infoIncomplete with exact Chinese reason in both receipt and outcome.
    expected_incomplete = {
        iid["empty_info.jpg"],
        iid["trunc_info.jpg"],
        iid["redacted_only.jpg"],
        iid["cold_empty_info.jpg"],
    }
    receipt_path = h.media_root / ".desk-state" / "phone-sync" / "decisions" / f"{setup['batch_id']}-{dec_id}.json"
    local_receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    for view in (b["archive"], local_receipt["archive"]):
        inc_rows = view["infoIncomplete"]
        assert {r["itemId"] for r in inc_rows} == expected_incomplete
        assert all(r["reason"] == "信息没抄全，先留着" for r in inc_rows)

    # Only valid_info.jpg was stored into info-archive.json (no empty/redacted-only/truncated entries).
    stored = info_archive.search_info("", media_root=h.media_root)
    assert stored["ok"] is True
    assert [e["sha256"] for e in stored["entries"]] == [sha["valid_info.jpg"]]


def test_rulebook_v6_two_titles_updated_and_r5_frozen_unchanged() -> None:
    """Req 5: rules.json updates only 完1 and 片3 titles; frozen rules-r5.json stays untouched."""
    rulebook_dir = REPO_ROOT / "scripts" / "prompt-templates" / "judge-rulebook"
    current = json.loads((rulebook_dir / "rules.json").read_text(encoding="utf-8"))
    frozen_r5 = json.loads((rulebook_dir / "rules-r5.json").read_text(encoding="utf-8"))

    def _by_id(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {r["id"]: r for g in doc["groups"] for r in g["rules"]}

    cur_rules = _by_id(current)
    r5_rules = _by_id(frozen_r5)
    assert cur_rules["完1"]["title"] == "场景佳、故事感佳等六条，占一条就行"
    assert cur_rules["片3"]["title"] == "视频也一样，场景佳、故事感佳等六条占一条就行"
    assert r5_rules["完1"]["title"] == "六条里占一条就行"
    assert r5_rules["片3"]["title"] == "完美也是六条占一条"


def test_info_store_failure_blocks_deletable_and_stops_before_archive(tmp_path: Path) -> None:
    """If info_archive fails (corrupt file), info_del photo must NOT enter deletable and nothing is archived."""
    setup = _setup_four_tier_folder_batch(
        tmp_path,
        triage_batch_id="triage-info-fail",
        items_spec=[
            {
                "filename": "keep1.jpg", "suggestedTier": "完美", "rule": "完1", "aiDest": "photo",
                "aiPlace": "", "aiPicture": "吃午饭",
                "info": {"place": "厨老家社区厨房", "text": ["厨老家社区厨房"], "place_why": "餐盘上的字", "event": "去屯门"},
            },
            {
                "filename": "info_cut.jpg",
                "suggestedTier": "删除",
                "rule": "删1",
                "aiDest": "info_del",
                "info": {"text": ["门牌：88 号"]},
            },
        ],
    )
    h: _SyncHarness = setup["harness"]
    iid = setup["iid_by_fname"]
    dec_id = _make_hex32("dec-info-fail")

    # Corrupt info-archive.json on disk.
    info_path = info_archive.info_archive_path(h.media_root)
    info_path.parent.mkdir(parents=True, exist_ok=True)
    info_path.write_text("{corrupt", encoding="utf-8")

    h.enqueue_confirmed_decision(
        batch_id=setup["batch_id"],
        decision_id=dec_id,
        revision=2,
        items=[
            {"itemId": iid["keep1.jpg"], "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": iid["info_cut.jpg"], "tier": "cut", "reason": None, "reviewed": "viewed", "toEdit": False},
        ],
    )

    res_fail = h.sync_once()
    assert res_fail["ok"] is False
    assert res_fail["code"] == "info_archive_unreadable"
    b_fail = res_fail["batches"][0]
    _assert_public_sync_outcome_clean(b_fail)
    assert b_fail["stages"]["decisionsRecorded"] is True
    assert b_fail["stages"]["infoStored"] is False
    assert b_fail["stages"]["archived"] is False
    assert b_fail.get("deletable", []) == []
    assert _archived_files(h.media_root) == []
    # Corrupt file was NOT overwritten.
    assert info_path.read_text(encoding="utf-8") == "{corrupt"

    # Repair info archive and rerun -> finishes cleanly.
    info_path.unlink()
    res_ok = h.sync_once()
    assert res_ok["ok"] is True, res_ok
    b_ok = res_ok["batches"][0]
    _assert_public_sync_outcome_clean(b_ok)
    assert b_ok["status"] == "done"
    assert b_ok["stages"]["infoStored"] is True
    assert b_ok["stages"]["archived"] is True
    assert b_ok["deletable"] == [{"itemId": iid["info_cut.jpg"], "infoStored": True}]
    assert len(_archived_files(h.media_root)) == 1
    assert _archived_files(h.media_root)[0].name == "20261228_去屯门_吃午饭_01.jpg"
    idx = asset_library_index.load_index(h.studio_state_dir / "asset-library" / "index.json")
    assert idx["assets"][0]["place"] == ""
    assert "缺地点" in idx["assets"][0]["tags"]
    meal = next(e for e in info_archive.search_info("", media_root=h.media_root)["entries"]
                if e["sha256"] == setup["sha_by_fname"]["keep1.jpg"])
    assert not meal.get("place")
    assert "文字：厨老家社区厨房" in meal["items"]


def test_interrupt_after_decisions_after_info_and_mid_archive_all_resume_once(tmp_path: Path) -> None:
    """Crash after decisionsRecorded, after infoStored, and mid-archive copy; each resumes cleanly with single copy."""
    setup = _setup_four_tier_folder_batch(
        tmp_path,
        triage_batch_id="triage-interrupt-3",
        items_spec=[
            {"filename": "photo_a.jpg", "suggestedTier": "完美", "rule": "完1", "aiDest": "photo", "aiPicture": "图一"},
            {"filename": "photo_b.jpg", "suggestedTier": "不错", "rule": "好1", "aiDest": "photo", "aiPicture": "图二"},
            {
                "filename": "info_c.jpg",
                "suggestedTier": "删除",
                "rule": "删1",
                "aiDest": "info_del",
                "aiPicture": "单据",
                "info": {"text": ["单号：A100"]},
            },
        ],
    )
    h: _SyncHarness = setup["harness"]
    iid = setup["iid_by_fname"]
    dec_id = _make_hex32("dec-interrupt-3")

    h.enqueue_confirmed_decision(
        batch_id=setup["batch_id"],
        decision_id=dec_id,
        revision=2,
        items=[
            {"itemId": iid["photo_a.jpg"], "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": iid["photo_b.jpg"], "tier": "fine", "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": iid["info_c.jpg"], "tier": "cut", "reason": None, "reviewed": "viewed", "toEdit": False},
        ],
    )

    class _Crash(RuntimeError):
        pass

    # Crash 1: right after decisions_recorded.
    def _crash_after_dec(stage: str, _snap: dict[str, Any]) -> None:
        if stage == "decisions_recorded":
            raise _Crash("stop after decisions_recorded")

    with pytest.raises(_Crash):
        h.sync_once(on_stage=_crash_after_dec)

    receipt_path = h.media_root / ".desk-state" / "phone-sync" / "decisions" / f"{setup['batch_id']}-{dec_id}.json"
    r1 = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert r1["stages"]["decisionsRecorded"] is True
    assert r1["stages"]["infoStored"] is False
    assert r1["stages"]["archived"] is False

    # Crash 2: right after info_stored.
    def _crash_after_info(stage: str, _snap: dict[str, Any]) -> None:
        if stage == "info_stored":
            raise _Crash("stop after info_stored")

    with pytest.raises(_Crash):
        h.sync_once(on_stage=_crash_after_info)

    r2 = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert r2["stages"]["decisionsRecorded"] is True
    assert r2["stages"]["infoStored"] is True
    assert r2["stages"]["archived"] is False
    assert len(info_archive.search_info("", media_root=h.media_root)["entries"]) == 1
    assert _archived_files(h.media_root) == []

    # Crash 3: mid-archive on 2nd photo copy (after 1st photo copied & verified into staging).
    copied_calls: list[str] = []

    def _crash_mid_copy(asset_id: str, _part_path: Path) -> None:
        copied_calls.append(asset_id)
        if len(copied_calls) == 2:
            raise archive_batch.ArchiveBatchError(507, "no_space", "中途空间不足")

    res_mid = h.sync_once(_archive_copy_hook=_crash_mid_copy)
    assert res_mid["ok"] is False
    assert res_mid["code"] == "no_space"
    r3 = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert r3["stages"]["infoStored"] is True
    assert r3["stages"]["archived"] is False
    assert len(copied_calls) == 2
    assert _archived_files(h.media_root) == []

    # Final rerun: resumes via resume_archive without recopying the 1st photo!
    resumed_copies: list[str] = []

    def _track_resume_copy(asset_id: str, _part_path: Path) -> None:
        resumed_copies.append(asset_id)

    res_done = h.sync_once(_archive_copy_hook=_track_resume_copy)
    assert res_done["ok"] is True, res_done
    b_done = res_done["batches"][0]
    _assert_public_sync_outcome_clean(b_done)
    assert b_done["status"] == "done"
    assert b_done["stages"]["archived"] is True
    assert b_done["stages"]["doneReported"] is True
    # Only the 2nd photo needed copying on resume; the 1st was skipped from staging!
    assert len(resumed_copies) == 1
    saved_done = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert saved_done["archive"]["batches"][0]["resumed"] is True
    assert len(saved_done["archive"]["batches"][0]["skippedExisting"]) == 1

    # Single copy of every artifact: 1 decision file, 1 info entry (no history), 2 archived photos in 1 batch dir.
    dec_files = list((h.media_root / ".desk-state" / "photos-triage" / "triage-interrupt-3" / "decisions").glob("*.json"))
    assert len(dec_files) == 1
    entries = info_archive.search_info("", media_root=h.media_root)["entries"]
    assert len(entries) == 1
    assert entries[0]["history"] == []
    assert len(_archived_files(h.media_root)) == 2


def test_legacy_receipt_digest_unchanged_and_never_retroactively_archived(tmp_path: Path) -> None:
    """Old receipts without infoStored/archived keep identical digest and never trigger backfill archiving."""
    setup = _setup_four_tier_folder_batch(
        tmp_path,
        triage_batch_id="triage-legacy-receipt",
        items_spec=[
            {"filename": "old1.jpg", "suggestedTier": "完美", "rule": "完1", "aiDest": "photo"},
        ],
    )
    h: _SyncHarness = setup["harness"]
    iid = setup["iid_by_fname"]["old1.jpg"]
    dec_id = _make_hex32("dec-legacy-old")
    dec_items = [{"itemId": iid, "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False}]

    # 1. Legacy receipt already doneReported=True.
    legacy_receipt = {
        "schemaVersion": phone_sync.SYNC_SCHEMA_VERSION,
        "accountKey": "tenant-a:user-1",
        "batchId": setup["batch_id"],
        "decisionId": dec_id,
        "revision": 2,
        "triageBatchId": setup["triage_batch_id"],
        "tripId": setup["mapping"]["tripId"],
        "sourceKind": photos_triage.SOURCE_KIND_FOLDER,
        "decisionDigest": phone_sync._compute_decision_digest(dec_items),
        "status": "done",
        "stages": {
            "decisionsRecorded": True,
            "albumsApplied": False,
            "albumGoodDone": False,
            "albumCutDone": False,
            "originalsQueued": False,
            "originalsDrained": False,
        },
        "albumGood": None,
        "albumCut": None,
        "cutExpectedCount": None,
        "skipped": [],
        "originals": [],
        "lastErrorCode": None,
        "lastReportStatus": "done",
        "lastReportDigest": "0" * 64,
        "lastReportedStateDigest": None,
        "lastReportDelivered": True,
        "doneReported": True,
        "createdAt": _fixed_now().isoformat(),
        "updatedAt": _fixed_now().isoformat(),
    }
    expected_legacy_digest = hashlib.sha256(
        phone_pack._canonical_json_bytes({
            "stages": legacy_receipt["stages"],
            "albumGood": None,
            "albumCut": None,
            "cutExpectedCount": None,
            "skipped": [],
            "originals": [],
            "lastErrorCode": None,
        })
    ).hexdigest()
    assert phone_sync._receipt_state_digest(legacy_receipt) == expected_legacy_digest
    legacy_receipt["lastReportedStateDigest"] = expected_legacy_digest

    sync_root = h.media_root / ".desk-state" / "phone-sync"
    (sync_root / "decisions").mkdir(parents=True, exist_ok=True)
    (sync_root / "batches").mkdir(parents=True, exist_ok=True)
    (sync_root / "decisions" / f"{setup['batch_id']}-{dec_id}.json").write_text(
        json.dumps(legacy_receipt, ensure_ascii=False), encoding="utf-8"
    )
    (sync_root / "batches" / f"{setup['batch_id']}.json").write_text(
        json.dumps({
            "schemaVersion": phone_sync.SYNC_SCHEMA_VERSION,
            "accountKey": "tenant-a:user-1",
            "batchId": setup["batch_id"],
            "latestRevision": 2,
            "latestDecisionId": dec_id,
            "decisionIds": [dec_id],
            "updatedAt": _fixed_now().isoformat(),
        }, ensure_ascii=False),
        encoding="utf-8",
    )

    h.enqueue_confirmed_decision(
        batch_id=setup["batch_id"],
        decision_id=dec_id,
        revision=2,
        items=dec_items,
        force_replay=True,
    )
    res_done = h.sync_once()
    assert res_done["ok"] is True
    assert res_done["skippedAlreadyDoneCount"] == 1
    assert res_done["batches"][0]["alreadyDone"] is True
    assert _archived_files(h.media_root) == []

    # 2. Legacy receipt with doneReported=False (interrupted before final report) STILL must NOT backfill archive!
    legacy_receipt["doneReported"] = False
    legacy_receipt["lastReportDelivered"] = False
    (sync_root / "decisions" / f"{setup['batch_id']}-{dec_id}.json").write_text(
        json.dumps(legacy_receipt, ensure_ascii=False), encoding="utf-8"
    )
    res_report = h.sync_once()
    assert res_report["ok"] is True
    assert res_report["batches"][0]["status"] == "done"
    assert _archived_files(h.media_root) == []
    saved_after = json.loads((sync_root / "decisions" / f"{setup['batch_id']}-{dec_id}.json").read_text(encoding="utf-8"))
    assert "infoStored" not in saved_after["stages"]
    assert "archived" not in saved_after["stages"]


def test_space_full_disk_disconnected_and_source_changed_stop_without_fallback_then_resume(tmp_path: Path) -> None:
    """Ruling 9: no_space, disk_disconnected, and file_corrupted stop cleanly without falling back, then resume."""
    setup = _setup_four_tier_folder_batch(
        tmp_path,
        triage_batch_id="triage-ruling9",
        items_spec=[
            {"filename": "shot1.jpg", "suggestedTier": "完美", "rule": "完1", "aiDest": "photo"},
        ],
    )
    h: _SyncHarness = setup["harness"]
    iid = setup["iid_by_fname"]["shot1.jpg"]
    src_file = setup["src_files"]["shot1.jpg"]
    orig_data = setup["orig_bytes"]["shot1.jpg"]
    dec_id = _make_hex32("dec-ruling9")

    h.enqueue_confirmed_decision(
        batch_id=setup["batch_id"],
        decision_id=dec_id,
        revision=2,
        items=[{"itemId": iid, "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False}],
    )

    ext_target = tmp_path / "ext-archive-disk"  # not mounted yet!

    # 1. External target disk not connected -> stops with disk_disconnected, does NOT fall back to local media_root.
    res_disc = h.sync_once(archive_target_root=ext_target)
    assert res_disc["ok"] is False
    assert res_disc["code"] == "disk_disconnected"
    assert _archived_files(h.media_root) == []
    assert not ext_target.exists()

    # 2. Mount external target disk, but disk is full -> stops with no_space, does NOT fall back to local media_root.
    ext_target.mkdir()
    res_full = h.sync_once(
        archive_target_root=ext_target,
        _archive_disk_usage=lambda _p: _DiskUsage(total=10 * GIB, used=10 * GIB, free=0),
    )
    assert res_full["ok"] is False
    assert res_full["code"] == "no_space"
    assert _archived_files(h.media_root) == []
    assert _archived_files(ext_target) == []

    # 3. Source file changed after scan -> stops with file_corrupted.
    src_file.write_bytes(orig_data + b"tampered")
    res_changed = h.sync_once(archive_target_root=ext_target)
    assert res_changed["ok"] is False
    assert res_changed["code"] == "file_corrupted"
    assert _archived_files(ext_target) == []

    # 4. Restore original file -> resumes cleanly onto the designated external target disk!
    src_file.write_bytes(orig_data)
    res_ok = h.sync_once(archive_target_root=ext_target)
    assert res_ok["ok"] is True, res_ok
    assert res_ok["batches"][0]["status"] == "done"
    assert len(_archived_files(ext_target)) == 1
    assert _sha256_file(_archived_files(ext_target)[0]) == setup["sha_by_fname"]["shot1.jpg"]


def test_icloud_pending_originals_marked_not_failed_and_backfilled_when_arrived(tmp_path: Path) -> None:
    """Ruling 7: iCloud items with local original are archived; unpulled items get '原件还没到', succeed, and fill later."""
    h = _SyncHarness(tmp_path)
    lid_arrived = _make_local_id(101)
    lid_pending = _make_local_id(102)
    h.add_synthetic_assets([
        {"localIdentifier": lid_arrived, "creationDate": "2026-12-10T10:00:00Z", "modificationDate": "2026-12-10T10:05:00Z", "originalFilename": "IMG_2001.JPG"},
        {"localIdentifier": lid_pending, "creationDate": "2026-12-10T10:01:00Z", "modificationDate": "2026-12-10T10:06:00Z", "originalFilename": "IMG_2002.JPG"},
    ])
    pack_res, send_res = h.scan_pack_and_send(triage_batch_id="triage-icloud-partial")
    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iid_arrived = mapping["itemByLocalId"][lid_arrived]
    iid_pending = mapping["itemByLocalId"][lid_pending]
    dec_id = _make_hex32("dec-icloud-partial")

    # lid_arrived has toEdit=True so drain_originals pulls it; lid_pending is keep without local original yet.
    h.enqueue_confirmed_decision(
        batch_id=send_res["batchId"],
        decision_id=dec_id,
        revision=2,
        items=[
            {"itemId": iid_arrived, "tier": "good", "reason": "拍得好", "reviewed": "viewed", "toEdit": True},
            {"itemId": iid_pending, "tier": "keep", "reason": "先留着", "reviewed": "viewed", "toEdit": False},
        ],
        force_replay=True,
    )

    r1 = h.sync_once()
    assert r1["ok"] is True, r1
    b1 = r1["batches"][0]
    _assert_public_sync_outcome_clean(b1)
    assert b1["status"] == "done"
    assert b1["stages"]["archived"] is True
    assert len(_archived_files(h.media_root)) == 1
    assert b1["archive"]["pendingOriginals"] == [{"itemId": iid_pending, "reason": "原件还没到"}]

    # Re-run before lid_pending arrives -> alreadyDone=True, no extra archive.
    r_wait = h.sync_once()
    assert r_wait["ok"] is True
    assert r_wait["batches"][0]["alreadyDone"] is True
    assert len(_archived_files(h.media_root)) == 1

    # Now lid_pending original lands in media_root pull ledger -> next sync archives it without re-archiving lid_arrived!
    pulled_rel = "inbox/icloud-pull/IMG_2002.JPG"
    pulled_abs = h.media_root / pulled_rel
    pulled_abs.parent.mkdir(parents=True, exist_ok=True)
    raw2 = _make_jpeg_bytes((120, 180, 90))
    pulled_abs.write_bytes(raw2)
    sha2 = hashlib.sha256(raw2).hexdigest()
    ledger_path = h.media_root / ".desk-state" / "photos-album-pull.json"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_key = photos_album_pull._ledger_key(lid_pending, "2026-12-10T10:06:00Z")
    ledger_path.write_text(
        json.dumps({
            "version": photos_album_pull.LEDGER_VERSION,
            "entries": {
                ledger_key: {
                    "localIdentifier": lid_pending,
                    "modificationDate": "2026-12-10T10:06:00Z",
                    "creationDate": "2026-12-10T10:01:00Z",
                    "album": "测试相册",
                    "pulledAt": _fixed_now().isoformat(),
                    "files": [{
                        "relativePath": pulled_rel,
                        "sha256": sha2,
                        "resourceType": "photo",
                        "originalFilename": "IMG_2002.JPG",
                    }],
                }
            },
            "failures": {},
        }, ensure_ascii=False),
        encoding="utf-8",
    )

    r2 = h.sync_once()
    assert r2["ok"] is True, r2
    b2 = r2["batches"][0]
    _assert_public_sync_outcome_clean(b2)
    assert b2["status"] == "done"
    assert b2["archive"]["pendingOriginals"] == []
    archived_now = _archived_files(h.media_root)
    assert len(archived_now) == 2
    assert sha2 in {_sha256_file(p) for p in archived_now}


def test_already_archived_photo_not_renamed_or_duplicated_on_newer_decision(tmp_path: Path) -> None:
    """Business Q3: once a photo is archived, a later decision/revision never re-archives or renames it."""
    setup = _setup_four_tier_folder_batch(
        tmp_path,
        triage_batch_id="triage-no-rearchive",
        items_spec=[
            {"filename": "keep_me.jpg", "suggestedTier": "完美", "rule": "完1", "aiDest": "photo", "aiPlace": "操场", "aiPicture": "冲线"},
        ],
    )
    h: _SyncHarness = setup["harness"]
    iid = setup["iid_by_fname"]["keep_me.jpg"]

    dec1 = _make_hex32("dec-first-arch")
    h.enqueue_confirmed_decision(
        batch_id=setup["batch_id"],
        decision_id=dec1,
        revision=2,
        items=[{
            "itemId": iid,
            "tier": "good",
            "reason": None,
            "naming": {"place": "第一操场", "event": "校运会", "picture": "冲线", "date": "2026-12-28", "seq": 1},
            "reviewed": "viewed",
            "toEdit": False,
        }],
    )
    r1 = h.sync_once()
    assert r1["ok"] is True, r1
    first_files = _archived_files(h.media_root)
    assert len(first_files) == 1
    assert first_files[0].name == "20261228_第一操场_校运会_冲线_01.jpg"

    # Submit a newer revision with a different name -> already archived photo is NOT renamed or duplicated.
    dec2 = _make_hex32("dec-second-arch")
    h.enqueue_confirmed_decision(
        batch_id=setup["batch_id"],
        decision_id=dec2,
        revision=3,
        items=[{
            "itemId": iid,
            "tier": "good",
            "reason": None,
            "naming": {"place": "改过的地点", "event": "新事件", "picture": "新画面", "date": "2026-12-28", "seq": 9},
            "reviewed": "viewed",
            "toEdit": False,
        }],
    )
    r2 = h.sync_once()
    assert r2["ok"] is True, r2
    b2 = next(b for b in r2["batches"] if b["decisionId"] == dec2)
    _assert_public_sync_outcome_clean(b2)
    assert b2["status"] == "done"
    assert b2["archive"]["alreadyArchivedCount"] == 1
    assert b2["archive"]["archivedCount"] == 0
    second_files = _archived_files(h.media_root)
    assert [p.name for p in second_files] == ["20261228_第一操场_校运会_冲线_01.jpg"]

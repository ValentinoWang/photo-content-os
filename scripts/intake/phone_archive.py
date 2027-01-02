#!/usr/bin/env python3
"""Auto-archive bridge from confirmed phone decisions to info_archive and archive_batch (U2).

Reuses:
- ``intake.phone_film._resolve_state_dir`` for Studio's canonical state directory / asset index
- ``intake.photo_judgment.load_judgments`` for authoritative tier, naming, and dest
- ``intake.info_archive.store_info`` / ``search_info`` for SHA-256 info persistence & read-back
- ``intake.archive_batch.archive_batch`` / ``resume_archive`` / ``_infer_media_kind`` for copy,
  read-back SHA-256, media-type inference, and atomic publish
- ``intake.asset_library_index.load_index`` to avoid re-archiving or renaming already-archived assets
- ``media_ops.rename_media_file`` naming & sequence allocation helpers
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue


_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
_REPO_ROOT_DIR = str(_Path(__file__).resolve().parents[2])
for _dir in (_REPO_ROOT_DIR, _SCRIPTS_ROOT_DIR):
    if _dir not in _sys.path:
        _sys.path.insert(0, _dir)

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from intake import (
    archive_batch,
    asset_library_index,
    footage_tiers,
    info_archive,
    phone_film,
    phone_originals,
    phone_pack,
    photo_judgment,
    photos_album_pull,
    photos_triage,
    photos_viewing,
)
from media import file_sha256, stable_json_hash
from media_ops import rename_media_file
from runtime_paths import local_media_root


_UTC8 = timezone(timedelta(hours=8))
_INFO_DICT_FIELDS: tuple[tuple[str, str], ...] = (
    ("text", "文字"),
    ("numbers", "号码"),
    ("address", "地址"),
)
_PAIRED_VIDEO_TYPES = frozenset({"pairedVideo", "fullSizePairedVideo"})
_PRIMARY_SINGLE_ORDER = ("video", "photo", "fullSizeVideo", "fullSizePhoto")
_RECEIPT_SAFE_TIER: Mapping[str, str] = {
    footage_tiers.TIER_BEST: "good",
    footage_tiers.TIER_MAYBE: "keep",
    footage_tiers.TIER_CUT: "cut",
}
INFO_INCOMPLETE_REASON = "信息没抄全，先留着"


def _receipt_safe_tier(tier: str) -> str:
    """Avoid writing Photos album names (特别好/建议删) into phone-sync receipts."""
    return _RECEIPT_SAFE_TIER.get(tier, tier)


def _media_type_for_path(path: Path) -> str:
    """Infer archive_batch scan media_type via archive_batch._infer_media_kind."""
    kind = archive_batch._infer_media_kind(path)
    if kind == "video":
        return "video"
    if kind == "photo":
        return "image"
    return "file"


def _is_redacted_only_line(line: str) -> bool:
    text = line.strip()
    return (
        not text
        or text == "没有抄录"
        or text.endswith("：没有抄录")
        or text.endswith(":没有抄录")
    )


def _has_real_info_lines(cleaned_lines: Sequence[str]) -> bool:
    return any(isinstance(line, str) and not _is_redacted_only_line(line) for line in cleaned_lines)


def _load_pull_ledgers(
    root: Path,
    *,
    originals_media_root: Path | None = None,
    originals_state_dir: Path | None = None,
    volume_probe_fn: phone_originals.VolumeProbeFn | None = None,
) -> tuple[list[tuple[Path, JsonRecord]], str | None]:
    """Load local media_root and optional external-disk pull ledgers (BE-11)."""
    candidates: list[Path] = [root]
    ext_root: Path | None = None
    if originals_media_root is not None:
        ext_root = Path(originals_media_root).expanduser().resolve()
    elif originals_state_dir is not None:
        cfg, cfg_err = phone_originals._load_target_config(Path(originals_state_dir))
        if cfg_err == "target_not_configured":
            cfg = None
        elif cfg_err is not None:
            return [], cfg_err
        if cfg is not None:
            verified_root, vol_err = phone_originals.verify_target_volume(
                cfg, volume_probe_fn=volume_probe_fn
            )
            if vol_err is None and verified_root is not None:
                ext_root = verified_root
    if ext_root is not None and ext_root != root:
        candidates.append(ext_root)

    ledgers: list[tuple[Path, JsonRecord]] = []
    for base in candidates:
        ledger_path = base / ".desk-state" / "photos-album-pull.json"
        if not ledger_path.exists() and not ledger_path.is_symlink():
            continue
        ledger, err = photos_album_pull._load_ledger(ledger_path, base)
        if err is not None or ledger is None:
            return [], err or "ledger_unreadable"
        ledgers.append((base, ledger))
    return ledgers, None


def _file_spec_from_ledger_row(base: Path, frow: Mapping[str, JsonValue]) -> dict[str, Any] | None:
    rel = frow.get("relativePath")
    sha = frow.get("sha256")
    rtype = str(frow.get("resourceType") or "")
    if not isinstance(rel, str) or not isinstance(sha, str):
        return None
    cand = base / rel
    if cand.is_symlink() or not cand.is_file():
        return None
    return {
        "sha256": sha.strip().lower(),
        "source_path": cand,
        "original_filename": str(frow.get("originalFilename") or cand.name),
        "resource_type": rtype,
    }


def _find_pulled_originals(
    lid: str,
    mod_date: str | None,
    ledgers: Sequence[tuple[Path, JsonRecord]],
    *,
    is_live_photo: bool = False,
) -> list[dict[str, Any]] | None:
    """Return all required pulled files for one iCloud asset, or None if not fully arrived.

    For Live Photos, both the still photo and its pairedVideo must exist on disk; if either
    half is missing, returns None so the whole item stays pending ('原件还没到') rather than
    archiving only one half.
    """
    key = photos_album_pull._ledger_key(lid, mod_date)
    for base, ledger in ledgers:
        entry = (ledger.get("entries") or {}).get(key)
        if not isinstance(entry, Mapping):
            continue
        raw_files = [f for f in (entry.get("files") or ()) if isinstance(f, Mapping)]
        if not raw_files:
            continue
        has_paired = any(str(f.get("resourceType") or "") in _PAIRED_VIDEO_TYPES for f in raw_files)
        treat_as_live = bool(is_live_photo or has_paired)

        by_type: dict[str, dict[str, Any]] = {}
        fallback_specs: list[dict[str, Any]] = []
        for frow in raw_files:
            spec = _file_spec_from_ledger_row(base, frow)
            if spec is None:
                continue
            rtype = spec["resource_type"]
            if rtype and rtype not in by_type:
                by_type[rtype] = spec
            fallback_specs.append(spec)

        if treat_as_live:
            if "photo" in by_type and "pairedVideo" in by_type:
                return [by_type["photo"], by_type["pairedVideo"]]
            if "fullSizePhoto" in by_type and "fullSizePairedVideo" in by_type:
                return [by_type["fullSizePhoto"], by_type["fullSizePairedVideo"]]
            # Half-pair on disk -> incomplete; never split a Live Photo.
            continue

        for preferred in _PRIMARY_SINGLE_ORDER:
            if preferred in by_type:
                return [by_type[preferred]]
        if fallback_specs:
            return [fallback_specs[0]]
    return None


def _has_newly_arrived_originals(
    pending_originals: Sequence[Mapping[str, JsonValue]],
    *,
    items_by_item_id: Mapping[str, Mapping[str, JsonValue]],
    batch_items_by_lid: Mapping[str, Mapping[str, JsonValue]],
    root: Path,
    originals_media_root: Path | None = None,
    originals_state_dir: Path | None = None,
    volume_probe_fn: phone_originals.VolumeProbeFn | None = None,
) -> bool:
    if not pending_originals:
        return False
    ledgers, err = _load_pull_ledgers(
        root,
        originals_media_root=originals_media_root,
        originals_state_dir=originals_state_dir,
        volume_probe_fn=volume_probe_fn,
    )
    if err is not None or not ledgers:
        return False
    for row in pending_originals:
        iid = row.get("itemId")
        if not isinstance(iid, str):
            continue
        mapped = items_by_item_id.get(iid)
        if not isinstance(mapped, Mapping):
            continue
        lid = mapped.get("localIdentifier")
        if not isinstance(lid, str):
            continue
        batch_item = batch_items_by_lid.get(lid) or {}
        mod_raw = batch_item.get("modificationDate")
        mod_date = mod_raw if isinstance(mod_raw, str) else None
        is_live = bool(batch_item.get("isLivePhoto", False))
        if _find_pulled_originals(lid, mod_date, ledgers, is_live_photo=is_live) is not None:
            return True
    return False


def _extract_raw_info_lines(batch_item: Mapping[str, JsonValue]) -> list[str]:
    info = batch_item.get("info")
    if isinstance(info, list):
        return [x.strip() for x in info if isinstance(x, str) and x.strip()]
    if not isinstance(info, Mapping):
        return []
    lines: list[str] = []
    for key, label in _INFO_DICT_FIELDS:
        values = info.get(key)
        seq = values if isinstance(values, list) else [values]
        for value in seq:
            if isinstance(value, str) and value.strip():
                lines.append(f"{label}：{value.strip()}")
    return lines


def _resolve_folder_source_path(
    batch_item: Mapping[str, JsonValue],
    expected_sha: str,
) -> tuple[Path | None, str | None]:
    raw_paths = batch_item.get("sourcePaths")
    if not isinstance(raw_paths, list) or not raw_paths:
        return None, "source_missing"
    saw_changed = False
    saw_unreadable = False
    for raw in raw_paths:
        if not isinstance(raw, str) or not raw.strip():
            continue
        cand = Path(raw)
        if cand.is_symlink():
            saw_unreadable = True
            continue
        if not cand.exists():
            continue
        if not cand.is_file():
            saw_unreadable = True
            continue
        try:
            actual = file_sha256(cand)
        except OSError as exc:
            if photos_album_pull.is_disk_disconnected_error(exc):
                return None, "disk_disconnected"
            saw_unreadable = True
            continue
        if actual == expected_sha:
            return cand, None
        saw_changed = True
    if saw_changed:
        return None, "file_corrupted"
    if saw_unreadable:
        return None, "source_unreadable"
    return None, "source_missing"


def _resolve_naming_fields(
    judgment: Mapping[str, JsonValue],
    batch_item: Mapping[str, JsonValue],
) -> dict[str, Any]:
    """Merge naming fields with strict human priority (including explicit None clears)."""
    human = judgment.get("humanNaming")
    human_map = human if isinstance(human, Mapping) else {}
    info = batch_item.get("info")
    info_map = info if isinstance(info, Mapping) else {}

    # Date
    if "date" in human_map:
        raw_hdate = human_map["date"]
        date_digits = "" if raw_hdate is None else rename_media_file._normalize_date_digits(raw_hdate)
        date_iso = f"{date_digits[:4]}-{date_digits[4:6]}-{date_digits[6:8]}" if len(date_digits) == 8 else ""
    else:
        dt = photos_triage._parse_datetime(batch_item.get("creationDate"))
        if dt is not None:
            local_dt = dt.astimezone(_UTC8)
            date_digits = local_dt.strftime("%Y%m%d")
            date_iso = local_dt.date().isoformat()
        else:
            date_digits = ""
            date_iso = ""

    # Place
    if "place" in human_map:
        raw_place = "" if human_map["place"] is None else str(human_map["place"])
        place_part = rename_media_file._part(raw_place)
    else:
        raw_place = str(
            judgment.get("place")
            or batch_item.get("place")
            or info_map.get("place")
            or ""
        )
        cleaned_place = photos_viewing._clean_place_name(raw_place) or raw_place
        place_part = rename_media_file._part(cleaned_place)

    # Event
    if "event" in human_map:
        raw_event = "" if human_map["event"] is None else str(human_map["event"])
        event_part = rename_media_file._part(raw_event)
    else:
        raw_event = str(judgment.get("event") or info_map.get("event") or "")
        event_part = rename_media_file._event_part(raw_event)

    # Picture
    if "picture" in human_map:
        raw_pic = "" if human_map["picture"] is None else str(human_map["picture"])
        picture_part = rename_media_file._part(raw_pic)
    else:
        raw_pic = str(judgment.get("picture") or batch_item.get("picture") or "")
        picture_part = rename_media_file._part(raw_pic)

    # Manual sequence
    manual_seq = (
        rename_media_file._normalize_seq_int(human_map["seq"])
        if "seq" in human_map
        else None
    )

    return {
        "date_digits": date_digits,
        "date_iso": date_iso,
        "place": place_part,
        "event": event_part,
        "picture": picture_part,
        "manual_seq": manual_seq,
    }


def _load_existing_index_state(
    index_path: Path,
) -> tuple[list[str], dict[str, JsonRecord], str | None]:
    """Read existing Studio asset library index strictly (BE-11)."""
    if index_path.is_symlink():
        return [], {}, "index_unreadable"
    if not index_path.exists():
        return [], {}, None
    try:
        index = asset_library_index.load_index(index_path)
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError):
        return [], {}, "index_unreadable"

    existing_names: list[str] = []
    archived_by_sha: dict[str, JsonRecord] = {}
    for asset in index.get("assets") or ():
        if not isinstance(asset, Mapping):
            continue
        rel = asset.get("source_relative_path")
        if isinstance(rel, str) and rel:
            existing_names.append(rel)
        verified_loc = False
        for ver in asset.get("versions") or ():
            if not isinstance(ver, Mapping):
                continue
            for loc in ver.get("locations") or ():
                if not isinstance(loc, Mapping):
                    continue
                lpath = loc.get("path")
                if isinstance(lpath, str) and lpath:
                    existing_names.append(lpath)
                if loc.get("verified") is True:
                    verified_loc = True
        if verified_loc:
            for key in ("sha256", "source_sha256"):
                val = asset.get(key)
                if isinstance(val, str) and len(val.strip()) == 64:
                    archived_by_sha[val.strip().lower()] = dict(asset)
    return existing_names, archived_by_sha, None


def _build_archive_app(
    *,
    archive_state_dir: Path,
    media_root: Path,
    plans_by_id: Mapping[str, JsonRecord],
    scans_by_id: Mapping[str, JsonRecord],
    location_id: str | None = None,
) -> SimpleNamespace:
    settings_dir = archive_state_dir / "settings"
    app = SimpleNamespace(
        store=SimpleNamespace(state_dir=archive_state_dir),
        asset_index_path=archive_state_dir / "asset-library" / asset_library_index.INDEX_NAME,
        settings_dir=settings_dir,
        media_root=media_root,
        plan_loader=lambda pid: plans_by_id.get(pid),
        scan_loader=lambda sid: scans_by_id.get(sid),
    )
    if location_id:
        from studio.settings.archive_location_config import (
            ArchiveLocationConfigStore,
            resolve_archive_location_path,
        )

        loc_store = ArchiveLocationConfigStore(settings_dir)
        app.archive_location_store = loc_store
        app.resolve_archive_location = lambda lid: resolve_archive_location_path(
            loc_store, lid, local_root=media_root
        )
    return app


def _merge_prior_batches(
    prior_state: Mapping[str, JsonValue] | None,
    new_batches: Sequence[JsonRecord],
) -> list[JsonRecord]:
    merged: list[JsonRecord] = []
    seen_ids: set[str] = set()
    if isinstance(prior_state, Mapping) and isinstance(prior_state.get("batches"), list):
        for row in prior_state["batches"]:
            if isinstance(row, Mapping):
                bid = str(row.get("batchId") or "")
                if bid and bid not in seen_ids:
                    seen_ids.add(bid)
                    merged.append(dict(row))
    for row in new_batches:
        bid = str(row.get("batchId") or "")
        if bid and bid not in seen_ids:
            seen_ids.add(bid)
            merged.append(dict(row))
        elif bid:
            for idx, existing in enumerate(merged):
                if existing.get("batchId") == bid:
                    merged[idx] = dict(row)
                    break
    return merged


def archive_phone_decision(
    *,
    batch_id: str,
    decision_id: str,
    triage_batch_id: str,
    mapped_decisions: Sequence[tuple[Mapping[str, JsonValue], Mapping[str, JsonValue]]],
    batch_doc: Mapping[str, JsonValue],
    media_root: str | Path | None = None,
    archive_state_dir: str | Path | None = None,
    target_root: Path | None = None,
    location_id: str | None = None,
    originals_media_root: Path | None = None,
    originals_state_dir: Path | None = None,
    volume_probe_fn: phone_originals.VolumeProbeFn | None = None,
    already_info_stored: bool = False,
    prior_archive_state: Mapping[str, JsonValue] | None = None,
    on_info_stored: Callable[[JsonRecord], None] | None = None,
    on_archive_progress: Callable[[JsonRecord], None] | None = None,
    now_fn: Callable[[], datetime] = photos_triage._now_local,
    _copy_hook: Callable[[str, Path], None] | None = None,
    _publish_hook: Callable[[Path, Path], None] | None = None,
    _disk_usage: Callable[[Path], Any] | None = None,
    _thumb_generator: Callable[[JsonRecord, Path, Path], bool] | None = None,
) -> JsonRecord:
    """Store info entries (read-back verified) and archive eligible items via archive_batch/resume_archive."""
    root = local_media_root(media_root)
    # Reuse Studio's canonical state_dir resolver so archived items land in Studio's asset index.
    state_dir = phone_film._resolve_state_dir(archive_state_dir)
    source_kind = photos_triage.batch_source_kind(batch_doc)
    is_folder = source_kind == photos_triage.SOURCE_KIND_FOLDER
    batch_items_by_lid = {
        str(it["localIdentifier"]): it
        for it in (batch_doc.get("items") or ())
        if isinstance(it, Mapping) and isinstance(it.get("localIdentifier"), str)
    }

    batch_dir = photos_triage._resolve_batch_dir(triage_batch_id, root)
    history = photos_triage._read_history(batch_dir, batch_doc) if batch_dir is not None and batch_dir.is_dir() else None
    if history is None:
        return {
            "ok": False,
            "stage": "infoStored",
            "code": "decisions_unreadable",
            "message": "本机判断记录损坏或不可读，已停止自动入库。",
            "archive": dict(prior_archive_state) if isinstance(prior_archive_state, Mapping) else {},
            "deletable": [],
        }

    ledgers: list[tuple[Path, JsonRecord]] = []
    if not is_folder:
        ledgers, ledger_err = _load_pull_ledgers(
            root,
            originals_media_root=originals_media_root,
            originals_state_dir=originals_state_dir,
            volume_probe_fn=volume_probe_fn,
        )
        if ledger_err is not None:
            return {
                "ok": False,
                "stage": "infoStored",
                "code": ledger_err,
                "message": "外接盘已取台账损坏或不可读，已停止自动入库。",
                "archive": dict(prior_archive_state) if isinstance(prior_archive_state, Mapping) else {},
                "deletable": [],
            }

    # 1. Resolve local originals for folder batches and pulled iCloud items (Live Photos kept paired).
    resolved_rows: list[dict[str, Any]] = []
    pending_originals: list[dict[str, str]] = []
    for dec_item, mapped in mapped_decisions:
        iid = str(dec_item["itemId"])
        lid = str(mapped["localIdentifier"])
        batch_item = batch_items_by_lid.get(lid)
        if batch_item is None:
            return {
                "ok": False,
                "stage": "infoStored",
                "code": "batch_unreadable",
                "message": "本机分档批次缺少对应条目，已停止自动入库。",
                "archive": dict(prior_archive_state) if isinstance(prior_archive_state, Mapping) else {},
                "deletable": [],
            }

        if is_folder:
            sha = photo_judgment.folder_sha256(lid)
            if sha is None:
                return {
                    "ok": False,
                    "stage": "infoStored",
                    "code": "batch_unreadable",
                    "message": "文件夹条目指纹无效，已停止自动入库。",
                    "archive": dict(prior_archive_state) if isinstance(prior_archive_state, Mapping) else {},
                    "deletable": [],
                }
            resolved_rows.append({
                "itemId": iid,
                "localIdentifier": lid,
                "sha256": sha,
                "batch_item": batch_item,
                "files": [
                    {
                        "sha256": sha,
                        "source_path": None,  # verified when needed for archive
                        "original_filename": None,
                        "resource_type": "photo",
                    }
                ],
            })
        else:
            mod_raw = batch_item.get("modificationDate")
            mod_date = mod_raw if isinstance(mod_raw, str) else None
            is_live = bool(batch_item.get("isLivePhoto", False))
            pulled_files = _find_pulled_originals(lid, mod_date, ledgers, is_live_photo=is_live)
            if pulled_files is None:
                human_row = history.latest.get(lid)
                preview_judgment = photo_judgment._build_judgment_record(
                    batch_doc, batch_item, human_row, "0" * 64
                )
                p_tier = (preview_judgment or {}).get("tier")
                p_tier4 = (preview_judgment or {}).get("tier4") or ""
                p_dest = (preview_judgment or {}).get("dest") or "photo"
                p_is_cut = (p_tier == footage_tiers.TIER_CUT) or (p_tier4 == photos_triage.TIER4_CUT)
                if (not p_is_cut and p_dest != "ask") or p_dest in ("info_del", "info_keep"):
                    pending_originals.append({"itemId": iid, "reason": "原件还没到"})
                continue
            resolved_rows.append({
                "itemId": iid,
                "localIdentifier": lid,
                "sha256": pulled_files[0]["sha256"],
                "batch_item": batch_item,
                "files": pulled_files,
            })

    # 2. Load authoritative judgments from photo_judgment.load_judgments (with fallback for external-pulled iCloud).
    resolved_shas = [row["sha256"] for row in resolved_rows]
    judgments_bundle = (
        photo_judgment.load_judgments(root, sha256s=resolved_shas)
        if resolved_shas
        else {"bySha256": {}}
    )
    judgments_by_sha = judgments_bundle.get("bySha256") or {}

    info_records: list[JsonRecord] = []
    info_shas_needed: list[str] = []
    info_incomplete_rows: list[JsonRecord] = []

    for row in resolved_rows:
        sha = row["sha256"]
        lid = row["localIdentifier"]
        batch_item = row["batch_item"]
        judgment = judgments_by_sha.get(sha)
        if judgment is None:
            built = photo_judgment._build_judgment_record(
                batch_doc, batch_item, history.latest.get(lid), sha
            )
            if built is not None and lid in history.naming:
                built["humanNaming"] = dict(history.naming[lid])
            judgment = built
        if judgment is None:
            return {
                "ok": False,
                "stage": "infoStored",
                "code": "decisions_unreadable",
                "message": "无法读取照片判断记录，已停止自动入库。",
                "archive": dict(prior_archive_state) if isinstance(prior_archive_state, Mapping) else {},
                "deletable": [],
            }

        tier = str(judgment.get("tier") or "")
        tier4 = str(judgment.get("tier4") or "")
        effective_tier = tier4 or tier or "可能有用"
        dest = str(judgment.get("dest") or "photo")
        is_cut = (tier == footage_tiers.TIER_CUT) or (tier4 == photos_triage.TIER4_CUT)
        is_ask = dest == "ask"
        is_info_dest = dest in ("info_del", "info_keep")
        raw_lines = _extract_raw_info_lines(batch_item)
        cleaned_lines = phone_pack.clean_info(raw_lines, [lid])
        # Req 4: truncated (regardless of remaining lines), empty, or redacted-only ('没有抄录') is incomplete.
        info_truncated = bool(batch_item.get("infoTruncated"))
        has_real_info = _has_real_info_lines(cleaned_lines)
        info_incomplete = is_info_dest and (info_truncated or not has_real_info)
        naming = _resolve_naming_fields(judgment, batch_item)

        row.update({
            "judgment": judgment,
            "tier": tier,
            "tier4": tier4,
            "effective_tier": effective_tier,
            "dest": dest,
            "is_cut": is_cut,
            "is_ask": is_ask,
            "is_info_dest": is_info_dest,
            "info_truncated": info_truncated,
            "info_incomplete": info_incomplete,
            "naming": naming,
        })

        if info_incomplete:
            info_incomplete_rows.append({"itemId": row["itemId"], "reason": INFO_INCOMPLETE_REASON})
        elif (is_info_dest or has_real_info) and not info_truncated and has_real_info:
            info_shas_needed.append(sha)
            info_records.append({
                "sha256": sha,
                "items": raw_lines,
                "place": naming["place"],
                "event": naming["event"],
                "picture": naming["picture"],
                "shotDate": naming["date_iso"],
                "dest": dest,
                "sourceBatch": triage_batch_id,
                "forbiddenIds": [lid],
            })

    # 3. Stage: Store info and verify read-back BEFORE archiving or building deletable list.
    prior_info_counts = (
        prior_archive_state if isinstance(prior_archive_state, Mapping) else {}
    )
    info_stored_count = int(prior_info_counts.get("infoStoredCount") or 0)
    info_updated_count = int(prior_info_counts.get("infoUpdatedCount") or 0)
    info_unchanged_count = int(prior_info_counts.get("infoUnchangedCount") or 0)
    verified_info_shas: set[str] = set()

    need_write_info = not already_info_stored
    if already_info_stored and info_shas_needed:
        rb_check = info_archive.search_info("", media_root=root)
        if not rb_check.get("ok"):
            return {
                "ok": False,
                "stage": "infoStored",
                "code": str(rb_check.get("code") or "info_archive_unreadable"),
                "message": str(rb_check.get("message") or "信息库读不到，已停止。"),
                "archive": dict(prior_info_counts),
                "deletable": [],
            }
        present_shas = {str(e["sha256"]) for e in rb_check["entries"]}
        if set(info_shas_needed).issubset(present_shas):
            verified_info_shas.update(info_shas_needed)
        else:
            need_write_info = True

    if need_write_info:
        if info_records:
            info_res = info_archive.store_info(
                info_records,
                media_root=root,
                now_fn=now_fn,
            )
            if not info_res.get("ok"):
                return {
                    "ok": False,
                    "stage": "infoStored",
                    "code": str(info_res.get("code") or "info_archive_write_failed"),
                    "message": str(info_res.get("message") or "信息保存失败，已停止。"),
                    "archive": {
                        "infoStoredCount": 0,
                        "infoUpdatedCount": 0,
                        "infoUnchangedCount": 0,
                        "infoIncompleteCount": len(info_incomplete_rows),
                        "verifiedInfoSha256s": [],
                        "archivedCount": 0,
                        "alreadyArchivedCount": 0,
                        "batches": _merge_prior_batches(prior_archive_state, []),
                        "pendingBatchIds": [],
                        "skippedAsk": [],
                        "pendingOriginals": list(pending_originals),
                        "infoIncomplete": list(info_incomplete_rows),
                        "deletable": [],
                    },
                    "deletable": [],
                }
            info_stored_count = int(info_res.get("storedCount") or 0)
            info_updated_count = int(info_res.get("updatedCount") or 0)
            info_unchanged_count = int(info_res.get("unchangedCount") or 0)
            verified_info_shas = set(str(s) for s in info_res.get("verifiedSha256s") or ())
        info_snapshot: JsonRecord = {
            "infoStoredCount": info_stored_count,
            "infoUpdatedCount": info_updated_count,
            "infoUnchangedCount": info_unchanged_count,
            "infoIncompleteCount": len(info_incomplete_rows),
            "verifiedInfoSha256s": sorted(verified_info_shas),
            "archivedCount": int(prior_info_counts.get("archivedCount") or 0),
            "alreadyArchivedCount": int(prior_info_counts.get("alreadyArchivedCount") or 0),
            "batches": _merge_prior_batches(prior_archive_state, []),
            "pendingBatchIds": list(prior_info_counts.get("pendingBatchIds") or []),
            "skippedAsk": [],
            "pendingOriginals": list(pending_originals),
            "infoIncomplete": list(info_incomplete_rows),
            "deletable": [],
        }
        if on_info_stored is not None:
            on_info_stored(info_snapshot)

    # 4. Build deletable list (info_del/info_keep ONLY if verified stored & complete; never touches files).
    deletable: list[JsonRecord] = []
    skipped_ask: list[JsonRecord] = []
    archivable_candidates: list[dict[str, Any]] = []

    for row in resolved_rows:
        if row["is_cut"]:
            sha = row["sha256"]
            info_ok = (sha in verified_info_shas) and not row["info_incomplete"] and not row["info_truncated"]
            if row["is_info_dest"] and not info_ok:
                continue
            raw_fname = row["files"][0].get("original_filename")
            if not raw_fname and is_folder:
                raw_paths = row["batch_item"].get("sourcePaths") or []
                if raw_paths and isinstance(raw_paths[0], str):
                    raw_fname = Path(raw_paths[0]).name
            deletable.append({
                "itemId": row["itemId"],
                "sha256": sha,
                "filename": Path(str(raw_fname or "photo.jpg")).name,
                "tier": _receipt_safe_tier(row["effective_tier"]),
                "dest": row["dest"],
                "infoStored": info_ok,
            })
        elif row["is_ask"]:
            skipped_ask.append({
                "itemId": row["itemId"],
                "dest": "ask",
                "reason": "去处是问你，先不归档",
            })
        else:
            archivable_candidates.append(row)

    def _make_archive_state(
        *,
        batches: list[JsonRecord],
        pending_batch_ids: list[str],
        already_archived_count: int,
    ) -> JsonRecord:
        archived_total = sum(len(b.get("items") or ()) for b in batches)
        return {
            "infoStoredCount": info_stored_count,
            "infoUpdatedCount": info_updated_count,
            "infoUnchangedCount": info_unchanged_count,
            "infoIncompleteCount": len(info_incomplete_rows),
            "verifiedInfoSha256s": sorted(verified_info_shas),
            "archivedCount": archived_total,
            "alreadyArchivedCount": already_archived_count,
            "batches": batches,
            "pendingBatchIds": list(pending_batch_ids),
            "skippedAsk": list(skipped_ask),
            "pendingOriginals": list(pending_originals),
            "infoIncomplete": list(info_incomplete_rows),
            "deletable": list(deletable),
        }

    # 5. Load Studio's asset index to avoid re-archiving or colliding with existing names.
    index_path = state_dir / "asset-library" / asset_library_index.INDEX_NAME
    existing_names, archived_by_sha, idx_err = _load_existing_index_state(index_path)
    if idx_err is not None:
        return {
            "ok": False,
            "stage": "archived",
            "code": idx_err,
            "message": "本机素材索引损坏或不可读，已停止归档。",
            "archive": _make_archive_state(
                batches=_merge_prior_batches(prior_archive_state, []),
                pending_batch_ids=[],
                already_archived_count=0,
            ),
            "deletable": deletable,
        }

    # Track SHAs already archived by THIS decision's own prior batches (for resume / backfill).
    own_archived_shas: set[str] = set()
    if isinstance(prior_archive_state, Mapping) and isinstance(prior_archive_state.get("batches"), list):
        for brow in prior_archive_state["batches"]:
            if isinstance(brow, Mapping):
                for it in brow.get("items") or ():
                    if not isinstance(it, Mapping):
                        continue
                    if isinstance(it.get("sha256"), str):
                        own_archived_shas.add(it["sha256"].lower())
                    for fsha in it.get("fileShas") or ():
                        if isinstance(fsha, str):
                            own_archived_shas.add(fsha.lower())

    already_archived_count = 0
    to_archive: list[dict[str, Any]] = []
    seen_arch_shas: set[str] = set()

    for row in archivable_candidates:
        row_shas = [str(f["sha256"]) for f in row["files"]]
        primary_sha = row_shas[0]
        if primary_sha in seen_arch_shas:
            continue
        seen_arch_shas.add(primary_sha)
        if all(s in own_archived_shas for s in row_shas):
            continue
        if all(s in archived_by_sha for s in row_shas) and not any(s in own_archived_shas for s in row_shas):
            already_archived_count += 1
            continue

        # Verify EVERY source file exists and matches expected SHA-256 before planning/archiving.
        if is_folder:
            src_path, src_err = _resolve_folder_source_path(row["batch_item"], primary_sha)
            if src_err is not None or src_path is None:
                return {
                    "ok": False,
                    "stage": "archived",
                    "code": src_err or "source_missing",
                    "message": "原件内容变化或找不到，已停在当前步骤。",
                    "archive": _make_archive_state(
                        batches=_merge_prior_batches(prior_archive_state, []),
                        pending_batch_ids=[],
                        already_archived_count=already_archived_count,
                    ),
                    "deletable": deletable,
                }
            row["files"][0]["source_path"] = src_path
            row["files"][0]["original_filename"] = src_path.name
        else:
            for fspec in row["files"]:
                src_path = fspec["source_path"]
                if src_path is None or src_path.is_symlink() or not src_path.is_file():
                    return {
                        "ok": False,
                        "stage": "archived",
                        "code": "source_missing",
                        "message": "找不到已拉取的原件，已停在当前步骤。",
                        "archive": _make_archive_state(
                            batches=_merge_prior_batches(prior_archive_state, []),
                            pending_batch_ids=[],
                            already_archived_count=already_archived_count,
                        ),
                        "deletable": deletable,
                    }
                try:
                    actual_sha = file_sha256(src_path)
                except OSError as exc:
                    code = "disk_disconnected" if photos_album_pull.is_disk_disconnected_error(exc) else "source_unreadable"
                    return {
                        "ok": False,
                        "stage": "archived",
                        "code": code,
                        "message": "原件暂时读不到，已停在当前步骤。",
                        "archive": _make_archive_state(
                            batches=_merge_prior_batches(prior_archive_state, []),
                            pending_batch_ids=[],
                            already_archived_count=already_archived_count,
                        ),
                        "deletable": deletable,
                    }
                if actual_sha != fspec["sha256"]:
                    return {
                        "ok": False,
                        "stage": "archived",
                        "code": "file_corrupted",
                        "message": "原件内容和台账记录不一致，已停在当前步骤。",
                        "archive": _make_archive_state(
                            batches=_merge_prior_batches(prior_archive_state, []),
                            pending_batch_ids=[],
                            already_archived_count=already_archived_count,
                        ),
                        "deletable": deletable,
                    }
        to_archive.append(row)

    if not to_archive:
        final_batches = _merge_prior_batches(prior_archive_state, [])
        return {
            "ok": True,
            "stage": "archived",
            "code": "ok",
            "message": "自动入库已完成。",
            "archive": _make_archive_state(
                batches=final_batches,
                pending_batch_ids=[],
                already_archived_count=already_archived_count,
            ),
            "deletable": deletable,
        }

    # 6. Allocate archive directories and deterministic filenames (human naming & seq priority; Live pairs share stem).
    counts = rename_media_file._numbering(existing_names)
    occupied = rename_media_file._occupied_numbers(existing_names)
    reserved_manual: dict[tuple[str, bool], set[int]] = {}

    row_bases: list[tuple[str, str, str]] = []
    for row in to_archive:
        nm = row["naming"]
        day = nm["date_digits"]
        folder = "_".join(filter(None, (day, nm["place"], nm["event"])))
        year = day[:4] if len(day) >= 4 else "未定年份"
        directory = "/".join(filter(None, (year, folder))) if folder else ""
        base = "_".join(filter(None, (folder, nm["picture"])))
        if not base:
            fallback_stem = rename_media_file._part(Path(str(row["files"][0]["original_filename"] or "photo")).stem)
            base = fallback_stem or "未命名"
        row_bases.append((folder, directory, base))

    manual_assigned: dict[int, int] = {}
    for idx, row in enumerate(to_archive):
        req = row["naming"]["manual_seq"]
        if req is None:
            continue
        _, _, base = row_bases[idx]
        key = (base.casefold(), False)
        taken = occupied.setdefault(key, set())
        chosen = req
        while chosen in taken:
            chosen += 1
        taken.add(chosen)
        reserved_manual.setdefault(key, set()).add(chosen)
        manual_assigned[idx] = chosen

    groups_order: list[str] = []
    groups_rows: dict[str, list[dict[str, Any]]] = {}
    for idx, row in enumerate(to_archive):
        _folder, directory, base = row_bases[idx]
        if idx in manual_assigned:
            stem = f"{base}_{manual_assigned[idx]:02d}"
        else:
            stem = rename_media_file._allocate(counts, base, reserved=reserved_manual)
        row["archive_directory"] = directory
        for fspec in row["files"]:
            default_ext = ".mov" if fspec["resource_type"] in _PAIRED_VIDEO_TYPES else ".jpg"
            ext = (Path(fspec["source_path"]).suffix or default_ext).lower()
            fspec["planned_name"] = f"{stem}{ext}"
            fspec["asset_id"] = f"phone_{fspec['sha256'][:16]}"
            fspec["media_type"] = _media_type_for_path(Path(fspec["source_path"]))
        if directory not in groups_rows:
            groups_order.append(directory)
            groups_rows[directory] = []
        groups_rows[directory].append(row)

    # 7. Build in-memory plans/scans and invoke archive_batch.archive_batch / resume_archive.
    plans_by_id: dict[str, JsonRecord] = {}
    scans_by_id: dict[str, JsonRecord] = {}
    group_specs: list[dict[str, Any]] = []

    for g_idx, directory in enumerate(groups_order, start=1):
        g_rows = groups_rows[directory]
        members: list[str] = []
        scan_items: list[JsonRecord] = []
        plan_names: list[JsonRecord] = []
        seen_member_ids: set[str] = set()

        for r in g_rows:
            nm = r["naming"]
            j = r["judgment"]
            tier_by = (
                photo_judgment.TIER_BY_HUMAN
                if j.get("decidedBy") == photo_judgment.DECIDED_BY_HUMAN
                else photo_judgment.TIER_BY_JUDGE
            )
            for fspec in r["files"]:
                aid = fspec["asset_id"]
                if aid in seen_member_ids:
                    continue
                seen_member_ids.add(aid)
                members.append(aid)
                src_path: Path = fspec["source_path"]
                fsize = src_path.stat().st_size
                scan_items.append({
                    "assetId": aid,
                    "media_id": aid,
                    "filename": fspec["original_filename"],
                    "relative_path": fspec["original_filename"],
                    "absolute_path": str(src_path),
                    "media_type": fspec["media_type"],
                    "sha256": fspec["sha256"],
                    "size": fsize,
                    "captured_local": str(r["batch_item"].get("creationDate") or nm["date_iso"] or ""),
                })
                plan_names.append({
                    "assetId": aid,
                    "original": fspec["original_filename"],
                    "name": fspec["planned_name"],
                    "directory": directory,
                    "directoryOnly": False,
                    "date": nm["date_iso"],
                    "place": nm["place"],
                    "event": nm["event"],
                    "scene": "",
                    "sha256": fspec["sha256"],
                    "tier": r["effective_tier"],
                    "tierBy": tier_by,
                    "tierReason": str(j.get("tierReason") or ""),
                    "picture": nm["picture"],
                    "judgePromptVersion": str(j.get("promptVersion") or ""),
                    "tags": [],
                    "note": "",
                })

        plan_id = stable_json_hash(["phone-archive-plan-v1", batch_id, decision_id, directory, members])
        scan_id = stable_json_hash(["phone-archive-scan-v1", batch_id, decision_id, directory, members])
        group_place = next((r["naming"]["place"] for r in g_rows if r["naming"]["place"]), "")
        scans_by_id[scan_id] = {"manifest_version": 1, "items": scan_items}
        plans_by_id[plan_id] = {
            "planId": plan_id,
            "scanId": scan_id,
            "revision": 1,
            "members": members,
            "names": plan_names,
            "place": group_place,
            "scene": "",
            "note": "",
            "facts": {},
            "story": {},
            "fit": {},
        }
        expected_batch_id = archive_batch._make_batch_id(plan_id, 1, members, True)
        group_specs.append({
            "group_idx": g_idx,
            "plan_id": plan_id,
            "members": members,
            "place": group_place,
            "expected_batch_id": expected_batch_id,
            "rows": g_rows,
        })

    app = _build_archive_app(
        archive_state_dir=state_dir,
        media_root=root,
        plans_by_id=plans_by_id,
        scans_by_id=scans_by_id,
        location_id=location_id,
    )

    completed_batches = _merge_prior_batches(prior_archive_state, [])
    pending_batch_ids = [spec["expected_batch_id"] for spec in group_specs]

    for spec in group_specs:
        expected_bid = spec["expected_batch_id"]
        if on_archive_progress is not None:
            on_archive_progress(
                _make_archive_state(
                    batches=completed_batches,
                    pending_batch_ids=pending_batch_ids,
                    already_archived_count=already_archived_count,
                )
            )
        journal_file = archive_batch._journal_path(app, expected_bid)
        try:
            if journal_file.exists():
                arch_res = archive_batch.resume_archive(
                    expected_bid,
                    app=app,
                    target_root=target_root,
                    local_root=root,
                    _copy_hook=_copy_hook,
                    _publish_hook=_publish_hook,
                    _disk_usage=_disk_usage,
                    _thumb_generator=_thumb_generator,
                )
            else:
                arch_res = archive_batch.archive_batch(
                    plan_id=spec["plan_id"],
                    batch_revision=1,
                    members=spec["members"],
                    app=app,
                    location_id=location_id,
                    key=f"phone-{batch_id}-{decision_id}-{spec['group_idx']}",
                    rename=True,
                    place=spec["place"] or None,
                    target_root=target_root,
                    local_root=root,
                    lock_wait_seconds=10.0,
                    _copy_hook=_copy_hook,
                    _publish_hook=_publish_hook,
                    _disk_usage=_disk_usage,
                    _thumb_generator=_thumb_generator,
                )
        except archive_batch.ArchiveBatchError as exc:
            return {
                "ok": False,
                "stage": "archived",
                "code": exc.code,
                "message": exc.message,
                "archive": _make_archive_state(
                    batches=completed_batches,
                    pending_batch_ids=pending_batch_ids,
                    already_archived_count=already_archived_count,
                ),
                "deletable": deletable,
            }

        batch_entry: JsonRecord = {
            "batchId": str(arch_res["batchId"]),
            "receiptId": str(arch_res["receiptId"]),
            "publishedDir": str(arch_res["publishedDir"]),
            "resumed": bool(arch_res.get("resumed", False)),
            "skippedExisting": list(arch_res.get("skippedExisting") or []),
            "items": [
                {
                    "itemId": r["itemId"],
                    "sha256": r["sha256"],
                    "fileShas": [f["sha256"] for f in r["files"]],
                    "archivedName": r["files"][0]["planned_name"],
                    **({"archivedNames": [f["planned_name"] for f in r["files"]]} if len(r["files"]) > 1 else {}),
                    "tier": _receipt_safe_tier(r["effective_tier"]),
                    "dest": r["dest"],
                }
                for r in spec["rows"]
            ],
        }
        completed_batches = _merge_prior_batches({"batches": completed_batches}, [batch_entry])
        pending_batch_ids = [bid for bid in pending_batch_ids if bid != expected_bid]

    return {
        "ok": True,
        "stage": "archived",
        "code": "ok",
        "message": "自动入库已完成。",
        "archive": _make_archive_state(
            batches=completed_batches,
            pending_batch_ids=[],
            already_archived_count=already_archived_count,
        ),
        "deletable": deletable,
    }


__all__ = [
    "INFO_INCOMPLETE_REASON",
    "archive_phone_decision",
]

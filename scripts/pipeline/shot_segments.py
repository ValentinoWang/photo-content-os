#!/usr/bin/env python3
"""Shared shot identity, workspace relocation, look planning, and segment indexing."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from typing import NotRequired, TypedDict

    class SegmentSummary(TypedDict):
        written: int
        skipped: list[dict[str, str]]
        segments: NotRequired[list[JsonRecord]]
        revision: NotRequired[int]


_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import hashlib
import math
import os
import stat
from copy import deepcopy
from pathlib import Path, PurePosixPath
from typing import Any

from constants import DEFAULT_CONFIG, DERIVED_DIR_NAMES
from intake import asset_library_index, project_usage
from media import cached_file_sha256

_EXCLUDED_DIR_NAMES = frozenset(DERIVED_DIR_NAMES) | {"ai-analysis", "raw-vault", ".git"}


def cached_sha256(resolved: Path, st: os.stat_result) -> str | None:
    del st
    try:
        return cached_file_sha256(resolved)
    except OSError:
        return None


def shot_id(identity: str, start_ms: int | None, end_ms: int | None) -> str:
    """Return a stable ``S`` + 10 hex char ID bound to media identity and segment range."""
    if not isinstance(identity, str) or not identity.strip():
        raise ValueError("identity must be a non-empty string")
    if (start_ms is None) != (end_ms is None):
        raise ValueError("start_ms and end_ms must both be None or both be integers")
    if start_ms is not None:
        if type(start_ms) is not int or type(end_ms) is not int or start_ms < 0 or end_ms <= start_ms:
            raise ValueError("invalid segment time range")
    payload = f"{identity}:{start_ms}:{end_ms}"
    return "S" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:10]


def _merge_ranges(raw_ranges: list[JsonRecord]) -> list[tuple[int, int]]:
    if not raw_ranges:
        return []
    pairs = sorted((int(r["startMs"]), int(r["endMs"])) for r in raw_ranges)
    merged: list[tuple[int, int]] = [pairs[0]]
    for start_ms, end_ms in pairs[1:]:
        prev_start, prev_end = merged[-1]
        if start_ms <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end_ms))
        else:
            merged.append((start_ms, end_ms))
    return merged


def _match_regular_file(
    root: Path,
    rel_path: str,
    *,
    expected_sha: str,
    expected_size: int | None,
) -> bool:
    current = root
    for part in PurePosixPath(rel_path).parts:
        current = current / part
        try:
            st = current.lstat()
        except OSError:
            return False
        if stat.S_ISLNK(st.st_mode):
            return False
    if not stat.S_ISREG(st.st_mode):
        return False
    resolved = current.resolve()
    if not resolved.is_relative_to(root):
        return False
    if expected_size is not None:
        return st.st_size == expected_size
    return cached_sha256(resolved, st) == expected_sha


def scan_workspace_files(
    root: Path,
    *,
    exclude_dir_names: frozenset[str] = _EXCLUDED_DIR_NAMES,
    exclude_dir_prefixes: tuple[str, ...] = (),
    exclude_file_suffixes: tuple[str, ...] = (),
) -> tuple[dict[int, list[tuple[str, Path, os.stat_result]]], list[tuple[str, Path, os.stat_result]]]:
    by_size: dict[int, list[tuple[str, Path, os.stat_result]]] = {}
    all_files: list[tuple[str, Path, os.stat_result]] = []
    for current, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(
            d for d in dirs
            if d not in exclude_dir_names
            and not d.startswith(".")
            and not (exclude_dir_prefixes and d.startswith(exclude_dir_prefixes))
        )
        names.sort()
        base = Path(current)
        for name in names:
            if name.startswith(".") or (exclude_file_suffixes and name.endswith(exclude_file_suffixes)):
                continue
            cand = base / name
            try:
                st = cand.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                continue
            resolved = cand.resolve()
            if not resolved.is_relative_to(root):
                continue
            rel = cand.relative_to(root).as_posix()
            entry = (rel, resolved, st)
            by_size.setdefault(st.st_size, []).append(entry)
            all_files.append(entry)
    return by_size, all_files


def used_inputs(workspace: Path) -> JsonRecord | None:
    """Resolve ``ai-analysis/material-usage.json`` items against ``workspace``.

    Returns ``None`` when no manifest exists, ``{"revision": int, "items": [...]}``
    when the manifest exists (including empty), and lets ``UsageUnreadable`` propagate.
    """
    exists, usage_doc = project_usage.load_material_usage(Path(workspace))
    if not exists:
        return None
    root = Path(workspace).resolve()
    scanned: (
        tuple[dict[int, list[tuple[str, Path, os.stat_result]]], list[tuple[str, Path, os.stat_result]]] | None
    ) = None

    items: list[dict[str, Any]] = []
    for entry in usage_doc["items"]:
        rel_path = entry["relPath"]
        expected_sha = entry["sha256"]
        expected_size = entry.get("size")
        merged_ranges = _merge_ranges(entry["ranges"])

        found_path: str | None = None
        if _match_regular_file(
            root,
            rel_path,
            expected_sha=expected_sha,
            expected_size=expected_size,
        ):
            found_path = rel_path
        else:
            if scanned is None:
                scanned = scan_workspace_files(root)
            by_size, all_files = scanned
            candidates = by_size.get(expected_size, ()) if expected_size is not None else all_files
            for cand_rel, cand_path, cand_st in candidates:
                actual_sha = cached_sha256(cand_path, cand_st)
                if actual_sha == expected_sha:
                    found_path = cand_rel
                    break

        items.append(
            {
                "assetId": entry["assetId"],
                "sha256": expected_sha,
                "path": found_path,
                "ranges": merged_ranges,
                "missing": found_path is None,
            }
        )
    return {"revision": int(usage_doc["revision"]), "items": items}


def relocate(document: JsonRecord, workspace: Path) -> tuple[JsonRecord, set[str]]:
    """Return a deep copy with asset-backed shot paths refreshed in memory only."""
    copied = deepcopy(document)
    usage = used_inputs(workspace)
    if usage is None:
        return copied, set()
    by_asset = {item["assetId"]: item for item in usage["items"]}
    missing_ids: set[str] = set()
    for shot in copied.get("shots") or []:
        if not isinstance(shot, dict):
            continue
        asset_id = shot.get("assetId")
        if not isinstance(asset_id, str) or not asset_id:
            continue
        item = by_asset.get(asset_id)
        if item is None or item["missing"] or not item["path"]:
            missing_ids.add(str(shot["id"]))
        else:
            shot["source_relative_path"] = item["path"]
    return copied, missing_ids


def look_plan(document: JsonRecord) -> JsonRecord:
    """Count remaining model calls and images needed for shot selection and hooks."""
    sheets = document.get("sheets") or []
    by_id = {
        row["id"]: row
        for row in (document.get("shots") or [])
        if isinstance(row, dict) and "id" in row
    }
    pending_sheets = 0
    frames = 0
    for sheet in sheets:
        ids = sheet.get("ids") or []
        if any(not (by_id.get(sid) or {}).get("model_decision") for sid in ids):
            pending_sheets += 1
            frames += 1 + len(sheet.get("detail_paths") or [])
    hooks = bool(sheets) and not bool(document.get("hook_candidates"))
    calls = pending_sheets + (1 if hooks else 0)
    if hooks:
        frames += len(sheets)
    return {
        "calls": calls,
        "frames": frames,
        "pendingSheets": pending_sheets,
        "hooks": hooks,
    }


def _to_ms(value: float | int | str | None) -> int | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    ms = int(round(float(value) * 1000))
    return ms if ms >= 0 else None


def _is_stable(shot: JsonRecord, shake_threshold: float | int | str | None) -> bool | None:
    shake = (shot.get("metrics") or {}).get("shake_high_frequency")
    if shake is None or isinstance(shake, bool) or not isinstance(shake, (int, float)) or not math.isfinite(shake):
        return None
    if (
        shake_threshold is None
        or isinstance(shake_threshold, bool)
        or not isinstance(shake_threshold, (int, float))
        or not math.isfinite(shake_threshold)
    ):
        return None
    return bool(shake <= shake_threshold)


def _segment_owner_matches(seg: JsonRecord, owner: str) -> bool:
    """Return True when ``seg`` is owned by ``owner`` and was not edited by a human."""
    if seg.get("by") == "human":
        return False
    stored_owner = seg.get("owner")
    if isinstance(stored_owner, str) and stored_owner:
        return stored_owner == owner
    if owner.startswith("shots:"):
        project_id = owner.split(":", 1)[1]
        return seg.get("by") == "ai" and seg.get("projectId") == project_id
    return seg.get("source") == owner


def _validate_segment_range(row: JsonRecord) -> tuple[int, int] | None:
    start_ms = row.get("startMs")
    end_ms = row.get("endMs")
    if type(start_ms) is not int or type(end_ms) is not int or start_ms < 0 or end_ms <= start_ms:
        return None
    return start_ms, end_ms


def _replace_version_segments(
    working: JsonRecord,
    asset_idx: int,
    ver_idx: int,
    new_segments: list[JsonRecord],
) -> JsonRecord:
    asset = working["assets"][asset_idx]
    updated_versions = deepcopy(asset["versions"])
    updated_versions[ver_idx]["segments"] = new_segments
    if ver_idx == len(updated_versions) - 1:
        payload = {**asset, "versions": updated_versions}
        updated, _ = asset_library_index.upsert_asset(working, payload)
        return updated
    updated_asset = {**asset, "versions": updated_versions}
    rows = [updated_asset if i == asset_idx else a for i, a in enumerate(working["assets"])]
    return deepcopy(asset_library_index._build_index(working, working["revision"] + 1, rows))


def _apply_owner_segments(
    old_segments: list[JsonRecord],
    rows: list[JsonRecord],
    *,
    clean_owner: str,
    is_shots_owner: bool,
    is_human_owner: bool,
) -> tuple[list[JsonRecord], int, list[dict[str, str]]]:
    skipped: list[dict[str, str]] = []
    normalized_rows: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            skipped.append({"shotId": "", "reason": "invalid_segment"})
            continue
        bounds = _validate_segment_range(row)
        if bounds is None:
            skipped.append({"shotId": str(row.get("shotId") or ""), "reason": "invalid_range"})
            continue
        item = deepcopy(row)
        if "steady" in item:
            if "stable" not in item:
                item["stable"] = item["steady"]
            item.pop("steady", None)
        if is_human_owner:
            item["by"] = "human"
        elif not is_shots_owner:
            item.setdefault("owner", clean_owner)
            if item.get("by") != "human":
                item.setdefault("by", "ai")
        normalized_rows.append(item)

    if is_human_owner:
        incoming_by_range: dict[tuple[int, int], dict[str, Any]] = {
            (r["startMs"], r["endMs"]): r for r in normalized_rows
        }
        updated_ranges: set[tuple[int, int]] = set()
        new_segments: list[dict[str, Any]] = []
        target_pos: dict[tuple[int, int], int] = {}
        for pos, seg in enumerate(old_segments):
            rng = (seg.get("startMs"), seg.get("endMs"))
            if rng not in incoming_by_range:
                continue
            rank = (1 if seg.get("by") == "human" else 0, seg.get("updatedAt") or seg.get("at") or "", pos)
            prev_pos = target_pos.get(rng)
            if prev_pos is None:
                target_pos[rng] = pos
            else:
                prev_seg = old_segments[prev_pos]
                prev_rank = (
                    1 if prev_seg.get("by") == "human" else 0,
                    prev_seg.get("updatedAt") or prev_seg.get("at") or "",
                    prev_pos,
                )
                if rank > prev_rank:
                    target_pos[rng] = pos
        for pos, seg in enumerate(old_segments):
            rng = (seg.get("startMs"), seg.get("endMs"))
            if rng in incoming_by_range and target_pos.get(rng) == pos:
                new_segments.append(incoming_by_range[rng])
                updated_ranges.add(rng)
            else:
                new_segments.append(seg)
        for rng, item in incoming_by_range.items():
            if rng not in updated_ranges:
                new_segments.append(item)
        return new_segments, len(normalized_rows), skipped

    kept = [seg for seg in old_segments if not _segment_owner_matches(seg, clean_owner)]
    if is_shots_owner:
        protected_ranges = {
            (seg["startMs"], seg["endMs"]) for seg in kept if seg.get("by") != "ai"
        }
    else:
        protected_ranges = {
            (seg["startMs"], seg["endMs"]) for seg in kept if seg.get("by") == "human"
        }
    added: list[dict[str, Any]] = []
    for item in sorted(
        normalized_rows,
        key=lambda s: (s["startMs"], s["endMs"], str(s.get("shotId") or "")),
    ):
        if (item["startMs"], item["endMs"]) in protected_ranges:
            skipped.append({"shotId": str(item.get("shotId") or ""), "reason": "protected_segment"})
            continue
        added.append(item)
    return kept + added, len(added), skipped


def _replace_segments_batch_unlocked(
    index: JsonRecord,
    updates: dict[str, tuple[int | None, list[JsonRecord]]],
    *,
    owner: str,
) -> tuple[JsonRecord, SegmentSummary, bool]:
    """Apply segment updates for multiple assets in memory and rebuild index once if changed."""
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError("owner must be a non-empty string")
    clean_owner = owner.strip()
    is_shots_owner = clean_owner.startswith("shots:")
    is_human_owner = clean_owner == "human"

    assets_list = list(index.get("assets") or [])
    pos_by_id: dict[str, int] = {a["asset_id"]: i for i, a in enumerate(assets_list)}
    updated_assets: dict[int, dict[str, Any]] = {}
    total_written = 0
    all_skipped: list[dict[str, str]] = []
    by_asset: dict[str, dict[str, Any]] = {}
    changed = False

    for raw_asset_id, (version, rows) in updates.items():
        asset = asset_library_index._lookup(index, raw_asset_id)
        if asset is None:
            raise LookupError("asset_not_found")
        asset_idx = pos_by_id[asset["asset_id"]]
        base_asset = updated_assets.get(asset_idx, asset)
        versions = base_asset["versions"]
        if version is None:
            ver_idx = len(versions) - 1
        else:
            matches = [i for i, v in enumerate(versions) if v.get("version") == version]
            if not matches:
                raise LookupError("version_not_found")
            ver_idx = matches[0]

        old_segments = list(versions[ver_idx].get("segments") or [])
        new_segments, written, skipped = _apply_owner_segments(
            old_segments,
            rows,
            clean_owner=clean_owner,
            is_shots_owner=is_shots_owner,
            is_human_owner=is_human_owner,
        )
        total_written += written
        all_skipped.extend(skipped)
        by_asset[asset["asset_id"]] = {
            "written": written,
            "skipped": skipped,
            "segments": new_segments,
        }
        if new_segments != old_segments:
            changed = True
            new_versions = deepcopy(versions)
            new_versions[ver_idx]["segments"] = new_segments
            updated_assets[asset_idx] = {**base_asset, "versions": new_versions}

    if not changed:
        return index, {
            "written": total_written,
            "skipped": all_skipped,
            "byAsset": by_asset,
            "revision": int(index["revision"]),
        }, False

    final_rows = [updated_assets.get(i, a) for i, a in enumerate(assets_list)]
    new_index = asset_library_index._build_index(index, int(index["revision"]) + 1, final_rows)
    return new_index, {
        "written": total_written,
        "skipped": all_skipped,
        "byAsset": by_asset,
        "revision": int(new_index["revision"]),
    }, True


def replace_segments_batch(
    index_path: Path,
    updates: dict[str, tuple[int | None, list[JsonRecord]]],
    *,
    owner: str,
) -> SegmentSummary:
    """Replace one owner's non-human segments for multiple assets under one lock and one write."""
    idx_path = Path(index_path)
    with asset_library_index._locked(idx_path):
        raw = asset_library_index._read(idx_path)
        index = asset_library_index._upgrade(raw)
        new_index, summary, changed = _replace_segments_batch_unlocked(index, updates, owner=owner)
        if changed:
            asset_library_index._write(idx_path, new_index)
    return summary


def replace_segments(
    index_path: Path,
    asset_id: str,
    version: int | None,
    rows: list[JsonRecord],
    *,
    owner: str,
) -> SegmentSummary:
    """Replace one owner's non-human segments for ``(asset_id, version)`` under the index lock.

    - ``owner == "human"`` applies explicit human edits at matching ``(startMs, endMs)`` ranges
      and preserves all other segments untouched.
    - Any other ``owner`` (e.g. ``"shots:<project_id>"`` or ``"look"``) only drops previous
      segments owned by the same ``owner`` that are not marked ``by == "human"``.
    - Segments with ``by == "human"`` are never overwritten or removed by non-human owners.
      For ``shots:*`` owners, any non-AI segment range is also protected (E03a contract).
    """
    summary = replace_segments_batch(index_path, {asset_id: (version, rows)}, owner=owner)
    entry = next(iter(summary["byAsset"].values()))
    return {
        "written": entry["written"],
        "skipped": entry["skipped"],
        "segments": entry["segments"],
        "revision": summary["revision"],
    }


def write_segments(
    index_path: Path,
    document: JsonRecord,
    *,
    project_id: str,
) -> SegmentSummary:
    """Write reviewed video shots into ``versions[-1].segments`` in one locked batch write."""
    if not isinstance(project_id, str) or not project_id.strip():
        raise ValueError("project_id must be a non-empty string")
    idx_path = Path(index_path)
    owner = f"shots:{project_id}"
    config = document.get("config") or {}
    shake_threshold = config.get("shake_threshold", DEFAULT_CONFIG["shake_threshold"])
    skipped: list[dict[str, str]] = []
    pending_by_asset: dict[str, list[dict[str, Any]]] = {}
    asset_versions: dict[str, int] = {}
    owner_asset_ids: list[str] = []

    with asset_library_index._locked(idx_path):
        raw = asset_library_index._read(idx_path)
        index = asset_library_index._upgrade(raw)

        for shot in document.get("shots") or []:
            if not isinstance(shot, dict):
                continue
            decision = shot.get("model_decision")
            if not decision:
                continue
            sid = str(shot.get("id") or "")
            if shot.get("kind") == "photo":
                skipped.append({"shotId": sid, "reason": "photo"})
                continue
            raw_asset_id = shot.get("assetId")
            if not isinstance(raw_asset_id, str) or not raw_asset_id.strip():
                skipped.append({"shotId": sid, "reason": "missing_asset_id"})
                continue
            asset = asset_library_index._lookup(index, raw_asset_id)
            if asset is None:
                skipped.append({"shotId": sid, "reason": "asset_not_found"})
                continue
            latest = asset["versions"][-1]
            latest_sha = latest["sha256"]
            shot_sha = shot["sha256"] if "sha256" in shot else shot.get("source_sha256")
            if not isinstance(shot_sha, str) or not shot_sha:
                skipped.append({"shotId": sid, "reason": "missing_sha256"})
                continue
            if shot_sha != latest_sha:
                skipped.append({"shotId": sid, "reason": "sha256_mismatch"})
                continue
            start_ms = _to_ms(shot.get("start_sec"))
            end_ms = _to_ms(shot.get("end_sec"))
            if start_ms is None or end_ms is None or end_ms <= start_ms:
                skipped.append({"shotId": sid, "reason": "invalid_range"})
                continue

            visual_raw = shot.get("visual")
            visual = visual_raw if isinstance(visual_raw, str) and visual_raw.strip() else ""
            speech_raw = shot.get("speech")
            speech = speech_raw if isinstance(speech_raw, str) else ""

            aid = asset["asset_id"]
            asset_versions[aid] = int(latest["version"])
            pending_by_asset.setdefault(aid, []).append(
                {
                    "startMs": start_ms,
                    "endMs": end_ms,
                    "visual": visual,
                    "speech": speech,
                    "stable": _is_stable(shot, shake_threshold),
                    "decision": decision,
                    "by": "ai",
                    "shotId": sid,
                    "projectId": project_id,
                }
            )

        for asset in index.get("assets") or []:
            aid = asset["asset_id"]
            latest = asset["versions"][-1]
            if any(_segment_owner_matches(seg, owner) for seg in (latest.get("segments") or [])):
                asset_versions.setdefault(aid, int(latest["version"]))
                owner_asset_ids.append(aid)

        target_ids = sorted(set(pending_by_asset) | set(owner_asset_ids))
        updates: dict[str, tuple[int | None, list[dict[str, Any]]]] = {
            aid: (asset_versions[aid], pending_by_asset.get(aid, []))
            for aid in target_ids
        }
        new_index, summary, changed = _replace_segments_batch_unlocked(index, updates, owner=owner)
        if changed:
            asset_library_index._write(idx_path, new_index)

    skipped.extend(summary["skipped"])
    return {"written": summary["written"], "skipped": skipped}
